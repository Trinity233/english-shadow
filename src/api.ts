import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';
import type { AppInit, CleanCachesResult, ClipSnapshot, LayoutState, MicOsStatus, MicTestRecordingInfo, ProjectData, ProjectListSyncResult, ProjectSummary, SubtitleTrackInfo, ImportSubtitlePreview, CommitSubtitleImportResult, SubtitleFixOptionsInfo, SubtitleFixPreviewInfo, SaveRecordingOptions, Settings, StorageOverview, SubtitleTaskStatus, ThemeAiConnectionResult, ThemeAiGenerateResult, ExportPreviewData, ExportStartOptions, ExportTaskStatus, MkvSubtitleScanResult, MkvImportOptions, MkvImportSummary, MkvImageExtractSummary, DeleteSubtitleTrackResult, RestoreSubtitleTrackResult } from './types';
import type { MediaInspection, StartProxyResponse, PlaybackProxyResult } from './modules/mediaCompatModel';
import type { ThemeFile } from './theme/themeEngine';
import type {
  SeparationAudioSources,
  SeparationModelStatus,
  WaveformData,
} from './modules/separationModel';
import type {
  AiModelInfo,
  AiRuntimeStatus,
  SubtitleDoc,
} from './modules/subtitleModel';

/** 宿主后端命令封装。参数名使用 camelCase，Tauri 会映射到 Rust 的 snake_case。 */
export const api = {
  appInit: () => invoke<AppInit>('app_init'),
  listProjects: () => invoke<ProjectSummary[]>('list_projects'),
  syncProjects: () => invoke<ProjectListSyncResult>('sync_projects'),
  deleteProject: (projectId: string, confirm: boolean) =>
    invoke<ProjectListSyncResult>('delete_project', { projectId, confirm }),
  importVideo: (srcPath: string) => invoke<ProjectData>('import_video', { srcPath }),
  loadProject: (projectId: string) => invoke<ProjectData>('load_project', { projectId }),
  resolveProjectVideo: (projectId: string) => invoke<string>('resolve_project_video', { projectId }),
  inspectMediaCompatibility: (projectId: string, forceProbe = false, preferredAudioStreamIndex: number | null = null) =>
    invoke<MediaInspection>('inspect_media_compatibility', {
      projectId,
      forceProbe,
      preferredAudioStreamIndex,
    }),
  recordNativePlaybackResult: (projectId: string, webviewVersion: string, supported: boolean, outcome: string, summary: Record<string, unknown>) =>
    invoke<void>('record_native_playback_result', {
      projectId,
      webviewVersion,
      supported,
      outcome,
      summary,
    }),
  startMediaProxyConversion: (
    projectId: string,
    options: { audioStreamIndex?: number | null; force?: boolean; proxyMode?: 'auto' | 'full' | 'audio_remux'; preferHardware?: boolean },
  ) => invoke<StartProxyResponse>('start_media_proxy_conversion', { projectId, options }),
  getPlaybackProxyInfo: (projectId: string, audioStreamIndex: number | null = null) =>
    invoke<PlaybackProxyResult>('get_playback_proxy_info', { projectId, audioStreamIndex }),
  clearMediaProxyCache: (projectId: string, clearNativeRecord = false) =>
    invoke<number>('clear_media_proxy_cache', { projectId, clearNativeRecord }),
  saveProjectUi: (
    projectId: string,
    lastPlayheadSec: number,
    selectedTrackId: string | null,
    selectedClipId?: string | null,
  ) =>
    invoke<void>('save_project_ui', {
      projectId,
      lastPlayheadSec,
      selectedTrackId,
      selectedClipId: selectedClipId ?? null,
    }),
  renameProject: (projectId: string, newName: string) =>
    invoke<ProjectSummary>('rename_project', { projectId, newName }),
  saveSettings: (settings: Settings) => invoke<void>('save_settings', { settings }),
  saveLayout: (layout: LayoutState) => invoke<void>('save_layout', { layout }),
  pickVideoFile: () => invoke<string | null>('pick_video_file'),
  openInExplorer: (path: string) => invoke<void>('open_in_explorer', { path }),
  revealProject: (projectId: string) => invoke<void>('reveal_project', { projectId }),
  setFullscreen: (value: boolean) => invoke<void>('set_fullscreen', { value }),
  mpvSetCursorHidden: (hidden: boolean) => invoke<void>('mpv_set_cursor_hidden', { hidden }),
  isFullscreen: () => invoke<boolean>('is_fullscreen'),
  setCursorVisible: (visible: boolean) => invoke<void>('set_cursor_visible', { visible }),
  getMicOsStatus: (deviceName?: string | null) =>
    invoke<MicOsStatus>('get_mic_os_status', { deviceName: deviceName ?? null }),
  setMicOsState: (opts: {
    muted?: boolean | null;
    volumeScalar?: number | null;
    deviceName?: string | null;
  }) =>
    invoke<MicOsStatus>('set_mic_os_state', {
      muted: opts.muted ?? null,
      volumeScalar: opts.volumeScalar ?? null,
      deviceName: opts.deviceName ?? null,
    }),
  saveMicTestRecording: (audioBase64: string, formatExt: string) =>
    invoke<MicTestRecordingInfo>('save_mic_test_recording', { audioBase64, formatExt }),
  logEvent: (level: 'INFO' | 'WARN' | 'ERROR', message: string) =>
    invoke<void>('log_event', { level, message }),

  // ---- 阶段 2：字幕 ----
  startTranscribe: (
    projectId: string,
    options: {
      model?: string;
      language?: string | null;
      wordTimestamps?: boolean;
      vadFilter?: boolean;
      beamSize?: number;
      device?: string;
      computeType?: string;
      cpuThreads?: number;
      priorBackupPath?: string | null;
    },
  ) => invoke<SubtitleDoc>('start_transcribe', { projectId, options }),
  cancelAiTask: (taskId?: string | null, uiClickMs?: number | null) =>
    invoke<void>('cancel_ai_task', { taskId: taskId ?? null, uiClickMs: uiClickMs ?? null }),
  cancelTask: (taskId: string, uiClickMs?: number | null) =>
    invoke<import('./types').BackgroundTaskInfo>('cancel_task', { taskId, uiClickMs: uiClickMs ?? null }),
  listBackgroundTasks: (projectId?: string | null) =>
    invoke<import('./types').BackgroundTaskInfo[]>('list_background_tasks', { projectId: projectId ?? null }),
  listAiModels: () => invoke<AiModelInfo[]>('list_ai_models'),
  loadSubtitles: (projectId: string) => invoke<SubtitleDoc | null>('load_subtitles', { projectId }),
  importSubtitleFile: (projectId: string, srcPath: string) =>
    invoke<SubtitleDoc>('import_subtitle_file', { projectId, srcPath }),
  saveSubtitles: (projectId: string, doc: SubtitleDoc, manual = false, trackId?: string | null) =>
    invoke<void>('save_subtitles', { projectId, doc, manual, trackId: trackId ?? null }),
  pickSubtitleFile: () => invoke<string | null>('pick_subtitle_file'),
  inspectSubtitleFile: (projectId: string, srcPath: string) =>
    invoke<ImportSubtitlePreview>('inspect_subtitle_file', { projectId, srcPath }),
  inspectSubtitleBytes: (projectId: string, fileName: string, dataBase64: string) =>
    invoke<ImportSubtitlePreview>('inspect_subtitle_bytes', { projectId, fileName, dataBase64 }),
  cancelSubtitleImportPreview: (previewId: string) =>
    invoke<void>('cancel_subtitle_import_preview', { previewId }),
  previewSubtitleFixes: (previewId: string, fixes: SubtitleFixOptionsInfo, videoDuration?: number) =>
    invoke<SubtitleFixPreviewInfo>('preview_subtitle_fixes', {
      previewId,
      fixes,
      videoDuration: videoDuration ?? null,
    }),
  commitSubtitleImport: (
    projectId: string,
    options: {
      previewId: string;
      mode: 'add' | 'replace';
      confirmReplace?: boolean;
      targetTrackId?: string | null;
      autoActivate?: boolean;
      name?: string | null;
      language?: string | null;
      fixes: SubtitleFixOptionsInfo;
    },
  ) => invoke<CommitSubtitleImportResult>('commit_subtitle_import', { projectId, options }),
  listSubtitleTracks: (projectId: string) =>
    invoke<{ tracks: SubtitleTrackInfo[]; activeTrackId?: string | null; secondaryTrackId?: string | null }>(
      'list_subtitle_tracks',
      { projectId },
    ),
  switchSubtitleTrack: (projectId: string, trackId: string) =>
    invoke<{ project: import('./types').ProjectData; doc: SubtitleDoc }>('switch_subtitle_track', {
      projectId,
      trackId,
    }),
  loadSubtitleTrackDoc: (projectId: string, trackId: string) =>
    invoke<SubtitleDoc>('load_subtitle_track_doc', { projectId, trackId }),
  updateSubtitleTrackOptions: (
    projectId: string,
    trackId: string,
    patch: { offsetMs?: number | null; name?: string | null; language?: string | null },
  ) =>
    invoke<import('./types').ProjectData>('update_subtitle_track_options', {
      projectId,
      trackId,
      offsetMs: patch.offsetMs ?? null,
      name: patch.name ?? null,
      language: patch.language ?? null,
    }),
  setSecondarySubtitleTrack: (projectId: string, secondaryTrackId: string | null) =>
    invoke<import('./types').ProjectData>('set_secondary_subtitle_track', {
      projectId,
      secondaryTrackId,
    }),
  // ---- MKV 内嵌字幕 / 图像原始素材 / 同名外挂字幕 / 轨道删除撤销 ----
  scanMkvSubtitles: (projectId: string, externalDir?: string | null) =>
    invoke<MkvSubtitleScanResult>('mkv_scan_project_subtitles', {
      projectId,
      externalDirOverride: externalDir ?? null,
    }),
  inspectMkvTextSubtitle: (projectId: string, streamIndex: number) =>
    invoke<ImportSubtitlePreview>('mkv_extract_text_preview', { projectId, streamIndex }),
  importMkvTracks: (projectId: string, options: MkvImportOptions) =>
    invoke<MkvImportSummary>('mkv_import_tracks', { projectId, options }),
  extractMkvImageAssets: (projectId: string, streamIndices: number[]) =>
    invoke<MkvImageExtractSummary>('mkv_extract_image_assets', { projectId, streamIndices }),
  deleteSubtitleTrack: (projectId: string, trackId: string, confirm = true) =>
    invoke<DeleteSubtitleTrackResult>('delete_subtitle_track', { projectId, trackId, confirm }),
  restoreDeletedSubtitleTrack: (projectId: string, tombstoneId: string) =>
    invoke<RestoreSubtitleTrackResult>('restore_deleted_subtitle_track', { projectId, tombstoneId }),
  clearSubtitles: (projectId: string, confirm: boolean) =>
    invoke<string | null>('clear_subtitles', { projectId, confirm }),
  subtitleTaskStatus: () => invoke<SubtitleTaskStatus>('subtitle_task_status'),
  aiRuntimeStatus: () => invoke<AiRuntimeStatus>('ai_runtime_status'),

  // ---- 阶段 3：音源分离与波形 ----
  extractOriginalAudio: (projectId: string) =>
    invoke<ProjectData>('extract_original_audio', { projectId }),
  startSeparation: (
    projectId: string,
    options: {
      startSec?: number | null;
      endSec?: number | null;
      provider?: string;
      hopSec?: number;
      allowLong?: boolean;
      clipId?: string | null;
    },
  ) => invoke<ProjectData>('start_separation', { projectId, options }),
  separationModelStatus: () =>
    invoke<SeparationModelStatus>('separation_model_status'),
  downloadSeparationModel: () =>
    invoke<SeparationModelStatus>('download_separation_model'),
  importSeparationModel: () =>
    invoke<SeparationModelStatus | null>('import_separation_model'),
  resolveSeparationAudio: (projectId: string) =>
    invoke<SeparationAudioSources>('resolve_separation_audio', { projectId }),
  getWaveformPeaks: (
    projectId: string,
    kind: 'mixed' | 'background' | 'voice' | 'recording',
    buckets = 2000,
    relPath?: string,
  ) => invoke<WaveformData>('get_waveform_peaks', { projectId, kind, buckets, relPath: relPath ?? null }),
  updateTrackGains: (projectId: string, gains: Array<{ trackId: string; gainDb: number }>) =>
    invoke<ProjectData>('update_track_gains', { projectId, gains }),
  selectSeparationVersion: (projectId: string, sepId: string) =>
    invoke<ProjectData>('select_separation_version', { projectId, sepId }),
  openExternalUrl: (url: string) => invoke<void>('open_external_url', { url }),

  // ---- 学习片段与个人录音 ----
  createClip: (projectId: string, startSec: number, endSec: number) =>
    invoke<ProjectData>('create_clip', { projectId, startSec, endSec }),
  updateClipBounds: (projectId: string, clipId: string, startSec: number, endSec: number) =>
    invoke<ProjectData>('update_clip_bounds', { projectId, clipId, startSec, endSec }),
  deleteClip: (projectId: string, clipId: string) =>
    invoke<ProjectData>('delete_clip', { projectId, clipId }),
  restoreDeletedClip: (projectId: string, clipId: string) =>
    invoke<ProjectData>('restore_deleted_clip', { projectId, clipId }),
  deleteVoiceGroup: (projectId: string, clipId: string) =>
    invoke<ProjectData>('delete_voice_group', { projectId, clipId }),
  deleteClipRecording: (projectId: string, clipId: string, recordingId: string) =>
    invoke<ProjectData>('delete_clip_recording', { projectId, clipId, recordingId }),
  deleteVoiceTrack: (projectId: string, trackId: string) =>
    invoke<ProjectData>('delete_voice_track', { projectId, trackId }),
  restoreVoiceTrack: (projectId: string) =>
    invoke<ProjectData>('restore_voice_track', { projectId }),
  renameTrack: (projectId: string, trackId: string, label: string) =>
    invoke<ProjectData>('rename_track', { projectId, trackId, label }),
  exportClipRecording: (projectId: string, recordingId: string) =>
    invoke<string | null>('export_clip_recording', { projectId, recordingId }),
  updateRecordingDelay: (projectId: string, clipId: string, recordingId: string, delayMs: number) =>
    invoke<ProjectData>('update_recording_delay', { projectId, clipId, recordingId, delayMs }),
  setClipVoice: (projectId: string, clipId: string, activeVoice: string) =>
    invoke<ProjectData>('set_clip_voice', { projectId, clipId, activeVoice }),
  restoreClipState: (projectId: string, snapshot: ClipSnapshot) =>
    invoke<ProjectData>('restore_clip_state', { projectId, snapshot }),
  saveRecording: (projectId: string, request: SaveRecordingOptions) =>
    invoke<ProjectData>('save_recording', { projectId, request }),
  resolveProjectMediaAbs: (projectId: string, relPath: string) =>
    invoke<string>('resolve_project_media_abs', { projectId, relPath }),
  // ---- 阶段 5：存储、资料库位置、软删录音恢复与 AI 模型管理 ----
  getStorageOverview: () => invoke<StorageOverview>('get_storage_overview'),
  cleanTempCaches: (confirm: boolean) =>
    invoke<CleanCachesResult>('clean_temp_caches', { confirm }),
  changeLibraryRoot: (newRoot: string) =>
    invoke<{ libraryRoot: string; projects: ProjectSummary[] }>('change_library_root', { newRoot }),
  restoreClipRecording: (projectId: string, clipId: string, recordingId: string) =>
    invoke<ProjectData>('restore_clip_recording', { projectId, clipId, recordingId }),
  releaseAiModels: () => invoke<Record<string, unknown>>('release_ai_models'),
  ensureAsrModel: (modelId: string) =>
    invoke<Record<string, unknown>>('ensure_asr_model', { modelId }),

  // ---- 阶段 6：AI Theme Studio（密钥只进后端 Windows 凭据管理器，不入 settings） ----
  themeAiGetConfig: () => invoke<Record<string, unknown>>('theme_ai_get_config'),
  themeAiSaveConfig: (cfg: {
    provider: string;
    endpoint: string;
    model: string;
    timeoutSec: number;
    apiKey?: string | null;
  }) =>
    invoke<Record<string, unknown>>('theme_ai_save_config', {
      provider: cfg.provider,
      endpoint: cfg.endpoint,
      model: cfg.model,
      timeoutSec: cfg.timeoutSec,
      apiKey: cfg.apiKey ?? null,
    }),
  themeAiDeleteKey: () => invoke<Record<string, unknown>>('theme_ai_delete_key'),
  themeAiTestConnection: () =>
    invoke<ThemeAiConnectionResult>('theme_ai_test_connection'),
  themeAiGenerate: (description: string, currentTheme: ThemeFile) =>
    invoke<ThemeAiGenerateResult>('theme_ai_generate', { description, currentTheme }),
  themeListLibrary: () =>
    invoke<{ custom: ThemeFile[]; history: ThemeFile[] }>('theme_list_library'),
  themeSaveCustom: (theme: ThemeFile, allowOverwrite = true) =>
    invoke<ThemeFile>('theme_save_custom', { theme, allowOverwrite }),
  themePickAndImport: () =>
    invoke<ThemeFile | null>('theme_pick_and_import'),
  themeExportFile: (theme: ThemeFile, defaultName: string) =>
    invoke<string | null>('theme_export_file', { theme, defaultName }),
  themeCopyCustom: (themeId: string) =>
    invoke<ThemeFile>('theme_copy_custom', { themeId }),
  themeRenameCustom: (themeId: string, newName: string) =>
    invoke<ThemeFile>('theme_rename_custom', { themeId, newName }),
  themeDeleteCustom: (themeId: string) =>
    invoke<void>('theme_delete_custom', { themeId }),
  themeCommitApply: (previousTheme: ThemeFile | null, nextTheme: ThemeFile) =>
    invoke<{ ok: boolean; historyId?: string | null }>('theme_commit_apply', {
      previousTheme,
      nextTheme,
    }),

  // ---- 阶段 7：视频导出与回收站彻底删除 ----
  getExportPreview: (projectId: string) =>
    invoke<ExportPreviewData>('get_export_preview', { projectId }),
  startVideoExport: (projectId: string, options: ExportStartOptions) =>
    invoke<ExportTaskStatus>('start_video_export', { projectId, options }),
  cancelVideoExport: () => invoke<boolean>('cancel_video_export'),
  getVideoExportStatus: () => invoke<ExportTaskStatus>('get_video_export_status'),
  permanentlyDeleteClipRecording: (
    projectId: string,
    clipId: string,
    recordingId: string,
    confirm: boolean,
  ) =>
    invoke<ProjectData>('permanently_delete_clip_recording', {
      projectId,
      clipId,
      recordingId,
      confirm,
    }),
};

/** 订阅音源分离进度事件（与字幕进度独立频道，不串扰）。 */
export function onSeparationProgress(
  handler: (payload: Record<string, unknown>) => void,
): Promise<UnlistenFn> {
  return listen<Record<string, unknown>>('separation://progress', (e) => handler(e.payload));
}

/** 订阅分离模型下载/加载/初始化状态事件。 */
export function onSeparationModel(
  handler: (payload: Record<string, unknown>) => void,
): Promise<UnlistenFn> {
  return listen<Record<string, unknown>>('separation://model', (e) => handler(e.payload));
}

/** 订阅字幕识别进度事件。 */
export function onSubtitleProgress(
  handler: (payload: Record<string, unknown>) => void,
): Promise<UnlistenFn> {
  return listen<Record<string, unknown>>('subtitle://progress', (e) => handler(e.payload));
}

/** 订阅模型状态事件。 */
export function onModelEvent(
  handler: (payload: Record<string, unknown>) => void,
): Promise<UnlistenFn> {
  return listen<Record<string, unknown>>('subtitle://model', (e) => handler(e.payload));
}

/** 统一的错误文本提取。 */
export function errorText(err: unknown): string {
  if (typeof err === 'string') return err;
  if (err instanceof Error) return err.message;
  return String(err);
}
