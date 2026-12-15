"""按遮罩涂的颜色块（0.5）：导出生成素材时，颜色块不是矩形而是遮罩的形状（第22镜和声：每件衣服一个 SAM 对象，衣服涂纯绿、鞋不改）。

颜色块里多一项「遮罩」：{"引用": ["素材名#对象", ...], "外扩": 4, "补洞": true, "羽化": 0.7, "门槛": 127, "换帧": {"0": 1}}
- 每帧：几份遮罩取最大 → 二值化（不留半透明的原色）→ 补洞（扣子、口袋缝一起涂）→ 外扩（盖住边上残留的原色，拿去生成补丁大概盖住就行）
  → 高斯羽化（只留约 1 像素抗锯齿）。照搬第22镜 涂绿处理/涂绿.py（scipy：外扩 = 十字结构元迭代）
- 换帧：某帧用别的帧的遮罩（给 SAM 提示的那帧直接出的遮罩发花，用下一帧传播出来的）
- 颜色块的「关键帧」只存一个整段固定的外接框（全段遮罩的并集 + 外扩）：界面画框、认补丁时「颜色块以外比」都用它（保守）
- 导出时：遮罩在原片坐标 → 裁导出框 → 缩到导出尺寸（放大倍数 1 时不缩）→ 和颜色按透明度混
"""
import numpy as np
from scipy import ndimage as nd

DEFAULT = {'外扩': 4, '补洞': True, '羽化': 0.7, '门槛': 127, '换帧': {}}


def spec(s):
    return {**DEFAULT, **(s or {})}


def alpha(arrs, n, sp):
    """这一帧的透明度（遮罩裁切大小，float32 0–1）。arrs = [(数组, 对象序号), ...]（同一个裁切）。"""
    sp = spec(sp)
    k = int(sp['换帧'].get(str(n), n))
    m = None
    for A, j in arrs:
        a = np.asarray(A[min(k, len(A) - 1), j])
        m = a if m is None else np.maximum(m, a)
    m = m > sp['门槛']
    out = np.zeros(m.shape, np.float32)
    rows, cols = np.flatnonzero(m.any(1)), np.flatnonzero(m.any(0))
    if not len(rows): return out
    # 只在遮罩外接框外扩一圈的窗口里算（界面每帧取、导出每帧涂都走这里；窗口外全是 0）。和整幅算逐位相同：
    # 窗口边上至少留 (外扩 + 高斯半径 + 2) 圈 0，补洞（十字连通到边的背景）、十字外扩、高斯（reflect 边界）在窗口里外都一样；
    # 窗口碰到裁切边时就是裁切边，和原来一样
    r = int(sp['外扩'] or 0) + (int(4.0 * float(sp['羽化']) + 0.5) if sp['羽化'] else 0) + 2
    y0, y1 = max(0, rows[0] - r), min(m.shape[0], rows[-1] + 1 + r)
    x0, x1 = max(0, cols[0] - r), min(m.shape[1], cols[-1] + 1 + r)
    w = m[y0:y1, x0:x1]
    if sp['补洞']: w = nd.binary_fill_holes(w)
    if sp['外扩']: w = nd.binary_dilation(w, iterations=sp['外扩'])
    out[y0:y1, x0:x1] = nd.gaussian_filter(w.astype(np.float32), sp['羽化']) if sp['羽化'] else w
    return out


def union_bbox(arrs, crop, sp):
    """全段遮罩并集的外接框（原片坐标 [x, y, 宽, 高]），加外扩和羽化的余量。"""
    sp = spec(sp)
    N = len(arrs[0][0])
    rows = cols = None
    for n in range(N):
        m = None
        for A, j in arrs:
            a = np.asarray(A[n, j]) > sp['门槛']
            m = a if m is None else (m | a)
        r, c = m.any(1), m.any(0)
        rows = r if rows is None else (rows | r); cols = c if cols is None else (cols | c)
    if not rows.any(): raise ValueError('遮罩整段都是空的')
    pad = sp['外扩'] + int(np.ceil(3 * (sp['羽化'] or 0))) + 1
    y0, y1 = np.nonzero(rows)[0][[0, -1]]; x0, x1 = np.nonzero(cols)[0][[0, -1]]
    x, y, w, h = crop
    X0, Y0 = max(x + x0 - pad, x), max(y + y0 - pad, y)
    X1, Y1 = min(x + x1 + 1 + pad, x + w), min(y + y1 + 1 + pad, y + h)
    return [int(X0), int(Y0), int(X1 - X0), int(Y1 - Y0)]


def to_export(a, crop, box, out_size, interp=None):
    """原片坐标（裁切 crop）上的透明度 → 导出画面（裁 box、缩到 out_size）上的透明度。"""
    import cv2
    x, y, w, h = crop
    bx, by, bw, bh = box
    OW, OH = out_size
    full = np.zeros((bh, bw), np.float32)
    ix0, iy0 = max(x, bx), max(y, by); ix1, iy1 = min(x + w, bx + bw), min(y + h, by + bh)
    if ix1 > ix0 and iy1 > iy0:
        full[iy0 - by:iy1 - by, ix0 - bx:ix1 - bx] = a[iy0 - y:iy1 - y, ix0 - x:ix1 - x]
    if (bw, bh) == (OW, OH): return full
    return cv2.resize(full, (OW, OH), interpolation=cv2.INTER_AREA if bw > OW else cv2.INTER_LINEAR)
