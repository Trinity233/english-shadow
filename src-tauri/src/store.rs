//! 路径解析、JSON 原子读写与资料库索引。

use std::fs;
use std::path::{Path, PathBuf};

use serde::de::DeserializeOwned;
use serde::Serialize;
use tauri::{AppHandle, Manager};

use crate::model::{LibraryEntry, LibraryIndex, ProjectData, Settings};

#[derive(Clone, Debug)]
pub struct Paths {
    pub app_data: PathBuf,
    pub library: PathBuf,
    pub settings_file: PathBuf,
    pub layout_file: PathBuf,
    pub library_file: PathBuf,
    pub cache_dir: PathBuf,
    pub models_dir: PathBuf,
    pub logs_dir: PathBuf,
}

/// 应用数据根目录：%LOCALAPPDATA%\EnglishShadow
/// （不使用安装目录，保证普通用户有读写权限）
fn base_dir(app: &AppHandle) -> PathBuf {
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        return PathBuf::from(local).join("EnglishShadow");
    }
    app.path()
        .app_local_data_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
}

pub fn resolve(app: &AppHandle) -> Result<Paths, String> {
    let app_data = base_dir(app);
    let settings_file = app_data.join("settings.json");
    let settings: Settings = read_json(&settings_file).unwrap_or_default();

    let library = match settings.library_root.as_deref() {
        Some(root) if !root.trim().is_empty() => PathBuf::from(root),
        _ => app_data.join("Library"),
    };

    Ok(Paths {
        library_file: library.join("library.json"),
        layout_file: app_data.join("layout.json"),
        cache_dir: app_data.join("cache"),
        models_dir: app_data.join("models"),
        logs_dir: app_data.join("logs"),
        settings_file,
        library,
        app_data,
    })
}

pub fn ensure_dirs(paths: &Paths) -> Result<(), String> {
    for dir in [
        &paths.app_data,
        &paths.library,
        &paths.cache_dir,
        &paths.models_dir,
        &paths.logs_dir,
    ] {
        fs::create_dir_all(dir)
            .map_err(|e| format!("创建目录失败 {}: {}", dir.display(), e))?;
    }
    Ok(())
}

pub fn read_json<T: DeserializeOwned>(path: &Path) -> Option<T> {
    let text = fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

static TMP_COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

/// 项目文件读-改-写事务：在互斥锁内对「深拷贝候选副本」执行全部关联修改，
/// 任一步骤返回 Err 时直接丢弃候选副本（内存与磁盘均零部分写入）；
/// 全部成功后才通过一次临时文件 + 原子 rename 提交到 project.json。
pub fn mutate_project_file(
    project_json_path: &std::path::Path,
    mutate: impl FnOnce(&mut crate::model::ProjectData) -> Result<(), String>,
) -> Result<crate::model::ProjectData, String> {
    static LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
    let lock = LOCK.get_or_init(|| std::sync::Mutex::new(()));
    let _guard = lock.lock().map_err(|_| "项目文件写锁损坏".to_string())?;
    let project: crate::model::ProjectData = read_json(project_json_path)
        .ok_or_else(|| format!("项目文件缺失或损坏：{}", project_json_path.display()))?;
    let mut candidate = project.clone();
    mutate(&mut candidate)?;
    candidate.updated_at = crate::logging::now_iso();
    write_json_atomic(project_json_path, &candidate)?;
    Ok(candidate)
}

/// 原子写：先写唯一临时文件再替换，避免崩溃/断电损坏数据文件，也避免并发写同一路径时共用 .tmp 冲突。
pub fn write_json_atomic<T: Serialize>(path: &Path, value: &T) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("创建目录失败 {}: {}", parent.display(), e))?;
    }
    let seq = TMP_COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let tmp_name = format!(
        ".{}.{}.{}.tmp",
        path.file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_else(|| "data".to_string()),
        std::process::id(),
        seq
    );
    let tmp = path.with_file_name(tmp_name);
    let text = serde_json::to_string_pretty(value).map_err(|e| e.to_string())?;
    fs::write(&tmp, text.as_bytes())
        .map_err(|e| format!("写入临时文件失败 {}: {}", tmp.display(), e))?;

    // Windows 杀毒/索引器可能短暂占用目标文件：最多重试 4 次再报错
    let mut last_err: Option<std::io::Error> = None;
    for attempt in 0..4 {
        match fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            Err(e) => {
                last_err = Some(e);
                if attempt < 3 {
                    std::thread::sleep(std::time::Duration::from_millis(80 * (attempt + 1)));
                }
            }
        }
    }
    let _ = fs::remove_file(&tmp);
    Err(format!(
        "替换文件失败 {}: {}",
        path.display(),
        last_err.map(|e| e.to_string()).unwrap_or_default()
    ))
}

pub fn read_library(paths: &Paths) -> Result<LibraryIndex, String> {
    Ok(read_json(&paths.library_file).unwrap_or_default())
}

pub fn write_library(paths: &Paths, index: &LibraryIndex) -> Result<(), String> {
    write_json_atomic(&paths.library_file, index)
}

pub fn find_entry(index: &LibraryIndex, project_id: &str) -> Option<LibraryEntry> {
    index
        .projects
        .iter()
        .find(|p| p.project_id == project_id)
        .cloned()
}

/// 生成稳定 ID：前缀 + 纳秒时间戳十六进制。满足 schema 的 `^prj_[a-z0-9]{6,32}$`。
pub fn new_id(prefix: &str) -> String {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{}_{:x}", prefix, nanos)
}

/// 生成不冲突的项目文件夹名：Video_001、Video_002 …
pub fn next_folder_name(library: &Path, existing: &[String]) -> String {
    let mut n = 1u32;
    loop {
        let name = format!("Video_{:03}", n);
        let taken = existing.iter().any(|e| e == &name) || library.join(&name).exists();
        if !taken {
            return name;
        }
        n += 1;
    }
}

/// 校验用户输入的项目名称：不允许路径分隔符、盘符、上跳与保留字符。
pub fn validate_display_name(name: &str) -> Result<String, String> {
    let trimmed = name.trim();
    if trimmed.is_empty() {
        return Err("名称不能为空".to_string());
    }
    if trimmed.chars().count() > 120 {
        return Err("名称过长（最多 120 个字符）".to_string());
    }
    let forbidden = ['\\', '/', ':', '*', '?', '"', '<', '>', '|'];
    if trimmed.chars().any(|c| forbidden.contains(&c)) {
        return Err("名称不能包含 \\ / : * ? \" < > | 等字符".to_string());
    }
    if trimmed == "." || trimmed == ".." {
        return Err("名称无效".to_string());
    }
    Ok(trimmed.to_string())
}

/// 资料库索引项的相对路径必须是资料库的直接一级子目录名（禁止多级路径、反斜杠、上跳或隐藏暂存目录）。
pub fn is_safe_entry_rel_path(rel: &str) -> bool {
    let t = rel.trim();
    !t.is_empty()
        && t.len() <= 120
        && t != "."
        && t != ".."
        && !t.starts_with('.')
        && !t.contains('/')
        && !t.contains('\\')
        && !t.ends_with(".tmp")
}

#[cfg(windows)]
fn is_reparse_point_meta(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
    meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

#[cfg(not(windows))]
fn is_reparse_point_meta(meta: &fs::Metadata) -> bool {
    meta.file_type().is_symlink()
}

/// 判断索引项在磁盘上是否仍是一个有效项目目录：目录存在、含 project.json 且不通过 junction 逃逸资料库根目录。
pub fn entry_project_valid_on_disk(library: &Path, entry: &LibraryEntry) -> bool {
    if !is_safe_entry_rel_path(&entry.rel_path) {
        return false;
    }
    let dir = library.join(&entry.rel_path);
    if !dir.is_dir() || !dir.join("project.json").is_file() {
        return false;
    }
    if let (Ok(canon_dir), Ok(canon_lib)) = (fs::canonicalize(&dir), fs::canonicalize(library)) {
        return canon_dir.parent() == Some(canon_lib.as_path());
    }
    false
}

/// 将 library.json 索引与磁盘真实目录状态对齐（非破坏：只修改 library.json 索引与失效 lastProjectId，从不删除磁盘文件）：
/// 1. 剔除磁盘上文件夹已不存在或 project.json 已不存在的条目（如用户在资源管理器中直接删除项目）；
/// 2. 自动收养资料库根目录下磁盘真实存在、含合法 project.json 但未登记的项目文件夹（如资源管理器拷入或从回收站还原）；
/// 3. 剔除重复 projectId 条目；仅当内容真实变化时才原子写回 library.json；
/// 4. 若 settings.json 的 lastProjectId 指向已移除条目，同步清空，避免重启后残留选中状态。
///
/// 安全保护：若资料库根目录本身当前不可访问（例如移动硬盘未挂载），绝不改写 library.json，直接返回原索引。
pub fn reconcile_library_fs(paths: &Paths) -> Result<(LibraryIndex, Vec<LibraryEntry>), String> {
    // 区分「library.json 不存在」（空库）与「存在但读取/解析失败」（绝不当作空库覆盖）
    let before: LibraryIndex = if paths.library_file.exists() {
        let mut parsed = None;
        for attempt in 0..3 {
            if let Some(v) = read_json::<LibraryIndex>(&paths.library_file) {
                parsed = Some(v);
                break;
            }
            if attempt < 2 {
                std::thread::sleep(std::time::Duration::from_millis(40));
            }
        }
        parsed.ok_or_else(|| format!("library.json 存在但暂时无法读取：{}", paths.library_file.display()))?
    } else {
        LibraryIndex::default()
    };

    if !paths.library.is_dir() {
        return Ok((before.clone(), Vec::new()));
    }

    let mut removed: Vec<LibraryEntry> = Vec::new();
    let mut kept: Vec<LibraryEntry> = Vec::new();
    for entry in before.projects.iter() {
        if !entry_project_valid_on_disk(&paths.library, entry) {
            removed.push(entry.clone());
            continue;
        }
        if kept.iter().any(|k: &LibraryEntry| k.project_id == entry.project_id) {
            removed.push(entry.clone());
            continue;
        }
        kept.push(entry.clone());
    }

    // 扫描资料库直接一级子目录，收养磁盘上有效但未登记的 project.json 项目
    let mut discovered: Vec<LibraryEntry> = Vec::new();
    if let Ok(rd) = fs::read_dir(&paths.library) {
        for de in rd.flatten() {
            let name = de.file_name().to_string_lossy().to_string();
            if name.starts_with('.') || name.ends_with(".tmp") {
                continue;
            }
            let Ok(ft) = de.file_type() else { continue };
            if !ft.is_dir() {
                continue;
            }
            if let Ok(meta) = fs::metadata(de.path()) {
                if is_reparse_point_meta(&meta) {
                    continue;
                }
            }
            if !is_safe_entry_rel_path(&name) {
                continue;
            }
            if kept.iter().any(|k| k.rel_path == name || k.folder_name == name) {
                continue;
            }
            let pj = de.path().join("project.json");
            if !pj.is_file() {
                continue;
            }
            let Some(proj) = read_json::<ProjectData>(&pj) else { continue };
            if proj.project_id.trim().is_empty() || kept.iter().any(|k| k.project_id == proj.project_id) {
                continue;
            }
            if discovered.iter().any(|d: &LibraryEntry| d.project_id == proj.project_id) {
                continue;
            }
            discovered.push(LibraryEntry {
                project_id: proj.project_id,
                folder_name: name.clone(),
                display_name: if proj.display_name.trim().is_empty() {
                    name.clone()
                } else {
                    proj.display_name
                },
                rel_path: name.clone(),
                created_at: if proj.created_at.trim().is_empty() {
                    crate::logging::now_iso()
                } else {
                    proj.created_at
                },
                last_opened_at: None,
            });
        }
    }
    discovered.sort_by(|a, b| a.folder_name.cmp(&b.folder_name));
    kept.extend(discovered);

    let changed = before.projects.len() != kept.len()
        || serde_json::to_string(&before.projects).ok() != serde_json::to_string(&kept).ok();
    if changed {
        for entry in &removed {
            cleanup_project_proxy_cache(paths, &entry.project_id);
        }
        let mut next_index = before.clone();
        next_index.projects = kept.clone();
        write_library(paths, &next_index)?;
        let next_ids: Vec<&str> = kept.iter().map(|k| k.project_id.as_str()).collect();
        if paths.settings_file.exists() {
            if let Some(mut settings) = read_json::<Settings>(&paths.settings_file) {
                let last_invalid = settings
                    .last_project_id
                    .as_deref()
                    .map(|id| !next_ids.contains(&id))
                    .unwrap_or(false);
                if last_invalid {
                    settings.last_project_id = None;
                    if let Err(e) = write_json_atomic(&paths.settings_file, &settings) {
                        crate::logging::warn(&format!("同步清理 settings.lastProjectId 失败：{}", e));
                    }
                }
            }
        }
        return Ok((next_index, removed));
    }

    Ok((before, removed))
}

/// 清理已从资料库移除项目的可再生代理播放缓存目录（仅 `<app_cache>/playback_proxy/<projectId>` 精确子目录）。
/// 绝不触碰项目原始素材（项目本体已由回收站/外部删除流程处理）；跳过符号链接/重解析点防止越界。
pub(crate) fn cleanup_project_proxy_cache(paths: &Paths, project_id: &str) {
    if project_id.is_empty()
        || project_id.len() > 80
        || !project_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
    {
        return;
    }
    let root = paths.cache_dir.join("playback_proxy");
    let dir = root.join(project_id);
    if dir.parent() != Some(root.as_path()) || !dir.exists() {
        return;
    }
    if let Ok(meta) = fs::symlink_metadata(&dir) {
        if meta.file_type().is_symlink() || !meta.is_dir() {
            return;
        }
    }
    if let Err(e) = fs::remove_dir_all(&dir) {
        crate::logging::warn(&format!("清理已移除项目的代理缓存目录失败 {}: {}", dir.display(), e));
    } else {
        crate::logging::info(&format!("已随项目移除清理代理播放缓存目录 project={} path={}", project_id, dir.display()));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{AudioInfo, Source, VideoInfo};

    fn make_paths(tag: &str) -> Paths {
        let root = std::env::temp_dir().join(format!("es_store_test_{}_{}_{}", tag, std::process::id(), std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        let lib = root.join("Library");
        fs::create_dir_all(&lib).unwrap();
        Paths {
            app_data: root.clone(),
            library_file: lib.join("library.json"),
            settings_file: root.join("settings.json"),
            layout_file: root.join("layout.json"),
            cache_dir: root.join("cache"),
            models_dir: root.join("models"),
            logs_dir: root.join("logs"),
            library: lib,
        }
    }

    fn fake_project(id: &str, folder: &str) -> ProjectData {
        ProjectData {
            format: "english-shadow-project".into(),
            schema_version: 1,
            project_id: id.into(),
            display_name: folder.into(),
            created_at: "2026-01-01T00:00:00Z".into(),
            updated_at: "2026-01-01T00:00:00Z".into(),
            source: Source {
                video: VideoInfo {
                    rel_path: "source/original_video.mp4".into(),
                    file_name: None,
                    size_bytes: None,
                    container: None,
                    duration_sec: 10.0,
                    width: 640,
                    height: 360,
                    fps: 25.0,
                    video_codec: None,
                    audio_codec: None,
                    audio_sample_rate: None,
                    audio_channels: None,
                },
                audio: None::<AudioInfo>,
            },
            subtitles: None,
            separation: Default::default(),
            clips: Vec::new(),
            deleted_clips: Vec::new(),
            tracks: Vec::new(),
            ui: Default::default(),
            ai_state: Default::default(),
            subtitle_tracks: Vec::new(),
            active_subtitle_track_id: None,
            secondary_subtitle_track_id: None,
        }
    }

    fn create_project_folder(paths: &Paths, folder: &str, id: &str) -> LibraryEntry {
        let d = paths.library.join(folder);
        fs::create_dir_all(d.join("source")).unwrap();
        write_json_atomic(&d.join("project.json"), &fake_project(id, folder)).unwrap();
        fs::write(d.join("source/original_video.mp4"), b"fake").unwrap();
        LibraryEntry {
            project_id: id.into(),
            folder_name: folder.into(),
            display_name: folder.into(),
            rel_path: folder.into(),
            created_at: "2026-01-01T00:00:00Z".into(),
            last_opened_at: None,
        }
    }

    #[test]
    fn reconcile_library_fs_removes_external_deleted_and_adopts_restored() {
        let paths = make_paths("sync");
        let e1 = create_project_folder(&paths, "Video_001", "prj_aaaaaaa1");
        let e2 = create_project_folder(&paths, "Video_002", "prj_bbbbbbb2");
        create_project_folder(&paths, "Video_003", "prj_ccccccc3");
        write_library(&paths, &LibraryIndex { format: "english-shadow-library".into(), schema_version: 1, projects: vec![e1.clone(), e2.clone()] }).unwrap();
        let mut settings = Settings::default();
        settings.last_project_id = Some("prj_bbbbbbb2".into());
        write_json_atomic(&paths.settings_file, &settings).unwrap();

        // 外部删除 Video_002 整个目录
        fs::remove_dir_all(paths.library.join("Video_002")).unwrap();
        let (idx, removed) = reconcile_library_fs(&paths).unwrap();
        assert_eq!(removed.len(), 1);
        assert_eq!(removed[0].project_id, "prj_bbbbbbb2");
        let ids: Vec<&str> = idx.projects.iter().map(|p| p.project_id.as_str()).collect();
        assert!(ids.contains(&"prj_aaaaaaa1") && ids.contains(&"prj_ccccccc3") && !ids.contains(&"prj_bbbbbbb2"));
        let s = read_json::<Settings>(&paths.settings_file).unwrap();
        assert_eq!(s.last_project_id, None);
        assert_eq!(read_library(&paths).unwrap().projects.len(), 2);

        // 外部删除 project.json（文件夹残留）
        fs::remove_file(paths.library.join("Video_001/project.json")).unwrap();
        let (idx2, _) = reconcile_library_fs(&paths).unwrap();
        assert_eq!(idx2.projects.len(), 1);
        assert_eq!(idx2.projects[0].project_id, "prj_ccccccc3");

        // 外部放回有效项目文件夹（从回收站还原或拷入）→ 自动收养
        let e1b = create_project_folder(&paths, "Video_001_restored", "prj_ddddddd4");
        assert_eq!(e1b.rel_path, "Video_001_restored");
        let (idx3, _) = reconcile_library_fs(&paths).unwrap();
        assert!(idx3.projects.iter().any(|p| p.project_id == "prj_ddddddd4"));

        // 非直接子目录 relPath 拒绝
        let mut evil = e1.clone();
        evil.rel_path = "../escape".into();
        assert!(!entry_project_valid_on_disk(&paths.library, &evil));
        assert!(is_safe_entry_rel_path("Video_001"));
        assert!(!is_safe_entry_rel_path("../Video_001"));

        let _ = fs::remove_dir_all(&paths.app_data);
    }

    #[test]
    fn reconcile_library_fs_preserves_index_when_library_root_missing() {
        let mut paths = make_paths("missing_root");
        let e1 = create_project_folder(&paths, "Video_001", "prj_aaaaaaa1");
        // 将 library_file 放到独立位置，模拟 library 根目录整体暂不可用但索引已持久化
        paths.library_file = paths.app_data.join("library.json");
        write_library(&paths, &LibraryIndex { format: "english-shadow-library".into(), schema_version: 1, projects: vec![e1] }).unwrap();
        let missing_lib = paths.app_data.join("unplugged_library");
        paths.library = missing_lib.clone();
        let (idx, removed) = reconcile_library_fs(&paths).unwrap();
        assert!(removed.is_empty() && idx.projects.len() == 1);
        assert!(!missing_lib.exists(), "根目录不可用时绝不自动重建目录或覆盖索引");
        assert_eq!(read_library(&paths).unwrap().projects.len(), 1);
        let _ = fs::remove_dir_all(&paths.app_data);
    }

    #[test]
    fn reconcile_cleanup_removes_only_removed_project_proxy_cache() {
        let paths = make_paths("proxy_cache_cleanup");
        let e1 = create_project_folder(&paths, "Video_001", "prj_aaaaaaa1");
        let e2 = create_project_folder(&paths, "Video_002", "prj_bbbbbbb2");
        write_library(&paths, &LibraryIndex { format: "english-shadow-library".into(), schema_version: 1, projects: vec![e1, e2] }).unwrap();

        let root = paths.cache_dir.join("playback_proxy");
        let c1 = root.join("prj_aaaaaaa1");
        let c2 = root.join("prj_bbbbbbb2");
        fs::create_dir_all(&c1).unwrap();
        fs::create_dir_all(&c2).unwrap();
        fs::write(c1.join("proxy_test.mp4"), b"proxy1").unwrap();
        fs::write(c2.join("proxy_test.mp4"), b"proxy2").unwrap();

        // 非法 ID 直接忽略
        cleanup_project_proxy_cache(&paths, "../escape");
        assert!(root.exists());

        // 删除项目 1 的源文件夹模拟外部删除，项目 2 保持完好
        fs::remove_dir_all(paths.library.join("Video_001")).unwrap();
        let (_idx, removed) = reconcile_library_fs(&paths).unwrap();
        assert_eq!(removed.len(), 1);
        assert!(removed[0].project_id == "prj_aaaaaaa1");
        assert!(!c1.exists(), "被移除项目的代理缓存目录应被清理");
        assert!(c2.join("proxy_test.mp4").is_file(), "存活项目的代理缓存不得被误删");

        let _ = fs::remove_dir_all(&paths.app_data);
    }
}
