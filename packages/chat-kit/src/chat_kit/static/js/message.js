/**
 * One message as DOM: chat-ui's messages (research/0078), with this app's parts.
 *
 * The package draws the timeline - reasoning, prose and tool calls in the order they
 * happened - and settles, follows and marks it. What is this app's: a question's
 * attachments and its edit, the cards a turn makes (files, pictures, dashboards), the
 * citation check, and two older stored shapes that still exist in the database: a
 * message with no segments draws its `content` as one block, which is exactly what
 * it was; one with segments but no reasoning among them draws its `thinking` first,
 * where it used to be.
 */

import { createMessages } from '/chat-ui/messages.js';
import {
  addDashboardCard,
  addFileCard,
  addImageCard,
  attachmentCard,
  FILE_BLOCK,
  imageUrl,
  unescapeAttribute,
} from './cards.js';
import { citationMarks, showCitationCheck } from './citations.js';
import { pageSettings } from './models.js';
import { state } from './state.js';
import { TOOLS, toolDetail } from './tools.js';

// The app's own page module (AppConfig.page_module, shared-tools 0016), if it has one.
// Its `segments` draw the app's own segment types: a chart, an email to copy. Loaded
// before anything is drawn, because a stored answer may hold one. Its `newChat` draws
// on a new chat (app.js, shared-tools 0018).
export const app = pageSettings.page_module ? await import(pageSettings.page_module) : {};

// A card is drawn for the conversation on screen: stored, followed or streamed, a
// message is only ever drawn into the conversation `state` names.
const ui = createMessages({
  tools: TOOLS,
  detail: toolDetail,
  breaks: true,
  // People write markdown here: fenced code, lists (research/0075).
  markdownQuestions: true,
  // A citation's mark goes after it; nothing is wrapped.
  makeMark: (mark) => ({ around: null, after: citationMarks(mark.citation) }),
  segments: {
    file: (message, segment) => addFileCard(message, segment, state.conversationId),
    image: (message, segment) => addImageCard(message, segment, state.conversationId),
    dashboard: (message, segment) => addDashboardCard(message, segment, state.conversationId),
    // Under the answer rather than in its timeline.
    citation_check: showCitationCheck,
    ...app.segments,
  },
});

export const {
  appendText,
  appendThinking,
  closeThinking,
  answerText,
  markStopped,
  addTool: addToolStep,
  finishTool: finishToolStep,
} = ui;
export const createLiveAnswer = ui.liveAnswer;
export const updateLiveAnswer = ui.updateLive;
/** A card a live turn's tool has just made, drawn as its stored segment will be. */
export const addSegment = ui.addOwn;

/* ----------------------------------------------------------------- questions */

/**
 * A user's turn: its files as chips, then the words.
 *
 * `images` are the stored pictures of this turn, in the order they were attached.
 * A picture's `<file>` block has no text, so the image is drawn instead. Matched
 * by the filename the server recorded, consumed in order, so two uploads with the
 * same name still land on their own cards.
 */
export function createQuestion({ content = '', images = [], conversationId = '' }) {
  const pending = [...images];
  const typed = [];
  const attachments = [];
  let cursor = 0;
  FILE_BLOCK.lastIndex = 0;
  for (let match = FILE_BLOCK.exec(content); match; match = FILE_BLOCK.exec(content)) {
    typed.push(content.slice(cursor, match.index).trim());
    const name = unescapeAttribute(match[1]);
    const index = pending.findIndex((image) => image.file_name === name);
    const image = index === -1 ? null : pending.splice(index, 1)[0];
    attachments.push({
      name,
      note: unescapeAttribute(match[2]),
      text: match[3],
      imageUrl: image ? imageUrl(conversationId, image.name) : '',
    });
    cursor = match.index + match[0].length;
  }
  typed.push(content.slice(cursor).trim());

  // The words the user typed, without the attachments: what Edit starts from. The
  // server puts the attachments back (attachments.with_attachments_of).
  const words = typed.filter(Boolean).join('\n\n');
  const message = ui.question(words);
  // Every word of it, for the addresses the user gave (sources.js).
  message._asked = `${content}\n${words}`;
  message._files = document.createElement('div');
  message._files.className = 'message-files';
  message._timeline.before(message._files);
  for (const attachment of attachments) addAttachment(message, attachment);
  return message;
}

export function addAttachment(message, attachment) {
  message._files.append(attachmentCard(attachment));
}

/** Put `text` in a question, leaving its attachments where they are. */
export function setQuestionText(message, text) {
  ui.setQuestion(message, text);
  message._asked += `\n${text}`;
  message._addresses = null;
}

/* ------------------------------------------------------------------- answers */

/** A stored answer. */
export function createAnswer({ content = '', thinking = '', segments = [] }) {
  const drawn = segments.length ? segments : [{ type: 'text', text: content }];
  // Reasoning the segments do not account for: streamed before they existed, so all
  // that is known is that it came at some point during the turn.
  const reasoned = segments.some((segment) => segment.type === 'thinking');
  const message = ui.answer(thinking && !reasoned ? [{ type: 'thinking', text: thinking }, ...drawn] : drawn);
  // What citation offsets are counted in.
  message._content = content;
  markCitations(message);
  return message;
}

/** The answer is not being written any more: draw it as it will be stored. */
export function settle(message) {
  ui.settle(message);
  // Last, because each draws over a block: the marks go into the final one.
  markCitations(message);
}

/**
 * Show each checked citation's marks where the answer makes it. The server gives each
 * citation's `end` in UTF-16 units of the stored `content` (legal.py); a live answer
 * has no `content` yet, and its blocks joined are what it will be stored as.
 */
export function markCitations(message) {
  const citations = message._citations;
  if (!citations) return;
  const content = message._content ?? ui.answerText(message);
  ui.mark(message, content, citations.map((citation) => ({ end: citation.end, citation })));
}

/** Say that the code environment is starting, on the step waiting for it. */
export function markStepStarting(message) {
  // The sandbox scales to zero and its image is heavy, so the first code call in a
  // conversation can wait a long time with nothing else arriving. Without this the
  // line simply sits there, which reads as a hang rather than as work.
  ui.noteRunning(message, 'starting the environment…');
}

/** Say in the turn what went wrong, and offer to try again. A toast vanished (A4). */
export function showTurnError(message, text, retry) {
  ui.showError(message, text, retry && { label: 'Try again', run: retry });
}
