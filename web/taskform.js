// 新建扫描 / 评测的表单：左侧分组填写，右侧显示预估耗时、夜间扫描和开始按钮。
// 选代码仓后带出它的默认检查主题和目录，可临时修改；可勾选“夜间扫描”定时开始。
// 导入的代码（地址 upload:<编号>）没有分支，改为选版本。
import { api, fmtShort, groupTopics, h, lines, toast } from './lib.js';
const pad = (n) => String(n).padStart(2, '0');
const localValue = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
  + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;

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
  const chips = presets.map(([text, when]) => h('button', {
    type: 'button', class: 'chip', onclick: () => { at.value = localValue(when()); mark(); },
  }, text));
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

const uploadId = (url) => ((url || '').startsWith('upload:') ? url.slice(7) : '');

// 导入代码的版本下拉框：第一项“最新版本”（值为空），其余值为 commit
function versionSelect(url, latest = '最新版本') {
  const select = h('select', {}, h('option', { value: '' }, latest));
  api(`/api/uploads/${uploadId(url)}/versions`).then((versions) => select.append(...versions.map((v, i) => h('option',
    { value: v.commit }, `${fmtShort(v.time)} · ${v.title}${v.note ? ` · ${v.note}` : ''}${i ? '' : '（最新）'}`))))
    .catch((err) => toast(err.message, true));
  return select;
}

// 依赖仓：显示代码仓配置的依赖，分支（导入的依赖为版本）可临时修改，只对这次任务生效
function depsBranchBox() {
  const el = h('div', { class: 'tf-wide' });
  let inputs = [];
  const fill = (dependencies = []) => {
    inputs = dependencies.map((d) => [d.path, uploadId(d.url)
      ? versionSelect(d.url) : h('input', { value: d.branch, placeholder: d.branch })]);
    const source = (d) => (uploadId(d.url) ? '导入的代码' : d.url);
    el.replaceChildren(inputs.length ? h('label', { class: 'tf-field' },
      h('span', { class: 'tf-label' }, '依赖代码仓的分支或版本（源码依赖，编译前检出；可临时修改）'),
      h('div', { class: 'deps' }, dependencies.map((d, i) => h('div', { class: 'dep' },
        h('span', {}, h('b', {}, d.path), h('span', { class: 'muted small' }, ` ← ${source(d)}`)), inputs[i][1]))))
      : '');
  };
  // 只提交填写了分支或选了版本的依赖：path → 分支 / commit
  const value = () => Object.fromEntries(inputs.map(([path, input]) => [path, input.value.trim()])
    .filter(([, branch]) => branch));
  return { el, fill, value, count: () => inputs.length };
}

export const LAYERS = [['auto', '自动', '按主题有没有对应规则决定'], ['both', 'L1 + L2'],
  ['l1', '只 L1', '只跑 L1 工具'], ['l2', '只 L2', '只跑 L2 LLM']];
// 实测（6 个文件、各 3～4 轮）极简模式一致性和检出都最好，默认选它；问题数约为按规则的 1.8 倍，L3 复核量相应增加
export const L2_STYLES = [
  ['free', '极简（推荐）', '不给规则，让模型自己找出主题范围内所有可能的问题；实测一致性和检出都最好，L3 复核量相应增加'],
  ['rules', '按规则', '把主题的 L2 规则（含正例、反例）写进提示词逐条检查；发现数少、L3 负担小，但单轮漏得多'],
];
export const SLICINGS = [
  ['file', '整文件（默认）', 0, '一个文件一片，模型看到整个文件，跨方法的问题最全'],
  ['split', '大文件拆分', 1500, '超过上限的大文件按方法组拆开，其余整文件；适合有几千行大文件的仓'],
  ['methods', '按方法组', 400, '每片 = 类的字段 + 若干方法，模型更聚焦、一致性更好，调用次数更多'],
  ['merge', '小文件合并', 2000, '同目录的小文件合并成一片，调用次数少，适合小文件多的仓'],
];

// 参与的模型：每层列出可用于该层的模型，默认全选；全选时提交空列表（表示全部，之后新加的模型也参与）
function modelPicker(models) {
  const layers = ['l2', 'l3'].map((layer) => {
    const usable = models.filter((m) => m.body.use_for === layer);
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

const fmtDuration = (s) => {
  if (s >= 3600) return `${Math.floor(s / 3600)} 小时 ${Math.round((s % 3600) / 60)} 分`;
  return s >= 60 ? `${Math.round(s / 60)} 分钟` : `${s} 秒`;
};

// 检查主题：按分组，一行一个主题：勾选 + 显示名称 + L2 模式（默认极简）+ 版本（默认最新）
function topicPicker(topics) {
  const items = topics.map((t) => {
    const box = h('input', { type: 'checkbox' });
    const style = h('select', { title: 'L2 模式' },
      L2_STYLES.map(([v, text, desc]) => h('option', { value: v, title: desc }, text.replace('（推荐）', ''))));
    const version = h('select', { title: '主题版本' }, h('option', { value: '' }, '最新版本'));
    const label = (v) => `#${v.revision}${v.note ? ' ' + v.note : ''}`
      + ` · L1 ${v.l1} / L2 ${v.l2} · ${fmtShort(v.created_at)}`;
    api(`/api/configs/topic/${encodeURIComponent(t.name)}/versions`)
      .then((list) => list.slice(1).forEach((v) => version.append(h('option', { value: v.revision }, label(v)))))
      .catch(() => {});
    const el = h('div', { class: 'topic-row' },
      h('label', { class: 'check' }, box, h('b', {}, t.name)),
      h('span', { class: 'small muted topic-title', title: t.body.description || '' }, t.body.title || ''),
      style, version);
    const mark = () => {
      el.classList.toggle('on', box.checked);
      style.disabled = version.disabled = !box.checked;
    };
    box.addEventListener('change', mark);
    return { name: t.name, box, style, version, el, mark };
  });
  const byName = Object.fromEntries(items.map((i) => [i.name, i]));
  // 每组可折叠，标题显示已选几个；有已选主题的组展开（分组不多时全部展开）
  const groups = groupTopics(topics).map(([group, members]) => {
    const rows = members.map((t) => byName[t.name]);
    const count = h('span', { class: 'small muted' });
    const el = h('details', { class: 'topic-group' },
      h('summary', { class: 'topic-group-head' }, h('b', {}, group), count), rows.map((r) => r.el));
    const update = (expand = false) => {
      const chosen = rows.filter((r) => r.box.checked).length;
      count.textContent = `已选 ${chosen} / ${rows.length}`;
      if (expand) el.open = chosen > 0 || topics.length <= 6;
    };
    rows.forEach((r) => r.box.addEventListener('change', () => update()));
    return { el, update };
  });
  return {
    el: h('div', { class: 'topic-groups' }, groups.map((g) => g.el)),
    set: (names) => {
      items.forEach((i) => { i.box.checked = names.includes(i.name); i.mark(); });
      groups.forEach((g) => g.update(true));
    },
    names: () => items.filter((i) => i.box.checked).map((i) => i.name),
    styles: () => Object.fromEntries(items.filter((i) => i.box.checked).map((i) => [i.name, i.style.value])),
    revisions: () => Object.fromEntries(items.filter((i) => i.box.checked && i.version.value)
      .map((i) => [i.name, Number(i.version.value)])),
    onChange: (fn) => items.forEach((i) => {
      [i.box, i.style, i.version].forEach((el) => el.addEventListener('change', fn));
    }),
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
          h('div', { class: 'estimate-scope' },
            `${r.files} 个源文件 · 约 ${r.lines.toLocaleString()} 行${r.slices ? ` · L2 ${r.slices} 片` : ''}`),
          h('div', { class: 'estimate-bars' }, r.stages.map((x) => h('div', { class: 'estimate-row', title: x.note },
            h('span', { class: 'estimate-name' }, x.title),
            h('span', { class: 'estimate-val' }, fmtDuration(x.seconds)),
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
  return {
    el: h('div', { class: 'seg-ctl' }, buttons), value: () => current, set, onChange: (fn) => listeners.push(fn),
  };
}

// 表单分组：编号 + 标题 + 一句说明
const group = (no, title, sub, ...children) => h('div', { class: 'tf-group' },
  h('div', { class: 'tf-group-head' },
    h('span', { class: 'tf-no' }, no), h('b', {}, title), sub && h('span', { class: 'muted small' }, sub)),
  h('div', { class: 'tf-grid' }, children));
const field = (label, control, { wide = false, hint = null, hidden = false } = {}) =>
  h('label', { class: wide ? 'tf-field tf-wide' : 'tf-field', hidden },
    h('span', { class: 'tf-label' }, label), control, hint);

const PASSES = [[1, '1 次'], [2, '2 次'], [3, '3 次'], [4, '4 次'], [5, '5 次']];

export async function taskForm(onSubmit, { withRounds = false } = {}) {
  const [repos, topics, models] = await Promise.all(
    ['repo', 'topic', 'model'].map((type) => api(`/api/configs/${type}`)));
  if (!repos.length) {
    return h('div', { class: 'card' },
      h('p', { class: 'muted' }, '还没有代码仓，请先到', h('a', { href: '#/configs' }, '配置中心'), '添加。'));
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
  const branchField = field('分支', branch);
  const commitField = field('commit', commit);
  const baseField = field('目标分支', base, { hidden: true });
  // 导入的代码：版本代替分支和 commit，增量扫描的对比基线也是版本
  let version = h('select');
  let baseVersion = h('select');
  const versionField = field('版本', version, { hidden: true });
  const baseVersionField = field('对比版本', baseVersion, { hidden: true });
  const imported = () => Boolean(uploadId(repos.find((x) => x.name === repo.value).body.url));
  const advancedNote = h('span', { class: 'muted small' });

  const collect = () => ({
    kind: withRounds ? 'full' : kind.value(), repo: repo.value, name: name.value.trim(),
    ...(imported()
      ? { branch: '', commit_sha: version.value, base_branch: baseVersion.value }
      : { branch: branch.value.trim(), commit_sha: commit.value.trim(), base_branch: base.value.trim() }),
    include: lines(include.value), exclude: lines(exclude.value),
    topics: picker.names(), topic_revisions: picker.revisions(), layers: layers.value(),
    l2_style: Object.values(picker.styles())[0] || 'free', l2_styles: picker.styles(),
    l2_passes: Number(passes.value()), l3_batch: Number(l3Batch.value()),
    slicing: { strategy: slicing.value, max_lines: Number(maxLines.value) || 0 },
    scheduled_at: schedule.value(), dependency_branches: deps.value(), models: modelsBox.value(),
    ...(withRounds ? { rounds: Number(rounds.value) } : {}),
  });
  // 高级选项折叠时，在标题旁给出当前取值的摘要
  const summarize = () => {
    const chosen = modelsBox.value();
    const strategy = SLICINGS.find(([v]) => v === slicing.value)[1].replace('（默认）', '');
    const picked = Object.entries(chosen).map(([layer, names]) => `${layer.toUpperCase()} ${names.length} 个`).join('、');
    const parts = [`切片：${strategy}`, `模型：${picked || '全部'}`, `L3 每批 ${l3Batch.value()} 个`];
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
  const showFields = () => {
    const incremental = !withRounds && kind.value() === 'incremental';
    branchField.hidden = commitField.hidden = imported();
    versionField.hidden = !imported();
    baseField.hidden = !incremental || imported();
    baseVersionField.hidden = !incremental || !imported();
  };
  const fill = () => {
    const r = repos.find((x) => x.name === repo.value).body;
    if (imported()) {
      version.replaceWith(version = versionSelect(r.url));
      baseVersion.replaceWith(baseVersion = versionSelect(r.url, '请选择要对比的旧版本'));
      [version, baseVersion].forEach((el) => el.addEventListener('change', changed));
    }
    showFields();
    branch.placeholder = `默认 ${r.default_branch}`;
    include.value = (r.include || []).join('\n');
    exclude.value = (r.exclude || []).join('\n');
    picker.set(r.topics || []);
    deps.fill(r.dependencies);
    changed();
  };
  repo.addEventListener('change', fill);
  kind.onChange(() => { showFields(); changed(); });
  slicing.addEventListener('change', () => { onSlicing(); changed(); });
  [picker, modelsBox, passes, layers, l3Batch].forEach((x) => x.onChange(changed));
  [maxLines, branch, commit, include, exclude].forEach((el) => el.addEventListener('change', changed));
  onSlicing();
  fill();

  const main = h('div', { class: 'tf-main' },
    group('1', '代码', '未填写的项使用代码仓的默认配置',
      field('任务名称', name, { wide: true }),
      field('代码仓', repo),
      withRounds
        ? field('轮数', rounds, { hint: h('div', { class: 'hint' }, '同一 commit 重复执行，看一致性') })
        : field('类型', kind.el),
      branchField,
      commitField,
      versionField,
      !withRounds && baseField,
      !withRounds && baseVersionField),
    group('2', '检查范围', '',
      field('检查主题', picker.el, { wide: true, hint: h('div', { class: 'hint' },
        '每个主题可以单独选 L2 模式和版本。', ...L2_STYLES.map(([, title, desc]) => h('div', {}, `${title}：${desc}`))) }),
      field('扫描目录', include),
      field('排除目录', exclude)),
    group('3', '扫描方式', '',
      field('L2 扫描次数', passes.el, { hint: h('div', { class: 'hint' }, '同样的代码独立扫 N 次取合集，检出更全；L2 调用成倍增加') }),
      field('检视层', layers.el, { hint: h('div', { class: 'hint' }, '自动：主题有哪层的规则就跑哪层') })),
    h('details', { class: 'tf-group tf-advanced' },
      h('summary', {}, h('span', { class: 'tf-no' }, '+'), h('b', {}, '高级选项'), advancedNote),
      h('div', { class: 'tf-grid' },
        field('L2 切片策略', h('div', { class: 'row' }, slicing, maxLines), { wide: true, hint: slicingHelp }),
        field('L3 每批问题数', l3Batch.el, { wide: true,
          hint: h('div', { class: 'hint' }, '一次 Agent 会话判别同一文件的几个问题；越少单次越快、越不容易超时，会话数越多') }),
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
  const panel = h('div', { class: 'section', hidden: true },
    h('div', { class: 'section-head' }, h('h3', {}, title)), h('div', { class: 'section-body' }, form));
  const flip = () => {
    panel.hidden = !panel.hidden;
    toggle.textContent = panel.hidden ? `＋ ${title}` : '收起';
  };
  const toggle = h('button', { class: 'primary', onclick: flip }, `＋ ${title}`);
  return { panel, toggle };
}
