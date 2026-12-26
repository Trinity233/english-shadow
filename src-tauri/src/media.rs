//! 媒体信息探测（ffprobe）与 FFmpeg 工具定位。

use std::path::{Path, PathBuf};
use std::process::Command;

pub struct ProbeResult {
    pub duration_sec: f64,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    pub video_codec: Option<String>,
    pub audio_codec: Option<String>,
    pub audio_sample_rate: Option<u32>,
    pub audio_channels: Option<u32>,
}

/// 定位随应用分发的 FFmpeg 工具。
/// 顺序：环境变量 ES_FFMPEG_DIR → 可执行文件同级 ffmpeg/ → 逐级向上查找 ffmpeg/ 与 .toolchain/ffmpeg/
pub fn resolve_tool(name: &str) -> Option<PathBuf> {
    let exe_name = format!("{}.exe", name);
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Ok(dir) = std::env::var("ES_FFMPEG_DIR") {
        candidates.push(PathBuf::from(dir).join(&exe_name));
    }

    if let Ok(exe) = std::env::current_exe() {
        let mut current = exe.parent().map(|p| p.to_path_buf());
        let mut depth = 0;
        while let Some(dir) = current {
            candidates.push(dir.join("ffmpeg").join(&exe_name));
            candidates.push(dir.join(&exe_name));
            candidates.push(dir.join(".toolchain").join("ffmpeg").join(&exe_name));
            if depth >= 6 {
                break;
            }
            depth += 1;
            current = dir.parent().map(|p| p.to_path_buf());
        }
    }

    for base in [".", "..", "../..", "../../.."] {
        candidates.push(
            PathBuf::from(base)
                .join(".toolchain")
                .join("ffmpeg")
                .join(&exe_name),
        );
    }

    candidates.into_iter().find(|p| p.is_file())
}

fn parse_rate(raw: Option<&str>) -> Option<f64> {
    let raw = raw?;
    if let Some((num, den)) = raw.split_once('/') {
        let num: f64 = num.parse().ok()?;
        let den: f64 = den.parse().ok()?;
        if den == 0.0 {
            return None;
        }
        Some(num / den)
    } else {
        raw.parse().ok()
    }
}

fn as_str(value: &serde_json::Value, key: &str) -> Option<String> {
    value
        .get(key)
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
}

/// 执行 ffprobe 并返回其原始输出。
///
/// 关键点：
/// - 在**全新线程**中执行。文件对话框（rfd/COM）可能改变线程级状态，
///   导致随后派生的子进程出现访问被拒绝（实测：对话框导入后 ffprobe 退出码 5）。
/// - 显式指定子进程工作目录，避免对话框把进程当前目录改成用户所选文件夹。
fn run_ffprobe(exe: &Path, target: &Path) -> Result<std::process::Output, String> {
    let exe_owned = exe.to_path_buf();
    let target_owned = target.to_path_buf();

    let handle = std::thread::spawn(move || {
        let mut cmd = Command::new(&exe_owned);
        cmd.args([
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
        ]);
        if let Some(dir) = exe_owned.parent() {
            cmd.current_dir(dir);
        }
        cmd.arg(&target_owned);
        cmd.output()
    });

    match handle.join() {
        Ok(result) => result.map_err(|e| format!("调用 ffprobe 失败: {}", e)),
        Err(_) => Err("ffprobe 执行线程异常退出".to_string()),
    }
}

pub fn probe(path: &Path) -> Result<ProbeResult, String> {
    let exe = resolve_tool("ffprobe").ok_or_else(|| {
        "未找到 ffprobe.exe：请将 ffmpeg 目录随应用分发，或设置环境变量 ES_FFMPEG_DIR".to_string()
    })?;

    let output = run_ffprobe(&exe, path)?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stdout_head: String = stdout.chars().take(200).collect();
        return Err(format!(
            "ffprobe 无法解析该文件（退出码 {:?}；工具 {}；目标 {}；stderr：{}；stdout：{}）",
            output.status.code(),
            exe.display(),
            path.display(),
            if stderr.is_empty() { "<空>" } else { &stderr },
            if stdout_head.is_empty() { "<空>" } else { &stdout_head }
        ));
    }

    let json: serde_json::Value = serde_json::from_slice(&output.stdout)
        .map_err(|e| format!("ffprobe 输出解析失败: {}", e))?;

    let streams = json
        .get("streams")
        .and_then(|s| s.as_array())
        .cloned()
        .unwrap_or_default();

    let video = streams
        .iter()
        .find(|s| s.get("codec_type").and_then(|c| c.as_str()) == Some("video"))
        .ok_or_else(|| "该文件中没有视频流".to_string())?;

    let audio = streams
        .iter()
        .find(|s| s.get("codec_type").and_then(|c| c.as_str()) == Some("audio"));

    let duration_sec = json
        .get("format")
        .and_then(|f| f.get("duration"))
        .and_then(|d| d.as_str())
        .and_then(|s| s.parse::<f64>().ok())
        .or_else(|| {
            video
                .get("duration")
                .and_then(|d| d.as_str())
                .and_then(|s| s.parse::<f64>().ok())
        })
        .unwrap_or(0.0);

    let width = video.get("width").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
    let height = video.get("height").and_then(|v| v.as_u64()).unwrap_or(0) as u32;

    let fps = parse_rate(video.get("avg_frame_rate").and_then(|v| v.as_str()))
        .or_else(|| parse_rate(video.get("r_frame_rate").and_then(|v| v.as_str())))
        .unwrap_or(0.0);

    Ok(ProbeResult {
        duration_sec,
        width,
        height,
        fps,
        video_codec: as_str(video, "codec_name"),
        audio_codec: audio.and_then(|a| as_str(a, "codec_name")),
        audio_sample_rate: audio
            .and_then(|a| a.get("sample_rate"))
            .and_then(|v| v.as_str())
            .and_then(|s| s.parse::<u32>().ok()),
        audio_channels: audio
            .and_then(|a| a.get("channels"))
            .and_then(|v| v.as_u64())
            .map(|v| v as u32),
    })
}

/// 带重试的探测：应对文件被杀毒软件短暂占用导致的偶发失败。
pub fn probe_with_retry(path: &Path, attempts: u32) -> Result<ProbeResult, String> {
    let total = attempts.max(1);
    let mut last_error = String::new();
    for attempt in 0..total {
        match probe(path) {
            Ok(info) => return Ok(info),
            Err(err) => {
                last_error = err;
                if attempt + 1 < total {
                    std::thread::sleep(std::time::Duration::from_millis(600));
                }
            }
        }
    }
    Err(last_error)
}
