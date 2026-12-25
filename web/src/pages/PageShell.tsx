import type { ReactNode } from "react";
import { Link } from "react-router";
import { RoughShape } from "../components/RoughShape";
import { buttonVariants } from "../components/ui/button";
import { cn } from "../lib/cn";

/** The masthead, a skip link, the main column, and the footer every page shares. */

/** The project's repository: the masthead asks you to star it. A plain link; the page fetches nothing from it. */
export const REPO_URL = "https://github.com/easily-mistaken/fact-checker-agent";

export interface PageShellProps {
  children: ReactNode;
}

export function PageShell({ children }: PageShellProps) {
  return (
    <div className="sheet mx-auto flex min-h-screen w-full max-w-6xl flex-col wide:min-h-[calc(100vh-96px)]">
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
          <ul className="m-0 flex list-none flex-wrap items-center gap-x-5 gap-y-2 p-0">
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
                className={cn(buttonVariants({ variant: "primary" }), "gap-2 no-underline")}
              >
                <RoughShape
                  shape="box"
                  seedKey="star-on-github"
                  width={180}
                  height={44}
                  stroke="ink"
                  tone="stamp-ink"
                  className="pointer-events-none absolute inset-0 size-full"
                />
                <svg aria-hidden="true" viewBox="0 0 24 24" className="relative size-4 fill-current">
                  <path d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2c-3.3.7-4-1.6-4-1.6-.6-1.4-1.4-1.8-1.4-1.8-1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.5 1 .1-.8.4-1.3.7-1.6-2.7-.3-5.5-1.3-5.5-6 0-1.2.5-2.3 1.3-3.1-.2-.4-.6-1.6 0-3.2 0 0 1-.3 3.4 1.2a11.5 11.5 0 0 1 6 0C17.3 4.7 18.3 5 18.3 5c.6 1.6.2 2.8.1 3.2.8.8 1.3 1.9 1.3 3.1 0 4.6-2.8 5.6-5.5 5.9.5.4.9 1.1.9 2.2v3.3c0 .3.2.7.8.6A12 12 0 0 0 12 .3" />
                </svg>{" "}
                <span className="relative">Star on GitHub</span>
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
