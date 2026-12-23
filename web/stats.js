// 统计：最近若干次成功扫描的阶段漏斗、按规则统计与模型成本。同一问题（指纹）只按最近一次计。
import { api, costTable, h, ruleTable } from './lib.js';
import { funnelCard } from './tasks.js';

let filter = { repo: '', limit: 20 };

export async function render(view) {
  const repos = await api('/api/configs/repo');
  const repo = h('select', {}, h('option', { value: '' }, '全部代码仓'), repos.map((r) => h('option', { value: r.name }, r.name)));
  const limit = h('select', {}, [10, 20, 50, 100].map((n) => h('option', { value: n }, `最近 ${n} 次扫描`)));
  repo.value = filter.repo;
  limit.value = filter.limit;
  const body = h('div', {});
  const load = async () => {
    filter = { repo: repo.value, limit: Number(limit.value) };
    const data = await api(`/api/stats?repo=${encodeURIComponent(filter.repo)}&limit=${filter.limit}`);
    body.replaceChildren(
      h('p', { class: 'muted small' }, `统计了 ${data.tasks} 次成功的扫描。目标：L1、L2 尽量多发现；L3 尽量拦截非问题，交给用户的准确率越高越好，误拦截越少越好。`),
      funnelCard(data.funnel),
      h('h3', {}, '按规则'),
      h('div', { class: 'card' }, ruleTable(data.rules)),
      h('h3', {}, '模型成本'),
      h('div', { class: 'card' }, costTable(data.cost)));
  };
  repo.addEventListener('change', load);
  limit.addEventListener('change', load);
  view.append(h('div', { class: 'row' }, h('h2', { class: 'grow' }, '统计'), repo, limit), body);
  await load();
}
