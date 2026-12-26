/**
 * 多轨音频引擎：明确区分「全视频播放模式 full」与「片段跟读模式 clip」。
 *
 * 全视频播放模式 full（默认）：
 * - 按完整时间轴自由播放、暂停、定位（空格/播放键/方向键/时间轴拖动均不受片段或分离区间限制）；
 * - 只播放 <video> 未修改的原始混合音频（video.muted = false），背景/原始人声/录音 <audio> 全部暂停静音；
 * - 人声分离结果、学习片段或版本切换都不会劫持全视频播放。
 *
 * 片段跟读模式 clip：
 * - 点击学习片段对应的人声音轨进入，从 clip.startSec 开始播放，到 clip.endSec 自动暂停；
 * - <video> 始终 muted=true（绝不让内置原声与分离人声/录音同时发声造成重叠）；
 * - 背景声常驻播放；Original Voice 与选中的个人录音严格二选一（互斥）；
 * - 空格随时手动暂停/继续；退出片段立即恢复全视频模式、保留当前位置并恢复原始混合音频。
 *
 * 资源方案沿用阶段 3：流式 <audio> 播放本地 WAV（asset 协议），内存占用与视频时长无关；
 * 漂移 >150ms 直接 seek 对齐、35~150ms 速率微调、更小偏差原速，30ms 级增益平滑防爆音。
 */

import { api } from '../api';
import type { EngineMediaElement } from './libmpvTransport';
import { mediaTimeToProject, projectDurationFromMedia, projectTimeToMedia } from './mediaTimeMap';
import type { Track } from '../types';
import { computeDriftCorrection, stemLocalTime } from './separationModel';
import {
  applyRecordingCapturePlan,
  buildSoloAuditionSession,
  computePlayMixPlan,
  recordingLocalTime,
  type PlayMode,
  type PlayMixPlan,
  type ClipSession,
} from './playModeModel';

interface BaseEngineConfig {
  tracks: Track[];
  bgUrl: string | null;
  voiceUrl: string | null;
  rangeStart: number;
  rangeEnd: number;
  separatedReady: boolean;
}

interface TelemetryWindow {
  key: string;
  startWall: number;
  startVideoT: number;
  bgStartT: number;
  voiceStartT: number;
  recStartT: number;
}

function logInfo(msg: string): void {
  void api.logEvent('INFO', msg).catch(() => undefined);
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(v, lo), hi);
}

class MultiTrackAudioEngine {
  private video: EngineMediaElement | null = null;
  private masterMuteActual = true;
  private pendingTargetMasterMute = true;
  private unsubMuteKnown: (() => void) | null = null;
  private readonly bg: HTMLAudioElement;
  private readonly voice: HTMLAudioElement;
  private readonly rec: HTMLAudioElement;

  private mode: PlayMode = 'full';
  private clip: ClipSession | null = null;
  private tracks: Track[] = [];
  private bgUrl: string | null = null;
  private voiceUrl: string | null = null;
  private recUrl: string | null = null;
  private separatedReady = false;
  private rangeStart = 0;
  private rangeEnd = 0;
  private stopAtSec: number | null = null;
  private holdMuted = false;
  private holdActive = false;
  private captureRecording = false;
  private autoPausing = false;

  private rafId: number | null = null;
  private lastFramePush = 0;
  private telemetry: TelemetryWindow | null = null;
  private volumeTimers = new Map<HTMLAudioElement, number>();
  private volumeGen = new Map<HTMLAudioElement, number>();

  /** 由 VideoPlayer 设置：把播放头时间推给 store。 */
  public onFrameTime: ((sec: number) => void) | null = null;
  /** 引擎因播放头移出片段而自动切回全视频模式时通知 store 同步 UI。 */
  public onPlayModeAutoChanged: ((mode: PlayMode) => void) | null = null;

  constructor() {
    this.bg = this.createAudioElement('bg');
    this.voice = this.createAudioElement('voice');
    this.rec = this.createAudioElement('rec');
  }

  private createAudioElement(kind: 'bg' | 'voice' | 'rec'): HTMLAudioElement {
    const el = document.createElement('audio');
    el.preload = 'auto';
    el.addEventListener('error', () => {
      const code = el.error?.code ?? 0;
      // 仅当确实有 src 时才报错（空 src 切换不报警）
      if (el.getAttribute('src')) {
        logInfo(`audioengine stem 加载错误 kind=${kind} code=${code} src=${el.currentSrc.slice(-80)}`);
      }
    });
    return el;
  }

  getMode(): PlayMode {
    return this.mode;
  }

  attachVideo(video: EngineMediaElement | null): void {
    if (this.video === video) return;
    if (this.unsubMuteKnown) {
      this.unsubMuteKnown();
      this.unsubMuteKnown = null;
    }
    if (this.video) {
      this.video.removeEventListener('play', this.handleVideoPlay);
      this.video.removeEventListener('pause', this.handleVideoPause);
      this.video.removeEventListener('ended', this.handleVideoEnded);
      this.video.removeEventListener('seeked', this.handleVideoSeeked);
      this.video.removeEventListener('ratechange', this.handleVideoRateChange);
    }
    this.stopLoop();
    this.pauseAllAuxiliary();
    this.video = video;
    if (video) {
      this.masterMuteActual = video.muted;
      if (video.onMuteKnown) {
        this.unsubMuteKnown = video.onMuteKnown((m) => {
          const changed = m !== this.masterMuteActual;
          this.masterMuteActual = m;
          if (changed && this.video) {
            this.applyPlan(false);
            this.kickActiveMedia();
          }
        });
      }
      video.addEventListener('play', this.handleVideoPlay);
      video.addEventListener('pause', this.handleVideoPause);
      video.addEventListener('ended', this.handleVideoEnded);
      video.addEventListener('seeked', this.handleVideoSeeked);
      video.addEventListener('ratechange', this.handleVideoRateChange);
      this.applyPlan(true);
    }
  }

  /** 更新基础分离轨与轨道列表（不改变当前播放模式、不重置位置、不自动开始试听）。 */
  configureBase(cfg: BaseEngineConfig): void {
    this.tracks = cfg.tracks;
    this.rangeStart = cfg.rangeStart;
    this.rangeEnd = cfg.rangeEnd;
    this.separatedReady = cfg.separatedReady;
    if (cfg.bgUrl !== this.bgUrl) {
      this.bgUrl = cfg.bgUrl;
      this.swapSource(this.bg, cfg.bgUrl);
    }
    if (cfg.voiceUrl !== this.voiceUrl) {
      this.voiceUrl = cfg.voiceUrl;
      this.swapSource(this.voice, cfg.voiceUrl);
    }
    this.applyPlan(true);
  }

  /** 切换项目等场景：彻底停止所有辅助音轨并复位为全视频模式。 */
  resetToFull(): void {
    this.pauseAllAuxiliary();
    this.video?.pause();
    this.mode = 'full';
    this.clip = null;
    this.stopAtSec = null;
    this.applyPlan(true);
  }

  private swapSource(el: HTMLAudioElement, url: string | null): void {
    try {
      el.pause();
      if (url) {
        if (el.getAttribute('src') !== url) el.src = url;
      } else {
        el.removeAttribute('src');
      }
      el.load();
    } catch {
      // 忽略切换资源时的浏览器中断异常
    }
  }

  /**
   * 进入片段跟读（或切换人声来源/切换片段）的统一播放入口。
   * 点轨、点片段按钮、Ctrl+↑↓ 切换人声、录音启动均调用这里，保证同一套播放逻辑。
   */
  enterClip(session: ClipSession, recUrl: string | null, restartFromStart = true): void {
    const video = this.video;
    this.mode = 'clip';
    this.clip = { ...session };
    if (recUrl !== this.recUrl) {
      this.recUrl = recUrl;
      this.swapSource(this.rec, recUrl);
    }

    if (video) {
      const startAt =
        restartFromStart ||
        mediaTimeToProject(video.currentTime) < session.startSec - 0.05 ||
        mediaTimeToProject(video.currentTime) >= session.endSec - 0.05
          ? session.startSec
          : mediaTimeToProject(video.currentTime);
      if (Math.abs(mediaTimeToProject(video.currentTime) - startAt) > 0.01) {
        video.currentTime = projectTimeToMedia(startAt);
      }
      if (video.playbackRate < 0) video.playbackRate = 1;
    }

    this.stopAtSec = session.endSec;
    this.applyPlan(true);
    // 在跳转位置后重置遥测基线，避免把跳转前后的时间差算成负的播放推进量
    this.resetTelemetry();
    logInfo(
      `audioengine 进入片段跟读 clipId=${session.clipId} voiceSource=${session.voiceSource} start=${session.startSec.toFixed(3)} end=${session.endSec.toFixed(3)} restart=${restartFromStart}`,
    );

    if (video) {
      // 同步用户手势内启动，避免 WebView2 自动播放策略拒绝辅助 <audio>
      if (video.paused) {
        void video.play().catch((err) => logInfo(`audioengine video.play 被拒: ${String(err)}`));
      }
      this.kickActiveMedia();
      this.startLoop();
    }
  }

  /** 独立试听背景声或原人声分轨（区间内复用片段自动暂停机制，不播个人录音或视频内置声）。 */
  enterStemAudition(kind: 'background' | 'voice', startSec: number, endSec: number): void {
    const session = buildSoloAuditionSession(kind, startSec, endSec);
    this.enterClip(session, null, true);
  }

  /** 退出片段：立即恢复全视频模式、保留当前位置、恢复未修改原始混合音频。 */
  exitClip(): void {
    const video = this.video;
    const pos = video ? mediaTimeToProject(video.currentTime) : 0;
    this.mode = 'full';
    this.clip = null;
    this.stopAtSec = null;
    // 不调用 pause() 也不改变 video.currentTime —— 原样保留当前播放/暂停状态与位置
    this.applyPlan(true);
    this.resetTelemetry();
    logInfo(
      `audioengine 退出片段恢复全视频 position=${pos.toFixed(3)} playing=${video ? !video.paused : false} videoMuted=${video?.muted} bgPaused=${this.bg.paused} voicePaused=${this.voice.paused} recPaused=${this.rec.paused}`,
    );
  }

  async togglePlay(): Promise<void> {
    const video = this.video;
    if (!video) return;
    if (video.paused) {
      await this.playFromTransport();
    } else {
      this.pauseManual();
    }
  }

  pauseManual(): void {
    if (!this.video) return;
    this.video.pause();
    this.pauseAllAuxiliary();
    logInfo(`audioengine 手动暂停 mode=${this.mode} t=${mediaTimeToProject(this.video.currentTime).toFixed(3)}`);
    this.emitTelemetry('manual-pause');
  }

  async playFromTransport(): Promise<void> {
    const video = this.video;
    if (!video) return;

    if (this.mode === 'clip' && this.clip) {
      // 仍在片段内：到片段终点仍自动暂停；已到终点或越界则重新从片段起点播放
      if (
        mediaTimeToProject(video.currentTime) < this.clip.startSec - 0.05 ||
        mediaTimeToProject(video.currentTime) >= this.clip.endSec - 0.05
      ) {
        video.currentTime = projectTimeToMedia(this.clip.startSec);
      }
      this.stopAtSec = this.clip.endSec;
    } else {
      this.mode = 'full';
      this.clip = null;
      this.stopAtSec = null;
    }

    this.applyPlan(true);
    try {
      const p = video.play();
      this.kickActiveMedia();
      await p;
    } catch (err) {
      logInfo(`audioengine playFromTransport 失败: ${String(err)}`);
    }
  }

  seek(seconds: number): void {
    const video = this.video;
    if (!video) return;
    const dur = projectDurationFromMedia(video.duration, seconds);
    const target = clamp(seconds, 0, dur);
    video.currentTime = projectTimeToMedia(target);

    if (this.mode === 'clip' && this.clip) {
      if (target < this.clip.startSec - 0.05 || target > this.clip.endSec + 0.05) {
        logInfo(
          `audioengine 定位超出片段(t=${target.toFixed(2)})，自动切回全视频模式保留位置`,
        );
        this.mode = 'full';
        this.clip = null;
        this.stopAtSec = null;
        this.onPlayModeAutoChanged?.('full');
      } else {
        this.stopAtSec = this.clip.endSec;
      }
    }

    this.syncActiveMedia(true);
    this.applyPlan(true);
    if (!video.paused) {
      this.kickActiveMedia();
      this.startLoop();
    }
    this.resetTelemetry();
  }

  refreshAudioState(): void {
    this.applyPlan(true);
  }

  /** 仅更新片段/人声选择/录音 URL 与混音状态，不主动播放、不主动 seek（用于后台落盘回写同步）。 */
  updateClipSession(session: ClipSession, recUrl: string | null): void {
    this.clip = { ...session };
    if (recUrl !== this.recUrl) {
      this.recUrl = recUrl;
      this.swapSource(this.rec, recUrl);
    }
    if (this.mode === 'clip') {
      this.stopAtSec = session.endSec;
    }
    this.applyPlan(true);
  }

  /** 片段删除后释放个人录音 <audio> 资源引用（停止播放、清空 src 与内部 URL 缓存，避免占用已删片段文件句柄）。 */
  releaseRecordingSource(): void {
    this.deactivateAux(this.rec);
    this.recUrl = null;
    if (this.mode !== 'clip') {
      this.clip = null;
    }
    this.swapSource(this.rec, null);
    this.applyPlan(true);
  }

  /** 录音采集期间临时屏蔽原声 stem（保留背景与画面时序），防止把原片演员声音录入麦克风。 */
  setRecordingCapture(active: boolean): void {
    this.captureRecording = active;
    logInfo(`audioengine recording-capture=${active}`);
    this.applyPlan(true);
  }

  setHoldActive(active: boolean): void {
    this.holdActive = active;
  }

  setHoldMuted(muted: boolean): void {
    this.holdMuted = muted;
    if (this.video) {
      this.video.muted = muted || this.currentPlan().videoMuted;
    }
  }

  private currentPlan(): PlayMixPlan {
    const basePlan = computePlayMixPlan(
      {
        mode: this.mode,
        separatedReady: this.separatedReady,
        tracks: this.tracks,
        clip: this.clip,
        sepRangeStart: this.rangeStart,
        sepRangeEnd: this.rangeEnd,
      },
      this.video ? mediaTimeToProject(this.video.currentTime) : 0,
    );
    return applyRecordingCapturePlan(basePlan, this.captureRecording);
  }

  private applyPlan(enforceMediaState: boolean): void {
    const video = this.video;
    const plan: PlayMixPlan = this.currentPlan();
    this.stopAtSec = plan.mode === 'clip' ? plan.stopAtSec : null;

    this.pendingTargetMasterMute = this.holdMuted || plan.videoMuted;
    if (video) {
      // 在 libmpv 模式下，video.muted 映射为 libmpv 主进程的 mute 属性（经 facade 去重与 seq 保序）
      video.muted = this.pendingTargetMasterMute;
    }

    this.applyAux(this.bg, plan.bgActive, plan.bgVolume, (t) => stemLocalTime(t, this.rangeStart, this.stemDuration(this.bg)), enforceMediaState);
    this.applyAux(this.voice, plan.originalVoiceActive, plan.originalVoiceVolume, (t) => stemLocalTime(t, this.rangeStart, this.stemDuration(this.voice)), enforceMediaState);

    const clip = this.clip;
    this.applyAux(
      this.rec,
      plan.recordingActive && Boolean(clip),
      plan.recordingVolume,
      (t) => (clip ? recordingLocalTime(t, clip) : 0),
      enforceMediaState,
      clip ? (this.recDur(clip) || clip.endSec - clip.startSec + 1) : 0,
    );
  }

  private stemDuration(el: HTMLAudioElement): number {
    return Number.isFinite(el.duration) && el.duration > 0 ? el.duration : 0;
  }

  private recDur(clip: ClipSession): number {
    if (this.rec && Number.isFinite(this.rec.duration) && this.rec.duration > 0) {
      return this.rec.duration;
    }
    return clip.recordingDurationSec && clip.recordingDurationSec > 0 ? clip.recordingDurationSec : 0;
  }

  private applyAux(
    el: HTMLAudioElement,
    active: boolean,
    targetVolume: number,
    localTimeFn: (timelineSec: number) => number,
    enforceMediaState: boolean,
    maxLocalDuration = 0,
  ): void {
    const video = this.video;
    if (!active || !video) {
      this.deactivateAux(el);
      return;
    }

    const rate = video.playbackRate || 1;
    if (rate < 0 || this.holdMuted) {
      el.pause();
      return;
    }

    const localRaw = localTimeFn(mediaTimeToProject(video.currentTime));
    if (localRaw < -0.06 || (maxLocalDuration > 0 && localRaw >= maxLocalDuration - 0.02)) {
      // 尚未到该录音起点（负延迟校准偏移）或录音文件已播完：暂停本元素，绝不错位循环播放
      if (!el.paused) el.pause();
      this.setVolumeSmooth(el, 0);
      return;
    }

    el.playbackRate = rate;
    // 防双声闸门：目标要求 libmpv 静音但后端尚未确认时，stem 立即保持 0 音量（不做淡入）但照常漂移对齐
    const holdZeroForMasterMute = this.pendingTargetMasterMute && !this.masterMuteActual;
    if (holdZeroForMasterMute) {
      this.forceZeroVolumeNow(el);
    } else {
      this.setVolumeSmooth(el, targetVolume);
    }

    if (enforceMediaState || !video.paused) {
      const expected = Math.max(0, localRaw);
      const d = computeDriftCorrection(el.currentTime, expected);
      try {
        if (d.action === 'seek') {
          el.currentTime = d.targetTime;
          el.playbackRate = rate;
        } else if (d.action === 'rate' && !video.paused) {
          el.playbackRate = clamp(rate * d.rate, 0.5, 2.5);
        }
      } catch {
        // 元数据未就绪时下个 tick 再对齐
      }

      if (video.paused) {
        el.pause();
      } else if (el.paused) {
        el.play().catch((err) => logInfo(`audioengine aux.play 被拒: ${String(err)}`));
      }
    }
  }

  private forceZeroVolumeNow(el: HTMLAudioElement): void {
    this.bumpGen(el);
    const prevTimer = this.volumeTimers.get(el);
    if (prevTimer !== undefined) {
      window.clearTimeout(prevTimer);
      this.volumeTimers.delete(el);
    }
    if (el.volume !== 0) el.volume = 0;
  }

  /** 供 E2E 与音频会话峰值交叉验证读取真实混音状态（不通过 DOM 猜测）。 */
  getDiagnostics(): Record<string, unknown> {
    const plan = this.currentPlan();
    return {
      mode: this.mode,
      masterMuteActual: this.masterMuteActual,
      masterMuteTarget: this.pendingTargetMasterMute,
      planVideoMuted: plan.videoMuted,
      holdMuted: this.holdMuted,
      captureRecording: this.captureRecording,
      bgPaused: this.bg.paused,
      bgVolume: this.bg.volume,
      bgCurrentTime: this.bg.currentTime,
      voicePaused: this.voice.paused,
      voiceVolume: this.voice.volume,
      voiceCurrentTime: this.voice.currentTime,
      recPaused: this.rec.paused,
      recVolume: this.rec.volume,
      recCurrentTime: this.rec.currentTime,
      stopAtSec: this.stopAtSec,
    };
  }

  private deactivateAux(el: HTMLAudioElement): void {
    // 立即静音并暂停：保证原声与替代人声切换时不存在同时发声窗口
    this.bumpGen(el);
    const timer = this.volumeTimers.get(el);
    if (timer !== undefined) window.clearTimeout(timer);
    this.volumeTimers.delete(el);
    el.volume = 0;
    if (!el.paused) el.pause();
    if (Math.abs(el.playbackRate - 1) > 0.001) el.playbackRate = 1;
  }

  private bumpGen(el: HTMLAudioElement): number {
    const g = (this.volumeGen.get(el) ?? 0) + 1;
    this.volumeGen.set(el, g);
    return g;
  }

  private setVolumeSmooth(el: HTMLAudioElement, target: number): void {
    const clamped = clamp(target, 0, 1);
    const prevTimer = this.volumeTimers.get(el);
    if (prevTimer !== undefined) {
      window.clearTimeout(prevTimer);
      this.volumeTimers.delete(el);
    }
    if (Math.abs(el.volume - clamped) < 0.005) {
      if (el.volume !== clamped) {
        const g = this.bumpGen(el);
        el.volume = clamped;
        void g;
      }
      return;
    }
    const gen = this.bumpGen(el);
    if (el.volume === 0 && clamped > 0) {
      // 淡入：0 -> 0.45x -> 1.0x，共约 40ms，避免突兀爆音
      el.volume = clamped * 0.45;
      const id = window.setTimeout(() => {
        if (this.volumeGen.get(el) === gen) {
          el.volume = clamped;
        }
        this.volumeTimers.delete(el);
      }, 40);
      this.volumeTimers.set(el, id);
    } else {
      el.volume = clamped;
    }
  }

  private pauseAllAuxiliary(): void {
    this.deactivateAux(this.bg);
    this.deactivateAux(this.voice);
    this.deactivateAux(this.rec);
  }

  private kickActiveMedia(): void {
    if (!this.video || this.video.paused) return;
    const plan = this.currentPlan();
    const pairs: Array<[HTMLAudioElement, boolean, number]> = [
      [this.bg, plan.bgActive, plan.bgVolume],
      [this.voice, plan.originalVoiceActive, plan.originalVoiceVolume],
      [this.rec, plan.recordingActive, plan.recordingVolume],
    ];
    const holdZero = this.pendingTargetMasterMute && !this.masterMuteActual;
    for (const [el, active, vol] of pairs) {
      if (!active || el.getAttribute('src') == null) continue;
      if (holdZero) {
        this.forceZeroVolumeNow(el);
        if (el.paused) el.play().catch(() => undefined);
        continue;
      }
      this.setVolumeSmooth(el, vol);
      if (el.paused) el.play().catch(() => undefined);
    }
  }

  private syncActiveMedia(forceSeek: boolean): void {
    if (!this.video) return;
    const plan = this.currentPlan();
    const entries: Array<[HTMLAudioElement, boolean, number]> = [
      [this.bg, plan.bgActive, stemLocalTime(mediaTimeToProject(this.video.currentTime), this.rangeStart, this.stemDuration(this.bg))],
      [this.voice, plan.originalVoiceActive, stemLocalTime(mediaTimeToProject(this.video.currentTime), this.rangeStart, this.stemDuration(this.voice))],
      [
        this.rec,
        plan.recordingActive,
        this.clip ? recordingLocalTime(mediaTimeToProject(this.video.currentTime), this.clip) : 0,
      ],
    ];
    for (const [el, active, local] of entries) {
      if (!active) continue;
      const target = Math.max(0, local);
      if (forceSeek || Math.abs(el.currentTime - target) > 0.15) {
        try {
          el.currentTime = target;
        } catch {
          // 元数据未就绪
        }
      }
    }
  }

  // ---- <video> 原生事件联动 ----

  private handleVideoPlay = (): void => {
    if (!this.video) return;
    this.autoPausing = false;
    this.applyPlan(true);
    this.kickActiveMedia();
    this.startLoop();
    logInfo(
      `audioengine play mode=${this.mode} t=${mediaTimeToProject(this.video.currentTime).toFixed(2)} videoMuted=${this.video.muted}`,
    );
  };

  private handleVideoPause = (): void => {
    this.pauseAllAuxiliary();
    this.stopLoop();
    if (this.video) {
      if (this.onFrameTime) this.onFrameTime(mediaTimeToProject(this.video.currentTime));
      if (!this.autoPausing) {
        logInfo(`audioengine pause（非终点自动） mode=${this.mode} t=${mediaTimeToProject(this.video.currentTime).toFixed(3)}`);
      }
    }
    this.emitTelemetry(this.autoPausing ? 'clip-end-autopause' : 'pause');
    this.autoPausing = false;
  };

  private handleVideoEnded = (): void => {
    this.pauseAllAuxiliary();
    this.stopLoop();
    this.emitTelemetry('video-ended');
  };

  private handleVideoSeeked = (): void => {
    if (!this.video || this.holdActive) return;
    // 直接外部修改 currentTime 时（如长按快退）也保证片段外回全视频逻辑一致
    const t = mediaTimeToProject(this.video.currentTime);
    if (this.mode === 'clip' && this.clip && (t < this.clip.startSec - 0.1 || t > this.clip.endSec + 0.1)) {
      this.mode = 'full';
      this.clip = null;
      this.stopAtSec = null;
      this.onPlayModeAutoChanged?.('full');
    }
    this.syncActiveMedia(true);
    this.applyPlan(true);
    this.resetTelemetry();
  };

  private handleVideoRateChange = (): void => {
    if (!this.video || this.holdActive) return;
    const rate = this.video.playbackRate || 1;
    for (const el of [this.bg, this.voice, this.rec]) {
      if (!el.paused) el.playbackRate = Math.max(0.5, rate);
    }
    this.applyPlan(true);
  };

  // ---- rAF 循环 ----

  private startLoop(): void {
    if (this.rafId !== null) return;
    const step = () => {
      this.rafId = null;
      if (!this.video || this.video.paused) {
        this.stopLoop();
        return;
      }
      this.tick();
      this.rafId = window.requestAnimationFrame(step);
    };
    this.rafId = window.requestAnimationFrame(step);
  }

  private stopLoop(): void {
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
  }

  private resetTelemetry(): void {
    if (!this.video) return;
    this.telemetry = {
      key: `${this.mode}|${this.clip?.clipId ?? '-'}|${this.clip?.voiceSource ?? '-'}`,
      startWall: performance.now(),
      startVideoT: mediaTimeToProject(this.video.currentTime),
      bgStartT: this.bg.currentTime,
      voiceStartT: this.voice.currentTime,
      recStartT: this.rec.currentTime,
    };
  }

  private emitTelemetry(reason: string): void {
    const video = this.video;
    if (!video) return;
    if (!this.telemetry) this.resetTelemetry();
    const s = this.telemetry!;
    if (mediaTimeToProject(video.currentTime) < s.startVideoT - 0.1) {
      // 外部 seek 跨越了当前统计窗口：直接重设基线，不输出误导性的负增量
      this.resetTelemetry();
      return;
    }
    const elapsedMs = performance.now() - s.startWall;
    if (elapsedMs < 120 && reason !== 'clip-end-autopause') return;
    logInfo(
      `audioengine 播放遥测 reason=${reason} mode=${this.mode} clipId=${this.clip?.clipId ?? '-'} voiceSource=${this.clip?.voiceSource ?? '-'} t=${mediaTimeToProject(video.currentTime).toFixed(3)} videoMuted=${video.muted} videoAdv=${(mediaTimeToProject(video.currentTime) - s.startVideoT).toFixed(2)} bgPaused=${this.bg.paused} bgVol=${this.bg.volume.toFixed(3)} bgAdv=${(this.bg.currentTime - s.bgStartT).toFixed(2)} voicePaused=${this.voice.paused} voiceVol=${this.voice.volume.toFixed(3)} voiceAdv=${(this.voice.currentTime - s.voiceStartT).toFixed(2)} recPaused=${this.rec.paused} recVol=${this.rec.volume.toFixed(3)} recAdv=${(this.rec.currentTime - s.recStartT).toFixed(2)}`,
    );
    this.resetTelemetry();
  }

  private tick(): void {
    const video = this.video;
    if (!video) return;

    const vt = mediaTimeToProject(video.currentTime);
    const now = performance.now();
    if (this.onFrameTime && now - this.lastFramePush >= 50) {
      this.lastFramePush = now;
      this.onFrameTime(vt);
    }

    // 片段终点自动暂停（仅 clip 模式有 stopAtSec，full 模式恒为 null）
    if (this.stopAtSec !== null && vt >= this.stopAtSec - 0.025) {
      this.emitTelemetry('clip-end-before-pause');
      this.autoPausing = true;
      logInfo(
        `audioengine 到达片段终点自动暂停 mode=clip clipId=${this.clip?.clipId ?? '-'} t=${vt.toFixed(3)} endSec=${this.stopAtSec.toFixed(3)}`,
      );
      video.pause();
      this.pauseAllAuxiliary();
      return;
    }

    this.applyPlan(false);

    if (!this.telemetry) this.resetTelemetry();
    else if (now - this.telemetry.startWall >= 2500) {
      this.emitTelemetry('interval-2.5s');
    }
  }
}

export const audioEngine = new MultiTrackAudioEngine();
