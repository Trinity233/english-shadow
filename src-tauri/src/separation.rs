//! 阶段 3：音源分离宿主逻辑（原始混合音频提取、S 分离、模型下载/导入、轨道与版本管理）。
//!
//! 铁律：
//! - 原始视频 `source/` 永不修改、永不覆盖；提取的 `audio/original_mix.wav` 一旦有效生成也绝不覆盖；
//! - 每次分离产物写入独立 `audio/separations/sep_xxx/` 目录，旧版本保留且可切换，失败/取消只清理本次 `.tmp`；
//! - Background Audio 轨道恒为 `locked: true`，替换原始混合轨道，不参与人声切换、不可删除；
//! - 所有文件引用在 `project.json` 中均为相对路径，返回前端播放的绝对路径只在本模块由项目根拼接。

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

use crate::logging;
use crate::model::{
    AudioInfo, ProjectData, SeparationHistoryEntry, StemInfo, Track,
};
use crate::sidecar::BusyGuard;
use crate::waveform::{self, WaveformData};
use crate::{paths_of, project_dir, store, AppState};

pub const ORIGINAL_MIX_REL: &str = "audio/original_mix.wav";
pub const SEPARATIONS_DIR_REL: &str = "audio/separations";

/// 纯逻辑：校验并归一化分离区间（供命令与单元测试共用）。
pub fn normalize_range(
    start: Option<f64>,
    end: Option<f64>,
    default_anchor: f64,
    duration: f64,
) -> Result<(f64, f64), String> {
    if !duration.is_finite() || duration <= 0.0 {
        return Err("视频时长无效，无法分离".to_string());
    }
    let s = start.unwrap_or(default_anchor);
    let s = s.max(0.0).min((duration - 1.0).max(0.0));
    let e = match end {
        Some(v) => v.min(duration),
        None => (s + 30.0).min(duration),
    };
    if !s.is_finite() || !e.is_finite() || e <= s || e - s < 1.0 {
        return Err(format!(
            "分离区间无效（{:.2}s ~ {:.2}s）：终点必须大于起点且时长不少于 1 秒",
            s, e
        ));
    }
    Ok(((s * 1000.0).round() / 1000.0, (e * 1000.0).round() / 1000.0))
}

/// 纯逻辑：构建分离后的轨道列表（Background 锁定 + Original Voice，替换原 mixed 轨道，保留用户增益）。
pub fn build_separated_tracks(
    existing: &[Track],
    bg_rel: &str,
    voice_rel: &str,
) -> Vec<Track> {
    let prev_bg = existing.iter().find(|t| t.kind == "background");
    let prev_voice = existing.iter().find(|t| t.kind == "originalVoice");
    let prev_voice_id = existing
        .iter()
        .find(|t| t.kind == "originalVoice")
        .map(|t| t.track_id.clone());

    let mut bg = prev_bg.cloned().unwrap_or(Track {
        track_id: "trk_bg".to_string(),
        kind: "background".to_string(),
        rel_path: None,
        clip_id: None,
        recording_id: None,
        gain_db: 0.0,
        locked: true,
        label: None,
        deleted_at: None,
    });
    bg.kind = "background".to_string();
    bg.locked = true; // 强制锁定
    bg.deleted_at = None;
    bg.rel_path = Some(bg_rel.to_string());
    bg.clip_id = None;
    bg.recording_id = None;

    let mut voice = prev_voice.cloned().unwrap_or(Track {
        track_id: prev_voice_id.unwrap_or_else(|| "trk_voice".to_string()),
        kind: "originalVoice".to_string(),
        rel_path: None,
        clip_id: None,
        recording_id: None,
        gain_db: 0.0,
        locked: false,
        label: None,
        deleted_at: None,
    });
    voice.kind = "originalVoice".to_string();
    voice.locked = false;
    voice.deleted_at = None; // 重新分离生成的人声轨恢复为有效活动轨
    voice.rel_path = Some(voice_rel.to_string());

    vec![bg, voice]
}

pub fn stem_files_exist(dir: &Path, project: &ProjectData) -> bool {
    match (&project.separation.background, &project.separation.voice) {
        (Some(bg), Some(v)) => {
            !bg.rel_path.contains("..")
                && !v.rel_path.contains("..")
                && dir.join(&bg.rel_path).is_file()
                && dir.join(&v.rel_path).is_file()
        }
        _ => false,
    }
}

/// 纯逻辑：恢复上次未正常结束留下的 running 状态（应用重启后不能让 UI 永久显示 running）。
pub fn recover_stale_running(project: &mut ProjectData, stems_exist: bool) -> bool {
    let sep_running = project.separation.status == "running";
    let task_running = project.ai_state.separation_task.status == "running";
    if !sep_running && !task_running {
        return false;
    }
    project.separation.status = if stems_exist {
        "done".to_string()
    } else {
        "none".to_string()
    };
    project.ai_state.separation_task.status = "failed".to_string();
    project.ai_state.separation_task.error_message =
        Some("上次分离因应用退出而中断，已恢复原始素材与此前版本状态".to_string());
    project.ai_state.separation_task.updated_at = Some(logging::now_iso());
    project.updated_at = logging::now_iso();
    true
}

fn read_project_in(dir: &Path) -> Result<ProjectData, String> {
    store::read_json::<ProjectData>(&dir.join("project.json"))
        .ok_or_else(|| "项目文件缺失或损坏".to_string())
}

fn project_dir_for(state: &State<AppState>, project_id: &str) -> Result<PathBuf, String> {
    let paths = paths_of(state);
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    Ok(project_dir(&paths, &entry))
}

/// 原子重命名并带 Windows 短暂占用重试。
fn rename_with_retry(src: &Path, dst: &Path) -> Result<(), String> {
    let mut last = String::new();
    for i in 0..6 {
        match std::fs::rename(src, dst) {
            Ok(()) => return Ok(()),
            Err(e) => {
                last = e.to_string();
                std::thread::sleep(Duration::from_millis(250 * (i + 1)));
            }
        }
    }
    Err(format!("重命名失败 {} -> {}：{}", src.display(), dst.display(), last))
}

/// 提取 48 kHz 立体声 PCM16 原始混合音频到 `audio/original_mix.wav`。
/// 已存在且参数/时长有效时直接复用（绝不覆盖）；若旧缓存损坏则改名备份为 `.bad-<ts>.wav` 后再写新文件。
/// FFmpeg 在全新线程中执行并显式指定工作目录（规避 COM 对话框后子进程退出码 5）。
pub fn extract_original_mix(
    dir: &Path,
    video_rel: &str,
    expected_duration: f64,
    cancel_handle: Option<&crate::tasks::TaskHandle>,
) -> Result<AudioInfo, String> {
    let target = dir.join(ORIGINAL_MIX_REL);
    let dur_tolerance = (expected_duration * 0.01).max(1.0).max(0.5);

    let check_valid = |p: &Path| -> Option<f64> {
        let h = waveform::parse_wav_header(p).ok()?;
        if h.sample_rate == 48000 && h.channels == 2 && h.duration_sec > 0.0 {
            if expected_duration <= 0.0 || (h.duration_sec - expected_duration).abs() <= dur_tolerance {
                return Some(h.duration_sec);
            }
        }
        None
    };

    if let Some(d) = check_valid(&target) {
        logging::info(&format!(
            "original_mix 复用已有文件 path={} duration={:.2}s（不重复提取、不覆盖）",
            target.display(),
            d
        ));
        return Ok(AudioInfo {
            rel_path: ORIGINAL_MIX_REL.to_string(),
            sample_rate: Some(48000),
            channels: Some(2),
            duration_sec: Some(d),
        });
    }

    let video = dir.join(video_rel);
    if !video.is_file() {
        return Err(format!("视频文件缺失：{}", video.display()));
    }
    if let Some(parent) = target.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建音频目录失败：{}", e))?;
    }

    let ffmpeg = crate::media::resolve_tool("ffmpeg")
        .ok_or_else(|| "未找到 FFmpeg，无法提取原始音频".to_string())?;
    let tmp = target.with_file_name(format!("original_mix.{}.tmp.wav", std::process::id()));
    let _ = std::fs::remove_file(&tmp);

    // 直接在本线程 spawn FFmpeg 并每 50ms 轮询退出与取消标记：取消立即杀子进程并清理临时文件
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
        "2",
        "-ar",
        "48000",
        "-c:a",
        "pcm_s16le",
        &tmp.to_string_lossy(),
    ]);
    if let Some(pd) = ffmpeg.parent() {
        cmd.current_dir(pd);
    }
    cmd.stdout(std::process::Stdio::null()).stderr(std::process::Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动 FFmpeg 提取原始音频失败：{}", e))?;
    let t0 = std::time::Instant::now();
    loop {
        let cancelled = cancel_handle.map(|h| h.is_cancel_requested()).unwrap_or(false);
        if cancelled {
            let _ = child.kill();
            let status = child.wait().ok();
            let _ = std::fs::remove_file(&tmp);
            logging::warn(&format!(
                "taskId={} stage=ffmpeg_audio_extract 已取消并终止 FFmpeg 子进程 exitCode={:?}",
                cancel_handle.map(|h| h.task_id.as_str()).unwrap_or("-"),
                status.and_then(|s| s.code())
            ));
            return Err("CANCELLED: 原始混合音频提取已取消".to_string());
        }
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() {
                    let stderr = child.stderr.take().and_then(|mut r| {
                        use std::io::Read;
                        let mut s = String::new();
                        let _ = r.read_to_string(&mut s);
                        Some(s)
                    }).unwrap_or_default();
                    let _ = std::fs::remove_file(&tmp);
                    let tail: String = stderr.chars().rev().take(600).collect::<String>().chars().rev().collect();
                    return Err(format!("FFmpeg 提取原始音频失败（退出码 {:?}）：{}", status.code(), tail));
                }
                break;
            }
            Ok(None) => {
                if t0.elapsed().as_secs() > 600 {
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = std::fs::remove_file(&tmp);
                    return Err("FFmpeg 提取原始音频超时（600 秒），已终止".to_string());
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            Err(e) => return Err(format!("等待 FFmpeg 进程状态失败：{}", e)),
        }
    }

    let d = check_valid(&tmp).ok_or_else(|| "提取出的原始音频参数异常或文件不完整".to_string())?;
    if target.exists() {
        // 不删除旧文件，改名备份保留
        let bad = target.with_file_name(format!(
            "original_mix.bad-{}.wav",
            chrono::Local::now().format("%Y%m%d%H%M%S")
        ));
        let _ = std::fs::rename(&target, &bad);
    }
    rename_with_retry(&tmp, &target)?;

    logging::info(&format!(
        "original_mix 提取完成 path={} duration={:.2}s sr=48000 ch=2",
        target.display(),
        d
    ));

    Ok(AudioInfo {
        rel_path: ORIGINAL_MIX_REL.to_string(),
        sample_rate: Some(48000),
        channels: Some(2),
        duration_sec: Some(d),
    })
}

fn apply_audio_info_to_project(project: &mut ProjectData, info: AudioInfo) {
    project.source.audio = Some(info.clone());
    for t in project.tracks.iter_mut() {
        if t.kind == "mixed" {
            t.rel_path = Some(info.rel_path.clone());
        }
    }
    project.updated_at = logging::now_iso();
}

#[tauri::command]
pub async fn extract_original_audio(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
) -> Result<ProjectData, String> {
    let dir = project_dir_for(&state, &project_id)?;
    let p0 = read_project_in(&dir)?;
    let video_rel = p0.source.video.rel_path.clone();
    let duration = p0.source.video.duration_sec;

    // 纯 FFmpeg 音频处理任务：纳入统一任务管理器，支持 cancel_task 立即终止 FFmpeg 并清理临时文件
    let task_handle = state
        .tasks
        .create(&app, "ffmpeg_audio", &project_id, None, None, duration, None);
    state.tasks.try_start(&app, &task_handle.task_id)?;
    let task_id = task_handle.task_id.clone();
    let dir_w = dir.clone();

    let res = tauri::async_runtime::spawn_blocking(move || {
        extract_original_mix(&dir_w, &video_rel, duration, Some(&task_handle))
    })
    .await
    .map_err(|e| format!("提取线程异常：{}", e))?;

    match res {
        Ok(info) => {
            let file = dir.join("project.json");
            let committed = state.tasks.commit_if_not_cancelled(&app, &task_id, || {
                store::mutate_project_file(&file, |cur| {
                    apply_audio_info_to_project(cur, info.clone());
                    Ok(())
                })?;
                Ok(())
            })?;
            if !committed {
                return Err("原始音频提取已取消（未覆盖已有混合音频）".to_string());
            }
            let project = read_project_in(&dir)?;
            state.tasks.mark_completed(&app, &task_id, Some("原始混合音频已就绪".to_string()), Some(0));
            Ok(project)
        }
        Err(e) => {
            if e.starts_with("CANCELLED:") {
                state
                    .tasks
                    .confirm_cancelled(&app, &task_id, Some(e.clone()), None);
            } else {
                state
                    .tasks
                    .mark_failed(&app, &task_id, "ffmpeg_extract_failed", &e, None);
            }
            Err(e)
        }
    }
}

#[derive(Debug, Clone, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct SeparationOptions {
    #[serde(default)]
    pub start_sec: Option<f64>,
    #[serde(default)]
    pub end_sec: Option<f64>,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    pub hop_sec: Option<f64>,
    #[serde(default)]
    pub allow_long: Option<bool>,
    /// 可选：本次分离直接绑定的学习片段 ID（优先于按区间重合推断）。
    #[serde(default)]
    pub clip_id: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
struct SeparateResult {
    engine: String,
    model: String,
    provider_used: String,
    #[serde(default)]
    hop_sec: f64,
    #[serde(default)]
    chunk_sec: f64,
    range_start_sec: f64,
    range_end_sec: f64,
    range_duration_sec: f64,
    #[serde(default)]
    total_elapsed_sec: f64,
}

fn sep_id_from_rel(rel: &str) -> Option<String> {
    Path::new(rel)
        .parent()
        .and_then(|p| p.file_name())
        .map(|s| s.to_string_lossy().to_string())
}

pub(crate) fn current_as_history_entry(project: &ProjectData) -> Option<SeparationHistoryEntry> {
    let bg = project.separation.background.clone()?;
    let voice = project.separation.voice.clone()?;
    let sep_id = sep_id_from_rel(&bg.rel_path).unwrap_or_else(|| format!("sep_hist_{}", project.updated_at.len()));
    Some(SeparationHistoryEntry {
        sep_id,
        clip_id: project.separation.clip_id.clone(),
        engine: project.separation.engine.clone(),
        model: project.separation.model.clone(),
        provider: project.separation.provider.clone(),
        hop_sec: project.separation.hop_sec,
        start_sec: project.separation.range_start_sec.unwrap_or(0.0),
        end_sec: project.separation.range_end_sec.unwrap_or(0.0),
        completed_at: project.separation.completed_at.clone(),
        elapsed_sec: project.separation.elapsed_sec,
        background: bg,
        voice,
    })
}

/// 仅清理本次运行对应的 `<out_dir>.tmp` 暂存目录（明确在 audio/separations 下且以 .tmp 结尾）。
fn cleanup_staging_tmp(project_dir: &Path, out_dir: &Path) -> Result<(), String> {
    let seps_root = project_dir.join("audio").join("separations");
    let tmp = out_dir.with_file_name(format!(
        "{}.tmp",
        out_dir
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default()
    ));
    // 路径守卫：必须在 audio/separations 目录内且以 .tmp 结尾，绝不触碰正式目录或素材目录
    if !tmp.starts_with(&seps_root)
        || !tmp.to_string_lossy().ends_with(".tmp")
        || !tmp.is_dir()
    {
        return Ok(());
    }
    for attempt in 0..8 {
        match std::fs::remove_dir_all(&tmp) {
            Ok(()) => return Ok(()),
            Err(_) => std::thread::sleep(Duration::from_millis(200 * (attempt + 1))),
        }
    }
    logging::warn(&format!("清理暂存目录重试后仍存在：{}", tmp.display()));
    Ok(())
}

fn persist_task_failure(
    dir: &Path,
    project_id: &str,
    cancelled: bool,
    message: &str,
) -> Result<(), String> {
    let mut project = read_project_in(dir)?;
    let stems_ok = stem_files_exist(dir, &project);
    project.separation.status = if stems_ok {
        "done".to_string()
    } else {
        // schema 的 separation.status 枚举为 none|running|done|failed
        if cancelled { "none".to_string() } else { "failed".to_string() }
    };
    project.ai_state.separation_task.status = if cancelled {
        "cancelled".to_string()
    } else {
        "failed".to_string()
    };
    project.ai_state.separation_task.error_message = Some(message.chars().take(480).collect());
    project.ai_state.separation_task.updated_at = Some(logging::now_iso());
    project.updated_at = logging::now_iso();
    store::write_json_atomic(&dir.join("project.json"), &project)?;
    logging::info(&format!(
        "separate {} project={} stemsKept={} msg={}",
        if cancelled { "取消" } else { "失败" },
        project_id,
        stems_ok,
        message
    ));
    Ok(())
}

#[tauri::command]
pub async fn start_separation(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    options: Option<SeparationOptions>,
) -> Result<ProjectData, String> {
    let _busy_guard: BusyGuard = state.sidecar.acquire_kind_busy(crate::sidecar::BusyKind::Separation, app.clone())?;

    let dir = project_dir_for(&state, &project_id)?;
    let opts = options.unwrap_or_default();

    let provider = opts.provider.clone().unwrap_or_else(|| "auto".to_string());
    if !matches!(provider.as_str(), "auto" | "dml" | "cpu") {
        return Err(format!("不支持的分离设备选项：{}", provider));
    }
    let hop_sec = opts.hop_sec.unwrap_or(4.0);
    if !(0.5..=8.0).contains(&hop_sec) || !hop_sec.is_finite() {
        return Err(format!("步进秒数必须在 0.5~8 之间，当前 {}", hop_sec));
    }
    let allow_long = opts.allow_long.unwrap_or(false);

    let project0 = read_project_in(&dir)?;
    let duration = project0.source.video.duration_sec;
    let anchor = if let Some(prev_start) = project0.separation.range_start_sec {
        // 用户未指定起点时优先沿用上次范围起点（便于在已分离区间微调重跑）
        prev_start
    } else {
        project0.ui.last_playhead_sec
    };
    // 若调用方传了 start_sec 则尊重；否则默认从上次分离起点或播放头起 30s
    let (s0, e0) = normalize_range(opts.start_sec, opts.end_sec, anchor, duration)?;
    // 建立分离区间与学习片段的稳定 segmentId 关联：优先显式 clip_id，其次区间精确匹配的片段
    let target_clip_id: Option<String> = opts
        .clip_id
        .clone()
        .filter(|cid| project0.clips.iter().any(|c| &c.clip_id == cid))
        .or_else(|| {
            project0
                .clips
                .iter()
                .find(|c| (c.start_sec - s0).abs() < 0.05 && (c.end_sec - e0).abs() < 0.05)
                .map(|c| c.clip_id.clone())
        });
    let target_clip_id_for_work = target_clip_id.clone();
    if (e0 - s0) > 300.0 && !allow_long {
        return Err(format!(
            "当前区间 {:.0} 秒较长（超过 300 秒安全阈值）。请缩短分离区间，或明确确认长时间分离后再执行。",
            e0 - s0
        ));
    }

    // 标记 running（保留旧 background/voice 引用，运行期间旧版本依然可播放；失败/取消可恢复 done）
    {
        let mut p = read_project_in(&dir)?;
        p.separation.status = "running".to_string();
        p.separation.started_at = Some(logging::now_iso());
        p.separation.error_message = None;
        p.ai_state.separation_task.status = "running".to_string();
        p.ai_state.separation_task.model = Some("bandit-v2-speech".to_string());
        p.ai_state.separation_task.error_message = None;
        p.ai_state.separation_task.updated_at = Some(logging::now_iso());
        p.updated_at = logging::now_iso();
        store::write_json_atomic(&dir.join("project.json"), &p)?;
    }

    let task_handle = state.tasks.create(
        &app,
        "separate",
        &project_id,
        None,
        Some("bandit-v2-speech".to_string()),
        (e0 - s0).max(0.0),
        None,
    );
    state.tasks.try_start(&app, &task_handle.task_id)?;
    let task_id = task_handle.task_id.clone();
    let task_id_for_work = task_id.clone();

    let app_blocking = app.clone();
    let dir_clone = dir.clone();
    let project_id_log = project_id.clone();

    let work_result: Result<ProjectData, String> = async move {
        // 先确认分离模型已下载且 SHA-256 有效
        {
            let sidecar = &app_blocking.state::<AppState>().sidecar;
            let st = sidecar.call(&app_blocking, "separation_model_status", json!({}), Duration::from_secs(30))?;
            if !st.get("downloaded").and_then(|v| v.as_bool()).unwrap_or(false) {
                return Err("SEPARATION_MODEL_MISSING: 分离模型未下载或校验未通过。请点击「下载分离模型」（约 77 MB，许可 CC BY-SA 4.0）或「导入本地模型」。".to_string());
            }
        }

        let dir_w = dir_clone.clone();
        let app_w = app_blocking.clone();
        let pid_w = project_id_log.clone();

        let task_id_w = task_id_for_work;
        let target_clip_id_w = target_clip_id_for_work.clone();
        tauri::async_runtime::spawn_blocking(move || -> Result<ProjectData, String> {
            logging::info(&format!(
                "separate 开始 taskId={} project={} range={:.2}-{:.2}s provider={} hop={}",
                task_id_w, pid_w, s0, e0, provider, hop_sec
            ));
            if let Some(st) = app_w.try_state::<AppState>() {
                st.tasks.set_stage(&app_w, &task_id_w, "ffmpeg_audio_extract", Some("正在准备原始混合音频".into()), None, None, None);
            }

            // 1) 提取或复用永久原始混合音频（支持取消立即终止 FFmpeg 子进程）
            let p_init = read_project_in(&dir_w)?;
            let mix_info = match extract_original_mix(
                &dir_w,
                &p_init.source.video.rel_path,
                p_init.source.video.duration_sec,
                Some(&task_handle),
            ) {
                Ok(m) => m,
                Err(e) => {
                    return Err(e);
                }
            };
            {
                let mut p = read_project_in(&dir_w)?;
                apply_audio_info_to_project(&mut p, mix_info.clone());
                store::write_json_atomic(&dir_w.join("project.json"), &p)?;
            }

            // 2) 按原始混合 WAV 实际时长收紧区间
            let mix_wav = dir_w.join(ORIGINAL_MIX_REL);
            let mix_meta_before = std::fs::metadata(&mix_wav).map_err(|e| e.to_string())?;
            let wav_dur = mix_info.duration_sec.unwrap_or(duration);
            let (start, end) = normalize_range(Some(s0), Some(e0), s0, wav_dur)?;

            let sep_id = store::new_id("sep");
            let out_dir = dir_w
                .join("audio")
                .join("separations")
                .join(&sep_id);
            if out_dir.exists() {
                return Err("内部错误：生成的分离目录名冲突".to_string());
            }

            let sidecar_state = app_w.state::<AppState>();
            let sidecar = &sidecar_state.sidecar;
            if let Some(st) = app_w.try_state::<AppState>() {
                st.tasks.set_stage(&app_w, &task_id_w, "separating", Some("正在执行人声/背景分离".into()), None, None, None);
            }
            let params = json!({
                "taskId": task_id_w,
                "projectId": pid_w,
                "inputWav": mix_wav.to_string_lossy(),
                "outDir": out_dir.to_string_lossy(),
                "startSec": start,
                "endSec": end,
                "provider": provider,
                "hopSec": hop_sec,
                "chunkSec": 8.0,
            });
            let timeout_secs = (((end - start) * 20.0).ceil() as u64).clamp(900, 86400);
            let call_res = sidecar.call(&app_w, "separate", params, Duration::from_secs(timeout_secs));

            let val = match call_res {
                Ok(v) => v,
                Err(e) => {
                    let cancelled = e.contains("cancelled") || task_handle.is_cancel_requested();
                    if !cancelled {
                        // 宿主超时/连接异常时只通知 sidecar 取消本任务，绝不误取消并行运行的字幕任务
                        let _ = sidecar.notify("cancel", json!({ "taskId": task_id_w }));
                    }
                    std::thread::sleep(Duration::from_millis(400));
                    let _ = cleanup_staging_tmp(&dir_w, &out_dir);
                    if cancelled {
                        return Err(format!("CANCELLED: 音源分离已取消"));
                    }
                    return Err(format!("音源分离失败：{}", e));
                }
            };

            let parsed: SeparateResult = match serde_json::from_value(val) {
                Ok(p) => p,
                Err(e) => {
                    let _ = cleanup_staging_tmp(&dir_w, &out_dir);
                    return Err(format!("解析分离结果失败：{}", e));
                }
            };

            // 3) 校验原始混合 WAV 未改变，且分离产物存在且非空
            let mix_meta_after = std::fs::metadata(&mix_wav).map_err(|e| e.to_string())?;
            if mix_meta_after.len() != mix_meta_before.len()
                || mix_meta_after.modified().ok() != mix_meta_before.modified().ok()
            {
                return Err("原始混合音频在分离过程中发生变化，已中止写入".to_string());
            }

            let bg_rel = format!("{}/{}/background.wav", SEPARATIONS_DIR_REL, sep_id);
            let voice_rel = format!("{}/{}/original_voice.wav", SEPARATIONS_DIR_REL, sep_id);
            for rel in [&bg_rel, &voice_rel] {
                let fp = dir_w.join(rel);
                let sz = std::fs::metadata(&fp).map(|m| m.len()).unwrap_or(0);
                if !fp.is_file() || sz < 1024 {
                    return Err(format!("分离产物缺失或为空：{}", rel));
                }
            }

            // 4) 重新读取最新 project.json（避免覆盖分离期间用户编辑的字幕/UI 状态），写入新版本
            let mut project = read_project_in(&dir_w)?;
            let stems_prev = stem_files_exist(&dir_w, &project);
            let mut history = project.separation.history.clone();
            if let Some(prev_entry) = current_as_history_entry(&project) {
                if !history.iter().any(|h| h.sep_id == prev_entry.sep_id) {
                    history.push(prev_entry);
                }
            }
            history.retain(|h| h.sep_id != sep_id);
            while history.len() > 20 {
                history.remove(0); // 仅移除元数据引用，旧文件保留在磁盘上
            }

            let now = logging::now_iso();
            apply_audio_info_to_project(&mut project, mix_info);
            project.separation.status = "done".to_string();
            project.separation.engine = Some("bandit-v2".to_string());
            project.separation.model = Some(parsed.model.clone());
            project.separation.provider = Some(parsed.provider_used.clone());
            project.separation.hop_sec = Some(if parsed.hop_sec > 0.0 { parsed.hop_sec } else { hop_sec });
            project.separation.chunk_sec = Some(if parsed.chunk_sec > 0.0 { parsed.chunk_sec } else { 8.0 });
            project.separation.range_start_sec = Some(parsed.range_start_sec);
            project.separation.range_end_sec = Some(parsed.range_end_sec);
            project.separation.clip_id = target_clip_id_w;
            project.separation.elapsed_sec = Some(parsed.total_elapsed_sec);
            project.separation.completed_at = Some(now.clone());
            project.separation.error_message = None;
            project.separation.background = Some(StemInfo {
                rel_path: bg_rel.clone(),
                sample_rate: Some(48000),
                channels: Some(2),
                duration_sec: Some(parsed.range_duration_sec),
            });
            project.separation.voice = Some(StemInfo {
                rel_path: voice_rel.clone(),
                sample_rate: Some(48000),
                channels: Some(1),
                duration_sec: Some(parsed.range_duration_sec),
            });
            project.separation.history = history;
            project.tracks = build_separated_tracks(&project.tracks, &bg_rel, &voice_rel);
            crate::clips::sync_clip_tracks(&mut project);

            let sel_valid = project
                .ui
                .selected_track_id
                .as_ref()
                .map(|id| project.tracks.iter().any(|t| &t.track_id == id))
                .unwrap_or(false);
            if !sel_valid {
                project.ui.selected_track_id = project.tracks.get(1).map(|t| t.track_id.clone());
            }

            project.ai_state.separation_task.status = "done".to_string();
            project.ai_state.separation_task.model = Some(parsed.model.clone());
            project.ai_state.separation_task.error_message = None;
            project.ai_state.separation_task.updated_at = Some(now.clone());
            project.updated_at = now;

            // 原子提交保护：若分离完成前用户已点击取消，则不写入本次分离结果、不覆盖 project.json
            let app_commit = app_w.clone();
            let committed = {
                let st = app_w.state::<AppState>();
                st.tasks.commit_if_not_cancelled(&app_w, &task_id_w, || {
                    store::mutate_project_file(&dir_w.join("project.json"), |cur| {
                        cur.source.audio = project.source.audio.clone();
                        cur.separation = project.separation.clone();
                        // 全局分离轨（background / originalVoice / mixed）取新分离结果；录音轨由 cur.clips 重建，绝不覆盖并发片段编辑
                        cur.tracks.retain(|t| t.kind == "recording");
                        let mut non_rec: Vec<Track> = project.tracks.iter().filter(|t| t.kind != "recording").cloned().collect();
                        non_rec.append(&mut cur.tracks);
                        cur.tracks = non_rec;
                        crate::clips::reconcile_clip_domain_in(cur);
                        cur.ai_state.separation_task = project.ai_state.separation_task.clone();
                        Ok(())
                    })?;
                    Ok(())
                })?
            };
            let _ = app_commit;
            if !committed {
                return Err("CANCELLED: 分离完成前取消已生效，未发布分离结果（原始混合与旧版本保留）".to_string());
            }
            // 返回合并后的最新项目，避免丢失并发编辑
            let project = read_project_in(&dir_w)?;

            logging::info(&format!(
                "separate 完成 project={} sep_id={} range={:.2}-{:.2}s provider={} model={} elapsed={:.2}s previousKept={} stems={} voice={}",
                pid_w,
                sep_id,
                parsed.range_start_sec,
                parsed.range_end_sec,
                parsed.provider_used,
                parsed.engine,
                parsed.total_elapsed_sec,
                stems_prev,
                bg_rel,
                voice_rel
            ));

            Ok(project)
        })
        .await
        .map_err(|e| format!("分离任务线程异常：{}", e))?
    }
    .await;

    match work_result {
        Ok(p) => Ok(p),
        Err(e) => {
            if e.starts_with("CANCELLED:") || state.tasks.get(&task_id).map(|a| a.lock().map(|g| g.status == crate::tasks::TaskStatus::Cancelling).unwrap_or(false)).unwrap_or(false) {
                let msg = e.strip_prefix("CANCELLED:").unwrap_or(&e).trim().to_string();
                state.tasks.confirm_cancelled(&app, &task_id, Some(msg.clone()), None);
                let _ = persist_task_failure(&dir, &project_id, true, &msg);
                return Err(format!("CANCELLED: {}", msg));
            }
            state.tasks.mark_failed(&app, &task_id, "separation_failed", &e, None);
            if e.starts_with("SEPARATION_MODEL_MISSING:") {
                let msg = e.replace("SEPARATION_MODEL_MISSING:", "").trim().to_string();
                let _ = persist_task_failure(&dir, &project_id, false, &msg);
                // 模型缺失不算已有分离损坏；若原本 done，persist_task_failure 已保留 done
                return Err(msg);
            }
            let _ = persist_task_failure(&dir, &project_id, false, &e);
            Err(e)
        }
    }
}

// ---------------------------------------------------------------------------
// 模型管理命令
// ---------------------------------------------------------------------------

#[tauri::command]
pub fn separation_model_status(
    app: AppHandle,
    state: State<AppState>,
) -> Result<Value, String> {
    state.sidecar.call(
        &app,
        "separation_model_status",
        json!({}),
        Duration::from_secs(30),
    )
}

#[tauri::command]
pub async fn download_separation_model(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Value, String> {
    let _guard = state.sidecar.acquire_kind_busy(crate::sidecar::BusyKind::Separation, app.clone())?;
    let app_w = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let sidecar = &app_w.state::<AppState>().sidecar;
        match sidecar.call(&app_w, "ensure_separation_model", json!({}), Duration::from_secs(1800)) {
            Ok(v) => {
                logging::info("分离模型下载完成或已就绪");
                Ok(v)
            }
            Err(e) => {
                if e.contains("cancelled") {
                    Err("CANCELLED: 分离模型下载已取消".to_string())
                } else {
                    Err(e)
                }
            }
        }
    })
    .await
    .map_err(|e| format!("下载任务异常：{}", e))?
}

#[tauri::command]
pub async fn import_separation_model(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Option<Value>, String> {
    let (tx, mut rx) = tauri::async_runtime::channel::<Option<String>>(1);
    app.dialog()
        .file()
        .add_filter("ONNX 模型", &["onnx"])
        .pick_file(move |path| {
            let value = path
                .and_then(|p| p.into_path().ok())
                .map(|pb| pb.to_string_lossy().to_string());
            let _ = tx.try_send(value);
        });

    let picked = rx.recv().await.flatten();
    let src_path = match picked {
        Some(p) => p,
        None => return Ok(None),
    };

    let _guard = state.sidecar.acquire_kind_busy(crate::sidecar::BusyKind::Separation, app.clone())?;
    let app_w = app.clone();
    let res = tauri::async_runtime::spawn_blocking(move || {
        let sidecar = &app_w.state::<AppState>().sidecar;
        sidecar.call(
            &app_w,
            "import_separation_model",
            json!({ "srcPath": src_path }),
            Duration::from_secs(120),
        )
    })
    .await
    .map_err(|e| format!("导入任务异常：{}", e))??;
    logging::info("本地分离模型导入成功");
    Ok(Some(res))
}

// ---------------------------------------------------------------------------
// 试听、波形与轨道参数命令
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SeparationAudioSources {
    pub mixed: Option<String>,
    pub background: Option<String>,
    pub voice: Option<String>,
    pub range_start_sec: f64,
    pub range_end_sec: f64,
    pub engine: Option<String>,
    pub provider: Option<String>,
}

fn safe_existing_abs(dir: &Path, rel: &str) -> Option<String> {
    if rel.contains("..") || Path::new(rel).is_absolute() {
        return None;
    }
    let p = dir.join(rel);
    if p.is_file() {
        Some(p.to_string_lossy().to_string())
    } else {
        None
    }
}

#[tauri::command]
pub fn resolve_separation_audio(
    state: State<AppState>,
    project_id: String,
) -> Result<SeparationAudioSources, String> {
    let dir = project_dir_for(&state, &project_id)?;
    let project = read_project_in(&dir)?;
    let mixed_rel = project
        .source
        .audio
        .as_ref()
        .map(|a| a.rel_path.clone())
        .unwrap_or_else(|| ORIGINAL_MIX_REL.to_string());

    Ok(SeparationAudioSources {
        mixed: safe_existing_abs(&dir, &mixed_rel),
        background: project
            .separation
            .background
            .as_ref()
            .and_then(|s| safe_existing_abs(&dir, &s.rel_path)),
        voice: project
            .separation
            .voice
            .as_ref()
            .and_then(|s| safe_existing_abs(&dir, &s.rel_path)),
        range_start_sec: project.separation.range_start_sec.unwrap_or(0.0),
        range_end_sec: project.separation.range_end_sec.unwrap_or(0.0),
        engine: project.separation.engine.clone(),
        provider: project.separation.provider.clone(),
    })
}

#[tauri::command]
pub async fn get_waveform_peaks(
    state: State<'_, AppState>,
    project_id: String,
    kind: String,
    buckets: Option<usize>,
    rel_path: Option<String>,
) -> Result<WaveformData, String> {
    // kind 白名单映射，recording 仅允许引用项目内已存在的录音文件路径
    if !matches!(kind.as_str(), "mixed" | "background" | "voice" | "recording") {
        return Err(format!("不支持的波形类型：{}", kind));
    }
    let dir = project_dir_for(&state, &project_id)?;
    let project = read_project_in(&dir)?;
    let rel_path = match kind.as_str() {
        "mixed" => project
            .source
            .audio
            .as_ref()
            .map(|a| a.rel_path.clone())
            .unwrap_or_else(|| ORIGINAL_MIX_REL.to_string()),
        "background" => {
            if project.separation.status != "done" {
                return Err("当前无有效分离产物（分离未就绪或已清理）".to_string());
            }
            project
                .separation
                .background
                .as_ref()
                .map(|s| s.rel_path.clone())
                .ok_or_else(|| "尚未生成背景声音频".to_string())?
        }
        "voice" => {
            if project.separation.status != "done" {
                return Err("当前无有效分离产物（分离未就绪或已清理）".to_string());
            }
            project
                .separation
                .voice
                .as_ref()
                .map(|s| s.rel_path.clone())
                .ok_or_else(|| "尚未生成原始人声音频".to_string())?
        }
        _ => {
            let rel = rel_path.ok_or_else(|| "录音波形缺少 relPath 参数".to_string())?;
            if !crate::clips::is_safe_rel_path(&rel) || !rel.starts_with("recordings/") {
                return Err("录音波形路径不合法".to_string());
            }
            if safe_existing_abs(&dir, &rel).is_none() {
                return Err(format!("录音文件不存在：{}", rel));
            }
            rel
        }
    };
    let b = buckets.unwrap_or(2000);
    tauri::async_runtime::spawn_blocking(move || {
        waveform::peaks_for_file(&dir, &rel_path, &kind, b)
    })
    .await
    .map_err(|e| format!("波形计算线程异常：{}", e))?
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TrackGainUpdate {
    pub track_id: String,
    pub gain_db: f64,
}

#[tauri::command]
pub fn update_track_gains(
    state: State<AppState>,
    project_id: String,
    gains: Vec<TrackGainUpdate>,
) -> Result<ProjectData, String> {
    for g in &gains {
        if !g.gain_db.is_finite() || g.gain_db < -60.0 || g.gain_db > 12.0 {
            return Err(format!("增益超出允许范围（-60~+12 dB）：{}", g.gain_db));
        }
    }
    let dir = project_dir_for(&state, &project_id)?;
    let file = dir.join("project.json");
    store::mutate_project_file(&file, |project| {
        for g in &gains {
            for t in project.tracks.iter_mut() {
                if t.track_id == g.track_id {
                    t.gain_db = (g.gain_db * 100.0).round() / 100.0;
                }
            }
        }
        // 背景轨道锁定标记服务端强制保持 true
        for t in project.tracks.iter_mut() {
            if t.kind == "background" {
                t.locked = true;
            }
        }
        Ok(())
    })
}

#[tauri::command]
pub fn select_separation_version(
    state: State<AppState>,
    project_id: String,
    sep_id: String,
) -> Result<ProjectData, String> {
    if sep_id.contains("..") || sep_id.contains('/') || sep_id.contains('\\') {
        return Err("版本 ID 非法".to_string());
    }
    let dir = project_dir_for(&state, &project_id)?;
    let file = dir.join("project.json");
    let mut project = read_project_in(&dir)?;

    // 切换版本前先清理历史遗留孤儿分离引用，杜绝选中已删除片段残留的分离版本而重现旧波形
    let orphan_rep = crate::clips::reconcile_orphan_separation_in(Some(&dir), &mut project);
    if orphan_rep.removed_history > 0 || orphan_rep.active_cleared || orphan_rep.active_switched_to.is_some() {
        store::write_json_atomic(&file, &project)?;
        logging::info(&format!(
            "select_separation_version 前置清理孤儿分离 project={} removedHistory={} activeCleared={}",
            project_id, orphan_rep.removed_history, orphan_rep.active_cleared
        ));
    }

    let cur_sep_id = project
        .separation
        .background
        .as_ref()
        .and_then(|b| sep_id_from_rel(&b.rel_path));
    if cur_sep_id.as_deref() == Some(sep_id.as_str()) {
        return Ok(project);
    }

    let idx = project
        .separation
        .history
        .iter()
        .position(|h| h.sep_id == sep_id)
        .ok_or_else(|| format!("找不到分离历史版本：{}", sep_id))?;
    let target = project.separation.history[idx].clone();

    if safe_existing_abs(&dir, &target.background.rel_path).is_none()
        || safe_existing_abs(&dir, &target.voice.rel_path).is_none()
    {
        return Err("所选历史版本的音频文件已不在磁盘上，无法切换".to_string());
    }

    let mut history = project.separation.history.clone();
    history.remove(idx);
    if let Some(cur) = current_as_history_entry(&project) {
        if !history.iter().any(|h| h.sep_id == cur.sep_id) {
            history.push(cur);
        }
    }

    project.separation.status = "done".to_string();
    project.separation.engine = target.engine.clone();
    project.separation.model = target.model.clone();
    project.separation.provider = target.provider.clone();
    project.separation.hop_sec = target.hop_sec;
    project.separation.range_start_sec = Some(target.start_sec);
    project.separation.range_end_sec = Some(target.end_sec);
    project.separation.clip_id = target.clip_id.clone();
    project.separation.completed_at = target.completed_at.clone();
    project.separation.elapsed_sec = target.elapsed_sec;
    project.separation.background = Some(target.background.clone());
    project.separation.voice = Some(target.voice.clone());
    project.separation.history = history;
    project.tracks = build_separated_tracks(
        &project.tracks,
        &target.background.rel_path,
        &target.voice.rel_path,
    );
    crate::clips::sync_clip_tracks(&mut project);
    project.ai_state.separation_task.status = "done".to_string();
    project.updated_at = logging::now_iso();

    store::write_json_atomic(&file, &project)?;
    logging::info(&format!("separation 切换版本 project={} sep_id={}", project_id, sep_id));
    Ok(project)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn track(kind: &str, gain: f64, locked: bool) -> Track {
        Track {
            track_id: format!("trk_{}", kind),
            kind: kind.to_string(),
            rel_path: None,
            clip_id: None,
            recording_id: None,
            gain_db: gain,
            locked,
            label: None,
            deleted_at: None,
        }
    }

    #[test]
    fn range_validation_rules() {
        assert_eq!(normalize_range(None, None, 100.0, 1000.0).unwrap(), (100.0, 130.0));
        assert_eq!(normalize_range(None, None, 995.0, 1000.0).unwrap(), (995.0, 1000.0));
        assert!(normalize_range(Some(50.0), Some(50.0), 0.0, 100.0).is_err());
        assert!(normalize_range(Some(50.0), Some(50.5), 0.0, 100.0).is_err());
        assert!(normalize_range(Some(95.0), Some(120.0), 0.0, 100.0).is_ok());
        assert_eq!(normalize_range(Some(-5.0), Some(10.0), 0.0, 100.0).unwrap().0, 0.0);
    }

    #[test]
    fn separated_tracks_lock_background_and_preserve_gain() {
        let existing = vec![track("mixed", 0.0, false)];
        let tracks = build_separated_tracks(&existing, "audio/separations/s1/background.wav", "audio/separations/s1/original_voice.wav");
        assert_eq!(tracks.len(), 2);
        assert_eq!(tracks[0].kind, "background");
        assert!(tracks[0].locked);
        assert_eq!(tracks[1].kind, "originalVoice");
        assert!(!tracks[1].locked);
        assert!(tracks.iter().all(|t| t.kind != "mixed"));

        let mut modified = tracks.clone();
        modified[0].locked = false;
        modified[0].gain_db = -6.0;
        let again = build_separated_tracks(&modified, "audio/separations/s2/background.wav", "audio/separations/s2/original_voice.wav");
        assert!(again[0].locked, "重新分离也不得解除背景轨道锁定");
        assert_eq!(again[0].gain_db, -6.0, "重新分离应保留用户调整过的增益");
    }

    #[test]
    fn recover_stale_running_restores_done_or_none() {
        let mut p = ProjectData {
            format: "english-shadow-project".to_string(),
            schema_version: 1,
            project_id: "prj_test123".to_string(),
            display_name: "t".to_string(),
            created_at: "2026-01-01T00:00:00Z".to_string(),
            updated_at: "2026-01-01T00:00:00Z".to_string(),
            source: crate::model::Source {
                video: crate::model::VideoInfo {
                    rel_path: "source/a.mp4".to_string(),
                    duration_sec: 10.0,
                    ..Default::default()
                },
                audio: None,
            },
            subtitles: None,
            separation: crate::model::Separation::default(),
            clips: vec![],
            deleted_clips: vec![],
            tracks: vec![],
            ui: crate::model::UiState::default(),
            ai_state: crate::model::AiState::default(),
            subtitle_tracks: Vec::new(),
            active_subtitle_track_id: None,
            secondary_subtitle_track_id: None,
        };
        p.separation.status = "running".to_string();
        p.ai_state.separation_task.status = "running".to_string();
        assert!(recover_stale_running(&mut p, false));
        assert_eq!(p.separation.status, "none");
        assert_eq!(p.ai_state.separation_task.status, "failed");

        p.separation.status = "running".to_string();
        assert!(recover_stale_running(&mut p, true));
        assert_eq!(p.separation.status, "done", "已有旧产物时崩溃中断应回到 done 而非丢失可用状态");
        assert!(!recover_stale_running(&mut p, true), "重复调用应为幂等 no-op");
    }

    #[test]
    fn sep_id_extraction_is_safe() {
        assert_eq!(sep_id_from_rel("audio/separations/sep_abc123/background.wav"), Some("sep_abc123".to_string()));
    }
}
