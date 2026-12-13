"""生成平台规格表（2026-11-27，用户定）：导出、提升画质、Mac 时间轴的分段都查这张表，以后加平台只改这里。

每个平台：
  最长   单段最多几秒（None = 不限，整条一段）。帧数 = floor(秒 × 帧率)
  重叠   超长分段时，下一段从上一段结束前几秒开始。帧数 = round(秒 × 帧率)
  整秒   平台时长要填整数秒：取不短于这一段的最小整数秒（防截掉尾音），报告里给「平台时长」
  说明   给人看的一句话（界面提示、MCP 说明都用它）
H3：一段整条（H3 自己的分段在 H3 工作台里算）；Flow：每段 ≤10 秒、重叠 2 秒（10-17 定）；Seedance 2.5：单条 ≤30 秒（11-27 定），
超长按 30 秒分段、重叠 2 秒（11-27 用户同意和 Flow 一样）。
"""
import math

from fractions import Fraction

SPECS = {
    'H3':          {'最长': None, '重叠': 0, '整秒': False, '说明': 'H3 一段整条'},
    'Flow':        {'最长': 10,   '重叠': 2, '整秒': False, '说明': 'Flow 每段 ≤10 秒、段间重叠 2 秒'},
    'Seedance2.5': {'最长': 30,   '重叠': 2, '整秒': True,  '说明': 'Seedance 2.5 单条 ≤30 秒，超长分段重叠 2 秒；平台时长取不短于片段的最小整数秒'},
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


def seg_plan(a, b, fps, platform):
    """帧范围 [a, b)（b 不含）怎么分段，返回 [[起, 止), ...]。最长内一段整条；超长每段最多「最长」秒（帧数向下取整），
    下一段从上一段结束前「重叠」秒开始，最后一段照实（不补）。"""
    s = SPECS[name_of(platform)]
    if b <= a: raise ValueError(f'范围是空的（{a}–{b}）')
    if s['最长'] is None: return [[a, b]]
    F = fps_fraction(fps)
    L, O = math.floor(s['最长'] * F), round(s['重叠'] * F)
    segs, st = [], a
    while True:
        e = min(st + L, b)
        segs.append([st, e])
        if e >= b: return segs
        st = e - O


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
