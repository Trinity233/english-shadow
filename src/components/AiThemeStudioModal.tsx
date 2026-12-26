import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  Check,
  Copy,
  Download,
  Palette,
  Pencil,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import {
  applyTheme,
  builtinThemes,
  findTheme,
  themeFamilies,
  type ThemeFile,
} from '../theme/themeEngine';
import type { ThemeAiConnectionResult } from '../types';
import {
  OFFLINE_THEME_PRESETS,
  buildOfflinePresetTheme,
  currentResolvedTheme,
  diffThemeTokenSummary,
  formatValidationErrors,
  strictValidateTheme,
} from '../modules/themeStudioModel';
import '../styles/theme-studio.css';

type CandidateOrigin = 'ai' | 'offline' | 'import' | 'builtin' | 'library' | 'history' | null;

const PROVIDER_PRESETS: Record<string, { label: string; endpoint: string; model?: string }> = {
  'openai-compatible': { label: 'OpenAI 兼容自定义', endpoint: '' },
  deepseek: { label: 'DeepSeek', endpoint: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  qwen: {
    label: '通义千问（兼容模式）',
    endpoint: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus',
  },
  'local-ollama': { label: '本地 Ollama 兼容（免密钥）', endpoint: 'http://127.0.0.1:11434/v1', model: 'llama3.2' },
};

function isLocalEndpoint(ep: string): boolean {
  return /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/i.test(ep.trim());
}

function originLabel(origin: CandidateOrigin): string {
  switch (origin) {
    case 'ai':
      return '云端 AI 生成结果';
    case 'offline':
      return '本地预设生成（非 AI）';
    case 'import':
      return '外部文件导入（已通过本地安全校验）';
    case 'builtin':
      return '内置主题预览';
    case 'library':
      return '自定义主题预览';
    case 'history':
      return '历史版本预览';
    default:
      return '';
  }
}

/** 动态绘制确定性示意波形（颜色全部来自传入主题令牌，非用户真实项目音频）。 */
function WavePreviewCanvas({ theme }: { theme: ThemeFile }) {
  const ref = useRef<HTMLCanvasElement | null>(null);
  const wave = theme.designTokens.colors.waveformColors ?? {};

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const w = canvas.width;
    const h = canvas.height;
    ctx.fillStyle = wave.background || theme.designTokens.colors.secondaryBackground;
    ctx.fillRect(0, 0, w, h);

    // 网格线
    ctx.strokeStyle = wave.gridLine || theme.designTokens.colors.borderColor;
    ctx.lineWidth = 1;
    for (let gx = 0; gx <= w; gx += 52) {
      ctx.beginPath();
      ctx.moveTo(gx + 0.5, 0);
      ctx.lineTo(gx + 0.5, h);
      ctx.stroke();
    }

    // 确定性包络柱条
    const bars = 76;
    const barW = w / bars;
    for (let i = 0; i < bars; i += 1) {
      const seed = Math.abs(Math.sin((i + 1) * 12.9898 + 4.1) * 43758.5453);
      const frac = seed - Math.floor(seed);
      const barH = Math.max(4, (0.18 + frac * 0.78) * (h - 18));
      ctx.fillStyle = i >= 12 && i <= 36 ? wave.originalVoice || theme.designTokens.colors.accentColor : wave.backgroundTrack || theme.designTokens.colors.secondaryText;
      ctx.fillRect(i * barW + 1, (h - barH) / 2, Math.max(2, barW - 2), barH);
    }

    // 播放头
    ctx.fillStyle = wave.playhead || theme.designTokens.colors.errorColor;
    ctx.fillRect(Math.floor(w * 0.36), 0, 2, h);
  }, [theme, wave.background, wave.backgroundTrack, wave.gridLine, wave.originalVoice, wave.playhead]);

  return <canvas ref={ref} className="es-ts-canvas" width={560} height={96} aria-label="预览波形示意" />;
}

/** 预览卡片内部切片：使用软件真实类名与真实组件标签（fieldset disabled 防止误触真实业务）。 */
function PreviewSlice({ theme }: { theme: ThemeFile }) {
  const sampleWords = ['I\'ll', 'give', 'you', 'the', 'defense', 'you', 'deserve.'];
  return (
    <div className="es-ts-preview-scope">
      <fieldset className="es-ts-preview-fieldset" disabled>
        <div className="es-ts-mock-topbar">
          <button type="button" className="es-button">逐句循环</button>
          <button type="button" className="es-button es-button-primary">开始跟读</button>
          <input className="es-input" readOnly value="示例文本（非用户字幕）" />
        </div>

        <div className="es-ts-mock-player">
          <div className="es-ts-mock-screen">
            播放器画面占位区（播放器风格：{String(theme.designTokens.regions?.videoPlayerStyle ?? 'flat')}）
          </div>
        </div>

        <div className="es-ts-wave-wrap">
          <WavePreviewCanvas theme={theme} />
          <div className="es-ts-wave-note">
            <span>预览波形示意（颜色取自主题令牌，非用户项目波形）</span>
            <span>时间轴 10px 标尺</span>
          </div>
        </div>

        <div className="es-ts-wave-wrap">
          <div className="es-ts-mock-timeline-ruler">
            <span>00:00</span>
            <span>00:10</span>
            <span>00:20</span>
            <span>00:30</span>
          </div>
          <div className="es-ts-mock-track">
            <div className="es-ts-mock-clip" />
            <div className="es-ts-mock-playhead" />
          </div>
        </div>

        <div className="es-ts-mock-subs">
          <div className="es-sub-item">
            <div className="es-sub-item-head">
              <span className="es-sub-time">00:12.40 → 00:15.80</span>
            </div>
            <p className="es-sub-text">You should know your rights under the agreement.</p>
          </div>
          <div className="es-sub-item is-active">
            <div className="es-sub-item-head">
              <span className="es-sub-time">00:16.00 → 00:19.20 · 当前高亮行</span>
            </div>
            <p className="es-sub-text">
              {sampleWords.map((word, idx) => (
                <span key={word + idx} className={`es-sub-word${idx === 2 ? ' is-current-word' : ''}`}>
                  {word}
                  {idx < sampleWords.length - 1 ? ' ' : ''}
                </span>
              ))}
            </p>
          </div>
        </div>
      </fieldset>
    </div>
  );
}

/** AI 主题设计工作室主模态框（由 App.tsx 常驻挂载，未打开时返回 null）。 */
export function AiThemeStudioModal() {
  const themeStudioOpen = useAppStore((s) => s.themeStudioOpen);
  const closeThemeStudio = useAppStore((s) => s.closeThemeStudio);
  const reapplyCommittedAppearance = useAppStore((s) => s.reapplyCommittedAppearance);
  const appearance = useAppStore((s) => s.appearance);
  const setAppearance = useAppStore((s) => s.setAppearance);
  const pushToast = useAppStore((s) => s.pushToast);

  // BYOK 配置表单状态
  const [provider, setProvider] = useState('openai-compatible');
  const [endpoint, setEndpoint] = useState('');
  const [model, setModel] = useState('');
  const [timeoutSec, setTimeoutSec] = useState(60);
  const [keyInput, setKeyInput] = useState('');
  const [hasKey, setHasKey] = useState(false);
  const [keyMask, setKeyMask] = useState<string | null>(null);
  const [configOpen, setConfigOpen] = useState(true);

  // 连接测试状态
  const [testResult, setTestResult] = useState<ThemeAiConnectionResult | null>(null);
  const [connStatus, setConnStatus] = useState<'untested' | 'ok' | 'fail'>('untested');
  const [confirmDeleteKey, setConfirmDeleteKey] = useState(false);

  // 生成与预览状态
  const [description, setDescription] = useState('');
  const [offlinePresetKey, setOfflinePresetKey] = useState(OFFLINE_THEME_PRESETS[0].key);
  const [baseTheme, setBaseTheme] = useState<ThemeFile>(() => currentResolvedTheme(appearance));
  const [candidateTheme, setCandidateTheme] = useState<ThemeFile | null>(null);
  const [candidateOrigin, setCandidateOrigin] = useState<CandidateOrigin>(null);
  const [candidateMeta, setCandidateMeta] = useState<{ model: string; elapsedMs: number; attempts: number } | null>(null);
  const [compareMode, setCompareMode] = useState<'side-by-side' | 'candidate-only'>('side-by-side');
  const [workspacePreview, setWorkspacePreview] = useState(false);

  // 主题库状态
  const [customThemes, setCustomThemes] = useState<ThemeFile[]>([]);
  const [historyThemes, setHistoryThemes] = useState<ThemeFile[]>([]);
  const [selectedExportTheme, setSelectedExportTheme] = useState<ThemeFile | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeIsError, setNoticeIsError] = useState(false);

  const cardRefL = useRef<HTMLDivElement | null>(null);
  const cardRefR = useRef<HTMLDivElement | null>(null);
  const workspaceActiveRef = useRef(false);

  const reportNotice = useCallback((text: string | null, isError = false) => {
    setNotice(text);
    setNoticeIsError(isError);
  }, []);

  const applyConfigToState = useCallback((raw: Record<string, unknown>) => {
    setProvider(typeof raw.provider === 'string' && raw.provider ? raw.provider : 'openai-compatible');
    setEndpoint(typeof raw.endpoint === 'string' ? raw.endpoint : '');
    setModel(typeof raw.model === 'string' ? raw.model : '');
    setTimeoutSec(typeof raw.timeoutSec === 'number' && Number.isFinite(raw.timeoutSec) ? raw.timeoutSec : 60);
    setHasKey(raw.hasKey === true);
    setKeyMask(typeof raw.keyMask === 'string' ? raw.keyMask : null);
  }, []);

  const refreshLibrary = useCallback(async () => {
    try {
      const res = await api.themeListLibrary();
      setCustomThemes(res.custom ?? []);
      setHistoryThemes(res.history ?? []);
    } catch (err) {
      reportNotice(`读取主题库失败：${errorText(err)}`, true);
    }
  }, [reportNotice]);

  // 打开弹窗时初始化配置、主题库与基线主题
  useEffect(() => {
    if (!themeStudioOpen) return;
    setBaseTheme(currentResolvedTheme(useAppStore.getState().appearance));
    setCandidateTheme(null);
    setCandidateOrigin(null);
    setCandidateMeta(null);
    setSelectedExportTheme(null);
    setWorkspacePreview(false);
    workspaceActiveRef.current = false;
    reportNotice(null);
    setRenamingId(null);
    setConfirmDeleteId(null);
    setConfirmDeleteKey(false);
    void api
      .themeAiGetConfig()
      .then(applyConfigToState)
      .catch((err) => reportNotice(`读取 AI 配置失败：${errorText(err)}`, true));
    void refreshLibrary();
  }, [themeStudioOpen, applyConfigToState, refreshLibrary, reportNotice]);

  // 整个工作区预览（不写入 settings.json）同步与恢复
  useEffect(() => {
    if (workspacePreview && candidateTheme) {
      applyTheme(candidateTheme, document.documentElement);
      workspaceActiveRef.current = true;
    } else if (workspaceActiveRef.current) {
      reapplyCommittedAppearance();
      workspaceActiveRef.current = false;
    }
  }, [workspacePreview, candidateTheme, reapplyCommittedAppearance]);

  // 卸载兜底：若工作区预览仍开启则恢复已提交主题
  useEffect(() => {
    return () => {
      if (workspaceActiveRef.current) {
        reapplyCommittedAppearance();
        workspaceActiveRef.current = false;
      }
    };
  }, [reapplyCommittedAppearance]);

  // 双栏隔离预览卡片：把各自主题令牌注入各自容器 DOM 节点
  useLayoutEffect(() => {
    if (!candidateTheme) return;
    if (cardRefL.current) applyTheme(baseTheme, cardRefL.current);
    if (cardRefR.current) applyTheme(candidateTheme, cardRefR.current);
  }, [candidateTheme, baseTheme, compareMode]);

  const handleClose = useCallback(() => {
    if (workspaceActiveRef.current) {
      workspaceActiveRef.current = false;
      reapplyCommittedAppearance();
    }
    setWorkspacePreview(false);
    setCandidateTheme(null);
    setCandidateOrigin(null);
    setKeyInput('');
    closeThemeStudio();
  }, [closeThemeStudio, reapplyCommittedAppearance]);

  useEffect(() => {
    if (!themeStudioOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') handleClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [themeStudioOpen, handleClose]);

  if (!themeStudioOpen) return null;

  // ---------------- BYOK 配置处理 ----------------

  const handleProviderChange = (nextProvider: string) => {
    const knownEndpoints = Object.values(PROVIDER_PRESETS).map((p) => p.endpoint);
    const oldPreset = PROVIDER_PRESETS[provider];
    const newPreset = PROVIDER_PRESETS[nextProvider];
    setProvider(nextProvider);
    if (!newPreset) return;
    if (!endpoint.trim() || knownEndpoints.includes(endpoint.trim()) || endpoint.trim() === oldPreset?.endpoint) {
      setEndpoint(newPreset.endpoint);
    }
    if (!model.trim() && newPreset.model) {
      setModel(newPreset.model);
    }
  };

  const handleSaveConfig = async () => {
    setBusy('save-config');
    try {
      const updated = await api.themeAiSaveConfig({
        provider,
        endpoint: endpoint.trim(),
        model: model.trim(),
        timeoutSec: Number(timeoutSec) || 60,
        apiKey: keyInput.trim() ? keyInput.trim() : null,
      });
      applyConfigToState(updated);
      setKeyInput('');
      setConnStatus('untested');
      setTestResult(null);
      reportNotice('AI 服务配置已保存；API Key（若有填写）已加密存入 Windows 凭据管理器。');
      pushToast('info', 'AI 服务配置已保存');
    } catch (err) {
      reportNotice(`保存配置失败：${errorText(err)}`, true);
    } finally {
      setBusy(null);
    }
  };

  /** 测试/生成前若用户刚改了配置或密钥输入框，先落盘确保测试的是当前填写的参数。 */
  const ensureConfigSaved = async () => {
    const updated = await api.themeAiSaveConfig({
      provider,
      endpoint: endpoint.trim(),
      model: model.trim(),
      timeoutSec: Number(timeoutSec) || 60,
      apiKey: keyInput.trim() ? keyInput.trim() : null,
    });
    applyConfigToState(updated);
    setKeyInput('');
  };

  const handleTestConnection = async () => {
    setBusy('test');
    reportNotice(null);
    try {
      const hadNewKey = Boolean(keyInput.trim());
      await ensureConfigSaved();
      const res = await api.themeAiTestConnection();
      setTestResult(res);
      setConnStatus(res.ok ? 'ok' : 'fail');
      if (hadNewKey && res.ok) {
        reportNotice('已先保存新密钥并完成真实连接测试，连接正常。');
      }
    } catch (err) {
      setTestResult({ ok: false, message: errorText(err) });
      setConnStatus('fail');
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteKey = async () => {
    setBusy('delete-key');
    try {
      const updated = await api.themeAiDeleteKey();
      applyConfigToState(updated);
      setKeyInput('');
      setConfirmDeleteKey(false);
      setTestResult(null);
      setConnStatus('untested');
      reportNotice('API Key 已从 Windows 凭据管理器删除。');
    } catch (err) {
      reportNotice(`删除密钥失败：${errorText(err)}`, true);
    } finally {
      setBusy(null);
    }
  };

  // ---------------- 生成与预览处理 ----------------

  const handleAiGenerate = async () => {
    const desc = description.trim();
    if (!desc) {
      reportNotice('请先在上方文本框输入主题描述，再点击「AI 生成主题」。', true);
      return;
    }
    const effectiveEndpoint = endpoint.trim();
    if (!hasKey && !keyInput.trim() && !isLocalEndpoint(effectiveEndpoint)) {
      const msg = '尚未保存 API Key，请先填写并保存密钥；或点击下方「本地预设生成（不调用云端 AI）」离线体验。';
      reportNotice(msg, true);
      pushToast('error', msg);
      return;
    }
    setBusy('generate');
    reportNotice('正在请求你配置的大模型生成主题，本地会自动合并缺失令牌并进行严格安全校验…');
    try {
      await ensureConfigSaved();
      const res = await api.themeAiGenerate(desc, baseTheme);
      const check = strictValidateTheme(res.theme);
      if (!check.ok) {
        reportNotice(`云端返回的主题未通过本地二次安全校验，已拒绝预览：\n${formatValidationErrors(check.errors)}`, true);
        return;
      }
      setCandidateTheme(res.theme);
      setCandidateOrigin('ai');
      setCandidateMeta({ model: res.model, elapsedMs: res.elapsedMs, attempts: res.attempts });
      setSelectedExportTheme(null);
      reportNotice(`AI 生成成功（模型 ${res.model}，耗时 ${(res.elapsedMs / 1000).toFixed(1)} 秒，尝试 ${res.attempts} 次）。请预览确认后再点击「确认应用主题」。`);
    } catch (err) {
      reportNotice(`AI 生成失败：${errorText(err)}`, true);
      pushToast('error', `AI 生成失败：${errorText(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const handleOfflineGenerate = () => {
    try {
      const next = buildOfflinePresetTheme(offlinePresetKey, baseTheme);
      const check = strictValidateTheme(next);
      if (!check.ok) {
        reportNotice(`本地预设生成结果未通过校验：${formatValidationErrors(check.errors)}`, true);
        return;
      }
      setCandidateTheme(next);
      setCandidateOrigin('offline');
      setCandidateMeta(null);
      setSelectedExportTheme(null);
      reportNotice('本地预设已生成（未调用云端 AI，不是大模型输出）。请在下方预览并决定是否确认应用。');
    } catch (err) {
      reportNotice(`本地预设生成失败：${errorText(err)}`, true);
    }
  };

  const showCandidatePreview = (theme: ThemeFile, origin: CandidateOrigin) => {
    const check = strictValidateTheme(theme);
    if (!check.ok) {
      reportNotice(`该主题未通过本地安全校验，已拒绝预览：\n${formatValidationErrors(check.errors)}`, true);
      return;
    }
    setCandidateTheme(JSON.parse(JSON.stringify(theme)) as ThemeFile);
    setCandidateOrigin(origin);
    setCandidateMeta(null);
    reportNotice('已进入预览模式。确认无误后点击「确认应用主题」才会正式生效并保存。');
  };

  const handleCancelPreview = () => {
    setCandidateTheme(null);
    setCandidateOrigin(null);
    setCandidateMeta(null);
    setWorkspacePreview(false);
    workspaceActiveRef.current = false;
    reapplyCommittedAppearance();
    reportNotice('已取消预览，软件已恢复为当前已保存主题。');
  };

  // ---------------- 确认应用（含自动备份、入库、重启恢复） ----------------

  const isBuiltinTheme = (theme: ThemeFile) => findTheme(theme.themeId) !== null && theme.themeId === findTheme(theme.themeId)?.themeId;

  const applyConfirmedTheme = async (theme: ThemeFile, builtinFlag: boolean) => {
    const effectiveBuiltin = builtinFlag || isBuiltinTheme(theme);
    const check = strictValidateTheme(theme);
    if (!check.ok) {
      reportNotice(`主题未通过本地安全校验，拒绝应用：\n${formatValidationErrors(check.errors)}`, true);
      return;
    }
    setBusy('apply');
    reportNotice('正在应用主题并自动备份当前主题到历史…');
    try {
      const prevAppearance = useAppStore.getState().appearance;
      const previousTheme = currentResolvedTheme(prevAppearance);
      let appliedTheme: ThemeFile = theme;

      if (effectiveBuiltin) {
        await api.themeCommitApply(previousTheme, theme);
        const fam = themeFamilies().find((f) => f.light === theme.themeId || f.dark === theme.themeId)?.family ?? 'default';
        await setAppearance({ themeId: theme.themeId, themeFamily: fam, followSystem: false, customTheme: null });
        appliedTheme = theme;
      } else {
        // 自定义/AI 主题先入库 themes/custom，保证重启后 customTheme 快照与自定义库都在
        const saved = await api.themeSaveCustom(theme, true);
        const savedCheck = strictValidateTheme(saved);
        if (!savedCheck.ok) {
          throw new Error(`保存后的主题校验失败：${formatValidationErrors(savedCheck.errors)}`);
        }
        await api.themeCommitApply(previousTheme, saved);
        await setAppearance({
          themeId: saved.themeId,
          themeFamily: prevAppearance.themeFamily || 'default',
          followSystem: false,
          customTheme: saved,
        });
        appliedTheme = saved;
      }

      setCandidateTheme(null);
      setCandidateOrigin(null);
      setCandidateMeta(null);
      setWorkspacePreview(false);
      workspaceActiveRef.current = false;
      setSelectedExportTheme(null);
      setBaseTheme(appliedTheme);
      await refreshLibrary();
      reportNotice(`主题「${appliedTheme.name}」已应用并保存，重启后仍保持。若包含布局建议，请在弹出的确认框中选择是否采用。`);
      pushToast('info', '主题已应用并保存，可随时恢复上一主题');
    } catch (err) {
      reportNotice(`应用主题失败：${errorText(err)}`, true);
      pushToast('error', `应用主题失败：${errorText(err)}`);
    } finally {
      setBusy(null);
    }
  };

  // ---------------- 导入导出与库管理 ----------------

  const handleImport = async () => {
    setBusy('import');
    try {
      const picked = await api.themePickAndImport();
      if (!picked) {
        reportNotice('已取消导入。');
        return;
      }
      const check = strictValidateTheme(picked);
      if (!check.ok) {
        reportNotice(`导入文件未通过前端二次安全校验，已拒绝：\n${formatValidationErrors(check.errors)}`, true);
        return;
      }
      setCandidateTheme(picked);
      setCandidateOrigin('import');
      setCandidateMeta(null);
      setSelectedExportTheme(picked);
      reportNotice(`导入成功「${picked.name}」：已通过本地安全校验，请先预览确认（尚未自动应用或覆盖任何现有主题）。`);
      pushToast('info', '主题导入成功，请预览确认');
    } catch (err) {
      reportNotice(`导入被拒绝：${errorText(err)}`, true);
      pushToast('error', `导入被拒绝：${errorText(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const exportTarget = selectedExportTheme ?? candidateTheme ?? currentResolvedTheme(appearance);

  const exportSpecificTheme = async (target: ThemeFile) => {
    setBusy('export');
    try {
      const path = await api.themeExportFile(target, target.name);
      if (path) {
        reportNotice(`主题已导出到：${path}（分享此 .esh-theme.json 文件即可，文件不含 API Key）。`);
        pushToast('info', '主题已导出');
      } else {
        reportNotice('已取消导出。');
      }
    } catch (err) {
      reportNotice(`导出失败：${errorText(err)}`, true);
    } finally {
      setBusy(null);
    }
  };

  const handleExport = () => exportSpecificTheme(exportTarget);

  const handleCopyBuiltin = async (theme: ThemeFile) => {
    try {
      const copy: ThemeFile = JSON.parse(JSON.stringify(theme));
      copy.name = `${theme.name} 副本`.slice(0, 64);
      copy.themeId = `${theme.themeId}-my`.slice(0, 64);
      copy.author = 'user';
      const saved = await api.themeSaveCustom(copy, false);
      await refreshLibrary();
      showCandidatePreview(saved, 'library');
      reportNotice(`已复制为自定义主题「${saved.name}」并加入自定义主题库。`);
    } catch (err) {
      reportNotice(`复制主题失败：${errorText(err)}`, true);
    }
  };

  const handleCopyCustom = async (theme: ThemeFile) => {
    try {
      const saved = await api.themeCopyCustom(theme.themeId);
      await refreshLibrary();
      showCandidatePreview(saved, 'library');
      reportNotice(`已复制为「${saved.name}」。`);
    } catch (err) {
      reportNotice(`复制失败：${errorText(err)}`, true);
    }
  };

  const handleRenameCommit = async (theme: ThemeFile) => {
    try {
      const updated = await api.themeRenameCustom(theme.themeId, renameValue);
      setRenamingId(null);
      setRenameValue('');
      await refreshLibrary();
      // 若重命名的正是当前生效的自定义主题，同步 appearance.customTheme 快照名称（themeId 不变）
      if (!appearance.followSystem && appearance.customTheme?.themeId === updated.themeId) {
        await setAppearance({ customTheme: updated, themeId: updated.themeId });
      }
      reportNotice(`主题已重命名为「${updated.name}」（themeId 保持不变）。`);
    } catch (err) {
      reportNotice(`重命名失败：${errorText(err)}`, true);
    }
  };

  const handleDeleteCustom = async (theme: ThemeFile) => {
    try {
      await api.themeDeleteCustom(theme.themeId);
      setConfirmDeleteId(null);
      if (selectedExportTheme?.themeId === theme.themeId) setSelectedExportTheme(null);
      await refreshLibrary();
      reportNotice(`自定义主题「${theme.name}」已移入磁盘归档目录（themes/deleted）保留，可手动找回。`);
    } catch (err) {
      setConfirmDeleteId(null);
      reportNotice(`删除失败：${errorText(err)}`, true);
    }
  };

  const handleRestoreDefault = async () => {
    const def = findTheme('default-light') ?? builtinThemes()[0];
    await applyConfirmedTheme(def, true);
  };

  const diffLines = candidateTheme ? diffThemeTokenSummary(baseTheme, candidateTheme) : [];
  const modeBadgeText = candidateTheme
    ? candidateOrigin === 'ai'
      ? '云端 AI 生成 · 正在预览'
      : `${originLabel(candidateOrigin)} · 正在预览`
    : '当前未在预览新主题';

  const renderBuiltinRow = (t: ThemeFile) => (
    <div key={t.themeId} className={`es-ts-theme-item${exportTarget.themeId === t.themeId ? ' is-selected' : ''}`} data-theme-id={t.themeId} data-theme-kind="builtin">
      <div className="es-ts-theme-item-head">
        <span className="es-ts-theme-name" onClick={() => setSelectedExportTheme(t)} title="点击选中用于导出">
          {t.name}
          {t.appearance.mode === 'dark' ? ' · 深色' : ' · 浅色'}
        </span>
        <span className="es-ts-swatches">
          {(['appBackground', 'panelBackground', 'accentColor'] as const).map((k) => (
            <span key={k} className="es-ts-swatch" style={{ background: t.designTokens.colors[k] }} />
          ))}
        </span>
      </div>
      <div className="es-ts-toolbar-group">
        <button type="button" className="es-ts-btn es-ts-preview-btn" data-theme-id={t.themeId} onClick={() => { setSelectedExportTheme(t); showCandidatePreview(t, 'builtin'); }}>
          预览
        </button>
        <button type="button" className="es-ts-btn es-ts-btn-primary es-ts-apply-btn" data-theme-id={t.themeId} disabled={busy !== null} onClick={() => void applyConfirmedTheme(t, true)}>
          应用
        </button>
        <button type="button" className="es-ts-btn es-ts-copy-btn" data-theme-id={t.themeId} onClick={() => void handleCopyBuiltin(t)}>
          复制
        </button>
      </div>
    </div>
  );

  return (
    <div className="es-modal-backdrop es-ts-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) handleClose(); }}>
      <div
        className="es-modal es-ts-modal"
        id="es-theme-studio-modal"
        role="dialog"
        aria-modal="true"
        aria-label="AI 主题设计工作室"
        data-previewing={candidateTheme ? 'true' : 'false'}
        data-workspace-preview={workspacePreview ? 'true' : 'false'}
      >
        <div className="es-ts-head">
          <div className="es-ts-head-left">
            <Palette size={18} />
            <h2>AI 主题设计工作室</h2>
            <span className={`es-ts-badge${candidateTheme ? ' is-accent' : ''}`} id="es-theme-studio-mode-badge" data-previewing={candidateTheme ? 'true' : 'false'}>
              {modeBadgeText}
            </span>
          </div>
          <button type="button" className="es-icon-button" id="es-theme-studio-close" aria-label="关闭主题工作室" onClick={handleClose}>
            <X size={18} />
          </button>
        </div>

        {notice && (
          <div className={`es-ts-notice${noticeIsError ? ' is-error' : ''}`} id="es-theme-studio-notice" data-error={noticeIsError ? 'true' : 'false'} role="status">
            {notice}
          </div>
        )}

        <div className="es-ts-main">
          {/* 左栏：BYOK 配置 + 主题生成 */}
          <div className="es-ts-left">
            <section className="es-ts-section">
              <button type="button" className="es-ts-section-title es-ts-collapsible-title" onClick={() => setConfigOpen((v) => !v)}>
                <span>1. AI 模型服务配置（BYOK）</span>
                <span className="es-ts-muted">{configOpen ? '收起 ▲' : '展开 ▼'}</span>
              </button>

              <div className="es-ts-field">
                <span>连接状态</span>
                <div className="es-ts-row">
                  <span
                    id="es-theme-ai-conn-status"
                    className={`es-ts-badge${connStatus === 'ok' ? ' is-ok' : connStatus === 'fail' ? ' is-error' : ''}`}
                    data-state={connStatus}
                  >
                    {connStatus === 'ok' ? '连接正常' : connStatus === 'fail' ? '连接失败' : '未测试'}
                  </span>
                  <span id="es-theme-ai-key-status" className="es-ts-muted" style={{ margin: 0 }}>
                    {hasKey ? `已保存密钥（${keyMask ?? '****'}）` : '未保存密钥'}
                  </span>
                </div>
              </div>

              {configOpen && (
                <>
                  <label className="es-ts-field">
                    <span>服务提供商</span>
                    <select id="es-theme-ai-provider" className="es-ts-select" value={provider} onChange={(e) => handleProviderChange(e.target.value)}>
                      {Object.entries(PROVIDER_PRESETS).map(([key, item]) => (
                        <option key={key} value={key}>{item.label}</option>
                      ))}
                    </select>
                  </label>

                  <label className="es-ts-field">
                    <span>API Endpoint（仅 HTTPS，本机回环允许 HTTP）</span>
                    <input
                      id="es-theme-ai-endpoint"
                      className="es-ts-input"
                      type="text"
                      value={endpoint}
                      placeholder="https://api.openai.com/v1"
                      autoComplete="off"
                      onChange={(e) => setEndpoint(e.target.value)}
                    />
                  </label>

                  <div className="es-ts-row-2">
                    <label className="es-ts-field">
                      <span>模型名称</span>
                      <input
                        id="es-theme-ai-model"
                        className="es-ts-input"
                        type="text"
                        value={model}
                        placeholder="如 gpt-4o-mini / deepseek-chat"
                        autoComplete="off"
                        onChange={(e) => setModel(e.target.value)}
                      />
                    </label>
                    <label className="es-ts-field">
                      <span>超时（秒 5~300）</span>
                      <input
                        id="es-theme-ai-timeout"
                        className="es-ts-input"
                        type="number"
                        min={5}
                        max={300}
                        value={timeoutSec}
                        onChange={(e) => setTimeoutSec(Number(e.target.value) || 60)}
                      />
                    </label>
                  </div>

                  <label className="es-ts-field">
                    <span>API Key（密码框，留空表示不修改已保存密钥）</span>
                    <input
                      id="es-theme-ai-key"
                      className="es-ts-input"
                      type="password"
                      autoComplete="off"
                      value={keyInput}
                      placeholder={hasKey ? `已保存密钥（${keyMask ?? 'sk-****'}），留空则不修改` : '请输入 API Key（仅保存在 Windows 凭据管理器）'}
                      onChange={(e) => setKeyInput(e.target.value)}
                    />
                  </label>

                  <div className="es-ts-row">
                    <button type="button" className="es-ts-btn es-ts-btn-primary" id="es-theme-ai-save" disabled={busy !== null} onClick={() => void handleSaveConfig()}>
                      保存配置
                    </button>
                    <button type="button" className="es-ts-btn" id="es-theme-ai-test" disabled={busy !== null} onClick={() => void handleTestConnection()}>
                      {busy === 'test' ? '测试中…' : '测试连接'}
                    </button>
                    <button type="button" className="es-ts-btn es-ts-btn-danger" id="es-theme-ai-delete-key" disabled={busy !== null || (!hasKey && !confirmDeleteKey)} onClick={() => setConfirmDeleteKey(true)}>
                      <Trash2 size={12} /> 删除密钥
                    </button>
                  </div>

                  {confirmDeleteKey && (
                    <div className="es-ts-inline-form">
                      <span className="es-ts-muted">确定从系统凭据管理器删除当前密钥？</span>
                      <button type="button" className="es-ts-btn es-ts-btn-danger" id="es-theme-ai-delete-key-confirm" onClick={() => void handleDeleteKey()}>确认删除</button>
                      <button type="button" className="es-ts-btn" onClick={() => setConfirmDeleteKey(false)}>取消</button>
                    </div>
                  )}

                  <div id="es-theme-ai-test-result" className="es-ts-muted" data-ok={testResult ? String(testResult.ok) : ''} style={{ marginTop: 8 }}>
                    {testResult ? (
                      testResult.ok ? (
                        <>
                          <span style={{ color: 'var(--es-color-success)' }}>{testResult.message}</span>
                          {typeof testResult.latencyMs === 'number' && <span>（延迟 {testResult.latencyMs} ms，模型 {testResult.model}）</span>}
                          {testResult.replyPreview && <div>返回预览：{testResult.replyPreview}</div>}
                        </>
                      ) : (
                        <span style={{ color: 'var(--es-color-error)' }}>{testResult.message}</span>
                      )
                    ) : (
                      '尚未进行连接测试。'
                    )}
                  </div>

                  <p className="es-ts-privacy-note">
                    <ShieldCheck size={12} style={{ verticalAlign: '-2px', marginRight: 4 }} />
                    API Key 使用 Windows 凭据管理器加密存储，不写入配置文件与主题文件。仅在你主动点击「AI 生成」或「测试连接」时发送请求；发送内容仅限你的主题描述、当前主题设计令牌与格式规范，绝不会上传视频、录音、字幕或项目文件。使用云端服务时请求将发送至你配置的服务商。
                  </p>
                </>
              )}
            </section>

            <section className="es-ts-section">
              <h3 className="es-ts-section-title">
                <span><Sparkles size={13} style={{ verticalAlign: '-2px', marginRight: 4 }} />2. 描述你想要的主题</span>
              </h3>
              <label className="es-ts-field">
                <span>自然语言主题描述</span>
                <textarea
                  id="es-theme-desc-input"
                  className="es-ts-textarea"
                  value={description}
                  placeholder="请生成一个类似 Obsidian 的深色极简主题，减少边框，采用柔和的蓝灰色，增加字幕区宽度，并让时间轴更加专业。"
                  onChange={(e) => setDescription(e.target.value)}
                />
              </label>
              <div className="es-ts-row">
                <button type="button" className="es-ts-btn es-ts-btn-primary" id="es-theme-ai-generate" disabled={busy !== null} onClick={() => void handleAiGenerate()}>
                  {busy === 'generate' ? 'AI 生成中…' : 'AI 生成主题'}
                </button>
              </div>
              <p className="es-ts-muted">调用你上方配置的云端/兼容模型服务。结果只在预览区展示，必须经你确认才会应用与保存。</p>

              <div className="es-ts-sublist">
                <h4>无 API Key？使用内置模板离线体验</h4>
                <label className="es-ts-field">
                  <span>离线本地预设模板</span>
                  <select id="es-theme-offline-preset" className="es-ts-select" value={offlinePresetKey} onChange={(e) => setOfflinePresetKey(e.target.value)}>
                    {OFFLINE_THEME_PRESETS.map((p) => (
                      <option key={p.key} value={p.key}>{p.name}</option>
                    ))}
                  </select>
                </label>
                <button type="button" className="es-ts-btn" id="es-theme-offline-generate" disabled={busy !== null} onClick={handleOfflineGenerate}>
                  本地预设生成（不调用云端 AI）
                </button>
                <p className="es-ts-muted">无需 API Key，使用软件内置模板生成，不是大模型输出。</p>
              </div>
            </section>
          </div>

          {/* 右栏：预览对比 + 导入导出/主题管理 */}
          <div className="es-ts-right">
            <section className="es-ts-section" style={{ border: 0, padding: 0, background: 'transparent' }}>
              <h3 className="es-ts-section-title">
                <span>3. 真实组件预览与对比</span>
                {candidateTheme && (
                  <span className="es-ts-badge is-accent" id="es-theme-candidate-origin">
                    {originLabel(candidateOrigin)}
                    {candidateMeta ? ` · ${candidateMeta.model} · ${(candidateMeta.elapsedMs / 1000).toFixed(1)}s` : ''}
                  </span>
                )}
              </h3>

              {!candidateTheme ? (
                <div className="es-ts-empty" id="es-theme-preview-empty">
                  输入描述生成主题、点击「本地预设生成（不调用云端 AI）」，或从下方导入/选择主题后在此预览。
                </div>
              ) : (
                <>
                  <div className="es-ts-toolbar">
                    <div className="es-ts-toolbar-group">
                      <button
                        type="button"
                        className={`es-ts-btn${compareMode === 'side-by-side' ? ' is-active' : ''}`}
                        id="es-theme-compare-side"
                        onClick={() => setCompareMode('side-by-side')}
                      >
                        双栏对比
                      </button>
                      <button
                        type="button"
                        className={`es-ts-btn${compareMode === 'candidate-only' ? ' is-active' : ''}`}
                        id="es-theme-compare-single"
                        onClick={() => setCompareMode('candidate-only')}
                      >
                        仅新主题
                      </button>
                      <button
                        type="button"
                        className={`es-ts-btn${workspacePreview ? ' is-active' : ''}`}
                        id="es-theme-preview-workspace"
                        data-active={workspacePreview ? 'true' : 'false'}
                        onClick={() => setWorkspacePreview((v) => !v)}
                      >
                        {workspacePreview ? '关闭工作区预览（恢复）' : '在整个工作区预览（不保存）'}
                      </button>
                    </div>
                    <div className="es-ts-toolbar-group">
                      <button type="button" className="es-ts-btn" id="es-theme-preview-cancel" onClick={handleCancelPreview}>
                        取消预览
                      </button>
                      <button type="button" className="es-ts-btn es-ts-btn-primary" id="es-theme-apply-confirm" disabled={busy !== null} onClick={() => void applyConfirmedTheme(candidateTheme, false)}>
                        <Check size={13} /> 确认应用主题
                      </button>
                    </div>
                  </div>

                  {diffLines.length > 0 && (
                    <ul className="es-ts-diff-list" id="es-theme-diff-summary">
                      {diffLines.map((line) => (
                        <li key={line}>• {line}</li>
                      ))}
                    </ul>
                  )}

                  <div className={`es-ts-preview-grid${compareMode === 'candidate-only' ? ' is-single' : ''}`} data-candidate-theme-id={candidateTheme.themeId}>
                    {compareMode === 'side-by-side' && (
                      <div className="es-ts-preview-pane">
                        <div className="es-ts-preview-caption">
                          <span>当前主题（{baseTheme.name}）</span>
                        </div>
                        <div ref={cardRefL} className="es-ts-preview-card" id="es-theme-preview-base">
                          <PreviewSlice theme={baseTheme} />
                        </div>
                      </div>
                    )}
                    <div className="es-ts-preview-pane">
                      <div className="es-ts-preview-caption">
                        <span>新主题候选（{candidateTheme.name}）</span>
                      </div>
                      <div ref={cardRefR} className="es-ts-preview-card" id="es-theme-preview-candidate">
                        <PreviewSlice theme={candidateTheme} />
                      </div>
                    </div>
                  </div>
                </>
              )}
            </section>

            <section className="es-ts-section">
              <h3 className="es-ts-section-title">
                <span>4. 导入、导出与主题管理</span>
              </h3>
              <div className="es-ts-toolbar-group">
                <button type="button" className="es-ts-btn" id="es-theme-import-btn" disabled={busy !== null} onClick={() => void handleImport()}>
                  <Upload size={13} /> 导入主题文件
                </button>
                <button type="button" className="es-ts-btn" id="es-theme-export-btn" data-theme-id={exportTarget.themeId} disabled={busy !== null} onClick={() => void handleExport()}>
                  <Download size={13} /> 导出主题文件（{exportTarget.name}）
                </button>
                <button type="button" className="es-ts-btn" id="es-theme-restore-previous" disabled={busy !== null || historyThemes.length === 0} title={historyThemes.length === 0 ? '暂无历史备份主题' : `恢复最近一次备份：${historyThemes[0].name}`} onClick={() => {
                  const prev = historyThemes[0];
                  if (prev) void applyConfirmedTheme(prev, isBuiltinTheme(prev));
                }}>
                  <RotateCcw size={13} /> 恢复上一主题
                </button>
                <button type="button" className="es-ts-btn" id="es-theme-reset-default" disabled={busy !== null} onClick={() => void handleRestoreDefault()}>
                  恢复默认主题
                </button>
              </div>
              <p className="es-ts-muted">
                导出的目标为主题库选中项（点击主题名可选中），其次为当前预览候选，否则为当前生效主题。导出的文件不含 API Key。
              </p>

              <div className="es-ts-sublist">
                <h4>内置主题（{builtinThemes().length}）</h4>
                {builtinThemes().map(renderBuiltinRow)}
              </div>

              <div className="es-ts-sublist" id="es-theme-custom-list">
                <h4>自定义主题（{customThemes.length}）</h4>
                {customThemes.length === 0 ? (
                  <p className="es-ts-muted">暂无自定义主题。确认应用 AI/预设/导入主题后会自动保存到这里。</p>
                ) : (
                  customThemes.map((t) => (
                    <div key={t.themeId} className={`es-ts-theme-item${exportTarget.themeId === t.themeId ? ' is-selected' : ''}`} data-theme-id={t.themeId} data-theme-kind="custom">
                      <div className="es-ts-theme-item-head">
                        <span className="es-ts-theme-name" onClick={() => setSelectedExportTheme(t)} title={`ID: ${t.themeId}（点击选中用于导出）`}>
                          {t.name}
                        </span>
                        <span className="es-ts-swatches">
                          {(['appBackground', 'panelBackground', 'accentColor'] as const).map((k) => (
                            <span key={k} className="es-ts-swatch" style={{ background: t.designTokens.colors[k] }} />
                          ))}
                        </span>
                      </div>
                      <div className="es-ts-toolbar-group">
                        <button type="button" className="es-ts-btn es-ts-preview-btn" data-theme-id={t.themeId} onClick={() => { setSelectedExportTheme(t); showCandidatePreview(t, 'library'); }}>
                          预览
                        </button>
                        <button type="button" className="es-ts-btn es-ts-apply-btn" data-theme-id={t.themeId} disabled={busy !== null} onClick={() => void applyConfirmedTheme(t, false)}>
                          应用
                        </button>
                        <button type="button" className="es-ts-btn es-ts-copy-btn" data-theme-id={t.themeId} onClick={() => void handleCopyCustom(t)}>
                          <Copy size={11} /> 复制
                        </button>
                        <button type="button" className="es-ts-btn es-ts-rename-btn" data-theme-id={t.themeId} onClick={() => { setRenamingId(t.themeId); setRenameValue(t.name); }}>
                          <Pencil size={11} /> 重命名
                        </button>
                        <button type="button" className="es-ts-btn es-ts-export-btn" data-theme-id={t.themeId} disabled={busy !== null} onClick={() => void exportSpecificTheme(t)}>
                          导出
                        </button>
                        <button type="button" className="es-ts-btn es-ts-btn-danger es-ts-delete-btn" data-theme-id={t.themeId} onClick={() => setConfirmDeleteId(t.themeId)}>
                          删除
                        </button>
                      </div>
                      {renamingId === t.themeId && (
                        <div className="es-ts-inline-form">
                          <input className="es-ts-input es-ts-rename-input" data-theme-id={t.themeId} value={renameValue} maxLength={64} onChange={(e) => setRenameValue(e.target.value)} />
                          <button type="button" className="es-ts-btn es-ts-btn-primary es-ts-rename-confirm" data-theme-id={t.themeId} onClick={() => void handleRenameCommit(t)}>
                            确定
                          </button>
                          <button type="button" className="es-ts-btn" onClick={() => setRenamingId(null)}>取消</button>
                        </div>
                      )}
                      {confirmDeleteId === t.themeId && (
                        <div className="es-ts-inline-form">
                          <span className="es-ts-muted">确认删除该自定义主题？（移入 deleted 归档）</span>
                          <button type="button" className="es-ts-btn es-ts-btn-danger es-ts-delete-confirm" data-theme-id={t.themeId} onClick={() => void handleDeleteCustom(t)}>
                            确认删除
                          </button>
                          <button type="button" className="es-ts-btn" onClick={() => setConfirmDeleteId(null)}>取消</button>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>

              <div className="es-ts-sublist" id="es-theme-history-list">
                <h4>历史与恢复（最近 {historyThemes.length} 个版本）</h4>
                {historyThemes.length === 0 ? (
                  <p className="es-ts-muted">应用新主题前会自动把原主题快照保存在这里，可随时恢复。</p>
                ) : (
                  historyThemes.map((t, idx) => (
                    <div key={`${t.themeId}-${idx}`} className="es-ts-theme-item" data-theme-id={t.themeId} data-history-index={idx}>
                      <div className="es-ts-theme-item-head">
                        <span className="es-ts-theme-name">
                          {idx === 0 ? '上一次主题 · ' : `历史版本 #${idx + 1} · `}{t.name}
                        </span>
                        <span className="es-ts-badge">{t.themeId}</span>
                      </div>
                      <div className="es-ts-toolbar-group">
                        <button type="button" className="es-ts-btn es-ts-history-preview-btn" data-theme-id={t.themeId} data-history-index={idx} onClick={() => { setSelectedExportTheme(t); showCandidatePreview(t, 'history'); }}>
                          预览
                        </button>
                        <button type="button" className="es-ts-btn es-ts-history-restore-btn" data-theme-id={t.themeId} data-history-index={idx} disabled={busy !== null} onClick={() => void applyConfirmedTheme(t, isBuiltinTheme(t))}>
                          恢复此版本
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}

export default AiThemeStudioModal;
