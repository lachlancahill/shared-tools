/**
 * The transcript: chat-ui's turns and stream following (research/0027, 0075 D11, 0078),
 * plus what this page does when it has none.
 *
 * Each question and what answers it are one `.turn`. The newest is `live`, and has at
 * least the scroller's height, so scrolling to the end puts the question at the top
 * and its answer grows into reserved space.
 */

import { createTranscript } from '/chat-ui/transcript.js';
import { el } from './dom.js';

const transcript = createTranscript({ scroller: el.messages, turns: el.turns, jump: el.jump });

export const { markLive, pin, setStreaming } = transcript;

/** Where the reader is, or null while they follow the end. */
export const readingPlace = transcript.place;

/** Put the reader back there, after the same conversation was drawn again; no place is the end. */
export const returnToPlace = transcript.returnTo;

export const turnOf = (message) => message.closest('.turn');

/* A conversation with nothing in it is a line and the composer, mid-page. */
function syncEmpty() {
  const empty = !el.turns.children.length;
  el.main.classList.toggle('new', empty);
  el.input.placeholder = empty ? 'Message' : 'Reply';
}

export function clearTurns() {
  transcript.clear();
  syncEmpty();
}

/** A turn holding `message`: { after, live } as chat-ui's. */
export function addTurn(message, options) {
  const turn = transcript.addTurn(message, options);
  syncEmpty();
  return turn;
}

/** Put an answer under what it answers: `turn`, or the last. */
export function addAnswer(answer, turn) {
  transcript.addAnswer(answer, turn);
  syncEmpty();
}
