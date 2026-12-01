/**
 * One project's home: start a chat, its chats, files, instructions, export, delete.
 *
 * No autosave on the instructions, for the prompt editor's reason - they are a
 * system prompt, written in passes. Deleting is the one confirmed action in the
 * app: a chat deletes on a click (research/0009), a project holds a year of work
 * (research/0052), so its name has to be typed first.
 */

import * as api from './api.js';
import { renderFileTree, revealPaths } from './file-tree.js';
import { describeBytes } from './format.js';
import { createPanel } from './panel.js';
import { chatUrl } from './paths.js';
import { leaveDraft } from './storage.js';
import { uploadFile } from './upload.js';

const page = document.querySelector('.project-page');
const PROJECT_ID = page.dataset.projectId;
const MAX_UPLOAD_BYTES = Number(page.dataset.maxUploadBytes);
const MAX_TOTAL_UPLOAD_BYTES = Number(page.dataset.maxTotalUploadBytes);

const el = {
  title: document.getElementById('page-title'),
  name: document.getElementById('project-name'),
  rename: document.getElementById('project-rename'),
  instructions: document.getElementById('project-instructions'),
  saveInstructions: document.getElementById('instructions-save'),
  fileInput: document.getElementById('file-input'),
  tidy: document.getElementById('files-tidy'),
  files: document.getElementById('file-list'),
  dashboards: document.getElementById('dashboards'),
  dashboardList: document.getElementById('dashboard-list'),
  chats: document.getElementById('chat-list'),
  composer: document.getElementById('project-composer'),
  message: document.getElementById('project-message'),
  confirm: document.getElementById('delete-confirm'),
  remove: document.getElementById('project-delete'),
  toast: document.getElementById('toast'),
};

// No conversation to sit beside here, so a file always covers the page.
const panel = createPanel(document.getElementById('panel'), { alwaysExpanded: true });

let projectName = el.name.value;
let toastTimer = 0;

function showToast(message, tone = 'error') {
  el.toast.textContent = message;
  el.toast.dataset.tone = tone;
  el.toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.toast.hidden = true; }, 4000);
}

/* ------------------------------------------------------------------ name */

async function rename() {
  const name = el.name.value.trim();
  if (!name || name === projectName) return;
  try {
    const project = await api.updateProject(PROJECT_ID, { name });
    projectName = project.name;
    el.name.defaultValue = project.name;
    el.title.textContent = project.name;
    document.title = `${project.name} · Project`;
    el.confirm.placeholder = `Type “${project.name}” to confirm`;
    syncDelete();
    showToast('Renamed.', 'info');
  } catch (error) {
    console.error(error);
    showToast('Could not rename the project.');
  }
}

/* ---------------------------------------------------------- instructions */

async function saveInstructions() {
  el.saveInstructions.disabled = true;
  const instructions = el.instructions.value;
  try {
    await api.updateProject(PROJECT_ID, { instructions });
    el.instructions.defaultValue = instructions;
    showToast('Saved. New chats in this project will use them.', 'info');
  } catch (error) {
    console.error(error);
    showToast('Could not save the instructions.');
  } finally {
    el.saveInstructions.disabled = false;
  }
}

/* ----------------------------------------------------------------- files */

async function refreshFiles() {
  let items;
  try {
    ({ items } = await api.listProjectFiles(PROJECT_ID));
  } catch (error) {
    console.error(error);
    showToast('Could not list the files.');
    return;
  }
  renderFileTree(el.files, items, {
    key: PROJECT_ID,
    urlOf: (path) => api.projectFileUrl(PROJECT_ID, path),
    onDelete: deleteFile,
    onOpen: panel.openFile,
  });
  renderDashboards(items);
}

// The deterministic half of research/0070: empty files and runtime caches only,
// never a source or an output. The server refuses while a turn is running.
async function tidyFiles() {
  el.tidy.disabled = true;
  el.tidy.textContent = 'Tidying…';
  try {
    const { removed } = await api.tidyProjectFiles(PROJECT_ID);
    showToast(
      removed ? `Removed ${removed} file${removed === 1 ? '' : 's'}.` : 'Nothing to tidy.',
      'info',
    );
  } catch (error) {
    console.error(error);
    showToast('Could not tidy the files. Try again when the project is idle.');
  } finally {
    el.tidy.disabled = false;
    el.tidy.textContent = 'Tidy up';
    refreshFiles();
  }
}

/* ------------------------------------------------------------ dashboards */

// The same rule as `dashboards.name_of` on the server: one flat folder, one-word
// names. A page anywhere else is an ordinary file, and downloads.
const DASHBOARD_PATH = /^dashboards\/([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.html$/;

// Each one opens in a tab of its own, where it is still sandboxed by the policy
// it is served under. Read off the file list rather than asked for, because the
// file list is already here and a dashboard is nothing more than its file.
function renderDashboards(files) {
  const names = files.map((file) => DASHBOARD_PATH.exec(file.path)?.[1]).filter(Boolean);
  el.dashboards.hidden = !names.length;
  el.dashboardList.replaceChildren(
    ...names.map((name) => {
      const link = document.createElement('a');
      link.href = `/dashboards/p/${encodeURIComponent(PROJECT_ID)}/${encodeURIComponent(name)}`;
      link.target = '_blank';
      link.rel = 'noopener';
      // As `dashboards.title` names it on the server: "savings-plan" is "Savings plan".
      const words = name.replace(/[-_]+/g, ' ').trim();
      link.textContent = words.charAt(0).toUpperCase() + words.slice(1);
      return link;
    }),
  );
}

// A single file is a click, like a chat: the project-wide delete is the one that
// asks. The row is already gone; the refresh redraws the folder sizes, and puts
// the file back if the delete failed.
async function deleteFile(path) {
  try {
    await api.deleteProjectFile(PROJECT_ID, path);
  } catch (error) {
    console.error(error);
    showToast(`Could not delete ${path}.`);
  }
  refreshFiles();
}

async function upload(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  const tooBig = files.find((file) => file.size > MAX_UPLOAD_BYTES);
  if (tooBig) {
    showToast(`${tooBig.name} is ${describeBytes(tooBig.size)}, over the ${describeBytes(MAX_UPLOAD_BYTES)} limit.`);
    return;
  }
  const empty = files.find((file) => !file.size);
  if (empty) {
    showToast(`${empty.name} is empty.`);
    return;
  }
  const total = files.reduce((sum, file) => sum + file.size, 0);
  if (total > MAX_TOTAL_UPLOAD_BYTES) {
    showToast(`Those files total ${describeBytes(total)}, over the ${describeBytes(MAX_TOTAL_UPLOAD_BYTES)} limit.`);
    return;
  }
  showToast(`Uploading ${files.length} file${files.length === 1 ? '' : 's'}…`, 'info');
  try {
    const refs = [];
    let shown = -1;
    for (const file of files) {
      const session = await api.createUpload(file.name, file.size);
      if (session.mode !== 'direct') {
        throw new Error('This deployment cannot upload files directly.');
      }
      await uploadFile(file, session.url, (fraction) => {
        const percent = Math.round(fraction * 100);
        if (percent === shown) return;
        shown = percent;
        showToast(`Uploading ${file.name} — ${percent}%`, 'info');
      });
      refs.push({ name: file.name, upload_id: session.upload_id });
    }
    const { items } = await api.commitProjectFiles(PROJECT_ID, refs);
    revealPaths(PROJECT_ID, items.map((file) => file.path));
    showToast('Uploaded.', 'info');
  } catch (error) {
    console.error(error);
    showToast(error.message);
  } finally {
    el.fileInput.value = '';
    refreshFiles();
  }
}

/* ----------------------------------------------------------------- chats */

async function refreshChats() {
  let items;
  try {
    ({ items } = await api.listProjectConversations(PROJECT_ID));
  } catch (error) {
    console.error(error);
    return;
  }
  el.chats.replaceChildren(
    ...items.map((chat) => {
      const link = document.createElement('a');
      link.href = chatUrl({ c: chat.id });
      link.textContent = chat.name;
      return link;
    }),
  );
}

/* The message typed here is handed to the chat page, which sends it as the first in
   a new chat in this project - with the model and settings last used, all of which
   are its business and not this page's. */
el.composer.addEventListener('submit', (event) => {
  event.preventDefault();
  const text = el.message.value.trim();
  if (text) {
    leaveDraft(PROJECT_ID, text);
    el.message.value = '';
  }
  window.location.href = chatUrl({ p: PROJECT_ID });
});
el.message.addEventListener('keydown', (event) => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
  if (matchMedia('(hover: none) and (pointer: coarse)').matches) return;
  event.preventDefault();
  el.composer.requestSubmit();
});

/* ---------------------------------------------------------------- delete */

function syncDelete() {
  el.remove.disabled = el.confirm.value.trim() !== projectName;
}

async function deleteProject() {
  el.remove.disabled = true;
  el.remove.textContent = 'Deleting…';
  try {
    await api.deleteProject(PROJECT_ID, el.confirm.value.trim());
    window.location.href = chatUrl();
  } catch (error) {
    console.error(error);
    showToast('Could not delete the project. Nothing you can see has gone; try again.');
    el.remove.textContent = 'Delete project';
    syncDelete();
  }
}

/* ---------------------------------------------------------------- events */

el.rename.addEventListener('click', rename);
el.name.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') rename();
});
el.saveInstructions.addEventListener('click', saveInstructions);
document.getElementById('tool-groups-save')?.addEventListener('click', async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api.updateProject(PROJECT_ID, {
      tool_groups: [...document.querySelectorAll('[data-tool-group]:checked')].map(
        (box) => box.dataset.toolGroup,
      ),
    });
    showToast('Saved. Start a new chat to use the change.', 'info');
  } catch (error) {
    console.error(error);
    showToast('Could not save the research tools.');
  } finally {
    button.disabled = false;
  }
});
el.fileInput.addEventListener('change', (event) => upload(event.target.files));
el.tidy.addEventListener('click', tidyFiles);
el.files.addEventListener('dragover', (event) => event.preventDefault());
el.files.addEventListener('drop', (event) => {
  event.preventDefault();
  upload(event.dataTransfer.files);
});
el.confirm.addEventListener('input', syncDelete);
el.remove.addEventListener('click', deleteProject);
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') panel.close();
});

refreshFiles();
refreshChats();
