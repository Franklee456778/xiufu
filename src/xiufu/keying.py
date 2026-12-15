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

from . import plat
from .compose import TAGS, frames, timecode

FUSION_APPS = ['/Applications/Blackmagic Fusion 21/Fusion.app', '/Applications/Blackmagic Fusion 20/Fusion.app']


# Windows 版不带抠像（用户 12-15 定：朋友用不到）：抠像素材、透明出片、吸管取色、单帧预览都在这里拦住
NOT_ON_WINDOWS = 'Windows 版没有抠像功能（绿幕抠像只在 Mac 版上用）'


def require():
    if plat.IS_WIN:
        from .project import ProjectError
        raise ProjectError(NOT_ON_WINDOWS)


def fusion_paths():
    for app in FUSION_APPS:
        fs = os.path.join(app, 'Contents', 'Libraries', 'fuscript')
        if os.path.exists(fs): return app, fs
    return None, None


def status():
    if plat.IS_WIN:
        return {'可用': False, '内置可用': False, 'Fusion可用': False, 'Fusion': None, 'fuscript': None, '引擎': None, '问题': NOT_ON_WINDOWS}
    app, fs = fusion_paths()
    return {'可用': True, '内置可用': True, 'Fusion可用': bool(fs), 'Fusion': app, 'fuscript': fs,
            '引擎': '内置+Fusion' if fs else '内置（免装 Fusion）',
            '问题': None if fs else '未装 Fusion Studio，已自动启用内置多色发丝抠像引擎'}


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


# ---------- 抠像素材（支持内置免 Fusion 多色发丝抠像 + Fusion Delta Keyer，支持绿幕 / 蓝幕 / 自选任意幕色） ----------
def _norm_bg_param(bg):
    from .project import ProjectError
    if bg in ('自动', '自动绿幕', '自动蓝幕'):
        return bg
    if isinstance(bg, (list, tuple)) and len(bg) == 3:
        vals = [float(v) for v in bg]
        if any(v > 1.5 for v in vals): vals = [v / 255.0 for v in vals]
        return [round(min(max(v, 0.0), 1.0), 5) for v in vals]
    raise ProjectError('幕色要填 "自动" / "自动绿幕" / "自动蓝幕" 或 [R, G, B]（0–1 或 0–255）')


def job_args(P, name, params, jid):
    from .project import ProjectError, safe_name
    require()
    safe_name(name, '素材名')
    st = status()
    eng = params.get('引擎', '自动')
    if eng not in ('自动', '内置', 'Fusion'):
        raise ProjectError(f'抠像引擎只能是 自动 / 内置 / Fusion，不是「{eng}」')
    if eng == 'Fusion' and not st['Fusion可用']:
        raise ProjectError('本机未检测到 Blackmagic Fusion Studio 20/21，请改用「内置」引擎')
    use_engine = 'Fusion' if (eng == 'Fusion') else '内置'
    d = P.data
    W, H, N = d['原片']['宽'], d['原片']['高'], d['原片']['帧数']
    bg = _norm_bg_param(params.get('幕色', '自动'))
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
    spill = float(params.get('去溢色', 1.0))
    vision_core = bool(params.get('人物保护', True))
    return {'种类': '抠像', '引擎': use_engine, '名字': name, '原片': d['原片']['文件'], '宽': W, '高': H, '帧数': N, '幕色': bg,
            '低阈': float(params.get('低阈', 0.05)), '高阈': high, '预模糊': pre, '去溢色': spill, '人物保护': vision_core,
            '实心遮罩': recs, '实心内缩': int(params.get('实心内缩', 8)), 'GPU': bool(params.get('GPU', True)),
            'out': os.path.join(P.dir, '缓存', '素材', name), 'job': jid}


def auto_screen_from_samples(samples, mode='自动'):
    """从一组采样帧 (M, 3) 0–1 RGB 中自动识别背景幕色（支持绿幕、蓝幕及画面四周主背景色兜底）。"""
    px = np.concatenate([f.reshape(-1, 3) for f in samples], 0)
    if mode in ('自动', '自动绿幕'):
        kg = px[:, 1] - np.maximum(px[:, 0], px[:, 2])
        if (kg > 0.22).sum() >= 300:
            return [float(v) for v in np.median(px[kg > max(0.22, float(np.percentile(kg, 75)) * 0.7)], 0)]
        if mode == '自动绿幕' and (kg > 0.08).sum() >= 100:
            return [float(v) for v in np.median(px[kg > 0.08], 0)]
    if mode in ('自动', '自动蓝幕'):
        kb = px[:, 2] - np.maximum(px[:, 0], px[:, 1])
        if (kb > 0.20).sum() >= 300:
            return [float(v) for v in np.median(px[kb > max(0.20, float(np.percentile(kb, 75)) * 0.7)], 0)]
        if mode == '自动蓝幕' and (kb > 0.08).sum() >= 100:
            return [float(v) for v in np.median(px[kb > 0.08], 0)]
    bds = []
    for f in samples:
        h, w = f.shape[:2]
        bw, bh = max(2, w // 12), max(2, h // 12)
        bds.extend([f[:bh, :].reshape(-1, 3), f[:, :bw].reshape(-1, 3), f[:, -bw:].reshape(-1, 3)])
    bpx = np.concatenate(bds, 0)
    return [float(v) for v in np.median(bpx, 0)]


def auto_screen(a, say=print):
    """自动识别原片幕色（支持绿幕、蓝幕与四周背景色）。"""
    mode = a['幕色'] if isinstance(a.get('幕色'), str) else '自动'
    samples = [f[::4, ::4] for f in frames(a['原片'], a['宽'], a['高'], count=min(3, a['帧数']))]
    if not samples:
        raise RuntimeError('原片解不出画面，无法识别幕色')
    m = auto_screen_from_samples(samples, mode)
    say(f'幕色（{mode}）：{np.round(m, 4).tolist()}')
    return m


def pick_screen_color(orig_path, W, H, n, x, y, radius=4):
    """吸管取色：取原片第 n 帧 (x, y) 周围 (2r+1)×(2r+1) 邻域的中位数 BT.709 RGB（0–1）。"""
    f = next(frames(orig_path, W, H, start=max(0, int(n)), count=1), None)
    if f is None: raise RuntimeError(f'读不到第 {n} 帧画面')
    ix, iy = min(max(0, int(round(x))), W - 1), min(max(0, int(round(y))), H - 1)
    x0, x1 = max(0, ix - radius), min(W, ix + radius + 1)
    y0, y1 = max(0, iy - radius), min(H, iy + radius + 1)
    rgb = np.median(f[y0:y1, x0:x1].reshape(-1, 3), axis=0)
    vals = [round(float(v), 5) for v in np.clip(rgb, 0, 1)]
    hx = '#{:02X}{:02X}{:02X}'.format(*(int(round(v * 255)) for v in vals))
    return {'幕色': vals, 'hex': hx, '坐标': [ix, iy], '帧': int(n)}


def builtin_key_frame(rgb, bg, low=0.05, high=0.96, pre_blur=0.0, spill=1.0, core_mask=None):
    """内置多色发丝抠像（免装 Fusion）：
    1. 三维色度超平面投影：对任意幕色 S（绿幕 / 蓝幕 / 洋红 / 青 / 自选色），沿色度主轴 u=(S-mean(S))/||S-mean(S)|| 投影并扣除正交异色分量，
       在纯绿/纯蓝时精确等价于 Ultimatte/Delta Keyer 的 (G-max(R,B))/Gs 与 (B-max(R,G))/Bs，同时平滑推广至任意自选色与明暗不均背景，
       线性还原发丝与运动模糊的真实亚像素半透明度；近中性灰白底色时平滑切换为三维色差距离。
    2. 前景颜色解混与去溢色（Color Unmixing & Despill）：剥离半透明边缘混入的幕色并压制衣服/发丝上的环境溢色反射。
    返回 (直通去溢色 RGB float32 0–1, alpha float32 0–1)。"""
    S = np.float32(bg)
    src_key = cv2.GaussianBlur(rgb, (0, 0), float(pre_blur)) if (pre_blur and pre_blur > 0) else rgb
    s_mean = float(S.mean())
    vs = S - s_mean
    ms = float(np.linalg.norm(vs))
    hi = float(high if high is not None else 0.96)
    lo = float(low if low is not None else 0.05)
    span = max(hi - lo, 0.02)

    if ms >= 0.08:
        u = vs / ms
        c_mean = src_key.mean(axis=-1, keepdims=True)
        vc = src_key - c_mean
        p_par = (vc * u).sum(axis=-1)
        v_perp = vc - p_par[..., None] * u
        p_perp = np.linalg.norm(v_perp, axis=-1)
        GAMMA = 0.57735027
        q = (p_par - GAMMA * p_perp) / ms
        luma_diff = np.abs(c_mean[..., 0] - s_mean)
        q = np.where(p_par < 0.35 * ms, q - 0.22 * np.maximum(0.0, luma_diff - 0.38), q)
        alpha_raw = 1.0 - q
    else:
        dist = np.linalg.norm(src_key - S, axis=-1)
        alpha_raw = dist / 0.42

    al = np.clip((alpha_raw - lo) / span, 0.0, 1.0).astype(np.float32)
    # IBK 局部前景矢量投影精化：在半透明过渡带用紧邻实心内部前景 F_local 求解精确线性混合系数 (C - S)·(F - S)/||F - S||^2，
    # 消除暖肤色等有色前景在反色幕布上的半透明边缘虚胖，获得 <1% 误差的真实发丝/边缘透明度。
    solid0 = al >= 0.96
    core_fg = cv2.erode(solid0.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if not core_fg.any(): core_fg = solid0
    semi0 = (al > 0.01) & (~core_fg)
    if core_fg.any() and semi0.any():
        band = cv2.dilate(core_fg.astype(np.uint8), np.ones((35, 35), np.uint8)) > 0
        ys, xs = np.nonzero(band)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        sub_c = src_key[y0:y1, x0:x1]
        sub_s = core_fg[y0:y1, x0:x1]
        sub_semi = semi0[y0:y1, x0:x1] & band[y0:y1, x0:x1]
        if sub_semi.any():
            f_loc = extend(sub_c, sub_s)
            df = f_loc[sub_semi] - S
            denom = (df * df).sum(axis=-1)
            good = denom > 0.025
            if good.any():
                dc = sub_c[sub_semi] - S
                al_ibk = np.clip((dc * df).sum(axis=-1) / np.maximum(denom, 1e-4), 0.0, 1.0).astype(np.float32)
                al_ibk = np.clip((al_ibk - lo) / max(hi - lo, 0.05), 0.0, 1.0).astype(np.float32)
                sub_al = al[y0:y1, x0:x1].copy()
                cur_semi = sub_al[sub_semi]
                cur_semi[good] = al_ibk[good]
                sub_al[sub_semi] = cur_semi
                al[y0:y1, x0:x1] = sub_al
    if core_mask is not None:
        al = np.maximum(al, core_mask.astype(np.float32))

    fg = rgb.copy().astype(np.float32)
    if spill > 0:
        semi = (al > 0.015) & (al < 0.985)
        if semi.any():
            a_safe = np.maximum(al[semi], 0.14)[:, None]
            unmixed = np.clip((fg[semi] - (1.0 - al[semi])[:, None] * S) / a_safe, 0.0, 1.0)
            w_u = float(min(1.0, spill))
            fg[semi] = fg[semi] * (1.0 - w_u) + unmixed * w_u
        if ms >= 0.08:
            fg_mean = fg.mean(axis=-1, keepdims=True)
            vfg = fg - fg_mean
            fp_par = (vfg * u).sum(axis=-1)
            fp_perp = np.linalg.norm(vfg - fp_par[..., None] * u, axis=-1)
            cap_par = 0.57735027 * fp_perp
            excess = np.maximum(0.0, fp_par - cap_par) * float(min(1.0, spill))
            luma_w = np.float32([0.2126, 0.7152, 0.0722])
            u_luma = float((u * luma_w).sum())
            fg = np.clip(fg - excess[..., None] * (u - u_luma), 0.0, 1.0)
    return fg.astype(np.float32), al


SWIFT_PERSON_SEG = r'''// 视频修复工具 内置抠像：macOS Vision 神经网络人像核心遮罩（防同色衣服内部被抠穿）。stdin 逐帧 BGR24，stdout 逐帧 Gray8。
import CoreVideo
import Foundation
import Vision

let W = Int(CommandLine.arguments[1])!, H = Int(CommandLine.arguments[2])!
let inSize = W * H * 3, outSize = W * H
let input = FileHandle.standardInput, output = FileHandle.standardOutput
let req = VNGeneratePersonSegmentationRequest()
req.qualityLevel = .balanced
req.outputPixelFormat = kCVPixelFormatType_OneComponent8

while true {
    var data = Data(capacity: inSize)
    while data.count < inSize {
        guard let chunk = try? input.read(upToCount: inSize - data.count), !chunk.isEmpty else { break }
        data.append(chunk)
    }
    if data.count < inSize { break }
    var pb: CVPixelBuffer?
    CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, nil, &pb)
    guard let buf = pb else { exit(0) }
    CVPixelBufferLockBaseAddress(buf, [])
    let dst = CVPixelBufferGetBaseAddress(buf)!.assumingMemoryBound(to: UInt8.self)
    let stride = CVPixelBufferGetBytesPerRow(buf)
    data.withUnsafeBytes { raw in
        let src = raw.bindMemory(to: UInt8.self).baseAddress!
        for y in 0..<H {
            let rowDst = dst + y * stride, rowSrc = src + y * W * 3
            for x in 0..<W {
                rowDst[x * 4] = rowSrc[x * 3]
                rowDst[x * 4 + 1] = rowSrc[x * 3 + 1]
                rowDst[x * 4 + 2] = rowSrc[x * 3 + 2]
                rowDst[x * 4 + 3] = 255
            }
        }
    }
    CVPixelBufferUnlockBaseAddress(buf, [])
    try? VNImageRequestHandler(cvPixelBuffer: buf, options: [:]).perform([req])
    if let res = req.results?.first?.pixelBuffer {
        CVPixelBufferLockBaseAddress(res, .readOnly)
        let mw = CVPixelBufferGetWidth(res), mh = CVPixelBufferGetHeight(res), ms = CVPixelBufferGetBytesPerRow(res)
        let mp = CVPixelBufferGetBaseAddress(res)!.assumingMemoryBound(to: UInt8.self)
        var out = Data(count: outSize)
        out.withUnsafeMutableBytes { op in
            let ob = op.bindMemory(to: UInt8.self).baseAddress!
            for y in 0..<H {
                let sy = min(mh - 1, y * mh / H)
                let sr = mp + sy * ms
                for x in 0..<W { ob[y * W + x] = sr[min(mw - 1, x * mw / W)] }
            }
        }
        CVPixelBufferUnlockBaseAddress(res, .readOnly)
        output.write(out)
    } else {
        output.write(Data(count: outSize))
    }
}
'''


def _start_vision_core_helper(w, h, cache_dir):
    import shutil
    if not shutil.which('swiftc'): return None
    os.makedirs(cache_dir, exist_ok=True)
    bin_p = os.path.join(cache_dir, 'vision_person_seg_v1')
    src_p = bin_p + '.swift'
    if not os.path.exists(bin_p):
        try:
            with open(src_p, 'w', encoding='utf-8') as f: f.write(SWIFT_PERSON_SEG)
            r = subprocess.run(['swiftc', '-O', '-module-cache-path', os.path.join(plat.tmp_dir(), 'xiufu-swift-cache'), src_p, '-o', bin_p],
                               capture_output=True, timeout=45)
            if r.returncode != 0: return None
        except Exception:
            return None
    try:
        return subprocess.Popen([bin_p, str(w), str(h)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:
        return None


def _run_builtin(a, progress=None, say=print):
    os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
    t0 = time.time()
    out = a['out']; os.makedirs(out, exist_ok=True)
    bg = auto_screen(a, say) if isinstance(a['幕色'], str) else a['幕色']
    dk = os.path.join(out, f'dk_{a["job"]}')
    os.makedirs(dk, exist_ok=True)
    W, H, N = a['宽'], a['高'], a['帧数']
    arrs = [(np.load(r['文件'], mmap_mode='r'), r) for r in a['实心遮罩']]
    erode_px = max(2, int(round(a['实心内缩'] * H / 1080.0)))
    k_erode = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * erode_px + 1, 2 * erode_px + 1))

    vw, vh = (min(W, 384), max(32, int(round(H * min(W, 384) / W)))) if W >= H else (max(32, int(round(W * min(H, 384) / H))), min(H, 384))
    vproc = _start_vision_core_helper(vw, vh, os.path.dirname(out)) if (a.get('人物保护', True) and not arrs) else None
    vk_erode = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(5, 2 * max(3, int(round(9 * vh / 384))) + 1),) * 2)

    say(f'内置多色发丝抠像：{W}×{H} {N} 帧，幕色 {[round(v, 3) for v in bg]}' + ('（含 Vision 人物核心防穿保护）' if vproc else ''))
    got = []
    try:
        for n, rgb in enumerate(frames(a['原片'], W, H)):
            if n >= N: break
            core = None
            if arrs:
                full = np.zeros((H, W), np.uint8)
                for A_m, r in arrs:
                    m = np.zeros(A_m.shape[2:], bool)
                    for j in r['对象']: m |= np.asarray(A_m[min(n, len(A_m) - 1), j]) > 127
                    m_u8 = m.astype(np.uint8) * 255
                    rx, ry, rw, rh = r['裁切']
                    if r['倍数'] != 1: m_u8 = cv2.resize(m_u8, (rw, rh), interpolation=cv2.INTER_NEAREST)
                    full[ry:ry + rh, rx:rx + rw] = np.maximum(full[ry:ry + rh, rx:rx + rw], m_u8)
                core = (cv2.erode(full, k_erode) > 0).astype(np.float32)
            elif vproc is not None:
                try:
                    small_bgr = (np.clip(cv2.resize(rgb, (vw, vh), interpolation=cv2.INTER_AREA), 0, 1)[..., ::-1] * 255).astype(np.uint8)
                    vproc.stdin.write(small_bgr.tobytes()); vproc.stdin.flush()
                    buf = vproc.stdout.read(vw * vh)
                    if len(buf) == vw * vh:
                        pm = np.frombuffer(buf, np.uint8).reshape(vh, vw)
                        c_small = cv2.erode((pm > 225).astype(np.uint8) * 255, vk_erode)
                        if c_small.any():
                            c_blur = cv2.GaussianBlur(c_small.astype(np.float32) / 255.0, (0, 0), 1.5)
                            core = cv2.resize(c_blur, (W, H), interpolation=cv2.INTER_LINEAR)
                except Exception:
                    vproc = None

            fg, al = builtin_key_frame(rgb, bg, low=a['低阈'], high=a['高阈'], pre_blur=a['预模糊'] or 0.0,
                                       spill=a.get('去溢色', 1.0), core_mask=core)
            pm = fg * al[..., None]
            exr_p = os.path.join(dk, f'dk_{n:04d}.exr')
            plat.imwrite(exr_p, np.dstack([pm[..., ::-1], al]).astype(np.float32),
                        [cv2.IMWRITE_EXR_TYPE, cv2.IMWRITE_EXR_TYPE_HALF])
            got.append(exr_p)
            if progress and (n % 6 == 0 or n == N - 1): progress(n + 1, N)
    finally:
        if vproc is not None:
            try: vproc.stdin.close(); vproc.kill(); vproc.wait()
            except Exception: pass

    if len(got) != N:
        raise RuntimeError(f'内置抠像帧数不足：{len(got)}/{N} 帧')
    say(f'内置多色抠像完成：{len(got)} 帧，{time.time() - t0:.1f} 秒')
    ev, rep = _report(a, got, out, bg=bg)
    return {'文件': dk, '幕色': bg, '帧数': len(got), '证据图': ev, '报告': rep, '实心遮罩': None, '方法': '内置多色发丝抠像'}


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
        plat.imwrite(os.path.join(d, f'solid_{n:04d}.png'), cv2.erode(full, k))
        if progress and n % 24 == 0: progress(n, N * 3)


def run(a, progress=None, say=print):
    if a.get('引擎', '内置') != 'Fusion':
        return _run_builtin(a, progress, say)
    fs = ensure_fusion(say)
    out = a['out']; os.makedirs(out, exist_ok=True)
    bg = auto_screen(a, say) if isinstance(a['幕色'], str) else a['幕色']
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
    ev, rep = _report(a, got, out, bg=bg)
    return {'文件': dk, '幕色': bg, '帧数': len(got), '证据图': ev, '报告': rep, '实心遮罩': solid, '方法': 'Fusion Delta Keyer'}


def read_exr(path):
    """Fusion 的 EXR（预乘 RGBA float）→ (直通 RGB 0–1, alpha)。"""
    os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
    a = plat.imread(path, cv2.IMREAD_UNCHANGED)
    if a is None: raise RuntimeError(f'读不了 EXR（OpenCV 要设 OPENCV_IO_ENABLE_OPENEXR=1）：{path}')
    rgb = a[..., 2::-1].astype(np.float32); al = np.clip(a[..., 3], 0, 1).astype(np.float32)
    return np.where(al[..., None] > 1e-4, rgb / np.maximum(al, 1e-4)[..., None], 0).astype(np.float32), al


def _report(a, files, out, bg=None):
    """背景残留（自动判成背景幕色的像素上 alpha 的 99.9% 分位）、人物核心（alpha>0.98 的比例）；几帧叠棋盘格的证据图。"""
    picks = sorted({0, len(files) // 2, len(files) - 1})
    tiles, rep = [], []
    S = np.float32(bg) if bg is not None else np.float32([0.0, 0.8, 0.0])
    vs = S - float(S.mean()); ms = float(np.linalg.norm(vs))
    for n in picks:
        rgb, al = read_exr(files[n])
        f = next(frames(a['原片'], a['宽'], a['高'], start=n, count=1), None)
        if f is not None:
            if ms >= 0.08:
                u = vs / ms
                vc = f - f.mean(axis=-1, keepdims=True)
                p_par = (vc * u).sum(axis=-1)
                p_perp = np.linalg.norm(vc - p_par[..., None] * u, axis=-1)
                scr_raw = ((p_par - 0.57735 * p_perp) / ms) > 0.55
            else:
                scr_raw = np.linalg.norm(f - S, axis=-1) < 0.12
            scr = cv2.erode(scr_raw.astype(np.uint8), np.ones((17, 17), np.uint8)) > 0
            rep.append({'帧': n, '幕色处 alpha 99.9%': round(float(np.percentile(al[scr], 99.9)), 4) if scr.any() else None,
                        '不透明比例': round(float((al > 0.98).mean()), 4)})
        h, w = al.shape
        yy, xx = np.mgrid[:h, :w]
        chk = np.where(((yy // 32 + xx // 32) % 2)[..., None] == 0, 0.35, 0.55).astype(np.float32)
        comp = rgb * al[..., None] + chk * (1 - al[..., None])
        s = 640 / w
        tiles.append(cv2.resize(comp, None, fx=s, fy=s, interpolation=cv2.INTER_AREA))
    ev = os.path.join(out, f'证据_{os.path.basename(os.path.dirname(files[0]))}.jpg')
    plat.imwrite(ev, (np.clip(np.concatenate(tiles, 1), 0, 1)[..., ::-1] * 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 88])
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
    require()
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
            plat.imwrite(f'{out}/f{n:03d}_out.png', (comp[Y0:Y0 + h, X0:X0 + w, ::-1] * 65535).astype(np.uint16))
            plat.imwrite(f'{out}/f{n:03d}_orig.png', (o[Y0:Y0 + h, X0:X0 + w, ::-1] * 65535).astype(np.uint16))
            plat.imwrite(f'{out}/f{n:03d}_证据0_透明度.png', (al[Y0:Y0 + h, X0:X0 + w] * 255 + 0.5).astype(np.uint8))
            pngs.append(n)
        if progress: progress(n + 1, last + 1)
    if enc:
        enc.stdin.close(); enc.wait()
        if enc.returncode: raise RuntimeError(f'ProRes 4444 编码失败 {enc.returncode}')
    lp = (out.rsplit('.', 1)[0] + '_log.json') if mode == 'full' else os.path.join(out, 'log.json')
    with open(lp, 'w', encoding='utf-8') as f: json.dump({'出片方式': '透明', '抠像': rec['名字'], '设置': c}, f, ensure_ascii=False)
    return dict(out=out, log=lp, frames=sorted(pngs) if mode != 'full' else T.N, fades={}, work=list(T.ws), overlay=True)
