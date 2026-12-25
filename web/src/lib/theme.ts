/**
 * The theme toggle. With no saved choice the page follows the system (`prefers-color-scheme` in tokens.css);
 * a choice is saved in localStorage and set as `data-theme` on `<html>`, which tokens.css reads first.
 * `main.tsx` calls `applyStoredTheme()` before React renders, so a saved choice never flashes the other theme.
 */

import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

export const THEME_KEY = "factcheck-theme";
const THEME_EVENT = "factcheck-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

function isTheme(value: unknown): value is Theme {
  return value === "light" || value === "dark";
}

/** The saved choice, or null when there is none or storage is blocked. */
export function storedTheme(): Theme | null {
  try {
    const value = window.localStorage.getItem(THEME_KEY);
    return isTheme(value) ? value : null;
  } catch {
    return null;
  }
}

export function systemTheme(): Theme {
  return window.matchMedia?.(DARK_QUERY).matches ? "dark" : "light";
}

/** The theme the page shows: the saved choice, else the system's. */
export function currentTheme(): Theme {
  return storedTheme() ?? systemTheme();
}

/** Set `data-theme` from the saved choice, or remove it so the CSS follows the system. */
export function applyStoredTheme(): void {
  const theme = storedTheme();
  if (theme === null) {
    delete document.documentElement.dataset.theme;
  } else {
    document.documentElement.dataset.theme = theme;
  }
}

/** Save a choice and show it now. Storage that is blocked still switches the page for this visit. */
export function chooseTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Private modes can refuse storage; the attribute below still switches the page until it reloads.
  }
  document.documentElement.dataset.theme = theme;
  window.dispatchEvent(new Event(THEME_EVENT));
}

/** Calls `onChange` when the shown theme may have changed: a choice here, in another tab, or the system's. */
export function subscribeTheme(onChange: () => void): () => void {
  const dark = window.matchMedia?.(DARK_QUERY);
  const onStorage = (event: StorageEvent) => {
    if (event.key === THEME_KEY) {
      applyStoredTheme();
      onChange();
    }
  };
  dark?.addEventListener("change", onChange);
  window.addEventListener(THEME_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    dark?.removeEventListener("change", onChange);
    window.removeEventListener(THEME_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

/** The shown theme, kept current. */
export function useTheme(): Theme {
  return useSyncExternalStore(subscribeTheme, currentTheme, () => "light");
}
