/**
 * Readers for `tokens.css` and `design.md`, and the WCAG contrast formula, used by the token tests
 * (spec 0013, AC-1, AC-2). Pure functions over text; no file access here.
 */

export type ColourTable = Record<string, string>;

export interface CssTokens {
  /** Every variable on the top level `:root`. */
  light: ColourTable;
  /** The variables the dark `prefers-color-scheme` block sets again. */
  dark: ColourTable;
  /** The variables the toggle's `:root[data-theme="dark"]` block sets; must equal `dark`. */
  darkChoice: ColourTable;
}

function normalise(value: string): string {
  return value.trim().replace(/\s+/g, " ").toLowerCase();
}

function declarations(block: string): ColourTable {
  const out: ColourTable = {};
  for (const match of block.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    const [, name, value] = match;
    if (name !== undefined && value !== undefined) {
      out[name] = normalise(value);
    }
  }
  return out;
}

/** The body of the first `{...}` block that starts at or after `from`, braces balanced. */
function blockAfter(text: string, from: number): string {
  const open = text.indexOf("{", from);
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === "{") {
      depth++;
    } else if (text[i] === "}") {
      depth--;
      if (depth === 0) {
        return text.slice(open + 1, i);
      }
    }
  }
  throw new Error("unbalanced braces");
}

export function parseTokensCss(source: string): CssTokens {
  const text = source.replace(/\/\*[\s\S]*?\*\//g, "");
  const rootAt = text.search(/^:root\s*\{/m);
  const darkAt = text.search(/@media\s*\(prefers-color-scheme:\s*dark\)/);
  const choiceAt = text.search(/^:root\[data-theme="dark"\]\s*\{/m);
  if (rootAt < 0 || darkAt < 0 || choiceAt < 0) {
    throw new Error(
      'tokens.css needs a top level :root, a dark prefers-color-scheme block, and :root[data-theme="dark"]',
    );
  }
  const darkMedia = blockAfter(text, darkAt);
  return {
    light: declarations(blockAfter(text, rootAt)),
    dark: declarations(blockAfter(darkMedia, 0)),
    darkChoice: declarations(blockAfter(text, choiceAt)),
  };
}

export interface DesignTokens {
  /** From the colour table: `| Token | Paper (light) | Chalkboard (dark) | Use |`. */
  colours: Record<string, { light: string; dark: string }>;
  /** From every `| Token | Value | Use |` table. */
  scale: ColourTable;
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\||\|$/g, "")
    .split("|")
    .map((c) => c.trim());
}

function unquote(cell: string): string {
  return normalise(cell.replace(/^`|`$/g, ""));
}

export function parseDesignTokens(markdown: string): DesignTokens {
  const colours: DesignTokens["colours"] = {};
  const scale: ColourTable = {};
  let header: string[] = [];
  for (const line of markdown.split("\n")) {
    if (!line.trim().startsWith("|")) {
      header = [];
      continue;
    }
    const row = cells(line);
    if (header.length === 0) {
      header = row;
      continue;
    }
    const name = row[0]?.match(/^`(--[\w-]+)`$/)?.[1];
    if (name === undefined || header[0] !== "Token") {
      continue;
    }
    if (header[1]?.startsWith("Paper") && header[2]?.startsWith("Chalkboard")) {
      colours[name] = { light: unquote(row[1] ?? ""), dark: unquote(row[2] ?? "") };
    } else if (header[1] === "Value") {
      scale[name] = unquote(row[1] ?? "");
    }
  }
  return { colours, scale };
}

export interface ContrastRow {
  foreground: string;
  background: string;
  needs: number;
  paper: number;
  chalkboard: number;
}

/** The `| Foreground | Background | Needs | Paper | Chalkboard | Why |` table. */
export function parseContrastTable(markdown: string): ContrastRow[] {
  const rows: ContrastRow[] = [];
  let inTable = false;
  for (const line of markdown.split("\n")) {
    const trimmed = line.trim();
    if (trimmed.startsWith("| Foreground |")) {
      inTable = true;
      continue;
    }
    if (!inTable) {
      continue;
    }
    if (!trimmed.startsWith("|")) {
      break;
    }
    const row = cells(trimmed);
    const fg = row[0]?.match(/^`(--[\w-]+)`$/)?.[1];
    const bg = row[1]?.match(/^`(--[\w-]+)`$/)?.[1];
    if (fg === undefined || bg === undefined) {
      continue;
    }
    rows.push({
      foreground: fg,
      background: bg,
      needs: Number(row[2]),
      paper: Number(row[3]),
      chalkboard: Number(row[4]),
    });
  }
  return rows;
}

function channel(value: number): number {
  const c = value / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  const match = hex.trim().match(/^#([0-9a-f]{6})$/i);
  if (match?.[1] === undefined) {
    throw new Error(`not a 6 digit hex colour: ${hex}`);
  }
  const n = Number.parseInt(match[1], 16);
  return 0.2126 * channel((n >> 16) & 0xff) + 0.7152 * channel((n >> 8) & 0xff) + 0.0722 * channel(n & 0xff);
}

/** The WCAG 2 contrast ratio of two hex colours. */
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}
