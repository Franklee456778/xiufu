"""两段补丁慢衔接（第4镜 V4 转正，用户 2026-10-21 定：多段补丁不用叠化，用这个）。

两段是不同次生成的：同一帧上头的大小、位置、亮度都不一样，叠化、几帧的光流平滑剪辑（达芬奇 Smooth Cut）都看得出（第4镜 V2、V3）。
做法（照搬 第4镜/修复工程/工序/两段慢衔接.py，那份又是照搬 预处理/slowcut.py）：
- 接点：两段对齐后最像的那一帧（中心）；
- 纹理：以中心为中心「纹理帧」帧内从前一段换成后一段（余弦权重）；
- 形状：以中心为中心「形状帧」帧内两段都变形到中间形状，形状权重 g 从 0 慢慢到 1（同一原片帧上两段间的双向 DIS 光流，
  Super SloMo 中间流近似）；给了「嘴」就嘴部不变形，只跟头部整体（「头」区域稠密光流 + RANSAC 的相似变换）走；光流和颜色场都做 5 帧平均；
- 颜色：同样在形状窗口里慢慢过渡：两段对齐后的低频色差（差小于 10 色阶、避开嘴和眼，归一化低通 σ=10）。
和试验工序的区别：嘴、眼、头可以不给（不是脸的镜头：整块一起变形）；画布不给 = 替换区的外接框；两段各自先按补丁的调色、清晰度处理好再衔接。
"""
import numpy as np, cv2

LUMA = np.float32([.2126, .7152, .0722])


class Joiner:
    def __init__(self, canvas, mouth=None, eye=None, head=None, head_c=None):
        """canvas = [x, y, 宽, 高]（原片坐标）；mouth / eye = [中心 x, 中心 y, 半宽, 半高]；head = [x0, y0, x1, y1]；head_c = [x, y]。"""
        self.x, self.y, self.w, self.h = canvas
        self.mouth, self.eye, self.head, self.head_c = mouth, eye, head, head_c
        self.yy, self.xx = np.mgrid[0:self.h, 0:self.w].astype(np.float32)
        d = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        d.setFinestScale(0); d.setPatchSize(8); d.setGradientDescentIterations(25); d.setVariationalRefinementIterations(10)
        self.dis = d

    def g8(self, x): return np.clip((x @ LUMA) * 255, 0, 255).astype(np.uint8)
    def flow(self, a, b): return self.dis.calc(self.g8(a), self.g8(b), None)

    def warp(self, img, F):
        F = F.astype(np.float32)
        return cv2.remap(img, self.xx + F[..., 0], self.yy + F[..., 1], cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    def soft_ellipse(self, e, fe=0.35):
        if e is None: return np.zeros((self.h, self.w), np.float32)
        cx, cy, rx, ry = e[0] - self.x, e[1] - self.y, e[2], e[3]
        r = np.sqrt(((self.xx - cx) / rx) ** 2 + ((self.yy - cy) / ry) ** 2); t = np.clip((1 - r) / fe, 0, 1)
        return (0.5 - 0.5 * np.cos(np.pi * t)).astype(np.float32)

    def est(self, a, b):
        hx0, hy0, hx1, hy1 = self.head
        HEAD = (slice(hy0 - self.y, hy1 - self.y), slice(hx0 - self.x, hx1 - self.x))
        F = self.flow(a, b); ys, xs = np.mgrid[HEAD]; f = F[HEAD]
        src = np.ascontiguousarray(np.stack([xs.ravel(), ys.ravel()], 1)[::7].astype(np.float32)); dst = np.ascontiguousarray(src + f.reshape(-1, 2)[::7])
        M, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=1.5)
        return M

    def rigid_flow(self, M):
        xx, yy = self.xx, self.yy
        return np.stack([M[0, 0] * xx + M[0, 1] * yy + M[0, 2] - xx, M[1, 0] * xx + M[1, 1] * yy + M[1, 2] - yy], -1).astype(np.float32)

    def run(self, A, B, C, T, W):
        """A、B = {原片帧号: 画布大小的画面}（第 C-W//2-2 帧到第 C-W//2+W+1 帧）；返回 {帧号: 衔接后的画面}，帧号 = 形状窗口里的每一帧。"""
        w0 = C - W // 2; w1 = w0 + W; t0 = C - T // 2; t1 = t0 + T
        MOUTH = self.soft_ellipse(self.mouth)[..., None]
        EXCL = np.maximum(self.soft_ellipse(None if self.mouth is None else [self.mouth[0], self.mouth[1], self.mouth[2] + 2, self.mouth[3] + 2]),
                          self.soft_ellipse(self.eye))
        ramp = lambda n, a, b: float(np.clip((n - a + 0.5) / (b - a), 0, 1))
        cos = lambda t: 0.5 - 0.5 * np.cos(np.pi * t)
        F01s, F10s = {}, {}
        for n in range(w0 - 2, w1 + 2):
            a, b = A[n], B[n]
            F01 = self.flow(a, b); F10 = self.flow(b, a)
            if self.mouth is not None:
                M = self.est(a, b); Mi = cv2.invertAffineTransform(M)
                F01 = (1 - MOUTH) * F01 + MOUTH * self.rigid_flow(M); F10 = (1 - MOUTH) * F10 + MOUTH * self.rigid_flow(Mi)
            F01s[n] = F01; F10s[n] = F10
        avg = lambda d, n: sum(d[k] for k in range(n - 2, n + 3)) / 5
        out = []; Ds = {}
        for n in range(w0, w1):
            g = cos(ramp(n, w0, w1)); m = cos(ramp(n, t0, t1))
            F01, F10 = avg(F01s, n), avg(F10s, n)
            Ft0 = -(1 - g) * g * F01 + g * g * F10; Ft1 = (1 - g) ** 2 * F01 - g * (1 - g) * F10
            Aw = self.warp(A[n], Ft0); Bw = self.warp(B[n], Ft1)
            d = Bw - Aw; wgt = ((np.abs(d @ LUMA) < 10 / 255).astype(np.float32) * (1 - EXCL))[..., None]
            Ds[n] = cv2.GaussianBlur(d * wgt, (0, 0), 10) / (cv2.GaussianBlur(wgt, (0, 0), 10)[..., None] + 0.02)
            out.append((n, g, m, Aw, Bw))
        res = {}
        for n, g, m, Aw, Bw in out:
            ks = [k for k in range(n - 2, n + 3) if k in Ds]; D = sum(Ds[k] for k in ks) / len(ks)
            res[n] = ((1 - m) * (Aw + g * D) + m * (Bw - (1 - g) * D)).astype(np.float32)
        return res
