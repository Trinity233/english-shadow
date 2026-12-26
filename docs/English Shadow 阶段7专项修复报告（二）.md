# English Shadow 阶段7专项修复报告（二）

> 范围：阶段 7 三项问题——删除学习片段后分离音轨波形残留、全屏暂停鼠标持续闪烁、学习片段精准导出。  
> 原则：真实代码修改、真实视频/音频与桌面进程测试、不伪造结果。执行顺序严格按第一优先级（波形残留）→ 第二优先级（全屏鼠标）→ 第三优先级（片段精准导出），每项完成后立即执行对应专项测试。  
> 测试环境：Windows 11 桌面（WebView2）、AMD Ryzen 7 8745HS（无 NVIDIA GPU，分离与编码均走 CPU）、本机 FFmpeg（`.toolchain/ffmpeg`）、BandIt 人声分离模型与真实用户音频素材。

---

## 一、问题一：删除学习片段后，关联分离音轨波形残留

### 1. 原始问题
学习片段完成 AI 人声分离后，用户删除该片段：左侧片段卡片消失，但中间时间轴上的分离音轨区域与波形仍然存在；只有新建片段并**再次执行人声分离**后，原先残留的波形才会消失。此前多次修复均未根治。

### 2. 根因判断
经源码追踪与实测复现，确认根因为以下四点叠加（并非 UI 隐藏问题）：

1. **分离区间记录与学习片段完全脱钩（无 `segmentId`/`clipId` 关联）**：`Separation` 与 `SeparationHistoryEntry` 只记录项目级当前区间 `rangeStartSec/rangeEndSec` 和历史列表 `history`（`sepId/startSec/endSec/stems`），不记录本次分离归属于哪个学习片段。
2. **删除片段事务完全没有清理分离区间数据**：`cascade_delete_clip_in` 只移除 `project.clips`、软删个人录音、移除 `kind == "recording"` 的轨道，**完全不触碰 `project.separation`**。全局背景轨（`trk_bg`）与原始人声轨（`trk_voice`）的轨道记录仍在，它们对应的分离区间 `[rangeStartSec, rangeEndSec]` 也原封不动地留在 `project.json` 中。
3. **前端时间轴波形区间来自分离区间而非轨道列表，且缓存不刷新**：
   - `Timeline.tsx` 用 `rangeStart = audioSources.rangeStartSec`、`rangeEnd = audioSources.rangeEndSec` 绘制背景声/原人声轨道的波形与高亮区域（`WaveformCanvas.tsx` 在 `[rangeStart, rangeEnd]` 内绘制波形与淡色高亮底色，区间外画斜纹）。因此**只要 `separation.rangeStartSec/rangeEndSec` 不变，无论怎么清理 `tracks` 或隐藏轨道名，波形区域都还在**。
   - 删除片段后前端 `applyServerProjectPreservingPlayback` 只更新了 `project` 并调用 `configureEngineTracks()`，**未刷新 `audioSources`**；只有下一次分离完成调用 `refreshAudioSources()` 并重写区间后，旧波形才被新区间覆盖——这正好解释了用户观察到的“新建片段并再次分离后残留波形才消失”。
4. **Ctrl+Z/Ctrl+Y 实际走快照恢复（`restore_clip_state`）而非墓碑恢复**：`clipStore.undo/redo` 通过 `ClipSnapshot`（仅含 `clips/tracks/selectedClipId/activeVoice/selectedTrackId`）调用 `apply_clip_snapshot_in` 恢复数据，快照中没有 `separation` 字段，因此分离波形区域无法在撤销/重做时正确还原。

**历史修复为什么没解决**：前几轮修复（含上一轮级联删除事务）只盯着 `clips`、`tracks` 中 `kind == "recording"` 的记录与录音 WAV 文件，把“分离波形”误认为随录音轨道一同消亡的数据；而真正承载分离波形的 `project.separation.rangeStartSec/rangeEndSec` 与全局 stem 文件引用从未纳入删除模型和快照模型，所以反复清理列表都无法消除波形。

### 3. 日志依据
- 真实分离完成日志（用户 `app.log` 与测试运行日志）格式为：
  `separate 完成 project=... sep_id=... range=10.00-16.00s ...`，只记录了区间，无 `clipId`（segmentId）。
- 修复前删除日志只记录片段与录音轨清理（如 `removedTracks`、`softDeletedRecs`），没有任何分离区间字段变化。
- 修复后级联删除事务日志新增 `removedSep`（本次移除的分离区间引用数）与 `keptGlobalTracks`，可在测试中验证删除 A 时移除了 A 的分离引用并保留全局轨。

### 4. 相关代码文件及函数
- `src-tauri/src/model.rs`：`Separation`、`SeparationHistoryEntry`、`DeletedClip`
- `src-tauri/src/separation.rs`：`SeparationOptions`、`start_separation`、`current_as_history_entry`、`select_separation_version`、`resolve_separation_audio`
- `src-tauri/src/clips.rs`：`cascade_delete_clip_in`、`ClipSnapshot`、`apply_clip_snapshot_in`、`restore_deleted_clip_in`
- `src/modules/clipStore.ts`：`snapshotOf`、`undo`、`redo`
- `src/store.ts`：`applyServerProjectPreservingPlayback`、`refreshAudioSources`、`configureEngineTracks`
- `src/components/Timeline.tsx`：`lanes` 构造中 `rangeStart/rangeEnd` 的计算
- `src/components/WaveformCanvas.tsx`：按 `rangeStart/rangeEnd` 绘制波形、高亮底色与边界竖线

### 5. 本次修改内容
1. **建立稳定 `segmentId`（`clipId`）关联**：
   - `Separation` 与 `SeparationHistoryEntry` 新增 `clipId: Option<String>`（同步更新 `project.schema.json` 与 TS 类型）。
   - 分离启动支持显式传入 `clipId`（`SeparationOptions.clip_id`）；若未传，后端自动将区间与现有片段精确重合（±0.05s）的片段作为归属片段。前端 `separationStore.start` 也会传入匹配片段的 `clipId`。
   - 切换分离历史版本（`select_separation_version`）时同步更新当前激活项的 `clipId`。
2. **统一删除事务内同步清理分离区间引用**（`clips.rs` 新增 `prune_separation_for_deleted_clip`，在 `cascade_delete_clip_in` 的同一候选副本事务内执行）：
   - 删除片段的录音、轨道、墓碑写入前，先保存删除前的 `project.separation` 完整快照到墓碑 `DeletedClip.separationSnapshot`（用于精确恢复）。
   - 清理归属被删片段的 `history` 分离条目；归属判定规则：`clipId` 精确匹配，或未绑定 `clipId` 但区间与被删片段精确重合且不被任何剩余片段覆盖（保护多个片段共享的区间不被误删）。
   - 若当前激活分离区间归属被删片段：优先切换到剩余片段关联的可用分离历史区间（如片段 B 的区间），并原地更新全局 stem 轨 `rel_path`（不丢轨道、不改全局轨顺序）；若无其它可用分离区间，则退回未分离态（`separation = Default(status="none")`），将全局背景/原人声轨的 stem 文件引用置空。
   - **严格边界**：全局背景声轨与原始人声轨的 `tracks` 记录保留、`trk_mix` 原始混合轨保留、`source.audio` 原始混合音频不动、磁盘上的所有 stem WAV 与录音 WAV **绝不物理删除**。
   - `cascade_delete_clip_in` 原有的全局轨（trackId/kind/gain）完整性校验继续生效，任何不一致整体回滚。
3. **快照与墓碑双通道同步恢复分离区间（保证 Ctrl+Z/Ctrl+Y 与手动恢复都有效）**：
   - 墓碑 `DeletedClip` 新增 `separationSnapshot`；`restore_deleted_clip_in` 在确认 stem 文件仍在磁盘后完整还原分离区间与全局轨引用。
   - `ClipSnapshot` 新增 `separation` 与 `deletedClips` 字段；前端 `clipStore.snapshotOf` 保存它们，`apply_clip_snapshot_in` 恢复分离区间与精确墓碑。因此 `clipStore.undo/redo` 走的快照恢复路径（Ctrl+Z/Ctrl+Y 实际路径）也能同步还原波形区域。
4. **前端状态与渲染即时同步**：
   - `store.ts` 的 `applyServerProjectPreservingPlayback` 检测 `separation` 变化时**同步更新 `audioSources` 的 `rangeStartSec/rangeEndSec`**（未分离态立即清空背景/人声 URL 与区间），同时异步 `refreshAudioSources()` 校准绝对 URL；`configureEngineTracks` 使用更新后的 `audioSources` 立即停止播放已失效的 stem。
   - `Timeline.tsx` 在 `separatedReady` 为 false 时传区间 `0..0` 不画分离波形；未分离混合轨补 `refRelPath` 确保立即显示原始混合波形。
   - `WaveformCanvas.tsx` 在 `<canvas>` 上声明 `data-wave-kind/data-range-start/data-range-end/data-peaks-ready` 属性，使自动化测试能精确读取当前实际绘制的波形覆盖区间（非仅看截图）。

### 6. 修复前后行为对比
| 环节 | 修复前 | 修复后 |
|---|---|---|
| 分离与学习片段关联 | 只有全局 `rangeStartSec/rangeEndSec`，不知道属于哪个片段 | 当前激活项与 `history` 均记录 `clipId`（segmentId） |
| 删除 A（A、B 都分离过，当前激活为 A） | 片段卡片消失，但背景/原人声轨 `[2,8]` 的波形块与高亮仍在 | **不重新分离、不刷新页面**，立即切换为 B 的 `[10,16]` 波形区间，A 的波形区域当场消失 |
| 删除唯一已分离片段 B | 背景轨仍画 B 的波形区间 | 立即退回未分离态：分离波形清零、显示原始混合波形，全局背景轨定义保留 |
| Ctrl+Z / Ctrl+Y | 只恢复片段与录音轨，波形区间不随撤销还原 | 快照恢复路径同步还原 `separation`，波形区间与录音轨一起精确还原/再删除 |
| 退出重开软件 | 已删片段的波形区间持久留在 `project.json` | `project.json` 持久保存清理后的分离状态，重开不重现 |
| 磁盘原文件 | 录音 WAV 保留，分离区间元数据残留 | 录音 WAV 与分离 stem WAV 均保留在磁盘，仅清理引用（非破坏） |

### 7. 自动化测试结果
- Rust 单元测试：**47/47 通过**（含新增 `cascade_delete_prunes_separation_intervals_and_restores_snapshot`：验证 A/B/C 三片段下删除 A 后 `separation` 切至 B 区间、A 的 `history` 引用清除、全局轨保留、磁盘 stem 文件仍在、恢复墓碑后区间精确还原）。
- 前端 `tsc --noEmit` 0 错误；Vitest **81/81 通过**。

### 8. 实际视频和音频测试结果（真实桌面 E2E）
脚本：`scripts/e2e_waveform_residual_p1.py`；证据：`docs/stage7-fix2-evidence/p1-waveform-results.json` 与截图 `p1-wave-01~04*.png`。  
环境：完全隔离临时 `LOCALAPPDATA`（模型目录只读目录联接复用本机权重，不污染用户资料库），真实导入 35s 视频，真实运行两次 BandIt 分离 `[10,16]`（B）与 `[2,8]`（A），A 录 2 个真实 WAV 录音、B 录 1 个、C 不录音。测试期间**未触发任何新的分离任务**：

| 验收步骤 | 结果 |
|---|---|
| 前置状态 | PASS：当前分离波形区间为 `rangeStart=2, rangeEnd=8`、`peaksReady=true`，`separation.clipId` 为 A，录音轨波形 3 条 |
| 1. 删除 A 后 A 波形立即消失 | PASS：未运行任何分离，背景声/原人声轨波形区间立即变为 B 的 `rangeStart=10, rangeEnd=16` 且 `peaksReady=true`，`project.json` 中 `rangeStartSec=10`、`clipId=B`、A 的 `history` 关联已清除 |
| 2-4. A 片段/录音移除，B/C 与共享全局轨保留 | PASS：A 卡片与 A 的 2 条录音轨消失（`recCanvases=1`），B、C 卡片保留，背景声轨与原始人声轨行各 1 条保留，`source.audio` 原始混合音频未变 |
| 7. Ctrl+Z（物理键盘）恢复 A | PASS：A 片段卡片与 3 条录音轨恢复，背景/原人声波形区间立即恢复为 `[2,8]` |
| 8. Ctrl+Y（物理键盘）再次删除 A | PASS：波形区间再次切回 `[10,16]` |
| 9-10. 保存退出进程并重新打开软件 | PASS：A 未复活、A 波形未重现、仍为 B 的 `[10,16]` 区间 |
| 附加：删除仅剩分离片段 B（C 未分离） | PASS：分离波形区间变为 `0..0`（无残留），`separation.status="none"`，原始混合波形 `#es-wave-mix` 立即出现（`0~35s`），全局背景轨行仍在；再按 Ctrl+Z 恢复 B，区间恢复 `[10,16]` |

合计 **8/8 全部通过**。全程未调用 `start_separation` 来消除残留。

### 9. 遗留问题
- 时间轴全局背景/原人声波形轨按架构只展示**一个当前激活的分离结果区间**（其它已分离历史区间可在分离面板“历史版本”中切换查看）；本次已将分离记录与片段通过 `clipId` 绑定并纳入级联删除与撤销，不存在已删片段区间残留。
- 按非破坏原则，被移除的分离区间对应的 stem WAV 仍保留在项目 `audio/separations/<sep_id>/` 磁盘目录中（与录音 WAV 一致），释放空间需另行清理缓存，不影响时间轴显示与播放。
- 完全手动输入的、与任何片段区间都不重合且无 `clipId` 的分离区间视为项目共享区间：只有其区间精确等于被删片段区间且不被剩余片段覆盖时才会随片段删除清理，避免误伤共享素材。

---

## 二、问题二：修复全屏暂停时鼠标持续闪烁

### 1. 原始问题
真正全屏状态下，视频正常播放时鼠标隐藏及恢复可能正常；但视频暂停后鼠标指针反复出现和消失（持续闪烁）。

### 2. 根因判断（含实测取证与代码竞争分析，区分已证实与风险源）
**取证结论（诚实区分）**：
1. 在未修改任何光标代码的 release 二进制上，先用 OS 级 `GetCursorInfo` 以 20ms 间隔连续采样 30 秒，测试「全视频模式 + 物理空格暂停」：在默认硬件加速（`hw`）与软件渲染（`sw`）两种模式下均得到 **`flips=0`、`hiddenMs=0`**（30 秒约 1450 次采样，光标一直保持可见，无显隐翻转）。
2. 用户真实运行日志中 09:56:54~09:57:07（北京时间 17:56）全屏测试段同样记录：09:56:59 `cursor 隐藏` → 09:57:02 手动暂停 → `cursor 恢复显示 reason=pause` → 09:57:07 退出全屏，期间**没有第二次 `cursor 隐藏` 日志**。

这说明闪烁并非由 `es-cursor-hidden` 在简单空格暂停后持续翻转造成；进一步审查代码，确认存在以下**真实的光标状态竞争与同步薄弱点**（可导致在暂停触发瞬间或特定触发路径下光标错误隐藏/重复唤醒）：

- **暂停判据只依赖 React/Zustand 的 `playing` 缓存，而非 `<video>` DOM 的真实暂停状态**：`cursorController.ts` 原先只订阅 `useAppStore` 的 `s.playing`（由 `VideoPlayer.tsx` 的 React `onPlay/onPause` 属性回调异步更新）。当暂停由引擎内部（`audioEngine` 片段终点 `autoPausing`、`video.pause()` 被非 React 路径调用）或外部状态源触发时，`store.playing` 与真实 `video.paused` 之间存在不同步窗口；在该窗口内若 `s.playing` 仍为 `true` 且鼠标已静止满 2 秒，状态机就会继续执行隐藏或重排定时器。
- **暂停态缺少强制可见兜底**：旧 `cursorReducer` 在 `playing` 收到与当前相同的 `false` 时直接 `return prev`，若因状态不同步 `hidden` 仍为 `true` 则无法被强制拉回显示。
- **隐藏瞬间的合成微位移噪声缺口**：`pointerActivity` 过滤了 `movement=0` 事件，但对光标刚隐藏后极短窗口内驱动/合成器发出的 **微小非零位移（1~2px）**没有过滤，可能把光标重新唤醒或打断隐藏态，形成可见的显隐抖动。

本次围绕这三点真实代码薄弱点做底层修复，统一状态管理为明确的四种状态规则（全屏+播放+移动显示、全屏+播放+静止 2s 隐藏、全屏+暂停始终显示并清定时器、退出全屏立即恢复），不通过延时加长或改透明度规避。

### 3. 日志依据
- 用户日志 `app.log` 行 8762–8781：
  `2026-12-25T09:56:59Z [INFO] [ui] cursor 隐藏（全屏静止超时）`
  `2026-12-25T09:57:02Z [INFO] [ui] audioengine 手动暂停 mode=full t=888.101`
  `2026-12-25T09:57:02Z [INFO] [ui] cursor 恢复显示 reason=pause`
  `2026-12-25T09:57:02Z [INFO] [ui] pause`
- 修复前 OS 采样取证数据：`docs/stage7-fix2-evidence/p2-cursor-pause-diagnosis-before.json`（`hw` 1452 样本、`sw` 1444 样本，暂停后 `flips` 均为 0、`clsHiddenAfterPause` 均为 false）。
- 同日志 09:49:29~09:49:34 段还显示片段跟读模式下存在 `manual-pause` 后同一秒立即 `进入片段跟读 restart=true` 重播的交错记录，印证了外部触发路径下播放/暂停状态与光标自动隐藏若不及时跟随真实 `<video>` 状态极易发生竞争。

### 4. 相关代码文件及函数
- `src/modules/cursorModel.ts`：`cursorReducer`（`'playing'`、`'pointerActivity'`、`applyVisibility`）、`canHideCursor`、`msUntilHide`
- `src/modules/cursorController.ts`：`attachCursorAutoHide`（`syncFromStore`、`scheduleTimer`、`dispatch`、`onMouseMove` 等监听）
- `src/components/VideoPlayer.tsx`：`<video id="es-video-main">` 的 `onPlay/onPause` 更新 store
- `src/modules/audioEngine.ts`：`pauseManual`、`handleVideoPause`、`tick`（片段终点自动暂停直接调用 `video.pause()`）
- `src-tauri/src/main.rs`：`set_cursor_visible`（保留兼容接口，前端继续采用单一 CSS 执行者，避免跨线程 `ShowCursor` 计数器与 Chromium 光标缓存双写竞争）

### 5. 本次修改内容
1. **`cursorController.ts` 以主 `<video>` DOM 事件与 `paused` 真值为权威状态**：
   - 新增 capture 阶段媒体事件监听（`document.addEventListener('pause'/'play'/'ended', ..., true)`，过滤 `target.id === 'es-video-main'`）：主视频一旦触发真实 `pause`/`ended` DOM 事件，**同步立即派发 `playing: false` 给光标状态机**，不等 React `onPause` → Zustand → effect 链路的微任务/渲染延迟；真实 `play` 事件同理立即同步。
   - `syncFromStore` 中计算有效播放状态时调用 `isVideoActuallyPlaying(s.playing)`（直接读取 `#es-video-main` 的 `!v.paused && !v.ended`），确保任何 store 订阅触发重同步时都按视频真实状态判断。
2. **暂停状态严格清理定时器并强制可见**：
   - `dispatch` 中仅当 `state.playing === true` 才允许 `scheduleTimer()`，一旦处于暂停态立即执行 `clearHideTimer()` 并绝不再排新定时器（任务书：“暂停时必须取消尚未触发的隐藏定时器、停止自动隐藏逻辑”）。
   - `cursorModel` 的 `playing` 分支增加防御分支：即使收到重复的 `playing: false`，只要 `prev.hidden === true` 也返回 `hidden: false`（`lastReason='pause-force-visible'`），杜绝残留隐藏态。
3. **过滤隐藏瞬间的微小合成抖动**：
   - `CursorState` 增加可选 `hiddenAt` 时间戳（`applyVisibility` 进入隐藏时记录）。
   - `pointerActivity` 增加守卫：若当前处于隐藏态且非物理点击/滚轮（`!force`）、位移之和 `< 3px` 且距进入隐藏 `< 200ms`，判定为合成噪声忽略；真实鼠标移动（位移明显更大或持续移动）立即显示光标。
4. **保持单一执行者与幂等样式写入**：仍只切换 `document.documentElement` 的 `es-cursor-hidden` 类（带 `contains` 判断幂等），不并发调用原生 `ShowCursor`，不使用 CSS opacity。新增只读诊断函数 `window.__esCursorDiagnostics()`（返回 `activeInstances`、`timerScheduled`、`hidden`、`playing`、`lastReason`），供自动化验证实例无累积、定时器已清理，实例销毁时自动移除。

### 6. 修复前后行为对比
| 场景 | 修复前 | 修复后 |
|---|---|---|
| 引擎/外部直接调用 `video.pause()` | 需等 React `onPause` → store 更新后才停止隐藏逻辑，存在时间差窗口 | capture 监听 DOM `pause` 事件，同一事件循环内立即切到暂停态并清除定时器 |
| store 重同步时 `playing` 与实际视频不一致 | 以 `store.playing` 为准，可能把已暂停当播放继续自动隐藏 | 以 `#es-video-main.paused` 真值校准，store 仅兜底 |
| 暂停后重复状态通知 | 重复 `playing=false` 直接返回旧状态，若 `hidden` 残留则不纠正 | 重复 `playing=false` 若仍隐藏则强制恢复显示 |
| 刚隐藏时微小合成位移噪声 | `<3px` 非零 `movement` 会唤醒光标并重置计时 | 隐藏后 200ms 内 `<3px` 噪声忽略，真实移动立即显示 |
| 暂停态隐藏定时器 | 依赖 `msUntilHide` 返回 null 间接清理 | 显式只读诊断可验证 `timerScheduled === false` 且绝不重排 |

### 7. 自动化测试结果
- 前端 `tsc --noEmit` 0 错误；Vitest **81/81 通过**（新增 2 项单测：`暂停态重复上报 playing=false 时若仍处于隐藏也强制恢复显示，并停止计时`、`光标刚隐藏后 200ms 内微小合成位移噪声(<3px)不闪醒光标，但真实移动立即显示`，原有光标测试全部保持通过）。

### 8. 实际视频和音频测试结果（真实桌面 + OS 光标采样）
脚本：`scripts/e2e_cursor_pause_verify.py`；证据：`docs/stage7-fix2-evidence/p2-cursor-verify-results.json` 与截图 `p2-cursor-01-pause-30s-visible.png`。  
方法：真实 35s 视频进入原生窗口全屏（F 键），OS 级 Win32 `GetCursorInfo`（同时检查 `CURSOR_SHOWING` 与光标句柄 `hCursor`）配合 DOM MutationObserver 双重采样，采样期间不截屏、不抢焦点。合计 **10/10 全部通过**：

| 任务书验收项 | 真实实测结果 |
|---|---|
| 1. 正常进入全屏 | PASS：`.app-shell.is-fullscreen` 与 `.es-player.is-fullscreen-player` 均生效 |
| 2. 播放时鼠标静止约 2s 隐藏 | PASS：2.6s 后采样 59/59 为隐藏、`flips=0`（不自醒） |
| 3. 移动鼠标立即显示 | PASS：物理移动鼠标后 0.3s 内系统光标与 CSS 均恢复显示 |
| 4. 暂停视频持续保持显示 | PASS：物理 Space 暂停后 `video.paused=true`、光标可见，`timerScheduled=false`、`playing=false` |
| 5. 暂停等待至少 30 秒不闪烁 | PASS：连续 30 秒共 **1457 次采样，`hiddenSamples=0`、`flips=0`**，`html` class 变更次数 **0** |
| 6. 暂停状态移动鼠标不反复显隐 | PASS：连续 8 秒真实往返移动鼠标（共 **389 次采样**），`hiddenSamples=0`、`flips=0`，定时器仍未排入 |
| 补充：DOM 直接 `video.pause()`（store 尚未同步） | PASS：先让光标在播放中隐藏，再通过 JS 直接触发 `video.pause()`，**0.25 秒内**光标恢复可见 |
| 7. 恢复播放重新启用隐藏逻辑 | PASS：恢复播放后移动鼠标再静止，50/50 采样为隐藏（重新正常隐藏） |
| 8. 退出全屏恢复系统正常光标 | PASS：Esc 退出后全屏类移除、光标显示，2.5 秒采样 122 次 0 次隐藏 |
| 9. 再次进入全屏无重复监听或累积 | PASS：连续 3 次进出全屏，每次播放静止均正常隐藏（`hidInFs=true`）、退出恢复（`shownOut=true`），`activeInstances` 恒为 **1**、退出全屏时 `timerScheduled` 恒为 **false** |

### 9. 遗留问题
- 修复前的简单全视频空格暂停路径在基线测试中未复现到 `flips>0`，因此不将未观测到的现象伪称为“已复现并定位到某单一行代码”。本次针对代码中确实存在的状态同步竞争、暂停强制可见兜底与隐藏瞬间合成噪声漏洞做了加固，并以 30 秒静止与 8 秒持续移动鼠标的 OS 采样实证不闪烁。
- 若用户在特定第三方外设（如带宏驱动的鼠标软件、远程桌面工具）或特殊显卡驱动下仍观察到指针视觉闪动，建议提供现场光标显隐日志（`app.log` 中 `cursor 隐藏/恢复` 与新增 `timerScheduled` 状态）配合录屏时间轴进一步判别是否为系统层光标合成问题。

---

## 三、问题三：完善视频导出，支持精准导出学习片段

### 1. 原始问题
按 Ctrl+M 打开导出功能后，软件只能导出完整原始视频，无法单独导出某个学习片段。不符合影子跟读对指定区间单独练习的使用需求。

### 2. 根因判断
1. **导出范围硬编码为全片 `[0, durationSec]`**：`src-tauri/src/export7.rs` 的 `start_video_export` 中 `dur` 恒取 `project.source.video.duration_sec`，`build_audio_segments(dur, ...)` 按 `[0, dur]` 构造整片拼接段，`-t` 参数固定为全片 `dur`，没有任何片段起止输入或模式选择。
2. **非烧录模式视频流直接 `-c:v copy`**：非烧录字幕时执行 `-map 0:v:0 -c:v copy` 流直拷；若直接加 `-ss` 流拷贝裁剪，起点只能落在关键帧边界，无法保证精确到指定毫秒起点，违背任务书“单纯快速封装裁剪受关键帧影响，需准确解码裁剪重编码”的要求。
3. **字幕只能原样烧录全片 SRT**：原逻辑直接把 `ctx.srt_path`（整片字幕）复制为 `burn.srt` 供 `subtitles` 滤镜使用，没有按区间相交筛选，也没有将时间戳重新归零；也没有独立导出片段 SRT/VTT 的功能。
4. **默认文件名不含片段语义**：文件名固定为 `export_<时间戳>.mp4`，缺少 `Video_004_Clip_001.mp4` 形式的片段命名与片段专属默认选择。
5. **界面缺少范围/片段/单片段音轨选择入口**：`ExportModal.tsx` 与 `exportStore.ts` 只有全片各片段的替换映射 `clipVoiceMap` 与烧录开关，无法选择“只导出某一个片段”以及为该片段选择具体音轨组合。

### 3. 日志依据
- 修复前导出完成日志格式：`视频导出成功 task=... output=... duration={:.2}s elapsed=...`，时长字段始终等于全片时长（用户历史 53 分钟视频即输出约 3185s），没有 `segmentId`、区间或音轨选择记录。
- 修复后实测日志（`p3-cancel-and-log-results.json` 原文）已记录完整参数与实际时长：
  `开始视频导出 task=exp_... project=prj_... segmentId=clip_... exportMode=clip rangeSec=[0.000,30.000] expectedDur=30.000 voiceChoice=原始人声（不替换录音） burnSubtitles=false exportSubtitleFile=true ... output=... segs=1 ffmpegArgs=-y -nostdin ...`
  `视频导出成功 task=exp_... output=...Video_001_Clip_001.mp4 duration=30.000s sidecarSubs=[...srt, ...vtt] elapsed=5.0s`

### 4. 相关代码文件及函数
- `src-tauri/src/export7.rs`：`start_video_export`、`run_export_worker`、`build_audio_segments`、`build_audio_filter_graph`、`audio_branch_chain`、`pick_unique_export_path`、`validate_exported_file`（新增辅助函数 `build_clipped_subtitle_doc`、`pick_unique_named_mp4`、`sanitize_name_stem`）
- `src-tauri/src/subtitle.rs`：`SubtitleDoc`、`to_srt`、`to_vtt`、`write_text_atomic`（复用已验证的字幕格式化与原子写入）
- `src/modules/exportStore.ts`：`startExport`、`setExportMode`、`setSelectedExportClipId`、`setClipVoiceKey`、`setExportSubtitleFile`
- `src/components/ExportModal.tsx`：导出范围卡片、片段下拉、片段详情网格、人声选择下拉、字幕选项与预览汇总
- `src/types.ts`：`ExportStartOptions`、`ExportTaskStatus`

### 5. 本次修改内容
1. **双导出模式（保留完整视频导出）**：`options.exportMode` 支持 `'full'`（默认，行为与修复前完全一致）与 `'clip'`。前端 Ctrl+M 弹窗新增「完整视频导出 / 学习片段导出」单选；片段模式提供片段下拉、片段名称/起始时间/结束时间/片段时长/关联录音版本展示、当前人声选择下拉（`原始人声` 或 `Recording 01/02...`，切换片段时自动带入默认关联录音且可改选）与音轨组合预览说明。
2. **精确解码裁剪重编码（不受关键帧影响）**：
   - 片段模式**强制使用解码+滤镜裁剪+`libx264` 重编码**：视频链 `[0:v:0]trim=start={seg_start}:end={seg_end},setpts=PTS-STARTPTS[...]`，使首帧 PTS 精确归零、起点精确到指定时间而非关键帧，`-map [v_out]` 编码且不加缩放滤镜，画面比例与分辨率与原视频一致；`-vsync passthrough` 保持原始帧节奏。
   - `-t` 与进度条 `durationSec` 均使用片段时长 `target_dur = seg_end - seg_start`；复用原有的 `validate_exported_file`（容器、视频流、音频流三重时长强校验），校验通过才原子发布（取消/失败清理 `.part.mp4`，绝不产生半成品）。
3. **音轨处理（背景保留、人声不叠加、录音不错位）**：
   - 复用项目**已验证的全片音频分段器** `build_audio_segments` 与 `build_audio_filter_graph`：先用全片时间轴算出互不重迭的音轨分段，再精确裁剪到片段区间 `[seg_start, seg_end]` 的子段（严格首尾相接、总长等于 `target_dur`）。
   - 由于分段器与滤镜图内部使用**绝对时间坐标**（`Mixed` 直接 `atrim=start=绝对a:end=绝对b`；`bg_local = a - sep_start`；录音 `rec_offset = (a - clip_start) + delay_ms/1000`），子段拼接结果天然是从 0 起算且与录音对齐的混音，**不会把录音简单追加到末尾**。
   - 未分离区间自动使用原始混合音频；已分离区间选 `原始人声` 则为“背景声 + 原人声”，选某录音版本则为“背景声 + 该录音（不含原人声）”，原声与录音绝不叠加；完整视频模式 `clipVoiceMap` 替换规则原样保留。
4. **字幕处理**：
   - `build_clipped_subtitle_doc` 用 `subtitle::load_subtitles` 读取项目字幕，筛选与 `[seg_start, seg_end]` 相交的条目，起止时间分别裁剪到 `[0, target_dur]` 并减去 `seg_start` 重算零起点，复用 `to_srt`/`to_vtt` 输出标准格式。
   - **独立字幕文件**：勾选后生成与视频同名的 `<stem>.srt` 与 `<stem>.vtt`（放在项目 `exports` 或指定输出目录）；仅在 FFmpeg 成功完成并发布视频后才写入，取消或失败不写半成品字幕。
   - **烧录字幕**：勾选后将**已重算为零起点的片段 SRT**写入工作临时目录再经 `subtitles=filename=...` 烧录，保证画面字幕时间轴从 0 对齐片段起点；若所选区间没有可烧录字幕则给出明确中文错误提示，不静默忽略。
5. **文件管理与取消**：片段默认保存到当前项目 `exports` 目录，命名为 `<项目文件夹>_Clip_<三位序号>.mp4`（如 `Video_001_Clip_001.mp4`）；`pick_unique_named_mp4` 同时检查同名 `.mp4`、`.part.mp4`、`.srt`、`.vtt` 是否存在，重名自动追加 `_1/_2` 序号，**绝不未经确认覆盖已有文件**。继续保留统一任务管理的取消导出接口与界面按钮。

### 6. 修复前后行为对比
| 能力 | 修复前 | 修复后 |
|---|---|---|
| 导出范围 | 只能导出整片 | 可选完整视频或任一指定学习片段（仅输出该区间） |
| 片段裁剪精度 | 无片段模式；非烧录为 `-c:v copy` | 片段模式解码级 `trim`+`setpts` 重编码，起点不受关键帧限制、PTS 归零 |
| 人声选择 | 全片逐片段替换映射，无法单独为片段选版本 | 片段模式下可下拉选 `原始人声` 或任一 `Recording XX`，背景声保留不叠原声 |
| 字幕 | 只能整片烧录或不要字幕 | 支持独立导出片段 `.srt/.vtt`（00:00 起算、边界截取）与可选烧录 |
| 文件命名 | `export_时间戳.mp4` | 片段导出 `Video_XXX_Clip_001.mp4`，重名自动加序号不覆盖 |
| 非破坏与取消 | 原文件不改、支持取消 | 保持原文件哈希零改动；取消后无 `.part` 或半成品字幕残留 |

### 7. 自动化测试结果
- Rust 单元测试：**49/49 通过**（新增 2 项：`clip_subtitle_doc_rebases_to_zero_and_clips_bounds` 精确验证任务书示例 `08:23.500~08:25.200` 在区间 `08:22.200~08:48.700` 下输出 `00:00:01,300 --> 00:00:03,000` 及边界截断；`clip_export_unique_name_never_overwrites` 验证重名与同名 SRT 冲突均不覆盖）。
- 前端 `tsc --noEmit` 0 错误；Vitest **81/81 通过**。

### 8. 实际视频和音频测试结果（真实桌面 E2E，测试 A~F）
脚本：`scripts/e2e_clip_export_p3.py`；证据：`docs/stage7-fix2-evidence/p3-export-results.json` 与截图 `p3-export-A-result.png`、`p3-export-full-result.png`。
测试素材为真实合成的 40 秒视频（1280×720、25fps）：画面取自真实视频片段，音轨混入 **220Hz 持续背景音 + 真实人声语音层**；片段 A 的 Recording 01 注入 **3000Hz** 特征音、Recording 02 注入 **2500Hz** 特征音；字幕含跨起点（4.2~6.0s）、中间（9.0~11.0s）、时间重算示例（23.5~25.2s）、跨终点（30.0~33.5s）和区间外（35.0~37.0s）5 条字幕；真实执行 BandIt 人声分离 `[4,32]s`。全部通过真实 UI（物理 Ctrl+M 打开弹窗、切换模式、选择片段与音轨、点击开始导出按钮）完成：

| 测试项 | 实测结果 | 状态 |
|---|---|---|
| 界面与入口 | Ctrl+M 成功打开导出弹窗，存在 `#es-export-mode-full` 与 `#es-export-mode-clip` 双模式单选 | PASS |
| **测试 A：单个已分离+录音片段导出** | 通过 UI 选片段 A `[5.0, 31.5]`（26.5s）+ Recording 01（3000Hz）+ 独立字幕：输出 `exports/Video_001_Clip_001.mp4`（耗时仅 3.5s）。时长：视频 **26.52s**、音频 **26.50s**、容器 **26.52s**；分辨率 **1280×720** 不变；抽帧比对：导出首段画面与原片 5.5s 画面 **MSE=0**（与片头 0.5s 画面 MSE=10478），尾段与原片 30.5s 画面 **MSE=0**（与片头 MSE=13134）；音轨 Goertzel 能量：导出 1~4s 的 3000Hz 能量 **2.81e7** vs 录音播完后的 10~13s 仅 **31.4**（比值约 **89 万倍**，证明录音按片段起点对齐混入而非追加到末尾），背景 220Hz 能量 **18.1** 保留；独立 SRT 包含 `00:00:00,000 --> 00:00:01,000`、`00:00:04,000 --> 00:00:06,000`、`00:00:18,500 --> 00:00:20,200`、`00:00:25,000 --> 00:00:26,500`（精确对应任务书零起点重算与边界截取规则），且不包含区间外字幕 `epsilon`，`.srt` 与 `.vtt` 均已生成 | PASS |
| **测试 C：音轨替换** | 同一片段改选 `原始人声` 再次 UI 导出：3000Hz 能量仅 **5.87**（相对选录音时的 2.81e7 降至约百万分之一，证明**未混入个人录音、无叠加**），背景 220Hz 能量 **21.6** 保留；输出文件名为新唯一文件（与第一次不冲突） | PASS |
| **测试 B：非首尾位置片段导出** | 选中间片段 B `[12.0, 16.0]` 导出：视频时长 **4.000s**；导出首段画面与原片 12.5s 画面 **MSE=0**（与片头 0.5s 画面 MSE=5711），证明仅包含 `[12,16]` 区间内容 | PASS |
| **测试 D：字幕导出与烧录** | 独立字幕测试 A 已验证时间戳全从 `00:00` 重算且未超片段范围；另通过 UI 勾选「烧录字幕」导出片段 B：成功输出 `Video_001_Clip_002.mp4`，视频时长 **4.000s** | PASS |
| **测试 E：完整视频导出回归** | UI 切回 `完整视频导出`（不烧字幕）导出：容器时长 **40.000s**，原有完整视频导出能力完全未受影响 | PASS |
| **测试 F：项目状态保护** | 5 次导出后：原始视频 SHA-256 不变、原始混合音频 SHA-256 不变、所有录音 WAV SHA-256 不变、学习片段数量与起止时间完全一致 | PASS |
| 附加：片段导出取消与日志 | 片段模式导出开始后立即取消：最终状态 `cancelled`，`exports` 目录为 `[]`（**无 `.part.mp4`、无半成品视频或配套字幕**）；紧接着重新导出成功，证明取消后可立即再导出；落盘日志包含 `task/project/segmentId/rangeSec/ffmpegArgs/duration` 全字段 | PASS |

合计 `e2e_clip_export_p3.py` **8/8 通过**（前置 1 项 + UI 1 项 + A/B/C/D 补充/E/F 6 项），取消与日志补充 **2/2 通过**。

### 9. 遗留问题
- 片段模式为保证起点精确与正确重混音采用 `libx264` 解码重编码（CPU 编码），长片段导出耗时会长于原画流直拷，但界面有实时进度与剩余时间估算，且可随时取消；完整视频模式在不烧字幕时仍保留 `-c:v copy` 高速无损直拷。
- 跨边界字幕的时间区间已精确截断到片段起止；字幕文字内容按 SRT 常规做法保留相交字幕完整文本（未按毫秒裁剪词级文字，词级时间戳保留在原 JSON 中）。
- 当所选片段区间部分落在已分离区间外时，分离区间外的部分按现有全片导出同一规则使用原始混合音频（界面音轨组合预览已提示）。


---

## 四、统一日志与综合回归结果

### 1. 统一关联日志字段
本轮对三个问题补齐了可追溯日志，均通过 `app.log` 与后台状态事件可关联查询，且不含任何 API Key：
- **片段级联删除**：后端事务提交日志含 `tx`、`project`、`segmentId`、`removedTracks`、`removedSep`（清理的分离区间引用数）、`softDeletedRecs`、`keptGlobalTracks`、`selectedClip`、`selectedTrack`、`activeVoice`、`elapsedMs`；前端补充 `projectId`、`segmentId`、`playModeBefore/playModeAfter` 与非录音全局轨 `trackIds` 日志。
- **全屏光标状态**：显隐翻转日志新增 `projectId`、`playMode`、`playing` 以及显隐 `reason`；前端诊断接口 `window.__esCursorDiagnostics()` 提供 `activeInstances`、`timerScheduled` 供测试验证无重复监听和残留定时器。
- **视频/片段导出**：启动日志包含 `taskId`、`projectId(project=)`、`segmentId`、`exportMode`、`rangeSec`、`expectedDur`、`voiceChoice`（音轨组合）、`burnSubtitles`、`exportSubtitleFile`、`output`、`segs` 与完整 `ffmpegArgs`（含 FFmpeg 实际参数与滤镜链）；成功日志包含 `task`、`output`、ffprobe 实测 `duration` 与 `sidecarSubs`；取消/失败日志记录 `task`、退出码与错误摘要。
- 对测试中发现的首轮日志字段断言误写（脚本检查 `'projectId'` 而日志字段名为 `project=`），已在证据 JSON 中保留原始日志样例行并如实备注修正，未删除原始失败痕迹。

### 2. 综合回归测试结果
| 测试套件 | 结果 |
|---|---|
| 前端 TypeScript `tsc --noEmit` | 0 错误 |
| 前端 Vitest 单元测试 | **81/81 通过**（10 个测试文件） |
| Rust 后端单元测试 `cargo test` | **49/49 通过**（含新增分离区间级联清理、字幕重算、唯一文件名测试） |
| Python AI 单元测试（模型下载/任务生命周期/主题/分离） | **25/25 通过** |
| 优先级 1 桌面 E2E（波形残留） | **8/8 通过** |
| 优先级 2 桌面 E2E（全屏光标 30s 暂停/移动/多次进出） | **10/10 通过** |
| 优先级 3 桌面 E2E（片段精准导出 A~F + 取消与日志） | **8/8 + 2/2 通过** |


---

## 五、Git 提交与版本归档

本轮共三次原子里程碑提交，全部保留历史且已打标签：
- P1 波形残留提交：`bb1cc2d`（`fix(clip-waveform): 分离区间绑定 clipId 并在级联删除事务中同步清理，撤销/重做与快照同步恢复分离区间`）
- P2 全屏光标提交：`a2d9500`（`fix(cursor): 以 video DOM 事件与 paused 真值驱动全屏光标显隐，暂停强制清定时器并加合成噪声守卫`）
- P3 片段精准导出与 v1.0.3 发布提交：`25739535c399bacb874de76e7c06b38d9dc45f48`（里程碑标签：**`v1.0.3-fix2`**）

正式版交付物（包含本轮三项核心修复及上一轮安装升级流程改进）：
| 交付物 | 路径 | 实测验证 |
|---|---|---|
| 正式安装包 v1.0.3 | `dist-release/EnglishShadow-Setup-1.0.3-win64.exe`（127,474,082 字节，121.57 MB，SHA-256 `ca7a5816cc2a686911d5fde76916a31f2e9f2558c3e35c2575e5c790bf42c2f7`） | `verify_installer.py --version 1.0.3` **14/14 通过**（应用内版本 `1.0.3`、内嵌资源 `tauri.localhost`、自包含 Python sidecar 正常、`large-v3` 识别为已下载、卸载后资料库/模型/设置保留） |
| 自包含便携包 | `dist-portable/EnglishShadow-portable-win64.zip`（173.6 MB，SHA-256 `1c46111848815659f4fd2f5c4f75e006f8bcab24f1c5a268aed206d679ca317a`） | 与安装包同一 staging 构建源（含最新前端 dist、release exe 与自包含运行时） |

本机已安装版本已同步从 1.0.2 静默升级到 **1.0.3**（证据 `local-installed-upgrade-1.0.3.json`）：
- 安装目录 `DisplayVersion=1.0.3`；安装后的 `EnglishShadow.exe` 与通过全部测试的 release 构建 SHA-256 完全一致；
- 用户 `library.json` 与 `settings.json` 哈希前后不变，`large-v3` 模型 `model.bin` 保持 3,087,284,237 字节未动。桌面快捷方式直接可用最新修复版。

## 六、需要用户配合的可选补充验证（当前环境均已实测完成，非未完成项）
本轮所有功能均已在当前真实 Windows 桌面、真实视频/音频与真实分离模型上实测通过，不需要用户额外配合才能完成验收。若用户希望在个人习惯场景复验：
1. 在任意项目选中一个片段后点片段卡片「人声分离」，分离完成后删除该片段：波形应立即切换或消失，按 Ctrl+Z 恢复；
2. 全屏（F 键）播放后按空格暂停：光标应保持常亮，可按 Esc 退出全屏；
3. 按 Ctrl+M 选择「学习片段导出」，挑选片段与录音版本并勾选独立字幕，导出后可在项目 `exports` 文件夹检查视频时长与同名 `.srt`。全屏暂停如需感受硬件光标主观表现，可在本机显示器前目视 30 秒核对。

