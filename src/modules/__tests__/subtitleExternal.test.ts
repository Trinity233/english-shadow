import { describe, expect, it } from 'vitest';
import {
  buildEstimatedWordsForCue,
  findActiveCueIndex,
  findActiveWordIndex,
} from '../subtitleModel';

describe('外部字幕时间同步与估算词级高亮辅助逻辑', () => {
  it('估算词时间严格标记 estimated=true 且单调落在句内区间', () => {
    const words = buildEstimatedWordsForCue('Hello wonderful world', 10, 14);
    expect(words.length).toBe(3);
    expect(words.every((w) => w.estimated)).toBe(true);
    expect(words[0].startSec).toBe(10);
    expect(words[words.length - 1].endSec).toBe(14);
    for (let i = 1; i < words.length; i += 1) {
      expect(words[i].startSec).toBeGreaterThanOrEqual(words[i - 1].startSec);
    }
  });

  it('纯中文或无拉丁词文本返回空估算词列表以回退句级显示', () => {
    expect(buildEstimatedWordsForCue('你好世界', 1, 3)).toEqual([]);
    expect(buildEstimatedWordsForCue('---', 1, 3)).toEqual([]);
  });

  it('整体时间偏移：正值延后、负值提前，且播放进度同步变化', () => {
    const cues = [{ id: 'a', startSec: 10, endSec: 12, text: 'test line' }];
    // offsetMs = +500 -> 字幕延后 0.5s：视频在 10.2s 尚未出现，10.6s 才出现
    const offsetPlus = 0.5;
    expect(findActiveCueIndex(cues, 10.2 - offsetPlus)).toBe(-1);
    expect(findActiveCueIndex(cues, 10.6 - offsetPlus)).toBe(0);
    // offsetMs = -500 -> 字幕提前 0.5s：视频在 9.6s 即已出现（原 10.0s）
    const offsetMinus = -0.5;
    expect(findActiveCueIndex(cues, 9.6 - offsetMinus)).toBe(0);
  });
});
