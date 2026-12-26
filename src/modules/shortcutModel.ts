/**
 * 快捷键自定义与冲突检测纯逻辑（不依赖 DOM / Zustand，可在 node vitest 直接单测）。
 *
 * 与 shortcutManager 的实际分派一致：内部 keyMap 以组合键字符串索引（不分 scope），
 * 因此两个非长按动作使用同一组合键会冲突（即使 label 上的 scope 不同）；
 * 只有「同一组合键下一个 longPress 与一个非 longPress」属于框架原生支持的长按兄弟键（如方向键短按跳转/长按倍速）。
 */

export interface ShortcutConflictCandidate {
  actionId: string;
  label: string;
  scope: string;
  keys: string[];
  enabled: boolean;
  longPress?: boolean;
  allowInEditable?: boolean;
}

export function normalizeComboString(combo: string): string {
  const parts = combo
    .split('+')
    .map((p) => p.trim())
    .filter(Boolean)
    .map((p) => {
      const lower = p.toLowerCase();
      if (lower === 'control' || lower === 'ctrl' || lower === 'meta' || lower === 'cmd') return 'Ctrl';
      if (lower === 'alt') return 'Alt';
      if (lower === 'shift') return 'Shift';
      if (lower === 'space' || lower === 'spacebar') return 'Space';
      if (p.length === 1) return p.toUpperCase();
      return p.charAt(0).toUpperCase() + p.slice(1);
    });

  const mods: string[] = [];
  for (const m of ['Ctrl', 'Alt', 'Shift']) {
    if (parts.includes(m) && !mods.includes(m)) mods.push(m);
  }
  const nonMods = parts.filter((p) => !['Ctrl', 'Alt', 'Shift'].includes(p));
  if (nonMods.length !== 1) return ''; // 纯修饰键或多个主键不构成合法单动作组合键
  return [...mods, nonMods[0]].join('+');
}

/** 从 keydown 事件构造组合键；纯修饰键与 Tab 返回 null 表示继续等待。 */
export function comboFromKeyEventLike(e: {
  key: string;
  ctrlKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  metaKey?: boolean;
}): string | null {
  if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return null;
  if (e.key === 'Tab' || e.key === 'Process' || e.key === 'Unidentified') return null;
  const parts: string[] = [];
  if (e.ctrlKey || e.metaKey) parts.push('Ctrl');
  if (e.altKey) parts.push('Alt');
  if (e.shiftKey) parts.push('Shift');
  const key = e.key === ' ' || e.key === 'Spacebar' ? 'Space' : e.key.length === 1 ? e.key.toUpperCase() : e.key;
  if (['Ctrl', 'Alt', 'Shift'].includes(key)) return null;
  return [...parts, key].join('+');
}

export interface ShortcutConflict {
  combo: string;
  conflictActionId: string;
  conflictLabel: string;
  message: string;
}

export function isAllowedLongShortPair(targetLong: boolean | undefined, otherLong: boolean | undefined): boolean {
  return Boolean(targetLong) !== Boolean(otherLong);
}

export function detectShortcutConflict(
  actions: ShortcutConflictCandidate[],
  targetActionId: string,
  candidateKeys: string[],
): ShortcutConflict | null {
  const target = actions.find((a) => a.actionId === targetActionId);
  const targetLong = target?.longPress;
  const normalizedCandidates = candidateKeys.map(normalizeComboString).filter(Boolean);

  for (const c of normalizedCandidates) {
    for (const other of actions) {
      if (!other.enabled || other.actionId === targetActionId) continue;
      for (const rawOtherKey of other.keys) {
        const otherKey = normalizeComboString(rawOtherKey);
        if (otherKey !== c) continue;
        // 仅放行一长按一短按的原生兄弟键组合
        if (isAllowedLongShortPair(targetLong, other.longPress)) continue;
        return {
          combo: c,
          conflictActionId: other.actionId,
          conflictLabel: other.label,
          message: `快捷键冲突：${c} 已被「${other.label}」占用（同一组合键不能同时绑定给两个短按动作或两个长按动作）。请换一组按键，或按 Esc 取消。`,
        };
      }
    }
  }
  return null;
}

export function keysEqualSet(a: string[], b: string[]): boolean {
  const na = a.map(normalizeComboString).filter(Boolean).sort();
  const nb = b.map(normalizeComboString).filter(Boolean).sort();
  return na.length === nb.length && na.every((v, i) => v === nb[i]);
}
