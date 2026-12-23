/**
 * A stand in for the browser's `EventSource` (spec 0015, AC-25): each instance records itself, and the
 * test drives it with `emit`, `end`, and `refuse`. Install with `vi.stubGlobal("EventSource", ...)`.
 */

type Listener = (event: MessageEvent<string>) => void;

export class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];

  readonly CONNECTING = 0;
  readonly OPEN = 1;
  readonly CLOSED = 2;
  readonly url: string;
  readyState = FakeEventSource.CONNECTING;
  onerror: ((event: Event) => void) | null = null;
  onopen: ((event: Event) => void) | null = null;
  private readonly listeners = new Map<string, Listener[]>();

  constructor(url: string | URL) {
    this.url = String(url);
    FakeEventSource.instances.push(this);
  }

  static reset(): void {
    FakeEventSource.instances = [];
  }

  /** The instances still open (not closed by the page). */
  static open(): FakeEventSource[] {
    return FakeEventSource.instances.filter((s) => s.readyState !== FakeEventSource.CLOSED);
  }

  static latest(): FakeEventSource {
    const last = FakeEventSource.instances.at(-1);
    if (last === undefined) {
      throw new Error("no EventSource was opened");
    }
    return last;
  }

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  removeEventListener(type: string, listener: Listener): void {
    this.listeners.set(
      type,
      (this.listeners.get(type) ?? []).filter((l) => l !== listener),
    );
  }

  close(): void {
    this.readyState = FakeEventSource.CLOSED;
  }

  /** Deliver one message, as the browser would. */
  emit(event: string, data: unknown, id?: number): void {
    this.readyState = FakeEventSource.OPEN;
    this.onopen?.(new Event("open"));
    const message = new MessageEvent<string>(event, {
      data: JSON.stringify(data),
      lastEventId: id === undefined ? "" : String(id),
    });
    for (const listener of this.listeners.get(event) ?? []) {
      listener(message);
    }
  }

  /** A refused stream (a 503 or 404): the browser closes it and never retries. */
  refuse(): void {
    this.readyState = FakeEventSource.CLOSED;
    this.onerror?.(new Event("error"));
  }

  /** A dropped connection the browser is already retrying, with `Last-Event-ID`. */
  drop(): void {
    this.readyState = FakeEventSource.CONNECTING;
    this.onerror?.(new Event("error"));
  }
}
