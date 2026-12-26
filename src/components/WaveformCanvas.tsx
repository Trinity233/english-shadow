import { useEffect, useRef, useState } from 'react';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import {
  aggregateBucketsForSpan,
  type WaveformData,
} from '../modules/separationModel';

interface WaveformCanvasProps {
  id: string;
  projectId: string;
  kind: 'mixed' | 'background' | 'voice' | 'recording';
  /** 用于重取峰值的引用键（文件路径变化时重新加载） */
  relPath: string | null;
  /** 时间轴总时长（秒） */
  timelineDuration: number;
  /** 音轨文件在时间轴上的覆盖区间（mixed 传 0 与总时长；录音传片段起点与片段起点+录音时长） */
  rangeStart: number;
  rangeEnd: number;
  /** 当前视口可见的时间范围（用于全景/聚焦缩放映射） */
  viewStart?: number;
  viewEnd?: number;
  emptyHint?: string;
}

/**
 * 真实音频波形：Canvas 绘制后端流式计算出的 min/max 峰值（非图片、非模拟数据）。
 * 未分离区间用斜纹与文字明确标示，不伪造区间外的波形。
 */
export function WaveformCanvas({
  id,
  projectId,
  kind,
  relPath,
  timelineDuration,
  rangeStart,
  rangeEnd,
  viewStart,
  viewEnd,
  emptyHint,
}: WaveformCanvasProps) {
  const themeId = useAppStore((s) => s.appearance.themeId);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [size, setSize] = useState({ w: 600, h: 48 });
  const [data, setData] = useState<WaveformData | null>(null);

  useEffect(() => {
    let cancelled = false;
    if (!relPath || !projectId) {
      setData(null);
      return;
    }
    void api
      .getWaveformPeaks(projectId, kind, 2000, relPath ?? undefined)
      .then((w) => {
        if (cancelled) return;
        setData(w);
        void api.logEvent(
          'INFO',
          `waveform 加载完成 kind=${kind} rel=${w.relPath} cached=${w.cached} buckets=${w.buckets} peakAbs=${w.peakAbs.toFixed(4)}`,
        );
      })
      .catch((err) => {
        if (cancelled) return;
        setData(null);
        void api.logEvent('WARN', `波形读取失败 kind=${kind}：${errorText(err)}`);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, kind, relPath]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const update = () => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) setSize({ w: Math.round(r.width), h: Math.round(r.height) });
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(size.w * dpr));
    canvas.height = Math.max(1, Math.round(size.h * dpr));
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const cs = getComputedStyle(canvas);
    const token = (name: string) => cs.getPropertyValue(name).trim() || 'transparent';
    const bgColor = token('--es-wave-background');
    const gridColor = token('--es-wave-grid-line');
    const subText = token('--es-color-secondary-text');
    const waveColor =
      kind === 'background'
        ? token('--es-wave-background-track')
        : kind === 'voice'
          ? token('--es-wave-original-voice')
          : kind === 'recording'
            ? token('--es-wave-recording') || token('--es-color-accent')
            : token('--es-color-accent');

    const { w, h } = size;
    ctx.fillStyle = bgColor;
    ctx.fillRect(0, 0, w, h);

    const dur = timelineDuration > 0 ? timelineDuration : 1;
    const v0 = viewStart ?? 0;
    const v1 = Math.max(v0 + 0.001, viewEnd ?? dur);
    const viewSpan = v1 - v0;
    const xOf = (t: number) => ((t - v0) / viewSpan) * w;

    const spanL = kind === 'mixed' ? 0 : rangeStart;
    const spanR = kind === 'mixed' ? dur : Math.max(rangeStart, rangeEnd);
    const xStart = Math.max(0, Math.min(w, xOf(spanL)));
    const xEnd = Math.max(0, Math.min(w, xOf(spanR)));

    // 区间外背景与斜纹（明确显示该段没有分离产物）
    ctx.fillStyle = subText;
    const drawHatch = (x0: number, x1: number) => {
      if (x1 - x0 < 2) return;
      ctx.save();
      ctx.globalAlpha = 0.18;
      ctx.strokeStyle = gridColor;
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = x0 - h; x < x1; x += 8) {
        ctx.moveTo(x, h);
        ctx.lineTo(x + h, 0);
      }
      ctx.stroke();
      ctx.restore();
    };
    if (kind !== 'mixed' && data) {
      drawHatch(0, xStart);
      drawHatch(xEnd, w);
      ctx.font = '10px sans-serif';
      ctx.fillStyle = subText;
      const hatchLabel = kind === 'recording' ? '录音覆盖外' : '未分离区间';
      if (xStart > 56) ctx.fillText(hatchLabel, 8, 13);
      if (w - xEnd > 56) ctx.fillText(hatchLabel, xEnd + 8, 13);
      // 在分离区间内部淡色高亮底色，明确已分离片段区域
      ctx.save();
      ctx.globalAlpha = 0.1;
      ctx.fillStyle = waveColor;
      ctx.fillRect(xStart, 0, Math.max(0, xEnd - xStart), h);
      ctx.restore();
    }

    // 中线
    ctx.strokeStyle = gridColor;
    ctx.beginPath();
    ctx.moveTo(0, h / 2);
    ctx.lineTo(w, h / 2);
    ctx.stroke();

    if (data && data.buckets > 0) {
      const scale = Math.min(1, Math.max(0.04, data.peakAbs * 1.12));
      const half = (h / 2 - 3) / scale;
      const fileDur = data.durationSec > 0 ? data.durationSec : spanR - spanL;
      const usableX0 = kind === 'mixed' ? 0 : xStart;
      const usableX1 = kind === 'mixed' ? w : xEnd;

      ctx.fillStyle = waveColor;
      for (let x = Math.floor(usableX0); x < Math.ceil(usableX1); x += 1) {
        const t0 = v0 + (x / w) * viewSpan;
        const t1 = v0 + ((x + 1) / w) * viewSpan;
        const local0 = kind === 'mixed' ? t0 : t0 - spanL;
        const local1 = kind === 'mixed' ? t1 : t1 - spanL;
        const seg = aggregateBucketsForSpan(data, local0, local1);
        const hi = Math.min(1.25, seg.max / scale);
        const lo = Math.max(-1.25, seg.min / scale);
        const yTop = Math.max(1, h / 2 - hi * (h / 2 - 3));
        const yBot = Math.min(h - 1, h / 2 - lo * (h / 2 - 3));
        ctx.fillRect(x, yTop, 1, Math.max(1, yBot - yTop));
      }
      // 边界刻度竖线
      if (kind !== 'mixed') {
        ctx.fillStyle = waveColor;
        ctx.fillRect(xStart, 0, 1, h);
        ctx.fillRect(Math.max(0, xEnd - 1), 0, 1, h);
      }
      void half;
      void fileDur;
    } else if (emptyHint) {
      ctx.fillStyle = subText;
      ctx.font = '11px sans-serif';
      ctx.fillText(emptyHint, 10, h / 2 + 4);
    }
  }, [data, size, timelineDuration, rangeStart, rangeEnd, viewStart, viewEnd, kind, themeId, emptyHint]);

  const aria = data
    ? `波形 ${kind} peaksReady=true peakAbs=${data.peakAbs.toFixed(4)} buckets=${data.buckets} cached=${data.cached}`
    : `波形 ${kind} peaksReady=false`;

  return (
    <div ref={wrapRef} className="es-wave-canvas-wrap">
      <canvas
        id={id}
        ref={canvasRef}
        className="es-wave-canvas"
        role="img"
        aria-label={aria}
        data-wave-kind={kind}
        data-range-start={String(rangeStart)}
        data-range-end={String(rangeEnd)}
        data-peaks-ready={data ? 'true' : 'false'}
      />
    </div>
  );
}
