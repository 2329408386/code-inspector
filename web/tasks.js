// 扫描任务：列表、新建（管理员）、详情（阶段漏斗 + 执行过程 + 问题 + 人工判断）
import { api, badge, fmtTime, h, isAdmin, lines, table, toast } from './lib.js';

export const pct = (v) => (v == null ? '-' : `${(v * 100).toFixed(0)}%`);

// 新建扫描 / 评测的表单。选代码仓后带出它的默认检查主题和目录，可临时修改。
export async function taskForm(onSubmit, { withRounds = false } = {}) {
  const [repos, topics] = await Promise.all([api('/api/configs/repo'), api('/api/configs/topic')]);
  if (!repos.length) {
    return h('div', { class: 'card' }, h('p', { class: 'muted' }, '还没有代码仓，请先到', h('a', { href: '#/configs' }, '配置中心'), '添加。'));
  }
  const kind = h('select', {}, h('option', { value: 'full' }, '全量扫描'), h('option', { value: 'incremental' }, '增量扫描（对比目标分支）'));
  const repo = h('select', {}, repos.map((r) => h('option', { value: r.name }, r.name)));
  const branch = h('input', {});
  const base = h('input', { placeholder: '如 master' });
  const baseLabel = h('label', { hidden: true }, '目标分支', base);
  const commit = h('input', { placeholder: '可选，不填则用分支最新提交' });
  const include = h('textarea', { rows: 2, placeholder: '每行一个，留空表示整仓' });
  const exclude = h('textarea', { rows: 2, placeholder: '如 **/test/**' });
  const topicBoxes = topics.map((t) => [t.name, h('input', { type: 'checkbox' })]);
  const rounds = h('input', { type: 'number', min: 2, max: 10, value: 3, style: 'width:90px' });
  const button = h('button', { class: 'primary', type: 'submit' }, withRounds ? '开始评测' : '开始扫描');

  const fill = () => {
    const r = repos.find((x) => x.name === repo.value).body;
    branch.placeholder = `默认 ${r.default_branch}`;
    include.value = (r.include || []).join('\n');
    exclude.value = (r.exclude || []).join('\n');
    topicBoxes.forEach(([name, box]) => { box.checked = (r.topics || []).includes(name); });
  };
  repo.addEventListener('change', fill);
  kind.addEventListener('change', () => { baseLabel.hidden = kind.value !== 'incremental'; });
  fill();

  return h('form', {
    class: 'card',
    onsubmit: async (event) => {
      event.preventDefault();
      button.disabled = true;
      try {
        await onSubmit({
          kind: withRounds ? 'full' : kind.value, repo: repo.value, branch: branch.value.trim(), commit_sha: commit.value.trim(),
          base_branch: base.value.trim(), include: lines(include.value), exclude: lines(exclude.value),
          topics: topicBoxes.filter(([, box]) => box.checked).map(([name]) => name),
          ...(withRounds ? { rounds: Number(rounds.value) } : {}),
        });
      } catch (err) {
        toast(err.message, true);
      } finally {
        button.disabled = false;
      }
    },
  },
  h('h3', { style: 'margin-top:0' }, withRounds ? '新建评测（同一全量任务重复执行 N 轮，看结果是否稳定）' : '新建扫描'),
  h('div', { class: 'row' },
    !withRounds && h('label', {}, '类型', kind), h('label', {}, '代码仓', repo), h('label', {}, '分支', branch),
    !withRounds && baseLabel, withRounds && h('label', {}, '轮数', rounds),
    h('label', {}, '检查主题', h('div', { class: 'checks' }, topicBoxes.map(([name, box]) => h('label', { class: 'check' }, box, name))))),
  h('div', { class: 'row', style: 'margin-top:10px;align-items:flex-start' },
    h('label', { class: 'grow' }, '扫描目录', include), h('label', { class: 'grow' }, '排除目录', exclude), h('label', {}, 'commit', commit)),
  h('div', { style: 'margin-top:12px' }, button));
}

export async function render(view) {
  view.append(h('h2', {}, '扫描任务'));
  if (isAdmin()) {
    view.append(await taskForm(async (body) => {
      const task = await api('/api/tasks', { method: 'POST', body });
      location.hash = `#/task/${task.id}`;
    }));
  }
  const tasks = await api('/api/tasks');
  view.append(h('div', { class: 'card' }, table([
    ['任务', (t) => h('a', { href: `#/task/${t.id}` }, t.id.slice(0, 8))],
    ['类型', (t) => (t.kind === 'incremental' ? `增量 → ${t.base_branch}` : '全量')],
    ['代码仓', (t) => t.repo],
    ['分支 / commit', (t) => `${t.branch}${t.commit_sha ? ' @ ' + t.commit_sha.slice(0, 8) : ''}`],
    ['检查主题', (t) => t.topics.join('、')],
    ['状态', (t) => badge(t.status)],
    ['创建', (t) => `${t.created_by} · ${fmtTime(t.created_at)}`],
  ], tasks, '还没有扫描任务')));
}

// ---------------------------------------------------------------- 阶段漏斗（任务详情和统计页共用）

function stage(title, main, ...notes) {
  return h('div', { class: 'stage' }, h('div', { class: 'stage-title' }, title), h('div', { class: 'stage-main' }, main),
    notes.filter(Boolean).map((n) => h('div', { class: 'small muted' }, n)));
}

const decided = (d) => (d.confirmed + d.rejected ? `人工确认 ${d.confirmed}，驳回 ${d.rejected}` : '尚无人工结论');

export function funnelCard(s) {
  const tools = Object.entries(s.l1.by_tool).map(([k, v]) => `${k} ${v}`).join('，');
  const review = s.review;
  return h('div', { class: 'card' },
    h('div', { class: 'funnel' },
      stage('L1 工具扫描', `${s.l1.candidates} 条`, tools, `去重后 ${s.l1.issues} 个，其中只有 L1 发现 ${s.l1.only} 个`),
      stage('L2 LLM 直扫', `${s.l2.candidates} 条`, `去重后 ${s.l2.issues} 个，其中只有 L2 发现 ${s.l2.only} 个`),
      stage('归一去重', `${s.merged.new} 个问题`, `L1、L2 都发现 ${s.merged.both} 个`, s.merged.existing ? `另有存量 ${s.merged.existing} 个（不再提示）` : ''),
      stage('L3 判别', `拦截 ${s.l3.intercepted} 个`, `拦截率 ${pct(s.l3.intercept_rate)}`, `存疑 ${s.l3.uncertain} 个`),
      stage('交给用户', `${s.l3.shown} 个`, decided(review.shown), review.shown.precision != null ? `准确率 ${pct(review.shown.precision)}` : '')),
    h('div', { class: 'small muted', style: 'margin-top:10px' },
      `拦截抽查：抽出 ${review.audited.total} 个，已复核 ${review.audited.confirmed + review.audited.rejected} 个，误拦截 ${review.audited.confirmed} 个`,
      s.confirmed_by.l1_only + s.confirmed_by.l2_only + s.confirmed_by.both
        ? `；人工确认的问题中，只有 L1 发现 ${s.confirmed_by.l1_only} 个，只有 L2 发现 ${s.confirmed_by.l2_only} 个，两者都发现 ${s.confirmed_by.both} 个` : ''));
}

// ---------------------------------------------------------------- 任务详情

const STAGES = { prepare: '准备代码', l1: 'L1 工具扫描', slicing: '代码切片', l2: 'L2 LLM 直扫', dedup: '归一去重', l3: 'L3 判别' };
const topicCache = {};

async function rejectReasons(topic) {
  if (!topicCache[topic]) {
    topicCache[topic] = api(`/api/configs/topic/${encodeURIComponent(topic)}`).then((d) => d.body.reject_reasons).catch(() => ['其他']);
  }
  return topicCache[topic];
}

function reviewCell(issue, refresh) {
  if (issue.review_decision) {
    return h('div', {}, badge(issue.review_decision),
      h('div', { class: 'small muted' }, [issue.review_reason, issue.review_comment, issue.reviewer].filter(Boolean).join(' · ')));
  }
  const reason = h('select', {}, h('option', { value: '' }, '驳回原因'));
  rejectReasons(issue.topic).then((list) => list.forEach((r) => reason.append(h('option', { value: r }, r))));
  const submit = (decision) => async () => {
    try {
      await api(`/api/issues/${issue.fingerprint}/review`, { method: 'POST', body: { decision, reason: reason.value } });
      refresh();
    } catch (err) { toast(err.message, true); }
  };
  return h('div', { class: 'row' },
    h('button', { onclick: submit('confirmed') }, '确认'), reason, h('button', { class: 'danger', onclick: submit('rejected') }, '驳回'));
}

function codeLink(template, commit, file, line) {
  const text = `${file}:${line}`;
  if (!template) return h('code', {}, text);
  const url = template.replaceAll('{commit}', commit).replaceAll('{file}', file).replaceAll('{line}', line);
  return h('a', { href: url, target: '_blank', rel: 'noopener' }, h('code', {}, text));
}

function verdictCell(issue, link) {
  if (!issue.verdict) return h('span', { class: 'muted small' }, issue.existing ? '存量' : '未判别');
  return h('div', {},
    badge(issue.verdict), issue.audit && h('span', { class: 'badge info', style: 'margin-left:6px' }, '抽查'),
    h('div', { class: 'small' }, issue.verdict_reason),
    issue.scenario && h('div', { class: 'small scenario' }, '触发场景：', issue.scenario),
    issue.evidence.length > 0 && h('ul', { class: 'evidence' }, issue.evidence.map((e) => h('li', {},
      e.file ? link(e.file, e.line || 1) : '', ' ', e.note))),
    issue.fix && h('div', { class: 'small fix' }, '建议：', issue.fix),
    h('div', { class: 'small muted' }, issue.verdict_model));
}

const FILTERS = [
  ['shown', '问题', (i) => i.group === 'shown'],
  ['uncertain', '存疑', (i) => i.group === 'uncertain'],
  ['intercepted', '已拦截', (i) => i.group === 'intercepted'],
  ['existing', '存量', (i) => i.group === 'existing'],
  ['all', '全部', () => true],
];
const FILTER_HELP = {
  shown: 'L3 确认有效、能说清触发场景的问题，请逐个确认或驳回。',
  uncertain: 'L3 查过仍无法确认（或判别失败）的问题，可按需查看。',
  intercepted: 'L3 判为无效、已拦截的问题。标“抽查”的约占 10%，请复核，用来统计误拦截。',
  existing: '增量扫描中，上次全量扫描已报出的问题，不再提示。',
  all: '',
};
let currentFilter = 'shown';

export async function renderDetail(view, id) {
  const { task, events, stats, calls, browse_url: browse } = await api(`/api/tasks/${id}`);
  const refresh = () => { if (location.hash === `#/task/${id}`) { view.replaceChildren(); renderDetail(view, id); } };
  const running = task.status === 'pending' || task.status === 'running';
  const link = (file, line) => codeLink(browse, task.commit_sha, file, line);

  view.append(h('div', { class: 'row' },
    h('h2', { class: 'grow' }, `扫描任务 ${task.id.slice(0, 8)} `, badge(task.status)),
    running && isAdmin() && h('button', { class: 'danger', onclick: async () => { await api(`/api/tasks/${id}/cancel`, { method: 'POST' }); refresh(); } }, '取消')));
  view.append(h('p', { class: 'muted' },
    `${task.kind === 'incremental' ? `增量（对比 ${task.base_branch}${task.base_sha ? ' @ ' + task.base_sha.slice(0, 8) : ''}）` : '全量'} · `,
    `${task.repo} · ${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 10) : ''} · `,
    `${task.include.join(', ') || '整仓'}${task.exclude.length ? `（排除 ${task.exclude.join(', ')}）` : ''} · `,
    `检查主题 ${task.topics.join('、')} · 配置版本 #${task.config_revision}`),
  task.error ? h('p', { style: 'color:var(--bad)' }, task.error) : '');

  view.append(h('h3', {}, '各阶段'), funnelCard(stats));

  view.append(h('details', { class: 'card' }, h('summary', {}, '执行过程与模型调用'),
    table([
      ['阶段', (e) => STAGES[e.stage] || e.stage], ['状态', (e) => badge(e.status)], ['结果', (e) => e.message],
      ['耗时', (e) => (e.duration != null ? `${e.duration}s` : '')], ['时间', (e) => fmtTime(e.created_at)],
    ], events, '尚未开始'),
    calls.length > 0 && h('p', { class: 'small muted', style: 'margin-bottom:0' }, calls.map((c) =>
      `${c.layer.toUpperCase()}：${c.calls} 次调用（失败 ${c.failed}），输入 ${c.input_tokens} / 输出 ${c.output_tokens} tokens，累计 ${c.duration}s`).join('；'))));

  const issues = await api(`/api/tasks/${id}/issues`);
  const body = h('div', { class: 'card' });
  const tabs = h('div', { class: 'tabs' });
  const help = h('p', { class: 'small muted' });
  const show = () => {
    const match = FILTERS.find(([key]) => key === currentFilter)[2];
    tabs.replaceChildren(...FILTERS.map(([key, title, f]) => h('button', {
      class: key === currentFilter ? 'active' : '', onclick: () => { currentFilter = key; show(); },
    }, `${title}（${issues.filter(f).length}）`)));
    help.textContent = FILTER_HELP[currentFilter];
    body.replaceChildren(table([
      ['位置', (i) => h('div', {}, link(i.file, i.line), h('div', { class: 'small muted' }, i.method))],
      ['问题', (i) => h('div', {}, h('b', {}, i.title), h('div', { class: 'small' }, i.reason))],
      ['来源', (i) => h('div', { class: 'small' }, i.sources.join(', '), h('div', { class: 'muted' }, i.rule_ids.join(', ')))],
      ['L3 结论', (i) => verdictCell(i, link)],
      ['人工判断', (i) => reviewCell(i, refresh)],
    ], issues.filter(match), '没有问题'));
  };
  show();
  view.append(h('h3', {}, '问题'), tabs, help, body);

  if (running) setTimeout(refresh, 3000);
}
