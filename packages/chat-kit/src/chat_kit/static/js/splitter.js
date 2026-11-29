/**
 * A draggable edge (research/0075, D7): the sidebar's and the right panel's.
 *
 * Smooth because a drag does almost nothing: moves are coalesced into one frame
 * that writes one CSS variable, with the pointer captured and no transition. The
 * keyboard follows the ARIA window-splitter pattern. The width is kept in this
 * browser, and the head script applies it before the page is drawn.
 */

import { read, write } from './storage.js';

/**
 * `sign` is 1 for an edge that widens its pane rightwards, -1 leftwards. `collapse`
 * is given for a pane that can be hidden: { isHidden, set }. Dragging well past
 * the minimum hides it, and dragging back shows it.
 */
export function makeSplitter(grip, { property, storageKey, min, max, initial, sign, collapse = null }) {
  const root = document.documentElement;
  const stored = Number(read(storageKey));
  let width = clamp(stored || initial);
  let frame = 0;

  function clamp(value) {
    return Math.round(Math.min(max, Math.max(min, value)));
  }

  function set(value) {
    width = clamp(value);
    frame ||= requestAnimationFrame(apply);
  }

  function apply() {
    frame = 0;
    root.style.setProperty(property, `${width}px`);
    grip.setAttribute('aria-valuenow', String(width));
  }

  grip.setAttribute('aria-valuemin', String(min));
  grip.setAttribute('aria-valuemax', String(max));
  apply();

  grip.addEventListener('pointerdown', (event) => {
    if (event.button) return;
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    const startX = event.clientX;
    const startWidth = width;
    root.classList.add('resizing');
    grip.classList.add('dragging');

    const move = (moved) => {
      const wanted = startWidth + sign * (moved.clientX - startX);
      if (collapse) {
        const hide = wanted < min * 0.6;
        if (hide !== collapse.isHidden()) collapse.set(hide);
      }
      set(wanted);
    };
    grip.addEventListener('pointermove', move);
    grip.addEventListener('lostpointercapture', () => {
      grip.removeEventListener('pointermove', move);
      root.classList.remove('resizing');
      grip.classList.remove('dragging');
      write(storageKey, width);
    }, { once: true });
  });

  grip.addEventListener('dblclick', () => {
    set(initial);
    write(storageKey, width);
  });

  grip.addEventListener('keydown', (event) => {
    const step = (event.shiftKey ? 32 : 8) * sign;
    if (event.key === 'ArrowLeft') set(width - step);
    else if (event.key === 'ArrowRight') set(width + step);
    else if (event.key === 'Home') set(min);
    else if (event.key === 'End') set(max);
    else if (event.key === 'Enter' && collapse) collapse.set(!collapse.isHidden());
    else return;
    event.preventDefault();
    write(storageKey, width);
  });
}
