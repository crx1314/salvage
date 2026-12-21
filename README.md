# 回捞 Salvage

> **删掉的，捞回来。** 把存储卡镜像拖进浏览器，自动找出被删除、被格式化后还躺在盘里的照片、视频和文档——先看缩略图和完整度，再一键下载恢复包。

[![tests](https://img.shields.io/badge/tests-51%20passed-93d6a6)](#测试)
[![python](https://img.shields.io/badge/python-3.10%2B-ff6a2b)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-MIT-f4eee2)](LICENSE)
[![offline](https://img.shields.io/badge/network-0%20requests-93d6a6)](#隐私与安全)

![回捞 Salvage 首页](assets/screenshot-landing.png)

## ⚠️ 免责声明与合法使用（使用前必读）

**回捞 Salvage 只用于恢复你自己的数据，或你已获得明确授权恢复的数据。**

- **仅限合法授权**：你必须是存储卡、设备或镜像文件的所有者，或已取得所有者明确授权；不得用于查看、提取、传播或出售他人的隐私数据。
- **禁止滥用**：不得用于盗窃数据、侵犯商业秘密、破坏或伪造证据、绕过访问控制、跟踪骚扰他人，或任何违法用途。
- **风险自担**：数据恢复可能涉及隐私、取证与知识产权等法律风险。使用本项目即表示你自行确认授权并承担全部合规责任；作者与贡献者不对数据丢失、隐私泄露、法律纠纷或任何直接 / 间接损失负责。
- **按现状提供**：本项目不附带任何明示或默示担保，也不构成法律意见。若不确定自己是否有权处理某个镜像或设备，请先取得合法授权并咨询专业人士。

完整条款见 **[DISCLAIMER.md](DISCLAIMER.md)**。继续下载、运行或分发本项目，即视为你已阅读并同意上述声明。

## 它能做什么

大多数人删掉照片后的第一反应是找「回收站」；可存储卡没有回收站。格式化、误删、剪切中断之后，文件系统只是把数据块标成「空闲」，内容往往还在盘里，只是系统不再让你看见。

回捞 Salvage 就是干这件事的本地工具：

- **拖入即扫描**：不选分区、不输入参数、不用记命令。拖进一个镜像，剩下的自动跑完。
- **先预览，再恢复**：照片缩略图、视频首帧、PDF 首页、文本片段直接铺在结果页；每个文件标出「完好 / 可修复 / 部分受损 / 仅片段」。
- **四大存储卡文件系统目录恢复**：支持 **FAT12 / FAT16 / FAT32 / exFAT**——从 2GB 以下老式 SD 卡、常见 SDHC，到 64GB+ 的 SDXC / TF / 相机 / 无人机 / 运动相机卡，都能读取删除目录项并还原原来的文件夹和长文件名（exFAT 的 UTF-16 长文件名与 emoji 也能还原）。
- **双通道找回**：既读目录项，也在空闲空间里按文件签名雕刻没有目录项的残片；目录项已经被快速格式化清掉的卡也能靠雕刻找回照片、视频和 PDF。
- **残片也能修**：尾部簇被新文件覆盖的 JPEG，保留还能解码的画面，重新封装成一张完整可看的 JPEG。
- **只读，不碰源盘**：全程只读打开源镜像，不回写；页面不引任何 CDN、字体或统计脚本，镜像只在本机处理。
- **恢复清单可审计**：下载的 ZIP 里附 `恢复清单.json`，记录原文件名、保存名、源盘偏移、原始 / 恢复大小、SHA-256 与修复说明；每项还带 `recovery_method`（`directory_entry` / `carved`）、`fragmented`（`true` / `false`）与 `integrity`（`complete` / `partial` / `truncated`），方便二次审计和统计。

| 扫描中 | 结果页 |
| --- | --- |
| ![扫描中](assets/screenshot-processing.png) | ![结果页](assets/screenshot-result.png) |

| 残缺 JPEG 详情 | 手机端 |
| --- | --- |
| ![详情灯箱](assets/screenshot-lightbox.png) | ![手机端](assets/screenshot-mobile-result.png) |

## 快速开始

### Windows 小白版（推荐给不想碰命令行的人）

从 [Releases](https://github.com/crx1314/salvage/releases/latest) 下载 Windows 便携包（当前版本为 `Salvage-Windows-v1.2.1.zip`），解压后直接双击根目录的 **`START-HERE.bat`**：

- 不需要安装 Python，也不需要联网安装依赖；Python 运行时、Pillow、PyMuPDF 都已打包在 `runtime/` 里。
- 浏览器会自动打开，点“选镜像开始”或在页面里点“第一次用？看这里，3 步就会”。
- 使用期间保持那个黑色启动窗口开着；关掉它回捞就退出。仅支持 64 位 Windows 10 / 11。
- 启动脚本把网页单文件上限设为 128 GB，并额外提示大镜像需要足够的临时磁盘空间；默认源码版仍保持 4 GiB 上限。

### 源码版（Python 3.10+）

```bash
# 1. 安装依赖
pip install -r requirements.txt        # Pillow + PyMuPDF（PDF 首页预览）

# 2. 启动本地界面（默认 127.0.0.1:8765，自动打开浏览器；被占用时端口顺延）
python -m salvage serve

# 或者：用内置演示镜像直接体验完整流程
python -m salvage demo                  # 导出到 ./回捞演示恢复结果
```

不想安装进系统？把本目录当作当前目录直接运行即可。也可以 `pip install -e .` 后用 `salvage serve`。

**没有镜像文件？** 打开界面后点「没有镜像？打开演示样本 →」。演示镜像是一张 40 MiB 的合成 FAT32 存储卡（支持 FAT12 / FAT16 / FAT32 / exFAT 四种存储卡文件系统），内置 11 个可恢复项：8 张原创胶片风照片、1 段 3.5 秒视频、1 份两页的中文租赁合同 PDF、1 份家庭账本；其中一个是尾部被覆盖后修复的 JPEG，一个是无目录项、纯靠签名雕刻找回的孤儿照片。

## 命令行

```text
salvage scan <镜像或设备> [-o 输出目录] [--json] [--report-only]
salvage serve [--port 8765] [--no-browser]
salvage demo [-o 输出目录]
salvage devices
```

- `salvage scan card.img -o 恢复结果`：扫描并把全部可恢复项写进目录，附 `恢复清单.json` 与 `扫描报告.json`；退出码 `0` 有结果、`2` 零结果、`1` 出错。
- `salvage scan card.img --json --report-only`：只输出 JSON 报告（不含 base64 预览），适合接进脚本。
- `salvage serve`：只监听 `127.0.0.1`，终端关掉服务即停止。
- `salvage devices`：Linux 下列出 `/sys/block` 中的整盘块设备；网页端对应「连接了存储卡？直接选择本机磁盘」。
- `python -m salvage --version` 查看版本。

## 怎么做出一份镜像

恢复的第一步永远是**停止往那张卡里写新东西**，然后把整张卡按字节做成镜像：

```bash
# Linux：先 lsblk 找到设备名（例如 /dev/sdb），整盘读取
sudo dd if=/dev/sdb of=card.img bs=4M status=progress conv=noerror,sync

# macOS：用原始磁盘设备 /dev/rdiskX 更快
sudo dd if=/dev/rdisk2 of=card.img bs=4m
```

Windows 可以用 [USBImager](https://bztsrc.gitlab.io/usbimager/) 或 Win32DiskImager 的「读取」功能导出 `.img`。镜像做好后，后续所有扫描都只碰这份副本，原卡放一边不要再通电写入。

## 适用边界（先看这里，避免白忙）

回捞 Salvage 不是魔法，也不是专业取证套件。以下情况它帮不上或只能帮一部分：

| 情况 | 能力 |
| --- | --- |
| **FAT12 / FAT16 / FAT32 / exFAT** 存储卡误删 | ✅ 目录项恢复（原文件名、目录路径、已删除项）+ 空闲区签名雕刻 |
| MBR / GPT 分区盘里嵌套 FAT12 / FAT16 / FAT32 / exFAT 卷 | ✅ 自动定位分区起点并识别文件系统 |
| 目录项已被快速格式化清掉、只剩文件字节 | ✅ JPEG / PNG / MP4 / MOV / PDF 原始签名雕刻 |
| JPEG 尾部被覆盖或截断 | ✅ 保留可解码画面并重封装为完整 JPEG（会损失后半段） |
| NTFS / ext4 / APFS / HFS+ 格式化 | ⚠️ 暂不解析其目录表；只能靠签名雕刻找回**没有原文件名**的媒体 / PDF，文本找不回 |
| 碎片化的已删除文件（FAT12 / FAT16 / FAT32 / exFAT） | ⚠️ 删除后簇链通常被清零，引擎按 `起始簇 → 后续连续簇` 读取；不连续时只能保住第一段或标成受损 |
| 文件已被新数据覆盖、SSD 触发 TRIM、镜像被清零 | ❌ 任何工具都救不回 |
| 网页端直接扫本机块设备 | 仅 Linux；Windows / macOS 请先制作镜像文件，或用命令行 |
| 大于 4 GiB 的镜像 | 源码版网页默认拒绝，改用 `salvage scan` 命令行（无此上限）；Windows 小白版启动脚本已把网页上限设为 128 GB，但需要本机有足够临时空间 |
| HEIC / AVIF 照片 | ⚠️ 可识别结构与尺寸，但默认 Pillow 不带 HEIC 解码器，通常没有缩略图，原文件仍可导出 |
| 加密镜像、动态 VHD / VMDK 等容器格式 | ❌ 没有对应解析，仅按普通字节尝试签名雕刻 |

另外几个具体上限：单次报告最多保留最完整的 **120** 项，最多为前 **72** 项生成预览；网页上传默认上限 **4 GiB**（可用环境变量 `SALVAGE_MAX_UPLOAD_GB` 调整，Windows 小白版设为 128 GB），单次打包最多 **200** 项；扫描会话在 **3 小时** 后过期并清理临时文件；视频首帧封面依赖 `ffmpeg`，PDF 首页预览依赖 `pymupdf`，缺了只会少预览、不影响文件导出。

## 支持的文件系统（存储卡格式）

| 文件系统 | 常见介质 | Salvage 能做的 |
| --- | --- | --- |
| **FAT12** | 早期 SD / MMC / CF 卡、小容量 U 盘（约 16MB–32MB 级卷） | 读取固定根目录区与子目录、短名 / LFN 长文件名、已删除项还原 |
| **FAT16** | 老式 SD / CF / 相机卡（常见 2GB 及以下） | 读取固定根目录区与子目录、短名 / LFN 长文件名、已删除项还原 |
| **FAT32** | 32GB 及以下 SDHC / TF / U 盘 / 相机卡 | 读取根目录簇链与子目录、短名 / LFN、已删除项还原 |
| **exFAT** | 64GB+ SDXC / TF / 运动相机 / 无人机 / 手机卡（大容量卡主流） | 解析引导区、FAT 表、根目录与子目录条目集、UTF-16 长文件名（最多 255 字符）、已删除文件条目（`0x05 / 0x40 / 0x41`）原文件名与路径还原；识别分配位图 / 大小写表等活跃元数据 |
| NTFS / ext4 / APFS / HFS+ | Windows 系统盘 / Linux / macOS 磁盘 | ⚠️ 不解析目录表；退回原始签名雕刻，找不回原文件名与文本 |

- 目录恢复与原始雕刻共用同一套完整性校验：JPEG / PNG / MP4 / MOV / PDF / 文本在恢复后都会验证结构并生成预览，绝不因为“有目录项”就直接当成完好。
- exFAT 删除文件时系统会把整个目录条目集的 InUse 位清零（`0x85 → 0x05`、`0xC0 → 0x40`、`0xC1 → 0x41`），文件名项与首簇信息仍留在目录区里；Salvage 据此还原原文件名与数据簇。只要这些目录区还没被覆盖，就能带名字找回。
- exFAT 的连续文件（NoFatChain）与 FAT 的删除项都按连续簇读取；如果文件在删除前本身就是碎片化的，只能保住第一段或标成受损，详见下方边界表。

## 支持的媒体格式与识别方式

| 类型 | 解析 / 校验方式 | 预览 |
| --- | --- | --- |
| JPEG | marker 链解析到 EOI，读取 SOF 宽高；无 EOI 时判定为截断 / 覆盖并尝试重封装 | 缩略图（640px 内 JPEG） |
| PNG | 校验 PNG 签名、IHDR、IEND 与 CRC 边界 | 缩略图 |
| MP4 / MOV | `ftyp` + ISO BMFF box 链；`mvhd` 时长、`tkhd` 分辨率；要求 `moov` + `mdat`（或 `moof`） | 首帧封面（需 ffmpeg） |
| HEIC / AVIF | `ftyp` 品牌 + `meta` / `ispe` 尺寸 | 视 Pillow 解码能力而定 |
| PDF | `%PDF-1.x` + `%%EOF`，统计 `/Type /Page` | 首页渲染（需 PyMuPDF） |
| TXT / MD / CSV / JSON / XML / LOG | 按 UTF-8（容错）解码 | 文本片段 / 全文（最多 280 字） |

每个恢复项都会带：来源（`目录项恢复` / `原始雕刻`）、偏移、簇号、原大小、可恢复大小、置信度（0–100）、完整度说明与 SHA-256。

界面把两个容易混淆的状态分开显示：

- **原名状态**：`有原文件名`（从已删除目录项还原，保留文件名与目录路径）与 `无原文件名`（没有目录项，靠文件签名雕刻找回，文件名不可考）。
- **读取连续性**：`连续读到尾`（数据簇连续读到文件结尾，没有中途被占用或截断）与 `碎片受损`（读到一半遇到活跃簇 / 卷边界 / 缺少结束标记，只保住部分数据）。

清单字段约定：

| 字段 | 取值 | 含义 |
|---|---|---|
| `recovery_method` | `directory_entry` / `carved` | 目录项还原 / 签名雕刻 |
| `fragmented` | `true` / `false` | 读取是否中途断裂 |
| `integrity` | `complete` / `partial` / `truncated` | 完整 / 部分可读 / 中途截断（如缺少结尾标记或尾部簇被覆盖） |

## 原理一图

```text
              ┌──────────────────────────────────────────────┐
 镜像 / 设备 ─▶│ ImageSource（只读 rb / O_RDONLY，流式 SHA-256）│
              └───────────────┬──────────────────────────────┘
                              ▼
        ┌─────────────────────────────────────────────┐
        │ 分区发现：直接卷 → MBR 主分区 → GPT → EBR 链 │
        └──────────────────────┬──────────────────────┘
      FAT12/16/32 或 exFAT 卷 ? │      其他文件系统
             ┌────────────────┴────────────────┐
             ▼                                 ▼
  ┌──────────────────────────┐     ┌──────────────────────────┐
  │ 目录树递归 + 文件名还原   │     │ 整盘视为空闲区            │
  │ 记录活跃簇 / 现存文件     │     │                          │
  │ 对被删除项校验格式与簇    │     │                          │
  └─────────────┬────────────┘     │                          │
                │ 占用区间 + 活跃簇 │                          │
                └────────┬─────────┴────────────┬─────────────┘
                         ▼                      ▼
              ┌──────────────────────────────────────────┐
              │ 原始签名雕刻（跳过活跃文件与已恢复区间）   │
              │ JPEG / PNG / MP4 / MOV / HEIC / PDF 去重  │
              └──────────────────┬───────────────────────┘
                                 ▼
              ┌──────────────────────────────────────────┐
              │ 完整性分级 → 排序 → 预览 → 报告 / ZIP 导出 │
              └──────────────────────────────────────────┘
```

几个实现上的小坚持：

- **只读是结构性的**：`ImageSource` 只提供 `read_at / iter_chunks / sha256`，打开路径只用 `rb` 或 `O_RDONLY`。没有「小心别写」这种注释约定。
- **雕刻不重复造轮子**：目录恢复已经认领的偏移和活跃文件区间会从雕刻范围里扣掉，报告里不会出现同一张照片的克隆。
- **置信度是分级的，不是玄学**：完整 EOI / IEND / PDF EOF = 95+；尾部被覆盖后重建 = 72；截断或仅有前缀 = 40–60；只有残片 = 25–40。详情里会写明原因。
- **删除后的首字符**：FAT12 / FAT16 / FAT32 短名首字节被系统改写为 `0xE5` 后无法恢复，界面会显示 `_MG_2041.JPG` 并说明；带 LFN 长文件名的文件（如 `生日蛋糕_2026.jpg`）可完整还原。exFAT 的文件名全部是 UTF-16 文件名项，删除后通常可完整还原中文、长文件名和 emoji。
- **前端零依赖**：没有 React、没有打包器、没有外部字体。`index.html + styles.css + app.js + favicon.svg` 四个文件，由 Python 标准库 HTTP 服务托管，CSP 默认拒绝一切站外资源。

## 隐私与安全

- 服务只绑定 `127.0.0.1`，不向局域网开放；页面没有任何外部请求。
- 上传的镜像暂存在系统临时目录的随机子目录里，3 小时过期或服务退出时清理；打包出的 ZIP 发送完即删。
- 严格 CSP（`script-src 'self'`、`connect-src 'self'`、无 `eval`）、`nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`。
- `POST` 接口检查 `Origin`；块设备接口只允许本次枚举出的 `/dev/*`，拒绝任意路径。
- 所有镜像内文本（文件名、文本预览等）只用 `textContent` 写入页面，不拼 HTML。

更多边界与漏洞报告方式见 [SECURITY.md](SECURITY.md)。

## 测试

```bash
# 全部测试；未安装 Playwright / Chromium 时浏览器端到端自动跳过
python -m unittest discover -s tests -v

# 只跑引擎 + HTTP + CLI
python -m unittest tests.test_engine tests.test_server -v

# 浏览器端到端（Playwright；可用环境变量 SALVAGE_CHROMIUM 指定 Chromium 路径）
python -m unittest tests.test_e2e -v
```

当前共 **51** 项测试：

- `tests/test_engine.py`（23 项）：JPEG / PNG / MP4 / PDF 解析与截断、残缺 JPEG 重封装、区间合并、自建 FAT32 镜像的目录恢复 / LFN / 活跃文件排除 / 部分覆盖修复 / 孤儿雕刻、**文件头被覆盖的已删除图片不再误报为完好**、**exFAT 目录项恢复（中文长文件名 / emoji / 子目录 / 活跃文件排除 / 尾部覆盖修复 / 文件头覆盖降级 / MBR 分区嵌套 / 损坏引导区回退）**、**FAT12 与 FAT16 目录恢复及 MBR 分区嵌套**、排序与上限、零结果、ZIP 与目录导出、演示镜像全量断言。
- `tests/test_server.py`（19 项）：静态资源与安全头、路径穿越 404、`Origin` 校验、演示扫描与恢复包回环、全部错误码、设备白名单、上传 label 清洗、4 GiB 默认上限与环境变量放宽分支、会话过期清理、CLI 四个子命令与 `serve` 启动自检。
- `tests/test_e2e.py`（9 项）：真实 Chromium 下自动扫描演示、筛选 / 全选 / 详情面板、灯箱与真实下载 ZIP 校验、文件选择上传、拖拽零结果与重试、取消扫描与默认文案复位、移动端 390px / 320px 布局与灯箱视口校验、**小白三步引导弹层**（打开 / Esc / 弹层内直接看演示 / 手机不溢出）。

`assets/` 中截图可用 `python scripts/capture_screenshots.py` 重现（需要 Playwright + Chromium）。CI 配置在 `.github/workflows/tests.yml`。

除了合成镜像测试，还在 Linux 虚拟机里用系统真实工具做过端到端实测：

- **FAT32**（v1.0.1）：`mkfs.vfat` 创建 64 MiB FAT32 卷、`mtools` 写入照片 / 视频 / PDF / 文本并删除，删除 7 项后全部原样捞回（字节级 SHA-256 一致）；快速格式化后再靠原始签名雕刻找回 10 张 JPEG、1 段 MP4 和 1 份 PDF；人为覆盖已删除文件的后半段后，残缺 JPEG 被重封装修复，文件头被覆盖的图片则被标成残片而不是误报完好。
- **FAT12 / FAT16**（v1.2.0）：`mkfs.vfat -F 12 / -F 16` 创建真实卷，用 `mtools` 写入照片与中文长文件名文本后 `mdel` 删除，3 项全部带原文件名 / 目录路径找回并验证图像与文本预览。
- **exFAT**（v1.2.0）：`mkfs.exfat`（exfatprogs 1.1.3）创建 16 MiB 真实 exFAT 卷，Salvage 识别出卷标、`root_cluster` 与全部元数据；测试用 `ExfatBuilder` 生成的带已删除条目 exFAT 镜像经 `fsck.exfat` 检查为 `clean`（directories 3, files 1），证明测试镜像符合 exFAT 结构规范。

## 制作演示镜像

```bash
python scripts/make_demo_image.py
```

脚本用 `Fat32Builder` 从零构造 40 MiB FAT32 卷（真实 BPB / FSInfo / FAT 表 / LFN / 子目录），把 `scripts/demo_src/` 里的 9 张原创照片写入删除项与孤儿区，并用 `ffmpeg` + `pymupdf` 生成视频与合同 PDF。想自己造测试盘可以看 `examples/build_demo_card.py`。

## 项目结构

```text
salvage/
├── salvage/                 # Python 包
│   ├── web/                 # 零框架前端（index.html / styles.css / app.js / favicon.svg）
│   ├── source.py            # 只读字节源
│   ├── fat.py               # FAT12 / FAT16 / FAT32 / 分区 / 目录项 / LFN
│   ├── exfat.py             # exFAT 卷发现 / 目录条目集 / 删除文件解析
│   ├── fatbuild.py          # 测试与演示用 FAT32 / FAT16 / FAT12 镜像构建器
│   ├── exfatbuild.py        # 测试用 exFAT 镜像构建器（fsck.exfat 校验通过）
│   ├── carver.py            # 原始签名雕刻
│   ├── formats.py           # 格式解析、预览与 JPEG 修复
│   ├── engine.py            # 扫描引擎与报告
│   ├── export.py            # 目录 / ZIP / 恢复清单
│   ├── server.py            # 本地 HTTP 服务
│   ├── cli.py, __main__.py  # 命令行
│   └── demo.img             # 40 MiB 演示镜像
├── tests/                   # unittest：引擎 / 服务 / CLI / Playwright E2E
├── scripts/                 # 演示镜像生成、截图脚本与素材
├── examples/                # 自己制作测试镜像的示例
├── assets/                  # README 截图
├── pyproject.toml, requirements*.txt, Makefile
├── README.md, CONTRIBUTING.md, SECURITY.md, CHANGELOG.md, LICENSE
└── .github/workflows/tests.yml
```

## 路线图

- [x] FAT12 / FAT16 目录项解析（老式 SD / CF 卡）
- [x] exFAT 目录项解析（64GB+ SDXC / TF / 大容量存储卡主流格式）
- [ ] NTFS 目录恢复（`$MFT` 中未分配的文件记录）
- [ ] ext4 / APFS / HFS+ 目录恢复（桌面磁盘系统，暂由原始雕刻覆盖）
- [ ] 已删除碎片化文件的多段簇链重建（FAT / exFAT）
- [ ] 更多签名：WebP、GIF、BMP、WAV/MP3、ZIP/DOCX/XLSX
- [ ] 碎片化 JPEG 的连续可解码段重组
- [ ] 大镜像分块索引与断点续扫，进一步降低大镜像扫描等待时间
- [ ] 英文界面与更多语言
- [ ] 可选的只读校验：恢复后逐项复验可解码性

## 常见问题

**为什么扫出来名字变成 `_MG_2041.JPG`，前面少了一个字母？**
FAT 文件系统删除短文件名时会把第一个字节改成 `0xE5` 表示「已删除」，原字符信息就丢了。带长文件名（LFN）的文件能完整还原；短名文件只能用 `_` 占位并在说明里告诉你。

**「可修复」和「完好」有什么区别？**
「完好」是原始字节完整、通过格式校验；「可修复」是尾部数据被覆盖或缺失，但前面的画面仍可解码，回捞把它重新封装成了一张能打开的 JPEG，下载到的是修复版，会比原文件小。

**为什么扫描快，但点下载要等一两秒？**
扫描演示镜像约 0.8 秒；打包时要在服务端从源镜像重新读取选中项、修复残缺 JPEG、算 SHA-256 并写 ZIP，11 项大约 0.1–0.3 秒，数据更大时按实际字节数花时间。

**会不会改写我的源镜像？**
不会。引擎只读打开；网页上传是把字节流复制到临时目录里再扫描，源文件只被浏览器读取。唯一会写的只有临时目录和你主动下载的恢复包。

**Linux 下为什么网页里看不到「本机磁盘」？**
服务需要当前用户对 `/dev/sdX` 有读权限，而且只枚举 `/sys/block` 中实际存在设备节点的整盘（跳过 loop、dm、ram 等）。普通用户通常读不了块设备，建议先制作镜像再上传，或者 `sudo python -m salvage serve` / 用命令行 `sudo salvage scan /dev/sdb`。

**这和 PhotoRec 有什么区别？**
PhotoRec 很强，但它偏向命令行、按类型批量吐文件，且不负责把原始目录结构和缩略图先摆给你看。Salvage 的定位是：面向普通人的本地图形界面、只读、先预览再恢复、直接产出带清单的 ZIP。二者都救不回被覆盖的数据。

## 免责声明

本工具仅用于恢复你本人拥有或已获明确授权的存储介质。请勿用于侵犯他人隐私或未经授权的数据提取。数据恢复存在不确定性：请保留源镜像、把恢复结果另存到**另一块**磁盘，并在确认文件无误前不要格式化或复用原卡。

## 许可证

[MIT](LICENSE) © 2026 Salvage contributors