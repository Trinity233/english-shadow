/**
 * libmpv Tauri 命令与事件的前端类型化客户端（不含任何播放器状态，供 playbackClock / transport / UI 共用）。
 */
import { invoke } from '@tauri-apps/api/core';
import { listen, type UnlistenFn } from '@tauri-apps/api/event';

export interface MpvTrackInfo {
  id: number;
  kind: string;
  ffIndex?: number | null;
  lang?: string;
  title?: string;
  codec?: string;
  image?: boolean;
}

export interface MpvInitInfo {
  mpvVersion: string;
  ffmpegVersion: string;
  clientApiVersion: number;
  dllPath: string;
  childHwnd: number;
  mainHwnd: number;
}

export interface MpvClockPayload {
  generation: number;
  seq: number;
  timePos: number;
  duration: number;
  paused: boolean;
  seeking: boolean;
  speed: number;
  source: string;
  emitWallMs: number;
}

export interface MpvRectInfo {
  actualScreenLeft: number;
  actualScreenTop: number;
  actualWidth: number;
  actualHeight: number;
  expectedScreenLeft: number;
  expectedScreenTop: number;
  expectedWidth: number;
  expectedHeight: number;
  positionErrorPx: number;
  sizeErrorPx: number;
  isVisible: boolean;
  isFullscreen: boolean;
  childIsDescendantOfMain: boolean;
}

export interface MpvStateSnapshot {
  generation: number;
  seq: number;
  event: string;
  timePos: number;
  duration: number;
  paused: boolean;
  seeking: boolean;
  mute: boolean;
  speed: number;
  aid: string;
  sid?: string;
  subVisibility?: boolean;
  audioChannels: string;
  audioOutChannels: string;
  audioFormat: string;
  audioRate: number;
  hwdecCurrent: string;
  videoCodec: string;
  videoPixFmt: string;
  videoW: number;
  videoH: number;
  fileLoadedCount: number;
  endFileCount: number;
  endFileReason?: number | null;
  endFileError?: number | null;
  playbackRestartCount: number;
  frameDropCount?: number | null;
  decoderFrameDropCount?: number | null;
  timeEmitCount: number;
  lastError?: string | null;
  currentFilePath: string;
  tracks: MpvTrackInfo[];
  mpvVersion: string;
  childHwnd: number;
  childRect: { left: number; top: number; right: number; bottom: number };
  childIsDescendantOfMain: boolean;
  focusInsideMainWindow: boolean;
  focusIsVideoChild: boolean;
  isForegroundWindow: boolean;
  cursorHiddenNative: boolean;
  inputDefaultBindings: string;
  emitWallMs: number;
}

export interface MpvPointerEvent {
  kind: 'move' | 'down' | string;
  wallMs: number;
}

export interface MpvCssRectInput {
  left: number;
  top: number;
  width: number;
  height: number;
  innerWidth: number;
  innerHeight: number;
}

export const mpvClient = {
  init: (dllPath?: string) => invoke<MpvInitInfo>('mpv_init', { dllPath: dllPath ?? null }),
  loadFile: (args: {
    generation: number;
    nativePath: string;
    startSec?: number | null;
    preferredStreamIndex?: number | null;
    autoplay: boolean;
    initialMute?: boolean;
    audioChannels?: string | null;
  }) =>
    invoke<MpvStateSnapshot>('mpv_load_file', {
      generation: args.generation,
      nativePath: args.nativePath,
      startSec: args.startSec ?? null,
      preferredStreamIndex: args.preferredStreamIndex ?? null,
      autoplay: args.autoplay,
      initialMute: args.initialMute ?? false,
      audioChannels: args.audioChannels ?? null,
    }),
  play: () => invoke<void>('mpv_play'),
  pause: () => invoke<void>('mpv_pause'),
  togglePause: () => invoke<boolean>('mpv_toggle_pause'),
  seek: (sec: number, exact = true) => invoke<number>('mpv_seek', { sec, exact }),
  seekRelative: (delta: number) => invoke<number>('mpv_seek_relative', { delta }),
  setSpeed: (speed: number) => invoke<void>('mpv_set_speed', { speed }),
  audioRoute: (args: {
    generation: number;
    seq: number;
    mute: boolean;
    speed?: number | null;
    aid?: string | null;
    volume?: number | null;
  }) =>
    invoke<boolean>('mpv_audio_route', {
      generation: args.generation,
      seq: args.seq,
      mute: args.mute,
      speed: args.speed ?? null,
      aid: args.aid ?? null,
      volume: args.volume ?? null,
    }),
  setAid: (aid: string) => invoke<string>('mpv_set_aid', { aid }),
  setAidByFfIndex: (streamIndex: number | null) =>
    invoke<string>('mpv_set_aid_by_ffindex', { streamIndex }),
  setSidByFfIndex: (streamIndex: number | null) =>
    invoke<string>('mpv_set_sid_by_ffindex', { streamIndex }),
  setSubVisibility: (visible: boolean) =>
    invoke<void>('mpv_set_sub_visibility', { visible }),
  setHwdec: (hwdec: string) => invoke<void>('mpv_set_hwdec', { hwdec }),
  setAudioChannels: (channels: string) => invoke<void>('mpv_set_audio_channels', { channels }),
  setMute: (mute: boolean) => invoke<void>('mpv_set_mute', { mute }),
  showText: (text: string, durationMs = 1000) => invoke<void>('mpv_show_text', { text, durationMs }),
  syncRect: (rect: MpvCssRectInput, visible: boolean) =>
    invoke<MpvRectInfo>('mpv_sync_rect', { rect, visible }),
  setSurfaceVisible: (visible: boolean) => invoke<void>('mpv_set_surface_visible', { visible }),
  setCursorHidden: (hidden: boolean) => invoke<void>('mpv_set_cursor_hidden', { hidden }),
  stop: () => invoke<void>('mpv_stop'),
  getState: () => invoke<MpvStateSnapshot>('mpv_get_state'),
  shutdown: () => invoke<void>('mpv_shutdown'),
};

export function onMpvClock(handler: (payload: MpvClockPayload) => void): Promise<UnlistenFn> {
  return listen<MpvClockPayload>('mpv://clock', (e) => handler(e.payload));
}
export function onMpvState(handler: (payload: MpvStateSnapshot) => void): Promise<UnlistenFn> {
  return listen<MpvStateSnapshot>('mpv://state', (e) => handler(e.payload));
}
export function onMpvPointer(handler: (payload: MpvPointerEvent) => void): Promise<UnlistenFn> {
  return listen<MpvPointerEvent>('mpv://pointer', (e) => handler(e.payload));
}
export function onMpvVideoDblClick(handler: () => void): Promise<UnlistenFn> {
  return listen('mpv://video-dblclick', () => handler());
}
