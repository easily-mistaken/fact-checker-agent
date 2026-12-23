/**
 * A name for an article, read from its own text: the API stores no title. In order: a Markdown heading on
 * the first line; a short first line on its own (a title line); else the opening sentence, cut at a word
 * boundary to about `MAX` characters with an ellipsis, never ending on a small joining word.
 */

const MAX = 60;
const HEADING = /^#{1,6}\s+(.+?)\s*#*\s*$/;
const SENTENCE = /^(.+?[.!?])(?=\s|$)/s;
const JOINERS = new Set([
  "a",
  "an",
  "and",
  "as",
  "at",
  "by",
  "for",
  "from",
  "in",
  "of",
  "on",
  "or",
  "the",
  "to",
  "who",
  "with",
]);

function shorten(text: string): string {
  if (text.length <= MAX) {
    return text;
  }
  const words = text.slice(0, MAX + 1).split(/\s+/);
  words.pop(); // the word the cut went through
  while (words.length > 1 && JOINERS.has((words.at(-1) ?? "").toLowerCase().replace(/[,;:]$/, ""))) {
    words.pop();
  }
  return `${words.join(" ").replace(/[,;:]$/, "")}…`;
}

export function articleTitle(body: string): string | null {
  const lines = body.trim().split("\n");
  const first = lines[0]?.trim() ?? "";
  if (first.length === 0) {
    return null;
  }
  const heading = HEADING.exec(first);
  if (heading?.[1] !== undefined) {
    return shorten(heading[1]);
  }
  const alone = lines.length === 1 || (lines[1] ?? "").trim() === "";
  if (alone && lines.length > 1 && first.length <= 90 && !/[.!?:;,]$/.test(first)) {
    return first;
  }
  const paragraph =
    body
      .trim()
      .split(/\n\s*\n/)[0]
      ?.replace(/\s+/g, " ") ?? first;
  const sentence = SENTENCE.exec(paragraph)?.[1] ?? paragraph;
  const bare = sentence.length <= MAX ? sentence.replace(/\.$/, "") : sentence;
  return shorten(bare);
}
