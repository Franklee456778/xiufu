"""成片接缝修整：补丁已经在别处（达芬奇）合成好了，只有成片（= 原片）和底片（= 参考片素材）时，修替换区的接缝（第21镜 V8，用户 2026-10-20 认可）。

照搬 第21镜/接缝调色/6_人物颜色保护并出片_V8.py（+ pmask.py）。d = 原片 − 参考片（参考片素材缓存的差，8 位刻度）：
1. 人物保护（逐帧）per = 差判 ∪ 时间补洞 ∪ 颜色保护
   - 差判：|均值窗(d)| 通道最大 > 差阈 → 开运算 → 闭运算 → 填洞（底边补一行，腿伸到裁切边也能填）
   - 时间补洞：前 k 帧里有、后 k 帧里也有 → 这一帧也算（不用时间并集：手一动就在玻璃上拖影）
   - 颜色保护：在原片 YUV 上按颜色规则判（深蓝毛衣、肤色、米色裤子……），每镜要先量颜色分布、分得开才用
2. 低频拉回：g = 替换区外扩内、不在人物外扩内的像素；corr = G(−d·g)/G(g)；置信 = clip(8·G(g))（离背景太远不修）；
   人物处权重压掉；c4 = corr · 修正区羽化 · 人物权重 · 置信
3. 纹理宽羽化：替换区里离边界 F 像素内从参考片纹理平滑过渡到「成片 + 颜色修正」；地板以下不过渡；人物处强制用成片
4. 在 YUV 10 位里直接加偏移（色度 2×2 平均）：替换区外逐位不动
要配「出片.方式 = YUV增量」用（不用补丁）。
"""
import numpy as np
from scipy import ndimage as nd

from . import Op, OpError, register

CH_EXPR = {'R': lambda R, G, B, y: R, 'G': lambda R, G, B, y: G, 'B': lambda R, G, B, y: B,
           'R-G': lambda R, G, B, y: R - G, 'G-B': lambda R, G, B, y: G - B, 'B-G': lambda R, G, B, y: B - G,
           'B-R': lambda R, G, B, y: B - R, 'R-B': lambda R, G, B, y: R - B, 'G-R': lambda R, G, B, y: G - R,
           '亮度': lambda R, G, B, y: y * 255}

COLOR_RULES_21 = [   # 第21镜量出来的（墙 B−G≤0、玻璃更低；踢脚线 G−B 22–34）；别的镜头要重新量
    {'名字': '深蓝毛衣', '条件': [['B-G', '>', 6], ['B-R', '>', 6], ['亮度', '<', 120]]},
    {'名字': '肤色', '条件': [['R-G', '>', 35], ['R', '>', 150], ['G-B', '<', 20]]},
    {'名字': '米色裤子', '条件': [['R-G', '>', 20], ['R-G', '<', 35], ['G-B', '>', 14], ['R', '>', 170]], '行': [650, None]},
]


ACCEPT_21 = {   # 验收量法（qc.seamfix_metrics）的默认值 = 第21镜 7_验收量法.py；别的镜头按画面改
    '残差帧': [12, 120, 228], '残差窗': [440, 40, 1200, 880], '残差参考片': None,   # None = 用工序的参考片
    '变化区下界': 880, '前胸框': [700, 420, 920, 640], '改动阈': 2, '内缩': 8,
    '人物颜色': [{'名字': '脸', '条件': [['R-G', '>', 35], ['R', '>', 150]], '行': [None, 300]},
                {'名字': '裤子', '条件': [['R-G', '>', 20], ['R-G', '<', 35], ['G-B', '>', 14], ['R', '>', 170]], '行': [740, None]},
                {'名字': '毛衣', '条件': [['B-G', '>', 10], ['B-R', '>', 10], ['B', '<', 110]]}],
}


@register
class 成片接缝修整(Op):
    种类 = '成片接缝修整'
    阶段 = '增量'
    说明 = ('补丁已在别处合成好、只有成片和底片时修替换区接缝：人物保护（差判+时间补洞+颜色规则）→ 低频拉回 → 纹理宽羽化，'
          '在原片 YUV 上加偏移（替换区外逐位不动）。要先有参考片素材和替换区遮罩（可反推），出片方式设 YUV增量。颜色规则每镜要量')
    参数说明 = {'参考片': ('底片', '参考片素材名'),
              '替换区': ('替换区#0', '替换区遮罩（素材名#对象，静态或逐帧），要和参考片同一个裁切'),
              '修正排除': ([], '[[x0,y0,x1,y1], ...] 原片坐标：低频修正不碰的地方（别的人物、地板）'),
              '修正外扩': (25, '替换区外扩多少像素内做低频修正'),
              '修正区羽化': (10, '修正区的高斯 sigma'),
              '低通': (10, '低频修正的高斯 sigma（归一化卷积）'),
              '置信倍数': (8, '置信 = clip(倍数 × G(背景权重))'),
              '宽羽化': (100, '替换区内离边界多少像素内从参考片纹理过渡到成片'),
              '地板': ([840, 40], '[原片 y, 渐变行数]：这以下不过渡（保持成片）；None = 不限'),
              '内缘羽化': (2, '替换区边界的高斯 sigma'),
              '差判': ({'阈': 10, '窗': 15, '开': 2, '闭': 4}, '人物差判：|窗口均值差| > 阈 → 开 → 闭 → 填洞'),
              '时间补洞': (3, '前后各几帧'),
              '颜色规则': (COLOR_RULES_21, '[{"名字", "条件": [["B-G", ">", 6], ...], "行": [上, 下]}]，量在原片 8 位 RGB（从 YUV 算）上；亮度 = Y×255'),
              '颜色后处理': ({'窗': 5, '开': 2, '闭': 3}, '颜色保护：窗口均值 > 0.5 → 开 → 闭 → 填洞'),
              '人物外扩': ({'取样': 4, '压': 3, '压羽化': 2.5, '保留': 8, '保留羽化': 5}, '人物遮罩外扩：背景取样避开 / 修正量压掉 / 强制用成片'),
              '验收': (None, '验收量法的参数（不给的用第21镜的，见 ACCEPT_21；行、框都是原片坐标）：残差帧、残差窗、残差参考片、变化区下界、前胸框、改动阈、内缩、人物颜色')}

    def 准备(self):
        D, rec = self.T.assets.reference(self.p['参考片'])
        self.D = D
        x, y, w, h = rec['裁切']
        self.X0, self.Y0, self.w, self.h = x, y, w, h
        rm = self.mask(self.p['替换区'])
        if tuple(rm.crop) != (x, y, w, h) or rm.scale != 1: raise OpError('成片接缝修整：替换区遮罩要和参考片同一个裁切、原分辨率')
        self.rm = rm
        if len(rm.A) != 1: raise OpError('成片接缝修整：替换区现在只支持静态遮罩（帧数 1）')
        reg0 = rm.raw(0) > 127
        regG = nd.binary_dilation(reg0, iterations=self.p['修正外扩'])
        for x0, y0, x1, y1 in self.p['修正排除']:
            regG[max(y0 - y, 0):max(y1 - y, 0), max(x0 - x, 0):max(x1 - x, 0)] = False
        self.regG = regG
        self.wreg = nd.gaussian_filter(regG.astype(np.float32), self.p['修正区羽化'])
        F = self.p['宽羽化']
        dist = nd.distance_transform_edt(reg0)
        rr = np.clip(dist / F, 0, 1); ramp = rr * rr * (3 - 2 * rr)
        if self.p['地板']:
            fy, fl = self.p['地板']
            yy = np.arange(reg0.shape[0])[:, None] + y
            ramp = np.maximum(ramp, np.clip((yy - fy) / fl, 0, 1))
        self.ramp = ramp
        self.inm = nd.gaussian_filter(reg0.astype(np.float32), self.p['内缘羽化'])
        self._pc = {}
        W, H = self.T.full[:2]
        if x % 2 or y % 2 or w % 2 or h % 2: raise OpError('成片接缝修整：裁切的 x、y、宽、高要是偶数（色度 2×2）')
        self.FW, self.FH = W, H

    # ---------- 人物保护 ----------
    def person(self, d):
        q = self.p['差判']
        m = np.abs(nd.uniform_filter(d.astype(np.float32), (q['窗'], q['窗'], 1))).max(2)
        per = m > q['阈']
        per = nd.binary_opening(per, iterations=q['开'])
        per = nd.binary_fill_holes(np.pad(nd.binary_closing(per, iterations=q['闭']), ((0, 1), (0, 0)), constant_values=True))[:-1]
        return per

    def P(self, j):
        j = min(max(j, 0), self.D.shape[0] - 1)
        if j not in self._pc: self._pc[j] = self.person(np.asarray(self.D[j]).astype(np.float32))
        for k in [k for k in self._pc if k < j - 8]: del self._pc[k]
        return self._pc[j]

    def colors(self, buf):
        W, H, X0, Y0, w, h = self.FW, self.FH, self.X0, self.Y0, self.w, self.h
        Y = buf[:W * H].reshape(H, W)[Y0:Y0 + h, X0:X0 + w].astype(np.float32)
        U = buf[W * H:W * H * 5 // 4].reshape(H // 2, W // 2)[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2].astype(np.float32)
        V = buf[W * H * 5 // 4:].reshape(H // 2, W // 2)[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2].astype(np.float32)
        up = lambda a: np.repeat(np.repeat(a, 2, 0), 2, 1)
        y = (Y - 64) / 876; cb = up((U - 512) / 896); cr = up((V - 512) / 896)
        R = y + 1.5748 * cr; B = y + 1.8556 * cb; G = (y - 0.2126 * R - 0.0722 * B) / 0.7152
        R8, G8, B8 = R * 255, G * 255, B * 255
        m = np.zeros((h, w), bool)
        for rule in self.p['颜色规则'] or []:
            r = np.ones((h, w), bool)
            for ex, op, v in rule['条件']:
                a = CH_EXPR[ex](R8, G8, B8, y)
                r = r & ((a > v) if op == '>' else (a < v))
            if rule.get('行'):
                a, b = rule['行']
                if a is not None: r[:max(a - Y0, 0)] = False
                if b is not None: r[max(b - Y0, 0):] = False
            m = m | r
        q = self.p['颜色后处理']
        m = nd.uniform_filter(m.astype(np.float32), q['窗']) > 0.5
        m = nd.binary_opening(m, iterations=q['开'])
        return nd.binary_fill_holes(nd.binary_closing(m, iterations=q['闭']))

    # ---------- 偏移 ----------
    def deltas(self, i, buf):
        d = np.asarray(self.D[i]).astype(np.float32)
        k = self.p['时间补洞']
        per = self.P(i)
        if k:
            before = self.P(i - 1)
            for t in range(2, k + 1): before = before | self.P(i - t)
            after = self.P(i + 1)
            for t in range(2, k + 1): after = after | self.P(i + t)
            per = per | (before & after)
        if self.p['颜色规则']: per = per | self.colors(buf)
        e = self.p['人物外扩']; SG = self.p['低通']
        g = ((~nd.binary_dilation(per, iterations=e['取样'])) & self.regG).astype(np.float32)
        corr = np.stack([nd.gaussian_filter(-d[..., c] * g, SG) for c in range(3)], -1) / (nd.gaussian_filter(g, SG)[..., None] + 1e-3)
        conf = np.clip(nd.gaussian_filter(g, SG) * self.p['置信倍数'], 0, 1)
        pw = 1 - nd.gaussian_filter(nd.binary_dilation(per, iterations=e['压']).astype(np.float32), e['压羽化'])
        c4 = corr * (self.wreg * pw * conf)[..., None]
        keep = nd.gaussian_filter(nd.binary_dilation(per, iterations=e['保留']).astype(np.float32), e['保留羽化'])
        alpha = np.maximum(self.ramp, keep)
        dRGB = (alpha[..., None] * c4 - ((1 - alpha) * self.inm)[..., None] * d) / 255.0
        dY = 0.2126 * dRGB[..., 0] + 0.7152 * dRGB[..., 1] + 0.0722 * dRGB[..., 2]
        dCb = (dRGB[..., 2] - dY) / 1.8556; dCr = (dRGB[..., 0] - dY) / 1.5748
        h, w = self.h, self.w
        sub = lambda a: a.reshape(h // 2, 2, w // 2, 2).mean((1, 3))
        if self.T.trace is not None:
            ev = np.zeros(self.T.ws[3:1:-1], np.float32); X, Yw = self.X0 - self.T.ws[0], self.Y0 - self.T.ws[1]
            ev[Yw:Yw + h, X:X + w] = per; self.证据图 = {'人物保护': ev.copy()}
            ev[Yw:Yw + h, X:X + w] = alpha; self.证据图['成片比例'] = ev.copy()
            ev[Yw:Yw + h, X:X + w] = np.clip(np.abs(dY) * 255 / 8, 0, 1); self.证据图['亮度改动'] = ev.copy()
        return np.rint(dY * 876).astype(np.int32), np.rint(sub(dCb) * 896).astype(np.int32), np.rint(sub(dCr) * 896).astype(np.int32)

    def 增量(self, buf, n):
        W, H, X0, Y0, w, h = self.FW, self.FH, self.X0, self.Y0, self.w, self.h
        Y = buf[:W * H].reshape(H, W); U = buf[W * H:W * H * 5 // 4].reshape(H // 2, W // 2); V = buf[W * H * 5 // 4:].reshape(H // 2, W // 2)
        dy, du, dv = self.deltas(n, buf)
        Y[Y0:Y0 + h, X0:X0 + w] = np.clip(Y[Y0:Y0 + h, X0:X0 + w].astype(np.int32) + dy, 64, 940)
        U[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2] = np.clip(U[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2].astype(np.int32) + du, 64, 960)
        V[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2] = np.clip(V[Y0 // 2:Y0 // 2 + h // 2, X0 // 2:X0 // 2 + w // 2].astype(np.int32) + dv, 64, 960)
        return None
