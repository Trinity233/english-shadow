import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  Film,
  Info,
  Loader2,
  LogOut,
  Maximize2,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  X,
} from 'lucide-react';
import { useExportStore } from '../modules/exportStore';
import { api } from '../api';
import { useAppStore } from '../store';
import { attachVideo, togglePlay } from '../modules/playerController';
import { audioEngine } from '../modules/audioEngine';
import { toggleFullscreen } from '../modules/windowController';
import { formatMinuteTimecode } from '../modules/playModeModel';
import { formatTimecode } from '../utils/format';
import { RecordingOverlay } from './RecordingOverlay';
import { mediaTimeToProject, projectDurationFromMedia } from '../modules/mediaTimeMap';
import { useMediaCompatStore } from '../modules/mediaCompatStore';
import { codecSummaryLine, formatProxyModeLabel } from '../modules/mediaCompatModel';
import { useRecordingStore } from '../modules/recordingStore';
import { libmpvSession } from '../modules/libmpvTransport';
import { mpvClient } from '../modules/libmpvClient';
import { playbackClock } from '../modules/playbackClock';

/**
 * 中间工作区上方：libmpv 原生视频播放区（HWND/wid 专用子窗口嵌入）。
 * - 不渲染 HTML5 `<video>`，不产生第二个主播放器或第二时钟；
 * - 原生视频子窗口只覆盖 `#es-mpv-native-stage` 矩形；
 * - 顶部状态条带与底部播放控制条均位于原生视频矩形之外（规避 Win32 airspace）；
 * - HTML 模态框、编码详情面板、错误卡片显示时自动让原生视频子窗口暂时隐藏，保证弹窗可见可点。
 */
export function VideoPlayer() {
  const videoUrl = useAppStore((s) => s.videoUrl);
  const project = useAppStore((s) => s.project);
  const playing = useAppStore((s) => s.playing);
  const fullscreen = useAppStore((s) => s.fullscreen);
  const currentTime = useAppStore((s) => s.currentTime);
  const duration = useAppStore((s) => s.duration);
  const playMode = useAppStore((s) => s.playMode);
  const auditionKind = useAppStore((s) => s.auditionKind);
  const activeClipId = useAppStore((s) => s.activeClipId);
  const exitClipMode = useAppStore((s) => s.exitClipMode);

  const mediaPhase = useMediaCompatStore((s) => s.phase);
  const sourceKind = useMediaCompatStore((s) => s.sourceKind);
  const nativeVerified = useMediaCompatStore((s) => s.nativeVerified);
  const inspection = useMediaCompatStore((s) => s.inspection);
  const nativeProbe = useMediaCompatStore((s) => s.nativeProbe);
  const proxyInfo = useMediaCompatStore((s) => s.proxyInfo);
  const proxyProgress = useMediaCompatStore((s) => s.proxyProgress);
  const proxyReason = useMediaCompatStore((s) => s.proxyReason);
  const proxyModeRequested = useMediaCompatStore((s) => s.proxyModeRequested);
  const mediaError = useMediaCompatStore((s) => s.error);
  const mediaNotice = useMediaCompatStore((s) => s.notice);
  const preferredAudioStreamIndex = useMediaCompatStore((s) => s.preferredAudioStreamIndex);
  const lastResumeMapping = useMediaCompatStore((s) => s.lastResumeMapping);
  const preferHardware = useMediaCompatStore((s) => s.preferHardware);

  const nativeStageRef = useRef<HTMLDivElement>(null);
  const [showCodecPanel, setShowCodecPanel] = useState(false);
  const [noticeDismissed, setNoticeDismissed] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const syncingRef = useRef(false);
  const lastSyncKeyRef = useRef('');

  useEffect(() => {
    setNoticeDismissed(false);
  }, [mediaNotice]);

  useEffect(() => {
    setShowCodecPanel(false);
  }, [project?.projectId]);

  // 监听 HTML 模态框/跨区浮层开关（.es-modal-backdrop 或与原生视频相交的右键菜单）：
  // 原生 HWND 子窗口绘制在 WebView2 之上，重叠浮层打开时需让原生视频暂时隐藏以免遮挡菜单
  useEffect(() => {
    const check = () => {
      const open = Boolean(
        document.querySelector('.es-modal-backdrop, [data-es-occludes-native="1"]'),
      );
      setModalOpen((prev) => (prev === open ? prev : open));
    };
    check();
    const mo = new MutationObserver(check);
    mo.observe(document.body, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, []);

  const playbackSourceClass =
    mediaPhase === 'converting'
      ? 'converting'
      : mediaPhase === 'probing_meta' || mediaPhase === 'testing_native'
        ? 'probing'
        : mediaPhase === 'failed' || mediaPhase === 'cancelled'
          ? 'unplayable'
          : sourceKind === 'proxy'
            ? 'proxy'
            : nativeVerified
              ? 'native'
              : 'probing';

  const nativeShouldBeVisible =
    Boolean(videoUrl) &&
    !modalOpen &&
    !showCodecPanel &&
    !Boolean(mediaError) &&
    playbackSourceClass !== 'converting' &&
    playbackSourceClass !== 'unplayable';

  const syncNativeRect = useCallback(
    async (force = false) => {
      const el = nativeStageRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const visible = nativeShouldBeVisible && r.width >= 4 && r.height >= 4;
      const key = `${r.left.toFixed(1)},${r.top.toFixed(1)},${r.width.toFixed(1)},${r.height.toFixed(1)},${visible}`;
      if (!force && key === lastSyncKeyRef.current) return;
      if (syncingRef.current) return;
      syncingRef.current = true;
      try {
        const info = await mpvClient.syncRect(
          {
            left: r.left,
            top: r.top,
            width: r.width,
            height: r.height,
            innerWidth: window.innerWidth,
            innerHeight: window.innerHeight,
          },
          visible,
        );
        lastSyncKeyRef.current = key;
        (window as unknown as Record<string, unknown>).__esLibmpvRectInfo = info;
      } catch (err) {
        void api.logEvent('WARN', `libmpv sync rect 失败: ${String(err)}`);
      } finally {
        syncingRef.current = false;
      }
    },
    [nativeShouldBeVisible],
  );

  // 主播放器单例挂载一次：libmpv 门面接入 audioEngine；统一由 libmpv 时钟驱动 store.currentTime/playing
  useEffect(() => {
    attachVideo(libmpvSession.facade);
    (window as unknown as Record<string, unknown>).__esLibmpvExtraDiag = () => {
      const st = useAppStore.getState();
      return {
        storeCurrentTime: st.currentTime,
        storePlaying: st.playing,
        storeDuration: st.duration,
        playMode: st.playMode,
        activeClipId: st.activeClipId,
        projectId: st.project?.projectId ?? null,
        clipsCount: st.project?.clips.length ?? 0,
        audioEngine: audioEngine.getDiagnostics(),
        nativeRectInfo: (window as unknown as Record<string, unknown>).__esLibmpvRectInfo ?? null,
      };
    };

    const unsubClock = libmpvSession.onClockTick(() => {
      if (!playbackClock.isLoaded()) return;
      const st = useAppStore.getState();
      st.setCurrentTime(mediaTimeToProject(playbackClock.getSmoothMediaTimeSec()));
      const nowPlaying = !playbackClock.isPaused() && !playbackClock.isEnded();
      if (st.playing !== nowPlaying) st.setPlaying(nowPlaying);
    });

    const unsubState = libmpvSession.onState((s) => {
      if (s.generation < playbackClock.getGeneration()) return;
      const st = useAppStore.getState();
      const discreteTimeEvents = new Set([
        'file_loaded',
        'loaded_command_done',
        'playback_restart',
        'seek_cmd',
        'pause',
        'play',
        'pause_change',
        'eof',
      ]);
      if (discreteTimeEvents.has(s.event)) {
        st.setCurrentTime(mediaTimeToProject(s.timePos));
        if (s.duration > 0) st.setDuration(projectDurationFromMedia(s.duration, s.duration));
        st.persistProjectUi(false);
      }
      if (playbackClock.isLoaded()) {
        st.setPlaying(!playbackClock.isPaused() && !playbackClock.isEnded());
      } else if (s.event === 'stopped' || s.event === 'load_error') {
        st.setPlaying(false);
      }
      if (s.event === 'load_error') {
        useMediaCompatStore.getState().handleMainVideoError({
          code: s.endFileError ?? -1,
          message: s.lastError ?? 'libmpv 播放/加载失败',
          networkState: 0,
          readyState: 0,
          videoWidth: s.videoW,
          videoHeight: s.videoH,
          currentTime: s.timePos,
          duration: s.duration,
          currentSrc: '',
          urlAtEvent: st.videoUrl,
          syntheticKind: 'libmpv_load_error',
        });
      }
    });

    audioEngine.onFrameTime = null;
    audioEngine.onPlayModeAutoChanged = (mode) => {
      useAppStore.getState().syncPlayModeFromEngine(mode);
    };
    libmpvSession.setDblClickHandler(() => {
      void toggleFullscreen();
    });

    void libmpvSession
      .ensureInitialized()
      .then(() => {
        void syncNativeRect(true);
      })
      .catch((err) => {
        void api.logEvent('ERROR', `libmpv 初始化失败: ${String(err)}`);
        useAppStore.getState().pushToast('error', `libmpv 播放引擎初始化失败：${String(err)}`);
      });

    return () => {
      unsubClock();
      unsubState();
      audioEngine.onPlayModeAutoChanged = null;
      libmpvSession.setDblClickHandler(null);
      attachVideo(null);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    void syncNativeRect(true);
  }, [videoUrl, fullscreen, modalOpen, showCodecPanel, mediaError, playbackSourceClass, syncNativeRect]);

  // ResizeObserver 覆盖分栏拖拽、侧栏收起、时间轴高度调整、布局建议应用等全部几何变化
  useEffect(() => {
    const el = nativeStageRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      void syncNativeRect(false);
    });
    ro.observe(el);
    const onResize = () => void syncNativeRect(false);
    window.addEventListener('resize', onResize);
    const timer = window.setInterval(() => void syncNativeRect(false), 200);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', onResize);
      window.clearInterval(timer);
    };
  }, [syncNativeRect]);

  // 录音 5 秒倒计时数字直接画在原生视频画面上（libmpv 原生 OSD 不受 airspace 影响）
  const recPhase = useRecordingStore((s) => s.phase);
  const countdownLeft = useRecordingStore((s) => s.countdownLeft);
  useEffect(() => {
    if (recPhase === 'countdown') {
      void mpvClient.showText(`${countdownLeft}`, 900).catch(() => undefined);
    } else {
      void mpvClient.showText('', 80).catch(() => undefined);
    }
  }, [recPhase, countdownLeft]);

  const activeClip =
    playMode === 'clip' && activeClipId
      ? project?.clips.find((c) => c.clipId === activeClipId) ?? null
      : null;

  const pct = proxyProgress ? Math.max(0, Math.min(100, proxyProgress.percent)) : 0;
  const cancelling = proxyProgress?.status === 'cancelling';

  return (
    <section className={`es-player es-player-libmpv${fullscreen ? ' is-fullscreen-player' : ''}`} aria-label="视频播放区">
      <div
        className="es-player-stage es-player-stage-libmpv"
        id="es-player-stage"
        data-playback-source={playbackSourceClass}
        data-source-kind={sourceKind}
        data-project-id={project?.projectId ?? ''}
      >
        {/* 顶部 HTML 条带：位于原生视频子窗口矩形上方，绝不与之重叠（规避 airspace） */}
        <div className="es-player-top-strip" id="es-player-top-strip">
          {project && (
            <div className={`es-player-mode-pill is-inline ${playMode === 'clip' ? 'is-clip' : 'is-full'}`} id="es-player-mode-pill" data-mode={playMode}>
              <span>
                {playMode === 'clip' && auditionKind
                  ? auditionKind === 'background'
                    ? '分离试听 · 仅背景声'
                    : '分离试听 · 仅原始人声'
                  : playMode === 'clip' && activeClip
                    ? `片段跟读 · ${formatMinuteTimecode(activeClip.startSec)}~${formatMinuteTimecode(activeClip.endSec)}`
                    : '全视频播放 · libmpv 原片'}
              </span>
              {playMode === 'clip' && (
                <button
                  type="button"
                  className="es-player-pill-btn"
                  id="es-btn-exit-clip-float"
                  onClick={() => exitClipMode()}
                >
                  <LogOut size={11} /> {auditionKind ? '退出试听' : '退出片段'}
                </button>
              )}
            </div>
          )}

          {project && videoUrl && (
            <button
              type="button"
              id="es-playback-source-badge"
              className={`es-playback-source-badge is-inline is-${playbackSourceClass}`}
              data-source-class={playbackSourceClass}
              title="查看编码详情与播放源信息（libmpv 直放原片，零自动转码）"
              onClick={() => setShowCodecPanel((v) => !v)}
            >
              {playbackSourceClass === 'proxy' || playbackSourceClass === 'native' ? (
                <CheckCircle2 size={12} />
              ) : playbackSourceClass === 'unplayable' ? (
                <AlertTriangle size={12} />
              ) : (
                <Loader2 size={12} className="es-spin" />
              )}
              <span>
                {playbackSourceClass === 'native'
                  ? '原生播放'
                  : playbackSourceClass === 'proxy'
                    ? '兼容代理播放（手动确认）'
                    : playbackSourceClass === 'converting'
                      ? '兼容代理生成中…'
                      : playbackSourceClass === 'probing'
                        ? '正在读取媒体信息…'
                        : '原生直放不可用'}
              </span>
            </button>
          )}

          {mediaNotice && !noticeDismissed && playbackSourceClass !== 'converting' && (
            <div className="es-media-notice-bar is-inline" id="es-media-notice-bar" role="status">
              <Info size={12} className="es-media-notice-icon" />
              <span className="es-media-notice-text">{mediaNotice}</span>
              <button
                type="button"
                className="es-icon-button es-icon-button-sm"
                id="es-btn-close-media-notice"
                aria-label="关闭播放提示"
                onClick={() => setNoticeDismissed(true)}
              >
                <X size={11} />
              </button>
            </div>
          )}

          <div className="es-top-strip-spacer" />

          <RecordingOverlay compact />
        </div>

        {/* 原生视频承载区：libmpv 专用子 HWND 精确覆盖 #es-mpv-native-stage */}
        <div className="es-player-video-host" id="es-player-video-host">
          <div
            id="es-mpv-native-stage"
            ref={nativeStageRef}
            className="es-mpv-native-stage"
            data-native-visible={nativeShouldBeVisible ? 'true' : 'false'}
          />

          {!videoUrl && (
            <div className="es-empty">
              <Film size={28} />
              <p>从左侧导入本地视频开始学习</p>
            </div>
          )}

          {playbackSourceClass === 'converting' && (
            <div className="es-media-compat-card" id="es-media-compat-overlay" role="status" aria-live="polite">
              <div className="es-media-compat-card-head">
                <Loader2 size={15} className="es-spin" />
                <strong id="es-compat-card-title">用户已确认生成兼容播放文件</strong>
              </div>
              {inspection && <p className="es-media-codec-line">{codecSummaryLine(inspection)}</p>}
              {proxyReason && <p className="es-media-proxy-reason" id="es-compat-reason">{proxyReason}</p>}
              <p className="es-media-proxy-mode">{formatProxyModeLabel(proxyModeRequested)}</p>
              <div
                className="es-compat-progress-track"
                id="es-compat-progress-bar"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(pct * 10) / 10}
              >
                <div className="es-compat-progress-fill" style={{ width: `${pct}%` }} />
              </div>
              <div className="es-compat-progress-stats">
                <span id="es-compat-progress-pct">{pct.toFixed(1)}%</span>
                <span>
                  已处理 {(proxyProgress?.processedSec ?? 0).toFixed(1)}s / {(proxyProgress?.totalSec ?? 0).toFixed(1)}s
                </span>
                <span id="es-compat-progress-eta">
                  {proxyProgress?.etaSec !== null && proxyProgress?.etaSec !== undefined
                    ? `预计剩余约 ${formatEtaSeconds(proxyProgress.etaSec)}`
                    : '正在估算剩余时间…'}
                </span>
              </div>
              {proxyProgress?.message && (
                <p className="es-compat-progress-msg" id="es-compat-progress-msg">{proxyProgress.message}</p>
              )}
              <div className="es-media-compat-card-foot">
                <span className="es-compat-safe-note">原始视频保持不变；导出与分离仍使用原始素材</span>
                <button
                  type="button"
                  className="es-button es-button-sm"
                  id="es-btn-media-cancel-proxy"
                  disabled={cancelling}
                  onClick={() => void useMediaCompatStore.getState().cancelCurrentProxy()}
                >
                  {cancelling ? '正在取消…' : '取消处理'}
                </button>
              </div>
            </div>
          )}

          {(playbackSourceClass === 'unplayable' || mediaError) &&
            mediaError &&
            playbackSourceClass !== 'converting' && (
              <div className="es-media-error-card" id="es-media-error-card" role="alert">
                <div className="es-media-error-head">
                  <AlertTriangle size={16} />
                  <strong id="es-media-error-title">{mediaError.title}</strong>
                </div>
                {mediaError.codecLine && <p className="es-media-codec-line">{mediaError.codecLine}</p>}
                <p className="es-media-error-detail" id="es-media-error-detail">{mediaError.detail}</p>
                {mediaError.suggestions.length > 0 && (
                  <ul className="es-media-error-tips">
                    {mediaError.suggestions.map((s, i) => (
                      <li key={i}>{s}</li>
                    ))}
                  </ul>
                )}
                <div className="es-media-error-actions">
                  <button
                    type="button"
                    className="es-button es-button-sm es-button-primary"
                    id="es-btn-media-regenerate-proxy"
                    title="手动确认启动 FFmpeg 全片转码生成兼容代理（仅作为备用，不会自动触发）"
                    onClick={() => void useMediaCompatStore.getState().regenerateProxy(true)}
                  >
                    <RefreshCw size={12} /> 手动确认生成兼容代理（转码备用）
                  </button>
                  <button
                    type="button"
                    className="es-button es-button-sm"
                    id="es-btn-media-retry-native"
                    onClick={() => void useMediaCompatStore.getState().retryNativePlayback()}
                  >
                    <RotateCcw size={12} /> 重试 libmpv 原片直放
                  </button>
                </div>
              </div>
            )}

          {showCodecPanel && inspection && (
            <div className="es-media-codec-panel is-in-host" id="es-media-codec-panel" role="dialog" aria-label="MP4 编码与播放源详情">
              <div className="es-media-codec-panel-head">
                <strong>MP4 编码与 libmpv 播放详情</strong>
                <button
                  type="button"
                  className="es-icon-button es-icon-button-sm"
                  id="es-btn-close-codec-panel"
                  aria-label="关闭编码详情"
                  onClick={() => setShowCodecPanel(false)}
                >
                  <X size={13} />
                </button>
              </div>
              <div className="es-media-codec-panel-body">
                <div className="es-codec-kv"><span>源文件</span><code>{inspection.sourceRelPath}</code></div>
                <div className="es-codec-kv"><span>文件大小</span><b>{(inspection.sourceSizeBytes / 1024 / 1024).toFixed(2)} MB</b></div>
                {inspection.probe ? (
                  <>
                    <div className="es-codec-kv"><span>容器 format_name</span><b>{inspection.probe.formatName}</b></div>
                    <div className="es-codec-kv">
                      <span>时长 / 码率</span>
                      <b>{inspection.probe.durationSec.toFixed(3)}s / {inspection.probe.bitRate ? `${(inspection.probe.bitRate / 1000).toFixed(0)} kbps` : '-'}</b>
                    </div>
                    {inspection.probe.video && (
                      <div className="es-codec-kv">
                        <span>视频编码 / 像素格式 / 分辨率</span>
                        <b>{inspection.probe.video.codecName} · {inspection.probe.video.pixFmt} · {inspection.probe.video.width}×{inspection.probe.video.height}</b>
                      </div>
                    )}
                    <div className="es-codec-kv">
                      <span>音轨数量</span>
                      <b>{inspection.probe.nbAudioStreams} 条</b>
                    </div>
                    {inspection.probe.audioStreams.length > 0 && (
                      <div className="es-codec-select-row">
                        <label htmlFor="es-media-audio-stream-select">libmpv 播放音轨（aid）</label>
                        <select
                          id="es-media-audio-stream-select"
                          className="es-select"
                          value={preferredAudioStreamIndex === null ? 'auto' : String(preferredAudioStreamIndex)}
                          onChange={(e) => {
                            const v = e.target.value;
                            void useMediaCompatStore.getState().selectAudioStream(v === 'auto' ? null : Number(v));
                          }}
                        >
                          <option value="auto">自动选择</option>
                          {inspection.probe.audioStreams.map((a) => (
                            <option key={a.index} value={String(a.index)}>
                              流 #{a.index} · {a.codecName} · {a.channels ?? '?'}声道{a.language ? ` · ${a.language}` : ''}
                            </option>
                          ))}
                        </select>
                      </div>
                    )}
                  </>
                ) : (
                  <p className="es-codec-note is-error">{inspection.probeError || 'FFprobe 元数据未取到（不影响 libmpv 尝试直放）'}</p>
                )}

                <p className="es-codec-note" id="es-codec-native-outcome">
                  播放引擎：libmpv（{libmpvSession.lastInitInfo?.mpvVersion ?? 'v0.42.0'}），解码：硬解优先（d3d11va，软解自动回退），原片直放零自动转码。HTMLVideoElement canPlayType 不再作为主链路判据。
                </p>
                {nativeProbe && (
                  <p className="es-codec-note">历史 HTML5 探测记录（仅留档）：{nativeProbe.outcome} {nativeProbe.videoWidth}×{nativeProbe.videoHeight}</p>
                )}
                {proxyInfo && (
                  <>
                    <div className="es-codec-kv"><span>当前代理模式</span><b>{formatProxyModeLabel(proxyInfo.proxyMode)}</b></div>
                    <div className="es-codec-kv"><span>代理编码参数</span><b>{proxyInfo.videoCodec}/{proxyInfo.pixelFormat}</b></div>
                    <div className="es-codec-kv"><span>时间映射 scale</span><b>{lastResumeMapping?.scale.toFixed(6) ?? '1.000000'}</b></div>
                  </>
                )}
                <div className="es-codec-panel-actions">
                  <button
                    type="button"
                    className="es-button es-button-sm"
                    id="es-btn-media-retry-native-panel"
                    onClick={() => void useMediaCompatStore.getState().retryNativePlayback()}
                  >
                    <RotateCcw size={12} /> 重新直放原片
                  </button>
                  <button
                    type="button"
                    className="es-button es-button-sm"
                    id="es-btn-media-force-proxy"
                    title="手动确认：清除代理缓存并执行 FFmpeg 全片转码（备用方案）"
                    onClick={() => void useMediaCompatStore.getState().regenerateProxy(true)}
                  >
                    <RefreshCw size={12} /> 手动生成兼容代理（转码）
                  </button>
                </div>
                <label className="es-codec-hw-check" htmlFor="es-media-prefer-hw">
                  <input
                    type="checkbox"
                    id="es-media-prefer-hw"
                    checked={preferHardware}
                    onChange={(e) => useMediaCompatStore.setState({ preferHardware: e.target.checked })}
                  />
                  若手动生成兼容代理，优先尝试硬件编码加速
                </label>
              </div>
            </div>
          )}
        </div>
      </div>

      {!fullscreen && (
        <div className="es-player-bar">
          <button
            type="button"
            id="es-btn-play"
            className="es-icon-button"
            title={playing ? '暂停（空格）' : '播放（空格）'}
            aria-label={playing ? '暂停' : '播放'}
            disabled={!videoUrl}
            onClick={() => void togglePlay()}
          >
            {playing ? <Pause size={16} /> : <Play size={16} />}
          </button>
          <span className="es-timecode" aria-label={`current-time ${formatTimecode(currentTime)}`}>
            {formatTimecode(currentTime)}
          </span>
          <span className="es-timecode-sep">/</span>
          <span className="es-timecode es-timecode-total" aria-label={`total-time ${formatTimecode(duration)}`}>
            {formatTimecode(duration)}
          </span>
          <span className="es-player-spacer" />
          <button
            type="button"
            id="es-btn-export-video"
            className="es-icon-button"
            title="导出视频（Ctrl+M）：背景声与选定人声混合，可选烧录字幕"
            aria-label="导出视频"
            onClick={() => useExportStore.getState().openModal()}
          >
            <Download size={16} />
          </button>
          <button
            type="button"
            id="es-btn-fullscreen"
            className="es-icon-button"
            title="全屏（F）"
            aria-label="全屏"
            disabled={!videoUrl}
            onClick={() => void toggleFullscreen()}
          >
            <Maximize2 size={16} />
          </button>
        </div>
      )}
    </section>
  );
}

function formatEtaSeconds(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '计算中…';
  if (sec < 60) return `${Math.max(1, Math.round(sec))} 秒`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m} 分 ${s} 秒`;
}
