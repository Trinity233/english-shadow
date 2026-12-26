/**
 * 原视频（项目时间轴）与 HTMLMediaElement（原生或兼容代理）之间的时间映射。
 *
 * 设计原则：
 * 1. English Shadow 内部所有状态（store.currentTime、字幕、片段起止、音频引擎 stem 偏移、导出区间）
 *    统一使用「项目时间」（即原视频时间基准）；
 * 2. 只有与 HTMLVideoElement.currentTime / duration 直接交互的边界做双向换算；
 * 3. 原生播放采用恒等映射（保持既有行为零变化）；代理播放以代理 loadedmetadata 时的初始
 *    播放位置为锚点（对应项目时间 0），使用纯平移 scale=1（绝不用时长比例缩放吸收固定偏移，
 *    避免整片速率漂移），末端显示时间由项目总时长夹紧。
 */

export interface PlaybackTimeMap {
  mode: 'identity' | 'affine';
  /** 媒体元素 currentTime 锚点（loadedmetadata 时记录的真实初始值）。 */
  anchorMediaSec: number;
  /** 对应的项目时间锚点（代理首帧对应项目起点 0）。 */
  anchorProjectSec: number;
  /** 项目时间增量 / 媒体元素时间增量（原生=1）。 */
  scale: number;
}

export const IDENTITY_TIME_MAP: PlaybackTimeMap = {
  mode: 'identity',
  anchorMediaSec: 0,
  anchorProjectSec: 0,
  scale: 1,
};

export function mediaTimeToProjectWithMap(map: PlaybackTimeMap, mediaTime: number): number {
  if (!Number.isFinite(mediaTime)) return 0;
  const scale = map.scale > 1e-9 && Number.isFinite(map.scale) ? map.scale : 1;
  return (mediaTime - map.anchorMediaSec) * scale + map.anchorProjectSec;
}

export function projectTimeToMediaWithMap(map: PlaybackTimeMap, projectTime: number): number {
  if (!Number.isFinite(projectTime)) return 0;
  const scale = map.scale > 1e-9 && Number.isFinite(map.scale) ? map.scale : 1;
  return (projectTime - map.anchorProjectSec) / scale + map.anchorMediaSec;
}

export function buildProxyTimeMap(
  _projectDurationSec: number,
  mediaInitialCurrentTime: number,
  _mediaDurationSec: number,
): PlaybackTimeMap {
  const initM = Number.isFinite(mediaInitialCurrentTime) ? Math.max(0, mediaInitialCurrentTime) : 0;
  // 纯平移（scale 恒为 1）：固定时间戳偏移绝不能用比例缩放吸收，否则会造成整片速率漂移；
  // 锚点取代理 loadedmetadata 的真实初始 currentTime（对应项目时间 0），保证逐点 p = m - initM。
  return {
    mode: 'affine',
    anchorMediaSec: initM,
    anchorProjectSec: 0,
    scale: 1,
  };
}

export interface ActivePlaybackTimeContext {
  /** 用于校验事件归属的唯一标识（例如 projectId:mode:revision）。 */
  token: string;
  sourceMode: 'none' | 'native' | 'proxy';
  timeMap: PlaybackTimeMap;
  /** 项目时间轴总时长（代理模式下不采用代理容器可能含填充帧的原始 duration）。 */
  projectDurationSec: number;
}

let activeContext: ActivePlaybackTimeContext = {
  token: 'initial',
  sourceMode: 'none',
  timeMap: IDENTITY_TIME_MAP,
  projectDurationSec: 0,
};

export function setActivePlaybackTimeContext(ctx: ActivePlaybackTimeContext): void {
  activeContext = {
    ...ctx,
    timeMap: { ...ctx.timeMap },
  };
}

export function getActivePlaybackTimeContext(): ActivePlaybackTimeContext {
  return {
    ...activeContext,
    timeMap: { ...activeContext.timeMap },
  };
}

/** 在代理 loadedmetadata 时校准纯平移锚点，返回新的活动上下文副本。 */
export function calibrateActiveTimeMapAtMetadata(
  token: string,
  initialMediaCurrentTime: number,
  mediaDurationSec: number,
): ActivePlaybackTimeContext {
  if (activeContext.token !== token || activeContext.sourceMode !== 'proxy') {
    return getActivePlaybackTimeContext();
  }
  activeContext = {
    ...activeContext,
    timeMap: buildProxyTimeMap(
      activeContext.projectDurationSec,
      initialMediaCurrentTime,
      mediaDurationSec,
    ),
  };
  return getActivePlaybackTimeContext();
}

export function mediaTimeToProject(mediaTime: number): number {
  const raw = mediaTimeToProjectWithMap(activeContext.timeMap, mediaTime);
  if (activeContext.sourceMode === 'proxy' && activeContext.projectDurationSec > 0) {
    return Math.min(activeContext.projectDurationSec, Math.max(0, raw));
  }
  return Math.max(0, raw);
}

export function projectTimeToMedia(projectTime: number): number {
  return projectTimeToMediaWithMap(activeContext.timeMap, projectTime);
}

/** 读取应当展示给用户的项目总时长：代理模式使用原项目时长，原生模式沿用 video.duration（异常时回退）。 */
export function projectDurationFromMedia(mediaDuration: number, fallbackProjectDuration = 0): number {
  if (activeContext.sourceMode === 'proxy' && activeContext.projectDurationSec > 0) {
    return activeContext.projectDurationSec;
  }
  return Number.isFinite(mediaDuration) && mediaDuration > 0 ? mediaDuration : fallbackProjectDuration;
}
