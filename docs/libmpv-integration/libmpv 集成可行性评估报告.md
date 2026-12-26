# libmpv 集成可行性评估报告（入口摘要）

> 完整评估报告正文与全部实测数据、对比表、风险清单与截图索引见同目录：
> **《libmpv 集成可行性报告.md》**（与本评估报告为同一评估事项的正文，按任务书两种命名同时提供入口）。

## 一句话结论

在官方 mpv `v0.42.0` **LGPL 非 GPL 构建**下，针对 **S01E01（53.09 分钟）与 S05E01（54.42 分钟，即原失败 `Video_002` 规格）两份 HEVC Main10 + AAC 5.1 原片**分别实现了：

- 原型 A：HWND / wid 专用 Win32 子窗口嵌入 Tauri 2 三栏工作区；
- 原型 B：D3D11 Render API（`mpv_render_context_create` + `MPV_RENDER_API_TYPE_D3D11` + `mpv_d3d11_fbo` + DXGI SwapChain 上屏）。

两种独立原型均通过用户的 **5 项硬门槛验收**（A 原型 26/26 项断言通过，B 原型 26/26 项断言通过），且原片 SHA-256 / mtime 前后不变、全程 0 个 `ffmpeg/ffprobe` 转码子进程。

## 最终选型结论

- **v1 正式采用**：`HWND/wid` 专用 Win32 子窗口（`vo=gpu` + D3D11 + `hwdec=auto`，禁默认 `auto-unsafe`、不默认全片代理转码，字幕置于右侧栏 / 原生窗口矩形外规避 airspace）。
- **音频整合采用 A1**：全片 `libmpv` 原声（`mute=false` + 三 stem `<audio>` 全停），片段/试听/录音 `libmpv mute=yes` + 现有 stems WAV 漂移对齐；`mute` 必须显式路由到 libmpv，与 `video.muted` 彻底解耦。
- **时间源**：唯一 `libmpv time-pos`，后端约 20Hz 周期推送 + 离散事件即时推送，前端激活词行局部 rAF 外推（暂停/seek 不外推），绝不保留 HTML5 `<video>` 作第二时钟或第二播放器。
- **回滚基线**：`40536df`（标签 `v1.0.6-pre-libmpv`、分支 `rollback/v1.0.6-html5-baseline`）。
