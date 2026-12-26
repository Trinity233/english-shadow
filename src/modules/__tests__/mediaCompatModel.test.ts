import { describe, expect, it } from 'vitest';
import { codecSummaryLine, decidePlaybackStrategy, type MediaInspection } from '../mediaCompatModel';
import type { NativeProbeResult } from '../nativePlaybackProbe';

function probeBase(supported: boolean, outcome = 'native_playback_verified'): NativeProbeResult {
  return {
    supported,
    outcome,
    errorCode: supported ? null : 4,
    errorMessage: supported ? null : 'src not supported',
    canPlayTypeCodecHint: 'probably',
    canPlayTypeMp4Basic: 'probably',
    mimeHint: 'video/mp4',
    durationSec: 10,
    videoWidth: supported ? 1920 : 0,
    videoHeight: supported ? 1080 : 0,
    framesDecodedDelta: supported ? 20 : 0,
    frameCallbacksFired: supported ? 20 : 0,
    currentTimeAdvanceSec: supported ? 0.4 : 0,
    seekTestOk: supported,
    readyState: 4,
    networkState: 1,
    audioMeasured: true,
    audioDecodedSignalDetected: true,
    audioMaxAbs: 0.5,
    audioRms: 0.2,
    audioContextState: 'running',
    decoderReportedByApi: 'browser-managed',
    elapsedMs: 800,
    diagnostics: supported ? 'native ok' : outcome,
  };
}

function inspectionBase(overrides: Partial<MediaInspection> = {}): MediaInspection {
  const base: MediaInspection = {
    projectId: 'prj_t1',
    sourceRelPath: 'source/original.mp4',
    sourceAbsPath: 'C:/lib/Video_001/source/original.mp4',
    sourceExists: true,
    sourceSizeBytes: 1024,
    sourceModifiedEpochMs: 1,
    sourceQuickHash: 'abcd1234',
    probe: {
      sourceRelPath: 'source/original.mp4', sourceAbsPath: 'C:/lib/Video_001/source/original.mp4', sourceSizeBytes: 1024,
      sourceModifiedEpochMs: 1, sourceQuickHash: 'abcd1234', formatName: 'mov,mp4', durationSec: 10, sizeBytes: 1024,
      nbStreams: 2, nbAudioStreams: 1,
      video: { index: 0, codecType: 'video', codecName: 'h264', profile: 'High', pixFmt: 'yuv420p', bitDepth: 8, width: 1920, height: 1080, dispositionDefault: true, attachedPic: false },
      allVideoStreams: [], audioStreams: [], rotationDeg: 0, variableFrameRate: false, moovAtEnd: false,
      topLevelBoxes: [], rawFormat: {}, rawStreams: [], probedAt: '', probeElapsedMs: 20,
    },
    probeFromCache: true,
    probeElapsedMs: 2,
    selectedAudio: {
      streamIndex: 1, audioOrdinal: 0, defaultStreamIndex: 1, isUserSelectedNonDefault: false,
      reason: '默认音轨', codec: 'aac', profile: 'LC', channels: 2, sampleRate: 48000,
    },
    audioPolicy: { needsProxy: false, reason: 'AAC-LC 原生支持' },
    mimeCodecHint: 'video/mp4; codecs="avc1.64001f, mp4a.40.2"',
    nativeVideoHint: 'likely_native',
    nativeVideoHintReasons: [],
    timestampNeedsNormalization: false,
    timestampNote: '',
    proxyCache: { exists: false, valid: false, reason: 'none' },
    ffmpeg: {
      ffmpegPath: 'ffmpeg', ffprobePath: 'ffprobe', version: 'N-92722', buildConfiguration: '', hasLibx264: true, hasAac: true,
      hasTonemap: true, hasZscale: true, hwaccels: [], hwEncoderCandidates: [], hwEncoderAvailable: [], hwProbeNotes: [],
    },
  };
  return { ...base, ...overrides };
}

describe('MP4 原生优先 + 代理兜底决策纯逻辑', () => {
  it('原生实测通过且 AAC-LC 音轨 → 直接原生播放（零转码）', () => {
    const d = decidePlaybackStrategy(inspectionBase(), probeBase(true));
    expect(d.action).toBe('native');
    expect(d.reasonCategory).toBe('native_verified');
  });

  it('即使 canPlayType=probably，只要实测 videoWidth=0 / outcome=zero_video_dimensions 也必须走完整代理', () => {
    const np = probeBase(false, 'zero_video_dimensions');
    np.canPlayTypeCodecHint = 'probably';
    const ins = inspectionBase();
    ins.probe!.video!.codecName = 'hevc';
    ins.probe!.video!.profile = 'Main 10';
    const d = decidePlaybackStrategy(ins, np);
    expect(d.action).toBe('proxy');
    expect(d.proxyMode).toBe('full');
    expect(d.reasonCategory).toBe('native_failed_video');
  });

  it('原生视频画面通过但 AC-3 音轨策略风险 → 轻量音轨代理（视频 copy + AAC）', () => {
    const ins = inspectionBase({
      audioPolicy: { needsProxy: true, reason: 'AC3 风险转 AAC' },
      selectedAudio: { streamIndex: 1, defaultStreamIndex: 1, isUserSelectedNonDefault: false, reason: '默认', codec: 'ac3' },
    });
    const np = probeBase(true);
    np.audioDecodedSignalDetected = false;
    np.audioMaxAbs = 0;
    const d = decidePlaybackStrategy(ins, np);
    expect(d.action).toBe('proxy');
    expect(d.proxyMode).toBe('audio_remux');
    expect(d.reasonCategory).toBe('audio_policy');
  });

  it('无音频流的 MP4 原生画面通过 → 直接原生播放不误报音频缺失', () => {
    const ins = inspectionBase({
      audioPolicy: { needsProxy: false, reason: '无音轨' },
      selectedAudio: { streamIndex: null, defaultStreamIndex: null, isUserSelectedNonDefault: false, reason: '无音频流' },
    });
    expect(decidePlaybackStrategy(ins, probeBase(true)).action).toBe('native');
  });

  it('用户手动选择非默认音轨 → 即使音轨本身 AAC 也走代理保证所选流生效', () => {
    const ins = inspectionBase({
      selectedAudio: { streamIndex: 4, defaultStreamIndex: 1, isUserSelectedNonDefault: true, reason: '用户指定非默认流', codec: 'aac' },
    });
    const d = decidePlaybackStrategy(ins, probeBase(true));
    expect(d.action).toBe('proxy');
    expect(d.reasonCategory).toBe('user_non_default_audio');
  });

  it('编码摘要行清晰区分视频参数与实际选中音轨参数', () => {
    const s = codecSummaryLine(inspectionBase());
    expect(s).toContain('H264 High');
    expect(s).toContain('yuv420p');
    expect(s).toContain('音频流 #1 AAC');
  });

  it('非零起始时间偏移（format/video start_time >50ms）即使画面原生可播也走完整代理归零时间轴', () => {
    const ins = inspectionBase({
      timestampNeedsNormalization: true,
      timestampNote: 'format.start_time=1.478s video.start_time=1.500s 非零，需要归零',
    });
    const d = decidePlaybackStrategy(ins, probeBase(true));
    expect(d.action).toBe('proxy');
    expect(d.proxyMode).toBe('full');
    expect(d.reasonCategory).toBe('timestamp_normalization');
  });

  it('AC-3 在装有解码器的设备上若 WebAudio 实测解码信号非静音 → 直接原生播放不做音轨转码', () => {
    const ins = inspectionBase({
      audioPolicy: { needsProxy: true, reason: 'AC-3 保守策略兜底' },
      selectedAudio: { streamIndex: 1, defaultStreamIndex: 1, isUserSelectedNonDefault: false, reason: '默认', codec: 'ac3' },
    });
    const np = probeBase(true);
    np.audioMeasured = true;
    np.audioMaxAbs = 0.0884;
    np.audioDecodedSignalDetected = true;
    const d = decidePlaybackStrategy(ins, np);
    expect(d.action).toBe('native');
    expect(d.reason).toContain('0.0884');
  });

  it('无解码器设备上 AC-3 WebAudio 实测信号为 0 或上下文挂起 → 回退轻量音轨 AAC 代理', () => {
    const ins = inspectionBase({
      audioPolicy: { needsProxy: true, reason: 'AC-3 保守策略兜底' },
      selectedAudio: { streamIndex: 1, defaultStreamIndex: 1, isUserSelectedNonDefault: false, reason: '默认', codec: 'ac3' },
    });
    const np = probeBase(true);
    np.audioMeasured = true;
    np.audioMaxAbs = 0;
    np.audioDecodedSignalDetected = false;
    expect(decidePlaybackStrategy(ins, np).proxyMode).toBe('audio_remux');
    np.audioMeasured = false;
    expect(decidePlaybackStrategy(ins, np).proxyMode).toBe('audio_remux');
  });

  it('非默认音轨即使用户设备支持该编码，手动指定后仍生成所选流代理', () => {
    const ins = inspectionBase({
      selectedAudio: { streamIndex: 4, defaultStreamIndex: 1, isUserSelectedNonDefault: true, reason: '用户指定非默认流', codec: 'ac3' },
    });
    const np = probeBase(true);
    np.audioDecodedSignalDetected = true;
    const d = decidePlaybackStrategy(ins, np);
    expect(d.action).toBe('proxy');
    expect(d.reasonCategory).toBe('user_non_default_audio');
  });
});
