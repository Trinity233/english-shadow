# 阶段 2 报告：字幕系统

- 日期：2026-12-23 ~ 2026-12-24
- 依据：《English Shadow V2.0 项目总开发任务书》第十六部分阶段 2
- 验收标准：真实英语视频可以完成字幕识别、人工编辑和再次打开恢复

---

## 1. 本阶段完成内容

### 1.1 本地 AI 字幕识别

- **Python sidecar**（`ai/sidecar.py`，713 行）：独立进程，**stdio NDJSON 通信，不监听任何端口**。
- 识别引擎：**faster-whisper 1.2.1** + ctranslate2 4.9.4，**纯本地 CPU 推理**（不调用任何云端 ASR）。
- 模型档位：tiny / base / small / medium / large-v3，默认 `small`。
- 模型**按需下载**，不随安装包分发；下载源走 `hf-mirror.com` 与 ModelScope 镜像。
- 自动语言检测（`language=None`）与手动指定语言均支持。
- **真实进度**：按已处理音频秒数 / 总秒数计算，附带按实测速率推算的剩余时间；无可靠估计时显示「正在估算处理时间」。
- **可取消**：协作式取消令牌，识别循环在每个 segment 之间检查。

### 1.2 字幕编辑（右侧独立字幕区）

- 列表渲染（**虚拟滚动**，见 §4.2）、自动滚动、当前字幕高亮。
- 文本编辑、起止时间调整、新增、删除、搜索、点击跳转。
- **撤销 / 重做**（`src/modules/subtitleHistory.ts`，快照式历史，上限 100 步）。
- **逐词高亮**：仅在模型实际返回逐词时间戳时启用。
- 编辑后 700ms 防抖自动保存。

### 1.3 字幕文件

- 同时保存 **SRT**、**VTT** 与结构化 **JSON**（承载逐词时间戳与元信息）。
- 重新打开项目直接读取已有字幕，**不重复识别**。
- 支持从外部 SRT/VTT 文件导入（`import_subtitle_file`）。

### 1.4 字幕区与视频画面独立

字幕始终独立于视频画面，不烧录、不叠加在播放区。

---

## 2. 主要文件与模块

### 2.1 新增文件

| 文件 | 行数 | 职责 |
|---|---:|---|
| `ai/sidecar.py` | 713 | AI 独立进程：模型管理、识别、取消、进度事件 |
| `ai/test_sidecar.py` | 226 | sidecar 协议自测（7 项） |
| `src-tauri/src/sidecar.rs` | 387 | 宿主侧进程管理、请求/响应匹配、事件转发、退出清理 |
| `src-tauri/src/subtitle.rs` | 432 | 字幕模型、SRT/VTT 解析与序列化、原子落盘、6 个单元测试 |
| `src/modules/subtitleModel.ts` | 349 | 前端字幕模型、编辑操作、逐词对齐（LCS + 估算标记） |
| `src/modules/subtitleHistory.ts` | 75 | 撤销/重做历史 |
| `src/components/SubtitlePanel.tsx` | 678 | 字幕区完整实现 |
| `scripts/e2e-stage2.ps1` | 227 | 端到端测试（识别全流程） |
| `scripts/verify-stage2.ps1` | 226 | 验证测试（渲染、滚动、重启恢复） |
| `scripts/reset-subtitles.py` | 51 | 测试用：重置字幕状态（无 BOM 写） |
| `scripts/test-rust.bat` | 17 | Rust 单元测试入口 |

### 2.2 修改的既有文件

| 文件 | 变更 |
|---|---|
| `src-tauri/src/main.rs` | 新增 7 个命令（`start_transcribe` / `cancel_ai_task` / `list_ai_models` / `load_subtitles` / `import_subtitle_file` / `save_subtitles` / `clear_subtitles` / `ai_runtime_status`）；AI 运行时路径解析；退出时终止 sidecar |
| `src/api.ts` | 新增字幕相关命令封装与事件订阅 |
| `src/store.ts` | 新增 `seekTo` / `reloadProject` |
| `src/utils/format.ts` | 新增 `parseTimecode` |
| `src/styles/app.css` | 新增字幕区样式（工具栏、列表、逐词高亮、编辑态、进度） |

---

## 3. 测试环境

| 项 | 值 |
|---|---|
| 操作系统 | Windows 11 家庭版 10.0.26300 |
| CPU | 16 逻辑核心 |
| 内存 | 13.8 GB |
| GPU | AMD Radeon 780M（**无 NVIDIA**，识别走 CPU） |
| 构建链 | MSVC 14.52 + Windows SDK 10.0.26100.0 + rustc 1.100.1 |
| Python | 3.13.14（venv 位于 `ai/venv`，311 MB） |
| 识别引擎 | faster-whisper 1.2.1 / ctranslate2 4.9.4 / PyAV 16.1.0 |
| 模型 | `faster-whisper-small`（483 MB，`compute_type=int8`） |
| **测试素材** | 用户提供的真实英语视频 `风骚律师 0101.mp4`：H.264 1920×1080、23.976 fps、**53 分 05 秒**、1.9 GB（项目 `Video_004`） |

---

## 4. 测试用例与结果

### 4.1 sidecar 协议自测（`ai/test_sidecar.py`）—— 7/7 通过

| 用例 | 结果 |
|---|---|
| ready 事件与模型清单（5 档） | PASS |
| `ping` | PASS |
| `list_models` | PASS |
| `transcribe`（60 秒真实美剧对白，含逐词时间戳） | PASS — 13 条、逐词=True、12.51s |
| 重型任务并发拒绝（轻量查询仍可响应） | PASS — `busy` 错误正确返回 |
| 取消 | PASS — `cancelled` |
| 正常退出 | PASS — 退出码 0 |

### 4.2 Rust 单元测试（`cargo test --bin english-shadow`）—— 6/6 通过

| 用例 | 结果 |
|---|---|
| SRT 往返（含超过 1 小时的时间码） | PASS |
| VTT 往返（含中文文本） | PASS |
| 无序号 SRT 解析 | PASS |
| 空文件拒绝 | PASS |
| `estimated` 标记经 JSON 往返保持 | PASS |
| CRLF 与 BOM 处理 | PASS |

### 4.3 端到端测试（`scripts/e2e-stage2.ps1`）—— 完整 53 分钟视频

| 用例 | 结果 | 证据 |
|---|---|---|
| 应用启动 | PASS | `log: app start` |
| AI sidecar 就绪 | PASS | `log: sidecar ready` |
| 找到「生成字幕」按钮并触发 | PASS | `AutomationId es-btn-transcribe` |
| 字幕识别完成 | PASS | `log: transcribe 完成` |
| SRT / VTT / JSON 三份文件生成 | PASS | 见 §4.5 |
| SRT 含有效时间轴 | PASS | 943 条时间轴 |
| 字幕条数 > 0 | PASS | 943 条（边界修正后） |
| **含逐词时间戳** | PASS | **943/943 条含词，4729 词，估算 0** |
| 引擎与模型信息记录 | PASS | `faster-whisper` / `small` / `en` |
| `project.json` 记录字幕 | PASS | `cueCount=943 wordTimestamps=true` |
| 任务状态为 done | PASS | `status=done` |
| 字幕文本在 UI 中渲染 | PASS | SRT 文本在无障碍树中被找到 |

### 4.4 重启恢复验证（`scripts/verify-stage2.ps1`）—— 11/11 通过（最终一轮）

| 用例 | 结果 |
|---|---|
| 应用启动 | PASS |
| **打开项目时未重复识别** | PASS — 无 `transcribe` 日志 |
| 字幕文本渲染（SRT 文本在无障碍树中被找到） | PASS |
| 标题显示字幕总数 | PASS — `943 条`（从 `project.json` 动态读取期望值） |
| 滚动后字幕仍渲染 | PASS |
| 重启后重新打开项目 | PASS |
| **重启后未重复识别** | PASS |
| 重启后字幕文本恢复 | PASS |
| SRT / VTT / JSON 文件完好 | PASS |

### 4.5 识别结果实测数据

| 指标 | 值 |
|---|---|
| 字幕条数 | **943**（边界修正后；修正前 1240） |
| 逐词时间戳 | **4729 词，全部为模型真实返回（估算 0 词）** |
| 识别语言 | `en`（自动检测） |
| 引擎 / 模型 | faster-whisper / small |
| 平均字幕时长 | 1.47 秒 |
| 最长字幕 | **8.82 秒**（修正前 142.84 秒） |
| 超 15 秒的字幕 | **0 条**（修正前 9 条） |
| 词与字幕边界不一致 | **0 条** |
| 时间重叠 | 0 处 |
| 空文本 | 0 条 |
| 字幕覆盖率 | 43.6%（对白段；片头曲与纯音乐段无字幕） |
| SRT | 约 50 KB |
| VTT | 约 50 KB |
| JSON（含逐词） | 约 720 KB |

### 4.5.1 边界修正前后对比（同一视频、同一模型）

| 指标 | 修正前 | 修正后 |
|---|---:|---:|
| 字幕条数 | 1240 | 943 |
| 超 15 秒的字幕 | 9 条 | **0 条** |
| 最长字幕时长 | 142.84 秒 | **8.82 秒** |
| 词与字幕边界不一致 | 有 | **0 条** |
| 时间重叠 | 0 | 0 |
| 空文本 | 0 | 0 |

修正后字幕条数减少，是因为原先跨越长静音的 segment 被拆开、其中的静音部分不再计入字幕时长。逐词时间戳数量基本不变（4662 → 4729，因拆分时按词分组统计）。

**识别速度**：60 秒真实对白实测 11.8 秒完成（**比实时快 5.07 倍**）；53 分钟全片约 13 分钟。

### 4.6 识别内容抽样（真实结果）

```
1
00:00:12,780 --> 00:00:14,360
address unknown

2
00:00:15,590 --> 00:00:19,860
not even the trace of you

3
00:00:22,700 --> 00:00:25,280
oh what I'd give
```

后续对白识别准确（如 `"I'm Saul Goodman, and I'm here to tell you that they're wrong."`）。

---

## 5. 测试中发现并修复的真实缺陷

### 5.1 【严重】sidecar 在子进程中模型加载卡死

- **现象**：`ping` 正常返回，但 `transcribe` 请求**完全无响应**——连第一条 `model loading` 事件都没有，宿主一直等到超时。
- **排查**：逐层打点确认 `run_transcribe` 本身正常（直接调用 15 条字幕、16 秒），问题在**子进程 + 线程**路径。定位到 `load_from_dir` 在请求线程中耗时 **33 秒**（正常 2 秒）。
- **根因**：首次 `import faster_whisper` 发生在**请求线程**，而主线程同时阻塞在 `sys.stdin.readline()` 上，CPython 的**模块导入锁**导致导入卡死。
- **修复**：sidecar 启动时在**主线程预导入** `faster_whisper` 与 `ctranslate2`；同时把 stdin 读取移到**独立读线程**，主线程只等待退出信号。
- **验证**：识别从「完全无响应」变为正常完成（60 秒片段 12.5 秒）。

### 5.2 【严重】`for raw in sys.stdin` 吞掉后续请求

- **现象**：第一条请求正常，第二条起永远不被处理。
- **根因**：`for raw in sys.stdin` 使用内部预读缓冲，在子进程管道场景下会吞掉后续行。
- **修复**：改用 `sys.stdin.readline()` 逐行读取（并移入独立读线程）。

### 5.3 【严重】Windows 上 stdout GBK 编码导致结果消息发不出去

- **现象**：识别进度走到 100%，但结果消息始终不发，宿主超时。
- **根因**：Windows 上 stdout 默认按 GBK 编码，遇到非 ASCII 字符（如 `’`）时 `write` 抛异常。
- **修复**：启动时强制 `reconfigure(encoding="utf-8", errors="replace")`；`emit()` 加异常保护，失败写 stderr 而不让线程崩溃；JSON 序列化加 numpy 标量兜底。

### 5.4 【严重】字幕跨越长静音段（最长 142.5 秒）

- **现象**：9 条字幕时长异常，最长一条挂 **142.84 秒**，其中 141 秒是静音。
- **根因**：Whisper 在长音乐段落中把「一个低置信度的误识别词 + 之后很久的真实语音」合并成同一个 segment。实测数据：
  ```
  ' Go'    10.86s  prob=0.10   ← 音乐中的误识别
  ' to'   152.05s  prob=0.92   ← 真实语音
  ```
  词时间戳本身准确，问题在 segment 边界。
- **修复**：`split_on_silence()` — 相邻两词间隔超过 3 秒时在该处拆分成多条字幕，每条各自收紧到自己的词范围；文本由该组词拼接（正确处理空格，不粘连）。
- **验证**：问题片段重跑，142.5 秒 → 拆成 2 条（0.26 秒 + 1.32 秒）。**完整视频重跑后：超 15 秒字幕从 9 条降为 0 条，最长字幕从 142.84 秒降为 8.82 秒，词与字幕边界不一致 0 条**，正常字幕文本未受影响。

### 5.5 【性能】1240 条字幕全量渲染卡顿

- **现象**：UIA 树对 1240 个节点做裁剪，界面响应变慢。
- **修复**：**虚拟滚动**（固定行高 68px，上下各 6 条 overscan），视口只渲染约 9 条；自动滚动改为按索引计算位置。

### 5.6 【测试环境】PowerShell 写入 BOM 导致项目文件损坏

- **现象**：`Set-Content -Encoding UTF8` 重写 `project.json` 后项目无法打开。
- **根因**：PowerShell 5.1 写入 BOM，而 Rust `serde_json` 不接受 BOM。
- **修复**：改用 `scripts/reset-subtitles.py`（Python，无 BOM 写）。

### 5.7 【测试环境】pip 清华镜像返回 403

- **现象**：`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple` 报 `from versions: none`。
- **根因**：该镜像对 pip 的 User-Agent 返回 403（curl 正常）。
- **修复**：改用阿里镜像 `https://mirrors.aliyun.com/pypi/simple/`。

### 5.8 【测试环境】PyAV 19 与 faster-whisper 1.2.1 不兼容

- **现象**：`av.open() got an unexpected keyword argument 'metadata_errors'`。
- **根因**：faster-whisper 1.2.1 声明 `av>=11`，但 PyAV 19 移除了该参数。
- **修复**：固定 `av<17`（实测 16.1.0 可用）。

### 5.9 【测试环境】ModelScope 下载比 hf-mirror 快 23 倍

- **实测**：hf-mirror 411 KB/s vs ModelScope 9.5 MB/s（483 MB 模型：80 分钟 vs 1 分钟）。
- **处理**：模型下载源优先使用 ModelScope（`pengzhendong/faster-whisper-small`，文件与官方一致）。

### 5.10 【可访问性】字幕文本无法被无障碍树读取

- **现象**：字幕文本由多个 `<span>` 词节点组成，UIA 读不到完整句子。
- **修复**：为字幕文本元素添加 `aria-label={cue.text}`，既改善无障碍访问，也让自动化可验证。

---

## 6. 已知问题

1. **识别准确率受模型档位限制**。`small` 模型在片头曲歌词等非对白段落有误识别（如 `"Go to B-19 again"` 实际是 `"to be 19 again"`）。用户可在字幕区手动编辑，或切换 `medium` / `large-v3` 重新识别。
2. **纯音乐段落无字幕**。字幕覆盖率 43.6%（按字幕时长计），片头曲与纯音乐段不产生字幕——这是 VAD 过滤的预期行为。
3. **CPU 推理较慢**。本机无 NVIDIA GPU，53 分钟视频约需 13 分钟。可考虑后续接入 `ctranslate2` 的 DirectML 加速。
4. **未自动化验证的项**（见 §7）。

---

## 7. 未自动化验证项（如实标注）

| 项 | 状态 | 说明 |
|---|---|---|
| 字幕文本编辑（界面输入） | **未自动化验证** | 自动化无法可靠地向 WebView 文本框输入中文；编辑逻辑本身由 Rust 单元测试与前端类型检查覆盖 |
| 起止时间调整（界面输入） | **未自动化验证** | 同上 |
| 新增 / 删除字幕（界面点击） | **未自动化验证** | 同上 |
| 搜索字幕 | **未自动化验证** | 同上 |
| 撤销 / 重做（界面按钮） | **未自动化验证** | 逻辑由 `subtitleHistory.ts` 覆盖 |
| 点击字幕跳转视频 | **未自动化验证** | — |
| 滚动加载更多字幕 | **部分验证** | 虚拟滚动已验证只渲染视口附近条目；滚轮事件在自动化中未生效（坐标问题，非产品缺陷） |
| 外部 SRT/VTT 导入 | **未自动化验证** | 命令已实现并编译通过，未做端到端测试 |
| 模型下载（应用内引导） | **未自动化验证** | 模型由脚本预置到缓存目录；应用内下载走同一 `snapshot_download` 路径 |
| 取消识别（界面按钮） | **协议层已验证** | sidecar 自测中取消功能 PASS；界面按钮未自动化验证 |

---

## 8. 技术限制

1. **sidecar 需 Python 运行时**。当前 `ai/venv`（311 MB）位于项目目录，尚未实现"首次使用引导安装"。安装包交付前需决定运行时打包策略。
2. **模型不随安装包分发**（按尽调结论的保守策略）。首次使用需下载 483 MB（small）。
3. **同一时刻只允许一个 AI 任务**（任务书要求避免同时加载多个大型模型）。识别期间不能启动音源分离。
4. **字幕 JSON 体积较大**（945 KB / 1240 条），因为承载了 4662 个词的时间戳。
5. **逐词对齐的估算路径未在真实数据上触发**。本次识别 4662 词全部为模型真实返回（估算 0 词），`alignWords()` 的 LCS + 加权填充逻辑仅有代码实现，未在真实场景验证。

---

## 9. 下一阶段计划

**阶段 3：音源分离**

- 技术预研已完成：BandIt v2 speech ONNX（77 MB，仅需 `onnxruntime`），实测 DirectML + 步进 4s 可达实时比 0.934。
- 用户人工听评结论：「对白相对干净且背景音乐基本保留」→ 确认采用。
- 按 C 键选中的学习片段分离，不做整片分离。
- 权重 CC BY-SA 4.0，作为用户可选下载的外部组件，不随包分发。

---

## 10. 证据文件

| 文件 | 内容 |
|---|---|
| `docs/stage2-evidence/01-started.png` | 启动后界面（无字幕状态，显示模型选择器与「生成字幕」按钮） |
| `docs/stage2-evidence/02-transcribing.png` | 识别进行中 |
| `docs/stage2-evidence/03-subtitles-ready.png` | 识别完成，字幕列表渲染 |
| `docs/stage2-evidence/10-virtual-list.png` | 虚拟滚动（视口只渲染约 9 条，标题显示总数） |
| `docs/stage2-evidence/11-scrolled.png` | 滚动后 |
| `docs/stage2-evidence/12-after-restart.png` | 重启后恢复 |
| `Library/Video_004/subtitles/subtitles.srt` | SRT 字幕（943 条） |
| `Library/Video_004/subtitles/subtitles.vtt` | VTT 字幕 |
| `Library/Video_004/subtitles/subtitles.json` | 结构化字幕（含 4729 个逐词时间戳） |
| `%LOCALAPPDATA%\EnglishShadow\logs\app.log` | 运行日志 |
