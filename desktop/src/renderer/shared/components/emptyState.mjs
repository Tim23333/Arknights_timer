export function createEmptyState(doc, message) {
  const hint = doc.createElement('p');
  hint.className = 'empty-state';
  hint.textContent = message;
  return hint;
}

// Keep the message in the scrollport so its center follows the visible width.
export function setTableEmptyState(table, message) {
  const hint = table.nextElementSibling;
  if (hint?.classList.contains('table-empty-state')) {
    if (!message) hint.remove();
    else if (hint.textContent !== message) hint.textContent = message;
  } else if (message) {
    const next = createEmptyState(table.ownerDocument, message);
    next.classList.add('table-empty-state');
    table.after(next);
  }
}
