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
export const lines = (text) => text.split(/[\n,，]/).map((s) => s.trim()).filter(Boolean);

export const STATUS = {
  pending: '排队中', running: '执行中', success: '成功', failed: '失败', cancelled: '已取消', skipped: '跳过',
  confirmed: '已确认', rejected: '已驳回', valid: '有效', uncertain: '存疑', invalid: '无效',
  high: '严重', medium: '中等', low: '轻微',
};
export const badge = (status) => h('span', { class: `badge ${status}` }, STATUS[status] || status);

// 表格：columns = [[标题, row => 内容], ...]
export function table(columns, rows, empty = '暂无数据') {
  if (!rows.length) return h('p', { class: 'muted' }, empty);
  return h('table', {},
    h('thead', {}, h('tr', {}, columns.map(([title]) => h('th', {}, title)))),
    h('tbody', {}, rows.map((row) => h('tr', {}, columns.map(([, render]) => h('td', {}, render(row)))))));
}

export const pct = (v) => (v == null ? '-' : `${(v * 100).toFixed(0)}%`);

// 按规则统计（evaluation.rule_stats）
export const ruleTable = (rules) => table([
  ['规则', (r) => h('code', {}, r.rule_id)], ['命中', (r) => r.hits], ['交给用户', (r) => r.shown],
  ['存疑', (r) => r.uncertain], ['拦截', (r) => r.intercepted],
  ['人工确认', (r) => r.confirmed], ['人工驳回', (r) => r.rejected], ['准确率', (r) => pct(r.precision)],
], rules, '暂无数据');

// 模型成本（FindingStore.call_stats）
export const costTable = (calls) => table([
  ['层', (c) => c.layer.toUpperCase()], ['调用次数', (c) => c.calls], ['失败', (c) => c.failed],
  ['输入 tokens', (c) => c.input_tokens], ['输出 tokens', (c) => c.output_tokens], ['累计耗时', (c) => `${c.duration}s`],
], calls, '没有模型调用记录');
