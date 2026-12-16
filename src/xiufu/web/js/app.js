// 网页界面主程序：状态、和引擎同步、右栏卡片、快捷键、任务。第 1 期 = 打补丁主流程。
import { get, post, events, q, fileUrl, SOURCE, parseFps, timecode, blockRect, timedKeys, esc, baseName, dirName, sepOf, joinPath, zoomOf } from './api.js';
import { Viewer } from './viewer.js';
import { Timeline } from './timeline.js';
import { icon, fillIcons } from './icons.js';

const $ = s => document.querySelector(s);
const LS = {
  get(k, d) { try { const v = JSON.parse(localStorage.getItem('xiufu.' + k)); return v ?? d; } catch { return d; } },
  set(k, v) { localStorage.setItem('xiufu.' + k, JSON.stringify(v)); },
};
const JOB_NAMES = {
  proxy: '做播放用的代理', web: '转网页用预览', export: '导出素材', solve: '一键求解', auto: '自动求解', measure: '测量',
  preview: '出预览', samples: '渲样张', full: '出成片', qc: '审片', track: '颜色块跟踪', hand: '手画遮罩跟踪',
  region_track: '替换区跟踪', face: '找脸', face_render: '绿脸出片', upscale: '提升画质', upscale_blur_track: '模糊区跟踪',
  asset: '做素材', pack: '打包交接', align: '核对对齐',
};
const STATES = { queued: '排队', running: '在跑', done: '完成', failed: '失败', cancelled: '已取消' };
const samePath = (a, b) => String(a).replace(/\\/g, '/').toLowerCase() === String(b).replace(/\\/g, '/').toLowerCase();

class App {
  constructor() {
    this.S = {
      dir: null, data: null, st: null, rev: -1, fps: 24, fpsTxt: '24', N: 1,
      layer: 'orig', tool: 'V', selBox: null, selBlock: null, selPatch: 0,
      plan: null, planErr: null, preview: null, samples: null, jobs: {},
      showRegion: true, dimOutside: true, blockOpacity: LS.get('opacity', 0.6),
      newOrient: '竖', newColor: '红', exportMode: LS.get('exportMode', '自动'), cuts: '', overlap: true,
      bitrate: LS.get('bitrate', '80M'), recent: LS.get('recent', []), connected: false, media: {},
      mode: LS.get('mode', 'patch'), brush: LS.get('brush', 40), up: null, upErr: null, upCuts: null, upManual: null,
    };
    document.documentElement.dataset.theme = LS.get('theme', 'dark');
    fillIcons(); this.renderTheme();
    this.viewer = new Viewer(this);
    this.tl = new Timeline(this);
    this.bind();
    this.renderRecent(); this.renderRight(); this.renderLayers(); this.setTool('V'); this.renderJobs();
    this.boot();
  }

  // ---------- 启动、连接 ----------
  async boot() {
    try {
      const h = await get('/health');
      this.engineInfo = `引擎 ${h.version || ''}`;
      const js = await get('/jobs');
      for (const j of js) this.S.jobs[j.id] = j;
      this.renderJobs();
    } catch (e) { this.alert(e.message); }
    events(m => this.onEvent(m), ok => { this.S.connected = ok; this.renderEngine(); if (ok && this.S.dir) this.reload(); });
    const last = this.S.recent[0];
    if (last) this.open(last.dir, true);
  }

  renderEngine() {
    $('#engine').innerHTML = this.S.connected
      ? `<span class="dot s" style="background:var(--good)"></span><span>${esc(this.engineInfo || '引擎')} 已连接</span>`
      : '<span class="dot s" style="background:var(--bad)"></span><span class="err">后台引擎没连上，正在重连…</span>';
  }

  renderTheme() {
    const light = document.documentElement.dataset.theme === 'light';
    $('#themeBtn').innerHTML = icon(light ? 'moon' : 'sun', 15);
    $('#themeBtn').title = light ? '切换到暗色' : '切换到亮色';
  }

  // ---------- 工程 ----------
  async open(dir, quiet = false) {
    try {
      const st = await get('/project/status', { dir });
      this.viewer.pause();
      Object.assign(this.S, { dir: st.工程, st, data: null, rev: -1, selBox: null, selBlock: null, selPatch: 0, plan: null,
        preview: null, samples: null, layer: 'orig', media: {} });
      this.viewer.setSource('', 0);
      this.viewer.frame = 0;
      await this.reload();
      const d = this.S.data;
      this.S.selBox = d.导出框.length ? d.导出框[0].编号 : null;
      this.S.selPatch = Math.max(0, (d.补丁 || []).length - 1);
      this.addRecent(st.工程, d.镜号);
      await Promise.all([this.loadMedia(), this.loadPreview(), this.loadSamples(), this.refreshPlan()]);
      this.renderAll();
      this.status(`打开了 ${d.镜号}`);
    } catch (e) {
      if (!quiet) this.alert('打不开工程：' + e.message);
      else this.status('上次的工程打不开：' + e.message);
    }
  }

  async reload() {
    const S = this.S;
    if (!S.dir) return;
    const r = await get('/project/get', { dir: S.dir });
    S.data = r.value; S.rev = r.版本;
    const o = S.data.原片, f = parseFps(o.帧率);
    S.fps = f.fps; S.fpsTxt = Number.isInteger(f.fps) ? String(f.fps) : f.fps.toFixed(3); S.N = o.帧数;
    this.viewer.setMovie(o.宽, o.高, f.fps, o.帧数);
    if (!S.data.导出框.some(b => b.编号 === S.selBox)) S.selBox = S.data.导出框.length ? S.data.导出框[0].编号 : null;
    const b = this.box();
    if (!b || !b.颜色块.some(c => c.编号 === S.selBlock)) S.selBlock = null;
    if (S.selPatch >= (S.data.补丁 || []).length) S.selPatch = Math.max(0, (S.data.补丁 || []).length - 1);
    try { S.st = await get('/project/status', { dir: S.dir }); } catch { /* 状态拿不到不影响 */ }
    try { S.preview = await get('/project/preview', { dir: S.dir }); } catch { /* 预览状态拿不到不影响 */ }      // 设置一改，预览就旧了
    try { S.samples = await get('/project/samples', { dir: S.dir }); } catch { /* 同上 */ }
    await this.loadUpscale();
    this.renderAll();
    this.schedulePlan();
  }

  /** 转深度：设置、分段、深度环境（每次工程改了都重新取） */
  async loadUpscale() {
    const S = this.S;
    if (!S.dir) { S.up = null; return; }
    try { S.up = await get('/upscale/plan', { dir: S.dir }); S.upErr = null; }
    catch (e) { S.up = null; S.upErr = e.message; }
    const cs = S.up && S.up.设置.切分点;
    S.upCuts = cs && cs.length ? cs.join(', ') : (S.upManual ? (S.upCuts || '') : '');
    if (S.upManual === null || (cs && cs.length)) S.upManual = !!(cs && cs.length);
  }

  setUp(params) { return this.cmd('upscale_set', { params }); }

  addRecent(dir, shot) {
    const r = this.S.recent.filter(x => !samePath(x.dir, dir));
    r.unshift({ dir, shot });
    this.S.recent = r.slice(0, 20); LS.set('recent', this.S.recent); this.renderRecent();
  }

  async newProject() {
    const start = this.S.data ? dirName(this.S.data.原片.文件) : '';
    const f = (await this.pick('video', start))[0];
    if (f) await this.create(f);
  }

  /** 在原片旁边建「修复工程」（那里已经有别的镜头的工程，就叫「修复工程_原片名」） */
  async create(original, shot) {
    const folder = dirName(original), sep = sepOf(original), stem = baseName(original).replace(/\.[^.]+$/, '');
    for (const d of [folder + sep + '修复工程', folder + sep + '修复工程_' + stem]) {
      let other = false;
      try {
        const g = await get('/project/get', { dir: d, path: '原片.文件' });
        if (samePath(g.value, original)) { await this.open(d); return; }
        other = true;
      } catch { /* 这里还没有工程 */ }
      if (other) continue;
      try {
        await post('/project/create', { original, dir: d, source: SOURCE, ...(shot ? { shot } : {}) });
        await this.open(d);
      } catch (e) {
        if (/认不出镜号/.test(e.message)) {
          const s = prompt('文件名里认不出镜号。请填这个镜头的镜号（如 21镜）：');
          if (s && s.trim()) await this.create(original, s.trim());
        } else this.alert('新建工程失败：' + e.message);
      }
      return;
    }
    this.alert('原片旁边已经有两个别的工程了，请把原片放到单独的文件夹再新建');
  }

  async openFolder() {
    const d = (await this.pick('folder', this.S.dir ? dirName(this.S.dir) : ''))[0];
    if (d) await this.open(d);
  }

  async pick(kind, start = '') {
    this.status('请在弹出的窗口里选择…（没看到的话看看任务栏）');
    try { const r = await post('/web/pick', { kind, start }); this.status(''); return r.路径 || []; }
    catch (e) { this.alert(e.message); return []; }
  }

  async reveal(path, open = false) {
    try { await post('/web/reveal', { path, open }); } catch (e) { this.alert(e.message); }
  }

  // ---------- 命令、任务 ----------
  async cmd(name, args = {}) {
    const S = this.S;
    if (!S.dir) return null;
    try {
      const r = await post('/cmd', { dir: S.dir, cmd: name, args, source: SOURCE, base_rev: S.rev });
      await this.reload();
      return r;
    } catch (e) {
      if (e.status === 409) { await this.reload(); this.status('工程刚被别人改过，已刷新，请再做一次'); }
      else { this.alert(e.message); await this.reload().catch(() => {}); }
      return null;
    }
  }

  async job(type, args = {}) {
    if (!this.S.dir) return null;
    try {
      const j = await post('/job', { dir: this.S.dir, type, source: SOURCE, args });
      this.S.jobs[j.id] = j; this.renderJobs(); if (this.S.mode === 'depth' && /^upscale/.test(type)) this.renderRight();
      return j;
    } catch (e) { this.alert(`${JOB_NAMES[type] || type}：${e.message}`); return null; }
  }

  running(type, dir = this.S.dir) {
    return Object.values(this.S.jobs).some(j => j.type === type && samePath(j.dir, dir) && (j.state === 'queued' || j.state === 'running'));
  }

  onEvent(m) {
    const S = this.S;
    if (m.source && m.source !== SOURCE) {
      const act = m.cmd || (m.job_type && JOB_NAMES[m.job_type]) || m.action || '调用中';
      $('#agent').innerHTML = `<span class="okc" style="display:inline-flex;gap:4px;align-items:center">${icon('bolt', 11)}正在使用：${esc(m.source)}（${esc(act)}）</span>`;
      clearTimeout(this.agentT); this.agentT = setTimeout(() => { $('#agent').innerHTML = ''; }, 15000);
    }
    if (m.type === 'project') {
      if (S.dir && samePath(m.dir, S.dir) && m.rev > S.rev) {
        this.reload().then(() => { if (m.source && m.source !== SOURCE) this.status(`${m.source} 改了工程（${m.cmd || ''}），已刷新`); });
      }
    } else if (m.type === 'progress') {
      const j = S.jobs[m.id];
      if (j) {
        j.progress = { done: m.done, total: m.total }; this.renderJobs();
        const ub = (j.type === 'upscale' || j.type === 'upscale_blur_track') && $('#upBar');
        if (ub && m.total) { const pc = Math.round(100 * m.done / m.total); ub.style.width = pc + '%'; $('#upPct').textContent = pc + '%'; }
      }
    } else if (m.type === 'job') {
      const prev = S.jobs[m.id];
      S.jobs[m.id] = { ...prev, ...m, type: m.job_type || m.type };
      this.renderJobs();
      if (prev && prev.state === m.state) return;
      if (S.mode === 'depth' && /^upscale/.test(S.jobs[m.id].type || '')) this.renderRight();
      if (S.dir && samePath(m.dir, S.dir)) this.jobFinished(S.jobs[m.id]);
    } else if (m.type === 'preview') {
      if (S.dir && samePath(m.dir, S.dir)) this.loadPreview();
    }
  }

  async jobFinished(j) {
    const S = this.S, what = JOB_NAMES[j.type] || j.type;
    if (j.state === 'failed') { this.alert(`${what}失败：${j.error || ''}`); if (j.type === 'proxy' || j.type === 'web') this.viewer.msg(`${what}失败`); return; }
    if (j.state !== 'done') return;
    const r = j.result || {};
    if (j.type === 'proxy') await this.loadMedia();
    else if (j.type === 'web') { if (S.layer === 'preview') await this.setLayer('preview'); }
    else if (j.type === 'upscale') { await this.reload(); this.status('转深度完成：' + ((r.文件 || [])[0] ? baseName(r.文件[0]) : '') + '，记得打开验收图看一遍'); }
    else if (j.type === 'upscale_blur_track') { await this.reload(); this.status('手涂模糊区跟踪好了'); }
    else if (j.type === 'export') { this.status('导出完成：' + (r.段 || r.文件 || []).length + ' 段'); await this.reload(); }
    else if (j.type === 'solve') {
      const a = r.应用 || {};
      this.status(`求解完成：${a.对齐方式 || ''}${a.接缝可见度 !== undefined ? `，接缝可见度 ${Number(a.接缝可见度).toFixed(2)}` : ''}`);
      if (j.source === SOURCE) { this.status('求解完成，接着出预览…'); this.job('preview'); }
    } else if (j.type === 'preview') {
      await this.loadPreview();
      if (S.layer === 'preview') await this.setLayer('preview'); else this.status('预览好了：点「看预览」整段播一遍');
    } else if (j.type === 'samples') {
      await this.loadSamples();
      const fs = S.samples ? S.samples.帧 : [];
      if (fs.length) {
        await this.setLayer('sample');
        if (!fs.includes(this.viewer.frame)) this.viewer.seek(fs.reduce((a, b) => Math.abs(b - this.viewer.frame) < Math.abs(a - this.viewer.frame) ? b : a));
        this.status(`样张好了：${fs.length} 帧（, . 跳上一张 / 下一张）`);
      }
    } else if (j.type === 'full') {
      this.status('成片已出：' + baseName(r.out || ''));
      await this.reload();
    } else this.status(`${what}完成`);
  }

  // ---------- 片源：代理、预览、样张 ----------
  async loadMedia() {
    const S = this.S;
    if (!S.dir) return;
    try {
      const r = await get('/web/media', { dir: S.dir, what: '代理' });
      S.media.代理 = r;
      if (r.状态 === '有') {
        if (S.layer !== 'preview') this.viewer.setSource(q(fileUrl(S.dir, r.文件), { v: r.时间 }), r.宽);
        this.viewer.msg('');
      } else {
        this.viewer.setSource('', 0);
        if (!this.running('proxy')) await this.job('proxy', { web: true });
        this.viewer.msg(r.状态 === '过期' ? '原片或音频改过，正在重做播放用的代理…' : '第一次打开：正在做播放用的代理（每一帧都能直接跳），做好自动播放…');
      }
    } catch (e) { this.viewer.msg('代理：' + e.message); }
    this.setBadge();
  }

  async loadPreview() {
    if (!this.S.dir) return;
    try { this.S.preview = await get('/project/preview', { dir: this.S.dir }); } catch { this.S.preview = null; }
    if (this.S.layer === 'preview' && !(this.S.preview && this.S.preview.预览 && this.S.preview.预览.存在)) await this.setLayer('orig');
    this.renderLayers(); this.renderRight();
  }

  async loadSamples() {
    if (!this.S.dir) return;
    try { this.S.samples = await get('/project/samples', { dir: this.S.dir }); } catch { this.S.samples = null; }
    if ((this.S.layer === 'sample' || this.S.layer === 'diff') && !this.S.samples) await this.setLayer('orig');
    this.renderLayers(); this.tl.draw(); this.viewer.refreshLayers();
  }

  async setLayer(l) {
    const S = this.S;
    if (l === 'preview') {
      const pv = S.preview && S.preview.预览;
      if (!pv || !pv.存在) { this.toast('还没出预览'); return; }
      const r = await get('/web/media', { dir: S.dir, what: '预览' }).catch(e => ({ 状态: '错', 问题: e.message }));
      S.layer = 'preview';
      if (r.状态 === '有') { this.viewer.setSource(q(fileUrl(S.dir, r.文件), { v: (r.源 || []).join('_') }), r.宽); }
      else {
        this.viewer.setSource('', 0);
        if (!this.running('web')) await this.job('web', { what: '预览' });
        this.viewer.msg('正在把预览转成网页能播的格式…');
      }
    } else {
      const was = S.layer;
      S.layer = l;
      if (was === 'preview') await this.loadMedia();
    }
    this.renderLayers(); this.setBadge(); this.viewer.refreshLayers(); this.viewer.draw();
  }

  setBadge(t) {
    const S = this.S;
    let s = t, cls = '';
    if (!s) {
      if (S.layer === 'preview') s = S.preview && S.preview.预览 && !S.preview.预览.设置没变 ? '预览（旧了）' : '预览';
      else if (S.layer === 'sample' || S.layer === 'diff') {
        s = S.samples && S.samples.帧.includes(this.viewer.frame) ? (S.layer === 'sample' ? '成片样张' : '差分') + (S.samples.设置没变 ? '' : '（旧了）') : '这帧没样张';
      } else s = this.viewer.proxyW && this.viewer.proxyW < this.viewer.W ? '代理（缩小过）' : '代理';
    }
    if (!S.data) s = '';
    else if (!cls) cls = /旧了|代理/.test(s) ? 'warn' : /没样张/.test(s) ? 'mute' : '';
    const el = $('#srcBadge'); el.textContent = s; el.className = 'pill ' + cls;
  }

  // ---------- 导出分段 ----------
  exportQuery() {
    const S = this.S;
    if (S.exportMode === '整条') return { platform: 'H3', max_sec: 0 };
    if (S.exportMode === '手动') {
      const c = S.cuts.trim();
      return c ? { platform: S.overlap ? 'Flow' : 'H3', cuts: c } : { platform: 'H3', max_sec: 0 };
    }
    return { platform: 'Flow' };
  }

  schedulePlan() { clearTimeout(this.planT); this.planT = setTimeout(() => this.refreshPlan().then(() => { this.renderRight(); this.tl.draw(); }), 150); }

  async refreshPlan() {
    const S = this.S, b = this.box();
    if (!b) { S.plan = null; S.planErr = null; return; }
    try { S.plan = await get('/export/plan', { dir: S.dir, box: b.编号, ...this.exportQuery() }); S.planErr = null; }
    catch (e) { S.plan = null; S.planErr = e.message; }
  }

  async exportNow() {
    const S = this.S, b = this.box();
    if (!b) return;
    if (S.exportMode === '手动' && !S.cuts.trim()) { this.toast('先填切分时间点（如 6 或 6, 14），或换成「自动」「整条」'); return; }
    const j = await this.job('export', { box: b.编号, bitrate: S.bitrate, ...this.exportQuery() });
    if (j) this.status('导出已开始');
  }

  // ---------- 补丁 ----------
  async importPatches() {
    if (!this.S.dir) { this.toast('先打开或新建一个工程'); return; }
    const fs = (await this.pick('patches', this.S.dir)).sort((a, b) => a.localeCompare(b, 'zh', { numeric: true }));
    if (!fs.length) return;
    const r = await this.cmd('patch_import', { files: fs });
    if (!r || r.补丁 === undefined) return;
    this.S.selPatch = r.补丁;
    this.status(`已导入 ${fs.length} 个文件，求解中…`);
    this.renderRight();
    await this.job('solve', { patch: r.补丁 });
  }

  // ---------- 选择 ----------
  box() { const S = this.S; return S.data && S.data.导出框.find(b => b.编号 === S.selBox); }
  block() { const b = this.box(); return b && b.颜色块.find(c => c.编号 === this.S.selBlock); }
  selectBox(id) { this.S.selBox = id; this.S.selBlock = null; this.renderRight(); this.viewer.draw(); this.tl.draw(); this.schedulePlan(); }
  selectBlock(id) { this.S.selBlock = id; this.renderRight(); this.viewer.draw(); this.tl.draw(); }
  setTool(t) {
    this.S.tool = t;
    document.querySelectorAll('#tools button').forEach(b => b.classList.toggle('on', b.dataset.tool === t));
    this.viewer.draw();
    this.renderRight();
  }

  // ---------- 帧 ----------
  onFrame(n) {
    const S = this.S;
    $('#tc').textContent = S.data ? timecode(n, S.fps, S.data.原片.时间码) : '';
    $('#tcSub').textContent = S.data ? `第 ${n} 帧 / ${S.N}` : '';
    this.tl.draw(); this.viewer.draw();
    const c = this.block(), kd = $('#keyDel');
    if (kd) kd.disabled = !(c && timedKeys(c).includes(n));
    const ch = $('#cutHere');
    if (ch) ch.textContent = `＋当前 ${(n / S.fps).toFixed(2)} 秒`;
    if (S.layer === 'sample' || S.layer === 'diff') this.setBadge();
  }
  onPlayState(p) { $('#playBtn').innerHTML = icon(p ? 'pause' : 'play'); if (!p) this.setBadge(); }
  onZoom(s) { $('#zoomBtn').textContent = this.S.data ? `${Math.round(s * 100)}%` : '100%'; }

  jumpKey(dir) {
    const c = this.block();
    if (!c) return;
    const ks = timedKeys(c), n = this.viewer.frame;
    const t = dir > 0 ? ks.find(k => k > n) : ks.slice().reverse().find(k => k < n);
    if (t !== undefined) this.viewer.seek(t);
  }
  jumpSample(dir) {
    const fs = this.S.samples ? this.S.samples.帧 : [], n = this.viewer.frame;
    const t = dir > 0 ? fs.find(k => k > n) : fs.slice().reverse().find(k => k < n);
    if (t !== undefined) { this.viewer.pause(); this.viewer.seek(t); }
  }

  // ---------- 画界面 ----------
  renderAll() { this.renderRight(); this.renderLayers(); this.renderRecent(); this.renderUndo(); this.tl.draw(); this.viewer.draw(); this.onFrame(this.viewer.frame); this.setBadge(); }

  renderUndo() {
    const u = this.S.data && this.S.data.撤销;
    $('#undoBtn').disabled = !this.S.data || !!(u && !(u.可撤销 || []).length);
    $('#redoBtn').disabled = !this.S.data || !!(u && !(u.可重做 || []).length);
  }

  renderRecent() {
    const S = this.S;
    $('#recent').innerHTML = S.recent.length ? S.recent.map((r, i) => {
      const sub = baseName(dirName(r.dir)) + ' / ' + baseName(r.dir);
      return `<div class="recent ${S.dir && samePath(r.dir, S.dir) ? 'sel' : ''}" data-act="openRecent" data-i="${i}" title="${esc(r.dir)}">
        <span class="bar"></span><div style="min-width:0;flex:1"><div class="nm">${esc(r.shot || baseName(dirName(r.dir)))}</div><div class="sub">${esc(sub)}</div></div>
        <button class="ib x" data-act="forget" data-i="${i}" title="从列表移除（不删磁盘上的工程）">${icon('close', 12)}</button></div>`;
    }).join('') : '<div class="hint" style="padding:4px 8px">还没有工程：点上面的 ＋ 选原片</div>';
  }

  renderJobs() {
    const js = Object.values(this.S.jobs).sort((a, b) => String(b.created || '').localeCompare(String(a.created || '')));
    const live = js.filter(j => j.state === 'queued' || j.state === 'running');
    const recent = js.filter(j => !(j.state === 'queued' || j.state === 'running')).slice(0, 3);
    const all = [...live, ...recent];
    $('#jobsWrap').hidden = !all.length;
    $('#jobs').innerHTML = all.map(j => {
      const p = j.progress && j.progress.total ? Math.round(100 * j.progress.done / j.progress.total) : null;
      const mine = this.S.dir && samePath(j.dir, this.S.dir), on = live.includes(j);
      const st = j.state === 'running' && p !== null ? `${p}%` : (STATES[j.state] || j.state) + (j.queue_position > 1 ? `（第 ${j.queue_position} 个）` : '');
      return `<div class="job"><div class="top"><span class="nm">${esc(JOB_NAMES[j.type] || j.type)}</span><span class="grow"></span>
        <span class="pct ${j.state === 'failed' ? 'err' : j.state === 'done' ? 'okc' : ''}">${esc(st)}</span>
        ${on ? `<button class="ib" data-act="cancel" data-id="${esc(j.id)}" title="取消">${icon('close', 11)}</button>` : ''}</div>
        ${mine ? '' : `<div class="sub">${esc(baseName(dirName(j.dir || '')))}</div>`}
        ${j.source && j.source !== SOURCE ? `<div class="sub">${esc(j.source)} 发起</div>` : ''}
        ${on ? `<div class="bar6" style="margin-top:3px"><i style="width:${p || 0}%"></i></div>` : ''}</div>`;
    }).join('');
  }

  renderLayers() {
    const S = this.S, pv = S.preview && S.preview.预览 && S.preview.预览.存在, sm = !!S.samples;
    const ls = [['orig', '原片', true], ['preview', '预览', pv], ['sample', '成片样张', sm], ['diff', '差分', sm]].filter(l => l[2]);
    $('#layers').innerHTML = ls.length > 1 ? ls.map(([k, t]) => `<button class="${S.layer === k ? 'on' : ''}" data-layer="${k}">${t}</button>`).join('') : '';
    $('#layerCtl').hidden = !S.data;
    $('#regionBtn').hidden = !(S.data && (S.data.补丁 || []).length);
  }

  /** 右栏的一张卡片：图标 + 标题 + 右上角操作；点标题收起 / 展开（记住） */
  card(key, ic, title, body, trailing = '') {
    const folded = !!LS.get('folded', {})[key];
    return `<div class="card${folded ? ' folded' : ''}"><div class="card-h">
      <div class="card-t" data-act="fold" data-v="${key}" title="${folded ? '展开' : '收起'}">${icon(ic, 15)}<span class="tt">${title}</span>${icon('chevron', 10).replace('class="ic"', 'class="ic chev"')}</div>
      ${trailing}</div><div class="card-b">${body}</div></div>`;
  }

  renderRight() {
    const S = this.S, el = $('#right');
    if (!S.data) {
      el.innerHTML = `<div class="empty">${icon('film', 30)}<div>没有打开工程</div>
        <div class="hint">点左上的 ＋ 选原片：软件在原片旁边建「修复工程」文件夹。<br>已经有工程的，点文件夹图标选那个工程文件夹。</div></div>`;
      return;
    }
    const keep = el.scrollTop;
    const modeSeg = `<div class="seg" style="display:flex;margin:0 0 12px">${[['patch', 'bandage', '打补丁'], ['depth', 'cube', '转深度']].map(([k, ic, t]) =>
      `<button class="${S.mode === k ? 'on' : ''}" data-act="mode" data-v="${k}">${icon(ic, 13)}${t}</button>`).join('')}</div>`;
    el.innerHTML = this.cardShot() + modeSeg + (S.mode === 'depth' ? this.cardDepth()
      : [this.cardBoxes(), this.cardBlocks(), this.cardExport(), this.cardPatches(), this.cardOutput()].join(''));
    el.scrollTop = keep;
    this.onFrame(this.viewer.frame);
  }

  cardShot() {
    const S = this.S, d = S.data, o = d.原片, st = S.st || {};
    const lack = st.还差 || [];
    return this.card('shot', 'film', esc(d.镜号), `
      <div class="fname" title="${esc(o.文件)}">${esc(baseName(o.文件))}</div>
      <div class="facts"><span>${o.宽}×${o.高}</span><span>${S.fpsTxt} fps</span><span>${o.帧数} 帧</span></div>
      <div class="hint">${o.时间码 ? `TC ${esc(o.时间码)} · ` : ''}声音：${d.音频 ? esc(baseName(d.音频)) : '原片自带'}</div>
      ${lack.length ? `<ul class="warns">${lack.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}`,
      `<button class="ib" data-act="revealDir" title="在资源管理器 / 访达里打开工程文件夹">${icon('folder')}</button>`);
  }

  cardBoxes() {
    const S = this.S, bs = S.data.导出框, b = this.box();
    const seg = `<span class="seg">${[['竖', '竖 9:16'], ['横', '横 16:9']].map(([o, t]) => `<button class="${S.newOrient === o ? 'on' : ''}" data-act="newOrient" data-v="${o}" title="新画的框用${t}">${o}</button>`).join('')}</span>`;
    return this.card('boxes', 'box', '导出框', `
      ${bs.length ? `<div class="list">${bs.map(x => `<div class="tile ${x.编号 === S.selBox ? 'sel' : ''}" data-act="selBox" data-id="${x.编号}">
        <span>${esc(x.名字)} · ${x.方向}</span><span class="grow"></span><span class="meta">放大 ×${zoomOf(x).toFixed(2)}${x.颜色块.length ? ' · ' + x.颜色块.length + ' 块' : ''}</span></div>`).join('')}</div>` : ''}
      ${b ? `<div class="row">x <input type="number" id="bx" value="${b.框[0]}"> y <input type="number" id="by" value="${b.框[1]}">
          宽 <input type="number" id="bw" value="${b.框[2]}"> <button data-act="boxApply">对齐</button></div>
        <div class="row"><button data-act="boxOrient">换${b.方向 === '竖' ? '横' : '竖'}版</button>
          <button data-act="boxWhole" ${b.入点 === null && b.出点 === null ? 'disabled' : ''} title="入点出点清掉，整条导出">整条</button>
          <span class="hint">入点 ${b.入点 ?? '开头'} · 出点 ${b.出点 ?? '结尾'}</span><span class="grow"></span>
          <button class="danger" data-act="boxRemove">删除</button></div>
        <div class="hint">I / O 把入点、出点设到当前帧；时间轴第一行拖两头也行。</div>`
        : `<div class="hint">按 B（或右上「画框」）在画面上拖出导出框，比例按竖 9:16 / 横 16:9 锁定。</div>`}`,
      seg + `<button class="tog ${S.tool === 'B' ? 'on' : ''}" data-act="tool" data-v="B" title="在画面上拖出导出框（B）">画框<span class="kb">B</span></button>`);
  }

  cardBlocks() {
    const S = this.S, b = this.box();
    if (!b) return '';
    const c = this.block();
    const rgb = k => (k === '红' ? '#f00' : k === '黑' ? '#000' : '#0f0');
    const sw = (k, on) => `<button class="${on ? 'on' : ''}" data-act="${c ? 'blockColor' : 'newColor'}" data-v="${k}"><span class="swatch" style="background:${rgb(k)}"></span>${k}</button>`;
    const kind = x => x.手画 ? '手画遮罩' : (x.人脸 !== undefined && x.人脸 !== null && x.人脸 !== false) ? '人脸涂绿' : timedKeys(x).length ? `${timedKeys(x).length} 个关键帧` : '整段固定';
    const editable = c && !c.手画 && !(c.人脸 !== undefined && c.人脸 !== null && c.人脸 !== false) && !(c.遮罩 && (c.遮罩.引用 || []).length);
    return this.card('blocks', 'palette', '颜色块', `
      ${b.颜色块.length ? `<div class="list">${b.颜色块.map(x => `<div class="tile ${x.编号 === S.selBlock ? 'sel' : ''}" data-act="selBlock" data-id="${x.编号}">
        <span class="swatch" style="background:${rgb(x.颜色)}"></span><span>#${x.编号}</span>
        <span class="grow"></span><span class="meta">${kind(x)}</span></div>`).join('')}</div>` : '<div class="hint">这个框里还没有颜色块</div>'}
      <div class="row"><span class="hint">${c ? '这块的颜色' : '新块的颜色'}</span><span class="seg">${['红', '黑', '绿'].map(k => sw(k, c ? c.颜色 === k : S.newColor === k)).join('')}</span></div>
      ${c ? (editable ? `<div class="row"><button data-act="keySet" title="Shift+K">打关键帧</button>
          <button id="keyDel" data-act="keyRemove">删这帧关键帧</button>
          <button data-act="blockFix" ${timedKeys(c).length ? '' : 'disabled'} title="去掉关键帧，整段固定在现在的位置">整段固定</button>
          <span class="grow"></span><button class="danger" data-act="blockRemove">删除</button></div>
          <div class="hint">拖动、拉边改位置：没关键帧的块整段跟着改；有关键帧的在当前帧打关键帧。[ ] 跳上 / 下一个关键帧。</div>`
        : `<div class="row"><span class="hint">${kind(c)}的颜色块在第 2 期的网页界面里编辑（现在可在 Mac 程序里改，或让 Claude 改）。</span><span class="grow"></span><button class="danger" data-act="blockRemove">删除</button></div>`)
        : '<div class="hint">按 C 在选中的导出框里拖出颜色块；颜色在上面选。</div>'}
      <div class="row"><span class="hint">显示浓度</span><input type="range" min="0.1" max="1" step="0.05" value="${S.blockOpacity}" data-chg="opacity" style="flex:1"></div>`,
      `<button class="tog ${S.tool === 'C' ? 'on' : ''}" data-act="tool" data-v="C" title="在导出框里拖出颜色块（C）">画块<span class="kb">C</span></button>`);
  }

  cardExport() {
    const S = this.S, b = this.box();
    if (!b) return '';
    const modes = [['自动', '自动 ≤8 秒'], ['整条', '整条'], ['手动', '手动切']];
    const desc = { 自动: '按 Flow 规格自动切：每段不超过 8 秒，段间留 2 秒重叠。', 整条: '一整条导出（H3 等能生成长段的平台）。', 手动: '在填的秒数处切开。' }[S.exportMode];
    const p = S.plan;
    const recs = (S.data.导出档案 || []).filter(r => r.导出框 === b.编号).slice(-2).reverse();
    return this.card('export', 'upload', '导出生成素材', `
      <div class="seg" style="display:flex">${modes.map(([k, t]) => `<button class="${S.exportMode === k ? 'on' : ''}" data-act="exportMode" data-v="${k}">${t}</button>`).join('')}</div>
      ${S.exportMode === '手动' ? `<div class="row"><input id="cuts" data-chg="cuts" placeholder="切分秒数，如 6, 14" value="${esc(S.cuts)}" style="flex:1">
        <button id="cutHere" data-act="cutHere">＋当前</button></div>
        <label class="chk"><input type="checkbox" data-chg="overlap" ${S.overlap ? 'checked' : ''}> 段间留 2 秒重叠（Flow）</label>` : ''}
      <div class="hint">${desc}</div>
      ${S.planErr ? `<div class="err small">${esc(S.planErr)}</div>` : p ? `<div class="hint">${esc(p.平台)}${p.规格 ? ' · ' + esc(p.规格) : ''} · 放大 ×${Number(p.放大倍数).toFixed(2)}</div>
        <div class="segs">${p.段.map(sg => `<div><span>第 ${sg.段} 段</span><span class="mono">${sg.起帧}–${sg.止帧}</span><span>${sg.时长.toFixed(2)} 秒</span>${sg.平台时长 ? `<span class="muted">平台按 ${sg.平台时长} 秒</span>` : ''}</div>`).join('')}</div>
        ${p.警告 && p.警告.length ? `<ul class="warns">${p.警告.map(w => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}` : ''}
      <div class="row"><span class="hint">码率</span><input id="bitrate" data-chg="bitrate" value="${esc(S.bitrate)}" style="width:64px">
        <span class="grow"></span><button class="primary" data-act="export" ${this.running('export') ? 'disabled' : ''}>导出素材</button></div>
      ${recs.map(r => `<div><div class="hint">已导出 · ${esc(r.平台)} · ${esc(r.时间)}</div>
        ${r.段.map(sg => `<div class="file-row"><span class="fn" title="${esc(sg.文件)}">${esc(baseName(sg.文件))}</span>
          <button class="ib" data-act="revealRel" data-p="${esc(sg.文件)}" title="在资源管理器 / 访达里显示">${icon('search', 13)}</button></div>`).join('')}</div>`).join('')}`);
  }

  cardPatches() {
    const S = this.S, ps = S.data.补丁 || [], p = ps[S.selPatch];
    const a = (p && p.自动) || {};
    const num = (v, k = 2) => (v === null || v === undefined ? '—' : Number(v).toFixed(k));
    const smooth = p && ((p.衔接 && p.衔接.方式) || '慢衔接') === '慢衔接';
    return this.card('patches', 'bandage', '补丁', `
      ${ps.length ? `<div class="list">${ps.map((x, i) => `<div class="tile ${i === S.selPatch ? 'sel' : ''}" data-act="selPatch" data-i="${i}">
        <span>${esc(x.名字)}</span><span class="grow"></span><span class="meta">${(x.段 || []).length} 段${x.停用 ? ' · 停用' : ''}</span></div>`).join('')}</div>`
        : '<div class="hint">生成平台做好的补丁拿回来后点「导入补丁…」：软件自动改名、认出是哪次导出的、求解，接着出预览。</div>'}
      ${p ? `<div class="kv">
          <b>对齐</b><span>${esc(a.对齐方式 || (this.running('solve') ? '求解中…' : '还没求解'))}</span>
          <b>接缝可见度</b><span>${num(a.接缝可见度)}${a.最差一段 !== undefined ? `（最差一段 ${num(a.最差一段)}）` : ''}</span>
          <b>调色</b><span>${esc(a.调色说明 || a.调色 || '—')}</span>
          <b>清晰度</b><span>${a.清晰度 && a.清晰度.比 !== undefined ? `补丁/原片 ${num(a.清晰度.比)}` : '—'}</span>
          ${a.顺带换掉别人 ? `<b>顺带换掉别人</b><span class="warn">${num(a.顺带换掉别人)}</span>` : ''}
          ${p.范围 ? `<b>只用</b><span>第 ${p.范围[0]}–${p.范围[1]} 帧 <button data-act="patchWhole">整段都用</button></span>` : ''}</div>
        ${(a.测量警告 || []).length ? `<ul class="warns">${a.测量警告.map(w => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
        ${(p.段 || []).length > 1 ? `<div class="row"><span class="hint">多段衔接</span><span class="seg">
          <button class="${smooth ? 'on' : ''}" data-act="join" data-v="慢衔接">光流平滑</button>
          <button class="${smooth ? '' : 'on'}" data-act="join" data-v="叠化">交叉叠化</button></span></div>` : ''}
        <div class="row"><button data-act="solve" ${this.running('solve') ? 'disabled' : ''}>重新求解</button>
          <button data-act="patchToggle">${p.停用 ? '启用' : '停用'}</button>
          ${a.证据图 ? `<button data-act="openRel" data-p="${esc(a.证据图)}">证据图</button>` : ''}</div>
        <div class="hint">替换区（紫框）由求解自动定；时间轴第四行拖两头只用一段，拖中间整体挪。</div>` : ''}`,
      `<button class="primary" data-act="importPatches" title="选生成回来的补丁（Flow 多段一起选）">导入补丁…</button>`);
  }

  cardOutput() {
    const S = this.S, info = S.preview || {}, pv = info.预览, rv = info.审核;
    const fresh = pv && pv.存在 && pv.设置没变, reviewed = rv && rv.设置没变;
    const vers = (S.data.成片 || []).slice().reverse().slice(0, 4);
    const sm = S.samples;
    const stTxt = !pv || !pv.存在 ? '还没出预览' : fresh ? (reviewed ? '预览是最新的，已看过' : '预览是最新的，还没看') : '预览旧了：设置改过，重出一条';
    const stCol = !pv || !pv.存在 ? 'var(--text3)' : fresh ? (reviewed ? 'var(--good)' : 'var(--text2)') : 'var(--warn)';
    return this.card('output', 'playRect', '预览和出片', `
      <div class="row state"><span class="dot" style="background:${stCol}"></span><span style="color:${stCol === 'var(--text2)' ? 'var(--text)' : stCol}">${stTxt}</span></div>
      <div class="row"><button data-act="preview" ${this.running('preview') ? 'disabled' : ''}>${pv && pv.存在 ? '重出预览' : '出预览'}</button>
        <button data-act="viewPreview" ${pv && pv.存在 ? '' : 'disabled'}>看预览</button>
        <button data-act="reviewed" ${fresh && !reviewed ? '' : 'disabled'} title="整段看过了、没问题，记下来">看过了，没问题</button></div>
      <div class="row"><button data-act="samples" ${this.running('samples') ? 'disabled' : ''} title="开头、四分点、结尾和当前帧">渲样张</button>
        <span class="hint">${sm ? `${sm.帧.length} 帧${sm.设置没变 ? '' : '（旧了）'} · , . 跳上 / 下一张` : ''}</span></div>
      <div class="row"><button class="primary big" data-act="full" ${this.running('full') ? 'disabled' : ''}>出成片（H.265 10 位）</button>
        ${pv && !reviewed ? '<span class="small warn">还没确认看过预览</span>' : ''}</div>
      ${vers.map(v => `<div class="file-row"><span class="fn" title="${esc(v.文件)}">V${v.V} · ${esc(baseName(v.文件))}<span class="muted"> ${esc(v.时间 || '')}</span></span>
        <button class="ib" data-act="openRel" data-p="${esc(v.文件)}" title="播放">${icon('play', 12)}</button>
        <button class="ib" data-act="revealRel" data-p="${esc(v.文件)}" title="在资源管理器 / 访达里显示">${icon('search', 13)}</button></div>`).join('')}`);
  }

  cardDepth() {
    const S = this.S, d = S.data, p = S.up, set = p ? p.设置 : {}, der = p ? p.派生 : {};
    const route = set.路线 || '人头模糊', lvl = set.模糊档 ?? 7, auto = set.自动找脸 !== false;
    const env = p && p.深度环境, envOk = env && env.可用;
    const masks = (d.素材 || []).filter(a => (a.种类 || '遮罩') === '遮罩' && (a.画面 || '原片') === '原片');
    const headRef = (set.人头 || {}).整头 || '';
    const strokes = (set.模糊笔画 || []).length;
    const outName = route === '人头模糊' ? '深度模糊' : route === '原片' ? '原片直切' : '深度视频';
    const job = Object.values(S.jobs).find(j => j.type === 'upscale' && samePath(j.dir, S.dir) && (j.state === 'queued' || j.state === 'running'));
    const pg = job && job.progress && job.progress.total ? Math.round(100 * job.progress.done / job.progress.total) : 0;
    const recs = (d.提升画质记录 || []).slice().reverse().slice(0, 4);
    const rel = Math.max(0, (this.viewer.frame - (der.入点 || 0)) / (S.fps || 24));
    return this.card('depth', 'cube', '转深度 · 深度模糊', `
      ${p ? `<div class="row"><span class="dot" style="background:${envOk ? 'var(--good)' : 'var(--warn)'}"></span>
        <span class="small" style="color:${envOk ? 'var(--text2)' : 'var(--warn)'}">${envOk ? 'Depth-Anything-V2-Small（Apache-2.0）已就绪' : esc(env.问题 || '深度环境还没装')}</span></div>
        ${!envOk && route !== '原片' ? `<div class="hint">Windows：重新双击「安装.bat」会装上显卡环境（转深度和 SAM 2 共用）；Mac：在终端运行 xiufu depth setup。装好后点右上「重新检查」。</div>` : ''}`
        : S.upErr ? `<div class="err small">${esc(S.upErr)}</div>` : '<div class="hint">正在读设置…</div>'}
      <div class="hint">路线</div>
      <div class="seg" style="display:flex">${[['人头模糊', '人头模糊+深度'], ['全帧深度', '全帧深度'], ['原片', '原片直切']].map(([k, t]) =>
        `<button class="${route === k ? 'on' : ''}" data-act="upRoute" data-v="${k}" title="${k === '人头模糊' ? '人头保留原片、做模糊，其余转深度（文件名结尾「深度模糊」）' : k === '全帧深度' ? '整幅转深度（有闭眼、犯困等不好的表情时用；结尾「深度视频」）' : '不转深度，直接切原片'}">${t}</button>`).join('')}</div>
      ${route === '人头模糊' ? `
        <div class="row"><span class="hint">模糊档</span><input type="range" min="0" max="10" step="0.5" value="${lvl}" data-chg="upLevel" style="flex:1">
          <span class="mono small" style="width:28px;text-align:right">${lvl}</span></div>
        ${der.档位说明 ? `<div class="hint">${esc(der.档位说明)}（档 7 就是「模糊7」）</div>` : ''}
        <label class="chk"><input type="checkbox" data-chg="upAuto" ${auto ? 'checked' : ''}> 自动找人头加模糊</label>
        ${strokes ? `<div class="row"><span class="hint">手涂模糊区 ${strokes} 笔 · ${der.模糊已跟踪 ? '已跟踪' : '没跟踪'}</span><span class="grow"></span>
          <button data-act="upBlurTrack" ${this.running('upscale_blur_track') ? 'disabled' : ''}>${der.模糊已跟踪 ? '重新跟踪' : '跟踪手涂区'}</button>
          <button data-act="upStrokeClear">清空</button></div>` : ''}
        <div class="hint">手涂模糊区：涂过的地方不转深度、保留原片只加模糊（比如手、道具、头发边）</div>
        <div class="row"><button class="tog ${S.tool === 'P' ? 'on' : ''}" data-act="upBrush" title="笔刷（P）；按住 Shift 涂 = 擦掉">笔刷 <span class="kb">P</span></button>
          <input type="range" min="8" max="300" step="1" value="${S.brush}" data-chg="brush" style="flex:1">
          <span id="brushPx" class="mono small" style="width:46px;text-align:right">${S.brush} px</span></div>
        ${S.tool === 'P' ? '<div class="hint">在画面上按住拖动涂；按住 Shift 拖 = 擦掉。涂完点「跟踪手涂区」让它逐帧跟着动。Esc 退出笔刷。</div>' : ''}
        ${masks.length ? `<div class="row"><span class="hint">叠加跟踪遮罩</span><select data-chg="upHead" style="flex:1">
          <option value="" ${headRef ? '' : 'selected'}>不叠加</option>
          ${masks.map(a => { const r = (a.对象 && a.对象.length) ? `${a.名字}#${a.对象[0]}` : a.名字; return `<option value="${esc(r)}" ${r === headRef ? 'selected' : ''}>${esc(r)}</option>`; }).join('')}
          </select></div>` : ''}` : ''}
      <div class="hint">处理范围</div>
      <div class="row"><span class="small">第 ${der.入点 ?? 0}–${der.出点 ?? S.N - 1} 帧</span><span class="grow"></span>
        <button data-act="upIn" title="入点设到当前帧">入点</button><button data-act="upOut" title="出点设到当前帧">出点</button>
        <button data-act="upWhole" ${set.范围 ? '' : 'disabled'}>整条</button></div>
      <div class="hint">分段方式</div>
      <div class="seg" style="display:flex">${[['整条', false], ['手动分段时间', true]].map(([t, m]) => `<button class="${!!S.upManual === m ? 'on' : ''}" data-act="upSplit" data-v="${m ? 1 : 0}">${t}</button>`).join('')}</div>
      ${S.upManual ? `<div class="row"><input id="upCuts" data-chg="upCuts" placeholder="切分秒数，如 6 或 6, 14" value="${esc(S.upCuts || '')}" style="flex:1">
        <button data-act="upCutHere">＋当前 ${rel.toFixed(2)} 秒</button></div>
        <div class="hint">例：14 秒的片子填 6 → 第 1 段 6 秒、第 2 段 8 秒；多段用逗号隔开，填完按回车。</div>` : ''}
      ${p ? `<div class="segs">${p.段.map(sg => `<div><span>第 ${sg.段} 段</span><span class="mono">${sg.起帧}–${sg.止帧}</span><span>${Number(sg.时长).toFixed(2)} 秒</span><span class="muted">平台按 ${sg.平台时长} 秒</span></div>`).join('')}</div>
        ${p.警告 && p.警告.length ? `<ul class="warns">${p.警告.map(w => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}` : ''}
      ${job ? `<div class="row"><span class="small">${job.state === 'queued' ? '排队中' : '转深度中'}</span><div class="bar6" style="flex:1"><i id="upBar" style="width:${pg}%"></i></div><span id="upPct" class="small mono">${pg}%</span></div>`
        : `<button class="primary big" data-act="upRun" ${!p || (route !== '原片' && !envOk) ? 'disabled' : ''} style="width:100%">生成 ${outName}（.mp4）</button>`}
      ${recs.length ? `<div class="hairline" style="background:var(--stroke)"></div>
        <div class="row"><b style="font-size:12.5px">已生成</b><span class="grow"></span><button data-act="upFolder">打开文件夹</button></div>
        ${recs.map(r => { const f = (r.文件 || [])[0]; return `<div class="file-row"><span class="fn" title="${esc(f || '')}">${esc(f ? baseName(f) : '#' + r.编号)}</span>
          ${r.验收图 ? `<button data-act="openRel" data-p="${esc(r.验收图)}">验收图</button>` : ''}
          ${f ? `<button class="ib" data-act="revealRel" data-p="${esc(f)}" title="在资源管理器 / 访达里显示">${icon('search', 13)}</button>` : ''}</div>`; }).join('')}` : ''}`,
      `<button data-act="upRecheck" title="重新检查深度环境和分段">重新检查</button>`);
  }

  /** 涂完一笔（松开鼠标）：加进转深度的手涂模糊区（路线不是人头模糊就先切过去） */
  async addBlurStroke(pts, erase) {
    const S = this.S;
    if (!pts.length) return;
    if (S.up && (S.up.设置.路线 || '人头模糊') !== '人头模糊') await this.setUp({ 路线: '人头模糊' });
    const r = await this.cmd('upscale_stroke_add', { stroke: { 粗: S.brush, 擦: !!erase, 点: pts }, frame: this.viewer.frame });
    if (r && r.笔数 !== undefined)
      this.status(`第 ${this.viewer.frame} 帧${erase ? '擦掉了一部分手涂区' : '涂了一笔'}（共 ${r.笔数} 笔）：点「跟踪手涂区」让它逐帧跟着动`);
  }

  async commitUpCuts() {
    const S = this.S, t = (S.upCuts || '').trim(), saved = ((S.up && S.up.设置.切分点) || []).join(', ');
    if (t === saved) return true;
    const r = await this.setUp(t ? { 切分点: t, 单段秒数: null } : { 切分点: null, 单段秒数: 0 });
    return !!r;
  }

  // ---------- 操作 ----------
  async act(name, el) {
    const S = this.S, v = el.dataset.v, b = this.box(), c = this.block(), f = this.viewer.frame;
    switch (name) {
      case 'new': this.closeModal(); return this.newProject();
      case 'open': return this.openFolder();
      case 'openRecent': return this.open(S.recent[+el.dataset.i].dir);
      case 'forget': S.recent.splice(+el.dataset.i, 1); LS.set('recent', S.recent); return this.renderRecent();
      case 'cancel': return post(`/job/${encodeURIComponent(el.dataset.id)}/cancel`).catch(e => this.alert(e.message));
      case 'theme': { const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = t; LS.set('theme', t); this.renderTheme(); this.tl.draw(); return; }
      case 'fold': {
        const f = LS.get('folded', {}); f[v] = !f[v]; LS.set('folded', f);
        el.closest('.card').classList.toggle('folded', !!f[v]); return;
      }
      case 'zoomMenu': $('#zoomMenu').hidden = !$('#zoomMenu').hidden; return;
      case 'z200': $('#zoomMenu').hidden = true; return this.viewer.zoomTo(2);
      case 'toggleRegion': S.showRegion = !S.showRegion; $('#regionBtn').classList.toggle('on', S.showRegion); return this.viewer.draw();
      case 'help': return this.help();
      case 'undo': return this.cmd('undo');
      case 'redo': return this.cmd('redo');
      case 'fit': $('#zoomMenu').hidden = true; return this.viewer.fit();
      case 'z100': $('#zoomMenu').hidden = true; return this.viewer.zoomTo(1);
      case 'first': this.viewer.pause(); return this.viewer.seek(0);
      case 'last': this.viewer.pause(); return this.viewer.seek(S.N - 1);
      case 'prev': this.viewer.pause(); return this.viewer.seek(f - 1);
      case 'next': this.viewer.pause(); return this.viewer.seek(f + 1);
      case 'play': return this.viewer.toggle();
      case 'mute': this.viewer.video.muted = !this.viewer.video.muted; $('#muteBtn').innerHTML = icon(this.viewer.video.muted ? 'mute' : 'sound'); return;
      case 'revealDir': return this.reveal(S.dir, true);
      case 'revealRel': return this.reveal(joinPath(S.dir, el.dataset.p));
      case 'openRel': return this.reveal(joinPath(S.dir, el.dataset.p), true);
      case 'tool': return this.setTool(S.tool === v ? 'V' : v);
      case 'newOrient': S.newOrient = v; return this.renderRight();
      case 'dropUse': { const p = this.pendingDrop && this.pendingDrop.paths[+el.dataset.i]; this.closeModal(); if (p) return this.create(p); return; }
      case 'dropCopy': {
        const pd = this.pendingDrop; this.closeModal();
        if (!pd) return;
        const dir = (await this.pick('folder', this.S.recent[0] ? dirName(this.S.recent[0].dir) : ''))[0];
        if (!dir) return;
        try { const p = await this.upload(pd.file, 'original', dir); this.pendingDrop = null; return this.create(p); }
        catch (e) { return this.alert(e.message); }
      }
      case 'mode': S.mode = v; LS.set('mode', v); if (v !== 'depth' && S.tool === 'P') S.tool = 'V'; this.renderRight(); this.tl.draw(); if (v === 'depth') { await this.loadUpscale(); this.renderRight(); } return;
      case 'upRecheck': await this.loadUpscale(); this.renderRight(); this.tl.draw(); return this.status('转深度设置已重新检查');
      case 'upRoute': return this.setUp({ 路线: v });
      case 'upIn': case 'upOut': {
        const der = S.up ? S.up.派生 : { 入点: 0, 出点: S.N - 1 };
        let a = der.入点, z = der.出点;
        if (name === 'upIn') a = f; else z = f;
        if (a > z) { this.toast('入点要在出点前面'); return; }
        return this.setUp({ 范围: a === 0 && z === S.N - 1 ? null : [a, z] });
      }
      case 'upWhole': return this.setUp({ 范围: null });
      case 'upSplit':
        S.upManual = v === '1';
        if (!S.upManual) { S.upCuts = ''; if (S.up && (S.up.设置.切分点 || []).length) return this.setUp({ 切分点: null, 单段秒数: 0 }); }
        return this.renderRight();
      case 'upCutHere': {
        const der = S.up ? S.up.派生 : { 入点: 0 }, t = ((f - der.入点) / (S.fps || 24)).toFixed(2).replace(/\.?0+$/, '');
        S.upCuts = (S.upCuts || '').trim() ? `${S.upCuts.trim()}, ${t}` : t;
        return this.commitUpCuts();
      }
      case 'upStrokeClear': return this.cmd('upscale_stroke_clear');
      case 'upBrush': return this.setTool(S.tool === 'P' ? 'V' : 'P');
      case 'upBlurTrack': return this.job('upscale_blur_track');
      case 'upFolder': return this.reveal(joinPath(S.dir, '提升画质'), true);
      case 'upRun': {
        if (S.upManual && !(await this.commitUpCuts())) return;
        const j = await this.job('upscale');
        if (j) this.status('转深度已开始');
        return;
      }
      case 'newColor': S.newColor = v; return this.renderRight();
      case 'selBox': return this.selectBox(+el.dataset.id);
      case 'selBlock': return this.selectBlock(+el.dataset.id);
      case 'selPatch': S.selPatch = +el.dataset.i; this.renderRight(); this.tl.draw(); return this.viewer.draw();
      case 'boxApply': return this.cmd('box_set', { box: b.编号, rect: [+$('#bx').value, +$('#by').value, +$('#bw').value] });
      case 'boxOrient': return this.cmd('box_set', { box: b.编号, orient: b.方向 === '竖' ? '横' : '竖' });
      case 'boxWhole': return this.cmd('box_set', { box: b.编号, in_frame: null, out_frame: null });
      case 'boxRemove': return this.deleteSel(true);
      case 'blockColor': return this.cmd('block_set', { block: c.编号, color: v });
      case 'keySet': return c && this.cmd('key_set', { block: c.编号, frame: f });
      case 'keyRemove': return c && this.cmd('key_remove', { block: c.编号, frame: f });
      case 'blockFix': return c && this.cmd('block_set', { block: c.编号, rect: blockRect(c, f).map(x => Math.round(x * 100) / 100) });
      case 'blockRemove': return this.deleteSel();
      case 'exportMode': S.exportMode = v; LS.set('exportMode', v); this.renderRight(); return this.schedulePlan();
      case 'cutHere': {
        const t = (f / S.fps).toFixed(2).replace(/\.?0+$/, '');
        S.cuts = S.cuts.trim() ? `${S.cuts.trim()}, ${t}` : t; this.renderRight(); return this.schedulePlan();
      }
      case 'export': return this.exportNow();
      case 'importPatches': return this.importPatches();
      case 'solve': return this.job('solve', { patch: S.selPatch });
      case 'patchToggle': return this.cmd('param_set', { path: `补丁.${S.selPatch}.停用`, value: !S.data.补丁[S.selPatch].停用 });
      case 'patchWhole': return this.cmd('patch_range', { patch: S.selPatch, clear: true });
      case 'join': return this.cmd('param_set', { path: `补丁.${S.selPatch}.衔接`, value: v === '慢衔接' ? { 方式: '慢衔接', 纹理帧: 12, 形状帧: 24 } : null });
      case 'preview': return this.job('preview');
      case 'viewPreview': await this.setLayer('preview'); this.viewer.seek(0); return;
      case 'reviewed': { const pv = S.preview.预览; await this.cmd('review_mark', { preview_job: pv.任务 || '', fingerprint: pv.指纹 || '' }); return this.loadPreview(); }
      case 'samples': {
        const N = S.N, fr = [...new Set([0, Math.floor(N / 4), Math.floor(N / 2), Math.floor(3 * N / 4), N - 1, f])].sort((x, y) => x - y);
        const j = await this.job('samples', { frames: fr });
        if (j) this.status(`正在渲样张：第 ${fr.join('、')} 帧`);
        return;
      }
      case 'full': {
        const j = await this.job('full');
        if (j) this.status('正在出成片（H.265 10 位）…');
        return;
      }
    }
  }

  async deleteSel(boxOnly = false) {
    const S = this.S;
    if (!boxOnly && S.selBlock !== null) { const id = S.selBlock; S.selBlock = null; await this.cmd('block_remove', { block: id }); return; }
    if (S.selBox !== null) {
      const b = this.box();
      if (b && b.颜色块.length && !confirm(`删掉「${b.名字}」和里面的 ${b.颜色块.length} 个颜色块？（可以撤销）`)) return;
      await this.cmd('box_remove', { box: S.selBox });
    }
  }

  chg(name, el) {
    const S = this.S;
    if (name === 'opacity') { S.blockOpacity = +el.value; LS.set('opacity', S.blockOpacity); this.viewer.draw(); }
    else if (name === 'cuts') { S.cuts = el.value; this.schedulePlan(); }
    else if (name === 'overlap') { S.overlap = el.checked; this.schedulePlan(); }
    else if (name === 'bitrate') { S.bitrate = el.value.trim() || '80M'; LS.set('bitrate', S.bitrate); }
    else if (name === 'brush') { S.brush = +el.value; LS.set('brush', S.brush); const t = $('#brushPx'); if (t) t.textContent = S.brush + ' px'; this.viewer.draw(); }
    else if (name === 'upLevel') { if (this.chgT) clearTimeout(this.chgT); this.chgT = setTimeout(() => this.setUp({ 模糊档: Math.round(+el.value * 2) / 2 }), 250); }
    else if (name === 'upAuto') this.setUp({ 自动找脸: el.checked });
    else if (name === 'upHead') this.setUp({ 人头: el.value ? { 来源: 'Vision', 整头: el.value } : { 来源: 'Vision' } });
    else if (name === 'upCuts') { S.upCuts = el.value; if (el.type === 'text' && document.activeElement !== el) this.commitUpCuts(); }
  }

  help() {
    const rows = [
      ['空格', '播放 / 暂停（按住拖动 = 平移画面）'], ['J / K / L', '倒放 / 停 / 快放（多按几下加速）'], ['← / →', '上一帧 / 下一帧（加 Shift 跳 10 帧）'],
      ['Home / End', '首帧 / 末帧'], ['V / B / C', '选择 / 画导出框 / 画颜色块'], ['P', '笔刷（转深度的手涂模糊区；Shift 拖 = 擦）'], ['I / O', '导出框入点 / 出点设到当前帧（加 Alt 清掉）'],
      ['Shift+K', '颜色块打关键帧'], ['[ / ]', '上 / 下一个关键帧'], [', / .', '上 / 下一张样张'], ['M', '显示 / 隐藏替换区'],
      ['F', '画面全屏'], ['Delete', '删除选中的颜色块（没选块就删导出框）'], ['Ctrl+Z / Ctrl+Shift+Z', '撤销 / 重做'],
      ['Ctrl+0 / Ctrl+1', '适合窗口 / 100%'], ['滚轮', '以鼠标为中心缩放'], ['右键拖、中键拖、Alt+拖', '平移'], ['Ctrl+N / Ctrl+O', '新建 / 打开工程'],
    ];
    this.modal(`<h3>快捷键<span class="grow"></span><button data-act="closeModal">关闭</button></h3>
      <table>${rows.map(([k, t]) => `<tr><td><kbd>${esc(k)}</kbd></td><td>${esc(t)}</td></tr>`).join('')}</table>`);
  }

  modal(html) { $('#modalBody').innerHTML = html; $('#modal').hidden = false; }
  closeModal() { $('#modal').hidden = true; }

  status(t) { $('#status').textContent = t || ''; }
  toast(t, err = false) {
    const d = document.createElement('div'); d.textContent = t; if (err) d.className = 'e';
    $('#toast').appendChild(d); setTimeout(() => d.remove(), err ? 7000 : 3500);
  }
  alert(t) { this.toast(t, true); this.status(t); }

  // ---------- 事件绑定、快捷键 ----------
  bind() {
    document.addEventListener('click', e => {
      if (!e.target.closest('.menu-wrap')) $('#zoomMenu').hidden = true;
      const el = e.target.closest('[data-act],[data-tool],[data-layer]');
      if (!el) { if (e.target === $('#modal')) this.closeModal(); return; }
      if (el.dataset.tool) return this.setTool(el.dataset.tool);
      if (el.dataset.layer) return this.setLayer(el.dataset.layer);
      if (el.dataset.act === 'closeModal') return this.closeModal();
      if (el.dataset.act === 'forget') e.stopPropagation();
      this.act(el.dataset.act, el);
    });
    document.addEventListener('change', e => { const el = e.target.closest('[data-chg]'); if (el) this.chg(el.dataset.chg, el); });
    document.addEventListener('input', e => { const el = e.target.closest('[data-chg="opacity"],[data-chg="cuts"],[data-chg="brush"]'); if (el) this.chg(el.dataset.chg, el); });
    window.addEventListener('keydown', e => { if (e.key === 'Shift' && this.S.tool === 'P') { this.viewer.hoverShift = true; this.viewer.draw(); } this.key(e); });
    window.addEventListener('keyup', e => {
      if (e.key === 'Shift' && this.S.tool === 'P') { this.viewer.hoverShift = false; this.viewer.draw(); }
      if (e.code === 'Space' && this.spaceHeld) {
        this.spaceHeld = false; this.viewer.spaceDown = false;
        if (!this.spacePanned) this.viewer.toggle();
      }
    });
    window.addEventListener('beforeunload', () => this.viewer.pause());
    this.bindDrop();
  }

  // ---------- 拖文件进来 ----------
  bindDrop() {
    const ov = $('#dropOv'), has = e => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes('Files');
    let depth = 0;
    const hot = t => ov.querySelectorAll('.dz').forEach(z => z.classList.toggle('hot', z === t));
    window.addEventListener('dragenter', e => {
      if (!has(e)) return;
      e.preventDefault(); depth++;
      const open = !!this.S.data;
      ov.querySelector('[data-drop="patch"]').hidden = !open; ov.querySelector('[data-drop="audio"]').hidden = !open;
      ov.hidden = false;
    });
    window.addEventListener('dragover', e => {
      if (!has(e)) return;
      e.preventDefault(); e.dataTransfer.dropEffect = 'copy';
      hot(e.target.closest && e.target.closest('.dz'));
    });
    window.addEventListener('dragleave', e => { if (!has(e)) return; if (--depth <= 0) { depth = 0; ov.hidden = true; } });
    window.addEventListener('drop', e => {
      if (!has(e)) return;
      e.preventDefault(); depth = 0; ov.hidden = true; hot(null);
      const z = e.target.closest && e.target.closest('.dz');
      const dirs = [...e.dataTransfer.items].some(i => i.webkitGetAsEntry && i.webkitGetAsEntry() && i.webkitGetAsEntry().isDirectory);
      this.dropped([...e.dataTransfer.files], dirs, z ? z.dataset.drop : null);
    });
  }

  async dropped(files, dirs, zone) {
    const S = this.S, ext = f => (f.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
    if (dirs) { this.toast('文件夹拖不进网页：点左上的文件夹图标打开工程'); return; }
    const vids = files.filter(f => ['.mp4', '.mov', '.mxf', '.mkv', '.m4v', '.avi'].includes(ext(f)));
    const auds = files.filter(f => ['.wav', '.aif', '.aiff', '.mp3', '.m4a', '.aac', '.flac'].includes(ext(f)));
    if (!vids.length && !auds.length) { this.toast('只认视频（原片、补丁）和音频'); return; }
    try {
      if (auds.length && (zone === 'audio' || !vids.length)) {
        if (!S.data) { this.toast('先打开或新建一个工程，再拖音频进来'); return; }
        const p = await this.upload(auds[0], 'audio', S.dir);
        await this.cmd('audio_set', { file: p });
        this.status('音频换好了：' + auds[0].name);
        return;
      }
      if (zone === 'patch' && S.data) return await this.dropPatches(vids);
      if (vids.length > 1) { this.toast('新建工程一次拖一个原片；要导入补丁，拖到「导入补丁」那一格'); return; }
      await this.dropOriginal(vids[0]);
    } catch (e) { this.alert(e.message); }
  }

  /** 把拖进来的文件内容传给引擎（带进度），返回引擎那边存的路径 */
  upload(file, kind, dir) {
    return new Promise((ok, fail) => {
      const x = new XMLHttpRequest();
      x.open('POST', q('/web/upload', { kind, name: file.name, dir }));
      x.upload.onprogress = e => { if (e.lengthComputable) this.status(`传入 ${file.name}：${Math.round(100 * e.loaded / e.total)}%`); };
      x.onload = () => {
        let j = {}; try { j = JSON.parse(x.responseText); } catch { /* 不是 JSON */ }
        if (x.status === 200) ok(j.路径); else fail(new Error(x.status === 403 ? '没登录或登录过期了：从图标重新打开' : (j.detail || `传入失败（${x.status}）`)));
      };
      x.onerror = () => fail(new Error('传入失败：连不上后台引擎'));
      x.send(file);
    });
  }

  async dropPatches(vids) {
    const S = this.S;
    vids.sort((a, b) => a.name.localeCompare(b.name, 'zh', { numeric: true }));
    const paths = [];
    for (const f of vids) paths.push(await this.upload(f, 'patch', S.dir));
    const r = await this.cmd('patch_import', { files: paths });
    post('/web/dropclean', { dir: S.dir }).catch(() => {});
    if (!r || r.补丁 === undefined) return;
    S.selPatch = r.补丁; S.mode = 'patch'; LS.set('mode', 'patch');
    this.status(`已导入 ${vids.length} 个文件，求解中…`);
    this.renderRight();
    await this.job('solve', { patch: r.补丁 });
  }

  async dropOriginal(f) {
    this.status(`在常用文件夹里找「${f.name}」…`);
    const r = await post('/web/locate', { name: f.name, size: f.size, mtime: f.lastModified, near: this.S.recent.map(x => x.dir) });
    const ps = r.路径 || [];
    if (ps.length === 1) { this.status(''); return this.create(ps[0]); }
    this.pendingDrop = { file: f, paths: ps };
    const gb = f.size >= 1073741824 ? (f.size / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(f.size / 1048576)) + ' MB';
    this.modal(`<h3>${ps.length ? '找到几个同名同大小的原片' : '没找到这个原片在电脑上的位置'}<span class="grow"></span><button data-act="closeModal">取消</button></h3>
      ${ps.length ? `<div class="hint">选一个用（不复制）：</div><div class="pick-list">${ps.map((p, i) => `<button data-act="dropUse" data-i="${i}" style="justify-content:flex-start">${esc(p)}</button>`).join('')}</div>`
        : `<div class="hint" style="margin:6px 0 10px">网页拿不到拖进来文件的路径，只在桌面、下载、视频、文稿和最近工程旁边找过。</div>`}
      <div class="row" style="margin-top:10px"><button class="primary" data-act="new">在窗口里选原片（不复制）</button>
        <button data-act="dropCopy" title="把原片复制进选的文件夹，在那里建工程">复制到一个文件夹（${gb}）…</button></div>`);
  }

  key(e) {
    const S = this.S, V = this.viewer, k = e.key, mod = e.ctrlKey || e.metaKey;
    if (!$('#modal').hidden) { if (k === 'Escape') this.closeModal(); return; }
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA')) { if (k === 'Escape') t.blur(); return; }
    if (mod) {
      const lk = k.toLowerCase();
      if (lk === 'z') { e.preventDefault(); this.cmd(e.shiftKey ? 'redo' : 'undo'); }
      else if (lk === 'y') { e.preventDefault(); this.cmd('redo'); }
      else if (k === '0') { e.preventDefault(); V.fit(); }
      else if (k === '1') { e.preventDefault(); V.zoomTo(1); }
      else if (k === '=' || k === '+') { e.preventDefault(); V.zoomTo(V.s * 1.25); }
      else if (k === '-') { e.preventDefault(); V.zoomTo(V.s / 1.25); }
      else if (lk === 'n') { e.preventDefault(); this.newProject(); }
      else if (lk === 'o') { e.preventDefault(); this.openFolder(); }
      return;
    }
    if (e.code === 'Space') {
      e.preventDefault();
      if (!e.repeat) { this.spaceHeld = true; this.spacePanned = false; V.spaceDown = true; }
      return;
    }
    if (!S.data) return;
    const f = V.frame, step = e.shiftKey ? 10 : 1;
    switch (e.code) {
      case 'ArrowLeft': e.preventDefault(); V.pause(); V.seek(f - step); return;
      case 'ArrowRight': e.preventDefault(); V.pause(); V.seek(f + step); return;
      case 'Home': e.preventDefault(); V.pause(); V.seek(0); return;
      case 'End': e.preventDefault(); V.pause(); V.seek(S.N - 1); return;
      case 'KeyJ': return V.jkl('j');
      case 'KeyK': if (e.shiftKey) { const c = this.block(); if (c) this.cmd('key_set', { block: c.编号, frame: f }); return; } return V.jkl('k');
      case 'KeyL': return V.jkl('l');
      case 'KeyV': return this.setTool('V');
      case 'KeyB': return this.setTool('B');
      case 'KeyC': return this.setTool('C');
      case 'KeyP':
        if (S.mode !== 'depth') { this.toast('笔刷在右栏「转深度」里用（手画遮罩在第 2 期）'); return; }
        return this.setTool(S.tool === 'P' ? 'V' : 'P');
      case 'KeyM': S.showRegion = !S.showRegion; $('#regionBtn').classList.toggle('on', S.showRegion); return V.draw();
      case 'KeyF': if (document.fullscreenElement) document.exitFullscreen(); else $('#stage').requestFullscreen().catch(() => {}); return;
      case 'KeyI': case 'KeyO': {
        const b = this.box();
        if (!b) { this.toast('先选一个导出框'); return; }
        return this.cmd('box_set', { box: b.编号, [e.code === 'KeyI' ? 'in_frame' : 'out_frame']: e.altKey ? null : f });
      }
      case 'BracketLeft': return this.jumpKey(-1);
      case 'BracketRight': return this.jumpKey(1);
      case 'Comma': return this.jumpSample(-1);
      case 'Period': return this.jumpSample(1);
      case 'Delete': case 'Backspace': e.preventDefault(); return this.deleteSel();
      case 'Escape': if (S.tool !== 'V') this.setTool('V'); else if (S.selBlock !== null) this.selectBlock(null); return;
      case 'Slash': if (e.shiftKey) this.help(); return;
    }
  }
}

const app = new App();
window.xiufu = app;

/** 帧号核对（开发、验收用）：随机跳 count 帧，每帧把画面的亮度和引擎解的同一帧比，看是不是正好那一帧（前后各 2 帧里最像的）。 */
window.xiufuFrameCheck = async (count = 200) => {
  const S = app.S, V = app.viewer, v = V.video;
  if (!S.dir || !V.src) return '先打开工程、等代理好';
  const N = S.N, bad = [], cv = document.createElement('canvas'), g = cv.getContext('2d', { willReadFrequently: true });
  const wait = n => new Promise(res => {
    const t0 = performance.now();
    const chk = () => (V.shown === n && !v.seeking && V.inflight === null) || performance.now() - t0 > 3000 ? res() : requestAnimationFrame(chk);
    chk();
  });
  const corr = (a, b) => {
    let ma = 0, mb = 0; for (let i = 0; i < a.length; i++) { ma += a[i]; mb += b[i]; } ma /= a.length; mb /= b.length;
    let sab = 0, saa = 0, sbb = 0; for (let i = 0; i < a.length; i++) { const x = a[i] - ma, y = b[i] - mb; sab += x * y; saa += x * x; sbb += y * y; }
    return sab / Math.sqrt(saa * sbb + 1e-9);
  };
  const frames = Array.from({ length: count }, () => Math.floor(Math.random() * N));
  for (const n of frames) {
    V.pause(); V.seek(n, true); await wait(n);
    const cand = [n - 2, n - 1, n, n + 1, n + 2].filter(x => x >= 0 && x < N);
    const L = await get('/frame/luma', { dir: S.dir, frames: cand.join(',') });
    const k = v.videoWidth / S.data.原片.宽;
    cv.width = L.w; cv.height = L.h;
    g.drawImage(v, 0, 0, L.w * L.f * k, L.h * L.f * k, 0, 0, L.w, L.h);
    const px = g.getImageData(0, 0, L.w, L.h).data, mine = new Float32Array(L.w * L.h);
    for (let i = 0; i < mine.length; i++) mine[i] = 0.2126 * px[4 * i] + 0.7152 * px[4 * i + 1] + 0.0722 * px[4 * i + 2];
    let best = null, bs = -2;
    for (const fr of L.frames) {
      const bin = atob(fr.y), u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      const c = corr(mine, new Float32Array(u8.buffer));
      if (c > bs) { bs = c; best = fr.n; }
    }
    if (best !== n) bad.push({ 要: n, 画面像: best, 显示: V.shown, 相关: +bs.toFixed(4) });
  }
  return { 核对: frames.length, 不对: bad.length, 明细: bad.slice(0, 20) };
};
