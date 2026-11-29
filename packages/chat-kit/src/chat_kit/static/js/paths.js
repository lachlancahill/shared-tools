/**
 * Where the chat page is: `/`, or the app's own path when its home is at `/`
 * (AppConfig.chat_path, shared-tools 0012). Every address the scripts make for a chat
 * starts here.
 */

export const CHAT_PATH = document.querySelector('meta[name="chat-path"]').content;

/** The chat page's address with these query parameters, or the page itself with none. */
export function chatUrl(params = {}) {
  const query = new URLSearchParams(params).toString();
  return query ? `${CHAT_PATH}?${query}` : CHAT_PATH;
}
