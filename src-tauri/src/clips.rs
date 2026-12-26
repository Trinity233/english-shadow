//! 学习片段（C 键）与个人录音（V 键）数据及命令。
//!
//! 设计原则（对应总任务书第五、七、八部分）：
//! - 原始素材永不删除：删除片段 / 人声素材组 / 单条录音均只更新项目状态与文件引用，物理文件保留。
//! - 撤销/重做通过 `restore_clip_state` 校验并原子写回快照实现（禁止路径穿越、禁止伪造背景锁定）。
//! - 每次录音生成新的 `rec_<id>` 目录内唯一 WAV 文件（48kHz 单声道 PCM16），绝不覆盖旧版本。
//! - 录音时长以 FFmpeg 解码后真实 WAV 采样帧数计算（MediaRecorder webm 头常缺准确 duration）。

use std::path::{Path, PathBuf};

use base64::Engine;
use serde::Deserialize;
use tauri::State;

use crate::logging;
use crate::model::{Clip, DeletedClip, ProjectData, Recording, Track};
use crate::{store, waveform, AppState, CmdResult};

pub const MIN_CLIP_SEC: f64 = 0.5;
pub const MAX_RECORDING_BYTES: usize = 64 * 1024 * 1024;

fn is_hex_alnum_id(s: &str, prefix: &str) -> bool {
    let Some(rest) = s.strip_prefix(prefix) else {
        return false;
    };
    !rest.is_empty()
        && rest.len() <= 32
        && rest.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
}

pub fn is_safe_rel_path(rel: &str) -> bool {
    if rel.trim().is_empty() || rel.len() > 400 || rel.contains('\0') || rel.contains('\\') {
        return false;
    }
    let p = Path::new(rel);
    if p.is_absolute() || rel.starts_with('/') {
        return false;
    }
    if rel.as_bytes().get(1) == Some(&b':') {
        return false;
    }
    !rel.split('/').any(|seg| seg == ".." || seg.is_empty() || seg == ".")
}

fn make_unique_id(prefix: &str, taken: &[String]) -> String {
    for i in 0u32..10000 {
        let base = store::new_id("n")
            .trim_start_matches("n_")
            .to_string();
        let candidate = if i == 0 {
            format!("{}_{}", prefix, base)
        } else {
            format!("{}_{}{:x}", prefix, base, i)
        };
        if is_hex_alnum_id(&candidate, prefix) && !taken.contains(&candidate) {
            return candidate;
        }
    }
    format!("{}_{}", prefix, store::new_id("m").replace("m_", ""))
}

pub fn validate_clip_bounds(start: f64, end: f64, video_duration: f64) -> Result<(), String> {
    if !start.is_finite() || !end.is_finite() {
        return Err("片段起止时间无效".to_string());
    }
    if start < 0.0 {
        return Err("片段起点不能小于 0".to_string());
    }
    if end <= start {
        return Err(format!("片段终点（{:.2}s）必须大于起点（{:.2}s）", end, start));
    }
    if end - start < MIN_CLIP_SEC {
        return Err(format!("片段时长不能小于 {:.1} 秒", MIN_CLIP_SEC));
    }
    if video_duration > 0.0 && end > video_duration + 0.5 {
        return Err(format!("片段终点超出视频总时长（{:.2}s）", video_duration));
    }
    Ok(())
}

fn non_deleted_recordings<'a>(clip: &'a Clip) -> Vec<&'a Recording> {
    clip.recordings
        .iter()
        .filter(|r| r.deleted_at.is_none())
        .collect()
}

/// 同步 `project.tracks` 中的 `recording` 轨道，使其与 clips 内未删除录音一致。
/// 保留背景轨 locked=true、保留已有录音轨的 trackId 与 gainDb，不改动非 recording 轨的增益。
pub fn sync_clip_tracks(project: &mut ProjectData) {
    let old_tracks = project.tracks.clone();
    let mut seen_non_rec = std::collections::HashSet::new();
    let mut kept: Vec<Track> = Vec::new();
    for t in old_tracks.iter().filter(|t| t.kind != "recording") {
        // 背景轨永不软删、永不解锁；非录音全局轨按 trackId 去重，绝不伪造或复制
        let mut trk = t.clone();
        if trk.kind == "background" {
            trk.locked = true;
            trk.deleted_at = None;
        }
        if seen_non_rec.insert(trk.track_id.clone()) {
            kept.push(trk);
        }
    }
    // 确保背景轨排在 originalVoice 之前（稳定排序，保持同组原始相对顺序）
    kept.sort_by_key(|t| match t.kind.as_str() {
        "mixed" => 0,
        "background" => 1,
        "originalVoice" => 2,
        _ => 3,
    });

    let mut all_taken: std::collections::HashSet<String> =
        old_tracks.iter().map(|t| t.track_id.clone()).collect();
    let mut used_rec_track_ids: std::collections::HashSet<String> =
        seen_non_rec.iter().cloned().collect();
    let mut sorted_clips: Vec<&Clip> = project.clips.iter().collect();
    sorted_clips.sort_by(|a, b| a.start_sec.partial_cmp(&b.start_sec).unwrap_or(std::cmp::Ordering::Equal));

    for clip in sorted_clips {
        for rec in non_deleted_recordings(clip) {
            // 同一片段内若因历史异常出现重复 recordingId，只映射一次，杜绝重复轨道
            if !used_rec_track_ids.is_empty() {
                let already = kept.iter().any(|k| {
                    k.kind == "recording"
                        && k.recording_id.as_deref() == Some(rec.recording_id.as_str())
                        && k.clip_id.as_deref() == Some(clip.clip_id.as_str())
                });
                if already {
                    continue;
                }
            }
            let existing = old_tracks.iter().find(|t| {
                t.kind == "recording"
                    && t.recording_id.as_deref() == Some(rec.recording_id.as_str())
                    && t.clip_id.as_deref() == Some(clip.clip_id.as_str())
                    && !used_rec_track_ids.contains(&t.track_id)
            });
            let track_id = match existing {
                Some(t) => t.track_id.clone(),
                None => {
                    let mut candidate = make_unique_id("trk", &[]);
                    while all_taken.contains(&candidate) {
                        candidate = make_unique_id("trk", &all_taken.iter().cloned().collect::<Vec<_>>());
                    }
                    candidate
                }
            };
            all_taken.insert(track_id.clone());
            used_rec_track_ids.insert(track_id.clone());
            kept.push(Track {
                track_id,
                kind: "recording".to_string(),
                rel_path: Some(rec.rel_path.clone()),
                clip_id: Some(clip.clip_id.clone()),
                recording_id: Some(rec.recording_id.clone()),
                gain_db: existing.map(|t| t.gain_db).unwrap_or(0.0),
                locked: false,
                label: existing.and_then(|t| t.label.clone()),
                deleted_at: None,
            });
        }
    }
    project.tracks = kept;
}

pub fn create_clip_in(project: &mut ProjectData, start: f64, end: f64) -> Result<Clip, String> {
    validate_clip_bounds(start, end, project.source.video.duration_sec)?;
    let taken: Vec<String> = project.clips.iter().map(|c| c.clip_id.clone()).collect();
    let clip_id = make_unique_id("clip", &taken);
    let max_order = project.clips.iter().map(|c| c.order).max().unwrap_or(0);
    let next_num = project.clips.len() + 1;
    let clip = Clip {
        clip_id,
        label: Some(format!("片段 {}", next_num)),
        order: if project.clips.is_empty() { 1 } else { max_order + 1 },
        start_sec: (start * 1000.0).round() / 1000.0,
        end_sec: (end * 1000.0).round() / 1000.0,
        created_at: Some(logging::now_iso()),
        active_recording_id: None,
        voice_group_deleted: false,
        recordings: Vec::new(),
    };
    project.clips.push(clip.clone());
    project.clips.sort_by(|a, b| {
        a.start_sec
            .partial_cmp(&b.start_sec)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    project.ui.selected_clip_id = Some(clip.clip_id.clone());
    project.ui.active_voice = Some("original".to_string());
    Ok(clip)
}

pub fn update_clip_bounds_in(
    project: &mut ProjectData,
    clip_id: &str,
    start: f64,
    end: f64,
) -> Result<(), String> {
    validate_clip_bounds(start, end, project.source.video.duration_sec)?;
    let clip = project
        .clips
        .iter_mut()
        .find(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    clip.start_sec = (start * 1000.0).round() / 1000.0;
    clip.end_sec = (end * 1000.0).round() / 1000.0;
    Ok(())
}

/// 历史遗留孤儿分离清理报告（用于日志与测试断言）。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct OrphanSeparationCleanup {
    pub removed_history: usize,
    pub active_cleared: bool,
    pub active_switched_to: Option<String>,
}

/// 判断墓碑删除时间是否不早于分离完成时间（允许 1 秒时钟/序列化舍入误差）。
/// 用于防止误删「删除片段 A 之后用户又对同一区间重新执行的手动分离」。
fn tombstone_deleted_after_sep(tomb_deleted_at: &str, sep_completed_at: Option<&str>) -> bool {
    let Some(sc) = sep_completed_at.map(str::trim).filter(|s| !s.is_empty()) else {
        return true;
    };
    if tomb_deleted_at.trim().is_empty() {
        return true;
    }
    match (
        chrono::DateTime::parse_from_rfc3339(tomb_deleted_at),
        chrono::DateTime::parse_from_rfc3339(sc),
    ) {
        (Ok(td), Ok(sc_dt)) => td >= sc_dt - chrono::Duration::seconds(1),
        _ => tomb_deleted_at >= sc,
    }
}

fn stem_pair_exists_on_disk(dir: Option<&Path>, bg_rel: &str, voice_rel: &str) -> bool {
    let Some(d) = dir else { return true };
    is_safe_rel_path(bg_rel) && is_safe_rel_path(voice_rel) && d.join(bg_rel).is_file() && d.join(voice_rel).is_file()
}

/// 判断一条分离引用（当前激活或 history 条目）是否已成为历史遗留孤儿。
/// 规则（明确区分「片段专属分离」与「用户手动/共享区间分离」）：
/// 1. 区间非法（NaN/终点<=起点）→ 孤儿；
/// 2. 显式 `clip_id = Some(cid)`：仅当 `cid` 不在当前活跃 `project.clips` 中时判为孤儿；若归属片段仍存活则保留；
/// 3. 旧版 `clip_id = None`：仅当 `[s,e]` 精确匹配某条已删除墓碑区间、无存活片段覆盖该区间、
///    且墓碑删除时间不早于该分离完成时间时，才认定属于已删除片段而清理（手动自定义区间不受影响）。
fn sep_reference_is_orphan(
    clips: &[Clip],
    tombstones: &[DeletedClip],
    dir: Option<&Path>,
    assoc_clip_id: Option<&str>,
    s: f64,
    e: f64,
    completed_at: Option<&str>,
    bg_rel: &str,
    voice_rel: &str,
) -> bool {
    if !(s.is_finite() && e.is_finite() && e - s >= 0.1) {
        return true;
    }
    if let Some(cid) = assoc_clip_id.map(str::trim).filter(|c| !c.is_empty()) {
        let owner_alive = clips.iter().any(|c| c.clip_id == cid);
        return !owner_alive || !stem_pair_exists_on_disk(dir, bg_rel, voice_rel);
    }
    let covered_by_active = clips
        .iter()
        .any(|c| c.start_sec <= s + 0.05 && c.end_sec >= e - 0.05);
    let tomb_hit = !covered_by_active
        && tombstones.iter().any(|d| {
            (d.clip.start_sec - s).abs() < 0.05
                && (d.clip.end_sec - e).abs() < 0.05
                && tombstone_deleted_after_sep(&d.deleted_at, completed_at)
        });
    if tomb_hit {
        return true;
    }
    !stem_pair_exists_on_disk(dir, bg_rel, voice_rel)
}

/// 原地同步全局背景/原声轨的 stem 相对路径引用（绝不增删轨道、不改变 trackId 顺序，不丢失 trk_mix）。
fn sync_stem_track_rel_paths(project: &mut ProjectData, bg_rel: Option<&str>, voice_rel: Option<&str>) {
    for t in project.tracks.iter_mut() {
        if t.kind == "background" {
            t.locked = true;
            t.deleted_at = None;
            t.rel_path = bg_rel.map(str::to_string);
            t.clip_id = None;
            t.recording_id = None;
        } else if t.kind == "originalVoice" {
            t.rel_path = voice_rel.map(str::to_string);
            t.clip_id = None;
        }
    }
}

/// 历史遗留孤儿分离与波形引用收敛（幂等）：
/// 清理孤儿 `separation.history` 条目；当当前激活分离属于已删除片段、stem 文件缺失或状态残留不一致时，
/// 优先切换到合法的剩余分离版本，否则重置为 `Separation::default()` 并清空全局 stem 轨 `rel_path` 与失效选中音轨。
/// 非破坏保证：只修改 project.json 元数据与引用，绝不删除磁盘 stem WAV、录音或原始视频文件。
pub fn reconcile_orphan_separation_in(
    dir: Option<&Path>,
    project: &mut ProjectData,
) -> OrphanSeparationCleanup {
    let mut report = OrphanSeparationCleanup::default();

    let clips_ref = &project.clips;
    let tomb_ref = &project.deleted_clips;
    let hist_before = project.separation.history.len();
    project.separation.history.retain(|h| {
        !sep_reference_is_orphan(
            clips_ref,
            tomb_ref,
            dir,
            h.clip_id.as_deref(),
            h.start_sec,
            h.end_sec,
            h.completed_at.as_deref(),
            &h.background.rel_path,
            &h.voice.rel_path,
        )
    });
    report.removed_history = hist_before - project.separation.history.len();

    // 分离正在执行时不触碰当前激活区间，仅清理 history 中的孤儿引用
    if project.separation.status != "running" {
        let active_orphan = match (
            project.separation.background.as_ref(),
            project.separation.voice.as_ref(),
            project.separation.range_start_sec,
            project.separation.range_end_sec,
        ) {
            (Some(bg), Some(voice), Some(rs), Some(re)) if project.separation.status == "done" => {
                sep_reference_is_orphan(
                    &project.clips,
                    &project.deleted_clips,
                    dir,
                    project.separation.clip_id.as_deref(),
                    rs,
                    re,
                    project.separation.completed_at.as_deref(),
                    &bg.rel_path,
                    &voice.rel_path,
                )
            }
            _ => {
                project.separation.background.is_some()
                    || project.separation.voice.is_some()
                    || project.separation.range_start_sec.is_some()
                    || project.separation.range_end_sec.is_some()
            }
        };

        if active_orphan {
            let candidate = project.separation.history.last().cloned();
            if let Some(cand) = candidate {
                project.separation.history.retain(|h| h.sep_id != cand.sep_id);
                project.separation.status = "done".to_string();
                project.separation.engine = cand.engine.clone();
                project.separation.model = cand.model.clone();
                project.separation.provider = cand.provider.clone();
                project.separation.hop_sec = cand.hop_sec;
                project.separation.range_start_sec = Some(cand.start_sec);
                project.separation.range_end_sec = Some(cand.end_sec);
                project.separation.clip_id = cand.clip_id.clone().filter(|cid| {
                    cid.trim().is_empty() || project.clips.iter().any(|c| c.clip_id == *cid)
                });
                project.separation.completed_at = cand.completed_at.clone();
                project.separation.elapsed_sec = cand.elapsed_sec;
                project.separation.background = Some(cand.background.clone());
                project.separation.voice = Some(cand.voice.clone());
                project.separation.error_message = None;
                sync_stem_track_rel_paths(
                    project,
                    Some(&cand.background.rel_path),
                    Some(&cand.voice.rel_path),
                );
                report.active_switched_to = Some(cand.sep_id);
            } else {
                project.separation = crate::model::Separation::default();
                sync_stem_track_rel_paths(project, None, None);
                if project.ai_state.separation_task.status != "running" {
                    project.ai_state.separation_task.status = "idle".to_string();
                }
                report.active_cleared = true;
            }
        } else if project.separation.status == "done" && project.separation.background.is_some() {
            // 健康激活分离：确保背景/原声轨 rel_path 与实际激活 stem 一致，清除历史错位引用
            if let (Some(bg), Some(voice)) = (
                project.separation.background.as_ref(),
                project.separation.voice.as_ref(),
            ) {
                let bg_rel = bg.rel_path.clone();
                let v_rel = voice.rel_path.clone();
                sync_stem_track_rel_paths(project, Some(&bg_rel), Some(&v_rel));
            }
        } else if project.separation.status != "running" {
            // 无分离产物但轨道残留旧 stem rel_path（如历史未分离项目留有 background 引用）：清空悬空文件引用
            for t in project.tracks.iter_mut() {
                if t.kind == "background" && project.separation.background.is_none() {
                    t.rel_path = None;
                } else if t.kind == "originalVoice" && project.separation.voice.is_none() {
                    t.rel_path = None;
                }
            }
        }
    }

    // 当本次清理了激活分离或发现无 stem 悬空引用时，同步清理指向失效背景/人声轨的选中状态；平时保持用户显式选中不变
    if report.active_cleared || report.active_switched_to.is_some() {
        if let Some(sel_id) = project.ui.selected_track_id.clone() {
            let bad_stem_sel = project
                .tracks
                .iter()
                .find(|t| t.track_id == sel_id)
                .map(|t| {
                    (t.kind == "background" || t.kind == "originalVoice")
                        && (t.rel_path.is_none() || t.deleted_at.is_some())
                })
                .unwrap_or(false);
            if bad_stem_sel {
                project.ui.selected_track_id = None;
            }
        }
    }
    clear_orphan_selected_track(project);

    report
}

/// 统一关联域一致性收敛（幂等）：
/// 1. 由活跃片段中未软删录音重建 recording 轨道（自动剔除指向已删除片段/已删除录音的历史孤儿轨道）；
/// 2. 清理片段级选中、音轨级选中、`active_voice` 人声引用与片段 `active_recording_id`；
/// 3. 绝不触碰 `mixed` / `background` / `originalVoice` 等全局共享轨道（背景轨恒锁定且未删除）。
pub fn reconcile_clip_domain_in(project: &mut ProjectData) {
    for clip in project.clips.iter_mut() {
        let active_ids: Vec<String> = non_deleted_recordings(clip)
            .iter()
            .map(|r| r.recording_id.clone())
            .collect();
        let active_valid = clip
            .active_recording_id
            .as_ref()
            .map(|aid| active_ids.contains(aid))
            .unwrap_or(false);
        if !active_valid {
            clip.active_recording_id = active_ids.last().cloned();
        }
        if clip.voice_group_deleted && !active_ids.is_empty() {
            clip.voice_group_deleted = false;
        }
    }

    sync_clip_tracks(project);

    if project
        .ui
        .selected_clip_id
        .as_ref()
        .map(|id| project.clips.iter().all(|c| &c.clip_id != id))
        .unwrap_or(false)
    {
        project.ui.selected_clip_id = project.clips.first().map(|c| c.clip_id.clone());
    }
    clear_orphan_selected_track(project);

    let voice_ok = project
        .ui
        .active_voice
        .as_deref()
        .map(|v| {
            v == "original"
                || project
                    .clips
                    .iter()
                    .flat_map(|c| c.recordings.iter())
                    .any(|r| r.recording_id == v && r.deleted_at.is_none())
        })
        .unwrap_or(true);
    if !voice_ok {
        project.ui.active_voice = Some("original".to_string());
    }
}

/// 级联删除结果摘要（用于日志与验证）。
#[derive(Debug, Clone)]
pub struct CascadeDeleteSummary {
    pub removed_track_ids: Vec<String>,
    pub soft_deleted_recording_ids: Vec<String>,
    pub kept_global_track_ids: Vec<String>,
    /// 本次删除移除的片段级分离区间引用数（当前激活 + history 元数据；磁盘 stem 文件保留）。
    pub removed_separation_refs: usize,
}

/// 判断一条分离区间记录（startSec~endSec，可选归属 clipId）是否专属属于待删除片段 clip_id。
fn sep_entry_belongs_to_clip(
    remaining_clips: &[Clip],
    clip_id: &str,
    clip_start: f64,
    clip_end: f64,
    assoc_clip_id: &Option<String>,
    s: f64,
    e: f64,
) -> bool {
    if assoc_clip_id.as_deref() == Some(clip_id) {
        return true;
    }
    if assoc_clip_id.is_none()
        && (s - clip_start).abs() < 0.05
        && (e - clip_end).abs() < 0.05
    {
        let shared = remaining_clips.iter().any(|c| {
            c.clip_id != clip_id
                && (c.start_sec <= s + 0.05)
                && (c.end_sec >= e - 0.05)
        });
        return !shared;
    }
    false
}

/// 在级联删除事务内同步清理被删片段专属的 AI 分离区间引用与波形区域。
/// 边界：只移除元数据引用，绝不删除磁盘 stem 文件；全局背景轨/原人声轨记录与原始混合音频不删除。
fn prune_separation_for_deleted_clip(
    project: &mut ProjectData,
    clip_id: &str,
    clip_start: f64,
    clip_end: f64,
) -> usize {
    let before_active_belongs = sep_entry_belongs_to_clip(
        &project.clips,
        clip_id,
        clip_start,
        clip_end,
        &project.separation.clip_id,
        project.separation.range_start_sec.unwrap_or(0.0),
        project.separation.range_end_sec.unwrap_or(0.0),
    ) && (project.separation.background.is_some() || project.separation.range_start_sec.is_some());

    let hist_before = project.separation.history.len();
    let remaining: Vec<Clip> = project.clips.clone();
    project.separation.history.retain(|h| {
        !sep_entry_belongs_to_clip(&remaining, clip_id, clip_start, clip_end, &h.clip_id, h.start_sec, h.end_sec)
    });
    let removed_hist = hist_before - project.separation.history.len();
    let mut total_removed = removed_hist;

    if before_active_belongs {
        total_removed += 1;
        let candidate = project
            .separation
            .history
            .iter()
            .rev()
            .find(|h| {
                let cid = h.clip_id.as_deref().unwrap_or("");
                remaining.iter().any(|c| c.clip_id == cid)
                    && !sep_entry_belongs_to_clip(&remaining, clip_id, clip_start, clip_end, &h.clip_id, h.start_sec, h.end_sec)
            })
            .cloned()
            .or_else(|| project.separation.history.last().cloned());

        if let Some(cand) = candidate {
            if let Some(cur_entry) = crate::separation::current_as_history_entry(project) {
                if !sep_entry_belongs_to_clip(&remaining, clip_id, clip_start, clip_end, &cur_entry.clip_id, cur_entry.start_sec, cur_entry.end_sec)
                    && !project.separation.history.iter().any(|h| h.sep_id == cur_entry.sep_id)
                {
                    project.separation.history.push(cur_entry);
                }
            }
            project.separation.history.retain(|h| h.sep_id != cand.sep_id);
            project.separation.status = "done".to_string();
            project.separation.engine = cand.engine.clone();
            project.separation.model = cand.model.clone();
            project.separation.provider = cand.provider.clone();
            project.separation.hop_sec = cand.hop_sec;
            project.separation.range_start_sec = Some(cand.start_sec);
            project.separation.range_end_sec = Some(cand.end_sec);
            project.separation.clip_id = cand.clip_id.clone();
            project.separation.completed_at = cand.completed_at.clone();
            project.separation.elapsed_sec = cand.elapsed_sec;
            project.separation.background = Some(cand.background.clone());
            project.separation.voice = Some(cand.voice.clone());
            project.separation.error_message = None;
            // 原地更新全局 stem 轨的文件引用，绝不丢失其他全局轨道或改变顺序
            for t in project.tracks.iter_mut() {
                if t.kind == "background" {
                    t.rel_path = Some(cand.background.rel_path.clone());
                } else if t.kind == "originalVoice" {
                    t.rel_path = Some(cand.voice.rel_path.clone());
                }
            }
        } else {
            let old_tracks = project.tracks.clone();
            project.separation = crate::model::Separation::default();
            project.tracks = old_tracks;
            for t in project.tracks.iter_mut() {
                if t.kind == "background" || t.kind == "originalVoice" {
                    t.rel_path = None;
                }
            }
        }
    }
    total_removed
}

/// 统一关联级联删除（纯内存原子步骤；外层必须包在 `mutate_project_file` 候选副本事务内）：
/// 在单个状态变换内同步完成：移除活跃片段、软删关联全部录音、移除片段级录音轨道、
/// 写入可恢复墓碑 `deleted_clips`、清理选中/人声引用并执行全量一致性收敛。
pub fn cascade_delete_clip_in(
    project: &mut ProjectData,
    clip_id: &str,
) -> Result<CascadeDeleteSummary, String> {
    let idx = project
        .clips
        .iter()
        .position(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    let global_before: Vec<(String, String, u64)> = project
        .tracks
        .iter()
        .filter(|t| t.kind != "recording")
        .map(|t| (t.track_id.clone(), t.kind.clone(), t.gain_db.to_bits()))
        .collect();

    let mut removed = project.clips.remove(idx);
    let clip_start = removed.start_sec;
    let clip_end = removed.end_sec;
    let separation_before = project.separation.clone();
    let now = logging::now_iso();
    let previously_active_recording_ids: Vec<String> = removed
        .recordings
        .iter()
        .filter(|r| r.deleted_at.is_none())
        .map(|r| r.recording_id.clone())
        .collect();
    let all_rec_ids: Vec<String> = removed
        .recordings
        .iter()
        .map(|r| r.recording_id.clone())
        .collect();
    for rec in removed.recordings.iter_mut() {
        if rec.deleted_at.is_none() {
            rec.deleted_at = Some(now.clone());
        }
    }

    let recording_tracks: Vec<Track> = project
        .tracks
        .iter()
        .filter(|t| {
            t.kind == "recording"
                && (t.clip_id.as_deref() == Some(clip_id)
                    || t.recording_id
                        .as_deref()
                        .map(|rid| all_rec_ids.iter().any(|r| r == rid))
                        .unwrap_or(false))
        })
        .cloned()
        .collect();
    let removed_track_ids: Vec<String> = recording_tracks.iter().map(|t| t.track_id.clone()).collect();

    let removed_separation_refs_base =
        prune_separation_for_deleted_clip(project, clip_id, clip_start, clip_end);
    let has_sep_to_restore = separation_before.range_start_sec.is_some()
        || separation_before.background.is_some()
        || !separation_before.history.is_empty();

    project.deleted_clips.retain(|d| d.clip.clip_id != clip_id);
    project.deleted_clips.push(DeletedClip {
        clip: removed,
        deleted_at: now,
        recording_tracks,
        previously_active_recording_ids: previously_active_recording_ids.clone(),
        separation_snapshot: if has_sep_to_restore { Some(separation_before) } else { None },
    });
    // 墓碑仅保留元数据用于恢复，限制条数防无限膨胀（不触碰任何磁盘文件）
    while project.deleted_clips.len() > 100 {
        project.deleted_clips.remove(0);
    }

    if project.ui.selected_clip_id.as_deref() == Some(clip_id) {
        project.ui.selected_clip_id = project
            .clips
            .get(idx)
            .map(|c| c.clip_id.clone())
            .or_else(|| project.clips.last().map(|c| c.clip_id.clone()));
    }
    if project
        .ui
        .active_voice
        .as_deref()
        .map(|v| all_rec_ids.iter().any(|r| r == v))
        .unwrap_or(false)
    {
        project.ui.active_voice = Some("original".to_string());
    }

    reconcile_clip_domain_in(project);
    // 同步清理本项目历史版本遗留的其他孤儿分离引用（如旧版本删除片段留下的 history 或 clipId=None 激活区间）
    let orphan_cleanup = reconcile_orphan_separation_in(None, project);
    let removed_separation_refs =
        removed_separation_refs_base + orphan_cleanup.removed_history;

    let global_after: Vec<(String, String, u64)> = project
        .tracks
        .iter()
        .filter(|t| t.kind != "recording")
        .map(|t| (t.track_id.clone(), t.kind.clone(), t.gain_db.to_bits()))
        .collect();
    if global_before != global_after {
        return Err("级联删除全局共享音轨完整性校验失败，事务已整体回滚".to_string());
    }

    Ok(CascadeDeleteSummary {
        removed_track_ids,
        soft_deleted_recording_ids: previously_active_recording_ids,
        kept_global_track_ids: global_after.into_iter().map(|(id, _, _)| id).collect(),
        removed_separation_refs,
    })
}

/// 从持久化墓碑恢复一个已级联删除的片段及其录音与轨道配置（整笔事务，失败即整体回滚）。
pub fn restore_deleted_clip_in(
    dir: &Path,
    project: &mut ProjectData,
    clip_id: &str,
) -> Result<(), String> {
    let pos = project
        .deleted_clips
        .iter()
        .position(|d| d.clip.clip_id == clip_id)
        .ok_or_else(|| format!("找不到已删除片段记录（可能已被恢复）：{}", clip_id))?;
    if project.clips.iter().any(|c| c.clip_id == clip_id) {
        return Err(format!("该片段当前已处于活跃状态，无需重复恢复：{}", clip_id));
    }

    let entry = project.deleted_clips[pos].clone();
    for rec in &entry.clip.recordings {
        if !is_safe_rel_path(&rec.rel_path) || !rec.rel_path.starts_with("recordings/") {
            return Err(format!("录音路径不合法，拒绝恢复：{}", rec.rel_path));
        }
        if entry.previously_active_recording_ids.contains(&rec.recording_id)
            && !dir.join(&rec.rel_path).is_file()
        {
            return Err(format!("录音原文件已不存在，无法完整恢复片段：{}", rec.rel_path));
        }
    }

    project.deleted_clips.remove(pos);
    let mut restored = entry.clip.clone();
    for rec in restored.recordings.iter_mut() {
        if entry.previously_active_recording_ids.contains(&rec.recording_id) {
            rec.deleted_at = None;
        }
    }
    restored.active_recording_id = restored
        .active_recording_id
        .clone()
        .filter(|aid| {
            restored
                .recordings
                .iter()
                .any(|r| &r.recording_id == aid && r.deleted_at.is_none())
        })
        .or_else(|| {
            non_deleted_recordings(&restored)
                .last()
                .map(|r| r.recording_id.clone())
        });
    restored.voice_group_deleted = restored
        .recordings
        .iter()
        .all(|r| r.deleted_at.is_some());

    // 先放回录音轨道模板供 sync_clip_tracks 复用 trackId/gainDb/label，再统一同步
    let existing_ids: std::collections::HashSet<String> = project
        .tracks
        .iter()
        .map(|t| t.track_id.clone())
        .collect();
    for mut rt in entry.recording_tracks {
        if rt.kind == "recording" && !existing_ids.contains(&rt.track_id) {
            rt.deleted_at = None;
            project.tracks.push(rt);
        }
    }

    project.clips.push(restored.clone());
    project.clips.sort_by(|a, b| {
        a.start_sec
            .partial_cmp(&b.start_sec)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    project.ui.selected_clip_id = Some(restored.clip_id.clone());
    if let Some(snap) = &entry.separation_snapshot {
        let stems_ok = match (snap.background.as_ref(), snap.voice.as_ref()) {
            (Some(bg), Some(voice)) if snap.status == "done" => {
                dir.join(&bg.rel_path).is_file() && dir.join(&voice.rel_path).is_file()
            }
            _ => snap.status != "done",
        };
        if stems_ok {
            project.separation = snap.clone();
            if snap.status == "done" {
                if let (Some(bg), Some(voice)) = (snap.background.as_ref(), snap.voice.as_ref()) {
                    for t in project.tracks.iter_mut() {
                        if t.kind == "background" {
                            t.rel_path = Some(bg.rel_path.clone());
                        } else if t.kind == "originalVoice" {
                            t.rel_path = Some(voice.rel_path.clone());
                        }
                    }
                }
            }
        }
    }
    let cur_voice_ok = project
        .ui
        .active_voice
        .as_deref()
        .map(|v| v == "original" || project.clips.iter().flat_map(|c| c.recordings.iter()).any(|r| r.recording_id == v && r.deleted_at.is_none()))
        .unwrap_or(false);
    if !cur_voice_ok {
        project.ui.active_voice = restored
            .active_recording_id
            .clone()
            .or_else(|| Some("original".to_string()));
    }
    reconcile_clip_domain_in(project);
    Ok(())
}

#[allow(dead_code)]
pub fn delete_clip_in(project: &mut ProjectData, clip_id: &str) -> Result<(), String> {
    cascade_delete_clip_in(project, clip_id).map(|_| ())
}

/// 当前选中的音轨若已被删除/移除，立即清除选中引用，防止残留选中状态与后端脏指针。
pub fn clear_orphan_selected_track(project: &mut ProjectData) {
    let valid = project
        .ui
        .selected_track_id
        .as_ref()
        .map(|id| project.tracks.iter().any(|t| t.deleted_at.is_none() && &t.track_id == id))
        .unwrap_or(true);
    if !valid {
        project.ui.selected_track_id = None;
    }
}

pub fn delete_voice_group_in(project: &mut ProjectData, clip_id: &str) -> Result<(), String> {
    let now = logging::now_iso();
    let clip = project
        .clips
        .iter_mut()
        .find(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    let changed = !clip.voice_group_deleted || clip.recordings.iter().any(|r| r.deleted_at.is_none());
    if changed {
        clip.voice_group_deleted = true;
        clip.active_recording_id = None;
        for rec in clip.recordings.iter_mut() {
            if rec.deleted_at.is_none() {
                rec.deleted_at = Some(now.clone());
            }
        }
    }
    reconcile_clip_domain_in(project);
    Ok(())
}

pub fn delete_recording_in(
    project: &mut ProjectData,
    clip_id: &str,
    recording_id: &str,
) -> Result<(), String> {
    let now = logging::now_iso();
    let clip = project
        .clips
        .iter_mut()
        .find(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    let rec = clip
        .recordings
        .iter_mut()
        .find(|r| r.recording_id == recording_id && r.deleted_at.is_none())
        .ok_or_else(|| format!("找不到个人录音：{}", recording_id))?;
    rec.deleted_at = Some(now);
    if clip.active_recording_id.as_deref() == Some(recording_id) {
        clip.active_recording_id = non_deleted_recordings(clip)
            .last()
            .map(|r| r.recording_id.clone());
    }
    if project.ui.active_voice.as_deref() == Some(recording_id) {
        project.ui.active_voice = clip
            .active_recording_id
            .clone()
            .or_else(|| Some("original".to_string()));
    }
    reconcile_clip_domain_in(project);
    Ok(())
}

/// 删除（软删除）原始人声轨：trk_voice 保留 trackId 但标记 deleted_at，立即退出渲染与混音，Ctrl+Z 可恢复。
pub fn delete_voice_track_in(project: &mut ProjectData, track_id: &str) -> Result<(), String> {
    let track = project
        .tracks
        .iter_mut()
        .find(|t| t.track_id == track_id && t.kind == "originalVoice")
        .ok_or_else(|| "只能删除原始人声音轨（背景轨锁定不可删除，录音轨请删除对应录音版本）".to_string())?;
    if track.deleted_at.is_none() {
        track.deleted_at = Some(logging::now_iso());
    }
    clear_orphan_selected_track(project);
    Ok(())
}

/// 恢复被软删除的原始人声轨（供更多菜单/上下文菜单入口调用，无需撤销栈也可找回）。
pub fn restore_voice_track_in(project: &mut ProjectData) -> Result<bool, String> {
    let mut restored = false;
    for t in project.tracks.iter_mut() {
        if t.kind == "originalVoice" && t.deleted_at.is_some() {
            t.deleted_at = None;
            restored = true;
        }
    }
    Ok(restored)
}

pub fn rename_track_in(
    project: &mut ProjectData,
    track_id: &str,
    label: &str,
) -> Result<(), String> {
    let trimmed = label.trim();
    if trimmed.chars().count() > 60 || trimmed.chars().any(|c| c.is_control()) {
        return Err("音轨名称须为 1~60 个字符且不含换行控制符".to_string());
    }
    let track = project
        .tracks
        .iter_mut()
        .find(|t| t.track_id == track_id && t.deleted_at.is_none())
        .ok_or_else(|| format!("找不到音轨：{}", track_id))?;
    track.label = if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    };
    Ok(())
}

pub fn update_recording_delay_in(
    project: &mut ProjectData,
    clip_id: &str,
    recording_id: &str,
    delay_ms: i32,
) -> Result<(), String> {
    if !(-2000..=2000).contains(&delay_ms) {
        return Err("录音延迟校准须在 -2000 ~ 2000 ms 之间".to_string());
    }
    let clip = project
        .clips
        .iter_mut()
        .find(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    let rec = clip
        .recordings
        .iter_mut()
        .find(|r| r.recording_id == recording_id)
        .ok_or_else(|| format!("找不到个人录音：{}", recording_id))?;
    rec.delay_ms = delay_ms;
    Ok(())
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ClipSnapshot {
    #[serde(default)]
    pub separation: Option<crate::model::Separation>,
    #[serde(default)]
    pub deleted_clips: Option<Vec<DeletedClip>>,
    pub clips: Vec<Clip>,
    #[serde(default)]
    pub tracks: Vec<Track>,
    #[serde(default)]
    pub selected_clip_id: Option<String>,
    #[serde(default)]
    pub active_voice: Option<String>,
    #[serde(default)]
    pub selected_track_id: Option<String>,
}

pub fn apply_clip_snapshot_in(
    dir: &Path,
    project: &mut ProjectData,
    snapshot: &ClipSnapshot,
) -> Result<(), String> {
    let mut ids = Vec::new();
    let mut all_rec_ids = Vec::new();
    for clip in &snapshot.clips {
        if !is_hex_alnum_id(&clip.clip_id, "clip_") || ids.contains(&clip.clip_id) {
            return Err(format!("片段 ID 不合法或重复：{}", clip.clip_id));
        }
        ids.push(clip.clip_id.clone());
        validate_clip_bounds(clip.start_sec, clip.end_sec, project.source.video.duration_sec)?;
        for rec in &clip.recordings {
            // 跨片段全局唯一性校验：同一 recordingId 绝不能同时属于两个片段（防共享音轨串片）
            if !is_hex_alnum_id(&rec.recording_id, "rec_") || all_rec_ids.contains(&rec.recording_id) {
                return Err(format!("录音 ID 不合法或全局重复：{}", rec.recording_id));
            }
            all_rec_ids.push(rec.recording_id.clone());
            if !is_safe_rel_path(&rec.rel_path) || !rec.rel_path.starts_with("recordings/") {
                return Err(format!("录音路径不合法：{}", rec.rel_path));
            }
            if !dir.join(&rec.rel_path).is_file() {
                return Err(format!("录音文件不存在（拒绝恢复无效引用）：{}", rec.rel_path));
            }
            if !(-2000..=2000).contains(&rec.delay_ms) {
                return Err("录音延迟参数超出范围".to_string());
            }
        }
    }

    let old_clips = project.clips.clone();
    let old_deleted = project.deleted_clips.clone();

    // 非录音全局轨道：完全以当前真实项目轨道为准，只从快照合并用户增益/名称/软删状态
    let mut base_tracks: Vec<Track> = project
        .tracks
        .iter()
        .filter(|t| t.kind != "recording")
        .cloned()
        .collect();
    for bt in base_tracks.iter_mut() {
        let snap_t = snapshot
            .tracks
            .iter()
            .find(|t| t.kind != "recording" && t.track_id == bt.track_id)
            .or_else(|| {
                if bt.kind == "background" || bt.kind == "originalVoice" || bt.kind == "mixed" {
                    snapshot
                        .tracks
                        .iter()
                        .find(|t| t.kind == bt.kind && t.kind != "recording")
                } else {
                    None
                }
            });
        if let Some(st) = snap_t {
            if st.gain_db.is_finite() && (-60.0..=12.0).contains(&st.gain_db) {
                bt.gain_db = st.gain_db;
            }
            bt.deleted_at = st.deleted_at.clone();
            bt.label = st.label.clone().filter(|s| s.chars().count() <= 60);
        }
        if bt.kind == "background" {
            bt.locked = true;
            bt.deleted_at = None; // 背景轨永不删除
        }
    }

    // 片段墓碑维护：快照中仍存在的片段移出墓碑；由快照重做删除的片段保留或补建墓碑
    let mut merged_deleted: Vec<DeletedClip> = old_deleted
        .into_iter()
        .filter(|d| !ids.contains(&d.clip.clip_id))
        .collect();
    for old_c in &old_clips {
        if !ids.contains(&old_c.clip_id)
            && !merged_deleted.iter().any(|d| d.clip.clip_id == old_c.clip_id)
        {
            let mut tomb_clip = old_c.clone();
            let mut prev_active = Vec::new();
            let now = logging::now_iso();
            for r in tomb_clip.recordings.iter_mut() {
                if r.deleted_at.is_none() {
                    prev_active.push(r.recording_id.clone());
                    r.deleted_at = Some(now.clone());
                }
            }
            tomb_clip.active_recording_id = None;
            let rec_tracks: Vec<Track> = project
                .tracks
                .iter()
                .filter(|t| t.kind == "recording" && t.clip_id.as_deref() == Some(old_c.clip_id.as_str()))
                .cloned()
                .collect();
            merged_deleted.push(DeletedClip {
                clip: tomb_clip,
                deleted_at: now,
                recording_tracks: rec_tracks,
                previously_active_recording_ids: prev_active,
                separation_snapshot: None,
            });
        }
    }

    project.deleted_clips = snapshot
        .deleted_clips
        .clone()
        .unwrap_or(merged_deleted);
    project.clips = snapshot.clips.clone();
    project.tracks = base_tracks;
    // 把快照中的录音轨模板挂入临时轨道表（仅限属于快照未删录音的轨道），供 sync_clip_tracks 复用 trackId/gainDb/label
    for st in snapshot.tracks.iter().filter(|t| t.kind == "recording") {
        let valid_owner = snapshot.clips.iter().any(|c| {
            c.clip_id
                .as_str()
                == st.clip_id.as_deref().unwrap_or("")
                && c.recordings.iter().any(|r| {
                    Some(&r.recording_id) == st.recording_id.as_ref() && r.deleted_at.is_none()
                })
        });
        if valid_owner && !project.tracks.iter().any(|t| t.track_id == st.track_id) {
            let mut rt = st.clone();
            rt.deleted_at = None;
            project.tracks.push(rt);
        }
    }

    project.ui.selected_clip_id = snapshot
        .selected_clip_id
        .clone()
        .filter(|id| ids.contains(id));
    project.ui.selected_track_id = snapshot.selected_track_id.clone();

    let valid_voice = snapshot.active_voice.as_deref().map(|v| {
        v == "original" || all_rec_ids.iter().any(|rid| rid == v)
    });
    project.ui.active_voice = match (snapshot.active_voice.clone(), valid_voice) {
        (Some(v), Some(true)) => Some(v),
        _ => Some("original".to_string()),
    };

    // 统一收敛：自动剔除不属于快照活跃录音的录音轨、无效选中音轨与无效人声引用
    reconcile_clip_domain_in(project);
    // 快照中携带的分离区间快照一并恢复（用于 Ctrl+Z/Ctrl+Y 撤销删除片段时同步还原分离波形区域）
    if let Some(snap_sep) = &snapshot.separation {
        let stems_ok = match (snap_sep.background.as_ref(), snap_sep.voice.as_ref()) {
            (Some(bg), Some(voice)) if snap_sep.status == "done" => {
                dir.join(&bg.rel_path).is_file() && dir.join(&voice.rel_path).is_file()
            }
            _ => snap_sep.status != "done",
        };
        if stems_ok {
            project.separation = snap_sep.clone();
            if snap_sep.status == "done" {
                if let (Some(bg), Some(voice)) = (snap_sep.background.as_ref(), snap_sep.voice.as_ref()) {
                    for t in project.tracks.iter_mut() {
                        if t.kind == "background" {
                            t.rel_path = Some(bg.rel_path.clone());
                        } else if t.kind == "originalVoice" {
                            t.rel_path = Some(voice.rel_path.clone());
                        }
                    }
                }
            }
        }
    }
    sync_clip_tracks(project);

    Ok(())
}

fn project_dir_for(state: &State<AppState>, project_id: &str) -> Result<PathBuf, String> {
    let paths = state.paths.lock().map_err(|_| "paths 锁损坏".to_string())?.clone();
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    Ok(paths.library.join(&entry.rel_path))
}

/// 解析项目内安全相对路径音频的绝对路径（用于 <audio> 播放个人录音，防目录穿越）。
#[tauri::command]
pub fn resolve_project_media_abs(
    state: State<AppState>,
    project_id: String,
    rel_path: String,
) -> CmdResult<String> {
    if !is_safe_rel_path(&rel_path) {
        return Err("媒体相对路径不合法".to_string());
    }
    let dir = project_dir_for(&state, &project_id)?;
    let abs = dir.join(&rel_path);
    if !abs.is_file() {
        return Err(format!("音频文件不存在：{}", rel_path));
    }
    Ok(abs.to_string_lossy().to_string())
}

#[tauri::command]
pub fn create_clip(
    state: State<AppState>,
    project_id: String,
    start_sec: f64,
    end_sec: f64,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let mut created_clip_id = String::new();
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        let c = create_clip_in(p, start_sec, end_sec)?;
        created_clip_id = c.clip_id;
        Ok(())
    })?;
    logging::info(&format!(
        "clip 创建 project={} clipId={} start={:.3} end={:.3}",
        project_id, created_clip_id, start_sec, end_sec
    ));
    Ok(out)
}

#[tauri::command]
pub fn update_clip_bounds(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    start_sec: f64,
    end_sec: f64,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        update_clip_bounds_in(p, &clip_id, start_sec, end_sec)
    })?;
    logging::info(&format!(
        "clip 边界调整 project={} clipId={} start={:.3} end={:.3}",
        project_id, clip_id, start_sec, end_sec
    ));
    Ok(out)
}

#[tauri::command]
pub fn delete_clip(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
) -> CmdResult<ProjectData> {
    let started = std::time::Instant::now();
    let tx_id = store::new_id("tx");
    let dir = project_dir_for(&state, &project_id)?;
    let mut summary_opt: Option<CascadeDeleteSummary> = None;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        let s = cascade_delete_clip_in(p, &clip_id)?;
        summary_opt = Some(s);
        Ok(())
    })?;
    let s = summary_opt.unwrap_or(CascadeDeleteSummary {
        removed_track_ids: Vec::new(),
        soft_deleted_recording_ids: Vec::new(),
        kept_global_track_ids: Vec::new(),
        removed_separation_refs: 0,
    });
    logging::info(&format!(
        "clip 级联删除事务提交 tx={} project={} segmentId={} removedTracks={} removedSep={} softDeletedRecs={} keptGlobalTracks={:?} selectedClip={:?} selectedTrack={:?} activeVoice={:?} elapsedMs={} 原视频/混合音频/磁盘录音与stem文件零删除",
        tx_id,
        project_id,
        clip_id,
        s.removed_track_ids.len(),
        s.removed_separation_refs,
        s.soft_deleted_recording_ids.len(),
        s.kept_global_track_ids,
        out.ui.selected_clip_id,
        out.ui.selected_track_id,
        out.ui.active_voice,
        started.elapsed().as_millis()
    ));
    Ok(out)
}

#[tauri::command]
pub fn restore_deleted_clip(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
) -> CmdResult<ProjectData> {
    let tx_id = store::new_id("tx");
    let dir = project_dir_for(&state, &project_id)?;
    let dir_c = dir.clone();
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        restore_deleted_clip_in(&dir_c, p, &clip_id)
    })?;
    logging::info(&format!(
        "clip 墓碑恢复事务提交 tx={} project={} clipId={} clips={} recTracks={}",
        tx_id,
        project_id,
        clip_id,
        out.clips.len(),
        out.tracks.iter().filter(|t| t.kind == "recording").count()
    ));
    Ok(out)
}

#[tauri::command]
pub fn delete_voice_group(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        delete_voice_group_in(p, &clip_id)
    })?;
    logging::info(&format!(
        "voice_group 删除(非破坏) project={} clipId={} 背景轨/原视频/混合音频保留",
        project_id, clip_id
    ));
    Ok(out)
}

#[tauri::command]
pub fn delete_clip_recording(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    recording_id: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        delete_recording_in(p, &clip_id, &recording_id)
    })?;
    logging::info(&format!(
        "recording 删除(非破坏) project={} clipId={} recordingId={}",
        project_id, clip_id, recording_id
    ));
    Ok(out)
}

#[tauri::command]
pub fn delete_voice_track(
    state: State<AppState>,
    project_id: String,
    track_id: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        delete_voice_track_in(p, &track_id)
    })?;
    logging::info(&format!(
        "track 删除原始人声轨(软删除非破坏) project={} trackId={} 物理stem与背景轨保留",
        project_id, track_id
    ));
    Ok(out)
}

#[tauri::command]
pub fn restore_voice_track(
    state: State<AppState>,
    project_id: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        restore_voice_track_in(p)?;
        Ok(())
    })?;
    logging::info(&format!(
        "track 恢复原始人声轨 project={} voiceTracks={}",
        project_id,
        out.tracks.iter().filter(|t| t.kind == "originalVoice" && t.deleted_at.is_none()).count()
    ));
    Ok(out)
}

#[tauri::command]
pub fn rename_track(
    state: State<AppState>,
    project_id: String,
    track_id: String,
    label: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        rename_track_in(p, &track_id, &label)
    })?;
    logging::info(&format!(
        "track 重命名 project={} trackId={} label={}",
        project_id, track_id, label.trim()
    ));
    Ok(out)
}

/// 导出单独录音到用户通过系统对话框选择的路径（不删除、不修改原录音文件）。
/// 使用非阻塞回调式保存对话框（与 pick_video_file 同一安全模式），返回 Some(目标路径) 或 None(用户取消)。
#[tauri::command]
pub async fn export_clip_recording(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    recording_id: String,
) -> CmdResult<Option<String>> {
    use tauri_plugin_dialog::DialogExt;

    let dir = project_dir_for(&state, &project_id)?;
    let p = store::read_json::<ProjectData>(&dir.join("project.json"))
        .ok_or_else(|| "项目文件缺失或损坏".to_string())?;

    // 显式查找未删除录音与对应轨道自定义名称
    let mut found: Option<(String, String)> = None;
    for c in &p.clips {
        for r in &c.recordings {
            if r.recording_id == recording_id && r.deleted_at.is_none() {
                let custom = p
                    .tracks
                    .iter()
                    .find(|t| t.recording_id.as_deref() == Some(recording_id.as_str()) && t.deleted_at.is_none())
                    .and_then(|t| t.label.clone());
                found = Some((
                    r.rel_path.clone(),
                    custom.unwrap_or_else(|| format!("{}.wav", r.recording_id)),
                ));
            }
        }
    }
    let (src_rel, default_name) =
        found.ok_or_else(|| format!("找不到该个人录音：{}", recording_id))?;
    if !is_safe_rel_path(&src_rel) || !src_rel.starts_with("recordings/") {
        return Err("录音文件路径不合法".to_string());
    }
    let src_abs = dir.join(&src_rel);
    if !src_abs.is_file() {
        return Err("录音源文件不存在，无法导出".to_string());
    }

    let safe_name = default_name
        .chars()
        .map(|c| if c == '/' || c == '\\' || c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|' { '_' } else { c })
        .collect::<String>();
    let default_file_name = if safe_name.to_ascii_lowercase().ends_with(".wav") {
        safe_name
    } else {
        format!("{}.wav", safe_name)
    };

    let (tx, mut rx) = tauri::async_runtime::channel::<Option<std::path::PathBuf>>(1);
    app.dialog()
        .file()
        .add_filter("WAV 音频", &["wav"])
        .set_file_name(default_file_name)
        .save_file(move |path| {
            let pb = path.and_then(|fp| fp.into_path().ok());
            let _ = tx.try_send(pb);
        });

    let picked = rx.recv().await.flatten();
    match picked {
        None => Ok(None),
        Some(dest_pb) => {
            let mut dest = dest_pb;
            if dest.extension().is_none() {
                dest.set_extension("wav");
            }
            let dest_str = dest.to_string_lossy().to_string();
            std::fs::copy(&src_abs, &dest).map_err(|e| format!("导出录音复制失败：{}", e))?;
            logging::info(&format!(
                "recording 导出成功 recordingId={} dest={}",
                recording_id, dest_str
            ));
            Ok(Some(dest_str))
        }
    }
}

#[tauri::command]
pub fn update_recording_delay(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    recording_id: String,
    delay_ms: i32,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        update_recording_delay_in(p, &clip_id, &recording_id, delay_ms)
    })?;
    logging::info(&format!(
        "recording 延迟校准 project={} clipId={} recordingId={} delayMs={}",
        project_id, clip_id, recording_id, delay_ms
    ));
    Ok(out)
}

#[tauri::command]
pub fn set_clip_voice(
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    active_voice: String,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        let valid = active_voice == "original"
            || p.clips
                .iter()
                .filter(|c| c.clip_id == clip_id)
                .flat_map(|c| c.recordings.iter())
                .any(|r| r.recording_id == active_voice && r.deleted_at.is_none());
        if !valid {
            return Err("无效的人声选择".to_string());
        }
        if let Some(clip) = p.clips.iter_mut().find(|c| c.clip_id == clip_id) {
            clip.active_recording_id = if active_voice == "original" {
                None
            } else {
                Some(active_voice.clone())
            };
        }
        p.ui.selected_clip_id = Some(clip_id.clone());
        p.ui.active_voice = Some(active_voice);
        Ok(())
    })?;
    Ok(out)
}

#[tauri::command]
pub fn restore_clip_state(
    state: State<AppState>,
    project_id: String,
    snapshot: ClipSnapshot,
) -> CmdResult<ProjectData> {
    let dir = project_dir_for(&state, &project_id)?;
    let dir_c = dir.clone();
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        apply_clip_snapshot_in(&dir_c, p, &snapshot)
    })?;
    logging::info(&format!(
        "clip 撤销/重做恢复快照 project={} clips={}",
        project_id,
        out.clips.len()
    ));
    Ok(out)
}

/// 将编码后的录音字节转换为 48kHz 单声道 WAV 写入磁盘（独立文件名，绝不覆盖）。
/// 只操作文件与纯数据，不修改 `project.json`，便于外层读取最新项目状态后再追加引用。
pub fn write_recording_wav(
    dir: &Path,
    clip_id: &str,
    taken_ids: &[String],
    bytes: &[u8],
    format_ext: &str,
) -> Result<Recording, String> {
    if bytes.is_empty() {
        return Err("录音数据为空，未生成有效音频".to_string());
    }
    if bytes.len() > MAX_RECORDING_BYTES {
        return Err("录音文件过大（超过 64 MB）".to_string());
    }
    let ext = match format_ext.to_ascii_lowercase().as_str() {
        "webm" => "webm",
        "ogg" | "opus" => "ogg",
        "mp4" | "m4a" => "mp4",
        "wav" => "wav",
        other => return Err(format!("不支持的录音容器格式：{}", other)),
    };

    let rec_id = make_unique_id("rec", taken_ids);
    let rel_dir = format!("recordings/{}", clip_id);
    let abs_dir = dir.join(&rel_dir);
    std::fs::create_dir_all(&abs_dir).map_err(|e| format!("创建录音目录失败：{}", e))?;

    let final_rel = format!("{}/{}.wav", rel_dir, rec_id);
    let final_abs = dir.join(&final_rel);
    if final_abs.exists() {
        return Err(format!("目标录音文件已存在（拒绝覆盖）：{}", final_rel));
    }

    let input_abs = abs_dir.join(format!("{}.input.{}", rec_id, ext));
    let part_abs = abs_dir.join(format!("{}.part.wav", rec_id));
    let _ = std::fs::remove_file(&part_abs);
    std::fs::write(&input_abs, bytes).map_err(|e| format!("写入录音临时文件失败：{}", e))?;

    let ffmpeg = crate::media::resolve_tool("ffmpeg")
        .ok_or_else(|| "未找到 FFmpeg，无法保存录音".to_string())?;
    let input_clone = input_abs.clone();
    let part_clone = part_abs.clone();
    let ffmpeg_parent = ffmpeg.parent().map(|p| p.to_path_buf());

    let handle = std::thread::spawn(move || -> Result<(), String> {
        let mut cmd = std::process::Command::new(&ffmpeg);
        cmd.args([
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            &input_clone.to_string_lossy(),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            &part_clone.to_string_lossy(),
        ]);
        if let Some(parent) = ffmpeg_parent {
            cmd.current_dir(parent);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000);
        }
        let output = cmd
            .output()
            .map_err(|e| format!("启动 FFmpeg 转码录音失败：{}", e))?;
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            let tail: String = stderr
                .chars()
                .rev()
                .take(500)
                .collect::<String>()
                .chars()
                .rev()
                .collect();
            return Err(format!("FFmpeg 解码录音失败：{}", tail));
        }
        Ok(())
    });

    let conv_result = handle
        .join()
        .map_err(|_| "录音转码线程异常退出".to_string())?;
    if let Err(msg) = conv_result {
        let _ = std::fs::remove_file(&input_abs);
        let _ = std::fs::remove_file(&part_abs);
        return Err(msg);
    }

    let header = match waveform::parse_wav_header(&part_abs) {
        Ok(h) => h,
        Err(e) => {
            let _ = std::fs::remove_file(&input_abs);
            let _ = std::fs::remove_file(&part_abs);
            return Err(format!("录音 WAV 解析失败：{}", e));
        }
    };
    if header.total_frames == 0 || header.duration_sec <= 0.0 {
        let _ = std::fs::remove_file(&input_abs);
        let _ = std::fs::remove_file(&part_abs);
        return Err("录音时长为 0，麦克风未采集到有效声音数据".to_string());
    }

    std::fs::rename(&part_abs, &final_abs).map_err(|e| format!("发布录音文件失败：{}", e))?;
    let _ = std::fs::remove_file(&input_abs);

    Ok(Recording {
        recording_id: rec_id,
        rel_path: final_rel,
        created_at: logging::now_iso(),
        duration_sec: Some((header.duration_sec * 1000.0).round() / 1000.0),
        sample_rate: Some(header.sample_rate),
        channels: Some(u32::from(header.channels)),
        delay_ms: 0,
        deleted_at: None,
    })
}

pub fn attach_recording_to_clip(
    project: &mut ProjectData,
    clip_id: &str,
    rec: &Recording,
    delay_ms: i32,
    expected_dur_hint: Option<f64>,
) -> Result<(), String> {
    if !(-2000..=2000).contains(&delay_ms) {
        return Err("录音延迟校准须在 -2000 ~ 2000 ms 之间".to_string());
    }
    let duration = rec.duration_sec.unwrap_or(0.0);
    if let Some(hint) = expected_dur_hint {
        if hint > 1.0 && duration < hint * 0.3 {
            logging::warn(&format!(
                "录音时长 {}s 明显短于预计片段时长 {}s（可能提前停止或麦克风静音）",
                duration, hint
            ));
        }
    }
    let mut full_rec = rec.clone();
    full_rec.delay_ms = delay_ms;
    let clip = project
        .clips
        .iter_mut()
        .find(|c| c.clip_id == clip_id)
        .ok_or_else(|| format!("找不到学习片段：{}", clip_id))?;
    clip.recordings.push(full_rec.clone());
    clip.active_recording_id = Some(full_rec.recording_id.clone());
    clip.voice_group_deleted = false;
    project.ui.selected_clip_id = Some(clip_id.to_string());
    project.ui.active_voice = Some(full_rec.recording_id.clone());
    reconcile_clip_domain_in(project);
    Ok(())
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveRecordingRequest {
    pub clip_id: String,
    pub audio_base64: String,
    pub format_ext: String,
    #[serde(default)]
    pub delay_ms: i32,
    #[serde(default)]
    pub duration_hint_sec: Option<f64>,
}

#[tauri::command]
pub async fn save_recording(
    state: State<'_, AppState>,
    project_id: String,
    request: SaveRecordingRequest,
) -> CmdResult<ProjectData> {
    if !(-2000..=2000).contains(&request.delay_ms) {
        return Err("录音延迟校准须在 -2000 ~ 2000 ms 之间".to_string());
    }
    if request.audio_base64.len() > (MAX_RECORDING_BYTES * 4 / 3 + 16) {
        return Err("录音数据超过大小上限".to_string());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(request.audio_base64.as_bytes())
        .map_err(|e| format!("录音数据编码无效：{}", e))?;
    let dir = project_dir_for(&state, &project_id)?;

    // 先确认片段存在，再落盘生成独立 WAV
    let taken_and_check = store::read_json::<ProjectData>(&dir.join("project.json"))
        .ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    if !taken_and_check.clips.iter().any(|c| c.clip_id == request.clip_id) {
        return Err(format!("找不到学习片段：{}", request.clip_id));
    }
    let taken: Vec<String> = taken_and_check
        .clips
        .iter()
        .flat_map(|c| c.recordings.iter().map(|r| r.recording_id.clone()))
        .collect();

    let dir_clone = dir.clone();
    let out_clip_id = request.clip_id.clone();
    let out_delay_ms = request.delay_ms;
    let out_hint = request.duration_hint_sec;
    let req_for_disk = request;
    let rec = tauri::async_runtime::spawn_blocking(move || {
        write_recording_wav(&dir_clone, &req_for_disk.clip_id, &taken, &bytes, &req_for_disk.format_ext)
    })
    .await
    .map_err(|e| format!("录音保存线程异常：{}", e))??;

    // 重新读取磁盘上最新 project.json 后仅追加录音引用，绝不覆盖录音期间的字幕/其他更新
    let out = store::mutate_project_file(&dir.join("project.json"), |p| {
        attach_recording_to_clip(p, &out_clip_id, &rec, out_delay_ms, out_hint)
    })?;
    let clip_rel = dir.join(&rec.rel_path);

    logging::info(&format!(
        "record 保存完成 project={} clipId={} recordingId={} dur={:.3}s sr={} ch={} delayMs={} path={}",
        project_id,
        out_clip_id,
        rec.recording_id,
        rec.duration_sec.unwrap_or(0.0),
        rec.sample_rate.unwrap_or(0),
        rec.channels.unwrap_or(0),
        out_delay_ms,
        clip_rel.display()
    ));
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{default_tracks, AiState, Separation, Source, UiState, VideoInfo};

    fn test_project(dur: f64) -> ProjectData {
        ProjectData {
            format: "english-shadow-project".into(),
            schema_version: 1,
            project_id: "prj_test".into(),
            display_name: "test".into(),
            created_at: logging::now_iso(),
            updated_at: logging::now_iso(),
            source: Source {
                video: VideoInfo {
                    rel_path: "source/original_video.mp4".into(),
                    duration_sec: dur,
                    width: 1280,
                    height: 720,
                    fps: 30.0,
                    ..Default::default()
                },
                audio: None,
            },
            subtitles: None,
            separation: Separation {
                status: "done".into(),
                range_start_sec: Some(100.0),
                range_end_sec: Some(160.0),
                ..Default::default()
            },
            clips: Vec::new(),
            deleted_clips: Vec::new(),
            tracks: {
                let mut t = default_tracks();
                t.push(Track {
                    track_id: "trk_bg".into(),
                    kind: "background".into(),
                    rel_path: Some("audio/separations/s1/background.wav".into()),
                    clip_id: None,
                    recording_id: None,
                    gain_db: -3.0,
                    locked: true,
                    label: None,
                    deleted_at: None,
                });
                t
            },
            ui: UiState::default(),
            ai_state: AiState::default(),
            subtitle_tracks: Vec::new(),
            active_subtitle_track_id: None,
            secondary_subtitle_track_id: None,
        }
    }

    fn tmp_dir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("es_clips_{}_{}", tag, std::process::id()));
        let _ = std::fs::create_dir_all(&d);
        d
    }

    fn write_sine_wav_bytes(seconds: f64, freq: f64) -> Vec<u8> {
        let sr = 44100u32;
        let n = (sr as f64 * seconds) as usize;
        let mut samples = Vec::with_capacity(n * 2);
        for i in 0..n {
            let t = i as f64 / sr as f64;
            let v = (t * freq * 2.0 * std::f64::consts::PI).sin() * 0.4;
            let s = (v * i16::MAX as f64) as i16;
            samples.extend_from_slice(&s.to_le_bytes());
        }
        let data_len = samples.len() as u32;
        let mut out = Vec::new();
        out.extend_from_slice(b"RIFF");
        out.extend_from_slice(&(36 + data_len).to_le_bytes());
        out.extend_from_slice(b"WAVEfmt ");
        out.extend_from_slice(&16u32.to_le_bytes());
        out.extend_from_slice(&1u16.to_le_bytes());
        out.extend_from_slice(&1u16.to_le_bytes());
        out.extend_from_slice(&sr.to_le_bytes());
        out.extend_from_slice(&(sr * 2).to_le_bytes());
        out.extend_from_slice(&2u16.to_le_bytes());
        out.extend_from_slice(&16u16.to_le_bytes());
        out.extend_from_slice(b"data");
        out.extend_from_slice(&data_len.to_le_bytes());
        out.extend_from_slice(&samples);
        out
    }

    #[test]
    fn clip_bounds_and_lifecycle_non_destructive() {
        let mut p = test_project(1000.0);
        assert!(create_clip_in(&mut p, 100.0, 99.0).is_err());
        assert!(create_clip_in(&mut p, 100.0, 100.1).is_err());
        assert!(create_clip_in(&mut p, -1.0, 20.0).is_err());
        assert!(create_clip_in(&mut p, 990.0, 1010.0).is_err());

        let c1 = create_clip_in(&mut p, 110.0, 120.0).unwrap();
        let c2 = create_clip_in(&mut p, 130.0, 145.0).unwrap();
        assert_eq!(p.clips.len(), 2);
        assert_ne!(c1.clip_id, c2.clip_id);

        // 模拟一条录音引用（测试非破坏删除与快照恢复时写入假文件以满足存在性校验）
        let dir = tmp_dir("nondestruct");
        let rel = format!("recordings/{}/rec_test01.wav", c1.clip_id);
        std::fs::create_dir_all(dir.join(&rel).parent().unwrap()).unwrap();
        std::fs::write(dir.join(&rel), b"RIFFfake").unwrap();
        p.clips[0].recordings.push(Recording {
            recording_id: "rec_test01".into(),
            rel_path: rel.clone(),
            created_at: logging::now_iso(),
            duration_sec: Some(10.0),
            sample_rate: Some(48000),
            channels: Some(1),
            delay_ms: 0,
            deleted_at: None,
        });
        sync_clip_tracks(&mut p);
        assert!(p.tracks.iter().any(|t| t.kind == "recording"));

        let snap = ClipSnapshot {
            separation: None,
            deleted_clips: None,
            clips: p.clips.clone(),
            tracks: p.tracks.clone(),
            selected_clip_id: p.ui.selected_clip_id.clone(),
            active_voice: Some("rec_test01".into()),
            selected_track_id: p.ui.selected_track_id.clone(),
        };

        delete_voice_group_in(&mut p, &c1.clip_id).unwrap();
        assert!(p.clips[0].voice_group_deleted);
        assert!(p.clips[0].recordings[0].deleted_at.is_some());
        assert!(!p.tracks.iter().any(|t| t.kind == "recording"));
        assert!(p.tracks.iter().any(|t| t.kind == "background" && t.locked));
        assert!(dir.join(&rel).is_file(), "非破坏删除不能删除磁盘文件");

        apply_clip_snapshot_in(&dir, &mut p, &snap).unwrap();
        assert_eq!(p.clips[0].recordings[0].deleted_at, None);
        assert!(!p.clips[0].voice_group_deleted);
        assert!(p.tracks.iter().any(|t| t.kind == "recording"));

        // 路径穿越必须被拒绝
        let mut bad = snap.clone();
        bad.clips[0].recordings[0].rel_path = "../outside.wav".into();
        assert!(apply_clip_snapshot_in(&dir, &mut p, &bad).is_err());

        // 伪造 background locked=false 的快照仍强制 locked=true
        let mut bad_lock = snap.clone();
        for t in bad_lock.tracks.iter_mut() {
            if t.kind == "background" {
                t.locked = false;
            }
        }
        apply_clip_snapshot_in(&dir, &mut p, &bad_lock).unwrap();
        assert!(p.tracks.iter().find(|t| t.kind == "background").unwrap().locked);

        delete_clip_in(&mut p, &c1.clip_id).unwrap();
        assert_eq!(p.clips.len(), 1);
        assert!(dir.join(&rel).is_file(), "删除片段也不物理删除录音文件");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn recording_bytes_convert_to_wav_and_never_overwrite() {
        let dir = tmp_dir("recconv");
        let mut p = test_project(1000.0);
        let clip = create_clip_in(&mut p, 112.0, 122.0).unwrap();

        let wav_bytes = write_sine_wav_bytes(2.0, 440.0);
        let mut r1 = write_recording_wav(&dir, &clip.clip_id, &[], &wav_bytes, "wav")
            .expect("first recording save failed");
        attach_recording_to_clip(&mut p, &clip.clip_id, &r1, 80, Some(10.0)).unwrap();
        r1.delay_ms = 80;
        let path1 = dir.join(&r1.rel_path);
        assert!(path1.is_file());
        assert!((r1.duration_sec.unwrap() - 2.0).abs() < 0.05);
        assert_eq!(r1.sample_rate, Some(48000));
        assert_eq!(r1.channels, Some(1));
        assert_eq!(r1.delay_ms, 80);

        let taken_ids: Vec<String> = p.clips[0].recordings.iter().map(|r| r.recording_id.clone()).collect();
        let r2 = write_recording_wav(&dir, &clip.clip_id, &taken_ids, &wav_bytes, "wav")
            .expect("second recording save failed");
        attach_recording_to_clip(&mut p, &clip.clip_id, &r2, -50, Some(10.0)).unwrap();
        let path2 = dir.join(&r2.rel_path);
        assert_ne!(r1.recording_id, r2.recording_id);
        assert_ne!(path1, path2);
        assert!(path1.is_file() && path2.is_file(), "旧版本录音必须保留不被覆盖");
        assert_eq!(p.clips[0].recordings.len(), 2);
        assert_eq!(p.ui.active_voice.as_deref(), Some(r2.recording_id.as_str()));

        // 拒绝非法扩展与超大/空数据
        assert!(write_recording_wav(&dir, &clip.clip_id, &taken_ids, &wav_bytes, "exe").is_err());
        assert!(write_recording_wav(&dir, &clip.clip_id, &taken_ids, &[], "wav").is_err());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn voice_track_soft_delete_restore_and_selection_cleanup() {
        let mut p = test_project(1000.0);
        let mut trks = default_tracks();
        trks.push(Track {
            track_id: "trk_bg".into(),
            kind: "background".into(),
            rel_path: Some("audio/b.wav".into()),
            clip_id: None,
            recording_id: None,
            gain_db: 0.0,
            locked: true,
            label: None,
            deleted_at: None,
        });
        trks.push(Track {
            track_id: "trk_voice".into(),
            kind: "originalVoice".into(),
            rel_path: Some("audio/v.wav".into()),
            clip_id: None,
            recording_id: None,
            gain_db: -2.0,
            locked: false,
            label: None,
            deleted_at: None,
        });
        p.tracks = trks;
        p.ui.selected_track_id = Some("trk_voice".into());

        let snap = ClipSnapshot {
            separation: None,
            deleted_clips: None,
            clips: p.clips.clone(),
            tracks: p.tracks.clone(),
            selected_clip_id: p.ui.selected_clip_id.clone(),
            active_voice: p.ui.active_voice.clone(),
            selected_track_id: p.ui.selected_track_id.clone(),
        };

        // 背景轨不能被 delete_voice_track_in 删除
        assert!(delete_voice_track_in(&mut p, "trk_bg").is_err());
        assert!(p.tracks.iter().any(|t| t.kind == "background" && t.deleted_at.is_none()));

        delete_voice_track_in(&mut p, "trk_voice").unwrap();
        assert!(p.tracks.iter().find(|t| t.track_id == "trk_voice").unwrap().deleted_at.is_some());
        assert_eq!(p.ui.selected_track_id, None, "被删音轨选中引用必须立即清除");

        // 重命名录音轨并验证持久于 sync_clip_tracks
        rename_track_in(&mut p, "trk_bg", "自定义背景名").unwrap();
        assert_eq!(p.tracks.iter().find(|t| t.track_id == "trk_bg").unwrap().label.as_deref(), Some("自定义背景名"));
        assert!(rename_track_in(&mut p, "trk_bg", "  ").is_ok());
        assert_eq!(p.tracks.iter().find(|t| t.track_id == "trk_bg").unwrap().label, None);

        // 通过快照撤销恢复 trk_voice 的 deleted_at 与选中状态
        apply_clip_snapshot_in(Path::new("."), &mut p, &snap).unwrap();
        let vt = p.tracks.iter().find(|t| t.track_id == "trk_voice").unwrap();
        assert!(vt.deleted_at.is_none());
        assert_eq!(p.ui.selected_track_id.as_deref(), Some("trk_voice"));

        // restore_voice_track_in 直接恢复入口
        delete_voice_track_in(&mut p, "trk_voice").unwrap();
        assert!(restore_voice_track_in(&mut p).unwrap());
        assert!(p.tracks.iter().find(|t| t.track_id == "trk_voice").unwrap().deleted_at.is_none());
    }

    #[test]
    fn cascade_delete_prunes_separation_intervals_and_restores_snapshot() {
        let tmp = std::env::temp_dir().join(format!("es_sep_del_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(tmp.join("recordings")).unwrap();
        std::fs::create_dir_all(tmp.join("audio/separations/sep_a")).unwrap();
        std::fs::create_dir_all(tmp.join("audio/separations/sep_b")).unwrap();
        let mut p = test_project(100.0);
        // 模拟已完成分离的项目：包含全局背景轨与原人声轨
        p.tracks.push(Track {
            track_id: "trk_bg".into(), kind: "background".into(),
            rel_path: Some("audio/separations/sep_b/background.wav".into()),
            clip_id: None, recording_id: None, gain_db: 0.0, locked: true, label: None, deleted_at: None,
        });
        p.tracks.push(Track {
            track_id: "trk_voice".into(), kind: "originalVoice".into(),
            rel_path: Some("audio/separations/sep_b/voice.wav".into()),
            clip_id: None, recording_id: None, gain_db: 0.0, locked: false, label: None, deleted_at: None,
        });
        // 模拟分离产物 stem 文件真实存在
        for rel in ["audio/separations/sep_a/background.wav", "audio/separations/sep_a/voice.wav",
                    "audio/separations/sep_b/background.wav", "audio/separations/sep_b/voice.wav"] {
            std::fs::write(tmp.join(rel), b"RIFFxxxx").unwrap();
        }
        let ca = create_clip_in(&mut p, 2.0, 8.0).unwrap();
        let cb = create_clip_in(&mut p, 10.0, 16.0).unwrap();
        let cc = create_clip_in(&mut p, 20.0, 26.0).unwrap();
        for i in 0..2 {
            let cid = ca.clip_id.clone();
            add_recording_for_test(&tmp, &mut p, &cid, &format!("rec_a_{i}"));
        }
        add_recording_for_test(&tmp, &mut p, &cb.clip_id, "rec_b_0");
        // 让 B 先分离（当前激活 [10,16]），A 后分离（当前激活 [2,8]，B 进 history，均绑定 clipId）
        p.separation.status = "done".into();
        p.separation.range_start_sec = Some(10.0);
        p.separation.range_end_sec = Some(16.0);
        p.separation.clip_id = Some(cb.clip_id.clone());
        p.separation.background = Some(crate::model::StemInfo { rel_path: "audio/separations/sep_b/background.wav".into(), sample_rate: Some(48000), channels: Some(2), duration_sec: Some(6.0) });
        p.separation.voice = Some(crate::model::StemInfo { rel_path: "audio/separations/sep_b/voice.wav".into(), sample_rate: Some(48000), channels: Some(2), duration_sec: Some(6.0) });
        p.separation.history.push(crate::model::SeparationHistoryEntry {
            sep_id: "sep_a".into(),
            clip_id: Some(ca.clip_id.clone()),
            engine: Some("bandit-v2".into()),
            model: None,
            provider: None,
            hop_sec: None,
            start_sec: 2.0,
            end_sec: 8.0,
            completed_at: None,
            elapsed_sec: None,
            background: crate::model::StemInfo { rel_path: "audio/separations/sep_a/background.wav".into(), sample_rate: Some(48000), channels: Some(2), duration_sec: Some(6.0) },
            voice: crate::model::StemInfo { rel_path: "audio/separations/sep_a/voice.wav".into(), sample_rate: Some(48000), channels: Some(2), duration_sec: Some(6.0) },
        });
        // 将 A 设为当前激活，B 放入 history（模拟 A 为最近分离）
        let a_entry = p.separation.history.remove(0);
        let b_entry = crate::separation::current_as_history_entry(&p).unwrap();
        p.separation.history.push(b_entry);
        p.separation.range_start_sec = Some(a_entry.start_sec);
        p.separation.range_end_sec = Some(a_entry.end_sec);
        p.separation.clip_id = Some(ca.clip_id.clone());
        p.separation.background = Some(a_entry.background.clone());
        p.separation.voice = Some(a_entry.voice.clone());

        // 删除 A：A 的分离区间与 history 被清理，激活切回 B，全局轨保留，A 的磁盘 stem 保留
        let sum = cascade_delete_clip_in(&mut p, &ca.clip_id).unwrap();
        assert!(sum.removed_separation_refs >= 1);
        assert_eq!(p.separation.range_start_sec, Some(10.0));
        assert_eq!(p.separation.range_end_sec, Some(16.0));
        assert_eq!(p.separation.clip_id.as_deref(), Some(cb.clip_id.as_str()));
        assert!(!p.separation.history.iter().any(|h| h.clip_id.as_deref() == Some(ca.clip_id.as_str())));
        assert!(p.tracks.iter().any(|t| t.kind == "background"));
        assert!(p.tracks.iter().any(|t| t.kind == "originalVoice"));
        assert!(tmp.join("audio/separations/sep_a/background.wav").is_file(), "磁盘 stem 文件必须保留");

        // 恢复 A：分离快照还原，A 的区间与 B 的历史均恢复
        restore_deleted_clip_in(&tmp, &mut p, &ca.clip_id).unwrap();
        assert_eq!(p.separation.range_start_sec, Some(2.0));
        assert_eq!(p.separation.range_end_sec, Some(8.0));
        assert_eq!(p.separation.clip_id.as_deref(), Some(ca.clip_id.as_str()));

        // 再次删除 A 且不恢复，只留 B；随后删除 C（未分离片段）不影响 B 的分离区间
        cascade_delete_clip_in(&mut p, &ca.clip_id).unwrap();
        cascade_delete_clip_in(&mut p, &cc.clip_id).unwrap();
        assert_eq!(p.separation.range_start_sec, Some(10.0));
        assert_eq!(p.separation.range_end_sec, Some(16.0));
        assert_eq!(p.separation.clip_id.as_deref(), Some(cb.clip_id.as_str()));

        let _ = std::fs::remove_dir_all(&tmp);
    }

    fn add_recording_for_test(dir: &std::path::Path, p: &mut ProjectData, clip_id: &str, rec_id: &str) {
        let rel = format!("recordings/{rec_id}.wav");
        std::fs::create_dir_all(dir.join("recordings")).unwrap();
        std::fs::write(dir.join(&rel), b"RIFFdata").unwrap();
        if let Some(c) = p.clips.iter_mut().find(|c| c.clip_id == clip_id) {
            c.recordings.push(Recording {
                recording_id: rec_id.to_string(),
                rel_path: rel,
                created_at: "2026-12-25T00:00:00Z".into(),
                duration_sec: Some(4.0),
                sample_rate: Some(48000),
                channels: Some(1),
                delay_ms: 0,
                deleted_at: None,
            });
            c.active_recording_id = Some(rec_id.to_string());
        }
        sync_clip_tracks(p);
    }

    #[test]
    fn id_patterns_match_schema() {
        let taken: Vec<String> = vec![];
        for prefix in ["clip", "rec", "trk"] {
            let id = make_unique_id(prefix, &taken);
            assert!(is_hex_alnum_id(&id, &format!("{}_", prefix)), "bad id {}", id);
        }
    }

    fn add_real_rec(dir: &Path, p: &mut ProjectData, clip_id: &str, tag: &str) -> String {
        let bytes = write_sine_wav_bytes(1.2, 440.0);
        let taken: Vec<String> = p
            .clips
            .iter()
            .flat_map(|c| c.recordings.iter().map(|r| r.recording_id.clone()))
            .collect();
        let rec = write_recording_wav(dir, clip_id, &taken, &bytes, "wav").unwrap();
        let rid = rec.recording_id.clone();
        attach_recording_to_clip(p, clip_id, &rec, 0, Some(10.0)).unwrap();
        let _ = tag;
        rid
    }

    fn assert_consistent(p: &ProjectData) {
        let active_recs: std::collections::HashSet<&str> = p
            .clips
            .iter()
            .flat_map(|c| c.recordings.iter())
            .filter(|r| r.deleted_at.is_none())
            .map(|r| r.recording_id.as_str())
            .collect();
        let mut track_ids = std::collections::HashSet::new();
        for t in &p.tracks {
            assert!(track_ids.insert(&t.track_id), "重复 trackId：{}", t.track_id);
            if t.kind == "recording" {
                let owner_ok = p.clips.iter().any(|c| {
                    Some(c.clip_id.as_str()) == t.clip_id.as_deref()
                        && c.recordings.iter().any(|r| {
                            Some(r.recording_id.as_str()) == t.recording_id.as_deref()
                                && r.deleted_at.is_none()
                        })
                });
                assert!(owner_ok, "孤儿录音轨未清理：{:?}", t);
                assert!(active_recs.contains(t.recording_id.as_deref().unwrap()));
            } else {
                assert!(t.clip_id.is_none(), "全局轨不应绑定片段：{:?}", t);
            }
        }
        if let Some(sid) = &p.ui.selected_clip_id {
            assert!(p.clips.iter().any(|c| &c.clip_id == sid), "选中片段悬空");
        }
        if let Some(sid) = &p.ui.selected_track_id {
            assert!(
                p.tracks.iter().any(|t| &t.track_id == sid && t.deleted_at.is_none()),
                "选中音轨悬空"
            );
        }
        if let Some(av) = &p.ui.active_voice {
            assert!(av == "original" || active_recs.contains(av.as_str()), "activeVoice 悬空");
        }
    }

    #[test]
    fn cascade_delete_abc_full_lifecycle_and_reopen() {
        let dir = tmp_dir("abc_cascade");
        let pj_path = dir.join("project.json");
        let mut p = test_project(1000.0);
        // 构造全局共享轨：trk_mix（原始混合）、trk_bg（背景声，locked）、trk_voice（原始人声）
        let mut trks = default_tracks();
        trks.push(Track {
            track_id: "trk_bg".into(),
            kind: "background".into(),
            rel_path: Some("audio/b.wav".into()),
            clip_id: None,
            recording_id: None,
            gain_db: -1.5,
            locked: true,
            label: Some("背景声".into()),
            deleted_at: None,
        });
        trks.push(Track {
            track_id: "trk_voice".into(),
            kind: "originalVoice".into(),
            rel_path: Some("audio/v.wav".into()),
            clip_id: None,
            recording_id: None,
            gain_db: -2.0,
            locked: false,
            label: None,
            deleted_at: None,
        });
        p.tracks = trks;
        std::fs::write(dir.join("source_dummy"), b"keep").unwrap();

        let ca = create_clip_in(&mut p, 100.0, 112.0).unwrap();
        let cb = create_clip_in(&mut p, 130.0, 142.0).unwrap();
        let cc = create_clip_in(&mut p, 160.0, 172.0).unwrap();
        let a1 = add_real_rec(&dir, &mut p, &ca.clip_id, "a1");
        let a2 = add_real_rec(&dir, &mut p, &ca.clip_id, "a2");
        let b1 = add_real_rec(&dir, &mut p, &cb.clip_id, "b1");
        // 选中 A 并处于 A 的录音人声来源；选中的音轨设为 A 的某条录音轨
        p.ui.selected_clip_id = Some(ca.clip_id.clone());
        p.ui.active_voice = Some(a2.clone());
        p.ui.selected_track_id = p
            .tracks
            .iter()
            .find(|t| t.kind == "recording" && t.recording_id.as_deref() == Some(&a1))
            .map(|t| t.track_id.clone());
        store::write_json_atomic(&pj_path, &p).unwrap();

        // 1) 统一事务删除 A（通过磁盘 mutate_project_file 提交）
        let deleted = store::mutate_project_file(&pj_path, |cur| {
            cascade_delete_clip_in(cur, &ca.clip_id).map(|_| ())
        })
        .unwrap();
        assert_eq!(deleted.clips.len(), 2, "A 必须从活跃片段移除");
        assert!(deleted.clips.iter().all(|c| c.clip_id != ca.clip_id));
        assert!(deleted.clips.iter().any(|c| c.clip_id == cb.clip_id));
        assert!(deleted.clips.iter().any(|c| c.clip_id == cc.clip_id));
        assert!(
            !deleted.tracks.iter().any(|t| t.clip_id.as_deref() == Some(&ca.clip_id)),
            "A 的所有片段级轨道必须同步消失"
        );
        for g in ["trk_mix", "trk_bg", "trk_voice"] {
            assert!(
                deleted.tracks.iter().any(|t| t.track_id == g && t.deleted_at.is_none()),
                "全局共享轨必须保留：{}",
                g
            );
        }
        assert!(deleted.tracks.iter().any(|t| t.recording_id.as_deref() == Some(&b1)));
        assert!(!deleted.tracks.iter().any(|t| t.recording_id.as_deref() == Some(&a1) || t.recording_id.as_deref() == Some(&a2)));
        assert_eq!(deleted.ui.active_voice.as_deref(), Some("original"));
        assert_ne!(deleted.ui.selected_clip_id.as_deref(), Some(ca.clip_id.as_str()));
        assert_ne!(deleted.ui.selected_track_id.as_deref(), Some("trk_a_gone"));
        assert_eq!(deleted.deleted_clips.len(), 1, "墓碑必须持久化保存供恢复");
        assert_consistent(&deleted);

        // 磁盘物理录音文件与视频文件引用完全保留
        for r in &p.clips.iter().find(|c| c.clip_id == ca.clip_id).unwrap().recordings {
            assert!(dir.join(&r.rel_path).is_file(), "录音原文件不得物理删除");
        }

        // 2) 模拟退出后重新从磁盘打开 project.json：A 不得复活，孤儿与悬空引用为零
        let reopened: ProjectData = store::read_json(&pj_path).unwrap();
        assert_eq!(reopened.clips.len(), 2);
        assert!(reopened.clips.iter().all(|c| c.clip_id != ca.clip_id));
        assert!(!reopened.tracks.iter().any(|t| t.clip_id.as_deref() == Some(&ca.clip_id)));
        assert_eq!(reopened.tracks.len(), deleted.tracks.len());
        assert_consistent(&reopened);

        // 3) 墓碑恢复（等价撤销恢复完整关系）并再次提交落盘
        let restored = store::mutate_project_file(&pj_path, |cur| {
            restore_deleted_clip_in(&dir, cur, &ca.clip_id)
        })
        .unwrap();
        assert_eq!(restored.clips.len(), 3);
        let ca_restored = restored.clips.iter().find(|c| c.clip_id == ca.clip_id).unwrap();
        assert_eq!(ca_restored.recordings.len(), 2);
        assert!(ca_restored.recordings.iter().all(|r| r.deleted_at.is_none()));
        // 录音 trackId 精确复原
        let old_a_tracks: Vec<String> = p
            .tracks
            .iter()
            .filter(|t| t.clip_id.as_deref() == Some(&ca.clip_id))
            .map(|t| t.track_id.clone())
            .collect();
        for tid in &old_a_tracks {
            assert!(restored.tracks.iter().any(|t| &t.track_id == tid && t.kind == "recording"), "原 trackId 应恢复：{}", tid);
        }
        assert_eq!(restored.ui.selected_clip_id.as_deref(), Some(ca.clip_id.as_str()));
        assert_eq!(restored.deleted_clips.len(), 0);
        assert_consistent(&restored);

        // 4) 快照撤销/重做往返（undo 恢复快照、redo 回无 A 快照）均一致
        let snap_after = ClipSnapshot {
            separation: None,
            deleted_clips: None,
            clips: reopened.clips.clone(),
            tracks: reopened.tracks.clone(),
            selected_clip_id: reopened.ui.selected_clip_id.clone(),
            active_voice: reopened.ui.active_voice.clone(),
            selected_track_id: reopened.ui.selected_track_id.clone(),
        };
        let snap_before = ClipSnapshot {
            separation: None,
            deleted_clips: None,
            clips: p.clips.clone(),
            tracks: p.tracks.clone(),
            selected_clip_id: Some(ca.clip_id.clone()),
            active_voice: Some(a2.clone()),
            selected_track_id: Some(old_a_tracks[0].clone()),
        };
        let redo_state = store::mutate_project_file(&pj_path, |cur| {
            apply_clip_snapshot_in(&dir, cur, &snap_after)
        })
        .unwrap();
        assert!(redo_state.clips.iter().all(|c| c.clip_id != ca.clip_id));
        assert!(!redo_state.tracks.iter().any(|t| t.clip_id.as_deref() == Some(&ca.clip_id)));
        assert_eq!(redo_state.deleted_clips.len(), 1, "快照重做删除也应生成持久墓碑");
        assert_consistent(&redo_state);

        let undo_state = store::mutate_project_file(&pj_path, |cur| {
            apply_clip_snapshot_in(&dir, cur, &snap_before)
        })
        .unwrap();
        assert_eq!(undo_state.clips.len(), 3);
        assert!(!undo_state.deleted_clips.iter().any(|d| d.clip.clip_id == ca.clip_id));
        assert!(undo_state.tracks.iter().any(|t| t.track_id == old_a_tracks[0]));
        assert_consistent(&undo_state);

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn cascade_delete_atomic_rollback_and_historical_orphan_healing() {
        let dir = tmp_dir("atomic_rollback");
        let pj_path = dir.join("project.json");
        let mut p = test_project(1000.0);
        let ca = create_clip_in(&mut p, 100.0, 112.0).unwrap();
        let _ = add_real_rec(&dir, &mut p, &ca.clip_id, "a1");
        // 人为注入历史孤儿录音轨（引用不存在的片段/录音）与悬空 active_voice / selected_clip_id
        p.tracks.push(Track {
            track_id: "trk_orphan_hist".into(),
            kind: "recording".into(),
            rel_path: Some("recordings/ghost.wav".into()),
            clip_id: Some("clip_ghost0001".into()),
            recording_id: Some("rec_ghost0001".into()),
            gain_db: 0.0,
            locked: false,
            label: Some("历史残留轨".into()),
            deleted_at: None,
        });
        p.ui.selected_track_id = Some("trk_orphan_hist".into());
        p.ui.active_voice = Some("rec_ghost0001".into());
        store::write_json_atomic(&pj_path, &p).unwrap();

        // load_project 自愈逻辑：只清理孤儿，不动真实片段/录音/全局轨
        let mut healed = store::read_json::<ProjectData>(&pj_path).unwrap();
        reconcile_clip_domain_in(&mut healed);
        assert!(healed.tracks.iter().all(|t| t.track_id != "trk_orphan_hist"));
        assert_eq!(healed.ui.selected_track_id, None);
        assert_eq!(healed.ui.active_voice.as_deref(), Some("original"));
        assert_eq!(healed.clips.len(), 1);
        assert_consistent(&healed);

        // 模拟中途失败事务：先执行级联删除再返回 Err，磁盘 project.json 必须逐字节不变
        let before_bytes = std::fs::read(&pj_path).unwrap();
        let fail_res = store::mutate_project_file(&pj_path, |cur| {
            cascade_delete_clip_in(cur, &ca.clip_id)?;
            assert_eq!(cur.clips.len(), 0, "闭包内候选副本确实已删掉片段");
            Err("注入事务中途失败".to_string())
        });
        assert!(fail_res.is_err());
        let after_bytes = std::fs::read(&pj_path).unwrap();
        assert_eq!(before_bytes, after_bytes, "事务失败时磁盘文件必须零改动（无部分写入）");

        // 跨片段伪造相同 recordingId 的快照必须被拒绝且不改文件（从 p 中取含录音的最新 ca 副本）
        let ca_with_recs = p.clips.iter().find(|c| c.clip_id == ca.clip_id).unwrap().clone();
        let mut bad_snap = ClipSnapshot {
            separation: None,
            deleted_clips: None,
            clips: vec![ca_with_recs.clone()],
            tracks: Vec::new(),
            selected_clip_id: None,
            active_voice: None,
            selected_track_id: None,
        };
        let mut other_clip = ca_with_recs;
        other_clip.clip_id = "clip_dupcheck2".into();
        bad_snap.clips.push(other_clip);
        let snap_fail = store::mutate_project_file(&pj_path, |cur| {
            apply_clip_snapshot_in(&dir, cur, &bad_snap)
        });
        assert!(snap_fail.is_err());
        assert_eq!(before_bytes, std::fs::read(&pj_path).unwrap());

        let _ = std::fs::remove_dir_all(&dir);
    }

    fn bare_clip(id: &str, s: f64, e: f64) -> Clip {
        Clip {
            clip_id: id.into(),
            label: None,
            order: 0,
            start_sec: s,
            end_sec: e,
            created_at: None,
            active_recording_id: None,
            voice_group_deleted: false,
            recordings: Vec::new(),
        }
    }

    fn stem_info(rel: &str) -> crate::model::StemInfo {
        crate::model::StemInfo {
            rel_path: rel.into(),
            sample_rate: Some(48000),
            channels: Some(2),
            duration_sec: Some(2.0),
        }
    }

    fn touch_stem(dir: &Path, rel: &str) {
        let p = dir.join(rel);
        std::fs::create_dir_all(p.parent().unwrap()).unwrap();
        std::fs::write(p, b"RIFFfake").unwrap();
    }

    fn hist_entry(id: &str, cid: Option<&str>, s: f64, e: f64, completed: &str, bg_rel: &str) -> crate::model::SeparationHistoryEntry {
        crate::model::SeparationHistoryEntry {
            sep_id: id.into(),
            clip_id: cid.map(str::to_string),
            engine: None,
            model: None,
            provider: None,
            hop_sec: None,
            start_sec: s,
            end_sec: e,
            completed_at: Some(completed.into()),
            elapsed_sec: None,
            background: stem_info(bg_rel),
            voice: stem_info(&bg_rel.replace("background.wav", "original_voice.wav")),
        }
    }

    #[test]
    fn legacy_orphan_separation_matches_real_video005_residue_and_clears() {
        let dir = std::env::temp_dir().join(format!("es_legacy_sep_{}_{}", std::process::id(), store::new_id("t")));
        std::fs::create_dir_all(&dir).unwrap();
        let mut p = test_project(1000.0);
        p.clips = Vec::new(); // Video_005 真实形态：片段已全部删除，clips 为空
        // 四条已删除墓碑（与真实 Video_005 数据一致）
        for (cid, s, e, del_at) in [
            ("clip_dead1", 887.89, 896.01, "2026-12-25T09:24:00Z"),
            ("clip_dead2", 873.11, 877.83, "2026-12-25T09:52:34Z"),
            ("clip_dead3", 879.86, 881.4, "2026-12-25T09:53:01Z"),
            ("clip_dead4", 883.49, 885.39, "2026-12-25T09:55:05Z"),
        ] {
            p.deleted_clips.push(DeletedClip {
                clip: bare_clip(cid, s, e),
                deleted_at: del_at.into(),
                recording_tracks: Vec::new(),
                previously_active_recording_ids: Vec::new(),
                separation_snapshot: None,
            });
        }
        // 遗留激活区间 clipId=None [883.49, 885.39]（09:53:24 完成，09:55:05 被删）
        p.separation.status = "done".into();
        p.separation.clip_id = None;
        p.separation.range_start_sec = Some(883.49);
        p.separation.range_end_sec = Some(885.39);
        p.separation.completed_at = Some("2026-12-25T09:53:24Z".into());
        p.separation.background = Some(stem_info("audio/separations/sep_a/background.wav"));
        p.separation.voice = Some(stem_info("audio/separations/sep_a/original_voice.wav"));
        touch_stem(&dir, "audio/separations/sep_a/background.wav");
        touch_stem(&dir, "audio/separations/sep_a/original_voice.wav");
        p.separation.history = vec![
            hist_entry("sep_h1", None, 887.89, 896.01, "2026-12-25T08:19:19Z", "audio/separations/h1/background.wav"),
            hist_entry("sep_h2", None, 873.11, 877.83, "2026-12-25T09:52:18Z", "audio/separations/h2/background.wav"),
            hist_entry("sep_h3", None, 879.86, 881.4, "2026-12-25T09:52:46Z", "audio/separations/h3/background.wav"),
        ];
        for h in p.separation.history.iter() {
            touch_stem(&dir, &h.background.rel_path);
            touch_stem(&dir, &h.voice.rel_path);
        }
        p.tracks.push(Track {
            track_id: "trk_bg".into(), kind: "background".into(),
            rel_path: Some("audio/separations/sep_a/background.wav".into()), clip_id: None, recording_id: None,
            gain_db: 0.0, locked: true, label: None, deleted_at: None,
        });
        p.tracks.push(Track {
            track_id: "trk_voice".into(), kind: "originalVoice".into(),
            rel_path: Some("audio/separations/sep_a/original_voice.wav".into()), clip_id: None, recording_id: None,
            gain_db: 0.0, locked: false, label: None, deleted_at: Some("2026-12-25T11:22:53Z".into()),
        });
        p.ui.selected_track_id = Some("trk_bg".into());

        let rep = reconcile_orphan_separation_in(Some(&dir), &mut p);
        assert_eq!(rep.removed_history, 3);
        assert!(rep.active_cleared && rep.active_switched_to.is_none());
        assert_eq!(p.separation.status, "none");
        assert!(p.separation.background.is_none() && p.separation.voice.is_none());
        assert_eq!(p.separation.range_start_sec, None);
        assert!(p.separation.history.is_empty());
        assert!(p.tracks.iter().any(|t| t.track_id == "trk_bg" && t.rel_path.is_none()));
        assert!(p.tracks.iter().any(|t| t.track_id == "trk_voice" && t.rel_path.is_none() && t.deleted_at.is_some()));
        assert_eq!(p.ui.selected_track_id, None);
        // 磁盘 stem 文件保持非破坏不删除
        assert!(dir.join("audio/separations/sep_a/background.wav").is_file());
        // 幂等：再次执行零变更
        let rep2 = reconcile_orphan_separation_in(Some(&dir), &mut p);
        assert_eq!(rep2, OrphanSeparationCleanup::default());

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn orphan_reconcile_preserves_manual_ranges_and_newer_reseparation_and_switches_to_surviving() {
        let dir = std::env::temp_dir().join(format!("es_manual_sep_{}_{}", std::process::id(), store::new_id("t")));
        std::fs::create_dir_all(&dir).unwrap();
        let mut p = test_project(2000.0);
        // 存活片段 B [20,26]，带 clipId 的合法分离
        let cb = bare_clip("clip_aliveb", 20.0, 26.0);
        p.clips = vec![cb.clone()];
        // 已删除墓碑 [1123.61, 1153.61] 不存在 → 手动分离 [1123.61,1153.61] 应保留
        p.deleted_clips.push(DeletedClip {
            clip: bare_clip("clip_dead_old", 50.0, 58.0),
            deleted_at: "2026-12-25T10:00:00Z".into(),
            recording_tracks: Vec::new(), previously_active_recording_ids: Vec::new(), separation_snapshot: None,
        });
        touch_stem(&dir, "audio/separations/manual/background.wav");
        touch_stem(&dir, "audio/separations/manual/original_voice.wav");
        touch_stem(&dir, "audio/separations/valid_b/background.wav");
        touch_stem(&dir, "audio/separations/valid_b/original_voice.wav");
        touch_stem(&dir, "audio/separations/resep/background.wav");
        touch_stem(&dir, "audio/separations/resep/original_voice.wav");

        // 激活 = 孤儿 clipId 指向已删除片段 clip_gone → 切换到 history 中存活的 B 分离
        p.separation.status = "done".into();
        p.separation.clip_id = Some("clip_gone".into());
        p.separation.range_start_sec = Some(70.0);
        p.separation.range_end_sec = Some(76.0);
        p.separation.background = Some(stem_info("audio/separations/gone/background.wav"));
        p.separation.voice = Some(stem_info("audio/separations/gone/original_voice.wav"));
        let mut valid_h = hist_entry("sep_valid_b", Some("clip_aliveb"), 20.0, 26.0, "2026-12-25T09:00:00Z", "audio/separations/valid_b/background.wav");
        valid_h.voice = stem_info("audio/separations/valid_b/original_voice.wav");
        p.separation.history = vec![
            hist_entry("sep_orphan_h", Some("clip_gone"), 70.0, 76.0, "2026-12-25T09:10:00Z", "audio/separations/gone/background.wav"),
            valid_h,
            hist_entry("sep_manual_keep", None, 1123.61, 1153.61, "2026-12-25T09:05:00Z", "audio/separations/manual/background.wav"),
            // 删除墓碑 [50,58]（10:00 删除）之后用户重新手动分离的同区间（10:05 完成）→ 必须保留！
            hist_entry("sep_resep_after_del", None, 50.0, 58.0, "2026-12-25T10:05:00Z", "audio/separations/resep/background.wav"),
        ];
        let v1 = p.separation.history[2].voice.clone();
        p.separation.history[2].voice = stem_info("audio/separations/manual/original_voice.wav");
        let _ = v1;
        p.separation.history[3].voice = stem_info("audio/separations/resep/original_voice.wav");

        let rep = reconcile_orphan_separation_in(Some(&dir), &mut p);
        assert_eq!(rep.removed_history, 1, "仅移除 clipId=clip_gone 的孤儿 history");
        assert_eq!(rep.active_switched_to.as_deref(), Some("sep_resep_after_del"), "候选来自剩余非孤儿 history 最后一项");
        assert_eq!(p.separation.clip_id, None);
        assert_eq!(p.separation.range_start_sec, Some(50.0));
        assert!(!p.separation.history.iter().any(|h| h.sep_id == "sep_orphan_h"));
        assert!(!p.separation.history.iter().any(|h| h.sep_id == "sep_resep_after_del"), "切换为激活后不再重复留在 history");
        assert!(p.separation.history.iter().any(|h| h.sep_id == "sep_valid_b"));
        assert!(p.separation.history.iter().any(|h| h.sep_id == "sep_manual_keep"));

        // 再验证当前激活为手动区间 [1123.61, 1153.61]（无匹配墓碑）→ 保留
        let mut manual_active = hist_entry("sep_manual_active", None, 1123.61, 1153.61, "2026-12-25T11:00:00Z", "audio/separations/manual/background.wav");
        manual_active.voice = stem_info("audio/separations/manual/original_voice.wav");
        p.separation.status = "done".into();
        p.separation.clip_id = None;
        p.separation.range_start_sec = Some(1123.61);
        p.separation.range_end_sec = Some(1153.61);
        p.separation.completed_at = manual_active.completed_at.clone();
        p.separation.background = Some(manual_active.background.clone());
        p.separation.voice = Some(manual_active.voice.clone());
        let rep2 = reconcile_orphan_separation_in(Some(&dir), &mut p);
        assert!(!rep2.active_cleared && rep2.active_switched_to.is_none());
        assert_eq!(p.separation.range_start_sec, Some(1123.61));
        assert!(p.tracks.iter().any(|t| t.kind == "background" && t.rel_path.as_deref() == Some("audio/separations/manual/background.wav")));
        let _ = cb;
        let _ = std::fs::remove_dir_all(&dir);
    }
}
