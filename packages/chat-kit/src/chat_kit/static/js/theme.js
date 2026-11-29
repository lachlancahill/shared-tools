/**
 * The theme: the system's, or one chosen here. The head script applies it on load.
 */

import { read, write } from './storage.js';

export const THEMES = [['', 'System'], ['light', 'Light'], ['dark', 'Dark']];

export const currentTheme = () => read('theme') || '';

export function setTheme(theme) {
  write('theme', theme || null);
  if (theme) document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  drawTheme();
}

/** Any theme switch on the page. */
export function drawTheme() {
  for (const button of document.querySelectorAll('[data-theme-choice]')) {
    button.setAttribute('aria-pressed', String(button.dataset.themeChoice === currentTheme()));
  }
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-theme-choice]');
  if (button) setTheme(button.dataset.themeChoice);
});
