import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Download,
  Eye,
  Film,
  Layers,
  Loader2,
  Monitor,
  RefreshCw,
  X,
} from 'lucide-react';
import { useAppStore } from '../store';
import type { MkvSubtitleStreamInfo } from '../types';
import { useMkvSubtitleStore } from '../modules/mkvSubtitleStore';
import {
  codecKindBadge,
  extractLogicalFormatLabel,
  flagBadges,
  formatBytes,
  formatDurationClock,
  isImageExtractable,
  isTextImportable,
  recommendedDefaultStreamIndices,
} from '../modules/mkvSubtitleModel';
import { mpvClient } from '../modules/libmpvClient';
import { useMediaCompatStore } from '../modules/mediaCompatStore';
import '../styles/mkv-subtitles.css';

interface MkvImportedEventDetail {
  projectId: string;
  isMkv: boolean;
  hasActiveTrack: boolean;
}

/** 调用 libmpvClient 的 setSidByFfIndex（streamIndex=null 表示关闭原生字幕）。 */
export async function callSetMpvSidByFfIndex(streamIndex: number | null): Promise<string> {
  return mpvClient.setSidByFfIndex(streamIndex);
}

export function MkvSubtitleModal() {
  const isOpen = useMkvSubtitleStore((s) => s.isOpen);
  const scan = useMkvSubtitleStore((s) => s.scan);
  const loading = useMkvSubtitleStore((s) => s.loading);
  const busy = useMkvSubtitleStore((s) => s.busy);
  const error = useMkvSubtitleStore((s) => s.error);
  const notice = useMkvSubtitleStore((s) => s.notice);
  const selectedStreamIndices = useMkvSubtitleStore((s) => s.selectedStreamIndices);
  const selectedExternalPaths = useMkvSubtitleStore((s) => s.selectedExternalPaths);
  const autoActivate = useMkvSubtitleStore((s) => s.autoActivate);
  const externalDirDraft = useMkvSubtitleStore((s) => s.externalDirDraft);
  const lastImportSummary = useMkvSubtitleStore((s) => s.lastImportSummary);
  const lastExtractSummary = useMkvSubtitleStore((s) => s.lastExtractSummary);

  const [nativeBusy, setNativeBusy] = useState(false);

  useEffect(() => {
    const onMkvImported = (e: Event) => {
      const detail = (e as CustomEvent<MkvImportedEventDetail>).detail;
      if (detail && detail.isMkv && detail.projectId) {
        void useMkvSubtitleStore
          .getState()
          .autoPromptAfterImport(detail.projectId, Boolean(detail.hasActiveTrack));
      }
    };
    window.addEventListener('es:mkv-imported', onMkvImported);
    return () => window.removeEventListener('es:mkv-imported', onMkvImported);
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !useMkvSubtitleStore.getState().busy) {
        useMkvSubtitleStore.getState().closeModal();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen]);

  if (!isOpen) return null;

  const pushToast = useAppStore.getState().pushToast;
  const st = useMkvSubtitleStore.getState();
  const textStreamCount = scan ? scan.subtitleStreams.filter((s) => s.subtitleKind === 'text').length : 0;
  const imageStreamCount = scan ? scan.subtitleStreams.filter((s) => s.subtitleKind === 'image').length : 0;

  const handleNativeShow = async (s: MkvSubtitleStreamInfo, closeAfter: boolean) => {
    if (s.streamIndex == null || nativeBusy || busy) return;
    if (useMediaCompatStore.getState().sourceKind !== 'original') {
      const msg = '原生图像字幕仅支持原片直放模式，当前为手动兼容代理播放';
      st.setFeedback({ error: msg, notice: null });
      pushToast('error', msg);
      return;
    }
    setNativeBusy(true);
    st.setFeedback({ error: null });
    try {
      const sid = await callSetMpvSidByFfIndex(s.streamIndex);
      if (!sid || sid === 'no') {
        const msg = `未匹配到 libmpv 字幕轨（FF index ${s.streamIndex}），请确认原片已由 libmpv 加载完成`;
        st.setFeedback({ error: msg });
        pushToast('error', msg);
        return;
      }
      const okMsg = `已在视频画面原生显示该图像字幕（libmpv sid=${sid}），关闭本窗口即可观看；右侧面板可点「关闭画面原生字幕」结束`;
      st.setFeedback({ notice: okMsg, error: null });
      pushToast('info', okMsg);
      if (closeAfter) st.closeModal();
    } catch (err) {
      const msg = `开启原生图像字幕失败：${err instanceof Error ? err.message : String(err)}`;
      st.setFeedback({ error: msg });
      pushToast('error', msg);
    } finally {
      setNativeBusy(false);
    }
  };

  const handleExtractSelectedImages = () => {
    if (!scan) return;
    const indices = scan.subtitleStreams
      .filter((s) => isImageExtractable(s) && s.streamIndex != null && selectedStreamIndices.includes(s.streamIndex))
      .map((s) => s.streamIndex as number);
    if (indices.length === 0) {
      st.setFeedback({
        error: '请先勾选至少一条图像字幕轨道（PGS / VobSub 等）',
        notice: null,
      });
      return;
    }
    st.setFeedback({ error: null });
    void st.extractImages(indices);
  };

  return createPortal(
    <div
      className="es-modal-backdrop"
      id="es-mkv-modal-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !useMkvSubtitleStore.getState().busy) {
          useMkvSubtitleStore.getState().closeModal();
        }
      }}
    >
      <div
        className="es-modal es-mkv-modal"
        id="es-mkv-subtitle-modal"
        role="dialog"
        aria-modal="true"
        aria-label="内嵌字幕与外挂字幕管理"
      >
        <header className="es-modal-head">
          <div className="es-mkv-head-left">
            <Layers size={16} />
            <h2>内嵌字幕与外挂字幕管理</h2>
            {scan && (
              <span className="es-mkv-badge" title={scan.videoFileName}>
                <Film size={11} style={{ marginRight: 4 }} />
                {scan.containerFormat || 'MKV'} · {scan.videoFileName}
              </span>
            )}
          </div>
          <button
            type="button"
            className="es-icon-button"
            id="es-mkv-btn-close"
            aria-label="关闭 MKV 字幕窗口"
            onClick={() => st.closeModal()}
          >
            <X size={14} />
          </button>
        </header>

        <div className="es-modal-body es-mkv-body">
          {scan && !scan.isMkv && (
            <div className="es-mkv-badge is-warn" id="es-mkv-non-mkv-hint">
              当前视频不是 MKV 容器，仍可查看其内嵌文本字幕并导入外挂字幕
            </div>
          )}

          {scan && (
            <section className="es-mkv-overview" id="es-mkv-overview" data-project-id={scan.projectId}>
              <div className="es-mkv-overview-line">
                <strong>{scan.videoFileName}</strong>
                <span>容器 {scan.containerFormat || '—'}</span>
                <span>{scan.width > 0 && scan.height > 0 ? `${scan.width}×${scan.height}` : '分辨率未知'}</span>
                <span>时长 {formatDurationClock(scan.durationSec)}</span>
                <span>视频编码 {scan.videoCodec || '未知'}</span>
              </div>
              <div className="es-mkv-overview-line">
                <span>
                  内嵌字幕共 <strong>{scan.subtitleStreams.length}</strong> 条（文本 {textStreamCount} / 图像 {imageStreamCount}）
                </span>
                <span>同名外挂字幕 <strong>{scan.externalSubtitles.length}</strong> 条</span>
                <span>音频流 {scan.audioStreams.length} 条</span>
              </div>
              {scan.audioStreams.length > 0 && (
                <div className="es-mkv-audio-list" id="es-mkv-audio-list">
                  {scan.audioStreams.map((a) => (
                    <span key={a.streamIndex} data-stream-index={a.streamIndex} className="es-mkv-muted">
                      音轨 #{a.streamIndex} {a.codecName.toUpperCase()} · {a.language || '未标注'} · {a.channels}ch
                      {a.defaultFlag ? ' · default' : ''}
                      {a.title ? `（${a.title}）` : ''}
                    </span>
                  ))}
                </div>
              )}
              {scan.attachments.length > 0 && (
                <details className="es-mkv-attachments" id="es-mkv-attachments">
                  <summary>内嵌附件/字体 {scan.attachments.length} 个</summary>
                  <ul>
                    {scan.attachments.map((a, idx) => (
                      <li key={`${a.fileName}_${idx}`}>
                        {a.fileName} · {a.mimeType || '未知类型'} · {formatBytes(a.sizeBytes)}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </section>
          )}

          {loading && !scan && (
            <div className="es-mkv-empty" id="es-mkv-loading">
              <Loader2 size={14} className="es-spin" /> 正在扫描容器内嵌字幕与同名外挂字幕…
            </div>
          )}

          <section className="es-mkv-section" aria-label="内嵌字幕轨道">
            <div className="es-mkv-toolbar">
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-select-all-text"
                disabled={!scan || busy}
                onClick={() => {
                  if (!scan) return;
                  st.setSelectedStreams(
                    scan.subtitleStreams.filter(isTextImportable).map((s) => s.streamIndex as number),
                  );
                }}
              >
                全选文本轨
              </button>
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-select-default"
                disabled={!scan || busy}
                onClick={() => {
                  if (!scan) return;
                  st.setSelectedStreams(recommendedDefaultStreamIndices(scan));
                }}
              >
                默认推荐轨
              </button>
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-select-none"
                disabled={busy}
                onClick={() => st.setSelectedStreams([])}
              >
                清空选择
              </button>
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-refresh"
                disabled={loading || busy}
                onClick={() => void st.refresh()}
              >
                <RefreshCw size={12} className={loading ? 'es-spin' : undefined} /> 刷新扫描
              </button>
              <label className="es-mkv-auto-label" title="默认保留当前 AI/外部激活字幕，不自动覆盖；导入的轨道均独立保存、互不删除">
                <input
                  type="checkbox"
                  id="es-mkv-auto-activate"
                  checked={autoActivate}
                  onChange={(e) => st.setAutoActivate(e.target.checked)}
                />
                导入后设为当前激活字幕
              </label>
            </div>
            <div className="es-mkv-muted">
              默认保留当前 AI/外部激活字幕，不自动覆盖（无激活字幕时自动勾选）；导入的轨道均独立保存、互不删除。
            </div>

            {!scan ? null : scan.subtitleStreams.length === 0 ? (
              <div className="es-mkv-empty" id="es-mkv-embedded-empty">
                未检测到内嵌字幕轨道（不会按扩展名臆测字幕）
              </div>
            ) : (
              <div className="es-mkv-list" id="es-mkv-embedded-list">
                {scan.subtitleStreams.map((s) => {
                  const si = s.streamIndex;
                  const checked = si != null && selectedStreamIndices.includes(si);
                  const badges = flagBadges(s);
                  return (
                    <div
                      key={`${s.mkvTrackIndex}_${s.matroskaTrackNumber}_${si ?? 'none'}`}
                      className={`es-mkv-row${s.alreadyImported ? ' is-imported' : ''}`}
                      data-testid="es-mkv-embedded-row"
                      data-stream-index={s.streamIndex ?? ''}
                      data-kind={s.subtitleKind}
                      data-codec-id={s.codecId}
                    >
                      <input
                        type="checkbox"
                        data-role="select-stream"
                        data-stream-index={si ?? ''}
                        aria-label={`选择轨道 ${s.subtitleOrdinal + 1}`}
                        checked={checked}
                        disabled={si == null || busy}
                        onChange={() => {
                          if (si != null) st.toggleStreamSelected(si);
                        }}
                      />
                      <div className="es-mkv-row-main">
                        <div className="es-mkv-row-title-line">
                          <strong>#{s.subtitleOrdinal + 1} {s.trackName || '未命名轨道'}</strong>
                          <span className="es-mkv-badge">{codecKindBadge(s)}</span>
                          <span className="es-mkv-muted">目标 {extractLogicalFormatLabel(s)}</span>
                          {s.targetFormat && <span className="es-mkv-muted">target {s.targetFormat}</span>}
                          {badges.map((b) => (
                            <span
                              key={b}
                              className={`es-mkv-badge${b === '已导入' ? ' is-accent' : b === '默认' ? ' is-warn' : ''}`}
                            >
                              {b}
                            </span>
                          ))}
                        </div>
                        <div className="es-mkv-muted">
                          语言 {s.normalizedLanguage || '—'}（原始 {s.language || '未标注'}） · Codec {s.codecId}
                          {s.targetFormat ? ` · 格式 ${s.targetFormat}` : ''}
                        </div>
                        <div className="es-mkv-row-meta">
                          FF index {s.streamIndex ?? '—'} · Matroska TN {s.matroskaTrackNumber} · ffmpeg {s.ffmpegCodecName}
                        </div>
                        {s.subtitleKind === 'text' && !s.textImportSupported && (
                          <div className="es-mkv-muted">{s.unsupportedReason || '该文本编码不支持直接文本导入'}</div>
                        )}
                        {s.subtitleKind === 'unknown' && (
                          <div className="es-mkv-muted">{s.unsupportedReason || '未知字幕编码，不支持文本导入'}</div>
                        )}
                        {s.subtitleKind === 'image' && (
                          <div className="es-mkv-muted">
                            图像字幕不进入右侧文本轨，无伪造文字时间戳。
                            {s.imageFormat === 'VobSub'
                              ? 'VobSub 提取生成 .idx + .sub 原始素材。'
                              : s.imageFormat === 'PGS'
                                ? 'PGS 提取生成 .sup 原始素材。'
                                : '支持提取原始素材，也可在原片直放模式下由播放器原生显示。'}
                          </div>
                        )}
                      </div>
                      <div className="es-mkv-row-actions">
                        {isTextImportable(s) && (
                          <>
                            <button
                              type="button"
                              className="es-button es-button-sm es-button-primary"
                              data-role="import-one-embedded"
                              data-stream-index={si ?? ''}
                              disabled={busy}
                              onClick={() => void st.importOneEmbedded(si as number)}
                            >
                              <Download size={11} /> 导入此条
                            </button>
                            <button
                              type="button"
                              className="es-button es-button-sm"
                              data-role="preview-embedded"
                              data-stream-index={si ?? ''}
                              disabled={busy}
                              onClick={() => void st.previewEmbedded(si as number)}
                            >
                              <Eye size={11} /> 预览并确认导入…
                            </button>
                          </>
                        )}
                        {s.subtitleKind === 'image' && (
                          <>
                            <button
                              type="button"
                              className="es-button es-button-sm"
                              data-role="extract-image"
                              data-stream-index={si ?? ''}
                              disabled={busy || si == null || !s.rawExtractSupported}
                              title={s.unsupportedReason || undefined}
                              onClick={() => {
                                if (si != null) void st.extractImages([si]);
                              }}
                            >
                              <Download size={11} /> 提取原始素材
                            </button>
                            <button
                              type="button"
                              className="es-button es-button-sm"
                              data-role="native-show"
                              data-stream-index={si ?? ''}
                              disabled={busy || nativeBusy || si == null}
                              onClick={() => void handleNativeShow(s, false)}
                            >
                              <Monitor size={11} /> 播放器原生显示
                            </button>
                            <button
                              type="button"
                              className="es-button es-button-sm"
                              data-role="native-show-and-close"
                              data-stream-index={si ?? ''}
                              disabled={busy || nativeBusy || si == null}
                              onClick={() => void handleNativeShow(s, true)}
                            >
                              原生显示并关闭窗口
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            <div className="es-mkv-batch-row">
              <button
                type="button"
                className="es-button es-button-sm es-button-primary"
                id="es-mkv-btn-import-selected-text"
                disabled={busy || !scan}
                onClick={() => void st.importSelectedText()}
              >
                <Download size={12} /> 导入所选文本字幕
              </button>
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-extract-selected-images"
                disabled={busy || !scan}
                onClick={handleExtractSelectedImages}
              >
                提取所选图像原始素材
              </button>
            </div>
          </section>

          <section className="es-mkv-section" id="es-mkv-external-section" aria-label="外挂字幕">
            <h3 className="es-mkv-section-title">同目录同名/语言后缀外挂字幕</h3>
            <div className="es-mkv-muted">
              当前扫描目录：{scan?.externalDir || '未找到原始目录，可指定字幕所在文件夹'}
            </div>
            <div className="es-mkv-external-dir-row">
              <input
                type="text"
                className="es-input es-mkv-external-dir-input"
                id="es-mkv-external-dir-input"
                placeholder="输入字幕所在文件夹绝对路径（可选，指定后自动记忆）"
                value={externalDirDraft}
                onChange={(e) => useMkvSubtitleStore.setState({ externalDirDraft: e.target.value })}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void st.setExternalDir(externalDirDraft);
                }}
              />
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-mkv-btn-scan-external-dir"
                disabled={loading || busy}
                onClick={() => void st.setExternalDir(externalDirDraft)}
              >
                按目录扫描
              </button>
            </div>
            <div className="es-mkv-muted">
              只匹配 Movie.&lt;ext&gt; 或 Movie.&lt;语言后缀&gt;.&lt;ext&gt;（如 Movie.en.srt、Movie.zh-CN.ass），不会关联目录中无关字幕文件。
            </div>

            {scan && scan.externalSubtitles.length > 0 ? (
              <div className="es-mkv-list" id="es-mkv-external-list">
                {scan.externalSubtitles.map((c) => (
                  <div
                    key={c.path}
                    className="es-mkv-row"
                    data-testid="es-mkv-external-row"
                    data-path={c.path}
                  >
                    <input
                      type="checkbox"
                      data-role="select-external"
                      data-path={c.path}
                      aria-label={`选择外挂字幕 ${c.fileName}`}
                      checked={selectedExternalPaths.includes(c.path)}
                      disabled={busy}
                      onChange={() => st.toggleExternalSelected(c.path)}
                    />
                    <div className="es-mkv-row-main">
                      <div className="es-mkv-row-title-line">
                        <strong>{c.fileName}</strong>
                        <span className="es-mkv-badge">{c.format.toUpperCase()}</span>
                        {c.alreadyImported && <span className="es-mkv-badge is-accent">已导入</span>}
                      </div>
                      <div className="es-mkv-muted">
                        推测语言 {c.language || '未标注'} · 大小 {formatBytes(c.sizeBytes)} · 编码 {c.encodingGuess || '未知'}
                      </div>
                    </div>
                    <div className="es-mkv-row-actions">
                      <button
                        type="button"
                        className="es-button es-button-sm es-button-primary"
                        data-role="import-one-external"
                        data-path={c.path}
                        disabled={busy}
                        onClick={() => void st.importOneExternal(c.path)}
                      >
                        导入此条
                      </button>
                      <button
                        type="button"
                        className="es-button es-button-sm"
                        data-role="preview-external"
                        data-path={c.path}
                        disabled={busy}
                        onClick={() => void st.previewExternal(c.path)}
                      >
                        预览…
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="es-mkv-empty" id="es-mkv-external-empty">
                未发现严格同名的外挂字幕文件（可点上方「导入字幕」按钮手动选择任意字幕文件）
              </div>
            )}

            <div className="es-mkv-batch-row">
              <button
                type="button"
                className="es-button es-button-sm es-button-primary"
                id="es-mkv-btn-import-selected-external"
                disabled={busy || selectedExternalPaths.length === 0}
                onClick={() => void st.importSelectedExternal()}
              >
                <Download size={12} /> 导入所选外挂字幕{selectedExternalPaths.length > 0 ? `（${selectedExternalPaths.length}）` : ''}
              </button>
            </div>
          </section>

          {scan && scan.imageAssets.length > 0 && (
            <section className="es-mkv-section" id="es-mkv-image-assets" aria-label="已提取图像原始素材">
              <h3 className="es-mkv-section-title">已提取图像原始素材（{scan.imageAssets.length}）</h3>
              <div className="es-mkv-list">
                {scan.imageAssets.map((a) => (
                  <div key={`${a.streamIndex}_${a.primaryRelPath}`} className="es-mkv-row" data-stream-index={a.streamIndex}>
                    <div className="es-mkv-row-main">
                      <div className="es-mkv-row-title-line">
                        <strong>FF index {a.streamIndex} · {a.imageFormat}</strong>
                        <span className={`es-mkv-badge${a.existsOnDisk ? '' : ' is-warn'}`}>
                          {a.existsOnDisk ? '文件在盘' : '文件不在磁盘'}
                        </span>
                        <span className="es-mkv-muted">{formatBytes(a.sizeBytes)} · {a.packetCount} packets</span>
                      </div>
                      <div className="es-mkv-row-meta">{a.assetRelPaths.join(' / ') || a.primaryRelPath}</div>
                    </div>
                  </div>
                ))}
              </div>
              <div className="es-mkv-muted">
                原始素材保存在项目内，重启后仍在；删除右侧文本轨道不会修改原 MKV 字幕流。
              </div>
            </section>
          )}
        </div>

        <footer className="es-mkv-footer">
          <div className="es-mkv-feedback">
            {error && (
              <div className="es-mkv-error" id="es-mkv-error" role="alert">
                {error}
              </div>
            )}
            {notice && (
              <div className="es-mkv-notice" id="es-mkv-notice" role="status">
                {notice}
              </div>
            )}
            {!error && !notice && lastImportSummary && (
              <div className="es-mkv-muted" id="es-mkv-last-import-summary">
                上次导入：新增 {lastImportSummary.importedCount} · 跳过 {lastImportSummary.skippedCount} · 失败 {lastImportSummary.failedCount}
              </div>
            )}
            {!error && !notice && lastExtractSummary && (
              <div className="es-mkv-muted" id="es-mkv-last-extract-summary">
                上次提取：{lastExtractSummary.message}
              </div>
            )}
            <div className="es-mkv-muted">
              稍后可随时点击右侧字幕区「内嵌/外挂字幕」按钮再次打开
            </div>
          </div>
          <div className="es-mkv-batch-row">
            {(busy || nativeBusy) && (
              <span className="es-mkv-busy-tag" id="es-mkv-busy-indicator">
                <Loader2 size={13} className="es-spin" /> 处理中…
              </span>
            )}
            <button
              type="button"
              className="es-button"
              id="es-mkv-btn-skip"
              onClick={() => st.closeModal()}
            >
              完成 / 暂时跳过
            </button>
          </div>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
