import { beforeEach, describe, expect, it, vi } from 'vitest';

// ---------- 纯协调器与纯快捷键模型测试（不加载 DOM） ----------
import { UnifiedUndoCoordinator, unifiedUndoCoordinator } from '../unifiedHistory';
import { SubtitleHistory, setSubtitleHistoryListener } from '../subtitleHistory';
import {
  comboFromKeyEventLike,
  detectShortcutConflict,
  normalizeComboString,
} from '../shortcutModel';
import { DEFAULT_ACTIONS, shortcutManager } from '../shortcutManager';
import type { ProjectData } from '../../types';

const flush = () => new Promise((r) => setTimeout(r, 20));

describe('UnifiedUndoCoordinator 跨域时间线撤销/重做', () => {
  it('按全局编辑时间顺序 undo，并按严格逆序 redo；新编辑清空 redo 分支', async () => {
    const c = new UnifiedUndoCoordinator();
    const order: string[] = [];
    let clipCan = true;
    let subCan = true;
    c.registerDomain('clip', {
      undo: async () => {
        order.push('undo:clip');
        return true;
      },
      redo: async () => {
        order.push('redo:clip');
        return true;
      },
      canUndo: () => clipCan,
      canRedo: () => true,
    });
    c.registerDomain('subtitle', {
      undo: async () => {
        order.push('undo:subtitle');
        return true;
      },
      redo: async () => {
        order.push('redo:subtitle');
        return true;
      },
      canUndo: () => subCan,
      canRedo: () => true,
    });

    // 交替：clip1, sub1, clip2, sub2
    c.notifyCommitted('clip');
    c.notifyCommitted('subtitle');
    c.notifyCommitted('clip');
    c.notifyCommitted('subtitle');

    expect(await c.undo()).toBe(true); // sub2
    expect(await c.undo()).toBe(true); // clip2
    expect(await c.undo()).toBe(true); // sub1
    expect(await c.undo()).toBe(true); // clip1
    expect(order).toEqual(['undo:subtitle', 'undo:clip', 'undo:subtitle', 'undo:clip']);

    expect(await c.redo()).toBe(true); // clip1
    expect(await c.redo()).toBe(true); // sub1
    expect(order.slice(-2)).toEqual(['redo:clip', 'redo:subtitle']);

    // 新编辑清空 redo 分支
    c.notifyCommitted('clip');
    expect(c.debugTokens().redo).toEqual([]);

    // 某域 canUndo=false 时跳过并撤另一域
    clipCan = false;
    subCan = true;
    c.reset();
    c.notifyCommitted('clip');
    c.notifyCommitted('subtitle');
    order.length = 0;
    expect(await c.undo()).toBe(true);
    expect(order).toEqual(['undo:subtitle']);
  });

  it('栈顶域 undo 失败时必须直接停止，绝不越权撤销更早的另一个域；并发调用防重入', async () => {
    const c = new UnifiedUndoCoordinator();
    const calls: string[] = [];
    let resolveGate: (() => void) | null = null;
    c.registerDomain('clip', {
      undo: () => {
        calls.push('undo:clip');
        return true;
      },
      redo: () => true,
      canUndo: () => true,
      canRedo: () => true,
    });
    c.registerDomain('subtitle', {
      undo: async () => {
        calls.push('undo:subtitle:attempt');
        await new Promise<void>((r) => {
          resolveGate = r;
        });
        calls.push('undo:subtitle:fail');
        return false;
      },
      redo: () => true,
      canUndo: () => true,
      canRedo: () => true,
    });
    c.notifyCommitted('clip');
    c.notifyCommitted('subtitle');

    const p1 = c.undo();
    await new Promise((r) => setTimeout(r, 5));
    const p2 = c.undo(); // 并发重入应直接返回 false，不再触发第二次 undo
    expect(await p2).toBe(false);
    resolveGate!();
    expect(await p1).toBe(false);

    expect(calls).toEqual(['undo:subtitle:attempt', 'undo:subtitle:fail']);
    expect(c.debugTokens()).toEqual({ undo: ['clip', 'subtitle'], redo: [] });
  });

  it('外部按钮触发的 undo 同步 token，协调器内部 undo 不因事件钩子重复 pop', async () => {
    const c = new UnifiedUndoCoordinator();
    let internalPops = 0;
    c.registerDomain('subtitle', {
      undo: () => {
        internalPops += 1;
        return true;
      },
      redo: () => true,
      canUndo: () => true,
      canRedo: () => true,
    });
    c.notifyCommitted('subtitle');
    c.notifyCommitted('subtitle');
    // 模拟外部按钮直接执行域 undo 一次后触发通知
    c.notifyExternalUndo('subtitle');
    expect(c.debugTokens()).toEqual({ undo: ['subtitle'], redo: ['subtitle'] });
    expect(await c.undo()).toBe(true);
    expect(internalPops).toBe(1);
    expect(c.debugTokens().undo).toEqual([]);
  });

  it('SubtitleHistory 监听器准确报告 commit/undo/redo/reset 且不破坏原快照栈', () => {
    const events: string[] = [];
    setSubtitleHistoryListener((ev) => events.push(ev));
    try {
      const h = new SubtitleHistory();
      const base = [{ id: 'c1', text: 'A', startSec: 0, endSec: 1 }];
      h.reset(base);
      h.commit(base, [{ id: 'c1', text: 'B', startSec: 0, endSec: 1 }], 'edit1');
      expect(h.canUndo()).toBe(true);
      const undone = h.undo();
      expect(undone?.cues[0].text).toBe('A');
      const redone = h.redo();
      expect(redone?.cues[0].text).toBe('B');
      expect(events).toEqual(['reset', 'commit', 'undo', 'redo']);
      h.reset([]);
      expect(events[events.length - 1]).toBe('reset');
      expect(unifiedUndoCoordinator.debugTokens().undo).toBeDefined();
    } finally {
      setSubtitleHistoryListener(null);
    }
  });
});

describe('快捷键纯模型与 shortcutManager 隔离性', () => {
  it('组合键规范化与捕获', () => {
    expect(normalizeComboString('ctrl+shift+s')).toBe('Ctrl+Shift+S');
    expect(normalizeComboString('Control+Space')).toBe('Ctrl+Space');
    expect(comboFromKeyEventLike({ key: 'Control', ctrlKey: true })).toBeNull();
    expect(comboFromKeyEventLike({ key: 'k', altKey: true })).toBe('Alt+K');
  });

  it('冲突检测：拒绝两个短按动作共用组合键，但允许长按与短按兄弟键（方向键默认）', () => {
    const acts: import('../shortcutModel').ShortcutConflictCandidate[] = [
      { actionId: 'a', label: '动作A', scope: 'player', keys: ['Space'], enabled: true, longPress: false },
      { actionId: 'b', label: '动作B', scope: 'player', keys: ['Space'], enabled: true, longPress: false },
      { actionId: 'seekL', label: '向后跳转', scope: 'player', keys: ['ArrowLeft'], enabled: true, longPress: false },
      { actionId: 'holdL', label: '长按后退', scope: 'player', keys: ['ArrowLeft'], enabled: true, longPress: true },
    ];
    expect(detectShortcutConflict(acts, 'a', ['Space'])?.conflictActionId).toBe('b');
    expect(detectShortcutConflict(acts, 'seekL', ['ArrowLeft'])).toBeNull();
    expect(detectShortcutConflict(acts, 'holdL', ['ArrowLeft'])).toBeNull();
  });

  it('shortcutManager.setKeys 深拷贝隔离，不污染 DEFAULT_ACTIONS 或恢复默认', () => {
    shortcutManager.register({
      ...DEFAULT_ACTIONS[0],
      actionId: 'test.deepCopyAction',
      keys: ['X'],
      enabled: true,
    });
    shortcutManager.setKeys('test.deepCopyAction', ['Ctrl+Alt+P']);
    expect(shortcutManager.list().find((a) => a.actionId === 'test.deepCopyAction')?.keys).toEqual(['Ctrl+Alt+P']);
    expect(DEFAULT_ACTIONS.find((a) => a.actionId === 'test.deepCopyAction')).toBeUndefined();
    shortcutManager.register({
      ...(DEFAULT_ACTIONS.find((a) => a.actionId === 'player.togglePlay') ?? DEFAULT_ACTIONS[0]),
      actionId: 'player.togglePlay',
      enabled: true,
    });
    shortcutManager.resetAllToDefaults();
    const factory = shortcutManager.getFactoryDefaultKeys('player.togglePlay');
    expect(shortcutManager.list().find((a) => a.actionId === 'player.togglePlay')?.keys).toEqual(factory);
    expect(factory).toEqual(['Space']);
  });
});

// ---------------- clipStore 起点可重做/延迟入栈测试（预 mock store 与 api） ----------------

let mockProject: ProjectData;
let mockPlayhead = 10;

const mockApplyServer = (updated: ProjectData) => {
  mockProject = updated;
};

vi.mock('../../store', () => {
  const stateFn: any = () => mockStoreState;
  stateFn.getState = () => mockStoreState;
  stateFn.setState = (patch: any) => {
    Object.assign(mockStoreState, typeof patch === 'function' ? patch(mockStoreState) : patch);
  };
  return { useAppStore: stateFn };
});

const mockStoreState: any = {
  get project() {
    return mockProject;
  },
  selectedClipId: null,
  selectedTrackId: null,
  voiceSource: 'original',
  playMode: 'full',
  activeClipId: null,
  pushToast: vi.fn(),
  noteEditDomain: vi.fn(),
  persistProjectUi: vi.fn(),
  exitClipMode: vi.fn(),
  get applyServerProjectPreservingPlayback() {
    return mockApplyServer;
  },
  logEvent: vi.fn(),
};

vi.mock('../playerController', () => ({
  getVideo: () => ({ currentTime: mockPlayhead }),
}));

vi.mock('../../api', () => ({
  api: {
    logEvent: vi.fn(async () => undefined),
    createClip: vi.fn(async (_pid: string, start: number, end: number) => {
      const clip = {
        clipId: `clip_${start}_${end}`,
        label: '测试片段',
        startSec: start,
        endSec: end,
        order: 1,
        recordings: [],
        voiceGroupDeleted: false,
      };
      mockProject = {
        ...mockProject,
        clips: [...mockProject.clips, clip],
        ui: { ...mockProject.ui, selectedClipId: clip.clipId },
      };
      return mockProject;
    }),
    restoreClipState: vi.fn(async (_pid: string, snap: any) => {
      mockProject = {
        ...mockProject,
        clips: snap.clips,
        tracks: snap.tracks,
        ui: {
          ...mockProject.ui,
          selectedClipId: snap.selectedClipId ?? null,
          activeVoice: snap.activeVoice ?? 'original',
          selectedTrackId: snap.selectedTrackId ?? null,
        },
      };
      return mockProject;
    }),
    updateRecordingDelay: vi.fn(async (_pid: string, cid: string, rid: string, delayMs: number) => {
      mockProject = {
        ...mockProject,
        clips: mockProject.clips.map((c) =>
          c.clipId === cid
            ? {
                ...c,
                recordings: c.recordings.map((r) => (r.recordingId === rid ? { ...r, delayMs } : r)),
              }
            : c,
        ),
      };
      return mockProject;
    }),
    restoreClipRecording: vi.fn(async (_pid: string, cid: string, rid: string) => {
      mockProject = {
        ...mockProject,
        clips: mockProject.clips.map((c) =>
          c.clipId === cid
            ? {
                ...c,
                voiceGroupDeleted: false,
                recordings: c.recordings.map((r) => (r.recordingId === rid ? { ...r, deletedAt: undefined } : r)),
              }
            : c,
        ),
      };
      return mockProject;
    }),
  },
  errorText: (e: unknown) => String(e),
}));

import { useClipStore } from '../clipStore';

describe('clipStore C 起点可重做、边界顺序与延迟撤销', () => {
  beforeEach(() => {
    useClipStore.getState().resetLocalHistoryForProjectSwitch();
    useClipStore.getState().resetLocalHistoryForProjectSwitch();
    mockPlayhead = 10;
    mockProject = {
      projectId: 'prj_test',
      clips: [],
      tracks: [],
      ui: { lastPlayheadSec: 10, selectedClipId: null, selectedTrackId: null, activeVoice: 'original' },
    } as unknown as ProjectData;
    mockStoreState.selectedClipId = null;
  });

  it('第一次 C 起点可 undo 撤回、Ctrl+Y 重做恢复，且先于后续边界编辑的顺序符合时间线', async () => {
    useClipStore.getState().markByCKey();
    expect(useClipStore.getState().markState).toEqual({ stage: 'startSet', pendingStart: 10 });

    expect(await useClipStore.getState().undo()).toBe(true);
    expect(useClipStore.getState().markState.stage).toBe('idle');

    expect(await useClipStore.getState().redo()).toBe(true);
    expect(useClipStore.getState().markState).toEqual({ stage: 'startSet', pendingStart: 10 });

    // 再前进播放头按第二次 C 建片段 -> undo 应回到 startSet（起点恢复）而不是直接 idle
    mockPlayhead = 25;
    useClipStore.getState().markByCKey();
    await flush();
    expect(mockProject.clips.length).toBe(1);
    expect(useClipStore.getState().markState.stage).toBe('idle');

    expect(await useClipStore.getState().undo()).toBe(true);
    expect(mockProject.clips.length).toBe(0);
    expect(useClipStore.getState().markState).toEqual({ stage: 'startSet', pendingStart: 10 });
  });

  it('手动延迟校准进入撤销栈，undo 可恢复 delayMs 原值', async () => {
    mockProject = {
      ...mockProject,
      clips: [
        {
          clipId: 'c1',
          label: 'c1',
          startSec: 10,
          endSec: 20,
          order: 1,
          recordings: [{ recordingId: 'r1', relPath: 'recordings/r1.wav', delayMs: 0, createdAt: '' }],
        } as any,
      ],
    };
    expect(await useClipStore.getState().updateRecordingDelayMs('c1', 'r1', 180)).toBe(true);
    expect(mockProject.clips[0].recordings[0].delayMs).toBe(180);
    expect(await useClipStore.getState().undo()).toBe(true);
    expect(mockProject.clips[0].recordings[0].delayMs).toBe(0);
  });
});
