# English Shadow 阶段7专项修复报告（三）——左侧文件列表删除与同步、历史项目遗留音轨波形清理

- 交付版本：**v1.0.4**
- 构建时间：2026-12-25
- 测试与证据目录：`english-shadow/docs/stage7-fix3-evidence/`
- 非破坏原则：项目删除统一送入 **Windows 系统回收站**（可还原），原始外部视频、磁盘分离 stem WAV、个人录音文件均不物理删除；元数据清理均先改候选副本、原子落盘，清理前对真实项目文件做了完整备份。

---

## 1. 任务范围与结论摘要

| 任务 | 核心要求 | 实现与实测结论 |
| --- | --- | --- |
| 1. 左侧工作区文件列表删除与同步 | 右键显示上下文菜单可删除所选文件；删除成功立即移出列表并同步选中项与相关状态；在系统文件管理器中直接删除文件时列表自动同步，不残留条目或选中状态 | **已完成**。上下文菜单新增「删除」+ 确认弹窗（支持取消）；后端严格校验后将项目文件夹移入 Windows 回收站并原子更新 `library.json` 与失效 `lastProjectId`；前端立即更新列表、就近迁移选中/自动切换相邻项目。后台每 1.5s 自动对账 + 窗口聚焦/可见时立即对账，外部删除、还原/拷入、`project.json` 删除、源视频删除均自动同步。桌面 E2E **17/17 通过**，上一轮片段删除波形回归 **8/8 通过**。 |
| 2. 历史视频项目遗留音轨波形清理 | 排查历史项目删除片段后仍残留音轨波形的原因并修复清理逻辑，确保波形与关联状态同步清理、不再显示或保留 | **已完成**。`load_project` 新增孤儿分离引用自愈（含真实 `Video_005` 同构复刻与手动区间防误删）；删除片段事务内同步清理存量孤儿；切换历史版本前强制清理孤儿版本；时间轴严格按有效分离与 `relPath` 渲染波形；`sepChanged` 立即清空旧 stem URL。本机真实 `Video_005` 已实测自动清理成功且磁盘 stem 原文件保留。 |

---

## 2. 问题一：左侧文件列表删除与自动同步

### 2.1 根因排查（代码与真实数据证据）

1. **列表数据源只读静态 `library.json`，不与磁盘目录对账**
   - `main.rs` 原 `list_projects` / `app_init` 仅执行 `store::read_library(&paths)`，不会剔除已在外部删除的条目，也不发现磁盘上拷入/还原的项目文件夹。
   - 真实用户资料库 `<USERPROFILE>\AppData\Local\EnglishShadow\Library` 实测证据：
     - `library.json` 中登记的 `prj_18f475e7337ef8a4`（`Video_006`）磁盘 `dir_exists=False, pj_exists=False`，左侧列表仍显示该不存在条目。
     - 磁盘目录 `Video_003` 存在子目录和 `source`，但 `project.json` 已被外部删除，形成不可用的残留空壳目录。
2. **无项目删除后端命令与左栏删除入口**：`FileTree.tsx` 右键菜单此前仅有「重命名 / 打开所在文件夹」，后端无项目级删除命令。
3. **外部删除当前打开项目时前端状态不收敛**：打开中的 `project`、`videoUrl`、`selectedTrackId`、`selectedClipId`、多轨引擎 stem URL、撤销栈、`settings.lastProjectId` 无统一清理机制，导致「残留选中状态」。

### 2.2 修复实现

- **统一磁盘对账 `store::reconcile_library_fs`**（`src-tauri/src/store.rs`）：
  - 校验每个 `LibraryEntry` 的 `relPath` 必须是资料库直接一级子目录名（拒绝多级路径、`..`、反斜杠、隐藏目录、`.tmp`），且规范化路径父目录必须等于资料库根目录（防 junction 逃逸）。
  - 目录不存在或 `project.json` 不存在 → 从 `library.json` 剔除；顺带剔除重复 `projectId`。
  - 反向收养资料库根目录下含合法 `project.json` 但未登记的文件夹（如从回收站还原、资源管理器拷入）。
  - 若 `settings.json` 的 `lastProjectId` 指向已移除条目则同步清空。
  - **安全保护**：`library.json` 存在但解析失败时不覆盖；资料库根目录整体不可用（如移动硬盘未挂载）时不改写索引、不自动重建目录；仅在内容真实变化时原子写入。
- **新 Tauri 命令**（`src-tauri/src/main.rs`）：
  - `sync_projects`：执行对账并返回 `{ projects, removedProjectIds }`，供前端定时/聚焦同步。
  - `delete_project`：强制 `confirm=true`；路径与目录边界严格校验；若该项目有非终态后台任务（识别/分离/导出）则拒绝删除；将项目文件夹通过 `SHFileOperationW`（`FOF_ALLOWUNDO`）**移入 Windows 回收站**并重试 3 次确认原路径消失；失败时不修改列表与索引；成功后原子更新 `library.json`/`lastProjectId`。若条目已被外部删除则幂等返回成功并清理列表。
  - `app_init` / `list_projects` 同样走对账逻辑；`summary_of` 在源视频文件被外部删除但 `project.json` 仍在时将条目如实标记为 `broken: true`（显示警告，仍可右键删除残留目录）。
  - **关键坑与修复（首轮 E2E 失败证据）**：`std::fs::canonicalize` 在 Windows 返回 `\\?\C:\...` verbatim 路径，`SHFileOperationW` 不支持该前缀，导致首轮 E2E 右键确认删除未移除目录（15/17）。已在 `recycle.rs` 增加 `to_shell_clean_path` 统一剥离 `\\?\` / `\\?\UNC\` 前缀（含单元测试），复测 `17/17` 通过。
- **前端状态与交互**（`FileTree.tsx` / `store.ts` / `App.tsx`）：
  - 右键点击文件项立即选中该项（`selectedProjectId`、`data-selected`），弹出含「重命名 / 打开所在文件夹 / 删除」的上下文菜单；菜单支持 `Esc`、点击外部、右键别处关闭，自动防出屏。
  - 点击「删除」弹出确认对话框（说明移入系统回收站可还原、不删外部原始视频、当前打开项删除后的切换行为），支持「取消」与「确认删除」；聚焦列表项按 `Delete` 键也可唤起确认。
  - `deleteProject`：若删除当前打开项，先 `audioEngine.pauseManual()` + `resetToFull()` 并清空 `videoUrl` 等待 350ms 释放 MP4 句柄，再调用后端；成功后立即移除列表项，就近选择剩余非损坏相邻项（先向后、再向前）作为新选中项；若删的是当前打开项则清空 `project/videoUrl/selectedTrackId/selectedClipId/audioSources/recordingUrls`、清空撤销栈与 UI 防抖保存定时器并自动打开相邻项目（无剩余则清空打开态）；失败时恢复原视频路径并提示错误。
  - 自动同步：`App.tsx` 每 **1.5s** 调用 `syncProjectsFromDisk`（并监听 `focus` / `visibilitychange` 立即触发）。使用 `projectOpInFlight` 计数器与 `syncInFlight` 标志防止与 `openProject`/`renameProject`/`importVideo`/`deleteProject`/资料库切换并发竞态；外部删除当前打开项时自动卸载、清理选中并就近切换/清空；外部重命名当前项目文件夹时自动重解析视频路径；源视频缺失标记 `broken` 后不自动打开损坏项。

---

## 3. 问题二：历史项目遗留音轨波形清理

### 3.1 根因排查（真实 `Video_005` 数据 + 代码路径证据）

对本机真实资料库只读扫描发现：

- **真实案例 `Video_005`**（`prj_18f471331471d354`）：
  - `clips` 已为 `[]`，`deletedClips` 有 8 条墓碑（含 `[883.49, 885.39]`，`deletedAt=09:55:05Z`）；
  - `project.separation` 仍为 `status=done, clipId=None, range=883.49~885.39`（`completedAt=09:53:24Z`，早于墓碑删除时间）——精确命中已删除片段区间；
  - `separation.history` 3 条条目区间分别精确匹配另外 3 条墓碑（`887.89~896.01`、`873.11~877.83`、`879.86~881.4`）；
  - `tracks` 中 `trk_bg` 保留 `rel_path=.../background.wav` 且 `ui.selectedTrackId='trk_bg'`，`trk_voice` 虽软删但保留 `rel_path`。
  - 结果：`hasPlayableSeparation` 返回 `true`，背景声轨继续在已删片段区间绘制完整分离波形；`history` 中的孤儿版本还能在分离面板被切换回来。
- **为什么 v1.0.3 的删除时清理覆盖不到它**：旧版分离历史 `clipId` 为 `None`，且片段是在旧版删除的——当时的删除代码未清理 `separation`，v1.0.3 只在「当次删除片段」时按被删片段 `clipId`/区间做局部清理，**打开项目时** `load_project` 仅调用 `reconcile_clip_domain_in`（明确不动 `separation` 与 `background/originalVoice` 轨），所以历史存量残留永远不会收敛。
- **渲染与查询侧缺口**：
  - `Timeline.tsx` 只要 `project.tracks` 中存在 `background` / `originalVoice` 轨就设置 `waveKind`，且 `hasWave` 不要求 `relPath` 非空，未分离或无有效产物时仍挂载背景/人声波形画布；
  - `get_waveform_peaks` 对 `background`/`voice` 未校验 `separation.status == "done"`；
  - `select_separation_version` 允许切换到已删除片段残留的 `history` 版本并把旧分离推回激活；
  - 前端 `applyServerProjectPreservingPlayback` 在 `sepChanged` 且新状态为 `done` 时保留旧 `audioSources.background/voice` URL 直到异步刷新完成，存在短暂播放/引用旧片段 stem 的窗口。

### 3.2 清理规则（精确区分已删片段专属分离与用户手动/共享区间分离）

新增 `clips::reconcile_orphan_separation_in(dir: Option<&Path>, project: &mut ProjectData)`（幂等）：

1. **区间非法**（非有限值或 `end - start < 0.1s`）→ 孤儿。
2. **显式 `clipId = Some(cid)`**：仅当 `cid` 不在当前活跃 `project.clips` 中时判为孤儿；若归属片段仍存活，即使与某墓碑区间重叠也保留（避免误删改边后的片段分离）。
3. **旧版 `clipId = None`**：必须同时满足以下三点才认定属于已删除片段：
   - `[start, end]` 与某条 `deletedClips` 墓碑的 `[clip.startSec, clip.endSec]` 误差 `< 0.05s` 精确匹配；
   - 没有存活片段覆盖该区间；
   - **墓碑删除时间 ≥ 分离完成时间**（容差 1s）——确保「用户先删片段、之后又在同一区间重新手动分离」的新分离绝不被误删。
4. **文件存在性**：在带 `dir` 的入口（`load_project`、`select_separation_version`）同时剔除磁盘 stem WAV 已不存在的引用（纯内存删除事务传 `None` 保持事务纯粹性）。
5. **孤儿 history**：直接从 `project.separation.history` 移除，杜绝历史版本切换重现已删片段波形。
6. **孤儿当前激活分离**（`status != "running"` 时处理）：
   - 优先切换到清理后剩余的非孤儿 `history` 最新合法条目（从 history 弹出、同步 `trk_bg`/`trk_voice` 的 `rel_path` 并原地保持轨道 ID、顺序与 `trk_mix` 不丢失）；
   - 无合法剩余版本则重置 `project.separation = Separation::default()`（`status=none`、range/bg/voice/history 清空），清空 `background`/`originalVoice` 轨（含软删轨）的 `rel_path`，非运行态 `separation_task.status` 复位为 `idle`；本次清理了激活分离时同步清除指向失效背景/人声轨的 `selectedTrackId`。
   - 无分离产物但轨道残留旧 `rel_path` 时也清空悬空引用。
   - **非破坏**：从不删除磁盘 stem WAV 或录音文件，也不删除 `deletedClips` 墓碑（保留显式恢复凭据），不破坏片段撤销快照恢复语义。

### 3.3 调用点与前端同步

- `main.rs::load_project`：在关联域自愈中执行孤儿分离清理并对比 `separation` 前后 JSON，变更时原子落盘并写详细日志（`removedSepHistory/sepActiveCleared/sepSwitchedTo/selectedTrack`）。
- `clips.rs::cascade_delete_clip_in`：在删除事务内、写入墓碑后执行一次存量孤儿清理，删除新片段时顺带清掉项目历史遗留孤儿引用（同一事务，失败整体回滚，全局共享轨道 `trackId/kind/gainDb` 完整性断言保持不变）。
- `separation.rs::select_separation_version`：切换前先执行孤儿清理并落盘，孤儿 `sepId` 不再能被选中。
- `separation.rs::get_waveform_peaks`：`background`/`voice` 增加 `status == "done"` 校验。
- `Timeline.tsx`：仅当 `separatedReady && track.relPath` 时才给背景/人声轨设置 `waveKind` 与非零区间；`hasWave` 要求 `relPathForWave` 非空；无有效分离波形时保留全局轨道行但显示「当前无有效分离波形」提示而不挂载画布；无有效分离时显示原始混合轨。
- `store.ts`：`sepChanged` 时立即将 `audioSources` 的旧 `background/voice` URL 置空并同步引擎（立即停播/解绑旧 stem），再立即调用 `refreshAudioSources` 拉取新分离区间的权威路径。

---

## 4. 测试与验证证据

| 类别 | 结果 | 证据位置 |
| --- | --- | --- |
| Rust 单元测试 | **54/54 通过**（新增 `reconcile_library_fs` 外部删除/收养/根目录不可用保护、真实 Video_005 形态孤儿清理、手动区间与重新分离防误删、切换到存活 history、`\\?\` 剥离） | `scripts/cargo-test-msvc.bat` |
| TypeScript / Vitest | `tsc --noEmit` 0 错误；Vitest **81/81 通过** | `npx tsc --noEmit && npx vitest run` |
| Python 单元测试（未改动 Python 逻辑） | `test_task_lifecycle` 3/3、`test_model_download` 8/8 通过 | `ai/venv/Scripts/python.exe -m unittest` |
| 本轮功能桌面 E2E（真实 Win32 右键/点击 + 磁盘文件 + `$Recycle.Bin` 验证） | **17/17 全部通过**（首轮 15/17 发现 verbatim 路径问题已定位修复并复测全过） | `scripts/e2e_libsync_wave_v104.py`、`docs/stage7-fix3-evidence/libsync-wave-v104-results.json`、`e2e-run-2.log`、截图 6 张、`app-e2e.log` |
| 上一轮片段删除波形回归（v1.0.4 二进制） | **8/8 全部通过**（A/B/C 分离+录音、删除切 B、Ctrl+Z/Y、重开持久化、删 B 回混合轨再撤销） | `e2e_waveform_residual_p1.py`（v1.0.4 复跑日志 `docs/stage7-fix3-evidence/p1-regression-run.log`） |
| 安装包实测（v1.0.4） | **14/14 通过**（内嵌前端 `tauri.localhost`、自包含 Python 与 ffprobe、`large-v3` 已下载识别、静默安装与卸载干净且用户数据保留） | `verify-installer-1.0.4.log`、`docs/stage7-evidence/installer-verify.json` |
| 覆盖升级专项（v1.0.4） | **10/10 通过**（含旧进程与 sidecar 运行占用下精确关闭后覆盖成功） | `verify-upgrade-1.0.4.log`、`docs/stage7-evidence/installer-upgrade-verify.json` |
| 本机安装升级到 1.0.4 | 成功（`DisplayVersion=1.0.4`、已安装 exe 与发布构建哈希一致、`settings.json` 未变、`large-v3` model.bin 3,087,284,237 字节完整） | `local-installed-upgrade-1.0.4.json` |
| 本机真实历史项目修复实测 | 安装版 1.0.4 打开真实 `Video_005`：`separation` 由 `done/[883.49,885.39]` 变为 `none`，history 清零，轨道 `relPath` 与选中项清空，磁盘 stem WAV 保留；列表自动剔除不存在的 `Video_006`（5 个有效条目） | `real-library-heal-verify.json`；真实 `app.log` 行：`load_project 关联域/分离波形自愈完成 project=prj_18f471331471d354 ... removedSepHistory=3 sepActiveCleared=true` |

### E2E 关键覆盖点明细（17 项）

1. 后台导入 5 项经自动对账加载 5 项；2. 右键非打开项显示菜单并选中该项、不打断当前打开项；3. 弹出针对所选项目的确认框；4. 取消不删列表/磁盘/索引；5. 确认删除非当前项：列表立即移除、`library.json` 同步、**回收站 `$I` 元数据命中 `$IZT02GW`**、外部原始视频保留、当前打开项与选中状态正常；6. 删除当前打开项 P1：立即移除、回收站 `$I` 命中（`$I73GITQ`）、自动就近打开相邻项 P2 并同步选中与 `<video>` 路径；7. 外部回收站删除非当前项文件夹自动移出列表；8. 外部回收站删除当前打开项文件夹（含打开中的视频句柄）自动移除并切换；9. 外部拷入/还原有效项目目录自动出现、无 `project.json` 空壳目录不显示；10. 外部删除源视频文件标记不可打开（broken）且仍可右键清理；11~15. 历史波形三类场景清理/切换/保留与磁盘文件非破坏；16. 外部删除项目后 `lastProjectId` 不残留；17. 退出重开软件持久化不反复、已删项目不复活。

---

## 5. 安全边界与非破坏性说明

- 左侧「删除」仅作用于当前资料库根目录的**直接一级项目子目录**，绝不删除资料库根目录或越界目录；不触碰用户导入时位于其他位置的原始视频。
- 项目删除与录音彻底删除均走 `FOF_ALLOWUNDO` 送入 **Windows 系统回收站**（可从系统回收站还原），且后端实测目录确实消失后才更新 `library.json`；任何一步失败都保持原列表与原索引不变。
- 运行中后台任务（字幕/分离/导出）占用的项目拒绝删除，避免写一半文件被移走。
- 历史波形自愈仅修改 `project.json` 中的元数据与引用，磁盘分离 stem WAV 与个人录音原文件全部保留；真实 `Video_005` 清理前已将 `library.json`、`settings.json`、`Video_005/project.json` 备份至 `docs/stage7-fix3-evidence/real-library-backup-before-1.0.4-heal/`。

---

## 6. 交付物与哈希

- **正式安装包**：`dist-release/EnglishShadow-Setup-1.0.4-win64.exe`
  - 大小：`127,528,472` 字节（121.62 MB）
  - SHA-256：`6ff24388285f2769cf174e9ba833ad01ebc66d884867f7efb812d7b516d8b330`
- **自包含便携包**：`dist-portable/EnglishShadow-portable-win64.zip`
  - 大小：`182,073,351` 字节（173.64 MB）
  - SHA-256：`3eda6d9030e992ab65650b21bb0f6981ff9df5b1ddb049cb831cb296f9dae802`
- 本机安装目录 `<USERPROFILE>\AppData\Local\Programs\EnglishShadow` 已升级至 **1.0.4**。
