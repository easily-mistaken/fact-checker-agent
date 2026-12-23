/** Shared helpers for the page tests (spec 0015, AC-24, AC-25). */

import { render } from "@testing-library/react";
import axe from "axe-core";
import { StrictMode } from "react";
import { App } from "../App";

/**
 * Render the app at `path`, with optional router state (React Router keeps it under `usr`). `strict`
 * wraps it in StrictMode, whose double effect run in dev makes (and aborts) an extra request.
 */
export function renderAt(path: string, routerState?: unknown, strict = false) {
  window.history.pushState(routerState === undefined ? {} : { usr: routerState, key: "test", idx: 0 }, "", path);
  return render(
    strict ? (
      <StrictMode>
        <App />
      </StrictMode>
    ) : (
      <App />
    ),
  );
}

export async function axeViolations(container: HTMLElement): Promise<string[]> {
  // Contrast is off under jsdom, which cannot compute it; the token tests and the browser test cover it.
  const results = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
  return results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}
