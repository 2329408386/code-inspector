// 评测：重复执行同一任务 N 轮，看一致性、按规则统计、成本与 L4 建议
import { api, costTable, fmtTime, h, isAdmin, kpi, pageHead, pct, section, table, tabbed } from './lib.js';
import { ruleBoard } from './ruleboard.js';
import { createPanel, taskForm } from './taskform.js';
import { statusBadge } from './tasks.js';

export async function render(view) {
  const form = isAdmin() && createPanel('新建评测', await taskForm(async (body) => {
    const res = await api('/api/evals', { method: 'POST', body });
    location.hash = `#/eval/${res.batch}`;
  }, { withRounds: true }));
  view.append(pageHead('评测', '同一个 commit 用同一配置重复扫描 N 轮，看结果是否稳定、L3 判得准不准，并给出 L4 改进建议。', form && form.toggle),
    form ? form.panel : '');
  const batches = await api('/api/evals');
  view.append(section('评测记录', '', table([
    ['评测', (b) => h('a', { href: `#/eval/${b.batch}` }, b.name || b.batch.slice(0, 8))],
    ['代码仓', (b) => b.repo], ['分支 / commit', (b) => `${b.branch} @ ${(b.commit_sha || '').slice(0, 8)}`],
    ['配置版本', (b) => `#${b.config_revision}`], ['进度', (b) => `${b.finished} / ${b.rounds}`],
    ['创建时间', (b) => fmtTime(b.created_at)],
  ], batches, '还没有评测'), { flush: true }));
}

const ADVICE_LEVEL = { warn: '建议修改', info: '提示', ok: '良好' };

export async function renderDetail(view, batch) {
  const data = await api(`/api/evals/${batch}`);
  const t0 = data.tasks[0];
  view.append(
    pageHead(t0?.name || `评测 ${batch.slice(0, 8)}`,
      t0 ? `${t0.repo} · ${t0.branch} @ ${(t0.commit_sha || '').slice(0, 8)} · ${data.tasks.length} 轮` : ''),
    h('div', { class: 'kpis' },
      kpi('问题一致性', pct(data.consistency), '各轮问题的交集 / 并集', 'var(--primary)'),
      kpi('L1 一致性', pct(data.layers.l1), '工具扫描，应接近 100%'),
      kpi('L2 一致性', pct(data.layers.l2), 'LLM 直扫'),
      kpi('L3 结论一致率', pct(data.layers.l3), '各轮都出现的问题'),
      kpi('L3 准确率', pct(data.l3_accuracy), '与人工结论对比')),
    tabbed([
      ['rules', `按规则（${data.rules.length}）`, () => section('按规则',
        '各轮去重后统计（同一问题多轮出现只计一次）；条形为命中与去向，点击色块或数字查看具体问题', ruleBoard(data.rules, { batch }))],
      ['advice', `L4 建议（${data.advice.length}）`, () => section('L4 建议', '只给建议，由管理员在配置中心采纳', data.advice.length
        ? h('ul', { class: 'advice' }, data.advice.map((a) => h('li', {},
          h('span', { class: `badge ${a.level}` }, ADVICE_LEVEL[a.level] || a.level),
          h('span', { class: 'target' }, a.target), h('span', {}, a.text))))
        : h('div', { class: 'empty' }, '暂无建议'))],
      ['rounds', `各轮任务（${data.tasks.length}）`, () => section('各轮任务', '', table([
      ['轮次', (t) => h('a', { href: `#/task/${t.id}` }, `第 ${t.round} 轮`)], ['状态', (t) => statusBadge(t)],
      ['开始', (t) => fmtTime(t.started_at)], ['结束', (t) => fmtTime(t.finished_at)],
    ], data.tasks), { flush: true })],
      ['cost', '成本', () => section('成本', '', costTable(data.cost), { flush: true })],
    ], 'rules'));
}
