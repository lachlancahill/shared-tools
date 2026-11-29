/**
 * The bar on every page (shared-tools 0017): the theme, and the current tab in view.
 *
 * The bar is drawn on the server (chat_kit/nav.py); this only does what needs the
 * browser. A module with no imports, so it runs the same on a page of the kit's, a Dash
 * page and an app's own page, and the chat page's import of it is the same instance.
 *
 * A theme choice is remembered in this browser, as before, and also in a cookie, so a
 * page drawn on the server can draw in it (`nav.chosen_theme`). A page that drew in the
 * old theme hears `kit-theme` on the document and redraws (the clinic app reloads).
 */

const KEY = 'theme';

export const THEMES = [['', 'System'], ['light', 'Light'], ['dark', 'Dark']];

export function currentTheme() {
  // Storage can throw (a private window, blocked site data).
  try {
    return localStorage.getItem(KEY) || '';
  } catch {
    return '';
  }
}

export function setTheme(theme) {
  try {
    if (theme) localStorage.setItem(KEY, theme);
    else localStorage.removeItem(KEY);
  } catch {
    // Remembering is a convenience; the page works without it.
  }
  const age = theme ? 60 * 60 * 24 * 365 : 0;
  document.cookie = `${KEY}=${theme}; path=/; max-age=${age}; samesite=lax`;
  applyTheme(theme);
  drawTheme();
  document.dispatchEvent(new CustomEvent('kit-theme', { detail: theme }));
}

function applyTheme(theme) {
  if (theme) document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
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

// A page that is not the kit's has no head script to apply the stored choice; a fixed
// theme (data-fixed-theme) is the app's, and the bar's stylesheet applies it.
if (!document.querySelector('[data-fixed-theme]')) applyTheme(currentTheme());
drawTheme();

// On a phone the tabs scroll sideways; open them with the current one in view.
const current = document.querySelector('.kit-nav-tabs [aria-current="page"]');
if (current) {
  const tabs = current.parentElement;
  tabs.scrollLeft = current.offsetLeft - tabs.offsetLeft - (tabs.clientWidth - current.offsetWidth) / 2;
}
