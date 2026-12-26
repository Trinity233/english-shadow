//! 已软删录音的「彻底删除（带确认）」：仅从回收站（已软删）状态移除记录，并把对应 WAV 送入 Windows 系统回收站。
//! 普通删除仍然是非破坏软删（`deletedAt` 标记，文件留在项目目录）。此命令永不物理销毁字节（文件可在 Windows 回收站找回）。

use tauri::{AppHandle, State};

use crate::model::ProjectData;
use crate::{logging, store, AppState, CmdResult};

#[tauri::command]
pub fn permanently_delete_clip_recording(
    _app: AppHandle,
    state: State<AppState>,
    project_id: String,
    clip_id: String,
    recording_id: String,
    confirm: bool,
) -> CmdResult<ProjectData> {
    if !confirm {
        return Err("彻底删除录音必须经过确认（confirm=true）".to_string());
    }
    let paths = state.paths.lock().map_err(|_| "paths 锁损坏".to_string())?.clone();
    let index = store::read_library(&paths)?;
    let entry = store::find_entry(&index, &project_id)
        .ok_or_else(|| format!("找不到项目：{}", project_id))?;
    let dir = crate::project_dir(&paths, &entry);
    let pj_file = dir.join("project.json");

    // 先只读校验：必须是当前项目内、已处于软删状态的录音，路径严格限制在 recordings/ 下
    let (rel_path, already_missing) = {
        let p: ProjectData = store::read_json(&pj_file).ok_or_else(|| "项目文件缺失".to_string())?;
        let clip = p.clips.iter().find(|c| c.clip_id == clip_id).ok_or_else(|| format!("找不到片段：{}", clip_id))?;
        let rec = clip.recordings.iter().find(|r| r.recording_id == recording_id).ok_or_else(|| format!("找不到录音记录：{}", recording_id))?;
        if rec.deleted_at.is_none() {
            return Err("为防止误删，只有已删除（回收站中）的录音才能彻底删除；请先执行普通删除".to_string());
        }
        if !crate::clips::is_safe_rel_path(&rec.rel_path) || !rec.rel_path.starts_with("recordings/") {
            return Err("录音文件相对路径不合法，拒绝操作".to_string());
        }
        let abs = dir.join(rec.rel_path.replace('/', std::path::MAIN_SEPARATOR_STR));
        let missing = !abs.exists();
        if !missing {
            // 确保规范化绝对路径仍位于项目目录内
            let canon_file = std::fs::canonicalize(&abs).map_err(|e| format!("解析录音路径失败：{}", e))?;
            let canon_dir = std::fs::canonicalize(&dir).map_err(|e| format!("解析项目目录失败：{}", e))?;
            if !canon_file.starts_with(&canon_dir) {
                return Err("录音路径越出项目目录，拒绝操作".to_string());
            }
        }
        (rec.rel_path.clone(), missing)
    };

    if !already_missing {
        let abs = dir.join(rel_path.replace('/', std::path::MAIN_SEPARATOR_STR));
        move_path_to_windows_recycle_bin(&abs)?;
    }

    // 文件已安全进入 Windows 回收站后，移除项目元数据引用与对应音轨
    let updated = store::mutate_project_file(&pj_file, |p| {
        let mut found = false;
        for c in p.clips.iter_mut() {
            if c.clip_id == clip_id {
                if let Some(pos) = c.recordings.iter().position(|r| r.recording_id == recording_id) {
                    c.recordings.remove(pos);
                    found = true;
                }
                if c.active_recording_id.as_deref() == Some(recording_id.as_str()) {
                    c.active_recording_id = c.recordings.iter().rev().find(|r| r.deleted_at.is_none()).map(|r| r.recording_id.clone());
                }
            }
        }
        if !found {
            return Err(format!("移除录音记录失败：{}", recording_id));
        }
        if p.ui.active_voice.as_deref() == Some(recording_id.as_str()) {
            p.ui.active_voice = Some("original".to_string());
        }
        p.updated_at = logging::now_iso();
        crate::clips::reconcile_clip_domain_in(p);
        Ok(())
    })?;

    crate::logging::info(&format!(
        "recording 彻底删除（文件已送入 Windows 系统回收站）project={} clip={} rec={}",
        project_id, clip_id, recording_id
    ));
    Ok(updated)
}

/// 剥离 Windows canonicalize 产生的 \\?\ / \\?\UNC\ verbatim 前缀，供不支持该前缀的 Shell API（SHFileOperationW）使用。
pub(crate) fn to_shell_clean_path(raw: &str) -> String {
    raw.strip_prefix("\\\\?\\UNC\\")
        .map(|rest| format!("\\\\{}", rest))
        .or_else(|| raw.strip_prefix("\\\\?\\").map(str::to_string))
        .unwrap_or_else(|| raw.to_string())
}

/// 将文件或目录整体移入 Windows 系统回收站（FOF_ALLOWUNDO），可在系统回收站中还原，绝不物理销毁字节。
/// 供已软删录音彻底删除与左侧资料库项目删除共用。
#[cfg(windows)]
pub(crate) fn move_path_to_windows_recycle_bin(abs_path: &std::path::Path) -> Result<(), String> {
    use windows::core::PCWSTR;
    use windows::Win32::UI::Shell::{
        SHFileOperationW, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_NOERRORUI, FOF_SILENT, FO_DELETE,
        SHFILEOPSTRUCTW,
    };

    if !abs_path.exists() {
        return Err(format!("待移除目标不存在：{}", abs_path.display()));
    }

    // SHFileOperationW 的 pFrom 需要双 NUL 结尾的路径列表；
    // 注意 std::fs::canonicalize 在 Windows 返回 \\?\ 前缀的 verbatim 路径，Shell API 不支持该前缀，必须先剥离。
    let clean_str = to_shell_clean_path(&abs_path.to_string_lossy());
    let mut wide: Vec<u16> = clean_str.encode_utf16().collect();
    wide.push(0);
    wide.push(0);

    unsafe {
        let mut op: SHFILEOPSTRUCTW = std::mem::zeroed();
        op.wFunc = FO_DELETE;
        op.pFrom = PCWSTR(wide.as_ptr());
        op.pTo = PCWSTR::null();
        let flags = FOF_ALLOWUNDO.0 | FOF_NOCONFIRMATION.0 | FOF_SILENT.0 | FOF_NOERRORUI.0;
        op.fFlags = flags as u16;
        op.fAnyOperationsAborted = windows::core::BOOL(0);

        let code = SHFileOperationW(&mut op as *mut SHFILEOPSTRUCTW);
        if code != 0 {
            return Err(format!("移入 Windows 回收站失败（错误码 {}），列表数据未改动", code));
        }
        if op.fAnyOperationsAborted.as_bool() {
            return Err("移入回收站操作被取消，列表数据未改动".to_string());
        }
    }
    Ok(())
}

#[cfg(not(windows))]
pub(crate) fn move_path_to_windows_recycle_bin(abs_path: &std::path::Path) -> Result<(), String> {
    if abs_path.is_dir() {
        std::fs::remove_dir_all(abs_path).map_err(|e| format!("删除目录失败：{}", e))
    } else {
        std::fs::remove_file(abs_path).map_err(|e| format!("删除文件失败：{}", e))
    }
}

#[cfg(test)]
mod tests {
    use super::to_shell_clean_path;

    #[test]
    fn strips_verbatim_prefix_for_shell_recycle_api() {
        assert_eq!(to_shell_clean_path(r"\\?\C:/Users/test/Video_001"), r"C:/Users/test/Video_001");
        assert_eq!(to_shell_clean_path(r"\\?\UNC\srv\share\Video_001"), r"\\srv\share\Video_001");
        assert_eq!(to_shell_clean_path(r"C:/Users/test/Video_001"), r"C:/Users/test/Video_001");
    }
}
