"""合成：矩形整块替换 + 逐帧调色 + 多段交叉淡化 + 出片。

由 01-项目/打补丁/_tools/patchkit/合成.py（2026-10-17，第16、18镜逐字节复现过）搬来。
运算顺序和数据类型（float32 / float64）原样照搬，tests/regression/核对.sh 拿第16、18镜的基准 md5 核对；
改这里的任何运算前先想清楚会不会破坏逐像素复现，改完必须跑核对。

和旧脚本的区别（都不影响送进编码器的像素）：
- 设置从工程文件来（字典），不再 runpy 读设置单
- 编码帧率取原片的（旧脚本写死 24）；原片没有音轨也能出片（0:a?）
- 叠回原片时叠加位深可选（出片.叠加位深：10 = 新默认，保留 10 位原片；8 = 旧脚本做法，只为复现第16镜）
- 两遍压缩后默认删掉无损中间文件（出片.保留中间文件 = True 时保留）
- 色彩标签（2026-10-20，第19镜）：一律按**原片**标的矩阵（Flow 出的原片标 BT.601 smpte170m + sRGB 传输）。
  补丁也按原片的矩阵解，不看补丁自己的标签：实测 Flow 把我们给它的素材 YUV 码值原样搬回来、一律标 601（拟合补丁 YUV ← 导出 YUV 是单位矩阵），
  补丁码值 = 导出码值，导出也按原片的矩阵和标签编（export.py）。非 709 原片：成片沿用原片的标签，框外逐位不动（用户选的 A）。
  709 / 没标的原片照旧，字符串和以前一模一样
- 替换区修改（2026-10-21，用户定的人工审核）：补丁的「替换区修改」= 用笔刷在自动替换区上加减的笔画，每笔有范围（不给 = 整段，
  给 [起, 止] = 只这几帧，头尾各 4 帧渐变）。有修改时替换区 = 矩形并集 + 加的 − 减的（只加在补丁画面里），羽化按离替换区的距离；
  没有修改时这条路不走，送进编码器的像素和以前逐字节一样
- 多段补丁的「衔接」=「慢衔接」（2026-10-21，第4镜 V4 转正，slowjoin.py）：不叠化，接点选两段最像的帧，纹理几帧换过去、形状颜色约 1 秒慢慢对过去；
  没设「衔接」的工程照旧交叉淡化
- 出片.编码 = 「预览」：同一套合成，硬件 HEVC 快速编码（工程/缓存/预览/，给人整段播一遍看）；不做两遍压缩
"""
import functools, json, os, re, subprocess
import numpy as np, cv2

from . import plat

CONV = 'scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int'
TAGS = ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709']
MATRIX = {'smpte170m': 'smpte170m', 'bt470bg': 'bt470', 'bt2020nc': 'bt2020', 'bt2020c': 'bt2020', 'smpte240m': 'smpte240m', 'fcc': 'fcc'}


@functools.lru_cache(maxsize=64)
def color_of(path):
    """片子的色彩标签：{'矩阵': ffmpeg scale 用的名字, '标签': ffmpeg 输出参数, 'setparams': 滤镜参数, '709': 是不是标准 709}。
    没标或标 709 = 标准 709（和以前一样）；标了别的矩阵 = 按它解码，成片沿用它的三项标签。"""
    try:
        out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                              'stream=color_space,color_transfer,color_primaries', '-of', 'json', path],
                             capture_output=True, text=True).stdout
        st = (json.loads(out).get('streams') or [{}])[0]
    except (json.JSONDecodeError, OSError):
        st = {}
    cs = st.get('color_space')
    if cs not in MATRIX:
        return {'矩阵': 'bt709', '标签': list(TAGS), 'setparams': 'color_primaries=bt709:color_trc=bt709:colorspace=bt709', '709': True}
    ok = lambda v: isinstance(v, str) and bool(re.fullmatch(r'[A-Za-z0-9_.-]+', v)) and v not in ('unknown', 'reserved')
    pri = st.get('color_primaries') if ok(st.get('color_primaries')) else 'bt709'
    trc = st.get('color_transfer') if ok(st.get('color_transfer')) else 'bt709'
    return {'矩阵': MATRIX[cs], '标签': ['-color_primaries', pri, '-color_trc', trc, '-colorspace', cs],
            'setparams': f'color_primaries={pri}:color_trc={trc}:colorspace={cs}', '709': False}


def conv(path, matrix=None):
    """这个片子的解码转换（tv → 全范围 RGB）：按 matrix（补丁传原片的），不给就按它自己标的矩阵。709 = CONV 原样。"""
    m = matrix or color_of(path)['矩阵']
    return CONV if m == 'bt709' else CONV.replace('in_color_matrix=bt709', f'in_color_matrix={m}')


# ---------- 读素材 ----------
def probe(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-select_streams', 'v:0', '-show_entries',
                          'stream=width,height,nb_read_packets', '-of', 'json', path],
                         capture_output=True, text=True, check=True).stdout
    s = json.loads(out)['streams'][0]
    return int(s['width']), int(s['height']), int(s['nb_read_packets'])


def frame_rate(path):
    """原片帧率，ffmpeg 能直接用的分数字符串（如 24/1、24000/1001）。"""
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=r_frame_rate',
                          '-of', 'csv=p=0', path], capture_output=True, text=True, check=True).stdout
    return out.split()[0]   # 有「流组」的 mp4 会把同一条视频流列两遍（10-17 第18镜原片），只取第一行


def timecode(path):
    tc = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream_tags=timecode:format_tags=timecode',
                         '-of', 'csv=p=0', path], capture_output=True, text=True).stdout.split()
    return tc[0] if tc else None


def frames(path, w, h, crop=None, start=0, count=None, matrix=None):
    """tv → rgb48 全范围（矩阵 = matrix，不给按片子自己标的，见 color_of），逐帧 float32（0–1）。crop=(x, y, w, h) 在解码时裁（色度插值在裁切边上和整幅不同）。"""
    vf = (f'crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]},' if crop else '') + conv(path, matrix) + ',format=rgb48le'
    if start or count:
        vf = f"select='between(n,{start},{start + (count or 10**6) - 1})'," + vf
    cmd = ['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-vf', vf, '-fps_mode', 'passthrough', '-f', 'rawvideo', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=10**8)
    if crop: w, h = crop[2], crop[3]
    n = w * h * 6
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n: break
            yield np.frombuffer(b, np.uint16).reshape(h, w, 3).astype(np.float32) / 65535
    finally:   # 没读完就不要了（只取前几帧、补丁比原片长）：直接停掉 ffmpeg，免得它刷 Broken pipe
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()


def luma(a): return a @ np.float32([0.2126, 0.7152, 0.0722])


def ramp(v, a, b):
    """余弦过渡：v ≤ a 为 0，v ≥ b 为 1。"""
    t = np.clip((v - a) / (b - a), 0, 1); return 0.5 - 0.5 * np.cos(np.pi * t)


def sharpen(img, amt, sigma=1.0):
    if amt <= 0: return img
    bl = cv2.GaussianBlur(img, (0, 0), sigma)
    return img + amt * (img - bl)


# ---------- 一个补丁 ----------
class 补丁:
    def __init__(self, cfg, ws, xs, ys, matrix='bt709'):
        self.cfg, self.name = cfg, cfg['名字']
        self.mat = matrix                    # 按原片的矩阵解（补丁码值 = 导出码值，标签不可信）
        X0, Y0, W, H = ws
        self.size = (W, H)
        self.segs = []
        for s in cfg['段']:
            pw, ph, pn = probe(s['文件'])
            self.segs.append(dict(path=s['文件'], st=s['起点'], w=pw, h=ph, n=pn, fmap=s.get('帧映射')))
        t = cfg['变换']
        a = np.deg2rad(t.get('旋转', 0.0)); c, sn = t['缩放'] * np.cos(a), t['缩放'] * np.sin(a)
        self.t = t
        self.M = np.float32([[c, -sn, t['tx'] - X0], [sn, c, t['ty'] - Y0]])
        # 每段可以有自己的变换（认补丁时各段分别配准；Flow 各段是分开生成的）。没有就用补丁的
        self.Ms = []
        for s in cfg['段']:
            ts = s.get('变换')
            if ts:
                a_ = np.deg2rad(ts.get('旋转', 0.0)); c_, s_ = ts['缩放'] * np.cos(a_), ts['缩放'] * np.sin(a_)
                self.Ms.append(np.float32([[c_, -s_, ts['tx'] - X0], [s_, c_, ts['ty'] - Y0]]))
            else:
                self.Ms.append(self.M)
        self.interp = {'cubic': cv2.INTER_CUBIC, 'area': cv2.INTER_AREA, 'linear': cv2.INTER_LINEAR}[cfg.get('插值', 'cubic')]
        self._ws_origin = (X0, Y0)
        self._ext_mask = cfg.get('_替换区遮罩')
        self._ext_arr = np.load(self._ext_mask['文件'], mmap_mode='r') if self._ext_mask else None
        if self._ext_arr is not None:
            self.alpha = self._ext_alpha_frame(0)
            mx = np.asarray(self._ext_arr[:, self._ext_mask['对象']]).max(0)
            self.alpha_max = self._place_ext_u8(mx)
        else:
            self.alpha = self._alpha(xs, ys)
            self.alpha_max = self.alpha       # 全段最大（审片定区域用）；有「只改一段」的修改时比 alpha 大
        self.inside = None                    # 有替换区修改时：整段的替换区（二值，羽化之前）
        self.groups = []                      # 只改一段的修改：[(起, 止, alpha)]
        self.tracked = []                     # 跟着人动的修改：[(遮罩数组, 偏移 x, 偏移 y, 擦)]
        if cfg.get('替换区修改') or cfg.get('替换区跟踪'): self._edits(xs, ys)
        self.ref = self._ref(xs, ys)
        self.readers = [None] * len(self.segs)
        self.fade = None                      # [(交叉淡化起点, 长度)]，每两段之间一个
        self.color = cfg.get('调色', {'方式': '无'})
        self.hist = [[] for _ in self.segs]   # 「只偏移」的因果平滑历史（只记用到这一段的帧）
        self.cp = None                        # 「增益+偏移」平滑后的参数 [段][原片帧] → 3x2
        self.slow_jobs = []                   # 慢衔接：[(前一段号, 中心, 纹理帧, 形状帧)]
        self.slow = {}                        # 慢衔接算好的：原片帧号 → (画布 y, 画布 x, 画面)

    def set_edits(self, edits, tracks, xs, ys):
        """换成新的替换区修改（界面即时看效果：缓存的任务不重新预扫，只重算替换区）。"""
        self.cfg = {**{k: v for k, v in self.cfg.items() if k not in ('替换区修改', '替换区跟踪')},
                    **({'替换区修改': edits} if edits else {}), **({'替换区跟踪': tracks} if tracks else {})}
        if self._ext_arr is not None:
            self.alpha = self._ext_alpha_frame(0)
            mx = np.asarray(self._ext_arr[:, self._ext_mask['对象']]).max(0)
            self.alpha_max = self._place_ext_u8(mx)
        else:
            self.alpha = self._alpha(xs, ys); self.alpha_max = self.alpha
        self.inside = None; self.groups = []; self.tracked = []
        if edits or tracks: self._edits(xs, ys)
        self.ref = self._ref(xs, ys)

    def _place_ext_u8(self, u8):
        """外部软遮罩单帧 uint8 → 工作区大小 (H, W, 1) float32。"""
        W, H = self.size; X0, Y0 = self._ws_origin
        cx, cy, cw, ch = self._ext_mask['裁切']
        m = np.asarray(u8, dtype=np.float32) / 255.0
        if m.shape != (ch, cw): m = cv2.resize(m, (cw, ch), interpolation=cv2.INTER_LINEAR)
        out = np.zeros((H, W), np.float32)
        ox, oy = cx - X0, cy - Y0
        x0, y0 = max(0, ox), max(0, oy)
        x1, y1 = min(W, ox + cw), min(H, oy + ch)
        if x1 > x0 and y1 > y0: out[y0:y1, x0:x1] = m[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
        return out[..., None]

    def _ext_alpha_frame(self, n):
        idx = min(max(int(n), 0), len(self._ext_arr) - 1)
        return self._place_ext_u8(self._ext_arr[idx, self._ext_mask['对象']])

    # 替换区：若干矩形，矩形内 alpha=1，向外按羽化宽度余弦过渡到 0；多个矩形取最大（台阶形）
    def _alpha(self, xs, ys):
        W, H = self.size
        f = self.cfg.get('羽化', 6)
        fl, ft, fr, fb = f if isinstance(f, (tuple, list)) else (f, f, f, f)
        alpha = np.zeros((H, W), np.float32)
        for x0, y0, x1, y1 in self.cfg['替换区']:
            ax = ramp(xs, x0 - fl, x0) * ramp(-xs, -(x1 + fr), -x1)
            ay = ramp(ys, y0 - ft, y0) * ramp(-ys, -(y1 + fb), -y1)
            alpha = np.maximum(alpha, (ay[:, None] * ax[None, :]).astype(np.float32))
        return alpha[..., None]

    # 替换区修改（人工审核时用笔刷加减）：矩形并集 → 整段的笔画 → 每个「只改一段」再在整段结果上加减；羽化 = 离替换区的距离余弦过渡
    EDIT_RAMP = 4                             # 只改一段：头尾各渐变几帧

    def _edits(self, xs, ys):
        from .handmask import draw
        W, H = self.size
        X0, Y0 = int(round(xs[0] - 0.5)), int(round(ys[0] - 0.5))
        f = self.cfg.get('羽化', 6)
        f = float(min(f)) if isinstance(f, (tuple, list)) else float(f)
        base = np.zeros((H, W), np.uint8)
        if self._ext_arr is not None:
            mx = np.asarray(self._ext_arr[:, self._ext_mask['对象']]).max(0)
            base[self._place_ext_u8(mx)[..., 0] > 0.5] = 255
        else:
            for x0, y0, x1, y1 in self.cfg['替换区']:
                base[np.ix_((ys >= y0) & (ys <= y1), (xs >= x0) & (xs <= x1))] = 255
        # 补丁画面（每一段都盖到的地方）往里收一个羽化宽度：加的笔画只在这里面算（外面补丁没有画面）
        foot = np.ones((H, W), np.uint8)
        for s_, M in zip(self.segs, self.Ms):
            foot &= (cv2.warpAffine(np.ones((s_['h'], s_['w']), np.uint8), M, (W, H), flags=cv2.INTER_NEAREST) > 0).astype(np.uint8)
        k = 2 * int(np.ceil(f)) + 3
        foot = cv2.erode(foot, np.ones((k, k), np.uint8))
        crop = [X0, Y0, W, H]

        def paint(m, strokes):
            m = draw(m.copy(), strokes, crop)
            return np.where((m > 0) & ((base > 0) | (foot > 0)), 255, 0).astype(np.uint8)

        def alpha_of(inside):
            d = cv2.distanceTransform((inside == 0).astype(np.uint8), cv2.DIST_L2, 5)
            return ramp(f - d, 0, f).astype(np.float32)[..., None] if f > 0 else (inside > 0).astype(np.float32)[..., None]

        self._paint, self._alpha_of, self._base, self._foot = paint, alpha_of, base, foot
        edits = self.cfg.get('替换区修改') or []
        tracks = self.cfg.get('替换区跟踪') or []
        # 「跟着人动」还没跟踪的笔画：先当整段不动的用（跟完才逐帧变）
        static = [e for e in edits if not e.get('范围')] + [st for t in tracks if not t.get('文件') for st in t['笔画']]
        whole = paint(base, static)
        self._whole = whole
        self.inside = whole > 0
        self.alpha = alpha_of(whole)
        self.rngs, self.group_strokes = [], {}
        for e in edits:
            r = tuple(e['范围']) if e.get('范围') else None
            if r is None: continue
            if r not in self.group_strokes: self.rngs.append(r); self.group_strokes[r] = []
            self.group_strokes[r].append(e)
        gm = []
        for r in self.rngs:
            m = paint(whole, self.group_strokes[r]); gm.append(m)
            self.groups.append((r[0], r[1], alpha_of(m)))
        # 跟着人动（SAM 跟踪过的）：每帧一个形状，加进 / 擦出替换区
        self.tracked = []
        for t in tracks:
            if not t.get('文件'): continue
            A = np.load(t['文件'], mmap_mode='r'); cx, cy = t['裁切'][:2]
            self.tracked.append((A, cx - X0, cy - Y0, bool(t['擦'])))
        allm = [whole] + gm
        if self.tracked:
            u = whole.copy()
            for A, ox, oy, er in self.tracked:
                if not er: u[self._place(np.asarray(A).max(0)[0] > 127, ox, oy) & ((base > 0) | (foot > 0))] = 255
            allm.append(u)
        self.alpha_max = np.max([self.alpha] + [g[2] for g in self.groups] + ([alpha_of(allm[-1])] if self.tracked else []), 0) \
            if self.groups or self.tracked else self.alpha
        self.added = cv2.dilate(((np.max(allm, 0) > 0) & (base == 0)).astype(np.uint8), np.ones((33, 33), np.uint8)) > 0

    def _place(self, mk, ox, oy):
        """裁切里的遮罩（bool）放到工作区大小。"""
        W, H = self.size
        out = np.zeros((H, W), bool)
        x0, y0, x1, y1 = max(0, ox), max(0, oy), min(W, ox + mk.shape[1]), min(H, oy + mk.shape[0])
        if x1 > x0 and y1 > y0: out[y0:y1, x0:x1] = mk[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
        return out

    def alpha_at(self, n):
        """第 n 帧的替换区透明度：外部软遮罩直接按帧取；没有「只改一段」「跟着人动」的修改就是 self.alpha（和以前一样）；
        跟着人动的先按这一帧的形状加减，「只改一段」的再在那几帧换成改过的，头尾渐变。"""
        if self._ext_arr is not None and not self.groups and not self.tracked and self.inside is None:
            return self._ext_alpha_frame(n)
        if not self.groups and not self.tracked:
            return self._ext_alpha_frame(n) if self._ext_arr is not None and self.inside is None else self.alpha
        base_m = self._whole
        if self.tracked:
            base_m = self._whole.copy()
            for A, ox, oy, er in self.tracked:
                mk = self._place(np.asarray(A[min(n, len(A) - 1), 0]) > 127, ox, oy)
                if er: base_m[mk] = 0
                else: base_m[mk & ((self._base > 0) | (self._foot > 0))] = 255
            a = self._alpha_of(base_m)
        else:
            a = self.alpha
        for (a0, a1, g), r in zip(self.groups, self.rngs):
            dist = a0 - n if n < a0 else n - a1 if n > a1 else 0
            w = 1.0 - dist / (self.EDIT_RAMP + 1)
            if w > 0:
                if self.tracked: g = self._alpha_of(self._paint(base_m, self.group_strokes[r]))
                a = a + np.float32(min(1.0, w)) * (g - a)
        return a

    # 调色参照区：外圈（离替换区外沿 r0–r1 px，且在补丁画面内）或手指定的框
    def _ref(self, xs, ys):
        r = self.cfg.get('调色参照')
        if not r: return None
        if '外圈' in r:
            r0, r1 = r['外圈']
            src_a = self.alpha_max if self._ext_arr is not None else self.alpha
            inside = (src_a[..., 0] > (0.02 if self._ext_arr is not None else 0)).astype(np.uint8)
            d = cv2.distanceTransform(1 - inside, cv2.DIST_L2, 5)
            ring = (d >= r0) & (d <= r1)
            s0 = self.segs[0]; pw, ph = s0['w'] * self.t['缩放'], s0['h'] * self.t['缩放']
            tx, ty = self.t['tx'], self.t['ty']
            ring &= ((xs[None, :] > tx + 4) & (xs[None, :] < tx + pw - 4) & (ys[:, None] > ty + 4) & (ys[:, None] < ty + ph - 4))
            return ring
        def box(b):
            x0, y0, x1, y1 = b
            mx = np.ones(len(xs), bool) if x0 is None else (xs > x0)
            if x1 is not None: mx &= xs < x1
            my = np.ones(len(ys), bool) if y0 is None else (ys > y0)
            if y1 is not None: my &= ys < y1
            return my[:, None] & mx[None, :]
        m = np.zeros((len(ys), len(xs)), bool)
        for b in r['框']: m |= box(b)
        for b in r.get('排除', []): m &= ~box(b)
        if self.inside is not None: m &= ~self.added      # 笔刷加进替换区的地方（补丁和原片内容不一样）不当调色参照
        return m

    def warp(self, pf, k=0):
        return cv2.warpAffine(pf, self.Ms[k], self.size, flags=self.interp, borderMode=cv2.BORDER_REPLICATE)

    def _seg_single(self, k, i):
        """第 k 段第 i 帧（整数下标，变换到工作区）。顺序读，往回跳就重开。"""
        r = self.readers[k]
        if r is None or i < r['i']:
            s = self.segs[k]
            r = self.readers[k] = dict(g=frames(s['path'], s['w'], s['h'], matrix=self.mat), i=-1, cur=None)
        while r['i'] < i:
            raw = next(r['g']); r['i'] += 1
            if r['i'] == i: r['cur'] = self.warp(raw, k)
        return r['cur']

    def seg_frame(self, k, i):
        """第 k 段第 i 帧（支持整数或外部 DTW 浮点帧号线性插值）。"""
        if isinstance(i, float) and not i.is_integer():
            i0 = int(np.floor(i)); i1 = min(i0 + 1, self.segs[k]['n'] - 1); t = np.float32(i - i0)
            if i0 == i1 or t <= 1e-6: return self._seg_single(k, i0)
            f0 = self._seg_single(k, i0).copy()
            f1 = self._seg_single(k, i1)
            return f0 * (1 - t) + f1 * t
        return self._seg_single(k, int(i))

    def _map_frame(self, s, n):
        """原片第 n 帧映射到当前段内的帧下标（有外部帧映射表时优先按表取值）。"""
        rel = n - s['st']
        fm = s.get('fmap')
        if fm:
            v = fm[min(max(rel, 0), len(fm) - 1)]
            if isinstance(v, float) and not v.is_integer():
                return float(min(max(v, 0.0), float(s['n'] - 1)))
            return min(max(int(round(v)), 0), s['n'] - 1)
        return min(max(rel, 0), s['n'] - 1)

    def pick_fades(self):
        """多段：在重叠区里找两段差最小的地方做交叉淡化（设置「交叉淡化」）。"""
        cf = self.cfg.get('交叉淡化')
        if len(self.segs) < 2: return {}
        sj = self.cfg.get('衔接') or {}
        L = cf['长度']; self.fade = []; info = []; self.slow_jobs = []
        for k in range(len(self.segs) - 1):
            if sj.get('方式') == '慢衔接':
                got = self._slow_center(k, cf, sj)
                if got:
                    c, T, W, inf = got
                    self.fade.append((c - W // 2, W)); self.slow_jobs.append((k, c, T, W)); info.append(inf); continue
            if '起点' in cf:
                self.fade.append((cf['起点'][k], L)); continue
            A, B = self.segs[k], self.segs[k + 1]
            ov_lo, ov_hi = max(A['st'], B['st']), min(A['st'] + A['n'], B['st'] + B['n'])
            if ov_hi <= ov_lo or L <= 0:
                self.fade.append((B['st'], 0)); info.append(dict(cross=B['st'], butt_cut=True)); continue
            a0, a1 = cf['自动找'][k] if isinstance(cf['自动找'][0], (list, tuple)) else cf['自动找']
            a0 = max(ov_lo, min(a0, ov_hi - 1))
            a1 = max(a0, min(a1, ov_hi - 1))
            Lk = min(max(1, L), a1 - a0 + 1)
            x0, y0, x1, y1 = cf['比较区']
            ga = frames(A['path'], A['w'], A['h'], start=a0 - A['st'], count=a1 - a0 + 1, matrix=self.mat)
            gb = frames(B['path'], B['w'], B['h'], start=a0 - B['st'], count=a1 - a0 + 1, matrix=self.mat)
            sc = [np.abs(luma(pa) - luma(pb))[y0:y1, x0:x1].mean() * 255 for pa, pb in zip(ga, gb)]
            if not sc:
                self.fade.append((B['st'], 0)); info.append(dict(cross=B['st'], butt_cut=True)); continue
            sc = np.convolve(sc, np.ones(Lk) / Lk, 'valid')
            c = a0 + int(np.argmin(sc))
            self.fade.append((c, Lk)); info.append(dict(cross=c, scores=[round(float(v), 2) for v in sc]))
        return info

    def _slow_center(self, k, cf, sj):
        """慢衔接第 k、k+1 段的接点：给了「中心」就用；不给就在重叠里找两段最像的帧（比较区里亮度差、按纹理帧平滑后最小）。
        形状窗口前后各要多 2 帧在两段里；重叠太短就把形状帧缩短，短到不到 4 帧就退回交叉淡化（返回 None）。"""
        A, B = self.segs[k], self.segs[k + 1]
        lo, hi = B['st'] + 2, A['st'] + A['n'] - 2                       # 形状窗口 [w0, w1) 要在 [lo, hi) 里
        W = min(int(sj.get('形状帧', 24)), hi - lo); T = min(int(sj.get('纹理帧', 6)), W)
        if W < 4: return None
        if sj.get('中心'):
            c = int(sj['中心'][k])
        else:
            x0, y0, x1, y1 = cf['比较区']
            ga = frames(A['path'], A['w'], A['h'], start=lo - A['st'], count=hi - lo, matrix=self.mat)
            gb = frames(B['path'], B['w'], B['h'], start=lo - B['st'], count=hi - lo, matrix=self.mat)
            sc = np.array([np.abs(luma(pa) - luma(pb))[y0:y1, x0:x1].mean() * 255 for pa, pb in zip(ga, gb)])
            sm = np.convolve(sc, np.ones(T) / T, 'same')
            cs = [c for c in range(lo, hi) if c - W // 2 >= lo and c - W // 2 + W <= hi]
            c = min(cs, key=lambda c: sm[c - lo])
        return c, T, W, {'慢衔接中心': c, '形状': [c - W // 2, c - W // 2 + W - 1], '纹理': [c - T // 2, c - T // 2 + T - 1]}

    def _color_one(self, k, n, pw, oc):
        """第 k 段单独调好色（和 colored 里一样的清晰度、调色），慢衔接用：两段各自先处理好再衔接。"""
        mode = self.color.get('方式', '无')
        amt = self.cfg.get('锐化', 0); sig = self.cfg.get('锐化半径', 1.0)
        if self.cfg.get('模糊'): pw = cv2.GaussianBlur(pw, (0, 0), self.cfg['模糊'])
        if mode == '增益+偏移':
            d = self.cp[k]; cp = d[n] if n in d else d[min(d, key=lambda m: abs(m - n))]   # 窗口前后多取的 2 帧这一段没用到：用最近一帧的参数
            return (sharpen(pw, amt, sig) * cp[:, 0] + cp[:, 1]).astype(np.float32)
        if mode == '只偏移':
            return sharpen(pw, amt, sig) + np.median((oc - pw)[self.ref], axis=0)
        return sharpen(pw, amt, sig)

    def prep_slow(self, T):
        """慢衔接：窗口里两段的画面（各自调好色）交给 slowjoin 算好，colored 时盖在画布上。"""
        from .slowjoin import Joiner
        sj = self.cfg.get('衔接') or {}
        X0, Y0, WW, HH = T.ws
        if sj.get('画布'): x, y, w, h = sj['画布']
        else:                                   # 替换区（含羽化、各种修改）的外接框外扩 8
            ys, xs = np.nonzero(self.alpha_max[..., 0] > 1e-3)
            x0, y0 = max(0, xs.min() - 8), max(0, ys.min() - 8); x1, y1 = min(WW, xs.max() + 9), min(HH, ys.max() + 9)
            x, y, w, h = x0 + X0, y0 + Y0, x1 - x0, y1 - y0
        cx, cy = x - X0, y - Y0
        J = Joiner([x, y, w, h], sj.get('嘴'), sj.get('眼'), sj.get('头'), sj.get('头中心'))
        for k, C, Tn, W in self.slow_jobs:
            n0, n1 = C - W // 2 - 2, C - W // 2 + W + 2
            O = ({n: o for n, o in zip(range(n0, n1), frames(T.orig, T.full[0], T.full[1], crop=T.ws, start=n0, count=n1 - n0))}
                 if self.color.get('方式') == '只偏移' else {})
            def win(j):
                s_ = self.segs[j]
                return {n: self._color_one(j, n, self.warp(raw, j), O.get(n))[cy:cy + h, cx:cx + w]
                        for n, raw in zip(range(n0, n1), frames(s_['path'], s_['w'], s_['h'], start=n0 - s_['st'], count=n1 - n0, matrix=self.mat))}
            for n, r in J.run(win(k), win(k + 1), C, Tn, W).items(): self.slow[n] = (cy, cx, r)

    def weights(self, n):
        """原片第 n 帧用哪几段、各占多少：[(段号, 权重, 段内帧号)]。没覆盖的帧用最近一段的首/末帧。"""
        if len(self.segs) == 1:
            s = self.segs[0]
            return [(0, 1.0, self._map_frame(s, n))]
        curve = self.cfg['交叉淡化'].get('曲线', '线性')
        k = 0
        for j, (c, L) in enumerate(self.fade):
            if n < c: break
            if n < c + L:
                t = (n - c + 0.5) / L
                if curve == '余弦': t = 0.5 - 0.5 * np.cos(np.pi * t)
                a, b = self.segs[j], self.segs[j + 1]
                return [(j, 1 - t, self._map_frame(a, n)), (j + 1, t, self._map_frame(b, n))]
            k = j + 1
        s = self.segs[k]
        return [(k, 1.0, self._map_frame(s, n))]

    # ----- 调色 -----
    def fit_gain(self, oc, n):
        """「增益+偏移」第一遍：这一帧每通道 补丁*g+b 拟合原片（参照区，去掉亮度差最大的那部分）。
        支持可选的「最小跨度」（亮度跨度不足时退回 g=1 纯偏移）与「斜率范围」[lo, hi]（精确约束最小二乘，防止高亮窄跨度背景向暗部外推偏色）。"""
        out = {}
        min_span = self.color.get('最小跨度')
        g_bounds = self.color.get('斜率范围')
        for k, _, i in self.weights(n):
            o = oc[self.ref]; w = self.seg_frame(k, i)[self.ref]
            e = np.abs(luma(o[:, None, :])[:, 0] - luma(w[:, None, :])[:, 0])
            keep = e <= np.quantile(e, 1 - self.color.get('去掉最差', 0.2))
            span_low = False
            if min_span is not None and keep.sum() >= 10:
                lw = luma(w[keep][:, None, :])[:, 0]
                span_low = float(np.percentile(lw, 90) - np.percentile(lw, 10)) < float(min_span)
            gb = []
            for c in range(3):
                wc, oc_ = w[keep, c], o[keep, c]
                if span_low:
                    gb.append((np.float32(1.0), np.float32(oc_.mean() - wc.mean())))
                    continue
                A = np.stack([wc, np.ones(keep.sum(), np.float32)], 1)
                g, b = np.linalg.lstsq(A, oc_, rcond=None)[0]
                if g_bounds is not None:
                    lo, hi = float(g_bounds[0]), float(g_bounds[1])
                    if g < lo or g > hi:
                        g = np.float32(np.clip(g, lo, hi))
                        b = np.float32(oc_.mean() - g * wc.mean())
                gb.append((g, b))
            out[k] = gb
        return out

    def smooth_gain(self, fits):
        """fits: [原片帧] → {段: 3x(g,b)}。每段在用到它的帧上做居中滑动平均（两端按端值延长）。"""
        S = self.color.get('平滑', 9)
        self.cp = []
        for k in range(len(self.segs)):
            ns = [n for n, f in enumerate(fits) if k in f]
            gs = np.array([fits[n][k] for n in ns])
            ker = np.ones(S) / S
            pad = np.pad(gs, ((S // 2, S // 2), (0, 0), (0, 0)), mode='edge')
            sm = np.stack([np.stack([np.convolve(pad[:, c, j], ker, 'valid') for j in range(2)], -1) for c in range(3)], 1)
            self.cp.append({n: sm[i] for i, n in enumerate(ns)})

    def colored(self, oc, n, raw=False):
        """这一帧调好色的补丁（各段按权重相加）+ 日志用的参数。raw = 不调色、不调清晰度（界面看「处理前」）。"""
        mode = '无' if raw else self.color.get('方式', '无')
        amt = self.cfg.get('锐化', 0); sig = self.cfg.get('锐化半径', 1.0)
        parts, log = [], None
        for k, wt, i in self.weights(n):
            pw = self.seg_frame(k, i)
            if raw: parts.append((wt, pw)); continue
            if self.cfg.get('模糊'):       # 补丁比周围清楚（自动求解测出来的）：先模糊到一样
                pw = cv2.GaussianBlur(pw, (0, 0), self.cfg['模糊'])
            if mode == '增益+偏移':
                cp = self.cp[k][n]
                c = (sharpen(pw, amt, sig) * cp[:, 0] + cp[:, 1]).astype(np.float32)
                log = [k, [round(float(v), 4) for v in cp[:, 0]], [round(float(v) * 255, 2) for v in cp[:, 1]]]
            elif mode == '只偏移':
                off = np.median((oc - pw)[self.ref], axis=0); self.hist[k].append(off)
                off = np.mean(self.hist[k][-self.color.get('平滑', 9):], axis=0)   # 因果平滑
                c = sharpen(pw, amt, sig) + off
                log = [k, [round(float(v) * 255, 2) for v in off]]
            else:
                c = sharpen(pw, amt, sig)
            parts.append((wt, c))
        p = sum(wt * c for wt, c in parts)
        if n in self.slow and not raw:          # 慢衔接窗口：画布里换成算好的
            cy, cx, r = self.slow[n]
            p = p.copy(); p[cy:cy + r.shape[0], cx:cx + r.shape[1]] = r
        return p, log


# ---------- 人物修正（只作用在替换区内的软椭圆里）----------
def ellipse(xs, ys, cx, cy, rx, ry, feather=0.25):
    X = (xs - cx) / rx; Y = (ys - cy) / ry
    r = np.sqrt(X[None, :] ** 2 + Y[:, None] ** 2)
    return ramp(-r, -1, -(1 - feather)).astype(np.float32)


def skin_weight(a):
    # 肤色软权重：Cr 正、Cb 负、亮度够（排除黑发、紫红上衣）
    y = luma(a); cr = (a[..., 0] - y) * 0.713; cb = (a[..., 2] - y) * 0.564
    w = np.clip((cr - 0.02) / 0.03, 0, 1) * np.clip(-cb / 0.03, 0, 1) * np.clip((y - 0.22) / 0.1, 0, 1) * np.clip((0.5 - cr) / 0.1, 0, 1)
    return cv2.GaussianBlur(w.astype(np.float32), (0, 0), 1.0)


def person_fix(cfg, w, alpha, xs, ys):
    if '柔化' in cfg:
        m = ellipse(xs, ys, *cfg['柔化']['椭圆'])[..., None] * alpha
        w = w * (1 - m) + cv2.GaussianBlur(w, (0, 0), cfg['柔化']['sigma']) * m
    if '肤色' in cfg:
        k = cfg['肤色']; m = skin_weight(w) * ellipse(xs, ys, *k['椭圆']) * alpha[..., 0]
        lab = cv2.cvtColor(np.ascontiguousarray(np.clip(w, 0, 1)), cv2.COLOR_RGB2Lab)
        lab[..., 0] += k['dL'] * m; lab[..., 1] += k['da'] * m; lab[..., 2] += k['db'] * m
        w = cv2.cvtColor(lab, cv2.COLOR_Lab2RGB)
    return w


# ---------- 出片 ----------
def encoder(cfg, orig, ws, full, out, tc, fps='24'):
    """返回编码进程。叠回原片：只送工作区，ffmpeg 叠回原片（工作区外是原片解码值）；整幅：送整幅 rgb。
    色彩按原片：709 原片照旧；非 709（如 601）补丁按原片的矩阵编回去，成片沿用原片的标签，框外逐位不动。"""
    X0, Y0, W, H = ws
    col = color_of(orig); tags = col['标签']; m = col['矩阵']
    enc = cfg['出片'].get('编码', 'x265')
    if enc == 'ffv1':
        venc = ['-c:v', 'ffv1', '-level', '3']
    elif enc == '预览':      # 给人整段播一遍看（不是交付）：硬件 HEVC 10 位。q95 对原片平均差 0.2、99.9% 1.0 色阶（q72 是 0.9 / 6.1，
        # 盖过 2 色阶的接缝；速度一样，第22镜 1080p 313 帧编码 0.8 秒），13 秒约 100M，只留最新一条
        venc = plat.preview_venc()       # Windows 没有苹果硬件编码器：N 卡 NVENC，没有就 libx265 快档（plat.py）
    else:   # 交付：H.265 10 位（上级 CLAUDE.md「出片编码」）
        venc = ['-c:v', 'libx265', '-crf', str(cfg['出片'].get('crf', 4)), '-preset', 'slow', '-tag:v', 'hvc1',
                '-x265-params', 'no-sao=1:deblock=-2,-2:aq-mode=3:log-level=error']
    if cfg['出片']['方式'] == '叠回原片':
        if cfg['出片'].get('叠加位深', 10) == 8:      # 旧脚本做法：叠加在 8 位里做（第16镜原片本身是 8 位）
            fmt = 'yuv420p' if enc == 'ffv1' else 'yuv420p10le'
            ov, pfmt = 'yuv420', 'yuv420p'
        else:                                         # 10 位原片叠加后仍是 10 位，中间文件也是 10 位
            fmt, ov, pfmt = 'yuv420p10le', 'yuv420p10', 'yuv420p10le'
        cmd = ['ffmpeg', '-y', '-v', 'error', '-i', orig,
               '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{W}x{H}', '-r', fps,
               *tags, '-color_range', 'pc', '-i', '-',
               '-filter_complex', f'[1:v]scale=in_range=pc:out_range=tv:out_color_matrix={m}:flags=accurate_rnd+full_chroma_int,format={pfmt}[p];[0:v][p]overlay={X0}:{Y0}:format={ov}'
               + (f',format={fmt}' if fmt != pfmt else '') + f',setparams={col["setparams"]}:range=tv[v]',
               '-map', '[v]', '-map', '0:a?', '-c:a', 'copy', *venc, *tags, '-color_range', 'tv']
    else:
        fw, fh = full
        cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{fw}x{fh}', '-r', fps,
               *tags, '-i', '-', '-i', orig,
               '-map', '0:v', '-map', '1:a?', '-c:a', 'copy',
               '-vf', f'scale=in_range=pc:out_range=tv:out_color_matrix={m}:flags=accurate_rnd+full_chroma_int,format=yuv420p10le',
               *venc, *tags, '-color_range', 'tv']
    if tc: cmd += ['-timecode', tc]
    return subprocess.Popen(cmd + [out], stdin=subprocess.PIPE)


def encoder_yuv(cfg, orig, full, out, tc, fps='24'):
    """YUV 增量出片：送整幅 yuv420p10le（原片解码值 + 工序加的偏移），不经过 RGB——没改的像素逐位不动。"""
    fw, fh = full
    tags = color_of(orig)['标签']                       # 原片的 YUV 原样送：标签也沿用原片的
    if cfg['出片'].get('编码', 'x265') == 'ffv1':
        venc = ['-c:v', 'ffv1', '-level', '3']
    else:
        venc = ['-c:v', 'libx265', '-crf', str(cfg['出片'].get('crf', 4)), '-preset', 'slow', '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1',
                '-x265-params', 'no-sao=1:deblock=-2,-2:aq-mode=3:log-level=error']
    cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-s', f'{fw}x{fh}', '-r', fps,
           *tags, '-color_range', 'tv', '-i', '-', '-i', orig, '-map', '0:v', '-map', '1:a?', '-c:a', 'copy', *venc, *tags, '-color_range', 'tv']
    if tc: cmd += ['-timecode', tc]
    return subprocess.Popen(cmd + [out], stdin=subprocess.PIPE)


def yuv_frames(path, w, h):
    """原片解码成 yuv420p10le（不转 RGB），逐帧一维 uint16 数组（Y、U、V 平面接在一起）。"""
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-'],
                         stdout=subprocess.PIPE, bufsize=10**8)
    n = w * h * 3
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n: break
            yield np.frombuffer(b, np.uint16).copy()
    finally:
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()


def yuv_to_rgb(buf, w, h, crop, orig=None):
    """一帧 yuv420p10le → 裁切区的 0–1 RGB（和 frames 同一套转换，矩阵按原片 orig 的标签），看样张用。"""
    x, y, cw, ch = crop
    r = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-s', f'{w}x{h}', '-i', '-',
                        '-vf', f'crop={cw}:{ch}:{x}:{y},' + (conv(orig) if orig else CONV) + ',format=rgb48le', '-f', 'rawvideo', '-'],
                       input=buf.tobytes(), capture_output=True, check=True).stdout
    return np.frombuffer(r, np.uint16).reshape(ch, cw, 3).astype(np.float32) / 65535


def compress(cfg, src, out):
    """「压缩」：无损中间文件再压成固定码率（两遍）。注意两遍码率模式每次压出来的数据都不一样（10-17 实测），没法逐字节复现。"""
    c = cfg['出片']['压缩']; tc = timecode(src)
    v = ['-c:v', 'libx265', '-preset', 'slow', '-b:v', c['码率'], '-maxrate', c['最大'], '-bufsize', c['缓冲'],
         '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1']
    if plat.IS_WIN:       # x265 参数里冒号是分隔符、反斜杠是转义：Windows 的 C:\… 路径会被拆坏，改成在输出文件夹里用相对文件名
        src, out = os.path.abspath(src), os.path.abspath(out)
    stats = out + '.x265_2pass.log'
    wd, sarg = (os.path.dirname(out), os.path.basename(stats)) if plat.IS_WIN else (None, stats)
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', src, '-map', '0:v', *v, '-x265-params', f'log-level=error:pass=1:stats={sarg}',
                    '-an', '-f', 'null', '/dev/null'], check=True, cwd=wd)
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', src, '-map', '0:v', '-map', '0:a?', *v,
                    '-x265-params', f'log-level=error:pass=2:stats={sarg}', '-c:a', 'copy', *color_of(cfg['原片'])['标签'], '-color_range', 'tv']
                   + (['-timecode', tc] if tc else []) + [out], check=True, cwd=wd)
    for f in os.listdir(os.path.dirname(os.path.abspath(out))):
        if f.startswith(os.path.basename(stats)): os.remove(os.path.join(os.path.dirname(os.path.abspath(out)), f))


# ---------- 主流程 ----------
class 任务:
    """cfg 和旧设置单的「设置」字典同一格式（工程文件用 project.compose_cfg() 生成），文件路径都是绝对路径。"""

    def __init__(self, cfg, say=print):
        self.cfg = cfg
        self.say = say
        c = self.cfg
        self.orig = c['原片']
        self.full = probe(self.orig)
        self.fps = frame_rate(self.orig)
        self.N = c.get('帧数') or self.full[2]
        if self.N != self.full[2]:
            self.say(f'⚠ 设置帧数 {self.N}，原片实际 {self.full[2]} 帧')
        self.ws = tuple(c['工作区'])
        X0, Y0, W, H = self.ws
        off = c.get('像素中心', 0.5)
        self.xs = np.arange(W) + X0 + off; self.ys = np.arange(H) + Y0 + off
        self.patches = [补丁(p, self.ws, self.xs, self.ys, color_of(self.orig)['矩阵']) for p in c['补丁']]
        self.overlay = c['出片']['方式'] == '叠回原片'
        self.yuv = c['出片']['方式'] == 'YUV增量'      # 0.5：工序直接在原片 YUV 上加偏移（成片接缝修整）
        # 工序（0.5，ops/）：没有工序时下面三处都不走，运算和以前逐字节一样
        self.trace = None             # 样张「带步骤」时是 dict：每帧每道工序之后的画面、工序给的证据图
        self.ops = []
        if c.get('工序'):
            from . import ops
            from .assets import Assets
            self.assets = Assets(c, self.ws)
            self.ops = ops.build(c, self)
            for op in self.ops: op.准备()

    def orig_frames(self):
        """逐帧 (整幅或 None, 工作区)。叠回原片模式解码时直接裁工作区，和整幅解码再切在裁切边上差一点，两种模式别混用。"""
        X0, Y0, W, H = self.ws
        if self.overlay:
            for o in frames(self.orig, self.full[0], self.full[1], self.ws): yield None, o
        else:
            for o in frames(self.orig, self.full[0], self.full[1]): yield o, o[Y0:Y0 + H, X0:X0 + W]

    def prepare(self):
        info = {}
        for P in self.patches:
            f = P.pick_fades()
            if f:
                info[P.name] = f
                self.say(P.name + (' 慢衔接 ' if P.slow_jobs else ' 交叉淡化 ')
                         + ', '.join(f'{c}（紧接）' if L == 0 else f'{c}–{c + L - 1}' for c, L in P.fade))
        if any(P.color.get('方式') == '增益+偏移' for P in self.patches):   # 居中平滑要先看完全片
            fits = {P.name: [] for P in self.patches}
            for n, (_, oc) in enumerate(self.orig_frames()):
                if n >= self.N: break
                for P in self.patches:
                    if P.color.get('方式') == '增益+偏移': fits[P.name].append(P.fit_gain(oc, n))
            for P in self.patches:
                if P.color.get('方式') == '增益+偏移':
                    P.smooth_gain(fits[P.name]); P.readers = [None] * len(P.segs)
                    g = np.array([v for d in P.cp for v in d.values()])
                    self.say(f'{P.name} 增益范围 {g[..., 0].min().round(3)} {g[..., 0].max().round(3)} '
                             f'偏移(色阶) {(g[..., 1].min() * 255).round(2)} {(g[..., 1].max() * 255).round(2)}')
        for P in self.patches:
            if P.slow_jobs: P.prep_slow(self); P.readers = [None] * len(P.segs)
        for op in self.ops: op.预扫()
        return info

    def compose_one(self, n, raw=False, with_ops=False):
        """单帧合成（界面画完替换区马上看这一帧）：原片、补丁都按帧号直接跳着取，不从头解。
        with_ops=True 时一并执行已信任的工序（raw=True 处理前除外）。返回工作区画面。"""
        from .frames import grab
        oc = grab(self.orig, n, self.full[0], self.full[1], self.fps, crop=self.ws)
        for P in self.patches:
            P.hist = [[] for _ in P.segs]
            for k, wt, i in P.weights(n):
                sg = P.segs[k]; fps_s = frame_rate(sg['path'])
                if isinstance(i, float) and not i.is_integer():
                    i0 = int(np.floor(i)); i1 = min(i0 + 1, sg['n'] - 1)
                    g0 = grab(sg['path'], i0, sg['w'], sg['h'], fps_s, matrix=P.mat)
                    g1 = g0 if i1 == i0 else grab(sg['path'], i1, sg['w'], sg['h'], fps_s, matrix=P.mat)
                    P.readers[k] = dict(g=iter([g0, g1]), i=i0 - 1, cur=None)
                else:
                    ii = int(i)
                    P.readers[k] = dict(g=iter([grab(sg['path'], ii, sg['w'], sg['h'], fps_s, matrix=P.mat)]), i=ii - 1, cur=None)
        ops = self.ops
        if raw or not with_ops: self.ops = []
        try: return self.compose(oc, n, raw)[0]
        finally: self.ops = ops

    def compose(self, oc, n, raw=False):
        out, log = oc, {}
        for P in self.patches:
            rng = P.cfg.get('范围')        # 补丁只覆盖原片这几帧（从导出生成的补丁）：范围外原片原样
            if rng and not rng[0] <= n <= rng[1]: continue
            # 淡出 / 淡入 = [起, 止]：补丁不覆盖整条时，在这几帧里和原片余弦渐变（不硬切）；淡出止之后、淡入起之前原片原样
            w = 1.0
            fo, fi = P.cfg.get('淡出'), P.cfg.get('淡入')
            if fo:
                if n >= fo[1]: continue
                if n > fo[0]: w *= 1 - float(ramp(n, fo[0], fo[1]))
            if fi:
                if n <= fi[0]: continue
                if n < fi[1]: w *= float(ramp(n, fi[0], fi[1]))
            p, lg = P.colored(oc, n, raw)
            A = P.alpha_at(n)
            p = person_fix(P.cfg.get('人物修正', {}), p, A, self.xs, self.ys)
            for op in self.ops:
                if op.阶段 == '补丁': p = op.补丁(P, oc, p, n)
            a = A if w == 1.0 else A * np.float32(w)
            out = out * (1 - a) + p * a
            log[P.name] = lg if w == 1.0 else {'调色': lg, '补丁权重': round(w, 3)}
        if self.ops: out = self.run_ops(oc, out, n)
        return out, log

    def run_ops(self, oc, out, n):
        """「合成后」阶段的工序按顺序做；带步骤时记下每道之后的画面和证据图。"""
        if self.trace is not None: self.trace = {'步': [], '证据': []}
        for op in self.ops:
            if op.阶段 != '合成后': continue
            op.证据图 = None
            out = op.处理(oc, out, n)
            if self.trace is not None:
                self.trace['步'].append((op.编号, out))
                for k, v in (op.证据图 or {}).items(): self.trace['证据'].append((op.编号, k, v))
        return out

    def run(self, mode, want=None, out=None, progress=None):
        """mode='full'：出整条到 out（文件）；mode='test'：want 里的帧出 png 到 out（目录）。返回结果摘要。"""
        if self.yuv: return self.run_yuv(mode, want, out, progress)
        if self.cfg['出片']['方式'] == '透明':                  # 抠像出 ProRes 4444 带透明通道（keying.py）
            from .keying import run_alpha
            return run_alpha(self, mode, want, out, progress)
        info = self.prepare()
        X0, Y0, W, H = self.ws
        want = set(range(self.N)) if mode == 'full' else set(want)
        enc, log, pngs = None, [], []
        if mode == 'full':
            mid = out
            if '压缩' in self.cfg['出片']:
                mid = out.rsplit('.', 1)[0] + '_无损中间.mkv'
                if self.cfg['出片'].get('编码') != 'ffv1': raise ValueError('「压缩」要求中间文件 编码=ffv1')
            enc = encoder(self.cfg, self.orig, self.ws, self.full[:2], mid,
                          self.cfg['出片'].get('时间码') or timecode(self.orig), self.fps)
        else:
            os.makedirs(out, exist_ok=True)
        last = min(self.N - 1, max(want))
        for n, (full, oc) in enumerate(self.orig_frames()):
            if n >= self.N or n > max(want): break
            fr, lg = self.compose(oc, n)
            log.append([n, lg])
            if not self.overlay:
                f2 = full.copy(); f2[Y0:Y0 + H, X0:X0 + W] = fr; fr = f2; src = full
            else:
                src = oc
            if enc:
                enc.stdin.write((np.clip(fr, 0, 1) * 65535 + 0.5).astype(np.uint16).tobytes())
            elif n in want:
                plat.imwrite(f'{out}/f{n:03d}_out.png', (np.clip(fr, 0, 1)[..., ::-1] * 65535).astype(np.uint16))
                plat.imwrite(f'{out}/f{n:03d}_orig.png', (src[..., ::-1] * 65535).astype(np.uint16))
                if self.trace:              # 带步骤：每道工序之后的画面（工作区）、证据图（8 位）
                    for no, im in self.trace['步']:
                        plat.imwrite(f'{out}/f{n:03d}_步{no}.png', (np.clip(im, 0, 1)[..., ::-1] * 65535).astype(np.uint16))
                    for no, k, im in self.trace['证据']:
                        im = np.clip(im, 0, 1); im = im[..., ::-1] if im.ndim == 3 else im
                        plat.imwrite(f'{out}/f{n:03d}_证据{no}_{k}.png', (im * 255 + 0.5).astype(np.uint8))
                pngs.append(n)
            if progress: progress(n + 1, last + 1)
        if enc:
            enc.stdin.close(); enc.wait()
            if enc.returncode: raise RuntimeError(f'编码失败 {enc.returncode}')
            if '压缩' in self.cfg['出片']:
                self.say('两遍压缩 ' + self.cfg['出片']['压缩']['码率'])
                compress(self.cfg, mid, out)
                if not self.cfg['出片'].get('保留中间文件'): os.remove(mid)
        lp = (out.rsplit('.', 1)[0] + '_log.json') if mode == 'full' else os.path.join(out, 'log.json')
        rec = {'交叉淡化': info, '逐帧': log}
        if self.ops: rec['工序'] = self.cfg['工序']         # 含试验工序代码的 sha256（compose_cfg 填的）
        with open(lp, 'w', encoding='utf-8') as f: json.dump(rec, f, ensure_ascii=False)
        return dict(out=out, log=lp, frames=sorted(pngs) if mode != 'full' else self.N, fades=info,
                    work=list(self.ws), overlay=self.overlay)

    def run_yuv(self, mode, want=None, out=None, progress=None):
        """YUV 增量：原片按 yuv420p10le 解码，「增量」阶段的工序在上面原地加偏移，没改的像素逐位不动；不用补丁。"""
        info = self.prepare()
        fw, fh = self.full[:2]
        want = set(range(self.N)) if mode == 'full' else set(want)
        enc, log, pngs = None, [], []
        if mode == 'full':
            mid = out
            if '压缩' in self.cfg['出片']:
                mid = out.rsplit('.', 1)[0] + '_无损中间.mkv'
                if self.cfg['出片'].get('编码') != 'ffv1': raise ValueError('「压缩」要求中间文件 编码=ffv1')
            enc = encoder_yuv(self.cfg, self.orig, (fw, fh), mid, self.cfg['出片'].get('时间码') or timecode(self.orig), self.fps)
        else:
            os.makedirs(out, exist_ok=True)
        last = min(self.N - 1, max(want))
        for n, buf in enumerate(yuv_frames(self.orig, fw, fh)):
            if n >= self.N or n > max(want): break
            if enc is None and n not in want: continue
            src = buf.copy() if enc is None else None
            lg = {}
            if self.trace is not None: self.trace = {'步': [], '证据': []}
            for op in self.ops:
                if op.阶段 != '增量': continue
                op.证据图 = None
                r = op.增量(buf, n)
                if r: lg[op.编号] = r
                if self.trace is not None:
                    self.trace['步'].append((op.编号, yuv_to_rgb(buf, fw, fh, self.ws, self.orig)))
                    for k, v in (op.证据图 or {}).items(): self.trace['证据'].append((op.编号, k, v))
            log.append([n, lg])
            if enc:
                enc.stdin.write(buf.tobytes())
            else:
                plat.imwrite(f'{out}/f{n:03d}_out.png', (np.clip(yuv_to_rgb(buf, fw, fh, self.ws, self.orig), 0, 1)[..., ::-1] * 65535).astype(np.uint16))
                plat.imwrite(f'{out}/f{n:03d}_orig.png', (yuv_to_rgb(src, fw, fh, self.ws, self.orig)[..., ::-1] * 65535).astype(np.uint16))
                if self.trace:
                    for no, im in self.trace['步']:
                        plat.imwrite(f'{out}/f{n:03d}_步{no}.png', (np.clip(im, 0, 1)[..., ::-1] * 65535).astype(np.uint16))
                    for no, k, im in self.trace['证据']:
                        im = np.clip(im, 0, 1); im = im[..., ::-1] if im.ndim == 3 else im
                        plat.imwrite(f'{out}/f{n:03d}_证据{no}_{k}.png', (im * 255 + 0.5).astype(np.uint8))
                pngs.append(n)
            if progress: progress(n + 1, last + 1)
        if enc:
            enc.stdin.close(); enc.wait()
            if enc.returncode: raise RuntimeError(f'编码失败 {enc.returncode}')
            if '压缩' in self.cfg['出片']:
                self.say('两遍压缩 ' + self.cfg['出片']['压缩']['码率'])
                compress(self.cfg, mid, out)
                if not self.cfg['出片'].get('保留中间文件'): os.remove(mid)
        lp = (out.rsplit('.', 1)[0] + '_log.json') if mode == 'full' else os.path.join(out, 'log.json')
        with open(lp, 'w', encoding='utf-8') as f: json.dump({'出片方式': 'YUV增量', '工序': self.cfg.get('工序'), '逐帧': log}, f, ensure_ascii=False)
        return dict(out=out, log=lp, frames=sorted(pngs) if mode != 'full' else self.N, fades=info, work=list(self.ws), overlay=True)

    def align(self):
        """每帧在参照区比 ±3 补丁帧的亮度差，最佳偏移不是 0 的帧列出来；再给清晰度比（补丁/原片高频能量）和锐化试算。返回结构化结果。"""
        for P in self.patches: P.pick_fades()
        O = [oc for n, (_, oc) in zip(range(self.N), self.orig_frames())]
        res = {}
        for P in self.patches:
            ref = P.ref
            Ws = [np.stack(list(P.warp(f) for f in frames(s['path'], s['w'], s['h'], matrix=P.mat))) for s in P.segs]
            rows = []
            for n in range(self.N):
                k, _, i = max(P.weights(n), key=lambda x: x[1]); W_ = Ws[k]
                r = {d: float(np.abs(luma(O[n])[ref] - luma(W_[i + d])[ref]).mean() * 255)
                     for d in range(-3, 4) if 0 <= i + d < len(W_)}
                rows.append(r)
            best = [min(r, key=r.get) for r in rows]
            bad = [(n, b, round(rows[n][0], 2), round(rows[n][b], 2)) for n, b in enumerate(best) if b != 0]
            self.say(f'{P.name} 最佳偏移非0的原片帧 (帧, 偏移, 0偏移差, 最佳差): {bad}')
            z = [r[0] for r in rows]
            self.say(f'  0偏移参照区差 中位/最大 {round(float(np.median(z)), 2)} {round(max(z), 2)}')
            sharp = {}
            for amt in (0, 0.3, 0.5, 0.7):
                eo, ew = [], []
                for n in range(0, self.N, 12):
                    k, _, i = max(P.weights(n), key=lambda x: x[1])
                    lo, lw = luma(O[n]), luma(sharpen(Ws[k][i], amt, P.cfg.get('锐化半径', 1.0)))
                    eo.append(np.abs(lo - cv2.GaussianBlur(lo, (0, 0), 1.0))[ref].mean())
                    ew.append(np.abs(lw - cv2.GaussianBlur(lw, (0, 0), 1.0))[ref].mean())
                sharp[amt] = round(float(np.mean(ew) / np.mean(eo)), 3)
                self.say(f'  锐化 {amt}：清晰度比 补丁/原片 {sharp[amt]:.3f}')
            res[P.name] = dict(offset_frames=bad, ref_diff_median=round(float(np.median(z)), 2),
                               ref_diff_max=round(max(z), 2), sharpness_ratio_by_amount=sharp)
        return res
