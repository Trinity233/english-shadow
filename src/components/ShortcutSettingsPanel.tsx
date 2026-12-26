import { useCallback, useEffect, useRef, useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import {
  DEFAULT_ACTIONS,
  shortcutManager,
  type ShortcutAction,
} from '../modules/shortcutManager';
import {
  comboFromKeyEventLike,
  detectShortcutConflict,
  keysEqualSet,
} from '../modules/shortcutModel';

/** 设置中心「快捷键」页：查看当前/默认键位、录入自定义组合、冲突拒绝、恢复默认并立即生效。 */
export function ShortcutSettingsPanel() {
  const settings = useAppStore((s) => s.settings);
  const pushToast = useAppStore((s) => s.pushToast);
  const [actions, setActions] = useState<ShortcutAction[]>(() => shortcutManager.list());
  const [recordingId, setRecordingId] = useState<string | null>(null);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);

  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const actionsRef = useRef(actions);
  actionsRef.current = actions;
  const recordingIdRef = useRef(recordingId);
  recordingIdRef.current = recordingId;

  const refreshList = useCallback(() => {
    setActions(shortcutManager.list().map((a) => ({ ...a, keys: [...a.keys] })));
  }, []);

  useEffect(() => {
    const unsub = shortcutManager.subscribe(refreshList);
    refreshList();
    return unsub;
  }, [refreshList]);

  useEffect(() => {
    if (!recordingId) return;
    const onKeyCapture = (e: KeyboardEvent) => {
      const targetId = recordingIdRef.current;
      if (!targetId) return;
      e.preventDefault();
      e.stopPropagation();
      if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();

      if (e.key === 'Escape') {
        setRecordingId(null);
        setConflictMsg(null);
        return;
      }
      const combo = comboFromKeyEventLike(e);
      if (!combo || e.repeat) return;

      const conflict = detectShortcutConflict(actionsRef.current, targetId, [combo]);
      if (conflict) {
        setConflictMsg(conflict.message);
        return; // 保持录制状态，允许用户直接改按另一组键或 Esc 取消
      }

      shortcutManager.setKeys(targetId, [combo]);
      const curSettings = settingsRef.current;
      const nextOverrides: Record<string, string[]> = { ...(curSettings.shortcuts ?? {}) };
      const factory = shortcutManager.getFactoryDefaultKeys(targetId);
      if (keysEqualSet(factory, [combo])) delete nextOverrides[targetId];
      else nextOverrides[targetId] = [combo];

      const nextSettings = { ...curSettings, shortcuts: nextOverrides };
      useAppStore.setState({ settings: nextSettings });
      void api.saveSettings(nextSettings).catch((err) => {
        pushToast('error', `保存快捷键失败：${errorText(err)}`);
      });
      setConflictMsg(null);
      setRecordingId(null);
    };

    window.addEventListener('keydown', onKeyCapture, true);
    return () => window.removeEventListener('keydown', onKeyCapture, true);
  }, [recordingId, pushToast]);

  const resetDefaults = () => {
    shortcutManager.resetAllToDefaults();
    const cur = settingsRef.current;
    const nextSettings = { ...cur, shortcuts: {} };
    useAppStore.setState({ settings: nextSettings });
    void api
      .saveSettings(nextSettings)
      .then(() => pushToast('info', '已恢复全部默认快捷键并立即生效'))
      .catch((err) => pushToast('error', `恢复默认快捷键保存失败：${errorText(err)}`));
    setRecordingId(null);
    setConflictMsg(null);
    refreshList();
  };

  const factoryKeysOf = (actionId: string): string[] => {
    const found = shortcutManager.getFactoryDefaultKeys(actionId);
    if (found.length) return found;
    const fallback = DEFAULT_ACTIONS.find((d) => d.actionId === actionId);
    return fallback ? [...fallback.keys] : [];
  };

  return (
    <div className="es-shortcut-settings" id="es-shortcut-settings">
      <div className="es-row" style={{ justifyContent: 'space-between', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
        <span className="es-hint">点击「改键」后直接按下新的组合键即可立即生效；Esc 取消本次改键。</span>
        <button type="button" className="es-button es-button-sm" id="es-btn-reset-shortcuts" onClick={resetDefaults}>
          <RotateCcw size={13} /> 恢复默认快捷键
        </button>
      </div>

      {conflictMsg && (
        <div className="es-mic-error" id="es-shortcut-conflict-msg" role="alert" style={{ marginBottom: 8 }}>
          <span>{conflictMsg}</span>
        </div>
      )}

      <table className="es-table">
        <thead>
          <tr>
            <th>动作</th>
            <th>当前按键</th>
            <th>默认按键</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {actions.map((a) => {
            const isRecording = recordingId === a.actionId;
            const isCustom = !keysEqualSet(a.keys, factoryKeysOf(a.actionId));
            return (
              <tr key={a.actionId} data-action-id={a.actionId}>
                <td>{a.label}</td>
                <td className="es-mono">
                  {a.keys.length ? a.keys.join(' / ') : '未绑定'}
                  {isCustom && <span className="es-badge" style={{ marginLeft: 6 }}>已改</span>}
                </td>
                <td className="es-mono">{factoryKeysOf(a.actionId).join(' / ')}</td>
                <td>
                  <span className={`es-badge${a.enabled ? ' is-on' : ''}`}>
                    {a.enabled ? '已启用' : `${a.stage}实现`}
                  </span>
                </td>
                <td>
                  {a.enabled ? (
                    <button
                      type="button"
                      id={`es-shortcut-rebind-${a.actionId}`}
                      className={`es-button es-button-sm${isRecording ? ' es-button-primary' : ''}`}
                      data-recording={isRecording ? 'true' : 'false'}
                      disabled={recordingId !== null && !isRecording}
                      onClick={() => {
                        setConflictMsg(null);
                        setRecordingId(isRecording ? null : a.actionId);
                      }}
                    >
                      {isRecording ? '请按键… Esc 取消' : '改键'}
                    </button>
                  ) : (
                    <span className="es-hint">—</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      <p className="es-hint">
        文字输入组件处于编辑状态时，C/V/S/Delete/空格等播放器快捷键自动屏蔽；Ctrl+S（保存字幕）在字幕编辑输入框内仍可直接使用。
        同一组合键可分别绑定给「同一动作的长按与短按」（如方向键短按跳转、长按倍速），但不能同时绑定给两个普通动作。
        若使用中文拼音输入法，中文模式下字母可能被输入法拦截为 keyCode=229，建议切换到英文输入状态后使用单字母快捷键。
      </p>
    </div>
  );
}
