#![recursion_limit = "256"]
//! 原型 A：libmpv HWND/wid 嵌入 Tauri 2 三栏工作区最小验证程序（独立于生产代码）。
//! 窗口标题 `ES_MPV_PROTO_A_HWND_54MIN`，绝不与生产窗口混淆。

mod mpv_ffi;

use mpv_ffi::{
    cstr_opt, err_text, HandleAddr, MpvApi, MpvEndFile, MpvEventProperty, MPV_EVENT_AUDIO_RECONFIG,
    MPV_EVENT_END_FILE, MPV_EVENT_FILE_LOADED, MPV_EVENT_LOG_MESSAGE, MPV_EVENT_PLAYBACK_RESTART,
    MPV_EVENT_PROPERTY_CHANGE, MPV_EVENT_SEEK, MPV_EVENT_SHUTDOWN, MPV_EVENT_VIDEO_RECONFIG,
    MPV_FORMAT_DOUBLE, MPV_FORMAT_FLAG, MPV_FORMAT_STRING,
};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::ffi::{c_char, c_int, c_void};
use std::cell::Cell;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow, WindowEvent};

// ---------------------------------------------------------------------------
// 纯 Win32 系统 API FFI（不受第三方 crate 版本影响）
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

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> isize;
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
    fn GetFocus() -> isize;
    fn GetGUIThreadInfo(id_thread: u32, info: *mut GuiThreadInfo) -> i32;
    fn GetForegroundWindow() -> isize;
    fn GetCursorPos(pt: *mut PointWin) -> i32;
    fn WindowFromPoint(pt: PointWin) -> isize;
    fn GetParent(hwnd: isize) -> isize;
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

thread_local! { static IN_OUTER_HOOK: Cell<bool> = const { Cell::new(false) }; }
static PREV_PROC: OnceLock<Mutex<Option<(isize, isize)>>> = OnceLock::new();
static APP_HANDLE: OnceLock<AppHandle> = OnceLock::new();
static CURSOR_HIDDEN: AtomicBool = AtomicBool::new(false);
static LAST_MOUSE_MOVE_MS: AtomicI64 = AtomicI64::new(0);
static MPV_PAUSED_FOR_CURSOR: AtomicBool = AtomicBool::new(true);

fn prev_proc_lock() -> &'static Mutex<Option<(isize, isize)>> {
    PREV_PROC.get_or_init(|| Mutex::new(None))
}

unsafe fn apply_cursor(hidden: bool) {
    CURSOR_HIDDEN.store(hidden, Ordering::SeqCst);
    if hidden {
        SetCursor(std::ptr::null_mut());
    } else {
        let arrow = LoadCursorW(0, IDC_ARROW);
        SetCursor(arrow);
    }
}

unsafe extern "system" fn outer_child_proc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    // 防与 libmpv 自身 wndproc subclass 形成环路：同线程重入时直接交给系统默认过程
    let already = IN_OUTER_HOOK.with(|c| { let v = c.get(); c.set(true); v });
    if already {
        return unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) };
    }
    let result = outer_child_proc_inner(hwnd, msg, wparam, lparam);
    IN_OUTER_HOOK.with(|c| c.set(false));
    result
}

unsafe fn outer_child_proc_inner(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    match msg {
        WM_MOUSEACTIVATE => {
            // 点击原生视频窗口绝不激活窗口或夺走 WebView2 键盘焦点（React 快捷键持续生效）
            return MA_NOACTIVATE;
        }
        WM_SETCURSOR => {
            let hidden = CURSOR_HIDDEN.load(Ordering::SeqCst);
            apply_cursor(hidden);
            return 1;
        }
        WM_MOUSEMOVE => {
            LAST_MOUSE_MOVE_MS.store(now_ms(), Ordering::SeqCst);
            if CURSOR_HIDDEN.load(Ordering::SeqCst) {
                apply_cursor(false);
            }
        }
        WM_LBUTTONDBLCLK => {
            if let Some(app) = APP_HANDLE.get() {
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

unsafe extern "system" fn base_child_proc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn install_outer_hook(child_hwnd: isize) {
    if child_hwnd == 0 || unsafe { IsWindow(child_hwnd) } == 0 {
        return;
    }
    unsafe {
        let prev = SetWindowLongPtrW(child_hwnd, GWLP_WNDPROC, outer_child_proc as *const () as usize as isize);
        if prev != 0 && prev != outer_child_proc as *const () as usize as isize {
            if let Ok(mut g) = prev_proc_lock().lock() {
                *g = Some((child_hwnd, prev));
            }
        }
    }
}

fn create_video_child(main_hwnd: isize) -> Result<isize, String> {
    unsafe {
        let class_name = wide_null("ESMpvProtoVideoChildWnd");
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
        RegisterClassExW(&wcx); // 已注册时忽略返回值

        let hwnd = CreateWindowExW(
            0,
            class_name.as_ptr(),
            wide_null("mpv-video-child").as_ptr(),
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
            return Err("CreateWindowExW 创建专用视频子窗口失败".to_string());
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
    unsafe {
        EnumChildWindows(main_hwnd, enum_wv_cb, &mut list as *mut Vec<isize> as isize);
    }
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
// 共享状态结构
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Serialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct MpvShared {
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
    pub dwidth: i64,
    pub dheight: i64,
    pub container_fps: f64,
    pub aid: String,
    pub audio_channels: String,
    pub audio_format: String,
    pub audio_rate: i64,
    pub file_loaded_count: u64,
    pub last_file_loaded_wall_ms: i64,
    pub load_cmd_elapsed_ms: Option<f64>,
    pub last_seek_cmd_ms: f64,
    pub last_seek_wall_cmd_ms: i64,
    pub last_seek_target: Option<f64>,
    pub last_playback_restart_wall_ms: i64,
    pub last_playback_restart_pos: Option<f64>,
    pub end_file_count: u64,
    pub end_file_reason: Option<i32>,
    pub end_file_error: Option<i32>,
    pub time_emit_count: u64,
    pub last_error: Option<String>,
    pub current_file_path: String,
    pub key_logs: VecDeque<String>,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct TimePayload {
    time_pos: f64,
    duration: f64,
    paused: bool,
    seeking: bool,
    speed: f64,
    source: &'static str,
    emit_wall_ms: i64,
    emit_seq: u64,
}

pub struct ProtoState {
    pub api: Mutex<Option<Arc<MpvApi>>>,
    pub mpv: Mutex<Option<HandleAddr>>,
    pub child_hwnd: Mutex<isize>,
    pub main_hwnd: AtomicI64,
    pub webview_hwnd: AtomicI64,
    pub event_stop: Arc<AtomicBool>,
    pub event_handle: Mutex<Option<thread::JoinHandle<()>>>,
    pub cursor_stop: Arc<AtomicBool>,
    pub shared: Mutex<MpvShared>,
    pub last_windowed_css: Mutex<Option<CssRect>>,
    pub fullscreen: AtomicBool,
    pub fullscreen_transition: AtomicBool,
    pub open_seq: AtomicU64,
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
pub struct ChildRectInfo {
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
    pub is_window: bool,
    pub is_visible: bool,
    pub fullscreen: bool,
    pub child_is_descendant_of_main: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InitInfo {
    pub client_api_version: u64,
    pub mpv_version: String,
    pub ffmpeg_version: String,
    pub child_hwnd: i64,
    pub main_hwnd: i64,
    pub webview_hwnd: i64,
}

fn get_mpv(state: &ProtoState) -> Result<(Arc<MpvApi>, HandleAddr), String> {
    let api = state.api.lock().map_err(|_| "api lock".to_string())?.clone().ok_or_else(|| "libmpv 尚未初始化".to_string())?;
    let mpv = state.mpv.lock().map_err(|_| "mpv lock".to_string())?.ok_or_else(|| "libmpv 尚未初始化".to_string())?;
    Ok((api, mpv))
}

fn refresh_derived_props(api: &MpvApi, mpv: HandleAddr, sh: &mut MpvShared) {
    sh.hwdec_current = mpv.get_str(api, "hwdec-current").unwrap_or_else(|| "unknown".to_string());
    sh.video_codec = mpv.get_str(api, "video-codec").unwrap_or_default();
    sh.video_pix_fmt = mpv.get_str(api, "video-params/pixelformat").unwrap_or_default();
    sh.video_w = mpv.get_i64(api, "video-params/w").unwrap_or(0);
    sh.video_h = mpv.get_i64(api, "video-params/h").unwrap_or(0);
    sh.dwidth = mpv.get_i64(api, "dwidth").unwrap_or(sh.video_w);
    sh.dheight = mpv.get_i64(api, "dheight").unwrap_or(sh.video_h);
    sh.container_fps = mpv.get_double(api, "container-fps").unwrap_or(0.0);
    sh.aid = mpv.get_str(api, "aid").unwrap_or_else(|| "unknown".to_string());
    sh.audio_channels = mpv.get_str(api, "audio-params/hr-channels").unwrap_or_else(|| {
        mpv.get_i64(api, "audio-params/channel-count").map(|n| n.to_string()).unwrap_or_default()
    });
    sh.audio_format = mpv.get_str(api, "audio-params/format").unwrap_or_default();
    sh.audio_rate = mpv.get_i64(api, "audio-params/sample-rate").or_else(|| mpv.get_i64(api, "audio-params/samplerate")).unwrap_or(0);
    if let Some(d) = mpv.get_double(api, "duration") {
        if d > 0.0 {
            sh.duration = d;
        }
    }
}

fn compute_and_place(main_hwnd: isize, app: &AppHandle, css_rect: Option<&CssRect>, fullscreen: bool, visible: bool) -> Result<ChildRectInfo, String> {
    let child_hwnd = app.try_state::<Arc<ProtoState>>().and_then(|st| st.child_hwnd.lock().ok().map(|g| *g)).unwrap_or(0);
    if child_hwnd == 0 || unsafe { IsWindow(child_hwnd) } == 0 {
        return Err("视频子窗口无效".to_string());
    }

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
        let r = css_rect.ok_or_else(|| "windowed 模式缺少 CSS 矩形参数".to_string())?;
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

    Ok(ChildRectInfo {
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
        is_window: unsafe { IsWindow(child_hwnd) } != 0,
        is_visible: unsafe { IsWindowVisible(child_hwnd) } != 0,
        fullscreen,
        child_is_descendant_of_main: is_descendant_or_self(child_hwnd, main_hwnd),
    })
}

fn emit_time_now(app: &AppHandle, state: &ProtoState, force_reason: &str) {
    let snapshot = {
        let mut sh = match state.shared.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        sh.time_emit_count += 1;
        sh.clone()
    };
    let _ = force_reason;
    let _ = app.emit(
        "mpv://time",
        TimePayload {
            time_pos: snapshot.time_pos,
            duration: snapshot.duration,
            paused: snapshot.paused,
            seeking: snapshot.seeking,
            speed: snapshot.speed,
            source: "libmpv.time-pos",
            emit_wall_ms: now_ms(),
            emit_seq: snapshot.time_emit_count,
        },
    );
}

// ---------------------------------------------------------------------------
// Tauri Commands
// ---------------------------------------------------------------------------

#[tauri::command]
async fn proto_init(app: AppHandle, window: WebviewWindow, state: tauri::State<'_, Arc<ProtoState>>, dll_path: String) -> Result<InitInfo, String> {
    let _ = APP_HANDLE.set(app.clone());
    let st = state.inner().clone();
    let win = window.clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<InitInfo, String> {
        if st.mpv.lock().map_err(|_| "lock".to_string())?.is_some() {
            return Err("libmpv 已初始化（禁止重复初始化播放器）".to_string());
        }
        let main_hwnd = win.hwnd().map_err(|e| e.to_string())?.0 as isize;
        st.main_hwnd.store(main_hwnd as i64, Ordering::SeqCst);
        let wv = find_webview_hwnd(main_hwnd);
        st.webview_hwnd.store(wv as i64, Ordering::SeqCst);

        // 必须在主线程创建并安装初始钩子：子窗口所属线程需永久运行 Win32 消息循环，
        // 若建在 spawn_blocking 工作线程上，线程退出时系统会销毁窗口且无消息泵。
        let (cc_tx, cc_rx) = mpsc::sync_channel::<Result<isize, String>>(1);
        win.run_on_main_thread(move || {
            let r = create_video_child(main_hwnd);
            if let Ok(ch) = r {
                install_outer_hook(ch);
            }
            let _ = cc_tx.send(r);
        }).map_err(|e| format!("run_on_main_thread 创建子窗口失败：{}", e))?;
        let child_hwnd = cc_rx.recv_timeout(Duration::from_secs(10)).map_err(|e| format!("等待主线程创建子窗口超时：{}", e))??;
        if let Ok(mut g) = st.child_hwnd.lock() {
            *g = child_hwnd;
        }

        let api = unsafe { MpvApi::load(&dll_path)? };
        let mpv = HandleAddr(unsafe { (api.create)() } as usize);
        if mpv.0 == 0 {
            unsafe { DestroyWindow(child_hwnd) };
            return Err("mpv_create 返回空指针".to_string());
        }

        // wid 必须在 mpv_initialize 之前设置；关闭默认按键与 OSC，保持中文路径用 UTF-8 原样传参
        let wid_str = child_hwnd.to_string();
        let opts: Vec<(&str, &str)> = vec![
            ("wid", wid_str.as_str()),
            ("vo", "gpu"),
            ("gpu-api", "auto"),
            ("hwdec", "auto"),
            ("input-default-bindings", "no"),
            ("input-vo-keyboard", "no"),
            ("osc", "no"),
            ("osd-level", "0"),
            ("terminal", "no"),
            ("keep-open", "yes"),
            ("screen", "0"),
            ("sub-auto", "no"), // 字幕由 English Shadow 字幕面板负责，避免 libmpv 自动外挂字幕与字幕面板双轨混淆
        ];
        for (k, v) in &opts {
            mpv.set_opt(&api, k, v)?;
        }

        let init_rc = unsafe { (api.initialize)(mpv.ctx()) };
        if init_rc < 0 {
            unsafe { (api.terminate_destroy)(mpv.ctx()) };
            unsafe { DestroyWindow(child_hwnd) };
            return Err(format!("mpv_initialize 失败：{}", err_text(&api, init_rc)));
        }

        install_outer_hook(child_hwnd);
        let _ = mpv.set_opt(&api, "input-default-bindings", "no"); // 再验证
        let _ = unsafe { (api.request_log_messages)(mpv.ctx(), b"info\0".as_ptr() as *const c_char) };

        let mpv_version = mpv.get_str(&api, "mpv-version").unwrap_or_default();
        let ffmpeg_version = mpv.get_str(&api, "ffmpeg-version").unwrap_or_default();
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            sh.mpv_version = mpv_version.clone();
            sh.ffmpeg_version = ffmpeg_version.clone();
            sh.paused = true;
        }

        // Observe properties
        mpv.observe(&api, 101, "time-pos", MPV_FORMAT_DOUBLE)?;
        mpv.observe(&api, 102, "duration", MPV_FORMAT_DOUBLE)?;
        mpv.observe(&api, 103, "pause", MPV_FORMAT_FLAG)?;
        mpv.observe(&api, 104, "speed", MPV_FORMAT_DOUBLE)?;
        mpv.observe(&api, 105, "hwdec-current", MPV_FORMAT_STRING)?;

        if let Ok(mut g) = st.api.lock() {
            *g = Some(api.clone());
        }
        if let Ok(mut g) = st.mpv.lock() {
            *g = Some(mpv);
        }

        let client_api_version = unsafe { (api.client_api_version)() } as u64;
        st.event_stop.store(false, Ordering::SeqCst);
        let st_ev = st.clone();
        let app_ev = app.clone();
        let handle = thread::spawn(move || {
            let mut last_emit = Instant::now() - Duration::from_millis(200);
            let mut last_emit_time = -1.0_f64;
            let mut last_poll = Instant::now() - Duration::from_millis(500);
            let mut paused_prev = true;
            loop {
                if st_ev.event_stop.load(Ordering::Relaxed) {
                    break;
                }
                let ev_ptr = unsafe { (api.wait_event)(mpv.ctx(), 0.02) };
                let mut force_emit = false;
                if !ev_ptr.is_null() {
                    let ev = unsafe { &*ev_ptr };
                    match ev.event_id {
                        MPV_EVENT_SHUTDOWN => break,
                        MPV_EVENT_LOG_MESSAGE => {
                            if !ev.data.is_null() {
                                let lm = unsafe { &*(ev.data as *const mpv_ffi::MpvEventLogMessage) };
                                let prefix = cstr_opt(lm.prefix);
                                let text = cstr_opt(lm.text);
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    let keep = text.contains("hwdec") || text.contains("Using hardware")
                                        || text.contains("Using software") || text.contains("d3d11")
                                        || prefix.starts_with("vd") || prefix.starts_with("vo")
                                        || text.contains("Fallback") || text.contains("decoder")
                                        || text.contains("error") || text.contains("Error")
                                        || text.contains("Opening") || text.contains("AO:") || text.contains("VO:");
                                    if keep {
                                        if sh.key_logs.len() >= 160 {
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
                                sh.last_file_loaded_wall_ms = now_ms();
                                refresh_derived_props(&api, mpv, &mut sh);
                                if let Some(tp) = mpv.get_double(&api, "time-pos") {
                                    sh.time_pos = tp;
                                }
                            }
                            let app_h = app_ev.clone();
                            let ch = child_hwnd;
                            let _ = app_h.run_on_main_thread(move || install_outer_hook(ch));
                            force_emit = true;
                        }
                        MPV_EVENT_VIDEO_RECONFIG => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                refresh_derived_props(&api, mpv, &mut sh);
                            }
                            let app_h = app_ev.clone();
                            let ch = child_hwnd;
                            let _ = app_h.run_on_main_thread(move || install_outer_hook(ch));
                            force_emit = true;
                        }
                        MPV_EVENT_AUDIO_RECONFIG => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.audio_channels = mpv.get_str(&api, "audio-params/hr-channels").unwrap_or_default();
                                sh.audio_format = mpv.get_str(&api, "audio-params/format").unwrap_or_default();
                            }
                        }
                        MPV_EVENT_SEEK => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                if let Some(tp) = mpv.get_double(&api, "time-pos") {
                                    sh.time_pos = tp;
                                }
                            }
                            force_emit = true;
                        }
                        MPV_EVENT_PLAYBACK_RESTART => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.last_playback_restart_wall_ms = now_ms();
                                sh.seeking = false;
                                if let Some(tp) = mpv.get_double(&api, "time-pos") {
                                    sh.time_pos = tp;
                                    sh.last_playback_restart_pos = Some(tp);
                                }
                            }
                            force_emit = true;
                        }
                        MPV_EVENT_END_FILE => {
                            if !ev.data.is_null() {
                                let ef = unsafe { &*(ev.data as *const MpvEndFile) };
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    sh.end_file_count += 1;
                                    sh.end_file_reason = Some(ef.reason);
                                    sh.end_file_error = if ef.error != 0 { Some(ef.error) } else { None };
                                    if ef.error != 0 {
                                        sh.last_error = Some(format!("end-file error={} ({})", ef.error, err_text(&api, ef.error)));
                                    }
                                }
                            }
                            force_emit = true;
                        }
                        MPV_EVENT_PROPERTY_CHANGE => {
                            if !ev.data.is_null() {
                                let p = unsafe { &*(ev.data as *const MpvEventProperty) };
                                let pname = cstr_opt(p.name);
                                // 注意 PROPERTY_CHANGE 事件内 data 归 mpv 所有，绝不 free
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    match pname.as_str() {
                                        "time-pos" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() {
                                                sh.time_pos = v;
                                            }
                                        }
                                        "duration" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 {
                                                sh.duration = v;
                                            }
                                        }
                                        "speed" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 {
                                                sh.speed = v;
                                            }
                                        }
                                        "pause" if p.format == MPV_FORMAT_FLAG && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const c_int) } != 0;
                                            sh.paused = v;
                                            MPV_PAUSED_FOR_CURSOR.store(v, Ordering::Relaxed);
                                        }
                                        "hwdec-current" if p.format == MPV_FORMAT_STRING && !p.data.is_null() => {
                                            let sptr = unsafe { *(p.data as *const *const c_char) };
                                            sh.hwdec_current = cstr_opt(sptr);
                                        }
                                        _ => {}
                                    }
                                }
                                if pname == "pause" || pname == "hwdec-current" {
                                    force_emit = true;
                                }
                            }
                        }
                        _ => {}
                    }
                }

                if last_poll.elapsed() >= Duration::from_millis(50) {
                    last_poll = Instant::now();
                    let sk_now = mpv.get_flag(&api, "seeking").unwrap_or(false);
                    if let Some(tp) = mpv.get_double(&api, "time-pos") {
                        if tp.is_finite() {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                sh.time_pos = tp;
                                sh.seeking = sk_now;
                            }
                        }
                    }
                    let pflag = mpv.get_flag(&api, "pause").unwrap_or(true);
                    if pflag != paused_prev {
                        paused_prev = pflag;
                        MPV_PAUSED_FOR_CURSOR.store(pflag, Ordering::Relaxed);
                        if let Ok(mut sh) = st_ev.shared.lock() {
                            sh.paused = pflag;
                        }
                        force_emit = true;
                    }
                }

                if force_emit || (last_emit.elapsed() >= Duration::from_millis(45)) {
                    if force_emit || (sh_time(&st_ev) - last_emit_time).abs() > 0.0001 {
                        emit_time_now(&app_ev, &st_ev, if force_emit { "event" } else { "tick" });
                        last_emit = Instant::now();
                        last_emit_time = sh_time(&st_ev);
                    }
                }
            }
        });
        if let Ok(mut g) = st.event_handle.lock() {
            *g = Some(handle);
        }

        // 光标定时器线程：仅当指针位于视频子窗口内且主窗口在前台时，播放静止 2s 隐藏、移动立即显示、暂停始终显示
        st.cursor_stop.store(false, Ordering::SeqCst);
        let st_cur = st.clone();
        thread::spawn(move || {
            while !st_cur.cursor_stop.load(Ordering::Relaxed) {
                thread::sleep(Duration::from_millis(50));
                let paused = MPV_PAUSED_FOR_CURSOR.load(Ordering::Relaxed);
                let idle_ms = now_ms() - LAST_MOUSE_MOVE_MS.load(Ordering::Relaxed);
                let mut pt = PointWin { x: 0, y: 0 };
                let child = st_cur.child_hwnd.lock().map(|g| *g).unwrap_or(0);
                let main_h = st_cur.main_hwnd.load(Ordering::SeqCst) as isize;
                let mut over_video = false;
                unsafe {
                    if GetCursorPos(&mut pt) != 0 && child != 0 {
                        let under = WindowFromPoint(pt);
                        over_video = is_descendant_or_self(under, child) && GetForegroundWindow() == main_h;
                    }
                }
                let should_hide = over_video && !paused && idle_ms > 2000;
                let cur_hidden = CURSOR_HIDDEN.load(Ordering::Relaxed);
                // SetCursor 只作用于调用线程；必须投递 WM_SETCURSOR 到主线程消息泵执行 SetCursor。
                if should_hide != cur_hidden || should_hide {
                    CURSOR_HIDDEN.store(should_hide, Ordering::Relaxed);
                    if child != 0 {
                        unsafe { PostMessageW(child, WM_SETCURSOR, child as usize, 0x0200_0001) };
                    }
                }
            }
        });

        Ok(InitInfo {
            client_api_version,
            mpv_version,
            ffmpeg_version,
            child_hwnd: child_hwnd as i64,
            main_hwnd: main_hwnd as i64,
            webview_hwnd: wv as i64,
        })
    })
    .await
    .map_err(|e| format!("proto_init join 失败：{}", e))?
}

fn sh_time(st: &ProtoState) -> f64 {
    st.shared.lock().map(|s| s.time_pos).unwrap_or(0.0)
}

#[tauri::command]
async fn proto_open_video(app: AppHandle, state: tauri::State<'_, Arc<ProtoState>>, path: String) -> Result<serde_json::Value, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (api, mpv) = get_mpv(&st)?;
        let (api_c, mpv_c) = (api.clone(), mpv);
        // 先复位播放/静音状态确保新文件干净
        let _ = mpv_c.set_prop_flag(&api_c, "mute", false);
        let _ = mpv_c.set_prop_flag(&api_c, "pause", false);
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            sh.current_file_path = path.clone();
            sh.end_file_reason = None;
            sh.end_file_error = None;
            sh.last_error = None;
        }
        let t0 = Instant::now();
        let rc = mpv_c.cmd(&api_c, &["loadfile", path.as_str(), "replace"]);
        let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        match rc {
            Ok(()) => {
                if let Ok(mut sh) = st.shared.lock() {
                    sh.load_cmd_elapsed_ms = Some(elapsed_ms);
                }
                let app_d = app.clone();
                let st_d = st.clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_millis(650));
                    let ch = st_d.child_hwnd.lock().map(|g| *g).unwrap_or(0);
                    if ch != 0 {
                        let _ = app_d.run_on_main_thread(move || install_outer_hook(ch));
                    }
                });
                Ok(serde_json::json!({ "ok": true, "loadCmdElapsedMs": elapsed_ms, "path": path }))
            }
            Err(e) => {
                if let Ok(mut sh) = st.shared.lock() {
                    sh.last_error = Some(e.clone());
                }
                Err(e)
            }
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn proto_play(state: tauri::State<'_, Arc<ProtoState>>) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let r = mpv.set_prop_flag(&api, "pause", false);
    MPV_PAUSED_FOR_CURSOR.store(false, Ordering::Relaxed);
    r
}

#[tauri::command]
async fn proto_pause(state: tauri::State<'_, Arc<ProtoState>>) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let r = mpv.set_prop_flag(&api, "pause", true);
    MPV_PAUSED_FOR_CURSOR.store(true, Ordering::Relaxed);
    r
}

#[tauri::command]
async fn proto_toggle_pause(state: tauri::State<'_, Arc<ProtoState>>) -> Result<bool, String> {
    let (api, mpv) = get_mpv(&state)?;
    let cur = mpv.get_flag(&api, "pause").unwrap_or(false);
    let next = !cur;
    mpv.set_prop_flag(&api, "pause", next)?;
    MPV_PAUSED_FOR_CURSOR.store(next, Ordering::Relaxed);
    Ok(next)
}

#[tauri::command]
async fn proto_seek(state: tauri::State<'_, Arc<ProtoState>>, sec: f64, exact: Option<bool>) -> Result<serde_json::Value, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (api, mpv) = get_mpv(&st)?;
        let exact_mode = exact.unwrap_or(true);
        let mode = if exact_mode { "absolute+exact" } else { "absolute" };
        let sec_s = format!("{:.6}", sec);
        {
            if let Ok(mut sh) = st.shared.lock() {
                sh.last_seek_target = Some(sec);
            }
        }
        let t0 = Instant::now();
        mpv.cmd(&api, &["seek", sec_s.as_str(), mode])?;
        let ms = t0.elapsed().as_secs_f64() * 1000.0;
        if let Ok(mut sh) = st.shared.lock() {
            sh.last_seek_cmd_ms = ms;
            sh.last_seek_wall_cmd_ms = now_ms();
        }
        Ok(serde_json::json!({ "ok": true, "seekCmdElapsedMs": ms, "targetSec": sec, "mode": mode }))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn proto_seek_relative(state: tauri::State<'_, Arc<ProtoState>>, delta: f64) -> Result<serde_json::Value, String> {
    let (api, mpv) = get_mpv(&state)?;
    let d = format!("{:.6}", delta);
    let mode = "relative+exact";
    let t0 = Instant::now();
    mpv.cmd(&api, &["seek", d.as_str(), mode])?;
    let ms = t0.elapsed().as_secs_f64() * 1000.0;
    if let Ok(mut sh) = state.shared.lock() {
        sh.last_seek_cmd_ms = ms;
    }
    Ok(serde_json::json!({ "seekCmdElapsedMs": ms }))
}

#[tauri::command]
fn proto_set_speed(state: tauri::State<'_, Arc<ProtoState>>, speed: f64) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_double(&api, "speed", speed)
}

#[tauri::command]
fn proto_set_mute(state: tauri::State<'_, Arc<ProtoState>>, mute: bool) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_flag(&api, "mute", mute)
}

#[tauri::command]
fn proto_set_aid(state: tauri::State<'_, Arc<ProtoState>>, aid: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_str(&api, "aid", &aid)
}

#[tauri::command]
fn proto_set_audio_channels(state: tauri::State<'_, Arc<ProtoState>>, channels: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_str(&api, "audio-channels", &channels)
}

#[tauri::command]
fn proto_set_hwdec(state: tauri::State<'_, Arc<ProtoState>>, hwdec: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.set_prop_str(&api, "hwdec", &hwdec)
}

#[tauri::command]
fn proto_show_osd(state: tauri::State<'_, Arc<ProtoState>>, text: String) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    mpv.cmd(&api, &["show-text", text.as_str(), "2000"])
}

#[tauri::command]
fn proto_sync_rect(window: WebviewWindow, state: tauri::State<'_, Arc<ProtoState>>, rect: CssRect, visible: Option<bool>) -> Result<ChildRectInfo, String> {
    if let Ok(mut g) = state.last_windowed_css.lock() {
        *g = Some(rect.clone());
    }
    compute_and_place(window.hwnd().map_err(|e| e.to_string())?.0 as isize, window.app_handle(), Some(&rect), false, visible.unwrap_or(true))
}

#[tauri::command]
async fn proto_set_fullscreen(window: WebviewWindow, state: tauri::State<'_, Arc<ProtoState>>, enabled: bool) -> Result<ChildRectInfo, String> {
    let st = state.inner().clone();
    let win = window.clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<ChildRectInfo, String> {
        st.fullscreen_transition.store(true, Ordering::SeqCst);
        let res = (|| -> Result<ChildRectInfo, String> {
            win.set_fullscreen(enabled).map_err(|e| format!("set_fullscreen 失败：{}", e))?;
            thread::sleep(Duration::from_millis(260));
            st.fullscreen.store(enabled, Ordering::SeqCst);
            let saved = st.last_windowed_css.lock().ok().and_then(|g| g.clone());
            compute_and_place(win.hwnd().map_err(|e| e.to_string())?.0 as isize, win.app_handle(), saved.as_ref(), enabled, true)
        })();
        st.fullscreen_transition.store(false, Ordering::SeqCst);
        res
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn proto_get_state(state: tauri::State<'_, Arc<ProtoState>>) -> serde_json::Value {
    let mut snap = state.shared.lock().map(|g| g.clone()).unwrap_or_default();
    let mut live_paused = snap.paused;
    let mut live_mute = snap.mute;
    if let Ok((api, mpv)) = get_mpv(&state) {
        if let Some(tp) = mpv.get_double(&api, "time-pos") {
            snap.time_pos = tp;
        }
        if let Some(d) = mpv.get_double(&api, "duration") {
            if d > 0.0 {
                snap.duration = d;
            }
        }
        if let Some(p) = mpv.get_flag(&api, "pause") {
            live_paused = p;
            snap.paused = p;
        }
        if let Some(m) = mpv.get_flag(&api, "mute") {
            live_mute = m;
            snap.mute = m;
        }
        snap.hwdec_current = mpv.get_str(&api, "hwdec-current").unwrap_or(snap.hwdec_current.clone());
        snap.aid = mpv.get_str(&api, "aid").unwrap_or(snap.aid.clone());
        snap.speed = mpv.get_double(&api, "speed").unwrap_or(snap.speed);
    }
    let frame_drop_count = get_mpv(&state).ok().and_then(|(a, m)| m.get_i64(&a, "frame-drop-count"));
    let decoder_frame_drop_count = get_mpv(&state).ok().and_then(|(a, m)| m.get_i64(&a, "decoder-frame-drop-count"));
    let audio_timestamp = get_mpv(&state).ok().and_then(|(a, m)| m.get_double(&a, "audio-timestamp"));
    let child = state.child_hwnd.lock().map(|g| *g).unwrap_or(0);
    let main_hwnd = state.main_hwnd.load(Ordering::SeqCst) as isize;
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
    let foreground = unsafe { GetForegroundWindow() };
    serde_json::json!({
        "timePos": snap.time_pos,
        "seeking": get_mpv(&state).ok().and_then(|(a, m)| m.get_flag(&a, "seeking")).unwrap_or(false),
        "lastPlaybackRestartPos": snap.last_playback_restart_pos,
        "frameDropCount": frame_drop_count,
        "decoderFrameDropCount": decoder_frame_drop_count,
        "audioTimestamp": audio_timestamp,
        "duration": snap.duration,
        "paused": live_paused,
        "mute": live_mute,
        "speed": snap.speed,
        "hwdecCurrent": snap.hwdec_current,
        "videoCodec": snap.video_codec,
        "videoPixFmt": snap.video_pix_fmt,
        "videoW": snap.video_w,
        "videoH": snap.video_h,
        "dwidth": snap.dwidth,
        "dheight": snap.dheight,
        "containerFps": snap.container_fps,
        "aid": snap.aid,
        "audioChannels": snap.audio_channels,
        "audioOutChannels": get_mpv(&state).ok().and_then(|(a, m)| m.get_str(&a, "audio-out-params/hr-channels")).unwrap_or_default(),
        "audioFormat": snap.audio_format,
        "audioRate": snap.audio_rate,
        "fileLoadedCount": snap.file_loaded_count,
        "loadCmdElapsedMs": snap.load_cmd_elapsed_ms,
        "lastFileLoadedWallMs": snap.last_file_loaded_wall_ms,
        "lastSeekCmdMs": snap.last_seek_cmd_ms,
        "lastSeekTarget": snap.last_seek_target,
        "lastPlaybackRestartWallMs": snap.last_playback_restart_wall_ms,
        "endFileCount": snap.end_file_count,
        "endFileReason": snap.end_file_reason,
        "endFileError": snap.end_file_error,
        "timeEmitCount": snap.time_emit_count,
        "lastError": snap.last_error,
        "currentFilePath": snap.current_file_path,
        "mpvVersion": snap.mpv_version,
        "ffmpegVersion": snap.ffmpeg_version,
        "keyLogs": snap.key_logs.iter().collect::<Vec<_>>(),
        "cursorHidden": CURSOR_HIDDEN.load(Ordering::SeqCst),
        "childHwnd": child,
        "childRect": {
            "left": cr.left, "top": cr.top,
            "width": cr.right - cr.left, "height": cr.bottom - cr.top
        },
        "childIsDescendantOfMain": is_descendant_or_self(child, main_hwnd),
        "focusHwnd": focus,
        "focusInsideMainWindow": is_descendant_or_self(focus, main_hwnd) || focus == 0,
        "focusIsVideoChild": focus == child && child != 0,
        "foregroundHwnd": foreground,
        "isForegroundWindow": foreground == main_hwnd,
        "fullscreen": state.fullscreen.load(Ordering::SeqCst),
    })
}


#[tauri::command]
fn proto_read_srt_cues(path: String) -> Result<Vec<serde_json::Value>, String> {
    let raw = std::fs::read(&path).map_err(|e| format!("读取字幕失败：{}", e))?;
    let text = String::from_utf8(raw.clone()).map_err(|e| format!("字幕非 UTF-8：{}", e))?;
    let mut cues = Vec::new();
    for block in text.replace("\r\n", "\n").split("\n\n") {
        let lines: Vec<&str> = block.lines().filter(|l| !l.trim().is_empty()).collect();
        if lines.is_empty() { continue; }
        let arrow_idx = lines.iter().position(|l| l.contains("-->"));
        if let Some(ai) = arrow_idx {
            let parts: Vec<&str> = lines[ai].split("-->").collect();
            if parts.len() < 2 { continue; }
            let parse_t = |s: &str| -> Option<f64> {
                let clean = s.trim().split(' ').next()?.replace(',', ".");
                let ps: Vec<&str> = clean.split(':').collect();
                if ps.len() != 3 { return None; }
                let h: f64 = ps[0].parse().ok()?;
                let m: f64 = ps[1].parse().ok()?;
                let sec: f64 = ps[2].parse().ok()?;
                Some(h * 3600.0 + m * 60.0 + sec)
            };
            if let (Some(st), Some(et)) = (parse_t(parts[0]), parse_t(parts[1])) {
                let body = lines[ai + 1..].join(" ");
                let idx = cues.len();
                cues.push(serde_json::json!({
                    "id": format!("srt_{}", idx),
                    "startSec": st,
                    "endSec": et,
                    "text": body,
                }));
            }
        }
    }
    Ok(cues)
}

#[tauri::command]
fn proto_diagnose_keys() -> serde_json::Value {
    serde_json::json!({ "cursorHidden": CURSOR_HIDDEN.load(Ordering::SeqCst) })
}

fn cleanup_proto(state: &ProtoState) {
    state.event_stop.store(true, Ordering::SeqCst);
    state.cursor_stop.store(true, Ordering::SeqCst);
    if let Ok(mut g) = state.event_handle.lock() {
        if let Some(h) = g.take() {
            let _ = h.join();
        }
    }
    let api_opt = state.api.lock().ok().and_then(|g| g.clone());
    let mpv_opt = state.mpv.lock().ok().and_then(|mut g| g.take());
    if let (Some(api), Some(mpv)) = (api_opt, mpv_opt) {
        unsafe { (api.terminate_destroy)(mpv.ctx()) };
    }
    if let Ok(mut g) = state.child_hwnd.lock() {
        if *g != 0 {
            unsafe { DestroyWindow(*g) };
            *g = 0;
        }
    }
}

fn main() {
    let proto_state = Arc::new(ProtoState {
        api: Mutex::new(None),
        mpv: Mutex::new(None),
        child_hwnd: Mutex::new(0),
        main_hwnd: AtomicI64::new(0),
        webview_hwnd: AtomicI64::new(0),
        event_stop: Arc::new(AtomicBool::new(false)),
        event_handle: Mutex::new(None),
        cursor_stop: Arc::new(AtomicBool::new(false)),
        shared: Mutex::new(MpvShared::default()),
        last_windowed_css: Mutex::new(None),
        fullscreen: AtomicBool::new(false),
        fullscreen_transition: AtomicBool::new(false),
        open_seq: AtomicU64::new(0),
    });
    let state_for_exit = proto_state.clone();

    tauri::Builder::default()
        .manage(proto_state)
        .on_window_event(move |window, event| {
            match event {
                WindowEvent::CloseRequested { .. } => {
                    cleanup_proto(&state_for_exit);
                }
                WindowEvent::Resized(_) | WindowEvent::Moved(_) => {
                    if !state_for_exit.fullscreen_transition.load(Ordering::SeqCst)
                        && !state_for_exit.fullscreen.load(Ordering::SeqCst)
                    {
                        let saved = state_for_exit.last_windowed_css.lock().ok().and_then(|g| g.clone());
                        if let Some(r) = saved {
                            let _ = compute_and_place(window.hwnd().map(|h| h.0 as isize).unwrap_or(0), window.app_handle(), Some(&r), false, true);
                        }
                    }
                }
                _ => {}
            }
        })
        .invoke_handler(tauri::generate_handler![
            proto_init,
            proto_open_video,
            proto_play,
            proto_pause,
            proto_toggle_pause,
            proto_seek,
            proto_seek_relative,
            proto_set_speed,
            proto_set_mute,
            proto_set_aid,
            proto_set_audio_channels,
            proto_set_hwdec,
            proto_show_osd,
            proto_sync_rect,
            proto_set_fullscreen,
            proto_get_state,
            proto_diagnose_keys,
            proto_read_srt_cues,
        ])
        .build(tauri::generate_context!())
        .expect("构建原型 Tauri 应用失败")
        .run(|_app, event| {
            if let tauri::RunEvent::Exit = event {
                // 兜底：若窗口直接销毁已清理则幂等
            }
        });
}
