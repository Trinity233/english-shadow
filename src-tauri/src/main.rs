#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! English Shadow 宿主后端（阶段 1）。
//!
//! 职责：资料库与项目管理、媒体信息探测、布局与设置持久化、窗口全屏、运行日志。
//! AI 推理与音视频重处理不在本进程内（阶段 2 起由独立 Python 进程承担）。

mod clips;
mod ebml;
mod export7;
mod mkv;
mod recycle;
mod logging;
mod mic;
pub(crate) mod media;
mod media_compat;
mod mpv_ffi;
mod mpv_player;
mod model;
mod separation;
mod sidecar;
mod storage5;
mod store;
mod theme_studio;
mod subtitle;
mod subtitle_tracks;
mod tasks;
mod waveform;

use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, State};

use model::{
    default_tracks, AiState, LibraryEntry, ProjectData, ProjectSummary, Separation, Settings,
    Source, Subtitles, UiState, VideoInfo,
};
use sidecar::{Sidecar, TranscribeResult};
use subtitle::{SubtitleDoc, SubtitleCue, SubtitleWord};

pub struct AppState {
    pub paths: Mutex<store::Paths>,
    pub cli_import: Mutex<Option<String>>,
    pub sidecar: Sidecar,
    pub tasks: tasks::TaskManager,
    pub subtitle_task: Mutex<SubtitleTaskRuntime>,
}

/// 当前正在进行的字幕识别任务运行时状态（不随前端组件卸载/切换项目丢失）。
#[derive(Clone, Debug, Default)]
pub struct SubtitleTaskRuntime {
    pub running_project_id: Option<String>,
    pub percent: f64,
    pub processed_sec: f64,
    pub total_sec: f64,
    pub eta_sec: Option<f64>,
}

struct SubtitleTaskGuard {
    app: AppHandle,
    project_id: String,
}

impl Drop for SubtitleTaskGuard {
    fn drop(&mut self) {
        if let Some(st) = self.app.try_state::<AppState>() {
            if let Ok(mut rt) = st.subtitle_task.lock() {
                if rt.running_project_id.as_deref() == Some(self.project_id.as_str()) {
                    *rt = SubtitleTaskRuntime::default();
                }
            }
        }
    }
}

fn persist_subtitle_task_status(paths: &store::Paths, project_id: &str, status: &str, error_message: Option<String>) {
    let Ok(index) = store::read_library(paths) else { return };
    let Some(entry) = store::find_entry(&index, project_id) else { return };
    let file = project_dir(paths, &entry).join("project.json");
    let st = status.to_string();
    if let Err(e) = store::mutate_project_file(&file, |latest| {
        latest.ai_state.subtitle_task.status = st.clone();
        latest.ai_state.subtitle_task.updated_at = Some(logging::now_iso());
        latest.ai_state.subtitle_task.error_message = error_message.clone();
        Ok(())
    }) {
        logging::warn(&format!("更新字幕任务状态失败：{}", e));
    }
}

type CmdResult<T> = Result<T, String>;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AppInit {
    app_version: String,
    library_root: String,
    settings: Settings,
    layout: serde_json::Value,
    projects: Vec<ProjectSummary>,
    last_project_id: Option<String>,
    cli_import: Option<String>,
    ffprobe_path: Option<String>,
}

pub(crate) fn paths_of(state: &State<AppState>) -> store::Paths {
    state.paths.lock().expect("paths lock poisoned").clone()
}

pub(crate) fn read_settings(paths: &store::Paths) -> Settings {
    store::read_json(&paths.settings_file).unwrap_or_default()
}

/// 从用户设置读取 ASR 模型下载源；仅接受纯 HTTPS 主机名，避免误填本地或带凭据的地址。
/// 返回 None 时由 Python sidecar 使用默认镜像（hf-mirror.com）。
pub(crate) fn asr_endpoint(settings: &Settings) -> Option<String> {
    let raw = settings
        .extra
        .get("audioTranscribe")
        .and_then(|v| v.get("mirror"))
        .and_then(|v| v.as_str())?
        .trim();
    if raw.is_empty() || raw == "default" || raw == "https://hf-mirror.com" {
        return None;
    }
    let normalized = raw.trim_end_matches('/');
    if !normalized.starts_with("https://") {
        return None;
    }
    let host = &normalized["https://".len()..];
    if host.is_empty()
        || host.contains('/')
        || host.contains('\\')
        || host.contains('@')
        || host.chars().any(|c| c.is_whitespace() || c.is_control())
    {
        return None;
    }
    Some(normalized.to_string())
}

pub(crate) fn write_settings(paths: &store::Paths, settings: &Settings) -> CmdResult<()> {
    store::write_json_atomic(&paths.settings_file, settings)
}

pub(crate) fn project_dir(paths: &store::Paths, entry: &LibraryEntry) -> PathBuf {
    paths.library.join(&entry.rel_path)
}

/// 若磁盘上存在有效字幕文件而 project.json 的 subtitles 引用为 None（例如旧版无确认清空被取消），
/// 非破坏地恢复引用元数据，不删除文件、不重新识别。
fn heal_subtitles_ref(dir: &std::path::Path, project: &mut ProjectData) -> bool {
    if project.subtitles.is_some() || !project.subtitle_tracks.is_empty() {
        return false;
    }
    if let Ok(Some(doc)) = subtitle::load_subtitles(dir) {
        if !doc.cues.is_empty() {
            let count = doc.cue_count() as u32;
            let has_words = doc.has_word_timestamps();
            project.subtitles = Some(Subtitles {
                srt: "subtitles/subtitles.srt".to_string(),
                vtt: "subtitles/subtitles.vtt".to_string(),
                language: doc.language,
                engine: doc.engine,
                model: doc.model,
                generated_at: doc.generated_at,
                edited: doc.edited,
                cue_count: count,
                word_timestamps: has_words,
            });
            return true;
        }
    }
    false
}

pub(crate) fn summary_of(paths: &store::Paths, entry: &LibraryEntry) -> ProjectSummary {
    let file = project_dir(paths, &entry).join("project.json");
    match store::read_json::<ProjectData>(&file) {
        Some(mut p) => {
            let dir = project_dir(paths, &entry);
            heal_subtitles_ref(&dir, &mut p);
            // 用户通过资源管理器删除项目内源视频文件时，将条目如实标记为不可打开（仍可右键删除残留目录）
            let video_missing = !dir.join(&p.source.video.rel_path).is_file();
            ProjectSummary {
            project_id: entry.project_id.clone(),
            folder_name: entry.folder_name.clone(),
            display_name: entry.display_name.clone(),
            rel_path: entry.rel_path.clone(),
            created_at: entry.created_at.clone(),
            last_opened_at: entry.last_opened_at.clone(),
            duration_sec: p.source.video.duration_sec,
            width: p.source.video.width,
            height: p.source.video.height,
            has_subtitles: p.subtitles.is_some(),
            separation_status: p.separation.status.clone(),
            broken: video_missing,
        }
        }
        None => ProjectSummary {
            project_id: entry.project_id.clone(),
            folder_name: entry.folder_name.clone(),
            display_name: entry.display_name.clone(),
            rel_path: entry.rel_path.clone(),
            created_at: entry.created_at.clone(),
            last_opened_at: entry.last_opened_at.clone(),
            duration_sec: 0.0,
            width: 0,
            height: 0,
            has_subtitles: false,
            separation_status: "unknown".to_string(),
            broken: true,
        },
    }
}

#[tauri::command]
fn app_init(state: State<AppState>) -> CmdResult<AppInit> {
    let paths = paths_of(&state);
    let settings = read_settings(&paths);
    let index = match store::reconcile_library_fs(&paths) {
        Ok((idx, removed)) => {
            if !removed.is_empty() {
                logging::info(&format!(
                    "启动资料库对账自动移除磁盘不存在条目 {} 个：{}",
                    removed.len(),
                    removed.iter().map(|e| e.folder_name.as_str()).collect::<Vec<_>>().join(",")
                ));
            }
            idx
        }
        Err(e) => {
            logging::warn(&format!("资料库对账暂时失败，回退读取 library.json：{}", e));
            store::read_library(&paths)?
        }
    };
    let projects: Vec<ProjectSummary> = index
        .projects
        .iter()
        .map(|entry| summary_of(&paths, entry))
        .collect();
    let layout = store::read_json::<serde_json::Value>(&paths.layout_file)
        .unwrap_or(serde_json::Value::Null);
    let last_project_id = settings.last_project_id.clone();
    let cli_import = state
        .cli_import
        .lock()
        .expect("cli lock poisoned")
        .take();

    Ok(AppInit {
        app_version: env!("CARGO_PKG_VERSION").to_string(),
        library_root: paths.library.to_string_lossy().to_string(),
        settings,
        layout,
        projects,
        last_project_id,
        cli_import,
        ffprobe_path: media::resolve_tool("ffprobe").map(|p| p.to_string_lossy().to_string()),
    })
}

fn read_reconciled_index(paths: &store::Paths) -> Result<crate::model::LibraryIndex, String> {
    store::reconcile_library_fs(paths)
        .map(|(i, _)| i)
        .or_else(|e| {
            logging::warn(&format!("资料库对账暂时失败，回退读取 library.json：{}", e));
            store::read_library(paths)
        })
}

#[derive(serde::Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct ProjectListSyncResult {
    pub projects: Vec<ProjectSummary>,
    pub removed_project_ids: Vec<String>,
}

#[tauri::command]
fn list_projects(state: State<AppState>) -> CmdResult<Vec<ProjectSummary>> {
    let paths = paths_of(&state);
    let index = read_reconciled_index(&paths)?;
    Ok(index
        .projects
        .iter()
        .map(|entry| summary_of(&paths, entry))
        .collect())
}

/// 前端定时/窗口聚焦时调用的轻量对账接口：同步磁盘外部删除/恢复与列表索引，并返回本次移除的 projectId 列表。
#[tauri::command]
fn sync_projects(state: State<AppState>) -> CmdResult<ProjectListSyncResult> {
    let paths = paths_of(&state);
    let (index, removed) = store::reconcile_library_fs(&paths)?;
    if !removed.is_empty() {
        logging::info(&format!(
            "外部文件系统变更同步：从资料库列表移除 {} 个已不存在条目 [{}]",
            removed.len(),
            removed.iter().map(|e| e.folder_name.as_str()).collect::<Vec<_>>().join(",")
        ));
    }
    Ok(ProjectListSyncResult {
        projects: index
            .projects
            .iter()
            .map(|entry| summary_of(&paths, entry))
            .collect(),
        removed_project_ids: removed.into_iter().map(|e| e.project_id).collect(),
    })
}

/// 左侧资料库右键删除项目：校验确认与目录严格边界、拒绝运行中任务占用，将项目文件夹整体送入 Windows 回收站，
/// 随后原子更新 library.json 索引与失效 lastProjectId，返回最新列表供前端立即同步选中态与打开态。
#[tauri::command]
fn delete_project(
    state: State<AppState>,
    project_id: String,
    confirm: bool,
) -> CmdResult<ProjectListSyncResult> {
    if !confirm {
        return Err("删除项目必须经过用户确认（confirm=true）".to_string());
    }
    let pid = project_id.trim();
    if pid.is_empty()
        || pid.len() > 80
        || pid.contains('/')
        || pid.contains('\\')
        || pid.contains("..")
        || pid.contains('\0')
    {
        return Err("项目 ID 不合法，拒绝删除".to_string());
    }
    let paths = paths_of(&state);
    let (index, _) = store::reconcile_library_fs(&paths)?;

    let build_result = |removed_ids: Vec<String>| -> CmdResult<ProjectListSyncResult> {
        let idx = read_reconciled_index(&paths)?;
        Ok(ProjectListSyncResult {
            projects: idx
                .projects
                .iter()
                .map(|entry| summary_of(&paths, entry))
                .collect(),
            removed_project_ids: removed_ids,
        })
    };

    let Some(entry) = store::find_entry(&index, pid) else {
        // 幂等：若用户已在资源管理器中删除该条目，直接保证列表与索引一致并返回成功
        logging::info(&format!("delete_project 幂等命中（条目已不在索引）project={}", pid));
        return build_result(vec![pid.to_string()]);
    };

    if state
        .tasks
        .list(Some(pid))
        .iter()
        .any(|t| !t.status.is_terminal())
    {
        return Err(
            "该项目仍有正在运行的后台任务（字幕识别/音源分离/视频导出），请先取消或等待任务结束后再删除"
                .to_string(),
        );
    }

    let dir = project_dir(&paths, &entry);
    if !dir.exists() {
        store::reconcile_library_fs(&paths)?;
        return build_result(vec![pid.to_string()]);
    }
    if !dir.is_dir() {
        return Err("目标路径不是项目文件夹，拒绝删除".to_string());
    }

    let canon_lib = std::fs::canonicalize(&paths.library)
        .map_err(|e| format!("解析资料库根目录失败：{}", e))?;
    let canon_dir = std::fs::canonicalize(&dir)
        .map_err(|e| format!("解析项目文件夹失败：{}", e))?;
    if canon_dir == canon_lib
        || canon_dir.parent() != Some(canon_lib.as_path())
        || !store::is_safe_entry_rel_path(&entry.rel_path)
    {
        return Err("目标目录不在资料库直接子目录范围内，安全策略拒绝删除".to_string());
    }

    // 非破坏删除：整体送入 Windows 系统回收站（可从回收站还原），成功后目录应从原路径消失
    let mut last_err: Option<String> = None;
    let mut removed_ok = false;
    for attempt in 0..3 {
        match recycle::move_path_to_windows_recycle_bin(&canon_dir) {
            Ok(()) if !dir.exists() => {
                removed_ok = true;
                last_err = None;
                break;
            }
            Ok(()) => {
                last_err = Some("回收站操作已返回，但项目文件夹仍被占用未移除".to_string());
            }
            Err(e) => {
                last_err = Some(e);
            }
        }
        if attempt < 2 {
            std::thread::sleep(std::time::Duration::from_millis(250 * (attempt + 1)));
        }
    }
    if !removed_ok {
        let msg = last_err.unwrap_or_else(|| "未知原因导致删除未完成".to_string());
        logging::error(&format!(
            "delete_project 失败（项目数据未从索引移除）project={} folder={} err={}",
            pid, entry.folder_name, msg
        ));
        return Err(format!("{}。项目列表与磁盘原目录保持不变。", msg));
    }

    logging::info(&format!(
        "delete_project 成功（已移入 Windows 回收站，可从回收站还原）project={} folder={} dir={}",
        pid,
        entry.folder_name,
        dir.display()
    ));
    build_result(vec![pid.to_string()])
}

// ---------------------------------------------------------------------------
// MKV 内嵌字幕 / 图像原始素材 / 同名外挂字幕薄包装命令（业务逻辑在 mkv.rs，纯 paths 参数便于单测）
// ---------------------------------------------------------------------------

#[tauri::command]
fn mkv_scan_project_subtitles(
    state: State<AppState>,
    project_id: String,
    external_dir_override: Option<String>,
) -> CmdResult<mkv::MkvSubtitleScanResult> {
    let paths = paths_of(&state);
    mkv::scan_project(&paths, &project_id, external_dir_override)
}

#[tauri::command]
fn mkv_extract_text_preview(
    state: State<AppState>,
    project_id: String,
    stream_index: i64,
) -> CmdResult<subtitle_tracks::ImportPreview> {
    let paths = paths_of(&state);
    mkv::inspect_embedded_text(&paths, &project_id, stream_index)
}

#[tauri::command]
fn mkv_import_tracks(
    state: State<AppState>,
    project_id: String,
    options: mkv::MkvImportOptions,
) -> CmdResult<mkv::MkvImportSummary> {
    let paths = paths_of(&state);
    mkv::import_selected(&paths, &project_id, options)
}

#[tauri::command]
fn mkv_extract_image_assets(
    state: State<AppState>,
    project_id: String,
    stream_indices: Vec<i64>,
) -> CmdResult<mkv::MkvImageExtractSummary> {
    let paths = paths_of(&state);
    mkv::extract_image_assets(&paths, &project_id, stream_indices)
}

/// 导入本地视频：复制到新项目文件夹（不移动、不删除、不覆盖原文件），
/// 读取媒体信息并创建 project.json。
#[tauri::command]
fn import_video(state: State<AppState>, src_path: String) -> CmdResult<ProjectData> {
    let paths = paths_of(&state);
    store::ensure_dirs(&paths)?;

    let src = PathBuf::from(&src_path);
    if !src.is_file() {
        return Err(format!("文件不存在：{}", src_path));
    }

    let mut index = store::read_library(&paths)?;
    let existing: Vec<String> = index
        .projects
        .iter()
        .map(|p| p.folder_name.clone())
        .collect();
    let folder = store::next_folder_name(&paths.library, &existing);
    let dir = paths.library.join(&folder);
    if dir.exists() {
        return Err(format!("目标项目文件夹已存在：{}", folder));
    }

    for sub in ["source", "subtitles", "audio", "recordings", "exports"] {
        std::fs::create_dir_all(dir.join(sub))
            .map_err(|e| format!("创建项目目录失败（{}）：{}", sub, e))?;
    }

    let ext = src
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("mp4")
        .to_lowercase();
    let file_name = format!("original_video.{}", ext);
    let dest = dir.join("source").join(&file_name);

    // 复制而非移动：用户原文件保持不变
    std::fs::copy(&src, &dest).map_err(|e| {
        let _ = std::fs::remove_dir_all(&dir);
        format!("复制视频失败：{}", e)
    })?;

    // 校验副本大小，避免静默产生不完整素材
    let src_size = std::fs::metadata(&src).map(|m| m.len()).unwrap_or(0);
    let copied = std::fs::metadata(&dest).map(|m| m.len()).unwrap_or(0);
    if copied == 0 || (src_size > 0 && copied != src_size) {
        let _ = std::fs::remove_dir_all(&dir);
        return Err(format!(
            "复制校验失败：源文件 {} 字节，副本 {} 字节",
            src_size, copied
        ));
    }
    let size_bytes = Some(copied);

    // 探测媒体信息：优先探测副本，失败时回退探测源文件，两者都失败才报错。
    // （源文件可能位于受保护目录，子进程 ffprobe 无法读取；副本位于应用资料库内。）
    let info = match media::probe_with_retry(&dest, 5) {
        Ok(info) => info,
        Err(copy_err) => match media::probe_with_retry(&src, 3) {
            Ok(info) => info,
            Err(src_err) => {
                let _ = std::fs::remove_dir_all(&dir);
                let message = format!(
                    "无法解析视频文件（副本：{}；源文件：{}）",
                    copy_err, src_err
                );
                logging::error(&format!("import_video probe failed: {}", message));
                return Err(message);
            }
        },
    };

    let now = logging::now_iso();
    let project = ProjectData {
        format: "english-shadow-project".to_string(),
        schema_version: 1,
        project_id: store::new_id("prj"),
        display_name: folder.clone(),
        created_at: now.clone(),
        updated_at: now.clone(),
        source: Source {
            video: VideoInfo {
                rel_path: format!("source/{}", file_name),
                file_name: Some(file_name.clone()),
                size_bytes,
                container: Some(ext.clone()),
                duration_sec: info.duration_sec,
                width: info.width,
                height: info.height,
                fps: info.fps,
                video_codec: info.video_codec,
                audio_codec: info.audio_codec,
                audio_sample_rate: info.audio_sample_rate,
                audio_channels: info.audio_channels,
            },
            audio: None,
        },
        subtitles: None,
        separation: Separation::default(),
        clips: Vec::new(),
        deleted_clips: Vec::new(),
        tracks: default_tracks(),
        ui: UiState::default(),
        ai_state: AiState::default(),
            subtitle_tracks: Vec::new(),
            active_subtitle_track_id: None,
            secondary_subtitle_track_id: None,
    };

    store::write_json_atomic(&dir.join("project.json"), &project)?;
    if ext == "mkv" {
        // 记录原始 MKV 所在目录与文件名，供同目录同名/语言后缀外挂字幕严格匹配使用（不修改原文件）
        let _ = mkv::save_import_context(&dir, &src);
    }

    index.projects.push(LibraryEntry {
        project_id: project.project_id.clone(),
        folder_name: folder.clone(),
        display_name: folder.clone(),
        rel_path: folder.clone(),
        created_at: now.clone(),
        last_opened_at: Some(now.clone()),
    });
    store::write_library(&paths, &index)?;

    let mut settings = read_settings(&paths);
    settings.last_project_id = Some(project.project_id.clone());
    write_settings(&paths, &settings)?;

    logging::info(&format!(
        "import_video ok project={} folder={} duration={:.2}s {}x{} fps={:.3}",
        project.project_id, folder, info.duration_sec, info.width, info.height, info.fps
    ));

    Ok(project)
}

#[tauri::command]
fn load_project(state: State<AppState>, project_id: String) -> CmdResult<ProjectData> {
    let paths = paths_of(&state);
    let mut index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let file = project_dir(&paths, &entry).join("project.json");
    let mut project: ProjectData = store::read_json(&file)
        .ok_or_else(|| format!("项目文件缺失或损坏：{}", file.display()))?;
    let dir = project_dir(&paths, &entry);

    // 阶段 3：若上次分离因应用退出/崩溃中断而遗留 running 状态（当前进程并无进行中的 AI 任务），
    // 打开项目时自动恢复为 done（若已有旧版本产物）或 none，保证重启恢复真实可信。
    let stems_exist = separation::stem_files_exist(&dir, &project);
    if !state.sidecar.is_kind_busy(sidecar::BusyKind::Separation)
        && separation::recover_stale_running(&mut project, stems_exist)
    {
        store::write_json_atomic(&file, &project)?;
        logging::warn(&format!(
            "project {} 存在中断遗留的 separation running 状态，已恢复",
            project_id
        ));
    }

    if project.ai_state.subtitle_task.status == "running"
        && state.tasks.find_active_by_kind("transcribe", Some(&project_id)).is_none()
    {
        let _ = store::mutate_project_file(&file, |p| {
            p.ai_state.subtitle_task.status = "cancelled".to_string();
            p.ai_state.subtitle_task.error_message = Some("上次应用退出时识别未完成，已恢复状态".to_string());
            p.ai_state.subtitle_task.updated_at = Some(logging::now_iso());
            Ok(())
        });
        project = store::read_json(&file).unwrap_or(project);
    }

    if heal_subtitles_ref(&dir, &mut project) {
        let _ = store::write_json_atomic(&file, &project);
        logging::info(&format!("load_project 自愈恢复字幕引用 project={}", project_id));
    }

    // 多字幕轨道迁移与对账（legacy AI 字幕非破坏迁移为一条轨道；同步激活轨道镜像与 project.subtitles）
    let sub_tracks_changed = subtitle_tracks::ensure_reconciled(&dir, &mut project).unwrap_or(false);

    // 关联域非破坏自愈：清理历史遗留的孤儿录音轨（指向已删除片段/软删录音）与失效选中/人声引用；
    // 绝不删除背景声、原始人声或混合音轨，绝不触碰磁盘录音文件。
    let before_tracks = serde_json::to_string(&project.tracks).unwrap_or_default();
    let before_sep = serde_json::to_string(&project.separation).unwrap_or_default();
    let before_ui = (
        project.ui.selected_clip_id.clone(),
        project.ui.selected_track_id.clone(),
        project.ui.active_voice.clone(),
    );
    clips::reconcile_clip_domain_in(&mut project);
    // 历史项目遗留分离波形与孤儿分离引用自愈：仅清理归属已删除片段/失效文件的分离引用，绝不触碰合法手动分离与磁盘文件
    let orphan_sep = clips::reconcile_orphan_separation_in(Some(&dir), &mut project);
    let after_ui = (
        project.ui.selected_clip_id.clone(),
        project.ui.selected_track_id.clone(),
        project.ui.active_voice.clone(),
    );
    if sub_tracks_changed
        || before_tracks != serde_json::to_string(&project.tracks).unwrap_or_default()
        || before_sep != serde_json::to_string(&project.separation).unwrap_or_default()
        || before_ui != after_ui
    {
        if let Err(e) = store::write_json_atomic(&file, &project) {
            logging::warn(&format!("load_project 关联域自愈落盘失败 project={} err={}", project_id, e));
        } else {
            logging::info(&format!(
                "load_project 关联域/分离波形自愈完成 project={} tracks={} removedSepHistory={} sepActiveCleared={} sepSwitchedTo={:?} selectedClip={:?} selectedTrack={:?} activeVoice={:?}",
                project_id,
                project.tracks.len(),
                orphan_sep.removed_history,
                orphan_sep.active_cleared,
                orphan_sep.active_switched_to,
                project.ui.selected_clip_id,
                project.ui.selected_track_id,
                project.ui.active_voice
            ));
        }
    }

    if let Some(p) = index.projects.iter_mut().find(|p| p.project_id == project_id) {
        p.last_opened_at = Some(logging::now_iso());
    }
    store::write_library(&paths, &index)?;

    let mut settings = read_settings(&paths);
    settings.last_project_id = Some(project_id.clone());
    write_settings(&paths, &settings)?;

    logging::info(&format!("load_project {}", project_id));
    Ok(project)
}

/// 返回项目源视频的绝对路径（前端通过 asset 协议播放）。
#[tauri::command]
fn resolve_project_video(state: State<AppState>, project_id: String) -> CmdResult<String> {
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let file = project_dir(&paths, &entry).join("project.json");
    let project: ProjectData =
        store::read_json(&file).ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    let video = project_dir(&paths, &entry).join(&project.source.video.rel_path);
    if !video.is_file() {
        return Err(format!("视频文件缺失：{}", video.display()));
    }
    Ok(video.to_string_lossy().to_string())
}

#[tauri::command]
fn save_project_ui(
    state: State<AppState>,
    project_id: String,
    last_playhead_sec: f64,
    selected_track_id: Option<String>,
    selected_clip_id: Option<String>,
) -> CmdResult<()> {
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let file = project_dir(&paths, &entry).join("project.json");

    store::mutate_project_file(&file, |project| {
        project.ui.last_playhead_sec = last_playhead_sec.max(0.0);
        // selected_track_id 显式支持清空（删除音轨后须持久化 None，不能残留已删 trackId）
        project.ui.selected_track_id = selected_track_id;
        // 若前端传来的选中音轨已不在有效活动轨中，服务端强制清除防脏引用
        if let Some(sid) = &project.ui.selected_track_id {
            if !project.tracks.iter().any(|t| &t.track_id == sid && t.deleted_at.is_none()) {
                project.ui.selected_track_id = None;
            }
        }
        // selected_clip_id 同样显式支持清空（删除最后一个选中片段后不能保留磁盘上的旧 ID）；
        // 仅接受当前活跃片段集合内真实存在的 ID
        project.ui.selected_clip_id = selected_clip_id.filter(|cid| {
            project.clips.iter().any(|c| &c.clip_id == cid)
        });
        if let Some(av) = project.ui.active_voice.clone() {
            let valid = av == "original"
                || project
                    .clips
                    .iter()
                    .flat_map(|c| c.recordings.iter())
                    .any(|r| r.recording_id == av && r.deleted_at.is_none());
            if !valid {
                project.ui.active_voice = Some("original".to_string());
            }
        }
        Ok(())
    })?;
    Ok(())
}

/// 重命名项目文件夹：仅改文件夹名与显示名，projectId 与内部相对路径保持不变。
#[tauri::command]
fn rename_project(
    state: State<AppState>,
    project_id: String,
    new_name: String,
) -> CmdResult<ProjectSummary> {
    let paths = paths_of(&state);
    let name = store::validate_display_name(&new_name)?;
    if name.ends_with('.') || name.chars().any(|c| (c as u32) < 0x20) {
        return Err("文件夹名称不能以点号结尾，也不能包含控制字符".to_string());
    }
    let upper = name.to_ascii_uppercase();
    let reserved = matches!(
        upper.as_str(),
        "CON" | "PRN" | "AUX" | "NUL"
            | "COM1" | "COM2" | "COM3" | "COM4" | "COM5" | "COM6" | "COM7" | "COM8" | "COM9"
            | "LPT1" | "LPT2" | "LPT3" | "LPT4" | "LPT5" | "LPT6" | "LPT7" | "LPT8" | "LPT9"
    );
    if reserved {
        return Err(format!("名称「{}」是 Windows 保留设备名，不能用作文件夹名", name));
    }
    let mut index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;

    let current = project_dir(&paths, &entry);
    let target = paths.library.join(&name);
    if target.exists() && target != current {
        return Err(format!("已存在同名文件夹：{}", name));
    }

    if target != current {
        std::fs::rename(&current, &target).map_err(|e| {
            format!(
                "重命名项目文件夹失败（若当前项目视频仍在播放占用，请先暂停或切换项目后重试）：{}",
                e
            )
        })?;
    }

    let file = target.join("project.json");
    store::mutate_project_file(&file, |project| {
        project.display_name = name.clone();
        project.updated_at = logging::now_iso();
        Ok(())
    })?;

    if let Some(p) = index.projects.iter_mut().find(|p| p.project_id == project_id) {
        p.folder_name = name.clone();
        p.display_name = name.clone();
        p.rel_path = name.clone();
    }
    store::write_library(&paths, &index)?;

    let updated = store::find_entry(&index, &project_id)
        .ok_or_else(|| "内部错误：重命名后找不到项目".to_string())?;
    logging::info(&format!("rename_project {} -> {}", project_id, name));
    Ok(summary_of(&paths, &updated))
}

/// 保存设置。阶段 1 仅接受外观与快捷键覆盖；资料库位置变更属于阶段 5。
#[tauri::command]
fn save_settings(state: State<AppState>, settings: Settings) -> CmdResult<()> {
    let paths = paths_of(&state);
    let mut current = read_settings(&paths);
    current.appearance = settings.appearance;
    current.shortcuts = settings.shortcuts;
    // 阶段 3：允许保存分离相关偏好（provider / hopSec 等非敏感配置），其余 extra 不盲目透传
    if let Some(sep_prefs) = settings.extra.get("audioSeparation") {
        current
            .extra
            .insert("audioSeparation".to_string(), sep_prefs.clone());
    }
    if let Some(rec_prefs) = settings.extra.get("audioRecording") {
        current
            .extra
            .insert("audioRecording".to_string(), rec_prefs.clone());
    }
    if let Some(asr_prefs) = settings.extra.get("audioTranscribe") {
        current
            .extra
            .insert("audioTranscribe".to_string(), asr_prefs.clone());
    }
    // AI 主题服务非敏感配置可存 settings.json；强制剥离任何疑似密钥字段，密钥只准存 Windows 凭据管理器
    if let Some(theme_ai) = settings.extra.get("themeAi") {
        let mut safe_cfg = theme_ai.clone();
        if let Some(obj) = safe_cfg.as_object_mut() {
            obj.remove("apiKey");
            obj.remove("api_key");
            obj.remove("key");
            obj.remove("secret");
        }
        current.extra.insert("themeAi".to_string(), safe_cfg);
    }
    write_settings(&paths, &current)
}

#[tauri::command]
fn save_layout(state: State<AppState>, layout: serde_json::Value) -> CmdResult<()> {
    let paths = paths_of(&state);
    store::write_json_atomic(&paths.layout_file, &layout)
}

/// 选择视频文件。
/// 使用插件的**非阻塞**回调式 API + 异步通道，避免阻塞异步运行时与主线程
/// （阶段 1 实测发现 `blocking_pick_file` 会导致对话框无法完成选择）。
#[tauri::command]
async fn pick_video_file(app: AppHandle) -> CmdResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let (tx, mut rx) = tauri::async_runtime::channel::<Option<String>>(1);

    app.dialog()
        .file()
        .add_filter(
            "视频文件",
            &["mp4", "mkv", "mov", "avi", "webm", "m4v", "flv", "wmv", "ts"],
        )
        .pick_file(move |path| {
            let value = path
                .and_then(|p| p.into_path().ok())
                .map(|pb| pb.to_string_lossy().to_string());
            let _ = tx.try_send(value);
        });

    logging::info("pick_video_file: dialog opened");
    let picked = rx.recv().await.flatten();
    match &picked {
        Some(path) => logging::info(&format!("pick_video_file: selected {}", path)),
        None => logging::info("pick_video_file: cancelled"),
    }
    Ok(picked)
}

/// 打开文件夹。
/// 使用 opener 插件（走系统 ShellExecute），新窗口会被激活到前台；
/// 直接 spawn explorer.exe 时窗口可能出现在应用后面，用户看不到。
#[tauri::command]
fn open_in_explorer(app: AppHandle, path: String) -> CmdResult<()> {
    use tauri_plugin_opener::OpenerExt;

    let target = PathBuf::from(&path);
    let dir = if target.is_dir() {
        target
    } else {
        target
            .parent()
            .map(|p| p.to_path_buf())
            .ok_or_else(|| "路径无效".to_string())?
    };

    app.opener()
        .open_path(dir.to_string_lossy().to_string(), None::<&str>)
        .map_err(|e| format!("无法打开文件夹：{}", e))?;

    logging::info(&format!("open_in_explorer {}", dir.display()));
    Ok(())
}

#[tauri::command]
fn reveal_project(state: State<AppState>, app: AppHandle, project_id: String) -> CmdResult<()> {
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    open_in_explorer(app, project_dir(&paths, &entry).to_string_lossy().to_string())
}

/// 真正的桌面窗口全屏（不是放大播放器区域）。
#[tauri::command]
fn set_fullscreen(window: tauri::WebviewWindow, value: bool) -> CmdResult<()> {
    window.set_fullscreen(value).map_err(|e| e.to_string())?;
    mpv_player::schedule_fullscreen_rect_sync(window.clone());
    logging::info(&format!("set_fullscreen {}", value));
    Ok(())
}

#[tauri::command]
fn is_fullscreen(window: tauri::WebviewWindow) -> CmdResult<bool> {
    window.is_fullscreen().map_err(|e| e.to_string())
}

/// 通过 Windows 原生 ShowCursor 直接隐藏/恢复系统光标。
/// 不采用 tao `set_cursor_visible`（其内部受 CursorFlags::IN_WINDOW 门控，光标位于 WebView2 子 HWND 上时
/// 会被 tao 误判不在父窗口内从而不隐藏、甚至主动 ShowCursor(true) 造成二次隐藏失效与状态竞争）。
/// 用原子布尔保证 ShowCursor 严格成对调用（避免计数器失衡），并配合前端 CSS cursor:none 控制 WebView2 的 WM_SETCURSOR。
#[tauri::command]
fn set_cursor_visible(window: tauri::WebviewWindow, visible: bool) -> CmdResult<()> {
    #[cfg(windows)]
    {
        use std::sync::atomic::{AtomicBool, Ordering};
        use windows::Win32::UI::WindowsAndMessaging::ShowCursor;
        static CURSOR_HIDDEN: AtomicBool = AtomicBool::new(false);

        // Win32 ShowCursor 计数器是线程相关的：统一投递到同一个主窗口 UI 线程执行，保证严格配对
        window
            .run_on_main_thread(move || {
                if visible {
                    if CURSOR_HIDDEN.swap(false, Ordering::SeqCst) {
                        unsafe {
                            ShowCursor(true);
                        }
                        logging::info("cursor native ShowCursor(true) -> visible");
                    }
                } else if !CURSOR_HIDDEN.swap(true, Ordering::SeqCst) {
                    unsafe {
                        ShowCursor(false);
                    }
                    logging::info("cursor native ShowCursor(false) -> hidden");
                }
            })
            .map_err(|e| format!("调度光标切换失败：{}", e))?;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let _ = visible;
        Ok(())
    }
}

#[tauri::command]
fn log_event(level: String, message: String) -> CmdResult<()> {
    let level = match level.as_str() {
        "ERROR" => "ERROR",
        "WARN" => "WARN",
        _ => "INFO",
    };
    logging::log(level, &format!("[ui] {}", message));
    Ok(())
}

// ---------------------------------------------------------------------------
// 阶段 2：字幕识别
// ---------------------------------------------------------------------------

/// 定位 AI 运行时与 sidecar 脚本。
///
/// 顺序：环境变量 → 可执行文件附近的 `ai/` → 开发期工作区 `ai/`。
/// 开发期可执行文件位于 `src-tauri/target/debug/`，因此需要向上多级查找。
pub(crate) fn resolve_ai_paths() -> (Option<String>, Option<String>) {
    let mut python: Option<String> = None;
    let mut script: Option<String> = None;

    let mut roots: Vec<PathBuf> = Vec::new();
    if let Ok(dir) = std::env::var("ES_AI_DIR") {
        roots.push(PathBuf::from(dir));
    }
    if let Ok(exe) = std::env::current_exe() {
        // exe 同级、上级、上上级、上上上级
        let mut cursor = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..5 {
            match cursor {
                Some(dir) => {
                    roots.push(dir.join("ai"));
                    cursor = dir.parent().map(|p| p.to_path_buf());
                }
                None => break,
            }
        }
    }
    for base in [".", "..", "../..", "../../..", "../../../.."] {
        roots.push(PathBuf::from(base).join("ai"));
    }

    for root in roots {
        if script.is_none() {
            let candidate = root.join("sidecar.py");
            if candidate.is_file() {
                script = Some(candidate.to_string_lossy().to_string());
            }
        }
        if python.is_none() {
            for rel in [
                "runtime-python/python.exe",
                "venv/Scripts/python.exe",
                "venv/bin/python",
                ".venv/Scripts/python.exe",
            ] {
                let candidate = root.join(rel);
                if candidate.is_file() {
                    python = Some(candidate.to_string_lossy().to_string());
                    break;
                }
            }
        }
        if python.is_some() && script.is_some() {
            break;
        }
    }

    (python, script)
}

/// 字幕识别可选项。
#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct TranscribeOptions {
    #[serde(default)]
    model: Option<String>,
    #[serde(default)]
    language: Option<String>,
    #[serde(default = "default_true")]
    word_timestamps: bool,
    #[serde(default = "default_true")]
    vad_filter: bool,
    #[serde(default)]
    beam_size: Option<u32>,
    #[serde(default)]
    device: Option<String>,
    #[serde(default)]
    compute_type: Option<String>,
    #[serde(default)]
    cpu_threads: Option<u32>,
    /// 「重新识别」在 clear_subtitles 时创建的备份目录绝对路径；取消或失败时自动恢复原字幕。
    #[serde(default)]
    prior_backup_path: Option<String>,
}

fn default_true() -> bool {
    true
}

/// 校验备份目录必须位于当前项目 `subtitles/backups/` 下（防目录穿越）。
fn validate_subtitle_backup_dir(dir: &std::path::Path, backup: &str) -> Result<PathBuf, String> {
    let canon_root = std::fs::canonicalize(dir.join("subtitles").join("backups"))
        .map_err(|e| format!("备份根目录不存在：{}", e))?;
    let canon_bk = std::fs::canonicalize(backup).map_err(|e| format!("备份目录不存在：{}", e))?;
    if !canon_bk.starts_with(&canon_root) || canon_bk == canon_root {
        return Err("字幕备份路径不合法（不在项目 backups 目录内），拒绝恢复".to_string());
    }
    Ok(canon_bk)
}

/// 取消/失败时把先前备份的 SRT/VTT/JSON 完整恢复到字幕目录并更新 project.json（保留此前已成功生成的内容）。
fn restore_prior_subtitles(dir: &PathBuf, project_id: &str, backup: &str) -> Result<usize, String> {
    let bk_dir = validate_subtitle_backup_dir(dir, backup)?;
    for fname in ["subtitles.srt", "subtitles.vtt", "subtitles.json"] {
        let src = bk_dir.join(fname);
        if src.is_file() {
            let dst = dir.join("subtitles").join(fname);
            let tmp = dir.join("subtitles").join(format!(".restore_{}.tmp", std::process::id()));
            std::fs::copy(&src, &tmp).map_err(|e| format!("恢复 {} 临时文件失败：{}", fname, e))?;
            std::fs::rename(&tmp, &dst).map_err(|e| format!("恢复 {} 失败：{}", fname, e))?;
        }
    }
    let restored_doc = subtitle::load_subtitles(dir)?;
    let cue_n = restored_doc.as_ref().map(|d| d.cue_count()).unwrap_or(0);
    store::mutate_project_file(&dir.join("project.json"), |p| {
        if cue_n > 0 {
            if let Some(rd) = &restored_doc {
                p.subtitles = Some(Subtitles {
                    srt: "subtitles/subtitles.srt".to_string(),
                    vtt: "subtitles/subtitles.vtt".to_string(),
                    language: rd.language.clone(),
                    engine: rd.engine.clone(),
                    model: rd.model.clone(),
                    generated_at: rd.generated_at.clone(),
                    edited: rd.edited,
                    cue_count: cue_n as u32,
                    word_timestamps: rd.has_word_timestamps(),
                });
            }
        }
        p.ai_state.subtitle_task.status = "cancelled".to_string();
        p.ai_state.subtitle_task.updated_at = Some(logging::now_iso());
        Ok(())
    })?;
    logging::info(&format!(
        "task/restore project={} 已自动恢复先前字幕 cues={} backup={}",
        project_id, cue_n, bk_dir.display()
    ));
    Ok(cue_n)
}

fn kill_ffmpeg_tree(child: &mut std::process::Child) -> Option<i32> {
    let pid = child.id();
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let mut tk = std::process::Command::new("taskkill");
        tk.args(["/PID", &pid.to_string(), "/T", "/F"]);
        tk.creation_flags(0x0800_0000);
        let _ = tk.output();
    }
    let _ = child.kill();
    child.wait().ok().and_then(|s| s.code())
}

fn read_tail_of_file(path: &PathBuf, max_chars: usize) -> String {
    std::fs::read_to_string(path)
        .ok()
        .map(|s| s.chars().rev().take(max_chars).collect::<String>().chars().rev().collect())
        .unwrap_or_default()
}

/// 提取 16 kHz 单声道 WAV（可取消、原子 .part 发布、保留 stderr 尾部日志）。
/// 输出为每任务独立文件，绝不覆盖原始音频或其他任务输入；取消时立即终止 FFmpeg 并清理临时文件。
fn extract_audio_for_asr(
    project_dir: &PathBuf,
    video_rel: &str,
    task_id: &str,
    app: &AppHandle,
    handle: &tasks::TaskHandle,
) -> Result<PathBuf, String> {
    let video = project_dir.join(video_rel);
    if !video.is_file() {
        return Err(format!("音频提取失败：视频文件缺失 {}", video.display()));
    }
    if handle.is_cancel_requested() {
        return Err("CANCELLED: 音频提取开始前任务已取消".to_string());
    }
    let out_dir = project_dir.join("audio");
    std::fs::create_dir_all(&out_dir).map_err(|e| format!("创建音频目录失败：{}", e))?;
    let safe_tid: String = task_id.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '_').collect();
    let out = out_dir.join(format!("asr_input_{}_16k_mono.wav", safe_tid));
    let part = out_dir.join(format!("asr_input_{}.part.wav", safe_tid));
    let err_log = out_dir.join(format!(".asr_ffmpeg_{}.log", safe_tid));
    let _ = std::fs::remove_file(&part);

    let ffmpeg = media::resolve_tool("ffmpeg")
        .ok_or_else(|| "未找到 FFmpeg，无法提取音频".to_string())?;

    let mut cmd = std::process::Command::new(&ffmpeg);
    cmd.args([
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        &video.to_string_lossy(),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        &part.to_string_lossy(),
    ]);
    if let Some(d) = ffmpeg.parent() {
        cmd.current_dir(d);
    }
    let err_file = std::fs::File::create(&err_log).map_err(|e| format!("创建 FFmpeg 日志临时文件失败：{}", e))?;
    cmd.stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::from(err_file));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }

    let mut child = cmd.spawn().map_err(|e| format!("启动 FFmpeg 失败：{}", e))?;
    logging::info(&format!(
        "task={} stage=audio_extract 启动 FFmpeg 音频提取 pid={} durationHint 进行中",
        task_id, child.id()
    ));
    let t0 = std::time::Instant::now();
    let status = loop {
        if handle.is_cancel_requested() {
            let code = kill_ffmpeg_tree(&mut child);
            let stderr_tail = read_tail_of_file(&err_log, 300);
            let _ = std::fs::remove_file(&part);
            let _ = std::fs::remove_file(&err_log);
            app.state::<AppState>().tasks.confirm_cancelled(
                app,
                task_id,
                Some(format!("音频提取阶段已取消（FFmpeg 子进程已终止，退出码 {:?}）", code)),
                code,
            );
            logging::warn(&format!(
                "task={} stage=audio_extract state=cancelled ffmpegPid={} exitCode={:?} stderrTail={}",
                task_id, child.id(), code, stderr_tail
            ));
            return Err("CANCELLED: 音频提取阶段已取消".to_string());
        }
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if t0.elapsed().as_secs() > 600 {
                    let code = kill_ffmpeg_tree(&mut child);
                    let _ = std::fs::remove_file(&part);
                    return Err(format!("音频提取超时（600 秒），已终止 FFmpeg（退出码 {:?}）", code));
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(e) => return Err(format!("等待 FFmpeg 进程状态失败：{}", e)),
        }
    };

    let st = status;
    if !st.success() {
        let stderr_tail = read_tail_of_file(&err_log, 500);
        let _ = std::fs::remove_file(&part);
        let _ = std::fs::remove_file(&err_log);
        logging::warn(&format!(
            "task={} stage=audio_extract FFmpeg 失败 exitCode={:?} stderrTail={}",
            task_id,
            st.code(),
            stderr_tail
        ));
        return Err(format!("音频提取失败（FFmpeg 退出码 {:?}）：{}", st.code(), stderr_tail.trim()));
    }
    let _ = std::fs::remove_file(&err_log);
    if !part.is_file() || std::fs::metadata(&part).map(|m| m.len() < 1024).unwrap_or(true) {
        let _ = std::fs::remove_file(&part);
        return Err("音频提取失败：FFmpeg 未产出有效 WAV 文件（文件缺失或为空）".to_string());
    }
    if out.exists() {
        let _ = std::fs::remove_file(&out);
    }
    std::fs::rename(&part, &out).map_err(|e| format!("音频提取完成但重命名失败：{}", e))?;
    logging::info(&format!(
        "task={} stage=audio_extract 完成 ffmpegExit={:?} elapsedMs={} path={}",
        task_id,
        st.code(),
        t0.elapsed().as_millis(),
        out.display()
    ));
    Ok(out)
}

/// 启动字幕识别。异步执行，接入统一任务生命周期与取消状态机。
#[tauri::command]
async fn start_transcribe(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    options: Option<TranscribeOptions>,
) -> CmdResult<SubtitleDoc> {
    // 按类别互斥：字幕识别与 ASR 模型下载互斥；与人声分离可并行（各自独立子进程）
    let _busy_guard = state
        .sidecar
        .acquire_kind_busy(sidecar::BusyKind::Asr, app.clone())?;

    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir(&paths, &entry);
    let file = dir.join("project.json");
    let mut project: ProjectData =
        store::read_json(&file).ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    heal_subtitles_ref(&dir, &mut project);

    if project.subtitles.is_some() {
        return Err("该项目已有字幕。若需重新识别，请先在字幕区选择「重新识别」。".to_string());
    }

    let opts = options.unwrap_or(TranscribeOptions {
        model: None,
        language: None,
        word_timestamps: true,
        vad_filter: true,
        beam_size: None,
        device: None,
        compute_type: None,
        cpu_threads: None,
        prior_backup_path: None,
    });
    let settings = read_settings(&paths);
    let asr_cfg = settings.extra.get("audioTranscribe").cloned().unwrap_or(serde_json::json!({}));
    let model_id = opts.model.clone().unwrap_or_else(|| "small".to_string());
    let duration = project.source.video.duration_sec;
    let endpoint = asr_endpoint(&settings);
    let device = opts.device.clone().or_else(|| asr_cfg.get("device").and_then(|v| v.as_str()).map(|s| s.to_string())).unwrap_or_else(|| "auto".to_string());
    let compute_type = opts.compute_type.clone().or_else(|| asr_cfg.get("computeType").and_then(|v| v.as_str()).map(|s| s.to_string()));
    let cpu_threads = opts.cpu_threads.or_else(|| asr_cfg.get("cpuThreads").and_then(|v| v.as_u64()).map(|n| n as u32));
    let beam_size = opts.beam_size.or_else(|| asr_cfg.get("beamSize").and_then(|v| v.as_u64()).map(|n| n as u32)).unwrap_or(5);

    // 现实超时预算：修正旧版 duration/2（隐含要求 RTF<=0.5）导致 large-v3 CPU 转写 53 分钟音频在 1593s 被误杀的问题。
    // CPU large-v3 实测 RTF≈0.4~0.7，给 RTF<=3.0 预算（封顶 21600s），Python 侧硬超时略早于 Rust recv_timeout。
    let budget_factor = match model_id.as_str() {
        "large-v3" | "medium" => 3.0,
        _ => 1.5,
    };
    let timeout_secs: u64 = ((duration * budget_factor).ceil() as u64).clamp(300, 21600);
    let rust_timeout_secs = timeout_secs + 60;

    // 登记统一任务生命周期（queued -> running），UI 通过 task://state 与 list_background_tasks 实时获取 taskId 与阶段
    let task_handle = state.tasks.create(&app, "transcribe", &project_id, None, Some(model_id.clone()), duration, None);
    let task_id = task_handle.task_id.clone();
    if let Err(e) = state.tasks.try_start(&app, &task_id) {
        let _ = state.tasks.confirm_cancelled(&app, &task_id, Some(e.clone()), None);
        return Err(e);
    }

    store::mutate_project_file(&file, |p| {
        p.ai_state.subtitle_task.status = "running".to_string();
        p.ai_state.subtitle_task.model = Some(model_id.clone());
        p.ai_state.subtitle_task.error_message = None;
        p.ai_state.subtitle_task.updated_at = Some(logging::now_iso());
        Ok(())
    })?;

    if let Ok(mut rt) = state.subtitle_task.lock() {
        *rt = SubtitleTaskRuntime {
            running_project_id: Some(project_id.clone()),
            percent: 0.0,
            processed_sec: 0.0,
            total_sec: duration,
            eta_sec: None,
        };
    }
    let _task_guard = SubtitleTaskGuard {
        app: app.clone(),
        project_id: project_id.clone(),
    };

    let video_rel = project.source.video.rel_path.clone();
    let dir_clone = dir.clone();
    let app_clone = app.clone();
    let project_id_for_log = project_id.clone();
    let model_for_log = model_id.clone();

    let task_id_work = task_id.clone();
    let result = tauri::async_runtime::spawn_blocking(move || -> Result<(TranscribeResult, PathBuf), String> {
        let task_id = task_id_work;
        let app_ref = &app_clone;
        if let Some(st) = app_ref.try_state::<AppState>() {
            st.tasks.set_stage(
                app_ref,
                &task_id,
                "audio_extract",
                Some("正在用 FFmpeg 提取 16kHz 单声道音频".to_string()),
                Some(model_for_log.clone()),
                Some(device.clone()),
                compute_type.clone(),
            );
        }
        logging::info(&format!(
            "task={} project={} kind=transcribe state=running stage=audio_extract model={} duration={:.2}s deviceReq={} computeTypeReq={:?} beamSize={} timeoutSec={} vad={} wordTimestamps={}",
            task_id, project_id_for_log, model_for_log, duration, device, compute_type, beam_size, timeout_secs, opts.vad_filter, opts.word_timestamps
        ));

        // 取消在音频提取前已到达时直接短路，不再启动 FFmpeg
        if handle_or_cancel(&task_handle) {
            app_ref.state::<AppState>().tasks.confirm_cancelled(app_ref, &task_id, Some("识别已取消（开始前）".into()), None);
            return Err("CANCELLED: 识别已取消".to_string());
        }

        let audio = extract_audio_for_asr(&dir_clone, &video_rel, &task_id, app_ref, &task_handle)?;

        if task_handle.is_cancel_requested() {
            let _ = std::fs::remove_file(&audio);
            app_ref.state::<AppState>().tasks.confirm_cancelled(app_ref, &task_id, Some("识别已取消（模型转写前）".into()), None);
            return Err("CANCELLED: 识别已取消".to_string());
        }

        app_ref.state::<AppState>().tasks.set_stage(
            app_ref,
            &task_id,
            "model_load",
            Some(format!("正在准备 {} 模型并执行本地识别", model_for_log)),
            Some(model_for_log.clone()),
            Some(device.clone()),
            compute_type.clone(),
        );

        let sidecar_state = app_ref.state::<AppState>();
        let params = serde_json::json!({
            "taskId": task_id,
            "projectId": project_id_for_log,
            "audioPath": audio.to_string_lossy(),
            "model": model_for_log,
            "language": opts.language,
            "wordTimestamps": opts.word_timestamps,
            "vadFilter": opts.vad_filter,
            "beamSize": beam_size,
            "device": device,
            "computeType": compute_type,
            "cpuThreads": cpu_threads,
            "durationSec": duration,
            "endpoint": endpoint,
            "timeoutSec": timeout_secs,
        });

        let call_res = sidecar_state
            .sidecar
            .call(app_ref, "transcribe", params, Duration::from_secs(rust_timeout_secs));

        let value = match call_res {
            Ok(v) => v,
            Err(e) => {
                let (msg, code) = sidecar::parse_sidecar_error(&e);
                let _ = std::fs::remove_file(&audio);
                return Err(format!("{}\u{1f}{}", code, msg));
            }
        };

        let parsed: TranscribeResult = serde_json::from_value(value)
            .map_err(|e| format!("inference_failed\u{1f}解析识别结果失败：{}", e))?;
        // 字幕时间戳与空结果强校验（Rust 宿主二次把关，绝不把空字幕或负时间戳当成功）
        if parsed.cues.is_empty() {
            let _ = std::fs::remove_file(&audio);
            return Err("empty_result\u{1f}识别完成但未产生任何字幕，未写入字幕文件".to_string());
        }
        for c in &parsed.cues {
            if c.start_sec < 0.0 || c.end_sec <= c.start_sec || c.text.trim().is_empty() {
                let _ = std::fs::remove_file(&audio);
                return Err(format!(
                    "invalid_timestamp\u{1f}字幕时间戳非法（start={} end={}），未写入字幕文件",
                    c.start_sec, c.end_sec
                ));
            }
        }
        Ok((parsed, audio))
    })
    .await
    .map_err(|e| format!("inference_failed\u{1f}识别任务执行异常：{}", e))?;

    match result {
        Ok((parsed, audio_path)) => {
            let now = logging::now_iso();
            let cues: Vec<SubtitleCue> = parsed
                .cues
                .iter()
                .enumerate()
                .map(|(i, c)| SubtitleCue {
                    id: format!("cue_{:04}", i + 1),
                    start_sec: c.start_sec,
                    end_sec: c.end_sec,
                    text: c.text.clone(),
                    words: c.words.as_ref().map(|ws| {
                        ws.iter()
                            .map(|w| SubtitleWord {
                                start_sec: w.start_sec,
                                end_sec: w.end_sec,
                                text: w.text.clone(),
                                probability: w.probability,
                                estimated: false,
                            })
                            .collect()
                    }),
                    style_name: None,
                })
                .collect();

            let doc = SubtitleDoc {
                cues,
                language: Some(parsed.language.clone()),
                engine: Some(parsed.engine.clone()),
                model: Some(parsed.model.clone()),
                generated_at: Some(now.clone()),
                edited: false,
            };

            state.tasks.set_stage(
                &app,
                &task_id,
                "subtitle_write",
                Some("正在原子写入 SRT/VTT/JSON 字幕文件".to_string()),
                Some(parsed.model.clone()),
                Some(parsed.device.clone()),
                Some(parsed.compute_type.clone()),
            );

            let cues_n = doc.cue_count();
            let doc_c = doc.clone();
            let dir_c = dir.clone();
            let file_c = file.clone();
            let now_c = now.clone();
            let model_for_commit = parsed.model.clone();

            let committed = state.tasks.commit_if_not_cancelled(&app, &task_id, move || {
                if let Ok(Some(_)) = subtitle::load_subtitles(&dir_c) {
                    let _ = subtitle::backup_subtitles(&dir_c);
                }
                subtitle::save_subtitles(&dir_c, &doc_c)?;
                store::mutate_project_file(&file_c, |p| {
                    p.subtitles = Some(Subtitles {
                        srt: "subtitles/subtitles.srt".to_string(),
                        vtt: "subtitles/subtitles.vtt".to_string(),
                        language: doc_c.language.clone(),
                        engine: doc_c.engine.clone(),
                        model: doc_c.model.clone(),
                        generated_at: Some(now_c.clone()),
                        edited: false,
                        cue_count: cues_n as u32,
                        word_timestamps: doc_c.has_word_timestamps(),
                    });
                    p.ai_state.subtitle_task.status = "done".to_string();
                    p.ai_state.subtitle_task.model = Some(model_for_commit.clone());
                    p.ai_state.subtitle_task.error_message = None;
                    p.ai_state.subtitle_task.updated_at = Some(now_c.clone());
                    Ok(())
                })?;
                Ok(())
            })?;

            let _ = std::fs::remove_file(&audio_path);

            if !committed {
                if let Some(bk) = &opts.prior_backup_path {
                    let _ = restore_prior_subtitles(&dir, &project_id, bk);
                }
                logging::warn(&format!(
                    "task={} transcribe 结束（cancelled，提交门控拦截未写入字幕） project={}",
                    task_id, project_id
                ));
                return Err("识别已取消（取消在写入字幕前生效，未生成或覆盖字幕文件）".to_string());
            }

            // 将 AI 识别结果注册/更新为 AI 字幕轨道（外部导入轨道完全保留）
            if let Err(e) = subtitle_tracks::finalize_ai_transcribe_track(&dir, &file, &doc) {
                logging::warn(&format!("task={} AI 字幕轨道注册失败（文件已写入）project={} err={}", task_id, project_id, e));
            }

            logging::info(&format!(
                "task={} transcribe 完成 project={} model={} device={} computeType={} cues={} wordTimestamps={} elapsed={:.2}s maxStepSec={:.2}",
                task_id, project_id, parsed.model, parsed.device, parsed.compute_type, doc.cue_count(),
                doc.has_word_timestamps(), parsed.elapsed_sec, parsed.max_step_sec
            ));
            Ok(doc)
        }
        Err(raw) => {
            let (code, msg) = if let Some((c, m)) = raw.split_once('\u{1f}') {
                (c.to_string(), m.to_string())
            } else if let Some(rest) = raw.strip_prefix("CANCELLED:") {
                ("cancelled".to_string(), rest.trim().to_string())
            } else {
                let (m, c) = sidecar::parse_sidecar_error(&raw); // parse_sidecar_error 返回 (message, code)
                (c, m)
            };
            let task_status = state
                .tasks
                .get(&task_id)
                .and_then(|a| a.lock().ok().map(|g| g.status))
                .unwrap_or(tasks::TaskStatus::Running);
            let is_cancelled = code == "cancelled"
                || msg.starts_with("CANCELLED:")
                || msg.contains("取消")
                || task_status == tasks::TaskStatus::Cancelling
                || task_status == tasks::TaskStatus::Cancelled;

            let mut final_msg = msg.clone();
            let restored_note = if let Some(bk) = &opts.prior_backup_path {
                match restore_prior_subtitles(&dir, &project_id, bk) {
                    Ok(n) if n > 0 => {
                        final_msg.push_str(&format!("（已自动恢复原字幕 {} 条）", n));
                        true
                    }
                    Ok(_) => false,
                    Err(re) => {
                        logging::warn(&format!("task={} 恢复原字幕失败：{}", task_id, re));
                        false
                    }
                }
            } else {
                false
            };

            if is_cancelled {
                state.tasks.confirm_cancelled(&app, &task_id, Some(final_msg.clone()), None);
                persist_subtitle_task_status(&paths, &project_id, "cancelled", Some(final_msg.clone()));
                if !restored_note {
                    // 确保 project.json 中状态与字幕引用一致（未写入新字幕时保留原 project.subtitles）
                    let _ = store::mutate_project_file(&file, |p| {
                        p.ai_state.subtitle_task.status = "cancelled".to_string();
                        Ok(())
                    });
                }
                logging::warn(&format!(
                    "transcribe 结束（cancelled） task={} project={} stage=end err={}",
                    task_id, project_id, final_msg.chars().take(220).collect::<String>()
                ));
                return Err(format!("识别已取消：{}", final_msg));
            }

            state.tasks.mark_failed(&app, &task_id, &code, &final_msg, None);
            persist_subtitle_task_status(&paths, &project_id, "failed", Some(final_msg.clone()));
            logging::warn(&format!(
                "transcribe 结束（failed） task={} project={} errorCode={} err={}",
                task_id, project_id, code, final_msg.chars().take(260).collect::<String>()
            ));
            return Err(format!("字幕识别失败（阶段/错误码={}）：{}", code, final_msg));
        }
    }
}

fn handle_or_cancel(handle: &tasks::TaskHandle) -> bool {
    handle.is_cancel_requested()
}

/// 兼容旧前端的取消入口：传了 task_id 则精确取消单个任务；未传则取消当前唯一活跃任务（若多个活跃则报错要求指定）。
#[tauri::command]
fn cancel_ai_task(
    app: AppHandle,
    state: State<AppState>,
    task_id: Option<String>,
    ui_click_ms: Option<i64>,
) -> CmdResult<()> {
    if let Some(tid) = task_id {
        state.tasks.request_cancel(&app, &tid, ui_click_ms)?;
        return Ok(());
    }
    let active = state.tasks.list(None);
    let running: Vec<_> = active
        .into_iter()
        .filter(|t| !matches!(t.status, tasks::TaskStatus::Completed | tasks::TaskStatus::Failed | tasks::TaskStatus::Cancelled))
        .collect();
    if running.len() == 1 {
        state.tasks.request_cancel(&app, &running[0].task_id, ui_click_ms)?;
        return Ok(());
    }
    if running.is_empty() {
        logging::info("cancel_ai_task（无活跃后台任务，幂等返回）");
        return Ok(());
    }
    Err("当前存在多个并行后台任务，请指定 taskId 取消目标（避免误取消其他任务）".to_string())
}

/// 列出可用识别模型及本地是否已下载。
#[tauri::command]
fn list_ai_models(app: AppHandle, state: State<AppState>) -> CmdResult<Vec<sidecar::ModelInfo>> {
    let value = state
        .sidecar
        .call(&app, "list_models", serde_json::json!({}), Duration::from_secs(30))?;
    Ok(sidecar::parse_models(&value))
}

/// 读取项目字幕（不重复识别）。
#[tauri::command]
fn load_subtitles(state: State<AppState>, project_id: String) -> CmdResult<Option<SubtitleDoc>> {
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir(&paths, &entry);
    subtitle_tracks::load_active_doc_for_command(&dir, &dir.join("project.json"))
}

/// 从外部 SRT/VTT 文件导入字幕（用户已有字幕时无需识别）。
#[tauri::command]
fn import_subtitle_file(
    state: State<AppState>,
    project_id: String,
    src_path: String,
) -> CmdResult<SubtitleDoc> {
    // 向后兼容命令：统一走非破坏多轨道导入（新增独立轨道并激活），不再直接覆盖既有 AI 字幕
    let paths = paths_of(&state);
    let preview = subtitle_tracks::do_inspect_file(&paths, &project_id, &src_path)?;
    subtitle_tracks::do_commit_import(
        &paths,
        &project_id,
        subtitle_tracks::CommitImportOptions {
            preview_id: preview.preview_id,
            mode: "add".to_string(),
            confirm_replace: false,
            target_track_id: None,
            auto_activate: Some(true),
            name: None,
            language: None,
            fixes: Default::default(),
        },
    )?;
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir(&paths, &entry);
    subtitle_tracks::load_active_doc_for_command(&dir, &dir.join("project.json"))
        .and_then(|opt| opt.ok_or_else(|| "导入后未找到字幕内容".to_string()))
}

/// 保存字幕（用户编辑后自动保存）。
#[tauri::command]
fn save_subtitles(
    state: State<AppState>,
    project_id: String,
    doc: SubtitleDoc,
    manual: Option<bool>,
    track_id: Option<String>,
) -> CmdResult<()> {
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir(&paths, &entry);
    let file = dir.join("project.json");

    // 校验：时间必须有效，终点必须大于起点
    for cue in &doc.cues {
        if !cue.start_sec.is_finite() || !cue.end_sec.is_finite() {
            return Err(format!("字幕 {} 的时间无效", cue.id));
        }
        if cue.end_sec <= cue.start_sec {
            return Err(format!(
                "字幕 {} 的终点（{:.2}s）必须大于起点（{:.2}s）",
                cue.id, cue.end_sec, cue.start_sec
            ));
        }
    }

    let mut edited_doc = doc;
    edited_doc.edited = true;

    // 多轨道模式：仅写入指定/激活轨道，绝不触碰其他轨道、parsed.json 基线或原始文件
    let mut probe = store::read_json::<ProjectData>(&file);
    if let Some(ref mut p) = probe {
        let _ = subtitle_tracks::ensure_reconciled(&dir, p);
    }
    let has_tracks = probe.as_ref().map(|p| !p.subtitle_tracks.is_empty()).unwrap_or(false);
    if has_tracks || track_id.is_some() {
        subtitle_tracks::save_doc_to_track(&dir, &file, track_id.clone(), &edited_doc)?;
        logging::info(&format!(
            "save_subtitles 轨道模式 project={} track={:?} cues={} manual={}",
            project_id, track_id, edited_doc.cue_count(), manual.unwrap_or(false)
        ));
        return Ok(());
    }

    subtitle::save_subtitles(&dir, &edited_doc)?;

    // 统一走 mutate_project_file 全局写锁，防止与片段/音轨删除/录音入库并发时 read-modify-write 丢更新
    store::mutate_project_file(&file, |project| {
        if project.subtitles.is_none() {
            project.subtitles = Some(Subtitles {
                srt: "subtitles/subtitles.srt".to_string(),
                vtt: "subtitles/subtitles.vtt".to_string(),
                language: edited_doc.language.clone(),
                engine: edited_doc.engine.clone(),
                model: edited_doc.model.clone(),
                generated_at: edited_doc.generated_at.clone(),
                edited: true,
                cue_count: edited_doc.cue_count() as u32,
                word_timestamps: edited_doc.has_word_timestamps(),
            });
        }
        if let Some(sub) = project.subtitles.as_mut() {
            sub.edited = true;
            sub.cue_count = edited_doc.cue_count() as u32;
            sub.word_timestamps = edited_doc.has_word_timestamps();
        }
        project.updated_at = logging::now_iso();
        Ok(())
    })?;

    logging::info(&format!(
        "save_subtitles project={} cues={} manual={}",
        project_id,
        edited_doc.cue_count(),
        manual.unwrap_or(false)
    ));
    Ok(())
}

/// 删除字幕（仅用于「重新识别」流程）。
/// 强制二次确认参数 confirm=true；执行前先把现有字幕完整备份到 `subtitles/backups/` 下，
/// 不触碰视频与原始音频。返回备份目录绝对路径（无字幕可备份时返回 None）。
#[tauri::command]
fn clear_subtitles(
    state: State<AppState>,
    project_id: String,
    confirm: Option<bool>,
) -> CmdResult<Option<String>> {
    if confirm != Some(true) {
        return Err("字幕删除/重新识别必须经过二次确认（confirm=true）".to_string());
    }
    let paths = paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir(&paths, &entry);

    let backup_dir = subtitle::backup_subtitles(&dir)?;
    let backup_str = backup_dir
        .as_ref()
        .map(|p| p.to_string_lossy().to_string());

    for path in [
        subtitle::srt_path(&dir),
        subtitle::vtt_path(&dir),
        subtitle::json_path(&dir),
    ] {
        if path.is_file() {
            std::fs::remove_file(&path)
                .map_err(|e| format!("删除字幕文件失败 {}：{}", path.display(), e))?;
        }
    }

    let file = dir.join("project.json");
    if let Some(mut project) = store::read_json::<ProjectData>(&file) {
        project.subtitles = None;
        project.ai_state.subtitle_task.status = "idle".to_string();
        project.ai_state.subtitle_task.error_message = None;
        project.updated_at = logging::now_iso();
        store::write_json_atomic(&file, &project)?;
    }

    logging::info(&format!(
        "clear_subtitles project={} confirmed=true backup={} path",
        project_id,
        backup_str.clone().unwrap_or_else(|| "none".to_string())
    ));
    Ok(backup_str)
}

/// 查询当前字幕识别任务运行状态（与具体前端面板生命周期解耦，切换视频后可精确查询）。
#[tauri::command]
fn subtitle_task_status(state: State<AppState>) -> serde_json::Value {
    if let Ok(rt) = state.subtitle_task.lock() {
        serde_json::json!({
            "runningProjectId": rt.running_project_id,
            "taskId": state.tasks.find_active_by_kind("transcribe", rt.running_project_id.as_deref()),
            "percent": rt.percent,
            "processedSec": rt.processed_sec,
            "totalSec": rt.total_sec,
            "etaSec": rt.eta_sec,
            "busy": state.sidecar.is_busy(),
        })
    } else {
        serde_json::json!({ "runningProjectId": null, "busy": state.sidecar.is_busy() })
    }
}

/// AI 运行时是否可用（用于设置页如实展示）。
#[tauri::command]
fn ai_runtime_status(state: State<AppState>) -> CmdResult<serde_json::Value> {
    let (python, script) = resolve_ai_paths();
    Ok(serde_json::json!({
        "available": python.is_some() && script.is_some(),
        "pythonPath": python,
        "scriptPath": script,
        "sidecarRunning": state.sidecar.is_running(),
        "busy": state.sidecar.is_busy(),
    }))
}

/// 打开外部 https 链接（模型主页 / 许可证页面），仅允许 https scheme。
#[tauri::command]
fn open_external_url(app: AppHandle, url: String) -> CmdResult<()> {
    use tauri_plugin_opener::OpenerExt;
    let trimmed = url.trim();
    if !trimmed.starts_with("https://") || trimmed.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("仅允许打开合法的 https:// 外部链接".to_string());
    }
    app.opener()
        .open_url(trimmed, None::<&str>)
        .map_err(|e| format!("无法打开链接：{}", e))
}

/// 支持命令行导入：`EnglishShadow.exe --import <视频路径>` 或 `--import=<路径>`。
/// 与界面导入走完全相同的导入流程。
fn parse_cli_import() -> Option<String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut iter = args.iter();
    while let Some(arg) = iter.next() {
        if let Some(rest) = arg.strip_prefix("--import=") {
            return Some(rest.to_string());
        }
        if arg == "--import" {
            return iter.next().cloned();
        }
    }
    None
}

/// 启动诊断面包屑：写在系统临时目录，用于定位"窗口已创建但 setup 未执行"这类启动期问题。
fn breadcrumb(message: &str) {
    use std::io::Write;
    let path = std::env::temp_dir().join("es-boot.log");
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
    {
        let _ = writeln!(file, "{} {}", logging::now_iso(), message);
    }
}

/// `--webview-safe-mode`：在受限环境（无 GPU 加速、后台网络被拦截等）下，
/// 为 WebView2 追加保守启动参数。仅在用户显式指定时启用，不改变默认行为。
fn apply_webview_safe_mode() {
    let requested = std::env::args().any(|arg| arg == "--webview-safe-mode");
    if !requested {
        return;
    }
    if std::env::var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS").is_ok() {
        breadcrumb("webview safe mode requested but env var already set");
        return;
    }
    std::env::set_var(
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        "--disable-gpu --no-sandbox --disable-background-networking --disable-component-update --disable-features=Translate,MediaRouter,OptimizationHints",
    );
    breadcrumb("webview safe mode enabled");
}

fn main() {
    std::panic::set_hook(Box::new(|info| {
        breadcrumb(&format!("PANIC: {}", info));
    }));
    breadcrumb("main start");
    apply_webview_safe_mode();

    let cli_import = parse_cli_import();
    breadcrumb(&format!("cli_import={:?}", cli_import));

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .on_permission_request(|_, kind| {
            use tauri::webview::{PermissionKind, PermissionResponse};
            // 仅显式放行麦克风（V 键跟读录音需要），其余权限保持 WebView2 默认策略
            match kind {
                PermissionKind::Microphone => PermissionResponse::Allow,
                _ => PermissionResponse::Default,
            }
        })
        .setup(move |app| {
            breadcrumb("setup start");
            let paths = store::resolve(app.handle())?;
            breadcrumb(&format!("paths resolved: app_data={}", paths.app_data.display()));
            store::ensure_dirs(&paths)?;
            breadcrumb("dirs ensured");
            logging::init(paths.logs_dir.join("app.log"));
            logging::info(&format!(
                "app start version={} library={}",
                env!("CARGO_PKG_VERSION"),
                paths.library.display()
            ));
            breadcrumb("logging initialised");

            // 授权 asset 协议读取资料库目录（视频文件通过 asset 协议播放）。
            // 作用域限定在资料库内，不开放整个文件系统。
            if let Err(err) = app
                .asset_protocol_scope()
                .allow_directory(&paths.library, true)
            {
                logging::warn(&format!("授权 asset 协议失败：{}", err));
                breadcrumb(&format!("asset scope failed: {}", err));
            } else {
                breadcrumb("asset scope ok");
            }
            // 麦克风设置测试录音保存在 cache_dir，同样需授权 asset 协议以便 <audio> 试听
            if let Err(err) = app
                .asset_protocol_scope()
                .allow_directory(&paths.cache_dir, true)
            {
                logging::warn(&format!("授权缓存目录 asset 协议失败：{}", err));
            }

            let (python_path, script_path) = resolve_ai_paths();
            let models_dir = paths.models_dir.to_string_lossy().to_string();
            breadcrumb(&format!(
                "ai runtime python={:?} script={:?}",
                python_path, script_path
            ));

            app.manage(AppState {
                tasks: tasks::TaskManager::new(),
                paths: Mutex::new(paths),
                cli_import: Mutex::new(cli_import),
                sidecar: Sidecar::new(),
                subtitle_task: Mutex::new(SubtitleTaskRuntime::default()),
            });
            app.manage(mpv_player::MpvPlayerService::new());
            if let Some(state) = app.try_state::<AppState>() {
                state
                    .sidecar
                    .configure(models_dir, python_path, script_path);
            }
            breadcrumb("state managed; setup done");
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() == "main" {
                let hwnd = window.hwnd().map(|h| h.0 as isize).unwrap_or(0);
                let fs = window.is_fullscreen().unwrap_or(false);
                mpv_player::on_main_window_event(window.app_handle(), hwnd, fs, event);
            }
        })
        .invoke_handler(tauri::generate_handler![
            app_init,
            list_projects,
            sync_projects,
            delete_project,
            import_video,
            load_project,
            resolve_project_video,
            media_compat::inspect_media_compatibility,
            media_compat::record_native_playback_result,
            media_compat::start_media_proxy_conversion,
            media_compat::get_playback_proxy_info,
            media_compat::clear_media_proxy_cache,
            save_project_ui,
            rename_project,
            save_settings,
            save_layout,
            pick_video_file,
            open_in_explorer,
            reveal_project,
            set_fullscreen,
            is_fullscreen,
            set_cursor_visible,
            log_event,
            storage5::get_storage_overview,
            storage5::clean_temp_caches,
            storage5::change_library_root,
            storage5::restore_clip_recording,
            storage5::release_ai_models,
            storage5::ensure_asr_model,
            theme_studio::theme_ai_get_config,
            theme_studio::theme_ai_save_config,
            theme_studio::theme_ai_delete_key,
            theme_studio::theme_ai_test_connection,
            theme_studio::theme_ai_generate,
            theme_studio::theme_list_library,
            theme_studio::theme_save_custom,
            theme_studio::theme_pick_and_import,
            theme_studio::theme_export_file,
            theme_studio::theme_copy_custom,
            theme_studio::theme_rename_custom,
            theme_studio::theme_delete_custom,
            theme_studio::theme_commit_apply,
            export7::get_export_preview,
            export7::start_video_export,
            export7::cancel_video_export,
            export7::get_video_export_status,
            recycle::permanently_delete_clip_recording,
            mic::get_mic_os_status,
            mic::set_mic_os_state,
            mic::save_mic_test_recording,
            start_transcribe,
            cancel_ai_task,
            tasks::cancel_task,
            tasks::list_background_tasks,
            list_ai_models,
            load_subtitles,
            import_subtitle_file,
            subtitle_tracks::pick_subtitle_file,
            subtitle_tracks::inspect_subtitle_file,
            subtitle_tracks::inspect_subtitle_bytes,
            subtitle_tracks::cancel_subtitle_import_preview,
            subtitle_tracks::preview_subtitle_fixes,
            subtitle_tracks::commit_subtitle_import,
            subtitle_tracks::list_subtitle_tracks,
            subtitle_tracks::switch_subtitle_track,
            subtitle_tracks::load_subtitle_track_doc,
            subtitle_tracks::update_subtitle_track_options,
            subtitle_tracks::set_secondary_subtitle_track,
            subtitle_tracks::delete_subtitle_track,
            subtitle_tracks::restore_deleted_subtitle_track,
            mkv_scan_project_subtitles,
            mkv_extract_text_preview,
            mkv_import_tracks,
            mkv_extract_image_assets,
            save_subtitles,
            clear_subtitles,
            subtitle_task_status,
            clips::resolve_project_media_abs,
            clips::create_clip,
            clips::update_clip_bounds,
            clips::delete_clip,
            clips::restore_deleted_clip,
            clips::delete_voice_group,
            clips::delete_voice_track,
            clips::restore_voice_track,
            clips::rename_track,
            clips::export_clip_recording,
            clips::delete_clip_recording,
            clips::update_recording_delay,
            clips::set_clip_voice,
            clips::restore_clip_state,
            clips::save_recording,
            ai_runtime_status,
            separation::extract_original_audio,
            separation::start_separation,
            separation::separation_model_status,
            separation::download_separation_model,
            separation::import_separation_model,
            separation::resolve_separation_audio,
            separation::get_waveform_peaks,
            separation::update_track_gains,
            separation::select_separation_version,
            open_external_url,
            mpv_player::mpv_init,
            mpv_player::mpv_load_file,
            mpv_player::mpv_play,
            mpv_player::mpv_pause,
            mpv_player::mpv_toggle_pause,
            mpv_player::mpv_seek,
            mpv_player::mpv_seek_relative,
            mpv_player::mpv_set_speed,
            mpv_player::mpv_audio_route,
            mpv_player::mpv_set_aid,
            mpv_player::mpv_set_aid_by_ffindex,
            mpv_player::mpv_set_sid_by_ffindex,
            mpv_player::mpv_set_sub_visibility,
            mpv_player::mpv_set_audio_channels,
            mpv_player::mpv_set_hwdec,
            mpv_player::mpv_set_mute,
            mpv_player::mpv_show_text,
            mpv_player::mpv_sync_rect,
            mpv_player::mpv_set_surface_visible,
            mpv_player::mpv_set_cursor_hidden,
            mpv_player::mpv_stop,
            mpv_player::mpv_get_state,
            mpv_player::mpv_shutdown,
        ])
        .build(tauri::generate_context!())
        .expect("启动 English Shadow 失败")
        .run(|app, event| {
            // 退出请求与退出时先销毁 libmpv（防关窗尾音与句柄残留），再终止 sidecar
            if matches!(event, tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit) {
                if let Some(svc) = app.try_state::<Arc<mpv_player::MpvPlayerService>>() {
                    svc.shutdown();
                }
            }
            if let tauri::RunEvent::Exit = event {
                if let Some(state) = app.try_state::<AppState>() {
                    state.sidecar.shutdown();
                }
                export7::kill_running_export_on_app_exit();
                media_compat::kill_running_proxies_on_app_exit();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn asr_endpoint_only_accepts_https_host() {
        let mut s = Settings::default();
        assert_eq!(asr_endpoint(&s), None);
        s.extra.insert("audioTranscribe".into(), serde_json::json!({"mirror": "https://hf-mirror.com/"}));
        assert_eq!(asr_endpoint(&s).as_deref(), Some("https://hf-mirror.com")); // 规范化尾部斜杠
        s.extra.insert("audioTranscribe".into(), serde_json::json!({"mirror": "https://huggingface.co/"}));
        assert_eq!(asr_endpoint(&s).as_deref(), Some("https://huggingface.co"));
        for bad in ["http://huggingface.co", "https://u:p@host", "https://host/path", "ftp://x"] {
            s.extra.insert("audioTranscribe".into(), serde_json::json!({"mirror": bad}));
            assert_eq!(asr_endpoint(&s), None, "bad endpoint should be rejected: {}", bad);
        }
    }
}
