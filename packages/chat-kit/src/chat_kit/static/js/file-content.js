/**
 * A workspace file's bytes, shown by their content (research/0061).
 *
 * **The bytes are model-authored, so nothing here renders them as a page.**
 * The download routes serve `application/octet-stream` and never inline
 * (research/0025); this reads those same bytes with fetch and decides how to
 * show them by their content. A picture is recognised by its magic bytes and
 * drawn by an <img> from a data: URL, which runs no script even for an SVG.
 * Text is shown as text; markdown goes through the same DOMPurify pass as every
 * answer; HTML is shown as its source. A Word document is converted to text by
 * the server (a JSON route beside the download, research/0074) and shown as
 * that same sanitised markdown. Anything else - a spreadsheet, a PDF - says it
 * has no preview and offers the download.
 */

import { createMarkdown } from '/chat-ui/markdown.js';

// A table this long is already more than anyone scrolls; the download has the rest.
const MAX_TABLE_ROWS = 1000;

// The file's bytes, or what to say instead. Both routes answer 404 for a file
// that is missing and for one that is refused, so the two read the same.
export async function readFile(url) {
  try {
    const response = await fetch(url, { cache: 'no-store' });
    if (response.status === 404) return { problem: 'This file is not there any more.' };
    if (!response.ok) return { problem: `Could not read the file (${response.status}).` };
    return { data: new Uint8Array(await response.arrayBuffer()) };
  } catch (error) {
    console.error(error);
    return { problem: 'Could not reach the server to read the file.' };
  }
}

export function notice(text) {
  const p = document.createElement('p');
  p.className = 'file-notice';
  p.textContent = text;
  return p;
}

function extension(name) {
  const dot = name.lastIndexOf('.');
  return dot === -1 ? '' : name.slice(dot + 1).toLowerCase();
}

// What the bytes are, by their first few, for the raster formats an <img> draws.
function imageType(data) {
  const starts = (...bytes) => bytes.every((byte, i) => data[i] === byte);
  if (starts(0x89, 0x50, 0x4e, 0x47)) return 'image/png';
  if (starts(0xff, 0xd8, 0xff)) return 'image/jpeg';
  if (starts(0x47, 0x49, 0x46, 0x38)) return 'image/gif';
  if (starts(0x52, 0x49, 0x46, 0x46) && String.fromCharCode(...data.slice(8, 12)) === 'WEBP') return 'image/webp';
  return '';
}

// The file as text, or null if it is not UTF-8 text - a spreadsheet, a PDF, a
// parquet file. A NUL is the tell of binary that happens to decode.
function decodeText(data) {
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(data);
  } catch {
    return null;
  }
  return text.includes('\0') ? null : text;
}

export async function renderContent(name, data, url) {
  const image = imageType(data);
  if (image) return imageElement(data, image, name);
  // A ZIP named .docx: the server reads it, since a browser cannot.
  if (extension(name) === 'docx' && data[0] === 0x50 && data[1] === 0x4b) return wordElement(url);

  const text = decodeText(data);
  if (text === null) {
    return notice('No preview for this kind of file. Download it to open it.');
  }
  if (!text.trim()) return notice('This file is empty.');

  const kind = extension(name);
  // An SVG is text that is also a picture, and an <img> draws it without
  // running anything inside it.
  if (kind === 'svg' && /<svg[\s>]/i.test(text)) return imageElement(data, 'image/svg+xml', name);
  if (kind === 'md' || kind === 'markdown') return markdownElement(text);
  if (kind === 'csv') return tableElement(text, ',');
  if (kind === 'tsv') return tableElement(text, '\t');
  if (kind === 'json') return codeElement(prettyJson(text));
  return codeElement(text);
}

async function imageElement(data, type, name) {
  const url = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(new Blob([data], { type }));
  });
  const img = document.createElement('img');
  img.className = 'file-image';
  img.alt = name;
  img.src = url;
  return img;
}

// The document's text from the server, which reads the same bytes the download
// route serves. Both file routes have the shape /api/<owner>/<id>/files/<path>,
// and the text route sits beside them as /docx-text/.
async function wordElement(url) {
  try {
    const response = await fetch(url.replace('/files/', '/docx-text/'), { cache: 'no-store' });
    const body = await response.json();
    if (!response.ok) return notice(body.error || `Could not read the file (${response.status}).`);
    if (!body.text.trim()) return notice('This document has no text to show.');
    return markdownElement(body.text);
  } catch (error) {
    console.error(error);
    return notice('Could not read this Word document. Download it to open it.');
  }
}

// A markdown file is drawn as an answer is, by chat-ui, inside its own `.chat-ui`
// so the package's styles reach it in the panel too (research/0078).
const markdown = createMarkdown({ breaks: true });

function markdownElement(text) {
  const scope = document.createElement('div');
  scope.className = 'chat-ui';
  const div = document.createElement('div');
  div.className = 'prose file-markdown';
  markdown.draw(div, text);
  scope.append(div);
  return scope;
}

function codeElement(text) {
  const pre = document.createElement('pre');
  pre.className = 'file-text';
  pre.textContent = text;
  return pre;
}

// Indented if it parses; shown as written if it does not, which a file being
// written by the model mid-turn may well not.
function prettyJson(text) {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function tableElement(text, delimiter) {
  const rows = parseDelimited(text, delimiter);
  const wrap = document.createElement('div');
  wrap.className = 'file-table-wrap';

  const shown = rows.slice(0, MAX_TABLE_ROWS + 1);
  const table = document.createElement('table');
  table.className = 'file-table';
  const [header, ...body] = shown;
  const thead = document.createElement('thead');
  thead.appendChild(rowElement(header, 'th'));
  const tbody = document.createElement('tbody');
  tbody.append(...body.map((row) => rowElement(row, 'td')));
  table.append(thead, tbody);
  wrap.appendChild(table);

  const dataRows = rows.length - 1;
  if (dataRows > MAX_TABLE_ROWS) {
    wrap.appendChild(notice(`Showing the first ${MAX_TABLE_ROWS.toLocaleString()} of ${dataRows.toLocaleString()} rows. Download the file for the rest.`));
  }
  return wrap;
}

function rowElement(cells, tag) {
  const tr = document.createElement('tr');
  for (const cell of cells) {
    const td = document.createElement(tag);
    td.textContent = cell;
    tr.appendChild(td);
  }
  return tr;
}

/**
 * Split CSV or TSV text into rows of cells, RFC 4180 style: a quoted field may
 * hold the delimiter, newlines and doubled quotes. Splitting on commas alone
 * breaks the first address or sentence in a cell, which is most real files.
 */
function parseDelimited(text, delimiter) {
  const rows = [];
  let row = [];
  let field = '';
  let quoted = false;

  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (quoted) {
      if (c !== '"') field += c;
      else if (text[i + 1] === '"') { field += '"'; i += 1; }
      else quoted = false;
    } else if (c === '"' && field === '') {
      quoted = true;
    } else if (c === delimiter) {
      row.push(field);
      field = '';
    } else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i += 1;
      row.push(field);
      rows.push(row);
      row = [];
      field = '';
    } else {
      field += c;
    }
  }
  // The last line, when the file does not end with a newline.
  if (field !== '' || row.length) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}
