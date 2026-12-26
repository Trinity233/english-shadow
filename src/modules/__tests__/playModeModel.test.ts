import { describe, expect, it } from 'vitest';
import type { Clip, Track } from '../../types';
import {
  clipMarkTransition,
  computePlayMixPlan,
  computeRowOffsets,
  computeVoiceChoices,
  cycleVoiceChoice,
  findVisibleRowRange,
  formatMinuteTimecode,
  recordingLocalTime,
  subtitleRowHeight,
  zoomViewport,
  type ClipSession,
  type ClipMarkState,
  type PlayMixInput,
} from '../playModeModel';

const tracks: Track[] = [
  { trackId: 'trk_bg', kind: 'background', relPath: 'audio/b.wav', gainDb: -6, locked: true },
  { trackId: 'trk_v', kind: 'originalVoice', relPath: 'audio/v.wav', gainDb: 0, locked: false },
  {
    trackId: 'trk_r1',
    kind: 'recording',
    relPath: 'recordings/clip_a/rec_1.wav',
    clipId: 'clip_a',
    recordingId: 'rec_1',
    gainDb: -3,
    locked: false,
  },
];

function clipSession(overrides: Partial<ClipSession> = {}): ClipSession {
  return {
    clipId: 'clip_a',
    label: '片段 1',
    startSec: 316,
    endSec: 328,
    voiceSource: 'original',
    ...overrides,
  };
}

function inputFor(mode: 'full' | 'clip', clip: ClipSession | null): PlayMixInput {
  return {
    mode,
    separatedReady: true,
    tracks,
    clip,
    sepRangeStart: 316,
    sepRangeEnd: 328,
  };
}

describe('全视频播放模式 full', () => {
  it('默认使用未修改原始混合音频，所有 stem/录音静音暂停，且无区间终点限制', () => {
    const p = computePlayMixPlan(inputFor('full', clipSession()), 320);
    expect(p.videoMuted).toBe(false);
    expect(p.bgActive).toBe(false);
    expect(p.originalVoiceActive).toBe(false);
    expect(p.recordingActive).toBe(false);
    expect(p.stopAtSec).toBeNull();

    // 即使播放头在片段/分离区间之外（如 1000s 或 3160s），也绝不自动暂停或静音原声
    for (const t of [0, 200, 330, 1000, 3180]) {
      const plan = computePlayMixPlan(inputFor('full', clipSession()), t);
      expect(plan.videoMuted).toBe(false);
      expect(plan.stopAtSec).toBeNull();
      expect(plan.bgActive || plan.originalVoiceActive || plan.recordingActive).toBe(false);
    }
  });
});

describe('片段跟读模式 clip', () => {
  it('原声跟读：video 静音、背景播放、原声播放、录音暂停；终点自动暂停在 clip.endSec', () => {
    const p = computePlayMixPlan(inputFor('clip', clipSession()), 318);
    expect(p.videoMuted).toBe(true);
    expect(p.bgActive).toBe(true);
    expect(p.originalVoiceActive).toBe(true);
    expect(p.recordingActive).toBe(false);
    expect(p.stopAtSec).toBe(328);
    expect(p.bgVolume).toBeCloseTo(Math.pow(10, -6 / 20), 5);
  });

  it('个人录音跟读：原始人声严格暂停，录音与背景同时播放，绝不出现双声叠加', () => {
    const clip = clipSession({
      voiceSource: 'rec_1',
      recordingRelPath: 'recordings/clip_a/rec_1.wav',
      recordingDurationSec: 11,
      recordingGainDb: -3,
    });
    const p = computePlayMixPlan(inputFor('clip', clip), 320);
    expect(p.videoMuted).toBe(true);
    expect(p.bgActive).toBe(true);
    expect(p.originalVoiceActive).toBe(false);
    expect(p.recordingActive).toBe(true);
    expect(p.activeRecordingId).toBe('rec_1');
    expect(p.originalVoiceVolume).toBe(0);
    expect(p.recordingVolume).toBeCloseTo(Math.pow(10, -3 / 20), 5);
  });

  it('录音播放完毕后即使未到片段终点也停止录音播放，但背景声继续播到片段终点', () => {
    const clip = clipSession({
      voiceSource: 'rec_1',
      recordingRelPath: 'recordings/clip_a/rec_1.wav',
      recordingDurationSec: 4,
    });
    // 片段起点 316，录音时长 4s，t=322 时录音已播完
    const p = computePlayMixPlan(inputFor('clip', clip), 322);
    expect(p.recordingActive).toBe(false);
    expect(p.originalVoiceActive).toBe(false);
    expect(p.bgActive).toBe(true);
    expect(p.stopAtSec).toBe(328);
  });

  it('延迟校准 delayMs 在回放本地时间映射中一致生效', () => {
    const clip = clipSession({ recordingDelayMs: 100 });
    // t=320 相对片段起点经过 4s，delayMs=+100ms 使回放读取位置为 4.1s（人声提前补偿）
    expect(recordingLocalTime(320, clip)).toBeCloseTo(4.1, 5);
  });

  it('人声切换循环列表不含背景轨，且支持原声 <-> 多录音循环', () => {
    const clip: Clip = {
      clipId: 'clip_a',
      startSec: 316,
      endSec: 328,
      recordings: [
        { recordingId: 'rec_1', relPath: 'r1.wav', createdAt: '2026-01-01T00:00:00Z' },
        { recordingId: 'rec_2', relPath: 'r2.wav', createdAt: '2026-01-01T00:01:00Z' },
        { recordingId: 'rec_3', relPath: 'r3.wav', createdAt: '2026-01-01T00:02:00Z', deletedAt: '2026-01-02T00:00:00Z' },
      ],
    };
    const choices = computeVoiceChoices(clip, true);
    expect(choices).toEqual(['original', 'rec_1', 'rec_2']);
    expect(choices).not.toContain('background');
    expect(cycleVoiceChoice('original', choices, 1)).toBe('rec_1');
    expect(cycleVoiceChoice('rec_2', choices, 1)).toBe('original');
    expect(cycleVoiceChoice('original', choices, -1)).toBe('rec_2');
  });
});

describe('C 键三次选取与 MM:SS.d 时间格式', () => {
  it('第1次设起点、第2次建片段、第3次开启新一轮；终点<=起点报错并保留起点', () => {
    let st: ClipMarkState = { stage: 'idle', pendingStart: null };
    const r1 = clipMarkTransition(st, 316);
    expect(r1.createRange).toBeNull();
    expect(r1.next).toEqual({ stage: 'startSet', pendingStart: 316 });

    // 在第1次之后往回移动到 310s 按第2次 -> 报错且保留 pendingStart
    st = r1.next;
    const rBad = clipMarkTransition(st, 310);
    expect(rBad.createRange).toBeNull();
    expect(rBad.error).toBeTruthy();
    expect(rBad.next.pendingStart).toBe(316);

    st = rBad.next;
    const r2 = clipMarkTransition(st, 328.45);
    expect(r2.createRange).toEqual({ start: 316, end: 328.45 });
    expect(r2.next).toEqual({ stage: 'idle', pendingStart: null });

    const r3 = clipMarkTransition(r2.next, 400);
    expect(r3.next).toEqual({ stage: 'startSet', pendingStart: 400 });
  });

  it('MM:SS.d 格式化正确（无 XXs 整数秒裸格式）', () => {
    expect(formatMinuteTimecode(316)).toBe('05:16.0');
    expect(formatMinuteTimecode(328.46)).toBe('05:28.5');
    expect(formatMinuteTimecode(5)).toBe('00:05.0');
    expect(formatMinuteTimecode(119.99)).toBe('02:00.0');
    expect(formatMinuteTimecode(0)).toBe('00:00.0');
  });
});

describe('Ctrl+滚轮缩放视口', () => {
  it('向上滚放大跨度缩小且鼠标锚点时间保持在同一相对位置', () => {
    // 视口 [300, 340]，鼠标在 t=310（frac=0.25），向上滚 deltaY=-120 -> 跨度 * 0.8
    const z = zoomViewport(300, 340, 3185.18, 310, -120);
    const span = z.viewEnd - z.viewStart;
    const expectedFactor = Math.pow(1.0018, -120);
    expect(span).toBeCloseTo(40 * expectedFactor, 2);
    const fracAfter = (310 - z.viewStart) / span;
    expect(fracAfter).toBeCloseTo(0.25, 2);
  });


  it('平滑滚轮微事件分块累积与单次滚轮事件结果一致（不随事件数量连乘失控）', () => {
    const single = zoomViewport(300, 340, 3185.18, 320, -120);
    let vs = 300;
    let ve = 340;
    for (let i = 0; i < 120; i += 1) {
      const z = zoomViewport(vs, ve, 3185.18, 320, -1);
      vs = z.viewStart;
      ve = z.viewEnd;
    }
    expect(ve - vs).toBeCloseTo(single.viewEnd - single.viewStart, 2);
  });

  it('向下滚缩小跨度扩大直至全片，且不超过 [0, totalDuration]', () => {
    let vs = 310;
    let ve = 320;
    for (let i = 0; i < 50; i += 1) {
      const z = zoomViewport(vs, ve, 3185.18, 315, 120);
      vs = z.viewStart;
      ve = z.viewEnd;
      expect(vs).toBeGreaterThanOrEqual(0);
      expect(ve).toBeLessThanOrEqual(3185.18);
    }
    expect(vs).toBe(0);
    expect(ve).toBeCloseTo(3185.18, 2);
  });

  it('放大有最小跨度限制（不小于 2s）', () => {
    let vs = 315;
    let ve = 320;
    for (let i = 0; i < 40; i += 1) {
      const z = zoomViewport(vs, ve, 3185.18, 316, -120);
      vs = z.viewStart;
      ve = z.viewEnd;
    }
    expect(ve - vs).toBeGreaterThanOrEqual(2 - 1e-6);
  });
});

describe('字幕统一 20px 行高与虚拟滚动（本轮新规范）', () => {
  it('激活行与普通行行高一致不跳动，编辑行有独立空间且偏移连续不重叠', () => {
    const base = subtitleRowHeight({ isActive: false, isEditing: false, lineCount: 2 });
    const active = subtitleRowHeight({ isActive: true, isEditing: false, lineCount: 2 });
    expect(base).toBe(active); // 激活不再改变行高，避免滚动时偏移重算跳动
    const editing = subtitleRowHeight({ isActive: true, isEditing: true });
    expect(editing).toBeGreaterThan(base);
    expect(subtitleRowHeight({ isActive: true, isEditing: true })).toBe(240);

    const count = 943;
    const { offsets, totalHeight } = computeRowOffsets(count, (i) =>
      subtitleRowHeight({ isActive: i === 500, isEditing: false, lineCount: 2 }),
    );
    expect(totalHeight).toBeGreaterThan(count * 70);
    for (let i = 1; i < count; i += 1) {
      expect(offsets[i]).toBeGreaterThan(offsets[i - 1]);
    }

    const activeTop = offsets[500];
    const range = findVisibleRowRange(offsets, totalHeight, activeTop, 600, 100);
    expect(range.first).toBeLessThanOrEqual(500);
    expect(range.last).toBeGreaterThanOrEqual(500);
  });

  it('已删除（软删除或已从 tracks 移除）的音轨不再参与混音', () => {
    const baseClip = clipSession();
    // 移除 originalVoice 轨道后，即使 separation 已完成，originalVoice 也不激活
    const tracksNoVoice = tracks.filter((t) => t.kind !== 'originalVoice');
    const p1 = computePlayMixPlan(
      { ...inputFor('clip', baseClip), tracks: tracksNoVoice },
      318,
    );
    expect(p1.originalVoiceActive).toBe(false);
    expect(p1.bgActive).toBe(true);

    // 软删除（deletedAt 标记）的 trk_voice 同样不激活、不产生音量
    const tracksSoftDeleted: Track[] = tracks.map((t) =>
      t.kind === 'originalVoice' ? { ...t, deletedAt: '2026-12-24T00:00:00Z' } : t,
    );
    const p2 = computePlayMixPlan(
      { ...inputFor('clip', baseClip), tracks: tracksSoftDeleted },
      318,
    );
    expect(p2.originalVoiceActive).toBe(false);
    expect(p2.originalVoiceVolume).toBe(0);
    expect(p2.bgActive).toBe(true);

    // 录音轨被移除后，即使 session 仍传旧 recordingRelPath，录音也不播放
    const recSession = clipSession({
      voiceSource: 'rec_1',
      recordingRelPath: 'recordings/clip_a/rec_1.wav',
    });
    const tracksNoRec = tracks.filter((t) => t.kind !== 'recording');
    const p3 = computePlayMixPlan({ ...inputFor('clip', recSession), tracks: tracksNoRec }, 320);
    expect(p3.recordingActive).toBe(false);
    expect(p3.originalVoiceActive).toBe(false); // 录音删除后也不偷放原声（互斥保持）
  });
});
