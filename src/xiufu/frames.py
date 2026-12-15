"""取一帧画面给智能体或界面看（PNG）：原片、补丁、样张、样张和原片的差。

roi = (x, y, w, h) 原片坐标；max_side 控制返回图的长边（大图缩小，方便看图又省流量）。
"""
import functools, glob, json, os, subprocess
from fractions import Fraction
import numpy as np, cv2

from . import plat
from .compose import conv, frames, frame_rate, probe
from .media import video_start


def _png(a, max_side):
    """float 0–1 RGB → 8 位 PNG 字节。"""
    h, w = a.shape[:2]
    k = min(1.0, max_side / max(h, w)) if max_side else 1.0
    if k < 1: a = cv2.resize(a, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)
    ok, b = cv2.imencode('.png', (np.clip(a, 0, 1)[..., ::-1] * 255 + 0.5).astype(np.uint8))
    return b.tobytes()


def grab(path, n, w, h, fps, crop=None, matrix=None):
    """取第 n 帧（tv → 0–1 float RGB，按片子标的矩阵，和 compose.frames 同一套转换）。
    从第 n 帧前面最近的关键帧开始解（-ss 输入端精确跳转），不再从头解到第 n 帧：4K 后面的帧从几秒变成零点几秒。
    跳到 (n - 0.5) / 帧率：第 n 帧的时间 ≥ 它、第 n-1 帧 < 它，浮点误差不会取错帧。"""
    t = video_start(path) + (n - 0.5) / float(Fraction(fps)) if n > 0 else None
    vf = (f'crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]},' if crop else '') + conv(path, matrix) + ',format=rgb48le'
    if crop: w, h = crop[2], crop[3]
    cmd = ['ffmpeg', '-v', 'error'] + (['-ss', f'{t:.6f}'] if t is not None else []) + \
          ['-i', path, '-map', '0:v:0', '-vf', vf, '-frames:v', '1', '-f', 'rawvideo', '-']
    b = subprocess.run(cmd, capture_output=True).stdout
    if len(b) < w * h * 6: raise ValueError(f'取不到第 {n} 帧：{path}')
    return np.frombuffer(b[:w * h * 6], np.uint16).reshape(h, w, 3).astype(np.float32) / 65535


def _one(path, n, crop=None, wh=None, fps=None, matrix=None):
    w, h = wh or probe(path)[:2]
    return grab(path, n, w, h, fps or frame_rate(path), crop, matrix)


def _even_roi(roi, W, H):
    x, y, w, h = map(int, roi)
    x, y = max(0, x) // 2 * 2, max(0, y) // 2 * 2
    w, h = min(w, W - x) // 2 * 2, min(h, H - y) // 2 * 2
    return x, y, w, h


def latest_samples(proj_dir, n, which='out'):
    """最新一批样张里有第 n 帧（which 这一层）的那个文件夹。"""
    ds = [d for d in glob.glob(os.path.join(proj_dir, '样张', '*')) if os.path.exists(os.path.join(d, f'f{n:03d}_{which}.png'))]
    if not ds:
        if which == 'out': raise ValueError(f'还没有第 {n} 帧的样张，先 render_samples')
        raise ValueError(f'还没有第 {n} 帧带步骤的样张（{which}），先 render_samples(frames=[{n}], steps=True)')
    return max(ds, key=os.path.getmtime)


def _sample(d, n, which, roi):
    a = plat.imread(os.path.join(d, f'f{n:03d}_{which}.png'), cv2.IMREAD_UNCHANGED)
    a = (a[..., ::-1] if a.ndim == 3 else a[..., None].repeat(3, -1)).astype(np.float32) / (65535 if a.dtype == np.uint16 else 255)
    meta = json.load(open(os.path.join(d, 'meta.json'), encoding='utf-8'))
    ox, oy = (meta['work'][0], meta['work'][1]) if meta['overlay'] else (0, 0)
    if roi:
        x, y, w, h = roi
        a = a[max(0, y - oy):y - oy + h, max(0, x - ox):x - ox + w]
    return a


def cfg_hash(cfg):
    """合成设置的指纹：样张是不是按现在的设置渲的（工程版本号会因为登记成片之类不影响画面的事变）。"""
    import hashlib
    return hashlib.sha1(json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


@functools.lru_cache(maxsize=64)
def _probe_luma(path, mtime, size):
    """原片的像素格式和第一帧起点（同一个文件只问一次 ffprobe；文件改了 mtime/大小会变，自动重新问）。"""
    pix = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=pix_fmt', '-of', 'csv=p=0',
                          path], capture_output=True, text=True).stdout.split()[0]
    return pix, video_start(path)


def luma_blocks(proj, frames, target=160):
    """原片几帧解码器原样的亮度平面（不做范围、颜色转换），按 f×f 整块求平均（10 位码值），
    给 Mac 程序核对它直接播原片时的帧号和引擎是否一致：同一帧两边结果应当完全相同。
    连续的几帧只开一次 ffmpeg（定位到第一帧后接着往下解），不再每帧各开一次。"""
    import base64
    d = proj.data
    path, W, H, N = d['原片']['文件'], d['原片']['宽'], d['原片']['高'], d['原片']['帧数']
    st = os.stat(path)
    pix, t0 = _probe_luma(path, st.st_mtime, st.st_size)
    deep = any(t in pix for t in ('10', '12', '16'))
    k = 2 if deep else 1
    f = max(1, W // target); tw, th = W // f, H // f
    fps = float(Fraction(d['原片']['帧率']))
    want = sorted({n for n in frames if 0 <= n < N})
    # 一帧原样输出的字节数（亮度平面在最前面）；认不出的像素格式就一帧一帧解（老办法）
    plane = next((v for pre, v in (('yuv420', 1.5), ('yuvj420', 1.5), ('nv12', 1.5), ('nv21', 1.5), ('p010', 1.5), ('p016', 1.5),
                                    ('yuv422', 2.0), ('yuvj422', 2.0), ('nv16', 2.0), ('p210', 2.0), ('yuv444', 3.0), ('yuvj444', 3.0),
                                    ('gray', 1.0)) if pix.startswith(pre)), None)
    frame_bytes = int(round(W * H * k * plane)) if plane else None
    runs = []
    for n in want:
        if frame_bytes and runs and n == runs[-1][-1] + 1: runs[-1].append(n)
        else: runs.append([n])
    out = []
    for run in runs:
        n0 = run[0]
        ss = ['-ss', f'{t0 + (n0 - 0.5) / fps:.6f}'] if n0 > 0 else []
        b = subprocess.run(['ffmpeg', '-v', 'error', *ss, '-i', path, '-map', '0:v:0', '-frames:v', str(len(run)), '-fps_mode', 'passthrough', '-f', 'rawvideo',
                            '-pix_fmt', pix, '-'], capture_output=True).stdout
        fs = W * H * k                      # 只取亮度平面
        full = frame_bytes or len(b)
        for i, n in enumerate(run):
            seg = b[i * full:i * full + fs]
            if len(seg) < fs: continue
            y = np.frombuffer(seg, np.uint16 if deep else np.uint8).reshape(H, W).astype(np.float32)
            if not deep: y *= 4
            y = y[:th * f, :tw * f].reshape(th, f, tw, f).mean(axis=(1, 3)).astype(np.float32)
            out.append({'n': n, 'y': base64.b64encode(y.tobytes()).decode()})
    return {'w': tw, 'h': th, 'f': f, 'frames': out}


MASK_COLORS = [(1, .25, .25), (.25, .8, 1), (1, .86, 0), (.47, 1, .47), (1, .47, 1), (1, .63, .24)]


def _mask_overlay(proj, ref, n, roi):
    """素材遮罩叠在原片上（只看遮罩的裁切框；ref = 素材名 或 素材名#对象）。不用先渲样张。"""
    from .assets import obj_index
    d = proj.data
    name, obj = ref.rsplit('#', 1) if '#' in ref else (ref, None)
    rec = next((a for a in d.get('素材') or [] if a['名字'] == name), None)
    if rec is None: raise ValueError(f'没有叫「{name}」的素材')
    A = np.load(proj.path(rec['文件']), mmap_mode='r')
    x, y, w, h = rec['裁切']
    im = _one(d['原片']['文件'], n, (x, y, w, h), (d['原片']['宽'], d['原片']['高']), d['原片']['帧率'])
    js = [obj_index(rec, obj)] if obj is not None else range(A.shape[1])
    for j in js:
        m = A[min(n, len(A) - 1), j].astype(np.float32) / 255
        if m.shape != im.shape[:2]: m = cv2.resize(m, (im.shape[1], im.shape[0]), interpolation=cv2.INTER_LINEAR)
        m = m[..., None]
        im = im * (1 - 0.5 * m) + np.float32(MASK_COLORS[j % len(MASK_COLORS)]) * 0.5 * m
        cnt, _ = cv2.findContours((m[..., 0] > 0.5).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(im, cnt, -1, MASK_COLORS[j % len(MASK_COLORS)], 2)
    if roi:
        rx, ry, rw, rh = roi
        im = im[max(0, ry - y):ry - y + rh, max(0, rx - x):rx - x + rw]
    return im


def block_alpha_png(proj, block, n):
    """颜色块第 n 帧涂色的透明度（按遮罩涂 / 手画），裁切大小 8 位灰度 PNG 和裁切。"""
    from .handmask import Painter
    _, c = proj._block(proj.data, block)
    if c.get('人脸') not in (None, False):
        from . import face
        m = proj.face_model(); o = proj.data['原片']
        al, crop = face.Painter({'宽': o['宽'], '高': o['高'], '椭圆': {str(n): m.ells(int(n))}}).paint(int(n))
        ok, buf = cv2.imencode('.png', (np.clip(al, 0, 1) * 255 + 0.5).astype(np.uint8), [cv2.IMWRITE_PNG_COMPRESSION, 1])
        return buf.tobytes(), list(crop)
    if not c.get('遮罩'): raise ValueError(f'颜色块 {block} 是矩形，没有遮罩形状')
    assets = {a['名字']: a for a in proj.data.get('素材') or []}
    al, crop = Painter(c, assets, proj.path, fresh=True).paint(int(n))
    ok, buf = cv2.imencode('.png', (np.clip(al, 0, 1) * 255 + 0.5).astype(np.uint8), [cv2.IMWRITE_PNG_COMPRESSION, 1])
    return buf.tobytes(), list(crop)


def _paint_preview(proj, box, n):
    """导出框 box（0 = 第一个）第 n 帧的导出画面预览：裁、缩放、按现在的颜色块涂好（不用先导出）。"""
    from . import export
    bs = proj.data['导出框']
    if not bs: raise ValueError('还没有导出框')
    b = bs[0] if not box else next((x for x in bs if x['编号'] == box), None)
    if b is None: raise ValueError(f'没有编号 {box} 的导出框')
    a = export.job_args(proj, b['编号'], 'H3', n, n)
    return next(export.painted_frames(a, say=lambda s: None))[1]


def frame_png(proj, layer, n, roi=None, max_side=1600, patch=0, seg=0, op=0, name=''):
    d = proj.data
    W, H = d['原片']['宽'], d['原片']['高']
    if layer not in ('export', 'paint') and roi: roi = _even_roi(roi, W, H)
    if layer == 'orig':
        return _png(_one(d['原片']['文件'], n, roi, (W, H), d['原片']['帧率']), max_side)
    if layer == 'export':     # 导出档案 patch（编号）第 seg 段里对应原片第 n 帧的那一帧（导出画面坐标，roi 也按导出画面算）
        rec = next((r for r in d.get('导出档案', []) if r['编号'] == patch), None)
        if rec is None: raise ValueError(f'没有编号 {patch} 的导出')
        s = rec['段'][seg]
        if not s['起帧'] <= n <= s['止帧']: raise ValueError(f'第 {n} 帧不在导出 {patch} 第 {seg + 1} 段（{s["起帧"]}–{s["止帧"]}）里')
        ow, oh = rec['输出尺寸']
        return _png(grab(proj.path(s['文件']), n - s['起帧'], ow, oh, rec['帧率'], _even_roi(roi, ow, oh) if roi else None), max_side)
    if layer == 'paint':      # 导出画面预览：patch = 导出框编号（0 = 第一个），按现在的颜色块涂好，不用先导出（roi 按导出画面算）
        im = _paint_preview(proj, patch, n)
        if roi: x, y, w, h = roi; im = im[y:y + h, x:x + w]
        return _png(im, max_side)
    if layer == 'patch':      # 补丁第 seg 段的第 n 帧（补丁自己的像素坐标，不变换）
        from .compose import color_of
        return _png(_one(proj.path(d['补丁'][patch]['段'][seg]['文件']), n, matrix=color_of(d['原片']['文件'])['矩阵']), max_side)
    if layer == 'mask':       # name = 素材名 或 素材名#对象
        return _png(_mask_overlay(proj, name, n, roi), max_side)
    if layer in ('step', 'evidence'):    # op = 工序编号；evidence 的 name = 证据图名字（不给就取这一道的第一张）
        op_no = int(op)
        if layer == 'step':
            s = latest_samples(proj.dir, n, f'步{op_no}')
            return _png(_sample(s, n, f'步{op_no}', roi), max_side)
        if name and ( '..' in name or any(c in name for c in ('/', '\\', '\0'))):
            raise ValueError(f'证据图名字不合法：{name}')
        pat = f'f{n:03d}_证据{op_no}_{glob.escape(name)}.png' if name else f'f{n:03d}_证据{op_no}_*.png'
        ds = sorted(glob.glob(os.path.join(proj.dir, '样张', '*', pat)), key=os.path.getmtime)
        if not ds: raise ValueError(f'还没有第 {n} 帧工序 {op_no} 的证据图，先 render_samples(frames=[{n}], steps=True)')
        b = os.path.basename(ds[-1])
        return _png(_sample(os.path.dirname(ds[-1]), n, b[b.index('_') + 1:-4], roi), max_side)
    if layer == 'qc':         # 审片的图：name = 审片目录/图名（接触表、接触表_新出现、接缝热力图、九宫格_帧、九宫格/帧_格）
        qc_root = os.path.realpath(os.path.join(proj.dir, '审片'))
        rel = name if name.endswith('.png') else name + '.png'
        f = os.path.realpath(os.path.join(qc_root, rel)) if name and not os.path.isabs(name) and '\0' not in name else ''
        if not f or not f.startswith(qc_root + os.sep) or not os.path.isfile(f):
            raise ValueError(f'没有这张审片图：{name}（name = 审片目录/图名，见 qc_run 结果里的「审片」和「图」）')
        raw = plat.imread(f, cv2.IMREAD_COLOR)
        if raw is None:
            raise ValueError(f'审片图无法读取：{name}')
        im = raw[..., ::-1].astype(np.float32) / 255
        return _png(im, max_side)
    if layer in ('sample', 'sample_orig', 'diff'):
        s = latest_samples(proj.dir, n)
        if layer == 'sample': return _png(_sample(s, n, 'out', roi), max_side)
        if layer == 'sample_orig': return _png(_sample(s, n, 'orig', roi), max_side)
        df = np.abs(_sample(s, n, 'out', roi) - _sample(s, n, 'orig', roi)).max(-1)
        heat = cv2.applyColorMap(np.clip(df * 4 * 255, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)[..., ::-1]
        return _png(heat.astype(np.float32) / 255, max_side)
    raise ValueError(f'没有这一层：{layer}（可选 orig / patch / sample / sample_orig / diff / export / paint / step / evidence / mask / qc）')
