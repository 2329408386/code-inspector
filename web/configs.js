// 配置中心：代码仓、检查主题、模型，都用表单编辑。登录用户只读，管理员可新建、保存、删除。
import { api, badge, fmtShort, groupTopics, h, isAdmin, lines, modal, pageHead, toast, upload } from './lib.js';

let currentKind = 'repo';
let modelLayer = '';      // 模型列表只看用于哪一层：'' 全部、l2、l3

const TITLES = { repo: '代码仓', topic: '检查主题', model: '模型' };
const HELP = {
  repo: '要扫描的代码仓。新建扫描任务时会带出这里的检查主题和目录，可临时修改。',
  topic: '一类要检查的问题：L1 工具规则 + L2 规则 + 提示词。内置的“多线程”没被改过时会随版本自动更新。',
  model: '模型是全局的，所有代码仓共用，每个模型用于 L2 或 L3 其中一层。一个模型可以配多个 API Key，'
    + '每个 key 单独设置忙时、闲时的并发数（如公司网关每个 key 忙时只允许 2 个并发）；'
    + '所有启用的 key 一起分担调用，总并发越大 L2 / L3 越快。同一时间只执行一个扫描任务，其余排队。'
    + '分配：按优先级先用排前面的，同级的 key 之间均匀分摊，都满了排队；调用失败换别的 key 或模型，连续失败 2 次的 key 冷却 5 分钟。'
    + '一个都不配时，L2、L3 都用服务器本机的 codex。',
};

// ---------------------------------------------------------------- 通用表单字段

// 一行表单：标题 + 输入 + 提示
const fieldRow = (label, input, hint, required) => h('div', { class: 'field' },
  h('div', { class: 'field-label' }, label, required && h('span', { class: 'req' }, ' *')),
  h('div', { class: 'field-input' }, input, hint && h('div', { class: 'hint' }, hint)));

// 字段：{ key, label, type: text|lines|checks|select|number|password|textarea|deps|keys|source, hint, options, required }
// source 没有 key：同时读写 url 和 default_branch
function field(def, value, readonly) {
  if (def.type === 'source') return sourceEditor(value, readonly);
  let input;
  let read;
  const options = typeof def.options === 'function' ? def.options() : def.options || [];
  if (def.type === 'checks') {
    const boxes = options.map(([v, text]) => {
      const box = h('input', { type: 'checkbox', disabled: readonly });
      box.checked = (value || []).includes(v);
      return [v, box, h('label', { class: 'check' }, box, text)];
    });
    input = h('div', { class: 'checks' }, boxes.map(([, , label]) => label),
      boxes.length ? null : h('span', { class: 'muted small' }, '暂无可选项'));
    read = () => boxes.filter(([, box]) => box.checked).map(([v]) => v);
  } else if (def.type === 'select') {
    input = h('select', { disabled: readonly }, options.map(([v, text]) => h('option', { value: v }, text)));
    input.value = value ?? options[0]?.[0];
    read = () => (typeof options[0]?.[0] === 'number' ? Number(input.value) : input.value);
  } else if (def.type === 'deps') {
    ({ el: input, read } = depsEditor(value || [], readonly));
  } else if (def.type === 'keys') {
    ({ el: input, read } = keysEditor(value || [], readonly));
  } else if (def.type === 'lines' || def.type === 'textarea') {
    input = h('textarea', {
      rows: def.rows || 3, readonly, class: def.code ? 'code-sm' : '', placeholder: def.placeholder || '',
    });
    input.value = def.type === 'lines' ? (value || []).join('\n') : value || '';
    read = () => (def.type === 'lines' ? lines(input.value) : input.value);
  } else {
    input = h('input', { type: def.type || 'text', readonly, placeholder: def.placeholder || '' });
    if (def.maxlength) input.maxLength = def.maxlength;
    input.value = value ?? '';
    read = () => (def.type === 'number' ? Number(input.value) : input.value.trim());
  }
  const hint = typeof def.hint === 'function' ? def.hint(value) : def.hint;
  return { el: fieldRow(def.label, input, hint, def.required), read };
}

// 编辑表格的表头与行内“删除”按钮
const headRow = (titles) => h('thead', {}, h('tr', {}, titles.map((t) => h('th', {}, t))));
const removeButton = (onclick) => h('button', { type: 'button', class: 'link danger', onclick }, '删除');

function form(defs, body, readonly) {
  const fields = defs.map((def) => [def.key, field(def, def.key ? body[def.key] ?? def.default : body, readonly)]);
  return {
    el: h('div', { class: 'form' }, fields.map(([, f]) => f.el)),
    read: () => Object.assign({}, ...fields.map(([k, f]) => (k ? { [k]: f.read() } : f.read()))),
  };
}

// ---------------------------------------------------------------- 导入代码

const uploadId = (url) => ((url || '').startsWith('upload:') ? url.slice(7) : '');
// 选目录上传时跳过的目录：版本库、IDE、依赖与缓存；构建产物目录只在 src 之外跳过（src 下可能有同名的包）
const SKIP_ALWAYS = new Set(['.git', '.svn', '.hg', '.idea', '.vscode', 'node_modules', '__pycache__', '.gradle']);
const SKIP_BUILD = new Set(['target', 'build', 'out', 'dist', 'bin']);

function skippedDir(path) {
  const dirs = path.split('/').slice(0, -1);
  const i = dirs.findIndex((d, n) => SKIP_ALWAYS.has(d) || (SKIP_BUILD.has(d) && !dirs.slice(0, n).includes('src')));
  return i < 0 ? null : dirs.slice(0, i + 1).join('/');
}

const versionLabel = (v) => [fmtShort(v.time), v.author, v.title, v.note].filter(Boolean).join(' · ');

// 导入代码：上传压缩包或选择目录，每次导入是一个新版本。第一次导入后才有地址（onChange 通知），需保存配置
function uploader(url, readonly, onChange = () => {}, { compact = false } = {}) {
  let current = url;
  const status = h('div', { class: 'small' });
  const versions = h('div', { class: 'small' });
  const note = h('input', { placeholder: '版本说明（选填）', class: 'upload-note' });
  const archive = h('input', { type: 'file', accept: '.zip,.tar.gz,.tgz,.tar', hidden: true });
  const folder = h('input', { type: 'file', hidden: true });
  folder.webkitdirectory = true;
  const refresh = async () => {
    let list = [];
    try {
      if (uploadId(current)) list = await api(`/api/uploads/${uploadId(current)}/versions`);
    } catch (err) { toast(err.message, true); }
    status.className = list.length ? 'small' : 'small muted';
    status.textContent = list.length ? `最新：${versionLabel(list[0])}` : '还没有导入代码';
    versions.replaceChildren(!compact && list.length > 1 ? h('details', {},
      h('summary', {}, `全部 ${list.length} 个版本`), h('ul', {}, list.map((v) => h('li', {}, versionLabel(v))))) : '');
  };
  const send = async (files, paths) => {
    const data = new FormData();
    files.forEach((f) => data.append('files', f));
    if (paths) data.append('paths', JSON.stringify(paths));
    data.append('url', current);
    data.append('note', note.value.trim());
    status.className = 'small muted';
    try {
      const res = await upload('/api/uploads', data, (p) => {
        status.textContent = p < 1 ? `上传中 ${Math.round(p * 100)}%` : '上传完成，服务端处理中…';
      });
      const fresh = res.url !== current;
      current = res.url;
      note.value = '';
      if (fresh) onChange(current);
      toast(res.changed ? `已导入新版本（${res.files} 个文件）${fresh ? '，保存配置后生效' : ''}`
        : '内容与上一版相同，没有生成新版本');
    } catch (err) { toast(err.message, true); }
    refresh();
  };
  archive.addEventListener('change', () => {
    if (archive.files[0]) send([archive.files[0]]);
    archive.value = '';
  });
  folder.addEventListener('change', () => {
    const skipped = new Set();
    const kept = [...folder.files].filter((f) => {
      const dir = skippedDir(f.webkitRelativePath);
      if (dir) skipped.add(dir);
      return !dir;
    });
    folder.value = '';
    if (!kept.length) { toast('目录中没有可导入的文件', true); return; }
    const more = skipped.size > 5 ? ' 等' : '';
    const tip = skipped.size ? `\n自动跳过 ${skipped.size} 个目录：${[...skipped].slice(0, 5).join('、')}${more}` : '';
    if (confirm(`导入 ${kept.length} 个文件？${tip}`)) send(kept, kept.map((f) => f.webkitRelativePath));
  });
  const pick = (input, text) => h('button', { type: 'button', class: 'small-btn', onclick: () => input.click() }, text);
  refresh();
  return {
    el: h('div', { class: 'uploader' }, status, !readonly && h('div', { class: 'row' }, archive, folder,
      pick(archive, '上传压缩包'), pick(folder, '选择目录'), !compact && note), versions),
    url: () => current,
  };
}

const GIT_FIELDS = [
  { key: 'url', label: '仓库地址', required: true, placeholder: 'https://git.example.com/group/repo.git 或 git@...' },
  { key: 'default_branch', label: '默认分支', default: 'master' },
];
const UPLOAD_HINT = '上传 zip / tar.gz 压缩包，或直接选择项目目录；每次导入是一个新版本，新建扫描时可以选版本。'
  + '只有一个顶层目录时以它为项目根目录。SpotBugs 需要编译，请带上 pom.xml 等构建文件。'
  + '选目录时自动跳过 .git、.idea、node_modules 以及 src 之外的 target、build 等目录。';

// 代码来源：Git 地址 + 默认分支，或导入代码
function sourceEditor(body, readonly) {
  const imported = Boolean(uploadId(body.url));
  const kind = h('select', { disabled: readonly },
    h('option', { value: 'git' }, 'Git 地址'), h('option', { value: 'upload' }, '导入代码（压缩包或目录）'));
  kind.value = imported ? 'upload' : 'git';
  const gitForm = form(GIT_FIELDS, imported ? {} : body, readonly);
  const files = uploader(imported ? body.url : '', readonly);
  const uploadRow = fieldRow('导入的代码', files.el, UPLOAD_HINT, true);
  const sync = () => {
    gitForm.el.hidden = kind.value !== 'git';
    uploadRow.hidden = kind.value === 'git';
  };
  kind.addEventListener('change', sync);
  sync();
  return {
    el: h('div', {}, fieldRow('代码来源', kind), gitForm.el, uploadRow),
    read: () => {
      if (kind.value === 'git') return gitForm.read();
      if (!files.url()) throw new Error('请先导入代码');
      return { url: files.url(), default_branch: 'master' };
    },
  };
}

// ---------------------------------------------------------------- 代码仓、模型

let topicNames = [];

const REPO_FIELDS = [
  { type: 'source' },
  { key: 'topics', label: '检查主题', type: 'checks', default: ['concurrency'],
    options: () => topicNames.map((t) => [t, t]) },
  { key: 'build_command', label: '编译命令', placeholder: 'mvn -q -DskipTests compile',
    hint: 'SpotBugs 需要先编译。留空则跳过 SpotBugs。' },
  { key: 'include', label: '扫描目录', type: 'lines', placeholder: '每行一个，如 order/', hint: '留空表示整仓。' },
  { key: 'exclude', label: '排除目录', type: 'lines', placeholder: '**/test/**', hint: '支持通配符。' },
  { key: 'dependencies', label: '依赖代码仓', type: 'deps',
    hint: '以源码形式依赖的其它代码仓：编译前检出到指定目录（相对项目根目录，如 common-lib、libs/common，或同级目录 ../common-lib）。'
      + '可以填 Git 地址和分支，也可以导入代码。只用于编译和 L3 查阅，不会被扫描。新建扫描时可临时换分支或版本。' },
  { key: 'browse_url', label: '代码浏览链接', placeholder: 'https://git.example.com/group/repo/blob/{commit}/{file}#L{line}',
    hint: '可选。填写后可以从问题直接跳到代码。' },
];

const BUSY_TEXT = '忙时为周一至周五 9~21 点、周六 9~18 点，其余为闲时';
const NEW_KEY = { busy: 2, idle: 4, enabled: true };
const sumKeys = (keys, field) => keys.reduce((n, k) => n + (Number(k[field]) || 0), 0);

const MODEL_FIELDS = [
  { key: 'use_for', label: '用于', type: 'select', default: 'l2',
    options: [['l2', 'L2 直扫（找问题）'], ['l3', 'L3 判别（拦截非问题）']],
    hint: '一个模型只用于一层；同一个模型两层都要用，就复制一份改成另一层。' },
  { key: 'engine', label: '类型', type: 'select',
    options: [['codex', 'codex（Agent，可自行查代码）'], ['opencode', 'opencode（Agent）'], ['chat', 'OpenAI 兼容接口（只看给定代码）']],
    hint: 'L3 需要自行查阅代码，只能用 codex / opencode；OpenAI 兼容接口只能用于 L2。' },
  { key: 'model', label: '模型名', placeholder: '如 gpt-5.5', hint: 'Agent 留空则用本机默认模型；OpenAI 兼容接口必填。' },
  { key: 'base_url', label: '网关地址', placeholder: 'https://gateway.example.com/v1',
    hint: 'Agent 留空则用本机登录（如 ~/.codex）；OpenAI 兼容接口必填。' },
  { key: 'keys', label: 'API Key', type: 'keys',
    hint: `并发按网关对每个 key 的限制填写，${BUSY_TEXT}，到点自动切换。`
      + '密钥只保存在服务端，页面上不显示，留空表示不修改。Agent 留空则用本机登录。' },
  { key: 'priority', label: '优先级', type: 'select', default: 1,
    options: [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => [n, n === 1 ? '1（最高）' : String(n)]),
    hint: '数字小的先用，满了才用下一级。想让几个模型一起分担，设成同一优先级。' },
  { key: 'reasoning_effort', label: '推理强度', type: 'select', default: 'high',
    options: [['low', '低'], ['medium', '中'], ['high', '高'], ['xhigh', '很高'], ['max', '最高'], ['', '不传']],
    hint: '模型支持的档位不同：如 DeepSeek 只接受 低 / 高 / 很高 / 最高，不接受“中”。模型或网关不支持该参数时选“不传”。' },
  { key: 'timeout_minutes', label: '单次超时', type: 'select', default: 30,
    options: [5, 10, 15, 20, 30, 45, 60, 90, 120].map((n) => [n, `${n} 分钟`]),
    hint: 'Agent 为一次会话的总时长，OpenAI 兼容接口为等待回复的时长。L3 会话超时后会把这批问题拆成两半各重试一次。' },
];

// 代码仓的依赖仓列表：来源（Git 地址 + 分支，或导入代码）、放置目录
function depsEditor(value, readonly) {
  const rows = value.map((d) => ({ ...d, upload: Boolean(uploadId(d.url)) }));
  const body = h('tbody');
  const input = (row, key, placeholder, style) => {
    const el = h('input', { value: row[key] || '', readonly, placeholder, style });
    el.addEventListener('input', () => { row[key] = el.value.trim(); });
    return el;
  };
  const source = (row) => {
    const el = h('select', { disabled: readonly, onchange: () => {
      Object.assign(row, { upload: el.value === 'upload', url: '' });
      draw();
    } }, h('option', { value: 'git' }, 'Git 地址'), h('option', { value: 'upload' }, '导入代码'));
    el.value = row.upload ? 'upload' : 'git';
    return el;
  };
  const draw = () => body.replaceChildren(...(rows.length ? rows.map((row, i) => h('tr', {},
    h('td', {}, source(row)),
    h('td', {}, row.upload
      ? uploader(row.url, readonly, (url) => { row.url = url; }, { compact: true }).el
      : input(row, 'url', 'git@git.example.com:group/common.git', 'width:100%')),
    h('td', {}, row.upload ? h('span', { class: 'muted small' }, '按版本') : input(row, 'branch', '如 master',
      'width:120px')),
    h('td', {}, input(row, 'path', '如 common-lib 或 ../common-lib', 'width:180px')),
    h('td', {}, !readonly && removeButton(() => { rows.splice(i, 1); draw(); }))))
    : [h('tr', {}, h('td', { colspan: 5, class: 'muted small' }, '没有依赖仓'))]));
  const add = () => { rows.push({ url: '', branch: 'master', path: '', upload: false }); draw(); };
  draw();
  return {
    el: h('div', {},
      h('table', { class: 'keys' }, headRow(['来源', '仓库地址 / 导入的代码', '分支', '放置目录', '']), body),
      !readonly && h('button', { type: 'button', class: 'small-btn', style: 'margin-top:8px', onclick: add },
        '+ 添加依赖仓')),
    read: () => rows.filter((r) => r.url || r.path).map(({ upload: imported, ...dep }) => {
      if (imported && !dep.url) throw new Error(`依赖仓 ${dep.path || ''} 还没有导入代码`);
      return imported ? { ...dep, branch: 'master' } : dep;
    }),
  };
}

// 模型的 key 列表：名称、密钥、忙时 / 闲时并发、启用；改名时带上 saved_as，服务端据此沿用已保存的密钥
function keysEditor(value, readonly) {
  const rows = (value.length ? value : [{ name: 'key-1', ...NEW_KEY }])
    .map((k) => ({ ...k, api_key: '', saved_as: k.has_api_key ? k.name : undefined }));
  const body = h('tbody');
  const total = h('span', { class: 'small muted' });
  const sum = () => {
    const on = rows.filter((r) => r.enabled !== false);
    total.textContent = `启用 ${on.length} 个 key，总并发：忙时 ${sumKeys(on, 'busy')}、闲时 ${sumKeys(on, 'idle')}`;
  };
  const number = (row, key) => {
    const el = h('input', { type: 'number', min: 1, max: 64, value: row[key], readonly, style: 'width:72px' });
    el.addEventListener('input', () => { row[key] = Number(el.value); sum(); });
    return el;
  };
  const draw = () => {
    body.replaceChildren(...rows.map((row, i) => {
      const name = h('input', { value: row.name, readonly, style: 'width:130px' });
      name.addEventListener('input', () => { row.name = name.value.trim(); });
      const secret = h('input', { type: 'password', readonly, autocomplete: 'new-password', style: 'width:100%',
        placeholder: row.has_api_key ? '已设置，留空表示不修改' : '填写密钥（Agent 可留空用本机登录）' });
      secret.addEventListener('input', () => { row.api_key = secret.value.trim(); });
      const on = h('input', { type: 'checkbox', disabled: readonly });
      on.checked = row.enabled !== false;
      on.addEventListener('change', () => { row.enabled = on.checked; sum(); });
      return h('tr', {}, h('td', {}, name), h('td', {}, secret), h('td', {}, number(row, 'busy')),
        h('td', {}, number(row, 'idle')), h('td', {}, on),
        h('td', {}, !readonly && rows.length > 1 && removeButton(() => { rows.splice(i, 1); draw(); })));
    }));
    sum();
  };
  const nextName = () => {
    let n = rows.length + 1;
    while (rows.some((r) => r.name === `key-${n}`)) n += 1;
    return `key-${n}`;
  };
  const add = () => { rows.push({ name: nextName(), ...NEW_KEY }); draw(); };
  draw();
  return {
    el: h('div', {},
      h('table', { class: 'keys' }, headRow(['名称', '密钥', '忙时并发', '闲时并发', '启用', '']), body),
      h('div', { class: 'row', style: 'margin-top:8px' },
        !readonly && h('button', { type: 'button', class: 'small-btn', onclick: add }, '+ 添加 key'),
        total)),
    read: () => rows.map(({ has_api_key: _, ...r }) => r),
  };
}

// ---------------------------------------------------------------- 检查主题

const TOOLS = [['semgrep', 'Semgrep'], ['pmd', 'PMD'], ['spotbugs', 'SpotBugs']];
const SEVERITY = [['high', '高'], ['medium', '中'], ['low', '低']];
const TEMPLATE_HINT = 'Jinja2 模板，必须包含 {{ output_format }}。';
const SEVERITY_TEXT = Object.fromEntries(SEVERITY);

const L1_FIELDS = [
  { key: 'id', label: '规则 id', required: true },
  { key: 'tool', label: '工具', type: 'select', options: TOOLS },
  { key: 'ref', label: '检测器', type: 'textarea', code: true, rows: 3,
    hint: 'SpotBugs 填 bug pattern，PMD 填 category/java/xxx.xml/规则名，Semgrep 填规则 YAML 全文。' },
  { key: 'title', label: '标题' },
  { key: 'category', label: '问题类别', hint: '与 L2 规则的类别一致时，同一位置的结果会合并为一个问题。' },
  { key: 'severity', label: '严重度', type: 'select', options: SEVERITY, default: 'medium' },
];

const L2_FIELDS = [
  { key: 'id', label: '规则 id', required: true },
  { key: 'name', label: '名称', required: true },
  { key: 'category', label: '问题类别' },
  { key: 'severity', label: '严重度', type: 'select', options: SEVERITY, default: 'medium' },
  { key: 'description', label: '说明', type: 'textarea', rows: 3, required: true },
  { key: 'positive', label: '应报出的写法', type: 'textarea', code: true, rows: 4 },
  { key: 'negative', label: '不应报出的写法', type: 'textarea', code: true, rows: 4 },
  { key: 'hint', label: '提示', type: 'textarea', rows: 2 },
];

const LEVEL_OPTIONS = [['C1', 'C1 致命'], ['C2', 'C2 严重'], ['C3', 'C3 一般'], ['C4', 'C4 提示']];
const LEVEL_RULE_FIELDS = [
  { key: 'id', label: '规则 id', required: true, placeholder: '如 LV-DEADLOCK' },
  { key: 'level', label: '等级', type: 'select', options: LEVEL_OPTIONS },
  { key: 'note', label: '说明', type: 'textarea', rows: 2, placeholder: '为什么定这个等级，如：设备动作丢失会导致晶圆报废' },
  { key: 'categories', label: '问题类别', type: 'lines', rows: 2, hint: '每行一个，如 lock-usage、check-then-act；留空不限' },
  { key: 'rule_ids', label: '发现它的规则', type: 'lines', rows: 2, hint: 'L1 / L2 规则 id，每行一个；留空不限' },
  { key: 'keywords', label: '关键字', type: 'lines', rows: 2, hint: '标题、说明、L3 结论或触发场景中出现任一即命中，如 死锁、晶圆、DiscardOldest' },
  { key: 'paths', label: '文件路径', type: 'lines', rows: 2, hint: '路径包含任一片段即命中，如 /job/impl/' },
];
const LEVEL_HELP = 'L3 判为有效后，按顺序匹配下面的规则，第一条命中的覆盖 L3 给的等级（不同条件之间是“且”，同一条件的多行是“或”）。一般只有 C1、C2 需要人工确认。';
const conditions = (r) => [['类别', r.categories], ['规则', r.rule_ids], ['关键字', r.keywords], ['路径', r.paths]]
  .filter(([, v]) => v?.length).map(([k, v]) => `${k}：${v.join(' / ')}`).join('；') || '（未设条件，不生效）';

// 规则表：每行一条，勾选启用；添加、编辑在弹窗中进行（新规则放在最前面并高亮）；可按 id / 名称搜索
// 悬停在规则行上时，跟随鼠标显示说明（整页共用一个浮层）
const rowTip = h('div', { class: 'tooltip row-tip', hidden: true });

function hoverTip(row, text) {
  if (!text) return row;
  const move = (e) => {
    rowTip.style.left = `${Math.min(e.clientX + 14, innerWidth - rowTip.offsetWidth - 8)}px`;
    const below = e.clientY + 18 + rowTip.offsetHeight < innerHeight;
    rowTip.style.top = `${below ? e.clientY + 18 : e.clientY - rowTip.offsetHeight - 10}px`;
  };
  row.addEventListener('mouseenter', (e) => {
    rowTip.textContent = text;
    rowTip.hidden = false;
    document.body.append(rowTip);
    move(e);
  });
  row.addEventListener('mousemove', move);
  row.addEventListener('mouseleave', () => { rowTip.hidden = true; });
  return row;
}

function ruleTable(title, rules, defs, columns, readonly, tip = () => '') {
  const wrap = h('div', { class: 'rules' });
  const search = h('input', { type: 'search', placeholder: '搜索规则 id、名称…' });
  let fresh = null;
  const required = defs.filter((d) => d.required).map((d) => d.key);

  const edit = (index) => {
    rowTip.hidden = true;
    const isNew = index < 0;
    const editor = form(defs, isNew ? { enabled: true } : rules[index], readonly);
    const heading = isNew ? `添加${title}` : `${readonly ? '查看' : '编辑'}规则 ${rules[index].id || ''}`;
    modal(heading, editor.el, readonly ? [['关闭', (close) => close()]] : [
      ['取消', (close) => close()],
      [isNew ? '添加' : '确定', (close) => {
        const value = editor.read();
        const missing = required.filter((k) => !String(value[k] ?? '').trim());
        if (missing.length) {
          toast(`请填写：${missing.map((k) => defs.find((d) => d.key === k).label).join('、')}`, true);
          return;
        }
        if (rules.some((r, i) => i !== index && r.id === value.id)) { toast(`规则 id 重复：${value.id}`, true); return; }
        if (isNew) {
          rules.unshift({ enabled: true, ...value });
          fresh = rules[0];
        } else Object.assign(rules[index], value);
        close();
        draw();
        toast('已更新，保存主题后生效');
      }, 'primary'],
    ]);
  };

  const body = h('tbody');
  const head = h('h3', {});
  const draw = () => {
    rowTip.hidden = true;
    head.textContent = `${title}（${rules.filter((r) => r.enabled !== false).length} / ${rules.length} 启用）`;
    const q = search.value.trim().toLowerCase();
    const matches = (rule) => [rule.id, rule.name, rule.title, rule.category]
      .some((v) => String(v || '').toLowerCase().includes(q));
    const shown = rules.map((rule, index) => [rule, index]).filter(([rule]) => !q || matches(rule));
    body.replaceChildren(...(shown.length ? shown.map(([rule, index]) => {
      const box = h('input', {
        type: 'checkbox', disabled: readonly, onchange: () => { rule.enabled = box.checked; draw(); },
      });
      const remove = () => {
        if (!confirm(`删除规则 ${rule.id || ''}？`)) return;
        rules.splice(index, 1);
        draw();
      };
      box.checked = rule.enabled !== false;
      const cls = [rule.enabled === false ? 'disabled' : '', rule === fresh ? 'fresh' : ''].join(' ');
      return hoverTip(h('tr', { class: cls },
        h('td', {}, box), columns.map(([, f]) => h('td', {}, f(rule))),
        h('td', { class: 'nowrap' },
          h('button', { type: 'button', class: 'link', onclick: () => edit(index) }, readonly ? '查看' : '编辑'),
          !readonly && removeButton(remove))), tip(rule));
    }) : [h('tr', {}, h('td', { colspan: columns.length + 2, class: 'muted' }, q ? '没有匹配的规则' : '暂无规则'))]));
    if (fresh) setTimeout(() => { fresh = null; body.querySelector('tr.fresh')?.classList.remove('fresh'); }, 2500);
  };
  search.addEventListener('input', draw);
  wrap.append(
    h('div', { class: 'rules-head' }, head, search,
      !readonly && h('button', { type: 'button', class: 'primary small-btn', onclick: () => edit(-1) }, '+ 添加规则')),
    h('table', {}, headRow(['启用', ...columns.map(([t]) => t), '']), body));
  draw();
  return { el: wrap, commit: () => {} };   // 修改在弹窗“确定”时已写入 rules
}

function topicForm(body, readonly) {
  const languages = body.languages || ['java'];
  const basics = form([
    { key: 'title', label: '显示名称', required: true, maxlength: 30, placeholder: '如：多线程与多进程、数据库访问',
      hint: '会写进 L2、L3 提示词（“请检查代码中可能存在的{显示名称}问题”），决定模型查哪类问题。'
        + '请填简短、准确的问题领域名称（10 个字以内为宜，最多 30 个字），不要写句子、要求或版本备注，'
        + '否则会直接影响检视效果。' },
    { key: 'group', label: '分组', placeholder: '如 concurrency；留空按名称开头的英文字母归组',
      hint: '同一分组的主题（如 concurrency 和它的变体 concurrency1、concurrency2）在列表和新建扫描中放在一起，不影响检视。' },
    { key: 'description', label: '说明', type: 'textarea', rows: 2, placeholder: '如：竞态、可见性、加锁不一致、死锁…',
      hint: '极简模式下作为检查范围写进 L2 提示词（“范围：{说明}”）。列出要查的问题类型即可，用顿号分隔；'
        + '不要写与检查无关的内容。' },
    { key: 'reject_reasons', label: '驳回原因', type: 'lines', hint: '人工驳回问题时可选的原因，每行一个；L4 会按原因给出改进建议。' },
  ], body, readonly);
  const prefilter = form(languages.map((lang) => ({
    key: lang, label: `预筛关键字（${lang}）`, type: 'lines', rows: 4,
    hint: '文件中出现任意一个才做 L2 直扫，用来节省模型调用；留空表示所有文件都扫。L1 工具不受影响。',
  })), body.prefilter || {}, readonly);
  const l1 = ruleTable('L1 工具规则', (body.l1_rules = (body.l1_rules || []).map((r) => ({ ...r }))), L1_FIELDS, [
    ['工具', (r) => Object.fromEntries(TOOLS)[r.tool] || r.tool], ['规则 id', (r) => h('code', {}, r.id || '')],
    ['标题', (r) => r.title], ['类别', (r) => r.category], ['严重度', (r) => SEVERITY_TEXT[r.severity] || ''],
  ], readonly);
  const l2 = ruleTable('L2 规则', (body.l2_rules = (body.l2_rules || []).map((r) => ({ ...r }))), L2_FIELDS, [
    ['规则 id', (r) => h('code', {}, r.id || '')], ['名称', (r) => r.name], ['类别', (r) => r.category],
    ['严重度', (r) => SEVERITY_TEXT[r.severity] || ''],
  ], readonly, (r) => r.description);
  const levels = form(LEVEL_OPTIONS.map(([key, label]) => ({ key, label: `${label}的定义`, type: 'textarea', rows: 2 })),
    body.levels || {}, readonly);
  body.level_rules = (body.level_rules || []).map((r) => ({ ...r }));
  const levelRules = ruleTable('分级规则', body.level_rules, LEVEL_RULE_FIELDS, [
    ['规则 id', (r) => h('code', {}, r.id || '')], ['等级', (r) => badge(r.level)],
    ['条件', conditions], ['说明', (r) => r.note],
  ], readonly);
  const attrsText = Object.entries(body.attrs || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
  const advanced = form([
    { key: 'attrs', label: 'L2 额外输出字段', type: 'textarea', rows: 3, hint: '每行“字段名: 说明”，L2 会在结果的 attrs 中输出这些字段。' },
    { key: 'l2_scan', label: 'L2 提示词', type: 'textarea', code: true, rows: 14, hint: TEMPLATE_HINT },
    { key: 'l2_free', label: 'L2 极简提示词', type: 'textarea', code: true, rows: 10,
      hint: '任务选择“L2 模式：极简”时使用，不给规则；可用 {{ topic_title }}、{{ focus }}（主题说明）、{{ code }}、{{ hints }}，'
        + '必须包含 {{ output_format }}。留空用内置的通用模板。' },
    { key: 'l3_judge', label: 'L3 提示词', type: 'textarea', code: true, rows: 14, hint: TEMPLATE_HINT },
  ], { attrs: attrsText, ...body.prompts }, readonly);
  return {
    el: h('div', {}, basics.el, prefilter.el, l1.el, l2.el,
      h('details', { class: 'advanced', open: (body.level_rules || []).length > 0 },
        h('summary', {}, '问题分级：等级定义与分级规则'), h('p', { class: 'muted small' }, LEVEL_HELP), levels.el, levelRules.el),
      h('details', { class: 'advanced' }, h('summary', {}, '高级：输出字段与提示词'), advanced.el)),
    read: () => {
      l1.commit();
      l2.commit();
      const adv = advanced.read();
      return {
        ...body, ...basics.read(), languages, prefilter: prefilter.read(), levels: levels.read(),
        // 每行“字段名: 说明”，说明里可以有逗号，只按换行分
        attrs: Object.fromEntries(adv.attrs.split('\n').filter((line) => line.trim())
          .map((line) => line.split(/[:：]/)).map(([k, ...v]) => [k.trim(), v.join(':').trim()])),
        prompts: { l2_scan: adv.l2_scan, l2_free: adv.l2_free, l3_judge: adv.l3_judge },
      };
    },
  };
}

// ---------------------------------------------------------------- 页面

function summary(kind, d) {
  const b = d.body;
  if (kind === 'repo') {
    return [uploadId(b.url) && '导入代码', (b.topics || []).join('、') || '未选主题',
      b.include?.length ? b.include.join(', ') : '整仓',
      b.dependencies?.length && `依赖 ${b.dependencies.length} 个仓`].filter(Boolean).join(' · ');
  }
  if (kind === 'model') {
    const on = (b.keys || []).filter((k) => k.enabled !== false);
    return [b.use_for.toUpperCase(), `优先级 ${b.priority}`, b.engine, b.model,
      `${on.length} 个 key，并发 ${sumKeys(on, 'busy')} / ${sumKeys(on, 'idle')}（忙 / 闲）`].filter(Boolean).join(' · ');
  }
  const enabled = (list) => list.filter((r) => r.enabled).length;
  return `${b.title} · L1 ${enabled(b.l1_rules)} 条 · L2 ${enabled(b.l2_rules)} 条`;
}

export async function render(view) {
  topicNames = (await api('/api/configs/topic')).map((d) => d.name);
  const list = h('div', { class: 'list' });
  const editor = h('div', { class: 'card' });
  const help = h('p', { class: 'muted small' });

  // 模型列表：每 5 秒刷新每个模型正在支撑的任务与进行中的调用数；离开页面或切换类型后停止
  let activityTimer = null;
  function watchActivity(activity) {
    clearTimeout(activityTimer);
    const tick = async () => {
      if (currentKind !== 'model' || !list.isConnected) return;
      try {
        const data = await api('/api/configs/model-activity');
        for (const [name, el] of Object.entries(activity)) {
          const a = data[name] || { tasks: [], calls: 0 };
          el.className = `activity small${a.tasks.length ? ' busy' : ''}`;
          el.title = a.tasks.map((t) => t.name).join('\n');
          el.replaceChildren(a.tasks.length
            ? h('span', {}, h('i', { class: 'dot' }), `支撑 ${a.tasks.length} 个任务 · 调用中 ${a.calls}`)
            : h('span', { class: 'muted' }, '空闲'));
        }
      } catch { /* 下次再试 */ }
      activityTimer = setTimeout(tick, 5000);
    };
    tick();
  }

  // 模型按用于哪层筛选，先 L2 后 L3，同层按优先级、名称
  const modelFilter = (docs, selected) => h('div', { class: 'seg-ctl', style: 'margin-bottom:8px' },
    [['', '全部'], ['l2', 'L2'], ['l3', 'L3']].map(([layer, text]) => h('button', {
      class: modelLayer === layer ? 'active' : '', onclick: () => { modelLayer = layer; loadList(selected); },
    }, `${text} ${layer ? docs.filter((d) => d.body.use_for === layer).length : docs.length}`)));
  const shownModels = (docs) => docs.filter((d) => !modelLayer || d.body.use_for === modelLayer)
    .sort((a, b) => a.body.use_for.localeCompare(b.body.use_for) || a.body.priority - b.body.priority
      || a.name.localeCompare(b.name));

  async function loadList(selected) {
    const docs = await api(`/api/configs/${currentKind}`);
    if (currentKind === 'topic') topicNames = docs.map((d) => d.name);
    help.textContent = HELP[currentKind];
    const activity = {};      // 模型名 → 显示“支撑几个任务”的元素
    const model = currentKind === 'model';
    const item = (d) => h('a', {
      href: 'javascript:void 0', class: d.name === selected ? 'active' : '', onclick: () => open(d.name),
    },
      h('div', {}, d.name), h('div', { class: 'small muted' }, summary(currentKind, d)),
      model ? (activity[d.name] = h('div', { class: 'activity small' })) : '');
    // 检查主题按分组显示
    const items = currentKind === 'topic'
      ? groupTopics(docs).flatMap(([group, members]) =>
        [h('div', { class: 'list-group' }, group), ...members.map(item)])
      : (model ? shownModels(docs) : docs).map(item);
    list.replaceChildren(
      model ? modelFilter(docs, selected) : '',
      ...items,
      ...(docs.length ? [] : [h('p', { class: 'muted small' }, '暂无')]),
      ...(isAdmin()
        ? [h('button', { style: 'margin-top:10px;width:100%', onclick: openNew }, `+ 新建${TITLES[currentKind]}`)] : []),
    );
    if (!selected) editor.replaceChildren(h('p', { class: 'muted' }, docs.length ? '选择左侧的一项查看或修改。' : ''));
    if (currentKind === 'model') watchActivity(activity);
    return docs;
  }

  function show(name, body, isNew, meta) {
    const readonly = !isAdmin();
    const nameInput = h('input', { value: name, placeholder: '字母、数字、- _ .', disabled: !isNew });
    const content = currentKind === 'topic' ? topicForm(structuredClone(body), readonly)
      : form(currentKind === 'repo' ? REPO_FIELDS : MODEL_FIELDS, body, readonly);
    const result = h('div', { class: 'small' });
    const test = async (event) => {
      event.target.disabled = true;
      result.className = 'small muted';
      result.textContent = '测试中…（每个启用的 key 各发一次请求，Agent 可能需要几十秒）';
      try {
        const res = await api('/api/configs/model-test', {
          method: 'POST', body: { name: isNew ? '' : name, body: content.read() },
        });
        result.className = 'small';
        result.replaceChildren(...res.results.map((r) => h('div', { class: r.ok ? 'ok-text' : 'bad-text' },
          `${r.key}：${r.ok ? `可用，${r.seconds}s，回复：${r.reply}` : `不可用（${r.seconds}s）：${r.error}`}`)),
          res.cli && h('div', { class: 'muted' }, `使用的 CLI：${res.cli}`));
      } catch (err) {
        result.className = 'small bad-text';
        result.textContent = err.message;
      } finally { event.target.disabled = false; }
    };
    const note = h('input', { class: 'version-note', placeholder: '版本说明（选填），如“精简规则 v2”' });
    const save = async () => {
      const target = nameInput.value.trim();
      try {
        const res = await api(`/api/configs/${currentKind}/${encodeURIComponent(target)}`, {
          method: 'PUT', body: { body: content.read(), note: note.value },
        });
        toast(`已保存（配置版本 #${res.revision}）`);
        await loadList(target);
        open(target);
      } catch (err) { toast(err.message, true); }
    };
    // 复制已保存的配置为新名称（导入的代码连同全部版本一起复制）
    const copy = async () => {
      const target = prompt(`把${TITLES[currentKind]} ${name} 复制为：`, `${name}-copy`)?.trim();
      if (!target) return;
      try {
        await api(`/api/configs/${currentKind}/${encodeURIComponent(name)}/copy`, {
          method: 'POST', body: { name: target },
        });
        toast(`已复制为 ${target}`);
        await loadList(target);
        open(target);
      } catch (err) { toast(err.message, true); }
    };
    const remove = async () => {
      const extra = currentKind === 'repo' ? '；导入的代码没有别的代码仓在用时一并删除' : '';
      if (!confirm(`删除${TITLES[currentKind]} ${name}？已完成的扫描任务不受影响${extra}。`)) return;
      try {
        await api(`/api/configs/${currentKind}/${encodeURIComponent(name)}`, { method: 'DELETE' });
        await loadList();
      } catch (err) { toast(err.message, true); }
    };
    editor.replaceChildren(
      h('div', { class: 'form' }, h('div', { class: 'field' },
        h('div', { class: 'field-label' }, '名称', h('span', { class: 'req' }, ' *')),
        h('div', { class: 'field-input' }, nameInput))),
      content.el,
      h('div', { class: 'row actions' },
        !readonly && h('button', { class: 'primary', onclick: save }, '保存'),
        !readonly && currentKind === 'topic' && note,
        currentKind === 'topic' && h('button', { onclick: () => exportRules(nameInput.value.trim(), content) }, '导出规则'),
        !readonly && currentKind === 'topic'
          && h('button', { onclick: () => importRules(nameInput.value.trim() || name, isNew, content) }, '导入规则'),
        !readonly && currentKind === 'model' && h('button', { onclick: test }, '测试连接'),
        !readonly && !isNew && currentKind !== 'model' && h('button', { onclick: copy }, '复制'),
        !readonly && !isNew && h('button', { class: 'danger', onclick: remove }, '删除'),
        meta && (typeof meta === 'string' ? h('span', { class: 'muted small' }, meta) : meta)),
      currentKind === 'model' ? h('div', { style: 'margin-top:10px' }, result) : '');
  }

  // 规则导出：导出表单中当前的规则（含未保存的修改、正在查看的历史版本）
  function exportRules(name, content) {
    const body = content.read();
    const data = { topic: name, l1_rules: body.l1_rules, l2_rules: body.l2_rules, level_rules: body.level_rules };
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: `${name || 'topic'}-rules.json` });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // 规则导入：粘贴或选择文件 → 解析预览（格式不对可用 L2 模型修正）→ 合并进表单（同 id 覆盖，新的追加），保存后生效
  function importRules(name, isNew, content) {
    const text = h('textarea', {
      rows: 12, class: 'code',
      placeholder: '粘贴 JSON / YAML：{"l1_rules": [...], "l2_rules": [...], "level_rules": [...]}，或规则列表',
    });
    const file = h('input', { type: 'file', accept: '.json,.yaml,.yml,.txt' });
    file.addEventListener('change', async () => { if (file.files[0]) text.value = await file.files[0].text(); });
    const repair = h('input', { type: 'checkbox', checked: true });
    const preview = h('div', {});
    let parsed = null;
    const KIND_TITLES = { l1_rules: 'L1 规则', l2_rules: 'L2 规则', level_rules: '分级规则' };
    const parse = async (event) => {
      event.target.disabled = true;
      preview.replaceChildren(h('p', { class: 'muted small' },
        repair.checked ? '解析中…（格式不对时会调用模型修正，可能需要几十秒）' : '解析中…'));
      try {
        const res = await api('/api/configs/topic-rules/import', {
          method: 'POST', body: { text: text.value, current: content.read(), repair: repair.checked },
        });
        parsed = res.rules;
        const total = Object.values(res.rules).reduce((n, rules) => n + rules.length, 0);
        const change = (ids, cls, label) => ids.length > 0 && h('div', { class: 'small' },
          h('span', { class: `badge ${cls}` }, `${label} ${ids.length}`), ' ', ids.join('、'));
        const kinds = Object.entries(res.diff).filter(([kind]) => res.rules[kind].length);
        preview.replaceChildren(...[
          res.repaired && h('div', { class: 'notice' }, '原内容格式不对，已由 L2 模型改写成正确格式，请核对下面的规则后再合并。'),
          res.errors.length > 0 && h('div', { class: 'bad-text small' },
            h('b', {}, `${res.errors.length} 处无法导入（这些规则会被跳过）：`),
            h('ul', {}, res.errors.slice(0, 20).map((e) => h('li', {}, e)))),
          h('div', { class: 'import-diff' }, kinds.map(([kind, d]) => h('div', {},
            h('b', {}, `${KIND_TITLES[kind]} ${res.rules[kind].length} 条`),
            change(d.added, 'ok', '新增'),
            change(d.updated, 'warn', '更新'),
            d.unchanged.length > 0 && h('div', { class: 'small muted' }, `不变 ${d.unchanged.length} 条`)))),
          total
            ? h('details', { class: 'evidence' }, h('summary', {}, '查看解析后的规则'),
              h('pre', { class: 'code small' }, JSON.stringify(res.rules, null, 2)))
            : h('p', { class: 'muted' }, '没有可导入的规则'),
        ].filter(Boolean));
      } catch (err) {
        parsed = null;
        preview.replaceChildren(h('div', { class: 'bad-text small' }, err.message));
      } finally { event.target.disabled = false; }
    };
    modal('导入规则', h('div', { class: 'import-form' },
      h('div', { class: 'row' }, file, h('label', { class: 'check' }, repair, '格式不对时用 L2 配置的模型修正')),
      text, h('div', {}, h('button', { type: 'button', onclick: parse }, '解析预览')), preview), [
      ['取消', (close) => close()],
      ['合并到表单', (close) => {
        if (!parsed || !Object.values(parsed).some((rules) => rules.length)) { toast('请先解析出可导入的规则', true); return; }
        const body = content.read();
        for (const [kind, rules] of Object.entries(parsed)) {
          const incoming = new Map(rules.map((r) => [r.id, r]));
          const kept = (body[kind] || []).map((r) => {
            const next = incoming.get(r.id);
            incoming.delete(r.id);
            return next || r;
          });
          body[kind] = [...kept, ...incoming.values()];
        }
        close();
        show(name, body, isNew, h('span', { class: 'small warn-text' }, '已合并导入的规则，保存后生效'));
        toast('已合并到表单，确认无误后点“保存”');
      }, 'primary'],
    ], { wide: true });
  }

  // 新建检查主题时沿用已有主题的提示词和驳回原因，只需填写规则
  async function openNew() {
    let body = currentKind === 'model' && modelLayer ? { use_for: modelLayer } : {};   // 正在看哪层就新建哪层的
    if (currentKind === 'topic' && topicNames.length) {
      const base = (await api(`/api/configs/topic/${encodeURIComponent(topicNames[0])}`)).body;
      const { languages, reject_reasons, prompts, attrs } = base;
      body = { languages, reject_reasons, prompts, attrs };
    }
    show('', body, true);
  }

  // 检查主题可以查看历史版本：选中后载入编辑器，保存即成为最新版本（建任务时也可直接选历史版本）
  async function open(name, revision = null) {
    const path = `/api/configs/${currentKind}/${encodeURIComponent(name)}`;
    const doc = await api(revision ? `${path}?revision=${revision}` : path);
    let meta = `配置版本 #${doc.revision} · ${doc.author}${doc.note ? ` · ${doc.note}` : ''}`;
    if (currentKind === 'topic') {
      const versions = await api(`${path}/versions`);
      const label = (v, i) => `#${v.revision}${i === 0 ? '（最新）' : ''}${v.note ? ' ' + v.note : ''}`
        + ` · L1 ${v.l1} / L2 ${v.l2} · ${v.author}`;
      const choose = () => {
        const chosen = Number(picker.value);
        open(name, chosen === versions[0].revision ? null : chosen);
      };
      const picker = h('select', { class: 'small-btn', onchange: choose },
        versions.map((v, i) => h('option', { value: v.revision }, label(v, i))));
      picker.value = doc.revision;
      meta = h('span', { class: 'row' }, h('span', { class: 'muted small' }, '版本'), picker,
        revision ? h('span', { class: 'small warn-text' }, '正在查看历史版本，保存后成为最新版本') : '');
    }
    show(name, doc.body, false, meta);
    [...list.querySelectorAll('a')].forEach((a) => a.classList.toggle('active', a.firstChild.textContent === name));
  }

  const tabs = h('div', { class: 'tabs' }, Object.entries(TITLES).map(([kind, title]) => h('button', {
    class: kind === currentKind ? 'active' : '',
    onclick: (event) => {
      currentKind = kind;
      tabs.querySelectorAll('button').forEach((b) => b.classList.remove('active'));
      event.target.classList.add('active');
      loadList();
    },
  }, title)));

  view.append(
    pageHead('配置中心', '代码仓、检查主题（规则与提示词）、模型与网关。每次保存生成新的配置版本，已有任务按创建时的版本执行。'),
    tabs, help, h('div', { class: 'layout' }, h('div', { class: 'card' }, list), editor));
  await loadList();
}
