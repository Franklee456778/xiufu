"""参考片（素材）和替换区反推：补丁已经在别处（达芬奇）合成好了，只有成片和底片时用（第21镜，0.5）。

- 原片 = 成片（要修的，交付分辨率）；参考片 = 底片（替换前的画面，可以比成片分辨率高）
- 参考片素材：底片按「缩放」算法缩到原片大小，在「裁切」框里缓存差 d = 原片 − 参考片（RGB，8 位刻度，float16）。
  文件 工程/缓存/素材/<名字>/差.npy，形状 (帧, 高, 宽, 3)
  - 缩放给「自动」：先在头几帧里比 area / lanczos / bicubic / spline，取「没改过的地方」差最小的（第21镜：lanczos）。
    没改过的地方 = 15px 均值差 < 3 色阶的像素（替换区和人物的差都比这大）
  - 解码：「标准」= 软件统一的 BT.709、全色度插值；「默认」= ffmpeg 默认转换（第21镜 V8 原型用的，复现它时用）
- 替换区反推（静态遮罩素材，帧数 1）：每 8 帧取一帧，|61px 均值(d)| 三通道平均 > 1 的投票，过半 → 闭运算 3、填洞、取最大连通块；
  「排除」的矩形（原片坐标，如别的人物、地板）不算。别用纹理差定：缩放差异在玻璃条纹上也会超阈值。用户给了遮罩就直接登记那份。
"""
import os, subprocess
import numpy as np
from scipy import ndimage as nd

from . import plat
from .compose import color_of, conv, probe

ALGOS = ('area', 'lanczos', 'bicubic', 'spline')


def _dec(path, vf, W, H, crop, start=0, count=None):
    """解出 (原片大小的) RGB 帧，裁切后按 /257 换成 8 位刻度 float32（和第21镜原型 1b_缓存差异_lanczos.py 一样）。"""
    if start or count:
        vf = f"select='between(n,{start},{start + (count or 10**6) - 1})'," + vf
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', path, '-vf', vf, '-fps_mode', 'passthrough', '-f', 'rawvideo',
                          '-pix_fmt', 'rgb48le', '-'], stdout=subprocess.PIPE)
    x, y, w, h = crop
    n = W * H * 6
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n: break
            yield np.frombuffer(b, np.uint16).reshape(H, W, 3)[y:y + h, x:x + w].astype(np.float32) / 257
    finally:
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()


def _vf(kind, W, H, algo, decode, path):
    """解码滤镜：「标准」按片子标的矩阵（709 / 没标 = BT.709）。"""
    if decode == '默认':
        return 'null' if kind == 'orig' else f'scale={W}:{H}:flags={algo}'
    if kind == 'orig': return conv(path) + ',format=rgb48le'
    return (f'scale={W}:{H}:in_color_matrix={color_of(path)["矩阵"]}:in_range=tv:out_range=pc:flags={algo}+accurate_rnd+full_chroma_int,'
            'format=rgb48le')


def job_args(P, name, params, jid):
    from .project import ProjectError, safe_name
    safe_name(name, '素材名')
    d = P.data
    kind = params.get('种类')
    W, H, N = d['原片']['宽'], d['原片']['高'], d['原片']['帧数']
    out = os.path.join(P.dir, '缓存', '素材', name)
    if kind == '参考片':
        src = os.path.abspath(params['文件'])
        if not os.path.exists(src): raise ProjectError(f'参考片不存在：{src}')
        x, y, w, h = [int(v) for v in params.get('裁切') or [0, 0, W, H]]
        if x < 0 or y < 0 or x + w > W or y + h > H: raise ProjectError(f'裁切 {[x, y, w, h]} 超出原片 {W}×{H}')
        algo = params.get('缩放', '自动')
        if algo != '自动' and algo not in ALGOS: raise ProjectError(f'缩放只能是 自动 / {" / ".join(ALGOS)}')
        dec = params.get('解码', '标准')
        if dec not in ('标准', '默认'): raise ProjectError('解码只能是 标准 / 默认')
        rw, rh, rn = probe(src)
        if rn < N: raise ProjectError(f'参考片只有 {rn} 帧，原片 {N} 帧')
        return {'种类': kind, '名字': name, '文件': src, '裁切': [x, y, w, h], '缩放': algo, '解码': dec, '原片': d['原片']['文件'],
                '宽': W, '高': H, '帧数': N, '参考尺寸': [rw, rh], 'out': out, 'job': jid}
    if kind == '替换区反推':
        ref = next((a for a in d.get('素材') or [] if a['名字'] == params.get('参考片') and a['种类'] == '参考片'), None)
        if ref is None: raise ProjectError(f'没有叫「{params.get("参考片")}」的参考片素材，先做参考片')
        return {'种类': kind, '名字': name, '参考片': P.path(ref['文件']), '裁切': ref['裁切'], '排除': params.get('排除') or [],
                '间隔': int(params.get('间隔', 8)), '窗口': int(params.get('窗口', 61)), '门槛': float(params.get('门槛', 1.0)),
                'out': out, 'job': jid, '帧数': N}
    raise ProjectError('种类只能是 遮罩跟踪 / 参考片 / 替换区反推')


def pick_algo(a, frames=(0,), say=print):
    """头几帧里比几种缩放：没改过的地方（15px 均值差 < 3）的平均绝对差，取最小。"""
    W, H = a['宽'], a['高']; crop = a['裁切']
    score = {}
    O = list(_dec(a['原片'], _vf('orig', W, H, None, a['解码'], a['原片']), W, H, crop, start=min(frames), count=max(frames) - min(frames) + 1))
    for algo in ALGOS:
        R = list(_dec(a['文件'], _vf('ref', W, H, algo, a['解码'], a['文件']), W, H, crop, start=min(frames), count=max(frames) - min(frames) + 1))
        s = []
        for o, r in zip(O, R):
            d = o - r
            calm = np.abs(nd.uniform_filter(d, (15, 15, 1))).max(2) < 3
            s.append(float(np.abs(d).max(2)[calm].mean()) if calm.any() else float('inf'))   # 同第21镜的量法：通道最大差的平均（8 位刻度）
        score[algo] = round(float(np.mean(s)), 3)
    best = min(score, key=lambda k: score[k] if np.isfinite(score[k]) else 1e9)   # 某种缩放对不上（差处处 > 3）就不选它
    say(f'缩放比较（没改过的地方平均差，色阶）：{score} → {best}')
    return best, score


def run(a, progress=None, say=print):
    os.makedirs(a['out'], exist_ok=True)
    if a['种类'] == '替换区反推': return infer_region(a, progress, say)
    W, H, N = a['宽'], a['高'], a['帧数']
    algo, score = (a['缩放'], None)
    if algo == '自动': algo, score = pick_algo(a, (0, 8, 16), say)
    x, y, w, h = a['裁切']
    f = os.path.join(a['out'], f'差_{a["job"]}.npy')
    D = np.lib.format.open_memmap(f, mode='w+', dtype=np.float16, shape=(N, h, w, 3))
    i = -1
    for i, (o, r) in enumerate(zip(_dec(a['原片'], _vf('orig', W, H, None, a['解码'], a['原片']), W, H, a['裁切']),
                                   _dec(a['文件'], _vf('ref', W, H, algo, a['解码'], a['文件']), W, H, a['裁切']))):
        if i >= N: break
        D[i] = o - r
        if progress and i % 8 == 0: progress(i, N)
    D.flush()
    if i + 1 < N: raise RuntimeError(f'只解出 {i + 1} 帧（原片 {N} 帧）')
    say(f'参考片差缓存：{N} 帧，缩放 {algo}，解码 {a["解码"]}')
    return {'文件': f, '缩放': algo, '缩放比较': score, '帧数': N}


def infer_region(a, progress=None, say=print):
    D = np.load(a['参考片'], mmap_mode='r')
    x, y, w, h = a['裁切']
    ex = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in a['排除']:
        ex[max(y0 - y, 0):max(y1 - y, 0), max(x0 - x, 0):max(x1 - x, 0)] = True
    picks = list(range(0, len(D), a['间隔']))
    votes = np.zeros((h, w), np.int32)
    for k, n in enumerate(picks):
        m = np.abs(nd.uniform_filter(np.asarray(D[n]).astype(np.float32), (a['窗口'], a['窗口'], 1))).mean(2) > a['门槛']
        votes += m & ~ex
        if progress: progress(k, len(picks))
    reg = votes * 2 > len(picks)
    reg = nd.binary_fill_holes(nd.binary_closing(reg, iterations=3))
    lab, k = nd.label(reg)
    if k == 0: raise RuntimeError('反推不出替换区（没有哪里一直和参考片不同）')
    sizes = nd.sum(reg, lab, range(1, k + 1))
    reg = lab == 1 + int(np.argmax(sizes))
    f = os.path.join(a['out'], f'替换区_{a["job"]}.npy')
    np.save(f, (reg * 255).astype(np.uint8)[None, None])
    import cv2
    plat.imwrite(os.path.join(a['out'], f'替换区_{a["job"]}.png'), (reg * 255).astype(np.uint8))
    say(f'替换区反推：{len(picks)} 帧投票，{int(reg.sum())} 像素')
    return {'文件': f, '像素': int(reg.sum()), '帧数': 1}
