/**
 * Icons from the one sprite, static/icons.svg (research/0075, D5).
 */

const SPRITE = document.querySelector('meta[name="icon-sprite"]').content;
const SVG = 'http://www.w3.org/2000/svg';

/** An icon by its name in the sprite, decorative: whatever holds it carries the label. */
export function icon(name) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG, 'use');
  use.setAttribute('href', `${SPRITE}#${name}`);
  svg.append(use);
  return svg;
}

/** A button that is only an icon, with the words it stands for as its name and tooltip. */
export function iconButton(name, label, onClick = null) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'icon-button';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.append(icon(name));
  if (onClick) button.addEventListener('click', onClick);
  return button;
}
