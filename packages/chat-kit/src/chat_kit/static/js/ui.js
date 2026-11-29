/**
 * Small pieces of interface the chat modules share.
 */

import { el } from './dom.js';
import { state } from './state.js';

/* For what is not about a turn. `tone` is "error" for something that went wrong
   and "info" for a plain notice - a recovery that worked. One red box for both
   made every notice read as a failure. */
export function showToast(message, tone = 'error') {
  el.toast.textContent = message;
  el.toast.dataset.tone = tone;
  el.toast.hidden = false;
  // A second toast restarts the clock; the first one's timer would otherwise
  // hide it a moment after it appeared.
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => { el.toast.hidden = true; }, 4000);
}

/** Tell a screen reader that something has happened. Never the stream itself. */
export function say(text) {
  el.status.textContent = text;
}

/**
 * Ask for a name with a text box in the sidebar, where the thing being named is.
 *
 * In place of `prompt()`, which blocks the page, cannot be styled, and on a
 * phone covers the very list it is asking about (research/0054). The box goes
 * after `after`, standing in for `hide` while it is open, if given. Enter or
 * leaving the box keeps what was typed; Escape abandons it. Resolves with the
 * trimmed name, or null when there is nothing to do - abandoned, emptied, or
 * unchanged from `value`.
 */
export function askForName({ after, hide = null, value = '', label, maxLength }) {
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.className = 'inline-name';
    input.value = value;
    input.maxLength = maxLength;
    input.placeholder = label;
    input.setAttribute('aria-label', label);

    // Removing a focused box can fire its blur, so the first ending wins.
    let settled = false;
    const finish = (keep) => {
      if (settled) return;
      settled = true;
      const name = input.value.trim();
      input.remove();
      if (hide) hide.hidden = false;
      resolve(keep && name && name !== value ? name : null);
    };
    input.addEventListener('keydown', (event) => {
      if (event.isComposing) return;
      if (event.key === 'Enter') {
        event.preventDefault();
        finish(true);
      } else if (event.key === 'Escape') {
        // Not also the document's Escape, which would close the mobile drawer.
        event.stopPropagation();
        finish(false);
      }
    });
    input.addEventListener('blur', () => finish(true));

    if (hide) hide.hidden = true;
    after.after(input);
    input.focus();
    input.select();
  });
}
