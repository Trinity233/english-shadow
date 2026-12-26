//! 字幕读写与 SRT/VTT 序列化（阶段 2）。
//!
//! 设计约束：
//! - 字幕始终独立于视频画面保存（`subtitles/subtitles.srt` 与 `subtitles/subtitles.vtt`）。
//! - 逐词时间戳只在识别模型实际返回时保存；估算的词必须标记 `estimated`，
//!   不得把估算值伪装成真实时间戳（任务书明确要求）。
//! - 原始素材永不覆盖：字幕文件可反复重写，但源视频与源音频不受影响。

use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// 单个词的时间戳。
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleWord {
    pub start_sec: f64,
    pub end_sec: f64,
    pub text: String,
    #[serde(default)]
    pub probability: f64,
    /// true = 该词时间由算法估算（非模型返回）。UI 必须能区分。
    #[serde(default)]
    pub estimated: bool,
}

/// 一条字幕。
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleCue {
    pub id: String,
    pub start_sec: f64,
    pub end_sec: f64,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub words: Option<Vec<SubtitleWord>>,
    /// ASS/SSA 原始样式名称等来源样式标记（仅元数据，不改变学习面板统一显示规范）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub style_name: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleDoc {
    pub cues: Vec<SubtitleCue>,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub engine: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub generated_at: Option<String>,
    #[serde(default)]
    pub edited: bool,
}

impl SubtitleDoc {
    pub fn cue_count(&self) -> usize {
        self.cues.len()
    }

    pub fn has_word_timestamps(&self) -> bool {
        self.cues
            .iter()
            .any(|c| c.words.as_ref().map(|w| !w.is_empty()).unwrap_or(false))
    }
}

// ---------------------------------------------------------------------------
// SRT
// ---------------------------------------------------------------------------

/// 格式化为 SRT 时间码：`HH:MM:SS,mmm`
fn srt_timestamp(sec: f64) -> String {
    let clamped = sec.max(0.0);
    let total_ms = (clamped * 1000.0).round() as u64;
    let ms = total_ms % 1000;
    let total_s = total_ms / 1000;
    let s = total_s % 60;
    let m = (total_s / 60) % 60;
    let h = total_s / 3600;
    format!("{:02}:{:02}:{:02},{:03}", h, m, s, ms)
}

pub fn to_srt(doc: &SubtitleDoc) -> String {
    let mut out = String::new();
    for (i, cue) in doc.cues.iter().enumerate() {
        out.push_str(&format!("{}\n", i + 1));
        out.push_str(&format!(
            "{} --> {}\n",
            srt_timestamp(cue.start_sec),
            srt_timestamp(cue.end_sec)
        ));
        out.push_str(cue.text.trim());
        out.push_str("\n\n");
    }
    out
}

pub fn parse_srt(content: &str) -> Result<Vec<SubtitleCue>, String> {
    let mut cues = Vec::new();
    let normalized = content.replace("\r\n", "\n").replace('\r', "\n");

    for block in normalized.split("\n\n") {
        let block = block.trim();
        if block.is_empty() {
            continue;
        }
        let lines: Vec<&str> = block.lines().collect();
        if lines.len() < 2 {
            continue;
        }

        // 第一行可能是序号，也可能直接是时间轴
        let (time_line, text_start) = if lines[0].contains("-->") {
            (lines[0], 1)
        } else if lines.len() >= 2 && lines[1].contains("-->") {
            (lines[1], 2)
        } else {
            continue;
        };

        let (start, end) = parse_time_range(time_line)?;
        let text = lines[text_start..].join("\n").trim().to_string();
        if text.is_empty() {
            continue;
        }

        cues.push(SubtitleCue {
            id: format!("cue_{:04}", cues.len() + 1),
            start_sec: start,
            end_sec: end,
            text,
            words: None,
            style_name: None,
        });
    }

    if cues.is_empty() {
        return Err("SRT 文件中没有可解析的字幕".to_string());
    }
    Ok(cues)
}

fn parse_time_range(line: &str) -> Result<(f64, f64), String> {
    let parts: Vec<&str> = line.split("-->").collect();
    if parts.len() != 2 {
        return Err(format!("时间轴格式错误：{}", line));
    }
    let start = parse_timestamp(parts[0].trim())?;
    // 终点后可能带坐标信息（如 `00:00:01,000 --> 00:00:02,000 X1:1`）
    let end_raw = parts[1].trim();
    let end_token = end_raw.split_whitespace().next().unwrap_or(end_raw);
    let end = parse_timestamp(end_token)?;
    Ok((start, end))
}

/// 解析 `HH:MM:SS,mmm` 或 `HH:MM:SS.mmm`
fn parse_timestamp(token: &str) -> Result<f64, String> {
    let t = token.trim();
    let (hms, ms_part) = match t.split_once(',').or_else(|| t.split_once('.')) {
        Some((a, b)) => (a, b),
        None => (t, "0"),
    };
    let segs: Vec<&str> = hms.split(':').collect();
    let (h, m, s) = match segs.len() {
        3 => (
            segs[0].parse::<f64>().map_err(|_| format!("小时无效：{}", t))?,
            segs[1].parse::<f64>().map_err(|_| format!("分钟无效：{}", t))?,
            segs[2].parse::<f64>().map_err(|_| format!("秒无效：{}", t))?,
        ),
        2 => (
            0.0,
            segs[0].parse::<f64>().map_err(|_| format!("分钟无效：{}", t))?,
            segs[1].parse::<f64>().map_err(|_| format!("秒无效：{}", t))?,
        ),
        _ => return Err(format!("时间码格式错误：{}", t)),
    };
    let ms: f64 = ms_part.parse().map_err(|_| format!("毫秒无效：{}", t))?;
    let ms_scale = if ms_part.len() == 3 {
        1000.0
    } else if ms_part.len() == 2 {
        100.0
    } else {
        10.0
    };
    Ok(h * 3600.0 + m * 60.0 + s + ms / ms_scale)
}

// ---------------------------------------------------------------------------
// VTT
// ---------------------------------------------------------------------------

fn vtt_timestamp(sec: f64) -> String {
    let clamped = sec.max(0.0);
    let total_ms = (clamped * 1000.0).round() as u64;
    let ms = total_ms % 1000;
    let total_s = total_ms / 1000;
    let s = total_s % 60;
    let m = (total_s / 60) % 60;
    let h = total_s / 3600;
    format!("{:02}:{:02}:{:02}.{:03}", h, m, s, ms)
}

pub fn to_vtt(doc: &SubtitleDoc) -> String {
    let mut out = String::from("WEBVTT\n\n");
    for (i, cue) in doc.cues.iter().enumerate() {
        out.push_str(&format!("{}\n", i + 1));
        out.push_str(&format!(
            "{} --> {}\n",
            vtt_timestamp(cue.start_sec),
            vtt_timestamp(cue.end_sec)
        ));
        out.push_str(cue.text.trim());
        out.push_str("\n\n");
    }
    out
}

#[allow(dead_code)] // 保留 SRT/VTT 原生解析供回退与单元测试使用
pub fn parse_vtt(content: &str) -> Result<Vec<SubtitleCue>, String> {
    let normalized = content.replace("\r\n", "\n").replace('\r', "\n");
    // 去掉 WEBVTT 头与 NOTE/STYLE 块
    let body = normalized
        .split_once("\n\n")
        .map(|(_, rest)| rest)
        .unwrap_or(&normalized);

    let mut cues = Vec::new();
    for block in body.split("\n\n") {
        let block = block.trim();
        if block.is_empty() || block.starts_with("NOTE") || block.starts_with("STYLE") {
            continue;
        }
        let lines: Vec<&str> = block.lines().collect();
        let time_idx = lines.iter().position(|l| l.contains("-->"));
        let Some(idx) = time_idx else { continue };

        let (start, end) = parse_time_range(lines[idx])?;
        let text = lines[idx + 1..].join("\n").trim().to_string();
        if text.is_empty() {
            continue;
        }
        cues.push(SubtitleCue {
            id: format!("cue_{:04}", cues.len() + 1),
            start_sec: start,
            end_sec: end,
            text,
            words: None,
            style_name: None,
        });
    }

    if cues.is_empty() {
        return Err("VTT 文件中没有可解析的字幕".to_string());
    }
    Ok(cues)
}

// ---------------------------------------------------------------------------
// 落盘
// ---------------------------------------------------------------------------

pub fn subtitles_dir(project_dir: &Path) -> PathBuf {
    project_dir.join("subtitles")
}

pub fn srt_path(project_dir: &Path) -> PathBuf {
    subtitles_dir(project_dir).join("subtitles.srt")
}

pub fn vtt_path(project_dir: &Path) -> PathBuf {
    subtitles_dir(project_dir).join("subtitles.vtt")
}

pub fn json_path(project_dir: &Path) -> PathBuf {
    subtitles_dir(project_dir).join("subtitles.json")
}

/// 原子写文本文件。
pub fn write_text_atomic(path: &Path, content: &str) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("创建目录失败 {}：{}", parent.display(), e))?;
    }
    static WSEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
    let seq = WSEQ.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let ext = format!("{}.{}.{}.tmp", path.extension().map(|e| e.to_string_lossy().to_string()).unwrap_or_default(), std::process::id(), seq);
    let tmp = path.with_extension(ext);
    fs::write(&tmp, content.as_bytes())
        .map_err(|e| format!("写入临时文件失败 {}：{}", tmp.display(), e))?;
    fs::rename(&tmp, path).map_err(|e| format!("替换文件失败 {}：{}", path.display(), e))?;
    Ok(())
}

/// 保存字幕：同时写 SRT、VTT 与结构化 JSON（含逐词时间戳）。
pub fn save_subtitles(project_dir: &Path, doc: &SubtitleDoc) -> Result<(), String> {
    let dir = subtitles_dir(project_dir);
    fs::create_dir_all(&dir).map_err(|e| format!("创建字幕目录失败：{}", e))?;

    write_text_atomic(&srt_path(project_dir), &to_srt(doc))?;
    write_text_atomic(&vtt_path(project_dir), &to_vtt(doc))?;

    // 结构化文件保留逐词时间戳与元信息（SRT/VTT 无法承载）
    let json = serde_json::to_string_pretty(doc).map_err(|e| e.to_string())?;
    write_text_atomic(&json_path(project_dir), &json)?;
    Ok(())
}

/// 读取字幕：优先读结构化 JSON（含逐词时间戳），回退 SRT。
pub fn load_subtitles(project_dir: &Path) -> Result<Option<SubtitleDoc>, String> {
    let json = json_path(project_dir);
    if json.is_file() {
        let text = fs::read_to_string(&json)
            .map_err(|e| format!("读取字幕失败 {}：{}", json.display(), e))?;
        let doc: SubtitleDoc =
            serde_json::from_str(&text).map_err(|e| format!("字幕文件损坏：{}", e))?;
        return Ok(Some(doc));
    }

    let srt = srt_path(project_dir);
    if srt.is_file() {
        let text = fs::read_to_string(&srt)
            .map_err(|e| format!("读取字幕失败 {}：{}", srt.display(), e))?;
        let cues = parse_srt(&text)?;
        return Ok(Some(SubtitleDoc {
            cues,
            language: None,
            engine: None,
            model: None,
            generated_at: None,
            edited: false,
        }));
    }

    Ok(None)
}

/// 非破坏备份当前字幕（SRT / VTT / JSON）到 `subtitles/backups/backup_<UTC时间戳>/`。
/// 返回备份目录的绝对路径；若当前没有任何字幕文件则返回 Ok(None)。
pub fn backup_subtitles(project_dir: &Path) -> Result<Option<PathBuf>, String> {
    let sources: Vec<PathBuf> = [
        srt_path(project_dir),
        vtt_path(project_dir),
        json_path(project_dir),
    ]
    .into_iter()
    .filter(|p| p.is_file())
    .collect();
    if sources.is_empty() {
        return Ok(None);
    }

    let ts = chrono::Utc::now().format("%Y%m%dT%H%M%SZ").to_string();
    let root = subtitles_dir(project_dir).join("backups");
    let mut dest_dir = root.join(format!("backup_{}", ts));
    let mut suffix = 1u32;
    while dest_dir.exists() {
        dest_dir = root.join(format!("backup_{}-{}", ts, suffix));
        suffix += 1;
    }
    fs::create_dir_all(&dest_dir).map_err(|e| format!("创建字幕备份目录失败：{}", e))?;
    for src in &sources {
        if let Some(name) = src.file_name() {
            fs::copy(src, dest_dir.join(name))
                .map_err(|e| format!("备份字幕文件失败 {}：{}", src.display(), e))?;
        }
    }
    Ok(Some(dest_dir))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> SubtitleDoc {
        SubtitleDoc {
            cues: vec![
                SubtitleCue {
                    id: "cue_0001".into(),
                    start_sec: 1.5,
                    end_sec: 3.25,
                    text: "Hello world".into(),
                    words: Some(vec![
                        SubtitleWord {
                            start_sec: 1.5,
                            end_sec: 2.1,
                            text: "Hello".into(),
                            probability: 0.9,
                            estimated: false,
                        },
                        SubtitleWord {
                            start_sec: 2.1,
                            end_sec: 3.25,
                            text: "world".into(),
                            probability: 0.0,
                            estimated: true,
                        },
                    ]),
                    style_name: None,
                },
                SubtitleCue {
                    id: "cue_0002".into(),
                    start_sec: 3661.0,
                    end_sec: 3662.5,
                    text: "超过一小时".into(),
                    words: None,
                    style_name: None,
                },
            ],
            language: Some("en".into()),
            engine: Some("faster-whisper".into()),
            model: Some("small".into()),
            generated_at: None,
            edited: false,
        }
    }

    #[test]
    fn srt_roundtrip() {
        let doc = sample();
        let srt = to_srt(&doc);
        assert!(srt.contains("00:00:01,500 --> 00:00:03,250"));
        assert!(srt.contains("01:01:01,000 --> 01:01:02,500"));
        let parsed = parse_srt(&srt).unwrap();
        assert_eq!(parsed.len(), 2);
        assert!((parsed[0].start_sec - 1.5).abs() < 0.001);
        assert!((parsed[1].end_sec - 3662.5).abs() < 0.001);
        assert_eq!(parsed[0].text, "Hello world");
    }

    #[test]
    fn vtt_roundtrip() {
        let doc = sample();
        let vtt = to_vtt(&doc);
        assert!(vtt.starts_with("WEBVTT"));
        assert!(vtt.contains("00:00:01.500 --> 00:00:03.250"));
        let parsed = parse_vtt(&vtt).unwrap();
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[1].text, "超过一小时");
    }

    #[test]
    fn parses_srt_without_index() {
        let srt = "00:00:01,000 --> 00:00:02,000\nNo index line\n";
        let cues = parse_srt(srt).unwrap();
        assert_eq!(cues.len(), 1);
        assert_eq!(cues[0].text, "No index line");
    }

    #[test]
    fn rejects_empty() {
        assert!(parse_srt("").is_err());
        assert!(parse_vtt("WEBVTT\n\n").is_err());
    }

    #[test]
    fn estimated_flag_survives_json() {
        let doc = sample();
        let json = serde_json::to_string(&doc).unwrap();
        let back: SubtitleDoc = serde_json::from_str(&json).unwrap();
        let words = back.cues[0].words.as_ref().unwrap();
        assert!(!words[0].estimated);
        assert!(words[1].estimated);
    }

    #[test]
    fn handles_crlf_and_bom() {
        let srt = "\u{feff}1\r\n00:00:01,000 --> 00:00:02,000\r\nCRLF text\r\n\r\n";
        let cues = parse_srt(srt).unwrap();
        assert_eq!(cues.len(), 1);
        assert_eq!(cues[0].text, "CRLF text");
    }
    #[test]
    fn backup_creates_non_destructive_copy() {
        let dir = std::env::temp_dir().join(format!("es_sub_backup_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let doc = sample();
        save_subtitles(&dir, &doc).unwrap();
        let b = backup_subtitles(&dir).unwrap().expect("backup should exist");
        assert!(b.join("subtitles.srt").is_file());
        assert!(b.join("subtitles.json").is_file());
        assert!(srt_path(&dir).is_file(), "备份后原文件仍在，由调用方决定是否清理");
        assert!(backup_subtitles(&dir).unwrap().is_some(), "同名备份自动递增后缀不覆盖");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
