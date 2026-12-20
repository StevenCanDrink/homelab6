export type MediaKind = 'mp4' | 'webm' | 'hls' | 'dash';

export interface DomVideo {
  url: string;
  width?: number;
  height?: number;
  durationSec?: number;
}

export interface HlsVariantInfo {
  url: string;
  bandwidth?: number;
  width?: number;
  height?: number;
  codecs?: string;
}

export interface HlsAnalysis {
  kind: 'hls';
  isMaster: boolean;
  variants: HlsVariantInfo[];
  encrypted?: string;
  live?: boolean;
  segregatedAudio?: boolean;
  durationSec?: number;
  error?: string;
}

export interface DashVariantInfo {
  id: string;
  bandwidth?: number;
  width?: number;
  height?: number;
  codecs?: string;
}

export interface DashAnalysis {
  kind: 'dash';
  variants: DashVariantInfo[];
  hasAudio: boolean;
  durationSec?: number;
  error?: string;
}

export interface MediaCandidate {
  url: string;
  kind: MediaKind;
  source: 'network' | 'dom';
  name: string;
  mime?: string;
  size?: number;
  width?: number;
  height?: number;
  durationSec?: number;
  unsupported?: string;
  analysis?: HlsAnalysis | DashAnalysis;
}

export type JobStatus = 'fetching' | 'muxing' | 'saving' | 'done' | 'error' | 'canceled';

export interface Job {
  id: string;
  kind: 'hls' | 'dash';
  name: string;
  status: JobStatus;
  doneSegments: number;
  totalSegments: number;
  bytes: number;
  error?: string;
  startedAt: number;
  finishedAt?: number;
}

export type JobTrackRole = 'muxed' | 'video' | 'audio';

export interface JobTrack {
  role: JobTrackRole;
  container: 'ts' | 'mp4';
  init?: string;
  segments: string[];
}

export interface JobPlan {
  id: string;
  kind: 'hls' | 'dash';
  outputName: string;
  tracks: JobTrack[];
  totalSegments: number;
  durationSec?: number;
}
