/**
 * What the page knows, in one object the chat modules share.
 */

export const NEW_CONVERSATION = 'new';

// Touch keyboards have no Shift+Enter, so there Enter is a newline and the Send
// button sends - the convention every phone messaging app follows. Decided once
// from the primary input, which is what the keyboard on screen follows.
export const ENTER_MAKES_NEWLINE = matchMedia('(hover: none) and (pointer: coarse)').matches;

// The modifier each platform's own shortcuts use: ⌘ on Apple keyboards, Ctrl
// everywhere else.
export const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform);

// Where the sidebar is a drawer. Mirrors the narrow block in chat.css.
export const NARROW_SCREEN = matchMedia('(max-width: 800px)');

export const state = {
  conversationId: NEW_CONVERSATION,
  // The turn this tab is reading off its own connection, as { controller }, or
  // null. Every handler of a stream checks it is still *the* stream before
  // touching anything, because a stream can be left behind - the user opened
  // another conversation - and keeps delivering frames for a moment after.
  stream: null,
  // A turn this tab is following without being on its connection, or null:
  // { conversationId, part, updatedAt, bubble, timer }. Set when a conversation
  // is opened mid-turn - after a lost connection, a reload, on another device.
  // See research/0044.
  watch: null,
  files: [],
  // Long pastes waiting to be sent with the message, as text (research/0075, D19).
  pastes: [],
  // True while the files for the message are being uploaded. It is not a turn
  // yet, so the composer must not offer Queue or Stop, and a second Send must
  // not start a second upload.
  uploading: false,
  // Estimated tokens the next turn starts from (turn.estimate_tokens), or null
  // on a new chat. Set on load and by each `done`.
  contextTokens: null,
  // `updated_at` of the last sidebar row loaded; null once the list is exhausted.
  sidebarCursor: null,
  loadingMore: false,
  // Bumped by every conversation load, so a slow response that lost the race
  // to a later click is dropped instead of replacing what the user chose.
  loadToken: 0,
  // True until the user's own settings have arrived (startup.js). Nothing is sent
  // before then: it would go out with the wrong model and prompt.
  starting: true,
  // Skills a new chat starts with, from a page that opened it for a purpose
  // (`/?skill=<name>`, shared-tools 0010). Sent with its first message only.
  startSkills: [],
  // The name an app gave the chat it started (shared-tools 0018); '' leaves it to the
  // namer. Like the skills, sent with the first message only.
  startTitle: '',
  // No send until navigation has resolved the project and conversation settings.
  navigating: true,
  sidebarToken: 0,
  // The user's saved prompts, loaded once. The picker sets the textarea from
  // these; what is sent is always the textarea, never the id, because a
  // conversation stores the text it was actually given.
  prompts: [],
  // Mirrors the send/stop buttons: a live turn offers the jump-to-latest
  // button, a finished one does not.
  streaming: false,
  // Follow-ups typed while a turn was running and not yet seen delivered, as
  // { id, text, bubble }, oldest first. `id` arrives with the queue endpoint's
  // answer and is what the stored message carries as `queue_id` - so after a
  // reload this tab can tell exactly which of them the turn took. See
  // research/0029 and 0044.
  queued: [],
  // Guards against two recoveries running at once - onFinish and a bfcache
  // restore can both decide the stream is dead within a few milliseconds.
  recovering: false,
  // The retry of a recovery that could not reach the server, while one is
  // waiting to happen.
  recoveryTimer: 0,
  // Whether the abort about to arrive is this tab letting go of a stream it
  // asked to stop. A Stop normally ends with the turn's `done` frame; this is
  // for a turn that had already ended, or did not confirm in STOP_GRACE_MS.
  stopping: false,
  toastTimer: 0,
  // The project of the conversation on screen, or of the new chat being written
  // in one, as { id, name } - or null. A conversation's project is fixed when it
  // is created (research/0052), so this only ever changes by opening another.
  project: null,
  // Which projects are expanded in the sidebar, by id. Expanding one fetches its
  // chats; collapsed is the default, so the chat list stays where it was.
  expanded: new Set(),
  filesTimer: 0,
};
