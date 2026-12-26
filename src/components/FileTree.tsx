import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Folder,
  FolderOpen,
  FolderPlus,
  Pencil,
  Search,
  Settings,
  Trash2,
  X,
} from 'lucide-react';
import { useAppStore } from '../store';
import { formatDuration } from '../utils/format';
import { ClipPanel } from './ClipPanel';
import { clampMenuPosition, menuOverlapsNativeVideo } from '../modules/contextMenuPosition';

/** 左侧资料库与项目管理栏。 */
export function FileTree() {
  const projects = useAppStore((s) => s.projects);
  const project = useAppStore((s) => s.project);
  const query = useAppStore((s) => s.searchQuery);
  const busy = useAppStore((s) => s.busy);
  const setQuery = useAppStore((s) => s.setSearchQuery);
  const importVideo = useAppStore((s) => s.importVideo);
  const openProject = useAppStore((s) => s.openProject);
  const renameProject = useAppStore((s) => s.renameProject);
  const deleteProject = useAppStore((s) => s.deleteProject);
  const selectedProjectId = useAppStore((s) => s.selectedProjectId);
  const setSelectedProjectId = useAppStore((s) => s.setSelectedProjectId);
  const revealProject = useAppStore((s) => s.revealProject);
  const setSettingsOpen = useAppStore((s) => s.setSettingsOpen);
  const leftTab = useAppStore((s) => s.leftTab);
  const setLeftTab = useAppStore((s) => s.setLeftTab);

  const [expanded, setExpanded] = useState(true);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [menu, setMenu] = useState<{ x: number; y: number; id: string } | null>(null);
  const [menuLayout, setMenuLayout] = useState<{ left: number; top: number; occludes: boolean } | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const renameInput = useRef<HTMLInputElement>(null);

  // Portal 到 body 后按实际菜单尺寸夹取视口边界，并检测是否延伸进原生视频区域
  useLayoutEffect(() => {
    if (!menu) {
      setMenuLayout(null);
      return;
    }
    const compute = () => {
      const el = menuRef.current;
      const w = el?.offsetWidth || 190;
      const h = el?.offsetHeight || 120;
      const { left, top } = clampMenuPosition(
        menu.x,
        menu.y,
        w,
        h,
        window.innerWidth,
        window.innerHeight,
      );
      const occludes = menuOverlapsNativeVideo({ left, top, right: left + w, bottom: top + h });
      setMenuLayout((prev) =>
        prev && prev.left === left && prev.top === top && prev.occludes === occludes
          ? prev
          : { left, top, occludes },
      );
    };
    compute();
    window.addEventListener('resize', compute);
    return () => window.removeEventListener('resize', compute);
  }, [menu]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return projects;
    return projects.filter(
      (p) =>
        p.displayName.toLowerCase().includes(q) || p.folderName.toLowerCase().includes(q),
    );
  }, [projects, query]);

  useEffect(() => {
    const close = () => setMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenu(null);
    };
    window.addEventListener('click', close);
    window.addEventListener('contextmenu', close);
    window.addEventListener('blur', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('contextmenu', close);
      window.removeEventListener('blur', close);
      window.removeEventListener('keydown', onKey);
    };
  }, []);

  useEffect(() => {
    if (!pendingDeleteId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        if (!deleting) setPendingDeleteId(null);
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [pendingDeleteId, deleting]);

  useEffect(() => {
    if (renamingId) renameInput.current?.select();
  }, [renamingId]);

  const startRename = (id: string, current: string) => {
    setMenu(null);
    setRenamingId(id);
    setDraft(current);
  };

  const commitRename = async (id: string) => {
    const name = draft.trim();
    setRenamingId(null);
    if (!name) return;
    const target = projects.find((p) => p.projectId === id);
    if (!target || target.displayName === name) return;
    await renameProject(id, name);
  };

  const pendingDeleteTarget = pendingDeleteId
    ? (projects.find((p) => p.projectId === pendingDeleteId) ?? null)
    : null;

  const runConfirmDelete = async () => {
    if (!pendingDeleteId || deleting) return;
    const id = pendingDeleteId;
    setDeleting(true);
    try {
      const ok = await deleteProject(id);
      if (ok) setPendingDeleteId(null);
    } finally {
      setDeleting(false);
    }
  };

  if (leftTab === 'clips') {
    return (
      <div className="es-pane es-file-tree es-left-clip-host" aria-label="学习片段栏">
        <div className="es-left-tabs" role="tablist" aria-label="左侧工作区视图">
          <button
            type="button"
            role="tab"
            id="es-left-tab-library"
            aria-selected={false}
            className="es-left-tab"
            onClick={() => setLeftTab('library')}
          >
            资料库
          </button>
          <button
            type="button"
            role="tab"
            id="es-left-tab-clips"
            aria-selected={true}
            className="es-left-tab is-active"
            onClick={() => setLeftTab('clips')}
          >
            学习片段{project ? ` (${project.clips.length})` : ''}
          </button>
        </div>

        <div className="es-left-clip-body">
          <ClipPanel />
        </div>
        <footer className="es-pane-footer es-left-clip-footer">
          <button
            type="button"
            id="es-btn-back-library"
            className="es-icon-button"
            title="返回资料库"
            aria-label="返回资料库"
            onClick={() => setLeftTab('library')}
          >
            <ChevronLeft size={16} />
          </button>
          <span className="es-player-spacer" />
          <button
            type="button"
            id="es-btn-settings"
            className="es-icon-button"
            title="设置"
            aria-label="打开设置"
            onClick={() => setSettingsOpen(true)}
          >
            <Settings size={16} />
          </button>
        </footer>
      </div>
    );
  }

  return (
    <aside className="es-pane es-file-tree" aria-label="学习资料库">
      <header className="es-pane-header">
        <span className="es-pane-title">资料库</span>
        <button
          type="button"
          id="es-btn-import"
          className="es-icon-button"
          title="导入本地视频"
          aria-label="导入本地视频"
          disabled={!!busy}
          onClick={() => void importVideo()}
        >
          <FolderPlus size={16} />
        </button>
      </header>
      <div className="es-left-tabs" role="tablist" aria-label="左侧工作区视图">
        <button
          type="button"
          role="tab"
          id="es-left-tab-library"
          aria-selected={true}
          className="es-left-tab is-active"
          onClick={() => setLeftTab('library')}
        >
          资料库
        </button>
        <button
          type="button"
          role="tab"
          id="es-left-tab-clips"
          aria-selected={false}
          className="es-left-tab"
          onClick={() => setLeftTab('clips')}
        >
          学习片段{project ? ` (${project.clips.length})` : ''}
        </button>
      </div>

      <div className="es-search">
        <Search size={14} className="es-search-icon" />
        <input
          className="es-input es-search-input"
          type="search"
          placeholder="搜索项目"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <div className="es-tree" role="tree">
        <button
          type="button"
          className="es-tree-root"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
        >
          {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          {expanded ? <FolderOpen size={15} /> : <Folder size={15} />}
          <span>EnglishShadow</span>
          <span className="es-tree-count">{projects.length}</span>
        </button>

        {expanded && (
          <ul className="es-tree-list">
            {filtered.length === 0 && (
              <li className="es-tree-empty">
                {projects.length === 0 ? '还没有项目，点击右上角导入视频' : '没有匹配的项目'}
              </li>
            )}
            {filtered.map((item) => {
              const active = project?.projectId === item.projectId;
              const selected = selectedProjectId === item.projectId;
              return (
                <li key={item.projectId}>
                  {renamingId === item.projectId ? (
                    <input
                      ref={renameInput}
                      className="es-input es-rename-input"
                      value={draft}
                      autoFocus
                      onChange={(e) => setDraft(e.target.value)}
                      onBlur={() => void commitRename(item.projectId)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') void commitRename(item.projectId);
                        if (e.key === 'Escape') setRenamingId(null);
                      }}
                    />
                  ) : (
                    <button
                      type="button"
                      id={`es-tree-item-${item.folderName}`}
                      className={`es-tree-item${active ? ' is-active' : ''}${selected ? ' is-selected' : ''}`}
                      data-project-id={item.projectId}
                      data-selected={selected ? 'true' : 'false'}
                      data-open={active ? 'true' : 'false'}
                      onClick={() => {
                        setSelectedProjectId(item.projectId);
                        if (!item.broken) void openProject(item.projectId);
                      }}
                      onDoubleClick={() => startRename(item.projectId, item.displayName)}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        setSelectedProjectId(item.projectId);
                        setMenu({
                          x: e.clientX,
                          y: e.clientY,
                          id: item.projectId,
                        });
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Delete') {
                          e.preventDefault();
                          setMenu(null);
                          setSelectedProjectId(item.projectId);
                          setPendingDeleteId(item.projectId);
                        }
                      }}
                      title={
                        item.broken
                          ? '项目文件缺失或源视频已被删除（可右键删除该项目目录）'
                          : `${item.displayName}（右键可重命名、打开文件夹或删除）`
                      }
                    >
                      <span className="es-tree-name">
                        {item.broken && <AlertTriangle size={13} className="es-warn-icon" />}
                        {item.displayName}
                      </span>
                      <span className="es-tree-meta">
                        {item.broken
                          ? '无法读取'
                          : `${formatDuration(item.durationSec)} · ${item.width}×${item.height}`}
                      </span>
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {menu &&
        createPortal(
        <div
          ref={menuRef}
          id="es-library-context-menu"
          className="es-context-menu"
          style={{
            left: (menuLayout?.left ?? menu.x) || 0,
            top: (menuLayout?.top ?? menu.y) || 0,
          }}
          role="menu"
          aria-label="资料库项目操作菜单"
          data-project-id={menu.id}
          data-es-occludes-native={menuLayout?.occludes ? '1' : undefined}
          onClick={(e) => e.stopPropagation()}
          onContextMenu={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
        >
          <button
            type="button"
            id="es-menu-rename-project"
            role="menuitem"
            onClick={() => {
              const target = projects.find((p) => p.projectId === menu.id);
              if (target) startRename(menu.id, target.displayName);
            }}
          >
            <Pencil size={14} /> 重命名
          </button>
          <button
            type="button"
            id="es-menu-reveal-project"
            role="menuitem"
            onClick={() => {
              const id = menu.id;
              setMenu(null);
              void revealProject(id);
            }}
          >
            <ExternalLink size={14} /> 打开所在文件夹
          </button>
          <div className="es-context-sep" role="separator" />
          <button
            type="button"
            id="es-menu-delete-project"
            className="es-context-danger"
            role="menuitem"
            onClick={() => {
              const id = menu.id;
              setMenu(null);
              setSelectedProjectId(id);
              setPendingDeleteId(id);
            }}
          >
            <Trash2 size={14} /> 删除
          </button>
        </div>,
        document.body,
      )}

      {pendingDeleteTarget &&
        createPortal(
          <div
            className="es-modal-backdrop"
            onMouseDown={(e) => {
              if (e.target === e.currentTarget && !deleting) setPendingDeleteId(null);
            }}
          >
            <div
              id="es-project-delete-modal"
              className="es-modal es-modal-small"
              role="dialog"
              aria-modal="true"
              aria-label="删除项目确认"
              data-project-id={pendingDeleteTarget.projectId}
            >
              <header className="es-modal-head">
                <h2>删除项目</h2>
                <button
                  type="button"
                  className="es-icon-button"
                  aria-label="关闭删除确认"
                  disabled={deleting}
                  onClick={() => setPendingDeleteId(null)}
                >
                  <X size={15} />
                </button>
              </header>
              <div className="es-modal-body" id="es-project-delete-desc">
                <p className="es-clip-modal-text">
                  确定删除项目「<strong>{pendingDeleteTarget.displayName}</strong>」（文件夹{' '}
                  <code>{pendingDeleteTarget.folderName}</code>）吗？
                </p>
                <ul className="es-project-delete-notes">
                  <li>项目文件夹（含项目内复制的视频、字幕、录音与导出文件）将移入 <strong>Windows 系统回收站</strong>，可在系统回收站中还原。</li>
                  <li>不会删除最初导入时位于电脑其他位置的原始视频文件。</li>
                  {project?.projectId === pendingDeleteTarget.projectId ? (
                    <li>这是当前打开的项目：删除后将立即从左侧列表移除并关闭播放，自动切换到相邻可用项目（无剩余项目时清空选中状态）。</li>
                  ) : (
                    <li>删除成功后立即从左侧列表移除，不影响当前正在播放的其他项目。</li>
                  )}
                </ul>
              </div>
              <footer className="es-project-modal-foot">
                <button
                  type="button"
                  id="es-project-delete-cancel"
                  className="es-button es-button-sm"
                  disabled={deleting}
                  onClick={() => setPendingDeleteId(null)}
                >
                  取消
                </button>
                <button
                  type="button"
                  id="es-project-delete-confirm"
                  className="es-project-delete-confirm-btn"
                  disabled={deleting}
                  onClick={() => void runConfirmDelete()}
                >
                  {deleting ? '正在移入回收站…' : '确认删除'}
                </button>
              </footer>
            </div>
          </div>,
          document.body,
        )}

      <footer className="es-pane-footer">
        <button
          type="button"
          id="es-btn-settings"
          className="es-icon-button"
          title="设置"
          aria-label="打开设置"
          onClick={() => setSettingsOpen(true)}
        >
          <Settings size={16} />
        </button>
        {busy && <span className="es-busy-text">{busy}</span>}
      </footer>
    </aside>
  );
}
