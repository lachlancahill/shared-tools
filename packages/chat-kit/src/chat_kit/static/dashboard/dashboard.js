/**
 * What every dashboard page runs before the model's own script (research/0060).
 *
 * Three jobs, each of which the model would otherwise write into every page:
 *
 * - `window.DATA`: the dashboard's JSON file, which the app embedded in the page
 *   as a data block. The page cannot fetch it - it can fetch nothing.
 * - Plotly is themed: every `Plotly.newPlot` and `Plotly.react` gets the app's
 *   colours, font and transparent backgrounds as a *template*, so anything the
 *   model sets in its own layout still wins, and the responsive config, so a
 *   chart follows the width of a phone. Read from the stylesheet's tokens, so
 *   light and dark come from one place.
 * - The frame is told the page's height, so the card in the timeline grows to
 *   fit the dashboard rather than scrolling inside a fixed box.
 *
 * A plain script, not a module: it has to have run before the model's inline
 * scripts, and those are not modules either.
 */
(() => {
  window.DATA = JSON.parse(document.getElementById('dashboard-data').textContent);

  const token = (name) =>
    getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  const axis = {
    gridcolor: token('--grid'),
    linecolor: token('--border'),
    zerolinecolor: token('--border'),
    automargin: true,
  };
  const template = {
    layout: {
      paper_bgcolor: 'rgba(0,0,0,0)',
      plot_bgcolor: 'rgba(0,0,0,0)',
      font: { family: token('--font'), color: token('--text'), size: 13 },
      colorway: [1, 2, 3, 4, 5, 6, 7].map((n) => token(`--series-${n}`)),
      xaxis: axis,
      yaxis: axis,
      hoverlabel: { font: { family: token('--font') } },
      legend: { orientation: 'h' },
      margin: { t: 48, r: 16, b: 48, l: 16 },
    },
  };

  // Both call shapes Plotly accepts - (target, data, layout, config) and
  // (target, figure) - are put into the second, which is the one that keeps
  // animation frames.
  for (const method of ['newPlot', 'react']) {
    const original = Plotly[method];
    Plotly[method] = (target, data, layout, config) => {
      const figure = Array.isArray(data) ? { data, layout, config } : { ...data };
      figure.layout = { template, ...figure.layout };
      figure.config = { responsive: true, displaylogo: false, ...figure.config };
      return original(target, figure);
    };
  }

  // Only inside a frame, and only a number: the parent checks which frame sent
  // it and clamps it, so nothing the model writes can do more than resize its
  // own card. Started once the body exists - this script runs in the <head>.
  if (window.parent !== window) {
    const report = () =>
      window.parent.postMessage(
        { dashboardHeight: Math.ceil(document.body.getBoundingClientRect().height) },
        '*',
      );
    document.addEventListener('DOMContentLoaded', () => {
      new ResizeObserver(report).observe(document.body);
    });
  }
})();
