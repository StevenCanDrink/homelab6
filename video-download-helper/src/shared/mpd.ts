import { XMLParser } from 'fast-xml-parser';

export interface DashRep {
  id: string;
  bandwidth?: number;
  width?: number;
  height?: number;
  codecs?: string;
  mimeType?: string;
  init?: string;
  segments: string[];
  durationSec?: number;
  error?: string;
}

export interface ParsedMpd {
  durationSec?: number;
  dynamic: boolean;
  periodCount: number;
  encrypted: boolean;
  video: DashRep[];
  audio: DashRep[];
}

const parser = new XMLParser({
  ignoreAttributes: false,
  attributeNamePrefix: '@_',
  textNodeName: '#text',
  parseTagValue: false,
  parseAttributeValue: false,
  trimValues: true,
});

type XmlNode = Record<string, any>;

function arr<T>(v: T | T[] | undefined | null): T[] {
  if (v == null) return [];
  return Array.isArray(v) ? v : [v];
}

function textOf(node: unknown): string | undefined {
  if (node == null) return undefined;
  if (typeof node === 'string') {
    const t = node.trim();
    return t || undefined;
  }
  if (typeof node === 'object') {
    const t = (node as XmlNode)['#text'];
    if (typeof t === 'string') {
      const s = t.trim();
      return s || undefined;
    }
  }
  return undefined;
}

function numAttr(v: unknown): number | undefined {
  if (v == null || v === '') return undefined;
  const n = Number(v);
  return isFinite(n) ? n : undefined;
}

function attrStr(v: unknown): string | undefined {
  return v == null || v === '' ? undefined : String(v);
}

export function parseIsoDuration(value: string | undefined): number | undefined {
  if (!value) return undefined;
  const m = /^P(?:(\d+)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$/.exec(value.trim());
  if (!m) return undefined;
  let total = 0;
  if (m[1]) total += Number(m[1]) * 86400;
  if (m[2]) total += Number(m[2]) * 3600;
  if (m[3]) total += Number(m[3]) * 60;
  if (m[4]) total += Number(m[4]);
  return total;
}

function resolveRef(ref: string | undefined, base: string): string {
  return ref ? new URL(ref, base).toString() : base;
}

/** Expands $RepresentationID$, $Number$, $Time$, $Bandwidth$ (with optional %0Nd padding). */
export function fillTemplate(template: string, vars: Record<string, string>): string {
  return template.replace(/\$(RepresentationID|Number|Bandwidth|Time)(?:%0(\d+)d)?\$/g, (_all, name: string, width?: string) => {
    const value = vars[name] ?? '';
    return width ? value.padStart(Number(width), '0') : value;
  });
}

export function parseMpd(xml: string, mpdUrl: string): ParsedMpd {
  let doc: XmlNode;
  try {
    doc = parser.parse(xml) as XmlNode;
  } catch {
    throw new Error('Invalid MPD manifest (XML parse error)');
  }
  const mpd = doc?.MPD as XmlNode | undefined;
  if (!mpd || typeof mpd !== 'object') throw new Error('Not a DASH manifest');

  const dynamic = String(mpd['@_type'] ?? 'static').toLowerCase() === 'dynamic';
  const mpdDuration = parseIsoDuration(attrStr(mpd['@_mediaPresentationDuration']));
  const periods = arr<XmlNode>(mpd.Period);
  if (!periods.length) throw new Error('DASH manifest has no Period');
  const period = periods[0];
  const mpdBaseRef = textOf(mpd.BaseURL);
  const mpdBase = resolveRef(mpdBaseRef, mpdUrl);
  const periodBaseRef = textOf(period.BaseURL);
  const periodBase = resolveRef(periodBaseRef, mpdBase);
  const periodDuration = parseIsoDuration(attrStr(period['@_duration'])) ?? mpdDuration;
  const periodTemplate = period.SegmentTemplate as XmlNode | undefined;
  const periodSegmentList = period.SegmentList as XmlNode | undefined;

  let encrypted = arr(period.ContentProtection).length > 0;
  const video: DashRep[] = [];
  const audio: DashRep[] = [];

  for (const as of arr<XmlNode>(period.AdaptationSet)) {
    if (arr(as.ContentProtection).length) encrypted = true;
    const ct = String(as['@_contentType'] ?? '').toLowerCase();
    const asMime = String(as['@_mimeType'] ?? '').toLowerCase();
    const asBaseRef = textOf(as.BaseURL);
    const asBase = resolveRef(asBaseRef, periodBase);
    const asTemplate = as.SegmentTemplate as XmlNode | undefined;
    const asSegmentList = as.SegmentList as XmlNode | undefined;

    for (const rep of arr<XmlNode>(as.Representation)) {
      const repMime = String(rep['@_mimeType'] ?? asMime).toLowerCase();
      const isVideo = ct === 'video' || repMime.startsWith('video/');
      const isAudio = ct === 'audio' || repMime.startsWith('audio/');
      if (!isVideo && !isAudio) continue;

      const id = String(rep['@_id'] ?? '');
      const repBaseRef = textOf(rep.BaseURL);
      const repBase = resolveRef(repBaseRef, asBase);
      const hasBaseUrl = !!(mpdBaseRef || periodBaseRef || asBaseRef || repBaseRef);
      const bandwidthNum = numAttr(rep['@_bandwidth']);
      const codecs = attrStr(rep['@_codecs']) ?? attrStr(as['@_codecs']);
      const repInfo: DashRep = {
        id,
        bandwidth: bandwidthNum,
        width: numAttr(rep['@_width']),
        height: numAttr(rep['@_height']),
        codecs,
        mimeType: repMime || undefined,
        segments: [],
      };
      const vars: Record<string, string> = {
        RepresentationID: id,
        Bandwidth: bandwidthNum != null ? String(bandwidthNum) : '',
      };
      const template = (rep.SegmentTemplate as XmlNode | undefined) ?? asTemplate ?? periodTemplate;
      const segmentList = (rep.SegmentList as XmlNode | undefined) ?? asSegmentList ?? periodSegmentList;

      try {
        if (template) {
          const mediaTpl = attrStr(template['@_media']) ?? '';
          const initTpl = attrStr(template['@_initialization']);
          const timescale = numAttr(template['@_timescale']) ?? 1;
          if (!mediaTpl) throw new Error('SegmentTemplate has no media attribute');
          if (initTpl) repInfo.init = new URL(fillTemplate(initTpl, vars), repBase).toString();
          const timeline = arr<XmlNode>(template.SegmentTimeline?.S);
          if (timeline.length) {
            let t = 0;
            let total = 0;
            // $Number$ keeps counting from startNumber even when the template is driven by SegmentTimeline.
            let number = numAttr(template['@_startNumber']) ?? 1;
            for (const s of timeline) {
              const d = numAttr(s['@_d']);
              if (!d || d <= 0) throw new Error('Invalid SegmentTimeline entry');
              const r = s['@_r'] != null ? Number(s['@_r']) : 0;
              if (!isFinite(r) || r < 0) throw new Error('SegmentTimeline with open repeat count is not supported');
              if (s['@_t'] != null) t = Number(s['@_t']);
              for (let k = 0; k <= r; k++) {
                const url = new URL(fillTemplate(mediaTpl, { ...vars, Time: String(t), Number: String(number) }), repBase).toString();
                repInfo.segments.push(url);
                t += d;
                number++;
                total += d;
              }
            }
            repInfo.durationSec = total / timescale;
          } else {
            const segDurTicks = numAttr(template['@_duration']);
            if (!segDurTicks || segDurTicks <= 0) throw new Error('SegmentTemplate has neither duration nor SegmentTimeline');
            if (!periodDuration) throw new Error('Cannot determine DASH segment count (missing duration)');
            const startNumber = numAttr(template['@_startNumber']) ?? 1;
            const segDur = segDurTicks / timescale;
            const count = Math.max(1, Math.ceil(periodDuration / segDur - 1e-9));
            for (let i = 0; i < count; i++) {
              const url = new URL(fillTemplate(mediaTpl, { ...vars, Number: String(startNumber + i) }), repBase).toString();
              repInfo.segments.push(url);
            }
            repInfo.durationSec = periodDuration;
          }
        } else if (segmentList) {
          const initNode = segmentList.Initialization as XmlNode | undefined;
          const initSrc = attrStr(initNode?.['@_sourceURL']);
          if (initSrc) repInfo.init = new URL(initSrc, repBase).toString();
          for (const su of arr<XmlNode>(segmentList.SegmentURL)) {
            const media = attrStr(su['@_media']);
            if (media) repInfo.segments.push(new URL(media, repBase).toString());
          }
          if (!repInfo.segments.length) throw new Error('SegmentList has no segments');
          const per = numAttr(segmentList['@_duration']);
          const ts = numAttr(segmentList['@_timescale']) ?? 1;
          repInfo.durationSec = per ? (repInfo.segments.length * per) / ts : periodDuration;
        } else if (hasBaseUrl) {
          repInfo.segments.push(repBase);
          repInfo.durationSec = periodDuration;
        } else {
          throw new Error('Unsupported DASH addressing (no SegmentTemplate, SegmentList or BaseURL)');
        }
      } catch (e) {
        repInfo.error = e instanceof Error ? e.message : String(e);
      }
      (isVideo ? video : audio).push(repInfo);
    }
  }

  return { durationSec: mpdDuration ?? periodDuration, dynamic, periodCount: periods.length, encrypted, video, audio };
}
