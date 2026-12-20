interface Pending {
  resolve: (value: any) => void;
  reject: (err: Error) => void;
}

/** Thin client for public/ffmpeg/worker.js (ffmpeg.wasm core in a classic worker). */
export class FfmpegClient {
  private worker: Worker | null = null;
  private seq = 0;
  private pending = new Map<number, Pending>();

  private ensureWorker(): Worker {
    if (this.worker) return this.worker;
    const w = new Worker(chrome.runtime.getURL('ffmpeg/worker.js'));
    w.onmessage = (ev: MessageEvent) => {
      const msg = ev.data;
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'log' || msg.type === 'progress') return;
      const p = this.pending.get(msg.id);
      if (!p) return;
      this.pending.delete(msg.id);
      if (msg.type === 'error') p.reject(new Error(msg.message || 'ffmpeg worker error'));
      else p.resolve(msg.result);
    };
    w.onerror = (ev) => {
      const err = new Error(`ffmpeg worker crashed: ${ev.message || 'unknown error'}`);
      for (const p of this.pending.values()) p.reject(err);
      this.pending.clear();
    };
    this.worker = w;
    return w;
  }

  private call<T>(type: string, payload?: unknown, transfer: Transferable[] = []): Promise<T> {
    const w = this.ensureWorker();
    const id = ++this.seq;
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      w.postMessage({ id, type, payload }, transfer);
    });
  }

  load(): Promise<boolean> {
    return this.call<boolean>('load');
  }

  async writeFile(path: string, data: Uint8Array): Promise<void> {
    const buf = data.byteOffset === 0 && data.byteLength === data.buffer.byteLength ? data.buffer : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    await this.call('writeFile', { path, data }, [buf as ArrayBuffer]);
  }

  readFile(path: string): Promise<Uint8Array> {
    return this.call<Uint8Array>('readFile', { path });
  }

  unlink(path: string): Promise<boolean> {
    return this.call<boolean>('unlink', { path });
  }

  exec(args: string[]): Promise<{ code: number; logs: string[] }> {
    return this.call<{ code: number; logs: string[] }>('exec', { args });
  }

  terminate(): void {
    if (!this.worker) return;
    this.worker.terminate();
    this.worker = null;
    const err = new Error('ffmpeg terminated');
    for (const p of this.pending.values()) p.reject(err);
    this.pending.clear();
  }
}
