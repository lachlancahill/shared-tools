/**
 * Direct browser-to-GCS uploads.
 *
 * The file goes to a resumable session the server minted, so it never passes
 * through the chat container. Chunks are 8 MiB: small enough to retry on a
 * flaky connection, and a multiple of the 256 KiB GCS requires. See
 * research/0069.
 */

import { createUpload } from './api.js';

const CHUNK_BYTES = 8 * 1024 * 1024;
const RETRIES = 3;
// Mirrors chat_kit/constants.py: the inline path is only for a local run with
// no workspace bucket, and is still bounded by the request size.
const MAX_INLINE_ATTACHMENT_BYTES = 20_000_000;

function nextOffset(rangeHeader) {
  if (!rangeHeader) return null;
  const match = /bytes=(\d+)-(\d+)/.exec(rangeHeader);
  return match ? Number(match[2]) + 1 : null;
}

function putChunk(url, file, start, end, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.setRequestHeader('Content-Range', `bytes ${start}-${end - 1}/${file.size}`);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress?.((start + event.loaded) / file.size);
    };
    xhr.onload = () => {
      if (xhr.status === 308) {
        resolve(nextOffset(xhr.getResponseHeader('Range')) ?? end);
      } else if (xhr.status === 200 || xhr.status === 201) {
        resolve(file.size);
      } else {
        reject(new Error(`Upload failed (${xhr.status}).`));
      }
    };
    xhr.onerror = () => reject(new Error('Upload failed — check your connection.'));
    xhr.send(file.slice(start, end));
  });
}

async function putWithRetry(url, file, start, end, onProgress) {
  let lastError;
  for (let attempt = 0; attempt < RETRIES; attempt += 1) {
    try {
      return await putChunk(url, file, start, end, onProgress);
    } catch (error) {
      lastError = error;
      if (attempt + 1 < RETRIES) {
        await new Promise((resolve) => setTimeout(resolve, 500 * (attempt + 1)));
      }
    }
  }
  throw lastError;
}

export async function uploadFile(file, url, onProgress) {
  if (!file.size) throw new Error(`${file.name} is empty.`);
  let offset = 0;
  while (offset < file.size) {
    const end = Math.min(offset + CHUNK_BYTES, file.size);
    offset = await putWithRetry(url, file, offset, end, onProgress);
  }
  onProgress?.(1);
}

function readAsDataURL(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  });
}

/**
 * Upload every pending file and return the references the chat request needs.
 *
 * A deployment without a workspace bucket answers `inline`; that is the local
 * development path, and its cap is the old request-size one.
 */
export async function uploadAttachments(files, onProgress) {
  const uploaded = [];
  for (const file of files) {
    const session = await createUpload(file.name, file.size);
    if (session.mode === 'inline') {
      if (file.size > MAX_INLINE_ATTACHMENT_BYTES) {
        throw new Error(
          `${file.name} is over the 20 MB limit for a local run without a workspace bucket.`,
        );
      }
      uploaded.push({ name: file.name, data: await readAsDataURL(file) });
      continue;
    }
    await uploadFile(file, session.url, (fraction) => onProgress?.(file, fraction));
    uploaded.push({ name: file.name, upload_id: session.upload_id });
  }
  return uploaded;
}
