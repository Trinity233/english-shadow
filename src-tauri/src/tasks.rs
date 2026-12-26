//! 统一后台任务生命周期与取消管理（字幕识别、人声分离、FFmpeg 音频处理、视频导出、模型下载）。
//!
//! 核心保证：
//! - 统一状态机：queued → running → cancelling → cancelled（以及 queued/running 直接 → completed/failed）；
//! - 幂等取消：cancelling 中重复点击直接返回原记录不改时间戳；已终态（completed/cancelled/failed）的任务保持原终态不回滚；
//! - 原子提交竞争保护：`commit_if_not_cancelled` 在单把任务锁内先检查状态再执行落盘/发布闭包，
//!   若取消先到则绝不写入新结果，若提交先完成则后续取消不会把已完成任务改判为 cancelled；
//! - 统一取消命令 `cancel_task` 立即返回（后端不阻塞等待任务结束），后台线程分发到对应工作进程/进程句柄，
//!   并通过 sidecar task_state 事件或子进程退出回调记录精确的 cancelRequestedMs / cancelConfirmedMs。

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager, State};

use crate::logging;
use crate::{store, AppState, CmdResult};

pub const EVENT_TASK_STATE: &str = "task://state";

pub fn now_epoch_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskStatus {
    Queued,
    Running,
    Cancelling,
    Cancelled,
    Completed,
    Failed,
}

impl TaskStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            TaskStatus::Queued => "queued",
            TaskStatus::Running => "running",
            TaskStatus::Cancelling => "cancelling",
            TaskStatus::Cancelled => "cancelled",
            TaskStatus::Completed => "completed",
            TaskStatus::Failed => "failed",
        }
    }

    pub fn is_terminal(self) -> bool {
        matches!(self, TaskStatus::Cancelled | TaskStatus::Completed | TaskStatus::Failed)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BackgroundTaskInfo {
    pub task_id: String,
    pub project_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub segment_id: Option<String>,
    pub kind: String,
    pub status: TaskStatus,
    pub stage: String,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub device: Option<String>,
    #[serde(default)]
    pub compute_type: Option<String>,
    pub percent: f64,
    pub processed_sec: f64,
    pub total_sec: f64,
    #[serde(default)]
    pub eta_sec: Option<f64>,
    pub created_at: String,
    #[serde(default)]
    pub started_at: Option<String>,
    #[serde(default)]
    pub ended_at: Option<String>,
    #[serde(default)]
    pub cancel_requested_at: Option<String>,
    #[serde(default)]
    pub cancel_confirmed_at: Option<String>,
    #[serde(default)]
    pub cancel_requested_ms: Option<i64>,
    #[serde(default)]
    pub cancel_confirmed_ms: Option<i64>,
    #[serde(default)]
    pub ui_click_ms: Option<i64>,
    #[serde(default)]
    pub worker_stop_ms: Option<i64>,
    #[serde(default)]
    pub error_code: Option<String>,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub exit_code: Option<i32>,
}

struct Registry {
    map: HashMap<String, Arc<Mutex<BackgroundTaskInfo>>>,
    order: Vec<String>,
}

#[derive(Clone)]
pub struct TaskHandle {
    pub task_id: String,
    pub info: Arc<Mutex<BackgroundTaskInfo>>,
}

impl TaskHandle {
    pub fn is_cancel_requested(&self) -> bool {
        let st = self.info.lock().map(|g| g.status).unwrap_or(TaskStatus::Cancelled);
        st == TaskStatus::Cancelling || st == TaskStatus::Cancelled
    }
}

pub struct TaskManager {
    inner: Mutex<Registry>,
}

impl Default for TaskManager {
    fn default() -> Self {
        Self::new()
    }
}

impl TaskManager {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(Registry {
                map: HashMap::new(),
                order: Vec::new(),
            }),
        }
    }

    fn emit(&self, app: &AppHandle, info: &BackgroundTaskInfo) {
        let _ = app.emit(EVENT_TASK_STATE, info.clone());
    }

    pub fn get(&self, task_id: &str) -> Option<Arc<Mutex<BackgroundTaskInfo>>> {
        self.inner.lock().ok()?.map.get(task_id).cloned()
    }

    pub fn find_active_by_kind(&self, kind: &str, project_id: Option<&str>) -> Option<String> {
        let guard = self.inner.lock().ok()?;
        for id in guard.order.iter().rev() {
            let Some(arc) = guard.map.get(id) else { continue };
            if let Ok(g) = arc.lock() {
                if g.kind == kind
                    && (project_id.is_none() || g.project_id == project_id.unwrap_or(""))
                    && !g.status.is_terminal()
                {
                    return Some(g.task_id.clone());
                }
            }
        }
        None
    }

    pub fn create(
        &self,
        app: &AppHandle,
        kind: &str,
        project_id: &str,
        segment_id: Option<String>,
        model: Option<String>,
        total_sec: f64,
        explicit_id: Option<&str>,
    ) -> TaskHandle {
        let mut reg = match self.inner.lock() {
            Ok(g) => g,
            Err(e) => e.into_inner(),
        };
        let task_id = match explicit_id {
            Some(id) if !reg.map.contains_key(id) => id.to_string(),
            _ => format!("task_{}", store::new_id("t").trim_start_matches("t_")),
        };
        let now = logging::now_iso();
        let info = BackgroundTaskInfo {
            task_id: task_id.clone(),
            project_id: project_id.to_string(),
            segment_id,
            kind: kind.to_string(),
            status: TaskStatus::Queued,
            stage: "queued".to_string(),
            model,
            device: None,
            compute_type: None,
            percent: 0.0,
            processed_sec: 0.0,
            total_sec,
            eta_sec: None,
            created_at: now,
            started_at: None,
            ended_at: None,
            cancel_requested_at: None,
            cancel_confirmed_at: None,
            cancel_requested_ms: None,
            cancel_confirmed_ms: None,
            ui_click_ms: None,
            worker_stop_ms: None,
            error_code: None,
            message: Some("任务已排队".to_string()),
            exit_code: None,
        };
        let arc = Arc::new(Mutex::new(info.clone()));
        reg.map.insert(task_id.clone(), Arc::clone(&arc));
        reg.order.push(task_id.clone());
        // 限制注册表规模（仅内存记录，上限 200 条）
        while reg.order.len() > 200 {
            if let Some(old) = reg.order.first().cloned() {
                reg.order.remove(0);
                reg.map.remove(&old);
            } else {
                break;
            }
        }
        drop(reg);
        self.emit(app, &info);
        TaskHandle {
            task_id,
            info: arc,
        }
    }

    pub fn try_start(&self, app: &AppHandle, task_id: &str) -> Result<(), String> {
        let arc = self.get(task_id).ok_or_else(|| format!("任务不存在：{}", task_id))?;
        let info = {
            let mut g = arc.lock().map_err(|_| "任务锁损坏".to_string())?;
            if g.status != TaskStatus::Queued && g.status != TaskStatus::Running {
                return Err(format!("任务在启动前已进入 {} 状态，不再执行", g.status.as_str()));
            }
            g.status = TaskStatus::Running;
            g.started_at = Some(logging::now_iso());
            g.stage = "starting".to_string();
            g.message = Some("任务开始运行".to_string());
            g.clone()
        };
        self.emit(app, &info);
        Ok(())
    }

    pub fn set_stage(
        &self,
        app: &AppHandle,
        task_id: &str,
        stage: &str,
        message: Option<String>,
        model: Option<String>,
        device: Option<String>,
        compute_type: Option<String>,
    ) {
        let Some(arc) = self.get(task_id) else { return };
        let info = {
            let Ok(mut g) = arc.lock() else { return };
            if g.status.is_terminal() {
                return;
            }
            g.stage = stage.to_string();
            if let Some(m) = message {
                g.message = Some(m);
            }
            if model.is_some() {
                g.model = model;
            }
            if device.is_some() {
                g.device = device;
            }
            if compute_type.is_some() {
                g.compute_type = compute_type;
            }
            g.clone()
        };
        self.emit(app, &info);
    }

    /// 供纯 Rust FFmpeg 子进程任务（如 MP4 兼容代理转码）直接写入进度与 ETA。
    pub fn update_progress(
        &self,
        app: &AppHandle,
        task_id: &str,
        percent: f64,
        processed_sec: f64,
        total_sec: f64,
        eta_sec: Option<f64>,
        stage: &str,
        message: Option<String>,
    ) {
        let Some(arc) = self.get(task_id) else { return };
        let info = {
            let Ok(mut g) = arc.lock() else { return };
            if g.status.is_terminal() || g.status == TaskStatus::Cancelling {
                return;
            }
            g.status = TaskStatus::Running;
            g.percent = percent.clamp(0.0, 100.0);
            g.processed_sec = processed_sec;
            if total_sec > 0.0 {
                g.total_sec = total_sec;
            }
            g.eta_sec = eta_sec;
            g.stage = stage.to_string();
            if message.is_some() {
                g.message = message;
            }
            g.clone()
        };
        self.emit(app, &info);
    }

    pub fn on_sidecar_progress(&self, app: &AppHandle, v: &Value) {
        let Some(task_id) = v.get("taskId").and_then(|x| x.as_str()) else { return };
        let Some(arc) = self.get(task_id) else { return };
        let info = {
            let Ok(mut g) = arc.lock() else { return };
            if g.status.is_terminal() {
                return;
            }
            if let Some(p) = v.get("percent").and_then(|x| x.as_f64()) {
                g.percent = p;
            }
            if let Some(p) = v.get("processedSec").and_then(|x| x.as_f64()) {
                g.processed_sec = p;
            }
            if let Some(t) = v.get("totalSec").and_then(|x| x.as_f64()) {
                g.total_sec = t;
            }
            g.eta_sec = v.get("etaSec").and_then(|x| x.as_f64()).or(g.eta_sec);
            if let Some(st) = v.get("stage").and_then(|x| x.as_str()).or_else(|| v.get("phase").and_then(|x| x.as_str())) {
                g.stage = st.to_string();
            }
            if let Some(d) = v.get("device").and_then(|x| x.as_str()) {
                g.device = Some(d.to_string());
            }
            if let Some(ct) = v.get("computeType").and_then(|x| x.as_str()) {
                g.compute_type = Some(ct.to_string());
            }
            g.clone()
        };
        self.emit(app, &info);
    }

    pub fn on_sidecar_task_state(&self, app: &AppHandle, v: &Value) {
        let Some(task_id) = v.get("taskId").and_then(|x| x.as_str()) else { return };
        let state = v.get("state").and_then(|x| x.as_str()).unwrap_or("");
        match state {
            "cancelling" => {
                if let Some(arc) = self.get(task_id) {
                    let info = {
                        let Ok(mut g) = arc.lock() else { return };
                        if g.status.is_terminal() || g.status == TaskStatus::Cancelling {
                            return;
                        }
                        g.status = TaskStatus::Cancelling;
                        g.stage = "cancelling".to_string();
                        if g.cancel_requested_ms.is_none() {
                            g.cancel_requested_ms = Some(now_epoch_ms());
                            g.cancel_requested_at = Some(logging::now_iso());
                        }
                        g.message = Some("正在取消任务…".to_string());
                        g.clone()
                    };
                    self.emit(app, &info);
                }
            }
            "cancelled" => {
                self.confirm_cancelled(app, task_id, Some("任务已取消，未发布未完成结果".to_string()), None);
            }
            "failed" => {
                let code = v
                    .get("errorCode")
                    .and_then(|x| x.as_str())
                    .unwrap_or("failed")
                    .to_string();
                let msg = v
                    .get("errorMessage")
                    .and_then(|x| x.as_str())
                    .unwrap_or("后台任务失败")
                    .to_string();
                self.mark_failed(app, task_id, &code, &msg, v.get("workerExitCode").and_then(|x| x.as_i64()).map(|x| x as i32));
            }
            "completed" => {
                self.mark_completed(app, task_id, None, None);
            }
            _ => {}
        }
    }

    /// 统一取消入口（幂等、非阻塞）：立即把状态置为 cancelling 并向前端广播，随后在后台线程分发底层取消信号。
    pub fn request_cancel(
        &self,
        app: &AppHandle,
        task_id: &str,
        ui_click_ms: Option<i64>,
    ) -> Result<BackgroundTaskInfo, String> {
        let arc = self.get(task_id).ok_or_else(|| format!("找不到后台任务：{}", task_id))?;
        let (info_snapshot, dispatch) = {
            let mut g = arc.lock().map_err(|_| "任务锁损坏".to_string())?;
            if g.status.is_terminal() {
                logging::info(&format!(
                    "task={} project={} kind={} cancel 忽略：任务已处于终态 {}（幂等/不回滚）",
                    g.task_id, g.project_id, g.kind, g.status.as_str()
                ));
                return Ok(g.clone());
            }
            if g.status == TaskStatus::Cancelling {
                return Ok(g.clone());
            }
            let now_ms = now_epoch_ms();
            g.status = TaskStatus::Cancelling;
            g.stage = "cancelling".to_string();
            g.cancel_requested_ms = Some(now_ms);
            g.cancel_requested_at = Some(logging::now_iso());
            g.ui_click_ms = ui_click_ms;
            g.message = Some("正在取消任务…".to_string());
            (g.clone(), (g.kind.clone(), g.task_id.clone()))
        };
        self.emit(app, &info_snapshot);

        let ui_to_backend_ms = ui_click_ms.map(|t| now_epoch_ms() - t);
        logging::info(&format!(
            "task={} project={} kind={} state=cancelling cancelRequestedMs={} uiToBackendMs={:?}",
            info_snapshot.task_id,
            info_snapshot.project_id,
            info_snapshot.kind,
            info_snapshot.cancel_requested_ms.unwrap_or(0),
            ui_to_backend_ms
        ));

        let kind = dispatch.0.clone();
        let tid = dispatch.1.clone();

        match kind.as_str() {
            "export" => {
                // FFmpeg 导出：直接置 cancel_flag 并终止 FFmpeg 子进程，立即生效（无需经 sidecar）
                let requested = crate::export7::request_cancel_export_by_task_id(app, &tid);
                logging::info(&format!("task={} export cancel dispatch immediate={}", tid, requested));
            }
            "media_proxy" => {
                let requested = crate::media_compat::request_cancel_media_proxy_by_task_id(app, &tid);
                logging::info(&format!("task={} media_proxy cancel dispatch immediate={}", tid, requested));
            }
            "ffmpeg_audio" => {
                // 纯 Rust FFmpeg 音频提取任务：TaskHandle 的取消检查循环在 50ms 内杀子进程（无需额外分发）
            }
            _ => {
                // transcribe / separate / ensure_model / ensure_separation_model：后台线程调用 sidecar cancel，
                // 不阻塞 cancel_task 返回，同时记录 sidecar 确认收到取消请求的精确 RTT。
                let sidecar_clone_handle = app.clone();
                std::thread::spawn(move || {
                    let t0 = now_epoch_ms();
                    let st = sidecar_clone_handle.state::<AppState>();
                    let r = st.sidecar.call(
                        &sidecar_clone_handle,
                        "cancel",
                        serde_json::json!({ "taskId": tid }),
                        Duration::from_secs(4),
                    );
                    let rtt = now_epoch_ms() - t0;
                    logging::info(&format!(
                        "task={} sidecar cancel ack rttMs={} resultOk={} detail={:?}",
                        tid,
                        rtt,
                        r.is_ok(),
                        r.as_ref().err().map(|s| s.chars().take(120).collect::<String>())
                    ));
                });
            }
        }

        Ok(info_snapshot)
    }

    pub fn confirm_cancelled(&self, app: &AppHandle, task_id: &str, message: Option<String>, exit_code: Option<i32>) -> bool {
        let Some(arc) = self.get(task_id) else { return false };
        let info = {
            let Ok(mut g) = arc.lock() else { return false };
            if g.status == TaskStatus::Completed || g.status == TaskStatus::Failed {
                // 已完成或已失败的任务绝不改判为 cancelled（完成/取消竞争保护）
                return false;
            }
            if g.status == TaskStatus::Cancelled {
                return false;
            }
            let now_ms = now_epoch_ms();
            g.status = TaskStatus::Cancelled;
            g.stage = "cancelled".to_string();
            g.ended_at = Some(logging::now_iso());
            g.cancel_confirmed_ms = Some(now_ms);
            g.cancel_confirmed_at = g.ended_at.clone();
            if let (Some(req_ms), Some(conf_ms)) = (g.cancel_requested_ms, g.cancel_confirmed_ms) {
                g.worker_stop_ms = Some((conf_ms - req_ms).max(0));
            }
            if message.is_some() {
                g.message = message;
            }
            if exit_code.is_some() {
                g.exit_code = exit_code;
            }
            g.clone()
        };
        self.emit(app, &info);
        logging::info(&format!(
            "task={} project={} segment={} kind={} state=cancelled stage={} model={:?} device={:?} computeType={:?} startedAt={:?} endedAt={:?} cancelRequestedMs={:?} cancelConfirmedMs={:?} workerStopMs={:?} exitCode={:?} errorCode=-",
            info.task_id, info.project_id, info.segment_id.as_deref().unwrap_or("-"), info.kind,
            info.stage, info.model, info.device, info.compute_type, info.started_at, info.ended_at,
            info.cancel_requested_ms, info.cancel_confirmed_ms, info.worker_stop_ms, info.exit_code
        ));
        true
    }

    pub fn mark_failed(&self, app: &AppHandle, task_id: &str, error_code: &str, message: &str, exit_code: Option<i32>) -> bool {
        let Some(arc) = self.get(task_id) else { return false };
        let info = {
            let Ok(mut g) = arc.lock() else { return false };
            if g.status.is_terminal() {
                return false;
            }
            g.status = TaskStatus::Failed;
            g.ended_at = Some(logging::now_iso());
            g.error_code = Some(error_code.to_string());
            g.message = Some(message.to_string());
            if exit_code.is_some() {
                g.exit_code = exit_code;
            }
            g.clone()
        };
        self.emit(app, &info);
        logging::warn(&format!(
            "task={} project={} kind={} state=failed stage={} model={:?} device={:?} errorCode={} exitCode={:?} err={}",
            info.task_id, info.project_id, info.kind, info.stage, info.model, info.device, error_code, info.exit_code,
            message.chars().take(240).collect::<String>()
        ));
        true
    }

    pub fn mark_completed(&self, app: &AppHandle, task_id: &str, message: Option<String>, exit_code: Option<i32>) -> bool {
        let Some(arc) = self.get(task_id) else { return false };
        let info = {
            let Ok(mut g) = arc.lock() else { return false };
            if g.status.is_terminal() {
                return false;
            }
            g.status = TaskStatus::Completed;
            g.percent = 100.0;
            g.stage = "done".to_string();
            g.ended_at = Some(logging::now_iso());
            if message.is_some() {
                g.message = message;
            }
            if exit_code.is_some() {
                g.exit_code = exit_code;
            }
            g.clone()
        };
        self.emit(app, &info);
        logging::info(&format!(
            "task={} project={} kind={} state=completed stage=done startedAt={:?} endedAt={:?} exitCode={:?}",
            info.task_id, info.project_id, info.kind, info.started_at, info.ended_at, info.exit_code
        ));
        true
    }

    /// 原子提交门控：与 `request_cancel` 互斥，在同一任务锁内完成「检查取消状态 → 落盘/发布结果 → 置 completed」。
    /// 返回 Ok(true) 表示已提交成功；Ok(false) 表示任务已被取消、闭包未执行（调用方不得写入结果）。
    pub fn commit_if_not_cancelled<F>(
        &self,
        app: &AppHandle,
        task_id: &str,
        commit: F,
    ) -> Result<bool, String>
    where
        F: FnOnce() -> Result<(), String>,
    {
        let arc = self.get(task_id).ok_or_else(|| format!("任务不存在：{}", task_id))?;
        let mut g = arc.lock().map_err(|_| "任务锁损坏".to_string())?;
        if g.status == TaskStatus::Cancelling || g.status == TaskStatus::Cancelled {
            drop(g);
            self.confirm_cancelled(app, task_id, Some("任务已取消，未写入/发布未完成结果".to_string()), None);
            return Ok(false);
        }
        if g.status == TaskStatus::Completed {
            return Ok(false);
        }
        match commit() {
            Ok(()) => {
                g.status = TaskStatus::Completed;
                g.percent = 100.0;
                g.stage = "done".to_string();
                g.ended_at = Some(logging::now_iso());
                g.message = Some("任务完成并已写入结果".to_string());
                let snap = g.clone();
                drop(g);
                self.emit(app, &snap);
                logging::info(&format!(
                    "task={} project={} kind={} state=completed endedAt={} committed=true",
                    snap.task_id, snap.project_id, snap.kind, snap.ended_at.as_deref().unwrap_or("")
                ));
                Ok(true)
            }
            Err(e) => {
                let msg = if e.starts_with("CANCELLED:") {
                    drop(g);
                    self.confirm_cancelled(app, task_id, Some(e.clone()), None);
                    return Err(e);
                } else {
                    g.status = TaskStatus::Failed;
                    g.stage = "commit".to_string();
                    g.error_code = Some("commit_failed".to_string());
                    g.message = Some(e.clone());
                    g.ended_at = Some(logging::now_iso());
                    g.clone()
                };
                drop(g);
                self.emit(app, &msg);
                Err(e)
            }
        }
    }

    /// 同步导出模块（export7 自管理 FFmpeg 进程）的进度与终态，纳入统一任务状态机视图。
    pub fn sync_export(&self, app: &AppHandle, st: &Value) {
        let Some(task_id) = st.get("taskId").and_then(|x| x.as_str()) else { return };
        if self.get(task_id).is_none() {
            return;
        }
        let status_str = st.get("status").and_then(|x| x.as_str()).unwrap_or("running");
        match status_str {
            "cancelled" => {
                self.confirm_cancelled(app, task_id, st.get("message").and_then(|x| x.as_str()).map(|s| s.to_string()), None);
            }
            "done" => {
                self.mark_completed(app, task_id, st.get("message").and_then(|x| x.as_str()).map(|s| s.to_string()), Some(0));
            }
            "error" => {
                let msg = st.get("message").and_then(|x| x.as_str()).unwrap_or("导出失败");
                self.mark_failed(app, task_id, "export_error", msg, None);
            }
            _ => {
                let Some(arc) = self.get(task_id) else { return };
                let info = {
                    let Ok(mut g) = arc.lock() else { return };
                    if g.status.is_terminal() || g.status == TaskStatus::Cancelling {
                        return;
                    }
                    g.status = TaskStatus::Running;
                    if let Some(p) = st.get("percent").and_then(|x| x.as_f64()) {
                        g.percent = p;
                    }
                    if let Some(p) = st.get("processedSec").and_then(|x| x.as_f64()) {
                        g.processed_sec = p;
                    }
                    if let Some(t) = st.get("durationSec").and_then(|x| x.as_f64()) {
                        g.total_sec = t;
                    }
                    g.eta_sec = st.get("etaSec").and_then(|x| x.as_f64());
                    g.stage = "export".to_string();
                    if st.get("message").and_then(|x| x.as_str()).is_some() {
                        g.message = st.get("message").and_then(|x| x.as_str()).map(|s| s.to_string());
                    }
                    g.clone()
                };
                self.emit(app, &info);
            }
        }
    }

    pub fn list(&self, project_id: Option<&str>) -> Vec<BackgroundTaskInfo> {
        let Ok(reg) = self.inner.lock() else { return Vec::new() };
        let mut out = Vec::new();
        for id in reg.order.iter().rev() {
            if let Some(arc) = reg.map.get(id) {
                if let Ok(g) = arc.lock() {
                    if project_id.map(|p| g.project_id == p).unwrap_or(true) {
                        out.push(g.clone());
                    }
                }
            }
        }
        out
    }
}

#[tauri::command]
pub fn cancel_task(
    app: AppHandle,
    state: State<AppState>,
    task_id: String,
    ui_click_ms: Option<i64>,
) -> CmdResult<BackgroundTaskInfo> {
    state
        .tasks
        .request_cancel(&app, &task_id, ui_click_ms)
}

#[tauri::command]
pub fn list_background_tasks(
    state: State<AppState>,
    project_id: Option<String>,
) -> Vec<BackgroundTaskInfo> {
    state.tasks.list(project_id.as_deref())
}

#[cfg(test)]
mod task_state_tests {
    use super::TaskStatus;

    #[test]
    fn lifecycle_terminal_and_cancel_eligibility_rules() {
        let non_terminal_cancellable = [TaskStatus::Queued, TaskStatus::Running];
        let not_cancellable = [TaskStatus::Cancelling, TaskStatus::Cancelled, TaskStatus::Completed, TaskStatus::Failed];
        for s in non_terminal_cancellable {
            assert!(!s.is_terminal());
            assert_ne!(s, TaskStatus::Cancelling);
        }
        for s in not_cancellable {
            let can_start_new_cancel = !s.is_terminal() && s != TaskStatus::Cancelling;
            assert!(!can_start_new_cancel, "cancelling 与终态不得重复发起取消转换");
        }
        assert!(TaskStatus::Completed.is_terminal());
        assert!(TaskStatus::Cancelled.is_terminal());
        assert!(TaskStatus::Failed.is_terminal());
    }
}
