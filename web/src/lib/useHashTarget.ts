/**
 * Click to claim (spec 0015, AC-21): the element the URL hash names, kept in step with `hashchange`.
 *
 * Following an in page link (a mark's `#claim-<id>`, a card's `#mark-<id>`) moves focus to its target,
 * since the browser only scrolls. On a direct visit the browser scrolls before the target exists, so the
 * first time the target renders the hook scrolls it into view and focuses it, once. A hash that names no
 * element changes nothing, and when the target leaves the page focus stays where it is. Once the page
 * is `settled` (the claims are known) and the target is still missing, the hook stops waiting, so a stale
 * hash never pulls focus later when some other update happens to render a matching element.
 */

import { useEffect, useRef, useState } from "react";

function currentTarget(): string {
  return decodeURIComponent(window.location.hash.replace(/^#/, ""));
}

/**
 * The id the hash names (empty for none). `rendered` changes when new content may hold the target;
 * `settled` says the content that could hold it has arrived, so a missing target will not appear.
 */
export function useHashTarget(rendered: unknown, settled: boolean): string {
  const [target, setTarget] = useState(currentTarget);
  const pending = useRef(target !== "");

  useEffect(() => {
    const onHashChange = () => {
      const id = currentTarget();
      setTarget(id);
      pending.current = false;
      const element = id === "" ? null : document.getElementById(id);
      element?.focus({ preventScroll: true }); // the browser has scrolled to it already
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `rendered` is the trigger: run when new content lands
  useEffect(() => {
    if (!pending.current || target === "") {
      return;
    }
    const element = document.getElementById(target);
    if (element !== null) {
      pending.current = false;
      element.scrollIntoView?.();
      element.focus({ preventScroll: true });
    } else if (settled) {
      pending.current = false; // the claims are in and the target is not among them: stop waiting
    }
  }, [target, rendered, settled]);

  return target;
}
