// 扫描任务：列表、新建（管理员）、详情（阶段漏斗 + 执行过程 + 问题 + 人工判断）
import { candidatesModal, dedupModal, exportModal } from './findings.js';
import { api, badge, fmtShort, fmtTime, h, isAdmin, kpi, lines, pageHead, pct, section, table, toast } from './lib.js';

// 新建扫描 / 评测的表单。选代码仓后带出它的默认检查主题和目录，可临时修改；可勾选“夜间扫描”定时开始。
const pad = (n) => String(n).padStart(2, '0');
const localValue = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

// 下一个 weekday（0=周日；null 表示今天或明天）的 hour 点；已过去则顺延
function nextAt(hour, weekday = null) {
  const d = new Date();
  d.setHours(hour, 0, 0, 0);
  if (weekday == null) { if (d <= new Date()) d.setDate(d.getDate() + 1); return d; }
  d.setDate(d.getDate() + ((weekday - d.getDay() + 7) % 7));
  if (d <= new Date()) d.setDate(d.getDate() + 7);
  return d;
}

function scheduleBox() {
  const enabled = h('input', { type: 'checkbox' });
  const at = h('input', { type: 'datetime-local', value: localValue(nextAt(21)) });
  const presets = [['今晚 21:00', () => nextAt(21)], ['周六 08:00', () => nextAt(8, 6)], ['周日 02:00', () => nextAt(2, 0)]];
  const chips = presets.map(([text, when]) => h('button', { type: 'button', class: 'chip', onclick: () => { at.value = localValue(when()); mark(); } }, text));
  const mark = () => chips.forEach((c, i) => c.classList.toggle('active', at.value === localValue(presets[i][1]())));
  const detail = h('div', { class: 'schedule-detail', hidden: true }, at, h('div', { class: 'row' }, ...chips));
  enabled.addEventListener('change', () => { detail.hidden = !enabled.checked; mark(); });
  at.addEventListener('input', mark);
  return {
    el: h('div', { class: 'schedule' }, h('label', { class: 'check' }, enabled, h('b', {}, '夜间扫描'),
      h('span', { class: 'muted small' }, '定时开始，避开白天占用模型额度')), detail),
    value: () => (enabled.checked && at.value ? new Date(at.value).toISOString() : null),
  };
}

// 依赖仓：显示代码仓配置的依赖，分支可临时修改（只对这次任务生效）
function depsBranchBox() {
  const el = h('div', { class: 'tf-wide' });
  let inputs = [];
  const fill = (dependencies = []) => {
    inputs = dependencies.map((d) => [d.path, h('input', { value: d.branch, placeholder: d.branch })]);
    el.replaceChildren(inputs.length ? h('label', { class: 'tf-field' }, h('span', { class: 'tf-label' }, '依赖代码仓的分支（源码依赖，编译前检出；可临时修改）'),
      h('div', { class: 'deps' }, dependencies.map((d, i) => h('div', { class: 'dep' },
        h('span', {}, h('b', {}, d.path), h('span', { class: 'muted small' }, ` ← ${d.url}`)), inputs[i][1])))) : '');
  };
  // 只提交填写了分支的依赖：path → 分支
  const value = () => Object.fromEntries(inputs.map(([path, input]) => [path, input.value.trim()]).filter(([, b]) => b));
  return { el, fill, value, count: () => inputs.length };
}

const LAYERS = [['auto', '自动', '按主题有没有对应规则决定'], ['both', 'L1 + L2'], ['l1', '只 L1', '只跑 L1 工具'], ['l2', '只 L2', '只跑 L2 LLM']];
// 实测（6 个文件、各 3～4 轮）极简模式一致性和检出都最好，默认选它；问题数约为按规则的 1.8 倍，L3 复核量相应增加
const L2_STYLES = [
  ['free', '极简（推荐）', '不给规则，让模型自己找出主题范围内所有可能的问题；实测一致性和检出都最好，L3 复核量相应增加'],
  ['rules', '按规则', '把主题的 L2 规则（含正例、反例）写进提示词逐条检查；发现数少、L3 负担小，但单轮漏得多'],
];
const SLICINGS = [
  ['file', '整文件（默认）', 0, '一个文件一片，模型看到整个文件，跨方法的问题最全'],
  ['split', '大文件拆分', 1500, '超过上限的大文件按方法组拆开，其余整文件；适合有几千行大文件的仓'],
  ['methods', '按方法组', 400, '每片 = 类的字段 + 若干方法，模型更聚焦、一致性更好，调用次数更多'],
  ['merge', '小文件合并', 2000, '同目录的小文件合并成一片，调用次数少，适合小文件多的仓'],
];
// 任务名称：老任务没有名称时用“代码仓 + 时间”
export const taskName = (t) => t.name || `${t.repo} ${fmtShort(t.created_at)}`;

// 参与的模型：每层列出可用于该层的模型，默认全选；全选时提交空列表（表示全部，之后新加的模型也参与）
function modelPicker(models) {
  const layers = ['l2', 'l3'].map((layer) => {
    const usable = models.filter((m) => (m.body.use_for || ['l2', 'l3']).includes(layer));
    const boxes = usable.map((m) => [m.name, h('input', { type: 'checkbox', checked: true })]);
    const el = h('div', { class: 'model-layer' }, h('span', { class: 'layer-tag ' + layer }, layer.toUpperCase()),
      boxes.length ? boxes.map(([name, box]) => h('label', { class: 'check' }, box, name))
        : h('span', { class: 'muted small' }, layer === 'l3' ? '未配置，使用本机 codex' : '未配置'));
    const value = () => {
      const chosen = boxes.filter(([, box]) => box.checked).map(([name]) => name);
      return chosen.length === boxes.length ? [] : chosen;
    };
    return { layer, el, value, boxes };
  });
  return {
    el: h('div', { class: 'model-picker' }, layers.map((l) => l.el)),
    value: () => Object.fromEntries(layers.map((l) => [l.layer, l.value()]).filter(([, v]) => v.length)),
    empty: () => layers.find((l) => l.boxes.length && !l.boxes.some(([, box]) => box.checked))?.layer,
    onChange: (fn) => layers.forEach((l) => l.boxes.forEach(([, box]) => box.addEventListener('change', fn))),
  };
}

const fmtDuration = (s) => (s >= 3600 ? `${Math.floor(s / 3600)} 小时 ${Math.round((s % 3600) / 60)} 分` : s >= 60 ? `${Math.round(s / 60)} 分钟` : `${s} 秒`);

// 检查主题：勾选 + 选版本（默认最新）
function topicPicker(topics) {
  const items = topics.map((t) => {
    const box = h('input', { type: 'checkbox' });
    const version = h('select', { class: 'version', title: '主题版本' }, h('option', { value: '' }, '最新版本'));
    api(`/api/configs/topic/${encodeURIComponent(t.name)}/versions`).then((list) => list.slice(1).forEach((v) => version.append(
      h('option', { value: v.revision }, `#${v.revision}${v.note ? ' ' + v.note : ''} · L1 ${v.l1} / L2 ${v.l2} · ${fmtShort(v.created_at)}`)))).catch(() => {});
    return { name: t.name, box, version, el: h('span', { class: 'topic-pick' }, h('label', { class: 'check' }, box, t.name), version) };
  });
  return {
    el: h('div', { class: 'checks' }, items.map((i) => i.el)),
    set: (names) => items.forEach((i) => { i.box.checked = names.includes(i.name); }),
    names: () => items.filter((i) => i.box.checked).map((i) => i.name),
    revisions: () => Object.fromEntries(items.filter((i) => i.box.checked && i.version.value).map((i) => [i.name, Number(i.version.value)])),
    onChange: (fn) => items.forEach((i) => { i.box.addEventListener('change', fn); i.version.addEventListener('change', fn); }),
  };
}

// 预估耗时：选项变化后自动刷新
function estimateBox() {
  const el = h('div', { class: 'estimate' }, h('div', { class: 'muted small' }, '选好代码仓和检查主题后显示预估耗时'));
  let timer = null;
  let seq = 0;
  const refresh = (body) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const mine = ++seq;
      el.textContent = '预估中…';
      try {
        const r = await api('/api/tasks/estimate', { method: 'POST', body });
        if (mine !== seq) return;
        if (!r.available) { el.replaceChildren(h('span', {}, `暂无法预估：${r.reason}`)); return; }
        const max = Math.max(...r.stages.map((x) => x.seconds), 1);
        el.replaceChildren(
          h('div', { class: 'estimate-label' }, '预估耗时'),
          h('div', { class: 'estimate-total' }, `约 ${fmtDuration(r.total)}`),
          h('div', { class: 'estimate-scope' }, `${r.files} 个源文件 · 约 ${r.lines.toLocaleString()} 行${r.slices ? ` · L2 ${r.slices} 片` : ''}`),
          h('div', { class: 'estimate-bars' }, r.stages.map((x) => h('div', { class: 'estimate-row', title: x.note },
            h('span', { class: 'estimate-name' }, x.title), h('span', { class: 'estimate-val' }, fmtDuration(x.seconds)),
            h('span', { class: 'estimate-bar' }, h('i', { style: `width:${Math.max(2, (x.seconds / max) * 100)}%` })),
            x.note && h('span', { class: 'estimate-note' }, x.note)))),
          h('div', { class: 'estimate-basis' }, r.basis));
      } catch (err) { if (mine === seq) el.textContent = `暂无法预估：${err.message}`; }
    }, 500);
  };
  return { el, refresh };
}

// 分段按钮：options = [[值, 文字, 说明?], ...]，说明作为悬停提示
function segmented(options, initial) {
  let current = initial ?? options[0][0];
  const listeners = [];
  const buttons = options.map(([v, text, tip]) => {
    const b = h('button', { type: 'button', title: tip || '', onclick: () => set(v, true) }, text);
    b.dataset.value = v;
    return b;
  });
  const set = (v, fire = false) => {
    current = v;
    buttons.forEach((b) => b.classList.toggle('active', b.dataset.value === String(v)));
    if (fire) listeners.forEach((fn) => fn(v));
  };
  set(current);
  return { el: h('div', { class: 'seg-ctl' }, buttons), value: () => current, set, onChange: (fn) => listeners.push(fn) };
}

// 选项卡片：大一点的单选，每项有标题和一句说明
function choiceCards(options, initial) {
  let current = initial ?? options[0][0];
  const listeners = [];
  const cards = options.map(([v, title, desc]) => {
    const c = h('button', { type: 'button', class: 'choice', onclick: () => set(v, true) },
      h('span', { class: 'choice-title' }, h('i', { class: 'radio' }), title), h('span', { class: 'choice-desc' }, desc));
    c.dataset.value = v;
    return c;
  });
  const set = (v, fire = false) => {
    current = v;
    cards.forEach((c) => c.classList.toggle('active', c.dataset.value === v));
    if (fire) listeners.forEach((fn) => fn(v));
  };
  set(current);
  return { el: h('div', { class: 'choices' }, cards), value: () => current, onChange: (fn) => listeners.push(fn) };
}

// 表单分组：编号 + 标题 + 一句说明
const group = (no, title, sub, ...children) => h('div', { class: 'tf-group' },
  h('div', { class: 'tf-group-head' }, h('span', { class: 'tf-no' }, no), h('b', {}, title), sub && h('span', { class: 'muted small' }, sub)),
  h('div', { class: 'tf-grid' }, children));
const field = (label, control, { wide = false, hint = null, hidden = false } = {}) =>
  h('label', { class: wide ? 'tf-field tf-wide' : 'tf-field', hidden }, h('span', { class: 'tf-label' }, label), control, hint);

const PASSES = [[1, '1 次'], [2, '2 次'], [3, '3 次'], [4, '4 次'], [5, '5 次']];

export async function taskForm(onSubmit, { withRounds = false } = {}) {
  const [repos, topics, models] = await Promise.all([api('/api/configs/repo'), api('/api/configs/topic'), api('/api/configs/model')]);
  if (!repos.length) {
    return h('div', { class: 'card' }, h('p', { class: 'muted' }, '还没有代码仓，请先到', h('a', { href: '#/configs' }, '配置中心'), '添加。'));
  }
  const name = h('input', { placeholder: '留空自动生成：代码仓 类型 时间', maxlength: 100 });
  const repo = h('select', {}, repos.map((r) => h('option', { value: r.name }, r.name)));
  const kind = segmented([['full', '全量'], ['incremental', '增量', '只扫描相对目标分支改动的文件']]);
  const rounds = h('input', { type: 'number', min: 2, max: 10, value: 3 });
  const branch = h('input', {});
  const base = h('input', { placeholder: '如 master' });
  const commit = h('input', { placeholder: '默认分支最新提交' });
  const include = h('textarea', { rows: 2, placeholder: '每行一个，留空表示整仓' });
  const exclude = h('textarea', { rows: 2, placeholder: '如 **/test/**' });
  const picker = topicPicker(topics);
  const l2Style = choiceCards(L2_STYLES);
  const passes = segmented(PASSES, 2);
  const l3Batch = segmented([1, 2, 4, 6, 8].map((n) => [n, `${n} 个`]), 4);
  const layers = segmented(LAYERS);
  const slicing = h('select', {}, SLICINGS.map(([v, t]) => h('option', { value: v }, t)));
  const maxLines = h('input', { type: 'number', min: 100, max: 20000, step: 100 });
  const slicingHelp = h('div', { class: 'hint' });
  const modelsBox = modelPicker(models);
  const deps = depsBranchBox();
  const schedule = scheduleBox();
  const estimate = estimateBox();
  const button = h('button', { class: 'primary big', type: 'submit' }, withRounds ? '开始评测' : '开始扫描');
  const baseField = field('目标分支', base, { hidden: true });
  const advancedNote = h('span', { class: 'muted small' });

  const collect = () => ({
    kind: withRounds ? 'full' : kind.value(), repo: repo.value, branch: branch.value.trim(), commit_sha: commit.value.trim(),
    base_branch: base.value.trim(), include: lines(include.value), exclude: lines(exclude.value),
    topics: picker.names(), topic_revisions: picker.revisions(), layers: layers.value(), l2_style: l2Style.value(),
    l2_passes: Number(passes.value()), l3_batch: Number(l3Batch.value()), slicing: { strategy: slicing.value, max_lines: Number(maxLines.value) || 0 },
    scheduled_at: schedule.value(), dependency_branches: deps.value(), name: name.value.trim(), models: modelsBox.value(),
    ...(withRounds ? { rounds: Number(rounds.value) } : {}),
  });
  // 高级选项折叠时，在标题旁给出当前取值的摘要
  const summarize = () => {
    const chosen = modelsBox.value();
    const parts = [`切片：${SLICINGS.find(([v]) => v === slicing.value)[1].replace('（默认）', '')}`,
      `模型：${Object.keys(chosen).length ? Object.entries(chosen).map(([l, n]) => `${l.toUpperCase()} ${n.length} 个`).join('、') : '全部'}`];
    parts.push(`L3 每批 ${l3Batch.value()} 个`);
    if (deps.count()) parts.push(`依赖仓 ${deps.count()} 个`);
    advancedNote.textContent = parts.join(' · ');
  };
  const changed = () => { summarize(); if (picker.names().length) estimate.refresh(collect()); };
  const onSlicing = () => {
    const [, , limit, help] = SLICINGS.find(([v]) => v === slicing.value);
    maxLines.disabled = !limit;
    maxLines.placeholder = limit ? `默认 ${limit} 行` : '整文件不限';
    if (!limit) maxLines.value = '';
    slicingHelp.textContent = help;
  };
  const fill = () => {
    const r = repos.find((x) => x.name === repo.value).body;
    branch.placeholder = `默认 ${r.default_branch}`;
    include.value = (r.include || []).join('\n');
    exclude.value = (r.exclude || []).join('\n');
    picker.set(r.topics || []);
    deps.fill(r.dependencies);
    changed();
  };
  repo.addEventListener('change', fill);
  kind.onChange((v) => { baseField.hidden = v !== 'incremental'; changed(); });
  slicing.addEventListener('change', () => { onSlicing(); changed(); });
  [picker, modelsBox, l2Style, passes, layers, l3Batch].forEach((x) => x.onChange(changed));
  [maxLines, branch, commit, include, exclude].forEach((el) => el.addEventListener('change', changed));
  onSlicing();
  fill();

  const main = h('div', { class: 'tf-main' },
    group('1', '代码', '未填写的项使用代码仓的默认配置',
      field('任务名称', name, { wide: true }),
      field('代码仓', repo),
      withRounds ? field('轮数', rounds, { hint: h('div', { class: 'hint' }, '同一 commit 重复执行，看一致性') }) : field('类型', kind.el),
      field('分支', branch),
      field('commit', commit),
      !withRounds && baseField),
    group('2', '检查范围', '',
      field('检查主题', picker.el, { wide: true, hint: h('div', { class: 'hint' }, '可以为每个主题选版本，默认最新') }),
      field('扫描目录', include),
      field('排除目录', exclude)),
    group('3', '扫描方式', '',
      field('L2 模式', l2Style.el, { wide: true }),
      field('L2 扫描次数', passes.el, { hint: h('div', { class: 'hint' }, '同样的代码独立扫 N 次取合集，检出更全；L2 调用成倍增加') }),
      field('检视层', layers.el, { hint: h('div', { class: 'hint' }, '自动：主题有哪层的规则就跑哪层') })),
    h('details', { class: 'tf-group tf-advanced' },
      h('summary', {}, h('span', { class: 'tf-no' }, '+'), h('b', {}, '高级选项'), advancedNote),
      h('div', { class: 'tf-grid' },
        field('L2 切片策略', h('div', { class: 'row' }, slicing, maxLines), { wide: true, hint: slicingHelp }),
        field('L3 每批问题数', l3Batch.el, { wide: true, hint: h('div', { class: 'hint' }, '一次 Agent 会话判别同一文件的几个问题；越少单次越快、越不容易超时，会话数越多') }),
        field('参与的模型（选中的全部参与并发）', modelsBox.el, { wide: true }),
        deps.el)));

  const aside = h('div', { class: 'tf-aside' },
    h('div', { class: 'tf-aside-card' }, estimate.el, schedule.el, button));

  return h('form', {
    class: 'tf',
    onsubmit: async (event) => {
      event.preventDefault();
      const empty = modelsBox.empty();
      if (empty) { toast(`${empty.toUpperCase()} 至少选一个模型`, true); return; }
      if (!picker.names().length) { toast('至少选一个检查主题', true); return; }
      button.disabled = true;
      try {
        await onSubmit(collect());
      } catch (err) {
        toast(err.message, true);
      } finally {
        button.disabled = false;
      }
    },
  }, main, aside);
}

export function createPanel(title, form) {
  const panel = h('div', { class: 'section', hidden: true }, h('div', { class: 'section-head' }, h('h3', {}, title)), h('div', { class: 'section-body' }, form));
  const toggle = h('button', { class: 'primary', onclick: () => { panel.hidden = !panel.hidden; toggle.textContent = panel.hidden ? `＋ ${title}` : '收起'; } }, `＋ ${title}`);
  return { panel, toggle };
}

// 状态：排队中且定时未到的显示“定时 + 开始时间”
export function statusBadge(task) {
  if (task.status === 'pending' && task.scheduled_at && new Date(task.scheduled_at) > new Date()) {
    return h('span', { class: 'badge scheduled', title: `定时开始：${fmtTime(task.scheduled_at)}` }, `定时 ${fmtShort(task.scheduled_at)}`);
  }
  return badge(task.status);
}

// 列表的筛选与分页（模块级，返回列表页时保留）
const query = { repo: '', status: '', kind: '', created_by: '', topic: '', page: 1, page_size: 20 };
const KINDS = [['', '全部类型'], ['full', '全量'], ['incremental', '增量'], ['eval', '评测']];
const STATUSES = [['', '全部状态'], ['pending', '排队中 / 定时'], ['running', '执行中'], ['success', '成功'], ['failed', '失败'], ['cancelled', '已取消']];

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

const taskColumns = (refresh) => [
  ['任务', (t) => h('a', { href: `#/task/${t.id}`, class: 'task-name', title: t.name || t.id }, taskName(t))],
  ['状态', statusBadge],
  ['代码仓', (t) => h('b', {}, t.repo)],
  ['类型', (t) => (t.kind === 'incremental' ? `增量 → ${t.base_branch}` : t.eval_batch ? `评测 · 第 ${t.round} 轮` : '全量')],
  ['分支 / commit', (t) => h('span', {}, t.branch, t.commit_sha ? h('code', { class: 'muted' }, ` @ ${t.commit_sha.slice(0, 8)}`) : '')],
  ['检查主题', (t) => t.topics.join('、')],
  ['创建', (t) => h('span', { class: 'small muted' }, `${t.created_by} · ${fmtShort(t.created_at)}`)],
  ['', (t) => taskActions(t, refresh)],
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
    h('div', { class: 'section' }, h('div', { class: 'section-head' }, h('h3', {}, '任务列表'), h('span', { class: 'grow' }), filters),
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
    const active = ['repo', 'status', 'kind', 'created_by', 'topic'].some((k) => query[k]);
    filters.replaceChildren(
      select([['', '全部代码仓'], ...repos.map((r) => [r.name, r.name])], 'repo', load),
      select(STATUSES, 'status', load),
      select(KINDS, 'kind', load),
      select([['', '全部创建人'], ...s.creators.map((c) => [c, c])], 'created_by', load),
      select([['', '全部主题'], ...topics.map((t) => [t.name, t.body.title || t.name])], 'topic', load),
      active ? h('button', { class: 'link', onclick: () => { Object.assign(query, { repo: '', status: '', kind: '', created_by: '', topic: '', page: 1 }); load(); } }, '清除筛选') : '');
    body.replaceChildren(table(taskColumns(load), data.items, active ? '没有符合条件的任务' : '还没有扫描任务'));
    foot.replaceChildren(data.total ? pager(data.total, load) : '');
  }
  await load();
}

// ---------------------------------------------------------------- 阶段漏斗（任务详情和统计页共用）

function stage(title, main, ...notes) {
  return h('div', { class: 'stage' }, h('div', { class: 'stage-title' }, title), h('div', { class: 'stage-main' }, main),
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
  const review = s.review;
  const content = [
    h('div', { class: 'funnel' },
      stage('L1 工具扫描', `${s.l1.candidates} 条`, tools, `去重后 ${s.l1.issues} 个，只有 L1 发现 ${s.l1.only} 个`),
      stage('L2 LLM 直扫', `${s.l2.candidates} 条`, `去重后 ${s.l2.issues} 个，只有 L2 发现 ${s.l2.only} 个`),
      stage('归一去重', `${s.merged.new} 个问题`, `L1、L2 都发现 ${s.merged.both} 个`, s.merged.existing ? `另有存量 ${s.merged.existing} 个（不再提示）` : ''),
      stage('L3 判别', `拦截 ${s.l3.intercepted} 个`, `拦截率 ${pct(s.l3.intercept_rate)}`, `C3 一般 ${s.l3.C3} · C4 提示 ${s.l3.C4}`),
      stage('人工确认', `${s.l3.manual} 个`, `C1 致命 ${s.l3.C1} · C2 严重 ${s.l3.C2}`, decided(review.manual), review.manual.precision != null ? `准确率 ${pct(review.manual.precision)}` : '')),
    h('div', { class: 'funnel-foot' },
      `拦截抽查：抽出 ${review.audited.total} 个，已复核 ${review.audited.confirmed + review.audited.rejected} 个，误拦截 ${review.audited.confirmed} 个`,
      s.confirmed_by.l1_only + s.confirmed_by.l2_only + s.confirmed_by.both
        ? `；人工确认的问题中，只有 L1 发现 ${s.confirmed_by.l1_only} 个，只有 L2 发现 ${s.confirmed_by.l2_only} 个，两者都发现 ${s.confirmed_by.both} 个` : ''),
  ];
  return bare ? h('div', {}, content) : h('div', { class: 'card' }, content);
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
    if (!confirm(`删除任务“${taskName(task)}”？问题列表和执行记录会一并删除（人工结论按问题保留）。`)) return;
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
  const comment = h('input', { class: 'review-comment', placeholder: '理由（选填）：为什么确认 / 驳回' });
  const submit = (decision) => async () => {
    const body = { decision, reason: decision === 'rejected' ? reason.value : '', comment: comment.value.trim() };
    try {
      await api(`/api/issues/${issue.fingerprint}/review`, { method: 'POST', body });
      Object.assign(issue, { review_decision: decision, review_reason: body.reason, review_comment: body.comment });
      onDone();
    } catch (err) { toast(err.message, true); }
  };
  return h('div', { class: 'review' },
    h('div', { class: 'review-row' },
      h('button', { class: 'small-btn ok', onclick: submit('confirmed') }, '确认'), reason,
      h('button', { class: 'small-btn danger', onclick: submit('rejected') }, '驳回')),
    comment);
}

// 标题和说明优先显示 L3 读过代码后改写的中文版本；L1 / L2 的原文折叠在“原始报告”里
function issueCard(issue, link, onReviewed) {
  const original = issue.original || {};
  const duplicates = issue.duplicates || [];
  const level = ['C1', 'C2', 'C3', 'C4'].includes(issue.group) ? issue.group : '';
  return h('div', { class: `issue${level ? ' lv-' + level : ''}` },
    h('div', { class: 'issue-head' },
      h('div', { class: 'issue-title' },
        level ? badge(level) : issue.verdict ? badge(issue.verdict) : h('span', { class: 'badge' }, issue.existing ? '存量' : '未判别'),
        issue.level_rule && h('span', { class: 'badge info', title: '等级由分级规则指定' }, `规则 ${issue.level_rule}`),
        level && !issue.verdict && h('span', { class: 'badge' }, '未判别'),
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
    issue.verdict && l3Block(issue, link));
}

function l3Block(issue, link) {
  const evidence = issue.evidence || [];
  const labeled = (cls, label, text) => text && h('div', { class: cls }, h('span', { class: 'label' }, label), text);
  return h('div', { class: 'l3' },
    h('div', {}, h('span', { class: 'label' }, 'L3 结论'), issue.verdict_reason),
    labeled('scenario', '触发场景', issue.scenario),
    labeled('fix', '修改建议', issue.fix),
    evidence.length > 0 && h('details', { class: 'evidence' }, h('summary', {}, `证据 ${evidence.length} 条 · ${issue.verdict_model}`),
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
  ['all', '全部', () => true],
];
const FILTER_HELP = {
  C1: '致命：正常使用就会触发，服务挂死、数据不可逆损坏或丢失。需要人工逐个确认或驳回。',
  C2: '严重：特定时序或负载下数据错误、状态损坏、静默丢失。需要人工逐个确认或驳回。',
  C3: '一般：问题成立，但影响小、概率低或能自行恢复，按需处理。',
  C4: '提示：隐患或证据不足（依赖部署方式、入口在仓库之外、几乎不触发），或 L3 未判出，按需查看。',
  intercepted: 'L3 判为无效、已拦截的问题。标“抽查”的约占 10%，请复核，用来统计误拦截。',
  existing: '增量扫描中，上次全量扫描已报出的问题，不再提示。',
  all: '',
};
let currentFilter = 'C1';

function infoCard(task) {
  const item = (k, v) => v && h('div', {}, h('div', { class: 'k' }, k), h('div', {}, v));
  const seconds = task.started_at && task.finished_at ? Math.round((new Date(task.finished_at) - new Date(task.started_at)) / 1000) : null;
  return h('div', { class: 'card info-grid' },
    item('代码仓', task.repo),
    task.layers !== 'l1' && item('L2 扫描次数', `${task.l2_passes || 1} 次${(task.l2_passes || 1) > 1 ? '（取合集）' : ''}`),
    item('L3 每批问题数', `最多 ${task.l3_batch || 8} 个`),
    item('参与的模型', ['l2', 'l3'].map((l) => `${l.toUpperCase()}：${(task.models || {})[l]?.join('、') || '全部'}`).join('；')),
    item('分支', `${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 10) : ''}`),
    item('类型', task.kind === 'incremental' ? `增量（对比 ${task.base_branch}）` : '全量'),
    item('检查主题', task.topics.join('、')),
    item('扫描范围', h('span', { class: 'small' }, [task.include.join(', ') || '整仓', task.exclude.length ? `排除 ${task.exclude.join(', ')}` : '',
      task.scope?.lines ? `${task.scope.files} 个源文件，${task.scope.lines.toLocaleString()} 行` : ''].filter(Boolean).join('；'))),
    item('检视层', Object.fromEntries(LAYERS)[task.layers] || task.layers),
    item('L2 模式', (L2_STYLES.find(([v]) => v === task.l2_style) || L2_STYLES[1])[1]),
    item('L2 切片', (() => {
      const [, title, limit] = SLICINGS.find(([v]) => v === task.slicing?.strategy) || SLICINGS[0];
      return limit ? `${title}（每片 ≤ ${task.slicing.max_lines || limit} 行）` : title;
    })()),
    item('创建', `${task.created_by} · ${fmtTime(task.created_at)}`),
    task.scheduled_at && item('定时开始', fmtTime(task.scheduled_at)),
    task.dependencies?.length > 0 && item('依赖代码仓', h('div', { class: 'small' }, task.dependencies.map((d) =>
      h('div', {}, h('b', {}, d.path), ` @ ${d.branch}`, d.commit ? h('code', { class: 'muted' }, ` ${d.commit.slice(0, 8)}`) : '')))),
    item('耗时', seconds != null ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
      : task.started_at ? '执行中' : RUNNING.includes(task.status) ? '排队中' : '未开始'),
    item('配置版本', `#${task.config_revision}${Object.keys(task.topic_revisions || {}).length
      ? `；主题版本 ${Object.entries(task.topic_revisions).map(([t, r]) => `${t} #${r}`).join('、')}` : ''}`));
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

const costLine = (calls) => (calls.length ? h('p', { class: 'small muted', style: 'margin:10px 0 0' }, calls.map((c) =>
  `${c.layer.toUpperCase()}：${c.calls} 次调用（失败 ${c.failed}），输入 ${c.input_tokens} / 输出 ${c.output_tokens} tokens，累计 ${c.duration}s`).join('；')) : '');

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

// 问题列表：按分类标签页切换；人工确认/驳回后刷新列表并回调 onReviewed
function issuesSection(issues, link, onReviewed) {
  const list = h('div', { class: 'issues' });
  const tabs = h('div', { class: 'tabs' });
  const help = h('p', { class: 'small muted' });
  const reviewed = () => { show(); onReviewed(); };
  // 默认打开第一个有问题的等级（C1 → C4）
  if (!issues.some(FILTERS.find(([key]) => key === currentFilter)[2]))
    currentFilter = (FILTERS.slice(0, 4).find(([, , f]) => issues.some(f)) || FILTERS[0])[0];
  const show = () => {
    const match = FILTERS.find(([key]) => key === currentFilter)[2];
    tabs.replaceChildren(...FILTERS.map(([key, title, f]) => h('button', {
      class: key === currentFilter ? 'active' : '', onclick: () => { currentFilter = key; show(); },
    }, `${title}（${issues.filter(f).length}）`)));
    help.textContent = FILTER_HELP[currentFilter];
    const rows = issues.filter(match);
    list.replaceChildren(...(rows.length ? rows.map((i) => issueCard(i, link, reviewed)) : [h('div', { class: 'card empty' }, '没有问题')]));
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
    `${task.repo} · ${task.branch}${task.commit_sha ? ' @ ' + task.commit_sha.slice(0, 8) : ''}`, taskActions(task, reload));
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
    h('details', { class: 'card' }, h('summary', {}, '执行过程与模型调用'), h('div', { style: 'margin-top:12px' }, progress, cost)));
  const link = (file, line) => codeLink(detail.browse_url, task.commit_sha, file, line);
  const issues = await api(`/api/tasks/${id}/issues`);
  const refreshStats = async () => funnel.replaceChildren(...overview((await api(`/api/tasks/${id}`)).stats));
  const counts = {};
  issues.forEach((i) => { counts[i.group] = (counts[i.group] || 0) + 1; });
  const open = (fn) => () => fn().catch((err) => toast(err.message, true));
  const s = detail.stats;
  view.append(h('div', { class: 'finding-tools' },
    h('button', { type: 'button', onclick: open(() => candidatesModal(id, 'l1', link)), disabled: !s.l1.candidates }, `L1 原始候选（${s.l1.candidates}）`),
    h('button', { type: 'button', onclick: open(() => candidatesModal(id, 'l2', link)), disabled: !s.l2.candidates }, `L2 原始候选（${s.l2.candidates}）`),
    h('button', { type: 'button', onclick: open(() => dedupModal(id, link)) }, '去重分组'),
    h('button', { type: 'button', class: 'primary', onclick: () => exportModal(id, counts) }, '导出')),
  ...issuesSection(issues, link, refreshStats));
}
