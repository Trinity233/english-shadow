//! 真实音频波形峰值计算与磁盘缓存（任务书第八部分 §5：不得用固定图片模拟波形）。
//!
//! - 直接从真实 WAV PCM 采样计算每个时间桶的 min / max / rms，全程流式读取，内存 O(桶数)；
//! - 支持 PCM 16/24/32 位整型、IEEE float32、WAVE_FORMAT_EXTENSIBLE；
//! - 缓存写入 `<project>/audio/peaks/`，键由 (track_kind, 文件大小, mtime, 桶数, 算法版本) 决定：
//!   文件变化自动失效，未变化时重启后秒级命中。

use std::collections::hash_map::DefaultHasher;
use std::fs::File;
use std::hash::{Hash, Hasher};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::store;

#[derive(Clone, Debug)]
pub struct WavHeader {
    pub sample_rate: u32,
    pub channels: u16,
    pub bits_per_sample: u16,
    pub audio_format: u16,
    pub block_align: u16,
    pub data_offset: u64,
    pub data_size: u64,
    pub total_frames: u64,
    pub duration_sec: f64,
}

pub fn parse_wav_header(path: &Path) -> Result<WavHeader, String> {
    let mut f = File::open(path).map_err(|e| format!("打开 WAV 失败 {}: {}", path.display(), e))?;
    let mut head = [0u8; 12];
    f.read_exact(&mut head)
        .map_err(|e| format!("WAV 文件头不完整: {}", e))?;
    if &head[0..4] != b"RIFF" || &head[8..12] != b"WAVE" {
        return Err(format!("不是有效的 RIFF/WAVE 文件：{}", path.display()));
    }

    let mut fmt: Option<(u16, u16, u32, u16, u16)> = None; // (fmt, ch, sr, align, bits)
    let mut data_offset: Option<u64> = None;
    let mut data_size: u64 = 0;

    loop {
        let mut chdr = [0u8; 8];
        match f.read_exact(&mut chdr) {
            Ok(()) => {}
            Err(_) => break,
        }
        let cid = &chdr[0..4];
        let size = u32::from_le_bytes([chdr[4], chdr[5], chdr[6], chdr[7]]) as u64;

        if cid == b"fmt " {
            if size < 16 || size > 1024 * 1024 {
                return Err(format!("WAV fmt chunk 长度异常：{}", size));
            }
            let mut raw = vec![0u8; size as usize];
            f.read_exact(&mut raw).map_err(|e| format!("读取 fmt 失败: {}", e))?;
            let mut af = u16::from_le_bytes([raw[0], raw[1]]);
            let channels = u16::from_le_bytes([raw[2], raw[3]]);
            let sr = u32::from_le_bytes([raw[4], raw[5], raw[6], raw[7]]);
            let align = u16::from_le_bytes([raw[12], raw[13]]);
            let bits = u16::from_le_bytes([raw[14], raw[15]]);
            if af == 0xFFFE {
                if raw.len() < 40 {
                    return Err("WAVE_FORMAT_EXTENSIBLE fmt 长度不足".to_string());
                }
                af = u16::from_le_bytes([raw[24], raw[25]]);
            }
            fmt = Some((af, channels, sr, align, bits));
            if size % 2 == 1 {
                let _ = f.seek(SeekFrom::Current(1));
            }
        } else if cid == b"data" {
            data_offset = Some(f.stream_position().map_err(|e| e.to_string())?);
            data_size = size;
            break;
        } else {
            f.seek(SeekFrom::Current(size as i64 + (size % 2) as i64))
                .map_err(|e| format!("跳过 WAV chunk 失败: {}", e))?;
        }
    }

    let (af, channels, sr, align, bits) = fmt.ok_or_else(|| "WAV 缺少 fmt chunk".to_string())?;
    let data_offset = data_offset.ok_or_else(|| "WAV 缺少 data chunk".to_string())?;
    if af != 1 && af != 3 {
        return Err(format!("不支持的 WAV 编码格式：{}", af));
    }
    if channels == 0 || channels > 32 || sr < 1000 {
        return Err(format!("WAV 参数异常：channels={} sample_rate={}", channels, sr));
    }
    if af == 1 && !matches!(bits, 16 | 24 | 32) {
        return Err(format!("不支持的 PCM 位深：{}", bits));
    }
    if af == 3 && bits != 32 {
        return Err(format!("不支持的浮点位深：{}", bits));
    }
    let expected_align = channels as u32 * (bits as u32 / 8);
    if align as u32 != expected_align || align == 0 {
        return Err(format!("WAV blockAlign 异常：{}，期望 {}", align, expected_align));
    }
    let total_frames = data_size / align as u64;
    Ok(WavHeader {
        sample_rate: sr,
        channels,
        bits_per_sample: bits,
        audio_format: af,
        block_align: align,
        data_offset,
        data_size,
        total_frames,
        duration_sec: total_frames as f64 / sr as f64,
    })
}

fn decode_chunk(raw: &[u8], af: u16, bits: u16, samples: usize) -> Vec<f32> {
    let mut out = Vec::with_capacity(samples);
    match (af, bits) {
        (3, 32) => {
            for i in 0..samples {
                let b = i * 4;
                out.push(f32::from_le_bytes([raw[b], raw[b + 1], raw[b + 2], raw[b + 3]]));
            }
        }
        (1, 16) => {
            for i in 0..samples {
                let b = i * 2;
                let v = i16::from_le_bytes([raw[b], raw[b + 1]]);
                out.push(v as f32 / 32768.0);
            }
        }
        (1, 32) => {
            for i in 0..samples {
                let b = i * 4;
                let v = i32::from_le_bytes([raw[b], raw[b + 1], raw[b + 2], raw[b + 3]]);
                out.push((v as f64 / 2147483648.0) as f32);
            }
        }
        (1, 24) => {
            for i in 0..samples {
                let b = i * 3;
                let u = (raw[b] as i32) | ((raw[b + 1] as i32) << 8) | ((raw[b + 2] as i32) << 16);
                let v = if u & 0x800000 != 0 { u - 0x1000000 } else { u };
                out.push((v as f64 / 8388608.0) as f32);
            }
        }
        _ => {}
    }
    out
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct WaveformData {
    pub rel_path: String,
    pub duration_sec: f64,
    pub sample_rate: u32,
    pub channels: u32,
    pub buckets: usize,
    pub min: Vec<f32>,
    pub max: Vec<f32>,
    pub rms: Vec<f32>,
    pub peak_abs: f32,
    #[serde(default)]
    pub cached: bool,
}

fn round4(v: f32) -> f32 {
    let r = (v * 10000.0).round() / 10000.0;
    if r == 0.0 {
        0.0
    } else {
        r
    }
}

/// 计算真实峰值并读写磁盘缓存。
pub fn peaks_for_file(
    project_dir: &Path,
    rel_path: &str,
    track_kind: &str,
    buckets: usize,
) -> Result<WaveformData, String> {
    if rel_path.contains("..") || Path::new(rel_path).is_absolute() {
        return Err("音频相对路径不合法".to_string());
    }
    let path = project_dir.join(rel_path);
    if !path.is_file() {
        return Err(format!("音频文件不存在：{}", rel_path));
    }

    let meta = std::fs::metadata(&path).map_err(|e| format!("读取音频元数据失败: {}", e))?;
    let file_len = meta.len();
    let mtime_ms = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);

    let buckets = buckets.clamp(64, 8000);
    let mut hasher = DefaultHasher::new();
    ("es-wave-v1", track_kind, rel_path, file_len, mtime_ms, buckets).hash(&mut hasher);
    let cache_key = hasher.finish();
    let cache_dir = project_dir.join("audio").join("peaks");
    let cache_file: PathBuf = cache_dir.join(format!("wave_{:016x}.json", cache_key));

    if let Some(mut cached) = store::read_json::<WaveformData>(&cache_file) {
        if cached.buckets == buckets && cached.min.len() == buckets && cached.max.len() == buckets {
            cached.cached = true;
            return Ok(cached);
        }
    }

    let mut data = compute_peaks(&path, rel_path, buckets)?;
    data.cached = false;
    let _ = store::write_json_atomic(&cache_file, &data);
    Ok(data)
}

fn compute_peaks(path: &Path, rel_path: &str, buckets: usize) -> Result<WaveformData, String> {
    let inf = parse_wav_header(path)?;
    let total_frames = inf.total_frames;
    if total_frames == 0 {
        return Err("音频没有任何采样帧".to_string());
    }
    let buckets = buckets.min(total_frames as usize).max(1);
    let mut mins = vec![f32::INFINITY; buckets];
    let mut maxs = vec![f32::NEG_INFINITY; buckets];
    let mut sq_sums = vec![0.0f64; buckets];
    let mut counts = vec![0u64; buckets];

    let ch = inf.channels as usize;
    let align = inf.block_align as usize;
    let frames_per_read: usize = 8192;
    let read_bytes = frames_per_read * align;
    let mut buf = vec![0u8; read_bytes];

    let mut f = File::open(path).map_err(|e| e.to_string())?;
    f.seek(SeekFrom::Start(inf.data_offset)).map_err(|e| e.to_string())?;

    let mut remaining_bytes = inf.data_size.min(inf.total_frames * align as u64);
    let mut global_frame: u64 = 0;

    while remaining_bytes >= align as u64 {
        let want = (remaining_bytes as usize).min(read_bytes);
        let want = want - (want % align);
        if want == 0 {
            break;
        }
        f.read_exact(&mut buf[..want]).map_err(|e| format!("读取音频数据失败: {}", e))?;
        remaining_bytes -= want as u64;

        let n_frames = want / align;
        let interleaved = decode_chunk(&buf[..want], inf.audio_format, inf.bits_per_sample, n_frames * ch);

        let mut local_f = 0usize;
        while local_f < n_frames {
            let gf = global_frame + local_f as u64;
            if gf >= total_frames {
                break;
            }
            let b = ((gf as u128 * buckets as u128) / total_frames as u128) as usize;
            let b = b.min(buckets - 1);
            let next_start_f = (((b as u128 + 1) * total_frames as u128 + buckets as u128 - 1)
                / buckets as u128) as u64;
            let mut end_local = if next_start_f > global_frame {
                (next_start_f - global_frame) as usize
            } else {
                local_f + 1
            };
            if end_local > n_frames {
                end_local = n_frames;
            }
            if end_local <= local_f {
                end_local = local_f + 1;
            }

            let mut lmin = f32::INFINITY;
            let mut lmax = f32::NEG_INFINITY;
            for idx in (local_f * ch)..(end_local * ch) {
                let v = interleaved[idx];
                if v < lmin {
                    lmin = v;
                }
                if v > lmax {
                    lmax = v;
                }
            }
            let n_samples = ((end_local - local_f) * ch) as u64;
            if mins[b] == f32::INFINITY || lmin < mins[b] {
                mins[b] = lmin;
            }
            if maxs[b] == f32::NEG_INFINITY || lmax > maxs[b] {
                maxs[b] = lmax;
            }
            // 用均方近似桶内能量（桶内样本量很大，mean 与 sum 只差常数；直接累加平方避免大数溢出）
            for idx in (local_f * ch)..(end_local * ch) {
                let v = interleaved[idx] as f64;
                sq_sums[b] += v * v;
            }
            counts[b] += n_samples;

            local_f = end_local;
        }
        global_frame += n_frames as u64;
    }

    let mut out_min = Vec::with_capacity(buckets);
    let mut out_max = Vec::with_capacity(buckets);
    let mut out_rms = Vec::with_capacity(buckets);
    let mut peak_abs: f32 = 0.0;
    let mut last_min = 0.0f32;
    let mut last_max = 0.0f32;
    for b in 0..buckets {
        let (mn, mx, rms) = if counts[b] > 0 {
            let r = (sq_sums[b] / counts[b] as f64).sqrt() as f32;
            (mins[b], maxs[b], r)
        } else {
            (last_min, last_max, 0.0)
        };
        last_min = mn;
        last_max = mx;
        peak_abs = peak_abs.max(mn.abs()).max(mx.abs());
        out_min.push(round4(mn));
        out_max.push(round4(mx));
        out_rms.push((rms * 100000.0).round() as f32 / 100000.0);
    }

    Ok(WaveformData {
        rel_path: rel_path.to_string(),
        duration_sec: inf.duration_sec,
        sample_rate: inf.sample_rate,
        channels: inf.channels as u32,
        buckets,
        min: out_min,
        max: out_max,
        rms: out_rms,
        peak_abs: round4(peak_abs),
        cached: false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn test_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "es-wave-test-{}-{}-{}",
            tag,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_pcm16_wav(path: &Path, sr: u32, ch: u16, samples: &[i16]) {
        let data_bytes = (samples.len() * 2) as u32;
        let align = ch * 2;
        let mut f = File::create(path).unwrap();
        f.write_all(b"RIFF").unwrap();
        f.write_all(&(36 + data_bytes).to_le_bytes()).unwrap();
        f.write_all(b"WAVEfmt ").unwrap();
        f.write_all(&16u32.to_le_bytes()).unwrap();
        f.write_all(&1u16.to_le_bytes()).unwrap();
        f.write_all(&ch.to_le_bytes()).unwrap();
        f.write_all(&sr.to_le_bytes()).unwrap();
        f.write_all(&(sr * align as u32).to_le_bytes()).unwrap();
        f.write_all(&align.to_le_bytes()).unwrap();
        f.write_all(&16u16.to_le_bytes()).unwrap();
        f.write_all(b"data").unwrap();
        f.write_all(&data_bytes.to_le_bytes()).unwrap();
        for s in samples {
            f.write_all(&s.to_le_bytes()).unwrap();
        }
    }

    fn write_f32_with_fact(path: &Path, sr: u32, ch: u16, frames: usize, fill: impl Fn(usize) -> f32) {
        let data_bytes = (frames * ch as usize * 4) as u32;
        let align = ch * 4;
        let mut f = File::create(path).unwrap();
        f.write_all(b"RIFF").unwrap();
        f.write_all(&(48 + data_bytes).to_le_bytes()).unwrap();
        f.write_all(b"WAVEfmt ").unwrap();
        f.write_all(&16u32.to_le_bytes()).unwrap();
        f.write_all(&3u16.to_le_bytes()).unwrap();
        f.write_all(&ch.to_le_bytes()).unwrap();
        f.write_all(&sr.to_le_bytes()).unwrap();
        f.write_all(&(sr * align as u32).to_le_bytes()).unwrap();
        f.write_all(&align.to_le_bytes()).unwrap();
        f.write_all(&32u16.to_le_bytes()).unwrap();
        f.write_all(b"fact").unwrap();
        f.write_all(&4u32.to_le_bytes()).unwrap();
        f.write_all(&(frames as u32).to_le_bytes()).unwrap();
        f.write_all(b"data").unwrap();
        f.write_all(&data_bytes.to_le_bytes()).unwrap();
        for i in 0..frames {
            let v = fill(i);
            for _ in 0..ch {
                f.write_all(&v.to_le_bytes()).unwrap();
            }
        }
    }

    fn cleanup_dir(dir: &Path) {
        for entry in std::fs::read_dir(dir).unwrap() {
            let p = entry.unwrap().path();
            if p.is_dir() {
                for sub in std::fs::read_dir(&p).unwrap() {
                    let _ = std::fs::remove_file(sub.unwrap().path());
                }
                let _ = std::fs::remove_dir(&p);
            } else {
                let _ = std::fs::remove_file(p);
            }
        }
        let _ = std::fs::remove_dir(dir);
    }

    #[test]
    fn waveform_matches_real_signal_position_and_caches() {
        let dir = test_dir("pos");
        let audio_dir = dir.join("audio");
        std::fs::create_dir_all(&audio_dir).unwrap();
        let rel = "audio/test.wav";
        let p = dir.join(rel);

        // 2 秒 @8000Hz 单声道：前半 1 秒全 0 静音，后半 1 秒为 ±0.75 方波
        let mut samples = vec![0i16; 8000];
        for _ in 0..4000 {
            samples.push(24576); // 0.75
            samples.push(-24576);
        }
        write_pcm16_wav(&p, 8000, 1, &samples);

        let w1 = peaks_for_file(&dir, rel, "mixed", 100).unwrap();
        assert!(!w1.cached);
        assert_eq!(w1.buckets, 100);
        assert!((w1.duration_sec - 2.0).abs() < 0.001);
        assert!(w1.max[..48].iter().all(|v| v.abs() < 1e-4), "前半段应为静音");
        assert!(w1.max[52..].iter().all(|v| *v > 0.74), "后半段应为 0.75 振幅");
        assert!(w1.min[52..].iter().all(|v| *v < -0.74));
        assert!(w1.peak_abs > 0.74);

        let w2 = peaks_for_file(&dir, rel, "mixed", 100).unwrap();
        assert!(w2.cached, "第二次应命中磁盘缓存");
        assert_eq!(w1.max, w2.max);

        // 覆盖为全长 0.2 振幅文件后缓存必须失效
        let samples2 = vec![6554i16; 8000];
        write_pcm16_wav(&p, 8000, 1, &samples2);
        std::thread::sleep(std::time::Duration::from_millis(20));
        let w3 = peaks_for_file(&dir, rel, "mixed", 100).unwrap();
        assert!(!w3.cached, "文件改变后不应命中旧缓存");
        assert!(w3.max.iter().all(|v| (*v - 0.2).abs() < 0.01));

        cleanup_dir(&dir);
    }

    #[test]
    fn float32_with_fact_chunk_parses() {
        let dir = test_dir("f32");
        let p = dir.join("f32.wav");
        // 每 96 帧换号（每桶 48 帧）：桶 0 全为 +0.5，桶 2 全为 -0.25
        write_f32_with_fact(&p, 48000, 2, 4800, |i| if (i / 96) % 2 == 0 { 0.5 } else { -0.25 });
        let inf = parse_wav_header(&p).unwrap();
        assert_eq!(inf.channels, 2);
        assert_eq!(inf.audio_format, 3);
        assert_eq!(inf.total_frames, 4800);

        std::fs::create_dir_all(dir.join("audio")).unwrap();
        let rel = "audio/f32.wav";
        std::fs::copy(&p, dir.join(rel)).unwrap();
        let w = peaks_for_file(&dir, rel, "voice", 100).unwrap();
        assert!((w.max[0] - 0.5).abs() < 0.001 && (w.min[0] - 0.5).abs() < 0.001);
        assert!((w.min[2] + 0.25).abs() < 0.001 && (w.max[2] + 0.25).abs() < 0.001);
        cleanup_dir(&dir);
    }

    #[test]
    fn rejects_non_wav_and_traversal() {
        let dir = test_dir("bad");
        let p = dir.join("fake.wav");
        std::fs::write(&p, b"MZ not a wave").unwrap();
        assert!(parse_wav_header(&p).is_err());
        assert!(peaks_for_file(&dir, "../outside.wav", "voice", 100).is_err());
        assert!(peaks_for_file(&dir, "missing.wav", "voice", 100).is_err());
        cleanup_dir(&dir);
    }
}
