"""遮罩跟踪（素材）：SAM 2 在原片或补丁（变换到原片后）的一个裁切框里跟踪若干对象，结果登记成「遮罩」素材。

SAM 2.1（Meta，代码和权重都是 Apache-2.0，可商用）不装进软件自己的环境（torch 很大）：用本机已有的 SAM 2 环境
（默认 ~/.cache/choir_sam2，环境变量 XIUFU_SAM2 可改；里面要有 venv/bin/python 和 sam2/checkpoints/ 里的模型），
子进程跑 sam_runner.py。没有这个环境就报错，别的功能不受影响。

参数（原片坐标）：
  画面: "原片" | "补丁:补丁02"     裁切: [x, y, 宽, 高]（偶数；补丁画面时要在工作区里）
  对象: ["头", "话筒"]             提示: [{"对象": 0 或名字, "帧": 0, "点": [[x, y], ...], "排除": [[x, y], ...], "框": [x0, y0, x1, y1]}, ...]
                                  或 {"对象", "帧", "遮罩文件": 裁切大小的 png（非 0 = 遮罩）}（手画遮罩，handmask.py）
  第二遍: "自动"（= 每个提示帧的下一帧）| [帧号, ...] | null（只跑第一遍）
  双向: false | true（第一遍从最早的提示帧往后传完再往前传；默认只往后传）
  模型: "大"（hiera large，默认）| "中"（hiera base_plus）| "小"（hiera small）——SAM 2.1 三档，都是 Apache-2.0；
        小的快、边可能糙一点，按遮罩难易选（用户 10-21 定；small 和 tiny 速度准确度几乎一样，不单列 tiny）
文件：工程/缓存/素材/<名字>/帧/（抽出来的 jpg，可删）、第一遍_<任务>.npy、遮罩_<任务>.npy、证据_<任务>.jpg（几帧叠遮罩）
"""
import json, os, subprocess, sys
import numpy as np, cv2

from . import plat
from .compose import frames

COLORS = [(255, 64, 64), (64, 200, 255), (255, 220, 0), (120, 255, 120), (255, 120, 255), (255, 160, 60)]


def sam_home():
    if os.environ.get('XIUFU_SAM2'): return os.environ['XIUFU_SAM2']
    if plat.IS_WIN:              # Windows：和转深度共用显卡环境（gpuenv.py，xiufu gpu-env setup 装）
        from . import gpuenv
        return gpuenv.home()
    return os.path.expanduser('~/.cache/choir_sam2')


MODELS = {'大': ('sam2.1_hiera_large.pt', 'configs/sam2.1/sam2.1_hiera_l.yaml'),
          '中': ('sam2.1_hiera_base_plus.pt', 'configs/sam2.1/sam2.1_hiera_b+.yaml'),
          '小': ('sam2.1_hiera_small.pt', 'configs/sam2.1/sam2.1_hiera_s.yaml')}


def status():
    h = sam_home()
    py = os.environ.get('XIUFU_SAM2_PYTHON') or plat.venv_python(os.path.join(h, 'venv'))     # 前者测试用（Windows 上冒充 SAM 2 的 Python）
    have = {k: os.path.join(h, 'sam2', 'checkpoints', f) for k, (f, _) in MODELS.items() if os.path.exists(os.path.join(h, 'sam2', 'checkpoints', f))}
    ok = os.path.exists(py) and bool(have)
    return {'可用': ok, 'python': py, '模型': have,
            '问题': None if ok else (f'没有 SAM 2 环境（要 {py} 和 {os.path.join(h, "sam2", "checkpoints")} 里的模型；'
                                   + ('运行 xiufu gpu-env setup）' if plat.IS_WIN else '环境变量 XIUFU_SAM2 可指到别处）'))}


def job_args(P, name, params, jid):
    from .project import ProjectError, safe_name
    st = status()
    if not st['可用']: raise ProjectError(st['问题'])
    d = P.data
    safe_name(name, '素材名')
    pic = params.get('画面', '原片')
    W, H, N = d['原片']['宽'], d['原片']['高'], d['原片']['帧数']
    x, y, w, h = [int(v) for v in params['裁切']]
    if x % 2 or y % 2 or w % 2 or h % 2: raise ProjectError('裁切的 x、y、宽、高 要是偶数')
    if x < 0 or y < 0 or x + w > W or y + h > H: raise ProjectError(f'裁切 {[x, y, w, h]} 超出原片 {W}×{H}')
    objs = list(params['对象'])
    if not objs: raise ProjectError('要给「对象」名字')
    prompts = []
    for p in params['提示']:
        o = p.get('对象', 0)
        o = objs.index(o) if isinstance(o, str) else int(o)
        if not 0 <= o < len(objs): raise ProjectError(f'提示里的对象 {p.get("对象")} 不在 {objs} 里')
        f = int(p.get('帧', 0))
        if not 0 <= f < N: raise ProjectError(f'提示帧 {f} 不在 0–{N - 1}')
        q = {'obj': o, 'frame': f,
             'pos': [[px - x, py - y] for px, py in p.get('点', [])], 'neg': [[px - x, py - y] for px, py in p.get('排除', [])]}
        if p.get('框'): q['box'] = [p['框'][0] - x, p['框'][1] - y, p['框'][2] - x, p['框'][3] - y]
        if p.get('遮罩文件'):
            m = plat.imread(p['遮罩文件'], cv2.IMREAD_GRAYSCALE)
            if m is None or m.shape != (h, w): raise ProjectError(f'第 {f} 帧的提示遮罩要是裁切大小 {w}×{h} 的 png：{p["遮罩文件"]}')
            q['mask'] = p['遮罩文件']
        if not q['pos'] and not q.get('box') and not q.get('mask'): raise ProjectError(f'第 {f} 帧对象 {objs[o]} 的提示要有「点」「框」或「遮罩文件」')
        prompts.append(q)
    if sorted({q['obj'] for q in prompts}) != list(range(len(objs))): raise ProjectError('每个对象至少要有一条提示')
    two = params.get('第二遍', '自动')
    if two == '自动': two = sorted({min(q['frame'] + 1, N - 1) for q in prompts})
    elif two: two = sorted({int(k) for k in two})
    cfg = None
    if pic != '原片':
        if not pic.startswith('补丁:'): raise ProjectError('画面只能是「原片」或「补丁:名字」')
        cfg = P.compose_cfg()
        cfg['补丁'] = [p for p in cfg['补丁'] if p['名字'] == pic[3:]]
        if not cfg['补丁']: raise ProjectError(f'没有（启用的）补丁「{pic[3:]}」')
        for k in ('工序', '素材'): cfg.pop(k, None)
        X0, Y0, WW, HH = cfg['工作区']
        if x < X0 or y < Y0 or x + w > X0 + WW or y + h > Y0 + HH: raise ProjectError(f'补丁画面的裁切要在工作区 {cfg["工作区"]} 里')
    model = params.get('模型') or '大'
    if model not in MODELS: raise ProjectError(f'模型只能是 {" / ".join(MODELS)}，不是「{model}」')
    if model not in st['模型']: raise ProjectError(f'没装 SAM 2.1 {model}模型（{MODELS[model][0]}，放到 {os.path.join(sam_home(), "sam2", "checkpoints")}）')
    out = os.path.join(P.dir, '缓存', '素材', name)
    return {'名字': name, '画面': pic, '裁切': [x, y, w, h], '对象': objs, '提示': prompts, '第二遍帧': two or None,
            '双向': bool(params.get('双向')), '原提示': params['提示'], 'cfg': cfg, '原片': d['原片']['文件'], '宽': W, '高': H, '帧数': N, 'out': out, 'job': jid,
            'sam': st, '模型名': model, '模型文件': st['模型'][model], '配置': MODELS[model][1]}


def _extract(a, fdir, progress, say):
    """抽帧成 jpg（SAM 2 的视频读法）。原片：解码时直接裁；补丁：按工程的变换和调色放到原片坐标上再裁。"""
    os.makedirs(fdir, exist_ok=True)
    for f in os.listdir(fdir):
        if f.endswith('.jpg'): os.remove(os.path.join(fdir, f))
    x, y, w, h = a['裁切']; N = a['帧数']
    if a['cfg'] is None:
        src = frames(a['原片'], a['宽'], a['高'], crop=(x, y, w, h))
    else:
        from .compose import 任务
        T = 任务(a['cfg'], say=lambda s: None); T.prepare()
        X0, Y0 = T.ws[:2]; P = T.patches[0]
        src = (P.colored(oc, n)[0][y - Y0:y - Y0 + h, x - X0:x - X0 + w] for n, (_, oc) in enumerate(T.orig_frames()))
    k = 0
    for k, im in enumerate(src):
        if k >= N: break
        plat.imwrite(os.path.join(fdir, f'{k:05d}.jpg'), (np.clip(im, 0, 1)[..., ::-1] * 255 + 0.5).astype(np.uint8),
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        if progress and k % 24 == 0: progress(k, N * 4)
    return k + 1


def _evidence(fdir, M, objs, path, n_show=6):
    N = M.shape[0]
    pick = sorted({int(round(i * (N - 1) / (n_show - 1))) for i in range(n_show)})
    tiles = []
    for n in pick:
        im = plat.imread(os.path.join(fdir, f'{n:05d}.jpg'))
        for j in range(M.shape[1]):
            m = (M[n, j] > 127)
            c = COLORS[j % len(COLORS)][::-1]
            im[m] = (im[m] * 0.5 + np.float32(c) * 0.5).astype(np.uint8)
            cnt, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(im, cnt, -1, c, 2)
        cv2.putText(im, str(n), (12, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)
        s = 480 / max(im.shape[:2]); tiles.append(cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA))
    hmax = max(t.shape[0] for t in tiles)
    row = np.concatenate([np.pad(t, ((0, hmax - t.shape[0]), (0, 4), (0, 0))) for t in tiles], 1)
    plat.imwrite(path, row, [cv2.IMWRITE_JPEG_QUALITY, 90])


def _report(M, objs):
    """每个对象每帧的面积（像素 > 127）；可疑 = 面积为 0，或比前后 5 帧中位数差 30% 以上。"""
    rep = {}
    for j, o in enumerate(objs):
        area = (M[:, j] > 127).reshape(M.shape[0], -1).sum(1).astype(float)
        med = np.array([np.median(area[max(0, i - 5):i + 6]) for i in range(len(area))])
        bad = [int(i) for i in np.nonzero((area == 0) | (np.abs(area - med) > 0.3 * np.maximum(med, 1)))[0]]
        rep[o] = {'面积中位': int(np.median(area)), '面积最小': int(area.min()), '面积最大': int(area.max()), '可疑帧': bad[:60],
                  '可疑帧数': len(bad)}
    return rep


def run(a, progress=None, say=print):
    out = a['out']; os.makedirs(out, exist_ok=True)
    fdir = os.path.join(out, '帧')
    say(f'抽帧：{a["画面"]} 裁切 {a["裁切"]}')
    n = _extract(a, fdir, progress, say)
    jid = a['job']
    first, second = os.path.join(out, f'第一遍_{jid}.npy'), os.path.join(out, f'遮罩_{jid}.npy')
    jf = os.path.join(out, f'任务_{jid}.json')
    with open(jf, 'w', encoding='utf-8') as f:
        json.dump({'帧': fdir, '提示': a['提示'], '第一遍': first, '第二遍帧': a['第二遍帧'], '第二遍': second, '双向': a.get('双向', False),
                   '模型': a['模型文件'], '配置': a['配置']}, f, ensure_ascii=False)
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sam_runner.py')
    say(f'SAM 2.1 {a["模型名"]}模型：{n} 帧，{len(a["对象"])} 个对象，第二遍 {a["第二遍帧"]}')
    p = subprocess.Popen([a['sam']['python'], '-I', runner, jf], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    tail = []
    for line in p.stdout:
        # SAM 2 自己的 tqdm 进度条（不换行）会粘在 @progress 前面：在行里找，不只看行首（用户 10-21：跟踪时进度条一直 0%）
        i = line.find('@progress ')
        if i >= 0:
            q = json.loads(line[i + 10:])
            if progress: progress(n + q['done'] * 3 * n // max(q['total'], 1), n * 4)
            line = line[:i]
        if line.strip():
            tail = (tail + [line.rstrip()])[-30:]; say(line.rstrip())
    p.wait()
    if p.returncode: raise RuntimeError('SAM 2 出错：\n' + '\n'.join(tail))
    final = second if a['第二遍帧'] else first
    M = np.load(final, mmap_mode='r')
    ev = os.path.join(out, f'证据_{jid}.jpg')
    _evidence(fdir, M, a['对象'], ev)
    rep = _report(M, a['对象'])
    for o, r in rep.items(): say(f'{o}：面积中位 {r["面积中位"]}，可疑 {r["可疑帧数"]} 帧')
    return {'文件': final, '第一遍': first, '证据图': ev, '报告': rep, '帧数': int(M.shape[0])}
