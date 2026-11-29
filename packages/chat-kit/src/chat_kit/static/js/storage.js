/**
 * What this browser remembers: widths, theme, what is folded.
 */

// Storage can be missing or throw (a private window, blocked site data); it
// is then only remembered until the page is reloaded.
export function read(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function write(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, String(value));
  } catch {
    // Remembering is a convenience; the page works without it.
  }
}

/** Leave a message for the chat page to send in a new chat in this project. */
export function leaveDraft(projectId, text) {
  sessionStorage.setItem(`draft:${projectId}`, text);
}

/** Take it, once. */
export function takeDraft(projectId) {
  try {
    const key = `draft:${projectId}`;
    const text = sessionStorage.getItem(key);
    sessionStorage.removeItem(key);
    return text;
  } catch {
    return null;
  }
}
