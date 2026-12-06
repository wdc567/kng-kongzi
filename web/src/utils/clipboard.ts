/** Copy text in both secure (HTTPS/localhost) and ordinary HTTP contexts. */
export const copyTextToClipboard = async (text: string): Promise<void> => {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // Insecure HTTP origins and browser permissions can reject this API.
      // Fall through to the selection-based implementation below.
    }
  }

  const textarea = document.createElement('textarea');
  const previouslyFocused = document.activeElement as HTMLElement | null;
  textarea.value = text;
  textarea.readOnly = true;
  textarea.setAttribute('aria-hidden', 'true');
  textarea.style.position = 'fixed';
  textarea.style.left = '-9999px';
  textarea.style.top = '0';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);

  try {
    textarea.focus();
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    if (!document.execCommand('copy')) {
      throw new Error('The browser rejected the fallback copy command');
    }
  } finally {
    textarea.remove();
    previouslyFocused?.focus();
  }
};
