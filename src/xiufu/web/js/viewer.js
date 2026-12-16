// 画面：播放（网页用的 H.264 全 I 帧代理，帧号 = 时间 × 帧率）、缩放平移、叠加层（导出框、颜色块、替换区）、拖动编辑。
// 坐标一律是原片像素；屏幕位置 = 偏移 + 原片坐标 × 缩放。
import { blockRect, normBox, RATIO, COLORS, zoomOf, q, timedKeys } from './api.js';

const HS = 7;      // 把手大小（屏幕像素）
const r1 = v => Math.round(v * 10) / 10;

export class Viewer {
  constructor(app) {
    this.app = app;
    this.stage = document.getElementById('stage');
    this.video = document.getElementById('video');
    this.layerImg = document.getElementById('layerImg');
    this.origImg = document.getElementById('origImg');
    this.cv = document.getElementById('overlay');
    this.msgEl = document.getElementById('stageMsg');
    this.s = 1; this.ox = 0; this.oy = 0; this.fitMode = true;
    this.W = 0; this.H = 0; this.fps = 24; this.N = 1;
    this.frame = 0; this.shown = -1; this.pending = null; this.inflight = null;
    this.rate = 0; this.revTimer = null; this.proxyW = 0; this.src = '';
    this.drag = null; this.spaceDown = false;
    this.origKey = ''; this.layerKey = '';

    const v = this.video;
    v.addEventListener('loadedmetadata', () => { this.layout(); this.seek(this.frame, true); });
    v.addEventListener('seeked', () => {
      this.inflight = null;
      if (this.pending !== null) { const n = this.pending; this.pending = null; this.seek(n, true); }
    });
    v.addEventListener('ended', () => this.pause());
    v.addEventListener('error', () => this.msg('视频打不开：' + (v.error && v.error.message || '')));
    const onFrame = (now, meta) => {
      const n = Math.min(this.N - 1, Math.max(0, Math.round(meta.mediaTime * this.fps)));
      this.shown = n;
      if (!v.paused) { this.frame = n; this.app.onFrame(n); }
      v.requestVideoFrameCallback(onFrame);
    };
    v.requestVideoFrameCallback(onFrame);

    new ResizeObserver(() => this.layout()).observe(this.stage);
    this.cv.addEventListener('pointerdown', e => this.down(e));
    this.cv.addEventListener('pointermove', e => this.move(e));
    this.cv.addEventListener('pointerup', e => this.up(e));
    this.cv.addEventListener('pointercancel', () => { this.drag = null; this.draw(); });
    this.cv.addEventListener('pointerleave', () => { if (this.hover) { this.hover = null; this.draw(); } });
    this.blurMasks = new Map(); this.blurWant = '';
    this.cv.addEventListener('wheel', e => this.wheel(e), { passive: false });
    this.cv.addEventListener('contextmenu', e => e.preventDefault());
    this.cv.addEventListener('dblclick', () => this.fit());
  }

  // ---------- 片源、帧 ----------
  setMovie(W, H, fps, N) {
    const changed = W !== this.W || H !== this.H;
    this.W = W; this.H = H; this.fps = fps; this.N = N;
    if (changed) { this.fitMode = true; this.layout(); }
  }

  setSource(url, proxyW) {
    this.proxyW = proxyW || this.W;
    if (url === this.src) return;
    this.pause(); this.src = url; this.shown = -1;
    if (url) { this.video.src = url; this.msg(''); }
    else { this.video.removeAttribute('src'); this.video.load(); }
    this.refreshLayers();
  }

  msg(t) { this.msgEl.textContent = t; }

  seek(n, force = false) {
    n = Math.max(0, Math.min(this.N - 1, Math.round(n)));
    const changed = n !== this.frame;
    this.frame = n;
    if (changed || force) this.app.onFrame(n);
    if (!this.src || this.video.readyState < 1) { this.refreshLayers(); return; }
    if (this.inflight !== null) { this.pending = n; this.refreshLayers(); return; }
    if (!force && this.shown === n && !this.video.seeking) { this.refreshLayers(); return; }
    this.inflight = n;
    this.video.currentTime = (n + 0.5) / this.fps;      // 落在这一帧显示时段的正中间，不会差一帧
    this.refreshLayers();
  }

  get playing() { return !this.video.paused || this.revTimer !== null; }

  play(rate = 1) {
    this.stopRev();
    this.rate = rate;
    if (rate < 0) {                                       // 浏览器不支持倒放：一帧一帧往回跳（全 I 帧代理，跳得动）
      this.video.pause();
      this.revTimer = setInterval(() => {
        if (this.frame <= 0) { this.pause(); return; }
        if (this.inflight === null) this.seek(this.frame - 1);
      }, 1000 / (this.fps * Math.abs(rate)));
    } else {
      if (this.frame >= this.N - 1) this.seek(0);
      this.video.playbackRate = rate;
      this.video.play().catch(() => {});
    }
    this.hideOverlayImages(); this.app.onPlayState(true);
  }

  stopRev() { if (this.revTimer !== null) { clearInterval(this.revTimer); this.revTimer = null; } }

  pause() {
    const was = this.playing;
    this.stopRev(); this.rate = 0;
    if (!this.video.paused) this.video.pause();
    if (was) {
      const n = this.shown >= 0 ? this.shown : this.frame;
      this.seek(n, true);                                 // 停下对齐到整帧
      this.app.onPlayState(false);
    }
  }

  toggle() { this.playing ? this.pause() : this.play(1); }

  jkl(k) {
    const r = this.rate;
    if (k === 'k') { this.pause(); return; }
    if (k === 'l') this.play(r > 0 ? Math.min(r * 2, 8) : 1);
    else this.play(r < 0 ? Math.max(r * 2, -8) : -1);
  }

  // ---------- 布局 ----------
  layout() {
    const r = this.stage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.cv.width = Math.round(r.width * dpr); this.cv.height = Math.round(r.height * dpr);
    this.sw = r.width; this.sh = r.height;
    if (this.fitMode && this.W) {
      this.s = Math.min(r.width / this.W, r.height / this.H) * 0.98;
      this.ox = (r.width - this.W * this.s) / 2; this.oy = (r.height - this.H * this.s) / 2;
    }
    this.apply();
  }

  apply() {
    const st = this.video.style;
    st.left = this.ox + 'px'; st.top = this.oy + 'px'; st.width = this.W * this.s + 'px'; st.height = this.H * this.s + 'px';
    this.stage.classList.toggle('pixel', this.s >= 2 * (this.proxyW || this.W) / (this.W || 1));
    this.place(this.layerImg, this.layerRect);
    this.place(this.origImg, this.origRect);
    this.app.onZoom(this.s);
    this.draw();
    this.scheduleOrig();
  }

  place(img, r) {
    if (!r) return;
    img.style.left = this.ox + r[0] * this.s + 'px'; img.style.top = this.oy + r[1] * this.s + 'px';
    img.style.width = r[2] * this.s + 'px'; img.style.height = r[3] * this.s + 'px';
  }

  fit() { this.fitMode = true; this.layout(); }
  zoomTo(s, cx = this.sw / 2, cy = this.sh / 2) {
    s = Math.max(0.02, Math.min(40, s));
    this.ox = cx - (cx - this.ox) * s / this.s; this.oy = cy - (cy - this.oy) * s / this.s;
    this.s = s; this.fitMode = false; this.apply();
  }

  wheel(e) {
    e.preventDefault();
    const r = this.cv.getBoundingClientRect();
    this.zoomTo(this.s * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), e.clientX - r.left, e.clientY - r.top);
  }

  toImg(e) {
    const r = this.cv.getBoundingClientRect();
    return [(e.clientX - r.left - this.ox) / this.s, (e.clientY - r.top - this.oy) / this.s];
  }

  // ---------- 原片像素、样张层（向引擎要图，盖在画面上） ----------
  hideOverlayImages() { this.origImg.style.display = 'none'; this.origKey = ''; }

  refreshLayers() {
    const S = this.app.S, n = this.frame;
    const want = (S.layer === 'sample' || S.layer === 'diff') && S.samples && S.samples.帧.includes(n) && S.samples.工作区 && !this.playing;
    if (!want) { this.layerImg.style.display = 'none'; this.layerKey = ''; }
    else {
      const key = `${S.layer}:${n}:${S.samples.目录}`;
      if (key !== this.layerKey) {
        this.layerKey = key;
        const r = S.samples.工作区, img = new Image();
        img.onload = () => {
          if (this.layerKey !== key) return;
          this.layerImg.src = img.src; this.layerRect = r; this.place(this.layerImg, r); this.layerImg.style.display = 'block';
        };
        img.src = q('/frame', { dir: S.dir, layer: S.layer, n, roi: r.join(','), max_side: 0 });
      }
    }
    this.origImg.style.display = 'none'; this.origKey = '';
    this.scheduleOrig();
  }

  scheduleOrig() {
    clearTimeout(this.origT);
    this.origT = setTimeout(() => this.loadOrig(), 180);
  }

  loadOrig() {
    const S = this.app.S;
    if (!S.dir || this.playing || S.layer !== 'orig' || !this.W) { this.origImg.style.display = 'none'; return; }
    const dens = (this.proxyW || this.W) / this.W;       // 代理每个原片像素占几个代理像素
    if (this.s <= dens * 1.01) { this.origImg.style.display = 'none'; this.app.setBadge(); return; }
    const x0 = Math.max(0, Math.floor(-this.ox / this.s)), y0 = Math.max(0, Math.floor(-this.oy / this.s));
    const x1 = Math.min(this.W, Math.ceil((this.sw - this.ox) / this.s)), y1 = Math.min(this.H, Math.ceil((this.sh - this.oy) / this.s));
    if (x1 - x0 < 2 || y1 - y0 < 2) return;
    const roi = [x0, y0, x1 - x0, y1 - y0], n = this.frame, key = `${n}:${roi}`;
    if (key === this.origKey) return;
    this.origKey = key;
    const img = new Image();
    img.onload = () => {
      if (this.origKey !== key || this.playing || this.frame !== n) return;
      this.origImg.src = img.src; this.origRect = roi; this.place(this.origImg, roi); this.origImg.style.display = 'block';
      this.app.setBadge('原片像素');
    };
    img.src = q('/frame', { dir: S.dir, layer: 'orig', n, roi: roi.join(','), max_side: 0 });
  }

  // ---------- 命中测试 ----------
  boxes() { return (this.app.S.data && this.app.S.data.导出框) || []; }
  selBox() { return this.boxes().find(b => b.编号 === this.app.S.selBox); }
  blocksOf(b) { return (b && b.颜色块) || []; }

  handles(r) {       // 8 个把手：0 左上 1 上 2 右上 3 右 4 右下 5 下 6 左下 7 左
    const [x, y, w, h] = r;
    return [[x, y], [x + w / 2, y], [x + w, y], [x + w, y + h / 2], [x + w, y + h], [x + w / 2, y + h], [x, y + h], [x, y + h / 2]];
  }

  hitHandle(r, p, corners) {
    const t = HS / this.s;
    const hs = this.handles(r);
    for (let i = 0; i < 8; i++) {
      if (corners && i % 2) continue;
      if (Math.abs(p[0] - hs[i][0]) <= t && Math.abs(p[1] - hs[i][1]) <= t) return i;
    }
    return -1;
  }

  inside(r, p, pad = 0) { return p[0] >= r[0] - pad && p[0] <= r[0] + r[2] + pad && p[1] >= r[1] - pad && p[1] <= r[1] + r[3] + pad; }

  editable(c) { return !c.手画 && !(c.人脸 !== undefined && c.人脸 !== null && c.人脸 !== false) && !(c.遮罩 && (c.遮罩.引用 || []).length); }

  // ---------- 拖动 ----------
  down(e) {
    const S = this.app.S;
    this.stage.focus();
    if (!S.data) return;
    this.cv.setPointerCapture(e.pointerId);
    const p = this.toImg(e), base = { x0: p[0], y0: p[1], sx: e.clientX, sy: e.clientY, moved: false };
    if (this.spaceDown) this.app.spacePanned = true;
    if (e.button === 1 || e.button === 2 || e.altKey || this.spaceDown) { this.drag = { ...base, kind: 'pan', ox: this.ox, oy: this.oy }; return; }
    if (S.tool === 'P') { this.drag = { ...base, kind: 'stroke', pts: [[r1(p[0]), r1(p[1])]], erase: e.shiftKey }; this.draw(); return; }
    if (S.tool === 'B') { this.drag = { ...base, kind: 'newBox', orient: S.newOrient }; return; }
    if (S.tool === 'C') {
      if (!this.selBox()) { this.app.toast('先选一个导出框（颜色块画在导出框里）'); this.drag = null; return; }
      this.drag = { ...base, kind: 'newBlock' }; return;
    }
    // 选择工具
    const sb = this.selBox();
    const selC = sb && this.blocksOf(sb).find(c => c.编号 === S.selBlock);
    if (selC && this.editable(selC)) {
      const r = blockRect(selC, this.frame), h = this.hitHandle(r, p, false);
      if (h >= 0) { this.drag = { ...base, kind: 'blockResize', h, r0: [...r], c: selC }; return; }
    }
    const blocks = this.blocksOf(sb).slice().reverse();
    for (const c of blocks) {
      const r = blockRect(c, this.frame);
      if (this.inside(r, p)) {
        if (S.selBlock !== c.编号) this.app.selectBlock(c.编号);
        this.drag = this.editable(c) ? { ...base, kind: 'blockMove', r0: [...r], c } : null;
        return;
      }
    }
    if (sb) {
      const h = this.hitHandle(sb.框, p, true);
      if (h >= 0) { this.drag = { ...base, kind: 'boxResize', h, r0: [...sb.框], b: sb }; return; }
    }
    for (const b of this.boxes().slice().reverse()) {
      if (this.inside(b.框, p)) {
        if (S.selBox !== b.编号) this.app.selectBox(b.编号);
        else if (S.selBlock !== null) this.app.selectBlock(null);
        this.drag = { ...base, kind: 'boxMove', r0: [...b.框], b };
        return;
      }
    }
    this.drag = { ...base, kind: 'pan', ox: this.ox, oy: this.oy, deselect: true };
  }

  move(e) {
    const d = this.drag;
    if (!d) {
      this.hoverCursor(e);
      if (this.app.S.tool === 'P') { this.hover = this.toImg(e); this.hoverShift = e.shiftKey; this.draw(); }
      return;
    }
    if (Math.abs(e.clientX - d.sx) + Math.abs(e.clientY - d.sy) > 3) d.moved = true;
    const p = this.toImg(e), dx = p[0] - d.x0, dy = p[1] - d.y0;
    const { W, H } = this;
    if (d.kind === 'stroke') {
      const last = d.pts[d.pts.length - 1], gap = Math.max(2 / this.s, this.app.S.brush / 10);
      if (Math.hypot(p[0] - last[0], p[1] - last[1]) >= gap) d.pts.push([r1(p[0]), r1(p[1])]);
      this.hover = p; this.draw(); return;
    }
    if (d.kind === 'pan') { this.ox = d.ox + e.clientX - d.sx; this.oy = d.oy + e.clientY - d.sy; this.fitMode = false; this.apply(); return; }
    if (d.kind === 'newBox') {
      const [a, b] = RATIO[d.orient];
      const w = Math.max(Math.abs(dx), Math.abs(dy) * a / b), h = w * b / a;
      d.raw = w; d.preview = normBox(d.orient, dx < 0 ? d.x0 - w : d.x0, dy < 0 ? d.y0 - h : d.y0, w, W, H);
    } else if (d.kind === 'newBlock') {
      d.preview = [Math.min(d.x0, p[0]), Math.min(d.y0, p[1]), Math.abs(dx), Math.abs(dy)].map(Math.round);
    } else if (d.kind === 'boxMove') {
      d.preview = normBox(d.b.方向, d.r0[0] + dx, d.r0[1] + dy, d.r0[2], W, H);
    } else if (d.kind === 'boxResize') {
      const [a, b] = RATIO[d.b.方向], r = d.r0;
      const ax = d.h === 0 || d.h === 6 ? r[0] + r[2] : r[0], ay = d.h === 0 || d.h === 2 ? r[1] + r[3] : r[1];
      const w = Math.max(Math.abs(p[0] - ax), Math.abs(p[1] - ay) * a / b), h = w * b / a;
      d.preview = normBox(d.b.方向, p[0] < ax ? ax - w : ax, p[1] < ay ? ay - h : ay, w, W, H);
    } else if (d.kind === 'blockMove') {
      d.preview = [d.r0[0] + dx, d.r0[1] + dy, d.r0[2], d.r0[3]].map(v => Math.round(v * 100) / 100);
    } else if (d.kind === 'blockResize') {
      let [x0, y0, x1, y1] = [d.r0[0], d.r0[1], d.r0[0] + d.r0[2], d.r0[1] + d.r0[3]];
      if ([0, 6, 7].includes(d.h)) x0 = p[0];
      if ([2, 3, 4].includes(d.h)) x1 = p[0];
      if ([0, 1, 2].includes(d.h)) y0 = p[1];
      if ([4, 5, 6].includes(d.h)) y1 = p[1];
      d.preview = [Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0)].map(v => Math.round(v * 100) / 100);
    }
    this.draw();
  }

  async up(e) {
    const d = this.drag; this.drag = null;
    if (!d) return;
    const S = this.app.S;
    if (d.kind === 'stroke') { this.pendingStroke = d; this.draw(); await this.app.addBlurStroke(d.pts, d.erase); this.pendingStroke = null; this.draw(); return; }
    if (d.kind === 'pan') { if (!d.moved && d.deselect && S.selBlock !== null) this.app.selectBlock(null); this.draw(); return; }
    if (!d.moved || !d.preview) { this.draw(); return; }
    const pv = d.preview;
    if (d.kind === 'newBox') {
      if (d.raw < RATIO[d.orient][0] * 4) { this.draw(); return; }
      const r = await this.app.cmd('box_add', { orient: d.orient, rect: [pv[0], pv[1], pv[2]] });
      if (r) { this.app.selectBox(r.导出框); this.app.setTool('V'); }
    } else if (d.kind === 'newBlock') {
      if (pv[2] < 4 || pv[3] < 4) { this.draw(); return; }
      const r = await this.app.cmd('block_add', { box: S.selBox, color: S.newColor, rect: pv });
      if (r && r.颜色块 !== undefined) this.app.selectBlock(r.颜色块);
    } else if (d.kind === 'boxMove' || d.kind === 'boxResize') {
      this.pendingRect = { kind: 'box', id: d.b.编号, r: pv };
      await this.app.cmd('box_set', { box: d.b.编号, rect: [pv[0], pv[1], pv[2]] });
    } else if (d.kind === 'blockMove' || d.kind === 'blockResize') {
      if (pv[2] < 2 || pv[3] < 2) { this.draw(); return; }
      this.pendingRect = { kind: 'block', id: d.c.编号, r: pv };
      if (timedKeys(d.c).length) await this.app.cmd('key_set', { block: d.c.编号, frame: this.frame, rect: pv });
      else await this.app.cmd('block_set', { block: d.c.编号, rect: pv });
    }
    this.pendingRect = null;
    this.draw();
  }

  hoverCursor(e) {
    const S = this.app.S;
    if (!S.data) return;
    if (this.spaceDown) { this.cv.style.cursor = 'grab'; return; }
    if (S.tool === 'P') { this.cv.style.cursor = 'none'; return; }
    if (S.tool !== 'V') { this.cv.style.cursor = 'crosshair'; return; }
    const p = this.toImg(e), sb = this.selBox();
    let c = 'default';
    const selC = sb && this.blocksOf(sb).find(x => x.编号 === S.selBlock);
    const cur = ['nwse-resize', 'ns-resize', 'nesw-resize', 'ew-resize', 'nwse-resize', 'ns-resize', 'nesw-resize', 'ew-resize'];
    if (selC && this.editable(selC) && this.hitHandle(blockRect(selC, this.frame), p) >= 0) c = cur[this.hitHandle(blockRect(selC, this.frame), p)];
    else if (sb && this.blocksOf(sb).some(x => this.inside(blockRect(x, this.frame), p))) c = 'move';
    else if (sb && this.hitHandle(sb.框, p, true) >= 0) c = cur[this.hitHandle(sb.框, p, true)];
    else if (this.boxes().some(b => this.inside(b.框, p))) c = 'move';
    this.cv.style.cursor = c;
  }

  // ---------- 画叠加层 ----------
  draw() {
    const S = this.app.S, g = this.cv.getContext('2d'), dpr = window.devicePixelRatio || 1;
    g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, this.cv.width, this.cv.height);
    if (!S.data || !this.W) return;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const s = this.s, X = x => this.ox + x * s, Y = y => this.oy + y * s;
    const rect = (r, stroke, lw = 1, dash = null, fill = null) => {
      g.beginPath(); g.rect(X(r[0]), Y(r[1]), r[2] * s, r[3] * s);
      if (fill) { g.fillStyle = fill; g.fill(); }
      if (stroke) { g.setLineDash(dash || []); g.lineWidth = lw; g.strokeStyle = stroke; g.stroke(); g.setLineDash([]); }
    };
    const handlesAt = (r, corners) => {
      g.fillStyle = '#fff'; g.strokeStyle = '#000'; g.lineWidth = 1;
      this.handles(r).forEach((h, i) => {
        if (corners && i % 2) return;
        g.fillRect(X(h[0]) - HS / 2, Y(h[1]) - HS / 2, HS, HS); g.strokeRect(X(h[0]) - HS / 2, Y(h[1]) - HS / 2, HS, HS);
      });
    };
    const label = (t, x, y, color = '#fff') => {
      g.font = '12px -apple-system, "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif';
      const w = g.measureText(t).width + 8;
      g.fillStyle = 'rgba(0,0,0,.6)'; g.fillRect(x, y - 16, w, 16); g.fillStyle = color; g.fillText(t, x + 4, y - 4);
    };
    const d = this.drag, n = this.frame;

    // 替换区（补丁）
    if (S.showRegion) {
      (S.data.补丁 || []).forEach((p, i) => {
        if (p.停用) return;
        const sel = i === S.selPatch;
        const f = p.羽化 || 0;
        for (const r of p.替换区 || []) {
          if (r.length !== 4) continue;
          const rr = [r[0], r[1], r[2] - r[0], r[3] - r[1]];
          rect(rr, sel ? '#BF5AF2' : 'rgba(191,90,242,.6)', sel ? 2 : 1);
          if (f > 0) rect([rr[0] - f, rr[1] - f, rr[2] + 2 * f, rr[3] + 2 * f], 'rgba(191,90,242,.55)', 1, [5, 4]);
        }
        for (const r of p.核心区 || []) if (r.length === 4) rect([r[0], r[1], r[2] - r[0], r[3] - r[1]], 'rgba(64,200,224,.85)', 1, [2, 3]);
      });
    }

    // 导出框
    const sb = this.selBox();
    const boxR = b => (d && (d.kind === 'boxMove' || d.kind === 'boxResize') && d.b.编号 === b.编号 && d.preview)
      || (this.pendingRect && this.pendingRect.kind === 'box' && this.pendingRect.id === b.编号 && this.pendingRect.r) || b.框;
    if (sb && S.dimOutside) {
      const r = boxR(sb);
      g.fillStyle = 'rgba(0,0,0,.45)';
      g.beginPath(); g.rect(X(0), Y(0), this.W * s, this.H * s); g.rect(X(r[0]), Y(r[1]), r[2] * s, r[3] * s); g.fill('evenodd');
    }
    for (const b of this.boxes()) {
      const r = boxR(b), sel = sb && b.编号 === sb.编号;
      rect(r, sel ? '#FFD60A' : 'rgba(255,255,255,.8)', sel ? 2 : 1, sel ? null : [6, 4]);
      label(`${b.名字} · ${b.方向} · ×${zoomOf({ 方向: b.方向, 框: r }).toFixed(2)}`, X(r[0]), Y(r[1]), sel ? '#FFD60A' : '#fff');
      if (sel && S.tool === 'V') handlesAt(r, true);
    }

    // 颜色块（选中导出框里的）
    if (sb) {
      for (const c of this.blocksOf(sb)) {
        let r = blockRect(c, n);
        if (d && (d.kind === 'blockMove' || d.kind === 'blockResize') && d.c.编号 === c.编号 && d.preview) r = d.preview;
        else if (this.pendingRect && this.pendingRect.kind === 'block' && this.pendingRect.id === c.编号) r = this.pendingRect.r;
        const col = COLORS[c.颜色] || [255, 0, 0], sel = c.编号 === S.selBlock;
        const special = !this.editable(c);
        rect(r, sel ? '#fff' : `rgba(${col},.95)`, sel ? 2 : 1, special ? [4, 3] : null,
          special ? null : `rgba(${col.join(',')},${S.blockOpacity})`);
        if (special) label(c.手画 ? '手画遮罩（第 2 期）' : c.人脸 !== undefined ? '人脸涂绿（第 2 期）' : '按遮罩涂', X(r[0]), Y(r[1]) + 16);
        if (sel && !special && S.tool === 'V') handlesAt(r, false);
        if (sel && timedKeys(c).includes(n)) label('◆ 关键帧', X(r[0]), Y(r[1] + r[3]) + 18, '#FFD60A');
      }
    }

    // 正在画的新框 / 新颜色块
    if (d && d.preview && d.kind === 'newBox') {
      rect(d.preview, '#FFD60A', 2, [6, 3]);
      label(`${d.preview[2]}×${d.preview[3]} · ×${zoomOf({ 方向: d.orient, 框: d.preview }).toFixed(2)}`, X(d.preview[0]), Y(d.preview[1]), '#FFD60A');
    }
    if (d && d.preview && d.kind === 'newBlock') rect(d.preview, '#fff', 1, [4, 3], `rgba(${COLORS[S.newColor]},.4)`);
    if (d && d.preview && (d.kind === 'blockMove' || d.kind === 'blockResize'))
      label(`${Math.round(d.preview[2])}×${Math.round(d.preview[3])}`, X(d.preview[0]), Y(d.preview[1]));

    // 转深度：手涂模糊区（青色）。跟踪过、而且是按现在的笔画跟踪的 → 画引擎给的这一帧遮罩；否则画笔画本身
    const up = S.mode === 'depth' && S.up;
    if (up && (up.设置.路线 || '人头模糊') === '人头模糊') {
      const strokes = up.设置.模糊笔画 || [], tr = up.设置.模糊跟踪;
      const m = up.派生.模糊已跟踪 && tr && this.blurMask(n, tr.指纹 || '');
      if (m) {
        g.save(); g.globalAlpha = 0.45; g.imageSmoothingEnabled = s < 1;
        g.drawImage(m.c, X(m.crop[0]), Y(m.crop[1]), m.crop[2] * s, m.crop[3] * s); g.restore();
      } else if (strokes.length) {
        this.paintStrokes(g, strokes.filter(st => !st.范围 || (n >= st.范围[0] && n <= st.范围[1])), 0.4);
      }
    }
    const ps = (d && d.kind === 'stroke') ? d : this.pendingStroke;
    if (ps) this.paintStrokes(g, [{ 粗: S.brush, 擦: false, 点: ps.pts }], ps.erase ? 0.25 : 0.5, ps.erase);
    if (S.tool === 'P' && this.hover) {                    // 笔刷光标：笔刷大小的圆圈（Shift = 擦，虚线）
      const r = S.brush * s / 2, cx = X(this.hover[0]), cy = Y(this.hover[1]);
      g.lineWidth = 1; g.setLineDash(this.hoverShift || (d && d.erase) ? [3, 3] : []);
      g.strokeStyle = 'rgba(0,0,0,.6)'; g.beginPath(); g.arc(cx, cy, r + 1, 0, 7); g.stroke();
      g.strokeStyle = '#fff'; g.beginPath(); g.arc(cx, cy, r, 0, 7); g.stroke(); g.setLineDash([]);
    }
  }

  /** 按顺序画笔画（擦的那几笔挖掉前面涂的），整层再按透明度盖上 */
  paintStrokes(g, strokes, alpha, dashed = false) {
    const s = this.s, dpr = window.devicePixelRatio || 1;
    const off = this.off || (this.off = document.createElement('canvas'));
    if (off.width !== this.cv.width || off.height !== this.cv.height) { off.width = this.cv.width; off.height = this.cv.height; }
    const o = off.getContext('2d');
    o.setTransform(1, 0, 0, 1, 0, 0); o.clearRect(0, 0, off.width, off.height); o.setTransform(dpr, 0, 0, dpr, 0, 0);
    o.lineCap = 'round'; o.lineJoin = 'round';
    for (const st of strokes) {
      const P = st.点 || []; if (!P.length) continue;
      o.globalCompositeOperation = st.擦 ? 'destination-out' : 'source-over';
      o.strokeStyle = o.fillStyle = dashed ? '#FF9F0A' : '#64D2FF';
      o.lineWidth = st.粗 * s;
      o.beginPath();
      if (P.length === 1) { o.arc(this.ox + P[0][0] * s, this.oy + P[0][1] * s, st.粗 * s / 2, 0, 7); o.fill(); continue; }
      o.moveTo(this.ox + P[0][0] * s, this.oy + P[0][1] * s);
      for (const q of P.slice(1)) o.lineTo(this.ox + q[0] * s, this.oy + q[1] * s);
      o.stroke();
    }
    o.globalCompositeOperation = 'source-over';
    g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = alpha; g.drawImage(off, 0, 0); g.restore();
  }

  /** 跟踪后的手涂模糊区第 n 帧（引擎给灰度 PNG + 裁切），换成青色半透明图缓存起来；还没取到时返回 null 并去取 */
  blurMask(n, fp) {
    const key = fp + ':' + n, hit = this.blurMasks.get(key);
    if (hit) return hit;
    if (this.playing || this.blurWant === key) return null;
    this.blurWant = key;
    const S = this.app.S;
    fetch(q('/upscale/blur_mask', { dir: S.dir, n }), { credentials: 'same-origin', cache: 'no-store' }).then(async r => {
      if (!r.ok) return;
      const crop = (r.headers.get('x-crop') || '').split(',').map(Number);
      const bmp = await createImageBitmap(await r.blob());
      const c = document.createElement('canvas'); c.width = bmp.width; c.height = bmp.height;
      const o = c.getContext('2d'); o.drawImage(bmp, 0, 0);
      const im = o.getImageData(0, 0, c.width, c.height), a = im.data;
      for (let i = 0; i < a.length; i += 4) { const v = a[i]; a[i] = 100; a[i + 1] = 210; a[i + 2] = 255; a[i + 3] = v; }
      o.putImageData(im, 0, 0);
      if (this.blurMasks.size > 300) this.blurMasks.clear();
      if (crop.length === 4) this.blurMasks.set(key, { c, crop });
      if (this.frame === n) this.draw();
    }).catch(() => {}).finally(() => { if (this.blurWant === key) this.blurWant = ''; });
    return null;
  }
}
