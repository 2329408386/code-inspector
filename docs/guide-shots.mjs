// 重新生成使用说明的截图（web/guide/）：用本机 Chrome 打开正在运行的服务，按下面的规格截取页面局部，
// 并计算每条标注在图上的位置（百分比）写入 shots.json；标注文字在 web/guide.js 中。
// 用法：node docs/guide-shots.mjs http://127.0.0.1:8090 web/guide <管理员密码>
// 需要服务中已有一个名为 commons-pool 的代码仓、模型 l2、已完成的任务和评测（见 SHOTS 中的路由），没有时按实际数据修改。
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';

const [, , base, outDir, password] = process.argv;
mkdirSync(outDir, { recursive: true });
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
  '--headless=new', '--remote-debugging-port=9418', '--window-size=1440,1000',
  `--user-data-dir=${tmpdir()}/guide-shots-profile`,
  '--no-first-run', '--hide-scrollbars', 'about:blank',
], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let target;
for (let i = 0; i < 150 && !target; i++) {
  await sleep(200);
  try { target = (await (await fetch('http://127.0.0.1:9418/json')).json()).find((t) => t.type === 'page'); } catch {}
}
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener('open', r));
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener('message', (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
  if (msg.method === 'Runtime.exceptionThrown') {
    errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
  }
});
const send = (method, params = {}) => new Promise((resolve) => {
  const n = ++id;
  pending.set(n, resolve);
  ws.send(JSON.stringify({ id: n, method, params }));
});
const evaluate = async (expression) => {
  const res = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  const failure = res.result?.exceptionDetails;
  if (failure) errors.push(`${expression.slice(0, 80)}: ${failure.exception?.description}`);
  return res.result?.result?.value;
};

// 页面内查找元素：label:字段名（表单字段的输入部分）、text:文字（最内层含该文字的元素）、css:选择器
const FINDER = `window.__find = (q) => {
  const [kind, ...rest] = q.split(':'); const t = rest.join(':');
  if (kind === 'css') return document.querySelector(t);
  if (kind === 'label') {
    const f = [...document.querySelectorAll('.field, .tf-field')].find((e) =>
      (e.querySelector('.field-label, .tf-label')?.textContent || '').trim().startsWith(t) && e.offsetParent);
    if (!f) return null;
    return f.classList.contains('field') ? f.querySelector('.field-input').firstElementChild : f.children[1];
  }
  const visible = [...document.querySelectorAll('body *')].filter((e) => e.offsetParent);
  const exact = visible.find((e) => (e.textContent || '').trim() === t);
  if (exact) return exact;
  const all = visible.filter((e) => (e.textContent || '').trim().startsWith(t));
  return all.find((e) => ![...e.children].some((c) => all.includes(c))) || null;
};
window.__click = (q) => { const e = __find(q); if (!e) throw new Error('找不到 ' + q); e.click(); };
window.__mask = () => {          // 网关地址换成示例，避免把内部地址截进图里
  const url = __find('label:网关地址');
  if (url) url.value = 'https://gateway.example.com/v1';
};`;

const S = (q) => JSON.stringify(q);
const SHOTS = [
  { name: 'model', hash: '#/configs', steps: ['text:模型', 'text:l2'],
    clip: { from: 'css:.layout > .card:last-child' },
    marks: [['use', 'label:用于', 'in'], ['engine', 'label:类型', 'in'], ['model', 'label:模型名', 'in'],
      ['url', 'label:网关地址', 'in'], ['keys', 'label:API Key', 'in'], ['prio', 'label:优先级', 'in'],
      ['effort', 'label:推理强度', 'in'], ['test', 'text:测试连接', 't']] },
  { name: 'repo-git', hash: '#/configs', steps: ['text:commons-pool'],
    clip: { from: 'css:.layout > .card:last-child' },
    marks: [['source', 'label:代码来源', 'in'], ['url', 'label:仓库地址', 'in'], ['topics', 'label:检查主题', 'in'],
      ['build', 'label:编译命令', 'in'], ['include', 'label:扫描目录', 'in'], ['exclude', 'label:排除目录', 'in'],
      ['deps', 'text:+ 添加依赖仓', 'r'], ['browse', 'label:代码浏览链接', 'in'], ['copy', 'text:复制', 't']] },
  { name: 'repo-upload', hash: '#/configs', steps: ['text:+ 新建代码仓',
    'JS:const s = __find("label:代码来源"); s.value = "upload"; s.dispatchEvent(new Event("change"))',
    'text:+ 添加依赖仓',
    'JS:const s = document.querySelector("table.keys select"); s.value = "upload";'
      + ' s.dispatchEvent(new Event("change"))',
    'JS:document.querySelector("table.keys input[placeholder^=如]").value = "common-lib"'],
    clip: { from: 'label:名称', to: 'label:依赖代码仓', pad: 24 },
    marks: [['source', 'label:代码来源', 'in'], ['archive', 'text:上传压缩包', 't'], ['folder', 'text:选择目录', 'r'],
      ['note', 'css:.upload-note', 'in'], ['dep', 'css:table.keys tbody select', 'b'],
      ["path", "css:table.keys input[placeholder^=如]", "b"]] },
  { name: 'topic-rules', hash: '#/configs', steps: ['text:检查主题', 'text:concurrency'],
    clip: { from: 'text:L1 工具规则', to: 'text:SB-LI_LAZY_INIT_STATIC', pad: 16, span: 'css:.layout > .card:last-child' },
    marks: [['add', 'text:+ 添加规则', 'tl'], ['search', 'css:input[placeholder^="搜索规则"]', 'b'],
      ['enable', 'text:启用', 'r'], ['edit', 'text:编辑', 'l']] },
  { name: 'topic-actions', hash: '#/configs', steps: ['text:检查主题', 'text:concurrency'],
    clip: { from: 'text:问题分级', to: 'css:.layout > .card:last-child .row.actions', pad: 16, extra: 30 },
    marks: [['levels', 'text:问题分级', 'in'], ['note', 'css:.version-note', 't'], ['export', 'text:导出规则', 't'],
      ['import', 'text:导入规则', 'b'], ['copy', 'text:复制', 't'], ['version', 'css:select.small-btn', 'r']] },
  { name: 'task-form', hash: '#/tasks', steps: ['text:＋ 新建扫描'],
    clip: { from: 'css:.tf' },
    marks: [['name', 'label:任务名称', 'in'], ['repo', 'label:代码仓', 'in'], ['kind', 'label:类型', 'r'],
      ['commit', 'label:commit', 'in'], ['topic', 'css:.tf select.version', 'r'], ['include', 'label:扫描目录', 'b'],
      ['style', 'label:L2 模式', 't'], ['passes', 'label:L2 扫描次数', 'b'], ['layers', 'label:检视层', 'b'],
      ['adv', 'text:高级选项', 'r'], ['estimate', 'text:预估耗时', 't'], ['night', 'text:夜间扫描', 'b'],
      ['start', 'text:开始扫描', 'b']] },
  { name: 'task-advanced', hash: '#/tasks', steps: ['text:＋ 新建扫描', 'text:高级选项'],
    clip: { from: 'css:.tf-advanced', pad: 8 },
    marks: [['slice', 'css:.tf-advanced input[type=number]', 'r'], ['batch', 'label:L3 每批问题数', 'r'],
      ['models', 'text:l3', 'r']] },
  { name: 'task-list', hash: '#/tasks', steps: [],
    clip: { from: 'text:任务列表', to: 'css:.section tbody tr:nth-child(4)', pad: 20, extra: -18 },
    marks: [['filter', 'text:全部代码仓', 'b'], ['link', 'css:.section tbody tr a', 'r'],
      ['del', 'css:.section tbody tr button', 'l']] },
  { name: 'detail-funnel', hash: '#/task/TASK', steps: [],
    clip: { from: 'text:L1 拦截率', to: 'text:执行过程与模型调用', pad: 20 },
    marks: [['rate', 'text:L2 拦截率', 'in'], ['funnel', 'text:阶段漏斗', 'r'], ['human', 'text:人工确认', 't'],
      ['events', 'text:执行过程与模型调用', 'in']] },
  { name: 'detail-issues', hash: '#/task/TASK', steps: [],
    clip: { from: 'text:L1 原始候选', to: 'text:证据 ', pad: 20, span: 'css:#view' },
    marks: [['cand', 'text:L1 原始候选', 'l'], ['export', 'text:导出', 'tl'], ['groups', 'text:C1 致命', 'b'],
      ['confirm', 'text:确认', 'l'], ['reason', 'css:.issue select, select[class*=reason]', 'b'],
      ['evidence', 'text:证据 ', 'in']] },
  { name: 'export', hash: '#/task/TASK', steps: ['text:导出'],
    clip: { from: 'css:.modal' },
    marks: [] },
  { name: 'stats', hash: '#/stats', steps: [],
    clip: { from: 'css:.page-head', to: 'text:每次扫描的拦截率与有效率', pad: 16, extra: 60 },
    marks: [['repo', 'css:.page-head select', 'b'], ['kpi', 'text:有效率', 'in'], ['tabs', 'text:维度对比', 'b']] },
  { name: 'eval', hash: '#/eval/EVAL', steps: [],
    clip: { from: 'css:#view', maxHeight: 900 },
    marks: [] },
  { name: 'eval-new', hash: '#/evals', steps: ['text:＋ 新建评测'],
    clip: { from: 'label:代码仓', to: 'label:commit', pad: 20 },
    marks: [['rounds', 'label:轮数', 'in']] },
  { name: 'users', hash: '#/users', steps: [],
    clip: { from: 'css:#view form', to: 'css:#view .section', pad: 16 },
    marks: [['new', 'text:新建用户', 'b']] },
];

await send('Runtime.enable');
await send('Page.enable');
await send('Page.navigate', { url: `${base}/#/login` });
await sleep(1500);
await evaluate(`(() => {
  const [u, p] = document.querySelectorAll('form input');
  u.value = 'admin';
  p.value = ${S(password)};
  document.querySelector('form button').click();
})()`);
await sleep(1500);

// 路由中的 TASK、EVAL 换成最近一次成功的全量扫描和最近一次评测
const latest = await evaluate(`(async () => {
  const get = (path) => fetch(path, { headers: { Authorization: 'Bearer ' + localStorage.getItem('token') } })
    .then((res) => res.json());
  const tasks = await get('/api/tasks?status=success&kind=full&page_size=1');
  const evals = await get('/api/evals');
  return { TASK: tasks.items[0]?.id, EVAL: evals[0]?.batch };
})()`);
for (const shot of SHOTS) shot.hash = shot.hash.replace(/TASK|EVAL/, (key) => latest[key]);

const manifest = {};
for (const shot of SHOTS) {
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `${base}/?shot=${shot.name}${shot.hash}` });
  await sleep(2200);
  await evaluate(FINDER + '; window.confirm = () => false');
  for (const step of shot.steps) {
    await evaluate(step.startsWith('JS:') ? `(() => { ${step.slice(3)} })()` : `__click(${S(step)})`);
    await sleep(1300);
  }
  await evaluate('__mask()');
  const height = await evaluate('document.documentElement.scrollHeight');
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height, deviceScaleFactor: 1, mobile: false });
  await sleep(500);
  const info = await evaluate(`(() => {
    const c = ${JSON.stringify(shot.clip)}; const pad = c.pad ?? 0;
    const r = (q) => { const e = __find(q); if (!e) throw new Error('找不到 ' + q); return e.getBoundingClientRect(); };
    const a = r(c.from); const b = c.to ? r(c.to) : a;
    const span = c.span ? r(c.span) : null;     // 可选：左右边界取自这个容器
    const x = span ? span.left : Math.max(0, Math.min(a.left, b.left) - pad), y = Math.max(0, a.top - pad);
    const right = span ? span.right : Math.max(a.right, b.right) + pad;
    let h = b.bottom + pad + (c.extra || 0) - y; if (c.maxHeight) h = Math.min(h, c.maxHeight);
    const box = { x, y, width: Math.min(1440, right) - x, height: h };
    const marks = {};
    for (const [key, q, side] of ${JSON.stringify(shot.marks)}) {
      const m = __find(q); if (!m) throw new Error('找不到标注 ' + q);
      const e = m.getBoundingClientRect();
      const px = { in: e.right - 10, r: e.right + 10, l: e.left - 10, t: e.left, tl: e.right, b: e.left }[side];
      const middle = e.top + e.height / 2;
      const py = { in: middle, r: middle, l: middle, t: e.top - 6, tl: e.top - 6, b: e.bottom + 6 }[side];
      marks[key] = [+((px - box.x) / box.width * 100).toFixed(2), +((py - box.y) / box.height * 100).toFixed(2), side];
    }
    return { box, marks };
  })()`);
  if (!info) { errors.push(`${shot.name}: 截图区域计算失败`); continue; }
  const shotRes = await send('Page.captureScreenshot', { format: 'png', clip: { ...info.box, scale: 1 } });
  writeFileSync(`${outDir}/${shot.name}.png`, Buffer.from(shotRes.result.data, 'base64'));
  manifest[shot.name] = { w: Math.round(info.box.width), h: Math.round(info.box.height), marks: info.marks };
}
writeFileSync(`${outDir}/shots.json`, JSON.stringify(manifest, null, 1) + '\n');
console.log(JSON.stringify({ errors, shots: Object.keys(manifest) }, null, 1));
ws.close();
chrome.kill();
