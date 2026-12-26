/** 时间码与容量格式化。 */

function pad(value: number, size: number): string {
  return String(Math.floor(value)).padStart(size, '0');
}

/** 精确时间码：HH:MM:SS.mmm */
export function formatTimecode(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '00:00:00.000';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);
  const ms = Math.round((seconds - Math.floor(seconds)) * 1000);
  return `${pad(hours, 2)}:${pad(minutes, 2)}:${pad(secs, 2)}.${pad(Math.min(ms, 999), 3)}`;
}

/** 简短时长：MM:SS 或 HH:MM:SS */
export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '00:00';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);
  return hours > 0
    ? `${pad(hours, 2)}:${pad(minutes, 2)}:${pad(secs, 2)}`
    : `${pad(minutes, 2)}:${pad(secs, 2)}`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

export function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

/**
 * 解析用户输入的时间码。
 * 支持：`HH:MM:SS.mmm`、`MM:SS.mmm`、`SS.mmm`、纯秒数。
 * 解析失败返回 null（调用方应忽略本次修改）。
 */
export function parseTimecode(input: string): number | null {
  const raw = input.trim().replace(',', '.');
  if (!raw) return null;

  // 纯秒数
  if (/^\d+(\.\d+)?$/.test(raw)) {
    const value = Number(raw);
    return Number.isFinite(value) ? value : null;
  }

  const parts = raw.split(':');
  if (parts.length < 2 || parts.length > 3) return null;

  const nums = parts.map((p) => Number(p.trim()));
  if (nums.some((n) => !Number.isFinite(n) || n < 0)) return null;

  let seconds = 0;
  if (nums.length === 3) {
    seconds = nums[0] * 3600 + nums[1] * 60 + nums[2];
  } else {
    seconds = nums[0] * 60 + nums[1];
  }
  return Number.isFinite(seconds) ? seconds : null;
}
