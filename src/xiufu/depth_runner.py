"""深度推理（用深度环境的 Python 跑：python -I depth_runner.py 任务.json；不导入 xiufu）。

照搬 11-25 第4场02镜 gen_small_depth_02.py 的推理部分：Depth-Anything-V2-Small-hf，MPS（没有就 CPU），每批 8 帧，
AutoImageProcessor（RGB PIL 图）→ predicted_depth。结果按模型输出尺寸原样存（float32，不放大；放大在引擎里按 torch bicubic 的公式做）。
Haar 人头（可选）：旧 tracks.json 配置，逐行照搬旧脚本的检测（引擎环境的 OpenCV 5 没有 CascadeClassifier，这里是 4.13，和 11-25 同版本）；
每帧每个头 [cx, cy, rx, ry] 或 null，存 haar输出（.json），插值和平滑在引擎里做。
任务.json：{"深度": true, "模型目录": 本机快照目录, "权重sha256": ..., "宽", "高", "帧数", "批": 8, "输出": .npy, "haar": 配置或 null, "haar输出": .json}
stdin：帧数 × 高 × 宽 × 3 的 RGB 字节（uint8）。stdout：一行一个 @progress {"done","total"}，最后 @shape [帧, 高, 宽]（只做 Haar 时 @shape null）。
"""
import hashlib, json, os, sys
os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
os.environ.setdefault('PYTORCH_ENABLE_MPS_FALLBACK', '1')
import numpy as np


def _cascade(cv2, name):
    """读 OpenCV 自带的 Haar 模型。Windows 上 OpenCV 不认中文路径（环境装在 %LOCALAPPDATA%\\视频修复工具 下），
    按路径读不到时改成 Python 读文字、从内存交给 OpenCV；Mac 按路径读得到，和以前一样。"""
    p = cv2.data.haarcascades + name
    c = cv2.CascadeClassifier(p)
    if c.empty():
        with open(p, encoding='utf-8') as f:
            fs = cv2.FileStorage(f.read(), cv2.FILE_STORAGE_READ | cv2.FILE_STORAGE_MEMORY)
        c = cv2.CascadeClassifier()
        if not c.read(fs.getFirstTopLevelNode()): raise RuntimeError(f'读不了 Haar 模型：{p}')
    return c


class Haar:
    """照搬 gen_small_depth_02.py 的人头检测（只检测，不插值不平滑）。"""
    def __init__(self, cfg, W, n):
        import cv2
        self.cv2, self.W = cv2, W
        self.c_prof = _cascade(cv2, 'haarcascade_profileface.xml')
        self.c_front = _cascade(cv2, 'haarcascade_frontalface_alt2.xml')
        self.heads = [{'cfg': hc, 'p': list(hc['init_xyw']), 'raw': [None] * n} for hc in cfg['heads']]

    def feed(self, i, rgb):
        cv2, W = self.cv2, self.W
        g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        for h in self.heads:
            hc = h['cfg']; px, py, pw = h['p']
            x0, x1, y0, y1, bw_min, bw_max = hc['roi']
            dx_r, dy_r = hc['offset']; rx_r, ry_r = hc['scale']
            dets = hc['detectors']
            cands = []
            if 'front' in dets:
                for (bx, by, bw, bh) in self.c_front.detectMultiScale(g, 1.05, 4, minSize=(bw_min, bw_min)):
                    cands.append((bx + bw / 2, by + bh / 2, bw, bh))
            if 'profL' in dets:
                for (bx, by, bw, bh) in self.c_prof.detectMultiScale(g, 1.05, 4, minSize=(bw_min, bw_min)):
                    cands.append((bx + bw / 2, by + bh / 2, bw, bh))
            if 'profR' in dets:
                gf = cv2.flip(g, 1)
                for (bx, by, bw, bh) in self.c_prof.detectMultiScale(gf, 1.05, 4, minSize=(bw_min, bw_min)):
                    cands.append((W - (bx + bw / 2), by + bh / 2, bw, bh))
            valid = [c for c in cands if x0 <= c[0] <= x1 and y0 <= c[1] <= y1 and bw_min <= c[2] <= bw_max
                     and np.hypot(c[0] - px, c[1] - py) <= hc['max_dist']]
            if valid:
                cx, cy, bw, bh = min(valid, key=lambda c: np.hypot(c[0] - px, c[1] - py))
                h['p'] = [cx, cy, bw]
                h['raw'][i] = [float(cx + dx_r * bw), float(cy + dy_r * bh), float(rx_r * bw), float(ry_r * bh)]


def main(jf):
    a = json.load(open(jf, encoding='utf-8'))
    W, H, N, B = a['宽'], a['高'], a['帧数'], int(a.get('批', 8))
    haar = Haar(a['haar'], W, N) if a.get('haar') else None
    if not a.get('深度', True):          # 只做 Haar（深度有缓存）
        size = W * H * 3
        for i in range(N):
            buf = sys.stdin.buffer.read(size)
            if len(buf) < size: sys.exit(f'帧数据不够：第 {i} 帧')
            haar.feed(i, np.frombuffer(buf, np.uint8).reshape(H, W, 3))
            if i % 12 == 0 or i == N - 1: print('@progress ' + json.dumps({'done': i + 1, 'total': N}), flush=True)
        _haar_out(a, haar)
        print('@shape null', flush=True)
        return
    import torch
    from PIL import Image
    from transformers import AutoImageProcessor, AutoModelForDepthEstimation
    md = a['模型目录']
    h = hashlib.sha256()
    with open(os.path.join(md, 'model.safetensors'), 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''): h.update(b)
    if h.hexdigest() != a['权重sha256']:
        sys.exit(f'模型权重不是锁定的 Depth-Anything-V2-Small（sha256 {h.hexdigest()[:12]}…），拒绝运行')
    dev = torch.device('mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu')   # Windows 有 N 卡用 cuda
    proc = AutoImageProcessor.from_pretrained(md)
    model = AutoModelForDepthEstimation.from_pretrained(md).to(dev)
    model.eval()
    size = W * H * 3
    out = None
    inp = sys.stdin.buffer
    for start in range(0, N, B):
        end = min(N, start + B)
        ims = []
        for _ in range(start, end):
            buf = inp.read(size)
            if len(buf) < size: sys.exit(f'帧数据不够：第 {start + len(ims)} 帧只收到 {len(buf)} 字节')
            arr = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            if haar: haar.feed(start + len(ims), arr)
            ims.append(Image.fromarray(arr))
        x = proc(images=ims, return_tensors='pt').to(dev)
        with torch.no_grad():
            pred = model(**x).predicted_depth.float().cpu().numpy()
        if out is None:
            out = np.lib.format.open_memmap(a['输出'] + '.tmp.npy', mode='w+', dtype=np.float32, shape=(N,) + pred.shape[1:])
        out[start:end] = pred
        print('@progress ' + json.dumps({'done': end, 'total': N}), flush=True)
    out.flush(); shape = list(out.shape); del out
    os.replace(a['输出'] + '.tmp.npy', a['输出'])
    if haar: _haar_out(a, haar)
    print('@shape ' + json.dumps(shape), flush=True)


def _haar_out(a, haar):
    with open(a['haar输出'], 'w', encoding='utf-8') as f:
        json.dump([{'名字': h['cfg']['name'], 'raw': h['raw']} for h in haar.heads], f)


if __name__ == '__main__':
    main(sys.argv[1])
