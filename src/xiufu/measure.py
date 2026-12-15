"""测量：时间起点、空间映射、"只改了黑块"前提、曝光、覆盖、清晰度、难帧。只测量、给证据和可信度，不替人决定。

由 01-项目/打补丁/_tools/patchkit/patchkit.py（2026-10-04 验证过）原样搬来；入口改成 measure_run()，
报告和证据图写进 out 目录。下一步（M2）加「已知几何」：用导出档案的裁切参数做初值、屏蔽颜色块再细调。
"""
import json, os, subprocess, sys
import numpy as np, cv2
from scipy.signal import correlate
from . import plat


# ---------- 读素材 ----------
def probe(p):
    out = subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-show_entries',
                          'stream=codec_type,width,height,r_frame_rate,nb_read_packets', '-of', 'json', p],
                         capture_output=True, text=True).stdout
    s = json.loads(out)['streams']
    v = [x for x in s if x['codec_type'] == 'video'][0]
    a, b = map(int, v['r_frame_rate'].split('/'))
    return dict(w=v['width'], h=v['height'], fps=a / b, n=int(v['nb_read_packets']),
                audio=any(x['codec_type'] == 'audio' for x in s))


def read_gray(p, ow, oh, vf=None, select=None):
    f = []
    if select is not None:
        f.append("select='" + '+'.join(f'eq(n,{i})' for i in select) + "'")
    if vf:
        f.append(vf)
    cmd = ['ffmpeg', '-v', 'error', '-i', p] + (['-vf', ','.join(f)] if f else []) + \
          (['-fps_mode', 'passthrough'] if select is not None else []) + ['-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    b = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(b, np.uint8).reshape(-1, oh, ow)


def read_audio(p, sr):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', p, '-vn', '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'],
                       capture_output=True)
    return np.frombuffer(r.stdout, np.float32)


# ---------- 时间：音频互相关，再用画面复核 ----------
def audio_offset(a_o, a_p, sr, fps):
    c = correlate(a_o, a_p, mode='full', method='fft')
    lags = np.arange(-len(a_p) + 1, len(a_o))
    i = int(np.argmax(c))
    guard = int(2 * sr / fps)
    c2 = c.copy(); c2[max(0, i - guard):i + guard] = -np.inf
    conf = float(c[i] / max(np.max(c2), 1e-9))     # 主峰/次峰，越大越可信
    return lags[i] / sr * fps, conf


# ---------- 空间：特征匹配求相似变换 ----------
_sift = cv2.SIFT_create(nfeatures=8000)


def similarity(pf, of):
    """返回 patch→orig 的 2x3 矩阵、内点数、内点中位重投影误差(orig px)。"""
    k = min(1.0, 1920 / max(of.shape))              # 大图先缩小找特征，再换算回去
    ofs = cv2.resize(of, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else of
    kp1, d1 = _sift.detectAndCompute(pf, None)
    kp2, d2 = _sift.detectAndCompute(ofs, None)
    if d1 is None or d2 is None:
        return None
    good = [m[0] for m in cv2.BFMatcher().knnMatch(d1, d2, k=2) if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
    if len(good) < 8:
        return None
    src = np.float32([kp1[g.queryIdx].pt for g in good])
    dst = np.float32([kp2[g.trainIdx].pt for g in good]) / k
    M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0 / k,
                                         maxIters=10000, confidence=0.999)
    if M is None:
        return None
    inl = inl.ravel().astype(bool)
    err = np.linalg.norm(src[inl] @ M[:, :2].T + M[:, 2] - dst[inl], axis=1)
    return M, int(inl.sum()), float(np.median(err))


def m_params(M):
    s = float(np.hypot(M[0, 0], M[1, 0]))
    return dict(scale=s, rot_deg=float(np.degrees(np.arctan2(M[1, 0], M[0, 0]))), tx=float(M[0, 2]), ty=float(M[1, 2]))


def corners(M, w, h):
    c = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    return c @ M[:, :2].T + M[:, 2]


# ---------- 逐帧比较 ----------
def robust_fit(p, o):
    """p ≈ g*o + b，迭代剔除不一致像素。返回 g, b, 噪声σ。"""
    x, y = o.ravel()[::7], p.ravel()[::7]
    sel = np.ones_like(x, bool)
    for _ in range(4):
        A = np.vstack([x[sel], np.ones(sel.sum())]).T
        g, b = np.linalg.lstsq(A, y[sel], rcond=None)[0]
        r = np.abs(y - (g * x + b))
        s = 1.4826 * np.median(r[sel]) + 1e-3
        sel = r < 3 * s
    return float(g), float(b), float(s)


def to3(M):
    return np.vstack([M, [0, 0, 1]])


def measure(a):
    os.makedirs(a.out, exist_ok=True)
    rep = dict(inputs=dict(orig=a.orig, patches=a.patch, audio=a.audio), warnings=[])
    W = lambda s: (rep['warnings'].append(s), print('⚠', s))
    O = probe(a.orig); rep['orig'] = O
    print(f"原片 {O['w']}x{O['h']} {O['fps']:.3f}fps {O['n']}帧")
    sr = 16000
    a_o = read_audio(a.audio or a.orig, sr)
    if len(a_o) == 0:
        raise RuntimeError('原片没有音轨，请给主音频（audio 参数）')

    segs = []
    for p in a.patch:
        P = probe(p)
        if abs(P['fps'] - O['fps']) > 0.01:
            W(f"{os.path.basename(p)} 帧率 {P['fps']} 与原片 {O['fps']} 不同，时间映射不是逐帧对应")
        off, conf = audio_offset(a_o, read_audio(p, sr), sr, O['fps']) if P['audio'] else (None, 0)
        if off is None:
            W(f"{os.path.basename(p)} 没有音轨，无法用音频定起点")
            continue
        segs.append(dict(path=p, name=os.path.basename(p), probe=P, audio_offset=off, audio_conf=conf))
        print(f"[{segs[-1]['name']}] {P['w']}x{P['h']} {P['n']}帧  音频起点 {off:.2f} 帧（主峰/次峰 {conf:.2f}）")
        if conf < 1.5:
            W(f"{segs[-1]['name']} 音频互相关峰不突出（{conf:.2f}），起点靠画面复核为准")

    # 空间：每段在时间上均匀取样，看映射是否稳定
    need = {}
    for s in segs:
        k0 = int(round(s['audio_offset'])); n = s['probe']['n']
        idx = [int(i) for i in np.linspace(0, n - 1, 6)]
        idx = [i for i in idx if 0 <= k0 + i < O['n']]
        s['geo_idx'] = idx
        for i in idx:
            need[k0 + i] = None
    oi = sorted(need)
    full = read_gray(a.orig, O['w'], O['h'], select=oi)
    for j, i in enumerate(oi):
        need[i] = full[j]
    for s in segs:
        P = s['probe']; k0 = int(round(s['audio_offset']))
        pf = read_gray(s['path'], P['w'], P['h'], select=s['geo_idx'])
        res = []
        for j, i in enumerate(s['geo_idx']):
            r = similarity(pf[j], need[k0 + i])
            if r:
                res.append(dict(patch_frame=i, M=r[0], inliers=r[1], err=r[2]))
        if not res:
            W(f"{s['name']} 特征匹配失败，无法确定空间映射"); s['M'] = None; continue
        Ms = np.array([r['M'] for r in res])
        M = np.median(Ms, axis=0)
        cs = np.array([corners(m, P['w'], P['h']) for m in Ms])
        drift = float(np.max(np.linalg.norm(cs - corners(M, P['w'], P['h']), axis=2)))
        s['M'] = M; s['geo'] = dict(m_params(M), corner_drift_px=drift,
                                    samples=[dict(patch_frame=r['patch_frame'], inliers=r['inliers'],
                                                  reproj_err_px=round(r['err'], 2), **{k: round(v, 4) for k, v in m_params(r['M']).items()})
                                             for r in res])
        g = s['geo']
        print(f"  空间：补丁1px = 原片 {g['scale']:.4f}px（原片1px = 补丁 {1/g['scale']:.3f}px），旋转 {g['rot_deg']:.3f}°，"
              f"平移 ({g['tx']:.1f},{g['ty']:.1f})；取样间角点漂移 {drift:.1f}px；重投影误差中位 "
              f"{np.median([r['err'] for r in res]):.2f}px")
        if drift > max(2.0, 3 * np.median([r['err'] for r in res])):
            W(f"{s['name']} 空间映射随时间变化（角点漂移 {drift:.1f}px），不能用一个固定变换")
    segs = [s for s in segs if s.get('M') is not None]
    if not segs:
        json.dump(rep, open(f'{a.out}/report.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1, default=str); raise RuntimeError('所有补丁段都没测出空间映射，见 report.json 的 warnings')

    # 分析空间：补丁坐标（缩到长边≤640），原片裁到补丁覆盖范围并缩到约1.5倍分析密度
    bb = np.vstack([corners(s['M'], s['probe']['w'], s['probe']['h']) for s in segs])
    x0, y0 = np.floor(np.maximum(bb.min(0) - 16, 0)).astype(int)
    x1, y1 = np.ceil(np.minimum(bb.max(0) + 16, [O['w'], O['h']])).astype(int)
    x0, y0 = x0 // 2 * 2, y0 // 2 * 2
    cw, ch = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
    fs = [min(1.0, 640 / max(s['probe']['w'], s['probe']['h'])) for s in segs]
    g = min(1.0, max(1.5 * f / m_params(s['M'])['scale'] for f, s in zip(fs, segs)))
    gw, gh = int(round(cw * g / 2) * 2), int(round(ch * g / 2) * 2)
    print(f"解码原片：裁 {cw}x{ch}+{x0}+{y0} → {gw}x{gh}")
    OC = read_gray(a.orig, gw, gh, vf=f'crop={cw}:{ch}:{x0}:{y0},scale={gw}:{gh}:flags=area').astype(np.float32)
    OC = np.stack([cv2.GaussianBlur(f, (0, 0), 0.7) for f in OC])
    rep['analysis'] = dict(orig_crop=[int(x0), int(y0), int(cw), int(ch)], orig_crop_scale=g)

    for s, f in zip(segs, fs):
        P = s['probe']; aw, ah = int(round(P['w'] * f / 2) * 2), int(round(P['h'] * f / 2) * 2)
        PA = read_gray(s['path'], aw, ah, vf=f'scale={aw}:{ah}:flags=area').astype(np.float32)
        PA = np.stack([cv2.GaussianBlur(x, (0, 0), 0.7) for x in PA])
        T = (np.array([[g, 0, -g * x0], [0, g, -g * y0], [0, 0, 1]]) @ to3(s['M']) @ np.diag([P['w'] / aw, P['h'] / ah, 1]))[:2]
        warp = lambda fr: cv2.warpAffine(fr, T, (aw, ah), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        valid = cv2.warpAffine(np.ones((gh, gw), np.float32), T, (aw, ah), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP,
                               borderValue=0) > 0.5
        valid = cv2.erode(valid.astype(np.uint8), np.ones((5, 5))) > 0
        if valid.mean() < 0.999:
            W(f"{s['name']} 有 {100*(1-valid.mean()):.1f}% 的面积落在原片画面之外")
        n = len(PA)

        # 时间对齐看“帧间变化”的相关：噪声两边不相关，运动两边相关；亮度差不影响
        WO = np.stack([warp(fr) for fr in OC])
        dP = [None] + [(PA[i] - PA[i - 1])[valid] for i in range(1, n)]
        dP = [None] + [x - x.mean() for x in dP[1:]]

        def ncc(i, k):
            j = k + i
            if i < 1 or not (1 <= j < len(WO)):
                return np.nan
            do = (WO[j] - WO[j - 1])[valid]; do = do - do.mean(); dp = dP[i]
            return float((dp * do).sum() / np.sqrt((dp * dp).sum() * (do * do).sum() + 1e-6))
        # 起点：音频给初值，画面在附近复核
        ka = int(round(s['audio_offset']))
        cand = range(ka - 3, ka + 4)
        per = {k: np.array([ncc(i, k) for i in range(1, n)]) for k in cand}
        tab = {k: float(np.nanmean(v)) for k, v in per.items()}
        k0 = max(tab, key=tab.get)
        s['start'] = k0; s['start_table'] = tab
        print(f"  画面复核起点：{k0}（音频 {s['audio_offset']:.2f}）  帧间变化相关 " +
              ' '.join(f'{k}:{v:.3f}' for k, v in tab.items()))
        if k0 != ka:
            W(f"{s['name']} 画面最佳起点 {k0} 与音频取整 {ka} 不一致，以画面为准（核对相关表）")
        # 分块检查时间是否一直对得上（抽帧/重复帧/变速）：某块的最佳偏移显著（>3倍标准误）不是0才报
        lag_chk = []
        blk = max(8, n // 15)
        for b0 in range(1, n, blk):
            idx = slice(b0 - 1, min(n - 1, b0 - 1 + blk))
            sc = {d: per[k0 + d][idx] if (k0 + d) in per else np.array([ncc(i, k0 + d) for i in range(b0, min(n, b0 + blk))])
                  for d in (-2, -1, 0, 1, 2)}
            d = max(sc, key=lambda d: np.nanmean(sc[d]))
            diff = sc[d] - sc[0]; diff = diff[~np.isnan(diff)]
            sig = d != 0 and len(diff) > 2 and diff.mean() > 3 * diff.std(ddof=1) / np.sqrt(len(diff)) + 1e-9
            lag_chk.append((int(k0 + b0), int(d) if sig else 0))
        bad = [(j, d) for j, d in lag_chk if d != 0]
        s['time_check'] = lag_chk
        if bad:
            W(f"{s['name']} 这些位置（原片帧,偏移）对应关系显著偏离起点：{bad}，可能有抽帧/重复帧/变速")

        # 全段逐帧：曝光、噪声、差异
        gains, offs, sigs = [], [], []
        exceed = np.zeros((ah, aw), np.float32); dmax = np.zeros((ah, aw), np.float32); cnt = 0
        motion = []
        for i in range(n):
            j = k0 + i
            if not (0 <= j < len(OC)):
                gains.append(np.nan); offs.append(np.nan); sigs.append(np.nan); continue
            o = WO[j]; p = PA[i]
            gg, b_, sig = robust_fit(p[valid], o[valid])
            gains.append(gg); offs.append(b_); sigs.append(sig)
            r = np.abs(p - (gg * o + b_)) / sig * valid
            exceed += r > 4; dmax = np.maximum(dmax, cv2.medianBlur(r.astype(np.float32), 5)); cnt += 1
            motion.append(float(np.mean(np.abs(PA[i] - PA[i - 1]))) if i else 0.0)
        frac = exceed / max(cnt, 1)
        s.update(gain=gains, offset=offs, sigma=sigs, motion=motion)
        changed = cv2.morphologyEx((frac > 0.1).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5)))
        cons = float(((frac < 0.1) & valid).sum() / valid.sum())
        s['consistent_frac'] = cons
        # 被改区域：连通块，换回原片坐标
        nl, lab, st, _ = cv2.connectedComponentsWithStats(changed)
        A2O = to3(s['M']) @ np.diag([P['w'] / aw, P['h'] / ah, 1])
        comps = []
        for c in range(1, nl):
            x, y, w_, h_, ar = st[c]
            if ar < 0.001 * aw * ah:
                continue
            q = np.float32([[x, y], [x + w_, y + h_]]) @ A2O[:2, :2].T + A2O[:2, 2]
            comps.append(dict(orig_box=[int(q[:, 0].min()), int(q[:, 1].min()), int(q[:, 0].max()), int(q[:, 1].max())],
                              area_frac=round(ar / (aw * ah), 4)))
        comps.sort(key=lambda c: -c['area_frac'])
        s['changed'] = comps
        print(f"  前提检查：{cons*100:.1f}% 的面积在全段≥90%帧里和原片一致；被改区域 {len(comps)} 块：" +
              '; '.join(f"{c['orig_box']}({c['area_frac']*100:.1f}%)" for c in comps[:5]))
        if cons < 0.5:
            W(f"{s['name']} 只有 {cons*100:.0f}% 的面积和原片一致，“补丁只改了黑块”这个前提可能不成立，先人工确认")
        # 曝光突变：以本段自身帧间变化的统计为尺度
        lv = np.array(gains) * 128 + np.array(offs)
        d = np.abs(np.diff(lv))
        mad = 1.4826 * np.nanmedian(np.abs(d - np.nanmedian(d))) + 1e-3
        jumps = [dict(patch_frame=int(i + 1), orig_frame=int(k0 + i + 1), delta=round(float(np.diff(lv)[i]), 2))
                 for i in np.where((d > np.nanmedian(d) + 6 * mad) & (d > 1.0))[0]]
        s['exposure_jumps'] = jumps
        print(f"  曝光：增益 {np.nanmin(gains):.3f}–{np.nanmax(gains):.3f}，偏移 {np.nanmin(offs):.1f}–{np.nanmax(offs):.1f}；"
              f"突变 {[(j['orig_frame'], j['delta']) for j in jumps]}")
        if jumps:
            W(f"{s['name']} 曝光在原片帧 {[j['orig_frame'] for j in jumps]} 突变，调色要逐帧，不能一组参数")
        # 证据图
        bg = cv2.cvtColor(np.clip(WO[min(max(k0 + n // 2, 0), len(OC) - 1)], 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
        heat = cv2.applyColorMap(np.clip(frac * 255 / max(frac.max(), 1e-3), 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        ev = cv2.addWeighted(bg, 0.45, heat, 0.55, 0)
        ev[~valid] //= 3
        plat.imwrite(f"{a.out}/{os.path.splitext(s['name'])[0]}_改动频率.png", ev)
        s['analysis_size'] = [aw, ah]; s['f'] = f
        s['_PA'] = PA; s['_warp'] = warp; s['_valid'] = valid; s['_changed'] = changed

    # 覆盖：原片每一帧有没有补丁，段与段重叠多少
    cov = np.zeros(O['n'], int)
    for s in segs:
        cov[max(0, s['start']):min(O['n'], s['start'] + s['probe']['n'])] += 1
    unc = np.where(cov == 0)[0]
    rng = lambda a_: [[int(r[0]), int(r[-1])] for r in np.split(a_, np.where(np.diff(a_) != 1)[0] + 1)] if len(a_) else []
    rep['coverage'] = dict(uncovered=rng(unc), overlap=rng(np.where(cov > 1)[0]))
    print(f"覆盖：没有补丁的原片帧 {rep['coverage']['uncovered']}；多段重叠 {rep['coverage']['overlap']}")
    if len(unc):
        W(f"原片帧 {rep['coverage']['uncovered']} 没有补丁覆盖")
    for s in segs:
        e = s['start'] + s['probe']['n'] - 1
        if s['start'] < 0 or e >= O['n']:
            W(f"{s['name']} 有补丁帧落在原片范围外（起 {s['start']}，止 {e}，原片 0–{O['n']-1}）")

    # 重叠区：两段在同一原片帧上的曝光差
    for s1 in segs:
        for s2 in segs:
            if s1 is s2 or s1['start'] >= s2['start']:
                continue
            a_, b_ = s2['start'], min(s1['start'] + s1['probe']['n'], s2['start'] + s2['probe']['n'])
            if b_ <= a_:
                continue
            l1 = [s1['gain'][j - s1['start']] * 128 + s1['offset'][j - s1['start']] for j in range(a_, b_)]
            l2 = [s2['gain'][j - s2['start']] * 128 + s2['offset'][j - s2['start']] for j in range(a_, b_)]
            dl = np.array(l2) - np.array(l1)
            print(f"重叠 {a_}–{b_-1}：{s2['name']} 比 {s1['name']} 中灰亮 {np.nanmedian(dl):+.2f}（范围 {np.nanmin(dl):+.2f}…{np.nanmax(dl):+.2f}）")

    # 清晰度：在原片像素网格上比高频能量（一致区）
    for s in segs:
        P = s['probe']; M = s['M']; sc = m_params(M)['scale']
        i = s['geo_idx'][len(s['geo_idx']) // 2]; j = s['start'] + i
        if not (0 <= j < O['n']):
            continue
        of = need.get(j)
        if of is None:
            of = read_gray(a.orig, O['w'], O['h'], select=[j])[0]
        pf = read_gray(s['path'], P['w'], P['h'], select=[i])[0]
        pr = cv2.resize(pf, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LANCZOS4)
        M2 = (to3(M) @ np.diag([1 / sc, 1 / sc, 1]))[:2]
        cx0, cy0 = map(int, corners(M, P['w'], P['h']).min(0).clip(0))
        cx1, cy1 = map(int, np.minimum(corners(M, P['w'], P['h']).max(0), [O['w'], O['h']]))
        sh = (np.array([[1, 0, -cx0], [0, 1, -cy0], [0, 0, 1]]) @ to3(M2))[:2]
        pw = cv2.warpAffine(pr, sh, (cx1 - cx0, cy1 - cy0), flags=cv2.INTER_LINEAR).astype(np.float32)
        ch_ = cv2.warpAffine(s['_changed'].astype(np.uint8),
                             (np.array([[1, 0, -cx0], [0, 1, -cy0], [0, 0, 1]]) @ to3(M) @ np.diag([P['w'] / s['analysis_size'][0], P['h'] / s['analysis_size'][1], 1]))[:2],
                             (cx1 - cx0, cy1 - cy0), flags=cv2.INTER_NEAREST)
        vm = cv2.warpAffine(np.ones_like(pr), sh, (cx1 - cx0, cy1 - cy0), flags=cv2.INTER_NEAREST) > 0
        vm = cv2.erode(vm.astype(np.uint8), np.ones((9, 9))).astype(bool) & (cv2.dilate(ch_, np.ones((15, 15))) == 0)
        oc = of[cy0:cy1, cx0:cx1].astype(np.float32)
        hf = lambda x: float(np.mean(np.abs(cv2.Laplacian(x, cv2.CV_32F))[vm]))
        ratio = hf(pw) / max(hf(oc), 1e-6)
        s['sharpness_ratio'] = ratio
        print(f"[{s['name']}] 清晰度：在原片网格上，补丁高频能量 = 原片的 {ratio:.2f} 倍"
              f"（{'补丁偏软，需要补锐/颗粒' if ratio < 0.9 else '补丁不比原片软' if ratio < 1.15 else '补丁比原片锐，缩放后可能要柔化'}）")

    # 难帧：补丁被改区域内运动最大、曝光突变、段的首尾
    for s in segs:
        ch = s['_changed'].astype(bool)
        mot = []
        for i in range(1, len(s['_PA'])):
            mot.append((float(np.mean(np.abs(s['_PA'][i] - s['_PA'][i - 1])[ch])) if ch.any() else 0.0, i))
        top = sorted(mot, reverse=True)[:5]
        s['hard_frames'] = sorted(set([s['start'] + i for _, i in top] + [j['orig_frame'] for j in s['exposure_jumps']] +
                                      [s['start'], s['start'] + s['probe']['n'] - 1]))
        print(f"[{s['name']}] 先看这些原片帧：{s['hard_frames']}")

    # 曝光曲线图
    try:
        import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(10, 3))
        for s in segs:
            x = np.arange(len(s['gain'])) + s['start']
            ax.plot(x, np.array(s['gain']) * 128 + np.array(s['offset']) - 128, label=s['name'])
        ax.set_xlabel('orig frame'); ax.set_ylabel('patch midgray - orig'); ax.legend(); ax.grid(alpha=.3)
        fig.tight_layout(); fig.savefig(f'{a.out}/曝光曲线.png', dpi=110)
    except ImportError:
        pass

    rep['segments'] = [{k: v for k, v in s.items() if not k.startswith('_') and k != 'M'} | dict(M=s['M'].tolist()) for s in segs]
    json.dump(rep, open(f'{a.out}/report.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1, default=float)
    print(f"\n报告：{a.out}/report.json；证据图在同目录。警告 {len(rep['warnings'])} 条。")


def measure_run(orig, patches, out, audio=None):
    """测一次，返回 report.json 的内容（同时写在 out/report.json）。"""
    import types
    measure(types.SimpleNamespace(orig=orig, patch=list(patches), audio=audio, out=out))
    with open(os.path.join(out, 'report.json'), encoding='utf-8') as f:
        return json.load(f)
