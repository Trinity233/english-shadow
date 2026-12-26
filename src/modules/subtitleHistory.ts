/**
 * 字幕编辑的撤销/重做历史（标准 past / present / future 快照栈）。
 * 保持公开类 API 不变；新增可选模块级事件监听器供统一撤销协调器同步域令牌栈。
 */

import type { SubtitleCue } from './subtitleModel';

export interface SubtitleSnapshot {
  cues: SubtitleCue[];
  label: string;
}

export type SubtitleHistoryEvent = 'commit' | 'push' | 'undo' | 'redo' | 'reset';

let historyListener: ((ev: SubtitleHistoryEvent) => void) | null = null;

export function setSubtitleHistoryListener(fn: ((ev: SubtitleHistoryEvent) => void) | null): void {
  historyListener = fn;
}

const MAX_HISTORY = 100;

export class SubtitleHistory {
  private past: SubtitleSnapshot[] = [];
  private future: SubtitleSnapshot[] = [];
  private present: SubtitleSnapshot | null = null;

  /** 提交一次编辑：beforeCues 为编辑前状态，nextCues 为编辑后状态。 */
  commit(beforeCues: SubtitleCue[], nextCues: SubtitleCue[], label: string): void {
    if (this.present) this.past.push(this.present);
    else this.past.push({ cues: beforeCues, label: '编辑前' });
    if (this.past.length > MAX_HISTORY) this.past.shift();
    this.present = { cues: nextCues, label };
    this.future = [];
    historyListener?.('commit');
  }

  /** 兼容旧调用：记录“当前仍为 beforeCues”的编辑前节点（调用方随后自行改 state）。 */
  push(cues: SubtitleCue[], label: string): void {
    if (this.present) this.past.push(this.present);
    else this.past.push({ cues, label });
    if (this.past.length > MAX_HISTORY) this.past.shift();
    this.present = { cues, label };
    this.future = [];
    historyListener?.('push');
  }

  /** 初始化基线状态（不产生可撤销项）。 */
  reset(cues: SubtitleCue[]): void {
    this.past = [];
    this.future = [];
    this.present = { cues, label: '初始' };
    historyListener?.('reset');
  }

  canUndo(): boolean {
    return this.past.length > 0;
  }

  canRedo(): boolean {
    return this.future.length > 0;
  }

  undo(): SubtitleSnapshot | null {
    if (!this.canUndo() || !this.present) return null;
    const previous = this.past.pop()!;
    this.future.push(this.present);
    this.present = previous;
    historyListener?.('undo');
    return previous;
  }

  redo(): SubtitleSnapshot | null {
    if (!this.canRedo() || !this.present) return null;
    const next = this.future.pop()!;
    this.past.push(this.present);
    this.present = next;
    historyListener?.('redo');
    return next;
  }

  get undoDepth(): number {
    return this.past.length;
  }

  get redoDepth(): number {
    return this.future.length;
  }
}
