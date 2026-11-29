/**
 * The frame around a conversation: the sidebar's edge, hiding it, and the drawer it
 * is on a narrow screen (research/0075, D7).
 */

import { el } from './dom.js';
import { makeSplitter } from './splitter.js';
import { NARROW_SCREEN } from './state.js';
import { write } from './storage.js';

const root = document.documentElement;
// Longer than the slide, so the transition is never left on for a drag.
const GLIDE_MS = 280;

const isHidden = () => root.dataset.sidebar === 'hidden';

function setHidden(hidden) {
  if (hidden) root.dataset.sidebar = 'hidden';
  else delete root.dataset.sidebar;
  write('sidebar-hidden', hidden ? 'yes' : null);
}

export function closeDrawer() {
  el.layout.classList.remove('drawer-open');
}

export const drawerOpen = () => el.layout.classList.contains('drawer-open');

export function toggleSidebar() {
  if (NARROW_SCREEN.matches) {
    el.layout.classList.toggle('drawer-open');
    return;
  }
  el.layout.classList.add('gliding');
  setHidden(!isHidden());
  setTimeout(() => el.layout.classList.remove('gliding'), GLIDE_MS);
}

makeSplitter(el.sidebarSplitter, {
  property: '--sidebar-width',
  storageKey: 'sidebar-width',
  min: 200,
  max: 440,
  initial: 264,
  sign: 1,
  collapse: { isHidden, set: setHidden },
});

for (const button of document.querySelectorAll('[data-toggle-sidebar]')) {
  button.addEventListener('click', toggleSidebar);
}
el.veil.addEventListener('click', closeDrawer);

// Shift turns every row's "…" into a trash can.
const syncShift = (event) =>
  el.sidebarPanel.classList.toggle('shift-held', event.type !== 'blur' && Boolean(event.shiftKey));
for (const type of ['keydown', 'keyup', 'blur']) window.addEventListener(type, syncShift);
