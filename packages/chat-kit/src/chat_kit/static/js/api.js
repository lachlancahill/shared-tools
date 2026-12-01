/**
 * Wrappers for the JSON conversation endpoints.
 */

import { send } from './csrf.js';

async function request(url, options = {}) {
  const response = await send(url, options);
  if (!response.ok) {
    // A refusal from an API route is JSON with a sentence the user can act on.
    // `abort` and the proxy answer HTML, so fall back to the status.
    let detail = '';
    try {
      const body = await response.json();
      detail = body.error || body.description || '';
    } catch {
      // Not JSON: keep the status line.
    }
    throw new Error(detail || `${options.method || 'GET'} ${url} → ${response.status}`);
  }
  return response.json();
}

// Everything the page shows that is the user's own (startup.js).
export const bootstrap = () => request('/api/bootstrap');

export const saveModel = (modelId, conversationId) =>
  request('/api/model', {
    method: 'PUT',
    body: JSON.stringify({ model_id: modelId, conversation_id: conversationId }),
    // Switching tabs right after opening the picker must not cancel the write.
    keepalive: true,
  });

// Returns { items, next_cursor }; pass next_cursor back for the following page.
export const listConversations = (before = null) =>
  request(before ? `/api/conversations?before=${encodeURIComponent(before)}` : '/api/conversations');

// Every conversation's { id, name, project_id }, for the search dialog, which
// filters it in the browser as the user types (research/0054).
export const listConversationNames = () => request('/api/conversations/names');

export const getConversation = (id) => request(`/api/conversations/${id}`);

// Today's citation checks of an NZ law chat, as { checks: { message id: check } }.
export const getCitations = (id) => request(`/api/conversations/${id}/citations`);

export const renameConversation = (id, name) =>
  request(`/api/conversations/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) });

export const nameConversation = (id) =>
  // A page navigation must not cancel the small request before it reaches the
  // server. Once there, Cloud Run owns its lifetime, not the SSE connection.
  request(`/api/conversations/${id}/title`, { method: 'POST', keepalive: true });

export const deleteConversation = (id) =>
  request(`/api/conversations/${id}`, { method: 'DELETE' });

// Hand a message to a turn that is already streaming. The running generator
// picks it up at its next tool-loop boundary and answers it in the same turn;
// see research/0029. Text only - attachments have to wait for the turn to end.
// Returns { id }: the stored message carries it as `queue_id` once delivered.
export const queueMessage = (id, message) =>
  request(`/api/chat/${id}/queue`, { method: 'POST', body: JSON.stringify({ message }) });

// Ask the running turn to end. The server ends its stream with a `done` frame
// like any other turn; `stopped` is false when there was no turn to stop.
// See research/0044.
export const stopTurn = (id) => request(`/api/chat/${id}/stop`, { method: 'POST' });

// The answer being written right now, for a browser that is not on the
// stream's connection: { live: { part, segments, updated_at } | null }.
export const getLiveTurn = (id) => request(`/api/chat/${id}/live`);

// What is in a conversation's own workspace: { items: [{ path, bytes, updated }] }.
export const listConversationFiles = (id) => request(`/api/conversations/${id}/files`);

/* ------------------------------------------------------------- prompt library */

// Returns { items: [{ id, name, text }] }. The picker in the chat settings panel and
// the editor page both read the whole library - it is capped at 50 entries.
export const listPrompts = () => request('/api/prompts');

export const createPrompt = (name, text) =>
  request('/api/prompts', { method: 'POST', body: JSON.stringify({ name, text }) });

export const updatePrompt = (id, fields) =>
  request(`/api/prompts/${id}`, { method: 'PATCH', body: JSON.stringify(fields) });

export const deletePrompt = (id) => request(`/api/prompts/${id}`, { method: 'DELETE' });

// "About you": the user's own words, sent to every conversation (research/0074).
export const saveProfile = (profile) =>
  request('/api/profile', { method: 'PUT', body: JSON.stringify({ profile }) });

/* ------------------------------------------------------------------- projects */

// A project is a folder that outlives the conversation: its own chats, one shared
// workspace, and the user's instructions for it. See research/0052.
export const listProjects = () => request('/api/projects');

export const createProject = (name) =>
  request('/api/projects', { method: 'POST', body: JSON.stringify({ name }) });

export const updateProject = (id, fields) =>
  request(`/api/projects/${id}`, { method: 'PATCH', body: JSON.stringify(fields) });

// `confirm` is the project's name, typed by the user; the server checks it too.
export const deleteProject = (id, confirm) =>
  request(`/api/projects/${id}`, { method: 'DELETE', body: JSON.stringify({ confirm }) });

export const listProjectConversations = (id) => request(`/api/projects/${id}/conversations`);

// Returns { items: [{ path, bytes, updated }] }.
export const listProjectFiles = (id) => request(`/api/projects/${id}/files`);

// Removes empty files and runtime caches; returns { removed } for the toast.
export const tidyProjectFiles = (id) => request(`/api/projects/${id}/tidy`, { method: 'POST' });

export const deleteProjectFile = (id, path) =>
  request(projectFileUrl(id, path), { method: 'DELETE' });

// Ask for a direct-upload session: { mode: "direct", upload_id, url } or, on a
// local run with no workspace bucket, { mode: "inline" }. See research/0069.
export const createUpload = (name, size) =>
  request('/api/uploads', { method: 'POST', body: JSON.stringify({ name, size }) });

// Commit uploads the browser already sent to GCS into the project workspace.
export const commitProjectFiles = (id, files) =>
  request(`/api/projects/${id}/files`, { method: 'POST', body: JSON.stringify({ files }) });

// Each path segment encoded on its own, so the slashes stay slashes.
const encodePath = (path) => String(path).split('/').map(encodeURIComponent).join('/');

export const projectFileUrl = (id, path) => `/api/projects/${id}/files/${encodePath(path)}`;

export const conversationFileUrl = (id, path) =>
  `/api/conversations/${encodeURIComponent(id)}/files/${encodePath(path)}`;
