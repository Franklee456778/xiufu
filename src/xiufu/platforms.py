"""生成平台规格表（2026-11-27，用户定）：导出、提升画质、Mac 时间轴的分段都查这张表，以后加平台只改这里。

每个平台：
  最长      默认单段最多几秒（None = 不限，整条一段）。用户可在界面或参数里自选秒数（max_sec）覆盖默认值
  可选秒数   界面快捷档位（0 表示整条不切分；用户也可手填任意秒数）
  重叠      超长分段时，下一段从上一段结束前几秒开始。帧数 = round(秒 × 帧率)
  整秒      平台时长要填整数秒：取不短于这一段的最小整数秒（防截掉尾音），报告里给「平台时长」
  说明      给人看的一句话（界面提示、MCP 说明都用它）
"""
import math, re

from fractions import Fraction

SPECS = {
    'H3':          {'最长': None, '可选秒数': [0],     '重叠': 0, '整秒': False, '说明': 'H3 默认整条导出（也可手动输入切分时间点分段）'},
    'Flow':        {'最长': 8,    '可选秒数': [8, 0],  '重叠': 2, '整秒': False, '说明': 'Flow 默认每段 ≤8 秒自动分段（段间重叠 2 秒供光流平滑剪辑）；也可填切分时间点或选整条'},
    'Seedance2.5': {'最长': None, '可选秒数': [0],     '重叠': 0, '整秒': True,  '说明': 'Seedance 2.5 默认整条导出（也可手动输入切分时间点分段；平台时长取不短于片段的最小整数秒）'},
}
ALIASES = {'SD2.5': 'Seedance2.5', 'Seedance 2.5': 'Seedance2.5', 'seedance2.5': 'Seedance2.5', 'sd2.5': 'Seedance2.5',
           'h3': 'H3', 'flow': 'Flow'}
NAMES = tuple(SPECS)


def fps_fraction(fps):
    """'24/1'、'24000/1001'、24 → Fraction。"""
    if isinstance(fps, str) and '/' in fps:
        a, b = fps.split('/')
        return Fraction(int(a), int(b))
    return Fraction(fps).limit_denominator(1001)


def name_of(platform):
    """平台名规整（认 SD2.5 / Seedance 2.5 这类别名）；不认识就报错。"""
    p = ALIASES.get(platform, platform)
    if p not in SPECS: raise ValueError(f'平台只能是 {" / ".join(NAMES)}，不是「{platform}」')
    return p


def norm_max_sec(max_sec):
    """规整用户自选的单段秒数：None = 用平台默认；0 = 整条不切分；正数 = 单段最长秒数（≥ 1 秒）。"""
    if max_sec is None or max_sec == '': return None
    v = float(max_sec)
    if v == 0: return 0.0
    if v < 1 or not math.isfinite(v): raise ValueError(f'单段秒数要 ≥ 1 秒（或填 0 表示整条不切分），不是 {max_sec!r}')
    return round(v, 3)


def norm_cuts(cuts):
    """规整用户手动输入的切分时间点（相对导出起点的秒数）：支持 "6"、"6, 14"、"6，14"、[6, 14]；空返回 None。"""
    if cuts is None or cuts == '' or cuts == []: return None
    if isinstance(cuts, (int, float)):
        raw = [cuts]
    elif isinstance(cuts, str):
        parts = [x.strip() for x in re.split(r'[,，;；\s]+', cuts.strip()) if x.strip()]
        if not parts: return None
        try: raw = [float(x) for x in parts]
        except ValueError: raise ValueError(f'切分时间点格式不对：「{cuts}」（请填秒数，多段用逗号隔开，如 6 或 6, 14）')
    elif isinstance(cuts, (list, tuple)):
        raw = [float(x) for x in cuts if x is not None and str(x).strip() != '']
        if not raw: return None
    else:
        raise ValueError(f'切分时间点格式不对：{cuts!r}')
    out = []
    for v in raw:
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f'切分时间点要是大于 0 的秒数，不是 {v!r}')
        out.append(round(v, 3))
    return sorted(set(out))


def seg_plan(a, b, fps, platform, max_sec=None, cuts=None):
    """帧范围 [a, b)（b 不含）怎么分段，返回 [[起, 止), ...]。
    - cuts 给了（如 [6] 或 [6, 14]）：按切分时间点分段；H3 / SD2.5 / 转深度紧挨切开（14s 填 6 → 0–6s 与 6–14s）；
      Flow 自动在每个切点处向短段一侧优先分配 2 秒重叠（供合成光流平滑剪辑）。
    - max_sec=0：整条一段不切；max_sec>0：按每段 ≤max_sec 自动分段；max_sec=None：按平台默认（Flow ≤8s，H3/SD2.5 整条）。"""
    s = SPECS[name_of(platform)]
    if b <= a: raise ValueError(f'范围是空的（{a}–{b}）')
    F = fps_fraction(fps)
    cs = norm_cuts(cuts)
    if cs:
        c_frames = sorted({a + round(Fraction(str(t)) * F) for t in cs})
        inner = [c for c in c_frames if a < c < b]
        if not inner:
            tot = float((b - a) / F)
            raise ValueError(f'切分时间点 {cs} 秒不在当前片段时长（0–{tot:.2f} 秒）内')
        pts = [a] + inner + [b]
        ov_sec = s['重叠']
        if ov_sec <= 0:
            return [[pts[i], pts[i + 1]] for i in range(len(pts) - 1)]
        ov_want = round(Fraction(str(ov_sec)) * F)
        starts = [a]
        ends = []
        for k in range(1, len(pts) - 1):
            L = pts[k] - pts[k - 1]
            R = pts[k + 1] - pts[k]
            O = min(ov_want, max(0, min(L, R) - 2))
            o_right = min(O, max(0, (O + R - L) // 2))
            o_left = O - o_right
            ends.append(min(b, pts[k] + o_right))
            starts.append(max(a, pts[k] - o_left))
        ends.append(b)
        return [[st, en] for st, en in zip(starts, ends)]

    ms = norm_max_sec(max_sec)
    limit = s['最长'] if ms is None else (None if ms == 0 else ms)
    if limit is None: return [[a, b]]
    L = max(2, math.floor(Fraction(str(limit)) * F))
    ov_sec = s['重叠'] if s['重叠'] > 0 else 2
    O = min(round(Fraction(str(ov_sec)) * F), max(0, L - 1))
    segs, st = [], a
    while True:
        e = min(st + L, b)
        segs.append([st, e])
        if e >= b: return segs
        st = e - O


def spec_text(platform, max_sec=None, cuts=None):
    """当前分段规则说明（反映切分时间点或自选秒数）。"""
    p = name_of(platform); s = SPECS[p]
    cs = norm_cuts(cuts)
    if cs:
        pts = '、'.join(f'{int(v) if float(v).is_integer() else v}s' for v in cs)
        if s['重叠'] > 0:
            return f'{p}：在 {pts} 处切分（自动留 {s["重叠"]} 秒重叠供光流平滑剪辑）'
        return f'{p}：在 {pts} 处切分'
    ms = norm_max_sec(max_sec)
    if ms is None: return s['说明']
    if ms == 0: return f'{p}：整条一段导出（不切分）'
    ov = s['重叠'] if s['重叠'] > 0 else 2
    s_txt = int(ms) if float(ms).is_integer() else ms
    return f'{p}：每段 ≤{s_txt} 秒（自选）、段间重叠 {ov} 秒'


def platform_seconds(frames, fps, platform):
    """这一段在平台上要填的时长（秒）：整秒平台取不短于片段的最小整数秒（26.4 秒 → 27，正好 23.0 秒 → 23；
    和 04镜、02镜 实际填的一致），其他平台给实际秒数。"""
    F = fps_fraction(fps)
    sec = Fraction(frames) / F
    if SPECS[name_of(platform)]['整秒']: return int(math.ceil(sec))
    return round(float(sec), 3)


def table():
    """给 MCP / 界面看的规格表。"""
    return [{'平台': k, **v} for k, v in SPECS.items()]
