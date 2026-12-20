import { describe, expect, it } from 'vitest';
import { AbortError, fetchBytes, isAbortError, mapPool } from '../src/shared/pool';

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe('mapPool', () => {
  it('preserves order and never exceeds the concurrency limit', async () => {
    let active = 0;
    let maxActive = 0;
    const items = Array.from({ length: 9 }, (_, i) => i);
    const results = await mapPool(items, 3, async (n) => {
      active++;
      maxActive = Math.max(maxActive, active);
      await sleep(5 + (n % 3) * 4);
      active--;
      return n * 2;
    });
    expect(results).toEqual(items.map((n) => n * 2));
    expect(maxActive).toBeLessThanOrEqual(3);
    expect(maxActive).toBeGreaterThan(1);
  });

  it('fails fast on the first error and stops pulling new items', async () => {
    const started: number[] = [];
    await expect(
      mapPool([0, 1, 2, 3, 4, 5], 2, async (n) => {
        started.push(n);
        if (n === 1) throw new Error('boom');
        await sleep(10);
        return n;
      }),
    ).rejects.toThrow('boom');
    expect(started.length).toBeLessThan(6);
  });

  it('rejects with AbortError when the outer signal is already aborted', async () => {
    const ctrl = new AbortController();
    ctrl.abort();
    await expect(mapPool([1, 2], 2, async (n) => n, ctrl.signal)).rejects.toSatisfy(isAbortError);
  });

  it('stops workers when aborted mid-flight', async () => {
    const ctrl = new AbortController();
    let runs = 0;
    const promise = mapPool([1, 2, 3, 4, 5, 6, 7, 8], 2, async (n, _i, signal) => {
      runs++;
      await new Promise<void>((resolve, reject) => {
        const t = setTimeout(resolve, 50);
        signal.addEventListener('abort', () => {
          clearTimeout(t);
          reject(new AbortError());
        });
      });
      return n;
    }, ctrl.signal);
    await sleep(10);
    ctrl.abort();
    await expect(promise).rejects.toSatisfy(isAbortError);
    expect(runs).toBeLessThanOrEqual(2);
  });

  it('handles empty input', async () => {
    expect(await mapPool([], 4, async () => 1)).toEqual([]);
  });
});

function jsonResponse(body: string, status = 200): Response {
  return new Response(body, { status, headers: { 'content-type': 'text/plain' } });
}

describe('fetchBytes', () => {
  it('returns bytes on success', async () => {
    const bytes = await fetchBytes('https://x.test/a', { fetchImpl: (async () => jsonResponse('hello')) as typeof fetch });
    expect(new TextDecoder().decode(bytes)).toBe('hello');
  });

  it('retries retryable statuses and succeeds', async () => {
    let calls = 0;
    const bytes = await fetchBytes('https://x.test/a', {
      attempts: 3,
      baseDelayMs: 1,
      fetchImpl: (async () => {
        calls++;
        return calls < 3 ? jsonResponse('err', 503) : jsonResponse('ok');
      }) as typeof fetch,
    });
    expect(calls).toBe(3);
    expect(new TextDecoder().decode(bytes)).toBe('ok');
  });

  it('does not retry permanent HTTP errors', async () => {
    let calls = 0;
    await expect(
      fetchBytes('https://x.test/a', {
        attempts: 3,
        baseDelayMs: 1,
        fetchImpl: (async () => {
          calls++;
          return jsonResponse('nope', 404);
        }) as typeof fetch,
      }),
    ).rejects.toThrow(/HTTP 404/);
    expect(calls).toBe(1);
  });

  it('gives up after the attempt budget', async () => {
    let calls = 0;
    await expect(
      fetchBytes('https://x.test/a', {
        attempts: 3,
        baseDelayMs: 1,
        fetchImpl: (async () => {
          calls++;
          return jsonResponse('err', 500);
        }) as typeof fetch,
      }),
    ).rejects.toThrow(/HTTP 500/);
    expect(calls).toBe(3);
  });

  it('retries on network errors', async () => {
    let calls = 0;
    const bytes = await fetchBytes('https://x.test/a', {
      attempts: 2,
      baseDelayMs: 1,
      fetchImpl: (async () => {
        calls++;
        if (calls === 1) throw new TypeError('Failed to fetch');
        return jsonResponse('ok');
      }) as typeof fetch,
    });
    expect(calls).toBe(2);
    expect(new TextDecoder().decode(bytes)).toBe('ok');
  });

  it('times out a hanging attempt and retries', async () => {
    let calls = 0;
    const bytes = await fetchBytes('https://x.test/a', {
      attempts: 2,
      baseDelayMs: 1,
      timeoutMs: 25,
      fetchImpl: ((_url: string, init?: RequestInit) => {
        calls++;
        if (calls === 1) {
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => reject(init.signal?.reason ?? new Error('aborted')));
          });
        }
        return Promise.resolve(jsonResponse('late ok'));
      }) as typeof fetch,
    });
    expect(calls).toBe(2);
    expect(new TextDecoder().decode(bytes)).toBe('late ok');
  });

  it('aborts promptly with AbortError when the outer signal fires', async () => {
    const ctrl = new AbortController();
    const promise = fetchBytes('https://x.test/a', {
      attempts: 3,
      timeoutMs: 5000,
      signal: ctrl.signal,
      fetchImpl: ((_url: string, init?: RequestInit) => {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        });
      }) as typeof fetch,
    });
    setTimeout(() => ctrl.abort(), 10);
    await expect(promise).rejects.toSatisfy(isAbortError);
  });
});
