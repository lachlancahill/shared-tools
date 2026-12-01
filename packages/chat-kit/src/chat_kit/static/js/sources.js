/**
 * Whether the model saw the addresses it linked (research/0075, D18).
 *
 * The model's own links stay where it wrote them. Beside each, the app adds what
 * only it knows: that the page was opened in this chat, that only a search result
 * for it was seen, or neither. The record is what the web tools said they showed -
 * `sources` on their steps - and never the text of a result.
 *
 * **Opened is not the same as supports the claim**, and every state says what it
 * does not check. **The caution mark needs a complete record**: a chat holding any
 * web call from before sources were kept shows none, because a missing field must
 * not accuse an answer of inventing an address.
 */

import { panel } from './chat-panel.js';
import { el } from './dom.js';
import { icon } from './icons.js';
import { attachPopover } from './menu.js';

const WEB_TOOLS = new Set(['web_search', 'fetch_url', 'browse']);

const STATES = {
  open: ['check', 'Opened in this chat', 'The model read this page before answering. Whether the page supports the sentence is for you to judge.'],
  search: ['search', 'Seen in search results', 'The model saw the title and a short extract. It did not open the page.'],
  given: ['message-square', 'You gave this address', 'It is in one of your messages. The model did not open it.'],
  unseen: ['globe', 'Not opened in this chat', 'The model did not search for or open this page here, so it may have written the address from memory. The link may well be fine: open it and check.'],
};

/* ------------------------------------------------------------------ addresses */

/** An address as one address, however it was written, or "" if it is not a web one. */
function normalise(address) {
  let url;
  try {
    url = new URL(address);
  } catch {
    return '';
  }
  if (!/^https?:$/.test(url.protocol)) return '';
  const query = [...url.searchParams].filter(([key]) => !key.startsWith('utm_'));
  const search = query.length ? `?${new URLSearchParams(query)}` : '';
  return `${url.hostname.replace(/^www\./, '')}${url.pathname.replace(/\/+$/, '')}${search}`;
}

const hostOf = (address) => new URL(address).hostname.replace(/^www\./, '');

/* --------------------------------------------------------------------- record */

/**
 * What the model had been shown by the time it wrote `answer`: every web step in
 * the conversation up to and including it, and every address in the user's words.
 */
function recordFor(answer) {
  const record = { pages: new Map(), given: new Set(), complete: true };
  const messages = [...el.turns.querySelectorAll('.message')];
  for (const message of messages.slice(0, messages.indexOf(answer) + 1)) {
    for (const key of addressesIn(message)) record.given.add(key);
    for (const step of webSteps(message)) {
      if (!step._result.sources) {
        record.complete = false;
        continue;
      }
      for (const source of step._result.sources) notePage(record, source, step);
    }
  }
  return record;
}

// The addresses in a question, found once: a question can carry a long document,
// and every later answer asks.
function addressesIn(message) {
  if (message._asked === undefined) return [];
  message._addresses ||= (message._asked.match(/https?:\/\/[^\s<>"')\]]+/g) || [])
    .map((address) => normalise(address.replace(/[.,;:!?]+$/, '')));
  return message._addresses;
}

// Those with a result: a call that was cut off showed the model nothing.
const webSteps = (message) =>
  [...message.querySelectorAll('.step')].filter((step) => WEB_TOOLS.has(step._tool) && step._result);

function notePage(record, { url, title, kind }, step) {
  const key = normalise(url);
  if (!key) return;
  const page = record.pages.get(key) || { url, title: '', kind: 'search', step: null };
  page.title ||= title;
  if (kind === 'open') {
    page.kind = 'open';
    page.step = step;
  }
  record.pages.set(key, page);
}

function stateOf(record, key) {
  const page = record.pages.get(key);
  if (page) return page.kind;
  if (record.given.has(key)) return 'given';
  return record.complete ? 'unseen' : '';
}

/* ---------------------------------------------------------------------- marks */

/**
 * Mark an answer's links, once it is drawn and in its place. Returns how many
 * addresses there are to look at, for the button under it.
 */
export function markSources(answer) {
  const record = recordFor(answer);
  const linked = new Map();
  for (const link of answer.querySelectorAll('.message-content a[href]')) {
    const key = normalise(link.href);
    // A placed card's link is the app's own (shared-tools 0016 D1), not one the model wrote.
    if (!key || link.closest('.citation-marks, [data-placed]')) continue;
    nameBareLink(link);
    const state = stateOf(record, key);
    const entry = linked.get(key) || { url: link.href, state, title: titleOf(record, key, link) };
    linked.set(key, entry);
    // A citation has its own mark from the checker (research/0067).
    if (link.closest('.marked-link')) continue;
    if (state && !link.nextElementSibling?.classList.contains('citation-marks')) addMark(link, entry, answer);
  }

  const opened = new Map();
  for (const step of webSteps(answer)) {
    for (const source of step._result.sources || []) {
      const key = normalise(source.url);
      if (source.kind === 'open' && key && !linked.has(key)) {
        opened.set(key, { url: source.url, state: 'open', title: record.pages.get(key)?.title || '' });
      }
    }
  }
  answer._sources = { linked, opened, record };
  return linked.size + opened.size;
}

// A bare address, or a bare "[1]", says where it goes only once it is named.
function nameBareLink(link) {
  const text = link.textContent.trim();
  const bare = /^\[?\d+\]?$/.test(text) || normalise(text) === normalise(link.href);
  if (!bare) return;
  link.title = link.href;
  link.textContent = hostOf(link.href);
}

const titleOf = (record, key, link) => record.pages.get(key)?.title || link.textContent.trim() || hostOf(link.href);

function addMark(link, entry, answer) {
  const [name, words] = STATES[entry.state];
  const mark = document.createElement('button');
  mark.type = 'button';
  mark.className = 'source-mark';
  mark.classList.toggle('unseen', entry.state === 'unseen');
  mark.title = words;
  mark.setAttribute('aria-haspopup', 'dialog');
  mark.setAttribute('aria-label', `${words}: ${entry.title}`);
  mark.append(icon(name));
  const wrap = document.createElement('span');
  wrap.className = 'marked-link';
  // Kept on one line with its mark, unless it is too long for that to be kind.
  wrap.classList.toggle('long', link.textContent.length > 34);
  link.replaceWith(wrap);
  wrap.append(link, mark);
  const card = document.getElementById('source-card');
  attachPopover(mark, card, () => card.replaceChildren(...cardFor(entry, answer, card)));
}

function cardFor(entry, answer, card) {
  const [, words, why] = STATES[entry.state];
  const title = document.createElement('b');
  title.textContent = entry.title;
  const where = document.createElement('small');
  where.textContent = `${hostOf(entry.url)} · ${words}`;
  const reason = document.createElement('small');
  reason.textContent = why;
  const all = document.createElement('button');
  all.type = 'button';
  all.className = 'link-button';
  all.textContent = 'Show all sources';
  all.addEventListener('click', () => {
    card.hidePopover();
    showSources(answer);
  });
  return [title, where, reason, all];
}

/* ---------------------------------------------------------------------- panel */

/** Everything an answer linked, and what it opened and did not link. */
export function showSources(answer) {
  const { linked, opened, record } = answer._sources;
  const content = document.createElement('div');
  if (linked.size) content.append(group('Linked in this answer'), ...[...linked].map((entry) => sourceItem(entry, record)));
  if (opened.size) content.append(group('Opened but not linked'), ...[...opened].map((entry) => sourceItem(entry, record)));
  const note = document.createElement('p');
  note.className = 'source-note';
  note.textContent = 'A mark says whether the model saw an address, not whether the page supports what it says.'
    + (record.complete ? '' : ' This chat has web calls from before addresses were recorded, so a link with no mark may have been seen.');
  content.append(note);
  panel.openView('Sources', content);
}

function group(text) {
  const heading = document.createElement('h3');
  heading.className = 'source-group';
  heading.textContent = text;
  return heading;
}

function sourceItem([key, { url, state, title }], record) {
  const item = document.createElement('div');
  item.className = 'source';
  item.classList.toggle('unseen', state === 'unseen');
  const link = document.createElement('a');
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = title || hostOf(url);
  const host = document.createElement('div');
  host.className = 'source-line';
  host.textContent = hostOf(url);
  item.append(link, host);
  if (state) {
    const [name, words] = STATES[state];
    const line = document.createElement('div');
    line.className = 'source-line source-state';
    line.append(icon(name), words);
    item.append(line);
  }

  const read = record.pages.get(key)?.step?._result;
  if (read) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = 'What the model read';
    const output = document.createElement('pre');
    output.className = 'step-output';
    const preview = read.preview || '';
    output.textContent = preview;
    details.append(summary, output);
    if (read.characters > preview.length) {
      const note = document.createElement('div');
      note.className = 'step-note';
      note.textContent = `The first ${preview.length.toLocaleString()} of ${read.characters.toLocaleString()} characters.`;
      details.append(note);
    }
    item.append(details);
  }
  return item;
}
