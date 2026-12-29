// 公共工具：接口调用、元素创建、提示、表格（含统计页和评测页共用的规则表、成本表）

export const state = { user: null };
export const isAdmin = () => state.user?.role === 'admin';

export async function api(path, { method = 'GET', body } = {}) {
  const token = localStorage.getItem('token');
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const isJson = (res.headers.get('content-type') || '').includes('json');
  const data = isJson ? await res.json() : await res.text();
  if (res.status === 401 && path !== '/api/auth/login') {
    localStorage.removeItem('token');
    state.user = null;
    location.hash = '#/login';
  }
  if (!res.ok) {
    const detail = isJson ? data.detail : data;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}

// 上传表单（导入代码）：用 XHR 以便显示上传进度，onProgress 收到 0～1
export function upload(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path);
    const token = localStorage.getItem('token');
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* 非 JSON 的错误页 */ }
      if (xhr.status < 300) resolve(data);
      else reject(new Error(typeof data.detail === 'string' ? data.detail : `上传失败（${xhr.status}）`));
    };
    xhr.onerror = () => reject(new Error('上传失败：网络错误'));
    xhr.send(form);
  });
}

// 带登录凭据下载文件（导出）
export async function download(path) {
  const token = localStorage.getItem('token');
  const res = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `下载失败（${res.status}）`);
  const match = /filename\*=UTF-8''([^;]+)/.exec(res.headers.get('content-disposition') || '');
  const url = URL.createObjectURL(await res.blob());
  const name = match ? decodeURIComponent(match[1]) : 'export';
  const a = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// h('div', {class: 'x', onclick: fn}, child1, child2...)
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key === 'class') el.className = value;
    else if (key === 'value') el.value = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

export function toast(message, error = false) {
  const el = h('div', { class: error ? 'error' : '' }, message);
  document.getElementById('toast').append(el);
  setTimeout(() => el.remove(), error ? 6000 : 3000);
}

export const fmtTime = (s) => (s ? new Date(s).toLocaleString('zh-CN', { hour12: false }) : '');
// 简短时间：12-26 周六 08:00
export const fmtShort = (s) => {
  if (!s) return '';
  const d = new Date(s);
  const pad = (n) => String(n).padStart(2, '0');
  const weekday = '日一二三四五六'[d.getDay()];
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} 周${weekday} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
export const lines = (text) => text.split(/[\n,，]/).map((s) => s.trim()).filter(Boolean);

export const STATUS = {
  pending: '排队中', running: '执行中', success: '成功', failed: '失败', cancelled: '已取消', skipped: '跳过',
  confirmed: '已确认', rejected: '已驳回', valid: '有效', uncertain: '存疑', invalid: '无效',
  high: '严重', medium: '中等', low: '轻微', scheduled: '定时',
  C1: 'C1 致命', C2: 'C2 严重', C3: 'C3 一般', C4: 'C4 提示', intercepted: '已拦截',
};
export const badge = (status) => h('span', { class: `badge ${status}` }, STATUS[status] || status);

// ---------------------------------------------------------------- 页面结构

// 页头：标题 + 一句说明，右侧放筛选或按钮
export const pageHead = (title, desc, ...right) => h('div', { class: 'page-head' },
  h('div', { class: 'titles' }, h('h2', {}, title), desc && h('p', {}, desc)), ...right);

// 带标题的分区卡片；flush 时表格贴边
export const section = (title, sub, body, { extra = null, flush = false } = {}) => h('div', { class: 'section' },
  h('div', { class: 'section-head' },
    h('h3', {}, title), sub && h('span', { class: 'sub' }, sub), extra && h('span', { class: 'grow' }), extra),
  h('div', { class: `section-body${flush ? ' flush' : ''}` }, body));

// 指标卡：color 为左侧色条（与图表系列一致时传 var(--series-n)）
export const kpi = (label, value, note, color) => h('div',
  { class: 'kpi', style: color ? `--kpi-color:${color}` : null },
  h('div', { class: 'label' }, color && h('span', { class: 'swatch', style: `--c:${color}` }), label),
  h('div', { class: 'value' }, value), note && h('div', { class: 'note' }, note));

// 表格：columns = [[标题, row => 内容], ...]
// columns = [[标题, 渲染函数, 单元格 class?], ...]
export function table(columns, rows, empty = '暂无数据') {
  if (!rows.length) return h('div', { class: 'empty' }, empty);
  return h('table', {},
    h('thead', {}, h('tr', {}, columns.map(([title]) => h('th', {}, title)))),
    h('tbody', {}, rows.map((row) => h('tr', {}, columns.map(([, render, cls]) => h('td', cls ? { class: cls } : {},
      render(row)))))));
}

// 检查主题的分组：没填时取名称开头的英文字母（concurrency_ld、concurrency2 → concurrency）
export const topicGroup = (t) => (t.body.group || '').trim() || t.name.match(/^[A-Za-z]+/)?.[0] || t.name;

// 按分组归类，组按名称排序、组内按名称排序：[[组名, [主题...]], ...]
export function groupTopics(topics) {
  const groups = {};
  topics.forEach((t) => { (groups[topicGroup(t)] ||= []).push(t); });
  return Object.entries(groups).sort(([a], [b]) => a.localeCompare(b))
    .map(([name, items]) => [name, items.sort((a, b) => a.name.localeCompare(b.name))]);
}

export const pct = (v) => (v == null ? '-' : `${(v * 100).toFixed(0)}%`);

// 模型成本（FindingStore.call_stats）
export const costTable = (calls) => table([
  ['层', (c) => c.layer.toUpperCase()], ['调用次数', (c) => c.calls], ['失败', (c) => c.failed],
  ['输入 tokens', (c) => c.input_tokens.toLocaleString()], ['输出 tokens', (c) => c.output_tokens.toLocaleString()],
  ['累计耗时', (c) => `${Math.round(c.duration).toLocaleString()}s`],
], calls, '没有模型调用记录');

// 页内标签页：items = [[key, 标题, () => 内容（Node 或 Promise<Node>）], ...]；切换时才渲染，渲染过的缓存
export function tabbed(items, current, onSelect = () => {}) {
  const bar = h('div', { class: 'page-tabs', role: 'tablist' });
  const body = h('div', { class: 'page-tab-body' });
  const cache = {};
  const show = async (key) => {
    current = key;
    onSelect(key);
    bar.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.key === key));
    if (!cache[key]) {
      body.replaceChildren(h('div', { class: 'empty' }, '加载中…'));
      cache[key] = await items.find(([k]) => k === key)[2]();
    }
    if (current === key) body.replaceChildren(cache[key]);
  };
  bar.append(...items.map(([key, title]) => {
    const b = h('button', { type: 'button', role: 'tab', onclick: () => show(key) }, title);
    b.dataset.key = key;
    return b;
  }));
  show(items.some(([k]) => k === current) ? current : items[0][0]);
  return h('div', {}, bar, body);
}

// 弹窗：modal(标题, 内容, [[按钮文字, onClick(close) , class], ...])；点遮罩、右上角 × 或按 Esc 关闭
export function modal(title, body, actions = [], { wide = false } = {}) {
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  const overlay = h('div', { class: 'modal-overlay', onclick: (e) => { if (e.target === overlay) close(); } },
    h('div', { class: `modal${wide ? ' wide' : ''}`, role: 'dialog' },
      h('div', { class: 'modal-head' }, h('h3', {}, title),
        h('button', { type: 'button', class: 'link', onclick: close, title: '关闭' }, '✕')),
      h('div', { class: 'modal-body' }, body),
      actions.length ? h('div', { class: 'modal-foot' }, actions.map(([text, fn, cls]) =>
        h('button', { type: 'button', class: cls || '', onclick: () => fn(close) }, text))) : ''));
  document.addEventListener('keydown', onKey);
  document.body.append(overlay);
  return close;
}
