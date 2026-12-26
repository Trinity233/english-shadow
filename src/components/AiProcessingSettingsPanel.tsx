import { useCallback, useEffect, useState } from 'react';
import { Cpu, Download, ExternalLink, FolderOpen, MemoryStick, Palette, RefreshCw, Sparkles } from 'lucide-react';
import { api, errorText, onModelEvent } from '../api';
import { useSeparationStore } from '../modules/separationStore';
import type { AiModelInfo, AiRuntimeStatus } from '../modules/subtitleModel';
import { useSubtitleTaskStore } from '../modules/subtitleTaskStore';
import { formatBytes } from '../modules/storageModel';
import { useAppStore } from '../store';
import type { AudioSeparationPrefs, AudioTranscribePrefs, Settings, StorageOverview } from '../types';
import '../styles/storage5.css';

const ASR_MIRRORS = [
  { value: 'https://hf-mirror.com', label: 'hf-mirror.com（国内镜像，默认）' },
  { value: 'https://huggingface.co', label: 'huggingface.co（官方源，需可直连）' },
];

type OverviewModels = StorageOverview & { modelsDir?: string; modelsBytes?: number };

export function AiProcessingSettingsPanel() {
  const settings = useAppStore((s) => s.settings);
  const prefs = settings.audioSeparation;
  const setSeparationPrefs = useAppStore((s) => s.setSeparationPrefs);
  const pushToast = useAppStore((s) => s.pushToast);
  const sep = useSeparationStore();

  const [runtime, setRuntime] = useState<AiRuntimeStatus | null>(null);
  const [models, setModels] = useState<AiModelInfo[]>([]);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState<string | null>(null);

  const [asrSaving, setAsrSaving] = useState(false);
  const [asrSaveError, setAsrSaveError] = useState<string | null>(null);
  const [downloadingAsr, setDownloadingAsr] = useState(false);
  const [asrDownloadMsg, setAsrDownloadMsg] = useState<string | null>(null);
  const [asrDownloadHint, setAsrDownloadHint] = useState<string | null>(null);
  const [mirrorSelectCustom, setMirrorSelectCustom] = useState(false);
  const [asrDownloadError, setAsrDownloadError] = useState<string | null>(null);

  const [storageInfo, setStorageInfo] = useState<OverviewModels | null>(null);
  const [releasing, setReleasing] = useState(false);
  const [releaseMsg, setReleaseMsg] = useState<string | null>(null);
  const [releaseError, setReleaseError] = useState<string | null>(null);

  const refreshRuntime = useCallback(async () => {
    try {
      setRuntime(await api.aiRuntimeStatus());
    } catch {
      // 运行时状态查询失败不阻塞设置面板其余功能
    }
  }, []);

  const refreshModels = useCallback(async () => {
    setModelsLoading(true);
    try {
      const list = await api.listAiModels();
      setModels(list);
      setModelsError(null);
    } catch (err) {
      setModelsError(errorText(err));
    } finally {
      setModelsLoading(false);
    }
  }, []);

  const refreshStorage = useCallback(async () => {
    try {
      setStorageInfo((await api.getStorageOverview()) as OverviewModels);
    } catch {
      setStorageInfo(null);
    }
  }, []);

  const providerPref: AudioSeparationPrefs['provider'] = prefs?.provider ?? 'auto';
  const hopPref = prefs?.hopSec ?? 4;
  const modelId = settings.audioTranscribe?.model || 'small';
  const language = settings.audioTranscribe?.language || 'auto';
  const mirrorPref = settings.audioTranscribe?.mirror || 'https://hf-mirror.com';
  const devicePref = settings.audioTranscribe?.device || 'auto';
  const beamPref = settings.audioTranscribe?.beamSize ?? 5;

  useEffect(() => {
    void refreshRuntime();
    void sep.refreshModelStatus();
    void refreshModels();
    void refreshStorage();
  }, [refreshModels, refreshRuntime, refreshStorage]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!downloadingAsr) {
      setAsrDownloadHint(null);
      return;
    }
    let disposed = false;
    let unlisten: (() => void) | null = null;
    void onModelEvent((payload) => {
      if (disposed || String(payload.modelId || '') !== modelId) return;
      const phase = String(payload.phase || '');
      if (phase === 'downloading' || phase === 'retrying') {
        setAsrDownloadHint(String(payload.message || ''));
      }
    }).then((fn) => {
      if (disposed) fn();
      else unlisten = fn;
    });
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [downloadingAsr, modelId]);

  const saveAsrPrefs = async (patch: { model?: string; language?: string; mirror?: string; device?: string; beamSize?: number }) => {
    setAsrSaving(true);
    setAsrSaveError(null);
    try {
      const cur = useAppStore.getState().settings;
      const nextSettings: Settings = {
        ...cur,
        audioTranscribe: { ...(cur.audioTranscribe || {}), ...patch },
      };
      await api.saveSettings(nextSettings);
      useAppStore.setState({ settings: nextSettings });
      if (patch.model) {
        useSubtitleTaskStore.setState({ selectedModel: patch.model });
      }
    } catch (err) {
      setAsrSaveError(errorText(err));
    } finally {
      setAsrSaving(false);
    }
  };

  const handleDownloadAsr = async () => {
    setDownloadingAsr(true);
    setAsrDownloadError(null);
    setAsrDownloadMsg(null);
    try {
      const res = await api.ensureAsrModel(modelId);
      await refreshModels();
      await refreshRuntime();
      const already = res?.alreadyDownloaded === true;
      const msg = already ? `模型 ${modelId} 此前已下载，校验通过` : `模型 ${modelId} 下载/校验完成`;
      setAsrDownloadMsg(msg);
      pushToast('info', msg);
    } catch (err) {
      const text = errorText(err);
      if (text.toLowerCase().includes('cancel')) {
        setAsrDownloadMsg('模型下载已取消');
      } else {
        setAsrDownloadError(text);
      }
      await refreshModels();
      await refreshRuntime();
    } finally {
      setDownloadingAsr(false);
    }
  };

  const handleCancelDownload = async () => {
    try {
      await api.cancelAiTask();
    } catch (err) {
      setAsrDownloadError(errorText(err));
    }
  };

  const sidecarBusy = Boolean(runtime?.busy || storageInfo?.sidecarBusy);
  const releaseDisabled =
    releasing || downloadingAsr || sidecarBusy || sep.modelBusy || sep.running;

  const handleReleaseModels = async () => {
    setReleasing(true);
    setReleaseMsg(null);
    setReleaseError(null);
    try {
      const res = await api.releaseAiModels();
      await refreshModels();
      await refreshRuntime();
      const msg = res?.released === true ? '已释放已加载的识别与分离模型内存' : '模型释放指令已执行';
      setReleaseMsg(msg);
      pushToast('info', msg);
    } catch (err) {
      setReleaseError(errorText(err));
      await refreshRuntime();
    } finally {
      setReleasing(false);
    }
  };

  const modelsDir = storageInfo?.modelsDir?.trim() || '';
  const hasModelOption = models.some((m) => m.id === modelId);

  return (
    <div className="es-ai5-panel">
      <div className="es-field">
        <span className="es-field-label">人声分离引擎（BandIt v2）</span>
        <p className="es-hint">
          本地 ONNX 推理（DirectML GPU 加速优先，自动回退纯 CPU），不用声道差或滤波冒充分离。
          权重不随安装包分发，首次使用需下载（约 77 MB，许可 CC BY-SA 4.0）或导入本地文件。
        </p>
        <div className="es-row">
          <span
            id="es-set-sep-status"
            className={`es-badge ${sep.modelStatus?.downloaded ? 'is-on' : 'is-warn'}`}
          >
            {sep.modelStatus?.downloaded ? '模型已就绪（SHA-256 通过）' : '模型未下载'}
          </span>
          <button
            type="button"
            id="es-set-btn-dl-sep-model"
            className="es-button"
            disabled={sep.modelBusy}
            onClick={() => void sep.downloadModel()}
          >
            <Download size={14} /> 下载 / 校验模型
          </button>
        </div>
        {sep.modelMessage && <p className="es-hint">{sep.modelMessage}</p>}
      </div>

      <div className="es-field">
        <span className="es-field-label">运行设备与步进</span>
        <div className="es-row">
          <select
            id="es-set-sep-provider"
            className="es-select"
            aria-label="设置分离运行设备"
            value={providerPref}
            onChange={(e) =>
              setSeparationPrefs({ provider: e.target.value as AudioSeparationPrefs['provider'] })
            }
          >
            <option value="auto">自动（DirectML 优先，失败回退 CPU）</option>
            <option value="dml">强制 DirectML</option>
            <option value="cpu">纯 CPU 模式</option>
          </select>
          <select
            id="es-set-sep-hop"
            className="es-select"
            aria-label="设置分离步进"
            value={hopPref}
            onChange={(e) => setSeparationPrefs({ hopSec: Number(e.target.value) })}
          >
            <option value={4}>步进 4s（默认 · 快，听评验证）</option>
            <option value={2}>步进 2s（均衡）</option>
            <option value={1}>步进 1s（官方高精度 · 慢约 3 倍）</option>
          </select>
        </div>
        <p className="es-hint">
          实测参考（AMD Radeon 780M）：DirectML + 步进 4s 推理接近实时（会话首次初始化约 25 秒，同次运行内复用会话 0 秒重载）；纯 CPU + 步进 4s 慢于实时。
          分离按所选区间执行（53 分钟整片不建议一次分离）。
        </p>
      </div>

      <div className="es-field">
        <div className="es-row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
          <span className="es-field-label" style={{ marginBottom: 0 }}>
            字幕识别模型管理（Whisper）
          </span>
          <button
            type="button"
            className="es-button es-button-sm"
            disabled={modelsLoading}
            onClick={() => void refreshModels()}
          >
            <RefreshCw size={14} /> {modelsLoading ? '刷新中…' : '刷新模型状态'}
          </button>
        </div>

        {modelsError && <div className="es-storage-alert-error">读取识别模型列表失败：{modelsError}</div>}

        {models.map((m) => (
          <div key={m.id} className="es-storage-model-card">
            <div>
              <div style={{ fontSize: 13 }}>
                {m.label || m.id}
                {m.id === modelId ? '（当前默认）' : ''}
              </div>
              <div className="es-hint" style={{ marginTop: 2 }}>
                档位 {m.id} · 约 {m.approxMb} MB
              </div>
            </div>
            <div className="es-storage-model-badges">
              <span className={`es-badge${m.downloaded ? ' is-on' : ' is-warn'}`}>
                {m.downloaded ? '已下载' : '未下载'}
              </span>
              <span className={`es-badge${m.loaded ? ' is-on' : ''}`}>
                {m.loaded ? '已加载到内存' : '未加载'}
              </span>
            </div>
          </div>
        ))}

        <div className="es-row" style={{ marginTop: 10, flexWrap: 'wrap' }}>
          <label style={{ fontSize: 12 }}>
            默认识别模型{' '}
            <select
              id="es-asr-default-model"
              className="es-select"
              disabled={asrSaving || downloadingAsr}
              value={modelId}
              onChange={(e) => void saveAsrPrefs({ model: e.target.value })}
            >
              {!hasModelOption && <option value={modelId}>{modelId}</option>}
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label || m.id}（约 {m.approxMb} MB{m.downloaded ? '，已下载' : ''}）
                </option>
              ))}
            </select>
          </label>
          <label style={{ fontSize: 12 }}>
            默认识别语言{' '}
            <select
              id="es-asr-language"
              className="es-select"
              disabled={asrSaving}
              value={language}
              onChange={(e) => void saveAsrPrefs({ language: e.target.value })}
            >
              <option value="auto">自动检测（auto）</option>
              <option value="en">英语（en）</option>
              <option value="zh">中文（zh）</option>
            </select>
          </label>
        </div>
        <p className="es-hint">
          默认模型与语言对之后新发起且未单独指定模型的字幕识别生效；已有字幕不会自动重识别。
        </p>
        {asrSaveError && <div className="es-storage-alert-error">保存识别偏好失败：{asrSaveError}</div>}

        <div className="es-row" style={{ marginTop: 10, flexWrap: 'wrap' }}>
          <label style={{ fontSize: 12 }}>
            模型下载源{' '}
            <select
              id="es-asr-mirror"
              className="es-select"
              disabled={asrSaving || downloadingAsr}
              value={ASR_MIRRORS.some((m) => m.value === mirrorPref) ? mirrorPref : 'custom'}
              onChange={(e) => {
                if (e.target.value === 'custom') setMirrorSelectCustom(true);
                else {
                  setMirrorSelectCustom(false);
                  void saveAsrPrefs({ mirror: e.target.value });
                }
              }}
            >
              {ASR_MIRRORS.map((m) => (
                <option key={m.value} value={m.value}>{m.label}</option>
              ))}
              <option value="custom">自定义 HTTPS 主机…</option>
            </select>
          </label>
          {(!ASR_MIRRORS.some((m) => m.value === mirrorPref) || mirrorSelectCustom) && (
            <input
              id="es-asr-mirror-custom"
              className="es-input"
              style={{ minWidth: 210 }}
              placeholder="https://hf-mirror.com"
              disabled={asrSaving || downloadingAsr}
              defaultValue={mirrorPref}
              onBlur={(e) => {
                const v = e.target.value.trim().replace(/\/+$/, '');
                if (v.startsWith('https://') && !v.slice(8).includes('/')) {
                  void saveAsrPrefs({ mirror: v });
                  setMirrorSelectCustom(false);
                } else {
                  setAsrSaveError('下载源必须为纯 HTTPS 主机名（例如 https://hf-mirror.com）');
                }
              }}
            />
          )}
          {ASR_MIRRORS.some((m) => m.value === mirrorPref) && !mirrorSelectCustom && (
            <button
              type="button"
              className="es-button es-button-sm"
              disabled={asrSaving || downloadingAsr}
              onClick={() => setMirrorSelectCustom(true)}
            >
              自定义源
            </button>
          )}
        </div>
        <p className="es-hint">
          遇到 429 限流可切换下载源；已下载的分片会自动断点续传。若国内镜像与官方源均不可达，可从
          ModelScope 的 Systran/faster-whisper-large-v3 手工下载 model.bin 放入模型目录。
        </p>

        <div className="es-row" style={{ marginTop: 10, flexWrap: 'wrap', gap: 12 }}>
          <label style={{ fontSize: 12 }}>
            推理设备{' '}
            <select
              id="es-asr-device"
              className="es-select"
              disabled={asrSaving}
              value={devicePref}
              onChange={(e) => void saveAsrPrefs({ device: e.target.value })}
            >
              <option value="auto">自动（检测有 CUDA 用 GPU，否则 CPU）</option>
              <option value="cpu">CPU（int8，无 NVIDIA 显卡环境）</option>
              <option value="cuda">CUDA GPU（强制，无 CUDA 时明确报错不降级）</option>
            </select>
          </label>
          <label style={{ fontSize: 12 }}>
            Beam Size{' '}
            <select
              id="es-asr-beam"
              className="es-select"
              disabled={asrSaving}
              value={beamPref}
              onChange={(e) => void saveAsrPrefs({ beamSize: Number(e.target.value) })}
            >
              <option value={5}>5（默认，精度优先）</option>
              <option value={3}>3（均衡）</option>
              <option value={1}>1（最快贪心解码）</option>
            </select>
          </label>
        </div>
        <p className="es-hint">
          纯 CPU 环境运行 large-v3 计算量较大，界面会显示真实阶段与进度；所有模型严格按所选档位加载，绝不静默降级为小模型。
        </p>

        <div className="es-row" style={{ marginTop: 10 }}>
          <button
            type="button"
            id="es-btn-download-asr-model"
            className="es-button"
            disabled={downloadingAsr || asrSaving || sidecarBusy || !modelId.trim()}
            onClick={() => void handleDownloadAsr()}
          >
            <Download size={14} /> 下载 / 补全所选识别模型
          </button>
          {downloadingAsr && (
            <button
              type="button"
              id="es-btn-cancel-asr-download"
              className="es-button"
              onClick={() => void handleCancelDownload()}
            >
              取消
            </button>
          )}
        </div>
        {downloadingAsr && asrDownloadHint && (
          <p className="es-hint">{asrDownloadHint}</p>
        )}
        {downloadingAsr && (
          <p className="es-hint">正在下载/校验模型…（真实下载可能需要数分钟，可点取消）</p>
        )}
        {sidecarBusy && !downloadingAsr && (
          <p className="es-hint">当前有 AI 任务正在运行，需等待完成或取消后才能下载新模型。</p>
        )}
        {asrDownloadError && <div className="es-storage-alert-error">模型下载失败：{asrDownloadError}</div>}
        {asrDownloadMsg && <div className="es-storage-alert-ok">{asrDownloadMsg}</div>}
      </div>

      <div className="es-field">
        <span className="es-field-label">模型内存释放与缓存位置</span>
        <div className="es-row">
          <button
            type="button"
            id="es-btn-release-ai-models"
            className="es-button"
            disabled={releaseDisabled}
            onClick={() => void handleReleaseModels()}
          >
            <MemoryStick size={14} /> {releasing ? '正在释放…' : '释放已加载模型内存'}
          </button>
        </div>
        {releaseDisabled && (
          <p className="es-hint">
            {releasing
              ? '正在释放模型内存…'
              : sidecarBusy
                ? 'AI 任务正在运行中，请先取消或完成后再释放模型内存（不会强行中断运行中的任务）'
                : '分离或模型下载任务进行中，请稍后再释放'}
          </p>
        )}
        {releaseError && <div className="es-storage-alert-error">释放失败：{releaseError}</div>}
        {releaseMsg && <div className="es-storage-alert-ok">{releaseMsg}</div>}

        <div className="es-storage-summary" style={{ marginTop: 12 }}>
          <span className="es-storage-wrap-text">
            模型缓存目录：{modelsDir || '默认位于应用数据目录 models/ 下（读取详细路径后可在此打开）'}
          </span>
          {storageInfo?.modelsBytes != null && (
            <span>占用空间：{formatBytes(storageInfo.modelsBytes)}</span>
          )}
        </div>
        <div className="es-row" style={{ marginTop: 6 }}>
          <button
            type="button"
            className="es-button es-button-sm"
            disabled={!modelsDir}
            onClick={() => void api.openInExplorer(modelsDir).catch((e) => pushToast('error', errorText(e)))}
          >
            <FolderOpen size={14} /> 打开模型目录
          </button>
        </div>
      </div>

      <div className="es-field">
        <span className="es-field-label">
          <Palette size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
          AI 主题服务配置
        </span>
        <p className="es-hint">
          AI 主题设计使用 BYOK 模式配置 OpenAI 兼容接口与模型，密钥仅保存在 Windows 凭据管理器。
        </p>
        <div className="es-row" style={{ marginTop: 8 }}>
          <button
            type="button"
            id="es-btn-open-theme-ai-config"
            className="es-button"
            onClick={() => useAppStore.getState().openThemeStudio()}
          >
            <Sparkles size={14} /> 打开 AI 主题工作室配置
          </button>
        </div>
      </div>

      <div className="es-field">
        <span className="es-field-label">许可与署名（CC BY-SA 4.0）</span>
        <p className="es-hint es-sep-attribution">{sep.modelStatus?.attribution}</p>
        <div className="es-row">
          <button
            type="button"
            id="es-btn-open-bandit-license"
            className="es-button es-button-sm"
            onClick={() =>
              void api.openExternalUrl('https://creativecommons.org/licenses/by-sa/4.0/')
            }
          >
            <ExternalLink size={13} /> CC BY-SA 4.0 许可证
          </button>
          <button
            type="button"
            id="es-btn-open-bandit-repo"
            className="es-button es-button-sm"
            onClick={() =>
              void api.openExternalUrl('https://huggingface.co/gagni/bandit-v2-speech-onnx')
            }
          >
            <ExternalLink size={13} /> 权重来源与模型卡
          </button>
        </div>
      </div>

      <div className="es-field">
        <span className="es-field-label">
          <Cpu size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
          AI 运行时
        </span>
        <p className="es-hint">
          {runtime?.available
            ? `可用（Python: ${runtime.pythonPath ?? '-'}，sidecar 运行中：${runtime.sidecarRunning ? '是' : '否'}）`
            : '未检测到 Python sidecar 运行时'}
        </p>
      </div>
    </div>
  );
}
