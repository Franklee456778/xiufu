"""颜色块跟踪：在某一帧上给颜色块设一个跟踪点（人的脸、衣服上有纹理的地方），引擎从这一帧往后、往前逐帧跟这个点，
颜色块保持和跟踪点的相对位置平移过去。

做法（OpenCV，Apache-2.0，可商用，不用模型）：
- 只解码导出框外扩一圈的区域（灰度，长边超过 1280 才缩小），整段读进内存
- 每一步：跟踪点附近找角点 → 金字塔光流（Lucas-Kanade）到下一帧 → 再倒着跟回来，前后对不上（> 0.5 像素）的点扔掉 → 剩下的取中位位移
- 再拿起始帧那块图样在新位置附近做模板匹配：分数够高就以它为准（防止一帧帧累计漂移）
- 角点留下太少、模板分数也低的帧记成「可疑」，界面在时间轴上标红，跟偏了在那一帧拖一下颜色块就能改
- 轨迹按 1.5 像素误差简化成关键帧（原片坐标）：颜色块的关键帧、导出都不用改
"""
import math, time

import numpy as np, cv2

from . import boxes
from .compose import probe

TOL = 1.5          # 简化成关键帧时允许的误差（原片像素）
MAX_SIDE = 1280    # 解码区长边超过这个才缩小


def _frames_gray(path, W, H, crop, size, a, b):
    """原片第 a..b-1 帧的解码区，灰度 uint8 列表。"""
    import subprocess
    x, y, w, h = crop; ow, oh = size
    vf = f"select='between(n,{a},{b - 1})',crop={w}:{h}:{x}:{y}" + (f',scale={ow}:{oh}:flags=area' if (ow, oh) != (w, h) else '') + ',format=gray'
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-vf', vf, '-fps_mode', 'passthrough',
                          '-f', 'rawvideo', '-'], stdout=subprocess.PIPE, bufsize=10 ** 8)
    out, n = [], ow * oh
    try:
        while len(out) < b - a:
            buf = p.stdout.read(n)
            if len(buf) < n: break
            out.append(np.frombuffer(buf, np.uint8).reshape(oh, ow))
    finally:
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()
    return out


def _subpix(res, x, y):
    """模板匹配峰值的亚像素位置（抛物线拟合）。"""
    h, w = res.shape
    dx = dy = 0.0
    if 0 < x < w - 1:
        l, c, r = res[y, x - 1], res[y, x], res[y, x + 1]; den = l - 2 * c + r
        if den < 0: dx = 0.5 * (l - r) / den
    if 0 < y < h - 1:
        u, c, d = res[y - 1, x], res[y, x], res[y + 1, x]; den = u - 2 * c + d
        if den < 0: dy = 0.5 * (u - d) / den
    return x + dx, y + dy


def _step(prev, cur, p, R, tmpl0, tmpl_cur=None):
    """从 prev 到 cur 跟一步（4 层大窗口金字塔光流 + 起始/近期双模板防漂移防转头跟丢）：返回 (新位置, 有效角点数, 匹配分数, 更新后的近期模板)。"""
    h, w = prev.shape
    ix0, iy0 = int(round(p[0])), int(round(p[1]))
    mask = np.zeros_like(prev)
    cv2.circle(mask, (min(max(0, ix0), w - 1), min(max(0, iy0), h - 1)), int(max(14, R)), 255, -1)
    pts = cv2.goodFeaturesToTrack(prev, maxCorners=100, qualityLevel=0.004, minDistance=3, mask=mask, blockSize=5)
    q, good = np.float32(p), 0
    if pts is not None and len(pts) >= 3:
        lk = dict(winSize=(31, 31), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
        nxt, st, _ = cv2.calcOpticalFlowPyrLK(prev, cur, pts, None, **lk)
        back, st2, _ = cv2.calcOpticalFlowPyrLK(cur, prev, nxt, None, **lk)
        fb = np.linalg.norm((back - pts).reshape(-1, 2), axis=1)
        ok = (st.ravel() == 1) & (st2.ravel() == 1) & (fb < 1.5)
        if ok.sum() < 3:
            ok = (st.ravel() == 1) & (st2.ravel() == 1) & (fb < 2.8)
        good = int(ok.sum())
        if good >= 3:
            q = np.float32(p) + np.median((nxt - pts).reshape(-1, 2)[ok], axis=0)

    # 先试起始帧模板（消除长程累积漂移），分数不够（如侧脸/转身形变）再试近期高置信模板
    th, tw = tmpl0.shape; S = 18
    score = -1.0
    for tmpl, thr in ((tmpl0, 0.78), (tmpl_cur, 0.72)):
        if tmpl is None or tmpl.shape != (th, tw): continue
        x0, y0 = int(round(q[0] - tw / 2 - S)), int(round(q[1] - th / 2 - S))
        if x0 >= 0 and y0 >= 0 and x0 + tw + 2 * S <= w and y0 + th + 2 * S <= h:
            res = cv2.matchTemplate(cur[y0:y0 + th + 2 * S, x0:x0 + tw + 2 * S], tmpl, cv2.TM_CCOEFF_NORMED)
            _, sc, _, (mx, my) = cv2.minMaxLoc(res)
            score = max(score, float(sc))
            if sc > thr:
                sx, sy = _subpix(res, mx, my)
                q = np.float32([x0 + sx + tw / 2, y0 + sy + th / 2])
                break

    q[0] = min(max(0.0, float(q[0])), float(w - 1))
    q[1] = min(max(0.0, float(q[1])), float(h - 1))
    # 当光流角点充足且位置平稳时，滚动刷新近期模板以适应人物缓慢转身
    if good >= 10 and score > 0.62:
        qx, qy = int(round(q[0])), int(round(q[1]))
        y1, x1 = qy - th // 2, qx - tw // 2
        if 0 <= x1 and 0 <= y1 and x1 + tw <= w and y1 + th <= h:
            tmpl_cur = cur[y1:y1 + th, x1:x1 + tw].copy()
    return q, good, float(score), tmpl_cur


def track_point(gray, i0, p0, R):
    """gray[i] 是第 i 帧（解码区坐标）。从 i0 的 p0 往两边跟，返回每帧位置 (n, 2) 和可疑标记。"""
    n = len(gray)
    h, w = gray[0].shape
    T = int(max(12, min(R, min(h, w) // 4)))
    x = min(max(T, int(round(p0[0]))), max(T, w - T))
    y = min(max(T, int(round(p0[1]))), max(T, h - T))
    tmpl0 = gray[i0][max(0, y - T):min(h, y + T), max(0, x - T):min(w, x + T)].copy()
    pos = np.zeros((n, 2), np.float32); pos[i0] = p0
    bad = np.zeros(n, bool)
    for rng in (range(i0 + 1, n), range(i0 - 1, -1, -1)):
        p = np.float32(p0)
        tcur = tmpl0
        for i in rng:
            j = i - 1 if rng.step == 1 else i + 1
            p, good, score, tcur = _step(gray[j], gray[i], p, R, tmpl0, tcur)
            pos[i] = p
            bad[i] = good < 3 and score < 0.55
    return pos, bad


def track_multi_anchors(gray, anchors, R=28.0):
    """多帧锚点双向光流融合：anchors = [(帧下标, [x, y]), ...]。
    两个锚点帧之间由前向轨迹与后向轨迹按距离余弦平滑插值夹击，彻底消除长镜头单向漂移。"""
    n = len(gray)
    if not anchors: return None
    anchors = sorted(anchors, key=lambda x: x[0])
    trajs = [(k, track_point(gray, k, np.float32(pt), R)[0]) for k, pt in anchors]
    if len(trajs) == 1:
        return trajs[0][1]
    out = np.zeros((n, 2), np.float32)
    k_first, tr_first = trajs[0]
    out[:k_first + 1] = tr_first[:k_first + 1]
    for (k0, tr0), (k1, tr1) in zip(trajs[:-1], trajs[1:]):
        if k1 <= k0: continue
        for i in range(k0, k1 + 1):
            t = (i - k0) / float(k1 - k0)
            w = 0.5 - 0.5 * math.cos(math.pi * t)
            out[i] = (1.0 - w) * tr0[i] + w * tr1[i]
    k_last, tr_last = trajs[-1]
    out[k_last:] = tr_last[k_last:]
    return out


def simplify(fr, xy, tol=TOL):
    """Douglas–Peucker：按「关键帧之间直线过渡」的误差 ≤ tol 留下最少的关键帧（帧号）。"""
    keep = {0, len(fr) - 1}
    stack = [(0, len(fr) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2: continue
        t = (fr[a + 1:b] - fr[a]) / (fr[b] - fr[a])
        lin = xy[a] + (xy[b] - xy[a]) * t[:, None]
        err = np.abs(xy[a + 1:b] - lin).max(axis=1)
        k = int(np.argmax(err))
        if err[k] > tol:
            m = a + 1 + k; keep.add(m); stack += [(a, m), (m, b)]
    return sorted(keep)


def job_args(P, block, frame, point):
    """检查参数、算好解码区和范围（worker 只靠这些跑）。"""
    d = P.data
    b, c = P._block(d, block)
    N = d['原片']['帧数']; W, H = d['原片']['宽'], d['原片']['高']
    if not 0 <= frame < N: raise ValueError(f'帧号 {frame} 不在 0–{N - 1} 里')
    px, py = float(point[0]), float(point[1])
    if not (0 <= px < W and 0 <= py < H): raise ValueError(f'跟踪点 {px:.0f},{py:.0f} 在画面外')
    a = b['入点'] if b['入点'] is not None else 0
    e = (b['出点'] if b['出点'] is not None else N - 1) + 1
    if not a <= frame < e: a, e = 0, N           # 跟踪点设在入出点外面：整条都跟
    bx, by, bw, bh = b['框']
    m = int(0.25 * max(bw, bh))
    x0, y0 = max(0, bx - m) // 2 * 2, max(0, by - m) // 2 * 2
    x1, y1 = min(W, bx + bw + m), min(H, by + bh + m)
    crop = [x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2]
    if not (crop[0] <= px < crop[0] + crop[2] and crop[1] <= py < crop[1] + crop[3]):
        raise ValueError('跟踪点要设在导出框附近（颜色块跟的是框里的人）')
    s = min(1.0, MAX_SIDE / max(crop[2], crop[3]))
    size = [max(16, int(crop[2] * s) // 2 * 2), max(16, int(crop[3] * s) // 2 * 2)]
    r = boxes.block_rect(c, frame)
    return {'原片': d['原片']['文件'], '宽': W, '高': H, '颜色块': block, '帧': frame, '点': [px, py],
            '块': [float(v) for v in r], '范围': [a, e], '解码区': crop, '尺寸': size}


def run(a, progress=None, say=print):
    t0 = time.time()
    crop, size = a['解码区'], a['尺寸']
    A, B = a['范围']; f0 = a['帧']
    sx, sy = size[0] / crop[2], size[1] / crop[3]
    say(f'跟踪：颜色块 {a["颜色块"]}，第 {f0} 帧的点 {a["点"]}，范围 {A}–{B - 1}，解码区 {crop} → {size}')
    gray = _frames_gray(a['原片'], a['宽'], a['高'], crop, size, A, B)
    if len(gray) != B - A: raise RuntimeError(f'只解出 {len(gray)} 帧，要 {B - A} 帧')
    if progress: progress(1, 2)
    p0 = np.float32([(a['点'][0] - crop[0]) * sx, (a['点'][1] - crop[1]) * sy])
    bw, bh = a['块'][2] * sx, a['块'][3] * sy
    R = max(16.0, min(60.0, 0.35 * min(bw, bh)))
    pos, bad = track_point(gray, f0 - A, p0, R)
    xy = np.stack([pos[:, 0] / sx + crop[0], pos[:, 1] / sy + crop[1]], axis=1).astype(np.float64)
    fr = np.arange(A, B, dtype=np.float64)
    ox, oy = a['块'][0] - a['点'][0], a['块'][1] - a['点'][1]      # 颜色块左上角相对跟踪点
    keep = sorted(set(simplify(fr, xy)) | {f0 - A})
    keys = [{'帧': int(fr[k]), '框': [round(xy[k, 0] + ox, 2), round(xy[k, 1] + oy, 2), round(a['块'][2], 2), round(a['块'][3], 2)]}
            for k in keep]
    sus, s = [], None                                                  # 可疑帧连成段
    for i, v in enumerate(bad):
        if v and s is None: s = i
        if (not v or i == len(bad) - 1) and s is not None:
            sus.append([A + s, A + (i if v else i - 1)]); s = None
    if progress: progress(2, 2)
    say(f'跟踪完：{B - A} 帧 → {len(keys)} 个关键帧，可疑 {int(bad.sum())} 帧，用时 {time.time() - t0:.1f} 秒')
    return {'关键帧': keys, '轨迹': [[round(float(x), 2), round(float(y), 2)] for x, y in xy],
            '跟踪': {'帧': f0, '点': [round(v, 2) for v in a['点']], '偏移': [round(-ox, 2), round(-oy, 2)],
                   '范围': [A, B - 1], '可疑': sus, '关键帧数': len(keys)}}
