/**
 * 字幕轨道删除撤销/重做：
 * - 后端以 tombstone 归档保留轨道文件，前端栈保存 tombstoneId（undo 用）与 trackId（redo 重新删除用）；
 * - 接入 unifiedUndoCoordinator 的 'subtitleTrack' 域，支持全局 Ctrl+Z / Ctrl+Y 按时间线顺序撤回；
 * - 纯栈类 TrackDeletionStack 与业务副作用分离，便于单测。
 */

import { create } from 'zustand';
import { api, errorText } from '../api';
import type { ProjectData } from '../types';
import { useAppStore } from '../store';
import { commandBridge } from './historyBridge';
import { unifiedUndoCoordinator } from './unifiedHistory';

export const TRACK_HISTORY_LIMIT = 50;

export interface TrackUndoEntry {
  tombstoneId: string;
  trackId: string;
  projectId: string;
}

export interface TrackRedoEntry {
  trackId: string;
  projectId: string;
}

export class TrackDeletionStack {
  undoStack: TrackUndoEntry[] = [];
  redoStack: TrackRedoEntry[] = [];
  private readonly limit: number;

  constructor(limit: number = TRACK_HISTORY_LIMIT) {
    this.limit = Math.max(1, Math.floor(limit));
  }

  /** 一次真实新删除成功：入 undo 并清空 redo 分支。 */
  pushDeletion(entry: TrackUndoEntry): void {
    this.undoStack.push({ ...entry });
    if (this.undoStack.length > this.limit) {
      this.undoStack.splice(0, this.undoStack.length - this.limit);
    }
    this.redoStack = [];
  }

  peekUndo(): TrackUndoEntry | undefined {
    return this.undoStack[this.undoStack.length - 1];
  }

  peekRedo(): TrackRedoEntry | undefined {
    return this.redoStack[this.redoStack.length - 1];
  }

  /** 后端恢复成功后迁移栈顶 undo -> redo（保留 redo 已有内容）。 */
  commitUndoSuccess(restoredTrackId?: string): void {
    const top = this.undoStack.pop();
    if (!top) return;
    this.redoStack.push({
      trackId: restoredTrackId ?? top.trackId,
      projectId: top.projectId,
    });
  }

  /** 丢弃不可用的栈顶陈旧 undo 项（如跨项目残留）。 */
  discardTopUndo(): void {
    this.undoStack.pop();
  }

  /** 重新删除成功后迁移栈顶 redo -> undo，使用新的 tombstoneId。 */
  commitRedoSuccess(newTombstoneId: string, restoredTrackId?: string): void {
    const top = this.redoStack.pop();
    if (!top) return;
    this.undoStack.push({
      tombstoneId: newTombstoneId,
      trackId: restoredTrackId ?? top.trackId,
      projectId: top.projectId,
    });
    if (this.undoStack.length > this.limit) {
      this.undoStack.splice(0, this.undoStack.length - this.limit);
    }
  }

  /** 丢弃不可用的栈顶陈旧 redo 项。 */
  discardTopRedo(): void {
    this.redoStack.pop();
  }

  canUndo(): boolean {
    return this.undoStack.length > 0;
  }

  canRedo(): boolean {
    return this.redoStack.length > 0;
  }

  reset(): void {
    this.undoStack = [];
    this.redoStack = [];
  }
}

export const useTrackDeletionUiStore = create<{ canUndo: boolean; canRedo: boolean }>(() => ({
  canUndo: false,
  canRedo: false,
}));

const trackStack = new TrackDeletionStack(TRACK_HISTORY_LIMIT);

function syncUiFlags(): void {
  useTrackDeletionUiStore.setState({ canUndo: trackStack.canUndo(), canRedo: trackStack.canRedo() });
}

/** 暴露只读快照供调试或测试断言（业务请走 delete/undo/redo 接口）。 */
export function getTrackDeletionStacksSnapshot(): { undo: TrackUndoEntry[]; redo: TrackRedoEntry[] } {
  return { undo: [...trackStack.undoStack], redo: [...trackStack.redoStack] };
}

function applyProjectAndReload(projectId: string, project: ProjectData, fallbackActiveTrackId?: string | null): void {
  useAppStore.getState().applySubtitleMetaUpdate(project);
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent('es:reload-subtitle-panel-doc', {
        detail: {
          projectId,
          activeTrackId: project.activeSubtitleTrackId ?? fallbackActiveTrackId ?? null,
        },
      }),
    );
  }
}

export async function deleteTrackWithUndo(projectId: string, trackId: string): Promise<boolean> {
  try {
    await commandBridge.saveSubtitlesNow?.();
  } catch {
    // 保存失败不阻塞删除（删除后端本身保留 tombstone 归档）
  }
  try {
    const res = await api.deleteSubtitleTrack(projectId, trackId, true);
    if (useAppStore.getState().project?.projectId !== projectId) return false;
    trackStack.pushDeletion({
      tombstoneId: res.tombstoneId,
      trackId: res.trackId || trackId,
      projectId,
    });
    syncUiFlags();
    // 仅真实新删除提交 notify；undo/redo 内部绝不调用。
    unifiedUndoCoordinator.notifyCommitted('subtitleTrack');
    applyProjectAndReload(projectId, res.project, res.activeTrackId);
    useAppStore.getState().pushToast('info', res.message || '已删除字幕轨道（可撤销恢复）');
    return true;
  } catch (err) {
    useAppStore.getState().pushToast('error', `删除字幕轨道失败：${errorText(err)}`);
    return false;
  }
}

let undoInFlight = false;
export async function undoTrackDeletion(): Promise<boolean> {
  if (undoInFlight) return false;
  const top = trackStack.peekUndo();
  if (!top) return false;
  if (useAppStore.getState().project?.projectId !== top.projectId) {
    trackStack.discardTopUndo();
    syncUiFlags();
    return false;
  }
  undoInFlight = true;
  try {
    const res = await api.restoreDeletedSubtitleTrack(top.projectId, top.tombstoneId);
    trackStack.commitUndoSuccess(res.trackId);
    syncUiFlags();
    applyProjectAndReload(top.projectId, res.project, res.activeTrackId ?? top.trackId);
    useAppStore.getState().pushToast('info', `已撤销删除字幕轨道：${res.message || res.trackId}`);
    return true;
  } catch (err) {
    useAppStore.getState().pushToast('error', `撤销删除字幕轨道失败：${errorText(err)}`);
    return false;
  } finally {
    undoInFlight = false;
  }
}

let redoInFlight = false;
export async function redoTrackDeletion(): Promise<boolean> {
  if (redoInFlight) return false;
  const top = trackStack.peekRedo();
  if (!top) return false;
  if (useAppStore.getState().project?.projectId !== top.projectId) {
    trackStack.discardTopRedo();
    syncUiFlags();
    return false;
  }
  redoInFlight = true;
  try {
    const res = await api.deleteSubtitleTrack(top.projectId, top.trackId, true);
    // 重新删除会产生新的 tombstoneId，必须保存新的 tombstoneId 供下一次 undo。
    trackStack.commitRedoSuccess(res.tombstoneId, res.trackId);
    syncUiFlags();
    applyProjectAndReload(top.projectId, res.project, res.activeTrackId);
    useAppStore.getState().pushToast('info', res.message || '已重做删除字幕轨道');
    return true;
  } catch (err) {
    useAppStore.getState().pushToast('error', `重做删除字幕轨道失败：${errorText(err)}`);
    return false;
  } finally {
    redoInFlight = false;
  }
}

export function resetTrackDeletionHistory(): void {
  trackStack.reset();
  syncUiFlags();
}

let domainRegistered = false;
if (!domainRegistered) {
  domainRegistered = true;
  unifiedUndoCoordinator.registerDomain('subtitleTrack', {
    undo: undoTrackDeletion,
    redo: redoTrackDeletion,
    canUndo: () => trackStack.canUndo(),
    canRedo: () => trackStack.canRedo(),
    reset: resetTrackDeletionHistory,
  });
}

/** 供面板按钮直接调用：优先走统一协调器同步 token；桥缺失时直接调域函数并手动同步 token。 */
export async function triggerTrackDeletionUndo(): Promise<boolean> {
  if (commandBridge.unifiedUndo) return commandBridge.unifiedUndo();
  const ok = await undoTrackDeletion();
  if (ok) unifiedUndoCoordinator.notifyExternalUndo('subtitleTrack');
  return ok;
}

export async function triggerTrackDeletionRedo(): Promise<boolean> {
  if (commandBridge.unifiedRedo) return commandBridge.unifiedRedo();
  const ok = await redoTrackDeletion();
  if (ok) unifiedUndoCoordinator.notifyExternalRedo('subtitleTrack');
  return ok;
}
