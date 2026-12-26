import { describe, expect, it } from 'vitest';
import {
  buildWordSegments,
  estimateWrappedLineCount,
  findActiveWordIndex,
  hasReliableWordTimestamps,
  searchCues,
  searchCuesDetailed,
  splitTextByRanges,
  type SubtitleCue,
  type SubtitleWord,
} from '../subtitleModel';
import {
  buildMicAudioConstraints,
  isDeviceConstraintError,
  isMicSignalSilent,
  micPeakToDb,
  micPeakToMeterPercent,
  normalizeMicDeviceList,
} from '../micModel';
import {
  CURSOR_IDLE_DELAY_MS,
  canHideCursor,
  cursorReducer,
  initialCursorState,
  type CursorEvent,
} from '../cursorModel';
import { normalizeLayout } from '../layoutModel';

function w(text: string, s: number, e: number, estimated = false): SubtitleWord {
  return { text, startSec: s, endSec: e, probability: 0.95, estimated };
}

describe('麦克风纯逻辑模型（micModel）', () => {
  it("绝不把伪设备 'default' / 'communications' 作为 exact 约束传入，真实哈希才用 exact", () => {
    const defC = buildMicAudioConstraints('default');
    const defAudio = defC.audio as MediaTrackConstraints;
    expect(defAudio.deviceId).toBeUndefined();

    const commC = buildMicAudioConstraints('communications');
    expect((commC.audio as MediaTrackConstraints).deviceId).toBeUndefined();

    const realC = buildMicAudioConstraints('abc123devicehash');
    expect((realC.audio as MediaTrackConstraints).deviceId).toEqual({ exact: 'abc123devicehash' });
  });

  it('输入电平换算与静音判定：系统静音噪声底 0.0003 判为静音，正常语音峰值 0.08 有明显电平', () => {
    expect(micPeakToDb(0.1)).toBeCloseTo(-20, 5);
    expect(micPeakToDb(0)).toBe(-120);
    expect(isMicSignalSilent(0.0003)).toBe(true);
    expect(isMicSignalSilent(0.08)).toBe(false);
    // 0.018（-35dB）在线性电平下几乎看不见，对数刻度下应 >= 30% 进度
    expect(micPeakToMeterPercent(0.018)).toBeGreaterThanOrEqual(40);
  });

  it('识别伪设备与枚举列表去重', () => {
    const list = normalizeMicDeviceList([
      { kind: 'audioinput', deviceId: 'default', label: '默认 - 麦克风阵列' },
      { kind: 'audioinput', deviceId: 'communications', label: '通信 - 其他' },
      { kind: 'audioinput', deviceId: 'hash1', label: '麦克风阵列 (Realtek(R) Audio)' },
      { kind: 'videoinput', deviceId: 'cam1', label: 'Integrated Camera' },
    ]);
    expect(list).toHaveLength(2);
    expect(list.some((d) => d.deviceId === 'communications')).toBe(false);
    expect(isDeviceConstraintError({ name: 'OverconstrainedError' })).toBe(true);
    expect(isDeviceConstraintError({ name: 'NotAllowedError' })).toBe(false);
  });
});

describe('全屏光标隐藏纯状态机（cursorModel）', () => {
  const run = (evs: CursorEvent[]) => {
    let s = initialCursorState(0);
    for (const e of evs) s = cursorReducer(s, e, CURSOR_IDLE_DELAY_MS);
    return s;
  };

  it('全屏播放 2 秒后隐藏；鼠标移动立即显示；暂停与退出全屏恢复显示', () => {
    const s0 = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'tick', now: 1999 },
    ]);
    expect(s0.hidden).toBe(false);
    const s1 = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'tick', now: 2000 },
    ]);
    expect(s1.hidden).toBe(true);

    const s2 = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'tick', now: 2100 },
      { type: 'pointerActivity', x: 100, y: 200, movementX: 5, movementY: 0, now: 2101 },
    ]);
    expect(s2.hidden).toBe(false);

    const s3 = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'tick', now: 2100 },
      { type: 'playing', value: false, now: 2200 },
    ]);
    expect(s3.hidden).toBe(false);

    const s4 = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'tick', now: 2100 },
      { type: 'fullscreen', value: false, now: 2300 },
      { type: 'playing', value: true, now: 2400 },
      { type: 'tick', now: 99999 },
    ]);
    expect(s4.hidden).toBe(false);
  });

  it('忽略隐藏期间的零位移合成 mousemove，防止光标被闪醒造成闪烁', () => {
    const base = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'pointerActivity', x: 300, y: 300, movementX: 10, movementY: 10, now: 50 },
      { type: 'tick', now: 2050 },
    ]);
    expect(base.hidden).toBe(true);

    let s = base;
    for (let i = 0; i < 50; i += 1) {
      s = cursorReducer(s, { type: 'pointerActivity', x: 300 + (i % 3) * 5, y: 300 - i, movementX: 0, movementY: 0, now: 2100 + i * 10 });
    }
    expect(s.hidden).toBe(true);
  });

  it('暂停态重复上报 playing=false 时若仍处于隐藏也强制恢复显示，并停止计时', () => {
    let s = initialCursorState(0);
    for (const e of [
      { type: 'fullscreen', value: true, now: 0 } as CursorEvent,
      { type: 'playing', value: true, now: 0 } as CursorEvent,
      { type: 'tick', now: 2050 } as CursorEvent,
    ]) s = cursorReducer(s, e, CURSOR_IDLE_DELAY_MS);
    expect(s.hidden).toBe(true);
    // 模拟异常竞态：外部已将 hidden 置 true 但再次派发暂停
    const forced = cursorReducer(s, { type: 'playing', value: false, now: 2100 }, CURSOR_IDLE_DELAY_MS);
    expect(forced.hidden).toBe(false);
    expect(canHideCursor(forced)).toBe(false);
  });

  it('光标刚隐藏后 200ms 内微小合成位移噪声(<3px)不闪醒光标，但真实移动立即显示', () => {
    let s = initialCursorState(0);
    for (const e of [
      { type: 'fullscreen', value: true, now: 0 } as CursorEvent,
      { type: 'playing', value: true, now: 0 } as CursorEvent,
      { type: 'pointerActivity', x: 300, y: 300, movementX: 10, movementY: 10, now: 50 } as CursorEvent,
      { type: 'tick', now: 2050 } as CursorEvent,
    ]) s = cursorReducer(s, e, CURSOR_IDLE_DELAY_MS);
    expect(s.hidden).toBe(true);
    const afterNoise = cursorReducer(
      s,
      { type: 'pointerActivity', x: 301, y: 301, movementX: 1, movementY: 1, now: 2060 },
      CURSOR_IDLE_DELAY_MS,
    );
    expect(afterNoise.hidden).toBe(true);
    const afterReal = cursorReducer(
      afterNoise,
      { type: 'pointerActivity', x: 330, y: 330, movementX: 29, movementY: 29, now: 2090 },
      CURSOR_IDLE_DELAY_MS,
    );
    expect(afterReal.hidden).toBe(false);
  });

  it('窗口失焦与模态框打开保持光标可见', () => {
    const sBlur = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'focus', value: false, now: 100 },
      { type: 'tick', now: 5000 },
    ]);
    expect(sBlur.hidden).toBe(false);

    const sModal = run([
      { type: 'fullscreen', value: true, now: 0 },
      { type: 'playing', value: true, now: 0 },
      { type: 'modal', value: true, now: 100 },
      { type: 'tick', now: 5000 },
    ]);
    expect(sModal.hidden).toBe(false);
  });
});

describe('字幕全量搜索、20px 词级高亮与原文精确切分', () => {
  it('精确切分保留连字符/撇号/标点，所有片段拼接严格等于原文', () => {
    const c: SubtitleCue = {
      id: 'cue_1',
      startSec: 10,
      endSec: 14,
      text: "So o'clock was hand-pulled, 19-year-old.",
      words: [
        w('So', 10, 10.3),
        w('o', 10.3, 10.5),
        w("'clock", 10.5, 10.9), // whisper 词带撇号也归一化匹配
        w('was', 11, 11.2),
        w('hand', 11.2, 11.4),
        w('-pulled', 11.4, 11.9),
        w('19', 12, 12.3),
        w('-year', 12.3, 12.6),
        w('-old', 12.6, 13.0),
      ],
    };
    const segs = buildWordSegments(c);
    expect(segs.map((s) => s.text).join('')).toBe(c.text);
    const highlighted = segs.filter((s) => s.wordIndex !== null).map((s) => s.text);
    expect(highlighted).toContain('hand');
    expect(highlighted.some((t) => t.includes('pulled'))).toBe(true);
  });

  it('活动词定位：词间停顿保持上一个词，暂停不变，首词前为 -1；估算时间戳判为不可靠', () => {
    const words = [w('I', 1.0, 1.1), w('go', 1.3, 1.5), w('now', 2.0, 2.4)];
    expect(findActiveWordIndex(words, 0.9)).toBe(-1);
    expect(findActiveWordIndex(words, 1.05)).toBe(0);
    // 词间停顿 1.15~1.3 保持词 0，避免闪烁
    expect(findActiveWordIndex(words, 1.2)).toBe(0);
    expect(findActiveWordIndex(words, 1.31)).toBe(1);
    // 暂停时同一 currentTime 多次计算结果稳定
    expect(findActiveWordIndex(words, 2.2)).toBe(2);
    expect(findActiveWordIndex(words, 2.2)).toBe(2);
    expect(findActiveWordIndex(words, 9.0)).toBe(2);

    const goodCue: SubtitleCue = { id: 'c1', startSec: 0.8, endSec: 2.5, text: 'I go now', words };
    expect(hasReliableWordTimestamps(goodCue)).toBe(true);
    const estCue: SubtitleCue = {
      ...goodCue,
      words: words.map((x, i) => (i === 1 ? { ...x, estimated: true } : x)),
    };
    expect(hasReliableWordTimestamps(estCue)).toBe(false);
    const noWords: SubtitleCue = { id: 'c2', startSec: 0, endSec: 2, text: 'in our region.' };
    expect(hasReliableWordTimestamps(noWords)).toBe(false);
  });

  it('全量搜索：943 条中大小写不敏感、短语匹配、返回全部匹配数与精确 mark 区间', () => {
    const cues: SubtitleCue[] = Array.from({ length: 943 }, (_, i) => ({
      id: `cue_${i}`,
      startSec: i * 2,
      endSec: i * 2 + 1.5,
      text: i === 900 ? 'Give You the Defense You Deserve.' : `plain line number ${i}`,
    }));
    const t0 = performance.now();
    const hits = searchCuesDetailed(cues, 'defense you');
    const dt = performance.now() - t0;
    expect(hits).toHaveLength(1);
    expect(hits[0].index).toBe(900);
    expect(hits[0].startSec).toBe(1800);
    expect(searchCues(cues, 'DEFENSE YOU')).toEqual([900]);
    expect(dt).toBeLessThan(50); // 943 条内存检索应远低于 50ms

    const ranges = hits[0].ranges;
    const parts = splitTextByRanges(cues[900].text, ranges);
    expect(parts.map((p) => p.text).join('')).toBe(cues[900].text);
    expect(parts.filter((p) => p.hit).map((p) => p.text.toLowerCase())).toEqual(['defense you']);
  });

  it('20px 自动换行估算：短句 1 行，长句多行且随宽度收窄行数增加', () => {
    const measure = (s: string) => s.length * 10; // 假字体：每字符 10px
    const shortLines = estimateWrappedLineCount('short cue', 300, measure);
    expect(shortLines).toBe(1);
    const longText = 'word '.repeat(40).trim();
    const wide = estimateWrappedLineCount(longText, 400, measure);
    const narrow = estimateWrappedLineCount(longText, 200, measure);
    expect(narrow).toBeGreaterThan(wide);
  });

  it('含显式换行 \\n / \\r\\n 的字幕按硬换行分段累加行数，绝不把两行短句估成 1 行', () => {
    const measure = (s: string) => s.length * 10;
    // 两段各 11 字符（110px），拼接总宽 230px < maxWidth 300px，但含 \n 必须算 2 行
    expect(estimateWrappedLineCount('Line one here\nLine two here', 300, measure)).toBe(2);
    expect(estimateWrappedLineCount('Line one here\r\nLine two here', 300, measure)).toBe(2);
    expect(estimateWrappedLineCount('a\nb\nc', 300, measure)).toBe(3);
    // 每段各自再自动折行时行数累加：8 个 50px 宽词在 200px 宽下为 2 行，加末尾 short 1 行 = 3 行
    expect(estimateWrappedLineCount('word '.repeat(8).trim() + '\nshort', 200, measure)).toBe(3);
  });
});

describe('布局持久化兼容 normalizeLayout', () => {
  it('兼容旧版 layout.json（无紧凑/折叠/轨道高度字段）并限制新字段合法范围', () => {
    const old = normalizeLayout({ leftWidth: 260, timelineHeight: 300 });
    expect(old.timelineCollapsed).toBe(false);
    expect(old.timelineCompact).toBe(false);
    expect(old.trackHeight).toBe(44);
    expect(old.timelineHeight).toBe(300);

    const clamped = normalizeLayout({ timelineHeight: 9999, trackHeight: 5, timelineCompact: true });
    expect(clamped.timelineHeight).toBeLessThanOrEqual(620);
    expect(clamped.trackHeight).toBe(30);
    expect(clamped.timelineCompact).toBe(true);
  });
});
