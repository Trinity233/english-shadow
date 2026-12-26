import type { ThemeFile } from './theme/themeEngine';
/** 与 schemas/project.schema.json 及 Rust 侧 model.rs 一一对应。 */

export interface VideoInfo {
  relPath: string;
  fileName?: string;
  sizeBytes?: number;
  container?: string;
  durationSec: number;
  width: number;
  height: number;
  fps: number;
  videoCodec?: string;
  audioCodec?: string;
  audioSampleRate?: number;
  audioChannels?: number;
}

export interface AudioInfo {
  relPath: string;
  sampleRate?: number;
  channels?: number;
  durationSec?: number;
}

export interface Source {
  video: VideoInfo;
  audio?: AudioInfo | null;
}

export interface Subtitles {
  srt: string;
  vtt: string;
  language?: string;
  engine?: string;
  model?: string;
  generatedAt?: string;
  edited?: boolean;
  cueCount?: number;
  wordTimestamps?: boolean;
}

export interface StemInfo {
  relPath: string;
  sampleRate?: number | null;
  channels?: number | null;
  durationSec?: number | null;
}

export interface SeparationHistoryEntry {
  sepId: string;
  clipId?: string | null;
  engine?: string | null;
  model?: string | null;
  provider?: string | null;
  hopSec?: number | null;
  startSec: number;
  endSec: number;
  completedAt?: string | null;
  elapsedSec?: number | null;
  background: StemInfo;
  voice: StemInfo;
}

export interface Separation {
  status: 'none' | 'running' | 'done' | 'failed';
  engine?: string | null;
  model?: string | null;
  provider?: string | null;
  hopSec?: number | null;
  chunkSec?: number | null;
  rangeStartSec?: number | null;
  rangeEndSec?: number | null;
  elapsedSec?: number | null;
  startedAt?: string | null;
  completedAt?: string | null;
  errorMessage?: string | null;
  background?: StemInfo | null;
  voice?: StemInfo | null;
  history?: SeparationHistoryEntry[];
  clipId?: string | null;
}

export interface Recording {
  recordingId: string;
  relPath: string;
  createdAt: string;
  durationSec?: number;
  sampleRate?: number;
  channels?: number;
  delayMs?: number;
  deletedAt?: string | null;
}

export interface Clip {
  clipId: string;
  label?: string;
  order?: number;
  startSec: number;
  endSec: number;
  createdAt?: string;
  activeRecordingId?: string | null;
  voiceGroupDeleted?: boolean;
  recordings: Recording[];
}

export type TrackKind = 'mixed' | 'background' | 'originalVoice' | 'recording';

export interface Track {
  trackId: string;
  kind: TrackKind;
  relPath?: string;
  clipId?: string;
  recordingId?: string;
  gainDb?: number;
  locked?: boolean;
  label?: string | null;
  deletedAt?: string | null;
}

export interface UiState {
  lastPlayheadSec?: number;
  selectedClipId?: string | null;
  selectedTrackId?: string | null;
  activeVoice?: string;
}

export interface TaskState {
  status?: string;
  model?: string;
  updatedAt?: string;
  errorMessage?: string;
}

export interface AiState {
  subtitleTask?: TaskState;
  separationTask?: TaskState;
}

export interface DeletedClip {
  clip: Clip;
  deletedAt: string;
  recordingTracks?: Track[];
  previouslyActiveRecordingIds?: string[];
  separationSnapshot?: Separation | null;
}

export interface ProjectData {
  format: string;
  schemaVersion: number;
  projectId: string;
  displayName: string;
  createdAt: string;
  updatedAt: string;
  source: Source;
  subtitles?: Subtitles | null;
  separation: Separation;
  clips: Clip[];
  deletedClips?: DeletedClip[];
  tracks: Track[];
  ui: UiState;
  aiState: AiState;
  subtitleTracks?: SubtitleTrackInfo[];
  activeSubtitleTrackId?: string | null;
  secondarySubtitleTrackId?: string | null;
}

export interface ProjectSummary {
  projectId: string;
  folderName: string;
  displayName: string;
  relPath: string;
  createdAt: string;
  lastOpenedAt?: string | null;
  durationSec: number;
  width: number;
  height: number;
  hasSubtitles: boolean;
  separationStatus: string;
  broken: boolean;
}

/** 资料库列表与磁盘对账结果：最新有效列表 + 本次确认移除的 projectId（含外部删除与右键删除）。 */
export interface ProjectListSyncResult {
  projects: ProjectSummary[];
  removedProjectIds: string[];
}

export interface AppearanceSettings {
  themeId: string;
  themeFamily: string;
  followSystem: boolean;
  customTheme?: ThemeFile | null;
}

export interface AudioSeparationPrefs {
  provider: 'auto' | 'dml' | 'cpu';
  hopSec: number;
}

export interface AudioRecordingPrefs {
  delayMs: number;
  deviceId?: string;
  /** 每秒提示音开关（默认 true） */
  chimeEnabled?: boolean;
  /** 倒计时提示音量 0~1（默认 0.12） */
  chimeVolume?: number;
  /** 默认背景声音量 dB（默认 0，应用到当前背景轨及新分离轨道初始参考） */
  defaultBgGainDb?: number;
  /** 默认原始人声音量 dB（默认 0） */
  defaultVoiceGainDb?: number;
  /** standard=开启浏览器回声消除/降噪/自动增益；raw=关闭三项处理（测试录音与 V 录音统一生效） */
  processingMode?: 'standard' | 'raw';
  /** V 跟读录音是否开启回声消除 AEC：默认 false（实测开启 AEC 在背景伴读时会把跟读人声当回声抑制，用户实测 RMS -66.9dB 底噪） */
  vEchoCancellation?: boolean;
}

export interface AudioTranscribePrefs {
  model?: string;
  language?: string;
  /** 模型下载源 HTTPS 主机名（如 https://hf-mirror.com / https://huggingface.co）；空则默认镜像 */
  mirror?: string;
  /** 推理设备：auto（有 CUDA 用 CUDA，否则 CPU）/ cpu / cuda */
  device?: string;
  computeType?: string;
  cpuThreads?: number;
  beamSize?: number;
}

export type TaskStatus = 'queued' | 'running' | 'cancelling' | 'cancelled' | 'completed' | 'failed';

export interface BackgroundTaskInfo {
  taskId: string;
  projectId: string;
  segmentId?: string | null;
  kind: string;
  status: TaskStatus;
  stage: string;
  model?: string | null;
  device?: string | null;
  computeType?: string | null;
  percent: number;
  processedSec: number;
  totalSec: number;
  etaSec?: number | null;
  createdAt: string;
  startedAt?: string | null;
  endedAt?: string | null;
  cancelRequestedAt?: string | null;
  cancelConfirmedAt?: string | null;
  cancelRequestedMs?: number | null;
  cancelConfirmedMs?: number | null;
  uiClickMs?: number | null;
  workerStopMs?: number | null;
  errorCode?: string | null;
  message?: string | null;
  exitCode?: number | null;
}

export interface ThemeAiConfig {
  provider?: string;
  endpoint?: string;
  model?: string;
  timeoutSec?: number;
}

export interface Settings {
  schemaVersion: number;
  libraryRoot?: string | null;
  lastProjectId?: string | null;
  appearance: AppearanceSettings;
  shortcuts: Record<string, string[]>;
  audioSeparation?: AudioSeparationPrefs;
  audioRecording?: AudioRecordingPrefs;
  audioTranscribe?: AudioTranscribePrefs;
  themeAi?: ThemeAiConfig;
}

export interface LayoutState {
  leftWidth: number;
  rightWidth: number;
  timelineHeight: number;
  leftCollapsed: boolean;
  rightCollapsed: boolean;
  /** 临时折叠时间轴（保留细展开条） */
  timelineCollapsed?: boolean;
  /** 紧凑模式：隐藏低频文字说明，仅保留刻度与轨道核心信息 */
  timelineCompact?: boolean;
  /** 音频轨道高度（px），轨道多时纵向滚动 */
  trackHeight?: number;
}

export interface AppInit {
  appVersion: string;
  libraryRoot: string;
  settings: Settings;
  layout: unknown;
  projects: ProjectSummary[];
  lastProjectId?: string | null;
  cliImport?: string | null;
  ffprobePath?: string | null;
}

export interface Toast {
  id: number;
  kind: 'info' | 'error';
  text: string;
}

export interface SubtitleTaskStatus {
  runningProjectId: string | null;
  taskId?: string | null;
  percent?: number;
  processedSec?: number;
  totalSec?: number;
  etaSec?: number | null;
  busy?: boolean;
}

export interface ClipSnapshot {
  separation?: Separation | null;
  deletedClips?: DeletedClip[];
  clips: Clip[];
  tracks: Track[];
  selectedClipId?: string | null;
  activeVoice?: string | null;
  selectedTrackId?: string | null;
}

export interface MicOsStatus {
  available: boolean;
  name: string;
  endpointId: string;
  muted: boolean;
  volumeScalar: number;
  volumeDb: number;
  meterPeak: number;
  errorMessage?: string | null;
  requestedName?: string | null;
  matchedBy?: 'default' | 'exact' | 'fallback-default' | string | null;
}

export interface StorageOverview {
  libraryRoot: string;
  freeDiskBytes: number;
  totalDiskBytes: number;
  libraryBytes: number;
  sourceVideoBytes: number;
  stemsBytes: number;
  recordingsBytes: number;
  subtitlesBytes: number;
  cacheBytes: number;
  waveformCacheBytes: number;
  micTestCacheBytes: number;
  tmpStagingBytes: number;
  logsBytes: number;
  staleTmpDirs: number;
  brokenProjects: number;
  sidecarBusy: boolean;
}

export interface CleanCachesResult {
  removedFiles: number;
  removedDirs: number;
  freedBytes: number;
  cleanedCategories: string[];
  skippedNote?: string;
}

export interface ThemeAiConnectionResult {
  ok: boolean;
  latencyMs?: number;
  model?: string | null;
  replyPreview?: string | null;
  errorKind?: string | null;
  message: string;
}

export interface ThemeAiGenerateResult {
  theme: import('./theme/themeEngine').ThemeFile;
  rawPreview: string;
  model: string;
  elapsedMs: number;
  attempts: number;
}

export interface MicTestRecordingInfo {
  wavPath: string;
  durationSec: number;
  sampleRate: number;
  channels: number;
  sizeBytes: number;
  peakAbs: number;
  rms: number;
  peakDb: number;
}

export interface SaveRecordingOptions {
  clipId: string;
  audioBase64: string;
  formatExt: string;
  delayMs?: number;
  durationHintSec?: number;
}

export interface ExportRecordingOption {
  recordingId: string;
  label: string;
  durationSec?: number | null;
  delayMs?: number;
  createdAt?: string;
}

export interface ExportClipItem {
  clipId: string;
  label: string;
  startSec: number;
  endSec: number;
  hasRecording: boolean;
  defaultRecordingId?: string | null;
  recordings: ExportRecordingOption[];
}

export interface ExportPreviewData {
  projectId: string;
  videoPath: string;
  videoName: string;
  durationSec: number;
  width: number;
  height: number;
  fps: number;
  videoCodec?: string | null;
  audioCodec?: string | null;
  defaultDir: string;
  recommendedName: string;
  separation: {
    ready: boolean;
    rangeStartSec: number;
    rangeEndSec: number;
  };
  clips: ExportClipItem[];
  hasSubtitles: boolean;
  note?: string;
}

export interface ExportTaskStatus {
  taskId?: string | null;
  projectId?: string | null;
  status: 'idle' | 'running' | 'done' | 'cancelled' | 'error';
  percent: number;
  processedSec: number;
  durationSec: number;
  etaSec?: number | null;
  outputPath?: string | null;
  subtitlePaths?: string[];
  message: string;
}

export interface ExportStartOptions {
  exportMode?: 'full' | 'clip';
  clipId?: string | null;
  /** 片段模式音轨人声选择：'original' 为原始人声，其它值为 recordingId */
  voiceKey?: string | null;
  exportSubtitleFile?: boolean;
  burnSubtitles: boolean;
  outputDir?: string | null;
  crf?: number | null;
  preset?: string | null;
  clipVoiceMap?: Record<string, string | null>;
}


/** 字幕轨道元数据：AI 识别 / 外部导入 / 人工编辑后 / 其他语言轨道各自独立。 */
/** MKV 内嵌文本字幕轨道扩展元数据（source 保持 imported，origin 标记 mkv_embedded）。 */
export interface MkvSubtitleTrackMeta {
  containerFormat: string;
  /** Matroska EBML TrackNumber（通常 1 起，可有空洞）。 */
  matroskaTrackNumber: number;
  /** 所有 TrackEntry 中 0 基序号（对应 mkvmerge/mkvextract track id 语义），不等于 ffStreamIndex。 */
  mkvTrackIndex: number;
  trackUid?: string | null;
  /** ffprobe stream.index，FFmpeg `-map 0:<ffStreamIndex>` 唯一权威参数。 */
  ffStreamIndex: number;
  /** Matroska CodecID，如 S_TEXT/UTF8、S_TEXT/ASS、S_HDMV/PGS。 */
  codecId: string;
  ffmpegCodecName?: string | null;
  originalTrackName?: string | null;
  /** 容器原始语言标签（如 eng、chi、und），language 字段为映射后的语言。 */
  languageTag?: string | null;
  defaultFlag: boolean;
  forcedFlag: boolean;
  hearingImpairedFlag: boolean;
}

export interface SubtitleTrackInfo {
  trackId: string;
  source: 'ai' | 'imported';
  origin?: string | null;
  mkvMeta?: MkvSubtitleTrackMeta | null;
  name: string;
  format: string;
  language?: string | null;
  edited: boolean;
  originalRelPath?: string | null;
  parsedRelPath: string;
  currentRelPath: string;
  srtRelPath: string;
  vttRelPath: string;
  offsetMs: number;
  cueCount: number;
  wordTimestamps: boolean;
  encoding?: string | null;
  styleMeta?: Record<string, unknown> | null;
  importedAt: string;
  updatedAt: string;
}

export interface SubtitleIssueSummary {
  inverted: number;
  outOfBounds: number;
  outOfOrder: number;
  overlap: number;
  empty: number;
  duplicate: number;
}

export interface SubtitleIssueInfo {
  kind: string;
  index: number;
  message: string;
  autoFixable: boolean;
  losesContentIfDropped: boolean;
}

export interface SubtitleFixOptionsInfo {
  sortByTime: boolean;
  swapInverted: boolean;
  fixNonPositive: boolean;
  trimOverlap: boolean;
  dropOutOfBounds: boolean;
  dropEmpty: boolean;
  dropDuplicates: boolean;
}

export interface SubtitleFixPreviewInfo {
  cueCount: number;
  removedCount: number;
  remainingInvalid: number;
  summaryAfter: SubtitleIssueSummary;
  appliedNotes: string[];
}

export interface ImportSubtitlePreview {
  previewId: string;
  fileName: string;
  fingerprint: string;
  detectedFormat: string;
  encoding: string;
  language?: string | null;
  isBilingual: boolean;
  bilingualCueCount: number;
  intervalDerived: boolean;
  parser: string;
  rawCueCount: number;
  fileSizeBytes: number;
  sampleCues: import('./modules/subtitleModel').SubtitleCue[];
  issues: SubtitleIssueInfo[];
  issueSummary: SubtitleIssueSummary;
  hasExistingSubtitles: boolean;
  existingTracks: SubtitleTrackInfo[];
  activeTrackId?: string | null;
  videoDurationSec: number;
  detectReason: string;
  skippedNonDialogue: number;
  bilingualSuggestion?: string | null;
}

export interface CommitSubtitleImportResult {
  mode: string;
  trackId: string;
  fileName: string;
  format: string;
  language?: string | null;
  cueCount: number;
  removedCount: number;
  message: string;
  project: ProjectData;
}

export interface MkvAudioStreamInfo {
  streamIndex: number;
  codecName: string;
  codecLongName?: string | null;
  language?: string | null;
  title?: string | null;
  channels: number;
  sampleRate?: number | null;
  channelLayout?: string | null;
  defaultFlag: boolean;
  forcedFlag: boolean;
  mkvTrackIndex?: number | null;
  matroskaTrackNumber?: number | null;
}

export interface MkvSubtitleStreamInfo {
  streamIndex?: number | null;
  subtitleOrdinal: number;
  mkvTrackIndex: number;
  matroskaTrackNumber: number;
  trackUid?: string | null;
  trackName?: string | null;
  language?: string | null;
  normalizedLanguage?: string | null;
  codecId: string;
  ffmpegCodecName: string;
  codecPrivateSize: number;
  defaultFlag: boolean;
  forcedFlag: boolean;
  hearingImpairedFlag: boolean;
  /** text | image | unknown */
  subtitleKind: 'text' | 'image' | 'unknown' | string;
  imageFormat?: 'PGS' | 'VobSub' | 'DVBSub' | string | null;
  targetFormat?: string | null;
  textImportSupported: boolean;
  rawExtractSupported: boolean;
  unsupportedReason?: string | null;
  alreadyImported: boolean;
  importedTrackId?: string | null;
  nativeSupported: boolean;
}

export interface MkvAttachmentInfo {
  fileName: string;
  mimeType?: string | null;
  sizeBytes: number;
  fileUid?: string | null;
}

export interface ExternalSubtitleCandidate {
  path: string;
  fileName: string;
  format: string;
  language?: string | null;
  sizeBytes: number;
  encodingGuess: string;
  alreadyImported: boolean;
}

export interface ExtractedImageAsset {
  streamIndex: number;
  codecId: string;
  imageFormat: string;
  trackName?: string | null;
  language?: string | null;
  primaryRelPath: string;
  assetRelPaths: string[];
  sizeBytes: number;
  packetCount: number;
  extractedAt: string;
  existsOnDisk: boolean;
}

export interface MkvSubtitleScanResult {
  projectId: string;
  isMkv: boolean;
  containerFormat: string;
  videoFileName: string;
  videoRelPath: string;
  durationSec: number;
  width: number;
  height: number;
  fps: number;
  videoCodec?: string | null;
  audioStreams: MkvAudioStreamInfo[];
  subtitleStreams: MkvSubtitleStreamInfo[];
  attachments: MkvAttachmentInfo[];
  externalSubtitles: ExternalSubtitleCandidate[];
  externalDir?: string | null;
  imageAssets: ExtractedImageAsset[];
}

export interface MkvImportOptions {
  streamIndices?: number[];
  externalPaths?: string[];
  autoActivate?: boolean | null;
  allowDuplicates?: boolean | null;
}

export interface MkvImportItemResult {
  kind: 'embedded' | 'external' | string;
  key: string;
  ok: boolean;
  skipped: boolean;
  trackId?: string | null;
  fileName: string;
  format?: string | null;
  language?: string | null;
  cueCount?: number | null;
  message: string;
}

export interface MkvImportSummary {
  importedCount: number;
  skippedCount: number;
  failedCount: number;
  results: MkvImportItemResult[];
  project: ProjectData;
  activeDoc?: import('./modules/subtitleModel').SubtitleDoc | null;
}

export interface MkvImageExtractItem {
  streamIndex: number;
  ok: boolean;
  asset?: ExtractedImageAsset | null;
  message: string;
}

export interface MkvImageExtractSummary {
  results: MkvImageExtractItem[];
  assets: ExtractedImageAsset[];
  message: string;
}

export interface DeleteSubtitleTrackResult {
  project: ProjectData;
  trackId: string;
  tombstoneId: string;
  activeTrackId?: string | null;
  message: string;
}

export interface RestoreSubtitleTrackResult {
  project: ProjectData;
  trackId: string;
  activeTrackId?: string | null;
  message: string;
}
