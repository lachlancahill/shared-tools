/**
 * One message as DOM: the same for a stored, a live and a followed one.
 *
 * An answer's body is a *timeline*: reasoning, prose and tool calls in the order they
 * happened. Stored, that is a list of segments:
 *
 *   { type: 'text' | 'thinking', text, seconds? }
 *   { type: 'tool', name, arguments, characters?, preview?, seconds?, failed? }
 *
 * A tool segment with no `characters` has no result yet. Any other type is the app's
 * own (a file it made, say), drawn by the function it gives for that type.
 *
 * An app's segment may carry a `ref` ("chart:1"), which the answer places: where its
 * words say `[chart:1]`, the drawn card goes (shared-tools 0016). A tool answers before
 * a word of the answer is written, so without this every card would sit above the prose
 * that discusses it. A card never referenced stays where it was made; a reference to no
 * card draws nothing. The model writes only the reference, never the card.
 */

import { createActivity } from './activity.js';
import { copyButton, icon } from './icons.js';
import { createMarkdown } from './markdown.js';
import { fillSlots, withSlots } from './marks.js';

// A question longer than this many lines, at about this many characters a line, folds.
// Counted rather than measured, so drawing a chat lays nothing out.
const FOLD_LINES = 14;
const FOLD_LINE_CHARS = 72;

// A reference to a placed card, as the answer writes it.
const REF = /\[([a-z_]+:\d+)\]/;
const REFS = new RegExp(REF.source, 'g');

/**
 * Put each placed card of `body`'s answer where `body` refers to it. Run every time the
 * words are drawn, because drawing them again takes the card out; the card itself is
 * drawn once and moved, so a chart is not redrawn on every word of a streaming answer.
 */
function place(body) {
  const placed = body.closest?.('.message')?._placed;
  if (!placed || !REF.test(body._raw ?? body.textContent)) return;
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const hits = [];
  while (walker.nextNode()) {
    const text = walker.currentNode;
    if (REF.test(text.data) && !text.parentElement.closest('code, pre, a')) hits.push(text);
  }
  for (const text of hits) {
    const block = text.parentElement;
    // split() leaves each reference's capture between the pieces of text around it.
    const pieces = text.data.split(REFS);
    const fragment = document.createDocumentFragment();
    pieces.forEach((piece, i) => {
      if (i % 2 === 0) fragment.append(piece);
      else if (placed.has(piece)) fragment.append(placed.get(piece));
    });
    text.replaceWith(fragment);
    // A paragraph that is only the card loses its own spacing to the card's.
    const cards = new Set(placed.values());
    const alone = [...block.childNodes].every((node) => cards.has(node) || !node.textContent.trim());
    if (block.tagName === 'P' && alone) block.classList.add('placed');
  }
}

/**
 * Everything that draws messages, for one page. `tools` and `detail` are activity.js's,
 * `breaks` markdown.js's, and `makeMark` what marks.js makes a mark of.
 *
 * `markdownQuestions` draws what somebody asked as markdown, for an app whose users
 * write it (fenced code, say); otherwise a question is plain text, because a pasted
 * passage is not markdown and would come out mangled.
 *
 * `segments` draws the app's own segment types: { type: (message, segment) => ... }.
 * Each appends what it draws to `message._timeline` (which ends the run of work before
 * it), or nothing, and is called again when a followed turn changes.
 */
export function createMessages({ tools, detail, breaks, makeMark, markdownQuestions = false, segments: own = {} }) {
  const markdown = createMarkdown({ breaks, after: place });
  const activity = createActivity({ tools, detail });

  function shell(role, heading) {
    const message = document.createElement('article');
    message.className = `message message-${role}`;
    // Heading navigation works, and nothing is labelled on screen.
    const label = document.createElement('h2');
    label.className = 'sr-only';
    label.textContent = heading;
    const timeline = document.createElement('div');
    timeline.className = 'message-timeline';
    const actions = document.createElement('div');
    actions.className = 'message-actions';
    message.append(label, timeline, actions);
    message._timeline = timeline;
    message._actions = actions;
    // The block currently accepting deltas, and what kind it is. A tool call closes
    // it, and so does a delta of the other kind.
    message._open = null;
    return message;
  }

  function addProse(message) {
    const body = document.createElement('div');
    body.className = 'message-content prose';
    body._raw = '';
    message._timeline.append(body);
    return body;
  }

  /** What somebody asked. */
  function question(text) {
    const message = shell('user', 'You');
    message._actions.append(copyButton('Copy', () => message._typed));
    setQuestion(message, text);
    return message;
  }

  /** Put `text` in a question, in place of what it said: an edit, say. */
  function setQuestion(message, text) {
    message._typed = text;
    message._timeline.replaceChildren();
    message.querySelector('.show-more')?.remove();
    if (!text) return;
    const body = document.createElement('div');
    body.className = markdownQuestions ? 'message-content prose' : 'message-content';
    message._timeline.append(body);
    if (markdownQuestions) {
      body._raw = text;
      markdown.drawBlock(body);
    } else {
      body.textContent = text;
    }

    const lines = text.split('\n').reduce((n, line) => n + Math.max(1, Math.ceil(line.length / FOLD_LINE_CHARS)), 0);
    if (lines <= FOLD_LINES) return;
    body.classList.add('folded');
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'show-more';
    more.textContent = 'Show more';
    more.setAttribute('aria-expanded', 'false');
    more.addEventListener('click', () => {
      const folded = body.classList.toggle('folded');
      more.textContent = folded ? 'Show more' : 'Show less';
      more.setAttribute('aria-expanded', String(!folded));
    });
    message._timeline.after(more);
  }

  /** An empty answer, being written. */
  function liveAnswer() {
    const message = shell('assistant', 'Answer');
    message.classList.add('streaming');
    return message;
  }

  /** A stored answer. */
  function answer(segments) {
    const message = shell('assistant', 'Answer');
    drawSegments(message, segments, 0);
    settle(message);
    return message;
  }

  /**
   * Draw `segments` from the first one that differs from what `message` already shows,
   * leaving everything before it alone - so following a turn from its snapshots does
   * not close a step the reader opened.
   */
  function updateLive(message, segments) {
    const before = message._segments || [];
    const changed = segments.findIndex((segment, i) => JSON.stringify(segment) !== JSON.stringify(before[i]));
    message._segments = segments;
    if (changed === -1) return;

    // The node that holds the changed segment may have begun with an earlier one: a
    // run of steps is one node. Everything from its start is drawn again.
    const nodes = [...message._timeline.children];
    let from = nodes.findLastIndex((node) => Number(node.dataset.segment) <= changed);
    let start = from === -1 ? 0 : Number(nodes[from].dataset.segment);
    // What the app draws holds its one segment, so what changed after it goes after it,
    // and a card (a dashboard, say) is not drawn again for words that follow it.
    if (from !== -1 && nodes[from]._own && start < changed) {
      from += 1;
      start = changed;
    }
    const opened = new Set();
    const key = (details) => `${details.className.split(' ')[0]}:${details.dataset.segment}`;
    for (const node of nodes.slice(Math.max(from, 0))) {
      for (const details of [node, ...node.querySelectorAll('details')]) {
        if (details.open) opened.add(key(details));
      }
      node.remove();
    }
    message._open = null;
    drawSegments(message, segments, start);
    for (const details of message._timeline.querySelectorAll('details[data-segment]')) {
      if (opened.has(key(details))) details.open = true;
    }
    activity.drawRuns(message);
  }

  function drawSegments(message, segments, start) {
    segments.slice(start).forEach((segment, i) => {
      // Own properties only: a type is data, and `constructor` is not a drawer.
      if (Object.hasOwn(own, segment.type)) {
        if (!addOwn(message, segment)) return;
      } else if (segment.type === 'tool') {
        const step = activity.addTool(message, segment);
        if (segment.characters !== undefined) activity.finishTool(message, segment, step);
      } else if (!segment.text) {
        return;
      } else if (segment.type === 'thinking') {
        appendThinking(message, segment.text);
        if (segment.seconds !== undefined) activity.closeThinking(message, segment.seconds);
      } else {
        appendText(message, segment.text);
      }
      // Which segment a node began with, which is how a redraw finds it again.
      const node = message._timeline.lastElementChild;
      if (!node) return;
      node.dataset.segment ??= start + i;
      const step = node.querySelector(':scope > .steps > .step:last-child');
      if (step) step.dataset.segment ??= start + i;
    });
  }

  /**
   * Draw one of the app's segments at the end of the timeline: a stored one, or one a
   * live turn has just made. Returns whether it drew anything.
   */
  function addOwn(message, segment) {
    if (!Object.hasOwn(own, segment.type)) return false;
    const last = message._timeline.lastElementChild;
    message._open = null;
    own[segment.type](message, segment);
    const node = message._timeline.lastElementChild;
    if (node === last) return false;
    node._own = true;
    if (segment.ref) {
      // A card's own links are the app's, never words of the answer (sources.js).
      node.dataset.placed = segment.ref;
      message._placed ??= new Map();
      message._placed.set(segment.ref, node);
      for (const body of message._timeline.querySelectorAll('.message-content')) place(body);
    }
    return true;
  }

  function openBlock(message, kind) {
    if (message._open?.kind === kind) return message._open.body;
    if (kind === 'text') activity.closeThinking(message);
    const previous = message._timeline.lastElementChild;
    const body = kind === 'thinking' ? activity.addThinking(message) : addProse(message);
    message._open = { kind, body };
    // The run of work before it is over.
    if (kind === 'text' && previous?.classList.contains('activity')) activity.drawRun(previous);
    return body;
  }

  function appendText(message, delta) {
    const body = openBlock(message, 'text');
    body._raw += delta;
    markdown.grow(body);
  }

  function appendThinking(message, delta) {
    const body = openBlock(message, 'thinking');
    body._raw += delta;
    activity.drawThinkingDetail(body);
    markdown.grow(body);
  }

  const proseOf = (message) => [...message._timeline.querySelectorAll('.message-content')].filter((b) => b._raw.trim());

  /** The whole answer's markdown, without its reasoning and tool output. */
  const answerText = (message) => proseOf(message).map((body) => body._raw).join('\n\n');

  /** The answer is not being written any more: draw it as it will be stored. */
  function settle(message) {
    message.classList.remove('streaming');
    message._open = null;
    activity.closeThinking(message);
    activity.interrupt(message);
    activity.drawRuns(message);
    for (const body of message._timeline.querySelectorAll('.message-content, .step-body.prose')) {
      markdown.drawBlock(body);
      body.hidden = !body._raw.trim();
    }
    if (!message._actions.children.length && proseOf(message).length) {
      message._actions.append(copyButton('Copy', () => answerText(message)));
    }
  }

  /**
   * Put `marks` in a settled answer. Their offsets are into `content`, the answer as the
   * server holds it, which may leave out words said before a tool call: so each block is
   * found in it, from the end, rather than assumed to follow the last.
   */
  function mark(message, content, marks) {
    let limit = content.length;
    for (const body of proseOf(message).reverse()) {
      const start = content.lastIndexOf(body._raw, limit - body._raw.length);
      if (start === -1 || body._raw.length > limit) continue;
      limit = start;
      const slotted = withSlots(body._raw, marks, start);
      if (slotted === body._raw) continue;
      markdown.draw(body, slotted);
      fillSlots(body, marks, makeMark);
    }
  }

  /** `text` with `marks` in it, drawn into any element: for an answer outside a chat. */
  function drawMarked(element, text, marks) {
    markdown.draw(element, withSlots(text, marks, 0));
    fillSlots(element, marks, makeMark);
  }

  /** Say under an answer that it was cut short. */
  function markStopped(message) {
    if (message.querySelector('.message-stopped')) return;
    const note = document.createElement('div');
    note.className = 'message-stopped';
    note.textContent = 'Stopped before it finished.';
    message._actions.before(note);
  }

  /**
   * Say in the turn what went wrong, and offer the one thing to do about it, if there
   * is one: { label, run }.
   */
  function showError(message, text, action) {
    message.querySelector('.message-error')?.remove();
    const box = document.createElement('div');
    box.className = 'message-error';
    box.setAttribute('role', 'alert');
    const words = document.createElement('span');
    words.textContent = text;
    box.append(icon('circle-alert'), words);
    if (action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'quiet-button';
      button.textContent = action.label;
      button.addEventListener('click', action.run);
      box.append(button);
    }
    message._actions.before(box);
  }

  return {
    draw: markdown.draw,
    question,
    setQuestion,
    answer,
    liveAnswer,
    updateLive,
    addOwn,
    appendText,
    appendThinking,
    closeThinking: activity.closeThinking,
    addTool: activity.addTool,
    noteRunning: activity.noteRunning,
    finishTool: activity.finishTool,
    settle,
    answerText,
    mark,
    drawMarked,
    markStopped,
    showError,
  };
}
