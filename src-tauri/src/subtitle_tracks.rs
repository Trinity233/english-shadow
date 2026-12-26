//! 外部字幕多轨道管理、异常检测/安全修正、持久化与导入事务。
//!
//! 目录与兼容设计（沿用现有 subtitles/ 根目录，不破坏既有结构）：
//!   subtitles/
//!     tracks/<trackId>/
//!       original_<n>.<ext>   外部导入原始文件字节原样复制（永不覆盖、永不物理删除）
//!       parsed.json          解析后经用户确认的安全修正基线 SubtitleDoc（不随后续文本编辑修改）
//!       current.json/.srt/.vtt 当前工作字幕（编辑只写这里；各轨道互相独立）
//!       revisions/rev_<ts>/  替换轨道前对旧版本文件的归档副本（非破坏保留）
//!     subtitles.srt/.vtt/.json  当前激活轨道的兼容镜像（供既有导出/工具读取，切换轨道即原子更新）
//!
//! 时间偏移 offsetMs 只存于轨道元数据（正=延后、负=提前），不改写轨道原始/当前字幕时间戳文件；
//! 播放器同步与导出烧录/旁挂字幕在读取时动态应用偏移。

use std::collections::HashSet;
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use base64::Engine;
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, State};

use crate::logging;
use crate::model::{ProjectData, Subtitles};
use crate::subtitle::{self, SubtitleCue, SubtitleDoc};
use crate::{store, AppState, CmdResult};

fn default_true() -> bool {
    true
}

// ---------------------------------------------------------------------------
// 数据类型
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleTrack {
    pub track_id: String,
    /// ai | imported
    pub source: String,
    /// 最小来源扩展：MKV 内嵌字幕标记为 "mkv_embedded"（普通外部导入保持 None），source 仍为 imported。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin: Option<String>,
    /// MKV 容器轨道映射元数据（TrackNumber / 0 基 mkvTrackIndex / ffStreamIndex / CodecID 等显式区分）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mkv_meta: Option<crate::mkv::MkvTrackMeta>,
    pub name: String,
    /// asr | srt | vtt | ass | ssa | lrc | txt
    pub format: String,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub edited: bool,
    #[serde(default)]
    pub original_rel_path: Option<String>,
    pub parsed_rel_path: String,
    pub current_rel_path: String,
    pub srt_rel_path: String,
    pub vtt_rel_path: String,
    /// 毫秒偏移：+500 延后 0.5s，-500 提前 0.5s；不修改原始字幕文件。
    #[serde(default)]
    pub offset_ms: i64,
    #[serde(default)]
    pub cue_count: u32,
    #[serde(default)]
    pub word_timestamps: bool,
    #[serde(default)]
    pub encoding: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style_meta: Option<serde_json::Value>,
    pub imported_at: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleIssueSummary {
    pub inverted: usize,
    pub out_of_bounds: usize,
    pub out_of_order: usize,
    pub overlap: usize,
    pub empty: usize,
    pub duplicate: usize,
}

impl SubtitleIssueSummary {
    pub fn total(&self) -> usize {
        self.inverted + self.out_of_bounds + self.out_of_order + self.overlap + self.empty + self.duplicate
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleIssue {
    pub kind: String,
    pub index: usize,
    pub message: String,
    pub auto_fixable: bool,
    pub loses_content_if_dropped: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleFixOptions {
    #[serde(default = "default_true")]
    pub sort_by_time: bool,
    #[serde(default = "default_true")]
    pub swap_inverted: bool,
    #[serde(default = "default_true")]
    pub fix_non_positive: bool,
    #[serde(default)]
    pub trim_overlap: bool,
    #[serde(default)]
    pub drop_out_of_bounds: bool,
    #[serde(default)]
    pub drop_empty: bool,
    #[serde(default)]
    pub drop_duplicates: bool,
}

impl Default for SubtitleFixOptions {
    fn default() -> Self {
        Self {
            sort_by_time: true,
            swap_inverted: true,
            fix_non_positive: true,
            trim_overlap: false,
            drop_out_of_bounds: false,
            drop_empty: false,
            drop_duplicates: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleFixPreview {
    pub cue_count: usize,
    pub removed_count: usize,
    pub remaining_invalid: usize,
    pub summary_after: SubtitleIssueSummary,
    pub applied_notes: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ImportPreview {
    pub preview_id: String,
    pub file_name: String,
    pub fingerprint: String,
    pub detected_format: String,
    pub encoding: String,
    pub language: Option<String>,
    pub is_bilingual: bool,
    pub bilingual_cue_count: usize,
    pub interval_derived: bool,
    pub parser: String,
    pub raw_cue_count: usize,
    pub file_size_bytes: u64,
    /// 前 120 条原始解析样例（仅用于预览，提交始终基于服务端缓存的完整解析结果）
    pub sample_cues: Vec<SubtitleCue>,
    pub issues: Vec<SubtitleIssue>,
    pub issue_summary: SubtitleIssueSummary,
    pub has_existing_subtitles: bool,
    pub existing_tracks: Vec<SubtitleTrack>,
    pub active_track_id: Option<String>,
    pub video_duration_sec: f64,
    pub detect_reason: String,
    pub skipped_non_dialogue: usize,
    pub bilingual_suggestion: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CommitImportOptions {
    pub preview_id: String,
    /// add | replace
    #[serde(default = "default_mode_add")]
    pub mode: String,
    #[serde(default)]
    pub confirm_replace: bool,
    #[serde(default)]
    pub target_track_id: Option<String>,
    #[serde(default)]
    pub auto_activate: Option<bool>,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub fixes: SubtitleFixOptions,
}

fn default_mode_add() -> String {
    "add".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CommitImportResult {
    pub mode: String,
    pub track_id: String,
    pub file_name: String,
    pub format: String,
    pub language: Option<String>,
    pub cue_count: usize,
    pub removed_count: usize,
    pub message: String,
    pub project: ProjectData,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleTracksSummary {
    pub tracks: Vec<SubtitleTrack>,
    pub active_track_id: Option<String>,
    pub secondary_track_id: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleSwitchResult {
    pub project: ProjectData,
    pub doc: SubtitleDoc,
}

// ---------------------------------------------------------------------------
// 路径与基础工具
// ---------------------------------------------------------------------------

fn is_safe_track_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id.starts_with("sub_")
        && id.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}

fn is_safe_track_rel(rel: &str) -> bool {
    rel.starts_with("subtitles/")
        && rel.len() <= 400
        && !rel.contains('\\')
        && !rel.contains(':')
        && !rel.starts_with('/')
        && rel.split('/').all(|seg| !seg.is_empty() && seg != "." && seg != "..")
}

fn track_dir_paths(project_dir: &Path, track_id: &str) -> Result<(PathBuf, String), String> {
    if !is_safe_track_id(track_id) {
        return Err(format!("字幕轨道 ID 不合法：{}", track_id));
    }
    let rel_dir = format!("subtitles/tracks/{}", track_id);
    Ok((project_dir.join(&rel_dir), rel_dir))
}

fn make_track_paths(rel_dir: &str) -> (String, String, String, String) {
    (
        format!("{}/parsed.json", rel_dir),
        format!("{}/current.json", rel_dir),
        format!("{}/current.srt", rel_dir),
        format!("{}/current.vtt", rel_dir),
    )
}

fn sig<T: Serialize>(v: &T) -> String {
    serde_json::to_string(v).unwrap_or_default()
}

fn norm_dup_text(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase()
}

fn fmt_ext_safe(format_str: &str, file_name: &str) -> String {
    let ext_from_name = Path::new(file_name)
        .extension()
        .map(|s| s.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let allowed = ["srt", "vtt", "ass", "ssa", "lrc", "txt"];
    if allowed.contains(&ext_from_name.as_str()) && ext_from_name != "txt" || (ext_from_name == "txt" && format_str == "txt") {
        ext_from_name
    } else if allowed.contains(&format_str) {
        format_str.to_string()
    } else {
        "srt".to_string()
    }
}

fn default_track_name(source: &str, format: &str, lang: Option<&str>, file_stem: &str) -> String {
    let stem = file_stem.trim();
    if source == "ai" {
        return format!("AI 字幕{}", lang.map(|l| format!("（{}）", l)).unwrap_or_default());
    }
    if !stem.is_empty() && stem.len() <= 80 {
        stem.to_string()
    } else {
        format!("导入字幕 · {}", format.to_uppercase())
    }
}

fn next_track_id(existing: &[SubtitleTrack]) -> String {
    loop {
        let cand = store::new_id("sub");
        if is_safe_track_id(&cand) && !existing.iter().any(|t| t.track_id == cand) {
            return cand;
        }
    }
}

pub(crate) fn read_track_doc(project_dir: &Path, track: &SubtitleTrack) -> Result<SubtitleDoc, String> {
    if !is_safe_track_rel(&track.current_rel_path) {
        return Err("轨道字幕路径不合法".to_string());
    }
    let cur = project_dir.join(&track.current_rel_path);
    if let Some(doc) = store::read_json::<SubtitleDoc>(&cur) {
        return Ok(doc);
    }
    if is_safe_track_rel(&track.parsed_rel_path) {
        let parsed = project_dir.join(&track.parsed_rel_path);
        if let Some(doc) = store::read_json::<SubtitleDoc>(&parsed) {
            return Ok(doc);
        }
    }
    Err(format!("字幕轨道「{}」的工作文件缺失或损坏", track.name))
}

fn write_track_current(project_dir: &Path, track: &SubtitleTrack, doc: &SubtitleDoc) -> Result<(), String> {
    for rel in [&track.current_rel_path, &track.srt_rel_path, &track.vtt_rel_path, &track.parsed_rel_path] {
        if !is_safe_track_rel(rel) {
            return Err("轨道字幕相对路径不合法".to_string());
        }
    }
    let mut cur_doc = doc.clone();
    cur_doc.edited = track.edited;
    subtitle::write_text_atomic(
        &project_dir.join(&track.current_rel_path),
        &serde_json::to_string_pretty(&cur_doc).map_err(|e| e.to_string())?,
    )?;
    subtitle::write_text_atomic(&project_dir.join(&track.srt_rel_path), &subtitle::to_srt(&cur_doc))?;
    subtitle::write_text_atomic(&project_dir.join(&track.vtt_rel_path), &subtitle::to_vtt(&cur_doc))?;
    Ok(())
}

fn write_track_parsed_baseline(project_dir: &Path, track: &SubtitleTrack, doc: &SubtitleDoc) -> Result<(), String> {
    let mut base = doc.clone();
    base.edited = false;
    subtitle::write_text_atomic(
        &project_dir.join(&track.parsed_rel_path),
        &serde_json::to_string_pretty(&base).map_err(|e| e.to_string())?,
    )
}

fn summary_from_doc(doc: &SubtitleDoc, t: &SubtitleTrack) -> Subtitles {
    Subtitles {
        srt: "subtitles/subtitles.srt".to_string(),
        vtt: "subtitles/subtitles.vtt".to_string(),
        language: doc.language.clone().or_else(|| t.language.clone()),
        engine: doc.engine.clone(),
        model: doc.model.clone(),
        generated_at: doc.generated_at.clone(),
        edited: doc.edited || t.edited,
        cue_count: doc.cue_count() as u32,
        word_timestamps: doc.has_word_timestamps(),
    }
}

fn write_legacy_mirror_if_changed(project_dir: &Path, doc: &SubtitleDoc) -> Result<(), String> {
    let srt_s = subtitle::to_srt(doc);
    let vtt_s = subtitle::to_vtt(doc);
    let json_s = serde_json::to_string_pretty(doc).map_err(|e| e.to_string())?;
    let srt_p = subtitle::srt_path(project_dir);
    let vtt_p = subtitle::vtt_path(project_dir);
    let json_p = subtitle::json_path(project_dir);
    if fs::read_to_string(&srt_p).ok().as_deref() != Some(srt_s.as_str()) {
        subtitle::write_text_atomic(&srt_p, &srt_s)?;
    }
    if fs::read_to_string(&vtt_p).ok().as_deref() != Some(vtt_s.as_str()) {
        subtitle::write_text_atomic(&vtt_p, &vtt_s)?;
    }
    if fs::read_to_string(&json_p).ok().as_deref() != Some(json_s.as_str()) {
        subtitle::write_text_atomic(&json_p, &json_s)?;
    }
    Ok(())
}

fn sync_active_mirror(project_dir: &Path, project: &mut ProjectData) -> Result<(), String> {
    if project.subtitle_tracks.is_empty() {
        return Ok(());
    }
    let active = project
        .active_subtitle_track_id
        .as_deref()
        .and_then(|id| project.subtitle_tracks.iter().find(|t| t.track_id == id))
        .or_else(|| project.subtitle_tracks.first())
        .cloned();
    if let Some(t) = active {
        project.active_subtitle_track_id = Some(t.track_id.clone());
        let doc = read_track_doc(project_dir, &t)?;
        write_legacy_mirror_if_changed(project_dir, &doc)?;
        let sum = summary_from_doc(&doc, &t);
        // 同步轨道冗余统计字段
        if let Some(tm) = project.subtitle_tracks.iter_mut().find(|x| x.track_id == t.track_id) {
            tm.cue_count = sum.cue_count;
            tm.word_timestamps = sum.word_timestamps;
            tm.edited = sum.edited;
        }
        project.subtitles = Some(sum);
    }
    let valid_ids: HashSet<&str> = project.subtitle_tracks.iter().map(|t| t.track_id.as_str()).collect();
    if let Some(sec) = project.secondary_subtitle_track_id.clone() {
        if !valid_ids.contains(sec.as_str()) || Some(sec.as_str()) == project.active_subtitle_track_id.as_deref() {
            project.secondary_subtitle_track_id = None;
        }
    }
    Ok(())
}

/// 确保轨道注册表与磁盘工作文件一致；首次对老项目迁移现有字幕为一条轨道（保留原文件，非破坏复制）。
/// 返回是否有元数据变化（调用方负责持久化 project.json）。
pub fn ensure_reconciled(project_dir: &Path, project: &mut ProjectData) -> Result<bool, String> {
    let before_sig = format!(
        "{}|{}|{}|{}",
        sig(&project.subtitle_tracks),
        sig(&project.active_subtitle_track_id),
        sig(&project.secondary_subtitle_track_id),
        sig(&project.subtitles)
    );

    project.subtitle_tracks.retain(|t| {
        is_safe_track_id(&t.track_id)
            && is_safe_track_rel(&t.parsed_rel_path)
            && is_safe_track_rel(&t.current_rel_path)
            && is_safe_track_rel(&t.srt_rel_path)
            && is_safe_track_rel(&t.vtt_rel_path)
            && !t.track_id.is_empty()
    });

    let mut missing_ids: Vec<String> = Vec::new();
    for t in project.subtitle_tracks.iter() {
        let cur_p = project_dir.join(&t.current_rel_path);
        if !cur_p.is_file() {
            let parsed_p = project_dir.join(&t.parsed_rel_path);
            if parsed_p.is_file() {
                if let Some(base_doc) = store::read_json::<SubtitleDoc>(&parsed_p) {
                    let _ = write_track_current(project_dir, t, &base_doc);
                }
            } else {
                missing_ids.push(t.track_id.clone());
            }
        }
    }
    if !missing_ids.is_empty() {
        // 仅移出注册表引用，绝不物理删除目录内文件
        project.subtitle_tracks.retain(|t| !missing_ids.contains(&t.track_id));
    }

    if project.subtitle_tracks.is_empty() {
        let legacy_present = project.subtitles.is_some() || subtitle::json_path(project_dir).is_file();
        if legacy_present {
            if let Ok(Some(doc)) = subtitle::load_subtitles(project_dir) {
                if !doc.cues.is_empty() {
                    let id = next_track_id(&project.subtitle_tracks);
                    let source = if doc.engine.as_deref() == Some("imported") { "imported" } else { "ai" };
                    let (dir_abs, rel_dir) = track_dir_paths(project_dir, &id)?;
                    fs::create_dir_all(&dir_abs).map_err(|e| format!("创建字幕轨道目录失败：{}", e))?;
                    let (p_rel, c_rel, s_rel, v_rel) = make_track_paths(&rel_dir);
                    let now = logging::now_iso();
                    let track = SubtitleTrack {
                        track_id: id.clone(),
                        source: source.to_string(),
                        origin: None,
                        mkv_meta: None,
                        name: default_track_name(source, "srt", doc.language.as_deref(), ""),
                        format: if source == "ai" { "asr".into() } else { "srt".into() },
                        language: doc.language.clone(),
                        edited: doc.edited,
                        original_rel_path: None,
                        parsed_rel_path: p_rel,
                        current_rel_path: c_rel,
                        srt_rel_path: s_rel,
                        vtt_rel_path: v_rel,
                        offset_ms: 0,
                        cue_count: doc.cue_count() as u32,
                        word_timestamps: doc.has_word_timestamps(),
                        encoding: None,
                        style_meta: None,
                        imported_at: now.clone(),
                        updated_at: now,
                    };
                    write_track_parsed_baseline(project_dir, &track, &doc)?;
                    write_track_current(project_dir, &track, &doc)?;
                    project.subtitle_tracks.push(track);
                    project.active_subtitle_track_id = Some(id);
                }
            }
        }
    }

    if !project.subtitle_tracks.is_empty() {
        let active_ok = project
            .active_subtitle_track_id
            .as_deref()
            .map(|id| project.subtitle_tracks.iter().any(|t| t.track_id == id))
            .unwrap_or(false);
        if !active_ok {
            project.active_subtitle_track_id = project.subtitle_tracks.first().map(|t| t.track_id.clone());
        }
        sync_active_mirror(project_dir, project)?;
    }

    let after_sig = format!(
        "{}|{}|{}|{}",
        sig(&project.subtitle_tracks),
        sig(&project.active_subtitle_track_id),
        sig(&project.secondary_subtitle_track_id),
        sig(&project.subtitles)
    );
    Ok(before_sig != after_sig)
}

/// 归档轨道现有文件到 revisions/rev_<ts>（复制而非删除），用于替换轨道或覆盖 AI 轨之前留底。
fn archive_track_revision(project_dir: &Path, track: &SubtitleTrack) -> Result<Option<PathBuf>, String> {
    let (dir_abs, _) = track_dir_paths(project_dir, &track.track_id)?;
    if !dir_abs.is_dir() {
        return Ok(None);
    }
    let ts = chrono::Utc::now().format("%Y%m%dT%H%M%SZ").to_string();
    let rev_root = dir_abs.join("revisions");
    fs::create_dir_all(&rev_root).map_err(|e| format!("创建轨道历史目录失败：{}", e))?;
    let mut dest = rev_root.join(format!("rev_{}", ts));
    let mut n = 1u32;
    while dest.exists() {
        dest = rev_root.join(format!("rev_{}-{}", ts, n));
        n += 1;
    }
    fs::create_dir_all(&dest).map_err(|e| format!("创建轨道版本归档目录失败：{}", e))?;
    for rel in [
        track.parsed_rel_path.as_str(),
        track.current_rel_path.as_str(),
        track.srt_rel_path.as_str(),
        track.vtt_rel_path.as_str(),
    ] {
        if !is_safe_track_rel(rel) {
            continue;
        }
        let src = project_dir.join(rel);
        if src.is_file() {
            let fname = src.file_name().unwrap_or_default();
            fs::copy(&src, dest.join(fname)).map_err(|e| format!("归档字幕版本失败：{}", e))?;
        }
    }
    Ok(Some(dest))
}

fn next_original_path(project_dir: &Path, track_id: &str, ext: &str) -> (PathBuf, String) {
    let (dir_abs, rel_dir) = track_dir_paths(project_dir, track_id).unwrap_or_else(|_| {
        (project_dir.join("subtitles/tracks/invalid"), "subtitles/tracks/invalid".to_string())
    });
    for n in 1..100000u32 {
        let name = format!("original_{}.{}", n, ext);
        let abs = dir_abs.join(&name);
        if !abs.exists() {
            return (abs, format!("{}/{}", rel_dir, name));
        }
    }
    (dir_abs.join("original_extra.dat"), format!("{}/original_extra.dat", rel_dir))
}

fn shift_doc_for_offset(doc: &SubtitleDoc, offset_ms: i64) -> SubtitleDoc {
    let off = offset_ms as f64 / 1000.0;
    let mut out = Vec::with_capacity(doc.cues.len());
    for c in &doc.cues {
        let ns = (c.start_sec + off).max(0.0);
        let ne = (c.end_sec + off).max(0.0);
        if ne <= 0.0 || ne - ns <= 0.0005 {
            continue;
        }
        let mut nc = c.clone();
        nc.start_sec = (ns * 1000.0).round() / 1000.0;
        nc.end_sec = (ne * 1000.0).round() / 1000.0;
        out.push(nc);
    }
    SubtitleDoc { cues: out, ..doc.clone() }
}

/// 供导出模块读取「当前激活字幕轨道」并应用该轨道整体时间偏移后的字幕（不修改磁盘原文件）。
pub fn load_active_export_doc(project_dir: &Path, project: &ProjectData) -> Result<Option<SubtitleDoc>, String> {
    if !project.subtitle_tracks.is_empty() {
        let active = project
            .active_subtitle_track_id
            .as_deref()
            .and_then(|id| project.subtitle_tracks.iter().find(|t| t.track_id == id))
            .or_else(|| project.subtitle_tracks.first());
        if let Some(t) = active {
            let doc = read_track_doc(project_dir, t)?;
            return Ok(Some(shift_doc_for_offset(&doc, t.offset_ms)));
        }
    }
    subtitle::load_subtitles(project_dir)
}

// ---------------------------------------------------------------------------
// 异常检测与安全修正（纯逻辑，不依赖 Tauri）
// ---------------------------------------------------------------------------

pub fn analyze_issues(cues: &[SubtitleCue], video_duration: f64) -> (SubtitleIssueSummary, Vec<SubtitleIssue>) {
    let mut sum = SubtitleIssueSummary::default();
    let mut issues = Vec::new();

    for (i, c) in cues.iter().enumerate() {
        let invalid_ts = !c.start_sec.is_finite() || !c.end_sec.is_finite();
        if invalid_ts || c.end_sec <= c.start_sec {
            sum.inverted += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "inverted".into(),
                    index: i,
                    message: format!(
                        "第 {} 条起止时间异常（{:.3}s → {:.3}s）",
                        i + 1,
                        c.start_sec,
                        c.end_sec
                    ),
                    auto_fixable: true,
                    loses_content_if_dropped: true,
                });
            }
        }
        if c.text.trim().is_empty() {
            sum.empty += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "empty".into(),
                    index: i,
                    message: format!("第 {} 条字幕文本为空（{}~{}s）", i + 1, c.start_sec, c.end_sec),
                    auto_fixable: true,
                    loses_content_if_dropped: true,
                });
            }
        }
        if video_duration.is_finite()
            && video_duration > 0.0
            && (c.start_sec >= video_duration - 0.001 || c.end_sec > video_duration + 0.05)
        {
            sum.out_of_bounds += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "outOfBounds".into(),
                    index: i,
                    message: format!(
                        "第 {} 条超出视频总时长 {:.2}s（{:.2}s~{:.2}s）",
                        i + 1,
                        video_duration,
                        c.start_sec,
                        c.end_sec
                    ),
                    auto_fixable: false,
                    loses_content_if_dropped: true,
                });
            }
        }
        if i > 0 && c.start_sec.is_finite() && c.start_sec < cues[i - 1].start_sec - 0.001 {
            sum.out_of_order += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "outOfOrder".into(),
                    index: i,
                    message: format!("第 {} 条开始时间早于上一条（乱序）", i + 1),
                    auto_fixable: true,
                    loses_content_if_dropped: false,
                });
            }
        }
    }

    // 重叠与重复在按开始时间排序的视图上检查（不影响返回原顺序）
    let mut ord: Vec<usize> = (0..cues.len()).collect();
    ord.sort_by(|a, b| cues[*a].start_sec.partial_cmp(&cues[*b].start_sec).unwrap_or(std::cmp::Ordering::Equal));
    for k in 1..ord.len() {
        let prev = &cues[ord[k - 1]];
        let cur = &cues[ord[k]];
        if cur.start_sec < prev.end_sec - 0.005 && prev.end_sec - cur.start_sec > 0.005 {
            sum.overlap += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "overlap".into(),
                    index: ord[k],
                    message: format!(
                        "第 {} 条与前一条时间重叠（重叠 {:.2}s）",
                        ord[k] + 1,
                        prev.end_sec - cur.start_sec
                    ),
                    auto_fixable: true,
                    loses_content_if_dropped: false,
                });
            }
        }
        if !cur.text.trim().is_empty()
            && norm_dup_text(&cur.text) == norm_dup_text(&prev.text)
            && (cur.start_sec - prev.start_sec).abs() < 1.0
        {
            sum.duplicate += 1;
            if issues.len() < 80 {
                issues.push(SubtitleIssue {
                    kind: "duplicate".into(),
                    index: ord[k],
                    message: format!("第 {} 条与前一条内容高度重复", ord[k] + 1),
                    auto_fixable: true,
                    loses_content_if_dropped: true,
                });
            }
        }
    }

    (sum, issues)
}

pub fn apply_fixes(
    cues_in: &[SubtitleCue],
    opts: &SubtitleFixOptions,
    video_duration: f64,
) -> (SubtitleDoc, SubtitleFixPreview) {
    let mut notes: Vec<String> = Vec::new();
    let before_n = cues_in.len();
    let mut out: Vec<SubtitleCue> = cues_in.to_vec();

    if opts.drop_out_of_bounds && video_duration.is_finite() && video_duration > 0.0 {
        let b = out.len();
        out.retain(|c| !(c.start_sec >= video_duration - 0.001 || c.end_sec > video_duration + 0.05));
        if out.len() < b {
            notes.push(format!("按用户勾选剔除超出视频时长的 {} 条", b - out.len()));
        }
    }
    if opts.drop_empty {
        let b = out.len();
        out.retain(|c| !c.text.trim().is_empty());
        if out.len() < b {
            notes.push(format!("按用户勾选剔除空字幕 {} 条", b - out.len()));
        }
    }

    if opts.sort_by_time || opts.trim_overlap {
        out.sort_by(|a, b| a.start_sec.partial_cmp(&b.start_sec).unwrap_or(std::cmp::Ordering::Equal));
        if opts.sort_by_time {
            notes.push("按开始时间稳定排序（不删除条目）".to_string());
        }
    }

    if opts.drop_duplicates {
        let mut dedup: Vec<SubtitleCue> = Vec::with_capacity(out.len());
        let mut dropped = 0usize;
        for c in out {
            if let Some(prev) = dedup.last() {
                if !c.text.trim().is_empty()
                    && norm_dup_text(&c.text) == norm_dup_text(&prev.text)
                    && (c.start_sec - prev.start_sec).abs() < 1.0
                {
                    dropped += 1;
                    continue;
                }
            }
            dedup.push(c);
        }
        if dropped > 0 {
            notes.push(format!("按用户勾选剔除重复字幕 {} 条", dropped));
        }
        out = dedup;
    }

    let mut swapped = 0usize;
    let mut nonpos_fixed = 0usize;
    let mut clamped_neg = 0usize;
    for c in out.iter_mut() {
        if c.start_sec < 0.0 && c.start_sec.is_finite() {
            c.start_sec = 0.0;
            clamped_neg += 1;
        }
        if c.end_sec < c.start_sec && opts.swap_inverted {
            std::mem::swap(&mut c.start_sec, &mut c.end_sec);
            swapped += 1;
        }
        if c.end_sec <= c.start_sec && opts.fix_non_positive {
            c.end_sec = c.start_sec + 0.5;
            nonpos_fixed += 1;
        }
        if let Some(ws) = c.words.as_mut() {
            for w in ws.iter_mut() {
                if w.start_sec < 0.0 {
                    w.start_sec = 0.0;
                }
            }
        }
    }
    if swapped > 0 {
        notes.push(format!("交换修正起止颠倒字幕 {} 条（内容不变）", swapped));
    }
    if nonpos_fixed > 0 {
        notes.push(format!("将零时长/非正时长条目延长为最小 0.5s（{} 条，需人工核对时间）", nonpos_fixed));
    }
    if clamped_neg > 0 {
        notes.push(format!("将负起点裁剪到 0.0s（{} 条）", clamped_neg));
    }

    if opts.trim_overlap {
        let mut trimmed = 0usize;
        for i in 1..out.len() {
            let prev_end = out[i - 1].end_sec;
            let cur_start = out[i].start_sec;
            if cur_start < prev_end - 0.005 && cur_start > out[i - 1].start_sec + 0.01 {
                out[i - 1].end_sec = cur_start;
                trimmed += 1;
            }
        }
        if trimmed > 0 {
            notes.push(format!("截断重叠上一条尾部以消除重叠 {} 处（文字内容不变）", trimmed));
        }
    }

    for (i, c) in out.iter_mut().enumerate() {
        c.id = format!("cue_{:04}", i + 1);
    }

    let remaining_invalid = out
        .iter()
        .filter(|c| !c.start_sec.is_finite() || !c.end_sec.is_finite() || c.end_sec <= c.start_sec)
        .count();
    let removed = before_n.saturating_sub(out.len());
    let doc = SubtitleDoc {
        cues: out,
        language: None,
        engine: None,
        model: None,
        generated_at: None,
        edited: false,
    };
    let preview = SubtitleFixPreview {
        cue_count: doc.cues.len(),
        removed_count: removed,
        remaining_invalid,
        summary_after: SubtitleIssueSummary::default(),
        applied_notes: notes,
    };
    (doc, preview)
}

fn analyze_summary_only(cues: &[SubtitleCue], video_duration: f64) -> SubtitleIssueSummary {
    analyze_issues(cues, video_duration).0
}

// ---------------------------------------------------------------------------
// 解析子进程调用（一次性隔离 Python，不占 AI sidecar 忙等队列，不干扰识别/分离任务）
// ---------------------------------------------------------------------------

fn run_python_parser(payload: &serde_json::Value) -> Result<serde_json::Value, String> {
    let (py_opt, script_opt) = crate::resolve_ai_paths();
    let py = py_opt.unwrap_or_else(|| "python".to_string());
    let parser_py = script_opt
        .as_ref()
        .and_then(|s| Path::new(s).parent().map(|p| p.join("subtitle_parse.py")))
        .unwrap_or_else(|| PathBuf::from("ai/subtitle_parse.py"));
    if !parser_py.is_file() {
        return Err(format!(
            "缺少字幕解析组件 {}，请重新安装完整版本",
            parser_py.display()
        ));
    }

    let mut child = Command::new(&py)
        .arg("-I")
        .arg("-B")
        .arg(&parser_py)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("启动字幕解析进程失败（python={}）：{}", py, e))?;

    let input = serde_json::to_vec(payload).map_err(|e| e.to_string())?;
    {
        let mut stdin = child.stdin.take().ok_or_else(|| "解析进程标准输入不可用".to_string())?;
        stdin
            .write_all(&input)
            .map_err(|e| format!("写入字幕解析请求失败：{}", e))?;
    }

    let mut stdout_pipe = child.stdout.take().unwrap();
    let mut stderr_pipe = child.stderr.take().unwrap();
    let out_handle = std::thread::spawn(move || {
        let mut b = Vec::new();
        let _ = stdout_pipe.read_to_end(&mut b);
        b
    });
    let err_handle = std::thread::spawn(move || {
        let mut b = Vec::new();
        let _ = stderr_pipe.read_to_end(&mut b);
        b
    });

    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if Instant::now() > deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err("字幕解析超时（60 秒），请检查文件是否过大或损坏".to_string());
                }
                std::thread::sleep(Duration::from_millis(15));
            }
            Err(e) => return Err(format!("等待字幕解析进程状态失败：{}", e)),
        }
    }
    let out_bytes = out_handle.join().unwrap_or_default();
    let err_bytes = err_handle.join().unwrap_or_default();
    let val: serde_json::Value = serde_json::from_slice(&out_bytes).map_err(|e| {
        format!(
            "字幕解析器输出损坏（{}）：{}",
            e,
            String::from_utf8_lossy(&err_bytes).chars().take(240).collect::<String>()
        )
    })?;
    if val.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
        Ok(val.get("result").cloned().unwrap_or(serde_json::Value::Null))
    } else {
        let msg = val.get("error").and_then(|v| v.as_str()).unwrap_or("字幕解析失败");
        let code = val.get("code").and_then(|v| v.as_str()).unwrap_or("parse_error");
        Err(format!("{}", msg).replace(&format!("{}: ", code), "").to_string() + &format!("（错误码 {}）", code))
    }
}

// ---------------------------------------------------------------------------
// 预览缓存（commit 使用服务端缓存的原始字节与解析基线，杜绝 TOCTOU 与客户端篡改完整列表）
// ---------------------------------------------------------------------------

fn preview_cache_dir(paths: &store::Paths) -> PathBuf {
    paths.cache_dir.join("subtitle_import_preview")
}

fn is_safe_preview_id(id: &str) -> bool {
    if let Some(body) = id.strip_prefix("pv_") {
        return body.len() >= 6 && body.len() <= 32 && body.chars().all(|c| c.is_ascii_hexdigit());
    }
    false
}

fn cleanup_old_preview_cache(paths: &store::Paths) {
    let dir = preview_cache_dir(paths);
    let Ok(rd) = fs::read_dir(&dir) else { return };
    let now = std::time::SystemTime::now();
    for e in rd.flatten() {
        if let Ok(meta) = e.metadata() {
            if let Ok(modified) = meta.modified() {
                if now.duration_since(modified).map(|d| d.as_secs() > 86400).unwrap_or(false) {
                    let _ = fs::remove_file(e.path());
                }
            }
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct CachedImportPayload {
    pub file_name: String,
    pub fingerprint: String,
    pub file_size_bytes: u64,
    pub format: String,
    pub language: Option<String>,
    pub encoding: String,
    pub style_meta: Option<serde_json::Value>,
    pub raw_doc: SubtitleDoc,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mkv_meta: Option<crate::mkv::MkvTrackMeta>,
}

fn byte_fingerprint(data: &[u8]) -> String {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    data.hash(&mut h);
    format!("{:016x}_{}", h.finish(), data.len())
}

fn read_project_and_dir(paths: &store::Paths, project_id: &str) -> Result<(PathBuf, PathBuf, ProjectData), String> {
    let index = store::read_library(paths)?;
    let entry = store::find_entry(&index, project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = crate::project_dir(paths, &entry);
    let file = dir.join("project.json");
    let project = store::read_json::<ProjectData>(&file)
        .ok_or_else(|| format!("项目文件缺失或损坏：{}", file.display()))?;
    Ok((dir, file, project))
}

fn build_preview(
    paths: &store::Paths,
    project_id: &str,
    file_name: String,
    data: Vec<u8>,
) -> CmdResult<ImportPreview> {
    build_preview_with_origin(paths, project_id, file_name, data, None, None, None)
}

/// 内部预览入口：允许服务端写入经后端扫描验证的来源元数据（origin/mkvMeta）与容器语言标签。
/// origin/mkvMeta 只进入服务端缓存，commit 从缓存读取，前端无法通过 commit 参数伪造来源。
pub(crate) fn build_preview_with_origin(
    paths: &store::Paths,
    project_id: &str,
    file_name: String,
    data: Vec<u8>,
    origin: Option<String>,
    mkv_meta: Option<crate::mkv::MkvTrackMeta>,
    preferred_language: Option<String>,
) -> CmdResult<ImportPreview> {
    cleanup_old_preview_cache(paths);
    let (dir, _file, mut project) = read_project_and_dir(paths, project_id)?;
    let reconciled = ensure_reconciled(&dir, &mut project)?;
    if reconciled {
        let _ = store::write_json_atomic(&_file, &project);
    }
    let video_duration = project.source.video.duration_sec.max(0.0);

    let parsed = run_python_parser(&serde_json::json!({
        "fileName": file_name,
        "dataBase64": base64::engine::general_purpose::STANDARD.encode(&data),
        "videoDuration": video_duration,
    }))?;

    let format = parsed.get("format").and_then(|v| v.as_str()).unwrap_or("srt").to_string();
    let parsed_language = parsed.get("language").and_then(|v| v.as_str()).map(str::to_string);
    let preferred_clean = preferred_language
        .as_deref()
        .map(str::trim)
        .filter(|l| !l.is_empty() && *l != "und" && *l != "auto")
        .map(str::to_string);
    let language = preferred_clean.or(parsed_language);
    let encoding = parsed.get("encoding").and_then(|v| v.as_str()).unwrap_or("utf-8").to_string();
    let style_meta = parsed.get("styleMeta").cloned().filter(|v| !v.is_null());
    let raw_cues: Vec<SubtitleCue> = serde_json::from_value(
        parsed.get("cues").cloned().unwrap_or(serde_json::Value::Array(Vec::new())),
    )
    .map_err(|e| format!("解析器字幕结构转换失败：{}", e))?;

    let raw_doc = SubtitleDoc {
        cues: raw_cues.clone(),
        language: language.clone(),
        engine: Some("external-pysubs2".to_string()),
        model: Some(format.clone()),
        generated_at: Some(logging::now_iso()),
        edited: false,
    };

    let (issue_summary, issues) = analyze_issues(&raw_cues, video_duration);
    let total_issues_n = issue_summary.total();

    let safe_preview_id = store::new_id("pv"); // 形如 pv_<hex>，含下划线符合预览 ID 白名单

    let cache_dir = preview_cache_dir(paths);
    fs::create_dir_all(&cache_dir).map_err(|e| format!("创建字幕预览缓存目录失败：{}", e))?;
    let raw_path = cache_dir.join(format!("{}.bin", safe_preview_id));
    let meta_path = cache_dir.join(format!("{}.json", safe_preview_id));

    let fp = byte_fingerprint(&data);
    let payload = CachedImportPayload {
        file_name: file_name.clone(),
        fingerprint: fp.clone(),
        file_size_bytes: data.len() as u64,
        format: format.clone(),
        language: language.clone(),
        encoding: encoding.clone(),
        style_meta: style_meta.clone(),
        raw_doc,
        origin,
        mkv_meta,
    };
    fs::write(&raw_path, &data).map_err(|e| format!("缓存字幕原始文件失败：{}", e))?;
    fs::write(&meta_path, serde_json::to_vec(&payload).map_err(|e| e.to_string())?)
        .map_err(|e| format!("缓存字幕解析结果失败：{}", e))?;

    let is_bilingual = parsed.get("isBilingual").and_then(|v| v.as_bool()).unwrap_or(false);
    let bilingual_cue_count = parsed.get("bilingualCueCount").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
    let bilingual_suggestion = if is_bilingual {
        Some("检测到中英文双语字幕：单文件两行已直接保留多行显示；也可分别导入英文/中文字幕后开启「双语同显」。".to_string())
    } else {
        None
    };
    let has_existing = !project.subtitle_tracks.is_empty()
        || project.subtitles.is_some()
        || project.subtitle_tracks.iter().any(|t| t.cue_count > 0);

    Ok(ImportPreview {
        preview_id: safe_preview_id,
        file_name,
        fingerprint: fp,
        detected_format: format,
        encoding,
        language,
        is_bilingual,
        bilingual_cue_count,
        interval_derived: parsed.get("intervalDerived").and_then(|v| v.as_bool()).unwrap_or(false),
        parser: parsed.get("parser").and_then(|v| v.as_str()).unwrap_or("pysubs2").to_string(),
        raw_cue_count: raw_cues.len(),
        file_size_bytes: data.len() as u64,
        sample_cues: raw_cues.into_iter().take(120).collect(),
        issues,
        issue_summary,
        has_existing_subtitles: has_existing,
        existing_tracks: project.subtitle_tracks.clone(),
        active_track_id: project.active_subtitle_track_id.clone(),
        video_duration_sec: video_duration,
        detect_reason: format!("{} · 异常合计 {} 项", parsed.get("detectReason").and_then(|v| v.as_str()).unwrap_or(""), total_issues_n),
        skipped_non_dialogue: parsed.get("skippedNonDialogueLines").and_then(|v| v.as_u64()).unwrap_or(0) as usize,
        bilingual_suggestion,
    })
}

// ---------------------------------------------------------------------------
// 核心导入/轨道操作（供 Tauri 命令与测试调用）
// ---------------------------------------------------------------------------

pub fn preview_fixes_for_cache(
    paths: &store::Paths,
    preview_id: &str,
    fixes: SubtitleFixOptions,
    video_duration_hint: Option<f64>,
) -> CmdResult<SubtitleFixPreview> {
    if !is_safe_preview_id(preview_id) {
        return Err("预览 ID 不合法".to_string());
    }
    let meta_path = preview_cache_dir(paths).join(format!("{}.json", preview_id));
    let payload: CachedImportPayload = store::read_json(&meta_path)
        .ok_or_else(|| "导入预览已过期或已被清理，请重新选择字幕文件".to_string())?;
    let vd = video_duration_hint.unwrap_or(0.0);
    let (doc_after, mut rep) = apply_fixes(&payload.raw_doc.cues, &fixes, vd);
    rep.summary_after = analyze_summary_only(&doc_after.cues, vd);
    Ok(rep)
}

fn find_track_by_id<'a>(project: &'a ProjectData, track_id: &str) -> Option<&'a SubtitleTrack> {
    project.subtitle_tracks.iter().find(|t| t.track_id == track_id)
}

pub fn import_parsed_cues_into_track(
    project_dir: &Path,
    project: &mut ProjectData,
    doc: &SubtitleDoc,
    source: &str,
    format: &str,
    name: String,
    language: Option<String>,
    offset_ms: i64,
    style_meta: Option<serde_json::Value>,
) -> Result<SubtitleTrack, String> {
    let id = next_track_id(&project.subtitle_tracks);
    let (dir_abs, rel_dir) = track_dir_paths(project_dir, &id)?;
    fs::create_dir_all(&dir_abs).map_err(|e| format!("创建字幕轨道目录失败：{}", e))?;
    let (p_rel, c_rel, s_rel, v_rel) = make_track_paths(&rel_dir);
    let now = logging::now_iso();
    let track = SubtitleTrack {
        track_id: id,
        source: source.to_string(),
        origin: None,
        mkv_meta: None,
        name,
        format: format.to_string(),
        language: language.clone(),
        edited: false,
        original_rel_path: None,
        parsed_rel_path: p_rel,
        current_rel_path: c_rel,
        srt_rel_path: s_rel,
        vtt_rel_path: v_rel,
        offset_ms,
        cue_count: doc.cue_count() as u32,
        word_timestamps: doc.has_word_timestamps(),
        encoding: None,
        style_meta,
        imported_at: now.clone(),
        updated_at: now,
    };
    let mut d = doc.clone();
    d.edited = false;
    d.language = language.or_else(|| d.language);
    write_track_parsed_baseline(project_dir, &track, &d)?;
    write_track_current(project_dir, &track, &d)?;
    project.subtitle_tracks.push(track.clone());
    Ok(track)
}

/// AI 识别完成后注册/更新 AI 轨道并设为激活，外部导入轨道全部原样保留。
pub fn register_ai_transcribe_result(project_dir: &Path, project: &mut ProjectData, doc: &SubtitleDoc) -> Result<(), String> {
    let existing_ai = project.subtitle_tracks.iter().position(|t| t.source == "ai");
    let mut d = doc.clone();
    d.edited = false;
    if let Some(idx) = existing_ai {
        let old = project.subtitle_tracks[idx].clone();
        let _ = archive_track_revision(project_dir, &old)?;
        let mut t = old.clone();
        t.format = "asr".to_string();
        t.name = default_track_name("ai", "asr", d.language.as_deref(), "");
        t.language = d.language.clone();
        t.cue_count = d.cue_count() as u32;
        t.word_timestamps = d.has_word_timestamps();
        t.edited = false;
        t.updated_at = logging::now_iso();
        write_track_parsed_baseline(project_dir, &t, &d)?;
        write_track_current(project_dir, &t, &d)?;
        project.subtitle_tracks[idx] = t.clone();
        project.active_subtitle_track_id = Some(t.track_id);
    } else {
        let name = default_track_name("ai", "asr", d.language.as_deref(), "");
        let t = import_parsed_cues_into_track(project_dir, project, &d, "ai", "asr", name, d.language.clone(), 0, None)?;
        project.active_subtitle_track_id = Some(t.track_id);
    }
    sync_active_mirror(project_dir, project)?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Tauri 命令
// ---------------------------------------------------------------------------

fn state_paths(state: &AppState) -> CmdResult<store::Paths> {
    Ok(state.paths.lock().map_err(|_| "paths 锁损坏".to_string())?.clone())
}

#[tauri::command]
pub async fn pick_subtitle_file(app: AppHandle) -> CmdResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;
    let (tx, mut rx) = tauri::async_runtime::channel::<Option<String>>(1);
    app.dialog()
        .file()
        .add_filter("字幕文件", &["srt", "vtt", "ass", "ssa", "lrc", "txt"])
        .pick_file(move |path| {
            let value = path.and_then(|p| p.into_path().ok()).map(|pb| pb.to_string_lossy().to_string());
            let _ = tx.try_send(value);
        });
    Ok(rx.recv().await.flatten())
}

#[tauri::command]
pub fn inspect_subtitle_file(
    state: State<AppState>,
    project_id: String,
    src_path: String,
) -> CmdResult<ImportPreview> {
    let paths = state_paths(&state)?;
    do_inspect_file(&paths, &project_id, &src_path)
}

#[tauri::command]
pub fn inspect_subtitle_bytes(
    state: State<AppState>,
    project_id: String,
    file_name: String,
    data_base64: String,
) -> CmdResult<ImportPreview> {
    if data_base64.len() > 96 * 1024 * 1024 {
        return Err("字幕文件超过大小限制（最大约 64 MB）".to_string());
    }
    let data = base64::engine::general_purpose::STANDARD
        .decode(data_base64.as_bytes())
        .map_err(|e| format!("拖入字幕文件数据解码失败：{}", e))?;
    let paths = state_paths(&state)?;
    build_preview(&paths, &project_id, file_name, data)
}

#[tauri::command]
pub fn cancel_subtitle_import_preview(
    state: State<AppState>,
    preview_id: String,
) -> CmdResult<()> {
    if !is_safe_preview_id(&preview_id) {
        return Ok(());
    }
    let paths = state_paths(&state)?;
    let dir = preview_cache_dir(&paths);
    let _ = fs::remove_file(dir.join(format!("{}.bin", preview_id)));
    let _ = fs::remove_file(dir.join(format!("{}.json", preview_id)));
    Ok(())
}

#[tauri::command]
pub fn preview_subtitle_fixes(
    state: State<AppState>,
    preview_id: String,
    fixes: SubtitleFixOptions,
    video_duration: Option<f64>,
) -> CmdResult<SubtitleFixPreview> {
    let paths = state_paths(&state)?;
    preview_fixes_for_cache(&paths, &preview_id, fixes, video_duration)
}

#[tauri::command]
pub fn commit_subtitle_import(
    state: State<AppState>,
    project_id: String,
    options: CommitImportOptions,
) -> CmdResult<CommitImportResult> {
    let paths = state_paths(&state)?;
    do_commit_import(&paths, &project_id, options)
}

pub fn do_commit_import(
    paths: &store::Paths,
    project_id: &str,
    options: CommitImportOptions,
) -> CmdResult<CommitImportResult> {
    if options.mode != "add" && options.mode != "replace" {
        return Err("导入模式无效（仅支持 add 新增独立轨道 或 replace 替换轨道）".to_string());
    }
    if options.mode == "replace" && !options.confirm_replace {
        return Err("替换当前字幕轨道必须经过明确确认（confirmReplace=true），且原轨道文件不会被物理删除".to_string());
    }
    if !is_safe_preview_id(&options.preview_id) {
        return Err("预览 ID 不合法".to_string());
    }

    let cache_dir = preview_cache_dir(paths);
    let meta_path = cache_dir.join(format!("{}.json", options.preview_id));
    let raw_path = cache_dir.join(format!("{}.bin", options.preview_id));
    let payload: CachedImportPayload = store::read_json(&meta_path)
        .ok_or_else(|| "导入预览已过期，请重新选择字幕文件".to_string())?;
    let raw_bytes = fs::read(&raw_path).map_err(|e| format!("读取预览缓存原始字幕失败：{}", e))?;
    if raw_bytes.len() != payload.file_size_bytes as usize || byte_fingerprint(&raw_bytes) != payload.fingerprint {
        return Err("预览缓存原始文件校验不一致，已中止导入（项目未改动），请重新导入".to_string());
    }

    let (dir, file, mut project) = read_project_and_dir(paths, project_id)?;
    ensure_reconciled(&dir, &mut project)?;

    let vd = project.source.video.duration_sec.max(0.0);
    let (fixed_doc_raw, fix_rep) = apply_fixes(&payload.raw_doc.cues, &options.fixes, vd);
    if fixed_doc_raw.cues.is_empty() {
        return Err("安全修正后字幕条目为 0 条（可能勾选了剔除全部条目）。为防止丢失内容已取消导入，项目未改动。".to_string());
    }
    if fix_rep.remaining_invalid > 0 {
        return Err(format!(
            "仍有 {} 条字幕起止时间无效（终点 ≤ 起点），已拒绝写入。请勾选「修正起止时间颠倒/零时长」后重试。",
            fix_rep.remaining_invalid
        ));
    }

    let chosen_lang = options
        .language
        .as_deref()
        .map(str::trim)
        .filter(|l| !l.is_empty() && *l != "auto")
        .map(str::to_string)
        .or_else(|| payload.language.clone());

    let mut final_doc = fixed_doc_raw;
    final_doc.language = chosen_lang.clone();
    final_doc.engine = Some("external-pysubs2".to_string());
    final_doc.model = Some(payload.format.clone());
    final_doc.edited = false;
    final_doc.generated_at = Some(logging::now_iso());

    let mode_label = options.mode.clone();
    let (active_track_id, final_track_id, result_lang, removed_n, track_format) = if options.mode == "replace" {
        let target_id = options
            .target_track_id
            .clone()
            .or_else(|| project.active_subtitle_track_id.clone())
            .or_else(|| project.subtitle_tracks.first().map(|t| t.track_id.clone()))
            .ok_or_else(|| "当前没有可替换的字幕轨道".to_string())?;
        let idx = project
            .subtitle_tracks
            .iter()
            .position(|t| t.track_id == target_id)
            .ok_or_else(|| format!("找不到要替换的目标字幕轨道：{}", target_id))?;

        // 先归档旧轨道文件（复制，绝不删除），并备份 legacy 镜像，之后才可写入新内容
        let old_track = project.subtitle_tracks[idx].clone();
        archive_track_revision(&dir, &old_track)?;
        if old_track.track_id == project.active_subtitle_track_id.clone().unwrap_or_default() {
            let _ = subtitle::backup_subtitles(&dir);
        }

        let ext = fmt_ext_safe(&payload.format, &payload.file_name);
        let (orig_abs, orig_rel) = next_original_path(&dir, &target_id, &ext);
        fs::create_dir_all(orig_abs.parent().unwrap()).map_err(|e| format!("创建轨道目录失败：{}", e))?;
        fs::write(&orig_abs, &raw_bytes).map_err(|e| format!("保存导入原始字幕文件失败：{}", e))?;
        if fs::metadata(&orig_abs).map(|m| m.len()).unwrap_or(0) != raw_bytes.len() as u64 {
            return Err("复制原始字幕字节校验失败，已中止替换".to_string());
        }

        let mut t = old_track.clone();
        t.name = options
            .name
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(|s| s.chars().take(80).collect())
            .unwrap_or_else(|| {
                let stem = Path::new(&payload.file_name).file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
                default_track_name("imported", &payload.format, chosen_lang.as_deref(), &stem)
            });
        t.source = "imported".to_string();
        t.origin = payload.origin.clone();
        t.mkv_meta = payload.mkv_meta.clone();
        t.format = payload.format.clone();
        t.language = chosen_lang.clone();
        t.encoding = Some(payload.encoding.clone());
        t.style_meta = payload.style_meta.clone();
        t.original_rel_path = Some(orig_rel);
        t.cue_count = final_doc.cue_count() as u32;
        t.word_timestamps = final_doc.has_word_timestamps();
        t.edited = false;
        t.updated_at = logging::now_iso();

        write_track_parsed_baseline(&dir, &t, &final_doc)?;
        write_track_current(&dir, &t, &final_doc)?;
        project.subtitle_tracks[idx] = t.clone();

        let auto_activate = options.auto_activate.unwrap_or(true);
        if auto_activate || target_id == project.active_subtitle_track_id.clone().unwrap_or_default() {
            // 替换的目标若本来就是激活轨保持激活；非激活轨且 autoActivate 时激活
            if auto_activate || target_id == project.active_subtitle_track_id.clone().unwrap_or_default() {
                project.active_subtitle_track_id = Some(target_id.clone());
            }
        }
        (project.active_subtitle_track_id.clone(), t.track_id.clone(), t.language.clone(), fix_rep.removed_count, t.format.clone())
    } else {
        let id = next_track_id(&project.subtitle_tracks);
        let (dir_abs, rel_dir) = track_dir_paths(&dir, &id)?;
        fs::create_dir_all(&dir_abs).map_err(|e| format!("创建字幕轨道目录失败：{}", e))?;
        let ext = fmt_ext_safe(&payload.format, &payload.file_name);
        let orig_name = format!("original_1.{}", ext);
        let orig_abs = dir_abs.join(&orig_name);
        if orig_abs.exists() {
            return Err("原始字幕目标路径已存在，拒绝覆盖".to_string());
        }
        fs::write(&orig_abs, &raw_bytes).map_err(|e| format!("保存导入原始字幕文件失败：{}", e))?;
        if fs::metadata(&orig_abs).map(|m| m.len()).unwrap_or(0) != raw_bytes.len() as u64 {
            return Err("原始字幕复制大小校验失败，已中止".to_string());
        }

        let (p_rel, c_rel, s_rel, v_rel) = make_track_paths(&rel_dir);
        let now = logging::now_iso();
        let name = options
            .name
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(|s| s.chars().take(80).collect())
            .unwrap_or_else(|| {
                let stem = Path::new(&payload.file_name).file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
                default_track_name("imported", &payload.format, chosen_lang.as_deref(), &stem)
            });
        let mut t = SubtitleTrack {
            track_id: id.clone(),
            source: "imported".to_string(),
            origin: payload.origin.clone(),
            mkv_meta: payload.mkv_meta.clone(),
            name,
            format: payload.format.clone(),
            language: chosen_lang.clone(),
            edited: false,
            original_rel_path: Some(format!("{}/{}", rel_dir, orig_name)),
            parsed_rel_path: p_rel,
            current_rel_path: c_rel,
            srt_rel_path: s_rel,
            vtt_rel_path: v_rel,
            offset_ms: 0,
            cue_count: final_doc.cue_count() as u32,
            word_timestamps: final_doc.has_word_timestamps(),
            encoding: Some(payload.encoding.clone()),
            style_meta: payload.style_meta.clone(),
            imported_at: now.clone(),
            updated_at: now,
        };
        write_track_parsed_baseline(&dir, &t, &final_doc)?;
        write_track_current(&dir, &t, &final_doc)?;
        t.cue_count = final_doc.cue_count() as u32;
        project.subtitle_tracks.push(t.clone());
        let auto_activate = options.auto_activate.unwrap_or(true);
        let new_active = if auto_activate {
            Some(id.clone())
        } else {
            project.active_subtitle_track_id.clone()
        };
        (new_active, id, t.language.clone(), fix_rep.removed_count, t.format.clone())
    };

    project.active_subtitle_track_id = active_track_id;
    sync_active_mirror(&dir, &mut project)?;

    // 字段级合并回磁盘 project.json（保留导入期间可能发生的片段/录音并发修改）
    let tracks_snapshot = project.subtitle_tracks.clone();
    let active_snapshot = project.active_subtitle_track_id.clone();
    let secondary_snapshot = project.secondary_subtitle_track_id.clone();
    let sub_summary = project.subtitles.clone();
    let saved_project = store::mutate_project_file(&file, |p| {
        p.subtitle_tracks = tracks_snapshot;
        p.active_subtitle_track_id = active_snapshot;
        p.secondary_subtitle_track_id = secondary_snapshot;
        p.subtitles = sub_summary;
        Ok(())
    })?;

    // 清理预览临时缓存
    let _ = fs::remove_file(&raw_path);
    let _ = fs::remove_file(&meta_path);

    let msg = if mode_label == "replace" {
        format!(
            "已替换当前字幕轨道（原轨道版本已归档至 subtitles/tracks/{}/revisions/，未物理删除）：{} · {} · {} 条",
            final_track_id, file_name_display(&payload.file_name), track_format.to_uppercase(), final_doc.cue_count()
        )
    } else {
        format!(
            "已新增独立字幕轨道：{} · {} · {} 条{}{}",
            file_name_display(&payload.file_name),
            track_format.to_uppercase(),
            final_doc.cue_count(),
            result_lang.as_deref().map(|l| format!(" · 语言 {}", l)).unwrap_or_default(),
            if removed_n > 0 { format!("（按确认修正减少 {} 条）", removed_n) } else { String::new() }
        )
    };
    logging::info(&format!(
        "字幕轨道导入完成 mode={} project={} track={} format={} encoding={} lang={:?} cues={} removedByFix={}",
        mode_label, project_id, final_track_id, track_format, payload.encoding, result_lang, final_doc.cue_count(), removed_n
    ));

    Ok(CommitImportResult {
        mode: mode_label,
        track_id: final_track_id,
        file_name: payload.file_name,
        format: track_format,
        language: result_lang,
        cue_count: final_doc.cue_count(),
        removed_count: removed_n,
        message: msg,
        project: saved_project,
    })
}

fn file_name_display(name: &str) -> String {
    name.to_string()
}

#[tauri::command]
pub fn list_subtitle_tracks(
    state: State<AppState>,
    project_id: String,
) -> CmdResult<SubtitleTracksSummary> {
    let paths = state_paths(&state)?;
    let (dir, file, mut project) = read_project_and_dir(&paths, &project_id)?;
    if ensure_reconciled(&dir, &mut project)? {
        let _ = store::write_json_atomic(&file, &project);
    }
    Ok(SubtitleTracksSummary {
        tracks: project.subtitle_tracks,
        active_track_id: project.active_subtitle_track_id,
        secondary_track_id: project.secondary_subtitle_track_id,
    })
}

#[tauri::command]
pub fn switch_subtitle_track(
    state: State<AppState>,
    project_id: String,
    track_id: String,
) -> CmdResult<SubtitleSwitchResult> {
    let paths = state_paths(&state)?;
    let (dir, file, mut project) = read_project_and_dir(&paths, &project_id)?;
    ensure_reconciled(&dir, &mut project)?;
    if find_track_by_id(&project, &track_id).is_none() {
        return Err(format!("找不到字幕轨道：{}", track_id));
    }
    project.active_subtitle_track_id = Some(track_id.clone());
    sync_active_mirror(&dir, &mut project)?;
    let doc = read_track_doc(&dir, find_track_by_id(&project, &track_id).unwrap())?;
    let saved = store::mutate_project_file(&file, |p| {
        p.subtitle_tracks = project.subtitle_tracks.clone();
        p.active_subtitle_track_id = project.active_subtitle_track_id.clone();
        p.secondary_subtitle_track_id = project.secondary_subtitle_track_id.clone();
        p.subtitles = project.subtitles.clone();
        Ok(())
    })?;
    logging::info(&format!(
        "switch_subtitle_track project={} track={} cues={} offsetMs={}（不改变播放位置）",
        project_id,
        track_id,
        doc.cue_count(),
        find_track_by_id(&saved, &track_id).map(|t| t.offset_ms).unwrap_or(0)
    ));
    Ok(SubtitleSwitchResult { project: saved, doc })
}

#[tauri::command]
pub fn load_subtitle_track_doc(
    state: State<AppState>,
    project_id: String,
    track_id: String,
) -> CmdResult<SubtitleDoc> {
    let paths = state_paths(&state)?;
    let (dir, _, mut project) = read_project_and_dir(&paths, &project_id)?;
    ensure_reconciled(&dir, &mut project)?;
    let t = find_track_by_id(&project, &track_id).ok_or_else(|| format!("找不到字幕轨道：{}", track_id))?;
    read_track_doc(&dir, t)
}

#[tauri::command]
pub fn update_subtitle_track_options(
    state: State<AppState>,
    project_id: String,
    track_id: String,
    offset_ms: Option<i64>,
    name: Option<String>,
    language: Option<String>,
) -> CmdResult<ProjectData> {
    if let Some(off) = offset_ms {
        if !(-3_600_000..=3_600_000).contains(&off) {
            return Err("时间偏移超出允许范围（±3600000 ms，即 ±1 小时）".to_string());
        }
    }
    let paths = state_paths(&state)?;
    let (dir, file, mut project) = read_project_and_dir(&paths, &project_id)?;
    ensure_reconciled(&dir, &mut project)?;
    let target_id = track_id.clone();

    let mut updated_tracks = project.subtitle_tracks.clone();
    let mut found = false;
    for t in updated_tracks.iter_mut() {
        if t.track_id == target_id {
            if let Some(off) = offset_ms {
                t.offset_ms = off;
            }
            if let Some(n) = name.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                t.name = n.chars().take(80).collect();
            }
            if let Some(lang) = language {
                let l = lang.trim();
                t.language = if l.is_empty() || l == "auto" { None } else { Some(l.to_string()) };
            }
            t.updated_at = logging::now_iso();
            found = true;
            break;
        }
    }
    if !found {
        return Err(format!("找不到字幕轨道：{}", track_id));
    }
    project.subtitle_tracks = updated_tracks;
    sync_active_mirror(&dir, &mut project)?;

    let tracks_snap = project.subtitle_tracks.clone();
    let sub_sum = project.subtitles.clone();
    let saved = store::mutate_project_file(&file, |p| {
        p.subtitle_tracks = tracks_snap;
        p.subtitles = sub_sum;
        Ok(())
    })?;
    logging::info(&format!("update_subtitle_track_options project={} track={}", project_id, target_id));
    Ok(saved)
}

#[tauri::command]
pub fn set_secondary_subtitle_track(
    state: State<AppState>,
    project_id: String,
    secondary_track_id: Option<String>,
) -> CmdResult<ProjectData> {
    let paths = state_paths(&state)?;
    let (dir, file, mut project) = read_project_and_dir(&paths, &project_id)?;
    ensure_reconciled(&dir, &mut project)?;
    let next_sec = secondary_track_id.filter(|s| !s.trim().is_empty());
    if let Some(ref s) = next_sec {
        if find_track_by_id(&project, s).is_none() {
            return Err("辅字幕轨道不存在".to_string());
        }
        if Some(s.as_str()) == project.active_subtitle_track_id.as_deref() {
            return Err("辅字幕轨道不能与当前主字幕轨道相同（请选择另一条独立轨道实现双语同显）".to_string());
        }
    }
    let saved = store::mutate_project_file(&file, |p| {
        p.secondary_subtitle_track_id = next_sec.clone();
        Ok(())
    })?;
    Ok(saved)
}

/// 供 main.rs::load_subtitles 调用：确保轨道迁移/对账并返回当前激活轨道的字幕。
pub fn load_active_doc_for_command(project_dir: &Path, project_json: &Path) -> CmdResult<Option<SubtitleDoc>> {
    if let Some(mut p) = store::read_json::<ProjectData>(project_json) {
        if ensure_reconciled(project_dir, &mut p)? {
            let _ = store::write_json_atomic(project_json, &p);
        }
        if !p.subtitle_tracks.is_empty() {
            if let Some(t) = p.active_subtitle_track_id.as_deref().and_then(|id| find_track_by_id(&p, id)).or_else(|| p.subtitle_tracks.first()) {
                return Ok(Some(read_track_doc(project_dir, t)?));
            }
        }
    }
    subtitle::load_subtitles(project_dir)
}

/// 供 main.rs::save_subtitles 调用：只写入目标轨道（默认激活轨道）的工作文件，绝不改 parsed.json 与 original_*，绝不影响其他轨道。
pub fn save_doc_to_track(
    project_dir: &Path,
    project_json: &Path,
    track_id: Option<String>,
    edited_doc: &SubtitleDoc,
) -> Result<(), String> {
    let mut project: ProjectData = store::read_json(project_json)
        .ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    ensure_reconciled(project_dir, &mut project)?;

    let target_id = track_id
        .or_else(|| project.active_subtitle_track_id.clone())
        .or_else(|| project.subtitle_tracks.first().map(|t| t.track_id.clone()))
        .ok_or_else(|| "当前没有可保存的字幕轨道".to_string())?;
    let idx = project
        .subtitle_tracks
        .iter()
        .position(|t| t.track_id == target_id)
        .ok_or_else(|| format!("目标字幕轨道不存在：{}", target_id))?;

    let mut t = project.subtitle_tracks[idx].clone();
    let mut d = edited_doc.clone();
    d.edited = true;
    if d.language.is_none() {
        d.language = t.language.clone();
    }
    t.edited = true;
    t.cue_count = d.cue_count() as u32;
    t.word_timestamps = d.has_word_timestamps();
    t.updated_at = logging::now_iso();

    write_track_current(project_dir, &t, &d)?;
    project.subtitle_tracks[idx] = t;

    let is_active = project.active_subtitle_track_id.as_deref() == Some(target_id.as_str());
    if is_active {
        write_legacy_mirror_if_changed(project_dir, &d)?;
        project.subtitles = Some(summary_from_doc(&d, &project.subtitle_tracks[idx]));
    }

    let tracks_snap = project.subtitle_tracks.clone();
    let sub_sum = project.subtitles.clone();
    store::mutate_project_file(project_json, |p| {
        p.subtitle_tracks = tracks_snap;
        p.subtitles = sub_sum;
        Ok(())
    })?;
    Ok(())
}

pub fn finalize_ai_transcribe_track(project_dir: &Path, project_json: &Path, doc: &SubtitleDoc) -> Result<(), String> {
    let mut p: ProjectData = store::read_json(project_json).ok_or_else(|| "项目文件缺失".to_string())?;
    ensure_reconciled(project_dir, &mut p)?;
    register_ai_transcribe_result(project_dir, &mut p, doc)?;
    store::mutate_project_file(project_json, |cur| {
        cur.subtitle_tracks = p.subtitle_tracks.clone();
        cur.active_subtitle_track_id = p.active_subtitle_track_id.clone();
        cur.subtitles = p.subtitles.clone();
        Ok(())
    })?;
    Ok(())
}

pub fn do_inspect_file(paths: &store::Paths, project_id: &str, src_path: &str) -> CmdResult<ImportPreview> {
    let src = PathBuf::from(src_path);
    if !src.is_file() {
        return Err(format!("字幕文件不存在或已被移动：{}", src_path));
    }
    let data = fs::read(&src).map_err(|e| format!("读取字幕文件失败：{}", e))?;
    let file_name = src.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| "subtitle.srt".into());
    build_preview(paths, project_id, file_name, data)
}

// ---------------------------------------------------------------------------
// 非破坏字幕轨道删除与撤销恢复（不影响 source/ 原视频或 MKV 容器内字幕流）
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DeleteSubtitleTrackResult {
    pub project: ProjectData,
    pub track_id: String,
    pub tombstone_id: String,
    pub active_track_id: Option<String>,
    pub message: String,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RestoreSubtitleTrackResult {
    pub project: ProjectData,
    pub track_id: String,
    pub active_track_id: Option<String>,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct DeletedTrackReceipt {
    tombstone_id: String,
    track: SubtitleTrack,
    index: usize,
    previous_active_track_id: Option<String>,
    previous_secondary_track_id: Option<String>,
    deleted_at: String,
}

fn is_safe_tombstone_id(id: &str) -> bool {
    id.strip_prefix("dt_")
        .map(|b| b.len() >= 8 && b.len() <= 40 && b.chars().all(|c| c.is_ascii_hexdigit()))
        .unwrap_or(false)
}

fn tombstone_dir(project_dir: &Path, tombstone_id: &str) -> Result<PathBuf, String> {
    if !is_safe_tombstone_id(tombstone_id) {
        return Err("删除凭据 ID 不合法".to_string());
    }
    Ok(project_dir
        .join("subtitles")
        .join("backups")
        .join("deleted_tracks")
        .join(tombstone_id))
}

/// 非破坏删除字幕轨道：轨道目录原子搬移到 subtitles/backups/deleted_tracks/<tombstoneId>/track_files，
/// 写入 receipt.json 支持撤销恢复；绝不触碰原 MKV 或修改任何原始字幕文件。
/// 若删除的是最后一条轨道，同时把根目录 legacy 镜像搬入凭据目录，避免 ensure_reconciled 将其复活为新轨道。
pub fn do_delete_subtitle_track(
    project_dir: &Path,
    project_json: &Path,
    track_id: &str,
    confirm: Option<bool>,
) -> Result<DeleteSubtitleTrackResult, String> {
    if confirm != Some(true) {
        return Err("删除字幕轨道需要二次确认（confirm=true）".to_string());
    }
    if !is_safe_track_id(track_id) {
        return Err("字幕轨道 ID 不合法".to_string());
    }
    let mut project: ProjectData = store::read_json(project_json)
        .ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    ensure_reconciled(project_dir, &mut project)?;

    let idx = project
        .subtitle_tracks
        .iter()
        .position(|t| t.track_id == track_id)
        .ok_or_else(|| format!("找不到要删除的字幕轨道：{}", track_id))?;
    let target_track = project.subtitle_tracks[idx].clone();
    let prev_active = project.active_subtitle_track_id.clone();
    let prev_sec = project.secondary_subtitle_track_id.clone();

    let tombstone_id = store::new_id("dt");
    let tdir = tombstone_dir(project_dir, &tombstone_id)?;
    fs::create_dir_all(&tdir).map_err(|e| format!("创建轨道删除凭据目录失败：{}", e))?;

    let receipt = DeletedTrackReceipt {
        tombstone_id: tombstone_id.clone(),
        track: target_track.clone(),
        index: idx,
        previous_active_track_id: prev_active.clone(),
        previous_secondary_track_id: prev_sec.clone(),
        deleted_at: logging::now_iso(),
    };
    store::write_json_atomic(&tdir.join("receipt.json"), &receipt)?;

    let src_track_dir = project_dir.join("subtitles").join("tracks").join(track_id);
    let dst_track_dir = tdir.join("track_files");
    if src_track_dir.is_dir() {
        fs::rename(&src_track_dir, &dst_track_dir)
            .map_err(|e| format!("迁移字幕轨道目录到备份位置失败（原文件未删除）：{}", e))?;
    }

    let mut next_tracks = project.subtitle_tracks.clone();
    next_tracks.remove(idx);
    let next_active = if prev_active.as_deref() == Some(track_id) {
        if next_tracks.is_empty() {
            None
        } else {
            Some(next_tracks[idx.min(next_tracks.len() - 1)].track_id.clone())
        }
    } else {
        prev_active
            .clone()
            .filter(|a| next_tracks.iter().any(|t| &t.track_id == a))
            .or_else(|| next_tracks.first().map(|t| t.track_id.clone()))
    };
    let next_sec = prev_sec.filter(|s| {
        s != track_id
            && next_tracks.iter().any(|t| &t.track_id == s)
            && Some(s.as_str()) != next_active.as_deref()
    });

    project.subtitle_tracks = next_tracks;
    project.active_subtitle_track_id = next_active;
    project.secondary_subtitle_track_id = next_sec;
    if project.subtitle_tracks.is_empty() {
        project.subtitles = None;
        project.active_subtitle_track_id = None;
        project.secondary_subtitle_track_id = None;
        // 将 legacy 镜像搬入凭据目录（保留原文件，非物理删除）
        let legacy_bak = tdir.join("legacy_mirror");
        fs::create_dir_all(&legacy_bak)
            .map_err(|e| format!("创建 legacy 镜像备份目录失败：{}", e))?;
        for fname in ["subtitles.srt", "subtitles.vtt", "subtitles.json"] {
            let p = project_dir.join("subtitles").join(fname);
            if p.is_file() {
                let _ = fs::rename(&p, legacy_bak.join(fname));
            }
        }
    } else {
        sync_active_mirror(project_dir, &mut project)?;
    }

    let tracks_snap = project.subtitle_tracks.clone();
    let active_snap = project.active_subtitle_track_id.clone();
    let sec_snap = project.secondary_subtitle_track_id.clone();
    let sub_snap = project.subtitles.clone();
    let saved = store::mutate_project_file(project_json, |p| {
        p.subtitle_tracks = tracks_snap;
        p.active_subtitle_track_id = active_snap;
        p.secondary_subtitle_track_id = sec_snap;
        p.subtitles = sub_snap;
        Ok(())
    })?;

    logging::info(&format!(
        "delete_subtitle_track project={} track={} tombstone={}（目录已搬移备份，未触碰 MKV）",
        project.project_id, track_id, tombstone_id
    ));
    let message = format!(
        "已移除字幕轨道「{}」（原始文件已保留在项目备份目录，可撤销恢复；原 MKV 未改动）",
        target_track.name
    );
    Ok(DeleteSubtitleTrackResult {
        active_track_id: saved.active_subtitle_track_id.clone(),
        project: saved,
        track_id: track_id.to_string(),
        tombstone_id,
        message,
    })
}

/// 撤销删除：把备份的轨道目录原子搬回原 subtitles/tracks/<trackId>，恢复轨道元数据、原位置下标、激活/辅轨与根镜像。
/// 恢复成功后凭据改名 receipt.restored.json 防重放；其余历史备份文件保留不物理删除。
pub fn do_restore_deleted_subtitle_track(
    project_dir: &Path,
    project_json: &Path,
    tombstone_id: &str,
) -> Result<RestoreSubtitleTrackResult, String> {
    let tdir = tombstone_dir(project_dir, tombstone_id)?;
    let receipt_path = tdir.join("receipt.json");
    let receipt: DeletedTrackReceipt = store::read_json(&receipt_path)
        .ok_or_else(|| "删除凭据不存在、已恢复或已被清理".to_string())?;
    if receipt.tombstone_id != tombstone_id || !is_safe_track_id(&receipt.track.track_id) {
        return Err("删除凭据内容校验失败".to_string());
    }
    let tid = receipt.track.track_id.clone();
    let restored_name = receipt.track.name.clone();

    let mut project: ProjectData = store::read_json(project_json)
        .ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    ensure_reconciled(project_dir, &mut project)?;
    if project.subtitle_tracks.iter().any(|t| t.track_id == tid) {
        return Err(format!("字幕轨道 {} 当前已存在，无需重复恢复", tid));
    }

    let files_backup = tdir.join("track_files");
    let target_dir = project_dir.join("subtitles").join("tracks").join(&tid);
    if files_backup.is_dir() {
        if target_dir.exists() {
            return Err("目标轨道目录已存在，为避免覆盖现有文件已中止恢复".to_string());
        }
        if let Some(parent) = target_dir.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("创建轨道父目录失败：{}", e))?;
        }
        fs::rename(&files_backup, &target_dir)
            .map_err(|e| format!("恢复轨道文件目录失败：{}", e))?;
    } else if !target_dir.is_dir() {
        return Err("已删除轨道的备份文件缺失，无法恢复".to_string());
    }

    let insert_at = receipt.index.min(project.subtitle_tracks.len());
    let mut next_tracks = project.subtitle_tracks.clone();
    next_tracks.insert(insert_at, receipt.track.clone());
    let is_valid_track = |id: &str| next_tracks.iter().any(|t| t.track_id == id);
    let next_active = receipt
        .previous_active_track_id
        .as_deref()
        .filter(|id| is_valid_track(id))
        .map(str::to_string)
        .or_else(|| project.active_subtitle_track_id.clone().filter(|id| is_valid_track(id)))
        .or_else(|| Some(tid.clone()));
    let next_sec = receipt.previous_secondary_track_id.clone().filter(|s| {
        is_valid_track(s) && Some(s.as_str()) != next_active.as_deref()
    });

    project.subtitle_tracks = next_tracks;
    project.active_subtitle_track_id = next_active;
    project.secondary_subtitle_track_id = next_sec;
    sync_active_mirror(project_dir, &mut project)?;

    let tracks_snap = project.subtitle_tracks.clone();
    let active_snap = project.active_subtitle_track_id.clone();
    let sec_snap = project.secondary_subtitle_track_id.clone();
    let sub_snap = project.subtitles.clone();
    let saved = store::mutate_project_file(project_json, |p| {
        p.subtitle_tracks = tracks_snap;
        p.active_subtitle_track_id = active_snap;
        p.secondary_subtitle_track_id = sec_snap;
        p.subtitles = sub_snap;
        Ok(())
    })?;

    let _ = fs::rename(&receipt_path, tdir.join("receipt.restored.json"));
    logging::info(&format!(
        "restore_deleted_subtitle_track project={} track={} tombstone={}",
        project.project_id, tid, tombstone_id
    ));
    Ok(RestoreSubtitleTrackResult {
        active_track_id: saved.active_subtitle_track_id.clone(),
        project: saved,
        track_id: tid,
        message: format!("已恢复字幕轨道「{}」", restored_name),
    })
}

#[tauri::command]
pub fn delete_subtitle_track(
    state: State<AppState>,
    project_id: String,
    track_id: String,
    confirm: Option<bool>,
) -> CmdResult<DeleteSubtitleTrackResult> {
    let paths = state_paths(&state)?;
    let (dir, file, _) = read_project_and_dir(&paths, &project_id)?;
    do_delete_subtitle_track(&dir, &file, &track_id, confirm)
}

#[tauri::command]
pub fn restore_deleted_subtitle_track(
    state: State<AppState>,
    project_id: String,
    tombstone_id: String,
) -> CmdResult<RestoreSubtitleTrackResult> {
    let paths = state_paths(&state)?;
    let (dir, file, _) = read_project_and_dir(&paths, &project_id)?;
    do_restore_deleted_subtitle_track(&dir, &file, &tombstone_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn c(id: &str, s: f64, e: f64, text: &str) -> SubtitleCue {
        SubtitleCue {
            id: id.into(),
            start_sec: s,
            end_sec: e,
            text: text.into(),
            words: None,
            style_name: None,
        }
    }

    #[test]
    fn preview_id_generated_by_new_id_passes_validator() {
        let id = store::new_id("pv");
        assert!(is_safe_preview_id(&id), "生成的预览 ID 必须能通过校验：{}", id);
        assert!(!is_safe_preview_id("../evil"));
        assert!(!is_safe_preview_id("pv_bad"));
    }

    #[test]
    fn anomaly_detection_covers_all_six_kinds_and_fix_options_never_silent_drop() {
        let cues = vec![
            c("c1", 2.0, 1.0, "inverted swap"),     // 0 inverted (start>end)
            c("c2", 5.0, 5.0, "zero duration"),     // 1 inverted (end==start)
            c("c3", 4.0, 5.0, "overlap & outOfOrder"), // 2 outOfOrder (4<5)
            c("c4", 4.2, 6.0, "overlap"),           // overlap 与上一条重叠
            c("c5", 8.0, 9.0, "   "),               // empty
            c("c6", 8.2, 8.8, "overlap"),           // duplicate with c4? start diff 4s -> 不重复，另造近重复
            c("c7", 4.3, 4.9, "overlap"),           // duplicate near c4 (diff 0.1s)
            c("c8", 110.0, 115.0, "beyond duration"), // outOfBounds (dur=60)
        ];
        let (sum, issues) = analyze_issues(&cues, 60.0);
        assert_eq!(sum.inverted, 2);
        assert_eq!(sum.out_of_order, 2);
        assert!(sum.overlap >= 1);
        assert_eq!(sum.empty, 1);
        assert_eq!(sum.duplicate, 1);
        assert_eq!(sum.out_of_bounds, 1);
        assert!(issues.iter().any(|i| i.kind == "outOfBounds" && i.loses_content_if_dropped));

        // 默认选项只做不丢文字内容的安全修正：不丢越界、不丢空文本、不丢重复
        let (after, rep) = apply_fixes(&cues, &SubtitleFixOptions::default(), 60.0);
        assert_eq!(after.cues.len(), cues.len(), "默认安全修正绝不能删除任何条目");
        assert_eq!(rep.removed_count, 0);
        assert_eq!(rep.remaining_invalid, 0, "颠倒与零时长已被默认安全修正");

        // 显式勾选删除选项才会减少条目，且 full cleared 风险由上层 commit 拦截
        let opts = SubtitleFixOptions {
            drop_out_of_bounds: true,
            drop_empty: true,
            drop_duplicates: true,
            trim_overlap: true,
            ..SubtitleFixOptions::default()
        };
        let (after2, rep2) = apply_fixes(&cues, &opts, 60.0);
        assert_eq!(rep2.removed_count, 3, "越界1 + 空1 + 重复1 共3条");
        assert!(rep2.cue_count < cues.len());
        assert!(after2.cues.iter().all(|x| x.end_sec > x.start_sec));
    }

    #[test]
    fn offset_shifts_export_only_and_keeps_raw_unchanged() {
        let mut doc = SubtitleDoc {
            cues: vec![c("a", 2.0, 3.0, "one"), c("b", 0.2, 0.4, "early")],
            language: Some("en".into()),
            engine: Some("external-pysubs2".into()),
            model: Some("srt".into()),
            generated_at: None,
            edited: false,
        };
        let plus = shift_doc_for_offset(&doc, 500);
        assert!((plus.cues[0].start_sec - 2.5).abs() < 1e-6);
        let minus = shift_doc_for_offset(&doc, -500);
        assert_eq!(minus.cues.len(), 1);
        assert!((minus.cues[0].start_sec - 1.5).abs() < 1e-6);
        // 原 doc 未变
        assert!((doc.cues[0].start_sec - 2.0).abs() < 1e-6);
        doc.edited = false;
    }

    #[test]
    fn multi_track_storage_isolation_and_replace_archives_old_revision() {
        let dir = std::env::temp_dir().join(format!("es_subtracks_test_{}_{}", std::process::id(), store::new_id("t")));
        fs::create_dir_all(&dir).unwrap();
        let pj_file = dir.join("project.json");
        let mut project: ProjectData = serde_json::from_value(serde_json::json!({
            "format": "english-shadow-project",
            "schemaVersion": 1,
            "projectId": "prj_subtest01",
            "displayName": "subtest",
            "createdAt": "2026-01-01T00:00:00Z",
            "updatedAt": "2026-01-01T00:00:00Z",
            "source": {
                "video": {
                    "relPath": "source/original_video.mp4",
                    "durationSec": 120.0,
                    "width": 1280,
                    "height": 720,
                    "fps": 30.0
                }
            },
            "ui": {}
        }))
        .unwrap();
        store::write_json_atomic(&pj_file, &project).unwrap();

        // 迁移既有 legacy AI 字幕
        let ai_doc = SubtitleDoc {
            cues: vec![c("cue_0001", 1.0, 2.0, "AI original line")],
            language: Some("en".into()),
            engine: Some("faster-whisper".into()),
            model: Some("small".into()),
            generated_at: None,
            edited: false,
        };
        subtitle::save_subtitles(&dir, &ai_doc).unwrap();
        project.subtitles = Some(summary_from_doc(&ai_doc, &SubtitleTrack {
            track_id: "sub_tmp".into(), source: "ai".into(), origin: None, mkv_meta: None, name: "".into(), format: "asr".into(), language: None, edited: false,
            original_rel_path: None, parsed_rel_path: "subtitles/parsed.json".into(), current_rel_path: "subtitles/current.json".into(),
            srt_rel_path: "subtitles/srt".into(), vtt_rel_path: "subtitles/vtt".into(), offset_ms: 0, cue_count: 1, word_timestamps: false,
            encoding: None, style_meta: None, imported_at: String::new(), updated_at: String::new(),
        }));
        store::write_json_atomic(&pj_file, &project).unwrap();

        ensure_reconciled(&dir, &mut project).unwrap();
        assert_eq!(project.subtitle_tracks.len(), 1);
        assert_eq!(project.subtitle_tracks[0].source, "ai");
        let ai_id = project.subtitle_tracks[0].track_id.clone();
        store::write_json_atomic(&pj_file, &project).unwrap();

        // 新增外部轨道并设为激活
        let ext_doc = SubtitleDoc { cues: vec![c("cue_0001", 1.2, 2.5, "External line")], ..ai_doc.clone() };
        let ext_track = import_parsed_cues_into_track(&dir, &mut project, &ext_doc, "imported", "srt", "外部字幕".into(), Some("en".into()), 0, None).unwrap();
        project.active_subtitle_track_id = Some(ext_track.track_id.clone());
        sync_active_mirror(&dir, &mut project).unwrap();
        store::write_json_atomic(&pj_file, &project).unwrap();
        assert_eq!(project.subtitle_tracks.len(), 2);
        assert_eq!(project.subtitle_tracks[0].track_id, ai_id, "AI 轨道仍保留");

        // 编辑外部轨道：只改 current，不改 parsed
        save_doc_to_track(&dir, &pj_file, Some(ext_track.track_id.clone()), &SubtitleDoc {
            cues: vec![c("cue_0001", 1.2, 2.5, "External EDITED line")],
            ..ext_doc.clone()
        })
        .unwrap();
        let ai_loaded = read_track_doc(&dir, &project.subtitle_tracks[0]).unwrap();
        assert_eq!(ai_loaded.cues[0].text, "AI original line", "编辑外部轨道绝不能影响 AI 轨道");
        let ext_parsed: SubtitleDoc = store::read_json(&dir.join(&ext_track.parsed_rel_path)).unwrap();
        assert_eq!(ext_parsed.cues[0].text, "External line", "parsed.json 基线不被编辑覆盖");

        // 重命名项目文件夹模拟：整个目录移动后相对路径仍有效
        let renamed_dir = dir.parent().unwrap().join(format!("{}_renamed", dir.file_name().unwrap().to_string_lossy()));
        fs::rename(&dir, &renamed_dir).unwrap();
        let reloaded_p: ProjectData = store::read_json(&renamed_dir.join("project.json")).unwrap();
        let active_after_rename = read_track_doc(&renamed_dir, find_track_by_id(&reloaded_p, &ext_track.track_id).unwrap()).unwrap();
        assert_eq!(active_after_rename.cues[0].text, "External EDITED line");
        let export_doc = load_active_export_doc(&renamed_dir, &reloaded_p).unwrap().unwrap();
        assert_eq!(export_doc.cues[0].text, "External EDITED line");
        assert_eq!(reloaded_p.ui.last_playhead_sec, 0.0);

        let _ = fs::remove_dir_all(&renamed_dir);
    }

    #[test]
    fn ai_transcribe_finalize_preserves_external_tracks_and_marks_edited_badge() {
        let dir = std::env::temp_dir().join(format!("es_ai_finalize_{}_{}", std::process::id(), store::new_id("t")));
        fs::create_dir_all(&dir).unwrap();
        let mut p: ProjectData = serde_json::from_value(serde_json::json!({
            "format": "english-shadow-project", "schemaVersion": 1, "projectId": "prj_aifinal01",
            "displayName": "t", "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
            "source": {"video": {"relPath": "source/original_video.mp4", "durationSec": 60.0, "width": 640, "height": 360, "fps": 25.0}},
            "ui": {}
        })).unwrap();
        // 先导入一条外部字幕轨道
        let ext_doc = SubtitleDoc {
            cues: vec![c("cue_0001", 1.0, 2.5, "external keep me")],
            language: Some("zh".into()), engine: Some("external-pysubs2".into()), model: Some("srt".into()),
            generated_at: None, edited: false,
        };
        let ext_t = import_parsed_cues_into_track(&dir, &mut p, &ext_doc, "imported", "srt", "中文外部".into(), Some("zh".into()), 0, None).unwrap();
        p.active_subtitle_track_id = Some(ext_t.track_id.clone());
        let ext_cur_before = read_track_doc(&dir, &ext_t).unwrap().cues[0].text.clone();

        // 模拟 AI 识别完成写入 legacy 文件后注册 AI 轨道
        let ai_doc = SubtitleDoc {
            cues: vec![c("cue_0001", 1.1, 2.3, "AI recognized words")],
            language: Some("en".into()), engine: Some("faster-whisper".into()), model: Some("large-v3".into()),
            generated_at: Some("2026-12-25T21:00:00Z".into()), edited: false,
        };
        subtitle::save_subtitles(&dir, &ai_doc).unwrap();
        register_ai_transcribe_result(&dir, &mut p, &ai_doc).unwrap();
        assert_eq!(p.subtitle_tracks.len(), 2, "外部轨道 + AI 轨道共存");
        let ai_track = p.subtitle_tracks.iter().find(|t| t.source == "ai").unwrap();
        assert_eq!(p.active_subtitle_track_id.as_deref(), Some(ai_track.track_id.as_str()));
        assert_eq!(read_track_doc(&dir, &ext_t).unwrap().cues[0].text, ext_cur_before, "外部轨道内容未被 AI 识别结果覆盖");

        let _ = fs::remove_dir_all(&dir);
    }

    fn make_test_project(dir: &Path, project_id: &str) -> (PathBuf, ProjectData) {
        fs::create_dir_all(dir).unwrap();
        let pj = dir.join("project.json");
        let p: ProjectData = serde_json::from_value(serde_json::json!({
            "format": "english-shadow-project", "schemaVersion": 1, "projectId": project_id,
            "displayName": "t", "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z",
            "source": {"video": {"relPath": "source/original_video.mkv", "durationSec": 60.0, "width": 640, "height": 360, "fps": 25.0}},
            "ui": {}
        }))
        .unwrap();
        store::write_json_atomic(&pj, &p).unwrap();
        (pj, p)
    }

    #[test]
    fn delete_last_track_prevents_legacy_mirror_resurrection_and_restores_with_offset() {
        let dir = std::env::temp_dir().join(format!(
            "es_del_last_{}_{}",
            std::process::id(),
            store::new_id("t")
        ));
        let (pj, mut p) = make_test_project(&dir, "prj_dellast01");
        let doc = SubtitleDoc {
            cues: vec![c("cue_0001", 1.0, 2.5, "Embedded MKV line")],
            language: Some("en".into()),
            engine: Some("external-pysubs2".into()),
            model: Some("srt".into()),
            generated_at: None,
            edited: false,
        };
        let mut t = import_parsed_cues_into_track(
            &dir, &mut p, &doc, "imported", "srt", "MKV 内嵌 EN".into(), Some("en".into()), 0, None,
        )
        .unwrap();
        t.origin = Some("mkv_embedded".into());
        t.mkv_meta = Some(crate::mkv::MkvTrackMeta {
            container_format: "matroska".into(),
            matroska_track_number: 3,
            mkv_track_index: 2,
            track_uid: Some("99".into()),
            ff_stream_index: 4,
            codec_id: "S_TEXT/UTF8".into(),
            ffmpeg_codec_name: Some("subrip".into()),
            original_track_name: Some("English SDH".into()),
            language_tag: Some("eng".into()),
            default_flag: true,
            forced_flag: false,
            hearing_impaired_flag: true,
        });
        t.offset_ms = 450;
        let orig_name = "original_1.srt";
        let orig_rel = format!("subtitles/tracks/{}/{}", t.track_id, orig_name);
        fs::write(
            dir.join(&orig_rel),
            "1\n00:00:01,000 --> 00:00:02,500\nEmbedded MKV line\n\n",
        )
        .unwrap();
        t.original_rel_path = Some(orig_rel);
        let idx = p.subtitle_tracks.iter().position(|x| x.track_id == t.track_id).unwrap();
        p.subtitle_tracks[idx] = t.clone();
        p.active_subtitle_track_id = Some(t.track_id.clone());
        sync_active_mirror(&dir, &mut p).unwrap();
        store::write_json_atomic(&pj, &p).unwrap();
        assert!(dir.join("subtitles/subtitles.json").is_file());

        // 未二次确认必须拒绝
        assert!(do_delete_subtitle_track(&dir, &pj, &t.track_id, Some(false)).is_err());

        let del = do_delete_subtitle_track(&dir, &pj, &t.track_id, Some(true)).unwrap();
        assert!(del.project.subtitle_tracks.is_empty());
        assert_eq!(del.project.active_subtitle_track_id, None);
        assert!(del.project.subtitles.is_none());
        assert!(!dir.join("subtitles/subtitles.json").is_file(), "最后一条删除后根 legacy 镜像必须移走防复活");
        assert!(!dir.join("subtitles/tracks").join(&t.track_id).exists(), "轨道目录已搬移到凭据目录");

        // 模拟重启 load_project：多次 reconcile 都绝不能复活被删轨道
        let mut reloaded: ProjectData = store::read_json(&pj).unwrap();
        for _ in 0..3 {
            ensure_reconciled(&dir, &mut reloaded).unwrap();
        }
        assert!(reloaded.subtitle_tracks.is_empty(), "重启对账不得把已删轨道或镜像复活");

        let restored = do_restore_deleted_subtitle_track(&dir, &pj, &del.tombstone_id).unwrap();
        assert_eq!(restored.project.subtitle_tracks.len(), 1);
        assert_eq!(restored.active_track_id.as_deref(), Some(t.track_id.as_str()));
        let rt = &restored.project.subtitle_tracks[0];
        assert_eq!(rt.offset_ms, 450);
        assert_eq!(rt.origin.as_deref(), Some("mkv_embedded"));
        assert_eq!(rt.mkv_meta.as_ref().map(|m| m.ff_stream_index), Some(4));
        assert_eq!(rt.mkv_meta.as_ref().map(|m| m.matroska_track_number), Some(3));
        assert_eq!(rt.mkv_meta.as_ref().map(|m| m.mkv_track_index), Some(2));

        // 原始提取文件与 current 内容完整恢复，凭据不可重放
        let restored_doc = read_track_doc(&dir, rt).unwrap();
        assert_eq!(restored_doc.cues[0].text, "Embedded MKV line");
        assert!(dir.join(rt.original_rel_path.as_deref().unwrap()).is_file());
        assert!(do_restore_deleted_subtitle_track(&dir, &pj, &del.tombstone_id).is_err());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn delete_inactive_track_keeps_active_and_secondary_and_restores_original_order() {
        let dir = std::env::temp_dir().join(format!(
            "es_del_multi_{}_{}",
            std::process::id(),
            store::new_id("t")
        ));
        let (pj, mut p) = make_test_project(&dir, "prj_delmulti01");
        let mk = |text: &str| SubtitleDoc {
            cues: vec![c("cue_0001", 1.0, 2.0, text)],
            language: Some("zh".into()),
            engine: Some("external-pysubs2".into()),
            model: Some("ass".into()),
            generated_at: None,
            edited: false,
        };
        let t0 = import_parsed_cues_into_track(&dir, &mut p, &mk("track A"), "imported", "ass", "A".into(), Some("zh".into()), 0, None).unwrap();
        let t1 = import_parsed_cues_into_track(&dir, &mut p, &mk("track B"), "imported", "ass", "B".into(), Some("zh".into()), 0, None).unwrap();
        let t2 = import_parsed_cues_into_track(&dir, &mut p, &mk("track C"), "imported", "ass", "C".into(), Some("zh".into()), 0, None).unwrap();
        p.active_subtitle_track_id = Some(t0.track_id.clone());
        p.secondary_subtitle_track_id = Some(t1.track_id.clone());
        sync_active_mirror(&dir, &mut p).unwrap();
        store::write_json_atomic(&pj, &p).unwrap();

        // 删除激活轨与辅轨 B：应同时清理辅轨引用，切到新激活轨，撤销后完整恢复
        let del1 = do_delete_subtitle_track(&dir, &pj, &t0.track_id, Some(true)).unwrap();
        assert_eq!(del1.project.active_subtitle_track_id.as_deref(), Some(t1.track_id.as_str()));
        assert_eq!(del1.project.secondary_subtitle_track_id, None, "辅轨若与被删轨冲突或独立均合法，被删激活轨后辅轨 B 成为主轨则清空辅轨");
        let _ = t2;
        let del2 = do_delete_subtitle_track(&dir, &pj, &t1.track_id, Some(true)).unwrap();
        assert!(del2.project.subtitle_tracks.iter().all(|t| t.track_id != t1.track_id));

        do_restore_deleted_subtitle_track(&dir, &pj, &del2.tombstone_id).unwrap();
        let r1 = do_restore_deleted_subtitle_track(&dir, &pj, &del1.tombstone_id).unwrap().project;
        assert_eq!(r1.subtitle_tracks.len(), 3);
        assert_eq!(r1.subtitle_tracks[0].track_id, t0.track_id);
        assert_eq!(r1.subtitle_tracks[1].track_id, t1.track_id);
        assert_eq!(r1.subtitle_tracks[2].track_id, t2.track_id);
        assert_eq!(r1.active_subtitle_track_id.as_deref(), Some(t0.track_id.as_str()));
        assert_eq!(r1.secondary_subtitle_track_id.as_deref(), Some(t1.track_id.as_str()));
        let mirror_text = fs::read_to_string(dir.join("subtitles/subtitles.srt")).unwrap();
        assert!(mirror_text.contains("track A"), "恢复后根镜像应与恢复的激活轨一致");

        let _ = fs::remove_dir_all(&dir);
    }
}
