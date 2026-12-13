"""抹掉：把补丁里不要的东西（补丁自己的手、话筒……）按周围修补掉，免得后面盖回原片时露出补丁那份的边。

第22镜：补丁的话筒、手和原片的差几像素（实测露在原片遮罩外最多 700px/帧），盖回原片的手和话筒后还多出一条补丁话筒的边。
做法（照搬 补丁4合成.py erase）：遮罩（素材，>127）外扩 → 包住它的框再放宽「边距」→ 每通道 Telea 修补（按 0–255 的尺度算：
直接给 0–1 浮点会修出乱值）→ 修补结果按 遮罩羽化 × 补丁 alpha 混进去（只在替换区里改）。
"""
import functools
import numpy as np, cv2

from . import Op, OpError, register


@register
class 抹掉(Op):
    种类 = '抹掉'
    阶段 = '合成后'
    说明 = '把补丁里遮罩盖住的东西按周围修补掉（Telea），只在替换区里（按补丁 alpha）。遮罩用素材，素材要在原片坐标上（补丁跟踪的遮罩也是变换到原片后的）'
    参数说明 = {'遮罩': ([], '["素材名#对象", ...]，几个取最大'),
              '补丁': (None, '按哪个补丁的 alpha 混（名字），不给 = 第一个'),
              '外扩': (4, '遮罩外扩像素（椭圆）'),
              '边距': (24, '修补时框外多带的像素'),
              '半径': (6, 'Telea 修补半径'),
              '羽化': (1.0, '混合时遮罩的高斯 sigma')}

    def 准备(self):
        if not self.p['遮罩']: raise OpError(f'工序 {self.编号}（抹掉）没给遮罩')
        self.ms = [self.mask(r) for r in self.p['遮罩']]
        if any(m.scale != 1 for m in self.ms): raise OpError('抹掉：遮罩要是原片分辨率（倍数 1）')
        if len({m.crop for m in self.ms}) != 1: raise OpError('抹掉：几份遮罩要在同一个裁切上（同一次跟踪的不同对象，或裁切相同的几次跟踪）')
        e = self.p['外扩']
        self.ke = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * e + 1, 2 * e + 1))
        self.P = self.patch()

    def 处理(self, oc, out, n):
        m0 = self.ms[0]
        m = (functools.reduce(np.maximum, [m.raw(n) for m in self.ms]) > 127).astype(np.uint8)
        m = cv2.dilate(m, self.ke)
        ys, xs = np.nonzero(m)
        if len(ys) == 0: return out
        B = self.p['边距']
        y0, y1 = max(ys.min() - B, 0), min(ys.max() + B + 1, m.shape[0])
        x0, x1 = max(xs.min() - B, 0), min(xs.max() + B + 1, m.shape[1])
        oy, ox = m0.oy, m0.ox
        sub = out[oy + y0:oy + y1, ox + x0:ox + x1]
        mm = m[y0:y1, x0:x1]
        fill = np.stack([cv2.inpaint(np.ascontiguousarray(sub[..., c] * 255), mm, self.p['半径'], cv2.INPAINT_TELEA) for c in range(3)], -1) / 255
        a = cv2.GaussianBlur(mm.astype(np.float32), (0, 0), self.p['羽化'])[..., None] * self.P.alpha[oy + y0:oy + y1, ox + x0:ox + x1]
        out = out.copy()
        out[oy + y0:oy + y1, ox + x0:ox + x1] = sub * (1 - a) + fill * a
        if self.T.trace is not None:
            ev = np.zeros(out.shape[:2], np.float32); ev[oy + y0:oy + y1, ox + x0:ox + x1] = a[..., 0]
            self.evidence(抹掉范围=ev)
        return out
