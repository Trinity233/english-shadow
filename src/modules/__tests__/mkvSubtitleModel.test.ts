import { describe, expect, it } from 'vitest';
import {
  codecKindBadge,
  defaultSelectedTextStreamIndices,
  extractLogicalFormatLabel,
  flagBadges,
  formatBytes,
  formatDurationClock,
  isImageExtractable,
  isTextImportable,
  recommendedDefaultStreamIndices,
  streamLanguageLabel,
  streamPrimaryLabel,
} from '../mkvSubtitleModel';
import type { MkvSubtitleScanResult, MkvSubtitleStreamInfo } from '../../types';

function makeStream(partial: Partial<MkvSubtitleStreamInfo> = {}): MkvSubtitleStreamInfo {
  return {
    streamIndex: 2,
    subtitleOrdinal: 0,
    mkvTrackIndex: 1,
    matroskaTrackNumber: 2,
    trackUid: null,
    trackName: null,
    language: 'eng',
    normalizedLanguage: 'en',
    codecId: 'S_TEXT/UTF8',
    ffmpegCodecName: 'subrip',
    codecPrivateSize: 0,
    defaultFlag: false,
    forcedFlag: false,
    hearingImpairedFlag: false,
    subtitleKind: 'text',
    imageFormat: null,
    targetFormat: 'SRT',
    textImportSupported: true,
    rawExtractSupported: true,
    unsupportedReason: null,
    alreadyImported: false,
    importedTrackId: null,
    nativeSupported: true,
    ...partial,
  };
}

function makeScan(streams: MkvSubtitleStreamInfo[]): MkvSubtitleScanResult {
  return {
    projectId: 'p1',
    isMkv: true,
    containerFormat: 'Matroska',
    videoFileName: 'Movie.mkv',
    videoRelPath: 'Movie.mkv',
    durationSec: 3600,
    width: 1920,
    height: 1080,
    fps: 23.976,
    videoCodec: 'hevc',
    audioStreams: [],
    subtitleStreams: streams,
    attachments: [],
    externalSubtitles: [],
    externalDir: 'D:/Movies',
    imageAssets: [],
  };
}

describe('mkvSubtitleModel 纯模型', () => {
  it('formatBytes 格式化常见字节大小并处理异常输入', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(-5)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1024)).toBe('1 KB');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(5 * 1024 * 1024)).toBe('5 MB');
    expect(formatBytes(Number.NaN)).toBe('0 B');
  });

  it('codecKindBadge 区分文本、PGS/VobSub 图像与未知编码', () => {
    expect(codecKindBadge(makeStream({ subtitleKind: 'text' }))).toBe('文本');
    expect(codecKindBadge(makeStream({ subtitleKind: 'image', imageFormat: 'PGS', codecId: 'S_HDMV/PGS' }))).toBe('图像 PGS');
    expect(codecKindBadge(makeStream({ subtitleKind: 'image', imageFormat: 'VobSub', codecId: 'S_VOBSUB' }))).toBe('图像 VobSub');
    expect(codecKindBadge(makeStream({ subtitleKind: 'unknown', imageFormat: null, codecId: 'S_TEXT/USF' }))).toBe('未知');
  });

  it('isTextImportable 要求文本类型、支持文本导入且具备 streamIndex', () => {
    expect(isTextImportable(makeStream())).toBe(true);
    expect(isTextImportable(makeStream({ streamIndex: null }))).toBe(false);
    expect(isTextImportable(makeStream({ textImportSupported: false }))).toBe(false);
    // USF：Matroska 中 subtitleKind 为 text 但编码不支持文本提取
    expect(
      isTextImportable(makeStream({ codecId: 'S_TEXT/USF', subtitleKind: 'text', textImportSupported: false })),
    ).toBe(false);
    expect(
      isTextImportable(makeStream({ subtitleKind: 'image', imageFormat: 'PGS', textImportSupported: false })),
    ).toBe(false);
    expect(
      isImageExtractable(makeStream({ subtitleKind: 'image', imageFormat: 'PGS', textImportSupported: false })),
    ).toBe(true);
    expect(isImageExtractable(makeStream({ subtitleKind: 'image', imageFormat: 'PGS', rawExtractSupported: false }))).toBe(false);
  });

  it('flagBadges 按顺序输出默认/强制/听障/已导入', () => {
    expect(flagBadges(makeStream())).toEqual([]);
    expect(
      flagBadges(
        makeStream({
          defaultFlag: true,
          forcedFlag: true,
          hearingImpairedFlag: true,
          alreadyImported: true,
        }),
      ),
    ).toEqual(['默认', '强制', '听障', '已导入']);
  });

  it('streamPrimaryLabel / streamLanguageLabel 优先轨道名并附语言与轨道号', () => {
    const named = makeStream({ trackName: 'English SDH', matroskaTrackNumber: 5 });
    expect(streamPrimaryLabel(named)).toContain('English SDH');
    expect(streamLanguageLabel(named)).toBe('en（eng）');
    const unnamed = makeStream({ trackName: null, matroskaTrackNumber: 4, language: 'chi', normalizedLanguage: 'zh' });
    expect(streamPrimaryLabel(unnamed)).toContain('4');
    expect(streamPrimaryLabel(unnamed)).toContain('zh');
  });

  it('默认预选优先 default 且未导入的文本轨；无 default 时选第一条未导入文本轨', () => {
    const scan = makeScan([
      makeStream({ streamIndex: 3, subtitleOrdinal: 0, defaultFlag: false }),
      makeStream({ streamIndex: 4, subtitleOrdinal: 1, defaultFlag: true }),
      makeStream({ streamIndex: 5, subtitleOrdinal: 2, defaultFlag: true, alreadyImported: true }),
      makeStream({
        streamIndex: 6,
        subtitleOrdinal: 3,
        subtitleKind: 'image',
        imageFormat: 'PGS',
        codecId: 'S_HDMV/PGS',
        defaultFlag: true,
        textImportSupported: false,
      }),
    ]);
    expect(defaultSelectedTextStreamIndices(scan)).toEqual([4]);
    // 图像轨绝不进预选；已导入的 default 在「默认推荐轨」中仍可选中
    expect(recommendedDefaultStreamIndices(scan)).toEqual([4, 5]);

    const noDefault = makeScan([
      makeStream({ streamIndex: 3, alreadyImported: true, defaultFlag: false }),
      makeStream({
        streamIndex: 7,
        defaultFlag: false,
        subtitleKind: 'image',
        imageFormat: 'VobSub',
        textImportSupported: false,
      }),
      makeStream({ streamIndex: 9, defaultFlag: false, alreadyImported: false }),
      makeStream({ streamIndex: 10, defaultFlag: false, alreadyImported: false }),
    ]);
    expect(defaultSelectedTextStreamIndices(noDefault)).toEqual([9]);
    expect(recommendedDefaultStreamIndices(noDefault)).toEqual([3]);
  });

  it('全部文本已导入或非文本时默认预选为空数组', () => {
    const scan = makeScan([
      makeStream({ streamIndex: 3, alreadyImported: true }),
      makeStream({ streamIndex: 4, textImportSupported: false }),
      makeStream({ streamIndex: 5, subtitleKind: 'image', imageFormat: 'PGS' }),
    ]);
    expect(defaultSelectedTextStreamIndices(scan)).toEqual([]);
  });

  it('extractLogicalFormatLabel 与 formatDurationClock', () => {
    expect(extractLogicalFormatLabel(makeStream({ codecId: 'S_TEXT/ASS', targetFormat: 'ASS' }))).toBe('ASS');
    expect(extractLogicalFormatLabel(makeStream({ codecId: 'S_TEXT/SSA', targetFormat: null }))).toBe('SSA');
    expect(extractLogicalFormatLabel(makeStream({ codecId: 'S_TEXT/WEBVTT', targetFormat: null }))).toBe('VTT');
    expect(
      extractLogicalFormatLabel(makeStream({ subtitleKind: 'image', imageFormat: 'PGS', codecId: 'S_HDMV/PGS', targetFormat: null })),
    ).toBe('SUP');
    expect(
      extractLogicalFormatLabel(makeStream({ subtitleKind: 'image', imageFormat: 'VobSub', codecId: 'S_VOBSUB', targetFormat: null })),
    ).toBe('IDX+SUB');
    expect(formatDurationClock(65)).toBe('01:05');
    expect(formatDurationClock(3661)).toBe('01:01:01');
  });
});
