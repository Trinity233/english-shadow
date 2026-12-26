import { describe, expect, it } from 'vitest';
import type { StorageOverview } from '../../types';
import {
  cacheCleanupDisabledReason,
  formatBytes,
  reclaimableEstimateBytes,
  validateLibraryPathInput,
} from '../storageModel';

function makeOverview(patch: Partial<StorageOverview> = {}): StorageOverview {
  return {
    libraryRoot: 'D:\\Library',
    freeDiskBytes: 10_000,
    totalDiskBytes: 20_000,
    libraryBytes: 1000,
    sourceVideoBytes: 100,
    stemsBytes: 100,
    recordingsBytes: 100,
    subtitlesBytes: 50,
    cacheBytes: 300,
    waveformCacheBytes: 100,
    micTestCacheBytes: 50,
    tmpStagingBytes: 150,
    logsBytes: 20,
    staleTmpDirs: 1,
    brokenProjects: 0,
    sidecarBusy: false,
    ...patch,
  };
}

describe('formatBytes', () => {
  it('格式化 0 与小字节、KB 与 GB', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(formatBytes(5 * 1024 * 1024 * 1024)).toBe('5.0 GB');
    expect(formatBytes(-10)).toBe('0 B');
    expect(formatBytes(Number.NaN)).toBe('0 B');
  });
});

describe('validateLibraryPathInput', () => {
  it('接受盘符绝对路径与 UNC 路径', () => {
    expect(validateLibraryPathInput('D:\\Data\\Library').ok).toBe(true);
    expect(validateLibraryPathInput('D:/Data/Library').ok).toBe(true);
    expect(validateLibraryPathInput('\\\\server\\share\\Library').ok).toBe(true);
  });

  it('拒绝空字符串、相对路径与非法字符', () => {
    expect(validateLibraryPathInput('').ok).toBe(false);
    expect(validateLibraryPathInput('   ').ok).toBe(false);
    expect(validateLibraryPathInput('foo/bar').ok).toBe(false);
    expect(validateLibraryPathInput('../Library').ok).toBe(false);
    expect(validateLibraryPathInput('C:foo').ok).toBe(false);
    expect(validateLibraryPathInput('D:\\Data\\*bad').ok).toBe(false);
    expect(validateLibraryPathInput('D:\\Data\\bad?').ok).toBe(false);
    expect(validateLibraryPathInput('D:\\Data\\<bad>').ok).toBe(false);
  });
});

describe('reclaimableEstimateBytes & cacheCleanupDisabledReason', () => {
  it('只累加三类可回收缓存', () => {
    expect(reclaimableEstimateBytes(makeOverview())).toBe(300);
  });

  it('加载中、AI 忙、无可清理项时给出禁用原因', () => {
    expect(cacheCleanupDisabledReason(null, true)).toContain('正在统计');
    expect(cacheCleanupDisabledReason(makeOverview({ sidecarBusy: true }), false)).toContain('AI 任务');
    expect(
      cacheCleanupDisabledReason(
        makeOverview({ waveformCacheBytes: 0, micTestCacheBytes: 0, tmpStagingBytes: 0 }),
        false,
      ),
    ).toContain('没有可清理');
    expect(cacheCleanupDisabledReason(makeOverview(), false)).toBeNull();
  });
});
