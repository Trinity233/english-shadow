//! MKV / Matroska 内嵌字幕、同名外挂字幕与图像字幕原始素材提取。
//!
//! 核心原则：
//! - 始终从项目源视频 `source.video.rel_path`（原始 MKV）读取，绝不从代理 MP4 提取。
//! - `mkv_track_index` 是所有 TrackEntry 的 0 基序号（mkvmerge/mkvextract 语义），不等同于
//!   ffprobe 的 stream index（FFmpeg 会跳过不支持的编码导致下标偏移）；导入后通过 `MkvTrackMeta`
//!   同时持久化两者与 TrackUID / TrackNumber，后续定位不依赖易错的数组下标。
//! - 文本轨（S_TEXT/UTF8、S_TEXT/ASS、S_TEXT/SSA、S_TEXT/WEBVTT）经 FFmpeg 转 SRT/ASS/VTT 后走既有字幕预览/提交管线；
//!   图像轨（PGS、VobSub、DVBSub）绝不按文本解析，只提供原始码流素材提取与复用（永不覆盖已有原始提取文件）。

use std::collections::{HashMap, HashSet};
use std::ffi::OsString;
use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::ebml::{self, EbmlParseResult, MatroskaTrackEntry, TRACK_TYPE_AUDIO, TRACK_TYPE_SUBTITLE};
use crate::logging;
use crate::model::ProjectData;
use crate::store;
use crate::subtitle::SubtitleDoc;
use crate::subtitle_tracks::{
    self, CommitImportOptions, ImportPreview, SubtitleFixOptions,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const TEXT_EXTRACT_MAX_STDOUT: usize = 64 * 1024 * 1024;
const IMAGE_DATA_MAX_STDOUT: usize = 128 * 1024 * 1024;
const MAX_PES_PAYLOAD: usize = 65531;

// ---------------------------------------------------------------------------
// 对外 DTO（字段 camelCase 与前端 TS 严格一致）
// ---------------------------------------------------------------------------

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct MkvTrackMeta {
    pub container_format: String,
    pub matroska_track_number: u64,
    /// 所有 TrackEntry（含音视频、字幕）中的 0 基序号（mkvmerge/mkvextract track id 语义），不等于 ffStreamIndex。
    pub mkv_track_index: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub track_uid: Option<String>,
    pub ff_stream_index: i64,
    pub codec_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ffmpeg_codec_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub original_track_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub language_tag: Option<String>,
    pub default_flag: bool,
    pub forced_flag: bool,
    pub hearing_impaired_flag: bool,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvAudioStreamInfo {
    pub stream_index: i64,
    pub codec_name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub codec_long_name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub language: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    pub channels: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sample_rate: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub channel_layout: Option<String>,
    pub default_flag: bool,
    pub forced_flag: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mkv_track_index: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub matroska_track_number: Option<u64>,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvSubtitleStreamInfo {
    pub stream_index: Option<i64>,
    pub subtitle_ordinal: u64,
    pub mkv_track_index: u64,
    pub matroska_track_number: u64,
    #[serde(default)]
    pub track_uid: Option<String>,
    #[serde(default)]
    pub track_name: Option<String>,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub normalized_language: Option<String>,
    pub codec_id: String,
    pub ffmpeg_codec_name: String,
    pub codec_private_size: u64,
    pub default_flag: bool,
    pub forced_flag: bool,
    pub hearing_impaired_flag: bool,
    pub subtitle_kind: String,
    #[serde(default)]
    pub image_format: Option<String>,
    #[serde(default)]
    pub target_format: Option<String>,
    pub text_import_supported: bool,
    pub raw_extract_supported: bool,
    #[serde(default)]
    pub unsupported_reason: Option<String>,
    pub already_imported: bool,
    #[serde(default)]
    pub imported_track_id: Option<String>,
    pub native_supported: bool,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvAttachmentInfo {
    pub file_name: String,
    #[serde(default)]
    pub mime_type: Option<String>,
    pub size_bytes: u64,
    #[serde(default)]
    pub file_uid: Option<String>,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct ExternalSubtitleCandidate {
    pub path: String,
    pub file_name: String,
    pub format: String,
    #[serde(default)]
    pub language: Option<String>,
    pub size_bytes: u64,
    pub encoding_guess: String,
    pub already_imported: bool,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct ExtractedImageAsset {
    pub stream_index: i64,
    pub codec_id: String,
    pub image_format: String,
    #[serde(default)]
    pub track_name: Option<String>,
    #[serde(default)]
    pub language: Option<String>,
    pub primary_rel_path: String,
    pub asset_rel_paths: Vec<String>,
    pub size_bytes: u64,
    pub packet_count: u64,
    pub extracted_at: String,
    pub exists_on_disk: bool,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvSubtitleScanResult {
    pub project_id: String,
    pub is_mkv: bool,
    pub container_format: String,
    pub video_file_name: String,
    pub video_rel_path: String,
    pub duration_sec: f64,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    pub video_codec: Option<String>,
    pub audio_streams: Vec<MkvAudioStreamInfo>,
    pub subtitle_streams: Vec<MkvSubtitleStreamInfo>,
    pub attachments: Vec<MkvAttachmentInfo>,
    pub external_subtitles: Vec<ExternalSubtitleCandidate>,
    pub external_dir: Option<String>,
    pub image_assets: Vec<ExtractedImageAsset>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase", default)]
pub struct MkvImportOptions {
    pub stream_indices: Vec<i64>,
    pub external_paths: Vec<String>,
    pub auto_activate: Option<bool>,
    pub allow_duplicates: Option<bool>,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvImportItemResult {
    pub kind: String,
    pub key: String,
    pub ok: bool,
    pub skipped: bool,
    #[serde(default)]
    pub track_id: Option<String>,
    pub file_name: String,
    #[serde(default)]
    pub format: Option<String>,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub cue_count: Option<u32>,
    pub message: String,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvImportSummary {
    pub imported_count: u32,
    pub skipped_count: u32,
    pub failed_count: u32,
    pub results: Vec<MkvImportItemResult>,
    pub project: ProjectData,
    #[serde(default)]
    pub active_doc: Option<SubtitleDoc>,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvImageExtractItem {
    pub stream_index: i64,
    pub ok: bool,
    #[serde(default)]
    pub asset: Option<ExtractedImageAsset>,
    pub message: String,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MkvImageExtractSummary {
    pub results: Vec<MkvImageExtractItem>,
    pub assets: Vec<ExtractedImageAsset>,
    pub message: String,
}

// ---------------------------------------------------------------------------
// 内部上下文与工具执行器（带超时、stdout 上限与 stderr 尾部诊断）
// ---------------------------------------------------------------------------

struct ToolOutput {
    status_success: bool,
    code: Option<i32>,
    stdout: Vec<u8>,
    overflow: bool,
    stderr_tail: String,
}

fn run_tool(
    tool_name: &str,
    args: Vec<OsString>,
    timeout: Duration,
    max_stdout: usize,
) -> Result<ToolOutput, String> {
    let tool_owned = tool_name.to_string();
    let handle = std::thread::spawn(move || -> Result<ToolOutput, String> {
        let exe = crate::media::resolve_tool(&tool_owned).ok_or_else(|| {
            format!(
                "未找到 {} 工具（请确认随应用分发的 ffmpeg 目录完整或设置环境变量 ES_FFMPEG_DIR）",
                tool_owned
            )
        })?;

        let mut cmd = Command::new(&exe);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        if let Some(parent) = exe.parent() {
            cmd.current_dir(parent);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("启动 {} 失败：{}", tool_owned, e))?;
        let mut stdout_pipe = child.stdout.take();
        let mut stderr_pipe = child.stderr.take();

        let out_thread = std::thread::spawn(move || -> (Vec<u8>, bool) {
            let mut out = Vec::new();
            let mut overflow = false;
            let mut total_read: u64 = 0;
            if let Some(mut s) = stdout_pipe.take() {
                let mut buf = [0u8; 65536];
                loop {
                    match s.read(&mut buf) {
                        Ok(0) => break,
                        Ok(n) => {
                            total_read = total_read.saturating_add(n as u64);
                            if out.len() < max_stdout {
                                let keep = (max_stdout - out.len()).min(n);
                                out.extend_from_slice(&buf[..keep]);
                            }
                            if total_read > max_stdout as u64 {
                                // 超限时继续排空管道，防止子进程因管道写满而永久阻塞
                                overflow = true;
                            }
                        }
                        Err(_) => break,
                    }
                }
            }
            (out, overflow)
        });

        let err_thread = std::thread::spawn(move || -> Vec<u8> {
            let mut kept: Vec<u8> = Vec::new();
            if let Some(mut s) = stderr_pipe.take() {
                let mut buf = [0u8; 8192];
                loop {
                    match s.read(&mut buf) {
                        Ok(0) => break,
                        Ok(n) => {
                            kept.extend_from_slice(&buf[..n]);
                            if kept.len() > 32768 {
                                let excess = kept.len() - 32768;
                                kept.drain(..excess);
                            }
                        }
                        Err(_) => break,
                    }
                }
            }
            kept
        });

        let deadline = Instant::now() + timeout;
        let mut timed_out = false;
        let mut final_status = None;
        loop {
            match child.try_wait() {
                Ok(Some(st)) => {
                    final_status = Some(st);
                    break;
                }
                Ok(None) => {
                    if Instant::now() >= deadline {
                        timed_out = true;
                        let _ = child.kill();
                        let _ = child.wait();
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(30));
                }
                Err(e) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!("等待 {} 进程退出失败：{}", tool_owned, e));
                }
            }
        }
        if final_status.is_none() {
            final_status = child.wait().ok();
        }

        let (stdout, overflow) = out_thread.join().unwrap_or_default();
        let stderr_bytes = err_thread.join().unwrap_or_default();
        let stderr_tail = {
            let text = String::from_utf8_lossy(&stderr_bytes);
            let trimmed = text.trim();
            trimmed.chars().rev().take(1200).collect::<String>().chars().rev().collect()
        };

        let code = final_status.as_ref().and_then(|s| s.code());
        if timed_out {
            return Ok(ToolOutput {
                status_success: false,
                code,
                stdout,
                overflow,
                stderr_tail: format!("执行超时（{} 秒）已终止进程。{}", timeout.as_secs(), stderr_tail),
            });
        }
        Ok(ToolOutput {
            status_success: final_status.as_ref().map(|s| s.success()).unwrap_or(false),
            code,
            stdout,
            overflow,
            stderr_tail,
        })
    });

    handle
        .join()
        .map_err(|_| format!("{} 执行线程异常退出", tool_name))?
}

fn run_tool_ok(
    tool: &str,
    args: Vec<OsString>,
    timeout: Duration,
    max_stdout: usize,
) -> Result<Vec<u8>, String> {
    let out = run_tool(tool, args, timeout, max_stdout)?;
    if !out.status_success {
        return Err(format!(
            "{} 退出码 {:?}：{}",
            tool, out.code, out.stderr_tail
        ));
    }
    if out.overflow {
        return Err(format!("{} 输出超过大小上限（{} 字节），已中止", tool, max_stdout));
    }
    Ok(out.stdout)
}

fn os_args(list: &[&str]) -> Vec<OsString> {
    list.iter().map(|s| OsString::from(s)).collect()
}

fn base_ff_args(video_abs: &Path) -> Vec<OsString> {
    let mut v = os_args(&["-nostdin", "-hide_banner", "-loglevel", "error", "-i"]);
    v.push(video_abs.as_os_str().to_os_string());
    v
}

// ---------------------------------------------------------------------------
// 纯函数：语言映射、Codec 分类、EBML ↔ ffprobe 匹配、外挂匹配
// ---------------------------------------------------------------------------

fn normalize_language(raw: &str) -> Option<String> {
    let s = raw.trim().to_lowercase().replace('_', "-");
    if s.is_empty() || s == "und" {
        return None;
    }
    let mapped = match s.as_str() {
        "eng" => "en",
        "chi" | "zho" | "chs" => "zh",
        "cht" => "zh-tw",
        "jpn" => "ja",
        "kor" => "ko",
        "fre" | "fra" => "fr",
        "ger" | "deu" => "de",
        "spa" => "es",
        "rus" => "ru",
        "por" => "pt",
        "ita" => "it",
        "hin" => "hi",
        "ara" => "ar",
        "dut" | "nld" => "nl",
        "swe" => "sv",
        "dan" => "da",
        "nor" => "no",
        "fin" => "fi",
        "pol" => "pl",
        "tur" => "tr",
        "cze" | "ces" => "cs",
        "ukr" => "uk",
        "vie" => "vi",
        "tha" => "th",
        "ind" => "id",
        _ => s.as_str(),
    };
    if mapped.is_empty() || mapped == "und" {
        None
    } else {
        Some(mapped.to_string())
    }
}

struct CodecClass {
    kind: &'static str,
    image_format: Option<String>,
    target_format: Option<String>,
    text_import_supported: bool,
    raw_extract_supported: bool,
    unsupported_reason: Option<String>,
}

const USF_REASON: &str = "USF（XML）字幕内置 FFmpeg 不支持直接转换，已保留轨道信息；可手动导入转换后的 SRT/ASS";

fn classify_subtitle_codec(codec_id: &str, stream_index: Option<i64>) -> CodecClass {
    let cid = codec_id.trim().to_ascii_uppercase();
    let has_stream = stream_index.is_some();
    match cid.as_str() {
        "S_TEXT/UTF8" | "S_TEXT/ASCII" => CodecClass {
            kind: "text",
            image_format: None,
            target_format: Some("srt".into()),
            text_import_supported: has_stream,
            raw_extract_supported: false,
            unsupported_reason: if has_stream {
                None
            } else {
                Some("未在 FFmpeg 流列表中找到匹配的字幕流，暂不支持直接文本导入".into())
            },
        },
        "S_TEXT/ASS" => CodecClass {
            kind: "text",
            image_format: None,
            target_format: Some("ass".into()),
            text_import_supported: has_stream,
            raw_extract_supported: false,
            unsupported_reason: if has_stream {
                None
            } else {
                Some("未在 FFmpeg 流列表中找到匹配的 ASS 字幕流，暂不支持直接文本导入".into())
            },
        },
        "S_TEXT/SSA" => CodecClass {
            kind: "text",
            image_format: None,
            target_format: Some("ssa".into()),
            text_import_supported: has_stream,
            raw_extract_supported: false,
            unsupported_reason: if has_stream {
                None
            } else {
                Some("未在 FFmpeg 流列表中找到匹配的 SSA 字幕流，暂不支持直接文本导入".into())
            },
        },
        "S_TEXT/WEBVTT" => CodecClass {
            kind: "text",
            image_format: None,
            target_format: Some("vtt".into()),
            text_import_supported: has_stream,
            raw_extract_supported: false,
            unsupported_reason: if has_stream {
                None
            } else {
                Some("未在 FFmpeg 流列表中找到匹配的 WebVTT 字幕流，暂不支持直接文本导入".into())
            },
        },
        "S_TEXT/USF" => CodecClass {
            kind: "text",
            image_format: None,
            target_format: None,
            text_import_supported: false,
            raw_extract_supported: false,
            unsupported_reason: Some(USF_REASON.to_string()),
        },
        "S_HDMV/PGS" => CodecClass {
            kind: "image",
            image_format: Some("PGS".into()),
            target_format: Some("sup".into()),
            text_import_supported: false,
            raw_extract_supported: true,
            unsupported_reason: Some(
                "图像型字幕（PGS），不按文本解析；可提取原始 .sup 或在播放器原生显示".into(),
            ),
        },
        "S_VOBSUB" => CodecClass {
            kind: "image",
            image_format: Some("VobSub".into()),
            target_format: Some("idx+sub".into()),
            text_import_supported: false,
            raw_extract_supported: true,
            unsupported_reason: Some(
                "图像型字幕（VobSub），不按文本解析；可提取原始 .idx/.sub 素材包或在播放器原生显示".into(),
            ),
        },
        "S_DVBSUB" => CodecClass {
            kind: "image",
            image_format: Some("DVBSub".into()),
            target_format: Some("ts".into()),
            text_import_supported: false,
            raw_extract_supported: true,
            unsupported_reason: Some(
                "图像型字幕（DVBSub），不按文本解析；可尝试重封装原始 .ts 码流素材或在播放器原生显示".into(),
            ),
        },
        _ => CodecClass {
            kind: "unknown",
            image_format: None,
            target_format: None,
            text_import_supported: false,
            raw_extract_supported: false,
            unsupported_reason: Some(format!(
                "暂不支持的 MKV 字幕编码：{}（不按 SRT 文本轨处理）",
                codec_id
            )),
        },
    }
}

fn codec_compatible(codec_id: &str, ff_codec_name: &str) -> bool {
    let cid = codec_id.trim().to_ascii_uppercase();
    let ff = ff_codec_name.trim().to_ascii_lowercase();
    match cid.as_str() {
        "S_TEXT/UTF8" | "S_TEXT/ASCII" => ff == "subrip" || ff == "text",
        "S_TEXT/ASS" => ff == "ass",
        "S_TEXT/SSA" => ff == "ass" || ff == "ssa",
        "S_TEXT/WEBVTT" => ff == "webvtt",
        "S_HDMV/PGS" => ff == "hdmv_pgs_subtitle" || ff == "pgssub",
        "S_VOBSUB" => ff == "dvd_subtitle",
        "S_DVBSUB" => ff == "dvb_subtitle",
        // USF 与其他未知编码不硬塞给任意 ffprobe 流，避免错配轨道
        _ => false,
    }
}

fn ff_codec_to_matroska_id(ff_codec: &str) -> String {
    match ff_codec.to_ascii_lowercase().as_str() {
        "subrip" | "text" => "S_TEXT/UTF8".to_string(),
        "ass" => "S_TEXT/ASS".to_string(),
        "ssa" => "S_TEXT/SSA".to_string(),
        "webvtt" => "S_TEXT/WEBVTT".to_string(),
        "hdmv_pgs_subtitle" => "S_HDMV/PGS".to_string(),
        "dvd_subtitle" => "S_VOBSUB".to_string(),
        "dvb_subtitle" => "S_DVBSUB".to_string(),
        other => other.to_string(),
    }
}

const EXTERNAL_SUB_EXTS: [&str; 6] = ["srt", "vtt", "ass", "ssa", "lrc", "txt"];
const EXTERNAL_MARKERS: [&str; 11] = [
    "forced", "sdh", "cc", "hi", "default", "full", "bilingual", "cht", "sc", "tc", "chs",
];

fn is_lang_tag_token(tok: &str) -> bool {
    let parts: Vec<&str> = tok.split('-').collect();
    if parts.len() > 2 {
        return false;
    }
    let base = parts[0];
    if !(2..=3).contains(&base.len()) || !base.bytes().all(|b| b.is_ascii_alphabetic()) {
        return false;
    }
    if parts.len() == 2 {
        let reg = parts[1];
        if !(2..=3).contains(&reg.len()) || !reg.bytes().all(|b| b.is_ascii_alphanumeric()) {
            return false;
        }
    }
    true
}

fn is_valid_suffix_token(tok: &str) -> bool {
    if tok.is_empty() {
        return false;
    }
    let low = tok.to_lowercase();
    is_lang_tag_token(tok) || EXTERNAL_MARKERS.contains(&low.as_str())
}

/// 严格同名匹配：stem == Movie 或 stem 以 `Movie.` / `Movie_` 开头且剩余 1..3 个 token 全部合法。
/// 返回 Some(language) 表示匹配（language 可为 None），None 表示不匹配。
fn match_external_stem(stem: &str, movie_stem: &str) -> Option<Option<String>> {
    if movie_stem.is_empty() || stem.is_empty() {
        return None;
    }
    if stem == movie_stem {
        return Some(None);
    }
    let rest = stem.strip_prefix(movie_stem)?;
    let first = rest.as_bytes().first().copied()?;
    if first != b'.' && first != b'_' {
        return None;
    }
    let suffix = &rest[1..];
    if suffix.is_empty() {
        return None;
    }
    let tokens: Vec<&str> = suffix.split(|c| c == '.' || c == '_').collect();
    if tokens.is_empty() || tokens.len() > 3 || !tokens.iter().all(|t| is_valid_suffix_token(t)) {
        return None;
    }

    let mut language: Option<String> = None;
    for tok in &tokens {
        let low = tok.to_lowercase();
        if low == "chs" {
            if language.is_none() {
                language = Some("zh".to_string());
            }
            continue;
        }
        if EXTERNAL_MARKERS.contains(&low.as_str()) {
            continue;
        }
        if is_lang_tag_token(tok) && language.is_none() {
            language = if tok.contains('-') {
                Some((*tok).to_string())
            } else {
                normalize_language(tok)
            };
        }
    }
    Some(language)
}

fn guess_encoding(path: &Path) -> String {
    let mut buf = Vec::new();
    if let Ok(f) = fs::File::open(path) {
        let _ = f.take(65536).read_to_end(&mut buf);
    }
    if buf.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return "utf-8-bom".to_string();
    }
    if buf.starts_with(&[0xFF, 0xFE]) {
        return "utf-16le".to_string();
    }
    if buf.starts_with(&[0xFE, 0xFF]) {
        return "utf-16be".to_string();
    }
    if std::str::from_utf8(&buf).is_ok() {
        return "utf-8".to_string();
    }
    "gbk/unknown（导入时自动检测）".to_string()
}

// ---------------------------------------------------------------------------
// ffprobe 解析与轨道列表构建
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct ProbeStream {
    index: i64,
    codec_type: String,
    codec_name: String,
    codec_long_name: Option<String>,
    language: Option<String>,
    title: Option<String>,
    channels: u32,
    sample_rate: Option<u32>,
    channel_layout: Option<String>,
    default_flag: Option<bool>,
    forced_flag: Option<bool>,
    hearing_impaired_flag: Option<bool>,
    width: Option<u32>,
    height: Option<u32>,
    fps: Option<f64>,
}

fn value_str(v: &serde_json::Value, key: &str) -> Option<String> {
    v.get(key)
        .and_then(|x| x.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn tag_str(tags: Option<&serde_json::Value>, key: &str) -> Option<String> {
    let t = tags?;
    value_str(t, key).or_else(|| value_str(t, &key.to_ascii_uppercase()))
}

fn disposition_flag(disp: Option<&serde_json::Value>, key: &str) -> Option<bool> {
    let v = disp?.get(key)?;
    if let Some(b) = v.as_bool() {
        Some(b)
    } else if let Some(n) = v.as_i64() {
        Some(n != 0)
    } else {
        None
    }
}

fn parse_fraction(s: Option<String>) -> Option<f64> {
    let s = s?;
    if let Some((a, b)) = s.split_once('/') {
        let num: f64 = a.parse().ok()?;
        let den: f64 = b.parse().ok()?;
        if den.abs() < f64::EPSILON {
            None
        } else {
            Some(num / den)
        }
    } else {
        s.parse().ok()
    }
}

fn parse_u32_loose(v: &serde_json::Value, key: &str) -> Option<u32> {
    let raw = v.get(key)?;
    if let Some(n) = raw.as_u64() {
        return u32::try_from(n).ok();
    }
    raw.as_str()?.trim().parse::<u32>().ok()
}

fn probe_video_file(video_abs: &Path) -> Result<(serde_json::Value, Vec<ProbeStream>), String> {
    let mut args = os_args(&["-v", "error", "-print_format", "json", "-show_format", "-show_streams"]);
    args.push(video_abs.as_os_str().to_os_string());
    let stdout = run_tool_ok("ffprobe", args, Duration::from_secs(90), 32 * 1024 * 1024)?;
    let val: serde_json::Value = serde_json::from_slice(&stdout)
        .map_err(|e| format!("解析 ffprobe JSON 输出失败：{}", e))?;
    let mut streams = Vec::new();
    if let Some(arr) = val.get("streams").and_then(|s| s.as_array()) {
        for s in arr {
            let index = s.get("index").and_then(|x| x.as_i64()).unwrap_or(streams.len() as i64);
            let tags = s.get("tags");
            let disp = s.get("disposition");
            let fps = parse_fraction(value_str(s, "avg_frame_rate"))
                .or_else(|| parse_fraction(value_str(s, "r_frame_rate")));
            streams.push(ProbeStream {
                index,
                codec_type: value_str(s, "codec_type").unwrap_or_default(),
                codec_name: value_str(s, "codec_name").unwrap_or_else(|| "unknown".to_string()),
                codec_long_name: value_str(s, "codec_long_name"),
                language: tag_str(tags, "language").filter(|l| l.to_lowercase() != "und"),
                title: tag_str(tags, "title"),
                channels: parse_u32_loose(s, "channels").unwrap_or(0),
                sample_rate: parse_u32_loose(s, "sample_rate"),
                channel_layout: value_str(s, "channel_layout"),
                default_flag: disposition_flag(disp, "default"),
                forced_flag: disposition_flag(disp, "forced"),
                hearing_impaired_flag: disposition_flag(disp, "hearing_impaired"),
                width: parse_u32_loose(s, "width"),
                height: parse_u32_loose(s, "height"),
                fps,
            });
        }
    }
    Ok((val, streams))
}

fn find_imported_track_id(project: &ProjectData, stream_index: Option<i64>) -> Option<String> {
    let si = stream_index?;
    project
        .subtitle_tracks
        .iter()
        .find(|t| {
            t.origin.as_deref() == Some("mkv_embedded")
                && t.mkv_meta.as_ref().map(|m| m.ff_stream_index) == Some(si)
        })
        .map(|t| t.track_id.clone())
}

fn build_subtitle_infos(
    project: &ProjectData,
    ebml_res: Option<&EbmlParseResult>,
    ff_streams: &[ProbeStream],
) -> Vec<MkvSubtitleStreamInfo> {
    let ff_subs: Vec<&ProbeStream> = ff_streams
        .iter()
        .filter(|s| s.codec_type == "subtitle")
        .collect();
    let ebml_subs: Vec<&MatroskaTrackEntry> = ebml_res
        .map(|r| r.tracks.iter().filter(|t| t.track_type == TRACK_TYPE_SUBTITLE).collect())
        .unwrap_or_default();

    let use_ebml_driven = ebml_res.is_some() && (!ebml_subs.is_empty() || ff_subs.is_empty());
    let mut out = Vec::new();

    if use_ebml_driven {
        let mut used = vec![false; ff_subs.len()];
        for (ordinal, et) in ebml_subs.iter().enumerate() {
            let mut found_j: Option<usize> = None;
            for (j, fs) in ff_subs.iter().enumerate() {
                if !used[j] && codec_compatible(&et.codec_id, &fs.codec_name) {
                    found_j = Some(j);
                    break;
                }
            }
            let matched: Option<&ProbeStream> = found_j.map(|j| {
                used[j] = true;
                ff_subs[j]
            });
            let stream_index = matched.map(|s| s.index);
            let class = classify_subtitle_codec(&et.codec_id, stream_index);
            let (default_flag, forced_flag, hi_flag) = match matched {
                Some(fs) => (
                    fs.default_flag.unwrap_or(et.default_flag_ebml),
                    fs.forced_flag.unwrap_or(et.forced_flag),
                    fs.hearing_impaired_flag.unwrap_or(et.hearing_impaired_flag),
                ),
                None => (et.default_flag_ebml, et.forced_flag, et.hearing_impaired_flag),
            };
            let language = et.language.clone().or_else(|| matched.and_then(|m| m.language.clone()));
            let normalized_language = language.as_deref().and_then(normalize_language);
            let imported_track_id = find_imported_track_id(project, stream_index);
            let already_imported = imported_track_id.is_some();
            let subtitle_kind = class.kind.to_string();
            let native_supported = subtitle_kind == "image" && stream_index.is_some();
            out.push(MkvSubtitleStreamInfo {
                stream_index,
                subtitle_ordinal: ordinal as u64,
                mkv_track_index: et.mkv_track_index,
                matroska_track_number: et.track_number,
                track_uid: if et.track_uid != 0 { Some(et.track_uid.to_string()) } else { None },
                track_name: et.name.clone().or_else(|| matched.and_then(|m| m.title.clone())),
                language,
                normalized_language,
                codec_id: et.codec_id.clone(),
                ffmpeg_codec_name: matched
                    .map(|m| m.codec_name.clone())
                    .unwrap_or_else(|| "unknown".to_string()),
                codec_private_size: et.codec_private.len() as u64,
                default_flag,
                forced_flag,
                hearing_impaired_flag: hi_flag,
                subtitle_kind,
                image_format: class.image_format,
                target_format: class.target_format,
                text_import_supported: class.text_import_supported,
                raw_extract_supported: class.raw_extract_supported,
                unsupported_reason: class.unsupported_reason,
                already_imported,
                imported_track_id,
                native_supported,
            });
        }
    } else {
        // EBML 读取失败或非 MKV：按 ffprobe 字幕流构建降级列表（不硬造 EBML 语义）
        for (ordinal, fs) in ff_subs.iter().enumerate() {
            let stream_index = Some(fs.index);
            let codec_id = ff_codec_to_matroska_id(&fs.codec_name);
            let class = classify_subtitle_codec(&codec_id, stream_index);
            let language = fs.language.clone();
            let normalized_language = language.as_deref().and_then(normalize_language);
            let imported_track_id = find_imported_track_id(project, stream_index);
            let already_imported = imported_track_id.is_some();
            let subtitle_kind = class.kind.to_string();
            let native_supported = subtitle_kind == "image" && stream_index.is_some();
            out.push(MkvSubtitleStreamInfo {
                stream_index,
                subtitle_ordinal: ordinal as u64,
                mkv_track_index: ordinal as u64,
                matroska_track_number: if fs.index >= 0 {
                    fs.index as u64 + 1
                } else {
                    ordinal as u64 + 1
                },
                track_uid: None,
                track_name: fs.title.clone(),
                language,
                normalized_language,
                codec_id,
                ffmpeg_codec_name: fs.codec_name.clone(),
                codec_private_size: 0,
                default_flag: fs.default_flag.unwrap_or(false),
                forced_flag: fs.forced_flag.unwrap_or(false),
                hearing_impaired_flag: fs.hearing_impaired_flag.unwrap_or(false),
                subtitle_kind,
                image_format: class.image_format,
                target_format: class.target_format,
                text_import_supported: class.text_import_supported,
                raw_extract_supported: class.raw_extract_supported,
                unsupported_reason: class.unsupported_reason,
                already_imported,
                imported_track_id,
                native_supported,
            });
        }
    }
    out
}

// ---------------------------------------------------------------------------
// 项目上下文、外挂字幕上下文与发现
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct MkvImportContext {
    #[serde(default)]
    original_source_dir: Option<String>,
    #[serde(default)]
    original_file_name: Option<String>,
    #[serde(default)]
    imported_at: Option<String>,
    #[serde(default)]
    external_dir_override: Option<String>,
    #[serde(default)]
    imported_external_paths: Vec<String>,
}

fn context_file_path(project_dir: &Path) -> PathBuf {
    project_dir.join("subtitles").join("mkv_import_context.json")
}

fn read_import_context(project_dir: &Path) -> MkvImportContext {
    store::read_json::<MkvImportContext>(&context_file_path(project_dir)).unwrap_or_default()
}

/// 在导入原始 MKV 成功后记录原始所在目录与原始文件名，供后续同名外挂字幕发现使用。
pub fn save_import_context(project_dir: &Path, src_video: &Path) {
    let mut ctx = read_import_context(project_dir);
    ctx.original_source_dir = src_video
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .map(|p| p.to_string_lossy().to_string());
    ctx.original_file_name = src_video
        .file_name()
        .map(|s| s.to_string_lossy().to_string());
    ctx.imported_at = Some(logging::now_iso());
    if let Err(e) = store::write_json_atomic(&context_file_path(project_dir), &ctx) {
        logging::warn(&format!("写入 MKV 导入上下文失败：{}", e));
    }
}

fn load_project_source(
    paths: &store::Paths,
    project_id: &str,
) -> Result<(PathBuf, ProjectData, PathBuf), String> {
    let lib = store::read_library(paths)?;
    let entry = store::find_entry(&lib, project_id)
        .ok_or_else(|| format!("资料库中未找到项目 {}", project_id))?;
    let dir = crate::project_dir(paths, &entry);
    let project: ProjectData = store::read_json(&dir.join("project.json"))
        .ok_or_else(|| format!("项目 project.json 缺失或损坏：{}", dir.display()))?;
    let video_abs = dir.join(&project.source.video.rel_path);
    if !video_abs.is_file() {
        return Err(format!("源视频文件不存在：{}", video_abs.display()));
    }
    Ok((dir, project, video_abs))
}

fn non_blank_dir(p: Option<&String>) -> Option<PathBuf> {
    let s = p?.trim();
    if s.is_empty() {
        return None;
    }
    let pb = PathBuf::from(s);
    if pb.is_dir() {
        Some(pb)
    } else {
        None
    }
}

fn effective_external_dir(ctx: &MkvImportContext, param_override: Option<&str>) -> Option<PathBuf> {
    if let Some(s) = param_override.map(str::trim).filter(|s| !s.is_empty()) {
        let pb = PathBuf::from(s);
        if pb.is_dir() {
            return Some(pb);
        }
    }
    non_blank_dir(ctx.external_dir_override.as_ref())
        .or_else(|| non_blank_dir(ctx.original_source_dir.as_ref()))
}

fn external_already_imported(
    path_str: &str,
    file_name: &str,
    imported_paths: &HashSet<String>,
    project: &ProjectData,
) -> bool {
    if imported_paths.contains(path_str) {
        return true;
    }
    project
        .subtitle_tracks
        .iter()
        .any(|t| t.origin.as_deref() != Some("mkv_embedded") && t.name == file_name)
}

fn discover_external_subtitles(
    external_dir: &Path,
    movie_stem: &str,
    imported_paths: &HashSet<String>,
    project: &ProjectData,
) -> Vec<ExternalSubtitleCandidate> {
    let mut entries: Vec<PathBuf> = match fs::read_dir(external_dir) {
        Ok(rd) => rd.filter_map(|e| e.ok().map(|x| x.path())).collect(),
        Err(_) => return Vec::new(),
    };
    entries.sort();

    let mut out = Vec::new();
    for p in entries {
        if !p.is_file() {
            continue;
        }
        let file_name = p.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
        let ext = p
            .extension()
            .map(|s| s.to_string_lossy().to_lowercase())
            .unwrap_or_default();
        if !EXTERNAL_SUB_EXTS.contains(&ext.as_str()) {
            continue;
        }
        let stem = p
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        let lang = match match_external_stem(&stem, movie_stem) {
            Some(l) => l,
            None => continue,
        };
        let path_str = p.to_string_lossy().to_string();
        let size_bytes = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
        let encoding_guess = guess_encoding(&p);
        let already_imported = external_already_imported(&path_str, &file_name, imported_paths, project);
        out.push(ExternalSubtitleCandidate {
            path: path_str,
            file_name,
            format: ext,
            language: lang,
            size_bytes,
            encoding_guess,
            already_imported,
        });
    }
    out
}

fn manifest_file_path(project_dir: &Path) -> PathBuf {
    project_dir
        .join("subtitles")
        .join("extracted")
        .join("manifest.json")
}

#[derive(Serialize, Deserialize, Default)]
struct ImageAssetManifest {
    #[serde(default)]
    assets: Vec<ExtractedImageAsset>,
}

fn refresh_asset_disk_state(dir: &Path, asset: &mut ExtractedImageAsset) {
    let all_exist = !asset.asset_rel_paths.is_empty()
        && asset
            .asset_rel_paths
            .iter()
            .all(|rel| dir.join(rel).is_file() && fs::metadata(dir.join(rel)).map(|m| m.len() > 0).unwrap_or(false));
    asset.exists_on_disk = all_exist;
    if all_exist {
        let total: u64 = asset
            .asset_rel_paths
            .iter()
            .filter_map(|rel| fs::metadata(dir.join(rel)).ok().map(|m| m.len()))
            .sum();
        if total > 0 {
            asset.size_bytes = total;
        }
    }
}

fn load_image_manifest(project_dir: &Path) -> Vec<ExtractedImageAsset> {
    let path = manifest_file_path(project_dir);
    let mut assets: Vec<ExtractedImageAsset> = if let Some(m) = store::read_json::<ImageAssetManifest>(&path) {
        m.assets
    } else if let Ok(text) = fs::read_to_string(&path) {
        serde_json::from_str::<Vec<ExtractedImageAsset>>(&text).unwrap_or_default()
    } else {
        Vec::new()
    };
    for a in &mut assets {
        refresh_asset_disk_state(project_dir, a);
    }
    assets.sort_by_key(|a| a.stream_index);
    assets
}

fn merge_manifest_asset(dir: &Path, asset: &ExtractedImageAsset) -> Result<Vec<ExtractedImageAsset>, String> {
    let mut assets = load_image_manifest(dir);
    if let Some(existing) = assets.iter_mut().find(|a| a.stream_index == asset.stream_index) {
        *existing = asset.clone();
    } else {
        assets.push(asset.clone());
    }
    assets.sort_by_key(|a| a.stream_index);
    for a in &mut assets {
        refresh_asset_disk_state(dir, a);
    }
    store::write_json_atomic(&manifest_file_path(dir), &ImageAssetManifest { assets: assets.clone() })?;
    Ok(assets)
}

// ---------------------------------------------------------------------------
// 文本提取
// ---------------------------------------------------------------------------

fn extract_text_bytes(
    video_abs: &Path,
    stream_index: i64,
    codec_id: &str,
    target_format: &str,
) -> Result<Vec<u8>, String> {
    if stream_index < 0 {
        return Err("字幕流索引必须是非负整数".to_string());
    }
    let cid = codec_id.trim().to_ascii_uppercase();
    let candidates: Vec<Vec<&str>> =
        if cid == "S_TEXT/ASS" || target_format == "ass" {
            vec![
                vec!["-c:s", "copy", "-f", "ass", "pipe:1"],
                vec!["-c:s", "ass", "-f", "ass", "pipe:1"],
            ]
        } else if cid == "S_TEXT/SSA" || target_format == "ssa" {
            vec![
                vec!["-c:s", "ssa", "-f", "ass", "pipe:1"],
                vec!["-c:s", "copy", "-f", "ass", "pipe:1"],
            ]
        } else if cid == "S_TEXT/WEBVTT" || target_format == "vtt" {
            vec![
                vec!["-c:s", "copy", "-f", "webvtt", "pipe:1"],
                vec!["-c:s", "webvtt", "-f", "webvtt", "pipe:1"],
            ]
        } else {
            vec![vec!["-c:s", "srt", "-f", "srt", "pipe:1"]]
        };

    let mut last_err = "字幕流未提取到内容".to_string();
    for extra in candidates {
        let mut args = base_ff_args(video_abs);
        args.push(OsString::from("-map"));
        args.push(OsString::from(format!("0:{}", stream_index)));
        args.extend(extra.iter().map(|s| OsString::from(s)));
        match run_tool("ffmpeg", args, Duration::from_secs(120), TEXT_EXTRACT_MAX_STDOUT) {
            Ok(out) => {
                if out.status_success && !out.overflow && !out.stdout.is_empty() {
                    return Ok(out.stdout);
                }
                last_err = if out.overflow {
                    format!("字幕流输出超过 {} MB 上限", TEXT_EXTRACT_MAX_STDOUT / (1024 * 1024))
                } else if !out.status_success {
                    format!("FFmpeg 提取失败（退出码 {:?}）：{}", out.code, out.stderr_tail)
                } else {
                    "FFmpeg 提取结果为空（该字幕轨可能没有文本条目）".to_string()
                };
            }
            Err(e) => last_err = e,
        }
    }
    Err(last_err)
}

fn build_track_meta(t: &MkvSubtitleStreamInfo) -> MkvTrackMeta {
    MkvTrackMeta {
        container_format: "matroska".to_string(),
        matroska_track_number: t.matroska_track_number,
        mkv_track_index: t.mkv_track_index,
        track_uid: t.track_uid.clone(),
        ff_stream_index: t.stream_index.unwrap_or(-1),
        codec_id: t.codec_id.clone(),
        ffmpeg_codec_name: if t.ffmpeg_codec_name.is_empty() || t.ffmpeg_codec_name == "unknown" {
            None
        } else {
            Some(t.ffmpeg_codec_name.clone())
        },
        original_track_name: t.track_name.clone(),
        language_tag: t.language.clone(),
        default_flag: t.default_flag,
        forced_flag: t.forced_flag,
        hearing_impaired_flag: t.hearing_impaired_flag,
    }
}

fn logical_file_name_for(t: &MkvSubtitleStreamInfo) -> String {
    let raw_lang = t
        .normalized_language
        .as_deref()
        .or(t.language.as_deref())
        .unwrap_or("und");
    let clean_lang: String = raw_lang
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect();
    let lang = if clean_lang.is_empty() { "und" } else { clean_lang.as_str() };
    let ext = match t.target_format.as_deref().unwrap_or("srt") {
        "ass" => "ass",
        "ssa" => "ssa",
        "vtt" => "vtt",
        _ => "srt",
    };
    format!("mkv_{}_{}.{}", t.matroska_track_number, lang, ext)
}

fn track_display_name(t: &MkvSubtitleStreamInfo) -> String {
    let base = t
        .track_name
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(|| t.language.clone())
        .unwrap_or_else(|| "MKV内嵌".to_string());
    let fmt = t.target_format.as_deref().unwrap_or("srt").to_ascii_uppercase();
    format!("{} · {}", base, fmt).chars().take(80).collect()
}

// ---------------------------------------------------------------------------
// 图像字幕辅助：VobSub PES 封装、时间码与 palette、PGS 段数估算
// ---------------------------------------------------------------------------

fn format_vobsub_timestamp(total_ms: u64) -> String {
    let hh = total_ms / 3_600_000;
    let mm = (total_ms / 60_000) % 60;
    let ss = (total_ms / 1000) % 60;
    let msec = total_ms % 1000;
    format!("{:02}:{:02}:{:02}:{:03}", hh, mm, ss, msec)
}

fn write_vobsub_pes_for_payload<W: Write>(w: &mut W, payload: &[u8]) -> Result<u64, String> {
    let mut written: u64 = 0;
    if payload.is_empty() {
        return Ok(0);
    }
    for chunk in payload.chunks(MAX_PES_PAYLOAD) {
        let pes_len = (4 + chunk.len()) as u16; // 3 字节标志头 + 1 字节 0x20 + 数据
        let mut hdr = [0u8; 9];
        hdr[0] = 0x00;
        hdr[1] = 0x00;
        hdr[2] = 0x01;
        hdr[3] = 0xBD;
        hdr[4..6].copy_from_slice(&pes_len.to_be_bytes());
        hdr[6] = 0x80;
        hdr[7] = 0x00;
        hdr[8] = 0x00;
        w.write_all(&hdr).map_err(|e| format!("写入 VobSub PES 头失败：{}", e))?;
        w.write_all(&[0x20]).map_err(|e| format!("写入 VobSub 子流标识失败：{}", e))?;
        w.write_all(chunk).map_err(|e| format!("写入 VobSub 数据失败：{}", e))?;
        written += (10 + chunk.len()) as u64;
    }
    Ok(written)
}

fn extract_vobsub_palette(codec_private: &[u8]) -> (String, bool) {
    if let Ok(text) = std::str::from_utf8(codec_private) {
        for line in text.lines() {
            let t = line.trim();
            if t.to_ascii_lowercase().starts_with("palette:") {
                let val = t[8..].trim();
                if !val.is_empty() {
                    return (val.to_string(), false);
                }
            }
        }
        // 纯逗号/空格分隔的 16 个 6 位 hex 颜色
        let tokens: Vec<&str> = text
            .split(|c: char| c == ',' || c.is_whitespace())
            .filter(|s| !s.is_empty())
            .collect();
        if tokens.len() == 16
            && tokens.iter().all(|s| s.len() == 6 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return (tokens.join(","), false);
        }
    }
    if codec_private.len() == 64 {
        let mut colors = Vec::new();
        for i in 0..16 {
            let b = &codec_private[i * 4..i * 4 + 4];
            colors.push(format!("{:02X}{:02X}{:02X}", b[0], b[1], b[2]));
        }
        return (colors.join(","), false);
    }
    (
        "000000,FFFFFF,FFFF00,00FFFF,00FF00,FF00FF,FF0000,0000FF,808080,404040,C0C0C0,FFFF80,80FFFF,80FF80,FF80FF,FF8080"
            .to_string(),
        true,
    )
}

fn count_pgs_segments(path: &Path) -> u64 {
    // FFmpeg -f sup 段格式：13 字节头（"PG" + u32be pts + u32be dts + u8 type + u16be size）+ size 字节负载
    let mut f = match fs::File::open(path) {
        Ok(f) => f,
        Err(_) => return 0,
    };
    let mut count = 0u64;
    let mut hdr = [0u8; 13];
    while count < 1_000_000 {
        match f.read(&mut hdr) {
            Ok(13) if &hdr[0..2] == b"PG" => {
                let sz = u16::from_be_bytes([hdr[11], hdr[12]]) as u64;
                if f.seek(SeekFrom::Current(sz as i64)).is_err() {
                    break;
                }
                count += 1;
            }
            _ => break,
        }
    }
    count
}

fn file_non_empty(p: &Path) -> bool {
    p.is_file() && fs::metadata(p).map(|m| m.len() > 0).unwrap_or(false)
}

fn replace_with_part(part: &Path, final_path: &Path) -> Result<(), String> {
    if !file_non_empty(part) {
        let _ = fs::remove_file(part);
        return Err(format!("提取输出文件为空：{}", part.display()));
    }
    if final_path.exists() {
        // 仅在目标为空文件（上次残留）时移除；非空目标在上层已被复用拦截
        let non_empty = file_non_empty(final_path);
        if non_empty {
            return Ok(());
        }
        fs::remove_file(final_path)
            .map_err(|e| format!("清理空目标文件失败 {}：{}", final_path.display(), e))?;
    }
    fs::rename(part, final_path).map_err(|e| {
        format!(
            "重命名临时提取文件失败 {} -> {}：{}",
            part.display(),
            final_path.display(),
            e
        )
    })
}

fn make_asset_base(t: &MkvSubtitleStreamInfo) -> ExtractedImageAsset {
    ExtractedImageAsset {
        stream_index: t.stream_index.unwrap_or(-1),
        codec_id: t.codec_id.clone(),
        image_format: t.image_format.clone().unwrap_or_else(|| "unknown".to_string()),
        track_name: t.track_name.clone(),
        language: t.language.clone(),
        primary_rel_path: String::new(),
        asset_rel_paths: Vec::new(),
        size_bytes: 0,
        packet_count: 0,
        extracted_at: logging::now_iso(),
        exists_on_disk: true,
    }
}

fn reuse_existing_vobsub(
    dir: &Path,
    out_dir: &Path,
    rel_dir: &str,
    t: &MkvSubtitleStreamInfo,
    existing_map: &HashMap<i64, ExtractedImageAsset>,
) -> ExtractedImageAsset {
    if let Some(old) = existing_map.get(&t.stream_index.unwrap_or(-1)) {
        if old.primary_rel_path == format!("{}/original.idx", rel_dir) {
            let mut a = old.clone();
            refresh_asset_disk_state(dir, &mut a);
            return a;
        }
    }
    let idx_path = out_dir.join("original.idx");
    let sub_path = out_dir.join("original.sub");
    let mut a = make_asset_base(t);
    a.primary_rel_path = format!("{}/original.idx", rel_dir);
    a.asset_rel_paths = vec![
        format!("{}/original.idx", rel_dir),
        format!("{}/original.sub", rel_dir),
    ];
    a.size_bytes = fs::metadata(&idx_path).map(|m| m.len()).unwrap_or(0)
        + fs::metadata(&sub_path).map(|m| m.len()).unwrap_or(0);
    a
}

// ---------------------------------------------------------------------------
// 公开业务接口
// ---------------------------------------------------------------------------

/// 扫描当前项目源视频（原始 MKV）的音轨、内嵌字幕轨、附件、同名外挂字幕与已提取图像素材清单。
pub fn scan_project(
    paths: &store::Paths,
    project_id: &str,
    external_dir_override: Option<String>,
) -> Result<MkvSubtitleScanResult, String> {
    let (dir, project, video_abs) = load_project_source(paths, project_id)?;

    // 若显式传入了非空 override 且目录存在，持久化到 mkv_import_context.json
    let mut ctx = read_import_context(&dir);
    if let Some(s) = external_dir_override.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        if Path::new(s).is_dir() {
            ctx.external_dir_override = Some(s.to_string());
            if let Err(e) = store::write_json_atomic(&context_file_path(&dir), &ctx) {
                logging::warn(&format!("持久化外挂字幕目录设置失败：{}", e));
            }
        }
    }

    let (ff_json, ff_streams) = probe_video_file(&video_abs)?;
    let format_name = ff_json
        .get("format")
        .and_then(|f| value_str(f, "format_name"))
        .unwrap_or_default();
    let ext_is_mkv = video_abs
        .extension()
        .map(|e| e.to_string_lossy().eq_ignore_ascii_case("mkv"))
        .unwrap_or(false);
    let is_mkv = ext_is_mkv || format_name.contains("matroska");
    let container_format = if !format_name.is_empty() {
        format_name
    } else if is_mkv {
        "matroska".to_string()
    } else {
        "unknown".to_string()
    };

    let ebml_res: Option<EbmlParseResult> = if is_mkv {
        match ebml::parse_matroska(&video_abs) {
            Ok(r) => Some(r),
            Err(e) => {
                logging::warn(&format!("解析 MKV EBML 元数据失败，降级使用 ffprobe 信息：{}", e));
                None
            }
        }
    } else {
        None
    };

    let subtitle_streams = build_subtitle_infos(&project, ebml_res.as_ref(), &ff_streams);

    let ebml_audio: Vec<&MatroskaTrackEntry> = ebml_res
        .as_ref()
        .map(|r| r.tracks.iter().filter(|t| t.track_type == TRACK_TYPE_AUDIO).collect())
        .unwrap_or_default();
    let audio_streams: Vec<MkvAudioStreamInfo> = ff_streams
        .iter()
        .filter(|s| s.codec_type == "audio")
        .enumerate()
        .map(|(idx, s)| {
            let paired = ebml_audio.get(idx);
            MkvAudioStreamInfo {
                stream_index: s.index,
                codec_name: s.codec_name.clone(),
                codec_long_name: s.codec_long_name.clone(),
                language: s.language.clone().or_else(|| paired.and_then(|p| p.language.clone())),
                title: s.title.clone().or_else(|| paired.and_then(|p| p.name.clone())),
                channels: s.channels,
                sample_rate: s.sample_rate,
                channel_layout: s.channel_layout.clone(),
                default_flag: s.default_flag.unwrap_or(false),
                forced_flag: s.forced_flag.unwrap_or(false),
                mkv_track_index: paired.map(|p| p.mkv_track_index),
                matroska_track_number: paired.map(|p| p.track_number),
            }
        })
        .collect();

    let attachments: Vec<MkvAttachmentInfo> = ebml_res
        .as_ref()
        .map(|r| {
            r.attachments
                .iter()
                .map(|a| MkvAttachmentInfo {
                    file_name: if a.file_name.is_empty() { "attachment".into() } else { a.file_name.clone() },
                    mime_type: a.mime_type.clone(),
                    size_bytes: a.size_bytes,
                    file_uid: a.file_uid.map(|u| u.to_string()),
                })
                .collect()
        })
        .unwrap_or_default();

    let video_stream = ff_streams.iter().find(|s| s.codec_type == "video");
    let duration_sec = ff_json
        .get("format")
        .and_then(|f| value_str(f, "duration"))
        .and_then(|s| s.parse::<f64>().ok())
        .or_else(|| ebml_res.as_ref().and_then(|r| r.duration_sec))
        .unwrap_or(project.source.video.duration_sec);
    let width = video_stream.and_then(|s| s.width).unwrap_or(project.source.video.width);
    let height = video_stream.and_then(|s| s.height).unwrap_or(project.source.video.height);
    let fps = video_stream.and_then(|s| s.fps).unwrap_or(project.source.video.fps);
    let video_codec = video_stream
        .map(|s| s.codec_name.clone())
        .or(project.source.video.video_codec.clone());

    let video_file_name = ctx
        .original_file_name
        .clone()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| project.source.video.file_name.clone().filter(|s| !s.trim().is_empty()))
        .unwrap_or_else(|| {
            video_abs
                .file_name()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_else(|| "video.mkv".to_string())
        });
    let movie_stem = Path::new(&video_file_name)
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| video_file_name.clone());

    let external_dir_path = effective_external_dir(&ctx, external_dir_override.as_deref());
    let imported_paths: HashSet<String> = ctx.imported_external_paths.iter().cloned().collect();
    let external_subtitles = match &external_dir_path {
        Some(ed) => discover_external_subtitles(ed, &movie_stem, &imported_paths, &project),
        None => Vec::new(),
    };

    let image_assets = load_image_manifest(&dir);

    Ok(MkvSubtitleScanResult {
        project_id: project_id.to_string(),
        is_mkv,
        container_format,
        video_file_name,
        video_rel_path: project.source.video.rel_path.clone(),
        duration_sec,
        width,
        height,
        fps,
        video_codec,
        audio_streams,
        subtitle_streams,
        attachments,
        external_subtitles,
        external_dir: external_dir_path.map(|p| p.to_string_lossy().to_string()),
        image_assets,
    })
}

/// 提取指定内嵌文本字幕流并构建字幕导入预览（origin = "mkv_embedded"，附带 MkvTrackMeta）。
pub fn inspect_embedded_text(
    paths: &store::Paths,
    project_id: &str,
    stream_index: i64,
) -> Result<ImportPreview, String> {
    let scan = scan_project(paths, project_id, None)?;
    let track = scan
        .subtitle_streams
        .iter()
        .find(|s| s.stream_index == Some(stream_index))
        .ok_or_else(|| format!("当前源视频中未找到 streamIndex={} 的内嵌字幕流，请重新扫描", stream_index))?;
    if !track.text_import_supported {
        return Err(track.unsupported_reason.clone().unwrap_or_else(|| {
            format!("该字幕轨（{}）不支持直接文本导入", track.codec_id)
        }));
    }
    let (_dir, _project, video_abs) = load_project_source(paths, project_id)?;
    let target = track.target_format.as_deref().unwrap_or("srt");
    let bytes = extract_text_bytes(&video_abs, stream_index, &track.codec_id, target)?;
    let logical_name = logical_file_name_for(track);
    let meta = build_track_meta(track);
    subtitle_tracks::build_preview_with_origin(
        paths,
        project_id,
        logical_name,
        bytes,
        Some("mkv_embedded".to_string()),
        Some(meta),
        track.normalized_language.clone(),
    )
}

fn resolve_discovered_external<'a>(
    requested: &str,
    candidates: &'a [ExternalSubtitleCandidate],
) -> Option<&'a ExternalSubtitleCandidate> {
    if let Some(c) = candidates.iter().find(|c| c.path == requested) {
        return Some(c);
    }
    let req_canon = fs::canonicalize(requested).ok()?;
    candidates
        .iter()
        .find(|c| fs::canonicalize(&c.path).map(|p| p == req_canon).unwrap_or(false))
}

/// 批量导入选中的内嵌文本字幕流与同名校验通过的外挂字幕文件（逐条独立，单条失败不中断整批）。
pub fn import_selected(
    paths: &store::Paths,
    project_id: &str,
    opts: MkvImportOptions,
) -> Result<MkvImportSummary, String> {
    let (dir, initial_project, video_abs) = load_project_source(paths, project_id)?;
    let had_active = initial_project.active_subtitle_track_id.is_some();
    let mut auto_activate_pending = opts.auto_activate.unwrap_or(!had_active);
    let allow_dup = opts.allow_duplicates.unwrap_or(false);
    let mut current_project = initial_project.clone();

    let mut results: Vec<MkvImportItemResult> = Vec::new();
    let mut imported_count = 0u32;
    let mut skipped_count = 0u32;
    let mut failed_count = 0u32;

    if !opts.stream_indices.is_empty() {
        let scan = scan_project(paths, project_id, None)?;
        let mut seen_si: HashSet<i64> = HashSet::new();
        for si in opts.stream_indices {
            if !seen_si.insert(si) {
                continue; // 请求内去重
            }
            let key = si.to_string();
            let found = if si >= 0 {
                scan.subtitle_streams.iter().find(|s| s.stream_index == Some(si))
            } else {
                None
            };
            let track = match found {
                Some(t) => t,
                None => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: format!("stream_{}", si),
                        format: None,
                        language: None,
                        cue_count: None,
                        message: "该流不属于当前源视频的内嵌字幕流（或不存在）".into(),
                    });
                    continue;
                }
            };

            let logical_name = logical_file_name_for(track);
            let fmt = track.target_format.clone().unwrap_or_else(|| "srt".into());
            let lang = track.normalized_language.clone();

            if !track.text_import_supported {
                failed_count += 1;
                results.push(MkvImportItemResult {
                    kind: "embedded".into(),
                    key,
                    ok: false,
                    skipped: false,
                    track_id: None,
                    file_name: logical_name,
                    format: Some(fmt),
                    language: lang,
                    cue_count: None,
                    message: track
                        .unsupported_reason
                        .clone()
                        .unwrap_or_else(|| "该内嵌字幕编码不支持文本导入".into()),
                });
                continue;
            }

            if !allow_dup {
                let existing = current_project.subtitle_tracks.iter().find(|st| {
                    st.origin.as_deref() == Some("mkv_embedded")
                        && st.mkv_meta.as_ref().map(|m| m.ff_stream_index) == Some(si)
                });
                if let Some(ex) = existing {
                    skipped_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: true,
                        skipped: true,
                        track_id: Some(ex.track_id.clone()),
                        file_name: logical_name,
                        format: Some(ex.format.clone()),
                        language: ex.language.clone(),
                        cue_count: Some(ex.cue_count),
                        message: "该项目已导入过此 MKV 内嵌字幕流，已跳过（未重复建轨）".into(),
                    });
                    continue;
                }
            }

            let bytes = match extract_text_bytes(
                &video_abs,
                si,
                &track.codec_id,
                track.target_format.as_deref().unwrap_or("srt"),
            ) {
                Ok(b) => b,
                Err(e) => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: logical_name,
                        format: Some(fmt),
                        language: lang,
                        cue_count: None,
                        message: format!("提取内嵌字幕字节失败：{}", e),
                    });
                    continue;
                }
            };

            let meta = build_track_meta(track);
            let preview = match subtitle_tracks::build_preview_with_origin(
                paths,
                project_id,
                logical_name.clone(),
                bytes,
                Some("mkv_embedded".to_string()),
                Some(meta),
                track.normalized_language.clone(),
            ) {
                Ok(p) => p,
                Err(e) => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: logical_name,
                        format: Some(fmt),
                        language: lang,
                        cue_count: None,
                        message: format!("解析内嵌字幕预览失败：{}", e),
                    });
                    continue;
                }
            };

            let this_auto = auto_activate_pending;
            let name = track_display_name(track);
            match subtitle_tracks::do_commit_import(
                paths,
                project_id,
                CommitImportOptions {
                    preview_id: preview.preview_id,
                    mode: "add".to_string(),
                    confirm_replace: false,
                    target_track_id: None,
                    auto_activate: Some(this_auto),
                    name: Some(name),
                    language: track.normalized_language.clone(),
                    fixes: SubtitleFixOptions::default(),
                },
            ) {
                Ok(res) => {
                    auto_activate_pending = false;
                    current_project = res.project.clone();
                    imported_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: true,
                        skipped: false,
                        track_id: Some(res.track_id),
                        file_name: logical_name,
                        format: Some(res.format),
                        language: res.language.or_else(|| track.normalized_language.clone()),
                        cue_count: Some(res.cue_count.min(u32::MAX as usize) as u32),
                        message: res.message,
                    });
                }
                Err(e) => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "embedded".into(),
                        key,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: logical_name,
                        format: Some(fmt),
                        language: lang,
                        cue_count: None,
                        message: format!("提交内嵌字幕轨道失败：{}", e),
                    });
                }
            }
        }
    }

    if !opts.external_paths.is_empty() {
        // 安全校验：重新扫描当前项目发现列表，只允许列表中的路径
        let fresh_scan = scan_project(paths, project_id, None)?;
        let mut seen_ext: HashSet<String> = HashSet::new();
        let mut newly_imported_paths: Vec<String> = Vec::new();

        for req_path in opts.external_paths {
            if !seen_ext.insert(req_path.clone()) {
                continue;
            }
            let cand = match resolve_discovered_external(&req_path, &fresh_scan.external_subtitles) {
                Some(c) => c,
                None => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "external".into(),
                        key: req_path.clone(),
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: Path::new(&req_path)
                            .file_name()
                            .map(|s| s.to_string_lossy().to_string())
                            .unwrap_or_else(|| req_path.clone()),
                        format: None,
                        language: None,
                        cue_count: None,
                        message: "该文件不在当前项目同名外挂字幕发现列表中（出于安全已拒绝读取）".into(),
                    });
                    continue;
                }
            };

            let fmt = Some(cand.format.clone());
            let lang = cand.language.clone();
            let this_auto = auto_activate_pending;

            let inspect_res = subtitle_tracks::do_inspect_file(paths, project_id, &cand.path);
            let preview_id = match inspect_res {
                Ok(p) => p.preview_id,
                Err(e) => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "external".into(),
                        key: req_path,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: cand.file_name.clone(),
                        format: fmt,
                        language: lang,
                        cue_count: None,
                        message: format!("外挂字幕解析预览失败：{}", e),
                    });
                    continue;
                }
            };

            match subtitle_tracks::do_commit_import(
                paths,
                project_id,
                CommitImportOptions {
                    preview_id,
                    mode: "add".to_string(),
                    confirm_replace: false,
                    target_track_id: None,
                    auto_activate: Some(this_auto),
                    name: Some(cand.file_name.clone()),
                    language: cand.language.clone(),
                    fixes: SubtitleFixOptions::default(),
                },
            ) {
                Ok(res) => {
                    auto_activate_pending = false;
                    current_project = res.project.clone();
                    imported_count += 1;
                    newly_imported_paths.push(cand.path.clone());
                    results.push(MkvImportItemResult {
                        kind: "external".into(),
                        key: req_path,
                        ok: true,
                        skipped: false,
                        track_id: Some(res.track_id),
                        file_name: cand.file_name.clone(),
                        format: Some(res.format),
                        language: res.language.or_else(|| cand.language.clone()),
                        cue_count: Some(res.cue_count.min(u32::MAX as usize) as u32),
                        message: res.message,
                    });
                }
                Err(e) => {
                    failed_count += 1;
                    results.push(MkvImportItemResult {
                        kind: "external".into(),
                        key: req_path,
                        ok: false,
                        skipped: false,
                        track_id: None,
                        file_name: cand.file_name.clone(),
                        format: fmt,
                        language: lang,
                        cue_count: None,
                        message: format!("提交外挂字幕轨道失败：{}", e),
                    });
                }
            }
        }

        if !newly_imported_paths.is_empty() {
            let mut ctx = read_import_context(&dir);
            for p in newly_imported_paths {
                if !ctx.imported_external_paths.contains(&p) {
                    ctx.imported_external_paths.push(p);
                }
            }
            if let Err(e) = store::write_json_atomic(&context_file_path(&dir), &ctx) {
                logging::warn(&format!("更新已导入外挂字幕记录失败：{}", e));
            }
        }
    }

    let latest_project: ProjectData = store::read_json(&dir.join("project.json")).unwrap_or(current_project);
    let active_track = latest_project
        .active_subtitle_track_id
        .as_deref()
        .and_then(|id| latest_project.subtitle_tracks.iter().find(|t| t.track_id == id))
        .or_else(|| latest_project.subtitle_tracks.first());
    let active_doc = active_track.and_then(|t| subtitle_tracks::read_track_doc(&dir, t).ok());

    Ok(MkvImportSummary {
        imported_count,
        skipped_count,
        failed_count,
        results,
        project: latest_project,
        active_doc,
    })
}

/// 提取图像型字幕（PGS / VobSub / DVBSub）原始素材；已存在非空原始提取文件时直接复用，绝不覆盖。
pub fn extract_image_assets(
    paths: &store::Paths,
    project_id: &str,
    stream_indices: Vec<i64>,
) -> Result<MkvImageExtractSummary, String> {
    let (dir, project, video_abs) = load_project_source(paths, project_id)?;
    let scan = scan_project(paths, project_id, None)?;
    let initial_assets = load_image_manifest(&dir);
    let existing_map: HashMap<i64, ExtractedImageAsset> = initial_assets
        .iter()
        .map(|a| (a.stream_index, a.clone()))
        .collect();

    let ebml_private_by_midx: HashMap<u64, Vec<u8>> = if scan.is_mkv {
        ebml::parse_matroska(&video_abs)
            .map(|r| {
                r.tracks
                    .into_iter()
                    .map(|t| (t.mkv_track_index, t.codec_private))
                    .collect()
            })
            .unwrap_or_default()
    } else {
        HashMap::new()
    };

    let mut all_assets = initial_assets;
    let mut results = Vec::new();
    let mut seen: HashSet<i64> = HashSet::new();
    let (mut ok_cnt, mut fail_cnt, mut reuse_cnt) = (0u32, 0u32, 0u32);

    for si in stream_indices {
        if !seen.insert(si) {
            continue;
        }
        let found = if si >= 0 {
            scan.subtitle_streams.iter().find(|s| s.stream_index == Some(si))
        } else {
            None
        };
        let track = match found {
            Some(t) if t.subtitle_kind == "image" || t.image_format.is_some() => t,
            Some(_) => {
                fail_cnt += 1;
                results.push(MkvImageExtractItem {
                    stream_index: si,
                    ok: false,
                    asset: None,
                    message: "该流是文本或未知类型字幕轨，不属于图像型字幕（文本轨请使用内嵌文本导入）".into(),
                });
                continue;
            }
            None => {
                fail_cnt += 1;
                results.push(MkvImageExtractItem {
                    stream_index: si,
                    ok: false,
                    asset: None,
                    message: format!("未找到 streamIndex={} 的内嵌字幕流", si),
                });
                continue;
            }
        };

        let rel_dir = format!("subtitles/extracted/si_{}", si);
        let out_dir = dir.join(&rel_dir);
        if let Err(e) = fs::create_dir_all(&out_dir) {
            fail_cnt += 1;
            results.push(MkvImageExtractItem {
                stream_index: si,
                ok: false,
                asset: None,
                message: format!("创建图像字幕输出目录失败：{}", e),
            });
            continue;
        }
        let image_fmt = track.image_format.as_deref().unwrap_or("");

        let attempt: Result<(ExtractedImageAsset, String), String> = match image_fmt {
            "PGS" => {
                let sup_path = out_dir.join("original.sup");
                if file_non_empty(&sup_path) {
                    let mut a = existing_map
                        .get(&si)
                        .filter(|old| old.primary_rel_path == format!("{}/original.sup", rel_dir))
                        .cloned()
                        .unwrap_or_else(|| {
                            let mut base = make_asset_base(track);
                            base.primary_rel_path = format!("{}/original.sup", rel_dir);
                            base.asset_rel_paths = vec![format!("{}/original.sup", rel_dir)];
                            base
                        });
                    a.asset_rel_paths = vec![format!("{}/original.sup", rel_dir)];
                    refresh_asset_disk_state(&dir, &mut a);
                    a.packet_count = if a.packet_count > 0 { a.packet_count } else { count_pgs_segments(&sup_path) };
                    Ok((a, "已存在原始提取文件，直接复用未覆盖（PGS .sup）".into()))
                } else {
                    let part = out_dir.join("original.sup.part");
                    let _ = fs::remove_file(&part);
                    let mut args = base_ff_args(&video_abs);
                    args.extend(os_args(&["-map", &format!("0:{}", si), "-c:s", "copy", "-f", "sup", "-y"]));
                    args.push(part.as_os_str().to_os_string());
                    let run_res = run_tool("ffmpeg", args, Duration::from_secs(300), 16 * 1024 * 1024);
                    let run_msg = match run_res {
                        Ok(o) if o.status_success => replace_with_part(&part, &sup_path),
                        Ok(o) => {
                            let _ = fs::remove_file(&part);
                            Err(format!("PGS 提取失败（退出码 {:?}）：{}", o.code, o.stderr_tail))
                        }
                        Err(e) => {
                            let _ = fs::remove_file(&part);
                            Err(e)
                        }
                    };
                    match run_msg {
                        Ok(()) => {
                            let mut a = make_asset_base(track);
                            a.primary_rel_path = format!("{}/original.sup", rel_dir);
                            a.asset_rel_paths = vec![format!("{}/original.sup", rel_dir)];
                            a.packet_count = count_pgs_segments(&sup_path); // PGS 段数估算作为 packet_count
                            refresh_asset_disk_state(&dir, &mut a);
                            Ok((a, "已提取 PGS 原始 .sup 字幕流素材".into()))
                        }
                        Err(e) => Err(e),
                    }
                }
            }
            "VobSub" => {
                let idx_path = out_dir.join("original.idx");
                let sub_path = out_dir.join("original.sub");
                if file_non_empty(&idx_path) && file_non_empty(&sub_path) {
                    let mut a = reuse_existing_vobsub(&dir, &out_dir, &rel_dir, track, &existing_map);
                    refresh_asset_disk_state(&dir, &mut a);
                    Ok((a, "已存在原始提取文件，直接复用未覆盖（VobSub .idx/.sub）".into()))
                } else {
                    match extract_vobsub_to_files(&video_abs, si, track.subtitle_ordinal, project.source.video.width, project.source.video.height, &out_dir, track, ebml_private_by_midx.get(&track.mkv_track_index)) {
                        Ok((packet_count, palette_fallback)) => {
                            let mut a = make_asset_base(track);
                            a.primary_rel_path = format!("{}/original.idx", rel_dir);
                            a.asset_rel_paths = vec![
                                format!("{}/original.idx", rel_dir),
                                format!("{}/original.sub", rel_dir),
                            ];
                            a.packet_count = packet_count;
                            refresh_asset_disk_state(&dir, &mut a);
                            let msg = if palette_fallback {
                                "已生成 VobSub .idx/.sub（未找到原始调色板，已使用默认调色板）".to_string()
                            } else {
                                "已从原始 MKV 切包重建 VobSub .idx/.sub 素材包".to_string()
                            };
                            Ok((a, msg))
                        }
                        Err(e) => Err(e),
                    }
                }
            }
            "DVBSub" => {
                let ts_path = out_dir.join("original_dvb.ts");
                let mkv_path = out_dir.join("original_dvb.mkv");
                if file_non_empty(&ts_path) || file_non_empty(&mkv_path) {
                    let chosen = if file_non_empty(&ts_path) { &ts_path } else { &mkv_path };
                    let name = chosen.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| "original_dvb.ts".into());
                    let mut a = existing_map
                        .get(&si)
                        .cloned()
                        .unwrap_or_else(|| make_asset_base(track));
                    a.primary_rel_path = format!("{}/{}", rel_dir, name);
                    a.asset_rel_paths = vec![format!("{}/{}", rel_dir, name)];
                    refresh_asset_disk_state(&dir, &mut a);
                    Ok((a, "已存在原始提取文件，直接复用未覆盖（DVBSub）".into()))
                } else {
                    extract_dvb_to_files(&dir, &video_abs, si, &out_dir, &rel_dir, track)
                }
            }
            _ => Err(format!("不支持的图像字幕格式：{}", track.codec_id)),
        };

        match attempt {
            Ok((asset, msg)) => {
                let is_reuse = msg.contains("复用");
                if is_reuse {
                    reuse_cnt += 1;
                } else {
                    ok_cnt += 1;
                }
                match merge_manifest_asset(&dir, &asset) {
                    Ok(updated) => {
                        all_assets = updated;
                        results.push(MkvImageExtractItem {
                            stream_index: si,
                            ok: true,
                            asset: Some(asset),
                            message: msg,
                        });
                    }
                    Err(e) => {
                        results.push(MkvImageExtractItem {
                            stream_index: si,
                            ok: true,
                            asset: Some(asset),
                            message: format!("{}（但写入 manifest 失败：{}）", msg, e),
                        });
                    }
                }
            }
            Err(e) => {
                fail_cnt += 1;
                results.push(MkvImageExtractItem {
                    stream_index: si,
                    ok: false,
                    asset: None,
                    message: e,
                });
            }
        }
    }

    for a in &mut all_assets {
        refresh_asset_disk_state(&dir, a);
    }

    Ok(MkvImageExtractSummary {
        results,
        assets: all_assets,
        message: format!(
            "图像字幕素材处理完成：新提取 {} 条，复用已有 {} 条，失败 {} 条",
            ok_cnt, reuse_cnt, fail_cnt
        ),
    })
}

fn extract_vobsub_to_files(
    video_abs: &Path,
    si: i64,
    subtitle_ordinal: u64,
    video_w: u32,
    video_h: u32,
    out_dir: &Path,
    track: &MkvSubtitleStreamInfo,
    codec_private: Option<&Vec<u8>>,
) -> Result<(u64, bool), String> {
    // 1) 读取全部原始字幕包拼接字节
    let mut data_args = base_ff_args(video_abs);
    data_args.extend(os_args(&["-map", &format!("0:{}", si), "-c:s", "copy", "-f", "data", "pipe:1"]));
    let data_bytes = run_tool_ok("ffmpeg", data_args, Duration::from_secs(300), IMAGE_DATA_MAX_STDOUT)?;

    // 2) 读取该字幕流的 packet 表（用 s:<ordinal> 选择器避免拉取全片音视频 packets，再按 stream_index 精确过滤）
    let probe_packets = |use_selector: bool| -> Result<Vec<(f64, usize)>, String> {
        let mut args = os_args(&["-v", "error", "-print_format", "json"]);
        if use_selector {
            args.push(OsString::from("-select_streams"));
            args.push(OsString::from(format!("s:{}", subtitle_ordinal)));
        }
        args.extend(os_args(&["-show_packets", "-show_entries", "packet=stream_index,pts_time,size"]));
        args.push(video_abs.as_os_str().to_os_string());
        let raw = run_tool_ok("ffprobe", args, Duration::from_secs(180), 64 * 1024 * 1024)?;
        let val: serde_json::Value = serde_json::from_slice(&raw)
            .map_err(|e| format!("解析 ffprobe packet JSON 失败：{}", e))?;
        let arr = val.get("packets").and_then(|p| p.as_array()).cloned().unwrap_or_default();
        let mut list = Vec::new();
        for p in arr {
            let p_si = p.get("stream_index").and_then(|x| x.as_i64()).unwrap_or(-1);
            if p_si != si {
                continue;
            }
            let size_u64 = p
                .get("size")
                .and_then(|x| x.as_u64().or_else(|| x.as_str().and_then(|s| s.parse::<u64>().ok())))
                .unwrap_or(0);
            let pts = p
                .get("pts_time")
                .and_then(|x| x.as_str().and_then(|s| s.parse::<f64>().ok()).or_else(|| x.as_f64()))
                .unwrap_or(0.0);
            list.push((pts, size_u64 as usize));
        }
        Ok(list)
    };

    let mut packets = probe_packets(true)?;
    let sum_sizes = |pk: &[(f64, usize)]| -> u64 { pk.iter().map(|x| x.1 as u64).sum() };
    if sum_sizes(&packets) != data_bytes.len() as u64 {
        packets = probe_packets(false)?;
    }
    if packets.is_empty() {
        return Err("未获取到该 VobSub 流的 packet 信息（列表为空）".to_string());
    }
    if sum_sizes(&packets) != data_bytes.len() as u64 {
        return Err(format!(
            "VobSub 包大小与原始码流总字节数不一致（包合计 {}，码流 {}），已中止未写入文件",
            sum_sizes(&packets),
            data_bytes.len()
        ));
    }

    // 3) 写 .sub.part 并同步收集 .idx 行
    let sub_part = out_dir.join("original.sub.part");
    let idx_part = out_dir.join("original.idx.part");
    let _ = fs::remove_file(&sub_part);
    let _ = fs::remove_file(&idx_part);

    let (palette, palette_fallback) = extract_vobsub_palette(codec_private.map(|v| v.as_slice()).unwrap_or(&[]));
    let lang_short = track
        .normalized_language
        .as_deref()
        .or(track.language.as_deref())
        .unwrap_or("en")
        .chars()
        .take(2)
        .collect::<String>();
    let lang_short = if lang_short.len() == 2 { lang_short } else { "en".to_string() };

    let size_w = if video_w > 0 { video_w } else { 720 };
    let size_h = if video_h > 0 { video_h } else { 480 };

    {
        let mut lines = vec![
            "# VobSub index file, v7 (do not modify this line!)".to_string(),
            format!("size: {}, {}", size_w, size_h),
            "org: 0, 0".to_string(),
            "scale: 100%, 100%".to_string(),
            "alpha: 100%".to_string(),
            "smooth: OFF".to_string(),
            "fadein/out: 50, 50".to_string(),
            "align: OFF at LEFT TOP".to_string(),
            "time offset: 0".to_string(),
            "forced subs: OFF".to_string(),
            format!("lang: {}", lang_short),
            format!("palette: {}", palette),
            format!("id: {}, index: 0", lang_short),
        ];

        let write_res: Result<(), String> = (|| {
            let f = fs::File::create(&sub_part).map_err(|e| format!("创建 .sub 临时文件失败：{}", e))?;
            let mut w = std::io::BufWriter::new(f);
            let mut offset: u64 = 0;
            let mut cursor: usize = 0;
            for (pts, size) in &packets {
                if *size == 0 || cursor + *size > data_bytes.len() {
                    return Err("VobSub packet 偏移超出码流缓冲".to_string());
                }
                let ms = if *pts > 0.0 && pts.is_finite() { (*pts * 1000.0).round() as u64 } else { 0 };
                lines.push(format!("timestamp: {}, filepos: {:010x}", format_vobsub_timestamp(ms), offset));
                let payload = &data_bytes[cursor..cursor + *size];
                offset += write_vobsub_pes_for_payload(&mut w, payload)?;
                cursor += *size;
            }
            w.flush().map_err(|e| format!("刷新 .sub 文件失败：{}", e))?;
            drop(w);
            let text = lines.join("\n") + "\n";
            fs::write(&idx_part, text.as_bytes()).map_err(|e| format!("写入 .idx 临时文件失败：{}", e))?;
            Ok(())
        })();

        if let Err(e) = write_res {
            let _ = fs::remove_file(&sub_part);
            let _ = fs::remove_file(&idx_part);
            return Err(e);
        }
    }

    replace_with_part(&sub_part, &out_dir.join("original.sub"))?;
    replace_with_part(&idx_part, &out_dir.join("original.idx"))?;
    Ok((packets.len() as u64, palette_fallback))
}

fn extract_dvb_to_files(
    project_dir: &Path,
    video_abs: &Path,
    si: i64,
    out_dir: &Path,
    rel_dir: &str,
    track: &MkvSubtitleStreamInfo,
) -> Result<(ExtractedImageAsset, String), String> {
    // 优先 MPEG-TS（DVBSub 原生封装），不支持再退 Matroska
    let candidates = [
        ("original_dvb.ts.part", "original_dvb.ts", "mpegts"),
        ("original_dvb.mkv.part", "original_dvb.mkv", "matroska"),
    ];
    let mut last_err = "DVBSub 重封装失败".to_string();
    for (part_name, final_name, mux_fmt) in candidates {
        let part = out_dir.join(part_name);
        let _ = fs::remove_file(&part);
        let mut args = base_ff_args(video_abs);
        args.extend(os_args(&["-map", &format!("0:{}", si), "-c:s", "copy", "-f", mux_fmt, "-y"]));
        args.push(part.as_os_str().to_os_string());
        match run_tool("ffmpeg", args, Duration::from_secs(300), 16 * 1024 * 1024) {
            Ok(o) if o.status_success => {
                let final_path = out_dir.join(final_name);
                replace_with_part(&part, &final_path)?;
                let mut a = make_asset_base(track);
                a.image_format = "DVBSub".to_string();
                a.primary_rel_path = format!("{}/{}", rel_dir, final_name);
                a.asset_rel_paths = vec![format!("{}/{}", rel_dir, final_name)];
                refresh_asset_disk_state(project_dir, &mut a);
                return Ok((a, format!("已将 DVBSub 原始字幕流重封装为 {}（图像字幕素材，非文本）", final_name)));
            }
            Ok(o) => {
                let _ = fs::remove_file(&part);
                last_err = format!("DVBSub {} 重封装失败（退出码 {:?}）：{}", mux_fmt, o.code, o.stderr_tail);
            }
            Err(e) => {
                let _ = fs::remove_file(&part);
                last_err = e;
            }
        }
    }
    Err(last_err)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso639_language_normalization() {
        assert_eq!(normalize_language("eng").as_deref(), Some("en"));
        assert_eq!(normalize_language("chi").as_deref(), Some("zh"));
        assert_eq!(normalize_language("zho").as_deref(), Some("zh"));
        assert_eq!(normalize_language("jpn").as_deref(), Some("ja"));
        assert_eq!(normalize_language("kor").as_deref(), Some("ko"));
        assert_eq!(normalize_language("fre").as_deref(), Some("fr"));
        assert_eq!(normalize_language("fra").as_deref(), Some("fr"));
        assert_eq!(normalize_language("ger").as_deref(), Some("de"));
        assert_eq!(normalize_language("deu").as_deref(), Some("de"));
        assert_eq!(normalize_language("spa").as_deref(), Some("es"));
        assert_eq!(normalize_language("rus").as_deref(), Some("ru"));
        assert_eq!(normalize_language("por").as_deref(), Some("pt"));
        assert_eq!(normalize_language("ita").as_deref(), Some("it"));
        assert_eq!(normalize_language("hin").as_deref(), Some("hi"));
        assert_eq!(normalize_language("ara").as_deref(), Some("ar"));
        assert_eq!(normalize_language("und"), None);
        assert_eq!(normalize_language("UND"), None);
        assert_eq!(normalize_language(""), None);
        assert_eq!(normalize_language("EN").as_deref(), Some("en"));
        assert_eq!(normalize_language("zh-CN").as_deref(), Some("zh-cn"));
        assert_eq!(normalize_language("zh-TW").as_deref(), Some("zh-tw"));
    }

    #[test]
    fn subtitle_codec_classification_matrix() {
        let utf8 = classify_subtitle_codec("S_TEXT/UTF8", Some(2));
        assert_eq!(utf8.kind, "text");
        assert_eq!(utf8.target_format.as_deref(), Some("srt"));
        assert!(utf8.text_import_supported);
        assert!(!classify_subtitle_codec("S_TEXT/UTF8", None).text_import_supported);

        assert_eq!(classify_subtitle_codec("S_TEXT/ASS", Some(1)).target_format.as_deref(), Some("ass"));
        assert_eq!(classify_subtitle_codec("S_TEXT/SSA", Some(1)).target_format.as_deref(), Some("ssa"));
        assert_eq!(classify_subtitle_codec("S_TEXT/WEBVTT", Some(1)).target_format.as_deref(), Some("vtt"));

        let usf = classify_subtitle_codec("S_TEXT/USF", None);
        assert_eq!(usf.kind, "text");
        assert!(!usf.text_import_supported);
        assert_eq!(usf.unsupported_reason.as_deref(), Some(USF_REASON));

        let pgs = classify_subtitle_codec("S_HDMV/PGS", Some(3));
        assert_eq!(pgs.kind, "image");
        assert_eq!(pgs.image_format.as_deref(), Some("PGS"));
        assert_eq!(pgs.target_format.as_deref(), Some("sup"));
        assert!(!pgs.text_import_supported && pgs.raw_extract_supported);

        let vob = classify_subtitle_codec("S_VOBSUB", Some(4));
        assert_eq!(vob.image_format.as_deref(), Some("VobSub"));
        assert_eq!(vob.target_format.as_deref(), Some("idx+sub"));
        assert!(vob.raw_extract_supported && !vob.text_import_supported);

        let dvb = classify_subtitle_codec("S_DVBSUB", Some(5));
        assert_eq!(dvb.image_format.as_deref(), Some("DVBSub"));
        assert_eq!(dvb.target_format.as_deref(), Some("ts"));
        assert!(dvb.raw_extract_supported);

        let unk = classify_subtitle_codec("S_TEXT/WEIRD", Some(9));
        assert_eq!(unk.kind, "unknown");
        assert!(!unk.text_import_supported);
        assert!(unk.target_format.is_none());
    }

    #[test]
    fn ebml_ffprobe_matching_survives_skipped_usf_track() {
        let make_ebml_tr = |midx: u64, num: u64, cid: &str| MatroskaTrackEntry {
            track_number: num,
            track_uid: 100 + num,
            mkv_track_index: midx,
            track_type: 17,
            language: Some("eng".into()),
            name: None,
            codec_id: cid.into(),
            codec_private: vec![1, 2, 3],
            default_flag_ebml: true,
            forced_flag: false,
            hearing_impaired_flag: false,
            codec_delay: None,
        };
        // USF 被 FFmpeg 跳过，ffprobe 只有 subrip(index=3) 和 hdmv_pgs_subtitle(index=4)
        let ebml = EbmlParseResult {
            tracks: vec![
                make_ebml_tr(0, 1, "S_TEXT/USF"),
                make_ebml_tr(1, 2, "S_TEXT/UTF8"),
                make_ebml_tr(2, 3, "S_HDMV/PGS"),
            ],
            attachments: vec![],
            duration_sec: None,
            timestamp_scale: 1_000_000,
        };
        let ff_streams = vec![
            ProbeStream {
                index: 0, codec_type: "video".into(), codec_name: "h264".into(),
                codec_long_name: None, language: None, title: None, channels: 0, sample_rate: None,
                channel_layout: None, default_flag: Some(true), forced_flag: Some(false),
                hearing_impaired_flag: Some(false), width: Some(1920), height: Some(1080), fps: Some(24.0),
            },
            ProbeStream {
                index: 3, codec_type: "subtitle".into(), codec_name: "subrip".into(),
                codec_long_name: None, language: Some("eng".into()), title: None, channels: 0, sample_rate: None,
                channel_layout: None, default_flag: Some(true), forced_flag: Some(false),
                hearing_impaired_flag: Some(false), width: None, height: None, fps: None,
            },
            ProbeStream {
                index: 4, codec_type: "subtitle".into(), codec_name: "hdmv_pgs_subtitle".into(),
                codec_long_name: None, language: Some("eng".into()), title: None, channels: 0, sample_rate: None,
                channel_layout: None, default_flag: Some(false), forced_flag: Some(true),
                hearing_impaired_flag: Some(true), width: None, height: None, fps: None,
            },
        ];

        let infos = build_subtitle_infos(&ProjectData {
            format: "english-shadow".into(), schema_version: 1, project_id: "p1".into(), display_name: "t".into(),
            created_at: "".into(), updated_at: "".into(),
            source: crate::model::Source {
                video: crate::model::VideoInfo {
                    rel_path: "source/a.mkv".into(), file_name: None, size_bytes: None, container: None,
                    duration_sec: 10.0, width: 1920, height: 1080, fps: 24.0, video_codec: None,
                    audio_codec: None, audio_sample_rate: None, audio_channels: None,
                },
                audio: None,
            },
            subtitles: None, separation: Default::default(), clips: vec![], deleted_clips: vec![],
            tracks: vec![], ui: Default::default(), ai_state: Default::default(), subtitle_tracks: vec![],
            active_subtitle_track_id: None, secondary_subtitle_track_id: None,
        }, Some(&ebml), &ff_streams);

        assert_eq!(infos.len(), 3);
        assert_eq!(infos[0].stream_index, None); // USF 不偷 subrip
        assert!(!infos[0].text_import_supported);
        assert_eq!(infos[0].ffmpeg_codec_name, "unknown");

        assert_eq!(infos[1].stream_index, Some(3)); // S_TEXT/UTF8 -> subrip stream 3
        assert_eq!(infos[1].matroska_track_number, 2);
        assert_eq!(infos[1].mkv_track_index, 1);
        assert!(infos[1].text_import_supported);
        assert_eq!(infos[1].normalized_language.as_deref(), Some("en"));
        assert!(infos[1].default_flag); // ffprobe disposition.default=true 优先于 EBML

        assert_eq!(infos[2].stream_index, Some(4));
        assert_eq!(infos[2].subtitle_kind, "image");
        assert!(infos[2].native_supported);
        assert!(infos[2].forced_flag && infos[2].hearing_impaired_flag);
        assert!(!infos[2].default_flag); // ffprobe default=false 覆盖 EBML true
    }

    #[test]
    fn external_subtitle_stem_rules_strict_match_and_reject() {
        assert_eq!(match_external_stem("Movie", "Movie"), Some(None));
        assert_eq!(match_external_stem("Movie.en", "Movie").flatten().as_deref(), Some("en"));
        assert_eq!(match_external_stem("Movie.eng.forced", "Movie").flatten().as_deref(), Some("en"));
        assert_eq!(match_external_stem("Movie.zh-CN", "Movie").flatten().as_deref(), Some("zh-CN"));
        assert_eq!(match_external_stem("Movie_chs", "Movie").flatten().as_deref(), Some("zh"));
        assert_eq!(match_external_stem("Movie.sdh.hi", "Movie"), Some(None));

        for bad in [
            "Movie2", "Movie2.en", "Other", "Movie花絮", "Movie_trailer", "Movie.remux",
            "Movie.a.b.c.d", "Movie..en",
        ] {
            assert!(match_external_stem(bad, "Movie").is_none(), "should reject {}", bad);
        }
    }

    #[test]
    fn encoding_guess_and_external_discovery_tempdir() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let tmp = std::env::temp_dir().join(format!("es_ext_test_{}_{}", std::process::id(), nanos));
        fs::create_dir_all(&tmp).unwrap();

        let utf8bom = tmp.join("Movie.en.srt");
        fs::write(&utf8bom, b"\xEF\xBB\xBFhello").unwrap();
        let latin = tmp.join("Movie.forced.srt");
        fs::write(&latin, [0xB3, 0xA4, 0xBA, 0xC3]).unwrap();
        fs::write(tmp.join("Movie.remux.srt"), b"bad").unwrap();
        fs::write(tmp.join("Movie.sub"), b"sub").unwrap();
        fs::write(tmp.join("Movie.idx"), b"idx").unwrap();
        fs::write(tmp.join("Movie2.en.srt"), b"bad").unwrap();

        assert_eq!(guess_encoding(&utf8bom), "utf-8-bom");
        assert_eq!(guess_encoding(&latin), "gbk/unknown（导入时自动检测）");

        let proj = ProjectData {
            format: "english-shadow".into(), schema_version: 1, project_id: "p".into(), display_name: "t".into(),
            created_at: "".into(), updated_at: "".into(),
            source: crate::model::Source {
                video: crate::model::VideoInfo {
                    rel_path: "source/Movie.mkv".into(), file_name: Some("Movie.mkv".into()), size_bytes: None, container: None,
                    duration_sec: 10.0, width: 640, height: 360, fps: 24.0, video_codec: None,
                    audio_codec: None, audio_sample_rate: None, audio_channels: None,
                }, audio: None,
            },
            subtitles: None, separation: Default::default(), clips: vec![], deleted_clips: vec![],
            tracks: vec![], ui: Default::default(), ai_state: Default::default(), subtitle_tracks: vec![],
            active_subtitle_track_id: None, secondary_subtitle_track_id: None,
        };
        let cands = discover_external_subtitles(&tmp, "Movie", &HashSet::new(), &proj);
        assert_eq!(cands.len(), 2);
        assert_eq!(cands.iter().filter(|c| c.language.as_deref() == Some("en")).count(), 1);
        fs::remove_dir_all(&tmp).ok();
    }

    #[test]
    fn vobsub_pes_envelope_and_timestamps_and_palette() {
        let payload: Vec<u8> = (0..200u32).map(|i| (i % 251) as u8).collect();
        let mut out = Vec::new();
        let written = write_vobsub_pes_for_payload(&mut out, &payload).unwrap();
        assert_eq!(written as usize, out.len());
        assert_eq!(&out[0..4], &[0x00, 0x00, 0x01, 0xBD]);
        let pes_len = u16::from_be_bytes([out[4], out[5]]) as usize;
        assert_eq!(pes_len, 4 + payload.len());
        assert_eq!(&out[6..10], &[0x80, 0x00, 0x00, 0x20]);
        assert_eq!(&out[10..], &payload[..]);

        // 大 payload 分段
        let big = vec![0x55u8; 70000];
        let mut big_out = Vec::new();
        write_vobsub_pes_for_payload(&mut big_out, &big).unwrap();
        assert_eq!(&big_out[0..4], &[0x00, 0x00, 0x01, 0xBD]);
        let first_pes_total = (u16::from_be_bytes([big_out[4], big_out[5]]) as usize) + 6;
        assert_eq!(&big_out[first_pes_total..first_pes_total + 4], &[0x00, 0x00, 0x01, 0xBD]);

        assert_eq!(format_vobsub_timestamp(0), "00:00:00:000");
        assert_eq!(format_vobsub_timestamp(3_723_456), "01:02:03:456");
        assert_eq!(format!("{:010x}", 0x1ABu64), "00000001ab");

        let line_private = b"size: 720, 480\npalette: 000000,111111,222222\n";
        let (p1, fb1) = extract_vobsub_palette(line_private);
        assert_eq!(p1, "000000,111111,222222");
        assert!(!fb1);

        let bin64 = vec![0x40u8; 64];
        let (p2, fb2) = extract_vobsub_palette(&bin64);
        assert_eq!(p2.split(',').count(), 16);
        assert!(!fb2);

        let (_, fb3) = extract_vobsub_palette(&[]);
        assert!(fb3);
    }

    #[test]
    fn serde_camel_case_contract_for_frontend() {
        let meta = MkvTrackMeta {
            container_format: "matroska".into(),
            matroska_track_number: 3,
            mkv_track_index: 2,
            track_uid: Some("1003".into()),
            ff_stream_index: 2,
            codec_id: "S_TEXT/UTF8".into(),
            ffmpeg_codec_name: Some("subrip".into()),
            original_track_name: None,
            language_tag: Some("eng".into()),
            default_flag: true,
            forced_flag: false,
            hearing_impaired_flag: false,
        };
        let v = serde_json::to_value(&meta).unwrap();
        assert_eq!(v["matroskaTrackNumber"], 3);
        assert_eq!(v["mkvTrackIndex"], 2);
        assert_eq!(v["ffStreamIndex"], 2);
        assert!(v.get("originalTrackName").is_none()); // skip none

        let opts: MkvImportOptions = serde_json::from_str("{}").unwrap();
        assert!(opts.stream_indices.is_empty());
        assert_eq!(opts.auto_activate, None);
        assert_eq!(opts.allow_duplicates, None);
    }
}
