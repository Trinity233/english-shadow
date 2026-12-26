/**
 * libmpv 传输层与单例会话管理：
 * - 通过 `LibMpvMediaFacade` 为 `MultiTrackAudioEngine` 提供与 HTMLVideoElement 结构兼容的最小接口
 *   （currentTime / muted / playbackRate / paused / play() / pause() 及媒体事件），
 *   底层全部读写 libmpv，彻底替换 HTML5 `<video>` 主链路；
 * - `mpv_audio_route` 携带全局单调递增 `routeSeq` 与 `generation`，由 Rust 端丢弃过期命令防止异步乱序。
 */
import { api } from '../api';
import { mediaTimeToProject } from './mediaTimeMap';
import {
  mpvClient,
  onMpvClock,
  onMpvPointer,
  onMpvState,
  onMpvVideoDblClick,
  type MpvInitInfo,
  type MpvStateSnapshot,
  type MpvPointerEvent,
} from './libmpvClient';
import { playbackClock } from './playbackClock';

export interface EngineMediaElement {
  currentTime: number;
  readonly duration: number;
  readonly paused: boolean;
  readonly ended: boolean;
  muted: boolean;
  playbackRate: number;
  play(): Promise<void>;
  pause(): void;
  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void;
  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void;
  onMuteKnown?(cb: (mute: boolean) => void): () => void;
}

type Listener = EventListenerOrEventListenerObject;

class LibMpvMediaFacade implements EngineMediaElement {
  private listeners = new Map<string, Set<Listener>>();
  private lastEmittedPaused = true;
  private lastKnownMute = false;
  private lastRequestedMute: boolean | null = null;
  private lastRequestGen = -1;
  private lastSpeed = 1;
  public routeSeq = 1;

  get currentTime(): number {
    return playbackClock.getSmoothMediaTimeSec();
  }

  set currentTime(v: number) {
    if (!Number.isFinite(v)) return;
    const target = Math.max(0, v);
    playbackClock.setLocalSeekMedia(target);
    void mpvClient.seek(target, true).catch((err) => {
      void api.logEvent('WARN', `libmpv seek 失败 target=${target.toFixed(3)}: ${String(err)}`);
    });
  }

  get duration(): number {
    return playbackClock.getDurationMediaSec();
  }

  get paused(): boolean {
    return playbackClock.isPaused();
  }

  get ended(): boolean {
    return playbackClock.isEnded();
  }

  get muted(): boolean {
    return playbackClock.isMuted();
  }

  set muted(m: boolean) {
    this.requestMute(m);
  }

  /** 返回后端确认 Promise；调用方可用它在确认 libmpv 已静音后再放开 stem 音量。 */
  onMuteKnown(cb: (mute: boolean) => void): () => void {
    muteListeners.add(cb);
    return () => muteListeners.delete(cb);
  }

  private notifyMuteKnown(m: boolean): void {
    if (m === this.lastKnownMute) return;
    this.lastKnownMute = m;
    for (const fn of muteListeners) fn(m);
  }

  handleLoadCompleted(snap: MpvStateSnapshot): void {
    this.lastRequestedMute = Boolean(snap.mute);
    this.lastRequestGen = playbackClock.getGeneration();
    this.lastKnownMute = Boolean(snap.mute);
    for (const fn of muteListeners) fn(Boolean(snap.mute));
  }

  requestMute(m: boolean, speed?: number | null): Promise<boolean> {
    const generation = playbackClock.getGeneration();
    if (this.lastRequestedMute === m && this.lastRequestGen === generation) {
      return Promise.resolve(true);
    }
    this.lastRequestedMute = m;
    this.lastRequestGen = generation;
    const seq = this.routeSeq++;
    return mpvClient
      .audioRoute({ generation, seq, mute: m, speed: speed ?? null })
      .then((applied) => {
        if (applied) {
          this.notifyMuteKnown(m);
        }
        return applied;
      })
      .catch((err) => {
        void api.logEvent('WARN', `libmpv audioRoute 失败 mute=${m} seq=${seq}: ${String(err)}`);
        return false;
      });
  }

  get playbackRate(): number {
    return playbackClock.getSpeed();
  }

  set playbackRate(rate: number) {
    if (!Number.isFinite(rate) || rate <= 0) return;
    playbackClock.setLocalSpeed(rate);
    void mpvClient.setSpeed(rate).catch(() => undefined);
    this.emit('ratechange');
  }

  play(): Promise<void> {
    playbackClock.setLocalPaused(false);
    if (this.lastEmittedPaused) {
      this.lastEmittedPaused = false;
      this.emit('play');
    }
    return mpvClient.play().catch((err) => {
      void api.logEvent('WARN', `libmpv play 失败: ${String(err)}`);
    });
  }

  pause(): void {
    playbackClock.setLocalPaused(true);
    if (!this.lastEmittedPaused) {
      this.lastEmittedPaused = true;
      this.emit('pause');
    }
    void mpvClient.pause().catch((err) => {
      void api.logEvent('WARN', `libmpv pause 失败: ${String(err)}`);
    });
  }

  addEventListener(type: string, listener: Listener): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }

  emit(type: string): void {
    const set = this.listeners.get(type);
    if (!set || set.size === 0) return;
    const ev = { type, target: this } as unknown as Event;
    for (const l of Array.from(set)) {
      try {
        if (typeof l === 'function') l(ev);
        else l.handleEvent(ev);
      } catch (err) {
        void api.logEvent('WARN', `libmpv facade listener 异常 ${type}: ${String(err)}`);
      }
    }
  }

  handleBackendState(s: MpvStateSnapshot): void {
    // 同步外部状态（如 mpv keep-open 到尾自动暂停、其他命令引起的暂停变化）
    if (s.event === 'eof') {
      playbackClock.setLocalPaused(true);
      if (!this.lastEmittedPaused) {
        this.lastEmittedPaused = true;
        this.emit('pause');
      }
      this.emit('ended');
    } else if (s.paused !== this.lastEmittedPaused) {
      // 忽略 loadFile 过程中的内部 pause 状态跳变（loaded_command_done 之前不主动触发 stems 启动）
      if (s.event !== 'file_loaded' && s.event !== 'loaded_command_done' && s.event !== 'seek_cmd') {
        this.lastEmittedPaused = s.paused;
        this.emit(s.paused ? 'pause' : 'play');
      } else if (s.event === 'loaded_command_done') {
        this.lastEmittedPaused = s.paused;
      }
    }
    this.notifyMuteKnown(Boolean(s.mute));
    if (Math.abs(s.speed - this.lastSpeed) > 0.001) {
      this.lastSpeed = s.speed;
      this.emit('ratechange');
    }
    if (s.event === 'playback_restart') {
      this.emit('seeked');
    }
    if (s.event === 'load_error' || (s.event === 'end_file' && s.endFileError)) {
      for (const fn of loadErrorListeners) fn(s.lastError || `libmpv 解码失败 (endFileError=${s.endFileError})`);
    }
  }
}

const muteListeners = new Set<(mute: boolean) => void>();
const loadErrorListeners = new Set<(msg: string) => void>();

class LibMpvSession {
  public readonly facade = new LibMpvMediaFacade();
  private initPromise: Promise<MpvInitInfo> | null = null;
  private listenersReady = false;
  private clockSubs = new Set<() => void>();
  private stateSubs = new Set<(s: MpvStateSnapshot) => void>();
  private pointerSubs = new Set<(p: MpvPointerEvent) => void>();
  private dblClickHandler: (() => void) | null = null;
  public lastInitInfo: MpvInitInfo | null = null;
  public lastLoadedPath = '';
  public lastLoadError: string | null = null;

  setDblClickHandler(fn: (() => void) | null): void {
    this.dblClickHandler = fn;
  }

  onState(fn: (s: MpvStateSnapshot) => void): () => void {
    this.stateSubs.add(fn);
    return () => this.stateSubs.delete(fn);
  }

  onClockTick(fn: () => void): () => void {
    this.clockSubs.add(fn);
    return () => this.clockSubs.delete(fn);
  }

  onPointer(fn: (p: MpvPointerEvent) => void): () => void {
    this.pointerSubs.add(fn);
    return () => this.pointerSubs.delete(fn);
  }

  onMuteState(fn: (mute: boolean) => void): () => void {
    muteListeners.add(fn);
    return () => muteListeners.delete(fn);
  }

  onLoadError(fn: (msg: string) => void): () => void {
    loadErrorListeners.add(fn);
    return () => loadErrorListeners.delete(fn);
  }

  requestMute(m: boolean, speed?: number | null): Promise<boolean> {
    return this.facade.requestMute(m, speed);
  }

  private ensureSubscriptions(): void {
    if (this.listenersReady) return;
    this.listenersReady = true;
    void onMpvClock((p) => {
      playbackClock.applyClock(p);
      for (const fn of this.clockSubs) {
        try { fn(); } catch { /* ignore */ }
      }
    });
    void onMpvState((s) => {
      playbackClock.applyState(s);
      this.facade.handleBackendState(s);
      for (const fn of this.stateSubs) {
        try { fn(s); } catch { /* ignore */ }
      }
    });
    void onMpvPointer((p) => {
      for (const fn of this.pointerSubs) {
        try { fn(p); } catch { /* ignore */ }
      }
    });
    void onMpvVideoDblClick(() => {
      this.dblClickHandler?.();
    });
  }

  ensureInitialized(): Promise<MpvInitInfo> {
    if (this.lastInitInfo) return Promise.resolve(this.lastInitInfo);
    if (!this.initPromise) {
      this.initPromise = mpvClient
        .init()
        .then((info) => {
          this.lastInitInfo = info;
          this.ensureSubscriptions();
          void api.logEvent('INFO', `libmpv init ok version=${info.mpvVersion} dll=${info.dllPath} childHwnd=${info.childHwnd}`);
          return info;
        })
        .catch((err) => {
          this.initPromise = null;
          throw err;
        });
    }
    return this.initPromise;
  }

  async openFile(args: {
    nativePath: string;
    startMediaSec: number;
    preferredStreamIndex: number | null;
    autoplay: boolean;
    initialMute: boolean;
    audioChannels?: string | null;
  }): Promise<MpvStateSnapshot> {
    await this.ensureInitialized();
    playbackClock.reset();
    // reset 保留已知 generation 让后端新 generation 被接纳
    const snap = await mpvClient.loadFile({
      generation: playbackClock.getGeneration(),
      nativePath: args.nativePath,
      startSec: args.startMediaSec,
      preferredStreamIndex: args.preferredStreamIndex,
      autoplay: args.autoplay,
      initialMute: args.initialMute,
      audioChannels: args.audioChannels ?? null,
    });
    playbackClock.applyState(snap);
    this.facade.handleBackendState(snap);
    this.lastLoadedPath = args.nativePath;
    this.lastLoadError = null;
    this.facade.handleLoadCompleted(snap);
    return snap;
  }

  async stopAndRelease(): Promise<void> {
    if (!this.lastInitInfo) {
      playbackClock.reset();
      return;
    }
    try {
      await mpvClient.stop();
    } catch (err) {
      void api.logEvent('WARN', `mpv_stop 失败: ${String(err)}`);
    }
    playbackClock.reset();
    this.lastLoadedPath = '';
  }
}

export const libmpvSession = new LibMpvSession();

// 诊断接口：E2E 与用户排障直接读取 libmpv 真实状态与项目时间换算
if (typeof window !== 'undefined') {
  const w = window as unknown as Record<string, unknown>;
  w.__esLibmpvExtraDiag = null as null | (() => Record<string, unknown>);
  w.__esLibmpvDiagnostics = () => {
    const mediaTime = libmpvSession.facade.currentTime;
    return {
      initialized: Boolean(libmpvSession.lastInitInfo),
      initInfo: libmpvSession.lastInitInfo,
      lastLoadedPath: libmpvSession.lastLoadedPath,
      lastLoadError: libmpvSession.lastLoadError,
      clock: playbackClock.getSnapshot(),
      mediaTimePos: mediaTime,
      projectTime: mediaTimeToProject(mediaTime),
      storeCurrentTime: null as number | null,
      domVideoCount: document.querySelectorAll('video').length,
      domMainVideoPresent: Boolean(document.getElementById('es-video-main')),
      extra: typeof w.__esLibmpvExtraDiag === 'function' ? (w.__esLibmpvExtraDiag as () => Record<string, unknown>)() : null,
    };
  };
}
