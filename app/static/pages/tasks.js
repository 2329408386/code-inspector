// 扫描任务：列表、新建（管理员）、详情（阶段事件 + 问题 + 人工判断）
import { api, badge, fmtTime, h, isAdmin, lines, table, toast } from '../lib.js';

export async function taskForm(onSubmit, { withRounds = false } = {}) {
  const [repos, presets, rulesets] = await Promise.all([
    api('/api/configs/repo'), api('/api/configs/scan_preset'), api('/api/configs/ruleset'),
  ]);
  const kind = h('select', {}, h('option', { value: 'full' }, '全量'), h('option', { value: 'incremental' }, '增量'));
  const base = h('input', { placeholder: '如 master' });
  const baseLabel = h('label', { hidden: true }, '目标分支（增量对比）', base);
  kind.addEventListener('change', () => { baseLabel.hidden = kind.value !== 'incremental'; });
  const preset = h('select', {}, h('option', { value: '' }, '不使用模板'), presets.map((p) => h('option', { value: p.name }, p.name)));
  const repo = h('select', {}, h('option', { value: '' }, '选择代码仓'), repos.map((r) => h('option', { value: r.name }, r.name)));
  const branch = h('input', { placeholder: '默认分支' });
  const commit = h('input', { placeholder: '可选，精确到 commit' });
  const include = h('textarea', { rows: 2, placeholder: '每行一个，如 order/；为空表示整仓' });
  const exclude = h('textarea', { rows: 2, placeholder: '如 **/test/**' });
  const ruleset = h('select', { multiple: true, size: 3 }, rulesets.map((r) => h('option', { value: r.name }, r.name)));
  const rounds = h('input', { type: 'number', min: 2, max: 10, value: 3, style: 'width:90px' });
  const button = h('button', { class: 'primary', type: 'submit' }, withRounds ? '开始评测' : '开始扫描');
  return h('form', {
    class: 'card',
    onsubmit: async (event) => {
      event.preventDefault();
      button.disabled = true;
      try {
        await onSubmit({
          kind: withRounds ? 'full' : kind.value, base_branch: base.value.trim(), preset: preset.value, repo: repo.value, branch: branch.value.trim(), commit_sha: commit.value.trim(),
          include: lines(include.value), exclude: lines(exclude.value),
          rulesets: [...ruleset.selectedOptions].map((o) => o.value),
          ...(withRounds ? { rounds: Number(rounds.value) } : {}),
        });
      } catch (err) {
        toast(err.message, true);
      } finally {
        button.disabled = false;
      }
    },
  },
  h('h3', { style: 'margin-top:0' }, withRounds ? '新建评测（同一全量任务重复执行 N 轮）' : '新建扫描'),
  h('div', { class: 'row' },
    !withRounds && h('label', {}, '类型', kind),
    h('label', {}, '扫描模板', preset), h('label', {}, '代码仓', repo), h('label', {}, '分支', branch),
    h('label', {}, 'commit', commit), !withRounds && baseLabel, withRounds && h('label', {}, '轮数', rounds)),
  h('div', { class: 'row', style: 'margin-top:10px;align-items:flex-start' },
    h('label', { class: 'grow' }, '包含目录', include), h('label', { class: 'grow' }, '排除目录', exclude),
    h('label', {}, '规则集（不选则按绑定）', ruleset)),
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
    ['目录', (t) => t.include.join(', ') || '整仓'],
    ['状态', (t) => badge(t.status)],
    ['配置版本', (t) => `#${t.config_revision}`],
    ['创建', (t) => `${t.created_by} · ${fmtTime(t.created_at)}`],
  ], tasks, '还没有扫描任务')));
}

const STAGES = { prepare: '准备代码', l1: 'L1 工具扫描', slicing: '代码切片', l2: 'L2 LLM 直扫', dedup: '归一去重', l3: 'L3 有效性判别' };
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
    badge(issue.verdict),
    h('div', { class: 'small' }, issue.verdict_reason),
    issue.evidence.length > 0 && h('ul', { class: 'evidence' }, issue.evidence.map((e) => h('li', {},
      e.file ? link(e.file, e.line || 1) : '', ' ', e.note))),
    issue.fix && h('div', { class: 'small fix' }, '建议：', issue.fix),
    h('div', { class: 'small muted' }, issue.verdict_model));
}

const FILTERS = [['review', '待复核'], ['all', '全部'], ['invalid', 'L3 判无效'], ['existing', '存量']];
let currentFilter = 'review';

export async function renderDetail(view, id) {
  const { task, events, counts, calls, browse_url: browse } = await api(`/api/tasks/${id}`);
  const refresh = () => { if (location.hash === `#/task/${id}`) { view.replaceChildren(); renderDetail(view, id); } };
  const running = task.status === 'pending' || task.status === 'running';
  const link = (file, line) => codeLink(browse, task.commit_sha, file, line);

  view.append(h('div', { class: 'row' },
    h('h2', { class: 'grow' }, `扫描任务 ${task.id.slice(0, 8)} `, badge(task.status)),
    running && isAdmin() && h('button', { class: 'danger', onclick: async () => { await api(`/api/tasks/${id}/cancel`, { method: 'POST' }); refresh(); } }, '取消')));
  view.append(h('div', { class: 'card' }, table([
    ['类型', () => (task.kind === 'incremental' ? `增量（对比 ${task.base_branch} @ ${task.base_sha.slice(0, 8) || '-'}）` : '全量')],
    ['代码仓', () => task.repo], ['分支', () => task.branch], ['commit', () => task.commit_sha || '-'],
    ['包含目录', () => task.include.join(', ') || '整仓'], ['排除目录', () => task.exclude.join(', ') || '-'],
    ['规则集', () => task.rulesets.join(', ') || '按绑定'], ['配置版本', () => `#${task.config_revision}`],
    ['候选 / 问题', () => `${counts.candidates} / ${counts.issues}`],
  ], [task]), task.error && h('p', { style: 'color:var(--bad)' }, task.error)));

  view.append(h('h3', {}, '执行过程'), h('div', { class: 'card' }, table([
    ['阶段', (e) => STAGES[e.stage] || e.stage], ['状态', (e) => badge(e.status)], ['结果', (e) => e.message],
    ['耗时', (e) => (e.duration != null ? `${e.duration}s` : '')], ['时间', (e) => fmtTime(e.created_at)],
  ], events, '尚未开始'),
  calls.length > 0 && h('p', { class: 'small muted', style: 'margin-bottom:0' }, calls.map((c) =>
    `${c.layer.toUpperCase()}：${c.calls} 次调用（失败 ${c.failed}），输入 ${c.input_tokens} / 输出 ${c.output_tokens} tokens，累计 ${c.duration}s`).join('；'))));

  const issues = await api(`/api/tasks/${id}/issues`);
  const match = {
    review: (i) => i.needs_review, all: () => true, invalid: (i) => i.verdict === 'invalid', existing: (i) => i.existing,
  };
  const body = h('div', { class: 'card' });
  const tabs = h('div', { class: 'tabs' });
  const show = () => {
    tabs.replaceChildren(...FILTERS.map(([key, title]) => h('button', {
      class: key === currentFilter ? 'active' : '', onclick: () => { currentFilter = key; show(); },
    }, `${title}（${issues.filter(match[key]).length}）`)));
    body.replaceChildren(table([
      ['位置', (i) => h('div', {}, link(i.file, i.line), h('div', { class: 'small muted' }, i.method))],
      ['问题', (i) => h('div', {}, h('b', {}, i.title), h('div', { class: 'small' }, i.reason))],
      ['来源', (i) => h('div', { class: 'small' }, i.sources.join(', '), h('div', { class: 'muted' }, i.rule_ids.join(', ')))],
      ['L3 结论', (i) => verdictCell(i, link)],
      ['人工判断', (i) => reviewCell(i, refresh)],
    ], issues.filter(match[currentFilter]), '没有问题'));
  };
  show();
  view.append(h('h3', {}, `问题（${issues.length}）`),
    h('p', { class: 'small muted' }, 'L3 判为有效或存疑的问题全部需要复核；判为无效的按指纹抽查约 10%；存量问题不再提示。'),
    tabs, body);

  if (running) setTimeout(refresh, 3000);
}
