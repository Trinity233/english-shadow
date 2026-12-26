/**
 * 快捷键管理器。
 *
 * 设计要点（任务书第四部分）：
 * - 快捷键绑定到 actionId，UI 与业务逻辑只识别动作；
 * - 文字输入组件处于编辑状态时，屏蔽全部应用快捷键（避免与输入冲突）；
 * - 方向键长按以 300ms 为初始阈值判定，短按在松开时触发；
 * - 作用域（scope）用于区分全局与播放器动作；
 * - 修改后立即生效（重新注册即可，无需重启）。
 */
import defaults from '../../design/shortcuts.default.json';
import { api } from '../api';

export type Scope = 'global' | 'player' | 'editor';

export interface ShortcutAction {
  actionId: string;
  label: string;
  scope: Scope;
  keys: string[];
  longPress?: boolean;
  behavior?: string;
  /** 是否已实现并启用 */
  enabled: boolean;
  /** 在文字输入组件内是否仍允许触发（如 Ctrl+S 保存字幕） */
  allowInEditable?: boolean;
  /** 实现阶段说明，用于设置页如实展示 */
  stage: string;
  handler?: () => void;
  /** 长按动作松开时的回调（用于恢复播放速度等） */
  onRelease?: () => void;
}

interface RawAction {
  actionId: string;
  label: string;
  scope: Scope;
  defaultKeys: string[];
  longPress?: boolean;
  behavior?: string;
  allowInEditable?: boolean;
}

/** 各动作的实现阶段。仅如实标注未在当前阶段启用的动作所属阶段。 */
const STAGE_OF: Record<string, string> = {
  'player.togglePlay': '阶段 1',
  'player.fullscreen': '阶段 1',
  'player.exitFullscreen': '阶段 1',
  'seek.backward': '阶段 1',
  'seek.forward': '阶段 1',
  'speed.backwardHold': '阶段 1',
  'speed.forwardHold': '阶段 1',
  'separate.run': '阶段 3',
  'clip.mark': '阶段 4',
  'record.start': '阶段 4',
  'voiceGroup.delete': '阶段 4',
  'edit.undo': '阶段 4',
  'edit.redo': '阶段 4',
  'track.prev': '阶段 4',
  'track.next': '阶段 4',
  'export.open': '阶段 7',
  'subtitle.save': '本次优化',
};

export const DEFAULT_ACTIONS: ShortcutAction[] = (defaults.actions as RawAction[]).map((raw) => ({
  actionId: raw.actionId,
  label: raw.label,
  scope: raw.scope,
  keys: [...raw.defaultKeys],
  longPress: raw.longPress,
  behavior: raw.behavior,
  allowInEditable: raw.allowInEditable === true,
  enabled: false,
  stage: STAGE_OF[raw.actionId] ?? '未排期',
}));

export function normalizeKey(key: string): string {
  if (key === ' ' || key === 'Spacebar') return 'Space';
  if (key.length === 1) return key.toUpperCase();
  return key;
}

export function comboFromEvent(event: KeyboardEvent): string {
  const parts: string[] = [];
  if (event.ctrlKey || event.metaKey) parts.push('Ctrl');
  if (event.altKey) parts.push('Alt');
  if (event.shiftKey) parts.push('Shift');
  parts.push(normalizeKey(event.key));
  return parts.join('+');
}

export function isEditable(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  return target.isContentEditable;
}

class ShortcutManager {
  private actions = new Map<string, ShortcutAction>();
  private keyMap = new Map<string, ShortcutAction[]>();
  private timers = new Map<string, number>();
  private longFired = new Set<string>();
  private listeners = new Set<() => void>();
  private thresholdMs: number = defaults.longPressThresholdMs;
  private started = false;

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  private notify(): void {
    for (const fn of this.listeners) fn();
  }

  /** 注册或覆盖一个动作；同一 actionId 重复注册会替换（拷贝 keys 防污染调用方数组）。 */
  register(action: ShortcutAction): void {
    this.actions.set(action.actionId, { ...action, keys: [...action.keys] });
    this.rebuild();
    this.notify();
  }

  /** 仅更新按键绑定（设置页修改后调用，立即生效）。 */
  setKeys(actionId: string, keys: string[]): void {
    const action = this.actions.get(actionId);
    if (!action) return;
    action.keys = [...keys];
    this.rebuild();
    this.notify();
  }

  /** 恢复所有已注册动作的出厂默认按键（不覆盖 handler/enabled 等运行时状态）。 */
  resetAllToDefaults(): void {
    for (const raw of defaults.actions as RawAction[]) {
      const current = this.actions.get(raw.actionId);
      if (current) current.keys = [...raw.defaultKeys];
    }
    this.rebuild();
    this.notify();
  }

  getFactoryDefaultKeys(actionId: string): string[] {
    const raw = (defaults.actions as RawAction[]).find((r) => r.actionId === actionId);
    return raw ? [...raw.defaultKeys] : [];
  }

  setThreshold(ms: number): void {
    this.thresholdMs = ms;
  }

  list(): ShortcutAction[] {
    return [...this.actions.values()];
  }

  /** 检测同一作用域内的按键冲突，返回冲突的 actionId 组。 */
  findConflicts(): Array<{ combo: string; actions: string[] }> {
    const seen = new Map<string, string[]>();
    for (const action of this.actions.values()) {
      for (const key of action.keys) {
        const scopeKey = `${action.scope}|${key}`;
        const bucket = seen.get(scopeKey) ?? [];
        bucket.push(action.actionId);
        seen.set(scopeKey, bucket);
      }
    }
    return [...seen.entries()]
      .filter(([, ids]) => ids.length > 1)
      .map(([scopeKey, ids]) => ({ combo: scopeKey.split('|')[1], actions: ids }));
  }

  start(): void {
    if (this.started) return;
    window.addEventListener('keydown', this.onKeyDown, true);
    window.addEventListener('keyup', this.onKeyUp, true);
    this.started = true;
  }

  stop(): void {
    if (!this.started) return;
    window.removeEventListener('keydown', this.onKeyDown, true);
    window.removeEventListener('keyup', this.onKeyUp, true);
    this.clearTimers();
    this.started = false;
  }

  private rebuild(): void {
    this.keyMap.clear();
    for (const action of this.actions.values()) {
      if (!action.enabled) continue;
      for (const key of action.keys) {
        const bucket = this.keyMap.get(key) ?? [];
        bucket.push(action);
        this.keyMap.set(key, bucket);
      }
    }
  }

  private clearTimers(): void {
    for (const timer of this.timers.values()) window.clearTimeout(timer);
    this.timers.clear();
    this.longFired.clear();
  }

  private onKeyDown = (event: KeyboardEvent): void => {
    const target = event.target;
    // 仅对 S 快捷键与 IME 组合态键记录轻量入口诊断日志（便于中文用户排查"按了没反应/输入法拦截"问题）
    if (event.key === 's' || event.key === 'S' || event.keyCode === 229) {
      const el = target as HTMLElement | null;
      void api
        .logEvent(
          'INFO',
          `shortcut keydown key=${event.key} code=${event.keyCode} editable=${isEditable(target)} activeId=${el?.id || el?.tagName || ''}`,
        )
        .catch(() => undefined);
    }
    const combo = comboFromEvent(event);
    const allMatches = this.keyMap.get(combo);

    if (isEditable(target)) {
      // 输入状态下仅放行显式声明 allowInEditable 的安全动作（如 Ctrl+S 保存字幕）与 Esc 退出编辑
      if (event.key === 'Escape' && target instanceof HTMLElement) {
        target.blur();
        return;
      }
      const allowed = allMatches?.filter((a) => a.allowInEditable === true) ?? [];
      const shortAllowed = allowed.find((a) => !a.longPress);
      if (shortAllowed) {
        event.preventDefault();
        if (!event.repeat) shortAllowed.handler?.();
      }
      return;
    }

    // 模态对话框打开期间屏蔽播放器快捷键（Esc 除外），避免确认删除时误触播放/选段
    if (event.key !== 'Escape' && document.querySelector('.es-modal-backdrop')) {
      return;
    }

    const matches = allMatches;
    if (!matches || matches.length === 0) return;

    const longAction = matches.find((a) => a.longPress);
    if (longAction) {
      event.preventDefault();
      if (event.repeat || this.timers.has(combo)) return;
      const timer = window.setTimeout(() => {
        this.timers.delete(combo);
        this.longFired.add(combo);
        longAction.handler?.();
      }, this.thresholdMs);
      this.timers.set(combo, timer);
      return;
    }

    const shortAction = matches.find((a) => !a.longPress);
    if (shortAction) {
      event.preventDefault();
      if (!event.repeat) shortAction.handler?.();
    }
  };

  private onKeyUp = (event: KeyboardEvent): void => {
    const combo = comboFromEvent(event);
    const timer = this.timers.get(combo);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      this.timers.delete(combo);
    }

    if (this.longFired.has(combo)) {
      this.longFired.delete(combo);
      const longMatches = this.keyMap.get(combo);
      const longAction = longMatches?.find((a) => a.longPress);
      longAction?.onRelease?.();
      return;
    }

    if (isEditable(event.target)) return;

    const matches = this.keyMap.get(combo);
    if (!matches) return;
    const shortAction = matches.find((a) => !a.longPress);
    // 短按动作在松开时触发（用于与长按区分）
    if (shortAction && this.hasLongSibling(combo)) {
      event.preventDefault();
      shortAction.handler?.();
    }
  };

  /** 该组合键是否存在长按动作（存在时短按改在松开时触发）。 */
  private hasLongSibling(combo: string): boolean {
    const matches = this.keyMap.get(combo);
    return !!matches?.some((a) => a.longPress);
  }
}

export const shortcutManager = new ShortcutManager();
