import { describe, expect, it } from 'vitest';
import {
  aggregateBucketsForSpan,
  computeDriftCorrection,
  computeMixPlan,
  computeStartTime,
  computeStopTime,
  gainDbToVolume,
  hasPlayableSeparation,
  sepIdOf,
  stemLocalTime,
  validateSepRange,
  volumeToGainDb,
} from '../separationModel';
import type { Separation, Track } from '../../types';

const tracks: Track[] = [
  { trackId: 'trk_bg', kind: 'background', gainDb: -6, locked: true },
  { trackId: 'trk_voice', kind: 'originalVoice', gainDb: -6, locked: false },
];

const doneSep: Separation = {
  status: 'done',
  background: { relPath: 'audio/separations/sep_a1/background.wav' },
  voice: { relPath: 'audio/separations/sep_a1/original_voice.wav' },
};

describe('区间校验 validateSepRange', () => {
  it('拒绝终点不大于起点、时长过短与空视频', () => {
    expect(validateSepRange(10, 10, 100).ok).toBe(false);
    expect(validateSepRange(20, 10, 100).ok).toBe(false);
    expect(validateSepRange(1, 1.4, 100).ok).toBe(false);
    expect(validateSepRange(0, 10, 0).ok).toBe(false);
    expect(validateSepRange(Number.NaN, 10, 100).ok).toBe(false);
  });

  it('接受合法区间、限制不超过片尾，并标记 >300s 长区间需确认', () => {
    const r = validateSepRange(316, 346, 3185);
    expect(r.ok).toBe(true);
    expect(r.duration).toBe(30);
    expect(r.needLongConfirm).toBe(false);
    expect(validateSepRange(100, 1000, 3185).needLongConfirm).toBe(true);
    const clamped = validateSepRange(3170, 4000, 3185);
    expect(clamped.ok).toBe(true);
    expect(clamped.end).toBe(3185);
  });
});

describe('增益换算与混音矩阵', () => {
  it('dB 与线性音量换算边界正确', () => {
    expect(gainDbToVolume(0)).toBe(1);
    expect(gainDbToVolume(-60)).toBe(0);
    expect(gainDbToVolume(-6)).toBeCloseTo(0.501, 2);
    expect(volumeToGainDb(1)).toBe(0);
    expect(volumeToGainDb(0)).toBe(-60);
  });

  it('四种试听模式精确控制谁发声与视频是否静音', () => {
    const stems = computeMixPlan('stems', tracks, true);
    expect(stems).toMatchObject({ videoMuted: true, bgActive: true, voiceActive: true });
    expect(stems.bgVolume).toBeCloseTo(0.501, 2);
    expect(stems.voiceVolume).toBeCloseTo(0.501, 2);

    const voice = computeMixPlan('voice', tracks, true);
    expect(voice).toMatchObject({ videoMuted: true, bgActive: false, voiceActive: true });
    expect(voice.bgVolume).toBe(0);
    expect(voice.voiceVolume).toBeCloseTo(0.501, 2);

    const bg = computeMixPlan('background', tracks, true);
    expect(bg).toMatchObject({ videoMuted: true, bgActive: true, voiceActive: false });
    expect(bg.voiceVolume).toBe(0);
    expect(bg.bgVolume).toBeCloseTo(0.501, 2);

    const orig = computeMixPlan('original', tracks, true);
    expect(orig).toMatchObject({ videoMuted: false, bgActive: false, voiceActive: false });
  });

  it('未分离完成时即使选 stems 也安全回退 original（不播空轨）', () => {
    const plan = computeMixPlan('stems', tracks, hasPlayableSeparation({ status: 'running' }));
    expect(plan.effectiveMode).toBe('original');
    expect(plan.videoMuted).toBe(false);
    expect(plan.bgActive).toBe(false);
  });

  it('背景锁定标记不影响音量调节，但轨道结构由纯逻辑保持非替换关系', () => {
    // 背景 locked=true 仅约束删除/切换替换，音量增益仍生效
    expect(findBgLocked(tracks)).toBe(true);
    expect(computeMixPlan('background', tracks, true).bgVolume).toBeGreaterThan(0);
  });
});

function findBgLocked(list: Track[]): boolean {
  return list.find((t) => t.kind === 'background')?.locked === true;
}

describe('漂移校正与区间播放边界', () => {
  it('按偏差阈值选择 seek / 平滑变速 / 原速', () => {
    expect(computeDriftCorrection(1.0, 1.5).action).toBe('seek');
    const rateAdj = computeDriftCorrection(1.0, 1.08);
    expect(rateAdj.action).toBe('rate');
    expect(rateAdj.rate).toBeGreaterThan(1);
    expect(rateAdj.rate).toBeLessThanOrEqual(1.05);
    expect(computeDriftCorrection(1.0, 1.01).action).toBe('ok');
  });

  it('stem 本地时间与播放起止点映射正确', () => {
    expect(stemLocalTime(305, 300, 30)).toBe(5);
    expect(stemLocalTime(299, 300, 30)).toBe(0);
    expect(stemLocalTime(340, 300, 30)).toBe(30);

    const planVoice = computeMixPlan('voice', tracks, true);
    expect(computeStartTime(200, planVoice, 300, 330, false)).toBe(300);
    expect(computeStartTime(310, planVoice, 300, 330, false)).toBe(310);
    expect(computeStartTime(329.95, planVoice, 300, 330, false)).toBe(300);
    expect(computeStopTime(planVoice, 300, 330, false)).toBe(330);

    const planOrig = computeMixPlan('original', tracks, true);
    expect(computeStopTime(planOrig, 300, 330, false)).toBeNull();
    expect(computeStopTime(planOrig, 300, 330, true)).toBe(330);
  });
});

describe('波形极值聚合与版本号解析', () => {
  it('聚合像素列时保留真实极值而不漏峰', () => {
    const data = { min: [0, -0.2, -0.8, -0.1], max: [0.1, 0.3, 0.95, 0.2], buckets: 4, durationSec: 4 };
    // [1.5, 2.5) 秒横跨桶 1（[1,2)）与桶 2（[2,3)）交界
    const agg = aggregateBucketsForSpan(data, 1.5, 2.5);
    expect(agg.min).toBe(-0.8);
    expect(agg.max).toBe(0.95);
  });

  it('从相对路径解析 sepId', () => {
    expect(sepIdOf('audio/separations/sep_1a2b/original_voice.wav')).toBe('sep_1a2b');
    expect(sepIdOf(null)).toBeNull();
  });
});
