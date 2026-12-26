import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TrackDeletionStack, TRACK_HISTORY_LIMIT } from '../subtitleTrackHistory';

const h = vi.hoisted(() => ({
  project: null as { projectId: string; activeSubtitleTrackId?: string | null } | null,
  pushToast: vi.fn(),
  applySubtitleMetaUpdate: vi.fn(),
  deleteSubtitleTrack: vi.fn(),
  restoreDeletedSubtitleTrack: vi.fn(),
  saveSubtitlesNow: vi.fn(async () => true),
  dispatchEvent: vi.fn(),
}));

vi.mock('../../store', () => {
  const state = () => ({
    project: h.project,
    pushToast: h.pushToast,
    applySubtitleMetaUpdate: h.applySubtitleMetaUpdate,
  });
  const fn = () => state();
  (fn as unknown as { getState: () => unknown }).getState = state;
  return { useAppStore: fn };
});

vi.mock('../../api', () => ({
  api: {
    deleteSubtitleTrack: h.deleteSubtitleTrack,
    restoreDeletedSubtitleTrack: h.restoreDeletedSubtitleTrack,
    logEvent: vi.fn(async () => undefined),
  },
  errorText: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));

import {
  deleteTrackWithUndo,
  getTrackDeletionStacksSnapshot,
  redoTrackDeletion,
  resetTrackDeletionHistory,
  triggerTrackDeletionUndo,
  undoTrackDeletion,
  useTrackDeletionUiStore,
} from '../subtitleTrackHistory';
import { unifiedUndoCoordinator } from '../unifiedHistory';
import { commandBridge } from '../historyBridge';

describe('TrackDeletionStack 纯栈逻辑', () => {
  it('push 清空 redo 分支；undo/redo 栈迁移保留正确顺序且 redo 重新删除不丢剩余 redo', () => {
    const s = new TrackDeletionStack();
    s.pushDeletion({ tombstoneId: 'tb1', trackId: 't1', projectId: 'p1' });
    s.pushDeletion({ tombstoneId: 'tb2', trackId: 't2', projectId: 'p1' });
    expect(s.canUndo()).toBe(true);
    expect(s.canRedo()).toBe(false);

    // 连续两次 undo：redo 栈顶应为先撤的 t2
    s.commitUndoSuccess('t2');
    s.commitUndoSuccess('t1');
    expect(s.undoStack.length).toBe(0);
    expect(s.redoStack.map((r) => r.trackId)).toEqual(['t2', 't1']);
    expect(s.peekRedo()?.trackId).toBe('t1');

    // redo t1（分配新 tombstone），redo 栈仍剩 t2
    s.commitRedoSuccess('tb1_new', 't1');
    expect(s.undoStack.map((u) => u.tombstoneId)).toEqual(['tb1_new']);
    expect(s.redoStack.map((r) => r.trackId)).toEqual(['t2']);

    // 新删除清空 redo
    s.pushDeletion({ tombstoneId: 'tb3', trackId: 't3', projectId: 'p1' });
    expect(s.canRedo()).toBe(false);
    expect(s.redoStack).toEqual([]);
  });

  it('容量上限 50 淘汰最旧项；discard 与 reset 生效', () => {
    const s = new TrackDeletionStack();
    for (let i = 1; i <= TRACK_HISTORY_LIMIT + 10; i += 1) {
      s.pushDeletion({ tombstoneId: `tb${i}`, trackId: `t${i}`, projectId: 'p1' });
    }
    expect(s.undoStack.length).toBe(TRACK_HISTORY_LIMIT);
    expect(s.undoStack[0].tombstoneId).toBe('tb11');
    s.discardTopUndo();
    expect(s.undoStack.length).toBe(TRACK_HISTORY_LIMIT - 1);
    s.commitUndoSuccess();
    s.discardTopRedo();
    expect(s.redoStack.length).toBe(0);
    s.reset();
    expect(s.canUndo()).toBe(false);
    expect(s.canRedo()).toBe(false);
  });
});

describe('轨道删除撤销业务流与统一协调器集成', () => {
  beforeEach(() => {
    vi.stubGlobal('window', { dispatchEvent: h.dispatchEvent });
    h.project = { projectId: 'p1', activeSubtitleTrackId: 't1' };
    h.pushToast.mockClear();
    h.applySubtitleMetaUpdate.mockClear();
    h.deleteSubtitleTrack.mockReset();
    h.restoreDeletedSubtitleTrack.mockReset();
    h.dispatchEvent.mockClear();
    commandBridge.saveSubtitlesNow = h.saveSubtitlesNow;
    unifiedUndoCoordinator.reset();
    resetTrackDeletionHistory();
    // 注意 unifiedUndoCoordinator.reset() 会调用各域 reset，清空两栈与 token
    unifiedUndoCoordinator.reset();
  });

  it('delete -> Ctrl+Z(undo) -> Ctrl+Y(redo) 全程使用最新 tombstoneId，且栈状态同步到 Zustand', async () => {
    h.deleteSubtitleTrack
      .mockResolvedValueOnce({
        project: { projectId: 'p1', activeSubtitleTrackId: 't2' },
        trackId: 't1',
        tombstoneId: 'tb_first',
        activeTrackId: 't2',
        message: '已删除轨道 t1',
      })
      .mockResolvedValueOnce({
        project: { projectId: 'p1', activeSubtitleTrackId: 't2' },
        trackId: 't1',
        tombstoneId: 'tb_second',
        activeTrackId: 't2',
        message: '已重新删除 t1',
      });
    h.restoreDeletedSubtitleTrack.mockResolvedValueOnce({
      project: { projectId: 'p1', activeSubtitleTrackId: 't1' },
      trackId: 't1',
      activeTrackId: 't1',
      message: '已恢复轨道 t1',
    });

    expect(await deleteTrackWithUndo('p1', 't1')).toBe(true);
    expect(h.saveSubtitlesNow).toHaveBeenCalled();
    expect(useTrackDeletionUiStore.getState().canUndo).toBe(true);
    expect(unifiedUndoCoordinator.debugTokens()).toEqual({ undo: ['subtitleTrack'], redo: [] });

    // 协调器 undo（内部不应再 notifyCommitted 造成 token 重复）
    expect(await unifiedUndoCoordinator.undo()).toBe(true);
    expect(h.restoreDeletedSubtitleTrack).toHaveBeenCalledWith('p1', 'tb_first');
    expect(unifiedUndoCoordinator.debugTokens()).toEqual({ undo: [], redo: ['subtitleTrack'] });
    expect(getTrackDeletionStacksSnapshot()).toEqual({
      undo: [],
      redo: [{ trackId: 't1', projectId: 'p1' }],
    });
    expect(useTrackDeletionUiStore.getState().canRedo).toBe(true);

    // 协调器 redo 重新删除，生成新 tombstone tb_second
    expect(await unifiedUndoCoordinator.redo()).toBe(true);
    expect(h.deleteSubtitleTrack).toHaveBeenLastCalledWith('p1', 't1', true);
    expect(getTrackDeletionStacksSnapshot().undo[0]?.tombstoneId).toBe('tb_second');
    expect(unifiedUndoCoordinator.debugTokens()).toEqual({ undo: ['subtitleTrack'], redo: [] });

    // 下一次 undo 必须使用新的 tombstoneId（这里恢复失败也不应破坏栈）
    h.restoreDeletedSubtitleTrack.mockRejectedValueOnce(new Error('文件已被外部清理'));
    expect(await undoTrackDeletion()).toBe(false);
    expect(h.restoreDeletedSubtitleTrack).toHaveBeenLastCalledWith('p1', 'tb_second');
    expect(getTrackDeletionStacksSnapshot().undo.length).toBe(1);
  });

  it('跨项目陈旧栈项不会撤销到别的项目并会被清理', async () => {
    h.deleteSubtitleTrack.mockResolvedValueOnce({
      project: { projectId: 'p1', activeSubtitleTrackId: null },
      trackId: 't1',
      tombstoneId: 'tb_p1',
      message: 'ok',
    });
    await deleteTrackWithUndo('p1', 't1');
    // 切到 p2（不 reset 栈，模拟未及时清理的陈旧项）
    h.project = { projectId: 'p2', activeSubtitleTrackId: null };
    expect(await undoTrackDeletion()).toBe(false);
    expect(h.restoreDeletedSubtitleTrack).not.toHaveBeenCalled();
    expect(getTrackDeletionStacksSnapshot().undo.length).toBe(0);
    expect(useTrackDeletionUiStore.getState().canUndo).toBe(false);
  });

  it('按钮 trigger 在统一桥缺失时 fallback 直接执行并同步协调器 token', async () => {
    h.deleteSubtitleTrack.mockResolvedValueOnce({
      project: { projectId: 'p1', activeSubtitleTrackId: null },
      trackId: 't1',
      tombstoneId: 'tb_btn',
      message: 'ok',
    });
    await deleteTrackWithUndo('p1', 't1');
    h.restoreDeletedSubtitleTrack.mockResolvedValueOnce({
      project: { projectId: 'p1', activeSubtitleTrackId: 't1' },
      trackId: 't1',
      message: 'ok',
    });
    const prevUnified = commandBridge.unifiedUndo;
    commandBridge.unifiedUndo = null;
    try {
      expect(await triggerTrackDeletionUndo()).toBe(true);
    } finally {
      commandBridge.unifiedUndo = prevUnified;
    }
    expect(h.restoreDeletedSubtitleTrack).toHaveBeenCalledWith('p1', 'tb_btn');
    expect(useTrackDeletionUiStore.getState().canUndo).toBe(false);
    // fallback 手动 notifyExternalUndo 把 token 从 undo 搬到 redo
    expect(unifiedUndoCoordinator.debugTokens()).toEqual({ undo: [], redo: ['subtitleTrack'] });
  });

  it('当前项目不匹配时 deleteTrackWithUndo 成功响应也不入本机当前撤销栈', async () => {
    h.deleteSubtitleTrack.mockResolvedValueOnce({
      project: { projectId: 'p1' },
      trackId: 't1',
      tombstoneId: 'tb_late',
      message: 'ok',
    });
    h.project = { projectId: 'p2' };
    expect(await deleteTrackWithUndo('p1', 't1')).toBe(false);
    expect(getTrackDeletionStacksSnapshot().undo.length).toBe(0);
    expect(typeof redoTrackDeletion).toBe('function');
  });
});
