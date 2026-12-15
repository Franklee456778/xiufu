// 和引擎说话：同源请求，带浏览器里的登录凭证（cookie）；所有改动都发命令给引擎，界面以引擎为准刷新。
export const SOURCE = 'Peter';      // 引擎里「界面操作」的来源标记（和 Mac 程序一样；不是智能体）

export class ApiError extends Error {
  constructor(msg, status) { super(msg); this.status = status; }
}

export function q(url, p = {}) {
  const e = Object.entries(p).filter(([, v]) => v !== undefined && v !== null && v !== '');
  return e.length ? url + (url.includes('?') ? '&' : '?') + new URLSearchParams(e.map(([k, v]) => [k, String(v)])) : url;
}

async function req(method, url, body) {
  let r;
  try {
    r = await fetch(url, {
      method, credentials: 'same-origin', cache: 'no-store',
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new ApiError('连不上后台引擎（可能刚关掉或在重启）', 0);
  }
  if (!r.ok) {
    let m = await r.text();
    try { const j = JSON.parse(m); m = j.detail ?? m; } catch { /* 不是 JSON */ }
    if (r.status === 403) m = '没登录或登录过期了：关掉这个窗口，从「视频修复工具」图标重新打开';
    throw new ApiError(typeof m === 'string' ? m : JSON.stringify(m), r.status);
  }
  const ct = r.headers.get('content-type') || '';
  return ct.includes('json') ? r.json() : r;
}

export const get = (url, p) => req('GET', q(url, p));
export const post = (url, b = {}) => req('POST', url, b);

/** 工程文件夹里的文件（视频、图片）给 <video>/<img> 用的地址 */
export const fileUrl = (dir, path) => q('/web/file', { dir, path });

/** 实时事件：工程改动、任务进度。断了自动重连。 */
export function events(onMsg, onState) {
  let delay = 800;
  const open = () => {
    const ws = new WebSocket(`ws://${location.host}/events`);
    ws.onopen = () => { delay = 800; onState(true); };
    ws.onmessage = e => { try { onMsg(JSON.parse(e.data)); } catch (err) { console.error(err); } };
    ws.onclose = () => { onState(false); setTimeout(open, delay); delay = Math.min(delay * 2, 8000); };
  };
  open();
}

// ---------- 几何（和引擎 boxes.py 同一套，拖动时本地预览用；松手后以引擎为准） ----------
export const RATIO = { 竖: [9, 16], 横: [16, 9] };
export const OUT = { 竖: [1080, 1920], 横: [1920, 1080] };
export const COLORS = { 红: [255, 0, 0], 黑: [0, 0, 0], 绿: [0, 255, 0] };

const rint = v => { const f = Math.floor(v), d = v - f; return d > 0.5 || (d === 0.5 && f % 2) ? f + 1 : f; };   // 和 Python round 一样（四舍六入五成双）

export function normBox(orient, x, y, w, W, H) {
  const [a, b] = RATIO[orient];
  const kmax = Math.min(Math.floor(W / a), Math.floor(H / b));
  const k = Math.min(Math.max(2, rint(w / a)), kmax);
  const bw = a * k, bh = b * k;
  return [Math.min(Math.max(0, rint(x)), W - bw), Math.min(Math.max(0, rint(y)), H - bh), bw, bh];
}

export const zoomOf = box => OUT[box.方向][0] / box.框[2];

export function parseFps(s) {
  const p = String(s).split('/');
  const num = Number(p[0]), den = p.length > 1 ? Number(p[1]) : 1;
  return { num, den, fps: num / den };
}

export function timecode(n, fps, start) {
  const r = Math.max(1, Math.round(fps));
  let base = 0;
  if (start) {
    const p = start.split(/[:;]/).map(Number);
    if (p.length === 4 && p.every(Number.isFinite)) base = ((p[0] * 60 + p[1]) * 60 + p[2]) * r + p[3];
  }
  const t = base + n, z = v => String(v).padStart(2, '0');
  return `${z(Math.floor(t / (3600 * r)))}:${z(Math.floor(t / (60 * r)) % 60)}:${z(Math.floor(t / r) % 60)}:${z(t % r)}`;
}

/** 颜色块第 n 帧的位置 [x, y, 宽, 高]：关键帧之间直线过渡，第一个之前、最后一个之后不动 */
export function blockRect(c, n) {
  const ks = (c.关键帧 || []).filter(k => k.帧 !== null && k.帧 !== undefined).sort((a, b) => a.帧 - b.帧);
  if (!ks.length) return (c.关键帧 && c.关键帧[0] && c.关键帧[0].框) || [0, 0, 0, 0];
  if (n <= ks[0].帧) return ks[0].框;
  const last = ks[ks.length - 1];
  if (n >= last.帧) return last.框;
  for (let i = 0; i + 1 < ks.length; i++) {
    const k0 = ks[i], k1 = ks[i + 1];
    if (k0.帧 <= n && n <= k1.帧) {
      const t = (n - k0.帧) / (k1.帧 - k0.帧);
      return k0.框.map((v, j) => v + (k1.框[j] - v) * t);
    }
  }
  return last.框;
}

export const timedKeys = c => (c.关键帧 || []).filter(k => k.帧 !== null && k.帧 !== undefined).map(k => k.帧).sort((a, b) => a - b);

export const esc = s => String(s ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

export const baseName = p => String(p || '').split(/[\\/]/).pop();
export const dirName = p => { const s = String(p || ''); const i = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\')); return i > 0 ? s.slice(0, i) : s; };
export const sepOf = p => (String(p).includes('\\') && !String(p).includes('/') ? '\\' : '/');
export const joinPath = (dir, rel) => (/^([a-zA-Z]:[\\/]|[\\/])/.test(rel) ? rel : dir + sepOf(dir) + rel);
