# 阶段 1 进度与阻塞说明（未完成，未验收）

- 日期：2026-12-23
- 状态：**代码已完成，独立可执行文件尚未构建成功，因此没有任何运行时验证。阶段 1 不算完成。**

---

## 1. 本阶段已完成的工作

### 1.1 构建链（部分完成）

| 项 | 结果 |
|---|---|
| Rust 工具链 | ✅ 已安装 `stable-x86_64-pc-windows-gnu`（rustc 1.100.1），用户级、无需管理员 |
| 下载源 | ✅ 官方源被限速（42 KB/s），切换 `rsproxy.cn` 后 5.1 MB/s，2 分钟装完 |
| crates 源 | ✅ 已配置 `~/.cargo/config.toml` 使用 rsproxy 稀疏索引 |
| 链接器 | ✅ `rustc` 可正常编译并链接独立可执行文件（已用 hello.rs 实测通过） |
| Tauri 依赖解析 | ✅ 依赖下载与大部分 crate 编译通过 |
| **最终链接** | ❌ **失败**，见第 2 节 |

### 1.2 源码（已完成，尚未运行验证）

**宿主后端（Rust，15 个命令）**
`app_init` / `list_projects` / `import_video` / `load_project` / `resolve_project_video` / `save_project_ui` / `rename_project` / `save_settings` / `save_layout` / `pick_video_file` / `open_in_explorer` / `reveal_project` / `set_fullscreen` / `is_fullscreen` / `log_event`

- 导入视频：复制到新项目 `source/`（不移动、不删除、不覆盖原文件），ffprobe 读取时长/分辨率/帧率/音频信息，写 `project.json` 与 `library.json`（原子写）。
- 项目 ID 稳定、素材引用全为相对路径；重命名只改文件夹名与显示名。
- asset 协议作用域限定在资料库目录内。
- 真正的桌面窗口全屏（`window.set_fullscreen`）。
- 运行日志写入 `%LOCALAPPDATA%\EnglishShadow\logs\app.log`。
- 支持 `--import <路径>` 命令行导入（与界面导入同一流程）。

**前端（React 19 + TypeScript + Vite）**
- 三栏工作区 + 三处可拖拽分隔条 + 收起/展开 + 布局持久化（`layout.json`）。
- 视频播放器：播放/暂停、真全屏、保持原始宽高比、精确时间码。
- 时间轴基础结构：视频轨道 + 音频轨道（分离前为 `mixed`）+ 背景声/原声/录音占位轨道、播放头、点击与拖拽定位、轨道选中高亮。
- 主题引擎：Design Token → CSS 变量；6 个内置主题（3 族 × 浅/深）；跟随系统；主题**不覆盖**用户面板尺寸，布局建议必须用户确认。
- 快捷键管理器：作用域、输入框屏蔽、方向键长按 2 倍速（300ms）、短按松开触发。
- 设置中心：外观 / 存储 / 快捷键（如实标注各动作实现阶段）。

**已实际验证的部分**
- ✅ `npm run build`（`tsc --noEmit` + Vite）通过，前端产物 423 KB JS / 16 KB CSS。
- ✅ 6 个内置主题生成并通过 `esh-theme.schema.json` 校验。
- ✅ `project.schema.json` 修订（轨道 `kind` 增加 `mixed`）后重新校验通过；背景轨未锁定仍被拒绝。
- ✅ 生成 2 个真实 MP4 测试素材（720p/20s、1080p/35s，含音轨）。
- ✅ 已写好端到端测试脚本 `scripts/e2e-stage1.ps1`（UI Automation + 键盘 + 截图 + 日志比对），**尚未执行**。

---

## 2. 阻塞点（精确原因）

在 `x86_64-pc-windows-gnu` 目标上编译 Tauri 2 时，`parking_lot_core` 与 `windows-sys` 失败：

```
error: dlltool could not create import library ...
dlltool.exe: CreateProcess
```

**根因链**：
1. 本机**没有 MSVC**，当前账户**不是管理员**，无法安装 VS Build Tools → 只能走 gnu 目标。
2. gnu 目标下，rustc 需要为系统 DLL（kernel32 等）生成导入库，会调用 `dlltool`。
3. rustc 1.100.1 自带的 `rust-mingw` 组件已被裁剪，`self-contained` 目录只有 `dlltool.exe`、`ld.exe`、`x86_64-w64-mingw32-gcc.exe`、`libwinpthread-1.dll`——**缺少 `as.exe`**（dlltool 需要调用汇编器），因此 dlltool 自身报 `CreateProcess` 失败。
4. 尝试退回 rustc 1.83.0：其自包含目录同样缺少 `as.exe`，且现代依赖（`icu_provider 2.4.0` 等）要求 `edition2024`，Cargo 1.83 不支持 → 此路不通。
5. 本机其他位置也不存在 `as.exe` / 完整 binutils。

**结论**：这不是代码问题，是本机构建链缺少 MinGW binutils。装上完整 MinGW-w64（提供 `as.exe`、`dlltool.exe` 与导入库）即可继续。

---

## 3. 可选方案（请择一）

| 方案 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A（推荐）** | 我安装**用户级 MinGW-w64**（MSYS2 便携版解压到用户目录，无需管理员，约 200 MB；已确认 `mirror.nju.edu.cn` / `mirrors.ustc.edu.cn` 的 MSYS2 镜像可达），补齐 `as.exe` 后继续构建 Tauri | 下载约 200 MB + 5–10 分钟 | 低。仍可能遇到 WebView2 静态库在 gnu 下的链接问题，届时再评估 |
| **B** | 你以**管理员身份安装 Visual Studio Build Tools**（含 MSVC），Tauri 走官方推荐的 MSVC 目标 | 需管理员、约 3–6 GB | 最低（官方标准路径） |
| **C** | 切换到 **Electron**：无需任何编译器 | 需把已写好的 Rust 后端（15 个命令）改写为 Node 侧 IPC；前端、令牌、Schema、测试脚本全部复用 | 中（返工量集中在后端） |

---

## 4. 无论选哪个方案都可复用的成果

- `schemas/`（主题与项目 JSON Schema，已用 jsonschema 实测，含 19 项安全拒绝用例）
- `design/`（设计令牌、默认快捷键表）
- `themes-builtin/`（6 个内置主题）
- `src/`（全部前端代码，已通过类型检查与构建）
- `scripts/gen-builtin-themes.mjs`、`scripts/validate-themes.mjs`、`scripts/e2e-stage1.ps1`
- `docs/stage0-技术架构报告.md`

---

## 5. 尚未验证的事项（阶段 1 验收清单）

以下**全部未验证**，需在构建链打通后逐项实测并附证据：

- 真实视频可导入（命令行导入 + 文件对话框导入）
- 视频可播放、可暂停
- 可切换项目
- 真全屏进入/退出
- 方向键短按跳转 5 秒、长按 2 倍速
- 分隔条拖拽与布局持久化、重启恢复
- 主题切换（含"布局建议需确认"流程）
- 原文件未被修改（导入为复制）

---

## 6. 下一阶段计划（阶段 1 验收通过后）

阶段 2：字幕系统（faster-whisper 本地识别、模型按需下载走镜像、字幕滚动/高亮/编辑/时间调整、SRT/VTT 保存、项目自动保存）。
