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

export async function renderDetail(view, batch) {
  const data = await api(`/api/evals/${batch}`);
  view.append(
    h('h2', {}, `评测 ${batch.slice(0, 8)}`),
    h('div', { class: 'card row' },
      h('div', { class: 'grow' }, h('div', { class: 'muted small' }, '一致性（各轮问题的交集 / 并集）'), h('b', { style: 'font-size:22px' }, pct(data.consistency))),
      h('div', { class: 'grow' }, h('div', { class: 'muted small' }, 'L3 准确率'), h('b', { style: 'font-size:22px' }, pct(data.l3_accuracy)))),
    h('h3', {}, '各轮任务'),
    h('div', { class: 'card' }, table([
      ['轮次', (t) => h('a', { href: `#/task/${t.id}` }, `第 ${t.round} 轮`)], ['状态', (t) => badge(t.status)],
      ['开始', (t) => fmtTime(t.started_at)], ['结束', (t) => fmtTime(t.finished_at)],
    ], data.tasks)),
    h('h3', {}, '规则有效率（基于人工判断）'),
    h('div', { class: 'card' }, table([
      ['规则', (r) => r.rule_id], ['命中', (r) => r.hits], ['已判断', (r) => r.reviewed], ['确认', (r) => r.confirmed], ['有效率', (r) => pct(r.rate)],
    ], data.rules, '暂无已完成的轮次')));
}
