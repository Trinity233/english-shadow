/**
 * 统一后台任务前端状态 store：
 * - 订阅后端 `task://state`（全模块共用同一生命周期与状态机：queued/running/cancelling/cancelled/completed/failed）；
 * - 取消时先立即（同步）切换为 `cancelling` 显示“正在取消…”，再异步发 `cancel_task(taskId, uiClickMs)`；
 * - 防重复提交：已进入 cancelling 或终态的任务再次点击取消为幂等 no-op；
 * - 状态合并保护：本地已进入终态的任务不会被乱序到达的非终态事件回退状态（处理取消与完成竞争）；
 * - 上报真实测量时延（UI 点击→界面状态切换、UI 点击→后端接收）到 app.log，与工作进程停止时延通过 taskId 关联。
 */

import { create } from 'zustand';
import { listen } from '@tauri-apps/api/event';
import { api } from '../api';
import type { BackgroundTaskInfo, TaskStatus } from '../types';

export function isTerminalTaskStatus(s: TaskStatus): boolean {
  return s === 'cancelled' || s === 'completed' || s === 'failed';
}

export function mergeTaskInfo(prev: BackgroundTaskInfo | undefined, incoming: BackgroundTaskInfo): BackgroundTaskInfo {
  if (!prev) return incoming;
  // 终态不可被非终态覆盖（防乱序事件把已完成任务显示回 running/cancelling）
  if (isTerminalTaskStatus(prev.status) && !isTerminalTaskStatus(incoming.status)) {
    return prev;
  }
  // 两边同为终态时，保留已确认的 cancelled（避免 worker 超时强杀后的 failed 事件覆盖取消语义）
  if (prev.status === 'cancelled' && incoming.status === 'failed') {
    return prev;
  }
  return incoming;
}

interface TaskStoreState {
  tasks: Record<string, BackgroundTaskInfo>;
  lastUiFeedbackMs: Record<string, number>;
  subscribed: boolean;

  subscribe: () => Promise<void>;
  upsert: (info: BackgroundTaskInfo) => void;
  cancelTask: (taskId: string) => Promise<BackgroundTaskInfo | null>;
  activeOfKind: (kind: string, projectId?: string | null) => BackgroundTaskInfo | null;
  clearFinishedForProject: (projectId: string) => void;
}

let eventsBound = false;

export const useTaskStore = create<TaskStoreState>((set, get) => ({
  tasks: {},
  lastUiFeedbackMs: {},
  subscribed: false,

  subscribe: async () => {
    if (eventsBound) return;
    eventsBound = true;
    set({ subscribed: true });
    await listen<BackgroundTaskInfo>('task://state', (ev) => {
      const p = ev.payload;
      if (p && typeof p.taskId === 'string') {
        get().upsert(p);
      }
    }).catch(() => {
      eventsBound = false;
    });
    try {
      const list = await api.listBackgroundTasks();
      for (const item of list) get().upsert(item);
    } catch {
      // 后端尚未就绪时忽略首次快照失败，后续事件会驱动更新
    }
  },

  upsert: (info) => {
    set((s) => ({ tasks: { ...s.tasks, [info.taskId]: mergeTaskInfo(s.tasks[info.taskId], info) } }));
  },

  cancelTask: async (taskId) => {
    if (!taskId) return null;
    await get().subscribe();
    const before = get().tasks[taskId];
    if (before && (before.status === 'cancelling' || isTerminalTaskStatus(before.status))) {
      return before; // 幂等：不重复提交取消
    }
    const uiClickMs = Date.now();
    const perfStart = performance.now();

    // 第一步：同步更新 UI（立即显示“正在取消…”）
    if (before) {
      get().upsert({
        ...before,
        status: 'cancelling',
        stage: 'cancelling',
        message: '正在取消任务…',
      });
    }
    // 以 React/zustand 状态提交后的 microtask 结束时刻近似界面提交耗时（并发送后端渲染）
    const uiFeedbackMs = Math.round((performance.now() - perfStart) * 100) / 100;
    set((s) => ({ lastUiFeedbackMs: { ...s.lastUiFeedbackMs, [taskId]: uiFeedbackMs } }));
    void api.logEvent('INFO', `task=${taskId} ui_cancel_feedback_ms=${uiFeedbackMs} status=cancelling`);

    try {
      const info = await api.cancelTask(taskId, uiClickMs);
      get().upsert(info);
      return get().tasks[taskId] ?? info;
    } catch (err) {
      void api.logEvent('WARN', `task=${taskId} cancel_task 调用失败：${String(err).slice(0, 200)}`);
      // 若调用失败且当前仍显示 cancelling 而后端未确认，保留 cancelling 由后端真实终态事件纠正（绝不伪造已取消）
      throw err;
    }
  },

  activeOfKind: (kind, projectId) => {
    const all = Object.values(get().tasks);
    const candidates = all.filter(
      (t) =>
        t.kind === kind &&
        (projectId === undefined || projectId === null || t.projectId === projectId) &&
        !isTerminalTaskStatus(t.status),
    );
    candidates.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
    return candidates[0] ?? null;
  },

  clearFinishedForProject: (projectId) => {
    set((s) => {
      const next = { ...s.tasks };
      for (const [k, t] of Object.entries(next)) {
        if (t.projectId === projectId && isTerminalTaskStatus(t.status)) delete next[k];
      }
      return { tasks: next };
    });
  },
}));
