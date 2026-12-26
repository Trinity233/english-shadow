//! 阶段 5：存储占用、安全临时缓存清理、资料库位置切换、软删录音恢复、AI 模型释放与下载。
//! 本模块由 Agent C 实现；命令签名已由主线程锁定，不得更改签名或参数名。

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, State};

use crate::model::{LibraryEntry, LibraryIndex, ProjectData, ProjectSummary};
use crate::{logging, store, AppState, CmdResult};

const MAX_WALK_DEPTH: u32 = 8;

/// 分离暂存目录命名规则：separation.rs 正式产物目录为 `sep_<hex>`，本次运行暂存目录为 `<out_dir>.tmp`
/// （即以 `.tmp` 结尾）；同时兼容历史/外部中断残留的 `.tmp_xxx` 目录。
/// 绝不匹配正式的 `sep_<hex>` 目录。
fn is_staging_dir_name(name: &str) -> bool {
    name.ends_with(".tmp") || name.starts_with(".tmp_")
}

#[cfg(windows)]
fn is_reparse_point(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
    meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

#[cfg(not(windows))]
fn is_reparse_point(_meta: &fs::Metadata) -> bool {
    false
}

fn is_skippable_entry(entry: &fs::DirEntry) -> bool {
    match fs::symlink_metadata(entry.path()) {
        Ok(meta) => meta.file_type().is_symlink() || is_reparse_point(&meta),
        Err(_) => true,
    }
}

fn dir_size_bytes(path: &Path) -> u64 {
    dir_size_at_depth(path, 0)
}

fn dir_size_at_depth(path: &Path, depth: u32) -> u64 {
    if depth > MAX_WALK_DEPTH {
        return 0;
    }
    let Ok(rd) = fs::read_dir(path) else { return 0 };
    let mut total = 0u64;
    for entry in rd.flatten() {
        if is_skippable_entry(&entry) {
            continue;
        }
        let p = entry.path();
        let Ok(meta) = fs::symlink_metadata(&p) else { continue };
        if meta.is_file() {
            total = total.saturating_add(meta.len());
        } else if meta.is_dir() {
            total = total.saturating_add(dir_size_at_depth(&p, depth + 1));
        }
    }
    total
}

fn count_regular_files(path: &Path) -> u64 {
    count_regular_files_at(path, 0)
}

fn count_regular_files_at(path: &Path, depth: u32) -> u64 {
    if depth > MAX_WALK_DEPTH {
        return 0;
    }
    let Ok(rd) = fs::read_dir(path) else { return 0 };
    let mut count = 0u64;
    for entry in rd.flatten() {
        if is_skippable_entry(&entry) {
            continue;
        }
        let p = entry.path();
        let Ok(meta) = fs::symlink_metadata(&p) else { continue };
        if meta.is_file() {
            count += 1;
        } else if meta.is_dir() {
            count += count_regular_files_at(&p, depth + 1);
        }
    }
    count
}

fn collect_regular_files(dir: &Path, depth: u32, out: &mut Vec<PathBuf>) {
    if depth > MAX_WALK_DEPTH {
        return;
    }
    let Ok(rd) = fs::read_dir(dir) else { return };
    for entry in rd.flatten() {
        if is_skippable_entry(&entry) {
            continue;
        }
        let p = entry.path();
        let Ok(meta) = fs::symlink_metadata(&p) else { continue };
        if meta.is_file() {
            out.push(p);
        } else if meta.is_dir() {
            collect_regular_files(&p, depth + 1, out);
        }
    }
}

fn disk_space_bytes(path: &Path) -> (u64, u64) {
    #[cfg(windows)]
    {
        let wide: Vec<u16> = path
            .to_string_lossy()
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        let mut free = 0u64;
        let mut total = 0u64;
        let res = unsafe {
            windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW(
                windows::core::PCWSTR(wide.as_ptr()),
                Some(&mut free),
                Some(&mut total),
                None,
            )
        };
        if let Err(e) = res {
            logging::warn(&format!(
                "GetDiskFreeSpaceExW 查询失败 {}: {}",
                path.display(),
                e
            ));
            return (0, 0);
        }
        (free, total)
    }
    #[cfg(not(windows))]
    {
        let _ = path;
        (0, 0)
    }
}

#[derive(Debug, Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct CleanStats {
    removed_files: u64,
    removed_dirs: u64,
    freed_bytes: u64,
    cleaned_categories: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    skipped_note: Option<String>,
}

/// 白名单清理：只清理
/// 1) `<library>/<proj>/audio/separations/` 下命中暂存命名规则的临时目录；
/// 2) `<library>/<proj>/audio/peaks/` 内的波形缓存普通文件（保留目录本身）；
/// 3) `<cache_dir>/mic_test/` 内的测试录音普通文件。
/// 绝不触碰 source/、audio/original_mix.wav、sep_* 成品目录、recordings/、subtitles/、models/ 与配置文件。
fn clean_temp_caches_in(
    library_dir: &Path,
    cache_dir: &Path,
    busy: bool,
) -> Result<CleanStats, String> {
    if busy {
        return Err("AI 任务正在运行中，请等待完成或取消后再清理临时缓存".to_string());
    }

    let mut stats = CleanStats::default();
    let mut failed_count: u64 = 0;
    let mut cleaned_tmp = false;
    let mut cleaned_peaks = false;
    let mut cleaned_mic = false;

    if let Ok(rd) = fs::read_dir(library_dir) {
        for entry in rd.flatten() {
            if is_skippable_entry(&entry) {
                continue;
            }
            let proj_dir = entry.path();
            let Ok(meta) = fs::symlink_metadata(&proj_dir) else { continue };
            if !meta.is_dir() {
                continue;
            }

            let sep_root = proj_dir.join("audio").join("separations");
            if sep_root.is_dir() && fs::symlink_metadata(&sep_root).map(|m| !is_reparse_point(&m)).unwrap_or(false) {
                if let Ok(sub_rd) = fs::read_dir(&sep_root) {
                    for sub in sub_rd.flatten() {
                        if is_skippable_entry(&sub) {
                            continue;
                        }
                        let name = sub.file_name().to_string_lossy().to_string();
                        if !is_staging_dir_name(&name) {
                            continue;
                        }
                        let p = sub.path();
                        // 严格限定直接位于 audio/separations 下的暂存目录
                        if p.parent() != Some(sep_root.as_path()) || !p.is_dir() {
                            continue;
                        }
                        let size = dir_size_bytes(&p);
                        let files_inside = count_regular_files(&p);
                        match fs::remove_dir_all(&p) {
                            Ok(()) => {
                                stats.removed_dirs += 1;
                                stats.removed_files += files_inside;
                                stats.freed_bytes = stats.freed_bytes.saturating_add(size);
                                cleaned_tmp = true;
                            }
                            Err(e) => {
                                failed_count += 1;
                                logging::warn(&format!("删除分离暂存目录失败 {}: {}", p.display(), e));
                            }
                        }
                    }
                }
            }

            let peaks_dir = proj_dir.join("audio").join("peaks");
            if peaks_dir.is_dir() {
                let mut files = Vec::new();
                collect_regular_files(&peaks_dir, 0, &mut files);
                for f in files {
                    let len = fs::symlink_metadata(&f).map(|m| m.len()).unwrap_or(0);
                    match fs::remove_file(&f) {
                        Ok(()) => {
                            stats.removed_files += 1;
                            stats.freed_bytes = stats.freed_bytes.saturating_add(len);
                            cleaned_peaks = true;
                        }
                        Err(e) => {
                            failed_count += 1;
                            logging::warn(&format!("删除波形缓存失败 {}: {}", f.display(), e));
                        }
                    }
                }
            }
        }
    }

    let mic_test_dir = cache_dir.join("mic_test");
    if mic_test_dir.is_dir() {
        let mut files = Vec::new();
        collect_regular_files(&mic_test_dir, 0, &mut files);
        for f in files {
            // 再次确认目标仍在 cache_dir/mic_test 子树内
            if !f.starts_with(&mic_test_dir) {
                continue;
            }
            let len = fs::symlink_metadata(&f).map(|m| m.len()).unwrap_or(0);
            match fs::remove_file(&f) {
                Ok(()) => {
                    stats.removed_files += 1;
                    stats.freed_bytes = stats.freed_bytes.saturating_add(len);
                    cleaned_mic = true;
                }
                Err(e) => {
                    failed_count += 1;
                    logging::warn(&format!("删除麦克风测试缓存失败 {}: {}", f.display(), e));
                }
            }
        }
    }

    if cleaned_tmp {
        stats.cleaned_categories.push("分离暂存目录".to_string());
    }
    if cleaned_peaks {
        stats.cleaned_categories.push("波形峰值缓存".to_string());
    }
    if cleaned_mic {
        stats.cleaned_categories.push("麦克风测试录音缓存".to_string());
    }
    if stats.removed_files == 0 && stats.removed_dirs == 0 {
        stats.skipped_note = Some("当前没有可清理的临时缓存".to_string());
    } else if failed_count > 0 {
        stats.skipped_note = Some(format!("有 {} 项文件/目录被占用或无权限，已跳过未删", failed_count));
    }

    Ok(stats)
}

fn strip_verbatim_prefix(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy().to_string();
    if let Some(rest) = s.strip_prefix("\\\\?\\UNC\\") {
        return PathBuf::from(format!("\\\\{}", rest));
    }
    if let Some(rest) = s.strip_prefix("\\\\?\\") {
        return PathBuf::from(rest);
    }
    p
}

fn canonical_clean(p: &Path) -> PathBuf {
    match fs::canonicalize(p) {
        Ok(c) => strip_verbatim_prefix(c),
        Err(_) => p.to_path_buf(),
    }
}

/// 校验规范化后的资料库目标路径：不得等于当前库、嵌套于当前库内部，或落入受保护的缓存/模型/日志目录。
fn validate_library_paths(
    target: &Path,
    current_library: &Path,
    app_data: &Path,
    protected_dirs: &[&Path],
) -> Result<(), String> {
    if target == current_library {
        return Err("新资料库位置与当前位置相同".to_string());
    }
    if target.starts_with(current_library) {
        return Err("新资料库位置不能位于当前资料库目录内部".to_string());
    }
    if target == app_data {
        return Err("不能将应用数据根目录直接设为资料库".to_string());
    }
    for protected in protected_dirs {
        if target == *protected || target.starts_with(protected) {
            return Err(format!(
                "新资料库位置不能与受保护目录重叠：{}",
                protected.display()
            ));
        }
    }
    Ok(())
}

fn is_same_or_nested(path: &Path, base: &Path) -> bool {
    path == base || path.starts_with(base)
}

#[tauri::command]
pub fn get_storage_overview(state: State<AppState>) -> CmdResult<serde_json::Value> {
    let paths = crate::paths_of(&state);
    let index = store::read_library(&paths).unwrap_or_default();

    let mut source_video_bytes = 0u64;
    let mut stems_bytes = 0u64;
    let mut recordings_bytes = 0u64;
    let mut subtitles_bytes = 0u64;
    let mut waveform_cache_bytes = 0u64;
    let mut tmp_staging_bytes = 0u64;
    let mut stale_tmp_dirs = 0u64;
    let mut broken_projects = 0u64;

    for entry in &index.projects {
        let dir = crate::project_dir(&paths, entry);
        let project_json = dir.join("project.json");
        if !dir.is_dir() || store::read_json::<ProjectData>(&project_json).is_none() {
            broken_projects += 1;
            continue;
        }
        source_video_bytes = source_video_bytes.saturating_add(dir_size_bytes(&dir.join("source")));
        recordings_bytes = recordings_bytes.saturating_add(dir_size_bytes(&dir.join("recordings")));
        subtitles_bytes = subtitles_bytes.saturating_add(dir_size_bytes(&dir.join("subtitles")));

        // stemsBytes 口径：audio/ 下分离成品与原始混合音频（不含已单列的 peaks/ 波形缓存）
        let audio_dir = dir.join("audio");
        let peaks_dir = audio_dir.join("peaks");
        let peaks_size = dir_size_bytes(&peaks_dir);
        waveform_cache_bytes = waveform_cache_bytes.saturating_add(peaks_size);
        stems_bytes = stems_bytes.saturating_add(
            dir_size_bytes(&audio_dir).saturating_sub(peaks_size),
        );

        let sep_root = audio_dir.join("separations");
        if let Ok(rd) = fs::read_dir(&sep_root) {
            for sub in rd.flatten() {
                if is_skippable_entry(&sub) {
                    continue;
                }
                let name = sub.file_name().to_string_lossy().to_string();
                let p = sub.path();
                if is_staging_dir_name(&name) && p.is_dir() {
                    tmp_staging_bytes = tmp_staging_bytes.saturating_add(dir_size_bytes(&p));
                    stale_tmp_dirs += 1;
                }
            }
        }
    }

    let (free_disk_bytes, total_disk_bytes) = disk_space_bytes(&paths.library);
    let library_bytes = dir_size_bytes(&paths.library);
    let cache_bytes = dir_size_bytes(&paths.cache_dir);
    let mic_test_cache_bytes = dir_size_bytes(&paths.cache_dir.join("mic_test"));
    let logs_bytes = dir_size_bytes(&paths.logs_dir);
    let models_bytes = dir_size_bytes(&paths.models_dir);

    Ok(serde_json::json!({
        "libraryRoot": paths.library.to_string_lossy().to_string(),
        "freeDiskBytes": free_disk_bytes,
        "totalDiskBytes": total_disk_bytes,
        "libraryBytes": library_bytes,
        "sourceVideoBytes": source_video_bytes,
        "stemsBytes": stems_bytes,
        "recordingsBytes": recordings_bytes,
        "subtitlesBytes": subtitles_bytes,
        "cacheBytes": cache_bytes,
        "waveformCacheBytes": waveform_cache_bytes,
        "micTestCacheBytes": mic_test_cache_bytes,
        "tmpStagingBytes": tmp_staging_bytes,
        "logsBytes": logs_bytes,
        "staleTmpDirs": stale_tmp_dirs,
        "brokenProjects": broken_projects,
        "sidecarBusy": state.sidecar.is_busy(),
        "modelsDir": paths.models_dir.to_string_lossy().to_string(),
        "modelsBytes": models_bytes
    }))
}

#[tauri::command]
pub fn clean_temp_caches(
    state: State<AppState>,
    confirm: bool,
) -> CmdResult<serde_json::Value> {
    if !confirm {
        return Err("缓存清理需要二次确认（confirm=true）".to_string());
    }
    let paths = crate::paths_of(&state);
    let stats = clean_temp_caches_in(&paths.library, &paths.cache_dir, state.sidecar.is_busy())?;
    logging::info(&format!(
        "临时缓存清理完成 removedFiles={} removedDirs={} freedBytes={} categories={:?}",
        stats.removed_files, stats.removed_dirs, stats.freed_bytes, stats.cleaned_categories
    ));
    serde_json::to_value(&stats).map_err(|e| format!("序列化清理结果失败：{}", e))
}

#[tauri::command]
pub fn change_library_root(
    app: AppHandle,
    state: State<AppState>,
    new_root: String,
) -> CmdResult<serde_json::Value> {
    let trimmed = new_root.trim();
    if trimmed.is_empty() {
        return Err("新资料库路径不能为空".to_string());
    }
    let target_raw = PathBuf::from(trimmed);
    if !target_raw.is_absolute() {
        return Err("新资料库路径必须是绝对路径（如 D:\\EnglishShadowLibrary）".to_string());
    }

    let old_paths = crate::paths_of(&state);
    let old_library = old_paths.library.clone();

    fs::create_dir_all(&target_raw)
        .map_err(|e| format!("创建新资料库目录失败 {}: {}", target_raw.display(), e))?;
    let new_lib = canonical_clean(&target_raw);
    let current_canon = canonical_clean(&old_library);
    let app_data_canon = canonical_clean(&old_paths.app_data);
    let protected: Vec<PathBuf> = vec![
        canonical_clean(&old_paths.cache_dir),
        canonical_clean(&old_paths.models_dir),
        canonical_clean(&old_paths.logs_dir),
    ];

    if new_lib == current_canon {
        return Err("新资料库位置与当前位置相同".to_string());
    }
    if is_same_or_nested(&new_lib, &current_canon) {
        return Err("新资料库位置不能位于当前资料库目录内部".to_string());
    }
    if new_lib == app_data_canon {
        return Err("不能将应用数据根目录直接设为资料库（请使用独立资料库子目录）".to_string());
    }
    for p in &protected {
        if is_same_or_nested(&new_lib, p) {
            return Err(format!(
                "新资料库位置不能与缓存/模型/日志目录重叠：{}",
                p.display()
            ));
        }
    }
    let protected_refs: Vec<&Path> = protected.iter().map(|p| p.as_path()).collect();
    validate_library_paths(&new_lib, &current_canon, &app_data_canon, &protected_refs)?;

    // 真实读写探针测试
    let probe = new_lib.join(format!(".es_write_test_{}.tmp", std::process::id()));
    fs::write(&probe, b"es-write-probe")
        .map_err(|e| format!("新资料库目录无写入权限 {}: {}", new_lib.display(), e))?;
    fs::remove_file(&probe)
        .map_err(|e| format!("新资料库目录临时探针清理失败（请检查权限）{}: {}", new_lib.display(), e))?;

    let mut next_paths = old_paths.clone();
    next_paths.library = new_lib.clone();
    next_paths.library_file = new_lib.join("library.json");

    if !next_paths.library_file.exists() {
        // 非破坏性切换：不搬移旧库文件，仅扫描新位置一级子目录中已有 project.json 的项目文件夹
        let mut index = LibraryIndex::default();
        if let Ok(rd) = fs::read_dir(&new_lib) {
            for entry in rd.flatten() {
                if is_skippable_entry(&entry) {
                    continue;
                }
                let dir = entry.path();
                if !dir.is_dir() {
                    continue;
                }
                let pj = dir.join("project.json");
                if !pj.is_file() {
                    continue;
                }
                if let Some(proj) = store::read_json::<ProjectData>(&pj) {
                    let folder = entry.file_name().to_string_lossy().to_string();
                    index.projects.push(LibraryEntry {
                        project_id: proj.project_id,
                        folder_name: folder.clone(),
                        display_name: if proj.display_name.trim().is_empty() {
                            folder.clone()
                        } else {
                            proj.display_name
                        },
                        rel_path: folder,
                        created_at: proj.created_at,
                        last_opened_at: None,
                    });
                }
            }
        }
        store::write_library(&next_paths, &index)?;
    } else {
        let _ = store::read_library(&next_paths)?;
    }

    app.asset_protocol_scope()
        .allow_directory(&new_lib, true)
        .map_err(|e| format!("授权新资料库 asset 协议失败：{}", e))?;

    {
        let mut guard = state
            .paths
            .lock()
            .map_err(|_| "paths 锁损坏".to_string())?;
        guard.library = next_paths.library.clone();
        guard.library_file = next_paths.library_file.clone();
    }

    let mut settings = crate::read_settings(&next_paths);
    settings.library_root = Some(new_lib.to_string_lossy().to_string());
    if let Err(e) = crate::write_settings(&next_paths, &settings) {
        if let Ok(mut guard) = state.paths.lock() {
            guard.library = old_library;
            guard.library_file = old_paths.library_file.clone();
        }
        return Err(format!("保存资料库位置设置失败（已回滚运行时路径）：{}", e));
    }

    let latest_paths = crate::paths_of(&state);
    let index = store::read_library(&latest_paths)?;
    let summaries: Vec<ProjectSummary> = index
        .projects
        .iter()
        .map(|e| crate::summary_of(&latest_paths, e))
        .collect();

    logging::info(&format!(
        "资料库位置切换（非破坏性，旧库完整保留）from={} to={} projects={}",
        old_paths.library.display(),
        new_lib.display(),
        summaries.len()
    ));

    Ok(serde_json::json!({
        "libraryRoot": new_lib.to_string_lossy().to_string(),
        "projects": summaries
    }))
}

#[tauri::command]
pub fn restore_clip_recording(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    recording_id: String,
) -> CmdResult<ProjectData> {
    let paths = crate::paths_of(&state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = crate::project_dir(&paths, &entry);
    let project_json = dir.join("project.json");

    let updated = store::mutate_project_file(&project_json, |p| {
        let clip = p
            .clips
            .iter_mut()
            .find(|c| c.clip_id == clip_id)
            .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
        let rec = clip
            .recordings
            .iter_mut()
            .find(|r| r.recording_id == recording_id)
            .ok_or_else(|| format!("找不到个人录音：{}", recording_id))?;
        if rec.deleted_at.is_some() {
            rec.deleted_at = None;
        }
        // 保证恢复后的录音在 computePlayMixPlan 中可播放（撤销快照恢复时亦保持此行为）
        clip.voice_group_deleted = false;
        if clip.active_recording_id.is_none() {
            clip.active_recording_id = Some(recording_id.clone());
        }
        p.updated_at = logging::now_iso();
        crate::clips::reconcile_clip_domain_in(p);
        Ok(())
    })?;

    logging::info(&format!(
        "恢复软删个人录音 project={} clip={} recording={}",
        project_id, clip_id, recording_id
    ));
    Ok(updated)
}

#[tauri::command]
pub async fn release_ai_models(
    app: AppHandle,
    state: State<'_, AppState>,
) -> CmdResult<serde_json::Value> {
    if state.sidecar.is_busy() {
        return Err("AI 任务正在运行，请先取消或完成后再释放模型内存".to_string());
    }
    let app2 = app.clone();
    tauri::async_runtime::spawn_blocking(move || -> CmdResult<serde_json::Value> {
        let st = app2.state::<AppState>();
        if st.sidecar.is_busy() {
            return Err("AI 任务正在运行，请先取消或完成后再释放模型内存".to_string());
        }
        let val = st
            .sidecar
            .call(&app2, "release_models", serde_json::json!({}), Duration::from_secs(60))?;
        logging::info(&format!("ai 释放已加载模型结果={}", val));
        Ok(if val.is_object() {
            val
        } else {
            serde_json::json!({ "ok": true, "result": val })
        })
    })
    .await
    .map_err(|e| format!("任务执行异常：{}", e))?
}

#[tauri::command]
pub async fn ensure_asr_model(
    app: AppHandle,
    state: State<'_, AppState>,
    model_id: String,
) -> CmdResult<serde_json::Value> {
    let model_id = model_id.trim().to_string();
    if model_id.is_empty() || model_id.len() > 64 {
        return Err("模型 ID 不能为空且长度不能超过 64 个字符".to_string());
    }
    if !model_id
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_'))
    {
        return Err("模型 ID 只能包含字母、数字及 . - _ 字符".to_string());
    }
    let _asr_guard = state
        .sidecar
        .acquire_kind_busy(crate::sidecar::BusyKind::Asr, app.clone())?;

    let task_handle = state.tasks.create(&app, "ensure_model", "", None, Some(model_id.clone()), 0.0, None);
    state.tasks.try_start(&app, &task_handle.task_id)?;
    let task_id = task_handle.task_id.clone();

    let endpoint = crate::asr_endpoint(&crate::read_settings(&crate::paths_of(&state)));
    logging::info(&format!(
        "task={} 开始下载/校验 ASR 识别模型 model={} endpoint={}",
        task_id,
        model_id,
        endpoint.as_deref().unwrap_or("https://hf-mirror.com")
    ));
    let app2 = app.clone();
    let log_model = model_id.clone();
    let tid_w = task_id.clone();
    let result = tauri::async_runtime::spawn_blocking(move || -> CmdResult<serde_json::Value> {
        let st = app2.state::<AppState>();
        st.sidecar.call(
            &app2,
            "ensure_model",
            serde_json::json!({ "model": model_id, "endpoint": endpoint, "taskId": tid_w }),
            Duration::from_secs(1800),
        )
    })
    .await
    .map_err(|e| format!("任务执行异常：{}", e))?;
    let _ = tid_w;
    match &result {
        Ok(_) => { state.tasks.mark_completed(&app, &task_id, Some("模型下载/校验完成".into()), Some(0)); }
        Err(e) => {
            if e.contains("cancelled") || e.contains("取消") {
                state.tasks.confirm_cancelled(&app, &task_id, Some(e.clone()), None);
            } else {
                state.tasks.mark_failed(&app, &task_id, "model_download_failed", e, None);
            }
        }
    }

    match &result {
        Ok(val) => logging::info(&format!("ASR 模型下载/校验完成 model={} result={}", log_model, val)),
        Err(e) => logging::warn(&format!("ASR 模型下载/校验失败 model={} err={}", log_model, e)),
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_test_root(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!("es_storage5_test_{}_{}_{}", tag, std::process::id(), nanos))
    }

    #[test]
    fn clean_temp_caches_only_removes_whitelist() {
        let root = make_test_root("clean");
        let library = root.join("Library");
        let cache = root.join("app_data").join("cache");
        let proj = library.join("Video_001");

        let tmp_a = proj.join("audio/separations/sep_123.tmp");
        let tmp_b = proj.join("audio/separations/.tmp_xxx");
        let done_sep = proj.join("audio/separations/sep_abc");
        let peaks = proj.join("audio/peaks");
        let rec_dir = proj.join("recordings");
        let src_dir = proj.join("source");
        fs::create_dir_all(&tmp_a).unwrap();
        fs::create_dir_all(&tmp_b).unwrap();
        fs::create_dir_all(&done_sep).unwrap();
        fs::create_dir_all(&peaks).unwrap();
        fs::create_dir_all(&rec_dir).unwrap();
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(cache.join("mic_test/recordings/test")).unwrap();

        fs::write(tmp_a.join("partial.wav"), vec![1u8; 100]).unwrap();
        fs::write(tmp_b.join("partial2.wav"), vec![2u8; 50]).unwrap();
        fs::write(done_sep.join("background.wav"), vec![3u8; 200]).unwrap();
        fs::write(proj.join("audio/original_mix.wav"), vec![4u8; 300]).unwrap();
        fs::write(peaks.join("wave_1.json"), vec![5u8; 20]).unwrap();
        let rec_wav = rec_dir.join("r1.wav");
        fs::write(&rec_wav, vec![6u8; 500]).unwrap();
        fs::write(src_dir.join("video.mp4"), vec![7u8; 800]).unwrap();
        fs::write(proj.join("project.json"), b"{}").unwrap();
        fs::write(cache.join("mic_test/test.wav"), vec![8u8; 64]).unwrap();
        fs::write(cache.join("mic_test/recordings/test/t2.wav"), vec![9u8; 64]).unwrap();

        // AI 忙时拒绝清理
        assert!(clean_temp_caches_in(&library, &cache, true).is_err());
        assert!(tmp_a.exists());

        let stats = clean_temp_caches_in(&library, &cache, false).unwrap();
        assert_eq!(stats.removed_dirs, 2);
        assert!(!tmp_a.exists() && !tmp_b.exists());
        assert!(!peaks.join("wave_1.json").exists() && peaks.exists());
        assert!(!cache.join("mic_test/test.wav").exists());
        assert!(!cache.join("mic_test/recordings/test/t2.wav").exists());

        // 受保护内容保持不变
        assert_eq!(fs::read(&rec_wav).unwrap(), vec![6u8; 500]);
        assert_eq!(fs::read(done_sep.join("background.wav")).unwrap(), vec![3u8; 200]);
        assert_eq!(fs::read(proj.join("audio/original_mix.wav")).unwrap(), vec![4u8; 300]);
        assert_eq!(fs::read(src_dir.join("video.mp4")).unwrap(), vec![7u8; 800]);
        assert!(proj.join("project.json").exists());
        assert_eq!(stats.cleaned_categories.len(), 3);

        // 再次清理无内容时如实说明
        let again = clean_temp_caches_in(&library, &cache, false).unwrap();
        assert_eq!(again.removed_files, 0);
        assert_eq!(again.removed_dirs, 0);
        assert!(again.skipped_note.is_some());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn library_nesting_validation_rejects_unsafe_targets() {
        let root = make_test_root("nest");
        let app_data = root.join("AppData");
        let current = app_data.join("Library");
        let target_inside = current.join("Nested");
        let target_sibling = root.join("OtherLibrary");
        let protected_cache = app_data.join("cache");
        fs::create_dir_all(&target_inside).unwrap();
        fs::create_dir_all(&target_sibling).unwrap();
        fs::create_dir_all(&protected_cache).unwrap();
        let prot_refs: Vec<&Path> = vec![protected_cache.as_path()];

        assert!(validate_library_paths(&current, &current, &app_data, &prot_refs).is_err());
        assert!(validate_library_paths(&target_inside, &current, &app_data, &prot_refs).is_err());
        assert!(validate_library_paths(&protected_cache, &current, &app_data, &prot_refs).is_err());
        assert!(validate_library_paths(&target_sibling, &current, &app_data, &prot_refs).is_ok());

        assert!(is_staging_dir_name("sep_abc123.tmp"));
        assert!(is_staging_dir_name(".tmp_xxx"));
        assert!(!is_staging_dir_name("sep_abc123"));

        let _ = fs::remove_dir_all(&root);
    }
}
