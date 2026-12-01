/**
 * Page snapshots for the bar (0021). Native controls and folds need no setup;
 * a page that owns its controls in JavaScript keeps that state in its URL.
 */

import { persistResumableFields, restoreResumableFields } from '/chat-ui/vendor/session-resume.min.js';

const scope = document.querySelector('.kit-nav')?.dataset.kitStateScope || '';
const prefix = `kit-state:${scope}:`;
const FORGET = '[data-kit-forget]';
const FIELD = 'input, select, textarea';
const SKIP_TYPES = new Set(['password', 'file', 'hidden', 'button', 'submit', 'reset', 'image']);

export const address = () => location.pathname + location.search + location.hash;

// Accessing the storage object itself can throw. A blocked or full store must
// not stop navigation or make a control unusable.
function store(area) {
  return {
    getItem(key) {
      try {
        return window[area].getItem(key);
      } catch {
        return null;
      }
    },
    setItem(key, value) {
      try {
        window[area].setItem(key, value);
      } catch {
        // Remembering state is a convenience.
      }
    },
    removeItem(key) {
      try {
        window[area].removeItem(key);
      } catch {
        // Remembering state is a convenience.
      }
    },
  };
}

const session = store('sessionStorage');
const local = store('localStorage');

export function rememberTab(root, href) {
  session.setItem(`${prefix}tab:${root}`, href);
}

export function rememberedTab(root) {
  return session.getItem(`${prefix}tab:${root}`);
}

// Ids are best; for ordinary unlabelled controls, use their form/container,
// name and type, disambiguating repeats in document order. Never assign new
// DOM ids that an app's styles or scripts could see.
function keyed(elements, describe) {
  const counts = new Map();
  return new Map([...elements].map((element) => {
    const key = element.id ? `id:${element.id}` : describe(element);
    const count = counts.get(key) || 0;
    counts.set(key, count + 1);
    return [JSON.stringify([key, count]), element];
  }));
}

function container(element) {
  const parent = element.parentElement?.closest('[id], [data-message-id]');
  return parent?.id || parent?.dataset.messageId || '';
}

const submitted = new WeakSet();
document.addEventListener('submit', (event) => {
  // An ordinary submission replaces the document and completes that form, not
  // the other drafts on the page. AJAX and dialog forms keep their own values.
  if (!event.defaultPrevented && event.target.method !== 'dialog') submitted.add(event.target);
});

// A control that saves itself is the server's state, not the page's: restoring it
// and firing its change would write an old value over whatever someone else changed
// since (0021 D2). Seen here through htmx; a control saved by plain JavaScript is
// marked data-kit-forget by its app.
const WRITES = ['hx-post', 'hx-put', 'hx-patch', 'hx-delete'].flatMap((name) => [name, `data-${name}`]);
const WRITER = WRITES.map((name) => `[${name}]`).join(', ');
const LIVE_TRIGGER = /\b(change|input|keyup)\b/;

function savesItself(field) {
  // On a field, htmx's default trigger is change.
  if (WRITES.some((name) => field.hasAttribute(name))) return true;
  const writer = field.parentElement?.closest(WRITER);
  const trigger = writer?.getAttribute('hx-trigger') ?? writer?.getAttribute('data-hx-trigger') ?? '';
  return LIVE_TRIGGER.test(trigger);
}

function fieldGroups(elements) {
  const fields = [...elements].filter(
    (field) => !SKIP_TYPES.has(field.type) && !field.closest(FORGET) && !savesItself(field),
  );
  const keyedFields = keyed(fields, (field) => JSON.stringify([
    container(field), field.form?.getAttribute('action'), field.name, field.type,
    field.type === 'checkbox' || field.type === 'radio' ? field.value : null,
  ]));
  const controls = new Map();
  const drafts = new Map();
  for (const [key, field] of keyedFields) {
    (field instanceof HTMLTextAreaElement ? drafts : controls).set(key, field);
  }
  return [
    [controls, session, `${prefix}fields:`],
    [drafts, local, `${prefix}drafts:`],
  ];
}

export function saveFields(href, elements) {
  for (const [fieldsByKey, storage, keyPrefix] of fieldGroups(elements)) {
    if (!fieldsByKey.size) continue;
    const keys = new Map([...fieldsByKey].map(([key, field]) => [field, key]));
    persistResumableFields(href, {
      snapshot: true, storage, keyPrefix, fields: [...keys.keys()],
      fieldKey: (field) => submitted.has(field.form) ? '' : keys.get(field),
    });
  }
}

export function restoreFields(href, elements) {
  for (const [fieldsByKey, storage, keyPrefix] of fieldGroups(elements)) {
    if (!fieldsByKey.size) continue;
    const restored = restoreResumableFields(href, { snapshot: true, storage, keyPrefix, fieldsByKey });
    // Apply all values first, then let ordinary controls sync any dependent UI.
    for (const field of restored || []) {
      field.dispatchEvent(new Event('input', { bubbles: true }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }
}

const pageFields = () => [...document.querySelectorAll(FIELD)].filter((field) => !field.hasAttribute('data-kit-field-managed'));
const folds = () => keyed(
  [...document.querySelectorAll('details')].filter((fold) => !fold.closest(FORGET)),
  (fold) => `fold:${container(fold)}`,
);

// Track only containers that have scrolled. Remember a DOM path for an
// unnamed container; explicit ids keep their identity if the markup changes.
const scrollers = new Set();
document.addEventListener('scroll', (event) => {
  const node = event.target;
  if (node instanceof Element && !node.closest(`${FORGET}, .kit-nav, [data-kit-scroll-managed]`)) {
    scrollers.add(node);
  }
}, { capture: true, passive: true });

function scrollPath(node) {
  const path = [];
  while (!node.id && node !== document.body) {
    path.unshift([...node.parentElement.children].indexOf(node));
    node = node.parentElement;
  }
  return [node.id, ...path];
}

function scrollNode([id, ...path]) {
  return path.reduce(
    (node, index) => node?.children[index],
    id ? document.getElementById(id) : document.body,
  );
}

export function savePage(href, readingPlace) {
  saveFields(href, pageFields());
  const scroll = [];
  for (const node of scrollers) {
    if (!node.isConnected) scrollers.delete(node);
    else if (node.scrollLeft || node.scrollTop) scroll.push([scrollPath(node), node.scrollLeft, node.scrollTop]);
  }
  session.setItem(`${prefix}page:${href}`, JSON.stringify({
    folds: [...folds()].map(([key, fold]) => [key, fold.open]),
    window: [window.scrollX, window.scrollY],
    scroll,
    readingPlace,
  }));
}

/** Restore a snapshot over the freshly drawn page. Return the chat's own reading anchor. */
export function restorePage(href) {
  restoreFields(href, pageFields());
  const raw = session.getItem(`${prefix}page:${href}`);
  if (!raw) return null;
  let saved;
  try {
    saved = JSON.parse(raw);
  } catch {
    return null;
  }
  const current = folds();
  for (const [key, open] of saved.folds) {
    const fold = current.get(key);
    if (fold) fold.open = open;
  }
  for (const [path, left, top] of saved.scroll) {
    const node = scrollNode(path);
    if (!node || node.closest(`${FORGET}, [data-kit-scroll-managed]`)) continue;
    scrollers.add(node);
    node.scrollTo({ left, top, behavior: 'instant' });
  }
  window.scrollTo({ left: saved.window[0], top: saved.window[1], behavior: 'instant' });
  return saved.readingPlace ?? null;
}

/** Mobile browsers can freeze a hidden page without firing pagehide. */
export function beforeLeaving(save) {
  window.addEventListener('pagehide', save);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') save();
  });
}
