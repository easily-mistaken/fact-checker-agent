import type { ReactNode } from "react";
import { Link } from "react-router";
import { RoughShape } from "../components/RoughShape";

/** The masthead, a skip link, the main column, and the footer every page shares. */

/** The project's repository: the masthead asks you to star it. A plain link; the page fetches nothing from it. */
export const REPO_URL = "https://github.com/easily-mistaken/fact-checker-agent";

export interface PageShellProps {
  children: ReactNode;
}

export function PageShell({ children }: PageShellProps) {
  return (
    <div className="flex min-h-screen flex-col">
      <a
        href="#main"
        className="sr-only font-record text-label font-bold text-stamp-ink uppercase focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-10 focus:inline-flex focus:min-h-11 focus:items-center focus:bg-paper-raised focus:px-4"
      >
        Skip to the content
      </a>
      <header className="mx-auto flex w-full max-w-6xl flex-wrap items-end justify-between gap-4 px-5 pt-8 pb-4 wide:px-8">
        <Link to="/" className="inline-flex min-h-11 items-baseline gap-3 text-ink no-underline">
          <span className="font-print text-h2 font-semibold tracking-tight">factcheck</span>{" "}
          <span className="font-hand text-note text-graphite">the editor's proof</span>
        </Link>
        <nav aria-label="Main">
          <ul className="m-0 flex list-none flex-wrap gap-x-5 p-0">
            <li>
              <Link
                to="/"
                className="inline-flex min-h-11 items-center font-record text-label font-bold text-stamp-ink uppercase underline-offset-4 hover:underline"
              >
                Check an article
              </Link>
            </li>
            <li>
              <Link
                to="/design"
                className="inline-flex min-h-11 items-center font-record text-label font-bold text-stamp-ink uppercase underline-offset-4 hover:underline"
              >
                Design system
              </Link>
            </li>
            <li>
              <a
                href={REPO_URL}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-11 items-center gap-1.5 font-record text-label font-bold text-stamp-ink uppercase underline-offset-4 hover:underline"
              >
                <span aria-hidden="true">★</span> Star on GitHub
                <span className="visually-hidden"> (opens in a new tab)</span>
              </a>
            </li>
          </ul>
        </nav>
        <RoughShape
          shape="line"
          seedKey="masthead-rule"
          width={1100}
          height={8}
          tone="border"
          stroke="ink"
          className="h-2 w-full"
        />
      </header>
      <main id="main" className="mx-auto w-full max-w-6xl flex-1 px-5 py-8 wide:px-8">
        {children}
      </main>
      <footer className="mx-auto w-full max-w-6xl px-5 pt-6 pb-10 wide:px-8">
        <p className="m-0 border-t border-rule pt-4 font-record text-label text-graphite">
          Claims checked by several LLM votes. Verdicts are a starting point for an editor, not a ruling.
        </p>
      </footer>
    </div>
  );
}
