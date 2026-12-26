import { describe, expect, it } from 'vitest';
import type { ExportPreviewData } from '../../types';
import {
  computeEtaSeconds,
  defaultClipVoiceMap,
  formatEtaText,
  formatMinuteTime,
  summarizeReplacementPlan,
} from '../exportModel';

function makePreview(): ExportPreviewData {
  return {
    projectId: 'prj_test1',
    videoPath: 'C:\\demo\\video.mp4',
    videoName: 'video.mp4',
    durationSec: 120,
    width: 1280,
    height: 720,
    fps: 25,
    defaultDir: 'C:\\demo\\exports',
    recommendedName: 'export_20261224_120000.mp4',
    separation: { ready: true, rangeStartSec: 10, rangeEndSec: 110 },
    hasSubtitles: true,
    clips: [
      {
        clipId: 'c1',
        label: '片段 1',
        startSec: 12,
        endSec: 20,
        hasRecording: true,
        defaultRecordingId: 'rec_b',
        recordings: [
          { recordingId: 'rec_a', label: '我的录音 01', durationSec: 7.5 },
          { recordingId: 'rec_b', label: '我的录音 02', durationSec: 8.0 },
        ],
      },
      {
        clipId: 'c2',
        label: '片段 2',
        startSec: 25,
        endSec: 30,
        hasRecording: false,
        defaultRecordingId: null,
        recordings: [],
      },
      {
        clipId: 'c3',
        label: '片段 3',
        startSec: 40,
        endSec: 48,
        hasRecording: true,
        defaultRecordingId: 'rec_c',
        recordings: [{ recordingId: 'rec_c', label: '我的录音 01', durationSec: 7.8 }],
      },
    ],
  };
}

describe('exportModel', () => {
  it('defaultClipVoiceMap fills defaultRecordingId and null for unrecorded clips', () => {
    expect(defaultClipVoiceMap(makePreview())).toEqual({ c1: 'rec_b', c2: null, c3: 'rec_c' });
  });

  it('defaultClipVoiceMap ignores dangling defaultRecordingId', () => {
    const p = makePreview();
    p.clips[0].defaultRecordingId = 'rec_missing';
    expect(defaultClipVoiceMap(p).c1).toBeNull();
  });

  it('summarizeReplacementPlan counts replacements and kept original voices accurately', () => {
    const p = makePreview();
    const s1 = summarizeReplacementPlan(p, defaultClipVoiceMap(p));
    expect(s1).toMatchObject({ totalClips: 3, replacedCount: 2, originalKeptCount: 1 });
    expect(s1.summaryLines[0]).toContain('2 个使用个人录音替代');
    expect(s1.summaryLines[0]).toContain('1 个保留原始人声');

    const s2 = summarizeReplacementPlan(p, { c1: null, c2: null, c3: 'rec_c' });
    expect(s2.replacedCount).toBe(1);
    expect(s2.originalKeptCount).toBe(2);
    expect(s2.summaryLines[0]).toContain('1 个使用个人录音替代');

    const s3 = summarizeReplacementPlan(p, { c1: 'rec_not_owned', c2: null, c3: null });
    expect(s3.replacedCount).toBe(0);
  });

  it('summarizeReplacementPlan explains when separation is not ready', () => {
    const p = makePreview();
    p.separation.ready = false;
    const s = summarizeReplacementPlan(p, defaultClipVoiceMap(p));
    expect(s.summaryLines.join(' ')).toContain('尚无可用的人声分离结果');
  });

  it('computeEtaSeconds handles early progress and normal progress', () => {
    expect(computeEtaSeconds(1, 100, 2)).toBeNull(); // < 2%
    expect(computeEtaSeconds(50, 100, 0.2)).toBeNull(); // too short elapsed
    expect(computeEtaSeconds(0, 100, 5)).toBeNull();
    expect(computeEtaSeconds(50, 100, 10)).toBe(10);
    expect(computeEtaSeconds(120, 100, 10)).toBe(0);
  });

  it('formatEtaText formats null, seconds and minutes', () => {
    expect(formatEtaText(null)).toBe('正在估算剩余时间');
    expect(formatEtaText(undefined)).toBe('正在估算剩余时间');
    expect(formatEtaText(42)).toBe('剩余约 42 秒');
    expect(formatEtaText(65)).toBe('剩余约 1:05');
  });

  it('formatMinuteTime formats MM:SS.d', () => {
    expect(formatMinuteTime(0)).toBe('00:00.0');
    expect(formatMinuteTime(65.34)).toBe('01:05.3');
    expect(formatMinuteTime(600.99)).toBe('10:00.9');
  });
});
