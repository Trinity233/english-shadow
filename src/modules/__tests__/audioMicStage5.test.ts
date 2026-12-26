import { describe, expect, it } from 'vitest';
import type { Clip, Track } from '../../types';
import {
  buildMicAudioConstraints,
  buildMicFallbackConstraints,
  evaluateMicSignalQuality,
  micLabelToFriendlyName,
  resolveDeviceLabel,
} from '../micModel';
import {
  applyRecordingCapturePlan,
  buildSoloAuditionSession,
  computePlayMixPlan,
  computeVoiceChoices,
  type ClipSession,
  type PlayMixInput,
} from '../playModeModel';

const tracks: Track[] = [
  { trackId: 'trk_bg', kind: 'background', relPath: 'audio/b.wav', gainDb: -6, locked: true },
  { trackId: 'trk_voice', kind: 'originalVoice', relPath: 'audio/v.wav', gainDb: 0, locked: false },
  {
    trackId: 'trk_rec1',
    kind: 'recording',
    relPath: 'recordings/clip_a/r1.wav',
    clipId: 'clip_a',
    recordingId: 'rec_1',
    gainDb: -3,
    locked: false,
  },
];

function baseClipSession(overrides: Partial<ClipSession> = {}): ClipSession {
  return {
    clipId: 'clip_a',
    label: '测试片段',
    startSec: 10,
    endSec: 20,
    voiceSource: 'original',
    ...overrides,
  };
}

function mixInput(clip: ClipSession | null, trackList: Track[] = tracks): PlayMixInput {
  return {
    mode: 'clip',
    separatedReady: true,
    tracks: trackList,
    clip,
    sepRangeStart: 0,
    sepRangeEnd: 60,
  };
}

describe('麦克风 label 与端点目标解析', () => {
  it('micLabelToFriendlyName 只剥离末尾 VID:PID 十六进制括号后缀', () => {
    expect(micLabelToFriendlyName('麦克风 (CDS.KT USB Audio) (31b2:0111)')).toBe(
      '麦克风 (CDS.KT USB Audio)',
    );
    expect(micLabelToFriendlyName('麦克风阵列 (Realtek(R) Audio)')).toBe(
      '麦克风阵列 (Realtek(R) Audio)',
    );
    expect(micLabelToFriendlyName('  Microphone (ABCD:ef01)  ')).toBe('Microphone');
  });

  it('resolveDeviceLabel 返回所选设备 label，default/空/未知返回 null', () => {
    const devs = [
      { deviceId: 'default', label: '系统默认' },
      { deviceId: 'dev-usb', label: '麦克风 (CDS.KT USB Audio) (31b2:0111)' },
      { deviceId: 'dev-nolabel', label: '' },
    ];
    expect(resolveDeviceLabel(devs, 'dev-usb')).toBe('麦克风 (CDS.KT USB Audio) (31b2:0111)');
    expect(resolveDeviceLabel(devs, 'default')).toBeNull();
    expect(resolveDeviceLabel(devs, '')).toBeNull();
    expect(resolveDeviceLabel(devs, 'dev-nolabel')).toBeNull();
    expect(resolveDeviceLabel(devs, 'missing')).toBeNull();
  });
});

describe('录音信号质量组合判定', () => {
  it('用户实测“底噪+偶发波峰”失败样本判为 silent=true', () => {
    const s1 = evaluateMicSignalQuality(0.01502, -68.9, 0.01);
    expect(s1.silent).toBe(true);
    expect(s1.reason.length).toBeGreaterThan(0);

    const s2 = evaluateMicSignalQuality(0.032, -56.2, 0.04);
    expect(s2.silent).toBe(true);
    expect(s2.reason).toContain('平均能量');
  });

  it('正常语音判为非静音，纯 -70dB 底噪判为静音', () => {
    expect(evaluateMicSignalQuality(0.34, -28, 0.45).silent).toBe(false);
    expect(evaluateMicSignalQuality(0.00031, -70, 0).silent).toBe(true);
    // 峰值刚好过阈值但 RMS 极低、有效帧 8%（规则 2 不满足但规则 3 满足）
    expect(evaluateMicSignalQuality(0.01, -63, 0.08).silent).toBe(true);
  });
});

describe('录音采集混音计划防串音', () => {
  it('applyRecordingCapturePlan 对原声/录音会话均关闭原声与录音、保留背景', () => {
    const origPlan = computePlayMixPlan(mixInput(baseClipSession()), 12);
    const recPlan = computePlayMixPlan(
      mixInput(
        baseClipSession({
          voiceSource: 'rec_1',
          recordingRelPath: 'recordings/clip_a/r1.wav',
          recordingDurationSec: 10,
        }),
      ),
      12,
    );
    expect(origPlan.originalVoiceActive).toBe(true);
    expect(recPlan.recordingActive).toBe(true);

    for (const p of [origPlan, recPlan]) {
      const c = applyRecordingCapturePlan(p, true);
      expect(c.videoMuted).toBe(true);
      expect(c.originalVoiceActive).toBe(false);
      expect(c.originalVoiceVolume).toBe(0);
      expect(c.recordingActive).toBe(false);
      expect(c.recordingVolume).toBe(0);
      expect(c.activeRecordingId).toBeNull();
      expect(c.bgActive).toBe(true);
      expect(c.bgVolume).toBeCloseTo(p.bgVolume, 6);
    }
    expect(applyRecordingCapturePlan(origPlan, false)).toBe(origPlan);
  });
});

describe('仅背景声 / 仅人声试听与软删原人声过滤', () => {
  it('buildSoloAuditionSession 与 computePlayMixPlan 分别只激活对应分轨', () => {
    const bgSession = buildSoloAuditionSession('background', 10, 20);
    expect(bgSession).toMatchObject({
      clipId: '__stem_audition__',
      label: '仅背景声试听',
      voiceSource: 'original',
      solo: 'background',
      startSec: 10,
      endSec: 20,
    });
    const bgPlan = computePlayMixPlan(mixInput(bgSession), 12);
    expect(bgPlan.bgActive).toBe(true);
    expect(bgPlan.originalVoiceActive).toBe(false);
    expect(bgPlan.recordingActive).toBe(false);
    expect(bgPlan.videoMuted).toBe(true);
    expect(bgPlan.stopAtSec).toBe(20);

    const voiceSession = buildSoloAuditionSession('voice', 10, 20);
    expect(voiceSession.solo).toBe('originalVoice');
    expect(voiceSession.label).toBe('仅人声试听');
    const voicePlan = computePlayMixPlan(mixInput(voiceSession), 12);
    expect(voicePlan.bgActive).toBe(false);
    expect(voicePlan.bgVolume).toBe(0);
    expect(voicePlan.originalVoiceActive).toBe(true);
    expect(voicePlan.recordingActive).toBe(false);
  });

  it('trk_voice 软删后仅人声不播原人声，computeVoiceChoices(..., tracks) 不含 original', () => {
    const softDeleted = tracks.map((t) =>
      t.kind === 'originalVoice' ? { ...t, deletedAt: '2026-12-24T00:00:00Z' } : t,
    );
    const voicePlan = computePlayMixPlan(
      mixInput(buildSoloAuditionSession('voice', 10, 20), softDeleted),
      12,
    );
    expect(voicePlan.originalVoiceActive).toBe(false);
    expect(voicePlan.recordingActive).toBe(false);
    expect(voicePlan.bgActive).toBe(false);

    const clip: Clip = {
      clipId: 'clip_a',
      startSec: 10,
      endSec: 20,
      recordings: [{ recordingId: 'rec_1', relPath: 'r1.wav', createdAt: '2026-01-01T00:00:00Z' }],
    };
    expect(computeVoiceChoices(clip, true, softDeleted)).toEqual(['rec_1']);
    expect(computeVoiceChoices(clip, true, softDeleted)).not.toContain('original');
    // 无录音且原人声轨软删 -> 返回空列表 []（第 3 参提供时）
    const noRecClip: Clip = { ...clip, recordings: [] };
    expect(computeVoiceChoices(noRecClip, true, softDeleted)).toEqual([]);
    expect(computeVoiceChoices(null, true, softDeleted)).toEqual([]);
    expect(computeVoiceChoices(null, true, tracks)).toEqual(['original']);
    // 第 3 参省略时向后兼容旧回退
    expect(computeVoiceChoices(noRecClip, true)).toEqual(['original']);
    expect(computeVoiceChoices(null, false)).toEqual(['original']);
  });
});

describe('processingMode 约束构造', () => {
  it('standard 开启三项处理，raw 默认关闭三项处理，旧调用签名保持默认 true', () => {
    const std = buildMicAudioConstraints('dev-usb', { processingMode: 'standard' });
    expect(std.audio).toMatchObject({
      deviceId: { exact: 'dev-usb' },
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    });
    const raw = buildMicAudioConstraints('dev-usb', { processingMode: 'raw' });
    expect(raw.audio).toMatchObject({
      deviceId: { exact: 'dev-usb' },
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
    });
    const legacy = buildMicAudioConstraints('dev-usb');
    expect(legacy.audio).toMatchObject({
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    });
    expect(buildMicFallbackConstraints({ processingMode: 'raw' }).audio).toMatchObject({
      echoCancellation: false,
      noiseSuppression: false,
      autoGainControl: false,
    });
  });
});
