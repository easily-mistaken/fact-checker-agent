/**
 * The live connection for one result (spec 0015, AC-12 to AC-14). It opens the article's event stream,
 * folds each message into the state with `foldEvent`, reopens a refused stream after a growing delay,
 * and falls back to polling `GET /articles/{id}` after three refusals in a row.
 *
 * At most one `EventSource` is open per hook, and none after `end`, after unmount, or for an article
 * that is already `done` or `failed`. Under React StrictMode the first mount's cleanup closes its stream.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { type ArticleResource, eventsPath, getArticle } from "./api";
import {
  type Connection,
  foldEvent,
  type ResultState,
  replaceResource,
  STREAM_EVENTS,
  type StreamMessage,
  startState,
} from "./fold";

/** Reopen delays after a refused stream: 5 s, then 10 s, then 20 s, then every 30 s (AC-13). */
export const REOPEN_DELAYS_MS: readonly number[] = [5_000, 10_000, 20_000, 30_000];
/** Refusals in a row before the hook falls back to polling (AC-14). */
export const FAILURES_BEFORE_POLL = 3;
/** How often to poll while the stream is down (AC-14). */
export const POLL_MS = 5_000;
/** How often to try the stream again while polling (AC-14). */
export const STREAM_RETRY_WHILE_POLLING_MS = 30_000;

export function isFinal(status: ArticleResource["status"]): boolean {
  return status === "done" || status === "failed";
}

/**
 * The wait before reopening after `failures` refusals in a row (1 or more). This is AC-13's ladder:
 * 5, 10, then 20 s, so the reopen after the third refusal (the one that starts polling) still waits
 * 20 s, and every reopen after that, while polling, waits `STREAM_RETRY_WHILE_POLLING_MS`.
 */
export function reopenDelay(failures: number, polling: boolean): number {
  if (polling && failures > FAILURES_BEFORE_POLL) {
    return STREAM_RETRY_WHILE_POLLING_MS;
  }
  const index = Math.min(Math.max(failures, 1), REOPEN_DELAYS_MS.length) - 1;
  return REOPEN_DELAYS_MS[index] ?? STREAM_RETRY_WHILE_POLLING_MS;
}

type SetState = (update: (state: ResultState) => ResultState) => void;

/** The connection's moving parts, outside React so one cleanup closes everything (AC-12). */
class StreamController {
  private source: EventSource | null = null;
  private readonly timers = new Set<ReturnType<typeof setTimeout>>();
  private reopenTimer: ReturnType<typeof setTimeout> | null = null;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private failures = 0;
  private polling = false;
  private disposed = false;
  private fetches = new AbortController();

  private readonly id: string;
  private readonly setState: SetState;

  constructor(id: string, setState: SetState) {
    this.id = id;
    this.setState = setState;
  }

  begin(status: ArticleResource["status"]): void {
    if (isFinal(status)) {
      this.setConnection("closed");
    } else {
      this.open();
    }
  }

  restart(resource: ArticleResource): void {
    this.stopAll();
    this.failures = 0;
    this.polling = false;
    this.fetches = new AbortController();
    const final = isFinal(resource.status);
    this.setState(() => startState(resource, final ? "closed" : "idle"));
    if (!final) {
      this.open();
    }
  }

  dispose(): void {
    this.disposed = true;
    this.stopAll();
  }

  private stopAll(): void {
    this.closeSource();
    for (const timer of this.timers) {
      clearTimeout(timer);
    }
    this.timers.clear();
    this.reopenTimer = null;
    this.pollTimer = null;
    this.fetches.abort();
  }

  private later(ms: number, run: () => void): ReturnType<typeof setTimeout> {
    const timer = setTimeout(() => {
      this.timers.delete(timer);
      if (!this.disposed) {
        run();
      }
    }, ms);
    this.timers.add(timer);
    return timer;
  }

  private cancel(timer: ReturnType<typeof setTimeout> | null): void {
    if (timer !== null) {
      clearTimeout(timer);
      this.timers.delete(timer);
    }
  }

  private setConnection(connection: Connection): void {
    if (!this.disposed) {
      this.setState((state) => (state.connection === connection ? state : { ...state, connection }));
    }
  }

  private closeSource(): void {
    if (this.source !== null) {
      this.source.close();
      this.source = null;
    }
  }

  private open(): void {
    this.closeSource();
    this.reopenTimer = null;
    const source = new EventSource(eventsPath(this.id));
    this.source = source;
    if (!this.polling) {
      this.setConnection("open");
    }
    for (const event of STREAM_EVENTS) {
      source.addEventListener(event, (message: MessageEvent<string>) => {
        if (source === this.source) {
          this.receive(event, message);
        }
      });
    }
    source.addEventListener("end", () => {
      if (source === this.source) {
        this.end();
      }
    });
    source.onerror = () => {
      if (source === this.source && source.readyState === EventSource.CLOSED) {
        this.refused();
      }
      // While CONNECTING the browser is already retrying, with Last-Event-ID (AC-13): nothing to do.
    };
  }

  /** Any message: the stream works, so the failure count, the delay, and polling all reset (AC-13, AC-14). */
  private heard(): void {
    this.failures = 0;
    if (this.polling) {
      this.polling = false;
      this.cancel(this.pollTimer);
      this.pollTimer = null;
    }
    this.setConnection("open");
  }

  private receive(event: StreamMessage["event"], message: MessageEvent<string>): void {
    let data: unknown;
    try {
      data = JSON.parse(message.data);
    } catch {
      return; // not ours to show; the next snapshot or poll puts the state right
    }
    const id = Number(message.lastEventId);
    if (!Number.isInteger(id)) {
      return;
    }
    this.heard();
    this.setState((state) => foldEvent(state, { event, id, data } as StreamMessage));
  }

  private end(): void {
    this.heard();
    this.closeSource();
    this.setConnection("closed");
    // One settling read, so the final state is right even if the last status message was missed.
    const signal = this.fetches.signal;
    getArticle(this.id, signal).then(
      (result) => {
        if (result.ok && !this.disposed && !signal.aborted) {
          this.setState((state) => replaceResource(state, result.data));
        }
      },
      () => undefined, // aborted on unmount or restart: the folded state stays
    );
  }

  private refused(): void {
    this.closeSource();
    this.failures += 1;
    if (!this.polling && this.failures >= FAILURES_BEFORE_POLL) {
      this.startPolling();
    } else if (!this.polling) {
      this.setConnection("reopening");
    }
    this.cancel(this.reopenTimer);
    this.reopenTimer = this.later(reopenDelay(this.failures, this.polling), () => this.open());
  }

  private startPolling(): void {
    this.polling = true;
    this.setConnection("polling");
    this.poll();
  }

  private poll(): void {
    // The next poll is set before this one answers, so a slow or failed poll never delays it (AC-14).
    this.pollTimer = this.later(POLL_MS, () => this.poll());
    const signal = this.fetches.signal;
    getArticle(this.id, signal).then(
      (result) => {
        if (!result.ok || this.disposed || signal.aborted || !this.polling) {
          return; // a failed poll is skipped; the next one runs on time
        }
        this.setState((state) => replaceResource(state, result.data));
        if (isFinal(result.data.status)) {
          this.stopAll();
          this.polling = false;
          this.fetches = new AbortController();
          this.setConnection("closed");
        }
      },
      () => undefined,
    );
  }
}

export interface ArticleStream {
  state: ResultState;
  /** Start again from `resource` (a retry): a new stream, unless it is already `done` or `failed`. */
  restart: (resource: ArticleResource) => void;
}

/** Own the live connection for article `id`, starting from `start` (read once, on mount). */
export function useArticleStream(id: string, start: ArticleResource): ArticleStream {
  const [state, setState] = useState<ResultState>(() => startState(start, isFinal(start.status) ? "closed" : "idle"));
  const controller = useRef<StreamController | null>(null);
  const startStatus = useRef(start.status);

  useEffect(() => {
    const current = new StreamController(id, setState);
    controller.current = current;
    current.begin(startStatus.current);
    return () => {
      current.dispose();
      if (controller.current === current) {
        controller.current = null;
      }
    };
  }, [id]);

  const restart = useCallback((resource: ArticleResource) => {
    controller.current?.restart(resource);
  }, []);

  return { state, restart };
}
