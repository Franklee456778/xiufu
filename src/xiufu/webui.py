"""网页界面（Windows 的操作界面；Mac 上也能开，当备用）要的引擎这一侧：

- 登录：浏览器播视频、显示图片、连实时通道时加不了请求头，所以网页不用口令头，改用登录凭证（cookie）。
  启动器（xiufu ui）先用口令向引擎要一个一次性进门码（30 秒内有效、只能用一次），用它打开 /web/login；
  引擎换成一个只给本机这个端口、网页脚本读不到（HttpOnly）、别的网站带不过来（SameSite=Strict）的凭证。
  凭证的值存在状态文件夹（只有自己能读），引擎重启后网页不用重新登录。
- 带凭证的请求还要是同源的：Origin（有的话）必须正好是引擎自己的地址，Sec-Fetch-Site（有的话）必须是 same-origin。
  本机别的端口上的网页（同站不同源）也带不进来。
- 网页播放用的 H.264 视频（预览片是 HEVC 10 位，浏览器不保证能播）
- 系统选文件窗口（网页拿不到文件的真实路径）、在资源管理器 / 访达中显示、用系统程序打开
- 拖进来的文件：网页只拿得到内容、拿不到路径。原片先按 文件名 + 大小 在常用文件夹里找原文件（找到就直接用，不复制）；
  补丁、音频把内容传给引擎，存进工程（补丁先放 缓存/拖入/，导入时复制进 补丁/ 后删掉）；原片找不到时，
  只能复制进用户刚在系统窗口里选的文件夹（别的地方一律不写）
"""
import hmac, json, mimetypes, os, secrets, shutil, subprocess, sys, threading, time

from . import plat

TICKET_SEC = 30
_tickets, _tlock = {}, threading.Lock()
_secret = None
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')


def cookie_name(host):
    """按端口分开（同一台电脑上开发用的引擎和正式引擎不互相顶掉）。"""
    port = host.rsplit(':', 1)[1] if ':' in host else '80'
    return f'xiufu_ui_{port}' if port.isdigit() else 'xiufu_ui'


def secret(state_dir):
    """登录凭证的值：第一次用时生成，存在状态文件夹（0600），引擎重启也不变。"""
    global _secret
    if _secret: return _secret
    f = os.path.join(state_dir, 'web_secret')
    try:
        with open(f, encoding='ascii') as fh: v = fh.read().strip()
        if len(v) >= 64: _secret = v; return v
    except OSError:
        pass
    v = secrets.token_hex(32)
    fd = os.open(f + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as fh: fh.write(v)
    os.replace(f + '.tmp', f)
    _secret = v
    return v


def new_ticket():
    code = secrets.token_urlsafe(24)
    with _tlock:
        now = time.time()
        for k in [k for k, t in _tickets.items() if t < now]: _tickets.pop(k, None)
        _tickets[code] = now + TICKET_SEC
    return code


def use_ticket(code):
    """进门码只能用一次，过期作废。"""
    with _tlock:
        t = _tickets.pop(code or '', None)
    return t is not None and t >= time.time()


def cookie_ok(h, state_dir):
    """请求头里的登录凭证对不对，而且是引擎自己的网页发来的（同源）。"""
    host = h.get('host', '')
    want = secret(state_dir)
    got = ''
    for part in h.get('cookie', '').split(';'):
        k, _, v = part.strip().partition('=')
        if k == cookie_name(host): got = v
    if not got or not hmac.compare_digest(got, want): return False
    origin = h.get('origin')
    if origin and origin != f'http://{host}': return False
    sfs = h.get('sec-fetch-site')
    if sfs and sfs != 'same-origin': return False
    return True


# 不用口令、不用凭证就能访问的：网页文件本身（不含任何数据）、拿进门码登录
def public(path, method):
    return method == 'GET' and (path == '/ui' or path.startswith('/ui/') or path == '/web/login')


CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
       "media-src 'self' blob:; connect-src 'self' ws://{host}; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def static_path(rel):
    """/ui/ 下的网页文件：只能取 web 文件夹里的。"""
    rel = rel.strip('/') or 'index.html'
    p = os.path.realpath(os.path.join(WEB_DIR, rel))
    if os.path.commonpath([p, os.path.realpath(WEB_DIR)]) != os.path.realpath(WEB_DIR) or not os.path.isfile(p):
        return None
    return p


def inside(base, path):
    """path 在 base 里面（解开链接后）才返回真实路径。"""
    b = os.path.realpath(base)
    p = os.path.realpath(path if os.path.isabs(path) else os.path.join(base, path))
    try:
        if os.path.commonpath([p, b]) != b: return None
    except ValueError:            # Windows：不同盘
        return None
    return p


def media_type(p):
    return mimetypes.guess_type(p)[0] or 'application/octet-stream'


# ---------- 网页播放用的预览片（H.264 全 I 帧） ----------

def preview_web_paths(P):
    return P.path(os.path.join('缓存', '网页', '预览.mp4')), P.path(os.path.join('缓存', '网页', '预览.json'))


def _sig(f):
    st = os.stat(f)
    return [os.path.basename(f), st.st_size, int(st.st_mtime)]


def preview_web_status(P, src):
    out, meta = preview_web_paths(P)
    if not (src and os.path.exists(src)): return {'状态': '没有'}
    if not (os.path.exists(out) and os.path.exists(meta)): return {'状态': '没有'}
    with open(meta, encoding='utf-8') as f: m = json.load(f)
    return dict(m, 状态='有' if m.get('源') == _sig(src) else '过期', 文件=out)


def web_job_args(P, what, src):
    if what != '预览': raise ValueError(f'网页视频只做「预览」（代理用 proxy 任务 web=true）：{what}')
    if not (src and os.path.exists(src)): raise ValueError('还没有预览：先出预览')
    out, meta = preview_web_paths(P)
    o = P.data['原片']
    return {'src': src, 'out': out, 'meta': meta, '源': _sig(src), '帧数': o['帧数'], '帧率': o['帧率'], '宽': o['宽'], '高': o['高']}


def transcode(a, progress=None, say=print):
    from .proxy import size_for
    from .export import count_frames
    os.makedirs(os.path.dirname(a['out']), exist_ok=True)
    tmp = a['out'][:-4] + '.tmp.mp4'
    W, H = a['宽'], a['高']         # 预览和原片一样大
    PW, PH = size_for(W, H)
    vf = 'setpts=PTS-STARTPTS'
    if (PW, PH) != (W, H):
        vf += f',scale={PW}:{PH}:flags=lanczos+accurate_rnd+full_chroma_int:in_range=tv:out_range=tv'
    vf += ',format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv'
    cmd = ['ffmpeg', '-y', '-v', 'error', '-nostats', '-progress', 'pipe:1', '-i', a['src'], '-map', '0:v:0', '-map', '0:a:0?',
           '-vf', vf, '-fps_mode', 'passthrough', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '14', '-g', '1',
           '-pix_fmt', 'yuv420p', '-af', 'asetpts=PTS-STARTPTS', '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart',
           '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv', tmp]
    say(f'网页用预览：{W}×{H} → {PW}×{PH}，H.264 全 I 帧')
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        if line.startswith('frame=') and progress:
            progress(min(int(line[6:].strip() or 0), a['帧数']), a['帧数'])
    if p.wait(): raise RuntimeError(f'转网页用预览失败（ffmpeg 退出码 {p.returncode}）')
    got = count_frames(tmp)
    if got != a['帧数']: raise RuntimeError(f'网页用预览有 {got} 帧，原片 {a["帧数"]} 帧，对不上')
    os.replace(tmp, a['out'])
    meta = {'源': a['源'], '宽': PW, '高': PH, '帧数': a['帧数'], '帧率': a['帧率'], '用时': round(time.time() - t0, 1)}
    with open(a['meta'], 'w', encoding='utf-8') as f: json.dump(meta, f, ensure_ascii=False)
    say(f'网页用预览好了，用时 {meta["用时"]} 秒')
    return dict(meta, 文件=a['out'])


# ---------- 系统选文件窗口、显示、打开 ----------

KINDS = {
    'video': ('选原片', [('视频', '*.mp4 *.mov *.mxf *.mkv *.m4v *.avi'), ('所有文件', '*')], False),
    'patches': ('选补丁（可多选）', [('视频', '*.mp4 *.mov *.mxf *.mkv *.m4v'), ('所有文件', '*')], True),
    'audio': ('选音频', [('音频', '*.wav *.aif *.aiff *.mp3 *.m4a *.aac *.flac'), ('所有文件', '*')], False),
    'folder': ('选工程文件夹', None, False),
}

_TK = r'''
import json, sys, tkinter as tk
from tkinter import filedialog
a = json.loads(sys.argv[1])
r = tk.Tk(); r.withdraw()
try: r.attributes('-topmost', True)
except Exception: pass
r.update()
kw = {'title': a['title'], 'parent': r}
if a.get('start'): kw['initialdir'] = a['start']
if a['kind'] == 'folder':
    v = filedialog.askdirectory(mustexist=True, **kw); out = [v] if v else []
elif a['multi']:
    out = list(filedialog.askopenfilenames(filetypes=[tuple(t) for t in a['types']], **kw))
else:
    v = filedialog.askopenfilename(filetypes=[tuple(t) for t in a['types']], **kw); out = [v] if v else []
r.destroy()
sys.stdout.write(json.dumps(out))
'''

_pick_lock = threading.Lock()


def pick(kind, start=''):
    """弹系统选文件窗口（在引擎这台电脑上），返回选中的路径（没选 = 空）。同一时间只弹一个。"""
    if kind not in KINDS: raise ValueError(f'不认识的选择：{kind}')
    title, types, multi = KINDS[kind]
    if start and not os.path.isdir(start): start = os.path.dirname(start)
    arg = json.dumps({'kind': kind, 'title': title, 'types': types or [], 'multi': multi,
                      'start': start if start and os.path.isdir(start) else ''}, ensure_ascii=False)
    if not _pick_lock.acquire(blocking=False): raise ValueError('已经开着一个选文件窗口了')
    try:
        r = subprocess.run([sys.executable, '-I', '-c', _TK, arg], capture_output=True, text=True, encoding='utf-8',
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    finally:
        _pick_lock.release()
    if r.returncode: raise RuntimeError(f'选文件窗口打不开：{(r.stderr or "").strip()[-300:]}')
    out = json.loads(r.stdout or '[]')
    return [os.path.normpath(x) for x in out if x]


OPENABLE = {'.mp4', '.mov', '.mxf', '.mkv', '.m4v', '.png', '.jpg', '.jpeg', '.json', '.txt', '.md', '.wav', '.mp3', '.m4a'}


def reveal(path):
    """在资源管理器 / 访达中显示（选中这个文件）。"""
    if not os.path.exists(path): raise ValueError(f'找不到：{path}')
    if plat.IS_WIN:
        subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])
    else:
        subprocess.Popen(['open', '-R', path])


def open_file(path):
    """用系统默认程序打开（只开视频、图片、文字；文件夹在资源管理器里开）。"""
    if not os.path.exists(path): raise ValueError(f'找不到：{path}')
    if not os.path.isdir(path) and os.path.splitext(path)[1].lower() not in OPENABLE:
        raise ValueError(f'这种文件不在界面上打开：{os.path.basename(path)}')
    if plat.IS_WIN:
        os.startfile(path)        # noqa: 只开上面几类文件和文件夹
    else:
        subprocess.Popen(['open', path])


# ---------- 拖进来的文件 ----------

VIDEO_EXT = {'.mp4', '.mov', '.mxf', '.mkv', '.m4v', '.avi'}
AUDIO_EXT = {'.wav', '.aif', '.aiff', '.mp3', '.m4a', '.aac', '.flac'}
PICK_SEC = 600                 # 选文件夹后 10 分钟内可以往里放拖进来的原片
_picked, _plock = {}, threading.Lock()


def remember_picked(paths):
    """系统窗口里选出来的文件夹：只有这些地方能放拖进来的原片。"""
    with _plock:
        for p in paths:
            if os.path.isdir(p): _picked[os.path.realpath(p)] = time.time()


def _picked_ok(folder):
    with _plock:
        t = _picked.get(os.path.realpath(folder))
    return t is not None and time.time() - t < PICK_SEC


def safe_name(name, exts):
    """只取文件名本身（去掉路径、控制字符和 Windows 不许的字符），扩展名要在 exts 里。"""
    n = os.path.basename(str(name).replace('\\', '/'))
    n = ''.join(c for c in n if c >= ' ' and c not in '<>:"|?*/').strip().rstrip('.')
    if not n or n.startswith('.') or len(n) > 200: raise ValueError('文件名不对')
    ext = os.path.splitext(n)[1].lower()
    if ext not in exts: raise ValueError(f'这种文件拖不进来：{ext or "没有扩展名"}')
    return n


def _free_name(folder, n):
    stem, ext = os.path.splitext(n)
    p, k = os.path.join(folder, n), 1
    while os.path.exists(p) or os.path.exists(p + '.part'):
        p = os.path.join(folder, f'{stem}_{k}{ext}'); k += 1
    return p


def upload_dest(kind, base, name):
    """拖进来的文件存到哪：patch = 工程/缓存/拖入/随机/；audio = 工程/素材/音频/；original = 刚选的文件夹（base）。"""
    if kind == 'patch': folder, exts = os.path.join(base, '缓存', '拖入', secrets.token_hex(6)), VIDEO_EXT
    elif kind == 'audio': folder, exts = os.path.join(base, '素材', '音频'), AUDIO_EXT
    elif kind == 'original':
        if not os.path.isdir(base) or not _picked_ok(base): raise ValueError('原片只能复制进刚在选文件夹窗口里选的文件夹')
        folder, exts = base, VIDEO_EXT
    else: raise ValueError(f'不认识的拖入：{kind}')
    n = safe_name(name, exts)
    os.makedirs(folder, exist_ok=True)
    p = _free_name(folder, n)
    if not inside(base, p): raise ValueError('文件名不对')
    return p


def drop_clean(base):
    shutil.rmtree(os.path.join(base, '缓存', '拖入'), ignore_errors=True)


SKIP_DIRS = {'node_modules', '缓存', '$RECYCLE.BIN', 'System Volume Information', 'Library', 'AppData', '.git'}


def locate(name, size, mtime=None, near=(), limit_sec=4.0, limit_entries=40000):
    """拖进来的原片在电脑上哪：按 文件名 + 大小 在常用文件夹里找（最近工程旁边、选过的文件夹、桌面、下载、视频、文稿）。
    改动时间也对得上的优先。返回找到的路径（可能 0 个或几个）。"""
    name = os.path.basename(str(name)); size = int(size)
    home = os.path.expanduser('~')
    roots = []
    for d in near or []:
        if isinstance(d, str) and d: roots += [os.path.dirname(d), os.path.dirname(os.path.dirname(d))]
    with _plock: roots += list(_picked)
    for sub in ('Desktop', 'Downloads', 'Videos', 'Movies', 'Documents', 'OneDrive/Desktop', 'OneDrive/Documents', 'OneDrive/桌面', 'OneDrive/文档'):
        roots.append(os.path.join(home, sub))
    seen_roots, found, n, t0 = set(), {}, 0, time.time()
    for r in roots:
        if not r or not os.path.isdir(r): continue
        rr = os.path.realpath(r)
        if rr in seen_roots: continue
        seen_roots.add(rr)
        stack = [(rr, 0)]
        while stack:
            d, depth = stack.pop()
            try: it = list(os.scandir(d))
            except OSError: continue
            for e in it:
                n += 1
                if n > limit_entries or time.time() - t0 > limit_sec: break
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth < 3 and not e.name.startswith('.') and e.name not in SKIP_DIRS: stack.append((e.path, depth + 1))
                    elif e.name == name and e.is_file():
                        st = e.stat()
                        if st.st_size == size: found[os.path.realpath(e.path)] = st.st_mtime
                except OSError: continue
    out = sorted(found)
    if mtime and len(out) > 1:
        exact = [p for p in out if abs(found[p] * 1000 - float(mtime)) < 2000]
        if exact: out = exact
    return out
