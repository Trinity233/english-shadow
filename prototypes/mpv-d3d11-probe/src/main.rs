#![recursion_limit = "256"]
//! 原型 B：libmpv D3D11 Render API（mpv_render_context_create + MPV_RENDER_API_TYPE_D3D11）嵌入验证。
//! 严格遵循官方 render.h / render_d3d11.h：
//! - 不使用 wid（vo=libmpv），渲染到调用方创建的 ID3D11Texture2D；
//! - D3D11 Device 绝不带 D3D11_CREATE_DEVICE_SINGLETHREADED；
//! - 更新回调内不调用任何 libmpv API、不取锁、不分配内存，仅置原子标志 + SetEvent；
//! - immediate context 只由专用渲染线程使用；mpv_render_context_free 先于 mpv_terminate_destroy。

mod mpv_ffi;

use mpv_ffi::{
    cstr_opt, err_text, HandleAddr, MpvApi, MpvD3D11Fbo, MpvD3D11InitParams, MpvEndFile, MpvEventProperty,
    MpvRenderParam, MPV_EVENT_AUDIO_RECONFIG, MPV_EVENT_END_FILE, MPV_EVENT_FILE_LOADED,
    MPV_EVENT_LOG_MESSAGE, MPV_EVENT_PLAYBACK_RESTART, MPV_EVENT_PROPERTY_CHANGE, MPV_EVENT_SEEK,
    MPV_EVENT_SHUTDOWN, MPV_EVENT_VIDEO_RECONFIG, MPV_FORMAT_DOUBLE, MPV_FORMAT_FLAG, MPV_FORMAT_STRING,
    MPV_RENDER_PARAM_ADVANCED_CONTROL, MPV_RENDER_PARAM_API_TYPE, MPV_RENDER_PARAM_D3D11_FBO, MPV_RENDER_PARAM_D3D11_INIT_PARAMS,
    MPV_RENDER_UPDATE_FRAME,
};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::ffi::{c_char, c_int, c_void};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, LazyLock, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, WebviewWindow, WindowEvent};
use windows::core::Interface;
use windows::Win32::Foundation::{HWND, HMODULE};
use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_HARDWARE, D3D_FEATURE_LEVEL};
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D, D3D11_BIND_RENDER_TARGET,
    D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE,
    D3D11_TEXTURE2D_DESC, D3D11_USAGE_DEFAULT, D3D11_USAGE_STAGING,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_ALPHA_MODE_IGNORE, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_SAMPLE_DESC,
};
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory2, IDXGIAdapter, IDXGIFactory2, IDXGIOutput, IDXGISwapChain1, DXGI_CREATE_FACTORY_FLAGS,
    DXGI_PRESENT, DXGI_SCALING_NONE, DXGI_SWAP_CHAIN_DESC1, DXGI_SWAP_CHAIN_FLAG, DXGI_SWAP_EFFECT_FLIP_DISCARD,
    DXGI_USAGE_RENDER_TARGET_OUTPUT,
};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_MULTITHREADED};

// ---------------------------------------------------------------------------
// Win32 窗口 / 同步 FFI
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
    fn GetCurrentThreadId() -> u32;
    fn CreateEventW(attrs: *mut c_void, manual_reset: i32, initial_state: i32, name: *const u16) -> isize;
    fn SetEvent(event: isize) -> i32;
    fn ResetEvent(event: isize) -> i32;
    fn WaitForSingleObject(event: isize, ms: u32) -> u32;
    fn CloseHandle(h: isize) -> i32;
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
    fn EnumChildWindows(parent: isize, cb: unsafe extern "system" fn(isize, isize) -> i32, lparam: isize) -> i32;
    fn GetClassNameW(hwnd: isize, buf: *mut u16, max_count: i32) -> i32;
    fn IsWindowVisible(hwnd: isize) -> i32;
    fn IsWindow(hwnd: isize) -> i32;
    fn GetParent(hwnd: isize) -> isize;
    fn GetGUIThreadInfo(id_thread: u32, info: *mut GuiThreadInfo) -> i32;
    fn GetForegroundWindow() -> isize;
    fn GetCursorPos(pt: *mut PointWin) -> i32;
    fn WindowFromPoint(pt: PointWin) -> isize;
    fn LoadCursorW(instance: isize, name: *const u16) -> *mut c_void;
    fn SetCursor(cursor: *mut c_void) -> *mut c_void;
    fn MonitorFromWindow(hwnd: isize, flags: u32) -> isize;
    fn GetMonitorInfoW(hmon: isize, info: *mut MonitorInfoW) -> i32;
}

const WS_CHILD: u32 = 0x4000_0000;
const WS_CLIPSIBLINGS: u32 = 0x0200_0000;
const MA_NOACTIVATE: isize = 3;
const WM_MOUSEACTIVATE: u32 = 0x0021;
const WM_SETCURSOR: u32 = 0x0020;
const WM_MOUSEMOVE: u32 = 0x0200;
const WM_LBUTTONDBLCLK: u32 = 0x0203;
const SWP_NOACTIVATE: u32 = 0x0010;
const SWP_SHOWWINDOW: u32 = 0x0040;
const IDC_ARROW: *const u16 = 32512usize as *const u16;

fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
}
fn wide_null(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

static APP_HANDLE: OnceLock<AppHandle> = OnceLock::new();
static CURSOR_HIDDEN: AtomicBool = AtomicBool::new(false);
static LAST_MOUSE_MOVE_MS: AtomicI64 = AtomicI64::new(0);
static MPV_PAUSED_FOR_CURSOR: AtomicBool = AtomicBool::new(true);

unsafe extern "system" fn video_child_proc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    match msg {
        WM_MOUSEACTIVATE => return MA_NOACTIVATE,
        WM_SETCURSOR => {
            unsafe {
                if CURSOR_HIDDEN.load(Ordering::Relaxed) {
                    SetCursor(std::ptr::null_mut());
                } else {
                    SetCursor(LoadCursorW(0, IDC_ARROW));
                }
            }
            return 1;
        }
        WM_MOUSEMOVE => {
            LAST_MOUSE_MOVE_MS.store(now_ms(), Ordering::Relaxed);
            if CURSOR_HIDDEN.load(Ordering::Relaxed) {
                unsafe { SetCursor(LoadCursorW(0, IDC_ARROW)) };
                CURSOR_HIDDEN.store(false, Ordering::Relaxed);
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
    unsafe { DefWindowProcW_fallback(hwnd, msg, wparam, lparam) }
}

#[link(name = "user32")]
extern "system" {
    fn DefWindowProcW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
}
unsafe fn DefWindowProcW_fallback(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn create_video_child(main_hwnd: isize) -> Result<isize, String> {
    unsafe {
        let class_name = wide_null("ESMpvProtoBD3D11ChildWnd");
        let hinst = GetModuleHandleW(std::ptr::null());
        let wcx = WndClassExW {
            cb_size: std::mem::size_of::<WndClassExW>() as u32,
            style: 0x0001 | 0x0002 | 0x0008,
            lpfn_wnd_proc: Some(video_child_proc),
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
            wide_null("mpv-d3d11-render-child").as_ptr(),
            WS_CHILD | WS_CLIPSIBLINGS,
            0, 0, 800, 450,
            main_hwnd, 0, hinst, std::ptr::null_mut(),
        );
        if hwnd == 0 {
            return Err("CreateWindowExW 创建 D3D11 子窗口失败".to_string());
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
// 共享状态与渲染统计
// ---------------------------------------------------------------------------

pub struct RenderStats {
    pub update_cb_calls: AtomicU64,
    pub update_flags_last: AtomicU64,
    pub frames_rendered: AtomicU64,
    pub presents_ok: AtomicU64,
    pub renders_err: AtomicI64,
    pub last_render_ms_bits: AtomicU64,
    pub last_present_wall_ms: AtomicI64,
    pub resize_count: AtomicU64,
    pub cur_w: AtomicU64,
    pub cur_h: AtomicU64,
    pub render_ctx_created: AtomicBool,
    pub render_ctx_freed: AtomicBool,
    pub render_ctx_rc: AtomicI64,
    pub render_thread_tid: AtomicU64,
    pub feature_level: AtomicU64,
    pub adapter_name: Mutex<String>,
    pub last_render_error: Mutex<String>,
    pub sample_seq: AtomicU64,
    pub sample_done_seq: AtomicU64,
    pub sample_requested: AtomicBool,
    pub sample_result: Mutex<serde_json::Value>,
}

impl Default for RenderStats {
    fn default() -> Self {
        Self {
            update_cb_calls: AtomicU64::new(0),
            update_flags_last: AtomicU64::new(0),
            frames_rendered: AtomicU64::new(0),
            presents_ok: AtomicU64::new(0),
            renders_err: AtomicI64::new(0),
            last_render_ms_bits: AtomicU64::new(0.0_f64.to_bits()),
            last_present_wall_ms: AtomicI64::new(0),
            resize_count: AtomicU64::new(0),
            cur_w: AtomicU64::new(0),
            cur_h: AtomicU64::new(0),
            render_ctx_created: AtomicBool::new(false),
            render_ctx_freed: AtomicBool::new(false),
            render_ctx_rc: AtomicI64::new(0),
            render_thread_tid: AtomicU64::new(0),
            feature_level: AtomicU64::new(0),
            adapter_name: Mutex::new(String::new()),
            last_render_error: Mutex::new(String::new()),
            sample_seq: AtomicU64::new(0),
            sample_done_seq: AtomicU64::new(0),
            sample_requested: AtomicBool::new(false),
            sample_result: Mutex::new(serde_json::json!(null)),
        }
    }
}

static RSTATS: LazyLock<Arc<RenderStats>> = LazyLock::new(|| Arc::new(RenderStats::default()));
static RENDER_EVENT_HANDLE: AtomicI64 = AtomicI64::new(0);
static SAMPLE_DONE_EVENT_HANDLE: AtomicI64 = AtomicI64::new(0);
static RENDER_STOP: AtomicBool = AtomicBool::new(false);

// 更新回调：严禁调用任何 libmpv API、严禁锁/内存分配！只做原子标记 + SetEvent 唤醒渲染线程。
unsafe extern "C" fn on_render_update(_data: *mut c_void) {
    RSTATS.update_cb_calls.fetch_add(1, Ordering::Relaxed);
    let h = RENDER_EVENT_HANDLE.load(Ordering::Relaxed);
    if h != 0 {
        unsafe { SetEvent(h as isize) };
    }
}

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
    pub render_thread_handle: Mutex<Option<thread::JoinHandle<()>>>,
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
    pub d3d11_feature_level: String,
    pub d3d11_adapter: String,
    pub render_ctx_rc: i32,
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
        return Err("D3D11 子窗口无效".to_string());
    }
    let wv = find_webview_hwnd(main_hwnd);
    let wv_hwnd = if wv != 0 { wv } else { main_hwnd };
    let mut wr = RectWin::default();
    unsafe { GetWindowRect(wv_hwnd, &mut wr) };
    let wv_w = (wr.right - wr.left).max(1) as f64;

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
        (wr.left + (r.left * sx_scale).round() as i32, wr.top + (r.top * sx_scale).round() as i32, (r.width * sx_scale).round().max(2.0) as i32, (r.height * sx_scale).round().max(2.0) as i32)
    };
    // y 方向同样按 WebView2 高度比例换算
    let (exp_sy, exp_h) = if fullscreen {
        (exp_sy, exp_h)
    } else {
        let r = css_rect.unwrap();
        let wv_h = (wr.bottom - wr.top).max(1) as f64;
        let sy_scale = wv_h / r.inner_height.max(1.0);
        (wr.top + (r.top * sy_scale).round() as i32, (r.height * sy_scale).round().max(2.0) as i32)
    };

    let mut pt = PointWin { x: exp_sx, y: exp_sy };
    unsafe { ScreenToClient(main_hwnd, &mut pt) };
    let flags = SWP_NOACTIVATE | if visible { SWP_SHOWWINDOW } else { 0 };
    unsafe { SetWindowPos(child_hwnd, 0, pt.x, pt.y, exp_w, exp_h, flags) };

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

fn emit_time_now(app: &AppHandle, state: &ProtoState) {
    let snapshot = {
        let mut sh = match state.shared.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        sh.time_emit_count += 1;
        sh.clone()
    };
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
// 专用渲染线程（所有 immediate context 与 D3D11 COM 对象均在本线程创建与销毁）
// ---------------------------------------------------------------------------

fn create_target_and_staging(device: &ID3D11Device, w: u32, h: u32) -> Result<(ID3D11Texture2D, ID3D11Texture2D), String> {
    unsafe {
        let desc = D3D11_TEXTURE2D_DESC {
            Width: w,
            Height: h,
            MipLevels: 1,
            ArraySize: 1,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_DEFAULT,
            BindFlags: D3D11_BIND_RENDER_TARGET.0 as u32,
            CPUAccessFlags: 0,
            MiscFlags: 0,
        };
        let mut target: Option<ID3D11Texture2D> = None;
        device.CreateTexture2D(&desc, None, Some(&mut target)).map_err(|e| format!("CreateTexture2D(target) 失败：{:?}", e))?;
        let sdesc = D3D11_TEXTURE2D_DESC {
            Usage: D3D11_USAGE_STAGING,
            BindFlags: 0,
            CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
            ..desc
        };
        let mut staging: Option<ID3D11Texture2D> = None;
        device.CreateTexture2D(&sdesc, None, Some(&mut staging)).map_err(|e| format!("CreateTexture2D(staging) 失败：{:?}", e))?;
        Ok((target.ok_or("target None")?, staging.ok_or("staging None")?))
    }
}

fn render_thread_main(
    api: Arc<MpvApi>,
    mpv: HandleAddr,
    child_hwnd: isize,
    init_tx: mpsc::SyncSender<Result<(String, String, i32, u32), String>>,
) {
    unsafe {
        let com_hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        let uninit_com = com_hr.0 == 0 || com_hr.0 == 1; // S_OK 或 S_FALSE
        RSTATS.render_thread_tid.store(GetCurrentThreadId() as u64, Ordering::SeqCst);

        // 1) 创建非 SINGLETHREADED 的 D3D11 Device（否则 d3d11va 硬件解码不能用 immediate context）
        let mut device_opt: Option<ID3D11Device> = None;
        let mut ctx_opt: Option<ID3D11DeviceContext> = None;
        let mut fl: D3D_FEATURE_LEVEL = Default::default();
        let device_res = D3D11CreateDevice(
            None::<&IDXGIAdapter>,
            D3D_DRIVER_TYPE_HARDWARE,
            HMODULE(std::ptr::null_mut()),
            D3D11_CREATE_DEVICE_BGRA_SUPPORT, // 明确无 SINGLETHREADED
            None,
            7,
            Some(&mut device_opt),
            Some(&mut fl),
            Some(&mut ctx_opt),
        );
        if let Err(e) = device_res {
            let msg = format!("D3D11CreateDevice 失败：{:?}", e);
            let _ = init_tx.send(Err(msg));
            if uninit_com { CoUninitialize(); }
            return;
        }
        let device = device_opt.unwrap();
        let d3d_ctx = ctx_opt.unwrap();
        RSTATS.feature_level.store(fl.0 as u64, Ordering::SeqCst);
        let fl_str = format!("0x{:x}", fl.0);

        let adapter_name = (|| -> String {
            if let Ok(factory) = CreateDXGIFactory2::<IDXGIFactory2>(DXGI_CREATE_FACTORY_FLAGS(0)) {
                if let Ok(ad) = factory.EnumAdapters1(0) {
                    if let Ok(desc) = ad.GetDesc1() {
                        let nul = desc.Description.iter().position(|&c| c == 0).unwrap_or(desc.Description.len());
                        return String::from_utf16_lossy(&desc.Description[..nul]);
                    }
                }
            }
            "unknown".to_string()
        })();
        if let Ok(mut g) = RSTATS.adapter_name.lock() {
            *g = adapter_name.clone();
        }

        // 2) 在专用子 HWND 上创建 DXGI 交换链（B8G8R8A8_UNORM + FLIP_DISCARD）
        let mut cr = RectWin::default();
        GetWindowRect(child_hwnd, &mut cr);
        let init_w = ((cr.right - cr.left).max(64)) as u32;
        let init_h = ((cr.bottom - cr.top).max(64)) as u32;
        let factory = match CreateDXGIFactory2::<IDXGIFactory2>(DXGI_CREATE_FACTORY_FLAGS(0)) {
            Ok(f) => f,
            Err(e) => {
                let _ = init_tx.send(Err(format!("CreateDXGIFactory2 失败：{:?}", e)));
                if uninit_com { CoUninitialize(); }
                return;
            }
        };
        let sc_desc = DXGI_SWAP_CHAIN_DESC1 {
            Width: init_w,
            Height: init_h,
            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
            Stereo: false.into(),
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,
            BufferCount: 2,
            Scaling: DXGI_SCALING_NONE,
            SwapEffect: DXGI_SWAP_EFFECT_FLIP_DISCARD,
            AlphaMode: DXGI_ALPHA_MODE_IGNORE,
            Flags: 0,
        };
        let swapchain: IDXGISwapChain1 = match factory.CreateSwapChainForHwnd(&device, HWND(child_hwnd as *mut c_void), &sc_desc, None, None::<&IDXGIOutput>) {
            Ok(sc) => sc,
            Err(e) => {
                let _ = init_tx.send(Err(format!("CreateSwapChainForHwnd 失败：{:?}", e)));
                if uninit_com { CoUninitialize(); }
                return;
            }
        };

        // 3) 创建 mpv_render_context（vo=libmpv 已在 initialize 前设置）
        let mut rc_ptr: *mut c_void = std::ptr::null_mut();
        let mut api_type_name = b"d3d11\0".to_vec();
        let mut init_params = MpvD3D11InitParams { device: Interface::as_raw(&device) };
        let mut adv: c_int = 0;
        let mut rparams = [
            MpvRenderParam { param_type: MPV_RENDER_PARAM_API_TYPE, data: api_type_name.as_mut_ptr() as *mut c_void },
            MpvRenderParam { param_type: MPV_RENDER_PARAM_D3D11_INIT_PARAMS, data: &mut init_params as *mut _ as *mut c_void },
            MpvRenderParam { param_type: MPV_RENDER_PARAM_ADVANCED_CONTROL, data: &mut adv as *mut c_int as *mut c_void },
            MpvRenderParam { param_type: 0, data: std::ptr::null_mut() },
        ];
        let rc_rc = (api.render_context_create)(&mut rc_ptr, mpv.ctx(), rparams.as_mut_ptr());
        RSTATS.render_ctx_rc.store(rc_rc as i64, Ordering::SeqCst);
        if rc_rc < 0 || rc_ptr.is_null() {
            let msg = format!("mpv_render_context_create 失败：{}", err_text(&api, rc_rc));
            let _ = init_tx.send(Err(msg));
            if uninit_com { CoUninitialize(); }
            return;
        }
        (api.render_context_set_update_callback)(rc_ptr, Some(on_render_update), std::ptr::null_mut());
        RSTATS.render_ctx_created.store(true, Ordering::SeqCst);

        let render_event = CreateEventW(std::ptr::null_mut(), 1, 0, std::ptr::null());
        let sample_done_event = CreateEventW(std::ptr::null_mut(), 1, 0, std::ptr::null());
        RENDER_EVENT_HANDLE.store(render_event as i64, Ordering::SeqCst);
        SAMPLE_DONE_EVENT_HANDLE.store(sample_done_event as i64, Ordering::SeqCst);

        let _ = init_tx.send(Ok((fl_str, adapter_name, rc_rc, GetCurrentThreadId())));

        // 4) 预分配目标与回读纹理
        let mut cur_w = init_w;
        let mut cur_h = init_h;
        let (mut target_tex, mut staging_tex) = match create_target_and_staging(&device, cur_w, cur_h) {
            Ok(v) => v,
            Err(e) => {
                let _ = (api.render_context_set_update_callback)(rc_ptr, None, std::ptr::null_mut());
                (api.render_context_free)(rc_ptr);
                RSTATS.render_ctx_freed.store(true, Ordering::SeqCst);
                let _ = e;
                if render_event != 0 { CloseHandle(render_event); }
                if sample_done_event != 0 { CloseHandle(sample_done_event); }
                if uninit_com { CoUninitialize(); }
                return;
            }
        };
        RSTATS.cur_w.store(cur_w as u64, Ordering::SeqCst);
        RSTATS.cur_h.store(cur_h as u64, Ordering::SeqCst);

        // 5) 渲染主循环
        while !RENDER_STOP.load(Ordering::Relaxed) {
            let wr = WaitForSingleObject(render_event, 16);
            let _ = wr;
            ResetEvent(render_event);

            // 尺寸跟随真实子窗口像素尺寸
            let mut cr_now = RectWin::default();
            GetWindowRect(child_hwnd, &mut cr_now);
            let want_w = ((cr_now.right - cr_now.left).max(16)) as u32;
            let want_h = ((cr_now.bottom - cr_now.top).max(16)) as u32;
            let mut resized = false;
            if want_w != cur_w || want_h != cur_h {
                d3d_ctx.ClearState();
                d3d_ctx.Flush();
                if swapchain.ResizeBuffers(2, want_w, want_h, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_SWAP_CHAIN_FLAG(0)).is_ok() {
                    cur_w = want_w;
                    cur_h = want_h;
                }
                if let Ok((t, s)) = create_target_and_staging(&device, cur_w, cur_h) {
                    target_tex = t;
                    staging_tex = s;
                }
                RSTATS.cur_w.store(cur_w as u64, Ordering::SeqCst);
                RSTATS.cur_h.store(cur_h as u64, Ordering::SeqCst);
                RSTATS.resize_count.fetch_add(1, Ordering::SeqCst);
                resized = true;
            }

            let flags = (api.render_context_update)(rc_ptr);
            RSTATS.update_flags_last.store(flags, Ordering::Relaxed);

            if (flags & MPV_RENDER_UPDATE_FRAME) != 0 || resized {
                let t0 = Instant::now();
                let mut fbo = MpvD3D11Fbo { tex: Interface::as_raw(&target_tex) };
                let mut rparams2 = [
                    MpvRenderParam { param_type: MPV_RENDER_PARAM_D3D11_FBO, data: &mut fbo as *mut _ as *mut c_void },
                    MpvRenderParam { param_type: 0, data: std::ptr::null_mut() },
                ];
                let rrc = (api.render_context_render)(rc_ptr, rparams2.as_mut_ptr());
                let rms = t0.elapsed().as_secs_f64() * 1000.0;
                RSTATS.last_render_ms_bits.store(rms.to_bits(), Ordering::SeqCst);
                if rrc >= 0 {
                    RSTATS.frames_rendered.fetch_add(1, Ordering::SeqCst);
                } else {
                    RSTATS.renders_err.fetch_add(1, Ordering::SeqCst);
                    if let Ok(mut g) = RSTATS.last_render_error.lock() {
                        *g = err_text(&api, rrc);
                    }
                }

                // 将离屏纹理拷入交换链后台缓冲并 Present（bb_tex 持有 COM 引用至 Present 完成）
                if let Ok(bb_tex) = swapchain.GetBuffer::<ID3D11Texture2D>(0) {
                    if let (Ok(bb_ires), Ok(t_ires)) = (
                        bb_tex.cast::<windows::Win32::Graphics::Direct3D11::ID3D11Resource>(),
                        target_tex.cast::<windows::Win32::Graphics::Direct3D11::ID3D11Resource>(),
                    ) {
                        d3d_ctx.ClearState();
                        d3d_ctx.CopyResource(&bb_ires, &t_ires);
                        let hr = swapchain.Present(1, DXGI_PRESENT(0));
                        if hr.is_ok() {
                            RSTATS.presents_ok.fetch_add(1, Ordering::SeqCst);
                        }
                        (api.render_context_report_swap)(rc_ptr);
                        RSTATS.last_present_wall_ms.store(now_ms(), Ordering::SeqCst);
                    }
                }
            }

            // 像素读回请求：在渲染线程内部做 CopyResource + Map + Unmap
            if RSTATS.sample_requested.load(Ordering::SeqCst) {
                RSTATS.sample_requested.store(false, Ordering::SeqCst);
                let req_seq = RSTATS.sample_seq.load(Ordering::SeqCst);
                let res = (|| -> serde_json::Value {
                    if let (Ok(s_res), Ok(t_res)) = (
                        staging_tex.cast::<windows::Win32::Graphics::Direct3D11::ID3D11Resource>(),
                        target_tex.cast::<windows::Win32::Graphics::Direct3D11::ID3D11Resource>(),
                    ) {
                        d3d_ctx.ClearState();
                        d3d_ctx.CopyResource(&s_res, &t_res);
                        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
                        if d3d_ctx.Map(&staging_tex, 0, D3D11_MAP_READ, 0, Some(&mut mapped)).is_ok() {
                            let row_pitch = mapped.RowPitch as usize;
                            let base = mapped.pData as *const u8;
                            let step = 4usize; // 每 4 像素采一个，约 20 万样本/1080p
                            let mut n = 0u64;
                            let mut sum_l = 0.0f64;
                            let mut sum_l2 = 0.0f64;
                            let mut sum_r = 0.0f64;
                            let mut sum_g = 0.0f64;
                            let mut sum_b = 0.0f64;
                            let mut lit = 0u64;
                            let mut bands = [0.0f64; 5];
                            let mut band_n = [0u64; 5];
                            for y in (0..cur_h as usize).step_by(step) {
                                let row = base.add(y * row_pitch);
                                for x in (0..cur_w as usize).step_by(step) {
                                    let px = row.add(x * 4);
                                    let b = *px as f64;
                                    let g = *px.add(1) as f64;
                                    let r = *px.add(2) as f64;
                                    let lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
                                    n += 1;
                                    sum_l += lum;
                                    sum_l2 += lum * lum;
                                    sum_r += r;
                                    sum_g += g;
                                    sum_b += b;
                                    if lum > 16.0 { lit += 1; }
                                    let bi = (y * 5 / cur_h.max(1) as usize).min(4);
                                    bands[bi] += lum;
                                    band_n[bi] += 1;
                                }
                            }
                            d3d_ctx.Unmap(&staging_tex, 0);
                            let mean_l = if n > 0 { sum_l / n as f64 } else { 0.0 };
                            let var = if n > 1 { (sum_l2 - n as f64 * mean_l * mean_l) / (n as f64 - 1.0) } else { 0.0 };
                            let bands_out: Vec<f64> = (0..5).map(|i| if band_n[i] > 0 { (bands[i] / band_n[i] as f64 * 100.0).round() / 100.0 } else { 0.0 }).collect();
                            return serde_json::json!({
                                "ok": true,
                                "sampleSeq": req_seq,
                                "wallMs": now_ms(),
                                "width": cur_w,
                                "height": cur_h,
                                "samples": n,
                                "meanLuma": (mean_l * 100.0).round() / 100.0,
                                "stddevLuma": (var.max(0.0).sqrt() * 100.0).round() / 100.0,
                                "litPixelFraction": if n > 0 { ((lit as f64 / n as f64) * 10000.0).round() / 10000.0 } else { 0.0 },
                                "meanR": if n > 0 { (sum_r / n as f64 * 100.0).round() / 100.0 } else { 0.0 },
                                "meanG": if n > 0 { (sum_g / n as f64 * 100.0).round() / 100.0 } else { 0.0 },
                                "meanB": if n > 0 { (sum_b / n as f64 * 100.0).round() / 100.0 } else { 0.0 },
                                "bands": bands_out,
                            });
                        } else {
                            return serde_json::json!({ "ok": false, "error": "Map(staging) 失败" });
                        }
                    }
                    serde_json::json!({ "ok": false, "error": "cast ID3D11Resource 失败" })
                })();
                if let Ok(mut g) = RSTATS.sample_result.lock() {
                    *g = res;
                }
                RSTATS.sample_done_seq.store(req_seq, Ordering::SeqCst);
                let seh = SAMPLE_DONE_EVENT_HANDLE.load(Ordering::SeqCst);
                if seh != 0 {
                    SetEvent(seh as isize);
                }
            }
        }

        // 6) 先解除更新回调再 free render context，且一定在 terminate_destroy 之前
        (api.render_context_set_update_callback)(rc_ptr, None, std::ptr::null_mut());
        (api.render_context_free)(rc_ptr);
        RSTATS.render_ctx_freed.store(true, Ordering::SeqCst);
        drop(target_tex);
        drop(staging_tex);
        drop(swapchain);
        drop(d3d_ctx);
        drop(device);
        if render_event != 0 { CloseHandle(render_event); }
        if sample_done_event != 0 { CloseHandle(sample_done_event); }
        RENDER_EVENT_HANDLE.store(0, Ordering::SeqCst);
        SAMPLE_DONE_EVENT_HANDLE.store(0, Ordering::SeqCst);
        if uninit_com { CoUninitialize(); }
    }
}

// ---------------------------------------------------------------------------
// Tauri Commands（命名与原型 A 完全一致，便于同一验收脚本对比）
// ---------------------------------------------------------------------------

#[tauri::command]
async fn proto_init(app: AppHandle, window: WebviewWindow, state: tauri::State<'_, Arc<ProtoState>>, dll_path: String) -> Result<InitInfo, String> {
    let _ = APP_HANDLE.set(app.clone());
    let st = state.inner().clone();
    let win = window.clone();
    tauri::async_runtime::spawn_blocking(move || -> Result<InitInfo, String> {
        if st.mpv.lock().map_err(|_| "lock".to_string())?.is_some() {
            return Err("libmpv 已初始化（禁止重复初始化）".to_string());
        }
        let main_hwnd = win.hwnd().map_err(|e| e.to_string())?.0 as isize;
        st.main_hwnd.store(main_hwnd as i64, Ordering::SeqCst);
        let wv = find_webview_hwnd(main_hwnd);
        st.webview_hwnd.store(wv as i64, Ordering::SeqCst);

        // 在主线程创建子窗口（确保拥有持续 Win32 消息泵的线程持有该 HWND）
        let (cc_tx, cc_rx) = mpsc::sync_channel::<Result<isize, String>>(1);
        win.run_on_main_thread(move || {
            let r = create_video_child(main_hwnd);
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

        // D3D11 Render API：vo=libmpv，不设置 wid；hwdec=auto 优先硬解
        let opts: Vec<(&str, &str)> = vec![
            ("vo", "libmpv"),
            ("hwdec", "auto"),
            ("input-default-bindings", "no"),
            ("input-vo-keyboard", "no"),
            ("osc", "no"),
            ("osd-level", "0"),
            ("terminal", "no"),
            ("keep-open", "yes"),
            ("sub-auto", "no"),
        ];
        for (k, v) in &opts {
            if let Err(e) = mpv.set_opt(&api, k, v) {
                unsafe { (api.terminate_destroy)(mpv.ctx()) };
                unsafe { DestroyWindow(child_hwnd) };
                return Err(e);
            }
        }

        let init_rc = unsafe { (api.initialize)(mpv.ctx()) };
        if init_rc < 0 {
            unsafe { (api.terminate_destroy)(mpv.ctx()) };
            unsafe { DestroyWindow(child_hwnd) };
            return Err(format!("mpv_initialize 失败：{}", err_text(&api, init_rc)));
        }

        let _ = unsafe { (api.request_log_messages)(mpv.ctx(), b"info\0".as_ptr() as *const c_char) };
        let mpv_version = mpv.get_str(&api, "mpv-version").unwrap_or_default();
        let ffmpeg_version = mpv.get_str(&api, "ffmpeg-version").unwrap_or_default();
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            sh.mpv_version = mpv_version.clone();
            sh.ffmpeg_version = ffmpeg_version.clone();
            sh.paused = true;
        }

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

        // 启动专用渲染线程并等待其完成 D3D11 + mpv_render_context 初始化
        RENDER_STOP.store(false, Ordering::SeqCst);
        let (itx, irx) = mpsc::sync_channel::<Result<(String, String, i32, u32), String>>(1);
        let api_rt = api.clone();
        let st_rt = st.clone();
        let rh = thread::spawn(move || {
            render_thread_main(api_rt, mpv, child_hwnd, itx);
            // 兜底共享状态（保持线程闭包所有权清晰）
            let _ = st_rt.shared.lock().map(|s| s.mpv_version.clone());
        });
        if let Ok(mut g) = st.render_thread_handle.lock() {
            *g = Some(rh);
        }
        let init_data = irx.recv_timeout(Duration::from_secs(20)).map_err(|e| format!("等待 D3D11 渲染线程初始化超时/失败：{}", e))??;
        let (fl_str, adapter_name, rc_rc, _tid) = init_data;

        // 事件线程（与 A 完全相同的 time-pos 观察与 10Hz 节流）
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
                                        || prefix.starts_with("vd") || prefix.starts_with("vo") || prefix.starts_with("libmpv")
                                        || text.contains("Fallback") || text.contains("decoder")
                                        || text.contains("error") || text.contains("Error")
                                        || text.contains("Opening") || text.contains("AO:");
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
                            force_emit = true;
                        }
                        MPV_EVENT_VIDEO_RECONFIG => {
                            if let Ok(mut sh) = st_ev.shared.lock() {
                                refresh_derived_props(&api, mpv, &mut sh);
                            }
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
                                if let Ok(mut sh) = st_ev.shared.lock() {
                                    match pname.as_str() {
                                        "time-pos" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() { sh.time_pos = v; }
                                        }
                                        "duration" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 { sh.duration = v; }
                                        }
                                        "speed" if p.format == MPV_FORMAT_DOUBLE && !p.data.is_null() => {
                                            let v = unsafe { *(p.data as *const f64) };
                                            if v.is_finite() && v > 0.0 { sh.speed = v; }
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

                if force_emit || last_emit.elapsed() >= Duration::from_millis(45) {
                    let cur_t = st_ev.shared.lock().map(|s| s.time_pos).unwrap_or(0.0);
                    if force_emit || (cur_t - last_emit_time).abs() > 0.0001 {
                        emit_time_now(&app_ev, &st_ev);
                        last_emit = Instant::now();
                        last_emit_time = cur_t;
                    }
                }
            }
        });
        if let Ok(mut g) = st.event_handle.lock() {
            *g = Some(handle);
        }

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
            d3d11_feature_level: fl_str,
            d3d11_adapter: adapter_name,
            render_ctx_rc: rc_rc,
        })
    })
    .await
    .map_err(|e| format!("proto_init join 失败：{}", e))?
}

#[tauri::command]
async fn proto_open_video(state: tauri::State<'_, Arc<ProtoState>>, path: String) -> Result<serde_json::Value, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (api, mpv) = get_mpv(&st)?;
        let _ = mpv.set_prop_flag(&api, "mute", false);
        let _ = mpv.set_prop_flag(&api, "pause", false);
        {
            let mut sh = st.shared.lock().map_err(|_| "lock".to_string())?;
            sh.current_file_path = path.clone();
            sh.end_file_reason = None;
            sh.end_file_error = None;
            sh.last_error = None;
        }
        let t0 = Instant::now();
        let rc = mpv.cmd(&api, &["loadfile", path.as_str(), "replace"]);
        let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        match rc {
            Ok(()) => {
                if let Ok(mut sh) = st.shared.lock() {
                    sh.load_cmd_elapsed_ms = Some(elapsed_ms);
                }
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
fn proto_play(state: tauri::State<'_, Arc<ProtoState>>) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let r = mpv.set_prop_flag(&api, "pause", false);
    MPV_PAUSED_FOR_CURSOR.store(false, Ordering::Relaxed);
    r
}

#[tauri::command]
fn proto_pause(state: tauri::State<'_, Arc<ProtoState>>) -> Result<(), String> {
    let (api, mpv) = get_mpv(&state)?;
    let r = mpv.set_prop_flag(&api, "pause", true);
    MPV_PAUSED_FOR_CURSOR.store(true, Ordering::Relaxed);
    r
}

#[tauri::command]
fn proto_toggle_pause(state: tauri::State<'_, Arc<ProtoState>>) -> Result<bool, String> {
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
fn proto_seek_relative(state: tauri::State<'_, Arc<ProtoState>>, delta: f64) -> Result<serde_json::Value, String> {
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
fn protoB_render_stats() -> serde_json::Value {
    let fl = RSTATS.feature_level.load(Ordering::SeqCst);
    serde_json::json!({
        "updateCbCalls": RSTATS.update_cb_calls.load(Ordering::SeqCst),
        "updateFlagsLast": RSTATS.update_flags_last.load(Ordering::SeqCst),
        "framesRendered": RSTATS.frames_rendered.load(Ordering::SeqCst),
        "presentsOk": RSTATS.presents_ok.load(Ordering::SeqCst),
        "rendersErr": RSTATS.renders_err.load(Ordering::SeqCst),
        "lastRenderMs": f64::from_bits(RSTATS.last_render_ms_bits.load(Ordering::SeqCst)),
        "lastPresentWallMs": RSTATS.last_present_wall_ms.load(Ordering::SeqCst),
        "resizeCount": RSTATS.resize_count.load(Ordering::SeqCst),
        "curW": RSTATS.cur_w.load(Ordering::SeqCst),
        "curH": RSTATS.cur_h.load(Ordering::SeqCst),
        "renderCtxCreated": RSTATS.render_ctx_created.load(Ordering::SeqCst),
        "renderCtxFreed": RSTATS.render_ctx_freed.load(Ordering::SeqCst),
        "renderCtxRc": RSTATS.render_ctx_rc.load(Ordering::SeqCst),
        "renderThreadTid": RSTATS.render_thread_tid.load(Ordering::SeqCst),
        "featureLevel": format!("0x{:x}", fl),
        "adapterName": RSTATS.adapter_name.lock().map(|s| s.clone()).unwrap_or_default(),
        "lastRenderError": RSTATS.last_render_error.lock().map(|s| s.clone()).unwrap_or_default(),
        "sampleDoneSeq": RSTATS.sample_done_seq.load(Ordering::SeqCst),
    })
}

#[tauri::command]
async fn protoB_sample_pixels() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || -> Result<serde_json::Value, String> {
        let seq = RSTATS.sample_seq.fetch_add(1, Ordering::SeqCst) + 1;
        RSTATS.sample_requested.store(true, Ordering::SeqCst);
        let reh = RENDER_EVENT_HANDLE.load(Ordering::SeqCst);
        if reh != 0 {
            unsafe { SetEvent(reh as isize) };
        }
        let deadline = Instant::now() + Duration::from_millis(2000);
        while Instant::now() < deadline {
            if RSTATS.sample_done_seq.load(Ordering::SeqCst) >= seq {
                let r = RSTATS.sample_result.lock().map(|g| g.clone()).unwrap_or(serde_json::json!(null));
                return Ok(r);
            }
            thread::sleep(Duration::from_millis(10));
        }
        Err("protoB_sample_pixels 超时".to_string())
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
        if let Some(tp) = mpv.get_double(&api, "time-pos") { snap.time_pos = tp; }
        if let Some(d) = mpv.get_double(&api, "duration") { if d > 0.0 { snap.duration = d; } }
        if let Some(p) = mpv.get_flag(&api, "pause") { live_paused = p; snap.paused = p; }
        if let Some(m) = mpv.get_flag(&api, "mute") { live_mute = m; snap.mute = m; }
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
        flags: 0, hwnd_active: 0, hwnd_focus: 0, hwnd_capture: 0, hwnd_menu_owner: 0,
        hwnd_move_size: 0, hwnd_caret: 0, rc_caret: RectWin::default(),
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
    let text = String::from_utf8(raw).map_err(|e| format!("字幕非 UTF-8：{}", e))?;
    let mut cues = Vec::new();
    for block in text.replace("\r\n", "\n").split("\n\n") {
        let lines: Vec<&str> = block.lines().filter(|l| !l.trim().is_empty()).collect();
        if lines.is_empty() { continue; }
        if let Some(ai) = lines.iter().position(|l| l.contains("-->")) {
            let parts: Vec<&str> = lines[ai].split("-->").collect();
            if parts.len() < 2 { continue; }
            let parse_t = |s: &str| -> Option<f64> {
                let clean = s.trim().split(' ').next()?.replace(',', ".");
                let ps: Vec<&str> = clean.split(':').collect();
                if ps.len() != 3 { return None; }
                Some(ps[0].parse::<f64>().ok()? * 3600.0 + ps[1].parse::<f64>().ok()? * 60.0 + ps[2].parse::<f64>().ok()?)
            };
            if let (Some(st), Some(et)) = (parse_t(parts[0]), parse_t(parts[1])) {
                let body = lines[ai + 1..].join(" ");
                let idx = cues.len();
                cues.push(serde_json::json!({ "id": format!("srt_{}", idx), "startSec": st, "endSec": et, "text": body }));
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
    // 先停渲染线程（确保 mpv_render_context_free 在渲染线程内完成）
    RENDER_STOP.store(true, Ordering::SeqCst);
    let reh = RENDER_EVENT_HANDLE.load(Ordering::SeqCst);
    if reh != 0 {
        unsafe { SetEvent(reh as isize) };
    }
    if let Ok(mut g) = state.render_thread_handle.lock() {
        if let Some(h) = g.take() {
            let _ = h.join();
        }
    }
    // 再销毁 libmpv 核心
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
        render_thread_handle: Mutex::new(None),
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
            protoB_render_stats,
            protoB_sample_pixels,
        ])
        .build(tauri::generate_context!())
        .expect("构建原型 B Tauri 应用失败")
        .run(|_app, _event| {});
}
