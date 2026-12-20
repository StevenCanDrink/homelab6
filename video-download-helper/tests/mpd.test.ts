import { describe, expect, it } from 'vitest';
import { fillTemplate, parseIsoDuration, parseMpd } from '../src/shared/mpd';

const MPD_URL = 'https://cdn.example.com/dash/manifest.mpd';

const DURATION_TEMPLATE = `<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT6.0S" minBufferTime="PT2S">
  <Period id="0" start="PT0.0S">
    <AdaptationSet id="0" contentType="video" mimeType="video/mp4" segmentAlignment="true" startWithSAP="1">
      <Representation id="0" bandwidth="800000" width="1280" height="720" codecs="avc1.64001f">
        <SegmentTemplate timescale="1000" duration="2000" initialization="init-stream$RepresentationID$.m4s" media="chunk-stream$RepresentationID$-$Number%05d$.m4s" startNumber="1" />
      </Representation>
      <Representation id="1" bandwidth="300000" width="640" height="360" codecs="avc1.4d401e">
        <SegmentTemplate timescale="1000" duration="2000" initialization="init-stream$RepresentationID$.m4s" media="chunk-stream$RepresentationID$-$Number%05d$.m4s" startNumber="1" />
      </Representation>
    </AdaptationSet>
    <AdaptationSet id="1" contentType="audio" mimeType="audio/mp4" lang="en">
      <Representation id="2" bandwidth="64000" codecs="mp4a.40.2">
        <SegmentTemplate timescale="1000" duration="2000" initialization="init-stream$RepresentationID$.m4s" media="chunk-stream$RepresentationID$-$Number%05d$.m4s" startNumber="1" />
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>`;

describe('parseIsoDuration', () => {
  it('parses common forms', () => {
    expect(parseIsoDuration('PT6.0S')).toBe(6);
    expect(parseIsoDuration('PT1H2M3.5S')).toBeCloseTo(3723.5);
    expect(parseIsoDuration('P1DT1S')).toBe(86401);
    expect(parseIsoDuration('PT0H0M12.000S')).toBe(12);
    expect(parseIsoDuration('garbage')).toBeUndefined();
  });
});

describe('fillTemplate', () => {
  it('substitutes variables and zero-pads', () => {
    expect(fillTemplate('chunk-$RepresentationID$-$Number%05d$.m4s', { RepresentationID: '0', Number: '3' })).toBe('chunk-0-00003.m4s');
    expect(fillTemplate('seg-$Time$-$Bandwidth$.m4s', { Time: '4000', Bandwidth: '800000' })).toBe('seg-4000-800000.m4s');
  });
});

describe('parseMpd — SegmentTemplate with duration', () => {
  it('expands segments and picks adaptation sets', () => {
    const mpd = parseMpd(DURATION_TEMPLATE, MPD_URL);
    expect(mpd.dynamic).toBe(false);
    expect(mpd.encrypted).toBe(false);
    expect(mpd.periodCount).toBe(1);
    expect(mpd.durationSec).toBe(6);
    expect(mpd.video).toHaveLength(2);
    expect(mpd.audio).toHaveLength(1);
    const rep = mpd.video[0];
    expect(rep.width).toBe(1280);
    expect(rep.height).toBe(720);
    expect(rep.bandwidth).toBe(800000);
    expect(rep.error).toBeUndefined();
    expect(rep.init).toBe('https://cdn.example.com/dash/init-stream0.m4s');
    expect(rep.segments).toHaveLength(3);
    expect(rep.segments[0]).toBe('https://cdn.example.com/dash/chunk-stream0-00001.m4s');
    expect(rep.segments[2]).toBe('https://cdn.example.com/dash/chunk-stream0-00003.m4s');
    expect(rep.durationSec).toBe(6);
    expect(mpd.audio[0].init).toBe('https://cdn.example.com/dash/init-stream2.m4s');
    expect(mpd.audio[0].segments).toHaveLength(3);
  });
});

describe('parseMpd — SegmentTimeline', () => {
  it('expands $Time$ with repeats', () => {
    const xml = `<?xml version="1.0"?>
<MPD type="static" mediaPresentationDuration="PT10S">
  <Period>
    <AdaptationSet contentType="video" mimeType="video/mp4">
      <Representation id="v1" bandwidth="500000" width="640" height="360">
        <SegmentTemplate timescale="1000" media="$RepresentationID$/$Time$.m4s" initialization="$RepresentationID$/init.mp4">
          <SegmentTimeline>
            <S t="0" d="2000" r="2" />
            <S d="4000" />
          </SegmentTimeline>
        </SegmentTemplate>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    const rep = mpd.video[0];
    expect(rep.error).toBeUndefined();
    expect(rep.init).toBe('https://cdn.example.com/dash/v1/init.mp4');
    expect(rep.segments).toEqual([
      'https://cdn.example.com/dash/v1/0.m4s',
      'https://cdn.example.com/dash/v1/2000.m4s',
      'https://cdn.example.com/dash/v1/4000.m4s',
      'https://cdn.example.com/dash/v1/6000.m4s',
    ]);
    expect(rep.durationSec).toBe(10);
  });

  it('keeps $Number$ counting when driven by SegmentTimeline', () => {
    const xml = `<MPD type="static" mediaPresentationDuration="PT6S">
  <Period>
    <AdaptationSet contentType="video" mimeType="video/mp4">
      <Representation id="0" bandwidth="1000" width="640" height="360">
        <SegmentTemplate timescale="12800" initialization="init-stream$RepresentationID$.m4s" media="chunk-stream$RepresentationID$-$Number%05d$.m4s" startNumber="1">
          <SegmentTimeline><S t="0" d="25600" r="1" /><S d="12800" /></SegmentTimeline>
        </SegmentTemplate>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    const rep = mpd.video[0];
    expect(rep.error).toBeUndefined();
    expect(rep.segments).toEqual([
      'https://cdn.example.com/dash/chunk-stream0-00001.m4s',
      'https://cdn.example.com/dash/chunk-stream0-00002.m4s',
      'https://cdn.example.com/dash/chunk-stream0-00003.m4s',
    ]);
  });

  it('reports open repeat counts as a per-representation error', () => {
    const xml = `<MPD type="static"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" bandwidth="1"><SegmentTemplate timescale="1" media="$Time$.m4s"><SegmentTimeline><S t="0" d="2" r="-1" /></SegmentTimeline></SegmentTemplate></Representation></AdaptationSet></Period></MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    expect(mpd.video[0].error).toMatch(/open repeat/i);
    expect(mpd.video[0].segments).toEqual([]);
  });
});

describe('parseMpd — SegmentList and BaseURL', () => {
  it('resolves chained BaseURLs and a SegmentList', () => {
    const xml = `<MPD type="static" mediaPresentationDuration="PT4S">
  <BaseURL>https://media.example.com/root/</BaseURL>
  <Period>
    <BaseURL>period/</BaseURL>
    <AdaptationSet contentType="video" mimeType="video/mp4">
      <BaseURL>video/</BaseURL>
      <Representation id="v" bandwidth="1000" width="800" height="600">
        <SegmentList timescale="1000" duration="2000">
          <Initialization sourceURL="init.mp4" />
          <SegmentURL media="part1.m4s" />
          <SegmentURL media="part2.m4s" />
        </SegmentList>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    const rep = mpd.video[0];
    expect(rep.init).toBe('https://media.example.com/root/period/video/init.mp4');
    expect(rep.segments).toEqual(['https://media.example.com/root/period/video/part1.m4s', 'https://media.example.com/root/period/video/part2.m4s']);
    expect(rep.durationSec).toBe(4);
  });

  it('treats a bare BaseURL file as a single-segment representation', () => {
    const xml = `<MPD type="static" mediaPresentationDuration="PT3S"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" bandwidth="1000"><BaseURL>movie.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    expect(mpd.video[0].segments).toEqual(['https://cdn.example.com/dash/movie.mp4']);
  });

  it('errors when there is no addressing information at all', () => {
    const xml = `<MPD type="static"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" bandwidth="1000" /></AdaptationSet></Period></MPD>`;
    const mpd = parseMpd(xml, MPD_URL);
    expect(mpd.video[0].error).toMatch(/Unsupported DASH addressing/);
  });
});

describe('parseMpd — rejection flags', () => {
  it('detects ContentProtection on an adaptation set', () => {
    const xml = `<MPD type="static"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc"/><Representation id="v" bandwidth="1"><BaseURL>a.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>`;
    expect(parseMpd(xml, MPD_URL).encrypted).toBe(true);
  });
  it('detects dynamic manifests', () => {
    const xml = `<MPD type="dynamic"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" bandwidth="1"><BaseURL>a.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>`;
    expect(parseMpd(xml, MPD_URL).dynamic).toBe(true);
  });
  it('counts multiple periods', () => {
    const xml = `<MPD type="static"><Period><AdaptationSet contentType="video" mimeType="video/mp4"><Representation id="v" bandwidth="1"><BaseURL>a.mp4</BaseURL></Representation></AdaptationSet></Period><Period></Period></MPD>`;
    expect(parseMpd(xml, MPD_URL).periodCount).toBe(2);
  });
  it('rejects non-MPD XML', () => {
    expect(() => parseMpd('<html></html>', MPD_URL)).toThrow(/Not a DASH manifest/);
  });
});
