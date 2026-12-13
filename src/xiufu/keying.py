"""抠像（0.5）：Fusion 的 Delta Keyer 抠绿幕，结果是「抠像」素材；出片方式「透明」= ProRes 4444 带透明通道（直通 alpha）。

路线按 01-项目/Claude-AI独唱/docs/绿幕抠像.md（2026-10-03 第 08 镜定下、10-04 全景 09 镜用过）：
- Fusion 用脚本驱动：Fusion /quiet 常驻（没开就替你以安静模式开），fuscript 连进去建 Loader → DeltaKeyer → Saver(EXR)，
  渲染用 IsRendering() 轮询等它结束（只写 Wait=true，长渲染会被打断）
- 幕色 = 绿幕处的中位数（「自动」：头几帧里 G 占绝对优势的像素）；LowThreshold 0.05；UseGPU
- 实心遮罩（可选）：人物核心——SAM 遮罩素材（>127 往里收 6 像素），接 Solid.Matte（MaskChannel 0），SolidReplaceMode = Source
  （默认 SoftColor 会把绿衣服去溢色洗成灰）
- 出片（「透明」）：EXR 是预乘的 → 除回直通颜色 → 透明度可选按 [低, 高] 重映射（全景 09 镜 0.40–0.80：4:2:0 的 AI 绿幕直接进 Delta Keyer，
  alpha 比真实边缘宽约 6 像素）→ 边缘仿色（α < 0.97 的半透明圈和透明处，颜色换成 α ≥ 0.97 的不透明像素往外推的颜色；
  不能用源片原色，会出 2–3 像素绿圈）→ ProRes 4444（苹果编码器 prores_videotoolbox，ayuv64le，setparams 标 BT.709）
- Delta Keyer 的硬伤：绿衣服贴着绿幕的边——这类人还是用 green_key（01-项目/Claude-AI独唱/tools/绿幕抠像工具），以后再搬
Fusion Studio 是用户买的正版（商用可以）。
"""
import glob, json, os, subprocess, time
import numpy as np, cv2

from .compose import TAGS, frames, timecode

FUSION_APPS = ['/Applications/Blackmagic Fusion 21/Fusion.app', '/Applications/Blackmagic Fusion 20/Fusion.app']


def fusion_paths():
    for app in FUSION_APPS:
        fs = os.path.join(app, 'Contents', 'Libraries', 'fuscript')
        if os.path.exists(fs): return app, fs
    return None, None


def status():
    app, fs = fusion_paths()
    return {'可用': bool(fs), 'Fusion': app, 'fuscript': fs, '问题': None if fs else '没装 Fusion Studio（要 /Applications/Blackmagic Fusion 21 或 20）'}


def _lua(fs, code, timeout=None):
    import tempfile
    with tempfile.NamedTemporaryFile('w', suffix='.lua', delete=False, encoding='utf-8') as fh: fh.write(code)
    try:
        r = subprocess.run([fs, '-l', 'lua', fh.name], capture_output=True, text=True, timeout=timeout)
        return (r.stdout + r.stderr).strip()
    finally: os.remove(fh.name)


def ensure_fusion(say=print):
    """连得上就直接用；连不上就以安静模式开 Fusion（不弹窗口），最多等 90 秒。"""
    app, fs = fusion_paths()
    if not fs: raise RuntimeError(status()['问题'])
    ping = 'local f = bmd.scriptapp("Fusion","localhost",5); if f then print("@已连上") else print("@没连上") end'
    if '@已连上' in _lua(fs, ping, 60): return fs
    say('Fusion 没开：以安静模式启动（/quiet）')
    subprocess.Popen([os.path.join(app, 'Contents', 'MacOS', 'Fusion'), '/quiet'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    t = time.time()
    while time.time() - t < 90:
        time.sleep(3)
        if '@已连上' in _lua(fs, ping, 60): return fs
    raise RuntimeError('Fusion 开了 90 秒还连不上（打开 Fusion 看看是不是要登录或升级）')


def _lua_str(s):
    return '"' + (str(s).replace('\\', '\\\\').replace('"', '\\"')
                  .replace('\n', '\\n').replace('\r', '\\r').replace('\0', '')) + '"'


# ---------- 抠像素材 ----------
def job_args(P, name, params, jid):
    from .project import ProjectError, safe_name
    safe_name(name, '素材名')
    st = status()
    if not st['可用']: raise ProjectError(st['问题'])
    d = P.data
    W, H, N = d['原片']['宽'], d['原片']['高'], d['原片']['帧数']
    bg = params.get('幕色', '自动')
    if bg != '自动':
        if not isinstance(bg, list) or len(bg) != 3:
            raise ProjectError('幕色 = "自动" 或 [R, G, B]（0–1）')
        bg = [float(v) for v in bg]
    solid = params.get('实心遮罩') or []
    recs = []
    for r in solid:
        nm, obj = r.rsplit('#', 1) if '#' in r else (r, None)
        a = next((x for x in d.get('素材') or [] if x['名字'] == nm), None)
        if a is None or a['种类'] != '遮罩': raise ProjectError(f'实心遮罩「{r}」要是遮罩素材')
        recs.append({'文件': P.path(a['文件']), '裁切': a['裁切'], '倍数': a.get('倍数', 1),
                     '对象': list(range(len(a['对象']))) if obj is None else [a['对象'].index(obj) if obj in a['对象'] else int(obj)]})
    high = float(params['高阈']) if params.get('高阈') is not None else None
    pre = float(params['预模糊']) if params.get('预模糊') is not None else None
    return {'种类': '抠像', '名字': name, '原片': d['原片']['文件'], '宽': W, '高': H, '帧数': N, '幕色': bg,
            '低阈': float(params.get('低阈', 0.05)), '高阈': high, '预模糊': pre,
            '实心遮罩': recs, '实心内缩': int(params.get('实心内缩', 6)), 'GPU': bool(params.get('GPU', True)),
            'out': os.path.join(P.dir, '缓存', '素材', name), 'job': jid}


def auto_screen(a, say=print):
    """幕色：头几帧里 G 占绝对优势（G − max(R,B) > 0.4）的像素的中位数（BT.709 解码，0–1）。"""
    px = []
    for n, f in enumerate(frames(a['原片'], a['宽'], a['高'], count=3)):
        f = f[::4, ::4].reshape(-1, 3)
        k = f[:, 1] - np.maximum(f[:, 0], f[:, 2])
        px.append(f[k > 0.4])
    px = np.concatenate(px)
    if len(px) < 1000: raise RuntimeError('找不到绿幕（头几帧里没有成片的纯绿）：请给「幕色」')
    m = np.median(px, 0)
    say(f'幕色（自动）：{np.round(m, 4).tolist()}，取样 {len(px)} 像素')
    return [float(v) for v in m]


def _solid_pngs(a, d, progress=None):
    """实心遮罩 PNG 序列（整幅，8 位；人物核心 = 遮罩 >127 往里收）。"""
    os.makedirs(d, exist_ok=True)
    for f in glob.glob(os.path.join(d, '*.png')): os.remove(f)
    W, H, N = a['宽'], a['高'], a['帧数']
    arrs = [(np.load(r['文件'], mmap_mode='r'), r) for r in a['实心遮罩']]
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * a['实心内缩'] + 1,) * 2)
    for n in range(N):
        full = np.zeros((H, W), np.uint8)
        for A, r in arrs:
            m = np.zeros(A.shape[2:], bool)
            for j in r['对象']: m |= np.asarray(A[min(n, len(A) - 1), j]) > 127
            m = m.astype(np.uint8) * 255
            x, y, w, h = r['裁切']
            if r['倍数'] != 1: m = cv2.resize(m, (w, h), interpolation=cv2.INTER_NEAREST)
            full[y:y + h, x:x + w] = np.maximum(full[y:y + h, x:x + w], m)
        cv2.imwrite(os.path.join(d, f'solid_{n:04d}.png'), cv2.erode(full, k))
        if progress and n % 24 == 0: progress(n, N * 3)


def run(a, progress=None, say=print):
    fs = ensure_fusion(say)
    out = a['out']; os.makedirs(out, exist_ok=True)
    bg = auto_screen(a, say) if a['幕色'] == '自动' else a['幕色']
    dk = os.path.join(out, f'dk_{a["job"]}')
    os.makedirs(dk, exist_ok=True)
    solid = None
    if a['实心遮罩']:
        solid = os.path.join(out, f'实心_{a["job"]}')
        say('实心遮罩 PNG 序列…'); _solid_pngs(a, solid, progress)
    q = _lua_str
    lua = ['local f = bmd.scriptapp("Fusion","localhost",20)', 'if not f then print("@错误 连不上 Fusion"); return end',
           'local c=f:NewComp(true,true); c:Lock()',
           f'local ld=c:AddTool("Loader",-32768,-32768); ld.Clip[1]={q(a["原片"])}',
           'local dk=c:AddTool("DeltaKeyer",-32768,-32768); dk.Input=ld.Output',
           f'dk.BackgroundRed={float(bg[0]):.6f}; dk.BackgroundGreen={float(bg[1]):.6f}; dk.BackgroundBlue={float(bg[2]):.6f}',
           f'dk.LowThreshold={float(a["低阈"])}', f'dk.UseGPU={1 if a["GPU"] else 0}']
    if a['高阈'] is not None: lua.append(f'dk.HighThreshold={float(a["高阈"])}')
    if a['预模糊'] is not None: lua.append(f'dk.PreBlur={float(a["预模糊"])}')
    if solid:
        lua += [f'local sm=c:AddTool("Loader",-32768,-32768); sm.Clip[1]={q(os.path.join(solid, "solid_0000.png"))}',
                'dk["Solid.Matte"]=sm.Output', 'dk["Solid.MaskChannel"]=0', 'dk.SolidReplaceMode="Source"']
    lua += [f'local sv=c:AddTool("Saver",-32768,-32768); sv.Clip[1]={q(os.path.join(dk, "dk_.exr"))}; sv.Input=dk.Output',
            f'local ok=c:Render({{Start=0,End={int(a["帧数"]) - 1}}})',
            'while c:IsRendering() do bmd.wait(1) end', 'print("@完成", ok)', 'c:Unlock(); c:Close()']
    lf = os.path.join(out, f'dk_{a["job"]}.lua')
    with open(lf, 'w', encoding='utf-8') as fh: fh.write('\n'.join(lua))
    say('Fusion Delta Keyer 渲染…')
    p = subprocess.Popen([fs, '-l', 'lua', lf], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    t0 = time.time()
    while p.poll() is None:
        time.sleep(2)
        if progress: progress(a['帧数'] + len(glob.glob(os.path.join(dk, '*.exr'))) * 2, a['帧数'] * 3)
    log = p.stdout.read()
    got = sorted(glob.glob(os.path.join(dk, 'dk_*.exr')))
    if '@完成' not in log or len(got) != a['帧数']:
        raise RuntimeError(f'Fusion 渲染没成：EXR {len(got)}/{a["帧数"]} 帧\n{log[-800:]}')
    say(f'Delta Keyer {len(got)} 帧，{time.time() - t0:.0f} 秒')
    ev, rep = _report(a, got, out)
    return {'文件': dk, '幕色': bg, '帧数': len(got), '证据图': ev, '报告': rep, '实心遮罩': solid}


def read_exr(path):
    """Fusion 的 EXR（预乘 RGBA float）→ (直通 RGB 0–1, alpha)。"""
    os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
    a = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if a is None: raise RuntimeError(f'读不了 EXR（OpenCV 要设 OPENCV_IO_ENABLE_OPENEXR=1）：{path}')
    rgb = a[..., 2::-1].astype(np.float32); al = np.clip(a[..., 3], 0, 1).astype(np.float32)
    return np.where(al[..., None] > 1e-4, rgb / np.maximum(al, 1e-4)[..., None], 0).astype(np.float32), al


def _report(a, files, out):
    """背景残留（自动判成绿幕的像素上 alpha 的 99.9% 分位）、人物核心（alpha>0.98 的比例）；几帧叠棋盘格的证据图。"""
    picks = sorted({0, len(files) // 2, len(files) - 1})
    tiles, rep = [], []
    for n in picks:
        rgb, al = read_exr(files[n])
        f = next(frames(a['原片'], a['宽'], a['高'], start=n, count=1), None)
        if f is not None:
            k = f[..., 1] - np.maximum(f[..., 0], f[..., 2])
            scr = cv2.erode((k > 0.4).astype(np.uint8), np.ones((17, 17), np.uint8)) > 0     # 离人 8 像素以外的纯绿幕（贴边的本来就半透明）
            rep.append({'帧': n, '绿幕处 alpha 99.9%': round(float(np.percentile(al[scr], 99.9)), 4) if scr.any() else None,
                        '不透明比例': round(float((al > 0.98).mean()), 4)})
        h, w = al.shape
        yy, xx = np.mgrid[:h, :w]
        chk = np.where(((yy // 32 + xx // 32) % 2)[..., None] == 0, 0.35, 0.55).astype(np.float32)
        comp = rgb * al[..., None] + chk * (1 - al[..., None])
        s = 640 / w
        tiles.append(cv2.resize(comp, None, fx=s, fy=s, interpolation=cv2.INTER_AREA))
    ev = os.path.join(out, f'证据_{os.path.basename(os.path.dirname(files[0]))}.jpg')
    cv2.imwrite(ev, (np.clip(np.concatenate(tiles, 1), 0, 1)[..., ::-1] * 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 88])
    return ev, rep


# ---------- 边缘仿色 ----------
def extend(img, valid):
    """把 valid 像素的颜色逐级向外推，填满整幅（green_key.py _extend 原样）。"""
    out = img.copy()
    todo = ~valid
    filled = valid.copy()
    H, W = valid.shape
    for sig in (1.5, 3, 6, 12, 24, 48, 96):
        if not todo.any():
            break
        m = filled.astype(np.float32)
        if sig <= 12:
            num = cv2.GaussianBlur(out * m[:, :, None], (0, 0), sig)
            den = cv2.GaussianBlur(m, (0, 0), sig)
        else:   # 只填远离人物的全透明区，颜色看不见，降到 1/4 分辨率算
            sw, sh = max(1, W // 4), max(1, H // 4)
            num = cv2.resize(cv2.GaussianBlur(cv2.resize(out * m[:, :, None], (sw, sh), interpolation=cv2.INTER_AREA),
                                              (0, 0), sig / 4), (W, H), interpolation=cv2.INTER_LINEAR)
            den = cv2.resize(cv2.GaussianBlur(cv2.resize(m, (sw, sh), interpolation=cv2.INTER_AREA),
                                              (0, 0), sig / 4), (W, H), interpolation=cv2.INTER_LINEAR)
        ok = todo & (den > 0.02)
        out[ok] = num[ok] / den[ok][:, None]
        filled |= ok
        todo &= ~ok
    return out


def finish_frame(rgb, al, cfg):
    """透明度重映射 → 边缘仿色。cfg = 出片设置（「透明度重映射」[低, 高] 或 None，「边缘仿色」不透明门槛，默认 0.97，None = 不做）。"""
    rm = cfg.get('透明度重映射')
    if rm: al = np.clip((al - rm[0]) / (rm[1] - rm[0]), 0, 1).astype(np.float32)
    th = cfg.get('边缘仿色', 0.97)
    if th is not None:
        solid = al >= th
        if solid.any():
            # 只在不透明区外 24 像素内算（更远是全透明，颜色看不见）
            band = cv2.dilate(solid.astype(np.uint8), np.ones((49, 49), np.uint8)) > 0
            ys, xs = np.nonzero(band)
            y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
            sub = rgb[y0:y1, x0:x1]
            E = extend(sub, solid[y0:y1, x0:x1])
            rgb = rgb.copy()
            rgb[y0:y1, x0:x1] = np.where(solid[y0:y1, x0:x1, None], sub, E)
    return np.clip(rgb, 0, 1), al


# ---------- 「透明」出片 ----------
def encoder_alpha(cfg, orig, size, out, tc, fps):
    W, H = size
    prof = cfg['出片'].get('ProRes', '4444')
    cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba64le', '-s', f'{W}x{H}', '-r', fps, '-i', '-',
           '-i', orig, '-map', '0:v', '-map', '1:a?', '-c:a', 'pcm_s16le',
           '-vf', 'scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=ayuv64le,'
                  'setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv',
           '-c:v', 'prores_videotoolbox', '-profile:v', prof, *TAGS, '-color_range', 'tv']
    if tc: cmd += ['-timecode', tc]
    return subprocess.Popen(cmd + [out], stdin=subprocess.PIPE)


def run_alpha(T, mode, want=None, out=None, progress=None):
    """出片方式「透明」：抠像素材的 EXR → 直通颜色 + 透明度 → 边缘仿色 → ProRes 4444 带透明通道（成片是 .mov）。"""
    c = T.cfg['出片']
    rec = next(x for x in T.cfg.get('素材') or [] if x['名字'] == c['抠像'])
    files = sorted(glob.glob(os.path.join(rec['文件'], 'dk_*.exr')))
    if len(files) < T.N: raise RuntimeError(f'抠像素材只有 {len(files)} 帧，原片 {T.N} 帧')
    W, H = T.full[:2]
    X0, Y0, w, h = T.ws
    want = set(range(T.N)) if mode == 'full' else set(want)
    enc = encoder_alpha(T.cfg, T.orig, (W, H), out, T.cfg['出片'].get('时间码') or timecode(T.orig), T.fps) if mode == 'full' else None
    if enc is None: os.makedirs(out, exist_ok=True)
    pngs = []
    last = min(T.N - 1, max(want))
    for n in range(T.N):
        if n > max(want): break
        if enc is None and n not in want: continue
        rgb, al = read_exr(files[n])
        rgb, al = finish_frame(rgb, al, c)
        if enc:
            rgba = np.concatenate([rgb, al[..., None]], -1)
            enc.stdin.write((rgba * 65535 + 0.5).astype('<u2').tobytes())
        else:       # 样张：叠在中灰上看（out），原片（orig）；另存透明度
            comp = rgb * al[..., None] + 0.5 * (1 - al[..., None])
            o = next(f for k, f in enumerate(frames(T.orig, W, H, start=n, count=1)))
            cv2.imwrite(f'{out}/f{n:03d}_out.png', (comp[Y0:Y0 + h, X0:X0 + w, ::-1] * 65535).astype(np.uint16))
            cv2.imwrite(f'{out}/f{n:03d}_orig.png', (o[Y0:Y0 + h, X0:X0 + w, ::-1] * 65535).astype(np.uint16))
            cv2.imwrite(f'{out}/f{n:03d}_证据0_透明度.png', (al[Y0:Y0 + h, X0:X0 + w] * 255 + 0.5).astype(np.uint8))
            pngs.append(n)
        if progress: progress(n + 1, last + 1)
    if enc:
        enc.stdin.close(); enc.wait()
        if enc.returncode: raise RuntimeError(f'ProRes 4444 编码失败 {enc.returncode}')
    lp = (out.rsplit('.', 1)[0] + '_log.json') if mode == 'full' else os.path.join(out, 'log.json')
    with open(lp, 'w') as f: json.dump({'出片方式': '透明', '抠像': rec['名字'], '设置': c}, f, ensure_ascii=False)
    return dict(out=out, log=lp, frames=sorted(pngs) if mode != 'full' else T.N, fades={}, work=list(T.ws), overlay=True)
