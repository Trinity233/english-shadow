/**
 * 存储与缓存设置纯逻辑（不依赖 DOM / store，可独立单测）。
 */

import type { StorageOverview } from '../types';

/** 人类可读字节数（1024 进制，B 取整，其余最多 1 位小数）。 */
export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'] as const;
  let value = n / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit]}`;
}

/** 校验资料库路径输入：非空、无 Windows 非法字符、必须为盘符绝对路径或 UNC 共享路径。 */
export function validateLibraryPathInput(raw: string): { ok: boolean; message?: string } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: false, message: '请输入新的资料库目录路径' };
  }
  if (/[<>|*?"]/.test(trimmed)) {
    return { ok: false, message: '路径不能包含 < > | * ? " 等非法字符' };
  }
  if (/[\u0000-\u001f]/.test(trimmed)) {
    return { ok: false, message: '路径不能包含控制字符' };
  }
  const isDriveAbs = /^[A-Za-z]:[\\/]/.test(trimmed);
  const isUncAbs = /^\\\\[^\\/]+[\\/][^\\/]+/.test(trimmed);
  if (!isDriveAbs && !isUncAbs) {
    return { ok: false, message: '请输入绝对路径（如 D:\\EnglishShadowLibrary 或 \\\\server\\share\\Library）' };
  }
  return { ok: true };
}

/** 预计可通过白名单清理回收的字节（波形缓存 + 测试录音缓存 + 分离暂存目录）。 */
export function reclaimableEstimateBytes(overview: StorageOverview): number {
  const parts = [
    overview.waveformCacheBytes,
    overview.micTestCacheBytes,
    overview.tmpStagingBytes,
  ];
  return parts.reduce((sum, v) => sum + (Number.isFinite(v) && v > 0 ? v : 0), 0);
}

/** 返回清理按钮应禁用的具体原因；可清理时返回 null。 */
export function cacheCleanupDisabledReason(
  overview: StorageOverview | null,
  loading: boolean,
): string | null {
  if (loading) return '正在统计存储占用，请稍候…';
  if (!overview) return '尚未获取存储统计，请刷新统计';
  if (overview.sidecarBusy) return 'AI 任务正在运行中，请等待完成或取消后再清理临时缓存';
  if (reclaimableEstimateBytes(overview) <= 0) return '当前没有可清理的临时缓存';
  return null;
}
