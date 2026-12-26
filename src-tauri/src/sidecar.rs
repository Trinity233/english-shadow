//! AI sidecar 进程管理（阶段 2：字幕识别）。
//!
//! 通信协议：stdio 上的 NDJSON（每行一个 JSON 对象），**不监听任何端口**。
//!
//! 生命周期：
//! - 首次需要 AI 能力时启动（懒启动），避免无谓占用内存。
//! - 同一时刻只允许一个任务（任务书：避免同时加载多个大型模型）。
//! - 应用退出时终止进程，不留孤儿进程。
//!
//! 线程模型：
//! - 读线程持续读取 sidecar 的 stdout，把事件（进度/模型状态）转发给前端，
//!   把结果/错误匹配回对应的请求。
//! - 写操作加锁，避免并发请求交错。

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};

use crate::logging;

/// sidecar 向前端推送的事件名。
pub const EVENT_SUBTITLE_PROGRESS: &str = "subtitle://progress";
pub const EVENT_SUBTITLE_MODEL: &str = "subtitle://model";
/// 音源分离独立事件频道（通过 payload 的 task / kind 字段与字幕事件分流，避免互相串扰）。
pub const EVENT_SEPARATION_PROGRESS: &str = "separation://progress";
pub const EVENT_SEPARATION_MODEL: &str = "separation://model";

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelInfo {
    pub id: String,
    pub repo: String,
    pub approx_mb: u32,
    pub label: String,
    pub recommended: bool,
    pub downloaded: bool,
    pub loaded: bool,
}

/// 一次请求的等待句柄：读线程把结果发回这里。
type PendingMap = Arc<Mutex<HashMap<String, Sender<Result<Value, String>>>>>;

pub struct Sidecar {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<std::process::ChildStdin>>,
    pending: PendingMap,
    seq: AtomicU64,
    /// 按任务类别分槽的忙碌锁：字幕识别/ASR 模型下载 与 人声分离 可并行（各自运行在独立子进程中）。
    busy_asr: AtomicBool,
    busy_sep: AtomicBool,
    models_dir: Mutex<String>,
    python_path: Mutex<Option<String>>,
    script_path: Mutex<Option<String>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BusyKind {
    Asr,
    Separation,
}

impl BusyKind {
    fn slot(self) -> &'static str {
        match self {
            BusyKind::Asr => "ASR",
            BusyKind::Separation => "SEPARATION",
        }
    }
}

impl Sidecar {
    pub fn new() -> Self {
        Self {
            child: Mutex::new(None),
            stdin: Mutex::new(None),
            pending: Arc::new(Mutex::new(HashMap::new())),
            seq: AtomicU64::new(1),
            busy_asr: AtomicBool::new(false),
            busy_sep: AtomicBool::new(false),
            models_dir: Mutex::new(String::new()),
            python_path: Mutex::new(None),
            script_path: Mutex::new(None),
        }
    }

    pub fn configure(&self, models_dir: String, python_path: Option<String>, script_path: Option<String>) {
        *self.models_dir.lock().expect("models_dir lock") = models_dir;
        *self.python_path.lock().expect("python_path lock") = python_path;
        *self.script_path.lock().expect("script_path lock") = script_path;
    }

    pub fn is_running(&self) -> bool {
        self.child
            .lock()
            .map(|g| g.is_some())
            .unwrap_or(false)
    }

    pub fn is_busy(&self) -> bool {
        self.busy_asr.load(Ordering::SeqCst) || self.busy_sep.load(Ordering::SeqCst)
    }

    pub fn is_kind_busy(&self, kind: BusyKind) -> bool {
        match kind {
            BusyKind::Asr => self.busy_asr.load(Ordering::SeqCst),
            BusyKind::Separation => self.busy_sep.load(Ordering::SeqCst),
        }
    }

    /// 启动 sidecar（若已在运行则复用）。
    fn ensure_started(&self, app: &AppHandle) -> Result<(), String> {
        let mut child_guard = self.child.lock().map_err(|_| "sidecar 锁已损坏".to_string())?;
        if child_guard.is_some() {
            return Ok(());
        }

        let python = self
            .python_path
            .lock()
            .map_err(|_| "python_path 锁已损坏".to_string())?
            .clone()
            .ok_or_else(|| {
                "未找到 AI 运行时（Python）。请先在设置中安装 AI 运行时。".to_string()
            })?;
        let script = self
            .script_path
            .lock()
            .map_err(|_| "script_path 锁已损坏".to_string())?
            .clone()
            .ok_or_else(|| "未找到 AI sidecar 脚本（ai/sidecar.py）".to_string())?;
        let models_dir = self
            .models_dir
            .lock()
            .map_err(|_| "models_dir 锁已损坏".to_string())?
            .clone();

        let mut cmd = Command::new(&python);
        cmd.arg(&script)
            .env("ES_MODELS_DIR", &models_dir)
            .env("HF_HUB_DISABLE_TELEMETRY", "1")
            .env("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        // 仅在外部未显式指定 HF_ENDPOINT 时注入默认镜像；用户在设置中选择的下载源
        // 会随 ensure_model / transcribe 请求参数下发，无需重启即可生效。
        if std::env::var_os("HF_ENDPOINT").is_none() {
            cmd.env("HF_ENDPOINT", "https://hf-mirror.com");
        }

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            // CREATE_NO_WINDOW：避免弹出控制台窗口
            cmd.creation_flags(0x0800_0000);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("启动 AI sidecar 失败：{}", e))?;

        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "无法获取 sidecar 标准输入".to_string())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "无法获取 sidecar 标准输出".to_string())?;
        let stderr = child
            .stderr
            .take()
            .ok_or_else(|| "无法获取 sidecar 标准错误".to_string())?;

        *child_guard = Some(child);
        *self.stdin.lock().map_err(|_| "stdin 锁已损坏".to_string())? = Some(stdin);

        // 读线程：解析 NDJSON，转发事件与结果
        let pending = Arc::clone(&self.pending);
        let app_handle = app.clone();
        std::thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let line = match line {
                    Ok(l) => l,
                    Err(_) => break,
                };
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let value: Value = match serde_json::from_str(trimmed) {
                    Ok(v) => v,
                    Err(_) => {
                        logging::warn(&format!("sidecar 输出非 JSON：{}", &trimmed[..trimmed.len().min(200)]));
                        continue;
                    }
                };

                let kind = value.get("type").and_then(|v| v.as_str()).unwrap_or("");
                match kind {
                    "event" => {
                        let event = value.get("event").and_then(|v| v.as_str()).unwrap_or("");
                        match event {
                            "progress" => {
                                let task = value.get("task").and_then(|v| v.as_str()).unwrap_or("");
                                if task == "separate" {
                                    if let Some(st) = app_handle.try_state::<crate::AppState>() {
                                        st.tasks.on_sidecar_progress(&app_handle, &value);
                                    }
                                    let _ = app_handle.emit(EVENT_SEPARATION_PROGRESS, &value);
                                } else {
                                    let mut tagged = value.clone();
                                    if let Some(st) = app_handle.try_state::<crate::AppState>() {
                                        if let Ok(mut rt) = st.subtitle_task.lock() {
                                            if let Some(pid) = &rt.running_project_id {
                                                if tagged.get("projectId").and_then(|v| v.as_str()).unwrap_or("").is_empty() {
                                                    tagged["projectId"] = serde_json::json!(pid);
                                                }
                                            }
                                            rt.percent = value.get("percent").and_then(|v| v.as_f64()).unwrap_or(rt.percent);
                                            rt.processed_sec = value.get("processedSec").and_then(|v| v.as_f64()).unwrap_or(rt.processed_sec);
                                            rt.total_sec = value.get("totalSec").and_then(|v| v.as_f64()).unwrap_or(rt.total_sec);
                                            rt.eta_sec = value.get("etaSec").and_then(|v| v.as_f64());
                                        }
                                        st.tasks.on_sidecar_progress(&app_handle, &tagged);
                                    }
                                    let _ = app_handle.emit(EVENT_SUBTITLE_PROGRESS, &tagged);
                                }
                            }
                            "model" => {
                                let kind = value.get("kind").and_then(|v| v.as_str()).unwrap_or("");
                                if kind == "separation" {
                                    let _ = app_handle.emit(EVENT_SEPARATION_MODEL, &value);
                                } else {
                                    let mut tagged = value.clone();
                                    if let Some(st) = app_handle.try_state::<crate::AppState>() {
                                        if let Ok(rt) = st.subtitle_task.lock() {
                                            if let Some(pid) = &rt.running_project_id {
                                                tagged["projectId"] = serde_json::json!(pid);
                                            }
                                        }
                                    }
                                    let _ = app_handle.emit(EVENT_SUBTITLE_MODEL, &tagged);
                                }
                            }
                            "ready" => {
                                logging::info("sidecar ready");
                            }
                            "task_state" => {
                                if let Some(st) = app_handle.try_state::<crate::AppState>() {
                                    st.tasks.on_sidecar_task_state(&app_handle, &value);
                                }
                            }
                            "fatal" => {
                                logging::warn("sidecar 主动退出");
                            }
                            _ => {}
                        }
                    }
                    "result" => {
                        let id = value.get("id").and_then(|v| v.as_str()).unwrap_or("");
                        if let Some(tx) = pending.lock().ok().and_then(|mut m| m.remove(id)) {
                            let result = value.get("result").cloned().unwrap_or(Value::Null);
                            let _ = tx.send(Ok(result));
                        }
                    }
                    "error" => {
                        let id = value.get("id").and_then(|v| v.as_str()).unwrap_or("");
                        let message = value
                            .get("error")
                            .and_then(|e| e.get("message"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("sidecar 返回未知错误")
                            .to_string();
                        let code = value
                            .get("error")
                            .and_then(|e| e.get("code"))
                            .and_then(|v| v.as_str())
                            .unwrap_or("error")
                            .to_string();
                        if let Some(tx) = pending.lock().ok().and_then(|mut m| m.remove(id)) {
                            let _ = tx.send(Err(format!("{}（{}）", message, code)));
                        }
                    }
                    _ => {}
                }
            }
            // sidecar 崩溃或异常退出：清空 pending 发送端，使所有阻塞中的 recv_timeout 立即收到断开错误，
            // 而不是傻等整个超时时间。
            if let Ok(mut m) = pending.lock() {
                m.clear();
            }
            logging::info("sidecar 读线程结束");
        });

        // stderr 线程：仅记录诊断日志
        std::thread::spawn(move || {
            let reader = BufReader::new(stderr);
            for line in reader.lines().flatten() {
                logging::warn(&format!("sidecar stderr: {}", line));
            }
        });

        logging::info(&format!("sidecar started python={}", python));
        Ok(())
    }

    /// 发送请求并等待结果。
    pub fn call(&self, app: &AppHandle, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        self.ensure_started(app)?;

        let id = self.seq.fetch_add(1, Ordering::SeqCst).to_string();
        let (tx, rx) = channel();
        {
            let mut pending = self.pending.lock().map_err(|_| "pending 锁已损坏".to_string())?;
            pending.insert(id.clone(), tx);
        }

        let payload = json!({ "id": id, "method": method, "params": params });
        let params_for_log = payload.get("params").cloned().unwrap_or(Value::Null);
        {
            let mut stdin_guard = self.stdin.lock().map_err(|_| "stdin 锁已损坏".to_string())?;
            let stdin = stdin_guard
                .as_mut()
                .ok_or_else(|| "sidecar 标准输入不可用".to_string())?;
            let line = serde_json::to_string(&payload).map_err(|e| e.to_string())?;
            writeln!(stdin, "{}", line)
                .and_then(|_| stdin.flush())
                .map_err(|e| format!("写入 sidecar 失败：{}", e))?;
        }

        match rx.recv_timeout(timeout) {
            Ok(result) => result,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                if let Ok(mut pending) = self.pending.lock() {
                    pending.remove(&id);
                }
                // 宿主超时绝不能放任 sidecar 子任务继续空跑（孤儿推理会继续占用 100% CPU）：
                // 若请求携带 taskId，立即通知 sidecar 按 taskId 取消该任务。
                if let Some(tid) = params_task_id(&params_for_log) {
                    let _ = self.notify("cancel", json!({ "taskId": tid }));
                }
                Err(format!("AI 任务超时（{} 秒）", timeout.as_secs()))
            }
            Err(_) => Err("sidecar 连接中断".to_string()),
        }
    }

    /// 发送不需要等待结果的请求（如 shutdown）。
    pub fn notify(&self, method: &str, params: Value) -> Result<(), String> {
        let id = self.seq.fetch_add(1, Ordering::SeqCst).to_string();
        let payload = json!({ "id": id, "method": method, "params": params });
        let mut stdin_guard = self.stdin.lock().map_err(|_| "stdin 锁已损坏".to_string())?;
        let stdin = stdin_guard
            .as_mut()
            .ok_or_else(|| "sidecar 标准输入不可用".to_string())?;
        let line = serde_json::to_string(&payload).map_err(|e| e.to_string())?;
        writeln!(stdin, "{}", line)
            .and_then(|_| stdin.flush())
            .map_err(|e| format!("写入 sidecar 失败：{}", e))
    }

    /// 终止 sidecar 进程及其所有子工作进程（asr_worker / separation_worker），不留孤儿进程。
    pub fn shutdown(&self) {
        let _ = self.notify("cancel", json!({}));
        let _ = self.notify("shutdown", json!({}));
        std::thread::sleep(Duration::from_millis(300));
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                #[cfg(windows)]
                {
                    // 终止整个 sidecar 进程树（包含 asr_worker / separation_worker），避免原生推理阻塞导致子进程残留
                    let mut tk = Command::new("taskkill");
                    tk.args(["/PID", &child.id().to_string(), "/T", "/F"]);
                    use std::os::windows::process::CommandExt;
                    tk.creation_flags(0x0800_0000);
                    let _ = tk.output();
                }
                let _ = child.kill();
                let _ = child.wait();
                logging::info("sidecar terminated (tree cleaned)");
            }
        }
        if let Ok(mut guard) = self.stdin.lock() {
            *guard = None;
        }
        if let Ok(mut pending) = self.pending.lock() {
            pending.clear();
        }
    }

    pub fn set_busy_kind(&self, kind: BusyKind, value: bool) {
        match kind {
            BusyKind::Asr => self.busy_asr.store(value, Ordering::SeqCst),
            BusyKind::Separation => self.busy_sep.store(value, Ordering::SeqCst),
        }
    }

    pub fn try_acquire_kind(&self, kind: BusyKind) -> bool {
        match kind {
            BusyKind::Asr => !self.busy_asr.swap(true, Ordering::SeqCst),
            BusyKind::Separation => !self.busy_sep.swap(true, Ordering::SeqCst),
        }
    }

    pub fn release_kind(&self, kind: BusyKind) {
        self.set_busy_kind(kind, false);
    }

    /// RAII 按类别忙碌锁：字幕识别/ASR 下载 与 分离 可并行，同类任务互斥。
    pub fn acquire_kind_busy(&self, kind: BusyKind, app: AppHandle) -> Result<BusyGuard, String> {
        if self.try_acquire_kind(kind) {
            Ok(BusyGuard { app, kind })
        } else {
            Err(format!(
                "{} 类 AI 任务已有任务在进行中，请等待完成或先取消",
                kind.slot()
            ))
        }
    }
}

pub struct BusyGuard {
    app: AppHandle,
    kind: BusyKind,
}

impl Drop for BusyGuard {
    fn drop(&mut self) {
        if let Some(state) = self.app.try_state::<crate::AppState>() {
            state.sidecar.release_kind(self.kind);
        }
    }
}

fn params_task_id(p: &Value) -> Option<&str> {
    p.get("taskId").and_then(|v| v.as_str())
}

/// 从 sidecar 错误格式 `message（code）` 中拆出用户可读消息与结构化错误码。
pub fn parse_sidecar_error(raw: &str) -> (String, String) {
    if let Some(open_idx) = raw.rfind('（') {
        if raw.ends_with('）') {
            let code = &raw[open_idx + '（'.len_utf8()..raw.len() - '）'.len_utf8()];
            if !code.is_empty()
                && code.len() <= 40
                && code.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
            {
                return (raw[..open_idx].to_string(), code.to_string());
            }
        }
    }
    if raw.contains("AI 任务超时") {
        return (raw.to_string(), "timeout".to_string());
    }
    (raw.to_string(), "failed".to_string())
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// 解析 sidecar 返回的模型清单。
pub fn parse_models(value: &Value) -> Vec<ModelInfo> {
    value
        .get("models")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|m| {
                    Some(ModelInfo {
                        id: m.get("id")?.as_str()?.to_string(),
                        repo: m.get("repo")?.as_str()?.to_string(),
                        approx_mb: m.get("approxMb")?.as_u64()? as u32,
                        label: m.get("label")?.as_str()?.to_string(),
                        recommended: m.get("recommended").and_then(|v| v.as_bool()).unwrap_or(false),
                        downloaded: m.get("downloaded").and_then(|v| v.as_bool()).unwrap_or(false),
                        loaded: m.get("loaded").and_then(|v| v.as_bool()).unwrap_or(false),
                    })
                })
                .collect()
        })
        .unwrap_or_default()
}

/// 识别结果中的单条字幕。
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleWord {
    pub start_sec: f64,
    pub end_sec: f64,
    pub text: String,
    #[serde(default)]
    pub probability: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SubtitleCue {
    pub start_sec: f64,
    pub end_sec: f64,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub words: Option<Vec<SubtitleWord>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscribeResult {
    pub language: String,
    #[serde(default)]
    pub language_probability: f64,
    pub duration_sec: f64,
    pub cues: Vec<SubtitleCue>,
    pub cue_count: usize,
    pub word_timestamps: bool,
    pub engine: String,
    pub model: String,
    #[serde(default)]
    pub elapsed_sec: f64,
    #[serde(default)]
    pub device: String,
    #[serde(default)]
    pub compute_type: String,
    #[serde(default)]
    pub max_step_sec: f64,
}

#[cfg(test)]
mod sidecar_err_tests {
    use super::parse_sidecar_error;

    #[test]
    fn parses_structured_sidecar_codes_and_preserves_chinese_parens_in_message() {
        let (m, c) = parse_sidecar_error("模型加载失败（OOM 或路径异常）（resource_error）");
        assert_eq!(m, "模型加载失败（OOM 或路径异常）");
        assert_eq!(c, "resource_error");
        let (m2, c2) = parse_sidecar_error("识别已取消（cancelled）");
        assert_eq!(m2, "识别已取消");
        assert_eq!(c2, "cancelled");
        let (_, c3) = parse_sidecar_error("AI 任务超时（1593 秒）");
        assert_eq!(c3, "timeout");
    }
}
