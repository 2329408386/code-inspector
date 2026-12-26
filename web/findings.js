// 任务详情的三个弹窗：L1 / L2 原始候选、去重分组、导出问题与人工分析结果。
import { api, badge, download, h, modal, toast } from './lib.js';

const GROUP_TITLES = { C1: 'C1 致命', C2: 'C2 严重', C3: 'C3 一般', C4: 'C4 提示', intercepted: 'L3 拦截', existing: '存量',
  dismissed: '已驳回' };
const groupBadge = (group) => (['C1', 'C2', 'C3', 'C4'].includes(group) ? badge(group)
  : h('span', { class: `badge ${group === 'intercepted' ? '' : 'info'}` }, GROUP_TITLES[group] || '未进入问题'));

let cache = null;          // { id, data }：同一任务的候选只取一次
async function load(id) {
  if (cache?.id !== id) cache = { id, data: await api(`/api/tasks/${id}/candidates`) };
  return cache.data;
}

// 候选 → 它最终归入的问题
function owners(data) {
  const byCandidate = {};
  for (const g of data.groups) for (const cid of g.candidates) byCandidate[cid] = g;
  return byCandidate;
}

function candidateRow(c, owner, link, { showLayer = false } = {}) {
  return h('div', { class: 'cand' },
    h('div', { class: 'cand-main' },
      h('div', { class: 'cand-title' },
        showLayer && h('span', { class: `layer-tag ${c.layer}` }, c.layer === 'l1' ? c.source : 'L2'),
        h('b', {}, c.title)),
      h('div', { class: 'small muted' },
        link(c.file, c.line), ' · ', h('code', {}, c.rule_id), c.method ? ` · ${c.method}` : ''),
      c.reason && h('details', { class: 'cand-reason' },
        h('summary', {}, '说明'), h('div', { class: 'small' }, c.reason))),
    owner !== undefined && h('div', { class: 'cand-owner', title: owner ? `归入问题：${owner.title}` : '' },
      owner ? groupBadge(owner.group) : h('span', { class: 'badge' }, '未进入问题')));
}

// L1 / L2 原始候选：按文件分组，可按规则筛选、搜索
export async function candidatesModal(id, layer, link) {
  const data = await load(id);
  const owner = owners(data);
  const items = data.candidates.filter((c) => c.layer === layer);
  const rules = [...new Set(items.map((c) => c.rule_id))].sort();
  const rule = h('select', {}, h('option', { value: '' }, `全部规则（${rules.length}）`),
    rules.map((r) => h('option', { value: r }, r)));
  const search = h('input', { placeholder: '搜索文件 / 标题' });
  const list = h('div', { class: 'cand-list' });
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    const rows = items.filter((c) => (!rule.value || c.rule_id === rule.value)
      && (!q || `${c.file} ${c.title}`.toLowerCase().includes(q)));
    const files = {};
    rows.forEach((c) => (files[c.file] ??= []).push(c));
    list.replaceChildren(...(rows.length ? Object.entries(files).map(([file, cs]) => h('div', { class: 'cand-file' },
      h('div', { class: 'cand-file-head' }, h('code', {}, file), h('span', { class: 'muted small' }, `${cs.length} 条`)),
      cs.map((c) => candidateRow(c, owner[c.id] ?? null, link, { showLayer: layer === 'l1' }))))
      : [h('div', { class: 'empty' }, '没有候选')]));
  };
  rule.addEventListener('change', draw);
  search.addEventListener('input', draw);
  draw();
  const kept = items.filter((c) => owner[c.id]).length;
  modal(`${layer.toUpperCase()} 原始候选（${items.length} 条）`, h('div', {},
    h('p', { class: 'small muted' }, `去重前 ${layer === 'l1' ? '工具' : '模型'}报出的全部候选；右侧为它最终归入的问题的去向。`,
      `${kept} 条进入了问题列表${items.length - kept ? `，${items.length - kept} 条没有（如超出改动范围、规则已停用）` : ''}。`),
    h('div', { class: 'rb-tools' }, rule, search), list), [], { wide: true });
}

// 去重分组：每个问题由哪些候选合并而来；L3 认定同一根因的合并单独列出
export async function dedupModal(id, link) {
  const data = await load(id);
  const byId = Object.fromEntries(data.candidates.map((c) => [c.id, c]));
  const byFingerprint = {};
  data.candidates.forEach((c) => (byFingerprint[c.fingerprint] ??= []).push(c));
  const merged = data.groups.filter((g) => g.candidates.length > 1);
  const onlyMerged = h('input', { type: 'checkbox', checked: true });
  const list = h('div', { class: 'dedup-list' });
  const draw = () => {
    const groups = onlyMerged.checked ? merged : data.groups;
    list.replaceChildren(...(groups.length ? groups.map((g) => {
      const members = g.candidates.map((cid) => byId[cid]);
      const sameCause = new Set(g.same_cause);
      const direct = members.filter((c) => !sameCause.has(c.fingerprint));
      const layers = new Set(members.map((c) => c.layer));
      return h('div', { class: 'dedup' },
        h('div', { class: 'dedup-head' }, groupBadge(g.group), h('b', {}, g.title),
          h('span', { class: 'small muted' }, link(g.file, g.line)),
          h('span', { class: 'dedup-count' }, `${members.length} 条 → 1 个`, layers.size > 1 ? ' · L1 + L2 都发现' : '')),
        h('div', { class: 'dedup-members' },
          h('div', { class: 'dedup-label small muted' }, '归一去重（同一位置、同一类别）'),
          direct.map((c) => candidateRow(c, undefined, link, { showLayer: true })),
          g.same_cause.length > 0 && h('div', { class: 'dedup-label small muted' }, 'L3 判定为同一根因，一并合并'),
          g.same_cause.flatMap((fp) => (byFingerprint[fp] || [])
            .map((c) => candidateRow(c, undefined, link, { showLayer: true })))));
    }) : [h('div', { class: 'empty' }, '没有合并了多条候选的问题')]));
  };
  onlyMerged.addEventListener('change', draw);
  draw();
  const total = data.candidates.length;
  const same = data.groups.reduce((n, g) => n + g.same_cause.length, 0);
  modal('去重分组', h('div', {},
    h('div', { class: 'dedup-summary' },
      h('div', {}, h('b', {}, total), h('span', {}, '条原始候选')), h('span', { class: 'arrow' }, '→'),
      h('div', {}, h('b', {}, data.groups.length + same), h('span', {}, '个归一去重后的问题')),
      h('span', { class: 'arrow' }, '→'),
      h('div', {}, h('b', {}, data.groups.length), h('span', {}, `个问题（L3 同根因合并 ${same} 个）`))),
    h('p', { class: 'small muted' }, '归一去重：同一文件、同一类别、行号相近（同一方法内）的候选视为同一问题，L1 和 L2 都报出时合并来源。',
      'L3 判别时，同一根因在多处出现的问题再合并为一个，其余位置列在问题的“也出现在”。'),
    h('label', { class: 'check' }, onlyMerged, '只看合并了多条候选的问题'), list), [], { wide: true });
}

// 导出：按级别（可多选）、人工结论筛选，CSV（Excel 可直接打开）或 JSON
export function exportModal(id, counts) {
  const boxes = Object.entries(GROUP_TITLES).map(([key, title]) => {
    const box = h('input', { type: 'checkbox', checked: key === 'C1' || key === 'C2' });
    const count = h('span', { class: 'muted small' }, `（${counts[key] || 0}）`);
    return { key, box, el: h('label', { class: 'check' }, box, title, count) };
  });
  const options = (pairs) => pairs.map(([v, t]) => h('option', { value: v }, t));
  const reviewed = h('select', {}, options([
    ['all', '全部'], ['reviewed', '只要已人工判断的'], ['confirmed', '只要人工确认的'], ['rejected', '只要人工驳回的']]));
  const format = h('select', {}, options([['csv', 'CSV（Excel 可直接打开）'], ['json', 'JSON']]));
  modal('导出问题与人工分析', h('div', { class: 'export-form' },
    h('label', {}, '级别（可多选）', h('div', { class: 'checks' }, boxes.map((b) => b.el))),
    h('label', {}, '人工结论', reviewed), h('label', {}, '格式', format),
    h('p', { class: 'small muted' }, '包含问题说明、触发场景、修复建议、L3 结论，以及人工结论、原因、理由和判断人。')), [
    ['取消', (close) => close()],
    ['导出', async (close) => {
      const groups = boxes.filter((b) => b.box.checked).map((b) => b.key);
      if (!groups.length) { toast('请至少选择一个级别', true); return; }
      try {
        const params = new URLSearchParams({
          groups: groups.join(','), reviewed: reviewed.value, format: format.value,
        });
        await download(`/api/tasks/${id}/export?${params}`);
        close();
      } catch (err) { toast(err.message, true); }
    }, 'primary'],
  ]);
}
