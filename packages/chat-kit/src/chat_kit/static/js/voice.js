/**
 * Dictation: press the microphone, talk, press it again (shared-tools 0016 D2).
 *
 * The words appear in the box as they are said, and the question is sent by Send as if
 * it had been typed. Dictation never sends anything on its own, because "utilisation, um,
 * for nurses" is what you want to fix before it is asked.
 *
 * **The provider has no streaming route** (`transcription.py`), which shapes this file.
 * MediaRecorder hands over a slice every second, and each request sends the whole
 * recording so far and replaces the dictated words with what comes back. Every answer is
 * a fresh transcription of the whole utterance, so nothing is stitched across a boundary.
 *
 * **Pressing stop leaves a request still to make.** The button takes a third state while
 * it is made, because a control that looks unchanged after a press reads as one that did
 * not take it; and the request already in flight is abandoned, since it transcribes less
 * than the recording now holds (the clinic app's research 0148).
 */

import { setDraft } from './composer.js';
import { send } from './csrf.js';
import { el } from './dom.js';
import { pageSettings } from './models.js';
import { showToast } from './ui.js';

// How much speech to add before asking again. The round trip is about 1.4 s whatever the
// clip's length, so this interval adds to the lag behind the speaker; only one request is
// ever in flight, so asking more often than that costs nothing extra.
const SLICE_MS = 1000;
// A microphone left open stops itself: nobody dictates a two-minute question.
const MAX_SECONDS = 120;
// Best first. Chrome and Firefox take the first, Safari the third; the server takes all.
const FORMATS = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];

const mic = document.getElementById('mic-button');

const voice = {
  recorder: null,
  opening: false, // permission asked for, microphone not open yet
  stream: null, // released on stop, or the browser's recording light stays on
  chunks: [], // every slice so far; the first carries the container's header
  format: '',
  typed: '', // what was in the box when recording started
  request: null, // the one in flight: { superseded, controller }
  pending: false, // audio arrived while a request was out
  closing: false, // the microphone is shut; the request in flight is the last one
  failure: '',
  stopAt: 0,
};

function supportedFormat() {
  if (!window.MediaRecorder || !navigator.mediaDevices) return '';
  return FORMATS.find((format) => MediaRecorder.isTypeSupported(format)) || '';
}

/** The transcript so far, after whatever was typed before recording began. */
function show(heard) {
  setDraft(voice.typed && heard ? `${voice.typed} ${heard}` : voice.typed + heard);
}

/** Idle, recording, or writing down the last of it. */
function setMic(mode) {
  mic.classList.toggle('recording', mode === 'recording');
  mic.classList.toggle('working', mode === 'working');
  const words = { idle: 'Dictate', recording: 'Stop dictating', working: 'Writing down what you said…' };
  mic.title = words[mode];
  mic.setAttribute('aria-label', words[mode]);
  mic.setAttribute('aria-busy', String(mode === 'working'));
  // A disabled button fires no click, so a press while the last clip is transcribed is
  // not a new recording.
  mic.disabled = mode === 'working';
}

/**
 * Send everything recorded so far and show what comes back. One request at a time: a
 * slice arriving meanwhile is picked up when it returns. Which request is the last is
 * known only on its way out, so `closing` is checked there.
 */
function transcribe() {
  if (voice.request) {
    if (!voice.closing) {
      voice.pending = true;
      return;
    }
    // Stopping does not wait for a request that transcribes less than was said.
    voice.request.superseded = true;
    voice.request.controller.abort();
    voice.request = null;
    voice.pending = false;
  }
  if (!voice.chunks.length) {
    if (voice.closing) finish();
    return;
  }
  const request = { superseded: false, controller: new AbortController() };
  voice.request = request;
  voice.failure = '';
  const form = new FormData();
  form.append('audio', new Blob(voice.chunks, { type: voice.format }), 'speech');
  send('/api/transcribe', { method: 'POST', body: form, signal: request.controller.signal })
    .then(async (response) => {
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      if (!request.superseded) show(data.text || '');
    })
    .catch((error) => {
      if (!request.superseded) voice.failure = error.message;
    })
    .then(() => {
      if (request.superseded) return;
      voice.request = null;
      if (voice.pending) {
        voice.pending = false;
        transcribe();
        return;
      }
      if (!voice.closing) return;
      // A failure mid-sentence is carried by the next request; the last has no next.
      if (voice.failure) showToast(`That recording could not be transcribed: ${voice.failure}`);
      finish();
    });
}

function release() {
  voice.stream?.getTracks().forEach((track) => track.stop());
  voice.stream = null;
  voice.recorder = null;
}

function finish() {
  setMic('idle');
  voice.chunks = [];
  voice.pending = false;
  voice.closing = false;
  el.input.focus();
}

async function start() {
  const format = supportedFormat();
  if (!format) {
    showToast('This browser cannot record audio, so questions here have to be typed.');
    return;
  }
  voice.opening = true;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    // Denied, no microphone, or not a secure context: each is fixed outside this page.
    showToast('Dictation needs the microphone. Allow it for this site in the address bar, then press it again.');
    return;
  } finally {
    voice.opening = false;
  }
  Object.assign(voice, {
    stream,
    format,
    chunks: [],
    request: null,
    pending: false,
    closing: false,
    typed: el.input.value.trim(),
    stopAt: Date.now() + MAX_SECONDS * 1000,
  });
  const recorder = new MediaRecorder(stream, { mimeType: format });
  voice.recorder = recorder;
  recorder.ondataavailable = (event) => {
    if (event.data?.size) voice.chunks.push(event.data);
    transcribe();
    if (!voice.closing && Date.now() >= voice.stopAt) stop();
  };
  // After the last slice is handed over, so it is on its way before the mic is given back.
  recorder.onstop = release;
  // Each slice, appended to those before it, is a playable recording of all of it so far.
  recorder.start(SLICE_MS);
  setMic('recording');
}

/** Close the microphone: the last slice arrives a moment later and is the last request. */
function stop() {
  if (voice.recorder?.state !== 'recording') return;
  setMic('working');
  voice.closing = true;
  voice.recorder.stop();
}

if (pageSettings.dictation_available && supportedFormat()) {
  mic.hidden = false;
  mic.addEventListener('click', () => {
    if (voice.opening || voice.closing) return;
    if (voice.recorder?.state === 'recording') stop();
    else start();
  });
}
