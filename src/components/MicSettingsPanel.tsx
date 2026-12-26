import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Mic, Play, RefreshCw, Square, Volume2, VolumeX, XCircle } from 'lucide-react';
import { api, errorText } from '../api';
import { useRecordingStore } from '../modules/recordingStore';
import { micPeakToDb, micPeakToMeterPercent, resolveDeviceLabel } from '../modules/micModel';
import { useAppStore } from '../store';

/** 设置中心 -> 麦克风：设备枚举与切换、系统静音/输入音量控制、实时电平、真实测试录音与试听。 */
export function MicSettingsPanel() {
  const devices = useRecordingStore((s) => s.devices);
  const selectedDeviceId = useRecordingStore((s) => s.selectedDeviceId);
  const osStatus = useRecordingStore((s) => s.osStatus);
  const phase = useRecordingStore((s) => s.phase);
  const testPhase = useRecordingStore((s) => s.testPhase);
  const testLevelPercent = useRecordingStore((s) => s.testLevelPercent);
  const testLevelDb = useRecordingStore((s) => s.testLevelDb);
  const testElapsedSec = useRecordingStore((s) => s.testElapsedSec);
  const testMaxPeakAbs = useRecordingStore((s) => s.testMaxPeakAbs);
  const testMessage = useRecordingStore((s) => s.testMessage);
  const testError = useRecordingStore((s) => s.testError);
  const testResult = useRecordingStore((s) => s.testResult);
  const testWeak = useRecordingStore((s) => s.testWeak);
  const testUrl = useRecordingStore((s) => s.testUrl);
  const rawMicMode = useRecordingStore((s) => s.rawMicMode);
  const setRawMicMode = useRecordingStore((s) => s.setRawMicMode);
  const vEchoCancellation = useAppStore((s) => s.settings.audioRecording?.vEchoCancellation === true);

  const prefs = useAppStore((s) => s.settings.audioRecording);
  const setRecordingPrefs = useAppStore((s) => s.setRecordingPrefs);

  const refreshDevices = useRecordingStore((s) => s.refreshDevices);
  const refreshOsStatus = useRecordingStore((s) => s.refreshOsStatus);
  const unmuteSystemMic = useRecordingStore((s) => s.unmuteSystemMic);
  const setSelectedDeviceId = useRecordingStore((s) => s.setSelectedDeviceId);
  const startMicTest = useRecordingStore((s) => s.startMicTest);
  const stopMicTest = useRecordingStore((s) => s.stopMicTest);
  const cancelMicTest = useRecordingStore((s) => s.cancelMicTest);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [osVolSlider, setOsVolSlider] = useState<number | null>(null);
  const volDebounceRef = useRef<number | null>(null);
  const [delayDraft, setDelayDraft] = useState<string>(String(prefs?.delayMs ?? 0));

  // 挂载即初始化设备与系统状态，并轮询系统端点硬件峰值表（未在测试录音时也可实时看到说话电平）
  useEffect(() => {
    void refreshDevices().then(() => refreshOsStatus());
    const onDeviceChange = () => {
      void useRecordingStore
        .getState()
        .refreshDevices()
        .then(() => useRecordingStore.getState().refreshOsStatus());
    };
    navigator.mediaDevices?.addEventListener?.('devicechange', onDeviceChange);
    const timer = window.setInterval(() => {
      if (useRecordingStore.getState().testPhase === 'idle') {
        void useRecordingStore.getState().refreshOsStatus();
      }
    }, 400);
    return () => {
      window.clearInterval(timer);
      navigator.mediaDevices?.removeEventListener?.('devicechange', onDeviceChange);
      if (volDebounceRef.current !== null) window.clearTimeout(volDebounceRef.current);
      cancelMicTest();
      void api.logEvent('INFO', 'mic 设置面板关闭，已释放测试麦克风占用');
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setDelayDraft(String(prefs?.delayMs ?? 0));
  }, [prefs?.delayMs]);

  // 设置持久化的 processingMode 与面板开关保持一致（例如外部设置恢复或重新加载后）
  useEffect(() => {
    const persistedRaw = prefs?.processingMode === 'raw';
    if (useRecordingStore.getState().rawMicMode !== persistedRaw) {
      useRecordingStore.setState({ rawMicMode: persistedRaw });
    }
  }, [prefs?.processingMode]);

  const selectedLabel =
    devices.find((d) => d.deviceId === selectedDeviceId)?.label ??
    (selectedDeviceId === 'default' ? '系统默认麦克风（跟随 Windows）' : selectedDeviceId);

  const isRawMode = prefs?.processingMode ? prefs.processingMode === 'raw' : rawMicMode;
  const isMuted = Boolean(osStatus?.muted);
  const isFallbackEndpoint = osStatus?.matchedBy === 'fallback-default';
  const liveDb = testPhase === 'recording' ? testLevelDb : osStatus?.available ? micPeakToDb(osStatus.meterPeak) : -120;
  const livePercent = testPhase === 'recording' ? testLevelPercent : osStatus?.available ? micPeakToMeterPercent(osStatus.meterPeak) : 0;

  const deviceStateText =
    osStatus && !osStatus.available
      ? `系统端点不可用（${osStatus.errorMessage ?? '未找到录音端点'}）`
      : isFallbackEndpoint
        ? '未匹配到所选系统端点（当前显示默认端点状态）'
        : isMuted
          ? 'Windows 系统静音已开启（无法录入声音）'
          : '设备正常可用（未处于系统静音）';

  const chimeEnabled = prefs?.chimeEnabled ?? true;
  const chimeVolumePct = Math.round((prefs?.chimeVolume ?? 0.12) * 100);
  const project = useAppStore((s) => s.project);
  const bgGainValue = prefs?.defaultBgGainDb ?? project?.tracks.find((t) => t.kind === 'background' && !t.deletedAt)?.gainDb ?? 0;
  const voiceGainValue = prefs?.defaultVoiceGainDb ?? project?.tracks.find((t) => t.kind === 'originalVoice' && !t.deletedAt)?.gainDb ?? 0;

  const handleOsVolumeChange = (value: number) => {
    setOsVolSlider(value);
    if (volDebounceRef.current !== null) window.clearTimeout(volDebounceRef.current);
    volDebounceRef.current = window.setTimeout(() => {
      void useRecordingStore.getState().setSystemMicVolume(value / 100).then(() => setOsVolSlider(null));
    }, 180);
  };

  const commitDelayMs = () => {
    const n = Number(delayDraft);
    if (!delayDraft.trim() || !Number.isFinite(n)) {
      setDelayDraft(String(prefs?.delayMs ?? 0));
      return;
    }
    const clamped = Math.min(2000, Math.max(-2000, Math.round(n)));
    setDelayDraft(String(clamped));
    if (clamped !== (prefs?.delayMs ?? 0)) {
      setRecordingPrefs({ delayMs: clamped });
    }
  };

  const applyDefaultTrackGain = (kind: 'background' | 'originalVoice', gainDb: number) => {
    if (kind === 'background') setRecordingPrefs({ defaultBgGainDb: gainDb });
    else setRecordingPrefs({ defaultVoiceGainDb: gainDb });

    const p = useAppStore.getState().project;
    const track = p?.tracks.find((t) => t.kind === kind && !t.deletedAt);
    if (!p || !track) return;
    useAppStore.getState().updateTrackGainLocal(track.trackId, gainDb);
    void api
      .updateTrackGains(p.projectId, [{ trackId: track.trackId, gainDb }])
      .then((updated) => {
        useAppStore.getState().applyServerProjectPreservingPlayback(updated);
      })
      .catch((err) => {
        useAppStore.getState().pushToast('error', `保存轨道音量失败：${errorText(err)}`);
      });
  };

  return (
    <div
      className="es-mic-panel"
      id="es-mic-panel"
      role="group"
      aria-label="麦克风设置与测试"
      data-os-available={osStatus?.available ? 'true' : 'false'}
      data-os-muted={isMuted ? 'true' : 'false'}
      data-os-volume={osStatus ? osStatus.volumeScalar.toFixed(3) : ''}
      data-matched-by={osStatus?.matchedBy ?? ''}
      data-endpoint-id={osStatus?.endpointId ?? ''}
      data-test-phase={testPhase}
      data-test-peak-abs={testResult ? testResult.peakAbs.toFixed(5) : testMaxPeakAbs.toFixed(5)}
      data-test-level-db={liveDb.toFixed(1)}
    >
      {/* 1. 当前设备与系统状态 */}
      <div className="es-field">
        <span className="es-field-label">当前所选麦克风与系统端点状态</span>
        <div className="es-row">
          <Mic size={16} />
          <strong id="es-mic-current-name" className="es-mic-name" title={selectedLabel}>
            {osStatus?.name || selectedLabel || '正在检测麦克风…'}
          </strong>
          <span className="es-pane-sub" id="es-mic-device-count" role="note">
            检测到 {devices.filter((d) => d.deviceId !== 'default').length} 个物理输入设备
          </span>
        </div>
        {selectedLabel && osStatus?.name && selectedLabel !== osStatus.name && (
          <div className="es-hint" id="es-mic-selected-label-hint">
            下拉框所选：{selectedLabel}
          </div>
        )}
        <div className="es-row">
          <span
            id="es-mic-device-status"
            role="note"
            data-state={!osStatus?.available ? 'unavailable' : isMuted ? 'muted' : 'ready'}
            className={`es-badge ${isMuted || !osStatus?.available || isFallbackEndpoint ? 'is-warn' : 'is-on'}`}
          >
            {deviceStateText}
          </span>
          <button
            type="button"
            id="es-btn-refresh-mics"
            className="es-button es-button-sm"
            onClick={() => {
              void refreshDevices().then(() => refreshOsStatus());
            }}
          >
            <RefreshCw size={14} /> 重新检测设备
          </button>
        </div>
        {isFallbackEndpoint && (
          <p className="es-mic-warn" id="es-mic-endpoint-fallback" role="status" style={{ color: '#b45309' }}>
            未在系统中匹配到所选端点，当前显示默认端点状态
          </p>
        )}
      </div>

      {/* 2. 设备选择 */}
      <div className="es-field">
        <label className="es-field-label" htmlFor="es-mic-device-select">
          选择输入设备
        </label>
        <div className="es-row">
          <select
            id="es-mic-device-select"
            className="es-select"
            value={selectedDeviceId}
            disabled={testPhase !== 'idle'}
            onChange={(e) => {
              setSelectedDeviceId(e.target.value);
              void refreshDevices().then(() => refreshOsStatus());
            }}
          >
            <option value="default">系统默认麦克风（跟随 Windows）</option>
            {devices
              .filter((d) => d.deviceId !== 'default')
              .map((d) => (
                <option key={d.deviceId} value={d.deviceId}>
                  {d.label}
                </option>
              ))}
            {selectedDeviceId !== 'default' && !devices.some((d) => d.deviceId === selectedDeviceId) && (
              <option value={selectedDeviceId}>已保存的设备（当前未在线，测试时将回退默认）</option>
            )}
          </select>
        </div>
        {devices.length > 0 && (
          <ul className="es-hint es-mic-device-list" id="es-mic-device-list" aria-label="已识别的麦克风列表">
            {devices.map((d) => (
              <li key={d.deviceId}>
                {d.deviceId === selectedDeviceId ? '▸ ' : ''}
                {d.label}
                {d.deviceId === 'default' ? '（系统默认入口）' : ''}
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* 3. 系统级静音与输入音量（作用于当前下拉框所选端点） */}
      <div className="es-field es-mic-os-box">
        <span className="es-field-label">系统输入音量与静音状态（当前所选 Windows 端点）</span>
        <div className="es-row">
          <span id="es-mic-os-muted" role="note" className="es-mono">
            系统静音：{osStatus?.available ? (isMuted ? '是（静音中）' : '否') : '未知'}
          </span>
          {isMuted ? (
            <button
              type="button"
              id="es-btn-unmute-system-mic"
              className="es-button es-button-primary"
              onClick={() => void unmuteSystemMic()}
            >
              <Volume2 size={14} /> 取消系统静音
            </button>
          ) : (
            <button
              type="button"
              id="es-btn-mute-system-mic"
              className="es-button"
              disabled={!osStatus?.available}
              onClick={() => {
                const deviceName = resolveDeviceLabel(devices, selectedDeviceId);
                void api.setMicOsState({ muted: true, deviceName }).then((st) => {
                  useRecordingStore.setState({ osStatus: st });
                  void refreshOsStatus();
                  void api.logEvent('INFO', 'mic 用户点击开启系统静音（测试静音保护）');
                });
              }}
            >
              <VolumeX size={14} /> 开启系统静音
            </button>
          )}
        </div>
        <div className="es-row">
          <span>输入音量</span>
          <input
            type="range"
            id="es-mic-os-volume"
            min={0}
            max={100}
            step={1}
            value={osVolSlider ?? (osStatus ? Math.round(osStatus.volumeScalar * 100) : 50)}
            disabled={!osStatus?.available}
            aria-label="系统麦克风输入音量"
            onChange={(e) => handleOsVolumeChange(Number(e.target.value))}
          />
          <span id="es-mic-os-volume-val" className="es-mono">
            {osVolSlider ?? (osStatus ? Math.round(osStatus.volumeScalar * 100) : 0)}%
          </span>
        </div>
        {isMuted && (
          <p className="es-mic-warn" id="es-mic-muted-hint">
            提示：当前所选 Windows 端点静音开关处于开启状态（部分笔记本还有 F4 等功能键麦克风静音灯）。
            系统静音时任何软件录到的都是无声底噪。点击上方「取消系统静音」即可恢复输入。
          </p>
        )}
      </div>

      <label className="es-hint es-row es-mic-raw-label" style={{ cursor: 'pointer' }} htmlFor="es-mic-raw-mode">
        <input
          type="checkbox"
          id="es-mic-raw-mode"
          checked={isRawMode}
          disabled={testPhase !== 'idle'}
          onChange={(e) => setRawMicMode(e.target.checked)}
        />
        原始采集模式（关闭回声消除/降噪/自动增益；设置测试与 V 键跟读统一生效）
      </label>
      <label className="es-hint es-row es-mic-raw-label" style={{ cursor: 'pointer' }} htmlFor="es-mic-v-aec">
        <input
          type="checkbox"
          id="es-mic-v-aec"
          checked={vEchoCancellation}
          onChange={(e) => useAppStore.getState().setRecordingPrefs({ vEchoCancellation: e.target.checked })}
          disabled={isRawMode}
        />
        跟读录音开启回声消除 AEC（默认关闭：背景伴读时开 AEC 会抑制跟读人声；开启后保留降噪与自动增益）
      </label>

      {/* 3b. 提示音与全局默认录音参数（持久化到 settings.audioRecording） */}
      <div className="es-field es-mic-prefs-box" id="es-mic-prefs-box" role="group" aria-label="提示音与默认录音参数">
        <span className="es-field-label">提示音与默认录音参数</span>
        <label className="es-hint es-row" style={{ cursor: 'pointer' }} htmlFor="es-set-chime-enabled">
          <input
            type="checkbox"
            id="es-set-chime-enabled"
            checked={chimeEnabled}
            onChange={(e) => setRecordingPrefs({ chimeEnabled: e.target.checked })}
          />
          开启倒计时与开录提示音
        </label>
        <div className="es-row">
          <label className="es-hint" htmlFor="es-set-chime-volume">提示音量</label>
          <input
            type="range"
            id="es-set-chime-volume"
            min={0}
            max={100}
            step={1}
            value={chimeVolumePct}
            disabled={!chimeEnabled}
            onChange={(e) => setRecordingPrefs({ chimeVolume: Number(e.target.value) / 100 })}
          />
          <span id="es-set-chime-volume-val" className="es-mono">{chimeVolumePct}%</span>
        </div>
        <div className="es-row">
          <label className="es-hint" htmlFor="es-set-default-delay-ms">新录音默认延迟（ms）</label>
          <input
            type="number"
            id="es-set-default-delay-ms"
            min={-2000}
            max={2000}
            step={10}
            value={delayDraft}
            onChange={(e) => setDelayDraft(e.target.value)}
            onBlur={commitDelayMs}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                commitDelayMs();
              }
            }}
          />
        </div>
        <div className="es-hint" id="es-set-default-delay-hint">
          仅作为新录音初始延迟，已有录音在左侧片段列表逐条校准（范围 -2000 ~ 2000 ms，失焦或回车保存）
        </div>
        <div className="es-row">
          <label className="es-hint" htmlFor="es-set-default-bg-gain">默认背景声音量</label>
          <input
            type="range"
            id="es-set-default-bg-gain"
            min={-60}
            max={12}
            step={1}
            value={bgGainValue}
            onChange={(e) => applyDefaultTrackGain('background', Number(e.target.value))}
          />
          <span id="es-set-default-bg-gain-val" className="es-mono">{bgGainValue} dB</span>
        </div>
        <div className="es-row">
          <label className="es-hint" htmlFor="es-set-default-voice-gain">默认原始人声音量</label>
          <input
            type="range"
            id="es-set-default-voice-gain"
            min={-60}
            max={12}
            step={1}
            value={voiceGainValue}
            onChange={(e) => applyDefaultTrackGain('originalVoice', Number(e.target.value))}
          />
          <span id="es-set-default-voice-gain-val" className="es-mono">{voiceGainValue} dB</span>
        </div>
      </div>

      {/* 4. 实时输入电平 */}
      <div className="es-field">
        <span className="es-field-label">实时输入电平（{testPhase === 'recording' ? '录音流实时峰值' : '当前端点实时峰值'}）</span>
        <div className="es-row">
          <div
            className="es-mic-level-meter"
            id="es-mic-live-level"
            role="progressbar"
            aria-label={`实时输入电平 ${liveDb.toFixed(1)} dB`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={livePercent}
            data-level-percent={livePercent}
          >
            <div
              className={`es-mic-level-fill${livePercent >= 92 ? ' is-hot' : ''}`}
              style={{ width: `${livePercent}%` }}
            />
          </div>
          <span id="es-mic-live-db" className="es-mono es-mic-db-text">
            {liveDb <= -119 ? '-∞' : liveDb.toFixed(1)} dB
          </span>
        </div>
      </div>

      {/* 5. 测试录音与试听 */}
      <div className="es-field">
        <span className="es-field-label">独立测试录音与试听（不影响学习片段录音版本）</span>
        <div className="es-row">
          {testPhase === 'recording' ? (
            <button
              type="button"
              id="es-btn-mic-test"
              className="es-button es-button-primary"
              onClick={() => stopMicTest()}
            >
              <Square size={14} /> 停止并生成录音
            </button>
          ) : (
            <button
              type="button"
              id="es-btn-mic-test"
              className="es-button es-button-primary"
              disabled={testPhase !== 'idle' || phase !== 'idle'}
              onClick={() => void startMicTest()}
            >
              <Mic size={14} /> 开始测试录音
            </button>
          )}
          {(testPhase === 'recording' || testPhase === 'starting') && (
            <button
              type="button"
              id="es-btn-mic-test-cancel"
              className="es-button"
              onClick={() => cancelMicTest()}
            >
              取消本次测试
            </button>
          )}
          {testPhase === 'saving' && <span className="es-hint">正在转换为 48kHz WAV 并校验峰值…</span>}
        </div>

        <div
          id="es-mic-test-status"
          role="note"
          className="es-hint"
          data-phase={testPhase}
          data-test-weak={testResult ? (testWeak ? 'true' : 'false') : ''}
        >
          {testPhase === 'recording'
            ? `正在录音 ${testElapsedSec.toFixed(1)}s · 请对着麦克风说话，电平条应有明显跳动`
            : '选择设备后点击「开始测试录音」，说几句话（建议 3~5 秒），点击「停止并生成录音」，随后自动回放刚录的真实音频。'}
        </div>

        {testError && (
          <div className="es-mic-error" id="es-mic-test-error" role="alert">
            <XCircle size={14} /> <span>{testError}</span>
          </div>
        )}

        {testResult && (
          <div
            className="es-mic-test-result"
            id="es-mic-test-result"
            role="note"
            data-duration={testResult.durationSec.toFixed(3)}
            data-peak-abs={testResult.peakAbs.toFixed(5)}
            data-peak-db={testResult.peakDb.toFixed(1)}
            data-sr={testResult.sampleRate}
            data-ch={testResult.channels}
            data-size={testResult.sizeBytes}
            data-weak={testWeak ? 'true' : 'false'}
          >
            <div className="es-mic-test-summary">
              {!testWeak ? <CheckCircle2 size={14} /> : <AlertTriangle size={14} />}
              <span>{testMessage}</span>
            </div>
            <div className="es-hint es-mono es-mic-wav-path">{testResult.wavPath}</div>
            {testUrl && (
              <div className="es-mic-playback-row">
                <audio
                  ref={audioRef}
                  key={testUrl}
                  id="es-mic-test-player"
                  src={testUrl}
                  controls
                  autoPlay
                  preload="auto"
                  onLoadedMetadata={(e) => {
                    void api.logEvent('INFO', `mic 试听 WAV 元数据加载成功 duration=${e.currentTarget.duration.toFixed(2)}s readyState=${e.currentTarget.readyState}`);
                  }}
                  onError={(e) => {
                    void api.logEvent('ERROR', `mic 试听 WAV 加载失败 code=${e.currentTarget.error?.code ?? 0} src=${testUrl}`);
                  }}
                  onPlay={() => {
                    void api.logEvent('INFO', 'mic 测试录音回放开始（audio.play）');
                  }}
                  onTimeUpdate={(e) => {
                    const el = e.currentTarget;
                    if (el.dataset.provedPlay !== '1' && el.currentTime >= 0.5) {
                      el.dataset.provedPlay = '1';
                      void api.logEvent(
                        'INFO',
                        `mic 测试录音真实回放推进确认 currentTime=${el.currentTime.toFixed(2)}s duration=${el.duration.toFixed(2)}s`,
                      );
                    }
                  }}
                  onEnded={() => {
                    void api.logEvent('INFO', 'mic 测试录音回放自然结束 ended');
                  }}
                />
                <button
                  type="button"
                  id="es-btn-mic-test-replay"
                  className="es-button es-button-sm"
                  onClick={() => {
                    if (audioRef.current) {
                      audioRef.current.currentTime = 0;
                      void audioRef.current.play().catch((err) =>
                        api.logEvent('WARN', `mic 手动点击试听播放失败：${String(err)}`),
                      );
                    }
                  }}
                >
                  <Play size={14} /> 重新试听
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
