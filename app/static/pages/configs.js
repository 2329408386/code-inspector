// 配置中心：所有配置类型共用一个 YAML 编辑器；登录用户只读，管理员可保存、删除、导入
import { api, fmtTime, h, isAdmin, table, toast } from '../lib.js';

let currentKind = 'repo';

const TEMPLATES = {
  repo: 'url: https://example.com/group/repo.git\ndefault_branch: master\nlanguage: java\n'
    + '# 编译命令，SpotBugs / Infer 需要；Infer 要求单条命令\nbuild_command: mvn -q -DskipTests compile\n'
    + '# 问题跳转到代码的链接模板\nbrowse_url: https://example.com/group/repo/blob/{commit}/{file}#L{line}\nprefilter: true\n',
  model: '# engine: chat 供 L2；codex / opencode 供 L3\nengine: codex\nmodel: ""   # codex 留空表示用本机 ~/.codex 的默认模型\n'
    + 'reasoning_effort: medium\nconcurrency: 4\n'
    + '# 留空：chat 用 INSPECTOR_LLM_BASE_URL；codex / opencode 用 CLI 本机配置\nbase_url: ""\n'
    + '# 密钥所在的环境变量名（写在 .env，须以 INSPECTOR_KEY_ 开头）；留空用 INSPECTOR_LLM_API_KEY\napi_key_env: ""\n'
    + 'repos: []   # 为空表示所有代码仓\ntimeout: 1800\n',
  ruleset: 'topic: concurrency\nl1: []   # 为空表示主题中全部启用的 L1 规则\nl2: []\n',
  binding: 'repo: backend\npath: ""   # 为空表示整仓；可细到目录，如 order/\nrulesets: [concurrency-default]\n',
  scan_preset: 'repo: backend\nbranch: master\ninclude: [order/]\nexclude: ["**/test/**"]\n',
  topic: '# 建议从已有主题复制后修改\ntitle: 新主题\nlanguages: [java]\nprompts:\n  l2_scan: |\n    {{ output_format }}\n',
};

export async function render(view) {
  const kinds = await api('/api/configs/kinds');
  const { revision } = await api('/api/configs/revision');
  const editor = h('div', { class: 'card' }, h('p', { class: 'muted' }, '选择左侧配置查看；管理员可新建或修改。'));
  const list = h('div', { class: 'list' });

  async function loadList(selected) {
    const docs = await api(`/api/configs/${currentKind}`);
    list.replaceChildren(...[
      ...docs.map((d) => h('a', { href: 'javascript:void 0', class: d.name === selected ? 'active' : '', onclick: () => open(d.name) }, d.name)),
      docs.length ? null : h('p', { class: 'muted small' }, '暂无'),
      isAdmin() && h('button', { style: 'margin-top:10px;width:100%', onclick: () => openNew() }, '+ 新建'),
    ].filter(Boolean));
  }

  function showEditor({ name, text, readonly, meta, isNew }) {
    const nameInput = h('input', { value: name || '', placeholder: '名称（字母、数字、- _ .）', disabled: !isNew });
    const area = h('textarea', { class: 'code', spellcheck: 'false', readonly: readonly || !isAdmin() }, '');
    area.value = text;
    const save = async () => {
      try {
        const res = await api(`/api/configs/${currentKind}/${encodeURIComponent(nameInput.value.trim())}`, { method: 'PUT', body: { yaml: area.value } });
        toast(`已保存，配置版本 #${res.revision}`);
        await loadList(nameInput.value.trim());
        open(nameInput.value.trim());
      } catch (err) { toast(err.message, true); }
    };
    const remove = async () => {
      if (!confirm(`删除 ${currentKind}/${name}？删除也会生成新版本，可在历史中查看。`)) return;
      try { await api(`/api/configs/${currentKind}/${encodeURIComponent(name)}`, { method: 'DELETE' }); await loadList(); editor.replaceChildren(); }
      catch (err) { toast(err.message, true); }
    };
    editor.replaceChildren(
      h('div', { class: 'row', style: 'margin-bottom:10px' },
        h('label', { class: 'grow' }, '名称', nameInput),
        meta && h('span', { class: 'muted small' }, meta),
        !readonly && isAdmin() && h('button', { class: 'primary', onclick: save }, '保存'),
        !readonly && !isNew && isAdmin() && h('button', { class: 'danger', onclick: remove }, '删除'),
        !isNew && h('button', { onclick: () => showHistory(name) }, '历史')),
      area);
  }

  async function open(name, rev) {
    const doc = await api(`/api/configs/${currentKind}/${encodeURIComponent(name)}${rev ? `?revision=${rev}` : ''}`);
    showEditor({ name, text: doc.yaml, readonly: !!rev, meta: `版本 #${doc.revision} · ${doc.author} · ${fmtTime(doc.created_at)}${rev ? '（历史版本，只读）' : ''}` });
    [...list.querySelectorAll('a')].forEach((a) => a.classList.toggle('active', a.textContent === name));
  }

  function openNew() {
    showEditor({ name: '', text: TEMPLATES[currentKind] || '', isNew: true });
  }

  async function showHistory(name) {
    const items = await api(`/api/configs/${currentKind}/${encodeURIComponent(name)}/history`);
    editor.replaceChildren(h('h3', { style: 'margin-top:0' }, `${name} 的历史版本`), table([
      ['版本', (i) => (i.deleted ? `#${i.revision}（删除）` : h('a', { href: 'javascript:void 0', onclick: () => open(name, i.revision) }, `#${i.revision}`))],
      ['修改人', (i) => i.author], ['时间', (i) => fmtTime(i.created_at)],
    ], items), h('button', { style: 'margin-top:12px', onclick: () => open(name) }, '返回当前版本'));
  }

  const tabs = h('div', { class: 'tabs' }, kinds.map((k) => h('button', {
    class: k.kind === currentKind ? 'active' : '',
    onclick: (event) => {
      currentKind = k.kind;
      tabs.querySelectorAll('button').forEach((b) => b.classList.remove('active'));
      event.target.classList.add('active');
      editor.replaceChildren();
      loadList();
    },
  }, k.title)));

  const importInput = h('input', { type: 'file', accept: '.yaml,.yml', hidden: true, onchange: async () => {
    const file = importInput.files[0];
    if (!file) return;
    try {
      const res = await api('/api/configs/import', { method: 'POST', body: { yaml: await file.text() } });
      toast(`已导入 ${res.saved} 项，配置版本 #${res.revision}`);
      loadList();
    } catch (err) { toast(err.message, true); }
    importInput.value = '';
  } });
  const exportAll = async () => {
    const text = await api('/api/configs/export');
    const link = h('a', { href: URL.createObjectURL(new Blob([text], { type: 'text/yaml' })), download: `configs-r${revision}.yaml` });
    link.click();
  };

  view.append(
    h('div', { class: 'row' }, h('h2', { class: 'grow' }, '配置中心'), h('span', { class: 'muted' }, `当前配置版本 #${revision}`),
      h('button', { onclick: exportAll }, '导出 YAML'), isAdmin() && h('button', { onclick: () => importInput.click() }, '导入 YAML'), importInput),
    tabs,
    h('div', { class: 'layout' }, h('div', { class: 'card' }, list), editor));
  await loadList();
}
