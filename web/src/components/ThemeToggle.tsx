import { chooseTheme, useTheme } from "../lib/theme";

/**
 * Switches between paper and chalkboard. The label names the theme a click gives, so it reads as an action;
 * the choice is saved, and until the first click the page follows the system.
 */
export function ThemeToggle() {
  const theme = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      onClick={() => chooseTheme(next)}
      className="inline-flex min-h-11 cursor-pointer items-center gap-2 border-0 bg-transparent p-0 font-record text-label font-bold text-stamp-ink uppercase underline-offset-4 hover:underline"
    >
      {next === "light" ? (
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 fill-none stroke-current stroke-2">
          <circle cx="12" cy="12" r="4" />
          <path
            d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"
            strokeLinecap="round"
          />
        </svg>
      ) : (
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 fill-none stroke-current stroke-2">
          <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" strokeLinejoin="round" />
        </svg>
      )}{" "}
      <span>
        <span className="visually-hidden">Switch to</span> {next} <span className="visually-hidden">theme</span>
      </span>
    </button>
  );
}
