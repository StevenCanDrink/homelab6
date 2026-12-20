export class AbortError extends Error {
  constructor(message = 'Aborted') {
    super(message);
    this.name = 'AbortError';
  }
}

export function isAbortError(e: unknown): boolean {
  return !!e && typeof e === 'object' && (e as { name?: string }).name === 'AbortError';
}

/**
 * Bounded-concurrency map. Fails fast on the first task error and aborts the rest.
 * Results keep the input order.
 */
export async function mapPool<T, R>(
  items: T[],
  concurrency: number,
  fn: (item: T, index: number, signal: AbortSignal) => Promise<R>,
  outerSignal?: AbortSignal,
): Promise<R[]> {
  const results = new Array<R>(items.length);
  if (!items.length) return results;
  const internal = new AbortController();
  const onOuterAbort = () => internal.abort(new AbortError());
  if (outerSignal) {
    if (outerSignal.aborted) throw new AbortError();
    outerSignal.addEventListener('abort', onOuterAbort, { once: true });
  }
  let next = 0;
  let failed = false;
  let firstError: unknown;
  const runner = async () => {
    while (!failed && !internal.signal.aborted) {
      const i = next++;
      if (i >= items.length) return;
      try {
        results[i] = await fn(items[i], i, internal.signal);
      } catch (e) {
        if (!failed) {
          failed = true;
          firstError = e;
          internal.abort();
        }
        return;
      }
    }
  };
  try {
    const workers = Array.from({ length: Math.min(Math.max(1, concurrency), items.length) }, () => runner());
    await Promise.all(workers);
  } finally {
    outerSignal?.removeEventListener('abort', onOuterAbort);
  }
  if (outerSignal?.aborted) throw new AbortError();
  if (failed) throw firstError;
  return results;
}

class HttpStatusError extends Error {}

const RETRYABLE_STATUS = new Set([408, 425, 429, 500, 502, 503, 504]);

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new AbortError());
    const onAbort = () => {
      clearTimeout(timer);
      reject(new AbortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export interface FetchRetryOptions {
  signal?: AbortSignal;
  attempts?: number;
  timeoutMs?: number;
  baseDelayMs?: number;
  fetchImpl?: typeof fetch;
}

/** Fetch a URL as bytes with per-attempt timeout and exponential-backoff retry. */
export async function fetchBytes(url: string, opts: FetchRetryOptions = {}): Promise<Uint8Array> {
  const attempts = Math.max(1, opts.attempts ?? 3);
  const timeoutMs = opts.timeoutMs ?? 30000;
  const baseDelay = opts.baseDelayMs ?? 300;
  const fetchImpl = opts.fetchImpl ?? fetch;
  let lastErr: unknown;
  for (let attempt = 1; attempt <= attempts; attempt++) {
    if (opts.signal?.aborted) throw new AbortError();
    const ctrl = new AbortController();
    const onOuter = () => ctrl.abort();
    opts.signal?.addEventListener('abort', onOuter, { once: true });
    const timer = setTimeout(() => ctrl.abort(new Error('Request timed out')), timeoutMs);
    try {
      const res = await fetchImpl(url, { signal: ctrl.signal, credentials: 'omit' });
      if (res.ok) {
        const buf = await res.arrayBuffer();
        return new Uint8Array(buf);
      }
      if (!RETRYABLE_STATUS.has(res.status)) throw new HttpStatusError(`HTTP ${res.status}`);
      lastErr = new Error(`HTTP ${res.status}`);
    } catch (e) {
      if (e instanceof HttpStatusError) throw e;
      if (opts.signal?.aborted) throw new AbortError();
      lastErr = e;
    } finally {
      clearTimeout(timer);
      opts.signal?.removeEventListener('abort', onOuter);
    }
    if (attempt < attempts) {
      await sleep(baseDelay * 2 ** (attempt - 1) + Math.floor(Math.random() * 50), opts.signal);
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error(String(lastErr));
}
