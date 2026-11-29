/**
 * Every conversation's name, for the search dialog.
 *
 * Fetched the first time search is opened and filtered in the browser as the user
 * types, so typing costs nothing. Kept until the list changes: a new chat or a
 * rename drops it and a delete takes its row out, so searching again is free and
 * still finds a chat made since. See research/0054.
 */

import * as api from './api.js';

// null is "not fetched, or out of date".
let names = null;

export async function loadNames() {
  names ||= (await api.listConversationNames()).items;
  return names;
}

export const dropNames = () => { names = null; };

export function forgetName(id) {
  names = names?.filter((conversation) => conversation.id !== id) ?? null;
}

export function renameInSearch(id, name) {
  const match = names?.find((conversation) => conversation.id === id);
  if (match) match.name = name;
}
