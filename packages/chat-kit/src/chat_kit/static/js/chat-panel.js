/**
 * The files beside this conversation, and the project they belong to.
 */

import * as api from './api.js';
import { settings } from './composer.js';
import { el } from './dom.js';
import { renderFileTree } from './file-tree.js';
import { createPanel } from './panel.js';
import { setProjectExpanded } from './sidebar.js';
import { NEW_CONVERSATION, state } from './state.js';

export const panel = createPanel(el.panel, {
  onToggle: (open) => el.filesToggle.setAttribute('aria-expanded', String(open)),
});

export const closePanel = () => panel.close();

/* Point the header and the panel at the open chat's project. */
export function setProject(project) {
  state.project = project || null;
  const inProject = Boolean(state.project);
  // The open chat's project is shown open, so the chat is in view in the
  // sidebar - including a new one started from the project's page.
  if (inProject && !state.expanded.has(state.project.id)) {
    setProjectExpanded(state.project.id, true);
  }
  el.projectChip.hidden = !inProject;
  el.projectChip.textContent = inProject ? state.project.name : '';
  el.projectChip.href = inProject ? `/projects/${state.project.id}` : '#';
  el.projectChip.title = inProject ? 'Open the project page' : '';
}

/* A project's folder, or a chat's own workspace once it has the code environment. */
function workspace() {
  if (state.project) {
    const { id } = state.project;
    return {
      key: id,
      list: () => api.listProjectFiles(id),
      urlOf: (path) => api.projectFileUrl(id, path),
      empty: 'No files yet. Attach one to a message, or upload on the project page.',
    };
  }
  if (state.conversationId === NEW_CONVERSATION || !settings.codeEnabled) return null;
  const id = state.conversationId;
  return {
    key: id,
    list: () => api.listConversationFiles(id),
    urlOf: (path) => api.conversationFileUrl(id, path),
    empty: 'No files yet. Attach one, or ask for one to be made.',
  };
}

/** Files are offered wherever there is somewhere for them to be. */
export function syncFilesToggle() {
  el.filesToggle.hidden = !workspace();
}

async function fillFiles(container) {
  const from = workspace();
  if (!from) return;
  container.classList.add('file-tree');
  container.dataset.empty = from.empty;
  let items;
  try {
    ({ items } = await from.list());
  } catch (error) {
    console.error(error);
    return;
  }
  // Another conversation, or the panel moved on, while this was on its way.
  if (!container.isConnected || workspace()?.key !== from.key) return;
  renderFileTree(container, items, { key: from.key, urlOf: from.urlOf, onOpen: panel.openFile });
}

function toggleFiles() {
  if (panel.isOpen()) {
    panel.close();
    return;
  }
  let manage = null;
  if (state.project) {
    manage = document.createElement('a');
    manage.className = 'link-button';
    manage.href = `/projects/${state.project.id}`;
    manage.textContent = 'Manage';
  }
  panel.openList('Files', fillFiles, manage);
}

/* After a tool call, which may have written files: draw the list again, or re-read
   the open file so an edit shows as it happens. Debounced, because a turn can make
   several calls in a second. */
export function scheduleFilesRefresh() {
  if (!['list', 'file'].includes(panel.view())) return;
  clearTimeout(state.filesTimer);
  state.filesTimer = setTimeout(panel.refresh, 800);
}

el.form.addEventListener('settingschange', syncFilesToggle);
el.filesToggle.addEventListener('click', toggleFiles);

// A file card opens its file here. A modified click falls through to the link,
// which downloads, and the card's own button always does.
el.messages.addEventListener('click', (event) => {
  const card = event.target.closest('.file-card-open');
  if (!card || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const { name, path, bytes } = card.dataset;
  panel.openFile({ url: card.href, name, path, bytes: Number(bytes) });
});
