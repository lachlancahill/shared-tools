/**
 * Menus: native popovers, with the keyboard a menu should have (research/0075, D6).
 *
 * `popover` brings light dismiss, Escape and the top layer, and CSS anchors place
 * them. What it does not bring is here: arrows, Home and End, type-ahead, focus on
 * the first item, and `aria-expanded` on whatever opened it. Most menus are in the
 * page; `#item-menu` is filled when it opens, for whichever row or answer asked.
 */

import { icon } from './icons.js';

const itemMenu = document.getElementById('item-menu');
// What opened each popover, so it can be marked and the menu placed beside it.
const openers = new Map();

function setOpener(popover, opener) {
  const before = openers.get(popover);
  if (before) {
    before.setAttribute('aria-expanded', 'false');
    before.style.anchorName = '';
  }
  if (opener) {
    openers.set(popover, opener);
    opener.setAttribute('aria-expanded', 'true');
    // The one anchor a dynamic menu is placed by; static ones have their own.
    if (popover === itemMenu || popover.id === 'source-card') opener.style.anchorName = '--opener';
  } else {
    openers.delete(popover);
  }
}

const focusable = (menu) =>
  [...menu.querySelectorAll('button, a, input')].filter((item) => !item.disabled && item.offsetParent);

function moveFocus(menu, event) {
  const items = focusable(menu);
  const at = items.indexOf(document.activeElement);
  const inSegments = document.activeElement.closest('.segments');
  const step = {
    ArrowDown: 1,
    ArrowUp: -1,
    ArrowRight: inSegments ? 1 : 0,
    ArrowLeft: inSegments ? -1 : 0,
  }[event.key];
  let next = null;
  if (step) next = items[(at + step + items.length) % items.length];
  else if (event.key === 'Home') next = items[0];
  else if (event.key === 'End') next = items.at(-1);
  else if (event.key.length === 1 && /\S/.test(event.key) && !event.metaKey && !event.ctrlKey) {
    const starts = (item) => item.textContent.trim().toLowerCase().startsWith(event.key.toLowerCase());
    next = [...items.slice(at + 1), ...items].find(starts);
  }
  if (!next) return;
  event.preventDefault();
  next.focus();
}

for (const menu of document.querySelectorAll('.menu')) {
  menu.addEventListener('toggle', (event) => {
    if (event.newState === 'open') {
      const opener = document.querySelector(`[popovertarget="${menu.id}"]`);
      if (opener) setOpener(menu, opener);
      focusable(menu)[0]?.focus({ preventScroll: true });
    } else {
      setOpener(menu, null);
    }
  });
  if (menu.getAttribute('role') === 'menu') menu.addEventListener('keydown', (event) => moveFocus(menu, event));
}

/** Whether a menu or a dialog is open, so Escape has something to close. */
export function anythingOpen() {
  return Boolean(document.querySelector(':popover-open, dialog[open]'));
}

/**
 * Make `button` open `popover`, filled by `fill` each time it opens.
 *
 * The button is a native invoker, so a second press closes it again; the listener
 * only fills it first, and lets go of another button's if that is the one open. A
 * press whose default another listener prevented opens nothing.
 */
export function attachPopover(button, popover, fill) {
  button.popoverTargetElement = popover;
  button.setAttribute('aria-expanded', 'false');
  button.addEventListener('click', (event) => {
    if (event.defaultPrevented) return;
    const open = popover.matches(':popover-open');
    if (open && openers.get(popover) === button) return;
    if (open) popover.hidePopover();
    fill();
    setOpener(popover, button);
  });
}

/** A menu of [{ icon, label, hint, danger, run }], asked for each time it opens. */
export function attachMenu(button, label, items) {
  button.setAttribute('aria-haspopup', 'menu');
  attachPopover(button, itemMenu, () => {
    itemMenu.setAttribute('aria-label', label);
    itemMenu.replaceChildren(...items().map(menuItem));
  });
}

function menuItem({ icon: name, label, hint, danger, run }) {
  const item = document.createElement(run ? 'button' : 'div');
  item.className = 'menu-item';
  item.classList.toggle('danger', Boolean(danger));
  if (run) {
    item.type = 'button';
    item.setAttribute('role', 'menuitem');
    item.addEventListener('click', () => {
      itemMenu.hidePopover();
      run();
    });
  }
  const text = document.createElement('span');
  text.className = 'menu-text';
  text.textContent = label;
  if (hint) {
    const small = document.createElement('small');
    small.textContent = hint;
    text.append(small);
  }
  if (name) item.append(icon(name));
  item.append(text);
  return item;
}
