/**
 * 统一主时钟（唯一来源：libmpv `time-pos`）。
 *
 * 规则（来自音频/字幕子代理实测设计）：
 * - 后端周期基准（~20Hz `mpv://clock`）+ 离散状态即时基准（`mpv://state`）；
 * - 非暂停且非 seeking 且未 ended 时按 `performance.now()` 做本地短时外推，外推最多 200ms；
 * - 暂停 / seeking（libmpv 此时 `time-pos` 为乐观目标值）/ ended 时绝不外推，直接返回基准值；
 * - generation 小于当前已知 generation 的事件一律丢弃（防跨项目旧时钟串入）。
 */
import type { MpvClockPayload, MpvStateSnapshot } from './libmpvClient';

export interface ClockSnapshot {
  mediaBaseSec: number;
  receivedWallMs: number;
  durationSec: number;
  paused: boolean;
  seeking: boolean;
  ended: boolean;
  speed: number;
  mute: boolean;
  aid: string;
  generation: number;
  loaded: boolean;
  lastSource: string;
}

class PlaybackClock {
  private baseMediaSec = 0;
  private receivedWallMs = 0;
  private durationMediaSec = 0;
  private paused = true;
  private seeking = false;
  private ended = false;
  private speed = 1;
  private mute = false;
  private aid = 'auto';
  private generation = 0;
  private loaded = false;
  private lastSource = 'none';
  private lastSmoothMediaSec = 0;

  getGeneration(): number {
    return this.generation;
  }

  syncGenerationFromBackend(gen: number): void {
    if (Number.isFinite(gen) && gen > this.generation) {
      this.generation = gen;
    }
  }

  applyClock(p: MpvClockPayload): void {
    if (!Number.isFinite(p.timePos)) return;
    if (p.generation < this.generation) return;
    if (p.generation > this.generation) {
      this.generation = p.generation;
    }
    this.baseMediaSec = p.timePos;
    this.receivedWallMs = performance.now();
    if (p.duration > 0) this.durationMediaSec = p.duration;
    this.paused = Boolean(p.paused);
    this.seeking = Boolean(p.seeking);
    if (p.speed > 0) this.speed = p.speed;
    this.lastSource = p.source || 'libmpv.time-pos';
    if (this.paused || this.seeking) {
      this.lastSmoothMediaSec = this.baseMediaSec;
    }
  }

  applyState(s: MpvStateSnapshot): void {
    if (!Number.isFinite(s.timePos)) return;
    if (s.generation < this.generation) return;
    if (s.generation > this.generation) {
      this.generation = s.generation;
    }
    this.baseMediaSec = s.timePos;
    this.receivedWallMs = performance.now();
    if (s.duration > 0) this.durationMediaSec = s.duration;
    this.paused = Boolean(s.paused);
    this.seeking = Boolean(s.seeking);
    if (s.speed > 0) this.speed = s.speed;
    this.mute = Boolean(s.mute);
    this.aid = s.aid || this.aid;
    if (s.event === 'file_loaded' || s.event === 'loaded_command_done') {
      this.loaded = true;
      this.ended = false;
    } else if (s.event === 'eof') {
      this.ended = true;
      this.paused = true;
    } else if (s.event === 'stopped') {
      this.loaded = false;
      this.ended = false;
      this.paused = true;
      this.baseMediaSec = 0;
      this.durationMediaSec = 0;
    }
    if (!s.paused && s.event !== 'seek_cmd' && s.event !== 'seek_rel_cmd') {
      this.ended = false;
    }
    this.lastSource = 'libmpv.time-pos';
    if (this.paused || this.seeking || s.event.startsWith('seek')) {
      this.lastSmoothMediaSec = this.baseMediaSec;
    }
  }

  setLocalSeekMedia(mediaSec: number): void {
    if (!Number.isFinite(mediaSec)) return;
    this.baseMediaSec = Math.max(0, mediaSec);
    this.lastSmoothMediaSec = this.baseMediaSec;
    this.receivedWallMs = performance.now();
    this.seeking = true;
    this.ended = false;
  }

  setLocalPaused(paused: boolean): void {
    this.paused = paused;
    this.receivedWallMs = performance.now();
    if (!paused) this.ended = false;
  }

  setLocalMute(mute: boolean): void {
    this.mute = mute;
  }

  setLocalSpeed(speed: number): void {
    if (Number.isFinite(speed) && speed > 0) {
      this.speed = speed;
      this.receivedWallMs = performance.now();
    }
  }

  /** 当前平滑媒体时间（供多轨引擎 stem 对齐与门面 `currentTime` 读取；媒体容器时间轴）。 */
  getSmoothMediaTimeSec(): number {
    if (this.paused || this.seeking || this.ended || !this.loaded) {
      return this.baseMediaSec;
    }
    const dt = Math.max(0, (performance.now() - this.receivedWallMs) / 1000);
    const extrap = this.baseMediaSec + dt * this.speed;
    const capped = Math.min(extrap, this.baseMediaSec + 0.2 * this.speed);
    // 单调保护：非 seek 播放期间绝不因单样本微小抖动让播放头倒退
    const out = Math.max(capped, this.lastSmoothMediaSec - 0.001);
    this.lastSmoothMediaSec = out;
    return out;
  }

  /** 最新基准媒体时间（不外推，用于按键计算 seek 起点或精确落点）。 */
  getBaseMediaTimeSec(): number {
    return this.baseMediaSec;
  }

  getDurationMediaSec(): number {
    return this.durationMediaSec;
  }

  isPaused(): boolean {
    return this.paused;
  }

  isSeeking(): boolean {
    return this.seeking;
  }

  isEnded(): boolean {
    return this.ended;
  }

  isLoaded(): boolean {
    return this.loaded;
  }

  isMuted(): boolean {
    return this.mute;
  }

  getSpeed(): number {
    return this.speed;
  }

  getAid(): string {
    return this.aid;
  }

  getLastSource(): string {
    return this.lastSource;
  }

  getSnapshot(): ClockSnapshot {
    return {
      mediaBaseSec: this.baseMediaSec,
      receivedWallMs: this.receivedWallMs,
      durationSec: this.durationMediaSec,
      paused: this.paused,
      seeking: this.seeking,
      ended: this.ended,
      speed: this.speed,
      mute: this.mute,
      aid: this.aid,
      generation: this.generation,
      loaded: this.loaded,
      lastSource: this.lastSource,
    };
  }

  reset(): void {
    this.baseMediaSec = 0;
    this.lastSmoothMediaSec = 0;
    this.durationMediaSec = 0;
    this.paused = true;
    this.seeking = false;
    this.ended = false;
    this.loaded = false;
  }
}

export const playbackClock = new PlaybackClock();
