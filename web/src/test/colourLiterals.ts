/** Find colour literals in source text: hex, `rgb(`/`rgba(`, `hsl(`/`hsla(` (spec 0013, AC-3). */

const HEX = /#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b/;
const FUNCTIONS = /\b(?:rgba?|hsla?)\(/i;

/** Each offending line, as `<line number>: <line>`. */
export function colourLiterals(text: string): string[] {
  return text
    .split("\n")
    .flatMap((line, i) => (HEX.test(line) || FUNCTIONS.test(line) ? [`${i + 1}: ${line.trim()}`] : []));
}
