import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Crosshair,
  Download,
  Eye,
  Film,
  Info,
  Lock,
  LogOut,
  Maximize,
  Mic,
  MoreHorizontal,
  Play,
  PlayCircle,
  RotateCcw,
  Scissors,
  SlidersHorizontal,
  User,
  Volume2,
  ListVideo,
  Waves,
  ChevronUp,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api } from '../api';
import { useAppStore, DEFAULT_LAYOUT } from '../store';
import { seekTo } from '../modules/playerController';
import { clamp, formatTimecode } from '../utils/format';
import type { Clip, Recording, Track, TrackKind } from '../types';
import { hasPlayableSeparation } from '../modules/separationModel';
import {
  buildClipSessionFromClip,
  computePlayMixPlan,
  formatMinuteTimecode,
  hasActiveTrack,
  zoomViewport,
} from '../modules/playModeModel';
import { useClipStore } from '../modules/clipStore';
import { useRecordingStore } from '../modules/recordingStore';
import { useTimelineUiStore } from '../modules/timelineUiStore';
import { SeparationPanel } from './SeparationPanel';
import { WaveformCanvas } from './WaveformCanvas';
import { TimelineContextMenu, type ContextMenuState, type TlMenuItem } from './TimelineContextMenu';
import {
  AdjustRangePopover,
  ClipBoundsDialog,
  InfoDialog,
  RenameTrackDialog,
} from './TimelineDialogs';

interface LaneItem {
  key: string;
  label: string;
  kind: TrackKind | 'video';
  track?: Track;
  rec?: Recording;
  ownerClip?: Clip;
  ordinalRec?: number;
  hint?: string;
  refRelPath?: string | null;
  waveKind?: 'mixed' | 'background' | 'voice' | 'recording';
  waveRangeStart?: number;
  waveRangeEnd?: number;
}

function niceStep(span: number): number {
  const steps = [0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900];
  for (const step of steps) {
    if (span / step <= 12) return step;
  }
  return 1800;
}

/**
 * 中间工作区下方：专业工作站式紧凑多轨时间轴。
 * 顶部单行图标工具栏 + 中间共用时间刻度/播放头的多轨波形 + 左侧紧凑轨道控制区 +
 * 按对象动态区分的右键上下文菜单 + 弹出式分离/增益/范围参数面板 + 紧凑/折叠/高度调整。
 */
export function Timeline() {
  const project = useAppStore((s) => s.project);
  const layout = useAppStore((s) => s.layout);
  const updateLayout = useAppStore((s) => s.updateLayout);
  const audioSources = useAppStore((s) => s.audioSources);
  const currentTime = useAppStore((s) => s.currentTime);
  const duration = useAppStore((s) => s.duration);
  const selectedTrackId = useAppStore((s) => s.selectedTrackId);
  const selectedClipId = useAppStore((s) => s.selectedClipId);
  const playMode = useAppStore((s) => s.playMode);
  const activeClipId = useAppStore((s) => s.activeClipId);
  const voiceSource = useAppStore((s) => s.voiceSource);

  const selectTrack = useAppStore((s) => s.selectTrack);
  const selectClip = useAppStore((s) => s.selectClip);
  const enterClipFollow = useAppStore((s) => s.enterClipFollow);
  const exitClipMode = useAppStore((s) => s.exitClipMode);
  const auditionKind = useAppStore((s) => s.auditionKind);
  const leftTab = useAppStore((s) => s.leftTab);
  const updateTrackGainLocal = useAppStore((s) => s.updateTrackGainLocal);
  const setCurrentTime = useAppStore((s) => s.setCurrentTime);
  const persistProjectUi = useAppStore((s) => s.persistProjectUi);
  const pushToast = useAppStore((s) => s.pushToast);

  const clipStore = useClipStore();
  const recStore = useRecordingStore();
  const tui = useTimelineUiStore();

  const totalDur = duration || project?.source.video.durationSec || 0;
  const projectId = project?.projectId ?? null;

  // 时间轴缩放视口（持久记忆到 timelineUiStore，进出真全屏重挂后视口不丢）
  const [viewRange, setViewRange] = useState<{ start: number; end: number }>(() => {
    const saved = projectId ? tui.viewRangeByProject[projectId] : undefined;
    return saved ?? { start: 0, end: totalDur };
  });
  const viewRangeRef = useRef(viewRange);
  viewRangeRef.current = viewRange;
  const totalDurRef = useRef(totalDur);
  totalDurRef.current = totalDur;
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;

  const applyViewRange = useCallback((next: { start: number; end: number }) => {
    viewRangeRef.current = next;
    setViewRange(next);
    const pid = projectIdRef.current;
    if (pid) useTimelineUiStore.getState().setViewRangeForProject(pid, next);
  }, []);

  useEffect(() => {
    const saved = projectId ? useTimelineUiStore.getState().viewRangeByProject[projectId] : undefined;
    const next = saved ?? { start: 0, end: totalDur };
    viewRangeRef.current = next;
    setViewRange(next);
    // 仅切换项目时恢复该项目的视口记忆或全片全景
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  useEffect(() => {
    setViewRange((prev) => {
      if (prev.start === 0 && prev.end === 0 && totalDur > 0) {
        const next = { start: 0, end: totalDur };
        viewRangeRef.current = next;
        return next;
      }
      return prev;
    });
  }, [totalDur]);

  const viewStart = totalDur > 0 ? clamp(viewRange.start, 0, totalDur) : 0;
  const viewEnd =
    totalDur > 0
      ? clamp(Math.max(viewRange.start + 0.5, viewRange.end), 0.5, totalDur)
      : Math.max(viewRange.end, 1);
  const viewSpan = Math.max(0.001, viewEnd - viewStart);
  const isFullView = totalDur <= 0 || (viewStart <= 0.01 && viewEnd >= totalDur - 0.05);
  const zoomPct = totalDur > 0 ? Math.round((totalDur / viewSpan) * 100) : 100;

  const lastZoomLogRef = useRef(0);
  const doZoom = useCallback((wheelDeltaY: number, anchorTime?: number) => {
    const total = totalDurRef.current;
    const cur = viewRangeRef.current;
    const start = total > 0 ? clamp(cur.start, 0, total) : 0;
    const end = total > 0 ? clamp(Math.max(start + 0.5, cur.end), 0.5, total) : Math.max(cur.end, 1);
    const span = end - start;
    const anchor = anchorTime ?? start + span / 2;
    const z = zoomViewport(start, end, total, anchor, wheelDeltaY);
    applyViewRange({ start: z.viewStart, end: z.viewEnd });
    const nowMs = performance.now();
    if (nowMs - lastZoomLogRef.current > 200) {
      lastZoomLogRef.current = nowMs;
      void api.logEvent(
        'INFO',
        `timeline 缩放视口 viewStart=${z.viewStart.toFixed(2)} viewEnd=${z.viewEnd.toFixed(2)} span=${(z.viewEnd - z.viewStart).toFixed(2)}`,
      );
    }
  }, [applyViewRange]);

  const panViewportBySeconds = useCallback((deltaSec: number) => {
    const total = totalDurRef.current;
    if (total <= 0) return;
    const cur = viewRangeRef.current;
    const span = Math.max(0.5, cur.end - cur.start);
    if (span >= total - 0.01) return;
    const nextStart = clamp(cur.start + deltaSec, 0, Math.max(0, total - span));
    applyViewRange({ start: nextStart, end: nextStart + span });
  }, [applyViewRange]);

  const fitFullView = useCallback(() => {
    applyViewRange({ start: 0, end: totalDurRef.current });
    void api.logEvent('INFO', 'timeline 适应完整视频时间轴');
  }, [applyViewRange]);

  const focusSelectedClip = useCallback(() => {
    const p = useAppStore.getState().project;
    const cid = useAppStore.getState().selectedClipId;
    const c = p?.clips.find((x) => x.clipId === cid) ?? null;
    const total = totalDurRef.current;
    if (!c || total <= 0) return;
    const pad = Math.max(1.5, (c.endSec - c.startSec) * 0.2);
    const s = Math.max(0, c.startSec - pad);
    const e = Math.min(total, c.endSec + pad);
    applyViewRange({ start: s, end: Math.max(s + 2, e) });
  }, [applyViewRange]);

  const tracksAreaRef = useRef<HTMLDivElement | null>(null);
  const laneBodySampleRef = useRef<HTMLDivElement | null>(null);

  // 鼠标滚轮：Ctrl+滚轮或普通滚轮均以鼠标指针位置为中心缩放；Shift+滚轮或横向滚动平移
  useEffect(() => {
    const el = tracksAreaRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('.es-popover, .es-tl-more-menu, .es-tl-context-menu')) return;
      e.preventDefault();
      const body = laneBodySampleRef.current;
      const rect = (body ?? el).getBoundingClientRect();
      const frac = rect.width > 0 ? clamp((e.clientX - rect.left) / rect.width, 0, 1) : 0.5;
      if (e.shiftKey || (Math.abs(e.deltaX) > Math.abs(e.deltaY) && Math.abs(e.deltaX) > 0)) {
        panViewportBySeconds(((e.deltaX || e.deltaY) / Math.max(1, rect.width)) * viewSpan);
        return;
      }
      const cur = viewRangeRef.current;
      const anchor = cur.start + frac * (cur.end - cur.start);
      doZoom(e.deltaY, anchor);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [doZoom, panViewportBySeconds, viewSpan]);

  const selectedClip = useMemo(() => {
    if (!project) return null;
    return project.clips.find((c) => c.clipId === selectedClipId) ?? project.clips[0] ?? null;
  }, [project, selectedClipId]);

  const activeClip = useMemo(() => {
    if (!project || playMode !== 'clip' || !activeClipId) return null;
    return project.clips.find((c) => c.clipId === activeClipId) ?? null;
  }, [project, playMode, activeClipId]);

  const separatedReady = hasPlayableSeparation(project?.separation);
  const rangeStart = separatedReady
    ? (project?.separation.rangeStartSec ?? audioSources?.rangeStartSec ?? 0)
    : 0;
  const rangeEnd = separatedReady
    ? (project?.separation.rangeEndSec ?? audioSources?.rangeEndSec ?? 0)
    : 0;

  // 轨道构建：严格从 project.tracks 的有效（非软删除）记录派生，录音与记录一一对应、ID 稳定
  const lanes = useMemo<LaneItem[]>(() => {
    if (!project) return [];
    const result: LaneItem[] = [{ key: 'video', label: '视频', kind: 'video' }];
    const activeTracks = project.tracks.filter((t) => !t.deletedAt);
    const bgTrack = activeTracks.find((t) => t.kind === 'background');
    const voiceTrack = activeTracks.find((t) => t.kind === 'originalVoice');

    if (bgTrack) {
      const hasStem = separatedReady && Boolean(bgTrack.relPath);
      result.push({
        key: bgTrack.trackId,
        label: bgTrack.label?.trim() || '背景声',
        kind: 'background',
        track: bgTrack,
        waveKind: hasStem ? 'background' : undefined,
        waveRangeStart: hasStem ? rangeStart : 0,
        waveRangeEnd: hasStem ? rangeEnd : 0,
      });
    }
    if (voiceTrack) {
      const hasStem = separatedReady && Boolean(voiceTrack.relPath);
      result.push({
        key: voiceTrack.trackId,
        label: voiceTrack.label?.trim() || '原始人声',
        kind: 'originalVoice',
        track: voiceTrack,
        waveKind: hasStem ? 'voice' : undefined,
        waveRangeStart: hasStem ? rangeStart : 0,
        waveRangeEnd: hasStem ? rangeEnd : 0,
      });
    }

    // 显示全部片段的未删除录音轨（不只显示当前选中片段），与 project.tracks 同步无残留
    let recOrdinal = 0;
    for (const trk of activeTracks) {
      if (trk.kind !== 'recording') continue;
      const ownerClip =
        project.clips.find((c) => c.clipId === trk.clipId) ??
        project.clips.find((c) => c.recordings.some((r) => r.recordingId === trk.recordingId)) ??
        null;
      const rec = ownerClip?.recordings.find(
        (r) => r.recordingId === trk.recordingId && !r.deletedAt,
      );
      if (!ownerClip || !rec) continue;
      recOrdinal += 1;
      const recLen =
        rec.durationSec && rec.durationSec > 0
          ? rec.durationSec
          : ownerClip.endSec - ownerClip.startSec;
      result.push({
        key: trk.trackId,
        label: trk.label?.trim() || `我的录音 ${String(recOrdinal).padStart(2, '0')}`,
        kind: 'recording',
        track: trk,
        rec,
        ownerClip,
        ordinalRec: recOrdinal,
        waveKind: 'recording',
        waveRangeStart: ownerClip.startSec,
        waveRangeEnd: ownerClip.startSec + recLen,
      });
    }

    if (!separatedReady) {
      const mixedTrack = activeTracks.find((t) => t.kind === 'mixed');
      result.push({
        key: mixedTrack?.trackId ?? 'trk_mix',
        label: mixedTrack?.label?.trim() || '原始混合',
        kind: 'mixed',
        track: mixedTrack,
        refRelPath: audioSources?.mixed ?? project.source.audio?.relPath ?? null,
        waveKind: 'mixed',
        waveRangeStart: 0,
        waveRangeEnd: totalDur,
      });
    } else if (tui.showMixedRef && project.source.audio?.relPath) {
      result.push({
        key: 'ref-mixed',
        label: '混合参考',
        kind: 'mixed',
        refRelPath: audioSources?.mixed ?? project.source.audio.relPath,
        waveKind: 'mixed',
        waveRangeStart: 0,
        waveRangeEnd: totalDur,
      });
    }
    return result;
  }, [project, separatedReady, rangeStart, rangeEnd, totalDur, tui.showMixedRef, audioSources?.mixed]);

  const ticks = useMemo(() => {
    const span = Math.max(0.5, viewEnd - viewStart);
    const step = niceStep(span);
    const list: number[] = [];
    const firstTick = Math.ceil(viewStart / step) * step;
    for (let t = firstTick; t <= viewEnd + 1e-6; t += step) {
      list.push(Math.round(t * 100) / 100);
    }
    return list;
  }, [viewStart, viewEnd]);

  // 片段边界拖动调整（左/右把手）
  const [boundaryDrag, setBoundaryDrag] = useState<{ clipId: string; curStart: number; curEnd: number } | null>(null);
  const boundaryRef = useRef<{ clipId: string; edge: 'start' | 'end'; curStart: number; curEnd: number } | null>(null);
  const trackBodyRectRef = useRef<DOMRect | null>(null);

  useEffect(() => {
    if (!boundaryDrag) return;
    const onMove = (ev: PointerEvent) => {
      const d = boundaryRef.current;
      const rect = trackBodyRectRef.current;
      if (!d || !rect || rect.width <= 0 || !project) return;
      const t = clamp((ev.clientX - rect.left) / rect.width, 0, 1) * viewSpan + viewStart;
      const total = project.source.video.durationSec || totalDur;
      let curStart = d.curStart;
      let curEnd = d.curEnd;
      if (d.edge === 'start') curStart = Math.round(clamp(t, 0, curEnd - 0.5) * 100) / 100;
      else curEnd = Math.round(clamp(t, curStart + 0.5, total) * 100) / 100;
      boundaryRef.current = { ...d, curStart, curEnd };
      setBoundaryDrag({ clipId: d.clipId, curStart, curEnd });
    };
    const onUp = () => {
      const d = boundaryRef.current;
      boundaryRef.current = null;
      setBoundaryDrag(null);
      if (d) void clipStore.updateBounds(d.clipId, d.curStart, d.curEnd);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    return () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [Boolean(boundaryDrag), viewSpan, viewStart, project?.projectId]);

  // 音量持久化（防抖）
  const gainTimerRef = useRef<number | null>(null);
  const pendingGainsRef = useRef<Map<string, number>>(new Map());
  const flushGains = useCallback(() => {
    if (gainTimerRef.current !== null) {
      window.clearTimeout(gainTimerRef.current);
      gainTimerRef.current = null;
    }
    const p = useAppStore.getState().project;
    const entries = [...pendingGainsRef.current.entries()];
    pendingGainsRef.current.clear();
    if (!p || entries.length === 0) return;
    void api
      .updateTrackGains(p.projectId, entries.map(([trackId, gainDb]) => ({ trackId, gainDb })))
      .then((updated) => {
        useAppStore.getState().applyServerProjectPreservingPlayback(updated);
        void api.logEvent('INFO', `audioengine 音量持久化完成 ${entries.map(([id, g]) => `${id}=${g}dB`).join(',')}`);
      })
      .catch((err) => void api.logEvent('ERROR', `保存轨道音量失败：${String(err)}`));
  }, []);
  useEffect(() => () => {
    if (gainTimerRef.current !== null) window.clearTimeout(gainTimerRef.current);
  }, []);
  const onGainChange = (trackId: string, gainDb: number) => {
    updateTrackGainLocal(trackId, gainDb);
    pendingGainsRef.current.set(trackId, gainDb);
    if (gainTimerRef.current !== null) window.clearTimeout(gainTimerRef.current);
    gainTimerRef.current = window.setTimeout(flushGains, 300);
  };

  // 轨道拖动定位 / Alt 或中键拖动平移视口
  const [dragging, setDragging] = useState(false);
  const dragRef = useRef(false);
  const dragModeRef = useRef<'seek' | 'pan'>('seek');
  const panStartRef = useRef<{ clientX: number; viewStart: number }>({ clientX: 0, viewStart: 0 });
  const movedRef = useRef(0);
  const downXRef = useRef(0);

  const seekFromPointer = (clientX: number, currentTarget: Element) => {
    if (!totalDur) return;
    const rect = currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const frac = clamp((clientX - rect.left) / rect.width, 0, 1);
    const next = viewStart + frac * viewSpan;
    seekTo(next);
    setCurrentTime(next);
  };

  const handleTrackPointerDown = (event: React.PointerEvent<HTMLDivElement>, lane: LaneItem) => {
    trackBodyRectRef.current = event.currentTarget.getBoundingClientRect();
    dragRef.current = true;
    downXRef.current = event.clientX;
    movedRef.current = 0;
    panStartRef.current = { clientX: event.clientX, viewStart };
    if (event.button === 1 || event.altKey) {
      dragModeRef.current = 'pan';
      setDragging(true);
      event.currentTarget.setPointerCapture(event.pointerId);
      return;
    }
    dragModeRef.current = 'seek';
    setDragging(true);
    event.currentTarget.setPointerCapture(event.pointerId);
    if (!lane.track || lane.kind !== 'originalVoice') {
      // 非人声轨 pointerDown 立即定位；人声轨 click 进跟读，拖动超过阈值再定位（与原逻辑一致）
    }
    if (lane.kind !== 'originalVoice' && lane.kind !== 'recording') {
      seekFromPointer(event.clientX, event.currentTarget);
    }
  };

  const handleTrackPointerMove = (event: React.PointerEvent<HTMLDivElement>, lane: LaneItem) => {
    if (!dragRef.current) return;
    const dx = event.clientX - downXRef.current;
    movedRef.current = Math.max(movedRef.current, Math.abs(dx));
    if (dragModeRef.current === 'pan') {
      const rect = event.currentTarget.getBoundingClientRect();
      const deltaSec = rect.width > 0 ? (-dx / rect.width) * viewSpan : 0;
      const total = totalDurRef.current;
      const start = clamp(panStartRef.current.viewStart + deltaSec, 0, Math.max(0, total - viewSpan));
      applyViewRange({ start, end: Math.min(total, start + viewSpan) });
      return;
    }
    if (movedRef.current > 5) {
      seekFromPointer(event.clientX, event.currentTarget);
    }
    void lane;
  };

  const handleTrackPointerUp = () => {
    if (!dragRef.current) return;
    const wasSeek = dragModeRef.current === 'seek' && movedRef.current > 5;
    dragRef.current = false;
    setDragging(false);
    if (wasSeek || dragModeRef.current === 'pan') persistProjectUi(true);
  };

  // 当前混音计划（高亮实际发声轨）
  const currentMixPlan = useMemo(() => {
    if (!project) return null;
    const session = activeClip ? buildClipSessionFromClip(activeClip, voiceSource) : null;
    return computePlayMixPlan(
      {
        mode: playMode,
        separatedReady: separatedReady && Boolean(audioSources?.background),
        tracks: project.tracks,
        clip: session,
        sepRangeStart: rangeStart,
        sepRangeEnd: rangeEnd,
      },
      currentTime,
    );
  }, [project, activeClip, voiceSource, playMode, separatedReady, audioSources?.background, rangeStart, rangeEnd, currentTime]);

  const isLaneAudible = (lane: LaneItem): boolean => {
    if (!currentMixPlan) return false;
    if (lane.kind === 'mixed') return playMode === 'full';
    if (lane.kind === 'background') return currentMixPlan.bgActive;
    if (lane.kind === 'originalVoice') return currentMixPlan.originalVoiceActive;
    if (lane.kind === 'recording') {
      return currentMixPlan.recordingActive && currentMixPlan.activeRecordingId === lane.rec?.recordingId;
    }
    return false;
  };

  // 点人声轨：进入对应片段跟读（保持已确认交互逻辑）
  const handleVoiceLaneClick = (lane: LaneItem, event: React.MouseEvent<HTMLDivElement>) => {
    if (movedRef.current > 6) return;
    if (!project) return;
    if (lane.kind === 'recording' && lane.rec && lane.ownerClip) {
      selectClip(lane.ownerClip.clipId);
      selectTrack(lane.track?.trackId ?? '');
      enterClipFollow(lane.ownerClip.clipId, lane.rec.recordingId, true);
      return;
    }
    if (lane.kind === 'originalVoice') {
      const rect = event.currentTarget.getBoundingClientRect();
      const frac = rect.width > 0 ? clamp((event.clientX - rect.left) / rect.width, 0, 1) : 0.5;
      const clickT = viewStart + frac * viewSpan;
      const hitClip = project.clips.find((c) => clickT >= c.startSec - 0.05 && clickT <= c.endSec + 0.05);
      const target = hitClip ?? selectedClip ?? project.clips[0] ?? null;
      if (!target) {
        pushToast('info', '请先按 C 建立学习片段，再点击人声轨进入片段跟读');
        return;
      }
      selectClip(target.clipId);
      selectTrack(lane.track?.trackId ?? '');
      enterClipFollow(target.clipId, 'original', true);
    }
  };

  // ---------------- 右键上下文菜单 ----------------
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);
  const closeContextMenu = useCallback(() => setContextMenu(null), []);

  const computeClickTime = (e: React.MouseEvent): number => {
    const el = tracksAreaRef.current;
    const body = laneBodySampleRef.current ?? el;
    if (!body) return currentTime;
    const bodyRect = body.getBoundingClientRect();
    if (bodyRect.width <= 0) return currentTime;
    const frac = clamp((e.clientX - bodyRect.left) / bodyRect.width, 0, 1);
    return viewStart + frac * viewSpan;
  };

  const buildInfoForTrack = (track: Track) => {
    tui.openInfoDialog({
      title: '音轨信息',
      subtitle: track.label?.trim() || undefined,
      rows: [
        { label: '音轨 ID', value: track.trackId },
        { label: '类型', value: track.kind },
        { label: '锁定状态', value: track.locked ? '已锁定（背景轨常驻保护）' : '未锁定' },
        { label: '音量增益', value: `${(track.gainDb ?? 0).toFixed(0)} dB` },
        { label: '音频文件', value: track.relPath || '-' },
        { label: '所属片段', value: track.clipId || '全局分离轨' },
      ],
    });
  };

  const buildSeparationInfo = () => {
    const s = project?.separation;
    tui.openInfoDialog({
      title: '音源分离信息',
      subtitle: '本地 BandIt v2 ONNX 模型分离，权重 CC BY-SA 4.0',
      rows: [
        { label: '状态', value: s?.status ?? '-' },
        { label: '模型', value: s?.model || 'BandIt v2 speech' },
        { label: '执行设备', value: s?.provider === 'DmlExecutionProvider' ? 'DirectML（GPU）' : s?.provider || '-' },
        { label: '处理精度', value: `步进 ${s?.hopSec ?? '-'} s` },
        { label: '已分离区间', value: `${formatMinuteTimecode(rangeStart)} ~ ${formatMinuteTimecode(rangeEnd)}` },
        { label: '推理耗时', value: s?.elapsedSec != null ? `${s.elapsedSec.toFixed(1)} s` : '-' },
        { label: '完成时间', value: s?.completedAt || '-' },
        { label: '背景声文件', value: s?.background?.relPath ?? '-' },
        { label: '人声文件', value: s?.voice?.relPath ?? '-' },
      ],
    });
  };

  const buildRecordingInfo = (rec: Recording, track: Track, clip: Clip) => {
    tui.openInfoDialog({
      title: '个人录音信息',
      subtitle: track.label?.trim() || rec.recordingId,
      rows: [
        { label: '录音 ID', value: rec.recordingId },
        { label: '音轨 ID', value: track.trackId },
        { label: '时长', value: `${(rec.durationSec ?? 0).toFixed(3)} s` },
        { label: '采样率 / 声道', value: `${rec.sampleRate ?? 48000} Hz / ${rec.channels ?? 1} 声道` },
        { label: '延迟校准', value: `${rec.delayMs ?? 0} ms` },
        { label: '所属学习片段', value: `${formatMinuteTimecode(clip.startSec)} ~ ${formatMinuteTimecode(clip.endSec)}` },
        { label: '创建时间', value: rec.createdAt },
        { label: '文件路径', value: rec.relPath },
      ],
    });
  };

  const openLaneMenu = (e: React.MouseEvent, lane: LaneItem) => {
    e.preventDefault();
    e.stopPropagation();
    tui.closeAllPopovers();
    const clickTime = computeClickTime(e);
    if (lane.track) selectTrack(lane.track.trackId);

    if (lane.kind === 'background' && lane.track) {
      const t = lane.track;
      setContextMenu({
        kind: 'background',
        x: e.clientX,
        y: e.clientY,
        clickTime,
        targetId: t.trackId,
      });
      return;
    }
    if (lane.kind === 'originalVoice' && lane.track) {
      const t = lane.track;
      setContextMenu({
        kind: 'originalVoice',
        x: e.clientX,
        y: e.clientY,
        clickTime,
        targetId: t.trackId,
      });
      return;
    }
    if (lane.kind === 'recording' && lane.track && lane.rec && lane.ownerClip) {
      const t = lane.track;
      setContextMenu({
        kind: 'recording',
        x: e.clientX,
        y: e.clientY,
        clickTime,
        targetId: t.trackId,
      });
      return;
    }
    openTimelineOrClipMenu(e, clickTime);
  };

  const openTimelineOrClipMenu = (e: React.MouseEvent, clickTime: number) => {
    if (!project) return;
    e.preventDefault();
    e.stopPropagation();
    tui.closeAllPopovers();
    const hitClip = project.clips.find((c) => clickTime >= c.startSec && clickTime <= c.endSec) ?? null;
    if (hitClip) {
      selectClip(hitClip.clipId);
      setContextMenu({
        kind: 'clip',
        x: e.clientX,
        y: e.clientY,
        clickTime,
        targetId: hitClip.clipId,
      });
    } else {
      setContextMenu({
        kind: 'blank',
        x: e.clientX,
        y: e.clientY,
        clickTime,
        targetId: '',
      });
    }
  };

  const menuItems = useMemo<TlMenuItem[]>(() => {
    if (!contextMenu || !project) return [];
    const cm = contextMenu;
    const laneTrack = project.tracks.find((t) => t.trackId === cm.targetId);
    const sepIconProps = undefined;
    void sepIconProps;

    if (cm.kind === 'background' && laneTrack) {
      const waveHidden = tui.hiddenWaveKeys.includes(laneTrack.trackId);
      return [
        {
          id: 'es-ctx-adjust-volume',
          label: '调整音量',
          icon: Volume2,
          onSelect: () => tui.setGainPopoverTrackId(laneTrack.trackId),
        },
        {
          id: 'es-ctx-toggle-wave',
          label: waveHidden ? '显示波形' : '隐藏波形',
          icon: Eye,
          checked: !waveHidden,
          onSelect: () => tui.toggleWaveHidden(laneTrack.trackId),
        },
        {
          id: 'es-ctx-track-info',
          label: '查看音轨信息',
          icon: Info,
          onSelect: () => buildInfoForTrack(laneTrack),
        },
        {
          id: 'es-ctx-lock-state',
          label: '已锁定（防误删保护）',
          icon: Lock,
          checked: true,
          disabled: true,
        },
      ];
    }

    if (cm.kind === 'originalVoice' && laneTrack) {
      const targetClip =
        project.clips.find((c) => cm.clickTime >= c.startSec - 0.05 && cm.clickTime <= c.endSec + 0.05) ??
        selectedClip ??
        project.clips[0] ??
        null;
      return [
        {
          id: 'es-ctx-play-voice',
          label: '播放原声',
          icon: Play,
          onSelect: () => {
            // 「播放原声」单独播放原始人声 stem（不叠背景）；「进入对应学习片段」进入背景+人声跟读
            useAppStore.getState().enterStemAudition('voice');
          },
        },
        {
          id: 'es-ctx-enter-clip',
          label: '进入对应学习片段',
          icon: PlayCircle,
          disabled: !targetClip,
          onSelect: () => {
            if (targetClip) enterClipFollow(targetClip.clipId, 'original', true);
          },
        },
        {
          id: 'es-ctx-voice-volume',
          label: '调整音量',
          icon: Volume2,
          onSelect: () => tui.setGainPopoverTrackId(laneTrack.trackId),
        },
        { type: 'separator', label: '' },
        {
          id: 'es-ctx-delete-voice-group',
          label: '删除当前片段对应的人声素材组',
          icon: Scissors,
          danger: true,
          disabled: !targetClip,
          onSelect: () => {
            if (targetClip) void clipStore.deleteVoiceGroupSelected(targetClip.clipId);
          },
        },
        {
          id: 'es-ctx-sep-info',
          label: '查看音源分离信息',
          icon: Waves,
          onSelect: buildSeparationInfo,
        },
      ];
    }

    if (cm.kind === 'recording' && laneTrack && laneTrack.recordingId) {
      const ownerClip =
        project.clips.find((c) => c.clipId === laneTrack.clipId) ??
        selectedClip ??
        null;
      const rec = ownerClip?.recordings.find((r) => r.recordingId === laneTrack.recordingId);
      return [
        {
          id: 'es-ctx-play-rec',
          label: '播放录音',
          icon: Play,
          disabled: !ownerClip || !rec,
          onSelect: () => {
            if (ownerClip && rec) enterClipFollow(ownerClip.clipId, rec.recordingId, true);
          },
        },
        {
          id: 'es-ctx-rename-rec',
          label: '重命名',
          icon: SlidersHorizontal,
          onSelect: () => tui.setRenameTrackTargetId(laneTrack.trackId),
        },
        { type: 'separator', label: '' },
        {
          id: 'es-ctx-delete-rec',
          label: '删除当前录音版本',
          icon: Scissors,
          danger: true,
          disabled: !ownerClip || !rec,
          onSelect: () => {
            if (ownerClip && rec) void clipStore.deleteRecordingById(ownerClip.clipId, rec.recordingId);
          },
        },
        {
          id: 'es-ctx-export-rec',
          label: '导出单独录音',
          icon: Download,
          disabled: !rec,
          onSelect: () => {
            if (!rec) return;
            void api
              .exportClipRecording(project.projectId, rec.recordingId)
              .then((dest) => {
                if (dest) {
                  pushToast('info', `已导出录音到：${dest}`);
                  void api.logEvent('INFO', `recording 导出菜单完成 path=${dest}`);
                } else {
                  void api.logEvent('INFO', `recording 导出取消（用户关闭保存对话框）`);
                }
              })
              .catch((err) => pushToast('error', `导出录音失败：${String(err)}`));
          },
        },
        {
          id: 'es-ctx-rec-info',
          label: '查看录音信息',
          icon: Info,
          disabled: !ownerClip || !rec,
          onSelect: () => {
            if (ownerClip && rec) buildRecordingInfo(rec, laneTrack, ownerClip);
          },
        },
      ];
    }

    if (cm.kind === 'clip') {
      const c = project.clips.find((x) => x.clipId === cm.targetId);
      if (!c) return [];
      return [
        {
          id: 'es-ctx-clip-enter',
          label: '进入片段',
          icon: PlayCircle,
          onSelect: () => enterClipFollow(c.clipId, undefined, true),
        },
        {
          id: 'es-ctx-clip-exit',
          label: '退出片段',
          icon: LogOut,
          disabled: playMode !== 'clip',
          onSelect: () => exitClipMode(),
        },
        {
          id: 'es-ctx-clip-edit-bounds',
          label: '修改起止时间',
          icon: SlidersHorizontal,
          onSelect: () => tui.setClipEditTargetId(c.clipId),
        },
        {
          id: 'es-ctx-clip-save',
          label: '保存学习片段',
          icon: RotateCcw,
          onSelect: () => void clipStore.saveClip(c.clipId),
        },
        { type: 'separator', label: '' },
        {
          id: 'es-ctx-clip-delete',
          label: '删除学习片段',
          icon: Scissors,
          danger: true,
          onSelect: () => void clipStore.deleteClipById(c.clipId),
        },
      ];
    }

    // 空白区域菜单
    const items: TlMenuItem[] = [
      {
        id: 'es-ctx-blank-new-clip',
        label: '新建学习片段',
        icon: Scissors,
        shortcut: 'C',
        onSelect: () => {
          const total = totalDurRef.current;
          const span = Math.min(12, total);
          let s = clamp(cm.clickTime, 0, Math.max(0, total - span));
          let e = Math.min(total, s + span);
          if (e - s < 0.5) {
            s = Math.max(0, e - 1);
            if (e - s < 0.5) e = Math.min(total, s + 1);
          }
          void clipStore.createClipAt(s, e);
        },
      },
      {
        id: 'es-ctx-blank-jump',
        label: '跳转至当前位置',
        icon: Crosshair,
        shortcut: formatMinuteTimecode(cm.clickTime),
        onSelect: () => {
          seekTo(cm.clickTime);
          setCurrentTime(cm.clickTime);
        },
      },
      {
        id: 'es-ctx-blank-range',
        label: '调整显示范围',
        icon: Maximize,
        onSelect: () => tui.setAdjustRangeOpen(true),
      },
      {
        id: 'es-ctx-blank-fit',
        label: '适应完整时间轴',
        icon: Maximize,
        onSelect: fitFullView,
      },
    ];
    if (!hasActiveTrack(project.tracks, 'originalVoice') && separatedReady) {
      items.push({ type: 'separator', label: '' });
      items.push({
        id: 'es-ctx-blank-restore-voice',
        label: '恢复原始人声音轨',
        icon: Waves,
        onSelect: () => void clipStore.restoreVoiceTrack(),
      });
    }
    return items;
  }, [contextMenu, project, tui.hiddenWaveKeys, selectedClip, playMode]); // eslint-disable-line react-hooks/exhaustive-deps

  // 增益弹出面板（由右键「调整音量」或轨道左侧音量图标打开，固定定位不被轨道滚动裁剪）
  const gainTrack = project?.tracks.find((t) => t.trackId === tui.gainPopoverTrackId && !t.deletedAt) ?? null;
  const [gainPopPos, setGainPopPos] = useState<{ x: number; y: number }>({ x: 120, y: 200 });
  const [moreMenuPos, setMoreMenuPos] = useState<{ x: number; y: number }>({ x: 8, y: 40 });
  useEffect(() => {
    if (!tui.moreMenuOpen) return;
    const btn = document.getElementById('es-btn-tl-more');
    if (btn) {
      const r = btn.getBoundingClientRect();
      setMoreMenuPos({ x: clamp(r.right - 224, 8, window.innerWidth - 232), y: clamp(r.bottom + 4, 4, window.innerHeight - 340) });
    }
  }, [tui.moreMenuOpen]);
  const gainPopRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!tui.gainPopoverTrackId) return;
    const btn = document.getElementById(`es-btn-vol-${tui.gainPopoverTrackId}`);
    if (btn) {
      const r = btn.getBoundingClientRect();
      setGainPopPos({ x: clamp(r.left, 8, window.innerWidth - 290), y: clamp(r.bottom + 6, 8, window.innerHeight - 140) });
    }
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t) return;
      if (gainPopRef.current?.contains(t) || t.closest('[data-gain-btn="1"]')) return;
      flushGains();
      tui.setGainPopoverTrackId(null);
    };
    window.addEventListener('pointerdown', onDown, true);
    return () => window.removeEventListener('pointerdown', onDown, true);
  }, [tui.gainPopoverTrackId, flushGains]); // eslint-disable-line react-hooks/exhaustive-deps

  const playheadRatio = clamp((currentTime - viewStart) / viewSpan, 0, 1);
  const playheadVisible = currentTime >= viewStart - 0.05 && currentTime <= viewEnd + 0.05;
  const compact = Boolean(layout.timelineCompact);
  const collapsed = Boolean(layout.timelineCollapsed);
  const trackHeight = compact ? Math.min(layout.trackHeight ?? 44, 32) : (layout.trackHeight ?? 44);

  const handleGlobalMenuCloseForEsc = useCallback(() => closeContextMenu(), [closeContextMenu]);
  void handleGlobalMenuCloseForEsc;

  // 更多菜单外部点击关闭（忽略工具栏更多按钮）
  useEffect(() => {
    if (!tui.moreMenuOpen) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t) return;
      if (t.closest('#es-tl-more-menu') || t.closest('[data-es-popover-toggle="more"]')) return;
      tui.setMoreMenuOpen(false);
    };
    window.addEventListener('pointerdown', onDown, true);
    return () => window.removeEventListener('pointerdown', onDown, true);
  }, [tui.moreMenuOpen]); // eslint-disable-line react-hooks/exhaustive-deps

  // Escape 关闭非模态弹出层
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (contextMenu) setContextMenu(null);
        if (tui.gainPopoverTrackId) {
          flushGains();
          tui.setGainPopoverTrackId(null);
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [contextMenu, tui.gainPopoverTrackId, flushGains]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!project) {
    return (
      <section className="es-timeline" aria-label="多轨时间轴">
        <div className="es-timeline-empty">导入视频后显示轨道结构</div>
      </section>
    );
  }

  const renderModeBadgeAndExit = () => (
    <div className="es-tl-head-right">
      <span
        id="es-play-mode-badge"
        role="note"
        className={`es-mode-badge ${playMode === 'clip' ? 'is-clip' : 'is-full'}`}
        title={
          auditionKind
            ? `分离结果试听：${auditionKind === 'background' ? '仅背景声（无人声）' : '仅原始人声（无背景）'}，到分离区间终点自动暂停`
            : playMode === 'clip' && activeClip
              ? `片段跟读模式：背景声 + 当前人声，到 ${formatMinuteTimecode(activeClip.endSec)} 自动暂停（空格手动暂停）；点「退出片段」恢复全视频`
              : '全视频播放模式：原始混合音频，完整时间轴自由定位与播放'
        }
        aria-label={auditionKind ? '分离结果试听模式' : playMode === 'clip' ? '片段跟读模式' : '全视频播放模式'}
        data-mode={playMode}
        data-audition={auditionKind ?? ''}
      >
        {auditionKind
          ? auditionKind === 'background'
            ? '仅背景声试听'
            : '仅人声试听'
          : playMode === 'clip'
            ? '片段跟读模式'
            : '全视频播放模式'}
      </span>
      {playMode === 'clip' ? (
        <button
          type="button"
          id="es-btn-exit-clip"
          className="es-button es-button-sm es-btn-exit-clip"
          onClick={() => exitClipMode()}
          title="立即退出当前片段/试听回到全视频播放模式，保留当前播放位置并恢复原始混合音频（Esc）"
        >
          <LogOut size={12} /> {auditionKind ? '退出试听' : '退出片段'}
        </button>
      ) : (
        selectedClip && (
          <button
            type="button"
            id="es-btn-enter-clip-follow"
            className="es-tl-icon-btn"
            onClick={() => enterClipFollow(selectedClip.clipId)}
            title="从选中片段起点进入片段跟读"
            aria-label="进入选中片段跟读"
          >
            <PlayCircle size={15} />
          </button>
        )
      )}
    </div>
  );

  // 临时折叠模式：仅保留 32px 展开条与必要模式/退出入口，可随时恢复
  if (collapsed) {
    return (
      <section className="es-timeline is-collapsed" id="es-timeline-collapsed" aria-label="多轨时间轴（已折叠）">
        <div className="es-timeline-head es-tl-toolbar">
          <button
            type="button"
            id="es-btn-expand-timeline"
            className="es-tl-expand-bar-btn"
            onClick={() => updateLayout({ timelineCollapsed: false }, true)}
            title="展开时间轴面板"
          >
            <ChevronUp size={14} /> 展开时间轴
          </button>
          {renderModeBadgeAndExit()}
        </div>
        <ClipBoundsDialog />
        <RenameTrackDialog />
        <InfoDialog data={tui.infoDialog} onClose={tui.closeInfoDialog} />
      </section>
    );
  }

  const rowHeightOf = (lane: LaneItem): number => {
    if (lane.kind === 'video') return compact ? 24 : 30;
    if (lane.kind === 'mixed') return Math.min(trackHeight, compact ? 30 : 40);
    return trackHeight;
  };

  const thumbLeftPct = totalDur > 0 ? (viewStart / totalDur) * 100 : 0;
  const thumbWidthPct = totalDur > 0 ? Math.max(2, (viewSpan / totalDur) * 100) : 100;

  return (
    <section
      className={`es-timeline${dragging ? ' is-dragging' : ''}${compact ? ' is-compact' : ''}`}
      style={{ '--es-label-width': compact ? '118px' : '134px' } as React.CSSProperties}
      aria-label="多轨时间轴"
      data-compact={compact ? 'true' : 'false'}
    >
      {/* 顶部紧凑图标工具栏（单行，不换行，高频图标 + Tooltip） */}
      <header className="es-timeline-head es-tl-toolbar" id="es-tl-toolbar">
        <div className="es-tl-tool-group" role="toolbar" aria-label="时间轴工具栏">
          <button
            type="button"
            id="es-btn-tl-new-clip"
            className={`es-tl-icon-btn${clipStore.markState.stage === 'startSet' ? ' is-active' : ''}`}
            data-es-popover-toggle=""
            title={`学习片段（C）\n第 1 次记录起点，第 2 次记录终点并建立片段${clipStore.markState.pendingStart != null ? `（已记起点 ${formatMinuteTimecode(clipStore.markState.pendingStart)}）` : ''}`}
            aria-label="新建学习片段（C）"
            onClick={() => clipStore.markByCKey()}
          >
            <Scissors size={16} />
          </button>

          <button
            type="button"
            id="es-btn-tl-clip-list"
            className={`es-tl-icon-btn${leftTab === 'clips' ? ' is-active' : ''}`}
            title={'学习片段列表\n在左侧栏打开/查看片段列表、录制时间与手动延迟校准'}
            aria-label="打开学习片段列表"
            onClick={() => {
              const st = useAppStore.getState();
              if (st.leftTab === 'clips') st.setLeftTab('library');
              else st.openClipList();
            }}
          >
            <ListVideo size={16} />
          </button>

          <button
            type="button"
            id="es-btn-tl-sep"
            className={`es-tl-icon-btn${tui.sepPanelOpen ? ' is-active' : ''}`}
            data-es-popover-toggle="sep"
            title={`人声分离（S）\n打开音频处理参数面板（起止区间、模型、CPU/GPU 设备、精度与开始分离）${separatedReady ? ' · 已有分离结果' : ''}`}
            aria-label="音频处理 / 人声分离（S）"
            data-sep-ready={separatedReady ? 'true' : 'false'}
            onClick={() => tui.toggleSepPanel()}
          >
            <Waves size={16} />
            {separatedReady && <span className="es-tl-icon-dot" aria-hidden="true" />}
          </button>

          <button
            type="button"
            id="es-btn-tl-rec"
            className={`es-tl-icon-btn${recStore.phase === 'recording' ? ' is-recording' : recStore.phase === 'countdown' ? ' is-active' : ''}`}
            title={`录音（V）\n5 秒圆形倒计时后开始跟读录音，片段终点自动停止；倒计时/录音中再按 V 取消或提前停止`}
            aria-label="录音（V）"
            onClick={() => recStore.startOrToggleByV()}
          >
            <Mic size={16} />
          </button>

          <span className="es-tl-tool-sep" />

          <button
            type="button"
            id="es-btn-zoom-out"
            className="es-tl-icon-btn"
            title={`缩小时间轴（滚轮向下 / Ctrl+滚轮向下）\n缩小视图跨度，看到更长时间范围`}
            aria-label="缩小时间轴"
            onClick={() => doZoom(360, currentTime)}
          >
            <ZoomOut size={16} />
          </button>
          <span className="es-zoom-readout" id="es-zoom-level" role="note" aria-label={`缩放 ${zoomPct}%`}>
            {zoomPct}%
          </span>
          <button
            type="button"
            id="es-btn-zoom-in"
            className="es-tl-icon-btn"
            title={`放大时间轴（滚轮向上 / Ctrl+滚轮向上）\n放大视图跨度，查看波形与片段细节`}
            aria-label="放大时间轴"
            onClick={() => doZoom(-360, currentTime)}
          >
            <ZoomIn size={16} />
          </button>
          <button
            type="button"
            id="es-btn-view-full"
            className={`es-tl-icon-btn${isFullView ? ' is-active' : ''}`}
            title={`适应完整视频时间轴\n显示从 00:00.0 到 ${formatMinuteTimecode(totalDur)} 的完整时间轴`}
            aria-label="适应完整视频时间轴"
            onClick={fitFullView}
          >
            <Maximize size={16} />
          </button>

          <div className="es-tl-more-anchor">
            <button
              type="button"
              id="es-btn-tl-more"
              data-es-popover-toggle="more"
              className={`es-tl-icon-btn${tui.moreMenuOpen ? ' is-active' : ''}`}
              title={`更多设置\n聚焦片段、紧凑模式、折叠时间轴、轨道高度、恢复默认高度与参考波形`}
              aria-label="更多设置"
              onClick={() => tui.setMoreMenuOpen(!tui.moreMenuOpen)}
            >
              <MoreHorizontal size={16} />
            </button>
            {tui.moreMenuOpen &&
              createPortal(
              <div
                className="es-tl-more-menu"
                id="es-tl-more-menu"
                role="menu"
                style={{ position: 'fixed', left: `${moreMenuPos.x}px`, top: `${moreMenuPos.y}px`, right: 'auto', zIndex: 70 }}
                aria-label="更多时间轴设置"
                onPointerDown={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  id="es-menu-focus-clip"
                  role="menuitem"
                  disabled={!selectedClip}
                  onClick={() => {
                    tui.setMoreMenuOpen(false);
                    focusSelectedClip();
                  }}
                >
                  <Crosshair size={13} /> 聚焦选中片段
                </button>
                <button
                  type="button"
                  id="es-menu-toggle-compact"
                  role="menuitem"
                  onClick={() => {
                    tui.setMoreMenuOpen(false);
                    updateLayout({ timelineCompact: !compact }, true);
                  }}
                >
                  <SlidersHorizontal size={13} /> 紧凑模式{compact ? '（已开启）' : ''}
                </button>
                <button
                  type="button"
                  id="es-menu-collapse-timeline"
                  role="menuitem"
                  onClick={() => {
                    tui.setMoreMenuOpen(false);
                    updateLayout({ timelineCollapsed: true }, true);
                  }}
                >
                  <ChevronUp size={13} /> 临时折叠时间轴
                </button>
                <div className="es-tl-menu-slider-row">
                  <span>轨道高度 {layout.trackHeight ?? 44}px</span>
                  <input
                    type="range"
                    id="es-menu-track-height"
                    min={32}
                    max={72}
                    step={4}
                    value={layout.trackHeight ?? 44}
                    aria-label="轨道高度调整"
                    onChange={(e) => updateLayout({ trackHeight: Number(e.target.value) })}
                    onPointerUp={() => updateLayout({}, true)}
                  />
                </div>
                <button
                  type="button"
                  id="es-menu-reset-tl-height"
                  role="menuitem"
                  onClick={() => {
                    tui.setMoreMenuOpen(false);
                    updateLayout(
                      {
                        timelineHeight: DEFAULT_LAYOUT.timelineHeight,
                        trackHeight: DEFAULT_LAYOUT.trackHeight ?? 44,
                        timelineCollapsed: false,
                      },
                      true,
                    );
                  }}
                >
                  <RotateCcw size={13} /> 恢复默认高度
                </button>
                <button
                  type="button"
                  id="es-menu-toggle-mixed-ref"
                  role="menuitem"
                  disabled={!separatedReady}
                  onClick={() => {
                    tui.setMoreMenuOpen(false);
                    tui.setShowMixedRef(!tui.showMixedRef);
                  }}
                >
                  <Eye size={13} /> 混合参考波形{tui.showMixedRef ? '（已显示）' : ''}
                </button>
                {!hasActiveTrack(project.tracks, 'originalVoice') && separatedReady && (
                  <button
                    type="button"
                    id="es-menu-restore-voice-track"
                    role="menuitem"
                    onClick={() => {
                      tui.setMoreMenuOpen(false);
                      void clipStore.restoreVoiceTrack();
                    }}
                  >
                    <Waves size={13} /> 恢复原始人声音轨
                  </button>
                )}
              </div>,
              document.body,
            )}
          </div>
        </div>

        {renderModeBadgeAndExit()}
      </header>

      {/* 高级参数弹出层（默认隐藏，不占常驻高度） */}
      <SeparationPanel />
      <AdjustRangePopover
        viewStart={viewStart}
        viewEnd={viewEnd}
        totalDur={totalDur}
        onApply={(s, e) => applyViewRange({ start: s, end: e })}
      />

      {/* 时间轴主体：统一刻度与播放头，多轨共用视口；轨道增多时纵向滚动且标尺吸顶 */}
      <div
        className="es-timeline-rows"
        ref={tracksAreaRef}
        onContextMenu={(e) => {
          e.preventDefault();
          const clickT = computeClickTime(e);
          openTimelineOrClipMenu(e, clickT);
        }}
      >
        <div className="es-tl-row es-tl-ruler-row" style={{ height: 24 }}>
          <div className="es-tl-label es-tl-ruler-label" style={{ height: 24 }} title="时间刻度（10px，保持原字号）">
            <span className="es-mono es-ruler-head-label">时间</span>
          </div>
          <div
            id="es-ruler-track"
            data-view-start={viewStart.toFixed(3)}
            data-view-end={viewEnd.toFixed(3)}
            className="es-tl-body es-ruler"
            style={{ height: 24 }}
            ref={laneBodySampleRef}
            title="拖动定位播放头；Alt+拖动或中键拖动平移视口；滚轮以鼠标位置缩放；Shift+滚轮水平平移"
            onContextMenu={(e) => openTimelineOrClipMenu(e, computeClickTime(e))}
            onPointerDown={(e) =>
              handleTrackPointerDown(e, { key: 'ruler', label: '', kind: 'mixed' } as LaneItem)
            }
            onPointerMove={(e) =>
              handleTrackPointerMove(e, { key: 'ruler', label: '', kind: 'mixed' } as LaneItem)
            }
            onPointerUp={handleTrackPointerUp}
            onPointerCancel={handleTrackPointerUp}
          >
            {ticks.map((tick) => (
              <span
                key={tick}
                className="es-ruler-tick"
                style={{ left: `${clamp(((tick - viewStart) / viewSpan) * 100, 0, 100)}%` }}
              >
                {formatTimecode(tick).slice(3, 10)}
              </span>
            ))}
            {/* 简洁分离区间标识（浅色细条，替代大段文字） */}
            {separatedReady && rangeEnd > rangeStart && rangeEnd > viewStart && rangeStart < viewEnd && (
              <span
                className="es-ruler-sep-band"
                id="es-ruler-sep-band"
                title={`已分离区间 ${formatMinuteTimecode(rangeStart)} ~ ${formatMinuteTimecode(rangeEnd)}`}
                style={{
                  left: `${clamp(((rangeStart - viewStart) / viewSpan) * 100, 0, 100)}%`,
                  width: `${Math.max(0.3, clamp(((rangeEnd - viewStart) / viewSpan) * 100, 0, 100) - clamp(((rangeStart - viewStart) / viewSpan) * 100, 0, 100))}%`,
                }}
              />
            )}
            {/* 标尺片段标记块（支持右键打开片段菜单） */}
            {project.clips.map((c, idx) => {
              if (c.endSec <= viewStart || c.startSec >= viewEnd) return null;
              const l = clamp(((c.startSec - viewStart) / viewSpan) * 100, 0, 100);
              const r = clamp(((c.endSec - viewStart) / viewSpan) * 100, 0, 100);
              const isActive = activeClipId === c.clipId && playMode === 'clip';
              return (
                <span
                  key={`ruler-${c.clipId}`}
                  className={`es-ruler-clip-band${isActive ? ' is-active' : ''}`}
                  style={{ left: `${l}%`, width: `${Math.max(0.2, r - l)}%` }}
                  title={`${c.label || `片段 ${idx + 1}`} ${formatMinuteTimecode(c.startSec)} ~ ${formatMinuteTimecode(c.endSec)}`}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    selectClip(c.clipId);
                    setContextMenu({
                      kind: 'clip',
                      x: e.clientX,
                      y: e.clientY,
                      clickTime: c.startSec,
                      targetId: c.clipId,
                    });
                  }}
                />
              );
            })}
          </div>
        </div>

        {lanes.map((lane) => {
          const selected = Boolean(lane.track && selectedTrackId === lane.track.trackId);
          const locked = lane.track?.locked === true;
          const audible = isLaneAudible(lane);
          const waveHidden = lane.track ? tui.hiddenWaveKeys.includes(lane.track.trackId) : false;
          const relPathForWave = lane.refRelPath ?? lane.track?.relPath ?? null;
          // 必须同时具备波形类型与真实文件引用才挂载波形画布，杜绝空引用轨道画出历史残留波形
          const hasWave = Boolean(lane.waveKind) && Boolean(relPathForWave);
          const isVoiceLane = lane.kind === 'originalVoice' || lane.kind === 'recording';
          const rh = rowHeightOf(lane);
          const LeadingIcon =
            lane.kind === 'background'
              ? Lock
              : lane.kind === 'originalVoice'
                ? User
                : lane.kind === 'recording'
                  ? Mic
                  : lane.kind === 'video'
                    ? Film
                    : Waves;

          return (
            <div
              key={lane.key}
              className={`es-tl-row${selected ? ' is-selected' : ''}${audible ? ' is-audible-lane' : ''}${isVoiceLane ? ' is-voice-lane' : ''}`}
              id={lane.track ? `es-tl-row-${lane.track.trackId}` : `es-tl-row-${lane.key}`}
              data-lane-kind={lane.kind}
              data-audible={audible ? 'true' : 'false'}
              data-track-id={lane.track?.trackId ?? ''}
              data-recording-id={lane.rec?.recordingId ?? ''}
              style={{ height: rh }}
            >
              <div
                className="es-tl-label"
                style={{ height: rh }}
                title={`${lane.label}${lane.kind === 'recording' && lane.ownerClip ? `（所属片段 ${formatMinuteTimecode(lane.ownerClip.startSec)}~${formatMinuteTimecode(lane.ownerClip.endSec)}）` : ''}\n右键打开更多操作`}
                onContextMenu={(e) => openLaneMenu(e, lane)}
                onClick={() => {
                  if (lane.track) selectTrack(lane.track.trackId);
                }}
                onPointerDown={(e) => e.stopPropagation()}
              >
                <LeadingIcon size={13} className="es-tl-lead-icon" />
                {lane.track && lane.kind !== 'video' ? (
                  <button
                    type="button"
                    className="es-lane-title-btn"
                    id={
                      lane.kind === 'background'
                        ? 'es-track-label-bg'
                        : lane.kind === 'originalVoice'
                          ? 'es-track-label-voice'
                          : lane.kind === 'recording'
                            ? `es-track-label-rec-${lane.rec?.recordingId}`
                            : `es-track-label-${lane.track.trackId}`
                    }
                    title={
                      lane.kind === 'background'
                        ? '背景声轨（锁定）：不可删除，右键调整音量或查看信息'
                        : lane.kind === 'originalVoice'
                          ? '点击从选中学习片段起点播放原始人声跟读'
                          : '点击播放此个人录音跟读；右键可重命名/导出/删除'
                    }
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!lane.track) return;
                      selectTrack(lane.track.trackId);
                      if (lane.kind === 'recording' && lane.ownerClip && lane.rec) {
                        enterClipFollow(lane.ownerClip.clipId, lane.rec.recordingId, true);
                      } else if (lane.kind === 'originalVoice') {
                        if (!selectedClip) {
                          pushToast('info', '请先按 C 建立学习片段再点击人声音轨');
                          return;
                        }
                        enterClipFollow(selectedClip.clipId, 'original', true);
                      }
                    }}
                  >
                    <span>{lane.label}</span>
                  </button>
                ) : (
                  <span className="es-tl-plain-label">{lane.label}</span>
                )}
                {locked && lane.kind !== 'background' && <Lock size={11} className="es-lock-icon" />}
                {lane.track && (
                  <button
                    type="button"
                    id={`es-btn-vol-${lane.track.trackId}`}
                    data-gain-btn="1"
                    className="es-tl-vol-btn"
                    title={`调整音量（当前 ${(lane.track.gainDb ?? 0).toFixed(0)} dB）`}
                    aria-label={`${lane.label}音量调整入口`}
                    onClick={(e) => {
                      e.stopPropagation();
                      selectTrack(lane.track!.trackId);
                      tui.setGainPopoverTrackId(lane.track!.trackId);
                    }}
                  >
                    <Volume2 size={13} />
                  </button>
                )}
              </div>

              <div
                id={lane.track ? `es-lane-body-${lane.track.trackId}` : `es-lane-body-${lane.key}`}
                role="group"
                className={`es-tl-body es-lane es-lane-${lane.kind}${isVoiceLane ? ' is-voice-lane-body' : ''}`}
                style={{ height: rh }}
                title={
                  isVoiceLane
                    ? '点击人声轨：从学习片段起点进入片段跟读；拖动定位播放头；右键打开音轨菜单'
                    : undefined
                }
                onContextMenu={(e) => openLaneMenu(e, lane)}
                onPointerDown={(e) => handleTrackPointerDown(e, lane)}
                onPointerMove={(e) => handleTrackPointerMove(e, lane)}
                onPointerUp={handleTrackPointerUp}
                onPointerCancel={handleTrackPointerUp}
                onClick={(e) => {
                  if (isVoiceLane) handleVoiceLaneClick(lane, e);
                  else if (lane.track && movedRef.current <= 6) selectTrack(lane.track.trackId);
                }}
              >
                {waveHidden ? (
                  <span className="es-lane-hint">波形已隐藏（右键选择「显示波形」恢复）</span>
                ) : !hasWave && (lane.kind === 'background' || lane.kind === 'originalVoice') ? (
                  <span className="es-lane-hint" data-empty-sep-lane={lane.kind}>
                    当前无有效分离波形
                  </span>
                ) : hasWave ? (
                  <WaveformCanvas
                    id={
                      lane.kind === 'background'
                        ? 'es-wave-bg'
                        : lane.kind === 'originalVoice'
                          ? 'es-wave-voice'
                          : lane.kind === 'recording'
                            ? `es-wave-rec-${lane.rec?.recordingId}`
                            : 'es-wave-mix'
                    }
                    projectId={project.projectId}
                    kind={lane.waveKind!}
                    relPath={relPathForWave}
                    timelineDuration={totalDur}
                    rangeStart={lane.waveRangeStart ?? 0}
                    rangeEnd={lane.waveRangeEnd ?? totalDur}
                    viewStart={viewStart}
                    viewEnd={viewEnd}
                  />
                ) : null}

                {/* 片段高亮覆盖层 + 视频轨拖动把手 */}
                {project.clips.map((c) => {
                  const isDraggingThis = boundaryDrag?.clipId === c.clipId;
                  const csStart = isDraggingThis ? boundaryDrag.curStart : c.startSec;
                  const csEnd = isDraggingThis ? boundaryDrag.curEnd : c.endSec;
                  if (csEnd <= viewStart || csStart >= viewEnd) return null;
                  const l = clamp(((csStart - viewStart) / viewSpan) * 100, 0, 100);
                  const r = clamp(((csEnd - viewStart) / viewSpan) * 100, 0, 100);
                  const isActive = activeClipId === c.clipId && playMode === 'clip';
                  const isSel = selectedClip?.clipId === c.clipId;
                  const interactiveOverlay = lane.kind === 'video';
                  return (
                    <div
                      key={`overlay-${lane.key}-${c.clipId}`}
                      className={`es-lane-clip-overlay${interactiveOverlay ? ' is-interactive' : ''}${isActive ? ' is-active-clip' : ''}${isSel ? ' is-sel-clip' : ''}`}
                      style={{ left: `${l}%`, width: `${Math.max(0.3, r - l)}%` }}
                      data-clip-id={c.clipId}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        selectClip(c.clipId);
                        setContextMenu({
                          kind: 'clip',
                          x: e.clientX,
                          y: e.clientY,
                          clickTime: c.startSec,
                          targetId: c.clipId,
                        });
                      }}
                      onPointerDown={
                        interactiveOverlay
                          ? (e) => {
                              e.stopPropagation();
                              selectClip(c.clipId);
                            }
                          : undefined
                      }
                    >
                      {interactiveOverlay && isSel && (
                        <>
                          <span
                            className="es-clip-handle es-clip-handle-left"
                            id={`es-clip-handle-start-${c.clipId}`}
                            title="拖动调整片段起点"
                            onPointerDown={(e) => {
                              e.stopPropagation();
                              e.preventDefault();
                              trackBodyRectRef.current =
                                e.currentTarget.parentElement?.parentElement?.getBoundingClientRect() ?? null;
                              boundaryRef.current = {
                                clipId: c.clipId,
                                edge: 'start',
                                curStart: c.startSec,
                                curEnd: c.endSec,
                              };
                              setBoundaryDrag({ clipId: c.clipId, curStart: c.startSec, curEnd: c.endSec });
                            }}
                          />
                          <span
                            className="es-clip-handle es-clip-handle-right"
                            id={`es-clip-handle-end-${c.clipId}`}
                            title="拖动调整片段终点"
                            onPointerDown={(e) => {
                              e.stopPropagation();
                              e.preventDefault();
                              trackBodyRectRef.current =
                                e.currentTarget.parentElement?.parentElement?.getBoundingClientRect() ?? null;
                              boundaryRef.current = {
                                clipId: c.clipId,
                                edge: 'end',
                                curStart: c.startSec,
                                curEnd: c.endSec,
                              };
                              setBoundaryDrag({ clipId: c.clipId, curStart: c.startSec, curEnd: c.endSec });
                            }}
                          />
                        </>
                      )}
                    </div>
                  );
                })}

                {/* C 键未完成的起点标记线 */}
                {clipStore.markState.pendingStart != null &&
                  clipStore.markState.pendingStart >= viewStart &&
                  clipStore.markState.pendingStart <= viewEnd && (
                    <span
                      className="es-clip-pending-marker"
                      style={{
                        left: `${((clipStore.markState.pendingStart - viewStart) / viewSpan) * 100}%`,
                      }}
                      title="已选起点，再按 C 确定终点"
                    />
                  )}

                {playheadVisible && <span className="es-playhead" style={{ left: `${playheadRatio * 100}%` }} />}
              </div>
            </div>
          );
        })}
      </div>

      {/* 自定义细水平滚动条：仅在缩放后（非全片视口）显示，拖动滑块即可平移；替代原常驻范围 input 滑块 */}
      {!isFullView && totalDur > 0 && (
        <div
          className="es-tl-hscroll"
          id="es-tl-hscrollbar"
          role="scrollbar"
          aria-label="时间轴水平平移滚动条"
          aria-orientation="horizontal"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(thumbLeftPct)}
        >
          <div
            className="es-tl-hscroll-thumb"
            id="es-tl-hscroll-thumb"
            style={{ left: `${thumbLeftPct}%`, width: `${thumbWidthPct}%` }}
            onPointerDown={(e) => {
              e.stopPropagation();
              e.preventDefault();
              const thumb = e.currentTarget;
              const parent = thumb.parentElement;
              if (!parent) return;
              const trackW = parent.getBoundingClientRect().width;
              const startX = e.clientX;
              const startV0 = viewStart;
              const span = viewSpan;
              thumb.setPointerCapture(e.pointerId);
              const onMove = (ev: PointerEvent) => {
                if (trackW <= 0) return;
                const dSec = ((ev.clientX - startX) / trackW) * totalDur;
                const ns = clamp(startV0 + dSec, 0, Math.max(0, totalDur - span));
                applyViewRange({ start: ns, end: ns + span });
              };
              const onUp = () => {
                window.removeEventListener('pointermove', onMove);
                window.removeEventListener('pointerup', onUp);
              };
              window.addEventListener('pointermove', onMove);
              window.addEventListener('pointerup', onUp);
            }}
          />
        </div>
      )}

      {/* 增益弹出面板 */}
      {gainTrack && (
        <div
          ref={gainPopRef}
          className="es-popover es-gain-popover"
          id="es-gain-popover"
          role="group"
          aria-label="调整音轨音量"
          style={{ left: `${gainPopPos.x}px`, top: `${gainPopPos.y}px` }}
          onContextMenu={(e) => e.preventDefault()}
        >
          <div className="es-popover-head">
            <span className="es-popover-title">调整音量 · {gainTrack.label || gainTrack.kind}</span>
            <button
              type="button"
              className="es-icon-button es-icon-button-sm"
              aria-label="关闭音量面板"
              onClick={() => {
                flushGains();
                tui.setGainPopoverTrackId(null);
              }}
            >
              ×
            </button>
          </div>
          <div className="es-row">
            <input
              type="range"
              id="es-pop-gain-range"
              min={-60}
              max={12}
              step={1}
              value={gainTrack.gainDb ?? 0}
              aria-label="轨道音量增益 dB"
              onChange={(e) => onGainChange(gainTrack.trackId, Number(e.target.value))}
              onBlur={flushGains}
            />
            <span id="es-pop-gain-val" className="es-mono es-gain-val">
              {(gainTrack.gainDb ?? 0).toFixed(0)} dB
            </span>
          </div>
          <button
            type="button"
            className="es-chip-btn es-button-sm"
            onClick={() => {
              onGainChange(gainTrack.trackId, 0);
              flushGains();
            }}
          >
            重置 0 dB
          </button>
        </div>
      )}

      <TimelineContextMenu
        menu={contextMenu}
        items={menuItems}
        onClose={closeContextMenu}
      />
      <ClipBoundsDialog />
      <RenameTrackDialog />
      <InfoDialog data={tui.infoDialog} onClose={tui.closeInfoDialog} />
    </section>
  );
}
