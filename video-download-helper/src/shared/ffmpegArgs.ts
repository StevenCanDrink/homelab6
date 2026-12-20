import type { JobPlan } from './types';

export const FFMPEG_OUTPUT = 'out.mp4';

export interface FfmpegInvocation {
  /** Extension-side track index -> virtual FS file name for the concatenated track bytes. */
  files: { fsName: string; trackIndex: number }[];
  args: string[];
}

/** Build the ffmpeg command line: remux inputs into MP4 without re-encoding. */
export function ffmpegInvocation(plan: Pick<JobPlan, 'kind' | 'tracks'>): FfmpegInvocation {
  const files = plan.tracks.map((t, i) => ({
    fsName:
      plan.kind === 'hls'
        ? t.container === 'mp4'
          ? `in${i}.mp4`
          : `in${i}.ts`
        : t.role === 'audio'
          ? `a${i}.mp4`
          : `v${i}.mp4`,
    trackIndex: i,
  }));
  const args: string[] = [];
  for (const f of files) args.push('-i', f.fsName);
  if (files.length > 1) {
    // tracks are ordered [video, audio]
    args.push('-map', '0:v:0?', '-map', '1:a:0?');
  }
  args.push('-c', 'copy', '-movflags', '+faststart', FFMPEG_OUTPUT);
  return { files, args };
}
