import { describe, expect, it } from 'vitest';
import { playbackClock } from '../playbackClock';
import type { MpvClockPayload } from '../libmpvClient';

function mkClock(timePos: number, overrides: Partial<MpvClockPayload> = {}): MpvClockPayload {
  return {
    generation: 10,
    seq: 1,
    timePos,
    duration: 3200,
    paused: false,
    seeking: false,
    speed: 1,
    source: 'libmpv.time-pos',
    emitWallMs: Date.now(),
    ...overrides,
  };
}

describe('playbackClock (libmpv 唯一主时钟)', () => {
  it('丢弃小于当前 generation 的跨项目旧时钟事件', () => {
    playbackClock.reset();
    playbackClock.applyClock(mkClock(100, { generation: 20 }));
    expect(playbackClock.getBaseMediaTimeSec()).toBe(100);
    playbackClock.applyClock(mkClock(5, { generation: 19 }));
    expect(playbackClock.getBaseMediaTimeSec()).toBe(100);
    playbackClock.applyClock(mkClock(101, { generation: 21 }));
    expect(playbackClock.getBaseMediaTimeSec()).toBe(101);
  });

  it('暂停与 seeking 期间绝不按墙钟外推', async () => {
    playbackClock.reset();
    playbackClock.applyClock(mkClock(50, { generation: 30, paused: true }));
    expect(playbackClock.getSmoothMediaTimeSec()).toBeCloseTo(50, 6);

    playbackClock.applyClock(mkClock(60, { generation: 30, seeking: true, paused: false }));
    await new Promise((r) => setTimeout(r, 30));
    expect(playbackClock.getSmoothMediaTimeSec()).toBeCloseTo(60, 6);
  });

  it('播放中外推时长有 200ms 上限保护且来源标记为 libmpv.time-pos', () => {
    playbackClock.reset();
    playbackClock.applyClock(mkClock(200, { generation: 40, paused: false, seeking: false }));
    // 人为把收到基准的时间回拨 5 秒，模拟极端延迟基准
    (playbackClock as unknown as { receivedWallMs: number }).receivedWallMs = performance.now() - 5000;
    const v = playbackClock.getSmoothMediaTimeSec();
    expect(v).toBeLessThanOrEqual(200.21);
    expect(v).toBeGreaterThanOrEqual(200);
    expect(playbackClock.getLastSource()).toBe('libmpv.time-pos');
  });
});
