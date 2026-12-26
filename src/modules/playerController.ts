/**
 * 播放器控制器：把 libmpv 主传输与多轨音频引擎的能力封装成与 React 无关的函数，
 * 供快捷键管理器、时间轴与工具栏调用同一套逻辑。
 */
import { api } from '../api';
import { audioEngine } from './audioEngine';
import { mediaTimeToProject, projectTimeToMedia } from './mediaTimeMap';
import type { EngineMediaElement } from './libmpvTransport';
import { playbackClock } from './playbackClock';

let video: EngineMediaElement | null = null;
let rafId: number | null = null;
let reverseActive = false;
let lastTick = 0;
let wasPlayingBeforeHold = false;
let reverseProjectSec = 0;
let lastReverseSeekAt = 0;

export function attachVideo(element: EngineMediaElement | null): void {
  stopHold();
  video = element;
  audioEngine.attachVideo(element);
}

/** 返回当前主传输门面（libmpv 门面，不再是 HTMLVideoElement）。 */
export function getVideo(): EngineMediaElement | null {
  return video;
}

export function getVideoProjectTime(): number {
  if (!video) return 0;
  return mediaTimeToProject(video.currentTime);
}

/** 获取最新非外推主时钟项目时间（用于快捷键步进锚点）。 */
export function getExactVideoProjectTime(): number {
  if (!video) return 0;
  return mediaTimeToProject(playbackClock.getBaseMediaTimeSec());
}

export function isReverseHold(): boolean {
  return reverseActive;
}

export async function togglePlay(): Promise<void> {
  if (!video) return;
  stopHold();
  await audioEngine.togglePlay();
}

export function seekTo(seconds: number): void {
  if (!video) return;
  audioEngine.seek(seconds);
}

export function seekBy(delta: number): void {
  if (!video) return;
  const dur = audioDurationProject();
  const raw = getExactVideoProjectTime() + delta;
  const target = dur > 0 ? Math.max(0, Math.min(dur - 0.02, raw)) : Math.max(0, raw);
  seekTo(target);
}

function audioDurationProject(): number {
  if (!video) return 0;
  const d = mediaTimeToProject(video.duration);
  return Number.isFinite(d) && d > 0 ? d : 0;
}

/** 长按 →：以指定倍速（默认 2x）向前播放（libmpv speed + 保调），松开后立即恢复正常速度。 */
export function startForwardHold(rate = 2): void {
  if (!video) return;
  wasPlayingBeforeHold = !video.paused;
  audioEngine.setHoldActive(true);
  video.playbackRate = rate;
  if (video.paused) {
    void video.play().catch(() => undefined);
  }
}

/**
 * 长按 ←：libmpv 下暂停输出并静音，前端按墙钟累加目标项目时间，
 * 每 110ms 节流一次发送 `absolute+exact` 精确 seek（避免 60Hz seek 洪泛冲击大 GOP HEVC），
 * 松开时立即 seek 到最终精确位置并恢复长按前状态。
 */
export function startReverseHold(rate = 2): void {
  if (!video || reverseActive) return;
  wasPlayingBeforeHold = !video.paused;
  reverseActive = true;
  audioEngine.setHoldActive(true);
  video.pause();
  audioEngine.setHoldMuted(true);
  lastTick = performance.now();
  lastReverseSeekAt = 0;
  reverseProjectSec = getExactVideoProjectTime();

  const step = (now: number) => {
    if (!video || !reverseActive) return;
    const delta = Math.max(0, (now - lastTick) / 1000);
    lastTick = now;
    reverseProjectSec = Math.max(0, reverseProjectSec - rate * delta);
    if (reverseProjectSec <= 0.001) {
      video.currentTime = projectTimeToMedia(0);
      stopHold();
      return;
    }
    if (now - lastReverseSeekAt >= 110) {
      lastReverseSeekAt = now;
      video.currentTime = projectTimeToMedia(reverseProjectSec);
    }
    rafId = requestAnimationFrame(step);
  };
  rafId = requestAnimationFrame(step);
}

/** 结束长按：恢复原速，并回到长按前的播放状态。 */
export function stopHold(): void {
  if (rafId !== null) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }
  if (!video) {
    reverseActive = false;
    return;
  }
  const finalReversePos = reverseProjectSec;
  video.playbackRate = 1;
  if (reverseActive) {
    reverseActive = false;
    // 松手补齐最终位置精确 seek
    video.currentTime = projectTimeToMedia(Math.max(0, finalReversePos));
  }
  audioEngine.setHoldActive(false);
  audioEngine.setHoldMuted(false);
  // 交给多轨引擎按当前 full/clip 模式恢复应有的静音与原声/背景状态
  audioEngine.refreshAudioState();
  if (wasPlayingBeforeHold && video.paused) {
    void video.play().catch((err) => void api.logEvent('WARN', `恢复播放失败: ${String(err)}`));
  }
  wasPlayingBeforeHold = false;
}
