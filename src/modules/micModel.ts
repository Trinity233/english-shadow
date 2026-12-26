/**
 * 麦克风纯逻辑模型：设备 ID 规范化、约束构造与回退、输入电平 dB 换算与静音/弱信号判定、错误文案。
 * 不依赖 DOM / Tauri，供 vitest 直接测试。
 */

export interface MicDeviceLike {
  deviceId: string;
  label: string;
  kind?: string;
}

/** Chromium 的伪设备 ID（'default' / 'communications'）绝不可作为 exact 约束传入，否则触发 OverconstrainedError。 */
export function isPseudoDeviceId(deviceId: string | null | undefined): boolean {
  const v = (deviceId ?? '').trim().toLowerCase();
  return v === '' || v === 'default' || v === 'communications';
}

/** 转为 getUserMedia 可用的真实硬件 deviceId（伪设备统一返回 undefined，表示跟随系统默认）。 */
export function normalizeMicDeviceId(deviceId: string | null | undefined): string | undefined {
  if (isPseudoDeviceId(deviceId)) return undefined;
  return deviceId!.trim();
}

export interface MicAudioProcessingOpts {
  echoCancellation?: boolean;
  noiseSuppression?: boolean;
  autoGainControl?: boolean;
  /** 'raw' 默认关闭 AEC/NS/AGC；显式传入的三项布尔值优先。 */
  processingMode?: 'standard' | 'raw';
}

function resolveProcessingFlags(opts?: MicAudioProcessingOpts): {
  echoCancellation: boolean;
  noiseSuppression: boolean;
  autoGainControl: boolean;
} {
  const rawDefault = opts?.processingMode === 'raw' ? false : true;
  return {
    echoCancellation: opts?.echoCancellation ?? rawDefault,
    noiseSuppression: opts?.noiseSuppression ?? rawDefault,
    autoGainControl: opts?.autoGainControl ?? rawDefault,
  };
}

/** 约束构造：默认麦克风省略 deviceId；指定真实设备使用 exact；processingMode='raw' 关闭回声消除/降噪/自动增益。 */
export function buildMicAudioConstraints(
  deviceId?: string | null,
  opts?: MicAudioProcessingOpts,
): MediaStreamConstraints {
  const realId = normalizeMicDeviceId(deviceId);
  const audio: MediaTrackConstraints = resolveProcessingFlags(opts);
  if (realId) audio.deviceId = { exact: realId };
  return { audio };
}

/** 回退约束：去掉 exact deviceId（保留当前处理模式，避免 raw 回退后悄悄重开处理）。 */
export function buildMicFallbackConstraints(opts?: MicAudioProcessingOpts): MediaStreamConstraints {
  return {
    audio: resolveProcessingFlags(opts),
  };
}

/** 去掉 MediaDeviceInfo.label 末尾形如 " (31b2:0111)" 的 VID:PID 十六进制后缀，其余括号原样保留。 */
export function micLabelToFriendlyName(label: string): string {
  return (label ?? '').replace(/\s*\([0-9a-fA-F]{4}:[0-9a-fA-F]{4}\)\s*$/, '').trim();
}

/** 根据所选 deviceId 解析传给 Rust 端点匹配器的设备 label；'default'/空或空 label 返回 null。 */
export function resolveDeviceLabel(
  devices: Array<{ deviceId: string; label?: string }>,
  deviceId: string,
): string | null {
  if (!deviceId || deviceId === 'default' || deviceId === 'communications') return null;
  const found = devices.find((d) => d.deviceId === deviceId);
  const label = found?.label?.trim();
  return label ? label : null;
}

export function isDeviceConstraintError(err: unknown): boolean {
  const name = (err as DOMException)?.name || '';
  return (
    name === 'OverconstrainedError' ||
    name === 'ConstraintNotSatisfiedError' ||
    name === 'NotFoundError' ||
    name === 'DevicesNotFoundError'
  );
}

/** 峰值转 dBFS（上限 0，下限 -120）。 */
export function micPeakToDb(peak: number): number {
  if (!Number.isFinite(peak) || peak <= 0) return -120;
  return Math.max(-120, Math.min(0, 20 * Math.log10(peak)));
}

/** 线性峰值映射为对数刻度电平条百分比（-60dB -> 0%，0dB -> 100%），让 -35dB 语音也能明显可见。 */
export function micPeakToMeterPercent(peak: number): number {
  const db = micPeakToDb(peak);
  if (db <= -60) return 0;
  return Math.round(((db + 60) / 60) * 100);
}

/** 信号过弱/纯静音阈值：低于 -50dBFS（线性 0.00316）。实测系统静音端点噪声底为 ~0.0003(-70dB)，正常语音 >0.02。 */
export const MIC_SILENT_PEAK_THRESHOLD = 0.00316;

export function isMicSignalSilent(peak: number): boolean {
  return !Number.isFinite(peak) || peak < MIC_SILENT_PEAK_THRESHOLD;
}

/**
 * 组合判定录音信号质量：除整体峰值阈值外，识别“全程低底噪 + 偶发爆音拉高瞬时峰值”的假非静音。
 * voicedFrameRatio 为监测帧中瞬时峰值 dB >= -50dBFS 的占比（0~1）。
 */
export function evaluateMicSignalQuality(
  peakAbs: number,
  rmsDb: number,
  voicedFrameRatio: number,
): { silent: boolean; reason: string } {
  const peakDb = micPeakToDb(peakAbs);
  const safeRmsDb = Number.isFinite(rmsDb) ? rmsDb : -120;
  const ratio = Number.isFinite(voicedFrameRatio)
    ? Math.min(1, Math.max(0, voicedFrameRatio))
    : 0;
  const ratioPct = (ratio * 100).toFixed(1);
  const detail = `平均能量 ${safeRmsDb.toFixed(1)} dB、峰值 ${peakDb.toFixed(1)} dB、有效片段占比 ${ratioPct}%`;

  if (isMicSignalSilent(peakAbs)) {
    return {
      silent: true,
      reason: `整体峰值低于 -50 dB 近静音阈值（${detail}），疑似未录到人声`,
    };
  }
  if (safeRmsDb < -50 && ratio < 0.05) {
    return {
      silent: true,
      reason: `平均能量极低且有效发声帧不足 5%（${detail}），疑似纯底噪伴随零星爆音`,
    };
  }
  if (safeRmsDb < -60 && ratio < 0.12) {
    return {
      silent: true,
      reason: `平均能量低于 -60 dB 且有效发声帧不足 12%（${detail}），人声信号过弱`,
    };
  }
  return {
    silent: false,
    reason: `检测到有效人声信号（${detail}）`,
  };
}

export function computeTimeDomainPeakRms(buf: Float32Array): { peak: number; rms: number } {
  let peak = 0;
  let sumSq = 0;
  for (let i = 0; i < buf.length; i += 1) {
    const a = Math.abs(buf[i]);
    if (a > peak) peak = a;
    sumSq += buf[i] * buf[i];
  }
  const rms = buf.length > 0 ? Math.sqrt(sumSq / buf.length) : 0;
  return { peak, rms };
}

export interface MicErrorInfo {
  name: string;
  message: string;
}

export function describeMicError(err: unknown, deviceMissing = false): MicErrorInfo {
  const name = (err as DOMException)?.name || '';
  const raw = err instanceof Error ? err.message : String(err ?? '');
  switch (name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
    case 'SecurityError':
      return {
        name,
        message: '麦克风权限被拒绝：请检查 Windows 设置 → 隐私和安全性 → 麦克风 → 允许桌面应用访问，并重试',
      };
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return {
        name,
        message: deviceMissing
          ? '所选麦克风设备已断开或不可用，已尝试切换设备仍失败；请选择其他麦克风或系统默认麦克风'
          : '未找到可用麦克风，请连接麦克风后重试',
      };
    case 'NotReadableError':
    case 'TrackStartError':
      return {
        name,
        message: '麦克风无法被读取：可能被其他应用独占占用或驱动异常，请关闭占用的会议/录音软件后重试',
      };
    case 'OverconstrainedError':
    case 'ConstraintNotSatisfiedError':
      return {
        name,
        message: '所选麦克风参数不受支持（已尝试回退默认设备仍失败），请改用系统默认麦克风',
      };
    case '':
      return {
        name: 'Unsupported',
        message: `当前环境不支持麦克风采集（navigator.mediaDevices 不可用或页面非安全上下文）：${raw}`,
      };
    default:
      return { name, message: `麦克风打开失败（${name}）：${raw || '未知原因'}` };
  }
}

/** 从 enumerateDevices 列表过滤音频输入并去重：'communications' 伪设备默认折叠，保留真实设备与系统默认项。 */
export function normalizeMicDeviceList(
  devices: Array<{ kind: string; deviceId: string; label: string }>,
): Array<{ deviceId: string; label: string; isDefault: boolean }> {
  const out: Array<{ deviceId: string; label: string; isDefault: boolean }> = [];
  const seen = new Set<string>();
  let order = 0;
  for (const d of devices) {
    if (d.kind !== 'audioinput') continue;
    if (d.deviceId === 'communications') continue; // 与系统默认重复的通信伪端点，避免误选无输入设备
    if (seen.has(d.deviceId)) continue;
    seen.add(d.deviceId);
    const isDefault = d.deviceId === 'default' || d.deviceId === '';
    const label =
      d.label?.trim() ||
      (isDefault ? '系统默认麦克风' : `麦克风设备 ${++order}`);
    out.push({
      deviceId: d.deviceId || 'default',
      label,
      isDefault,
    });
  }
  // 保证列表首项有明确的“系统默认（跟随 Windows）”可选项，且与 Chromium 'default' 值合并展示
  if (out.length > 0 && !out.some((d) => d.deviceId === 'default')) {
    out.unshift({ deviceId: 'default', label: '系统默认麦克风（跟随 Windows）', isDefault: true });
  }
  return out;
}
