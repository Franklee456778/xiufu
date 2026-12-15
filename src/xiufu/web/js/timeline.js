// 时间轴：刻度、导出框入点出点和分段、颜色块关键帧、已导出的段、补丁范围、样张。拖两头改范围（松手才提交）。
import { timedKeys } from './api.js';

const LEFT = 58, RIGHT = 10;
const ROW = { ruler: [0, 18], box: [22, 38], keys: [42, 56], patch: [62, 96], samples: [98, 112] };

export class Timeline {
  constructor(app) {
    this.app = app;
    this.cv = document.getElementById('timeline');
    this.drag = null;
    new ResizeObserver(() => this.draw()).observe(this.cv);
    this.cv.addEventListener('pointerdown', e => this.down(e));
    this.cv.addEventListener('pointermove', e => this.move(e));
    this.cv.addEventListener('pointerup', e => this.up(e));
  }

  get N() { const d = this.app.S.data; return d ? d.原片.帧数 : 1; }
  get w() { return this.cv.clientWidth; }
  x(n) { return LEFT + (n / Math.max(1, this.N - 1)) * (this.w - LEFT - RIGHT); }
  n(x) { return Math.max(0, Math.min(this.N - 1, Math.round((x - LEFT) / Math.max(1, this.w - LEFT - RIGHT) * (this.N - 1)))); }
  pos(e) { const r = this.cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
  inRow(y, k) { return y >= ROW[k][0] - 2 && y <= ROW[k][1] + 2; }

  box() { const S = this.app.S; return S.data && S.data.导出框.find(b => b.编号 === S.selBox); }
  boxRange(b) {
    const d = this.drag;
    if (d && (d.kind === 'boxIn' || d.kind === 'boxOut')) return [d.a, d.b];
    return [b.入点 ?? 0, b.出点 ?? this.N - 1];
  }
  patch() { const S = this.app.S; return S.data && (S.data.补丁 || [])[S.selPatch]; }
  patchSpan(p) {
    const starts = (p.段 || []).map(s => s.起点).filter(v => v !== null && v !== undefined);
    return p.范围 ? [...p.范围] : [starts.length ? Math.max(0, Math.min(...starts)) : 0, this.N - 1];
  }

  down(e) {
    const S = this.app.S;
    if (!S.data) return;
    this.cv.setPointerCapture(e.pointerId);
    const [x, y] = this.pos(e), n = this.n(x), near = v => Math.abs(this.x(v) - x) <= 6;
    const b = this.box();
    if (b && this.inRow(y, 'box')) {
      const [a, z] = this.boxRange(b);
      if (near(a)) { this.drag = { kind: 'boxIn', a, b: z, box: b.编号 }; return; }
      if (near(z)) { this.drag = { kind: 'boxOut', a, b: z, box: b.编号 }; return; }
    }
    const p = this.patch();
    if (p && this.inRow(y, 'patch')) {
      const [a, z] = this.patchSpan(p);
      if (near(a)) { this.drag = { kind: 'patchA', a, b: z }; return; }
      if (near(z)) { this.drag = { kind: 'patchB', a, b: z }; return; }
      const started = (p.段 || []).every(s => s.起点 !== null && s.起点 !== undefined);
      if (started && n > a && n < z) { this.drag = { kind: 'patchShift', a, b: z, n0: n, k: 0 }; return; }
    }
    if (this.inRow(y, 'keys') || this.inRow(y, 'samples')) {
      const marks = this.inRow(y, 'keys') ? this.keyFrames() : (S.samples ? S.samples.帧 : []);
      const hit = marks.find(near);
      if (hit !== undefined) { this.app.viewer.pause(); this.app.viewer.seek(hit); return; }
    }
    this.app.viewer.pause();
    this.drag = { kind: 'scrub' };
    this.app.viewer.seek(n);
  }

  move(e) {
    const d = this.drag;
    if (!d) { this.hover(e); return; }
    const n = this.n(this.pos(e)[0]);
    if (d.kind === 'scrub') { this.app.viewer.seek(n); return; }
    if (d.kind === 'boxIn' || d.kind === 'patchA') d.a = Math.min(n, d.b);
    if (d.kind === 'boxOut' || d.kind === 'patchB') d.b = Math.max(n, d.a);
    if (d.kind === 'patchShift') d.k = n - d.n0;
    if (d.kind !== 'patchShift') this.app.viewer.seek(d.kind === 'boxIn' || d.kind === 'patchA' ? d.a : d.b);    // 画面跟着把手走，方便对帧
    this.draw();
  }

  async up() {
    const d = this.drag; this.drag = null;
    if (!d) return;
    const S = this.app.S;
    if (d.kind === 'boxIn' || d.kind === 'boxOut') {
      const b = S.data.导出框.find(x => x.编号 === d.box);
      if (b && (d.a !== (b.入点 ?? 0) || d.b !== (b.出点 ?? this.N - 1)))
        await this.app.cmd('box_set', { box: d.box, in_frame: d.a, out_frame: d.b });
    } else if (d.kind === 'patchA' || d.kind === 'patchB') {
      await this.app.cmd('patch_range', { patch: S.selPatch, range: [d.a, d.b] });
    } else if (d.kind === 'patchShift' && d.k) {
      await this.app.cmd('patch_range', { patch: S.selPatch, shift: d.k });
    }
    this.draw();
  }

  hover(e) {
    const [x, y] = this.pos(e), near = v => Math.abs(this.x(v) - x) <= 6;
    let c = 'pointer';
    const b = this.box(), p = this.patch();
    if (b && this.inRow(y, 'box') && this.boxRange(b).some(near)) c = 'ew-resize';
    else if (p && this.inRow(y, 'patch') && this.patchSpan(p).some(near)) c = 'ew-resize';
    this.cv.style.cursor = c;
  }

  keyFrames() {
    const S = this.app.S, b = this.box();
    const c = b && b.颜色块.find(x => x.编号 === S.selBlock);
    return c ? timedKeys(c) : [];
  }

  draw() {
    const S = this.app.S, cv = this.cv, dpr = window.devicePixelRatio || 1;
    const W = cv.clientWidth, H = cv.clientHeight;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    const css = getComputedStyle(document.documentElement), col = k => css.getPropertyValue(k).trim();
    const text = col('--text'), muted = col('--muted'), line = col('--line'), accent = col('--accent'), accent2 = col('--accent2');
    g.font = '11px system-ui, sans-serif';
    if (!S.data) return;
    const N = this.N, fps = S.fps || 24;

    // 行名
    g.fillStyle = muted;
    [['导出框', 'box'], ['关键帧', 'keys'], ['补丁', 'patch'], ['样张', 'samples']].forEach(([t, k]) => g.fillText(t, 6, (ROW[k][0] + ROW[k][1]) / 2 + 4));

    // 刻度：间隔至少 70 像素
    const px = (W - LEFT - RIGHT) / Math.max(1, N - 1);
    const steps = [1, 2, 5, 10, 12, 24, 48, 120, 240, 480, 1200, 2400, 7200].map(k => k * Math.max(1, Math.round(fps)) / 24);
    const step = Math.max(1, Math.round(steps.find(k => k * px >= 70) || N));
    g.strokeStyle = line; g.fillStyle = muted;
    for (let f = 0; f < N; f += step) {
      const x = this.x(f);
      g.beginPath(); g.moveTo(x, 10); g.lineTo(x, 18); g.stroke();
      g.fillText(fps && step >= fps ? `${(f / fps).toFixed(f % Math.round(fps) ? 1 : 0)}s` : String(f), x + 2, 10);
    }

    // 导出框：入点出点 + 分段
    const b = this.box();
    if (b) {
      const [a, z] = this.boxRange(b), [y0, y1] = ROW.box;
      g.fillStyle = 'rgba(255,204,51,.18)'; g.fillRect(this.x(a), y0, this.x(z) - this.x(a), y1 - y0);
      const segs = (S.plan && !this.drag && S.plan.导出框 === b.编号) ? S.plan.段 : [];
      segs.forEach((sg, i) => {
        g.fillStyle = i % 2 ? 'rgba(255,204,51,.32)' : 'rgba(255,204,51,.5)';
        g.fillRect(this.x(sg.起帧), y0 + 2, Math.max(1, this.x(sg.止帧) - this.x(sg.起帧)), y1 - y0 - 4);
        g.fillStyle = text; g.fillText(String(sg.段), this.x(sg.起帧) + 3, y1 - 4);
      });
      g.fillStyle = accent2;
      for (const v of [a, z]) g.fillRect(this.x(v) - 2, y0 - 1, 4, y1 - y0 + 2);
      // 这个框已导出过的段
      (S.data.导出档案 || []).filter(r => r.导出框 === b.编号).slice(-1).forEach(r => r.段.forEach(sg => {
        g.fillStyle = 'rgba(60,207,122,.8)'; g.fillRect(this.x(sg.起帧), y1 + 1, Math.max(1, this.x(sg.止帧) - this.x(sg.起帧)), 2);
      }));
    }

    // 关键帧
    g.fillStyle = accent2;
    for (const k of this.keyFrames()) {
      const x = this.x(k), y = (ROW.keys[0] + ROW.keys[1]) / 2;
      g.beginPath(); g.moveTo(x, y - 6); g.lineTo(x + 5, y); g.lineTo(x, y + 6); g.lineTo(x - 5, y); g.closePath(); g.fill();
    }

    // 补丁
    const ps = S.data.补丁 || [];
    if (ps.length) {
      const [y0, y1] = ROW.patch, h = Math.max(4, Math.min(14, (y1 - y0) / ps.length - 2));
      ps.forEach((p, i) => {
        const sel = i === S.selPatch, y = y0 + i * (h + 2);
        let [a, z] = this.patchSpan(p);
        const d = this.drag;
        if (sel && d && d.kind.startsWith('patch')) { a = d.a + (d.k || 0); z = d.b + (d.k || 0); }
        g.fillStyle = p.停用 ? 'rgba(128,128,128,.35)' : sel ? 'rgba(181,124,255,.75)' : 'rgba(181,124,255,.35)';
        g.fillRect(this.x(a), y, Math.max(2, this.x(z) - this.x(a)), h);
        g.fillStyle = '#fff';
        (p.段 || []).forEach(s => { if (s.起点 !== null && s.起点 !== undefined) g.fillRect(this.x(s.起点), y, 1, h); });
        if (sel) { g.fillStyle = '#b57cff'; for (const v of [a, z]) g.fillRect(this.x(v) - 2, y - 1, 4, h + 2); }
        if (h >= 10) { g.fillStyle = text; g.fillText(p.名字 + (p.停用 ? '（停用）' : ''), this.x(a) + 4, y + h - 2); }
      });
    }

    // 样张
    if (S.samples) {
      g.fillStyle = S.samples.设置没变 ? accent2 : muted;
      for (const f of S.samples.帧) {
        const x = this.x(f), y = ROW.samples[0];
        g.beginPath(); g.moveTo(x - 5, y); g.lineTo(x + 5, y); g.lineTo(x, y + 9); g.closePath(); g.fill();
      }
    }

    // 播放头
    const x = this.x(this.app.viewer.frame);
    g.strokeStyle = '#ff4d4d'; g.lineWidth = 1.5; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); g.lineWidth = 1;
    g.fillStyle = accent;
  }
}
