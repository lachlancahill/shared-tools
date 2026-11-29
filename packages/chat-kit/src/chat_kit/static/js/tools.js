/**
 * What this app's tools are called, for the folded lines of work that chat-ui draws
 * (research/0075 D11, 0078). A tool not listed still draws, as "Used a tool".
 *
 * The kit's own tools are named here. An app's are named in Python beside their schemas
 * (`tools.Display`, shared-tools 0010) and arrive in the page's settings.
 */

import { pageSettings } from './models.js';

// Its icon, the words while it runs, the words on its step once it has, what it adds
// to the folded line for `n` of them, and the tool it is counted with, if another.
const tool = (icon, now, done, say, as) => ({ icon, now, done, say, as });
const some = (n, one, many) => (n === 1 ? one : `${many.replace('#', n)}`);

// The host of an address, which is what a line has room for.
function host(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

// While a page is being read, the folded line says which.
const reading = (url) => `Reading ${host(url)}`;

// The server unwraps a use_skill_tool envelope before it reaches here; a call too
// malformed to unwrap, or a tool added since, draws as "Used a tool".
export const TOOLS = {
  web_search: tool('search', 'Searching the web', 'Searched', (n) => some(n, 'searched the web', 'searched the web # times')),
  fetch_url: { ...tool('globe', 'Reading', 'Read', (n) => some(n, 'read 1 page', 'read # pages')), running: reading },
  browse: { ...tool('globe', 'Reading', 'Read', (n) => some(n, 'read 1 page', 'read # pages'), 'fetch_url'), running: reading },
  run_command: tool('terminal', 'Running code', 'Ran', () => 'ran code'),
  write_file: tool('file-text', 'Writing', 'Wrote', (n) => some(n, 'wrote a file', 'wrote # files')),
  edit_file: tool('pencil', 'Editing', 'Edited', (n) => some(n, 'edited a file', 'made # edits')),
  read_file: tool('file-text', 'Reading', 'Read', (n) => some(n, 'read a file', 'read # files')),
  list_files: tool('folder', 'Listing files', 'Listed', () => 'listed files'),
  view_image: tool('image', 'Looking at', 'Looked at', (n) => some(n, 'looked at an image', 'looked at # images')),
  share_file: tool('download', 'Sharing', 'Shared', (n) => some(n, 'shared a file', 'shared # files')),
  check_dashboard: tool('chart-column', 'Checking the dashboard', 'Checked', () => 'checked the dashboard'),
  read_pdf: tool('file-text', 'Reading', 'Read', (n) => some(n, 'read a PDF', 'read PDFs')),
  read_photo: tool('image', 'Reading', 'Read', (n) => some(n, 'read a photo', 'read # photos')),
  generate_image: tool('image', 'Making an image', 'Made an image', (n) => some(n, 'made an image', 'made # images')),
  list_images: tool('image', 'Listing images', 'Listed images', () => 'listed images'),
  search_suggestions: tool('list', 'Checking notes', 'Checked notes', () => 'checked notes'),
  log_suggestion: tool('list', 'Noting a limitation', 'Noted a limitation', () => 'noted a limitation'),
  update_suggestion: tool('list', 'Updating a note', 'Updated a note', () => 'updated a note'),
  load_skill: tool('book-open', 'Loading a skill', 'Loaded a skill', () => 'loaded a skill'),
  nz_keyword_search: tool('scale', 'Searching the law', 'Searched', () => 'searched the law'),
  nz_semantic_search: tool('scale', 'Searching the law', 'Searched', () => 'searched the law', 'nz_keyword_search'),
  nz_read: tool('scale', 'Reading', 'Read', (n) => some(n, 'read 1 source', 'read # sources')),
  nz_cases_citing: tool('scale', 'Finding cases citing', 'Found cases citing', () => 'traced citations'),
  nz_cases_citing_provision: tool('scale', 'Finding cases citing', 'Found cases citing', () => 'traced citations', 'nz_cases_citing'),
  nz_case_links: tool('scale', 'Tracing links from', 'Traced links from', () => 'traced citations', 'nz_cases_citing'),
  ...Object.fromEntries(Object.entries(pageSettings.tool_display).map(([name, shown]) => [name, {
    ...tool(shown.icon, shown.now, shown.done, (n) => some(n, shown.one, shown.many || shown.one), shown.counted_with || undefined),
    detail: shown.detail,
  }])),
};

/**
 * What a tool is working on: a query, a path, "[2007] NZSC 7 at [104], [105]".
 *
 * The arguments are the model's and this runs before they are validated, so
 * `paragraphs` is checked rather than assumed to be a list.
 */
export function toolDetail(args, name) {
  const own = TOOLS[name]?.detail;
  if (own) return String(args?.[own] ?? '');
  const subject = args?.query || args?.url || args?.command || args?.path || args?.prompt
    || args?.citation || args?.case || args?.provision || args?.image || args?.name || '';
  const paragraphs = Array.isArray(args?.paragraphs) && args.paragraphs.length
    ? ` at ${args.paragraphs.map((number) => `[${number}]`).join(', ')}`
    : '';
  return `${subject}${paragraphs}`;
}
