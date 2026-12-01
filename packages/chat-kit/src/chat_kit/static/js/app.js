/**
 * The chat page: wires the DOM to the modules.
 */

import { panel } from './chat-panel.js';
import { drawSettings, setDraft } from './composer.js';
import { conversationIdFromUrl, openConversation, projectIdFromUrl } from './conversation.js';
import { el } from './dom.js';
import { anythingOpen, attachMenu } from './menu.js';
import { openPalette } from './palette.js';
import { closeDrawer, drawerOpen, toggleSidebar } from './shell.js';
import { chatMenu, createProject } from './sidebar.js';
import { ENTER_MAKES_NEWLINE, IS_MAC, NEW_CONVERSATION, state } from './state.js';
import { app } from './message.js';
import { takeDraft } from './storage.js';
import { start } from './startup.js';
import { abandonDeadStream, beginEdit, recoverConversation, stopTurn, submitComposer } from './turn.js';
// The microphone wires itself, when the app offers dictation.
import './voice.js';

/* ------------------------------------------------------------------ composer */

el.form.addEventListener('submit', (event) => {
  event.preventDefault();
  submitComposer();
});

// Enter sends, Shift+Enter makes a newline - on a keyboard. On a touch screen
// Enter is a newline (see ENTER_MAKES_NEWLINE). Never mid-composition: Enter
// is how an input method commits a word, and sending half a Japanese sentence
// is not what it meant.
el.input.addEventListener('keydown', (event) => {
  // Up in an empty composer edits your last message, as in most chat apps.
  if (event.key === 'ArrowUp' && !el.input.value && !state.streaming) {
    const last = [...el.messages.querySelectorAll('.message-user[data-message-id]')].pop();
    if (last) {
      event.preventDefault();
      beginEdit(last);
    }
    return;
  }
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
  if (ENTER_MAKES_NEWLINE) return;
  event.preventDefault();
  submitComposer();
});

el.stop.addEventListener('click', stopTurn);

/* ------------------------------------------------------------- the connection */

/* The two events that mean a live stream is definitely dead. A page restored
   from the back/forward cache was rebuilt around a fetch that did not come with
   it, and `online` cannot fire without the connection having been away. Both
   are the phone-in-a-pocket case the recovery exists for; see research/0029. */
window.addEventListener('pageshow', (event) => {
  if (event.persisted) abandonDeadStream();
});
window.addEventListener('online', () => {
  if (state.stream) {
    abandonDeadStream();
  } else if (state.recoveryTimer) {
    // A recovery is waiting on the network, which is back: now, not in a
    // few seconds.
    clearTimeout(state.recoveryTimer);
    state.recoveryTimer = 0;
    recoverConversation(state.conversationId);
  }
});

/* ----------------------------------------------------------------- moving around */

// Back and Forward move between conversations; the URL is already the one to
// show, so nothing is pushed.
window.addEventListener('popstate', () =>
  openConversation(conversationIdFromUrl(), { projectId: projectIdFromUrl() }),
);

function newChat() {
  closeDrawer();
  state.startSkills = [];
  state.startTitle = '';
  // Always outside any project: "New chat" under a project is how to start one in it.
  openConversation(NEW_CONVERSATION, { push: true });
  el.input.focus();
}
el.newChat.addEventListener('click', newChat);

/* The app's own controls on a new chat (shared-tools 0018): its page module draws them,
   and `ask` starts this chat with the question, the skills loaded as if the model had
   loaded them, and the title the app chose. Sent as a typed message is, so a question
   pressed before the settings arrive waits in the box for Send. */
app.newChat?.(document.getElementById('new-chat-app'), {
  ask({ question, skills = [], title = '' }) {
    state.startSkills = skills;
    state.startTitle = title;
    drawSettings();
    setDraft(question);
    submitComposer();
  },
});
el.newChatTop.addEventListener('click', newChat);
el.newProject?.addEventListener('click', createProject);
el.search.addEventListener('click', openPalette);
attachMenu(el.titleButton, 'Chat options', () =>
  chatMenu(state.conversationId, { after: el.titleButton, hide: el.titleButton }),
);

/* Escape closes the top thing open; with nothing open, it stops the turn. Menus and
   dialogs close themselves, and are still open when this runs. */
document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || event.isComposing || anythingOpen()) return;
  if (drawerOpen()) closeDrawer();
  else if (panel.isOpen()) panel.close();
  else stopTurn();
});

// ⌘K to search, ⌘⇧O for a new chat and ⌘B for the sidebar (Ctrl elsewhere), the
// shortcuts most chat apps share.
document.addEventListener('keydown', (event) => {
  if (!(IS_MAC ? event.metaKey : event.ctrlKey) || event.altKey || event.isComposing) return;
  const key = event.key.toLowerCase();
  const run = {
    k: !event.shiftKey && openPalette,
    b: !event.shiftKey && toggleSidebar,
    o: event.shiftKey && newChat,
  }[key];
  if (!run) return;
  event.preventDefault();
  run();
});

// Named where they are offered, except on a touch screen with no keyboard to press them.
if (!ENTER_MAKES_NEWLINE) {
  const mod = IS_MAC ? '⌘' : 'Ctrl+';
  for (const [row, keys] of [[el.newChat, `${IS_MAC ? '⇧⌘' : 'Ctrl+Shift+'}O`], [el.search, `${mod}K`]]) {
    const hint = document.createElement('kbd');
    hint.textContent = keys;
    row.append(hint);
  }
  for (const button of document.querySelectorAll('[data-toggle-sidebar]')) button.title += ` (${mod}B)`;
}

/* --------------------------------------------------------------------- start */

// A page that opens a chat for a purpose links to `/?skill=<name>&q=<words>`: the chat
// starts with those skills loaded and the words ready to send (shared-tools 0010).
const opening = new URLSearchParams(window.location.search);
state.startSkills = opening.getAll('skill');

drawSettings();
const opened = openConversation(conversationIdFromUrl(), { projectId: projectIdFromUrl() });
if (opening.get('q')) setDraft(opening.get('q'));
start().then(async (started) => {
  await opened;
  if (!started) return;
  // A message typed on a project's page starts its chat here.
  const draft = state.project && state.conversationId === NEW_CONVERSATION && takeDraft(state.project.id);
  if (!draft || state.navigating) return;
  setDraft(draft);
  submitComposer();
});
el.input.focus({ preventScroll: true });
