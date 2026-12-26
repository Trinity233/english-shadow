//! 项目数据模型，与 schemas/project.schema.json 严格对应。
//!
//! 约束：
//! - 所有素材引用使用相对项目根目录的路径；
//! - projectId / clipId / recordingId 一经生成不再变化；
//! - 原始素材（source/）永不覆盖、永不删除。

use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase")]
pub struct VideoInfo {
    pub rel_path: String,
    #[serde(default)]
    pub file_name: Option<String>,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    #[serde(default)]
    pub container: Option<String>,
    pub duration_sec: f64,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    #[serde(default)]
    pub video_codec: Option<String>,
    #[serde(default)]
    pub audio_codec: Option<String>,
    #[serde(default)]
    pub audio_sample_rate: Option<u32>,
    #[serde(default)]
    pub audio_channels: Option<u32>,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase")]
pub struct AudioInfo {
    pub rel_path: String,
    #[serde(default)]
    pub sample_rate: Option<u32>,
    #[serde(default)]
    pub channels: Option<u32>,
    #[serde(default)]
    pub duration_sec: Option<f64>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Source {
    pub video: VideoInfo,
    #[serde(default)]
    pub audio: Option<AudioInfo>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Subtitles {
    pub srt: String,
    pub vtt: String,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub engine: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub generated_at: Option<String>,
    #[serde(default)]
    pub edited: bool,
    #[serde(default)]
    pub cue_count: u32,
    #[serde(default)]
    pub word_timestamps: bool,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase")]
pub struct StemInfo {
    pub rel_path: String,
    #[serde(default)]
    pub sample_rate: Option<u32>,
    #[serde(default)]
    pub channels: Option<u32>,
    #[serde(default)]
    pub duration_sec: Option<f64>,
}

/// 历史分离版本记录（非覆盖策略：每次分离生成独立 sep_ 目录，旧版本文件永不删除）。
#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct SeparationHistoryEntry {
    pub sep_id: String,
    /// 关联的学习片段 ID（稳定 segmentId 关联；None 表示手动/共享区间分离）。
    #[serde(default)]
    pub clip_id: Option<String>,
    #[serde(default)]
    pub engine: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    pub hop_sec: Option<f64>,
    #[serde(default)]
    pub start_sec: f64,
    #[serde(default)]
    pub end_sec: f64,
    #[serde(default)]
    pub completed_at: Option<String>,
    #[serde(default)]
    pub elapsed_sec: Option<f64>,
    pub background: StemInfo,
    pub voice: StemInfo,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Separation {
    /// none | running | done | failed
    pub status: String,
    #[serde(default)]
    pub engine: Option<String>,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    pub hop_sec: Option<f64>,
    #[serde(default)]
    pub chunk_sec: Option<f64>,
    #[serde(default)]
    pub range_start_sec: Option<f64>,
    #[serde(default)]
    pub range_end_sec: Option<f64>,
    #[serde(default)]
    pub elapsed_sec: Option<f64>,
    #[serde(default)]
    pub started_at: Option<String>,
    #[serde(default)]
    pub completed_at: Option<String>,
    #[serde(default)]
    pub error_message: Option<String>,
    #[serde(default)]
    pub background: Option<StemInfo>,
    #[serde(default)]
    pub voice: Option<StemInfo>,
    #[serde(default)]
    pub history: Vec<SeparationHistoryEntry>,
    /// 当前激活分离结果归属的学习片段 ID（删除片段时据此清理其分离区间引用与波形区域）。
    #[serde(default)]
    pub clip_id: Option<String>,
}

impl Default for Separation {
    fn default() -> Self {
        Self {
            status: "none".to_string(),
            engine: None,
            model: None,
            provider: None,
            hop_sec: None,
            chunk_sec: None,
            range_start_sec: None,
            range_end_sec: None,
            elapsed_sec: None,
            started_at: None,
            completed_at: None,
            error_message: None,
            background: None,
            voice: None,
            history: Vec::new(),
            clip_id: None,
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Recording {
    pub recording_id: String,
    pub rel_path: String,
    pub created_at: String,
    #[serde(default)]
    pub duration_sec: Option<f64>,
    #[serde(default)]
    pub sample_rate: Option<u32>,
    #[serde(default)]
    pub channels: Option<u32>,
    #[serde(default)]
    pub delay_ms: i32,
    #[serde(default)]
    pub deleted_at: Option<String>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Clip {
    pub clip_id: String,
    #[serde(default)]
    pub label: Option<String>,
    #[serde(default)]
    pub order: u32,
    pub start_sec: f64,
    pub end_sec: f64,
    #[serde(default)]
    pub created_at: Option<String>,
    #[serde(default)]
    pub active_recording_id: Option<String>,
    #[serde(default)]
    pub voice_group_deleted: bool,
    #[serde(default)]
    pub recordings: Vec<Recording>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Track {
    pub track_id: String,
    /// mixed | background | originalVoice | recording
    pub kind: String,
    #[serde(default)]
    pub rel_path: Option<String>,
    #[serde(default)]
    pub clip_id: Option<String>,
    #[serde(default)]
    pub recording_id: Option<String>,
    #[serde(default)]
    pub gain_db: f64,
    #[serde(default)]
    pub locked: bool,
    /// 自定义音轨显示名称（个人录音重命名等），未设置时用默认短名称
    #[serde(default)]
    pub label: Option<String>,
    /// 非破坏软删除时间（如原始人声轨被删除后保留 trackId 供撤销恢复，软删期间不参与混音与渲染）
    #[serde(default)]
    pub deleted_at: Option<String>,
}

/// 片段级联删除的持久化墓碑记录（非破坏恢复凭据）。
/// - 关联录音在此记录内保持软删除标记（`deleted_at`），磁盘 WAV 原文件从不删除；
/// - 保存被移除的片段级 `Track` 完整快照，使撤销/显式恢复能精确还原 trackId / gainDb / label；
/// - 已从 `project.clips` 与 `project.tracks` 活跃集合移除，因此重开项目绝不会“复活”。
#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct DeletedClip {
    pub clip: Clip,
    pub deleted_at: String,
    #[serde(default)]
    pub recording_tracks: Vec<Track>,
    /// 删除前处于未删除状态的 recordingId 列表（恢复时只还原这些，原本已在回收站的录音保持软删）。
    #[serde(default)]
    pub previously_active_recording_ids: Vec<String>,
    /// 删除前 project.separation 快照（含当前激活区间与 history 关联），用于 Ctrl+Z 精确恢复波形区域。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub separation_snapshot: Option<Separation>,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase")]
pub struct UiState {
    #[serde(default)]
    pub last_playhead_sec: f64,
    #[serde(default)]
    pub selected_clip_id: Option<String>,
    #[serde(default)]
    pub selected_track_id: Option<String>,
    #[serde(default)]
    pub active_voice: Option<String>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct TaskState {
    /// idle | queued | running | done | failed | cancelled
    pub status: String,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub updated_at: Option<String>,
    #[serde(default)]
    pub error_message: Option<String>,
}

impl Default for TaskState {
    fn default() -> Self {
        Self {
            status: "idle".to_string(),
            model: None,
            updated_at: None,
            error_message: None,
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(rename_all = "camelCase")]
pub struct AiState {
    #[serde(default)]
    pub subtitle_task: TaskState,
    #[serde(default)]
    pub separation_task: TaskState,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct ProjectData {
    pub format: String,
    pub schema_version: u32,
    pub project_id: String,
    pub display_name: String,
    pub created_at: String,
    pub updated_at: String,
    pub source: Source,
    #[serde(default)]
    pub subtitles: Option<Subtitles>,
    #[serde(default)]
    pub separation: Separation,
    #[serde(default)]
    pub clips: Vec<Clip>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub deleted_clips: Vec<DeletedClip>,
    #[serde(default)]
    pub tracks: Vec<Track>,
    #[serde(default)]
    pub ui: UiState,
    #[serde(default)]
    pub ai_state: AiState,
    /// 字幕轨道注册表（AI / 外部导入 / 已编辑 / 其他语言轨道各自独立，磁盘文件位于 subtitles/tracks/<id>/）。
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub subtitle_tracks: Vec<crate::subtitle_tracks::SubtitleTrack>,
    /// 当前激活字幕轨道 ID；切换轨道不改变播放位置、不影响学习片段与录音。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub active_subtitle_track_id: Option<String>,
    /// 双语同显的辅字幕轨道 ID（None = 仅显示当前激活轨道）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub secondary_subtitle_track_id: Option<String>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct LibraryEntry {
    pub project_id: String,
    pub folder_name: String,
    pub display_name: String,
    pub rel_path: String,
    pub created_at: String,
    #[serde(default)]
    pub last_opened_at: Option<String>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct LibraryIndex {
    pub format: String,
    pub schema_version: u32,
    #[serde(default)]
    pub projects: Vec<LibraryEntry>,
}

impl Default for LibraryIndex {
    fn default() -> Self {
        Self {
            format: "english-shadow-library".to_string(),
            schema_version: 1,
            projects: Vec::new(),
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct AppearanceSettings {
    /// 当前具体主题文件 ID（builtin 或用户主题）
    pub theme_id: String,
    /// 主题族：跟随系统时用于在浅色/深色变体之间切换
    pub theme_family: String,
    pub follow_system: bool,
    /// 若 theme_id 指向用户自定义主题，保存其快照以便重启后离线恢复（不含任何密钥）。
    #[serde(default)]
    pub custom_theme: Option<serde_json::Value>,
}

impl Default for AppearanceSettings {
    fn default() -> Self {
        Self {
            theme_id: "default-light".to_string(),
            theme_family: "default".to_string(),
            follow_system: true,
            custom_theme: None,
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    pub schema_version: u32,
    #[serde(default)]
    pub library_root: Option<String>,
    #[serde(default)]
    pub last_project_id: Option<String>,
    #[serde(default)]
    pub appearance: AppearanceSettings,
    /// 自定义快捷键覆盖（actionId -> 按键组合）。阶段 5 启用编辑。
    #[serde(default)]
    pub shortcuts: std::collections::HashMap<String, Vec<String>>,
    /// 保留未来版本新增字段，避免读写时丢失。
    #[serde(flatten)]
    pub extra: std::collections::HashMap<String, serde_json::Value>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            schema_version: 1,
            library_root: None,
            last_project_id: None,
            appearance: AppearanceSettings::default(),
            shortcuts: std::collections::HashMap::new(),
            extra: std::collections::HashMap::new(),
        }
    }
}

/// 列表页使用的轻量摘要，避免前端一次性加载全部项目数据。
#[derive(Serialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct ProjectSummary {
    pub project_id: String,
    pub folder_name: String,
    pub display_name: String,
    pub rel_path: String,
    pub created_at: String,
    pub last_opened_at: Option<String>,
    pub duration_sec: f64,
    pub width: u32,
    pub height: u32,
    pub has_subtitles: bool,
    pub separation_status: String,
    /// 项目文件夹缺失或 project.json 损坏时为 true
    pub broken: bool,
}

/// 新建项目时的默认音轨：一条原始混合音频轨道（分离前）。
pub fn default_tracks() -> Vec<Track> {
    vec![Track {
        track_id: "trk_mix".to_string(),
        kind: "mixed".to_string(),
        rel_path: None,
        clip_id: None,
        recording_id: None,
        gain_db: 0.0,
        locked: false,
        label: None,
        deleted_at: None,
    }]
}
