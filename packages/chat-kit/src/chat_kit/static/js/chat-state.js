/**
 * The chat page changes address without a load. Use the bar's snapshots for
 * each conversation, but wait for the transcript before restoring a reading place.
 */

import { el } from './dom.js';
import { beforeLeaving, restoreFields, restorePage, saveFields, savePage } from './page-state.js';
import { readingPlace, returnToPlace } from './transcript.js';

let active = '';
let drawn = false;
const composer = [el.input];
const draftKey = () => `composer:${active}`;

export function saveChatDraft() {
  if (active) saveFields(draftKey(), composer);
}

function save() {
  saveChatDraft();
  if (drawn) savePage(active, readingPlace());
}

/** Switch drafts right away, so typing can start while the request is on its way. */
export function openChatState(href) {
  if (href === active) return false;
  save();
  active = href;
  drawn = false;
  el.input.value = '';
  restoreFields(draftKey(), composer);
  el.input.dispatchEvent(new Event('input'));
  return true;
}

/** Restore after the server's settings and transcript are in the DOM. */
export function drawChatState() {
  if (drawn) return false;
  drawn = true;
  returnToPlace(restorePage(active));
  return true;
}

/** A first send gives the page an id; the composer is still the one on screen. */
export function nameChatState(href) {
  active = href;
}

el.input.addEventListener('input', (event) => {
  if (event.isTrusted && !el.input.value) saveChatDraft();
});
beforeLeaving(save);
