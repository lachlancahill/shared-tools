/**
 * ⌘K: every chat by name, and the things worth doing from anywhere (D16).
 *
 * Every word has to appear in the name, in any order and either case, so "tax
 * 2026" finds "2026 tax return" (research/0054).
 */

import * as api from './api.js';
import { openConversation } from './conversation.js';
import { el } from './dom.js';
import { icon } from './icons.js';
import { pageSettings } from './models.js';
import { loadNames } from './search-names.js';
import { closeDrawer } from './shell.js';
import { NEW_CONVERSATION, state } from './state.js';
import { currentTheme, setTheme, THEMES } from './theme.js';
import { showToast } from './ui.js';

// Enough to find a chat by name; past this the search wants another word.
const RESULT_LIMIT = 50;

let chats = [];
let projects = [];
let selected = 0;

export async function openPalette() {
  closeDrawer();
  if (el.palette.open) return;
  el.paletteInput.value = '';
  el.palette.showModal();
  draw();
  try {
    const [names, list] = await Promise.all([
      loadNames(),
      el.projectList ? api.listProjects() : { items: [] },
    ]);
    chats = names;
    projects = list.items;
  } catch (error) {
    console.error(error);
    showToast('Could not load your chats to search.');
  }
  draw();
}

function actions() {
  const next = THEMES[(THEMES.findIndex(([value]) => value === currentTheme()) + 1) % THEMES.length];
  return [
    { icon: 'square-pen', label: 'New chat', run: () => startChat() },
    ...projects.map((project) => ({
      icon: 'folder',
      label: `New chat in ${project.name}`,
      run: () => startChat(project),
    })),
    ...projects.map((project) => ({
      icon: 'settings',
      label: `Open project ${project.name}`,
      run: () => { window.location.href = `/projects/${project.id}`; },
    })),
    // Not offered where the app fixes the theme (AppConfig.theme, shared-tools 0013).
    ...(pageSettings.theme ? [] : [{ icon: 'sun', label: `Theme: ${next[1]}`, run: () => setTheme(next[0]) }]),
    { icon: 'settings', label: 'Settings', run: () => { window.location.href = '/settings'; } },
  ];
}

function startChat(project = null) {
  openConversation(NEW_CONVERSATION, { push: true, project });
  el.input.focus();
}

function draw() {
  const words = el.paletteInput.value.toLowerCase().split(/\s+/).filter(Boolean);
  const matches = ({ label }) => words.every((word) => label.toLowerCase().includes(word));
  const projectNames = new Map(projects.map((project) => [project.id, project.name]));
  const found = chats
    .map(({ id, name, project_id: projectId }) => ({
      icon: 'message-square',
      label: name,
      hint: projectNames.get(projectId),
      run: () => { if (id !== state.conversationId) openConversation(id, { push: true }); },
    }))
    .filter(matches)
    .slice(0, RESULT_LIMIT);
  // With nothing typed the actions come first; typing is looking for a chat.
  const offered = actions().filter(matches);
  const items = words.length ? [...found, ...offered] : [...offered.slice(0, 1), ...found];
  el.paletteResults.replaceChildren(...items.map(result));
  select(0);
}

function result({ icon: name, label, hint, run }, index) {
  const item = document.createElement('div');
  item.className = 'menu-item';
  item.id = `palette-${index}`;
  item.setAttribute('role', 'option');
  const text = document.createElement('span');
  text.className = 'menu-text';
  text.textContent = label;
  item.append(icon(name), text);
  if (hint) {
    const note = document.createElement('span');
    note.className = 'palette-hint';
    note.textContent = hint;
    item.append(note);
  }
  item.addEventListener('pointermove', () => select(index));
  item.addEventListener('click', () => {
    el.palette.close();
    run();
  });
  return item;
}

function select(index) {
  const items = [...el.paletteResults.children];
  selected = Math.max(0, Math.min(index, items.length - 1));
  items.forEach((item, i) => item.setAttribute('aria-selected', String(i === selected)));
  el.paletteInput.setAttribute('aria-activedescendant', items[selected]?.id || '');
}

el.paletteInput.addEventListener('input', draw);
el.paletteInput.addEventListener('keydown', (event) => {
  if (event.isComposing) return;
  const items = el.paletteResults.children;
  if (event.key === 'ArrowDown') select(selected + 1);
  else if (event.key === 'ArrowUp') select(selected - 1);
  else if (event.key === 'Enter') items[selected]?.click();
  else return;
  event.preventDefault();
  items[selected]?.scrollIntoView({ block: 'nearest' });
});
// The backdrop, where `closedby` is not supported yet.
el.palette.addEventListener('click', (event) => {
  if (event.target === el.palette) el.palette.close();
});
