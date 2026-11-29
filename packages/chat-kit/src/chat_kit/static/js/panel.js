/**
 * The panel beside a conversation: a list, one file, or an answer's sources (D14).
 *
 * One element, two placements. On a wide screen it sits beside the conversation
 * and its edge drags, so a file can be read while the chat about it carries on -
 * and is read again after each tool call, so a file the model is editing changes
 * in front of you. On a narrower one, or when expanded, it covers the page. Which
 * of the two is CSS; this module only toggles `expanded`.
 */

import { describeBytes } from './format.js';
import { icon, iconButton } from './icons.js';
import { notice, readFile, renderContent } from './file-content.js';
import { makeSplitter } from './splitter.js';

// Past this a preview costs more than it shows: the bytes are held in memory
// and a text file this long is not read on screen anyway.
const MAX_PREVIEW_BYTES = 5_000_000;

/**
 * Build the panel into `element`, an empty, hidden <aside>.
 *
 * `alwaysExpanded` is for a page with no conversation to sit beside (the project
 * page). `onToggle(open)` is told when it opens or closes.
 */
export function createPanel(element, { alwaysExpanded = false, onToggle = () => {} } = {}) {
  element.setAttribute('aria-label', 'Files and sources');

  const grip = document.createElement('div');
  grip.className = 'splitter';
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-label', 'Resize panel');
  grip.tabIndex = 0;

  const head = document.createElement('header');
  head.className = 'panel-head';
  const back = iconButton('chevron-left', 'Back to the list', () => showList());
  const title = document.createElement('div');
  title.className = 'panel-title';
  const name = document.createElement('b');
  const meta = document.createElement('small');
  title.append(name, meta);
  // What the list offers: the project page's link, set by whoever fills it.
  const extra = document.createElement('span');
  const download = document.createElement('a');
  download.className = 'icon-button';
  download.title = 'Download';
  download.setAttribute('aria-label', 'Download');
  download.append(icon('download'));
  const expand = iconButton('maximize-2', 'Expand', () => {
    element.classList.toggle('expanded');
    syncExpand();
  });
  expand.classList.add('panel-expand');
  const close = iconButton('x', 'Close', hide);
  head.append(back, title, extra, download, expand, close);

  const body = document.createElement('div');
  body.className = 'panel-body';
  body.tabIndex = 0;
  element.replaceChildren(grip, head, body);

  if (alwaysExpanded) {
    element.classList.add('expanded');
    expand.hidden = true;
  } else {
    makeSplitter(grip, {
      property: '--panel-width', storageKey: 'panel-width', min: 300, max: 900, initial: 440, sign: -1,
    });
  }

  function syncExpand() {
    const expanded = element.classList.contains('expanded');
    expand.replaceChildren(icon(expanded ? 'minimize-2' : 'maximize-2'));
    expand.title = expanded ? 'Show beside the chat' : 'Expand';
    expand.setAttribute('aria-label', expand.title);
  }

  let file = null;
  // The list a file was opened from, as { title, fill }, for Back.
  let list = null;
  // Where focus was before opening, to put it back on close.
  let opener = null;
  // Each load is tokened, so a slow read of the last file cannot replace the
  // one opened after it.
  let loadToken = 0;

  function show(view, heading, detail = '') {
    if (element.hidden) opener = document.activeElement;
    element.dataset.view = view;
    name.textContent = heading;
    meta.textContent = detail;
    meta.hidden = !detail;
    back.hidden = view !== 'file' || !list;
    download.hidden = view !== 'file';
    extra.hidden = view !== 'list';
    loadToken += 1;
    element.hidden = false;
    onToggle(true);
  }

  async function load({ keepScroll }) {
    const token = ++loadToken;
    const opened = file;
    const scrollTop = body.scrollTop;
    if (opened.bytes > MAX_PREVIEW_BYTES) {
      body.replaceChildren(notice(`Too large to preview here (${describeBytes(opened.bytes)}). Download it to open it.`));
      return;
    }
    if (!keepScroll) body.replaceChildren(notice('Loading…'));

    const { data, problem } = await readFile(opened.url);
    if (token !== loadToken) return;
    if (problem) {
      // A refresh that fails keeps what is already on screen.
      if (!keepScroll) body.replaceChildren(notice(problem));
      return;
    }
    const content = await renderContent(opened.name, data, opened.url);
    if (token !== loadToken) return;
    meta.textContent = describeBytes(data.length);
    meta.hidden = false;
    body.replaceChildren(content);
    if (keepScroll) body.scrollTop = scrollTop;
  }

  /** Open one file: { url, name, path, bytes }, where `bytes` may be unknown (0). */
  function openFile(next) {
    // Only a file opened from the list has a list to go back to.
    if (element.hidden || element.dataset.view === 'sources') list = null;
    file = next;
    show('file', next.name, next.bytes ? describeBytes(next.bytes) : '');
    name.title = next.path || next.name;
    download.href = next.url;
    download.download = next.name;
    close.focus();
    load({ keepScroll: false });
  }

  /** Show a list: `fill(container)` draws it, now and whenever it is refreshed. */
  function openList(heading, fill, link = null) {
    list = { heading, fill, link };
    showList();
  }

  function showList() {
    file = null;
    show('list', list.heading);
    const container = document.createElement('div');
    body.replaceChildren(container);
    extra.replaceChildren(...(list.link ? [list.link] : []));
    list.fill(container);
  }

  /** Show `content` under `heading`: an answer's sources. */
  function openView(heading, content) {
    file = null;
    list = null;
    show('sources', heading);
    body.replaceChildren(content);
    body.scrollTop = 0;
    close.focus();
  }

  function hide() {
    if (element.hidden) return;
    element.hidden = true;
    file = null;
    list = null;
    loadToken += 1;
    body.replaceChildren();
    onToggle(false);
    if (element.contains(document.activeElement) || document.activeElement === document.body) opener?.focus?.();
    opener = null;
  }

  return {
    openFile,
    openList,
    openView,
    close: hide,
    isOpen: () => !element.hidden,
    view: () => (element.hidden ? '' : element.dataset.view),
    // Read what is showing again, keeping the reader's place - after a tool call
    // that may have written files.
    refresh: () => {
      if (file) load({ keepScroll: true });
      else if (list && element.dataset.view === 'list') list.fill(body.firstElementChild);
    },
  };
}
