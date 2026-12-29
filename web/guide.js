// 使用说明：按使用顺序介绍每个页面怎么填（截图上直接标注），以及内嵌的设计文档（docs/design.html）。
// 截图与标注位置在 guide/ 下：shots.json 记录每张图的尺寸和标注点（百分比），标注文字写在这里。
import { h, pageHead } from './lib.js';

// 每节：标题、说明段落、步骤、截图 [图名, { 标注点: 文字 }, 图注]
const SECTIONS = [
  {
    id: 'start', title: '开始之前',
    text: [
      '扫描分三层：L1 用 PMD、SpotBugs、Semgrep 等工具按规则扫描，L2 让大模型直接读代码找问题，两层都尽量多发现；'
        + 'L3 让 Agent（codex / opencode）带着整个代码仓逐个复核，拦截误报和没有实际影响的问题，剩下的按 C1–C4 定级后交给人确认。',
      '管理员可以修改配置、新建和停止任务；普通用户可以查看所有内容，并对问题做人工判断。',
    ],
    steps: ['在“配置中心 → 模型”里配置 L2、L3 用的模型', '在“配置中心 → 代码仓”里登记要扫描的代码（Git 地址或导入代码）',
      '在“扫描任务”里新建扫描，等待完成', '打开任务，逐个确认或驳回 C1、C2 问题，需要时导出'],
  },
  {
    id: 'model', title: '1. 配置模型', text: [
      '模型是全局的，所有代码仓共用。一个模型可以配多个 API Key，每个 key 单独设置并发数，所有启用的 key 一起分担调用。'
        + '一个模型都不配时，L2、L3 都用服务器本机的 codex。',
    ],
    shots: [['model', {
      use: '勾选用在哪层：L2 找问题，L3 复核', engine: 'L3 只能选 codex / opencode', model: '网关上的模型名',
      url: '网关地址，一般以 /v1 结尾', keys: '每个 key 按网关限制填并发数', prio: '数字小的先用，同级一起分担',
      effort: '模型不支持“中”时选高，或选“不传”', test: '保存前先测试，确认每个 key 都能用',
    }, '模型配置：填好后点“测试连接”，每个 key 各发一次请求，显示是否可用和回复']],
  },
  {
    id: 'repo', title: '2. 配置代码仓', text: [
      '代码来源有两种：服务器能直接 git clone 的地址；或者直接上传代码（压缩包或整个目录），适合服务器访问不到的仓库。'
        + '新建扫描时会带出这里的检查主题和目录，可以临时修改。',
    ],
    shots: [
      ['repo-git', {
        source: '选择“Git 地址”', url: 'https、ssh 地址都可以，服务器要有权限', topics: '默认用哪些检查主题',
        build: 'SpotBugs 需要先编译，留空则跳过', include: '只扫这些目录，每行一个；留空扫整仓', exclude: '如 **/test/**',
        deps: '源码依赖的其它仓，编译前检出', browse: '可选：从问题直接跳到代码', copy: '一键复制成新的代码仓',
      }, '用 Git 地址登记代码仓'],
      ['repo-upload', {
        source: '选择“导入代码”', archive: 'zip / tar.gz；只有一个顶层目录时自动去掉', folder: '或直接选项目目录',
        note: '可写这次导入的说明', dep: '依赖仓也可以导入代码', path: '相对项目根目录，如 common-lib 或 ../base',
      }, '导入代码：每次导入是一个新版本，内容不变时不会生成新版本；第一次导入后记得点“保存”'],
    ],
    tips: [
      '选目录上传时，会自动跳过 .git、.idea、node_modules，以及不在 src 下的 target、build 等目录，上传前会提示跳过了哪些目录。',
      '导入的代码大小和文件数有上限（config.json 中的 max_upload_mb、max_upload_files，默认 500 MB、5 万个文件）。',
      '依赖仓的“放置目录”相对主项目根目录：要放到项目根目录下就填目录名（如 wh_base），要放到同级就填 ../wh_base。',
    ],
  },
  {
    id: 'topic', title: '3. 检查主题（规则与提示词）', text: [
      '检查主题定义“查哪类问题”：L1 工具规则、L2 规则、等级定义与分级规则、提示词。内置“多线程与多进程”和“数据库访问”两个主题，一般不用改；'
        + '想查别的类型的问题，复制一个主题后修改规则和提示词即可。每次保存是一个新版本，建任务时可以选历史版本。',
    ],
    shots: [
      ['topic-rules', {
        add: '添加规则（弹窗填写）', search: '按 id、名称搜索', enable: '取消勾选即停用', edit: '修改规则内容',
      }, 'L1 / L2 规则：勾选的才会参与扫描'],
      ['topic-actions', {
        levels: '展开设置等级与分级规则', note: '写版本说明，方便建任务时选择', export: '导出规则为 JSON',
        import: '批量导入，格式不对时可让模型修正', copy: '复制成新主题', version: '切换查看历史版本',
      }, '保存、导入导出、复制与历史版本'],
    ],
  },
  {
    id: 'task', title: '4. 新建扫描', text: [
      '在“扫描任务”页点“＋ 新建扫描”。选好代码仓后，分支、检查主题和目录都会带出默认值，一般直接点“开始扫描”即可。'
        + '导入代码的代码仓没有分支，改为选择版本；增量扫描时选择要对比的旧版本。',
    ],
    shots: [
      ['task-form', {
        name: '留空自动生成', repo: '选择要扫描的代码仓', kind: '增量：只扫相对目标分支改动的文件', commit: '留空用最新提交',
        topic: '每个主题可以选版本', include: '默认取代码仓配置，可临时修改', style: '推荐极简：检出更全、更稳定',
        passes: '扫 N 次取合集，越多越全也越慢', layers: '一般保持“自动”', adv: '切片、L3 每批数量、参与的模型',
        estimate: '按代码规模和历史耗时预估', night: '勾选后定时开始（默认当晚 21 点）', start: '提交后进入排队',
      }, '新建扫描表单：右侧实时显示预估耗时'],
      ['task-advanced', {
        slice: '默认一个文件一片', batch: '越少越不容易超时', models: '只用选中的模型；默认全部',
      }, '高级选项：一般不用改'],
    ],
  },
  {
    id: 'detail', title: '5. 查看任务', text: [
      '任务列表可以按代码仓、状态、类型、创建人、主题筛选。默认按执行顺序：执行中、排队中、定时的在前，也可以改成按创建时间。'
        + '同一时间只执行一个任务，排队中的任务可以“插队”排到最前，或用 ↑ ↓ 调整先后。点任务名称进入详情。',
    ],
    shots: [
      ['task-list', { filter: '按条件筛选', link: '点名称查看详情', del: '删除已结束的任务' }, '任务列表'],
      ['detail-funnel', {
        rate: '拦截率：L3 拦掉的占比', funnel: '每一层发现多少、拦截多少', human: '最终交给人确认的问题',
        events: '各阶段耗时、模型调用与 token',
      }, '任务详情：从上到下是任务参数、三个比例、阶段漏斗、执行过程'],
    ],
  },
  {
    id: 'review', title: '6. 判断问题与导出', text: [
      '问题按等级分组：C1 致命、C2 严重需要人工逐个确认；C3、C4 可以抽查；“已拦截”是 L3 判为非问题的，可以抽查看有没有误拦。'
        + '人工结论按问题指纹记录，以后的扫描再遇到同一个问题会沿用。',
    ],
    shots: [
      ['detail-issues', {
        cand: '查看 L1 / L2 原始结果与去重分组', export: '导出为 CSV / JSON', groups: '按等级切换',
        confirm: '确认是真问题', reason: '驳回时先选原因，再写理由（必填）', evidence: '展开查看 L3 查到的证据',
      }, '逐个确认或驳回，驳回必须写理由，驳回后同一代码仓再扫到同样的代码不再报；下方是 L3 给出的结论、触发场景和修改建议'],
      ['export', {}, '导出：选择等级和人工结论，Excel 可直接打开 CSV'],
    ],
  },
  {
    id: 'stats', title: '7. 统计', text: [
      '看 L3 拦截了多少、交给用户的问题有多少是有效的（没被人工驳回即有效），以及这些比例随每次扫描的变化。'
        + '下方可切换阶段漏斗、维度对比（如 L2 模式）、按规则统计和模型成本。',
    ],
    shots: [['stats', { repo: '选择代码仓和统计范围', kpi: '有效率越高越好', tabs: '切换不同的统计维度' }, '统计页']],
  },
  {
    id: 'eval', title: '8. 评测', text: [
      '评测用同一个 commit、同一套配置重复扫描 N 轮，看结果是否稳定、L3 判得准不准，并给出改进建议（L4）。'
        + '调整规则、提示词或模型之后，可以用评测对比效果。',
    ],
    shots: [
      ['eval-new', { rounds: '重复几轮，建议 3 轮' }, '新建评测：其余选项与新建扫描相同'],
      ['eval', {}, '评测结果：各轮一致性、每条规则的稳定程度与 L4 建议'],
    ],
  },
  {
    id: 'users', title: '9. 用户', text: ['仅管理员可见：新建账号、调整角色、停用账号、重置密码。'],
    shots: [['users', { new: '填写账号、初始密码和角色' }, '用户管理']],
  },
  {
    id: 'faq', title: '常见问题', faq: [
      ['opencode / codex 找不到或启动失败', '服务以后台方式启动时 PATH 可能不完整。确认命令在服务器上能直接运行，'
        + '再在“模型”里点“测试连接”，结果里会显示实际使用的 CLI 路径和版本。'],
      ['L3 经常超时', '在高级选项里把“L3 每批问题数”调小；或在模型配置里调大“单次超时”。超时的批次会自动拆成两半重试。'],
      ['SpotBugs 没有结果', 'SpotBugs 需要编译后的 class 文件：代码仓要填编译命令；导入代码时要带上 pom.xml 等构建文件和源码依赖。'],
      ['为什么 L2 发现很多，最后剩下很少', '这是设计目标：L1、L2 尽量多发现，L3 严格拦截误报和没有实际影响的问题，只把有价值的交给人。'],
    ],
  },
];

let shots = null;

// 截图 + 标注：标注点位置来自 shots.json，序号与图下方的说明对应
function figure([name, notes, caption]) {
  const meta = shots[name];
  if (!meta) return h('p', { class: 'muted small' }, `缺少截图：${name}`);
  const pins = Object.entries(notes).filter(([key]) => meta.marks[key]).map(([key, text], i) => {
    const [x, y, side] = meta.marks[key];
    return h('span', { class: `pin pin-${side}`, style: `left:${x}%;top:${y}%` }, h('b', {}, i + 1), text);
  });
  return h('figure', { class: 'shot' },
    h('div', { class: 'shot-frame' },
      h('img', { src: `/guide/${name}.png`, alt: caption, width: meta.w, height: meta.h }), ...pins),
    h('figcaption', {}, caption));
}

function section(s) {
  return h('section', { class: 'guide-section', id: `guide-${s.id}` },
    h('h3', {}, s.title),
    (s.text || []).map((t) => h('p', {}, t)),
    s.steps && h('ol', { class: 'guide-steps' }, s.steps.map((t) => h('li', {}, t))),
    (s.shots || []).map(figure),
    s.tips && h('ul', { class: 'guide-tips' }, s.tips.map((t) => h('li', {}, t))),
    s.faq && h('div', { class: 'guide-faq' },
      s.faq.map(([q, a]) => h('details', {}, h('summary', {}, q), h('p', {}, a)))));
}

// 设计文档：iframe 内嵌，可放大、全屏、在新窗口打开。文档默认缩到适应宽度，放大由文档自己的 setZoom 完成
// （连线按新的比例重画）；100% 即适应宽度
function designDoc() {
  const frame = h('iframe', { src: '/docs/design.html', title: '设计文档' });
  const box = h('div', { class: 'design-doc' }, frame);
  let zoom = Number(localStorage.getItem('designZoom')) || 1;
  const label = h('span', { class: 'muted small zoom-label' });
  const apply = () => {
    label.textContent = `${Math.round(zoom * 100)}%`;
    frame.contentWindow?.setZoom?.(zoom);
  };
  const step = (delta) => () => {
    zoom = Math.min(3, Math.max(1, zoom + delta));
    localStorage.setItem('designZoom', zoom);
    apply();
  };
  frame.addEventListener('load', apply);
  apply();
  const bar = h('div', { class: 'row doc-bar' },
    h('button', { class: 'small-btn', onclick: step(-0.25), title: '缩小' }, '－'), label,
    h('button', { class: 'small-btn', onclick: step(0.25), title: '放大' }, '＋'),
    h('button', { class: 'small-btn', onclick: () => box.requestFullscreen() }, '全屏'),
    h('a', { class: 'small-btn button-link', href: '/docs/design.html', target: '_blank' }, '新窗口打开'),
    h('span', { class: 'muted small' }, '全屏后按 Esc 退出'));
  return [bar, box];
}

export async function render(view, tab = 'usage') {
  const tabs = h('div', { class: 'tabs' }, [['usage', '使用说明'], ['design', '设计文档']].map(([key, title]) =>
    h('button', { class: key === tab ? 'active' : '', onclick: () => { location.hash = `#/guide/${key}`; } }, title)));
  view.append(pageHead('使用说明', '每个页面怎么用、怎么填，以及系统的设计文档。'), tabs);
  if (tab === 'design') {
    view.append(...designDoc());
    return;
  }
  shots ??= await fetch('/guide/shots.json').then((res) => res.json());
  const jump = (id) => (event) => {
    event.preventDefault();
    document.getElementById(`guide-${id}`).scrollIntoView({ behavior: 'smooth' });
  };
  view.append(h('div', { class: 'guide' },
    h('nav', { class: 'guide-toc' }, SECTIONS.map((s) => h('a', { href: '#/guide', onclick: jump(s.id) }, s.title))),
    h('div', { class: 'guide-body' }, SECTIONS.map(section))));
}
