// 评测：重复执行同一任务 N 轮，看一致性和按规则的有效率
import { api, badge, fmtTime, h, isAdmin, table } from '../lib.js';
import { taskForm } from './tasks.js';

const pct = (v) => (v == null ? '-' : `${(v * 100).toFixed(1)}%`);

export async function render(view) {
  view.append(h('h2', {}, '评测'));
  if (isAdmin()) {
    view.append(await taskForm(async (body) => {
      const res = await api('/api/evals', { method: 'POST', body });
      location.hash = `#/eval/${res.batch}`;
    }, { withRounds: true }));
  }
  const batches = await api('/api/evals');
  view.append(h('div', { class: 'card' }, table([
    ['评测', (b) => h('a', { href: `#/eval/${b.batch}` }, b.batch.slice(0, 8))],
    ['代码仓', (b) => b.repo], ['分支 / commit', (b) => `${b.branch} @ ${(b.commit_sha || '').slice(0, 8)}`],
    ['配置版本', (b) => `#${b.config_revision}`], ['进度', (b) => `${b.finished} / ${b.rounds}`],
    ['创建时间', (b) => fmtTime(b.created_at)],
  ], batches, '还没有评测')));
}

const ADVICE_LEVEL = { warn: '建议修改', info: '提示', ok: '良好' };

export async function renderDetail(view, batch) {
  const data = await api(`/api/evals/${batch}`);
  const metric = (title, value, note) => h('div', {}, h('div', { class: 'muted small' }, title), h('b', {}, pct(value)),
    note && h('div', { class: 'muted small' }, note));
  view.append(
    h('h2', {}, `评测 ${batch.slice(0, 8)}`),
    h('div', { class: 'card metrics' },
      metric('问题一致性', data.consistency, '各轮问题的交集 / 并集'),
      metric('L1 一致性', data.layers.l1, '应接近 100%'),
      metric('L2 一致性', data.layers.l2),
      metric('L3 结论一致率', data.layers.l3, '各轮都出现的问题'),
      metric('L3 准确率', data.l3_accuracy, '与人工结论对比')),
    h('h3', {}, 'L4 建议'),
    h('div', { class: 'card' }, data.advice.length
      ? h('ul', { class: 'advice' }, data.advice.map((a) => h('li', {},
        h('span', { class: `badge ${a.level}` }, ADVICE_LEVEL[a.level] || a.level), h('span', { class: 'target' }, a.target), h('span', {}, a.text))))
      : h('p', { class: 'muted' }, '暂无建议')),
    h('h3', {}, '各轮任务'),
    h('div', { class: 'card' }, table([
      ['轮次', (t) => h('a', { href: `#/task/${t.id}` }, `第 ${t.round} 轮`)], ['状态', (t) => badge(t.status)],
      ['开始', (t) => fmtTime(t.started_at)], ['结束', (t) => fmtTime(t.finished_at)],
    ], data.tasks)),
    h('h3', {}, '规则有效率（基于人工判断）'),
    h('div', { class: 'card' }, table([
      ['规则', (r) => r.rule_id], ['命中', (r) => r.hits], ['已判断', (r) => r.reviewed], ['确认', (r) => r.confirmed], ['有效率', (r) => pct(r.rate)],
    ], data.rules, '暂无已完成的轮次')),
    h('h3', {}, '成本'),
    h('div', { class: 'card' }, table([
      ['层', (c) => c.layer.toUpperCase()], ['调用次数', (c) => c.calls], ['失败', (c) => c.failed],
      ['输入 tokens', (c) => c.input_tokens], ['输出 tokens', (c) => c.output_tokens], ['累计耗时', (c) => `${c.duration}s`],
    ], data.cost, '没有模型调用记录')));
}
