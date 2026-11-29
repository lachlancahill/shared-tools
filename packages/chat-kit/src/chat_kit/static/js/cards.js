/**
 * What sits in the timeline besides prose: attachments, files, pictures, dashboards.
 */

import { conversationFileUrl } from './api.js';
import { describeBytes } from './format.js';
import { icon } from './icons.js';

// A rendered attachment, as the server writes it into the stored user message.
// Kept in step with `_block` in chat_kit/attachments.py - the delimiters are
// XML-ish rather than a Markdown fence precisely so that content containing a
// fence cannot end the block early, and the same property is what lets this
// match reliably.
export const FILE_BLOCK = /<file name="([^"]*)" note="([^"]*)">\n([\s\S]*?)\n<\/file>/g;

export function unescapeAttribute(value) {
  return value.replace(/&lt;/g, '<').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
}

// `</file>` inside a file's own text, as attachments._escape_body writes it.
const unescapeBody = (text) => text.replaceAll('&lt;/file>', '</file>');

/**
 * A file on a user turn: a chip, or the picture itself.
 *
 * What the model was sent and what the user should have to look at are different
 * things. The message stored in Firestore contains the whole extracted text of
 * every file, because that is what re-enters the model's context - but rendering
 * it verbatim meant reopening a conversation and finding the question buried
 * under a hundred kilobytes of spreadsheet. The content is still here, one click
 * away, which is the same bargain tool results make.
 */
export function attachmentCard({ name, note, text = '', imageUrl = '' }) {
  if (imageUrl) {
    // The image route serves only bytes Pillow wrote, as image/png or
    // image/jpeg, which is what makes an <img> of a user upload safe here
    // where every other user file is a forced download (research/0038).
    const link = document.createElement('a');
    link.href = imageUrl;
    link.target = '_blank';
    link.rel = 'noopener';
    link.title = [name, note].filter(Boolean).join(', ');
    const image = document.createElement('img');
    image.className = 'attachment-image';
    image.src = imageUrl;
    image.alt = name;
    image.loading = 'lazy';
    link.append(image);
    whenMissing(image, 'This picture could not be loaded.');
    return link;
  }

  const card = document.createElement('details');
  card.className = 'attachment';
  const summary = document.createElement('summary');
  const label = document.createElement('span');
  label.className = 'attachment-text';
  const title = document.createElement('span');
  title.className = 'attachment-name';
  title.textContent = name;
  const detail = document.createElement('span');
  detail.className = 'attachment-note';
  detail.textContent = note;
  label.append(title, detail);
  summary.append(icon('file-text'), label);
  // textContent, not markdown: this is a file the user uploaded, so it is
  // untrusted input that goes straight onto the page. The empty case is real -
  // a scanned PDF extracts to nothing - and saying so beats an empty box.
  const body = document.createElement('pre');
  body.className = 'attachment-body';
  body.textContent = unescapeBody(text) || '(nothing could be extracted from this file)';
  card.append(summary, body);
  return card;
}

/**
 * The URL of one stored image - an upload or a generated picture, which share
 * the prefix and the route. Built here, so a stored
 * record carries a name and never a link that could go stale.
 */
export function imageUrl(conversationId, name) {
  return `/api/conversations/${encodeURIComponent(conversationId)}/images/${encodeURIComponent(name)}`;
}

/**
 * Render a file the model handed over, as a card in the timeline.
 *
 * The workspace is invisible to the user, so this card is the only evidence that
 * a file exists at all - which is why it is a card rather than a link inside the
 * prose, and why it survives a reload as its own segment.
 *
 * Clicking the card opens the file in the viewer: app.js listens for clicks on
 * `.file-card-open` and reads the file from `href` and the data attributes
 * (research/0061). The href is still the download, so a modified click, or a
 * page whose viewer is not wired, saves the file as before. The button beside
 * it always downloads.
 *
 * The name and the description are model-authored and set with textContent, the
 * same rule the tool rows follow. `download` fixes the saved filename when the
 * shared path has directories in it; the server sends
 * `Content-Disposition: attachment` regardless, which is what actually stops the
 * browser rendering the file in place.
 */
export function addFileCard(element, { name, path, bytes = 0, description = '' }, conversationId) {
  element._open = null;
  // Built here rather than sent by the server, so a stored segment cannot carry a
  // stale link: the path is what was shared.
  const url = conversationFileUrl(conversationId, path);

  const card = document.createElement('div');
  card.className = 'file-card';

  const open = document.createElement('a');
  open.className = 'file-card-open';
  open.href = url;
  open.download = name;
  open.title = `Open ${name}`;
  open.dataset.name = name;
  open.dataset.path = path;
  open.dataset.bytes = String(bytes);

  open.append(icon('file-text'));

  const text = document.createElement('span');
  text.className = 'file-card-text';

  const label = document.createElement('span');
  label.className = 'file-card-name';
  label.textContent = name;
  text.appendChild(label);

  const meta = document.createElement('span');
  meta.className = 'file-card-meta';
  const size = describeBytes(bytes);
  meta.textContent = description ? `${size} · ${description}` : size;
  text.appendChild(meta);
  open.appendChild(text);

  const save = document.createElement('a');
  save.className = 'icon-button';
  save.href = url;
  save.download = name;
  save.append(icon('download'));
  save.title = `Download ${name}`;
  save.setAttribute('aria-label', `Download ${name}`);

  card.append(open, save);
  element._timeline.appendChild(card);
  return card;
}

/**
 * The URL a dashboard is served at. Built from the stored name, so a
 * stored segment never carries a link that could go stale.
 */
function dashboardUrl(conversationId, name) {
  return `/dashboards/c/${encodeURIComponent(conversationId)}/${encodeURIComponent(name)}`;
}

// The bounds a dashboard's frame may be resized to. The height is reported by
// the page, which is model-authored, so it is clamped rather than trusted.
const DASHBOARD_MIN_HEIGHT = 240;
const DASHBOARD_MAX_HEIGHT = 2400;

// A height message is matched to its card by the window that sent it, looked up
// when it arrives: the first report can come before the frame's load event, so
// anything registered on load would miss it.
window.addEventListener('message', (event) => {
  const height = Number(event.data?.dashboardHeight);
  if (!Number.isFinite(height)) return;
  const frame = [...document.querySelectorAll('.dashboard-card-frame')].find(
    (candidate) => candidate.contentWindow === event.source,
  );
  if (!frame) return;
  const clamped = Math.min(Math.max(height, DASHBOARD_MIN_HEIGHT), DASHBOARD_MAX_HEIGHT);
  frame.style.height = `${clamped}px`;
});

/**
 * Render a dashboard the model shared, live, in the timeline (research/0060).
 *
 * The frame is sandboxed twice: by its own `sandbox` attribute here, and by the
 * Content-Security-Policy the route serves it under, which is what still holds
 * when "Open full screen" puts it in a tab of its own. It always shows the file
 * as it is now, so an older card shows a newer version once the model changes
 * it - the same URL, deliberately, because that is also what the project page
 * links to.
 *
 * The page reports its height and the frame follows it, within bounds; a page
 * that never reports keeps the starting height and scrolls inside it.
 */
export function addDashboardCard(element, { name, description = '' }, conversationId) {
  element._open = null;

  const card = document.createElement('figure');
  card.className = 'dashboard-card';

  const frame = document.createElement('iframe');
  frame.className = 'dashboard-card-frame';
  frame.src = dashboardUrl(conversationId, name);
  frame.title = description || name;
  frame.setAttribute('sandbox', 'allow-scripts allow-downloads');
  frame.loading = 'lazy';
  card.appendChild(frame);

  const caption = document.createElement('figcaption');
  caption.className = 'dashboard-card-caption';
  const text = document.createElement('span');
  text.textContent = description ? `${name} · ${description}` : name;
  caption.appendChild(text);
  const open = document.createElement('a');
  open.href = frame.src;
  open.target = '_blank';
  open.rel = 'noopener';
  open.textContent = 'Open full screen';
  caption.appendChild(open);
  card.appendChild(caption);

  element._timeline.appendChild(card);
  return card;
}

/**
 * Render a picture the model made, in the timeline where it was made.
 *
 * Shown in place rather than as a download: the image route serves inline, and
 * the model is not shown its own output, so this card is how the user sees
 * what they asked for and says what to change. The link opens the picture at
 * full size in a new tab, which is also where it can be saved from. The caption
 * is the model-authored prompt, set with textContent like every other
 * model-authored string here. `width` and `height` go on the <img> so the
 * timeline reserves the space before the bytes arrive.
 */
export function addImageCard(element, { name, width, height, prompt = '' }, conversationId) {
  element._open = null;

  const card = document.createElement('figure');
  card.className = 'image-card';

  const link = document.createElement('a');
  link.href = imageUrl(conversationId, name);
  link.target = '_blank';
  link.rel = 'noopener';

  const image = document.createElement('img');
  image.className = 'image-card-picture';
  image.src = link.href;
  image.alt = prompt;
  image.width = width;
  image.height = height;
  image.loading = 'lazy';
  link.appendChild(image);
  card.appendChild(link);

  const caption = document.createElement('figcaption');
  caption.className = 'image-card-caption';
  caption.textContent = prompt ? `${width}×${height} · ${prompt}` : `${width}×${height}`;
  card.appendChild(caption);

  whenMissing(image, 'This picture could not be loaded.');

  element._timeline.appendChild(card);
  return card;
}

/**
 * Replace a picture that will not load with a sentence saying so.
 *
 * A broken-image glyph at the stored width and height is a large empty box
 * that reads as "still loading". It is rare now that every environment keeps
 * pictures in one bucket (research/0044), but a picture can still be missing -
 * deleted by hand, or kept before that move by an environment whose copy was
 * not carried across.
 */
function whenMissing(image, message) {
  image.addEventListener('error', () => {
    const note = document.createElement('div');
    note.className = 'image-missing';
    note.textContent = message;
    (image.closest('a') || image).replaceWith(note);
  });
}
