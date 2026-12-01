/**
 * The bar on every page (shared-tools 0017): the theme, the current tab in view, and the
 * tabs a page draws itself (0019) or returns to (0021).
 *
 * The bar is drawn on the server (chat_kit/nav.py); this only does what needs the
 * browser. It runs the same on a page of the kit's, a Dash page and an app's own page.
 *
 * The theme: the choice ("", "light", "dark") is remembered in this browser, and the
 * theme it *shows*, the system's worked out here when the choice is System, is kept in a
 * cookie, so a page drawn on the server (`nav.chosen_theme`) draws what the browser shows
 * (0019 D2). When what shows is not what the page was drawn in (a choice, the system
 * turning dark, a first visit, a choice made before the cookie existed), the cookie is
 * rewritten and `kit-theme` is sent on the document; a page drawn in the old theme hears
 * it and redraws (the clinic app reloads).
 */

import { address, beforeLeaving, rememberedTab, rememberTab, restorePage, savePage } from './page-state.js';

const KEY = 'theme';
const YEAR = 60 * 60 * 24 * 365;

export const THEMES = [['', 'System'], ['light', 'Light'], ['dark', 'Dark']];

export function currentTheme() {
  // Storage can throw (a private window, blocked site data).
  try {
    return localStorage.getItem(KEY) || '';
  } catch {
    return '';
  }
}

const systemDark = matchMedia('(prefers-color-scheme: dark)');
// An app's fixed theme (data-fixed-theme) is the app's: the server reads it without the
// cookie, and the bar's stylesheet applies it.
const fixed = Boolean(document.querySelector('[data-fixed-theme]'));

function cookieTheme() {
  return document.cookie.match(/(?:^|;\s*)theme=([^;]*)/)?.[1] ?? '';
}

// What the server drew this page in: the cookie it was sent.
let drawn = cookieTheme();

/**
 * Show the theme: on <html> (the stored choice, or the system's on System, so a page with
 * no media query of its own matches the bar), and in the cookie, telling the page when it
 * was drawn in another.
 */
function show() {
  if (fixed) return;
  const showing = currentTheme() || (systemDark.matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = showing;
  if (showing === drawn) return;
  document.cookie = `${KEY}=${showing}; path=/; max-age=${YEAR}; samesite=lax`;
  // A browser refusing the cookie leaves the server drawing what it drew: no event, or a
  // page that reloads to redraw would reload forever.
  if (cookieTheme() !== showing) return;
  drawn = showing;
  document.dispatchEvent(new CustomEvent('kit-theme', { detail: showing }));
}

export function setTheme(theme) {
  try {
    if (theme) localStorage.setItem(KEY, theme);
    else localStorage.removeItem(KEY);
  } catch {
    // Remembering is a convenience; the page works without it.
  }
  show();
  drawTheme();
}

/** Mark the chosen theme on every theme switch on the page (the bar's, Settings'). */
export function drawTheme() {
  for (const button of document.querySelectorAll('[data-theme-choice]')) {
    button.setAttribute('aria-pressed', String(button.dataset.themeChoice === currentTheme()));
  }
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-theme-choice]');
  if (button) setTheme(button.dataset.themeChoice);
});

// A page that is not the kit's has no head script to apply the stored choice: this is it.
show();
drawTheme();
// System follows the system as it changes (an iPhone turning dark at sunset).
systemDark.addEventListener('change', show);

// --- The tabs ---------------------------------------------------------------------

const tabs = new Map([...document.querySelectorAll('.kit-nav-tabs a')].map((link) => [
  link, link.getAttribute('href'),
]));
let current = document.querySelector('.kit-nav-tabs [aria-current="page"]');

function writeLinks() {
  for (const [link, root] of tabs) {
    const saved = rememberedTab(root);
    // Only restore addresses on this origin, leaving external links as drawn.
    link.setAttribute('href', link !== current && saved?.startsWith('/') && !/^\/[/\\]/.test(saved)
      ? saved : root);
  }
}

function rememberCurrent() {
  markedAt.set(location.pathname, current);
  if (current) rememberTab(tabs.get(current), address());
}

function mark(link) {
  current?.removeAttribute('aria-current');
  current = link;
  current?.setAttribute('aria-current', 'page');
  writeLinks();
}

// A page that draws some of the bar's paths itself (the clinic app's dashboards: every
// workspace is a panel of one Dash page) claims a tab's click: it hears `kit-navigate`
// (cancelable, `detail.href`), shows that path without a load, and cancels the event.
// The bar then moves its mark. Unclaimed, a tab is a link like any other, and a new tab,
// a bookmark or a reload still loads the address (0019 D1).
const markedAt = new Map([[location.pathname, current]]);

document.addEventListener('click', (event) => {
  const link = event.target.closest('.kit-nav-tabs a');
  if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  rememberCurrent();
  const target = new URL(link.href);
  const claim = new CustomEvent('kit-navigate', { detail: { href: target.href }, cancelable: true });
  if (document.dispatchEvent(claim)) return;
  event.preventDefault();
  markedAt.set(target.pathname, link);
  rememberTab(tabs.get(link), target.pathname + target.search + target.hash);
  mark(link);
});

// Back and forward between claimed paths: the page hears popstate too and shows the path;
// the bar marks the tab it marked there.
window.addEventListener('popstate', () => {
  if (markedAt.has(location.pathname)) {
    mark(markedAt.get(location.pathname));
    rememberCurrent();
  }
});

// The chat draws its transcript asynchronously and changes conversations in
// place, so it uses these same snapshots once the right conversation is drawn.
const managed = document.body.hasAttribute('data-kit-state-managed');
let shown = false;
beforeLeaving(() => {
  rememberCurrent();
  if (!managed && shown) savePage(address());
});
window.addEventListener('pageshow', (event) => {
  rememberCurrent();
  writeLinks();
  if (!managed && !event.persisted) restorePage(address());
  shown = true;
});
writeLinks();

// On a phone the tabs scroll sideways; open them with the current one in view.
if (current) {
  const tabs = current.parentElement;
  tabs.scrollLeft = current.offsetLeft - tabs.offsetLeft - (tabs.clientWidth - current.offsetWidth) / 2;
}
