/**
 * Server-Sent Events client for the chat endpoint.
 *
 * Uses fetch + ReadableStream rather than EventSource because the request needs
 * to POST a body (the message, settings and attachments), which EventSource
 * cannot do.
 *
 * Aborting the fetch closes the connection and nothing more. It does not stop
 * the turn: Cloud Run never tells the container that the browser went away, so
 * the answer is finished and stored regardless. Stopping is a request of its
 * own (api.stopTurn), and a browser that closed its connection can follow the
 * turn from its live snapshot. See research/0044.
 */

import { send } from './csrf.js';

/**
 * Send a message and invoke `handlers` for each event as it arrives.
 *
 * Returns an AbortController; .abort() stops *reading* the stream.
 *
 * `onFinish` is passed whether the stream actually finished. A turn that ends
 * without a `done` frame did not complete - the phone was backgrounded and the
 * fetch was killed, the network dropped - and on Cloud Run the turn is still
 * running without it. Telling the caller which of the two happened is what lets
 * it go and find the turn instead of leaving a half answer on screen until
 * somebody reloads the page. See research/0029 and 0044.
 */
export function streamChat(payload, handlers) {
  const controller = new AbortController();
  // Set by the `done` frame, which the server sends last and only on the way
  // out of a completed turn.
  let completed = false;

  (async () => {
    try {
      const response = await send('/api/chat', {
        method: 'POST',
        body: JSON.stringify(payload),
        signal: controller.signal,
      });

      if (!response.ok) {
        handlers.onError?.(`The request failed (${response.status}). Nothing was sent.`, 'refused');
        return;
      }

      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        buffer += value;

        // SSE frames are separated by a blank line. Anything after the last
        // separator is an incomplete frame, so it stays in the buffer.
        const frames = buffer.split('\n\n');
        buffer = frames.pop();

        for (const frame of frames) {
          const event = parseFrame(frame);
          if (!event) continue;
          if (event.name === 'done') completed = true;
          dispatch(event, handlers);
        }
      }
    } catch (error) {
      if (error.name === 'AbortError') {
        handlers.onAbort?.();
      } else {
        console.error(error);
        handlers.onError?.('The connection was lost before the answer started.', 'lost');
      }
    } finally {
      handlers.onFinish?.(completed);
    }
  })();

  return controller;
}

function parseFrame(frame) {
  let name = 'message';
  const dataLines = [];

  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) name = line.slice(6).trim();
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
  }

  if (!dataLines.length) return null;
  try {
    return { name, data: JSON.parse(dataLines.join('\n')) };
  } catch {
    return null;
  }
}

function dispatch({ name, data }, handlers) {
  switch (name) {
    case 'meta': handlers.onMeta?.(data); break;
    case 'delta': handlers.onDelta?.(data.text); break;
    case 'thinking': handlers.onThinking?.(data.text); break;
    case 'thinking_done': handlers.onThinkingDone?.(data); break;
    case 'tool': handlers.onTool?.(data); break;
    case 'tool_status': handlers.onToolStatus?.(data); break;
    case 'tool_result': handlers.onToolResult?.(data); break;
    case 'citation_check': handlers.onCitationCheck?.(data); break;
    case 'queued': handlers.onQueued?.(data); break;
    case 'done': handlers.onDone?.(data); break;
    case 'error': handlers.onError?.(data.message, 'failed'); break;
    // Anything else is a card a tool made (`file`, `image`, `dashboard`, or one of
    // the app's own types), sent as the segment it is stored as.
    default: if (data.type === name) handlers.onSegment?.(data);
  }
}
