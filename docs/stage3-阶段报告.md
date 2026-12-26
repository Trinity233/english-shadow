# 阶段 3 报告：音源分离

- 日期：2026-12-24
- 依据：《English Shadow V2.0 项目总开发任务书》第六部分（音源分离）、第八部分（轨道与波形相关要求）、第十六部分「阶段 3：音源分离」
- 阶段 3 官方验收口径：**至少使用真实视频完成分离和试听，能够分别播放背景声与人声**，并完成：原始音频提取、AI 人声分离、背景声保留、试听、独立文件保存、音轨建立、背景声锁定、真实音频波形。
- 结果摘要：**端到端自动化验收 58 / 58 全部通过**；Python 模块测试 8/8、sidecar 协议测试 13/13、Rust 单元测试 13/13、前端 vitest 10/10 全部通过；阶段 2 字幕回归（943 条字幕、SRT/VTT/JSON 字节级哈希不变）通过。
- Git 管理：本阶段所有代码、Schema、配置、测试脚本、报告与证据均纳入工作区 Git 仓库跟踪，并有分模块提交记录与阶段回滚标签 `v0.3.0-stage3`（详见 §12）。

---

## 1. 本阶段完成内容

### 1.1 原始音频提取（永久保留、不覆盖）

- 从原始视频用 FFmpeg 提取 **48 kHz、双声道、16-bit PCM WAV** 到项目 `audio/original_mix.wav`（用户 53 分钟视频实测大小 **611,549,262 字节**，约 583 MiB）。
- 源视频 `source/original_video.mp4` 只读不动（E2E 前后 **SHA-256 完全一致**）。
- `original_mix.wav` 一旦有效生成，后续分离/重启/再点「提取原始音频」均**直接复用、绝不覆盖**（分离前后 SHA-256 校验一致）；若旧缓存文件损坏，改名备份为 `original_mix.bad-<时间戳>.wav` 而非直接删除。
- FFmpeg 子进程在**全新线程**执行并显式设置工作目录（沿用阶段 1 对话框导入防退出码 5 的经验）。

### 1.2 真实 AI 人声与背景声分离（非声道差/滤波冒充）

- 引擎：**BandIt v2 Speech（对白）头 ONNX**（`bandit_v2_speech.onnx`，80,780,627 字节），STFT/ISTFT 参数与此前用户听评通过的预研脚本完全一致（`SR=48000`、`n_fft=2048`、`hop=512`、周期 Hann 窗、reflect 中心填充、归一化）。分块流式实现与参考实现逐样本误差 `< 7e-8`，模型输出与参考管线交叉验证 **SNR = 119.43 dB**（差异仅为 float32 舍入）。
- 运行设备：**DirectML 优先（AMD Radeon 780M 实测启用 `DmlExecutionProvider`）、自动回退 CPU，也支持纯 CPU 模式**；可在面板与设置中切换。
- 步进：默认 **8s 分块 / 4s 步进**（听评验证配置），界面与设置中可选 `4s / 2s / 1s`（`1s` 为官方高重叠慢速档）。
- **产物与背景保留方式**：
  - `original_voice.wav`：模型分离出的对白（48 kHz 单声道 IEEE float32 WAV）。
  - `background.wav`：逐声道残差 `background = 原混合(L,R) − voice`，即 `(L - v, R - v)` —— **保留原片背景声的立体声声场**，且满足 `background + voice == 原始混合`（实测重构 RMS 误差 **4.93e-11**，完全可逆）。不是伪造的三轨（Music/Effects 未硬拆，遵循尽调定稿的两轨结构）。
- **独立文件保存、严禁覆盖**：每次分离写入全新的 `audio/separations/sep_<id>/` 目录（先写入 `.tmp` 暂存目录，全部成功且核对原始混合未改动后原子重命名发布）。旧版本保留在磁盘并记入 `separation.history`（最多保留最近 20 条元数据），可在界面「版本」下拉框随时切换回去。
- **按区间分离（不做整片默认分离）**：53 分钟整片在 CPU 上耗时不可接受（数小时），故按用户设定的分离区间执行（默认 30 秒起，支持起止时间码输入、30/60/120s 预设、从播放头起、时间轴起止与区间显示）。**超过 300 秒的长区间要求用户在界面显式确认**（防误触小时级任务）。
  - 范围口径说明：总任务书第十六部分把「C 键片段选择」排在**阶段 4**，阶段 3 用「分离区间」承载学习范围；到阶段 4 实现 C 键选段后，S 将默认取当前选中的 C 片段区间。
- **异常与取消保护**：
  - 取消推理循环逐块检查取消令牌；若 worker 卡在原生会话初始化（约 16–26 秒的原生 GIL 停顿，见 §5.1），sidecar 的 **3.5 秒看门狗**直接终止分离 worker 进程，强制取消总耗时在秒级完成。
  - 取消/失败只清理本次 `.tmp` 暂存目录，**绝不触碰原始视频、原始混合 WAV 与此前已完成的分离版本**（E2E 实测取消后 `status` 恢复 `done`，旧产物哈希不变，`.tmp` 残留数为 0）。
- **许可证与署名（CC BY-SA 4.0）**：
  - 权重**不随安装包分发**；应用内提供「下载模型」（走 `hf-mirror.com` 镜像，本机实测 **9.3 秒**下载完成）与「导入本地 `.onnx`」两种入口，均**严格校验官方文件大小与 SHA-256**（`33a0c717…509fb`），不符即拒绝。
  - 下载/导入完成及状态检查时自动在模型缓存目录写入 `ATTRIBUTION.txt`；面板「引擎与许可」与设置「AI 与处理」页展示完整署名并支持一键打开 CC BY-SA 4.0 许可证与上游模型卡页面（外链命令仅允许 `https://`）。

### 1.3 试听（原始混合 / 仅背景声 / 仅人声 / 背景+人声）

- 四个一键试听按钮与点击轨道均走**同一个播放引擎入口**：
  - `背景 + 人声`：视频静音（画面仍为主时钟），两条 stem 同步播放；
  - `仅人声`：只听 Original Voice（背景 `<audio>` 暂停、增益 0），视频静音；
  - `仅背景声`：只听 Background Audio（人声 `<audio>` 暂停、增益 0），视频静音；
  - `原始混合`：播放 `<video>` 原始声音，两条 stem 暂停。
- **A/B 无缝切换**：试听按钮在当前播放位置位于区间内时直接从当前时刻切换声源，方便对比同一句话的人声/背景/混合效果；「从头播放」与点击轨道则从区间起点开始播放（符合任务书 8.2 点轨逻辑）。
- **区间终点自动暂停**：播到分离区间终点（实测 `327.984s` 对应区间终点 `328.0s`）自动暂停视频与所有音轨，无需手动点停。
- **播放不串音、无叠加原声**：进入任何 stem 试听时 `video.muted = true`，只听外部 stem，绝不把 `<video>` 原声一起放出来造成双重人声。

### 1.4 音轨建立与背景声锁定

- 未分离时项目为原始混合音轨（`trk_mix`）。首次按 S 分离成功后，按任务书 6.4 **替换为**：
  1. `background`（Background Audio，`locked: true`）
  2. `originalVoice`（Original Voice，`locked: false`）
- **背景声锁定规则**（服务端强制，不信前端传值）：
  - 重新分离/切换版本/更新增益时后端强制 `locked = true`；
  - 时间轴不渲染删除按钮，背景轨不可删除；
  - 不参与人声轨切换、不作为替换对象；
  - 保留音量滑块调节响度（符合任务书 6.4「可以通过音量控制调整响度」；「仅人声」试听只是在试听模式中临时让背景轨静音，不改变轨道的锁定属性）。
- 人声轨与背景轨均有**音量滑块（-60 ~ 0 dB）**：拖动立即作用于正在播放的 `<audio>` 音量，300ms 防抖（或失焦立即）写入 `project.json` 的 `track.gainDb`，重启后恢复。实测设 `-8 dB` 后重启仍为 `-8`，且播放遥测中实际音量变为 `0.398`（`10^(-8/20) = 0.3981`）。

### 1.5 真实音频波形与波形缓存

- **真实波形**：Rust 后端直接流式解析真实 WAV 采样（支持 PCM 16/24/32、IEEE float32、WAVE_FORMAT_EXTENSIBLE），计算每个时间桶的 `min / max / rms`（内存占用 `O(桶数)`，53 分钟全片 2000 桶只需约几 MB 缓冲）；前端 `<canvas>` 逐像素聚合真实极值绘制，**没有使用任何固定图片或模拟波形**。
- 实测波形峰值与分离报告完全一致：主样本区间 `316~328s` 人声轨 `peakAbs = 0.2016`（`report.json` 的 `peakVoiceLinear = 0.2016`），背景轨 `peakAbs = 0.085`（`report.json` 的 `peakBackgroundLinear = 0.085`），两者波形形态不同（E2E 断言通过，截图清晰显示语音簇）。
- **波形缓存**：缓存写入 `<项目>/audio/peaks/wave_<hash>.json`，键包含 `(轨道类型, 文件大小, mtime, 桶数, 算法版本)` —— 文件未变时重启后**直接命中磁盘缓存**（E2E 重启后 `cached=true` 验证通过）；文件改变自动重算。
- **聚焦区间 / 全景缩放视图**（测试中发现的可用性改进）：53 分钟视频上 12 秒区间只占全片宽度 `0.38%`（约 3.8px），全景下根本看不清波形。提供「聚焦区间 / 全景」切换：聚焦视图把当前分离区间连同两侧留白铺满时间轴，未分离区间以斜纹与文字标示，播放头、刻度、点击定位全部按视口映射。
- 提供「显示原始混合参考波形」开关，可并排对比原始混合与分离后两轨的波形。

### 1.6 进度、取消与 S 快捷键

- 进度来自 sidecar 分块实际处理秒数（`processedSec / totalSec`）、实测速率推算的 ETA（无可靠估计时显示「正在估算处理时间」），以及明确的阶段文案（`正在初始化分离引擎（首次启动约 25 秒，后续复用会话）` / `正在分离 xx.x%` / `正在写入`）。
- **S 键**与按钮调用完全相同的 store action `sep.start()`；输入框（起止时间码等）聚焦时 S 键自动让位（E2E 已实测在输入框打入 `s` 且未触发分离）。中文输入法组合态键（`keyCode = 229`）不作为快捷键触发，并记录一条诊断日志便于排障。
- 进度与模型事件通过 `task='separate'` / `kind='separation'` 分流到独立前端事件频道 `separation://progress`、`separation://model`，**不会串扰字幕进度条或字幕模型提示**。

---

## 2. 主要文件与模块

### 2.1 新增文件

| 文件 | 行数（约） | 职责 |
|---|---:|---|
| `ai/wav_io.py` | 215 | 纯 numpy RIFF/WAVE 读取（PCM16/24/32、float32、EXTENSIBLE、区间流式切片）与 float32 原子/流式写入，零新增第三方音频依赖 |
| `ai/separation.py` | 760+ | BandIt v2 ONNX 封装、流式 STFT/分块推理/流式 ISTFT、立体声残差、模型下载/导入/SHA-256 校验、`ATTRIBUTION.txt`、客观指标与原子发布 |
| `ai/separation_worker.py` | 155 | 独立分离推理子进程（隔离 `onnxruntime-directml` 原生初始化 GIL 停顿；会话在 worker 内缓存供连续分离复用） |
| `ai/separation_client.py` | 375 | sidecar 侧 worker 代理、事件转发、取消看门狗（3.5s 强制终止）、Windows Job Object 防孤儿、内存互斥释放 |
| `ai/test_separation.py` | 295 | 8 项 unittest（WAV 往返、数学等价、模型哈希拦截、DML/CPU 真实分离、非覆盖、取消） |
| `ai/test_sidecar_separation.py` | 245 | 13 项子进程 stdio 协议测试（并发 busy、进度事件、取消时限、分离后转 Whisper、shutdown、零残留） |
| `ai/requirements.txt` | — | 固定实测 Python 依赖版本，明确禁止 `onnxruntime` 与 `onnxruntime-directml` 混装 |
| `src-tauri/src/separation.rs` | 1050+（含单测） | 原始混合提取、S 分离宿主流程、历史版本切换、增益持久化、模型下载/导入命令、中断 running 状态恢复与 4 个单元测试 |
| `src-tauri/src/waveform.rs` | 410+（含单测） | 流式 WAV 峰值计算与磁盘缓存，3 个单元测试 |
| `src/modules/separationModel.ts` | 290 | 试听模式混音矩阵、增益换算、区间校验、漂移校正阈值、波形桶聚合等纯逻辑 |
| `src/modules/audioEngine.ts` | 450+ | `<video>` 主时钟 + 流式 `<audio>` 多轨引擎（漂移校正、音量斜坡、无缝 A/B 切换、终点暂停、实测播放遥测） |
| `src/modules/separationStore.ts` | 280 | 分离任务与模型状态 store（S 键与按钮共用 action、实时区间提交与草稿同步） |
| `src/components/WaveformCanvas.tsx` | 195 | Canvas 真实波形绘制（区间高亮、未分离区斜纹、主题联动） |
| `src/components/SeparationPanel.tsx` | 410 | 分离控制与试听面板（区间、设备/步进、下载/导入、进度/取消、四路试听、版本切换、许可信息） |
| `src/modules/__tests__/separationModel.test.ts` | 145 | vitest 10 项纯逻辑测试 |
| `scripts/e2e-stage3.ps1` | — | 纯 ASCII 端到端验收脚本（58 项断言，输出 `e2e-results.json`） |
| `scripts/handoff-stage3.ps1` | — | 测试完成后把激活版本切回主样本的交接脚本 |

### 2.2 修改的既有文件

| 文件 | 变更 |
|---|---|
| `ai/sidecar.py` | 顶层预导入 `separation`（onnxruntime）；新增 `separation_model_status` / `ensure_separation_model` / `import_separation_model` / `separate` 方法；分离代理到 worker 子进程；`transcribe` 前释放分离会话、分离前释放 Whisper 会话；退出时关闭 worker；支持 `SeparationCancelled` 返回 `cancelled` 错误码 |
| `src-tauri/src/sidecar.rs` | 进度/模型事件按 `task`/`kind` 分流到 `separation://` 与 `subtitle://`；新增跨线程可用的 `BusyGuard`（RAII）；sidecar 退出时清空 `pending` 防止请求挂到超时 |
| `src-tauri/src/model.rs` | `Separation` 增加 `provider`/`hopSec`/`chunkSec`/`rangeStartSec`/`rangeEndSec`/`elapsedSec`/`history`；`StemInfo` 增加 `durationSec`；新增 `SeparationHistoryEntry` |
| `src-tauri/src/main.rs` | 注册阶段 3 命令与 `open_external_url`；修复 `start_transcribe` 提前 `?` 返回导致 `busy` 锁泄漏的隐患（改用 `BusyGuard`）；`load_project` 自动恢复崩溃遗留的 separation `running`；`save_settings` 持久化 `audioSeparation` 偏好 |
| `src-tauri/src/store.rs` | 原子写临时文件名改为 `pid + 序号` 唯一命名并加重试，避免并发写共用 `.tmp` 冲突 |
| `schemas/project.schema.json` | 同步新增分离字段与 `separationRun` 定义；修正原 Schema 对 Rust `Option` 序列化的 `null`（`source.audio`、`subtitles`、时间戳、`model` 等）未允许 `null` 的问题（真实项目文件现已通过 Schema 校验） |
| `src/types.ts`、`src/api.ts`、`src/store.ts` | 类型与 IPC 封装、`listenMode`/`audioSources` 状态、试听/增益/分离偏好动作 |
| `src/components/Timeline.tsx`、`VideoPlayer.tsx`、`playerController.ts`、`App.tsx` | 真实波形轨道、锁定与音量滑块、区间视图缩放、播放控制联动多轨引擎、注册 S 键 |
| `src/components/SettingsModal.tsx` | 新增「AI 与处理」页（`es-tab-ai`）；快捷键表改为读取 `shortcutManager.list()` 真实启用状态（修复原实现一直显示「未启用」的 bug） |
| `src/styles/app.css` | 全部使用 Design Token（`--es-*`）的分离与波形样式 |
| `THIRD_PARTY_NOTICES.md` | 校准至实际依赖版本（Python 3.13、onnxruntime-directml 1.24.4、faster-whisper 1.2.1、PyAV 16.1.0 等；移除未使用的 `soundfile`）与官方模型卡署名 |
| `docs/产品任务书-V2.0.md` | 归档正式产品任务书至仓库 `docs/`，纳入版本管理 |

---

## 3. 测试环境

| 项 | 值 |
|---|---|
| 操作系统 | Windows 11（10.0.26300） |
| CPU / 内存 | 16 逻辑核心 / 13.8 GB |
| GPU | AMD Radeon 780M（无 NVIDIA GPU） |
| 构建链 | MSVC 14.52 + Windows SDK 10.0.26100.0 + rustc 1.100.1（`x86_64-pc-windows-msvc`） |
| Python | 3.13（`ai/venv`） |
| 推理库 | `onnxruntime-directml==1.24.4`（DML + CPU 双 provider）；`faster-whisper==1.2.1` / `ctranslate2==4.9.4` / `av==16.1.0` |
| 分离权重 | `bandit_v2_speech.onnx`（77 MB，SHA-256 `33a0c717281c33d582a6d958da12c7e50aa2a91281f0e8e525784b236bf509fb`，许可 CC BY-SA 4.0） |
| 测试素材 | 用户真实英语视频 `风骚律师 0101.mp4`（项目 `Video_004`，H.264 1920×1080，53 分 05 秒，已有 943 条字幕）。分离主测区间 **`316.0 ~ 328.0s`**（含广告对白密集段与背景音） |

---

## 4. 测试用例与结果

### 4.1 Python 模块测试（`test_separation.py`）—— 8 / 8 通过

| 用例 | 结果 |
|---|---|
| float32 WAV 原子写入与逐位精确往返、区间切片精确 | PASS |
| stdlib `wave` PCM16 读取与畸形头拒绝 | PASS |
| 分块流式 STFT/ISTFT 与参考实现逐样本比对（多非整除长度，误差 < 1e-4） | PASS（实测最大误差 ~2e-8） |
| 模型状态与 SHA-256 校验；同大小伪造文件导入被 SHA-256 拒绝且不留临时文件 | PASS |
| DML 真实分离（12 秒真实视频区间）：三文件产出、双声道/单声道/时长正确、重构误差 < 1e-5、背景非静音非直通、进度单调递增 | PASS |
| DML 会话缓存复用（第二次 `modelLoadSec < 1s`）与拒绝覆盖已有目录、旧文件哈希不变 | PASS（实测第二次 `modelLoadSec = 0.0s`） |
| 纯 CPU 分离（`CPUExecutionProvider`）与非法区间拒绝 | PASS |
| 推理中途取消：抛 `SeparationCancelled`、不发布半成品目录、不留 `.tmp`、原音频哈希不变 | PASS |

### 4.2 sidecar 协议测试与回归 —— 全部通过

- **分离协议测试（`test_sidecar_separation.py`）13 / 13 通过**：
  - 分离中并发发第二个分离请求立即返回 `busy`（**实测 0.00 秒**响应）；
  - 真实进度事件 `task='separate'` 单调递增（0.0 → … → 99.5 → 100）；
  - 分离完成后**紧接着执行 Whisper `transcribe`** 成功返回字幕（验证模型互斥释放与跨库无死锁）；
  - 取消分离（包含卡住的原生会话初始化）**5.54 秒**内返回 `cancelled`（满足 <10s 硬指标），无半成品目录/无 `.tmp`；
  - 取消后 `ping` 正常、输入音频哈希不变、`shutdown` 退出码 0。
- **阶段 2 原协议回归（`test_sidecar.py`）**：通过（字幕识别 13 条/60s、busy 拒绝、取消、shutdown 退出码 0）。
- **强杀父进程孤儿测试**：用 `taskkill /F` 强杀 sidecar（不给正常 shutdown 机会），分离 worker 被 Windows Job Object（`KILL_ON_JOB_CLOSE`）自动终止，**5 秒内（实测瞬间）无任何残留 Python worker 进程**。完整桌面 E2E 每次关闭应用后 `separation_worker.py` 进程数也均为 **0**。

### 4.3 Rust 单元测试与 Schema 校验 —— 全部通过

- `cargo test --bin english-shadow`：**13 / 13 通过**（原字幕 6 项 + 波形 3 项 + 分离 4 项）。
  - 波形单测直接验证「前半 1 秒静音、后半 1 秒 ±0.75 方波」的真实文件：前段桶峰值 ≈ 0、后段桶峰值 ≈ 0.75；第二次调用 `cached=true`；文件修改后缓存自动失效；float32+fact chunk 正确解析；路径穿越拒绝。
- `jsonschema` 校验：修正后的 `project.schema.json` 自身合法；对最终落盘的 `Video_004/project.json` 校验 **0 错误**，模拟分离后项目 0 错误，路径穿越用例仍被拒绝。

### 4.4 前端单元测试与构建 —— 全部通过

- `npx vitest run`：**10 / 10 通过**（区间校验、混音矩阵、增益换算、未分离回退、漂移阈值、起止点计算、波形极值聚合等）。
- `npm run build`（`tsc --noEmit` + `vite build`）：**0 错误通过**。

### 4.5 完整端到端验收（`scripts/e2e-stage3.ps1`）—— 最终 58 / 58 通过

在真实 53 分钟视频 `Video_004` 上执行的真实桌面应用测试（非模拟），最终结果保存在 `docs/stage3-evidence/e2e-results.json`：

| 分组 | 关键用例与实测结果 | 结果 |
|---|---|---|
| 原始音频提取与保护 | 48 kHz 立体声 WAV 611,549,262 字节生成；混合波形渲染；源视频 MP4 哈希、字幕 SRT/VTT/JSON 哈希、原始混合 WAV 哈希在分离/取消/多版本后全部保持不变 | PASS |
| S 键与范围 | 起止时间码 UI 设置生效；S 快捷键触发分离（`key=s code=83 editable=false`）；输入框聚焦时打字 `s` 进输入框（`05:16.0` → `05:16.0s`）且不触发分离 | PASS |
| DirectML 分离 | `separation.status = done`，`provider = DmlExecutionProvider`；独立文件保存（`background.wav` 4,608,056 B 立体声、`original_voice.wav` 2,304,056 B 单声道）；轨道替换为 `background(locked=true)` + `originalVoice(locked=false)` | PASS |
| 真实波形 | 背景 `peakAbs=0.085`、人声 `peakAbs=0.2016`（与 `report.json` 完全一致），两者波形不同；聚焦/全景视图切换正常；重启后 `cached=true` 命中缓存 | PASS |
| 四种试听（播放遥测实测） | 仅背景：`bgAdv=2.45s bgVol=1.0 voicePaused=true voiceVol=0 videoAdv=2.46 videoMuted=true`；仅人声：`voiceAdv=2.44s bgPaused=true bgVol=0 voiceVol=1.0`；背景+人声：两轨同时推进约 2.5s；原始混合：`videoMuted=false bg/voice 均 paused`；无任何 `<audio>` 加载错误 | PASS |
| 自动暂停 | 播放至区间终点自动暂停于 `t=327.984s`（区间终点 328.0s），按钮恢复为暂停态 | PASS |
| 非覆盖与版本切换 | 第二版本写入新 `sep_id` 目录，run1 文件 SHA-256 逐字节不变；`history` 记录正确；通过下拉框切回 run1 后激活引用恢复，run2 仍保留在历史中 | PASS |
| 取消保护 | 分离进行中点「取消」→ `separationTask.status = cancelled`；旧 `done` 版本仍为激活版本；无 `.tmp` 目录；旧产物与原始混合哈希不变 | PASS |
| 音量与锁定 | 背景滑块调至 `-8 dB` 持久化到 `project.json`，`locked` 仍为 `true`；播放遥测实测背景音量变为 `0.398` | PASS |
| 纯 CPU 模式 | 界面切换为「纯 CPU」后分离完成，`provider = CPUExecutionProvider` | PASS |
| 重启恢复与进程卫生 | 重启后 `status=done`、轨道与 `-8 dB` 增益恢复、**不重新触发分离**（无新分离开始日志）、波形缓存命中、字幕 943 条完好；重启后点仅背景/仅人声均能分别正确播放；应用每次关闭后 `separation_worker.py` 残留进程数为 **0** | PASS |

#### 迭代记录（如实说明，不把过程失败藏起来）

首轮 E2E 为 53/3，随后多轮把结果稳定在 56~57/1，最终一轮 **58/0**。过程中的真实收获分两类：
1. **测试发现的真实产品缺陷（已修复，见 §5）**：人声波形把轨道类型 `originalVoice` 直接传给只接受 `voice` 的后端接口导致被拒；53 分钟全片尺度下 12 秒波形只有约 4px 宽不可读；区间输入框草稿在数值相同时不同步；`project.schema.json` 拒绝 Rust `Option` 序列化的 `null`。
2. **自动化脚本本身的假设/焦点问题（已修正脚本，非产品缺陷）**：UIA `SetFocus` 只移动无障碍焦点而不给渲染进程原生键盘焦点；中文输入法在输入框启用过后对注入字母返回 `Process(keyCode=229)`；版本下拉在多条历史存在时不能用固定 `{HOME}{DOWN}` 选第 2 项；试听无缝切换在接近区间末尾时剩余跑道不足 2.5s 与遥测计时产生竞争。

---

## 5. 测试中发现并修复的真实缺陷（产品代码）

### 5.1 【严重】`onnxruntime-directml` 创建会话持有 GIL 约 26 秒导致取消无响应

- **现象**：sidecar 直接加载分离会话时，模型初始化期间连 `ping` 和 `cancel` 都毫无响应（测试 4a 超时）。用 50ms 心跳线程测得最大停顿 **25.294s**，一条 2s 写入管道的消息直到 **25.84s** 才被读出。
- **根因排查**：心跳对照证明 `session.run` 本身释放 GIL；停顿发生在 `ort.InferenceSession(...)` 构造函数内部。且这是 `onnxruntime-directml 1.24.4` 包特有现象（即使指定纯 CPU provider 也要 ~26s；改图优化级别、线程数、使用 `.ort` 缓存格式都无法绕过；而纯 CPU `onnxruntime 1.32` 加载同一模型只需 **3.65s**）。
- **架构修复**：把 ONNX 会话与分离推理放进**独立子进程 `separation_worker.py`**：
  - sidecar 主进程只做协议路由、字幕识别与模型文件下载/校验（不创建 ONNX 会话），因此 sidecar 永远不被这 26 秒冻结；
  - 会话缓存在 worker 进程内，连续第二次分离 `modelLoadSec = 0.0s`；
  - sidecar 取消后立即响应，3.5 秒内 worker 未协作结束则直接终止 worker 进程并清理 `.tmp`；
  - 字幕识别前通过 `release` 释放分离会话（无响应则终止 worker），保证单大模型常驻内存；
  - **Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) + stdin EOF** 双保险，即使 sidecar 被强杀也由内核自动清理 worker，不留孤儿进程。

### 5.2 【严重】隔离环境中 `onnxruntime` 与 `onnxruntime-directml` 混装互相覆盖

- **现象**：`ai/venv` 中 `pip list` 显示 `onnxruntime 1.32.0`，但同时已装 `onnxruntime-directml 1.24.4`。卸载 `onnxruntime` 后共享的 `onnxruntime/` 包文件被一并删掉。
- **修复**：强制重装 `--force-reinstall --no-deps onnxruntime-directml==1.24.4` 恢复完整文件，在 `requirements.txt` 写明禁止混装原因（DML 包本身已包含 `CPUExecutionProvider`），并验证 `faster-whisper` 与分离可同环境先后运行（模型互斥）。

### 5.3 【中】人声波形请求类型错误导致不渲染

- **现象**：日志报 `波形读取失败 kind=originalVoice：不支持的波形类型：originalVoice`（TypeScript 断言把 `'originalVoice'` 伪装成 `'voice'` 骗过了 `tsc`，运行时原样发给后端）。
- **修复**：`Timeline.tsx` 改为显式白名单映射（`background→background`、`originalVoice→voice`、其余→`mixed`），E2E 同时断言不再出现 `kind=originalVoice` 错误且两条波形都 `peaksReady=true`。

### 5.4 【可用性】53 分钟视频上短片段波形只有约 4px 宽

- **现象**：首轮截图中 12 秒分离区间在 3185 秒时间轴上只占 `0.38%`，波形挤成 4px 细线无法阅读。
- **修复**：加入「聚焦区间 / 全景」视图（聚焦时以分离区间加两侧留白铺满时间轴，未分离区斜纹标示，刻度/点击/播放头同步按视口映射），分离完成后默认聚焦当前区间。

### 5.5 【数据一致性】崩溃/重启后遗留 `separation.status = running`

- **修复**：`load_project` 检测到项目记录 `running` 但当前进程 sidecar 不忙时，自动恢复为 `done`（若旧产物文件仍在磁盘）或 `none`，并把任务标记为 `failed` 附原因说明；纯函数单元测试覆盖幂等性。

### 5.6 【健壮性】AI 任务 `busy` 锁在提前返回时可能永久占用

- **现象**：阶段 2 的 `start_transcribe` 在 `try_acquire()` 后用 `?` 传播读项目错误时会直接返回而跳过手动 `release()`。
- **修复**：实现持有 `AppHandle` 的 RAII `BusyGuard`（`Drop` 时释放 `busy`），`start_transcribe` 与所有阶段 3 任务统一使用；`store::write_json_atomic` 改用唯一临时文件名并支持重试。

### 5.7 【输入体验】区间时间码草稿与提交值不一致

- **现象**：测试截图中出现输入框残留手敲 `'300'` 而区间时长已变化。
- **修复**：引入 `rangeRev` 提交计数强制规范化草稿（数值未变化时只格式化显示不重复提交）；输入框在输入内容合法时**实时静默生效**（不打断光标），失焦/回车统一格式化为 `MM:SS.d`。误触发 `Ctrl+A` 残留导致 `Ctrl+S` 的测试脚本坑也一并定位修正。

---

## 6. 客观指标与听评素材

### 6.1 本次真实分离指标（同一 53 分钟视频、同一区间 316.0~328.0s 广告对白段）

| 指标 | DirectML + hop 4s（主版本） | 纯 CPU + hop 4s（3 秒短区间 317~320s） |
|---|---|---|
| Provider 实际使用 | `DmlExecutionProvider` | `CPUExecutionProvider` |
| ONNX 会话初始化耗时（首次） | 16.12 s（首次运行范围内 16~27 s，复用会话为 0.0 s） | 16.12 s（worker 内新 CPU 会话） |
| 模型推理耗时（不含会话初始化与写盘） | 14.86 s（12 秒音频） | 2.86 s（3 秒音频） |
| 端到端总耗时（含初始化/写盘/校验） | 31.80 s | 19.66 s |
| 人声能量比（相对原混合） | −0.47 dB | −0.60 dB |
| 背景能量比（相对原混合） | −12.42 dB（背景峰值 0.085，非静音） | −11.33 dB |
| 人声波形峰值 / 背景波形峰值 | 0.2016 / 0.085（与 `report.json` 完全一致） | — |
| 背景 + 人声 与 原混合 重构 RMS 误差 | **4.93e-11** | 6.16e-11 |

> 速度说明：该段广告人声能量占原片约 88%（人声能量比 −0.47 dB），背景垫乐与音效能量占比小但峰值保留（0.085）。不同区间的耗时按实际 chunk 数与重叠率变化；3 秒单块区间缓存会话后推理可接近实时，但**首次会话初始化约 16~27 秒在两种 provider 下都存在**，界面已如实提示「首次启动约 25 秒，后续复用会话」。

### 6.2 供用户亲耳试听的导出样本

已导出到 `english-shadow/docs/stage3-evidence/audio/`（本次已在回复中一并作为文件卡片交付，可直接点击播放）：

| 文件 | 内容 |
|---|---|
| `original_mix_316-328.wav` | 原片 316~328 秒原始混合音频（对照基准，12 秒） |
| `original_voice_directml_316-328.wav` | DirectML 提取的 `Original Voice`（12 秒，对应应用内当前激活的主分离版本） |
| `background_directml_316-328.wav` | DirectML 提取的 `Background Audio`（12 秒，立体声残差背景） |
| `original_voice_cpu_317-320.wav` / `background_cpu_317-320.wav` | 纯 CPU 模式 317~320 秒产物对照（3 秒） |

听感评价（对白是否干净、背景音乐/环境音保留是否满意）请以您亲耳试听为准——自动化验证的是「真的分离了、文件与波形真实、播放路由准确」，不能替代人耳判断。

---

## 7. 已知问题与使用注意

1. **首次分离需初始化会话约 16~27 秒**：该开销来自 `onnxruntime-directml 1.24.4` 包本身，同一次应用运行内的后续分离复用会话为 0 秒重载；若先跑了字幕识别再分离，为遵守单大模型内存原则会释放分离会话，需重新初始化一次。界面已如实显示初始化状态而非伪造进度。
2. **中文输入法处于中文拼音组合态时会拦截单字母快捷键**：实测在输入框启用 IME 后，中文模式下的字母按键到达页面为 `key=Process / keyCode=229`（IME 候选输入）。快捷键管理器**不会把 229 误当 S 触发**，并写一条诊断日志。使用建议：输入文字后切到英文输入状态（如按 Shift）或先点击播放/按钮区域再按 `S`。阶段 5 快捷键设置中心可加输入法状态提示。
3. **分离仅覆盖当前分离区间**：区间之外没有对应的分离 stem；stem 试听在区间终点自动暂停。C 键正式学习片段选段属于阶段 4，届时将打通「C 选段 → 按 S 默认分离该片段」。
4. **测试版本目录较多**：多轮迭代验收共在 `Video_004/audio/separations/` 下留下 **27 个独立版本目录（合计约 103.9 MB）**，均遵守不覆盖策略，`history` 元数据保留最近 20 条。当前交接状态已切回主样本 `316.0~328.0s`（DirectML），背景音量恢复为 `0 dB` 且锁定，默认设备设置恢复为 `auto`（DirectML 优先）。如需清理多余测试版本目录，可在确认后删除未引用的测试版本（也可留待阶段 5 的存储清理功能处理）。
5. **源视频画面自带内嵌硬字幕**：截图中画面下方的中文字幕是用户提供的 `风骚律师 0101.mp4` 片源自带画面字幕，不是本应用烧录或叠加的（本应用字幕始终只在右侧独立字幕区显示）。
6. **未替代人耳的项（如实标注）**：自动化验证了各 `<audio>`/`<video>` 元素在对应模式下的播放/暂停状态、实际音量、`currentTime` 增量与零加载错误（即音频确实在被播放设备消费），但无法代替人耳确认扬声器听感；音量主观平衡、分离残响主观感受请用户亲自试听。

---

## 8. 技术限制

1. **Python 运行时与 ONNX 依赖**：当前 sidecar 与 worker 依赖开发期 `ai/venv`（Python 3.13 + onnxruntime-directml 等），尚未打包进安装包（与阶段 2 相同）。最终交付前需确定运行时打包策略（如嵌入式 Python 或随包运行时目录 + 按需安装器）。
2. **权重许可约束**：BandIt v2 speech ONNX 权重为 CC BY-SA 4.0，**不可随安装包直接打包分发**；本实现采用用户主动下载/导入 + SHA-256 校验 + 强制署名与许可证展示，符合保守合规策略。对分离产物本身的再分发请注意 CC BY-SA 4.0 相同方式共享义务。
3. **DirectML 驱动兼容**：DirectML 初始化异常时实现会自动回退 CPU（并在 `report.json` 与 `separation.provider` 中如实记录实际 provider），但回退路径在本机 DML 正常的情况下未触发（纯 CPU 模式已通过显式选择单独验证）。
4. **多声道人声限制**：模型只输出单声道 speech 头，对白为单声道双声部回放；背景声为立体声残差。强立体声声像的对白会被居中到双声道中央（不影响一般影视对白人声居中场景）。

---

## 9. 打包、安装包与外部资源嵌入说明（提前规划与杀软提示）

- **本阶段交付形态**：开发期 MSVC 桌面可执行文件 `english-shadow/src-tauri/target/debug/english-shadow.exe`（通过 `scripts/build-msvc.bat` 编译，已内嵌前端 `dist/`）。正式便携单文件 exe 与安装包（Inno Setup / NSIS 或 Tauri bundle）属于后续交付打包阶段任务，届时将提供标准安装向导、桌面快捷方式与卸载入口。
- **外部资源嵌入/随包携带方式**（避免安装后找不到文件）：
  - 前端静态资源：已由 Vite 构建并由 Tauri 嵌入 exe；
  - FFmpeg / FFprobe：目前开发期从 `.toolchain/ffmpeg/` 定位，正式打包时需随安装包放在 `ffmpeg/` 目录并在安装脚本中携带（已在 `media.rs` 搜索路径内）；
  - Python AI 运行时与 `ai/sidecar.py`、`separation_worker.py` 脚本：正式打包时必须随安装包携带运行时目录或提供首次引导安装器，不能只拷贝 exe（开发期靠向上查找 `ai/` 目录定位）；
  - AI 权重（Whisper / BandIt v2）：**不随包嵌入**，首次使用按需下载到 `%LOCALAPPDATA%\EnglishShadow\models\`，保证权重许可证合规。
- **Windows Defender / 杀软误报提示（必须知悉）**：未做代码签名的新编译 exe、内嵌脚本解释器或拉起 `ffmpeg.exe` / `python.exe` 子进程的桌面程序，在 SmartScreen 或部分国产杀软下可能出现「未知发布者」提示或启发式误报。建议：
  1. 正式发布使用 EV/OV 代码签名证书签名主程序与安装包；
  2. 用户遇到误报时在 Windows 安全中心「病毒和威胁防护 → 保护历史记录」中核实文件路径（仅限本仓库编译产物）并选择「允许在设备上」，或将安装目录加入排除项，不要关闭全局实时防护；
  3. 保持所有子进程走显式绝对路径与 `CREATE_NO_WINDOW` 参数（代码中已做到），不执行来路不明的脚本。

---

## 10. 证据文件清单

全部位于 `english-shadow/docs/stage3-evidence/`：

| 文件 | 内容 |
|---|---|
| `01-initial-ready.png` | 启动后分离面板与模型就绪状态 |
| `02-mix-waveform.png` | 原始混合音频提取与混合波形 |
| `03-range-configured.png` | 分离区间设置为 05:16 ~ 05:28（12 秒） |
| `04-separating-progress.png` | 分离进行中（阶段文案、进度条、取消按钮） |
| `05-focused-waveforms.png` / `05b-full-timeline-view.png` | 聚焦区间真实波形 / 全片全景视图对比 |
| `06-audition-background.png` / `07-audition-voice.png` / `08-audition-stems.png` / `09-audition-original.png` | 四种试听模式切换状态截图 |
| `10-second-version.png` / `11-after-cancel.png` | 第二分离版本与取消保护后界面 |
| `12-after-restart-bg.png` / `13-after-restart-voice.png` / `14-handoff-ready.png` | 重启后恢复与试听 / 最终交接状态截图 |
| `e2e-results.json` | 最终一轮 58 项断言的逐条结构化结果（PASS 58 / FAIL 0） |
| `project-before-stage3.json` | 阶段 3 测试前的 `project.json` 备份（用于追溯，不含在资料库中） |
| `audio/*.wav` | 供直接试听的 5 份真实分离与原始音频样本 |

---

## 11. 下一阶段计划（阶段 4：影子跟读系统）

按任务书第十六部分阶段 4 执行（待用户确认本阶段无误后再开始）：
1. **C 键选段闭环**：第一次 C 起点、第二次 C 终点（终点必须大于起点）、第三次 C 重新开始；多学习片段、片段列表、时间轴高亮、拖动调整边界、精确时间码修改；片段全部持久化；**统一撤销/重做历史（Ctrl+Z / Ctrl+Y）**。
2. **S 与 C 选段打通**：默认按当前选中片段区间执行音源分离（复用阶段 3 已验证的分离、缓存与多轨引擎）。
3. **V 键录音与五秒倒计时**：圆形动态 5 秒倒数动画（白字、描边进度、缩放淡入、每秒轻柔「叮」、结束提示，倒计时再按 V 取消）；倒计时结束后统一触发视频从片段起点播放与麦克风录音，到片段终点自动停止录音并暂停视频；录音中再按 V 提前停止并生成新版本（不覆盖旧版本）。
4. **多版本录音与原声/录音切换**：`Recording_01`、`Recording_02`… 独立 WAV 保存、时间戳、试听、切换、非破坏删除、Delete 规则、Ctrl+↑/↓ 在人声音轨（Original Voice / 个人录音）间循环切换（背景轨始终锁定常驻播放）。
5. 录音链路技术沿用阶段 0 设计：Web Audio `AudioWorklet` 采集 PCM 落盘 WAV（避免压缩延迟），输入电平与麦克风选择、手动延迟校准参数保留。

---

## 12. Git 版本管理记录（按用户要求执行）

- 仓库位置：工作区根目录（`main` 分支），同时跟踪 `english-shadow/` 与 `research/` 的源码、Schema、脚本、文档与截图证据；构建产物、`venv`、`node_modules`、ONNX 权重与原始大视频不入库。
- 本阶段相关提交（按执行顺序可追溯，未压缩、未改写历史）：
  - `0419182` / 基线 tag `git-baseline-20261224`：应用户 Git 要求建立版本管理基线（如实标注含阶段 0~2 成果与阶段 3 初期原型）；随后提交修正模型缓存目录忽略与 `.gitignore` 锚定规则。
  - `deaf8ac`：Python 侧 BandIt 分离、独立推理子进程隔离与协议测试。
  - `a29d0fb`：Rust 宿主分离命令、原始音频提取与真实波形缓存。
  - `6e1e596`：前端多轨流式试听引擎、真实波形时间轴与分离控制面板。
  - 后续测试修复与最终验收提交（含 `waveform` kind 映射修复、区间缩放聚焦、区间输入同步、测试脚本、阶段报告与证据）：合并为清晰可追溯提交并打阶段标签 **`v0.3.0-stage3`** 作为本阶段正式可回滚节点。
