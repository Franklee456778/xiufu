"""Windows 找脸 / 五官点（MediaPipe）：和 face.py 里 Vision 小程序同样的输入输出，用找脸环境自己的 Python 跑，不导入 xiufu。

用法：python -I mp_face.py 模式 模型目录 宽 高
- stdin 逐帧 BGRA（宽×高×4 字节）
- 模式 face：每帧一行 JSON [[x, y, 宽, 高, 置信度], ...]（像素，左上原点）
- 模式 eyes：每帧一行 JSON [[x, y, 宽, 高, 置信度, 左眼睁开, 右眼睁开, 偏转], ...]
  睁开 = 眼睛轮廓点的 高/宽（和 Vision 一样的算法），没找到五官给 -1；偏转 = yaw 弧度（> 0 = 脸朝画面右边），正脸给 0
找脸：BlazeFace 全距离模型，整幅 + 2×2 重叠分块（和 Vision 程序同样的分块、同样的合并规则），框再按 BOX 系数换成 Vision 那样的框，
这样 face.py / upscale.py 里按 Vision 框标定的椭圆系数两边通用。

12-15 在 Mac 上用 6 个真实镜头（90 帧一段，720p–1088p）和 Vision 逐帧对比标定：
- 两边都找到的脸 663 个：框宽 / 高之比中位 1.00（p10–p90 0.87–1.08），中心 x 差 0.01、y 差 0.04 × 框宽（Vision 偏下）→ BOX
- 置信度门槛 0.5：真脸留 95%，MediaPipe 独有的误检（手、书、台灯）从 295 个降到 49 个；Vision 独有的框大多是墙、空白处的误检
- 偏转：Face Landmarker 的变换矩阵在全侧脸时找不到点（给不出），改用找脸模型自带的耳朵、鼻尖关键点：
  (两耳中点 − 鼻尖) / 框宽，正脸 ≈ 0（p10–p90 −0.10–0.17），Vision 45° 时 ∓0.44–0.55，90° 时 ∓0.58–0.69（符号和偏转相反）。
  下游（upscale.vision_tracks）把偏转截到 ±45° 用，所以这里换算成 0–±45°：|值| < 0.15 当正脸，0.45 以上算满 45°
- 睁眼度：两边中位数接近（左眼 0.22 / 0.21，右眼 0.21 / 0.25），相关 0.5–0.7；侧脸时 MediaPipe 找不到五官点的约 23%（给 -1），只影响参考数字
"""
import json, math, os, sys

import numpy as np
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions, vision

MIN_CONF = 0.5        # 见上面的标定（Vision 程序用 0.35，两边置信度的尺度不一样）
# MediaPipe 框 → Vision 框：中心 x、y 各挪 (dx, dy) × 框宽，宽、高按 (sw, sh) 缩放
BOX = {'dx': 0.0, 'dy': 0.04, 'sw': 1.0, 'sh': 1.0}
YAW_DEAD, YAW_FULL = 0.15, 0.45     # (两耳中点 − 鼻尖) / 框宽：小于前者算正脸，大于后者算满 45°
# Face Mesh 眼睛轮廓点（人物自己的左眼在画面右边，排前面，和 Vision 的 leftEye 一样）
LEFT_EYE = [263, 249, 390, 373, 374, 380, 381, 382, 362, 398, 384, 385, 386, 387, 388, 466]
RIGHT_EYE = [33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246]


def rois(w, h):
    """和 Vision 程序的 makeROIs 一样：整幅，宽 / 高 ≥ 640 时再加 2 块（每边）16% 重叠的分块。返回像素 (x, y, w, h)。"""
    out = [(0, 0, w, h)]
    nx, ny = (2 if w >= 640 else 1), (2 if h >= 640 else 1)
    if nx == 1 and ny == 1: return out
    ov = 0.16
    tw, th = (1 + ov * (nx - 1)) / nx, (1 + ov * (ny - 1)) / ny
    sx = (1 - tw) / (nx - 1) if nx > 1 else 0
    sy = (1 - th) / (ny - 1) if ny > 1 else 0
    for ix in range(nx):
        for iy in range(ny):
            x0, y0 = int(round(ix * sx * w)), int(round(iy * sy * h))
            out.append((x0, y0, min(w - x0, int(round(tw * w))), min(h - y0, int(round(th * h)))))
    return out


def iou(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0: return 0.0
    ua = a[2] * a[3] + b[2] * b[3] - inter
    return inter / ua if ua > 0 else 0.0


def inside(b, k):
    """b 的面积有多少落在 k 里。"""
    x0, y0 = max(b[0], k[0]), max(b[1], k[1])
    x1, y1 = min(b[0] + b[2], k[0] + k[2]), min(b[1] + b[3], k[1] + k[3])
    a = b[2] * b[3]
    return max(0.0, x1 - x0) * max(0.0, y1 - y0) / a if a > 0 else 0.0


def nms(boxes):
    """和 Vision 程序同一套：IoU ≥ 0.42，或小框 78% 以上在大框里且大小差不到 1.65 倍，算同一张脸。"""
    kept = []
    for b in sorted(boxes, key=lambda b: -b[4]):
        dup = False
        for k in kept:
            if iou(b, k) >= 0.42: dup = True; break
            x0, y0 = max(b[0], k[0]), max(b[1], k[1])
            x1, y1 = min(b[0] + b[2], k[0] + k[2]), min(b[1] + b[3], k[1] + k[3])
            inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
            mn = min(b[2] * b[3], k[2] * k[3])
            if mn > 0 and inter / mn >= 0.78 and max(b[2], k[2]) / max(1.0, min(b[2], k[2])) < 1.65: dup = True; break
        if not dup: kept.append(b)
    return kept


def to_vision(b):
    x, y, w, h, c = b[:5]
    cx, cy = x + w / 2 + BOX['dx'] * w, y + h / 2 + BOX['dy'] * w
    nw, nh = w * BOX['sw'], h * BOX['sh']
    return [cx - nw / 2, cy - nh / 2, nw, nh, c, *b[5:]]


def yaw_of(ke):
    """(两耳中点 − 鼻尖) / 框宽 → 偏转弧度（> 0 = 脸朝画面右边），0 到 ±45°。"""
    a = min(1.0, max(0.0, (abs(ke) - YAW_DEAD) / (YAW_FULL - YAW_DEAD)))
    return -math.copysign(a * math.pi / 4, ke) if a > 0 else 0.0


def detect_faces(det, rgb):
    H, W = rgb.shape[:2]
    raw, nfull = [], None
    for (x0, y0, w, h) in rois(W, H):
        crop = np.ascontiguousarray(rgb[y0:y0 + h, x0:x0 + w])
        res = det.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=crop))
        for d in res.detections:
            c = float(d.categories[0].score) if d.categories else 0.0
            bb = d.bounding_box
            bw, bh = float(bb.width), float(bb.height)
            if c < MIN_CONF or bw < 8 or bh < 8: continue
            kp = d.keypoints or []
            ke = ((kp[4].x + kp[5].x) / 2 - kp[2].x) * w / bw if len(kp) >= 6 else 0.0    # 关键点是这一块里的 0–1 坐标
            b = [x0 + float(bb.origin_x), y0 + float(bb.origin_y), bw, bh, c, ke]
            # 和 Vision 程序一样：分块里的半张脸（框大半落在整幅找到的脸里）丢掉
            if nfull is not None and any(inside(b, k) >= 0.78 for k in raw[:nfull]): continue
            raw.append(b)
        if nfull is None: nfull = len(raw)
    return [to_vision(b) for b in nms(raw)]


def _open(pts):
    xs, ys = pts[:, 0], pts[:, 1]
    w = xs.max() - xs.min()
    return float((ys.max() - ys.min()) / w) if w > 0 else -1.0


def eyes_of(lm, rgb, b):
    """在脸框周围裁一块正方形（2 倍框宽）找五官点：(左眼睁开, 右眼睁开)。找不到给 (-1, -1)。"""
    H, W = rgb.shape[:2]
    s = 2.0 * max(b[2], b[3])
    cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
    x0, y0 = int(max(0, cx - s / 2)), int(max(0, cy - s / 2))
    x1, y1 = int(min(W, cx + s / 2)), int(min(H, cy + s / 2))
    if x1 - x0 < 16 or y1 - y0 < 16: return -1.0, -1.0
    crop = np.ascontiguousarray(rgb[y0:y1, x0:x1])
    res = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=crop))
    if not res.face_landmarks: return -1.0, -1.0
    ch, cw = crop.shape[:2]
    pts = np.array([[p.x * cw, p.y * ch] for p in res.face_landmarks[0]], np.float64)
    return _open(pts[LEFT_EYE]), _open(pts[RIGHT_EYE])


def _model(mdir, name):
    # 模型文件由 Python 读成字节再交给 MediaPipe：它按路径读文件时 Windows 上不认中文路径（装在 %LOCALAPPDATA%\视频修复工具 下）
    with open(os.path.join(mdir, name), 'rb') as f:
        return f.read()


def main():
    mode, mdir, W, H = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    det = vision.FaceDetector.create_from_options(vision.FaceDetectorOptions(
        base_options=BaseOptions(model_asset_buffer=_model(mdir, 'blaze_face_full_range.tflite')),
        min_detection_confidence=MIN_CONF, min_suppression_threshold=0.3))
    lm = None
    if mode == 'eyes':
        lm = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=_model(mdir, 'face_landmarker.task')),
            num_faces=1))
    size = W * H * 4
    inp, out = sys.stdin.buffer, sys.stdout
    while True:
        buf = inp.read(size)
        if len(buf) < size: break
        bgra = np.frombuffer(buf, np.uint8).reshape(H, W, 4)
        rgb = np.ascontiguousarray(bgra[:, :, 2::-1])
        boxes = detect_faces(det, rgb)
        if lm is not None:
            boxes = [[*b[:5], *eyes_of(lm, rgb, b), yaw_of(b[5])] for b in boxes]
        else:
            boxes = [b[:5] for b in boxes]
        out.write(json.dumps([[round(v, 3) for v in b] for b in boxes]) + '\n')
        out.flush()


if __name__ == '__main__':
    main()
