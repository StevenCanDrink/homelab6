import { FFMPEG_OUTPUT, ffmpegInvocation } from '../shared/ffmpegArgs';
import { AbortError, fetchBytes, isAbortError, mapPool } from '../shared/pool';
import type { Job, JobPlan } from '../shared/types';
import { FfmpegClient } from './ffmpegClient';

const CONCURRENCY = 4;
const SEGMENT_ATTEMPTS = 3;
const SEGMENT_TIMEOUT_MS = 30000;
const TERMINAL_PRUNE_MS = 10000;

interface InternalJob extends Job {
  plan: JobPlan;
  controller: AbortController;
  canceled: boolean;
}

function concat(parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((n, p) => n + p.byteLength, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const p of parts) {
    out.set(p, offset);
    offset += p.byteLength;
  }
  return out;
}

export class JobManager {
  private jobs = new Map<string, InternalJob>();
  private ffmpeg = new FfmpegClient();
  private ffmpegLoaded = false;
  private blobUrls = new Map<number, string>();

  constructor() {
    if (chrome.downloads?.onChanged) {
      chrome.downloads.onChanged.addListener((delta) => {
        const state = delta.state?.current;
        if (!delta.id || (state !== 'complete' && state !== 'interrupted')) return;
        this.revokeBlob(delta.id);
      });
    }
  }

  private revokeBlob(downloadId: number): void {
    const url = this.blobUrls.get(downloadId);
    if (!url) return;
    this.blobUrls.delete(downloadId);
    try {
      URL.revokeObjectURL(url);
    } catch {
      /* ignore */
    }
  }

  list(): Job[] {
    return [...this.jobs.values()].map((j) => this.toPublic(j));
  }

  private toPublic(j: InternalJob): Job {
    return {
      id: j.id,
      kind: j.kind,
      name: j.name,
      status: j.status,
      doneSegments: j.doneSegments,
      totalSegments: j.totalSegments,
      bytes: j.bytes,
      error: j.error,
      startedAt: j.startedAt,
      finishedAt: j.finishedAt,
    };
  }

  start(plan: JobPlan): Job {
    const job: InternalJob = {
      id: plan.id,
      kind: plan.kind,
      name: plan.outputName,
      status: 'fetching',
      doneSegments: 0,
      totalSegments: plan.totalSegments,
      bytes: 0,
      startedAt: Date.now(),
      plan,
      controller: new AbortController(),
      canceled: false,
    };
    this.jobs.set(job.id, job);
    void this.run(job);
    return this.toPublic(job);
  }

  cancel(id: string): boolean {
    const job = this.jobs.get(id);
    if (!job) return false;
    if (job.status !== 'fetching' && job.status !== 'muxing') return false;
    job.canceled = true;
    job.controller.abort();
    if (job.status === 'muxing') {
      // ffmpeg exec is synchronous inside the worker; terminating is the only way to stop it.
      this.ffmpeg.terminate();
      this.ffmpegLoaded = false;
      this.finish(job, 'canceled');
    }
    return true;
  }

  private finish(job: InternalJob, status: Job['status'], error?: string): void {
    job.status = status;
    job.error = error;
    job.finishedAt = Date.now();
    setTimeout(() => {
      if (this.jobs.get(job.id) === job) this.jobs.delete(job.id);
    }, TERMINAL_PRUNE_MS);
  }

  private async run(job: InternalJob): Promise<void> {
    const { plan, controller } = job;
    try {
      // 1. Fetch all init + media segments across tracks through one bounded pool.
      interface Task {
        trackIndex: number;
        url: string;
      }
      const tasks: Task[] = [];
      plan.tracks.forEach((t, ti) => {
        if (t.init) tasks.push({ trackIndex: ti, url: t.init });
        for (const url of t.segments) tasks.push({ trackIndex: ti, url });
      });
      const results = new Array<Uint8Array>(tasks.length);
      await mapPool(
        tasks,
        CONCURRENCY,
        async (task, i, signal) => {
          const data = await fetchBytes(task.url, {
            signal,
            attempts: SEGMENT_ATTEMPTS,
            timeoutMs: SEGMENT_TIMEOUT_MS,
          });
          results[i] = data;
          job.bytes += data.byteLength;
          job.doneSegments++;
        },
        controller.signal,
      );
      if (controller.signal.aborted) throw new AbortError();

      // 2. Concatenate each track (init + segments) in order.
      const trackParts: Uint8Array[][] = plan.tracks.map(() => []);
      tasks.forEach((task, i) => trackParts[task.trackIndex].push(results[i]));
      const trackData = trackParts.map(concat);

      // 3. Remux with ffmpeg.wasm.
      job.status = 'muxing';
      const invocation = ffmpegInvocation(plan);
      if (!this.ffmpegLoaded) {
        await this.ffmpeg.load();
        this.ffmpegLoaded = true;
      }
      if (controller.signal.aborted) throw new AbortError();
      for (const f of invocation.files) {
        await this.ffmpeg.writeFile(f.fsName, trackData[f.trackIndex]);
      }
      let execResult: { code: number; logs: string[] };
      try {
        execResult = await this.ffmpeg.exec(invocation.args);
      } catch (e) {
        if (controller.signal.aborted) throw new AbortError();
        this.ffmpegLoaded = false;
        throw e;
      }
      if (controller.signal.aborted) throw new AbortError();
      if (execResult.code !== 0) {
        const tail = execResult.logs.slice(-5).join(' | ');
        throw new Error(`ffmpeg failed (exit ${execResult.code})${tail ? `: ${tail}` : ''}`);
      }
      const output = await this.ffmpeg.readFile(FFMPEG_OUTPUT);
      for (const f of invocation.files) await this.ffmpeg.unlink(f.fsName).catch(() => undefined);
      await this.ffmpeg.unlink(FFMPEG_OUTPUT).catch(() => undefined);

      // 4. Hand the output over to the browser's download manager.
      job.status = 'saving';
      const blob = new Blob([output.buffer as ArrayBuffer], { type: 'video/mp4' });
      const blobUrl = URL.createObjectURL(blob);
      let downloadId: number | undefined;
      if (chrome.downloads?.download) {
        downloadId = await chrome.downloads.download({ url: blobUrl, filename: plan.outputName, saveAs: false });
      } else {
        const resp = (await chrome.runtime.sendMessage({
          target: 'background',
          type: 'saveBlob',
          url: blobUrl,
          filename: plan.outputName,
        })) as { downloadId?: number; error?: string } | undefined;
        downloadId = resp?.downloadId;
        if (downloadId == null) throw new Error(resp?.error ?? 'Could not save the output file');
      }
      this.blobUrls.set(downloadId, blobUrl);
      setTimeout(() => this.revokeBlob(downloadId), 5 * 60 * 1000);
      this.finish(job, 'done');
    } catch (e) {
      if (job.status === 'canceled') return;
      if (job.canceled || isAbortError(e)) {
        this.finish(job, 'canceled');
        return;
      }
      this.finish(job, 'error', e instanceof Error ? e.message : String(e));
    }
  }
}
