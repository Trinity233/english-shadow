# English Shadow 正式采用 libmpv 替换视频播放引擎 —— 部署、许可证与质量验证研究报告

- 研究归属：子代理 D（构建部署、许可证与质量验证）
- 研究日期：2026-12-26
- 目标版本：mpv / libmpv `v0.42.0`，官方资产 `libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip`
- 项目版本：`english-shadow` v1.0.6（NSIS 3.10 自定义打包 + Python 便携包组装）
- **边界声明**：本次研究**未修改任何已有生产代码、构建脚本、NSIS 脚本、许可证文件、`THIRD_PARTY_NOTICES.md`、Rust/TS 源码**；未执行 `git add/commit/tag`；未运行任何安装程序或安装系统软件；未改动 `%LOCALAPPDATA%\EnglishShadow` 用户数据/模型；**全程未启动任何 GUI 窗口**（libmpv 实测全部设置 `vo=null`、`ao=null` 或无窗口后端，仅做命令行/ctypes/PE 解析/headless 解码）。所有临时测试目录位于 `.libmpv-agent-work/D`，完成后已清理。本报告是唯一交付文件。

---

## 0. 一页式结论速览

| 主题 | 结论（全部有实测或官方源证据） |
|---|---|
| 外部非系统 DLL 依赖 | **0 个**。PE 导入表共 52 个描述符（大小写合并后 50 个 DLL、980 个导入函数），全部是 Windows 系统 DLL 或 Windows 10/11 内置 `api-ms-win-crt-*` / `api-ms-win-core-*` API Set。无 `libgcc_s_*`、`libwinpthread-1.dll`、`libstdc++-6.dll`、`libgomp-1.dll`。 |
| 干净环境加载与单文件部署 | 实测子进程 `PATH=C:\Windows\System32`、DLL 目录不在 PATH、cwd 为 Temp、`ctypes.CDLL(绝对路径, winmode=0)` **成功加载并初始化**。仅放一个 `libmpv-2.dll` 到空目录（无 `.dll.a`、无 jar）也能成功播放 HEVC Main10 + AAC。**部署只需单文件放在 `EnglishShadow.exe` 同级**。 |
| MSVC 链接 `libmpv.dll.a` | 实测 MSVC 14.52 `link.exe` **能直接链接** `.dll.a`（改名为 `.lib` 也可），生成的测试 DLL 导入表正确指向 `libmpv-2.dll!mpv_create`。但**仍建议运行时动态加载**，避免 `libmpv-2.dll` 缺失时主 exe 在启动阶段直接 `0xC0000135` 崩溃而无法给出应用内错误提示。 |
| 最稳加载方案 | 使用**现有 `windows = "0.62.2"` 增加 feature `"Win32_System_LibraryLoader"`**，调用 `LoadLibraryExW` + `GetProcAddress`。**已实测 `--offline` 编译通过，且项目 `Cargo.lock` 哈希逐字节不变**。`libloading 0.9.1` 虽在 Cargo.lock 中，但源码/`.crate` **未在离线缓存**，`cargo check --offline` 实测失败，且会修改 Cargo.lock 根包依赖数组，**不推荐**。注意 `FreeLibrary` 在 `windows::Win32::Foundation` 而非 `LibraryLoader`。 |
| libmpv 本体与整体二进制许可证 | 包内 `LICENSE.LGPL` 是 **LGPL v2.1** 全文（26,410 B，501 行）。mpv 源码许可为 `GPL2+ OR LGPL2.1+`，`-Dgpl=false` 选 LGPL-2.1+；但官方发布脚本明确写明 **LGPL 构建整体按 LGPLv3 发布**（因内嵌静态 FFmpeg 开启 `--enable-version3`）。因此随包分发应按 **LGPL-3.0-or-later（整体二进制）** 声明，并补放 `LGPL-3.0.txt` 与 `LGPL-2.1.txt`。 |
| FFmpeg / GPL 精细核查 | DLL 内嵌完整 FFmpeg configure 参数：有 `--enable-version3`，**无 `--enable-gpl`、无 `--enable-nonfree`**，且显式 `--disable-libx264 --disable-libx265 --disable-libxvid --disable-frei0r --disable-libvidstab --disable-libdvdread --disable-libdvdnav --disable-libfdk-aac`；DLL 内嵌 7 个 libav* 库的 `license` 字符串全部为 **`LGPL version 3 or later`**。**未引入 GPL libmpv 构建**。H.264/HEVC 解码由原生 LGPL `h264`/`hevc` 解码器完成，与 GPL 的 `libx264`/`libx265` 编码器无关。 |
| 许可证清单需修正的预判 | `mujs 1.3.8` = **ISC**（源码包 SHA-256 对得上 wrapdb，已核 `COPYING`）；`libplacebo v7.387.0` = **LGPL-2.1-or-later**；`libbluray 1.5.1` = **LGPL-2.1-or-later**；`uchardet v0.0.8` = **MPL-1.1**（非 LGPL 双许可）；`subrandr`（实测属性 `1.4.0`）= **MPL-2.0**；`zimg` = **WTFPL-2**（**不是 MIT**，上游 `COPYING` 与 GitHub SPDX 已核实）；FreeType 双许可应选择 **FTL** 分支（而非 GPL-2.0）。 |
| libbluray 两个 jar | 只用于 Blu-ray BD-J Java 菜单（且还需要用户机器有 Java VM）。**MP4 播放完全不需要**。建议默认**不分发**两个 jar，减少约 0.87 MB 与 LGPL/JVM 解释成本；如未来做蓝光 BD-J 菜单再单独补 jar 与说明。 |
| 两套 FFmpeg 并存 | 保留原有 `ffmpeg/ffmpeg.exe`（2018 `N-92722-gf22fcd4483`，GPL-3.0）与 `ffprobe.exe`（2023，`2296078397`，GPL-3.0）继续负责**独立子进程**音频抽取、媒体探测、分离取音频、视频导出；新增 `libmpv-2.dll`（内嵌静态 FFmpeg `git-2026-11-04-baa68e6`，LGPLv3）只负责**播放解码**。原 §1.3 GPL 声明、3 年源码承诺、`licenses/` 文件**全部保留不动**。 |
| 包体积影响（实测压缩） | `libmpv-2.dll` 未压缩 **119.95 MiB**（125,790,720 B）。ZIP Deflate level=5（与 `make_zip()` 一致）单文件压缩后 **52.21 MiB**（+30% 到现有 174.06 MiB 便携 zip 上，约 **226.3 MiB**）；LZMA1（dict 8 MiB，NSIS `/SOLID lzma` 参数族）压缩后 **39.83 MiB**，预估 NSIS 安装包增量 **+40~42 MiB**（现有 121.9 MiB → 约 **162 MiB**），比最初 40–55 MB 的保守估计更乐观。 |
| 放置位置与卸载/升级 | 放 **`$INSTDIR\libmpv-2.dll`（exe 同级）**。卸载 `RMDir /r "$INSTDIR"` 会自动删除；建议在 `CleanLegacyProgramFiles` 显式加 `Delete "$INSTDIR\libmpv-2.dll"`，并同步增强 `verify_installer.py` / `verify_installer_upgrade.py` 断言。 |
| 崩溃风险与架构建议 | libmpv 是 C/C++ 原生代码（内部还有 LuaJIT、MuJS、shaderc、libarchive 等），SEH 访问违例或 `abort()` 会**直接杀死 Tauri 主进程**，Rust `catch_unwind` 挡不住 SEH。建议首版采用**进程内 `MpvPlayerService` + 专用播放工作线程串行化 FFI + 异步命令/独立事件线程 + 严格销毁顺序**，复杂度最低且不引入 IPC 画面传输链路；若测试 A–E 出现任何 native crash 或对崩溃隔离有硬要求，再升级为独立辅助进程 IPC 方案（详见 §4）。 |
| GPU 解码利用率可读性 | **可读且已实测到真实数值**，但有两个坑：① 本机 AMD Radeon 780M 的解码引擎实例名是 **`engtype_Video Codec 0`**（带空格），**不是** `engtype_VideoDecode`——按 `*engtype_VideoDecode*` 过滤得到 **0 个样本**；② 建议用 Python `ctypes` 直接调 `pdh.dll` 的 `PdhAddEnglishCounterW` + `PdhGetFormattedCounterArrayW`，按 `pid_<PID>_` 过滤本进程实例（实测本进程解码引擎 24.7%–31.5%）。PowerShell `Get-Counter` 也可读（2 个 1s 样本耗时约 1.85s）。 |
| 丢帧/硬解属性 | 实测存在且可读：`hwdec-current`、`decoder-frame-drop-count`、`frame-drop-count`、`video-frame-info/picture-type`、`video-params/pixelformat`、`video-codec`、`audio-codec`、`ffmpeg-version`、`mpv-configuration`、`libplacebo-version`。实测**不存在/不可读**：`dropped-frames-consecutive`、`decoder-frame-count`（`mpv_get_property_string` 返回 NULL）。注意未加载文件前 `hwdec-current` 也是 NULL，属性是 `video-codec` 而非 `video-params/codec`（后者实测 NULL）。 |

---

## 1. `libmpv-2.dll` 依赖与部署实测

### 1.1 产物与哈希基线

| 项目 | 值 |
|---|---|
| GitHub Release | `https://github.com/mpv-player/mpv/releases/tag/v0.42.0`（published `2026-11-05T00:56:42Z`） |
| 资产名 | `libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip` |
| 资产大小 | 56,277,779 B（53.67 MiB） |
| 资产 SHA-256 | `8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce`（与 GitHub REST API `digest` 完全一致，见 `libmpv-download-verification.json`；另下载了 `kasper93` 上传的 `.asc` OpenPGP 签名文件） |
| `libmpv-2.dll` | 125,790,720 B（119.95 MiB），SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4` |
| `libmpv.dll.a` | 91,994 B，GNU `ar` 归档（134 个成员），SHA-256 `26f4e4ee52c588e703b718c509817113b8e967ed244b8a93df83fb67cb41785d` |
| `LICENSE.LGPL` | 26,410 B，501 行，SHA-256 `72b672113d642cbb8ef5dcc76938db801983c56e50b1400ab930f1a64d6dc8d9` |
| `mpv_client_api_version()` | `0x20006`（client API 主版本 2、次版本 6） |
| 导出符号前缀 | 全部 C ABI（`mpv_*`），PE x86_64（machine `0x8664`，OptionalHeader magic `0x20b`） |

### 1.2 PE 导入表解析方法与统计

使用 Python 标准库 `struct` 纯静态解析：

1. 读 `0x3C` 处 PE 头偏移，校验 `PE\0\0`；COFF 头取 `NumberOfSections` 与 `SizeOfOptionalHeader`。
2. PE32+ OptionalHeader 数据目录起始为 `OptionalHeader + 112`，Import Directory 为 `DataDirectory[1]`（索引 1）：本 DLL 的 `Import Directory RVA = 0x8175000`，`Size = 40432 (0x9DF0)`，`ImageBase = 0x3ba530000`。
3. 遍历节表将 RVA 映射到文件偏移（本例 `.idata`：VA `0x8175000`，VirtualSize `0x9df0`，RawPtr `0x774f000`），循环读取 20 字节 `IMAGE_IMPORT_DESCRIPTOR`（`OriginalFirstThunk, TimeDateStamp, ForwarderChain, Name, FirstThunk`）直到全零。
4. 按 8 字节读取 thunk 数组（优先 `OriginalFirstThunk`，为 0 时回退 `FirstThunk`），最高位 `1<<63` 为序号导入，否则按 `val & 0x7fffffff` 映射到 Hint/Name 表，跳过 2 字节 Hint 读取 ASCII 函数名。

统计结果：

- **52 条非空导入描述符**；按 DLL 名小写归并后为 **50 个 DLL**（`KERNEL32.dll`/`kernel32.dll`、`OLEAUT32.dll`/`oleaut32.dll` 各出现两次，是 MinGW 不同 `.a` 导入成员合并所致，Windows 加载器会正常归并到同一模块）。
- **共 980 个导入函数 thunk**。
- **18 个 `api-ms-win-*` API Set DLL**：全部为 UCRT 或 Win32 核心 API Set（如 `api-ms-win-crt-stdio-l1-1-0.dll`、`api-ms-win-crt-string-l1-1-0.dll`、`api-ms-win-core-path-l1-1-0.dll`、`api-ms-win-core-synch-l1-2-0.dll`）。这些是 Windows 10 / Windows 11 **系统自带**（System32 API Set schema），不需要随包分发 VC redist 或 MinGW DLL（项目系统要求本来就是 Windows 10/11 64 位）。
- **34 个普通 DLL 描述符（32 个唯一名称）**：全部是 Windows 系统目录原生 DLL（`kernel32/ntdll/user32/gdi32/advapi32/ole32/oleaut32/rpcrt4/shell32/shlwapi/shcore/imm32/uxtheme/dwrite/d2d1/dwmapi/opengl32/version/bcrypt/bcryptprimitives/crypt32/ncrypt/normaliz/avrt/avicap32/iphlpapi/secur32/userenv/usp10/ws2_32/wsock32` 等）。
- **非系统第三方运行时 DLL：0 个**。确认没有 `libgcc_s_seh-1.dll`、`libstdc++-6.dll`、`libwinpthread-1.dll`、`libgomp-1.dll`（尽管链接参数含 `-lgomp`，libgomp 已被静态链入；libgomp 受 GCC Runtime Library Exception 保护，允许非 GPL 程序链接而不受 GPL 传染）。
- **容易误判的两点**：`d3d11.dll`、`dxgi.dll`、`winmm.dll`、`vulkan-1.dll` **不在静态导入表中**——mpv/libplacebo 在运行期按需动态 `LoadLibrary`（它们属于 Windows/显卡驱动系统组件）。`vulkan-1.dll` 若某台机器无 Vulkan 驱动，mpv 会自动回退到 D3D11/OpenGL，不影响基本播放。

**完整导入表见 §9 附录**（按描述符完整列出 52 行 DLL 名、函数数、全部函数名）。

### 1.3 干净环境 `ctypes.CDLL(..., winmode=0)` 实测

测试 1（隔离子进程）：

- 子进程环境变量只保留 `SystemRoot`、`PATH=C:\Windows\System32`、`TEMP`、`TMP`、`USERPROFILE`、隔离的 `LOCALAPPDATA`（不含 DLL 目录）；
- `cwd` 设为 `<USERPROFILE>\AppData\Local\Temp`（不在 DLL 所在目录）；
- 调用 `ctypes.CDLL(dll_abs_path, winmode=0)`（`winmode=0` 即标准 `LoadLibraryW` 行为，不加 `os.add_dll_directory`、不改 PATH）。

实测结果：

```json
{
  "cdll_ok": true,
  "api_version": "0x20006",
  "mpv_configuration_gpl_flag": "-Dgpl=false",
  "set_vo_null_rc": 0,
  "set_ao_null_rc": 0,
  "mpv_initialize_rc": 0,
  "load_rc": 0,
  "time_pos_after_4s": "3.920583",
  "duration": "3185.182000",
  "video-params/pixelformat": "yuv420p10",
  "video-codec": "H.265 / HEVC (High Efficiency Video Coding)",
  "audio-codec": "AAC (Advanced Audio Coding)",
  "hwdec_current_sw": "no"
}
```

测试 2（**仅单文件目录** `dll_only/` 中只放 `libmpv-2.dll`，不复制任何 jar、`.dll.a`、头文件；同样 `PATH` 仅 System32，DLL 目录不在 PATH）：

- `hwdec=d3d11va-copy`（copy-back 硬解，不依赖 VO 窗口）下 `mpv_initialize` 成功；
- 播放 `Better.Call.Saul.S01E01` HEVC Main10：8 秒内 `time-pos` 从 `0.125` 推进到 `7.633`，`hwdec-current` 实测为 **`d3d11va-copy`**，`video-params/pixelformat` 为 **`p010`**，`decoder-frame-drop-count=0`、`frame-drop-count=0`；
- 目录中没有 libbluray jar 对 MP4 播放**零影响**（DLL 内字符串证实 libbluray 仅在 BD-J 菜单场景提示 `libbluray-j2se-1.5.1.jar not found` / `Playing without menus`）。

> 验证边界：以上播放实测均在 Python headless（`vo=null`）下完成，证明了 DLL 加载、解复用、解码、音轨/视频参数与硬解路径可用；**未在 GUI 窗口内验证 libmpv 的画面显示、叠加层遮挡（airspace）或全屏渲染**。GUI 窗口/渲染集成验证留给主 Agent 的窗口测试阶段。

### 1.4 部署位置与 LoadLibrary 搜索顺序建议

**推荐部署路径：与 `EnglishShadow.exe` 同级根目录**，即安装后 `$INSTDIR\libmpv-2.dll`、便携版 `EnglishShadow\libmpv-2.dll`。

理由：

1. 该 DLL **没有任何非系统 DLL 依赖**，放在哪里都不需要配套 MinGW 运行时 DLL，因此放 exe 同级即可消除一切依赖搜索问题。
2. Rust 侧用 `std::env::current_exe()?.parent()` 拼出**绝对路径**调用 `LoadLibraryExW`，并指定 `LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR`（`0x1000 | 0x0100 = 0x1100`）。该标志组合只搜索用户指定目录（`libmpv-2.dll` 所在目录）、System32 等默认安全目录，**不搜索当前工作目录（CWD）和 PATH 中的不可信目录**，避免 DLL 劫持/种植。
3. 放 exe 同级最方便用户按 LGPL-3.0 第 4 条**直接替换同名 `libmpv-2.dll`**（可替换性证据简单清晰），也便于 NSIS `File /r "${STAGE_DIR}\*"` 自动带入、卸载 `RMDir /r "$INSTDIR"` 自动清理。
4. 不建议依赖 PATH、不建议依赖 `os.add_dll_directory`、不建议放 `ffmpeg/` 子目录（`ffmpeg/` 是 GPL 外部 CLI 工具目录，混放 LGPL 共享库容易在审计上混淆两套组件定位；也避免 NSIS 清理 `ffmpeg/` 时误删）。若坚持放子目录如 `mpv/`，则必须传绝对路径 + `LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR`，并在升级脚本里清理旧位置残留。

---

## 2. 链接与动态加载方案验证

### 2.1 `libmpv.dll.a` 能否被 MSVC `link.exe` 使用（实测反直觉结果）

在临时目录用 MSVC `14.52.37025` 的 `cl.exe` 编译一个调用 `extern void* mpv_create(void);` 的小 C 文件生成 `.obj`，然后分别执行：

1. `link.exe /nologo /dll /out:test_a_out.dll test_link.obj <绝对路径>\libmpv.dll.a`
2. 复制为 `libmpv_gnu.lib` 后 `link.exe /nologo /dll /out:test_lib_out.dll test_link.obj libmpv_gnu.lib`

**两次均链接成功（exit=0）**。`lib.exe /list libmpv.dll.a` 能正常列出 `libmpv_2_dll_d000001.o` 等成员；`dumpbin.exe /imports test_lib_out.dll` 确认生成了正确的导入表：

```text
libmpv-2.dll
             18000E230 Import Address Table
             180017310 Import Name Table
                     2A mpv_create
```

因此，“MSVC `link.exe` 一定不识别 MinGW `.dll.a`”的说法对**本文件的纯 C 无修饰函数**不成立（x86_64 PE 的 C 函数无下划线前缀修饰，MinGW GNU 导入库采用标准短导入 COFF 格式，MSVC linker 能解析）。

**但是为什么不推荐直接用导入库静态链接（导入表硬链接）？**

- 一旦 exe 导入表写入 `libmpv-2.dll`，Windows 进程加载器会在 **Rust `main()` 执行之前** 加载 `libmpv-2.dll`。若用户单独拷贝了 `EnglishShadow.exe`、DLL 被杀软误删、文件损坏或架构不符，进程直接报系统错误退出（`0xC0000135 STATUS_DLL_NOT_FOUND` / `0xC000007B`），**应用连弹窗解释“请保持目录完整/请重新安装”的机会都没有**。
- 若放子目录如 `mpv/`，静态导入方式还必须配合 manifest/SetDllDirectory 等额外处理；运行时绝对路径加载则完全可控。
- 另外提醒：不要把 `libmpv.dll.a` 理解为“把 libmpv 静态合入 exe”——它只是导入库，`libmpv-2.dll` 的 120 MB 原生代码依然作为独立 DLL 在运行期加载（这对 LGPL 动态链接/用户替换非常有利）。
- 如果未来确认全部走受控安装包、绝不单拷 exe，静态导入也可作为备选（rustc MSVC target 传 `cargo:rustc-link-arg=<绝对路径或libmpv_gnu.lib>`），但本报告仍**首选运行时 `LoadLibraryExW`**。

### 2.2 `libloading` vs `windows` crate 离线构建与 Cargo.lock 实测

检查 `english-shadow/src-tauri/Cargo.lock` 与本地 cargo 缓存：

| 方案 | Cargo.lock 现状 | 离线缓存实测 | 修改 Cargo.lock？ | 结论 |
|---|---|---|---|---|
| `libloading = "=0.9.1"` | 已存在 `libloading 0.9.1`（checksum `a1832a...`），但它是 Linux `libappindicator-sys` 的目标平台依赖，Windows 构建不会编译它 | `~/.cargo/registry/src/` 和 `~/.cargo/registry/cache/` 中**均无 libloading 源码/`.crate`**（仅有 index `.cache` 索引文件）。实测最小 crate 在 Windows target 下执行 `cargo check --offline` 报错：`Locking 2 packages... Adding libloading v0.9.1 / error: failed to download libloading v0.9.1 ... attempting to make an HTTP request, but --offline was specified` | **会改**：根包 `english-shadow` 的 `dependencies` 数组新增 `"libloading"`（且若重新解析可能动 `cfg-if` 等条目） | **不推荐**（当前离线构建纪律下直接失败；`build-release-msvc.bat` 使用 `cargo build --release --offline`） |
| `windows = { version = "0.62.2", features = ["Win32_System_LibraryLoader", ...] }` | 已有 `windows 0.62.2`（`Cargo.toml:19` 已用同版本） | 源码已缓存于 `~/.cargo/registry/src/rsproxy.cn-e3de039b2554c837/windows-0.62.2`。临时最小 crate 加 `Win32_Foundation` + `Win32_System_LibraryLoader` 执行 `cargo check --offline --target x86_64-pc-windows-msvc` **17.1s 通过**；含 `LoadLibraryExW`、`GetProcAddress`、两个 search flag 的完整加载代码 **11.9s 编译通过、零警告** | **不改**：把项目 `Cargo.toml`、`Cargo.lock` 复制到临时目录，仅给 `windows` features 加 `"Win32_System_LibraryLoader"`，跑 `cargo metadata --offline` 后 `Cargo.lock` SHA-256 前后均为 `53c65b82219f188d8582a794e9a67568bf0d87e6d7ff04cd1111e37d411817b5`，**逐字节一致**（Cargo.lock 不记录 feature 开关） | **强烈推荐（零 Cargo.lock 变更、零新 crate、纯离线可编译）** |

实现细节避坑（全部经过实际编译器验证）：

1. `windows` crate feature 依赖链：`Win32_System_LibraryLoader = ["Win32_System"]`，而项目现有 features（如 `Win32_System_Com`、`Win32_System_Com_StructuredStorage`）已经开启 `Win32_System`，所以不会引入任何新依赖。
2. `FreeLibrary` **不在** `windows::Win32::System::LibraryLoader` 模块，而在 `windows::Win32::Foundation::FreeLibrary`（实测从 LibraryLoader 导入报 `E0432: no FreeLibrary in Win32::System::LibraryLoader`）。`HMODULE` 也在 `windows::Win32::Foundation::HMODULE`。
3. **不要在 Rust 中使用 `client.h` 末尾的 `MPV_CPLUGIN_DYNAMIC_SYM`**：那是给 mpv C 插件用的（定义带 `selectany` 的导出全局变量指针并让 mpv 回填），普通宿主加载直接用 `GetProcAddress` 获取函数地址再 `transmute_copy` 成 `unsafe extern "C" fn(...)` 即可。
4. DLL 句柄**建议在进程生命周期内常驻不调用 `FreeLibrary`**（或仅在所有 mpv handle 与 render context 全部销毁、所有 mpv 内部线程退出后才卸载）。`libmpv-2.dll` 内部包含 LuaJIT、MuJS、libplacebo、FFmpeg 后台解码线程，卸载后若还有残留回调/线程执行代码会立即 UAF 崩溃。放进 `OnceLock<Option<MpvApi>>` 常驻最稳。

### 2.3 推荐 Rust 加载代码（已通过离线 `cargo check` 编译验证）

`src-tauri/Cargo.toml` 仅需在现有 `windows` features 列表中新增一行（不改任何版本号、不动 `[dependencies]` 其他行）：

```toml
    "Win32_System_LibraryLoader",
```

加载器示例（已用 rustc 1.100 + `windows 0.62.2 --offline` 实测通过）：

```rust
#![cfg(windows)]
use std::os::windows::ffi::OsStrExt;
use std::path::Path;
use std::sync::OnceLock;
use windows::core::{PCSTR, PCWSTR};
use windows::Win32::Foundation::HMODULE;
use windows::Win32::System::LibraryLoader::{
    GetProcAddress, LoadLibraryExW, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR,
};

type MpvCreate = unsafe extern "C" fn() -> *mut core::ffi::c_void;
type MpvTerminateDestroy = unsafe extern "C" fn(*mut core::ffi::c_void);
type MpvGetPropertyString =
    unsafe extern "C" fn(*mut core::ffi::c_void, *const std::os::raw::c_char) -> *mut std::os::raw::c_char;
type MpvFree = unsafe extern "C" fn(*mut core::ffi::c_void);

pub struct MpvApi {
    _module: HMODULE, // 进程生命周期内不主动 FreeLibrary，避免内部线程执行已卸载代码
    pub mpv_create: MpvCreate,
    pub mpv_terminate_destroy: MpvTerminateDestroy,
    pub mpv_get_property_string: MpvGetPropertyString,
    pub mpv_free: MpvFree,
}
unsafe impl Send for MpvApi {}
unsafe impl Sync for MpvApi {}

unsafe fn sym<T: Copy>(h: HMODULE, name: &str) -> std::io::Result<T> {
    let mut bytes = name.as_bytes().to_vec();
    bytes.push(0);
    let p = GetProcAddress(h, PCSTR(bytes.as_ptr()))
        .ok_or_else(|| std::io::Error::new(std::io::ErrorKind::NotFound, format!("missing symbol {name}")))?;
    Ok(std::mem::transmute_copy(&p))
}

static API: OnceLock<Option<MpvApi>> = OnceLock::new();

pub fn mpv_api() -> Result<&'static MpvApi, String> {
    if let Some(a) = API.get().and_then(|x| x.as_ref()) {
        return Ok(a);
    }
    let dll = std::env::current_exe()
        .map_err(|e| format!("current_exe failed: {e}"))?
        .parent()
        .ok_or("exe has no parent dir")?
        .join("libmpv-2.dll");
    let api = load_from(&dll).map_err(|e| format!("load libmpv-2.dll failed: {e}"))?;
    let _ = API.set(Some(api));
    API.get().and_then(|x| x.as_ref()).ok_or_else(|| "libmpv-2.dll init race".to_string())
}

pub fn load_from(dll_path: &Path) -> std::io::Result<MpvApi> {
    let mut wide: Vec<u16> = dll_path.as_os_str().encode_wide().collect();
    wide.push(0);
    unsafe {
        let h = LoadLibraryExW(
            PCWSTR(wide.as_ptr()),
            None,
            LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR,
        )
        .map_err(std::io::Error::other)?;
        Ok(MpvApi {
            _module: h,
            mpv_create: sym(h, "mpv_create")?,
            mpv_terminate_destroy: sym(h, "mpv_terminate_destroy")?,
            mpv_get_property_string: sym(h, "mpv_get_property_string")?,
            mpv_free: sym(h, "mpv_free")?,
        })
    }
}
```

集成时再按 `include/mpv/client.h` 补齐以下函数指针（命名与签名均以本包 `client.h` 为准）：`mpv_initialize`、`mpv_command_string`、`mpv_command_async`、`mpv_abort_async_command`、`mpv_set_property_string`、`mpv_set_property` / `mpv_get_property`（数字/布尔建议用 typed API，避免字符串往返精度损失）、`mpv_observe_property`、`mpv_wait_event`、`mpv_wakeup`、`mpv_error_string`、`mpv_render_context_create` / `mpv_render_context_free`（若采用 render API）。

FFI 封装纪律：

- `mpv_create()` 后、`mpv_initialize()` **之前**必须设置完初始化选项：`config=no`（防止读取用户机器上 `%APPDATA%/mpv` 或 `~/.config/mpv` 的未知配置/脚本造成行为漂移与安全风险）、`vo`（嵌入模式按渲染方案设置，绝不在非预期场景留默认窗口自行创建）、`ao`（默认 `wasapi` 或 `auto`，若用 `null` 仅做无声测试）、`hwdec`（建议默认 `auto-safe` 或在设置项暴露 `d3d11va`/`no`）、`sub`/`sub-auto`（按应用字幕策略决定是否加载外挂字幕，推荐应用自己绘制字幕则设 `sub=no` 或隐藏原生字幕轨）。
- 所有由 `mpv_get_property_string` 返回的指针，先用 `CStr::from_ptr` 复制为 Rust `String`，**立刻调用 `mpv_free` 释放**（严禁用 Rust 分配器/free 释放 mpv 内存）。
- 字符串参数统一 UTF-8 + NUL 结尾（`CString`），含中文/空格路径测试必须走 `CString` 字节而非 ANSI 编码（libmpv 在 Windows 内部按 UTF-8 处理路径）。

---

## 3. 许可证精细核查（重点）

### 3.1 `LICENSE.LGPL` 版本与 libmpv 二进制实际许可证版本（关键发现）

1. 包内 `LICENSE.LGPL` 头部明确为 **GNU LESSER GENERAL PUBLIC LICENSE, Version 2.1, February 1999**，全文 26,410 字节、501 行。上游 `meson.build` 的 `project(... license: ['GPL2+', 'LGPL2.1+'])`，对应默认许可证 `LICENSE.GPL` 或 `LICENSE.LGPL`（见 `ci/build-mingw64-full.sh` 的 `license=LICENSE.LGPL; if $gpl; then license=LICENSE.GPL`）。所以 `-Dgpl=false` 下 **mpv 自身代码为 LGPL-2.1-or-later**。
2. **但整体 libmpv 二进制官方口径是 LGPLv3**，证据有两处独立闭环：
   - **官方发布脚本明文**：`ci/publish-release.sh`（第 96–99 行）原文：
     > “`libmpv-2.dll` with import library and headers. GPL builds are GPLv3, mpv with all its GPL parts and FFmpeg with `--enable-gpl --enable-version3`. **LGPL builds are LGPLv3, made with `-Dgpl=false` against the LGPL FFmpeg variant, for software that cannot link GPL.**”
     链接：`https://github.com/mpv-player/mpv/blob/b0841e8c4d156b8403dc1876c4cbd9011eb583f3/ci/publish-release.sh#L94-L101`
   - **DLL 内嵌 FFmpeg configure 参数与 license 字符串**：
     - 从 DLL 二进制提取到的 FFmpeg configure 参数串含 `--enable-version3`（把 LGPL-2.1+ 升级为 LGPL-3.0+ 的开关），**不含 `--enable-gpl`、不含 `--enable-nonfree`**；
     - DLL 二进制中静态嵌入的 `avcodec_license()` 等返回字符串，7 个 av 库全部实测为：
       - `libavcodec license: LGPL version 3 or later`
       - `libavformat license: LGPL version 3 or later`
       - `libavutil license: LGPL version 3 or later`
       - `libavfilter license: LGPL version 3 or later`
       - `libavdevice license: LGPL version 3 or later`
       - `libswresample license: LGPL version 3 or later`
       - `libswscale license: LGPL version 3 or later`

**结论**：对外发布 `libmpv-2.dll` 时，许可证声明应写为：

- mpv 项目自身源码许可证：`LGPL-2.1-or-later`（本次构建 `-Dgpl=false`）；
- 静态链入的 FFmpeg `git-2026-11-04-baa68e6` 及各 av 库许可证：**`LGPL-3.0-or-later`**（`--enable-version3`）；
- 因静态组合分发，随包 `libmpv-2.dll` 整体二进制对外许可证口径按官方发布说明声明为 **`LGPL-3.0-or-later`**（`LICENSE.LGPL` 只给了 LGPL-2.1 文本，**必须额外随包附带 `LGPL-3.0` 许可证全文**，并同时附带其引用的 `GPL-3.0` 全文——`licenses/GPL-3.0.txt` 已经在包内，可同时覆盖两者用途；另把 `LICENSE.LGPL` 存为 `licenses/LGPL-2.1.txt` 保留 LGPL-2.1 文本以覆盖 mpv 本体、libplacebo、libbluray 等 LGPL-2.1+ 组件）。

已核验官方 `https://www.gnu.org/licenses/lgpl-3.0.txt` 文件规格：**7,652 字节**，SHA-256 **`e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118`**（首行 `GNU LESSER GENERAL PUBLIC LICENSE`，版本 `Version 3, 29 June 2007`）。

### 3.2 GPL 组件与编码器/解码器区分核查

DLL 中提取的完整 FFmpeg configure flags（实测单字符串长度 2047 字符；完整原文见附录/下方折叠块）：

<details>
<summary>FFmpeg configure flags 原文（点击展开）</summary>

```text
--prefix=/opt/ffbuild --pkg-config-flags=--static --pkg-config=pkg-config --cross-prefix=x86_64-w64-mingw32- --arch=x86_64 --target-os=mingw32 --enable-version3 --disable-debug --disable-w32threads --enable-pthreads --enable-iconv --enable-zlib --enable-libxml2 --enable-libvmaf --enable-fontconfig --enable-libharfbuzz --enable-libfreetype --enable-libfribidi --enable-lcms2 --enable-vulkan --enable-libdav1d --enable-libvorbis --enable-librav1e --enable-librsvg --disable-libxcb --disable-xlib --disable-libpulse --enable-gmp --enable-lzma --enable-liblcevc-dec --enable-opencl --enable-amf --enable-libaom --disable-avisynth --enable-chromaprint --disable-libdavs2 --disable-libdvdread --disable-libdvdnav --disable-libfdk-aac --enable-ffnvcodec --enable-cuda-llvm --disable-frei0r --enable-libgme --enable-libkvazaar --enable-libaribb24 --enable-libaribcaption --enable-libass --enable-libbluray --enable-libcurl --enable-libjxl --enable-libmp3lame --enable-libopus --enable-libplacebo --enable-librist --enable-libssh --enable-libtheora --enable-libvpx --enable-libwebp --enable-libzmq --enable-lv2 --enable-libvpl --enable-openal --enable-liboapv --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenh264 --enable-libopenjpeg --enable-libopenmpt --disable-librubberband --enable-schannel --enable-sdl2 --enable-libsnappy --enable-libsoxr --enable-libsrt --enable-libsvtav1 --enable-libtwolame --enable-libuavs3d --disable-libdrm --enable-vaapi --enable-vapoursynth --disable-libvidstab --enable-libvvenc --disable-whisper --disable-libx264 --disable-libx265 --disable-libxavs2 --disable-libxvid --enable-libzimg --enable-libzvbi --extra-cflags=-DLIBTWOLAME_STATIC --extra-cxxflags= --extra-libs=-lgomp --extra-ldflags=-pthread --extra-ldexeflags= --cc=x86_64-w64-mingw32-gcc --cxx=x86_64-w64-mingw32-g++ --ar=x86_64-w64-mingw32-gcc-ar --ranlib=x86_64-w64-mingw32-gcc-ranlib --nm=x86_64-w64-mingw32-gcc-nm --enable-static --disable-shared --disable-doc --disable-programs --disable-librav1e --disable-librsvg --disable-openal
```
</details>

mpv 自身 meson 配置（`mpv_get_property_string("mpv-configuration")` 实测返回）：

```text
-Dbuildtype=release -Dwerror=true -Dlibmpv=true -Dtests=true -Dprefer_static=true -Ddefault_library=shared '-Dc_link_args=-lgomp -L/opt/ffbuild/lib -liconv' '-Dcpp_link_args=-lgomp -L/opt/ffbuild/lib -liconv' -Dgpl=false -Dforce_fallback_for=mujs -Dmujs:werror=false -Dmujs:default_library=static -Dlua=luajit -Damf=enabled -Dd3d11=enabled -Diconv=enabled -Djavascript=enabled -Dlcms2=enabled -Dlibarchive=enabled -Dlibbluray=enabled -Dlibcurl=enabled -Dshaderc=enabled -Dsixel=enabled -Dspirv-cross=enabled -Dsubrandr=enabled -Duchardet=enabled -Dvapoursynth=enabled -Dvulkan=enabled -Dwin32-smtc=enabled -Dzimg=enabled --cross-file=/cross.meson
```

逐项核查要点：

- **无 `--enable-gpl`**、无 `--enable-nonfree`，且有 mpv meson `-Dgpl=false`（mpv 在 `gpl=false` 下会拒绝链接 GPL 代码）。
- 显式关闭典型 GPL 外部库：`--disable-libx264`、`--disable-libx265`、`--disable-libxvid`、`--disable-xavs2`（xavs2 亦在 `--disable-...` 列表）、`--disable-libvidstab`、`--disable-frei0r`、`--disable-libdvdread`、`--disable-libdvdnav`、`--disable-avisynth`。`ci/build-mingw64-full.sh` 还证实只有 `$gpl` 分支才会追加 `-D{dvda,dvdnav,rubberband}=enabled`，LGPL 分支不启用 DVD 导航与 rubberband（GPL）。
- **H.264 与 HEVC 播放解码不受 libx264/libx265 禁用影响**：`libx264`（GPL-2.0+）与 `libx265`（GPL-2.0+）是 **H.264/HEVC 编码器**；普通播放走的是 FFmpeg 原生 `h264`、`hevc` **解码器（LGPL）**，外加显卡硬解 `d3d11va` 解码。H.264/HEVC 解码能力完好（已用 Better Call Saul HEVC Main10 实测 `d3d11va-copy` 硬解成功、软件 `yuv420p10` 解码成功）。
- OpenH264：configure 有 `--enable-libopenh264`（BSD-2-Clause 许可的外部库），静态源码编译进 DLL 时是 BSD-2-Clause 条款（不同于下载 Cisco 预编译二进制时才触发的 Cisco MPEG-LA 版税承担条款）；且即便不用它，原生 `h264` 解码器默认可用。
- `--enable-version3` 与 `--disable-gpl` 关系：FFmpeg configure 没有单独的 `--disable-gpl` 字符串是因为**默认就是不启用 GPL**，只有显式 `--enable-gpl` 才开启；本构建不存在 `--enable-gpl`，而 `--enable-version3` 单独作用就是把 LGPL-2.1+ 部分升级到 LGPL-3.0+（这也被 7 个 `LGPL version 3 or later` 字符串直接证实）。
- configure flags 中虽有 `--enable-lib*`，但最终二进制实际链入哪些静态目标文件还取决于静态链接器按需抽取与 mpv 启用功能；上表许可证表对**已确认链入**（DLL 字符串、`mpv_get_property_string`、enabled features 列表证实）与**仅 configure 开启**做了区分说明。

### 3.3 官方 CI 构建来源权威证据（URL、commit、job、脚本）

证据链完整闭环（通过 GitHub 官方 REST API 实查）：

1. **Tag 与 commit**：
   - Git Ref：`refs/tags/v0.42.0` → annotated tag 对象 SHA **`b985c3634ef056b185e3f13c7ac597b3611f5774`**；
   - Tag 对象指向 commit SHA **`b0841e8c4d156b8403dc1876c4cbd9011eb583f3`**（tagger `Kacper Michajłow <kasper93@gmail.com>`，`2026-11-04T23:36:08Z`）；
   - 固定 commit 源码树 URL：`https://github.com/mpv-player/mpv/tree/b0841e8c4d156b8403dc1876c4cbd9011eb583f3`；固定源码归档：`https://github.com/mpv-player/mpv/archive/b0841e8c4d156b8403dc1876c4cbd9011eb583f3.tar.gz`。
2. **Release 官方 CI run**（Release body 自己给出的 CI 链接）：
   - Workflow run：`https://github.com/mpv-player/mpv/actions/runs/41936479105`，名称 `build`，`event=push`，`head_branch=v0.42.0`，`head_sha=b0841e8c4d156b8403dc1876c4cbd9011eb583f3`，`conclusion=success`，`run_number=18074`，创建 `2026-11-04T23:47:33Z`、完成 `2026-11-05T00:26:23Z`。
   - 产出本资产的 job：`mingw64-full (win64, lgpl)`，job ID **`126946096816`**，`conclusion=success`，URL `https://github.com/mpv-player/mpv/actions/runs/41936479105/job/126946096816`。
   - Release 资产上传记录：`libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip` 的 `uploader` 为 **`github-actions[bot]`**，创建时间 `2026-11-05T00:26:12Z`（与 CI run 完成时间一致）；对应 `.asc` OpenPGP 分离签名由维护者 `kasper93` 于 `00:51:54Z` 上传。这证明该资产确为官方 CI 构建产物，而非第三方手工打包。
3. **Workflow 与容器**：
   - 文件 `.github/workflows/build.yml` 第 140–202 行（固定 commit URL：`https://github.com/mpv-player/mpv/blob/b0841e8c4d156b8403dc1876c4cbd9011eb583f3/.github/workflows/build.yml#L140-L202`）：
     - `mingw64-full` matrix：`target: [win64, winarm64]`、`variant: [gpl, lgpl]`；
     - 构建容器：`ghcr.io/btbn/ffmpeg-builds/${{ matrix.target }}-${{ matrix.variant }}:latest`，因此本资产容器为 **`ghcr.io/btbn/ffmpeg-builds/win64-lgpl:latest`**（BtbN/FFmpeg-Builds 官方镜像仓库 `https://github.com/BtbN/FFmpeg-Builds`，`lgpl` 标签镜像内的 FFmpeg 依赖与 FFmpeg configure 模板就是 LGPL 变体）；
     - 执行步骤：`./ci/build-mingw64-full.sh`（并在 Wine 下跑 `mpv.com -v --no-config` 功能测试与 `meson test -C build`）；
     - 产物目录 `artifact-libmpv/*` 上传为 Actions artifact，名称模板 `libmpv-$VER-$run_id-$FFBUILD_TOOLCHAIN-${{ matrix.variant }}`，后续 `publish-release.sh` 在 tag 构建时挑出 `^libmpv-` 上传到 Release 并命名为发行资产名。
   - 构建脚本 `ci/build-mingw64-full.sh`（固定 commit URL：`https://github.com/mpv-player/mpv/blob/b0841e8c4d156b8403dc1876c4cbd9011eb583f3/ci/build-mingw64-full.sh`，文件 git blob SHA `7de513acc2bcb72305739f1e0970d7963ade5a0c`）：
     - 从容器环境变量读取 `VARIANT`（`lgpl`），`gpl=false`（`[[ $VARIANT == gpl* ]] && gpl=true`）；
     - 在该容器内用 `$FF_CONFIGURE`（来自 LGPL 镜像环境变量）执行 `./configure ... --enable-static --disable-shared --disable-doc --disable-programs --disable-librav1e --disable-librsvg --disable-openal` 构建静态 FFmpeg（对应上面 DLL 提取出的 `--enable-version3`、无 `--enable-gpl` 配置）；
     - 静态构建 LuaJIT v2.1、libsixel、libarchive、uchardet v0.0.8、subrandr、cppwinrt，再 `meson wrap install mujs`（`-Dmujs:default_library=static`）；
     - meson 参数含 `-Dgpl=$gpl`（即 `false`）、`--prefer-static`、`--default-library=shared`；
     - 打包时把 `build/libmpv*.dll`、`build/libmpv*.dll.a`、`LICENSE.LGPL`、`include/mpv/*.h` 以及 `$FFBUILD_PREFIX/share/java/libbluray-*.jar` 复制进 `artifact-libmpv/`，并用 MinGW `strip` 剥离符号表。这解释了为什么 zip 里会有两个 jar——**是 CI 脚本统一从 `share/java` 原样复制进去的，并非 MP4 播放运行所必需**。
   - 注意区分：`win32` job 使用的 `ci/build-win32.ps1` 在 MSVC Clang 下构建的是 `-Dlibmpv=false -Dgpl=true` 的 `mpv.exe`，**与本次下载的 `libmpv-...-lgpl.zip` 无关**——引用证据时务必引用 `mingw64-full` job 和 `ci/build-mingw64-full.sh`，不要误引 `build-win32.ps1` 的 `-Dgpl=true`。
4. **内嵌 FFmpeg 精确 commit**：
   - `ffmpeg-version` 属性与二进制字符串：`git-2026-11-04-baa68e6`；
   - 通过 GitHub API 解析短 SHA `baa68e6` 得完整 40 位 commit：**`baa68e68b34e2de912eb7e94342cebd2545f05ed`**（commit 时间 `2026-11-04T23:44:37Z`）；
   - 固定源码 URL：`https://github.com/FFmpeg/FFmpeg/tree/baa68e68b34e2de912eb7e94342cebd2545f05ed`；归档 URL：`https://github.com/FFmpeg/FFmpeg/archive/baa68e68b34e2de912eb7e94342cebd2545f05ed.tar.gz`。

### 3.4 静态/内置第三方组件许可证核查表

证据来源说明：本表区分“DLL 中确认存在（字符串/属性/features 列表）”与“configure 开启但静态抽取未完全确认”。`mpv-configuration` enabled features 实测列表为：
`amf build-date cplugins cuda-hwaccel cuda-interop d3d-hwaccel d3d11 d3d9-hwaccel dos-paths dxgi-debug-d3d11 ffmpeg ffnvcodec gl gl-dxinterop gl-dxinterop-d3d9 gl-win32 glob glob-win32 iconv javascript lcms2 libarchive libass libavdevice libbluray libcurl libplacebo luajit shaderc sixel spirv-cross subrandr uchardet vaapi vaapi-win32 vapoursynth vector vulkan wasapi win32`（来自 DLL 内嵌字符串）。

| 组件 | 版本 / 实测证据 | 许可证（核查结论） | 链接/分发状态 | 随包声明与注意事项 |
|---|---|---|---|---|
| **mpv 本体** | `mpv-version` = `mpv v0.42.0`；meson `license: ['GPL2+','LGPL2.1+']`，`-Dgpl=false` | **LGPL-2.1-or-later**（组合二进制整体按官方口径为 LGPLv3） | 主库 DLL | 放 `licenses/LGPL-2.1.txt`（上游 `LICENSE.LGPL`）与 `licenses/LGPL-3.0.txt` |
| **FFmpeg（libav*）** | `git-2026-11-04-baa68e6`（完整 commit `baa68e68...`）；`--enable-version3`；7 个 `LGPL version 3 or later` 字符串 | **LGPL-3.0-or-later** | 静态链入 `libmpv-2.dll` | 无 `libx264/libx265` GPL 编码器；提供精确 commit、configure flags、源码 URL 与 3 年 Corresponding Source 书面承诺 |
| **libplacebo** | `libplacebo-version` = `v7.387.0`；enabled features 含 `libplacebo` | **LGPL-2.1-or-later**（上游 `meson.build`：`license: 'LGPL2.1+'` 已核实） | 静态链入（GPU 渲染后端） | 被整体 LGPLv3 组合兼容覆盖；附 `LGPL-2.1.txt` 与上游 URL `https://github.com/haasn/libplacebo` |
| **libass** | enabled features 含 `libass`；`libass-version` 属性可读（返回数值 `24137728`） | **ISC**（宽松许可） | 静态链入（字幕渲染，若 `sub` 开启） | `licenses/LIBMPV-LIB-LICENSES.txt` 中放 ISC 全文及 Grigori Goronzy 等版权行（现有 `THIRD-PARTY-LIB-LICENSES.txt` 也已有 ISC 文本可参考） |
| **FreeType（freetype）** | enabled/静态依赖（libass/字体光栅化，DLL 含 `FT_Init_FreeType` 等字符串） | **FTL 或 GPL-2.0-or-later 双许可**——本 LGPL 构建**明确选择 FTL** | 静态链入 | **必须写“选择 FTL 分支”**，附 FTL 全文（上游 `docs/FTL.TXT`，https://download.savannah.gnu.org/releases/freetype/ 或源码内 `docs/FTL.TXT`）；不要沿用旧文件里“按 GPL-3.0 统一分发”的表述 |
| **fontconfig** | configure `--enable-fontconfig`、DLL 含大量 `Fontconfig:` 字符串 | **MIT 风格许可**（Fontconfig license，基于 MIT 的宽松条款） | 静态链入（Windows 字体配置） | 放 MIT/Fontconfig 许可文本与 URL `https://gitlab.freedesktop.org/fontconfig/fontconfig` |
| **HarfBuzz** | DLL 字符串 `Harfbuzz-ng`、`harfbuzz`；FFmpeg 启用 `libharfbuzz` | **MIT（Harfbuzz “Old MIT” 许可）** | 静态链入（复杂文本整形） | 放 MIT/HarfBuzz 版权文本与上游 URL `https://github.com/harfbuzz/harfbuzz` |
| **FriBidi** | `Shaper: FriBidi 1.0.17 (SIMPLE) HarfBuzz-ng ...`（实测字符串） | **LGPL-2.1-or-later** | 静态链入（双向文字排版） | 整体 LGPLv3 组合兼容；`LGPL-2.1.txt` + 上游源码 URL |
| **MuJS** | `-Dforce_fallback_for=mujs -Dmujs:default_library=static -Djavascript=enabled`，DLL 路径字符串 `subprojects/mujs-1.3.8/*.c`；无 quickjs 字符串 | **ISC**（已从 wrapdb 指向的 `1.3.8.tar.gz` 实测核对：SHA-256 `506d34882f2620a2fdeb6db63dbb7a8ffd98f417689d8f3c84f2feac275e39a9` 匹配，`COPYING` 为 `Copyright (c) 2013-2020 Artifex Software, Inc.` 的 ISC） | 静态链入（mpv JavaScript 脚本支持，非 QuickJS） | 在 `LIBMPV-LIB-LICENSES.txt` 附 MuJS ISC 全文（含 Artifex 2013–2020 版权行）与源码 URL `https://github.com/ArtifexSoftware/mujs/archive/refs/tags/1.3.8.tar.gz` |
| **LuaJIT** | `-Dlua=luajit`，DLL 字符串 `LuaJIT 2.1.1793383622` | **MIT**（LuaJIT 2.1 许可为 MIT） | 静态链入（Lua 脚本） | 附 LuaJIT MIT 文本（Mike Pall 等）与 `https://luajit.org` |
| **libbluray** | `libbluray version 1.5.1`（DLL 字符串）及 jar 名 `libbluray-j2se-1.5.1.jar`；enabled features 含 `libbluray` | **LGPL-2.1-or-later**（上游 `COPYING` 为 LGPL v2.1 文本，已核实） | C 库静态链入；**两个 jar 建议不随包分发** | jar 仅用于 BD-J Java 菜单且需外部 JVM；MP4 实测无需 jar。若未来分发 jar，需记录其为 LGPL-2.1+ 并提供 `libbluray` 对应源码说明（`https://code.videolan.org/videolan/libbluray`） |
| **libcurl** | enabled features 含 `libcurl`，`-Dlibcurl=enabled` | **curl 许可证（MIT/X 衍生宽松许可）** | 静态链入（mpv 网络 HTTP/HTTPS 后端） | 附 curl 许可证文本与 `https://curl.se/docs/copyright.html` |
| **libarchive** | `libarchive 3.9.0dev`（DLL 字符串） | **BSD-2-Clause**（主体，部分文件 BSD-3-Clause） | 静态链入 | 附 BSD-2/3 文本与 `https://github.com/libarchive/libarchive` |
| **uchardet** | `-Duchardet=enabled`、DLL 字符串 `libuchardet detected charset as`；CI 脚本 `git clone -b v0.0.8 .../uchardet.git` | **MPL-1.1**（已从 tag `v0.0.8` 的 `COPYING` 原文核实为 Mozilla Public License Version 1.1，**不是** MPL-1.1/LGPL 双许可） | 静态链入（编码检测） | MPL-1.1 属文件级弱 copyleft：附 MPL-1.1 全文、源码位置 `https://gitlab.freedesktop.org/uchardet/uchardet/-/tree/v0.0.8`，声明未修改该库源码；主程序独立代码不受 MPL 传染 |
| **subrandr** | `-Dsubrandr=enabled`、属性 `subrandr-version` 实测 `1.4.0`（CI 脚本用 `git clone --depth=1 https://github.com/afishhh/subrandr.git` 构建） | **MPL-2.0**（已从仓库 `LICENSE` 核实为 Mozilla Public License Version 2.0） | 静态链入（SRV3 字幕 demuxer/renderer） | 附 MPL-2.0 全文（`https://www.mozilla.org/MPL/2.0/`）、未修改声明、源码仓库 URL `https://github.com/afishhh/subrandr`（建议在 `LIBMPV-SOURCE-AND-BUILD.txt` 注明 CI run 构建日期对应源码获取承诺以覆盖未固定 commit 的仓库版本） |
| **shaderc** | `-Dshaderc=enabled`，enabled features 含 `shaderc` | **Apache-2.0**（shaderc 静态构建还包含 glslang：BSD-3-Clause 等，SPIRV-Tools：Apache-2.0） | 静态链入（Vulkan/GLSL shader 编译） | 附 Apache-2.0 全文（放 `licenses/Apache-2.0.txt` 或并入文本）及上游 `https://github.com/google/shaderc`、glslang/SPIRV-Tools 说明 |
| **SPIRV-Cross** | `-Dspirv-cross=enabled` | **Apache-2.0** | 静态链入 | 附 Apache-2.0 与上游 `https://github.com/KhronosGroup/SPIRV-Cross` |
| **zimg** | `-Dzimg=enabled`、DLL 字符串 `Using zimg.` | **WTFPL v2**（上游 `sekrit-twc/zimg` 的 `COPYING` 为 `DO WHAT THE F*CK YOU WANT TO PUBLIC LICENSE Version 2`，GitHub SPDX `wtfpl`）——**纠正预判中的“MIT”** | 静态链入（视频缩放/格式转换） | 宽松公有领域式授权、无 GPL 传染；建议在 `LIBMPV-LIB-LICENSES.txt` 附 `COPYING` 原文（注意正文名称含英文粗口单词，内部合规同事知晓即可，不影响软件功能）与上游 URL |
| **lcms2** | `-Dlcms2=enabled` | **MIT** | 静态链入（色彩管理） | 附 MIT 文本（`Little CMS` 版权）与 `https://www.littlecms.com` |
| **libsixel** | `-Dsixel=enabled`（CI 脚本 `./configure ... --without-jpeg ...` 静态构建） | **MIT** | 静态链入（sixel 终端图形输出模块；Windows GUI 播放用不到） | 附 MIT 文本即可，无需额外行动 |
| **libxml2** | FFmpeg `--enable-libxml2`、DLL 字符串 `libxml2: BCryptGenRandom...` | **MIT** | 静态链入（FFmpeg 部分 demuxer 如 DASH/TTML） | 附 MIT 文本与 `https://gitlab.gnome.org/GNOME/libxml2` |
| **其他 FFmpeg 外部库（configure 开启）** | `libdav1d`(BSD-2)、`libaom`(BSD-2)、`libvpx`(BSD-3)、`libwebp`(BSD-3)、`libvorbis`(BSD-3)、`libopus`(BSD-3)、`libtheora`(BSD-3)、`libopenjpeg`(BSD-2)、`libjxl`(BSD-3)、`libvmaf`(**BSD-2-Clause-Patent**，已核实 Netflix LICENSE)、`libopenh264`(BSD-2)、`libkvazaar`(BSD-3)、`libsvtav1`(BSD-2 + Alliance 专利声明)、`libmp3lame`/`libsoxr`/`libgme`/`libtwolame`(LGPL-2.1+)、`libopenmpt`(BSD-3)、`libsrt`/`libzmq`(MPL-2.0，libzmq 另附静态链接例外) 等 | 全部为 LGPL、MPL、BSD、MIT、Apache 系宽松或弱 copyleft；**无 GPL 外部库被启用** | 由 FFmpeg 静态链接器按引用抽取（协议/编解码器注册表可能使多数 configure 启用库被链入） | 因 MPEG 许可/专利声明差异较大（如 `BSD-2-Clause-Patent`、Fraunhofer `vvenc`/`oapv` 专利提示），建议在 `LIBMPV-LIB-LICENSES.txt` 汇总 BSD-2/BSD-3/MIT/ISC/LGPL/MPL 文本、上游源码链接与“完整第三方版权见对应上游源码树 LICENSE”说明；具体固定源码快照与 3 年书面承诺一并覆盖 |

> 合规边界诚实说明：BtbN `win64-lgpl` 容器预装了上述外部依赖的静态 `.a` 库。mpv 官方 CI 并未把“容器内每个外部库 git commit 列表”打包进 zip 文件。因此我们在 `LIBMPV-SOURCE-AND-BUILD.txt` 中给出：① mpv 精确 commit 与 build 脚本；② FFmpeg 精确 commit 与完整 configure flags；③ CI run/job 链接与容器镜像名 `ghcr.io/btbn/ffmpeg-builds/win64-lgpl`；④ 各主要上游组件版本/源码 URL；⑤ 3 年 Corresponding Source 书面获取承诺（承诺内容包含构建时使用的对应外部静态库源码版本说明/快照，与现有 `FFMPEG-SOURCE-AND-BUILD.txt` 第 75 行的写法保持一致）。另外建议下载时顺手用 GPG 校验已下载的 `.asc` 签名并归档校验结果。

### 3.5 两套 FFmpeg 组件并存定位（必须向团队与许可证文件讲清）

| 维度 | 原有 `ffmpeg/ffmpeg.exe` + `ffmpeg/ffprobe.exe`（**保留不动**） | 新增 `libmpv-2.dll`（根目录单文件） |
|---|---|---|
| 分发形态 | 独立 `.exe` 可执行程序，子进程调用 | 未修改的共享动态库 `.dll`，运行时动态加载 |
| 实际版本 | `ffmpeg.exe`：`N-92722-gf22fcd4483`（2018）；`ffprobe.exe`：`2023-02-13-git-2296078397` | mpv `v0.42.0` + 内嵌静态 FFmpeg `git-2026-11-04-baa68e6` |
| 构建许可 | **GPL-3.0-or-later**（`--enable-gpl --enable-version3`，含 libx264/libx265） | **整体 LGPL-3.0-or-later**（mpv LGPL-2.1+ + FFmpeg LGPLv3，`-Dgpl=false`，无 `--enable-gpl`） |
| 与主程序关系 | 主程序 Rust/JS **不链接** FFmpeg 库，仅 OS 级命令行子进程（参数/stdout/媒体文件） | 主程序动态加载共享库 `.dll`（符合 LGPL-3.0 第 4 条“组合作品/动态链接库”分发方式，用户可直接替换同名 DLL） |
| 负责业务 | 音频抽取（供 BandIt 分离/Whisper ASR 取音频）、`ffprobe` 媒体流信息探测、学习片段/全片**视频与音频导出**（含编码） | **仅负责播放解码与画面/声音输出**（播放引擎，不承担导出编码或分离抽取职责） |
| 许可证义务 | **全部保留**：`THIRD_PARTY_NOTICES.md` §1.3 原文、`licenses/GPL-3.0.txt`、现有 `licenses/FFMPEG-SOURCE-AND-BUILD.txt` 与 3 年书面承诺不得删除或改成 LGPL | 新增 LGPL 小节、`licenses/LGPL-3.0.txt`、`licenses/LGPL-2.1.txt`、`licenses/LIBMPV-SOURCE-AND-BUILD.txt`、`licenses/LIBMPV-LIB-LICENSES.txt` |

补充 LGPL-3.0 动态链接合规要点（主程序即使闭源/非 GPL 也适用）：

1. 主程序通过 Windows DLL 边界加载**未修改的官方** `libmpv-2.dll`，属于 LGPL-3.0 第 4 条允许的动态链接组合方式，**不要求主程序源码开源为 GPL/LGPL**。
2. 提供 `licenses/LGPL-3.0.txt`（以及它引用的 GPL-3.0 全文——已在 `licenses/GPL-3.0.txt`）和明显版权声明（在 `THIRD_PARTY_NOTICES.md` 及便携 README 中声明该库使用 LGPL-3.0-or-later 且**不附带任何担保 NO WARRANTY**）。
3. 允许用户修改并替换该 LGPL 库、允许为调试此类修改而反向工程组合（不在用户协议/安装流程中加禁止条款、不用壳加密阻止替换 `libmpv-2.dll`）。
4. 提供 Corresponding Source（源码 + 构建脚本 + configure flags + 外部依赖版本/源码说明 + 3 年书面获取承诺），确保用户可自行构建出可替换的 `libmpv-2.dll`。由于是动态库边界替换，用户替换同名 DLL 即完成重新链接（无需提供主程序私有 `.o` 目标文件）。
5. 该 DLL 为官方**原样**文件（SHA-256 已在 §1.1 记录），不 strip、不改名、不 patch，保持上游版权声明完整。

### 3.6 建议新增到 `THIRD_PARTY_NOTICES.md` 的小节文本（供主 Agent 直接粘贴，不改动现有 §1.3）

建议插入位置：`THIRD_PARTY_NOTICES.md` 中 `### 1.5 字幕解析组件` 之后、`## 二、AI 推理运行时` 之前，编号 `### 1.6 libmpv 视频播放引擎（动态链接共享库，v1.0.7 新增，按需替换为实际发布版本号）`。同时将 §五“许可证文本位置”追加 `licenses/` 下的 LGPL/MPL/Apache 文件条目即可（§1.3 与 §四第 2 条 GPL 声明一字不动）。

```markdown
### 1.6 libmpv 视频播放引擎（动态链接共享库，独立 LGPL 分发）

本软件在程序根目录分发**原样、未经修改**的官方 `libmpv-2.dll`（文件名保持上游原名），主程序在运行时通过操作系统动态库接口（Windows `LoadLibraryExW`）加载它用于**视频播放解码与播放输出**。`libmpv-2.dll` 仅用于播放，不替代 `ffmpeg/ffmpeg.exe` 与 `ffmpeg/ffprobe.exe` 在音频抽取、媒体探测、人声分离取音频与视频导出中的职责；原有 FFmpeg CLI 的 GPL-3.0-or-later 声明与源码获取承诺（见 §1.3）继续有效。

| 文件 | 版本与精确来源 | 二进制 SHA-256 | 许可证 | 用途 |
|---|---|---|---|---|
| `libmpv-2.dll` | mpv `v0.42.0`（commit `b0841e8c4d156b8403dc1876c4cbd9011eb583f3`），内嵌静态 FFmpeg `git-2026-11-04-baa68e6`（FFmpeg commit `baa68e68b34e2de912eb7e94342cebd2545f05ed`）；来自 mpv 官方 Release `libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip`（官方 CI run `41936479105`，job `mingw64-full (win64, lgpl)`） | `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4` | **整体二进制：LGPL-3.0-or-later**（mpv 源码 `LGPL-2.1-or-later`，本构建 `-Dgpl=false`；静态链接 FFmpeg 配置 `--enable-version3` 且未启用 `--enable-gpl`，av 库 license 均为 LGPL version 3 or later） | 视频播放解码、音轨解码与画面输出 |

**许可证、源码与用户可替换权说明：**

1. **无担保（NO WARRANTY）**：`libmpv-2.dll` 按 GNU LGPL 条款授权并原样分发，不附带任何明示或默示担保。mpv 源码采用 `GPL-2.0-or-later OR LGPL-2.1-or-later` 双轨许可，本非 GPL 构建选择 LGPL 分支；根据官方发布说明（`ci/publish-release.sh`），该 LGPL 构建作为整体按 **LGPLv3** 再分发。
2. **未引入 GPL 版 libmpv 构建**：本文件来自官方 `*-lgpl` 构建变体（`-Dgpl=false`，FFmpeg 配置无 `--enable-gpl`，并显式 `--disable-libx264 --disable-libx265 --disable-libxvid`），未采用同 Release 下的 `*-gpl.zip` 资产。
3. **许可证全文位置**：
   - LGPL-3.0 全文：`licenses/LGPL-3.0.txt`（官方文本 https://www.gnu.org/licenses/lgpl-3.0.txt ）；
   - LGPL-2.1 全文：`licenses/LGPL-2.1.txt`（上游随包 `LICENSE.LGPL` 原样复制，覆盖 mpv 本体、libplacebo、libbluray 等 LGPL-2.1+ 组件）；
   - LGPL-3.0 所引用的 GPL-3.0 全文：`licenses/GPL-3.0.txt`（与 §1.3 共用同一随包文件）；
   - 其他内置第三方库许可文本与版权声明（MIT/ISC/BSD/Apache-2.0/FTL/MPL-1.1/MPL-2.0/WTFPL-2 及 LGPL 说明）：`licenses/LIBMPV-LIB-LICENSES.txt`。
4. **完整编译配置、固定源码链接与 3 年 Corresponding Source 书面获取承诺**：见随包 **`licenses/LIBMPV-SOURCE-AND-BUILD.txt`**，包含 mpv 与 FFmpeg 的完整 40 位 commit、固定源码归档 URL、mpv meson 配置参数与 FFmpeg 完整 configure 参数、官方 CI 构建脚本固定 commit 链接与容器镜像说明。自本版本发布之日起 **3 年内**，任何持有本软件副本的用户均可通过软件分发渠道公示的联系渠道请求获取对应源码（含未修改的上游源码、构建脚本与静态链接外部库版本/源码说明），发布方将在收到请求后 **30 日内**免费提供网络下载方式。
5. **用户修改与替换权利（LGPL-3.0 第 4 条）**：用户有权修改并重新编译该 `libmpv-2.dll`，并用自行编译的兼容版本替换本目录中的同名文件（保持文件名 `libmpv-2.dll` 不变），也可为调试此类修改而对本软件与该库的组合进行反向工程。本软件不会对该动态库文件加壳、加密或施加阻止替换的技术限制。替换后的第三方库版本由替换者自行承担相应许可证义务，官方原版哈希见上表。
6. **静态链接弱 copyleft 组件提示**：`libmpv-2.dll` 内部静态包含了 `uchardet`（MPL-1.1，未修改，`https://gitlab.freedesktop.org/uchardet/uchardet/-/tree/v0.0.8`）与 `subrandr`（MPL-2.0，未修改，`https://github.com/afishhh/subrandr`）等文件级 copyleft 代码；依据 MPL-1.1 第 6.2 条 / MPL-2.0 第 3.3 条，这些 MPL 覆盖文件的源码形式仍按其各自 MPL 许可证提供（见 `LIBMPV-SOURCE-AND-BUILD.txt` 源码获取说明），更大作品的其余部分按本作品原许可提供。
7. **关于 Blu-ray jar 文件**：上游 `libbluray` 的 Java BD-J 菜单支持文件（`libbluray-*.jar`）仅用于蓝光 BD-J Java 菜单，**本软件未随包分发这两个 jar 文件**（普通 MP4/视频播放无需它们，也不影响任何 `libmpv-2.dll` 解码功能）；C 库 `libbluray` 本身的 LGPL-2.1-or-later 声明仍列于 `LIBMPV-LIB-LICENSES.txt`。
```

### 3.7 建议新增/放入 `english-shadow/licenses/` 的文件（供主 Agent 落地）

`build_portable_package.py:179-186` 会**递归复制整个 `english-shadow/licenses/` 目录**到便携包根目录 `licenses/`，NSIS `EnglishShadow.nsi:197` 的 `File /r "${STAGE_DIR}\*"` 也会原样带入安装目录——因此**只需往 `english-shadow/licenses/` 添加下列文件，打包与安装会自动携带，无需新增复制代码**：

| 目标路径 | 获取方式 / 精确校验 | 说明 |
|---|---|---|
| `licenses/LGPL-3.0.txt` | 从 `https://www.gnu.org/licenses/lgpl-3.0.txt` 下载；已实测 **7,652 B**，SHA-256 **`e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118`** | LGPL-3.0 官方全文 |
| `licenses/LGPL-2.1.txt` | 直接复制已下载包内 `LICENSE.LGPL`；26,410 B，SHA-256 `72b672113d642cbb8ef5dcc76938db801983c56e50b1400ab930f1a64d6dc8d9` | LGPL-2.1 全文（与包内上游文件一致，不修改上游解压目录） |
| `licenses/LIBMPV-SOURCE-AND-BUILD.txt` | 按下面大纲新建文本文件 | mpv/FFmpeg 精确 commit、固定源码归档 URL、完整 meson 与 FFmpeg configure flags、CI run/job/脚本固定 URL、容器镜像、DLL 与 zip SHA-256、3 年书面获取承诺（沿用现有 `FFMPEG-SOURCE-AND-BUILD.txt` §4 第 72–78 行的 3 年/30 日/7 日换链格式，把依据改为 LGPL-3.0 第 6 条与第 4 条、FFmpeg LGPLv3 及 LGPL-2.1 第 6 条） |
| `licenses/LIBMPV-LIB-LICENSES.txt` | 新建汇总文本，包含 MuJS/libass 的 ISC 全文（含 Artifex 2013–2020 版权行）、LuaJIT/lcms2 的 MIT 全文、FreeType **FTL 全文**（上游 `docs/FTL.TXT`）、BSD-2/BSD-3 全文、curl MIT/X 文本、Apache-2.0 全文（shaderc/SPIRV-Cross）、MPL-1.1 与 MPL-2.0 全文（或各存为单独 `MPL-1.1.txt`/`MPL-2.0.txt` 文件并在本文件指明路径）、zimg `WTFPL v2` 原文、libplacebo/libbluray/FriBidi 等 LGPL 组件对应说明 | 不修改现有 `licenses/THIRD-PARTY-LIB-LICENSES.txt`（该文件明确写了“适用于随 GPL-3.0 整体授权的 FFmpeg/FFprobe 二进制”，保持它专用于旧 ffmpeg CLI 最干净） |

> 合规落地提醒（沿自现有 §4 的同一问题）：现有 `FFMPEG-SOURCE-AND-BUILD.txt` 第 76 行写明“本仓库未绑定公开远程 git remote，发布方在每次分发该二进制的渠道同步公示具体邮箱或 Issue 地址”。新增的 libmpv 书面承诺若沿用该表述，**发布安装包时必须确保发布页/交付页真实公示可联系邮箱或 Issue 地址**，否则源码书面承诺缺乏可执行联系入口。

---

## 4. 打包体积、NSIS 脚本、卸载/升级与崩溃风险

### 4.1 包体积与构建耗时实测影响

实测环境本机压缩（对原始 `libmpv-2.dll` 直接压缩测试）：

| 压缩方式 | 压缩参数（与现有脚本对应关系） | 压缩后大小 | 相对未压缩（119.95 MiB）比例 | 耗时 |
|---|---|---|---|---|
| ZIP Deflate | Python `zipfile.ZIP_DEFLATED, compresslevel=5`（与 `build_portable_package.py:222` 的 `make_zip()` 完全一致） | **54,748,789 B = 52.21 MiB**（54.75 MB 十进制） | 43.5%（缩小 56.5%） | 6.9 s |
| LZMA1 | Python `lzma.FORMAT_ALONE`，`dict_size=8 MiB, preset=6`（与 NSIS `SetCompressor /SOLID lzma` 的 LZMA1 字典量级一致） | **41,765,845 B = 39.83 MiB**（41.77 MB 十进制） | 33.2%（缩小 66.8%） | 105.3 s（NSIS 原生 C++ 编码器通常快于 Python 单流封装开销，约几十秒） |

交叉验证：官方 LGPL 资产 zip 包含 120 MB DLL + `libmpv.dll.a` + 5 个头文件 + `LICENSE.LGPL` + 两个 jar 合计 **56.28 MB** 压缩包，与我们单独压缩 DLL 得到的 54.75 MB（十进制）高度一致，说明数字可靠。

对现有产物体积的具体增量估算：

| 产物 | 当前实测大小（v1.0.6） | 加入 `libmpv-2.dll` 后预估 | 说明 |
|---|---|---|---|
| 便携 zip `EnglishShadow-portable-win64.zip` | **174.06 MiB** | **约 226.3 MiB**（+52.21 MiB，约 +54.75 MB 十进制；若便携说明与许可证文件再加几十 KB 可忽略） | 与初期“40–55MB 增量”预估吻合（ZIP Deflate 落在上限 52.2 MiB） |
| NSIS 安装包 `EnglishShadow-Setup-<ver>-win64.exe` | **121.9 MiB**（`EnglishShadow.nsi:37` 为 `SetCompressor /SOLID lzma`） | **约 161–164 MiB**（增量 **+40~42 MiB**，约 42–44 MB 十进制） | `/SOLID` 连续压缩共享 8MB 字典，跨文件冗余（如代码库字符串/指令模式与现有文件重叠）还会带来少量额外压缩收益 |
| 安装后磁盘占用增量 | — | **+120.0 MiB**（`libmpv-2.dll` 119.95 MiB + 许可证文本约几十 KB） | NSIS 的 `${GetSize}` `EstimatedSize`（`EnglishShadow.nsi:212-213`）会自动按实际目录大小写入注册表 |

构建耗时：便携 `make_zip()` 增加约 7 秒；NSIS solid LZMA 压缩 120 MB 新二进制预计增加 30–90 秒安装包编译时间（本机环境，一次性成本）。

### 4.2 NSIS 与 Python 打包/验证脚本的具体修改点清单

以下均为**建议修改点**（本报告不代改这些文件）：

#### (A) `scripts/build_portable_package.py`

1. **`copy_runtime_files_and_ai()`（第 134–149 行附近，紧接复制 `EnglishShadow.exe` 之后）新增复制 `libmpv-2.dll` 逻辑**：
   - 源路径建议集中定义常量 `LIBMPV_DLL_SRC = os.path.join(WORKSPACE, '.libmpv-runtime', 'official-lgpl-v0.42.0', 'libmpv-2.dll')`（或支持命令行参数 `--libmpv-dll` 指定，默认指向该官方校验目录）；
   - 复制前断言源文件存在，并**校验 SHA-256 等于 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`**（或在 release 流程中读取固定哈希配置），防止误打包 GPL 版同名 DLL（GPL 版与 LGPL 版文件名都是 `libmpv-2.dll`！这是最关键的防呆点——官方 GPL zip 里也叫 `libmpv-2.dll`！）。
   - 目标路径：`dst_mpv = os.path.join(PKG_DIR, 'libmpv-2.dll')`，`shutil.copy2(src, dst_mpv)`。**不要复制** `libmpv.dll.a`、`include/`、两个 `libbluray-*.jar`。
   - 防呆校验建议同时做轻量 PE/字符串或属性校验（例如确认打包来源为 `official-lgpl` 固定哈希），或者更稳妥地在构建后验证脚本里通过 `mpv_get_property_string('mpv-configuration')` 断言含 `-Dgpl=false`、不含 `-Dgpl=true`。
2. **`README-便携版说明.txt` 生成模板（第 188–212 行）**：
   - 目录结构说明在 `ffmpeg/` 下方新增一行 `- libmpv-2.dll           libmpv 视频播放引擎共享库（LGPL-3.0-or-later 整体构建，原样官方未修改，可替换）`；
   - 许可与分发说明段落**保留现有 GPL-3.0 FFmpeg CLI 的两条原样内容**，再追加一条：`libmpv-2.dll 为 LGPL-3.0-or-later 原样二进制（上游 -Dgpl=false），仅作播放解码；许可证全文见 licenses/LGPL-3.0.txt 与 licenses/LGPL-2.1.txt，源码获取承诺与用户替换权利见 licenses/LIBMPV-SOURCE-AND-BUILD.txt。`
3. **`make_zip()`（第 216–238 行）**：无需改代码——它遍历整个 `PKG_DIR` 所有文件，放在 `PKG_DIR` 根目录的 `libmpv-2.dll` 会自动写入 zip（位置为 `EnglishShadow/libmpv-2.dll`）。`verify_app()` 无需改路径（若加入播放器自检，可在该脚本新增 Tauri `mpv` 状态 invoke 断言，但注意 `verify_app` 当前 `--disable-gpu` 下测 libmpv 画面需留意软件渲染路径）。

#### (B) `scripts/installer/EnglishShadow.nsi`

1. **文件头注释（第 3 行）**：安装内容说明补充 `+ libmpv-2.dll`（纯注释）。
2. **`CleanLegacyProgramFiles`（第 126–136 行）**：在 `Delete "$INSTDIR\EnglishShadow.exe"` 下方新增：
   ```nsis
   Delete "$INSTDIR\libmpv-2.dll"
   ```
   - 放在 `CloseInstalledProcesses` 之后执行（脚本第 183–193 行顺序本来就是先 `Call CloseInstalledProcesses` 再 `Call CleanLegacyProgramFiles`，顺序正确）。
   - 为什么建议加这一行：虽然 `SetOverwrite on` + `File /r` 会用新版本覆盖同名 DLL，但显式 `Delete` 能保证当某次升级包不包含或更名该 DLL 时不会残留旧版（尤其防止用户替换过的自定义 `libmpv-2.dll` 或半损坏旧 DLL 残留）；卸载段第 253 行已有 `RMDir /r "$INSTDIR"`，无需再加单独卸载删除行（也可在卸载段 `Delete "$INSTDIR\libmpv-2.dll"` 作为无害显式冗余，但 `RMDir /r` 已足够）。
   - **不需要**新建 `mpv/` 子目录配合 `RMDir /r`——单文件放 `$INSTDIR` 根目录加载最稳，卸载由 `RMDir /r "$INSTDIR"` 全清。
3. **打包脚本 `build_installer.py`**：
   - 第 45 行前置检查循环中把 `os.path.join(STAGE_DIR, 'libmpv-2.dll')` 加进必查文件元组（缺 DLL 直接提前报错，不要等到 NSIS 打完才发现）；若希望更早拦截在 `build_portable_package.py` 报错亦可，两处都加更稳。
   - 第 82 行 `info['bundledResources']` 列表中增加 `'libmpv-2.dll (official LGPL v0.42.0, playback engine)'`，让 `installer-package-info.json` 证据文件同步反映新组件。

#### (C) `scripts/verify_installer.py`

1. **第 101–108 行 `files` 字典**：新增 `'libmpvDll': os.path.join(install_dir, 'libmpv-2.dll')`（它会被 `all(result['files'].values())` 自动纳入总通过判定，第 242 行）。
2. **`licenseContentChecks`（第 109–115 行）**：新增：
   - `lgpl3LicenseTextPresent`：`licenses/LGPL-3.0.txt` 存在且大小 > 7000 B；
   - `lgpl2LicenseTextPresent`：`licenses/LGPL-2.1.txt` 存在且大小 > 25000 B；
   - `libmpvSourceInfoMatchesCommitAndSha`：`licenses/LIBMPV-SOURCE-AND-BUILD.txt` 同时包含 `b0841e8c4d156b8403dc1876c4cbd9011eb583f3`、`baa68e68b34e2de912eb7e94342cebd2545f05ed` 和 DLL SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`。
3. 安装目录内 `libmpv-2.dll` 哈希断言：安装后计算 `install_dir/libmpv-2.dll` 的 SHA-256 应等于官方校验值（或等于 staging 目录内 DLL 的 SHA-256），证明安装过程未篡改且未误装 GPL 版。
4. 卸载断言（第 224–233 行）已有 `installDirRemoved` 检查（整个安装目录消失）与 `leftover` 列表；可在 `leftover` 为空断言中明确注明包含 `libmpv-2.dll` 无残留。
5. 顺带安全提醒：`verify_installer.py` 第 58 行起的清理会删桌面/开始菜单快捷方式及 HKCU 卸载注册表项再恢复（若用户机器装有正式版会被动覆盖），测试期间应避免与主 Agent 或其他人的安装器测试并行跑同一个脚本；本报告建议新增测试都使用独立临时目录并复用隔离 `LOCALAPPDATA`。

#### (D) `scripts/verify_installer_upgrade.py`

1. **旧版残留与覆盖测试（第 115–134 行）**：
   - 在预置旧版残留块中额外写入一个假的旧 `libmpv-2.dll`（例如先放 `b'old-mpv-dll-sentinel'` 字节到 `install_dir/libmpv-2.dll` 或放小体积占位文件？注意 `CloseInstalledProcesses` 之后安装器会覆盖它——放任意字节文件即可测试覆盖替换能力，不影响首装已运行的 app，因为第 115 行步骤发生在 app 尚未启动的第 2 阶段）；
   - 第 2 次覆盖安装（`r2`）后断言：`libmpv-2.dll` 的字节哈希等于本次 staging 新 DLL 的真实哈希（证明假旧 DLL 被正确替换）。
2. 保留现有 `U4` 对未知根文件 `legacy_user_file.dat` 不被误删的断言——这也验证 `CleanLegacyProgramFiles` 只删显式列出的文件、不会粗暴删除整个 `$INSTDIR` 根目录用户文件。
3. 卸载步骤 `U9`（第 194–197 行）已断言 `installDir` 完全移除，自动覆盖 `libmpv-2.dll` 卸载清理；可额外在 detail 字段记录 `libmpv-2.dll` 在卸载前存在。
4. 可仿照 `U6–U8` 增加“应用内已加载 libmpv（若有常驻 mpv 实例）时覆盖安装”的场景：只要 `CloseInstalledProcesses` 按可执行路径精确结束主进程，`libmpv-2.dll` 的内存映射句柄随进程退出释放，文件即可覆盖（本机测试时确认不需要重启资源管理器或机器）。

#### (E) `scripts/verify_mp4_packaging_v106.py`（下一轮对应新版本脚本）

- 第 73–75 行当前强依赖 `document.getElementById('es-video-main')` 的 `readyState >= 2 && videoWidth > 0`——迁移到 libmpv 后这段判据必须改为新的播放器就绪信号（详见 §6 测试断言改造建议）。
- 第 51–56 行已有清除 `ES_FFMPEG_DIR` 等环境变量并设独立 `LOCALAPPDATA` 的做法，值得新测试沿用。
- 注意该脚本第 188–209 行 `localUpgrade` 会**直接对本机真实安装目录执行静默覆盖安装**（虽然数据在隔离目录验证，但安装动作作用于 `%LOCALAPPDATA%\Programs\EnglishShadow`）。下一轮建议把“本机正式安装版升级”与“临时隔离目录安装”拆开执行，或在主 Agent 明确协调窗口下再做真实升级。

---

### 4.3 原生崩溃风险分析与进程内 vs 辅助进程权衡

#### 风险本质

- `libmpv-2.dll` 包含 C/C++ 解码器（FFmpeg 上百种 demuxer/decoder）、LuaJIT（JIT 生成机器码）、MuJS、shaderc、libarchive、libbluray、libplacebo 等大量原生代码。面对畸形媒体文件、第三方 GPU 驱动 D3D11/Vulkan bug、Lua 脚本或并发销毁时序问题，可能发生：
  1. **访问违例（SEH `0xC0000005`）/栈溢出（`0xC00000FD`）/堆损坏（fast-fail `0xC0000409`）**：属于硬件异常或系统强制终止，**直接终止宿主 `EnglishShadow.exe` 整个进程**。WebView2 窗口立即消失，用户未保存的字幕编辑/播放状态丢失。
  2. **C/C++ 内部调用 `abort()` / glibc/MinGW 断言失败**：同样绕过 Rust panic 机制直接终止进程。
  3. **Rust `panic` 跨 FFI 边界**：在 Rust 侧 extern "C" 回调（如 `mpv_render` update 回调、log callback）中若发生未捕获 Rust panic 并 unwind 穿过 C 栈帧，属于未定义行为/abort（Rust 1.81+ extern "C" 默认 `panic=abort`）。必须**在每个 extern "C" 回调入口用 `std::panic::catch_unwind`（配合 `AssertUnwindSafe`）包裹业务闭包**，确保 panic 绝不跨 FFI 传播。
- **`catch_unwind` 的局限**：只能捕获 Rust 代码自身的 panic，**无法捕获** C/C++ 内部的 SEH 访问违例、`abort()` 或栈溢出。也不要尝试用 Windows SEH 包装“带病继续运行”——原生堆/解码器状态已损坏时继续运行比崩溃更危险（可能静默产出错误文件或二次崩溃）。

#### 进程内封装缓释（第一阶段必做）

1. **独立 `src-tauri/src/mpv_player.rs`（`MpvPlayerService`）模块隔离**：
   - 所有 `libmpv` FFI 类型与 `unsafe` 集中在该模块，向上暴露纯安全 Rust API / Tauri commands（如 `mpv_load_file`, `mpv_set_paused`, `mpv_seek`, `mpv_set_track`, `mpv_set_hwdec`, `mpv_get_state`, `mpv_destroy`），禁止把裸指针跨模块传递。
2. **专用单播放器工作线程 + 串行命令通道**：
   - libmpv client API 文档（`client.h:87-95`）建议事件循环线程及时读取事件队列，否则事件队列拥塞会导致内部锁阻塞；不要从 Tauri 的多个并发 async command 线程无锁并发乱序调用同一个 `mpv_handle`。
   - 架构：启动一个专用 `mpv-player-worker` OS 线程，持有 `mpv_handle`，内部通过 `mpsc` 接收命令；耗时控制优先用 **`mpv_command_async` / `mpv_set_property_async`** 或非阻塞 `mpv_command_node`，并单独跑一个事件分发循环（或同线程 `mpv_wait_event(timeout=0.05)` 轮询命令+事件，注意**事件指针只在下次 `mpv_wait_event` 前有效**——`client.h:1714`，读到 `mpv_event` 后必须立即复制所需字段到自有结构体再入队转发前端，严禁把事件指针存起来跨循环使用）。
   - 对 `seek` 使用精确模式但限流（拖拽进度条时每 50ms 合并一次 seek，防 FFmpeg/mpv seek 队列堆积导致滞后几秒）。
3. **严格销毁顺序（关键，违反必 UB）**：
   - 若使用 render API（`mpv_render_*`）：`render.h:123-124` 明确写了 **“You must free the context with `mpv_render_context_free()` before the mpv core is destroyed. If this doesn't happen, undefined behavior will result.”** 顺序：先停止向渲染上下文发帧并释放所有正在渲染的纹理/FBO 引用 → `mpv_render_context_free()` → 停止/关闭文件 `stop` → `mpv_terminate_destroy()`（或异步 `quit` 后等 `MPV_EVENT_SHUTDOWN` 再 `mpv_terminate_destroy`/`mpv_destroy`，见 `client.h:515-542`）→ 最后销毁原生窗口 HWND（如果是自己创建的 `wid` 容器）。
   - 若使用 `wid` 原生窗口句柄嵌入：`wid` 必须在 `mpv_initialize` **之前**通过 `mpv_set_option_string`/`mpv_set_property_string` 以十进制字符串设置（`client.h` 关于 `wid` 说明）。`mpv_terminate_destroy()` 会等待内部核心线程退出（**会阻塞**），所以**绝不能在 Windows 主 UI 线程或 Tauri `RunEvent::ExitRequested` 主线程闭包里做无超时的同步长等**——放在 `mpv-player-worker` 线程执行并配合应用退出流程（给 UI 一个短暂关闭遮罩，超时再强制退出进程）。
   - `Drop` 幂等保护：Rust 侧用一个 `AtomicBool` 标记 handle 已销毁，避免 Tauri command 手动关闭和 `Drop` 重复调用 `mpv_terminate_destroy`（`client.h` 虽允许部分重复 detach 语义，但应用层保证只销毁一次最简单可靠）。
4. **参数与句柄安全**：Tauri command 入参校验（seek 时间非负且有限 finite，音轨 ID 来自当前 `track-list`；路径存在且为普通文件）；Windows 下 `HWND` 必须是属于本进程且仍 `IsWindow` 有效的窗口句柄。
5. **崩溃可观测性与现场留存**：开启 mpv `log` 消息回调或 `request_log_messages`（注意 log callback 线程里严禁做重活/分配大对象/回调 mpv API，复制字符串立即返回）；应用崩溃前 breadcrumbs 写日志；在 Windows 设置 WER LocalDumps 或接入轻量 minidump 捕获（可选），便于定位 native crash 是驱动问题还是 libmpv 调用时序问题。

#### 进程内 vs 独立辅助进程 IPC 对比与明确建议

| 方案 | 优点 | 缺点 / 复杂度 | 崩溃隔离 |
|---|---|---|---|
| **进程内动态库 + `MpvPlayerService` 专用线程**（本报告首版推荐） | 无 IPC 协议开发量；命令/属性延迟微秒级；字幕/片段时间轴（`time-pos`、property 事件）与现有 Rust store/前端 store 同步最直接；渲染无论是 `wid` 子 HWND 还是 render API 同进程互操作都简单；打包只多一个 DLL | libmpv 原生 crash 会带走整个主进程；需要严格线程模型与销毁纪律 | **无**（靠封装纪律、超时控制和测试矩阵把 native crash 压到 0） |
| **独立辅助进程 IPC**（例如同 exe 加 `--mpv-host` 子命令模式或独立小 exe sidecar，通过 named pipe / localhost WebSocket / stdin-stdout JSON 通信） | libmpv 崩溃只死辅助进程，主 UI/字幕编辑/项目状态存活，可弹“播放器异常已重启，正在从 12:34 恢复”并从最近 `time-pos` 自动恢复；也可单独测试替换用户的 `libmpv-2.dll` | ① 需要设计请求/响应/事件双向协议与重连状态机；② 进度条/音轨/字幕当前句等高频事件 IPC 抖动与序列化开销；③ 若用 `wid` 窗口跨进程嵌入，还涉及跨进程窗口父子关系/消息转发（Windows 跨进程 `SetParent` 有焦点和输入队列副作用）或独立置顶无边框 owned window 跟随移动/最小化；若走帧回调渲染，跨进程传帧带宽/延迟更复杂；④ 打包脚本与安装器还要多管理一个可执行文件及进程关闭逻辑（NSIS `CloseInstalledProcesses` 按 `$INSTDIR` 路径前缀查杀已能覆盖同目录 sidecar，这点现有脚本可复用） | **有**（真正的进程边界隔离） |

**明确建议**：

- **首版采用进程内 `MpvPlayerService`（专用线程 + 异步命令 + 事件复制转发 + 严格销毁顺序）**。理由：English Shadow 的核心是“原声/分离人声/个人录音/字幕时间轴与画面毫秒级对齐”，进程内属性与时间戳同步链路最短，引入 IPC 画面/时钟跨进程同步会显著放大学习片段循环（`C` 标记、片段终点自动暂停、切原人声/录音轨）的同步 bug 风险；首版迭代周期内做进程隔离渲染+时钟同步的复杂度高于收益。
- **触发升级为独立辅助进程的明确条件**：① 在测试 A–E 或日常使用中捕获到任何**非零 `libmpv` native crash（WER/进程异常退出码非 0）且 3 个工作日内未定位根治**；② 后续决定开放用户自定义 mpv Lua/JS 脚本或播放来源不可信的社区混流文件。届时可以复用 `MpvPlayerService` 的安全 API 边界，只把底层 transport 从函数调用换为本地 IPC，前端接口不变（这是先把 `MpvPlayerService` 做成干净 facade 的最大架构红利）。

#### 渲染嵌入方式附带提醒（与 GUI 测试、D 测试强相关）

- **`wid` 原生窗口子句柄嵌入**：实现最快、D3D11 硬件渲染与 HDR/色彩由 mpv 自己处理、不需要 WebGL 帧拷贝；但 Windows HWND 有 **airspace（空域遮挡）** 问题——原生 HWND 显示在 WebView2 之上时，HTML 里的播放进度浮层、字幕 DOM、右键菜单、下拉框、模态弹窗都会被原生视频画面盖住（除非字幕/OSC 交由 mpv 内部渲染，浮层在原生窗口区域外布局，或者不用子 HWND 而用独立 owned popup 窗口并在窗口/布局变化时同步坐标）。如果做全屏/拖拽分栏测试 D，发现 HTML 控件被盖住，根因就是 airspace，不是 libmpv 播放失败。
- **mpv render API（`render_d3d11.h` / `render_gl.h`）→ WebGL `<canvas>` / 交换纹理**：视频渲染为 WebView 内一个 DOM 元素，HTML 字幕、悬浮按钮、拖拽分栏、全屏 CSS 都能天然叠加在画面上，`cdp.shot()` 截图也能直接截到画面（`wid` 原生 HWND 时 WebView 的 CDP `Page.captureScreenshot` **截不到原生子 HWND 视频画面**，只能用 Win32 `ImageGrab.grab(bbox=...)` 截屏幕区域！这一点会直接决定测试脚本的截图方式）。D3D11 后端头文件 `render_d3d11.h` 是本版 mpv 0.42 自带的（`MPV_RENDER_API_TYPE_D3D11`），但需要应用侧提供 `ID3D11Device` 与 FBO 纹理并通过 DXGI swapchain 呈现——若前端是 WebGL 则 OpenGL/ANGLE 或共享句柄集成成本更高。测试 D 的断言和截图工具需按主 Agent 最终选择的渲染路径选择对应方案（报告中已同时给出两种验证手段）。

---

## 5. libmpv 可观测指标实测（属性名、硬解、丢帧、GPU 利用率）

### 5.1 `mpv_get_property_string` 属性可读性实测表

全部在当前 DLL（`mpv v0.42.0`）上通过 `mpv_initialize` 后的 handle 实测（先 `vo=null, ao=null, hwdec=no` 测试未加载态，再 `loadfile` S01E01 播放约 4s 测试播放态）：

| 属性名 | 未加载文件时返回 | 播放 HEVC Main10 4s 后实测返回 | 结论与用法 |
|---|---|---|---|
| `mpv-version` | `"mpv v0.42.0"` | `"mpv v0.42.0"` | 可用，版本自证 |
| `ffmpeg-version` | `"git-2026-11-04-baa68e6"` | 同左 | 可用 |
| `mpv-configuration` | 完整 meson 参数（含 `-Dgpl=false`） | 同左 | **强烈推荐用于启动自检/测试断言**：读取该字符串断言包含 `-Dgpl=false` 且不含 `-Dgpl=true`，一眼区分是否误装 GPL DLL |
| `libplacebo-version` | `"v7.387.0"` | 同左 | 可用 |
| `libass-version` | `"24137728"` | — | 可用（数值字符串） |
| `subrandr-version` | `"1.4.0"` | — | 可用 |
| `hwdec-current` | `None`（NULL） | `hwdec=no` 时为 `"no"`；设 `hwdec=d3d11va-copy` 后为 **`"d3d11va-copy"`** | **硬解判据权威字段**。注意未加载文件前为 NULL，判断硬解必须在 `loadfile` 且解码开始后读取；字符串 `"no"` 表示纯软件解码，非 `"no"` 即当前激活硬解（如 `d3d11va`、`d3d11va-copy`、`nvdec`、`vaapi` 等） |
| `hwdec` / `options/hwdec` | `"no"` / `"no"` | 用户配置值 | 表示请求的配置，不等于实际生效值；生效值看 `hwdec-current` |
| `decoder-frame-drop-count` | `None`（未解码前 NULL） | **`"0"`** | **解码器丢帧计数**（解码端跟不上时增加），字符串整数，每次读取转 u64 后与基准值求 delta |
| `frame-drop-count` | `None`（未加载前 NULL） | **`"0"`** | **输出端丢帧计数**（显示/呈现侧丢帧），字符串整数 |
| `dropped-frames-consecutive` | `None` | **`None`**（DLL 字符串中也不存在该属性名） | **本版不存在该属性，测试脚本不要用它** |
| `decoder-frame-count` | `None` | **`None`**（DLL 字符串中不存在） | **本版不存在该属性**。帧数统计改用 `container-fps` 或 `estimated-frame-count` / `estimated-frame-number`（建议测试前在目标构建上探测存在性），或按 `duration × container-fps` 估算期望帧数；帧时间推进用 `time-pos` 与 `video-frame-info/picture-type` 配合验证 |
| `video-frame-info/picture-type` | `None` | **`"B"`** | 可用（`I`/`P`/`B` 等），可作为解码帧真实更新的辅助信号（相邻采样 picture-type 会变化） |
| `video-params/codec` | `None` | **`None`**（该键名在本版 `video-params` 节点下不存在） | 不要使用；编码器名称用 **`video-codec`**（实测返回 `"H.265 / HEVC (High Efficiency Video Coding)"`）或 `video-params`（JSON 对象字符串） |
| `video-params/pixelformat` | `None` | 软解 `"yuv420p10"`；`d3d11va-copy` 硬解为 **`"p010"`** | 可用，10-bit 输出像素格式验证（注意字符串是 `yuv420p10` 不是 `yuv420p10le`） |
| `video-codec` / `audio-codec` | `None` | `"H.265 / HEVC..."` / `"AAC (Advanced Audio Coding)"` | 可用（人类可读字符串，适合做非空断言） |
| `time-pos` / `duration` | `None` / `None` | `"3.920583"` / `"3185.182000"` | 播放进度与总时长（秒，double 字符串） |
| `pause` / `core-idle` / `paused-for-cache` | `"no"` / — / — | `"no"` / `"no"` / `"no"` | 可用，区分用户暂停与缓冲卡顿（`paused-for-cache=yes` 是网络/IO 缓冲，不算解码丢帧） |
| `track-list` | `"[]"` | JSON 数组字符串（音轨/字幕轨列表） | 切音轨、检查流数可用（也可读 `track-list/N/...`） |
| `demuxer-cache-state` | — | JSON 字符串（含 `cache-duration`、`underrun`、`idle`、`eof` 等） | 卡顿时诊断用（区分 IO 缓存不足与 CPU/GPU 解码慢） |

> 编程建议：Rust 侧读取数值丢帧属性优先用 `mpv_get_property` + `MPV_FORMAT_INT64`（返回 int64），不存在/未激活时返回 mpv 错误码（`MPV_ERROR_PROPERTY_UNAVAILABLE` 等）而非字符串 NULL 解析；字符串方式则在 `None`/NULL 时按“尚未开始解码，计 0”处理，**不要把 NULL 当成读取失败 panic**。测试断言前对可选属性做能力探测（读到非 NULL 才纳入断言），避免把“该属性未实现”误判成“产品 bug”。

**建议的硬解/丢帧验收指标（写入报告 JSON）**：

- `hwdec_current` 采样到非 `"no"` 的比例（若硬件与驱动支持该编码硬解，HEVC Main10 在本机应出现 `d3d11va` 或 `d3d11va-copy`）；若测试软件解码兜底路径，需显式声明本轮测试的是 `hwdec=no`。
- `decoder_drop_delta = 结束 decoder-frame-drop-count - 基准 decoder-frame-drop-count`（每次 `loadfile` 后先清零基准或记录起始值，跨 seek 分开统计，因为 seek 跳帧/重新初始化解码器可能产生少量丢帧计数变化）。
- `output_drop_delta` 同理。验收参考阈值（正常 1080p23.976 HEVC Main10 在本机性能下应远好于阈值）：无 seek 稳态区间 `decoder_drop_delta == 0` 为优，通用门槛 `< 0.1% × 期望解码帧数`；同时全程 `time-pos` 平均推进速率与 `speed` 设置一致（正常 1.0x 下 10s 墙钟推进 `9.5~10.5s`）。

### 5.2 GPU 解码利用率实测（PDH 可读性 + AMD 实例命名坑）

本机显卡：**AMD Radeon 780M Graphics**（驱动 `32.0.31033.4002`），另有系统声音设备 Realtek / AMD High Definition Audio（供参考环境）。

**PowerShell 方式测试**：

- 执行 `Get-Counter '\GPU Engine(*engtype_VideoDecode*)\Utilization Percentage' -SampleInterval 1 -MaxSamples 2`：命令本身**成功**（不报错，耗时约 **1.85s**），但返回的 `CounterSamples.Count = 0`。
- 执行不带过滤的 `Get-Counter '\GPU Engine(*)\Utilization Percentage'`：**成功返回 724 个样本实例**。
- 检查所有实例的 `engtype_` 名称，实际存在的是：`3d`、`compute 0`、`compute 1`、`copy`、`high priority 3d`、`high priority compute`、`security 1`、`timer 0`、**`video codec 0`**、`video jpeg 0`。
- **根因**：这台 AMD 显卡的硬件解码引擎在 Windows PDH 里的实例后缀叫 `engtype_Video Codec 0`（或大小写 `Video Codec 0`），**没有叫 `engtype_VideoDecode` 的实例**！因此按 `*engtype_VideoDecode*` 过滤永远拿到 0 样本，不能据此写“GPU 不支持/计数器不可用”。不同厂商/驱动下引擎名可能是 `VideoDecode` 或 `Video Codec 0`/`Video Codec`，所以正确做法是**枚举全部 GPU Engine 后按引擎名包含 `video` 且排除 `jpeg`/`copy` 来匹配**，并叠加本进程 `pid_<PID>_` 前缀过滤。

**推荐生产/测试采集方式：Python 纯标准库 `ctypes` 直接调 `pdh.dll`（无 PowerShell 子进程开销、无英文本地化路径问题、可每 0.5–1s 高频采样）**。

已在实测中验证可用：播放 `S01E01` 并设置 `hwdec=d3d11va-copy`、4 倍速（`speed 4.0`）制造解码压力时，本进程 `pid_<PID>_..._engtype_Video Codec 0` 利用率稳定在 **24.73%–31.52%**（`3D` 引擎约 9.3%–14.6%）。以下是实测通过的完整可复用采集类核心代码（注意 `PdhExpandWildCardPathW` 不接受英文未本地化路径会报错，所以**直接用 `PdhAddEnglishCounterW` 加英文通配路径 `\GPU Engine(*)\Utilization Percentage`**，PDH 内部会自动处理本地化与动态新实例）：

```python
import ctypes, ctypes.wintypes as wt, time

class _ITEM(ctypes.Structure):
    # PDH_FMT_COUNTERVALUE_ITEM_W：szName(8B) + CStatus(4B) + pad(4B) + double(8B)，x64 sizeof == 24
    _fields_ = [('szName', ctypes.c_void_p), ('CStatus', wt.DWORD), ('_pad', wt.DWORD), ('value', ctypes.c_double)]
assert ctypes.sizeof(_ITEM) == 24

class GpuVideoDecodeSampler:
    PDH_FMT_DOUBLE = 0x00000200
    def __init__(self, pid: int):
        self.pid = pid
        self.pdh = ctypes.WinDLL('pdh')
        p = self.pdh
        p.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        p.PdhOpenQueryW.restype = wt.DWORD
        p.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        p.PdhAddEnglishCounterW.restype = wt.DWORD
        p.PdhCollectQueryData.argtypes = [ctypes.c_void_p]; p.PdhCollectQueryData.restype = wt.DWORD
        p.PdhCloseQuery.argtypes = [ctypes.c_void_p]; p.PdhCloseQuery.restype = wt.DWORD
        p.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
        p.PdhGetFormattedCounterArrayW.restype = wt.DWORD

        self.q = ctypes.c_void_p()
        assert p.PdhOpenQueryW(None, 0, ctypes.byref(self.q)) == 0
        self.h = ctypes.c_void_p()
        rc = p.PdhAddEnglishCounterW(self.q, r'\GPU Engine(*)\Utilization Percentage', None, ctypes.byref(self.h))
        assert rc == 0, f'PdhAddEnglishCounterW rc={hex(rc)}'
        p.PdhCollectQueryData(self.q)  # 预热一次

    def sample(self) -> dict:
        p = self.pdh
        p.PdhCollectQueryData(self.q)
        size = wt.DWORD(0); n = wt.DWORD(0)
        p.PdhGetFormattedCounterArrayW(self.h, self.PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(n), None)
        by_engine = {}
        if n.value and size.value:
            buf = ctypes.create_string_buffer(size.value + 128)
            rc = p.PdhGetFormattedCounterArrayW(self.h, self.PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(n), buf)
            if rc == 0:
                arr = ctypes.cast(buf, ctypes.POINTER(_ITEM))
                prefix = f'pid_{self.pid}_'
                for i in range(n.value):
                    if not arr[i].szName:
                        continue
                    name = ctypes.wstring_at(arr[i].szName)  # 必须用 wstring_at，string_at 会在 UTF-16 首字节 NUL 截断！
                    if prefix not in name:
                        continue
                    eng = name.split('_engtype_')[-1].lower() if '_engtype_' in name else ''
                    # 匹配 Video Codec 0 或 VideoDecode，排除 video jpeg
                    if 'video' in eng and 'jpeg' not in eng:
                        by_engine[eng] = by_engine.get(eng, 0.0) + float(arr[i].value)
        return {'t': round(time.time(), 3), 'engines': {k: round(v, 2) for k, v in by_engine.items()},
                'max_pct': round(max(by_engine.values()), 2) if by_engine else 0.0,
                'any_active': any(v > 0.5 for v in by_engine.values())}

    def close(self):
        self.pdh.PdhCloseQuery(self.q)
```

补充说明：

- 多进程汇总策略：libmpv 在**主进程内**解码时 GPU 计数器的 PID 就是主程序 `EnglishShadow.exe` 的 PID；如果最终改成辅助进程播放，则把 sampler 的 `pid` 设成辅助进程 PID（无需像 `measure_audio_peak` 那样把所有子进程 PID 并进去，按具体持有解码器的进程采样最准确）。
- 若 Windows 性能计数器服务异常，PDH 调用返回非 0：记录 `available=False` 和错误码，**不要因为 GPU 计数器采集失败而判整个播放测试失败**（GPU 利用率是观测指标，播放正确性仍以 `time-pos` 推进、画面非黑/非静态、音频峰值、丢帧数为准）。
- 注意 `PdhGetFormattedCounterArrayW` 第一次查询返回 `size` 需要分配的缓冲区字节数、`n` 是元素个数；二次填充 `buf` 时若实例数并发变化返回 `PDH_MORE_DATA`，下一轮采样自然恢复即可。

### 5.3 CPU、内存与音频峰值采集复用

- 现有 `scripts/e2e_mp4_compat_v106.py` 中可直接复用的工具：
  - `invoke(cdp, cmd, args, timeout)`（第 63 行）：Promise.race 包装的 Tauri invoke；
  - `measure_audio_peak(proc_pid, duration_sec)`（第 194–223 行）：通过 `pycaw` 遍历 `AudioUtilities.GetAllSessions()`，按主进程及其 `children(recursive=True)` PID 匹配 `IAudioMeterInformation.GetPeakValue()` 取窗口内最大峰值。libmpv 进程内播放时音频会话属于 `EnglishShadow.exe` 本身，所以该函数**原样可用**（`peakMax > 0.001` 证明有声输出）；若用独立辅助进程播放且是 `EnglishShadow.exe` 的子进程，`process_tree_pids` 也已覆盖。
  - `ResourceSampler`（第 230 行起）：每 `interval` 秒读取进程树 `cpu_times()` 总和与 `memory_info().rss` 总和，输出 `meanSystemCpuPct`、`peakRssMb`、`meanRssMb` 等。建议扩展其采样记录每点 `(t, rss_bytes, cpu_pct, handle_count, thread_count)` 原始数组落 JSON，方便算内存斜率（§6 Test E 给出公式）。

---

## 6. 自动化与质量验证方案（测试 A–E 与迁移清理）

### 6.0 通用前置、隔离原则与改造点

1. **测试环境隔离（绝不污染真实用户数据与模型）**：
   - 每个测试组（A–E 各自或合理分组）启动独立 `AppHarness` / `subprocess.Popen`，环境变量设置：
     - `LOCALAPPDATA = <临时根目录>/LocalAppData`（应用会把 Library、models、settings、logs 写到 `%LOCALAPPDATA%\EnglishShadow` 下，天然隔离——见 `verify_installer_upgrade.py:87-89` 和 `verify_mp4_packaging_v106.py:57-58` 已验证的模式）；
     - `WEBVIEW2_USER_DATA_FOLDER = <临时根目录>/WebView2UDF`；
     - `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 加 `--remote-debugging-port=<唯一端口> --remote-allow-origins=* --no-sandbox --disable-background-networking`（**不要加 `--disable-gpu`**，除非明确要测 WebView 软件合成；否则可能干扰前端渲染与全屏表现——libmpv 自身 GPU 渲染与 WebView `--disable-gpu` 相互独立，但为了排除变量建议不加 `--disable-gpu`）；
     - 清除 `ES_FFMPEG_DIR`、`ES_AI_DIR`、`PYTHONPATH`、`PYTHONHOME`、`VIRTUAL_ENV`；
     - 关闭用户 mpv 配置：主程序初始化 libmpv 时固定 `config=no`（本方案已要求）。
   - **模型注意**：上轮报告已指出 `large-v3` 模型在本机**未下载**（`verify_mp4_packaging_v106.py:215` 记录 `largeV3Ready` 未过）。因此测试 C 的“字幕”环节**不要强依赖 Whisper large-v3 全片转写 54 分钟视频**：首选方案是用 `import_subtitle_file` / `inspect_subtitle_file` + `commit_subtitle_import` 导入生成的确定性 SRT（或短样本跑已缓存模型的真实 ASR 后再测长片外部字幕），这样 100% 确定性、不触发数 GB 模型下载。同理 BandIt 分离：若隔离 `LOCALAPPDATA` 下没有 BandIt 模型，要么把本机已下载模型路径只读复制到临时 `LOCALAPPDATA`（不修改原文件，复制约 80 MB ONNX 很快），要么测试分离环节在含已缓存模型的隔离副本上执行；**绝不为了跑测试去改 `%LOCALAPPDATA%\EnglishShadow\models`**。
   - 磁盘空间基线：实测当前 C 盘剩余约 **15.6 GiB**。44 个 fixture 总体积很小（`fixtures/` 约 134 MB），S05E01 与 S01E01 各约 0.85 GiB（导入会复制进临时 Library，双片副本约 1.8 GiB），完全够用；但测试结束务必清理临时 `Library` 和导出文件。不要对 54 分钟全片做高码率重编码“全片导出”压力测试（会占数 GB 磁盘并耗时数十分钟）——**全片导出验证在短语音样本（如 `speech_hevc_main10.mp4`）上做**，长片只验证**短片段导出**（如 10–20 秒片段）。
2. **源文件只读保护与未篡改证明**：
   - 两个候选原文件路径存在性、流参数、大小、mtime、SHA-256 已在研究阶段实测，并在研究结束后**二次哈希复核完全一致**：

| 候选 | 绝对路径（注意 S05E01 旁边还有同名无扩展名文件夹，导入时必须用 `.mp4` 文件路径） | 大小（字节） | 时长 | 视频 / 音频 | mtime（本地） | SHA-256（测试前后必须一致） |
|---|---|---|---|---|---|---|
| S01E01 | `<USERPROFILE>\Downloads\Better.Call.Saul.S01E01.1080p.BluRay.x265-RARBG.mp4` | 888,656,558 | 3185.182 s（**53.09 min**，53 分 05.182 秒） | HEVC Main 10, 1920×1080, yuv420p10le, 24000/1001 (23.976fps) / AAC LC 48 kHz 6 ch | 2026-12-26 02:23:58.579961（epoch `1798223038.579961`） | `0907cd26331190d3c835b58e6f8f77441439dcc3bd26ef3361400ec46c91091e` |
| S05E01 | `<USERPROFILE>\Downloads\Better.Call.Saul.S05E01.1080p.BluRay.x265-RARBG.mp4` | 910,748,966 | 3265.353 s（**54.42 min**，54 分 25.353 秒） | 同上：HEVC Main 10 1080p23.976 / AAC LC 48 kHz 6 ch | 2026-12-26 02:25:20.797617（epoch `1798223120.7976167`） | `6ecb1ed892834ad59e8cea7b96ba9416792efdd921d0caf702b3689ce9c220a3` |

   - 每个测试 A 用例执行模板：
     ```python
     before = {'size': p.stat().st_size, 'mtime_ns': p.stat().st_mtime_ns, 'sha256': sha256_stream(p)}  # 实测 SHA-256 每文件约 1.06s，开销可忽略
     # ... 完整测试（只读导入、播放、seek、片段、导出到隔离 Library/exports）...
     after = {'size': p.stat().st_size, 'mtime_ns': p.stat().st_mtime_ns, 'sha256': sha256_stream(p)}
     assert before == after, f'源文件被修改: {before} != {after}'
     ```
   - 额外断言导入后项目目录内的源副本哈希与源文件一致（复用 `verify_mp4_packaging_v106.py:98` 的 `src_in_proj` 比较思路），且应用绝不回写 `Downloads` 原路径。
3. **播放器状态与诊断探针改造（测试脚本能否跑通的关键前提）**：
   - 现有脚本（如 `e2e_mp4_compat_v106.py:644-657` 的 `player_state()`、`verify_mp4_packaging_v106.py:73`）直接读 `#es-video-main` 这个 `<video>` 元素的 `currentTime/paused/readyState/videoWidth`。
   - libmpv 替换后建议前端保留统一的**诊断接口与状态桥接**（让测试改动最小）：
     - 新增全局诊断函数如 `window.__esMpvDiagnostics()`（或扩展/保留 `__esMediaCompatDiagnostics` 名称，返回统一字段 `projectId`、`currentTime`（项目时间）、`mediaTime`、`duration`、`paused`、`playMode`（full/clip）、`engine: 'libmpv'`、`sourceKind: 'original'`、`hwdecCurrent`、`decoderFrameDropCount`、`frameDropCount`、`videoWidth/videoHeight`（来自 mpv `video-params/w`/`video-params/h`）、`audioCodec`、`videoCodec`、`trackId` 等）。若沿用 `__esMediaCompatDiagnostics` 同名结构，旧断言迁移工作量最小。
     - 若 UI 播放按钮/快捷键（`#es-btn-play`、`Space`、`ArrowLeft/ArrowRight`、`C`、`V`、`Ctrl+M`、`#es-btn-fullscreen`）保持不变，测试脚本可直接复用 UI 操作层（`js_click`、`press_key`），只需把底层 `player_state(cdp)` 改为读上述诊断状态而不是 `<video>` DOM 属性。
     - 画面非黑/非冻结客观判据（不依赖 DOM 视频尺寸）：
       - 若画面在 WebView `<canvas>`：用 `cdp.shot(path)` 截 WebView 截图，再用 PIL `ImageStat.Stat(im).mean/var` 计算画面区域亮度方差与相邻帧像素差（PIL 已是 `es_e2e_lib.py` 现有依赖）；
       - 若画面是原生 `wid` HWND（在 WebView 外部）：用 `win32gui`/ctypes 找到 libmpv 子 HWND 的屏幕坐标矩形，调用 `PIL.ImageGrab.grab(bbox=(left, top, right, bottom))` 抓屏幕真实像素（**不要用 `cdp.shot`**，CDP 截不到 WebView 之上的原生 HWND），断言亮度方差 > 阈值、连续两次间隔 1s 截图存在帧间差异（或 seek 前后画面显著变化），且窗口 `IsWindow(hwnd)` 为真。
   - 鼠标与键盘真实输入复用 `es_e2e_lib.py`：`focus_app()`、`press_key(vk, ctrl=..., shift=...)`、`physical_click`、`drag_mouse`、`wheel_mouse`、`get_cursor_state()`/`os_cursor_showing()`。注意 `press_key` 发送的是 Win32 `keybd_event`，**测试前确保应用窗口 `SetForegroundWindow` 成功且无其他代理 A 的窗口抢占焦点**（这也是本轮严格禁止并发跑 GUI 测试的原因——下一轮跑 A–E 时须与其他窗口测试排他串行执行）。快捷键映射以 `design/shortcuts.default.json` 为准（已在上一轮核对）：
     - `Space`：`player.togglePlay` 播放/暂停；
     - `C`：`clip.mark` 设置学习片段起点（第 1 次）/终点（第 2 次，必须大于起点）/重新选取（第 3 次）；
     - `V`：`record.start` 开始准备倒计时（已选片段时 **5 秒倒计时** → 同时播放视频+麦克风录音 → 到片段终点自动停止；录音中再按 V 提前停止，倒计时中再按 V 取消）；
     - `Ctrl+ArrowUp` / `Ctrl+ArrowDown`：`track.prev` / `track.next` 循环切换人声音轨（原声 ↔ 个人录音）；
     - `ArrowLeft` / `ArrowRight`：短按 `seek.backward`/`seek.forward`（5 秒）；长按（阈值 300ms）2 倍速快退/快进；
     - `F` / `F11`：全屏（`F` 走应用 action，`F11` 在 `App.tsx` 单独监听），`Escape` 退出全屏；
     - `Ctrl+M`：`export.open` 打开导出弹窗（`#es-export-modal`，含 `#es-export-mode-full`、`#es-export-mode-clip`、`#es-export-clip-select`、`#es-btn-start-export`、`#es-btn-close-export-modal`）；
     - `S`：打开人声分离面板（`separate.run`）。

---

### 测试 A：54 分钟 HEVC Main10 AAC 6.1（6 声道）长片直接播放

**目标文件**：主用 **S05E01**（`3265.353s = 54.42 min`，最贴合“54 分钟”目标）；S01E01（`3185.182s = 53.09 min`）作为交叉回归样本（可在 B 或 A 结束后加跑开头+中段+结尾抽查，或对 S01E01 做一次完整短采样测试而不必再跑一遍 53 分钟——如实区分“全片连续实测”与“抽点实测”）。

**前置断言**：

1. 两个文件 `is_file()` 为 True（不要误传 S05E01 同名目录），记录测试前 `size / mtime_ns / SHA-256`。
2. `mpv-configuration` 含 `-Dgpl=false`；当前播放源 `sourceKind` 为 `'original'`（**原始文件直接播放，绝不经过转码代理**）。

**可执行步骤（默认连续真实 1.0x 播放全程，总墙钟约 55–56 分钟）**：

1. 通过 `invoke(cdp, 'import_video', {'srcPath': S05E01_PATH}, timeout=90)` 导入（或 UI 导入对话框 `submit_dialog_clean` 路径，UI 更真实但 `import_video` + `open_project_ui` 树项点击已被 `verify_mp4_packaging_v106.py` 验证稳定，二者结合：用 `import_video` 拿 `projectId` 再 `open_project_ui` 真实点击左侧资料库树项打开）。
2. 等待播放引擎就绪：轮询诊断接口直至 `engine == 'libmpv'`、`duration` 在 `3265.353 ± 1.0s` 内、已解码出非零宽高、视频非黑帧。
3. **验证未走代理**：`list_background_tasks`（`invoke(cdp, 'list_background_tasks', {'projectId': pid})`）返回的任务列表中 `kind` 不含 `'media_proxy'`；`ffmpeg.exe` 子进程未被拉起来转码播放代理（播放稳定后遍历 `psutil.Process(app_pid).children(recursive=True)`，无 `ffmpeg.exe` 进程；注意若后台有 AI 任务另算，本测试不开 AI 任务）。
4. **长片连续 1.0x 播放采样**：设置 `hwdec` 按产品默认（建议 `auto-safe` 或产品设置的硬解优先），从接近 0s 开始连续播放至片尾（约 54.4 分钟）。后台采样线程每 **5 秒**记录一次：
   - 墙钟 `t`、诊断 `currentTime`/`time-pos`、进度增量 delta（与 5s 间隔比值，稳态应在 `0.95–1.05`）、`hwdec-current`、`decoder-frame-drop-count`、`frame-drop-count`；
   - `ResourceSampler` 进程树 CPU 与 RSS（内存 GB 趋势也在这里顺手统计）；
   - 每 60s 用一次 `measure_audio_peak(app_pid, duration_sec=1.0)` 测系统音频会话峰值（注意 6 声道 AAC 被解码输出到立体声/多声道系统设备时 pycaw 会话电平正常 >0.001），**在测试前确认系统默认输出设备未被静音**（若测试机全局静音导致 `IAudioMeterInformation` 为 0，需如实标注系统静音原因，或检查会话 mute 状态并在报告中说明）；
   - 每 10s 检查画面非冻结（用对应渲染路径截图/哈希比对，允许暗场但整段 10s 完全逐字节相同才算冻结嫌疑，进一步复核）。
5. **中途抽点 seek（在结尾前完成，或安排在 15min 长稳测试之外）**：为不破坏“54 分钟连续不断播”主结论，把 seek 检查放到连续播放结束后（或单独开一轮 3 分钟 seek 抽查）：seek 到 10 分钟、25 分钟、45 分钟、53 分 30 秒处，验证 seek 后 3 秒内恢复播放、`time-pos` 跳到目标附近（误差 < 2s，精确 seek 模式默认精度高）、音频恢复有声、丢帧计数在 seek 后不持续暴增。最后若主播放停在了片尾前，可继续播完确认自然 `eof`/自动播放下一条或停止行为符合产品定义。
6. **导出联动检查（短片段）**：在长片里用 `C` 键标记一个 15 秒片段（起点 600s，终点 615s），做**片段导出**（不重编码 HEVC 流复制或快速编码按现有导出逻辑），确认导出文件生成、时长约 15s、不修改源文件。
7. **收尾断言**：
   - 源文件 `before == after`（size、mtime_ns、SHA-256 全部相等）；
   - 全程播放主进程未退出/重启（PID 不变）；
   - `decoder-frame-drop-count` 非 seek 稳态增量接近 0（门槛 `< 0.1%` 期望帧数；期望帧数约 `3265.353 * 24000/1001 ≈ 78,275` 帧，0.1% 约 78 帧——本机硬解下实测应接近 0）；
   - 平均播放速率在 `1.0 ± 0.01x`（排除用户暂停时间）；
   - 音频峰值抽查命中率 > 95%（有音频段峰值 > 0.001，若片头纯静默片段可剔除）。

**预计耗时**：连续 1.0x 全片 **约 55 分钟** + 导入/seek/短片段导出约 **4–8 分钟** ≈ **60–63 分钟**（串行独占窗口）。若主 Agent 时间预算不允许再跑一整集 53 分钟，可用“S05E01 连续 30 分钟 + 余下分段 2x/4x 播完”做降级，但必须在报告里明确标注**非全程 1x 连续实测**——推荐优先保 1.0x 全程，因为本测试的核心目的就是抓长片原生播放器内存泄漏、音频漂移与解码稳定性问题。

---

### 测试 B：多编码矩阵（复用上轮 44 样本）

**样本目录与清单实测确认仍在**：

- `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\fixtures\`：存在，含 **47 个 `.mp4`**；
- `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\extra_fixtures\`：存在，含 **2 个 `.mp4`**（`x_pcm_s16le_sowt_qtbrand.mp4`、`x_pcm_s24le_in24_qtbrand.mp4`）；
- `<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.mp4-compat-work\speech_fixtures\`：存在，含 **4 个 `.mp4`**（含 `speech_hevc_main10.mp4`）。

**44 样本精确组成**（直接复用 `e2e_mp4_compat_v106.py:806-834` 的 `load_matrix_cases()` 函数，不要自己手写 glob 过滤）：

- 函数逻辑：从 `docs/mp4-compat-research/fixtures-manifest-summary.json` 的 `cases_compact`（共 50 条）里取 `intent == 'playback'` 且 `fixture_valid_for_playback_matrix is True` 的样本，显式剔除纯音频无视频负样本 `p_audio_only_no_video`（剩 **42 个**有效播放正样本），再追加 `extra_fixtures/` 下 2 个 PCM-in-MP4 样本，合计 **44 个**。
- 上轮 `docs/mp4-compat-evidence/matrix-results.json` 结果基线：`total=44, passCount=44`（旧 HTML5 引擎下 `nativeCount=35, proxyFullCount=9`，9 个靠代理转码才播起来）。
- **新引擎期望对比**：libmpv 直接吃原始文件，目标 **44/44 直接播放成功且 `sourceKind='original'`、`engine='libmpv'`、无 `media_proxy` 任务**。若有个别极特殊封装/采样（如极冷门 tag）仍失败，如实记录具体 `id`、mpv `MPV_ERROR_*` 错误码与 mpv log，不得再用代理把数字“凑绿”。`p_audio_only_no_video` 仍放异常测试验证导入拒绝（或单独纯音频播放产品策略）与列表零残留。

**可执行流程**：

1. 每个样本：`invoke('import_video', {'srcPath': case['path']})` → `open_project_ui(cdp, pid)` → 轮询新诊断接口直到 libmpv 首帧就绪（超时 20s；旧 `wait_terminal_playback` 是等代理/native 两态，必须替换为新的 `wait_mpv_ready(cdp, pid, timeout=20)`）。
2. 对每样本执行约 **8–12 秒精简验证**：
   - 元数据一致：`duration` 与 manifest `duration` 误差 < 2%（或 ±0.25s）、宽高比/方向符合预期（含 `p_rotate_90_displaymatrix` 旋转样本的宽高方向）；
   - 无音轨样本（如 `p_no_audio_an`）不崩溃、正常播放画面；
   - 多音轨样本（`p_multi_audio_3tracks`）读取 `track-list` 音轨数正确，切音轨命令/下拉框 `#es-media-audio-stream-select`（若迁移后保留该 UI 或提供新音轨选择器）切换后 `aid` 变化且播放位置不回退；
   - 播放 2s 验证 `time-pos` 推进 > 1.0s；有音轨样本 `measure_audio_peak` 峰值 > 0.001（已知静音测试样本按 manifest 标记豁免）；画面像素非纯黑/非纯绿占位（H.264/H.265/AV1/VP9/MPEG4/HEVC Main10 等均可解）；
   - 记录 `hwdec-current`（允许软解的编码如 AV1 某些 profile 或 mpeg4 记录实际值即可，不强行要求所有编码都硬解）与丢帧增量；
   - 记录“直接播放成功，无转码代理”，断言 `list_background_tasks` 无 `media_proxy`；
   - 每测完一个样本切下一个项目（连续自动完成打开/切换，同时起到 44 次切项目的压力预演作用）。
3. 全矩阵耗时估算：导入复制 + 打开探测 + 10s 验证 ≈ 每样本 15–25s，44 个串行约 **12–18 分钟**（加上首尾环境清理约 **20 分钟**）。可同时产出旧基线对比表：旧 native 35/proxy 9 → 新 libmpv native 44/0（按实际实测填）。

---

### 测试 C：完整学习流程端到端

**样本选择**：使用 `.mp4-compat-work/speech_fixtures/speech_hevc_main10.mp4`（上轮核心流程使用的 315s Saul 英文台词 HEVC Main10 素材，长度 5 分钟左右，既包含英文语音、又避免 54 分钟长片拖慢 ASR/分离/导出耗时；在 libmpv 下直接原生播放无需代理）。测试全部在隔离临时 `LOCALAPPDATA` 下进行，复用 `scripts/mp4_core_flow.py` 和 `scripts/e2e_clip_export_p3.py` 已验证的辅助函数思路（`run_long_invoke`、`export_clip_via_ui`、`submit_dialog_clean`、`js_select`、`set_checkbox`），但把画面状态读取切到 libmpv 诊断桥接。

**前置准备（避免模型下载卡死测试）**：

- 字幕：准备一份覆盖该片段起止时间的确定性英文 SRT（例如取片段区间内的若干条 `0.5->2.4`、`2.6->5.4` 英文 cue，或预先用已缓存 `small`/`base` 模型对短样本识别一次后把 SRT 落盘到测试运行目录供后续重复跑），通过 `import_subtitle_file`（或 UI `#es-btn-import-subtitle` + `inspect_subtitle_file`/`commit_subtitle_import` 完整预览提交路径）导入并断言 `subtitleTracks` 新增 `imported` 轨且激活；`load_subtitle_track_doc` 读取 cue 数与文本匹配。
- 人声分离（若流程包含真实分离）：模型权重从本机已缓存位置**复制**到隔离 `LOCALAPPDATA` 对应模型目录（只读复制不改原件），再执行 `start_separation`（可切 10–30s 小段而不是整段 315s 以节省时间，`mp4_core_flow.py` 支持分离面板起止范围）；生成非空 stem WAV，且此时外部 `ffmpeg.exe` 子进程**被允许**出现（因为分离抽取音频本来就用原 GPL FFmpeg CLI——注意区分：禁止的是 `media_proxy` 播放转码，不是分离/导出用的 FFmpeg CLI）。

**完整步骤链（每一步记录前后 `time-pos`、playMode、音轨状态）**：

1. **导入与打开**：导入样本 → 资料库树项点击打开 → 断言 libmpv 直接播放原始文件（`sourceKind='original'`，无 `media_proxy` 任务），画面非黑，音频 `measure_audio_peak` 有声。
2. **字幕加载与切换**：导入外部 SRT（有 AI 轨时可切 `#es-sub-track-select` 或字幕轨下拉切换）→ 断言切字幕轨**播放时间变化 < 0.3s（不回跳）**、当前时刻字幕内容立即更新。
3. **播放原声（全片模式）**：默认 `full` 模式播放原声，验证 `paused=false` 且音频会话峰值 > 0.001。
4. **C 标记片段（物理按键）**：确保窗口前台焦点（`focus_app()` + `force_us_layout()` 避免中文输入法拦截字母快捷键），`press_key(ord('C'))` 打起点 → 播 6–10s → 再 `press_key(ord('C'))` 打终点 → 断言 `project.json` 生成 `clipId` 且 `start < end`（约 6–10s 区间），并进入学习片段模式（`#es-player-mode-pill` 的 `data-mode="clip"` 或 `#es-play-mode-badge` 状态为 clip）。
5. **C 片段循环与切音轨（原声 ↔ 原人声/分离轨）**：
   - 播放至片段终点验证**自动暂停/循环行为**符合片段模式定义（对照现有 `playModeModel` 预期：上轮逻辑在片段终点自动暂停，`auto_logs` 有 `到达片段终点自动暂停`）；
   - 切音轨：快捷键 `Ctrl+ArrowDown`（`VK_DOWN` vk `0x28` 配 `ctrl=True`）与 `Ctrl+ArrowUp`（`0x26`）循环切换人声音轨（或 UI 音轨切换），断言当前音轨标识变化且**片段模式与时间位置不串状态**；若有 BandIt 分离结果，分别切“原混合原声”“原人声 stem”“背景声”验证音频会话电平有无/差异（例如纯背景 stem 或 mute 策略下电平表现符合 `playModeModel`/`audioEngine` 语义——**重点提示架构适配点**：旧架构用 Web Audio/多个 `<audio>` 播放分离 stem 并把 `<video>` 静音；迁移 libmpv 后若视频声音改由 libmpv 输出，**必须决定分离 stem 是否仍由 Web Audio/`<audio>` 播放并由 libmpv `volume=0`/`mute=yes` 承担画面时钟主时钟**，或改用 `aid` 切轨。这是测试 C 最容易暴露的音画双轨架构冲突点，建议测试时明确断言“任意时刻只有一个主发声源，不发生双重叠音”）。
6. **V 录音（真实 UI/快捷键 + 容错判据）**：
   - 本机已核实有 **1 个启用中的录音采集端点**（注册表 `MMDevices\Audio\Capture` `DeviceState=1` 计数为 1，Realtek High Definition Audio 正常），具备真实麦克风录音条件。
   - 在片段模式下先选中一个已有片段（或直接按 `V` 走 `record.start` 5 秒倒计时流程）：`press_key(ord('V'))` → 验证倒计时覆盖层 `#es-countdown-overlay` 出现 → 倒计时结束 `#es-recording-indicator` 或 `#es-btn-stop-recording` 出现、播放同步推进 → 到片段终点自动停止（或录音 3s 后再按 `V` 提前停止）。
   - **静默环境容错断言**：物理麦克风在安静房间录到的 RMS 峰值可能接近 0（环境底噪低），因此真实 V 录音的成功判据设为：**录音流程无报错结束、个人录音记录写入 `project.json` 的 `recordings`、WAV 文件落盘非空（> 44 字节头 + 对应时长的 PCM 数据）且时长在预期范围（如目标 3–6s，实际误差 ±1.5s 内）**，而不是硬性要求人声峰值 > 0.1。若麦克风权限被系统拒绝（`get_mic_os_status` 返回拒绝），如实记录 OS 权限状态并降级用下面确定性路径验证后续录音播放链路，同时在报告标注“物理麦克风因系统权限未录到真实信号”。
   - 确定性补充验证（确保录音播放/切轨断言 100% 稳定）：可额外用 `mp4_core_flow.py:507-516` 的方法，用包内 FFmpeg 从测试视频提取 4s WAV（转 `pcm_s16le`）调用 `save_recording` 注入一条已知内容的录音，验证录音回放链路确定性有声——但报告中要标明这条是“文件注入补充用例”，与“物理 V 键真实录音”分开统计。
7. **录音播放与切音轨**：选择该个人录音版本播放，断言 `measure_audio_peak` 有电平（对注入的 4s 有声 WAV 断言 `peakMax > 0.001`；对安静环境物理录音只断言播放位置推进无错误）、切回 `track.prev/next` 原声时状态正确、暂停（`#es-btn-play` 或 `Space`）时 `paused=true` 且 `time-pos` 3 秒内不再增长。
8. **快进/快退**：在片段内和全片模式下分别短按 `ArrowRight`（5s 快进）验证 `time-pos` 增加约 5s（误差 ±0.6s）；长按 `ArrowRight` 超过 300ms（如 `user32.keybd_event` 按下保持 1.0s 再松开）验证长按期间速度为约 2 倍（`time-pos` 推进 ~2s 每墙钟秒）且松开后恢复原速；`ArrowLeft` 快退对称验证。
9. **退出片段、恢复全片**：点击 `#es-btn-exit-clip`（时间轴按钮）或 `#es-btn-exit-clip-float`（悬浮按钮）→ 断言 `playMode == 'full'`（`#es-player-mode-pill` `data-mode="full"`）、播放位置衔接当前项目时间不回 0、原声恢复正常（`<video>` 时代是 `video.muted=false`，libmpv 时代断言 libmpv `mute=no`/`volume` 恢复且切轨状态清理）。
10. **Ctrl+M 片段导出与全片导出**：
    - 物理按键 `press_key(0x4D, ctrl=True)` 打开 `#es-export-modal`（沿用 `e2e_clip_export_p3.py:300-303` 已验证写法）；
    - **片段导出**：选 `#es-export-mode-clip`，`#es-export-clip-select` 选刚建的 `clipId`，按产品支持勾选 `#es-export-sidecar-subs` / `#es-export-burn-subtitles`（注意烧录字幕若依赖 ffmpeg drawtext/libass 在包内旧 `ffmpeg.exe`（2018 版）是否支持需实测，现有 `export7.rs` 已有实现，按现有 `set_checkbox` 逻辑操作），点 `#es-btn-start-export` 后轮询 `get_video_export_status` 直至完成（复用 `run_export_and_wait` 模式，注意旧代码在 status 结构上的字段以实际为准）。断言导出 MP4 存在于项目 `exports/` 目录、ffprobe 时长与片段时长相符（±0.5s）、分辨率/流信息符合预期、外置 SRT 时间戳从 0 归零（若开启 sidecar SRT）；**导出期间 libmpv 播放器的文件句柄不阻塞导出（源文件可读，Windows 共享读正常）**。
    - **全片导出**：`#es-export-mode-full`（若是对 315s 样本，可先用 `ffmpeg` 截一段 20s 的短测试素材单独测全片导出以控制磁盘和时间；或实测 315s 全片导出，参考上轮 `e2e_clip_export_p3.py:422` 超时设 300–600s，断言全片导出成功、时长与源时长误差 < 2%、原源文件哈希未变）。测试 C 若用短 20s 素材做全片导出更省时，明确记录即可。
    - 导出完成后关闭弹窗（`#es-btn-close-export-modal`），确认播放引擎仍正常响应播放/暂停。
11. **退出持久化检查（可选并入 C 尾）**：正常关闭应用窗口（`WM_CLOSE`）后重启同一隔离 `LOCALAPPDATA` 的 exe，重开项目断言片段、字幕轨、个人录音列表仍在，且 libmpv 能再次直接打开原文件播放（文件句柄在退出后已完全释放，没有锁残留）。

**预计耗时**：使用 20–315s 短样本 + 预生成 SRT + 片段级分离/导出，约 **12–20 分钟**（若物理 V 录音完整跑 5s 倒计时 + 片段时长，一次约 20s，含多轨切换 1 分钟内）。

---

### 测试 D：全屏 / 最大化 / 鼠标隐藏恢复 / 全屏暂停 / 拖拽分栏 / 侧栏收起 / DPI / 最小化恢复

**通用工具**：复用 `scripts/es_e2e_lib.py`（`SetProcessDpiAwarenessContext(-4)` 已在导入时执行，`focus_app()`、`get_cursor_state()`、`physical_click`、`drag_mouse`、`press_key`、`webview_client_origin()`、`user32.ShowWindow` 等）。每次改变窗口状态后用 `user32.GetClientRect` + `ClientToScreen` 重新计算坐标（**不要缓存旧坐标**），`rect()` 接口读到的 `dpr` 以实时 `window.devicePixelRatio` 为准。

**前置**：使用 S05E01 或 `speech_hevc_main10.mp4` 正在播放（非暂停）状态；记录 `hwnd`（`find_app_hwnd()`，注意标题必须精确匹配 `English Shadow` 且属于本进程 PID，参考 `find_hwnd_for_pid` 按 PID 过滤更稳，避免误找同名其他窗口）。

1. **D1 窗口最大化/还原**：`user32.ShowWindow(hwnd, 3)`（`SW_MAXIMIZE`）→ 断言 `IsZoomed(hwnd)` 为 True、画面容器矩形（DOM 占位或原生 HWND 的 `GetWindowRect`）宽高已铺满工作区、播放不中断（`time-pos` 继续推进）→ `ShowWindow(hwnd, 9)`（`SW_RESTORE`）还原 → 画面容器尺寸同步缩小且视频无拉伸变形（画面内容宽高比通过截图/参数核对）。
2. **D2 真正全屏进入与鼠标自动隐藏/唤醒**：
   - 点击 `#es-btn-fullscreen`（或 `press_key(ord('F'))` / F11 `VK_F11`），等待 `invoke('is_fullscreen')` 返回 True（`api.ts:69` 已有 `is_fullscreen` 和 `set_fullscreen` 命令）。
   - 断言 `app-shell.is-fullscreen`（CSS 类，`.es-splitter-wrap` 在全屏隐藏）或窗口矩形覆盖整个显示器边界（`GetWindowRect` 宽 >= 屏幕宽）。
   - 鼠标隐藏：将鼠标移到画面中央（`SetCursorPos`），保持不移动超过应用设定的隐藏延时（通常 2–3s，测试等 5s）→ 用 `get_cursor_state()` 检查 `CURSOR_SHOWING` 标志：若产品实现了播放中隐藏鼠标，应变为 False；若产品设定仅在某些条件下隐藏（如非暂停全屏），按产品规格断言；若鼠标未隐藏但产品本就没有自动隐藏需求，如实记录并核对需求规格（任务书要求测“鼠标隐藏恢复”，说明产品预期有此行为）。
   - 唤醒恢复：发送一次轻微鼠标移动（`mouse_event(MOUSEEVENTF_MOVE, 2, 0, 0, 0)` 或移动几像素）→ 0.5s 内 `os_cursor_showing()` 应为 True。
   - 全屏下按 `Escape`（或 `F` / `#es-btn-exit-fs-float`）退出全屏 → `is_fullscreen()` 为 False、鼠标保持显示可见、播放不中断。
3. **D3 全屏下暂停与恢复**：进入全屏 → 在隐藏鼠标状态/正常状态下按 `Space`（或点击 `#es-btn-play`）→ 断言 `paused == true` 且 `time-pos` 在随后 1.5s 内不变、**暂停时鼠标不会被强制隐藏/或暂停时鼠标保持可见**（按产品交互定义断言，通常是暂停显示控制条与鼠标）；再按 `Space` 恢复播放、退出全屏。检查原生 HWND 全屏切换后是否仍有画面（若是 `wid` 子窗口，全屏时窗口父级或尺寸调整正确；若黑屏需重点查 `render context` 或 `wid` 重挂逻辑）。
4. **D4 拖拽分栏调整**：退出全屏还原窗口 → 用 `cdp.rect('.es-splitter')` 或枚举 `.es-splitter` 定位分隔条（`.es-splitter-wrap` 包含左右分栏 `.es-splitter` 与上下分栏 `.es-splitter-vertical` / `.es-splitter-horizontal`）→ 记录拖动前播放器区域宽度/高度（DOM `getBoundingClientRect`）与分栏位置 → 用 `es_e2e_lib.drag_mouse(x1, y1, x2, y2, steps=20)` 将分隔条向右拖 120px（或垂直拖 80px）→ 断言播放器区域尺寸相应改变 ≥ 60px 且仍在合法边界（未 0 宽未溢出）、拖动过程中和结束后 `time-pos` 持续推进、libmpv 视频画面矩形/渲染尺寸跟随更新（无黑边异常扩大或画面撕裂卡死）、源文件哈希不变。
5. **D5 左右侧栏收起/展开**：点击 `#es-toggle-left`（左侧栏开关）与 `#es-toggle-right`（右侧栏开关，见 `App.tsx`）→ 断言对应侧栏 DOM 宽度收起（或 CSS 类变更）且中央播放器区域变宽；再点一次恢复展开 → 播放器区域回到原宽；同时测试分栏上的小开关 `.es-splitter-toggle`（若该按钮是同一功能的折叠钮）状态一致；全程播放不中断。
6. **D6 DPI 缩放测试（不修改用户真实系统 DPI！）**：
   - **为什么不改真实注册表 DPI**：Windows 改系统缩放（注册表 `AppliedDPI`/`LogPixels` 或显示设置）会影响**整台机器上正在做窗口测试的主 Agent（代理 A）以及所有用户桌面窗口**，而且通常需要注销/重启或特定显示模式切换才完全生效，风险极高，**严禁在本轮或共享机器自动化测试中改真实系统 DPI**。
   - **安全可执行的自动化 DPI 等效测试（推荐主方案）**：用 CDP 官方仿真接口 `Emulation.setDeviceMetricsOverride` 临时改变 WebView 页面的 `deviceScaleFactor`（只作用于当前页面渲染，不改系统其他窗口）：
     - 分别测试 `deviceScaleFactor = 1.0`（100%）、`1.25`（125%）、`1.5`（150%）、`2.0`（200%），参数如 `{'width': 1440, 'height': 900, 'deviceScaleFactor': scale, 'mobile': False}`（先取当前 `window.innerWidth/innerHeight` 再传）；
     - 每种缩放下等待 0.5s，断言 `window.devicePixelRatio` 等于设定值、播放控制栏/字幕容器可见且布局无重叠溢出（关键按钮 `getBoundingClientRect()` 在视口内）、播放器占位容器尺寸合理；若播放画面是原生 `wid` 子 HWND 而应用靠监听 DPR/resize 调整 HWND 物理像素尺寸，检查原生 HWND 矩形与容器 DOM 矩形换算后是否对齐（**注意：CDP 的 deviceScaleFactor 不会给主窗口发系统级 `WM_DPICHANGED`**——它能验证 Web 前端 CSS/布局与按 DPR 换算逻辑，但不能完全模拟 DWM 给顶层 HWND 发送 `WM_DPICHANGED`）；
     - 测完务必调用 `Emulation.clearDeviceMetricsOverride` 恢复现场。
   - **原生 `WM_DPICHANGED` 处理补充验证（若用原生 HWND 且实现了 `WM_DPICHANGED` 处理）**：在测试进程里用 `PostMessageW(hwnd, 0x02E0, (96*2)|(96*2)<<16, 0)` 发合成消息只适合测消息分支不崩溃，**不能改变系统真实缩放**；因此建议补一项**人工/VM 手动验证清单项**：在独立测试虚拟机或独占测试时段手动将 Windows 缩放设为 125% 和 150%（设置 → 系统 → 显示 → 缩放），观察全屏、分栏、原生视频画面尺寸与鼠标点击坐标是否精准——本报告中明确标注此项**不能由自动化脚本在不改系统设置的前提下 100% 等价模拟**，如实声明验证边界。
7. **D7 最小化与恢复**：
   - `user32.ShowWindow(hwnd, 6)`（`SW_MINIMIZE`）→ 保持 5 秒采样 `time-pos` 与音频会话峰值；
   - 记录产品预期行为：libmpv 默认在窗口最小化时**继续播放**（mpm 有 `--pause-when-minimized` 选项默认 `no`；若产品显式配置了最小化暂停则需按产品配置断言）；
   - `user32.ShowWindow(hwnd, 9)`（`SW_RESTORE`）恢复 → 断言窗口重新可见、画面在 2s 内恢复更新（非黑屏/无残留帧冻结）、音频正常、内存与句柄数无跳变。
8. **异常兜底**：每个 D 子项独立 try/finally 恢复窗口状态（非最小化、非全屏、清 DPI override、侧栏恢复默认展开），避免某一项失败导致后续子项全部连环失败（方便定位独立问题）。

**预计耗时**：全部子项合计 **5–8 分钟**（含每次窗口动画/重排等待与截图验证）。

---

### 测试 E：长时间连续播放 + 20 次项目切换资源释放

**时长建议（实事求是，不承诺跑几小时却偷跑跳过）**：

- **建议正式验收执行 15 分钟（900 秒）连续播放稳态采样**（最低可接受 10 分钟，报告中建议定为 15 分钟）+ **20 次项目切换循环**（20 次交替切换约 6–10 分钟），合计 E 组约 **25 分钟**。
- **为什么不写“跑 4 小时”**：测试 A 本身已经包含了一次 **54 分钟全片连续 1x 播放**（这本身就是一次真实的“小时级”长稳测试，且覆盖的是用户最关键的 54 分钟长片场景）。测试 E 定位成**“密集内存斜率统计 + 切项目句柄/GC 泄漏检测”**，15 分钟足以拟合出内存增长趋势，再叠加测试 A 的 54 分钟数据合并出一张跨 70 分钟 RSS 曲线即可。**明确在最终验收报告中写实际跑的时长（如 15.0 min）与采样点数，绝不虚标成“数小时压力测试”**。若发布前主 Agent 另有专门夜间稳定性时段，可把 E 参数 `--duration-sec 3600` 直接拉长到 1 小时（脚本本身参数化，不需要改代码结构）。

**E1：15 分钟连续播放采样与内存斜率**：

1. 选取 S05E01（HEVC Main10）播放（也可开字幕显示模拟真实跟读负载，控制变量写明是否开字幕/OSC）。
2. 前 **60 秒预热期不计入斜率拟合**（mpv demuxer cache 如默认几秒到几十秒缓存会在这阶段填满到稳态、字体缓存/解码器池初始化也会抬升 RSS，预热期计入会制造虚假的正斜率）。
3. 采样器每 **2 秒**记录一次：墙钟 `t`、RSS（MB，分别记录主进程 RSS 和进程树总 RSS，libmpv 在主进程内则主进程 RSS 最敏感）、CPU 时间、系统 CPU 利用率（psutil）、GPU VideoDecode 利用率（用 §5.2 的 `GpuVideoDecodeSampler` 每 2s 取一次）、`time-pos`、`decoder-frame-drop-count`、`frame-drop-count`、句柄数（`psutil.Process.pid` 的 `num_handles()`）与线程数（`num_threads()`）。
4. **最小二乘线性回归斜率**（纯 Python 标准库即可实现）：
   ```python
   # 输入预热后样本 xs = 距开始秒数, ys = rss_mib
   n = len(xs)
   mx, my = sum(xs) / n, sum(ys) / n
   sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
   sxx = sum((x - mx) ** 2 for x in xs)
   slope_mib_per_min = (sxy / sxx) * 60.0
   ```
5. **通过阈值建议**（Linux/Windows 内存分配器碎片与 mpv 缓存波动需留合理容差）：
   - 斜率 `slope_mib_per_min < 1.0 MiB/min`（15 分钟对应增长 < 15 MiB，属于正常缓存/GC 抖动而非泄漏）为 PASS；若斜率在 `1.0–3.0 MiB/min` 但末段 5 分钟均值相对 60–300s 均值增幅 < 5% 且呈平台趋势，标记 `WARN` 人工复核曲线，不直接判死；斜率 > 3 MiB/min 或后期持续线性无平台判 FAIL；
   - `decoder-frame-drop-count` 在 15 分钟连续段增量接近 0（门槛 `< 0.1%` 期望帧数）；
   - `time-pos` 正常推进，无未解释卡死（非 `paused-for-cache` 停滞超过 3s）；
   - GPU VideoDecode 利用率若硬解开启且 `hwdec-current != 'no'`，报告均值/最大值作为观测附件（不设硬阈值，因为低码率 1080p 硬解芯片本身占用很低——注意本机 4 倍速下 `Video Codec 0` 也就 ~28%，正常 1 倍速播放可能只有 **5%–15%**，不能把 GPU VideoDecode 低当作没硬解；**是否硬解以 `hwdec-current` 为准**，GPU 利用率只是交叉佐证！这一点很重要，避免误报）。

**E2：20 次项目切换资源释放检查**：

1. 准备两个已导入并带字幕/音轨的项目 P1、P2（例如 S05E01 项目与 `speech_hevc_main10` 或多音轨样本项目；用不同编码更有交叉释放压力）。先在其中一个项目上完成一次完整打开+播放 5s，作为**预热基线**。
2. 预热结束后记录基线指标：`rss_main_mb`、`rss_tree_mb`、`num_handles()`、`num_threads()`、以及包内 ffmpeg 进程数（应为 0 个 `media_proxy` ffmpeg）。
3. 循环 `i = 1..20`（P1 ↔ P2 交替）：
   - 通过 UI 左侧资料库树项点击切换项目（或调用与 UI 完全一致的打开逻辑 + `open_project_ui`），模拟真实用户切换项目；切换间隔目标 **8–15 秒**（每次切换后让新项目播放 5 秒再切走，确保解码器、渲染器、音频输出和 demuxer 都真实启动过，而不是只在 pending 加载阶段被取消——**只开一下就立刻切走测不出真正运行后的资源释放**）；
   - 记录每次打开到首帧播放的耗时（观察是否越来越慢，评估是否存在句柄/线程堆积）；
   - 每次切换稳定后采样 RSS/句柄数/线程数；每 5 次循环触发一次播放暂停-恢复或 GC 空闲等待 2s（Rust 侧释放 mpv handle 后内存分配器不一定立刻把页还给 OS，因此看**趋势上平台**而非单次回落到字节级一致）。
4. 20 次结束后停止播放并关闭当前项目（回到无播放项目状态或停在 P1 暂停态）→ 等待 10 秒让内部线程完全退出 → 再记录一次“稳定态终值”。
5. **通过阈值建议**：
   - **句柄数与线程数不单调增长**：第 18–20 次的 `num_threads()` 与 `num_handles()` 均值相比预热基线第 1–3 次均值增长不超过 **+20 线程 / +200 句柄**（且第 20 次相对第 5 次不再持续上升——平台期特征比绝对差值更重要，能排除 WebView2/音频会话首次初始化带来的固定一次增量）；
   - **RSS 无阶梯式永久泄漏**：第 16–20 次均值相对第 1–5 次均值 RSS 增长 < **15% 且绝对增量 < 150 MiB**（每次播放新 120MB DLL 内解码缓冲/字幕缓存复用同一实例时应该很小；若每次切项目都新建 `mpv_handle` 而旧 handle 未销毁，20 次后 RSS 会轻松上涨数 GB——此测试正是抓这种 bug 的）；
   - 20 次每次都能成功恢复 `time-pos` 推进与有声/画面输出（成功率 **20/20 = 100%**，不允许多次后出现黑屏或打不开）；
   - 播放结束后检查 `Project` 源文件句柄释放：尝试以 Windows 独占可写方式临时打开项目副本？**不要对 Downloads 源文件做独占写测试**（有极小风险改变时间戳或触锁）；改为验证**重命名项目文件夹**（在隔离 Library 内对已关闭项目执行重命名或删除进回收站，复用 `store.ts` 里释放句柄再重命名的既有流程）成功无“文件被占用”错误——这是 Windows 下验证 mpv 已释放媒体文件句柄最安全的办法。

**预计耗时**：E1 15 分钟 + E2 20 次 × 10–15s ≈ 4–5 分钟 + 收尾等待 ≈ **20–25 分钟**。A（~60 min）+ B（~20 min）+ C（~15 min）+ D（~8 min）+ E（~25 min）**全套串行独占窗口总计约 2 小时 8 分钟**（若 B 和 E2 的切项目经验合并可减少少量重复时间；测试计划按排他窗口提前与代理 A 协调）。

---

### 6.5 旧代理 / 旧 HTML5 播放器迁移后的清理验证清单

迁移完成后，测试以下清单并全部 PASS（建议写一个专门的 `verify_mpv_migration_cleanup.py` 或并入 A/B/C 的前置与收尾断言）：

1. **启动前注入 invoke 监控钩子（最硬的证据，不靠事后日志猜测）**：
   - 应用启动后 CDP 一连上（在加载媒体/点击打开项目**之前**）通过 `Page.addScriptToEvaluateOnNewDocument`（需重新加载页面生效）或立即在当前页面用 JS 包裹 `window.__TAURI_INTERNALS__.invoke`：
     ```js
     (() => {
       window.__mpvTestInvokeCalls = [];
       const orig = window.__TAURI_INTERNALS__.invoke;
       window.__TAURI_INTERNALS__.invoke = function(cmd, args, opts) {
         window.__mpvTestInvokeCalls.push({cmd, t: Date.now(), projectId: args && (args.projectId || args.project_id)});
         return orig.call(this, cmd, args, opts);
       };
     })();
     ```
     （页面刷新后钩子会丢，用 `Page.addScriptToEvaluateOnNewDocument` 或刷新后重新注入并清空调用记录；后端 `list_background_tasks` 与 `app.log` 双重复核兜底）。
   - 打开 S05E01、HEVC Main10 样本与上轮原本会触发代理的 9 个样本（可从 `matrix-results.json` 里筛 `proxy_full` 的 9 个 `id` 直接拿到清单！）逐个播放。
2. **零 `media_proxy` 任务启动**：
   - `window.__mpvTestInvokeCalls` 中**没有任何一次** `start_media_proxy_conversion`（也核对 `inspect_media_compatibility` 等旧原生探测是否还会触发转码——即便保留只读 ffprobe 探测允许，凡触发 `media_proxy` 任务创建的调用必须为 0）；
   - `invoke('list_background_tasks', {'projectId': pid})` 返回列表中无 `kind == 'media_proxy'` 的记录（`src-tauri/src/media_compat.rs` 常量 `PROXY_TASK_KIND = "media_proxy"`）；
   - 增量 `app.log` 中不含 `media_proxy UI 启动`、`start_media_proxy_conversion created`、`media_proxy attempt start` 等日志行（`app.log` 记录偏移用 `log_offset` 在测试开始前记下）；
   - 播放阶段 `psutil` 进程树中**没有 `ffmpeg.exe` 子进程**在跑转码参数（`ffmpeg.exe` 命令行含 `-c:v libx264` 或代理路径的进程数 = 0）；
   - 文件系统：项目目录下**没有新生成或修改**代理缓存文件（播放前后对比隔离 Library 内项目目录 `proxy/`、临时转码目录的文件列表和 mtime——允许只读探测日志，不允许出现新 `.mp4` 代理文件）。注意：迁移后如果产品决定保留“手动导出前预转码/兼容导出代理”能力，那属于导出路径，必须和“播放打开路径”分开断言，不能一刀切删掉导出所需的内部编码逻辑；本项专门验证**默认打开播放**。
3. **不存在 HTML5 `<video>` 播放**：
   - DOM 断言：
     ```js
     (() => {
       const vids = [...document.querySelectorAll('video')];
       return {
         totalVideoElements: vids.length,
         playingVideos: vids.filter(v => !v.paused && !v.ended && v.currentTime > 0).length,
         videosWithSrc: vids.filter(v => !!v.currentSrc || !!v.getAttribute('src')).length,
       };
     })()
     ```
     断言 `playingVideos === 0`；若彻底移除 `<video>` 元素则 `totalVideoElements === 0`（或仅保留无 `src` 且永久 `paused` 的隐藏探针时也要求 `videosWithSrc === 0` 并说明）。
   - 主播放视图不再是 `<video id="es-video-main">`：断言 `#es-video-main` 不存在，或存在时仅是 disabled/占位且无 `src`（按实际前端改造决定，测试报告写明 DOM 形态）。
   - 源码静态检查辅助：确认 `src/modules/mediaCompatStore.ts` 中自动调用 `api.startMediaProxy`（`start_media_proxy_conversion`）的播放兼容自动转码分支不再被播放流程调用；`src/modules/nativePlaybackProbe.ts` 的隐藏 `<video crossOrigin>` 原生探测不再驱动换源；`src/components/VideoPlayer.tsx` 中渲染主画面的组件改为 libmpv 视图（本报告只读检查到 `VideoPlayer.tsx` 当前含 `<video id="es-video-main">`、`mediaCompatStore.ts` 含 `kind !== 'media_proxy'` 分支、`api.ts` 有 `start_media_proxy_conversion`）。
4. **导出、音频抽取与分离全过（确保没被误删 FFmpeg CLI 能力）**：
   - 短样本**全片导出**与**片段导出**（C 步骤 10）全过，输出 MP4 经随包 `ffmpeg/ffprobe.exe` 读取流参数与时长正确；
   - **音频抽取/人声分离**：触发一次 `start_separation`（短片段范围）成功产出非空 stem WAV，证明包内 `ffmpeg/ffmpeg.exe` 仍被正确解析（日志 `ffprobe=...` 路径指向随包目录而非外部开发目录）；
   - **FFprobe 媒体探测**：导入多个不同编码样本时 `inspect_media_compatibility`（或新探测接口）返回正常流信息，使用包内 `ffmpeg/ffprobe.exe`（检查解析出的 `ffprobePath` 在安装/便携包目录内）；
   - 许可证文件共存检查：安装目录 `licenses/GPL-3.0.txt`、`licenses/FFMPEG-SOURCE-AND-BUILD.txt`、`licenses/THIRD-PARTY-LIB-LICENSES.txt` 与新加的 `LGPL-3.0.txt`、`LGPL-2.1.txt`、`LIBMPV-SOURCE-AND-BUILD.txt`、`LIBMPV-LIB-LICENSES.txt` **同时存在且非空**（证明旧 GPL 合规材料没有被清理掉、新 LGPL 材料完整齐套）。

---

## 7. 风险与遗留事项汇总（给主 Agent 的决策提示）

1. **严禁混拿 GPL zip 的同名 DLL**：官方 GPL 包 `libmpv-v0.42.0-x86_64-w64-mingw32-gpl.zip` 里的 DLL 也叫 `libmpv-2.dll`（体积不同：GPL zip 65.7 MB vs LGPL zip 56.3 MB，但文件名一样）。构建脚本必须校验 `libmpv-2.dll` 的固定 SHA-256（`94fb8724...`）并在运行自检里断言 `mpv-configuration` 含 `-Dgpl=false`。这是防止 GPL 意外混入 LGPL 播放引擎的最有效闸门。
2. **补 `LGPL-3.0.txt` 是硬缺口**：上游 zip 只给了 `LICENSE.LGPL`（v2.1），而官方整体发布口径为 LGPLv3（内嵌 FFmpeg 是 `LGPL version 3 or later`）。如果不补 LGPL-3.0 文本，仅放 v2.1 文本属于许可证文件版本不匹配，发布前必须补齐。
3. **Rust `windows` crate 加载零 Cargo.lock 风险**：加 `"Win32_System_LibraryLoader"` feature 实测离线编译通过、`Cargo.lock` 哈希不变；不要用未缓存的 `libloading 0.9.1`（离线构建会失败）。
4. **软/硬解与画面截屏方式随渲染选型变化**：`wid` 原生 HWND 用屏幕区域截图（`ImageGrab.grab`），不能用 `cdp.shot`；WebGL/D3D11 render-to-canvas 可用 `cdp.shot`。此外 `wid` 有 HTML 控件被原生 HWND 遮挡（airspace）风险，代理 A 做窗口测试时应重点看字幕浮层/菜单/进度条是否被盖住。
5. **音轨/录音与 libmpv 发声互斥**：现有 `audioEngine.ts` 假设 `<video>` 播放内置音轨或静音，配合 `<audio>` 播分离 stem/录音。改用 libmpv 后若 libmpv 内部输出音频，要重新明确主时钟与 mute/volume 协调规则，避免“libmpv 声音 + Web Audio stem 同时发声”。测试 C 已把这一点列为重点断言（无叠音、切轨清晰）。
6. **自动化 DPI 验证边界**：CDP `Emulation.setDeviceMetricsOverride` 可安全测 Web 布局/DPR 与尺寸换算，但不能替代系统级真实缩放切换与 `WM_DPICHANGED`。禁止在共享测试机上改真实显示缩放；真实 125%/150% 建议放独立 VM 或人工清单确认并在报告中如实写明。
7. **V 物理录音的环境静音与权限不确定性**：机器有 1 个启用采集端点，但安静房间物理麦克风峰值可能极低或 OS 隐私权限拦截；物理 V 录音断言应以“流程成功、落盘时长/文件有效”为主，另用已知 WAV 注入补充验证录音播放有声链路。
8. **本研究未做的项（边界如实说明）**：未修改任何项目文件；未验证 GUI 窗口内视频画面（全部 headless `vo=null`）；未运行 NSIS 安装器或打包安装包（仅静态分析脚本并做了单文件压缩实测）；未修改用户真实 `%LOCALAPPDATA%` 或 Downloads 源文件（源文件 SHA-256/mtime 前后二次核验一致）。

---

## 8. 附：源文件二次核验记录（研究结束状态）

- S01E01：SHA-256 仍为 `0907cd26331190d3c835b58e6f8f77441439dcc3bd26ef3361400ec46c91091e`，大小 888,656,558 B，mtime `1798223038.579961` —— 与测试前**完全一致**（本研究用它做过 headless 解码测试，证明 libmpv 只读播放未改动源文件）。
- S05E01：SHA-256 仍为 `6ecb1ed892834ad59e8cea7b96ba9416792efdd921d0caf702b3689ce9c220a3`，大小 910,748,966 B，mtime `1798223120.7976167` —— 与初始记录**完全一致**（本研究未对它做任何写入操作）。

## 9. 附录：`libmpv-2.dll` 完整 PE 导入表列表

解析对象：`libmpv-2.dll`（SHA-256 `94fb87247732c59915cd59808bc582e843a71c22214b7b6c1e5563aa8149cef4`）。以下为脚本直接读 PE 二进制生成、未经删减的完整导入清单。

- 导入描述符行数（按二进制原顺序）：52
- 大小写归并后 DLL 名称数：50
- 导入函数 thunk 总数：980

### 9.1 按 DLL 汇总（大小写归并后 50 个）

| # | DLL 名称（原始拼写） | 分类 | 描述符数 | 导入函数数 | 部分代表函数 |
|---|---|---|---|---|---|
| 1 | `api-ms-win-crt-convert-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 17 | `atof, atoi, mbrtowc, mbsrtowcs, mbstowcs …` |
| 2 | `api-ms-win-crt-environment-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 5 | `__p__environ, _wgetcwd, _wgetenv, getenv, getenv_s` |
| 3 | `api-ms-win-crt-filesystem-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 35 | `_fstat64, _access, _findclose, _findfirst64i32, _findnext64i32 …` |
| 4 | `api-ms-win-crt-heap-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 7 | `_aligned_free, _aligned_malloc, _aligned_realloc, calloc, free …` |
| 5 | `api-ms-win-crt-locale-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 5 | `___mb_cur_max_func, _create_locale, _free_locale, localeconv, setlocale` |
| 6 | `api-ms-win-crt-math-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 74 | `_fdopen, _hypot, acos, acosf, acosh …` |
| 7 | `api-ms-win-crt-multibyte-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 1 | `_mbsrchr` |
| 8 | `api-ms-win-crt-private-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 13 | `__DestructExceptionObject, longjmp, memchr, memcmp, memcpy …` |
| 9 | `api-ms-win-crt-runtime-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 23 | `_assert, _beginthreadex, _endthreadex, _errno, _execute_onexit_table …` |
| 10 | `api-ms-win-crt-stdio-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 76 | `__acrt_iob_func, __p__fmode, __stdio_common_vfprintf, __stdio_common_vfscanf, __stdio_common_vfwprintf …` |
| 11 | `api-ms-win-crt-string-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 55 | `iswctype, _strnicmp, _wcsicmp, isalnum, isalpha …` |
| 12 | `api-ms-win-crt-time-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 16 | `_difftime64, _ftime64, _ftime64_s, _gmtime64, _gmtime64_s …` |
| 13 | `api-ms-win-crt-utility-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 8 | `bsearch, div, ldiv, lldiv, qsort …` |
| 14 | `OPENGL32.dll` | Windows 系统 DLL | 1 | 4 | `wglCreateContext, wglDeleteContext, wglGetProcAddress, wglMakeCurrent` |
| 15 | `ADVAPI32.dll` | Windows 系统 DLL | 1 | 42 | `AllocateAndInitializeSid, CheckTokenMembership, ConvertSidToStringSidA, ConvertStringSecurityDescriptorToSecurityDescriptorA, CryptAcquireContextW …` |
| 16 | `AVRT.dll` | Windows 系统 DLL | 1 | 2 | `AvRevertMmThreadCharacteristics, AvSetMmThreadCharacteristicsW` |
| 17 | `bcrypt.dll` | Windows 系统 DLL | 1 | 10 | `BCryptCreateHash, BCryptDeriveKeyPBKDF2, BCryptDestroyKey, BCryptEncrypt, BCryptFinishHash …` |
| 18 | `CFGMGR32.dll` | Windows 系统 DLL | 1 | 9 | `CM_Get_Child, CM_Get_DevNode_Registry_PropertyW, CM_Get_DevNode_Status, CM_Get_Device_IDW, CM_Get_Device_ID_ListW …` |
| 19 | `CRYPT32.dll` | Windows 系统 DLL | 1 | 19 | `CertCloseStore, CertCreateCertificateContext, CertCreateSelfSignCertificate, CertDuplicateCertificateContext, CertEnumCertificatesInStore …` |
| 20 | `d2d1.dll` | Windows 系统 DLL | 1 | 1 | `D2D1CreateFactory` |
| 21 | `dwmapi.dll` | Windows 系统 DLL | 1 | 7 | `DwmEnableBlurBehindWindow, DwmEnableMMCSS, DwmFlush, DwmGetCompositionTimingInfo, DwmGetWindowAttribute …` |
| 22 | `DWrite.dll` | Windows 系统 DLL | 1 | 1 | `DWriteCreateFactory` |
| 23 | `GDI32.dll` | Windows 系统 DLL | 1 | 23 | `AddFontMemResourceEx, BitBlt, ChoosePixelFormat, CombineRgn, CreateCompatibleDC …` |
| 24 | `IMM32.dll` | Windows 系统 DLL | 1 | 6 | `ImmAssociateContext, ImmGetContext, ImmGetConversionStatus, ImmReleaseContext, ImmSetCompositionWindow …` |
| 25 | `IPHLPAPI.DLL` | Windows 系统 DLL | 1 | 3 | `GetAdaptersAddresses, if_indextoname, if_nametoindex` |
| 26 | `KERNEL32.dll / kernel32.dll` | Windows 系统 DLL | 2 | 273 | `AcquireSRWLockExclusive, AcquireSRWLockShared, AddVectoredExceptionHandler, AreFileApisANSI, AttachConsole …` |
| 27 | `ncrypt.dll` | Windows 系统 DLL | 1 | 10 | `BCryptCloseAlgorithmProvider, BCryptOpenAlgorithmProvider, NCryptCreatePersistedKey, NCryptDeleteKey, NCryptExportKey …` |
| 28 | `Normaliz.dll` | Windows 系统 DLL | 1 | 2 | `IdnToAscii, IdnToUnicode` |
| 29 | `ntdll.dll` | Windows 系统 DLL | 1 | 1 | `RtlNtStatusToDosError` |
| 30 | `ole32.dll` | Windows 系统 DLL | 1 | 1 | `CoCreateGuid` |
| 31 | `OLEAUT32.dll / oleaut32.dll` | Windows 系统 DLL | 2 | 4 | `OleCreatePropertyFrame, SysAllocStringLen, SysFreeString, SysStringLen` |
| 32 | `api-ms-win-core-path-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 3 | `PathAllocCanonicalize, PathAllocCombine, PathCchRemoveFileSpec` |
| 33 | `RPCRT4.dll` | Windows 系统 DLL | 1 | 1 | `UuidCreate` |
| 34 | `api-ms-win-core-winrt-error-l1-1-1.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 1 | `RoOriginateLanguageException` |
| 35 | `Secur32.dll` | Windows 系统 DLL | 1 | 12 | `AcceptSecurityContext, AcquireCredentialsHandleA, ApplyControlToken, DecryptMessage, DeleteSecurityContext …` |
| 36 | `SHCORE.dll` | Windows 系统 DLL | 1 | 1 | `GetDpiForMonitor` |
| 37 | `SHELL32.dll` | Windows 系统 DLL | 1 | 4 | `DragQueryFileW, SHGetFolderPathW, SHGetKnownFolderPath, SHGetSpecialFolderPathA` |
| 38 | `SHLWAPI.dll` | Windows 系统 DLL | 1 | 2 | `PathRemoveFileSpecW, SHCreateStreamOnFileA` |
| 39 | `USER32.dll` | Windows 系统 DLL | 1 | 128 | `AdjustWindowRectEx, AdjustWindowRectExForDpi, BeginPaint, BringWindowToTop, CallNextHookEx …` |
| 40 | `USERENV.dll` | Windows 系统 DLL | 1 | 1 | `GetUserProfileDirectoryW` |
| 41 | `USP10.dll` | Windows 系统 DLL | 1 | 4 | `ScriptFreeCache, ScriptItemize, ScriptPlace, ScriptShape` |
| 42 | `UxTheme.dll` | Windows 系统 DLL | 1 | 1 | `SetWindowTheme` |
| 43 | `VERSION.dll` | Windows 系统 DLL | 1 | 3 | `GetFileVersionInfoSizeW, GetFileVersionInfoW, VerQueryValueW` |
| 44 | `AVICAP32.dll` | Windows 系统 DLL | 1 | 2 | `capCreateCaptureWindowA, capGetDriverDescriptionA` |
| 45 | `WS2_32.dll` | Windows 系统 DLL | 1 | 31 | `GetHostNameW, WSACloseEvent, WSACreateEvent, WSADuplicateSocketW, WSAEnumNetworkEvents …` |
| 46 | `WSOCK32.dll` | Windows 系统 DLL | 1 | 27 | `WSACleanup, WSAGetLastError, WSASetLastError, WSAStartup, __WSAFDIsSet …` |
| 47 | `api-ms-win-core-synch-l1-2-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 3 | `WaitOnAddress, WakeByAddressAll, WakeByAddressSingle` |
| 48 | `api-ms-win-core-winrt-error-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 1 | `RoOriginateErrorW` |
| 49 | `api-ms-win-core-winrt-l1-1-0.dll` | Windows API Set（UCRT/Core，系统自带） | 1 | 1 | `RoGetActivationFactory` |
| 50 | `bcryptprimitives.dll` | Windows 系统 DLL | 1 | 1 | `ProcessPrng` |

### 9.2 全部导入函数完整清单（按二进制 52 个导入描述符原样展开）

<details>
<summary>展开查看全部 52 个描述符的全部导入函数名（共 980 个函数项）</summary>

**1. `api-ms-win-crt-convert-l1-1-0.dll`**（API Set，17 个）：

`atof`, `atoi`, `mbrtowc`, `mbsrtowcs`, `mbstowcs`, `mbstowcs_s`, `strtof`, `strtol`, `strtoll`, `strtoul`, `strtoull`, `strtoumax`, `wcrtomb`, `wcstol`, `wcstombs`, `wcstombs_s`, `wcstoul`

**2. `api-ms-win-crt-environment-l1-1-0.dll`**（API Set，5 个）：

`__p__environ`, `_wgetcwd`, `_wgetenv`, `getenv`, `getenv_s`

**3. `api-ms-win-crt-filesystem-l1-1-0.dll`**（API Set，35 个）：

`_fstat64`, `_access`, `_findclose`, `_findfirst64i32`, `_findnext64i32`, `_fullpath`, `_lock_file`, `_rmdir`, `_stat64`, `_stat64i32`, `_unlink`, `_unlock_file`, `_waccess`, `_wchdir`, `_wchmod`, `_wfindfirst64i32`, `_wfindnext64i32`, `_wfullpath`, `_wmkdir`, `_wremove`, `_wrmdir`, `_wstat64`, `_wunlink`, `remove`, `rename`, `_wstat64i32`, `_unlink`, `_stat64i32`, `_stat64`, `_rmdir`, `_mkdir`, `_mkdir`, `_fstat64i32`, `_fstat64`, `_chmod`

**4. `api-ms-win-crt-heap-l1-1-0.dll`**（API Set，7 个）：

`_aligned_free`, `_aligned_malloc`, `_aligned_realloc`, `calloc`, `free`, `malloc`, `realloc`

**5. `api-ms-win-crt-locale-l1-1-0.dll`**（API Set，5 个）：

`___mb_cur_max_func`, `_create_locale`, `_free_locale`, `localeconv`, `setlocale`

**6. `api-ms-win-crt-math-l1-1-0.dll`**（API Set，74 个）：

`_fdopen`, `_hypot`, `acos`, `acosf`, `acosh`, `asin`, `asinf`, `asinh`, `asinhf`, `atan`, `atan2`, `atan2f`, `atanf`, `atanh`, `cbrt`, `cbrtf`, `ceil`, `ceilf`, `cos`, `cosf`, `cosh`, `erf`, `erff`, `exp`, `exp2`, `exp2f`, `expf`, `expm1`, `floor`, `floorf`, `fmax`, `fmaxf`, `fmin`, `fminf`, `fmod`, `frexp`, `hypot`, `llrint`, `llround`, `llroundf`, `log`, `log10`, `log10f`, `log1p`, `log1pf`, `log2`, `log2f`, `logf`, `lrint`, `lrintf`, `lround`, `lroundf`, `modf`, `modff`, `nextafter`, `pow`, `powf`, `remainder`, `round`, `roundf`, `sin`, `sinf`, `sinh`, `sinhf`, `sqrt`, `sqrtf`, `tan`, `tanf`, `tanh`, `tanhf`, `trunc`, `_j1`, `_j1`, `_fdopen`

**7. `api-ms-win-crt-multibyte-l1-1-0.dll`**（API Set，1 个）：

`_mbsrchr`

**8. `api-ms-win-crt-private-l1-1-0.dll`**（API Set，13 个）：

`__DestructExceptionObject`, `longjmp`, `memchr`, `memcmp`, `memcpy`, `memmove`, `strchr`, `strrchr`, `strstr`, `wcschr`, `wcsrchr`, `wcsstr`, `__intrinsic_setjmp`

**9. `api-ms-win-crt-runtime-l1-1-0.dll`**（API Set，23 个）：

`_assert`, `_beginthreadex`, `_endthreadex`, `_errno`, `_execute_onexit_table`, `_exit`, `_fpreset`, `_get_errno`, `_initialize_onexit_table`, `_initterm`, `_initterm_e`, `_register_onexit_function`, `_set_errno`, `_wassert`, `abort`, `exit`, `perror`, `raise`, `signal`, `strerror`, `strerror_s`, `system`, `_getpid`

**10. `api-ms-win-crt-stdio-l1-1-0.dll`**（API Set，76 个）：

`__acrt_iob_func`, `__p__fmode`, `__stdio_common_vfprintf`, `__stdio_common_vfscanf`, `__stdio_common_vfwprintf`, `__stdio_common_vsnprintf_s`, `__stdio_common_vsprintf`, `__stdio_common_vsscanf`, `__stdio_common_vswprintf`, `_chsize_s`, `_close`, `_fileno`, `_fsopen`, `_ftelli64`, `_get_osfhandle`, `_locking`, `_lseeki64`, `_open`, `_open_osfhandle`, `_pclose`, `_pipe`, `_read`, `_setmode`, `_sopen`, `_sopen_s`, `_wfopen`, `_wopen`, `_write`, `_wsopen`, `_wsopen_s`, `_wtmpnam_s`, `clearerr`, `fclose`, `feof`, `ferror`, `fflush`, `fgetc`, `fgets`, `fopen_s`, `fputc`, `fputs`, `fputwc`, `fread`, `freopen_s`, `fseek`, `ftell`, `fwrite`, `getc`, `getwc`, `putc`, `putchar`, `puts`, `putwc`, `rewind`, `setbuf`, `setvbuf`, `tmpfile`, `tmpnam`, `ungetc`, `ungetwc`, `freopen`, `fopen`, `_write`, `_setmode`, `_read`, `_popen`, `_lseeki64`, `_lseek`, `_isatty`, `_ftelli64`, `_fseeki64`, `_fseeki64`, `_fileno`, `_dup2`, `_dup`, `_close`

**11. `api-ms-win-crt-string-l1-1-0.dll`**（API Set，55 个）：

`iswctype`, `_strnicmp`, `_wcsicmp`, `isalnum`, `isalpha`, `isblank`, `iscntrl`, `isdigit`, `isprint`, `isspace`, `isupper`, `iswspace`, `isxdigit`, `mbrlen`, `memcpy_s`, `memset`, `strcat`, `strcmp`, `strcoll`, `strcpy`, `strcspn`, `strlen`, `strncat`, `strncmp`, `strncpy`, `strncpy_s`, `strnlen`, `strpbrk`, `strspn`, `strtok`, `strtok_s`, `strxfrm`, `tolower`, `toupper`, `towlower`, `towupper`, `wcscat`, `wcscat_s`, `wcscmp`, `wcscoll`, `wcscpy`, `wcscpy_s`, `wcslen`, `wcsncmp`, `wcsncpy`, `wcsncpy_s`, `wcsnlen`, `wcsxfrm`, `wctype`, `_wcsnicmp`, `_wcsdup`, `_strnicmp`, `_stricmp`, `_strdup`, `_strdup`

**12. `api-ms-win-crt-time-l1-1-0.dll`**（API Set，16 个）：

`_difftime64`, `_ftime64`, `_ftime64_s`, `_gmtime64`, `_gmtime64_s`, `_localtime64`, `_localtime64_s`, `_mkgmtime64`, `_mktime64`, `_time32`, `_time64`, `_utime64`, `_wutime64`, `clock`, `strftime`, `wcsftime`

**13. `api-ms-win-crt-utility-l1-1-0.dll`**（API Set，8 个）：

`bsearch`, `div`, `ldiv`, `lldiv`, `qsort`, `rand`, `rand_s`, `srand`

**14. `OPENGL32.dll`**（System，4 个）：

`wglCreateContext`, `wglDeleteContext`, `wglGetProcAddress`, `wglMakeCurrent`

**15. `ADVAPI32.dll`**（System，42 个）：

`AllocateAndInitializeSid`, `CheckTokenMembership`, `ConvertSidToStringSidA`, `ConvertStringSecurityDescriptorToSecurityDescriptorA`, `CryptAcquireContextW`, `CryptCreateHash`, `CryptDecrypt`, `CryptDestroyHash`, `CryptDestroyKey`, `CryptEnumProvidersW`, `CryptExportKey`, `CryptGenRandom`, `CryptGetProvParam`, `CryptGetUserKey`, `CryptReleaseContext`, `CryptSetHashParam`, `CryptSignHashW`, `DeregisterEventSource`, `FreeSid`, `GetSidSubAuthority`, `GetSidSubAuthorityCount`, `GetTokenInformation`, `GetUserNameA`, `InitializeSecurityDescriptor`, `OpenProcessToken`, `RegCloseKey`, `RegCreateKeyExW`, `RegDeleteKeyValueW`, `RegDeleteTreeW`, `RegEnumKeyExW`, `RegEnumValueA`, `RegEnumValueW`, `RegGetValueW`, `RegOpenKeyExA`, `RegOpenKeyExW`, `RegQueryInfoKeyW`, `RegQueryValueExA`, `RegQueryValueExW`, `RegSetValueExW`, `RegisterEventSourceW`, `ReportEventW`, `SetSecurityDescriptorDacl`

**16. `AVRT.dll`**（System，2 个）：

`AvRevertMmThreadCharacteristics`, `AvSetMmThreadCharacteristicsW`

**17. `bcrypt.dll`**（System，10 个）：

`BCryptCreateHash`, `BCryptDeriveKeyPBKDF2`, `BCryptDestroyKey`, `BCryptEncrypt`, `BCryptFinishHash`, `BCryptGenRandom`, `BCryptGenerateSymmetricKey`, `BCryptGetProperty`, `BCryptHashData`, `BCryptSetProperty`

**18. `CFGMGR32.dll`**（System，9 个）：

`CM_Get_Child`, `CM_Get_DevNode_Registry_PropertyW`, `CM_Get_DevNode_Status`, `CM_Get_Device_IDW`, `CM_Get_Device_ID_ListW`, `CM_Get_Device_ID_List_SizeW`, `CM_Get_Sibling`, `CM_Locate_DevNodeW`, `CM_Open_DevNode_Key`

**19. `CRYPT32.dll`**（System，19 个）：

`CertCloseStore`, `CertCreateCertificateContext`, `CertCreateSelfSignCertificate`, `CertDuplicateCertificateContext`, `CertEnumCertificatesInStore`, `CertFindCertificateInStore`, `CertFreeCertificateContext`, `CertGetCertificateContextProperty`, `CertGetEnhancedKeyUsage`, `CertGetIntendedKeyUsage`, `CertOpenStore`, `CertOpenSystemStoreA`, `CertOpenSystemStoreW`, `CertSetCertificateContextProperty`, `CertStrToNameA`, `CryptBinaryToStringA`, `CryptEncodeObjectEx`, `CryptHashCertificate2`, `CryptStringToBinaryA`

**20. `d2d1.dll`**（System，1 个）：

`D2D1CreateFactory`

**21. `dwmapi.dll`**（System，7 个）：

`DwmEnableBlurBehindWindow`, `DwmEnableMMCSS`, `DwmFlush`, `DwmGetCompositionTimingInfo`, `DwmGetWindowAttribute`, `DwmIsCompositionEnabled`, `DwmSetWindowAttribute`

**22. `DWrite.dll`**（System，1 个）：

`DWriteCreateFactory`

**23. `GDI32.dll`**（System，23 个）：

`AddFontMemResourceEx`, `BitBlt`, `ChoosePixelFormat`, `CombineRgn`, `CreateCompatibleDC`, `CreateDIBSection`, `CreateFontIndirectW`, `CreateICW`, `CreateRectRgn`, `DeleteDC`, `DeleteObject`, `EnumFontFamiliesExW`, `EnumFontFamiliesW`, `GetDIBColorTable`, `GetDeviceCaps`, `GetICMProfileW`, `GetObjectA`, `GetStockObject`, `GetTextFaceW`, `RemoveFontMemResourceEx`, `SelectObject`, `SetPixelFormat`, `SwapBuffers`

**24. `IMM32.dll`**（System，6 个）：

`ImmAssociateContext`, `ImmGetContext`, `ImmGetConversionStatus`, `ImmReleaseContext`, `ImmSetCompositionWindow`, `ImmSetConversionStatus`

**25. `IPHLPAPI.DLL`**（System，3 个）：

`GetAdaptersAddresses`, `if_indextoname`, `if_nametoindex`

**26. `KERNEL32.dll`**（System，270 个）：

`AcquireSRWLockExclusive`, `AcquireSRWLockShared`, `AddVectoredExceptionHandler`, `AreFileApisANSI`, `AttachConsole`, `CancelIo`, `CancelIoEx`, `CloseHandle`, `CompareFileTime`, `CompareStringOrdinal`, `ConnectNamedPipe`, `ConvertFiberToThread`, `ConvertThreadToFiberEx`, `CopyFileExW`, `CopyFileW`, `CreateDirectoryW`, `CreateEventA`, `CreateEventW`, `CreateFiberEx`, `CreateFile2`, `CreateFileA`, `CreateFileMappingA`, `CreateFileMappingW`, `CreateFileW`, `CreateHardLinkW`, `CreateIoCompletionPort`, `CreateMutexA`, `CreateMutexW`, `CreateNamedPipeA`, `CreateNamedPipeW`, `CreatePipe`, `CreateProcessA`, `CreateProcessW`, `CreateSemaphoreA`, `CreateSymbolicLinkW`, `CreateThread`, `CreateToolhelp32Snapshot`, `CreateWaitableTimerExW`, `DeleteCriticalSection`, `DeleteFiber`, `DeleteFileW`, `DeleteProcThreadAttributeList`, `DeviceIoControl`, `DuplicateHandle`, `EnterCriticalSection`, `ExitProcess`, `ExitThread`, `ExpandEnvironmentStringsW`, `FileTimeToSystemTime`, `FillConsoleOutputCharacterW`, `FindClose`, `FindFirstFileA`, `FindFirstFileExW`, `FindFirstFileW`, `FindNextFileW`, `FindResourceW`, `FlsAlloc`, `FlsFree`, `FlsGetValue`, `FlsSetValue`, `FlushFileBuffers`, `FlushViewOfFile`, `FormatMessageA`, `FormatMessageW`, `FreeEnvironmentStringsW`, `FreeLibrary`, `GetACP`, `GetActiveProcessorCount`, `GetCommandLineW`, `GetComputerNameA`, `GetConsoleCP`, `GetConsoleCursorInfo`, `GetConsoleMode`, `GetConsoleOutputCP`, `GetConsoleScreenBufferInfo`, `GetCurrentConsoleFont`, `GetCurrentDirectoryW`, `GetCurrentProcess`, `GetCurrentProcessId`, `GetCurrentThread`, `GetCurrentThreadId`, `GetDiskFreeSpaceExW`, `GetEnvironmentStringsW`, `GetEnvironmentVariableA`, `GetEnvironmentVariableW`, `GetExitCodeProcess`, `GetExitCodeThread`, `GetFileAttributesA`, `GetFileAttributesExA`, `GetFileAttributesExW`, `GetFileAttributesW`, `GetFileInformationByHandle`, `GetFileInformationByHandleEx`, `GetFileSize`, `GetFileSizeEx`, `GetFileType`, `GetFinalPathNameByHandleW`, `GetFullPathNameA`, `GetFullPathNameW`, `GetLastError`, `GetLongPathNameA`, `GetModuleFileNameA`, `GetModuleFileNameW`, `GetModuleHandleA`, `GetModuleHandleExA`, `GetModuleHandleExW`, `GetModuleHandleW`, `GetNativeSystemInfo`, `GetNumberOfConsoleInputEvents`, `GetOEMCP`, `GetOverlappedResult`, `GetProcAddress`, `GetProcessAffinityMask`, `GetProcessHeap`, `GetProcessId`, `GetProcessTimes`, `GetQueuedCompletionStatusEx`, `GetStdHandle`, `GetSystemDirectoryA`, `GetSystemDirectoryW`, `GetSystemInfo`, `GetSystemTime`, `GetSystemTimeAsFileTime`, `GetSystemTimePreciseAsFileTime`, `GetTempPathA`, `GetTempPathW`, `GetThreadContext`, `GetThreadGroupAffinity`, `GetThreadId`, `GetThreadPriority`, `GetThreadTimes`, `GetTickCount`, `GetTickCount64`, `GetTimeZoneInformation`, `GetUserDefaultLocaleName`, `GetUserPreferredUILanguages`, `GetVersion`, `GetWindowsDirectoryA`, `GetWindowsDirectoryW`, `GlobalAlloc`, `GlobalLock`, `GlobalUnlock`, `HeapAlloc`, `HeapFree`, `HeapReAlloc`, `InitOnceBeginInitialize`, `InitOnceComplete`, `InitOnceExecuteOnce`, `InitializeConditionVariable`, `InitializeCriticalSection`, `InitializeCriticalSectionAndSpinCount`, `InitializeCriticalSectionEx`, `InitializeProcThreadAttributeList`, `InitializeSRWLock`, `InterlockedPushEntrySList`, `IsDebuggerPresent`, `IsProcessorFeaturePresent`, `IsThreadAFiber`, `IsValidCodePage`, `LeaveCriticalSection`, `LoadLibraryA`, `LoadLibraryExA`, `LoadLibraryExW`, `LoadLibraryW`, `LoadResource`, `LocalFree`, `LockFileEx`, `LockResource`, `MapViewOfFile`, `Module32FirstW`, `Module32NextW`, `MoveFileExA`, `MoveFileExW`, `MulDiv`, `MultiByteToWideChar`, `OpenProcess`, `OpenThread`, `OutputDebugStringA`, `PeekConsoleInputA`, `PeekNamedPipe`, `QueryFullProcessImageNameW`, `QueryPerformanceCounter`, `QueryPerformanceFrequency`, `QueryThreadCycleTime`, `RaiseException`, `ReadConsoleA`, `ReadConsoleInputA`, `ReadConsoleInputW`, `ReadConsoleW`, `ReadFile`, `ReadFileEx`, `RegisterWaitForSingleObject`, `ReleaseMutex`, `ReleaseSRWLockExclusive`, `ReleaseSRWLockShared`, `ReleaseSemaphore`, `RemoveDirectoryW`, `ResetEvent`, `ResumeThread`, `RtlRestoreContext`, `RtlUnwindEx`, `SearchPathA`, `SetConsoleCursorInfo`, `SetConsoleCursorPosition`, `SetConsoleMode`, `SetConsoleOutputCP`, `SetConsoleTextAttribute`, `SetConsoleTitleW`, `SetCurrentDirectoryW`, `SetDllDirectoryW`, `SetEnvironmentVariableW`, `SetEvent`, `SetFileAttributesW`, `SetFileCompletionNotificationModes`, `SetFileInformationByHandle`, `SetFilePointerEx`, `SetFileTime`, `SetNamedPipeHandleState`, `SetPriorityClass`, `SetProcessAffinityMask`, `SetStdHandle`, `SetSystemTime`, `SetThreadAffinityMask`, `SetThreadContext`, `SetThreadDescription`, `SetThreadErrorMode`, `SetThreadExecutionState`, `SetThreadPriority`, `SetThreadStackGuarantee`, `SetWaitableTimer`, `SizeofResource`, `Sleep`, `SleepConditionVariableCS`, `SleepConditionVariableSRW`, `SleepEx`, `SuspendThread`, `SwitchToFiber`, `SwitchToThread`, `SystemTimeToFileTime`, `TerminateProcess`, `TlsAlloc`, `TlsFree`, `TlsGetValue`, `TlsSetValue`, `TryAcquireSRWLockExclusive`, `TryEnterCriticalSection`, `UnlockFile`, `UnlockFileEx`, `UnmapViewOfFile`, `UnregisterWait`, `UpdateProcThreadAttribute`, `VerSetConditionMask`, `VerifyVersionInfoW`, `VirtualAlloc`, `VirtualFree`, `VirtualLock`, `VirtualProtect`, `VirtualQuery`, `WaitForMultipleObjects`, `WaitForSingleObject`, `WaitForSingleObjectEx`, `WaitNamedPipeA`, `WakeAllConditionVariable`, `WakeConditionVariable`, `WideCharToMultiByte`, `WriteConsoleA`, `WriteConsoleW`, `WriteFile`, `WriteFileEx`, `lstrlenW`

**27. `ncrypt.dll`**（System，10 个）：

`BCryptCloseAlgorithmProvider`, `BCryptOpenAlgorithmProvider`, `NCryptCreatePersistedKey`, `NCryptDeleteKey`, `NCryptExportKey`, `NCryptFinalizeKey`, `NCryptFreeObject`, `NCryptImportKey`, `NCryptOpenStorageProvider`, `NCryptSetProperty`

**28. `Normaliz.dll`**（System，2 个）：

`IdnToAscii`, `IdnToUnicode`

**29. `ntdll.dll`**（System，1 个）：

`RtlNtStatusToDosError`

**30. `ole32.dll`**（System，1 个）：

`CoCreateGuid`

**31. `OLEAUT32.dll`**（System，1 个）：

`OleCreatePropertyFrame`

**32. `api-ms-win-core-path-l1-1-0.dll`**（API Set，3 个）：

`PathAllocCanonicalize`, `PathAllocCombine`, `PathCchRemoveFileSpec`

**33. `RPCRT4.dll`**（System，1 个）：

`UuidCreate`

**34. `api-ms-win-core-winrt-error-l1-1-1.dll`**（API Set，1 个）：

`RoOriginateLanguageException`

**35. `Secur32.dll`**（System，12 个）：

`AcceptSecurityContext`, `AcquireCredentialsHandleA`, `ApplyControlToken`, `DecryptMessage`, `DeleteSecurityContext`, `EncryptMessage`, `FreeContextBuffer`, `FreeCredentialsHandle`, `InitSecurityInterfaceA`, `InitializeSecurityContextA`, `QueryContextAttributesA`, `SetContextAttributesA`

**36. `SHCORE.dll`**（System，1 个）：

`GetDpiForMonitor`

**37. `SHELL32.dll`**（System，4 个）：

`DragQueryFileW`, `SHGetFolderPathW`, `SHGetKnownFolderPath`, `SHGetSpecialFolderPathA`

**38. `SHLWAPI.dll`**（System，2 个）：

`PathRemoveFileSpecW`, `SHCreateStreamOnFileA`

**39. `USER32.dll`**（System，128 个）：

`AdjustWindowRectEx`, `AdjustWindowRectExForDpi`, `BeginPaint`, `BringWindowToTop`, `CallNextHookEx`, `ClientToScreen`, `CloseClipboard`, `CloseTouchInputHandle`, `CopyIcon`, `CreatePopupMenu`, `CreateWindowExA`, `CreateWindowExW`, `DefWindowProcA`, `DefWindowProcW`, `DeleteMenu`, `DestroyCursor`, `DestroyMenu`, `DestroyWindow`, `DispatchMessageA`, `DispatchMessageW`, `DisplayConfigGetDeviceInfo`, `DrawIcon`, `EmptyClipboard`, `EnableMenuItem`, `EnableWindow`, `EndPaint`, `EnumDisplayMonitors`, `EnumDisplaySettingsW`, `EnumWindows`, `EqualRect`, `FindWindowExW`, `FindWindowW`, `FrameRect`, `GetClassNameW`, `GetClientRect`, `GetClipboardData`, `GetClipboardSequenceNumber`, `GetCursorInfo`, `GetCursorPos`, `GetDC`, `GetDesktopWindow`, `GetDisplayConfigBufferSizes`, `GetIconInfo`, `GetKeyState`, `GetKeyboardState`, `GetMenuItemCount`, `GetMenuItemInfoW`, `GetMessageA`, `GetMessageExtraInfo`, `GetMessageW`, `GetMonitorInfoW`, `GetProcessWindowStation`, `GetShellWindow`, `GetSystemMenu`, `GetSystemMetrics`, `GetSystemMetricsForDpi`, `GetTouchInputInfo`, `GetUserObjectInformationW`, `GetWindowLongPtrA`, `GetWindowLongPtrW`, `GetWindowPlacement`, `GetWindowRect`, `GetWindowTextLengthW`, `GetWindowTextW`, `GetWindowThreadProcessId`, `InflateRect`, `InsertMenuItemW`, `IsClipboardFormatAvailable`, `IsIconic`, `IsWindowVisible`, `IsZoomed`, `KillTimer`, `LoadCursorA`, `LoadCursorW`, `LoadIconW`, `MapVirtualKeyW`, `MapWindowPoints`, `MessageBoxW`, `MonitorFromPoint`, `MonitorFromRect`, `MonitorFromWindow`, `OffsetRect`, `OpenClipboard`, `PeekMessageA`, `PeekMessageW`, `PostMessageW`, `PostQuitMessage`, `PostThreadMessageA`, `PtInRect`, `QueryDisplayConfig`, `RegisterClassExW`, `RegisterClassW`, `RegisterClipboardFormatW`, `RegisterTouchWindow`, `RegisterWindowMessageW`, `ReleaseCapture`, `ReleaseDC`, `ScreenToClient`, `SendMessageA`, `SendMessageTimeoutW`, `SendMessageW`, `SendNotifyMessageW`, `SetCapture`, `SetClipboardData`, `SetCursor`, `SetFocus`, `SetLayeredWindowAttributes`, `SetRect`, `SetTimer`, `SetWinEventHook`, `SetWindowDisplayAffinity`, `SetWindowLongPtrA`, `SetWindowLongPtrW`, `SetWindowPlacement`, `SetWindowPos`, `SetWindowRgn`, `SetWindowTextW`, `SetWindowsHookExW`, `ShowWindow`, `SystemParametersInfoW`, `ToUnicode`, `TrackMouseEvent`, `TrackPopupMenuEx`, `TranslateMessage`, `UnhookWinEvent`, `UnhookWindowsHookEx`, `UnregisterClassW`, `UnregisterTouchWindow`

**40. `USERENV.dll`**（System，1 个）：

`GetUserProfileDirectoryW`

**41. `USP10.dll`**（System，4 个）：

`ScriptFreeCache`, `ScriptItemize`, `ScriptPlace`, `ScriptShape`

**42. `UxTheme.dll`**（System，1 个）：

`SetWindowTheme`

**43. `VERSION.dll`**（System，3 个）：

`GetFileVersionInfoSizeW`, `GetFileVersionInfoW`, `VerQueryValueW`

**44. `AVICAP32.dll`**（System，2 个）：

`capCreateCaptureWindowA`, `capGetDriverDescriptionA`

**45. `WS2_32.dll`**（System，31 个）：

`GetHostNameW`, `WSACloseEvent`, `WSACreateEvent`, `WSADuplicateSocketW`, `WSAEnumNetworkEvents`, `WSAEventSelect`, `WSAGetOverlappedResult`, `WSAIoctl`, `WSAPoll`, `WSARecv`, `WSARecvFrom`, `WSAResetEvent`, `WSASend`, `WSASendMsg`, `WSASendTo`, `WSASetEvent`, `WSASocketA`, `WSASocketW`, `WSAStringToAddressA`, `WSAWaitForMultipleEvents`, `freeaddrinfo`, `getaddrinfo`, `gethostbyaddr`, `gethostbyname`, `getnameinfo`, `getservbyname`, `getservbyport`, `inet_addr`, `inet_ntoa`, `inet_ntop`, `inet_pton`

**46. `WSOCK32.dll`**（System，27 个）：

`WSACleanup`, `WSAGetLastError`, `WSASetLastError`, `WSAStartup`, `__WSAFDIsSet`, `accept`, `bind`, `closesocket`, `connect`, `gethostname`, `getpeername`, `getsockname`, `getsockopt`, `htonl`, `htons`, `ioctlsocket`, `listen`, `ntohl`, `ntohs`, `recv`, `recvfrom`, `select`, `send`, `sendto`, `setsockopt`, `shutdown`, `socket`

**47. `api-ms-win-core-synch-l1-2-0.dll`**（API Set，3 个）：

`WaitOnAddress`, `WakeByAddressAll`, `WakeByAddressSingle`

**48. `api-ms-win-core-winrt-error-l1-1-0.dll`**（API Set，1 个）：

`RoOriginateErrorW`

**49. `api-ms-win-core-winrt-l1-1-0.dll`**（API Set，1 个）：

`RoGetActivationFactory`

**50. `bcryptprimitives.dll`**（System，1 个）：

`ProcessPrng`

**51. `kernel32.dll`**（System，3 个）：

`GetHandleInformation`, `SetHandleInformation`, `SetLastError`

**52. `oleaut32.dll`**（System，3 个）：

`SysAllocStringLen`, `SysFreeString`, `SysStringLen`

</details>

