//! 麦克风系统状态（Windows Core Audio 端点级静音/音量/硬件峰值）与独立测试录音。
//!
//! 诊断根因背景：本机 Realtek 麦克风阵列在 Windows 系统层被静音（IAudioEndpointVolume mute=true），
//! WebView2 的 getUserMedia 依然会成功返回流并录出非空 WebM/WAV，但内容是 -70dB 的纯静音。
//! 因此必须在录音前/录音中读取操作系统端点级状态（静音、系统音量）与真实 PCM 峰值，明确提示用户，
//! 并提供用户主动触发的一键取消静音/调节系统输入音量，以及设置中心真实测试录音与试听。

use serde::Serialize;
use tauri::State;

use crate::{logging, AppState, CmdResult};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct MicOsStatus {
    pub available: bool,
    pub name: String,
    pub endpoint_id: String,
    pub muted: bool,
    pub volume_scalar: f64,
    pub volume_db: f64,
    pub meter_peak: f64,
    pub error_message: Option<String>,
    #[serde(default)]
    pub requested_name: Option<String>,
    #[serde(default)]
    pub matched_by: Option<String>,
}

impl MicOsStatus {
    fn unavailable(msg: impl Into<String>) -> Self {
        Self {
            available: false,
            name: String::new(),
            endpoint_id: String::new(),
            muted: false,
            volume_scalar: 0.0,
            volume_db: 0.0,
            meter_peak: 0.0,
            error_message: Some(msg.into()),
            requested_name: None,
            matched_by: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct CaptureEndpointCandidate {
    #[allow(dead_code)]
    endpoint_id: String,
    name: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum EndpointSelection {
    Default,
    Exact(usize),
    FallbackDefault,
}

fn is_default_device_request(device_name: Option<&str>) -> bool {
    match device_name {
        None => true,
        Some(s) => {
            let t = s.trim();
            t.is_empty() || t.eq_ignore_ascii_case("default")
        }
    }
}

/// 仅剥离末尾括号内严格为 xxxx:xxxx 十六进制 VID:PID 的后缀，保留 " (Realtek(R) Audio)" 等正常括号。
fn strip_vid_pid_suffix(s: &str) -> &str {
    let t = s.trim_end();
    if !t.ends_with(')') {
        return t;
    }
    let Some(open) = t.rfind('(') else {
        return t;
    };
    let inner = &t[open + 1..t.len() - 1];
    let mut parts = inner.split(':');
    let (Some(vid), Some(pid), None) = (parts.next(), parts.next(), parts.next()) else {
        return t;
    };
    let is_hex4 = |p: &str| p.len() == 4 && p.bytes().all(|b| b.is_ascii_hexdigit());
    if is_hex4(vid) && is_hex4(pid) {
        t[..open].trim_end()
    } else {
        t
    }
}

fn capture_name_matches(friendly_name: &str, requested: &str) -> bool {
    let f = friendly_name.trim();
    let r = requested.trim();
    if f.is_empty() || r.is_empty() {
        return false;
    }
    f.eq_ignore_ascii_case(r) || f.eq_ignore_ascii_case(strip_vid_pid_suffix(r))
}

fn select_capture_endpoint(
    candidates: &[CaptureEndpointCandidate],
    requested: Option<&str>,
) -> EndpointSelection {
    if is_default_device_request(requested) {
        return EndpointSelection::Default;
    }
    let req = requested.unwrap_or("").trim();
    if let Some(idx) = candidates
        .iter()
        .position(|c| capture_name_matches(&c.name, req))
    {
        EndpointSelection::Exact(idx)
    } else {
        EndpointSelection::FallbackDefault
    }
}

#[cfg(windows)]
fn read_device_friendly_name(device: &windows::Win32::Media::Audio::IMMDevice) -> String {
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::System::Com::StructuredStorage::{PropVariantClear, PROPVARIANT};
    use windows::Win32::System::Com::STGM_READ;

    unsafe {
        if let Ok(store) = device.OpenPropertyStore(STGM_READ) {
            if let Ok(mut pv) = store.GetValue(&PKEY_Device_FriendlyName) {
                let mut name = String::new();
                let vt = pv.Anonymous.Anonymous.vt.0 as u16;
                if vt == 31 {
                    let pwsz = pv.Anonymous.Anonymous.Anonymous.pwszVal;
                    if !pwsz.0.is_null() {
                        name = pwsz.to_string().unwrap_or_default();
                    }
                }
                let _ = PropVariantClear(&mut pv as *mut PROPVARIANT);
                return name;
            }
        }
        String::new()
    }
}

#[cfg(windows)]
fn read_device_id_string(device: &windows::Win32::Media::Audio::IMMDevice) -> String {
    use windows::Win32::System::Com::CoTaskMemFree;
    unsafe {
        if let Ok(id_pw) = device.GetId() {
            if !id_pw.0.is_null() {
                let s = id_pw.to_string().unwrap_or_default();
                CoTaskMemFree(Some(id_pw.0 as *const core::ffi::c_void));
                return s;
            }
        }
        String::new()
    }
}

#[cfg(windows)]
struct ResolvedCaptureEndpoint {
    device: windows::Win32::Media::Audio::IMMDevice,
    requested_name: Option<String>,
    matched_by: &'static str,
    fallback_error: Option<String>,
}

#[cfg(windows)]
unsafe fn resolve_capture_endpoint(
    enumerator: &windows::Win32::Media::Audio::IMMDeviceEnumerator,
    device_name: Option<&str>,
) -> Result<ResolvedCaptureEndpoint, String> {
    use windows::Win32::Media::Audio::{eCapture, eConsole, DEVICE_STATE_ACTIVE};

    if is_default_device_request(device_name) {
        let device = enumerator
            .GetDefaultAudioEndpoint(eCapture, eConsole)
            .map_err(|e| format!("未找到系统默认录音设备：{}", e))?;
        return Ok(ResolvedCaptureEndpoint {
            device,
            requested_name: None,
            matched_by: "default",
            fallback_error: None,
        });
    }

    let req = device_name.unwrap_or("").trim().to_string();
    let collection = enumerator
        .EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE)
        .map_err(|e| format!("枚举系统录音端点失败：{}", e))?;
    let count = collection
        .GetCount()
        .map_err(|e| format!("读取录音端点数量失败：{}", e))?;
    let mut devices = Vec::new();
    let mut candidates = Vec::new();
    for i in 0..count {
        if let Ok(dev) = collection.Item(i) {
            let mut name = read_device_friendly_name(&dev);
            let id = read_device_id_string(&dev);
            if name.is_empty() {
                name = id.clone();
            }
            candidates.push(CaptureEndpointCandidate {
                endpoint_id: id,
                name,
            });
            devices.push(dev);
        }
    }

    match select_capture_endpoint(&candidates, Some(&req)) {
        EndpointSelection::Exact(idx) => Ok(ResolvedCaptureEndpoint {
            device: devices[idx].clone(),
            requested_name: Some(req),
            matched_by: "exact",
            fallback_error: None,
        }),
        _ => {
            let device = enumerator
                .GetDefaultAudioEndpoint(eCapture, eConsole)
                .map_err(|e| format!("未找到系统默认录音设备：{}", e))?;
            Ok(ResolvedCaptureEndpoint {
                device,
                requested_name: Some(req.clone()),
                matched_by: "fallback-default",
                fallback_error: Some(format!(
                    "未在系统中匹配到所选录音端点「{}」，已回退读取系统默认录音端点",
                    req
                )),
            })
        }
    }
}

#[cfg(windows)]
unsafe fn create_capture_enumerator(
) -> Result<windows::Win32::Media::Audio::IMMDeviceEnumerator, String> {
    use windows::Win32::Media::Audio::MMDeviceEnumerator;
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_ALL, COINIT_MULTITHREADED,
    };
    // RPC_E_CHANGED_MODE 等已初始化结果忽略，复用当前线程 COM 套间
    let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    CoCreateInstance(&MMDeviceEnumerator, None::<&windows::core::IUnknown>, CLSCTX_ALL)
        .map_err(|e| format!("创建系统音频设备枚举器失败：{}", e))
}

#[cfg(windows)]
fn endpoint_status_from_device(
    device: &windows::Win32::Media::Audio::IMMDevice,
) -> Result<MicOsStatus, String> {
    use windows::Win32::Media::Audio::Endpoints::{
        IAudioEndpointVolume, IAudioMeterInformation,
    };
    use windows::Win32::System::Com::CLSCTX_ALL;

    unsafe {
        let endpoint_id = read_device_id_string(device);
        let mut name = read_device_friendly_name(device);
        if name.is_empty() {
            name = endpoint_id.clone();
        }
        let vol: IAudioEndpointVolume = device
            .Activate(CLSCTX_ALL, None)
            .map_err(|e| format!("读取麦克风音量控制接口失败：{}", e))?;
        let meter: IAudioMeterInformation = device
            .Activate(CLSCTX_ALL, None)
            .map_err(|e| format!("读取麦克风峰值表接口失败：{}", e))?;

        let muted = vol.GetMute().map(|b| b.as_bool()).unwrap_or(false);
        let scalar = vol.GetMasterVolumeLevelScalar().unwrap_or(0.0);
        let db = vol.GetMasterVolumeLevel().unwrap_or(-96.0);
        let peak = meter.GetPeakValue().unwrap_or(0.0);

        Ok(MicOsStatus {
            available: true,
            name,
            endpoint_id,
            muted,
            volume_scalar: f64::from(scalar),
            volume_db: f64::from(db),
            meter_peak: f64::from(peak),
            error_message: None,
            requested_name: None,
            matched_by: None,
        })
    }
}

#[cfg(windows)]
fn read_os_status(device_name: Option<&str>) -> Result<MicOsStatus, String> {
    unsafe {
        let enumerator = create_capture_enumerator()?;
        let resolved = resolve_capture_endpoint(&enumerator, device_name)?;
        let mut st = endpoint_status_from_device(&resolved.device)?;
        st.requested_name = resolved.requested_name;
        st.matched_by = Some(resolved.matched_by.to_string());
        st.error_message = resolved.fallback_error;
        Ok(st)
    }
}

#[cfg(windows)]
fn apply_os_state(
    muted: Option<bool>,
    volume_scalar: Option<f64>,
    device_name: Option<&str>,
) -> Result<(), String> {
    use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
    use windows::Win32::System::Com::CLSCTX_ALL;

    unsafe {
        let enumerator = create_capture_enumerator()?;
        let resolved = resolve_capture_endpoint(&enumerator, device_name)?;
        let vol: IAudioEndpointVolume = resolved
            .device
            .Activate(CLSCTX_ALL, None)
            .map_err(|e| format!("读取麦克风音量控制接口失败：{}", e))?;
        if let Some(s) = volume_scalar {
            let clamped = s.clamp(0.0, 1.0) as f32;
            vol.SetMasterVolumeLevelScalar(clamped, std::ptr::null())
                .map_err(|e| format!("设置系统麦克风音量失败：{}", e))?;
        }
        if let Some(m) = muted {
            vol.SetMute(m, std::ptr::null())
                .map_err(|e| format!("设置系统麦克风静音状态失败：{}", e))?;
        }
        Ok(())
    }
}

/// 查询所选（或默认）录音端点的静音、音量与硬件实时峰值（真实 Windows Core Audio 读取）。
#[tauri::command]
pub fn get_mic_os_status(device_name: Option<String>) -> MicOsStatus {
    #[cfg(windows)]
    {
        match read_os_status(device_name.as_deref()) {
            Ok(s) => s,
            Err(e) => {
                logging::warn(&format!("mic os status 读取失败：{}", e));
                let mut st = MicOsStatus::unavailable(e);
                st.requested_name = device_name
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(str::to_string);
                st
            }
        }
    }
    #[cfg(not(windows))]
    {
        let mut st = MicOsStatus::unavailable("当前平台不支持 Windows Core Audio 端点状态读取");
        st.requested_name = device_name
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string);
        st
    }
}

/// 用户主动点击时设置所选（或默认）麦克风静音状态 / 系统输入音量（0~1），返回该端点最新状态。
#[tauri::command]
pub fn set_mic_os_state(
    muted: Option<bool>,
    volume_scalar: Option<f64>,
    device_name: Option<String>,
) -> CmdResult<MicOsStatus> {
    #[cfg(windows)]
    {
        if let Some(v) = volume_scalar {
            if !v.is_finite() {
                return Err("系统音量参数无效".to_string());
            }
        }
        apply_os_state(muted, volume_scalar, device_name.as_deref())?;
        let s = read_os_status(device_name.as_deref())
            .map_err(|e| format!("设置后重读状态失败：{}", e))?;
        logging::info(&format!(
            "mic os state 更新 name={} matchedBy={} mute={} volumeScalar={:.3}",
            s.name,
            s.matched_by.as_deref().unwrap_or("-"),
            s.muted,
            s.volume_scalar
        ));
        Ok(s)
    }
    #[cfg(not(windows))]
    {
        let _ = (muted, volume_scalar, device_name);
        Err("当前平台不支持系统端点音量控制".to_string())
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct MicTestRecordingInfo {
    pub wav_path: String,
    pub duration_sec: f64,
    pub sample_rate: u32,
    pub channels: u16,
    pub size_bytes: u64,
    pub peak_abs: f64,
    pub rms: f64,
    pub peak_db: f64,
}

/// 读取 16-bit PCM WAV 的真实峰值、RMS 与时长（按 RIFF chunk 精确解析 fmt / data，兼容 LIST 等附加块）。
pub fn compute_pcm16_wav_stats(path: &std::path::Path) -> Result<(f64, f64, f64, u32, u16), String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut file = std::fs::File::open(path).map_err(|e| format!("打开 WAV 失败：{}", e))?;
    let mut riff = [0u8; 12];
    file.read_exact(&mut riff).map_err(|e| format!("读取 WAV 头失败：{}", e))?;
    if &riff[0..4] != b"RIFF" || &riff[8..12] != b"WAVE" {
        return Err("不是有效的 RIFF/WAVE 文件".to_string());
    }

    let mut channels: u16 = 1;
    let mut sample_rate: u32 = 48000;
    let mut bits_per_sample: u16 = 16;
    let mut audio_format: u16 = 1;
    let mut data_offset = 0u64;
    let mut data_len = 0u64;

    loop {
        let mut hdr = [0u8; 8];
        match file.read_exact(&mut hdr) {
            Ok(_) => {}
            Err(_) => break,
        }
        let size = u32::from_le_bytes([hdr[4], hdr[5], hdr[6], hdr[7]]) as u64;
        let pos = file.stream_position().map_err(|e| e.to_string())?;
        if &hdr[0..4] == b"fmt " && size >= 16 {
            let mut buf = vec![0u8; size as usize];
            file.read_exact(&mut buf).map_err(|e| e.to_string())?;
            audio_format = u16::from_le_bytes([buf[0], buf[1]]);
            channels = u16::from_le_bytes([buf[2], buf[3]]);
            sample_rate = u32::from_le_bytes([buf[4], buf[5], buf[6], buf[7]]);
            bits_per_sample = u16::from_le_bytes([buf[14], buf[15]]);
        } else if &hdr[0..4] == b"data" {
            data_offset = pos;
            data_len = size;
            file.seek(SeekFrom::Current(size as i64)).map_err(|e| e.to_string())?;
        } else {
            file.seek(SeekFrom::Current(size as i64)).map_err(|e| e.to_string())?;
        }
        if size % 2 == 1 {
            let _ = file.seek(SeekFrom::Current(1));
        }
    }

    if data_offset == 0 || data_len == 0 {
        return Err("WAV 缺少有效音频数据块".to_string());
    }
    if audio_format != 1 || bits_per_sample != 16 || channels == 0 || sample_rate == 0 {
        return Err(format!(
            "测试 WAV 格式非预期 PCM16（format={} bits={}）",
            audio_format, bits_per_sample
        ));
    }

    file.seek(SeekFrom::Start(data_offset)).map_err(|e| e.to_string())?;
    let mut remaining = data_len;
    let mut peak = 0.0f64;
    let mut sq = 0.0f64;
    let mut n_samples = 0u64;
    let mut buf = vec![0u8; 65536];
    while remaining > 0 {
        let to_read = remaining.min(buf.len() as u64) as usize;
        file.read_exact(&mut buf[..to_read]).map_err(|e| e.to_string())?;
        for chunk in buf[..to_read].chunks_exact(2) {
            let v = i16::from_le_bytes([chunk[0], chunk[1]]) as f64 / 32768.0;
            let a = v.abs();
            if a > peak {
                peak = a;
            }
            sq += v * v;
            n_samples += 1;
        }
        remaining -= to_read as u64;
    }
    let rms = if n_samples > 0 {
        (sq / n_samples as f64).sqrt()
    } else {
        0.0
    };
    let frames = n_samples / u64::from(channels);
    let duration = frames as f64 / f64::from(sample_rate);
    Ok((peak, rms, duration, sample_rate, channels))
}

/// 设置中心「麦克风测试」专用：把 WebView 录到的真实音频编码转成 48kHz 单声道 WAV 保存在应用缓存目录，
/// 并回读真实 PCM 峰值与时长返回给前端试听与展示。不写入学习片段、不污染用户录音版本列表。
#[tauri::command]
pub async fn save_mic_test_recording(
    state: State<'_, AppState>,
    audio_base64: String,
    format_ext: String,
) -> CmdResult<MicTestRecordingInfo> {
    use base64::Engine;
    if audio_base64.len() > (32 * 1024 * 1024 * 4 / 3 + 16) {
        return Err("测试录音数据超过大小上限".to_string());
    }
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(audio_base64.as_bytes())
        .map_err(|e| format!("测试录音编码无效：{}", e))?;
    if bytes.is_empty() {
        return Err("测试录音为空，请检查麦克风".to_string());
    }

    let cache_root = {
        let paths = state.paths.lock().map_err(|_| "paths 锁损坏".to_string())?;
        paths.cache_dir.join("mic_test")
    };
    std::fs::create_dir_all(&cache_root).map_err(|e| format!("创建测试录音目录失败：{}", e))?;

    let dir_clone = cache_root.clone();
    let rec = tauri::async_runtime::spawn_blocking(move || {
        crate::clips::write_recording_wav(&dir_clone, "test", &[], &bytes, &format_ext)
    })
    .await
    .map_err(|e| format!("测试录音保存线程异常：{}", e))??;

    let wav_abs = cache_root.join(&rec.rel_path);
    let wav_for_stats = wav_abs.clone();
    let (peak, rms, dur, sr, ch) = tauri::async_runtime::spawn_blocking(move || {
        compute_pcm16_wav_stats(&wav_for_stats)
    })
    .await
    .map_err(|e| format!("音频统计线程异常：{}", e))??;

    // 仅清理本模块专用缓存目录中过旧的测试文件（最多保留最近 12 个）
    cleanup_old_mic_tests(&cache_root, 12);

    let peak_db = if peak > 0.0 { 20.0 * peak.log10() } else { -120.0 };
    logging::info(&format!(
        "mic 测试录音完成 path={} dur={:.3}s sr={} ch={} peak={:.5} peakDb={:.1} rms={:.5}",
        wav_abs.display(),
        dur,
        sr,
        ch,
        peak,
        peak_db,
        rms
    ));

    Ok(MicTestRecordingInfo {
        wav_path: wav_abs.to_string_lossy().to_string(),
        duration_sec: (dur * 1000.0).round() / 1000.0,
        sample_rate: sr,
        channels: ch,
        size_bytes: std::fs::metadata(&wav_abs).map(|m| m.len()).unwrap_or(0),
        peak_abs: (peak * 1_000_000.0).round() / 1_000_000.0,
        rms: (rms * 1_000_000.0).round() / 1_000_000.0,
        peak_db: (peak_db * 10.0).round() / 10.0,
    })
}

fn cleanup_old_mic_tests(dir: &std::path::Path, keep: usize) {
    let target = dir.join("recordings").join("test");
    let Ok(entries) = std::fs::read_dir(&target) else {
        return;
    };
    let mut wavs: Vec<(std::time::SystemTime, std::path::PathBuf)> = Vec::new();
    for e in entries.flatten() {
        let p = e.path();
        if p.extension().and_then(|s| s.to_str()) == Some("wav") {
            let mt = e
                .metadata()
                .and_then(|m| m.modified())
                .unwrap_or(std::time::SystemTime::UNIX_EPOCH);
            wavs.push((mt, p));
        }
    }
    if wavs.len() <= keep {
        return;
    }
    wavs.sort_by_key(|(t, _)| *t);
    let remove_n = wavs.len() - keep;
    for (_, p) in wavs.into_iter().take(remove_n) {
        let _ = std::fs::remove_file(p);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pcm16_wav_stats_detects_signal_vs_silence() {
        let dir = std::env::temp_dir().join(format!("es_mic_stats_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();

        // 构造带正弦信号（振幅 0.5）的标准 PCM16 WAV
        let sr: u32 = 48000;
        let n: usize = sr as usize / 2;
        let mut pcm = Vec::with_capacity(n * 2);
        for i in 0..n {
            let t = i as f64 / sr as f64;
            let v = ((2.0 * std::f64::consts::PI * 440.0 * t).sin() * 0.5 * 32767.0) as i16;
            pcm.extend_from_slice(&v.to_le_bytes());
        }
        let mut wav = Vec::new();
        wav.extend_from_slice(b"RIFF");
        wav.extend_from_slice(&(36 + pcm.len() as u32).to_le_bytes());
        wav.extend_from_slice(b"WAVEfmt ");
        wav.extend_from_slice(&16u32.to_le_bytes());
        wav.extend_from_slice(&1u16.to_le_bytes());
        wav.extend_from_slice(&1u16.to_le_bytes());
        wav.extend_from_slice(&sr.to_le_bytes());
        wav.extend_from_slice(&(sr * 2).to_le_bytes());
        wav.extend_from_slice(&2u16.to_le_bytes());
        wav.extend_from_slice(&16u16.to_le_bytes());
        wav.extend_from_slice(b"data");
        wav.extend_from_slice(&(pcm.len() as u32).to_le_bytes());
        wav.extend_from_slice(&pcm);

        let p_sig = dir.join("sig.wav");
        std::fs::write(&p_sig, &wav).unwrap();
        let (peak, rms, dur, srate, ch) = compute_pcm16_wav_stats(&p_sig).unwrap();
        assert!((peak - 0.5).abs() < 0.002);
        assert!((rms - 0.35355).abs() < 0.002);
        assert!((dur - 0.5).abs() < 0.001);
        assert_eq!(srate, 48000);
        assert_eq!(ch, 1);

        // 全零静音必须检出峰值 0
        for b in wav.iter_mut().skip(44) {
            *b = 0;
        }
        let p_sil = dir.join("sil.wav");
        std::fs::write(&p_sil, &wav).unwrap();
        let (peak0, _, _, _, _) = compute_pcm16_wav_stats(&p_sil).unwrap();
        assert!(peak0 < 1e-6);

        let _ = std::fs::remove_file(&p_sig);
        let _ = std::fs::remove_file(&p_sil);
        let _ = std::fs::remove_dir(&dir);
    }

    #[test]
    fn endpoint_name_matching_handles_vid_pid_suffix_only() {
        assert_eq!(
            strip_vid_pid_suffix("麦克风 (CDS.KT USB Audio) (31b2:0111)"),
            "麦克风 (CDS.KT USB Audio)"
        );
        assert_eq!(
            strip_vid_pid_suffix("麦克风阵列 (Realtek(R) Audio)"),
            "麦克风阵列 (Realtek(R) Audio)"
        );
        assert!(capture_name_matches(
            "麦克风 (CDS.KT USB Audio)",
            " 麦克风 (CDS.KT USB Audio) (31b2:0111) "
        ));
        assert!(capture_name_matches(
            "Microphone (USB Audio)",
            "microphone (usb audio)"
        ));
        assert!(!capture_name_matches("Microphone A", "Microphone B"));

        let candidates = vec![
            CaptureEndpointCandidate {
                endpoint_id: "id-a".into(),
                name: "Microphone A".into(),
            },
            CaptureEndpointCandidate {
                endpoint_id: "id-b".into(),
                name: "麦克风 (CDS.KT USB Audio)".into(),
            },
        ];
        assert_eq!(
            select_capture_endpoint(&candidates, Some("麦克风 (CDS.KT USB Audio) (31b2:0111)")),
            EndpointSelection::Exact(1)
        );
        assert_eq!(
            select_capture_endpoint(&candidates, Some("missing-device")),
            EndpointSelection::FallbackDefault
        );
        assert_eq!(
            select_capture_endpoint(&candidates, Some("default")),
            EndpointSelection::Default
        );
        assert_eq!(select_capture_endpoint(&candidates, None), EndpointSelection::Default);
    }

    #[test]
    #[cfg(windows)]
    fn windows_core_audio_reads_real_default_mic() {
        let s = read_os_status(None).expect("should read default Windows capture endpoint");
        assert!(s.available);
        assert!(!s.name.is_empty(), "device friendly name must not be empty");
        assert_eq!(s.matched_by.as_deref(), Some("default"));
        assert!(s.volume_scalar >= 0.0 && s.volume_scalar <= 1.0);
        // 仅打印诊断，不断言当前用户 mute/volume 取值（避免把用户环境状态写死进单测）
        eprintln!(
            "mic os: name={} muted={} vol={:.3} peak={:.4}",
            s.name, s.muted, s.volume_scalar, s.meter_peak
        );
    }

    #[test]
    #[cfg(windows)]
    fn windows_core_audio_matches_selected_capture_endpoint_readonly() {
        use windows::Win32::Media::Audio::{eCapture, DEVICE_STATE_ACTIVE};

        unsafe {
            let enumerator = create_capture_enumerator().expect("enumerator");
            let default_st = read_os_status(None).expect("default status");
            let by_default_kw = read_os_status(Some("default")).expect("keyword default");
            assert_eq!(by_default_kw.endpoint_id, default_st.endpoint_id);
            assert_eq!(by_default_kw.matched_by.as_deref(), Some("default"));

            let collection = enumerator
                .EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE)
                .expect("active endpoints");
            let count = collection.GetCount().expect("endpoint count");
            let mut candidates: Vec<CaptureEndpointCandidate> = Vec::new();
            for i in 0..count {
                if let Ok(dev) = collection.Item(i) {
                    let mut name = read_device_friendly_name(&dev);
                    let endpoint_id = read_device_id_string(&dev);
                    if name.is_empty() {
                        name = endpoint_id.clone();
                    }
                    candidates.push(CaptureEndpointCandidate { endpoint_id, name });
                }
            }

            if let Some(target) = candidates.first() {
                let st = read_os_status(Some(&target.name)).expect("exact endpoint status");
                assert!(st.available);
                assert_eq!(st.endpoint_id, target.endpoint_id);
                assert_eq!(st.matched_by.as_deref(), Some("exact"));
                assert_eq!(st.requested_name.as_deref(), Some(target.name.as_str()));

                let with_vid = format!("{} (31b2:0111)", target.name);
                let st_vid = read_os_status(Some(&with_vid)).expect("vid-suffixed label status");
                assert_eq!(st_vid.endpoint_id, target.endpoint_id);
                assert_eq!(st_vid.matched_by.as_deref(), Some("exact"));
                assert_eq!(st_vid.requested_name.as_deref(), Some(with_vid.as_str()));
            }

            let missing = read_os_status(Some("__nonexistent_es_mic_99999__"))
                .expect("fallback status still readable");
            assert_eq!(missing.matched_by.as_deref(), Some("fallback-default"));
            assert_eq!(missing.endpoint_id, default_st.endpoint_id);
            assert!(missing.error_message.is_some());
        }
    }
}
