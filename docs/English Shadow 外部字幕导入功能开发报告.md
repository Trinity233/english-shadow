# English Shadow 外部字幕导入功能开发报告

- **交付版本**：v1.0.5
- **完成日期**：2026-12-25
- **核心结论**：外部字幕导入已深度接入现有字幕系统与多轨道体系，完成真实格式解析、编码识别、原文件项目内复制持久化、多字幕轨道独立切换/编辑/时间偏移/双语同显、异常检测与安全修正，并与搜索、逐词高亮、撤销重做、学习片段跟随及视频导出（独立 SRT/VTT 与画面烧录）完全打通。桌面真实端到端测试 A–J 及扩展项 **25/25 通过**，打包自包含环境解析验证全部通过。

---

## 1. 新增功能说明

### 1.1 字幕导入入口与交互

- **三种主入口 + 重选入口**：
  1. 右侧字幕面板工具栏新增导入图标按钮（`#es-btn-import-subtitle`）与无字幕空态页「导入外部字幕文件」按钮（`#es-btn-import-subtitle-empty`，即使 AI Python 运行不可用也能导入外部字幕）。
  2. **直接拖入字幕文件到字幕面板**：窗口开启标准 HTML5 文件拖放（`dragDropEnabled: false`），拖入时面板显示全区域虚线高亮提示层（`#es-sub-drop-overlay`），松开后读取真实文件字节导入，无需依赖本地临时路径；多文件同时拖入时提示本次先导入第一个文件，其余可分次导入独立轨道。
  3. **右键字幕面板**：弹出上下文菜单（`#es-sub-context-menu`），含「导入字幕文件…」「重新选择当前轨道字幕…」「时间偏移与轨道设置」；在文本编辑框/输入框内右键仍保留原生编辑菜单。
  4. **重新选择当前轨道字幕文件**：右键菜单项或轨道设置面板按钮（`#es-btn-reselect-sub-track`），默认进入「替换当前轨道」预览并沿用同一轨道 ID。
- **导入预览与冲突三选项（绝不直接覆盖）**：
  - 预览弹窗（`#es-sub-import-modal`）清晰展示：文件名称、识别格式、解析条目数、文件编码、识别语言、解析组件版本，以及前 5 条文本预览与中英双语提示。
  - 若项目已有字幕（AI 或其他外部字幕），明确给出：
    1. **新增为独立字幕轨道**（默认）；
    2. **替换当前激活的字幕轨道**（必须再勾选确认复选框 `es-import-confirm-replace`，后端同时强制校验 `confirmReplace=true`，前后端双重防误替换；原轨道文件复制归档到 `revisions/` 并备份 legacy 镜像，**绝不物理删除**）；
    3. **取消**（关闭预览并清理预览临时缓存，不改动任何轨道、索引或文件）。
- **简洁成功/失败提示**：
  - 成功后在面板上方显示可关闭成功摘要条（`#es-sub-import-success`），同时展示 **字幕文件名称、格式、条目数量、语言**（如 `已导入：test_A_srt.srt · 格式 SRT · 4 条 · 语言 中英双语`），并附 toast 提示。
  - 失败时显示可关闭错误横幅（`#es-sub-import-error`）与 toast，说明具体失败原因（空文件、编码无法识别、格式内容无法识别、解析器语法错误、非字幕二进制等）及**可能解决办法**（另存为 UTF-8、确认文件未损坏非压缩包改名等），不写入任何残缺轨道。

### 1.2 多字幕轨道与双语支持

- 字幕轨道类型区分：下拉标签按元数据自动组合区分 **AI 识别**、**外部导入**、**已编辑（人工修改后）** 以及**语言标签（中文 / 英文 / 中英双语等）**，每条轨道具有独立 `trackId`、`source`、`name`、`format`、`language`、文件路径与 `offsetMs`。
- 下拉框（`#es-sub-track-select`）随时切换当前激活轨道：切换立即显示当前播放时间对应字幕，**不改变视频播放时间、不重置学习片段/跟读模式、不影响录音或音轨引擎**（专用 `applySubtitleMetaUpdate` 只更新元数据，不调用 `configureEngineTracks`）。
- **双语支持两种模式**：
  1. **单文件中英两行**：解析时保留 `\N` / 换行为 cue 内多行文本，字幕面板原生多行渲染。
  2. **分别导入英文与中文字幕为两条独立轨道**：在轨道设置中开启「双语同显」并选择辅轨（`secondarySubtitleTrackId` 持久化），主轨正常列表显示/编辑/搜索/逐词高亮，辅轨当前播放时刻字幕在同步显示条（`#es-sub-secondary-display`）中以 20px 同显；关闭开关即恢复分别显示。

### 1.3 时间校准与异常检测

- **整体时间偏移**：轨道设置面板（`#es-sub-track-settings`）支持毫秒数值输入（防抖自动保存、Enter 立即保存）与快捷按钮 `-500ms`、`-100ms`、`+100ms`、`+500ms`、`归零`；正数延后、负数提前（如 `+500ms` 延后 0.5s，`-500ms` 提前 0.5s），仅影响当前轨道显示同步、跳转目标与导出对齐，**绝不改写原始字幕文件或工作 JSON 的时间戳**（E2E 已验证前后文件哈希完全一致）。
- **字幕异常检测（6 类）**：起止时间异常（颠倒/非正时长）、时间戳超出视频总时长、条目顺序乱序、时间重叠、空字幕、相邻近重复字幕。
- **安全修正选项（绝不静默丢内容）**：
  - 默认仅开启不删除条目的修正：按开始时间稳定排序、交换起止颠倒时间、零时长最小延长 0.5s（提示需人工核对）。
  - 重叠截断（文字不变，仅把上一条终点截到下一条起点）作为可勾选安全项（默认关）。
  - **可能减少内容的剔除类选项（越界剔除、空字幕剔除、重复剔除）默认全部不勾选，明确红字提示需用户手动确认**；后端提交前再次校验：若修正后仍有无效时间或条目数为 0，直接报错拒绝导入，项目零改动。
  - 预览中勾选修正项实时调用后端计算「修正后预计保留 / 减少条数与剩余无效数」。

---

## 2. 支持的字幕格式

| 格式 | 支持级别 | 解析方式与要点 |
|---|---|---|
| **SRT**（SubRip） | 必须，已完整实现 | `pysubs2` 解析；支持有/无序号、`HH:MM:SS,mmm` 或 `.mmm`、多行文本、坐标尾缀、特殊符号。 |
| **VTT**（WebVTT） | 必须，已完整实现 | `pysubs2` 按 `vtt` 格式标识解析；识别 `WEBVTT` 头（内容优先于扩展名），忽略 NOTE/STYLE 块，提取干净正文与多行文本。 |
| **ASS**（Advanced SubStation Alpha） | 必须，已完整实现 | `pysubs2` 解析 `Dialogue` 事件（跳过 `Comment` 行）；正文采用 `plaintext` 去除 `{\pos}`、颜色等覆写标签以保证学习面板布局统一；多行 `\N` 转为真实换行；保留 `styleName` 与轨道 `styleMeta`（字体、字号、主色、粗斜体、对齐方式、`Script Info` 标题/分辨率等摘要）；完整样式保留在项目内原始文件副本中。 |
| **SSA**（SubStation Alpha） | 必须，已完整实现 | 兼容 `Marked=` 传统 SSA Dialogue 格式，按内容 `ScriptType: v4.00` 与扩展名 `.ssa` 区分识别，走 `pysubs2` `ssa` 格式解析。 |
| **LRC**（歌词时间轴） | 建议项，已实现 | 专用 LRC 解析规则（不与 SRT/VTT 混淆）：支持一行多个时间点标签、`[offset:ms]` 偏移标签，忽略 `[ti]/[ar]/[al]/[by]` 元数据标签；区间终点取「下一句时间点」与「本句+5s」较小值（重叠标签处保证最小 0.5s 间隔，末句默认 4s）。 |
| **TXT**（纯文本） | 建议项，已实现 | 明确仅对 `.txt` 扩展名或显式 TXT 模式启用（防止把损坏的 SRT 静默当成纯文本）：非空行按每行 3s 顺序生成时间区间，可导入后人工编辑时间。 |

### 2.1 格式与编码识别规则

- **不仅凭扩展名判断格式**：内容特征优先级为 `WEBVTT` 头 → `[Script Info]` + `Dialogue`/样式段 → 标准 `-->` 时间轴箭头 → LRC 时间标签行 → 已知字幕扩展名回退给对应解析器报错 → `.txt` 显式纯文本。E2E 实测「扩展名为 `.srt` 但内容为 WebVTT」正确识别为 VTT。
- **编码识别顺序**：BOM（UTF-8 BOM → `utf-8-bom`、UTF-16LE/BE BOM）→ 严格 UTF-8（纯英文也在此通过，避免误判 GBK）→ 严格 GBK → 严格 GB18030（兼容扩展汉字）→ CP1252 兜底；解码后若含大量 NUL 字符则判为非文本编码拒绝。中文 UTF-8、UTF-8 BOM、GBK 全部实测零乱码。
- 单文件大小安全上限 64 MB；不支持或损坏文件给出结构化错误码与中文原因。

---

## 3. 使用的开源解析库及许可证

| 项目 | 版本 | 许可证 | 作者/版权方 | 引入方式与体积 |
|---|---|---|---|---|
| **pysubs2** | **1.9.1** | **MIT**（Copyright (c) 2014-2026 Tomas Karabela） | Tomas Karabela | 纯 Python、零第三方依赖；wheel 仅 **48 KB**（解压源码约 180 KB），内置在 `ai/vendor/pysubs2/`（含原始 `LICENSE.txt` 于 `pysubs2-1.9.1.dist-info/licenses/`），打包脚本复制到安装包与便携包 `ai/vendor/`。 |

- **选型理由**：SRT/VTT/ASS/SSA 具备成熟的块结构、ASS Style/Events 语法与多格式细节，pysubs2 是被广泛验证的轻量开源库（相比引入 PyQt/巨型框架或庞大依赖树，几乎不增加安装包体积，安装包仅增约 0.2 MB 源码），MIT 许可证兼容随软件闭源/自由分发（保留版权与许可证声明即可，已写入 `THIRD_PARTY_NOTICES.md` 第 1.5 节）。
- LRC 与 TXT 因 pysubs2 格式表不含这两类，按任务书要求用明确的轻量专用规则实现（约 90 行），避免错误套用 SubRip 起止时间模型。
- **无新增 Rust crate 依赖**（保持离线可复现构建）；调用解析器时由宿主启动一次性隔离子进程 `python -I -B ai/subtitle_parse.py`（通过 stdin/stdout 传 JSON），**不占用 AI sidecar 推理队列、不与识别/分离任务互斥、不受模型下载或推理超时影响**。

---

## 4. 字幕数据结构调整

### 4.1 复用统一字幕结构

- 继续沿用 `SubtitleDoc`（`cues/language/engine/model/generatedAt/edited`）与 `SubtitleCue`（`id/startSec/endSec/text/words`）作为播放器、编辑、搜索、撤销与导出的唯一内存模型；外部字幕经解析转换后无需两套渲染组件。
- `SubtitleCue` 仅新增可选字段 `styleName?: string`（ASS/SSA 原始样式名标记；`skip_serializing_if = None`，不影响旧字幕文件与既有测试）。外部字幕无 ASR 词时间时 `words` 为 `None`，不把估算词时间持久化伪装成真实词时间。

### 4.2 新增轨道元数据与 `project.json` 字段

新增 `SubtitleTrack` 结构（`src-tauri/src/subtitle_tracks.rs`）：

| 字段 | 类型 | 含义 |
|---|---|---|
| `trackId` | string | 稳定唯一轨道 ID（`sub_<hex>`），重命名项目文件夹不变 |
| `source` | `'ai' \| 'imported'` | 真实来源（AI 识别或外部导入） |
| `name` | string | 轨道显示名（导入文件名/可修改） |
| `format` | `'asr' \| 'srt' \| 'vtt' \| 'ass' \| 'ssa' \| 'lrc' \| 'txt'` | 轨道格式 |
| `language` / `edited` | string? / bool | 语言标记与人工编辑状态（共同驱动「AI/导入/已编辑/语言」标签） |
| `originalRelPath` | string? | 原始导入文件字节副本的相对路径（`original_<n>.<ext>`，AI 轨为 null） |
| `parsedRelPath` | string | `parsed.json`（解析修正基线，相对项目路径） |
| `currentRelPath` / `srtRelPath` / `vttRelPath` | string | 当前工作字幕 JSON / SRT / VTT 相对路径 |
| `offsetMs` | integer | 该轨道整体时间偏移（±1,000..±3,600,000 ms 范围内 ±1 小时上限），默认 0 |
| `cueCount` / `wordTimestamps` | u32 / bool | 条目统计与词时间标记 |
| `encoding` / `styleMeta` | string? / JSON? | 原文件编码与 ASS 样式摘要元数据 |
| `importedAt` / `updatedAt` | string | ISO 时间戳 |

`ProjectData` 新增三个字段（均为可选/默认空，向后兼容旧项目）：
- `subtitleTracks?: SubtitleTrack[]`
- `activeSubtitleTrackId?: string | null`（当前激活轨道 ID，项目内独立持久化）
- `secondarySubtitleTrackId?: string | null`（双语同显辅轨 ID，空 = 关闭双语同显）

同时 `schemas/project.schema.json` 已同步增加上述属性与 `$defs.subtitleTrack` 严格定义（E2E 用 `ajv/dist/2020` 对真实多轨道 `project.json` 校验 `{"checked":2,"bad":[]}` 通过）。

---

## 5. 修改的代码文件

### 后端与 Python（新增与修改）

| 文件 | 变更 |
|---|---|
| `ai/subtitle_parse.py`（新增） | 编码解码与格式内容识别、`pysubs2` 调用、ASS 样式元数据提取与正文清洗、LRC/TXT 解析、语言/双语识别、隔离 CLI 入口与错误码。 |
| `ai/vendor/pysubs2/` 与 `ai/vendor/pysubs2-1.9.1.dist-info/`（新增） | 内置开源库 pysubs2 1.9.1 源码与 MIT 许可证文件（无 `bin` 启动器冗余）。 |
| `ai/test_subtitle_parse.py`（新增） | Python 单元测试 8 项（SRT/VTT/ASS/SSA、编码、LRC/TXT、损坏报错、双语检测）。 |
| `src-tauri/src/subtitle_tracks.rs`（新增） | 轨道模型、磁盘目录与文件读写、legacy 迁移对账、激活轨道兼容镜像同步、预览缓存与指纹校验、异常检测与修正、导入/替换归档事务、切换/偏移/语言/双语命令、轨道级保存隔离、导出用激活轨道+偏移加载、AI 识别结果轨道注册，以及 8 项 Rust 单元测试。 |
| `src-tauri/src/subtitle.rs` | `SubtitleCue` 增加可选 `style_name` 字段；保留 `parse_vtt` 兼容测试/回退。 |
| `src-tauri/src/model.rs` | `ProjectData` 增加 `subtitle_tracks`、`active_subtitle_track_id`、`secondary_subtitle_track_id`。 |
| `src-tauri/src/main.rs` | 声明模块并注册 11 个新命令；`load_project` 执行轨道迁移对账并落盘；`load_subtitles` 返回激活轨；`save_subtitles` 增加可选 `trackId`（防跨轨串写）；旧 `import_subtitle_file` 改为非破坏新增轨道；`start_transcribe` 提交成功后注册 AI 轨道；`heal_subtitles_ref` 不干扰轨道表。 |
| `src-tauri/src/export7.rs` | `hasSubtitles` 判断、片段字幕截取与全片/片段烧录统一改读 `load_active_export_doc`（当前激活轨道 + `offsetMs`），不改磁盘原字幕。 |
| `src-tauri/tauri.conf.json` / `Cargo.toml` / `Cargo.lock` | 版本升至 `1.0.5`；窗口配置 `dragDropEnabled: false` 支持标准 HTML5 文件拖入。 |
| `schemas/project.schema.json` | 增加轨道字段与 `$defs.subtitleTrack`。 |
| `scripts/build_portable_package.py` | 打包时把 `ai/vendor`（排除 `__pycache__`/`*.pyc`/`bin`）复制进安装包与便携包 `ai/vendor`。 |
| `scripts/e2e_subtitle_import_v105.py`（新增） | A–J 与扩展场景的真实桌面 E2E 测试驱动。 |
| `scripts/verify_packaged_subtitle_parse.py`（新增） | 干净环境下打包版/安装版自包含 Python 与 `vendor` 解析实测脚本。 |
| `THIRD_PARTY_NOTICES.md` | 第 1.5 节增加 pysubs2 MIT 许可证声明与全文位置。 |

### 前端（新增与修改）

| 文件 | 变更 |
|---|---|
| `src/types.ts` | `SubtitleTrackInfo`、预览/异常/修正/提交类型定义与 `ProjectData` 可选轨道字段。 |
| `src/api.ts` | `saveSubtitles` 支持可选 `trackId`；新增 11 个字幕轨道/导入相关 `invoke` 封装。 |
| `src/store.ts` | 新增 `applySubtitleMetaUpdate(project)`（只更新 store `project`，不影响播放时钟、视频元素或音频引擎）。 |
| `src/modules/subtitleModel.ts` | `SubtitleCue.styleName?`；`buildEstimatedWordsForCue`（明确 `estimated: true` 的句内估算词时间，不持久化）。 |
| `src/components/SubtitlePanel.tsx` | 导入按钮/空态按钮、HTML5 拖放导入与悬浮提示、右键菜单（导入/重选/校准设置）、冲突三选项与确认替换二次勾选、6 类异常与修正选项预览、轨道切换下拉、偏移数值/快捷调整、语言标记、双语同显辅轨选择与显示条、按轨道 ID 的保存隔离与切换前刷新写回原轨道、`syncTime = currentTime - offsetSec` 时间偏移同步、导入轨道的句内估算词级高亮（复用原 `.es-sub-word` / `.is-current-word` 样式）、可关闭成功与失败横幅。 |
| `src/styles/app.css` | 上述轨道栏、偏移设置、导入横幅、拖拽遮罩、双语辅轨条与导入预览弹窗样式（不修改 `.es-sub-text` 20px 字号规则）。 |
| `src/modules/__tests__/subtitleExternal.test.ts`（新增） | 估算词时间约束与偏移激活同步 Vitest 单元测试。 |

---

## 6. 本地文件存储方式

严格遵循当前项目 `subtitles/` 目录体系扩展（不强行引入与现有结构冲突的新顶层目录），全部引用均为**项目相对路径**：

```text
<Library>/<Video_xxx>/
  source/original_video.<ext>          # 原项目复制视频（不受字幕导入影响）
  subtitles/
    tracks/
      <trackId>/
        original_<n>.<ext>             # 1) 外部导入原始文件字节原样复制（同名递增，绝不覆盖/删除）
        parsed.json                    # 2) 解析并经确认修正后的基线 SubtitleDoc（编辑永不改它）
        current.json                   # 3) 当前工作 SubtitleDoc（用户编辑只写此文件并标记 edited=true）
        current.srt                    #    当前工作字幕序列化 SRT（供工具读取）
        current.vtt                    #    当前工作字幕序列化 VTT
        revisions/rev_<UTC时间戳>/      # 替换或 AI 重新生成前，旧版本全部文件的归档副本（复制非删除）
    backups/backup_<UTC时间戳>/        # 原有字幕备份机制保留（替换/重新识别前亦备份）
    subtitles.srt / .vtt / .json       # 当前激活轨道的兼容镜像（供既有工具/脚本读取，随切换与保存同步更新）
  project.json                         # 自动保存 subtitleTracks / activeSubtitleTrackId / secondarySubtitleTrackId
```

- **非覆盖保证**：用户修改某条字幕后只写对应轨道 `current.*`，`parsed.json` 与 `original_*` 字节不变（E2E 验证 `parsed.json` 原文保留、SHA-256 一致）；`trackId` 各轨道独立，`project.subtitles` 摘要指向当前激活轨（与 `ProjectSummary.hasSubtitles` 保持一致）。
- **跨项目与重命名**：所有路径相对于 `project.json` 所在目录解析，切换项目只读各自项目文件；项目文件夹重命名后相对路径照常有效（E2E 关闭软件后外部重命名文件夹再启动实测通过）。
- 预览临时缓存存放在应用 `cache_dir/subtitle_import_preview/`（与项目数据分离，成功导入后立即删除，取消删除对应项，残留超过 24 小时自动清理）；导入提交时核对缓存字节大小与指纹，防止预览后源文件被外部改动造成内容错位。

---

## 7. 与原有字幕系统的兼容情况

- **legacy 项目自动迁移**：老项目已有 `subtitles/subtitles.*` 与 `project.subtitles` 但无 `subtitleTracks` 时，`ensure_reconciled` 自动非破坏复制迁移为一条 `source='ai'`（或旧 imported）轨道，原文件与旧路径保留不删，原有字幕**绝不丢失**。
- **AI 重新识别不丢外部字幕**：原有「重新识别需二次确认、备份、失败/取消恢复原字幕」流程完全保留；`start_transcribe` 成功提交后通过 `finalize_ai_transcribe_track` 将结果注册/更新为 AI 轨道并设为激活，**外部导入轨道全部原样保留可切换**（Rust 单元测试与前端多轨测试均覆盖）。`clear_subtitles` 只清理激活镜像文件，轨道目录下各轨道工作文件不受影响。
- **现有 8 项字幕界面能力全部沿用且实测保留**：
  1. 右侧独立字幕区域；2. 当前字幕平滑滚动与舒适区自动跟随/手动滚轮暂停跟随；3. 搜索字幕（`es-sub-search-input` 全量过滤与高亮 `<mark>`）；4. 字幕人工编辑（文本/起止时间编辑）；5. Ctrl+S / 保存按钮及 700ms 自动保存；6. 撤销与重做（`SubtitleHistory` 与按钮/Ctrl+Z/Y 均可用，E2E 实测编辑→撤销恢复原文→重做恢复修改→保存）；7. 当前播放字幕高亮；8. 逐词加粗与当前单词高亮。
- **切换轨道保存安全**：切换轨道或关闭项目前先 flush 未落盘编辑，并把防抖保存与立即保存都绑定**轨道 ID**，即使异步写回发生在切换之后也只会写回原来的轨道，绝不串写到新激活轨道。
- **视觉规范严格统一**：外部导入字幕沿用完全相同的面板组件、CSS 与 20px 字号（`.es-sub-text` 计算样式 `fontSize === '20px'`、`fontWeight === '400'`）、统一时间字号、不加粗整句（在有英文词文本时按句内估算词高亮当前单词，类名仍为 `.es-sub-word.is-current-word` 与同一字重补偿；纯中文/无拉丁词文本回退原有句级高亮），估算词高亮在 tooltip 和 footer 明确标注估算属性，不伪装成 ASR 真实词时间。
- **播放与进度条同步**：统一使用 `syncTime = currentTime - offsetSec` 计算 `findActiveCueIndex` 与 `findActiveWordIndex`；播放、暂停、拖动进度条、切换轨道后立即响应（E2E 实测暂停在固定时刻切轨 `<video>.currentTime` 前后误差为 0，激活句立即切换）。

---

## 8. 与学习片段导出功能的兼容情况

- **学习片段内字幕（规范八.1）**：进入片段跟读（点击片段卡播放按钮）后视频在片段区间内播放，`SubtitlePanel` 依据播放时钟正常高亮与滚动，字幕不丢失；退出片段跟读后恢复全视频显示，同一时间点字幕仍准确对应（E2E 实测在片段 `[9,13]s` 内高亮 `EXACT_SPEC_BOUNDARY` 正常，退出后仍正常）。
- **学习片段字幕导出（Ctrl+M 片段模式）**：
  - `export7.rs` 加载 `load_active_export_doc`（即**当前激活字幕轨道**内容叠加 `offsetMs` 偏移），再经既有 `build_clipped_subtitle_doc` 计算与片段区间的交集（跨越边界的字幕自动裁剪到片段起止）、`start - clipStart` 归零，不修改任何原字幕文件。
  - 支持独立导出 `.srt` 与 `.vtt`（与 `.mp4` 同名前缀并自动防覆盖）及烧录进画面（FFmpeg `subtitles` 滤镜 + `trim` 重编码精确起点）。
  - **实测结果**（片段 `[9.0, 13.0]s`）：
    - 片段外 `OUTSIDE_BEFORE_CLIP` / `OUTSIDE_AFTER_CLIP` 被排除；
    - 跨界句 `[8.2, 9.8]` 变为 `00:00:00,000 --> 00:00:00,800`；
    - 中间句 `[10.3, 12.0]` 变为 `00:00:01,300 --> 00:00:03,000`（与任务书示例 `23.500 - 22.200 = 1.300` 的精确毫秒运算完全一致）；
    - 跨界尾句 `[12.5, 14.2]` 截为 `00:00:03,500 --> 00:00:04,000`；
    - 烧录对比验证：在本地时间 2.0s 抽取「烧录视频」与「未烧录视频」帧做灰度差，MSE 达 **185.81**，且画面中可见 `EXACT_SPEC_BOUNDARY` 白色字幕文字。
- **完整视频导出（规范八.3）**：完整视频导出「烧录字幕到画面」选项读取当前激活轨道并应用其偏移后生成临时烧录 SRT；E2E 实测全片烧录导出 `status=done`、ffprobe 时长 `20.0s` 与源视频一致。若所选片段范围内没有可烧录字幕，导出给出明确提示不静默烧空。

---

## 9. 自动化测试结果

### 9.1 单元测试与静态检查

| 项目 | 结果 | 说明 |
|---|---|---|
| TypeScript `tsc --noEmit` | **0 错误** | `unit-checks.log` 记录 `UNIT_CHAIN=0` |
| 前端 Vitest | **84 / 84 通过** | 原 81 项 + 新增外部字幕估算词/偏移测试 3 项 |
| Rust 单元测试 | **59 / 59 通过** | 原 54 项 + 新增轨道隔离/异常六类/偏移不改原文件/AI 注册保留外部轨/预览 ID 校验等 5 项 |
| Python 字幕解析单元测试（`ai/test_subtitle_parse.py`） | **8 / 8 通过** | SRT/VTT/ASS/SSA/UTF-8 BOM/GBK/LRC/TXT/损坏文件/双语识别 |
| JSON Schema 2020-12 校验 | **全部通过**（`checked:2, bad:[]`） | 多轨道真实 `project.json` 通过 `project.schema.json` 严格校验 |

### 9.2 测试 A–J 桌面真实 E2E 结果

驱动脚本：`scripts/e2e_subtitle_import_v105.py`（隔离 `LOCALAPPDATA` 与独立 WebView2 UDF，release 二进制内嵌前端，真实原生文件对话框 Win32 交互、真实 HTML5 File 字节拖入、真实 Tauri 命令与 FFmpeg 导出、退出重开进程）。
最终结果：**`SUBTITLE_IMPORT_E2E_SUMMARY 25/25 allPassed=True`**（机器可读证据 `docs/subtitle-import-evidence/subtitle-import-e2e-results.json`，完整日志 `e2e-final-run.log`）。

| 验收测试 | 覆盖断言与实测结论 | 结果 |
|---|---|---|
| **测试 A：SRT 导入** | 中英文两行、多行、特殊字符（`&`、引号、`—`、`©`）导入内容与时间戳正确；原始字节复制进项目（SHA-256 与源文件一致）；成功提示含文件名/格式/条数/语言；20px 字号；AI 轨保留。另有冲突三选项预览、原生对话框与「取消」零改动验证通过。 | PASS |
| **测试 B：VTT 导入** | 通过拖入文件导入标准 VTT（扩展名故意写为 `.srt`），按内容识别为 `vtt`，时间戳与多行文本正确、标签清理，成功注册轨道。 | PASS |
| **测试 C：ASS/SSA 导入** | ASS 字体/字号/颜色/样式元数据完整提取到 `styleMeta`，正文不含 `{\pos}`/`{\c}` 覆写标签，`\N` 多行保留，Comment 行跳过；面板计算字号仍为 `20px`、字重 `400`、面板宽度不变。SSA（`Marked=` 格式）解析 2 条正确且可切换显示。 | PASS |
| **测试 D：编码测试** | UTF-8（Test A）、UTF-8 BOM（`encoding=utf-8-bom`）与 GBK（`encoding=gbk`，走拖入字节接口）中文全部精确无乱码无 `�`；损坏文件后端返回明确错误且 UI 显示原因与解决办法横幅，不新增轨道。附赠 LRC（推导区间）与 TXT 导入均通过。 | PASS |
| **测试 E：多字幕轨道** | AI 字幕轨道 + 多条外部字幕轨道共存；自由切换轨道播放时间 `1.200s -> 1.200s` 不变，激活字幕立即更新为新轨道对应字幕；片段数据不受影响。 | PASS |
| **测试 F：时间校准** | `+500ms`（延后）后原 4.6s 处不再亮、5.2s 处亮起；数值输入 `-500ms`（提前）后 4.2s 亮起、3.7s 不亮；`current.json` 原始 `startSec` 仍为 4.5 且文件 SHA-256 不变，原始 `.srt` 不变；整体偏移立即落盘。 | PASS |
| **测试 G：字幕编辑** | 修改外部字幕单词保存后，`current.json` 更新且 `edited=true`，`parsed.json` 基线与 `original_1.srt` 不变、AI 轨不受污染；撤销恢复原文、重做恢复修改均通过。 | PASS |
| **测试 H：学习片段导出** | 当前激活外部字幕截取归零：精确生成 `00:00:01,300 --> 00:00:03,000` 等时间戳，跨界句裁剪到片段首尾，片外句排除；独立 `.srt` 与 `.vtt` 落盘；烧录像素差 MSE=185.81 证明烧进画面；全片烧录导出 20.0s 正常完成；原字幕文件哈希不变。片段模式字幕跟随与退出恢复也通过。 | PASS |
| **测试 I：项目持久化** | 退出软件重开进程后自动恢复 P 项目、原激活字幕轨道 ID、编辑后的 `PERSISTED_WORD` 与 `+250ms` 偏移；项目文件夹在外部重命名后字幕相对路径照常有效；后端强制拒绝未确认的替换；UI 重选替换先二次确认拦截，确认后同一 `trackId` 更新且旧文件在 `revisions/` 归档、`original_*` 均保留、轨道总数不变；英/中两轨双语同显与关闭分别显示均通过。 | PASS |
| **测试 J：项目隔离** | 切换到项目 Q 只显示 Q 的字幕（`PROJECT_Q_UNIQUE_TEXT`），不串显 P 的任何轨道文本，轨道 ID 无交叉；切回 P 恢复 P 的激活轨道与内容。 | PASS |

### 9.3 打包与安装验证（如实报告环境依赖项）

- **打包自包含字幕解析实测（新增专项）**：在清除 `PYTHONPATH/PYTHONHOME/VIRTUAL_ENV/ES_AI_DIR` 等环境变量并隔离 `LOCALAPPDATA` 的干净环境中，对以下三处分别运行 `verify_packaged_subtitle_parse.py`，结果 **`ok: true` 全部通过**（均使用安装目录内自带 `ai/runtime-python/python.exe`，`pythonInsideInstallDir: true`）：
  1. 便携 staging 自包含构建（`portable-subtitle-parse-verify.json`）；
  2. NSIS 安装包静默安装到临时目录后的安装版（`installed-temp-subtitle-parse-verify.json`）；
  3. 本机正式安装目录升级后的安装版（`local-installed-1.0.5-parse-verify.json`）。
  三者均实测 GBK SRT 中文精确解析（`pysubs2-1.9.1`）、ASS 覆写标签清理、提交导入与 `load_subtitles` 回读一致。便携 zip 内已核查包含 `ai/subtitle_parse.py`、`ai/vendor/pysubs2/__init__.py` 与 MIT `LICENSE.txt`。
- **覆盖升级专项 `verify_installer_upgrade.py`**：**10 / 10 全部通过**（首次安装、覆盖升级、旧版残留清理与根目录用户文件保留、用户数据不覆盖、旧进程/sidecar 占用下精确关闭并覆盖成功、卸载干净与日志完整）。
- **安装全流程脚本 `verify_installer.py`**：**13 / 14 通过**，安装目录/文件/快捷方式/注册表、内嵌页面 `tauri.localhost`、安装内 Python 与 FFprobe、sidecar 运行、卸载目录与快捷方式及注册表清理、用户数据保留（`userDataPreserved: true`）全部通过。**唯一未通过的 1 项为 `largeV3Ready`（要求测试时机器 `%LOCALAPPDATA%\EnglishShadow\models` 已存有 large-v3 权重）**：测试时本机 `models` 目录仅存有外部活动产生的 `faster-whisper-small` 部分下载文件（无 `model.bin`），`large-v3` 已不在磁盘。日志证据显示 20:54–21:33 之间另一安装于 `D:\Program Files\EnglishShadow` 的应用实例执行了 `small` 模型下载并在 21:33 被取消；已核查软件代码没有任何删除模型权重的路径（`clean_temp_caches` 仅清理分离 `.tmp` 暂存目录、`audio/peaks` 与麦克风测试缓存；安装器本身也不分发或删除模型权重）。本测试属外部模型缓存前置条件变化，非安装包或字幕功能缺陷。
- **本机正式安装升级**：已使用 v1.0.5 安装包将本机 `<USERPROFILE>\AppData\Local\Programs\EnglishShadow` 升级至 **1.0.5**（注册表 `DisplayVersion=1.0.5`，已安装 exe 与发布构建 SHA-256 一致，升级安装前后真实 `settings.json` 与 `library.json` 哈希逐字节不变）。

---

## 10. 实际测试截图

以下截图均来自本次桌面 E2E 真实运行（位于 `docs/subtitle-import-evidence/`，此处相对路径可直接预览）：

1. **导入冲突弹窗与异常/安全修正选项**（含文件名、格式、条目数、编码、语言、`pysubs2-1.9.1` 解析器标识，以及新增独立轨/替换当前轨/取消三选项）：
   ![导入冲突弹窗与修正选项](subtitle-import-evidence/sub-01-import-conflict-dialog.png)

2. **测试 A：SRT 导入成功与成功摘要条**（中英多行、特殊字符、20px 面板显示、上方格式/条数/语言摘要）：
   ![测试 A SRT 导入](subtitle-import-evidence/sub-02-A-srt-imported.png)

3. **测试 C：ASS 导入与学习界面统一规范**（原 ASS 字体/颜色/覆写标签不破坏布局，20px 统一正文与多行保留）：
   ![测试 C ASS 统一界面](subtitle-import-evidence/sub-03-C-ass-unified-panel.png)

4. **测试 D：GBK/UTF-8 BOM 编码验证与损坏文件错误原因+解决办法横幅**：
   ![测试 D 编码与错误提示](subtitle-import-evidence/sub-04-D-gbk-and-error-banner.png)

5. **测试 F：整体时间校准 `-500ms` 设置与实时生效**：
   ![测试 F 时间偏移](subtitle-import-evidence/sub-05-F-time-calibration-minus500.png)

6. **测试 H：片段导出字幕烧录帧对比**（左：未烧录片段画面；右：烧录当前外部字幕轨道后同帧出现 `EXACT_SPEC_BOUNDARY`，MSE=185.81）：
   ![测试 H 烧录对比](subtitle-import-evidence/sub-06-H-burn-vs-plain-frame.png)

7. **测试 I：退出重开软件后恢复所选字幕轨道、编辑内容与 `+250ms` 偏移**：
   ![测试 I 重启恢复](subtitle-import-evidence/sub-07-I-after-restart-restored.png)

8. **重选/替换字幕轨道后原版本归档与原始文件非破坏保留**：
   ![替换归档保留](subtitle-import-evidence/sub-08-replace-archived-non-destructive.png)

9. **英/中两条独立字幕轨道「双语同显」（辅轨中文同步条 + 主轨英文列表）**：
   ![双语同显](subtitle-import-evidence/sub-09-bilingual-simultaneous-display.png)

10. **测试 J：切换到项目 Q 后字幕与轨道隔离**：
    ![测试 J 项目隔离](subtitle-import-evidence/sub-10-J-project-Q-isolated.png)

---

## 11. 已知限制及后续改进建议

1. **外部字幕的逐词高亮为句内估算（明确标记 `estimated`）**：外部 SRT/VTT/ASS/LRC 本身不含 ASR 级逐词时间戳，对含英文词的句子按字符长度比例在句内分配估算词时间用于当前词加粗高亮（不写入磁盘、不冒充真实词时间）；纯中文/无拉丁词文本回退原有句级高亮。**后续建议**：接入本地强制对齐（Forced Alignment）模块（如基于已有人声/模型做词对齐），为外部字幕生成真实逐词时间轴。
2. **ASS/SSA 视觉样式不套用进学习面板**：位置、旋转、行内颜色动画等覆写标签按统一学习界面要求过滤，必要样式元数据（字体、字号、颜色、粗体、对齐）与 `styleName` 已保存、完整样式留在项目内原始 `.ass/.ssa` 文件中；导出烧录使用统一字体的 SRT 烧录而非原 ASS 特效烧录。**后续建议**：如用户需要保留 ASS 特效烧录，可在导出选项中增加「按原 ASS 样式烧录」高级开关（直接引用原始 `.ass` 并配时间偏移 `setpts`/字幕偏移参数）。
3. **双语同显的版式**：为避免两条分句粒度不同的字幕破坏虚拟列表行高与原地编辑体验，目前采用「主轨完整列表 + 辅轨当前时刻同步条」。**后续建议**：增加可选的左右对照/双行融合模式（按时间重叠自动配对 cue 并缓存行高映射）。
4. **时间校准维度**：当前提供 `±100ms / ±500ms` 快捷步进与任意毫秒输入（±1 小时范围），不支持字幕整体速率缩放（如 23.976fps 与 25fps 导致的累计漂移）或自动检测对齐偏移。**后续建议**：增加「比例缩放（rate）+ 平移」两点校准（首句对齐点 + 末句对齐点自动计算线性映射）及按人声波形互相关自动推荐偏移。
5. **语言自动识别为轻量启发式**：基于汉字与拉丁字母比例识别 `zh` / `en` / `zh-en`，法、德、日、韩等小语种默认标记为未识别或由用户手动选择/填写语言标签，不影响解析、切换与导出。
6. **替换版本回滚入口**：替换前的旧轨道内容完整归档在 `subtitles/tracks/<trackId>/revisions/` 且原始文件不删除，但目前需通过文件管理器查看归档文件（或在面板手动重新导入该归档文件恢复）。**后续建议**：在轨道管理面板增加「历史版本记录」下拉与一键回滚按钮（从 `revisions/` 直接恢复并同样归档当前版本）。

---

## 附：交付物信息

- **正式安装包**：`dist-release/EnglishShadow-Setup-1.0.5-win64.exe`
  - 大小：`127,651,519` 字节（121.74 MB）
  - SHA-256：`be9e71dd009715a7fff7328e19fa5e4e94ba4d1c9ec1f13f93969a2c31e6e39e`
- **自包含便携包**：`dist-portable/EnglishShadow-portable-win64.zip`
  - 大小：`182,288,811` 字节（173.84 MB）
  - SHA-256：`5ae2a5efb71c1bd181b22d483aab7215309651d3fe4a429c7739a07f170bc252`
- 本机安装目录 `<USERPROFILE>\AppData\Local\Programs\EnglishShadow` 已升级至 **1.0.5**。
