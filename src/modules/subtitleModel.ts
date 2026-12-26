/**
 * 字幕数据模型与工具。
 *
 * 约束（对应任务书）：
 * - 逐词时间戳只在识别模型实际返回时存在。
 * - 估算出来的词时间必须标记 `estimated`，UI 必须能区分，不得伪装成真实时间戳。
 * - 时间单位统一为秒（浮点）。
 */

export interface SubtitleWord {
  startSec: number;
  endSec: number;
  text: string;
  probability: number;
  /** true = 该词时间由算法估算，非模型返回 */
  estimated: boolean;
}

export interface SubtitleCue {
  id: string;
  startSec: number;
  endSec: number;
  text: string;
  words?: SubtitleWord[];
  styleName?: string;
}

export interface SubtitleDoc {
  cues: SubtitleCue[];
  language?: string | null;
  engine?: string | null;
  model?: string | null;
  generatedAt?: string | null;
  edited: boolean;
}

export interface AiModelInfo {
  id: string;
  repo: string;
  approxMb: number;
  label: string;
  recommended: boolean;
  downloaded: boolean;
  loaded: boolean;
}

export interface AiRuntimeStatus {
  available: boolean;
  pythonPath: string | null;
  scriptPath: string | null;
  sidecarRunning: boolean;
  busy: boolean;
}

export interface SubtitleProgress {
  phase: 'transcribing' | 'done' | string;
  processedSec: number;
  totalSec: number;
  percent: number;
  etaSec: number | null;
  cueCount: number | null;
}

export interface ModelEvent {
  phase: 'downloading' | 'downloaded' | 'loading' | 'loaded' | 'releasing' | string;
  modelId: string;
  message: string;
}

/** 新建字幕条目的默认时长（秒）。 */
export const DEFAULT_CUE_DURATION = 2.0;

/** 生成新的 cue id。 */
export function nextCueId(cues: SubtitleCue[]): string {
  let max = 0;
  for (const cue of cues) {
    const m = /^cue_(\d+)$/.exec(cue.id);
    if (m) max = Math.max(max, Number(m[1]));
  }
  return `cue_${String(max + 1).padStart(4, '0')}`;
}

/** 校验并规范化：终点必须大于起点，时间必须有限。 */
export function normalizeCue(cue: SubtitleCue): SubtitleCue {
  const start = Number.isFinite(cue.startSec) ? Math.max(0, cue.startSec) : 0;
  let end = Number.isFinite(cue.endSec) ? cue.endSec : start + DEFAULT_CUE_DURATION;
  if (end <= start) end = start + 0.2;
  return { ...cue, startSec: start, endSec: end };
}

/** 按开始时间排序（稳定）。 */
export function sortCues(cues: SubtitleCue[]): SubtitleCue[] {
  return [...cues].sort((a, b) => a.startSec - b.startSec || a.endSec - b.endSec);
}

/** 查找当前播放位置所在的字幕索引；无则返回 -1。 */
export function findActiveCueIndex(cues: SubtitleCue[], timeSec: number): number {
  // 线性查找足够快（字幕通常几百到几千条），且避免二分在重叠区间上的边界问题
  for (let i = 0; i < cues.length; i += 1) {
    const c = cues[i];
    if (timeSec >= c.startSec && timeSec < c.endSec) return i;
  }
  return -1;
}

/** 在指定位置插入一条新字幕。 */
export function insertCueAt(
  cues: SubtitleCue[],
  index: number,
  atSec?: number,
): { cues: SubtitleCue[]; created: SubtitleCue } {
  const sorted = sortCues(cues);
  const clampedIndex = Math.min(Math.max(index, 0), sorted.length);

  let start: number;
  if (typeof atSec === 'number') {
    start = Math.max(0, atSec);
  } else if (clampedIndex < sorted.length) {
    start = sorted[clampedIndex].startSec;
  } else if (sorted.length > 0) {
    start = sorted[sorted.length - 1].endSec + 0.2;
  } else {
    start = 0;
  }

  let end = start + DEFAULT_CUE_DURATION;
  if (clampedIndex < sorted.length) {
    const next = sorted[clampedIndex];
    // 不与下一条重叠
    end = Math.min(end, Math.max(start + 0.2, next.startSec));
  }

  const created: SubtitleCue = {
    id: nextCueId(sorted),
    startSec: start,
    endSec: end,
    text: '',
  };
  const next = [...sorted];
  next.splice(clampedIndex, 0, created);
  return { cues: next, created };
}

/** 更新单条字幕；返回新数组（不可变更新，便于撤销历史）。 */
export function updateCue(
  cues: SubtitleCue[],
  cueId: string,
  patch: Partial<Omit<SubtitleCue, 'id'>>,
): SubtitleCue[] {
  return cues.map((c) => (c.id === cueId ? normalizeCue({ ...c, ...patch }) : c));
}

/** 删除单条字幕。 */
export function removeCue(cues: SubtitleCue[], cueId: string): SubtitleCue[] {
  return cues.filter((c) => c.id !== cueId);
}

/** 关键词搜索：返回匹配的字幕索引（全量内存数据，大小写不敏感，支持短语）。 */
export function searchCues(cues: SubtitleCue[], query: string): number[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const out: number[] = [];
  cues.forEach((c, i) => {
    if (c.text.toLowerCase().includes(q)) out.push(i);
  });
  return out;
}

/** 计算单条字幕内关键词（忽略大小写）出现的全部字符区间 [start, end)，用于 <mark> 精确高亮。 */
export function findQueryRangesInText(text: string, query: string): Array<[number, number]> {
  const q = query.trim().toLowerCase();
  if (!q || !text) return [];
  const lower = text.toLowerCase();
  const ranges: Array<[number, number]> = [];
  let from = 0;
  while (from <= lower.length - q.length) {
    const idx = lower.indexOf(q, from);
    if (idx < 0) break;
    ranges.push([idx, idx + q.length]);
    from = idx + q.length;
  }
  return ranges;
}

export interface CueSearchMatch {
  index: number;
  cueId: string;
  startSec: number;
  ranges: Array<[number, number]>;
}

/** 全量字幕搜索详情（基于内存 cues 数组，与虚拟滚动/DOM 渲染范围无关）。 */
export function searchCuesDetailed(cues: SubtitleCue[], query: string): CueSearchMatch[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const out: CueSearchMatch[] = [];
  for (let i = 0; i < cues.length; i += 1) {
    const c = cues[i];
    if (!c.text.toLowerCase().includes(q)) continue;
    out.push({
      index: i,
      cueId: c.id,
      startSec: c.startSec,
      ranges: findQueryRangesInText(c.text, q),
    });
  }
  return out;
}

/** 把文本按查询区间切分为普通片段与命中片段（拼接结果严格等于原文）。 */
export function splitTextByRanges(
  text: string,
  ranges: Array<[number, number]>,
): Array<{ text: string; hit: boolean }> {
  if (ranges.length === 0) return text ? [{ text, hit: false }] : [];
  const out: Array<{ text: string; hit: boolean }> = [];
  let cursor = 0;
  for (const [s, e] of ranges) {
    const cs = Math.max(cursor, Math.min(text.length, s));
    const ce = Math.max(cs, Math.min(text.length, e));
    if (cs > cursor) out.push({ text: text.slice(cursor, cs), hit: false });
    if (ce > cs) out.push({ text: text.slice(cs, ce), hit: true });
    cursor = ce;
  }
  if (cursor < text.length) out.push({ text: text.slice(cursor), hit: false });
  return out;
}

/** 估算自动换行后的行数（注入 measure 函数，先按硬换行分段再贪心按词折行；纯函数可单测）。 */
export function estimateWrappedLineCount(
  text: string,
  maxWidthPx: number,
  measure: (s: string) => number,
): number {
  if (!text || maxWidthPx <= 0) return 1;
  // \r\n / \r / \n 均为强制换行段：此前把 \n 吞进 \S+\s* token 尾部会导致两行短字幕被估成 1 行而溢出
  const paragraphs = text.split(/\r\n|\r|\n/);
  let totalLines = 0;
  for (const para of paragraphs) {
    if (!para) {
      totalLines += 1;
      continue;
    }
    const tokens = para.match(/\S+\s*|\s+/g) ?? [para];
    let lines = 1;
    let cur = 0;
    for (const tok of tokens) {
      const w = measure(tok);
      if (w <= maxWidthPx) {
        if (cur + w > maxWidthPx && cur > 0) {
          lines += 1;
          cur = tok.trim().length > 0 ? measure(tok.trimStart()) : 0;
        } else {
          cur += w;
        }
      } else {
        // 超长单词按字符切行，保证不横向溢出
        let partW = 0;
        if (cur > 0) {
          lines += 1;
        }
        for (const ch of tok) {
          if (ch === '\n' || ch === '\r') continue;
          const cw = measure(ch);
          if (partW + cw > maxWidthPx && partW > 0) {
            lines += 1;
            partW = cw;
          } else {
            partW += cw;
          }
        }
        cur = partW;
      }
    }
    totalLines += lines;
  }
  return Math.max(1, totalLines);
}

/** 字幕统计，用于界面展示与如实说明。 */
export function subtitleStats(doc: SubtitleDoc | null): {
  cueCount: number;
  hasWords: boolean;
  directWordCount: number;
  estimatedWordCount: number;
} {
  if (!doc) {
    return { cueCount: 0, hasWords: false, directWordCount: 0, estimatedWordCount: 0 };
  }
  let direct = 0;
  let estimated = 0;
  for (const cue of doc.cues) {
    for (const w of cue.words ?? []) {
      if (w.estimated) estimated += 1;
      else direct += 1;
    }
  }
  return {
    cueCount: doc.cues.length,
    hasWords: direct + estimated > 0,
    directWordCount: direct,
    estimatedWordCount: estimated,
  };
}

/**
 * 词级对齐：把字幕文本按词切分，并与模型返回的词时间戳对齐。
 *
 * 借鉴 Shadowing English 的思路（自主重新实现）：
 * - 字幕文本是权威来源，ASR 只提供时间；
 * - 用最长公共子序列（LCS）匹配真实词时间戳；
 * - 未匹配到的词按字符长度加权分配时间，并**标记为估算**。
 *
 * 只有在模型确实返回了逐词时间戳时才应调用本函数。
 */
export interface AlignedWord {
  text: string;
  startSec: number;
  endSec: number;
  estimated: boolean;
  probability: number;
}

interface Token {
  raw: string;
  norm: string;
}

function tokenize(text: string): Token[] {
  const matches = text.match(/[A-Za-z0-9]+(?:[’'-][A-Za-z0-9]+)?/g) ?? [];
  return matches.map((raw) => ({
    raw,
    norm: raw.replace(/[^A-Za-z0-9]/g, '').toLowerCase(),
  }));
}

/** 最长公共子序列，返回匹配到的 (目标词索引, 候选词索引) 对。 */
function lcsMatches(target: Token[], candidates: SubtitleWord[]): Array<[number, number]> {
  const n = target.length;
  const m = candidates.length;
  const table: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));

  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      const same = target[i].norm === normOf(candidates[j].text);
      table[i][j] = same ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }

  const result: Array<[number, number]> = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (target[i].norm === normOf(candidates[j].text)) {
      result.push([i, j]);
      i += 1;
      j += 1;
    } else if (table[i + 1][j] >= table[i][j + 1]) {
      i += 1;
    } else {
      j += 1;
    }
  }
  return result;
}

function normOf(text: string): string {
  return text.replace(/[^A-Za-z0-9]/g, '').toLowerCase();
}

/**
 * 为一条字幕生成词级时间戳。
 *
 * @param text 字幕文本（权威）
 * @param asrWords 模型返回的词时间戳（可能来自相邻片段）
 * @param startSec 字幕起点
 * @param endSec 字幕终点
 */
export function alignWords(
  text: string,
  asrWords: SubtitleWord[],
  startSec: number,
  endSec: number,
): AlignedWord[] {
  const tokens = tokenize(text);
  if (tokens.length === 0) return [];

  // 只考虑与本句时间窗口重叠的候选词（前后各放宽 800ms）
  const windowStart = startSec - 0.8;
  const windowEnd = endSec + 0.8;
  const candidates = asrWords.filter(
    (w) => w.endSec > windowStart && w.startSec < windowEnd,
  );

  const matches = lcsMatches(tokens, candidates);
  const direct = new Map<number, SubtitleWord>();
  for (const [ti, ci] of matches) direct.set(ti, candidates[ci]);

  const result: AlignedWord[] = [];
  let cursor = startSec;

  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    const w = direct.get(i);

    if (w && (result.length === 0 || w.startSec >= result[result.length - 1].endSec)) {
      const s = Math.min(Math.max(w.startSec, cursor), endSec - 0.05);
      const e = Math.min(Math.max(w.endSec, s + 0.02), endSec);
      result.push({
        text: token.raw,
        startSec: s,
        endSec: e,
        estimated: false,
        probability: w.probability,
      });
      cursor = e;
      continue;
    }

    // 估算：按剩余时间与字符长度加权分配
    const remaining = tokens.length - i;
    const tailWeight = tokens
      .slice(i)
      .reduce((sum, t) => sum + Math.max(1, t.raw.length), 0);
    const available = Math.max(0.02 * remaining, endSec - cursor);
    const share = Math.max(
      0.02,
      Math.min(available - 0.02 * (remaining - 1), (available * Math.max(1, token.raw.length)) / tailWeight),
    );
    const s = cursor;
    const e = Math.min(endSec, s + share);
    result.push({
      text: token.raw,
      startSec: s,
      endSec: Math.max(s + 0.01, e),
      estimated: true,
      probability: 0,
    });
    cursor = Math.max(s + 0.01, e);
  }

  return result;
}

/**
 * 为整份字幕补齐词级时间戳。
 * 只有当模型确实返回了词时间戳时才调用；否则不生成，避免伪造。
 */
export function alignDocument(doc: SubtitleDoc): SubtitleDoc {
  const allWords: SubtitleWord[] = [];
  for (const cue of doc.cues) {
    for (const w of cue.words ?? []) allWords.push(w);
  }
  if (allWords.length === 0) return doc;

  const cues = doc.cues.map((cue) => {
    const words = alignWords(cue.text, allWords, cue.startSec, cue.endSec);
    return { ...cue, words: words.length > 0 ? words : cue.words };
  });
  return { ...doc, cues };
}

// ---------------------------------------------------------------------------
// 词级高亮（基于模型返回的真实词时间戳；不伪造逐词，不平均分时间）
// ---------------------------------------------------------------------------

export interface WordSegment {
  text: string;
  /** 对应 cue.words 的下标；null 表示空格/标点等普通字面片段 */
  wordIndex: number | null;
}

function alnumOnlyLower(s: string): string {
  return s.replace(/[^A-Za-z0-9]/g, '').toLowerCase();
}

/**
 * 把 cue.text 精确切分为「单词片段 + 字面片段」，保证所有片段拼接 === 原文。
 * 背景：Whisper 返回的 words 会把连字符/撇号拆开（hand-pulled -> hand, -pulled；o'clock -> o, 'clock），
 * 直接拼接 words 会插入空格或丢失标点。本函数把每个词映射回原文的真实字符区间 [charStart, charEnd)，
 * 词与词之间的原始字符（空格、连字符、标点）原样保留为字面片段。
 */
export function buildWordSegments(cue: Pick<SubtitleCue, 'text' | 'words'>): WordSegment[] {
  const text = cue.text ?? '';
  const words = cue.words ?? [];
  if (!text) return [];
  if (words.length === 0) return [{ text, wordIndex: null }];

  // 原文中所有字母数字字符的下标与归一化字符映射
  const charIdxOfAlnum: number[] = [];
  const normChars: string[] = [];
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (/[A-Za-z0-9]/.test(ch)) {
      charIdxOfAlnum.push(i);
      normChars.push(ch.toLowerCase());
    }
  }

  interface Span {
    start: number;
    end: number;
    wordIndex: number;
  }
  const spans: Span[] = [];
  let alnumCursor = 0;

  for (let k = 0; k < words.length; k += 1) {
    const target = alnumOnlyLower(words[k].text ?? '');
    if (!target) continue;
    let foundPos = -1;
    const maxScan = Math.min(normChars.length, alnumCursor + 48);
    for (let p = alnumCursor; p < maxScan; p += 1) {
      if (p + target.length > normChars.length) break;
      let ok = true;
      for (let j = 0; j < target.length; j += 1) {
        if (normChars[p + j] !== target[j]) {
          ok = false;
          break;
        }
      }
      if (ok) {
        foundPos = p;
        break;
      }
    }
    if (foundPos < 0) continue;
    const charStart = charIdxOfAlnum[foundPos];
    const charEnd = charIdxOfAlnum[foundPos + target.length - 1] + 1;
    if (charEnd > charStart) {
      spans.push({ start: charStart, end: charEnd, wordIndex: k });
      alnumCursor = foundPos + target.length;
    }
  }

  const segments: WordSegment[] = [];
  let cursor = 0;
  for (const s of spans) {
    if (s.start < cursor) continue;
    if (s.start > cursor) {
      segments.push({ text: text.slice(cursor, s.start), wordIndex: null });
    }
    segments.push({ text: text.slice(s.start, s.end), wordIndex: s.wordIndex });
    cursor = s.end;
  }
  if (cursor < text.length) {
    segments.push({ text: text.slice(cursor), wordIndex: null });
  }
  if (segments.length === 0) segments.push({ text, wordIndex: null });
  return segments;
}

/**
 * 判断该条字幕是否有「可靠的词级时间戳」：
 * 必须全部来自模型真实返回（无 estimated 估算标记）、时间有限且起点单调不减。
 */
export function hasReliableWordTimestamps(cue: SubtitleCue): boolean {
  const ws = cue.words;
  if (!ws || ws.length === 0) return false;
  let prevStart = -1;
  for (const w of ws) {
    if (w.estimated) return false;
    if (!Number.isFinite(w.startSec) || !Number.isFinite(w.endSec)) return false;
    if (w.endSec < w.startSec) return false;
    if (w.startSec < prevStart - 0.005) return false;
    prevStart = w.startSec;
  }
  return true;
}

/**
 * 计算当前播放位置对应的当前播放单词下标（words 需通过 hasReliableWordTimestamps 校验）。
 * - 二分查找最后一个 startSec <= t + 0.02s 的词；
 * - 在词间停顿间隙保持上一个已开始的词高亮，避免 karaoke 闪烁；
 * - 视频暂停时 timeSec 不变 -> 返回值不变，自然保持高亮；
 * - 第一个词尚未开口（t 小于首词起点）返回 -1（不提前乱亮也不整句加粗）。
 */
export function findActiveWordIndex(words: SubtitleWord[], timeSec: number): number {
  const n = words.length;
  if (n === 0) return -1;
  const t = timeSec + 0.02;
  if (t < words[0].startSec) return -1;
  let lo = 0;
  let hi = n - 1;
  let ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (words[mid].startSec <= t) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

/**
 * 为没有 ASR 真实逐词时间戳的外部字幕按句内字符长度比例推导估算词时间。
 * 所有词明确标记 estimated=true（绝不伪装成模型真实词时间戳），仅供句内单词高亮显示使用。
 */
export function buildEstimatedWordsForCue(text: string, startSec: number, endSec: number): SubtitleWord[] {
  if (!text || !Number.isFinite(startSec) || !Number.isFinite(endSec) || endSec <= startSec) return [];
  const matches = text.match(/[A-Za-z0-9]+(?:[’'-][A-Za-z0-9]+)*/g) ?? [];
  if (matches.length === 0) return [];
  const weights = matches.map((w) => Math.max(1, w.length) + 0.8);
  const totalWeight = weights.reduce((a, b) => a + b, 0);
  const span = endSec - startSec;
  const out: SubtitleWord[] = [];
  let cursor = startSec;
  for (let i = 0; i < matches.length; i += 1) {
    const dur = (weights[i] / totalWeight) * span;
    const end = i === matches.length - 1 ? endSec : Math.min(endSec, cursor + dur);
    out.push({
      startSec: Math.round(cursor * 1000) / 1000,
      endSec: Math.round(Math.max(cursor, end) * 1000) / 1000,
      text: matches[i],
      probability: 0,
      estimated: true,
    });
    cursor = end;
  }
  return out;
}
