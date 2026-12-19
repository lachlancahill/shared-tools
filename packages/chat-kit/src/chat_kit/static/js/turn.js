/**
 * The turn: send, stop, queue, edit, recover, follow (research/0029, 0044, 0054).
 */

import { offerAnswerActions } from './answer-actions.js';
import * as api from './api.js';
import { nameChatState } from './chat-state.js';
import { scheduleFilesRefresh, syncFilesToggle } from './chat-panel.js';
import { showCitationCheck } from './citations.js';
import {
  clearAttachments,
  draftProblem,
  drawSettings,
  rememberSentEffort,
  setDraft,
  setGenerating,
  setStopping,
  settings,
  showUploadProgress,
  syncContextMeter,
  syncSend,
} from './composer.js';
import { loadConversation, setTitle, setUrl } from './conversation.js';
import { el } from './dom.js';
import { describeBytes } from './format.js';
import { iconButton } from './icons.js';
import {
  addAttachment,
  addSegment,
  addToolStep,
  appendText,
  appendThinking,
  closeThinking,
  createLiveAnswer,
  createQuestion,
  finishToolStep,
  markStepStarting,
  markStopped,
  setQuestionText,
  settle,
  showTurnError,
  updateLiveAnswer,
} from './message.js';
import { chatUrl } from './paths.js';
import { refineName, refreshLists, showNewConversation, showSpend, updateName } from './sidebar.js';
import { ENTER_MAKES_NEWLINE, NEW_CONVERSATION, state } from './state.js';
import { streamChat } from './stream.js';
import { addAnswer, addTurn, markLive, pin, turnOf } from './transcript.js';
import { say, showToast } from './ui.js';
import { uploadAttachments } from './upload.js';

// How often a browser following a turn it is not streaming asks for the answer
// so far. The server writes a snapshot every 2s (LIVE_CHECKPOINT_INTERVAL_SECONDS),
// so polling faster than this would mostly fetch the same one. See research/0044.
const LIVE_POLL_MS = 1500;

// How long to wait before trying again when a conversation could not be
// fetched after its stream died - which usually means the network that killed
// the stream is still down.
const RECOVERY_RETRY_MS = 3000;

// How long a Stop waits for the turn to confirm it with a `done` frame before
// letting the stream go. The turn hears a Stop at the model's next event,
// usually within a couple of seconds - but a model reasoning silently, or a
// tool running, can be minutes, and "Stopping…" sat there for all of it
// (debug/2026-10-28).
const STOP_GRACE_MS = 4000;

export async function send() {
  if (state.starting || state.navigating || state.uploading) return;
  const text = el.input.value.trim();
  if (!text && !state.files.length && !state.pastes.length) return;
  const problem = draftProblem();
  if (problem) {
    showToast(problem);
    return;
  }

  // Upload the files before touching the UI, so a failed upload leaves the
  // composer exactly as the user left it rather than half-sent. The bytes go
  // straight to GCS; the message carries only their upload ids. This is not a
  // turn yet, so Send is disabled rather than turned into Queue and Stop stays
  // hidden until startTurn.
  state.uploading = true;
  syncSend();
  const token = state.loadToken;
  let files;
  try {
    files = await uploadAttachments(state.files, showUploadProgress);
  } catch (error) {
    showToast(error.message);
    setGenerating(Boolean(state.watch));
    return;
  } finally {
    state.uploading = false;
    syncSend();
  }
  if (token !== state.loadToken) return;

  // The live bubble shows the files by name only. What was extracted from them
  // is decided on the server, so the chips with real notes appear when the
  // conversation is reloaded; showing the names now is what stops the user
  // wondering whether the upload was included at all.
  const sent = createQuestion({ content: text });
  for (const file of state.files) {
    addAttachment(sent, {
      name: file.name,
      note: `${describeBytes(file.size)}, sent`,
      // The browser already has the picture, so the live bubble shows it from
      // the File itself; the stored copy takes over on reload.
      imageUrl: file.type.startsWith('image/') ? URL.createObjectURL(file) : '',
    });
  }
  const pastes = [...state.pastes];
  pastes.forEach((paste, index) => {
    sent._asked += `\n${paste}`;
    addAttachment(sent, {
      name: `Pasted text ${index + 1}`,
      note: `pasted, ${paste.length.toLocaleString()} characters`,
      text: paste,
    });
  });
  addTurn(sent);
  setDraft('');
  clearAttachments();

  startTurn(sent, { message: text, files, pastes });
}

/**
 * Run one turn for the question `sent`, already on screen, and stream the answer
 * in below it.
 *
 * `fields` is the message itself - `{ message, files, pastes }` from the composer,
 * or `{ message, files: [], edit_message_id }` for an edit (research/0054). The
 * settings are read here, so an edit runs on whatever model and prompt are chosen
 * now, as a new message would.
 */
function startTurn(sent, fields) {
  state.stopping = false;
  setGenerating(true);
  say('Answer started');

  // Reassigned rather than fixed for the whole turn: a queued follow-up splits
  // the turn server-side and everything after it belongs to a new answer.
  let assistant = createLiveAnswer();
  addAnswer(assistant, turnOf(sent));
  markLive(turnOf(sent));
  pin();

  rememberSentEffort();
  const payload = {
    conversation_id: state.conversationId,
    model_id: settings.modelId,
    temperature: settings.temperature,
    effort: settings.effort,
    system_prompt: settings.systemPrompt,
    code_enabled: settings.codeEnabled,
    // Read by the server only for a new conversation; an existing one already
    // has its project.
    project_id: state.project?.id || null,
    // Likewise only for a new conversation (shared-tools 0010).
    skills: state.startSkills,
    title: state.startTitle,
    ...fields,
  };

  // An answer that has ended, with what the server said it stored it as.
  const finish = (answer, data, cost) => {
    settle(answer);
    offerAnswerActions(answer, {
      conversationId: state.conversationId,
      id: data.answer_id,
      modelId: data.model_id,
      effort: data.effort,
      cost,
    }, () => retryAnswer(answer));
  };

  const stream = {};
  // Every handler below does nothing once this stream has been left behind.
  const current = () => state.stream === stream;

  state.stream = stream;
  stream.controller = streamChat(payload, {
    onMeta: (data) => {
      if (!current()) return;
      state.conversationId = data.conversation_id;
      stream.started = true;
      syncFilesToggle();
      // A Stop pressed before the turn existed was held for this moment.
      if (stream.stopRequested) requestStop(stream);
      offerEdit(sent, data.message_id);
      // A new conversation gets its address the moment it has an id, so a
      // reload mid-answer comes back to it.
      setUrl(data.conversation_id);
      if (data.is_new) {
        nameChatState(chatUrl({ c: data.conversation_id }));
        state.startSkills = [];
        state.startTitle = '';
        drawSettings();
        setTitle(data.name);
        // The row is already durable. Show it before waiting on another list
        // request, then refine its name independently of this long SSE stream.
        showNewConversation(data, payload.project_id);
        refreshLists();
        refineName(data.conversation_id);
      }
    },
    onDelta: (delta) => { if (current()) appendText(assistant, delta); },
    onThinking: (delta) => { if (current()) appendThinking(assistant, delta); },
    onThinkingDone: (data) => { if (current()) closeThinking(assistant, data.seconds); },
    onTool: (data) => { if (current()) addToolStep(assistant, data); },
    onToolStatus: () => { if (current()) markStepStarting(assistant); },
    onToolResult: (data) => {
      if (!current()) return;
      finishToolStep(assistant, data);
      // A tool may have written to the workspace.
      scheduleFilesRefresh();
    },
    onCitationCheck: (data) => { if (current()) showCitationCheck(assistant, data); },
    // A card a tool made: a file, a picture, a dashboard, or one of the app's own.
    // Drawers may read state.conversationId: a new conversation's real id arrives in
    // the meta frame, which the server sends long before any tool has run.
    onSegment: (data) => { if (current()) addSegment(assistant, data); },
    // The server has taken a queued follow-up and split the turn: the message
    // it confirms is now a real user message, and everything after it is a new
    // answer, in the turn of the follow-up it answers. Anything queued later and
    // not yet taken stays below, still pending.
    onQueued: (data) => {
      if (!current()) return;
      const question = confirmQueued(data, assistant);
      offerEdit(question, data.message_id);
      // Two follow-ups collected at the same boundary arrive as two frames back
      // to back, and the answer the first one opened has nothing in it yet. It
      // moves down past the second rather than being stranded as an empty answer
      // between two questions.
      if (assistant._timeline.children.length) {
        finish(assistant, data, data.answer_cost);
        assistant = createLiveAnswer();
      }
      addAnswer(assistant, turnOf(question));
      markLive(turnOf(question));
    },
    onDone: (data) => {
      showSpend(data);
      scheduleFilesRefresh();
      if (!current()) return;
      state.contextTokens = data.context_tokens;
      syncContextMeter();
      finish(assistant, data, data.answer_cost);
      if (data.stopped) markStopped(assistant);
    },
    // `kind` is "refused" for a request the server turned down, "failed" for a
    // turn that broke, "lost" for a connection that did.
    onError: (message, kind) => {
      if (current()) stream.error = { message, kind };
    },
    onFinish: (completed) => {
      if (!current()) return;
      const stopped = state.stopping;
      state.stopping = false;
      state.stream = null;
      const { error } = stream;
      if (!completed) settle(assistant);
      setGenerating(false);
      say(completed ? 'Answer finished' : 'Answer stopped');
      if (completed || stopped) {
        if (stopped) {
          // Let go before it confirmed: there is no stored message to name yet.
          offerAnswerActions(assistant, {}, () => retryAnswer(assistant));
          markStopped(assistant);
        }
        // The turn is over, so a follow-up it did not take never will be: its
        // words go back to the composer rather than being lost.
        returnToComposer(state.queued);
        el.input.focus({ preventScroll: true });
      } else if (!stream.started && !fields.edit_message_id && (error?.kind !== 'lost' || payload.conversation_id === NEW_CONVERSATION)) {
        // Nothing was stored, so a reload would only take the question away. It
        // stays, with why, and the same message can be sent again.
        returnToComposer(state.queued);
        showTurnError(assistant, error?.message || 'The answer did not start.', () => {
          assistant.remove();
          startTurn(sent, fields);
        });
      } else {
        // The connection went and the turn - on Cloud Run - did not. Recovery
        // finds it still running and follows it from there (research/0044). A
        // turn that failed has been stored as far as it got, and says why.
        recoverConversation(state.conversationId, error?.kind === 'lost' ? null : error);
      }
    },
  });
}

/* Stop the turn on screen, whichever way this tab is attached to it.

   Through the server, which ends the turn at its next checkpoint with what it
   has saved and closes the stream with a `done` frame - so what is left on
   screen is what was stored. Closing the connection used to be the whole of
   Stop, and on Cloud Run it stopped nothing: the model finished the answer and
   billed it (research/0044).

   The Stop is addressed to the conversation, so it waits for the turn's first
   frame, which arrives once the server has a turn to stop. Sent sooner, it
   found nothing, fell back to closing the connection, and the turn ran on. */
export function stopTurn() {
  if (!state.streaming) return;
  setStopping(true);

  const { stream } = state;
  if (stream && !stream.started) {
    stream.stopRequested = true;
    return;
  }
  requestStop(stream);
}

/* Ask the server to stop the turn `stream` is reading, or the followed turn
   when `stream` is null. */
async function requestStop(stream) {
  let stopped = false;
  try {
    ({ stopped } = await api.stopTurn(state.conversationId));
  } catch (error) {
    console.error(error);
  }

  if (!stream) {
    // Following a turn: the next poll sees it end. Nothing to stop means it
    // has just ended, and that poll will find that out too.
    if (!stopped) setGenerating(Boolean(state.watch));
    return;
  }
  // Nothing to stop means the turn has just ended and its `done` frame may not
  // come; otherwise give the turn a moment to confirm. Either way the stream is
  // then let go: the turn still stops, and stores what it said, when it next
  // hears from the model, and a message sent meanwhile takes the conversation
  // over from it rather than running beside it (data/live.py).
  setTimeout(() => letGo(stream), stopped ? STOP_GRACE_MS : 0);
}

/* Stop reading a stream the user asked to stop, if it is still this tab's. */
function letGo(stream) {
  if (state.stream !== stream) return;
  state.stopping = true;
  stream.controller.abort();
}

/**
 * Offer Edit on a stored user turn (research/0054).
 *
 * `messageId` is the stored message's id. A live bubble learns it from its
 * turn's first frame, and learns a new one when it is edited and sent again,
 * so the button is made once and the id is what changes.
 */
export function offerEdit(bubble, messageId) {
  bubble.dataset.messageId = messageId;
  if (bubble.querySelector('.message-edit')) return;
  const button = iconButton('pencil', 'Edit', () => beginEdit(bubble));
  button.classList.add('message-edit');
  bubble._actions.prepend(button);
}

/**
 * Open an editor in place of a user turn's words.
 *
 * In the message rather than the composer, so it is plainly *this* message
 * being changed and whatever was half-written in the composer stays there. The
 * attachments stay on screen and on the message; only the words are edited.
 * Sending replaces everything below it, as an edit does in every chat app.
 */
export function beginEdit(bubble) {
  if (state.starting || state.navigating || state.streaming || bubble.classList.contains('editing')) return;
  bubble.classList.add('editing');

  const editor = document.createElement('form');
  editor.className = 'message-editor';
  const box = document.createElement('textarea');
  box.value = bubble._typed || '';
  box.setAttribute('aria-label', 'Edit your message');
  const actions = document.createElement('div');
  actions.className = 'message-editor-actions';
  const cancel = document.createElement('button');
  cancel.type = 'button';
  cancel.className = 'quiet-button';
  cancel.textContent = 'Cancel';
  const save = document.createElement('button');
  save.type = 'submit';
  save.className = 'primary-button';
  save.textContent = 'Send';
  actions.append(cancel, save);
  editor.append(box, actions);
  bubble.appendChild(editor);

  const close = () => {
    editor.remove();
    bubble.classList.remove('editing');
  };
  const fit = () => {
    box.style.height = 'auto';
    box.style.height = `${box.scrollHeight}px`;
  };
  cancel.addEventListener('click', close);
  box.addEventListener('input', fit);
  box.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    if (event.key === 'Escape') {
      event.stopPropagation();
      close();
    } else if (event.key === 'Enter' && !event.shiftKey && !ENTER_MAKES_NEWLINE) {
      event.preventDefault();
      editor.requestSubmit();
    }
  });
  // Sent unchanged is allowed: it is how to ask for another answer.
  editor.addEventListener('submit', (event) => {
    event.preventDefault();
    const text = box.value.trim();
    close();
    if ((text || bubble._files.children.length) && !state.streaming) resendEdited(bubble, text);
  });

  fit();
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
  bubble.scrollIntoView({ block: 'nearest' });
}

/* Everything after the edited message goes - on screen here, and on the server
   when the turn starts - and the turn runs again from it. A refusal (a turn
   started elsewhere, say) arrives as an error, and the reload that follows any
   stream without a `done` puts the transcript back as stored. */
function resendEdited(bubble, text) {
  while (bubble.nextElementSibling) bubble.nextElementSibling.remove();
  const turn = turnOf(bubble);
  while (turn.nextElementSibling) turn.nextElementSibling.remove();
  setQuestionText(bubble, text);
  startTurn(bubble, { message: text, files: [], edit_message_id: bubble.dataset.messageId });
}

/** Ask for another answer: the question above this one, sent again as it stands. */
export function retryAnswer(answer) {
  if (state.starting || state.navigating || state.streaming) return;
  const question = turnOf(answer)?.querySelector('.message-user');
  if (question?.dataset.messageId) resendEdited(question, question._typed);
}

function queuedBubble(text) {
  const bubble = createQuestion({ content: text });
  bubble.classList.add('message-queued');
  // Waiting: the answer being written keeps its room until this is taken.
  addTurn(bubble, { live: false });
  return bubble;
}

/**
 * Hand a follow-up to the turn that is already running.
 *
 * The bubble is shown straight away and marked as queued, because the round
 * trip is a second or two and the whole point of the feature is not having to
 * hold the thought. It is confirmed by a `queued` frame on this tab's stream,
 * or - when this tab is only following the turn - by turning up in the
 * conversation as a stored message carrying its id. See research/0029, 0044.
 */
async function queueFollowUp() {
  const text = el.input.value.trim();
  if (!text) return;

  // Nothing to address a follow-up to yet: a new conversation has no id until
  // the meta frame arrives, which is the first thing the server sends.
  if (state.conversationId === NEW_CONVERSATION) {
    showToast('Wait for this conversation to start before queueing a message.', 'info');
    return;
  }
  // Attachments are staged against a message the server is about to render, and
  // the queue endpoint takes text only. Saying so beats silently dropping them.
  if (state.files.length || state.pastes.length) {
    showToast('Attachments cannot be queued — wait for this answer to finish.', 'info');
    return;
  }

  const conversationId = state.conversationId;
  const entry = { id: '', text, bubble: queuedBubble(text) };
  state.queued.push(entry);
  setDraft('');
  pin();

  try {
    ({ id: entry.id } = await api.queueMessage(conversationId, text));
  } catch (error) {
    console.error(error);
    // Undo the optimism rather than leave a bubble the model will never answer.
    const index = state.queued.indexOf(entry);
    if (index !== -1) state.queued.splice(index, 1);
    turnOf(entry.bubble).remove();
    if (state.conversationId === conversationId && !state.navigating) {
      setDraft([text, el.input.value.trim()].filter(Boolean).join('\n\n'));
    }
    showToast('Could not queue that message.');
  }
}

/* A `queued` frame: the follow-up is now a stored user message. Returns its
   bubble. A follow-up this tab did not type - queued from another device -
   has no bubble yet, and gets one here so the transcript matches what was
   stored. */
function confirmQueued({ id, message }, assistant) {
  const index = state.queued.findIndex((entry) => entry.id && entry.id === id);
  if (index === -1) {
    const bubble = createQuestion({ content: message });
    addTurn(bubble, { after: turnOf(assistant), live: false });
    return bubble;
  }
  const [entry] = state.queued.splice(index, 1);
  entry.bubble.classList.remove('message-queued');
  return entry.bubble;
}

/**
 * After this conversation was reloaded: forget the follow-ups it now holds as
 * messages, keep showing the ones a running turn has yet to take, and give the
 * rest back.
 *
 * Before research/0044 a stream that died took its turn with it, so anything
 * unconfirmed went straight back to the composer. On Cloud Run the turn
 * carries on and still collects them - put back, they would be said twice. The
 * stored message's `queue_id` is what tells the cases apart exactly.
 */
export function settleQueued(conversation) {
  if (!state.queued.length) return;
  const delivered = new Set(conversation.messages.map((m) => m.queue_id).filter(Boolean));
  const waiting = state.queued.filter((entry) => !delivered.has(entry.id));
  state.queued = [];

  if (conversation.live) {
    // The same objects, not copies: a queue request still in flight writes its
    // id onto the entry it was given when it answers.
    for (const entry of waiting) {
      entry.bubble = queuedBubble(entry.text);
      state.queued.push(entry);
    }
  } else {
    returnToComposer(waiting);
  }
}

/**
 * Put follow-ups that will never be delivered back where the user can send
 * them again.
 *
 * A queued message only becomes a stored message when the running turn collects
 * it, so one still pending when the turn is over was never said. Not resent
 * automatically - a follow-up to an answer that was stopped may not be the
 * thing the user still wants to ask.
 */
function returnToComposer(entries) {
  if (!entries.length) return;
  for (const entry of entries) turnOf(entry.bubble)?.remove();
  state.queued = state.queued.filter((entry) => !entries.includes(entry));
  const texts = entries.map((entry) => entry.text);
  setDraft([el.input.value.trim(), ...texts].filter(Boolean).join('\n\n'));
  showToast('Your queued message was not delivered — it is back in the composer.', 'info');
}

/* Leaving the conversation they were queued in. They are the server's now: a
   turn still running collects them, and they are there when the conversation
   is opened again. */
export function dropQueued() {
  state.queued = [];
}

/**
 * Rebuild the transcript from the server after this tab's stream died.
 *
 * Nothing is lost when a connection drops. On Cloud Run the turn does not even
 * notice - the server is never told the browser went away (research/0044) - so
 * it is usually still running, and the reload finds it live and follows it.
 * Where the server does notice, it persists what it had first.
 */
export async function recoverConversation(conversationId, error = null) {
  if (state.recovering || conversationId === NEW_CONVERSATION) return;
  state.recovering = true;
  try {
    await loadConversation(conversationId, { preserveScroll: true });
    // A turn that failed left what it had; what went wrong is said under it.
    if (error) {
      showLastError(error.message);
      return;
    }
    showToast(
      state.watch
        ? 'Reconnected — following the answer from where it has got to.'
        : 'Connection lost — recovered your conversation.',
      'info',
    );
  } catch (failure) {
    // Most likely still offline. Keep trying for as long as this conversation
    // is the one on screen - on a timer, and at once when the browser says the
    // network is back (the `online` listener). Giving up here was the "no
    // stream, no loading icon, nothing" of the report research/0044 answers.
    console.error(failure);
    showToast('Connection lost — reconnecting…', 'info');
    state.recoveryTimer = setTimeout(() => {
      state.recoveryTimer = 0;
      if (state.conversationId === conversationId && !state.stream && !state.watch) {
        recoverConversation(conversationId, error);
      }
    }, RECOVERY_RETRY_MS);
  } finally {
    state.recovering = false;
  }
}

/* Under the last thing in the conversation, which is the answer that broke or,
   if it said nothing, a place for one under its question. */
function showLastError(message) {
  const turn = el.turns.lastElementChild;
  if (!turn) return;
  let answer = turn.querySelector('.message-assistant');
  if (!answer) {
    answer = createLiveAnswer();
    settle(answer);
    addAnswer(answer, turn);
  }
  showTurnError(answer, message, () => retryAnswer(answer));
}

/**
 * Give up on a stream that cannot still be alive.
 *
 * Only called for events that mean the socket is definitely gone: a bfcache
 * restore rebuilt the page around a fetch that did not survive, or the network
 * came back, which it cannot do without having been away. A plain tab switch is
 * deliberately *not* one of them — the fetch survives that on a desktop, and
 * swapping a working stream for polling would only make the answer choppier.
 *
 * Aborting is all this does. The recovery itself belongs to `onFinish`, which
 * is the one place that knows the turn ended without completing, and doing it
 * here as well would reload the conversation twice.
 */
export function abandonDeadStream() {
  state.stream?.controller.abort();
}

/* Stop reading this tab's stream without stopping the turn: its handlers go
   quiet at once, and the connection is closed. The server keeps going either
   way on Cloud Run. */
export function detachStream() {
  if (!state.stream) return;
  const { controller } = state.stream;
  state.stream = null;
  controller.abort();
}

/**
 * Follow a turn this tab is not on the connection of, by polling its snapshot.
 *
 * The answer is written by another request - this tab's old one, or another
 * device's - quite possibly on another Cloud Run instance, so Firestore is the
 * only place both can see, and the running turn writes its answer there every
 * couple of seconds. Choppier than the stream, which is the price of not
 * holding a server thread per watcher. The turn's end shows up as the snapshot
 * disappearing, and the conversation is reloaded to show what was stored.
 * See research/0044.
 */
export function watchLiveTurn(conversationId, live) {
  const bubble = createLiveAnswer();
  addAnswer(bubble);
  updateLiveAnswer(bubble, live.segments);
  markLive(turnOf(bubble));
  state.watch = { conversationId, part: live.part, updatedAt: live.updated_at, bubble, timer: 0 };
  setGenerating(true);
  scheduleLivePoll(state.watch);
}

export function stopWatching() {
  if (!state.watch) return;
  clearTimeout(state.watch.timer);
  state.watch = null;
}

function scheduleLivePoll(watch) {
  watch.timer = setTimeout(() => pollLiveTurn(watch), LIVE_POLL_MS);
}

async function pollLiveTurn(watch) {
  if (state.watch !== watch) return;

  let live;
  try {
    const data = await api.getLiveTurn(watch.conversationId);
    live = data.live;
    if (state.watch === watch && data.name) updateName(watch.conversationId, data.name);
  } catch (error) {
    // Probably the same flaky network that sent us here. Keep asking; the
    // turn is still running whether or not we can see it.
    console.error(error);
    if (state.watch === watch) scheduleLivePoll(watch);
    return;
  }
  if (state.watch !== watch) return;

  // Over, or split by a follow-up: either way the conversation now holds
  // messages this bubble does not, and a reload is how to get them.
  if (!live || live.part !== watch.part) {
    try {
      await loadConversation(watch.conversationId, { preserveScroll: true });
    } catch (error) {
      console.error(error);
      // Nothing is being followed any more, so nothing is on offer to stop.
      setGenerating(false);
      showToast('Lost track of the answer. Reload to see the rest of it.');
    }
    return;
  }

  if (live.updated_at !== watch.updatedAt) {
    watch.updatedAt = live.updated_at;
    updateLiveAnswer(watch.bubble, live.segments);
  }
  scheduleLivePoll(watch);
}

// One submit path, two destinations: a new turn, or the turn already running.
// Which one it is has to be decided here rather than by the caller, because
// Enter, the button and the form all arrive through it.
export function submitComposer() {
  if (state.navigating) return;
  if (state.streaming) queueFollowUp();
  else send();
}
