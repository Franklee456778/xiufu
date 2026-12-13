"""一键求解（M2）：补丁导入以后，认补丁 → 对齐 → 自动求解，一步做完（任务进程里跑），结果由引擎一次写进工程（可撤销）。

- 认得出（是用我们导出的素材生成的）：时间、位置按导出档案算，只做细调（recognize）；核心区 = 颜色块；补丁只覆盖导出的入点–出点
- 认不出（老办法做的补丁）：测量（measure，patchkit 那套：音频初值 + 画面复核、空间映射）；核心区从差值图找
- 然后自动求解替换区、清晰度、调色、多段拼接（auto）
"""
import math, os

import numpy as np

from . import auto
from .recognize import recognize


def job_args(P, patch):
    d = P.data
    p = d['补丁'][patch]
    return {'工程数据': {k: d[k] for k in ('原片', '导出档案')}, '音频': d.get('音频'), '补丁': patch, '名字': p['名字'],
            '文件': [P.path(s['文件']) for s in p['段']], '帧数': d['原片']['帧数'],
            'out': P.path(os.path.join('测量', 'solve'))}


def run(a, progress=None, say=print):
    d = a['工程数据']; o = d['原片']
    say(f'认补丁：{[os.path.basename(f) for f in a["文件"]]}')
    rec = recognize(d, a['文件'], say=say)
    if rec:
        order = [a['文件'].index(s['文件']) for s in rec['段']]          # 认出来的段序（按导出段号）
        geo = {'方式': '已知几何', '段序': order, '起点': [s['起点'] for s in rec['段']], '段变换': [s['变换'] for s in rec['段']],
               '可用帧数': [s['导出帧数'] - (s['起点'] - s['起帧']) for s in rec['段']],
               '变换': rec['变换'], '核心区': rec['核心区'], '范围': rec['范围'],
               '来源导出': {'编号': rec['导出'], '平台': rec['平台'], '段对应': rec['段对应'],
                         '段': [{k: s[k] for k in ('段号', '差值', '第二像', '时间差分不出', '漂移', '补丁帧数', '导出帧数')}
                               for s in rec['段']]}}
        files = [s['文件'] for s in rec['段']]
        say(f'认出：导出{rec["导出"]:02d}，段 {[s["段号"] for s in rec["段"]]}（{rec["段对应"]}），起点 {geo["起点"]}，漂移 {[s["漂移"] for s in rec["段"]]}')
    else:
        from .measure import measure_run
        say('不是从导出素材生成的：按老办法测量')
        os.makedirs(a['out'], exist_ok=True)
        rep = measure_run(o['文件'], a['文件'], a['out'], a.get('音频'))
        segs = rep.get('segments', [])
        if len(segs) != len(a['文件']): raise RuntimeError('测量没有给出每一段的结果')
        tfs = [{'缩放': float(x['scale']), '旋转': float(x['rot_deg']), 'tx': float(x['tx']), 'ty': float(x['ty'])}
               for x in (s['geo'] for s in segs)]
        # 各段测出的变换只差测量误差（补丁四角落到原片上差不到 0.5 像素：老办法同一个裁切）就取平均共用一个；
        # 差得多（各段分开生成、各自挪了）就每段各用各的
        from .compose import probe
        pw, ph, _ = probe(a['文件'][0])
        def corners(t):
            r = math.radians(t['旋转']); c, s_ = t['缩放'] * math.cos(r), t['缩放'] * math.sin(r)
            return np.array([[c * x - s_ * y + t['tx'], s_ * x + c * y + t['ty']] for x, y in ((0, 0), (pw, 0), (0, ph), (pw, ph))])
        same = all(np.abs(corners(t) - corners(tfs[0])).max() < 0.5 for t in tfs)
        avg = {k: float(np.mean([t[k] for t in tfs])) for k in tfs[0]}
        geo = {'方式': '测量', '段序': list(range(len(segs))), '起点': [int(s['start']) for s in segs],
               '段变换': [None] * len(segs) if same else tfs,
               '变换': avg if same else tfs[0], '核心区': None, '范围': None, '测量警告': rep.get('warnings', [])}
        files = a['文件']
    aa = {'原片': o['文件'], '宽': o['宽'], '高': o['高'], '帧数': a['帧数'], '补丁': a['补丁'], '名字': a['名字'],
          '变换': geo['变换'], '段': [{'文件': f, '起点': st, '变换': tv, '可用帧数': u}
                                     for f, st, tv, u in zip(files, geo['起点'], geo['段变换'], geo.get('可用帧数') or [None] * len(files))],
          '核心区': geo['核心区'], '范围': geo['范围'], 'out': a['out']}
    from .compose import probe
    s0 = aa['段'][0]; pw, ph, _ = probe(s0['文件'])
    aa['工作区'] = auto.patch_box(s0['变换'] or aa['变换'], pw, ph, o['宽'], o['高'])
    r = auto.run(aa, progress=progress, say=say)
    return {'几何': geo, '参数': r['参数'], '报告': {**r['报告'], '对齐方式': geo['方式'],
                                                  **({'来源导出': geo['来源导出']} if '来源导出' in geo else {}),
                                                  **({'测量警告': geo['测量警告']} if geo.get('测量警告') else {})}}
