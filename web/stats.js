// 统计：拦截率 / 有效率指标、某代码仓每次扫描的趋势折线、阶段漏斗、按规则统计与模型成本。
// 汇总部分同一问题（指纹）只按最近一次计；趋势图每次扫描一个点。
import { api, costTable, fmtShort, h, kpi, pageHead, pct, section, table, tabbed } from './lib.js';
import { compareBoard, ruleBoard } from './ruleboard.js';
import { lineChart } from './chart.js';
import { funnelCard, rateKpis } from './taskdetail.js';

let filter = null;
let currentTab = 'trend';

export const RATE_SERIES = [
  { key: 'l1_intercept', name: 'L1 拦截率', color: 'var(--series-1)',
    detail: (p) => `${p.l1_intercepted} / ${p.l1_found}` },
  { key: 'l2_intercept', name: 'L2 拦截率', color: 'var(--series-2)',
    detail: (p) => `${p.l2_intercepted} / ${p.l2_found}` },
  { key: 'valid', name: '有效率', color: 'var(--series-3)', detail: (p) => `${p.manual - p.rejected} / ${p.manual}` },
];

// 横轴刻度：跨天时显示日期，同一天内显示时间
function axisLabel(points, p) {
  const day = (q) => (q.finished_at || '').slice(0, 10);
  const text = fmtShort(p.finished_at);
  return new Set(points.map(day)).size > 1 ? `${text.slice(0, 5)} ${text.slice(-5)}` : text.slice(-5);
}

function trendSection(repo, points) {
  if (!repo) return section('趋势', '', h('div', { class: 'empty' }, '选择一个代码仓，查看它每次扫描的拦截率与有效率变化'));
  const body = points.length
    ? [lineChart(points.map((p) => ({
      ...p, label: axisLabel(points, p), onClick: () => { location.hash = `#/task/${p.task}`; },
    })), RATE_SERIES, {
      tooltipHead: (p) => `${fmtShort(p.finished_at)} · ${p.name || p.task.slice(0, 8)}`
        + (p.eval_batch ? ` · 评测第 ${p.round} 轮` : ''),
    }),
    h('details', { class: 'evidence', style: 'margin-top:10px' }, h('summary', {}, '数据表'), table([
      ['扫描', (p) => h('a', { href: `#/task/${p.task}` }, p.name || p.task.slice(0, 8))],
      ['完成时间', (p) => fmtShort(p.finished_at)],
      ['commit', (p) => h('code', {}, (p.commit_sha || '').slice(0, 8))],
      ...RATE_SERIES.map((sr) => [sr.name, (p) => `${pct(p[sr.key])}（${sr.detail(p)}）`]),
    ], [...points].reverse()))]
    : h('div', { class: 'empty' }, '这个代码仓还没有成功的扫描');
  return section('每次扫描的拦截率与有效率', '悬停查看详情，点击跳到该次扫描', body);
}

const query = (f) => api(`/api/stats?repo=${encodeURIComponent(f.repo)}&limit=${f.limit}`);

export async function render(view) {
  const first = filter && query(filter);     // 选过代码仓时，统计与代码仓列表并行读取
  const repos = await api('/api/configs/repo');
  filter ??= { repo: repos[0]?.name || '', limit: 20 };
  const repo = h('select', {}, h('option', { value: '' }, '全部代码仓'),
    repos.map((r) => h('option', { value: r.name }, r.name)));
  const limit = h('select', {}, [10, 20, 50, 100].map((n) => h('option', { value: n }, `最近 ${n} 次扫描`)));
  repo.value = filter.repo;
  limit.value = filter.limit;
  const body = h('div', {});
  const load = async (pending) => {
    filter = { repo: repo.value, limit: Number(limit.value) };
    const data = await (pending || query(filter));     // 选了代码仓时 data.trend 为每次扫描的趋势
    // 顶部是关键指标，下面按主题分成标签页，避免一页从上到下堆满
    const scope = { ...filter };
    body.replaceChildren(
      h('div', { class: 'kpis' }, kpi('统计的扫描', data.tasks, '成功完成的扫描次数'), rateKpis(data.funnel.rates)),
      tabbed([
        ['trend', '趋势', () => trendSection(scope.repo, data.trend)],
        ['funnel', '阶段漏斗', () => section('阶段漏斗', 'L1、L2 尽量多发现，L3 尽量拦截非问题', funnelCard(data.funnel, true))],
        ['compare', '维度对比', () => section('按维度对比', '同一代码仓用不同 L2 模式、切片策略、主题版本、检视层扫描的效果', compareBoard(scope))],
        ['rules', `规则（${data.rules.length}）`, () => section('按规则',
          '条形长度为命中数，颜色为去向；点击色块或数字查看具体问题（同一问题按最近一次计）', ruleBoard(data.rules, scope))],
        ['cost', '模型成本', () => section('模型成本', '', costTable(data.cost), { flush: true })],
      ], currentTab, (key) => { currentTab = key; }));
  };
  repo.addEventListener('change', () => load());
  limit.addEventListener('change', () => load());
  view.append(pageHead('统计', '看 L3 拦截了多少、交给用户的问题有多少是有效的，以及它们随每次扫描的变化。', repo, limit), body);
  await load(first);
}
