# libmpv 与 English Shadow 音频系统整合报告

- **项目版本**：English Shadow v1.0.6
- **libmpv 运行时**：`.libmpv-runtime/official-lgpl-v0.42.0/libmpv-2.dll`（官方 mpv v0.42.0 LGPL 构建；`mpv_client_api_version()` 实测返回 `0x20006`，即 client API 2.6）
- **研究范围**：现有 `MultiTrackAudioEngine` 音频架构审查、libmpv 与原声/分轨/录音的整合原型（方案 A1/A2、方案 B）、`aid=no` vs `mute=yes` 与 `time-pos` / seek 实测、字幕时间轴供给与低 IPC 时钟方案、5.1 下混与录音兼容、单一音频链路不变量与可测试断言
- **严格边界声明**：全程只读生产源码，未修改 `src/`、`src-tauri/`、任何配置或 schema，未 `git add/commit/tag`，未修改 `%LOCALAPPDATA%\EnglishShadow` 下用户数据/模型；**未启动任何 GUI 窗口**，全部 libmpv 测试用 Python `ctypes` 调 C API（`vo=null`、`terminal=no`、`osc=no`、`config=no`、`load-scripts=no`、`force-window=no`、`sub-auto=no`、`sid=no`、`save-position-on-quit=no`、`resume-playback=no`），测试脚本与原始 JSON 结果只写在 `.libmpv-agent-work/C/`。
- **报告证据分级**：「代码事实」精确到文件/函数/行；「实测数据」来自 ctypes + `ao=null` / `ao=wasapi` 实跑及 Windows WASAPI 会话峰值查询；「设计/估算」明确标注为方案推演，不冒充实测。

---

## 0. 核心结论速览

1. **推荐采用方案 A1 + 片段模式 libmpv `mute=yes`（而不是 `aid=no`）**：
   - **全片 `full` 模式**：libmpv 直接解码并输出原片音轨（`aid` 指向选中音轨或 `"auto"`，`mute=false`），3 个分轨 `<audio>`（`bg`/`voice`/`rec`）全部 `pause()` 且 `volume=0`。这与现有 `full` 模式「只播未修改原始混合音、stem 全停」的语义 100% 对齐（`playModeModel.ts:59-71`）。
   - **片段 `clip` / 分离独立试听 / 录音采集模式**：libmpv 保持音轨选中，仅设 `mute=yes`（`aid` 保持 `"auto"` 或选中 ID 不变）；`bg` + 互斥的 `voice` 或 `rec` `<audio>` 继续走现有 WAV 资产链路，改由 libmpv 项目时间驱动漂移校正。
2. **为什么选 `mute=yes` 而不是 `aid=no`（两者实测时钟都准，但工程稳健性差距明确）**：
   - 两者在 `ao=null` 与 `ao=wasapi` 下 `time-pos` 都以墙钟速率推进（1x 回归斜率 `0.99983~1.00036`，1.5x 回归斜率 `1.4989~1.5003`），暂停 2 秒 `time-pos` 完全不动（2s 内 spread **0.0ms**）。**「`aid=no` 时钟会乱走」的猜测未被实测证实**。
   - 但 `aid=no` 彻底关闭音频解码与音频输出（`current-ao=None`、`audio-out-params=None`），时钟只能依赖视频输出节拍；一旦遇到 `aid=no` + `vid=no`（无音轨无视频轨）libmpv **立即卸载文件进入 idle**（`idle-active=true`、`path=None`、`time-pos=None`），完全没有时钟。`mute=yes` 保留 WASAPI 音频时钟，`vid=no` 时依然稳定推进（`time-pos` 步长中位数约 **19.96ms**），且退出片段只需 `mute=no`，无需重开解码器/AO，消除重新初始化爆音与约数十毫秒音频重启延迟。
3. **一个严重配置陷阱（实测）**：`ao="default"` 在 mpv v0.42.0 中会被当作字面驱动名查找，报错 `Audio output default not found!` / `Failed to initialize audio driver 'default'`，导致 **`current-ao=None`、无任何音频输出、Windows 活动音频会话数为 0，但 `time-pos` 照样按 1.002x 前进**；`mpv_initialize` 和 `FILE_LOADED` 也都正常成功。**生产代码要么不显式设置 `ao`（留空默认值，本机实测解析为 `wasapi`），要么显式写 `ao="wasapi"`，绝不能写 `ao="default"`，也不要在可听模式回退链里拼 `,null`**（WASAPI 故障时会静默落到 null 设备无声）。全片有声断言必须包含 `current-ao` 非空且非 `"null"`。
4. **防双重发声的核心根因**：现有 `audioEngine` 通过写 `video.muted` 静音「内置原声」（`audioEngine.ts:361,386`）。libmpv 的 `mute` 属性在 Rust 进程里，**完全不受 `video.muted` 或 `<video>` 卸载/暂停影响**。所有模式切换、`setRecordingCapture`、`setHoldMuted`、删除/切换/重命名项目、退出程序都必须显式操作 libmpv 的 `mute`/`pause`/`aid` 与 `stop`/`mpv_terminate_destroy`。
5. **seek 必须显式用 `"absolute+exact"`**：
   - 实测 `seek <目标> absolute` 与 `seek <目标> absolute+exact` 在本版本都精确落点（暂停落点误差中位数 4.1~5.6ms，受 41.708ms 视频帧 PTS 网格量化），但 **`absolute+keyframes` 落点前一个关键帧，最大偏早 10.248s**（本片 GOP 达 4.4~10.4s）。
   - **裸 `relative`（和不传 flag 的 `seek <v>`）默认是关键帧相对 seek**：正 delta 会落到目标**之后**的关键帧（`+5s` 目标实测偏晚 `+1.38s~+8.51s`）。**`exact` 单独作为 flag 是 `relative+exact` 而不是绝对定位**（从 `800.133s` 执行 `seek 1234.567 exact` 会跳到约 `2034.700s` = 当前位置 +1234.567s）。务必用 `"absolute+exact"`。
   - **`seeking=true` 期间 `time-pos` 会返回「乐观目标值」而非真实解码位置**：实测 seek 后 10ms 就返回目标 `1234.567`（`seeking=true`），等 `PLAYBACK_RESTART`（约 40~123ms）后关键帧 seek 才落到真实 `1232.689792`。字幕与分轨对齐在 `seeking` 期间禁止外推，必须等 `PLAYBACK_RESTART` 或 `seeking=false`。
6. **字幕低 IPC 方案**：`store.currentTime` 继续作为统一项目时间来源，但由 libmpv 驱动。推荐后端 Rust 线程以 **50ms 定时器 + `mpv_wait_event` 唤醒**读取 `time-pos`（20Hz，避免 `PROPERTY_CHANGE` 合并抖动），pause/seek/`playback-restart`/`file-loaded`/`end-file` 事件立即发。`store.currentTime` 以 20Hz 更新供句级字幕、时间轴播放头使用；**逐词高亮在活动字幕行内部用 `performance.now()` + rAF（16.7ms）从最新基准外推，不走 60Hz Zustand 全局面板重渲染**。10Hz 纯采样对 60ms 短词在 1x 下有约 40% 概率整词漏亮，在 1.5x 下概率升至约 60%。
7. **5.1 与录音完全兼容**：
   - libmpv `audio-channels=stereo`（注意属性名是 `audio-channels`，不是 `channels`）实测把解码出的 `5.1`（6ch）输出下混为 `audio-out-params` 的 `stereo`（2ch），运行时可切回 5.1；**该设置只作用在 libmpv 的 AO 上，完全不影响 `<audio>` 播放的 stem WAV、WebAudio 电平分析或麦克风采集**。
   - 麦克风采集的 `sourceNode` 只连到 `analyser`（未连 `ctx.destination`），不存在麦克风回放到扬声器的 WebAudio 回路；WebAudio 外放只有录音提示音 `playChime`（`osc → gain → ctx.destination`）。
   - 应用已有 `windows 0.62.2` 且启用了 `Win32_Media_Audio` 与 `Win32_Media_Audio_Endpoints`（`Cargo.toml:19-32`），`mic.rs:252-266` 已用 `IAudioMeterInformation`；三方防双发断言可直接在 Rust 侧落地，无需新增依赖。

---

## 1. 测试素材与测试条件（如实核对素材差异）

### 1.1 长片素材核对

任务描述中的「54 分钟 HEVC Main10 AAC6 长片」与 `english-shadow/test-media/风骚律师 0101.mp4` 不是同一个文件：

| 文件 | 时长 | 视频编码 | 音频编码 | 说明 |
|---|---:|---|---|---|
| `english-shadow/test-media/风骚律师 0101.mp4`（1,896,111,754 B） | `3185.182s`（53m05s） | H.264 High，1920×1080，`yuv420p`，24000/1001 fps | AAC-LC 48kHz **2ch 立体声** | 中文文件名；额外做了 UTF-8 路径 `loadfile` 烟测：正常加载、正常推进，用时 632ms（负载期） |
| `%LOCALAPPDATA%\EnglishShadow\Library\Video_002\source\original_video.mp4`（910,748,966 B） | **`3265.353s`（54m25.353s）** | **HEVC Main 10，`yuv420p10le`，1920×1080，24000/1001（23.976）fps** | **AAC-LC 48kHz 6ch `5.1`** | 本报告所有「54 分钟 HEVC Main10 AAC 5.1」实测均使用此文件（**只读打开，未写入该目录**） |

该片关键帧间隔很大且不均匀：例如 `1179.720s → 1188.562s`（间隔 8.84s）、`1199.824s → 1210.251s`（间隔 **10.43s**）。这直接解释了非精确关键帧 seek 的大偏差。

### 1.2 libmpv 测试初始化参数

所有 ctypes 实例通用配置（除表中单独标注项）：

```text
vo=null（杜绝任何视频窗口）、ao=null 或 ao=wasapi、hwdec=no（软件解码 HEVC Main10）
terminal=no、osc=no、osd-level=0、input-default-bindings=no、input-vo-keyboard=no
config=no、load-scripts=no、sub-auto=no、sid=no、force-window=no、idle=yes、keep-open=yes
save-position-on-quit=no、resume-playback=no、cache-on-disk=no、stop-screensaver=no
```

说明：
- 纯解码/时钟矩阵用 `ao=null`；真实音频输出时钟用 `ao=wasapi` 短时长测试（每轮约 20 秒）。
- 为避免打扰正在并行做窗口测试的同事与用户扬声器，真实 `ao=wasapi` 测试以 `mute=yes` 为主；仅 Windows 音频会话峰值正向对照组短暂用 `volume=3`（极低音量）验证非零峰值。
- `hwdec=no` 为软件解码；实测期间有其他子代理任务并发占用 CPU，因此 seek 延迟给出中位数与最小/最大值（长尾含负载抖动）。生产嵌入窗口/渲染 API 后建议在真实 VO 下复跑一遍暂停/seek/步长抽测（`vo=null` 不测试 GPU 渲染与 vsync 合成）。

---

## 2. 现有音频架构审查（精确到文件/函数/行）

### 2.1 `<audio>` 元素与 URL 来源全景

`MultiTrackAudioEngine` 在构造时创建 3 个**不挂载进 DOM**的 `HTMLAudioElement`（`audioEngine.ts:91-95`，`createAudioElement` 在 `:97-108`，`preload='auto'`，只监听 `error` 写日志）：

| 元素 | 字段定义/创建 | URL 来源链路 | 实际文件内容 |
|---|---|---|---|
| `bg` | `audioEngine.ts:61, 92` | `store.refreshAudioSources`（`store.ts:437-458`）调 `api.resolveSeparationAudio` → 后端 `resolve_separation_audio`（`src-tauri/src/separation.rs:944-974`）返回 `background` 绝对路径 → `store.configureEngineTracks`（`store.ts:460-477`）在 `hasPlayableSeparation` 为真且 `bgAbs` 存在时用 `convertFileSrc(bgAbs)` 生成 `bgUrl`（`:471`）→ `audioEngine.configureBase`（`audioEngine.ts:137-151`）→ `swapSource`（`:163-175`）设置 `src` 并 `load()` | 分离产物 `background.wav`（局部区间 WAV，只含 `[rangeStartSec, rangeEndSec]`） |
| `voice` | `audioEngine.ts:62, 93` | 同上，`sources.voice` → `voiceUrl`（`store.ts:472`）→ `configureBase`（`audioEngine.ts:146-149`）→ `swapSource` | 分离产物原人声 WAV（只含分离区间） |
| `rec` | `audioEngine.ts:63, 94` | `store.preloadRecordingUrls`（`store.ts:479-509`）对每条未过滤录音 `relPath` 调 `api.resolveProjectMediaAbs` → `convertFileSrc(abs)` 写入 `recordingUrls[recordingId]`（`:493-495`）；`enterClipFollow`（`store.ts:536-546, 566`）把 `recUrl` 传给 `enterClip`（`audioEngine.ts:181-188`）或 `updateClipSession`（`:324-329`）换 `rec.src` | 个人录音 WAV。前端 `MediaRecorder` 产出 `webm/opus` 或 `mp4`/`ogg`（`recordingStore.ts:274-298`），后端 `write_recording_wav` 转成 WAV 落盘 `recordings/<clipId>/<rec_id>.wav`（`src-tauri/src/clips.rs:1534-1630`，相对路径见 `:1560`） |

**第 4 个独立 `<audio>`（极易漏审）**：
- `src/components/MicSettingsPanel.tsx:502-508` 有 `<audio id="es-mic-test-player" src={testUrl} controls autoPlay>`，用于设置中心试听刚录好的麦克风测试 WAV（`convertFileSrc(info.wavPath)`，`recordingStore.ts:1041-1047`）。
- 它**不在 `MultiTrackAudioEngine` 管理内**，播放前不会暂停主播放器或 stem；其 `currentTime` 引用（`MicSettingsPanel.tsx:521,525,539`）是测试录音自己的进度，**迁移时绝不能改成 libmpv 时间**。

另外，后端确实会提取 `audio/original_mix.wav`（`ORIGINAL_MIX_REL`，`separation.rs:25`），`resolve_separation_audio` 也通过 `mixed` 字段返回了它的绝对路径（`separation.rs:950-958`），前端 `store.audioSources.mixed` 也存了下来；**但 `store.configureEngineTracks`（`store.ts:464-476`）完全没有读取 `sources.mixed`**，现有生产代码没有任何一个 `<audio>` 播放 `original_mix.wav`。分离模型里的 `computeMixPlan` / `computeStopTime` / `computeStartTime`（`separationModel.ts:157-281`）除单元测试外已无调用方，现行播放由 `playModeModel.ts` 的 `PlayMixPlan` 驱动。

### 2.2 各模式混音计划与「声音到底从哪来」

纯函数 `computePlayMixPlan(input, timelineNowSec)` 在 `src/modules/playModeModel.ts:107-175`，`FULL_MIX_PLAN` 在 `:59-71`；`applyRecordingCapturePlan` 在 `:209-220`。`audioEngine.currentPlan()`（`audioEngine.ts:365-378`）把后一个函数包在外面；`applyPlan()`（`:380-401`）应用到 `<video>.muted` 和 3 个 `<audio>`。

| 场景 | 当前 `<video>` 原声 | `bg` `<audio>` | `voice` `<audio>` | `rec` `<audio>` | 当前真实发声来源 |
|---|---|---|---|---|---|
| **全片 `full`（未分离）** | `videoMuted=false`（`muted=false`） | `bgActive=false`，`volume=0`，`pause()` | `false`，`0`，`pause()` | `false`，`0`，`pause()` | **只来自 `<video>` 原片混合音** |
| **全片 `full`（已分离）** | `videoMuted=false`（分离结果不劫持全片） | `false`，`0`，`pause()` | `false`，`0`，`pause()` | `false`，`0`，`pause()` | **仍然只来自 `<video>` 原片混合音**（不是 `original_mix.wav`，也不是 bg+voice 重混） |
| **片段 `clip`：`voiceSource='original'`** | `videoMuted=true` | 当 `separatedReady && bgTrackExists && inSepCoverage` 为真才激活，音量 = `gainDbToVolume(track.gainDb)`（`playModeModel.ts:119-123,151`） | 满足 `separatedReady && voiceTrackExists && !voiceGroupDeleted && inSepCoverage` 时激活（`:137-139`） | `false`，`0`，`pause()` | `bg` WAV + `voice` WAV；若越出分离覆盖区间则 **`<video>` 静音且无 stem，变无声** |
| **片段 `clip`：`voiceSource=<recordingId>`** | `videoMuted=true` | 同上的 bg 规则（仍要求 `inSepCoverage`） | `false`，`0`，`pause()`（与 rec 严格互斥，`:125-149`） | 当 `recordingRelPath` 非空、录音轨未删、`!voiceGroupDeleted` 且 `recLocal < recDur - 0.02` 时激活（`:140-149`，**不要求 `separatedReady`**） | `bg`（若区间内）+ `rec` 录音 WAV；越出分离区间时只有录音、没有背景声 |
| **独立试听 `solo='background'`** | `videoMuted=true` | `bgActive`（区间内） | 强制 `false`（`:131-132`） | `false` | **只有背景声 `bg`** |
| **独立试听 `solo='originalVoice'`** | `videoMuted=true` | 强制 `bgActive=false`（`:133-134`） | `originalVoiceActive`（`:135-136`） | `false` | **只有原人声 `voice`** |
| **录音采集 `captureRecording=true`** | `videoMuted=true` | 保留 `bgActive`（只播背景声与画面时序） | 强制 `false`、音量 `0` | 强制 `false`、音量 `0` | **只有背景声 `bg` 外放**（`playModeModel.ts:209-220`） |

覆盖与增益细节：
- `inSepCoverage` 判定为 `rangeEnd > rangeStart && t >= rangeStart - 0.03 && t < rangeEnd - 0.02`（`playModeModel.ts:113-116`）。
- `exceedsSeparationRange` 在 `playModeModel.ts:157-160,173` 被计算出来，但全项目 grep 没有任何 UI/引擎消费者读取它——片段超出分离区间时不会弹任何警告，而是静悄悄少人声/少背景声。
- 增益转换 `gainDbToVolume`（`separationModel.ts:82-86`）：`<= -60dB` 为 `0`，`>= 0dB` 截为 `1`，其余 `10^(dB/20)`。音量淡入为 `0 → 0.45×目标 → 目标`，间隔约 40ms（`setVolumeSmooth`，`audioEngine.ts:484-513`）。
- 非激活辅助轨统一走 `deactivateAux`（`audioEngine.ts:467-476`）：**先 `volume=0` 再 `pause()`**，并把 `playbackRate` 归回 `1`。`pauseAllAuxiliary`（`:515-519`）对三个元素全部调用 `deactivateAux`。

### 2.3 本地时间公式与漂移校正

1. **stem 本地时间** `stemLocalTime(timelineSec, rangeStartSec, stemDurationSec)`（`separationModel.ts:245-249`）：
   - `local = timelineSec - rangeStartSec`；若 `stemDuration` 有效则 `clamp(local, 0, stemDuration)`，否则 `max(0, local)`。
   - 调用处：`audioEngine.ts:389-390`（`applyPlan`）与 `:540-541`（`syncActiveMedia`）。因为 stem WAV 只包含 `[rangeStartSec, rangeEndSec]` 片段，必须减去 `rangeStartSec`。
2. **个人录音本地时间** `recordingLocalTime(timelineSec, clip)`（`playModeModel.ts:101-104`）：
   - `t - clip.startSec + recordingDelayMs / 1000`。
   - `recordingDelayMs > 0` 表示用户声音录得偏晚，回放时读录音的位置**提前** `delayMs` 来对齐画面（注释 `:96-99`；`clipStore.ts:469` 限制延迟范围为 `-2000..+2000ms`）。
   - `applyAux`（`audioEngine.ts:434-440`）：若 `localRaw < -0.06`（还没到录音起点）或 `localRaw >= maxLocalDuration - 0.02`（录音文件已播完），**直接暂停该 `<audio>` 且 `volume=0`，绝不循环播放或错位播放**（`maxLocalDuration` 见 `:399,407-412`）。
3. **漂移校正 `computeDriftCorrection(stemTime, expectedTime)`**（`separationModel.ts:230-242`）：
   - `diff = expectedTime - stemTime`，`abs(diff) > 0.15s` → `{ action: 'seek', targetTime: max(0, expectedTime) }`；
   - `0.035s < abs(diff) <= 0.15s` → `{ action: 'rate', rate: round3(clamp(1 + diff*1.5, 0.95, 1.05)) }`；
   - `abs(diff) <= 0.035s` → `{ action: 'ok', rate: 1 }`。
   - 执行处 `applyAux`（`audioEngine.ts:428-464`）：每 tick 先把 `el.playbackRate = rate`（基准速率，`:442`），`seek` 分支写 `el.currentTime = targetTime` 并复位基准速率（`:449-451`），`rate` 分支在 `!video.paused` 时写 `el.playbackRate = clamp(rate * d.rate, 0.5, 2.5)`（`:452-453`）。元数据未就绪抛错会被 `try/catch` 吞掉下个 tick 重试（`:455-457`）。

### 2.4 片段自动暂停、长按快进/快退、播放状态同步

- **片段自动暂停**：`tick` 在 rAF 循环里执行（`startLoop`，`audioEngine.ts:619-631`；仅 `!video.paused` 时继续）。当 `stopAtSec !== null && vt >= this.stopAtSec - 0.025`（`:682`）时，先写遥测、置 `autoPausing=true`，然后 `video.pause()` + `pauseAllAuxiliary()`（`:684-690`）。即**在终点前 25ms 提前停，非循环**。
- **暂停后再播**：`playFromTransport`（`audioEngine.ts:260-287`）在 clip 模式下若当前位置 `< clip.startSec - 0.05` 或 `>= clip.endSec - 0.05`，把 `currentTime` 拨回 `clip.startSec` 再从头播；暂停 2.5 秒遥测窗口见 `:696-698`。到终点暂停后 `playMode` 仍保持 `'clip'`（`playModeModel` 与 store 不自动退出）。
- **定位出界自动退出片段**：
  - `audioEngine.seek(seconds)`（`audioEngine.ts:289-317`）：目标超出 `[start-0.05, end+0.05]` 时立即把引擎内 `mode` 改回 `'full'` 并回调 `onPlayModeAutoChanged('full')`（`:296-305`），回调由 `VideoPlayer.tsx:89-91` 接到 `store.syncPlayModeFromEngine`（`store.ts:610-616`）。
  - `handleVideoSeeked`（`audioEngine.ts:593-606`）另用 `±0.1s` 容差兜底。两套阈值（0.05s 与 0.1s）略有差异，迁移时可统一为 `0.05s`。
- **长按快退/快进**（`playerController.ts`）：
  - `startForwardHold(rate=2)`（`:51-59`）：记录 `wasPlayingBeforeHold`，`audioEngine.setHoldActive(true)`，设 `video.playbackRate = rate` 并播放（**不静音**）；快捷键在 `App.tsx:107` 绑定为 2x。
  - `startReverseHold(rate=2)`（`:65-88`）：`wasPlayingBeforeHold` 记录、`holdActive=true`，**先 `video.pause()`，再 `setHoldMuted(true)`**，rAF 里按墙钟 `delta` 递减 `getVideoProjectTime() - rate*delta` 并反复写 `video.currentTime`（`:74-86`），到 `0` 停住。音频侧 `setHoldMuted`（`audioEngine.ts:358-363`）把 `holdMuted` 置真并使 `video.muted = true`；`applyAux` 遇到 `rate < 0 || this.holdMuted` 时 `el.pause()` 后返回（`:428-432`，注意这里**只 pause 不清零 volume**）。
  - `stopHold`（`playerController.ts:91-109`）：恢复 `playbackRate=1`、`holdActive=false`、`holdMuted=false`、`audioEngine.refreshAudioState()`（按当前 full/clip 恢复静音与 stem 状态），若长按前在播则 `video.play()`。

### 2.5 当前播放头时间写入链（为何迁移改一处不够）

当前 `store.currentTime` 是 `<video>.currentTime` 经 `mediaTimeToProject` 的镜像，存在多路写入：
1. `VideoPlayer.tsx:107-112` `handleTimeUpdate`（`onTimeUpdate` JSX 绑定在 `:155`）写 `setCurrentTime(mediaTimeToProject(el.currentTime))` 并调 `persistProjectUi()`（持久化节流 800ms，`store.ts:1250-1270`）。
2. `audioEngine.tick`（`audioEngine.ts:674-679`）每 ≥50ms（约 20Hz）调 `onFrameTime(vt)`，`VideoPlayer.tsx:85-88` 将其写进 `useAppStore.getState().setCurrentTime(sec)`。
3. 暂停时 `handleVideoPause`（`audioEngine.ts:578`）、`onEnded`（`VideoPlayer.tsx:167`）补推最终时间。
4. 主动 seek：`store.seekTo(seconds)`（`store.ts:1114-1117`）先调 `playerController.seekTo`（`playerController.ts:40-43` → `audioEngine.seek`）再 `set({ currentTime: seconds })`；但 `Timeline.tsx:431-432` 拖动同时调用 `seekTo(next)` 与 `setCurrentTime(next)`。若迁移后 `setCurrentTime` 仍只改 store 不驱动 libmpv，外部直接调 `setCurrentTime` 会造成 store 与 libmpv 位置不一致。

`mediaTimeMap.ts:1-126` 负责「项目时间（原视频时间轴）↔ HTMLVideoElement 媒体时间」的换算（代理模式纯平移、scale=1）。**libmpv 直接播放原始 MP4 后不再存在代理零点偏移，项目时间即 libmpv `time-pos`（建议显式 `rebase-start-time=yes` 并用非零 start_time 素材验收）**；`mediaTimeToProject/projectTimeToMedia` 应收敛进 legacy `<video>` 适配器内部，不再散落在 `audioEngine` 和 store 各处。

---

## 3. 全项目 `video.currentTime` / `<video>` 状态引用清单与迁移改动点

以下为 grep 核实的完整清单（不含 `AudioContext.currentTime`、分轨 `<audio>.currentTime` 和 mic 测试播放器自身 `currentTime`，这三类在后面单独说明防误改）。

### 3.1 `audioEngine.ts`（必须整体改为依赖主时钟/主传输接口，不再持有 HTMLVideoElement）

| 行号 | 当前代码/行为 | 迁移改法 |
|---|---|---|
| `60, 114-134` | `private video: HTMLVideoElement \| null`；`attachVideo` 绑定/解绑 `play/pause/ended/seeked/ratechange` 5 个 DOM 事件 | 改为 `attachMaster(master: MasterPlaybackAdapter)`；监听后端推送的 `pause/unpause/playback-restart/file-loaded/end-file/speed-changed` 事件（注意防重入与回调循环） |
| `156, 193-200, 213-214` | `resetToFull` 里 `video.pause()`；`enterClip` 读 `video.currentTime` 判起播点并写 `video.currentTime = projectTimeToMedia(startAt)`、负 `playbackRate` 归 1、`video.play()` | 全部换成 master 适配器：`getTimeSec()`、`isPaused()`、`setSpeed(1)`、`seekAbsoluteExact(startAt)`、`play()`；起播时间域直接是项目时间（去掉 `projectTimeToMedia`） |
| `230-238, 245-256, 266-283, 292-295` | `exitClip` 位置读取；`togglePlay`/`pauseManual`/`playFromTransport` 的 `video.paused`、`video.currentTime` 读写、`video.play()`；`seek` 里 `video.duration`/`video.currentTime` | 改为 `master.isPaused()`、`master.getTimeSec()`、`master.getDurationSec()`、`master.pause()`/`play()`、`master.seekAbsoluteExact()` |
| `361, 375, 386` | `setHoldMuted` 写 `video.muted`；`currentPlan` 用 `video.currentTime`；`applyPlan` 写 `video.muted = holdMuted || plan.videoMuted` | 核心改造：把 `video.muted` 映射为 **libmpv `mute`**，表达式 `holdMuted \|\| plan.videoMuted`（`applyRecordingCapturePlan` 已把 `videoMuted` 在采集期置 true）；发送给 Rust 时必须走串行化音频状态命令，不能与 `<audio>` 取消静音乱序 |
| `428, 434, 445, 452, 459, 522` | `applyAux`/`kickActiveMedia` 读 `video.playbackRate`、`video.paused`、`mediaTimeToProject(video.currentTime)` | `rate = master.getSpeed()`（libmpv 属性名是 `speed` 不是 `playbackRate`），主时间取 `master.getTimeSec()` |
| `523-534` | `kickActiveMedia` 只根据 `video.paused` 与 plan 启动 `<audio>`，不检查 `src` 之外的就绪与 transition 锁 | 增加 `transitioning` / `seeking` 守卫：主视频 seek 未完成（`seeking=true`）时不要按旧时间起播 stem；seek 完成（`PLAYBACK_RESTART`）后统一 `syncActiveMedia(true)` 再启动 stem |
| `540-545, 570, 578, 580, 596, 610-612` | `syncActiveMedia`、日志与遥测、`handleVideoSeeked`/`handleVideoRateChange` 读 `video.currentTime/playbackRate` | 改用 master 时间与 master `speed`；`speed` 改变由后端属性事件主动推送触发，代替 DOM `ratechange` |
| `623, 645, 657, 665, 674` | rAF 循环条件、`resetTelemetry`/`emitTelemetry`/`tick` 的 `video.paused/currentTime` | 改为 `master.isPaused()` 与 `master.getTimeSec()`（或缓存基准+外推）；rAF 停止条件同时考虑 seek/转场锁 |

### 3.2 `playerController.ts`

- `:9-28`：`video` 模块变量、`attachVideo`、`getVideo()`、`getVideoProjectTime()`（`:27` 读 `video.currentTime`）。
  - 迁移：保留导出函数名可减少调用方改动，但 `getVideoProjectTime()` 改为返回 libmpv 项目时间（`master.getTimeSec()`，不再经 `mediaTimeToProject`）；新增 `getTransportState()` 替代外部对 `video.paused/ended` 的直接访问；`getVideo()` 只留给 legacy 诊断或彻底废弃。
- `:34-48`：`togglePlay`、`seekTo`、`seekBy` 以 `if (!video) return` 做守卫——没有 `<video>` 就会直接拒绝执行。改为检查 master 是否已加载。
- `:51-59`：`startForwardHold` 改设 libmpv `speed = rate`（实测 `speed` 属性生效；`audio-pitch-correction` 默认 `"yes"`，2x 时保持音高，与 HTML5 `playbackRate` 默认保调一致）。
- `:65-88`：`startReverseHold` 改为 `master.pause()` + `master.setMuted(true)`（`holdMuted` 同步写 libmpv `mute`），用前端累计器维护 `holdTargetT` 并**带背压地**发 `seek <t> absolute+exact`（实测无背压每 50ms 发一次精确 seek 时 20 步花了 `2.70s` 墙钟才走完名义 `1.0s` 媒体回退，达到的回退速率只有 `0.70x`；带 `PLAYBACK_RESTART`/`seeking=false` 背压或 80~100ms 节流才不会再堆积）。hold 期间 UI 显示累计器位置，`stopHold` 时做最后一次精确 seek 对齐。
- `:91-109`：`stopHold` 改为 `master.setSpeed(1)`、清 hold 标志、原子恢复音频路由（避免先 `setSpeed(1)` 后 `refreshAudioState()` 两次异步 IPC 之间出现瞬态错误音量/静音）。

### 3.3 `store.ts`

- `:60,65,67,137`：`videoUrl`、`playing`、`currentTime`、`pendingSeekSec` 字段。libmpv 模式下 `videoUrl`（`convertFileSrc` 得到的 `http://asset.localhost/...`）**不能传给 libmpv `loadfile`**——`asset.localhost` 是 WebView2 自定义 URI 协议处理器，不是 Rust 进程可访问的真实 HTTP 服务。必须把 `resolve_project_video` 返回的原生绝对路径 `absolute`（`store.ts:935-936` 转换前的 `absolute`）传给 Rust libmpv。中文原始路径已实测 UTF-8 `loadfile` 正常。
- `:358,361,423-424,434,441-476`：`applyServerProjectPreservingPlayback` 中 `audioEngine.exitClip/releaseRecordingSource/updateClipSession/refreshAudioState/configureBase` 调用。换引擎接口后保持调用语义不变，但须确保底层控制的是 libmpv `mute` 和 libmpv `seek`。
- `:479-509`：`preloadRecordingUrls` 继续用 `convertFileSrc(abs)` 给 `<audio>` 播放本地录音 WAV（WAV 走 asset 协议是 Chromium 内部协议，不受 libmpv 影响）。
- `:511-576`：`enterClipFollow`（异步解析 `recUrl` 分支 `:541-547` 有跨项目竞态：URL 解析 Promise 返回时只更新了 URL 并直接 `enterClip`，未核对 `projectId`/`clipId` 是否仍有效——建议借迁移加 `projectId` 与操作序号校验）。
- `:601-608`：`exitClipMode` 调 `audioEngine.exitClip()` 后把 `s.currentTime` 重新塞回 store。libmpv 模式下应使用 libmpv 当前 `time-pos`（而不是可能滞后 50ms 的 store 缓存）做保留位置参考。
- `:618-646`：`enterStemAudition` 读 `s.currentTime`（`:637`）判断试听起点——改用主时钟精确时间更稳。
- `:824-896, 926-976, 1010-1092, 1190-1198`：删除项目（`:830-833` 卸载 `<video>` 等 350ms 释放文件句柄）、`openProject`（`:931` `resetToFull`、`:935-936` `resolveProjectVideo`、`:944` `videoUrl`、`:946` `lastPlayheadSec`、`:972` `mediaCompatStore.startForProject`）、重命名项目（`:1020-1022, 1028-1032` 读 `video.currentTime` 和 `!video.paused`，`:1065-1066, 1086-1087` `getVideo()` 判暂停）、资料库根目录切换（`:1195` `resetToFull`）。
  - 迁移重点：libmpv 进程内句柄不随 `<video>` DOM 卸载而释放。**切项目/删除/重命名前必须先向 libmpv 发 `stop`（或 `loadfile replace`）并等待旧流释放确认**，否则 Windows 下重命名文件夹/移入回收站仍会因 libmpv 持有 MP4 文件句柄失败；项目重命名恢复播放时用 `master.isPaused()` 而不是 `getVideo().paused`。

### 3.4 `mediaCompatStore.ts` 与 `nativePlaybackProbe.ts`

- `mediaCompatStore.ts` 直接读/写 `<video>` 位置或播放状态的位置：
  - `:80-100` Host 接口 `getVideoElement()` / `getVideoUrl()`；`:257-259` `beginProxyInternal` 读 `videoEl.paused && videoEl.ended`；`:321-323` `hostIsPlaying` 读 `!videoEl.paused`。
  - `:370` 注释和 `:371` 用 `h.getCurrentTimeSec()`（store `currentTime`）做转码期间用户拖动优先级参考（`:119-120`、`:1115` 同样读 store）。
  - `:388-393, 574-579, 635` 通过 `patchStore({ videoUrl, playing, currentTime })` 驱动换源。
  - `:802-918` `handleMainVideoLoadedMetadata(element)`：读/写 `element.currentTime`（`:808, 818, 832, 846-848, 857, 885, 910`）、读 `element.duration/videoWidth/paused`、监听 `seeked`（`:888-892`）后延迟恢复播放。
  - `:1133-1137` `currentMainVideoProjectTime`、`:1139-1223` `__esMediaCompatDiagnostics`（`:1205-1206` 读 `el.currentTime`、`:1232` 读 `!el.paused`）、`:1235-1237` `getProjectTimeFromMediaElement`。
- `nativePlaybackProbe.ts`：在隐藏但挂在页面上的 `<video>`（`:110-118`）上测试 `currentTime` 定位与推进（`:284, 312, 371, 402, 421, 426`）。
- **迁移决策建议**：正式采用 libmpv 后，HEVC Main10 等编码由 libmpv/FFmpeg 直接解码，**不再需要 WebView2 原生三关探测与 H.264 代理转码兜底**。应让 `startForProject`（`store.ts:972`）在 libmpv 路径下不再走 `probeNativePlayback` 与代理生成（或仅保留 FFprobe 元信息展示与多音轨列表）。这同时消除了隐藏 `<video>` 与 libmpv 并发抢解码/发声的风险（见第 4 节）。`mediaTimeMap` 若留作 legacy 回退也应只在该回退分支生效。

### 3.5 `SubtitlePanel.tsx`、`Timeline.tsx`、`ClipPanel.tsx`、`SeparationPanel.tsx`、`App.tsx`

| 文件与行 | 现状 | 迁移影响与做法 |
|---|---|---|
| `SubtitlePanel.tsx:182-183` | `currentTime = useAppStore(s => s.currentTime)`，`seekTo = useAppStore(s => s.seekTo)` | `store.currentTime` 保持统一项目时间来源（由 libmpv 更新），因此组件层基本无需改订阅接口 |
| `SubtitlePanel.tsx:228-230, 636, 1545` | `syncTime = currentTime - activeOffsetMs/1000`；`findActiveCueIndex(cues, syncTime)`；辅轨 `findActiveCueIndex(secCues, currentTime - secOffset)` | 公式原样保留，输入换成 libmpv 项目时间。`offsetMs` 正负语义不变（字幕延后显示则 `currentTime - offsetSec`，点击回跳加 `+offsetSec`） |
| `SubtitlePanel.tsx:794-804, 1786, 1899, 1902` | `handleCueSeek`：`target = Math.max(0, cue.startSec + offsetSec)` → `seekTo(target)`；绑定在时间戳按钮、整行/正文点击与 `Enter` 键 | 所有字幕点击跳转共用 `store.seekTo` → `audioEngine.seek` → `seek target absolute+exact`。搜索结果也走同一 `handleCueSeek`（搜索结果只是 `displayItems` 过滤映射，`:642-647`） |
| `SubtitlePanel.tsx:1748-1756` | `activeWordIdxForRow = isActive && displayWords ? findActiveWordIndex(displayWords, syncTime) : -1`（仅激活行计算词索引） | `findActiveWordIndex` 内部已有 `t = timeSec + 0.02` 的 20ms 提前量（`subtitleModel.ts:571`），且按 `startSec` 二分、词一直持续到下一词开始（`:568-586`）。建议仅对激活行加本地 rAF 外推词时间（见第 7 节），避免全列表 60Hz 重渲染 |
| `Timeline.tsx:86, 425-433, 517-534, 892` | `currentTime` 读 store；`seekFromPointer` 调 `seekTo(next)` 与 `setCurrentTime(next)`；点轨 `enterClipFollow`；右键菜单 `seekTo(cm.clickTime)` | 拖动进度条必须统一走 `store.seekTo` → libmpv `seek absolute+exact`；拖动期间若要防 IPC 风暴可在拖动中只更新本地预览 store 值、松手时精确 seek（或 30Hz 节流 `seek`），但松手必须发一次 `absolute+exact`。`setCurrentTime` 不再作为用户 seek 入口 |
| `ClipPanel.tsx:527, 649, 819, 837, 878, 949`；`SeparationPanel.tsx:22, 353` | 片段跟读 `enterClipFollow` 与 `seekTo(clip.startSec)` / `seekTo(sepRangeStart)` | 都汇聚到 `audioEngine.enterClip` / `seekTo`，替换底层为 libmpv `absolute+exact` 即可 |
| `clipStore.ts:137-139` | `markByCKey` 用 `getVideo()` 的 `video.currentTime`（经 `mediaTimeToProject`）作为 C 键打点时刻，取不到 video 才回退 `main.currentTime` | 改为 `getVideoProjectTime()`（重定向到 libmpv 精确时间）或 `master.getTimeSec()`，避免 `<video>` 移除后一直回退到滞后 50~100ms 的 store 缓存 |
| `App.tsx:95-108` | 快捷键调 `togglePlay`、`seekBy(±5)`、`startForwardHold(2)`、`startReverseHold(2)`、`stopHold` | 无需改键位逻辑，替换 `playerController` 实现即全部生效 |
| `App.tsx:135-142` | 注册 `MediaCompatHost`：`getVideoElement: () => getVideo()`、`pauseAudioEngine`/`resumeAudioEngine` | 改为面向 master 传输接口的 Host（或退役代理 Host 后简化） |

---

## 4. 双重发声风险全表（libmpv 默认开原声时会和什么重叠）

> 根因：libmpv 在 Rust 进程内通过 WASAPI 直接输出 PCM，**不是 `<video>` 的音轨**。`video.muted`、`video.pause()`、移除 DOM `<video>` 对 libmpv 声音**没有任何约束力**。

| # | 重叠双方 | 触发条件/场景 | 听感/危害 | 代码依据 |
|---|---|---|---|---|
| 1 | **libmpv 原声 × 旧 `<video>` 原声** | libmpv 已输出原声，但旧 `<video>` 仍挂载且在 `full` 模式 `videoMuted=false` 未暂停；或 `audioEngine` 仍按旧逻辑调 `video.play()` | 同一段原片混音两路解码、两个独立音频时钟（毫秒级相位差与漂移），产生明显**重音、回声、梳状滤波与响度翻倍** | `playModeModel.ts:59-62`（`videoMuted:false`）、`audioEngine.ts:213-214, 281, 386`、`VideoPlayer.tsx:145-185` |
| 2 | **libmpv 原声 × `voice` 分轨 `<audio>`（及 `bg`）** | `clip` 且 `voiceSource='original'`、或 `solo='originalVoice'` 试听时 libmpv 未设 `mute=yes` | 原片混合音里已有演员人声与背景乐，再叠加分离人声 stem → 人声双重发声；原片背景乐与分离背景乐也叠加。若还有延迟差像「合唱/回音」 | `playModeModel.ts:137-139, 164`、`audioEngine.ts:390` |
| 3 | **libmpv 原声 × `rec` 个人录音 `<audio>`** | `clip` 且 `voiceSource=<recordingId>` 时 libmpv 未静音 | **演员原声与用户自己的跟读录音同时外放**；`delayMs` 存在时录音和原声错开几十~几百毫秒，完全失去对比跟读意义 | `playModeModel.ts:140-149, 164`、`audioEngine.ts:393-400` |
| 4 | **libmpv 原声 × `bg` 分轨 `<audio>`（或 solo bg）** | `solo='background'` 只播背景声试听、或录音采集保留背景声时 libmpv 未静音 | 单独背景声试听却混入演员原人声，试听失真；录音采集时演员声音外放 | `playModeModel.ts:131-134, 165`、`store.ts:618-645` |
| 5 | **libmpv 原声直接串入麦克风（非纯听感重叠）** | `recordingStore` 开始录音只调 `setRecordingCapture(true)`，而它最终只写 `video.muted = true` | 演员原声经扬声器被麦克风收进新录音版本，污染录音且后续回放更乱。即使 `applyRecordingCapturePlan` 返回 `videoMuted:true` 也管不到 libmpv | `playModeModel.ts:209-220`、`audioEngine.ts:348-352, 386`、`recordingStore.ts:431-438` |
| 6 | **长按快退/切出 hold 瞬态重叠** | `setHoldMuted` 只写 `video.muted`（`:361`）；`stopHold` 先改 `playbackRate` 再异步刷新状态 | 长按回退时 libmpv 原声还在响；`stopHold` 瞬间 libmpv 原声已恢复而旧 stem 还没 `pause()` → 短暂双声 | `audioEngine.ts:358-363`、`playerController.ts:91-108` |
| 7 | **组件卸载/切项目/删除/重命名后「孤儿 libmpv 继续发声」** | React 卸载 `<video>` 或 `videoUrl=''` 触发 `attachVideo(null)`；切项目只调 `audioEngine.resetToFull()` | `audioEngine` 只停 3 个 `<audio>` 和 `<video>`，libmpv 仍在 Rust 进程里播旧文件 → **跨项目串音、关窗口后还有声音**、旧文件被锁定无法移动/改名 | `audioEngine.ts:114-125, 154-161`、`store.ts:830-833, 931, 1029-1032`、`main.rs:2083-2088`（目前退出钩子只关 sidecar/export/proxy） |
| 8 | **旧 `nativePlaybackProbe` 隐藏 `<video>` × libmpv** | libmpv 模式若仍跑 `mediaCompatStore.startForProject`（`store.ts:972`） → `probeNativePlayback`（`mediaCompatStore.ts:604-608`） | 隐藏探针与主播放并发读同一 MP4。探针 `nativePlaybackProbe.ts:294-295` 显式设 `el.muted=false; el.volume=1.0`，依赖随后的 `createMediaElementSource` 改道到 `zeroGain=0`（`:298-305`）。若 `:294` 之后的 WebAudio 连接抛异常，`:306-309` 的 `catch` **不会把 `el.muted` 改回 true**，随后 `:322` `el.play()` 就会**外放探针原声** | `nativePlaybackProbe.ts:114-118, 290-322, 153-181`、`mediaCompatStore.ts:604-608` |
| 9 | **第 4 个 `<audio>` `#es-mic-test-player` × libmpv/stem** | 设置中心测试录音完成后 `<audio autoPlay>` 自动播放（`MicSettingsPanel.tsx:502-508`）或点「重新试听」（`:537-543`） | 测试录音与 libmpv 原声（或片段 stem）同时播放；它不是 `bg/voice/rec`，不受 `audioEngine.pauseAllAuxiliary()` 管辖 | `MicSettingsPanel.tsx:500-545` |
| 10 | **WebAudio 提示音与上述音频叠加（非原声重复，但干扰断言）** | 录音倒计时结束与录音开始时 `playChime`（`recordingStore.ts:234-259, 514, 791, 849`）用 `osc → gain → ctx.destination` 发声 | 短促 880/1046/1318Hz 正弦提示音会在录音刚开始的约 240ms 内与背景声重叠。这是预期 UI 提示音；做「WebView2 会话峰值必须为 0」断言时要避开这段窗口或测试时关提示音 | `recordingStore.ts:233-259`（麦克风输入分析 `sourceNode → analyser` 在 `:815-818` 和 `:991` **未连 destination，不会把麦克风声音外放**） |

**用户补充确认**：全片不分离时与分离后 `full` 模式，现有声音都只来自 `<video>`；片段模式来自 `bg` + 二选一的 `voice`/`rec` WAV。所以只要按方案 A1 把「`<video>` 原声」一对一替换成「libmpv 原声输出」，并将 `videoMuted` 的写操作改成 libmpv `mute` 属性（同时绝不再让旧 `<video>` 播放），原有 P1/P3 的混音互斥与录音屏蔽逻辑就能完整平移。

---

## 5. 方案 A 子方案与方案 B 设计评估、实测对比

### 5.1 方案 A1 与 A2 对比

| 维度 | **方案 A1：libmpv 原声输出（`aid=auto`/选中音轨），`<audio>` 全停** | 方案 A2：libmpv `aid=no`（或 `mute=yes`）静音视频 + 独立 `original_mix.wav` `<audio>` 播原混合声 |
|---|---|---|
| 与现有 `full` 计划一致性 | **完全一致**：`FULL_MIX_PLAN` 就是原混合声 + 3 个 stem 全停（`playModeModel.ts:59-71`），只需把执行对象从 `<video>` 换成 libmpv | 不一致：需要新增第 4 个引擎内 `<audio>`（不能复用 `bg`，否则与片段 bg 来回换 `src`、互相打断），或修改 `bg` 用途并动 `applyAux`/`syncActiveMedia` 全套分支 |
| 首次播放声音就绪延迟 | **即时**：libmpv `loadfile` 原片后 `FILE_LOADED` 实测仅 **48~56ms**，直接解码原 AAC 输出，零预提取 | 慢：未分离项目本来**没有** `original_mix.wav`（本机 `Video_002/audio` 目录实测为空；`extract_original_mix` 只在手动「提取原始音频」命令 `separation.rs:320-339` 或分离任务第 1 步 `:606-612` 调用）。A2 必须先跑 FFmpeg 全片提取才能放原声，否则得先回退 libmpv 原声再切 WAV，架构更绕 |
| 54m25s 全片 PCM WAV 成本（实测） | 0（无额外文件、无额外解码管线） | 按生产同参数 `-vn -ac 2 -ar 48000 -c:a pcm_s16le`（`separation.rs:214-229`）实测全片提取：耗时 **13.293s**，生成 **626,950,334 B（597.91 MiB / 626.95 MB）** PCM16 WAV（时长 `3265.365s`，48kHz×2ch×2B/s ≈ 192KB/s）；写盘吞吐约 45 MiB/s。若缓存失效重做就再付一次 627MB 写入 |
| 替代更省空间的 AAC 原混合文件？ | 不需要 | 若改成 `-vn -c:a copy` 抽 AAC 音轨（实测 **1.007s**、文件 **92.66MB / 88.37 MiB**），虽快且小，但又偏离现有 `original_mix.wav` 资产路径，且引入新的 M4A/ADTS 封装、`-t` 时长 priming 偏移校准工作 |
| 原声格式/多音轨支持 | libmpv/FFmpeg 直接解 AAC、AC-3、E-AC-3、DTS、TrueHD、Opus、FLAC 等，比 WebView2 支持面广得多；切音轨只改 `aid`（实测 `track-list` 有 `ff-index` 和 `id` 字段），无需重新封装代理 | 若原音轨是 DTS/TrueHD 或所选非默认音轨，预提取脚本得按 `streamIndex` 重跑；PCM WAV 播放本身无解码兼容问题但成本高 |
| 音画同步与倍速 | 同一 libmpv 内部主时钟驱动画面与原声音频，原生唇音同步（AV sync）由 mpv 内部处理 | libmpv 静音时钟驱动 `<audio>` WAV，画面与原混合音之间也变成「跨引擎主从同步」，和片段模式一样要跑漂移校正，失去了全片模式无需同步校正的优势 |
| 结论 | **正式推荐** | 不推荐作为默认；仅作为未来某特殊音频编码 libmpv 也无法解码时的备选兜底（而 mpv 基于 FFmpeg，音频解码面极宽，几乎用不到） |

### 5.2 片段静音配置实测：`aid=no` vs `mute=yes`

#### 5.2.1 基本时钟矩阵（54m25s HEVC Main10 + AAC 5.1，`vo=null`，从 1200.25s 附近测试）

下表 `play_5s` 与 `1.5x` 均为 100Hz 采样 `time-pos` 后对 `(墙钟时间, time-pos)` 做最小二乘回归的斜率（真推进速率）；`p95/max` 为相对拟合直线的最大偏差绝对值（分位数/最大值，反映时间量化与偶发多帧跳动）。

| 配置 | `loadfile`→`FILE_LOADED` (ms) | 读回 `aid` / `mute` | `audio-out-params` | 1x 5s 斜率 | 1x 端点 media-wall 差 (ms)* | 1x 线性残差 p95 / max (ms) | 暂停 2s spread（全段 / 最后1.5s）(ms) | 恢复播放首次推进延迟 (ms) | 1.5x 3s 斜率 | 1.5x 线性残差 p95 / max (ms) |
|---|---:|---|---|---:|---:|---|---|---:|---:|---|
| `ao=null, aid=no` | 54.74 | `no` / `false` | `None` | 1.000304 | +14.99 | 20.87 / 36.41 | 0.0 / 0.0 | 0.37 | 1.499713 | 20.90 / 52.30 |
| `ao=null, mute=yes` | 51.53 | `1` / `true` | 48kHz 2ch stereo (floatp) | 0.999828 | -33.61 | 20.16 / 34.45 | 0.0 / 0.0 | 0.64 | 1.499489 | 34.60 / 87.22 |
| `ao=wasapi, aid=no` | 48.31 | `no` / `false` | `None`（`current-ao=None`） | 1.000359 | -30.85 | 20.11 / 51.74 | 0.0 / 0.0 | 0.28 | 1.500315 | 19.97 / 46.80 |
| `ao=wasapi, mute=yes` | 56.48 | `1` / `true` | 48kHz 2ch stereo (float) | 1.000300 | -18.72 | 21.77 / 35.70 | 0.0 / 0.0 | 8.38 | 1.498899 | 20.53 / 27.29 |

\* 端点差受单次读数落在 41.708ms 帧步长网格上的相位影响（±1 帧即 ±41.7ms），因此看回归斜率更准（四组斜率相对 1.0 误差均 ≤0.017%，1.5x 斜率误差均 ≤0.11%）。所有四组**暂停瞬间即冻结、2 秒 0.0ms 漂移**（`pause` 属性在首采样即为 true，之后 2 秒内 `time-pos` 一次都没再变）。

#### 5.2.2 播放中 `±10s` `absolute+exact` seek 实测（固定目标往返，播放态）

- `aid=no`（`ao=wasapi`）：`PLAYBACK_RESTART` 事件相对发命令时刻中位数 **170.8ms**，范围 **48.2~399.7ms**（8 次）；到达 restart 后再等 30ms 观测到的 `time-pos` 稳定落点距目标偏移中位数约 44ms（对应约 1 帧步进），后续继续以 1x 速率推进。
- `mute=yes`（`ao=wasapi`）：`PLAYBACK_RESTART` 中位数 **180.2ms**，范围 **67.0~365.1ms**；后续同样稳定 1x 推进。
- 另一组 8 目标混合测试（`test_seek_settle.py`）中 `absolute+exact` 播放态 restart 中位数 **124.8ms**（范围 75.6~474.9ms）。说明在当前软解 HEVC + 并行负载下，正常精确 seek 稳定在 **50~200ms 量级**，长尾偶发至 0.4~0.8s。
- 结论：**两种配置下 `time-pos` 在 seek、暂停、倍速、模拟片段区间限制下都能稳定、准确推进，暂停时完全不动**。差异在底层时钟源与生命周期，见下表。

#### 5.2.3 `aid=no` vs `mute=yes` 本质差异对比表

| 对比项 | `aid=no` | `mute=yes`（`aid` 保持 `"auto"` 或选中 ID） |
|---|---|---|
| 音轨与音频输出 | 音轨被取消选择，`current-ao=None`，音频解码与 AO 关闭；Windows 进程无 Active 音频会话 | 音轨仍选中（`aid` 读回 `"1"`），WASAPI AO 保持运行，`current-ao="wasapi"`；Windows 会话保持 Active 但**峰值实测恒为 0.0** |
| `time-pos` 主时钟来源 | 无音频时钟，回退到视频输出/帧节拍；`vo=null` 下严格按 **41.708ms** 帧步长变化，速度依赖视频解码/输出不卡顿 | 音频管线作为 master clock（mpv 内部 AV sync）；有视频时 `time-pos` 呈现随帧约 41.7ms 步长更新，视频解码短时抖动由音频缓冲抗住 |
| 与 `vid` 组合的安全边界 | **`aid=no` + `vid=no` 实测立即卸载媒体**：50ms 内 `idle-active=true`、`path=None`、`time-pos=None`（文件根本播不了，更别说计时） | `mute=yes` + `vid=no` 实测稳定播放音频时钟，`time-pos` 步长中位数 **19.963ms**（约 20ms AO 周期），每 2 秒约 96 个不同位置值（约 48Hz） |
| 退出片段恢复全片声音 | 需重新设 `aid=auto`/`1`，重新初始化解码器与 WASAPI 流，有一次音频管线启动延迟与潜在瞬态跳点 | 只需设 `mute=no`，音频流始终热备，立即恢复发声 |
| 静音时磁盘/CPU/解码 | 少解一路 AAC（节省极小 CPU） | 多解一路 AAC 但不输出（CPU 增量可忽略），换来时钟与管线稳定 |
| **片段/静音推荐** | 不作为默认（仅 `mute=yes` 音频解码本身故障时的备选） | **正式推荐** |

### 5.3 方案 B（libmpv 同时负责多路混音）评估

**原型/原理结论：不推荐。** libmpv 单个 `mpv_handle` 的 `aid` 是单值属性（实测 `get_str("aid")` 只返回 `"1"` 或 `"no"`，不支持 `aid=1,2` 多选同时输出）。要让 mpv 负责「视频原片 + 外部 stem WAV + 个人录音 WAV」混音，只有两条路，维护成本都明显高于方案 A：

1. **多 `mpv_handle` 实例方案**（1 个播 MP4 画面，2~3 个 `vid=no` 实例各播一个 WAV）：
   - 要同时维护 3~4 个独立 mpv 实例的事件循环、线程池、demuxer、音频时钟和 Windows WASAPI 会话；每个实例独立 seek、独立 `speed`、独立缓冲，主从同步难度与现有 `<audio>` 完全相同甚至更高，还额外失去 WebAudio/浏览器 `<audio>` 现成的 `playbackRate`/`volume` 平滑接口和 `asset:` 本地流式读取能力。
   - 多实例都会出现在 Windows 音量合成器里（或同进程合并成一个会话），用户调节单个 stem 音量只能靠 mpv 内部 volume 属性，跨实例漂移排查更复杂。
2. **`--lavfi-complex` / EDL / `amovie` 滤镜图单实例混音方案**：
   - 外部 WAV 不在原 MP4 容器里，`lavfi-complex` 标签 `[aidN]` 默认引用同一文件（或 playlist/EDL 合成流）的轨道；要混入分离区间 WAV 和个人录音必须构造 playlist/EDL 合成项或 lavfi `amovie`/`movie` 源。Windows 路径里的盘符冒号与反斜杠写进 ffmpeg filtergraph 字符串需要专门转义（`C\:/...`），中文/特殊字符路径易踩坑。
   - **片段区间局部 WAV 偏移**：bg/voice WAV 只含 `[rangeStart, rangeEnd]`，录音 WAV 还叠加 `±2000ms` 的 `recordingDelayMs`（负延迟意味着要提前从录音中段读起），在 filter graph 中要用 `adelay`/`atrim`/`asetpts` 等复杂拼装，任何一次 `seek` 都会触发整条滤镜链重置，负延迟和区间截断在重同步时极易出错。
   - **音量包络与实时增益调节**：现有 `gainDbToVolume` 支持背景/人声/录音滑块实时改音量与 40ms 淡入淡出（`audioEngine.ts:484-513`）；滤镜图里改 `volume` 或重建 `lavfi-complex` 会触发音频滤镜链重配/重新初始化，频繁拖滑块时易爆音或断流。
   - **录音采集动态屏蔽原声**：`setRecordingCapture(true/false)` 在滤镜图方案里要么重构图（删掉/接回 voice 分支）要么用 filter 控制音量（跨 IPC 同步所有子滤镜），复杂度和故障面远高于 `<audio>` 的 `volume=0; pause()`。
   - **可测试性变差**：原声与 stems 全混进同一个 mpv WASAPI 会话后，Windows 会话峰值只能看到「总输出」，无法像方案 A 那样用「Tauri 主进程会话峰值 == 0（libmpv 静音）+ WebView2 会话峰值 > 0（stems 在工作）」直接把两路独立验证清楚。

### 5.4 方案总对比与明确推荐

| 评价维度 | A1（libmpv 原声 full / `mute=yes` + `<audio>` stems clip） | A2（全片也外部 WAV 混合音） | B（libmpv 多实例或 lavfi 混一切） |
|---|---|---|---|
| 复用现有 `computePlayMixPlan`/`applyRecordingCapturePlan` | **几乎原样复用**（只换 `videoMuted` 的执行目标为 mpv `mute`） | 需加第 4 个 `<audio>` 并改写 `full` 计划 | 现有 JS 混音计划大面积作废重写 |
| 复用 P1/P3 验证过的漂移与录音互斥 | **完整保留** | 全片也引入跨引擎漂移校正 | 需用 mpv/滤镜时钟重写一套 |
| 全片首次发声与磁盘开销 | **零额外提取、零 627MB WAV** | 首次需 13.3s 提取 + 627MB WAV（或改用 AAC copy） | 高（多实例内存/线程，或复杂滤镜） |
| 全片唇音同步 | **mpv 原生内部同步** | 跨引擎主从同步 | 跨实例或重滤镜链同步 |
| 防双重发声可验证性 | **强**（两进程会话 + `mute/aid` + `<audio>` 状态三方互证） | 中 | 弱（混成一个会话，难单独归因） |
| 维护风险 | **低** | 中 | 高 |
| **推荐结论** | **正式采用** | 不推荐（仅极端编码兜底） | **不推荐** |

---

## 5.5 5.1 下混与多音轨 `aid` 映射实测结论

1. **下混属性名是 `audio-channels`，不是 `channels`**（mpv v0.42.0 实测）：
   - `mpv_set_option_string(..., "channels", ...)` 返回负错误码；运行时 `mpv_set_property_string(..., "channels", "stereo")` 返回 **`-8`**（属性不存在）。
   - `audio-channels` 在初始化前用 `mpv_set_option_string` 和运行时 `mpv_set_property_string` 均返回 `0`。
2. **5.1 下混立体声实测**（源 AAC-LC 5.1 6ch 48kHz）：
   - 解码侧 `audio-params` 始终为 `{"samplerate":48000,"channel-count":6,"channels":"5.1","format":"floatp"}`（解码器输出仍是 5.1）。
   - 不强制 `audio-channels` 时，`ao=null` 下 `audio-out-params` 也是 6ch `5.1`（若声卡/端点是 5.1 配置，`ao=wasapi` 会按 5.1 输出）。
   - 设置 `audio-channels=stereo`（初始化前或运行时）后，`audio-out-params` 变为 `{"samplerate":48000,"channel-count":2,"channels":"stereo","hr-channels":"stereo",...}`（`ao=wasapi` 下 format 为 `float`，`ao=null` 下 `floatp`）。
   - 运行时 `set("audio-channels","5.1")` → 0.4s 后 `audio-out-params` 回到 6ch `5.1`；再 `set("audio-channels","stereo")` → 回到 2ch `stereo`，无需重新 `loadfile`。
   - **生产默认建议显式 `audio-channels="stereo"`**：与现有 `original_mix.wav`（48k 立体声）及浏览器 `<video>`/stem 立体声听感一致，避免默认 5.1 直通到耳机/虚拟声卡时中置声道布局差异导致音量偏小。
3. **对 `audioEngine` stem WAV 和录音的影响：零影响（隔离验证）**：
   - `bg`/`voice`/`rec` 是 48kHz 立体声 WAV，走 WebView2/Chromium 的 `<audio>` 管线，根本不经过 libmpv 的 `audio-params`/`audio-out-params`/`audio-channels` 或 mpv `af` 滤镜链。
   - 麦克风采集走 `getUserMedia` + WebAudio analyser + `MediaRecorder`，后端 FFmpeg 再转 WAV，也不经过 libmpv 音频链。
4. **多音轨 `aid` 与 FFprobe `streamIndex` 映射（重要细节）**：
   - 现有 UI 的 `preferredAudioStreamIndex` 与 `inspection.selectedAudio.streamIndex` 是 **FFprobe 容器流索引**（`mediaCompatStore.ts:267-272`、`media_compat.rs:734` 等；下拉框 `VideoPlayer.tsx:418-435` 切换时目前会重跑 `startForProject`）。
   - libmpv `aid` 接受 `"auto"`、`"no"` 或音轨 ID 数字字符串；`track-list` JSON 中每个轨道有 `id`、`type`（`"video"`/`"audio"`）、`ff-index`（容器流索引）、`lang`、`default`、`selected` 等字段（实测输出确认）。`id` 是**各自类型的 ID**（视频有 `id=1`，音频第一条也是 `id=1`），音频的 `aid` 等于音频项的 `id`。
   - **正确映射**：遍历 `track-list`，找 `t.type === "audio" && t.ff-index === selectedStreamIndex` 的项，执行 `set("aid", String(t.id))`。**不要**盲传 `aid = streamIndex`，也不要传超出范围的数字字符串——实测 `set("aid","3")` 在只有 2 条音轨时 `aid` 读回变成 **`"no"`（直接静音无原声）**。
   - 切音轨在 libmpv 下只需改 `aid`（无需重新转码代理）；但若当前处于 clip 跟读模式，已分离的 stem WAV 仍是按分离时音轨生成的，切 `aid` 不会改变 stem 内容（应在 UI 提示保持现有语义即可）。

---

## 6. `time-pos` 更新粒度与 seek 参数实测

### 6.1 `time-pos` 原生更新步长（精确 100Hz 采样 2 秒，共 200 点）

采样循环按 `perf_counter` 每 10ms 精确取点，同时 `mpv_observe_property("time-pos", DOUBLE)` 统计 `PROPERTY_CHANGE` 事件：

| 运行条件 | 2s 内实际改变次数（不同值个数） | 相邻非重复值的时间间隔 min / median / mean / max (ms) | `time-pos` 非零变化步长 min / median / mean / max (ms) | 窗口内 `time-pos` 属性变化事件数 | 属性事件间隔 median (min~max) (ms) |
|---|---|---|---|---|---|
| `vid=auto, mute=yes, ao=null` | 47（48 个不同值） | 20.00 / **40.12** / 42.49 / 82.99 | **41.708 / 41.708 / 41.708 / 41.708** | 48 | 40.36（20.11~82.89） |
| `vid=auto, aid=no, ao=null` | 44（45 个不同值） | 4.27 / **40.80** / 44.65 / 127.42 | 0.169 / **41.708** / 46.45 / 166.83 | 44 | 40.46（0.03~127.45） |
| `vid=no, mute=yes, ao=null` | 48（49 个不同值） | 5.05 / 40.97 / 41.31 / 136.24 | 0.96 / 49.48 / 41.87 / 109.18 | 36 | 52.48（25.07~136.24） |
| `vid=no, mute=yes, ao=wasapi` | 95（96 个不同值） | 2.11 / **20.00** / 20.84 / 60.15 | 0.215 / **19.963** / 20.77 / 60.93 | 37 | **55.10**（38.16~76.62） |

关键解读：
1. **有视频播放时（`vid=auto`）**：不论 `mute=yes` 还是 `aid=no`，`time-pos` 的变化步长基本都是 **41.708ms = `1001/24000`**（23.976fps 视频帧时长）——`time-pos` 在有画面输出时反映的是视频呈现时间网格，而不是音频 AAC 帧的 21.33ms（1024/48000）。因此 100Hz 轮询会看到「连续几个 10ms 读数相同，然后跳 41.7ms」的锯齿现象（约每 40ms 变一次）。
2. **纯音频时钟（`vid=no, mute=yes, ao=wasapi`）**：`time-pos` 本身约每 20ms 变化一次（中位步长 19.96ms），但 `mpv_observe_property` 收到的 `PROPERTY_CHANGE` 事件却明显更少（37 次 vs 95 次值变化），事件间隔中位数 **55.1ms**、最大 76.6ms。
   - 这正对应 `client.h:1177-1187` 头文件官方警告：属性变化事件在**事件队列排空时才合并发送**（队列不空时多次变化合并成一次），且 `time-pos` 更新精度不保证固定频率。
3. **架构结论**：后端 Rust 不要只靠 `mpv_observe_property("time-pos")` 推时间给前端（间隔会在 20~80ms 间抖动且被合并）。最稳的低 IPC 做法是 Rust 事件线程循环 `mpv_wait_event(ctx, timeout)`，并设 **50ms 周期定时唤醒**读取 `mpv_get_property(..., "time-pos", MPV_FORMAT_DOUBLE)` 推给前端（20Hz，间隔稳定 50ms，即使某次属性事件被合并也不漏推）；`seek`、`playback-restart`、`pause`/`unpause`、`file-loaded`、`end-file` 等离散事件照常立即推。50ms 定时读取本地内存属性开销为微秒级，20Hz IPC 数据量仅约 2~4 KB/s。

### 6.2 `seek` 各参数落点精度实测

#### 6.2.1 参数语义验证（从 `pause=yes` 且已稳定在 `time-pos ≈ 800.133s` 出发）

| 命令（`mpv_command` 参数数组） | `cmd()` 同步阻塞耗时 | `SEEK` 事件延迟 | `PLAYBACK_RESTART` 延迟 | 真实稳定后的落点 / 结果 | 结论 |
|---|---:|---:|---:|---|---|
| `["seek","1234.567"]`（不带 flag） | 0.11ms | 0.69ms | 80.98ms | **2037.952583s** | **默认是 `relative+keyframes`**：800.133 + 1234.567 = 2034.700 只是相对目标，实际落到目标之后的下一个关键帧 **2037.952583**（附近关键帧 `2027.5255, 2037.952583`），比相对目标晚了约 **3.25s** |
| `["seek","1234.567","absolute"]` | 0.07ms | 0.63ms | 123.11ms | **1234.567s**（误差 0.0ms） | 本版本 `absolute` 不带 `keyframes` 时默认就是精确 seek；显式 `absolute+exact` 更明确、跨版本稳 |
| `["seek","1234.567","absolute+exact"]` | 0.06ms | 0.64ms | 121.55ms | **1234.567s**（误差 0.0ms） | **推荐标准写法**：`mpv_command` 异步排队（阻塞仅 ~0.06ms），核心在后台解码跳转 |
| `["seek","1234.567","exact"]` | 0.10ms | 0.93ms | 357.40ms | **2034.699667s**（`end-before` 恰为 **+1234.567s**） | **危险语义**：单独 `exact` = `relative+exact`（把第一个参数当相对增量！）。拿绝对秒数传它会在原位置基础上**再往前跳整个时间戳** |
| `["seek","1234.567","absolute+keyframes"]` | 0.17ms | 1.50ms | 39.61ms | **1232.689792s**（比目标早 **1.877s**） | 落到目标之前的关键帧（1232.689792 是附近关键帧表 `1215.46, 1222.55, 1232.69, 1236.44` 中的前一个） |
| `["seek","17.35","relative"]` | 0.07ms | 0.73ms | 31.61ms | **826.242083s**（目标为 `800.133+17.35=817.483`，实际偏晚 **8.759s**） | 裸 `relative` 默认走关键帧（落到目标之后的关键帧），快退 `relative` 负增量同理落关键帧不精确 |
| `["seek","17.35","relative+exact"]` | 0.06ms | 0.54ms | 123.11ms | **817.482667s**（误差 **+0.667ms**） | 相对精确 seek 的标准写法，用于 ±5s 快捷键可接受（但更推荐先算好绝对目标统一走 `absolute+exact`） |
| `["seek","17.35"]`（无 flag，小正数） | 0.10ms | 0.71ms | 40.54ms | **826.242083s**（与裸 `relative` 完全一致） | 再次证明无 flag 就是关键帧相对 seek |
| `["seek","1500.333","absolute","exact"]`（flags 拆成两个参数） | 0.11ms | 0.66ms | 623.75ms | **1500.333s**（误差约 -0.7ms） | 本版本也接受分开的 flag 参数，但 `"absolute+exact"` 字符串最直观通用 |

**额外重大发现——`seeking=true` 时 `time-pos` 是乐观目标值**：
- 执行 `seek 1234.567 absolute+keyframes` 后第 10.1ms 读到 `time-pos = 1234.567` 且 `seeking=true`，到第 49.4ms（`PLAYBACK_RESTART` 之后）`time-pos` 才变成真实落点 `1232.689792`。
- 同理 `relative` 跳转在 `seeking=true` 的前 10ms 读到的 `time-pos` 是 `before + 17.35 = 817.482667`（恰好是目标），40ms 后才显示真实关键帧 `826.242083`。
- 这解释了早期简单轮询为什么会误报「seek 0.1ms 就精确到位」。**所有落点误差与字幕/分轨对齐逻辑都必须以 `seeking=false`（或 `PLAYBACK_RESTART`）之后的 `time-pos` 为准**；前端在 `seeking=true` 期间应冻结外推（保持显示 `lastGoodTime` 或目标提示值，但绝不按墙钟继续积分推给 stems）。

#### 6.2.2 8 个分散非整数目标的多组统计（n=8/组）

目标点：`1234.567, 845.123, 1876.321, 2210.739, 456.482, 3050.915, 152.347, 2744.208`（相对组以这些位置为基点发 `+5s` 相对命令）。下表误差为 `seeking` 转为 `false` 稳定时 `time-pos - 期望目标`（相对组期望目标 = 发命令前实测 `time-pos + 5`），误差主要来自 41.708ms 视频帧 PTS 网格取整；restart 列为 `MPV_EVENT_PLAYBACK_RESTART` 距发命令的延迟。

| 播放状态 | seek 参数 | 落点有符号误差范围 (ms) | 绝对误差中位数 (ms) | 绝对误差最大 (ms) | `PLAYBACK_RESTART` 延迟中位数（min~max，ms） |
|---|---|---|---:|---:|---|
| 暂停中 seek | `absolute` | -0.3 ~ +15.7 | 4.1 | 15.7 | 111.2（87.1~552.3） |
| 暂停中 seek | **`absolute+exact`** | **0.0 ~ +33.5** | **5.6** | **33.5** | 126.8（45.7~806.2） |
| 暂停中 seek | `absolute+keyframes` | -10248.5 ~ 0.0 | **1572.5** | **10248.5** | 47.4（33.0~84.2） |
| 暂停中 seek | `relative`（`+5s`） | +1381.4 ~ +8513.5 | **3654.5** | **8513.5** | 47.8（36.5~90.2） |
| 暂停中 seek | `relative+exact`（`+5s`） | 0.0 ~ +5.0 | 2.5 | 5.0 | 207.1（35.7~382.0） |
| 播放中 seek | `absolute` | 0.0 ~ +75.2 | 3.9 | 75.2 | 151.1（53.7~621.3） |
| 播放中 seek | **`absolute+exact`** | **0.0 ~ +15.7** | **0.0** | **15.7** | 124.8（75.6~474.9） |
| 播放中 seek | `absolute+keyframes` | -1835.5 ~ 0.0 | 790.1 | 1835.5 | 78.0（45.1~273.7） |
| 播放中 seek | `relative`（`+5s`） | 0.0 ~ +8221.5 | 2469.7 | 8221.5 | 114.4（96.8~353.0） |

要点总结：
- `absolute+exact` 把落点限制在目标最近/对应帧网格（典型 0~16ms，最差一帧量级），`PLAYBACK_RESTART` 中位延迟约 **125~180ms**。
- 关键帧 seek（`absolute+keyframes`、裸 `relative`、不传 flag）速度快一倍左右（restart 约 45~80ms），但落点误差可达 **数秒甚至 10.25s**，**绝不能用于字幕点击跳转、片段起点进入、搜索跳转或拖动松手定位**。这类非精确跳法只适合长按预览式粗略 scrub，而本应用的字幕跟读对齐要求精确到句/词起点，统一用 `absolute+exact`。

---

## 7. 字幕与时间轴供给设计（`store.currentTime` 统一来源 + libmpv 时钟）

### 7.1 逐词高亮精度计算：纯 10Hz 够不够？

代码事实：
- `SubtitlePanel.tsx:182, 228-230`：`currentTime` 订阅自 `useAppStore(s => s.currentTime)`，`syncTime = currentTime - activeOffsetMs/1000`。
- `SubtitlePanel.tsx:636`：`activeIndex = findActiveCueIndex(cues, syncTime)`；`findActiveCueIndex` 是**从头线性扫描所有 cue**（`subtitleModel.ts:97-104`，O(N)，千条字幕时每次 render 都扫一遍）。
- `SubtitlePanel.tsx:1756`：`isActive && displayWords` 时才调 `findActiveWordIndex(displayWords, syncTime)`；该函数按 `t = timeSec + 0.02` 二分找最后一个 `startSec <= t` 的词，**词高亮一旦亮起会持续到下一词的 `startSec - 0.02`，没有词尾 `endSec` 熄灭逻辑**（`subtitleModel.ts:568-586`）。
- 因为 `SubtitlePanel` 订阅了顶层 `store.currentTime`，只要 `store.currentTime` 以 60Hz 更新，整个面板（含虚拟列表映射、offsets 计算、`findActiveCueIndex` 线性扫描）就会每秒重渲染 60 次——**应明确避免 60Hz 全局 Zustand 时间推送**。

纯 10Hz（100ms 周期更新一次 `store.currentTime`，无插值）的精度分析：
- 平均延迟 = 半个更新周期 ≈ **50ms**，最坏延迟 = **100ms** + 本地 IPC 传输（约 1~5ms）；1.5x 倍速时按媒体时间计算的落后量再乘 `1.5`（平均媒体延迟 **75ms**、最坏媒体延迟 **150ms**）。
- 对 60ms 时长的短词（如快速连读的 `a`、`I`、`in` 或 ASR 对齐后的碎词）：
  - 考虑词区间在媒体时间上长 `D = 60ms`（从 `start-20ms` 提前量到下一词 `start-20ms`，假设紧挨下一词则有效窗口 ≈60ms）：
  - 1x 播放时每 100ms 采样一次，整词窗口落在两次采样之间的概率约为 `(T - D)/T = (100 - 60)/100 =` **40%**（该词一次都不会成为 active 词，直接被跳过）；
  - 1.5x 播放时媒体域采样间隔为 `150ms`，漏词概率升至 `(150 - 60)/150 =` **60%**。
- 人眼可接受度参考：
  - 视听同步可觉察阈通常在几十毫秒到一百毫秒量级（人声口型/配音对声音滞后更敏感，字幕高亮略靠后约 40~60ms 大多数人可接受，但超过 80~100ms 就会明显觉得「词都读完了字才亮」）。
  - 纯 10Hz 最坏 ~105ms 媒体时间滞后（1x）在 60ms 短词上不只是「晚一点」，而是直接丢词；且 10Hz 视觉上呈 100ms 一跳的阶梯感，卡拉 OK 式高亮观感发涩。**因此不推荐纯 10Hz 无插值直接喂逐词高亮**。
- 若把后端基准提升到 **20Hz（50ms）** 并在前端活动词行内做 rAF 外推：
  - 20Hz 原生无插值最坏延迟约 50~60ms（已经勉强可用，配合 `+20ms` 提前量后等效平均滞后接近 0~5ms）；
  - 叠加本地 rAF 外推后，UI 每帧（60Hz 屏 16.7ms，120Hz 屏 8.3ms）都有平滑位置，基准滞后不再随帧率累积——普通情况下视觉滞后只剩基准采样相位误差（实测中位数 **~20ms**），远小于 60ms 词长，且不会再因 100ms 跳步漏词。

### 7.2 实测的外推误差与为什么要「暂停/seek 不外推 + 偏差阈值 + 封顶」

我们在 ctypes 中按 `t_est = baseLibmpvTime + (now - baseWall)*rate`（每 100ms 更新一次 `base`）实测了外推值在每次新基准到达前的误差：

- 在片段漂移原型连续 80 次基准更新窗口（1x）中，`|t_est - 新基准 time-pos|` 的统计为：**中位数 26.12ms、p95 65.41ms、最大 96.41ms**。
- 另一轮 6 秒连测（55 次基准，1x）：有符号误差均值 +8.14ms、中位数 +8.28ms（新基准比外推略滞后，因为 `time-pos` 本身量化在 41.7ms 帧网格上，刚采到的 `base` 常是上一帧 PTS，天然有半帧 ~20ms 级相位滞后），绝对误差中位数 **20.01ms**；在并行负载高的 1.5x 轮次中 p95 一度达 160ms、最大 361ms（说明后端某次 `time-pos` 卡了一两帧后突然多帧补齐）。
- 结论：`t_est` 误差**不会随时间累积**（每次新基准即清零），典型值在 20~30ms；偶发大偏差主要来自单一 `time-pos` 样本滞后/跳动。为此推荐以下时钟规则：

**Rust 后端（`MpvEngine` 内部）**：
- 单一线程跑 `mpv_wait_event`（超时设 20ms 以内以便及时排空事件防合并），维护内存状态：`timePos`、`duration`、`paused`（读属性名 `pause`，不是 `paused`——实测 `get_flag("paused")` 返回 `None`！）、`seeking`、`speed`、`mute`、`aid`、`currentAo`、`generation`（每次 `loadfile` 自增）与 `lastAppliedSeq`。
- 发往前端 Tauri 事件：
  - `mpv://clock`：正常播放时每 **50ms** 发一次（20Hz，节流合并），payload 为 `{ generation, seq, timePos, duration, speed, paused, seeking, atMonoMs }`；`paused` 或 `seeking` 期间不推普通节拍（或降到 5Hz 心跳）。
  - `mpv://state`：遇到 `FILE_LOADED`、`PAUSE`/`UNPAUSE`（监听属性变化）、`MPV_EVENT_SEEK`、`MPV_EVENT_PLAYBACK_RESTART`、`END_FILE`、`AUDIO_RECONFIG`、`aid`/`mute`/`speed` 属性变化时**立即发送**最新快照（绕过 50ms 节流），保证暂停瞬间、seek 完成瞬间前端立即拿到精确 `time-pos` 与 `pause=true/false`。
  - 每次命令调用（如 `set_property`/`seek`/`loadfile`）带前端递增的 `seq` 与当前 `generation`，后端在应用前检查 `generation` 是否匹配、`seq` 是否小于最近已应用序号；过期命令直接丢弃并返回 `{applied:false}`，防止两个异步 `invoke` 在网络上/线程调度中乱序（例如退出片段 `mute=no` 晚于下次进入片段 `mute=yes` 到达）。

**前端统一时钟模块（新增 `playbackClock.ts`，承载 libmpv 基准并驱动 `store.currentTime`）**：
- 内部维护基准：`{ baseSec, receivedWallMs, speed, paused, seeking, ended, generation, lastDisplaySec }`。`receivedWallMs` 用收到 Tauri 事件时本地 `performance.now()`（跨进程 `Instant` 与浏览器 `performance.now` 零点不同，不能直接混减；本地 IPC 延迟一般 <1~3ms）。
- `getDisplayTime()`（用于 UI 展示）：
  - 若 `paused || seeking || ended || !loaded` → 直接返回 `baseSec`（**精确位置，零外推**；暂停与 seek 时绝不按墙钟跑，实测暂停 `time-pos` 完全不动）。
  - 否则 `raw = baseSec + (performance.now() - receivedWallMs)/1000 * speed`；加封顶 `min(raw, baseSec + 0.20 * speed)`（外推最长封顶 200ms，若后端超过 200ms 没推新基准宁可停住也不狂奔）并做单调保护（非 seek 前向播放时不小于上一次 `lastDisplaySec`，防小抖动引起已亮词回跳）。
- 新基准到达时的校正：
  - 先检查 `generation` 与 `seq`：旧项目/旧序号直接忽略。
  - `diff = newBaseSec - getDisplayTime()`：若 `|diff| > 0.05s`（50ms）或 `paused` 状态刚变化或刚发生 seek（`PLAYBACK_RESTART`）→ **立即硬对齐 `baseSec = newBaseSec`**；若 `0.02s < |diff| <= 0.05s` 也可直接对齐（20Hz 下 50ms 内跳变很小），或在 2 帧内柔和收敛。另外加**单样本离群保护**：在未 seek、未暂停且连续推进时，若新 `baseSec` 比预期位置倒退超过 `0.06s`（非用户 seek 造成的回退）则丢弃这一次异常采样，保留上一个有效基准继续外推 1 个周期。
- 写入 `store.currentTime` 的策略：
  - **句级/全局**：在每次收到后端 `mpv://clock`（20Hz）与 `mpv://state` 即时事件时，用 `getDisplayTime()` 更新 `store.currentTime`（与现有 rAF 50ms 推送同量级 20Hz，CPU/渲染负担不高于现状）。`store.playing` 由后端 `pause`/`end-file` 权威状态驱动，`store.duration` 由 `FILE_LOADED` 的 `duration` 驱动。
  - **词级平滑**：活动字幕行内的词高亮不依赖全局 60Hz Zustand。抽一个极小的 `ActiveCueWords` 子组件（或 `useActiveWordIndex(words, offsetSec)` hook 只挂在当前 `isActive` 行）：内部用 `requestAnimationFrame` 每帧调 `getDisplayTime() - offsetSec` 计算 `findActiveWordIndex`，**只有计算出的 `activeWordIdx` 整数变化时才 `setState`**——这样词没变时 React 根本不重渲染，变了也只重渲染激活的那一行！这同时解决了「流畅」与「低 IPC/低开销」两个目标。

### 7.3 `SubtitlePanel` 字幕定位、搜索跳转与学习片段 seek 参数映射

| 用户操作 | 当前调用链（代码位置） | 迁移后 libmpv 命令与时机 |
|---|---|---|
| 点击字幕时间戳、正文、搜索结果行、按 `Enter` | `handleCueSeek`（`SubtitlePanel.tsx:794-804`）算 `target = max(0, cue.startSec + offsetSec)` → `store.seekTo(target)`（`store.ts:1114`） | 后端执行 `mpv_command(ctx, ["seek", format!("{target:.3f}"), "absolute+exact"])`。clamp 到 `[0, duration]`（不要沿用 `mediaCompatStore.ts:842-845` 的 `duration - 0.01` 截断，精确跳点不应被平白减掉 10ms） |
| 方向键 ±5s | `App.tsx:105-106` → `seekBy(±5)`（`playerController.ts:45-48`） | 用 `master.getExactTimeSec()`（最新非乐观 `time-pos`）+ `delta` 后执行 `seek (cur+delta) absolute+exact`。不要用裸 `relative`，否则落关键帧偏差数秒 |
| 时间轴点击/拖动松手 | `Timeline.tsx:425-433` `seekTo(next)`、`:892` `seekTo(cm.clickTime)` | `seek target absolute+exact`；拖动过程若连续发 seek，须等上一个 seek 的 `PLAYBACK_RESTART` 或最小间隔 80ms 背压发送，松手无条件补发最终目标 `absolute+exact` |
| 学习片段点击播放 / 切人声重进 / 录音开始 | `store.enterClipFollow`（`store.ts:566`）→ `audioEngine.enterClip`（`audioEngine.ts:181-219`）→ 原来写 `video.currentTime`（`:198`） | 用 **`seek <startAt> absolute+exact`** 进入 `clip.startSec`（或片段内续播点）。具体顺序：`transitioning=true` → 暂停并静音辅助 `<audio>`、libmpv `mute=yes` → libmpv `seek startAt absolute+exact` → 等 `PLAYBACK_RESTART`（或 `seeking=false`，超时兜底 600ms）读到准确落点 `t` → 按 `stemLocalTime(t, rangeStart, dur)` 与 `recordingLocalTime(t, clip)` 强制对齐 `<audio>.currentTime` → libmpv `pause=no` → 在同步用户手势内提前调过 `<audio>.play()` 的前提下放开 `<audio>` 音量并播放 → `transitioning=false` |
| 定位越出片段自动回全片 | `audioEngine.ts:296-305`（±0.05s）和 `handleVideoSeeked`（`:597`，±0.1s） | 统一阈值 ±0.05s。一旦判定回 `full`：先同步 `pauseAllAuxiliary()`（`<audio>` `volume=0; pause()`），再向 libmpv 发 `mute=no`（绝不可先恢复 libmpv 原声再慢慢停 stems） |

### 7.4 用户手势内启动 `<audio>` 与异步 libmpv `mute` 的衔接（关键工程细节）

当前 `audioEngine.ts:212-216` 特意在同步用户手势栈里调用 `video.play()` / `kickActiveMedia()`，防止 WebView2 自动播放策略拦截 `<audio>.play()`。引入 libmpv 后，libmpv `mute=yes` 是异步 Tauri `invoke`，存在几毫秒到十几毫秒的 IPC 往返，不能靠「await mute 之后再调 `audio.play()`」来静音过渡，否则可能丢失 transient user activation。

**推荐「同步手势内静音启动 `<audio>` + IPC 确认后放音」两步法（零重叠、不丢手势）**：
1. **同步手势栈内（第 0ms）**：
   - `pauseAllAuxiliary()` 把所有 `<audio>` 停掉并置 `volume=0`。
   - 发出 libmpv `mpv_apply_audio_route({ seq, mute: true, speed, aid })`（后端单命令串行处理，返回 Promise）。
   - 对本次计划需要激活的 `<audio>`：在**同一个同步 JS 执行栈**里先把 `el.muted = true` 或 `el.volume = 0`、把 `el.currentTime` 设到目标本地时间（或等 seek 完成后设），立即调用 `void el.play()`（此时元素处于**本地静音状态**，即便 autoplay 检查也因为它 muted 而更不容易被拒，同时已拿到用户手势内的 play 意图）。
2. **异步确认后（通常 1~10ms 内）**：
   - `invoke` 返回确认 libmpv 已是 `mute=yes`（或收到 `mpv://state` 中 `mute=true`），且 seek 落点稳定（或先对当前 seek 对齐一次）：把需要发声的 `<audio>` 执行 `el.muted = false` 并用 `setVolumeSmooth` 从 `0` 做 40ms 淡入到目标音量。
   - 从始至终**任何 `<audio>` 在 libmpv 未确认静音前都不会发出非零音量声音**，且 `<audio>.play()` 已同步在手势内发起。退出片段方向相反：同步先 `pause()` + `volume=0` 全部 `<audio>`，再异步通知 libmpv `mute=no`（先停 stems 再开原声，宁可有几毫秒静音缝隙也绝无重叠）。

---

## 8. 推荐方案详细状态机与映射接口

### 8.1 状态机定义

状态由四元组 `(engineMode, holdKind, captureRecording, transport)` 共同决定：
- `engineMode ∈ { full, clip }`（分离独立试听 `solo='background'|'originalVoice'` 复用 `clip` 会话，与现状一致，`playModeModel.ts:223-238`）。
- `holdKind ∈ { none, forward, reverse }`（来自 `playerController`）。
- `captureRecording ∈ { boolean }`（录音采集标志）。
- `transport ∈ { unloaded, loading, playing, paused, ended, transitioning, error }`（来自 libmpv `pause`/`seeking`/`eof`/`loadfile` 生命周期事件）。

音频路由决策（所有情况下 **libmpv 音轨保持选中**：`aid` 为选中轨道 `id` 或 `"auto"`，不用 `aid=no` 切换静音）：

| 状态组合 | libmpv `mute` | libmpv `aid` / `speed` / `pause` | `bg` `<audio>` | `voice` `<audio>` | `rec` `<audio>` | `legacy <video>` |
|---|---|---|---|---|---|---|
| `unloaded` / `loading`（新项目加载中） | `true` | `aid=auto`（或按偏好映射后设置） | `pause(), vol=0` | `pause(), vol=0` | `pause(), vol=0` | 不存在或 `muted=true` 且 `pause()`、无 `src` |
| `full` 正常（含分离已完成） | `false` | 选中音轨；`speed` = 1（或正常倍速）；`pause` 跟传输 | `pause(), vol=0` | `pause(), vol=0` | `pause(), vol=0` | 同上，**绝不允许发声或播放画面** |
| `full` + 长按前进（`holdKind=forward`） | `false`（除非用户主动静音） | `speed=2`（默认 `audio-pitch-correction=yes` 保调） | `pause(), vol=0` | `pause(), vol=0` | `pause(), vol=0` | 同上 |
| `full` 或 `clip` + 长按快退（`holdKind=reverse`） | **`true`** | `pause=yes`（由定时器 `seek absolute+exact` 驱动回退）；`holdTargetT` 达 0 停止回退 | `pause(), vol=0`（建议把 `applyAux` 的 hold 分支也补成 `vol=0`） | 同左 | 同左 | 同上 |
| `clip` 普通跟读，`voiceSource='original'` | **`true`** | 选中音轨保留但静音；`speed`=传输速率；`pause` 跟传输 | 按 `plan.bgActive`：激活时 `play()+目标音量`（40ms 淡入），否则 `pause(), vol=0` | `plan.originalVoiceActive` 时激活，否则 `pause(), vol=0` | **`pause(), vol=0`（强制）** | 同上 |
| `clip` 普通跟读，`voiceSource=recId` | **`true`** | 同上 | 按 `plan.bgActive` | **`pause(), vol=0`（强制）** | 按 `plan.recordingActive` 且 `localRaw` 未越界时激活，否则 `pause(), vol=0` | 同上 |
| 独立试听 `solo='background'` / `'originalVoice'` | **`true`** | 同 `clip` | background 试听时激活；voice 试听时 **`pause(), vol=0`** | background 试听时 **`pause(), vol=0`**；voice 试听时激活 | **`pause(), vol=0`（强制）** | 同上 |
| `captureRecording=true`（优先级最高，覆盖上面 clip 的人声选择） | **`true`**（且无论模式是否被意外改成 full 也强制 true） | `speed=1`（录音时应避免倍速污染录音时长，当前录音从 clip 以正常速开始） | `plan.bgActive`（背景声外放） | **`pause(), vol=0`（强制）** | **`pause(), vol=0`（强制）** | 同上 |
| `transitioning`（切片段、跨片段 seek、换源） | `true` | 执行 `seek absolute+exact` 等 | 全部 `pause(), vol=0`，待对齐完成后按目标状态恢复 | 同左 | 同左 | 同上 |
| `ended` / 手动暂停 / 自动片段终点暂停 | `full` 且非 hold 时保持 `false`（mpv 暂停本身即无声），`clip` 保持 `true` | `pause=yes` | **`pause(), vol=0`** | **`pause(), vol=0`** | **`pause(), vol=0`** | 同上 |
| 切换项目 / 删除当前项目 / 资料库切换 / 关闭程序 | 切换前先置 `true` 或直接 `stop`/`quit` | `stop`（切换/删除）或 `mpv_terminate_destroy`（退出） | 全部 `pause(), vol=0` | 同左 | 同左 | 同上 |

**关键状态转换顺序**：
1. **任何进入「静音 libmpv」的路径（`enterClip`、`enterStemAudition`、录音开始）**：先暂停全部辅助 `<audio>`，发 libmpv `mute=yes`（带单调 `seq`），再 seek，最后在确认 `mute=yes` 后放开激活 stem 音量。
2. **任何进入「开启 libmpv 原声」的路径（`exitClip`、片段内 seek 越界自动回 full、`stopHold` 在 full 模式）**：同步先执行 `pauseAllAuxiliary()`（`volume=0` 且 `pause()` 立即生效于 DOM），然后再发 libmpv `mute=no`。
3. **片段终点自动暂停**：继续在引擎 tick（30Hz 或 rAF）里用平滑项目时间判断 `vt >= stopAtSec - 0.025`，命中时 `transitioning` 临时置位或直接调用统一 `pauseTransport()`（同时 `master.pause()` + `pauseAllAuxiliary()`）。实测 30Hz 原型停止在 `1812.477333s`（阈值 `1812.475s`、终点 `1812.5s`），**比 `endSec` 提前了 22.67ms 停下，从未越过终点，libmpv `pause` 命令本身耗时仅 0.39~0.67ms**。
4. **切项目 / 删除 / 重命名 / 退出应用**：
   - 前端：递增 `projectGeneration`（阻止旧 `mpv://clock`/`mpv://state` 事件写入 store），调 `audioEngine.resetToFull()` 的全部 `<audio>` 停止逻辑 + `recordingStore` 若录音中先安全结束。
   - 后端 Rust：执行 `stop`（或新项目的 `loadfile path replace`）并确认 `END_FILE`/旧音频流关闭后才返回，让前端再做目录重命名或移入回收站；绝不能沿用固定 `setTimeout(350ms)` 赌 `<video>` 句柄释放（libmpv 是同步 C 调用可明确关闭）。
   - 退出钩子：在 `src-tauri/src/main.rs:2083` 现有的 `RunEvent::Exit` 分支里（紧挨 `state.sidecar.shutdown()`、`kill_running_export_on_app_exit()`、`kill_running_proxies_on_app_exit()`），加入 libmpv 的 `stop` + `mpv_terminate_destroy`（并在 `ExitRequested` 拦截先暂停防止关窗瞬间残留尾音）。`<audio>` 会随 WebView2 关闭销毁，但 **libmpv 在 Rust 主进程，必须由 Rust 显式销毁**。

### 8.2 推荐映射接口（前后端契约设计）

**后端 Rust → 前端 Tauri 命令（建议新增，集中在一个 `MpvState` 互斥/串行队列后）**：

```ts
// 所有修改状态的命令都携带 generation 与单调递增 seq，后端拒绝过期命令
interface MpvLoadArgs {
  generation: number;
  nativePath: string;          // 原生绝对路径（resolve_project_video 返回值），严禁传 convertFileSrc 的 http URL
  startSec?: number;           // 初始恢复位置（项目秒数）；用 loadfile 后 seek absolute+exact 或 start 参数精确落点
  preferredStreamIndex?: number | null; // FFprobe 容器 stream index；后端用 track-list ff-index 映射 aid
}

interface MpvAudioRouteArgs {
  generation: number;
  seq: number;                 // 单调递增，后端丢弃 seq <= lastAppliedSeq 的旧包
  mute: boolean;               // libmpv mute 属性
  volume?: number;             // libmpv volume（0~100），正常全片固定 100，不在音量键路径乱用
  speed: number;               // libmpv speed 属性（1 / 1.5 / 2 等）
  aid?: string;                // "auto" 或 track-list 音频项 id 字符串；禁止传非法 id（会变成 aid=no 静音）
}

// Tauri commands:
// mpv_load_file(args: MpvLoadArgs) -> Promise<MpvStateSnapshot>  // 内部 stop/loadfile replace，mute 初值按 full 模式 false 或调用方指定
// mpv_play(args: {generation:number}) / mpv_pause(...)          // 用 set_property("pause", flag) 或 cycle pause
// mpv_seek_exact(generation, targetSec, seq)                    // mpv_command(["seek", targetSec, "absolute+exact"])
// mpv_apply_audio_route(args: MpvAudioRouteArgs)                // 单命令原子按顺序应用 aid/speed/volume/mute；mute=true 先写 mute 再写其他，mute=false 最后写 mute
// mpv_stop(generation)                                          // mpv_command(["stop"]) 并同步清理当前播放状态
// mpv_get_snapshot() -> Promise<MpvStateSnapshot>               // 测试/调试/恢复用
```

`MpvStateSnapshot` 字段建议：`{ generation, seq, path, loaded, duration, timePos, pause, seeking, speed, mute, aid, currentAo, audioOutParams, videoWidth, videoHeight, eofReached, positionAtMonoMs }`。

**前端 `MasterPlaybackAdapter`（替换 `audioEngine` 对 `HTMLVideoElement` 的直接依赖）**：
- 查询：`getTimeSec()`（精确缓存的最近非 `seeking` 时间，或平稳外推时间——stem 漂移建议用「最近基准+短外推（≤60ms）」而非完全冻结，防止 50ms 基准阶梯让 stem 频繁变速）、`getExactTimeSec()`、`getDurationSec()`、`isPaused()`、`getSpeed()`。
- 动作（返回 Promise）：`play()`、`pause()`、`seekAbsoluteExact(sec)`、`setSpeed(rate)`、`applyAudioRoute({mute, speed, aid?})`（复用同一个 Promise 串行链，保证前端发送顺序与后端应用顺序一致）。
- 事件订阅：`on('loaded' | 'pause' | 'unpause' | 'seek' | 'restart' | 'ended' | 'speedchange' | 'tick' | 'error', cb)`。`audioEngine` 把原先对 `<video>` 的 5 个 DOM 事件监听映射到这些事件：
  - 原 `handleVideoPlay` → `unpause` 事件（开循环、`applyPlan(true)`、`kickActiveMedia()`）；
  - 原 `handleVideoPause` / `handleVideoEnded` → `pause` / `ended` 事件（`pauseAllAuxiliary()`、停循环、最终 `onFrameTime` 推送、遥测）；
  - 原 `handleVideoSeeked` → `playback-restart` 或 `seeking` 从 true 变 false 的事件（在这里做片段越界检查、`syncActiveMedia(true)`、`applyPlan(true)`、清遥测基线——**不要**在 `seek` 命令刚发出时就做最终对齐）；
  - 原 `handleVideoRateChange` → 后端 `speed` 属性变化事件。

---

## 9. 5.1 与麦克风录音兼容专项结论

### 9.1 录音流程对 `getVideo()` 的精确依赖位置与迁移方案

`src/modules/recordingStore.ts` 中依赖主视频元素的位置（`getVideo` 在 `:16` 导入，`mediaTimeToProject` 在 `:17` 导入）：

| 行号 | 代码内容（现状） | 问题与迁移方案 |
|---|---|---|
| `:480-486`（`recorder.onstop` 回调） | `const video = getVideo();` → `hintDur = video && clipNow ? Math.max(0.1, mediaTimeToProject(video.currentTime) - clipNow.startSec) : hintFallback(...)`，随后 `durHint = Math.max(hintDur, (performance.now()-recStartPerf)/1000)` | 改为从 `playerController.getVideoProjectTime()`（已重定向到 libmpv 项目时间）读取：`tNow = getVideoProjectTime()`。libmpv 暂停后 `time-pos` 实测 2s 0.0ms 漂移，前面 `:478` 先 `audioEngine.pauseManual()` 再读时间也是准确的（当前代码顺序天然安全） |
| `:525-542`（`monitorTimer`，每 **100ms** 触发一次，`:542`） | `const video = getVideo();` → `if (video && (video.paused \|\| video.currentTime >= clipEnd - 0.04)) finishRecording(video.paused && video.currentTime < clipEnd - 0.08 ? 'manual-pause' : 'auto-end')` | 改为 `const paused = isMasterPaused(); const t = getVideoProjectTime();` 用 `paused` 与项目时间 `t` 判断 `t >= clipEnd - 0.04`。**注意这里原代码 `:539-540` 用的是未转换的 `video.currentTime`（媒体时间）去比 `clipEnd`（项目时间），在旧代理偏移模式下本身就是个潜在不一致 bug**；迁移到 libmpv 原片项目时间（`time-pos` 与项目时间同基准）后该不一致自然消除，同时也把 media/project 混用的隐患彻底清掉 |
| `:436-438`（`beginRecordingWithStream`） | `audioEngine.enterClip(session, null, true); audioEngine.setRecordingCapture(true); audioEngine.refreshAudioState();` | **建议调换顺序**：在异步 libmpv IPC 世界里，`enterClip` 内部已经会执行 `applyPlan` 和 `kickActiveMedia`（启动 stem/传输），再设 `captureRecording=true` 意味着第一批异步路由命令里可能有一包 `mute=false` 或 `voice` 激活计划（虽然前端 `<audio>` 本地即时改音量不会响太久，但状态机不干净）。改为**先 `audioEngine.setRecordingCapture(true)` 再 `audioEngine.enterClip(session, null, true)`**（`configureBase`/plan 计算每次都读 `captureRecording` 字段，先设标志后整个 `enterClip` 从第一步起就只有背景声计划、libmpv `mute=yes`），或给 `enterClip` 增加 `{ capture: true }` 参数原子设置 |
| `:431-432, 795-797` 注释与 `vEchoCancellation` 默认 | 设计上靠「屏蔽演员原声、只外放背景声」防串音，所以 AEC 默认不开（`vEchoCancellation === true` 才开） | libmpv 路径下这条安全前提**完全依赖 libmpv 真的 `mute=yes`**。必须在 `beginRecordingWithStream` 启动 `recorder.start(200)` 之前 `await` 确认 libmpv 已进入静音路由（`mute=true`）且 `voice`/`rec` `<audio>` 已 `pause()`——否则演员原声会被录进录音文件 |

其他 `recordingStore.ts` 中**不能误改**的 `currentTime` / `muted`：
- `recordingStore.ts:248` 的 `ctx.currentTime` 是 `AudioContext.currentTime`（给 `playChime` 振荡器排程用的音频硬件时间），与视频无关，保持不变。
- `recordingStore.ts:663, 888, 946` 的 `osStatus.muted`（以及 `RecordingOverlay.tsx:122`、`MicSettingsPanel.tsx:85` 的 `isMuted`）读的是 **Windows 麦克风采集端点（`eCapture`）的系统静音状态**（`IAudioEndpointVolume`），**绝不是视频/libmpv 输出静音**！迁移 libmpv `mute` 时切勿与这些同名 `muted` 字段混淆。libmpv 的 `mute` 应命名 `mpvMuted` 或放在明确的 `player`/`master` 状态域中。

### 9.2 录音时钟精度与延迟校准的延续性

- 录音时的本地时间公式保持 `recordingLocalTime(t, clip) = t - clip.startSec + delayMs/1000` 不变（`playModeModel.ts:101-104`），因为 `t` 仍然是项目时间（`clip.startSec` 是原片项目时间轴秒数，libmpv 播原片 `time-pos` 与它同域）。相比旧代理模式（代理首帧平移锚点偶尔需要校准），libmpv 直接播原片反而消除了代理时间映射误差这一层不确定性。
- 录音采集时背景声外放的延迟会影响用户听到的节拍进而影响跟读早晚，用户仍可用现有 `delayMs`（`-2000..+2000ms`，`clipStore.ts:465-477`）做回放补偿；libmpv 换成静音后这条补偿机制完全保留（`rec` `<audio>` 回放仍按 `recordingLocalTime` 读取，用 `delayMs` 校正麦克风/外放链路延迟）。若希望进一步减少「背景声外放 → 用户听到 → 开口」之间的延迟，可考虑后续在设置里提供背景声低延迟提示，但不属于本次引擎替换阻塞项。
- 片段录音结束由两条机制共同保证：`audioEngine.tick` 在 `stopAtSec - 0.025` 自动暂停主传输并暂停全部辅助轨（主传输为 libmpv 时即 `mpv pause=yes` + `pauseAllAuxiliary()`），随后 `recordingStore` 的 monitor 发现 `isMasterPaused() === true` 触发 `finishRecording('auto-end')`。实测 libmpv `pause` 命令从发出到属性生效约 0.4~1ms、时间完全冻结，所以录音尾部截断会比原先依赖 `<video>` 暂停回调更干脆。注意原 monitor 间隔为 100ms（`recordingStore.ts:542`），手动暂停后最多约 100ms 才执行收尾，这是正常现状行为；若想收紧可把 monitor 调到 50ms。

---

## 10. 防双重音频的不变量与可测试断言清单

### 10.1 必须恒定成立的不变量（Invariants）

1. **唯一主传输不变量**：生产播放状态下 HTML5 主 `<video id="es-video-main">` 不存在，或永远满足 `video.paused === true && video.muted === true && video.volume === 0`（且没有 `src` 在活动）。正式切换完成后应直接移除该 `<video>`，不保留「后台偷偷播 HTML5 画面」的降级并行实例。
2. **全片 `full` 独占原声不变量**：当 `mode === 'full'` 且 `holdKind !== 'reverse'` 且非录音采集时：
   - libmpv：`aid != "no"`、`mute == false`（若产品另有用户主动静音开关则 `mute == userMuted`），`current-ao` 非空且非 `"null"`（防 `ao=default` 陷阱），有音轨时 `audio-out-params` 非空；
   - `bg`、`voice`、`rec` 三个 `<audio>` **每一个都同时满足** `paused === true && volume === 0`；
   - 无其他引擎外音频活动。
3. **片段/试听 libmpv 强制静音不变量**：`mode === 'clip'`（含 `solo` 试听）或 `captureRecording === true` 时，libmpv `mute === true` 恒成立。不允许只设置 `<video>.muted = true` 而不设置 libmpv `mute`。
4. **人声严格二选一不变量**：任意时刻采样（包括 Ctrl+↑/↓ 连按、快速点音轨、`updateClipSession` 与 `preloadRecordingUrls` 异步回调交错时）都不存在 `!voice.paused && voice.volume > 0 && !rec.paused && rec.volume > 0`。
5. **非选中 `<audio>` 双保险不变量**：任何 `plan.*Active === false` 或 `deactivateAux` 处理过的 `<audio>` 都必须满足 `paused === true && volume === 0`（比单纯 `volume=0` 或单纯 `paused` 多一层保护；注意目前 `holdMuted` 分支 `audioEngine.ts:429-431` 只 `pause` 不清零 volume，迁移时建议统一改成也调 `deactivateAux` 或补 `volume=0`，使该断言无例外成立）。
6. **录音采集原声零泄漏不变量**：从倒计时结束正式进入录音到 `recorder.onstop` 清理完成全程：`libmpv.mute == true`、`voice.paused && voice.volume == 0`、`rec.paused && rec.volume == 0`。录音采集期间即使 `mode` 被意外切回 `full`，`applyRecordingCapturePlan` 也必须优先压住原声（`playModeModel.ts:209-220` 目前无条件 `videoMuted:true` 并关 voice/rec，对应迁移后必须同样压 libmpv `mute`）。
7. **命令顺序与代次不变量**：后端只接受当前 `projectGeneration` 的 `mpv_apply_audio_route`，且同一 `generation` 内 `seq` 严格单调递增（拒绝迟到旧包）；所有路由状态变更经过单一串行入口，不允许任意模块绕过 `audioEngine`/`playerController` 直接 `invoke` 改 libmpv `mute/aid/volume`。
8. **生命周期零残留不变量**：切项目/删除/重命名后 500ms 内旧文件 libmpv 音频会话消失或非 Active；窗口关闭进入 `RunEvent::Exit` 后 libmpv 被 `terminate_destroy`，进程退出后系统中不再有任何该进程音频会话或声音输出。
9. **外部旁路音频不干扰主断言（或受控隔离）**：`#es-mic-test-player` 若存在并正在播放，要么策略上在 `startMicTest` / 打开试听时主动 `pauseManual()` 暂停主播放器与 stems，要么在自动化断言里显式过滤该会话并禁止它在主播放测试用例期间 autoPlay。

### 10.2 三方验证方法与「音频会话峰值」使用要点（含实测依据）

三方数据来自：
- **方 1（Rust libmpv 属性）**：后端直接 `mpv_get_property` 读取 `mute`（FLAG）、`aid`（STRING）、`pause`（FLAG，注意属性名）、`current-ao`（STRING）、`aid` 对应音轨信息、`speed`，打包进测试快照接口，避免前端谎报。
- **方 2（前端 DOM `<audio>` 状态）**：`audioEngine.getDebugSnapshot()` 导出 `bg/voice/rec` 的 `{paused, volume, muted, currentTime, playbackRate, src}`，以及 `#es-mic-test-player`（若挂载）和 legacy `<video>`（若挂载）的对应状态。
- **方 3（Windows Core Audio 音频会话峰值/状态，独立于前两方的客观物理输出）**：
  - Rust 侧已具备全部依赖（`Cargo.toml:19-32` 已有 `windows 0.62.2` 的 `Win32_Media_Audio`、`Win32_Media_Audio_Endpoints`、`Win32_System_Com`）；`mic.rs:240-266` 已有 `CoInitializeEx` 与 `IAudioMeterInformation` 用法。
  - 通过 `IMMDeviceEnumerator` → 默认 `eRender` 扬声器设备 `IMMDevice::Activate(IAudioSessionManager2)` → `GetSessionEnumerator` → `IAudioSessionEnumerator::GetSession(i)` 拿到 `IAudioSessionControl`：
    - `GetProcessId()` 区分会话归属进程：**libmpv 的会话属于 Tauri 主进程（`english-shadow.exe` PID）**；WebView2 的 `<audio>` 音频渲染通常发生在 WebView2 的音频工具/renderer 子进程（`msedgewebview2.exe`，PID 属于本应用 WebView2 进程树），按 `ProcessId` 分组即可把 libmpv 输出与 WebView2 `<audio>` 输出**拆开独立测量**（用 `CreateToolhelp32Snapshot` 或前端上报 renderer PID 方式确认 PID 集合）。
    - `IAudioSessionControl::GetState()`（`AudioSessionState`：`0 = Inactive`、`1 = Active`、`2 = Expired`）判断会话是否活跃；`QueryInterface` / `cast::<IAudioMeterInformation>()` 后调 `GetPeakValue(&mut f32)` 取该会话 PCM 峰值；同时可读 `ISimpleAudioVolume::GetMute()/GetMasterVolume()` 排除「系统会话被静音导致 peak=0」的假阴性。
  - **本次 ctypes 实测验证过这套方法的真实行为**（`IAudioMeterInformation` 在会话控制对象上 `QueryInterface` 直接可用）：

    | libmpv 配置（`ao=wasapi`） | `aid` / `mute` 读回 | `time-pos` 是否前进 | 会话活动状态 | 会话峰值 `GetPeakValue()` | 关闭 mpv 后残留会话 |
    |---|---|---|---|---|---|
    | `aid=auto, mute=false, volume=3`（正向对照） | `"1"` / `false` | 3.04s 内前进约 3.08s | 有 `Active(1)` 会话 | 最大 **1.158e-5 > 0** | 会话控制对象短暂残留，状态为 **`Inactive(0)`** |
    | `aid=auto, mute=yes, volume=100` | `"1"` / `true` | **前进约 3.13s** | **会话仍为 `Active(1)`**（因为管线在跑） | **全部采样严格 `0.0`** | 状态转 `Inactive(0)` |
    | `aid=no, mute=false` | `"no"` / `false` | 正常前进 | **没有任何 `Active(1)` 会话**（只有历史 `Inactive(0)` 项） | 无活动会话可产生峰值（0.0） | 同上 |
    | `ao="default"`（错误配置反例） | `aid="1"` / `mute=true` 或 `false` | **照常前进 2.002s/2s** | **Active 会话数为 0**（`current-ao=None`） | 无输出（无声） | — |

  - 从这张实测表提炼 **4 条防踩坑测试准则**：
    1. `mute=yes` 时 WASAPI 会话**仍是 Active(1)** 只是峰值恒为 0——所以「会话 Active」不能用来判断 libmpv 在发声，必须结合 `GetPeakValue()` 和 mpv `mute` 属性。
    2. `pause()` 或 mpv 销毁后，会话枚举里会**残留 State=0 (Inactive) 的会话对象**——断言「没有声音输出」时要过滤掉 `State != 1` 的非活跃会话，或者测连续 1~2s 峰值全 0，不要简单断言「会话列表长度 == 0」。
    3. 原片有自然安静段落，**播放中但恰好静音片段时 peak 也可能是 0**。因此正向断言「某路应该在发声」时必须在已知高能量片段或注入的测试音源上测量累计 1~2s 的最大峰值 > 阈值；反向断言「某路必须静音」则测「峰值恒 0」+ `mute/paused` 状态双保险，不会受内容安静影响。
    4. WebView2 的提示音 chime 会在录音开始头 ~240ms 发声，测试录音路径时在开始录音后的前 300ms 跳过「WebView2 会话峰值 > 0 必来自背景 stem」的归因（或测试配置中 `chimeEnabled=false`）。

### 10.3 可测试断言清单（可直接转成集成测试/E2E 断言）

| 编号 | 测试场景 | libmpv 属性断言（后端直读） | `<audio>` / `<video>` 状态断言 | Windows 音频会话断言（PID 分组 + `GetState`/`GetPeakValue`） |
|---|---|---|---|---|
| A1-01 | 打开未分离项目，`full` 播放 3s | `loaded=true, pause=false, mute=false, aid != "no", current-ao == "wasapi"`（或显式选择的有效 AO，非 `"null"`），`time-pos` 3s 推进在 `2.85~3.15s` | `bg/voice/rec` 全部 `paused==true && volume==0`；legacy `<video>` 不存在或 `paused && muted` | 主进程（libmpv）至少一个会话 `State==Active` 且 2s 内 `max(GetPeakValue()) > 0`（在已知有声段测）；WebView2 进程组无 `Active` 音频会话或峰值恒 0 |
| A1-02 | 打开**已分离**项目，`full` 播放 | 同 A1-01（分离完成不劫持全片） | 3 个 stem `<audio>` 全部 `paused && volume==0` | libmpv 会话有非零峰值；WebView2 stem 会话无 `Active` 或峰值恒 0 |
| A1-03 | 全片手动暂停 | `pause=true`，`time-pos` 在随后 1s 内变化量 `== 0.0`（误差 <0.001s） | 3 个 stem `<audio>` 保持 `paused && volume==0` | libmpv 会话峰值连续 1s 恒 `0.0`（即便 `State` 短暂仍 Active） |
| B1-01 | `clip` `voiceSource='original'`（区间内有分离）播放 3s | `mute=true`、`aid` 未变成 `"no"`（保持选中）、`pause=false` | `bg.paused==false && bg.volume>0`（bgActive 时）；`voice.paused==false`（voiceActive 时）；**`rec.paused==true && rec.volume==0`**；`video` 不发声 | 主进程（libmpv）会话 2s 内 `GetPeakValue()` **最大值严格 == 0.0**；WebView2 进程组有 `Active` 会话且峰值在已知有声段 > 0（确认不是「两边都哑」的假通过） |
| B1-02 | `clip` `voiceSource=<recId>`（有个人录音） | `mute=true` | **`voice.paused==true && voice.volume==0`**；`rec` 在 `recLocal >= 0 && < recDur-0.02` 时 `paused==false` 且 `volume>0`；一旦 `recLocal` 越界 `rec` 也立即 `pause()` 且 `volume==0` | 主进程会话峰值恒 0；WebView2 会话有声来自 rec |
| B1-03 | 100 次随机交错切换 `voiceSource`（`original` ↔ 录音1 ↔ 录音2）与 `switchVoiceByStep(±1)`（间隔 20~80ms） | 最终 `mute=true` | 每一采样点都满足**人声互斥不变量**：绝无 `!voice.paused && voice.volume>0 && !rec.paused && rec.volume>0`；非选中元素全部 `paused && volume==0`；序列结束后最终生效的 `aid/mute` 对应最后一次用户选择（`seq` 单调性测试） | 全过程主进程会话峰值恒 0；WebView2 会话不出现「原声 MP4 音频流」特征（主进程无声即可反证） |
| B1-04 | 片段 `seekTo(片段外)`（小于 `start-0.05` 或大于 `end+0.05`） | libmpv `pause` 保持原播放态，`mute` 切换为 **`false`**（自动回 `full`）且 `time-pos` 跳到目标 ±20ms 内 | 引擎与 store `playMode` 均变 `'full'`；`bg/voice/rec` 全部 `pause() && volume==0`（在 libmpv `mute` 变 false 之前或同拍完成） | 切回 full 稳定后 WebView2 stem 会话峰值归 0、主进程会话在 loud 段峰值 >0，无持续双声窗口 |
| C1-01 | 独立试听 `solo='background'` | `mute=true` | 仅 `bg` 可播；`voice` 与 `rec` 全部 `paused && volume==0` | 主进程峰值恒 0；WebView2 峰值对应 `bg` |
| C1-02 | 独立试听 `solo='originalVoice'` | `mute=true` | 仅 `voice` 可播；**`bg` 也必须 `paused && volume==0`**，`rec` 同样停 | 主进程峰值恒 0；WebView2 峰值对应 `voice`（可借只含背景声的测试切片验证：voice 试听时该背景音切片不得发声） |
| D1-01 | `captureRecording=true` 录音全程 | `mute=true`（无论是否尝试切模式） | 从 `recorder.start` 到 `onstop` 清理后：`voice.paused && voice.volume==0`、`rec.paused && rec.volume==0` 100% 采样成立；`bg` 按计划 | 录音开始后跳过前 300ms chime 窗口，主进程会话峰值恒 0；WebView2 会话若 bgActive 则只有背景声能量 |
| E1-01 | 长按 `startReverseHold(2)` 2s 后松开 | hold 期间 `mute=true`、`pause=true`；松手后 `speed=1` 且 `mute` 恢复当前模式应有值（`clip` 仍 `true`、`full` 变 `false`） | hold 期间 3 个 `<audio>` 全 `paused` 且 `volume==0`（按加固后不变量）；松手后按模式恢复 | hold 期间主进程会话峰值恒 0，WebView2 会话峰值恒 0 |
| E1-02 | `full` 长按 `startForwardHold(2)` 再松开 | hold 期间 `speed` 读回 `2.0`、`mute=false`；松手后 `speed` 回到 `1.0` | 3 个 `<audio>` 全程 `paused && volume==0` | 无 WebView2 stem 会话激活 |
| F1-01 | 连续快速切项目 A→B→A（每 200ms 一次）并立即播放 B | 最终 `path` 属于 B、`generation` 为最新值；A 的迟到 `mpv://clock` 事件被丢弃，`store.currentTime` 不出现 A 的大跳位置；libmpv 音频输出只有一路 | `bg/voice/rec` 不串用 A 项目的 `bgUrl/voiceUrl/recUrl`（检查 `src` 与当前 `projectId` 匹配） | 主进程不存在同时两路 Active 的媒体输出；切稳后只有当前进程的正常音频路由（full 有声则 1 路 libmpv，clip 则 libmpv 峰值 0） |
| F1-02 | 删除当前打开项目 / 重命名当前打开项目 | `delete`/`rename` API 调用前或返回前 libmpv 已 `stop` 并释放旧文件句柄 | 引擎 `mode='full'`、3 个 `<audio>` `pause() && volume==0` | 操作期间无残留旧文件音频会话；重命名文件夹/移入回收站成功不报文件占用 |
| F1-03 | 窗口关闭 / 应用退出 | `RunEvent::Exit` 执行 `mpv_terminate_destroy`（`client.h:542`） | WebView 销毁前 3 个 `<audio>` 已 pause（双保险） | 进程退出后 `GetAllSessions` 中该进程 PID 无 `Active` 会话，无声卡残留播放声 |
| N-01（负面对照，防断言失效） | 故意在 `clip` 测试里通过测试钩子把 libmpv `mute` 改为 `false` 播放 2s（已知有声段） | 钩子确认 `mute` 读回 `false` | stems 仍在播 | 三方断言**必须失败报警**（主进程会话 `GetPeakValue() > 0` 被捕获）；同样故意让 `voice` 与 `rec` 同时取消静音，`paused/volume` 互斥断言必须失败 | 证明三重检测器本身有效、不是永远报绿的摆设 |

---

## 11. 迁移实施顺序建议（给主 Agent 的执行清单）

1. **后端先行封装 `MpvPlayer` 与串行命令队列**：
   - 初始化选项：`vo` 按渲染子方案设置（本次非 GUI 测试用 `null`；嵌入窗口方案按 Agent A 结论），**`ao` 不要设 `"default"` 或 `",null"`**（推荐不设 `ao` 让其默认解析为 `wasapi`，或显式 `"wasapi"` 并在 `AUDIO_RECONFIG` 后检查 `current-ao`），`audio-channels="stereo"`、`rebase-start-time="yes"`、`config="no"`、`load-scripts="no"`、`terminal="no"`、`osc="no"`、`sid="no"`、`sub-auto="no"`、`save-position-on-quit="no"`、`resume-playback="no"`、`keep-open="yes"`。
   - 监听 `time-pos`（50ms 定时读取，20Hz 推送）、`pause`、`speed`、`duration`、`mute`、`aid`、`current-ao`、`seeking` 与事件 `FILE_LOADED/END_FILE/SEEK/PLAYBACK_RESTART/AUDIO_RECONFIG`。
   - `loadfile` 使用原生绝对路径；`aid` 通过 `track-list` 的 `ff-index` → `id` 映射；所有 seek 用 `"absolute+exact"`；所有路由更新走带 `(generation, seq)` 校验的单命令 `mpv_apply_audio_route`。
   - 挂接 `main.rs:2083` `RunEvent::Exit` 做 `stop` + `mpv_terminate_destroy`；在 `stop`/`loadfile replace` 返回前确保旧流已卸载（保证重命名/删除释放文件句柄）。
2. **前端引入 `MasterPlaybackAdapter` 与 `playbackClock`**：
   - `playerController` 改为代理 master 传输；`getVideoProjectTime()` 返回 libmpv 项目时间；`startForwardHold` 设 `speed`，`startReverseHold` 用带背压的 `absolute+exact` + `holdTargetT` 累计器 + `mute=yes`。
   - `store.currentTime` 只由 `playbackClock`（20Hz 后端事件 + 事件即时更新）与统一 `seekTo` 写入；`playing` 由 libmpv `pause` 状态驱动；移除 `VideoPlayer.tsx:107-112` `onTimeUpdate` 写 store 的双通道。
3. **改造 `audioEngine` 为「libmpv + 3 `<audio>`」混合引擎**：
   - 去掉 `<video>` DOM 事件绑定与 `mediaTimeToProject` 依赖，用 master 时间、`speed`、`pause`。
   - `plan.videoMuted`（含 `holdMuted`、录音 capture）写入 **libmpv `mute`**；删除任何对 `<video>.play()/pause()/muted/currentTime` 的运行时依赖。
   - 加固 `holdMuted` 分支也归零音量；进入片段统一 `transitioning` 流程，采用 7.4 节「手势内静音启动 `<audio>` + IPC 确认 libmpv mute 后放音」消除重叠窗口与 autoplay 风险；片段内出界自动回 `full` 时先停 stems 再 `mute=no`。
   - `recordingStore.ts:436-438` 调整为先 `setRecordingCapture(true)` 再 `enterClip`，并在 `recorder.start` 前确认 libmpv `mute=yes` 已生效；`:480-486, 527-541` 改读 libmpv 项目时间与 `isPaused()`。
4. **退役或隔离 HTML5 专用兼容链与旁路发声源**：
   - libmpv 模式下不调用 `mediaCompatStore.startForProject` 的 `probeNativePlayback` 与代理转码（保留 FFprobe 元信息展示、音轨列表映射）；删除/停用 `#es-video-main` 的活动 `src`。
   - 在 `MicSettingsPanel` 测试录音/试听播放前调用主传输 `pause`（或测试断言显式隔离），避免第 4 个 `<audio>` 自动播放叠加。
   - 用第 10 节 A/B/C/D/E/F/N 系列断言做集成验收，其中 **N-01 负面对照必须先跑通**，证明测试能抓到故意制造的双重发声。

---

## 附录：本次实测脚本与原始结果位置

全部位于允许的工作目录 `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.libmpv-agent-work\C\`（不在仓库内，未污染生产源码）：

| 文件 | 内容 |
|---|---|
| `mpv_helper.py` | ctypes 封装（正确按 v0.42 `client.h` 常量定义 `SEEK=20`、`PLAYBACK_RESTART=21`、`PROPERTY_CHANGE=22`，解析 `mpv_event_property`） |
| `test_clock_matrix.py` / `clock_results.json` | `aid=no` vs `mute=yes` × `ao=null` vs `ao=wasapi` 的加载、5s 1x、暂停 2s、恢复延迟、1.5x 倍速 3s 数据 |
| `test_seek_precision.py` / `seek_results.json` | 早期多 flag 探索（含 `seeking` 期间乐观 `time-pos` 原始观测） |
| `test_seek_settle.py` / `seek_settle_results.json` | 8 目标 × 5 种 seek 参数 × 暂停/播放两组落点误差与 restart 延迟、周边关键帧时间戳 |
| `seek_semantics_clean.json` | 从 `800.125s` 统一起点对无 flag/`absolute`/`absolute+exact`/`exact`/`absolute+keyframes`/`relative`/`relative+exact` 的干净逐步时间序列（证明 `exact` 单独是相对 seek、无 flag 是 `relative+keyframes`、`seeking=true` 返回乐观目标） |
| `clean_playing_seek_aid_vs_mute.json` | 播放态 `aid=no` vs `mute=yes` 的 `absolute+exact` 固定目标往返 seek 对比 |
| `time_pos_granularity_100hz`（脚本标准输出已完整录入第 6.1 节表格） | 精确 200 点/2s 的 `time-pos` 步长与 `PROPERTY_CHANGE` 合并间隔对比（含 `vid=no` 音频时钟） |
| `wasapi_session_peak_results.json` | Windows `IAudioMeterInformation` 对 unmuted(peak>0)、`mute=yes`(peak=0 但会话 Active)、`aid=no`(无 Active 会话) 三种状态实测 |
| `ao_default_failure_check.json` | `ao="default"` 字面驱动名不存在导致无声但 `time-pos` 照走的实证 |
| `a2_extraction_benchmark.json` | 全片 `original_mix.wav` 提取（13.293s，626.95MB）与 AAC `-c:a copy`（1.007s，92.66MB）基准（大临时文件已删，仅留结果 JSON） |
| `test_drift_prototype.py` / `drift_prototype_results.json` | 用两个独立 libmpv 实例模拟「主视频时钟 + 外部 WAV 从时钟」跑现有 `computeDriftCorrection` 原型：30Hz 直读主时钟残差 p50≈12~14ms、p95≈30.6~35.6ms、基本不触发 seek（0~1 次），自动暂停提前 `endSec` 22.67ms 停住；对照 10Hz 基准外推喂音频环会使残差 p95 增大到 65~73ms（因此字幕外推和音频对齐采样策略分开设计） |
| `extrap_bias_results.json` | 10Hz 基准 `performance.now()` 外推在 1x 与 1.5x 下的有符号偏差与绝对误差统计 |
| `channel_and_reverse_hold_results.json` | `audio-channels` 运行时 stereo↔5.1 切换、`audio-pitch-correction` 默认 yes、`track-list` 字段、暂停状态无背压精确 seek 模拟 2x 快退的墙钟拉伸实测 |
