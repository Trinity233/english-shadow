//! MpvPlayerService：English Shadow 正式 libmpv 播放引擎（单一实例、HWND/wid 专用子窗口嵌入）。
//!
//! 核心约束落实：
//! - 绝不把 Tauri 主窗口 HWND 传给 `wid`；使用主线程创建的 `WS_CHILD | WS_CLIPSIBLINGS` 专用子窗口；
//! - `input-default-bindings=no`、`input-vo-keyboard=no`、`cursor-autohide=no`（光标由应用 `cursorController` 统一管理）；
//! - `hwdec=auto` 优先硬解（禁 `auto-unsafe`），`hwdec-software-fallback=yes` 自动软解回退；`ao` 留空（WASAPI）；
//! - `time-pos` 为唯一时钟：事件线程 50ms 周期定时读取（约 20Hz `mpv://clock`）+ 离散事件立即推送 `mpv://state`；
//! - 命令携带 `generation`/`seq` 防乱序；`stop` 同步确认 `path` 清空以释放文件句柄；
//! - 销毁顺序：停事件线程 join → `mpv_terminate_destroy` → 主线程销毁子 HWND。

use crate::mpv_ffi::{
    cstr_opt, err_text, HandleAddr, MpvApi, MpvEndFile, MpvEventProperty, MPV_END_FILE_REASON_EOF,
    MPV_END_FILE_REASON_ERROR, MPV_END_FILE_REASON_QUIT, MPV_END_FILE_REASON_STOP, MPV_EVENT_AUDIO_RECONFIG, MPV_EVENT_END_FILE,
    MPV_EVENT_FILE_LOADED, MPV_EVENT_LOG_MESSAGE, MPV_EVENT_PLAYBACK_RESTART, MPV_EVENT_PROPERTY_CHANGE,
    MPV_EVENT_SEEK, MPV_EVENT_SHUTDOWN, MPV_EVENT_VIDEO_RECONFIG, MPV_FORMAT_DOUBLE, MPV_FORMAT_FLAG,
    MPV_FORMAT_STRING,
};
use serde::{Deserialize, Serialize};
use std::cell::Cell;
use std::collections::VecDeque;
use std::ffi::{c_char, c_int, c_void};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Condvar, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow};

// ---------------------------------------------------------------------------
// Win32 FFI
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Default, Debug, Serialize)]
pub struct RectWin {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

#[repr(C)]
struct PointWin {
    x: i32,
    y: i32,
}

#[repr(C)]
struct MonitorInfoW {
    cb_size: u32,
    rc_monitor: RectWin,
    rc_work: RectWin,
    dw_flags: u32,
}

#[repr(C)]
struct WndClassExW {
    cb_size: u32,
    style: u32,
    lpfn_wnd_proc: Option<unsafe extern "system" fn(isize, u32, usize, isize) -> isize>,
    cb_cls_extra: i32,
    cb_wnd_extra: i32,
    h_instance: isize,
    h_icon: isize,
    h_cursor: *mut c_void,
    hbr_background: isize,
    lpsz_menu_name: *const u16,
    lpsz_class_name: *const u16,
    h_icon_sm: isize,
}

#[repr(C)]
struct GuiThreadInfo {
    cb_size: u32,
    flags: u32,
    hwnd_active: isize,
    hwnd_focus: isize,
    hwnd_capture: isize,
    hwnd_menu_owner: isize,
    hwnd_move_size: isize,
    hwnd_caret: isize,
    rc_caret: RectWin,
}

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> isize;
}

#[link(name = "user32")]
extern "system" {
    fn PostMessageW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> i32;
    fn RegisterClassExW(wcx: *const WndClassExW) -> u16;
    fn CreateWindowExW(ex_style: u32, class_name: *const u16, window_name: *const u16, style: u32, x: i32, y: i32, width: i32, height: i32, parent: isize, menu: isize, instance: isize, param: *mut c_void) -> isize;
    fn DestroyWindow(hwnd: isize) -> i32;
    fn SetWindowPos(hwnd: isize, after: isize, x: i32, y: i32, cx: i32, cy: i32, flags: u32) -> i32;
    fn GetWindowRect(hwnd: isize, rect: *mut RectWin) -> i32;
    fn ScreenToClient(hwnd: isize, pt: *mut PointWin) -> i32;
    fn SetWindowLongPtrW(hwnd: isize, index: i32, new_long: isize) -> isize;
    fn CallWindowProcW(prev: isize, hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
    fn DefWindowProcW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
    fn EnumChildWindows(parent: isize, cb: unsafe extern "system" fn(isize, isize) -> i32, lparam: isize) -> i32;
    fn GetClassNameW(hwnd: isize, buf: *mut u16, max_count: i32) -> i32;
    fn IsWindowVisible(hwnd: isize) -> i32;
    fn IsWindow(hwnd: isize) -> i32;
    fn GetParent(hwnd: isize) -> isize;
    fn GetGUIThreadInfo(id_thread: u32, info: *mut GuiThreadInfo) -> i32;
    fn GetForegroundWindow() -> isize;
    fn LoadCursorW(instance: isize, name: *const u16) -> *mut c_void;
    fn SetCursor(cursor: *mut c_void) -> *mut c_void;
    fn MonitorFromWindow(hwnd: isize, flags: u32) -> isize;
    fn GetMonitorInfoW(hmon: isize, info: *mut MonitorInfoW) -> i32;
}

const WS_CHILD: u32 = 0x4000_0000;
const WS_CLIPSIBLINGS: u32 = 0x0200_0000;
const GWLP_WNDPROC: i32 = -4;
const MA_NOACTIVATE: isize = 3;
const WM_MOUSEACTIVATE: u32 = 0x0021;
const WM_SETCURSOR: u32 = 0x0020;
const WM_MOUSEMOVE: u32 = 0x0200;
const WM_LBUTTONDOWN: u32 = 0x0201;
const WM_LBUTTONDBLCLK: u32 = 0x0203;
const SWP_NOACTIVATE: u32 = 0x0010;
const SWP_SHOWWINDOW: u32 = 0x0040;
const SWP_HIDEWINDOW: u32 = 0x0080;
const IDC_ARROW: *const u16 = 32512usize as *const u16;

fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
}
fn wide_null(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

thread_local! {
    static IN_HOOK: Cell<bool> = const { Cell::new(false) };
}
static PREV_PROC: OnceLock<Mutex<Option<(isize, isize)>>> = OnceLock::new();
static GLOBAL_APP: OnceLock<AppHandle> = OnceLock::new();
static SERVICE_GLOBAL: OnceLock<Arc<MpvPlayerService>> = OnceLock::new();
static NATIVE_CURSOR_HIDDEN: AtomicBool = AtomicBool::new(false);

fn prev_proc_lock() -> &'static Mutex<Option<(isize, isize)>> {
    PREV_PROC.get_or_init(|| Mutex::new(None))
}

unsafe extern "system" fn outer_child_proc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    let already = IN_HOOK.with(|c| {
        let v = c.get();
        c.set(true);
        v
    });
    if already {
        return unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) };
    }
    let r = outer_child_proc_inner(hwnd, msg, wparam, lparam);
    IN_HOOK.with(|c| c.set(false));
    r
}

unsafe fn outer_child_proc_inner(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    match msg {
        WM_MOUSEACTIVATE => return MA_NOACTIVATE,
        WM_SETCURSOR => {
            let hidden = NATIVE_CURSOR_HIDDEN.load(Ordering::SeqCst);
            if hidden {
                SetCursor(std::ptr::null_mut());
            } else {
                SetCursor(LoadCursorW(0, IDC_ARROW));
            }
            return 1;
        }
        WM_MOUSEMOVE => {
            if NATIVE_CURSOR_HIDDEN.load(Ordering::SeqCst) {
                NATIVE_CURSOR_HIDDEN.store(false, Ordering::SeqCst);
                SetCursor(LoadCursorW(0, IDC_ARROW));
            }
            emit_native_pointer("move", hwnd);
        }
        WM_LBUTTONDOWN => {
            if NATIVE_CURSOR_HIDDEN.load(Ordering::SeqCst) {
                NATIVE_CURSOR_HIDDEN.store(false, Ordering::SeqCst);
                SetCursor(LoadCursorW(0, IDC_ARROW));
            }
            emit_native_pointer("down", hwnd);
        }
        WM_LBUTTONDBLCLK => {
            if let Some(app) = GLOBAL_APP.get() {
                let _ = app.emit("mpv://video-dblclick", serde_json::json!({}));
            }
            return 0;
        }
        _ => {}
    }
    let prev = prev_proc_lock().lock().ok().and_then(|g| g.map(|(_, p)| p));
    if let Some(p) = prev {
        CallWindowProcW(p, hwnd, msg, wparam, lparam)
    } else {
        DefWindowProcW(hwnd, msg, wparam, lparam)
    }
}

fn emit_native_pointer(kind: &str, hwnd: isize) {
    if kind == "move" {
        // 静态节流：20Hz 上限即可满足光标唤醒
        static LAST_MOVE_EMIT: AtomicI64 = AtomicI64::new(0);
        let now = now_ms();
        if now - LAST_MOVE_EMIT.load(Ordering::SeqCst) < 45 {
            return;
        }
        LAST_MOVE_EMIT.store(now, Ordering::SeqCst);
    }
    if let Some(app) = GLOBAL_APP.get() {
        let mut r = RectWin::default();
        unsafe { GetWindowRect(hwnd, &mut r) };
        let _ = app.emit(
            "mpv://pointer",
            serde_json::json!({ "kind": kind, "wallMs": now_ms(), "rect": { "left": r.left, "top": r.top, "width": r.right - r.left, "height": r.bottom - r.top } }),
        );
    }
}

unsafe extern "system" fn base_child_proc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn install_outer_hook(child_hwnd: isize) {
    if child_hwnd == 0 || unsafe { IsWindow(child_hwnd) } == 0 {
        return;
    }
    unsafe {
        let cur = SetWindowLongPtrW(child_hwnd, GWLP_WNDPROC, outer_child_proc as *const () as usize as isize);
        let self_addr = outer_child_proc as *const () as usize as isize;
        if cur != 0 && cur != self_addr {
            if let Ok(mut g) = prev_proc_lock().lock() {
                let need_update = match *g {
                    None => true,
                    Some((h, old_p)) => h != child_hwnd || (old_p != self_addr && old_p != cur),
                };
                // 若 cur 为 0 或自钩忽略；只记录非自身的 prev，且避免用自地址覆盖
                if need_update && cur != self_addr {
                    *g = Some((child_hwnd, cur));
                }
            }
        }
    }
}

fn create_video_child(main_hwnd: isize) -> Result<isize, String> {
    unsafe {
        let class_name = wide_null("ESMpvPlayerChildWnd");
        let hinst = GetModuleHandleW(std::ptr::null());
        let wcx = WndClassExW {
            cb_size: std::mem::size_of::<WndClassExW>() as u32,
            style: 0x0001 | 0x0002 | 0x0008, // CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS
            lpfn_wnd_proc: Some(base_child_proc),
            cb_cls_extra: 0,
            cb_wnd_extra: 0,
            h_instance: hinst,
            h_icon: 0,
            h_cursor: LoadCursorW(0, IDC_ARROW),
            hbr_background: 0,
            lpsz_menu_name: std::ptr::null(),
            lpsz_class_name: class_name.as_ptr(),
            h_icon_sm: 0,
        };
        RegisterClassExW(&wcx);
        let hwnd = CreateWindowExW(
            0,
            class_name.as_ptr(),
            wide_null("es-libmpv-video-child").as_ptr(),
            WS_CHILD | WS_CLIPSIBLINGS,
            0,
            0,
            800,
            450,
            main_hwnd,
            0,
            hinst,
            std::ptr::null_mut(),
        );
        if hwnd == 0 {
            return Err("CreateWindowExW 创建 libmpv 专用子窗口失败".to_string());
        }
        Ok(hwnd)
    }
}

unsafe extern "system" fn enum_wv_cb(hwnd: isize, lparam: isize) -> i32 {
    let vec = &mut *(lparam as *mut Vec<isize>);
    let mut buf = [0u16; 128];
    let n = GetClassNameW(hwnd, buf.as_mut_ptr(), 128);
    if n > 0 {
        let cls = String::from_utf16_lossy(&buf[..n as usize]);
        if cls.starts_with("Chrome_WidgetWin_") && IsWindowVisible(hwnd) != 0 {
            vec.push(hwnd);
        }
    }
    1
}
fn find_webview_hwnd(main_hwnd: isize) -> isize {
    let mut list: Vec<isize> = Vec::new();
    unsafe { EnumChildWindows(main_hwnd, enum_wv_cb, &mut list as *mut Vec<isize> as isize) };
    list.first().copied().unwrap_or(0)
}
fn is_descendant_or_self(hwnd: isize, ancestor: isize) -> bool {
    if hwnd == 0 || ancestor == 0 {
        return false;
    }
    let mut cur = hwnd;
    for _ in 0..16 {
        if cur == ancestor {
            return true;
        }
        let p = unsafe { GetParent(cur) };
        if p == 0 || p == cur {
            break;
        }
        cur = p;
    }
    false
}

// ---------------------------------------------------------------------------
// 数据结构
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct MpvTrackInfo {
    pub id: i64,
    pub kind: String,
    pub ff_index: Option<i64>,
    pub lang: String,
    pub title: String,
    pub codec: String,
    pub image: bool,
}

#[derive(Default, Debug)]
pub struct SharedInner {
    pub mpv_version: String,
    pub ffmpeg_version: String,
    pub time_pos: f64,
    pub duration: f64,
    pub paused: bool,
    pub seeking: bool,
    pub mute: bool,
    pub speed: f64,
    pub hwdec_current: String,
    pub video_codec: String,
    pub video_pix_fmt: String,
    pub video_w: i64,
    pub video_h: i64,
    pub container_fps: f64,
    pub aid: String,
    pub sid: String,
    pub audio_channels: String,
    pub audio_out_channels: String,
    pub audio_format: String,
    pub audio_rate: i64,
    pub file_loaded_count: u64,
    pub end_file_count: u64,
    pub end_file_reason: Option<i32>,
    pub end_file_error: Option<i32>,
    pub playback_restart_count: u64,
    pub time_emit_count: u64,
    pub last_error: Option<String>,
    pub current_file_path: String,
    pub tracks: Vec<MpvTrackInfo>,
    pub key_logs: VecDeque<String>,
}

pub struct MpvPlayerService {
    pub api: Mutex<Option<Arc<MpvApi>>>,
    pub mpv: Mutex<Option<HandleAddr>>,
    pub child_hwnd: AtomicI64,
    pub main_hwnd: AtomicI64,
    pub generation: AtomicU64,
    pub last_route_seq: AtomicU64,
    pub state_seq: AtomicU64,
    pub cmd_lock: Mutex<()>,
    pub cv_lock: Mutex<u64>,
    pub cv: Condvar,
    pub event_stop: AtomicBool,
    pub event_handle: Mutex<Option<thread::JoinHandle<()>>>,
    pub shared: Mutex<SharedInner>,
    pub last_css_rect: Mutex<Option<CssRect>>,
    pub user_visible: AtomicBool,
    pub dll_path: Mutex<String>,
    pub shutting_down: AtomicBool,
}

#[derive(Clone, Deserialize, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CssRect {
    pub left: f64,
    pub top: f64,
    pub width: f64,
    pub height: f64,
    pub inner_width: f64,
    pub inner_height: f64,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MpvRectInfo {
    pub actual_screen_left: i32,
    pub actual_screen_top: i32,
    pub actual_width: i32,
    pub actual_height: i32,
    pub expected_screen_left: i32,
    pub expected_screen_top: i32,
    pub expected_width: i32,
    pub expected_height: i32,
    pub position_error_px: i32,
    pub size_error_px: i32,
    pub is_visible: bool,
    pub is_fullscreen: bool,
    pub child_is_descendant_of_main: bool,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MpvInitInfo {
    pub mpv_version: String,
    pub ffmpeg_version: String,
    pub client_api_version: u64,
    pub dll_path: String,
    pub child_hwnd: i64,
    pub main_hwnd: i64,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MpvClockPayload {
    pub generation: u64,
    pub seq: u64,
    pub time_pos: f64,
    pub duration: f64,
    pub paused: bool,
    pub seeking: bool,
    pub speed: f64,
    pub source: &'static str,
    pub emit_wall_ms: i64,
}

#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct MpvStateSnapshot {
    pub generation: u64,
    pub seq: u64,
    pub event: String,
    pub time_pos: f64,
    pub duration: f64,
    pub paused: bool,
    pub seeking: bool,
    pub mute: bool,
    pub speed: f64,
    pub aid: String,
    pub sid: String,
    pub sub_visibility: bool,
    pub audio_channels: String,
    pub audio_out_channels: String,
    pub audio_format: String,
    pub audio_rate: i64,
    pub hwdec_current: String,
    pub video_codec: String,
    pub video_pix_fmt: String,
    pub video_w: i64,
    pub video_h: i64,
    pub file_loaded_count: u64,
    pub end_file_count: u64,
    pub end_file_reason: Option<i32>,
    pub end_file_error: Option<i32>,
    pub playback_restart_count: u64,
    pub frame_drop_count: Option<i64>,
    pub decoder_frame_drop_count: Option<i64>,
    pub time_emit_count: u64,
    pub last_error: Option<String>,
    pub current_file_path: String,
    pub tracks: Vec<MpvTrackInfo>,
    pub mpv_version: String,
    pub child_hwnd: i64,
    pub child_rect: RectWin,
    pub child_is_descendant_of_main: bool,
    pub focus_inside_main_window: bool,
    pub focus_is_video_child: bool,
    pub is_foreground_window: bool,
    pub cursor_hidden_native: bool,
    pub input_default_bindings: String,
    pub emit_wall_ms: i64,
}

fn get_mpv(state: &MpvPlayerService) -> Result<(Arc<MpvApi>, HandleAddr), String> {
    let api = state.api.lock().map_err(|_| "api lock".to_string())?.clone().ok_or_else(|| "libmpv 尚未初始化".to_string())?;
    let mpv = state.mpv.lock().map_err(|_| "mpv lock".to_string())?.ok_or_else(|| "libmpv 尚未初始化".to_string())?;
    Ok((api, mpv))
}

fn read_tracks(api: &MpvApi, mpv: HandleAddr) -> Vec<MpvTrackInfo> {
    let count = mpv.get_i64(api, "track-list/count").unwrap_or(0).min(64);
    let mut out = Vec::new();
    for i in 0..count {
        let base = format!("track-list/{}", i);
        let id = mpv.get_i64(api, &format!("{}/id", base)).unwrap_or(-1);
        let kind = mpv.get_str(api, &format!("{}/type", base)).unwrap_or_default();
        let ff_index = mpv.get_i64(api, &format!("{}/ff-index", base));
        let lang = mpv.get_str(api, &format!("{}/lang", base)).unwrap_or_default();
        let title = mpv.get_str(api, &format!("{}/title", base)).unwrap_or_default();
        let codec = mpv.get_str(api, &format!("{}/codec", base)).unwrap_or_default();
        let image = mpv.get_flag(api, &format!("{}/image", base)).unwrap_or_else(|| {
            matches!(mpv.get_str(api, &format!("{}/image", base)).as_deref(), Some("yes") | Some("1") | Some("true"))
        });
        if id >= 0 && !kind.is_empty() {
            out.push(MpvTrackInfo { id, kind, ff_index, lang, title, codec, image });
        }
    }
    out
}

fn refresh_derived_props(api: &MpvApi, mpv: HandleAddr, sh: &mut SharedInner) {
    sh.hwdec_current = mpv.get_str(api, "hwdec-current").unwrap_or_else(|| "unknown".to_string());
    sh.video_codec = mpv.get_str(api, "video-codec").unwrap_or_default();
    sh.video_pix_fmt = mpv.get_str(api, "video-params/pixelformat").unwrap_or_default();
    sh.video_w = mpv.get_i64(api, "video-params/w").unwrap_or(0);
    sh.video_h = mpv.get_i64(api, "video-params/h").unwrap_or(0);
    sh.container_fps = mpv.get_double(api, "container-fps").unwrap_or(0.0);
    sh.aid = mpv.get_str(api, "aid").unwrap_or_else(|| "unknown".to_string());
    sh.sid = mpv.get_str(api, "sid").unwrap_or_else(|| "no".to_string());
    sh.audio_channels = mpv.get_str(api, "audio-params/hr-channels").unwrap_or_default();
    sh.audio_out_channels = mpv.get_str(api, "audio-out-params/hr-channels").unwrap_or_default();
    sh.audio_format = mpv.get_str(api, "audio-out-params/format").or_else(|| mpv.get_str(api, "audio-params/format")).unwrap_or_default();
    sh.audio_rate = mpv.get_i64(api, "audio-out-params/samplerate").or_else(|| mpv.get_i64(api, "audio-params/sample-rate")).unwrap_or(0);
    if let Some(d) = mpv.get_double(api, "duration") {
        if d > 0.0 {
            sh.duration = d;
        }
    }
    sh.tracks = read_tracks(api, mpv);
    if let Some(m) = mpv.get_flag(api, "mute") {
        sh.mute = m;
    }
    if let Some(s) = mpv.get_double(api, "speed") {
        sh.speed = s;
    }
}

fn build_snapshot(service: &MpvPlayerService, event: &str) -> MpvStateSnapshot {
    let (
        mut time_pos, mut duration, mut paused, mut seeking, mut speed, mute, mut aid, audio_channels,
        mut audio_out_channels, audio_format, audio_rate, mut hwdec_current, video_codec, video_pix_fmt,
        video_w, video_h, file_loaded_count, end_file_count, end_file_reason, end_file_error,
        playback_restart_count, time_emit_count, last_error, current_file_path, tracks, mpv_version,
    ) = {
        match service.shared.lock() {
            Ok(s) => (
                s.time_pos, s.duration, s.paused, s.seeking, s.speed, s.mute, s.aid.clone(),
                s.audio_channels.clone(), s.audio_out_channels.clone(), s.audio_format.clone(),
                s.audio_rate, s.hwdec_current.clone(), s.video_codec.clone(), s.video_pix_fmt.clone(),
                s.video_w, s.video_h, s.file_loaded_count, s.end_file_count, s.end_file_reason,
                s.end_file_error, s.playback_restart_count, s.time_emit_count, s.last_error.clone(),
                s.current_file_path.clone(), s.tracks.clone(), s.mpv_version.clone(),
            ),
            Err(_) => (
                0.0, 0.0, true, false, 1.0, false, "auto".into(), "".into(), "".into(), "".into(), 0,
                "".into(), "".into(), "".into(), 0, 0, 0, 0, None, None, 0, 0, None, "".into(), vec![], "".into(),
            ),
        }
    };

    let mut input_default_bindings = String::new();
    let mut sid: String = "no".into();
    let mut sub_visibility = true;
    if let Ok((api, mpv)) = get_mpv(service) {
        sid = mpv.get_str(&api, "sid").unwrap_or_else(|| "no".into());
        sub_visibility = mpv.get_flag(&api, "sub-visibility").unwrap_or(true);
        if let Some(tp) = mpv.get_double(&api, "time-pos") {
            time_pos = tp;
        }
        if let Some(d) = mpv.get_double(&api, "duration") {
            if d > 0.0 { duration = d; }
        }
        if let Some(p) = mpv.get_flag(&api, "pause") {
            paused = p;
        }
        if let Some(sk) = mpv.get_flag(&api, "seeking") {
            seeking = sk;
        }
        if let Some(sp) = mpv.get_double(&api, "speed") {
            speed = sp;
        }
        if let Some(m) = mpv.get_flag(&api, "mute") {
            let _ = m;
        }
        if let Some(a) = mpv.get_str(&api, "aid") {
            aid = a;
        }
        if let Some(hw) = mpv.get_str(&api, "hwdec-current") {
            hwdec_current = hw;
        }
        if let Some(au) = mpv.get_str(&api, "audio-out-params/hr-channels") {
            audio_out_channels = au;
        }
        input_default_bindings = mpv.get_str(&api, "input-default-bindings").unwrap_or_default();
    }

    let child = service.child_hwnd.load(Ordering::SeqCst) as isize;
    let main_hwnd = service.main_hwnd.load(Ordering::SeqCst) as isize;
    let mut cr = RectWin::default();
    if child != 0 {
        unsafe { GetWindowRect(child, &mut cr) };
    }
    let mut gti = GuiThreadInfo {
        cb_size: std::mem::size_of::<GuiThreadInfo>() as u32,
        flags: 0,
        hwnd_active: 0,
        hwnd_focus: 0,
        hwnd_capture: 0,
        hwnd_menu_owner: 0,
        hwnd_move_size: 0,
        hwnd_caret: 0,
        rc_caret: RectWin::default(),
    };
    unsafe { GetGUIThreadInfo(0, &mut gti) };
    let focus = gti.hwnd_focus;
    let fg = unsafe { GetForegroundWindow() };

    MpvStateSnapshot {
        generation: service.generation.load(Ordering::SeqCst),
        seq: service.state_seq.fetch_add(1, Ordering::SeqCst) + 1,
        event: event.to_string(),
        time_pos,
        duration,
        paused,
        seeking,
        mute: service.shared.lock().map(|s| s.mute).unwrap_or(mute),
        speed,
        aid,
        sid,
        sub_visibility,
        audio_channels,
        audio_out_channels,
        audio_format,
        audio_rate,
        hwdec_current,
        video_codec,
        video_pix_fmt,
        video_w,
        video_h,
        file_loaded_count,
        end_file_count,
        end_file_reason,
        end_file_error,
        playback_restart_count,
        frame_drop_count: get_mpv(service).ok().and_then(|(a, m)| m.get_i64(&a, "frame-drop-count")),
        decoder_frame_drop_count: get_mpv(service).ok().and_then(|(a, m)| m.get_i64(&a, "decoder-frame-drop-count")),
        time_emit_count,
        last_error,
        current_file_path,
        tracks,
        mpv_version,
        child_hwnd: child as i64,
        child_rect: cr,
        child_is_descendant_of_main: is_descendant_or_self(child, main_hwnd),
        focus_inside_main_window: is_descendant_or_self(focus, main_hwnd) || focus == 0,
        focus_is_video_child: focus == child && child != 0,
        is_foreground_window: fg == main_hwnd,
        cursor_hidden_native: NATIVE_CURSOR_HIDDEN.load(Ordering::SeqCst),
        input_default_bindings,
        emit_wall_ms: now_ms(),
    }
}

fn emit_state_now(app: &AppHandle, service: &MpvPlayerService, event: &str) {
    let snap = build_snapshot(service, event);
    let _ = app.emit("mpv://state", snap);
}

fn emit_clock_now(app: &AppHandle, service: &MpvPlayerService) {
    let (time_pos, duration, paused, seeking, speed) = {
        let mut sh = match service.shared.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        sh.time_emit_count += 1;
        (sh.time_pos, sh.duration, sh.paused, sh.seeking, sh.speed)
    };
    let _ = app.emit(
        "mpv://clock",
        MpvClockPayload {
            generation: service.generation.load(Ordering::SeqCst),
            seq: service.state_seq.fetch_add(1, Ordering::SeqCst) + 1,
            time_pos,
            duration,
            paused,
            seeking,
            speed,
            source: "libmpv.time-pos",
            emit_wall_ms: now_ms(),
        },
    );
}

fn compute_and_place(service: &MpvPlayerService, main_hwnd: isize, css_rect: Option<&CssRect>, fullscreen: bool) -> Result<MpvRectInfo, String> {
    let child_hwnd = service.child_hwnd.load(Ordering::SeqCst) as isize;
    if child_hwnd == 0 || unsafe { IsWindow(child_hwnd) } == 0 {
        return Err("libmpv 子窗口无效".to_string());
    }
    let visible = service.user_visible.load(Ordering::SeqCst);
    let wv = find_webview_hwnd(main_hwnd);
    let wv_hwnd = if wv != 0 { wv } else { main_hwnd };
    let mut wr = RectWin::default();
    unsafe { GetWindowRect(wv_hwnd, &mut wr) };
    let wv_w = (wr.right - wr.left).max(1) as f64;
    let wv_h = (wr.bottom - wr.top).max(1) as f64;

    let (exp_sx, exp_sy, exp_w, exp_h) = if fullscreen {
        let hmon = unsafe { MonitorFromWindow(main_hwnd, 1) };
        let mut mi = MonitorInfoW {
            cb_size: std::mem::size_of::<MonitorInfoW>() as u32,
            rc_monitor: RectWin::default(),
            rc_work: RectWin::default(),
            dw_flags: 0,
        };
        unsafe { GetMonitorInfoW(hmon, &mut mi) };
        let r = mi.rc_monitor;
        (r.left, r.top, r.right - r.left, r.bottom - r.top)
    } else {
        let r = match css_rect {
            Some(r) if r.width >= 2.0 && r.height >= 2.0 => r,
            _ => {
                // 尚无有效矩形时保持隐藏，避免未对齐的大黑块盖在界面上
                unsafe { SetWindowPos(child_hwnd, 0, 0, 0, 800, 450, SWP_NOACTIVATE | SWP_HIDEWINDOW) };
                return Ok(MpvRectInfo {
                    actual_screen_left: 0, actual_screen_top: 0, actual_width: 800, actual_height: 450,
                    expected_screen_left: 0, expected_screen_top: 0, expected_width: 800, expected_height: 450,
                    position_error_px: 0, size_error_px: 0, is_visible: false, is_fullscreen: false,
                    child_is_descendant_of_main: is_descendant_or_self(child_hwnd, main_hwnd),
                });
            }
        };
        let sx_scale = wv_w / r.inner_width.max(1.0);
        let sy_scale = wv_h / r.inner_height.max(1.0);
        let sx = wr.left + (r.left * sx_scale).round() as i32;
        let sy = wr.top + (r.top * sy_scale).round() as i32;
        let sw = (r.width * sx_scale).round().max(2.0) as i32;
        let sh = (r.height * sy_scale).round().max(2.0) as i32;
        (sx, sy, sw, sh)
    };

    let mut pt = PointWin { x: exp_sx, y: exp_sy };
    unsafe { ScreenToClient(main_hwnd, &mut pt) };
    // Z-order 保持在 WebView2 之上但遵循 HWND_TOP（0）
    let flags = SWP_NOACTIVATE | if visible { SWP_SHOWWINDOW } else { SWP_HIDEWINDOW };
    unsafe {
        SetWindowPos(child_hwnd, 0, pt.x, pt.y, exp_w, exp_h, flags);
    }

    let mut actual = RectWin::default();
    unsafe { GetWindowRect(child_hwnd, &mut actual) };
    let act_w = actual.right - actual.left;
    let act_h = actual.bottom - actual.top;
    let pos_err = (actual.left - exp_sx).abs().max((actual.top - exp_sy).abs());
    let size_err = (act_w - exp_w).abs().max((act_h - exp_h).abs());
    Ok(MpvRectInfo {
        actual_screen_left: actual.left,
        actual_screen_top: actual.top,
        actual_width: act_w,
        actual_height: act_h,
        expected_screen_left: exp_sx,
        expected_screen_top: exp_sy,
        expected_width: exp_w,
        expected_height: exp_h,
        position_error_px: pos_err,
        size_error_px: size_err,
        is_visible: unsafe { IsWindowVisible(child_hwnd) } != 0,
        is_fullscreen: fullscreen,
        child_is_descendant_of_main: is_descendant_or_self(child_hwnd, main_hwnd),
    })
}

fn resolve_dll_path(explicit: Option<String>) -> Result<String, String> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(p) = explicit.filter(|s| !s.trim().is_empty()) {
        candidates.push(PathBuf::from(p));
    }
    if let Ok(env_p) = std::env::var("ES_LIBMPV_DLL") {
        if !env_p.trim().is_empty() {
            candidates.push(PathBuf::from(env_p));
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("libmpv-2.dll"));
            candidates.push(dir.join("libmpv").join("libmpv-2.dll"));
        }
    }
    // 开发/工作区兜底：定位官方已校验 LGPL DLL（仅用于开发运行；正式安装包走 exe 同级目录）
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    candidates.push(manifest_dir.join("target").join("release").join("libmpv-2.dll"));
    candidates.push(manifest_dir.join("target").join("debug").join("libmpv-2.dll"));
    candidates.push(manifest_dir.join("../../.libmpv-runtime/official-lgpl-v0.42.0/libmpv-2.dll"));

    for c in &candidates {
        if c.is_file() {
            return Ok(c.to_string_lossy().to_string());
        }
    }
    Err(format!(
        "未找到 libmpv-2.dll，已检查路径：{}",
        candidates.iter().map(|p| p.display().to_string()).collect::<Vec<_>>().join("; ")
    ))
}

fn audio_ids(service: &MpvPlayerService) -> Vec<i64> {
    service
        .shared
        .lock()
        .map(|sh| sh.tracks.iter().filter(|t| t.kind == "audio").map(|t| t.id).collect())
        .unwrap_or_default()
}

fn resolve_aid_from_ffindex(service: &MpvPlayerService, stream_index: Option<i64>) -> String {
    let Some(si) = stream_index else {
        return "auto".to_string();
    };
    let found = service
        .shared
        .lock()
        .ok()
        .and_then(|sh| {
            sh.tracks
                .iter()
                .find(|t| t.kind == "audio" && t.ff_index == Some(si))
                .map(|t| t.id)
        });
    match found {
        Some(id) => id.to_string(),
        None => "auto".to_string(),
    }
}

/// 纯函数：FFprobe stream.index -> libmpv sid。找不到或 None 一律返回 "no"（绝不回退 "auto"）。
fn resolve_sid_from_ffindex_in(tracks: &[MpvTrackInfo], stream_index: Option<i64>) -> String {
    let Some(ff) = stream_index else {
        return "no".to_string();
    };
    tracks
        .iter()
        .find(|t| t.kind == "sub" && t.ff_index == Some(ff))
        .map(|t| t.id.to_string())
        .unwrap_or_else(|| "no".to_string())
}

fn resolve_sid_from_ffindex(service: &MpvPlayerService, stream_index: Option<i64>) -> String {
    if stream_index.is_none() {
        return "no".to_string();
    }
    let cached = service.shared.lock().ok().map(|sh| sh.tracks.clone()).unwrap_or_default();
    if !cached.is_empty() {
        return resolve_sid_from_ffindex_in(&cached, stream_index);
    }
    if let Ok((api, mpv)) = get_mpv(service) {
        let tracks = read_tracks(&api, mpv);
        return resolve_sid_from_ffindex_in(&tracks, stream_index);
    }
    "no".to_string()
}

fn validate_aid(service: &MpvPlayerService, raw: &str) -> String {
    let v = raw.trim();
    if v == "auto" {
        return "auto".to_string();
    }
    if let Ok(id) = v.parse::<i64>() {
        let ids = audio_ids(service);
        if ids.is_empty() || ids.contains(&id) {
            return id.to_string();
        }
    }
    // 非法音轨 id 一律回退 auto，绝不允许意外变成 aid=no 静默无声
    "auto".to_string()
}

// ---------------------------------------------------------------------------
// 服务实现与生命周期
// ---------------------------------------------------------------------------

impl MpvPlayerService {
    pub fn new() -> Arc<Self> {
        let svc = Arc::new(Self {
            api: Mutex::new(None),
            mpv: Mutex::new(None),
            child_hwnd: AtomicI64::new(0),
            main_hwnd: AtomicI64::new(0),
            generation: AtomicU64::new(1),
            last_route_seq: AtomicU64::new(0),
            state_seq: AtomicU64::new(0),
            cmd_lock: Mutex::new(()),
            cv_lock: Mutex::new(0u64),
            cv: Condvar::new(),
            event_stop: AtomicBool::new(false),
            event_handle: Mutex::new(None),
            shared: Mutex::new(SharedInner::default()),
            last_css_rect: Mutex::new(None),
            user_visible: AtomicBool::new(false),
            dll_path: Mutex::new(String::new()),
            shutting_down: AtomicBool::new(false),
        });
        let _ = SERVICE_GLOBAL.set(svc.clone());
        svc
    }

    pub fn init_blocking(self: &Arc<Self>, app: &AppHandle, window: &WebviewWindow, dll_path: Option<String>) -> Result<MpvInitInfo, String> {
        let _ = GLOBAL_APP.set(app.clone());
        if self.shutting_down.load(Ordering::SeqCst) {
            return Err("libmpv 服务正在关闭，无法初始化".to_string());
        }
        if self.mpv.lock().map_err(|_| "lock".to_string())?.is_some() {
            let sh = self.shared.lock().map_err(|_| "lock".to_string())?;
            let resolved = self.dll_path.lock().map(|s| s.clone()).unwrap_or_default();
            return Ok(MpvInitInfo {
                mpv_version: sh.mpv_version.clone(),
                ffmpeg_version: sh.ffmpeg_version.clone(),
                client_api_version: 0x20006,
                dll_path: resolved,
                child_hwnd: self.child_hwnd.load(Ordering::SeqCst),
                main_hwnd: self.main_hwnd.load(Ordering::SeqCst),
            });
        }

        let resolved_dll = resolve_dll_path(dll_path)?;
        let main_hwnd = window.hwnd().map_err(|e| e.to_string())?.0 as isize;
        self.main_hwnd.store(main_hwnd as i64, Ordering::SeqCst);

        // 主线程创建专用子窗口（必须拥有消息循环）
        let (tx, rx) = mpsc::sync_channel::<Result<isize, String>>(1);
        window
            .run_on_main_thread(move || {
                let r = create_video_child(main_hwnd);
                if let Ok(ch) = r {
                    install_outer_hook(ch);
                }
                let _ = tx.send(r);
            })
            .map_err(|e| format!("主线程创建子窗口失败：{}", e))?;
        let child_hwnd = rx.recv_timeout(Duration::from_secs(10)).map_err(|e| format!("创建子窗口超时：{}", e))??;
        self.child_hwnd.store(child_hwnd as i64, Ordering::SeqCst);

        let api = unsafe { MpvApi::load(&resolved_dll)? };
        let mpv = HandleAddr(unsafe { (api.create)() } as usize);
        if mpv.0 == 0 {
            let ch = child_hwnd;
            let _ = window.run_on_main_thread(move || { unsafe { DestroyWindow(ch); } });
            self.child_hwnd.store(0, Ordering::SeqCst);
            return Err("mpv_create 返回空指针".to_string());
        }

        let wid_str = child_hwnd.to_string();
        let opts: Vec<(&str, &str)> = vec![
            ("wid", wid_str.as_str()),
            ("vo", "gpu"),
            ("gpu-api", "auto"),
            ("hwdec", "auto"),
            ("hwdec-software-fallback", "yes"),
            ("input-default-bindings", "no"),
            ("input-vo-keyboard", "no"),
            ("cursor-autohide", "no"),
            ("osc", "no"),
            ("osd-level", "1"),
            ("osd-bar", "no"),
            ("osd-duration", "1000"),
            ("terminal", "no"),
            ("keep-open", "yes"),
            ("screen", "0"),
            ("sub-auto", "no"),
            ("sid", "no"),
            ("audio-channels", "stereo"),
            ("demuxer-max-bytes", "48MiB"),
            ("audio-pitch-correction", "yes"),
            ("save-position-on-quit", "no"),
            ("resume-playback", "no"),
        ];
        for (k, v) in &opts {
            if let Err(e) = mpv.set_opt(&api, k, v) {
                unsafe { (api.terminate_destroy)(mpv.ctx()) };
                let _ = window.run_on_main_thread(move || { unsafe { DestroyWindow(child_hwnd); } });
                self.child_hwnd.store(0, Ordering::SeqCst);
                return Err(format!("libmpv 选项 {}={} 设置失败：{}", k, v, e));
            }
        }

        let init_rc = unsafe { (api.initialize)(mpv.ctx()) };
        if init_rc < 0 {
            unsafe { (api.terminate_destroy)(mpv.ctx()) };
            let _ = window.run_on_main_thread(move || { unsafe { DestroyWindow(child_hwnd); } });
            self.child_hwnd.store(0, Ordering::SeqCst);
            return Err(format!("mpv_initialize 失败：{}", err_text(&api, init_rc)));
        }

        // 安装外层钩子在主线程执行
        let _ = window.run_on_main_thread(move || install_outer_hook(child_hwnd));
        let _ = unsafe { (api.request_log_messages)(mpv.ctx(), b"warn\0".as_ptr() as *const c_char) };

        let mpv_version = mpv.get_str(&api, "mpv-version").unwrap_or_default();
        let ffmpeg_version = mpv.get_str(&api, "ffmpeg-version").unwrap_or_default();
        {
            let mut sh = self.shared.lock().map_err(|_| "lock".to_string())?;
            sh.mpv_version = mpv_version.clone();
            sh.ffmpeg_version = ffmpeg_version.clone();
            sh.paused = true;
            sh.speed = 1.0;
        }

        let _ = mpv.observe(&api, 102, "duration", MPV_FORMAT_DOUBLE);
        let _ = mpv.observe(&api, 103, "pause", MPV_FORMAT_FLAG);
        let _ = mpv.observe(&api, 104, "speed", MPV_FORMAT_DOUBLE);
        let _ = mpv.observe(&api, 105, "hwdec-current", MPV_FORMAT_STRING);
        let _ = mpv.observe(&api, 106, "aid", MPV_FORMAT_STRING);
        let _ = mpv.observe(&api, 107, "mute", MPV_FORMAT_FLAG);

        if let Ok(mut g) = self.api.lock() {
            *g = Some(api.clone());
        }
        if let Ok(mut g) = self.mpv.lock() {
            *g = Some(mpv);
        }
        if let Ok(mut g) = self.dll_path.lock() {
            *g = resolved_dll.clone();
        }

        let client_api_version = unsafe { (api.client_api_version)() } as u64;
        self.event_stop.store(false, Ordering::SeqCst);
        let st_ev = self.clone();
        let app_ev = app.clone();
        let handle = thread::spawn(move || {
            let mut last_emit = Instant::now() - Duration::from_millis(200);
            let mut last_poll = Instant::now() - Duration::from_millis(200);
            let mut last_emit_tp = -1.0_f64;
            let mut paused_prev = true;
            loop {
                if st_ev.event_stop.load(Ordering::Relaxed) {
                    break;
                }
                let ev_ptr = unsafe { (api.wait_event)(mpv.ctx(), 0.02) };
                let mut force_state: Option<&str> = None;
                let mut notify_cv = false;

                if !ev_ptr.is_null() {
                    let ev = unsafe { &*ev_ptr };
                    match ev.event_id {
                        MPV_EVENT_SHUTDOWN => break,
                        MPV_EVENT_LOG_MESSAGE => {
                            if !ev.data.is_null() {
                                let lm = unsafe { &*(ev.data as *const crate::mpv_ffi::MpvEventLogMessage) };
                                let text = cstr_opt(lm.text);
                                let prefix = cstr_opt(lm.prefix);
                                let keep = text.contains("Using hardware")
                                    || text.contains("Using software")
                                    || text.contains("Fallback to")
                                    || text.contains("Failed initializing any suitable")
                                    || prefix == "ao" || prefix == "vo";
                                if keep {
                                    if let Ok(mut sh) = st_ev.shared.lock() {
                                        if sh.key_logs.len() >= 80 {
                                            sh.key_logs.pop_front();
                                        }
                                        sh.key_logs.push_back(format!("[{}] {}", prefix, text.trim()));
                                    }
                                }
                            }
                        }
                        MPV_EVENT_FILE_LOADED => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.file_loaded_count += 1;
                                sh.end_file_reason = None;
                                sh.end_file_error = None;
                                refresh_derived_props(&api, mpv, &mut sh);
                                if let Some(tp) = mpv.get_double(&api, "time-pos") {
                                    sh.time_pos = tp;
                                }
                            }
                            if let Ok(mut g) = st_ev.cv_lock.lock() {
                                *g += 1;
                            }
                            notify_cv = true;
                            force_state = Some("file_loaded");
                        }
                        MPV_EVENT_VIDEO_RECONFIG => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                refresh_derived_props(&api, mpv, &mut sh);
                            }
                            force_state = Some("video_reconfig");
                        }
                        MPV_EVENT_AUDIO_RECONFIG => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.audio_channels = mpv.get_str(&api, "audio-params/hr-channels").unwrap_or_default();
                                sh.audio_out_channels = mpv.get_str(&api, "audio-out-params/hr-channels").unwrap_or(sh.audio_out_channels.clone());
                            }
                            force_state = Some("audio_reconfig");
                        }
                        MPV_EVENT_SEEK => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.seeking = mpv.get_flag(&api, "seeking").unwrap_or(true);
                            }
                            force_state = Some("seek");
                        }
                        MPV_EVENT_PLAYBACK_RESTART => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.playback_restart_count += 1;
                                sh.seeking = mpv.get_flag(&api, "seeking").unwrap_or(false);
                                if let Some(tp) = mpv.get_double(&api, "time-pos") {
                                    sh.time_pos = tp;
                                }
                                sh.paused = mpv.get_flag(&api, "pause").unwrap_or(sh.paused);
                            }
                            if let Ok(mut g) = st_ev.cv_lock.lock() {
                                *g += 1;
                            }
                            notify_cv = true;
                            force_state = Some("playback_restart");
                        }
                        MPV_EVENT_END_FILE => {
                            let mut is_err = false;
                            let mut is_eof = false;
                            if !ev.data.is_null() {
                                let ef = unsafe { &*(ev.data as *const MpvEndFile) };
                                is_err = ef.reason == MPV_END_FILE_REASON_ERROR || ef.error != 0;
                                is_eof = ef.reason == MPV_END_FILE_REASON_EOF;
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    sh.end_file_count += 1;
                                    sh.end_file_reason = Some(ef.reason);
                                    sh.end_file_error = if ef.error != 0 { Some(ef.error) } else { None };
                                    if is_err {
                                        sh.last_error = Some(format!("libmpv end-file error={} ({}) reason={}", ef.error, err_text(&api, ef.error), ef.reason));
                                    } else if ef.reason != MPV_END_FILE_REASON_EOF && ef.reason != MPV_END_FILE_REASON_STOP && ef.reason != MPV_END_FILE_REASON_QUIT {
                                        sh.last_error = Some(format!("libmpv end-file 非正常结束 reason={} error={}", ef.reason, ef.error));
                                        is_err = true;
                                    }
                                    if is_eof {
                                        sh.paused = true;
                                    }
                                }
                            }
                            if let Ok(mut g) = st_ev.cv_lock.lock() {
                                *g += 1;
                            }
                            notify_cv = true;
                            force_state = Some(if is_err { "load_error" } else if is_eof { "eof" } else { "end_file" });
                        }
                        MPV_EVENT_PROPERTY_CHANGE => {
                            if !ev.data.is_null() {
                                let p = unsafe { &*(ev.data as *const MpvEventProperty) };
                                let pname = cstr_opt(p.name);
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    match pname.as_str() {
                                        "duration" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 {
                                                sh.duration = v;
                                            }
                                        }
                                        "pause" if p.format == MPV_FORMAT_FLAG && !p.data.is_null() => {
                                            sh.paused = unsafe { *(p.data as *const c_int) } != 0;
                                        }
                                        "speed" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 {
                                                sh.speed = v;
                                            }
                                        }
                                        "mute" if p.format == MPV_FORMAT_FLAG && !p.data.is_null() => {
                                            sh.mute = unsafe { *(p.data as *const c_int) } != 0;
                                        }
                                        "aid" if p.format == MPV_FORMAT_STRING && !p.data.is_null() => {
                                            let sptr = unsafe { *(p.data as *const *const c_char) };
                                            sh.aid = cstr_opt(sptr);
                                        }
                                        "hwdec-current" if p.format == MPV_FORMAT_STRING && !p.data.is_null() => {
                                            let sptr = unsafe { *(p.data as *const *const c_char) };
                                            sh.hwdec_current = cstr_opt(sptr);
                                        }
                                        _ => {}
                                    }
                                }
                                if pname != "duration" {
                                    force_state = Some("prop_change");
                                }
                            }
                        }
                        _ => {}
                    }
                }

                if notify_cv {
                    st_ev.cv.notify_all();
                }

                // 50ms 定时读取 time-pos（官方头文件提示 PROPERTY_CHANGE 在队列未排空时会合并）
                if last_poll.elapsed() >= Duration::from_millis(50) {
                    last_poll = Instant::now();
                    let tp = mpv.get_double(&api, "time-pos");
                    let pflag = mpv.get_flag(&api, "pause");
                    let sk = mpv.get_flag(&api, "seeking").unwrap_or(false);
                    if let Ok(mut sh) = st_ev.shared.lock() {
                        if let Some(t) = tp {
                            if t.is_finite() {
                                sh.time_pos = t;
                            }
                        }
                        if let Some(p) = pflag {
                            sh.paused = p;
                            if p != paused_prev {
                                paused_prev = p;
                                force_state.get_or_insert("pause_change");
                            }
                        }
                        sh.seeking = sk;
                    }
                }

                if let Some(ev_name) = force_state {
                    emit_state_now(&app_ev, &st_ev, ev_name);
                    last_emit = Instant::now();
                    last_emit_tp = st_ev.shared.lock().map(|s| s.time_pos).unwrap_or(0.0);
                } else if last_emit.elapsed() >= Duration::from_millis(48) {
                    let (cur_tp, is_paused) = st_ev.shared.lock().map(|s| (s.time_pos, s.paused)).unwrap_or((0.0, true));
                    if (!is_paused && (cur_tp - last_emit_tp).abs() > 0.0001) || (!is_paused && last_emit.elapsed() >= Duration::from_millis(120)) {
                        emit_clock_now(&app_ev, &st_ev);
                        last_emit = Instant::now();
                        last_emit_tp = cur_tp;
                    } else if is_paused && last_emit.elapsed() >= Duration::from_millis(1000) {
                        emit_clock_now(&app_ev, &st_ev);
                        last_emit = Instant::now();
                        last_emit_tp = cur_tp;
                    }
                }
            }
        });
        if let Ok(mut g) = self.event_handle.lock() {
            *g = Some(handle);
        }

        crate::logging::info(&format!(
            "libmpv 初始化完成 version={} ffmpeg={} dll={} childHwnd={} wid 专用子窗口",
            mpv_version, ffmpeg_version, resolved_dll, child_hwnd
        ));

        Ok(MpvInitInfo {
            mpv_version,
            ffmpeg_version,
            client_api_version,
            dll_path: resolved_dll,
            child_hwnd: child_hwnd as i64,
            main_hwnd: main_hwnd as i64,
        })
    }

    pub fn shutdown(&self) {
        if self.shutting_down.swap(true, Ordering::SeqCst) {
            return;
        }
        self.event_stop.store(true, Ordering::SeqCst);
        self.cv.notify_all();
        if let Ok(mut g) = self.event_handle.lock() {
            if let Some(h) = g.take() {
                let _ = h.join();
            }
        }
        let api_opt = self.api.lock().ok().and_then(|g| g.clone());
        let mpv_opt = self.mpv.lock().ok().and_then(|mut g| g.take());
        if let (Some(api), Some(mpv)) = (api_opt, mpv_opt) {
            unsafe { (api.terminate_destroy)(mpv.ctx()) };
        }
        let child = self.child_hwnd.swap(0, Ordering::SeqCst) as isize;
        if child != 0 {
            // 子 HWND 属主为主线程；用消息投递/直接销毁（调用方若在主线程则直接销毁）
            unsafe {
                if IsWindow(child) != 0 {
                    DestroyWindow(child);
                }
            }
        }
        crate::logging::info("libmpv MpvPlayerService 已按顺序清理（事件线程→terminate_destroy→子窗口）");
    }
}

// ---------------------------------------------------------------------------
// Tauri 命令
// ---------------------------------------------------------------------------

#[tauri::command]
pub async fn mpv_init(
    app: AppHandle,
    window: WebviewWindow,
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    dll_path: Option<String>,
) -> Result<MpvInitInfo, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || st.init_blocking(&app, &window, dll_path))
        .await
        .map_err(|e| format!("mpv_init join 失败：{}", e))?
}

#[tauri::command]
pub async fn mpv_load_file(
    app: AppHandle,
    _window: WebviewWindow,
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    generation: u64,
    native_path: String,
    start_sec: Option<f64>,
    preferred_stream_index: Option<i64>,
    autoplay: bool,
    initial_mute: Option<bool>,
    audio_channels: Option<String>,
) -> Result<MpvStateSnapshot, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<MpvStateSnapshot, String> {
        if native_path.starts_with("http://") || native_path.starts_with("https://") || native_path.starts_with("asset:") {
            return Err("libmpv 必须接收原生本地绝对路径，不能传 asset/HTTP URL".to_string());
        }
        if !Path::new(&native_path).is_file() {
            return Err(format!("视频文件不存在：{}", native_path));
        }
        let _guard = st.cmd_lock.lock().map_err(|_| "cmd lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;

        // generation 匹配检查：若前端声明了旧的 generation 基准则由后端当前 generation 接管递增
        let _ = generation;
        let new_gen = st.generation.fetch_add(1, Ordering::SeqCst) + 1;
        st.last_route_seq.store(0, Ordering::SeqCst);

        // 先静音暂停旧内容，防止切换文件时双声或残留尾音
        let _ = mpv.set_prop_flag(&api, "mute", true);
        let _ = mpv.set_prop_flag(&api, "pause", true);
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            sh.current_file_path = native_path.clone();
            sh.end_file_error = None;
            sh.end_file_reason = None;
            sh.last_error = None;
        }

        let (prev_loaded, prev_err) = {
            let sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            (sh.file_loaded_count, sh.end_file_count)
        };
        let prev_cv = st.cv_lock.lock().map(|g| *g).unwrap_or(0);

        let t0 = Instant::now();
        mpv.cmd(&api, &["loadfile", native_path.as_str(), "replace"])?;

        // 使用 Condvar 等待 FILE_LOADED 或 END_FILE（错误/中止）
        let deadline = Instant::now() + Duration::from_secs(25);
        let mut loaded = false;
        {
            let mut cv_guard = st.cv_lock.lock().map_err(|_| "cv lock".to_string())?;
            loop {
                let sh = st.shared.lock().map_err(|_| "lock".to_string())?;
                if sh.file_loaded_count > prev_loaded {
                    loaded = true;
                } else if sh.end_file_count > prev_err && sh.end_file_error.is_some() {
                    let msg = sh.last_error.clone().unwrap_or_else(|| "libmpv 加载失败".to_string());
                    return Err(msg);
                }
                drop(sh);
                let now = Instant::now();
                if loaded || now >= deadline || *cv_guard != prev_cv && (st.shared.lock().map(|s| s.file_loaded_count > prev_loaded || s.end_file_error.is_some()).unwrap_or(false)) {
                    break;
                }
                let rem = deadline.saturating_duration_since(now).min(Duration::from_millis(300));
                let (g, _to) = st.cv.wait_timeout(cv_guard, rem).map_err(|_| "cv wait".to_string())?;
                cv_guard = g;
            }
        }
        if !loaded {
            let err = st.shared.lock().ok().and_then(|s| s.last_error.clone());
            return Err(err.unwrap_or_else(|| format!("libmpv 打开视频超时（>25s）：{}", native_path)));
        }

        // 刷新音轨与格式属性
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            refresh_derived_props(&api, mpv, &mut sh);
        }
        // 强制默认关闭内嵌原生字幕（字幕由右侧字幕面板呈现，防重复/画面烧字）
        let _ = mpv.set_prop_str(&api, "sid", "no");
        if let Ok(mut sh) = st.shared.lock() {
            sh.sid = "no".to_string();
        }

        // 设置声道下混
        let ch = audio_channels.filter(|s| !s.trim().is_empty()).unwrap_or_else(|| "stereo".to_string());
        let _ = mpv.set_prop_str(&api, "audio-channels", &ch);

        // 音轨 ff-index -> aid 安全映射
        let aid_val = resolve_aid_from_ffindex(&st, preferred_stream_index);
        let _ = mpv.set_prop_str(&api, "aid", &aid_val);

        // 精确跳转初始位置（暂停态跳转，等 PLAYBACK_RESTART 确保落点非乐观值）
        if let Some(start) = start_sec {
            if start > 0.02 {
                let dur = st.shared.lock().map(|s| s.duration).unwrap_or(0.0);
                let target = if dur > 0.0 { start.min((dur - 0.05).max(0.0)) } else { start };
                let sec_s = format!("{:.3}", target);
                let cv0 = st.cv_lock.lock().map(|g| *g).unwrap_or(0);
                let _ = mpv.cmd(&api, &["seek", sec_s.as_str(), "absolute+exact"]);
                let mut cv_guard = st.cv_lock.lock().map_err(|_| "cv lock".to_string())?;
                let seek_deadline = Instant::now() + Duration::from_millis(2500);
                while *cv_guard == cv0 && Instant::now() < seek_deadline {
                    let (g, _) = st.cv.wait_timeout(cv_guard, Duration::from_millis(100)).map_err(|_| "cv".to_string())?;
                    cv_guard = g;
                }
            }
        }

        let _ = mpv.set_prop_str(&api, "sid", "no");
        let mute_target = initial_mute.unwrap_or(false);
        let _ = mpv.set_prop_flag(&api, "mute", mute_target);
        let _ = mpv.set_prop_flag(&api, "pause", !autoplay);
        if let Ok(mut sh) = st.shared.lock() {
            sh.mute = mute_target;
            sh.paused = !autoplay;
            sh.sid = "no".to_string();
        }

        // 在主线程按当前 CSS 矩形布置一次子窗口（若前端已同步过矩形且允许显示则直接可见）
        let main_hwnd_v = st.main_hwnd.load(Ordering::SeqCst) as isize;
        let app_v = app.clone();
        let _ = app.run_on_main_thread(move || {
            if let Some(svc) = app_v.try_state::<Arc<MpvPlayerService>>() {
                let saved = svc.last_css_rect.lock().ok().and_then(|g| g.clone());
                let _ = compute_and_place(&svc, main_hwnd_v, saved.as_ref(), false);
            }
        });

        crate::logging::info(&format!(
            "libmpv loadfile 成功 gen={} path={} loadedElapsedMs={:.1} start={:?} autoplay={} mute={} preferredStream={:?} aid={}",
            new_gen, native_path, t0.elapsed().as_secs_f64() * 1000.0, start_sec, autoplay, mute_target, preferred_stream_index, aid_val
        ));
        emit_state_now(&app, &st, "loaded_command_done");
        Ok(build_snapshot(&st, "loaded_command_done"))
    })
    .await
    .map_err(|e| format!("mpv_load_file join 失败：{}", e))?
}

#[tauri::command]
pub async fn mpv_play(state: tauri::State<'_, Arc<MpvPlayerService>>, app: AppHandle) -> Result<(), String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        mpv.set_prop_flag(&api, "pause", false)?;
        if let Ok(mut sh) = st.shared.lock() {
            sh.paused = false;
        }
        emit_state_now(&app, &st, "play");
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn mpv_pause(state: tauri::State<'_, Arc<MpvPlayerService>>, app: AppHandle) -> Result<(), String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        mpv.set_prop_flag(&api, "pause", true)?;
        if let Ok(mut sh) = st.shared.lock() {
            sh.paused = true;
        }
        emit_state_now(&app, &st, "pause");
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn mpv_toggle_pause(state: tauri::State<'_, Arc<MpvPlayerService>>, app: AppHandle) -> Result<bool, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<bool, String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        let cur = mpv.get_flag(&api, "pause").unwrap_or(false);
        let next = !cur;
        mpv.set_prop_flag(&api, "pause", next)?;
        if let Ok(mut sh) = st.shared.lock() {
            sh.paused = next;
        }
        emit_state_now(&app, &st, "toggle_pause");
        Ok(next)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn mpv_seek(
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    app: AppHandle,
    sec: f64,
    exact: Option<bool>,
) -> Result<f64, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<f64, String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        let dur = mpv.get_double(&api, "duration").unwrap_or(0.0);
        let mut target = if sec.is_finite() { sec.max(0.0) } else { 0.0 };
        if dur > 0.0 {
            target = target.min((dur - 0.02).max(0.0));
        }
        let sec_s = format!("{:.3}", target);
        let mode = if exact.unwrap_or(true) { "absolute+exact" } else { "absolute" };
        mpv.cmd(&api, &["seek", sec_s.as_str(), mode])?;
        if let Ok(mut sh) = st.shared.lock() {
            sh.seeking = true;
        }
        emit_state_now(&app, &st, "seek_cmd");
        Ok(target)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn mpv_seek_relative(state: tauri::State<'_, Arc<MpvPlayerService>>, app: AppHandle, delta: f64) -> Result<f64, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<f64, String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        let cur = mpv.get_double(&api, "time-pos").unwrap_or(0.0);
        let dur = mpv.get_double(&api, "duration").unwrap_or(0.0);
        let mut target = (cur + delta).max(0.0);
        if dur > 0.0 {
            target = target.min((dur - 0.02).max(0.0));
        }
        let sec_s = format!("{:.3}", target);
        mpv.cmd(&api, &["seek", sec_s.as_str(), "absolute+exact"])?;
        if let Ok(mut sh) = st.shared.lock() {
            sh.seeking = true;
        }
        emit_state_now(&app, &st, "seek_rel_cmd");
        Ok(target)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub fn mpv_set_speed(state: tauri::State<'_, Arc<MpvPlayerService>>, speed: f64) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let s = speed.clamp(0.25, 4.0);
    mpv.set_prop_double(&api, "speed", s)
}

/// 音频路由统一入口：携带 generation + 单调 seq，杜绝异步乱序导致旧 mute=false 覆盖新静音。
#[tauri::command]
pub fn mpv_audio_route(
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    app: AppHandle,
    generation: u64,
    seq: u64,
    mute: bool,
    speed: Option<f64>,
    aid: Option<String>,
    volume: Option<f64>,
) -> Result<bool, String> {
    if generation != state.generation.load(Ordering::SeqCst) {
        return Ok(false);
    }
    let _g = state.cmd_lock.lock().map_err(|_| "cmd lock".to_string())?;
    let last = state.last_route_seq.load(Ordering::SeqCst);
    if seq < last {
        return Ok(false);
    }
    state.last_route_seq.store(seq, Ordering::SeqCst);
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_flag(&api, "mute", mute)?;
    if let Ok(mut sh) = state.shared.lock() {
        sh.mute = mute;
    }
    if let Some(s) = speed {
        let sp = s.clamp(0.25, 4.0);
        let _ = mpv.set_prop_double(&api, "speed", sp);
    }
    if let Some(a) = aid {
        let valid = validate_aid(&state, &a);
        let _ = mpv.set_prop_str(&api, "aid", &valid);
        if let Ok(mut sh) = state.shared.lock() {
            sh.aid = valid;
        }
    }
    if let Some(v) = volume {
        let _ = mpv.set_prop_double(&api, "volume", v.clamp(0.0, 130.0));
    }
    emit_state_now(&app, &state, "audio_route");
    Ok(true)
}

#[tauri::command]
pub fn mpv_set_aid(state: tauri::State<'_, Arc<MpvPlayerService>>, aid: String) -> Result<String, String> {
    let (api, mpv) = get_mpv(&state)?;
    let valid = validate_aid(&state, &aid);
    mpv.set_prop_str(&api, "aid", &valid)?;
    Ok(valid)
}

#[tauri::command]
pub fn mpv_set_aid_by_ffindex(state: tauri::State<'_, Arc<MpvPlayerService>>, stream_index: Option<i64>) -> Result<String, String> {
    let (api, mpv) = get_mpv(&state)?;
    let aid = resolve_aid_from_ffindex(&state, stream_index);
    mpv.set_prop_str(&api, "aid", &aid)?;
    Ok(aid)
}

/// 按 FFprobe stream.index 切换 MKV 内嵌字幕轨（传 null 关闭内嵌字幕）。不触碰 pause/aid/mute/volume/speed。
#[tauri::command]
pub fn mpv_set_sid_by_ffindex(
    app: AppHandle,
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    stream_index: Option<i64>,
) -> Result<String, String> {
    let (api, mpv) = get_mpv(&state)?;
    let sid_val = resolve_sid_from_ffindex(&state, stream_index);
    if sid_val.parse::<i64>().is_ok() {
        let _ = mpv.set_prop_flag(&api, "sub-visibility", true);
    }
    mpv.set_prop_str(&api, "sid", &sid_val)?;
    let actual = mpv.get_str(&api, "sid").unwrap_or_else(|| sid_val.clone());
    if let Ok(mut sh) = state.shared.lock() {
        sh.sid = actual.clone();
    }
    crate::logging::info(&format!(
        "libmpv sid 切换 streamIndex={:?} -> sid={} readback={}",
        stream_index, sid_val, actual
    ));
    emit_state_now(&app, &state, "sid_changed");
    Ok(actual)
}

/// 备用诊断命令：直接控制 sub-visibility 开关（主开关仍使用 sid）。
#[tauri::command]
pub fn mpv_set_sub_visibility(state: tauri::State<'_, Arc<MpvPlayerService>>, visible: bool) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_flag(&api, "sub-visibility", visible)
}

#[tauri::command]
pub fn mpv_set_hwdec(state: tauri::State<'_, Arc<MpvPlayerService>>, hwdec: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let h = hwdec.trim();
    // 安全白名单：默认 auto，软解回退对比 no；明确拒绝 auto-unsafe
    if !matches!(h, "auto" | "no") {
        return Err(format!("不支持的 hwdec 模式：{}（仅允许 auto 或 no，禁 auto-unsafe）", h));
    }
    mpv.set_prop_str(&api, "hwdec", h)
}

#[tauri::command]
pub fn mpv_set_audio_channels(state: tauri::State<'_, Arc<MpvPlayerService>>, channels: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let c = channels.trim();
    let allowed = matches!(c, "stereo" | "5.1" | "7.1" | "auto" | "2" | "6");
    if !allowed {
        return Err(format!("不支持的声道模式：{}", c));
    }
    mpv.set_prop_str(&api, "audio-channels", c)
}

#[tauri::command]
pub fn mpv_set_mute(state: tauri::State<'_, Arc<MpvPlayerService>>, mute: bool) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_flag(&api, "mute", mute)
}

#[tauri::command]
pub fn mpv_show_text(state: tauri::State<'_, Arc<MpvPlayerService>>, text: String, duration_ms: Option<u32>) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let dur = duration_ms.unwrap_or(1000).to_string();
    mpv.cmd(&api, &["show-text", text.as_str(), dur.as_str()])
}

/// 同步原生视频子窗口到目标 CSS 矩形（如 #es-mpv-native-stage）；visible=false 用于 HTML 模态框打开时让出画面。
#[tauri::command]
pub fn mpv_sync_rect(
    window: WebviewWindow,
    state: tauri::State<'_, Arc<MpvPlayerService>>,
    rect: CssRect,
    visible: Option<bool>,
) -> Result<MpvRectInfo, String> {
    if let Ok(mut g) = state.last_css_rect.lock() {
        *g = Some(rect.clone());
    }
    if let Some(v) = visible {
        state.user_visible.store(v, Ordering::SeqCst);
    }
    let main_hwnd = window.hwnd().map_err(|e| e.to_string())?.0 as isize;
    let fs = window.is_fullscreen().unwrap_or(false);
    compute_and_place(&state, main_hwnd, Some(&rect), fs)
}

/// 模态框/全屏切换后只需刷新可见性时使用上次 CSS 矩形。
#[tauri::command]
pub fn mpv_set_surface_visible(window: WebviewWindow, state: tauri::State<'_, Arc<MpvPlayerService>>, visible: bool) -> Result<(), String> {
    state.user_visible.store(visible, Ordering::SeqCst);
    let main_hwnd = window.hwnd().map_err(|e| e.to_string())?.0 as isize;
    let saved = state.last_css_rect.lock().ok().and_then(|g| g.clone());
    let fs = window.is_fullscreen().unwrap_or(false);
    compute_and_place(&state, main_hwnd, saved.as_ref(), fs)?;
    Ok(())
}

#[tauri::command]
pub fn mpv_set_cursor_hidden(window: WebviewWindow, hidden: bool) -> Result<(), String> {
    NATIVE_CURSOR_HIDDEN.store(hidden, Ordering::SeqCst);
    let child = window.app_handle().try_state::<Arc<MpvPlayerService>>().map(|s| s.child_hwnd.load(Ordering::SeqCst));
    let ch = child.unwrap_or(0) as isize;
    window
        .run_on_main_thread(move || unsafe {
            // 主线程立即设置光标句柄（SetCursor 仅作用于调用线程）
            if hidden {
                SetCursor(std::ptr::null_mut());
            } else {
                SetCursor(LoadCursorW(0, IDC_ARROW));
            }
            if ch != 0 {
                PostMessageW(ch, WM_SETCURSOR, ch as usize, 0x0200_0001);
            }
        })
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn mpv_stop(state: tauri::State<'_, Arc<MpvPlayerService>>, app: AppHandle) -> Result<(), String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let _g = st.cmd_lock.lock().map_err(|_| "lock".to_string())?;
        let (api, mpv) = get_mpv(&st)?;
        st.generation.fetch_add(1, Ordering::SeqCst);
        let _ = mpv.set_prop_flag(&api, "mute", true);
        mpv.cmd(&api, &["stop"])?;
        // 同步确认 path 已清空（文件句柄关闭）后才返回，替代前端固定 sleep 350ms
        let deadline = Instant::now() + Duration::from_secs(4);
        while Instant::now() < deadline {
            let cur_path = mpv.get_str(&api, "path");
            if cur_path.as_deref().unwrap_or("").is_empty() {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let _ = mpv.set_prop_flag(&api, "pause", true);
        if let Ok(mut sh) = st.shared.lock() {
            sh.time_pos = 0.0;
            sh.paused = true;
            sh.current_file_path.clear();
        }
        st.user_visible.store(false, Ordering::SeqCst);
        let main_hwnd = st.main_hwnd.load(Ordering::SeqCst) as isize;
        let ch = st.child_hwnd.load(Ordering::SeqCst) as isize;
        if ch != 0 {
            let _ = app.run_on_main_thread(move || unsafe {
                SetWindowPos(ch, 0, 0, 0, 800, 450, SWP_NOACTIVATE | SWP_HIDEWINDOW);
            });
            let _ = main_hwnd;
        }
        emit_state_now(&app, &st, "stopped");
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub fn mpv_get_state(state: tauri::State<'_, Arc<MpvPlayerService>>) -> MpvStateSnapshot {
    build_snapshot(&state, "poll")
}

#[tauri::command]
pub fn mpv_shutdown(state: tauri::State<'_, Arc<MpvPlayerService>>) {
    state.shutdown();
}

// ---------------------------------------------------------------------------
// 供 main.rs 挂载的钩子函数
// ---------------------------------------------------------------------------

pub fn on_main_window_event(app: &AppHandle, main_hwnd: isize, is_fullscreen: bool, event: &tauri::WindowEvent) {
    let Some(svc) = app.try_state::<Arc<MpvPlayerService>>() else { return };
    match event {
        tauri::WindowEvent::CloseRequested { .. } => {
            svc.shutdown();
        }
        tauri::WindowEvent::Resized(_) | tauri::WindowEvent::Moved(_) => {
            if main_hwnd != 0 {
                let saved = svc.last_css_rect.lock().ok().and_then(|g| g.clone());
                let _ = compute_and_place(&svc, main_hwnd, saved.as_ref(), is_fullscreen);
            }
        }
        _ => {}
    }
}

/// 全屏切换完成后延时重对齐（Tauri 全屏窗口尺寸切换有动画/系统异步过程）。
pub fn schedule_fullscreen_rect_sync(window: WebviewWindow) {
    let app = window.app_handle().clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(240));
        let app2 = app.clone();
        let _ = app.run_on_main_thread(move || {
            if let Some(svc) = app2.try_state::<Arc<MpvPlayerService>>() {
                let main_hwnd = window.hwnd().map(|h| h.0 as isize).unwrap_or(0);
                if main_hwnd != 0 {
                    let fs = window.is_fullscreen().unwrap_or(false);
                    let saved = svc.last_css_rect.lock().ok().and_then(|g| g.clone());
                    let _ = compute_and_place(&svc, main_hwnd, saved.as_ref(), fs);
                }
            }
        });
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn track(id: i64, kind: &str, ff_index: i64) -> MpvTrackInfo {
        MpvTrackInfo {
            id,
            kind: kind.to_string(),
            ff_index: Some(ff_index),
            lang: String::new(),
            title: String::new(),
            codec: if kind == "sub" { "subrip".to_string() } else { "h264".to_string() },
            image: false,
        }
    }

    #[test]
    fn resolve_sid_maps_ffindex_despite_interleaved_audio_streams() {
        // MKV: stream 0=video, 1=audio, 2=sub(eng, id=1), 3=audio, 4=sub(chi, id=2, bitmap)
        let tracks = vec![
            track(1, "video", 0),
            track(1, "audio", 1),
            track(1, "sub", 2),
            track(2, "audio", 3),
            MpvTrackInfo { codec: "hdmv_pgs_subtitle".to_string(), image: true, ..track(2, "sub", 4) },
        ];
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(4)), "2");
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(2)), "1");
    }

    #[test]
    fn resolve_sid_never_falls_back_to_auto() {
        let tracks = vec![
            track(1, "video", 0),
            track(1, "audio", 1),
            track(1, "sub", 2),
            track(2, "audio", 3),
        ];
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, None), "no");
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(99)), "no");
        // 音频/视频流 index 不可映射为字幕
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(1)), "no");
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(3)), "no");
        assert_eq!(resolve_sid_from_ffindex_in(&tracks, Some(0)), "no");
        // 空轨道表也返回 "no"
        assert_eq!(resolve_sid_from_ffindex_in(&[], Some(2)), "no");
        for v in [None, Some(0), Some(1), Some(99)] {
            assert_ne!(resolve_sid_from_ffindex_in(&tracks, v), "auto");
        }
    }
}
