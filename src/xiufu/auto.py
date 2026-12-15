"""自动求解（M2）：补丁的起点、空间变换定好以后，自动定替换区、清晰度、调色、多段拼接，一步写进工程（可撤销）。

依据 01-项目/打补丁/CLAUDE.md 的人工经验，变成代价函数（第16、18镜实测，见 README）：
- 差值分析：抽样帧，补丁变换到原片坐标，和原片各自轻微模糊后比（只比内容，不比噪点和细纹理；1080 上 σ=2），
  先做每帧全局线性调色。得到全段逐像素差值的中位、95% 分位（任何时候不一样都算），原片纹理。
  另外每帧都比，记成块大差值的最大值（第22镜：胳膊肘、甩手只伸出去十几帧，95% 分位里看不出；碰补丁画面边的块是画外伸进来的别人，不算）。
- 核心区（一定要换的）：有颜色块就是颜色块；老补丁没有颜色块，取中位差明显大的连通块。
- 替换区 = 台阶形（每行 [左, 右]，上下沿直线），左右边线逐行动态规划。每像素接缝长度的风险 =
  max(95% 分位差, 逐帧成块大差值的最大值) + 2×原片纹理（静止、均匀、两边一致的地方才安全）；扩一格加一点面积罚分；
  框里顺带换掉「别人」（全段有时明显不一样、而且和核心区不连着的块，比如前排在唱歌的人）重罚；和核心区连着的是同一个人，一起换没问题。
- 清晰度：接缝外一圈内容一致的地方比细节能量，补丁偏清楚就模糊到一样（「模糊」），偏软就锐化（「锐化」）。
- 调色：逐帧增益+偏移，参照替换区外 10–28 像素一圈（4K 加倍），去掉最差 20%，平滑 9 帧（第16镜做法）。
- Flow 多段：慢衔接（compose / slowjoin.py：接点在重叠里两段最像的帧，纹理 12 帧、形状颜色 24 帧过渡），重叠太短才交叉淡化 12 帧；比较区取替换区。
"""
import math, os, time

import numpy as np, cv2

from . import plat
from .compose import color_of, frames, luma, probe

TEXW = 2.0          # 接缝风险里原片纹理的权重（按 1080；同样的内容到 4K 每像素纹理只有约 1/4，乘分辨率倍数的平方：第16镜 1080 用 2、第18镜 4K 用 8 实测最好）
LAM = 0.01          # 面积罚分（每扩 1 像素、按 1080 折算）
MAX_SAMPLES = 80
TRANS_T = 12.0      # 逐帧成块大差值：差过这么多色阶（8 位刻度）
TRANS_OPEN = 7      # 先开运算去掉细线（边缘错位、噪点），按 1080 折算的像素


# ---------- 差值分析 ----------
EDGE = 8      # 补丁画面边上不用的宽度（补丁像素）：放大倍数大时原片上只收 1–2 像素


def _footprint(seg_w, seg_h, M, size):
    m = cv2.warpAffine(np.ones((seg_h, seg_w), np.float32), M, size, flags=cv2.INTER_NEAREST) > 0.5
    r = min(4, max(1, int(round(EDGE * math.sqrt(abs(np.linalg.det(M[:, :2])))))))
    return cv2.erode(m.astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0


def patch_box(t, pw, ph, W, H):
    """补丁画面变换到原片后的外接框（原片坐标，偶数对齐）。"""
    a = math.radians(t.get('旋转', 0.0)); c, s = t['缩放'] * math.cos(a), t['缩放'] * math.sin(a)
    xs, ys = [], []
    for x, y in ((0, 0), (pw, 0), (0, ph), (pw, ph)):
        xs.append(c * x - s * y + t['tx']); ys.append(s * x + c * y + t['ty'])
    x0 = max(0, int(min(xs)) - 8) // 2 * 2; y0 = max(0, int(min(ys)) - 8) // 2 * 2
    x1 = min(W, int(max(xs)) + 9); y1 = min(H, int(max(ys)) + 9)
    return [x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2]


def analyze(a, progress=None, say=print):
    """a = job_args 的结果。返回 dict(med, p95, tex, ok, ws, keep=几帧原样亮度给清晰度用)。"""
    W, H = a['宽'], a['高']; ws = a['工作区']; X0, Y0, w, h = ws
    res = min(W, H) / 1080
    sig = 2.0 * res
    def _M(t):
        ang = math.radians(t.get('旋转', 0.0)); c, s = t['缩放'] * math.cos(ang), t['缩放'] * math.sin(ang)
        return np.float32([[c, -s, t['tx'] - X0], [s, c, t['ty'] - Y0]])
    segs = a['段']
    Ms = [_M(sg.get('变换') or a['变换']) for sg in segs]       # 每段可以有自己的变换
    for sg in segs:
        sg['w'], sg['h'], sg['n'] = probe(sg['文件'])
        sg['用'] = min(sg['n'], sg.get('可用帧数') or sg['n'])     # Flow 多给的帧不是对着原片画的：不拿来比
    N = a['帧数']
    lo_n = min(sg['起点'] for sg in segs); hi_n = min(N, max(sg['起点'] + sg['用'] for sg in segs))
    step = max(1, (hi_n - lo_n) // MAX_SAMPLES)
    want = set(range(lo_n, hi_n, step))
    readers = [None] * len(segs)
    diffs, foot, keep, gains, ns = [], None, [], [], []
    core_known = core_from_rects(a['核心区'], ws) if a.get('核心区') else None
    interp = cv2.INTER_CUBIC
    trans = np.zeros((h, w), np.float32)
    ko = 2 * int(round(TRANS_OPEN * res / 2)) + 1
    mat = color_of(a['原片'])['矩阵']                  # 补丁按原片的矩阵解（compose.py 文件头）
    for n, oc in enumerate(frames(a['原片'], W, H, crop=tuple(ws))):
        if n >= hi_n: break
        if n < lo_n: continue
        lo_full = luma(oc)
        lo = cv2.GaussianBlur(lo_full, (0, 0), sig)
        for k, sg in enumerate(segs):
            i = n - sg['起点']
            if not 0 <= i < sg['用']: continue
            r = readers[k]
            if r is None or i < r['i']:
                r = readers[k] = dict(g=frames(sg['文件'], sg['w'], sg['h'], matrix=mat), i=-1, cur=None)
            while r['i'] < i:
                raw = next(r['g']); r['i'] += 1
                if r['i'] == i: r['cur'] = cv2.warpAffine(raw, Ms[k], (w, h), flags=interp, borderMode=cv2.BORDER_REPLICATE)
            pw = r['cur']
            fp = _footprint(sg['w'], sg['h'], Ms[k], (w, h))
            foot = fp if foot is None else (foot | fp)
            lp_full = luma(pw); lp = cv2.GaussianBlur(lp_full, (0, 0), sig)
            # 每帧全局线性调色：颜色块（已知时）以外，再去掉差得最多的 30% 重拟一次（平台新画的内容不算）
            fm = fp & ~core_known if core_known is not None else fp
            # 64 位拟合：polyfit 的截断门槛 = 点数 × 精度，8K 一帧 165 万点时 32 位会把斜率截坏（第19镜 0.98 → 0.49）
            xs_, ys_ = lp[fm][::5].astype(np.float64), lo[fm][::5].astype(np.float64)
            gA, gB = np.polyfit(xs_, ys_, 1)
            e = np.abs(ys_ - (gA * xs_ + gB)); k_ = e <= np.quantile(e, 0.7)
            gA, gB = (float(v) for v in np.polyfit(xs_[k_], ys_[k_], 1))
            d = np.abs(lo - (gA * lp + gB)) * 255
            d[~fp] = np.nan
            # 短暂的大动作（甩手、胳膊肘伸出去几帧）在 95% 分位里只占几个样本：每帧都看，成块的大差值记最大值（接缝风险取它和 95% 分位的大者）
            # 碰到补丁画面边的块（从画外伸进来的别人）整块包不进来，不算
            big = cv2.morphologyEx((np.nan_to_num(d) > TRANS_T).astype(np.uint8), cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8))
            nb, lab = cv2.connectedComponents(big)
            if nb > 1:
                out_ = np.unique(lab[cv2.dilate((~fp).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0])
                big = (lab > 0) & ~np.isin(lab, out_)
                np.maximum(trans, np.where(big, np.nan_to_num(d), 0), out=trans)
            if n not in want: continue
            gains.append(float(gA))
            diffs.append(d.astype(np.float16)); ns.append(n)
            if len(keep) < 10 and len(diffs) % max(1, len(want) // 10) == 0:
                keep.append((lo_full.astype(np.float32), lp_full.astype(np.float32), fp))
        if progress: progress(len(diffs), len(want) * len(segs))
    if not diffs: raise RuntimeError('补丁和原片没有重叠的帧（起点对吗？）')
    D = np.stack(diffs).astype(np.float32)
    med, p95 = np.nanmedian(D, 0), np.nanpercentile(D, 95, 0)
    O = np.stack([k[0] for k in keep]); om = np.median(O, 0)
    gx, gy = cv2.Sobel(om, cv2.CV_32F, 1, 0, ksize=3) / 8, cv2.Sobel(om, cv2.CV_32F, 0, 1, ksize=3) / 8
    tex = cv2.GaussianBlur(np.sqrt(gx ** 2 + gy ** 2), (0, 0), sig) * 255
    say(f'差值分析：{len(diffs)} 个抽样（每 {step} 帧），工作区 {ws}，中位差分位 {np.nanpercentile(med, [50, 90, 99]).round(2).tolist()}')
    # 替换区整段不变，必须每一段都覆盖到（各段变换不同时，只被一段盖住的地方不能用）
    every = np.logical_and.reduce([_footprint(sg['w'], sg['h'], M, (w, h)) for sg, M in zip(segs, Ms)])
    return dict(med=med, p95=p95, trans=np.where(every, trans, 0), tex=tex, ok=~np.isnan(med) & every, ws=ws, frame=(W, H), res=res, keep=keep, step=step, samples=len(diffs),
                D16=np.stack(diffs), ns=ns, om=om,
                gain=float(np.median(gains)))


# ---------- 核心区、替换区 ----------
def core_from_diff(med):
    ok = ~np.isnan(med); m = np.nan_to_num(med)
    thr = max(4.0, 6 * float(np.median(m[ok])))
    c = (m > thr).astype(np.uint8)
    c = cv2.morphologyEx(c, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))        # 细线（边缘错位）不算
    c = cv2.morphologyEx(c, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(c)
    keep = [i + 1 for i, area in enumerate(st[1:, 4]) if area >= 0.002 * ok.sum()]
    return np.isin(lab, keep), thr


def core_from_rects(rects, ws):
    X0, Y0, w, h = ws
    m = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in rects:
        m[max(0, int(math.floor(y0)) - Y0):max(0, int(math.ceil(y1)) - Y0), max(0, int(math.floor(x0)) - X0):max(0, int(math.ceil(x1)) - X0)] = True
    return m


def cost_maps(an, core):
    med, p95, tex, ok = an['med'], an['p95'], an['tex'], an['ok']
    S = np.where(ok, np.maximum(np.nan_to_num(p95), an['trans']) + TEXW * an['res'] ** 2 * tex, 1e3).astype(np.float32)
    P = np.nan_to_num(p95); bg95 = float(np.median(P[ok]))
    E = cv2.morphologyEx(((P > bg95 + 6) & ok).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab = cv2.connectedComponents(E)
    near = cv2.dilate(core.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    own = np.unique(lab[near & (E > 0)])
    foreign = (E > 0) & ~np.isin(lab, own)
    Q = np.where(foreign, np.maximum(0, P - (bg95 + 4)), 0).astype(np.float32); Q[core] = 0
    return S, Q, foreign


def _l1_min(D, k):
    o = D.copy()
    for i in range(1, len(o)): o[i] = min(o[i], o[i - 1] + k)
    for i in range(len(o) - 2, -1, -1): o[i] = min(o[i], o[i + 1] + k)
    return o


def _dp_edge(S, Q, ok, core, y0, y1, f, side, lam, mu, P, kap, border=False):
    """border = 这一边是原片画面的边、补丁画到了画面边：替换区可以一直到边上，那里外面没有原片，不用接缝（不算羽化带的代价）。"""
    H, W = S.shape
    cl = np.full(H, W, int); cr = np.full(H, -1, int)
    ys, xs = np.where(core); np.minimum.at(cl, ys, xs); np.maximum.at(cr, ys, xs)
    gl, gr = xs.min(), xs.max() + 1
    cs = np.cumsum(np.pad(S, ((0, 0), (1, 0))), axis=1)
    cq = np.cumsum(np.pad(Q, ((0, 0), (1, 0))), axis=1)
    okc = np.cumsum(np.pad(~ok, ((0, 0), (1, 0))), axis=1)
    X = np.arange(W + 1)
    D = None; hist = []
    for y in range(y0, y1):
        if side < 0:
            lim = (cl[y] if cl[y] < W else gl) - 2
            a, b = X - f, X; valid = (a >= 0) & (X <= lim)
            ext = np.maximum(0, lim - X); q = cq[y, np.clip(lim, 0, W)] - cq[y, X]
        else:
            lim = (cr[y] + 1 if cr[y] >= 0 else gr) + 2
            a, b = X, X + f; valid = (b <= W) & (X >= lim)
            ext = np.maximum(0, X - lim); q = cq[y, X] - cq[y, np.clip(lim, 0, W)]
        a2, b2 = np.clip(a, 0, W), np.clip(b, 0, W)
        band = (cs[y, b2] - cs[y, a2]) / np.maximum(1, b2 - a2)
        bad = (okc[y, b2] - okc[y, a2]) > 0
        rc = np.where(valid & ~bad, band + lam * ext + mu * np.maximum(q, 0), np.inf)
        if border:                       # 到画面边为止：只算面积和顺带换掉别人，没有接缝
            e = 0 if side < 0 else W
            if ok[y, 0 if side < 0 else W - 1]: rc[e] = lam * ext[e] + mu * max(q[e], 0)
        if D is None: D = rc; hist.append(None); continue
        hist.append(D)
        D = rc + np.minimum(D, _l1_min(D, kap) + P)
    if not np.isfinite(D).any(): raise RuntimeError('替换区放不下：补丁画面不够大，或核心区贴着补丁边')
    pos = [int(np.argmin(D))]
    for i in range(len(hist) - 1, 0, -1):
        x = pos[-1]; Dp = hist[i]
        pos.append(int(np.argmin(Dp + np.where(X == x, 0, P + kap * np.abs(X - x)))))
    return np.array(pos[::-1]), float(D.min())


def find_region(an, core, f, edges=False):
    """台阶形替换区：返回 [[x0,y0,x1,y1], ...]（工作区坐标，按行合并）和各边的风险。
    edges = 补丁画到原片画面边的那几边，替换区可以一直到边上、不用接缝（只在照常放不下时用，见 region_with_fallback）。"""
    S, Q, foreign = cost_maps(an, core)
    ok = an['ok']; res = an['res']
    H, W = S.shape
    lam, mu = LAM / res, 0.2
    kap = float(np.median(S[ok])); P = 20.0 * res
    ys = np.where(core.any(1))[0]; cy0, cy1 = ys.min(), ys.max() + 1
    # 工作区哪几边就是原片画面的边（补丁画到了画面边）：替换区可以到边上，不用接缝（用户 10-21：导出框贴着画面边画，以前在这里报「放不下」）
    X0, Y0, ww, hh = an['ws']; FW, FH = an.get('frame', (None, None))
    bl, bt = edges and X0 == 0, edges and Y0 == 0
    br, bb = edges and FW is not None and X0 + ww >= FW, edges and FH is not None and Y0 + hh >= FH

    def hband(y, L, R, up):
        r0, r1 = (y - f, y) if up else (y, y + f)
        x0, x1 = max(0, L - f), min(W, R + f)
        if r0 < 0 or r1 > H or not ok[r0:r1, x0:x1].all(): return np.inf
        return float(S[r0:r1, x0:x1].mean())

    y0, y1 = max(0, cy0 - 2), min(H, cy1 + 2)
    for it in range(4):
        Lp, cl = _dp_edge(S, Q, ok, core, y0, y1, f, -1, lam, mu, P, kap, bl)
        Rp, cr = _dp_edge(S, Q, ok, core, y0, y1, f, +1, lam, mu, P, kap, br)
        tops = [(hband(yy, Lp[0], Rp[0], True) + lam * (cy0 - yy), yy) for yy in range(cy0 - 2, f - 1, -1)]
        if bt and ok[0, Lp[0]:Rp[0]].all(): tops.append((lam * cy0, 0))
        bots = [(hband(yy, Lp[-1], Rp[-1], False) + lam * (yy - cy1), yy) for yy in range(cy1 + 2, H - f + 1)]
        if bb and ok[H - 1, Lp[-1]:Rp[-1]].all(): bots.append((lam * (H - cy1), H))
        top = min(tops, default=(np.inf, y0)); bot = min(bots, default=(np.inf, y1))
        if not (np.isfinite(top[0]) and np.isfinite(bot[0])): break
        if (top[1], bot[1]) == (y0, y1): break
        y0, y1 = top[1], bot[1]
    rects, s = [], 0
    for i in range(1, len(Lp) + 1):
        if i == len(Lp) or Lp[i] != Lp[s] or Rp[i] != Rp[s]:
            rects.append([int(Lp[s]), int(y0 + s), int(Rp[s]), int(y0 + i)]); s = i
    return rects, foreign


def region_scores(an, rects, core, f):
    """接缝可见度：羽化带里内容差 95% 分位的平均、最差一段（40 像素一格）；框里顺带换掉的「别人」。"""
    ok = an['ok']; H, W = ok.shape
    reg = np.zeros((H, W), np.uint8)
    for r in rects: reg[r[1]:r[3], r[0]:r[2]] = 1
    band = (cv2.dilate(reg, np.ones((2 * f + 1, 2 * f + 1), np.uint8)) > 0) & (reg == 0) & ok
    P = np.nan_to_num(an['p95'])
    _, Q, _ = cost_maps(an, core)
    ys, xs = np.where(band); cells = {}
    for y, x, v in zip(ys // 40, xs // 40, P[band]): cells.setdefault((y, x), []).append(v)
    worst = max((np.mean(v) for v in cells.values() if len(v) > 30), default=float(P[band].mean()) if band.any() else 0.0)
    return {'接缝可见度': round(float(P[band].mean()), 2) if band.any() else None, '最差一段': round(float(worst), 1),
            '顺带换掉别人': round(float(Q[reg > 0].sum() / max(1, core.sum())), 2), '面积': int(reg.sum())}


# ---------- 清晰度 ----------
def _hf(L, m):
    return float(np.abs(L - cv2.GaussianBlur(L, (0, 0), 1.0))[m].mean())


def sharpness(an, core, f):
    """补丁比周围清楚时降到一样（用户：「补丁比周围清楚时，降到和旁边同排的人一样」），偏软就锐化。
    比的是核心区：同一个位置、同一个人，补丁里新画的和原片里原来的，谁的细节能量大（核心区内缩 f 像素，抽样几帧平均）。"""
    from .compose import sharpen
    m0 = cv2.erode(core.astype(np.uint8), np.ones((2 * f + 1, 2 * f + 1), np.uint8)) > 0
    ks = [(o, p, fp & m0) for o, p, fp in an['keep'] if (fp & m0).sum() > 200]
    if not ks: return {'比': None, '说明': '核心区太小，不调清晰度'}, {}
    eo = np.mean([_hf(o, m) for o, p, m in ks])
    ratio = lambda fn: float(np.mean([_hf(fn(p), m) for o, p, m in ks]) / eo)
    r0 = ratio(lambda p: p)
    if r0 > 1.08:
        best = min(((abs(ratio(lambda p, s=s: cv2.GaussianBlur(p, (0, 0), s)) - 1), round(float(s), 2)) for s in np.arange(0.3, 2.01, 0.1)))
        s = best[1]
        return {'比': round(r0, 3), '处理后': round(ratio(lambda p: cv2.GaussianBlur(p, (0, 0), s)), 3), '模糊': s}, {'模糊': s}
    if r0 < 0.92:
        best = min(((abs(ratio(lambda p, a=a: sharpen(p, a)) - 1), round(float(a), 2)) for a in np.arange(0.1, 2.01, 0.1)))
        amt = best[1]
        return {'比': round(r0, 3), '处理后': round(ratio(lambda p: sharpen(p, amt)), 3), '锐化': amt}, {'锐化': amt}
    return {'比': round(r0, 3)}, {}


# ---------- 调色参照 ----------
def color_reference(an, rects, f, X0, Y0):
    """调色参照只取替换区外一圈里「全段内容一致、纹理平坦」的地方（会动的身体、别人不算；第18镜人工挑的就是墙面和柱子），
    切成小方格交给合成的「调色参照.框」。方格太少就退回整圈（外圈）。"""
    ok = an['ok']; H, W = ok.shape; res = an['res']
    reg = np.zeros((H, W), np.uint8)
    for r in rects: reg[r[1]:r[3], r[0]:r[2]] = 1
    d = cv2.distanceTransform(1 - reg, cv2.DIST_L2, 5)
    r0, r1 = 10 * res, 40 * res
    P = np.nan_to_num(an['p95']); bg95 = float(np.median(P[ok]))
    tex = an['tex']; tmed = float(np.median(tex[ok]))
    good = (d >= r0) & (d <= r1) & ok & (P < bg95 + 2) & (tex < 2 * tmed + 0.5)
    c = max(4, int(round(8 * res)))
    boxes_ = []
    for y in range(0, H - c + 1, c):
        for x in range(0, W - c + 1, c):
            if good[y:y + c, x:x + c].mean() >= 0.75: boxes_.append([x + X0, y + Y0, x + c + X0, y + c + Y0])
    if len(boxes_) < 20: return {'外圈': [int(round(10 * res)), int(round(28 * res))]}, len(boxes_)
    return {'框': boxes_}, len(boxes_)


# ---------- 任务 ----------
FADE, FADE_SEARCH = 8, 24


def pick_fades(an, rects, rng, N):
    """补丁只覆盖原片一段（范围）时，结尾（开头）不硬切：在范围最后（最前）FADE_SEARCH 帧里，找替换区内补丁和原片
    最像的连续 FADE 帧做渐变（平台生成到片尾常跑偏，跑偏的那几帧顺带让给原片）。返回 {'淡出': {...} 或 None, '淡入': ...}。"""
    out = {'淡出': None, '淡入': None}
    if not rng: return out
    reg = np.zeros(an['ok'].shape, bool)
    for r in rects: reg[r[1]:r[3], r[0]:r[2]] = True
    per = {}
    for n, d in zip(an['ns'], an['D16']): per.setdefault(n, []).append(float(np.nanmean(d[reg].astype(np.float32))))
    per = {n: float(np.mean(v)) for n, v in per.items()}
    def score(a, b):
        v = [per[k] for k in range(a, b) if k in per]
        return float(np.mean(v)) if len(v) * 2 >= b - a else np.inf
    if rng[1] < N - 1:
        cand = [(score(e - FADE, e), e) for e in range(max(rng[0] + FADE, rng[1] + 2 - FADE_SEARCH), rng[1] + 2)]
        sc, e = min(cand, default=(np.inf, None))
        if e is not None and np.isfinite(sc):
            out['淡出'] = {'帧': [e - FADE, e], '差': round(sc, 2), '结尾差': round(per.get(rng[1], np.nan), 2)}
    if rng[0] > 0:
        cand = [(score(s0, s0 + FADE), s0) for s0 in range(rng[0], min(rng[1] - FADE, rng[0] + FADE_SEARCH - FADE) + 1)]
        sc, s0 = min(cand, default=(np.inf, None))
        if s0 is not None and np.isfinite(sc):
            out['淡入'] = {'帧': [s0, s0 + FADE], '差': round(sc, 2), '开头差': round(per.get(rng[0], np.nan), 2)}
    return out


def job_args(P, patch):
    d = P.data
    p = d['补丁'][patch]
    if not p.get('变换'): raise ValueError(f'补丁 {patch} 还没有空间变换：先测量（measure_run）')
    if any(s.get('起点') is None for s in p['段']): raise ValueError(f'补丁 {patch} 有段没有起点：先测量')
    W, H = d['原片']['宽'], d['原片']['高']
    s0 = p['段'][0]; pw, ph, _ = probe(P.path(s0['文件']))
    ws = patch_box(p['变换'], pw, ph, W, H)
    core_rects = p.get('核心区') or None            # 有颜色块（已知几何）时由认补丁填好，原片坐标
    return {'原片': d['原片']['文件'], '宽': W, '高': H, '帧数': d['原片']['帧数'], '补丁': patch, '名字': p['名字'],
            '变换': p['变换'], '段': [{'文件': P.path(s['文件']), '起点': s['起点'], '变换': s.get('变换')} for s in p['段']],
            '工作区': ws, '核心区': core_rects, '范围': p.get('范围'), 'out': P.path(os.path.join('测量', '自动')), 'job': None}


def region_with_fallback(an, core, f):
    """定替换区，放不下时不报错停下：先逐步减小羽化（最少 2）；还不行（颜色块贴着补丁边、那里又不是画面边）就让接缝往颜色块里收一点，
    写进提示让人看预览（用户 10-21：别守着规条不干活）。返回 (rects, foreign, 羽化, 提示)。"""
    for ff in range(f, 1, -1):
        try:
            rects, foreign = find_region(an, core, ff)
            return rects, foreign, ff, (f'核心区离补丁边太近，羽化从 {f} 减到 {ff} 像素（下次导出框离颜色块远一点）' if ff < f else None)
        except RuntimeError: pass
    try:                     # 颜色块贴着画面边（导出框贴边画）：那几边替换区到画面边为止，不用接缝
        rects, foreign = find_region(an, core, f, edges=True)
        return rects, foreign, f, '颜色块贴着画面边：那几边替换区一直到画面边（外面没有原片，不用接缝）'
    except RuntimeError: pass
    for k in (f + 2, 2 * f + 2, 4 * f + 2, 8 * f + 2):
        c2 = cv2.erode(core.astype(np.uint8), np.ones((2 * k + 1, 2 * k + 1), np.uint8),     # 画面外当 0：贴边的一侧也往里收
                       borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0
        if not c2.any(): break
        try: rects, foreign = find_region(an, c2, f, edges=True)
        except RuntimeError: continue
        return rects, foreign, f, (f'颜色块贴着补丁边（那里不是画面边，外面还有原片），放不下接缝：接缝往颜色块里收了 {k} 像素，那一圈可能看得出。'
                                   '先看预览，不对就用「改替换区」改；下次导出框离颜色块远一点')
    raise RuntimeError('替换区放不下：颜色块几乎占满了补丁画面，四周没有地方放接缝。导出框画大一点（颜色块四周多留一圈），或手动设替换区')


def pick_color_mode(an, core, rects, ref_cfg, f, X0, Y0):
    """根据全局亮度比与外圈调色参照的亮度跨度选择调色策略，防止高亮窄跨度背景拟合斜率失控导致暗部外推偏色。"""
    g = float(an['gain'])
    if abs(g - 1) < 0.03:
        return {'方式': '只偏移', '平滑': 9}, None
    om = an.get('om')
    if om is None:
        return {'方式': '增益+偏移', '去掉最差': 0.2, '平滑': 9}, None
    H, W = om.shape
    rm = np.zeros((H, W), bool)
    if '外圈' in ref_cfg:
        r0, r1 = ref_cfg['外圈']
        reg = np.zeros((H, W), np.uint8)
        for r in rects: reg[r[1]:r[3], r[0]:r[2]] = 1
        d = cv2.distanceTransform(1 - reg, cv2.DIST_L2, 5)
        rm = (d >= r0) & (d <= r1) & an['ok']
    else:
        for bx0, by0, bx1, by1 in ref_cfg.get('框', []):
            rm[max(0, by0 - Y0):min(H, by1 - Y0), max(0, bx0 - X0):min(W, bx1 - X0)] = True
        rm &= an['ok']
    if rm.sum() < 50:
        return {'方式': '只偏移', '平滑': 9}, '外圈有效参照像素不足，回退为只偏移'
    ref_vals = om[rm]
    span = float(np.percentile(ref_vals, 90) - np.percentile(ref_vals, 10))
    ref_p10 = float(np.percentile(ref_vals, 10))
    core_p10 = float(np.percentile(om[core], 10)) if core.any() else ref_p10
    if span < 0.18 and abs(g - 1) < 0.08:
        return {'方式': '只偏移', '平滑': 9}, f'外圈参照亮度跨度较窄（{span:.2f}），自动回退为只偏移防暗部外推偏色'
    lo = round(min(0.97, max(0.85, g - 0.03)), 3)
    hi = round(max(1.03, min(1.18, g + 0.03)), 3)
    if span < 0.25 or (ref_p10 - core_p10) > 0.20:
        lo, hi = (0.97, 1.03) if abs(g - 1) <= 0.06 else (lo, hi)
        return ({'方式': '增益+偏移', '去掉最差': 0.2, '平滑': 9, '最小跨度': 0.16, '斜率范围': [lo, hi]},
                f'外圈亮暗跨度有限（跨度 {span:.2f}），已约束增益斜率在 [{lo}, {hi}] 防暗部偏色')
    return {'方式': '增益+偏移', '去掉最差': 0.2, '平滑': 9, '斜率范围': [lo, hi]}, None


def run(a, progress=None, say=print):
    t0 = time.time()
    an = analyze(a, progress, say)
    X0, Y0 = an['ws'][:2]; res = an['res']
    f = max(4, int(round(6 * res)))
    if a.get('核心区'):
        core = core_from_rects(a['核心区'], an['ws']); how = '颜色块'
    else:
        core, thr = core_from_diff(an['med']); how = f'差值图（中位差 > {thr:.1f} 色阶）'
    if not core.any(): raise RuntimeError('找不到补丁改动的地方：老补丁请在导出框里画颜色块标出改哪里，或手动设替换区')
    rects, foreign, f, note = region_with_fallback(an, core, f)
    sc = region_scores(an, rects, core, f)
    sh, sh_params = sharpness(an, core, f)
    to = lambda r: [r[0] + X0, r[1] + Y0, r[2] + X0, r[3] + Y0]
    ref_cfg = color_reference(an, rects, f, X0, Y0)[0]
    color_cfg, color_note = pick_color_mode(an, core, rects, ref_cfg, f, X0, Y0)
    params = {'替换区': [to(r) for r in rects], '羽化': f,
              '调色参照': ref_cfg,
              '调色': color_cfg,
              '模糊': None, '锐化': 0, **sh_params}
    if len(a['段']) > 1:
        segs = a['段']; t = a['变换']
        ws_ = []
        min_ov = 999999
        for k in range(len(segs) - 1):
            st0, st1 = segs[k]['起点'], segs[k + 1]['起点']
            n0 = min(segs[k]['n'], segs[k].get('可用帧数') or segs[k]['n'])     # Flow 多给的帧不是对着原片画的：只在导出的真实重叠里找
            ov = (st0 + n0) - st1
            min_ov = min(min_ov, ov)
            pad = 6 if ov >= 24 else max(1, (ov - 4) // 3)
            ws_.append([st1 + pad, max(st1 + pad, st0 + n0 - pad - 1)])
        # 比较区：替换区外接框换到补丁像素坐标
        rx0 = min(r[0] for r in params['替换区']); ry0 = min(r[1] for r in params['替换区'])
        rx1 = max(r[2] for r in params['替换区']); ry1 = max(r[3] for r in params['替换区'])
        sc_ = t['缩放']; pw, ph = segs[0]['w'], segs[0]['h']
        cmp = [max(0, int((rx0 - t['tx']) / sc_)), max(0, int((ry0 - t['ty']) / sc_)),
               min(pw, int((rx1 - t['tx']) / sc_)), min(ph, int((ry1 - t['ty']) / sc_))]
        fade_len = 0 if min_ov <= 0 else min(12, max(1, min_ov - 2 if min_ov < 6 else min_ov - 4))
        params['交叉淡化'] = {'自动找': ws_, '长度': fade_len, '比较区': cmp, '曲线': '余弦' if min_ov < 8 else '线性'}
        # 多段有重叠补丁默认采用光流平滑剪辑（慢衔接：双向 DIS 光流中间形变 + 时域平滑 + 低频色差过渡）；无重叠紧接分段自动直切。
        if min_ov >= 8:
            shape_w = min(24, max(6, min_ov - 4))
            tex_w = min(12, max(4, shape_w // 2))
            params['衔接'] = {'方式': '慢衔接', '纹理帧': tex_w, '形状帧': shape_w}
    fades = pick_fades(an, rects, a.get('范围'), a['帧数'])
    params.update({k: (v['帧'] if v else None) for k, v in fades.items()})
    # 证据图：差值（95% 分位）+ 核心区（青）+ 别人（红）+ 替换区（紫）
    os.makedirs(a['out'], exist_ok=True)
    P = np.nan_to_num(an['p95'])
    im = cv2.applyColorMap((np.clip(P / 25, 0, 1) * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    grid = np.indices(core.shape).sum(0)
    im[foreign & (grid % 4 == 0)] = (0, 0, 255); im[core & (grid % 6 == 0)] = (255, 255, 0)
    reg = np.zeros(core.shape, np.uint8)
    for r in rects: reg[r[1]:r[3], r[0]:r[2]] = 255
    cs, _ = cv2.findContours(reg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(im, cs, -1, (255, 0, 255), max(1, int(2 * res)))
    ev = os.path.join(a['out'], f'补丁{a["补丁"]}_替换区.jpg')
    plat.imwrite(ev, im, [cv2.IMWRITE_JPEG_QUALITY, 90])
    # 穿帮风险图（界面叠在画面上，人工改替换区时看接缝该往哪儿走）：全段 95% 分位差和逐帧成块大差值取大，12 色阶以上 = 最红；别人加重
    risk = np.maximum(P, an['trans']); risk[foreign] = np.maximum(risk[foreign], 12)
    rf = os.path.join(a['out'], f'补丁{a["补丁"]}_风险.png')
    plat.imwrite(rf, (np.clip(risk / 12, 0, 1) * 255 + 0.5).astype(np.uint8))
    rep = {'补丁': a['补丁'], '核心区来自': how, '抽样': an['samples'], '替换区': params['替换区'], '台阶': len(rects),
           '调色': params['调色']['方式'], '亮度系数': round(an['gain'], 3),
           **({'调色说明': color_note} if color_note else {}),
           '羽化': f, **sc, '清晰度': sh, '证据图': ev, '风险图': rf, '风险图框': [int(v) for v in an['ws']], '用时': round(time.time() - t0, 1)}
    say(f'自动求解：{rep}')
    for k, v in fades.items():
        if v: rep[k] = v
    if note: rep['提示'] = note; say(note)
    return {'参数': params, '报告': rep}
