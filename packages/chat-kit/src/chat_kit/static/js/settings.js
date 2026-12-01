/**
 * Settings: "About you", the prompt library, the theme.
 *
 * One prompt is open at a time. The list is the navigation, the right-hand pane is
 * the whole editor, and there is no autosave - a system prompt is something people
 * edit in passes, and a half-finished sentence saving itself is worse than a Save
 * button.
 */

import * as api from './api.js';
import { address, beforeLeaving, restoreFields, saveFields } from './page-state.js';

const el = {
  list: document.getElementById('prompt-list'),
  name: document.getElementById('prompt-name'),
  text: document.getElementById('prompt-text'),
  save: document.getElementById('prompt-save'),
  remove: document.getElementById('prompt-delete'),
  create: document.getElementById('prompt-new'),
  toast: document.getElementById('toast'),
  profile: document.getElementById('profile-text'),
  profileCount: document.getElementById('profile-count'),
  profileSave: document.getElementById('profile-save'),
};

// The prompt currently open, or null for an unsaved new one.
let openId = null;
let editorAddress = '';
const editorFields = [el.name, el.text];

function saveEditor() {
  if (editorAddress) saveFields(`prompt-editor:${editorAddress}`, editorFields);
}
beforeLeaving(saveEditor);

function showToast(message, tone = 'error') {
  el.toast.textContent = message;
  el.toast.dataset.tone = tone;
  el.toast.hidden = false;
  setTimeout(() => { el.toast.hidden = true; }, 4000);
}

function highlight() {
  el.list.querySelectorAll('.prompt-item').forEach((item) => {
    item.setAttribute('aria-current', String(item.dataset.id === openId));
  });
  el.remove.hidden = openId === null;
}

async function refreshList() {
  const { items } = await api.listPrompts();
  el.list.replaceChildren(
    ...items.map((prompt) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'prompt-item';
      button.dataset.id = prompt.id;
      button.textContent = prompt.name;
      button.addEventListener('click', () => open(prompt));
      return button;
    }),
  );
  highlight();
  return items;
}

function open(prompt) {
  saveEditor();
  openId = prompt?.id ?? null;
  const url = new URL(location.href);
  if (openId === null) url.searchParams.delete('prompt');
  else url.searchParams.set('prompt', openId);
  if (url.href !== location.href) history.replaceState(null, '', url);
  editorAddress = address();
  el.name.defaultValue = el.name.value = prompt?.name ?? '';
  el.text.defaultValue = el.text.value = prompt?.text ?? '';
  restoreFields(`prompt-editor:${editorAddress}`, editorFields);
  el.name.disabled = el.text.disabled = el.save.disabled = false;
  highlight();
}

function startNew() {
  open(null);
  el.name.focus();
}

async function save() {
  if (el.save.disabled) return;
  const editing = editorAddress;
  const name = el.name.value.trim();
  if (!name) {
    showToast('Give the prompt a name first.');
    el.name.focus();
    return;
  }

  let saved;
  try {
    saved = openId === null
      ? await api.createPrompt(name, el.text.value)
      : await api.updatePrompt(openId, { name, text: el.text.value });
  } catch (error) {
    // A failed save is the one error on this page worth interrupting for: the
    // text only exists in the textarea until it succeeds.
    showToast('Could not save that prompt.');
    console.error(error);
    return;
  }

  // The old address's draft was sent; the server's copy is now the baseline.
  if (editorAddress === editing) {
    el.name.defaultValue = el.name.value = saved.name;
    el.text.defaultValue = el.text.value = saved.text;
    open(saved);
  }
  await refreshList();
  showToast('Saved.', 'info');
}

async function remove() {
  if (openId === null) return;
  const id = openId;
  try {
    await api.deletePrompt(id);
  } catch (error) {
    showToast('Could not delete that prompt.');
    console.error(error);
  }
  if (openId === id) {
    el.name.value = el.name.defaultValue;
    el.text.value = el.text.defaultValue;
    startNew();
  }
  refreshList();
}

/* "About you": one field, saved with its own button, like a prompt. */

function countProfile() {
  el.profileCount.textContent =
    `${el.profile.value.length.toLocaleString()} / ${el.profile.maxLength.toLocaleString()}`;
}

async function saveProfile() {
  try {
    const { profile } = await api.saveProfile(el.profile.value);
    el.profile.defaultValue = el.profile.value = profile;
  } catch (error) {
    showToast(`Could not save About you. ${error.message}`);
    console.error(error);
    return;
  }
  countProfile();
  showToast('Saved. New messages in every chat will see it.', 'info');
}

el.profile.addEventListener('input', countProfile);
el.profileSave.addEventListener('click', saveProfile);
countProfile();

el.save.addEventListener('click', save);
el.create.addEventListener('click', startNew);
el.remove.addEventListener('click', remove);

// Ctrl/Cmd+S is what people press in a text editor, and this is a text editor.
document.addEventListener('keydown', (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key === 's') {
    event.preventDefault();
    if (document.activeElement === el.profile) saveProfile();
    else save();
  }
});

const requested = new URLSearchParams(location.search).get('prompt');
refreshList().then((items) => {
  if (!editorAddress) open(items.find((prompt) => prompt.id === requested));
}).catch((error) => {
  console.error(error);
  showToast('Could not load saved prompts.');
});
