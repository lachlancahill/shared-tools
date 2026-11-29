/**
 * The page's first call: whose page this is, and what they left off with.
 *
 * The page itself is drawn from no database, so that a cold start shows it at once
 * (research/0076 D3). The user can type meanwhile; only sending waits.
 */

import * as api from './api.js';
import { drawSettings, syncSend, useNewChatSettings } from './composer.js';
import { drawConversations, drawProjects, showAccount } from './sidebar.js';
import { NEW_CONVERSATION, state } from './state.js';
import { showToast } from './ui.js';

/** Returns whether it arrived. */
export async function start() {
  const token = ++state.sidebarToken;
  let user;
  try {
    user = await api.bootstrap();
  } catch (error) {
    console.error(error);
    showToast('Could not load your chats and settings. Reload to try again.');
    return false;
  }
  showAccount(user);
  state.prompts = user.prompts;
  for (const starter of document.querySelectorAll('#starters [data-skill]')) {
    starter.hidden = !user.skills.includes(starter.dataset.skill);
  }
  // A chat that opened first has brought its own settings.
  if (state.conversationId === NEW_CONVERSATION) useNewChatSettings(user.settings);
  // A chat created or renamed meanwhile has asked for a newer list.
  if (token === state.sidebarToken) drawConversations(user.conversations);
  drawProjects(user.projects);
  state.starting = false;
  drawSettings();
  syncSend();
  return true;
}
