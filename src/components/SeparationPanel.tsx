import { useEffect, useRef, useState } from 'react';
import { Download, ExternalLink, FolderOpen, Headphones, Loader2, Play, User, Waves, X } from 'lucide-react';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import { useSeparationStore } from '../modules/separationStore';
import { useTimelineUiStore } from '../modules/timelineUiStore';
import { formatTimecode, parseTimecode } from '../utils/format';
import { hasPlayableSeparation, sepIdOf, validateSepRange } from '../modules/separationModel';
import { formatMinuteTimecode } from '../modules/playModeModel';
import { seekTo } from '../modules/playerController';
import type { AudioSeparationPrefs } from '../types';

/**
 * 人声分离参数弹出面板（非永久常驻控制栏）。
 * 由顶部音频处理图标或 S 键打开；包含分离起止、模型、CPU/GPU 设备、精度质量、开始分离与状态进度。
 */
export function SeparationPanel() {
  const open = useTimelineUiStore((s) => s.sepPanelOpen);
  const setOpen = useTimelineUiStore((s) => s.setSepPanelOpen);
  const project = useAppStore((s) => s.project);
  const selectedClipId = useAppStore((s) => s.selectedClipId);
  const currentTime = useAppStore((s) => s.currentTime);
  const duration = useAppStore((s) => s.duration);
  const audioSources = useAppStore((s) => s.audioSources);
  const prefs = useAppStore((s) => s.settings.audioSeparation);
  const setSeparationPrefs = useAppStore((s) => s.setSeparationPrefs);
  const reloadProject = useAppStore((s) => s.reloadProject);
  const refreshAudioSources = useAppStore((s) => s.refreshAudioSources);
  const pushToast = useAppStore((s) => s.pushToast);
  const setProjectFromServer = useAppStore((s) => s.setProjectFromServer);

  const sep = useSeparationStore();

  const [startText, setStartText] = useState('00:00.0');
  const [endText, setEndText] = useState('00:30.0');
  const [versionBusy, setVersionBusy] = useState(false);
  const panelRef = useRef<HTMLDivElement | null>(null);

  const totalDur = duration || project?.source.video.durationSec || 0;
  const sepRangeStart = project?.separation.rangeStartSec ?? 0;
  const sepRangeEnd = project?.separation.rangeEndSec ?? 0;
  const separatedReady =
    hasPlayableSeparation(project?.separation) &&
    Boolean(audioSources?.background && audioSources?.voice);

  useEffect(() => {
    void sep.subscribeEvents();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!project) return;
    sep.initRange(
      project.projectId,
      totalDur,
      project.ui.lastPlayheadSec ?? currentTime,
      project.separation.rangeStartSec,
      project.separation.rangeEndSec,
    );
    void sep.refreshModelStatus();
  }, [project?.projectId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setStartText(formatTimecode(sep.rangeStart).slice(3, 10));
    setEndText(formatTimecode(sep.rangeEnd).slice(3, 10));
  }, [sep.rangeRev]); // eslint-disable-line react-hooks/exhaustive-deps

  // 外部点击 / Escape 关闭（忽略工具栏切换按钮，避免 pointerdown 先关、click 又开的乒乓问题）
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (target.closest('[data-es-popover-toggle="sep"]')) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKey, true);
    };
  }, [open, setOpen]);

  // 任务书衔接与阶段 4 联动：S / 音频处理图标打开分离面板时，若当前有选中学习片段则默认把分离区间带入该片段（仅打开瞬间带入一次，不覆盖用户后续手改）
  const prevOpenRef = useRef(false);
  useEffect(() => {
    const justOpened = open && !prevOpenRef.current;
    prevOpenRef.current = open;
    if (!justOpened || !project || sep.running) return;
    const sel = project.clips.find((c) => c.clipId === selectedClipId);
    if (sel && sel.endSec > sel.startSec) {
      useSeparationStore.getState().setRange(sel.startSec, sel.endSec, totalDur);
    }
  }, [open, project, selectedClipId, totalDur, sep.running]);

  if (!project) return null;

  const providerPref: AudioSeparationPrefs['provider'] = prefs?.provider ?? 'auto';
  const hopPref = prefs?.hopSec ?? 4;

  const commitRangeInput = () => {
    const s = parseTimecode(startText);
    const e = parseTimecode(endText);
    if (s === null || e === null) {
      pushToast('error', '时间码格式无效，示例：05:16.0 或 316.0');
      setStartText(formatTimecode(sep.rangeStart).slice(3, 10));
      setEndText(formatTimecode(sep.rangeEnd).slice(3, 10));
      return;
    }
    setStartText(formatTimecode(s).slice(3, 10));
    setEndText(formatTimecode(e).slice(3, 10));
    sep.setRange(s, e, totalDur);
  };

  const rangeCheck = validateSepRange(sep.rangeStart, sep.rangeEnd, totalDur);
  const selectedClip = project.clips.find((c) => c.clipId === selectedClipId) ?? null;
  const progress = sep.progress;
  const percent = progress ? Math.min(99.9, Math.max(0, progress.percent)) : 0;
  const etaText =
    progress && progress.etaSec != null && progress.etaSec > 0
      ? `预计剩余 ${Math.ceil(progress.etaSec)} 秒`
      : '正在估算处理时间';
  const versions = project.separation.history ?? [];
  const activeSepId = sepIdOf(project.separation.background?.relPath) ?? '';

  const handleStartClick = () => {
    if (!sep.modelStatus?.downloaded) {
      pushToast('info', '首次使用需先下载分离模型（77 MB，CC BY-SA 4.0），或导入本地 .onnx');
    }
    void sep.start();
  };

  const handleSelectVersion = async (sepId: string) => {
    if (!sepId || versionBusy) return;
    setVersionBusy(true);
    try {
      const updated = await api.selectSeparationVersion(project.projectId, sepId);
      setProjectFromServer(updated);
      await refreshAudioSources();
      await reloadProject();
      pushToast('info', '已切换到所选分离版本（所有历史分离文件均保留未覆盖）');
      void api.logEvent('INFO', `separation 切换版本（弹出面板） project=${project.projectId} sepId=${sepId}`);
    } catch (err) {
      pushToast('error', `切换分离版本失败：${errorText(err)}`);
    } finally {
      setVersionBusy(false);
    }
  };

  const runningBar = sep.running ? (
    <div className="es-sep-running" id="es-sep-running" aria-live="polite">
      <div
        className="es-progress es-sep-progress"
        id="es-sep-progress"
        role="progressbar"
        aria-label="音源分离进度"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent * 10) / 10}
      >
        <div className="es-progress-bar" style={{ width: `${percent}%` }} />
      </div>
      <span className="es-sep-progress-text" id="es-sep-progress-text">
        {sep.cancelling
          ? '正在取消分离任务…'
          : progress && progress.phase !== 'loading-model'
            ? `正在分离 ${percent.toFixed(1)}%（${progress.processedSec.toFixed(1)}/${progress.totalSec.toFixed(1)} 秒）· ${etaText}`
            : `正在初始化分离引擎（首次约 25 秒）${sep.modelMessage ? `：${sep.modelMessage}` : ''}`}
      </span>
      <button
        type="button"
        id="es-btn-cancel-separate"
        className="es-button es-button-sm"
        disabled={sep.cancelling}
        onClick={() => void sep.cancel()}
      >
        <X size={13} /> {sep.cancelling ? '正在取消…' : '取消'}
      </button>
    </div>
  ) : null;

  // 弹出层被外部点击关闭（例如去启动并行字幕任务）但分离仍在运行时，进度与取消入口不消失，
  // 以右下角浮动运行条持续展示，直到任务真实结束或用户取消（对应“后台任务可追踪、可取消”）。
  if (!open) {
    return runningBar ? (
      <div className="es-sep-floating-run" role="region" aria-label="后台分离任务运行中">
        {runningBar}
      </div>
    ) : null;
  }

  return (    <div
      ref={panelRef}
      className="es-popover es-sep-popover"
      id="es-sep-panel"
      role="group"
      aria-label="人声分离参数面板"
      data-sep-ready={separatedReady ? 'true' : 'false'}
    >
      <div className="es-popover-head">
        <span className="es-popover-title">
          <Waves size={14} /> 人声分离 / 音频处理
        </span>
        <span
          id="es-sep-model-state"
          className={`es-badge ${sep.modelStatus?.downloaded ? 'is-on' : 'is-warn'}`}
          title={sep.modelStatus?.attribution ?? ''}
        >
          {sep.modelStatus?.downloaded ? 'BandIt v2 就绪' : '模型未下载'}
        </span>
        {separatedReady && (
          <span className="es-sep-ready-dot" id="es-sep-ready-badge" role="note" title="当前已有分离结果">
            已分离 {formatMinuteTimecode(sepRangeStart)}~{formatMinuteTimecode(sepRangeEnd)}
          </span>
        )}
        <button
          type="button"
          id="es-btn-close-sep"
          className="es-icon-button es-icon-button-sm"
          aria-label="关闭分离面板"
          onClick={() => setOpen(false)}
        >
          <X size={14} />
        </button>
      </div>

      <div className="es-sep-form-row">
        <label>起点</label>
        <input
          id="es-sep-start"
          className="es-input es-sep-time-input"
          value={startText}
          aria-label="分离起点"
          title="分离起点（MM:SS.d，回车生效）"
          onChange={(e) => {
            const v = e.target.value;
            setStartText(v);
            const s = parseTimecode(v);
            const en = parseTimecode(endText);
            if (s !== null && en !== null) sep.setRange(s, en, totalDur, { keepDraft: true });
          }}
          onBlur={commitRangeInput}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitRangeInput();
          }}
          disabled={sep.running}
        />
        <label>终点</label>
        <input
          id="es-sep-end"
          className="es-input es-sep-time-input"
          value={endText}
          aria-label="分离终点"
          title="分离终点（MM:SS.d，回车生效）"
          onChange={(e) => {
            const v = e.target.value;
            setEndText(v);
            const s = parseTimecode(startText);
            const en = parseTimecode(v);
            if (s !== null && en !== null) sep.setRange(s, en, totalDur, { keepDraft: true });
          }}
          onBlur={commitRangeInput}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitRangeInput();
          }}
          disabled={sep.running}
        />
        <span className="es-sep-dur" id="es-sep-range-duration">
          {rangeCheck.ok ? `${rangeCheck.duration.toFixed(1)}s` : '区间无效'}
        </span>
      </div>

      <div className="es-sep-form-row es-sep-presets-row">
        {[30, 60, 120].map((sec) => (
          <button
            key={sec}
            type="button"
            id={`es-sep-preset-${sec}`}
            className="es-chip-btn"
            onClick={() => sep.setPresetSpan(sec, totalDur)}
            disabled={sep.running}
            title={`设为当前起点起 ${sec} 秒`}
          >
            {sec}s
          </button>
        ))}
        <button
          type="button"
          id="es-sep-preset-playhead"
          className="es-chip-btn"
          onClick={() => {
            const span = Math.max(5, sep.rangeEnd - sep.rangeStart);
            sep.setRange(currentTime, Math.min(totalDur, currentTime + span), totalDur);
          }}
          disabled={sep.running}
          title="以当前播放头为分离起点，保留当前区间长度"
        >
          从播放头
        </button>
        {selectedClip && (
          <button
            type="button"
            id="es-sep-preset-clip"
            className="es-chip-btn"
            onClick={() => sep.setRange(selectedClip.startSec, selectedClip.endSec, totalDur)}
            disabled={sep.running}
            title="填入当前选中学习片段的起止时间"
          >
            选中片段区间
          </button>
        )}
      </div>

      {separatedReady && (
        <div className="es-sep-audition-row" id="es-sep-audition-row" role="group" aria-label="分离结果独立试听">
          <span className="es-sep-audition-label">分离试听</span>
          <button
            type="button"
            id="es-sep-aud-bg"
            className="es-chip-btn"
            title="仅播放提取的背景声（不播放人声，到分离区间终点自动暂停）"
            onClick={() => {
              if (useAppStore.getState().enterStemAudition('background')) setOpen(false);
            }}
          >
            <Headphones size={13} /> 仅背景声
          </button>
          <button
            type="button"
            id="es-sep-aud-voice"
            className="es-chip-btn"
            title="仅播放提取的原始人声（不叠加背景声，到分离区间终点自动暂停）"
            onClick={() => {
              if (useAppStore.getState().enterStemAudition('voice')) setOpen(false);
            }}
          >
            <User size={13} /> 仅人声
          </button>
          <button
            type="button"
            id="es-sep-aud-mix"
            className="es-chip-btn"
            title="恢复全视频原始混合音频试听（背景与人声回到原始混合，不叠加分离轨）"
            onClick={() => {
              useAppStore.getState().exitClipMode();
              if (currentTime < sepRangeStart || currentTime > sepRangeEnd) seekTo(sepRangeStart);
              setOpen(false);
            }}
          >
            <Play size={13} /> 原始混合
          </button>
        </div>
      )}

      <div className="es-sep-select-grid">
        <label htmlFor="es-sep-model">模型</label>
        <select id="es-sep-model" className="es-select" aria-label="分离模型选择" disabled>
          <option value="bandit-v2">BandIt v2 speech（本地 ONNX）</option>
        </select>

        <label htmlFor="es-sep-provider">设备</label>
        <select
          id="es-sep-provider"
          className="es-select es-sep-select"
          aria-label="分离运行设备"
          value={providerPref}
          onChange={(e) =>
            setSeparationPrefs({ provider: e.target.value as AudioSeparationPrefs['provider'] })
          }
          disabled={sep.running}
          title="自动 = DirectML GPU 优先（失败回退 CPU）；也可强制 DirectML 或纯 CPU"
        >
          <option value="auto">自动（GPU DirectML 优先）</option>
          <option value="dml">GPU DirectML</option>
          <option value="cpu">CPU</option>
        </select>

        <label htmlFor="es-sep-hop">精度</label>
        <select
          id="es-sep-hop"
          className="es-select es-sep-select-sm"
          aria-label="分离处理精度"
          value={hopPref}
          onChange={(e) => setSeparationPrefs({ hopSec: Number(e.target.value) })}
          disabled={sep.running}
          title="步进越小重叠越多、质量越高但更慢；4s 为听评验证的默认配置"
        >
          <option value={4}>快速（步进 4s）</option>
          <option value={2}>均衡（步进 2s）</option>
          <option value={1}>高精度（步进 1s）</option>
        </select>
      </div>

      <div className="es-sep-action-row">
        {!sep.modelStatus?.downloaded && (
          <button
            type="button"
            id="es-btn-dl-sep-model"
            className="es-button es-button-sm"
            onClick={() => void sep.downloadModel()}
            disabled={sep.modelBusy || sep.running}
          >
            <Download size={13} /> 下载模型
          </button>
        )}
        {!project.source.audio && (
          <button
            type="button"
            id="es-btn-extract-audio"
            className="es-button es-button-sm"
            onClick={() => void sep.extractAudio()}
            disabled={sep.extracting || sep.running}
          >
            {sep.extracting ? '提取中…' : '提取原始音频'}
          </button>
        )}
        <button
          type="button"
          id="es-btn-separate"
          className="es-button es-button-primary"
          onClick={handleStartClick}
          disabled={sep.running || !rangeCheck.ok}
          title="对所选区间执行本地 AI 人声分离；每次生成独立版本，不覆盖旧结果"
        >
          {sep.running ? '分离中…' : separatedReady ? '开始分离（新版本）' : '开始分离'}
        </button>
      </div>

      {sep.modelMessage && !sep.running && (
        <div className="es-sep-statusline" id="es-sep-model-msg" role="status">
          {sep.modelBusy && <Loader2 size={12} className="es-spin" />}
          <span>{sep.modelMessage}</span>
          {sep.modelPercent != null && sep.modelPercent < 100 && (
            <span className="es-mono">{sep.modelPercent.toFixed(1)}%</span>
          )}
        </div>
      )}

      {runningBar}

      {rangeCheck.needLongConfirm && !sep.longConfirmed && !sep.running && (
        <div className="es-sep-statusline es-sep-warn-line" id="es-sep-long-warn">
          <span>当前区间 {Math.round(rangeCheck.duration)} 秒（超过 300 秒），耗时较长。</span>
          <button
            type="button"
            id="es-btn-confirm-long-sep"
            className="es-button es-button-sm"
            onClick={() => void sep.start({ allowLong: true })}
          >
            确认长区间分离
          </button>
        </div>
      )}

      {separatedReady && (
        <div className="es-sep-version-row">
          <label htmlFor="es-sep-version">历史版本</label>
          <select
            id="es-sep-version"
            className="es-select"
            aria-label="分离版本选择（MM:SS.d，历史版本不覆盖）"
            value={activeSepId}
            disabled={versionBusy || sep.running}
            onChange={(e) => void handleSelectVersion(e.target.value)}
          >
            <option value={activeSepId}>
              当前 {formatMinuteTimecode(sepRangeStart)}~{formatMinuteTimecode(sepRangeEnd)}
            </option>
            {versions
              .filter((v) => v.sepId !== activeSepId)
              .map((v) => (
                <option key={v.sepId} value={v.sepId}>
                  {formatMinuteTimecode(v.startSec)}~{formatMinuteTimecode(v.endSec)} · 步进{v.hopSec ?? '?'}s
                </option>
              ))}
          </select>
          <button
            type="button"
            id="es-btn-save-sep-as-clip"
            className="es-chip-btn"
            title="把当前已分离区间保存为学习片段"
            onClick={async () => {
              try {
                const updated = await api.createClip(project.projectId, sepRangeStart, sepRangeEnd);
                useAppStore.getState().applyServerProjectPreservingPlayback(updated);
                pushToast('info', '已将分离区间保存为学习片段');
              } catch (err) {
                pushToast('error', `建立学习片段失败：${errorText(err)}`);
              }
            }}
          >
            存为片段
          </button>
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            title="打开项目音频目录"
            aria-label="打开项目音频目录"
            onClick={() => useAppStore.getState().revealProject(project.projectId)}
          >
            <FolderOpen size={14} />
          </button>
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            title={`许可：CC BY-SA 4.0（${sep.modelStatus?.attribution ?? ''}）`}
            aria-label="查看模型许可"
            onClick={() =>
              void api.openExternalUrl(sep.modelStatus?.licenseUrl || 'https://creativecommons.org/licenses/by-sa/4.0/')
            }
          >
            <ExternalLink size={13} />
          </button>
        </div>
      )}
    </div>
  );
}
