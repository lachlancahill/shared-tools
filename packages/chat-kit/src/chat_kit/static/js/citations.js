/**
 * What a checked citation looks like in an answer, and the check's summary under it
 * (research/0067). Where the marks go is chat-ui's (message.js, research/0078).
 */

// How much attention each checker badge deserves, and what it means in this app.
// Three levels because most badges are context rather than faults: counting them
// all as "need review" flagged sound citations (research/0067). A badge not listed
// here shows as a note, under its own name.
const CITATION_BADGES = {
  'not in the corpus': ['problem', 'This citation matched nothing in the corpus, so nothing about it was checked. It may be real but not held, or it may be wrong.'],
  'pinpoint does not exist': ['problem', 'The decision has no paragraph with this number.'],
  'quote not found at the pinpoint': ['problem', 'The quoted words are not in the pinpointed paragraphs or the paragraph either side. The quote or the pinpoint may be wrong.'],
  overruled: ['problem', "The court's own Cases Cited list records this decision as overruled."],
  revoked: ['problem', 'This rule is no longer in force. The source says when it went.'],
  'not read in context': ['caution', 'The source exists, but the model did not open this passage in this conversation. It may have seen only a search result, or be citing from memory. Open it and check it says what the answer says.'],
  dissent: ['caution', 'This passage is in dissenting reasons: it is not the law the court laid down.'],
  plurality: ['caution', 'These reasons were signed by fewer than half the bench: no single set of reasons spoke for the court.'],
  'party submission': ['caution', "This paragraph sets out a party's argument, not the court's view."],
  'court below': ['caution', "This paragraph describes the decision under appeal, not the court's view."],
  reframed: ['caution', "The court's own Cases Cited list records this decision as reframed or restated."],
  'overruled? (machine-classified)': ['caution', 'A model reading later decisions thought this one may have been overruled. Such labels are often wrong, so treat it as a question.'],
  concurrence: ['note', "This passage is in concurring reasons: they agree with the result, not necessarily with the majority's reasoning."],
  'separate reasons': ['note', 'This passage is in separate reasons, not the reasons of the court.'],
  'no pinpoint': ['note', "Cited without a pinpoint, so only the decision's existence was checked."],
  'pinpoint not checkable': ['note', 'This decision has no numbered paragraphs in the corpus, so the pinpoint could not be checked.'],
  'metadata only: text not in the corpus': ['note', 'The corpus knows this decision from its citations but does not hold its text, so nothing it says was checked.'],
  'reframed? (machine-classified)': ['note', 'A model reading later decisions thought this one may have been reframed. Such labels are often wrong, so treat it as a question.'],
};
const CITATION_MARKS = { verified: '✓', not_checkable: '~', unverified: '✗' };

function badgeLevel(badge) {
  return CITATION_BADGES[badge]?.[0] || 'note';
}

/** One citation's level: its worst badge, or a problem if the check itself failed. */
function citationLevel(citation) {
  const levels = (citation.badges || []).map(badgeLevel);
  if (citation.status === 'unverified' || levels.includes('problem')) return 'problem';
  return levels.includes('caution') ? 'caution' : 'fine';
}

/** The mark and badges for one citation, built as elements so nothing is parsed as HTML. */
export function citationMarks(citation) {
  const span = document.createElement('span');
  span.className = 'citation-marks';
  const part = (className, text, title) => {
    // Only the app's owned source route is linked, never a model/stored URL.
    const owned = citation.link?.startsWith('/api/conversations/');
    const node = document.createElement(owned ? 'a' : 'span');
    if (owned) {
      node.href = citation.link;
      node.target = '_blank';
      node.rel = 'noopener';
    }
    node.className = className;
    node.textContent = text;
    node.title = title;
    span.appendChild(node);
  };
  const found = citation.status === 'verified' ? 'Source and pinpoint found' : citation.status.replaceAll('_', ' ');
  part(
    `citation-mark citation-${citationLevel(citation)}`,
    CITATION_MARKS[citation.status] || '✗',
    `${citation.name || citation.text}: ${found}. Not checked: that the passage says what the answer says it does.`,
  );
  for (const badge of citation.badges || []) {
    part(`citation-badge citation-badge-${badgeLevel(badge)}`, badge, CITATION_BADGES[badge]?.[1] || badge);
  }
  return span;
}

/**
 * The foot of a checked answer: a one-line count, and what the marks do and do not
 * establish. The marks themselves are in the text. Checker output is app-authored
 * data, separate from the model's Markdown.
 */
export function showCitationCheck(element, { status, citations = [], snapshot = '' }) {
  let panel = element.querySelector('.citation-check');
  if (!panel) {
    panel = document.createElement('details');
    panel.className = 'citation-check';
    element._actions.before(panel);
  }
  panel.replaceChildren();
  const summary = document.createElement('summary');
  const labels = {
    checking: 'Checking citations…',
    pending: 'Citations are unchecked while this answer is being written.',
    failed: 'Citation checking failed — this answer is unchecked.',
    unchecked: 'Partial answer — citations unchecked.',
  };
  const levels = citations.map(citationLevel);
  const problems = levels.filter((level) => level === 'problem').length;
  const cautions = levels.filter((level) => level === 'caution').length;
  summary.textContent = labels[status] || (citations.length
    ? [
      `Citation checks: ${citations.length} recognized`,
      problems && `${problems} ${problems === 1 ? 'problem' : 'problems'}`,
      cautions && `${cautions} to open and read`,
    ].filter(Boolean).join(' · ')
    : 'No citations recognized — unrecognized citations are unchecked.');
  panel.appendChild(summary);
  // Says why the panel is here in every state. "When this chat started" because a
  // chat keeps the groups it was created with, whatever the project says later (0062).
  const origin = document.createElement('p');
  origin.textContent = "Citation checks come with the New Zealand law tools, which were enabled in this chat's project when this chat started.";
  panel.appendChild(origin);
  if (status !== 'checked') return;
  const note = document.createElement('p');
  note.textContent = 'Each recognized citation has its mark beside it in the answer: open a mark or badge to read the source. Checks cover recognized sources, pinpoints and quotations, not legal support or correctness. Citations with no mark were not recognized and are not verified.'
    + (snapshot ? ` Snapshot: ${snapshot}.` : '');
  panel.appendChild(note);
  // Marked when the answer settles, over its last drawing (message.js).
  element._citations = citations;
}
