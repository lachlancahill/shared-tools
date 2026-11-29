/**
 * A project's files as a folder tree, the way an IDE shows a project.
 *
 * The server lists a workspace as flat paths (`workspace_files.list_files`);
 * the tree is built here, so the project page and the chat's panel draw the same
 * thing. Folders are <details>, which brings collapsing, keyboard
 * toggling and the accessible state with it. Every folder starts collapsed -
 * a project holds raw uploads, cleaned data and analyses, and the top level is
 * the map of which is which. Which folders a person opened is remembered per
 * project in this browser, so the panel's refresh while a turn writes files
 * does not fold them all back up.
 */

import { describeBytes } from './format.js';
import { iconButton } from './icons.js';
import { read, write } from './storage.js';

/* ------------------------------------------------------- remembered state */

const storageKey = (key) => `file-tree-open:${key}`;

function loadOpen(key) {
  return new Set(JSON.parse(read(storageKey(key)) || '[]'));
}

function saveOpen(key, open) {
  write(storageKey(key), JSON.stringify([...open]));
}

/**
 * Open every folder above `paths`, for the next render. Used after an upload,
 * so the files a person just added are on screen rather than inside a closed
 * `uploads/`.
 */
export function revealPaths(key, paths) {
  const open = loadOpen(key);
  for (const path of paths) {
    const parts = path.split('/').slice(0, -1);
    parts.forEach((_, i) => open.add(parts.slice(0, i + 1).join('/')));
  }
  saveOpen(key, open);
}

/* ------------------------------------------------------------------- tree */

function buildTree(items) {
  const root = { folders: new Map(), files: [], bytes: 0 };
  for (const file of items) {
    const parts = file.path.split('/');
    let node = root;
    node.bytes += file.bytes;
    parts.slice(0, -1).forEach((name, i) => {
      if (!node.folders.has(name)) {
        node.folders.set(name, {
          path: parts.slice(0, i + 1).join('/'),
          folders: new Map(),
          files: [],
          bytes: 0,
        });
      }
      node = node.folders.get(name);
      node.bytes += file.bytes;
    });
    node.files.push({ ...file, name: parts.at(-1) });
  }
  return root;
}

// Folders first, then files, each alphabetical with numbers in number order
// (`run-2` before `run-10`), as file browsers sort.
const byName = (a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });

/**
 * Draw `items` ({path, bytes}) into `container` as a tree.
 *
 * `key` is whose files they are, for remembering which folders are open, and
 * `urlOf(path)` is where one downloads from. `onDelete(path)` is given on the project page, where files can be deleted;
 * the chat's panel is read-only and passes nothing. `onOpen(file)` - `file` is
 * { url, name, path, bytes } - opens a file in the viewer (research/0061); a
 * click with a modifier key still follows the link, which downloads.
 */
export function renderFileTree(container, items, { key, urlOf, onDelete, onOpen }) {
  const open = loadOpen(key);
  const tree = buildTree(items);

  function folderElement(name, node) {
    const details = document.createElement('details');
    details.className = 'tree-folder';
    details.open = open.has(node.path);
    details.addEventListener('toggle', () => {
      if (details.open) open.add(node.path);
      else open.delete(node.path);
      saveOpen(key, open);
    });

    const summary = document.createElement('summary');
    summary.className = 'tree-row';
    const label = document.createElement('span');
    label.className = 'tree-name';
    label.textContent = name;
    const size = document.createElement('span');
    size.className = 'tree-size';
    size.textContent = describeBytes(node.bytes);
    summary.append(label, size);

    const children = document.createElement('div');
    children.className = 'tree-children';
    children.append(...childElements(node));
    details.append(summary, children);
    return details;
  }

  function fileElement(file) {
    const row = document.createElement('div');
    row.className = 'tree-row tree-file';

    const link = document.createElement('a');
    link.className = 'tree-name';
    link.href = urlOf(file.path);
    link.download = file.name;
    link.title = file.path;
    link.textContent = file.name;
    link.addEventListener('click', (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      onOpen({ url: link.href, name: file.name, path: file.path, bytes: file.bytes });
    });
    const size = document.createElement('span');
    size.className = 'tree-size';
    size.textContent = describeBytes(file.bytes);
    row.append(link, size);

    if (onDelete) {
      row.append(iconButton('trash-2', `Delete ${file.path}`, () => {
        row.remove();
        onDelete(file.path);
      }));
    }
    return row;
  }

  function childElements(node) {
    return [
      ...[...node.folders].sort(([a], [b]) => byName(a, b)).map(([name, child]) => folderElement(name, child)),
      ...node.files.sort((a, b) => byName(a.name, b.name)).map(fileElement),
    ];
  }

  container.classList.add('file-tree');
  container.classList.toggle('deletable', Boolean(onDelete));
  container.replaceChildren(...childElements(tree));
}
