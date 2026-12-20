import type { DomVideo, Job, MediaCandidate } from './types';

export type StartJobRequest =
  | { kind: 'hls'; url: string; variantUrl?: string; rawName: string; pageTitle?: string }
  | { kind: 'dash'; url: string; repId: string; rawName: string; pageTitle?: string };

export type BgRequest =
  | { type: 'getTabMedia'; tabId: number; domItems: DomVideo[]; pageTitle?: string }
  | { type: 'startJob'; request: StartJobRequest }
  | { type: 'cancelJob'; id: string }
  | { type: 'getJobs' }
  | { type: 'trackDownload'; id: number; name: string }
  | { type: 'untrackDownload'; id: number }
  | { type: 'getDirectDownloads' }
  | { type: 'saveBlob'; url: string; filename: string };

export interface GetTabMediaResponse {
  candidates: MediaCandidate[];
}

export interface StartJobResponse {
  ok: boolean;
  job?: Job;
  error?: string;
}

export interface JobListResponse {
  jobs: Job[];
}

export interface DirectEntry {
  id: number;
  name: string;
}
