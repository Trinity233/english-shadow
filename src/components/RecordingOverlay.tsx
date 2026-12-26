import { AlertCircle, Mic, Square, Volume2, X } from 'lucide-react';
import { useRecordingStore } from '../modules/recordingStore';
import { api } from '../api';

const RADIUS = 58;
const CIRC = 2 * Math.PI * RADIUS;

/** 视频画面中央的 5 秒圆形倒计时动画、录音状态指示，以及明确的麦克风不可用/系统静音错误提示。 */
export function RecordingOverlay({ compact = false }: { compact?: boolean } = {}) {
  const phase = useRecordingStore((s) => s.phase);
  const countdownLeft = useRecordingStore((s) => s.countdownLeft);
  const ratio = useRecordingStore((s) => s.countdownRatio);
  const level = useRecordingStore((s) => s.level);
  const levelDb = useRecordingStore((s) => s.levelDb);
  const peakAbs = useRecordingStore((s) => s.peakAbs);
  const elapsed = useRecordingStore((s) => s.elapsedSec);
  const errorMessage = useRecordingStore((s) => s.errorMessage);
  const osStatus = useRecordingStore((s) => s.osStatus);
  const selectedDeviceId = useRecordingStore((s) => s.selectedDeviceId);
  const devices = useRecordingStore((s) => s.devices);
  const cancel = useRecordingStore((s) => s.cancelCountdown);
  const toggle = useRecordingStore((s) => s.startOrToggleByV);
  const clearError = useRecordingStore((s) => s.clearError);
  const unmuteSystemMic = useRecordingStore((s) => s.unmuteSystemMic);

  if (compact) {
    return (
      <>
        {phase === 'countdown' && (
          <div className="es-rec-compact" id="es-countdown-overlay" data-phase="countdown" data-countdown={countdownLeft} data-ratio={ratio.toFixed(3)} data-level-db={levelDb.toFixed(1)} role="status" aria-live="assertive">
            <span>倒计时 {countdownLeft}s</span>
            <button type="button" className="es-button es-button-sm" id="es-btn-cancel-recording" onClick={cancel}>取消（V）</button>
          </div>
        )}
        {phase === 'recording' && (
          <div className="es-rec-compact is-live" id="es-recording-indicator" data-phase="recording" data-elapsed={elapsed.toFixed(2)} data-level-db={levelDb.toFixed(1)} data-peak-abs={peakAbs.toFixed(5)} role="status">
            <span className="es-rec-dot" />
            <span>录音中 {elapsed.toFixed(1)}s</span>
            <button type="button" className="es-button es-button-sm" id="es-btn-stop-recording" onClick={() => void toggle()} title="提前停止录音并保存（V）"><Square size={11} /> 停止保存</button>
          </div>
        )}
        {phase === 'saving' && (
          <div className="es-rec-compact" id="es-rec-saving" data-phase="saving" role="status"><Mic size={12} /> 保存录音中…</div>
        )}
        {phase === 'idle' && errorMessage && (
          <div className="es-rec-compact is-error" id="es-rec-error-banner" role="alert">
            <AlertCircle size={12} />
            <span id="es-rec-error-text">{errorMessage}</span>
            <button type="button" className="es-button es-button-sm" onClick={clearError} title="关闭">×</button>
          </div>
        )}
        {phase === 'idle' && !errorMessage && osStatus?.available && osStatus.muted && (
          <div className="es-rec-compact is-error">
            <Volume2 size={12} />
            <button type="button" className="es-button es-button-sm" id="es-btn-unmute-mic-inline" onClick={() => void unmuteSystemMic()}>系统麦克风已静音 · 点此恢复</button>
          </div>
        )}
      </>
    );
  }

  return (
    <>
      {phase === 'countdown' && (
        <div
          className="es-rec-overlay es-rec-countdown"
          id="es-countdown-overlay"
          data-phase="countdown"
          data-countdown={countdownLeft}
          data-ratio={ratio.toFixed(3)}
          data-level-db={levelDb.toFixed(1)}
          aria-live="assertive"
        >
          <div className="es-rec-circle-wrap">
            <svg className="es-rec-ring-svg" viewBox="0 0 136 136" width="136" height="136">
              <circle cx="68" cy="68" r={RADIUS} className="es-rec-ring-track" />
              <circle
                cx="68"
                cy="68"
                r={RADIUS}
                className="es-rec-ring-progress"
                strokeDasharray={CIRC}
                strokeDashoffset={CIRC * (1 - ratio)}
                transform="rotate(-90 68 68)"
              />
            </svg>
            <span key={countdownLeft} className="es-count-number">
              {countdownLeft}
            </span>
          </div>
          <p className="es-rec-caption">准备跟读录音</p>
          <div className="es-hint" id="es-rec-target-device">
            {devices.find((d) => d.deviceId === selectedDeviceId)?.label || '系统默认麦克风'}
          </div>
          <div
            className="es-rec-level-track es-rec-cd-meter"
            id="es-cd-level-meter"
            role="progressbar"
            aria-label={`倒计时麦克风实时电平 ${levelDb.toFixed(1)} dB`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(level * 100)}
            data-level-db={levelDb.toFixed(1)}
          >
            <span className="es-rec-level-bar" style={{ width: `${Math.round(level * 100)}%` }} />
          </div>
          <div className="es-rec-cd-db es-mono">{levelDb <= -119 ? '--' : levelDb.toFixed(0)} dB</div>
          <button
            type="button"
            className="es-button es-button-sm es-rec-cancel-btn"
            id="es-btn-cancel-recording"
            onClick={cancel}
          >
            <X size={14} /> 取消（再按 V）
          </button>
        </div>
      )}

      {phase === 'recording' && (
        <div
          className="es-rec-live-pill"
          id="es-recording-indicator"
          data-phase="recording"
          data-elapsed={elapsed.toFixed(2)}
          data-level-db={levelDb.toFixed(1)}
          data-peak-abs={peakAbs.toFixed(5)}
          role="status"
        >
          <span className="es-rec-dot" />
          <span className="es-rec-live-text">录音中 {elapsed.toFixed(1)}s</span>
          <span className="es-rec-level-track" aria-label={`麦克风输入电平 ${levelDb.toFixed(1)} dB`}>
            <span className="es-rec-level-bar" style={{ width: `${Math.round(level * 100)}%` }} />
          </span>
          <button
            type="button"
            className="es-button es-button-sm"
            id="es-btn-stop-recording"
            onClick={() => toggle()}
            title="提前停止录音并保存（V）"
          >
            <Square size={14} /> 停止保存
          </button>
        </div>
      )}

      {phase === 'saving' && (
        <div className="es-rec-live-pill" id="es-rec-saving" data-phase="saving" role="status">
          <Mic size={14} /> 正在保存录音为新版本…
        </div>
      )}

      {phase === 'idle' && errorMessage && (
        <div className="es-rec-error-banner" id="es-rec-error-banner" role="alert">
          <AlertCircle size={15} className="es-warn-icon" />
          <span className="es-rec-error-text" id="es-rec-error-text">
            {errorMessage}
          </span>
          {osStatus?.available && osStatus.muted && (
            <button
              type="button"
              className="es-button es-button-sm es-button-primary"
              id="es-btn-unmute-mic-inline"
              onClick={() => {
                void unmuteSystemMic();
                void api.logEvent('INFO', 'mic 用户点击录音错误横幅「取消系统静音」');
              }}
            >
              <Volume2 size={14} /> 取消系统静音
            </button>
          )}
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            id="es-btn-dismiss-rec-error"
            aria-label="关闭录音提示"
            onClick={clearError}
          >
            <X size={14} />
          </button>
        </div>
      )}
    </>
  );
}
