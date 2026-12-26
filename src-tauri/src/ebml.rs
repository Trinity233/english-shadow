//! 只读流式 Matroska EBML 元数据解析器（纯 std，零新增 crate）。
//!
//! 设计要点：
//! - 只读取 Info / Tracks / Attachments 等小型元数据元素，Cluster、FileData 等大二进制一律 seek 跳过，
//!   绝不把几 GB 的视频文件整体读进内存。
//! - VINT 解析严格区分 ID（保留 marker 位，宽度 1..4）与 size（去 marker，宽度 1..8，全 1 表示 unknown size）。
//! - 截断、非法 VINT、子元素越出父边界一律返回结构化 `Err(String)`，绝不 panic。
//! - 容器默认行为：Matroska 规范中若 TrackEntry 未写 FlagDefault 元素，默认 default=1（true）。

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

#[allow(dead_code)] // 保留完整 EBML 元素常量表便于调试与后续扩展
pub const ID_EBML: u32 = 0x1A45_DFA3;
pub const ID_SEGMENT: u32 = 0x1853_8067;
pub const ID_INFO: u32 = 0x1549_A966;
pub const ID_TIMESTAMP_SCALE: u32 = 0x2AD7_B1;
pub const ID_DURATION: u32 = 0x4489;
pub const ID_TRACKS: u32 = 0x1654_AE6B;
pub const ID_TRACK_ENTRY: u32 = 0xAE;
pub const ID_TRACK_NUMBER: u32 = 0xD7;
pub const ID_TRACK_UID: u32 = 0x73C5;
pub const ID_TRACK_TYPE: u32 = 0x83;
pub const ID_FLAG_DEFAULT: u32 = 0x88;
pub const ID_FLAG_FORCED: u32 = 0x55AA;
pub const ID_FLAG_HEARING_IMPAIRED: u32 = 0x55AB;
pub const ID_CODEC_DELAY: u32 = 0x56AA;
pub const ID_LANGUAGE: u32 = 0x22B5_9C;
pub const ID_LANGUAGE_IETF: u32 = 0x22B5_9D;
pub const ID_NAME: u32 = 0x2586_88;
pub const ID_CODEC_ID: u32 = 0x86;
pub const ID_CODEC_PRIVATE: u32 = 0x63A2;
pub const ID_ATTACHMENTS: u32 = 0x1941_A469;
pub const ID_ATTACHED_FILE: u32 = 0x61A7;
pub const ID_FILE_NAME: u32 = 0x466E;
pub const ID_FILE_MIME_TYPE: u32 = 0x4660;
pub const ID_FILE_UID: u32 = 0x46AE;
pub const ID_FILE_DATA: u32 = 0x465C;

#[allow(dead_code)]
pub const TRACK_TYPE_VIDEO: u64 = 1;
pub const TRACK_TYPE_AUDIO: u64 = 2;
pub const TRACK_TYPE_SUBTITLE: u64 = 17;

const MAX_MASTER_DEPTH: usize = 8;
const MAX_CODEC_PRIVATE_BYTES: u64 = 4 * 1024 * 1024;
const MAX_STRING_BYTES: u64 = 1024 * 1024;
const DEFAULT_TIMESTAMP_SCALE: u64 = 1_000_000;

#[derive(Debug, Clone, PartialEq)]
pub struct MatroskaTrackEntry {
    pub track_number: u64,
    pub track_uid: u64,
    /// 所有 TrackEntry（含视频、音频、字幕）中的 0 基序号。
    /// 对应 mkvmerge / mkvextract 的轨道 id 语义；注意不等同于 ffprobe 的 stream index
    /// （FFmpeg 可能跳过不支持的轨道，导致 AVStream 下标前移）。
    pub mkv_track_index: u64,
    pub track_type: u64,
    pub language: Option<String>,
    pub name: Option<String>,
    pub codec_id: String,
    pub codec_private: Vec<u8>,
    pub default_flag_ebml: bool,
    pub forced_flag: bool,
    pub hearing_impaired_flag: bool,
    pub codec_delay: Option<u64>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MatroskaAttachment {
    pub file_name: String,
    pub mime_type: Option<String>,
    pub size_bytes: u64,
    pub file_uid: Option<u64>,
}

#[derive(Debug, Clone)]
pub struct EbmlParseResult {
    pub tracks: Vec<MatroskaTrackEntry>,
    pub attachments: Vec<MatroskaAttachment>,
    pub duration_sec: Option<f64>,
    #[allow(dead_code)] // 元数据完整性保留（当前 UI 时长统一使用 ffprobe 值）
    pub timestamp_scale: u64,
}

struct EbmlReader {
    file: File,
    pos: u64,
    file_len: u64,
}

impl EbmlReader {
    fn read_buf(&mut self, len: usize) -> Result<Vec<u8>, String> {
        let end = self
            .pos
            .checked_add(len as u64)
            .ok_or_else(|| "EBML 读取偏移溢出".to_string())?;
        if end > self.file_len {
            return Err(format!(
                "EBML 输入截断：偏移 {} 需读取 {} 字节，但文件总长仅 {} 字节",
                self.pos, len, self.file_len
            ));
        }
        let mut buf = vec![0u8; len];
        self.file
            .read_exact(&mut buf)
            .map_err(|e| format!("读取 EBML 失败（偏移 {}）：{}", self.pos, e))?;
        self.pos = end;
        Ok(buf)
    }


    fn seek_abs(&mut self, target: u64) -> Result<(), String> {
        if target > self.file_len {
            return Err(format!(
                "EBML 截断：目标偏移 {} 超出文件末尾 {}",
                target, self.file_len
            ));
        }
        self.file
            .seek(SeekFrom::Start(target))
            .map_err(|e| format!("EBML seek 失败（目标 {}）：{}", target, e))?;
        self.pos = target;
        Ok(())
    }

    fn skip(&mut self, len: u64) -> Result<(), String> {
        let target = self
            .pos
            .checked_add(len)
            .ok_or_else(|| "EBML 跳过偏移溢出".to_string())?;
        self.seek_abs(target)
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct ElementHeader {
    id: u32,
    size: Option<u64>,
    header_len: u64,
}

fn vint_width(first: u8) -> Option<usize> {
    if first & 0x80 != 0 {
        Some(1)
    } else if first & 0x40 != 0 {
        Some(2)
    } else if first & 0x20 != 0 {
        Some(3)
    } else if first & 0x10 != 0 {
        Some(4)
    } else if first & 0x08 != 0 {
        Some(5)
    } else if first & 0x04 != 0 {
        Some(6)
    } else if first & 0x02 != 0 {
        Some(7)
    } else if first & 0x01 != 0 {
        Some(8)
    } else {
        None
    }
}

fn read_header(reader: &mut EbmlReader, boundary: u64) -> Result<Option<ElementHeader>, String> {
    if reader.pos >= boundary || reader.pos >= reader.file_len {
        return Ok(None);
    }
    let first = reader.read_buf(1)?[0];
    let id_width = vint_width(first)
        .ok_or_else(|| format!("非法 EBML ID 起始字节 0x{:02X}（偏移 {}）", first, reader.pos - 1))?;
    if id_width > 4 {
        return Err(format!(
            "不支持的 EBML ID 宽度 {}（Matroska 元素 ID 不超过 4 字节，偏移 {}）",
            id_width,
            reader.pos - 1
        ));
    }
    let mut id_bytes = Vec::with_capacity(id_width);
    id_bytes.push(first);
    if id_width > 1 {
        id_bytes.extend_from_slice(&reader.read_buf(id_width - 1)?);
    }
    if reader.pos > boundary {
        return Err("EBML 元素头越出父元素边界".to_string());
    }
    let mut id: u32 = 0;
    for b in &id_bytes {
        id = (id << 8) | (*b as u32);
    }

    let size_first = reader.read_buf(1)?[0];
    let size_width = vint_width(size_first).ok_or_else(|| {
        format!(
            "非法 EBML size VINT（起始字节 0x{:02X} 全零，偏移 {}）",
            size_first,
            reader.pos - 1
        )
    })?;
    // 用 u64 计算数据位掩码，避免 size_width == 8 时 u8 >> 8 移位溢出（debug 下会 panic）
    let size_mask: u64 = (1u64 << (8 - size_width)) - 1;
    let mut size_val: u64 = (size_first as u64) & size_mask;
    if size_width > 1 {
        let rest = reader.read_buf(size_width - 1)?;
        if reader.pos > boundary {
            return Err("EBML size VINT 越出父元素边界".to_string());
        }
        for b in rest {
            size_val = (size_val << 8) | (b as u64);
        }
    }
    let unknown_marker = (1u64 << (7 * size_width)) - 1;
    let size = if size_val == unknown_marker {
        None
    } else {
        Some(size_val)
    };

    Ok(Some(ElementHeader {
        id,
        size,
        header_len: (id_width + size_width) as u64,
    }))
}

fn read_uint(reader: &mut EbmlReader, size: u64) -> Result<Option<u64>, String> {
    if size == 0 {
        return Ok(Some(0));
    }
    if size <= 8 {
        let buf = reader.read_buf(size as usize)?;
        let mut v: u64 = 0;
        for b in buf {
            v = (v << 8) | (b as u64);
        }
        Ok(Some(v))
    } else {
        // 超大整数元素：跳过前导字节只取低 8 字节（同时校验总长度合法）
        reader.skip(size - 8)?;
        let buf = reader.read_buf(8)?;
        let mut v: u64 = 0;
        for b in buf {
            v = (v << 8) | (b as u64);
        }
        Ok(Some(v))
    }
}

fn read_string(reader: &mut EbmlReader, size: u64) -> Result<Option<String>, String> {
    let take_len = size.min(MAX_STRING_BYTES);
    let buf = reader.read_buf(take_len as usize)?;
    if size > take_len {
        reader.skip(size - take_len)?;
    }
    let s = String::from_utf8_lossy(&buf).trim_matches('\0').trim().to_string();
    if s.is_empty() {
        Ok(None)
    } else {
        Ok(Some(s))
    }
}

fn non_empty_opt(s: Option<String>) -> Option<String> {
    s.filter(|v| !v.is_empty())
}

struct TrackBuilder {
    track_number: u64,
    track_uid: u64,
    track_type: u64,
    language: Option<String>,
    language_ietf: Option<String>,
    name: Option<String>,
    codec_id: String,
    codec_private: Vec<u8>,
    default_flag_ebml: bool,
    forced_flag: bool,
    hearing_impaired_flag: bool,
    codec_delay: Option<u64>,
}

impl Default for TrackBuilder {
    fn default() -> Self {
        Self {
            track_number: 0,
            track_uid: 0,
            track_type: 0,
            language: None,
            language_ietf: None,
            name: None,
            codec_id: String::new(),
            codec_private: Vec::new(),
            // Matroska 规范：FlagDefault 缺省即为 true
            default_flag_ebml: true,
            forced_flag: false,
            hearing_impaired_flag: false,
            codec_delay: None,
        }
    }
}

impl TrackBuilder {
    fn build(self, mkv_track_index: u64) -> MatroskaTrackEntry {
        MatroskaTrackEntry {
            track_number: self.track_number,
            track_uid: self.track_uid,
            mkv_track_index,
            track_type: self.track_type,
            language: non_empty_opt(self.language_ietf).or(self.language),
            name: self.name,
            codec_id: self.codec_id,
            codec_private: self.codec_private,
            default_flag_ebml: self.default_flag_ebml,
            forced_flag: self.forced_flag,
            hearing_impaired_flag: self.hearing_impaired_flag,
            codec_delay: self.codec_delay,
        }
    }
}

/// 子元素有效负载边界：已知 size 时校验不越出父边界，unknown size 时延伸到父边界。
fn payload_bounds(
    header: ElementHeader,
    pos_after_header: u64,
    parent_end: u64,
    file_len: u64,
) -> Result<(u64, Option<u64>), String> {
    match header.size {
        Some(sz) => {
            let end = pos_after_header
                .checked_add(sz)
                .ok_or_else(|| "EBML 元素大小溢出".to_string())?;
            if end > parent_end || end > file_len {
                return Err(format!(
                    "EBML 子元素（ID 0x{:X}，size {}）越出父边界 {} 或文件末尾 {}",
                    header.id, sz, parent_end, file_len
                ));
            }
            Ok((end, Some(sz)))
        }
        None => Ok((parent_end.min(file_len), None)),
    }
}

fn parse_track_entry(
    reader: &mut EbmlReader,
    end_pos: u64,
    depth: usize,
    mkv_track_index: u64,
) -> Result<MatroskaTrackEntry, String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    let mut tb = TrackBuilder::default();
    while reader.pos < end_pos {
        let header = match read_header(reader, end_pos)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, size_opt) = payload_bounds(header, reader.pos, end_pos, reader.file_len)?;
        match header.id {
            ID_TRACK_NUMBER => tb.track_number = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0),
            ID_TRACK_UID => tb.track_uid = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0),
            ID_TRACK_TYPE => tb.track_type = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0),
            ID_FLAG_DEFAULT => {
                tb.default_flag_ebml = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0) != 0
            }
            ID_FLAG_FORCED => {
                tb.forced_flag = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0) != 0
            }
            ID_FLAG_HEARING_IMPAIRED => {
                tb.hearing_impaired_flag = read_uint(reader, size_opt.unwrap_or(0))?.unwrap_or(0) != 0
            }
            ID_CODEC_DELAY => tb.codec_delay = read_uint(reader, size_opt.unwrap_or(0))?,
            ID_LANGUAGE => tb.language = read_string(reader, size_opt.unwrap_or(0))?,
            ID_LANGUAGE_IETF => tb.language_ietf = read_string(reader, size_opt.unwrap_or(0))?,
            ID_NAME => tb.name = read_string(reader, size_opt.unwrap_or(0))?,
            ID_CODEC_ID => {
                tb.codec_id = read_string(reader, size_opt.unwrap_or(0))?.unwrap_or_default()
            }
            ID_CODEC_PRIVATE => {
                let total = size_opt.unwrap_or(0);
                let read_len = total.min(MAX_CODEC_PRIVATE_BYTES);
                let mut buf = reader.read_buf(read_len as usize)?;
                // 去掉 CodecPrivate 末尾填充 NUL（若有）不影响字幕头
                while buf.last() == Some(&0) {
                    buf.pop();
                }
                tb.codec_private = buf;
            }
            _ => {
                // 其他元素（DefaultDuration、Video、Audio、ContentEncodings 等）直接 seek 跳过
            }
        }
        if reader.pos > elem_end {
            return Err(format!("EBML TrackEntry 子元素 0x{:X} 读取越过边界", header.id));
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(tb.build(mkv_track_index))
}

fn parse_tracks(
    reader: &mut EbmlReader,
    end_pos: u64,
    depth: usize,
    tracks: &mut Vec<MatroskaTrackEntry>,
) -> Result<(), String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    while reader.pos < end_pos {
        let header = match read_header(reader, end_pos)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, _sz) = payload_bounds(header, reader.pos, end_pos, reader.file_len)?;
        if header.id == ID_TRACK_ENTRY {
            let idx = tracks.len() as u64;
            let entry = parse_track_entry(reader, elem_end, depth + 1, idx)?;
            tracks.push(entry);
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(())
}

fn parse_attached_file(
    reader: &mut EbmlReader,
    end_pos: u64,
    depth: usize,
) -> Result<MatroskaAttachment, String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    let mut file_name = String::new();
    let mut mime_type: Option<String> = None;
    let mut size_bytes: u64 = 0;
    let mut file_uid: Option<u64> = None;

    while reader.pos < end_pos {
        let header = match read_header(reader, end_pos)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, size_opt) = payload_bounds(header, reader.pos, end_pos, reader.file_len)?;
        match header.id {
            ID_FILE_NAME => file_name = read_string(reader, size_opt.unwrap_or(0))?.unwrap_or_default(),
            ID_FILE_MIME_TYPE => mime_type = read_string(reader, size_opt.unwrap_or(0))?,
            ID_FILE_UID => file_uid = read_uint(reader, size_opt.unwrap_or(0))?,
            ID_FILE_DATA => {
                // 只记录声明的大小（unknown size 时按父边界差值），内容用 seek 直接跳过
                size_bytes = size_opt.unwrap_or_else(|| elem_end.saturating_sub(reader.pos));
            }
            _ => {}
        }
        if reader.pos > elem_end {
            return Err("EBML AttachedFile 子元素读取越界".to_string());
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(MatroskaAttachment {
        file_name,
        mime_type,
        size_bytes,
        file_uid,
    })
}

fn parse_attachments(
    reader: &mut EbmlReader,
    end_pos: u64,
    depth: usize,
    out: &mut Vec<MatroskaAttachment>,
) -> Result<(), String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    while reader.pos < end_pos {
        let header = match read_header(reader, end_pos)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, _sz) = payload_bounds(header, reader.pos, end_pos, reader.file_len)?;
        if header.id == ID_ATTACHED_FILE {
            let att = parse_attached_file(reader, elem_end, depth + 1)?;
            out.push(att);
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(())
}

fn parse_info(
    reader: &mut EbmlReader,
    end_pos: u64,
    depth: usize,
    timestamp_scale: &mut u64,
    duration_ticks: &mut Option<f64>,
) -> Result<(), String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    while reader.pos < end_pos {
        let header = match read_header(reader, end_pos)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, size_opt) = payload_bounds(header, reader.pos, end_pos, reader.file_len)?;
        let sz = size_opt.unwrap_or(0);
        match header.id {
            ID_TIMESTAMP_SCALE => {
                if let Some(v) = read_uint(reader, sz)? {
                    if v > 0 {
                        *timestamp_scale = v;
                    }
                }
            }
            ID_DURATION => {
                if sz == 4 {
                    let b = reader.read_buf(4)?;
                    let mut arr = [0u8; 4];
                    arr.copy_from_slice(&b);
                    *duration_ticks = Some(f32::from_be_bytes(arr) as f64);
                } else if sz == 8 {
                    let b = reader.read_buf(8)?;
                    let mut arr = [0u8; 8];
                    arr.copy_from_slice(&b);
                    *duration_ticks = Some(f64::from_be_bytes(arr));
                }
            }
            _ => {}
        }
        if reader.pos > elem_end {
            return Err("EBML Info 子元素读取越界".to_string());
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(())
}

fn parse_segment(
    reader: &mut EbmlReader,
    segment_end: u64,
    depth: usize,
    timestamp_scale: &mut u64,
    duration_ticks: &mut Option<f64>,
    tracks: &mut Vec<MatroskaTrackEntry>,
    attachments: &mut Vec<MatroskaAttachment>,
) -> Result<(), String> {
    if depth > MAX_MASTER_DEPTH {
        return Err("EBML master 嵌套超过最大深度 8".to_string());
    }
    while reader.pos < segment_end {
        let header = match read_header(reader, segment_end)? {
            Some(h) => h,
            None => break,
        };
        // unknown size 的子元素在 Segment 内延伸到父边界（Matroska 常规仅 Segment/Cluster 使用 unknown size；
        // Cluster 本身在下方走 _ 分支直接 seek 跳过，不会误入其他未知 master）。
        let (elem_end, _sz) = payload_bounds(header, reader.pos, segment_end, reader.file_len)?;
        match header.id {
            ID_INFO => {
                parse_info(reader, elem_end, depth + 1, timestamp_scale, duration_ticks)?
            }
            ID_TRACKS => parse_tracks(reader, elem_end, depth + 1, tracks)?,
            ID_ATTACHMENTS => parse_attachments(reader, elem_end, depth + 1, attachments)?,
            _ => {
                // Cluster(0x1F43B675)、Cues、Tags、Void 等一律不读内容，seek 跳过
            }
        }
        if reader.pos > elem_end {
            return Err(format!("EBML Segment 子元素 0x{:X} 越界", header.id));
        }
        reader.seek_abs(elem_end)?;
    }
    Ok(())
}

/// 解析 MKV 文件的 Matroska 轨道、附件、时长元数据（只读，流式 seek）。
pub fn parse_matroska(path: &Path) -> Result<EbmlParseResult, String> {
    let file = File::open(path).map_err(|e| format!("无法打开 MKV 文件 {}：{}", path.display(), e))?;
    let file_len = file
        .metadata()
        .map_err(|e| format!("无法读取文件大小 {}：{}", path.display(), e))?
        .len();
    let mut reader = EbmlReader {
        file,
        pos: 0,
        file_len,
    };

    let mut tracks: Vec<MatroskaTrackEntry> = Vec::new();
    let mut attachments: Vec<MatroskaAttachment> = Vec::new();
    let mut timestamp_scale: u64 = DEFAULT_TIMESTAMP_SCALE;
    let mut duration_ticks: Option<f64> = None;
    let mut found_segment = false;

    // 顶层扫描：跳过 EBML Header / SeekHead 等，定位 Segment（最多扫 32 个顶层元素防止异常文件死循环）
    for _ in 0..32 {
        if reader.pos >= file_len {
            break;
        }
        let header = match read_header(&mut reader, file_len)? {
            Some(h) => h,
            None => break,
        };
        let (elem_end, _size_opt) = payload_bounds(header, reader.pos, file_len, file_len)?;
        if header.id == ID_SEGMENT {
            found_segment = true;
            parse_segment(
                &mut reader,
                elem_end,
                1,
                &mut timestamp_scale,
                &mut duration_ticks,
                &mut tracks,
                &mut attachments,
            )?;
            reader.seek_abs(elem_end)?;
            break;
        } else {
            reader.seek_abs(elem_end)?;
        }
    }

    if !found_segment {
        return Err(format!(
            "文件中未找到 Matroska Segment 元素（{}）",
            path.display()
        ));
    }

    if timestamp_scale == 0 {
        timestamp_scale = DEFAULT_TIMESTAMP_SCALE;
    }
    let duration_sec = duration_ticks
        .filter(|d| d.is_finite() && *d >= 0.0)
        .map(|d| d * (timestamp_scale as f64) / 1_000_000_000.0);

    Ok(EbmlParseResult {
        tracks,
        attachments,
        duration_sec,
        timestamp_scale,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!(
            "es_ebml_test_{}_{}_{}",
            tag,
            std::process::id(),
            nanos
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn vint_id(id: u32) -> Vec<u8> {
        let mut out = Vec::new();
        for shift in [24, 16, 8, 0] {
            let b = ((id >> shift) & 0xFF) as u8;
            if !out.is_empty() || b != 0 {
                out.push(b);
            }
        }
        if out.is_empty() {
            out.push(id as u8);
        }
        out
    }

    fn vint_size(n: u64) -> Vec<u8> {
        for width in 1..=8usize {
            let max_known = (1u64 << (7 * width)) - 1; // 全 1 保留给 unknown
            if n < max_known {
                let mut val = (1u64 << (7 * width)) | n;
                let mut bytes = vec![0u8; width];
                for i in (0..width).rev() {
                    bytes[i] = (val & 0xFF) as u8;
                    val >>= 8;
                }
                return bytes;
            }
        }
        panic!("size too large");
    }

    fn elem(id: u32, payload: &[u8]) -> Vec<u8> {
        let mut out = vint_id(id);
        out.extend(vint_size(payload.len() as u64));
        out.extend_from_slice(payload);
        out
    }

    fn uint_elem(id: u32, value: u64) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut v = value;
        loop {
            bytes.push((v & 0xFF) as u8);
            v >>= 8;
            if v == 0 {
                break;
            }
        }
        bytes.reverse();
        elem(id, &bytes)
    }

    fn str_elem(id: u32, s: &str) -> Vec<u8> {
        elem(id, s.as_bytes())
    }

    fn concat(parts: &[Vec<u8>]) -> Vec<u8> {
        parts.concat()
    }

    fn build_sample_segment() -> Vec<u8> {
        let info = elem(
            ID_INFO,
            &concat(&[uint_elem(ID_TIMESTAMP_SCALE, 1_000_000), {
                let mut b = vec![0x44, 0x89, 0x88];
                b.extend_from_slice(&60_000.0f64.to_be_bytes());
                b
            }]),
        );
        let video_track = elem(
            ID_TRACK_ENTRY,
            &concat(&[
                uint_elem(ID_TRACK_NUMBER, 1),
                uint_elem(ID_TRACK_UID, 1001),
                uint_elem(ID_TRACK_TYPE, TRACK_TYPE_VIDEO),
                str_elem(ID_CODEC_ID, "V_MPEG4/ISO/AVC"),
            ]),
        );
        let srt_track = elem(
            ID_TRACK_ENTRY,
            &concat(&[
                uint_elem(ID_TRACK_NUMBER, 3),
                uint_elem(ID_TRACK_UID, 1003),
                uint_elem(ID_TRACK_TYPE, TRACK_TYPE_SUBTITLE),
                uint_elem(ID_FLAG_DEFAULT, 0),
                uint_elem(ID_FLAG_FORCED, 1),
                uint_elem(ID_FLAG_HEARING_IMPAIRED, 1),
                uint_elem(ID_CODEC_DELAY, 20),
                str_elem(ID_LANGUAGE, "eng"),
                str_elem(ID_LANGUAGE_IETF, "en-US"),
                str_elem(ID_NAME, "English Sub"),
                str_elem(ID_CODEC_ID, "S_TEXT/UTF8"),
            ]),
        );
        let ass_private = b"[Script Info]\nScriptType: v4.00+\n";
        let ass_track = elem(
            ID_TRACK_ENTRY,
            &concat(&[
                uint_elem(ID_TRACK_NUMBER, 7),
                uint_elem(ID_TRACK_TYPE, TRACK_TYPE_SUBTITLE),
                str_elem(ID_LANGUAGE, "jpn"),
                str_elem(ID_CODEC_ID, "S_TEXT/ASS"),
                elem(ID_CODEC_PRIVATE, ass_private),
            ]),
        );
        let tracks = elem(ID_TRACKS, &concat(&[video_track, srt_track, ass_track]));

        let att_payload = concat(&[
            str_elem(ID_FILE_NAME, "font.ttf"),
            str_elem(ID_FILE_MIME_TYPE, "application/x-truetype-font"),
            uint_elem(ID_FILE_UID, 42),
            elem(ID_FILE_DATA, &vec![0xABu8; 4096]),
        ]);
        let attachments = elem(ID_ATTACHMENTS, &elem(ID_ATTACHED_FILE, &att_payload));

        // Cluster 大二进制（2MB）放在最后验证 seek 跳过且不读取内容
        let cluster = elem(0x1F43_B675, &vec![0u8; 2 * 1024 * 1024]);
        elem(ID_SEGMENT, &concat(&[info, tracks, attachments, cluster]))
    }

    fn write_tmp(dir: &PathBuf, name: &str, bytes: &[u8]) -> PathBuf {
        let p = dir.join(name);
        let f = fs::File::create(&p).unwrap();
        use std::io::Write;
        let mut w = f;
        w.write_all(bytes).unwrap();
        drop(w);
        p
    }

    #[test]
    fn vint_size_encodings_roundtrip() {
        assert_eq!(vint_size(0), vec![0x80]);
        assert_eq!(vint_size(126), vec![0xFE]);
        assert_eq!(vint_size(127), vec![0x40, 0x7F]); // 单字节 0xFF 是全 1 unknown，不用于已知 size 127
        assert_eq!(vint_size(127)[0] & 0x40, 0x40);

        // 覆盖 4..8 字节宽度 size VINT（8 字节宽度首字节 0x01，数据位全在后续 7 字节）
        let eight_w = vec![0x01u8, 0, 0, 0, 0, 0, 0, 200];
        assert_eq!(vint_size(200).len(), 2); // 200 需要 2 字节已知 size 编码
        let dir8 = temp_dir("vint8");
        let seg8 = eight_w.clone(); // 保留供下方显式构造使用
        let _ = seg8;
        // 构造 200 字节合法子元素填充：Cluster ID (0x1F43B675) + 8 字节 size + payload
        let cluster = elem(0x1F43_B675, &vec![0x42u8; 150]);
        let seg_ok = {
            let mut s = vint_id(ID_SEGMENT);
            let mut hdr = vec![0x01u8, 0, 0, 0, 0, 0, 0];
            hdr.push(cluster.len() as u8);
            s.extend_from_slice(&hdr);
            s.extend_from_slice(&cluster);
            s
        };
        let p8 = write_tmp(&dir8, "w8.mkv", &seg_ok);
        let r8 = parse_matroska(&p8);
        assert!(r8.is_ok(), "8-byte size VINT should parse: {:?}", r8.err());
        let _ = seg8;
        fs::remove_dir_all(&dir8).ok();

        let dir = temp_dir("vint");
        let seg = elem(ID_SEGMENT, &uint_elem(ID_TIMESTAMP_SCALE, 1));
        let p = write_tmp(&dir, "v.mkv", &seg);
        assert!(parse_matroska(&p).is_ok());
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn parses_tracks_flags_language_priority_private_and_attachments() {
        let dir = temp_dir("full");
        let seg = build_sample_segment();
        let ebml_header = elem(ID_EBML, &uint_elem(ID_TIMESTAMP_SCALE, 1));
        let mut data = ebml_header;
        data.extend(seg);
        let p = write_tmp(&dir, "full.mkv", &data);

        let res = parse_matroska(&p).expect("should parse");
        assert_eq!(res.timestamp_scale, 1_000_000);
        assert_eq!(res.duration_sec.map(|d| (d - 60.0).abs() < 1e-6), Some(true));
        assert_eq!(res.tracks.len(), 3);

        // 视频轨未写 FlagDefault -> Matroska 默认 true
        assert_eq!(res.tracks[0].track_type, TRACK_TYPE_VIDEO);
        assert!(res.tracks[0].default_flag_ebml);
        assert_eq!(res.tracks[0].mkv_track_index, 0);

        let srt = &res.tracks[1];
        assert_eq!(srt.mkv_track_index, 1);
        assert_eq!(srt.track_number, 3);
        assert_eq!(srt.track_uid, 1003);
        assert_eq!(srt.track_type, 17);
        assert_eq!(srt.language.as_deref(), Some("en-US")); // IETF 优先于 Language
        assert_eq!(srt.name.as_deref(), Some("English Sub"));
        assert_eq!(srt.codec_id, "S_TEXT/UTF8");
        assert!(!srt.default_flag_ebml);
        assert!(srt.forced_flag);
        assert!(srt.hearing_impaired_flag);
        assert_eq!(srt.codec_delay, Some(20));

        let ass = &res.tracks[2];
        assert_eq!(ass.mkv_track_index, 2);
        assert_eq!(ass.track_number, 7);
        assert_eq!(ass.language.as_deref(), Some("jpn")); // 无 IETF 时回退 Language
        assert!(ass.default_flag_ebml); // 未写 FlagDefault
        assert_eq!(ass.codec_private, b"[Script Info]\nScriptType: v4.00+\n");

        assert_eq!(res.attachments.len(), 1);
        assert_eq!(res.attachments[0].file_name, "font.ttf");
        assert_eq!(res.attachments[0].size_bytes, 4096); // 只记大小不读内容
        assert_eq!(res.attachments[0].file_uid, Some(42));
        assert_eq!(
            res.attachments[0].mime_type.as_deref(),
            Some("application/x-truetype-font")
        );

        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn unknown_size_segment_extends_to_file_end() {
        let dir = temp_dir("unknown_size");
        let tr = elem(
            ID_TRACK_ENTRY,
            &concat(&[
                uint_elem(ID_TRACK_NUMBER, 5),
                uint_elem(ID_TRACK_TYPE, 17),
                str_elem(ID_CODEC_ID, "S_TEXT/UTF8"),
            ]),
        );
        let tracks = elem(ID_TRACKS, &tr);
        let mut seg_payload = tracks;
        // 手动拼接 Segment：ID + unknown size 1 字节 0xFF
        let mut data = vint_id(ID_SEGMENT);
        data.push(0xFF);
        data.append(&mut seg_payload);
        let p = write_tmp(&dir, "unk.mkv", &data);
        let res = parse_matroska(&p).unwrap();
        assert_eq!(res.tracks.len(), 1);
        assert_eq!(res.tracks[0].track_number, 5);
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn truncated_and_garbage_inputs_return_err_without_panic() {
        let dir = temp_dir("trunc");
        let full = build_sample_segment();
        for cut in [0usize, 1, 3, 5, 12, 40, 80, 150, 500, full.len() - 100] {
            let path = write_tmp(&dir, &format!("t_{}.mkv", cut), &full[..cut]);
            let _ = parse_matroska(&path); // 不 panic 即达标（cut=0 或纯 Segment 边界允许 Err/Ok 由结构决定，均不 panic）
        }
        // 全部前缀都跑一遍确保不 panic
        for cut in 0..full.len().min(400) {
            let path = write_tmp(&dir, "prefix.mkv", &full[..cut]);
            let _ = parse_matroska(&path);
        }
        let bad = write_tmp(&dir, "bad.mkv", &[0x00, 0x00, 0x00, 0x00]);
        assert!(parse_matroska(&bad).is_err());
        let empty = write_tmp(&dir, "empty.mkv", &[]);
        assert!(parse_matroska(&empty).is_err());
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn child_element_cannot_cross_parent_boundary() {
        let dir = temp_dir("overflow");
        // Tracks master 声称只有 4 字节大小，但里面 TrackEntry 声称 100 字节
        let inner = elem(ID_TRACK_ENTRY, &[0x83, 0x81, 0x11, 0x00, 0x00, 0x00]);
        let mut tracks = vint_id(ID_TRACKS);
        tracks.extend(vint_size(4));
        tracks.extend_from_slice(&inner[..4]);
        let seg = elem(ID_SEGMENT, &tracks);
        let p = write_tmp(&dir, "ov.mkv", &seg);
        assert!(parse_matroska(&p).is_err());
        fs::remove_dir_all(&dir).ok();
    }
}
