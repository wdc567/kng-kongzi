const MIN_SEARCH_LENGTH = 16;
const SEARCH_WINDOW_LENGTHS = [120, 80, 48, 24];

export const normalizeSearchText = (value: string): string => (
  value
    .normalize('NFKC')
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '')
);

export interface SearchSnippet {
  text: string;
  sourceOffset: number;
}

/**
 * Build excerpts instead of requiring the whole chunk to occur verbatim.
 * Parser output commonly spans multiple rendered paragraphs or PDF pages.
 */
export const buildSearchSnippets = (source: string): SearchSnippet[] => {
  const normalized = normalizeSearchText(source);
  if (!normalized) return [];
  if (normalized.length <= MIN_SEARCH_LENGTH) {
    return [{ text: normalized, sourceOffset: 0 }];
  }

  const snippets: SearchSnippet[] = [];
  const seen = new Set<string>();

  for (const requestedLength of SEARCH_WINDOW_LENGTHS) {
    const length = Math.min(requestedLength, normalized.length);
    if (length < MIN_SEARCH_LENGTH) continue;

    const step = Math.max(Math.floor(length / 2), 1);
    const lastStart = Math.max(normalized.length - length, 0);
    const starts: number[] = [];
    for (let start = 0; start <= lastStart; start += step) {
      starts.push(start);
    }
    starts.push(lastStart);

    for (const start of starts) {
      const text = normalized.slice(start, start + length);
      if (seen.has(text)) continue;
      seen.add(text);
      snippets.push({ text, sourceOffset: start });
    }
  }

  return snippets;
};

export interface TextMatch {
  offset: number;
  snippet: SearchSnippet;
}

export const findTextMatch = (
  normalizedTarget: string,
  snippets: SearchSnippet[],
): TextMatch | null => {
  for (const snippet of snippets) {
    const offset = normalizedTarget.indexOf(snippet.text);
    if (offset >= 0) return { offset, snippet };
  }
  return null;
};
