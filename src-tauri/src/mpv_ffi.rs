//! libmpv C Client API 运行时动态加载封装（LoadLibraryW + GetProcAddress，纯 std FFI）。
//! 仅加载经过 SHA-256 校验的官方 LGPL 构建 `libmpv-2.dll`（零外部非系统 DLL 依赖）。
//! ABI 定义严格对照官方 v0.42.0 `include/mpv/client.h`。

use std::ffi::{c_char, c_int, c_ulong, c_void, CStr, CString};
use std::sync::Arc;

#[allow(non_camel_case_types)]
type c_ulong_t = c_ulong;

#[repr(C)]
pub struct MpvEvent {
    pub event_id: c_int,
    pub error: c_int,
    pub reply_userdata: u64,
    pub data: *mut c_void,
}

#[repr(C)]
pub struct MpvEventProperty {
    pub name: *const c_char,
    pub format: c_int,
    pub data: *mut c_void,
}

#[repr(C)]
pub struct MpvEndFile {
    pub reason: c_int,
    pub error: c_int,
}

pub const MPV_FORMAT_STRING: c_int = 1;
pub const MPV_FORMAT_FLAG: c_int = 3;
pub const MPV_FORMAT_INT64: c_int = 4;
pub const MPV_FORMAT_DOUBLE: c_int = 5;

pub const MPV_EVENT_SHUTDOWN: c_int = 1;
pub const MPV_EVENT_LOG_MESSAGE: c_int = 2;
pub const MPV_EVENT_END_FILE: c_int = 7;
pub const MPV_EVENT_FILE_LOADED: c_int = 8;
pub const MPV_EVENT_VIDEO_RECONFIG: c_int = 17;
pub const MPV_EVENT_AUDIO_RECONFIG: c_int = 18;
pub const MPV_EVENT_SEEK: c_int = 20;
pub const MPV_EVENT_PLAYBACK_RESTART: c_int = 21;
pub const MPV_EVENT_PROPERTY_CHANGE: c_int = 22;

pub const MPV_END_FILE_REASON_EOF: c_int = 0;
pub const MPV_END_FILE_REASON_STOP: c_int = 2;
pub const MPV_END_FILE_REASON_QUIT: c_int = 3;
pub const MPV_END_FILE_REASON_ERROR: c_int = 4;

#[repr(C)]
pub struct MpvEventLogMessage {
    pub prefix: *const c_char,
    pub level: *const c_char,
    pub text: *const c_char,
    pub level_num: c_int,
}

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryExW(name: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
    fn GetProcAddress(hmodule: *mut c_void, name: *const u8) -> *mut c_void;
}

fn wide_null(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

type FnClientApiVersion = unsafe extern "C" fn() -> c_ulong_t;
type FnCreate = unsafe extern "C" fn() -> *mut c_void;
type FnInitialize = unsafe extern "C" fn(*mut c_void) -> c_int;
type FnDestroy = unsafe extern "C" fn(*mut c_void);
type FnTerminateDestroy = unsafe extern "C" fn(*mut c_void);
type FnFree = unsafe extern "C" fn(*mut c_void);
type FnSetOptionString = unsafe extern "C" fn(*mut c_void, *const c_char, *const c_char) -> c_int;
type FnSetPropertyString = unsafe extern "C" fn(*mut c_void, *const c_char, *const c_char) -> c_int;
type FnGetProperty = unsafe extern "C" fn(*mut c_void, *const c_char, c_int, *mut c_void) -> c_int;
type FnSetProperty = unsafe extern "C" fn(*mut c_void, *const c_char, c_int, *mut c_void) -> c_int;
type FnCommand = unsafe extern "C" fn(*mut c_void, *const *const c_char) -> c_int;
type FnObserveProperty = unsafe extern "C" fn(*mut c_void, u64, *const c_char, c_int) -> c_int;
type FnWaitEvent = unsafe extern "C" fn(*mut c_void, f64) -> *mut MpvEvent;
type FnRequestLogMessages = unsafe extern "C" fn(*mut c_void, *const c_char) -> c_int;
type FnErrorString = unsafe extern "C" fn(c_int) -> *const c_char;

pub struct MpvApi {
    _module_addr: usize,
    pub client_api_version: FnClientApiVersion,
    pub create: FnCreate,
    pub initialize: FnInitialize,
    #[allow(dead_code)]
    pub destroy: FnDestroy,
    pub terminate_destroy: FnTerminateDestroy,
    pub free: FnFree,
    pub set_option_string: FnSetOptionString,
    pub set_property_string: FnSetPropertyString,
    pub get_property: FnGetProperty,
    pub set_property: FnSetProperty,
    pub command: FnCommand,
    pub observe_property: FnObserveProperty,
    pub wait_event: FnWaitEvent,
    pub request_log_messages: FnRequestLogMessages,
    pub error_string: FnErrorString,
}

// 函数指针表初始化后只读；libmpv 客户端 API 除文档特别说明的 wait/destroy 序列外支持多线程并发。
unsafe impl Send for MpvApi {}
unsafe impl Sync for MpvApi {}

impl MpvApi {
    pub unsafe fn load(dll_path: &str) -> Result<Arc<Self>, String> {
        let w = wide_null(dll_path);
        // LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR (0x100) | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS (0x1000)：只从 DLL 目录与系统安全目录解析依赖，不搜 CWD/PATH 不可信目录
        let h = LoadLibraryExW(w.as_ptr(), std::ptr::null_mut(), 0x0000_1100);
        if h.is_null() {
            return Err(format!("LoadLibraryExW 无法加载 libmpv DLL：{}", dll_path));
        }
        unsafe fn sym<T: Copy>(h: *mut c_void, name: &[u8]) -> Result<T, String> {
            let p = GetProcAddress(h, name.as_ptr());
            if p.is_null() {
                return Err(format!("GetProcAddress 找不到导出：{}", String::from_utf8_lossy(name)));
            }
            Ok(std::mem::transmute_copy::<*mut c_void, T>(&p))
        }
        unsafe {
            Ok(Arc::new(MpvApi {
                _module_addr: h as usize,
                client_api_version: sym(h, b"mpv_client_api_version\0")?,
                create: sym(h, b"mpv_create\0")?,
                initialize: sym(h, b"mpv_initialize\0")?,
                destroy: sym(h, b"mpv_destroy\0")?,
                terminate_destroy: sym(h, b"mpv_terminate_destroy\0")?,
                free: sym(h, b"mpv_free\0")?,
                set_option_string: sym(h, b"mpv_set_option_string\0")?,
                set_property_string: sym(h, b"mpv_set_property_string\0")?,
                get_property: sym(h, b"mpv_get_property\0")?,
                set_property: sym(h, b"mpv_set_property\0")?,
                command: sym(h, b"mpv_command\0")?,
                observe_property: sym(h, b"mpv_observe_property\0")?,
                wait_event: sym(h, b"mpv_wait_event\0")?,
                request_log_messages: sym(h, b"mpv_request_log_messages\0")?,
                error_string: sym(h, b"mpv_error_string\0")?,
            }))
        }
    }
}

#[derive(Clone, Copy)]
pub struct HandleAddr(pub usize);

pub fn err_text(api: &MpvApi, code: c_int) -> String {
    unsafe {
        let p = (api.error_string)(code);
        if p.is_null() {
            format!("mpv error code {}", code)
        } else {
            format!("{} (code={})", CStr::from_ptr(p).to_string_lossy(), code)
        }
    }
}

pub fn cstr_opt(p: *const c_char) -> String {
    if p.is_null() {
        String::new()
    } else {
        unsafe { CStr::from_ptr(p).to_string_lossy().to_string() }
    }
}

impl HandleAddr {
    pub fn ctx(self) -> *mut c_void {
        self.0 as *mut c_void
    }

    pub fn set_opt(&self, api: &MpvApi, name: &str, val: &str) -> Result<(), String> {
        let n = CString::new(name).map_err(|e| e.to_string())?;
        let v = CString::new(val).map_err(|e| e.to_string())?;
        let rc = unsafe { (api.set_option_string)(self.ctx(), n.as_ptr(), v.as_ptr()) };
        if rc < 0 {
            Err(format!("mpv_set_option_string({}={}) 失败：{}", name, val, err_text(api, rc)))
        } else {
            Ok(())
        }
    }

    pub fn set_prop_str(&self, api: &MpvApi, name: &str, val: &str) -> Result<(), String> {
        let n = CString::new(name).map_err(|e| e.to_string())?;
        let v = CString::new(val).map_err(|e| e.to_string())?;
        let rc = unsafe { (api.set_property_string)(self.ctx(), n.as_ptr(), v.as_ptr()) };
        if rc < 0 {
            Err(format!("mpv_set_property_string({},{}) 失败：{}", name, val, err_text(api, rc)))
        } else {
            Ok(())
        }
    }

    pub fn set_prop_double(&self, api: &MpvApi, name: &str, val: f64) -> Result<(), String> {
        let n = CString::new(name).ok().ok_or("bad prop name")?;
        let mut v = val;
        let rc = unsafe { (api.set_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_DOUBLE, &mut v as *mut f64 as *mut c_void) };
        if rc < 0 {
            Err(format!("mpv_set_property({},{}) 失败：{}", name, val, err_text(api, rc)))
        } else {
            Ok(())
        }
    }

    pub fn set_prop_flag(&self, api: &MpvApi, name: &str, val: bool) -> Result<(), String> {
        let n = CString::new(name).map_err(|e| e.to_string())?;
        let mut v: c_int = if val { 1 } else { 0 };
        let rc = unsafe { (api.set_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_FLAG, &mut v as *mut c_int as *mut c_void) };
        if rc < 0 {
            Err(format!("mpv_set_property({},{}) 失败：{}", name, val, err_text(api, rc)))
        } else {
            Ok(())
        }
    }

    pub fn get_double(&self, api: &MpvApi, name: &str) -> Option<f64> {
        let n = CString::new(name).ok()?;
        let mut v: f64 = 0.0;
        let rc = unsafe { (api.get_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_DOUBLE, &mut v as *mut f64 as *mut c_void) };
        if rc >= 0 && v.is_finite() { Some(v) } else { None }
    }

    pub fn get_i64(&self, api: &MpvApi, name: &str) -> Option<i64> {
        let n = CString::new(name).ok()?;
        let mut v: i64 = 0;
        let rc = unsafe { (api.get_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_INT64, &mut v as *mut i64 as *mut c_void) };
        if rc >= 0 { Some(v) } else { None }
    }

    pub fn get_flag(&self, api: &MpvApi, name: &str) -> Option<bool> {
        let n = CString::new(name).ok()?;
        let mut v: c_int = 0;
        let rc = unsafe { (api.get_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_FLAG, &mut v as *mut c_int as *mut c_void) };
        if rc >= 0 { Some(v != 0) } else { None }
    }

    pub fn get_str(&self, api: &MpvApi, name: &str) -> Option<String> {
        let n = CString::new(name).ok()?;
        let mut ptr: *mut c_char = std::ptr::null_mut();
        let rc = unsafe { (api.get_property)(self.ctx(), n.as_ptr(), MPV_FORMAT_STRING, &mut ptr as *mut *mut c_char as *mut c_void) };
        if rc >= 0 && !ptr.is_null() {
            let s = unsafe { CStr::from_ptr(ptr).to_string_lossy().to_string() };
            unsafe { (api.free)(ptr as *mut c_void) };
            Some(s)
        } else {
            None
        }
    }

    pub fn cmd(&self, api: &MpvApi, args: &[&str]) -> Result<(), String> {
        let cstrs: Vec<CString> = args
            .iter()
            .map(|s| CString::new(*s).map_err(|e| e.to_string()))
            .collect::<Result<Vec<_>, _>>()?;
        let mut ptrs: Vec<*const c_char> = cstrs.iter().map(|s| s.as_ptr()).collect();
        ptrs.push(std::ptr::null());
        let rc = unsafe { (api.command)(self.ctx(), ptrs.as_ptr()) };
        if rc < 0 {
            Err(format!("mpv_command {:?} 失败：{}", args, err_text(api, rc)))
        } else {
            Ok(())
        }
    }

    pub fn observe(&self, api: &MpvApi, id: u64, name: &str, format: c_int) -> Result<(), String> {
        let n = CString::new(name).map_err(|e| e.to_string())?;
        let rc = unsafe { (api.observe_property)(self.ctx(), id, n.as_ptr(), format) };
        if rc < 0 {
            Err(format!("mpv_observe_property({}) 失败：{}", name, err_text(api, rc)))
        } else {
            Ok(())
        }
    }
}
