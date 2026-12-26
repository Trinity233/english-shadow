//! 阶段 7：视频导出（背景声 + 选定人声混合、每片段录音替换、字幕可选烧录、真实进度/ETA、取消与非覆盖）。
//! 本模块由并行代理 Export 实现；以下命令签名与导出辅助签名已由主线程锁定。

use std::collections::{HashMap, VecDeque};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State};

use crate::model::{Clip, ProjectData};
use crate::{logging, media, store, AppState, CmdResult};

// ---------------------------------------------------------------------------
// 纯逻辑：区间切分、滤镜图与路径转义（便于单测）
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq)]
pub(crate) enum SegSource {
    /// 未分离区间：原始混合声
    Mixed,
    /// 已分离区间且未替换录音：背景声 + 原始人声 stem
    OriginalVoice,
    /// 已分离区间、未替换且原始人声轨被移除：仅背景声
    BackgroundOnly,
    /// 已分离区间且替换录音：背景声 + 指定录音（绝不包含原人声）
    Recording(String),
}

#[derive(Clone, Debug)]
pub(crate) struct ReplacementSpec {
    #[allow(dead_code)]
    pub clip_id: String,
    pub start_sec: f64,
    pub end_sec: f64,
    pub rec_id: String,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct AudioSegSpec {
    pub start: f64,
    pub end: f64,
    pub source: SegSource,
}

impl AudioSegSpec {
    #[allow(dead_code)]
    pub fn duration(&self) -> f64 {
        (self.end - self.start).max(0.0)
    }
}

#[derive(Clone, Debug)]
struct RecMixParams {
    clip_start: f64,
    delay_ms: i32,
    gain_db: f64,
}

/// 根据视频总时长、分离区间与带录音替换的片段构建互不重叠的时间轴分段。
/// 所有替换片段裁剪到分离覆盖区间；输出严格拼接满 [0, dur]。
pub(crate) fn build_audio_segments(
    dur: f64,
    sep_range: Option<(f64, f64)>,
    replacements: &[ReplacementSpec],
    voice_track_active: bool,
) -> Vec<AudioSegSpec> {
    let dur = if dur.is_finite() { dur.max(0.0) } else { 0.0 };
    if dur <= 1e-6 {
        return Vec::new();
    }
    let sep_clamped = sep_range
        .filter(|(s, e)| s.is_finite() && e.is_finite() && e > s)
        .and_then(|(s, e)| {
            let cs = s.max(0.0).min(dur);
            let ce = e.max(0.0).min(dur);
            if ce - cs >= 0.02 {
                Some((cs, ce))
            } else {
                None
            }
        });

    let mut effective_reps: Vec<(f64, f64, &ReplacementSpec)> = Vec::new();
    if let Some((cs, ce)) = sep_clamped {
        for rep in replacements {
            if rep.rec_id.trim().is_empty() || rep.end_sec <= rep.start_sec {
                continue;
            }
            let rs = rep.start_sec.max(cs).min(ce);
            let re = rep.end_sec.min(ce).max(cs);
            if re - rs >= 0.02 {
                effective_reps.push((rs, re, rep));
            }
        }
    }

    let mut bounds = vec![0.0, dur];
    if let Some((cs, ce)) = sep_clamped {
        bounds.push(cs);
        bounds.push(ce);
    }
    for (rs, re, _) in &effective_reps {
        bounds.push(*rs);
        bounds.push(*re);
    }
    bounds.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));

    let mut clean: Vec<f64> = Vec::with_capacity(bounds.len());
    for b in bounds {
        let b = b.max(0.0).min(dur);
        if clean.last().map(|last: &f64| (b - *last).abs() > 1e-6).unwrap_or(true) {
            clean.push(b);
        }
    }
    if clean.is_empty() {
        clean.push(0.0);
    }
    if (dur - *clean.last().unwrap()).abs() > 0.0 {
        *clean.last_mut().unwrap() = dur;
    }

    let mut raw: Vec<(f64, f64)> = Vec::new();
    for i in 0..clean.len().saturating_sub(1) {
        let s = clean[i];
        let e = clean[i + 1];
        if e - s > 1e-7 {
            raw.push((s, e));
        }
    }
    if raw.is_empty() {
        raw.push((0.0, dur));
    }

    // 合并 <0.02s 碎段，保持区间连续且总长度严格等于 dur。
    let mut merged: Vec<(f64, f64)> = Vec::new();
    for (s, e) in raw {
        if e - s < 0.02 {
            if let Some(last) = merged.last_mut() {
                last.1 = e;
            } else {
                merged.push((s, e));
            }
        } else if let Some(last) = merged.last_mut() {
            if last.1 - last.0 < 0.02 {
                last.1 = e;
            } else {
                merged.push((s, e));
            }
        } else {
            merged.push((s, e));
        }
    }
    if let Some(first) = merged.first_mut() {
        first.0 = 0.0;
    }
    if let Some(last) = merged.last_mut() {
        last.1 = dur;
    }

    merged
        .into_iter()
        .map(|(s, e)| {
            let mid = (s + e) * 0.5;
            let source = match sep_clamped {
                Some((cs, ce)) if mid >= cs && mid < ce => {
                    if let Some((_, _, rep)) = effective_reps
                        .iter()
                        .find(|(rs, re, _)| mid >= *rs && mid < *re)
                    {
                        SegSource::Recording(rep.rec_id.clone())
                    } else if voice_track_active {
                        SegSource::OriginalVoice
                    } else {
                        SegSource::BackgroundOnly
                    }
                }
                _ => SegSource::Mixed,
            };
            AudioSegSpec { start: s, end: e, source }
        })
        .collect()
}

fn db_to_linear(db: f64) -> f64 {
    if db.is_finite() {
        10f64.powf(db / 20.0).clamp(0.0, 1000.0)
    } else {
        1.0
    }
}

fn format_labeled_chain(label: &str, chain: &str) -> String {
    format!("{}[{}]", chain, label)
}

fn audio_branch_chain(input_idx: usize, start: f64, end: f64, duration: f64, gain: f64) -> String {
    // 注意 format 占位顺序：volume 对应 gain，末尾 atrim=duration 对应 duration（绝不能颠倒）。
    format!(
        "[{}:a]atrim=start={:.6}:end={:.6},asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={:.6},apad,atrim=duration={:.6}",
        input_idx,
        start.max(0.0),
        end.max(start),
        gain.max(0.0),
        duration.max(0.0)
    )
}

/// 构建完整音频 filter_complex：统一 48kHz 立体声 fltp，每段 apad + atrim 精确补齐到 L，
/// 再用 concat 首尾相接，保证音画总时长与区间对齐、且原声与录音绝不叠加。
fn build_audio_filter_graph(
    segs: &[AudioSegSpec],
    sep_start: f64,
    mixed_input_idx: usize,
    bg_input_idx: Option<usize>,
    voice_input_idx: Option<usize>,
    rec_inputs: &HashMap<String, usize>,
    rec_mix: &HashMap<String, RecMixParams>,
    bg_gain: f64,
    voice_gain: f64,
) -> String {
    let mut parts: Vec<String> = Vec::new();
    for (i, seg) in segs.iter().enumerate() {
        let a = seg.start;
        let b = seg.end;
        let l = (b - a).max(0.0);
        match &seg.source {
            SegSource::Mixed => {
                // atrim 0..a/b 前先 trim 到 a..b 再归零；注意 Mixed 在绝对时间轴的 a 处截取。
                let chain = audio_branch_chain(mixed_input_idx, a, b, l, 1.0);
                parts.push(format_labeled_chain(&format!("seg_{}", i), &chain));
            }
            _ => {
                let bg_local = (a - sep_start).max(0.0);
                let bg_chain = audio_branch_chain(
                    bg_input_idx.unwrap_or(1),
                    bg_local,
                    bg_local + l,
                    l,
                    bg_gain,
                );
                match &seg.source {
                    SegSource::BackgroundOnly => {
                        parts.push(format_labeled_chain(&format!("seg_{}", i), &bg_chain));
                    }
                    SegSource::OriginalVoice => {
                        let v_chain = audio_branch_chain(
                            voice_input_idx.unwrap_or(2),
                            bg_local,
                            bg_local + l,
                            l,
                            voice_gain,
                        );
                        parts.push(format_labeled_chain(&format!("bg_{}", i), &bg_chain));
                        parts.push(format_labeled_chain(&format!("v_{}", i), &v_chain));
                        // 本工具链 FFmpeg 4.1 不支持 amix normalize=0（其默认按权重和归一化），
                        // 用 weights='1 1' + 后置 volume=2.0 等价实现不折半的真实相加（新旧 FFmpeg 均兼容）。
                        parts.push(format!(
                            "[bg_{i}][v_{i}]amix=inputs=2:duration=longest:dropout_transition=0:weights='1 1',volume=2.0,atrim=duration={l:.6},asetpts=PTS-STARTPTS[seg_{i}]"
                        ));
                    }
                    SegSource::Recording(rec_id) => {
                        let rec_idx = *rec_inputs.get(rec_id).unwrap_or(&0);
                        let params = rec_mix.get(rec_id);
                        let clip_start = params.map(|p| p.clip_start).unwrap_or(a);
                        let delay_ms = params.map(|p| p.delay_ms).unwrap_or(0);
                        let rec_gain = params.map(|p| db_to_linear(p.gain_db)).unwrap_or(1.0);
                        let rec_offset = ((a - clip_start) + (delay_ms as f64) / 1000.0).max(0.0);
                        let rec_chain = audio_branch_chain(
                            rec_idx,
                            rec_offset,
                            rec_offset + l,
                            l,
                            rec_gain,
                        );
                        parts.push(format_labeled_chain(&format!("bg_{}", i), &bg_chain));
                        parts.push(format_labeled_chain(&format!("rec_{}", i), &rec_chain));
                        parts.push(format!(
                            "[bg_{i}][rec_{i}]amix=inputs=2:duration=longest:dropout_transition=0:weights='1 1',volume=2.0,atrim=duration={l:.6},asetpts=PTS-STARTPTS[seg_{i}]"
                        ));
                    }
                    SegSource::Mixed => unreachable!(),
                }
            }
        }
    }

    if segs.is_empty() {
        parts.push(format!(
            "[{}:a]atrim=start=0:end={:.6},asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=duration={:.6}[audio_out]",
            mixed_input_idx, 0.0, 0.0
        ));
    } else if segs.len() == 1 {
        parts.push("[seg_0]anull[audio_out]".to_string());
    } else {
        let labels: String = (0..segs.len()).map(|i| format!("[seg_{}]", i)).collect();
        parts.push(format!(
            "{}concat=n={}:v=0:a=1[audio_out]",
            labels,
            segs.len()
        ));
    }
    parts.join(";")
}

/// Windows 绝对路径转义为 FFmpeg subtitles=filename='...' 可用的字符串。
/// 实测本机 FFmpeg：反斜杠转正斜杠后，盘符冒号需单反斜杠转义为 `C\:/...`（传 Command 参数不经 shell）。
fn escape_subtitles_filter_path(raw: &str) -> String {
    raw.replace('\\', "/")
        .replace(':', "\\:")
        .replace('\'', "\\'")
}

fn candidate_export_name(stamp: &str, attempt: u32) -> String {
    if attempt <= 1 {
        format!("export_{}.mp4", stamp)
    } else {
        format!("export_{}-{}.mp4", stamp, attempt)
    }
}

fn normalize_path_text(p: &Path) -> String {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")).join(p)
    };
    abs.to_string_lossy().replace('/', "\\").to_lowercase()
}

fn paths_refer_to_same_file(a: &Path, b: &Path) -> bool {
    match (fs::canonicalize(a), fs::canonicalize(b)) {
        (Ok(ca), Ok(cb)) => ca == cb,
        _ => normalize_path_text(a) == normalize_path_text(b),
    }
}

fn pick_unique_export_path(output_dir: &Path, stamp: &str, source_video: &Path) -> PathBuf {
    for attempt in 1..10_000u32 {
        let candidate = output_dir.join(candidate_export_name(stamp, attempt));
        let part = part_path_for(&candidate);
        if !candidate.exists() && !part.exists() && !paths_refer_to_same_file(&candidate, source_video) {
            return candidate;
        }
    }
    output_dir.join(format!("export_{}_{}.mp4", stamp, uuidish_nanos()))
}

fn sanitize_name_stem(raw: &str) -> String {
    let cleaned: String = raw
        .chars()
        .filter(|c| !matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') && !c.is_control())
        .collect();
    let trimmed = cleaned.trim().trim_end_matches('.').trim();
    if trimmed.is_empty() {
        "Video".to_string()
    } else {
        trimmed.chars().take(80).collect()
    }
}

/// 为片段导出挑选唯一文件名 `<stem>.mp4`（如 `Video_004_Clip_001.mp4`），绝不未经确认覆盖已有视频或配套字幕。
fn pick_unique_named_mp4(
    output_dir: &Path,
    stem: &str,
    source_video: &Path,
    reserve_sidecar_subs: bool,
) -> PathBuf {
    for attempt in 0..10_000u32 {
        let name = if attempt == 0 {
            format!("{}.mp4", stem)
        } else {
            format!("{}_{}.mp4", stem, attempt)
        };
        let candidate = output_dir.join(&name);
        let part = part_path_for(&candidate);
        let srt = candidate.with_extension("srt");
        let vtt = candidate.with_extension("vtt");
        let subs_free = !reserve_sidecar_subs || (!srt.exists() && !vtt.exists());
        if !candidate.exists()
            && !part.exists()
            && subs_free
            && !paths_refer_to_same_file(&candidate, source_video)
        {
            return candidate;
        }
    }
    output_dir.join(format!("{}_{}.mp4", stem, uuidish_nanos()))
}

/// 截取与片段区间 [start_sec, end_sec] 相交的字幕，时间戳重新以 00:00 起算并裁剪到片段边界。
pub(crate) fn build_clipped_subtitle_doc(
    doc: &crate::subtitle::SubtitleDoc,
    start_sec: f64,
    end_sec: f64,
) -> crate::subtitle::SubtitleDoc {
    let span = (end_sec - start_sec).max(0.0);
    let mut out_cues = Vec::new();
    for c in &doc.cues {
        let s = c.start_sec.max(start_sec);
        let e = c.end_sec.min(end_sec);
        if e - s <= 0.0005 {
            continue;
        }
        let mut nc = c.clone();
        nc.id = format!("cue_{:04}", out_cues.len() + 1);
        nc.start_sec = (s - start_sec).max(0.0);
        nc.end_sec = (e - start_sec).min(span).max(nc.start_sec);
        out_cues.push(nc);
    }
    crate::subtitle::SubtitleDoc {
        cues: out_cues,
        language: doc.language.clone(),
        engine: doc.engine.clone(),
        model: doc.model.clone(),
        generated_at: doc.generated_at.clone(),
        edited: false,
    }
}

fn part_path_for(final_path: &Path) -> PathBuf {
    let stem = final_path
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| "export".to_string());
    final_path.with_file_name(format!("{}.part.mp4", stem))
}

fn duration_matches(actual: f64, expected: f64) -> bool {
    if !actual.is_finite() || actual <= 0.0 || expected <= 0.0 {
        return false;
    }
    (actual - expected).abs() <= 2.5
        || (actual >= expected * 0.97 && actual <= expected + 3.0)
}

fn compute_eta_rust(processed: f64, dur: f64, elapsed: f64) -> Option<i64> {
    if dur <= 0.0 || processed <= 0.0 || elapsed < 0.5 || processed < dur * 0.02 {
        return None;
    }
    let speed = processed / elapsed;
    if speed <= 0.0 {
        return None;
    }
    Some(((dur - processed).max(0.0) / speed).round().max(0.0) as i64)
}

fn parse_out_time_hms(raw: &str) -> Option<f64> {
    let mut it = raw.trim().split(':');
    let h: f64 = it.next()?.parse().ok()?;
    let m: f64 = it.next()?.parse().ok()?;
    let s: f64 = it.next()?.parse().ok()?;
    if it.next().is_some() {
        return None;
    }
    Some(h * 3600.0 + m * 60.0 + s)
}

fn uuidish_nanos() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------
// 全局导出运行时
// ---------------------------------------------------------------------------

struct ExportRuntime {
    running: bool,
    task_id: String,
    cancel_flag: Arc<AtomicBool>,
    child: Option<Arc<Mutex<Child>>>,
    part_path: Option<PathBuf>,
    latest_status: Value,
}

fn default_idle_status() -> Value {
    json!({
        "status": "idle",
        "percent": 0.0,
        "processedSec": 0.0,
        "durationSec": 0.0,
        "etaSec": null,
        "outputPath": null,
        "message": ""
    })
}

fn runtime() -> &'static Mutex<ExportRuntime> {
    static RUNTIME: OnceLock<Mutex<ExportRuntime>> = OnceLock::new();
    RUNTIME.get_or_init(|| {
        Mutex::new(ExportRuntime {
            running: false,
            task_id: String::new(),
            cancel_flag: Arc::new(AtomicBool::new(false)),
            child: None,
            part_path: None,
            latest_status: default_idle_status(),
        })
    })
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn update_status_and_emit(app: &AppHandle, f: impl FnOnce(&mut Value)) -> Value {
    let snapshot = {
        let mut rt = lock(runtime());
        f(&mut rt.latest_status);
        rt.latest_status.clone()
    };
    if let Some(st) = app.try_state::<AppState>() {
        st.tasks.sync_export(app, &snapshot);
    }
    let _ = app.emit("export://progress", snapshot.clone());
    snapshot
}

fn new_command(exe: &Path) -> Command {
    let mut cmd = Command::new(exe);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd
}

// ---------------------------------------------------------------------------
// 项目上下文与预览
// ---------------------------------------------------------------------------

struct ProjectContext {
    dir: PathBuf,
    project: ProjectData,
    video_abs: PathBuf,
    default_dir: PathBuf,
    folder_name: String,
    separation_ready: bool,
    sep_range: Option<(f64, f64)>,
    bg_abs: Option<PathBuf>,
    voice_abs: Option<PathBuf>,
    srt_path: PathBuf,
    has_subtitles: bool,
}

fn load_project_context(state: &AppState, project_id: &str) -> Result<ProjectContext, String> {
    let paths = {
        let guard = lock(&state.paths);
        guard.clone()
    };
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = crate::project_dir(&paths, &entry);
    let project: ProjectData = store::read_json(&dir.join("project.json"))
        .ok_or_else(|| format!("项目文件缺失或损坏：{}", dir.join("project.json").display()))?;

    let video_abs = dir.join(&project.source.video.rel_path);
    let default_dir = dir.join("exports");
    let dur = project.source.video.duration_sec.max(0.0);

    let s0 = project.separation.range_start_sec.unwrap_or(0.0).max(0.0).min(dur);
    let s1 = project
        .separation
        .range_end_sec
        .unwrap_or(dur)
        .max(0.0)
        .min(dur);
    let bg_abs = project
        .separation
        .background
        .as_ref()
        .map(|s| dir.join(&s.rel_path))
        .filter(|p| p.is_file());
    let voice_abs = project
        .separation
        .voice
        .as_ref()
        .map(|s| dir.join(&s.rel_path))
        .filter(|p| p.is_file());
    let separation_ready = bg_abs.is_some() && voice_abs.is_some() && s1 > s0;

    let mut srt_path = dir.join("subtitles/subtitles.srt");
    if !srt_path.is_file() {
        if let Some(sub) = &project.subtitles {
            let alt = dir.join(&sub.srt);
            if alt.is_file() {
                srt_path = alt;
            }
        }
    }
    // 优先使用当前激活字幕轨道（含其整体时间偏移）判断是否存在可导出字幕
    let has_subtitles = crate::subtitle_tracks::load_active_export_doc(&dir, &project)
        .ok()
        .flatten()
        .map(|d| !d.cues.is_empty())
        .unwrap_or(false);

    Ok(ProjectContext {
        dir,
        project,
        video_abs,
        default_dir,
        folder_name: entry.folder_name.clone(),
        separation_ready,
        sep_range: if separation_ready { Some((s0, s1)) } else { None },
        bg_abs,
        voice_abs,
        srt_path,
        has_subtitles,
    })
}

fn sorted_clips(project: &ProjectData) -> Vec<&Clip> {
    let mut clips: Vec<&Clip> = project.clips.iter().collect();
    clips.sort_by(|a, b| {
        a.start_sec
            .partial_cmp(&b.start_sec)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.order.cmp(&b.order))
    });
    clips
}

fn recording_label(project: &ProjectData, recording_id: &str, fallback_idx: usize) -> String {
    project
        .tracks
        .iter()
        .find(|t| {
            t.kind == "recording"
                && t.recording_id.as_deref() == Some(recording_id)
                && t.deleted_at.is_none()
                && t.label.as_deref().map(|s| !s.trim().is_empty()).unwrap_or(false)
        })
        .and_then(|t| t.label.clone())
        .unwrap_or_else(|| format!("我的录音 {:02}", fallback_idx))
}

fn default_recording_id_for<'a>(clip: &Clip, recs: &[&'a crate::model::Recording]) -> Option<String> {
    if let Some(active) = &clip.active_recording_id {
        if recs.iter().any(|r| &r.recording_id == active) {
            return Some(active.clone());
        }
    }
    recs.last().map(|r| r.recording_id.clone())
}

fn track_gain(project: &ProjectData, kind: &str) -> f64 {
    project
        .tracks
        .iter()
        .find(|t| t.kind == kind && t.deleted_at.is_none())
        .map(|t| t.gain_db)
        .unwrap_or(0.0)
}

#[tauri::command]
pub fn get_export_preview(
    state: State<AppState>,
    project_id: String,
) -> CmdResult<Value> {
    let ctx = load_project_context(&state, &project_id)?;
    let p = &ctx.project;
    let video_name = ctx
        .video_abs
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .or_else(|| p.source.video.file_name.clone())
        .unwrap_or_else(|| "video.mp4".to_string());

    let now_stamp = chrono::Local::now().format("%Y%m%d_%H%M%S").to_string();
    let recommended = pick_unique_export_path(&ctx.default_dir, &now_stamp, &ctx.video_abs);
    let recommended_name = recommended
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| candidate_export_name(&now_stamp, 1));

    let clips_json: Vec<Value> = sorted_clips(p)
        .into_iter()
        .enumerate()
        .map(|(clip_idx, clip)| {
            let recs: Vec<&crate::model::Recording> =
                clip.recordings.iter().filter(|r| r.deleted_at.is_none()).collect();
            let def_id = default_recording_id_for(clip, &recs);
            let recordings_json: Vec<Value> = recs
                .iter()
                .enumerate()
                .map(|(idx, r)| {
                    json!({
                        "recordingId": r.recording_id,
                        "label": recording_label(p, &r.recording_id, idx + 1),
                        "durationSec": r.duration_sec,
                        "delayMs": r.delay_ms,
                        "createdAt": r.created_at,
                    })
                })
                .collect();
            json!({
                "clipId": clip.clip_id,
                "label": clip.label.clone().unwrap_or_else(|| format!("片段 {}", clip_idx + 1)),
                "startSec": clip.start_sec,
                "endSec": clip.end_sec,
                "hasRecording": !recs.is_empty(),
                "defaultRecordingId": def_id,
                "recordings": recordings_json,
            })
        })
        .collect();

    let (range_start, range_end) = ctx.sep_range.unwrap_or((
        p.separation.range_start_sec.unwrap_or(0.0).max(0.0),
        p.separation.range_end_sec.unwrap_or(p.source.video.duration_sec).max(0.0),
    ));

    Ok(json!({
        "projectId": p.project_id,
        "videoPath": ctx.video_abs.to_string_lossy().to_string(),
        "videoName": video_name,
        "durationSec": p.source.video.duration_sec,
        "width": p.source.video.width,
        "height": p.source.video.height,
        "fps": p.source.video.fps,
        "videoCodec": p.source.video.video_codec,
        "audioCodec": p.source.video.audio_codec,
        "defaultDir": ctx.default_dir.to_string_lossy().to_string(),
        "recommendedName": recommended_name,
        "separation": {
            "ready": ctx.separation_ready,
            "rangeStartSec": range_start,
            "rangeEndSec": range_end,
        },
        "clips": clips_json,
        "hasSubtitles": ctx.has_subtitles,
        "note": "已分离区间内的片段按所选录音替换原人声；未分离区间保持原始混合声；同一片段内原声与录音绝不叠加。",
    }))
}

// ---------------------------------------------------------------------------
// 启动导出（后台线程执行，立即返回任务状态）
// ---------------------------------------------------------------------------

fn sanitize_preset(raw: Option<&str>) -> &'static str {
    match raw.unwrap_or("veryfast") {
        "ultrafast" => "ultrafast",
        "superfast" => "superfast",
        "veryfast" => "veryfast",
        "faster" => "faster",
        "fast" => "fast",
        "medium" => "medium",
        "slow" => "slow",
        "slower" => "slower",
        "veryslow" => "veryslow",
        _ => "veryfast",
    }
}

#[tauri::command]
pub async fn start_video_export(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    options: Value,
) -> CmdResult<Value> {
    {
        let rt = lock(runtime());
        if rt.running {
            return Err("已有导出任务正在进行中，请等待完成或先取消当前导出".to_string());
        }
    }

    let ctx = load_project_context(&state, &project_id)?;
    if !ctx.video_abs.is_file() {
        return Err(format!("源视频不存在：{}", ctx.video_abs.display()));
    }
    if !ctx.video_abs.exists() {
        return Err("源视频文件缺失".to_string());
    }

    let export_mode = match options.get("exportMode").and_then(Value::as_str).unwrap_or("full") {
        "clip" => "clip",
        _ => "full",
    };
    let export_subtitle_file = options
        .get("exportSubtitleFile")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let burn_subtitles = options
        .get("burnSubtitles")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if burn_subtitles && !ctx.has_subtitles {
        return Err("当前项目没有字幕文件，无法烧录字幕".to_string());
    }

    let output_dir = options
        .get("outputDir")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| ctx.default_dir.clone());
    fs::create_dir_all(&output_dir)
        .map_err(|e| format!("无法创建输出目录 {}：{}", output_dir.display(), e))?;

    let stamp = chrono::Local::now().format("%Y%m%d_%H%M%S").to_string();
    // 片段模式默认命名 <项目文件夹>_Clip_<序号>.mp4；重名自动追加序号不覆盖
    let clip_target = if export_mode == "clip" {
        let req_id = options.get("clipId").and_then(Value::as_str).unwrap_or("");
        let idx = sorted_clips(&ctx.project)
            .iter()
            .position(|c| c.clip_id == req_id)
            .ok_or_else(|| format!("未找到要学习导出的学习片段：{}", req_id))?;
        let all_sorted = sorted_clips(&ctx.project);
        let clip_ref = all_sorted[idx];
        Some((clip_ref.clip_id.clone(), clip_ref.start_sec, clip_ref.end_sec, idx + 1))
    } else {
        None
    };
    let final_path = if let Some((_, _, _, ordinal)) = &clip_target {
        let stem = format!("{}_Clip_{:03}", sanitize_name_stem(&ctx.folder_name), ordinal);
        pick_unique_named_mp4(&output_dir, &stem, &ctx.video_abs, export_subtitle_file)
    } else {
        pick_unique_export_path(&output_dir, &stamp, &ctx.video_abs)
    };
    if paths_refer_to_same_file(&final_path, &ctx.video_abs) {
        return Err("输出文件不能与源视频相同".to_string());
    }
    let part_path = part_path_for(&final_path);
    if paths_refer_to_same_file(&part_path, &ctx.video_abs) {
        return Err("导出临时文件路径不能与源视频相同".to_string());
    }

    let crf = options
        .get("crf")
        .and_then(Value::as_i64)
        .unwrap_or(20)
        .clamp(16, 28);
    let preset = sanitize_preset(options.get("preset").and_then(Value::as_str));

    let mut clip_voice_map = options
        .get("clipVoiceMap")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    // 片段模式下支持显式 voiceKey：'original'（原始人声）或具体 recordingId；null 表示原始人声
    let mut selected_voice_desc = String::from("默认音轨规则");
    if let Some((cid, _, _, _)) = &clip_target {
        if options.get("voiceKey").is_some() {
            match options.get("voiceKey").and_then(Value::as_str) {
                Some("original") | None => {
                    clip_voice_map.insert(cid.clone(), Value::Null);
                    selected_voice_desc = "原始人声（不替换录音）".to_string();
                }
                Some(rid) if !rid.trim().is_empty() => {
                    clip_voice_map.insert(cid.clone(), json!(rid));
                    selected_voice_desc = format!("个人录音 {}", rid);
                }
                _ => {
                    clip_voice_map.insert(cid.clone(), Value::Null);
                    selected_voice_desc = "原始人声（不替换录音）".to_string();
                }
            }
        } else {
            selected_voice_desc = "默认录音映射".to_string();
        }
        // 片段模式只让目标片段参与录音替换，避免其它片段录音干扰区间外音轨构造
        clip_voice_map.retain(|k, _| k == cid);
    }

    // 计算每个片段选中的有效录音与替换参数
    let mut replacements: Vec<ReplacementSpec> = Vec::new();
    let mut rec_files: HashMap<String, PathBuf> = HashMap::new();
    let mut rec_mix: HashMap<String, RecMixParams> = HashMap::new();

    for clip in sorted_clips(&ctx.project) {
        let selected: Option<String> = if let Some(v) = clip_voice_map.get(&clip.clip_id) {
            v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(str::to_string)
        } else {
            let recs: Vec<_> = clip.recordings.iter().filter(|r| r.deleted_at.is_none()).collect();
            default_recording_id_for(clip, &recs)
        };
        let Some(rec_id) = selected else { continue };
        let Some(rec) = clip
            .recordings
            .iter()
            .find(|r| r.recording_id == rec_id && r.deleted_at.is_none())
        else {
            continue;
        };
        let rec_abs = ctx.dir.join(&rec.rel_path);
        if !rec_abs.is_file() {
            continue;
        }
        let gain_db = ctx
            .project
            .tracks
            .iter()
            .find(|t| {
                t.kind == "recording"
                    && t.recording_id.as_deref() == Some(rec.recording_id.as_str())
                    && t.deleted_at.is_none()
            })
            .map(|t| t.gain_db)
            .unwrap_or(0.0);
        rec_files.insert(rec_id.clone(), rec_abs);
        rec_mix.insert(
            rec_id.clone(),
            RecMixParams {
                clip_start: clip.start_sec,
                delay_ms: rec.delay_ms,
                gain_db,
            },
        );
        replacements.push(ReplacementSpec {
            clip_id: clip.clip_id.clone(),
            start_sec: clip.start_sec,
            end_sec: clip.end_sec,
            rec_id,
        });
    }

    let voice_track_active = {
        let has_ov = ctx.project.tracks.iter().any(|t| t.kind == "originalVoice");
        if has_ov {
            ctx.project
                .tracks
                .iter()
                .any(|t| t.kind == "originalVoice" && t.deleted_at.is_none())
        } else {
            true
        }
    };

    let video_dur = ctx.project.source.video.duration_sec.max(0.1);
    let (seg_start, seg_end, target_dur) = if let Some((_, s, e, _)) = &clip_target {
        let cs = s.max(0.0).min(video_dur);
        let ce = e.max(0.0).min(video_dur);
        if ce - cs < 0.05 {
            return Err(format!("学习片段时间区间无效（{:.3}s ~ {:.3}s）", s, e));
        }
        (cs, ce, ce - cs)
    } else {
        (0.0, video_dur, video_dur)
    };
    let all_segs = build_audio_segments(video_dur, ctx.sep_range, &replacements, voice_track_active);
    // 片段模式裁剪全片分段到 [seg_start, seg_end]：保持绝对时间坐标映射（stem 偏移、录音 clip_start/delay 均精确），
    // 且裁剪后的子段首尾相接、长度之和严格等于 target_dur
    let segs: Vec<AudioSegSpec> = if clip_target.is_some() {
        all_segs
            .iter()
            .filter_map(|sg| {
                let a = sg.start.max(seg_start);
                let b = sg.end.min(seg_end);
                if b - a > 1e-6 {
                    Some(AudioSegSpec {
                        start: a,
                        end: b,
                        source: sg.source.clone(),
                    })
                } else {
                    None
                }
            })
            .collect()
    } else {
        all_segs
    };

    // 组装 FFmpeg 输入列表
    let mut input_args: Vec<String> = Vec::new();
    input_args.push("-i".to_string());
    input_args.push(ctx.video_abs.to_string_lossy().to_string());

    let mut bg_idx = None;
    let mut voice_idx = None;
    let mut next_input = 1usize;
    if ctx.separation_ready {
        if let (Some(bg), Some(vo)) = (&ctx.bg_abs, &ctx.voice_abs) {
            input_args.push("-i".to_string());
            input_args.push(bg.to_string_lossy().to_string());
            bg_idx = Some(next_input);
            next_input += 1;

            input_args.push("-i".to_string());
            input_args.push(vo.to_string_lossy().to_string());
            voice_idx = Some(next_input);
            next_input += 1;
        }
    }

    // 原始混合音输入：优先用源视频音轨；若源视频无音轨则用提取的 original_mix.wav；否则 anullsrc。
    let mixed_input_idx = if ctx.project.source.video.audio_codec.is_some() {
        0usize
    } else {
        let mix_file = ctx
            .project
            .source
            .audio
            .as_ref()
            .map(|a| ctx.dir.join(&a.rel_path))
            .filter(|p| p.is_file());
        if let Some(mix_path) = mix_file {
            input_args.push("-i".to_string());
            input_args.push(mix_path.to_string_lossy().to_string());
            let idx = next_input;
            next_input += 1;
            idx
        } else {
            input_args.push("-f".to_string());
            input_args.push("lavfi".to_string());
            input_args.push("-t".to_string());
            input_args.push(format!("{:.6}", video_dur));
            input_args.push("-i".to_string());
            input_args.push("anullsrc=channel_layout=stereo:sample_rate=48000".to_string());
            let idx = next_input;
            next_input += 1;
            idx
        }
    };

    // 仅为实际被用到的替换录音添加输入
    let mut used_rec_ids: Vec<String> = Vec::new();
    for seg in &segs {
        if let SegSource::Recording(id) = &seg.source {
            if !used_rec_ids.contains(id) {
                used_rec_ids.push(id.clone());
            }
        }
    }
    let mut rec_inputs: HashMap<String, usize> = HashMap::new();
    for id in &used_rec_ids {
        if let Some(p) = rec_files.get(id) {
            input_args.push("-i".to_string());
            input_args.push(p.to_string_lossy().to_string());
            rec_inputs.insert(id.clone(), next_input);
            next_input += 1;
        }
    }

    let audio_graph = build_audio_filter_graph(
        &segs,
        ctx.sep_range.map(|s| s.0).unwrap_or(0.0),
        mixed_input_idx,
        bg_idx,
        voice_idx,
        &rec_inputs,
        &rec_mix,
        db_to_linear(track_gain(&ctx.project, "background")),
        db_to_linear(track_gain(&ctx.project, "originalVoice")),
    );

    let ffmpeg_exe = media::resolve_tool("ffmpeg")
        .ok_or_else(|| "未找到 ffmpeg.exe，请设置 ES_FFMPEG_DIR 或随应用分发 ffmpeg 目录".to_string())?;

    let task_id = format!("exp_{:x}", uuidish_nanos());
    let cache_dir = {
        let guard = lock(&state.paths);
        guard.cache_dir.clone()
    };
    let work_dir = cache_dir.join("export_work").join(&task_id);

    let mut video_filter_graph: Option<String> = None;
    let mut sidecar_subs: Option<(PathBuf, PathBuf, String, String)> = None;
    if clip_target.is_some() {
        // 学习片段导出：加载字幕并截取重算时间戳（从 00:00 起算）
        let loaded_doc = crate::subtitle_tracks::load_active_export_doc(&ctx.dir, &ctx.project)
            .map_err(|e| format!("读取当前激活字幕轨道失败：{}", e))?;
        let clip_doc = loaded_doc
            .as_ref()
            .map(|d| build_clipped_subtitle_doc(d, seg_start, seg_end));
        let has_clip_cues = clip_doc.as_ref().map(|d| !d.cues.is_empty()).unwrap_or(false);

        if burn_subtitles {
            let cd = clip_doc.as_ref().filter(|d| !d.cues.is_empty()).ok_or_else(|| {
                "所选学习片段时间范围内没有可烧录的字幕，请取消勾选烧录或检查字幕区间".to_string()
            })?;
            fs::create_dir_all(&work_dir)
                .map_err(|e| format!("无法创建导出临时目录：{}", e))?;
            let burn_srt = work_dir.join("burn_clip.srt");
            crate::subtitle::write_text_atomic(&burn_srt, &crate::subtitle::to_srt(cd))?;
            let escaped = escape_subtitles_filter_path(&burn_srt.to_string_lossy());
            video_filter_graph = Some(format!(
                "[0:v:0]trim=start={:.6}:end={:.6},setpts=PTS-STARTPTS,subtitles=filename='{}'[v_out]",
                seg_start, seg_end, escaped
            ));
        } else {
            // 必须解码重编码精确裁剪：不受关键帧位置限制，起点准确归零，比例与分辨率保持原样
            video_filter_graph = Some(format!(
                "[0:v:0]trim=start={:.6}:end={:.6},setpts=PTS-STARTPTS[v_out]",
                seg_start, seg_end
            ));
        }

        if export_subtitle_file && has_clip_cues {
            let cd = clip_doc.as_ref().unwrap();
            let srt_target = final_path.with_extension("srt");
            let vtt_target = final_path.with_extension("vtt");
            sidecar_subs = Some((
                srt_target,
                vtt_target,
                crate::subtitle::to_srt(cd),
                crate::subtitle::to_vtt(cd),
            ));
        }
    } else if burn_subtitles {
        fs::create_dir_all(&work_dir)
            .map_err(|e| format!("无法创建导出临时目录：{}", e))?;
        let burn_srt = work_dir.join("burn.srt");
        if let Ok(Some(doc)) = crate::subtitle_tracks::load_active_export_doc(&ctx.dir, &ctx.project) {
            crate::subtitle::write_text_atomic(&burn_srt, &crate::subtitle::to_srt(&doc))?;
        } else {
            fs::copy(&ctx.srt_path, &burn_srt)
                .map_err(|e| format!("复制字幕到临时目录失败：{}", e))?;
        }
        let escaped = escape_subtitles_filter_path(&burn_srt.to_string_lossy());
        video_filter_graph = Some(format!(
            "[0:v:0]subtitles=filename='{}'[v_out]",
            escaped
        ));
    }

    let mut args: Vec<String> = vec![
        "-y".to_string(),
        "-nostdin".to_string(),
        "-hide_banner".to_string(),
        "-loglevel".to_string(),
        "error".to_string(),
        "-progress".to_string(),
        "pipe:1".to_string(),
    ];
    args.extend(input_args);

    let filter_complex = match &video_filter_graph {
        Some(vg) => format!("{};{}", vg, audio_graph),
        None => audio_graph,
    };
    args.push("-filter_complex".to_string());
    args.push(filter_complex);

    if burn_subtitles || export_mode == "clip" {
        args.push("-map".to_string());
        args.push("[v_out]".to_string());
        args.push("-c:v".to_string());
        args.push("libx264".to_string());
        args.push("-preset".to_string());
        args.push(preset.to_string());
        args.push("-crf".to_string());
        args.push(crf.to_string());
        args.push("-pix_fmt".to_string());
        args.push("yuv420p".to_string());
        // 本工具链 FFmpeg 为 4.1 时代版本，支持 -vsync passthrough（不支持 -fps_mode）
        args.push("-vsync".to_string());
        args.push("passthrough".to_string());
    } else {
        args.push("-map".to_string());
        args.push("0:v:0".to_string());
        args.push("-c:v".to_string());
        args.push("copy".to_string());
    }

    args.extend([
        "-map".to_string(),
        "[audio_out]".to_string(),
        "-c:a".to_string(),
        "aac".to_string(),
        "-b:a".to_string(),
        "192k".to_string(),
        "-ar".to_string(),
        "48000".to_string(),
        "-movflags".to_string(),
        "+faststart".to_string(),
        "-t".to_string(),
        format!("{:.6}", target_dur),
    ]);
    args.push(part_path.to_string_lossy().to_string());

    let initial_status = json!({
        "taskId": task_id,
        "projectId": project_id,
        "status": "running",
        "percent": 0.0,
        "processedSec": 0.0,
        "durationSec": target_dur,
        "etaSec": Value::Null,
        "outputPath": final_path.to_string_lossy().to_string(),
        "message": "导出已开始"
    });

    let cancel_flag = Arc::new(AtomicBool::new(false));
    {
        let mut rt = lock(runtime());
        if rt.running {
            return Err("已有导出任务正在进行中，请稍后重试".to_string());
        }
        rt.running = true;
        rt.task_id = task_id.clone();
        rt.cancel_flag = Arc::clone(&cancel_flag);
        rt.child = None;
        rt.part_path = Some(part_path.clone());
        rt.latest_status = initial_status.clone();
    }

    // 纳入统一后台任务注册表（taskId 与 export://progress 一致）
    state.tasks.create(&app, "export", &project_id, None, None, target_dur, Some(&task_id));
    let _ = state.tasks.try_start(&app, &task_id);

    let seg_id_log = clip_target.as_ref().map(|(c, _, _, _)| c.as_str()).unwrap_or("-");
    logging::info(&format!(
        "开始视频导出 task={} project={} segmentId={} exportMode={} rangeSec=[{:.3},{:.3}] expectedDur={:.3} voiceChoice={} burnSubtitles={} exportSubtitleFile={} sidecarSubCount={} output={} segs={} ffmpegArgs={}",
        task_id,
        project_id,
        seg_id_log,
        export_mode,
        seg_start,
        seg_end,
        target_dur,
        selected_voice_desc,
        burn_subtitles,
        export_subtitle_file,
        sidecar_subs.as_ref().map(|_| 2).unwrap_or(0),
        final_path.display(),
        segs.len(),
        args.join(" ")
    ));

    thread::spawn(move || {
        run_export_worker(
            app,
            task_id,
            ffmpeg_exe,
            args,
            target_dur,
            cancel_flag,
            final_path,
            part_path,
            output_dir,
            stamp,
            ctx.video_abs,
            work_dir,
            sidecar_subs,
        );
    });

    Ok(initial_status)
}

struct WorkerOutcome {
    cancelled: bool,
    exit_code: Option<i32>,
    error_message: String,
    stderr_tail: String,
}

#[allow(clippy::too_many_arguments)]
fn run_export_worker(
    app: AppHandle,
    task_id: String,
    ffmpeg_exe: PathBuf,
    args: Vec<String>,
    dur: f64,
    cancel_flag: Arc<AtomicBool>,
    mut final_path: PathBuf,
    part_path: PathBuf,
    output_dir: PathBuf,
    stamp: String,
    source_video: PathBuf,
    work_dir: PathBuf,
    sidecar_subs: Option<(PathBuf, PathBuf, String, String)>,
) {
    let started = Instant::now();

    let spawn_res = new_command(&ffmpeg_exe)
        .args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn();

    let mut child = match spawn_res {
        Ok(c) => c,
        Err(e) => {
            let msg = format!("无法启动 FFmpeg 进程：{}", e);
            let _ = fs::remove_dir_all(&work_dir);
            mark_worker_idle_and_status(
                &app,
                &task_id,
                "error",
                &msg,
                &part_path,
                false,
            );
            return;
        }
    };

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let child_arc = Arc::new(Mutex::new(child));
    {
        let mut rt = lock(runtime());
        rt.child = Some(Arc::clone(&child_arc));
    }

    let stderr_lines: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::new()));
    if let Some(err_pipe) = stderr {
        let buf = Arc::clone(&stderr_lines);
        thread::spawn(move || {
            let reader = BufReader::new(err_pipe);
            for line in reader.lines().map_while(Result::ok) {
                let mut q = lock(&buf);
                if q.len() >= 50 {
                    q.pop_front();
                }
                q.push_back(line);
            }
        });
    }

    let mut processed = 0.0_f64;
    let mut block_has_us = false;
    let mut last_emit = Instant::now() - Duration::from_millis(500);

    if let Some(out_pipe) = stdout {
        let reader = BufReader::new(out_pipe);
        for line in reader.lines().map_while(Result::ok) {
            if cancel_flag.load(Ordering::Relaxed) {
                break;
            }
            if let Some((key, val)) = line.split_once('=') {
                match key {
                    "out_time_us" => {
                        if let Ok(us) = val.trim().parse::<f64>() {
                            processed = (us / 1_000_000.0).max(processed);
                            block_has_us = true;
                        }
                    }
                    "out_time_ms" => {
                        if !block_has_us {
                            if let Ok(us) = val.trim().parse::<f64>() {
                                processed = (us / 1_000_000.0).max(processed);
                            }
                        }
                    }
                    "out_time" => {
                        if !block_has_us {
                            if let Some(sec) = parse_out_time_hms(val) {
                                processed = processed.max(sec);
                            }
                        }
                    }
                    "progress" => {
                        let is_end = val.trim() == "end";
                        let should_emit = is_end || last_emit.elapsed() >= Duration::from_millis(250);
                        block_has_us = false;
                        if should_emit {
                            last_emit = Instant::now();
                            let p = (processed / dur * 100.0).clamp(0.0, 99.8);
                            let eta = compute_eta_rust(processed, dur, started.elapsed().as_secs_f64());
                            let mut rt = lock(runtime());
                            if !rt.running || rt.task_id != task_id {
                                break;
                            }
                            let st = &mut rt.latest_status;
                            st["percent"] = json!(p);
                            st["processedSec"] = json!(processed.min(dur));
                            st["etaSec"] = match eta {
                                Some(v) => json!(v),
                                None => Value::Null,
                            };
                            let snapshot = st.clone();
                            drop(rt);
                            let _ = app.emit("export://progress", snapshot);
                        }
                    }
                    _ => {}
                }
            }
        }
    }

    // stdout 读取完毕（或取消 break）后轮询 try_wait：绝不长时间持有 child 锁，避免阻塞取消命令的 kill()
    let exit_res = loop {
        {
            let mut ch = lock(&child_arc);
            match ch.try_wait() {
                Ok(Some(status)) => break Ok(status),
                Ok(None) => {}
                Err(e) => break Err(e),
            }
        }
        if cancel_flag.load(Ordering::Relaxed) {
            if let Ok(mut ch) = child_arc.try_lock() {
                let _ = ch.kill();
            }
        }
        thread::sleep(Duration::from_millis(80));
    };
    // 给 stderr 读取线程一点时间读完尾部缓冲
    thread::sleep(Duration::from_millis(60));
    let stderr_tail = {
        let q = lock(&stderr_lines);
        q.iter().cloned().collect::<Vec<_>>().join("\n")
    };

    let cancelled = cancel_flag.load(Ordering::Relaxed);
    let outcome = match exit_res {
        Ok(status) if status.success() && !cancelled => {
            match validate_exported_file(&part_path, dur) {
                Ok(probed_dur) => {
                    // 非覆盖原子发布：若最终目标此刻已存在则重新挑选唯一文件名
                    if final_path.exists() || paths_refer_to_same_file(&final_path, &source_video) {
                        final_path = pick_unique_export_path(&output_dir, &stamp, &source_video);
                    }
                    match fs::rename(&part_path, &final_path) {
                        Ok(()) => {
                            let out_str = final_path.to_string_lossy().to_string();
                            let mut sub_paths: Vec<String> = Vec::new();
                            if let Some((srt_t, vtt_t, srt_txt, vtt_txt)) = &sidecar_subs {
                                let srt_ok = if srt_t.exists() { false } else {
                                    crate::subtitle::write_text_atomic(srt_t, srt_txt).is_ok()
                                };
                                let vtt_ok = if vtt_t.exists() { false } else {
                                    crate::subtitle::write_text_atomic(vtt_t, vtt_txt).is_ok()
                                };
                                if srt_ok {
                                    sub_paths.push(srt_t.to_string_lossy().to_string());
                                }
                                if vtt_ok {
                                    sub_paths.push(vtt_t.to_string_lossy().to_string());
                                }
                            }
                            logging::info(&format!(
                                "视频导出成功 task={} output={} duration={:.3}s sidecarSubs={:?} elapsed={:.1}s",
                                task_id,
                                out_str,
                                probed_dur,
                                sub_paths,
                                started.elapsed().as_secs_f64()
                            ));
                            let final_path_clean = out_str.clone();
                            update_status_and_emit(&app, |st| {
                                st["status"] = json!("done");
                                st["percent"] = json!(100.0);
                                st["processedSec"] = json!(dur);
                                st["durationSec"] = json!(dur);
                                st["etaSec"] = json!(0);
                                st["outputPath"] = json!(final_path_clean);
                                st["subtitlePaths"] = json!(sub_paths);
                                st["message"] = json!(format!(
                                    "导出完成并已通过媒体流校验（时长 {:.2} 秒）：{}",
                                    probed_dur, out_str
                                ));
                            });
                            cleanup_part_and_work(&part_path, &work_dir);
                            clear_runtime_child(&task_id);
                            return;
                        }
                        Err(e) => WorkerOutcome {
                                cancelled: false,
                            exit_code: status.code(),
                            error_message: format!("重命名导出临时文件失败：{}", e),
                            stderr_tail: String::new(),
                        },
                    }
                }
                Err(msg) => WorkerOutcome {
                    cancelled: false,
                    exit_code: status.code(),
                    error_message: msg,
                    stderr_tail: stderr_tail.clone(),
                },
            }
        }
        Ok(status) if cancelled || cancel_flag.load(Ordering::Relaxed) => WorkerOutcome {
            cancelled: true,
            exit_code: status.code(),
            error_message: String::new(),
            stderr_tail: String::new(),
        },
        Ok(status) => WorkerOutcome {
            cancelled: false,
            exit_code: status.code(),
            error_message: format!("FFmpeg 导出失败（退出码 {:?}）", status.code()),
            stderr_tail: stderr_tail.clone(),
        },
        Err(e) => WorkerOutcome {
            cancelled: false,
            exit_code: None,
            error_message: format!("等待 FFmpeg 进程结束出错：{}", e),
            stderr_tail: stderr_tail.clone(),
        },
    };

    if cancelled || outcome.cancelled {
        cleanup_part_and_work(&part_path, &work_dir);
        clear_runtime_child(&task_id);
        update_status_and_emit(&app, |st| {
            st["status"] = json!("cancelled");
            st["etaSec"] = Value::Null;
            st["outputPath"] = Value::Null;
            st["message"] = json!("已取消导出，临时文件已清理，原文件与已有导出未受影响");
        });
        logging::info(&format!("视频导出已取消 task={}", task_id));
    } else {
        let tail: String = outcome.stderr_tail.trim().chars().take(400).collect();
        let full_msg = if tail.is_empty() {
            format!("{}：{}", outcome.error_message, "请检查源视频与音轨素材是否完整")
        } else {
            format!("{}：{}", outcome.error_message, tail)
        };
        let truncated: String = full_msg.chars().take(500).collect();
        cleanup_part_and_work(&part_path, &work_dir);
        clear_runtime_child(&task_id);
        update_status_and_emit(&app, |st| {
            st["status"] = json!("error");
            st["etaSec"] = Value::Null;
            st["outputPath"] = Value::Null;
            st["message"] = json!(truncated);
        });
        logging::warn(&format!(
            "视频导出失败 task={} exit={:?} reason={}",
            task_id, outcome.exit_code, full_msg
        ));
    }
}

fn cleanup_part_and_work(part_path: &Path, work_dir: &Path) {
    if part_path.exists() {
        let _ = fs::remove_file(part_path);
    }
    if work_dir.exists() {
        let _ = fs::remove_file(work_dir.join("burn.srt"));
        let _ = fs::remove_dir(work_dir);
    }
}

fn clear_runtime_child(task_id: &str) {
    let mut rt = lock(runtime());
    if rt.task_id == task_id {
        rt.running = false;
        rt.child = None;
        rt.part_path = None;
    }
}

fn mark_worker_idle_and_status(
    app: &AppHandle,
    task_id: &str,
    status: &str,
    message: &str,
    part_path: &Path,
    clear_part: bool,
) {
    if clear_part {
        let _ = fs::remove_file(part_path);
    }
    clear_runtime_child(task_id);
    let msg = message.to_string();
    let s = status.to_string();
    update_status_and_emit(app, |st| {
        st["status"] = json!(s);
        st["message"] = json!(msg);
    });
}

/// 读取导出文件视频流与音频流各自的时长（秒）。
/// 必须单独核对音频流时长：容器 format.duration 会被视频流撑满，不能作为音轨完整的依据。
fn probe_stream_durations(path: &Path) -> Result<(Option<f64>, Option<f64>), String> {
    let exe = media::resolve_tool("ffprobe")
        .ok_or_else(|| "未找到 ffprobe.exe，无法校验导出音频流时长".to_string())?;
    let target = path.to_path_buf();
    let handle = thread::spawn(move || {
        new_command(&exe)
            .args([
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_entries",
                "stream=codec_type,duration",
            ])
            .arg(&target)
            .output()
    });
    let output = handle
        .join()
        .map_err(|_| "ffprobe 校验线程异常退出".to_string())?
        .map_err(|e| format!("调用 ffprobe 失败：{}", e))?;
    if !output.status.success() {
        return Err(format!(
            "ffprobe 流校验失败（退出码 {:?}）",
            output.status.code()
        ));
    }
    let v: Value = serde_json::from_slice(&output.stdout)
        .map_err(|e| format!("ffprobe 输出解析失败：{}", e))?;
    let mut v_dur = None;
    let mut a_dur = None;
    if let Some(arr) = v.get("streams").and_then(Value::as_array) {
        for s in arr {
            let kind = s.get("codec_type").and_then(Value::as_str).unwrap_or("");
            let d = s
                .get("duration")
                .and_then(Value::as_str)
                .and_then(|x| x.parse::<f64>().ok())
                .filter(|x| x.is_finite() && *x > 0.0);
            if kind == "video" && v_dur.is_none() {
                v_dur = d;
            } else if kind == "audio" && a_dur.is_none() {
                a_dur = d;
            }
        }
    }
    Ok((v_dur, a_dur))
}

fn stream_duration_matches(actual: f64, expected: f64) -> bool {
    if !actual.is_finite() || actual <= 0.0 || expected <= 0.0 {
        return false;
    }
    let tol = (expected * 0.002).clamp(0.5, 5.0);
    (actual - expected).abs() <= tol
}

fn validate_exported_file(part_path: &Path, expected_dur: f64) -> Result<f64, String> {
    if !part_path.is_file() {
        return Err("导出文件未生成".to_string());
    }
    let info = media::probe(part_path)
        .map_err(|e| format!("导出文件媒体流校验失败：{}", e))?;
    if info.video_codec.is_none() {
        return Err("导出文件缺少视频流".to_string());
    }
    if info.audio_codec.is_none() {
        return Err("导出文件缺少音频流".to_string());
    }
    if !duration_matches(info.duration_sec, expected_dur) {
        return Err(format!(
            "导出文件容器时长异常（实际 {:.2}s，预期 {:.2}s）",
            info.duration_sec, expected_dur
        ));
    }
    let (v_dur, a_dur) = probe_stream_durations(part_path)?;
    if let Some(vd) = v_dur {
        if !stream_duration_matches(vd, expected_dur) {
            return Err(format!(
                "导出视频流时长异常（实际 {:.3}s，预期 {:.3}s），已拒绝发布",
                vd, expected_dur
            ));
        }
    }
    let ad = a_dur.ok_or_else(|| "导出文件音频流缺少时长信息，已拒绝发布".to_string())?;
    if !stream_duration_matches(ad, expected_dur) {
        return Err(format!(
            "导出音频流时长异常（音频流实际 {:.3}s，预期 {:.3}s），已拒绝发布且不覆盖已有文件",
            ad, expected_dur
        ));
    }
    Ok(info.duration_sec)
}

// ---------------------------------------------------------------------------
// 取消、状态查询与退出清理
// ---------------------------------------------------------------------------

#[tauri::command]
pub fn cancel_video_export(app: AppHandle) -> CmdResult<bool> {
    let rt_task_id = { lock(runtime()).task_id.clone() };
    Ok(request_cancel_export_by_task_id(&app, &rt_task_id))
}

/// 供统一任务管理器或导出取消按钮调用的内部取消接口（幂等：重复调用安全）。
pub fn request_cancel_export_by_task_id(app: &AppHandle, task_id: &str) -> bool {
    let (flag, child_arc, running, matched) = {
        let rt = lock(runtime());
        if !rt.running {
            (Arc::clone(&rt.cancel_flag), None, false, false)
        } else if rt.task_id != task_id {
            (Arc::clone(&rt.cancel_flag), None, true, false)
        } else {
            rt.cancel_flag.store(true, Ordering::SeqCst);
            (Arc::clone(&rt.cancel_flag), rt.child.clone(), true, true)
        }
    };
    if !running {
        return false;
    }
    if !matched {
        return false;
    }
    flag.store(true, Ordering::SeqCst);
    if let Some(child) = child_arc {
        if let Ok(mut c) = child.lock() {
            let _ = c.kill();
        }
    }
    update_status_and_emit(app, |st| {
        if st["status"] == Value::String("running".to_string()) {
            st["message"] = json!("正在取消导出…");
        }
    });
    logging::info(&format!("export cancel requested task={}（临时文件由 worker 收尾清理）", task_id));
    true
}

#[tauri::command]
pub fn get_video_export_status() -> Value {
    lock(runtime()).latest_status.clone()
}

/// 应用退出时强制终止仍在运行的导出 FFmpeg 子进程（由 main.rs RunEvent::Exit 调用）。
pub fn kill_running_export_on_app_exit() {
    let (part_path, child_arc, running) = {
        let rt = match runtime().lock() {
            Ok(g) => g,
            Err(e) => e.into_inner(),
        };
        let running = rt.running;
        if running {
            rt.cancel_flag.store(true, Ordering::SeqCst);
        }
        (rt.part_path.clone(), rt.child.clone(), running)
    };
    if running {
        if let Some(child) = child_arc {
            if let Ok(mut c) = child.lock() {
                let _ = c.kill();
            }
        }
    }
    if let Some(p) = part_path {
        if p.exists() {
            let _ = fs::remove_file(p);
        }
    }
}

// ---------------------------------------------------------------------------
// 单元测试（纯逻辑，不触碰真实 Library）
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    #[test]
    fn clip_subtitle_doc_rebases_to_zero_and_clips_bounds() {
        let mk = |id: &str, s: f64, e: f64, text: &str| crate::subtitle::SubtitleCue {
            id: id.into(),
            start_sec: s,
            end_sec: e,
            text: text.into(),
            words: None,
            style_name: None,
        };
        let doc = crate::subtitle::SubtitleDoc {
            cues: vec![
                mk("c1", 501.0, 502.0, "before"),       // 不相交（end<=start）排除
                mk("c2", 502.5, 505.2, "hello"),        // 502.2 起算 -> 0.3~3.0？任务例：起始 22.2 对应 502.2 -> 1.3? 22.2 为例，此处 502.2 对应 0.3
                mk("c3", 525.0, 530.0, "partial_end"),  // 超出片段终点 528.7，截到 26.5
                mk("c4", 530.0, 531.0, "after"),       // 区间外排除
            ],
            language: Some("en".into()),
            engine: None,
            model: None,
            generated_at: None,
            edited: false,
        };
        let clip_doc = build_clipped_subtitle_doc(&doc, 502.2, 528.7);
        assert_eq!(clip_doc.cues.len(), 2);
        assert_eq!(clip_doc.cues[0].text, "hello");
        assert!((clip_doc.cues[0].start_sec - 0.3).abs() < 1e-6);
        assert!((clip_doc.cues[0].end_sec - 3.0).abs() < 1e-6);
        assert!((clip_doc.cues[1].end_sec - 26.5).abs() < 1e-6);
        let srt = crate::subtitle::to_srt(&clip_doc);
        assert!(srt.contains("00:00:00,300 --> 00:00:03,000"), "{}", srt);
        assert!(srt.contains("00:00:22,800 --> 00:00:26,500"), "{}", srt);

        // 任务书原例：区间 08:22.200~08:48.700，字幕 08:23.500~08:25.200 -> 00:00:01,300~00:00:03,000
        let doc2 = crate::subtitle::SubtitleDoc {
            cues: vec![mk("x", 8.0 * 60.0 + 23.5, 8.0 * 60.0 + 25.2, "example")],
            language: None, engine: None, model: None, generated_at: None, edited: false,
        };
        let cd2 = build_clipped_subtitle_doc(&doc2, 8.0 * 60.0 + 22.2, 8.0 * 60.0 + 48.7);
        assert!(crate::subtitle::to_srt(&cd2).contains("00:00:01,300 --> 00:00:03,000"));
    }

    #[test]
    fn clip_export_unique_name_never_overwrites() {
        let dir = std::env::temp_dir().join(format!("es_exp_unique_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join("source.mp4");
        std::fs::write(&src, b"x").unwrap();
        let p1 = pick_unique_named_mp4(&dir, "Video_004_Clip_001", &src, true);
        assert!(p1.file_name().unwrap().to_string_lossy() == "Video_004_Clip_001.mp4");
        std::fs::write(&p1, b"existing").unwrap();
        let p2 = pick_unique_named_mp4(&dir, "Video_004_Clip_001", &src, true);
        assert_ne!(p1, p2);
        std::fs::write(p1.with_extension("srt"), b"sub").unwrap();
        let p3 = pick_unique_named_mp4(&dir, "Video_004_Clip_001_uniquecase", &src, true);
        std::fs::write(p3.with_extension("srt"), b"sub").unwrap();
        let p4 = pick_unique_named_mp4(&dir, "Video_004_Clip_001_uniquecase", &src, true);
        assert_ne!(p3, p4);
        let _ = std::fs::remove_dir_all(&dir);
    }

    use super::*;

    fn approx(a: f64, b: f64) -> bool {
        (a - b).abs() < 1e-5
    }

    #[test]
    fn segments_partition_exact_and_mutually_exclusive() {
        let dur = 100.0;
        let reps = vec![
            // 重叠片段：第一个覆盖 [20, 40] 替换 r1，第二个覆盖 [30, 50] 替换 r2
            ReplacementSpec {
                clip_id: "c1".into(),
                start_sec: 20.0,
                end_sec: 40.0,
                rec_id: "r1".into(),
            },
            ReplacementSpec {
                clip_id: "c2".into(),
                start_sec: 30.0,
                end_sec: 50.0,
                rec_id: "r2".into(),
            },
        ];
        let segs = build_audio_segments(dur, Some((10.0, 90.0)), &reps, true);
        assert!(!segs.is_empty());
        assert!(approx(segs[0].start, 0.0));
        assert!(approx(segs.last().unwrap().end, dur));

        let mut sum = 0.0;
        for w in segs.windows(2) {
            assert!(approx(w[0].end, w[1].start), "相邻区间必须无缝衔接: {:?}", w);
        }
        for s in &segs {
            assert!(s.duration() >= 0.02 - 1e-5, "不允许碎段: {:?}", s);
            assert!(s.duration() > 0.0);
            sum += s.duration();
            // 根据枚举结构，Recording 分支绝不同时包含 OriginalVoice
            if let SegSource::Recording(id) = &s.source {
                assert!(s.start >= 10.0 - 1e-6 && s.end <= 90.0 + 1e-6);
                assert!(id == "r1" || id == "r2");
            }
        }
        assert!(approx(sum, dur), "总时长 {} != {}", sum, dur);

        // 重叠区 [35, 39] 内应归属第一个匹配到的替换片段 r1（不出现 r1+r2 叠加）
        let overlap = segs
            .iter()
            .find(|s| s.start >= 30.0 && s.end <= 40.0 && s.duration() >= 4.9)
            .expect("存在重叠区间分段");
        assert_eq!(overlap.source, SegSource::Recording("r1".to_string()));

        // 区间外为 Mixed，分离内未替换区间为 OriginalVoice
        assert!(segs.iter().any(|s| s.source == SegSource::Mixed && s.end <= 10.0));
        assert!(segs.iter().any(|s| s.source == SegSource::Mixed && s.start >= 90.0));
        assert!(segs.iter().any(|s| s.source == SegSource::OriginalVoice));
    }

    #[test]
    fn segments_clip_outside_and_crossing_separation() {
        let reps = vec![ReplacementSpec {
            clip_id: "c_cross".into(),
            start_sec: 5.0, // 在分离区间 10~80 之外开始
            end_sec: 25.0,
            rec_id: "recA".into(),
        }];
        let segs = build_audio_segments(100.0, Some((10.0, 80.0)), &reps, true);
        assert_eq!(segs[0].source, SegSource::Mixed);
        assert!(approx(segs[0].end, 10.0));
        assert_eq!(segs[1].source, SegSource::Recording("recA".to_string()));
        assert!(approx(segs[1].start, 10.0));
        assert!(approx(segs[1].end, 25.0));

        // 无分离区间时即使有替换映射也全部保持 Mixed
        let no_sep = build_audio_segments(60.0, None, &reps, true);
        assert!(no_sep.iter().all(|s| s.source == SegSource::Mixed));
        assert!(approx(no_sep.iter().map(|s| s.duration()).sum(), 60.0));
    }

    #[test]
    fn voice_track_soft_deleted_falls_back_to_background_only() {
        let segs = build_audio_segments(30.0, Some((0.0, 30.0)), &[], false);
        assert!(segs.iter().all(|s| s.source == SegSource::BackgroundOnly));

        // 原始人声轨被软删但选中录音替换时仍使用录音替换
        let reps = vec![ReplacementSpec {
            clip_id: "c".into(),
            start_sec: 5.0,
            end_sec: 10.0,
            rec_id: "r".into(),
        }];
        let segs2 = build_audio_segments(30.0, Some((0.0, 30.0)), &reps, false);
        assert!(segs2.iter().any(|s| s.source == SegSource::Recording("r".into())));
    }

    #[test]
    fn audio_filter_graph_labels_and_lengths_are_valid() {
        let reps = vec![ReplacementSpec {
            clip_id: "c".into(),
            start_sec: 10.0,
            end_sec: 20.0,
            rec_id: "r1".into(),
        }];
        let segs = build_audio_segments(30.0, Some((0.0, 30.0)), &reps, true);
        let mut rec_inputs = HashMap::new();
        rec_inputs.insert("r1".to_string(), 3usize);
        let mut rec_mix = HashMap::new();
        rec_mix.insert(
            "r1".to_string(),
            RecMixParams { clip_start: 10.0, delay_ms: 50, gain_db: 2.0 },
        );
        let graph = build_audio_filter_graph(
            &segs,
            0.0,
            0,
            Some(1),
            Some(2),
            &rec_inputs,
            &rec_mix,
            1.0,
            1.0,
        );
        assert!(graph.contains("concat=n="));
        assert!(graph.contains("weights='1 1',volume=2.0"));
        assert!(graph.contains("aformat=sample_fmts=fltp:channel_layouts=stereo"));
        assert!(graph.contains("[audio_out]"));
        // 每个 [seg_i] 标签在图中恰好作为输出标签定义一次，并作为 concat 输入引用一次
        for i in 0..segs.len() {
            let tag = format!("[seg_{}]", i);
            assert_eq!(graph.matches(&tag).count(), 2, "标签引用次数异常: {}", tag);
        }
    }

    #[test]
    fn escape_subtitles_path_and_naming_rules() {
        assert_eq!(escape_subtitles_filter_path(r"C:\foo\bar.srt"), r"C\:/foo/bar.srt");
        assert_eq!(
            escape_subtitles_filter_path(r"C:\a b\测试.srt"),
            r"C\:/a b/测试.srt"
        );
        assert_eq!(candidate_export_name("20261224_101010", 1), "export_20261224_101010.mp4");
        assert_eq!(candidate_export_name("20261224_101010", 2), "export_20261224_101010-2.mp4");

        let part = part_path_for(Path::new(r"D:\out\export_a.mp4"));
        assert_eq!(part, PathBuf::from(r"D:\out\export_a.part.mp4"));

        assert!(paths_refer_to_same_file(
            Path::new(r"C:\Videos\SRC.MP4"),
            Path::new(r"c:\videos\src.mp4")
        ));
        assert!(!paths_refer_to_same_file(
            Path::new(r"C:\Videos\src.mp4"),
            Path::new(r"C:\Videos\export_1.mp4")
        ));

        assert!(duration_matches(60.0, 60.0));
        assert!(duration_matches(61.8, 60.0));
        assert!(!duration_matches(10.0, 60.0));
        assert!(!duration_matches(0.0, 60.0));
    }

    #[test]
    fn branch_chain_maps_duration_and_gain_to_correct_filters() {
        let chain = audio_branch_chain(3, 0.1, 2.6, 2.5, 0.8);
        assert!(chain.contains("atrim=start=0.100000:end=2.600000"), "{}", chain);
        assert!(chain.contains("volume=0.800000"), "volume 必须使用增益 gain: {}", chain);
        assert!(chain.contains("apad,atrim=duration=2.500000"), "atrim=duration 必须使用片段时长 duration: {}", chain);
    }

    #[test]
    fn stream_duration_check_rejects_truncated_audio() {
        assert!(stream_duration_matches(12.01, 12.012));
        assert!(!stream_duration_matches(1.8, 12.012));
        assert!(!stream_duration_matches(10.46, 3185.18));
        assert!(stream_duration_matches(3185.1, 3185.18));
    }

    #[test]
    fn eta_and_time_parse_helpers_work() {
        assert_eq!(compute_eta_rust(1.0, 100.0, 5.0), None);
        assert_eq!(compute_eta_rust(50.0, 100.0, 10.0), Some(10));
        assert!(approx(parse_out_time_hms("00:01:02.500").unwrap(), 62.5));
    }
}
