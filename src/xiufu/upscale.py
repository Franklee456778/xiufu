"""提升画质素材（2026-11-27，用户的 Seedance 2.5 提升画质流程转正）：原片 → @视频1（人头模糊 + 其余深度 / 全帧深度 / 原片）+ 6 帧验收图 + 数字报告。

流程正本：.agents/skills/sd25-upscale-reface（SOP）、00-模型经验/Seedance/SD2.5_人头模糊深度重绘规范_Gemini.md；
算法照 11-25 第4场02镜 _备查/gen_small_depth_02.py（用户认可的那一版）：
- 深度：Depth-Anything-V2-Small（depth.py，锁死，Apache-2.0）。每帧放大到原片尺寸后取 2% / 92% 分位，两条分位曲线各做 σ=15 帧的高斯时间平滑
  （抗前景出画造成的相对深度漂移、不闪），clip((d−lo)/(hi−lo), 0, 1.13)/1.13 × 255 截成整数（留 1.13 给极近前景，不死白）
- 人头：椭圆（填 1）→ 高斯羽化 σ_羽 → 椭圆里原片高斯 σ_糊、外面深度灰度：(糊 × m + 深度 × (1−m)) 截成整数
  人头来源两种：Vision（macOS 人脸关键点，系统框架、没有许可问题；脸框 → 头椭圆系数见 HEAD）/ Haar（旧 tracks.json 配置，逐行照搬旧脚本，复现旧镜头用）
  「整头」（可选，11-29 3场11镜起）：再并上一份 SAM 2 整头遮罩素材（asset_build 跟踪「头含头发」，人头.整头 = "素材名#对象"）：
  每帧 > 0 的部分只留最大一块、外扩 20 × 高/1080，和椭圆取并集后再一起羽化、模糊。侧脸时 Vision 脸框只框五官，椭圆盖不到头顶和后脑勺
  （3场11镜实测头里 6–9% 露深度、带出原片发型轮廓）。不给「整头」时和以前逐字节一样
- 模糊 0–10 档，按画面高度换算：σ = 档 × 5/7 × 高/768（档 7 = 用户的「模糊7」= 5场04镜 08_视频1 的 σ5 @768 高；1080 高 ≈ σ7.03）。
  也可以直接给「模糊σ」盖过档位（复现 02镜：σ5 @720 ≈ 档 7.5）。羽化默认 12 × 高/768，同样可直接给「羽化σ」
- 路线：人头模糊（默认）/ 全帧深度（有闭眼、犯困：彻底切掉原片眼皮暗影）/ 原片（直接提）
- 输出：给 Seedance 的上传素材（不是交付成片）：libx264 crf16 yuv420p，原片的矩阵和色彩标签；整条且用原片音轨时音频 -c:a copy，
  只处理一段时按采样点截 AAC 320k（和导出同一套）。和旧脚本不同：不再先写一遍 cv2 mp4v 中间片（那一遍是有损的），画面直接管道进 ffmpeg
- 范围（入点、出点，含在内）只处理原片一段；超过平台单条最长（Seedance 2.5 = 30 秒）自动分段、重叠 2 秒（platforms.py）
- 报告：人头覆盖（Vision 找到的每张脸被模糊盖住多少、漏脸帧）、深度闪烁（深度区平均亮度逐帧跳变、逐帧差）、睁眼程度（只报数字：实测分不开犯困和正常，不给路线建议）、
  模糊 / 羽化 σ、平台时长、用时；6 帧验收图（均匀 6 帧 2×3，带帧号和秒数，和旧脚本同样式）
缓存（工程/缓存/提升画质/）：深度（按原片 + 范围 + 解码 + 模型快照的指纹）、Haar 轨迹、人脸关键点。改模糊、羽化、归一化不用重跑深度。
"""
import hashlib, json, math, os, subprocess, time

import numpy as np, cv2
from scipy.ndimage import gaussian_filter1d

from . import plat
from . import depth, face, platforms
from .compose import color_of, conv

ROUTES = ('人头模糊', '全帧深度', '原片')
REF_H, REF_SIGMA, REF_LEVEL, REF_FEATHER = 768, 5.0, 7, 12.0     # 档 7 = σ5 @768 高（用户「模糊7」）；羽化 12 @768
# Vision 脸框宽 → 头椭圆：半轴宽、高、中心上移、侧脸往后脑勺偏（× 脸框宽）。11-27 在 4场02镜上对着用户认可的旧 Haar 椭圆标定：
# Haar 椭圆半轴 = 0.97–1.20 / 1.10–1.36 倍脸宽，上移 0.16–0.18，侧脸时中心往后脑勺偏 0.19–0.30（Vision 的 yaw 只给 0、±45°）。取偏大一点，宁可多盖
HEAD = {'宽': 1.10, '高': 1.25, '上移': 0.17, '后偏': 0.24}
DEFAULTS = {'路线': '人头模糊', '模糊档': 7, '模糊σ': None, '羽化σ': None, '人头': {'来源': 'Vision'}, '自动找脸': True,
            '模糊笔画': [], '模糊跟踪': None, '自动跟踪手涂': True, '范围': None,
            '深度': {'低分位': 2.0, '高分位': 92.0, '平滑': 15.0, '上限': 1.13},
            '平台': 'Seedance2.5', '单段秒数': None, '切分点': None, '编码': {'crf': 16, '预设': 'medium'}}
GRID_N, TILE_W = 6, 640
WHOLE_GROW = 20.0     # 整头遮罩外扩（像素 @1080 高，按画面高度换算）：同 3场11镜手工补的 blur_head_11.py

SWIFT_EYES = r'''// 视频修复工具 提升画质：人脸关键点。stdin 逐帧 BGRA，每帧一行 JSON [[x, y, 宽, 高, 置信度, 左眼睁开, 右眼睁开, 偏转], ...]（像素，左上原点；
// 睁开 = 眼睛轮廓点的 高/宽，没有关键点给 -1；偏转 = yaw 弧度，没有给 0）
import CoreVideo
import Foundation
import Vision

let args = CommandLine.arguments
let W = Int(args[1])!, H = Int(args[2])!
let size = W * H * 4
let input = FileHandle.standardInput
let output = FileHandle.standardOutput
func open(_ r: VNFaceLandmarkRegion2D?) -> Double {
    guard let p = r?.normalizedPoints, p.count >= 4 else { return -1 }
    let xs = p.map { Double($0.x) }, ys = p.map { Double($0.y) }
    let w = xs.max()! - xs.min()!
    return w > 0 ? (ys.max()! - ys.min()!) / w : -1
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
    let req = VNDetectFaceLandmarksRequest()
    try VNImageRequestHandler(cvPixelBuffer: buf, options: [:]).perform([req])
    let boxes = (req.results ?? []).map { o -> [Double] in
        let b = o.boundingBox
        return [Double(b.minX) * Double(W), (1 - Double(b.maxY)) * Double(H), Double(b.width) * Double(W), Double(b.height) * Double(H),
                Double(o.confidence), open(o.landmarks?.leftEye), open(o.landmarks?.rightEye), o.yaw?.doubleValue ?? 0]
    }
    output.write(try JSONSerialization.data(withJSONObject: boxes))
    output.write("\n".data(using: .utf8)!)
}
'''


class UpscaleError(Exception): pass


# ---------- 参数 ----------
def sigma_of(level, H):
    """模糊档 → 高斯 σ（像素），按画面高度等比。"""
    return float(level) * REF_SIGMA / REF_LEVEL * H / REF_H


def merged(saved, override=None):
    """工程里存的设置 + 这次给的（盖过） + 默认值。嵌套的「深度」「编码」「人头」按键合并。"""
    s = json.loads(json.dumps(DEFAULTS))
    for src in (saved or {}, override or {}):
        for k, v in src.items():
            if k not in DEFAULTS: raise UpscaleError(f'提升画质没有「{k}」这一项（可设：{"、".join(DEFAULTS)}）')
            if isinstance(v, dict) and isinstance(s.get(k), dict) and k != '人头': s[k] = {**s[k], **v}
            else: s[k] = v
    return s


def blur_strokes_hash(strokes):
    """手涂模糊笔画的稳定指纹（笔画或所在帧变了就变，用来判断模糊跟踪是否过期）。"""
    if not strokes:
        return ''
    raw = json.dumps(strokes, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]


def check(s, W, H, N):
    """核对设置，算出实际的 σ、范围。返回 (设置, 派生)。"""
    if s['路线'] not in ROUTES: raise UpscaleError(f'路线只能是 {" / ".join(ROUTES)}，不是「{s["路线"]}」')
    lv = s['模糊档']
    if not isinstance(lv, (int, float)) or not 0 <= lv <= 10: raise UpscaleError(f'模糊档要在 0–10，不是 {lv!r}')
    sb = float(s['模糊σ']) if s['模糊σ'] is not None else sigma_of(lv, H)
    sf = float(s['羽化σ']) if s['羽化σ'] is not None else REF_FEATHER * H / REF_H
    if sb < 0 or sf <= 0: raise UpscaleError('模糊σ 不能是负数，羽化σ 要大于 0')
    r = s['范围']
    a, b = (0, N - 1) if not r else (int(r[0]), int(r[1]))
    if not 0 <= a <= b < N: raise UpscaleError(f'范围 {a}–{b} 不在原片 0–{N - 1} 里')
    hd = s['人头'] or {}
    if s['路线'] == '人头模糊':
        if hd.get('来源', 'Vision') not in ('Vision', 'Haar'): raise UpscaleError('人头来源只能是 Vision 或 Haar')
        if hd.get('来源') == 'Haar' and not isinstance(hd.get('配置'), dict): raise UpscaleError('人头来源 Haar 要给「配置」（tracks.json 的内容或路径）')
        wh = hd.get('整头')
        if wh is not None and not (isinstance(wh, str) and wh.strip()): raise UpscaleError('人头.整头 要写素材名（"人头含头发" 或 "人头含头发#头"），不用就去掉这一项')
        g = hd.get('外扩')
        if g is not None and not (isinstance(g, (int, float)) and g >= 0): raise UpscaleError(f'人头.外扩 要是 ≥ 0 的像素数（@1080 高），不是 {g!r}')
    dp = s['深度']
    if not 0 <= dp['低分位'] < dp['高分位'] <= 100: raise UpscaleError('深度分位要 0 ≤ 低 < 高 ≤ 100')
    s['自动找脸'] = bool(s.get('自动找脸', True))
    s['自动跟踪手涂'] = bool(s.get('自动跟踪手涂', True))
    if s.get('模糊笔画'):
        from . import handmask as hm
        normed = []
        for st in s['模糊笔画']:
            rng = st.get('范围') if isinstance(st, dict) else None
            fr = st.get('帧') if isinstance(st, dict) else None
            ns = hm.norm_stroke({k: v for k, v in st.items() if k not in ('范围', '帧')} if isinstance(st, dict) else st)
            if fr is not None:
                fi = int(fr)
                if not 0 <= fi < N: raise UpscaleError(f'模糊笔画帧号 {fi} 不在原片 0–{N - 1} 里')
                ns['帧'] = fi
            if rng is not None:
                ra, rb = int(rng[0]), int(rng[1])
                if not 0 <= ra <= rb < N: raise UpscaleError(f'模糊笔画范围 {ra}–{rb} 不在原片 0–{N - 1} 里')
                ns['范围'] = [ra, rb]
            normed.append(ns)
        s['模糊笔画'] = normed
    else:
        s['模糊笔画'] = []
    fp = blur_strokes_hash(s['模糊笔画'])
    bt = s.get('模糊跟踪')
    if bt is not None and not isinstance(bt, dict):
        s['模糊跟踪'] = None
        bt = None
    tracked_fresh = bool(bt and fp and bt.get('指纹') == fp and bt.get('文件') and bt.get('方法') == BLUR_TRACK_METHOD)
    platforms.name_of(s['平台'])
    try:
        s['单段秒数'] = platforms.norm_max_sec(s.get('单段秒数'))
        s['切分点'] = platforms.norm_cuts(s.get('切分点'))
    except ValueError as e: raise UpscaleError(str(e))
    return s, {'模糊σ': round(sb, 4), '羽化σ': round(sf, 4), '入点': a, '出点': b, '帧数': b - a + 1,
               '手涂笔数': len(s['模糊笔画']), '手涂指纹': fp, '模糊已跟踪': tracked_fresh,
               '档位说明': (f'模糊档 {lv} → σ {sb:.2f}（{H} 高）' if s['模糊σ'] is None else f'直接给 σ {sb:.2f}（≈ 档 {sb / sigma_of(1, H):.1f}）')}


def load_haar(cfg):
    """tracks.json：路径或内容 → 内容（存进工程，原文件以后丢了也能复现）。"""
    if isinstance(cfg, str):
        with open(cfg, encoding='utf-8') as f: return {'heads': json.load(f)['heads'], '来源文件': os.path.abspath(cfg)}
    return cfg


# ---------- 解码 ----------
def frames_u8(path, W, H, a, n, matrix):
    """原片第 a 帧起 n 帧，RGB uint8（工具同一套解码：原片的矩阵，tv → 全范围）。"""
    vf = (f"select='between(n,{a},{a + n - 1})'," if a or n else '') + conv(path, matrix) + ',format=rgb24'
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-vf', vf, '-fps_mode', 'passthrough',
                          '-f', 'rawvideo', '-'], stdout=subprocess.PIPE, bufsize=10 ** 8)
    sz = W * H * 3
    try:
        for _ in range(n):
            b = p.stdout.read(sz)
            if len(b) < sz: break
            yield np.frombuffer(b, np.uint8).reshape(H, W, 3)
    finally:
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()


# ---------- 人头：Haar（照搬 gen_small_depth_02.py） ----------
# 检测在深度环境里做（depth_runner.Haar；引擎的 OpenCV 5 没有 CascadeClassifier），这里只做插值和平滑
def haar_tracks(path, n):
    """每个头逐帧 [cx, cy, rx, ry]：缺的帧线性插值（两头按最近值），再 σ8 高斯时间平滑。"""
    with open(path, encoding='utf-8') as f: heads = json.load(f)
    out, info = [], []
    idx = np.arange(n)
    for h in heads:
        raw = np.array([r if r is not None else [np.nan] * 4 for r in h['raw']], np.float64)
        ok = np.where(~np.isnan(raw[:, 0]))[0]
        info.append({'名字': h['名字'], '检测到': int(len(ok)), '帧数': n})
        if not len(ok): continue
        for c in range(4):
            raw[:, c] = np.interp(idx, ok, raw[ok, c])
            raw[:, c] = gaussian_filter1d(raw[:, c], sigma=8.0, mode='nearest')
        out.append(raw)
    return out, info


# ---------- 人头：Vision ----------
def eyes_detect(path, W, H, N, matrix, cache, progress=None, say=print):
    """整条原片的人脸关键点（带缓存）：每帧 [[x, y, 宽, 高, 置信度, 左眼, 右眼], ...]。"""
    if os.path.exists(cache):
        with open(cache, encoding='utf-8') as f: return json.load(f)
    exe = face.detector(SWIFT_EYES, 'face_eyes', 'XIUFU_EYES_DETECTOR', mode='eyes')
    det = face.detect(path, W, H, N, matrix, progress, say, exe=exe, extra=3)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, 'w', encoding='utf-8') as f: json.dump(det, f)
    return det


EYE_MAX = 1.0     # 眼睛轮廓 高/宽 超过这个不是真眼睛：Vision 把手、膝盖认成脸时关键点乱给（02镜手部误检 1.6–2.8，真脸 0.1–0.45）


def real(f):
    """去掉误检：置信度 < 0.5，或眼睛轮廓不像眼睛（高/宽 > 1）。"""
    return [x for x in f if x[4] >= 0.5 and not any(v > EYE_MAX for v in x[5:7])]


def vision_tracks(det, a, b, W, H, N, people=None, head=None):
    """Vision 人脸轨迹 → 每个要模糊的人逐帧 [cx, cy, rx, ry]（只在这个人出现的帧，其他帧 NaN）。people = 每个人的设置（涂、边、关键帧，和人脸涂绿同一套）。"""
    head = {**HEAD, **(head or {})}
    back = float(head.get('后偏', 0))

    def shift(x):          # 侧脸：框往后脑勺挪（yaw > 0 = 脸朝画面右边，后脑勺在左）
        yaw = x[7] if len(x) > 7 else 0.0
        return [x[0] - back * float(np.clip(yaw / 0.785, -1, 1)) * x[2], *x[1:5]]
    m = face.Model({'椭圆': {k: head[k] for k in ('宽', '高', '上移')}, '人': people or []},
                   [[shift(x) for x in real(f)] for f in det], N, W, H)
    out, info = [], []
    for r in m.people:
        info.append({'编号': r['编号'], '涂': r['涂'], '帧': [r['lo'], r['hi']], '检测帧数': r['检测帧'][2], '全脸宽': r['全脸宽']})
        if not r['涂']: continue
        e = r['椭圆']   # face.Model 里按人的设置合并过（大小 / 椭圆）
        tr = np.full((b - a + 1, 4), np.nan)
        lo, hi = r['lo'], r['hi']
        if lo - a <= face.GAP: lo = a        # 轨迹离片头 / 片尾不到 12 帧（Vision 头几帧没认出来）：按最近的位置补满，别漏一两帧脸
        if b - hi <= face.GAP: hi = b
        for n in range(max(a, lo), min(b, hi) + 1):
            s = r['s'][n]
            tr[n - a] = [r['cx'][n], r['cy'][n] - s * e['上移'], s * e['宽'], s * e['高']]
        out.append(tr)
    return out, info


def head_mask(tracks, i, W, H, feather, extra=None):
    """第 i 帧（范围内下标）的人头羽化遮罩 float32（照旧脚本：椭圆填 1 → GaussianBlur σ 羽化）。extra = 整头遮罩（全画面 0/1），和椭圆取并集再羽化。"""
    m = np.zeros((H, W), np.float32)
    for tr in tracks:
        cx, cy, rx, ry = tr[i]
        if np.isnan(cx): continue
        cv2.ellipse(m, (int(round(cx)), int(round(cy))), (int(round(rx)), int(round(ry))), 0, 0, 360, 1.0, -1)
    if extra is not None: np.maximum(m, extra, out=m)
    return cv2.GaussianBlur(m, (0, 0), sigmaX=feather, sigmaY=feather)


def whole_head(wh, arr, n, W, H):
    """原片第 n 帧的整头遮罩：(外扩后的全画面 float32 0/1, 外扩前的 bool)；这一帧遮罩是空的返回 (None, None)。
    wh = job_args 里的「整头」（裁切、倍数、对象、外扩像素）；arr = 素材 .npy（mmap）。"""
    k = (np.asarray(arr[min(n, len(arr) - 1), wh['对象']]) > 0).astype(np.uint8)
    if not k.any(): return None, None
    cnt, lab, st, _ = cv2.connectedComponentsWithStats(k)
    if cnt > 2: k = (lab == 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)    # 只留最大一块（SAM 偶尔有零星碎点）
    x, y, w, h = wh['裁切']
    if k.shape != (h, w): k = cv2.resize(k, (w, h), interpolation=cv2.INTER_NEAREST)            # 倍数 > 1：遮罩比裁切小
    core = np.zeros((H, W), np.uint8)
    X0, Y0, X1, Y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    core[Y0:Y1, X0:X1] = k[Y0 - y:Y1 - y, X0 - x:X1 - x]
    r = int(round(wh['外扩']))
    grown = cv2.dilate(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))) if r > 0 else core
    return grown.astype(np.float32), core > 0


# ---------- 深度归一化 ----------
def depth_norm_curves(raw, up, dp):
    """每帧（放大到原片尺寸后）的低 / 高分位，各做时间平滑。返回 (lo_s, hi_s, lo, hi)。"""
    n = raw.shape[0]
    lo, hi = np.zeros(n, np.float64), np.zeros(n, np.float64)
    for i in range(n):
        d = up(raw[i])
        lo[i] = np.percentile(d, dp['低分位']); hi[i] = np.percentile(d, dp['高分位'])
    sm = float(dp['平滑'])
    if sm > 0:
        return gaussian_filter1d(lo, sigma=sm, mode='nearest'), gaussian_filter1d(hi, sigma=sm, mode='nearest'), lo, hi
    return lo, hi, lo, hi


def depth_u8(d, lo, hi, cap):
    """照旧脚本：clip((d−lo)/max(hi−lo, 1e-6), 0, cap)/cap × 255 截成整数（lo、hi 是 float64，按 float64 算）。"""
    dn = np.clip((d - lo) / max(hi - lo, 1e-6), 0.0, cap) / cap
    return (dn * 255.0).astype(np.uint8)


def composite(rgb, dgray, mask, sigma):
    """椭圆里原片高斯 σ、外面深度灰度：(糊 × m + 深度 × (1−m)) 截成整数。mask = None：全帧深度。"""
    dep = np.repeat(dgray[:, :, None], 3, 2)
    if mask is None: return dep
    bl = cv2.GaussianBlur(rgb, (0, 0), sigmaX=sigma, sigmaY=sigma) if sigma > 0 else rgb
    m3 = mask[:, :, None]
    return (bl.astype(np.float32) * m3 + dep.astype(np.float32) * (1.0 - m3)).astype(np.uint8)


# ---------- 编码 ----------
def encoder(out, W, H, fps, col, enc, au, copy_audio):
    cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', fps,
           *col['标签'], '-color_range', 'pc', '-i', '-']
    if au: cmd += ['-i', au['文件']]
    cmd += ['-map', '0:v']
    if au and copy_audio:
        cmd += ['-map', f'1:a:{au["流"]}', '-c:a', 'copy']
    elif au:
        e = au['起采样'] + au['采样数']
        cmd += ['-map', f'1:a:{au["流"]}', '-af', f'atrim=start_sample={au["起采样"]}:end_sample={e},asetpts=PTS-STARTPTS',
                '-c:a', 'aac', '-b:a', '320k']
    cmd += ['-vf', f'scale=in_range=pc:out_range=tv:out_color_matrix={col["矩阵"]}:flags=accurate_rnd+full_chroma_int,format=yuv420p,'
                   f'setparams={col["setparams"]}:range=tv',
            '-c:v', 'libx264', '-crf', str(enc.get('crf', 16)), '-preset', enc.get('预设', 'medium'), '-pix_fmt', 'yuv420p',
            *col['标签'], '-color_range', 'tv', '-movflags', '+faststart', out]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


# ---------- 任务参数（引擎里先核对） ----------
def job_args(P, override, jid, check_env=True):
    from .export import audio_source, ExportError
    d = P.data
    o = d['原片']; W, H, N, fps = o['宽'], o['高'], o['帧数'], o['帧率']
    saved = (d.get('提升画质') or {}).get('设置')
    s = merged(saved, override)
    if (s.get('人头') or {}).get('来源') == 'Haar': s['人头'] = {**s['人头'], '配置': load_haar(s['人头'].get('配置'))}
    s, der = check(s, W, H, N)
    if s['路线'] != '原片' and check_env:
        st = depth.status()
        if not st['可用']: raise UpscaleError(st['问题'])
    a, b = der['入点'], der['出点']
    try: segs = platforms.seg_plan(a, b + 1, fps, s['平台'], max_sec=s.get('单段秒数'), cuts=s.get('切分点'))
    except ValueError as e: raise UpscaleError(str(e))
    try: au = audio_source(d)
    except ExportError as e: raise UpscaleError(str(e))
    from .boxes import fps_fraction
    F = fps_fraction(fps)
    seg_audio = []
    for sa, sb in segs:
        if au is None: seg_audio.append(None); continue
        t0 = au['基准'] + float(sa / F)
        seg_audio.append({'文件': au['文件'], '流': au['流'], '采样率': au['采样率'], '起': t0,
                          '起采样': round(t0 * au['采样率']), '采样数': round(float((sb - sa) / F) * au['采样率'])})
    whole = a == 0 and b == N - 1 and len(segs) == 1 and au is not None and au['来源'] == '原片'
    col = color_of(o['文件'])
    cdir = os.path.join(P.dir, '缓存', '提升画质')
    key = depth.cache_key(o['文件'], a, b, col['矩阵'])
    warn = []
    whole_head_info = None
    hd = s.get('人头') or {}
    if s['路线'] == '人头模糊' and hd.get('整头'):
        nm, _, obj = str(hd['整头']).strip().partition('#')
        rec = next((x for x in d.get('素材') or [] if x['名字'] == nm), None)
        if rec is None: raise UpscaleError(f'人头.整头：工程里没有叫「{nm}」的素材（有 {[x["名字"] for x in d.get("素材") or []]}；先 asset_build 跟踪整颗头含头发）')
        if rec.get('种类', '遮罩') != '遮罩': raise UpscaleError(f'人头.整头：素材「{nm}」不是遮罩')
        if rec.get('画面', '原片') != '原片': raise UpscaleError(f'人头.整头：素材「{nm}」是在 {rec.get("画面")} 上跟踪的，要原片上的')
        from .assets import obj_index, AssetError
        try: oi = obj_index(rec, obj) if obj else 0
        except AssetError as e: raise UpscaleError(f'人头.整头：{e}')
        if rec['帧数'] not in (N, 1): raise UpscaleError(f'人头.整头：素材「{nm}」{rec["帧数"]} 帧，原片 {N} 帧，对不上（原片换过要重新跟踪）')
        f = P.path(rec['文件'])
        if not os.path.exists(f): raise UpscaleError(f'人头.整头：素材文件不存在 {f}')
        g = float(hd['外扩']) if hd.get('外扩') is not None else WHOLE_GROW
        whole_head_info = {'名字': nm, '对象': oi, '文件': f, '裁切': [int(v) for v in rec['裁切']], '外扩': g * H / 1080.0, '外扩@1080': g}
    if s['路线'] == '人头模糊' and not s.get('自动找脸', True) and not s.get('模糊笔画') and not hd.get('整头'):
        warn.append('已关闭自动识别人头且尚未手涂模糊区：当前出片效果等同于全帧深度')
    bt = s.get('模糊跟踪')
    blur_track_info = None
    if s['路线'] == '人头模糊' and bt and bt.get('文件') and bt.get('指纹') == der['手涂指纹'] and bt.get('方法') == BLUR_TRACK_METHOD:
        bf = P.path(bt['文件'])
        if os.path.exists(bf):
            blur_track_info = {'文件': bf, '裁切': [int(v) for v in bt['裁切']], '方法': bt.get('方法', '光流'), '指纹': bt['指纹']}
    if au is None: warn.append('原片没有音轨，工程里也没设音频：@视频1 是无声的（Seedance 提升画质要声音的话先 audio_set）')
    return {'工程': P.dir, '原片': o['文件'], '宽': W, '高': H, '帧数': N, '帧率': fps, '色彩': col, '设置': s, '派生': der,
            '段': segs, '段音频': seg_audio, '音频直拷': whole, '镜号': d['镜号'], 'job': jid,
            '深度缓存': os.path.join(cdir, f'深度_{key}.npy'),
            '人头缓存': os.path.join(cdir, f'Haar_{key}_{_h(s["人头"].get("配置"))}.json') if (s.get('人头') or {}).get('来源') == 'Haar' else None,
            '关键点缓存': os.path.join(cdir, f'关键点_{depth.cache_key(o["文件"], 0, N - 1, col["矩阵"])}.json'),
            '模糊跟踪': blur_track_info,
            '模糊跟踪输出': os.path.join(cdir, f'模糊跟踪_{jid}.npy'),
            '整头': whole_head_info, '目录': os.path.join(P.dir, '提升画质'), 'outs': [os.path.join(P.dir, '提升画质', f'.tmp_{jid}_{k + 1}.mp4') for k in range(len(segs))],
            '警告': warn}


def plan(P, override=None):
    """不跑，看一眼：设置、实际 σ、范围、分段和平台时长、深度环境、警告。"""
    a = job_args(P, override, 'plan', check_env=False)
    from .boxes import fps_fraction
    F = fps_fraction(a['帧率'])
    return {'设置': a['设置'], '派生': a['派生'],
            '段': [{'段': k + 1, '起帧': sa, '止帧': sb - 1, '帧数': sb - sa, '时长': round(float((sb - sa) / F), 3),
                   '平台时长': platforms.platform_seconds(sb - sa, a['帧率'], a['设置']['平台'])} for k, (sa, sb) in enumerate(a['段'])],
            '规格': platforms.spec_text(a['设置']['平台'], a['设置'].get('单段秒数'), a['设置'].get('切分点')), '音频直拷': a['音频直拷'],
            '深度环境': depth.status(), '深度已缓存': os.path.exists(a['深度缓存']), '警告': a['警告']}


# ---------- 报告用的统计 ----------
def eyes_report(det, a, b, H, fps):
    """睁眼程度（只报数字，不给路线建议）：每个人（Vision 轨迹）每帧两只眼轮廓 高/宽 的平均，给分位数和眨眼次数（< 0.5 × 自己的 90 分位、短于 0.4 秒）。
    11-27 实测分不开：5场05镜（犯困，当时走了全帧深度）中位 0.11–0.15，5场04镜（正常）0.12–0.17，4场02镜（正常）0.18–0.26——
    绝对值受脸的朝向、大小影响比睁眼大，所以路线还是人看片定，这里只当参考。"""
    tracks = face.link([real(f) for f in det[a:b + 1]], H)
    out = []
    short = max(3, round(0.4 * fps))
    for k, t in enumerate(tracks):
        if len(t) < max(12, 0.2 * (b - a + 1)): continue
        ns = np.array([x[0] for x in t])
        ov = np.array([np.mean([v for v in x[1][5:7] if v > 0] or [np.nan]) for x in t])
        ok = ~np.isnan(ov)
        if ok.sum() < 12: continue
        ref = np.percentile(ov[ok], 90)
        runs = []
        for i in np.nonzero(ok & (ov < 0.5 * ref))[0]:
            f = int(ns[i]) + a
            if runs and runs[-1][1] == f - 1: runs[-1][1] = f
            else: runs.append([f, f])
        out.append({'人': k + 1, '帧': [int(ns[0]) + a, int(ns[-1]) + a],
                    '睁眼分位(5/50/90)': [round(float(np.percentile(ov[ok], z)), 3) for z in (5, 50, 90)],
                    '眨眼次数': sum(1 for r in runs if r[1] - r[0] + 1 < short),
                    '长闭眼段': [r for r in runs if r[1] - r[0] + 1 >= short]})
    return {'每个人': out, '说明': '只作参考：Vision 睁眼度分不开犯困和正常（4/5场实测重叠），走人头模糊还是全帧深度由人看片定'}


def coverage(det_f, mask):
    """这一帧 Vision 找到的脸被遮罩（≥ 0.5）盖住的比例：[(比例, 置信度), ...]。"""
    H, W = mask.shape
    out = []
    for x, y, w, h, c, *_ in real(det_f):
        x0, y0 = max(0, int(x)), max(0, int(y)); x1, y1 = min(W, int(math.ceil(x + w))), min(H, int(math.ceil(y + h)))
        if x1 <= x0 or y1 <= y0: continue
        out.append(float((mask[y0:y1, x0:x1] >= 0.5).mean()))
    return out


# ---------- 跑 ----------
def run(a, progress=None, say=print):
    t0 = time.time()
    s, der = a['设置'], a['派生']
    W, H, fps, col = a['宽'], a['高'], a['帧率'], a['色彩']
    A, B, n = der['入点'], der['出点'], der['帧数']
    route = s['路线']
    say(f'提升画质：{route}，帧 {A}–{B}（{n} 帧），{der["档位说明"]}，羽化 σ {der["羽化σ"]:.2f}，{len(a["段"])} 段')
    total = n * 4
    tick = lambda base: (lambda k, m: progress and progress(base + int(k * n / max(m, 1)), total))
    os.makedirs(a['目录'], exist_ok=True)

    # 1. 人脸关键点（Vision，整条，缓存）：覆盖检查、睁眼、Vision 人头（若路线=原片，或已显式关闭自动找脸则跳过）
    auto_face = s.get('自动找脸', True)
    if route != '原片' and (route != '人头模糊' or auto_face):
        det = eyes_detect(a['原片'], W, H, a['帧数'], col['矩阵'], a['关键点缓存'], tick(0), say)
    else:
        det = [[] for _ in range(a['帧数'])]

    # 2. 深度（缓存）+ Haar 人头（同一遍解码，都在深度环境里跑）
    tracks, head_info = [], []
    hd = s.get('人头') or {}
    use_haar = route == '人头模糊' and hd.get('来源') == 'Haar'
    need_depth = route != '原片' and not os.path.exists(a['深度缓存'])
    need_haar = use_haar and not os.path.exists(a['人头缓存'])
    if need_depth or need_haar:
        depth.infer(frames_u8(a['原片'], W, H, A, n, col['矩阵']), W, H, n, a['深度缓存'],
                    os.path.join(os.path.dirname(a['深度缓存']), 'job'), tick(n), say,
                    haar=hd['配置'] if need_haar else None, haar_out=a['人头缓存'], do_depth=need_depth)
    say(f'深度：{"新算" if need_depth else "用缓存"}' + (f'，Haar：{"新算" if need_haar else "用缓存"}' if use_haar else '') + f'，到这里 {time.time() - t0:.0f} 秒')
    if route == '人头模糊':
        if not s.get('自动找脸', True):
            tracks, head_info = [], []
            say('人头：已关闭自动找脸（仅使用手涂模糊区 / 整头遮罩）')
        elif use_haar: tracks, head_info = haar_tracks(a['人头缓存'], n)
        else: tracks, head_info = vision_tracks(det, A, B, W, H, a['帧数'], hd.get('人'), hd.get('椭圆'))
        if a.get('整头'): say(f'人头：并上整头遮罩「{a["整头"]["名字"]}」，外扩 {a["整头"]["外扩"]:.1f} 像素')
        if s.get('模糊笔画'): say(f'手涂模糊区：{len(s["模糊笔画"])} 笔')
        if head_info: say('人头：' + '；'.join(f'{x.get("名字", x.get("编号"))} {x.get("检测到", x.get("检测帧数"))} 帧' for x in head_info))

    # 3. 归一化曲线
    raw = up = None
    if route != '原片':
        raw = np.load(a['深度缓存'], mmap_mode='r')
        if raw.shape[0] != n: raise UpscaleError(f'深度缓存 {raw.shape[0]} 帧，要 {n} 帧：删掉 {a["深度缓存"]} 重跑')
        up = depth.Upsampler(raw.shape[1], raw.shape[2], H, W)
        lo_s, hi_s, lo, hi = depth_norm_curves(raw, up, s['深度'])
        cap = float(s['深度']['上限'])

    # 4. 合成 + 编码（同一帧送进它所在的每一段）
    encs = [encoder(o, W, H, fps, col, s['编码'], au, a['音频直拷']) for o, au in zip(a['outs'], a['段音频'])]
    grid_idx = sorted({int(round(i)) for i in np.linspace(0, n - 1, GRID_N)})
    grid, means, dif, cov_all, leak = {}, [], [], [], []
    wh = a.get('整头') if route == '人头模糊' else None
    wh_arr = np.load(wh['文件'], mmap_mode='r') if wh else None
    wh_empty, wh_cov, wh_add = [], [], []
    strokes = (s.get('模糊笔画') or []) if route == '人头模糊' else []
    bt_info = a.get('模糊跟踪') if route == '人头模糊' else None
    bt_arr = None
    bt_crop = None
    if route == '人头模糊' and strokes:
        if bt_info and os.path.exists(bt_info['文件']):
            bt_arr = np.load(bt_info['文件'], mmap_mode='r')
            bt_crop = bt_info['裁切']
            say(f'手涂模糊区：使用已跟踪逐帧遮罩（{bt_info.get("方法", "光流")}）')
        elif s.get('自动跟踪手涂', True):
            say('手涂模糊区尚未单独跟踪：自动启动逐帧跟踪以跟随画面运动…')
            tr_res = track_blur({
                '工程': a['工程'], '原片': a['原片'], '宽': W, '高': H, '帧数': a['帧数'], '帧率': fps,
                '色彩': col, '笔画': strokes, '输出': a['模糊跟踪输出'], '入点': a['派生']['入点'], 'job': a['job']
            }, progress=None, say=say)
            bt_arr = np.load(tr_res['文件'], mmap_mode='r')
            bt_crop = tr_res['裁切']
    static_blur = None
    ranged_strokes = []
    if strokes and bt_arr is None:
        from . import handmask as hm
        st_whole = [st for st in strokes if not st.get('范围')]
        ranged_strokes = [st for st in strokes if st.get('范围')]
        if st_whole:
            static_blur = (hm.draw(np.zeros((H, W), np.uint8), st_whole, [0, 0, W, H]) > 0).astype(np.float32)
    prev = None
    for i, im in enumerate(frames_u8(a['原片'], W, H, A, n, col['矩阵'])):
        if route == '原片':
            comp, mask, dg = im, None, None
        else:
            dg = depth_u8(up(raw[i]), lo_s[i], hi_s[i], cap)
            paint_ex = static_blur
            if bt_arr is not None:
                fi = min(A + i, bt_arr.shape[0] - 1)
                cx, cy, cw, ch = bt_crop
                m_u8 = np.asarray(bt_arr[fi, 0])
                if m_u8.shape != (ch, cw):
                    m_u8 = cv2.resize(m_u8, (cw, ch), interpolation=cv2.INTER_LINEAR)
                paint_ex = np.zeros((H, W), np.float32)
                paint_ex[cy:cy + ch, cx:cx + cw] = (m_u8 >= 128).astype(np.float32)
            elif ranged_strokes:
                from . import handmask as hm
                active_st = [st for st in ranged_strokes if st['范围'][0] <= A + i <= st['范围'][1]]
                if active_st:
                    base_u8 = (static_blur * 255).astype(np.uint8) if static_blur is not None else np.zeros((H, W), np.uint8)
                    paint_ex = (hm.draw(base_u8, active_st, [0, 0, W, H]) > 0).astype(np.float32)
            if wh:
                ex, core = whole_head(wh, wh_arr, A + i, W, H)
                if ex is None: wh_empty.append(A + i)
                comb_ex = ex if paint_ex is None else (paint_ex if ex is None else np.maximum(ex, paint_ex))
                mask = head_mask(tracks, i, W, H, der['羽化σ'], comb_ex)
                if core is not None:
                    wh_cov.append(float((mask[core] >= 0.5).mean()))
                    wh_add.append(int(((mask >= 0.5) & (head_mask(tracks, i, W, H, der['羽化σ']) < 0.5)).sum()) if i % 10 == 0 else None)
            else:
                mask = head_mask(tracks, i, W, H, der['羽化σ'], paint_ex) if route == '人头模糊' else None
            comp = composite(im, dg, mask, der['模糊σ'])
            far = dg if mask is None else dg[mask < 0.01]
            means.append(float(far.mean()) if far.size else float('nan'))
            q = dg[::4, ::4].astype(np.int16)
            if prev is not None: dif.append(float(np.abs(q - prev).mean()))
            prev = q
        if route == '人头模糊' and auto_face:
            cv_ = coverage(det[A + i] if A + i < len(det) else [], mask)
            cov_all += cv_
            if any(c < 0.6 for c in cv_): leak.append(A + i)
        buf = np.ascontiguousarray(comp).tobytes()
        for (sa, sb), e in zip(a['段'], encs):
            if sa <= A + i < sb: e.stdin.write(buf)
        if i in grid_idx:
            v = cv2.cvtColor(comp, cv2.COLOR_RGB2BGR)
            cv2.putText(v, f'f{A + i} ({(A + i) / float(_fps(fps)):.1f}s)', (30, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 255, 255), 4)
            grid[i] = v
        if progress and i % 6 == 0: progress(2 * n + i * 2, total)
    for e, o in zip(encs, a['outs']):
        e.stdin.close()
        if e.wait(): raise UpscaleError(f'编码失败（ffmpeg 退出码 {e.returncode}）：{o}')

    # 5. 验收图 + 报告
    gpath = os.path.join(a['目录'], f'.tmp_{a["job"]}_6帧验收.jpg')
    th = int(round(TILE_W * H / float(W)))
    tiles = [cv2.resize(grid[k], (TILE_W, th)) for k in sorted(grid)]
    while len(tiles) < GRID_N: tiles.append(np.zeros_like(tiles[0]))
    plat.imwrite(gpath, np.vstack([np.hstack(tiles[:3]), np.hstack(tiles[3:6])]), [cv2.IMWRITE_JPEG_QUALITY, 92])
    rep = {'路线': route, '范围': [A, B], '帧数': n, '模糊σ': der['模糊σ'], '羽化σ': der['羽化σ'], '档位说明': der['档位说明'],
           '平台': platforms.name_of(s['平台']),
           '段': [{'段': k + 1, '起帧': sa, '止帧': sb - 1, '平台时长': platforms.platform_seconds(sb - sa, fps, s['平台'])}
                 for k, (sa, sb) in enumerate(a['段'])],
           '音频': '原片音轨直拷' if a['音频直拷'] else ('截取重编 AAC 320k' if a['段音频'][0] else '无声'),
           '深度模型': f'{depth.MODEL_ID}@{depth.REVISION[:8]}（{depth.LICENSE}）' if route != '原片' else None,
           '睁眼': eyes_report(det, A, B, H, float(_fps(fps)))}
    if route != '原片':
        m = np.array(means); jumps = np.abs(np.diff(m[~np.isnan(m)])) if len(m) > 1 else np.zeros(1)
        rep['深度'] = {'低分位原始范围': [round(float(lo.min()), 4), round(float(lo.max()), 4)],
                      '高分位原始范围': [round(float(hi.min()), 4), round(float(hi.max()), 4)],
                      '深度区平均亮度逐帧跳变最大': round(float(jumps.max()), 3) if jumps.size else 0,
                      '深度区平均亮度逐帧跳变99分位': round(float(np.percentile(jumps, 99)), 3) if jumps.size else 0,
                      '逐帧差中位': round(float(np.median(dif)), 3) if dif else 0,
                      '说明': '跳变 = 深度区（人头外）平均灰度相邻两帧差（0–255）；> 3 一般能看出闪'}
    if route == '人头模糊':
        c = np.array(cov_all) if cov_all else np.zeros(0)
        rep['人头'] = {'来源': '手涂模糊区' if not auto_face else hd.get('来源', 'Vision'), '自动找脸': bool(auto_face), '每个': head_info,
                      'Vision 找到的脸': int(c.size), '脸被盖住比例中位': round(float(np.median(c)), 3) if c.size else None,
                      '脸被盖住比例最低': round(float(c.min()), 3) if c.size else None,
                      '漏脸帧数': len(leak), '漏脸帧': leak[:60],
                      '说明': '已关闭自动找脸（按手涂区域或整头遮罩保护）' if not auto_face else '漏脸 = 这一帧 Vision 找到的脸（置信度 ≥ 0.5）有一张被模糊盖住不到 60%'}
        if wh:
            ad = [v for v in wh_add if v is not None]
            rep['人头']['整头'] = {'素材': wh['名字'], '外扩@1080': wh['外扩@1080'], '外扩像素': round(wh['外扩'], 2),
                                 '空帧数': len(wh_empty), '空帧': wh_empty[:60],
                                 '整头被盖住比例中位': round(float(np.median(wh_cov)), 4) if wh_cov else None,
                                 '整头被盖住比例最低': round(float(min(wh_cov)), 4) if wh_cov else None,
                                 '比椭圆多盖的像素每帧中位': int(np.median(ad)) if ad else 0,
                                 '说明': '整头被盖住 = SAM 整头遮罩（外扩前）里模糊 ≥ 0.5 的比例；多盖 = 只有椭圆时深度占主、并上整头后变成模糊占主的像素（每 10 帧量一帧）'}
    rep['用时'] = round(time.time() - t0, 1)
    rep['警告'] = list(a['警告'])
    if route == '人头模糊' and rep['人头']['漏脸帧数']: rep['警告'].append(f'有 {rep["人头"]["漏脸帧数"]} 帧漏脸（见 漏脸帧），先看 6 帧验收图和这些帧')
    if wh and wh_empty: rep['警告'].append(f'整头遮罩有 {len(wh_empty)} 帧是空的（只用了椭圆），见 人头.整头.空帧')
    say(f'完成：{rep["用时"]} 秒')
    return {'段': [{'文件': o} for o in a['outs']], '验收图': gpath, '报告': rep}


def _h(obj):
    import hashlib
    c = {k: v for k, v in (obj or {}).items() if k != '来源文件'}
    return hashlib.sha1(json.dumps(c, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]


def _fps(fps):
    from .boxes import fps_fraction
    return fps_fraction(fps)


# ---------- 手涂模糊保护区逐帧跟踪（特征点跟踪，保持手涂形状，纯 OpenCV / Apache-2.0） ----------
# 做法：手涂区按连通块分开，每块在关键帧上找一组特征点（CLAHE 提暗部纹理），逐帧 LK 光流 + 前后向校验剔除坏点，
# 每一帧都从「关键帧上的点 → 这一帧的点」直接求相似变换（平移 + 旋转 + 等比缩放），再把关键帧上的手涂形状变换过去。
# 不像逐帧累乘变换、逐帧二值化那样越跟越偏；点掉了一半就在当前位置补点（反算回关键帧坐标）。
# 不用 SAM 2：SAM 2 会把手涂区「吸」到它认为的物体边缘上（整张脸、整个头），手涂的眼睛/嘴巴这种局部形状保不住。
TRACK_MAX_SIDE = 1280          # 跟踪用的画面长边（超过就缩小，省内存、提速）
ANCHOR_TO_KEY = True
BLUR_TRACK_METHOD = '特征点跟踪'   # 跟踪结果记的方法名；老算法（光流跟踪 / SAM）跟出来的结果算过期，要重跟
_LK = dict(winSize=(21, 21), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))


def _blur_strokes_by_frame(strokes, N, default_frame=0):
    """手涂笔画按所在帧分组（老工程的笔画没记帧号的，算在入点那一帧）。"""
    by_frame = {}
    for st in strokes:
        fi = st.get('帧')
        fi = default_frame if fi is None else int(fi)
        fi = min(max(0, fi), max(0, N - 1))
        by_frame.setdefault(fi, []).append(st)
    if not any(st.get('点') for sts in by_frame.values() for st in sts):
        raise UpscaleError('手涂模糊区是空的，请先用画笔涂出要模糊的区域')
    return dict(sorted(by_frame.items()))


def _track_gray(rgb, sw, sh):
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if g.shape[1] != sw or g.shape[0] != sh:
        g = cv2.resize(g, (sw, sh), interpolation=cv2.INTER_AREA)
    return cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(g)


def _blur_components(mask):
    """手涂区拆成连通块（相隔 3 像素以内的笔画算一块），每块单独跟：眼睛和嘴巴在低头、转头时动得不一样。"""
    m = (mask >= 128).astype(np.uint8)
    joined = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    n, lab = cv2.connectedComponents(joined)
    return [(((lab == i) & (m > 0)).astype(np.uint8) * 255) for i in range(1, n)]


def _features(g, region, min_dist):
    p = cv2.goodFeaturesToTrack(g, maxCorners=500, qualityLevel=0.001, minDistance=min_dist, mask=region, blockSize=5)
    return np.zeros((0, 2), np.float32) if p is None else p.reshape(-1, 2).astype(np.float32)


def _track_component(G, k, comp, step, stop):
    """一块手涂区从第 k 帧往 step 方向跟到 stop（含）。返回 {帧: 关键帧→这一帧 的 2×3 相似变换}。"""
    h, w = comp.shape
    size = math.sqrt(max(1, int((comp > 0).sum())))
    r = max(3, int(0.25 * size))                       # 特征点可以取在手涂区外面一圈（同一块皮肤），点更多更稳
    S = cv2.dilate(comp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
    md = max(2, int(size / 18))
    P0 = _features(G[k], S, md)                         # 关键帧上的位置
    K0 = P0.copy()                                      # 关键帧上的原始点（回锚用，不会被剔掉）
    yy, xx = np.nonzero(comp)
    xs0, xs1, ys0, ys1 = float(xx.min()), float(xx.max()), float(yy.min()), float(yy.max())
    cur = P0.copy()
    M = np.eye(2, 3, dtype=np.float32)
    out = {k: M.copy()}
    n0 = max(len(P0), 1)
    prevM, vel, lost, max_coast = M.copy(), np.zeros(2, np.float32), 0, 24
    i = k
    while i != stop:
        j = i + step
        if len(cur) >= 3:
            nx, st, _ = cv2.calcOpticalFlowPyrLK(G[i], G[j], cur.reshape(-1, 1, 2), None, **_LK)
            bk, st2, _ = cv2.calcOpticalFlowPyrLK(G[j], G[i], nx, None, **_LK)
            ok = (st.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm(bk.reshape(-1, 2) - cur, axis=1) < 1.0)
            P0, cur = P0[ok], nx.reshape(-1, 2)[ok]
        solved = False
        if len(P0) >= 4:
            Mn, inl = cv2.estimateAffinePartial2D(P0, cur, method=cv2.RANSAC, ransacReprojThreshold=max(1.5, size / 40),
                                                  maxIters=2000, confidence=0.995)
            if Mn is not None and inl is not None and int(inl.sum()) >= 4:
                keep = inl.ravel() == 1
                P0, cur = P0[keep], cur[keep]
                if 0.3 < math.hypot(float(Mn[0, 0]), float(Mn[1, 0])) < 3.0:   # 相对关键帧的缩放（推拉镜头可以很大）
                    M = Mn.astype(np.float32); solved = True
        if solved and len(P0) >= 8:
            vel = M[:, 2] - prevM[:, 2]; lost = 0
        else:                                           # 点几乎全丢了（被挡住）：按之前的速度往前推最多 1 秒，等目标露出来
            lost += 1
            if lost <= max_coast:
                M = M.copy(); M[:, 2] += vel
        prevM = M.copy()
        # 回锚：关键帧上的原始点按现在的变换投过去，直接和关键帧画面比对（LK 以预测位置为初值）再求一次变换，消掉一路累积的漂移。
        # 画面变化太大（转头、被挡）时对不上的点会被剔掉；剩得太少或和逐帧结果差太多就不用。
        if ANCHOR_TO_KEY and len(K0) >= 8:
            pred = (K0 @ M[:, :2].T + M[:, 2]).astype(np.float32)
            inside = (pred[:, 0] >= 0) & (pred[:, 0] < w) & (pred[:, 1] >= 0) & (pred[:, 1] < h)
            if inside.sum() >= 8:
                kk, pp = K0[inside], pred[inside]
                ref, st3, _ = cv2.calcOpticalFlowPyrLK(G[k], G[j], kk.reshape(-1, 1, 2), pp.reshape(-1, 1, 2).copy(),
                                                       winSize=(21, 21), maxLevel=2, flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
                                                       criteria=_LK['criteria'])
                ref = ref.reshape(-1, 2)
                good = (st3.ravel() == 1) & (np.linalg.norm(ref - pp, axis=1) < max(2.0, size / 25))
                if good.sum() >= max(8, 0.3 * inside.sum()):
                    Ma, ia = cv2.estimateAffinePartial2D(kk[good], ref[good], method=cv2.RANSAC, ransacReprojThreshold=1.5)
                    if Ma is not None and ia is not None and int(ia.sum()) >= 8:
                        corners = np.array([[xs0, ys0], [xs1, ys0], [xs0, ys1], [xs1, ys1]], np.float32)
                        dev = np.abs((corners @ Ma[:, :2].T + Ma[:, 2]) - (corners @ M[:, :2].T + M[:, 2])).max()
                        if dev < max(3.0, size / 12):
                            M = Ma.astype(np.float32)
        # 点不够了（被挡、出画、转头）就在这一帧的位置补点
        if len(P0) < max(12, 0.5 * n0):
            new = _features(G[j], cv2.warpAffine(S, M, (w, h), flags=cv2.INTER_NEAREST), md)
            if len(new) and len(cur):
                dist = np.min(np.linalg.norm(new[:, None] - cur[None], axis=2), axis=1)
                new = new[dist > md]
            if len(new):
                Mi = cv2.invertAffineTransform(M)
                back = (new @ Mi[:, :2].T + Mi[:, 2]).astype(np.float32)
                # 新点反算回关键帧，在关键帧画面上核一下是不是同一处（挡在前面的东西、背景对不上，不要）
                chk, st4, _ = cv2.calcOpticalFlowPyrLK(G[j], G[k], new.reshape(-1, 1, 2), back.reshape(-1, 1, 2).copy(),
                                                       winSize=(21, 21), maxLevel=2, flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
                                                       criteria=_LK['criteria'])
                ok = (st4.ravel() == 1) & (np.linalg.norm(chk.reshape(-1, 2) - back, axis=1) < max(2.0, size / 25))
                new, back = new[ok], back[ok]
            if len(new):
                P0 = np.vstack([P0, back])
                cur = np.vstack([cur, new])
                n0 = max(n0 * 0.9, len(P0))
        out[j] = M.copy()
        i = j
    return out


def _propagate_mask(G, k, mask, step, stop):
    """第 k 帧的遮罩（跟踪尺寸）往 step 方向跟到 stop（含）→ {帧: uint8 遮罩}。"""
    h, w = mask.shape
    res = {}
    for comp in _blur_components(mask):
        for fi, M in _track_component(G, k, comp, step, stop).items():
            m = cv2.warpAffine(comp, M, (w, h), flags=cv2.INTER_LINEAR)
            res[fi] = m if fi not in res else np.maximum(res[fi], m)
    if not res:
        z = np.zeros_like(mask)
        rng = range(k, stop + step, step)
        res = {fi: z for fi in rng}
    return res


def _optical_flow_track_blur(orig, W, H, N, matrix, by_frame, out_npy, progress=None, say=print):
    """手涂模糊区逐帧跟踪。by_frame = {帧: [笔画]}：第一个提示帧画的是形状；之后的提示帧是在跟过去的形状上补涂/擦（修正）。
    返回裁切 [x, y, w, h]（全片所有帧遮罩的外接框），遮罩存成 (帧, 1, 高, 宽) uint8。"""
    from . import handmask as hm
    sc = min(1.0, TRACK_MAX_SIDE / max(W, H))
    sw, sh = max(16, int(round(W * sc))), max(16, int(round(H * sc)))
    say(f'手涂模糊区跟踪（特征点）：{W}×{H}（跟踪尺寸 {sw}×{sh}），{N} 帧，提示帧 {list(by_frame)}')
    G = []
    for idx, rgb in enumerate(frames_u8(orig, W, H, 0, N, matrix)):
        G.append(_track_gray(rgb, sw, sh))
        if progress and idx % 8 == 0: progress(idx + 1, N * 2)
    n_real = len(G)
    if n_real == 0: raise UpscaleError('解码原片失败，无法跟踪手涂模糊区')
    keys = [k for k in by_frame if k < n_real] or [0]
    if keys == [0] and 0 not in by_frame:
        by_frame = {0: [st for sts in by_frame.values() for st in sts]}

    def draw_small(base_small, sts):
        full = cv2.resize(base_small, (W, H), interpolation=cv2.INTER_LINEAR) if base_small is not None else np.zeros((H, W), np.uint8)
        full = hm.draw(np.where(full >= 128, 255, 0).astype(np.uint8), sts, [0, 0, W, H])
        return cv2.resize(full, (sw, sh), interpolation=cv2.INTER_AREA)

    kmask = {keys[0]: draw_small(None, by_frame[keys[0]])}
    if not (kmask[keys[0]] >= 128).any(): raise UpscaleError(f'第 {keys[0]} 帧的手涂模糊区是空的（擦光了），请重新画')
    spans = {}
    for ka, kb in zip(keys, keys[1:]):                  # 跟到下一个提示帧，在跟过去的形状上应用那一帧的补涂/擦
        fw = _propagate_mask(G, ka, kmask[ka], 1, kb)
        kmask[kb] = draw_small(fw[kb], by_frame[kb])
        spans[(ka, kb)] = fw
    out = [None] * n_real
    for fi, m in (_propagate_mask(G, keys[0], kmask[keys[0]], -1, 0).items() if keys[0] > 0 else [(0, kmask[0])]):
        out[fi] = m
    for (ka, kb), fw in spans.items():                  # 两个提示帧之间：前一个往后跟、后一个往前跟，按距离交叉过渡
        bk = _propagate_mask(G, kb, kmask[kb], -1, ka)
        span = max(1, kb - ka)
        for fi in range(ka, kb + 1):
            t = (fi - ka) / span
            out[fi] = (fw[fi].astype(np.float32) * (1 - t) + bk[fi].astype(np.float32) * t).astype(np.uint8)
    out[keys[-1]] = kmask[keys[-1]]
    if keys[-1] < n_real - 1:
        for fi, m in _propagate_mask(G, keys[-1], kmask[keys[-1]], 1, n_real - 1).items():
            out[fi] = m
    if progress: progress(int(N * 1.6), N * 2)
    # 放回原片尺寸，取所有帧的外接框作裁切（不用事先猜人会走多远）
    ys0, ys1, xs0, xs1 = sh, 0, sw, 0
    for m in out:
        if m is None: continue
        yy, xx = np.nonzero(m >= 128)
        if len(yy):
            ys0, ys1, xs0, xs1 = min(ys0, yy.min()), max(ys1, yy.max()), min(xs0, xx.min()), max(xs1, xx.max())
    if ys1 < ys0:
        crop = [0, 0, 2, 2]
    else:
        pad = 4
        x0 = max(0, int(math.floor(xs0 / sc)) - pad) // 2 * 2; y0 = max(0, int(math.floor(ys0 / sc)) - pad) // 2 * 2
        x1 = min(W, -(-(int(math.ceil((xs1 + 1) / sc)) + pad) // 2) * 2); y1 = min(H, -(-(int(math.ceil((ys1 + 1) / sc)) + pad) // 2) * 2)
        crop = [x0, y0, max(2, x1 - x0), max(2, y1 - y0)]
    cx, cy, cw, ch = crop
    os.makedirs(os.path.dirname(out_npy), exist_ok=True)
    arr = np.lib.format.open_memmap(out_npy + '.tmp.npy', mode='w+', dtype=np.uint8, shape=(n_real, 1, ch, cw))
    for fi, m in enumerate(out):
        if m is None: continue
        full = cv2.resize(m, (W, H), interpolation=cv2.INTER_LINEAR) if (sw, sh) != (W, H) else m
        arr[fi, 0] = np.where(full[cy:cy + ch, cx:cx + cw] >= 128, 255, 0).astype(np.uint8)
    arr.flush(); del arr
    os.replace(out_npy + '.tmp.npy', out_npy)
    if progress: progress(N * 2, N * 2)
    return crop


def blur_track_job_args(P, jid, model=None):
    """转深度「手涂模糊区」逐帧跟踪任务参数。"""
    d = P.data
    o = d['原片']; W, H, N, fps = o['宽'], o['高'], o['帧数'], o['帧率']
    saved = (d.get('提升画质') or {}).get('设置')
    s = merged(saved)
    s, der = check(s, W, H, N)
    strokes = s.get('模糊笔画') or []
    if not strokes:
        raise UpscaleError('还没有手涂模糊区：请先在画面上用画笔涂出要模糊的区域')
    cdir = os.path.join(P.dir, '缓存', '提升画质')
    os.makedirs(cdir, exist_ok=True)
    return {
        '工程': P.dir, '原片': o['文件'], '宽': W, '高': H, '帧数': N, '帧率': fps,
        '色彩': color_of(o['文件']), '笔画': strokes, '指纹': der['手涂指纹'],
        '入点': der['入点'], 'job': jid,
        '输出': os.path.join(cdir, f'模糊跟踪_{jid}.npy'),
    }


def track_blur(a, progress=None, say=print):
    """执行转深度手涂模糊区逐帧跟踪（特征点跟踪，保持手涂形状）。"""
    t0 = time.time()
    W, H, N = a['宽'], a['高'], a['帧数']
    strokes = a['笔画']
    fp = a.get('指纹') or blur_strokes_hash(strokes)
    by_frame = _blur_strokes_by_frame(strokes, N, default_frame=a.get('入点', 0))
    out_npy = a['输出']
    crop = _optical_flow_track_blur(a['原片'], W, H, N, a['色彩']['矩阵'], by_frame, out_npy, progress=progress, say=say)
    dt = round(time.time() - t0, 1)
    method = BLUR_TRACK_METHOD
    say(f'手涂模糊区跟踪完成（{method}，用时 {dt} 秒）')
    return {'文件': out_npy, '裁切': crop, '帧数': N, '方法': method, '指纹': fp,
            '提示帧': sorted(by_frame), '用时': dt}


def blur_mask_png(P, n):
    """界面实时预览第 n 帧的转深度手涂模糊跟踪遮罩（8 位灰度 PNG + 裁切 [x, y, w, h]）。"""
    d = P.data
    s = (d.get('提升画质') or {}).get('设置') or {}
    bt = s.get('模糊跟踪')
    if not bt or not bt.get('文件'):
        raise UpscaleError('尚未跟踪手涂模糊区')
    f = P.path(bt['文件'])
    if not os.path.exists(f):
        raise UpscaleError('模糊跟踪遮罩文件不存在，请重新跟踪')
    arr = np.load(f, mmap_mode='r')
    idx = min(max(0, int(n)), arr.shape[0] - 1)
    m = np.asarray(arr[idx, 0], np.uint8)
    ok, buf = cv2.imencode('.png', m, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise UpscaleError('编码遮罩预览图失败')
    return buf.tobytes(), [int(v) for v in bt['裁切']]
