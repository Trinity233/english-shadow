//! MP4 多编码兼容性与代理播放后端。
//!
//! 核心边界：
//! - 代理文件仅用于前端 `<video>` 画面/默认混合声播放，存放在应用缓存 `paths.cache_dir/playback_proxy/<projectId>/`（项目改名/移入回收站不搬运代理大文件，asset scope 启动时已授权）；
//! - 绝不修改、覆盖或替代 `project.source.video.rel_path` 指向的原始视频；
//! - 人声分离、字幕识别、波形、录音对齐与视频导出仍由各自模块读取原始素材；
//! - 兼容代理接入统一 `TaskManager`（kind = `media_proxy`），支持进度、ETA、非阻塞取消与原子提交；
//! - 全局同一时刻最多运行 1 个代理转码子进程（排队任务可取消）。

use std::collections::{HashMap, VecDeque};
use std::fs;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Component, Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Manager, State};

use crate::model::ProjectData;
use crate::{logging, media, store, tasks, AppState, CmdResult};

pub const PROXY_TASK_KIND: &str = "media_proxy";
const PROXY_REL_PREFIX: &str = "playback_proxy";
const PROBE_CACHE_REL: &str = "cache/media_probe_cache.json";
const NATIVE_RECORD_REL: &str = "cache/playback_native_record.json";
const PROXY_DURATION_REL_TOL: f64 = 0.002;
const PROXY_DURATION_ABS_TOL_SEC: f64 = 0.2;

fn proxy_serial_gate() -> &'static Mutex<()> {
    static GATE: OnceLock<Mutex<()>> = OnceLock::new();
    GATE.get_or_init(|| Mutex::new(()))
}

// ---------------------------------------------------------------------------
// 数据结构
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct MediaStreamSummary {
    pub index: i64,
    pub codec_type: String,
    pub codec_name: String,
    pub codec_long_name: Option<String>,
    pub codec_tag: Option<String>,
    pub codec_tag_string: Option<String>,
    pub profile: Option<String>,
    pub level: Option<i64>,
    pub pix_fmt: Option<String>,
    pub bits_per_raw_sample: Option<String>,
    pub bit_depth: Option<u32>,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub r_frame_rate: Option<String>,
    pub avg_frame_rate: Option<String>,
    pub time_base: Option<String>,
    pub start_time: Option<f64>,
    pub duration: Option<f64>,
    pub bit_rate: Option<String>,
    pub sample_rate: Option<u32>,
    pub channels: Option<u32>,
    pub channel_layout: Option<String>,
    pub language: Option<String>,
    pub title: Option<String>,
    pub disposition_default: bool,
    pub attached_pic: bool,
    pub rotation: Option<f64>,
    pub color_range: Option<String>,
    pub color_space: Option<String>,
    pub color_transfer: Option<String>,
    pub color_primaries: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Mp4BoxInfo {
    pub box_type: String,
    pub offset: u64,
    pub size: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MediaProbeData {
    pub source_rel_path: String,
    pub source_abs_path: String,
    pub source_size_bytes: u64,
    pub source_modified_epoch_ms: i64,
    pub source_quick_hash: String,
    pub format_name: String,
    pub duration_sec: f64,
    pub size_bytes: u64,
    pub bit_rate: Option<f64>,
    pub start_time: Option<f64>,
    pub nb_streams: u32,
    pub nb_audio_streams: u32,
    pub video: Option<MediaStreamSummary>,
    pub all_video_streams: Vec<MediaStreamSummary>,
    pub audio_streams: Vec<MediaStreamSummary>,
    pub rotation_deg: f64,
    pub variable_frame_rate: bool,
    pub moov_at_end: bool,
    pub top_level_boxes: Vec<Mp4BoxInfo>,
    pub raw_format: Value,
    pub raw_streams: Value,
    pub probed_at: String,
    pub probe_elapsed_ms: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct ProbeDiskCache {
    version: u32,
    source_size_bytes: u64,
    source_modified_epoch_ms: i64,
    source_quick_hash: String,
    probe: MediaProbeData,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FfmpegCapabilities {
    pub ffmpeg_path: String,
    pub ffprobe_path: String,
    pub version: String,
    pub build_configuration: String,
    pub has_libx264: bool,
    pub has_aac: bool,
    pub has_tonemap: bool,
    pub has_zscale: bool,
    pub hwaccels: Vec<String>,
    pub hw_encoder_candidates: Vec<String>,
    pub hw_encoder_available: Vec<String>,
    pub hw_probe_notes: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ProxyManifest {
    pub version: u32,
    pub project_id: String,
    pub source_rel_path: String,
    pub source_abs_path: String,
    pub source_size_bytes: u64,
    pub source_modified_epoch_ms: i64,
    pub source_quick_hash: String,
    pub audio_stream_index: i64,
    pub default_audio_stream_index: Option<i64>,
    pub proxy_rel_path: String,
    pub proxy_file_name: String,
    pub proxy_mode: String,
    pub video_encoder: String,
    pub video_codec: String,
    pub pixel_format: String,
    pub width: u32,
    pub height: u32,
    pub audio_codec: Option<String>,
    pub audio_sample_rate: Option<u32>,
    pub audio_channels: Option<u32>,
    pub source_duration_sec: f64,
    pub proxy_duration_sec: f64,
    pub source_video_start_time_sec: Option<f64>,
    pub proxy_video_start_time_sec: Option<f64>,
    pub suggested_offset_sec: f64,
    pub proxy_bytes: u64,
    pub proxy_modified_epoch_ms: i64,
    pub elapsed_ms: u64,
    pub ffmpeg_version: String,
    pub hardware_acceleration_used: bool,
    pub fallback_applied: bool,
    pub validation: String,
    pub created_at: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProxyCacheStatus {
    pub exists: bool,
    pub valid: bool,
    pub reason: String,
    pub proxy_abs_path: Option<String>,
    pub manifest: Option<ProxyManifest>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AudioSelection {
    pub stream_index: Option<i64>,
    pub audio_ordinal: Option<i64>,
    pub default_stream_index: Option<i64>,
    pub is_user_selected_non_default: bool,
    pub reason: String,
    pub codec: Option<String>,
    pub profile: Option<String>,
    pub channels: Option<u32>,
    pub sample_rate: Option<u32>,
    pub language: Option<String>,
    pub title: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AudioCompatibilityPolicy {
    pub needs_proxy: bool,
    pub reason: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct NativePlaybackRecord {
    pub source_quick_hash: String,
    pub source_size_bytes: u64,
    pub webview_version: String,
    pub supported: bool,
    pub outcome: String,
    pub summary: Value,
    pub updated_at: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct MediaInspection {
    pub project_id: String,
    pub source_rel_path: String,
    pub source_abs_path: String,
    pub source_exists: bool,
    pub source_size_bytes: u64,
    pub source_modified_epoch_ms: i64,
    pub source_quick_hash: String,
    pub probe: Option<MediaProbeData>,
    pub probe_error: Option<String>,
    pub probe_from_cache: bool,
    pub probe_elapsed_ms: u64,
    pub selected_audio: AudioSelection,
    pub audio_policy: AudioCompatibilityPolicy,
    pub mime_codec_hint: String,
    pub native_video_hint: String,
    pub native_video_hint_reasons: Vec<String>,
    pub timestamp_needs_normalization: bool,
    pub timestamp_note: String,
    pub proxy_cache: ProxyCacheStatus,
    pub recorded_native: Option<NativePlaybackRecord>,
    pub ffmpeg: FfmpegCapabilities,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct StartProxyOptions {
    #[serde(default)]
    pub audio_stream_index: Option<i64>,
    #[serde(default)]
    pub force: Option<bool>,
    /// `"auto"`（后端按音频策略判定，默认音频兼容用轻量封装）、`"full"`（视频+audio 完整重编码）、
    /// `"audio_remux"`（视频码流 copy，仅音频转 AAC-LC）。
    #[serde(default)]
    pub proxy_mode: Option<String>,
    #[serde(default)]
    pub prefer_hardware: Option<bool>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StartProxyResponse {
    pub task_id: String,
    pub already_running: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PlaybackProxyResult {
    pub abs_path: String,
    pub rel_path: String,
    pub proxy_file_name: String,
    pub project_duration_sec: f64,
    pub proxy_duration_sec: f64,
    pub suggested_offset_sec: f64,
    pub proxy_mode: String,
    pub video_encoder: String,
    pub video_codec: String,
    pub pixel_format: String,
    pub elapsed_ms: u64,
    pub cache_hit: bool,
    pub manifest: ProxyManifest,
}

// ---------------------------------------------------------------------------
// 基础工具函数（纯逻辑可单测）
// ---------------------------------------------------------------------------

fn new_command_no_window(exe: &Path) -> Command {
    let mut cmd = Command::new(exe);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd
}

fn epoch_ms(t: SystemTime) -> i64 {
    t.duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn file_mtime_ms(meta: &fs::Metadata) -> i64 {
    meta.modified().map(epoch_ms).unwrap_or(0)
}

fn json_str(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(|x| x.as_str()).map(|s| s.to_string())
}

fn json_f64(v: &Value, key: &str) -> Option<f64> {
    v.get(key)
        .and_then(|x| x.as_str().and_then(|s| s.parse::<f64>().ok()).or_else(|| x.as_f64()))
        .filter(|n| n.is_finite())
}

fn json_i64(v: &Value, key: &str) -> Option<i64> {
    v.get(key).and_then(|x| x.as_i64())
}

fn parse_rate_str(raw: Option<&str>) -> Option<f64> {
    let raw = raw?;
    if let Some((n, d)) = raw.split_once('/') {
        let n: f64 = n.parse().ok()?;
        let d: f64 = d.parse().ok()?;
        if d.abs() < 1e-12 {
            return None;
        }
        Some(n / d)
    } else {
        raw.parse::<f64>().ok().filter(|n| n.is_finite())
    }
}

fn bit_depth_of(stream: &Value, pix_fmt: Option<&str>) -> Option<u32> {
    if let Some(s) = stream.get("bits_per_raw_sample").and_then(|v| v.as_str()) {
        if let Ok(n) = s.parse::<u32>() {
            if n > 0 {
                return Some(n);
            }
        }
    }
    let pf = pix_fmt?;
    // yuv420p10le / p010le / yuv422p12le / yuv444p16le 等
    for (needle, depth) in [
        ("p16", 16u32),
        ("p14", 14),
        ("p12", 12),
        ("p10", 10),
        ("p9", 9),
        ("10le", 10),
        ("10be", 10),
        ("12le", 12),
        ("16le", 16),
    ] {
        if pf.contains(needle) {
            return Some(depth);
        }
    }
    if pf.starts_with("yuv") || pf.starts_with("yuva") {
        return Some(8);
    }
    None
}

fn summarize_stream(v: &Value) -> MediaStreamSummary {
    let pix_fmt = json_str(v, "pix_fmt");
    let tags = v.get("tags").cloned().unwrap_or(Value::Null);
    let disposition = v.get("disposition").cloned().unwrap_or(Value::Null);
    let mut rotation = v
        .get("tags")
        .and_then(|t| t.get("rotate"))
        .and_then(|r| r.as_str())
        .and_then(|s| s.parse::<f64>().ok());
    if rotation.is_none() {
        if let Some(arr) = v.get("side_data_list").and_then(|x| x.as_array()) {
            for sd in arr {
                if let Some(r) = sd.get("rotation").and_then(|x| x.as_f64()) {
                    rotation = Some(r);
                    break;
                }
            }
        }
    }
    MediaStreamSummary {
        index: json_i64(v, "index").unwrap_or(0),
        codec_type: json_str(v, "codec_type").unwrap_or_default(),
        codec_name: json_str(v, "codec_name").unwrap_or_else(|| "unknown".to_string()),
        codec_long_name: json_str(v, "codec_long_name"),
        codec_tag: json_str(v, "codec_tag"),
        codec_tag_string: json_str(v, "codec_tag_string"),
        profile: json_str(v, "profile"),
        level: json_i64(v, "level"),
        bit_depth: bit_depth_of(v, pix_fmt.as_deref()),
        pix_fmt,
        bits_per_raw_sample: json_str(v, "bits_per_raw_sample"),
        width: v.get("width").and_then(|x| x.as_u64()).map(|x| x as u32),
        height: v.get("height").and_then(|x| x.as_u64()).map(|x| x as u32),
        r_frame_rate: json_str(v, "r_frame_rate"),
        avg_frame_rate: json_str(v, "avg_frame_rate"),
        time_base: json_str(v, "time_base"),
        start_time: json_f64(v, "start_time"),
        duration: json_f64(v, "duration"),
        bit_rate: json_str(v, "bit_rate"),
        sample_rate: json_str(v, "sample_rate").and_then(|s| s.parse::<u32>().ok()),
        channels: v.get("channels").and_then(|x| x.as_u64()).map(|x| x as u32),
        channel_layout: json_str(v, "channel_layout"),
        language: tags.get("language").and_then(|x| x.as_str()).map(|s| s.to_string()),
        title: tags.get("title").and_then(|x| x.as_str()).map(|s| s.to_string()),
        disposition_default: disposition.get("default").and_then(|x| x.as_i64()).unwrap_or(0) == 1,
        attached_pic: disposition.get("attached_pic").and_then(|x| x.as_i64()).unwrap_or(0) == 1,
        rotation,
        color_range: json_str(v, "color_range"),
        color_space: json_str(v, "color_space"),
        color_transfer: json_str(v, "color_transfer"),
        color_primaries: json_str(v, "color_primaries"),
    }
}

/// 读取 MP4 顶层 box 头（支持 32 位 size、size=1 的 64 位 largesize、size=0 到 EOF），不读取 mdat 负载。
pub fn scan_mp4_top_level_boxes(path: &Path) -> Result<Vec<Mp4BoxInfo>, String> {
    let mut f = fs::File::open(path).map_err(|e| format!("读取 MP4 结构失败：{}", e))?;
    let file_len = f.metadata().map_err(|e| e.to_string())?.len();
    let mut offset = 0u64;
    let mut out = Vec::new();
    while offset + 8 <= file_len && out.len() < 128 {
        f.seek(SeekFrom::Start(offset)).map_err(|e| e.to_string())?;
        let mut hdr = [0u8; 16];
        f.read_exact(&mut hdr[..8]).map_err(|e| e.to_string())?;
        let mut size = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]) as u64;
        let typ = String::from_utf8_lossy(&hdr[4..8]).to_string();
        let header_len = if size == 1 {
            f.read_exact(&mut hdr[8..16]).map_err(|e| e.to_string())?;
            size = u64::from_be_bytes(hdr[8..16].try_into().unwrap());
            16u64
        } else if size == 0 {
            file_len.saturating_sub(offset)
        } else {
            8u64
        };
        if size < header_len {
            break; // 损坏 box 头，停止扫描防死循环
        }
        out.push(Mp4BoxInfo {
            box_type: typ,
            offset,
            size,
        });
        if header_len == 8 && out.last().map(|b| b.size == file_len - b.offset).unwrap_or(false) {
            break;
        }
        offset = offset.saturating_add(size);
        if out.last().map(|b| b.size == file_len - (offset - b.size)).unwrap_or(false) {
            // size == 0 延伸到 EOF 的 box 已覆盖剩余字节
            break;
        }
    }
    Ok(out)
}

pub fn is_moov_at_end(boxes: &[Mp4BoxInfo]) -> bool {
    let moov = boxes.iter().find(|b| b.box_type == "moov");
    let mdat = boxes.iter().find(|b| b.box_type == "mdat");
    match (moov, mdat) {
        (Some(m), Some(d)) => m.offset > d.offset,
        _ => false,
    }
}

fn quick_hash_chunk(buf: &[u8], state: &mut u64) {
    for b in buf {
        *state ^= *b as u64;
        *state = state.wrapping_mul(0x100000001b3);
    }
}

/// 快速内容指纹：文件总字节数 + 头/中/尾各 1MiB 的 FNV-1a 64 位采样哈希。
/// 用于在几十毫秒内识别外部改写（避免对数 GB 视频每次全量 SHA-256），不是密码学哈希。
pub fn source_quick_fingerprint(path: &Path) -> Result<(u64, String), String> {
    let mut f = fs::File::open(path).map_err(|e| format!("无法打开源视频：{}", e))?;
    let len = f.metadata().map_err(|e| e.to_string())?.len();
    let mut h: u64 = 0xcbf29ce484222325;
    quick_hash_chunk(&len.to_le_bytes(), &mut h);
    let chunk = (1024 * 1024) as usize;
    let mut buf = vec![0u8; chunk];
    if len <= (chunk as u64) * 2 {
        let mut all = Vec::with_capacity(len as usize);
        f.read_to_end(&mut all).map_err(|e| e.to_string())?;
        quick_hash_chunk(&all, &mut h);
    } else {
        let mid = (len / 2).saturating_sub((chunk as u64) / 2);
        let end = len.saturating_sub(chunk as u64);
        for pos in [0u64, mid, end] {
            f.seek(SeekFrom::Start(pos)).map_err(|e| e.to_string())?;
            let mut left = chunk.min((len - pos) as usize);
            let mut read_total = 0usize;
            while read_total < left {
                let r = f.read(&mut buf[read_total..left]).map_err(|e| e.to_string())?;
                if r == 0 {
                    break;
                }
                read_total += r;
            }
            left = read_total;
            quick_hash_chunk(&buf[..left], &mut h);
        }
    }
    Ok((len, format!("{:016x}", h)))
}

fn is_safe_proxy_rel_path(rel: &str) -> bool {
    if !rel.starts_with("playback_proxy/") || rel.contains('\\') {
        return false;
    }
    let p = Path::new(rel);
    p.components()
        .all(|c| matches!(c, Component::Normal(_)))
        && rel.ends_with(".mp4")
        && rel.rsplit('/').next().map(|n| n.starts_with("proxy_")).unwrap_or(false)
        && !rel.contains("..")
}

fn is_safe_project_id_for_cache(project_id: &str) -> bool {
    !project_id.is_empty()
        && project_id.len() <= 64
        && project_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn safe_project_join(dir: &Path, rel: &str) -> Result<PathBuf, String> {
    let p = Path::new(rel);
    if p.is_absolute() || !p.components().all(|c| matches!(c, Component::Normal(_))) {
        return Err(format!("非法项目相对路径：{}", rel));
    }
    Ok(dir.join(p))
}

fn fmt_vcodec_rfc6381(v: &MediaStreamSummary) -> Option<String> {
    let c = v.codec_name.to_ascii_lowercase();
    if c == "h264" {
        let profile_hex = match v.profile.as_deref().unwrap_or("") {
            p if p.contains("Baseline") => "42E0",
            p if p.contains("Main") => "4D40",
            _ => "6400", // High 及 High 10 等提示用，仅作 canPlayType 初步参考
        };
        let lvl = v.level.unwrap_or(31).clamp(10, 62) as u32;
        return Some(format!("avc1.{}{:02X}", profile_hex, lvl));
    }
    if c == "hevc" {
        let prefix = if v.codec_tag_string.as_deref() == Some("hvc1") { "hvc1" } else { "hev1" };
        let plg = if v.bit_depth.unwrap_or(8) >= 10 { "2.4" } else { "1.6" };
        let lvl = v.level.unwrap_or(93).clamp(30, 180) as u32;
        return Some(format!("{}.{}.L{}.B0", prefix, plg, lvl * 30));
    }
    if c == "av1" || c == "libaom-av1" {
        let depth = v.bit_depth.unwrap_or(8).max(8);
        return Some(format!("av01.0.08M.{:02}", depth));
    }
    if c == "vp9" {
        return Some("vp09.00.10.08".to_string());
    }
    if c == "mpeg4" {
        return Some("mp4v.20.3".to_string());
    }
    None
}

fn build_mime_codec_hint(v: Option<&MediaStreamSummary>, a: Option<&MediaStreamSummary>) -> String {
    let mut codecs: Vec<String> = Vec::new();
    if let Some(v) = v.and_then(fmt_vcodec_rfc6381) {
        codecs.push(v);
    }
    if let Some(a) = a {
        let ac = match a.codec_name.to_ascii_lowercase().as_str() {
            "aac" => {
                if a.profile.as_deref().unwrap_or("").contains("HE") {
                    Some("mp4a.40.5".to_string())
                } else {
                    Some("mp4a.40.2".to_string())
                }
            }
            "mp3" => Some("mp4a.6B".to_string()),
            "ac3" => Some("ac-3".to_string()),
            "eac3" => Some("ec-3".to_string()),
            "opus" => Some("opus".to_string()),
            "flac" => Some("flac".to_string()),
            _ => None,
        };
        if let Some(x) = ac {
            codecs.push(x);
        }
    }
    if codecs.is_empty() {
        "video/mp4".to_string()
    } else {
        format!("video/mp4; codecs=\"{}\"", codecs.join(", "))
    }
}

fn native_video_hint_for(v: &MediaStreamSummary) -> (String, Vec<String>) {
    let codec = v.codec_name.to_ascii_lowercase();
    let pf = v.pix_fmt.as_deref().unwrap_or("").to_string();
    let depth = v.bit_depth.unwrap_or(8);
    let mut reasons = Vec::new();
    if codec == "h264" {
        if (pf == "yuv420p" || pf == "yuvj420p") && depth <= 8 {
            reasons.push("H.264 8-bit yuv420p 属于 WebView2 在 Windows 上的标准原生支持范围，仍须通过实际加载与帧推进验证".to_string());
            return ("likely_native".to_string(), reasons);
        }
        reasons.push(format!(
            "H.264 使用像素格式 {} / {} bit（非 8-bit yuv420p，如 High10 / 4:2:2 / 4:4:4），Chromium/WebView2 通常无法解码",
            pf, depth
        ));
        return ("unlikely_native".to_string(), reasons);
    }
    if codec == "hevc" {
        reasons.push(format!(
            "HEVC（tag={}，pix_fmt={}，profile={}）在 WebView2 中依赖系统 HEVC 解码扩展/硬件与 codec_tag（hev1/hvc1）兼容性，必须实测",
            v.codec_tag_string.as_deref().unwrap_or("-"),
            pf,
            v.profile.as_deref().unwrap_or("-")
        ));
        if depth >= 10 {
            reasons.push("Main10 / 10-bit HEVC 解码链支持更窄，若原生失败将自动转 8-bit yuv420p".to_string());
        }
        return ("conditional_native".to_string(), reasons);
    }
    if codec == "av1" || codec == "libaom-av1" {
        reasons.push("AV1 在 MP4（av01）中的支持取决于 WebView2 版本内置解码器/系统 AV1 扩展及 8/10-bit 能力，须实测".to_string());
        return ("conditional_native".to_string(), reasons);
    }
    if codec == "mpeg4" {
        reasons.push("MPEG-4 Part 2（mp4v）在 Chromium/WebView2 MP4 管线支持有限，常触发 error.code=4 或需代理".to_string());
        return ("uncertain_native".to_string(), reasons);
    }
    if codec == "vp9" {
        reasons.push("VP9 在 WebM 中常受支持，但 MP4 内 vp09 标签在 Chromium MP4 demuxer 中支持不一致，必须实测".to_string());
        return ("uncertain_native".to_string(), reasons);
    }
    reasons.push(format!("非标准 MP4 视频编码 {}，预计需要兼容代理", codec));
    ("unlikely_native".to_string(), reasons)
}

/// 判断音频编码是否会在「视频画面能播」的同时在 WebView2 中出现无声/解码失败。
/// 命中策略时即使原生视频画面探测通过，也走 `-c:v copy + AAC-LC` 轻量音频代理（不重编码视频）。
pub fn audio_codec_webview_policy(codec: &str, profile: Option<&str>) -> AudioCompatibilityPolicy {
    let c = codec.to_ascii_lowercase();
    let prof = profile.unwrap_or("");
    match c.as_str() {
        "aac" if prof.contains("HE-AAC") || prof.contains("HE AAC") => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: format!("当前为 {}，部分 WebView2/系统 AAC 解码器只稳定支持 AAC-LC；代理转码为 AAC-LC 保证可听", prof),
        },
        "ac3" | "eac3" => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: format!("{} 音频在 MP4 中常出现「视频能播但音轨无声/解码报错」（依赖系统 Dolby 解码组件）；代理输出 AAC-LC 音频且视频码流无损 copy", c.to_uppercase()),
        },
        "opus" => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: "MP4 容器内 Opus 音轨在 Chromium MP4 demuxer 支持不一致，代理转 AAC-LC 保证音轨可靠输出".to_string(),
        },
        "flac" => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: "MP4 容器内 FLAC 音轨（fLaC tag）在 HTML5 MP4 加载中兼容性差，代理转 AAC-LC".to_string(),
        },
        "truehd" | "mlp" | "dts" | "dts_hd" | "alac" => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: format!("{} 音频不受 WebView2 HTML5 MP4 普遍支持，代理转 AAC-LC 立体声/原声道", c.to_uppercase()),
        },
        c if c.starts_with("pcm_") || c.starts_with("adpcm") => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: format!("{}（PCM/ADPCM 波形编码）在 MP4 内标签与 WebView2 解码支持受限，代理转 AAC-LC", codec),
        },
        "mp3" => AudioCompatibilityPolicy {
            needs_proxy: false,
            reason: "MP3 音轨先交给原生播放器实际加载验证；若容器整体解码失败自动进入 H.264/AAC 代理".to_string(),
        },
        "aac" => AudioCompatibilityPolicy {
            needs_proxy: false,
            reason: "AAC-LC 音轨属于 WebView2 标准支持音频编码，原生播放并实测验证".to_string(),
        },
        _ => AudioCompatibilityPolicy {
            needs_proxy: true,
            reason: format!("音轨编码 {} 不属于 WebView2 稳定原生支持白名单，代理统一转 AAC-LC 避免无声", codec),
        },
    }
}

fn select_audio_stream(probe: &MediaProbeData, preferred_index: Option<i64>) -> AudioSelection {
    let audios = &probe.audio_streams;
    let default_idx = audios
        .iter()
        .find(|s| s.disposition_default)
        .or_else(|| audios.first())
        .map(|s| s.index);
    if let Some(pref) = preferred_index {
        if let Some(s) = audios.iter().find(|s| s.index == pref) {
            let ordinal = audios.iter().position(|x| x.index == s.index).unwrap_or(0) as i64;
            return AudioSelection {
                stream_index: Some(s.index),
                audio_ordinal: Some(ordinal),
                default_stream_index: default_idx,
                is_user_selected_non_default: Some(s.index) != default_idx,
                reason: if Some(s.index) != default_idx {
                    format!("用户手动选择的音轨（stream index={}，区别于容器默认音轨）", s.index)
                } else {
                    "用户选择的容器默认音轨".to_string()
                },
                codec: Some(s.codec_name.clone()),
                profile: s.profile.clone(),
                channels: s.channels,
                sample_rate: s.sample_rate,
                language: s.language.clone(),
                title: s.title.clone(),
            };
        }
    }
    let chosen = audios.iter().find(|s| Some(s.index) == default_idx);
    if let Some(s) = chosen {
        let ordinal = audios.iter().position(|x| x.index == s.index).unwrap_or(0) as i64;
        AudioSelection {
            stream_index: Some(s.index),
            audio_ordinal: Some(ordinal),
            default_stream_index: default_idx,
            is_user_selected_non_default: false,
            reason: if s.disposition_default {
                format!("容器 disposition.default=1 默认音轨（stream index={}）", s.index)
            } else {
                format!("容器未标记默认音轨，回退第一条音轨（stream index={}）", s.index)
            },
            codec: Some(s.codec_name.clone()),
            profile: s.profile.clone(),
            channels: s.channels,
            sample_rate: s.sample_rate,
            language: s.language.clone(),
            title: s.title.clone(),
        }
    } else {
        AudioSelection {
            stream_index: None,
            audio_ordinal: None,
            default_stream_index: None,
            is_user_selected_non_default: false,
            reason: "原始 MP4 不包含音频流（无音频播放，仅代理视频画面）".to_string(),
            codec: None,
            profile: None,
            channels: None,
            sample_rate: None,
            language: None,
            title: None,
        }
    }
}

// ---------------------------------------------------------------------------
// 有超时的子进程执行（并发读取 stdout/stderr 防止管道缓冲死锁）
// ---------------------------------------------------------------------------

struct BoundedOutput {
    code: Option<i32>,
    success: bool,
    stdout: Vec<u8>,
    stderr: Vec<u8>,
    timed_out: bool,
}

fn run_command_bounded(mut cmd: Command, timeout: Duration) -> Result<BoundedOutput, String> {
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("启动子进程失败：{}", e))?;
    let mut out_pipe = child.stdout.take();
    let mut err_pipe = child.stderr.take();
    let out_thread = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(mut p) = out_pipe.take() {
            let _ = p.read_to_end(&mut buf);
        }
        buf
    });
    let err_thread = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(mut p) = err_pipe.take() {
            let _ = p.read_to_end(&mut buf);
        }
        buf
    });

    let start = Instant::now();
    let mut timed_out = false;
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break Some(st),
            Ok(None) => {
                if start.elapsed() >= timeout {
                    timed_out = true;
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                thread::sleep(Duration::from_millis(25));
            }
            Err(e) => {
                logging::warn(&format!("子进程状态查询失败：{}", e));
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
        }
    };
    let stdout = out_thread.join().unwrap_or_default();
    let stderr = err_thread.join().unwrap_or_default();
    Ok(BoundedOutput {
        code: status.as_ref().and_then(|s| s.code()),
        success: !timed_out && status.map(|s| s.success()).unwrap_or(false),
        stdout,
        stderr,
        timed_out,
    })
}

fn run_ffprobe_json(path: &Path, timeout: Duration, show_entries: Option<&str>) -> Result<Value, String> {
    let exe = media::resolve_tool("ffprobe")
        .ok_or_else(|| "未找到随应用分发的 ffprobe.exe".to_string())?;
    let mut cmd = new_command_no_window(&exe);
    cmd.current_dir(exe.parent().unwrap_or(Path::new(".")));
    cmd.args(["-v", "error"]);
    if let Some(se) = show_entries {
        cmd.args(["-show_entries", se]);
    } else {
        cmd.args(["-show_format", "-show_streams", "-analyzeduration", "10000000", "-probesize", "20000000"]);
    }
    cmd.args(["-print_format", "json"]);
    cmd.arg(path);
    let out = run_command_bounded(cmd, timeout)?;
    if out.timed_out {
        return Err(format!(
            "ffprobe 探测超时（{}s）：{}",
            timeout.as_secs_f64(),
            path.display()
        ));
    }
    if !out.success {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(format!(
            "ffprobe 无法解析该文件（退出码 {:?}）：{}",
            out.code,
            if err.is_empty() {
                String::from_utf8_lossy(&out.stdout).chars().take(240).collect::<String>()
            } else {
                err.chars().take(600).collect::<String>()
            }
        ));
    }
    serde_json::from_slice::<Value>(&out.stdout)
        .map_err(|e| format!("ffprobe JSON 解析失败：{}（输出前 200 字节：{:?}）", e, &out.stdout[..out.stdout.len().min(200)]))
}

// ---------------------------------------------------------------------------
// FFprobe 提取与磁盘元数据缓存
// ---------------------------------------------------------------------------

pub fn get_or_probe_media(
    project_dir: &Path,
    source_rel_path: &str,
    source_abs: &Path,
    force: bool,
) -> Result<(MediaProbeData, bool, u64), String> {
    let start = Instant::now();
    let meta = fs::metadata(source_abs).map_err(|e| format!("无法访问原始视频：{}", e))?;
    let size = meta.len();
    let mtime = file_mtime_ms(&meta);
    let (hash_size, quick_hash) = source_quick_fingerprint(source_abs)?;
    if hash_size != size {
        return Err("源视频在读取指纹期间大小发生变化".to_string());
    }

    let cache_file = project_dir.join(PROBE_CACHE_REL);
    if !force {
        if let Some(cache) = store::read_json::<ProbeDiskCache>(&cache_file) {
            let mtime_match = cache.source_modified_epoch_ms == mtime;
            let hash_match = cache.source_quick_hash == quick_hash;
            if cache.source_size_bytes == size
                && (mtime_match || hash_match)
                && cache.probe.video.is_some()
            {
                let mut p = cache.probe.clone();
                p.source_abs_path = source_abs.to_string_lossy().to_string();
                p.source_rel_path = source_rel_path.to_string();
                p.source_modified_epoch_ms = mtime;
                return Ok((p, true, start.elapsed().as_millis() as u64));
            }
        }
    }

    let json = run_ffprobe_json(source_abs, Duration::from_secs(25), None)?;
    let raw_format = json.get("format").cloned().unwrap_or(Value::Null);
    let raw_streams = json.get("streams").cloned().unwrap_or(Value::Array(Vec::new()));
    let streams = raw_streams.as_array().cloned().unwrap_or_default();

    let all_summaries: Vec<MediaStreamSummary> = streams.iter().map(summarize_stream).collect();
    // 排除封面图 attached_pic（避免把专辑封面当成主视频流）
    let all_video_streams: Vec<MediaStreamSummary> = all_summaries
        .iter()
        .filter(|s| s.codec_type == "video" && !s.attached_pic)
        .cloned()
        .collect();
    if all_video_streams.is_empty() {
        return Err("MP4 中未找到有效视频流（无 codec_type=video 非 attached_pic 轨道）".to_string());
    }
    let video = all_video_streams.first().cloned();
    let audio_streams: Vec<MediaStreamSummary> = all_summaries
        .into_iter()
        .filter(|s| s.codec_type == "audio")
        .collect();

    let format_name = json_str(&raw_format, "format_name").unwrap_or_default();
    let duration_sec = json_f64(&raw_format, "duration")
        .or_else(|| video.as_ref().and_then(|v| v.duration))
        .unwrap_or(0.0)
        .max(0.0);
    let start_time = json_f64(&raw_format, "start_time").or_else(|| {
        video.as_ref().and_then(|v| v.start_time)
    });
    let bit_rate = json_f64(&raw_format, "bit_rate");
    let nb_streams = raw_format
        .get("nb_streams")
        .and_then(|x| x.as_u64())
        .unwrap_or(streams.len() as u64) as u32;

    let rotation_deg = video
        .as_ref()
        .and_then(|v| v.rotation)
        .unwrap_or(0.0);
    let variable_frame_rate = video
        .as_ref()
        .map(|v| {
            let r = parse_rate_str(v.r_frame_rate.as_deref()).unwrap_or(0.0);
            let a = parse_rate_str(v.avg_frame_rate.as_deref()).unwrap_or(0.0);
            r > 1.0 && a > 1.0 && (r - a).abs() / r > 0.02
        })
        .unwrap_or(false);

    let boxes = scan_mp4_top_level_boxes(source_abs).unwrap_or_default();
    let moov_at_end = is_moov_at_end(&boxes);

    let probe = MediaProbeData {
        source_rel_path: source_rel_path.to_string(),
        source_abs_path: source_abs.to_string_lossy().to_string(),
        source_size_bytes: size,
        source_modified_epoch_ms: mtime,
        source_quick_hash: quick_hash,
        format_name,
        duration_sec,
        size_bytes: size,
        bit_rate,
        start_time,
        nb_streams,
        nb_audio_streams: audio_streams.len() as u32,
        video,
        all_video_streams,
        audio_streams,
        rotation_deg,
        variable_frame_rate,
        moov_at_end,
        top_level_boxes: boxes,
        raw_format,
        raw_streams,
        probed_at: logging::now_iso(),
        probe_elapsed_ms: start.elapsed().as_millis() as u64,
    };

    let disk = ProbeDiskCache {
        version: 1,
        source_size_bytes: size,
        source_modified_epoch_ms: mtime,
        source_quick_hash: probe.source_quick_hash.clone(),
        probe: probe.clone(),
    };
    if let Err(e) = store::write_json_atomic(&cache_file, &disk) {
        logging::warn(&format!("写入 FFprobe 元数据缓存失败（不影响本次结果）：{}", e));
    }

    Ok((probe, false, start.elapsed().as_millis() as u64))
}

// ---------------------------------------------------------------------------
// FFmpeg 构建与硬件编码实测能力缓存
// ---------------------------------------------------------------------------

fn get_ffmpeg_capabilities() -> FfmpegCapabilities {
    static CACHE: OnceLock<FfmpegCapabilities> = OnceLock::new();
    CACHE
        .get_or_init(|| compute_ffmpeg_capabilities())
        .clone()
}

fn compute_ffmpeg_capabilities() -> FfmpegCapabilities {
    let ffmpeg = media::resolve_tool("ffmpeg").unwrap_or_else(|| PathBuf::from("ffmpeg.exe"));
    let ffprobe = media::resolve_tool("ffprobe").unwrap_or_else(|| PathBuf::from("ffprobe.exe"));
    let mut version = "unknown".to_string();
    let mut configuration = String::new();
    if let Ok(out) = run_command_bounded(
        {
            let mut c = new_command_no_window(&ffmpeg);
            c.arg("-version");
            c
        },
        Duration::from_secs(8),
    ) {
        let text = String::from_utf8_lossy(&out.stdout);
        for line in text.lines() {
            if line.starts_with("ffmpeg version") {
                version = line.to_string();
            }
            if line.trim_start().starts_with("configuration:") {
                configuration = line.trim().to_string();
            }
        }
    }
    let list_lines = |flag: &str| -> String {
        run_command_bounded(
            {
                let mut c = new_command_no_window(&ffmpeg);
                c.args(["-hide_banner", flag]);
                c
            },
            Duration::from_secs(12),
        )
        .map(|o| String::from_utf8_lossy(&o.stdout).to_string())
        .unwrap_or_default()
    };
    let encoders_text = list_lines("-encoders");
    let filters_text = list_lines("-filters");
    let hwaccels_text = list_lines("-hwaccels");

    let has_token = |text: &str, tok: &str| {
        text.lines().any(|l| l.split_whitespace().nth(1) == Some(tok) || l.contains(&format!(" {}", tok)))
    };
    let has_libx264 = has_token(&encoders_text, "libx264");
    let has_aac = has_token(&encoders_text, "aac");
    let has_tonemap = filters_text.lines().any(|l| l.split_whitespace().nth(1) == Some("tonemap"));
    let has_zscale = filters_text.lines().any(|l| l.split_whitespace().nth(1) == Some("zscale"));
    let hwaccels: Vec<String> = hwaccels_text
        .lines()
        .map(|l| l.trim())
        .filter(|l| {
            matches!(*l, "cuda" | "dxva2" | "d3d11va" | "qsv" | "vaapi" | "vulkan" | "opencl" | "d3d12va")
        })
        .map(|s| s.to_string())
        .collect();

    let mut hw_candidates = Vec::new();
    for enc in ["h264_nvenc", "h264_qsv", "h264_amf"] {
        if has_token(&encoders_text, enc) {
            hw_candidates.push(enc.to_string());
        }
    }

    // 实测初始化编码器（编译列表存在 ≠ 本机 GPU/驱动可运行）
    let mut hw_available = Vec::new();
    let mut hw_notes = Vec::new();
    for enc in &hw_candidates {
        let probe_res = run_command_bounded(
            {
                let mut c = new_command_no_window(&ffmpeg);
                if let Some(d) = ffmpeg.parent() {
                    c.current_dir(d);
                }
                c.args([
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=320x180:r=15:d=0.2",
                    "-frames:v",
                    "3",
                    "-c:v",
                    enc.as_str(),
                    "-pix_fmt",
                    "yuv420p",
                    "-f",
                    "null",
                    "-",
                ]);
                c
            },
            Duration::from_secs(8),
        );
        match probe_res {
            Ok(o) if o.success => {
                hw_available.push(enc.clone());
                hw_notes.push(format!("{} 初始化实测通过", enc));
            }
            Ok(o) => {
                let tail = String::from_utf8_lossy(&o.stderr)
                    .lines()
                    .rev()
                    .take(2)
                    .collect::<Vec<_>>()
                    .into_iter()
                    .rev()
                    .collect::<Vec<_>>()
                    .join(" | ");
                hw_notes.push(format!("{} 本机不可用：{}", enc, tail.chars().take(180).collect::<String>()));
            }
            Err(e) => hw_notes.push(format!("{} 探测异常：{}", enc, e)),
        }
    }

    FfmpegCapabilities {
        ffmpeg_path: ffmpeg.to_string_lossy().to_string(),
        ffprobe_path: ffprobe.to_string_lossy().to_string(),
        version,
        build_configuration: configuration,
        has_libx264,
        has_aac,
        has_tonemap,
        has_zscale,
        hwaccels,
        hw_encoder_candidates: hw_candidates,
        hw_encoder_available: hw_available,
        hw_probe_notes: hw_notes,
    }
}

// ---------------------------------------------------------------------------
// 代理缓存校验与路径安全
// ---------------------------------------------------------------------------

fn proxy_cache_dir(app_cache_root: &Path, project_id: &str) -> PathBuf {
    app_cache_root.join("playback_proxy").join(project_id)
}

fn proxy_manifest_path(app_cache_root: &Path, project_id: &str, audio_stream_index: i64) -> PathBuf {
    proxy_cache_dir(app_cache_root, project_id).join(format!("manifest_s{}.json", audio_stream_index))
}

fn validate_proxy_output_probe(
    proxy_path: &Path,
    expected_dur: f64,
    expected_video_codec: Option<&str>,
    require_h264: bool,
    require_aac_if_audio: bool,
) -> Result<(f64, f64, String, String, Option<String>, u32, u32, f64), String> {
    let json = run_ffprobe_json(
        proxy_path,
        Duration::from_secs(15),
        Some("format=duration,start_time:stream=index,codec_type,codec_name,pix_fmt,width,height,start_time"),
    )?;
    let fmt = json.get("format").cloned().unwrap_or(Value::Null);
    let dur = json_f64(&fmt, "duration").unwrap_or(0.0);
    let streams = json.get("streams").and_then(|x| x.as_array()).cloned().unwrap_or_default();
    let v = streams.iter().find(|s| s.get("codec_type").and_then(|x| x.as_str()) == Some("video"));
    let v = v.ok_or_else(|| "代理输出缺少视频流".to_string())?;
    let v_codec = json_str(v, "codec_name").unwrap_or_default();
    let v_pix = json_str(v, "pix_fmt").unwrap_or_default();
    let v_start = json_f64(v, "start_time").unwrap_or(0.0);
    if require_h264 && (v_codec != "h264" || v_pix != "yuv420p") {
        return Err(format!("代理视频参数不符合预期（codec={}, pix_fmt={}，应为 h264/yuv420p）", v_codec, v_pix));
    }
    if let Some(exp) = expected_video_codec {
        if v_codec != exp {
            return Err(format!("代理码流 copy 模式视频编码 {} 与原视频 {} 不一致", v_codec, exp));
        }
    }
    if require_aac_if_audio {
        let Some(a) = streams.iter().find(|s| s.get("codec_type").and_then(|x| x.as_str()) == Some("audio")) else {
            return Err("原视频包含音轨，但代理输出缺少音轨".to_string());
        };
        let ac = json_str(a, "codec_name").unwrap_or_default();
        if ac != "aac" {
            return Err(format!("代理音轨编码 {} 非 aac", ac));
        }
    }
    let tol = (expected_dur * PROXY_DURATION_REL_TOL).max(PROXY_DURATION_ABS_TOL_SEC);
    if expected_dur > 0.0 && (dur - expected_dur).abs() > tol {
        return Err(format!(
            "代理时长 {:.3}s 与原始时长 {:.3}s 偏差 {:.3}s 超出容差 {:.3}s，拒绝发布以防时间轴偏移",
            dur,
            expected_dur,
            (dur - expected_dur).abs(),
            tol
        ));
    }
    // 解码末尾一帧验证文件尾部/索引完整可读
    let ffmpeg = media::resolve_tool("ffmpeg").ok_or_else(|| "缺少 ffmpeg.exe".to_string())?;
    let ss = (dur - 0.35).max(0.0).to_string();
    let mut dec = new_command_no_window(&ffmpeg);
    if let Some(d) = ffmpeg.parent() {
        dec.current_dir(d);
    }
    dec.args(["-v", "error", "-ss", &ss, "-i"]);
    dec.arg(proxy_path);
    dec.args(["-map", "0:v:0", "-frames:v", "1", "-f", "null", "-"]);
    let dout = run_command_bounded(dec, Duration::from_secs(15))?;
    if !dout.success {
        return Err(format!(
            "代理末尾画面解码自检失败：{}",
            String::from_utf8_lossy(&dout.stderr).chars().take(240).collect::<String>()
        ));
    }

    let w = v.get("width").and_then(|x| x.as_u64()).unwrap_or(0) as u32;
    let h = v.get("height").and_then(|x| x.as_u64()).unwrap_or(0) as u32;
    Ok((dur, v_start, v_codec, v_pix, json_str(&streams.iter().find(|s| s.get("codec_type").and_then(|x| x.as_str()) == Some("audio")).cloned().unwrap_or(Value::Null), "codec_name"), w, h, json_f64(&fmt, "start_time").unwrap_or(0.0)))
}

fn inspect_proxy_cache(
    app_cache_root: &Path,
    project_id: &str,
    source_size: u64,
    quick_hash: &str,
    audio_stream_index: i64,
) -> ProxyCacheStatus {
    let manifest_path = proxy_manifest_path(app_cache_root, project_id, audio_stream_index);
    let Some(m) = store::read_json::<ProxyManifest>(&manifest_path) else {
        return ProxyCacheStatus {
            exists: false,
            valid: false,
            reason: "无该音轨的代理缓存记录".to_string(),
            proxy_abs_path: None,
            manifest: None,
        };
    };
    let invalid = |reason: String, m: &ProxyManifest, abs: Option<PathBuf>| ProxyCacheStatus {
        exists: true,
        valid: false,
        reason,
        proxy_abs_path: abs.map(|p| p.to_string_lossy().to_string()),
        manifest: Some(m.clone()),
    };
    if m.source_size_bytes != source_size {
        return invalid(format!("原视频文件大小已改变（{} → {}），旧代理失效", m.source_size_bytes, source_size), &m, None);
    }
    if m.source_quick_hash != quick_hash {
        return invalid("原视频内容指纹已改变（可能被外部修改），旧代理缓存失效".to_string(), &m, None);
    }
    if !is_safe_proxy_rel_path(&m.proxy_rel_path) {
        return invalid("代理缓存路径越界非法，拒绝使用".to_string(), &m, None);
    }
    let expected_parent = proxy_cache_dir(app_cache_root, project_id);
    let abs = app_cache_root.join(m.proxy_rel_path.replace('/', std::path::MAIN_SEPARATOR_STR));
    if abs.parent() != Some(expected_parent.as_path()) {
        return invalid("代理文件父目录不在该项目专属代理缓存目录内，拒绝使用".to_string(), &m, Some(abs));
    }
    if !abs.is_file() {
        return invalid("代理文件在磁盘上不存在（可能已被清理）".to_string(), &m, Some(abs));
    }
    let Ok(meta) = fs::metadata(&abs) else {
        return invalid("无法读取代理文件属性".to_string(), &m, Some(abs));
    };
    if meta.len() != m.proxy_bytes || meta.len() == 0 {
        return invalid(
            format!("代理文件大小与生成记录不一致（{} vs {}，可能被截断）", meta.len(), m.proxy_bytes),
            &m,
            Some(abs),
        );
    }
    // 若代理文件自身 mtime 改变，额外校验一次文件结构；未改变也做一次轻量 ffprobe 确保可读取
    let probe_check = run_ffprobe_json(
        &abs,
        Duration::from_secs(12),
        Some("format=duration:stream=codec_type,codec_name,pix_fmt"),
    );
    match probe_check {
        Ok(j) => {
            let dur = j.get("format").and_then(|f| json_f64(f, "duration")).unwrap_or(0.0);
            let has_v = j.get("streams").and_then(|x| x.as_array()).map(|arr| {
                arr.iter().any(|s| s.get("codec_type").and_then(|x| x.as_str()) == Some("video") && s.get("codec_name").and_then(|x| x.as_str()) == Some(m.video_codec.as_str()))
            }).unwrap_or(false);
            if !has_v || (dur - m.proxy_duration_sec).abs() > 0.2 {
                return invalid("代理文件内容探测异常（视频流缺失或时长与缓存记录不符）".to_string(), &m, Some(abs));
            }
        }
        Err(e) => return invalid(format!("代理文件不可被 ffprobe 读取：{}", e), &m, Some(abs)),
    }

    ProxyCacheStatus {
        exists: true,
        valid: true,
        reason: format!("代理缓存有效（{}，编码 {} / {}）", m.proxy_mode, m.video_codec, m.pixel_format),
        proxy_abs_path: Some(abs.to_string_lossy().to_string()),
        manifest: Some(m),
    }
}

// ---------------------------------------------------------------------------
// 运行中任务注册表与取消分发
// ---------------------------------------------------------------------------

struct ProxyJobEntry {
    #[allow(dead_code)]
    project_id: String,
    #[allow(dead_code)]
    scope_key: String,
    cancel_flag: Arc<AtomicBool>,
    child: Option<Arc<Mutex<Child>>>,
}

#[derive(Default)]
struct ProxyRegistry {
    jobs: HashMap<String, ProxyJobEntry>,
    by_scope: HashMap<String, String>,
}

fn proxy_registry() -> &'static Mutex<ProxyRegistry> {
    static REG: OnceLock<Mutex<ProxyRegistry>> = OnceLock::new();
    REG.get_or_init(|| Mutex::new(ProxyRegistry::default()))
}

pub fn request_cancel_media_proxy_by_task_id(app: &AppHandle, task_id: &str) -> bool {
    let st = app.state::<AppState>();
    if st.tasks.get(task_id).is_none() {
        return false;
    }
    let child_to_kill = {
        let mut reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(job) = reg.jobs.get_mut(task_id) {
            job.cancel_flag.store(true, Ordering::SeqCst);
            job.child.clone()
        } else {
            None
        }
    };
    if let Some(arc) = child_to_kill {
        if let Ok(mut c) = arc.try_lock() {
            let _ = c.kill();
        }
        return true;
    }
    // 任务尚在排队（还未注册进 jobs 或尚未 spawn）：状态已 Cancelling，worker 循环会很快确认取消
    true
}

pub fn kill_running_proxies_on_app_exit() {
    let children: Vec<(Arc<Mutex<Child>>, Arc<AtomicBool>)> = {
        let mut reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        reg.jobs
            .values_mut()
            .map(|j| {
                j.cancel_flag.store(true, Ordering::SeqCst);
                (j.child.clone(), Arc::clone(&j.cancel_flag))
            })
            .filter_map(|(c, f)| c.map(|c| (c, f)))
            .collect()
    };
    for (arc, _) in children {
        if let Ok(mut c) = arc.try_lock() {
            let _ = c.kill();
        }
    }
}

struct RegistryGuard {
    task_id: String,
    scope_key: String,
}

impl Drop for RegistryGuard {
    fn drop(&mut self) {
        let mut reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        reg.jobs.remove(&self.task_id);
        if reg.by_scope.get(&self.scope_key).map(|id| id == &self.task_id).unwrap_or(false) {
            reg.by_scope.remove(&self.scope_key);
        }
    }
}

// ---------------------------------------------------------------------------
// 代理转码参数构造（纯逻辑）
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
struct ProxyAttemptPlan {
    mode: String, // "audio_remux" | "full"
    encoder: String,
    filter: Option<String>,
    label: String,
}

fn post_autorotate_dims(video: &MediaStreamSummary) -> (u32, u32) {
    let w = video.width.unwrap_or(1280).max(2);
    let h = video.height.unwrap_or(720).max(2);
    let rot = video.rotation.unwrap_or(0.0).abs() % 180.0;
    if (rot - 90.0).abs() < 1.0 {
        (h, w)
    } else {
        (w, h)
    }
}

fn even_nearest(n: u32) -> u32 {
    ((n.saturating_add(1)) / 2 * 2).max(2)
}

fn fit_even_within(w: u32, h: u32, max_w: u32, max_h: u32) -> (u32, u32) {
    let w = w.max(2);
    let h = h.max(2);
    let scale = (max_w as f64 / w as f64).min(max_h as f64 / h as f64).min(1.0);
    let tw = ((w as f64 * scale).round() as u32).min(max_w);
    let th = ((h as f64 * scale).round() as u32).min(max_h);
    (even_nearest(tw).min(max_w & !1), even_nearest(th).min(max_h & !1))
}

fn filter_chains_for_video(
    video: &MediaStreamSummary,
    has_tonemap: bool,
    has_zscale: bool,
) -> Vec<String> {
    let transfer = video.color_transfer.as_deref().unwrap_or("");
    let is_hdr = transfer == "smpte2084" || transfer == "arib-std-b67";
    let (disp_w, disp_h) = post_autorotate_dims(video);
    let (ow, oh) = (even_nearest(disp_w), even_nearest(disp_h));
    let fallback = format!("scale={}:{}:flags=lanczos+accurate_rnd,format=yuv420p", ow, oh);
    let matrix = if video.color_space.as_deref() == Some("bt2020nc") {
        "bt2020"
    } else {
        "bt709"
    };
    let sdr_chain = format!(
        "scale={}:{}:flags=lanczos+accurate_rnd:out_color_matrix={}:out_range=tv,format=yuv420p",
        ow, oh, matrix
    );

    if is_hdr && has_tonemap && has_zscale {
        // HDR10(PQ)/HLG → BT.709 SDR：先补 setparams 防缺标签报错，>1080p 先整数降采样再单线程 tonemap（提速约 2.15x）
        let trc = if transfer == "arib-std-b67" { "arib-std-b67" } else { "smpte2084" };
        let (tw, th) = fit_even_within(disp_w, disp_h, 1920, 1080);
        let hdr_chain = format!(
            "setparams=color_primaries=bt2020:color_trc={}:colorspace=bt2020nc:range=limited,scale={}:{}:flags=bicubic:out_color_matrix=bt2020nc:out_range=tv,format=yuv420p10le,zscale=t=linear:npl=100,tonemap=hable:desat=0,zscale=t=bt709:p=bt709:m=bt709:r=tv,format=yuv420p",
            trc, tw, th
        );
        return vec![hdr_chain, sdr_chain];
    }
    if sdr_chain == fallback {
        vec![sdr_chain]
    } else {
        vec![sdr_chain, fallback]
    }
}

fn audio_proxy_output_params(_sel: &AudioSelection, src_audio: Option<&MediaStreamSummary>) -> (String, String, String) {
    let rate = src_audio
        .and_then(|a| a.sample_rate)
        .filter(|r| *r == 44100 || *r == 48000)
        .unwrap_or(48000);
    let channels = match src_audio.and_then(|a| a.channels) {
        Some(1) => 1u32,
        _ => 2u32, // 立体声/5.1 等多声道统一安全下混立体声（避免 AAC 不支持非常规布局）；纯背景/分离仍走原始素材
    };
    let src_kbps = src_audio
        .and_then(|a| a.bit_rate.as_ref().and_then(|b| b.parse::<u64>().ok()))
        .map(|bps| bps / 1000)
        .unwrap_or(160);
    let kbps = src_kbps.clamp(128, 256);
    (format!("{}", kbps * 1000), rate.to_string(), channels.to_string())
}

fn target_hw_video_bitrate(video: &MediaStreamSummary) -> String {
    let w = video.width.unwrap_or(1920) as u64;
    let h = video.height.unwrap_or(1080) as u64;
    let fps = parse_rate_str(video.avg_frame_rate.as_deref())
        .or_else(|| parse_rate_str(video.r_frame_rate.as_deref()))
        .unwrap_or(30.0)
        .clamp(10.0, 120.0);
    // 粗略按 0.12 bpp 估算代理目标码率，并夹在 2Mbps ~ 25Mbps 之间
    let est = (w as f64 * h as f64 * fps * 0.12) as u64;
    let bps = est.clamp(2_000_000, 25_000_000);
    bps.to_string()
}

fn build_proxy_ffmpeg_args(
    input_abs: &Path,
    part_path: &Path,
    video_stream_index: i64,
    audio_stream_index: Option<i64>,
    plan: &ProxyAttemptPlan,
    video: &MediaStreamSummary,
    _sel: &AudioSelection,
    audio_out: &(String, String, String),
) -> Vec<String> {
    let mut args: Vec<String> = vec![
        "-y".into(),
        "-hide_banner".into(),
        "-nostats".into(),
        "-progress".into(),
        "pipe:1".into(),
        "-i".into(),
        input_abs.to_string_lossy().to_string(),
        "-map".into(),
        format!("0:{}", video_stream_index),
    ];
    if let Some(aidx) = audio_stream_index {
        args.push("-map".into());
        args.push(format!("0:{}", aidx));
    }
    args.push("-sn".into());
    args.push("-dn".into());

    if plan.mode == "audio_remux" {
        args.push("-c:v".into());
        args.push("copy".into());
        // 码流直接 copy 时保持输入时间戳，不做重编码帧率变换
        args.push("-vsync".into());
        args.push("0".into());
    } else {
        if let Some(f) = &plan.filter {
            args.push("-vf".into());
            args.push(f.clone());
        }
        args.push("-c:v".into());
        args.push(plan.encoder.clone());
        match plan.encoder.as_str() {
            "libx264" => {
                args.extend([
                    "-preset".into(),
                    "veryfast".into(),
                    "-crf".into(),
                    "20".into(),
                    "-profile:v".into(),
                    "high".into(),
                ]);
            }
            _ => {
                // 硬件编码器使用默认 preset（兼容 2018 版 nvenc 不支持 p1..p7 命名）+ 目标码率控制
                args.extend(["-b:v".into(), target_hw_video_bitrate(video)]);
            }
        }
        args.extend([
            "-pix_fmt".into(),
            "yuv420p".into(),
            "-tag:v".into(),
            "avc1".into(),
            "-colorspace".into(),
            "bt709".into(),
            "-color_primaries".into(),
            "bt709".into(),
            "-color_trc".into(),
            "bt709".into(),
            "-color_range".into(),
            "tv".into(),
        ]);
    }

    if audio_stream_index.is_some() {
        let (b, ar, ac) = audio_out;
        args.extend([
            "-c:a".into(),
            "aac".into(),
            "-b:a".into(),
            b.clone(),
            "-ar".into(),
            ar.clone(),
            "-ac".into(),
            ac.clone(),
            // 明确输出 AAC-LC
            "-profile:a".into(),
            "aac_low".into(),
        ]);
    }
    args.extend([
        "-movflags".into(),
        "+faststart".into(),
        "-f".into(),
        "mp4".into(),
        part_path.to_string_lossy().to_string(),
    ]);
    args
}

fn parse_out_time_hms(val: &str) -> Option<f64> {
    let parts: Vec<&str> = val.trim().split(':').collect();
    if parts.len() != 3 {
        return None;
    }
    let h: f64 = parts[0].parse().ok()?;
    let m: f64 = parts[1].parse().ok()?;
    let s: f64 = parts[2].parse().ok()?;
    Some(h * 3600.0 + m * 60.0 + s)
}

// ---------------------------------------------------------------------------
// 可用磁盘空间预检（Windows GetDiskFreeSpaceExW）
// ---------------------------------------------------------------------------

fn available_disk_bytes(path: &Path) -> Option<u64> {
    // 测试故障注入钩子（仅测试脚本显式设置，用于验证“磁盘空间不足”明确报错路径）
    if let Ok(raw) = std::env::var("ES_MEDIA_PROXY_TEST_FREE_BYTES") {
        if let Ok(v) = raw.trim().parse::<u64>() {
            return Some(v);
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use windows::core::PCWSTR;
        use windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
        let mut p = path.to_path_buf();
        while !p.exists() {
            if !p.pop() {
                break;
            }
        }
        let wide: Vec<u16> = p.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
        let mut avail: u64 = 0;
        unsafe {
            if GetDiskFreeSpaceExW(
                PCWSTR(wide.as_ptr()),
                Some(&mut avail as *mut u64),
                None,
                None,
            )
            .is_ok()
            {
                return Some(avail);
            }
        }
        None
    }
    #[cfg(not(windows))]
    {
        let _ = path;
        None
    }
}

fn estimated_proxy_disk_need(mode: &str, source_size: u64, duration_sec: f64, video: &MediaStreamSummary) -> u64 {
    let base = if mode == "audio_remux" {
        (source_size as f64 * 1.15) as u64
    } else {
        let bps: u64 = target_hw_video_bitrate(video).parse().unwrap_or(8_000_000);
        ((duration_sec.max(1.0) * bps as f64 / 8.0) * 1.8) as u64
    };
    base.max(64 * 1024 * 1024)
}

// ---------------------------------------------------------------------------
// 后台代理转码执行
// ---------------------------------------------------------------------------

struct FfmpegAttemptResult {
    cancelled: bool,
    success: bool,
    exit_code: Option<i32>,
    stderr_tail: String,
    elapsed_ms: u64,
}

fn remove_part_file(path: &Path) {
    for _ in 0..5 {
        match fs::remove_file(path) {
            Ok(()) => return,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return,
            Err(_) => thread::sleep(Duration::from_millis(80)),
        }
    }
}

fn run_proxy_ffmpeg_once(
    app: &AppHandle,
    task_id: &str,
    ffmpeg_exe: &Path,
    args: Vec<String>,
    total_sec: f64,
    cancel_flag: &Arc<AtomicBool>,
) -> FfmpegAttemptResult {
    let started = Instant::now();
    let mut cmd = new_command_no_window(ffmpeg_exe);
    if let Some(d) = ffmpeg_exe.parent() {
        cmd.current_dir(d);
    }
    cmd.args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            return FfmpegAttemptResult {
                cancelled: false,
                success: false,
                exit_code: None,
                stderr_tail: format!("无法启动 FFmpeg 子进程：{}", e),
                elapsed_ms: started.elapsed().as_millis() as u64,
            }
        }
    };
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let child_arc = Arc::new(Mutex::new(child));
    {
        let mut reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(job) = reg.jobs.get_mut(task_id) {
            job.child = Some(Arc::clone(&child_arc));
        }
    }

    let stderr_buf: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::new()));
    if let Some(err_pipe) = stderr {
        let buf = Arc::clone(&stderr_buf);
        thread::spawn(move || {
            let reader = BufReader::new(err_pipe);
            for line in reader.lines().map_while(Result::ok) {
                let mut q = buf.lock().unwrap_or_else(|e| e.into_inner());
                if q.len() >= 80 {
                    q.pop_front();
                }
                q.push_back(line);
            }
        });
    }

    let mut processed = 0.0_f64;
    let mut speed_val: Option<f64> = None;
    let mut last_us = false;
    let mut last_emit = Instant::now() - Duration::from_secs(2);

    if let Some(out_pipe) = stdout {
        let reader = BufReader::new(out_pipe);
        for line in reader.lines().map_while(Result::ok) {
            if cancel_flag.load(Ordering::Relaxed) {
                if let Ok(mut ch) = child_arc.try_lock() {
                    let _ = ch.kill();
                }
                break;
            }
            if let Some((k, v)) = line.split_once('=') {
                match k {
                    "out_time_us" => {
                        if let Ok(us) = v.trim().parse::<f64>() {
                            processed = (us / 1_000_000.0).max(processed);
                            last_us = true;
                        }
                    }
                    "out_time_ms" if !last_us => {
                        if let Ok(us) = v.trim().parse::<f64>() {
                            processed = (us / 1_000_000.0).max(processed);
                        }
                    }
                    "out_time" if !last_us => {
                        if let Some(sec) = parse_out_time_hms(v) {
                            processed = processed.max(sec);
                        }
                    }
                    "speed" => {
                        let s = v.trim().trim_end_matches('x').trim();
                        if let Ok(sp) = s.parse::<f64>() {
                            speed_val = Some(sp);
                        }
                    }
                    "progress" => {
                        let end = v.trim() == "end";
                        if end || last_emit.elapsed() >= Duration::from_millis(250) {
                            last_emit = Instant::now();
                            if total_sec > 0.0 {
                                let elapsed = started.elapsed().as_secs_f64();
                                let eta = if let Some(sp) = speed_val.filter(|s| *s > 0.05) {
                                    Some(((total_sec - processed).max(0.0) / sp).max(0.0))
                                } else if processed > 0.3 && elapsed > 0.2 {
                                    Some(((total_sec - processed).max(0.0)) / (processed / elapsed).max(0.01))
                                } else {
                                    None
                                };
                                let pct = if end { 99.5 } else { (processed / total_sec * 100.0).clamp(0.0, 99.2) };
                                let st = app.state::<AppState>();
                                st.tasks.update_progress(
                                    app,
                                    task_id,
                                    pct,
                                    processed.min(total_sec).max(0.0),
                                    total_sec,
                                    eta,
                                    if cancel_flag.load(Ordering::Relaxed) { "cancelling" } else { "proxy_ffmpeg" },
                                    if cancel_flag.load(Ordering::Relaxed) {
                                        Some("正在取消兼容代理生成…".to_string())
                                    } else {
                                        Some(format!("正在生成兼容播放文件（已处理 {:.1}s / {:.1}s）", processed.min(total_sec), total_sec))
                                    },
                                );
                            }
                        }
                    }
                    _ => {}
                }
            }
        }
    }

    // stdout EOF 后回收子进程；取消时确保 kill
    let mut final_status: Option<std::process::ExitStatus> = None;
    loop {
        if cancel_flag.load(Ordering::Relaxed) {
            if let Ok(mut ch) = child_arc.try_lock() {
                let _ = ch.kill();
            }
        }
        let res = {
            let mut ch = child_arc.lock().unwrap_or_else(|e| e.into_inner());
            ch.try_wait()
        };
        match res {
            Ok(Some(st)) => {
                final_status = Some(st);
                break;
            }
            Ok(None) => thread::sleep(Duration::from_millis(60)),
            Err(_) => {
                if let Ok(mut ch) = child_arc.try_lock() {
                    let _ = ch.kill();
                }
                let _ = child_arc.lock().ok().and_then(|mut c| c.wait().ok());
                break;
            }
        }
    }
    thread::sleep(Duration::from_millis(40));
    {
        let mut reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(job) = reg.jobs.get_mut(task_id) {
            job.child = None;
        }
    }

    let stderr_tail = {
        let q = stderr_buf.lock().unwrap_or_else(|e| e.into_inner());
        q.iter().cloned().collect::<Vec<_>>().join("\n")
    };
    let cancelled = cancel_flag.load(Ordering::Relaxed);
    FfmpegAttemptResult {
        cancelled,
        success: !cancelled && final_status.map(|s| s.success()).unwrap_or(false),
        exit_code: final_status.and_then(|s| s.code()),
        stderr_tail,
        elapsed_ms: started.elapsed().as_millis() as u64,
    }
}

fn build_attempt_plans(
    requested_mode: &str,
    caps: &FfmpegCapabilities,
    video: &MediaStreamSummary,
    prefer_hw: bool,
) -> Vec<ProxyAttemptPlan> {
    let filters = filter_chains_for_video(video, caps.has_tonemap, caps.has_zscale);
    let full_plans = || -> Vec<ProxyAttemptPlan> {
        let mut v = Vec::new();
        if prefer_hw {
            for hw in &caps.hw_encoder_available {
                v.push(ProxyAttemptPlan {
                    mode: "full".into(),
                    encoder: hw.clone(),
                    filter: filters.get(0).cloned(),
                    label: format!("用户开启硬件优先：{}（失败自动降级 libx264）", hw),
                });
            }
        }
        v.push(ProxyAttemptPlan {
            mode: "full".into(),
            encoder: "libx264".into(),
            filter: filters.get(0).cloned(),
            label: "软件编码 libx264（veryfast / CRF 20 / High / yuv420p，默认稳定首选）".to_string(),
        });
        if filters.len() > 1 {
            v.push(ProxyAttemptPlan {
                mode: "full".into(),
                encoder: "libx264".into(),
                filter: filters.get(1).cloned(),
                label: "软件编码 libx264 + 基础色彩回退滤镜".to_string(),
            });
        }
        v
    };

    if requested_mode == "audio_remux" {
        let mut v = vec![ProxyAttemptPlan {
            mode: "audio_remux".into(),
            encoder: "copy".into(),
            filter: None,
            label: "轻量音轨兼容：原视频码流无损 copy + AAC-LC 音轨".to_string(),
        }];
        // 若视频标签无法被 mp4 muxer 直接 copy 封装，自动回退完整 H.264 转码
        v.extend(full_plans());
        return v;
    }
    full_plans()
}

fn fail_proxy_task(app: &AppHandle, task_id: &str, code: &str, msg: &str) {
    let st = app.state::<AppState>();
    st.tasks.mark_failed(app, task_id, code, msg, None);
    logging::error(&format!("media_proxy failed task={} code={} msg={}", task_id, code, msg));
}

fn cancel_proxy_task(app: &AppHandle, task_id: &str, msg: &str) {
    let st = app.state::<AppState>();
    st.tasks.confirm_cancelled(app, task_id, Some(msg.to_string()), None);
    logging::info(&format!("media_proxy cancelled task={} msg={}", task_id, msg));
}

fn run_proxy_worker(
    app: AppHandle,
    task_id: String,
    project_id: String,
    scope_key: String,
    options: StartProxyOptions,
) {
    let cancel_flag = {
        let reg = proxy_registry().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(job) = reg.jobs.get(&task_id) {
            Arc::clone(&job.cancel_flag)
        } else {
            Arc::new(AtomicBool::new(false))
        }
    };
    let _guard = RegistryGuard {
        task_id: task_id.clone(),
        scope_key: scope_key.clone(),
    };
    let st = app.state::<AppState>();

    // 1. 全局串行门控：最多同时 1 个代理转码；排队期间可取消
    let gate_guard = loop {
        if cancel_flag.load(Ordering::Relaxed) || task_is_cancelling(&st, &task_id) {
            cancel_proxy_task(&app, &task_id, "兼容代理任务在排队阶段已取消，未启动转码");
            return;
        }
        match proxy_serial_gate().try_lock() {
            Ok(g) => break g,
            Err(std::sync::TryLockError::Poisoned(e)) => break e.into_inner(),
            Err(std::sync::TryLockError::WouldBlock) => {
                st.tasks.update_progress(
                    &app,
                    &task_id,
                    0.0,
                    0.0,
                    0.0,
                    None,
                    "queued_proxy",
                    Some("正在排队生成兼容播放文件（同一时刻最多运行 1 个转码任务）…".to_string()),
                );
                thread::sleep(Duration::from_millis(150));
            }
        }
    };
    let _serial_guard = gate_guard;

    if task_is_cancelling(&st, &task_id) || cancel_flag.load(Ordering::Relaxed) {
        cancel_proxy_task(&app, &task_id, "任务已取消");
        return;
    }
    let _ = st.tasks.try_start(&app, &task_id);
    st.tasks.update_progress(
        &app,
        &task_id,
        0.5,
        0.0,
        0.0,
        None,
        "probing_proxy_env",
        Some("正在检查 FFmpeg 编码器与硬件加速能力…".to_string()),
    );

    // 2. 解析项目与源文件、FFprobe 元数据与缓存快速命中
    let paths = st.paths.lock().map(|g| g.clone()).unwrap_or_else(|_| paths_from_app(&app));
    let entry = store::read_library(&paths)
        .ok()
        .and_then(|idx| store::find_entry(&idx, &project_id));
    let Some(entry) = entry else {
        fail_proxy_task(&app, &task_id, "PROJECT_NOT_FOUND", "资料库中找不到目标项目");
        return;
    };
    let dir = project_dir_path(&paths, &entry);
    let Some(project) = store::read_json::<ProjectData>(&dir.join("project.json")) else {
        fail_proxy_task(&app, &task_id, "PROJECT_JSON_MISSING", "项目 project.json 缺失或损坏");
        return;
    };
    let source_rel = project.source.video.rel_path.clone();
    let source_abs = match safe_project_join(&dir, &source_rel) {
        Ok(p) => p,
        Err(e) => {
            fail_proxy_task(&app, &task_id, "INVALID_SOURCE_PATH", &e);
            return;
        }
    };
    if !source_abs.is_file() {
        fail_proxy_task(
            &app,
            &task_id,
            "SOURCE_MISSING",
            &format!("原始视频文件不存在或已被移动：{}", source_abs.display()),
        );
        return;
    }

    let (probe, _, _) = match get_or_probe_media(&dir, &source_rel, &source_abs, false) {
        Ok(v) => v,
        Err(e) => {
            fail_proxy_task(&app, &task_id, "FFPROBE_FAILED", &format!("无法读取源视频编码信息：{}", e));
            return;
        }
    };
    let Some(video) = probe.video.clone() else {
        fail_proxy_task(&app, &task_id, "NO_VIDEO_STREAM", "文件中不存在可代理的视频流");
        return;
    };

    let sel = select_audio_stream(&probe, options.audio_stream_index);
    let audio_idx = sel.stream_index;
    let audio_policy = sel
        .codec
        .as_deref()
        .map(|c| audio_codec_webview_policy(c, sel.profile.as_deref()))
        .unwrap_or(AudioCompatibilityPolicy { needs_proxy: false, reason: "无音频流".into() });
    let req_mode_raw = options.proxy_mode.as_deref().unwrap_or("auto");
    let base_mode = match req_mode_raw {
        "full" => "full".to_string(),
        "audio_remux" => {
            if audio_idx.is_some() { "audio_remux".to_string() } else { "full".to_string() }
        }
        _ => {
            if audio_policy.needs_proxy && audio_idx.is_some() {
                "audio_remux".to_string()
            } else {
                "full".to_string()
            }
        }
    };
    let force = options.force.unwrap_or(false);

    // 二次查缓存（等待串行锁期间其他任务可能已生成）
    if !force {
        let cache = inspect_proxy_cache(&paths.cache_dir, &project_id, probe.source_size_bytes, &probe.source_quick_hash, audio_idx.unwrap_or(-1));
        if cache.valid {
            if let (Some(abs), Some(m)) = (cache.proxy_abs_path, cache.manifest) {
                let _ = app.asset_protocol_scope().allow_directory(&proxy_cache_dir(&paths.cache_dir, &project_id), true);
                let manifest_clone = m.clone();
                let committed = st.tasks.commit_if_not_cancelled(&app, &task_id, || Ok(()));
                if matches!(committed, Ok(true)) {
                    // 注：commit_if_not_cancelled 把消息写成通用完成文案，日志保留真实 cacheHit 细节
                    logging::info(&format!(
                        "media_proxy cache-hit task={} project={} audioStream={} proxy={} mode={}",
                        task_id, project_id, audio_idx.unwrap_or(-1), abs, manifest_clone.proxy_mode
                    ));
                    return;
                }
            }
        }
    }

    let caps = get_ffmpeg_capabilities();
    let Some(ffmpeg_exe) = media::resolve_tool("ffmpeg") else {
        fail_proxy_task(&app, &task_id, "FFMPEG_NOT_FOUND", "未找到随应用分发的 ffmpeg.exe，无法生成兼容代理");
        return;
    };
    if !caps.has_libx264 {
        fail_proxy_task(&app, &task_id, "LIBX264_MISSING", "当前内置 FFmpeg 不含 libx264 编码器，无法生成 H.264 兼容代理");
        return;
    }

    // 3. 磁盘空间预检
    if !is_safe_project_id_for_cache(&project_id) {
        fail_proxy_task(&app, &task_id, "INVALID_PROJECT_ID", "项目 ID 不合法，拒绝写入代理缓存");
        return;
    }
    let out_dir = proxy_cache_dir(&paths.cache_dir, &project_id);
    if let Err(e) = fs::create_dir_all(&out_dir) {
        fail_proxy_task(&app, &task_id, "CACHE_DIR_CREATE_FAILED", &format!("无法创建代理缓存目录 {}：{}", out_dir.display(), e));
        return;
    }
    // 清理本目录旧中断残留 .part 文件（串行锁已持有，不会有正在运行的本模块转码）
    if let Ok(rd) = fs::read_dir(&out_dir) {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if name.contains(".part-") && name.ends_with(".mp4") {
                let _ = fs::remove_file(entry.path());
            }
        }
    }

    let need_bytes = estimated_proxy_disk_need(&base_mode, probe.source_size_bytes, probe.duration_sec, &video);
    let avail_bytes = available_disk_bytes(&out_dir);
    if let Some(avail) = avail_bytes {
        if avail < need_bytes {
            fail_proxy_task(
                &app,
                &task_id,
                "PROXY_DISK_SPACE",
                &format!(
                    "磁盘可用空间不足：生成兼容代理约需 {:.1} MB，当前缓存盘可用 {:.1} MB。请清理磁盘空间后重试（原始文件未改动）。",
                    need_bytes as f64 / 1024.0 / 1024.0,
                    avail as f64 / 1024.0 / 1024.0
                ),
            );
            return;
        }
    }

    let plans = build_attempt_plans(&base_mode, &caps, &video, options.prefer_hardware.unwrap_or(false));
    let audio_out = audio_proxy_output_params(&sel, sel.stream_index.and_then(|idx| probe.audio_streams.iter().find(|a| a.index == idx)));
    let mut last_err = String::new();
    let mut last_err_code = "PROXY_ENCODE_FAILED".to_string();
    let total_t0 = Instant::now();
    let mut fallback_used = false;

    for (attempt_idx, plan) in plans.iter().enumerate() {
        if cancel_flag.load(Ordering::Relaxed) || task_is_cancelling(&st, &task_id) {
            cancel_proxy_task(&app, &task_id, "兼容代理生成已取消，未发布结果");
            return;
        }
        if attempt_idx > 0 {
            fallback_used = true;
        }
        st.tasks.update_progress(
            &app,
            &task_id,
            0.5,
            0.0,
            probe.duration_sec,
            None,
            "proxy_ffmpeg",
            Some(format!("当前编码不兼容，正在生成兼容播放文件（{}）…", plan.label)),
        );

        let final_name = format!(
            "proxy_{}_s{}_{}.mp4",
            &probe.source_quick_hash[..probe.source_quick_hash.len().min(12)],
            audio_idx.unwrap_or(-1),
            task_id.trim_start_matches("task_")
        );
        let part_name = format!(
            "proxy_{}_s{}_try{}.part-{}.mp4",
            &probe.source_quick_hash[..probe.source_quick_hash.len().min(12)],
            audio_idx.unwrap_or(-1),
            attempt_idx,
            task_id.trim_start_matches("task_")
        );
        let part_path = out_dir.join(&part_name);
        remove_part_file(&part_path);
        let final_path = out_dir.join(&final_name);
        let proxy_rel = format!("{}/{}/{}", PROXY_REL_PREFIX, project_id, final_name);

        let args = build_proxy_ffmpeg_args(
            &source_abs,
            &part_path,
            video.index,
            audio_idx,
            plan,
            &video,
            &sel,
            &audio_out,
        );
        logging::info(&format!(
            "media_proxy attempt start task={} project={} plan={} mode={} encoder={} attempt={} ffmpegArgs={:?}",
            task_id, project_id, plan.label, plan.mode, plan.encoder, attempt_idx, args
        ));

        let r = run_proxy_ffmpeg_once(&app, &task_id, &ffmpeg_exe, args, probe.duration_sec, &cancel_flag);
        if r.cancelled || cancel_flag.load(Ordering::Relaxed) || task_is_cancelling(&st, &task_id) {
            remove_part_file(&part_path);
            cancel_proxy_task(&app, &task_id, "兼容代理生成已取消，临时文件已清理，原视频未受影响");
            return;
        }

        if !r.success {
            remove_part_file(&part_path);
            last_err = r.stderr_tail.clone();
            last_err_code = "PROXY_ENCODE_FAILED".to_string();
            logging::warn(&format!(
                "media_proxy attempt failed task={} plan={} elapsedMs={} exit={:?} stderrTail={}",
                task_id,
                plan.label,
                r.elapsed_ms,
                r.exit_code,
                r.stderr_tail.chars().take(500).collect::<String>()
            ));
            continue;
        }

        // 验证代理编码、像素格式、时长和末尾可解码性
        let validate_res = validate_proxy_output_probe(
            &part_path,
            probe.duration_sec,
            if plan.mode == "audio_remux" { Some(video.codec_name.as_str()) } else { None },
            plan.mode != "audio_remux",
            audio_idx.is_some(),
        );
        let Ok((proxy_dur, proxy_v_start, out_v_codec, out_pix, out_a_codec, out_w, out_h, _)) = validate_res else {
            remove_part_file(&part_path);
            last_err = validate_res.err().unwrap_or_default();
            last_err_code = "PROXY_VALIDATION_FAILED".to_string();
            logging::warn(&format!("media_proxy validation failed task={} err={}", task_id, last_err));
            continue;
        };

        // 源文件在转换期间是否被外部修改
        let after_meta = match fs::metadata(&source_abs) {
            Ok(m) => m,
            Err(_) => {
                remove_part_file(&part_path);
                fail_proxy_task(&app, &task_id, "PROXY_SOURCE_CHANGED", "原视频在代理生成期间被外部删除或移动，已丢弃代理结果");
                return;
            }
        };
        let (_, after_hash) = source_quick_fingerprint(&source_abs).unwrap_or((0, String::new()));
        if after_meta.len() != probe.source_size_bytes || after_hash != probe.source_quick_hash {
            remove_part_file(&part_path);
            fail_proxy_task(
                &app,
                &task_id,
                "PROXY_SOURCE_CHANGED",
                "原视频在代理生成期间被外部修改（大小或内容指纹变化），已丢弃代理文件以防时间轴错位；请确认源文件稳定后重试。",
            );
            return;
        }

        let proxy_meta = fs::metadata(&part_path).map_err(|e| e.to_string()).ok();
        let Some(pm) = proxy_meta else {
            remove_part_file(&part_path);
            fail_proxy_task(&app, &task_id, "PROXY_STAT_FAILED", "无法读取生成的代理文件信息");
            return;
        };
        let part_len = pm.len();
        let src_v_start = video.start_time.or(probe.start_time);
        let suggested_offset = src_v_start.unwrap_or(0.0) - proxy_v_start;
        let mut manifest = ProxyManifest {
            version: 1,
            project_id: project_id.clone(),
            source_rel_path: source_rel.clone(),
            source_abs_path: source_abs.to_string_lossy().to_string(),
            source_size_bytes: probe.source_size_bytes,
            source_modified_epoch_ms: probe.source_modified_epoch_ms,
            source_quick_hash: probe.source_quick_hash.clone(),
            audio_stream_index: audio_idx.unwrap_or(-1),
            default_audio_stream_index: sel.default_stream_index,
            proxy_rel_path: proxy_rel,
            proxy_file_name: final_name.clone(),
            proxy_mode: plan.mode.clone(),
            video_encoder: plan.encoder.clone(),
            video_codec: out_v_codec,
            pixel_format: out_pix,
            width: out_w,
            height: out_h,
            audio_codec: out_a_codec,
            audio_sample_rate: audio_idx.map(|_| audio_out.1.parse::<u32>().unwrap_or(48000)),
            audio_channels: audio_idx.map(|_| audio_out.2.parse::<u32>().unwrap_or(2)),
            source_duration_sec: probe.duration_sec,
            proxy_duration_sec: proxy_dur,
            source_video_start_time_sec: src_v_start,
            proxy_video_start_time_sec: Some(proxy_v_start),
            suggested_offset_sec: suggested_offset,
            proxy_bytes: part_len,
            proxy_modified_epoch_ms: file_mtime_ms(&pm),
            elapsed_ms: total_t0.elapsed().as_millis() as u64,
            ffmpeg_version: caps.version.clone(),
            hardware_acceleration_used: plan.encoder != "libx264" && plan.encoder != "copy",
            fallback_applied: fallback_used,
            validation: String::new(),
            created_at: logging::now_iso(),
        };
        manifest.validation = format!(
            "ffprobe(codec={},pix_fmt={}) + 时长差 {:.3}s + 末尾帧解码通过",
            manifest.video_codec,
            manifest.pixel_format,
            (proxy_dur - probe.duration_sec).abs()
        );

        // 原子提交门控：与取消互斥，取消先到则绝不发布最终代理与 manifest
        let part_for_commit = part_path.clone();
        let final_for_commit = final_path.clone();
        let manifest_for_commit = manifest.clone();
        let dir_for_scope = out_dir.clone();
        let app_cache_for_commit = paths.cache_dir.clone();
        let pid_for_commit = project_id.clone();
        let app_for_commit = app.clone();
        let committed = st.tasks.commit_if_not_cancelled(&app, &task_id, || {
            fs::rename(&part_for_commit, &final_for_commit)
                .map_err(|e| format!("发布代理文件原子重命名失败：{}", e))?;
            let mpath = proxy_manifest_path(&app_cache_for_commit, &pid_for_commit, manifest_for_commit.audio_stream_index);
            if let Err(e) = store::write_json_atomic(&mpath, &manifest_for_commit) {
                let _ = fs::remove_file(&final_for_commit);
                return Err(e);
            }
            app_for_commit
                .asset_protocol_scope()
                .allow_directory(&dir_for_scope, true)
                .map_err(|e| format!("授权代理文件 asset 协议访问失败：{}", e))?;
            Ok(())
        });

        match committed {
            Ok(true) => {
                remove_superseded_proxies(&out_dir, &final_name);
                logging::info(&format!(
                    "media_proxy committed task={} project={} mode={} encoder={} audioStream={} proxyPath={} proxyBytes={} proxyDuration={:.3} sourceDuration={:.3} offsetHint={:.4} elapsedMs={} fallback={} hw={}",
                    task_id, project_id, plan.mode, plan.encoder, audio_idx.unwrap_or(-1), final_path.display(), part_len,
                    proxy_dur, probe.duration_sec, suggested_offset, manifest.elapsed_ms, fallback_used,
                    manifest.hardware_acceleration_used
                ));
                return;
            }
            Ok(false) => {
                remove_part_file(&part_path);
                cancel_proxy_task(&app, &task_id, "代理生成在发布前被取消，未发布文件");
                return;
            }
            Err(e) => {
                remove_part_file(&part_path);
                let _ = fs::remove_file(&final_path);
                fail_proxy_task(&app, &task_id, "PROXY_COMMIT_FAILED", &format!("代理结果提交失败：{}", e));
                return;
            }
        }
    }

    fail_proxy_task(
        &app,
        &task_id,
        &last_err_code,
        &format!(
            "兼容代理生成失败（视频编码 {} / profile={} / pix_fmt={}，音频 {}）。原因：{}。建议：确认文件未损坏、磁盘空间充足；如为损坏 MP4 请先用其他工具修复封装。",
            video.codec_name,
            video.profile.as_deref().unwrap_or("-"),
            video.pix_fmt.as_deref().unwrap_or("-"),
            sel.codec.as_deref().unwrap_or("无"),
            if last_err.is_empty() { "FFmpeg 多次尝试均失败".to_string() } else { last_err.chars().take(700).collect::<String>() }
        ),
    );
}


fn task_is_cancelling(st: &AppState, task_id: &str) -> bool {
    st.tasks
        .get(task_id)
        .and_then(|arc| arc.lock().ok().map(|g| matches!(g.status, tasks::TaskStatus::Cancelling | tasks::TaskStatus::Cancelled)))
        .unwrap_or(true)
}


fn remove_superseded_proxies(dir: &Path, keep_file_name: &str) {
    // 删除同一项目代理缓存目录中其他旧 proxy_*.mp4（正被旧 video 元素短暂占用则忽略失败，下次自然清理）
    if let Ok(rd) = fs::read_dir(dir) {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if name.starts_with("proxy_") && name.ends_with(".mp4") && !name.contains(".part-") && name != keep_file_name {
                let older_than_120s = entry
                    .metadata()
                    .and_then(|m| m.modified())
                    .ok()
                    .and_then(|t| t.elapsed().ok())
                    .map(|age| age >= Duration::from_secs(120))
                    .unwrap_or(false);
                if older_than_120s {
                    let _ = fs::remove_file(entry.path());
                }
            }
        }
    }
}

fn paths_from_app(_app: &AppHandle) -> store::Paths {
    let app_data = std::env::var("LOCALAPPDATA")
        .map(|s| PathBuf::from(s).join("EnglishShadow"))
        .unwrap_or_else(|_| PathBuf::from("."));
    let settings: crate::model::Settings = store::read_json(&app_data.join("settings.json")).unwrap_or_default();
    let library = settings.library_root.as_deref().map(|s| PathBuf::from(s)).filter(|s| !s.as_os_str().is_empty()).unwrap_or_else(|| app_data.join("Library"));
    store::Paths {
        app_data: app_data.clone(),
        library: library.clone(),
        settings_file: app_data.join("settings.json"),
        layout_file: app_data.join("layout.json"),
        library_file: library.join("library.json"),
        cache_dir: app_data.join("cache"),
        models_dir: app_data.join("models"),
        logs_dir: app_data.join("logs"),
    }
}

fn project_dir_path(paths: &store::Paths, entry: &crate::model::LibraryEntry) -> PathBuf {
    paths.library.join(&entry.rel_path)
}

// ---------------------------------------------------------------------------
// Tauri 命令
// ---------------------------------------------------------------------------

fn load_project_ctx(state: &AppState, project_id: &str) -> Result<(store::Paths, PathBuf, ProjectData), String> {
    let paths = state.paths.lock().map_err(|_| "路径锁损坏".to_string())?.clone();
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, project_id).ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = project_dir_path(&paths, &entry);
    let project = store::read_json::<ProjectData>(&dir.join("project.json")).ok_or_else(|| "项目文件缺失或损坏".to_string())?;
    Ok((paths, dir, project))
}

#[tauri::command]
pub async fn inspect_media_compatibility(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    force_probe: Option<bool>,
    preferred_audio_stream_index: Option<i64>,
) -> CmdResult<MediaInspection> {
    let (paths, dir, project) = load_project_ctx(&state, &project_id)?;
    let source_rel = project.source.video.rel_path.clone();
    let source_abs = safe_project_join(&dir, &source_rel)?;
    let source_exists = source_abs.is_file();
    if !source_exists {
        return Err(format!("原始视频文件不存在或已被移动：{}", source_abs.display()));
    }
    let meta = fs::metadata(&source_abs).map_err(|e| e.to_string())?;
    let size = meta.len();
    let mtime = file_mtime_ms(&meta);
    let (_, quick_hash) = source_quick_fingerprint(&source_abs)?;

    let probe_res = get_or_probe_media(&dir, &source_rel, &source_abs, force_probe.unwrap_or(false));
    let ffmpeg_caps = get_ffmpeg_capabilities();

    let selected_audio = match &probe_res {
        Ok((p, _, _)) => select_audio_stream(p, preferred_audio_stream_index),
        Err(_) => select_audio_stream(
            &MediaProbeData {
                source_rel_path: source_rel.clone(),
                source_abs_path: source_abs.to_string_lossy().to_string(),
                source_size_bytes: size,
                source_modified_epoch_ms: mtime,
                source_quick_hash: quick_hash.clone(),
                format_name: String::new(),
                duration_sec: 0.0,
                size_bytes: size,
                bit_rate: None,
                start_time: None,
                nb_streams: 0,
                nb_audio_streams: 0,
                video: None,
                all_video_streams: Vec::new(),
                audio_streams: Vec::new(),
                rotation_deg: 0.0,
                variable_frame_rate: false,
                moov_at_end: false,
                top_level_boxes: Vec::new(),
                raw_format: Value::Null,
                raw_streams: Value::Array(Vec::new()),
                probed_at: logging::now_iso(),
                probe_elapsed_ms: 0,
            },
            preferred_audio_stream_index,
        ),
    };

    let audio_policy = selected_audio
        .codec
        .as_deref()
        .map(|c| audio_codec_webview_policy(c, selected_audio.profile.as_deref()))
        .unwrap_or(AudioCompatibilityPolicy {
            needs_proxy: false,
            reason: "无音轨，不存在音轨解码兼容问题".to_string(),
        });

    let (mime_hint, v_hint, v_reasons, probe_opt, probe_err, from_cache, probe_ms) = match probe_res {
        Ok((p, cached, ms)) => {
            let vh = p.video.as_ref().map(native_video_hint_for).unwrap_or(("none".to_string(), vec!["无视频流".to_string()]));
            let mh = build_mime_codec_hint(p.video.as_ref(), selected_audio.codec.as_ref().and_then(|_| p.audio_streams.iter().find(|a| Some(a.index) == selected_audio.stream_index)));
            (mh, vh.0, vh.1, Some(p), None, cached, ms)
        }
        Err(e) => (String::from("video/mp4"), "probe_failed".to_string(), vec![e.clone()], None, Some(e), false, 0),
    };

    let audio_idx_for_cache = selected_audio.stream_index.unwrap_or(-1);
    let proxy_cache = inspect_proxy_cache(&paths.cache_dir, &project_id, size, &quick_hash, audio_idx_for_cache);
    if proxy_cache.valid {
        let _ = app.asset_protocol_scope().allow_directory(&proxy_cache_dir(&paths.cache_dir, &project_id), true);
    }

    let recorded_native = store::read_json::<NativePlaybackRecord>(&dir.join(NATIVE_RECORD_REL))
        .filter(|r| r.source_quick_hash == quick_hash && r.source_size_bytes == size);

    let (ts_needs_norm, ts_note) = if let Some(ref p) = probe_opt {
        let fmt_st = p.start_time.unwrap_or(0.0);
        let vid_st = p.video.as_ref().and_then(|v| v.start_time).unwrap_or(0.0);
        if fmt_st.abs() > 0.05 || vid_st.abs() > 0.05 {
            (true, format!("容器 format.start_time={:.3}s、视频流 start_time={:.3}s 非零，原生 Chromium 的 seekable 区间与 currentTime 落点不一致；通过代理重编码统一归零到项目时间基准（0 起算）", fmt_st, vid_st))
        } else {
            (false, format!("起始时间戳接近 0（format={:.3}s, video={:.3}s），原生时间基准可用", fmt_st, vid_st))
        }
    } else {
        (false, "元数据探测失败，未做时间戳起点判定".to_string())
    };

    Ok(MediaInspection {
        project_id: project_id.clone(),
        source_rel_path: source_rel,
        source_abs_path: source_abs.to_string_lossy().to_string(),
        source_exists,
        source_size_bytes: size,
        source_modified_epoch_ms: mtime,
        source_quick_hash: quick_hash,
        probe: probe_opt,
        probe_error: probe_err,
        probe_from_cache: from_cache,
        probe_elapsed_ms: probe_ms,
        selected_audio,
        audio_policy,
        mime_codec_hint: mime_hint,
        native_video_hint: v_hint,
        native_video_hint_reasons: v_reasons,
        timestamp_needs_normalization: ts_needs_norm,
        timestamp_note: ts_note,
        proxy_cache,
        recorded_native,
        ffmpeg: ffmpeg_caps,
    })
}

#[tauri::command]
pub async fn record_native_playback_result(
    state: State<'_, AppState>,
    project_id: String,
    webview_version: String,
    supported: bool,
    outcome: String,
    summary: Value,
) -> CmdResult<()> {
    let (_paths, dir, project) = load_project_ctx(&state, &project_id)?;
    let source_abs = safe_project_join(&dir, &project.source.video.rel_path)?;
    let (_, quick_hash) = source_quick_fingerprint(&source_abs)?;
    let size = fs::metadata(&source_abs).map_err(|e| e.to_string())?.len();
    let record = NativePlaybackRecord {
        source_quick_hash: quick_hash,
        source_size_bytes: size,
        webview_version,
        supported,
        outcome,
        summary,
        updated_at: logging::now_iso(),
    };
    store::write_json_atomic(&dir.join(NATIVE_RECORD_REL), &record)?;
    logging::info(&format!(
        "native_playback_record project={} supported={} outcome={} webview={}",
        project_id, supported, record.outcome, record.webview_version
    ));
    Ok(())
}

#[tauri::command]
pub async fn start_media_proxy_conversion(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    options: Option<StartProxyOptions>,
) -> CmdResult<StartProxyResponse> {
    let opts = options.unwrap_or(StartProxyOptions {
        audio_stream_index: None,
        force: Some(false),
        proxy_mode: Some("auto".to_string()),
        prefer_hardware: Some(false),
    });

    // 前置校验源文件可读且有有效视频流，失败即时返回明确错误（不留挂起任务）
    let (_paths, dir, project) = load_project_ctx(&state, &project_id)?;
    let source_abs = safe_project_join(&dir, &project.source.video.rel_path)?;
    if !source_abs.is_file() {
        return Err(format!("原始视频文件不存在：{}", source_abs.display()));
    }
    let (probe, _, _) = get_or_probe_media(&dir, &project.source.video.rel_path, &source_abs, false)
        .map_err(|e| format!("FFprobe 预检失败，无法生成代理：{}", e))?;
    let sel = select_audio_stream(&probe, opts.audio_stream_index);
    let aid = sel.stream_index.unwrap_or(-1);
    let scope_key = format!("{}|a{}", project_id, aid);
    let total_dur = probe.duration_sec;

    {
        let mut reg = proxy_registry().lock().map_err(|_| "代理注册表锁损坏".to_string())?;
        if let Some(existing_id) = reg.by_scope.get(&scope_key).cloned() {
            let alive = state
                .tasks
                .get(&existing_id)
                .and_then(|arc| arc.lock().ok().map(|g| !g.status.is_terminal()))
                .unwrap_or(false);
            if alive {
                logging::info(&format!("media_proxy 复用进行中的任务 project={} task={} scope={}", project_id, existing_id, scope_key));
                return Ok(StartProxyResponse { task_id: existing_id, already_running: true });
            }
            reg.by_scope.remove(&scope_key);
        }

        let handle = state.tasks.create(
            &app,
            PROXY_TASK_KIND,
            &project_id,
            None,
            Some("H.264/yuv420p + AAC-LC".to_string()),
            total_dur,
            None,
        );
        let task_id = handle.task_id.clone();
        reg.jobs.insert(
            task_id.clone(),
            ProxyJobEntry {
                project_id: project_id.clone(),
                scope_key: scope_key.clone(),
                cancel_flag: Arc::new(AtomicBool::new(false)),
                child: None,
            },
        );
        reg.by_scope.insert(scope_key.clone(), task_id.clone());
        drop(reg);

        let app_clone = app.clone();
        let pid_clone = project_id.clone();
        let tid_clone = task_id.clone();
        let scope_clone = scope_key.clone();
        let mode_log = opts.proxy_mode.clone().unwrap_or_else(|| "auto".to_string());
        let force_log = opts.force.unwrap_or(false);
        logging::info(&format!(
            "start_media_proxy_conversion created task={} project={} audioStream={} proxyMode={} force={}",
            task_id, project_id, aid, mode_log, force_log
        ));
        thread::spawn(move || {
            run_proxy_worker(app_clone, tid_clone, pid_clone, scope_clone, opts);
        });
        return Ok(StartProxyResponse { task_id, already_running: false });
    }
}

#[tauri::command]
pub async fn get_playback_proxy_info(
    app: AppHandle,
    state: State<'_, AppState>,
    project_id: String,
    audio_stream_index: Option<i64>,
) -> CmdResult<PlaybackProxyResult> {
    let (paths, dir, project) = load_project_ctx(&state, &project_id)?;
    let source_abs = safe_project_join(&dir, &project.source.video.rel_path)?;
    if !source_abs.is_file() {
        return Err("原始视频文件不存在，无法核验代理时间基准".to_string());
    }
    let (_, quick_hash) = source_quick_fingerprint(&source_abs)?;
    let size = fs::metadata(&source_abs).map_err(|e| e.to_string())?.len();
    let aid = match audio_stream_index {
        Some(idx) => idx,
        None => {
            let (p, _, _) = get_or_probe_media(&dir, &project.source.video.rel_path, &source_abs, false)
                .map_err(|e| format!("读取默认音轨索引失败：{}", e))?;
            select_audio_stream(&p, None).stream_index.unwrap_or(-1)
        }
    };
    let cache = inspect_proxy_cache(&paths.cache_dir, &project_id, size, &quick_hash, aid);
    if !cache.valid {
        return Err(format!("代理缓存无效：{}", cache.reason));
    }
    let abs = cache.proxy_abs_path.ok_or_else(|| "代理路径缺失".to_string())?;
    let m = cache.manifest.ok_or_else(|| "代理 manifest 缺失".to_string())?;
    let abs_path = PathBuf::from(&abs);
    // 安全断言：代理绝不能与原视频为同一文件
    let canon_src = source_abs.canonicalize().ok();
    let canon_proxy = abs_path.canonicalize().ok();
    if canon_src.is_some() && canon_src == canon_proxy {
        return Err("安全断言失败：代理文件路径与原视频重合".to_string());
    }
    app.asset_protocol_scope()
        .allow_directory(&proxy_cache_dir(&paths.cache_dir, &project_id), true)
        .map_err(|e| format!("授权代理文件访问失败：{}", e))?;
    let project_dur = if m.source_duration_sec > 0.0 { m.source_duration_sec } else { project.source.video.duration_sec };

    Ok(PlaybackProxyResult {
        abs_path: abs,
        rel_path: m.proxy_rel_path.clone(),
        proxy_file_name: m.proxy_file_name.clone(),
        project_duration_sec: project_dur,
        proxy_duration_sec: m.proxy_duration_sec,
        suggested_offset_sec: m.suggested_offset_sec,
        proxy_mode: m.proxy_mode.clone(),
        video_encoder: m.video_encoder.clone(),
        video_codec: m.video_codec.clone(),
        pixel_format: m.pixel_format.clone(),
        elapsed_ms: m.elapsed_ms,
        cache_hit: true,
        manifest: m,
    })
}

#[tauri::command]
pub async fn clear_media_proxy_cache(
    state: State<'_, AppState>,
    project_id: String,
    clear_native_record: Option<bool>,
) -> CmdResult<u64> {
    let (paths, dir, _project) = load_project_ctx(&state, &project_id)?;
    // 仅清理非进行中任务的代理缓存目录文件
    let out_dir = proxy_cache_dir(&paths.cache_dir, &project_id);
    let mut removed = 0u64;
    if let Ok(rd) = fs::read_dir(&out_dir) {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if (name.starts_with("proxy_") && name.ends_with(".mp4")) || name.starts_with("manifest_s") {
                if fs::remove_file(entry.path()).is_ok() {
                    removed += 1;
                }
            }
        }
    }
    if clear_native_record.unwrap_or(false) {
        let _ = fs::remove_file(dir.join(NATIVE_RECORD_REL));
    }
    logging::info(&format!("clear_media_proxy_cache project={} removedFiles={}", project_id, removed));
    Ok(removed)
}

// ---------------------------------------------------------------------------
// 单元测试
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn make_tmp_dir(tag: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("es_media_compat_test_{}_{}_{}", tag, std::process::id(), store::new_id("t")));
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn quick_fingerprint_detects_head_middle_tail_changes() {
        let dir = make_tmp_dir("hash");
        let f = dir.join("a.mp4");
        let mut data = vec![1u8; 4 * 1024 * 1024];
        fs::write(&f, &data).unwrap();
        let (sz1, h1) = source_quick_fingerprint(&f).unwrap();
        let (_, h1b) = source_quick_fingerprint(&f).unwrap();
        assert_eq!(sz1, data.len() as u64);
        assert_eq!(h1, h1b);
        data[2 * 1024 * 1024] = 99; // 修改中点区域
        fs::write(&f, &data).unwrap();
        let (_, h2) = source_quick_fingerprint(&f).unwrap();
        assert_ne!(h1, h2);
        data[1] = 77; // 修改头部
        fs::write(&f, &data).unwrap();
        let (_, h3) = source_quick_fingerprint(&f).unwrap();
        assert_ne!(h2, h3);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn mp4_box_scan_detects_moov_end_and_handles_truncated_headers() {
        let dir = make_tmp_dir("boxes");
        let f = dir.join("m.mp4");
        let make_box = |typ: &[u8; 4], payload: usize| -> Vec<u8> {
            let size = (8 + payload) as u32;
            let mut v = Vec::new();
            v.extend_from_slice(&size.to_be_bytes());
            v.extend_from_slice(typ);
            v.resize(8 + payload, 0);
            v
        };
        let mut normal = make_box(b"ftyp", 16);
        normal.extend(make_box(b"moov", 64));
        normal.extend(make_box(b"mdat", 512));
        fs::write(&f, &normal).unwrap();
        let b1 = scan_mp4_top_level_boxes(&f).unwrap();
        assert!(!is_moov_at_end(&b1));

        let mut moov_end = make_box(b"ftyp", 16);
        moov_end.extend(make_box(b"mdat", 512));
        moov_end.extend(make_box(b"moov", 64));
        fs::write(&f, &moov_end).unwrap();
        let b2 = scan_mp4_top_level_boxes(&f).unwrap();
        assert!(is_moov_at_end(&b2));

        // 损坏极小 box size 不死循环
        let mut bad = make_box(b"ftyp", 8);
        bad.extend_from_slice(&3u32.to_be_bytes());
        bad.extend_from_slice(b"free");
        fs::write(&f, &bad).unwrap();
        let b3 = scan_mp4_top_level_boxes(&f).unwrap();
        assert_eq!(b3.len(), 1);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn attached_pic_excluded_and_default_audio_selection() {
        let mut streams: Vec<Value> = Vec::new();
        streams.push(serde_json::json!({"index":0,"codec_type":"video","codec_name":"mjpeg","width":300,"height":300,"disposition":{"attached_pic":1,"default":0}}));
        streams.push(serde_json::json!({"index":1,"codec_type":"video","codec_name":"hevc","pix_fmt":"yuv420p10le","profile":"Main 10","width":1920,"height":1080,"r_frame_rate":"30/1","avg_frame_rate":"30/1","disposition":{"attached_pic":0,"default":1}}));
        streams.push(serde_json::json!({"index":2,"codec_type":"audio","codec_name":"ac3","channels":6,"sample_rate":"48000","disposition":{"default":0}}));
        streams.push(serde_json::json!({"index":3,"codec_type":"audio","codec_name":"aac","channels":2,"sample_rate":"44100","disposition":{"default":1}}));
        // 用 summarize_stream 构造
        let all: Vec<MediaStreamSummary> = streams.iter().map(summarize_stream).collect();
        let vids: Vec<MediaStreamSummary> = all.iter().filter(|s| s.codec_type == "video" && !s.attached_pic).cloned().collect();
        assert_eq!(vids.len(), 1);
        assert_eq!(vids[0].index, 1);
        assert_eq!(vids[0].bit_depth, Some(10));
        let probe = MediaProbeData {
            source_rel_path: "source/x.mp4".into(), source_abs_path: "x".into(), source_size_bytes: 1, source_modified_epoch_ms: 1, source_quick_hash: "a".into(),
            format_name: "mov,mp4".into(), duration_sec: 10.0, size_bytes: 1, bit_rate: None, start_time: Some(0.0), nb_streams: 4, nb_audio_streams: 2,
            video: Some(vids[0].clone()), all_video_streams: vids, audio_streams: all.into_iter().filter(|s| s.codec_type == "audio").collect(),
            rotation_deg: 0.0, variable_frame_rate: false, moov_at_end: false, top_level_boxes: vec![], raw_format: Value::Null, raw_streams: Value::Array(streams), probed_at: "".into(), probe_elapsed_ms: 1,
        };
        let def_sel = select_audio_stream(&probe, None);
        assert_eq!(def_sel.stream_index, Some(3));
        assert!(def_sel.reason.contains("disposition.default"));
        let user_sel = select_audio_stream(&probe, Some(2));
        assert_eq!(user_sel.stream_index, Some(2));
        assert!(user_sel.is_user_selected_non_default);
    }

    #[test]
    fn audio_policy_flags_risky_codecs_and_allows_aac_lc() {
        for c in ["ac3", "eac3", "flac", "opus", "pcm_s16le", "dts", "truehd"] {
            assert!(audio_codec_webview_policy(c, None).needs_proxy, "{} should need proxy", c);
        }
        assert!(audio_codec_webview_policy("aac", Some("HE-AAC")).needs_proxy);
        assert!(!audio_codec_webview_policy("aac", Some("LC")).needs_proxy);
        assert!(!audio_codec_webview_policy("mp3", None).needs_proxy);
    }

    #[test]
    fn proxy_ffmpeg_args_map_exact_stream_indices_and_safe_format() {
        let plan = ProxyAttemptPlan { mode: "full".into(), encoder: "libx264".into(), filter: Some("scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p".into()), label: "t".into() };
        let video = MediaStreamSummary { index: 2, codec_name: "hevc".into(), width: Some(853), height: Some(481), avg_frame_rate: Some("25/1".into()), ..Default::default() };
        let audio = MediaStreamSummary { index: 5, codec_name: "ac3".into(), channels: Some(6), sample_rate: Some(48000), ..Default::default() };
        let sel = AudioSelection { stream_index: Some(5), audio_ordinal: Some(0), default_stream_index: Some(5), is_user_selected_non_default: false, reason: "".into(), codec: Some("ac3".into()), profile: None, channels: Some(6), sample_rate: Some(48000), language: None, title: None };
        let audio_out = audio_proxy_output_params(&sel, Some(&audio));
        let args = build_proxy_ffmpeg_args(Path::new("C:/in/a.mp4"), Path::new("C:/tmp/p.part.mp4"), 2, Some(5), &plan, &video, &sel, &audio_out);
        let s = args.join(" ");
        assert!(s.contains("-map 0:2 -map 0:5"), "必须按绝对 stream index 映射：{}", s);
        assert!(s.contains("-pix_fmt yuv420p") && s.contains("-tag:v avc1") && s.contains("-c:a aac") && s.contains("aac_low"));
        assert!(s.contains("trunc(iw/2)*2"));
        assert!(s.contains("-movflags +faststart"));

        let remux_plan = ProxyAttemptPlan { mode: "audio_remux".into(), encoder: "copy".into(), filter: None, label: "r".into() };
        let r_args = build_proxy_ffmpeg_args(Path::new("a.mp4"), Path::new("p.mp4"), 2, Some(5), &remux_plan, &video, &sel, &audio_out);
        let rs = r_args.join(" ");
        assert!(rs.contains("-c:v copy") && !rs.contains("-vf"));
    }

    #[test]
    fn proxy_rel_path_security_and_timeout_runner() {
        assert!(is_safe_proxy_rel_path("playback_proxy/prj_a1/proxy_abc_s1.mp4"));
        assert!(!is_safe_proxy_rel_path("playback_proxy/prj_a1/../../source/a.mp4"));
        assert!(!is_safe_proxy_rel_path("cache/playback_proxy/proxy_x.mp4"));
        assert!(!is_safe_proxy_rel_path("source/original.mp4"));
        assert!(!is_safe_proxy_rel_path("C:/evil/proxy.mp4"));

        #[cfg(windows)]
        {
            let mut cmd = Command::new("powershell.exe");
            cmd.args(["-NoProfile", "-Command", "Start-Sleep -Seconds 30"]);
            let t0 = Instant::now();
            let out = run_command_bounded(cmd, Duration::from_millis(400)).unwrap();
            assert!(out.timed_out);
            assert!(t0.elapsed() < Duration::from_secs(10));
        }
    }

    #[test]
    fn filter_chain_uses_tonemap_for_hdr_and_safe_for_sdr() {
        let hdr = MediaStreamSummary { color_transfer: Some("smpte2084".into()), pix_fmt: Some("yuv420p10le".into()), ..Default::default() };
        let chains = filter_chains_for_video(&hdr, true, true);
        assert!(chains[0].contains("tonemap") && chains[0].contains("setparams"));
        assert!(chains.last().unwrap().contains("yuv420p"));
        let sdr = MediaStreamSummary { color_transfer: Some("bt709".into()), pix_fmt: Some("yuv422p10le".into()), ..Default::default() };
        let c2 = filter_chains_for_video(&sdr, true, true);
        assert!(!c2[0].contains("tonemap") && c2[0].contains("yuv420p"));
    }

    #[test]
    fn even_dims_and_rotated_fit_calculations_are_exact() {
        assert_eq!(even_nearest(853), 854);
        assert_eq!(even_nearest(481), 482);
        assert_eq!(fit_even_within(3840, 2160, 1920, 1080), (1920, 1080));
        assert_eq!(fit_even_within(2560, 1440, 1920, 1080), (1920, 1080));
        assert_eq!(fit_even_within(1920, 1080, 1920, 1080), (1920, 1080));
        let rot = MediaStreamSummary { width: Some(1280), height: Some(720), rotation: Some(90.0), ..Default::default() };
        assert_eq!(post_autorotate_dims(&rot), (720, 1280));
        assert_eq!(fit_even_within(720, 1280, 1920, 1080), (608, 1080));
    }
}
