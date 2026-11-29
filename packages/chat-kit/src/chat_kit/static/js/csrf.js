/**
 * Requests that carry this page's CSRF token, and keep working when it has gone
 * stale (research/0076, D2).
 */

const meta = document.querySelector('meta[name="csrf-token"]');

// A form (a recording, say) is sent with the type the browser gives it and its boundary.
const attempt = (url, options) =>
  fetch(url, {
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      'X-CSRF-Token': meta.content,
      ...options.headers,
    },
  });

/**
 * `fetch`, with the token. A page can outlive the session it was drawn in: a refusal
 * for that reason is sent once more with the current token, and a browser that is
 * signed out goes to sign in.
 */
export async function send(url, options = {}) {
  let response = await attempt(url, options);
  if (response.status === 400 && await isStale(response)) {
    const fresh = await attempt('/api/csrf', {});
    if (fresh.ok) {
      adopt((await fresh.json()).token);
      response = await attempt(url, options);
    } else if (fresh.status === 401) {
      response = fresh;
    }
  }
  if (response.status === 401) {
    const here = window.location.pathname + window.location.search;
    window.location.assign(`/login?next=${encodeURIComponent(here)}`);
  }
  return response;
}

// Read from a copy: the caller still wants the body of any other 400.
async function isStale(response) {
  try {
    return Boolean((await response.clone().json()).csrf);
  } catch {
    return false;
  }
}

// The page's forms carry the token too, Log out among them.
function adopt(token) {
  meta.content = token;
  for (const field of document.querySelectorAll('input[name="csrf_token"]')) field.value = token;
}
