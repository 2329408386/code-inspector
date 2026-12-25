// 折线图（原生 SVG）：比例类指标随扫描次数的变化。
// - 纵轴固定 0–100%，横轴为扫描序号（按时间正序），刻度显示日期
// - 2px 线、8px 圆点（白色描边），缺值处断开；每条线末端直接标注名称和最新值，避免只靠颜色区分
// - 悬停显示竖线和提示框（各系列的值与分子 / 分母），点击跳到该次扫描
import { h, pct } from './lib.js';

const NS = 'http://www.w3.org/2000/svg';
const W = 960;
const H = 300;
const M = { top: 14, right: 150, bottom: 34, left: 44 };

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
  el.append(...children.flat().filter((c) => c != null));
  return el;
}

// series: [{ key, name, color, detail?: (point) => '3 / 10' }]；points 按时间正序，每个点 { [key]: 0–1 或 null, label, onClick }
export function lineChart(points, series, { tooltipHead = (p) => p.label } = {}) {
  const plotW = W - M.left - M.right;
  const plotH = H - M.top - M.bottom;
  const n = points.length;
  const x = (i) => M.left + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const y = (v) => M.top + (1 - v) * plotH;

  const grid = s('g', { class: 'grid' });
  const axis = s('g', { class: 'axis' });
  for (const v of [0, 0.25, 0.5, 0.75, 1]) {
    grid.append(s('line', { x1: M.left, x2: M.left + plotW, y1: y(v), y2: y(v) }));
    axis.append(s('text', { x: M.left - 8, y: y(v) + 4, 'text-anchor': 'end' }, `${v * 100}%`));
  }
  const step = Math.max(1, Math.ceil(n / 7));                         // 最多约 8 个横轴刻度
  points.forEach((p, i) => {
    if ((i % step === 0 && (i === n - 1 || n - 1 - i >= step)) || i === n - 1) {   // 末尾刻度前留出间隔
      const anchor = n === 1 ? 'middle' : i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle';
      axis.append(s('text', { x: x(i), y: H - 10, 'text-anchor': anchor }, p.label));
    }
  });

  const lines = s('g');
  const ends = [];
  for (const sr of series) {
    let d = '';
    let pen = false;
    const dots = [];
    points.forEach((p, i) => {
      const v = p[sr.key];
      if (v == null) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
      dots.push(s('circle', { cx: x(i), cy: y(v), r: 4, fill: sr.color }));
    });
    lines.append(s('g', { class: 'series' }, s('path', { d, stroke: sr.color }), dots));
    const last = [...points.keys()].reverse().find((i) => points[i][sr.key] != null);
    if (last != null) ends.push({ sr, i: last, v: points[last][sr.key], y: y(points[last][sr.key]) });
  }

  // 末端标注：按纵坐标排序后上下推开，至少间隔 16px
  ends.sort((a, b) => a.y - b.y);
  ends.forEach((e, k) => { if (k && e.y - ends[k - 1].y < 16) e.y = ends[k - 1].y + 16; });
  const labels = ends.map((e) => s('g', {},
    s('circle', { cx: x(e.i) + 12, cy: e.y, r: 3.5, fill: e.sr.color }),
    s('text', { x: x(e.i) + 20, y: e.y + 4, class: 'end-label' }, `${e.sr.name} ${pct(e.v)}`)));

  const cross = s('line', { class: 'crosshair', y1: M.top, y2: M.top + plotH, visibility: 'hidden' });
  const tip = h('div', { class: 'tooltip', hidden: true });
  const wrap = h('div', { class: 'chart' });
  const hits = points.map((p, i) => {
    const half = n === 1 ? plotW / 2 : plotW / (n - 1) / 2;
    const rect = s('rect', { class: 'hit', x: x(i) - half, y: M.top, width: half * 2, height: plotH });
    rect.addEventListener('mouseenter', () => {
      cross.setAttribute('x1', x(i));
      cross.setAttribute('x2', x(i));
      cross.setAttribute('visibility', 'visible');
      tip.replaceChildren(h('div', { class: 't-head' }, tooltipHead(p)),
        ...series.map((sr) => h('div', { class: 't-row' },
          h('span', { class: 'swatch', style: `--c:${sr.color}` }), sr.name,
          h('b', {}, pct(p[sr.key]),
            sr.detail ? h('span', { class: 'muted', style: 'font-weight:400' }, `（${sr.detail(p)}）`) : ''))));
      tip.hidden = false;
      const box = wrap.getBoundingClientRect();
      const px = (x(i) / W) * box.width;
      tip.style.left = `${Math.min(Math.max(px + 14, 0), box.width - 250)}px`;
      tip.style.top = '8px';
      if (px + 14 > box.width - 250) tip.style.left = `${Math.max(px - 264, 0)}px`;
    });
    if (p.onClick) rect.addEventListener('click', p.onClick);
    return rect;
  });
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img' }, grid, axis, cross, lines, labels, hits);
  svg.addEventListener('mouseleave', () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); });
  wrap.append(svg, tip);
  return h('div', {},
    h('div', { class: 'legend', style: 'margin-bottom:8px' },
      series.map((sr) => h('span', {}, h('i', { style: `--c:${sr.color}` }), sr.name))),
    wrap);
}
