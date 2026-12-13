"""低频校正：在补丁和原片内容相同的地方量「原片 − 补丁」的低频残差，补回补丁上。

整块一组增益+偏移压不平的时候用（补丁局部偏色、随时间慢慢变）：第4镜墙面接缝内侧偏亮偏紫、第22镜墙面偏绿亮（局部 −3～+6 色阶、
随时间 0～+3.9 在变）、第22镜地板（Flow 重新生成的木纹亮约 2 色阶）。两种做法，照搬第22镜 补丁4合成.py / 保头合成.py：

- 多帧（墙面）：每帧在取样区量 原片−调好色的补丁，缩小 8 倍；前后 ±时间平滑 帧按权合并；归一化低通（主尺度 5 = 原片 40px，
  取样少的地方用 15 = 120px 的补）。作用 = 校正场 × 补丁 alpha × 作用行权重。取样区 = 替换区里、两边差小于门槛（离差大处外扩一圈也不要，
  避开人和补丁人物的描边）、原片亮度够、不偏红（不是皮肤、踢脚线），在取样行范围里。
- 逐帧（地板）：只看取样行以下；从合成结果反推补丁像素，和原片差；去掉排除色（白裤腿、鞋：低饱和亮色，外扩）后归一化低通（尺度 40px），
  补到补丁上（补丁自己的排除色不补）。
"""
import numpy as np, cv2

from . import Op, OpError, register

LUMA = np.float32([0.2126, 0.7152, 0.0722])

DEFAULTS = {
    '多帧': {'取样行': [None, 1470], '替换区内': 0.5, '两边差小于': 12, '避开差大处': 12, '原片亮度大于': 0.25, '红绿差小于': 0.08,
             '排除': None, '缩小': 8, '尺度': [5, 15], '时间平滑': 4, '作用行': [[1440, 1], [1480, 0]], '作用避开排除': None},
    '逐帧': {'取样行': [1480, None], '替换区内': 0.3, '两边差小于': None, '避开差大处': None, '原片亮度大于': None, '红绿差小于': None,
             '排除': {'饱和度小于': 0.36, '明度大于': 0.5, '外扩': 12}, '缩小': None, '尺度': 40, '时间平滑': None, '作用行': None,
             '作用避开排除': {'外扩': 4, '羽化': 3}},
}


def _hsv_mask(img, ex):
    hsv = cv2.cvtColor(np.clip(img, 0, 1).astype(np.float32), cv2.COLOR_RGB2HSV)
    return (hsv[..., 1] < ex['饱和度小于']) & (hsv[..., 2] > ex['明度大于'])


@register
class 低频校正(Op):
    种类 = '低频校正'
    阶段 = '合成后'
    说明 = ('补丁和原片内容相同的地方量「原片−补丁」的低频残差补回去（整块增益+偏移压不平、局部偏色随时间变时）。'
          '方法 多帧 = 墙面那种（缩小、前后平滑、两档尺度），逐帧 = 地板那种（取样行以下、去掉排除色、40px 低通）。'
          '其余参数不给就用该方法的默认（见 DEFAULTS）；行号都是原片 y，None = 不限')
    参数说明 = {'补丁': (None, '校正哪个补丁（名字），不给 = 第一个'),
              '方法': ('多帧', '多帧 / 逐帧'),
              '取样行': (None, '[上, 下] 原片 y，只在这些行里取样（逐帧：也只在这些行里改）'),
              '替换区内': (None, '只在补丁 alpha 大于这个值的地方取样'),
              '两边差小于': (None, '原片和补丁差小于这么多色阶才取样（多帧）'),
              '避开差大处': (None, '差大的地方外扩这么多像素也不取样（多帧）'),
              '原片亮度大于': (None, '原片亮度（0–1）大于这个才取样（多帧）'),
              '红绿差小于': (None, '|R−G| 小于这个才取样，避开皮肤、偏红的东西（多帧）'),
              '排除': (None, '{"饱和度小于","明度大于","外扩"}：这种颜色（如白裤腿）外扩后不取样（逐帧）'),
              '缩小': (None, '多帧：校正场缩小几倍算'),
              '尺度': (None, '多帧：[主, 补] 缩小后的高斯 sigma；逐帧：原片像素 sigma'),
              '时间平滑': (None, '多帧：前后各几帧合并'),
              '作用行': (None, '多帧：[[原片 y, 权重], ...] 插值，校正只作用在权重 > 0 的行（None = 全部）'),
              '作用避开排除': (None, '逐帧：{"外扩","羽化"}，补丁里的排除色不补')}

    def __init__(self, cfg, T):
        super().__init__(cfg, T)
        m = self.p['方法']
        if m not in DEFAULTS: raise OpError(f'低频校正的方法只能是 {list(DEFAULTS)}，不是「{m}」')
        for k, v in DEFAULTS[m].items():
            if self.p.get(k) is None and k not in (cfg.get('参数') or {}): self.p[k] = v
        self.P = self.patch()

    # ---------- 多帧 ----------
    def _sample(self, oc, n):
        X0, Y0, W, H = self.T.ws
        q, P = self.p, self.P
        p, _ = P.colored(oc, n)
        d = oc - p
        v = P.alpha[..., 0] > q['替换区内']
        if q['两边差小于'] is not None:
            r = q['避开差大处'] or 0
            big = cv2.dilate((np.abs(d).max(2) * 255 >= q['两边差小于']).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8))
            v = v & (big == 0)
        if q['原片亮度大于'] is not None:
            v = v & ((oc @ LUMA) > q['原片亮度大于'])
        if q['红绿差小于'] is not None:
            v = v & (np.abs(oc[..., 0] - oc[..., 1]) < q['红绿差小于'])
        if q['排除']:
            ex = q['排除']; r = ex.get('外扩', 0)
            v = v & ~cv2.dilate(_hsv_mask(oc, ex).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)).astype(bool)
        a, b = q['取样行']
        if a is not None: v[:max(a - Y0, 0)] = False
        if b is not None: v[max(b - Y0, 0):] = False
        v = v.astype(np.float32)
        DS = q['缩小']
        sz = (W // DS, H // DS)
        return cv2.resize(d * v[..., None], sz, interpolation=cv2.INTER_AREA), cv2.resize(v, sz, interpolation=cv2.INTER_AREA)

    def 预扫(self):
        if self.p['方法'] != '多帧': return
        T, P = self.T, self.P
        nums, dens = [], []
        for n, (_, oc) in enumerate(T.orig_frames()):
            if n >= T.N: break
            a, b = self._sample(oc, n); nums.append(a); dens.append(b)
        P.readers = [None] * len(P.segs)
        nums, dens = np.stack(nums), np.stack(dens)
        cn, cd = np.cumsum(np.concatenate([nums[:1] * 0, nums]), 0), np.cumsum(np.concatenate([dens[:1] * 0, dens]), 0)
        WT = self.p['时间平滑']; WS1, WS2 = self.p['尺度']
        bl = lambda a, s: cv2.GaussianBlur(a, (0, 0), s)
        self.wf = []
        for n in range(len(nums)):
            i0, i1 = max(n - WT, 0), min(n + WT + 1, len(nums))
            num, den = cn[i1] - cn[i0], cd[i1] - cd[i0]
            f1 = bl(num, WS1) / np.maximum(bl(den, WS1), 1e-4)[..., None]
            d2 = bl(den, WS2)
            f2 = bl(num, WS2) / np.maximum(d2, 1e-4)[..., None] * np.clip(d2 / 0.05, 0, 1)[..., None]
            w = np.clip(bl(den, WS1) / 0.2, 0, 1)[..., None]
            self.wf.append((f1 * w + f2 * (1 - w)).astype(np.float32))
        cov = np.array([float(d.mean()) for d in dens])
        T.say(f'工序 {self.编号} 低频校正（多帧）：取样覆盖 中位 {np.median(cov):.3f}（缩小后平均权重）')

    # ---------- 逐帧 ----------
    def _per_frame(self, oc, out):
        X0, Y0, W, H = self.T.ws
        q, P = self.p, self.P
        a0, a1 = q['取样行']
        y0 = max((a0 if a0 is not None else Y0) - Y0, 0)
        y1 = H if a1 is None else max(a1 - Y0, y0)
        a = P.alpha[y0:y1, :, 0]
        o, qq = oc[y0:y1], out[y0:y1]
        p = (qq - o * (1 - a[..., None])) / np.maximum(a, 0.05)[..., None]
        v = a > q['替换区内']
        if q['排除']:
            ex = q['排除']; r = ex.get('外扩', 0)
            v = v & ~cv2.dilate(_hsv_mask(o, ex).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)).astype(bool)
        v = v.astype(np.float32)
        d = (o - p) * v[..., None]
        s = q['尺度']
        den = cv2.GaussianBlur(v, (0, 0), s)[..., None]
        corr = cv2.GaussianBlur(d, (0, 0), s) / np.maximum(den, 1e-3) * (den > 0.02)
        w = a
        if q['作用避开排除'] and q['排除']:
            e = q['作用避开排除']; r = e.get('外扩', 0)
            lp = _hsv_mask(p, q['排除']).astype(np.float32)
            lp = cv2.GaussianBlur(cv2.dilate(lp, np.ones((2 * r + 1, 2 * r + 1), np.uint8)), (0, 0), e.get('羽化', 3))
            w = a * (1 - lp)
        res = out.copy()
        res[y0:y1] = qq + corr * w[..., None]
        if self.T.trace is not None:
            ev = np.zeros(out.shape, np.float32); ev[y0:y1] = corr * 255 / 8 + 0.5
            self.evidence(校正量=np.clip(ev, 0, 1), 取样=np.pad(v, ((y0, H - y1), (0, 0))))
        return res

    def 处理(self, oc, out, n):
        if self.p['方法'] == '逐帧': return self._per_frame(oc, out)
        X0, Y0, W, H = self.T.ws
        f = cv2.resize(self.wf[min(n, len(self.wf) - 1)], (W, H), interpolation=cv2.INTER_CUBIC)
        if self.p['作用行']:
            pts = sorted(self.p['作用行'])
            ys = np.arange(H, dtype=np.float32) + Y0
            r = np.interp(ys, [y for y, _ in pts], [w for _, w in pts]).astype(np.float32)[:, None, None]
            res = out + f * self.P.alpha * r
        else:
            res = out + f * self.P.alpha
        if self.T.trace is not None:
            self.evidence(校正量=np.clip(f * 255 / 8 + 0.5, 0, 1))      # 灰 = 0，±4 色阶到黑白
        return res
