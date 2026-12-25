// 统计页的两块：按规则统计（堆叠条形图 + 排序 / 筛选，数字可点开看具体问题）、按维度对比（切片策略 / 主题版本 / 检视层）。
import { api, badge, h, modal, pct, table } from './lib.js';

// 去向的颜色：C1→C4 由深到浅（同一色相的严重程度），拦截为浅灰
export const OUTCOMES = [
  { key: 'C1', name: 'C1 致命', color: '#b42318' },
  { key: 'C2', name: 'C2 严重', color: '#e4572e' },
  { key: 'C3', name: 'C3 一般', color: '#f2a93b' },
  { key: 'C4', name: 'C4 提示', color: '#9fb3c8' },
  { key: 'intercepted', name: 'L3 拦截', color: '#dde3e8' },
];

const SORTS = [
  ['hits', '命中数'], ['manual', 'C1 + C2'], ['intercept_rate', '拦截率'], ['precision', '准确率'], ['rejected', '人工驳回'],
];

// 某条规则某个去向 / 人工结论下的问题
async function showIssues(params, title) {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)).toString();
  const issues = await api(`/api/stats/issues?${q}`);
  const decision = { confirmed: '人工确认', rejected: '人工驳回' };
  modal(title, issues.length ? h('div', { class: 'drill' }, issues.map((i) => h('div', { class: 'drill-item' },
    h('div', { class: 'drill-head' },
      ['C1', 'C2', 'C3', 'C4'].includes(i.group) ? badge(i.group) : h('span', { class: 'badge' }, 'L3 拦截'),
      i.review_decision && h('span', { class: `badge ${i.review_decision}` }, decision[i.review_decision]),
      h('b', {}, i.title)),
    h('div', { class: 'small muted' }, h('a', { href: `#/task/${i.task_id}` }, `${i.file}:${i.line}`),
      i.method ? ` · ${i.method}` : '', ` · ${i.sources.join(' + ')}`),
    i.verdict_reason && h('div', { class: 'small drill-reason' }, i.verdict_reason),
    i.review_comment && h('div', { class: 'small drill-reason' }, `人工理由：${i.review_comment}`))))
    : h('div', { class: 'empty' }, '没有问题'));
}

function stackedBar(rule, max, drill) {
  const bar = h('div', { class: 'stack', style: `width:${Math.max(4, (rule.hits / max) * 100)}%` });
  OUTCOMES.filter((o) => rule[o.key]).forEach((o) => bar.append(h('button', {
    type: 'button', class: 'seg', style: `flex:${rule[o.key]};background:${o.color}`,
    title: `${o.name}：${rule[o.key]}（点击查看）`,
    onclick: () => drill({ group: o.key }, `${rule.rule_id} · ${o.name}`),
  })));
  return bar;
}

export function ruleBoard(rules, filter) {
  const view = { layer: '', sort: 'hits', query: '', all: false };
  const TOP = 12;                     // 规则多时默认只显示前 12 条，可展开
  const body = h('div', {});
  const chips = [['', '全部'], ['l1', 'L1 工具'], ['l2', 'L2 LLM']].map(([value, text]) => h('button', {
    type: 'button', class: 'chip', onclick: () => { view.layer = value; draw(); } }, text));
  const sort = h('select', { onchange: () => { view.sort = sort.value; draw(); } },
    SORTS.map(([v, t]) => h('option', { value: v }, `按${t}排序`)));
  const search = h('input', {
    placeholder: '搜索规则', oninput: () => { view.query = search.value.trim().toLowerCase(); draw(); },
  });
  const drill = (params, title) => showIssues({ ...filter, ...params }, title).catch(() => {});
  const num = (rule, value, params, title) => (value
    ? h('button', {
      type: 'button', class: 'num-link',
      onclick: () => drill({ rule: rule.rule_id, ...params }, `${rule.rule_id} · ${title}`),
    }, value)
    : h('span', { class: 'muted' }, '0'));

  function draw() {
    chips.forEach((c, i) => c.classList.toggle('active', ['', 'l1', 'l2'][i] === view.layer));
    const visible = (r) => (!view.layer || r.layer === view.layer)
      && (!view.query || r.rule_id.toLowerCase().includes(view.query));
    const rows = rules.filter(visible)
      .sort((a, b) => (b[view.sort] ?? -1) - (a[view.sort] ?? -1) || b.hits - a.hits);
    const max = Math.max(1, ...rows.map((r) => r.hits));
    const shown = view.all || view.query ? rows : rows.slice(0, TOP);
    const more = rows.length - shown.length;
    const toggle = rows.length > TOP && !view.query && h('button', { type: 'button', class: 'rb-more',
      onclick: () => { view.all = !view.all; draw(); } }, view.all ? '收起' : `显示全部 ${rows.length} 条规则（还有 ${more} 条）`);
    body.replaceChildren(rows.length ? h('div', { class: 'rule-board' },
      h('div', { class: 'rb-row rb-head' }, h('span', {}, '规则'), h('span', {}, '命中与去向'), h('span', {}, '命中'),
        h('span', {}, 'C1 + C2'), h('span', {}, '拦截率'), h('span', {}, '确认 / 驳回'), h('span', {}, '准确率')),
      shown.map((r) => h('div', { class: 'rb-row' },
        h('span', { class: 'rb-name' },
          h('span', { class: `layer-tag ${r.layer}` }, r.layer.toUpperCase()),
          h('code', { title: r.rule_id }, r.rule_id)),
        h('span', { class: 'rb-bar' }, stackedBar(r, max, (p, t) => drill({ rule: r.rule_id, ...p }, t))),
        num(r, r.hits, {}, '全部命中'),
        h('span', {},
          num(r, r.C1, { group: 'C1' }, 'C1'), h('span', { class: 'muted' }, ' + '),
          num(r, r.C2, { group: 'C2' }, 'C2')),
        h('span', {}, pct(r.intercept_rate)),
        h('span', {}, num(r, r.confirmed, { decision: 'confirmed' }, '人工确认'), h('span', { class: 'muted' }, ' / '),
          num(r, r.rejected, { decision: 'rejected' }, '人工驳回')),
        h('span', {}, pct(r.precision)))), toggle)
      : h('div', { class: 'empty' }, '没有符合条件的规则'));
  }
  draw();
  return h('div', {},
    h('div', { class: 'rb-tools' }, h('div', { class: 'row' }, chips), search, sort,
      h('div', { class: 'legend' }, OUTCOMES.map((o) => h('span', {}, h('i', { style: `--c:${o.color}` }), o.name)))),
    body);
}

// ---------------------------------------------------------------- 按维度对比

const DIMENSIONS = [['l2_style', 'L2 模式'], ['slicing', '切片策略'], ['topic_version', '主题版本'], ['layers', '检视层']];
const METRICS = [
  { key: 'l2_stability', name: 'L2 稳定性', note: '评测批次内各轮 L2 候选的一致性', rate: true, good: 'high' },
  { key: 'issue_stability', name: '结果稳定性', note: '评测批次内各轮 C1–C4 问题的一致性', rate: true, good: 'high' },
  { key: 'intercept', name: 'L3 拦截率', note: '去重后的问题被 L3 拦截的比例', rate: true },
  { key: 'false_positive', name: '误报率', note: 'C1、C2 中人工驳回的比例（已判断的）', rate: true, good: 'low' },
  { key: 'per_kline', name: '问题 / 千行', note: '每千行代码交给用户（C1–C4）的问题数', fmt: (v) => v.toFixed(1) },
  { key: 'minutes_per_kline', name: '耗时 / 千行', note: '每千行代码的扫描分钟数', fmt: (v) => `${v.toFixed(1)} 分`, good: 'low' },
  { key: 'l2_calls', name: 'L2 调用', note: '每次扫描的 L2 调用次数', fmt: (v) => Math.round(v) },
];

function meter(value, best) {
  return h('div', { class: `meter${best ? ' best' : ''}` },
    h('span', { class: 'meter-track' }, h('i', { style: `width:${value * 100}%` })),
    h('b', {}, pct(value)));
}

export function compareBoard(filter) {
  const body = h('div', { class: 'empty' }, '加载中…');
  const chips = DIMENSIONS.map(([value, text]) =>
    h('button', { type: 'button', class: 'chip', onclick: () => load(value) }, text));
  async function load(dimension) {
    chips.forEach((c, i) => c.classList.toggle('active', DIMENSIONS[i][0] === dimension));
    const groups = await api(`/api/stats/compare?${new URLSearchParams({ ...filter, dimension, limit: 100 })}`);
    // 每列标出最好的一组（至少两组有值时）
    const best = Object.fromEntries(METRICS.filter((m) => m.good).map((m) => {
      const values = groups.map((g) => g[m.key]).filter((v) => v != null);
      return [m.key, values.length >= 2 ? (m.good === 'high' ? Math.max(...values) : Math.min(...values)) : null];
    }));
    body.replaceChildren(groups.length ? h('div', { class: 'table-scroll' }, table([
      [DIMENSIONS.find(([v]) => v === dimension)[1], (g) => h('b', {}, g.label)],
      ['扫描', (g) => h('span', {}, g.tasks,
        g.batches ? h('span', { class: 'muted small' }, `（评测 ${g.batches} 批）`) : '')],
      ...METRICS.map((m) => [h('span', { title: m.note }, m.name), (g) => {
        const v = g[m.key];
        if (v == null) return h('span', { class: 'muted' }, '-');
        if (m.rate) return meter(v, best[m.key] === v);
        return h('span', { class: best[m.key] === v ? 'best-num' : '' }, m.fmt(v));
      }]),
    ], groups)) : h('div', { class: 'empty' }, '没有成功的扫描'));
  }
  load('l2_style');
  return h('div', {}, h('div', { class: 'rb-tools' }, h('div', { class: 'row' }, chips),
    h('span', { class: 'muted small' }, '稳定性来自评测（同一 commit 重复执行）；误报率需要人工判断；绿色为该列最好的一组')), body);
}
