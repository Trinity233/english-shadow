import { describe, expect, it } from 'vitest';
import type { Track } from '../../types';
import {
  clipCardSummary,
  clipDisplayName,
  findRecordingTrack,
  formatCompactDuration,
  formatFullDateTime,
  formatRecordingTimeShort,
  recordingDisplayLabel,
  recordingNewButtonTitle,
} from '../clipPanelViewModel';

const tracks: Track[] = [
  { trackId: 't1', kind: 'recording', recordingId: 'r1', label: '  我的跟读  ', deletedAt: null },
  { trackId: 't2', kind: 'recording', recordingId: 'r2', label: null, deletedAt: null },
  { trackId: 't3', kind: 'recording', recordingId: 'r3', label: '已删轨', deletedAt: '2026-12-24T10:00:00Z' },
];

describe('clipPanelViewModel', () => {
  it('formats compact durations and timecodes into card summary', () => {
    expect(formatCompactDuration(26.46)).toBe('26.5s');
    expect(formatCompactDuration(-3)).toBe('0.0s');
    expect(formatCompactDuration(undefined)).toBe('0.0s');
    const s = clipCardSummary(
      {
        label: '',
        startSec: 65,
        endSec: 91.5,
        recordings: [
          { recordingId: 'r1', relPath: 'a.wav', createdAt: '', deletedAt: null },
          { recordingId: 'r2', relPath: 'b.wav', createdAt: '', deletedAt: '2026-12-24T00:00:00Z' },
        ],
      },
      0,
    );
    expect(s.name).toBe('片段 01');
    expect(s.rangeText).toBe('01:05.0 — 01:31.5');
    expect(s.durationText).toBe('26.5s');
    expect(s.durationTitle).toBe('时长 26.50 秒');
    expect(s.recCount).toBe(1);
  });

  it('resolves clip display name preserving non-empty label', () => {
    expect(clipDisplayName('重点句', 4)).toBe('重点句');
    expect(clipDisplayName('   ', 2)).toBe('片段 03');
  });

  it('prefers custom track label and ignores soft-deleted tracks', () => {
    expect(findRecordingTrack(tracks, 'r3')).toBeUndefined();
    expect(recordingDisplayLabel(tracks, 'r1', 0)).toBe('我的跟读');
    expect(recordingDisplayLabel(tracks, 'r2', 1)).toBe('录音 02');
    expect(recordingDisplayLabel(tracks, 'missing', 9)).toBe('录音 10');
  });

  it('formats short and full recording timestamps', () => {
    const now = new Date(2026, 11, 24, 22, 0, 0);
    const todayIso = new Date(2026, 11, 24, 20, 15, 30).toISOString();
    const prevIso = new Date(2026, 11, 23, 8, 5, 6).toISOString();
    expect(formatRecordingTimeShort(todayIso, now)).toBe('20:15');
    expect(formatRecordingTimeShort(prevIso, now)).toBe('12-23 08:05');
    expect(formatFullDateTime(todayIso)).toBe('2026-12-24 20:15:30');
  });

  it('maps recording phase to dynamic tooltip text', () => {
    expect(recordingNewButtonTitle('idle')).toBe('录制新版本（V）');
    expect(recordingNewButtonTitle('countdown')).toBe('倒计时中…点击取消（V）');
    expect(recordingNewButtonTitle('recording')).toBe('录音中…点击提前停止（V）');
  });
});
