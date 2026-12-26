import type { NativeProbeResult } from './nativePlaybackProbe';

export interface MediaStreamSummary {
  index: number;
  codecType: string;
  codecName: string;
  codecLongName?: string | null;
  codecTag?: string | null;
  codecTagString?: string | null;
  profile?: string | null;
  level?: number | null;
  pixFmt?: string | null;
  bitsPerRawSample?: string | null;
  bitDepth?: number | null;
  width?: number | null;
  height?: number | null;
  rFrameRate?: string | null;
  avgFrameRate?: string | null;
  timeBase?: string | null;
  startTime?: number | null;
  duration?: number | null;
  bitRate?: string | null;
  sampleRate?: number | null;
  channels?: number | null;
  channelLayout?: string | null;
  language?: string | null;
  title?: string | null;
  dispositionDefault: boolean;
  attachedPic: boolean;
  rotation?: number | null;
  colorRange?: string | null;
  colorSpace?: string | null;
  colorTransfer?: string | null;
  colorPrimaries?: string | null;
}

export interface Mp4BoxInfo {
  boxType: string;
  offset: number;
  size: number;
}

export interface MediaProbeData {
  sourceRelPath: string;
  sourceAbsPath: string;
  sourceSizeBytes: number;
  sourceModifiedEpochMs: number;
  sourceQuickHash: string;
  formatName: string;
  durationSec: number;
  sizeBytes: number;
  bitRate?: number | null;
  startTime?: number | null;
  nbStreams: number;
  nbAudioStreams: number;
  video?: MediaStreamSummary | null;
  allVideoStreams: MediaStreamSummary[];
  audioStreams: MediaStreamSummary[];
  rotationDeg: number;
  variableFrameRate: boolean;
  moovAtEnd: boolean;
  topLevelBoxes: Mp4BoxInfo[];
  rawFormat: Record<string, unknown>;
  rawStreams: unknown[];
  probedAt: string;
  probeElapsedMs: number;
}

export interface FfmpegCapabilities {
  ffmpegPath: string;
  ffprobePath: string;
  version: string;
  buildConfiguration: string;
  hasLibx264: boolean;
  hasAac: boolean;
  hasTonemap: boolean;
  hasZscale: boolean;
  hwaccels: string[];
  hwEncoderCandidates: string[];
  hwEncoderAvailable: string[];
  hwProbeNotes: string[];
}

export interface ProxyManifest {
  version: number;
  projectId: string;
  sourceRelPath: string;
  sourceAbsPath: string;
  sourceSizeBytes: number;
  sourceModifiedEpochMs: number;
  sourceQuickHash: string;
  audioStreamIndex: number;
  defaultAudioStreamIndex?: number | null;
  proxyRelPath: string;
  proxyFileName: string;
  proxyMode: string;
  videoEncoder: string;
  videoCodec: string;
  pixelFormat: string;
  width: number;
  height: number;
  audioCodec?: string | null;
  audioSampleRate?: number | null;
  audioChannels?: number | null;
  sourceDurationSec: number;
  proxyDurationSec: number;
  sourceVideoStartTimeSec?: number | null;
  proxyVideoStartTimeSec?: number | null;
  suggestedOffsetSec: number;
  proxyBytes: number;
  proxyModifiedEpochMs: number;
  elapsedMs: number;
  ffmpegVersion: string;
  hardwareAccelerationUsed: boolean;
  fallbackApplied: boolean;
  validation: string;
  createdAt: string;
}

export interface ProxyCacheStatus {
  exists: boolean;
  valid: boolean;
  reason: string;
  proxyAbsPath?: string | null;
  manifest?: ProxyManifest | null;
}

export interface AudioSelection {
  streamIndex?: number | null;
  audioOrdinal?: number | null;
  defaultStreamIndex?: number | null;
  isUserSelectedNonDefault: boolean;
  reason: string;
  codec?: string | null;
  profile?: string | null;
  channels?: number | null;
  sampleRate?: number | null;
  language?: string | null;
  title?: string | null;
}

export interface AudioCompatibilityPolicy {
  needsProxy: boolean;
  reason: string;
}

export interface NativePlaybackRecord {
  sourceQuickHash: string;
  sourceSizeBytes: number;
  webviewVersion: string;
  supported: boolean;
  outcome: string;
  summary: Record<string, unknown>;
  updatedAt: string;
}

export interface MediaInspection {
  projectId: string;
  sourceRelPath: string;
  sourceAbsPath: string;
  sourceExists: boolean;
  sourceSizeBytes: number;
  sourceModifiedEpochMs: number;
  sourceQuickHash: string;
  probe?: MediaProbeData | null;
  probeError?: string | null;
  probeFromCache: boolean;
  probeElapsedMs: number;
  selectedAudio: AudioSelection;
  audioPolicy: AudioCompatibilityPolicy;
  mimeCodecHint: string;
  nativeVideoHint: string;
  nativeVideoHintReasons: string[];
  timestampNeedsNormalization: boolean;
  timestampNote: string;
  proxyCache: ProxyCacheStatus;
  recordedNative?: NativePlaybackRecord | null;
  ffmpeg: FfmpegCapabilities;
}

export interface StartProxyResponse {
  taskId: string;
  alreadyRunning: boolean;
}

export interface PlaybackProxyResult {
  absPath: string;
  relPath: string;
  proxyFileName: string;
  projectDurationSec: number;
  proxyDurationSec: number;
  suggestedOffsetSec: number;
  proxyMode: string;
  videoEncoder: string;
  videoCodec: string;
  pixelFormat: string;
  elapsedMs: number;
  cacheHit: boolean;
  manifest: ProxyManifest;
}

export interface PlaybackStrategyDecision {
  action: 'native' | 'proxy';
  proxyMode: 'full' | 'audio_remux';
  reason: string;
  reasonCategory: 'native_verified' | 'native_failed_video' | 'timestamp_normalization' | 'audio_policy' | 'user_non_default_audio';
}

/**
 * 原生实测结果 + 音轨策略 → 最终播放决策（纯函数，便于穷举单测）。
 * 只要原生实测未通过视频画面验证，一律完整转码为 H.264/yuv420p + AAC-LC；
 * 若原生视频画面已通过但音轨编码策略有风险或用户手动选了非默认音轨，则走 `-c:v copy` 轻量代理。
 */
export function decidePlaybackStrategy(
  inspection: MediaInspection,
  nativeProbe: NativeProbeResult | null,
): PlaybackStrategyDecision {
  if (!nativeProbe || !nativeProbe.supported) {
    const why = nativeProbe
      ? `${nativeProbe.outcome}（errorCode=${nativeProbe.errorCode ?? '-'}，video=${nativeProbe.videoWidth}x${nativeProbe.videoHeight}）`
      : '未执行原生探测';
    return {
      action: 'proxy',
      proxyMode: 'full',
      reason: `原视频无法在当前 WebView2 原生解码视频画面：${why}`,
      reasonCategory: 'native_failed_video',
    };
  }
  if (inspection.timestampNeedsNormalization) {
    return {
      action: 'proxy',
      proxyMode: 'full',
      reason: inspection.timestampNote || '容器或视频流存在非零起始时间偏移，通过代理重编码将项目时间统一归零（纯平移对齐）',
      reasonCategory: 'timestamp_normalization',
    };
  }
  const hasSelectedAudio = inspection.selectedAudio.streamIndex !== null && inspection.selectedAudio.streamIndex !== undefined;
  if (hasSelectedAudio && inspection.selectedAudio.isUserSelectedNonDefault) {
    return {
      action: 'proxy',
      proxyMode: 'audio_remux',
      reason: `已手动选择非默认音轨（stream index=${inspection.selectedAudio.streamIndex}），通过代理封装保证所选音轨生效`,
      reasonCategory: 'user_non_default_audio',
    };
  }
  // 自适应音频策略：只有「原生未实测到非静音解码信号」且「编码策略有风险」时才转 AAC 音频代理；
  // 若 WebAudio 已在零增益分析器上测到非静音解码能量，直接原生播放，绝不进行不必要的转码。
  if (hasSelectedAudio && inspection.audioPolicy.needsProxy && !nativeProbe.audioDecodedSignalDetected) {
    const extra = nativeProbe.audioMeasured
      ? `原生 WebAudio 已测但当前探测窗口信号幅度过低（maxAbs=${nativeProbe.audioMaxAbs}）`
      : '原生 WebAudio 音频分析不可用或上下文未运行';
    return {
      action: 'proxy',
      proxyMode: 'audio_remux',
      reason: `原生视频画面可解码，但未能实测确认原音轨有声解码输出（${extra}），为防无声风险启用音轨兼容：${inspection.audioPolicy.reason}`,
      reasonCategory: 'audio_policy',
    };
  }
  const audioNote = hasSelectedAudio
    ? nativeProbe.audioDecodedSignalDetected
      ? `原音轨经 WebAudio 零增益分析实测有非静音解码信号（maxAbs=${nativeProbe.audioMaxAbs}），确认本机原生可听`
      : inspection.audioPolicy.reason
    : '无音轨，不存在音频解码问题';
  return {
    action: 'native',
    proxyMode: 'full',
    reason: `${nativeProbe.diagnostics}；${audioNote}`,
    reasonCategory: 'native_verified',
  };
}

export function mediaErrorCodeText(code: number | null | undefined): string {
  if (code === null || code === undefined || code === 0) return '无 HTMLMediaElement 错误码';
  switch (code) {
    case 1:
      return 'MEDIA_ERR_ABORTED (1)：播放被中止';
    case 2:
      return 'MEDIA_ERR_NETWORK (2)：媒体读取/网络错误';
    case 3:
      return 'MEDIA_ERR_DECODE (3)：解码失败';
    case 4:
      return 'MEDIA_ERR_SRC_NOT_SUPPORTED (4)：当前播放器不支持该编码或容器流';
    default:
      return `媒体错误码 ${code}`;
  }
}

function fmtFps(stream?: MediaStreamSummary | null): string {
  if (!stream) return '-';
  const raw = stream.avgFrameRate || stream.rFrameRate || '';
  const parts = raw.split('/');
  const fps = parts.length === 2 ? Number(parts[0]) / Math.max(1, Number(parts[1])) : Number(raw);
  return Number.isFinite(fps) && fps > 0 ? fps.toFixed(2).replace(/\.00$/, '') : raw || '-';
}

export function codecSummaryLine(inspection: MediaInspection | null | undefined): string {
  if (!inspection) return '尚未读取编码信息';
  const v = inspection.probe?.video;
  const vText = v
    ? `${v.codecName.toUpperCase()} ${v.profile ?? ''} · ${v.pixFmt ?? '?'} (${v.bitDepth ?? '?'}bit) · ${v.width ?? '?'}×${v.height ?? '?'} · ${fmtFps(v)}fps`
    : '无有效视频流';
  const a = inspection.selectedAudio;
  const aText =
    a.streamIndex !== null && a.streamIndex !== undefined
      ? `音频流 #${a.streamIndex} ${(a.codec ?? '?').toUpperCase()}${a.profile ? ` (${a.profile})` : ''} ${a.sampleRate ?? '?'}Hz ${a.channels ?? '?'}声道`
      : '无音频流';
  return `${vText} ｜ ${aText}`;
}

export function formatProxyModeLabel(mode: string): string {
  if (mode === 'audio_remux') return '轻量音轨代理（视频原码流无损 copy + AAC-LC）';
  return '完整兼容代理（H.264 / yuv420p / avc1 + AAC-LC）';
}
