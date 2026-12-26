// 扫描任务列表：筛选、分页、新建入口（管理员）；状态、名称与停止 / 删除按钮供详情页和评测页共用
import { api, badge, fmtShort, fmtTime, h, isAdmin, kpi, pageHead, table, toast } from './lib.js';
import { createPanel, taskForm } from './taskform.js';

export const RUNNING = ['pending', 'running'];

// 任务名称：老任务没有名称时用“代码仓 + 时间”
export const taskName = (t) => t.name || `${t.repo} ${fmtShort(t.created_at)}`;

// 状态：排队中且定时未到的显示“定时 + 开始时间”；已点停止、还在停下的显示“停止中”
export function statusBadge(task) {
  if (task.stopping) return h('span', { class: 'badge running' }, '停止中');
  if (task.status === 'pending' && task.scheduled_at && new Date(task.scheduled_at) > new Date()) {
    return h('span', { class: 'badge scheduled', title: `定时开始：${fmtTime(task.scheduled_at)}` },
      `定时 ${fmtShort(task.scheduled_at)}`);
  }
  return badge(task.status);
}

// 列表的筛选与分页（模块级，返回列表页时保留）
const query = { repo: '', status: '', kind: '', created_by: '', topic: '', order: 'queue', page: 1, page_size: 20 };
const ORDERS = [['queue', '按执行顺序'], ['time', '按创建时间']];
const FILTERS = ['repo', 'status', 'kind', 'created_by', 'topic'];
const KINDS = [['', '全部类型'], ['full', '全量'], ['incremental', '增量'], ['eval', '评测']];
const STATUSES = [['', '全部状态'], ['pending', '排队中 / 定时'], ['running', '执行中'], ['success', '成功'],
  ['failed', '失败'], ['cancelled', '已取消']];

function select(options, key, onChange) {
  const el = h('select', {}, options.map(([v, text]) => h('option', { value: v }, text)));
  el.value = query[key];
  el.addEventListener('change', () => { query[key] = el.value; query.page = 1; onChange(); });
  return el;
}

function pager(total, onChange) {
  const pages = Math.max(1, Math.ceil(total / query.page_size));
  const go = (n) => () => { query.page = n; onChange(); };
  const size = h('select', { class: 'small-btn' }, [10, 20, 50, 100].map((n) => h('option', { value: n }, `每页 ${n}`)));
  size.value = query.page_size;
  size.addEventListener('change', () => { query.page_size = Number(size.value) || 20; query.page = 1; onChange(); });
  return h('div', { class: 'pager' },
    h('span', { class: 'muted small' }, `共 ${total} 个任务`), h('span', { class: 'grow' }), size,
    h('button', { class: 'small-btn', disabled: query.page <= 1, onclick: go(1) }, '«'),
    h('button', { class: 'small-btn', disabled: query.page <= 1, onclick: go(query.page - 1) }, '上一页'),
    h('span', { class: 'small' }, `第 ${query.page} / ${pages} 页`),
    h('button', { class: 'small-btn', disabled: query.page >= pages, onclick: go(query.page + 1) }, '下一页'),
    h('button', { class: 'small-btn', disabled: query.page >= pages, onclick: go(pages) }, '»'));
}

// 长文本单行省略、悬停看全文；状态、类型、创建时间和按钮不换行
const clip = (text, tag = 'span') => h(tag, { class: 'clip', title: text }, text);

// 排队中的任务：调整执行顺序（插队排到最前、前移、后移一位）
function queueButtons(task, queue, refresh) {
  const index = queue.indexOf(task.id);
  if (!isAdmin() || index < 0 || queue.length < 2) return null;
  const move = (to) => async () => {
    try {
      await api(`/api/tasks/${task.id}/move`, { method: 'POST', body: { to } });
      refresh();
    } catch (err) { toast(err.message, true); }
  };
  const last = index === queue.length - 1;
  return [
    h('button', { class: 'small-btn', disabled: index === 0, title: '排到最前，下一个执行', onclick: move('top') }, '插队'),
    h('button', { class: 'small-btn', disabled: index === 0, title: '前移一位', onclick: move('up') }, '↑'),
    h('button', { class: 'small-btn', disabled: last, title: '后移一位', onclick: move('down') }, '↓'),
  ];
}

// queue：排队中任务的执行顺序（id 列表）
const taskColumns = (refresh, queue) => [
  ['任务', (t) => h('a', { href: `#/task/${t.id}`, class: 'task-name', title: t.name || t.id }, taskName(t))],
  ['状态', (t) => (queue.includes(t.id)
    ? h('span', {}, statusBadge(t), h('span', { class: 'small muted' }, ` 第 ${queue.indexOf(t.id) + 1} 位`))
    : statusBadge(t)), 'nowrap'],
  ['代码仓', (t) => clip(t.repo, 'b')],
  ['类型', (t) => (t.kind === 'incremental' ? `增量 → ${t.base_branch}` : t.eval_batch ? `评测 · 第 ${t.round} 轮` : '全量'),
    'nowrap'],
  ['分支 / commit', (t) => h('span', { class: 'clip', title: t.branch }, t.branch,
    t.commit_sha ? h('code', { class: 'muted' }, ` @ ${t.commit_sha.slice(0, 8)}`) : '')],
  ['检查主题', (t) => clip(t.topics.join('、'))],
  ['创建', (t) => h('span', { class: 'small muted' }, `${t.created_by} · ${fmtShort(t.created_at)}`), 'nowrap'],
  ['', (t) => h('span', { class: 'row-actions' }, queueButtons(t, queue, refresh), taskActions(t, refresh)), 'nowrap'],
];

export async function render(view) {
  const [repos, topics] = await Promise.all([api('/api/configs/repo'), api('/api/configs/topic')]);
  const form = isAdmin() && createPanel('新建扫描', await taskForm(async (body) => {
    const task = await api('/api/tasks', { method: 'POST', body });
    if (task.scheduled_at) { toast(`已定时：${fmtTime(task.scheduled_at)} 开始`); load(); return; }
    location.hash = `#/task/${task.id}`;
  }));
  const kpis = h('div', { class: 'kpis' });
  const filters = h('div', { class: 'filters' });
  const body = h('div', {});
  const foot = h('div', {});
  view.append(
    pageHead('扫描任务', '全量或增量扫描代码仓：L1 工具、L2 LLM 尽量多发现，L3 Agent 拦截非问题，最后交给人确认。', form && form.toggle),
    form ? form.panel : '', kpis,
    h('div', { class: 'section' },
      h('div', { class: 'section-head' }, h('h3', {}, '任务列表'), h('span', { class: 'grow' }), filters),
      h('div', { class: 'section-body flush' }, body), foot));

  async function load() {
    const params = new URLSearchParams(Object.entries(query).filter(([, v]) => v !== ''));
    const data = await api(`/api/tasks?${params}`);
    const total = Math.max(1, Math.ceil(data.total / query.page_size));
    if (query.page > total && data.total) { query.page = total; return load(); }   // 删除后当前页可能越界
    const s = data.summary;
    kpis.replaceChildren(
      kpi('全部任务', s.total, `成功 ${s.success} · 失败 ${s.failed}`),
      kpi('执行中', s.running, `排队 ${s.queued}`, 'var(--info)'),
      kpi('定时等待', s.scheduled, s.next_scheduled ? `下一个 ${fmtShort(s.next_scheduled)}` : '没有定时任务', '#6a4ce2'),
      kpi('评测任务', s.evals, '同一 commit 重复执行，看稳定性'));
    const active = FILTERS.some((k) => query[k]);
    const clear = () => {
      FILTERS.forEach((k) => { query[k] = ''; });
      query.page = 1;
      load();
    };
    filters.replaceChildren(
      select([['', '全部代码仓'], ...repos.map((r) => [r.name, r.name])], 'repo', load),
      select(STATUSES, 'status', load),
      select(KINDS, 'kind', load),
      select([['', '全部创建人'], ...s.creators.map((c) => [c, c])], 'created_by', load),
      select([['', '全部主题'], ...topics.map((t) => [t.name, t.body.title || t.name])], 'topic', load),
      select(ORDERS, 'order', load),
      active ? h('button', { class: 'link', onclick: clear }, '清除筛选') : '');
    body.replaceChildren(table(taskColumns(load, data.queue), data.items,
      active ? '没有符合条件的任务' : '还没有扫描任务'));
    foot.replaceChildren(data.total ? pager(data.total, load) : '');
  }
  await load();
}

// 管理员的停止 / 删除按钮（列表和详情共用）
export function taskActions(task, done) {
  if (!isAdmin()) return null;
  if (RUNNING.includes(task.status)) {
    return h('button', { class: 'danger small-btn', onclick: async (e) => {
      e.preventDefault();
      if (!confirm('停止这个任务？正在运行的编译、工具和模型调用会立即结束，几秒内停下。')) return;
      try {
        await api(`/api/tasks/${task.id}/cancel`, { method: 'POST' });
        toast('已请求停止');
        done();
      } catch (err) { toast(err.message, true); }
    } }, '停止');
  }
  return h('button', { class: 'danger small-btn', onclick: async (e) => {
    e.preventDefault();
    if (!confirm(`删除任务“${taskName(task)}”？问题列表和执行记录会一并删除（人工结论按问题保留）。`)) return;
    try {
      await api(`/api/tasks/${task.id}`, { method: 'DELETE' });
      toast('已删除');
      done(true);
    } catch (err) { toast(err.message, true); }
  } }, '删除');
}
