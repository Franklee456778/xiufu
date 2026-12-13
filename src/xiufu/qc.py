"""质检指标（M2 先做接缝相关的三项，M3 再扩）：拿成片和原片逐帧比，只看工作区。

- 接缝可见度：每帧在羽化带（0.02 < α < 0.98）里，成片和原片各自轻微模糊后（只比内容，1080 上 σ=1）的亮度差平均（色阶）。
  羽化带里成片 = α·补丁 + (1−α)·原片，所以这就是「调色后的补丁和原片在接缝上差多少」。
- 接缝闪烁：上面那条逐帧曲线减去 9 帧中值平滑后的标准差（去掉慢变化，只留跳动）。
- 越界改动：替换区外（α = 0，离羽化带 ≥ 4 像素）成片和原片的差平均——应当只有编码噪声。
替换区、羽化、工作区按给定的合成设置（自动求解的、或旧设置单的）。
"""
import json
import numpy as np, cv2

from .compose import 任务, frames, luma


def _medfilt(x, k=9):
    p = np.pad(x, k // 2, mode='edge')
    return np.array([np.median(p[i:i + k]) for i in range(len(x))])


def seam_metrics(cfg, video, say=print, progress=None):
    """cfg = 合成设置（compose_cfg 的格式）；video = 要检查的成片。返回每个补丁的指标。"""
    T = 任务(cfg, say=lambda s: None)
    X0, Y0, W, H = T.ws
    fw, fh, _ = T.full
    res = min(fw, fh) / 1080
    sig = max(1.0, res)
    masks = []
    for P in T.patches:
        a = P.alpha[..., 0]
        band = (a > 0.02) & (a < 0.98)
        outside = (cv2.distanceTransform((a <= 0).astype(np.uint8), cv2.DIST_L2, 5) >= 4) & (a <= 0)
        masks.append((P.name, band, outside))
    per = {name: ([], []) for name, _, _ in masks}
    vid = frames(video, fw, fh, crop=(X0, Y0, W, H))
    for n, ((_, oc), vc) in enumerate(zip(T.orig_frames(), vid)):
        if n >= T.N: break
        d = np.abs(cv2.GaussianBlur(luma(vc), (0, 0), sig) - cv2.GaussianBlur(luma(oc), (0, 0), sig)) * 255
        for name, band, outside in masks:
            per[name][0].append(float(d[band].mean()) if band.any() else 0.0)
            per[name][1].append(float(d[outside].mean()) if outside.any() else 0.0)
        if progress: progress(n + 1, T.N)
    out = {}
    for name, (s, o) in per.items():
        s, o = np.array(s), np.array(o)
        out[name] = {'接缝可见度': {'中位': round(float(np.median(s)), 2), '95%': round(float(np.percentile(s, 95)), 2),
                                 '最大': round(float(s.max()), 2), '最大在第几帧': int(s.argmax())},
                     '接缝闪烁': round(float(np.std(s - _medfilt(s))), 3),
                     '越界改动': round(float(np.mean(o)), 3), '帧数': len(s)}
    return out


# ---------- 成片接缝修整的验收（第21镜 7_验收量法.py 原样搬来）----------
def has_seamfix(cfg):
    return any(o['种类'] == '成片接缝修整' for o in cfg.get('工序') or [])


def seamfix_metrics(cfg, video, say=print, progress=None):
    """成片（原片）对修后（video）。参数在「成片接缝修整」工序的「验收」里（每镜不同：取哪几帧、统计窗、前胸框、人物颜色条件）。
    ① 背景低频残差（对参考片）：取样帧上，底片 = 原片 − 差；背景 = 人物（差判）外扩 4 以外；高斯 σ10 归一化卷积；统计窗里每通道 |lo| 的平均、95% 分位
    ② 替换区背景相邻帧变化：替换区（截到「变化区下界」）去掉人物外扩 2，相邻两帧都在区里的像素，|帧t − 帧t−1| 三通道平均再平均；全片中位、最大
    ③ 前胸（固定框）：每帧 (修后 − 原片) 框内平均，全片最小、最大
    ④ 人物身上改动 > 阈：颜色条件在原片上判 → 开运算 2；改动 = |修后 − 原片| 三通道平均 > 阈；全片累计，及离该颜色遮罩边 ≥ 内缩 的
    解码和参考片缓存一致（默认 / 标准），8 位刻度。"""
    from scipy import ndimage as nd
    from .assets import Assets
    from .ops import seamfix as sf
    from .reference import _dec, _vf
    oc = next(o for o in cfg['工序'] if o['种类'] == '成片接缝修整')
    p = {k: v[0] for k, v in sf.成片接缝修整.参数说明.items()}; p.update(oc.get('参数') or {})
    q = {**sf.ACCEPT_21, **(p.get('验收') or {})}
    A = Assets(cfg, cfg['工作区'])
    DL, rec = A.reference(p['参考片'])
    D1 = A.reference(q['残差参考片'])[0] if q.get('残差参考片') else DL
    x, y, w, h = rec['裁切']
    reg = A.mask(p['替换区']).raw(0) > 127
    from .compose import probe
    W, H = probe(cfg['原片'])[:2]
    vf = _vf('orig', W, H, None, rec.get('解码', '标准'))
    o = sf.成片接缝修整.__new__(sf.成片接缝修整); o.p = p          # 借工序的差判
    person = o.person
    loc = lambda r: (r[0] - x, r[1] - y, r[2] - x, r[3] - y)
    wx0, wy0, wx1, wy1 = loc(q['残差窗']); cx0, cy0, cx1, cy1 = loc(q['前胸框']); yb = q['变化区下界'] - y
    r1, fl, chest = {}, {'原片': [], '修后': []}, []
    tot = {c['名字']: [0, 0] for c in q['人物颜色']}
    pa = pb = pm = None
    N = cfg['帧数']
    for i, (a, c) in enumerate(zip(_dec(cfg['原片'], vf, W, H, rec['裁切']), _dec(video, vf, W, H, rec['裁切']))):
        if i >= N: break
        if i in q['残差帧']:
            Di = np.asarray(D1[i]).astype(np.float32)
            iris = a - Di
            per = nd.binary_dilation(person(Di), iterations=4); g = (~per).astype(np.float32)
            res = []
            for im in (a, c):
                d = im - iris
                lo = np.stack([nd.gaussian_filter(d[..., k] * g, 10) for k in range(3)], -1) / (nd.gaussian_filter(g, 10)[..., None] + 1e-3)
                ww = np.abs(lo[wy0:wy1, wx0:wx1][(~per)[wy0:wy1, wx0:wx1]])
                res.append({'平均': [round(float(v), 2) for v in ww.mean(0)], '95%': [round(float(v), 2) for v in np.percentile(ww, 95, axis=0)]})
            r1[i] = {'原片': res[0], '修后': res[1]}
        m = reg[:yb] & ~nd.binary_dilation(person(np.asarray(DL[i]).astype(np.float32)[:yb]), iterations=2)
        a8, c8 = a[:yb], c[:yb]
        if pa is not None:
            mm = m & pm
            fl['原片'].append(float(np.abs(a8 - pa).mean(2)[mm].mean())); fl['修后'].append(float(np.abs(c8 - pb).mean(2)[mm].mean()))
        pa, pb, pm = a8, c8, m
        chest.append((c - a)[cy0:cy1, cx0:cx1].mean((0, 1)))
        R, G, B = a[..., 0], a[..., 1], a[..., 2]
        for rule in q['人物颜色']:
            mk = np.ones(R.shape, bool)
            for ex, op, v in rule['条件']:
                t = sf.CH_EXPR[ex](R, G, B, (0.2126 * R + 0.7152 * G + 0.0722 * B) / 255)
                mk = mk & ((t > v) if op == '>' else (t < v))
            mk = nd.binary_opening(mk, iterations=2)
            if rule.get('行'):
                r0, r1_ = rule['行']
                if r0 is not None: mk[:max(r0 - y, 0)] = False
                if r1_ is not None: mk[max(r1_ - y, 0):] = False
            big = mk & (np.abs(c - a).mean(2) > q['改动阈'])
            tot[rule['名字']][0] += int(big.sum()); tot[rule['名字']][1] += int((big & nd.binary_erosion(mk, iterations=q['内缩'])).sum())
        if progress and i % 8 == 0: progress(i, N)
    ch = np.array(chest)
    out = {'①背景低频残差': {str(k): v for k, v in r1.items()},
           '②相邻帧变化': {k: {'中位': round(float(np.median(v)), 3), '最大': round(float(np.max(v)), 3)} for k, v in fl.items()},
           '③前胸': {'最小': [round(float(v), 2) for v in ch.min(0)], '最大': [round(float(v), 2) for v in ch.max(0)]},
           '④人物改动': {k: {'累计': b, '离边缘内': inn} for k, (b, inn) in tot.items()}}
    say(json.dumps(out, ensure_ascii=False))
    return out
