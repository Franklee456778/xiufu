"""换色：把遮罩里的衣服（布料）换成目标颜色，保留明暗褶皱。

第07、15、16镜（贝斯手外套、裤子改成原图颜色）都是这个做法，从第16镜 工具/贝斯手调色.py 原样转正：
- 线性光（sRGB 曲线）下 布料像素 × 每通道系数；系数 = 目标中位 / 视频里布料的中位
- 目标颜色通常从参考图量：参考图布料中位 × 视频/参考图 同一样东西（如白T恤）的比例，换算到视频的色调下（第16镜 rel）。
  这一步按素材判断，由智能体量好填「目标」（0–255 sRGB）或直接填「系数」
- 遮罩：SAM 概率不直接当透明度（琴身上有一层 <0.5 的漏）——二值化、扣掉挡在前面的东西（外扩 1 像素）、去小碎块，
  放大到原片分辨率后往里收边、再羽化
- 系数 > 1 的通道在高光处会冲出 1 被削成白：最亮通道超过「高光压缩」的像素三通道同比平滑压（色相不变）
整个遮罩裁切框里的像素都过一遍 线性光→sRGB（遮罩外数值上等于原样，只有浮点误差）。
"""
import functools
import numpy as np, cv2

from . import Op, OpError, register


def lin(a): return np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)


def enc(a):
    a = np.clip(a, 0, 1); return np.where(a <= 0.0031308, a * 12.92, 1.055 * a ** (1 / 2.4) - 0.055)


def knee(x, K):
    m = x.max(2, keepdims=True)
    y = np.where(m > K, K + (1 - K) * (1 - np.exp(-(m - K) / (1 - K))), m)
    return x * (y / np.maximum(m, 1e-6))


@register
class 换色(Op):
    种类 = '换色'
    阶段 = '合成后'
    说明 = ('把遮罩里的布料换成目标颜色（线性光下每通道乘系数，保留明暗褶皱）。每个对象给「系数」（线性 RGB 三个数）或「目标」'
          '（视频色调下布料应有的中位颜色，0–255 sRGB，预扫时自动量视频里的中位算系数）。可以没有补丁（只用工序改原片）')
    参数说明 = {'对象': ([], '[{"遮罩": "素材名#对象", "系数": [r,g,b] 或 "目标": [r,g,b], "扣掉": ["素材名#对象", ...]}, ...]，几份遮罩要在同一个裁切上'),
              '门槛': (127, '遮罩二值化门槛（0–255）'),
              '扣掉外扩': (1, '扣掉的东西外扩几像素（遮罩分辨率）'),
              '去碎块': (300, '小于这么多像素（遮罩分辨率）的连通块去掉'),
              '收边': (2, '放大到原片分辨率后往里收几像素（边缘不带背景色）'),
              '羽化': (1.5, '高斯 sigma'),
              '高光压缩': (0.8, '最亮通道超过它就平滑压（None = 不压）'),
              '取样帧数': (7, '用「目标」时，均匀取几帧量视频里布料的中位')}

    def 准备(self):
        objs = self.p['对象']
        if not objs: raise OpError(f'工序 {self.编号}（换色）没给对象')
        self.ms, self.subs = [], []
        for o in objs:
            if ('系数' in o) == ('目标' in o): raise OpError('换色：每个对象给「系数」或「目标」其中一个')
            self.ms.append(self.mask(o['遮罩']))
            self.subs.append([self.mask(r) for r in o.get('扣掉', [])])
        allm = self.ms + [m for s in self.subs for m in s]
        if len({(m.crop, m.scale) for m in allm}) != 1: raise OpError('换色：几份遮罩要在同一个裁切上、同一个倍数')
        m0 = self.ms[0]
        self.cx, self.cy, self.CW, self.CH = m0.ox, m0.oy, m0.crop[2], m0.crop[3]
        self.G = [np.float32(o['系数']) if '系数' in o else None for o in objs]

    def hard(self, n, j):
        th = self.p['门槛']
        b = (self.ms[j].raw(n) > th).astype(np.uint8)
        r = self.p['扣掉外扩']
        for s in self.subs[j]:
            b &= 1 - cv2.dilate((s.raw(n) > th).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8))
        if self.p['去碎块']:
            k, lab, st, _ = cv2.connectedComponentsWithStats(b, 8)
            keep = np.zeros(k, np.uint8); keep[1:] = st[1:, 4] >= self.p['去碎块']
            b = keep[lab]
        return b

    def soft(self, n, j):
        m = cv2.resize(self.hard(n, j).astype(np.float32), (self.CW, self.CH), interpolation=cv2.INTER_LINEAR)
        e = self.p['收边']
        if e: m = cv2.erode(m, np.ones((2 * e + 1, 2 * e + 1), np.uint8))
        return cv2.GaussianBlur(m, (0, 0), self.p['羽化'])

    def 预扫(self):
        need = [j for j, g in enumerate(self.G) if g is None]
        if not need: return
        T = self.T
        k = self.p['取样帧数']
        pick = sorted({int(round(i * (T.N - 1) / max(k - 1, 1))) for i in range(k)})
        acc = {j: [] for j in need}
        e = self.p['收边']
        for n, (_, oc) in enumerate(T.orig_frames()):
            if n > pick[-1]: break
            if n not in pick: continue
            L = lin(oc[self.cy:self.cy + self.CH, self.cx:self.cx + self.CW])
            for j in need:
                m = cv2.resize(cv2.erode(self.hard(n, j), np.ones((2 * e + 1, 2 * e + 1), np.uint8)), (self.CW, self.CH),
                               interpolation=cv2.INTER_NEAREST) > 0
                acc[j].append(L[m])
        for j in need:
            src = np.median(np.concatenate(acc[j]), 0)
            tgt = lin(np.float32(self.p['对象'][j]['目标']) / 255)
            self.G[j] = np.float32(tgt / src)
            T.say(f'工序 {self.编号} 换色 对象 {j}：视频中位 {np.round(enc(src) * 255, 1).tolist()} → 目标 '
                  f'{self.p["对象"][j]["目标"]}，系数 {np.round(self.G[j], 3).tolist()}')
        for j, g in enumerate(self.G):
            if g.max() > 4 or g.min() < 0.25:
                T.say(f'⚠ 工序 {self.编号} 换色 对象 {j} 系数 {np.round(g, 3).tolist()} 离 1 太远：乘法换色会把这一通道的噪声放大、'
                      f'高光削顶（原色这一通道几乎没有时就会这样），看样张；颜色差太远的换法要另想（如按色相换）')

    def 处理(self, oc, out, n):
        y0, x0 = self.cy, self.cx
        c = out[y0:y0 + self.CH, x0:x0 + self.CW]
        L = lin(c); res = L.copy()
        K = self.p['高光压缩']
        tot = np.zeros(c.shape[:2], np.float32) if self.T.trace is not None else None
        for j, G in enumerate(self.G):
            a = self.soft(n, j)[..., None]
            x = L * G
            res = res * (1 - a) + (knee(x, K) if K is not None else x) * a
            if tot is not None: tot = np.maximum(tot, a[..., 0])
        out = out.copy()
        out[y0:y0 + self.CH, x0:x0 + self.CW] = enc(res)
        if tot is not None:
            ev = np.zeros(out.shape[:2], np.float32); ev[y0:y0 + self.CH, x0:x0 + self.CW] = tot
            self.evidence(换色范围=ev)
        return out
