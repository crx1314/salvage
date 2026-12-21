# 参与回捞 Salvage

先说结论：**先保住数据，再谈代码。** 如果你在修恢复算法，请只用自己制作的测试镜像或明确授权的介质，不要拿别人正在用的存储卡做实验。

## 开发环境

- Python 3.10+
- `pip install -r requirements-dev.txt`
- 可选：`ffmpeg`（视频首帧封面）、`playwright` + Chromium（端到端测试）
- 运行：`python -m salvage serve --no-browser --port 8765`
- 测试：`python -m unittest discover -s tests -v`（缺少 Playwright/Chromium 时端到端测试自动跳过）

## 代码地图

| 文件 | 职责 |
| --- | --- |
| `salvage/source.py` | 只读字节源 `ImageSource` / `WindowSource`，绝不写源 |
| `salvage/fat.py` | FAT12 / FAT16 / FAT32 引导扇区校验、MBR/GPT/EBR 分区解析、目录项 / LFN / 活跃文件扫描、卷发现 |
| `salvage/exfat.py` | exFAT 引导扇区校验、FAT 表、目录条目集、UTF-16 文件名与已删除文件扫描 |
| `salvage/fatbuild.py`、`salvage/exfatbuild.py` | 测试用 FAT12 / FAT16 / FAT32 / exFAT 镜像构建器 |
| `salvage/carver.py` | 在非活跃区间按文件签名雕刻，跳过重复区间 |
| `salvage/formats.py` | JPEG / PNG / MP4 / MOV / HEIC / PDF 解析、预览、残缺 JPEG 重封装 |
| `salvage/engine.py` | 汇总为前端与 CLI 共用的扫描报告 |
| `salvage/export.py` | 安全文件名、ZIP 恢复包、恢复清单（SHA-256 / 偏移 / 原大小） |
| `salvage/server.py` | 仅监听 `127.0.0.1` 的本地 HTTP 服务与静态页面 |
| `salvage/cli.py` | `scan` / `serve` / `demo` / `devices` 子命令 |
| `salvage/web/` | 无框架、无外部请求的暗房风前端 |

## 改动的硬约束

1. **只读**：除临时目录与导出目录外，任何代码路径都不得以写模式打开源镜像或源设备。
2. **离线**：页面不得引入 CDN、外部字体、统计脚本或任何外发请求。
3. **不求人**：不引入 Node 构建链；前端保持原生 ES2020 + CSS，能直接由 Python 标准库 HTTP 服务托管。
4. **不信任输入**：镜像里的文件名、PDF 文本、EXIF 等都可能恶意，前端展示一律用 `textContent`；服务端不拼命令、不执行镜像内任何代码。
5. **不夸大能力**：改了解析/雕刻逻辑，同步更新 README 的「适用边界」和测试。

## 加一种新格式？

媒体格式：在 `formats.py` 里按已有 `parse_*` 的风格实现：接收支持 `.read_at()` 的源与 `(start, limit)`，**必须做尺寸和偏移上限校验**，返回完整度与结束偏移。然后在 `carver.py` 里登记签名，并在 `engine.py` 的类型 / 预览分支里接入，最后在 `tests/test_engine.py` 增加完整 + 截断两个用例。

文件系统：在对应解析模块里实现引导扇区自洽校验、`report_info()`、`cluster_offset()` 与目录扫描，返回 `FatScan`（记录、活跃簇集合、活跃字节区间）；在 `fat.py` 的 `_detect_volume()` 接入探测顺序，并在 `engine.py` 里按卷类型调用解析器；同时补测试镜像构建器与带删除项 / 覆盖 / 分区嵌套的用例。

## 提交

- 一个 PR 只做一件事；
- 附上你实际跑过的测试命令与输出摘要；
- 如果改了 UI，请同时更新 `assets/` 截图并检查 390px / 320px 窄屏不横向溢出；
- 提交信息用中文或英文都可以，说清楚「为什么」比「改了什么」更重要。