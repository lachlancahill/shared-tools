/**
 * The composer, and the settings a message is sent with (research/0075, D9, D10).
 *
 * `settings` is the one copy of them; `drawSettings` draws every control from it.
 * Only state that is not the default shows, as a chip; the rest waits in a menu.
 */

import * as api from './api.js';
import { saveChatDraft } from './chat-state.js';
import { el } from './dom.js';
import { describeBytes, formatTokens } from './format.js';
import { icon, iconButton } from './icons.js';
import { effortName, modelById, pageSettings } from './models.js';
import { NEW_CONVERSATION, state } from './state.js';
import { setStreaming } from './transcript.js';
import { showToast } from './ui.js';

// Attachment caps, mirrored from chat_kit/constants.py. The files go straight
// to GCS, so these are workspace and cost bounds now, not request bounds.
// Checked here as well as on the server so a refusal arrives as a sentence
// rather than as a failed upload. See research/0069.
const MAX_ATTACHMENTS = 10;
const MAX_ATTACHMENT_BYTES = 200_000_000;
const MAX_TOTAL_ATTACHMENT_BYTES = 200_000_000;
// The most a message's own words may be, typed and pasted together.
const MAX_MESSAGE_BYTES = 600_000;

// A paste this long becomes a file chip (D19). It is still the user's words, sent
// whole; a text box is only the wrong place to look at them.
const PASTE_CHARS = 4_000;
// Where the code environment would do better than reading: a very long text, or a
// table past what the model is shown of one that is a file (0074, R1).
const LONG_PASTE_CHARS = 100_000;
const LONG_DATA_CHARS = 20_000;

// Where the context meter turns red: a fifth of the room left is about when to
// start a new chat, rather than finding out from a refusal.
const CONTEXT_WARN_SHARE = 0.8;

const CODE_HINT = 'Runs code and works with large files. Slow to start';

export const settings = {
  modelId: pageSettings.model_id,
  // "" is no effort chosen, which sends nothing and is not the same as any level:
  // the server then sends the model's own default, or lets the provider decide
  // (research/0021).
  effort: '',
  temperature: pageSettings.temperature,
  systemPrompt: pageSettings.system_prompt,
  codeEnabled: false,
};

export const selectedModel = () => modelById(settings.modelId);

/* ------------------------------------------------------------------ settings */

let newChatSettings = pageSettings;

/** Take what a new chat starts with, once it is known (startup.js). */
export function useNewChatSettings(defaults) {
  newChatSettings = defaults;
  if (state.conversationId === NEW_CONVERSATION) useNewChatDefaults();
}

export function useNewChatDefaults() {
  useSettingsOf({ ...newChatSettings, effort: rememberedEffort(newChatSettings.model_id) });
}

/* The effort last sent on a model, "" (Default) for one never sent on. Levels differ
   between models, so each model keeps its own. */
const rememberedEffort = (modelId) => newChatSettings.efforts?.[modelId] ?? '';

/** Note the effort a message is sent with, as the server does, for the next chat on its model. */
export function rememberSentEffort() {
  newChatSettings = {
    ...newChatSettings,
    efforts: { ...newChatSettings.efforts, [settings.modelId]: settings.effort },
  };
}

/** Take a stored conversation's settings. */
export function useSettingsOf(conversation) {
  settings.modelId = conversation.model_id;
  settings.temperature = conversation.temperature;
  settings.systemPrompt = conversation.system_prompt;
  settings.codeEnabled = Boolean(conversation.code_enabled);
  // A stored effort the model no longer offers falls back to none chosen, which
  // is what the server does with it.
  settings.effort = selectedModel().efforts.includes(conversation.effort) ? conversation.effort : '';
  el.temperature.defaultValue = settings.temperature;
  el.systemPrompt.defaultValue = settings.systemPrompt;
  drawSettings();
}

let savingModel = false;

async function chooseModel(id) {
  if (state.starting || state.navigating || savingModel || id === settings.modelId) return;
  const conversationId = state.conversationId;
  const previous = { modelId: settings.modelId, effort: settings.effort };
  const previousDefault = newChatSettings.model_id;
  savingModel = true;
  newChatSettings = { ...newChatSettings, model_id: id };
  settings.modelId = id;
  // A model picked opens at the effort last used on it.
  const remembered = rememberedEffort(id);
  settings.effort = selectedModel().efforts.includes(remembered) ? remembered : '';
  drawSettings();
  warnIfImagesAreInvisible();
  try {
    await api.saveModel(id, conversationId === NEW_CONVERSATION ? null : conversationId);
  } catch (error) {
    console.error(error);
    newChatSettings.model_id = previousDefault;
    if (state.conversationId === conversationId) Object.assign(settings, previous);
    else if (state.conversationId === NEW_CONVERSATION) settings.modelId = previousDefault;
    drawSettings();
    showToast('Could not save the model choice. Try again.');
  } finally {
    // Only one write at a time, so a slower request cannot undo a newer choice.
    const focused = el.modelOptions.contains(document.activeElement);
    savingModel = false;
    drawModels();
    if (focused) el.modelOptions.querySelector('[aria-checked="true"]')?.focus();
  }
}

// A project's files are reached through tools, so a model without them could not
// see one, and the server refuses it.
const usable = (model) => !state.project || model.supports_tools;

/** Draw every control from `settings`, the open project and the model chosen. */
// The code environment is always on in a project, and in an app that says so for every
// conversation (shared-tools 0016 D5).
const codeFixed = () => Boolean(state.project) || pageSettings.code_always;

export function drawSettings() {
  if (codeFixed()) settings.codeEnabled = true;
  if (!usable(selectedModel())) {
    const other = pageSettings.models.find(usable);
    settings.modelId = other.id;
    settings.effort = '';
    showToast(`Switched to ${other.name}: a project needs a model that can use tools.`, 'info');
  }
  const model = selectedModel();

  el.modelName.textContent = model.name;
  const effort = settings.effort || model.default_effort;
  el.modelEffort.textContent = effort ? effortName(effort) : '';
  drawEfforts(model);
  drawModels();

  // The code environment is per conversation and off by default: its tools sit at
  // the front of the cached prompt prefix (research/0023). Always on in a project,
  // which is a workspace.
  el.codeItem.hidden = !pageSettings.code_available || pageSettings.code_always;
  el.codeItem.setAttribute('aria-checked', String(settings.codeEnabled));
  el.codeItem.setAttribute('aria-disabled', String(codeFixed()));
  el.codeHint.textContent = state.project ? 'Always on in a project' : CODE_HINT;
  el.codeChip.hidden = !settings.codeEnabled || pageSettings.code_always;
  el.codeChip.disabled = codeFixed();
  el.codeChip.title = state.project
    ? 'The code environment is always on in a project'
    : 'The model can run code. Press to turn off';

  // The skills a new chat was opened with: shown, so pressing it starts without them.
  const starting = state.conversationId === NEW_CONVERSATION ? state.startSkills : [];
  el.skillChip.hidden = !starting.length;
  el.skillNames.textContent = starting.map((name) => pageSettings.skill_titles[name] || name).join(', ');
  el.skillChip.title = 'This chat starts with these instructions loaded. Press to start without';

  // The newest reasoning models reject a temperature outright.
  el.temperature.disabled = !model.supports_temperature;
  el.temperatureRow.classList.toggle('disabled', !model.supports_temperature);
  el.temperatureHint.textContent = model.supports_temperature ? '' : `${model.name} does not take one`;
  el.temperature.value = settings.temperature;
  el.temperatureValue.textContent = settings.temperature;

  const prompt = currentPromptName();
  el.promptCurrent.textContent = prompt || 'Default';
  el.promptChip.hidden = !prompt;
  el.activePrompt.textContent = prompt;
  el.promptChip.title = `Prompt: ${prompt}`;
  if (el.systemPrompt.value !== settings.systemPrompt) el.systemPrompt.value = settings.systemPrompt;
  drawPromptOptions();

  drawAttachments();
  syncContextMeter();
  // Whether there are files to look at follows the code environment (chat-panel.js).
  el.form.dispatchEvent(new Event('settingschange'));
}

/* Only the levels measured for this model (research/0007), and the blank position
   ahead of them. The level the blank one sends is named; where there is none, what
   happens is the provider's decision, and it says that. */
function drawEfforts(model) {
  el.effortRow.hidden = !model.efforts.length;
  const option = (value, label) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.setAttribute('aria-pressed', String(settings.effort === value));
    button.addEventListener('click', () => {
      settings.effort = value;
      drawSettings();
      el.effortOptions.querySelector('[aria-pressed="true"]').focus();
    });
    return button;
  };
  el.effortOptions.replaceChildren(
    option('', 'Default'),
    ...model.efforts.map((level) => option(level, effortName(level))),
  );
  el.effortCaption.textContent = model.default_effort
    ? `Default: ${effortName(model.default_effort)}`
    : "Default: the provider's choice";
}

let showingAll = false;

function drawModels() {
  const first = pageSettings.models.filter((model) => model.featured || model.id === settings.modelId);
  const rest = pageSettings.models.filter((model) => !first.includes(model));
  const items = (showingAll ? [...first, ...rest] : first).map(modelItem);
  if (rest.length && !showingAll) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'menu-item';
    more.setAttribute('role', 'menuitem');
    const text = document.createElement('span');
    text.className = 'menu-text';
    text.textContent = 'More models';
    more.append(text, icon('chevron-down'));
    more.addEventListener('click', () => {
      showingAll = true;
      drawModels();
      el.modelOptions.children[first.length]?.focus();
    });
    items.push(more);
  }
  el.modelOptions.replaceChildren(...items);
}

const price = (value) => `$${value < 1 ? value.toFixed(2) : Number(value.toFixed(2))}`;

function modelItem(model) {
  const item = document.createElement('button');
  item.type = 'button';
  item.className = 'menu-item';
  item.setAttribute('role', 'menuitemradio');
  item.setAttribute('aria-checked', String(model.id === settings.modelId));
  item.setAttribute('aria-disabled', String(savingModel || !usable(model)));
  item.dataset.model = model.id;
  const text = document.createElement('span');
  text.className = 'menu-text';
  text.textContent = model.name;
  const blurb = document.createElement('small');
  blurb.textContent = usable(model) ? model.blurb : 'Cannot use tools, which a project needs';
  text.append(blurb);
  const cost = document.createElement('span');
  cost.className = 'menu-price';
  cost.textContent = `${price(model.prompt_price)} / ${price(model.completion_price)}`;
  cost.title = 'Per million tokens, in and out';
  const check = icon('check');
  check.classList.add('menu-check');
  item.append(text, cost, check);
  item.addEventListener('click', () => {
    if (!usable(model)) return;
    chooseModel(model.id);
    el.modelOptions.querySelector('[aria-checked="true"]').focus();
  });
  return item;
}

function setCode(on) {
  if (codeFixed()) return;
  settings.codeEnabled = on;
  drawSettings();
}

/* -------------------------------------------------------------------- prompts */

// "" for the built-in. Text is the source of truth, not a selection: what is sent
// is always the text, because a conversation stores what it was actually given.
function currentPromptName() {
  const text = settings.systemPrompt.trim();
  if (!text || text === pageSettings.builtin_system_prompt.trim()) return '';
  return state.prompts.find((prompt) => prompt.text.trim() === text)?.name || 'Custom prompt';
}

function drawPromptOptions() {
  const current = settings.systemPrompt.trim() || pageSettings.builtin_system_prompt.trim();
  const option = (name, text) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'option';
    button.textContent = name;
    button.setAttribute('aria-pressed', String(current === text.trim()));
    button.addEventListener('click', () => {
      settings.systemPrompt = text;
      drawSettings();
    });
    return button;
  };
  el.promptOptions.replaceChildren(
    option('Default', pageSettings.builtin_system_prompt),
    ...state.prompts.map((prompt) => option(prompt.name, prompt.text)),
  );
}

/* -------------------------------------------------------------- context meter */

/* Against the selected model: switching to one with a larger window empties the
   ring at once, which is the other way out of a full one. */
export function syncContextMeter() {
  const used = state.contextTokens;
  el.contextMeter.hidden = used === null;
  if (used === null) return;
  const model = selectedModel();
  const share = Math.min(used / model.context_room, 1);
  // Through the CSSOM: the stylesheet's dasharray would beat an SVG attribute.
  el.contextFill.style.strokeDasharray = `${(share * 100).toFixed(1)} 100`;
  el.contextMeter.classList.toggle('high', share >= CONTEXT_WARN_SHARE);
  const label = `Context: about ${formatTokens(used)} of ${formatTokens(model.context_room)} tokens `
    + `(${Math.round(share * 100)}%) on ${model.name}. When it is full, `
    + 'start a new chat or switch to a model with a larger window.';
  el.contextMeter.title = label;
  el.contextMeter.setAttribute('aria-label', label);
}

/* ------------------------------------------------------------ send and stop */

const hasDraft = () => Boolean(el.input.value.trim() || state.files.length || state.pastes.length);

/* Stop takes Send's place, and typing during a turn brings Send back as Queue
   beside it: the composer stays usable while the model works, because a second
   thought mid-answer is handed to the running turn rather than held on to. */
export function syncSend() {
  el.stop.hidden = !state.streaming;
  el.send.hidden = state.streaming && !hasDraft();
  el.send.disabled = state.starting || state.navigating || state.uploading || !hasDraft();
  const label = state.streaming ? 'Queue: send this to the answer in progress' : 'Send';
  el.send.title = label;
  el.send.setAttribute('aria-label', state.streaming ? 'Queue' : 'Send');
}

export function setGenerating(isGenerating) {
  state.streaming = isGenerating;
  // Edit and Try again are offered only between turns: a running one is writing
  // below the message they would replace, and the server refuses them too.
  el.messages.classList.toggle('generating', isGenerating);
  // The jump button is only offered while a turn is live, so the end of one takes
  // it away even though the reader has not moved.
  setStreaming(isGenerating);
  setStopping(false);
  syncSend();
}

export function setStopping(stopping) {
  el.stop.disabled = stopping;
  el.stop.title = stopping ? 'Stopping…' : 'Stop (Esc)';
  el.stop.setAttribute('aria-label', stopping ? 'Stopping' : 'Stop');
}

export function setNavigating(navigating) {
  state.navigating = navigating;
  document.body.toggleAttribute('data-navigating', navigating);
  syncSend();
}

/** Put `text` in the box, sized to it, with the caret after it. */
export function setDraft(text) {
  el.input.value = text;
  fitInput();
  el.input.setSelectionRange(text.length, text.length);
  syncSend();
  if (!text) saveChatDraft();
}

function fitInput() {
  el.input.style.height = 'auto';
  el.input.style.height = `${Math.min(el.input.scrollHeight, 240)}px`;
}

/* ------------------------------------------------------------- attachments */

// Files are held as File objects and uploaded only when the message is sent.
// Reading them on selection is what made attachments a race: the asynchronous
// read was not awaited, so pressing Enter promptly sent the message with
// state.files still empty and the file silently lost. Uploading at send time is
// awaited, and an abandoned draft leaves nothing in staging.
function addAttachments(fileList) {
  for (const file of fileList) {
    if (state.files.length >= MAX_ATTACHMENTS) {
      showToast(`At most ${MAX_ATTACHMENTS} files per message.`);
      break;
    }
    if (!file.size) {
      showToast(`${file.name} is empty.`);
      continue;
    }
    if (file.size > MAX_ATTACHMENT_BYTES) {
      showToast(`${file.name} is ${describeBytes(file.size)} — the limit is ${describeBytes(MAX_ATTACHMENT_BYTES)}.`);
      continue;
    }
    state.files.push(file);
  }
  drawAttachments();
  warnIfImagesAreInvisible();
}

/** Why this draft cannot be sent as it is, or "". */
export function draftProblem() {
  const total = state.files.reduce((sum, file) => sum + file.size, 0);
  if (total > MAX_TOTAL_ATTACHMENT_BYTES) {
    return `Attachments total ${describeBytes(total)} — the limit is ${describeBytes(MAX_TOTAL_ATTACHMENT_BYTES)}.`;
  }
  const encoder = new TextEncoder();
  const words = [el.input.value, ...state.pastes].reduce((sum, text) => sum + encoder.encode(text).length, 0);
  if (words > MAX_MESSAGE_BYTES) {
    return `This message is ${describeBytes(words)}, and the most one can hold is ${describeBytes(MAX_MESSAGE_BYTES)}. Attach the text as a file instead.`;
  }
  return '';
}

// Attaching a picture to a model that cannot see it is not an error - the
// server keeps the image and tells the model only the filename reached it - but
// it is almost never what the user meant, so say so while they can still switch.
function warnIfImagesAreInvisible() {
  const model = selectedModel();
  if (model.supports_images || !state.files.some((file) => file.type.startsWith('image/'))) return;
  showToast(
    `${model.name} cannot see images — pick another model or it will only be told one was attached.`,
    'info',
  );
}

/** One chip per file and long paste, each with its own way out. */
function drawAttachments() {
  el.attachmentList.replaceChildren(
    ...state.files.map((file) => {
      const chip = composerFile(file.type.startsWith('image/') ? 'image' : 'file-text', file.name, describeBytes(file.size));
      chip._file = file;
      chip.append(iconButton('x', `Remove ${file.name}`, () => {
        if (state.uploading) return;
        state.files = state.files.filter((other) => other !== file);
        drawAttachments();
      }));
      return chip;
    }),
    ...state.pastes.map(pasteChip),
  );
  syncSend();
}

function composerFile(iconName, name, note) {
  const chip = document.createElement('div');
  chip.className = 'composer-file';
  const text = document.createElement('span');
  text.className = 'composer-file-text';
  const title = document.createElement('span');
  title.className = 'composer-file-name';
  title.textContent = name;
  const small = document.createElement('small');
  small.textContent = note;
  text.append(title, small);
  chip.append(icon(iconName), text);
  return chip;
}

/** How far an upload has got, on the chip of the file it is about. */
export function showUploadProgress(file, fraction) {
  const chip = [...el.attachmentList.children].find((candidate) => candidate._file === file);
  if (!chip) return;
  chip.style.setProperty('--progress', fraction);
  chip.querySelector('small').textContent = fraction < 1 ? `Uploading ${Math.round(fraction * 100)}%` : 'Uploaded';
}

export function clearAttachments() {
  state.files = [];
  state.pastes = [];
  el.attachments.value = '';
  drawAttachments();
}

/* -------------------------------------------------------------- long pastes */

function pasteChip(text, index) {
  const name = `Pasted text${state.pastes.length > 1 ? ` ${index + 1}` : ''}`;
  const chip = composerFile('file-text', name, `${text.length.toLocaleString()} characters, sent whole`);
  const body = chip.querySelector('.composer-file-text');

  const back = document.createElement('button');
  back.type = 'button';
  back.className = 'link-button';
  back.textContent = 'Show in box';
  back.addEventListener('click', () => {
    state.pastes.splice(index, 1);
    drawAttachments();
    setDraft(el.input.value + text);
    el.input.focus();
  });
  body.append(back);

  // A choice, never automatic: it changes the tools in every request, and the
  // text is read whole either way (D19).
  const codeWouldHelp = text.length > LONG_PASTE_CHARS || (text.length > LONG_DATA_CHARS && looksLikeData(text));
  if (codeWouldHelp && pageSettings.code_available && !settings.codeEnabled && selectedModel().supports_tools) {
    const offer = document.createElement('small');
    offer.className = 'wrap';
    offer.textContent = 'Code can work on this exactly. ';
    const on = document.createElement('button');
    on.type = 'button';
    on.className = 'link-button';
    on.textContent = 'Turn on';
    on.addEventListener('click', () => setCode(true));
    offer.append(on);
    body.append(offer);
  }

  chip.append(iconButton('x', `Remove ${name}`, () => {
    state.pastes.splice(index, 1);
    drawAttachments();
  }));
  return chip;
}

/* Whether a paste is a table or JSON, near enough to offer code for it. The rule
   that decides anything is the server's (attachments._is_data). */
function looksLikeData(text) {
  if (/^\s*[{[]/.test(text)) return true;
  const lines = text.split('\n', 50).filter((line) => line.trim());
  return lines.length >= 5 && [',', '\t', ';', '|'].some((delimiter) => {
    const counts = lines.map((line) => line.split(delimiter).length - 1);
    return counts[0] && counts.filter((count) => count === counts[0]).length >= lines.length * 0.9;
  });
}

/* -------------------------------------------------------------------- events */

el.input.addEventListener('input', () => {
  fitInput();
  syncSend();
});

// A pasted screenshot is an attachment (research/0038), and a long paste a chip.
// While a turn runs a paste stays as text: the queue takes nothing else (0029).
el.input.addEventListener('paste', (event) => {
  const files = [...(event.clipboardData?.files || [])];
  if (files.length) {
    event.preventDefault();
    addAttachments(files);
    return;
  }
  const text = event.clipboardData?.getData('text/plain') || '';
  if (text.length < PASTE_CHARS || state.streaming || state.uploading) return;
  event.preventDefault();
  state.pastes.push(text);
  drawAttachments();
});

el.attachItem.addEventListener('click', () => {
  el.addMenu.hidePopover();
  el.attachments.click();
});
el.attachments.addEventListener('change', (event) => {
  addAttachments(event.target.files);
  el.input.focus();
});
el.codeItem.addEventListener('click', () => setCode(!settings.codeEnabled));
el.codeChip.addEventListener('click', () => setCode(false));
el.temperature.addEventListener('input', () => {
  settings.temperature = Number(el.temperature.value);
  el.temperatureValue.textContent = el.temperature.value;
});
el.modelMenu.addEventListener('toggle', (event) => {
  if (event.newState === 'closed') showingAll = false;
  else drawModels();
});
el.contextMeter.addEventListener('click', () => showToast(el.contextMeter.title, 'info'));

function openPromptDialog() {
  el.addMenu.hidePopover();
  el.promptDialog.showModal();
}
el.promptItem.addEventListener('click', openPromptDialog);
el.promptChip.addEventListener('click', openPromptDialog);
el.skillChip.addEventListener('click', () => {
  state.startSkills = [];
  drawSettings();
});
el.systemPrompt.addEventListener('input', () => {
  settings.systemPrompt = el.systemPrompt.value;
  drawSettings();
});

// Dropping files anywhere on the conversation attaches them.
el.main.addEventListener('dragover', (event) => {
  event.preventDefault();
  if (event.dataTransfer.types.includes('Files')) el.main.classList.add('dropping');
});
el.main.addEventListener('dragleave', (event) => {
  if (!el.main.contains(event.relatedTarget)) el.main.classList.remove('dropping');
});
el.main.addEventListener('drop', (event) => {
  event.preventDefault();
  el.main.classList.remove('dropping');
  if (event.dataTransfer.files.length) addAttachments(event.dataTransfer.files);
});
