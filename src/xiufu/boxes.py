"""导出框、颜色块、分段的几何规则（工程命令、导出任务、界面预览都用这一套）。

坐标：原片像素，像素边缘在整数上（第 i 列像素占 [i, i+1)），和界面上画框的坐标一致。
导出框：方向 竖（9:16）/ 横（16:9）。宽高严格按比例：竖框宽 9k、高 16k，横框宽 16k、高 9k（k 是整数），
        缩放到 1080×1920 / 1920×1080 时横竖倍数完全一样，导出画面 → 原片就是精确的「缩放 + 平移」。
颜色块：实心矩形 [x, y, 宽, 高]（可以有小数），颜色 红 / 黑 / 绿。
        整段固定的块只有一个关键帧，帧号为 None；打了关键帧的块，关键帧之间直线过渡，第一个之前、最后一个之后不动。
入点、出点：都是包含在内的帧号（和剪辑软件一样，出点那一帧也导出）。
"""
import math
from fractions import Fraction

RATIO = {'竖': (9, 16), '横': (16, 9)}
OUT = {'竖': (1080, 1920), '横': (1920, 1080)}
COLORS = {'红': (255, 0, 0), '黑': (0, 0, 0), '绿': (0, 255, 0)}
from .platforms import NAMES as PLATFORMS, fps_fraction        # 平台规格表在 platforms.py（11-27 起）


def norm_box(orient, rect, W, H):
    """把 [x, y, 宽(, 高)] 规整成严格比例的整数框（宽取比例单位的整数倍，四舍五入），放不下就缩小，超出画面就推回画面内。"""
    if orient not in RATIO: raise ValueError(f'导出框方向只能是 竖 或 横，不是「{orient}」')
    a, b = RATIO[orient]
    kmax = min(W // a, H // b)
    if kmax < 2: raise ValueError(f'原片 {W}×{H} 太小，放不下{orient}版导出框')
    x, y, w = float(rect[0]), float(rect[1]), float(rect[2])
    k = min(max(2, round(w / a)), kmax)
    w, h = a * k, b * k
    x = min(max(0, round(x)), W - w); y = min(max(0, round(y)), H - h)
    return [int(x), int(y), int(w), int(h)]


def reorient(box, orient, W, H):
    """换方向：中心不动，比例单位 k 不变（竖 9k×16k ↔ 横 16k×9k），放不下就缩小。"""
    x, y, w, h = box
    a, b = RATIO[orient]
    k = max(w, h) // max(a, b)
    cx, cy = x + w / 2, y + h / 2
    return norm_box(orient, [cx - a * k / 2, cy - b * k / 2, a * k], W, H)


def scale_of(box, orient):
    """原片像素 / 导出像素（> 1 是缩小，< 1 是放大）。"""
    return box[2] / OUT[orient][0]


def zoom_of(box, orient):
    """界面上显示的放大倍数（导出像素 / 原片像素）。"""
    return OUT[orient][0] / box[2]


def export_transform(box, orient):
    """导出画面像素 → 原片像素，和 补丁.变换 同一约定（像素下标，像素中心在整数上；合成里 warpAffine 直接用）。"""
    s = scale_of(box, orient)
    return {'缩放': s, '旋转': 0.0, 'tx': box[0] + 0.5 * (s - 1), 'ty': box[1] + 0.5 * (s - 1)}


def norm_rect(rect):
    x, y, w, h = (float(v) for v in rect)
    if w < 1 or h < 1: raise ValueError('颜色块至少要 1×1 像素')
    return [round(x, 2), round(y, 2), round(w, 2), round(h, 2)]


def timed_keys(block):
    return sorted((k for k in block['关键帧'] if k['帧'] is not None), key=lambda k: k['帧'])


def block_rect(block, n):
    """颜色块第 n 帧的位置 [x, y, 宽, 高]（原片坐标）。"""
    ks = timed_keys(block)
    if not ks: return list(block['关键帧'][0]['框'])
    if n <= ks[0]['帧']: return list(ks[0]['框'])
    if n >= ks[-1]['帧']: return list(ks[-1]['框'])
    for k0, k1 in zip(ks, ks[1:]):
        if k0['帧'] <= n <= k1['帧']:
            t = (n - k0['帧']) / (k1['帧'] - k0['帧'])
            return [a + (b - a) * t for a, b in zip(k0['框'], k1['框'])]


def painted(rect, box, orient):
    """颜色块在导出画面上实际涂的像素 [x0, y0, x1, y1)（半开区间）：像素中心落在块里的都涂，不外扩。整块在画面外返回 None。"""
    s = scale_of(box, orient); OW, OH = OUT[orient]
    x, y, w, h = rect

    def span(a0, a1, n):
        i0 = math.ceil((a0 - 1e-9) / s - 0.5)
        i1 = math.ceil((a1 - 1e-9) / s - 0.5)
        return max(0, min(i0, n)), max(0, min(i1, n))

    i0, i1 = span(x - box[0], x + w - box[0], OW)
    j0, j1 = span(y - box[1], y + h - box[1], OH)
    if i1 <= i0 or j1 <= j0: return None
    return [i0, j0, i1, j1]


def seg_plan(a, b, fps, platform, max_sec=None, cuts=None):
    """导出的帧范围 [a, b)（b 不含）怎么分段，返回 [[起, 止), ...]。规则查平台规格表（platforms.py）；cuts 为切分时间点秒数，max_sec 可覆盖单段最长秒数（0=整条）。"""
    from . import platforms
    return platforms.seg_plan(a, b, fps, platform, max_sec=max_sec, cuts=cuts)
