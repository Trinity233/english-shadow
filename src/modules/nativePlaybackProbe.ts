/**
 * WebView2 HTML5 Video 原生播放实测探测器（含 WebAudio 静音音频解码能量测量）。
 *
 * 视频判据（绝不单独依赖扩展名或 canPlayType）：
 * 1. loadedmetadata 必须触发且无 video.error，且 videoWidth > 0 && videoHeight > 0
 *    （实测 HEVC Main10 在本机无 HEVC 解码器时会触发 loadedmetadata 且 duration 正常但宽高为 0）；
 * 2. play 后通过 getVideoPlaybackQuality().totalVideoFrames / requestVideoFrameCallback
 *    确认有真实新解码帧产生，且 currentTime 前进、error 未触发；
 * 3. 执行一次中段 seek 并确认 seeked 后画面有效，排除只能加载元数据但无法解码画面的伪支持。
 *
 * 音频判据（解决「视频能播但音轨无声」，并避免在已支持该音轨的设备上过度转码）：
 * - Tauri asset 协议返回 Access-Control-Allow-Origin: <window_origin>，探测 <video crossOrigin="anonymous">
 *   可安全接入 WebAudio MediaElementSource → AnalyserNode → GainNode(0) → destination。
 * - GainNode(0) 保证扬声器完全无声（不扰民、不污染用户当前播放），AnalyserNode 在 gain 前直接读取解码后 PCM。
 * - 若 AudioContext running 且测到 maxAbs > 0.002，则正向证明「当前设备/播放器对该音轨有非静音解码输出」；
 *   若测不到（音源前段静音、AudioContext 被策略挂起或不支持解码）则不作「无声误杀」，回退到保守音轨代理策略。
 *
 * 说明：HTMLMediaElement 规范不暴露底层具体解码器名称，故如实记录 decoderReportedByApi='browser-managed'。
 */

export interface NativeProbeOptions {
  mimeHint?: string;
  hasAudioTrack?: boolean;
  signal?: AbortSignal;
  metadataTimeoutMs?: number;
  frameTimeoutMs?: number;
  seekTimeoutMs?: number;
}

export interface NativeProbeResult {
  supported: boolean;
  outcome: string;
  errorCode: number | null;
  errorMessage: string | null;
  canPlayTypeCodecHint: string;
  canPlayTypeMp4Basic: string;
  mimeHint: string;
  durationSec: number | null;
  videoWidth: number;
  videoHeight: number;
  framesDecodedDelta: number | null;
  frameCallbacksFired: number;
  currentTimeAdvanceSec: number;
  seekTestOk: boolean;
  readyState: number;
  networkState: number;
  audioMeasured: boolean;
  audioDecodedSignalDetected: boolean;
  audioMaxAbs: number | null;
  audioRms: number | null;
  audioContextState: string | null;
  decoderReportedByApi: string;
  elapsedMs: number;
  diagnostics: string;
}

interface QualityLike {
  totalVideoFrames?: number;
}

function readDecodedFrames(el: HTMLVideoElement): number | null {
  const fn = (el as unknown as { getVideoPlaybackQuality?: () => QualityLike }).getVideoPlaybackQuality;
  if (typeof fn !== 'function') return null;
  try {
    const q = fn.call(el);
    return typeof q.totalVideoFrames === 'number' ? q.totalVideoFrames : null;
  } catch {
    return null;
  }
}

function readVideoError(el: HTMLVideoElement): MediaError | null {
  return el.error;
}

function errorCodeToText(code: number): string {
  switch (code) {
    case 1:
      return 'MEDIA_ERR_ABORTED（播放被中止）';
    case 2:
      return 'MEDIA_ERR_NETWORK（网络/资源读取错误）';
    case 3:
      return 'MEDIA_ERR_DECODE（音视频流解码失败）';
    case 4:
      return 'MEDIA_ERR_SRC_NOT_SUPPORTED（容器/编码不受当前播放器支持）';
    default:
      return `未知媒体错误码 ${code}`;
  }
}

interface AudioProbeStats {
  measured: boolean;
  maxAbs: number;
  sumSq: number;
  sampleCount: number;
  ctxState: string | null;
}

export async function probeNativePlayback(
  url: string,
  options: NativeProbeOptions = {},
): Promise<NativeProbeResult> {
  const t0 = performance.now();
  const metaTimeout = options.metadataTimeoutMs ?? 7000;
  const frameTimeout = options.frameTimeoutMs ?? 4500;
  const seekTimeout = options.seekTimeoutMs ?? 3500;
  const mimeHint = options.mimeHint || 'video/mp4';
  const hasAudioTrack = Boolean(options.hasAudioTrack);

  const el = document.createElement('video');
  el.preload = 'auto';
  // crossOrigin 必须在 src 前设置；Tauri asset 协议带 Access-Control-Allow-Origin，WebAudio 可读取解码 PCM
  el.crossOrigin = 'anonymous';
  el.muted = true;
  el.defaultMuted = true;
  el.playsInline = true;
  el.style.cssText =
    'position:fixed;left:4px;top:4px;width:48px;height:27px;opacity:0.001;pointer-events:none;z-index:2147483647;';

  let frameCallbacks = 0;
  const anyVideo = el as unknown as {
    requestVideoFrameCallback?: (cb: () => void) => number;
    cancelVideoFrameCallback?: (handle: number) => void;
  };
  let rVfcHandle: number | null = null;
  let rVfcActive = false;
  const scheduleRvfc = () => {
    if (!rVfcActive || typeof anyVideo.requestVideoFrameCallback !== 'function') return;
    rVfcHandle = anyVideo.requestVideoFrameCallback(() => {
      frameCallbacks += 1;
      scheduleRvfc();
    });
  };

  let audioCtx: AudioContext | null = null;
  let srcNode: MediaElementAudioSourceNode | null = null;
  let analyser: AnalyserNode | null = null;
  let zeroGain: GainNode | null = null;
  const audioStats: AudioProbeStats = { measured: false, maxAbs: 0, sumSq: 0, sampleCount: 0, ctxState: null };
  const audioTimeData = new Float32Array(2048);

  const audioFields = (): Pick<NativeProbeResult, 'audioMeasured' | 'audioDecodedSignalDetected' | 'audioMaxAbs' | 'audioRms' | 'audioContextState'> => {
    const rms = audioStats.sampleCount > 0 ? Math.sqrt(audioStats.sumSq / audioStats.sampleCount) : 0;
    return {
      audioMeasured: audioStats.measured,
      audioDecodedSignalDetected: audioStats.measured && audioStats.maxAbs > 0.002,
      audioMaxAbs: audioStats.measured ? Math.round(audioStats.maxAbs * 100000) / 100000 : null,
      audioRms: audioStats.measured ? Math.round(rms * 100000) / 100000 : null,
      audioContextState: audioStats.ctxState,
    };
  };

  const cleanup = () => {
    rVfcActive = false;
    if (rVfcHandle !== null && typeof anyVideo.cancelVideoFrameCallback === 'function') {
      try {
        anyVideo.cancelVideoFrameCallback(rVfcHandle);
      } catch {
        // ignore
      }
    }
    try {
      srcNode?.disconnect();
      analyser?.disconnect();
      zeroGain?.disconnect();
    } catch {
      // ignore
    }
    if (audioCtx) {
      void audioCtx.close().catch(() => undefined);
      audioCtx = null;
    }
    try {
      el.pause();
      el.removeAttribute('src');
      el.load();
    } catch {
      // ignore
    }
    el.remove();
  };

  const canPlayCodecHint = el.canPlayType(mimeHint);
  const canPlayBasic = el.canPlayType('video/mp4');

  const fail = (
    outcome: string,
    extra: Partial<NativeProbeResult>,
    errCode: number | null = el.error?.code ?? null,
    errMsg: string | null = el.error?.message ?? null,
  ): NativeProbeResult => {
    const result: NativeProbeResult = {
      supported: false,
      outcome,
      errorCode: errCode,
      errorMessage: errMsg,
      canPlayTypeCodecHint: canPlayCodecHint,
      canPlayTypeMp4Basic: canPlayBasic,
      mimeHint,
      durationSec: Number.isFinite(el.duration) && el.duration > 0 ? el.duration : null,
      videoWidth: el.videoWidth,
      videoHeight: el.videoHeight,
      framesDecodedDelta: null,
      frameCallbacksFired: frameCallbacks,
      currentTimeAdvanceSec: 0,
      seekTestOk: false,
      readyState: el.readyState,
      networkState: el.networkState,
      ...audioFields(),
      decoderReportedByApi: 'browser-managed (HTMLVideoElement 不暴露底层解码器名称)',
      elapsedMs: Math.round(performance.now() - t0),
      diagnostics: '',
      ...extra,
    };
    if (!extra.diagnostics) {
      result.diagnostics =
        `${outcome}; errorCode=${result.errorCode}; errorMsg=${result.errorMessage ?? '-'}; ` +
        `size=${result.videoWidth}x${result.videoHeight}; dur=${result.durationSec ?? '-'}; ` +
        `canPlayType="${mimeHint}"→"${canPlayCodecHint}"; readyState=${result.readyState}; audioMeasured=${result.audioMeasured} audioMaxAbs=${result.audioMaxAbs}`;
    }
    cleanup();
    return result;
  };

  if (options.signal?.aborted) {
    return fail('cancelled', { diagnostics: '原生探测在启动前被取消' });
  }

  document.body.appendChild(el);
  rVfcActive = true;
  scheduleRvfc();
  el.src = url;

  // ---- 阶段 1：loadedmetadata + 非 0 尺寸校验 ----
  await new Promise<void>((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      el.removeEventListener('loadedmetadata', onMeta);
      el.removeEventListener('error', onErr);
      options.signal?.removeEventListener('abort', onAbort);
      resolve();
    };
    const onMeta = () => finish();
    const onErr = () => finish();
    const onAbort = () => finish();
    const timer = window.setTimeout(() => finish(), metaTimeout);
    el.addEventListener('loadedmetadata', onMeta);
    el.addEventListener('error', onErr);
    options.signal?.addEventListener('abort', onAbort, { once: true });
    if (el.readyState >= 1) finish();
  });

  if (options.signal?.aborted) {
    return fail('cancelled', { diagnostics: '原生探测在元数据阶段被取消' });
  }
  if (el.error) {
    const code = el.error.code;
    return fail('media_error', {
      diagnostics: `原生加载触发错误：${errorCodeToText(code)}（${el.error.message || '无附加信息'}）`,
    });
  }
  if (el.readyState < 1 || !(Number.isFinite(el.duration) && el.duration > 0)) {
    return fail('metadata_timeout_or_invalid_duration', {
      diagnostics: `未在 ${metaTimeout}ms 内得到有效元数据/时长（readyState=${el.readyState}, duration=${el.duration}, networkState=${el.networkState}）`,
    });
  }
  if (!(el.videoWidth > 0 && el.videoHeight > 0)) {
    return fail('zero_video_dimensions', {
      videoWidth: el.videoWidth,
      videoHeight: el.videoHeight,
      diagnostics:
        `loadedmetadata 已触发（duration=${el.duration.toFixed(3)}s）但 videoWidth=${el.videoWidth}, videoHeight=${el.videoHeight}，` +
        '说明当前 WebView2 未解码出有效视频画面（常见于 HEVC Main10/特殊编码仅解出音轨）',
    });
  }

  // ---- 阶段 2：播放与真实帧推进 + WebAudio 静音音频信号测量 ----
  const initialT = Math.min(Math.max(0, el.duration * 0.02), Math.max(0, el.duration - 0.35));
  if (initialT > 0.02 && Number.isFinite(initialT)) {
    try {
      el.currentTime = initialT;
    } catch {
      // ignore
    }
  }

  // 配置零增益 WebAudio 分析（扬声器输出为 0，Analyser 在 gain 前测解码波形）
  if (hasAudioTrack) {
    try {
      audioCtx = new AudioContext();
      el.muted = false;
      el.volume = 1.0;
      await audioCtx.resume().catch(() => undefined);
      audioStats.ctxState = audioCtx.state;
      srcNode = audioCtx.createMediaElementSource(el);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 2048;
      zeroGain = audioCtx.createGain();
      zeroGain.gain.value = 0.0;
      srcNode.connect(analyser);
      analyser.connect(zeroGain);
      zeroGain.connect(audioCtx.destination);
    } catch {
      audioStats.measured = false;
      audioStats.ctxState = audioCtx ? audioCtx.state : 'init_error';
    }
  }

  const startT = el.currentTime;
  const playStartWall = performance.now();
  const frames0 = readDecodedFrames(el);
  let decodeErrorDuringPlay: string | null = null;
  const onErrPlay = () => {
    decodeErrorDuringPlay = el.error ? `${errorCodeToText(el.error.code)}: ${el.error.message}` : 'video error';
  };
  el.addEventListener('error', onErrPlay);

  try {
    await el.play();
  } catch (err) {
    el.removeEventListener('error', onErrPlay);
    return fail('play_rejected', {
      diagnostics: `原生 video.play() 被拒绝：${String(err)}`,
    });
  }

  const fDeadline = performance.now() + frameTimeout;
  let framesDelta: number | null = null;
  let advanced = 0;
  while (performance.now() < fDeadline) {
    await new Promise((r) => window.setTimeout(r, 70));
    if (options.signal?.aborted) {
      el.removeEventListener('error', onErrPlay);
      return fail('cancelled', { diagnostics: '原生探测在帧推进阶段被取消' });
    }
    const curErr = readVideoError(el);
    if (decodeErrorDuringPlay || curErr) {
      const code = curErr?.code ?? 3;
      el.removeEventListener('error', onErrPlay);
      return fail('decode_error_during_play', {
        errorCode: code,
        errorMessage: curErr?.message ?? decodeErrorDuringPlay,
        diagnostics: `原生播放中触发解码错误：${decodeErrorDuringPlay ?? curErr?.message ?? code}`,
      });
    }
    // 读取 WebAudio 解码能量
    if (analyser && audioCtx) {
      audioStats.ctxState = audioCtx.state;
      if (audioCtx.state === 'running') {
        try {
          analyser.getFloatTimeDomainData(audioTimeData);
          for (let i = 0; i < audioTimeData.length; i += 1) {
            const v = audioTimeData[i];
            const a = Math.abs(v);
            if (a > audioStats.maxAbs) audioStats.maxAbs = a;
            audioStats.sumSq += v * v;
            audioStats.sampleCount += 1;
          }
          if (audioStats.sampleCount >= 4096) audioStats.measured = true;
        } catch {
          // ignore read error
        }
      }
    }
    const framesNow = readDecodedFrames(el);
    framesDelta =
      frames0 !== null && framesNow !== null ? framesNow - frames0 : null;
    advanced = el.currentTime - startT;
    const enoughFrames = framesDelta !== null ? framesDelta >= 2 : frameCallbacks >= 2;
    const elapsedPlayMs = performance.now() - playStartWall;
    const audioWindowReady = !hasAudioTrack || !analyser || elapsedPlayMs >= 550;
    if (enoughFrames && advanced >= 0.16 && el.readyState >= 2 && el.videoWidth > 0 && audioWindowReady) {
      break;
    }
  }
  el.removeEventListener('error', onErrPlay);
  el.pause();
  el.muted = true;

  const enoughFramesAfter = framesDelta !== null ? framesDelta >= 2 : frameCallbacks >= 2;
  if (!(el.videoWidth > 0 && el.videoHeight > 0 && enoughFramesAfter && advanced >= 0.12)) {
    return fail('insufficient_frame_progress', {
      framesDecodedDelta: framesDelta,
      frameCallbacksFired: frameCallbacks,
      currentTimeAdvanceSec: advanced,
      seekTestOk: false,
      diagnostics:
        `原生播放未通过帧推进验证：advance=${advanced.toFixed(3)}s, decodedFramesDelta=${framesDelta}, ` +
        `frameCallbacks=${frameCallbacks}, readyState=${el.readyState}, video=${el.videoWidth}x${el.videoHeight}, ` +
        `canPlayType="${canPlayCodecHint}"（黑屏/停滞/仅走时钟均判为原生不兼容）`,
    });
  }

  // ---- 阶段 3：拖动定位后能否继续解码新画面 ----
  let seekOk = true;
  let seekDiag = '无需 seek 测试（视频过短）';
  if (el.duration > 0.8) {
    const target = Math.min(el.duration - 0.2, Math.max(0.25, el.duration * 0.62));
    const c0 = el.currentTime;
    seekOk = await new Promise<boolean>((resolve) => {
      let done = false;
      const finish = (v: boolean) => {
        if (done) return;
        done = true;
        window.clearTimeout(timer);
        el.removeEventListener('seeked', onSeeked);
        el.removeEventListener('error', onErrSeek);
        resolve(v);
      };
      const onSeeked = () => {
        window.setTimeout(() => finish(el.error === null && el.readyState >= 2), 120);
      };
      const onErrSeek = () => finish(false);
      const timer = window.setTimeout(() => finish(false), seekTimeout);
      el.addEventListener('seeked', onSeeked);
      el.addEventListener('error', onErrSeek);
      try {
        el.currentTime = target;
      } catch {
        finish(false);
      }
    });
    seekOk = seekOk && Math.abs(el.currentTime - c0) > 0.05 && Math.abs(el.currentTime - target) < 1.2;
    seekDiag = `目标 seek=${target.toFixed(3)}s，实际 currentTime=${el.currentTime.toFixed(3)}s`;
  }

  if (!seekOk) {
    return fail('seek_failed', {
      seekTestOk: false,
      framesDecodedDelta: framesDelta,
      currentTimeAdvanceSec: advanced,
      diagnostics: `播放初期正常但拖动定位失败：${seekDiag}`,
    });
  }

  const af = audioFields();
  const result: NativeProbeResult = {
    supported: true,
    outcome: 'native_playback_verified',
    errorCode: null,
    errorMessage: null,
    canPlayTypeCodecHint: canPlayCodecHint,
    canPlayTypeMp4Basic: canPlayBasic,
    mimeHint,
    durationSec: el.duration,
    videoWidth: el.videoWidth,
    videoHeight: el.videoHeight,
    framesDecodedDelta: framesDelta,
    frameCallbacksFired: frameCallbacks,
    currentTimeAdvanceSec: advanced,
    seekTestOk: true,
    readyState: el.readyState,
    networkState: el.networkState,
    ...af,
    decoderReportedByApi: 'browser-managed (HTMLVideoElement 不暴露底层解码器名称)',
    elapsedMs: Math.round(performance.now() - t0),
    diagnostics:
      `原生加载+播放+seek 实测通过：${el.videoWidth}x${el.videoHeight}, duration=${el.duration.toFixed(3)}s, ` +
      `decodedFramesDelta=${framesDelta}, advance=${advanced.toFixed(3)}s, canPlayType="${canPlayCodecHint}", ` +
      `audioMeasured=${af.audioMeasured} audioMaxAbs=${af.audioMaxAbs} audioSignal=${af.audioDecodedSignalDetected}；${seekDiag}`,
  };
  cleanup();
  return result;
}
