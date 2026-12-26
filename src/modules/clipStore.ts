/**
 * 学习片段与多轨删除/撤销/重做 store。
 *
 * - C 键三次状态机：第1次记起点、第2次建片段（终点>起点）、第3次重新开始新一轮。
 * - 起点设置本身也作为真实历史条目入栈（含 markState 快照），Ctrl+Z 严格按时间顺序撤回、Ctrl+Y 可精确重做起点；
 * - 所有片段边界修改、删除、音轨软删、重命名、延迟校准均进入同一撤销栈并接入全局统一撤销协调器；
 * - 非破坏性恢复：后端 `restore_clip_state` 只恢复 project.json 数据与引用，绝不物理删除原始 WAV/MP4。
 */

import { create } from 'zustand';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import { getVideo } from './playerController';
import { mediaTimeToProject } from './mediaTimeMap';
import { clipMarkTransition, type ClipMarkState } from './playModeModel';
import { commandBridge } from './historyBridge';
import { installUnifiedHistory, unifiedUndoCoordinator } from './unifiedHistory';
import { useTimelineUiStore } from './timelineUiStore';
import type { ClipSnapshot, ProjectData } from '../types';

installUnifiedHistory();

function snapshotOf(p: ProjectData): ClipSnapshot {
  const main = useAppStore.getState();
  return JSON.parse(
    JSON.stringify({
      clips: p.clips,
      tracks: p.tracks,
      selectedClipId: main.selectedClipId ?? p.ui.selectedClipId ?? null,
      activeVoice: p.ui.activeVoice ?? main.voiceSource ?? 'original',
      selectedTrackId: main.selectedTrackId ?? p.ui.selectedTrackId ?? null,
      separation: p.separation ?? null,
      deletedClips: p.deletedClips ?? [],
    }),
  ) as ClipSnapshot;
}

function cloneMarkState(m: ClipMarkState): ClipMarkState {
  return { stage: m.stage, pendingStart: m.pendingStart };
}

function snapshotServerStateEquals(a: ClipSnapshot, b: ClipSnapshot): boolean {
  return (
    JSON.stringify(a.clips) === JSON.stringify(b.clips) &&
    JSON.stringify(a.tracks) === JSON.stringify(b.tracks) &&
    (a.selectedClipId ?? null) === (b.selectedClipId ?? null) &&
    (a.activeVoice ?? null) === (b.activeVoice ?? null) &&
    (a.selectedTrackId ?? null) === (b.selectedTrackId ?? null)
  );
}

interface ClipStore {
  markState: ClipMarkState;
  past: ClipSnapshot[];
  future: ClipSnapshot[];
  /** 与 past / future 一一对应的 C 选取起点状态快照，使撤回起点也能 Ctrl+Y 重做 */
  markPast: ClipMarkState[];
  markFuture: ClipMarkState[];
  busy: boolean;
  pendingDeleteClipId: string | null;

  markByCKey: () => void;
  createClipAt: (startSec: number, endSec: number) => Promise<boolean>;
  saveClip: (clipId: string) => Promise<boolean>;
  resetMarkState: () => void;
  updateBounds: (clipId: string, startSec: number, endSec: number) => Promise<boolean>;
  deleteClipById: (clipId: string) => Promise<boolean>;
  restoreDeletedClipById: (clipId: string) => Promise<boolean>;
  deleteVoiceGroupSelected: (clipId?: string) => Promise<boolean>;
  deleteRecordingById: (clipId: string, recordingId: string) => Promise<boolean>;
  restoreRecordingById: (clipId: string, recordingId: string) => Promise<boolean>;
  deleteTrackById: (trackId: string) => Promise<boolean>;
  deleteSelectedTrack: () => Promise<boolean>;
  renameTrackById: (trackId: string, label: string) => Promise<boolean>;
  restoreVoiceTrack: () => Promise<boolean>;
  updateRecordingDelayMs: (clipId: string, recordingId: string, delayMs: number) => Promise<boolean>;
  setPendingDeleteClip: (clipId: string | null) => void;
  resetLocalHistoryForProjectSwitch: () => void;
  undo: () => Promise<boolean>;
  redo: () => Promise<boolean>;
  canUndo: () => boolean;
  canRedo: () => boolean;
}

const MAX_UNDO = 50;

export const useClipStore = create<ClipStore>((set, get) => {
  const pushUndo = () => {
    const p = useAppStore.getState().project;
    if (!p) return;
    let past = [...get().past, snapshotOf(p)];
    let markPast = [...get().markPast, cloneMarkState(get().markState)];
    if (past.length > MAX_UNDO) {
      past = past.slice(past.length - MAX_UNDO);
      markPast = markPast.slice(markPast.length - MAX_UNDO);
    }
    set({ past, markPast, future: [], markFuture: [] });
    unifiedUndoCoordinator.notifyCommitted('clip');
  };

  const rollbackLastUndoOnError = () => {
    const past = get().past.slice(0, -1);
    const markPast = get().markPast.slice(0, -1);
    set({ past, markPast });
    unifiedUndoCoordinator.notifyRollback('clip');
  };

  // 项目数据 + 主状态原子收敛后，同步清理时间轴本地隐藏波形/弹窗/编辑目标引用
  const applyAndPrune = (updated: ProjectData) => {
    useAppStore.getState().applyServerProjectPreservingPlayback(updated);
    useTimelineUiStore.getState().pruneTrackReferences(
      new Set(updated.tracks.filter((t) => !t.deletedAt).map((t) => t.trackId)),
      new Set(updated.clips.map((c) => c.clipId)),
    );
  };

  return {
    markState: { stage: 'idle', pendingStart: null },
    past: [],
    future: [],
    markPast: [],
    markFuture: [],
    busy: false,
    pendingDeleteClipId: null,

    markByCKey: () => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p) {
        main.pushToast('info', '请先打开一个视频项目再按 C 选段');
        return;
      }
      if (get().busy) {
        main.pushToast('info', '上一个片段操作正在处理中，请稍候');
        return;
      }
      const video = getVideo();
      const playhead = video && Number.isFinite(video.currentTime) ? mediaTimeToProject(video.currentTime) : main.currentTime;
      const res = clipMarkTransition(get().markState, playhead);
      if (res.error) {
        main.pushToast('error', res.error);
        void api.logEvent('WARN', `clip C键设置终点失败：${res.error}`);
        return;
      }

      // 统一先压入「修改前」的 markState 快照，再改本地 markState，保证时间顺序与 Ctrl+Y 重做正确
      pushUndo();
      main.noteEditDomain('clip');
      if (res.createRange) {
        set({ markState: res.next });
        void api
          .createClip(p.projectId, res.createRange.start, res.createRange.end)
          .then((updated) => {
            useAppStore.getState().applyServerProjectPreservingPlayback(updated);
            useAppStore.getState().pushToast('info', res.message);
            void api.logEvent(
              'INFO',
              `clip C键建立片段 start=${res.createRange!.start.toFixed(2)} end=${res.createRange!.end.toFixed(2)} clips=${updated.clips.length}`,
            );
          })
          .catch((err) => {
            rollbackLastUndoOnError();
            useAppStore.getState().pushToast('error', `建立学习片段失败：${errorText(err)}`);
          });
      } else {
        set({ markState: res.next });
        void api.logEvent('INFO', `clip C键记录起点 start=${res.next.pendingStart}`);
        main.pushToast('info', res.message);
      }
    },

    resetMarkState: () => set({ markState: { stage: 'idle', pendingStart: null } }),

    createClipAt: async (startSec, endSec) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.createClip(p.projectId, startSec, endSec);
        applyAndPrune(updated);
        main.pushToast(
          'info',
          `已新建学习片段 ${startSec.toFixed(1)}s ~ ${endSec.toFixed(1)}s（可拖动把手微调，Ctrl+Z 可撤销）`,
        );
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `新建学习片段失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    saveClip: async (clipId) => {
      const main = useAppStore.getState();
      const p = main.project;
      const clip = p?.clips.find((c) => c.clipId === clipId);
      if (!p || !clip) return false;
      try {
        const updated = await api.updateClipBounds(p.projectId, clipId, clip.startSec, clip.endSec);
        applyAndPrune(updated);
        main.persistProjectUi(true);
        main.pushToast(
          'info',
          `学习片段已保存（${clip.startSec.toFixed(1)}s ~ ${clip.endSec.toFixed(1)}s 已写入 project.json）`,
        );
        void api.logEvent(
          'INFO',
          `clip 手动保存学习片段 clipId=${clipId} start=${clip.startSec.toFixed(3)} end=${clip.endSec.toFixed(3)}`,
        );
        return true;
      } catch (err) {
        main.pushToast('error', `保存学习片段失败：${errorText(err)}`);
        return false;
      }
    },

    updateBounds: async (clipId, startSec, endSec) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      if (!(endSec > startSec)) {
        main.pushToast('error', '片段终点必须大于起点');
        return false;
      }
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.updateClipBounds(p.projectId, clipId, startSec, endSec);
        applyAndPrune(updated);
        void api.logEvent('INFO', `clip 边界调整成功 clipId=${clipId} start=${startSec} end=${endSec}`);
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `调整片段失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    deleteClipById: async (clipId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true, pendingDeleteClipId: null });
      try {
        const mainBefore = useAppStore.getState();
        const updated = await api.deleteClip(p.projectId, clipId);
        applyAndPrune(updated);
        void api.logEvent(
          'INFO',
          `前端片段删除状态同步完成 projectId=${p.projectId} segmentId=${clipId} playModeBefore=${mainBefore.playMode} playModeAfter=${useAppStore.getState().playMode} removedTracks=${updated.tracks.length} trackIds=${updated.tracks.filter((t) => t.kind !== 'recording').map((t) => t.trackId).join(',')}`,
        );
        main.pushToast('info', '已删除该学习片段（录音文件未物理删除，可按 Ctrl+Z 撤销）');
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `删除片段失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    restoreDeletedClipById: async (clipId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.restoreDeletedClip(p.projectId, clipId);
        applyAndPrune(updated);
        main.pushToast('info', '已完整恢复该学习片段、个人录音及对应音轨');
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `恢复片段失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    deleteVoiceGroupSelected: async (explicitClipId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      const clipId =
        explicitClipId ??
        (main.playMode === 'clip' && main.activeClipId ? main.activeClipId : main.selectedClipId);
      if (!clipId) {
        main.pushToast('info', '请先点击选中一个学习片段，再删除其素材组');
        return false;
      }
      const clip = p.clips.find((c) => c.clipId === clipId);
      if (!clip) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.deleteVoiceGroup(p.projectId, clip.clipId);
        applyAndPrune(updated);
        main.pushToast(
          'info',
          '已删除当前片段的人声素材组（非破坏；背景声、原始混合与原视频均保留，Ctrl+Z 可撤销）',
        );
        void api.logEvent('INFO', `voice_group 删除素材组 clipId=${clip.clipId}`);
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `删除人声素材组失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    deleteRecordingById: async (clipId, recordingId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.deleteClipRecording(p.projectId, clipId, recordingId);
        applyAndPrune(updated);
        main.pushToast('info', '已移除该个人录音版本（文件保留，可按 Ctrl+Z 撤销或在片段列表恢复）');
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `删除录音失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    restoreRecordingById: async (clipId, recordingId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.restoreClipRecording(p.projectId, clipId, recordingId);
        applyAndPrune(updated);
        main.pushToast('info', '已恢复该个人录音版本及其音轨');
        void api.logEvent('INFO', `recording 恢复软删录音 clipId=${clipId} recordingId=${recordingId}`);
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `恢复录音失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    deleteTrackById: async (trackId) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      const track = p.tracks.find((t) => t.trackId === trackId && !t.deletedAt);
      if (!track) {
        main.pushToast('info', '该音轨已不存在或已被删除');
        return false;
      }
      if (track.kind === 'background' || track.kind === 'mixed' || track.locked) {
        main.pushToast('info', '背景声音轨已锁定保护，不可删除（原始混合音频同样保留）');
        void api.logEvent('INFO', `track 删除被拒绝（背景轨/锁定轨保护） trackId=${trackId} kind=${track.kind}`);
        return false;
      }
      if (track.kind === 'recording') {
        if (!track.recordingId || !track.clipId) return false;
        return get().deleteRecordingById(track.clipId, track.recordingId);
      }
      if (track.kind === 'originalVoice') {
        pushUndo();
        main.noteEditDomain('clip');
        set({ busy: true });
        try {
          if (main.playMode === 'clip' && main.voiceSource === 'original') {
            main.exitClipMode();
          }
          const updated = await api.deleteVoiceTrack(p.projectId, track.trackId);
          applyAndPrune(updated);
          main.pushToast('info', '已移除原始人声音轨及其波形（非破坏，背景声与原视频保留，按 Ctrl+Z 撤销）');
          void api.logEvent('INFO', `track Delete 软删除原始人声轨 trackId=${track.trackId}`);
          return true;
        } catch (err) {
          rollbackLastUndoOnError();
          main.pushToast('error', `删除原始人声轨失败：${errorText(err)}`);
          return false;
        } finally {
          set({ busy: false });
        }
      }
      return false;
    },

    deleteSelectedTrack: async () => {
      const main = useAppStore.getState();
      const selectedId = main.selectedTrackId;
      if (!selectedId) {
        main.pushToast('info', '请先点击选中一条音轨再按 Delete 删除（背景声音轨受锁定保护不可删除）');
        return false;
      }
      return get().deleteTrackById(selectedId);
    },

    renameTrackById: async (trackId, label) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.renameTrack(p.projectId, trackId, label);
        applyAndPrune(updated);
        main.pushToast('info', label.trim() ? `已重命名音轨为「${label.trim()}」` : '已恢复默认音轨名称');
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `重命名失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    restoreVoiceTrack: async () => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p || get().busy) return false;
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.restoreVoiceTrack(p.projectId);
        applyAndPrune(updated);
        main.pushToast('info', '已恢复原始人声音轨');
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `恢复原始人声轨失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    updateRecordingDelayMs: async (clipId, recordingId, delayMs) => {
      const main = useAppStore.getState();
      const p = main.project;
      if (!p) return false;
      const normalized = Math.max(-2000, Math.min(2000, Math.round(delayMs)));
      pushUndo();
      main.noteEditDomain('clip');
      set({ busy: true });
      try {
        const updated = await api.updateRecordingDelay(p.projectId, clipId, recordingId, normalized);
        applyAndPrune(updated);
        main.pushToast('info', `录音延迟校准已更新为 ${normalized} ms（Ctrl+Z 可撤销）`);
        return true;
      } catch (err) {
        rollbackLastUndoOnError();
        main.pushToast('error', `保存延迟参数失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    setPendingDeleteClip: (clipId) => set({ pendingDeleteClipId: clipId }),

    resetLocalHistoryForProjectSwitch: () => {
      set({
        past: [],
        future: [],
        markPast: [],
        markFuture: [],
        markState: { stage: 'idle', pendingStart: null },
        pendingDeleteClipId: null,
      });
      unifiedUndoCoordinator.reset();
    },

    undo: async () => {
      const main = useAppStore.getState();
      const p = main.project;
      const { past, future, markPast, markFuture } = get();
      if (!p || past.length === 0 || get().busy) return false;

      const target = past[past.length - 1];
      const targetMark = markPast.length ? markPast[markPast.length - 1] : cloneMarkState(get().markState);
      const curSnap = snapshotOf(p);
      const curMark = cloneMarkState(get().markState);

      const nextPast = past.slice(0, -1);
      const nextMarkPast = markPast.slice(0, -1);
      const nextFuture = [curSnap, ...future];
      const nextMarkFuture = [curMark, ...markFuture];
      set({
        past: nextPast,
        markPast: nextMarkPast,
        future: nextFuture,
        markFuture: nextMarkFuture,
        markState: targetMark,
        busy: true,
      });

      try {
        if (!snapshotServerStateEquals(target, curSnap)) {
          const updated = await api.restoreClipState(p.projectId, target);
          applyAndPrune(updated);
        }
        main.noteEditDomain('clip');
        void api.logEvent(
          'INFO',
          targetMark.stage === 'idle' ? 'clip 撤销完成（含选段起点状态恢复）' : `clip 撤销完成恢复选段起点 start=${targetMark.pendingStart}`,
        );
        return true;
      } catch (err) {
        set({ past, future, markPast, markFuture, markState: curMark, busy: false });
        main.pushToast('error', `撤销失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    redo: async () => {
      const main = useAppStore.getState();
      const p = main.project;
      const { past, future, markPast, markFuture } = get();
      if (!p || future.length === 0 || get().busy) return false;

      const target = future[0];
      const targetMark = markFuture.length ? markFuture[0] : { stage: 'idle' as const, pendingStart: null };
      const curSnap = snapshotOf(p);
      const curMark = cloneMarkState(get().markState);

      const nextPast = [...past, curSnap];
      const nextMarkPast = [...markPast, curMark];
      const nextFuture = future.slice(1);
      const nextMarkFuture = markFuture.slice(1);
      set({
        past: nextPast,
        markPast: nextMarkPast,
        future: nextFuture,
        markFuture: nextMarkFuture,
        markState: targetMark,
        busy: true,
      });

      try {
        if (!snapshotServerStateEquals(target, curSnap)) {
          const updated = await api.restoreClipState(p.projectId, target);
          applyAndPrune(updated);
        }
        main.noteEditDomain('clip');
        void api.logEvent(
          'INFO',
          targetMark.stage === 'startSet'
            ? `clip 重做完成（恢复 C 起点 ${targetMark.pendingStart}）`
            : 'clip 重做完成',
        );
        return true;
      } catch (err) {
        set({ past, future, markPast, markFuture, markState: curMark, busy: false });
        main.pushToast('error', `重做失败：${errorText(err)}`);
        return false;
      } finally {
        set({ busy: false });
      }
    },

    canUndo: () => get().past.length > 0,
    canRedo: () => get().future.length > 0,
  };
});

// 绑定命令桥（全局 Ctrl+Z / Ctrl+Y 由 unifiedHistory 协调器按时间顺序调用 undoClip / redoClip）
commandBridge.undoClip = () => useClipStore.getState().undo();
commandBridge.redoClip = () => useClipStore.getState().redo();
commandBridge.canUndoClip = () => useClipStore.getState().canUndo();
commandBridge.canRedoClip = () => useClipStore.getState().canRedo();
commandBridge.resetProjectHistory = () => {
  useClipStore.getState().resetLocalHistoryForProjectSwitch();
};
