/**
 * Spend over time, stacked by user or by model.
 *
 * One fetch per range; everything else - which users, which models, what to
 * stack by, what to measure - is a re-render of the same rows in the browser.
 * The server has already folded the usage log into one bucket per period, user
 * and model (chat_kit/data/usage.py), so the payload is small and no filter
 * change costs a round trip.
 *
 * Drawn as SVG by hand rather than with a chart library: the CSP forbids a CDN
 * and vendoring one for a single stacked column chart is more code than the
 * chart. The rules it follows are the dataviz skill's - thin marks, a 2px
 * surface gap between stacked segments, a rounded cap on the top segment only,
 * recessive hairline gridlines, a legend for identity, one tooltip listing
 * every series at the hovered period, and a table so nothing is reachable by
 * hover alone.
 *
 * Colours are classes (`s1`..`s7`, `sother`) resolved by pages.css, which is
 * what makes them theme-aware under `style-src 'self'`: no inline fills. A
 * series keeps its slot as the filters change - a colour that repainted every
 * time a user was ticked would say nothing.
 */

const SLOTS = 7;
const WIDTH = 860;
const HEIGHT = 320;
const MARGIN = { top: 16, right: 16, bottom: 36, left: 64 };
const MAX_BAR_WIDTH = 24;
const SEGMENT_GAP = 2;
const CAP_RADIUS = 4;
const MAX_X_LABELS = 10;
const SVG_NS = 'http://www.w3.org/2000/svg';

const MEASURES = {
  cost: { label: 'Cost', of: (row) => row.cost, format: formatMoney, axis: formatMoney },
  tokens: {
    label: 'Tokens',
    of: (row) => row.prompt_tokens + row.completion_tokens,
    format: (v) => v.toLocaleString(),
    axis: formatCompact,
  },
  requests: {
    label: 'Requests',
    of: (row) => row.requests,
    format: (v) => v.toLocaleString(),
    axis: formatCompact,
  },
};

const el = {
  summary: document.getElementById('usage-summary'),
  range: document.getElementById('usage-range'),
  stack: document.getElementById('usage-stack'),
  measure: document.getElementById('usage-measure'),
  users: document.getElementById('usage-users'),
  models: document.getElementById('usage-models'),
  card: document.getElementById('usage-card'),
  chart: document.getElementById('usage-chart'),
  tooltip: document.getElementById('usage-tooltip'),
  legend: document.getElementById('usage-legend'),
  empty: document.getElementById('usage-empty'),
  tableDimension: document.getElementById('usage-table-dimension'),
  tableBody: document.querySelector('#usage-table tbody'),
};

const state = {
  data: null,
  // Ticked ids per dimension; null means "all", which is also what an empty
  // selection falls back to - a chart of nothing is never what was meant.
  selected: { user: null, model: null },
  // Colour slot per entity id, per dimension. Assigned when an entity is first
  // drawn and kept after that; see `assignSlots`.
  slots: { user: new Map(), model: new Map() },
};

function formatMoney(value) {
  if (value === 0) return '$0';
  if (value >= 100) return `$${Math.round(value).toLocaleString()}`;
  if (value >= 1) return `$${value.toFixed(2)}`;
  return `$${value.toFixed(3)}`;
}

function formatCompact(value) {
  if (value >= 1e6) return `${(value / 1e6).toFixed(value >= 1e7 ? 0 : 1)}M`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(value >= 1e4 ? 0 : 1)}K`;
  return `${value}`;
}

function formatPeriod(iso, granularity) {
  const date = new Date(`${iso}T00:00:00`);
  const day = date.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  return granularity === 'week' ? `w/c ${day}` : day;
}

function svg(name, attributes = {}) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

/** Clean axis ticks: 0 to a round number just above the maximum. */
function niceTicks(max, count = 4) {
  if (max <= 0) return { top: 1, ticks: [0, 1] };
  const rough = max / count;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const residual = rough / magnitude;
  const step = (residual > 5 ? 10 : residual > 2.5 ? 5 : residual > 1.5 ? 2 : 1) * magnitude;
  const top = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = 0; v <= top + step / 2; v += step) ticks.push(v);
  return { top, ticks };
}

/* ------------------------------------------------------------------ data */

function dimensionId(row, dimension) {
  return dimension === 'user' ? row.user_id : row.model_id;
}

function nameOf(id, dimension) {
  const names = dimension === 'user' ? state.data.users : state.data.models;
  return names[id] || id;
}

function rowsInScope() {
  const { user, model } = state.selected;
  return state.data.rows.filter(
    (row) => (!user || user.has(row.user_id)) && (!model || model.has(row.model_id)),
  );
}

/** Entities of a dimension with their totals, largest first. */
function totalsBy(rows, dimension, measure) {
  const totals = new Map();
  for (const row of rows) {
    const id = dimensionId(row, dimension);
    totals.set(id, (totals.get(id) || 0) + measure.of(row));
  }
  return [...totals.entries()].sort((a, b) => b[1] - a[1]);
}

/**
 * Give each visible entity a colour slot, keeping the slots already held.
 *
 * Only entities that are newly visible take a slot, and only from the ones no
 * visible entity holds - so ticking or unticking one series never repaints
 * another. Whoever is left past the seventh slot folds into "Other".
 */
function assignSlots(dimension, ranked) {
  const slots = state.slots[dimension];
  const visible = new Set(ranked.map(([id]) => id));
  const taken = new Set([...slots].filter(([id]) => visible.has(id)).map(([, s]) => s));
  for (const [id] of ranked) {
    if (slots.has(id)) continue;
    let free = 1;
    while (free <= SLOTS && taken.has(free)) free += 1;
    if (free > SLOTS) break;
    slots.set(id, free);
    taken.add(free);
  }
  return ranked.map(([id, total]) => ({
    id,
    total,
    slot: slots.get(id) ?? 'other',
    name: nameOf(id, dimension),
  }));
}

/* ---------------------------------------------------------------- render */

function render() {
  if (!state.data) return;
  const dimension = el.stack.value;
  const measure = MEASURES[el.measure.value];
  const rows = rowsInScope();
  const series = assignSlots(dimension, totalsBy(rows, dimension, measure));
  const { periods, granularity } = state.data;

  // Series in slot order for the legend; "Other" last as one entry.
  const coloured = series.filter((s) => s.slot !== 'other').sort((a, b) => a.slot - b.slot);
  const other = series.filter((s) => s.slot === 'other');
  const legend = other.length
    ? [...coloured, { id: null, slot: 'other', name: `Other (${other.length})` }]
    : coloured;
  const slotOf = new Map(series.map((s) => [s.id, s.slot]));

  // One stack per period: value per legend entry, in legend order.
  const stacks = periods.map((period) => {
    const values = new Map(legend.map((entry) => [entry.slot, 0]));
    for (const row of rows) {
      if (row.period !== period) continue;
      const slot = slotOf.get(dimensionId(row, dimension));
      values.set(slot, values.get(slot) + measure.of(row));
    }
    return { period, values };
  });

  const grandTotal = rows.reduce((sum, row) => sum + measure.of(row), 0);
  el.summary.textContent =
    `${measure.format(grandTotal)} across ${series.length} ${dimension}${series.length === 1 ? '' : 's'} ` +
    `and ${rows.reduce((n, r) => n + r.requests, 0).toLocaleString()} requests`;

  drawChart(stacks, legend, measure, granularity);
  drawLegend(legend);
  drawTable(series, rows, dimension);
  el.empty.hidden = rows.length > 0;
}

function drawChart(stacks, legend, measure, granularity) {
  const chart = el.chart;
  while (chart.childElementCount > 1) chart.removeChild(chart.lastChild);

  const plot = {
    x: MARGIN.left,
    y: MARGIN.top,
    w: WIDTH - MARGIN.left - MARGIN.right,
    h: HEIGHT - MARGIN.top - MARGIN.bottom,
  };
  const max = Math.max(0, ...stacks.map((s) => [...s.values.values()].reduce((a, b) => a + b, 0)));
  const { top, ticks } = niceTicks(max);
  const y = (value) => plot.y + plot.h - (value / top) * plot.h;

  // Gridlines and the y axis: hairlines, labels in muted ink.
  const grid = svg('g', { class: 'usage-grid' });
  for (const tick of ticks) {
    grid.append(svg('line', { x1: plot.x, x2: plot.x + plot.w, y1: y(tick), y2: y(tick) }));
    const label = svg('text', { x: plot.x - 8, y: y(tick), 'text-anchor': 'end', dy: '0.35em' });
    label.textContent = measure.axis(tick);
    grid.append(label);
  }
  chart.append(grid);

  const slotWidth = plot.w / stacks.length;
  const barWidth = Math.min(MAX_BAR_WIDTH, slotWidth * 0.7);
  const labelEvery = Math.ceil(stacks.length / MAX_X_LABELS);

  const bars = svg('g', { class: 'usage-bars' });
  const axis = svg('g', { class: 'usage-axis' });
  stacks.forEach((stack, index) => {
    const cx = plot.x + slotWidth * (index + 0.5);
    const x = cx - barWidth / 2;

    // Each segment grows from the running total; a 2px surface gap is taken
    // off its top so neighbours read apart, and the topmost one is capped.
    let running = 0;
    const segments = legend.map((entry) => [entry.slot, stack.values.get(entry.slot)]).filter(([, v]) => v > 0);
    segments.forEach(([slot, value], i) => {
      const bottom = y(running);
      running += value;
      const topY = y(running);
      const isTop = i === segments.length - 1;
      const height = Math.max(0, bottom - topY - (isTop ? 0 : SEGMENT_GAP));
      if (height <= 0) return;
      bars.append(
        isTop && height > CAP_RADIUS
          ? svg('path', { class: `usage-segment s${slot}`, d: cappedColumn(x, topY, barWidth, height) })
          : svg('rect', { class: `usage-segment s${slot}`, x, y: topY, width: barWidth, height }),
      );
    });

    // The hit target is the whole column, plot-high, not the painted pixels.
    const hit = svg('rect', {
      class: 'usage-hit',
      x: cx - slotWidth / 2,
      y: plot.y,
      width: slotWidth,
      height: plot.h,
      tabindex: '0',
    });
    const show = () => showTooltip(stack, legend, measure, granularity, cx, y(running));
    hit.addEventListener('pointerenter', show);
    hit.addEventListener('focus', show);
    hit.addEventListener('pointerleave', hideTooltip);
    hit.addEventListener('blur', hideTooltip);
    bars.append(hit);

    if (index % labelEvery === 0) {
      const label = svg('text', { x: cx, y: plot.y + plot.h + 20, 'text-anchor': 'middle' });
      label.textContent = formatPeriod(stack.period, granularity);
      axis.append(label);
    }
  });
  axis.append(
    svg('line', { class: 'usage-baseline', x1: plot.x, x2: plot.x + plot.w, y1: y(0), y2: y(0) }),
  );
  chart.append(bars, axis);
}

/** A column with 4px rounded top corners and a square base. */
function cappedColumn(x, y, w, h) {
  const r = Math.min(CAP_RADIUS, w / 2);
  return [
    `M${x},${y + h}`,
    `V${y + r}`,
    `Q${x},${y} ${x + r},${y}`,
    `H${x + w - r}`,
    `Q${x + w},${y} ${x + w},${y + r}`,
    `V${y + h}`,
    'Z',
  ].join(' ');
}

function showTooltip(stack, legend, measure, granularity, cx, topY) {
  const tip = el.tooltip;
  tip.replaceChildren();
  const heading = document.createElement('div');
  heading.className = 'usage-tooltip-period';
  heading.textContent = formatPeriod(stack.period, granularity);
  tip.append(heading);

  let total = 0;
  for (const entry of legend) {
    const value = stack.values.get(entry.slot);
    if (!value) continue;
    total += value;
    const row = document.createElement('div');
    row.className = 'usage-tooltip-row';
    const key = document.createElement('span');
    key.className = `usage-key s${entry.slot}`;
    const amount = document.createElement('strong');
    amount.textContent = measure.format(value);
    const name = document.createElement('span');
    name.className = 'usage-tooltip-name';
    name.textContent = entry.name;
    row.append(key, amount, name);
    tip.append(row);
  }
  const sum = document.createElement('div');
  sum.className = 'usage-tooltip-total';
  sum.textContent = total ? `${measure.format(total)} total` : 'nothing';
  tip.append(sum);

  // The SVG scales with its box, so a chart coordinate has to be mapped into
  // the wrapper's pixels before the tooltip can sit beside the column.
  const box = el.chart.getBoundingClientRect();
  const scale = box.width / WIDTH;
  const left = cx * scale;
  tip.hidden = false;
  const flip = left > box.width / 2;
  tip.style.left = `${flip ? left - tip.offsetWidth - 12 : left + 12}px`;
  tip.style.top = `${Math.max(0, topY * scale - 8)}px`;
}

function hideTooltip() {
  el.tooltip.hidden = true;
}

function drawLegend(legend) {
  el.legend.replaceChildren(
    ...legend.map((entry) => {
      const item = document.createElement('li');
      const swatch = document.createElement('span');
      swatch.className = `usage-swatch s${entry.slot}`;
      const name = document.createElement('span');
      name.textContent = entry.name;
      item.append(swatch, name);
      return item;
    }),
  );
}

function drawTable(series, rows, dimension) {
  el.tableDimension.textContent = dimension === 'user' ? 'User' : 'Model';
  const totals = new Map();
  for (const row of rows) {
    const id = dimensionId(row, dimension);
    const t = totals.get(id) || { cost: 0, prompt_tokens: 0, completion_tokens: 0, requests: 0 };
    t.cost += row.cost;
    t.prompt_tokens += row.prompt_tokens;
    t.completion_tokens += row.completion_tokens;
    t.requests += row.requests;
    totals.set(id, t);
  }
  el.tableBody.replaceChildren(
    ...[...totals.entries()]
      .sort((a, b) => b[1].cost - a[1].cost)
      .map(([id, t]) => {
        const tr = document.createElement('tr');
        const cells = [
          nameOf(id, dimension),
          formatMoney(t.cost),
          t.prompt_tokens.toLocaleString(),
          t.completion_tokens.toLocaleString(),
          t.requests.toLocaleString(),
        ];
        cells.forEach((text, i) => {
          const td = document.createElement('td');
          td.textContent = text;
          if (i > 0) td.className = 'numeric';
          tr.append(td);
        });
        return tr;
      }),
  );
}

/* --------------------------------------------------------------- filters */

/**
 * Fill a checkbox menu with the entities that have rows in the range, most
 * spend first, and read the ticked set back into state on every change.
 */
function fillMenu(menu, dimension, label) {
  const options = menu.querySelector('.filter-options');
  const ranked = totalsBy(state.data.rows, dimension, MEASURES.cost);
  const previous = state.selected[dimension];

  options.replaceChildren(
    ...ranked.map(([id]) => {
      const item = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = id;
      // Everything is ticked when nothing is filtered, so unticking one is
      // "everyone but them" rather than "only them".
      box.checked = !previous || previous.has(id);
      const name = document.createElement('span');
      name.textContent = nameOf(id, dimension);
      item.append(box, name);
      return item;
    }),
  );

  const summary = menu.querySelector('summary');
  const readBack = () => {
    const boxes = [...options.querySelectorAll('input')];
    const ticked = boxes.filter((b) => b.checked).map((b) => b.value);
    const all = ticked.length === boxes.length || ticked.length === 0;
    state.selected[dimension] = all ? null : new Set(ticked);
    summary.textContent = all ? `${label} · all` : `${label} · ${ticked.length} of ${boxes.length}`;
  };
  options.onchange = () => {
    readBack();
    render();
  };
  readBack();
}

async function load() {
  el.card.classList.add('is-loading');
  const response = await fetch(`/admin/api/usage?days=${el.range.value}`);
  if (!response.ok) {
    el.summary.textContent = `Could not load usage (${response.status}).`;
    el.card.classList.remove('is-loading');
    return;
  }
  state.data = await response.json();
  fillMenu(el.users, 'user', 'Users');
  fillMenu(el.models, 'model', 'Models');
  render();
  el.card.classList.remove('is-loading');
}

el.range.addEventListener('change', load);
el.stack.addEventListener('change', render);
el.measure.addEventListener('change', render);

// Only one menu is open at a time, and a click anywhere else closes it - a
// <details> has no idea it is being used as a dropdown.
for (const menu of [el.users, el.models]) {
  menu.addEventListener('toggle', () => {
    if (!menu.open) return;
    for (const other of [el.users, el.models]) if (other !== menu) other.open = false;
  });
}
document.addEventListener('click', (event) => {
  for (const menu of [el.users, el.models]) {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  }
});

load();
