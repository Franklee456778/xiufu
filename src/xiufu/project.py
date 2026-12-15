"""工程文件：一个文件夹（默认叫「修复工程」），里面 project.json 是唯一的状态。

- 所有修改都走 Project.apply(命令, 参数, 来源, base_rev)：版本号 +1，旧状态存进 历史/，命令记进 日志/commands.jsonl
- base_rev 对不上就拒绝（ConflictError）：Claude、Codex、界面同时改也不会互相覆盖
- 打开工程时拿文件锁，同一时间只有一个引擎进程能写
- 补丁导入时复制进 补丁/ 并按 naming 规则改名，原文件不动
- 导出框、颜色块（格式 2 起）：几何规则见 boxes.py；每个框、每块颜色块有固定编号，界面和智能体同时改也不会改错对象
- 撤销 / 重做是多级的（撤销栈记在工程里）；编号、成片记录、导出档案不随撤销回退（文件是真实存在的）
"""
import copy, datetime, glob, json, math, os, shutil, subprocess

from . import __version__, boxes, naming, plat
from .compose import frame_rate, probe, timecode
from .media import audio_codec, audio_streams, frame_count, has_video
from . import ops as opsmod
from .assets import AssetError, check_key_dir, check_mask_file, check_reference_file, obj_index, parse_ref

FORMAT = 6          # 3：有「工序」「素材」（0.5）；4：有手画遮罩的颜色块；5：有替换区修改（0.6，笔刷改的替换区，旧版会悄悄漏掉）；6：有人脸涂绿的颜色块（旧版会涂成矩形）。没用到的工程仍写 2 / 3，旧版软件照样能开
DIRS = ('补丁', '成片', '测量', '样张', '日志', '历史', '导出', '缓存')
# 系统维护的字段，或者要经专门命令检查的字段（导出框比例、音频文件），param_set 不许改
PROTECTED = {'格式', '软件版本', '版本', '创建', '计数', '成片', '原片', '导出框', '导出档案', '撤销', '音频', '音频起点', '工序', '素材', '音频相对', '打包', '人脸', '提升画质', '提升画质记录'}
# 导出生成素材的编码（方案 2.1：H.265 10 位，码率暂定 80M 可改，AAC 320k）
DEFAULT_EXPORT = {'码率': '80M', '最大': '100M', '缓冲': '160M', '预设': 'medium', '音频码率': '320k'}
# 不进撤销栈的命令：撤销本身、任务跑完后的记账
NO_UNDO = {'undo', 'redo', 'version_add', 'export_record', 'measure_record', 'review_mark', 'upscale_record'}
# 撤销 / 重做时不回退的字段：用过的号不再用；成片、导出的文件是真实存在的
KEEP_ON_UNDO = ('计数', '成片', '导出档案', '提升画质记录')
UNDO_DEPTH = 500
# 新工程的出片默认值：叠回原片、10 位、80M 两遍（用户 10-17 定：打补丁一律 80M）
DEFAULT_OUTPUT = {'方式': '叠回原片', '编码': 'ffv1', '叠加位深': 10,
                  '压缩': {'码率': '80M', '最大': '100M', '缓冲': '160M'}}
DEFAULT_PATCH = {'替换区': [], '羽化': 6, '调色参照': {'外圈': [10, 28]},
                 '调色': {'方式': '增益+偏移', '去掉最差': 0.2, '平滑': 9}}


_PACK_SENSITIVE = {'.ssh', '.gnupg', '.aws', '.kube', '.claude', '.codex', '.gemini', 'Keychains'}
_PACK_EXTS = {
    '原片': {'.mp4', '.mov', '.mkv', '.avi', '.mxf', '.webm', '.m4v', '.ts'},
    '音频': {'.wav', '.m4a', '.mp3', '.aac', '.flac', '.aif', '.aiff', '.caf', '.ogg', '.mp4', '.mov'},
}
class ProjectError(Exception): pass
class ConflictError(ProjectError): pass
class LockedError(ProjectError): pass


def _now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def safe_name(name, what='名字', allow_hash=False):
    if not isinstance(name, str) or not name or (not allow_hash and '#' in name):
        raise ProjectError(f'{what}不能空' + ('' if allow_hash else '、不能带 #'))
    if name in ('.', '..') or '..' in name or any(c in name for c in ('/', '\\', '\0', '\n', '\r')):
        raise ProjectError(f'{what}不能含路径分隔符、控制字符或 ..：{name!r}')
    return name


def probe_original(path):
    w, h, n = probe(path)
    n = frame_count(path)       # 不数「丢弃」包（达芬奇导出的 .mov 末尾常多一个）
    st = os.stat(path)
    return {'文件': os.path.abspath(path), '宽': w, '高': h, '帧数': n, '帧率': frame_rate(path),
            '时间码': timecode(path), '大小': st.st_size, '修改时间': int(st.st_mtime)}


def upgrade(d):
    """旧格式的工程补上新字段（只改内存，下一次修改时写回）。撤销恢复出来的旧版本也过一遍。"""
    if d.get('格式', 1) < 2:
        d.setdefault('导出框', []); d.setdefault('导出档案', [])
        d.setdefault('音频起点', 0.0); d.setdefault('导出设置', copy.deepcopy(DEFAULT_EXPORT))
        d['计数'].setdefault('导出框', 0); d['计数'].setdefault('颜色块', 0)
        d['格式'] = 2
    d.setdefault('撤销', {'可撤销': [], '可重做': []})
    return d


def _reclaim_stale_project_lock(lock_path):
    """若工程 .lock 被已脱管的孤儿 xiufu 后台进程占用（非当前进程、非当前活动 server），自动结束该孤儿进程释放锁。"""
    import signal, subprocess, time
    my_pid = os.getpid()
    cur_server_pid = None
    try:
        from .client import STATE_FILE
        with open(STATE_FILE, encoding='utf-8') as f:
            cur_server_pid = json.load(f).get('pid')
    except Exception:
        pass
    pids = []
    try:
        with open(lock_path, encoding='utf-8') as f:
            txt = f.read().strip()
            if txt.isdigit(): pids.append(int(txt))
    except Exception:
        pass
    try:
        if not plat.IS_WIN:      # Windows 没有 lsof：只认锁文件里写的进程号
            out = subprocess.run(['/usr/sbin/lsof', '-t', lock_path], capture_output=True, text=True, timeout=3).stdout
            for x in out.split():
                if x.strip().isdigit(): pids.append(int(x.strip()))
    except Exception:
        pass
    killed = []
    for pid in sorted(set(pids)):
        if pid <= 1 or pid == my_pid or (cur_server_pid and pid == cur_server_pid and cur_server_pid != my_pid):
            # 若当前就是 server 进程 (my_pid == cur_server_pid)，那么任何 pid != my_pid 都是旧孤儿引擎！
            continue
        try:
            cmd = plat.win_cmdline(pid) if plat.IS_WIN else \
                subprocess.run(['ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True, timeout=2).stdout
        except Exception:
            cmd = ''
        if ('xiufu' in cmd.lower() or 'python' in cmd.lower()) and 'xiufu mcp' not in cmd.lower() and 'pytest' not in cmd.lower():
            if plat.IS_WIN:
                plat.win_end(pid); killed.append(pid); continue
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except OSError:
                pass
    if not killed:
        return False
    deadline = time.time() + 3.5
    while time.time() < deadline:
        alive = []
        for p in killed:
            if plat.IS_WIN:
                if plat.win_alive(p): alive.append(p)
                continue
            try: os.kill(p, 0); alive.append(p)
            except OSError: pass
        if not alive:
            return True
        time.sleep(0.1)
    for p in killed:
        if plat.IS_WIN: plat.win_end(p, force=True); continue
        try: os.kill(p, signal.SIGKILL)
        except OSError: pass
    time.sleep(0.15)
    return True


class Project:
    def __init__(self, path, lock=True):
        self.dir = os.path.abspath(path)
        self.file = os.path.join(self.dir, 'project.json')
        if not os.path.exists(self.file):
            raise ProjectError(f'不是工程文件夹（没有 project.json）：{self.dir}')
        self._lockfd = None
        if lock:
            lock_path = os.path.join(self.dir, '.lock')
            self._lockfd = open(lock_path, 'a+')
            try:
                plat.lock(self._lockfd)
            except BlockingIOError:
                if _reclaim_stale_project_lock(lock_path):
                    try:
                        plat.lock(self._lockfd)
                    except BlockingIOError:
                        self._lockfd.close(); self._lockfd = None
                        raise LockedError(f'工程正被另一个引擎进程打开：{self.dir}')
                else:
                    self._lockfd.seek(0)
                    holder = self._lockfd.read().strip()
                    self._lockfd.close(); self._lockfd = None
                    extra = f'（PID {holder}）' if holder else ''
                    raise LockedError(f'工程正被另一个引擎进程{extra}打开：{self.dir}')
            self._lockfd.seek(0); self._lockfd.truncate(); self._lockfd.write(str(os.getpid())); self._lockfd.flush()
        try:
            with open(self.file, encoding='utf-8') as f:
                self.data = json.load(f)
            if self.data.get('格式', 0) > FORMAT:
                raise ProjectError(f'工程格式 {self.data["格式"]} 比这个版本的软件新（支持到 {FORMAT}），先升级软件')
            safe_name(self.data.get('镜号', ''), '镜号', allow_hash=True)
            upgrade(self.data)
            for d in DIRS: os.makedirs(os.path.join(self.dir, d), exist_ok=True)
            self._relocate()
        except Exception:
            self.close()
            raise

    def _relocate(self):
        """工程搬家（拷到别的电脑、换了硬盘名）：绝对路径找不到时，按记下的「相对工程文件夹的路径」找；找得到的顺手补上相对路径。
        只改内存，下一次修改时写回。找回来的记在 self.relocated（状态里给界面、智能体看）。"""
        self.relocated = []
        d = self.data

        def fix(holder, key, relkey):
            p = holder.get(key)
            if not p or not isinstance(p, str) or not os.path.isabs(p): return
            rel = holder.get(relkey)
            if os.path.exists(p):
                if not rel: holder[relkey] = os.path.relpath(p, self.dir)
                return
            if rel:
                q = os.path.normpath(os.path.join(self.dir, rel))
                if os.path.exists(q): holder[key] = q; self.relocated.append({'原来': p, '找到': q})
        fix(d['原片'], '文件', '相对')
        fix(d, '音频', '音频相对')
        for a in d.get('素材') or []:
            fix(a, '文件', '相对'); fix(a, '来源', '来源相对')

    def missing(self):
        """找不到的文件（原片、音频、素材、补丁），给状态和打包用。"""
        d, out = self.data, []
        if not os.path.exists(d['原片']['文件']): out.append(('原片', d['原片']['文件']))
        if d.get('音频') and not os.path.exists(self.path(d['音频'])): out.append(('音频', d['音频']))
        for a in d.get('素材') or []:
            if not os.path.exists(self.path(a['文件'])): out.append((f'素材「{a["名字"]}」', a['文件']))
        for p in d['补丁']:
            for s in p['段']:
                if not os.path.exists(self.path(s['文件'])): out.append((f'补丁「{p["名字"]}」', s['文件']))
        return out

    def pack_plan(self):
        """打包交接要拷的东西：工程文件夹外的原片、音频、素材（文件或文件夹）→ 工程里的 原片/、音频/、素材外部/。"""
        d, plan = self.data, []
        root = os.path.realpath(self.dir)
        inside = lambda p: os.path.realpath(p).startswith(root + os.sep)
        def add(where, p, sub):
            p = self.path(p)
            if inside(p): return
            if os.path.islink(p):
                raise ProjectError(f'{where} 是符号链接，拒绝打包：{p}')
            if not os.path.exists(p): raise ProjectError(f'{where} 找不到，没法打包：{p}')
            if set(os.path.abspath(p).split(os.sep)) & _PACK_SENSITIVE:
                raise ProjectError(f'{where} 位于敏感目录下，拒绝打包：{p}')
            leaf = os.path.basename(p.rstrip(os.sep))
            safe_name(leaf, '打包文件名', allow_hash=True)
            if leaf.startswith('.'):
                raise ProjectError(f'{where} 是隐藏文件，拒绝打包：{p}')
            ext = os.path.splitext(leaf)[1].lower()
            if where in _PACK_EXTS:
                if not os.path.isfile(p) or ext not in _PACK_EXTS[where]:
                    raise ProjectError(f'{where} 不是支持的媒体格式（{ext or "无后缀"}），拒绝打包：{p}')
            elif where.startswith('素材:'):
                ok_asset = (os.path.isfile(p) and ext in ('.npy', '.npz')) or (
                    os.path.isdir(p) and not any(os.path.islink(x) for x in glob.glob(os.path.join(p, '*')))
                    and bool(glob.glob(os.path.join(p, 'dk_*.exr')))
                )
                if not ok_asset:
                    raise ProjectError(f'{where} 不是合法素材文件（.npy / .npz / EXR 目录），拒绝打包：{p}')
            to = os.path.join(sub, leaf)
            if not os.path.realpath(os.path.join(root, to)).startswith(root + os.sep):
                raise ProjectError(f'打包目标越出工程目录：{to}')
            plan.append({'何处': where, '源': p, '到': to})
        add('原片', d['原片']['文件'], '原片')
        if d.get('音频'): add('音频', d['音频'], '音频')
        for a in d.get('素材') or []:
            safe_name(a['名字'], '素材名')
            add(f'素材:{a["名字"]}', a['文件'], os.path.join('素材外部', a['名字']))
        return plan

    def _cmd_pack_apply(self, d, moves):
        """打包交接拷完后（引擎自己调用）：路径改到工程里面。可以撤销（拷进来的文件不删）。"""
        root = os.path.realpath(self.dir)
        for m in moves:
            if os.path.isabs(m['到']) or not os.path.realpath(os.path.join(root, m['到'])).startswith(root + os.sep):
                raise ProjectError(f'打包目标越出工程目录：{m["到"]}')
            new = os.path.join(self.dir, m['到'])
            w = m['何处']
            if w == '原片': d['原片']['文件'] = new; d['原片']['相对'] = m['到']
            elif w == '音频': d['音频'] = new; d['音频相对'] = m['到']
            elif w.startswith('素材:'):
                a = self._asset(d, w[3:]); a['文件'] = m['到']; a.pop('相对', None)
        d['打包'] = {'时间': _now(), '软件版本': __version__, '拷进来': [m['到'] for m in moves]}
        return {'拷进来': len(moves)}

    def close(self):
        if self._lockfd:
            plat.unlock(self._lockfd); self._lockfd.close(); self._lockfd = None

    @property
    def rev(self):
        return self.data['版本']

    def path(self, rel):
        return rel if os.path.isabs(rel) else os.path.join(self.dir, rel)

    # ---------- 新建 ----------
    @classmethod
    def create(cls, dir, original, shot=None, audio=None, source='Peter'):
        dir = os.path.abspath(dir)
        if os.path.exists(os.path.join(dir, 'project.json')):
            raise ProjectError(f'这里已经有工程了：{dir}')
        if not os.path.exists(original):
            raise ProjectError(f'原片不存在：{original}')
        shot = shot or naming.shot_from_path(original)
        if not shot:
            raise ProjectError('从原片文件名和文件夹认不出镜号，请给 shot 参数（如 15镜）')
        safe_name(shot, '镜号', allow_hash=True)
        os.makedirs(dir, exist_ok=True)
        for d in DIRS: os.makedirs(os.path.join(dir, d), exist_ok=True)
        data = {'格式': 2, '软件版本': __version__, '版本': 0, '创建': _now(), '镜号': shot,
                '原片': dict(probe_original(original), 相对=os.path.relpath(os.path.abspath(original), dir)),
                '音频': os.path.abspath(audio) if audio else None, '音频起点': 0.0,
                '工作区': None, '像素中心': 0.5, '补丁': [], '出片': copy.deepcopy(DEFAULT_OUTPUT),
                '导出框': [], '导出设置': copy.deepcopy(DEFAULT_EXPORT), '导出档案': [],
                '计数': {'补丁': 0, '导出': 0, '成片': 0, '导出框': 0, '颜色块': 0}, '成片': [], '测量': None,
                '撤销': {'可撤销': [], '可重做': []}}
        cls._write(dir, data)
        cls._snapshot(dir, data)
        cls._log(dir, {'版本': 0, '时间': _now(), '来源': source, '命令': 'create',
                       '参数': {'original': os.path.abspath(original), 'shot': shot}})
        return cls(dir)

    @staticmethod
    def _write(dir, data):
        tmp = os.path.join(dir, 'project.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(dir, 'project.json'))

    @staticmethod
    def _snapshot(dir, data):
        with open(os.path.join(dir, '历史', f'v{data["版本"]:05d}.json'), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)

    @staticmethod
    def _log(dir, rec):
        with open(os.path.join(dir, '日志', 'commands.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')

    # ---------- 修改：唯一入口 ----------
    def apply(self, cmd, args=None, source='Peter', base_rev=None):
        args = args or {}
        if base_rev is not None and base_rev != self.rev:
            raise ConflictError(f'工程已经被改过（你看到的是版本 {base_rev}，现在是 {self.rev}），先重新读一遍再改')
        h = getattr(self, f'_cmd_{cmd}', None)
        if h is None:
            raise ProjectError(f'没有这个命令：{cmd}')
        new = copy.deepcopy(self.data)
        result = h(new, **args) or {}
        if cmd not in NO_UNDO:
            st = new['撤销']
            st['可撤销'] = (st['可撤销'] + [self.rev])[-UNDO_DEPTH:]
            st['可重做'] = []
        new['版本'] = self.rev + 1
        self._write(self.dir, new)
        self._snapshot(self.dir, new)
        self._log(self.dir, {'版本': new['版本'], '时间': _now(), '来源': source, '命令': cmd, '参数': args,
                             '结果': result})
        self.data = new
        return dict(result, 版本=new['版本'])

    def _cmd_patch_import(self, d, files, name=None, starts=None, date=None):
        """导入一个补丁（Flow 多段就是一个补丁的几段，按段的先后传 files）。复制进 补丁/ 并改成规范名。"""
        files = [os.path.abspath(f) for f in files]
        for f in files:
            if not os.path.exists(f): raise ProjectError(f'补丁文件不存在：{f}')
        no = d['计数']['补丁'] + 1
        segs, names = [], []
        for k, f in enumerate(files):
            ext = os.path.splitext(f)[1].lower() or '.mp4'
            seg = k + 1 if len(files) > 1 else None
            fn = naming.patch_name(d['镜号'], no, seg, ext, date)
            dst = os.path.join(self.dir, '补丁', fn)
            if os.path.exists(dst): raise ProjectError(f'补丁目标文件已存在：{dst}')
            shutil.copy2(f, dst)
            st = starts[k] if starts else None
            segs.append({'文件': f'补丁/{fn}', '原名': os.path.basename(f), '原路径': f, '起点': st})
            names.append(fn)
        p = {'名字': name or f'补丁{no:02d}', '编号': no, '段': segs, '变换': None, **copy.deepcopy(DEFAULT_PATCH)}
        d['补丁'].append(p)
        d['计数']['补丁'] = no
        return {'补丁': len(d['补丁']) - 1, '编号': no, '文件': names}

    def _cmd_param_set(self, d, path, value):
        """改一个参数。path 用点分：补丁.0.替换区、出片.压缩.码率、工作区。value 是 JSON 值。"""
        keys = [int(k) if k.lstrip('-').isdigit() else k for k in path.split('.')]
        if keys[0] in PROTECTED:
            raise ProjectError(f'「{keys[0]}」由软件维护，不能直接改')
        if keys[0] == '镜号':
            if len(keys) > 1: raise ProjectError('镜号是字符串')
            safe_name(value, '镜号', allow_hash=True)
        if keys[0] == '补丁' and (len(keys) <= 2 or (len(keys) == 3 and keys[2] == '段')
                                  or any(k in ('文件', '原名', '原路径', '编号') for k in keys)):
            raise ProjectError('补丁和补丁文件只能通过 patch_import 加；参数（替换区、替换区遮罩、变换、段.N.起点、段.N.帧映射……）可以改')
        if keys[0] == '补丁' and keys[-1] == '替换区遮罩' and value is not None:
            try:
                nm, obj = parse_ref(value)
                a = self._asset(d, nm)
                if a.get('种类', '遮罩') != '遮罩': raise ProjectError(f'素材「{nm}」不是遮罩')
                obj_index(a, obj)
            except AssetError as e: raise ProjectError(str(e))
            d['格式'] = max(d['格式'], 3)
        if keys[0] == '补丁' and keys[-1] == '帧映射' and value is not None:
            if not isinstance(value, list) or not value or not all(isinstance(x, (int, float)) and x >= 0 for x in value):
                raise ProjectError('帧映射要是 ≥ 0 的数字列表（原片帧相对段起点 → 补丁段内帧号）')
        cur = d
        for k in keys[:-1]:
            cur = cur[k]
        old = cur.get(keys[-1]) if isinstance(cur, dict) else cur[keys[-1]]
        cur[keys[-1]] = value
        return {'path': path, '旧值': old}

    def _cmd_measure_apply(self, d, patch, report):
        """把测量报告（report = report.json 路径，相对工程或绝对）里的起点、空间映射填进补丁（多段时变换取各段平均），
        多段时补一个默认的交叉淡化。"""
        P = d['补丁'][patch]
        with open(self.path(report), encoding='utf-8') as f:
            report = json.load(f)
        segs = report.get('segments', [])
        bypath = {os.path.basename(s['path']): s for s in segs}
        got = []
        for s in P['段']:
            m = bypath.get(os.path.basename(s['文件']))
            if m is None: raise ProjectError(f'测量报告里没有这一段：{s["文件"]}')
            s['起点'] = int(m['start']); got.append(m)
        g = [m['geo'] for m in got]
        P['变换'] = {'缩放': float(sum(x['scale'] for x in g) / len(g)), '旋转': float(sum(x['rot_deg'] for x in g) / len(g)),
                   'tx': float(sum(x['tx'] for x in g) / len(g)), 'ty': float(sum(x['ty'] for x in g) / len(g))}
        if len(P['段']) > 1 and not P.get('交叉淡化'):
            k0 = [m['start'] for m in got]; n = [m['probe']['n'] for m in got]
            w, h = got[0]['probe']['w'], got[0]['probe']['h']
            P['交叉淡化'] = {'自动找': [[k0[k + 1] + 6, k0[k] + n[k] - 7] for k in range(len(got) - 1)],
                          '长度': 12, '比较区': [0, 0, w, h], '曲线': '线性'}
        return {'补丁': patch, '变换': P['变换'], '起点': [s['起点'] for s in P['段']],
                'warnings': report.get('warnings', [])}

    def _cmd_settings_apply(self, d, top, patches, settings=None):
        """旧设置单的参数一次写进来（settings_import 用）：top = 工作区 / 像素中心 / 出片，patches = [每个补丁除名字、段以外的键]。"""
        for k, v in top.items():
            if k in PROTECTED: raise ProjectError(f'「{k}」由软件维护')
            d[k] = v
        for i, q in enumerate(patches):
            for k, v in q.items():
                if k in ('名字', '段', '编号'): continue
                d['补丁'][i][k] = v
        d['来源设置单'] = settings
        return {'设置单': settings}

    def _cmd_measure_record(self, d, report, patch):
        d['测量'] = {'补丁': patch, '报告': report, '时间': _now()}

    def _cmd_version_add(self, d, file, job=None, V=None):
        v = max(d['计数']['成片'] + 1, int(V or 0))     # V：引擎为了不覆盖已有文件跳过的号（成片文件夹里有软件外做的 V1–V7）
        d['计数']['成片'] = v
        d['成片'].append({'V': v, '文件': file, '时间': _now(), '工程版本': self.rev, '任务': job})
        return {'V': v, '文件': file}

    def _restore(self, d, rev):
        with open(os.path.join(self.dir, '历史', f'v{rev:05d}.json'), encoding='utf-8') as f:
            prev = json.load(f)
        keep = {k: d[k] for k in KEEP_ON_UNDO if k in d}
        st = d['撤销']
        d.clear(); d.update(prev); upgrade(d); d.update(keep); d['撤销'] = st

    def _cmd_undo(self, d):
        """撤销上一步修改（可以连续撤销多步）：恢复到那一步之前的内容。编号、成片记录、导出档案不回退。"""
        st = d['撤销']
        if not st['可撤销']: raise ProjectError('没有可撤销的修改了')
        to = st['可撤销'].pop(); st['可重做'].append(self.rev)
        self._restore(d, to)
        return {'恢复到': to}

    def _cmd_redo(self, d):
        """重做刚撤销的那一步。撤销之后又做了别的修改，就不能再重做了。"""
        st = d['撤销']
        if not st['可重做']: raise ProjectError('没有可重做的')
        to = st['可重做'].pop(); st['可撤销'].append(self.rev)
        self._restore(d, to)
        return {'恢复到': to}

    # ---------- 提升画质（upscale.py） ----------
    def _cmd_upscale_set(self, d, params=None, reset=False):
        """改提升画质的设置（存进工程，可撤销）。params 只给要改的项：路线（人头模糊 / 全帧深度 / 原片）、模糊档 0–10（档 7 = 「模糊7」= σ5 @768 高，按高度换算）、
        模糊σ / 羽化σ（直接给 σ，盖过档位；null = 按档位）、人头 {来源: Vision | Haar, 配置: tracks.json 路径或内容, 人: [{编号, 涂, 边, 关键帧}], 椭圆: {宽, 高, 上移}}、
        范围 [入点, 出点]（含在内；null = 整条）、深度 {低分位, 高分位, 平滑, 上限}、平台（Seedance2.5 / Flow / H3）、编码 {crf, 预设}。reset = 先清回默认。"""
        from . import upscale
        cur = {} if reset else dict((d.get('提升画质') or {}).get('设置') or {})
        for k, v in (params or {}).items():
            if k not in upscale.DEFAULTS: raise ProjectError(f'提升画质没有「{k}」这一项（可设：{"、".join(upscale.DEFAULTS)}）')
            if k == '人头' and isinstance(v, dict) and v.get('来源') == 'Haar':
                try: v = {**v, '配置': upscale.load_haar(v.get('配置'))}
                except (OSError, KeyError, ValueError) as e: raise ProjectError(f'读不了 Haar 配置：{e}')
            if isinstance(v, dict) and isinstance(cur.get(k), dict) and k in ('深度', '编码'): cur[k] = {**cur[k], **v}
            else: cur[k] = v
        o = d['原片']
        try: _, der = upscale.check(upscale.merged(cur), o['宽'], o['高'], o['帧数'])
        except upscale.UpscaleError as e: raise ProjectError(str(e))
        old = (d.get('提升画质') or {}).get('设置')
        d['提升画质'] = {'设置': cur}
        return {'设置': cur, '派生': der, '旧值': old}

    def _cmd_upscale_record(self, d, record):
        """提升画质跑完后（引擎自己调用）：记一条出片记录。"""
        d.setdefault('提升画质记录', []).append(record)
        d['计数']['提升画质'] = max(d['计数'].get('提升画质', 0), record['编号'])
        return {'编号': record['编号']}

    def _cmd_upscale_stroke_add(self, d, stroke, frames=None, frame=None):
        """转深度「人头模糊+深度」手涂一笔模糊保护区（记录绘制帧号以支持逐帧跟踪；⇧ 擦除；可撤销）。"""
        from . import handmask as hm
        try: st = hm.norm_stroke(stroke)
        except (ValueError, TypeError) as e: raise ProjectError(f'模糊笔画不对：{e}')
        if frame is not None:
            self._frame_ok(d, int(frame))
            st['帧'] = int(frame)
        if frames is not None: st['范围'] = self._frames_range(d, frames)
        cur = dict((d.get('提升画质') or {}).get('设置') or {})
        lst = list(cur.get('模糊笔画') or [])
        lst.append(st)
        cur['模糊笔画'] = lst
        d['提升画质'] = {'设置': cur}
        return {'笔数': len(lst)}

    def _cmd_upscale_stroke_clear(self, d):
        """清空转深度手涂模糊保护区的全部笔画与跟踪缓存记录（可撤销）。"""
        cur = dict((d.get('提升画质') or {}).get('设置') or {})
        n = len(cur.get('模糊笔画') or [])
        cur.pop('模糊笔画', None)
        cur.pop('模糊跟踪', None)
        d['提升画质'] = {'设置': cur}
        return {'清掉': n}

    def _cmd_upscale_blur_track_apply(self, d, file, crop, frames_n, method, fingerprint, prompt_frames=None, elapsed=None):
        """转深度手涂模糊区跟踪完后登记结果（引擎自己调用，可撤销）。"""
        rel = self._rel(file)
        cur = dict((d.get('提升画质') or {}).get('设置') or {})
        cur['模糊跟踪'] = {
            '文件': rel, '裁切': [int(v) for v in crop], '帧数': int(frames_n),
            '方法': str(method), '指纹': str(fingerprint),
            '提示帧': list(prompt_frames or []), '用时': elapsed,
        }
        d['提升画质'] = {'设置': cur}
        return {'模糊跟踪': cur['模糊跟踪']}

    # ---------- 补丁时间（用哪几帧、整体挪几帧） ----------
    def _cmd_patch_range(self, d, patch, range=None, shift=0, clear=False):
        """补丁在时间上怎么用（时间轴上拖、智能体都走这个，可撤销）：range = [起, 止]（原片帧号，含在内）= 补丁只覆盖原片这几帧，范围外原片原样；
        clear = 去掉范围（整段都用）；shift = 整体挪几帧（正数往后）：各段起点、范围、淡入淡出一起挪。"""
        if not 0 <= int(patch) < len(d['补丁']): raise ProjectError(f'没有第 {patch} 个补丁（共 {len(d["补丁"])} 个）')
        p = d['补丁'][int(patch)]; N = d['原片']['帧数']
        old = {'范围': p.get('范围'), '起点': [s.get('起点') for s in p['段']]}
        k = int(shift or 0)
        if k:
            if any(s.get('起点') is None for s in p['段']): raise ProjectError('补丁还没定起点（先求解），不能整体挪')
            for s in p['段']: s['起点'] += k
            for key in ('范围', '淡出', '淡入'):
                if p.get(key): p[key] = [p[key][0] + k, p[key][1] + k]
        if clear: p['范围'] = None
        elif range is not None:
            a, b = int(range[0]), int(range[1])
            if not 0 <= a <= b < N: raise ProjectError(f'范围 {a}–{b} 不在原片 0–{N - 1} 里')
            p['范围'] = [a, b]
        if p.get('范围'):
            a, b = p['范围']
            p['范围'] = [max(0, a), min(N - 1, b)]
            if p['范围'][0] > p['范围'][1]: raise ProjectError('挪完补丁整个出了原片')
        return {'补丁': int(patch), '范围': p.get('范围'), '起点': [s.get('起点') for s in p['段']], '旧值': old}

    # ---------- 音频 ----------
    def _cmd_audio_set(self, d, file=None, start=0.0):
        """原片没音轨（或要换音频）时设一个音频文件。start = 原片第 0 帧对应音频文件的第几秒（默认 0：这一镜自己的音频）。
        file 不给 = 去掉，导出时用原片自己的音轨。"""
        extracted = None
        if file:
            file = os.path.abspath(file)
            if not os.path.exists(file): raise ProjectError(f'音频文件不存在：{file}')
            if not audio_streams(file): raise ProjectError(f'这个文件里没有音轨：{file}')
            if has_video(file):           # 给的是视频：只把第一条音轨原样提出来（不转码）存进 工程/音频/，画面不要
                file = extracted = self._extract_audio(file)
        if float(start) < 0: raise ProjectError('音频起点不能是负数')
        old = {'音频': d.get('音频'), '音频起点': d.get('音频起点', 0.0)}
        d['音频'], d['音频起点'] = file or None, float(start)
        d['音频相对'] = os.path.relpath(file, self.dir) if file else None
        return {'旧值': old, **({'从视频提取': extracted} if extracted else {})}

    def _extract_audio(self, video):
        codec = audio_codec(video)
        ext = {'aac': '.m4a', 'alac': '.m4a', 'mp3': '.mp3', 'flac': '.flac'}.get(codec, '.wav' if codec.startswith('pcm_') else '.mka')
        os.makedirs(os.path.join(self.dir, '音频'), exist_ok=True)
        base = os.path.splitext(os.path.basename(video))[0]
        out = os.path.join(self.dir, '音频', base + '_音轨' + ext); k = 2
        while os.path.exists(out): out = os.path.join(self.dir, '音频', f'{base}_音轨{k}{ext}'); k += 1
        r = subprocess.run(['ffmpeg', '-v', 'error', '-i', video, '-map', '0:a:0', '-vn', '-c:a', 'copy', out], capture_output=True, text=True)
        if r.returncode or not os.path.exists(out): raise ProjectError(f'从视频里提音轨失败：{r.stderr.strip()[:300]}')
        return out

    # ---------- 导出框、颜色块 ----------
    def _box(self, d, box):
        for b in d['导出框']:
            if b['编号'] == box: return b
        raise ProjectError(f'没有编号 {box} 的导出框（现有：{[b["编号"] for b in d["导出框"]]}）')

    def _block(self, d, block):
        for b in d['导出框']:
            for c in b['颜色块']:
                if c['编号'] == block: return b, c
        raise ProjectError(f'没有编号 {block} 的颜色块')

    def _frame_ok(self, d, n, what='帧号'):
        N = d['原片']['帧数']
        if not isinstance(n, int) or not 0 <= n < N: raise ProjectError(f'{what} {n} 不在 0–{N - 1} 里')
        return n

    def _cmd_box_add(self, d, orient, rect, name=None):
        """加一个导出框。orient = 竖 / 横；rect = [x, y, 宽(, 高)] 原片像素，比例按方向自动锁定（宽取 9 或 16 的整数倍）。"""
        o = d['原片']
        try: box = boxes.norm_box(orient, rect, o['宽'], o['高'])
        except ValueError as e: raise ProjectError(str(e))
        no = d['计数']['导出框'] + 1
        d['计数']['导出框'] = no
        d['导出框'].append({'编号': no, '名字': name or f'导出框{no}', '方向': orient, '框': box,
                         '入点': None, '出点': None, '颜色块': []})
        return {'导出框': no, '框': box, '放大倍数': round(boxes.zoom_of(box, orient), 4)}

    def _cmd_box_set(self, d, box, rect=None, orient=None, name=None, **kw):
        """改导出框：rect 移动 / 缩放（比例锁定）；orient 换方向（不给 rect 时中心不动）；name 改名；
        in_frame / out_frame 设入点、出点（包含在内的帧号，传 null 清掉 = 整条）。颜色块在原片坐标上，不跟着框走。"""
        bad = set(kw) - {'in_frame', 'out_frame'}
        if bad: raise ProjectError(f'box_set 不认识的参数：{sorted(bad)}')
        b = self._box(d, box); o = d['原片']
        try:
            if orient and orient != b['方向'] and rect is None:
                b['框'] = boxes.reorient(b['框'], orient, o['宽'], o['高'])
            elif rect is not None or orient:
                b['框'] = boxes.norm_box(orient or b['方向'], rect if rect is not None else b['框'], o['宽'], o['高'])
        except ValueError as e: raise ProjectError(str(e))
        if orient: b['方向'] = orient
        if name: b['名字'] = name
        for k, f in (('in_frame', '入点'), ('out_frame', '出点')):
            if k in kw: b[f] = None if kw[k] is None else self._frame_ok(d, kw[k], f)
        if b['入点'] is not None and b['出点'] is not None and b['出点'] < b['入点']:
            raise ProjectError(f'出点 {b["出点"]} 在入点 {b["入点"]} 前面')
        return {'导出框': box, '框': b['框'], '放大倍数': round(boxes.zoom_of(b['框'], b['方向']), 4),
                '入点': b['入点'], '出点': b['出点']}

    def _cmd_box_remove(self, d, box):
        """删掉导出框（连同里面的颜色块）。编号不再用。"""
        b = self._box(d, box)
        d['导出框'].remove(b)
        return {'导出框': box, '颜色块': [c['编号'] for c in b['颜色块']]}

    def _color(self, color):
        if color not in boxes.COLORS: raise ProjectError(f'颜色只能是 {" / ".join(boxes.COLORS)}，不是「{color}」')
        return color

    def _rect(self, rect):
        try: return boxes.norm_rect(rect)
        except (ValueError, TypeError) as e: raise ProjectError(f'颜色块位置不对（要 [x, y, 宽, 高]）：{e}')

    def _cmd_block_add(self, d, box, color, rect=None, frame=None, mask=None, face=False):
        """在导出框里加一块颜色块：color = 红 / 黑 / 绿，rect = [x, y, 宽, 高] 原片坐标。
        frame 不给 = 整段固定；给了 = 从这一帧起是关键帧（以后在别的帧 key_set 就跟着走）。
        mask 给了 = 按遮罩涂（形状跟着遮罩逐帧变，不用 rect、关键帧）：{"引用": ["素材名#对象", ...], "外扩", "补洞", "羽化", "门槛", "换帧"}（见 maskpaint.py）。
        face = true：人脸涂绿（按工程「人脸」里要涂的人，每帧涂椭圆；先跑 face 任务找脸，见 face.py）。"""
        b = self._box(d, box)
        no = d['计数']['颜色块'] + 1
        if face:
            if not d.get('人脸'): raise ProjectError('还没找脸：先跑 face 任务（人脸涂绿）')
            d['计数']['颜色块'] = no
            b['颜色块'].append({'编号': no, '颜色': self._color(color), '关键帧': [{'帧': None, '框': [0, 0, 1, 1]}], '人脸': {}})
            self._face_refresh(d)
            return {'颜色块': no, '导出框': box, '外接框': b['颜色块'][-1]['关键帧'][0]['框']}
        if mask is not None:
            mk, bbox = self._mask_block(d, mask)
            d['计数']['颜色块'] = no
            b['颜色块'].append({'编号': no, '颜色': self._color(color), '关键帧': [{'帧': None, '框': bbox}], '遮罩': mk})
            return {'颜色块': no, '导出框': box, '外接框': bbox}
        if rect is None: raise ProjectError('颜色块要给 rect（矩形）或 mask（按遮罩涂）')
        if frame is not None: self._frame_ok(d, frame)
        d['计数']['颜色块'] = no
        b['颜色块'].append({'编号': no, '颜色': self._color(color), '关键帧': [{'帧': frame, '框': self._rect(rect)}]})
        return {'颜色块': no, '导出框': box}

    def _mask_block(self, d, mask):
        """核对按遮罩涂的设置，算全段外接框。"""
        from . import maskpaint
        refs = mask.get('引用') or []
        if not refs: raise ProjectError('按遮罩涂要给「引用」：["素材名#对象", ...]')
        bad = set(mask) - set(maskpaint.DEFAULT) - {'引用'}
        if bad: raise ProjectError(f'按遮罩涂不认识：{sorted(bad)}（可用：引用、{"、".join(maskpaint.DEFAULT)}）')
        arrs, crop = [], None
        for r in refs:
            try:
                name, obj = parse_ref(r); a = self._asset(d, name); j = obj_index(a, obj)
            except AssetError as e: raise ProjectError(str(e))
            if a['种类'] != '遮罩' or a.get('倍数', 1) != 1: raise ProjectError(f'「{r}」要是原分辨率的遮罩素材')
            if crop is not None and a['裁切'] != crop: raise ProjectError('几份遮罩要在同一个裁切上')
            crop = a['裁切']; arrs.append((__import__('numpy').load(self.path(a['文件']), mmap_mode='r'), j))
        try: bbox = maskpaint.union_bbox(arrs, crop, mask)
        except ValueError as e: raise ProjectError(str(e))
        return {'引用': list(refs), **{k: mask[k] for k in maskpaint.DEFAULT if k in mask}}, bbox

    def _cmd_block_set(self, d, block, color=None, rect=None, mask=None, model=None):
        """改颜色块：color 换颜色；rect 给了 = 整段固定在这个位置（原来的关键帧、跟踪结果全部去掉）。
        mask = 按遮罩涂 / 手画遮罩的涂法：{"外扩": 4, "补洞": true, "羽化": 0.7}（只给要改的）。
        model = 手画遮罩下次跟踪用的 SAM 2.1 模型：大 / 中 / 小（已有的跟踪结果不变，重新跟踪才用新模型）。"""
        _, c = self._block(d, block)
        if color: c['颜色'] = self._color(color)
        if model is not None:
            from .sam import MODELS
            if not c.get('手画'): raise ProjectError('只有手画遮罩能选跟踪模型')
            if model not in MODELS: raise ProjectError(f'模型只能是 {" / ".join(MODELS)}，不是「{model}」')
            c['手画']['模型'] = model
        if mask is not None:
            if not c.get('遮罩'): raise ProjectError('矩形颜色块没有涂法可改（mask 只用在按遮罩涂、手画遮罩的颜色块）')
            from . import maskpaint
            bad = set(mask) - {'外扩', '补洞', '羽化'}
            if bad: raise ProjectError(f'涂法只能改 外扩、补洞、羽化，不认识 {sorted(bad)}')
            if '外扩' in mask and not 0 <= int(mask['外扩']) <= 64: raise ProjectError('外扩要在 0–64 像素')
            if '羽化' in mask and not 0 <= float(mask['羽化']) <= 4: raise ProjectError('羽化要在 0–4')
            sp = {**c['遮罩'], **{k: (int(v) if k == '外扩' else bool(v) if k == '补洞' else float(v)) for k, v in mask.items()}}
            if c.get('手画'): c['遮罩'] = sp; c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
            else:
                mk, bbox = self._mask_block(d, {k: v for k, v in sp.items() if k in maskpaint.DEFAULT or k == '引用'})
                c['遮罩'] = mk; c['关键帧'] = [{'帧': None, '框': bbox}]
        if rect is not None and (c.get('遮罩') or c.get('人脸') not in (None, False)): raise ProjectError('按遮罩涂 / 人脸涂绿的颜色块不用 rect：要换形状就删掉重加')
        if rect is not None:
            c['关键帧'] = [{'帧': None, '框': self._rect(rect)}]
            c.pop('跟踪', None)
        return {'颜色块': block, '颜色': c['颜色'], '关键帧数': len(boxes.timed_keys(c))}

    # ---------- 手画遮罩（handmask.py） ----------
    def _hand_bbox(self, c):
        """手画块的外接框（界面画它，认补丁、核心区也用它）：跟踪结果全段 ∪ 每个提示帧画的形状，加外扩余量。"""
        from . import handmask as hm
        h = c['手画']; b = (h.get('跟踪') or {}).get('范围框') if hm.tracked(c) else None
        for k in hm.keys(h): b = hm.union(b, hm.raw_box(hm.prompt_mask(h, k, self.path), h['裁切']))
        if b is None: return list(c['关键帧'][0]['框'])            # 擦光了：框不动
        return hm.padded(b, h['裁切'], c['遮罩'])

    def _cmd_stroke_add(self, d, frame, stroke, block=None, box=None, color=None):
        """手画遮罩加一笔（用户用笔刷画）：stroke = {"粗": 笔刷直径, "擦": false, "点": [[x, y], ...]}（原片像素），frame = 画在哪一帧。
        block 不给 = 在导出框 box 里新建一块手画遮罩（color = 红 / 黑 / 绿）；给了 = 加到这一块上（擦 = 擦掉前面画的）。
        跟踪过的块在别的帧画 = 那一帧成了修正帧：从那一帧的跟踪结果开始加减。画好用 hand_track 任务跟踪（SAM 2），才会逐帧跟着走。"""
        from . import handmask as hm
        self._frame_ok(d, frame)
        try: s = hm.norm_stroke(stroke)
        except (ValueError, TypeError) as e: raise ProjectError(f'笔画不对：{e}')
        new = block is None
        if new:
            if box is None: raise ProjectError('新的一块手画遮罩要给 box（画在哪个导出框里）')
            if s['擦']: raise ProjectError('新的一块第一笔不能是擦')
            b = self._box(d, box)
            no = d['计数']['颜色块'] + 1; d['计数']['颜色块'] = no
            crop = hm.crop_for(b['框'], d['原片']['宽'], d['原片']['高'])
            c = {'编号': no, '颜色': self._color(color or '绿'), '关键帧': [{'帧': None, '框': [crop[0], crop[1], 1, 1]}],
                 '遮罩': {'引用': [], **hm.DEFAULT}, '手画': {'裁切': crop, '提示帧': {}}}
            b['颜色块'].append(c); block = no
        else:
            _, c = self._block(d, block)
            if not c.get('手画'): raise ProjectError(f'颜色块 {block} 不是手画遮罩（矩形用 block_set / key_set，按遮罩涂的不能画）')
            if color: c['颜色'] = self._color(color)
        h = c['手画']; key = str(int(frame))
        if key not in h['提示帧']:
            if hm.tracked(c):        # 修正帧：从这一帧的跟踪结果开始（记当时的文件，重跟不会覆盖）
                a = self._asset(d, c['遮罩']['引用'][0].rsplit('#', 1)[0])
                h['提示帧'][key] = {'底': {'文件': a['文件'], '帧': int(frame), '裁切': list(a['裁切'])}, '笔画': []}
            elif h['提示帧']:        # 没跟踪过、在别的帧画：先抄一份这一帧现在显示的形状
                h['提示帧'][key] = copy.deepcopy(h['提示帧'][str(hm.nearest_key(h, int(frame)))])
            else: h['提示帧'][key] = {'底': None, '笔画': []}
        h['提示帧'][key]['笔画'].append(s)
        h['提示帧'] = {k: h['提示帧'][k] for k in sorted(h['提示帧'], key=int)}
        # 画到裁切外面了：裁切跟着扩大（画在哪里颜色就在哪里；导出只涂导出框里的部分）
        h['裁切'] = hm.grow_crop(h['裁切'], [x for e in h['提示帧'].values() for x in e['笔画']], d['原片']['宽'], d['原片']['高'])
        bx, by, bw, bh = next(b for b in d['导出框'] if c in b['颜色块'])['框']
        P = s['点']; r = s['粗'] / 2
        outside = min(p[0] for p in P) - r < bx or min(p[1] for p in P) - r < by or max(p[0] for p in P) + r > bx + bw or max(p[1] for p in P) + r > by + bh
        h['旧了'] = hm.stale(c)
        c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
        d['格式'] = max(d['格式'], 4)
        return {'颜色块': block, '新建': new, '帧': int(frame), '笔数': len(h['提示帧'][key]['笔画']),
                '提示帧': [int(k) for k in h['提示帧']], '外接框': c['关键帧'][0]['框'], '跟踪旧了': hm.stale(c),
                **({'提醒': f'这一笔有画到导出框 {next(b["编号"] for b in d["导出框"] if c in b["颜色块"])} 外面：导出时只涂框里的部分'} if outside else {})}

    def _cmd_stroke_clear(self, d, block, frame):
        """清掉手画遮罩第 frame 帧画的全部笔画（这一帧不再是提示帧）。最后一个提示帧不能清：要去掉整块用 block_remove。"""
        from . import handmask as hm
        _, c = self._block(d, block)
        h = c.get('手画')
        if not h: raise ProjectError(f'颜色块 {block} 不是手画遮罩')
        if str(int(frame)) not in h['提示帧']: raise ProjectError(f'第 {frame} 帧没有画过（提示帧：{hm.keys(h)}）')
        if len(h['提示帧']) == 1: raise ProjectError('这是最后一个提示帧：要去掉整块用 block_remove')
        del h['提示帧'][str(int(frame))]
        h['旧了'] = hm.stale(c)
        c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
        return {'颜色块': block, '提示帧': hm.keys(h), '跟踪旧了': hm.stale(c)}

    def _cmd_hand_point_add(self, d, frame, point, neg=False, block=None, box=None, color=None):
        """给遮罩颜色块手动点选跟踪锚点（正点 = 要跟的目标部位；neg=True 排除点 = 紧挨着不能吃进去的背景/旁人）：
        不仅可用 SAM 2 点提示直接扣出精准边缘，还会启动光流锚点防跑飞栓绳锁住目标连通域。block 不给时在导出框 box 里新建一块遮罩块。"""
        from . import handmask as hm
        self._frame_ok(d, frame)
        W, H = d['原片']['宽'], d['原片']['高']
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ProjectError('跟踪点要传 [x, y] 原片像素坐标')
        pt = [round(min(max(0.0, float(point[0])), W - 1.0), 1), round(min(max(0.0, float(point[1])), H - 1.0), 1)]
        new = block is None
        if new:
            if box is None: raise ProjectError('新建点选遮罩要给 box（所在导出框编号）')
            b = self._box(d, box)
            no = d['计数']['颜色块'] + 1; d['计数']['颜色块'] = no
            crop = hm.crop_for(b['框'], W, H)
            c = {'编号': no, '颜色': self._color(color or '绿'), '关键帧': [{'帧': None, '框': [crop[0], crop[1], 1, 1]}],
                 '遮罩': {'引用': [], **hm.DEFAULT}, '手画': {'裁切': crop, '提示帧': {}}}
            b['颜色块'].append(c); block = no
        else:
            _, c = self._block(d, block)
            if not c.get('手画'): raise ProjectError(f'颜色块 {block} 不是手画/点选遮罩块')
            if color: c['颜色'] = self._color(color)
        h = c['手画']; key = str(int(frame))
        if key not in h['提示帧']:
            h['提示帧'][key] = {'底': None, '笔画': [], '点': [], '排除': []}
        e = h['提示帧'][key]
        field = '排除' if neg else '点'
        e.setdefault(field, []).append(pt)
        h['提示帧'] = {k: h['提示帧'][k] for k in sorted(h['提示帧'], key=int)}
        h['裁切'] = hm.grow_crop(h['裁切'], [{'粗': 36.0, '擦': False, '点': [pt]}], W, H)
        h['旧了'] = hm.stale(c)
        c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
        d['格式'] = max(d['格式'], 4)
        return {'颜色块': block, '新建': new, '帧': int(frame), '正点数': len(e.get('点') or []),
                '排除点数': len(e.get('排除') or []), '提示帧': [int(k) for k in h['提示帧']]}

    def _cmd_hand_point_clear(self, d, block, frame=None):
        """清掉遮罩颜色块在指定帧（不传 frame = 全部提示帧）的跟踪锚点与排除点；若该块无任何笔画/底仅靠点创建，清光后自动移除空块。"""
        from . import handmask as hm
        b, c = self._block(d, block)
        h = c.get('手画')
        if not h: raise ProjectError(f'颜色块 {block} 不是手画/点选遮罩块')
        ks = [str(int(frame))] if frame is not None else list(h['提示帧'].keys())
        for k in ks:
            if k not in h['提示帧']: continue
            e = h['提示帧'][k]
            e.pop('点', None); e.pop('排除', None)
            if not e.get('笔画') and not e.get('底') and len(h['提示帧']) > 1:
                del h['提示帧'][k]
        if all(not e.get('笔画') and not e.get('底') and not e.get('点') and not e.get('排除') for e in h['提示帧'].values()):
            b['颜色块'] = [x for x in b['颜色块'] if x['编号'] != block]
            return {'颜色块': block, '已移除空块': True, '提示帧': []}
        h['旧了'] = hm.stale(c)
        c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
        return {'颜色块': block, '提示帧': hm.keys(h)}

    # ---------- 替换区修改、审核（2026-10-21：软件定替换区，人整段看一遍预览，不对的地方用笔刷改）----------
    def _patch(self, d, patch):
        if not isinstance(patch, int) or not 0 <= patch < len(d['补丁']): raise ProjectError(f'没有补丁 {patch}（有 0–{len(d["补丁"]) - 1}）')
        return d['补丁'][patch]

    def _frames_range(self, d, frames):
        if frames is None: return None
        if not isinstance(frames, (list, tuple)) or len(frames) != 2: raise ProjectError('frames 要写成 [起, 止]（不给 = 整段）')
        a, b = (self._frame_ok(d, int(v), '范围的帧号') for v in frames)
        if a > b: raise ProjectError(f'范围 [{a}, {b}]：起要 ≤ 止')
        return [a, b]

    def _cmd_region_stroke_add(self, d, patch, stroke, frames=None):
        """替换区加减一笔（人工审核时用户用笔刷改）：stroke = {"粗": 笔刷直径, "擦": false, "点": [[x, y], ...]}（原片像素）；
        擦 = 从替换区减掉。frames = [起, 止] 只改这几帧（头尾各 4 帧渐变），不给 = 整段。自动替换区重新求解时，这些笔画保留。
        加的部分只在补丁画面里算（外面补丁没有画面）；改完重出预览看。"""
        from . import handmask as hm
        p = self._patch(d, patch)
        try: st = hm.norm_stroke(stroke)
        except (ValueError, TypeError) as e: raise ProjectError(f'笔画不对：{e}')
        st['范围'] = self._frames_range(d, frames)
        p.setdefault('替换区修改', []).append(st)
        d['格式'] = max(d['格式'], 5)
        return {'补丁': patch, '笔数': len(p['替换区修改']), '范围': st['范围']}

    def _cmd_region_stroke_clear(self, d, patch, frames='全部'):
        """清掉替换区修改：frames = "全部"（默认）/ null（只清整段的笔画）/ [起, 止]（只清这一段的）。"""
        p = self._patch(d, patch)
        ed = p.get('替换区修改') or []
        if frames == '全部': keep = []
        else:
            r = self._frames_range(d, frames)
            keep = [e for e in ed if (e.get('范围') or None) != r]
        n = len(ed) - len(keep)
        if not n: raise ProjectError('没有要清的笔画')
        if keep: p['替换区修改'] = keep
        else: p.pop('替换区修改', None)
        return {'补丁': patch, '清掉': n, '还剩': len(keep)}

    def _cmd_region_track_stroke(self, d, patch, frame, stroke, model=None):
        """「整段·跟着人动」画一笔（用户在第 frame 帧画）：同一帧、同是加（或同是擦）的笔画合成一项；画好用 region_track 任务跟踪（SAM 2），
        之后每一帧按跟出来的形状加进 / 擦出替换区。没跟踪前先当整段不动的用。model = 大 / 中（默认）/ 小。"""
        from . import handmask as hm
        from .sam import MODELS
        p = self._patch(d, patch); self._frame_ok(d, frame)
        try: st = hm.norm_stroke(stroke)
        except (ValueError, TypeError) as e: raise ProjectError(f'笔画不对：{e}')
        if model is not None and model not in MODELS: raise ProjectError(f'模型只能是 {" / ".join(MODELS)}，不是「{model}」')
        items = p.setdefault('替换区跟踪', [])
        it = next((t for t in items if t['帧'] == frame and t['擦'] == st['擦'] and not t.get('跟踪')), None)
        if it is None:
            it = {'编号': max([t['编号'] for t in items], default=0) + 1, '帧': frame, '擦': st['擦'], '笔画': [], '模型': model or '中'}
            items.append(it)
        elif model: it['模型'] = model
        it['笔画'].append(st)
        d['格式'] = max(d['格式'], 5)
        return {'补丁': patch, '跟踪项': it['编号'], '笔数': len(it['笔画'])}

    def _cmd_region_track_remove(self, d, patch, item):
        """去掉一项「跟着人动」的修改。"""
        p = self._patch(d, patch)
        items = p.get('替换区跟踪') or []
        if not any(t['编号'] == item for t in items): raise ProjectError(f'补丁 {patch} 没有跟踪项 {item}')
        p['替换区跟踪'] = [t for t in items if t['编号'] != item]
        if not p['替换区跟踪']: p.pop('替换区跟踪')
        return {'补丁': patch, '去掉': item}

    def _cmd_region_track_apply(self, d, patch, item, file, crop, info):
        """跟踪完（引擎自己调用）：登记遮罩素材，这一项按它逐帧加减替换区。"""
        p = self._patch(d, patch)
        it = next((t for t in p.get('替换区跟踪') or [] if t['编号'] == item), None)
        if it is None: raise ProjectError(f'补丁 {patch} 没有跟踪项 {item}（跟踪时被删了）')
        name = f'替换区{p["编号"]}_{item}'
        self._cmd_asset_add(d, name, file, crop, objects=['遮罩'], gen={'方法': f'SAM 2.1 {info.get("模型", "中")}模型（替换区笔画当提示）', **info})
        it['跟踪'] = {'素材': name, **{k: info[k] for k in ('任务', '可疑', '模型', '用时', '笔数') if k in info}}
        return {'补丁': patch, '跟踪项': item, '素材': name, '可疑': info.get('可疑', [])}

    def _cmd_review_mark(self, d, preview_job=None, fingerprint=None, note=None):
        """记下「整段看过预览，没问题」（用户在界面上点）：fingerprint = 看的那条预览的合成设置指纹。
        之后合成设置又改了，指纹对不上 = 要重新看（出成片时只提醒、不拦）。"""
        d['审核'] = {'时间': _now(), '预览任务': preview_job, '指纹': fingerprint, **({'备注': note} if note else {})}
        return {'审核': d['审核']}

    def _cmd_hand_track_apply(self, d, block, file, crop, info):
        """手画遮罩跟踪完（引擎自己调用，来源记发起的人；可以撤销）：登记遮罩素材「手画N」，颜色块按它逐帧涂。"""
        _, c = self._block(d, block)
        if not c.get('手画'): raise ProjectError(f'颜色块 {block} 不是手画遮罩')
        name = f'手画{block}'
        self._cmd_asset_add(d, name, file, crop, objects=['遮罩'], gen={'方法': f'SAM 2.1 {info.get("模型", "大")}模型（手画遮罩当提示）', **info})
        c['遮罩']['引用'] = [f'{name}#遮罩']
        from . import handmask as hm
        c['手画']['跟踪'] = {'素材': name, **{k: info[k] for k in ('指纹', '任务', '可疑', '范围框', '面积中位', '帧数', '模型', '用时') if k in info}}
        c['手画']['旧了'] = hm.stale(c)
        c['关键帧'] = [{'帧': None, '框': self._hand_bbox(c)}]
        d['格式'] = max(d['格式'], 4)
        return {'颜色块': block, '素材': name, '可疑': info.get('可疑', []), '外接框': c['关键帧'][0]['框']}

    def _cmd_block_remove(self, d, block):
        b, c = self._block(d, block)
        b['颜色块'].remove(c)
        return {'颜色块': block, '导出框': b['编号']}

    def _cmd_key_set(self, d, block, frame, rect=None):
        """在第 frame 帧给颜色块打关键帧（已有就改）。rect 不给 = 用这一帧现在的位置（「打关键帧」按钮）。
        整段固定的块打第一个关键帧后就变成跟着走的块。"""
        _, c = self._block(d, block)
        if c.get('遮罩') or c.get('人脸') not in (None, False): raise ProjectError('按遮罩涂 / 人脸涂绿的颜色块跟着形状走，不打关键帧')
        self._frame_ok(d, frame)
        r = self._rect(rect) if rect is not None else [round(v, 2) for v in boxes.block_rect(c, frame)]
        ks = [k for k in c['关键帧'] if k['帧'] is not None and k['帧'] != frame]
        c['关键帧'] = sorted(ks + [{'帧': frame, '框': r}], key=lambda k: k['帧'])
        return {'颜色块': block, '帧': frame, '框': r, '关键帧数': len(c['关键帧'])}

    def _cmd_key_remove(self, d, block, frame):
        """删掉第 frame 帧的关键帧。删的是最后一个时，颜色块整段固定在那个位置。"""
        _, c = self._block(d, block)
        k = [k for k in c['关键帧'] if k['帧'] == frame]
        if not k: raise ProjectError(f'颜色块 {block} 在第 {frame} 帧没有关键帧')
        rest = [x for x in c['关键帧'] if x['帧'] != frame]
        c['关键帧'] = rest or [{'帧': None, '框': k[0]['框']}]
        return {'颜色块': block, '关键帧数': len(boxes.timed_keys(c))}

    def _cmd_track_apply(self, d, block, keys, info):
        """跟踪任务跑完后，把轨迹简化成的关键帧写进颜色块（引擎自己调用，来源记发起跟踪的人；可以撤销）。
        info 记跟踪点：帧、点、偏移（跟踪点相对颜色块左上角）、范围、可疑帧段。"""
        _, c = self._block(d, block)
        if c.get('遮罩') or c.get('人脸') not in (None, False): raise ProjectError('按遮罩涂 / 人脸涂绿的颜色块跟着形状走，不用跟踪点')
        ks = []
        for k in keys:
            self._frame_ok(d, k['帧'])
            ks.append({'帧': int(k['帧']), '框': self._rect(k['框'])})
        if not ks: raise ProjectError('跟踪结果是空的')
        c['关键帧'] = sorted(ks, key=lambda k: k['帧'])
        c['跟踪'] = info
        return {'颜色块': block, '关键帧数': len(ks), '可疑': info.get('可疑', [])}

    def _cmd_auto_apply(self, d, patch, params, report):
        """自动求解跑完后，把替换区、羽化、调色、清晰度、多段拼接一次写进补丁（引擎自己调用，来源记发起的人；可以撤销）。
        params 里值为 None 的键删掉。report 存在 补丁.自动（界面、智能体看）。"""
        p = d['补丁'][patch]
        for k, v in params.items():
            if k in ('名字', '段', '编号', '变换'): raise ProjectError(f'自动求解不能改「{k}」')
            if v is None: p.pop(k, None)
            else: p[k] = v
        p['自动'] = report
        return {'补丁': patch, '替换区': p.get('替换区'), '接缝可见度': report.get('接缝可见度')}

    def _cmd_solve_apply(self, d, patch, geometry, params, report):
        """一键求解跑完后一次写进补丁（引擎自己调用，来源记发起的人；可以撤销）：
        几何（各段起点、变换，认出来的段序；已知几何时还有核心区、生效范围、来源导出）+ 自动求解的参数 + 报告。"""
        p = d['补丁'][patch]
        order = geometry['段序']
        if sorted(order) != list(range(len(p['段']))): raise ProjectError(f'段序不对：{order}')
        p['段'] = [p['段'][i] for i in order]
        for s, st, tv in zip(p['段'], geometry['起点'], geometry['段变换']):
            s['起点'] = int(st)
            if tv: s['变换'] = tv
            else: s.pop('变换', None)
        p['变换'] = geometry['变换']
        for k, gk in (('核心区', '核心区'), ('范围', '范围'), ('来源导出', '来源导出')):
            if geometry.get(gk) is not None: p[k] = geometry[gk]
            else: p.pop(k, None)
        for k, v in params.items():
            if k in ('名字', '段', '编号', '变换'): raise ProjectError(f'自动求解不能改「{k}」')
            if v is None: p.pop(k, None)
            else: p[k] = v
        if len(p['段']) == 1: p.pop('交叉淡化', None)
        p['自动'] = report
        return {'补丁': patch, '对齐方式': geometry['方式'], '起点': geometry['起点'], '替换区': p.get('替换区'),
                '接缝可见度': report.get('接缝可见度')}

    def _cmd_export_record(self, d, record):
        """导出任务跑完后登记导出档案（引擎自己调用）。编号由引擎在改文件名时定好，这里核对后占用。"""
        no = record['编号']
        if no != d['计数']['导出'] + 1: raise ProjectError(f'导出编号 {no} 不对（应为 {d["计数"]["导出"] + 1}）')
        d['计数']['导出'] = no
        d['导出档案'].append(record)
        return {'导出': no, '文件': [s['文件'] for s in record['段']]}

    # ---------- 人脸涂绿（face.py） ----------
    def face_model(self, d=None):
        """工程「人脸」+ 检测文件 → face.Model（每个人逐帧的脸、要涂的椭圆）。"""
        from . import face
        d = d or self.data
        f = d.get('人脸')
        if not f: raise ProjectError('还没找脸：先跑 face 任务（人脸涂绿）')
        o = d['原片']
        return face.model(f, self.path(f['检测']), o['帧数'], o['宽'], o['高'])

    def _face_refresh(self, d):
        """人脸设置改了：人脸颜色块的外接框（界面画框、认补丁「颜色块以外比」用）按全段要涂的椭圆重算，裁在导出框里。"""
        blocks = [(b, c) for b in d['导出框'] for c in b['颜色块'] if c.get('人脸') not in (None, False)]
        if not blocks: return
        bb = self.face_model(d).bbox()
        for b, c in blocks:
            x, y, w, h = b['框']
            r = bb and [max(x, bb[0]), max(y, bb[1]), min(x + w, bb[0] + bb[2]), min(y + h, bb[1] + bb[3])]
            c['关键帧'] = [{'帧': None, '框': [r[0], r[1], r[2] - r[0], r[3] - r[1]] if r and r[2] > r[0] and r[3] > r[1] else [x, y, 1, 1]}]
        d['格式'] = max(d['格式'], 6)

    def _cmd_face_apply(self, d, file, info, box=None):
        """找脸任务跑完（引擎自己调用，来源记发起的人；可以撤销）：登记检测结果，每个人默认都涂、边「自动」、标准椭圆（重新找脸 = 设置重来）。
        box 给了、这个导出框里还没有人脸颜色块：加一块绿的。"""
        from . import face
        rel = self._rel(file)
        tracks = face.link(face.load_det(self.path(rel)), d['原片']['高'])
        d['人脸'] = {'检测': rel, '椭圆': dict(face.SIZES['标准']), '人': face.people_default(tracks),
                   **({'导出框': box} if box is not None else {}),
                   **{k: info[k] for k in ('任务', '检测用时', '帧数', '有脸帧') if k in info}}
        added = None
        if box is not None:
            b = self._box(d, box)
            existing = next((c for c in b['颜色块'] if c.get('人脸') not in (None, False)), None)
            if existing is None:
                added = self._cmd_block_add(d, box, '绿', face=True)['颜色块']
            else:
                added = existing['编号']
        self._face_refresh(d)
        return {'人数': len(tracks), '人': self.face_model(d).summary(), **({'颜色块': added} if added else {})}

    def _cmd_face_set(self, d, person=None, paint=None, side=None, keys=None, size=None, ellipse=None):
        """改人脸涂绿：person = 第几个人（编号，从左到右 1、2、3…；不给 = 全局，只能改 size / ellipse）。
        paint = 涂 / 不涂；side = 边：自动 / 左 / 右 / 无（半张脸在画面边上时，中心按哪条边定；无 = 不修正）；
        keys = 关键帧 [[帧, 中心x, 中心y 或 null], ...]（进出画时手动给位置，[] = 清掉、回到自动）；
        size = 标准（0.60/0.74/0.08）/ 大（0.72/0.80/0.10，低头露额角的）；ellipse = {"宽", "高", "上移"}（× 脸框宽）。"""
        from . import face
        f = d.get('人脸')
        if not f: raise ProjectError('还没找脸：先跑 face 任务（人脸涂绿）')
        if size is not None and size not in face.SIZES: raise ProjectError(f'大小只能是 {" / ".join(face.SIZES)}，不是「{size}」')
        if ellipse is not None:
            bad = set(ellipse) - {'宽', '高', '上移'}
            if bad: raise ProjectError(f'椭圆只认 宽、高、上移，不认识 {sorted(bad)}')
            ellipse = {k: float(v) for k, v in ellipse.items()}
            if any(not 0 < ellipse.get(k, 0.5) <= 2 for k in ('宽', '高')) or not -1 <= ellipse.get('上移', 0) <= 1:
                raise ProjectError('椭圆的宽、高要在 0–2，上移在 −1–1（都是脸框宽的倍数）')
        if person is None:
            if paint is not None or side is not None or keys is not None: raise ProjectError('涂不涂、边、关键帧要给 person（第几个人）')
            if size is not None: f['椭圆'] = dict(face.SIZES[size])
            if ellipse is not None: f['椭圆'].update(ellipse)
        else:
            p = next((x for x in f['人'] if x['编号'] == person), None)
            if p is None: raise ProjectError(f'没有第 {person} 个人（有 {[x["编号"] for x in f["人"]]}）')
            if paint is not None: p['涂'] = bool(paint)
            if side is not None:
                if side not in face.SIDES: raise ProjectError(f'边只能是 {" / ".join(face.SIDES)}，不是「{side}」')
                p['边'] = side
            if keys is not None:
                ks = []
                for k in keys:
                    if len(k) != 3: raise ProjectError('关键帧要写成 [帧, 中心x, 中心y 或 null]')
                    ks.append([self._frame_ok(d, int(k[0])), round(float(k[1]), 1), None if k[2] is None else round(float(k[2]), 1)])
                p['关键帧'] = sorted(ks)
            if size is not None:
                p['大小'] = size; p.pop('椭圆', None)
            if ellipse is not None: p['椭圆'] = {**p.get('椭圆', {}), **ellipse}
        self._face_refresh(d)
        m = self.face_model(d)
        return {'人': m.summary() if person is None else [x for x in m.summary() if x['编号'] == person]}

    # ---------- 素材、工序（0.5） ----------
    def _asset(self, d, name):
        for a in d.get('素材') or []:
            if a['名字'] == name: return a
        raise ProjectError(f'没有叫「{name}」的素材（有 {[a["名字"] for a in d.get("素材") or []]}）')

    def _rel(self, f):
        f = os.path.abspath(self.path(f))
        return os.path.relpath(f, self.dir) if f.startswith(self.dir + os.sep) else f

    def _put_rel(self, rec):
        """工程外的素材文件也记相对路径（搬家时按它找）。"""
        if os.path.isabs(rec['文件']): rec['相对'] = os.path.relpath(rec['文件'], self.dir)
        if rec.get('来源') and os.path.isabs(rec['来源']): rec['来源相对'] = os.path.relpath(rec['来源'], self.dir)
        return rec

    def _cmd_asset_add(self, d, name, file, crop, objects=None, picture='原片', kind='遮罩', note=None, gen=None, scale=1, ref=None):
        """登记一份素材（现在只有遮罩）：file = .npy（帧, 对象, 高, 宽）uint8，crop = [x, y, 宽, 高] 原片坐标，objects = 对象名字，
        picture = 在什么画面上做的（原片 / 补丁:名字），scale = 遮罩比裁切小几倍（默认 1）。同名的换成新的（工序按名字引用，跟着用新的）。软件外做的文件留在原处。"""
        if kind not in ('遮罩', '参考片', '抠像'): raise ProjectError('素材只有「遮罩」「参考片」「抠像」三种')
        safe_name(name, '素材名')
        if kind == '抠像':           # file = Fusion 渲的 EXR 文件夹（dk_0000.exr…），ref = {幕色, 低阈, 实心遮罩…}
            try: nf = check_key_dir(self.path(file), d['原片']['帧数'])
            except AssetError as e: raise ProjectError(str(e))
            rec = {'名字': name, '种类': kind, '文件': self._rel(file), '裁切': [0, 0, d['原片']['宽'], d['原片']['高']], '帧数': nf,
                   **(ref or {}), '生成': gen, '备注': note}
            return self._put_asset(d, rec)
        crop = [int(v) for v in crop]
        if kind == '参考片':          # ref = {来源, 缩放, 解码}（reference.py 生成时填）
            try: nf = check_reference_file(self.path(file), crop, d['原片']['帧数'])
            except AssetError as e: raise ProjectError(str(e))
            rec = {'名字': name, '种类': kind, '文件': self._rel(file), '裁切': crop, '帧数': nf, **(ref or {}), '生成': gen, '备注': note}
            return self._put_asset(d, rec)
        scale = int(scale)
        try: nf, no = check_mask_file(self.path(file), crop, d['原片']['帧数'], scale)
        except AssetError as e: raise ProjectError(str(e))
        if not objects: raise ProjectError('遮罩要给 objects（对象名字）')
        if len(objects) != no: raise ProjectError(f'遮罩里有 {no} 个对象，objects 给了 {len(objects)} 个名字')
        rec = {'名字': name, '种类': kind, '文件': self._rel(file), '裁切': crop, '对象': list(objects), '画面': picture,
               '帧数': nf, '生成': gen, '备注': note, **({'倍数': scale} if scale != 1 else {})}
        return self._put_asset(d, rec)

    def _put_asset(self, d, rec):
        self._put_rel(rec)
        name = rec['名字']
        al = d.setdefault('素材', [])
        old = next((i for i, a in enumerate(al) if a['名字'] == name), None)
        if old is None: al.append(rec)
        else: al[old] = rec
        d['格式'] = max(d['格式'], 3)
        return {'素材': name, '替换了旧的': old is not None, '帧数': rec['帧数'], '对象': rec.get('对象')}

    def _cmd_asset_remove(self, d, name):
        """去掉一份素材的登记（文件不删）。还有工序在用就不让去。"""
        a = self._asset(d, name)
        users = [o['编号'] for o in d.get('工序') or [] if name in json.dumps(o.get('参数'), ensure_ascii=False)]
        if users: raise ProjectError(f'工序 {users} 还在用素材「{name}」')
        blocks = [c['编号'] for b in d['导出框'] for c in b['颜色块'] if any(r.rsplit('#', 1)[0] == name for r in (c.get('遮罩') or {}).get('引用', []))]
        if blocks: raise ProjectError(f'颜色块 {blocks} 还在用素材「{name}」')
        patches = [p['名字'] for p in d['补丁'] if isinstance(p.get('替换区遮罩'), str) and p['替换区遮罩'].rsplit('#', 1)[0] == name]
        if patches: raise ProjectError(f'补丁 {patches} 还在用素材「{name}」当替换区遮罩')
        d['素材'].remove(a)
        return {'素材': name}

    def _check_op(self, d, kind, params):
        try:
            info = opsmod.inspect_kind(kind, self.dir)
            bad = set(params or {}) - set(info['参数说明'])
            if bad:
                raise opsmod.OpError(f'「{kind}」没有这些参数：{sorted(bad)}（可用：{list(info["参数说明"])}）')
        except opsmod.OpError as e: raise ProjectError(str(e))
        for ref in _mask_refs(params):            # 引用的遮罩要在
            try:
                name, obj = parse_ref(ref)
                obj_index(self._asset(d, name), obj)
            except AssetError as e: raise ProjectError(str(e))
        return info

    def _op(self, d, op):
        for o in d.get('工序') or []:
            if o['编号'] == op: return o
        raise ProjectError(f'没有编号 {op} 的工序（有 {[o["编号"] for o in d.get("工序") or []]}）')

    def _cmd_op_add(self, d, kind, params=None, name=None, index=None, note=None):
        """加一道工序：kind = 种类（自带的，或「工程:名」= 工程/工序/名.py 里的试验工序），params = 参数（没给的用默认），
        index = 插到第几位（从 0 起，不给 = 最后；合成按列表顺序做）。"""
        info = self._check_op(d, kind, params)
        no = d['计数'].get('工序', 0) + 1
        d['计数']['工序'] = no
        o = {'编号': no, '种类': kind, '参数': copy.deepcopy(params or {}), '名字': name or kind, '停用': False, '备注': note}
        ol = d.setdefault('工序', [])
        ol.insert(len(ol) if index is None else int(index), o)
        d['格式'] = max(d['格式'], 3)
        return {'工序': no, '阶段': info['阶段'], '位置': ol.index(o),
                **({'sha256': info['sha256'], '已信任': info['已信任']} if info.get('试验') else {})}

    def _cmd_op_set(self, d, op, params=None, replace=False, enabled=None, name=None, note=None):
        """改工序：params 合并进原参数（replace=True 整个换掉；值为 null 的键 = 回到默认），enabled 开关，name 改名，note 备注。"""
        o = self._op(d, op)
        if params is not None:
            new = {} if replace else copy.deepcopy(o['参数'])
            for k, v in params.items():
                if v is None and not replace: new.pop(k, None)
                else: new[k] = v
            self._check_op(d, o['种类'], new)
            o['参数'] = new
        if enabled is not None: o['停用'] = not enabled
        if name: o['名字'] = name
        if note is not None: o['备注'] = note
        return {'工序': op, '参数': o['参数'], '停用': o['停用']}

    def _cmd_op_remove(self, d, op):
        o = self._op(d, op)
        d['工序'].remove(o)
        return {'工序': op}

    def _cmd_op_move(self, d, op, index):
        """把工序挪到第 index 位（从 0 起）。"""
        o = self._op(d, op)
        d['工序'].remove(o); d['工序'].insert(int(index), o)
        return {'工序': op, '顺序': [x['编号'] for x in d['工序']]}

    # ---------- 读 ----------
    def get(self, path=None):
        cur = self.data
        if path:
            for k in path.split('.'):
                cur = cur[int(k)] if isinstance(cur, list) else cur[k]
        return cur

    def untrusted_ops(self):
        """当前启用但尚未在本机确认信任脚本 sha256 的试验工序列表。"""
        out = []
        for o in self.data.get('工序') or []:
            if o.get('停用') or not o['种类'].startswith('工程:'): continue
            try: f = opsmod.code_file(o['种类'], self.dir)
            except opsmod.OpError: continue
            if f and os.path.isfile(f):
                h = opsmod.sha256(f)
                if not opsmod.is_trusted(f, h):
                    out.append({'编号': str(o['编号']), '种类': o['种类'], '名字': o.get('名字') or o['种类'],
                                '文件': os.path.relpath(f, self.dir), 'sha256': h})
        return out

    def problems(self):
        """出片前必须满足的条件，返回问题列表（空 = 可以渲染）。"""
        out = []
        has_ops = any(not o.get('停用') for o in self.data.get('工序') or [])     # 只用工序改原片（如换色）可以没有补丁
        if self.data['出片'].get('方式') == '透明':         # 抠像：出 ProRes 4444 带透明通道，不用补丁、工序
            if plat.IS_WIN: return ['Windows 版没有抠像功能，出片方式不能是「透明」']
            k = self.data['出片'].get('抠像')
            a = next((x for x in self.data.get('素材') or [] if x['名字'] == k), None)
            if a is None or a['种类'] != '抠像': out.append(f'透明出片要指定抠像素材：param_set 出片.抠像 = 素材名（现在是 {k!r}）')
            if any(not p.get('停用') for p in self.data['补丁']): out.append('透明出片不用补丁：先停用补丁')
            if has_ops: out.append('透明出片不用工序：先停用工序')
            return out
        for u in self.untrusted_ops():
            out.append(f'试验工序 #{u["编号"]}（{u["种类"]}）脚本未确认信任（sha256: {u["sha256"][:12]}…）：请先核查 {u["文件"]} 后确认信任')
        if self.data['出片'].get('方式') == 'YUV增量':     # 成片接缝修整：只有「增量」阶段的工序，不用补丁
            if any(not p.get('停用') for p in self.data['补丁']): out.append('YUV 增量出片不用补丁：先停用补丁（param_set 补丁.N.停用 true）')
            for o in self.data.get('工序') or []:
                if o.get('停用'): continue
                try: st = opsmod.stage_of(o['种类'], self.dir)
                except opsmod.OpError as e: out.append(str(e)); continue
                if st != '增量': out.append(f'工序 {o["编号"]}（{o["种类"]}，{st}阶段）不能用在 YUV 增量出片里')
            if not has_ops: out.append('YUV 增量出片要有「增量」阶段的工序（如 成片接缝修整）')
            return out
        for o in self.data.get('工序') or []:               # 「增量」阶段的工序只能配 YUV 增量出片
            if o.get('停用'): continue
            try:
                if opsmod.stage_of(o['种类'], self.dir) == '增量':
                    out.append(f'工序 {o["编号"]}（{o["种类"]}）要配 YUV 增量出片：param_set 出片 = {{"方式":"YUV增量","编码":"x265","crf":4}}')
            except opsmod.OpError as e: out.append(str(e))
        if not self.data['补丁'] and not has_ops: out.append('还没有导入补丁')
        elif self.data['补丁'] and all(p.get('停用') for p in self.data['补丁']) and not has_ops: out.append('补丁都停用了')
        for i, p in enumerate(self.data['补丁']):
            if p.get('停用'): continue
            if not p.get('变换'): out.append(f'补丁 {i}（{p["名字"]}）没有空间映射：先 measure_run 再 measure_apply，或 param_set 补丁.{i}.变换')
            if any(s.get('起点') is None for s in p['段']): out.append(f'补丁 {i} 有段没有起点')
            if not p.get('替换区') and not p.get('替换区遮罩'):
                out.append(f'补丁 {i} 没有替换区：param_set 补丁.{i}.替换区 = [[x0, y0, x1, y1], ...] 或 补丁.{i}.替换区遮罩 = "素材名#对象"')
            elif p.get('替换区遮罩'):
                try:
                    nm, obj = parse_ref(p['替换区遮罩'])
                    obj_index(self._asset(self.data, nm), obj)
                except (AssetError, ProjectError) as e: out.append(f'补丁 {i} 替换区遮罩：{e}')
            if len(p['段']) > 1 and not p.get('交叉淡化'): out.append(f'补丁 {i} 有多段但没有交叉淡化设置')
        return out

    def work_area(self):
        """工作区：设置了就用设置的；没设置就取所有补丁画面在原片上的外接框（外扩 8px、对齐到偶数、裁在画面内）。"""
        if self.data.get('工作区'): return list(self.data['工作区'])
        W, H = self.data['原片']['宽'], self.data['原片']['高']
        if not any(not p.get('停用') for p in self.data['补丁']): return [0, 0, W, H]      # 没有补丁：整幅
        xs, ys = [], []
        for p in self.data['补丁']:
            t = p['变换']; s0 = p['段'][0]
            pw, ph, _ = probe(self.path(s0['文件']))
            a = math.radians(t.get('旋转', 0.0)); c, s = t['缩放'] * math.cos(a), t['缩放'] * math.sin(a)
            for x, y in ((0, 0), (pw, 0), (0, ph), (pw, ph)):
                xs.append(c * x - s * y + t['tx']); ys.append(s * x + c * y + t['ty'])
        x0 = max(0, int(min(xs)) - 8) // 2 * 2; y0 = max(0, int(min(ys)) - 8) // 2 * 2
        x1 = min(W, int(max(xs)) + 9); y1 = min(H, int(max(ys)) + 9)
        return [x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2]

    def compose_cfg(self):
        """生成合成用的设置字典（和旧设置单同格式，路径换成绝对路径）。"""
        pr = self.problems()
        if pr: raise ProjectError('还不能渲染：\n' + '\n'.join(pr))
        d = self.data
        pats = []
        for p in d['补丁']:
            if p.get('停用'): continue
            q = {k: copy.deepcopy(v) for k, v in p.items() if k not in ('编号', '停用')}
            q['段'] = [{'文件': self.path(s['文件']), '起点': s['起点'],
                       **({'变换': s['变换']} if s.get('变换') else {}),
                       **({'帧映射': list(s['帧映射'])} if s.get('帧映射') else {})}
                      for s in p['段']]
            if q.get('替换区遮罩'):
                nm, obj = parse_ref(q['替换区遮罩'])
                a = self._asset(d, nm)
                q['_替换区遮罩'] = {'文件': self.path(a['文件']), '对象': obj_index(a, obj), '裁切': list(a['裁切']), '倍数': a.get('倍数', 1)}
            for t in q.get('替换区跟踪') or []:       # 跟踪过的：合成要读遮罩文件
                a = next((a for a in d.get('素材') or [] if t.get('跟踪') and a['名字'] == t['跟踪']['素材']), None)
                if a: t['文件'] = self.path(a['文件']); t['裁切'] = list(a['裁切'])
                elif t.get('跟踪'): t.pop('跟踪')
            pats.append(q)
        cfg = {'原片': d['原片']['文件'], '帧数': d['原片']['帧数'], '工作区': self.work_area(),
               '像素中心': d.get('像素中心', 0.5), '补丁': pats, '出片': copy.deepcopy(d['出片'])}
        ops = [o for o in d.get('工序') or [] if not o.get('停用')]
        if d['出片'].get('方式') == '透明':       # 抠像出片要读抠像素材
            cfg['工程'] = self.dir
            cfg['素材'] = [dict(copy.deepcopy(a), 文件=self.path(a['文件'])) for a in d.get('素材') or []]
        if ops:                    # 没有工序就不加这几个键：合成设置的指纹（样张新旧）和以前一样
            cfg['工程'] = self.dir
            cfg['素材'] = [dict(copy.deepcopy(a), 文件=self.path(a['文件'])) for a in d.get('素材') or []]
            cfg['工序'] = []
            for o in ops:
                q = {k: copy.deepcopy(o[k]) for k in ('编号', '种类', '参数', '名字') if k in o}
                f = opsmod.code_file(o['种类'], self.dir)
                if f: q['代码'] = {'文件': f, 'sha256': opsmod.sha256(f) if os.path.exists(f) else None}
                cfg['工序'].append(q)
        return cfg

    def status(self):
        d = self.data
        return {'工程': self.dir, '版本': self.rev, '镜号': d['镜号'],
                '原片': {k: d['原片'][k] for k in ('文件', '宽', '高', '帧数', '帧率', '时间码')},
                '音频': d.get('音频'), '音频起点': d.get('音频起点', 0.0),
                '导出框': [{'编号': b['编号'], '名字': b['名字'], '方向': b['方向'], '框': b['框'],
                          '放大倍数': round(boxes.zoom_of(b['框'], b['方向']), 4), '入点': b['入点'], '出点': b['出点'],
                          '颜色块': [{'编号': c['编号'], '颜色': c['颜色'], '关键帧数': len(boxes.timed_keys(c)),
                                     **({'手画': {'提示帧': sorted(int(k) for k in c['手画']['提示帧']), '跟踪': bool((c.get('遮罩') or {}).get('引用'))}}
                                        if c.get('手画') else {}), **({'人脸': True} if c.get('人脸') not in (None, False) else {})}
                                    for c in b['颜色块']]} for b in d['导出框']],
                '导出档案': [{'编号': r['编号'], '平台': r['平台'], '导出框': r['导出框'], '时间': r['时间'],
                            '文件': [s['文件'] for s in r['段']]} for r in d['导出档案']],
                '可撤销': len(d['撤销']['可撤销']), '可重做': len(d['撤销']['可重做']),
                '补丁': [{'序号': i, '名字': p['名字'], '编号': p['编号'], '段': [s['文件'] for s in p['段']],
                         '起点': [s['起点'] for s in p['段']], '有变换': bool(p.get('变换')), '替换区': p.get('替换区'),
                         **({'范围': p['范围']} if p.get('范围') else {}), **({'停用': True} if p.get('停用') else {})}
                        for i, p in enumerate(d['补丁'])],
                '素材': [{k: a.get(k) for k in ('名字', '种类', '对象', '裁切', '画面', '帧数', '文件')} for a in d.get('素材') or []],
                '工序': [self._op_status(o) for o in d.get('工序') or []],
                **({'待信任工序': self.untrusted_ops()} if self.untrusted_ops() else {}),
                **({'人脸': {'人': [{k: p.get(k) for k in ('编号', '涂', '边', '关键帧', '大小')} for p in d['人脸']['人']],
                            '椭圆': d['人脸']['椭圆'], '检测': d['人脸']['检测']}} if d.get('人脸') else {}),
                **({'提升画质': d['提升画质']['设置']} if (d.get('提升画质') or {}).get('设置') else {}),
                **({'提升画质记录': [{k: r.get(k) for k in ('编号', '时间', '路线', '文件', '范围')} for r in d['提升画质记录']]}
                   if d.get('提升画质记录') else {}),
                '出片': d['出片'], '成片': d['成片'], '还差': self.problems(),
                **({'搬家找回': self.relocated} if self.relocated else {}),
                **({'找不到': [f'{w}：{p}' for w, p in self.missing()]} if self.missing() else {})}

    def _op_status(self, o):
        base = {k: o.get(k) for k in ('编号', '种类', '名字', '停用', '参数')}
        if o['种类'].startswith('工程:'):
            try:
                f = opsmod.code_file(o['种类'], self.dir)
                if f and os.path.isfile(f):
                    h = opsmod.sha256(f)
                    base.update({'文件': os.path.relpath(f, self.dir), 'sha256': h, '已信任': opsmod.is_trusted(f, h)})
            except opsmod.OpError:
                pass
        return base

    def history(self, n=20):
        fn = os.path.join(self.dir, '日志', 'commands.jsonl')
        with open(fn, encoding='utf-8') as f:
            rows = [json.loads(l) for l in f if l.strip()]
        return rows[-n:]


def _mask_refs(v):
    """参数里所有「素材名#对象」（键名带「遮罩」的字符串或字符串列表）。"""
    out = []
    if isinstance(v, dict):
        for k, x in v.items():
            if '遮罩' in k and isinstance(x, str): out.append(x)
            elif '遮罩' in k and isinstance(x, list): out += [y for y in x if isinstance(y, str)]
            else: out += _mask_refs(x)
    elif isinstance(v, list):
        for x in v: out += _mask_refs(x)
    return out
