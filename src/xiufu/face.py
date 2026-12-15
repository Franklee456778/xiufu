"""人脸涂绿（2026-11-02，第38镜转正）：把视频里的人脸涂成纯绿椭圆，交给 Flow / Kling / H3 重新生成脸。替代笔刷 + SAM 2 手画脸部遮罩。

- 检测：macOS 自带 Vision（VNDetectFaceRectanglesRequest，系统框架，没有许可问题）。ffmpeg 按工具同一套解码出 BGRA（长边 > 2048 先缩），
  管道喂给编好的 Swift 小程序逐帧找脸（帧号和工具一致）；结果每帧 [[x, y, 宽, 高, 置信度], ...]（原片像素、左上原点），存 缓存/人脸/检测_<任务>.json
  整幅找一遍，宽 / 高 ≥ 640 时再分 2×2 块（重叠 16%）补远处小脸。12-15 修：Vision 分块的坐标在 macOS 27 上已是整幅的，以前又换算一次，
  在画面上方复制出缩小的假脸框；现在逐帧投票判断坐标是哪种，并丢掉分块边界切出来的半张脸。Windows 用 MediaPipe（facedet.py），同一套规则
- 连轨迹：按置信度从高到低，接到「最近一次出现在 12 帧内、中心距离（|dx|+|dy|）< 160（1080 高，按画面高缩放）」最近的那条，否则开新的一条；
  按第一次出现时的中心 x 从左到右编号 1、2、3…
- 边缘半张脸：脸框宽 < 0.92 × 全脸宽（宽度不小于中位数那一半的中位数）算被裁，尺寸用全脸宽；贴着画面边的，中心按「内侧边 + 全脸宽一半」定
  （贴右边：x + 全宽/2；贴左边：x + 宽 − 全宽/2），椭圆不跟着变小、不往画面里挪
- 进出画（自动）：轨迹在片子中间开始 / 结束、头尾的框贴着画面边 → 头尾宽 < 0.65 × 全脸宽的框不可信（Vision 的框卡在画面边上不动）去掉，
  从最后一个可信的位置，按没被裁那段（离边最近的 24 帧）拟合的水平速度外推到椭圆完全出画那一帧，最多外推 48 帧；
  手打了关键帧的那一头不自动
- 关键帧 [[帧, 中心x, 中心y 或 null], ...]：在轨迹后半的，删掉这一帧及以后的检测；前半的删掉这一帧及以前的；null = 用最近一个检测的 y
- 平滑：中值 5 帧 + 高斯 σ1.5（9 帧），首尾按边界值延伸；只在 头一个–最后一个（检测或关键帧）之间涂
- 椭圆：半轴 宽 0.60、高 0.74 × 脸框宽，中心上移 0.08 × 脸框宽；「大」= 0.72 / 0.80 / 0.10（低头露额角的）；边上约 2 像素抗锯齿
- 整幅出片（给 Kling 等直接用整条）：原片按自己的位深解成 YUV 4:2:0，只改椭圆里的像素（色度用 2×2 平均的透明度），椭圆外逐位不动；
  H.265 10 位 crf 4 slow（根目录 CLAUDE.md 成片规格），原片的色彩标签，输入端也标；音轨原样拷
- 导出给 Flow / H3：颜色块「人脸」按每帧的椭圆涂（export.painted_frames，和按遮罩涂同一条路）
第38镜验证脚本：detect.swift、paint_multi.py（会话临时目录），第38镜 和声截截1段_绿脸v2.mp4
"""
import hashlib, json, math, os, subprocess, sys, time

import numpy as np

from . import plat

GAP, LINK = 36, 160         # 连轨迹：最多隔几帧、中心距离上限（1080 高的像素）
CLIP, WEAK = 0.92, 0.65     # 宽 < 0.92 全宽 = 被裁；进出画时 < 0.65 全宽的框不可信
FIT = 24                    # 外推用最后多少帧检测拟合速度
MAXEXT = 48                 # 外推最多几帧（速度量出来太慢时，2 秒内出画）
SIZES = {'标准': {'宽': 0.60, '高': 0.74, '上移': 0.08}, '大': {'宽': 0.72, '高': 0.80, '上移': 0.10}}
SIDES = ('自动', '左', '右', '无')
DETECT_MAX = 2048           # 检测时长边最多这么大
CACHE = plat.cache_dir()


def is_face_block(c):
    """颜色块是否是人脸涂绿块：兼容旧工程的空字典 `{}` 与新版 `True`。"""
    return isinstance(c, dict) and c.get('人脸') not in (None, False)


SWIFT = r'''// 视频修复工具 人脸检测（全图 + 重叠分块多尺度 NMS）：从 stdin 逐帧读 BGRA（宽×高×4 字节），每帧输出一行 JSON [[x, y, 宽, 高, 置信度], ...]（像素，左上原点）
import CoreGraphics
import CoreVideo
import Foundation
import Vision

let args = CommandLine.arguments
let W = Int(args[1])!, H = Int(args[2])!
let size = W * H * 4
let input = FileHandle.standardInput
let output = FileHandle.standardOutput

func makeROIs(w: Int, h: Int) -> [CGRect] {
    var rois = [CGRect(x: 0, y: 0, width: 1, height: 1)]
    let nx = w >= 640 ? 2 : 1
    let ny = h >= 640 ? 2 : 1
    if nx == 1 && ny == 1 { return rois }
    let ov: CGFloat = 0.16
    let tw = (1.0 + ov * CGFloat(nx - 1)) / CGFloat(nx)
    let th = (1.0 + ov * CGFloat(ny - 1)) / CGFloat(ny)
    let sx = nx > 1 ? (1.0 - tw) / CGFloat(nx - 1) : 0
    let sy = ny > 1 ? (1.0 - th) / CGFloat(ny - 1) : 0
    for ix in 0..<nx {
        for iy in 0..<ny {
            rois.append(CGRect(x: CGFloat(ix) * sx, y: CGFloat(iy) * sy, width: tw, height: th))
        }
    }
    return rois
}

func iou(_ a: [Double], _ b: [Double]) -> Double {
    let x0 = max(a[0], b[0]), y0 = max(a[1], b[1])
    let x1 = min(a[0] + a[2], b[0] + b[2]), y1 = min(a[1] + a[3], b[1] + b[3])
    let iw = max(0.0, x1 - x0), ih = max(0.0, y1 - y0)
    let inter = iw * ih
    if inter <= 0 { return 0 }
    let ua = a[2] * a[3] + b[2] * b[3] - inter
    return ua > 0 ? inter / ua : 0
}

func inside(_ b: [Double], _ k: [Double]) -> Double {     // b 的面积有多少落在 k 里
    let x0 = max(b[0], k[0]), y0 = max(b[1], k[1])
    let x1 = min(b[0] + b[2], k[0] + k[2]), y1 = min(b[1] + b[3], k[1] + k[3])
    let a = b[2] * b[3]
    return a > 0 ? max(0.0, x1 - x0) * max(0.0, y1 - y0) / a : 0
}

func nms(_ boxes: [[Double]]) -> [[Double]] {
    let sorted = boxes.sorted { $0[4] > $1[4] }
    var kept: [[Double]] = []
    for b in sorted {
        var dup = false
        for k in kept {
            if iou(b, k) >= 0.42 {
                dup = true; break
            }
            let x0 = max(b[0], k[0]), y0 = max(b[1], k[1])
            let x1 = min(b[0] + b[2], k[0] + k[2]), y1 = min(b[1] + b[3], k[1] + k[3])
            let inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
            let minArea = min(b[2] * b[3], k[2] * k[3])
            if minArea > 0 && inter / minArea >= 0.78 && max(b[2], k[2]) / max(1.0, min(b[2], k[2])) < 1.65 {
                dup = true; break
            }
        }
        if !dup { kept.append(b) }
    }
    return kept
}

let rois = makeROIs(w: W, h: H)
var votesFull = 0, votesRoi = 0

func toBox(_ n: CGRect, _ c: Float) -> [Double] {      // 归一化（原点左下）→ 像素框（原点左上）
    let r = VNImageRectForNormalizedRect(n, W, H)
    return [Double(r.minX), Double(H) - Double(r.maxY), Double(r.width), Double(r.height), Double(c)]
}
while true {
    var data = Data(capacity: size)
    while data.count < size {
        guard let chunk = try input.read(upToCount: size - data.count), !chunk.isEmpty else { break }
        data.append(chunk)
    }
    if data.count < size { break }
    var pb: CVPixelBuffer?
    CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, nil, &pb)
    guard let buf = pb else { fatalError("建不了画面缓冲") }
    CVPixelBufferLockBaseAddress(buf, [])
    let dst = CVPixelBufferGetBaseAddress(buf)!
    let stride = CVPixelBufferGetBytesPerRow(buf)
    data.withUnsafeBytes { src in
        for y in 0..<H { memcpy(dst + y * stride, src.baseAddress! + y * W * 4, W * 4) }
    }
    CVPixelBufferUnlockBaseAddress(buf, [])
    let handler = VNImageRequestHandler(cvPixelBuffer: buf, options: [:])
    var rawBoxes: [[Double]] = []
    var full: [[Double]] = []
    var tiles: [(CGRect, VNFaceObservation)] = []
    for roi in rois {
        let req = VNDetectFaceRectanglesRequest()
        req.regionOfInterest = roi
        try handler.perform([req])
        for o in (req.results ?? []) {
            if o.confidence < 0.35 { continue }
            if roi == rois[0] { full.append(toBox(o.boundingBox, o.confidence)) } else { tiles.append((roi, o)) }
        }
    }
    // 分块的坐标：macOS 27 实测 Vision 给的已经是整幅画面的（再按分块换算一次会在画面上方复制出约 0.58 倍的假脸框，12-15 修）；
    // 文档写的是按分块。两种都可能，所以拿分块结果和整幅结果对：哪种解读和整幅的框重合得多就用哪种（攒着票，默认整幅）
    for (roi, o) in tiles {
        let asFull = toBox(o.boundingBox, o.confidence)
        let asRoi = toBox(VNNormalizedRectForImageRect(VNImageRectForNormalizedRectUsingRegionOfInterest(o.boundingBox, W, H, roi), W, H), o.confidence)
        let f = full.contains { iou($0, asFull) >= 0.5 }, r = full.contains { iou($0, asRoi) >= 0.5 }
        if f && !r { votesFull += 1 } else if r && !f { votesRoi += 1 }
    }
    for (roi, o) in tiles {
        let b = votesRoi > votesFull
            ? toBox(VNNormalizedRectForImageRect(VNImageRectForNormalizedRectUsingRegionOfInterest(o.boundingBox, W, H, roi), W, H), o.confidence)
            : toBox(o.boundingBox, o.confidence)
        // 分块只为补整幅漏掉的（远处小）脸：脸被分块边界切开时分块只看到半张脸，框大半落在整幅找到的脸里 → 丢掉
        if full.contains(where: { inside(b, $0) >= 0.78 }) { continue }
        rawBoxes.append(b)
    }
    rawBoxes = (full + rawBoxes).filter { $0[2] >= 8 && $0[3] >= 8 }
    let boxes = nms(rawBoxes)
    output.write(try JSONSerialization.data(withJSONObject: boxes))
    output.write("\n".data(using: .utf8)!)
}
'''


class FaceError(Exception): pass


# ---------- 检测 ----------
def use_mediapipe():
    """Windows 没有 Vision，用 MediaPipe（facedet.py）；Mac 上设 XIUFU_FACE_BACKEND=mediapipe 也走它（开发对比用）。"""
    return plat.IS_WIN or os.environ.get('XIUFU_FACE_BACKEND') == 'mediapipe'


def backend_name(exe):
    return 'MediaPipe' if isinstance(exe, list) else 'macOS Vision'


def detector(src_code=None, name='face_detect', env='XIUFU_FACE_DETECTOR', mode='face'):
    """编好的检测程序（按源码指纹缓存在 ~/Library/Caches/视频修复工具/）。环境变量 XIUFU_FACE_DETECTOR 可换成别的程序（同样的输入输出，测试用）。
    src_code / name / env：别的 Swift 小程序（提升画质的人脸关键点 upscale.SWIFT_EYES）也用这一套编译缓存。
    Windows：返回 MediaPipe 检测程序的命令（列表，后面接 宽 高）；mode = face / eyes。"""
    if os.environ.get(env): return os.environ[env]
    if use_mediapipe():
        from . import facedet
        return facedet.command(mode)
    src_code = src_code or SWIFT
    h = hashlib.sha256(src_code.encode()).hexdigest()[:12]
    pre = os.path.abspath(os.path.join(os.path.dirname(sys.executable), '..', '..', '..', 'helpers', f'{name}_{h}'))
    if os.path.isfile(pre) and os.access(pre, os.X_OK):
        return pre          # 分发版：App 包里已经编好（app/分发.sh，最低 macOS 15），对方的 Mac 不用装 Xcode 命令行工具
    exe = os.path.join(CACHE, f'{name}_{h}')
    if os.path.exists(exe):
        st = os.stat(exe)
        if st.st_uid == os.getuid() and not (st.st_mode & 0o022):
            return exe
    os.makedirs(CACHE, mode=0o700, exist_ok=True)
    try: os.chmod(CACHE, 0o700)
    except OSError: pass
    src = exe + '.swift'
    with open(src, 'w', encoding='utf-8') as f: f.write(src_code)
    try:
        r = subprocess.run(['swiftc', '-O', src, '-o', exe + '.tmp'], capture_output=True, text=True)
    except FileNotFoundError:
        raise FaceError('找不到 swiftc：人脸检测要 Xcode 命令行工具（终端运行 xcode-select --install）')
    if r.returncode: raise FaceError(f'编人脸检测程序失败：{r.stderr.strip()[-800:]}')
    os.chmod(exe + '.tmp', 0o700)
    os.replace(exe + '.tmp', exe)
    return exe


def _box_intersects(b, roi, pad=0.05):
    """检测框 b=[x, y, w, h, ...] 是否与导出框 roi=[rx, ry, rw, rh] 相交（含少量边缘容差，进出框时不断）。"""
    rx, ry, rw, rh = roi
    mx, my = rw * pad, rh * pad
    x0, y0, x1, y1 = b[0], b[1], b[0] + b[2], b[1] + b[3]
    return x1 >= rx - mx and x0 <= rx + rw + mx and y1 >= ry - my and y0 <= ry + rh + my


def detect(path, W, H, N, matrix='bt709', progress=None, say=print, exe=None, extra=0, roi=None):
    """逐帧找脸。返回每帧 [[x, y, 宽, 高, 置信度], ...]（原片像素）。
    roi = 导出框 [x, y, w, h]（给了就只在导出框附近裁切高分辨率检测并过滤到框内；不给就全画面检测）。
    exe / extra：别的检测程序（路径，或 Windows 的 MediaPipe 命令列表），框后面多给 extra 个数（原样带回）。"""
    exe = exe or detector()
    cx, cy, cw, ch = 0, 0, W, H
    if roi is not None:
        rx, ry, rw, rh = [int(round(v)) for v in roi]
        px = max(48, int(round(rw * 0.12)))
        py = max(48, int(round(rh * 0.12)))
        x0 = max(0, (rx - px) // 2 * 2)
        y0 = max(0, (ry - py) // 2 * 2)
        x1 = min(W, -(-(rx + rw + px) // 2) * 2)
        y1 = min(H, -(-(ry + rh + py) // 2) * 2)
        if x1 - x0 >= 32 and y1 - y0 >= 32:
            cx, cy, cw, ch = x0, y0, x1 - x0, y1 - y0
    long_side = max(cw, ch)
    is_crop = (cx, cy, cw, ch) != (0, 0, W, H)
    if long_side > DETECT_MAX:
        s = DETECT_MAX / long_side
    elif is_crop and not os.environ.get('XIUFU_FACE_DETECTOR') and long_side < 1280:     # 两种检测器都一样：小裁切放大到 1280 再找
        s = min(2.0, 1280.0 / long_side)
    else:
        s = 1.0
    dw = max(2, int(round(cw * s / 2)) * 2) if s != 1.0 else cw
    dh = max(2, int(round(ch * s / 2)) * 2) if s != 1.0 else ch
    crop_f = f'crop={cw}:{ch}:{cx}:{cy},' if (cx, cy, cw, ch) != (0, 0, W, H) else ''
    vf = (f'{crop_f}scale={dw}:{dh}:in_color_matrix={matrix}:in_range=tv:out_range=pc:flags=bicubic+accurate_rnd+full_chroma_int,format=bgra')
    scope = f'导出框 {roi[2]}×{roi[3]}（裁 {cw}×{ch}）' if roi is not None else f'全画面 {W}×{H}'
    say(f'找脸：{scope}' + (f' → 检测 {dw}×{dh}' if (dw, dh) != (cw, ch) else '') + f'，{N} 帧，{backend_name(exe)}')
    dec = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-vf', vf, '-fps_mode', 'passthrough',
                            '-f', 'rawvideo', '-'], stdout=subprocess.PIPE)
    cmd = [*exe] if isinstance(exe, list) else [*([sys.executable] if exe.endswith('.py') else []), exe]
    det = subprocess.Popen([*cmd, str(dw), str(dh)], stdin=dec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    dec.stdout.close()
    fx, fy = cw / dw, ch / dh
    res = []
    for line in det.stdout:
        mapped = [[cx + b[0] * fx, cy + b[1] * fy, b[2] * fx, b[3] * fy, b[4], *b[5:5 + extra]] for b in json.loads(line)]
        if roi is not None:
            mapped = [b for b in mapped if _box_intersects(b, roi)]
        res.append(mapped)
        if progress: progress(len(res), N)
    err = det.stderr.read()
    if det.wait(): raise FaceError(f'人脸检测程序出错（退出码 {det.returncode}）：{err.strip()[-500:]}')
    if dec.wait(): raise FaceError(f'解码原片出错（ffmpeg 退出码 {dec.returncode}）')
    if len(res) != N: say(f'⚠ 检测了 {len(res)} 帧，原片 {N} 帧')
    return res


# ---------- 轨迹 ----------
def _track_pred(t, n):
    """根据轨迹末尾预测第 n 帧的中心 (cx, cy) 与脸宽 w（含温和速度预测，避免多人场景串号）。"""
    fn, b = t[-1]
    cx, cy, w = b[0] + b[2] / 2, b[1] + b[3] / 2, b[2]
    dt = n - fn
    if dt <= 0 or len(t) < 2:
        return cx, cy, w
    # 取最近最多 6 帧估计速度（限幅，防外推跑偏）
    k0 = max(0, len(t) - 6)
    f0, b0 = t[k0]
    span = fn - f0
    if span >= 1:
        vx = (cx - (b0[0] + b0[2] / 2)) / span
        vy = (cy - (b0[1] + b0[3] / 2)) / span
        cap = max(8.0, w * 0.25)
        vx = float(np.clip(vx, -cap, cap))
        vy = float(np.clip(vy, -cap, cap))
        use_dt = min(dt, 10)
        return cx + vx * use_dt, cy + vy * use_dt, w
    return cx, cy, w


def link(det, H):
    """连成每个人的轨迹：[[(帧, [x, y, 宽, 高, 置信度]), ...], ...]，按第一次出现的中心 x 从左到右排。
    使用最优二分匹配（匈牙利算法）+ 按脸宽自适应门限 + 断轨缝合，多人同框不易串号、短暂低头/侧脸不断遮罩。"""
    from scipy.optimize import linear_sum_assignment
    base_max = LINK * H / 1080.0
    tracks = []
    for n, f in enumerate(det):
        if not f:
            continue
        dets = sorted(f, key=lambda b: -b[4])
        cand = [t for t in tracks if t[-1][0] != n and 1 <= n - t[-1][0] <= GAP]
        matched_d = set()
        if cand:
            BIG = 1e9
            cost = np.full((len(cand), len(dets)), BIG, dtype=np.float64)
            for ti, t in enumerate(cand):
                px, py, tw = _track_pred(t, n)
                dt = n - t[-1][0]
                # 小脸多人时门限随脸宽收缩防串号，大特写放宽
                gate = min(max(tw * 2.2, H * 0.045), max(base_max, tw * 2.5)) * (1.0 + 0.03 * min(dt - 1, 20))
                for di, b in enumerate(dets):
                    bw = max(1.0, b[2])
                    ratio = bw / max(1.0, tw)
                    if ratio < 0.42 or ratio > 2.4:
                        continue
                    dcx, dcy = b[0] + b[2] / 2, b[1] + b[3] / 2
                    dist = abs(px - dcx) + abs(py - dcy)
                    if dist < gate:
                        # 轻微惩罚尺寸突变，优先匹配同一个人
                        cost[ti, di] = dist + abs(math.log(ratio)) * tw * 0.4
            rows, cols = linear_sum_assignment(cost)
            for r, c in zip(rows, cols):
                if cost[r, c] < BIG * 0.5:
                    cand[r].append((n, dets[c]))
                    matched_d.add(c)
        for di, b in enumerate(dets):
            if di not in matched_d:
                tracks.append([(n, b)])

    # 二次缝合：如果有人转头/被挡超过 GAP 帧（最多 48 帧），同位置、同脸宽的相邻断轨合并回同一个人
    tracks.sort(key=lambda t: t[0][0])
    merged = []
    for t in tracks:
        best_i, best_score = None, 1e9
        t_start, b_start = t[0]
        scx, scy, sw = b_start[0] + b_start[2] / 2, b_start[1] + b_start[3] / 2, max(1.0, b_start[2])
        for mi, m in enumerate(merged):
            m_end, _ = m[-1]
            dt = t_start - m_end
            if not (1 <= dt <= 48):
                continue
            px, py, mw = _track_pred(m, t_start)
            ratio = sw / max(1.0, mw)
            if ratio < 0.55 or ratio > 1.8:
                continue
            dist = abs(px - scx) + abs(py - scy)
            gate = min(max(mw * 2.0, H * 0.04), max(base_max, mw * 2.2))
            if dist < gate and dist < best_score:
                best_score = dist
                best_i = mi
        if best_i is not None:
            merged[best_i].extend(t)
        else:
            merged.append(t)

    merged.sort(key=lambda t: t[0][1][0] + t[0][1][2] / 2)
    return merged


def smooth(v):
    """先中值去跳点，再高斯去抖，首尾按直线外推延伸（匀速运动端点不偏移）。
    直线用头 / 尾各 15 个点最小二乘拟合：只用最后两点定斜率时，检测框 ±1.5 像素的抖动会把端点甩出去 2 像素以上
    （300 组随机抖动实测：运动端点误差 p95 2.2 → 1.1 像素，静止的和原来按边界值延伸一样）。"""
    v = np.asarray(v, dtype=np.float64)
    if len(v) <= 2:
        return v.copy()
    def _lin_pad(arr, k):
        m = min(len(arr), 15)
        t = np.arange(m, dtype=np.float64)
        lb, la = np.polyfit(t, arr[:m], 1)                     # 斜率、截距（t = 0 是第一个点）
        rb, ra = np.polyfit(t, arr[-m:], 1)                    # t = m-1 是最后一个点
        left = la + lb * np.arange(-k, 0)
        right = ra + rb * np.arange(m, m + k)
        return np.r_[left, arr, right]
    med = np.median(np.lib.stride_tricks.sliding_window_view(_lin_pad(v, 2), 5), axis=1)
    k = np.exp(-np.arange(-4, 5) ** 2 / (2 * 1.5 ** 2))
    return np.convolve(_lin_pad(med, 4), k / k.sum(), mode='valid')


def edge_of(b, full, W):
    """框贴着哪条画面边：'右' / '左' / None。"""
    if b[0] + b[2] >= W - 0.1 * full: return '右'
    if b[0] <= 0.1 * full: return '左'
    return None


def person(t, p, N, W, H):
    """一个人逐帧的脸：{'cx', 'cy', 's'（脸框宽）, 'lo', 'hi', '自动关键帧', '被裁'}。p = 工程里这个人的设置。"""
    ns = np.array([x[0] for x in t], float)
    bs = np.array([x[1][:4] for x in t], float)
    full = float(np.median(bs[:, 2][bs[:, 2] >= np.percentile(bs[:, 2], 50)]))
    clipped = bs[:, 2] < CLIP * full
    side = p.get('边', '自动')
    cx = bs[:, 0] + bs[:, 2] / 2
    # 定中心 / 尺寸用的「被裁」比 clipped 宽：框已经碰到画面边、宽度又比全脸窄（哪怕只窄 1%），就是刚开始出画、被裁了一点，
    # 中心按框中间算会往里偏 (全宽 − 宽)/2（窄 8% 时偏 8 像素）。clipped（< 92%）只管统计和外推可信度，不改。
    tol = max(2.0, 0.01 * full)
    touch = (bs[:, 0] + bs[:, 2] >= W - tol) | (bs[:, 0] <= tol)
    cut = clipped | (touch & (bs[:, 2] < 0.995 * full))
    for i in np.nonzero(cut)[0]:
        e = side if side in ('左', '右') else edge_of(bs[i], full, W) if side == '自动' else None
        if e == '右': cx[i] = bs[i, 0] + full / 2                 # 往右出画：左边是真边
        elif e == '左': cx[i] = bs[i, 0] + bs[i, 2] - full / 2    # 从左边进画：右边是真边
    cy = bs[:, 1] + bs[:, 3] / 2
    keys = [list(k) for k in p.get('关键帧') or []]
    mid = ns.mean()
    auto = []
    if side == '自动':
        kw = size_of(p)['宽'] * full
        for end in (1, -1):                    # 1 = 出画（轨迹结束），-1 = 入画（轨迹开始）
            if any((k[0] > mid) == (end == 1) for k in keys): continue
            i = len(ns) - 1 if end == 1 else 0
            if (end == 1 and ns[i] >= N - 1) or (end == -1 and ns[i] <= 0): continue
            e = edge_of(bs[i], full, W)
            if e is None: continue
            idx = list(range(len(ns)))[::-end]          # 从这一头往里
            k = next((j for j in idx if bs[j, 2] >= WEAK * full), None)
            if k is None: continue
            inner = idx[idx.index(k):]
            unclipped = [j for j in inner if bs[j, 2] >= 0.99 * full]
            pos = unclipped[:FIT] if len(unclipped) >= 6 else [j for j in inner if not clipped[j]][:FIT]       # 头的真实速度：没被裁的那段（被裁时框的内侧边比头走得快）
            if len(pos) < 6 or abs(ns[pos[0]] - ns[k]) > 2 * FIT: pos = inner[:FIT]
            v = np.polyfit(ns[pos], cx[pos], 1)[0] if len(pos) >= 3 else 0.0
            out = 1 if e == '右' else -1                 # 出画方向（x 变大 = 往右）
            target = W + kw if e == '右' else -kw
            dist = abs(target - cx[k])
            speed = max(v * out * end, dist / MAXEXT)
            nf = math.ceil(dist / speed)
            nk = int(np.clip(ns[k] + end * nf, 0, N - 1))
            xk = cx[k] + out * speed * abs(nk - ns[k])
            drop = [j for j in idx[:idx.index(k)]]       # 不可信的头 / 尾
            auto.append({'帧': nk, 'x': round(float(xk), 1), '去掉': [int(ns[j]) for j in drop], '速度': round(float(speed), 2),
                         '边': e, '方向': '出画' if end == 1 else '入画'})
    keep = np.ones(len(ns), bool)
    for a in auto:
        keep &= ~np.isin(ns, a['去掉'])
    ns_, cx_, cy_ = ns[keep], cx[keep], cy[keep]
    allk = keys + [[a['帧'], a['x'], None] for a in auto]
    for kn, _, _ in allk:      # 关键帧优先：同帧及其外侧的检测值不再用
        k_ = ns_ < kn if kn > mid else ns_ > kn
        ns_, cx_, cy_ = ns_[k_], cx_[k_], cy_[k_]
    if not len(ns_) and allk: ns_, cx_, cy_ = ns[:1], cx[:1], cy[:1]
    nn = np.r_[ns_, [k[0] for k in allk]]
    xx = np.r_[cx_, [k[1] for k in allk]]
    yy = np.r_[cy_, [(k[2] if k[2] is not None else cy_[np.argmin(abs(ns_ - k[0]))]) for k in allk]]
    o = np.argsort(nn, kind='stable')
    nn, xx, yy = nn[o], xx[o], yy[o]
    fr = np.arange(N)
    sz = np.where(cut, full, bs[:, 2])
    return {'cx': smooth(np.interp(fr, nn, xx)), 'cy': smooth(np.interp(fr, nn, yy)), 's': smooth(np.interp(fr, ns, sz)),
            'lo': int(nn[0]), 'hi': int(nn[-1]), '全脸宽': round(full, 1), '被裁': int(clipped.sum()), '自动关键帧': auto}


def size_of(p, base=None):
    """这个人的椭圆系数：人自己的「大小」/「椭圆」→ 全局的「椭圆」→ 标准。"""
    e = dict(SIZES['标准'] if base is None else base)
    if p.get('大小'): e = dict(SIZES[p['大小']])
    if p.get('椭圆'): e.update(p['椭圆'])
    return e


def people_default(tracks):
    return [{'编号': i + 1, '涂': True, '边': '自动', '关键帧': []} for i in range(len(tracks))]


# ---------- 模型（工程里的「人脸」+ 检测文件 → 每帧椭圆） ----------
class Model:
    """faces = 工程的「人脸」；det = 检测结果；N, W, H = 原片。ells(n) = 第 n 帧要涂的椭圆 [(cx, cy, a, b), ...]（原片像素，中心已上移）。"""

    def __init__(self, faces, det, N, W, H):
        self.N, self.W, self.H = N, W, H
        self.tracks = link(det, H)
        base = faces.get('椭圆') or SIZES['标准']
        cfg = {p['编号']: p for p in faces.get('人') or []}
        self.people = []
        for i, t in enumerate(self.tracks):
            p = cfg.get(i + 1, {'编号': i + 1, '涂': True, '边': '自动', '关键帧': []})
            r = person(t, p, N, W, H)
            e = size_of(p, base)
            r.update({'编号': i + 1, '涂': bool(p.get('涂', True)), '边': p.get('边', '自动'), '关键帧': p.get('关键帧') or [],
                      '椭圆': e, '检测帧': [t[0][0], t[-1][0], len(t)]})
            self.people.append(r)

    def ells(self, n, all_people=False):
        out = []
        for r in self.people:
            if not (r['涂'] or all_people) or not r['lo'] <= n <= r['hi']: continue
            s = r['s'][n]; e = r['椭圆']
            out.append((r['cx'][n], r['cy'][n] - s * e['上移'], s * e['宽'], s * e['高']) + ((r['编号'],) if all_people else ()))
        return out

    def summary(self):
        return [{'编号': r['编号'], '涂': r['涂'], '边': r['边'], '帧': [r['lo'], r['hi']], '检测': r['检测帧'],
                 '全脸宽': r['全脸宽'], '被裁帧': r['被裁'], '关键帧': r['关键帧'],
                 '大小': '大' if abs(r['椭圆'].get('宽', 0) - SIZES['大']['宽']) < 0.02 else '标准',
                 '自动': [{k: a[k] for k in ('方向', '边', '帧', 'x', '速度')} | {'不可信': len(a['去掉'])} for a in r['自动关键帧']],
                 '椭圆': r['椭圆'], '首帧中心': [round(float(r['cx'][r['lo']]), 1), round(float(r['cy'][r['lo']]), 1)]}
                for r in self.people]

    def paths(self):
        """界面画椭圆用：每个人 lo–hi 每帧的 [cx, cy, a, b]（原片像素，取整到 0.1）。"""
        out = []
        for r in self.people:
            e = r['椭圆']; f = slice(r['lo'], r['hi'] + 1)
            s = r['s'][f]
            arr = np.stack([r['cx'][f], r['cy'][f] - s * e['上移'], s * e['宽'], s * e['高']], 1)
            out.append({'编号': r['编号'], '涂': r['涂'], '起': r['lo'], '椭圆': np.round(arr, 1).tolist()})
        return out

    def bbox(self):
        """全段要涂的椭圆的外接框（原片 [x, y, 宽, 高]，裁在画面里），没有要涂的返回 None。"""
        x0 = y0 = math.inf; x1 = y1 = -math.inf
        for n in range(self.N):
            for cx, cy, a, b in self.ells(n):
                x0, x1 = min(x0, cx - a - 2), max(x1, cx + a + 2); y0, y1 = min(y0, cy - b - 2), max(y1, cy + b + 2)
        if x0 == math.inf: return None
        X0, Y0 = max(0, int(math.floor(x0))), max(0, int(math.floor(y0)))
        X1, Y1 = min(self.W, int(math.ceil(x1))), min(self.H, int(math.ceil(y1)))
        if X1 <= X0 or Y1 <= Y0: return None
        return [X0, Y0, X1 - X0, Y1 - Y0]


def load_det(path):
    with open(path, encoding='utf-8') as f: return json.load(f)


_models = {}


def model(faces, det_path, N, W, H):
    """带缓存（界面每帧取、导出预览都要）：按检测文件和设置的指纹。"""
    key = (det_path, os.path.getmtime(det_path), json.dumps(faces, sort_keys=True, ensure_ascii=False), N, W, H)
    if key not in _models:
        if len(_models) > 8: _models.clear()
        _models[key] = Model(faces, load_det(det_path), N, W, H)
    return _models[key]


# ---------- 涂 ----------
def alpha(ells, x0, y0, w, h):
    """裁切 [x0, y0, w, h]（原片坐标）上的透明度 float32：几个椭圆取最大，边上约 2 像素抗锯齿（像素坐标 = 列号 / 行号）。"""
    yy, xx = np.mgrid[y0:y0 + h, x0:x0 + w].astype(np.float32)
    m = np.zeros((h, w), np.float32)
    for cx, cy, a, b in ells:
        cx, cy, a, b = map(np.float64, (cx, cy, a, b))        # 和第38镜验证脚本一样按 float64 算
        r = np.sqrt(((xx - cx) / a) ** 2 + ((yy - cy) / b) ** 2)
        m = np.maximum(m, np.clip((1 - r) * min(a, b) / 2 + 0.5, 0, 1))
    return m


def ells_box(ells, W, H, even=True):
    """几个椭圆的透明度不为 0 的范围（原片 [x, y, 宽, 高]，偶数对齐、裁在画面里）；空的返回 None。"""
    if not ells: return None
    x0 = min(cx - a * (1 + 1 / min(a, b)) - 2 for cx, cy, a, b in ells); x1 = max(cx + a * (1 + 1 / min(a, b)) + 2 for cx, cy, a, b in ells)
    y0 = min(cy - b * (1 + 1 / min(a, b)) - 2 for cx, cy, a, b in ells); y1 = max(cy + b * (1 + 1 / min(a, b)) + 2 for cx, cy, a, b in ells)
    X0, Y0 = max(0, int(math.floor(x0))), max(0, int(math.floor(y0)))
    X1, Y1 = min(W, int(math.ceil(x1))), min(H, int(math.ceil(y1)))
    if even: X0, Y0 = X0 // 2 * 2, Y0 // 2 * 2; X1, Y1 = min(W, -(-X1 // 2) * 2), min(H, -(-Y1 // 2) * 2)
    if X1 <= X0 or Y1 <= Y0: return None
    return [X0, Y0, X1 - X0, Y1 - Y0]


class Painter:
    """导出（export.painted_frames）、界面取每帧涂色：paint(n) = (透明度, 裁切)。和 handmask.Painter 同一个接口。"""

    def __init__(self, data):
        self.d = data          # export.job_args 里的「人脸椭圆」：{'宽', '高', '椭圆': {帧号: [[cx, cy, a, b], ...]}}

    def paint(self, n):
        ells = self.d['椭圆'].get(str(n)) or self.d['椭圆'].get(n) or []
        c = ells_box(ells, self.d['宽'], self.d['高'])
        if c is None: return np.zeros((2, 2), np.float32), [0, 0, 2, 2]
        return alpha(ells, *c), c


def green_yuv(matrix, bits):
    """纯绿 (0, 255, 0) 的 tv range YUV（按原片的矩阵）。8 位 709 = (173, 42, 26)。"""
    kr, kb = {'bt709': (0.2126, 0.0722), 'bt470bg': (0.299, 0.114), 'smpte170m': (0.299, 0.114), 'bt601': (0.299, 0.114),
              'bt2020': (0.2627, 0.0593), 'bt2020nc': (0.2627, 0.0593)}.get(matrix, (0.2126, 0.0722))
    kg = 1 - kr - kb
    sc = 1 << (bits - 8)
    return (round((16 + 219 * kg) * sc), round((128 - 224 * kg / (2 * (1 - kb))) * sc), round((128 - 224 * kg / (2 * (1 - kr))) * sc))


def paint_yuv(f, ells, W, H, G):
    """一帧 YUV 4:2:0 平面数据 f（一维 uint8 / uint16，原地改）按椭圆涂绿：Y 用透明度，U、V 用 2×2 平均的透明度；
    只改椭圆范围（ells_box）里的像素，范围外逐位不动。返回改了没有。"""
    c = ells_box(ells, W, H)
    if c is None: return False
    x, y, w, h = c
    ys = W * H; cs = ys // 4
    Y = f[:ys].reshape(H, W); U = f[ys:ys + cs].reshape(H // 2, W // 2); V = f[ys + cs:ys + 2 * cs].reshape(H // 2, W // 2)
    m = alpha(ells, x, y, w, h)
    mc = (m[::2, ::2] + m[1::2, ::2] + m[::2, 1::2] + m[1::2, 1::2]) / 4
    for P, g, mm, (px, py) in ((Y, G[0], m, (x, y)), (U, G[1], mc, (x // 2, y // 2)), (V, G[2], mc, (x // 2, y // 2))):
        r = P[py:py + mm.shape[0], px:px + mm.shape[1]]
        r[:] = np.round(r + (g - r.astype(np.float32)) * mm).astype(f.dtype)
    return True


def src_bits(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=pix_fmt', '-of', 'csv=p=0', path],
                         capture_output=True, text=True).stdout.strip()
    return 8 if out in ('yuv420p', 'yuvj420p', 'nv12') else 10


def render(a, progress=None, say=print):
    """整幅涂绿出片：a = {'原片', '宽', '高', '帧率', '帧数', '色彩': compose.color_of, '人脸椭圆', 'out'}。椭圆外的 YUV 逐位不动。"""
    W, H, N = a['宽'], a['高'], a['帧数']
    col = a['色彩']; bits = src_bits(a['原片'])
    pf, dt = ('yuv420p', np.uint8) if bits == 8 else ('yuv420p10le', np.dtype('<u2'))
    G = green_yuv(col['矩阵'], bits)
    tags = [*col['标签'], '-color_range', 'tv']
    t0 = time.time()
    say(f'整幅涂绿：{W}×{H} {N} 帧，按 {bits} 位 {pf} 改，绿 = YUV {G}，H.265 10 位 crf 4 slow')
    dec = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', a['原片'], '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', pf,
                            '-fps_mode', 'passthrough', '-'], stdout=subprocess.PIPE, bufsize=10 ** 8)
    enc = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', pf, '-s', f'{W}x{H}', '-r', str(a['帧率']), *tags,
                            '-i', '-', '-i', a['原片'], '-map', '0:v', '-map', '1:a?', '-c:a', 'copy',
                            '-vf', f'format=yuv420p10le,setparams={col["setparams"]}:range=tv',
                            '-c:v', 'libx265', '-crf', '4', '-preset', 'slow', '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1',
                            '-x265-params', 'no-sao=1:deblock=-2,-2:aq-mode=3:log-level=error', *tags, '-movflags', '+faststart', a['out']],
                           stdin=subprocess.PIPE)
    E = a['人脸椭圆']['椭圆']
    ys = W * H; cs = ys // 4
    fsize = (ys + 2 * cs) * np.dtype(dt).itemsize
    n = painted = 0
    try:
        while True:
            raw = dec.stdout.read(fsize)
            if len(raw) < fsize: break
            f = np.frombuffer(raw, dt).copy()
            painted += paint_yuv(f, E.get(str(n)) or [], W, H, G)
            enc.stdin.write(f.tobytes())
            n += 1
            if progress: progress(n, N)
    finally:
        enc.stdin.close()
        if dec.poll() is None: dec.kill()
    if enc.wait(): raise FaceError(f'编码失败（ffmpeg 退出码 {enc.returncode}）')
    if n != N: say(f'⚠ 原片解出 {n} 帧，工程记的是 {N} 帧')
    r = {'out': a['out'], '帧数': n, '涂了': painted, '用时': round(time.time() - t0, 1), '位深': bits, '绿': list(G)}
    say(f'出好了：{n} 帧（{painted} 帧有脸），{r["用时"]} 秒')
    return r


def ells_table(m):
    """导出 / 整幅出片给 worker 的每帧椭圆表 {帧号: [[cx, cy, a, b], ...]}（只放有要涂的帧）。"""
    E = {}
    for n in range(m.N):
        e = m.ells(n)
        if e: E[str(n)] = [[float(v) for v in x] for x in e]
    return {'宽': m.W, '高': m.H, '椭圆': E}


# ---------- 任务（worker 里跑） ----------
def run(a, progress=None, say=print):
    """检测（可选接着整幅出片）：a = {'原片', '宽', '高', '帧数', '帧率', '色彩', 'out_det', 'roi': 导出框或 None, 'render': 出片路径或 None, '人脸': 现有设置或 None}。"""
    t0 = time.time()
    det = detect(a['原片'], a['宽'], a['高'], a['帧数'], a['色彩']['矩阵'],
                 progress=(lambda d, t: progress(d, t * (2 if a.get('render') else 1))) if progress else None, say=say, roi=a.get('roi'))
    os.makedirs(os.path.dirname(a['out_det']), exist_ok=True)
    with open(a['out_det'], 'w', encoding='utf-8') as f: json.dump(det, f)
    tracks = link(det, a['高'])
    faces = {'椭圆': dict(SIZES['标准']), '人': people_default(tracks)}
    m = Model(faces, det, a['帧数'], a['宽'], a['高'])
    td = round(time.time() - t0, 1)
    say(f'找脸用时 {td} 秒：{len(det)} 帧，有脸 {sum(1 for f in det if f)} 帧，{len(tracks)} 个人')
    for p in m.summary():
        say(f'  人{p["编号"]}：帧 {p["帧"][0]}–{p["帧"][1]}（检测 {p["检测"][0]}–{p["检测"][1]} 共 {p["检测"][2]} 帧），全脸宽 {p["全脸宽"]}，被裁 {p["被裁帧"]} 帧'
            + ''.join(f'；自动{x["方向"]}（{x["边"]}边）到第 {x["帧"]} 帧 x={x["x"]}' for x in p['自动']))
    r = {'检测文件': a['out_det'], '帧数': len(det), '有脸帧': sum(1 for f in det if f), '人': m.summary(), '检测用时': td}
    if a.get('render'):
        rr = render({**a, '人脸椭圆': ells_table(m), 'out': a['render']},
                    progress=(lambda d, t: progress(t + d, 2 * t)) if progress else None, say=say)
        r['出片'] = rr
    r['用时'] = round(time.time() - t0, 1)
    return r
