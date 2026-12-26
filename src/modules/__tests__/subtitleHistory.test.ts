import { describe, expect, it } from 'vitest';
import { SubtitleHistory } from '../subtitleHistory';
import type { SubtitleCue } from '../subtitleModel';

const c = (id: string, text: string): SubtitleCue => ({ id, startSec: 1, endSec: 2, text });

describe('SubtitleHistory 标准快照栈', () => {
  it('单次 commit 后 undo 回旧值、redo 回到新值（修复旧实现 redo 失效 bug）', () => {
    const h = new SubtitleHistory();
    const c0 = [c('cue_1', 'hello')];
    const c1 = [c('cue_1', 'hello world')];
    h.reset(c0);
    h.commit(c0, c1, '编辑文本');
    expect(h.canUndo()).toBe(true);
    expect(h.undo()!.cues[0].text).toBe('hello');
    expect(h.canRedo()).toBe(true);
    expect(h.redo()!.cues[0].text).toBe('hello world');
  });

  it('连续多次编辑按步撤销与重做', () => {
    const h = new SubtitleHistory();
    const c0 = [c('cue_1', 'a')];
    const c1 = [c('cue_1', 'b')];
    const c2 = [c('cue_1', 'c')];
    h.reset(c0);
    h.commit(c0, c1, '1');
    h.commit(c1, c2, '2');
    expect(h.undo()!.cues[0].text).toBe('b');
    expect(h.undo()!.cues[0].text).toBe('a');
    expect(h.canUndo()).toBe(false);
    expect(h.redo()!.cues[0].text).toBe('b');
    expect(h.redo()!.cues[0].text).toBe('c');
  });

  it('新编辑清空 redo 栈', () => {
    const h = new SubtitleHistory();
    const c0 = [c('cue_1', 'a')];
    const c1 = [c('cue_1', 'b')];
    const c2 = [c('cue_1', 'x')];
    h.reset(c0);
    h.commit(c0, c1, '1');
    h.undo();
    h.commit(c0, c2, 'branch');
    expect(h.canRedo()).toBe(false);
    expect(h.redo()).toBeNull();
  });
});
