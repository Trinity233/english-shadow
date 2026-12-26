import { useEffect } from 'react';
import { AlertCircle, CheckCircle2, Download, Film, FolderOpen, Loader2, X } from 'lucide-react';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import { useExportStore } from '../modules/exportStore';
import { formatEtaText, formatMinuteTime, summarizeReplacementPlan } from '../modules/exportModel';
import '../styles/export7.css';

export function ExportModal() {
  const modalOpen = useExportStore((s) => s.modalOpen);
  const preview = useExportStore((s) => s.preview);
  const status = useExportStore((s) => s.status);
  const exportMode = useExportStore((s) => s.exportMode);
  const selectedExportClipId = useExportStore((s) => s.selectedExportClipId);
  const clipVoiceKey = useExportStore((s) => s.clipVoiceKey);
  const exportSubtitleFile = useExportStore((s) => s.exportSubtitleFile);
  const burnSubtitles = useExportStore((s) => s.burnSubtitles);
  const outputDir = useExportStore((s) => s.outputDir);
  const clipVoiceMap = useExportStore((s) => s.clipVoiceMap);
  const loadingPreview = useExportStore((s) => s.loadingPreview);
  const closeModal = useExportStore((s) => s.closeModal);
  const setExportMode = useExportStore((s) => s.setExportMode);
  const setSelectedExportClipId = useExportStore((s) => s.setSelectedExportClipId);
  const setClipVoiceKey = useExportStore((s) => s.setClipVoiceKey);
  const setExportSubtitleFile = useExportStore((s) => s.setExportSubtitleFile);
  const setBurnSubtitles = useExportStore((s) => s.setBurnSubtitles);
  const setOutputDir = useExportStore((s) => s.setOutputDir);
  const setClipVoice = useExportStore((s) => s.setClipVoice);
  const startExport = useExportStore((s) => s.startExport);
  const cancelExport = useExportStore((s) => s.cancelExport);
  const cancelling = useExportStore((s) => s.cancelling);

  useEffect(() => {
    useExportStore.getState().subscribeEvents();
  }, []);

  useEffect(() => {
    if (!modalOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        e.preventDefault();
        closeModal();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [modalOpen, closeModal]);

  if (!modalOpen) return null;

  const running = status.status === 'running';
  const plan = preview ? summarizeReplacementPlan(preview, clipVoiceMap) : null;
  const fpsText = preview ? String(Number(preview.fps.toFixed(2))) : '-';

  const singleClip = preview?.clips.find((c) => c.clipId === selectedExportClipId) ?? null;
  const singleClipIdx = singleClip && preview ? preview.clips.findIndex((c) => c.clipId === singleClip.clipId) : -1;
  const singleDuration = singleClip ? Math.max(0, singleClip.endSec - singleClip.startSec) : 0;
  const voiceChoiceLabel = (() => {
    if (!singleClip) return '-';
    if (!preview?.separation.ready) return '原始混合音频（未分离区间）';
    if (clipVoiceKey && clipVoiceKey !== 'original') {
      const rec = singleClip.recordings.find((r) => r.recordingId === clipVoiceKey);
      if (rec) return `背景声 + 个人录音（${rec.label}，替代原人声）`;
    }
    return preview?.separation.ready ? '背景声 + 原始人声（未替换录音）' : '原始混合音频';
  })();

  // 文件名预览：与后端规则一致（项目文件夹/名称清洗后的基础名）
  const baseFolder = preview
    ? (preview.videoName.replace(/\.[^.]+$/, '') || 'Video')
    : 'Video';
  const singleExpectedName =
    singleClip && singleClipIdx >= 0
      ? `${baseFolder}_Clip_${String(singleClipIdx + 1).padStart(3, '0')}.mp4`
      : '';

  return (
    <div className="es-modal-backdrop" onClick={closeModal}>
      <div
        className="es-modal es-exp-modal"
        id="es-export-modal"
        role="dialog"
        aria-modal="true"
        aria-label="导出视频"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="es-modal-head">
          <h2>
            <Film size={16} className="es-exp-title-icon" />
            导出视频
          </h2>
          <div className="es-exp-head-right">
            {running && (
              <span className="es-exp-badge es-exp-badge-running">
                <Loader2 size={14} className="es-exp-spin" />
                正在导出
              </span>
            )}
            {status.status === 'done' && (
              <span className="es-exp-badge es-exp-badge-done">
                <CheckCircle2 size={14} />
                已完成
              </span>
            )}
            {status.status === 'error' && (
              <span className="es-exp-badge es-exp-badge-error">
                <AlertCircle size={14} />
                导出失败
              </span>
            )}
            <button
              type="button"
              id="es-btn-close-export-modal"
              className="es-exp-icon-btn"
              title="关闭（后台任务不会中断）"
              onClick={closeModal}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="es-modal-body es-exp-body">
          {!preview && loadingPreview && <div className="es-hint">正在读取项目导出配置…</div>}
          {!preview && !loadingPreview && <div className="es-hint">请先打开一个项目后再导出视频。</div>}

          {preview && (
            <>
              <section className="es-exp-card">
                <div className="es-exp-card-title">基本信息</div>
                <div className="es-exp-info-grid">
                  <span>源视频</span>
                  <strong title={preview.videoPath}>{preview.videoName}</strong>
                  <span>完整时长</span>
                  <strong>{formatMinuteTime(preview.durationSec)}</strong>
                  <span>分辨率</span>
                  <strong>{preview.width} × {preview.height}</strong>
                  <span>帧率</span>
                  <strong>{fpsText} fps</strong>
                  <span>画面编码</span>
                  <strong>
                    {exportMode === 'clip'
                      ? 'H.264 精确裁剪重编码（按帧解码裁剪，保持原分辨率与比例）'
                      : burnSubtitles
                        ? 'H.264 重新编码烧录字幕（保持原分辨率与帧率）'
                        : '直接复制原视频流（无损画质与帧率）'}
                  </strong>
                  <span>音频编码</span>
                  <strong>AAC 192kbps · 48kHz</strong>
                </div>
              </section>

              <section className="es-exp-card">
                <div className="es-exp-card-title">导出范围</div>
                <div className="es-exp-mode-row" style={{ display: 'flex', gap: 18, margin: '6px 0 10px' }}>
                  <label className="es-exp-check-row" style={{ margin: 0 }}>
                    <input
                      id="es-export-mode-full"
                      type="radio"
                      name="es-export-mode"
                      checked={exportMode === 'full'}
                      disabled={running}
                      onChange={() => setExportMode('full')}
                    />
                    <span>完整视频导出</span>
                  </label>
                  <label className="es-exp-check-row" style={{ margin: 0 }}>
                    <input
                      id="es-export-mode-clip"
                      type="radio"
                      name="es-export-mode"
                      checked={exportMode === 'clip'}
                      disabled={running}
                      onChange={() => setExportMode('clip')}
                    />
                    <span>学习片段导出</span>
                  </label>
                </div>

                {exportMode === 'clip' && (
                  <div id="es-export-clip-panel">
                    {preview.clips.length === 0 ? (
                      <div className="es-hint" id="es-export-no-clips-hint">
                        当前项目暂无学习片段，请先用 C 键建立学习片段或切换回「完整视频导出」。
                      </div>
                    ) : (
                      <>
                        <label className="es-field-label" htmlFor="es-export-clip-select">选择学习片段</label>
                        <select
                          id="es-export-clip-select"
                          className="es-exp-select"
                          style={{ width: '100%', marginBottom: 8 }}
                          value={selectedExportClipId ?? ''}
                          disabled={running}
                          onChange={(e) => setSelectedExportClipId(e.target.value)}
                        >
                          {preview.clips.map((c, idx) => (
                            <option key={c.clipId} value={c.clipId}>
                              {`片段 ${String(idx + 1).padStart(2, '0')} · ${c.label}（${formatMinuteTime(c.startSec)} ~ ${formatMinuteTime(c.endSec)}）`}
                            </option>
                          ))}
                        </select>

                        {singleClip && (
                          <div className="es-exp-info-grid" id="es-export-single-clip-info">
                            <span>片段名称</span>
                            <strong>{singleClip.label}</strong>
                            <span>起始时间</span>
                            <strong data-field="start">{formatMinuteTime(singleClip.startSec)}</strong>
                            <span>结束时间</span>
                            <strong data-field="end">{formatMinuteTime(singleClip.endSec)}</strong>
                            <span>片段时长</span>
                            <strong data-field="duration">{singleDuration.toFixed(3)} 秒</strong>
                            <span>关联录音</span>
                            <strong data-field="recordings">
                              {singleClip.recordings.length > 0
                                ? singleClip.recordings.map((r) => r.label).join('、')
                                : '暂无个人录音'}
                            </strong>
                          </div>
                        )}

                        <div style={{ marginTop: 8 }}>
                          <label className="es-field-label" htmlFor="es-export-single-voice-select">
                            音轨人声选择（背景声保留，人声不叠加）
                          </label>
                          <select
                            id="es-export-single-voice-select"
                            className="es-exp-select"
                            style={{ width: '100%' }}
                            value={singleClip?.recordings.some((r) => r.recordingId === clipVoiceKey) ? clipVoiceKey : 'original'}
                            disabled={running || !singleClip}
                            onChange={(e) => setClipVoiceKey(e.target.value)}
                          >
                            <option value="original">原始人声</option>
                            {(singleClip?.recordings ?? []).map((rec) => (
                              <option key={rec.recordingId} value={rec.recordingId}>
                                {rec.label}
                                {typeof rec.durationSec === 'number' ? `（${rec.durationSec.toFixed(1)} 秒）` : ''}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div className="es-exp-plan-note" id="es-export-actual-audio" style={{ marginTop: 6 }}>
                          实际导出音轨：{voiceChoiceLabel}
                        </div>

                        <div className="es-hint es-exp-sub-note" id="es-export-preview-summary" style={{ marginTop: 6 }}>
                          预计文件名：{singleExpectedName}（重名自动加序号，不覆盖）<br />
                          导出范围：{formatMinuteTime(singleClip?.startSec ?? 0)} ~ {formatMinuteTime(singleClip?.endSec ?? 0)}（仅导出该区间，时间戳从 00:00 起）<br />
                          预计导出耗时：实时按处理速度估算剩余时间（进度条可见）
                        </div>
                      </>
                    )}
                  </div>
                )}
              </section>

              {exportMode === 'clip' && (
                <section className="es-exp-card">
                  <label
                    className="es-exp-check-row"
                    title="导出仅包含所选片段时间范围内字幕的 SRT 与 VTT 文件，时间戳从 00:00 重新计算"
                  >
                    <input
                      id="es-export-sidecar-subs"
                      type="checkbox"
                      checked={exportSubtitleFile}
                      disabled={running}
                      onChange={(e) => setExportSubtitleFile(e.target.checked)}
                    />
                    <span>独立导出片段字幕文件（.srt / .vtt，时间戳从 00:00 起算）</span>
                  </label>
                  <label className="es-exp-check-row" style={{ marginTop: 6 }}>
                    <input
                      id="es-export-burn-subtitles"
                      type="checkbox"
                      checked={burnSubtitles}
                      disabled={running || !preview.hasSubtitles}
                      onChange={(e) => setBurnSubtitles(e.target.checked)}
                    />
                    <span>将片段字幕烧录进视频画面</span>
                  </label>
                  {!preview.hasSubtitles && (
                    <div className="es-hint es-exp-sub-note">当前项目暂无字幕文件；字幕选项不会生成字幕。</div>
                  )}
                </section>
              )}

              {exportMode === 'full' && (
                <section className="es-exp-card">
                  <label
                    className="es-exp-check-row"
                    title="提示：部分片源画面本身已自带硬字幕，烧录外挂字幕可能与画面内嵌文字重叠。"
                  >
                    <input
                      id="es-export-burn-subtitles"
                      type="checkbox"
                      checked={burnSubtitles && preview.hasSubtitles}
                      disabled={running || !preview.hasSubtitles}
                      onChange={(e) => setBurnSubtitles(e.target.checked)}
                    />
                    <span>烧录字幕到画面</span>
                  </label>
                  {!preview.hasSubtitles ? (
                    <div className="es-hint es-exp-sub-note">
                      当前项目暂无字幕文件，不能烧录（仍可正常导出音视频混合）
                    </div>
                  ) : (
                    <div className="es-hint es-exp-sub-note">
                      烧录需用 H.264 重新编码画面；若片源画面已自带硬字幕，请注意文字位置是否重叠。
                    </div>
                  )}
                </section>
              )}

              <section className="es-exp-card">
                <label className="es-field-label" htmlFor="es-export-output-dir-input">
                  输出目录（默认当前项目 exports 文件夹，自动避免重名不覆盖已有文件）
                </label>
                <div className="es-exp-dir-row">
                  <input
                    id="es-export-output-dir-input"
                    className="es-input es-exp-grow"
                    value={outputDir}
                    disabled={running}
                    placeholder={preview.defaultDir}
                    onChange={(e) => setOutputDir(e.target.value)}
                  />
                  <button
                    type="button"
                    id="es-export-reset-dir"
                    className="es-button es-button-sm"
                    disabled={running}
                    onClick={() => setOutputDir(preview.defaultDir)}
                  >
                    恢复默认目录
                  </button>
                </div>
                <div className="es-hint es-exp-sub-note">
                  {exportMode === 'clip'
                    ? '片段导出命名：<项目名>_Clip_<序号>.mp4（如 Video_004_Clip_001.mp4），重名自动追加序号，绝不覆盖已有文件。'
                    : `文件名规则：export_时间戳.mp4（如 ${preview.recommendedName}），重名自动追加序号，绝不覆盖已有文件。`}
                </div>
              </section>

              {exportMode === 'full' && (
                <section className="es-exp-card">
                  <div className="es-exp-card-title">音轨组合预览（每个片段使用的原声/录音选择）</div>
                  <div id="es-export-plan-summary" className="es-exp-plan-summary">
                    {plan && (
                      <>
                        <div>{plan.summaryLines[0]}</div>
                        <div className="es-exp-plan-sub">{plan.summaryLines[1]}</div>
                      </>
                    )}
                  </div>
                  <div className="es-exp-plan-note">
                    原声与个人录音在同一时刻绝不叠加；已分离区间外保持原始混合音频；原始视频文件不会被修改。
                  </div>
                  <div id="es-export-clip-plan" className="es-exp-clip-list">
                    {preview.clips.length === 0 && <div className="es-hint">当前项目暂无学习片段。</div>}
                    {preview.clips.map((clip) => (
                      <div key={clip.clipId} className="es-exp-clip-row" data-clip-id={clip.clipId}>
                        <div className="es-exp-clip-meta">
                          <span className="es-exp-clip-label">{clip.label}</span>
                          <span className="es-exp-clip-time">
                            {formatMinuteTime(clip.startSec)} ~ {formatMinuteTime(clip.endSec)}
                          </span>
                        </div>
                        <select
                          id={`es-export-voice-select-${clip.clipId}`}
                          className="es-exp-select"
                          value={clipVoiceMap[clip.clipId] ?? ''}
                          disabled={running}
                          onChange={(e) => setClipVoice(clip.clipId, e.target.value || null)}
                        >
                          <option value="">原始人声（不替换）</option>
                          {clip.recordings.map((rec) => (
                            <option key={rec.recordingId} value={rec.recordingId}>
                              {rec.label}
                              {typeof rec.durationSec === 'number' ? `（${rec.durationSec.toFixed(1)} 秒）` : ''}
                            </option>
                          ))}
                        </select>
                      </div>
                    ))}
                  </div>
                  {!preview.separation.ready && (
                    <div className="es-hint es-exp-sub-note">
                      提示：未完成人声分离时录音替换不会生效，导出将保留原始混合音频。
                    </div>
                  )}
                </section>
              )}
            </>
          )}

          {status.status !== 'idle' && (
            <section className="es-exp-card es-exp-progress-card" id="es-export-progress-box">
              <div className="es-exp-progress-head">
                <div
                  className="es-exp-bar"
                  role="progressbar"
                  aria-valuenow={Number(status.percent.toFixed(1))}
                  aria-valuemin={0}
                  aria-valuemax={100}
                >
                  <div className="es-exp-bar-fill" style={{ width: `${status.percent}%` }} />
                </div>
                <span id="es-export-percent" className="es-exp-percent">
                  {status.percent.toFixed(1)}%
                </span>
              </div>
              <div className="es-exp-progress-sub">
                <span id="es-export-eta">
                  {status.status === 'done' ? '已完成' : formatEtaText(status.etaSec)}
                </span>
              </div>
              {status.message && (
                <div
                  className={`es-exp-message ${
                    status.status === 'error'
                      ? 'es-exp-message-error'
                      : status.status === 'done'
                        ? 'es-exp-message-ok'
                        : status.status === 'cancelled'
                          ? 'es-exp-message-muted'
                          : ''
                  }`}
                >
                  {status.status === 'done' && status.outputPath ? status.outputPath : status.message}
                </div>
              )}
              {status.status === 'done' && status.outputPath && (
                <div className="es-exp-open-row">
                  <button
                    type="button"
                    id="es-btn-open-export-folder"
                    className="es-button es-button-sm"
                    onClick={() => {
                      const target = status.outputPath;
                      if (!target) return;
                      void api.openInExplorer(target).catch((err) => {
                        useAppStore.getState().pushToast('error', errorText(err));
                      });
                    }}
                  >
                    <FolderOpen size={14} />
                    打开所在文件夹
                  </button>
                </div>
              )}
            </section>
          )}
        </div>

        <div className="es-exp-footer">
          <button
            type="button"
            id="es-btn-start-export"
            className="es-button es-button-primary"
            disabled={
              status.status === 'running' ||
              loadingPreview ||
              !preview ||
              (exportMode === 'clip' && !selectedExportClipId)
            }
            onClick={() => void startExport()}
          >
            <Download size={15} />
            {exportMode === 'clip' ? '导出所选片段' : '开始导出'}
          </button>
          <button
            type="button"
            id="es-btn-cancel-export"
            className="es-button"
            disabled={status.status !== 'running' || cancelling}
            onClick={() => void cancelExport()}
          >
            {cancelling ? '正在取消…' : '取消导出'}
          </button>
          <button type="button" className="es-button es-exp-close-footer" onClick={closeModal}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
