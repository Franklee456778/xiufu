"""审片（M3）：让智能体先看数字、后看图。量成片（和上一版）对原片的去运动闪烁、跳变、接缝两侧差、改动图、九宫格，
出「数字摘要 + 可疑帧列表 + 接触表」。方案 M3_审片质检方案.md，门槛从 原型/M3审片/离线复现报告.md 第 6.2 节来
（第22镜、第4镜、第21镜、第22镜主唱 4K 的已知问题校准过）。

一遍解码，按工程算好几何（替换区 α、标准区域、接缝分段），逐帧量：
- 去运动残差：DIS 光流把前一帧对到当前帧（4K 在半尺寸上算），来回核对剔掉遮挡；纹理残差 |残差|、带符号残差 Y/Cb/Cr
- 区域：替换区 / 羽化带 / 外圈 / 替换区外 / 4×4 格子（只用来定位）/ 给的框
- 接缝：替换区核心的边线每 64 像素（1080 计）一段，内外条带：窄 1–4（看一时冒出来）、宽 2–12（看整段偏差，盖过玻璃条纹）；
  对照 = 底片（成片接缝修整工程）或原片；外条带本身不是原样（人走过）的段不比；接缝排除区（踢脚线这些）外扩 16 不比
- 改动图：8×8 块（4K 16×16）三通道平均差的最大 > 3 色阶；只有一块、又 < 4 的当编码噪声
判定（同一种类、峰值差 ≤1 帧的并成一条，格子只定位）：跳变、漂移、抖动、动作对不上、接缝、接缝整段、越界改动；接缝纹理只给「提示」。
新旧两版：各自的事件对上 → 新出现 / 两版都有 / 消失。旧版按它出片时的工程设置量（替换区可能不一样）。
"""
import json, os, time
import numpy as np, cv2
from scipy import ndimage as nd

from . import plat
from .compose import frames, probe

TH = dict(跳k=2.0, 跳差=0.2, 跳差比=0.4, 跳源=1.3, 格倍=1.5, 格倍漂=2.5,
          漂移Y=1.2, 漂移C=0.6, 漂移窗=8, 抖Y=0.6, 抖C=0.15, 抖窗=9, 抖帧=3,
          静比=0.5, 静原=1.5, 静帧=3, 有效=0.5,
          缝中位=1.5, 缝C中位=1.2, 缝帧=3.0, 缝跳=2.5, 缝动=2.0, 缝动差=2.0, 缝外侧=2.0,
          纹理低=0.75, 纹理高=1.33, 纹理底=1.5, 块=3.0)
CH = ('Y', 'Cb', 'Cr')
G = 4
TOP = 12


# ---------------------------------------------------------------- 几何
class Geo:
    """量法用的几何：裁切框、替换区 α、标准区域（bincount 用的分区）、接缝分段、块分类。坐标都是裁切框里的。"""

    @classmethod
    def from_alpha(cls, A, crop, full, boxes=None, exclude=None, decode='标准', ref=None, must=None):
        g = cls()
        g.crop = tuple(int(v) for v in crop); g.full = tuple(full); g.A = A.astype(np.float32)
        g.res = min(full[:2]) / 1080; g.decode = decode; g.ref = ref; g.must = must or []
        g.exclude = [list(map(int, e)) for e in exclude or []]
        g._build(boxes or {})
        return g

    def S(self, v): return max(1, int(round(v * self.res)))

    def _build(self, boxes):
        A = self.A; cx0, cy0, CW, CH_ = self.crop
        core = A >= 0.98; band = (A > 0.02) & (A < 0.98); zero = A <= 0.02
        if not core.any(): core = A > 0.5
        d_out = cv2.distanceTransform((~(A > 0.02)).astype(np.uint8), cv2.DIST_L2, 5)
        P1 = np.zeros(core.shape, np.int32)
        P1[core] = 1; P1[band] = 2; P1[zero & (d_out >= self.S(4)) & (d_out <= self.S(40))] = 3; P1[zero & (d_out > self.S(40))] = 4
        ys, xs = np.where(core); bx0, bx1, by0, by1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        P2 = np.zeros(core.shape, np.int32)
        for i in range(G):
            for j in range(G):
                P2[by0 + (by1 - by0) * i // G: by0 + (by1 - by0) * (i + 1) // G, bx0 + (bx1 - bx0) * j // G: bx0 + (bx1 - bx0) * (j + 1) // G] = 1 + i * G + j
        P2[~core] = 0
        self.P1, self.P2, self.P3 = P1, P2, []
        self.boxes = {}
        for k, (x0, y0, x1, y1) in boxes.items():
            m = np.zeros(core.shape, np.float32); m[max(0, y0 - cy0):max(0, y1 - cy0), max(0, x0 - cx0):max(0, x1 - cx0)] = 1
            if m.any(): self.P3.append(m); self.boxes[k] = [int(x0), int(y0), int(x1), int(y1)]
        self.REG = ['替换区', '羽化带', '外圈', '替换区外'] + [f'格{i}{j}' for i in range(G) for j in range(G)] + list(self.boxes)
        bb = lambda m: ([int(m[1].min() + cx0), int(m[0].min() + cy0), int(m[1].max() + 1 + cx0), int(m[0].max() + 1 + cy0)]
                        if len(m[0]) else None)
        self.RB = {'替换区': bb(np.where(P1 == 1)), '羽化带': bb(np.where(P1 == 2)), '外圈': bb(np.where(P1 == 3)), '替换区外': bb(np.where(P1 >= 3))}
        for g in range(1, G * G + 1): self.RB[f'格{(g - 1) // G}{(g - 1) % G}'] = bb(np.where(P2 == g))
        self.RB.update(self.boxes)
        # 接缝分段
        cs = cv2.findContours(core.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]
        whole = core.all() or not band.any() and not zero.any()
        self.nseg = 0; self.seg_box = []
        if cs and not whole:
            cnt = max(cs, key=len)[:, 0]
            SEG = self.S(64); n = max(1, len(cnt) // SEG); self.nseg = n
            sop = np.minimum(np.arange(len(cnt)) // SEG, n - 1)
            li = np.ones(core.shape, np.uint8); li[cnt[:, 1], cnt[:, 0]] = 0
            _, lab = cv2.distanceTransformWithLabels(li, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
            l2i = np.zeros(lab.max() + 1, int); l2i[lab[cnt[:, 1], cnt[:, 0]]] = np.arange(len(cnt))
            segmap = sop[l2i[lab]]
            d_bnd = cv2.distanceTransform((~band).astype(np.uint8), cv2.DIST_L2, 5)
            d_in = cv2.distanceTransform(core.astype(np.uint8), cv2.DIST_L2, 5)
            def lab_(m): L = np.zeros(core.shape, np.int32); L[m] = segmap[m] + 1; return L
            S = self.S
            self.L = {'in': lab_(core & (d_bnd >= 1) & (d_bnd <= S(4))), 'out': lab_(zero & (d_bnd >= 1) & (d_bnd <= S(4))),
                      'inw': lab_(core & (d_bnd >= S(2)) & (d_bnd <= S(12))), 'outw': lab_(zero & (d_bnd >= S(2)) & (d_bnd <= S(12))),
                      'tex': lab_(core & (d_in >= S(2)) & (d_in <= S(16))), 'band': lab_(band)}
            for s in range(n):
                p = cnt[sop == s]
                self.seg_box.append([int(p[:, 0].min() + cx0), int(p[:, 1].min() + cy0), int(p[:, 0].max() + 1 + cx0), int(p[:, 1].max() + 1 + cy0)])
        # 块分类
        BS = 8 * max(1, int(round(self.res))); self.BS = BS
        bh, bw = CH_ // BS, CW // BS; self.bhw = (bh, bw)
        ac = A[:bh * BS, :bw * BS].reshape(bh, BS, bw, BS).mean((1, 3)); dn = d_out[:bh * BS, :bw * BS].reshape(bh, BS, bw, BS).min((1, 3))
        b = np.full((bh, bw), '外', object); b[ac > 0.98] = '替换区'; b[(ac > 0.02) & (ac <= 0.98)] = '羽化带'; b[(b == '外') & (dn < self.S(4))] = '羽化带'
        self.bcls = b

    def sig(self):
        """几何指纹：两版替换区一样就一遍量完。"""
        import hashlib
        h = hashlib.sha1(np.ascontiguousarray(self.A[::2, ::2]).tobytes()); h.update(repr((self.crop, self.ref, self.decode)).encode())
        return h.hexdigest()

    def excluded(self, b):
        pad = 16 * self.res; mx, my = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return any(x0 - pad <= mx < x1 + pad and y0 - pad <= my < y1 + pad for x0, y0, x1, y1 in self.exclude)

    # 区域统计
    def regstats(self, x, w=None):
        w = np.ones_like(x) if w is None else w
        out = []
        for L, n in ((self.P1, 5), (self.P2, G * G + 1)):
            s = np.bincount(L.ravel(), (x * w).ravel(), n); c = np.bincount(L.ravel(), w.ravel(), n)
            if L is self.P1: s, c = np.r_[s[1:4], s[3] + s[4]], np.r_[c[1:4], c[3] + c[4]]
            else: s, c = s[1:], c[1:]
            out += list(np.where(c > 0, s / np.maximum(c, 1e-6), np.nan))
        for m in self.P3:
            c = (w * m).sum(); out.append(float((x * w * m).sum() / c) if c > 0 else np.nan)
        return out

    def regfrac(self, w):
        out = []
        for L, n in ((self.P1, 5), (self.P2, G * G + 1)):
            c = np.bincount(L.ravel(), w.ravel(), n); t = np.bincount(L.ravel(), None, n)
            if L is self.P1: c, t = np.r_[c[1:4], c[3] + c[4]], np.r_[t[1:4], t[3] + t[4]]
            else: c, t = c[1:], t[1:]
            out += list(c / np.maximum(t, 1))
        for m in self.P3: out.append(float((w * m).sum() / max(1, m.sum())))
        return out

    def segmean(self, key, x):
        L = self.L[key]; n = self.nseg
        s = np.bincount(L.ravel(), x.ravel(), n + 1)[1:]; c = np.bincount(L.ravel(), None, n + 1)[1:]
        return np.where(c > 0, s / np.maximum(c, 1), np.nan)

    def blocks(self, d):
        BS = self.BS; bh, bw = self.bhw
        return d[:bh * BS, :bw * BS].reshape(bh, BS, bw, BS, -1).mean((1, 3)).max(-1)


def geometry(cfg, boxes=None):
    """按合成设置算几何。成片接缝修整工程：替换区 = 工序的替换区遮罩，接缝对底片比；有补丁：α 按合成的算法（含分区羽化这类工序）；
    都没有（只用工序改原片）：整个工作区当替换区，不比接缝。"""
    from .assets import Assets
    FW, FH, N = probe(cfg['原片'])
    sfo = next((o for o in cfg.get('工序') or [] if o['种类'] == '成片接缝修整'), None)
    must = []
    if sfo:
        from .ops import seamfix
        p = {k: v[0] for k, v in seamfix.成片接缝修整.参数说明.items()}; p.update(sfo.get('参数') or {})
        As = Assets(cfg, (0, 0, FW, FH))
        m = As.mask(p['替换区'])
        crop = tuple(m.crop); m0 = (np.asarray(m.raw(0)) > 127).astype(np.float32)
        if m.scale != 1: m0 = cv2.resize(m0, (crop[2], crop[3]), interpolation=cv2.INTER_NEAREST)
        res = min(FW, FH) / 1080
        A = np.clip(cv2.GaussianBlur(m0, (0, 0), 3 * res), 0, 1)
        ref, dec = None, '标准'
        try:
            _, rec = As.reference(p['参考片'])
            if tuple(rec['裁切']) == crop: ref, dec = p['参考片'], rec.get('解码', '标准')
        except Exception: pass
        excl = list(p.get('修正排除') or [])
        fl = p.get('地板')
        if fl and fl[0] is not None: excl.append([0, int(fl[0]), FW, FH])        # 地板以下不过渡，接缝不比
        return Geo.from_alpha(A, crop, (FW, FH), boxes, excl, dec, ref, must)
    from .compose import 任务
    T = 任务(cfg, say=lambda s: None)
    X0, Y0, W, H = T.ws; M = 64
    x0, y0 = max(0, X0 - M) // 2 * 2, max(0, Y0 - M) // 2 * 2
    x1, y1 = min(FW, X0 + W + M) // 2 * 2, min(FH, Y0 + H + M) // 2 * 2
    crop = (x0, y0, x1 - x0, y1 - y0)
    A = np.zeros((crop[3], crop[2]), np.float32)
    if T.patches:
        a = np.max([P.alpha_max[..., 0] for P in T.patches], 0)     # 有「只改一段」的替换区修改时取全段最大
        for P in T.patches:          # 必查帧：每段的头尾、淡入淡出、给定的交叉淡化
            for k, s in enumerate(P.segs):
                must += [(s['st'], f'{P.name} 第{k + 1}段开始'), (s['st'] + s['n'] - 1, f'{P.name} 第{k + 1}段结束')]
            rng = P.cfg.get('范围')         # 补丁只覆盖这几帧：范围头一帧、交还原片的那一帧（第22镜 V1 的 77→78 就在这里）
            if rng: must += [(int(rng[0]), f'{P.name} 生效起'), (int(rng[1]) + 1, f'{P.name} 生效止后交还原片')]
            for key in ('淡出', '淡入'):
                if P.cfg.get(key): must += [(int(P.cfg[key][0]), f'{P.name} {key}起'), (int(P.cfg[key][1]), f'{P.name} {key}止')]
            cf = P.cfg.get('交叉淡化') or {}
            for c in (cf.get('起点') or []) if isinstance(cf, dict) else []:
                must += [(int(c), f'{P.name} 交叉淡化起'), (int(c) + int(cf.get('长度', 12)) - 1, f'{P.name} 交叉淡化止')]
    else:
        a = np.ones((H, W), np.float32)
    A[Y0 - y0:Y0 - y0 + H, X0 - x0:X0 - x0 + W] = a
    must = sorted({(max(0, min(N - 1, f)), w) for f, w in must})
    return Geo.from_alpha(A, crop, (FW, FH), boxes, [], '标准', None, [{'帧': f, '原因': w} for f, w in must])


# ---------------------------------------------------------------- 逐帧量
def _reader(path, geo, start=0, count=None):
    if geo.decode == '默认':
        from .reference import _dec, _vf
        for f in _dec(path, _vf('orig', geo.full[0], geo.full[1], None, '默认'), geo.full[0], geo.full[1], geo.crop, start, count): yield f
    else:
        for f in frames(path, geo.full[0], geo.full[1], crop=geo.crop, start=start, count=count): yield f * 255


def _ycc(f):
    Y = f @ np.float32([.2126, .7152, .0722])
    return np.stack([Y, (f[..., 2] - Y) / 1.8556, (f[..., 0] - Y) / 1.5748], -1)


def measure(cfg, geo, vids, flows, N, say=print, progress=None, base_ref=None):
    """vids = {名: 路径}（第一个是原片）；flows = 要量曲线的名字（原片总在里面）；其余只解码做块比较。
    返回 每个名字的曲线、块比较（每版对原片、相邻两版）。"""
    names = list(vids)
    gens = {k: _reader(v, geo) for k, v in vids.items()}
    DL = None
    if geo.ref:
        from .assets import Assets
        DL = Assets(cfg, (0, 0) + geo.full[:2]).reference(geo.ref)[0]
    CW, CH_ = geo.crop[2], geo.crop[3]
    FS = 1.0 if geo.res <= 1.01 else 0.5
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    gy, gx = np.mgrid[0:CH_, 0:CW].astype(np.float32)
    sw, sh = int(CW * FS), int(CH_ * FS); gys, gxs = np.mgrid[0:sh, 0:sw].astype(np.float32)
    u8 = lambda Y: np.clip(Y, 0, 255).astype(np.uint8)

    def flow(cur, prev):
        a, b = u8(cur), u8(prev)
        if FS != 1: a, b = cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA), cv2.resize(b, (sw, sh), interpolation=cv2.INTER_AREA)
        Fb = dis.calc(a, b, None); Ff = dis.calc(b, a, None)
        fb = Fb + cv2.remap(Ff, gxs + Fb[..., 0], gys + Fb[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        ok = ((fb ** 2).sum(-1) < FS ** 2).astype(np.uint8)
        if FS != 1:
            Fb = cv2.resize(Fb, (CW, CH_), interpolation=cv2.INTER_LINEAR) / FS
            ok = cv2.resize(ok, (CW, CH_), interpolation=cv2.INTER_NEAREST)
        return Fb, ok.astype(np.float32)

    nr, ns = len(geo.REG), geo.nseg
    seam_keys = ('in', 'out', 'inw', 'outw') if ns else ()
    curves = {k: {'r': [], 's': [], 'adj': [], 'valid': [], **{f'seam_{q}': [] for q in seam_keys}, 'tex': [], 'vis': []} for k in flows}
    if DL is not None: curves['底片'] = {**{f'seam_{q}': [] for q in seam_keys}, 'tex': []}
    curves['原片']['mot'] = []
    pairs = [(names[0], k) for k in names[1:]] + [(names[i], names[i + 1]) for i in range(1, len(names) - 1)]
    blk = {f'{b}对{a}': [] for a, b in pairs}
    prev = {}; t0 = time.time()
    for n in range(N):
        try: fr = {k: next(gens[k]) for k in names}
        except StopIteration: N = n; break
        if DL is not None: fr['底片'] = fr['原片'] - np.asarray(DL[n], np.float32)
        Yc = {k: _ycc(fr[k]) for k in curves}
        base = Yc['底片'] if DL is not None else Yc['原片']
        bblur = cv2.GaussianBlur(base[..., 0], (0, 0), geo.res)
        for k, c in curves.items():
            y = Yc[k]
            if k != '底片':
                if k in prev:
                    F, ok = flow(y[..., 0], prev[k][..., 0])
                    R = y - cv2.remap(prev[k], gx + F[..., 0], gy + F[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                    c['r'].append(geo.regstats(np.abs(cv2.GaussianBlur(R[..., 0], (0, 0), geo.res)), ok))
                    c['s'].append([geo.regstats(R[..., j], ok) for j in range(3)])
                    c['adj'].append(geo.regstats(np.abs(y[..., 0] - prev[k][..., 0]))); c['valid'].append(geo.regfrac(ok))
                    if k == '原片' and ns: c['mot'].append(list(geo.segmean('band', np.sqrt((F ** 2).sum(-1)))))
                else:
                    c['r'].append([np.nan] * nr); c['s'].append([[np.nan] * nr] * 3); c['adj'].append([np.nan] * nr); c['valid'].append([np.nan] * nr)
                    if k == '原片' and ns: c['mot'].append([0.0] * ns)
                if ns: c['vis'].append(list(geo.segmean('band', np.abs(cv2.GaussianBlur(y[..., 0], (0, 0), geo.res) - bblur))))
                prev[k] = y
            for q in seam_keys: c[f'seam_{q}'].append([list(geo.segmean(q, y[..., j])) for j in range(3)])
            if ns: c['tex'].append(list(geo.segmean('tex', np.abs(cv2.Laplacian(cv2.GaussianBlur(y[..., 0], (0, 0), 0.7 * geo.res), cv2.CV_32F)))))
        for a, b in pairs: blk[f'{b}对{a}'].append(geo.blocks(np.abs(fr[b] - fr[a])).astype(np.float16))
        if progress and (n % 4 == 0 or n == N - 1): progress(n + 1, N)
    say(f'量完 {N} 帧（{", ".join(names)}），{time.time() - t0:.0f} 秒')
    out = {k: {q: np.array(v, np.float32) for q, v in c.items() if len(v)} for k, c in curves.items()}
    return out, {k: np.array(v) for k, v in blk.items()}, N


# ---------------------------------------------------------------- 判定
def _locmed(x, k=12):
    o = np.full(len(x), np.nan)
    for i in range(len(x)):
        w = np.r_[x[max(0, i - k):i], x[i + 1:i + k + 1]]; w = w[~np.isnan(w)]
        if len(w): o[i] = np.median(w)
    return o


def _runs(flag):
    out, i = [], 0
    flag = np.nan_to_num(np.asarray(flag, float)).astype(bool)
    while i < len(flag):
        if flag[i]:
            j = i
            while j + 1 < len(flag) and flag[j + 1]: j += 1
            out.append((i, j)); i = j + 1
        else: i += 1
    return out


def _r(x, k=2): return None if x is None or not np.isfinite(x) else round(float(x), k)


def detect(V, O, B, geo, N, th=TH):
    """一版的事件。V / O = 这版、原片的曲线；B = 接缝对照（底片或原片）。"""
    ev = []
    for ri, reg in enumerate(geo.REG):
        if geo.RB.get(reg) is None: continue
        grid = reg.startswith('格')
        rv, ro = V['r'][:, ri], O['r'][:, ri]; val = V['valid'][:, ri]
        e = rv / np.maximum(ro, 0.05); k = e / _locmed(e); base = _locmed(rv); kv = rv - base; ko = ro / _locmed(ro)
        g = th['格倍'] if grid else 1.0
        f = (k >= th['跳k'] * g) & (kv >= np.maximum(th['跳差'], th['跳差比'] * base) * g) & (val >= th['有效'])
        for a, b in _runs(f):
            i = a + int(np.nanargmax(k[a:b + 1]))
            ev.append(dict(种类='跳变', 帧=[a, b], 区域=reg, 框=geo.RB[reg], 值=_r(rv[i]), 原片=_r(ro[i]), 本段常态=_r(base[i]),
                           倍数=_r(k[i]), 源片也有=bool(ko[i] >= th['跳源']), 峰=i))
        sv, so = np.nan_to_num(V['s'][:, :, ri]), np.nan_to_num(O['s'][:, :, ri])
        bv = np.zeros((N, 3)); bo = np.zeros((N, 3)); bL = np.ones((N, 3), int)
        cs_v, cs_o = np.cumsum(np.r_[np.zeros((1, 3)), sv], 0), np.cumsum(np.r_[np.zeros((1, 3)), so], 0)
        for L in range(1, th['漂移窗'] + 1):
            idx = np.arange(N); lo = np.maximum(0, idx - L + 1)
            cv_ = np.abs(cs_v[idx + 1] - cs_v[lo]); co_ = np.abs(cs_o[idx + 1] - cs_o[lo])
            u = cv_ > bv; bv[u] = cv_[u]; bL[u] = L; bo = np.maximum(bo, co_)
        thr = np.array([th['漂移Y'], th['漂移C'], th['漂移C']]) * (th['格倍漂'] if grid else 1.0)
        best = bv - bo
        for a, b in _runs((best >= thr).any(1)):
            i = a + int(np.argmax((best[a:b + 1] / thr).max(1))); ch = int(np.argmax(best[i] / thr)); L = int(bL[i, ch])
            ev.append(dict(种类='漂移', 帧=[i - L + 1, i], 区域=reg, 框=geo.RB[reg], 通道=CH[ch], 漂移=_r(sv[i - L + 1:i + 1, ch].sum()),
                           原片=_r(so[i - L + 1:i + 1, ch].sum()), 峰=i, _s=float(best[i, ch] / thr[ch])))
        if grid: continue                                  # 格子不单独报抖动、动作对不上
        d = np.abs(sv - so); d[0] = 0
        tj = np.array([th['抖Y'], th['抖C'], th['抖C']])
        cnt = np.stack([np.convolve((d[:, j] > tj[j]).astype(int), np.ones(th['抖窗'], int), 'same') for j in range(3)], 1)
        for a, b in _runs((cnt >= th['抖帧']).any(1)):
            hit = np.where((d[a:b + 1] > tj).any(1))[0]          # 窗口会把段两头各拉长几帧：帧段只写真正超门槛的头尾
            if len(hit): a, b = a + int(hit[0]), a + int(hit[-1])
            i = a + int(np.argmax((d[a:b + 1] / tj).max(1))); ch = int(np.argmax(d[i] / tj))
            ev.append(dict(种类='抖动', 帧=[a, b], 区域=reg, 框=geo.RB[reg], 通道=CH[ch], 最大=_r(d[i, ch]),
                           超门槛帧数=int((d[a:b + 1, ch] > tj[ch]).sum()), 峰=i, _s=float(d[i, ch] / tj[ch])))
        av, ao = V['adj'][:, ri], O['adj'][:, ri]
        for a, b in _runs((av / np.maximum(ao, 0.05) < th['静比']) & (ao >= th['静原'])):
            if b - a + 1 >= th['静帧']:
                ev.append(dict(种类='动作对不上', 帧=[a, b], 区域=reg, 框=geo.RB[reg], 成片帧差=_r(np.nanmean(av[a:b + 1])),
                               原片帧差=_r(np.nanmean(ao[a:b + 1])), 峰=a))
    if geo.nseg:
        es = (V['seam_in'] - V['seam_out']) - (B['seam_in'] - B['seam_out'])
        ew = (V['seam_inw'] - V['seam_outw']) - (B['seam_inw'] - B['seam_outw'])
        with np.errstate(all='ignore'):
            outer = np.nanmedian(np.abs(V['seam_outw'] - B['seam_outw'])[:, 0, :], 0)
            tex = np.nanmedian(V['tex'] / B['tex'], 0); btex = np.nanmedian(B['tex'], 0)
        mot = O['mot']; vis = V['vis']
        for s in range(geo.nseg):
            box = geo.seg_box[s]
            if geo.excluded(box) or not (outer[s] <= th['缝外侧']): continue
            with np.errstate(all='ignore'):
                mY, mC = np.nanmedian(ew[:, 0, s]), np.nanmedian(ew[:, 1:, s], 0)
            if abs(mY) > th['缝中位'] or np.abs(mC).max() > th['缝C中位']:
                ev.append(dict(种类='接缝整段', 帧=[0, N - 1], 区域=f'接缝段{s}', 框=box, 中位Y=_r(mY), 中位Cb=_r(mC[0]), 中位Cr=_r(mC[1]),
                               峰=int(np.nanargmax(np.abs(ew[:, 0, s]))), _s=max(abs(mY) / th['缝中位'], np.abs(mC).max() / th['缝C中位'])))
            if (tex[s] < th['纹理低'] or tex[s] > th['纹理高']) and btex[s] >= th['纹理底']:
                ev.append(dict(种类='接缝纹理', 提示=True, 帧=[0, N - 1], 区域=f'接缝段{s}', 框=box, 纹理比=_r(tex[s]), 底纹理=_r(btex[s]), 峰=0))
            eY = es[:, 0, s]
            if np.isnan(eY).all(): continue
            dev = eY - np.nanmedian(eY); dj = np.r_[0, np.abs(np.diff(eY))]
            f = (np.abs(dev) > th['缝帧']) | (dj > th['缝跳']) | ((mot[:, s] > th['缝动']) & (np.abs(dev) > th['缝动差']))
            for a, b in _runs(f):
                i = a + int(np.nanargmax(np.abs(dev[a:b + 1])))
                ev.append(dict(种类='接缝', 帧=[a, b], 区域=f'接缝段{s}', 框=box, 差Y=_r(eY[i]), 常态Y=_r(np.nanmedian(eY)), 差Cb=_r(es[i, 1, s]),
                               差Cr=_r(es[i, 2, s]), 跳=_r(dj[i]), 接缝运动=_r(mot[i, s]), 接缝可见度=_r(vis[i, s]), 峰=i,
                               _s=max(abs(dev[i]) / th['缝帧'], dj[i] / th['缝跳'])))
    return ev


def blockevents(cm, geo, cls_ok, th=TH):
    """块差 > 门槛：同帧连通并框，相邻帧框重叠连成段；只有一块又 < 4 的当编码噪声。"""
    segs = []; BS = geo.BS; cx, cy = geo.crop[:2]
    for n in range(cm.shape[0]):
        m = (cm[n].astype(np.float32) > th['块']) & np.isin(geo.bcls, cls_ok)
        if not m.any(): continue
        lab, _ = nd.label(m, np.ones((3, 3)))
        for sl in nd.find_objects(lab):
            y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
            box = [cx + x0 * BS, cy + y0 * BS, cx + x1 * BS, cy + y1 * BS]; mx = float(cm[n][sl].max()); nb = int((lab[sl] > 0).sum())
            for g in segs:
                if g['帧'][1] in (n, n - 1) and not (box[2] <= g['框'][0] or g['框'][2] <= box[0] or box[3] <= g['框'][1] or g['框'][3] <= box[1]):
                    g['帧'][1] = n; g['框'] = [min(g['框'][0], box[0]), min(g['框'][1], box[1]), max(g['框'][2], box[2]), max(g['框'][3], box[3])]
                    g['最大差'] = max(g['最大差'], round(mx, 1)); g['块数'] += nb; break
            else:
                segs.append({'帧': [n, n], '框': box, '最大差': round(mx, 1), '块数': nb})
    return [g for g in segs if not (g['块数'] == 1 and g['最大差'] < 4)]


def _sev(e, th=TH):
    t = e['种类']
    if '_s' in e: s = e['_s']
    elif t == '跳变': s = e['倍数'] / th['跳k']
    elif t == '动作对不上': s = e['原片帧差'] / max(e['成片帧差'], 0.05) * th['静比']
    elif t == '越界改动': s = e['最大差'] / th['块']
    else: s = 1.0
    if e['区域'].startswith('格'): s /= (th['格倍漂'] if t in ('漂移', '抖动') else th['格倍'])
    return round(float(s), 2)


def merge(ev, boxes=()):
    pri = lambda r: 0 if r in boxes else {'替换区': 1, '羽化带': 2, '外圈': 3, '替换区外': 4}.get(r, 5 if r.startswith('接缝') else 6)
    ev = sorted([dict(e, 严重=_sev(e)) for e in ev if not e.get('源片也有') and not e.get('提示')], key=lambda e: (pri(e['区域']), -e['严重']))
    out = []
    for e in ev:
        g = next((o for o in out if o['种类'] == e['种类'] and (abs(o['峰'] - e['峰']) <= 1 or not (o['帧'][1] < e['帧'][0] or e['帧'][1] < o['帧'][0]))
                  and not (o['种类'].startswith('接缝') and o['区域'] != e['区域'])), None)
        if g is None: out.append(dict(e)); continue
        if e['区域'].startswith('格'):
            if e['严重'] > g.get('_g', 0): g['最重的格'], g['格框'], g['_g'] = e['区域'], e['框'], e['严重']
        else: g.setdefault('也在', []).append(e['区域'])
    for o in out:
        o.pop('_g', None); o.pop('_s', None)
    return sorted(out, key=lambda e: -e['严重'])


def _meet(a, b, pad=0):
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def match(e1, e2, res=1.0):
    if e1['种类'] != e2['种类']: return False
    if e1['帧'][1] + 2 < e2['帧'][0] or e2['帧'][1] + 2 < e1['帧'][0]: return False
    if e1['区域'] == e2['区域']: return True
    if e1['种类'].startswith('接缝'): return _meet(e1['框'], e2['框'], 16 * res)      # 两版替换区不一样时接缝段号对不上，按位置
    return _meet(e1['框'], e2['框']) and e1['区域'][:1] == e2['区域'][:1] and e1['区域'][:1] in ('格', '替')


def three_way(old, new, res=1.0):
    both, nw, used = [], [], set()
    for e in new:
        j = next((j for j, o in enumerate(old) if j not in used and match(e, o, res)), None)
        if j is None: nw.append(e)
        else:
            used.add(j); r = e['严重'] / max(old[j]['严重'], 1e-3)
            both.append(dict(e, 变化='变轻' if r < 0.7 else ('变重' if r > 1.3 else '差不多'), 旧版严重=old[j]['严重']))
    return {'新出现': nw, '两版都有': both, '消失': [o for j, o in enumerate(old) if j not in used]}


# ---------------------------------------------------------------- 图
def _bgr(f): return cv2.cvtColor(np.clip(f, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR)
KIND = {'跳变': 'JUMP', '接缝': 'SEAM', '动作对不上': 'FROZEN', '漂移': 'DRIFT', '抖动': 'FLICKER', '越界改动': 'LEAK', '接缝整段': 'SEAM-ALL'}


def contact_sheet(path, geo, curves, labels, ev, vpath, opath, N, reg='替换区'):
    """上：区域纹理残差曲线（原片灰、旧版蓝、这版红；红点 = 可疑峰值，绿线 = 必查帧）；下：每条可疑一行
    「原片 n−1 | 原片 n | 这版 n−1 | 这版 n | |这版 n − n−1|×4」。图上只写英文和数字（OpenCV 写不了中文），说明在 JSON 里。"""
    W = 1600; H1 = 260; img = np.full((H1, W, 3), 255, np.uint8); ri = geo.REG.index(reg)
    X = lambda n: int(40 + (W - 60) * n / max(1, N - 1))
    allv = np.concatenate([c['r'][:, ri] for c in curves.values()]); top = (np.nanpercentile(allv, 99.5) if np.isfinite(allv).any() else 1) * 1.15 or 1
    Y = lambda v: int(H1 - 25 - (H1 - 45) * min(v, top) / top)
    step = 24 if N > 48 else 8
    for n in range(0, N, step): cv2.line(img, (X(n), H1 - 25), (X(n), 15), (235, 235, 235), 1); cv2.putText(img, str(n), (X(n) - 8, H1 - 8), 0, 0.4, (0, 0, 0), 1)
    for m in geo.must: cv2.line(img, (X(m['帧']), 15), (X(m['帧']), H1 - 25), (0, 160, 0), 1)
    for (k, c), col in zip(curves.items(), [(150, 150, 150), (40, 40, 220), (200, 120, 40)]):
        v = c['r'][:, ri]; pts = [(X(n), Y(v[n])) for n in range(N) if np.isfinite(v[n])]
        if len(pts) > 1: cv2.polylines(img, [np.int32(pts)], False, col, 1, cv2.LINE_AA)
    for e in ev:
        cv2.circle(img, (X(e['峰']), 20), 5, (0, 0, 255), -1); cv2.putText(img, str(e['峰']), (X(e['峰']) + 6, 24), 0, 0.45, (0, 0, 255), 1)
    cv2.putText(img, f'texture residual in replaced area: grey=orig red={labels[1]}' + (f' blue={labels[2]}' if len(labels) > 2 else '') + '  green=must-check',
                (40, 12), 0, 0.42, (0, 0, 0), 1)
    rows = [img]; cx, cy, cw, ch = geo.crop
    for e in ev[:6]:
        n = e['峰']; x0, y0, x1, y1 = e.get('格框') or e['框']; p = int(24 * geo.res)
        x0, y0, x1, y1 = max(cx, x0 - p), max(cy, y0 - p), min(cx + cw, x1 + p), min(cy + ch, y1 + p)
        sl = (slice(y0 - cy, y1 - cy), slice(x0 - cx, x1 - cx))
        n0 = max(0, n - 1)
        fo = list(_reader(opath, geo, n0, n - n0 + 1)); fv = list(_reader(vpath, geo, n0, n - n0 + 1))
        if not fo or not fv: continue
        a0, a, b0, b = fo[0][sl], fo[-1][sl], fv[0][sl], fv[-1][sl]
        heat = cv2.applyColorMap(np.clip(np.abs(b - b0).mean(2) * 4, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        tiles = [_bgr(t) for t in (a0, a, b0, b)] + [heat]; th_ = 230
        tiles = [cv2.resize(t, (max(1, int(t.shape[1] * th_ / t.shape[0])), th_), interpolation=cv2.INTER_NEAREST if t.shape[0] < th_ else cv2.INTER_AREA) for t in tiles]
        row = np.full((th_ + 22, W, 3), 255, np.uint8); xx = 0
        for t, lab in zip(tiles, [f'orig {n0}', f'orig {n}', f'{labels[1]} {n0}', f'{labels[1]} {n}', f'|{n}-{n0}| x4']):
            if xx + t.shape[1] > W: break
            row[22:, xx:xx + t.shape[1]] = t; cv2.putText(row, lab, (xx + 3, 15), 0, 0.45, (0, 0, 0), 1); xx += t.shape[1] + 6
        cv2.putText(row, f"{KIND.get(e['种类'], '?')} {e['帧']}", (min(xx + 6, W - 200), 40), 0, 0.55, (0, 0, 200), 1)
        rows.append(row)
    plat.imwrite(path, np.vstack(rows))


def seam_heat(path, geo, V, B):
    if not geo.nseg: return False
    e = np.abs((V['seam_in'] - V['seam_out']) - (B['seam_in'] - B['seam_out']))[:, 0, :].T
    img = cv2.applyColorMap(np.clip(np.nan_to_num(e) / 6 * 255, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    img = cv2.resize(img, (1600, 22 * e.shape[0]), interpolation=cv2.INTER_NEAREST)
    for s in range(e.shape[0]):
        cv2.putText(img, f'seg{s}' + (' skip' if geo.excluded(geo.seg_box[s]) else ''), (3, 22 * s + 15), 0, 0.45, (255, 255, 255), 1)
    plat.imwrite(path, img); return True


def nine_grid(out, geo, opath, vpath, old, pts, label):
    """3 个时间点 × 3×3 原尺寸格：每格和原片的差、清晰度比、色偏、颜色块残留（纯红 / 纯绿）、和旧版的差；总览图 + 每格原尺寸 PNG。"""
    from .frames import _one
    FW, FH = geo.full[:2]; tab = []
    os.makedirs(os.path.join(out, '九宫格'), exist_ok=True)
    lw = np.float32([.2126, .7152, .0722])
    for n in pts:
        o = _one(opath, n, None, (FW, FH)) * 255; v = _one(vpath, n, None, (FW, FH)) * 255
        od = _one(old, n, None, (FW, FH)) * 255 if old else None
        ov = _bgr(v)
        for i in range(3):
            for j in range(3):
                sl = (slice(FH * i // 3, FH * (i + 1) // 3), slice(FW * j // 3, FW * (j + 1) // 3))
                a, b = o[sl], v[sl]
                d = np.abs(cv2.GaussianBlur(b, (0, 0), 1) - cv2.GaussianBlur(a, (0, 0), 1)).mean(2)
                la, lb = cv2.Laplacian(a @ lw, cv2.CV_32F).var(), cv2.Laplacian(b @ lw, cv2.CV_32F).var()
                red = (b[..., 0] > 240) & (b[..., 1] < 20) & (b[..., 2] < 20); grn = (b[..., 1] > 240) & (b[..., 0] < 20) & (b[..., 2] < 20)
                r = dict(帧=int(n), 格=f'{i}{j}', 平均差=_r(d.mean()), 超3占比=_r((d > 3).mean(), 4), 清晰度比=_r(lb / max(la, 1e-6), 3),
                         色偏=[_r(x) for x in (b - a).mean((0, 1))], 色块残留=int(red.sum() + grn.sum()))
                if od is not None: r['对旧版平均差'] = _r(np.abs(b - od[sl]).mean())
                r['没动'] = bool(r['平均差'] < 0.3 and r['超3占比'] < 0.001)
                r['可疑'] = bool((not r['没动']) and (abs(r['清晰度比'] - 1) > 0.15 or max(map(abs, r['色偏'])) > 1.5 or r['色块残留'] > 50
                                                    or (r.get('对旧版平均差') or 0) > 3))
                tab.append(r)
                plat.imwrite(os.path.join(out, '九宫格', f'{n}_{i}{j}.png'), ov[sl])
                y0, x0 = FH * i // 3, FW * j // 3; th_ = max(1, int(geo.res))
                cv2.rectangle(ov, (x0, y0), (FW * (j + 1) // 3 - 1, FH * (i + 1) // 3 - 1), (0, 0, 255) if r['可疑'] else (255, 255, 255), 3 * th_ if r['可疑'] else th_)
                txt = f'{i}{j} same' if r['没动'] else f"{i}{j} d{r['平均差']} s{r['清晰度比']} c{r['色偏'][0]:+.1f},{r['色偏'][1]:+.1f},{r['色偏'][2]:+.1f}"
                for col, w in (((0, 0, 0), 4), ((255, 255, 255), 1)):
                    cv2.putText(ov, txt, (x0 + 8 * th_, y0 + 26 * th_), 0, 0.7 * th_, col, w * th_)
        plat.imwrite(os.path.join(out, f'九宫格_{n}.png'), cv2.resize(ov, (1600, int(FH * 1600 / FW)), interpolation=cv2.INTER_AREA))
    return tab


# ---------------------------------------------------------------- 一次审片
def run(a, progress=None, say=print):
    """worker 调：a = {cfg, video, old, cfg_old, old_note, out, boxes, frames}。返回总览（也存 总览.json）。"""
    t0 = time.time(); out = a['out']; os.makedirs(out, exist_ok=True)
    cfg = a['cfg']; boxes = a.get('boxes') or {}
    say('算几何…'); geo = geometry(cfg, boxes)
    N = min(probe(cfg['原片'])[2], cfg['帧数'])
    old = a.get('old'); geo_o = None
    if old:
        geo_o = geometry(a['cfg_old'], boxes) if a.get('cfg_old') else geo
        if geo_o.sig() == geo.sig(): geo_o = geo
    vids = {'原片': cfg['原片'], **({'旧版': old} if old else {}), '这版': a['video']}     # 相邻两个做块比较：「这版对旧版」
    flows = ['原片', '这版'] + (['旧版'] if old and geo_o is geo else [])
    tot = [0]
    def prog(done, total):
        if progress: progress(done + tot[0], N * (2 if old and geo_o is not geo else 1))
    C, BL, N = measure(cfg, geo, vids, flows, N, say, prog)
    Co, BLo = None, {}
    if old and geo_o is not geo:
        say('旧版的替换区不一样，按旧版的设置再量一遍…'); tot[0] = N
        Co, BLo, _ = measure(a['cfg_old'], geo_o, {'原片': a['cfg_old']['原片'], '旧版': old}, ['原片', '旧版'], N, say, prog)
    base = '底片' if geo.ref else '原片'
    ev = detect(C['这版'], C['原片'], C[base], geo, N)
    for s in blockevents(BL['这版对原片'], geo, ['外']): ev.append(dict(种类='越界改动', 区域='替换区外', **s, 峰=s['帧'][0]))
    rep = merge(ev, tuple(boxes))
    hints = [e for e in ev if e.get('提示')]
    R = {'事件': ev}
    if old:
        if Co is None: evo = detect(C['旧版'], C['原片'], C[base], geo, N); bo = BL['旧版对原片']; g2 = geo
        else: evo = detect(Co['旧版'], Co['原片'], Co['底片' if geo_o.ref else '原片'], geo_o, N); bo = BLo['旧版对原片']; g2 = geo_o
        for s in blockevents(bo, g2, ['外']): evo.append(dict(种类='越界改动', 区域='替换区外', **s, 峰=s['帧'][0]))
        repo = merge(evo, tuple(boxes)); R['旧版事件'] = evo
        tri = three_way(repo, rep, geo.res)
        cm = BL['这版对旧版']
        chg = {cl: blockevents(cm, geo, [cl]) for cl in ('替换区', '羽化带', '外')}
    noise = {k: _r(np.percentile(v.astype(np.float32)[:, geo.bcls == '外'], 99.9)) if (geo.bcls == '外').any() else None
             for k, v in BL.items()}
    # 必查帧：报这一版在替换区的倍数
    ri = 0; rv, ro = C['这版']['r'][:, ri], C['原片']['r'][:, ri]
    with np.errstate(all='ignore'):
        e = rv / np.maximum(ro, 0.05); kk = e / _locmed(e)
    must = [dict(m, 倍数=_r(kk[m['帧']])) for m in geo.must if m['帧'] < N]
    say('出图…')
    figs = []
    cur = {'原片': C['原片'], '这版': C['这版'], **({'旧版': C['旧版']} if old and '旧版' in C else {})}
    lab = ['orig', 'new'] + (['old'] if '旧版' in cur else [])
    contact_sheet(os.path.join(out, '接触表.png'), geo, cur, lab, rep, a['video'], cfg['原片'], N); figs.append('接触表')
    if old and tri['新出现']:
        contact_sheet(os.path.join(out, '接触表_新出现.png'), geo, cur, lab, tri['新出现'], a['video'], cfg['原片'], N); figs.append('接触表_新出现')
    if seam_heat(os.path.join(out, '接缝热力图.png'), geo, C['这版'], C[base]): figs.append('接缝热力图')
    pts = [int(x) for x in a.get('frames') or [N // 4, N // 2, 3 * N // 4] if 0 <= int(x) < N]
    grid = nine_grid(out, geo, cfg['原片'], a['video'], old, pts, '这版')
    figs += [f'九宫格_{n}' for n in pts]
    rel = lambda p: os.path.relpath(p, a.get('dir') or os.path.dirname(out)) if p else None
    flat = lambda e: {k: v for k, v in e.items() if k not in ('格框',)}
    ov = {'审片': os.path.basename(out), '视频': rel(a['video']), '这版设置': a.get('cfg_note'), '旧版': rel(old), '旧版设置': a.get('old_note'),
          '帧数': N, '用时秒': round(time.time() - t0),
          '摘要': {'结论': ('有新出现' if old and tri['新出现'] else '有可疑' if rep else '没发现可疑'), '可疑': len(rep),
                   '源片也有': sum(bool(e.get('源片也有')) for e in ev if not e['区域'].startswith('格')), '提示': len(hints),
                   '越界改动段': sum(e['种类'] == '越界改动' for e in rep), '编码噪声底': noise,
                   '接缝对照': base, '接缝段数': geo.nseg},
          '可疑': [flat(e) for e in rep[:TOP]] + ([{'还有': len(rep) - TOP}] if len(rep) > TOP else []),
          '必查帧': must,
          '九宫格': {'帧': pts, '可疑格': [r for r in grid if r['可疑']]},
          '图': figs,
          '说明': 'qc_get(project, run=审片, part=可疑|三分类|改动图|曲线|接缝|九宫格|提示|事件) 取细节数字；frame_get(layer="qc", name="审片/图名") 看图'}
    if old:
        ov['三分类'] = {'新出现': [flat(e) for e in tri['新出现'][:TOP]], '消失': [flat(e) for e in tri['消失'][:8]],
                     '消失条数': len(tri['消失']), '两版都有条数': len(tri['两版都有'])}
        ov['改动图'] = {('替换区外' if cl == '外' else cl): {'段数': len(s), '帧': [min(x['帧'][0] for x in s), max(x['帧'][1] for x in s)] if s else None,
                                                     '最大差': max([x['最大差'] for x in s], default=0), **({'段': s[:6]} if cl != '替换区' else {})}
                     for cl, s in chg.items()}
        R['三分类'] = tri; R['改动图'] = chg
    R.update(可疑=rep, 提示=hints, 九宫格=grid, 门槛=TH, 必查帧=must)
    json.dump(_js(ov), open(os.path.join(out, '总览.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    json.dump(_js(R), open(os.path.join(out, '细节.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    np.savez_compressed(os.path.join(out, '曲线.npz'), **{f'{k}|{q}': v for k, c in C.items() for q, v in c.items()})
    json.dump({'REG': geo.REG, 'RB': geo.RB, 'seg_box': geo.seg_box, 'N': N, 'crop': list(geo.crop)},
              open(os.path.join(out, '几何.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    return _js(ov)


def _js(x):
    if isinstance(x, dict): return {str(k): _js(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)): return [_js(v) for v in x]
    if isinstance(x, (np.integer,)): return int(x)
    if isinstance(x, (np.floating, float)): return None if not np.isfinite(x) else round(float(x), 3)
    if isinstance(x, np.bool_): return bool(x)
    if isinstance(x, np.ndarray): return _js(x.tolist())
    return x


PARTS = ('总览', '可疑', '三分类', '改动图', '曲线', '接缝', '九宫格', '提示', '事件', '必查帧', '门槛')


def get(proj_dir, run, part='总览', frames=None, region=''):
    """qc_get：读一次审片的细节。曲线：区域（不给 = 替换区）在给定帧（不给 = 可疑峰值前后）的纹理残差、带符号残差、帧差（这版 / 原片 / 旧版）；
    接缝：每段的位置、整段中位（宽条带）、最大偏离和在第几帧。"""
    qc_root = os.path.realpath(os.path.join(proj_dir, '审片'))
    ok_name = isinstance(run, str) and bool(run) and run not in ('.', '..') and not any(c in run for c in ('/', '\\', '\0'))
    d = os.path.realpath(os.path.join(qc_root, run)) if ok_name else ''
    if not d or not d.startswith(qc_root + os.sep) or not os.path.isdir(d):
        have = sorted(os.listdir(qc_root)) if os.path.isdir(qc_root) else []
        raise ValueError(f'没有这次审片：{run}（有 {have[-8:]}）')
    if part not in PARTS: raise ValueError(f'part 只能是 {" / ".join(PARTS)}')
    if part == '总览': return json.load(open(os.path.join(d, '总览.json'), encoding='utf-8'))
    R = json.load(open(os.path.join(d, '细节.json'), encoding='utf-8'))
    if part in ('可疑', '提示', '九宫格', '门槛', '必查帧'): return {part: R.get(part)}
    if part == '三分类': return {part: R.get('三分类') or '这次没有旧版'}
    if part == '改动图': return {part: R.get('改动图') or '这次没有旧版'}
    if part == '事件': return {'这版': R['事件'], '旧版': R.get('旧版事件')}
    g = json.load(open(os.path.join(d, '几何.json'), encoding='utf-8')); Z = np.load(os.path.join(d, '曲线.npz'))
    names = sorted({k.split('|')[0] for k in Z.files})
    if part == '曲线':
        reg = region or '替换区'
        if reg not in g['REG']: raise ValueError(f'没有区域 {reg}（有 {g["REG"]}）')
        ri = g['REG'].index(reg); N = g['N']
        if not frames:
            pk = sorted({e['峰'] for e in R['可疑'][:4]})
            frames = sorted({f for p in pk for f in range(max(0, p - 3), min(N, p + 4))}) or list(range(min(N, 24)))
        frames = [int(f) for f in frames if 0 <= int(f) < N][:120]
        out = {'区域': reg, '框': g['RB'].get(reg), '帧': frames}
        for k in names:
            if f'{k}|r' not in Z.files: continue
            out[k] = {'纹理残差': [_r(Z[f'{k}|r'][f, ri]) for f in frames], '帧差': [_r(Z[f'{k}|adj'][f, ri]) for f in frames],
                      '带符号残差YCbCr': [[_r(Z[f'{k}|s'][f, j, ri]) for j in range(3)] for f in frames]}
        return out
    if part == '接缝':
        if not g['seg_box']: return {'接缝': '没有接缝（整个工作区都算替换区）'}
        base = '底片' if '底片|seam_in' in Z.files else '原片'
        V, B = {q: Z[f'这版|{q}'] for q in ('seam_in', 'seam_out', 'seam_inw', 'seam_outw')}, {q: Z[f'{base}|{q}'] for q in ('seam_in', 'seam_out', 'seam_inw', 'seam_outw')}
        es = (V['seam_in'] - V['seam_out']) - (B['seam_in'] - B['seam_out']); ew = (V['seam_inw'] - V['seam_outw']) - (B['seam_inw'] - B['seam_outw'])
        rows = []
        with np.errstate(all='ignore'):
            for s, box in enumerate(g['seg_box']):
                eY = es[:, 0, s]
                if np.isnan(eY).all(): continue
                dev = np.abs(eY - np.nanmedian(eY))
                rows.append({'段': s, '框': box, '整段中位Y': _r(np.nanmedian(ew[:, 0, s])), '整段中位Cb': _r(np.nanmedian(ew[:, 1, s])),
                             '整段中位Cr': _r(np.nanmedian(ew[:, 2, s])), '最大偏离': _r(np.nanmax(dev)), '在第几帧': int(np.nanargmax(dev))})
        return {'接缝对照': base, '接缝': rows}


# ---------------------------------------------------------------- 引擎：交任务前把参数备好
def job_args(P, args, jid):
    """这版 = video（不给 = 最新一版成片）；旧版 = old（不给 = 成片记录里这版的上一版；"无" = 不比）。
    每版的合成设置取它出片时的工程快照（历史/v版本.json：替换区可能和现在不一样）；软件外做的成片没有记录，用当前设置并注明。"""
    from .project import Project, ProjectError, upgrade
    d = P.data; recs = d.get('成片') or []
    ab = lambda p: os.path.abspath(P.path(p))
    v = ab(args['video']) if args.get('video') else (ab(recs[-1]['文件']) if recs else None)
    if not v or not os.path.exists(v): raise ProjectError('没有要审的成片（给 video，或先出成片）')
    idx = next((i for i, r in enumerate(recs) if ab(r['文件']) == v), None)

    def cfg_for(path):
        i = next((i for i, r in enumerate(recs) if ab(r['文件']) == path), None)
        rev = recs[i].get('工程版本') if i is not None else None
        f = os.path.join(P.dir, '历史', f'v{rev:05d}.json') if rev is not None else None
        if f and os.path.exists(f):
            Q = Project(P.dir, lock=False)
            with open(f, encoding='utf-8') as fh: Q.data = json.load(fh)
            upgrade(Q.data); Q._relocate()
            try: return Q.compose_cfg(), f'出片时的设置（工程版本 {rev}）'
            except ProjectError: pass
        return P.compose_cfg(), '当前设置（这一版没有出片记录，或找不到当时的设置）'

    old = args.get('old')
    if old in ('无', 'none', '-'): old = None
    elif old: old = ab(old)
    elif idx is not None and idx > 0: old = ab(recs[idx - 1]['文件'])
    elif idx is None and recs: old = next((ab(r['文件']) for r in reversed(recs) if ab(r['文件']) != v), None)
    if old and not os.path.exists(old): raise ProjectError(f'旧版不存在：{old}')
    cfg, note = cfg_for(v)
    if cfg.get('出片', {}).get('方式') == '透明': raise ProjectError('透明出片（抠像）还不能审片')
    cfg_old, onote = cfg_for(old) if old else (None, None)
    regions = {str(k): [int(x) for x in b] for k, b in (args.get('regions') or {}).items()}
    for k, b in regions.items():
        if len(b) != 4 or b[2] <= b[0] or b[3] <= b[1]: raise ProjectError(f'区域「{k}」要是 [x0,y0,x1,y1]（原片坐标）')
    stem = os.path.splitext(os.path.basename(v))[0]
    return {'cfg': cfg, 'cfg_note': note, 'video': v, 'old': old, 'cfg_old': cfg_old, 'old_note': onote,
            'out': os.path.join(P.dir, '审片', f'{stem}_{jid}'), 'dir': P.dir, 'boxes': regions, 'frames': args.get('frames')}
