/**
 * The row under an answer: copy, try again, Word, and what it ran on.
 */

import { copyButton } from '/chat-ui/icons.js';
import { formatCost } from './format.js';
import { icon, iconButton } from './icons.js';
import { attachMenu } from './menu.js';
import { answerText } from './message.js';
import { effortName, modelName } from './models.js';
import { markSources, showSources } from './sources.js';

/**
 * Offer what can be done with an answer, once it is stored or has ended.
 *
 * Word is the stored answer as a .docx, converted by the server from its markdown
 * (research/0074, R3): a plain link with `download`, so nothing is fetched until it
 * is clicked, and only once the message has an id. Try again is an edit sent
 * unchanged (0054), so it cuts everything below; it is drawn on every answer and
 * shown on the last only, so nobody loses a thread to a stray click.
 */
export function offerAnswerActions(message, answer, retry) {
  const { conversationId, id, modelId, effort, cost } = answer;
  const actions = message._actions;
  actions.replaceChildren();
  const copy = copyButton('Copy', () => answerText(message));
  const again = iconButton('rotate-cw', 'Try again', retry);
  again.classList.add('try-again');
  if (answerText(message)) actions.append(copy);
  actions.append(again);

  if (conversationId && id && answerText(message)) {
    const word = document.createElement('a');
    word.className = 'icon-button';
    word.title = 'Download as Word';
    word.setAttribute('aria-label', 'Download as Word');
    word.href = `/api/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(id)}/docx`;
    word.download = '';
    word.append(icon('file-text'));
    actions.append(word);
  }

  const meta = [modelName(modelId), effort && effortName(effort), cost ? formatCost(cost) : '']
    .filter(Boolean)
    .join(' · ');
  const more = iconButton('ellipsis', 'More');
  attachMenu(more, 'More', () => [
    { icon: 'copy', label: 'Copy as plain text', run: () => copyPlain(message) },
    // Beside the row on a screen that can hover; here for one that cannot.
    ...(meta ? [{ label: meta }] : []),
  ]);
  if (answerText(message)) actions.append(more);

  const count = markSources(message);
  if (count) {
    const sources = document.createElement('button');
    sources.type = 'button';
    sources.className = 'sources-button';
    sources.append(icon('globe'), count === 1 ? '1 source' : `${count} sources`);
    sources.addEventListener('click', () => showSources(message));
    actions.append(sources);
  }

  if (meta) {
    const line = document.createElement('span');
    line.className = 'message-meta';
    line.textContent = meta;
    actions.append(line);
  }
}

// What is on screen, so a list is a list and a table is tabs, with no markdown.
function copyPlain(message) {
  const text = [...message._timeline.querySelectorAll('.message-content')].map((block) => block.innerText.trim());
  navigator.clipboard.writeText(text.filter(Boolean).join('\n\n'));
}
