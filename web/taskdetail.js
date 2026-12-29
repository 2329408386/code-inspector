// 任务详情：阶段漏斗、执行过程、问题列表与人工判断；阶段漏斗与三个比例也供统计页使用
import { candidatesModal, dedupModal, exportModal } from './findings.js';
import { api, badge, fmtTime, h, kpi, pageHead, pct, section, table, toast } from './lib.js';
import { L2_STYLES, LAYERS, SLICINGS } from './taskform.js';
import { RUNNING, statusBadge, taskActions, taskName } from './tasks.js';

// ---------------------------------------------------------------- 阶段漏斗（任务详情和统计页共用）

function stage(title, main, ...notes) {
  return h('div', { class: 'stage' },
    h('div', { class: 'stage-title' }, title), h('div', { class: 'stage-main' }, main),
    notes.filter(Boolean).map((n) => h('div', { class: 'small muted' }, n)));
}

const decided = (d) => (d.confirmed + d.rejected ? `人工确认 ${d.confirmed}，驳回 ${d.rejected}` : '尚无人工结论');

// 三个比例（evaluation.rates）：颜色与统计页折线一致
export function rateKpis(r) {
  return [
    kpi('L1 拦截率', pct(r.l1_intercept), `L1 发现 ${r.l1_found} 个，L3 拦截 ${r.l1_intercepted} 个`, 'var(--series-1)'),
    kpi('L2 拦截率', pct(r.l2_intercept), `L2 发现 ${r.l2_found} 个，L3 拦截 ${r.l2_intercepted} 个`, 'var(--series-2)'),
    kpi('有效率', pct(r.valid), `C1、C2 共 ${r.manual} 个，人工驳回 ${r.rejected} 个`, 'var(--series-3)'),
  ];
}

export function funnelCard(s, bare = false) {
  const tools = Object.entries(s.l1.by_tool).map(([k, v]) => `${k} ${v}`).join('，');
  const { review, confirmed_by: by } = s;
  const audited = review.audited;
  const content = [
    h('div', { class: 'funnel' },
      stage('L1 工具扫描', `${s.l1.candidates} 条`, tools, `去重后 ${s.l1.issues} 个，只有 L1 发现 ${s.l1.only} 个`),
      stage('L2 LLM 直扫', `${s.l2.candidates} 条`, `去重后 ${s.l2.issues} 个，只有 L2 发现 ${s.l2.only} 个`),
      stage('归一去重', `${s.merged.new} 个问题`, `L1、L2 都发现 ${s.merged.both} 个`,
        [s.merged.existing && `存量 ${s.merged.existing} 个`, s.merged.dismissed && `已驳回 ${s.merged.dismissed} 个`]
          .filter(Boolean).join('、') + (s.merged.existing || s.merged.dismissed ? '（不再提示）' : '')),
      stage('L3 判别', `拦截 ${s.l3.intercepted} 个`, `拦截率 ${pct(s.l3.intercept_rate)}`,
        `C3 一般 ${s.l3.C3} · C4 提示 ${s.l3.C4}`),
      stage('人工确认', `${s.l3.manual} 个`, `C1 致命 ${s.l3.C1} · C2 严重 ${s.l3.C2}`, decided(review.manual),
        review.manual.precision != null ? `准确率 ${pct(review.manual.precision)}` : '')),
    h('div', { class: 'funnel-foot' },
      `拦截抽查：抽出 ${audited.total} 个，已复核 ${audited.confirmed + audited.rejected} 个，误拦截 ${audited.confirmed} 个`,
      by.l1_only + by.l2_only + by.both
        ? `；人工确认的问题中，只有 L1 发现 ${by.l1_only} 个，只有 L2 发现 ${by.l2_only} 个，两者都发现 ${by.both} 个` : ''),
  ];
  if ((s.topics || []).length > 1) content.push(topicTable(s.topics));
  return bare ? h('div', {}, content) : h('div', { class: 'card' }, content);
}

// 多个检查主题时：各主题的发现、L3 拦截与有效，以及与其它主题报在同一位置被合并后最终的问题数
function topicTable(topics) {
  const sum = (key) => topics.reduce((n, t) => n + t[key], 0);
  return h('div', { class: 'topic-stats' }, table([
    ['检查主题', (t) => t.topic],
    ['发现（L1 + L2）', (t) => t.candidates],
    ['去重后', (t) => t.issues],
    ['L3 拦截', (t) => t.intercepted],
    ['L3 有效', (t) => t.valid],
    ['与其它主题重复', (t) => (t.merged ? `合并 ${t.merged}` : '-')],
    ['最终', (t) => h('b', {}, t.final)],
    ['等级', (t) => h('span', { class: 'small muted' }, ['C1', 'C2', 'C3', 'C4'].map((lv) => `${lv} ${t[lv]}`).join(' · '))],
  ], [...topics, { topic: h('b', {}, '合计'), candidates: sum('candidates'), issues: sum('issues'),
    intercepted: sum('intercepted'), valid: sum('valid'), merged: sum('merged'), final: sum('final'),
    C1: sum('C1'), C2: sum('C2'), C3: sum('C3'), C4: sum('C4') }]));
}

// ---------------------------------------------------------------- 任务详情

const STAGES = [['prepare', '准备代码'], ['l1', 'L1 工具扫描'], ['slicing', '代码切片'], ['l2', 'L2 LLM 直扫'],
  ['dedup', '归一去重'], ['l3', 'L3 判别']];
const STAGE_TITLE = Object.fromEntries(STAGES);
const topicCache = {};

async function rejectReasons(topic) {
  if (!topicCache[topic]) {
    topicCache[topic] = api(`/api/configs/topic/${encodeURIComponent(topic)}`)
      .then((d) => d.body.reject_reasons).catch(() => ['其他']);
  }
  return topicCache[topic];
}

const shortPath = (file) => file.split('/').pop();

function codeLink(template, commit, file, line) {
  const text = `${shortPath(file)}:${line}`;
  const attrs = { title: `${file}:${line}` };
  if (!template) return h('code', attrs, text);
  const url = template.replaceAll('{commit}', commit).replaceAll('{file}', file).replaceAll('{line}', line);
  return h('a', { ...attrs, href: url, target: '_blank', rel: 'noopener' }, h('code', {}, text));
}

const MIN_REJECT_COMMENT = 5;

// 人工结论：只在同一代码仓内生效。驳回必须选原因、写理由，驳回后再扫到同样的代码不再报；已判断的可以重新判断。
// 曾被驳回但代码已改动的问题（dismissed = changed）重新报出，要重新判断
function reviewBox(issue, onDone) {
  const decided = issue.review_decision && issue.dismissed !== 'changed';
  const box = h('div', {});
  const done = () => box.replaceChildren(h('div', { class: 'review-done' }, badge(issue.review_decision),
    h('span', { class: 'small muted' },
      [issue.review_reason, issue.review_comment, issue.reviewer].filter(Boolean).join(' · ')),
    h('button', { class: 'small-btn', onclick: form }, '重新判断')));
  function form() {
    const reason = h('select', { class: 'small-btn' }, h('option', { value: '' }, '驳回原因…'));
    rejectReasons(issue.topic).then((list) => list.forEach((r) => reason.append(h('option', { value: r }, r))));
    const comment = h('input', { class: 'review-comment', placeholder: '理由：确认时选填，驳回时必填' });
    const submit = (decision) => async () => {
      const body = { decision, reason: decision === 'rejected' ? reason.value : '', comment: comment.value.trim() };
      if (decision === 'rejected' && (!body.reason || body.comment.length < MIN_REJECT_COMMENT)) {
        toast(`驳回请选择原因，并填写至少 ${MIN_REJECT_COMMENT} 个字的理由`, true);
        return;
      }
      try {
        await api(`/api/tasks/${issue.task_id}/issues/${issue.fingerprint}/review`, { method: 'POST', body });
        Object.assign(issue, { review_decision: decision, review_reason: body.reason, review_comment: body.comment,
          dismissed: '' });
        onDone();
      } catch (err) { toast(err.message, true); }
    };
    box.replaceChildren(h('div', { class: 'review' },
      h('div', { class: 'review-row' },
        h('button', { class: 'small-btn ok', onclick: submit('confirmed') }, '确认'), reason,
        h('button', { class: 'small-btn danger', onclick: submit('rejected') }, '驳回')),
      comment));
  }
  if (decided) done(); else form();
  return box;
}

const LIKELIHOOD = { common: '常规触发', conditional: '特定条件触发', extreme: '极端情况触发', unknown: '无法确认' };
const IMPACT = { fatal: '影响致命', serious: '影响严重', minor: '影响轻微' };

// 标题和说明优先显示 L3 读过代码后改写的中文版本；L1 / L2 的原文折叠在“原始报告”里
function issueCard(issue, link, onReviewed) {
  const original = issue.original || {};
  const duplicates = issue.duplicates || [];
  const across = duplicates.filter((d) => d.topic && d.topic !== issue.topic);    // 其它主题报在同一位置的
  const same = duplicates.filter((d) => !across.includes(d));
  const level = ['C1', 'C2', 'C3', 'C4'].includes(issue.group) ? issue.group : '';
  return h('div', { class: `issue${level ? ' lv-' + level : ''}` },
    h('div', { class: 'issue-head' },
      h('div', { class: 'issue-title' },
        level ? badge(level)
          : issue.verdict ? badge(issue.verdict) : h('span', { class: 'badge' }, issue.existing ? '存量' : '未判别'),
        issue.group === 'dismissed' && badge('rejected'),
        issue.level_rule && h('span', { class: 'badge info', title: '等级由分级规则指定' }, `规则 ${issue.level_rule}`),
        level && !issue.verdict && h('span', { class: 'badge' }, '未判别'),
        issue.audit && h('span', { class: 'badge info' }, '抽查'),
        h('b', {}, issue.title)),
      reviewBox(issue, onReviewed)),
    issue.dismissed === 'changed' && h('div', { class: 'small warn-text' },
      `曾被 ${issue.reviewer || '人工'} 驳回（${[issue.review_reason, issue.review_comment].filter(Boolean).join('：')}），`
      + '代码已改动，重新报出，请重新判断'),
    h('div', { class: 'issue-meta small' },
      issue.likelihood && h('span', { class: 'grading', title: '等级 = 触发难度 × 影响（L3 判断，平台计算）' },
        `${LIKELIHOOD[issue.likelihood]} · ${IMPACT[issue.impact] || ''}`),
      link(issue.file, issue.line), issue.method && h('span', {}, issue.method),
      h('span', { class: 'muted' }, issue.sources.join(' + ')),
      h('span', { class: 'muted' }, issue.rule_ids.join(', '))),
    issue.reason && h('div', { class: 'issue-reason' }, issue.reason),
    same.length > 0 && h('div', { class: 'duplicates' }, '同一根因，也出现在：',
      same.map((d) => h('span', {}, link(d.file, d.line), d.method ? `${d.method} ` : ''))),
    across.length > 0 && h('div', { class: 'duplicates' }, '其它主题也报了这里（已合并）：',
      across.map((d) => h('span', {}, `${d.topic} ${d.level || ''} `, link(d.file, d.line), `${d.title} `))),
    original.title && h('details', { class: 'evidence' }, h('summary', {}, '原始报告（L1 / L2）'),
      h('div', { class: 'small' }, h('b', {}, original.title)), h('div', { class: 'small muted' }, original.reason)),
    issue.verdict && l3Block(issue, link));
}

function l3Block(issue, link) {
  const evidence = issue.evidence || [];
  const labeled = (cls, label, text) => text && h('div', { class: cls }, h('span', { class: 'label' }, label), text);
  return h('div', { class: 'l3' },
    h('div', {}, h('span', { class: 'label' }, 'L3 结论'), issue.verdict_reason),
    labeled('scenario', '触发场景', issue.scenario),
    labeled('fix', '修改建议', issue.fix),
    evidence.length > 0 && h('details', { class: 'evidence' },
      h('summary', {}, `证据 ${evidence.length} 条 · ${issue.verdict_model}`),
      h('ul', {}, evidence.map((e) => h('li', {}, e.file ? link(e.file, e.line || 1) : '', ' ', e.note)))));
}

// 标签页：C1、C2 需要人工逐个确认；C3、C4 按需查看
const FILTERS = [
  ['C1', 'C1 致命', (i) => i.group === 'C1'],
  ['C2', 'C2 严重', (i) => i.group === 'C2'],
  ['C3', 'C3 一般', (i) => i.group === 'C3'],
  ['C4', 'C4 提示', (i) => i.group === 'C4'],
  ['intercepted', '已拦截', (i) => i.group === 'intercepted'],
  ['existing', '存量', (i) => i.group === 'existing'],
  ['dismissed', '已驳回', (i) => i.group === 'dismissed'],
  ['all', '全部', () => true],
];
const FILTER_HELP = {
  C1: '致命：常规触发且影响致命（服务挂死、死锁、数据不可逆地损坏或丢失）。需要人工逐个确认或驳回。',
  C2: '严重：常规触发且影响严重（业务数据错误、请求失败），或特定条件下触发且影响致命。需要人工逐个确认或驳回。',
  C3: '一般：常规触发但影响轻微、特定条件下触发且影响严重，或极端情况下触发但影响致命，按需处理。',
  C4: '提示：其余组合（如极端情况下才触发且影响不致命）、无法确认，或 L3 未判出，按需查看。',
  intercepted: 'L3 判为无效、已拦截的问题。标“抽查”的约占 10%，请复核，用来统计误拦截。',
  existing: '增量扫描中，上次全量扫描已报出的问题，不再提示。',
  dismissed: '这个代码仓里被人工驳回过、代码也没改动的问题，不再报，也不送 L3。点“重新判断”改成确认后，下次扫描会重新报出。',
  all: '',
};
let currentFilter = 'C1';
let currentTopic = '';            // 问题列表的主题筛选，空为全部

function infoCard(task) {
  const item = (k, v) => v && h('div', {}, h('div', { class: 'k' }, k), h('div', {}, v));
  const seconds = task.started_at && task.finished_at
    ? Math.round((new Date(task.finished_at) - new Date(task.started_at)) / 1000) : null;
  const scope = [task.include.join(', ') || '整仓', task.exclude.length ? `排除 ${task.exclude.join(', ')}` : '',
    task.scope?.lines ? `${task.scope.files} 个源文件，${task.scope.lines.toLocaleString()} 行` : ''];
  return h('div', { class: 'card info-grid' },
    item('代码仓', task.repo),
    task.layers !== 'l1' && item('L2 扫描次数', `${task.l2_passes || 1} 次${(task.l2_passes || 1) > 1 ? '（取合集）' : ''}`),
    item('L3 每批问题数', `最多 ${task.l3_batch || 8} 个`),
    item('参与的模型', ['l2', 'l3'].map((l) => `${l.toUpperCase()}：${(task.models || {})[l]?.join('、') || '全部'}`).join('；')),
    item('分支', `${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 10) : ''}`),
    item('类型', task.kind === 'incremental' ? `增量（对比 ${task.base_branch}）` : '全量'),
    item('检查主题', task.topics.join('、')),
    item('扫描范围', h('span', { class: 'small' }, scope.filter(Boolean).join('；'))),
    item('检视层', Object.fromEntries(LAYERS)[task.layers] || task.layers),
    item('L2 模式', task.topics.map((t) => {
      const style = (task.l2_styles || {})[t] || task.l2_style;
      return `${t}：${(L2_STYLES.find(([v]) => v === style) || L2_STYLES[1])[1].replace('（推荐）', '')}`;
    }).join('；')),
    item('L2 切片', (() => {
      const [, title, limit] = SLICINGS.find(([v]) => v === task.slicing?.strategy) || SLICINGS[0];
      return limit ? `${title}（每片 ≤ ${task.slicing.max_lines || limit} 行）` : title;
    })()),
    item('创建', `${task.created_by} · ${fmtTime(task.created_at)}`),
    task.scheduled_at && item('定时开始', fmtTime(task.scheduled_at)),
    task.dependencies?.length > 0 && item('依赖代码仓', h('div', { class: 'small' }, task.dependencies.map((d) =>
      h('div', {}, h('b', {}, d.path), ` @ ${d.branch}`,
        d.commit ? h('code', { class: 'muted' }, ` ${d.commit.slice(0, 8)}`) : '')))),
    item('耗时', seconds != null ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
      : task.started_at ? '执行中' : RUNNING.includes(task.status) ? '排队中' : '未开始'),
    item('配置版本', `#${task.config_revision}${Object.keys(task.topic_revisions || {}).length
      ? `；主题版本 ${Object.entries(task.topic_revisions).map(([t, r]) => `${t} #${r}`).join('、')}` : ''}`));
}

// 进度条：L2、L3 按已完成的调用 / 会话数显示百分比；note 说明总数怎么来的（如 L2 的片数 × 规则批数 × 扫描次数）
function progressBar(p) {
  const percent = p.total ? Math.floor((p.done / p.total) * 100) : 0;
  return h('div', {},
    h('div', { class: 'progress' },
      h('div', { class: 'progress-track' }, h('div', { class: 'progress-fill', style: `width:${percent}%` })),
      h('span', { class: 'small' }, `${percent}%（${p.done} / ${p.total}${p.stage === 'l3' ? ' 次会话' : ' 次调用'}）`)),
    p.note && h('div', { class: 'small muted' }, p.note));
}

// 各阶段进度：已完成的显示结果，执行中的标出当前阶段（L2、L3 带进度条）
function progressTable(task, events, live) {
  const done = Object.fromEntries(events.map((e) => [e.stage, e]));
  const current = RUNNING.includes(task.status) ? STAGES.find(([name]) => !done[name])?.[0] : null;
  return table([
    ['阶段', ([name]) => STAGE_TITLE[name]],
    ['状态', ([name]) => (done[name] ? badge(done[name].status) : name === current
      ? h('span', { class: 'badge running' }, task.status === 'pending' ? '排队中' : '进行中')
      : h('span', { class: 'muted small' }, '等待'))],
    ['结果', ([name]) => (name === current && live?.stage === name ? progressBar(live)
      : h('span', { class: 'small' }, done[name]?.message || ''))],
    ['耗时', ([name]) => (done[name]?.duration != null ? `${done[name].duration}s` : '')],
  ], STAGES);
}

const costLine = (calls) => (calls.length ? h('p', { class: 'small muted', style: 'margin:10px 0 0' }, calls.map((c) =>
  `${c.layer.toUpperCase()}：${c.calls} 次调用（失败 ${c.failed}），`
  + `输入 ${c.input_tokens} / 输出 ${c.output_tokens} tokens，累计 ${c.duration}s`).join('；')) : '');

const overview = (stats) => [h('div', { class: 'kpis' }, rateKpis(stats.rates)),
  section('阶段漏斗', '各层发现与拦截', funnelCard(stats, true))];

// 执行中：每 3 秒只原地更新状态、进度和调用统计，不重绘整页；结束后整页刷新一次
function pollProgress(id, route, { status, progress, cost }, reload) {
  const poll = async () => {
    if (location.hash !== route) return;
    try {
      const d = await api(`/api/tasks/${id}`);
      if (!RUNNING.includes(d.task.status)) { reload(); return; }
      status.replaceChildren(statusBadge(d.task));
      progress.replaceChildren(progressTable(d.task, d.events, d.progress));
      cost.replaceChildren(costLine(d.calls));
    } catch { /* 网络抖动时下次再试 */ }
    setTimeout(poll, 3000);
  };
  setTimeout(poll, 3000);
}

// 问题列表：按分类标签页切换，多个主题时可按主题筛选；人工确认/驳回后刷新列表并回调 onReviewed
function issuesSection(issues, link, onReviewed) {
  const list = h('div', { class: 'issues' });
  const tabs = h('div', { class: 'tabs' });
  const help = h('p', { class: 'small muted' });
  const reviewed = () => { show(); onReviewed(); };
  const topics = [...new Set(issues.map((i) => i.topic))].sort();
  if (!topics.includes(currentTopic)) currentTopic = '';
  const topicSelect = topics.length > 1 && h('select', { class: 'topic-filter' },
    h('option', { value: '' }, '全部主题'), topics.map((t) => h('option', { value: t }, t)));
  if (topicSelect) {
    topicSelect.value = currentTopic;
    topicSelect.addEventListener('change', () => { currentTopic = topicSelect.value; show(); });
  }
  const shown = () => issues.filter((i) => !currentTopic || i.topic === currentTopic);
  // 默认打开第一个有问题的等级（C1 → C4）
  if (!issues.some(FILTERS.find(([key]) => key === currentFilter)[2]))
    currentFilter = (FILTERS.slice(0, 4).find(([, , f]) => issues.some(f)) || FILTERS[0])[0];
  const show = () => {
    const match = FILTERS.find(([key]) => key === currentFilter)[2];
    const pool = shown();
    tabs.replaceChildren(...FILTERS.map(([key, title, f]) => h('button', {
      class: key === currentFilter ? 'active' : '', onclick: () => { currentFilter = key; show(); },
    }, `${title}（${pool.filter(f).length}）`)), topicSelect || '');
    help.textContent = FILTER_HELP[currentFilter];
    const rows = pool.filter(match);
    list.replaceChildren(...(rows.length
      ? rows.map((i) => issueCard(i, link, reviewed)) : [h('div', { class: 'card empty' }, '没有问题')]));
  };
  show();
  return [h('h3', { style: 'font-size:17px;color:var(--ink)' }, '问题'), tabs, help, list];
}

export async function renderDetail(view, id) {
  const route = `#/task/${id}`;
  const detail = await api(`/api/tasks/${id}`);
  const { task } = detail;
  const reload = (deleted) => {
    if (deleted === true) { location.hash = '#/tasks'; return; }
    if (location.hash === route) { view.replaceChildren(); renderDetail(view, id); }
  };
  const status = h('span', {}, statusBadge(task));
  const head = pageHead(h('span', { class: 'row' }, taskName(task), status),
    `${task.repo} · ${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 8) : ''}`,
    taskActions(task, reload));
  view.append(head, infoCard(task), task.error ? h('div', { class: 'card error-box' }, task.error) : '');
  const progress = h('div', {}, progressTable(task, detail.events, detail.progress));
  const cost = h('div', {}, costLine(detail.calls));

  if (RUNNING.includes(task.status)) {
    const waiting = task.status === 'pending' && task.scheduled_at && new Date(task.scheduled_at) > new Date();
    view.append(section('执行进度', waiting ? `定时任务，将在 ${fmtTime(task.scheduled_at)} 开始` : '任务结束后显示问题列表，本页每 3 秒自动更新',
      h('div', {}, progress, cost), { flush: false }));
    pollProgress(id, route, { status, progress, cost }, reload);
    return;
  }
  if (!task.started_at) return;                     // 排队中就被停止：没有执行记录和问题

  const funnel = h('div', {}, overview(detail.stats));
  view.append(funnel,
    h('details', { class: 'card' }, h('summary', {}, '执行过程与模型调用'),
      h('div', { style: 'margin-top:12px' }, progress, cost)));
  const link = (file, line) => codeLink(detail.browse_url, task.commit_sha, file, line);
  const issues = await api(`/api/tasks/${id}/issues`);
  const refreshStats = async () => funnel.replaceChildren(...overview((await api(`/api/tasks/${id}`)).stats));
  const counts = {};
  issues.forEach((i) => { counts[i.group] = (counts[i.group] || 0) + 1; });
  const open = (fn) => () => fn().catch((err) => toast(err.message, true));
  const s = detail.stats;
  view.append(h('div', { class: 'finding-tools' },
    ...['l1', 'l2'].map((layer) => h('button', {
      type: 'button', onclick: open(() => candidatesModal(id, layer, link)), disabled: !s[layer].candidates,
    }, `${layer.toUpperCase()} 原始候选（${s[layer].candidates}）`)),
    h('button', { type: 'button', onclick: open(() => dedupModal(id, link)) }, '去重分组'),
    h('button', { type: 'button', class: 'primary', onclick: () => exportModal(id, counts) }, '导出')),
  ...issuesSection(issues, link, refreshStats));
}
