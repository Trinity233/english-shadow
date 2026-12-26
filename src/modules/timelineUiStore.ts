/**
 * 时间轴临时 UI 状态（工具栏弹出层、右键菜单、视口位置记忆、信息对话框）。
 * 放入独立 store 使 App 级快捷键（S 打开分离面板等）与组件解耦，并保证真全屏卸载/重挂时间轴后缩放视口不丢失。
 */

import { create } from 'zustand';
import { useAppStore } from '../store';

export interface ViewRange {
  start: number;
  end: number;
}

export interface InfoDialogData {
  title: string;
  subtitle?: string;
  rows: Array<{ label: string; value: string }>;
}

interface TimelineUiState {
  sepPanelOpen: boolean;
  moreMenuOpen: boolean;
  adjustRangeOpen: boolean;
  clipEditTargetId: string | null;
  renameTrackTargetId: string | null;
  gainPopoverTrackId: string | null;
  infoDialog: InfoDialogData | null;
  showMixedRef: boolean;
  hiddenWaveKeys: string[];
  viewRangeByProject: Record<string, ViewRange>;

  setSepPanelOpen: (open: boolean) => void;
  toggleSepPanel: () => void;
  setMoreMenuOpen: (open: boolean) => void;
  setAdjustRangeOpen: (open: boolean) => void;
  setClipEditTargetId: (id: string | null) => void;
  setRenameTrackTargetId: (id: string | null) => void;
  setGainPopoverTrackId: (id: string | null) => void;
  openInfoDialog: (data: InfoDialogData) => void;
  closeInfoDialog: () => void;
  setShowMixedRef: (v: boolean) => void;
  toggleWaveHidden: (laneKey: string) => void;
  setViewRangeForProject: (projectId: string, range: ViewRange) => void;
  closeAllPopovers: () => void;
  /** 删除音轨/片段后同步清理时间轴本地 UI 引用（隐藏波形 key、音量弹窗、重命名/边界编辑目标）。 */
  pruneTrackReferences: (validTrackIds: Set<string>, validClipIds: Set<string>) => void;
}

const LS_HIDDEN_WAVES = 'es.tl.hiddenWaveKeys.v1';

function loadHiddenWaveKeys(): string[] {
  try {
    const raw = localStorage.getItem(LS_HIDDEN_WAVES);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.filter((x) => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

function saveHiddenWaveKeys(keys: string[]): void {
  try {
    localStorage.setItem(LS_HIDDEN_WAVES, JSON.stringify(keys));
  } catch {
    // 本地存储不可用时忽略（不影响内存状态）
  }
}

export const useTimelineUiStore = create<TimelineUiState>((set, get) => ({
  sepPanelOpen: false,
  moreMenuOpen: false,
  adjustRangeOpen: false,
  clipEditTargetId: null,
  renameTrackTargetId: null,
  gainPopoverTrackId: null,
  infoDialog: null,
  showMixedRef: false,
  hiddenWaveKeys: loadHiddenWaveKeys(),
  viewRangeByProject: {},

  setSepPanelOpen: (open) => {
    if (open) {
      const layout = useAppStore.getState().layout;
      if (layout.timelineCollapsed) {
        useAppStore.getState().updateLayout({ timelineCollapsed: false }, true);
      }
    }
    set({ sepPanelOpen: open, moreMenuOpen: false, adjustRangeOpen: false });
  },

  toggleSepPanel: () => {
    get().setSepPanelOpen(!get().sepPanelOpen);
  },

  setMoreMenuOpen: (open) =>
    set({ moreMenuOpen: open, sepPanelOpen: open ? false : get().sepPanelOpen, adjustRangeOpen: false }),
  setAdjustRangeOpen: (open) =>
    set({ adjustRangeOpen: open, sepPanelOpen: open ? false : get().sepPanelOpen, moreMenuOpen: false }),
  setClipEditTargetId: (id) => set({ clipEditTargetId: id }),
  setRenameTrackTargetId: (id) => set({ renameTrackTargetId: id }),
  setGainPopoverTrackId: (id) => set({ gainPopoverTrackId: id }),
  openInfoDialog: (data) => set({ infoDialog: data, moreMenuOpen: false }),
  closeInfoDialog: () => set({ infoDialog: null }),
  setShowMixedRef: (v) => set({ showMixedRef: v }),
  toggleWaveHidden: (laneKey) => {
    const cur = get().hiddenWaveKeys;
    const next = cur.includes(laneKey) ? cur.filter((k) => k !== laneKey) : [...cur, laneKey];
    saveHiddenWaveKeys(next);
    set({ hiddenWaveKeys: next });
  },
  setViewRangeForProject: (projectId, range) =>
    set((s) => ({ viewRangeByProject: { ...s.viewRangeByProject, [projectId]: range } })),
  closeAllPopovers: () =>
    set({
      sepPanelOpen: false,
      moreMenuOpen: false,
      adjustRangeOpen: false,
      gainPopoverTrackId: null,
    }),
  pruneTrackReferences: (validTrackIds, validClipIds) => {
    const s = get();
    const nextHidden = s.hiddenWaveKeys.filter((k) => validTrackIds.has(k));
    saveHiddenWaveKeys(nextHidden);
    set({
      hiddenWaveKeys: nextHidden,
      gainPopoverTrackId:
        s.gainPopoverTrackId && validTrackIds.has(s.gainPopoverTrackId) ? s.gainPopoverTrackId : null,
      renameTrackTargetId:
        s.renameTrackTargetId && validTrackIds.has(s.renameTrackTargetId) ? s.renameTrackTargetId : null,
      clipEditTargetId:
        s.clipEditTargetId && validClipIds.has(s.clipEditTargetId) ? s.clipEditTargetId : null,
    });
  },
}));
