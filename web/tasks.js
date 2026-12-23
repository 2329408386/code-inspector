// 扫描任务：列表、新建（管理员）、详情（阶段漏斗 + 执行过程 + 问题 + 人工判断）
import { api, badge, fmtTime, h, isAdmin, lines, pct, table, toast } from './lib.js';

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
    ['', (t) => taskActions(t, () => { view.replaceChildren(); render(view); })],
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

const STAGES = [['prepare', '准备代码'], ['l1', 'L1 工具扫描'], ['slicing', '代码切片'], ['l2', 'L2 LLM 直扫'], ['dedup', '归一去重'], ['l3', 'L3 判别']];
const STAGE_TITLE = Object.fromEntries(STAGES);
const RUNNING = ['pending', 'running'];
const topicCache = {};

async function rejectReasons(topic) {
  if (!topicCache[topic]) {
    topicCache[topic] = api(`/api/configs/topic/${encodeURIComponent(topic)}`).then((d) => d.body.reject_reasons).catch(() => ['其他']);
  }
  return topicCache[topic];
}

// 管理员的停止 / 删除按钮（列表和详情共用）
export function taskActions(task, done) {
  if (!isAdmin()) return null;
  if (RUNNING.includes(task.status)) {
    return h('button', { class: 'danger small-btn', onclick: async (e) => {
      e.preventDefault();
      if (!confirm('停止这个任务？执行中的任务会在当前步骤结束后停止。')) return;
      try { await api(`/api/tasks/${task.id}/cancel`, { method: 'POST' }); toast('已请求停止'); done(); } catch (err) { toast(err.message, true); }
    } }, '停止');
  }
  return h('button', { class: 'danger small-btn', onclick: async (e) => {
    e.preventDefault();
    if (!confirm(`删除任务 ${task.id.slice(0, 8)}？问题列表和执行记录会一并删除（人工结论按问题保留）。`)) return;
    try { await api(`/api/tasks/${task.id}`, { method: 'DELETE' }); toast('已删除'); done(true); } catch (err) { toast(err.message, true); }
  } }, '删除');
}

const shortPath = (file) => file.split('/').pop();

function codeLink(template, commit, file, line) {
  const text = `${shortPath(file)}:${line}`;
  const attrs = { title: `${file}:${line}` };
  if (!template) return h('code', attrs, text);
  const url = template.replaceAll('{commit}', commit).replaceAll('{file}', file).replaceAll('{line}', line);
  return h('a', { ...attrs, href: url, target: '_blank', rel: 'noopener' }, h('code', {}, text));
}

function reviewBox(issue, onDone) {
  if (issue.review_decision) {
    return h('div', { class: 'review-done' }, badge(issue.review_decision),
      h('span', { class: 'small muted' }, [issue.review_reason, issue.review_comment, issue.reviewer].filter(Boolean).join(' · ')));
  }
  const reason = h('select', { class: 'small-btn' }, h('option', { value: '' }, '驳回原因…'));
  rejectReasons(issue.topic).then((list) => list.forEach((r) => reason.append(h('option', { value: r }, r))));
  const submit = (decision) => async () => {
    try {
      await api(`/api/issues/${issue.fingerprint}/review`, { method: 'POST', body: { decision, reason: reason.value } });
      Object.assign(issue, { review_decision: decision, review_reason: decision === 'rejected' ? reason.value : '' });
      onDone();
    } catch (err) { toast(err.message, true); }
  };
  return h('div', { class: 'review' },
    h('button', { class: 'small-btn ok', onclick: submit('confirmed') }, '确认'), reason,
    h('button', { class: 'small-btn danger', onclick: submit('rejected') }, '驳回'));
}

// 标题和说明优先显示 L3 读过代码后改写的中文版本；L1 / L2 的原文折叠在“原始报告”里
function issueCard(issue, link, onReviewed) {
  const evidence = issue.evidence || [];
  const original = issue.original || {};
  const duplicates = issue.duplicates || [];
  return h('div', { class: 'issue' },
    h('div', { class: 'issue-head' },
      h('div', { class: 'issue-title' },
        issue.verdict ? badge(issue.verdict) : h('span', { class: 'badge' }, issue.existing ? '存量' : '未判别'),
        issue.severity && badge(issue.severity),
        issue.audit && h('span', { class: 'badge info' }, '抽查'),
        h('b', {}, issue.title)),
      reviewBox(issue, onReviewed)),
    h('div', { class: 'issue-meta small' },
      link(issue.file, issue.line), issue.method && h('span', {}, issue.method),
      h('span', { class: 'muted' }, issue.sources.join(' + ')), h('span', { class: 'muted' }, issue.rule_ids.join(', '))),
    issue.reason && h('div', { class: 'issue-reason' }, issue.reason),
    duplicates.length > 0 && h('div', { class: 'duplicates' }, '同一根因，也出现在：',
      duplicates.map((d) => h('span', {}, link(d.file, d.line), d.method ? `${d.method} ` : ''))),
    original.title && h('details', { class: 'evidence' }, h('summary', {}, '原始报告（L1 / L2）'),
      h('div', { class: 'small' }, h('b', {}, original.title)), h('div', { class: 'small muted' }, original.reason)),
    issue.verdict && h('div', { class: 'l3' },
      h('div', {}, h('span', { class: 'label' }, 'L3 结论'), issue.verdict_reason),
      issue.scenario && h('div', { class: 'scenario' }, h('span', { class: 'label' }, '触发场景'), issue.scenario),
      issue.fix && h('div', { class: 'fix' }, h('span', { class: 'label' }, '修改建议'), issue.fix),
      evidence.length > 0 && h('details', { class: 'evidence' }, h('summary', {}, `证据 ${evidence.length} 条 · ${issue.verdict_model}`),
        h('ul', {}, evidence.map((e) => h('li', {}, e.file ? link(e.file, e.line || 1) : '', ' ', e.note))))));
}

const FILTERS = [
  ['shown', '问题', (i) => i.group === 'shown'],
  ['uncertain', '存疑', (i) => i.group === 'uncertain'],
  ['intercepted', '已拦截', (i) => i.group === 'intercepted'],
  ['existing', '存量', (i) => i.group === 'existing'],
  ['all', '全部', () => true],
];
const FILTER_HELP = {
  shown: 'L3 确认有效、能说清触发场景的问题，按严重程度排序，请逐个确认或驳回。',
  uncertain: 'L3 查过仍无法确认（或判别失败）的问题，可按需查看。',
  intercepted: 'L3 判为无效、已拦截的问题。标“抽查”的约占 10%，请复核，用来统计误拦截。',
  existing: '增量扫描中，上次全量扫描已报出的问题，不再提示。',
  all: '',
};
let currentFilter = 'shown';
const SEVERITY_ORDER = { high: 0, medium: 1, low: 2 };   // 问题按严重程度排序，同级保持文件、行号顺序

function infoCard(task) {
  const item = (k, v) => v && h('div', {}, h('div', { class: 'small muted' }, k), h('div', {}, v));
  const seconds = task.started_at && task.finished_at ? Math.round((new Date(task.finished_at) - new Date(task.started_at)) / 1000) : null;
  return h('div', { class: 'card info-grid' },
    item('代码仓', task.repo),
    item('分支', `${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 10) : ''}`),
    item('类型', task.kind === 'incremental' ? `增量（对比 ${task.base_branch}）` : '全量'),
    item('检查主题', task.topics.join('、')),
    item('扫描范围', h('span', { class: 'small' }, [task.include.join(', ') || '整仓', task.exclude.length ? `排除 ${task.exclude.join(', ')}` : ''].filter(Boolean).join('；'))),
    item('创建', `${task.created_by} · ${fmtTime(task.created_at)}`),
    item('耗时', seconds != null ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
      : task.started_at ? '执行中' : RUNNING.includes(task.status) ? '排队中' : '未开始'),
    item('配置版本', `#${task.config_revision}`));
}

// 进度条：L2、L3 按已完成的调用 / 会话数显示百分比
function progressBar(p) {
  const percent = p.total ? Math.floor((p.done / p.total) * 100) : 0;
  return h('div', { class: 'progress' },
    h('div', { class: 'progress-track' }, h('div', { class: 'progress-fill', style: `width:${percent}%` })),
    h('span', { class: 'small' }, `${percent}%（${p.done} / ${p.total}${p.stage === 'l3' ? ' 次会话' : ' 次调用'}）`));
}

// 各阶段进度：已完成的显示结果，执行中的标出当前阶段（L2、L3 带进度条）
function progressTable(task, events, live) {
  const done = Object.fromEntries(events.map((e) => [e.stage, e]));
  const current = RUNNING.includes(task.status) ? STAGES.find(([name]) => !done[name])?.[0] : null;
  return table([
    ['阶段', ([name]) => STAGE_TITLE[name]],
    ['状态', ([name]) => (done[name] ? badge(done[name].status) : name === current
      ? h('span', { class: 'badge running' }, task.status === 'pending' ? '排队中' : '进行中') : h('span', { class: 'muted small' }, '等待'))],
    ['结果', ([name]) => (name === current && live?.stage === name ? progressBar(live)
      : h('span', { class: 'small' }, done[name]?.message || ''))],
    ['耗时', ([name]) => (done[name]?.duration != null ? `${done[name].duration}s` : '')],
  ], STAGES);
}

export async function renderDetail(view, id) {
  const route = `#/task/${id}`;
  const detail = await api(`/api/tasks/${id}`);
  const { task } = detail;
  const reload = (deleted) => {
    if (deleted === true) { location.hash = '#/tasks'; return; }
    if (location.hash === route) { view.replaceChildren(); renderDetail(view, id); }
  };
  const status = h('span', {}, badge(task.status));
  view.append(h('div', { class: 'row' },
    h('h2', { class: 'grow' }, `扫描任务 ${task.id.slice(0, 8)} `, status), taskActions(task, reload)),
  infoCard(task),
  task.error ? h('div', { class: 'card error-box' }, task.error) : '');

  const progress = h('div', {}, progressTable(task, detail.events, detail.progress));
  const costLine = (calls) => (calls.length ? h('p', { class: 'small muted', style: 'margin:10px 0 0' }, calls.map((c) =>
    `${c.layer.toUpperCase()}：${c.calls} 次调用（失败 ${c.failed}），输入 ${c.input_tokens} / 输出 ${c.output_tokens} tokens，累计 ${c.duration}s`).join('；')) : '');
  const cost = h('div', {}, costLine(detail.calls));

  if (RUNNING.includes(task.status)) {
    // 执行中：只轮询并原地更新进度，不重绘整页；结束后整页刷新一次
    view.append(h('h3', {}, '执行进度'), h('div', { class: 'card' }, progress, cost),
      h('p', { class: 'muted small' }, '任务结束后显示问题列表。本页每 3 秒自动更新进度。'));
    const poll = async () => {
      if (location.hash !== route) return;
      try {
        const d = await api(`/api/tasks/${id}`);
        if (!RUNNING.includes(d.task.status)) { reload(); return; }
        status.replaceChildren(badge(d.task.status));
        progress.replaceChildren(progressTable(d.task, d.events, d.progress));
        cost.replaceChildren(costLine(d.calls));
      } catch { /* 网络抖动时下次再试 */ }
      setTimeout(poll, 3000);
    };
    setTimeout(poll, 3000);
    return;
  }

  if (!task.started_at) return;                     // 排队中就被停止：没有执行记录和问题
  const link = (file, line) => codeLink(detail.browse_url, task.commit_sha, file, line);
  const funnel = h('div', {}, funnelCard(detail.stats));
  view.append(h('h3', {}, '各阶段'), funnel,
    h('details', { class: 'card' }, h('summary', {}, '执行过程与模型调用'), h('div', { style: 'margin-top:12px' }, progress, cost)));

  const issues = await api(`/api/tasks/${id}/issues`);
  const list = h('div', { class: 'issues' });
  const tabs = h('div', { class: 'tabs' });
  const help = h('p', { class: 'small muted' });
  const onReviewed = async () => {
    show();
    funnel.replaceChildren(funnelCard((await api(`/api/tasks/${id}`)).stats));
  };
  const show = () => {
    const match = FILTERS.find(([key]) => key === currentFilter)[2];
    tabs.replaceChildren(...FILTERS.map(([key, title, f]) => h('button', {
      class: key === currentFilter ? 'active' : '', onclick: () => { currentFilter = key; show(); },
    }, `${title}（${issues.filter(f).length}）`)));
    help.textContent = FILTER_HELP[currentFilter];
    const rows = issues.filter(match).sort((a, b) => (SEVERITY_ORDER[a.severity] ?? 3) - (SEVERITY_ORDER[b.severity] ?? 3));
    list.replaceChildren(...(rows.length ? rows.map((i) => issueCard(i, link, onReviewed)) : [h('div', { class: 'card muted' }, '没有问题')]));
  };
  show();
  view.append(h('h3', {}, '问题'), tabs, help, list);
}
