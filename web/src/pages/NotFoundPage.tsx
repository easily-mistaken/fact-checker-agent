import { Link } from "react-router";
import { Stamp } from "../components/Stamp";

/** Any frontend path with no page. API paths never reach here: the server answers them with JSON. */
export function NotFoundPage() {
  return (
    <section className="flex flex-col items-start gap-5 py-10">
      <Stamp status="failed" />
      <h1 className="m-0 text-h2">No page here.</h1>
      <p className="m-0 font-hand text-note text-graphite">Nothing on this proof to check.</p>
      <Link
        to="/"
        className="inline-flex min-h-11 items-center font-record text-label font-bold text-stamp-ink uppercase underline underline-offset-4"
      >
        Back to the start
      </Link>
    </section>
  );
}
