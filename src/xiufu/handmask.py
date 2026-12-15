"""手画遮罩（0.5）：用户在某一帧用笔画出要涂的范围（如沿胳膊画一块），当 SAM 2 的提示逐帧跟踪，导出时按每帧的形状涂红 / 黑 / 绿。

颜色块里多一项「手画」，「遮罩」和按遮罩涂的颜色块同一套（maskpaint.py：二值化 → 补洞 → 外扩 → 约 1 像素抗锯齿）：
  "手画": {"裁切": [x, y, 宽, 高],                      // 跟踪、画笔都在这个框里（原片坐标，偶数）：导出框外扩一圈，笔画画到外面就跟着扩大
          "提示帧": {"0": {"底": null, "笔画": [{"粗": 40, "擦": false, "点": [[x, y], ...]}, ...]},
                    "86": {"底": {"文件": "缓存/素材/手画7/遮罩_….npy", "帧": 86}, "笔画": [...]}},
          "跟踪": {"素材": "手画7", "指纹": "…", "任务": "…", "可疑": [[a, b], ...], ...} | 没有,
          "旧了": false}                                 // = stale()，每次改笔画、跟踪完时记下（界面用）
  "遮罩": {"引用": [] 没跟踪 | ["手画7#遮罩"], "外扩": 4, "补洞": true, "羽化": 0.7}
- 笔画：原片像素坐标（绝对），粗 = 笔刷直径；按顺序画，后面的「擦」擦掉前面的（圆头、圆角的粗线）
- 底：在跟踪结果上修的帧，从那一帧的跟踪结果（当时的文件和它的裁切，不会被重跟覆盖）开始加减；没跟踪时在别的帧画，先抄一份最近提示帧的内容
- 提示帧画好的形状（二值）给 SAM 2 当提示（add_new_mask），从最早的提示帧往后传、再往前传；
  跟完提示帧直接用画的形状（SAM 出的遮罩是 256 低分辨率放大的，边没有画的准）
- 没跟踪：每帧涂前面最近的提示帧的形状（第一个提示帧之前用第一个）
- 改了笔画没重跟：「跟踪.指纹」对不上 = 旧了；导出仍用上次的跟踪结果，plan 里警告
"""
import hashlib, json

import numpy as np, cv2

from . import plat
from . import maskpaint

DEFAULT = {'外扩': 4, '补洞': True, '羽化': 0.7}


def crop_for(box, W, H):
    """导出框外扩一圈（框边长的 6%，至少 32 像素），对齐到偶数、裁在画面内。"""
    x, y, w, h = box
    m = max(32, int(0.06 * max(w, h)))
    x0, y0 = max(0, x - m) // 2 * 2, max(0, y - m) // 2 * 2
    x1, y1 = min(W, x + w + m), min(H, y + h + m)
    return [x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2]


def grow_crop(crop, strokes, W, H, margin=32):
    """裁切扩大到包住全部笔画（笔刷半径 + margin），对齐到偶数、裁在画面内。没画到外面就原样返回。"""
    x0, y0, x1, y1 = crop[0], crop[1], crop[0] + crop[2], crop[1] + crop[3]
    for s in strokes:
        P = np.float64(s['点']); r = s['粗'] / 2 + margin
        x0, y0 = min(x0, P[:, 0].min() - r), min(y0, P[:, 1].min() - r)
        x1, y1 = max(x1, P[:, 0].max() + r), max(y1, P[:, 1].max() + r)
    x0, y0 = max(0, int(np.floor(x0))) // 2 * 2, max(0, int(np.floor(y0))) // 2 * 2
    x1, y1 = min(W, int(np.ceil(x1))), min(H, int(np.ceil(y1)))
    return [x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2]         # 原来的裁切是偶数对齐的：扩大后一定包住它


def norm_stroke(s):
    """核对、规整一笔：{"粗": 直径（原片像素, ≥1）, "擦": bool, "点": [[x, y], ...]（至少 1 个点）}。"""
    if not isinstance(s, dict): raise ValueError('一笔要写成 {"粗": 直径, "擦": false, "点": [[x, y], ...]}')
    bad = set(s) - {'粗', '擦', '点'}
    if bad: raise ValueError(f'一笔里不认识：{sorted(bad)}（可用：粗、擦、点）')
    r = float(s.get('粗', 0))
    if not 1 <= r <= 2000: raise ValueError(f'笔刷粗细要在 1–2000 像素，不是 {r}')
    pts = [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in s.get('点') or []]
    if not pts: raise ValueError('一笔至少要有一个点')
    return {'粗': round(r, 1), '擦': bool(s.get('擦', False)), '点': pts}


def draw(m, strokes, crop):
    """在 m（裁切大小 uint8，0 / 255）上按顺序画笔画；擦的画 0。像素中心到笔画中心线（折线）的距离 ≤ 半径就涂（圆头、圆角）。
    坐标约定和框一样：第 i 列像素占 [i, i+1)，中心在 i + 0.5。原地改，返回 m。"""
    x0, y0 = crop[0], crop[1]
    H, W = m.shape
    for s in strokes:
        v = 0 if s['擦'] else 255
        r = s['粗'] / 2
        P = np.float64(s['点']) - [x0, y0]
        segs = list(zip(P[:-1], P[1:])) if len(P) > 1 else [(P[0], P[0])]
        for p, q in segs:
            i0, i1 = max(0, int(np.floor(min(p[0], q[0]) - r))), min(W, int(np.ceil(max(p[0], q[0]) + r)) + 1)
            j0, j1 = max(0, int(np.floor(min(p[1], q[1]) - r))), min(H, int(np.ceil(max(p[1], q[1]) + r)) + 1)
            if i1 <= i0 or j1 <= j0: continue
            X, Y = np.meshgrid(np.arange(i0, i1) + 0.5, np.arange(j0, j1) + 0.5)
            d = q - p; L = d @ d
            t = np.clip(((X - p[0]) * d[0] + (Y - p[1]) * d[1]) / L, 0, 1) if L > 0 else 0
            hit = (X - p[0] - t * d[0]) ** 2 + (Y - p[1] - t * d[1]) ** 2 <= r * r
            m[j0:j1, i0:i1][hit] = v
    return m


def base_mask(base, crop, path):
    """「底」：某次跟踪结果的某一帧（> 127 = 遮罩），按它自己的裁切放到现在的裁切里。path(相对路径) → 绝对路径。"""
    A = np.load(path(base['文件']), mmap_mode='r')
    a = np.asarray(A[min(int(base['帧']), len(A) - 1), 0])
    bx, by, bw, bh = base.get('裁切') or crop
    if a.shape != (bh, bw): raise ValueError(f'底的遮罩大小 {a.shape[::-1]} 和它的裁切 {[bw, bh]} 对不上')
    m = np.zeros((crop[3], crop[2]), np.uint8)
    ix0, iy0 = max(bx, crop[0]), max(by, crop[1])
    ix1, iy1 = min(bx + bw, crop[0] + crop[2]), min(by + bh, crop[1] + crop[3])
    if ix1 > ix0 and iy1 > iy0:
        m[iy0 - crop[1]:iy1 - crop[1], ix0 - crop[0]:ix1 - crop[0]] = np.where(a[iy0 - by:iy1 - by, ix0 - bx:ix1 - bx] > 127, 255, 0)
    return m


def prompt_mask(hand, k, path):
    """第 k 个提示帧画好的形状（裁切大小 uint8，0 / 255）。若该帧只点了跟踪锚点还没画笔画，生成锚点圆供预览与外接框计算。"""
    crop = hand['裁切']; e = hand['提示帧'][str(k)]
    m = base_mask(e['底'], crop, path) if e.get('底') else np.zeros((crop[3], crop[2]), np.uint8)
    m = draw(m, e.get('笔画') or [], crop)
    if not m.any() and e.get('点'):
        pts_strokes = [{'粗': 28.0, '擦': False, '点': [pt]} for pt in e['点']]
        m = draw(m, pts_strokes, crop)
    return m


def keys(hand):
    return sorted(int(k) for k in hand['提示帧'])


def nearest_key(hand, n):
    """没跟踪时第 n 帧用哪个提示帧：前面最近的，第一个之前用第一个。"""
    ks = keys(hand)
    return max([k for k in ks if k <= n], default=ks[0])


def fingerprint(hand):
    return hashlib.sha256(json.dumps(hand['提示帧'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def tracked(c):
    """跟踪过（导出用跟踪结果）。"""
    return bool((c.get('遮罩') or {}).get('引用'))


def stale(c):
    h = c.get('手画') or {}
    return bool(h.get('跟踪')) and h['跟踪'].get('指纹') != fingerprint(h)


def raw_box(m, crop):
    """遮罩（裁切大小）的外接框 → 原片 [x, y, 宽, 高]（不加余量）；空的返回 None。"""
    ys, xs = np.nonzero(m)
    if not len(ys): return None
    return [int(crop[0] + xs.min()), int(crop[1] + ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)]


def padded(b, crop, sp):
    """外接框加外扩和羽化的余量（和 maskpaint.union_bbox 一样），裁在裁切里。"""
    sp = {**DEFAULT, **(sp or {})}
    pad = sp['外扩'] + int(np.ceil(3 * (sp['羽化'] or 0))) + 1
    x, y, w, h = crop
    X0, Y0 = max(x, b[0] - pad), max(y, b[1] - pad)
    X1, Y1 = min(x + w, b[0] + b[2] + pad), min(y + h, b[1] + b[3] + pad)
    return [int(X0), int(Y0), int(X1 - X0), int(Y1 - Y0)]


def track_box(M, crop):
    """跟踪结果全段（> 127）的外接框（不加余量）。"""
    rows = cols = None
    for n in range(len(M)):
        a = np.asarray(M[n, 0]) > 127
        r, c = a.any(1), a.any(0)
        rows = r if rows is None else rows | r; cols = c if cols is None else cols | c
    if rows is None or not rows.any(): return None
    y0, y1 = np.nonzero(rows)[0][[0, -1]]; x0, x1 = np.nonzero(cols)[0][[0, -1]]
    return [int(crop[0] + x0), int(crop[1] + y0), int(x1 - x0 + 1), int(y1 - y0 + 1)]


def union(a, b):
    if a is None: return b
    if b is None: return a
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    return [x0, y0, max(a[0] + a[2], b[0] + b[2]) - x0, max(a[1] + a[3], b[1] + b[3]) - y0]


class Painter:
    """导出、界面取每帧涂色的透明度：paint(n) = (第 n 帧的透明度 float32 0–1, 它的裁切 [x, y, 宽, 高] 原片坐标)。
    c = 颜色块（按遮罩涂的或手画的）；assets = {素材名: 记录}；path(相对) → 绝对。
    fresh = 界面用：提示帧改过还没重跟时，那几帧显示新画的形状（导出照旧用上次的跟踪结果）。"""

    def __init__(self, c, assets, path, fresh=False):
        self.c, self.sp, self.path, self.fresh = c, c['遮罩'], path, fresh
        self.hand = c.get('手画')
        self.arrs, self.acrop, self.prompts = None, None, {}
        if tracked(c):
            self.arrs = []
            for r in c['遮罩']['引用']:
                nm, obj = r.rsplit('#', 1); rec = assets[nm]
                j = rec['对象'].index(obj) if obj in rec.get('对象', []) else int(obj)
                self.arrs.append((np.load(path(rec['文件']), mmap_mode='r'), j)); self.acrop = list(rec['裁切'])

    def _prompt(self, k):
        if k not in self.prompts: self.prompts[k] = prompt_mask(self.hand, k, self.path)[None, None]
        return self.prompts[k]

    def paint(self, n):
        if self.hand and self.arrs is None:
            return maskpaint.alpha([(self._prompt(nearest_key(self.hand, n)), 0)], 0, self.sp), list(self.hand['裁切'])
        if self.hand and self.fresh and str(n) in self.hand['提示帧'] and stale(self.c):
            return maskpaint.alpha([(self._prompt(n), 0)], 0, self.sp), list(self.hand['裁切'])
        return maskpaint.alpha(self.arrs, n, self.sp), self.acrop


def job_args(P, block, jid):
    """跟踪任务的参数：支持「纯点选跟踪点（正点 + 排除点）」「纯笔刷手画」以及「笔刷 + 跟踪锚点混合约束」三种提示交给 SAM 2 + 光流锚点防跑飞。"""
    import os
    from . import sam
    from .project import ProjectError
    _, c = P._block(P.data, block)
    h = c.get('手画')
    if not h: raise ProjectError(f'颜色块 {block} 不是手画遮罩')
    name = f'手画{block}'
    out = os.path.join(P.dir, '缓存', '素材', name, f'提示_{jid}')
    os.makedirs(out, exist_ok=True)
    prompts = []
    anchors_pos = []
    anchors_neg = []
    use_two_pass = False
    x0, y0 = h['裁切'][0], h['裁切'][1]
    for k in keys(h):
        e = h['提示帧'][str(k)]
        pos = [[float(px), float(py)] for px, py in (e.get('点') or [])]
        neg = [[float(px), float(py)] for px, py in (e.get('排除') or [])]
        for px, py in pos: anchors_pos.append([int(k), [px - x0, py - y0]])
        for px, py in neg: anchors_neg.append([int(k), [px - x0, py - y0]])
        has_strokes = bool(e.get('笔画') or e.get('底'))
        if has_strokes:
            m = base_mask(e['底'], h['裁切'], P.path) if e.get('底') else np.zeros((h['裁切'][3], h['裁切'][2]), np.uint8)
            m = draw(m, e.get('笔画') or [], h['裁切'])
            if neg:
                # 若用户在笔刷旁点了排除点，自动把排除点周围笔刷不小心涂到的背景擦干净
                m = draw(m, [{'粗': 20.0, '擦': True, '点': [pt]} for pt in neg], h['裁切'])
            if not m.any() and not pos:
                raise ProjectError(f'第 {k} 帧画的形状是空的（擦光了）：先在这一帧画上或点个跟踪点，或清掉这一帧')
            if m.any():
                # 自动在实心遮罩内部提取中心特征锚点（即便用户没手点跟踪点，也有光流栓绳防遮罩跑飞）
                if not pos:
                    ys, xs = np.nonzero(cv2.erode(m, np.ones((5, 5), np.uint8)) if (m > 0).sum() > 80 else m)
                    if len(ys):
                        anchors_pos.append([int(k), [float(np.median(xs)), float(np.median(ys))]])
                f = os.path.join(out, f'f{k:05d}.png'); plat.imwrite(f, m)
                prompts.append({'对象': 0, '帧': k, '遮罩文件': f})
                continue
        if not pos:
            if neg: continue                 # 这一帧只点了排除点：不单独当提示帧，只用来擦掉漫到背景上的部分
            raise ProjectError(f'第 {k} 帧既没有有效笔画也没有正跟踪点：请先点一个跟踪点或画一笔')
        prompts.append({'对象': 0, '帧': k, '点': pos, '排除': neg})
        use_two_pass = True
    if not prompts:
        raise ProjectError('只有红色排除点：还要在目标上点至少一个绿色跟踪点（或画一笔），才能开始跟踪')

    a = sam.job_args(P, name, {'画面': '原片', '裁切': h['裁切'], '对象': ['遮罩'], '提示': prompts,
                               '第二遍': '自动' if use_two_pass else None, '双向': True,
                               '模型': h.get('模型') or '大'}, jid)
    a.update({'手画': True, '颜色块': block, '指纹': fingerprint(h), '提示目录': out,
              '正锚点': anchors_pos, '负锚点': anchors_neg})
    return a


def _apply_anchor_tether(M, fdir, anchors_pos, anchors_neg, prompt_frames, say=print):
    """光流锚点栓绳（Anchor Tether）：
    用多帧双向自适应光流紧跟目标上的跟踪点，逐帧：
    1. 剔除跳到旁人或背景上、与跟踪锚点不相连的飞散连通域；
    2. 抑制遮罩往背景墙面「漏油」暴涨（面积突增 >2.5 倍时自动按锚点包络收束）；
    3. 擦除漫到负排除点轨迹上的背景渗漏。"""
    import os
    from . import track
    N, _, H, W = M.shape
    if not anchors_pos or not os.path.isdir(fdir):
        return 0
    jpgs = [os.path.join(fdir, f'{i:05d}.jpg') for i in range(N)]
    if not all(os.path.exists(p) for p in jpgs):
        return 0
    # 降采样到 ≤640 长边跑高速金字塔光流锚点轨迹
    s = min(1.0, 640.0 / max(W, H))
    gw, gh = max(16, int(round(W * s))), max(16, int(round(H * s)))
    grays = []
    for p in jpgs:
        im = plat.imread(p, cv2.IMREAD_GRAYSCALE)
        if im is None: return 0
        grays.append(cv2.resize(im, (gw, gh), interpolation=cv2.INTER_AREA) if s < 1.0 else im)

    # 按不同起始提示点分组或合并成主锚点轨迹（支持同一帧点多个部位，如头+发髻）
    by_frame = {}
    for fi, pt in anchors_pos:
        if 0 <= fi < N:
            by_frame.setdefault(int(fi), []).append([pt[0] * s, pt[1] * s])
    if not by_frame:
        return 0
    max_pts = max(len(v) for v in by_frame.values())
    pos_trajs = []
    for idx in range(max_pts):
        chain = [(fi, pts[min(idx, len(pts) - 1)]) for fi, pts in sorted(by_frame.items())]
        tr = track.track_multi_anchors(grays, chain, R=max(18.0, 28.0 * s))
        if tr is not None:
            pos_trajs.append(tr / s)

    neg_trajs = []
    for fi, pt in (anchors_neg or []):
        if 0 <= fi < N:
            tr, bad = track.track_point(grays, int(fi), np.float32([pt[0] * s, pt[1] * s]), R=max(16.0, 22.0 * s))
            neg_trajs.append((tr / s, bad))

    # 参考提示帧（或传播首帧）的目标尺度与面积
    ref_areas = [float((M[fi, 0] > 127).sum()) for fi in by_frame if (M[fi, 0] > 127).sum() > 25]
    if not ref_areas:
        nz = [float((M[i, 0] > 127).sum()) for i in range(N) if (M[i, 0] > 127).sum() > 25]
        ref_areas = [float(np.median(nz))] if nz else [400.0]
    med_area = float(np.median(ref_areas))
    eq_r = max(24.0, float(np.sqrt(med_area / np.pi)))
    tether_tol = max(28.0, eq_r * 0.85)       # 锚点容许连通半径
    max_env_r = max(48.0, eq_r * 2.25)        # 防背景漏油最大包络半径

    fixed_frames = 0
    pset = set(prompt_frames)
    for n in range(N):
        if n in pset: continue
        cur = M[n, 0]
        bmask = (cur > 127).astype(np.uint8)
        if not bmask.any(): continue
        pts_n = [ (float(tr[n, 0]), float(tr[n, 1])) for tr in pos_trajs ]

        # 1) 负排除点擦除背景粘连
        for ntr, nbad in neg_trajs:
            if not nbad[n]:
                nx, ny = int(round(ntr[n, 0])), int(round(ntr[n, 1]))
                if 0 <= nx < W and 0 <= ny < H:
                    cv2.circle(bmask, (nx, ny), int(max(6, round(eq_r * 0.18))), 0, -1)

        # 2) 多连通域过滤：只保留与正跟踪点相连或紧邻的连通块（砍掉飞去别人身上的孤岛）
        num_c, labels, stats, _ = cv2.connectedComponentsWithStats(bmask)
        changed = False
        if num_c > 2:
            keep = np.zeros(num_c, bool)
            for px, py in pts_n:
                ix, iy = min(max(0, int(round(px))), W - 1), min(max(0, int(round(py))), H - 1)
                lb = int(labels[iy, ix])
                if lb > 0:
                    keep[lb] = True
                else:
                    # 锚点恰好落在边缘外一点点：在 tether_tol 邻域内找最近连通域
                    r_i = int(round(tether_tol))
                    sub = labels[max(0, iy - r_i):min(H, iy + r_i + 1), max(0, ix - r_i):min(W, ix + r_i + 1)]
                    u = np.unique(sub)
                    for ul in u:
                        if ul > 0: keep[int(ul)] = True
            if keep.any() and not keep[1:].all():
                bmask = keep[labels].astype(np.uint8)
                changed = True

        # 3) 背景漏油暴涨抑制：若面积突然暴涨超过参考面积 2.5 倍，用正锚点包络收束
        if float(bmask.sum()) > med_area * 2.5:
            env = np.zeros((H, W), np.uint8)
            for px, py in pts_n:
                cv2.circle(env, (int(round(px)), int(round(py))), int(round(max_env_r)), 1, -1)
            clamped = bmask & env
            if clamped.sum() >= med_area * 0.25:
                bmask = clamped
                changed = True

        if changed:
            M[n, 0] = np.where(bmask > 0, np.maximum(cur, 200), 0).astype(np.uint8)
            fixed_frames += 1

    if fixed_frames:
        say(f'锚点防跑飞约束：已修正 {fixed_frames} 帧漂移/背景粘连连通域')
    return fixed_frames


def run(a, progress=None, say=print):
    """SAM 2 跟完，手画提示帧换成画的精确边，并执行光流锚点防跑飞约束，存成新文件。"""
    import os, time
    from . import sam
    t0 = time.time()
    r = sam.run(a, progress, say)
    M = np.array(np.load(r['文件']))
    mask_prompt_frames = []
    for p in a['提示']:
        if p.get('mask'):
            m = plat.imread(p['mask'], cv2.IMREAD_GRAYSCALE)
            if m is not None:
                M[p['frame'], p['obj']] = np.where(m > 0, 255, 0)
                mask_prompt_frames.append(int(p['frame']))
    if a.get('正锚点'):
        _apply_anchor_tether(M, os.path.join(a['out'], '帧'), a['正锚点'], a.get('负锚点'), mask_prompt_frames, say=say)
    f = os.path.join(a['out'], f'手画_{a["job"]}.npy'); np.save(f, M)
    r['范围框'] = track_box(M, a['裁切'])
    r['报告'] = sam._report(M, a['对象'])
    rep = r['报告']['遮罩']
    r['文件'] = f
    sus, s = [], None                           # 可疑帧连成段（时间轴标红）
    bad = sorted(set(rep['可疑帧']))
    for i in bad:
        if s is not None and i == s[1] + 1: s[1] = i
        else:
            if s: sus.append(s)
            s = [i, i]
    if s: sus.append(s)
    r['可疑'] = sus
    r['用时'] = round(time.time() - t0, 1)
    say(f'手画遮罩跟完（{a.get("模型名", "大")}模型，{r["用时"]} 秒）：面积中位 {rep["面积中位"]}，可疑 {rep["可疑帧数"]} 帧')
    return r
