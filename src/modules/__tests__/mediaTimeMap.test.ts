import { afterEach, describe, expect, it } from 'vitest';
import {
  IDENTITY_TIME_MAP,
  buildProxyTimeMap,
  calibrateActiveTimeMapAtMetadata,
  getActivePlaybackTimeContext,
  mediaTimeToProject,
  mediaTimeToProjectWithMap,
  projectDurationFromMedia,
  projectTimeToMedia,
  projectTimeToMediaWithMap,
  setActivePlaybackTimeContext,
} from '../mediaTimeMap';

afterEach(() => {
  setActivePlaybackTimeContext({
    token: 'reset',
    sourceMode: 'none',
    timeMap: IDENTITY_TIME_MAP,
    projectDurationSec: 0,
  });
});

describe('MP4 原生/代理时间轴映射', () => {
  it('原生模式为恒等映射，不改变现有时间轴', () => {
    setActivePlaybackTimeContext({
      token: 'p1:native',
      sourceMode: 'native',
      timeMap: IDENTITY_TIME_MAP,
      projectDurationSec: 100,
    });
    expect(mediaTimeToProject(37.25)).toBe(37.25);
    expect(projectTimeToMedia(37.25)).toBe(37.25);
    expect(projectDurationFromMedia(100.125, 99)).toBe(100.125);
  });

  it('代理模式按初始媒体位置锚定并在正反向换算保持精确互逆', () => {
    const map = buildProxyTimeMap(26.52, 0.02, 26.54);
    for (const p of [0, 0.04, 8.22, 13.7, 26.52]) {
      const m = projectTimeToMediaWithMap(map, p);
      expect(mediaTimeToProjectWithMap(map, m)).toBeCloseTo(p, 6);
      expect(m).toBeGreaterThanOrEqual(0);
    }
  });

  it('固定 66ms 起始时间偏移（edit list 差异）采用纯平移，末端夹紧且全片无速率漂移', () => {
    setActivePlaybackTimeContext({
      token: 'p2:proxy',
      sourceMode: 'proxy',
      timeMap: buildProxyTimeMap(20, 0.0667, 20.0667),
      projectDurationSec: 20,
    });
    calibrateActiveTimeMapAtMetadata('p2:proxy', 0.0667, 20.0667);
    // 媒体时间 m 对应项目时间 m - 0.0667：前、中、后各点误差均为 0，不做速率缩放
    expect(mediaTimeToProject(0.0667)).toBeCloseTo(0, 6);
    expect(mediaTimeToProject(10.0667)).toBeCloseTo(10, 6);
    expect(mediaTimeToProject(15.0667)).toBeCloseTo(15, 6);
    expect(mediaTimeToProject(20.2)).toBe(20); // 末端夹紧到项目时长
    expect(projectTimeToMedia(20)).toBeCloseTo(20.0667, 5);
    expect(projectDurationFromMedia(20.0667)).toBe(20);
    expect(getActivePlaybackTimeContext().timeMap.scale).toBe(1);
  });

  it('token 不匹配的旧事件不会污染当前项目时间映射', () => {
    setActivePlaybackTimeContext({
      token: 'project-B:proxy',
      sourceMode: 'proxy',
      timeMap: buildProxyTimeMap(10, 0, 10),
      projectDurationSec: 10,
    });
    const ctx = calibrateActiveTimeMapAtMetadata('project-A:proxy', 0, 99);
    expect(ctx.timeMap.scale).toBe(1);
  });
});
