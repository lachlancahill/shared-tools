/**
 * Numbers as people read them.
 */

export function describeBytes(bytes) {
  if (bytes < 1000) return `${bytes} bytes`;
  if (bytes < 1_000_000) return `${(bytes / 1000).toFixed(1)} KB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

export function formatTokens(tokens) {
  if (tokens < 1000) return String(tokens);
  if (tokens < 1_000_000) return `${Math.round(tokens / 1000)}k`;
  return `${(tokens / 1_000_000).toFixed(1)}M`;
}

export function formatCost(dollars) {
  if (dollars && dollars < 0.005) return '<$0.01';
  return `$${dollars.toFixed(2)}`;
}
