/**
 * Opening a conversation: its address, its stored messages, its settings.
 */

import { offerAnswerActions } from './answer-actions.js';
import * as api from './api.js';
import { closePanel, setProject } from './chat-panel.js';
import { clearAttachments, drawSettings, setGenerating, setNavigating, syncContextMeter, useNewChatDefaults, useSettingsOf } from './composer.js';
import { drawChatState, openChatState } from './chat-state.js';
import { el } from './dom.js';
import { showCitationCheck } from './citations.js';
import { createAnswer, createQuestion, markCitations, markStopped } from './message.js';
import { highlightActive, refineName } from './sidebar.js';
import { chatUrl } from './paths.js';
import { NEW_CONVERSATION, state } from './state.js';
import { addAnswer, addTurn, clearTurns, markLive, pin, readingPlace, returnToPlace } from './transcript.js';
import {
  detachStream,
  dropQueued,
  offerEdit,
  retryAnswer,
  settleQueued,
  stopWatching,
  watchLiveTurn,
} from './turn.js';
import { showToast } from './ui.js';

/* The open conversation lives in the URL, so a reload - the natural thing to
   try when a page looks stuck - reopens it instead of dropping the user on an
   empty new chat, and Back moves between conversations. `push` for a
   navigation the user made; a replace for everything else, so history holds
   places, not every internal reload. */
export function conversationIdFromUrl() {
  return new URLSearchParams(window.location.search).get('c') || NEW_CONVERSATION;
}

// A new chat inside a project is `/?p=<project id>`: the project page's "New
// chat" links there, and a reload keeps the chat in its project.
export function projectIdFromUrl() {
  return new URLSearchParams(window.location.search).get('p');
}

function addressFor(id, projectId) {
  if (id !== NEW_CONVERSATION) return chatUrl({ c: id });
  return projectId ? chatUrl({ p: projectId }) : chatUrl();
}

export function setUrl(id, push = false) {
  const url = addressFor(id, state.project?.id);
  if (window.location.pathname + window.location.search === url) return;
  window.history[push ? 'pushState' : 'replaceState'](null, '', url);
}

// The app's name, from the page (`_ui.html`): the kit draws every app's chat page.
const APP_NAME = document.querySelector('meta[name="application-name"]').content;

export function setTitle(name) {
  const named = name && name !== 'New Chat';
  document.title = named ? `${name} · ${APP_NAME}` : APP_NAME;
  el.title.textContent = name;
  el.titleButton.hidden = !name;
}

/**
 * Show a conversation - stored messages, plus the answer still being written
 * if a turn is running in it.
 *
 * `preserveScroll` is for reloading the conversation already on screen - when
 * a watched turn ends or splits, or after a lost connection - where the reader
 * may be scrolled up reading, and a jump to the bottom would take their place
 * away from them. Opening a conversation always starts at its end.
 */
export async function loadConversation(
  id,
  { push = false, preserveScroll = false, project = null, token = ++state.loadToken } = {},
) {
  setNavigating(true);
  const same = id === state.conversationId && (id !== NEW_CONVERSATION || project === state.project);
  // An open file belongs to the conversation it was opened from, or to its
  // project's folder, and neither is the next one's.
  if (!same) closePanel();
  // Leaving whatever this tab was streaming or following. Neither ends the
  // turn: the server carries on regardless (research/0044), and opening that
  // conversation again picks the answer up where it has got to.
  detachStream();
  stopWatching();
  clearTimeout(state.recoveryTimer);
  state.recoveryTimer = 0;
  // Set before the URL, which names the project for a new chat in one.
  if (id === NEW_CONVERSATION) state.project = project;
  setUrl(id, push);

  if (id === NEW_CONVERSATION) {
    dropQueued();
    state.conversationId = NEW_CONVERSATION;
    state.contextTokens = null;
    setProject(project);
    if (same) drawSettings();
    else useNewChatDefaults();
    clearTurns();
    pin();
    setTitle('');
    setGenerating(false);
    highlightActive();
    setNavigating(false);
    if (!state.starting) drawChatState();
    return;
  }

  el.messages.setAttribute('aria-busy', 'true');
  let conversation;
  try {
    conversation = await api.getConversation(id);
  } finally {
    if (token === state.loadToken) el.messages.removeAttribute('aria-busy');
  }
  // A later click won the race; what it asked for is already on its way.
  if (token !== state.loadToken) return;
  state.conversationId = conversation.id;

  // Null while the reader follows the end, which is where they go back to.
  const place = same && preserveScroll ? readingPlace() : null;

  clearTurns();
  for (const message of conversation.messages) drawMessage(message, conversation.id);
  // The turn on screen keeps the room it had while it was live, so drawing it
  // again as stored does not move the page under the reader.
  markLive(same ? el.turns.lastElementChild : null);

  state.contextTokens = conversation.context_tokens;
  setProject(conversation.project);
  useSettingsOf(conversation);
  syncContextMeter();
  setTitle(conversation.name);
  highlightActive();

  if (conversation.live) watchLiveTurn(conversation.id, conversation.live);
  else setGenerating(false);

  // After the live bubble, so anything still waiting to be delivered is drawn
  // below the answer it will follow.
  if (same) settleQueued(conversation);
  else dropQueued();

  if (!drawChatState()) returnToPlace(place);
  setNavigating(false);
  if (conversation.title_pending) refineName(conversation.id);
  if (conversation.checks_citations) checkCitations(conversation.id);
}

// Today's citation checks, put on answers already on screen: a cold instance loads the
// whole corpus for the first, and opening a chat does not wait for it (research/0063).
async function checkCitations(id) {
  const token = state.loadToken;
  let checks = {};
  try {
    ({ checks } = await api.getCitations(id));
  } catch (error) {
    console.error(error);
  }
  if (token !== state.loadToken) return;
  const place = readingPlace();
  for (const answer of el.turns.querySelectorAll('.message-assistant[data-message-id]')) {
    if (!answer.querySelector('.citation-check')) continue;
    showCitationCheck(answer, checks[answer.dataset.messageId] || { status: 'failed' });
    // Each draws over its blocks, so the source marks go on again after.
    markCitations(answer);
    answer._offerActions();
  }
  returnToPlace(place);
}

function drawMessage(message, conversationId) {
  if (message.role === 'user') {
    const question = createQuestion({ content: message.content, images: message.images, conversationId });
    offerEdit(question, message.id);
    // Live only if it is the turn on screen being drawn again (below).
    addTurn(question, { live: false });
    return;
  }
  const answer = createAnswer(message);
  addAnswer(answer);
  answer.dataset.messageId = message.id;
  answer._offerActions = () => offerAnswerActions(answer, {
    conversationId,
    id: message.id,
    modelId: message.model_id,
    effort: message.effort,
    cost: message.cost,
  }, () => retryAnswer(answer));
  answer._offerActions();
  if (message.stopped) markStopped(answer);
}

/* Opening a conversation from the sidebar, New chat, or Back. A failure to
   load says so rather than leaving the previous conversation on screen looking
   like the one that was asked for. */
export async function openConversation(id, options = {}) {
  // Token the project lookup as well as the conversation GET: Back/New chat
  // must win over a slower lookup already in flight.
  const token = ++state.loadToken;
  setNavigating(true);
  if (openChatState(addressFor(id, options.project?.id || options.projectId))) clearAttachments();
  detachStream();
  stopWatching();
  try {
    if (id === NEW_CONVERSATION && options.projectId && !options.project) {
      const { items } = await api.listProjects();
      if (token !== state.loadToken) return;
      options.project = items.find((p) => p.id === options.projectId);
      if (!options.project) throw new Error('Project not found.');
    }
    await loadConversation(id, { ...options, token });
  } catch (error) {
    if (token !== state.loadToken) return;
    console.error(error);
    // Preserve the requested address and block Send. Silently falling back to
    // a plain new chat used to save a project question outside its project.
    showToast('Could not open this chat or project. Reload to retry, or choose another chat.');
    clearTurns();
    setTitle('');
    setGenerating(false);
  }
}
