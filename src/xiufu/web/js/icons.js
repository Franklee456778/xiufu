// 界面小图标：自己画的简单线条图（16×16，跟着文字颜色走），不用任何第三方图标库。
const P = {
  cursor: '<path d="M4 2.5v10.2l2.7-2.5 1.8 4 1.7-.8-1.8-3.9 3.6-.3z" fill="currentColor" stroke="none"/>',
  box: '<rect x="2.5" y="3.5" width="11" height="9" rx="1" stroke-dasharray="2.2 1.6"/>',
  block: '<rect x="3" y="3" width="10" height="10" rx="1.5" fill="currentColor" stroke="none"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  folder: '<path d="M2 4.5c0-.6.4-1 1-1h3.2l1.3 1.5H13c.6 0 1 .4 1 1v6c0 .6-.4 1-1 1H3c-.6 0-1-.4-1-1z"/>',
  trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>',
  chevron: '<path d="M6 3.5 10.5 8 6 12.5"/>',
  play: '<path d="M4.5 2.8v10.4L13 8z" fill="currentColor" stroke="none"/>',
  pause: '<path d="M4.5 3h2.5v10H4.5zM9 3h2.5v10H9z" fill="currentColor" stroke="none"/>',
  prev: '<path d="M3.5 3v10" /><path d="M13 3.2v9.6L6 8z" fill="currentColor" stroke="none"/>',
  next: '<path d="M12.5 3v10" /><path d="M3 3.2v9.6L10 8z" fill="currentColor" stroke="none"/>',
  first: '<path d="M2.8 3v10"/><path d="M8.5 3.2v9.6L3.8 8z M13.5 3.2v9.6L8.8 8z" fill="currentColor" stroke="none"/>',
  last: '<path d="M13.2 3v10"/><path d="M7.5 3.2v9.6L12.2 8z M2.5 3.2v9.6L7.2 8z" fill="currentColor" stroke="none"/>',
  sound: '<path d="M2.5 6h2.5l3.5-3v10L5 10H2.5z" fill="currentColor" stroke="none"/><path d="M10.5 5.5c1 .7 1 4.3 0 5M12.3 3.8c2 1.6 2 6.8 0 8.4"/>',
  mute: '<path d="M2.5 6h2.5l3.5-3v10L5 10H2.5z" fill="currentColor" stroke="none"/><path d="M10.5 6l3.5 4M14 6l-3.5 4"/>',
  undo: '<path d="M5.5 3.5 2.5 6.5l3 3"/><path d="M2.8 6.5h6.7a3.5 3.5 0 0 1 0 7H7"/>',
  redo: '<path d="M10.5 3.5l3 3-3 3"/><path d="M13.2 6.5H6.5a3.5 3.5 0 0 0 0 7H9"/>',
  sun: '<circle cx="8" cy="8" r="2.8"/><path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8M3.4 3.4l1.3 1.3M11.3 11.3l1.3 1.3M3.4 12.6l1.3-1.3M11.3 4.7l1.3-1.3"/>',
  moon: '<path d="M12.8 10.2A5.5 5.5 0 0 1 5.8 3.2a5.5 5.5 0 1 0 7 7z" fill="currentColor" stroke="none"/>',
  film: '<rect x="2.5" y="2.5" width="11" height="11" rx="1.2"/><path d="M5 2.5v11M11 2.5v11M2.5 5.5H5M2.5 8H5M2.5 10.5H5M11 5.5h2.5M11 8h2.5M11 10.5h2.5"/>',
  palette: '<rect x="2.5" y="2.5" width="4.5" height="4.5" rx=".8"/><rect x="9" y="2.5" width="4.5" height="4.5" rx=".8"/><rect x="2.5" y="9" width="4.5" height="4.5" rx=".8"/><rect x="9" y="9" width="4.5" height="4.5" rx=".8" fill="currentColor"/>',
  upload: '<path d="M8 10V2.8M5 5.5l3-3 3 3"/><path d="M3 8.5v4c0 .6.4 1 1 1h8c.6 0 1-.4 1-1v-4"/>',
  bandage: '<rect x="1.8" y="5.3" width="12.4" height="5.4" rx="2.7" transform="rotate(-40 8 8)"/><circle cx="7.2" cy="7.2" r=".55" fill="currentColor"/><circle cx="8.8" cy="8.8" r=".55" fill="currentColor"/><circle cx="8.8" cy="7.2" r=".55" fill="currentColor"/><circle cx="7.2" cy="8.8" r=".55" fill="currentColor"/>',
  playRect: '<rect x="1.8" y="3" width="12.4" height="10" rx="1.5"/><path d="M6.5 5.8v4.4L10.3 8z" fill="currentColor" stroke="none"/>',
  info: '<circle cx="8" cy="8" r="5.8"/><path d="M8 7.2v4"/><circle cx="8" cy="4.9" r=".7" fill="currentColor" stroke="none"/>',
  close: '<path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/>',
  search: '<circle cx="7" cy="7" r="4"/><path d="M10 10l3.5 3.5"/>',
  dots: '<circle cx="4" cy="8" r="1" fill="currentColor"/><circle cx="8" cy="8" r="1" fill="currentColor"/><circle cx="12" cy="8" r="1" fill="currentColor"/>',
  bolt: '<path d="M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z" fill="currentColor" stroke="none"/>',
  cube: '<path d="M8 1.8 13.5 5v6L8 14.2 2.5 11V5z"/><path d="M2.5 5 8 8.2 13.5 5M8 8.2v6"/>',
  zoom: '<path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/>',
};

export function icon(name, size = 14) {
  return `<svg class="ic" width="${size}" height="${size}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[name] || ''}</svg>`;
}

/** 把页面里 <i data-ic="名字"> 换成图标 */
export function fillIcons(root = document) {
  root.querySelectorAll('i[data-ic]').forEach(el => { el.outerHTML = icon(el.dataset.ic, +(el.dataset.size || 14)); });
}
