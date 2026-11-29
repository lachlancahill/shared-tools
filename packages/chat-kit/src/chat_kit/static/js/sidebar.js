/**
 * The sidebar: chats, projects, and their names.
 */

import * as api from './api.js';
import { loadConversation, openConversation, setTitle } from './conversation.js';
import { el } from './dom.js';
import { icon, iconButton } from './icons.js';
import { attachMenu } from './menu.js';
import { closeDrawer } from './shell.js';
import { NEW_CONVERSATION, state } from './state.js';
import { dropNames, forgetName, renameInSearch } from './search-names.js';
import { read, write } from './storage.js';
import { askForName, showToast } from './ui.js';

export function highlightActive() {
  document.querySelectorAll('.sidebar .conversation-item').forEach((item) => {
    item.classList.toggle('active', item.dataset.id === state.conversationId);
  });
}

// Reloads the sidebar from the top, discarding any pages already loaded. Called
// whenever the list itself changes (new chat, rename, delete, auto-title).
export async function refreshSidebar() {
  const token = ++state.sidebarToken;
  let page;
  try {
    page = await api.listConversations();
  } catch (error) {
    // Keep the existing rows, especially a new one just announced by meta.
    console.error(error);
    return;
  }
  if (token === state.sidebarToken) drawConversations(page);
}

/** Draw the first page of chats. */
export function drawConversations({ items, next_cursor: next }) {
  state.sidebarCursor = next;
  // The sentinel is a child of the scroll container, so it has to survive the
  // replace and stay last.
  el.sidebar.replaceChildren(...items.map(buildSidebarItem), el.sentinel);
  syncSentinel();
  highlightActive();
}

// Appends the next page above the sentinel, leaving what is on screen in place.
async function loadMoreConversations() {
  if (!state.sidebarCursor || state.loadingMore) return;
  state.loadingMore = true;
  const token = state.sidebarToken;
  try {
    const { items, next_cursor: next } = await api.listConversations(state.sidebarCursor);
    if (token !== state.sidebarToken) return;
    state.sidebarCursor = next;
    el.sentinel.before(...items.map(buildSidebarItem));
    highlightActive();
  } catch (error) {
    // Leave the cursor untouched so scrolling can retry rather than silently
    // truncating the list.
    showToast('Could not load older chats');
    console.error(error);
  } finally {
    state.loadingMore = false;
    syncSentinel();
    // A page that does not fill the scroll container leaves the sentinel still
    // in view, and an unchanged intersection does not fire the observer again.
    // Re-observing re-evaluates it, so a tall window keeps loading instead of
    // stopping one page in.
    if (state.sidebarCursor) {
      sidebarObserver.unobserve(el.sentinel);
      sidebarObserver.observe(el.sentinel);
    }
  }
}

function syncSentinel() {
  el.sentinel.hidden = !state.sidebarCursor;
}

// Scrolling the sentinel into view loads the next page. rootMargin starts the
// fetch a little before it is actually reached, so the list rarely visibly
// stalls; observing inside the scroll container means this is driven by the
// conversation list's own scroll, not the page's.
const sidebarObserver = new IntersectionObserver(
  (entries) => {
    if (entries.some((entry) => entry.isIntersecting)) loadMoreConversations();
  },
  { root: el.sidebarScroll, rootMargin: '200px' },
);
sidebarObserver.observe(el.sentinel);

/* One row: the name, and one "…" that takes no room until the row is pointed at,
   focused or open. Holding Shift turns it into a trash can (research/0075, D8). */
function buildSidebarItem({ id, name }) {
  const item = document.createElement('div');
  item.className = 'conversation-item';
  item.dataset.id = id;

  const label = document.createElement('button');
  label.className = 'conversation-name';
  label.type = 'button';
  label.textContent = name;
  label.addEventListener('click', () => {
    closeDrawer();
    // Already open: reloading it would only swap a live stream for a poll.
    if (id === state.conversationId) return;
    openConversation(id, { push: true });
  });

  const more = iconButton('ellipsis', `Options for ${name}`);
  more.classList.add('more');
  more.title = 'Options. Hold Shift to delete';
  more.append(icon('trash-2'));
  more.addEventListener('click', (event) => {
    if (!event.shiftKey) return;
    event.preventDefault();
    removeConversation(id);
  });
  attachMenu(more, `Options for ${name}`, () => chatMenu(id, { after: label, hide: label }));
  item.append(label, more);
  return item;
}

/** What can be done with a chat, from its row or from the header. */
export function chatMenu(id, place) {
  return [
    { icon: 'pencil', label: 'Rename', run: () => rename(id, place) },
    { icon: 'trash-2', label: 'Delete', danger: true, run: () => removeConversation(id) },
  ];
}

async function rename(id, place) {
  const previous = place.hide.textContent.trim();
  const next = await askForName({ ...place, value: previous, label: 'Chat name', maxLength: 200 });
  if (!next) return;
  // Ignore an automatic title response already on its way to this tab. The
  // server also protects the saved name, but that cannot recall an old reply.
  nameVersions.set(id, (nameVersions.get(id) || 0) + 1);
  // Shown at once, put back if the server says no.
  updateName(id, next);
  try {
    await api.renameConversation(id, next);
    refreshLists();
  } catch (error) {
    console.error(error);
    updateName(id, previous);
    showToast('Could not rename that chat.');
  }
}

/**
 * Delete a conversation immediately, without confirming and without waiting.
 *
 * Three things make a run of deletions keep up with clicking: Shift makes it one
 * press, there is no confirm dialog, and the row is removed before the request
 * rather than after it, so the next press lands on a list that has already moved. The sidebar is not
 * refetched on success either - that was a 100-row query per delete, to
 * reproduce a list we can correct locally.
 *
 * The cost of dropping the confirmation is that a misclick is unrecoverable.
 * That is deliberate: the dialog was paid on every intentional delete, which is
 * nearly all of them.
 */
async function removeConversation(id) {
  document.querySelectorAll('.sidebar .conversation-item').forEach((row) => {
    if (row.dataset.id === id) row.remove();
  });
  forgetName(id);
  // Deleting a project's chat leaves you in that project, ready for the next one.
  if (state.conversationId === id) loadConversation(NEW_CONVERSATION, { project: state.project });

  try {
    await api.deleteConversation(id);
  } catch (error) {
    // The row is already gone from the DOM, so recovery has to come from the
    // server's copy rather than by re-inserting what we removed.
    showToast('Could not delete that chat');
    console.error(error);
    refreshSidebar();
  }
}

// Naming requests are not owned by the displayed stream: navigating away must
// not cancel them. Firestore claims one call across tabs/instances (0064).
const namingRequests = new Set();
const nameVersions = new Map();

export async function refineName(id) {
  if (namingRequests.has(id)) return;
  namingRequests.add(id);
  const version = nameVersions.get(id) || 0;
  try {
    const { name } = await api.nameConversation(id);
    if ((nameVersions.get(id) || 0) === version) updateName(id, name);
    refreshLists();
  } catch (error) {
    // Naming is cosmetic; the saved opening words remain useful on failure.
    console.error(error);
  } finally {
    namingRequests.delete(id);
  }
}

export function updateName(id, name) {
  document.querySelectorAll('.sidebar .conversation-item').forEach((item) => {
    if (item.dataset.id === id) item.querySelector('.conversation-name').textContent = name;
  });
  if (id === state.conversationId) setTitle(name);
  renameInSearch(id, name);
}

export function showNewConversation({ conversation_id: id, name }, projectId) {
  const container = projectId
    ? el.projectList?.querySelector(`.project-item[data-id="${projectId}"] .project-chats`)
    : el.sidebar;
  if (!container || [...container.children].some((item) => item.dataset.id === id)) return;
  const row = buildSidebarItem({ id, name });
  const start = container.querySelector('.project-new-chat');
  if (start) start.after(row);
  else container.prepend(row);
  highlightActive();
}

/* A project is a folder that outlives the conversation (research/0052). In the
   chat view it shows in three places: the sidebar's Projects group, the header
   naming the open chat's project, and the panel beside it. The project's own page
   is where it is named, described, filled and deleted. */

// The sidebar list and whichever project lists are open, after something in
// them changed - a new chat, a title, a rename.
export function refreshLists() {
  dropNames();
  refreshSidebar();
  for (const id of state.expanded) refreshProjectChats(id);
}

export async function refreshProjects() {
  if (!el.projectList) return;
  let items;
  try {
    ({ items } = await api.listProjects());
  } catch (error) {
    console.error(error);
    return;
  }
  drawProjects(items);
}

export function drawProjects(items) {
  if (!el.projectList) return;
  el.projectList.replaceChildren(...items.map(buildProjectItem));
  if (!items.length) {
    const hint = document.createElement('p');
    hint.className = 'project-empty';
    hint.textContent = 'Keep files and notes across chats.';
    el.projectList.appendChild(hint);
  }
  for (const id of state.expanded) refreshProjectChats(id);
}

function buildProjectItem(project) {
  const group = document.createElement('div');
  group.className = 'project-item';
  group.dataset.id = project.id;

  const row = document.createElement('div');
  row.className = 'conversation-item project-row';

  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'conversation-name project-toggle';
  toggle.append(icon('chevron-right'), project.name);
  toggle.setAttribute('aria-expanded', String(state.expanded.has(project.id)));
  toggle.addEventListener('click', () => {
    setProjectExpanded(project.id, !state.expanded.has(project.id));
  });
  row.appendChild(toggle);

  const page = document.createElement('a');
  page.className = 'icon-button more';
  page.href = `/projects/${project.id}`;
  page.title = 'Project page: files, instructions, delete';
  page.setAttribute('aria-label', `${project.name}: project page`);
  page.append(icon('settings'));
  row.appendChild(page);
  group.appendChild(row);

  const chats = document.createElement('div');
  chats.className = 'project-chats';
  chats.hidden = !state.expanded.has(project.id);
  group.appendChild(chats);
  return group;
}

// Open or close a project's group in the sidebar, loading its chats as it opens.
// A group not drawn yet is drawn from `state.expanded` by refreshProjects.
export function setProjectExpanded(projectId, open) {
  if (open) state.expanded.add(projectId);
  else state.expanded.delete(projectId);
  const group = el.projectList?.querySelector(`.project-item[data-id="${projectId}"]`);
  if (!group) return;
  group.querySelector('.project-toggle').setAttribute('aria-expanded', String(open));
  group.querySelector('.project-chats').hidden = !open;
  if (open) refreshProjectChats(projectId);
}

async function refreshProjectChats(projectId) {
  const group = el.projectList?.querySelector(`.project-item[data-id="${projectId}"]`);
  if (!group) return;
  const container = group.querySelector('.project-chats');
  const token = {};
  container._loadToken = token;
  const name = group.querySelector('.project-toggle').textContent;

  const start = document.createElement('button');
  start.type = 'button';
  start.className = 'project-new-chat';
  start.textContent = 'New chat';
  start.addEventListener('click', () => {
    closeDrawer();
    openConversation(NEW_CONVERSATION, { push: true, project: { id: projectId, name } });
    el.input.focus();
  });

  let items = [];
  try {
    ({ items } = await api.listProjectConversations(projectId));
  } catch (error) {
    console.error(error);
    return;
  }
  if (!container.isConnected || container._loadToken !== token) return;
  container.replaceChildren(start, ...items.map(buildSidebarItem));
  highlightActive();
}

export async function createProject() {
  const name = await askForName({
    after: el.newProject.closest('.row-group'),
    label: 'Project name',
    maxLength: 80,
  });
  if (!name) return;
  try {
    const project = await api.createProject(name);
    // Its page first: that is where its instructions and first files go.
    window.location.href = `/projects/${project.id}`;
  } catch (error) {
    console.error(error);
    showToast('Could not create the project.');
  }
}

let usageCap = 0;

/**
 * The bar's menu, once who this is has arrived: this page reads no database, so the
 * bar is drawn without them (nav.py).
 */
export function showAccount(user) {
  usageCap = user.usage_cap;
  el.avatar.textContent = user.username.slice(0, 1).toUpperCase();
  el.accountName.textContent = user.username;
  for (const link of document.querySelectorAll('[data-admin-only]')) link.hidden = !user.is_admin;
  el.usageTrack.hidden = !usageCap;
  showSpend(user);
}

/** What has been spent, in the warning colour near the cap. */
export function showSpend({ total_cost: total, usage_percentage: percentage }) {
  const spent = `$${total.toFixed(2)}`;
  el.spendDetail.textContent = usageCap ? `${spent} of $${usageCap.toFixed(2)}` : spent;
  el.usageTrack.classList.toggle('high', percentage >= 80);
  // Through the CSSOM: the CSP blocks a style attribute.
  el.usageBar.style.width = `${percentage}%`;
}

// Whether the list of projects is folded away, remembered in this browser.
function drawProjectsFolded(folded) {
  el.projectsToggle.setAttribute('aria-expanded', String(!folded));
  el.projectList.hidden = folded;
}
if (el.projectsToggle) {
  drawProjectsFolded(Boolean(read('projects-folded')));
  el.projectsToggle.addEventListener('click', () => {
    const folded = !el.projectList.hidden;
    write('projects-folded', folded ? 'yes' : null);
    drawProjectsFolded(folded);
  });
}
