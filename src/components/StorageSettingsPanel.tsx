import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ExternalLink,
  FolderOpen,
  HardDrive,
  Pencil,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { api, errorText } from '../api';
import {
  cacheCleanupDisabledReason,
  formatBytes,
  reclaimableEstimateBytes,
  validateLibraryPathInput,
} from '../modules/storageModel';
import { useAppStore } from '../store';
import type { CleanCachesResult, ProjectSummary, StorageOverview } from '../types';
import '../styles/storage5.css';

type OverviewExtra = StorageOverview & { modelsDir?: string; modelsBytes?: number };

export function StorageSettingsPanel({
  onLibraryChanged,
}: {
  onLibraryChanged?: (libraryRoot: string, projects: ProjectSummary[]) => Promise<void> | void;
} = {}) {
  const storeLibraryRoot = useAppStore((s) => s.libraryRoot);
  const project = useAppStore((s) => s.project);
  const pushToast = useAppStore((s) => s.pushToast);
  const renameProject = useAppStore((s) => s.renameProject);

  const [overview, setOverview] = useState<OverviewExtra | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [cleanChecked, setCleanChecked] = useState(false);
  const [cleanConfirmOpen, setCleanConfirmOpen] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [cleanResult, setCleanResult] = useState<CleanCachesResult | null>(null);
  const [cleanError, setCleanError] = useState<string | null>(null);

  const [newRootDraft, setNewRootDraft] = useState('');
  const [libConfirmOpen, setLibConfirmOpen] = useState(false);
  const [changingLib, setChangingLib] = useState(false);
  const [libError, setLibError] = useState<string | null>(null);
  const [libMessage, setLibMessage] = useState<string | null>(null);

  const [renameDraft, setRenameDraft] = useState(project?.displayName ?? '');
  const [renaming, setRenaming] = useState(false);
  const [renameMessage, setRenameMessage] = useState<string | null>(null);
  const renameFocusedRef = useRef(false);

  useEffect(() => {
    if (!renameFocusedRef.current) {
      setRenameDraft(project?.displayName ?? '');
    }
  }, [project?.projectId, project?.displayName]);

  const refreshOverview = useCallback(async () => {
    setLoading(true);
    try {
      const ov = (await api.getStorageOverview()) as OverviewExtra;
      setOverview(ov);
      setLoadError(null);
    } catch (err) {
      setLoadError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshOverview();
  }, [refreshOverview]);

  const currentLibraryRoot = overview?.libraryRoot || storeLibraryRoot;
  const cleanupReason = cacheCleanupDisabledReason(overview, loading || cleaning);

  const handleClean = async () => {
    setCleaning(true);
    setCleanError(null);
    setCleanResult(null);
    try {
      const res = await api.cleanTempCaches(true);
      setCleanResult(res);
      setCleanConfirmOpen(false);
      setCleanChecked(false);
      await refreshOverview();
      pushToast('info', `临时缓存清理完成，释放 ${formatBytes(res.freedBytes)}`);
    } catch (err) {
      setCleanError(errorText(err));
    } finally {
      setCleaning(false);
    }
  };

  const handleRequestChangeRoot = () => {
    const check = validateLibraryPathInput(newRootDraft);
    if (!check.ok) {
      setLibError(check.message ?? '路径格式不正确');
      setLibConfirmOpen(false);
      return;
    }
    setLibError(null);
    setLibMessage(null);
    setLibConfirmOpen(true);
  };

  const handleConfirmChangeRoot = async () => {
    const target = newRootDraft.trim();
    setChangingLib(true);
    setLibError(null);
    try {
      const res = await api.changeLibraryRoot(target);
      if (onLibraryChanged) {
        await onLibraryChanged(res.libraryRoot, res.projects);
      } else {
        useAppStore.setState({ libraryRoot: res.libraryRoot, projects: res.projects });
      }
      setNewRootDraft('');
      setLibConfirmOpen(false);
      const msg = `资料库已切换到 ${res.libraryRoot}（识别到 ${res.projects.length} 个项目；旧资料库文件已完整保留）`;
      setLibMessage(msg);
      pushToast('info', '资料库位置已切换');
      await refreshOverview();
    } catch (err) {
      setLibError(errorText(err));
    } finally {
      setChangingLib(false);
    }
  };

  const handleRename = async () => {
    if (!project) return;
    setRenaming(true);
    setRenameMessage(null);
    const ok = await renameProject(project.projectId, renameDraft.trim());
    setRenaming(false);
    if (ok) {
      const updatedName = useAppStore.getState().project?.displayName ?? renameDraft.trim();
      setRenameDraft(updatedName);
      setRenameMessage(`已重命名为「${updatedName}」，文件夹名称已同步更新`);
    } else {
      setRenameMessage('重命名失败：请检查名称是否合法或文件是否被占用（详见右下角提示）');
    }
  };

  return (
    <div className="es-storage5-panel">
      <div className="es-field">
        <div className="es-row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
          <span className="es-field-label" style={{ marginBottom: 0 }}>
            <HardDrive size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
            资料库位置与磁盘空间
          </span>
          <button
            type="button"
            id="es-btn-storage-refresh"
            className="es-button es-button-sm"
            disabled={loading}
            onClick={() => void refreshOverview()}
          >
            <RefreshCw size={14} /> {loading ? '正在统计…' : '刷新统计'}
          </button>
        </div>
        <div className="es-row">
          <input
            className="es-input es-storage-grow es-mono"
            value={currentLibraryRoot}
            readOnly
            aria-label="当前资料库位置"
          />
          <button
            type="button"
            id="es-btn-open-library"
            className="es-button"
            onClick={() => void api.openInExplorer(currentLibraryRoot).catch((e) => pushToast('error', errorText(e)))}
          >
            <ExternalLink size={14} /> 打开目录
          </button>
        </div>
        <div className="es-storage-summary">
          <span>磁盘剩余可用：{overview ? formatBytes(overview.freeDiskBytes) : '统计中…'}</span>
          <span>磁盘总容量：{overview ? formatBytes(overview.totalDiskBytes) : '统计中…'}</span>
          <span>资料库总占用：{overview ? formatBytes(overview.libraryBytes) : '统计中…'}</span>
        </div>
        {loadError && <div className="es-storage-alert-error">读取存储统计失败：{loadError}</div>}
      </div>

      <div className="es-field">
        <span className="es-field-label">缓存与空间明细</span>
        <table className="es-table">
          <thead>
            <tr>
              <th>项目 / 类别</th>
              <th>占用大小</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>原视频（source/，永不清理）</td>
              <td>{overview ? formatBytes(overview.sourceVideoBytes) : '-'}</td>
            </tr>
            <tr>
              <td>分离音频与原始混合（audio/，不含 peaks 缓存）</td>
              <td>{overview ? formatBytes(overview.stemsBytes) : '-'}</td>
            </tr>
            <tr>
              <td>个人录音（recordings/，含软删录音文件）</td>
              <td>{overview ? formatBytes(overview.recordingsBytes) : '-'}</td>
            </tr>
            <tr>
              <td>字幕（subtitles/）</td>
              <td>{overview ? formatBytes(overview.subtitlesBytes) : '-'}</td>
            </tr>
            <tr>
              <td>波形峰值缓存（audio/peaks/，可自动重建）</td>
              <td>{overview ? formatBytes(overview.waveformCacheBytes) : '-'}</td>
            </tr>
            <tr>
              <td>麦克风设置测试录音缓存（cache/mic_test/）</td>
              <td>{overview ? formatBytes(overview.micTestCacheBytes) : '-'}</td>
            </tr>
            <tr>
              <td>分离暂存目录（{overview ? overview.staleTmpDirs : 0} 个 .tmp 暂存目录）</td>
              <td>{overview ? formatBytes(overview.tmpStagingBytes) : '-'}</td>
            </tr>
            <tr>
              <td>应用缓存合计（cache/）</td>
              <td>{overview ? formatBytes(overview.cacheBytes) : '-'}</td>
            </tr>
            <tr>
              <td>运行日志（logs/）</td>
              <td>{overview ? formatBytes(overview.logsBytes) : '-'}</td>
            </tr>
            <tr>
              <td>AI 模型缓存{overview?.modelsDir ? `（${overview.modelsDir}）` : ''}</td>
              <td>{overview?.modelsBytes != null ? formatBytes(overview.modelsBytes) : '-'}</td>
            </tr>
          </tbody>
        </table>
        {overview && overview.brokenProjects > 0 && (
          <p className="es-hint">
            检测到 {overview.brokenProjects} 个资料库索引条目指向缺失或损坏的项目目录（未计入上方分类明细）。
          </p>
        )}
      </div>

      <div className="es-field">
        <span className="es-field-label">安全清理临时缓存</span>
        <p className="es-hint">
          仅清理：分离中断/完成后的 `.tmp` 暂存目录、可自动重建的波形缓存、设置页测试录音缓存。
          不会删除原视频、已分离成品音频、项目个人录音（含已删录音文件）、字幕与 AI 模型。
        </p>
        <p className="es-hint">
          当前预计可回收约 <strong>{overview ? formatBytes(reclaimableEstimateBytes(overview)) : '-'}</strong>
          （清理时会重新核对真实删除结果）。
        </p>
        <label className="es-row" style={{ marginTop: 8, fontSize: 12, cursor: 'pointer' }}>
          <input
            type="checkbox"
            id="es-storage-clean-confirm"
            checked={cleanChecked}
            disabled={cleanupReason !== null || cleaning}
            onChange={(e) => {
              setCleanChecked(e.target.checked);
              if (!e.target.checked) setCleanConfirmOpen(false);
            }}
          />
          <span>我已了解清理范围，确认仅清理上述临时缓存</span>
        </label>
        {cleanupReason && <p className="es-hint">{cleanupReason}</p>}
        {overview?.sidecarBusy && (
          <p className="es-hint" style={{ color: '#d68a00' }}>
            AI 任务正在运行中，为避免误删进行中的分离暂存文件，清理功能已暂时禁用。
          </p>
        )}
        <div className="es-row" style={{ marginTop: 8 }}>
          <button
            type="button"
            id="es-btn-clean-temp-cache"
            className="es-button"
            disabled={cleanupReason !== null || !cleanChecked || cleaning}
            onClick={() => {
              setCleanError(null);
              setCleanResult(null);
              setCleanConfirmOpen(true);
            }}
          >
            <Trash2 size={14} /> 清理临时缓存
          </button>
        </div>

        {cleanConfirmOpen && (
          <div className="es-storage-confirm-box es-row" role="group" aria-label="二次确认清理">
            <span style={{ fontSize: 13 }}>确认立即清理？</span>
            <button
              type="button"
              id="es-btn-clean-temp-cache-confirm"
              className="es-button es-button-primary es-button-sm"
              disabled={cleaning}
              onClick={() => void handleClean()}
            >
              {cleaning ? '正在清理…' : '确认'}
            </button>
            <button
              type="button"
              className="es-button es-button-sm"
              disabled={cleaning}
              onClick={() => setCleanConfirmOpen(false)}
            >
              取消
            </button>
          </div>
        )}

        {cleanError && <div className="es-storage-alert-error">清理失败：{cleanError}</div>}
        {cleanResult && (
          <div className="es-storage-alert-ok">
            清理完成：删除文件 {cleanResult.removedFiles} 个、目录 {cleanResult.removedDirs} 个，实际释放{' '}
            {formatBytes(cleanResult.freedBytes)}
            {cleanResult.cleanedCategories.length > 0
              ? `（${cleanResult.cleanedCategories.join('、')}）`
              : ''}
            {cleanResult.skippedNote ? `。${cleanResult.skippedNote}` : ''}
          </div>
        )}
      </div>

      <div className="es-field">
        <span className="es-field-label">修改资料库位置（非破坏性切换）</span>
        <p className="es-hint">
          新位置建议使用空目录或已存放项目文件夹的独立目录（绝对路径）。切换不会自动搬移当前资料库中的视频与录音。
        </p>
        <div className="es-row" style={{ marginTop: 8 }}>
          <input
            id="es-input-library-root"
            className="es-input es-storage-grow"
            placeholder="例如 D:\EnglishShadowLibrary"
            value={newRootDraft}
            onChange={(e) => {
              setNewRootDraft(e.target.value);
              setLibConfirmOpen(false);
            }}
          />
          <button
            type="button"
            id="es-btn-change-library-root"
            className="es-button"
            disabled={changingLib}
            onClick={handleRequestChangeRoot}
          >
            <FolderOpen size={14} /> 切换到新位置
          </button>
        </div>

        {libConfirmOpen && (
          <div className="es-storage-confirm-box">
            <p style={{ margin: 0, fontSize: 12 }}>
              切换不会自动搬移旧资料库文件；新位置已有的项目文件夹会被扫描加入资料库，旧资料库文件完整保留在新位置之外。是否继续？
            </p>
            <div className="es-row" style={{ marginTop: 8 }}>
              <button
                type="button"
                id="es-btn-change-library-root-confirm"
                className="es-button es-button-primary es-button-sm"
                disabled={changingLib}
                onClick={() => void handleConfirmChangeRoot()}
              >
                {changingLib ? '正在切换…' : '确认切换'}
              </button>
              <button
                type="button"
                className="es-button es-button-sm"
                disabled={changingLib}
                onClick={() => setLibConfirmOpen(false)}
              >
                取消
              </button>
            </div>
          </div>
        )}
        {libError && <div className="es-storage-alert-error">{libError}</div>}
        {libMessage && <div className="es-storage-alert-ok">{libMessage}</div>}
      </div>

      {project && (
        <div className="es-field">
          <span className="es-field-label">当前项目文件夹重命名</span>
          <p className="es-hint">
            当前打开项目：{project.displayName}（仅修改显示名称与项目文件夹名，不改动内部素材相对结构）
          </p>
          <div className="es-row" style={{ marginTop: 8 }}>
            <input
              id="es-input-rename-project"
              className="es-input es-storage-grow"
              value={renameDraft}
              onFocus={() => {
                renameFocusedRef.current = true;
              }}
              onBlur={() => {
                renameFocusedRef.current = false;
              }}
              onChange={(e) => setRenameDraft(e.target.value)}
            />
            <button
              type="button"
              id="es-btn-rename-current-project"
              className="es-button"
              disabled={renaming || !renameDraft.trim()}
              onClick={() => void handleRename()}
            >
              <Pencil size={14} /> {renaming ? '重命名中…' : '重命名项目文件夹'}
            </button>
          </div>
          {renameMessage && (
            <div className={renameMessage.startsWith('已重命名') ? 'es-storage-alert-ok' : 'es-storage-alert-error'}>
              {renameMessage}
            </div>
          )}
        </div>
      )}

      {overview && overview.staleTmpDirs > 0 && (
        <p className="es-hint">
          <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} />
          提示：残留的暂存目录可能是上次中断/取消分离留下的半成品，可安全通过上方白名单清理回收。
        </p>
      )}
    </div>
  );
}
