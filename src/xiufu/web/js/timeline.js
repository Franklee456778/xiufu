// 时间轴（和 Mac 版一样）：刻度、第 1 行导出范围和分段、第 2 行颜色块关键帧、第 3 行已导出的段、第 4 行补丁各段和样张。
// 每帧是一个格子：第 n 帧从 x(n) 画到 x(n+1)。拖两头改范围（松手才提交）。
import { timedKeys } from './api.js';

const PAD = 12;
const lane = i => [24 + i * 26, 44 + i * 26];
const ROW = { box: lane(0), keys: lane(1), done: lane(2), patch: lane(3), samples: [lane(3)[1] - 8, lane(3)[1] + 6] };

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
  x(n) { return PAD + (n / Math.max(1, this.N)) * (this.w - 2 * PAD); }
  n(x) { return Math.max(0, Math.min(this.N - 1, Math.floor((x - PAD) / Math.max(1, this.w - 2 * PAD) * this.N))); }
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
      if (near(z + 1)) { this.drag = { kind: 'boxOut', a, b: z, box: b.编号 }; return; }
      if (near(a)) { this.drag = { kind: 'boxIn', a, b: z, box: b.编号 }; return; }
    }
    if (this.inRow(y, 'keys') || this.inRow(y, 'samples')) {
      const marks = this.inRow(y, 'keys') ? this.keyFrames() : (S.samples ? S.samples.帧 : []);
      const hit = marks.find(near);
      if (hit !== undefined) { this.app.viewer.pause(); this.app.viewer.seek(hit); return; }
    }
    const p = this.patch();
    if (p && this.inRow(y, 'patch')) {
      const [a, z] = this.patchSpan(p);
      if (near(z + 1)) { this.drag = { kind: 'patchB', a, b: z }; return; }
      if (near(a)) { this.drag = { kind: 'patchA', a, b: z }; return; }
      const started = (p.段 || []).every(s => s.起点 !== null && s.起点 !== undefined);
      if (started && n >= a && n <= z) { this.drag = { kind: 'patchShift', a, b: z, n0: n, k: 0 }; return; }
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
    const ends = ([a, z]) => [a, z + 1];
    if (b && this.inRow(y, 'box') && ends(this.boxRange(b)).some(near)) c = 'ew-resize';
    else if (p && this.inRow(y, 'patch') && ends(this.patchSpan(p)).some(near)) c = 'ew-resize';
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
    const text = col('--text'), text2 = col('--text2'), text3 = col('--text3'), accent = col('--accent');
    const C = { blue: col('--sys-blue'), teal: col('--sys-teal'), purple: col('--sys-purple'), pink: col('--sys-pink'),
      green: col('--sys-green'), yellow: col('--sys-yellow'), orange: col('--sys-orange'), red: col('--sys-red') };
    const font = sz => `${sz}px -apple-system, "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif`;
    const fill = (c, a, r) => { g.globalAlpha = a; g.fillStyle = c; g.fillRect(r[0], r[1], r[2], r[3]); g.globalAlpha = 1; };
    const tx = (t, x, y, c, sz = 10.5) => { g.font = font(sz); g.fillStyle = c; g.textBaseline = 'middle'; g.fillText(t, x, y); };
    if (!S.data) return;
    const N = this.N, fps = S.fps || 24;

    // 刻度：每秒一格，太密就隔几秒
    const secPx = (W - 2 * PAD) / Math.max(1e-6, N / fps);
    const every = [1, 2, 5, 10, 30].find(k => k * secPx >= 40) || 60;
    g.strokeStyle = text3; g.lineWidth = 1;
    for (let sec = 0; sec * fps <= N; sec += every) {
      const px = Math.round(this.x(sec * fps)) + .5;
      g.beginPath(); g.moveTo(px, 0); g.lineTo(px, 8); g.stroke();
      tx(`${sec}s`, px + 2, 14, text3);
    }

    // 第 1 行：导出范围和分段（选中的导出框）
    const b = this.box();
    if (b) {
      const [a, z] = this.boxRange(b), [y0] = ROW.box;
      fill(text3, .25, [this.x(a), y0, this.x(z + 1) - this.x(a), 20]);
      for (const px of [this.x(a), this.x(z + 1)]) fill(text2, 1, [px - 1.5, y0 - 2, 3, 24]);
      const segs = (S.plan && !this.drag && S.plan.导出框 === b.编号) ? S.plan.段 : [];
      segs.forEach((sg, k) => {
        const r = [this.x(sg.起帧), y0 + (k % 2 ? 10 : 0), this.x(sg.止帧 + 1) - this.x(sg.起帧), 10];
        fill(k % 2 ? C.teal : C.blue, .7, r);
        g.save(); g.beginPath(); g.rect(r[0], r[1], r[2], r[3]); g.clip();
        tx(`段${sg.段}  ${Number(sg.时长).toFixed(2)}s`, r[0] + 3, r[1] + 5.5, '#fff', 9.5); g.restore();
      });
    }

    // 第 2 行：选中颜色块的关键帧
    const c = b && b.颜色块.find(x => x.编号 === S.selBlock);
    if (c) {
      const y = (ROW.keys[0] + ROW.keys[1]) / 2;
      g.globalAlpha = .4; g.strokeStyle = text2; g.beginPath(); g.moveTo(PAD, y + .5); g.lineTo(W - PAD, y + .5); g.stroke(); g.globalAlpha = 1;
      const ks = timedKeys(c);
      for (const k of ks) {
        const px = this.x(k);
        g.fillStyle = k === this.app.viewer.frame ? accent : text;
        g.beginPath(); g.moveTo(px, y - 6); g.lineTo(px + 6, y); g.lineTo(px, y + 6); g.lineTo(px - 6, y); g.closePath(); g.fill();
      }
      if (!ks.length) tx(c.手画 ? `手画 ${c.编号}` : '整段固定', 16, y - (c.手画 ? 0 : 0), text2, 11.5);
    }

    // 第 3 行：这个框已经导出过的（最近 3 次）
    if (b) {
      (S.data.导出档案 || []).filter(r => r.导出框 === b.编号).slice(-3).forEach((r, i) => r.段.forEach(sg => {
        fill(C.green, .7, [this.x(sg.起帧), ROW.done[0] + i * 6, this.x(sg.止帧 + 1) - this.x(sg.起帧), 4]);
      }));
    }

    // 第 4 行：选中补丁的各段（起点起，到下一段起点或生效范围的末尾）；底下灰带 = 用的范围，两头把手
    const p = this.patch();
    if (p) {
      const y0 = ROW.patch[0], d = this.drag;
      let [ra, rb] = this.patchSpan(p);
      const k0 = d && d.kind === 'patchShift' ? d.k : 0;
      if (d && (d.kind === 'patchA' || d.kind === 'patchB')) { ra = d.a; rb = d.b; }
      ra += k0; rb += k0;
      fill(text3, .35, [this.x(ra), y0 + 14, this.x(rb + 1) - this.x(ra), 6]);
      for (const px of [this.x(ra), this.x(rb + 1)]) fill(text2, 1, [px - 1.5, y0 - 1, 3, 22]);
      if (k0) tx(`${k0 > 0 ? '+' : ''}${k0} 帧`, this.x(ra) + 4, y0 - 6, text, 11.5);
      const starts = (p.段 || []).map(sg => (sg.起点 === null || sg.起点 === undefined) ? null : sg.起点 + k0);
      const end = rb + 1;
      starts.forEach((a, k) => {
        if (a === null) return;
        const nx = k + 1 < starts.length && starts[k + 1] !== null ? starts[k + 1] : end;
        const r = [this.x(a), y0 + (k % 2 ? 7 : 0), Math.max(2, this.x(nx) - this.x(a)), 7];
        fill(p.停用 ? text3 : (k % 2 ? C.pink : C.purple), .7, r);
        g.save(); g.beginPath(); g.rect(r[0], r[1] - 2, r[2], r[3] + 4); g.clip();
        tx(`${p.名字}${p.停用 ? '（停用）' : ''} ${k + 1}`, r[0] + 3, r[1] + 3.8, '#fff', 9.5); g.restore();
      });
    }

    // 样张：黄色小三角（当前帧橙色），旧了的灰色
    if (S.samples) {
      const y = ROW.patch[1];
      for (const f of S.samples.帧) {
        const px = this.x(f);
        g.fillStyle = !S.samples.设置没变 ? text3 : f === this.app.viewer.frame ? C.orange : C.yellow;
        g.beginPath(); g.moveTo(px, y - 7); g.lineTo(px + 5, y + 1); g.lineTo(px - 5, y + 1); g.closePath(); g.fill();
      }
    }

    // 播放头：竖线 + 顶上的把手
    const px = this.x(this.app.viewer.frame);
    g.strokeStyle = accent; g.lineWidth = 1.5; g.beginPath(); g.moveTo(px, 0); g.lineTo(px, H); g.stroke(); g.lineWidth = 1;
    g.fillStyle = accent;
    g.beginPath(); g.moveTo(px - 7, 0); g.lineTo(px + 7, 0); g.lineTo(px + 7, 9); g.lineTo(px, 16); g.lineTo(px - 7, 9); g.closePath(); g.fill();
  }
}
