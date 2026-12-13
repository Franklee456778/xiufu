"""盖回原片：替换区里有些东西要用原片的（补丁里的脸、嘴不对；拿话筒的手、话筒），按遮罩把原片盖回去。

照搬第22镜 补丁4合成.py keep4（V7）：
- 遮罩（素材，几份取最大，0–1 软概率）
- 软边限制：只留主遮罩（>0.5）外这么多像素以内的软边——SAM 的软概率在远处有弱响应（第22镜第224帧原片右手腕 0.2），
  外扩羽化后会把原片半透明地盖上来（V7 修正）
- 外扩（椭圆）带上原片边缘的抗锯齿，再高斯羽化
- 放宽（可选）：某个对象（如头）再往外放宽一圈，但放宽的那圈不压在「不压」颜色上（第22镜：补丁的藏青衣服，
  否则原片的领子会在补丁领子上留一圈；放宽处多是墙，两边一样）。不压颜色在当前结果上判断
- 结果 = 当前结果 ×(1−k) + 原片 × k
"""
import functools
import numpy as np, cv2

from . import Op, OpError, register

LUMA = np.float32([0.2126, 0.7152, 0.0722])


def _ell(r):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


@register
class 盖回原片(Op):
    种类 = '盖回原片'
    阶段 = '合成后'
    说明 = '按遮罩把原片盖回去（补丁里不对的脸、手、话筒用原片）：软边限制 → 外扩 → 羽化；可选把某个对象再放宽一圈（不压指定颜色）'
    参数说明 = {'遮罩': ([], '["素材名#对象", ...]，几个取最大'),
              '软边限制': (5, '只留主遮罩（>0.5）外这么多像素内的软边（None = 不限）'),
              '外扩': (3, '外扩像素（椭圆）'),
              '羽化': (1.5, '高斯 sigma'),
              '放宽': (None, '{"遮罩":"素材名#对象", "宽":12, "羽化":3.0, "不压":{"蓝减红大于":0.025,"亮度小于":0.3,"外扩":3}}')}

    def 准备(self):
        if not self.p['遮罩']: raise OpError(f'工序 {self.编号}（盖回原片）没给遮罩')
        self.ms = [self.mask(r) for r in self.p['遮罩']]
        wd = self.p['放宽']
        self.wm = self.mask(wd['遮罩']) if wd else None
        if any(m.scale != 1 for m in self.ms + ([self.wm] if self.wm else [])): raise OpError('盖回原片：遮罩要是原片分辨率（倍数 1）')
        crops = {m.crop for m in self.ms + ([self.wm] if self.wm else [])}
        if len(crops) != 1: raise OpError('盖回原片：几份遮罩要在同一个裁切上')
        self.ker = _ell(self.p['外扩'])
        self.kg = _ell(self.p['软边限制']) if self.p['软边限制'] is not None else None
        if wd: self.kw = _ell(wd['宽'])

    def _place(self, m):
        X0, Y0, W, H = self.T.ws
        m0 = self.ms[0]
        k = np.zeros((H, W), np.float32)
        h, w = m.shape
        k[m0.oy:m0.oy + h, m0.ox:m0.ox + w] = m
        return k

    def 处理(self, oc, out, n):
        m0 = self.ms[0]
        core = functools.reduce(np.maximum, [m.raw(n) for m in self.ms]).astype(np.float32) / 255
        if self.kg is not None:
            core = core * cv2.dilate((core > 0.5).astype(np.uint8), self.kg).astype(np.float32)
        core = cv2.GaussianBlur(cv2.dilate(core, self.ker), (0, 0), self.p['羽化'])
        wd = self.p['放宽']
        if wd:
            ring = cv2.dilate((self.wm.raw(n) > 127).astype(np.uint8), self.kw)
            nb = wd.get('不压')
            if nb:
                sub = out[m0.oy:m0.oy + ring.shape[0], m0.ox:m0.ox + ring.shape[1]]
                bad = np.ones(ring.shape, bool)
                if nb.get('蓝减红大于') is not None: bad &= (sub[..., 2] - sub[..., 0]) > nb['蓝减红大于']
                if nb.get('亮度小于') is not None: bad &= (sub @ LUMA) < nb['亮度小于']
                r = nb.get('外扩', 0)
                bad = cv2.dilate(bad.astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8))
                ring = ring & (1 - bad)
            wide = cv2.GaussianBlur(ring.astype(np.float32), (0, 0), wd.get('羽化', 2 * self.p['羽化']))
            core = np.maximum(core, wide)
        k = self._place(core)[..., None]
        if self.T.trace is not None: self.evidence(盖回范围=k[..., 0])
        return out * (1 - k) + oc * k
