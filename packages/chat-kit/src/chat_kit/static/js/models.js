/**
 * The models this deployment offers, and the settings the page opened with.
 */

export const pageSettings = JSON.parse(document.getElementById('settings-data').textContent);

const byId = new Map(pageSettings.models.map((model) => [model.id, model]));

export const modelById = (id) => byId.get(id);

/** A model's name, or "" for one that is gone or was never recorded. */
export const modelName = (id) => byId.get(id)?.name || '';

const EFFORT_NAMES = { none: 'None', xhigh: 'X-High' };

export const effortName = (effort) =>
  EFFORT_NAMES[effort] || effort.charAt(0).toUpperCase() + effort.slice(1);
