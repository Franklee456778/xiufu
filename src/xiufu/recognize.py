"""认补丁（已知几何）：补丁是用我们导出的素材生成的，就能认出它是哪次导出的哪一段，时间、位置都按导出档案算，只做细调。

- 导出画面不读导出文件（可能删了），按导出档案从原片重建：裁导出框 → 缩放 → 涂颜色块，和导出时一模一样（只差编码）
- 认段：补丁缩到导出尺寸，和每次导出的每一段在颜色块以外比（缩小 4 倍、轻微模糊、粗配准、每帧线性调色后的亮度差），
  时间差试 ±3 帧。先认是哪次导出（各段都要像：差 < 12 色阶；真补丁约 3，别的导出、手工裁的 13 以上），
  再把各段对到这次导出的段上（总差最小的对法）；画面分不出（固定机位、颜色块外几乎不动，各段一样像）就按导入顺序
- 时间差：每个候选先各自配准再整段逐帧比（补丁整体挪了几像素时，镜头平移会和时间差混在一起）；
  分不出（差别不到 2%：只有匀速平移、别处都不动）就当 0（平台一般从第一帧起生成）
- 细调：在导出分辨率上用 ECC（OpenCV，增强相关系数）配准补丁 → 导出画面，抽 3 帧取中位，帧间差当「漂移」
- 串起来：补丁像素 → 导出像素（ECC）→ 原片像素（导出档案的变换，精确）；每段各自一个变换（Flow 各段分开生成）
- 补丁比导出长（Flow 常多给几秒）：多出来的不用（补丁「范围」= 导出的入点–出点）
- 核心区 = 颜色块在导出范围里走过的外接框（原片坐标），交给自动求解
"""
import math

import numpy as np, cv2

from . import boxes
from .compose import color_of, frames, luma, probe
from .frames import grab

SMALL = 4
OFFSETS = range(-3, 4)
MATCH = 12          # 是这次导出生成的：差 < 12 色阶
AMBIG = 1.02        # 差别不到 2% 算分不出
MARGIN = 8          # 同 export.py：解码时外扩 8px 偶数区，避免 4:2:0 裁切边上的色度插值和导出时不一致
SNAP_PX = 0.12      # ECC 四角最大位移 < 0.12 导出像素（纯编码微噪、平台未挪动画面）时，直接锁定精确已知几何（0.0000px 边缘零误差）


def _export_frame(d, rec, n, size):
    """导出档案 rec 里原片第 n 帧的导出画面（float RGB，导出尺寸）。解码边缘与 export.painted_frames 逐像素一致。"""
    o = d['原片']; x, y, w, h = rec['框']
    cx, cy = max(0, (x - MARGIN) // 2 * 2), max(0, (y - MARGIN) // 2 * 2)
    x1, y1 = min(o['宽'], -(-(x + w + MARGIN) // 2) * 2), min(o['高'], -(-(y + h + MARGIN) // 2) * 2)
    f = grab(o['文件'], n, o['宽'], o['高'], o['帧率'], crop=(cx, cy, x1 - cx, y1 - cy))
    f = f[y - cy:y - cy + h, x - cx:x - cx + w]
    OW, OH = rec['输出尺寸']
    img = cv2.resize(f, (OW, OH), interpolation=cv2.INTER_AREA if w > OW else cv2.INTER_CUBIC)
    mask = np.ones((OH, OW), np.uint8)
    pad = int(24 * OW / 1080)
    for c in rec['颜色块']:
        r = boxes.painted(boxes.block_rect(c, n), rec['框'], rec['方向'])
        if r:
            img[r[1]:r[3], r[0]:r[2]] = np.float32(c['RGB']) / 255
            mask[max(0, r[1] - pad):r[3] + pad, max(0, r[0] - pad):r[2] + pad] = 0   # 颜色块和周围一圈不比（平台会改）
    b = int(0.03 * min(OW, OH)); mask[:b] = 0; mask[-b:] = 0; mask[:, :b] = 0; mask[:, -b:] = 0
    return img, mask


def _patch_frames(path, w, h, idx, size, matrix):
    out, want, last = {}, set(idx), max(idx)
    for i, f in enumerate(frames(path, w, h, matrix=matrix)):
        if i in want: out[i] = cv2.resize(f, size, interpolation=cv2.INTER_AREA if w > size[0] else cv2.INTER_CUBIC)
        if i >= last: break
    return out


def _small_luma(img):
    h, w = img.shape[:2]
    return cv2.GaussianBlur(cv2.resize(luma(img), (w // SMALL, h // SMALL), interpolation=cv2.INTER_AREA), (0, 0), 1.0)


def _align(a, b, m, W=None):
    """小图上把补丁 a 配准到导出 b（ECC 仿射；W 给了就直接用）。返回配准后的 a 和用的矩阵；
    偏得太多（缩放、错切 > 5% 或平移 > 5% 画幅：不像是同一画面轻微挪动）就不配准。"""
    h, w = a.shape
    if W is None:
        W = np.eye(2, 3, dtype=np.float32)
        try:
            _, W = cv2.findTransformECC(b.astype(np.float32), a.astype(np.float32), W, cv2.MOTION_AFFINE,
                                        (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5), m.astype(np.uint8), 3)
        except cv2.error:
            return a, None
    if np.abs(W[:, :2] - np.eye(2)).max() > 0.05 or np.abs(W[:, 2]).max() > 0.05 * max(w, h): return a, None
    return cv2.warpAffine(a, W, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE), W


def _diff(a, b, m):
    """补丁 a 线性调色到导出 b 以后，掩码里的平均亮度差（色阶）。"""
    if m.sum() < 50: return np.inf
    g, o = np.polyfit(a[m][::3], b[m][::3], 1)
    return float(np.abs(g * a[m] + o - b[m]).mean() * 255)


def candidates(d, w, h):
    """宽高比对得上的导出段：[(导出档案, 段号)]。"""
    out = []
    for rec in d.get('导出档案', []):
        OW, OH = rec['输出尺寸']
        if abs(w / h - OW / OH) > 0.02: continue
        for s in rec['段']: out.append((rec, s['段']))
    return out


def match_segment(d, path, w, h, n_p, rec, seg_no):
    """补丁和导出档案 rec 第 seg_no 段比：返回 (最好的差值, 时间差 off：补丁第 i 帧 = 导出段第 i+off 帧)。"""
    s = rec['段'][seg_no - 1]
    L = s['帧数']
    ks = sorted({min(L - 4, max(3, k)) for k in (4, L // 2, L - 6)})
    size = tuple(rec['输出尺寸'])
    E = {k: _export_frame(d, rec, s['起帧'] + k, size) for k in ks}
    need = sorted({k - off for k in ks for off in OFFSETS if 0 <= k - off < n_p})
    Pf = _patch_frames(path, w, h, need, size, color_of(d['原片']['文件'])['矩阵'])
    best = (np.inf, 0)
    for off in OFFSETS:
        sc = []
        for k in ks:
            i = k - off
            if i not in Pf: continue
            e_img, m = E[k]
            ms = cv2.resize(m, (m.shape[1] // SMALL, m.shape[0] // SMALL), interpolation=cv2.INTER_NEAREST) > 0
            b = _small_luma(e_img)
            sc.append(_diff(_align(_small_luma(Pf[i]), b, ms)[0], b, ms))      # 先粗配准：平台输出整体轻微挪动、缩放
        if len(sc) >= 2 and np.mean(sc) < best[0]: best = (float(np.mean(sc)), off)
    return best, E, Pf, ks


def fine_offset(d, rec, seg_no, path, w, h, n_p, ks):
    """整段逐帧（缩小 4 倍）比，定时间差（只抽几帧时，动作慢的镜头相邻帧太像，会差一帧）。
    每个候选时间差先各自配准（ECC，抽样帧取中位）再比：补丁整体挪了几个像素时，镜头平移会和时间差混在一起，先配准就分开了。
    返回 (差, 时间差, 分不出)；分不出（别的时间差也只差不到 2%：比如只有匀速平移、别处都不动）就当 0。"""
    s = rec['段'][seg_no - 1]; sa, L = s['起帧'], s['帧数']
    o = d['原片']; x, y, bw, bh = rec['框']
    OW, OH = rec['输出尺寸']; sw, sh = OW // SMALL, OH // SMALL
    cx, cy = max(0, (x - MARGIN) // 2 * 2), max(0, (y - MARGIN) // 2 * 2)
    x1, y1 = min(o['宽'], -(-(x + bw + MARGIN) // 2) * 2), min(o['高'], -(-(y + bh + MARGIN) // 2) * 2)
    cw, ch = x1 - cx, y1 - cy
    E, masks = [], []
    for k, f in enumerate(frames(o['文件'], o['宽'], o['高'], crop=(cx, cy, cw, ch), start=sa, count=L)):
        if k >= L: break
        img = cv2.resize(f[y - cy:y - cy + bh, x - cx:x - cx + bw], (sw, sh), interpolation=cv2.INTER_AREA)
        m = np.ones((sh, sw), bool); pad = max(2, int(24 * OW / 1080 / SMALL))
        for c in rec['颜色块']:
            r = boxes.painted(boxes.block_rect(c, sa + k), rec['框'], rec['方向'])
            if r: m[max(0, r[1] // SMALL - pad):r[3] // SMALL + pad, max(0, r[0] // SMALL - pad):r[2] // SMALL + pad] = False
        b = max(1, int(0.03 * min(sw, sh))); m[:b] = m[-b:] = False; m[:, :b] = m[:, -b:] = False
        E.append(luma(img)); masks.append(m)
    Pl = [luma(cv2.resize(f, (sw, sh), interpolation=cv2.INTER_AREA)) for f in frames(path, w, h, matrix=color_of(o['文件'])['矩阵'])][:n_p]
    blur = lambda a: cv2.GaussianBlur(a, (0, 0), 1.0)
    cost = {}
    for off in OFFSETS:
        pairs = [(i, i + off) for i in range(len(Pl)) if 0 <= i + off < len(E)]
        if len(pairs) <= 10: continue
        mats = [W for k in ks if 0 <= k - off < len(Pl) and k < len(E)
                for W in [_align(blur(Pl[k - off]), blur(E[k]), masks[k])[1]] if W is not None]
        Wm = np.median(np.stack(mats), axis=0) if mats else np.eye(2, 3, dtype=np.float32)
        cost[off] = float(np.mean([_diff(_align(Pl[i], E[j], masks[j], Wm)[0], E[j], masks[j]) for i, j in pairs]))
    if not cost: return np.inf, 0, True
    off = min(cost, key=cost.get)
    near = [o for o in cost if cost[o] <= cost[off] * AMBIG + 0.005]
    flat = len(near) > 1                                            # 分不出：有 0 就当 0
    if flat and 0 in near: off = 0
    return cost[off], off, flat


def refine(E, Pf, ks, off, w, h, size):
    """ECC：补丁（缩到导出尺寸）→ 导出画面，抽样帧各配一次，返回补丁原始像素 → 导出像素的 2×3 仿射和漂移（导出像素）。
    若平台未做任何空间挪动（四角偏移 < SNAP_PX 导出像素），直接锁定精确缩放矩阵，确保放回原片时四边像素级严丝合缝。"""
    OW, OH = size
    mats = []
    for k in ks:
        i = k - off
        if i not in Pf: continue
        e_img, m = E[k]
        tpl = cv2.GaussianBlur(luma(e_img), (0, 0), 1.2).astype(np.float32)
        inp = cv2.GaussianBlur(luma(Pf[i]), (0, 0), 1.2).astype(np.float32)
        W = np.eye(2, 3, dtype=np.float32)
        try:
            _, W = cv2.findTransformECC(tpl, inp, W, cv2.MOTION_AFFINE,
                                        (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6), m, 5)
        except cv2.error:
            continue
        mats.append(W)                       # 导出像素 → 补丁缩放后像素
    if not mats: return None, None
    Wm = np.median(np.stack(mats), axis=0)
    drift = float(max(np.abs(mt[:, 2] - Wm[:, 2]).max() for mt in mats))
    A = np.vstack([Wm, [0, 0, 1]])
    inv = np.linalg.inv(A)                   # 补丁缩放后像素 → 导出像素
    sx, sy = OW / w, OH / h                  # 补丁原始像素 → 缩放后像素（像素中心约定）
    S = np.array([[sx, 0, 0.5 * (sx - 1)], [0, sy, 0.5 * (sy - 1)], [0, 0, 1]], dtype=np.float64)
    corners_e = np.array([[-0.5, -0.5, 1.0], [OW - 0.5, -0.5, 1.0], [-0.5, OH - 0.5, 1.0], [OW - 0.5, OH - 0.5, 1.0]]).T
    corner_shift = float(np.linalg.norm((inv @ corners_e)[:2] - corners_e[:2], axis=0).max())
    if corner_shift < SNAP_PX and drift < SNAP_PX * 2:
        return S[:2], 0.0
    return (inv @ S)[:2], drift


def to_original(Ape, rec, pw=None, ph=None):
    """补丁像素 → 导出像素（2×3）再串 导出 → 原片（导出档案的变换），返回 补丁.变换 格式。
    当 ECC 含轻微错切或非等比缩放时，在整个补丁画幅 3×3 网格上做 4 自由度相似变换最小二乘投影，
    避免仅绕左上角 (0,0) 丢弃错切导致中心与右/下边缘偏移 1–4 像素。"""
    t = rec['变换']
    T = np.array([[t['缩放'], 0, t['tx']], [0, t['缩放'], t['ty']], [0, 0, 1]], dtype=np.float64)
    A = (T @ np.vstack([Ape, [0, 0, 1]]))[:2]
    aniso = abs(math.hypot(A[0, 0], A[1, 0]) / max(1e-12, math.hypot(A[0, 1], A[1, 1])) - 1)
    if pw is None or ph is None:
        pw, ph = rec['输出尺寸']
    xs = np.linspace(-0.5, pw - 0.5, 3)
    ys = np.linspace(-0.5, ph - 0.5, 3)
    pts = np.array([[x, y, 1.0] for y in ys for x in xs], dtype=np.float64)
    dst = (A @ pts.T).T
    M_ls = np.zeros((2 * len(pts), 4), dtype=np.float64)
    rhs = np.zeros(2 * len(pts), dtype=np.float64)
    M_ls[0::2, 0] = pts[:, 0]; M_ls[0::2, 1] = -pts[:, 1]; M_ls[0::2, 2] = 1.0; rhs[0::2] = dst[:, 0]
    M_ls[1::2, 0] = pts[:, 1]; M_ls[1::2, 1] = pts[:, 0];  M_ls[1::2, 3] = 1.0; rhs[1::2] = dst[:, 1]
    c_fit, s_fit, tx_fit, ty_fit = np.linalg.lstsq(M_ls, rhs, rcond=None)[0]
    sc = math.hypot(c_fit, s_fit)
    rot = math.degrees(math.atan2(s_fit, c_fit))
    if abs(rot) < 1e-7: rot = 0.0
    return {'缩放': float(sc), '旋转': float(rot), 'tx': float(tx_fit), 'ty': float(ty_fit)}, float(aniso)


def core_rects(d, rec):
    """颜色块在这次导出范围里走过的外接框（原片坐标），每块一个。"""
    out = []
    for c in rec['颜色块']:
        rs = [boxes.block_rect(c, n) for n in range(rec['入点'], rec['出点'] + 1)]
        x0 = min(r[0] for r in rs); y0 = min(r[1] for r in rs)
        x1 = max(r[0] + r[2] for r in rs); y1 = max(r[1] + r[3] for r in rs)
        bx, by, bw, bh = rec['框']                       # 涂色只在导出框里
        r = [round(max(x0, bx), 2), round(max(y0, by), 2), round(min(x1, bx + bw), 2), round(min(y1, by + bh), 2)]
        if r[0] < r[2] and r[1] < r[3]: out.append(r)          # 整块在导出框外的不算
    return out


def assign(cost, nsegs):
    """cost[i][j] = 第 i 个文件对第 j 段的差（缺 = inf）。返回 (每个文件对到的段下标, 怎么定的)。
    取总差最小的对法；第二好的对法只差不到 2%（画面分不出：固定机位、各段一样像）就按导入顺序（文件 i → 第 i 段）。
    第二好的对法至少换掉最好对法里的一对：逐个禁掉一对重解，取最小。"""
    from scipy.optimize import linear_sum_assignment
    big = np.where(np.isfinite(np.array(cost, float)), np.array(cost, float), 1e6)
    n = len(big)

    def solve(C):
        r, c = linear_sum_assignment(C)
        m = [int(c[list(r).index(i)]) for i in range(n)]
        return m, float(C[range(n), m].sum())

    best, tot = solve(big)
    second = np.inf
    for i in range(n):
        C = big.copy(); C[i, best[i]] = 1e6
        if n <= C.shape[1] and (C < 1e6).sum(axis=1).min() > 0: second = min(second, solve(C)[1])
    if second <= tot * AMBIG + 0.01 and n <= nsegs:
        order = list(range(n))
        if big[range(n), order].sum() <= tot * AMBIG + 0.01: return order, '导入顺序（画面分不出）'
    return best, '画面'


def recognize(d, files, say=print, progress=None):
    """files：一个补丁各段的文件（工程里的绝对路径）。返回认出的结果，或 None（不是从我们导出的素材生成的）。"""
    info, table = [], {}
    for fi, path in enumerate(files):
        w, h, n_p = probe(path)
        cands = candidates(d, w, h)
        if not cands: say(f'{path}：宽高比和哪次导出都对不上'); return None
        info.append((w, h, n_p))
        for rec, sn in cands:
            (sc, off), E, Pf, ks = match_segment(d, path, w, h, n_p, rec, sn)
            table[(fi, rec['编号'], sn)] = (sc, off, E, Pf, ks)
            say(f'  {path.rsplit("/", 1)[-1]} 对 导出{rec["编号"]:02d} 第 {sn} 段：差 {sc:.2f}，时间差 {off}')
        if progress: progress(fi + 1, 2 * len(files))
    # 哪次导出：每个文件在这次导出里最像的段都要 < MATCH；几次都行（同样的设置导出了两次）取总差小的、再取新的
    recs = {r['编号']: r for r in d.get('导出档案', [])}
    ok = []
    for no, rec in recs.items():
        best = [min((table.get((fi, no, s['段']), (np.inf,))[0] for s in rec['段']), default=np.inf) for fi in range(len(files))]
        if len(files) <= len(rec['段']) and max(best) < MATCH: ok.append((sum(best), -no, no))
    if not ok:
        say('认不出：没有哪次导出和各段都像（差都在 %d 色阶以上）' % MATCH)
        return None
    no = sorted(ok)[0][2]; rec = recs[no]
    cost = [[table.get((fi, no, s['段']), (np.inf,))[0] for s in rec['段']] for fi in range(len(files))]
    order, how = assign(cost, len(rec['段']))
    say(f'认出：导出{no:02d}，各文件对到第 {[j + 1 for j in order]} 段（{how}）')
    size = tuple(rec['输出尺寸'])
    segs = []
    for fi, (path, j) in enumerate(zip(files, order)):
        w, h, n_p = info[fi]
        sn = j + 1
        sc, off, E, Pf, ks = table[(fi, no, sn)]
        others = [table[(fi, no, s['段'])][0] for s in rec['段'] if s['段'] != sn]
        second = min(others, default=np.inf)
        _, off2, flat = fine_offset(d, rec, sn, path, w, h, n_p, ks)
        if off2 != off:
            say(f'  整段逐帧比：时间差改为 {off2}（抽样时是 {off}）' + ('，画面分不出，当 0' if flat else ''))
            off = off2
            need = sorted({k - off for k in ks if 0 <= k - off < n_p})
            Pf = _patch_frames(path, w, h, need, size, color_of(d['原片']['文件'])['矩阵'])
        Ape, drift = refine(E, Pf, ks, off, w, h, size)
        if Ape is None: say('配准失败'); return None
        tf, aniso = to_original(Ape, rec, w, h)
        s = rec['段'][j]
        segs.append({'文件': path, '导出': no, '段号': sn, '起帧': s['起帧'], '起点': s['起帧'] + off, '变换': tf,
                     '差值': round(sc, 2), '第二像': round(float(second), 2) if np.isfinite(second) else None,
                     '时间差分不出': flat, '漂移': round(drift * rec['变换']['缩放'], 2), '非等比': round(aniso, 4),
                     '补丁帧数': n_p, '导出帧数': s['帧数']})
        if progress: progress(len(files) + fi + 1, 2 * len(files))
    if len({s['段号'] for s in segs}) != len(segs): say('两个文件对到了同一段'); return None
    segs.sort(key=lambda s: s['段号'])
    return {'导出': no, '平台': rec['平台'], '段': segs, '段对应': how, '核心区': core_rects(d, rec),
            '范围': [rec['入点'], rec['出点']], '变换': segs[0]['变换']}
