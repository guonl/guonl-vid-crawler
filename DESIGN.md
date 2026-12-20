# 视频爬虫下载器：需求分析与设计

版本：v0.1（设计稿）
日期：2026-12-17
工作名：**vidc**（video collector）

---

## 1. 定位

一个跑在本机的视频下载工具：**粘贴链接即可下载**，支持批量与队列，能选画质/字幕/格式，下载后按内容自动归档，同时提供和 Web 界面完全等价的一套命令行。

不做云端、不做账号体系、不上传任何数据。所有任务、索引、Cookie 都只存在本机。

### 明确不做的事

- 不破解 DRM、不绕过付费墙。付费/登录内容只使用**用户自己已登录的 Cookie** 下载其有权访问的流。
- 不做"上传/分发"，不做去水印侵权分发，不内建代理池规避风控。
- 不追求"全网 100% 支持"，而是把**解析层做成可插拔**，覆盖主流平台 + 通用嗅探兜底。

---

## 2. 用户与典型场景

| 场景 | 流程 | 关键诉求 |
|---|---|---|
| 单条视频 | 粘贴链接 → 预览可选清晰度 → 下载 | 快、一步到位 |
| 批量/合集 | 粘贴几十条链接或一个播放列表 → 全选 → 入队 | 并发、失败不拖垮整批 |
| UP 主归档 | 填主页链接 → 抓列表 → 按 UP 主建目录 | 命名规则、去重 |
| 网页里的视频 | 某些站点解析不了，开启"嗅探" | 抓到 m3u8/mp4 直链后能下载 |
| 登录内容 | 导入浏览器 Cookie → 下载 | Cookie 按站点管理、失效提示 |
| 找已下载的片子 | 打开媒体库搜索 | 索引、封面、快速定位文件 |

---

## 3. 功能需求（按优先级）

### P0 — 第一版必须有

1. **链接解析预览**：粘贴 URL 后解析出标题、时长、封面、可选格式/清晰度，先看后下。
2. **下载引擎**：音视频分离流自动合并；断点续传；失败自动重试（指数退避）；速率限制。
3. **任务队列**：持久化到 SQLite；状态机 排队→解析→下载→合并→完成/失败/暂停/取消；重启后未完成任务可恢复。
4. **并发控制**：全局并发数、单站点并发数可配；下载中可暂停/恢复。
5. **格式控制**：分辨率预设（最高/1080p/720p/仅音频）；容器（mp4/mkv）；纯音频提取（mp3/m4a/flac）；字幕（内嵌/外挂/全部语言）；封面与元数据写入。
6. **批量导入**：多行链接、播放列表/合集展开、从文本文件导入、链接去重。
7. **自动整理**：目录与文件名模板；按站点/作者/日期归档；冲突自动加序号。
8. **Web 界面**：新建下载、任务列表（进度条/速度/剩余时间）、媒体库、设置。
9. **CLI**：新增/查看/暂停/恢复/删除、启动服务、导入 Cookie、诊断。
10. **本地化存储**：配置 `config.toml`，任务与媒体索引在 SQLite，下载文件在用户指定目录。

### P1 — 强化

11. **通用嗅探器**：无头浏览器打开页面，捕获网络请求，识别 m3u8/mp4/分片流，列出候选让用户选；支持自定义 header（Referer/UA）。
12. **站点适配器插件**：`adapters/` 目录下放 Python 模块，实现统一接口；启动时热加载；适配器可单独启停。
13. **Cookie 管理**：从 Chrome/Edge/Safari/Firefox 导入；手动粘贴 Cookie 串；按站点保存；过期检测与提示。
14. **媒体库增强**：关键词搜索、按站点/作者/时间筛选、封面墙、一键打开所在目录、缺失文件检测。
15. **质量校验**：下载完成后 ffprobe 校验时长/流完整性，损坏则标记并重试。
16. **空间与磁盘保护**：下载前估算大小、磁盘余量检查、最小剩余空间阈值。
17. **代理支持**：HTTP/SOCKS5 代理，按任务或全局。

### P2 — 以后再加

18. 定时/订阅追更（当前未选，保留接口）
19. 下载字幕自动翻译、AI 摘要
20. 多设备同步（需服务端，超范围）
21. 移动端页面适配

---

## 4. 非功能需求

- **可靠**：进程被杀后重启，任务不丢、已下载分片不重下。
- **可诊断**：失败任务给出可读原因（解析失败/403/Cookie 失效/磁盘满/合并失败）和原始日志。
- **隐私**：纯本地，无遥测；Cookie 加密落盘或至少权限 600。
- **低打扰**：空闲时几乎不占 CPU；下载限速可设。
- **跨平台**：macOS 优先，Windows/Linux 兼容。
- **可扩展**：新增站点不改核心代码。

---

## 5. 总体架构

```
┌──────────────────────────────────────────────────────────┐
│  入口层                                                    │
│   Web UI (浏览器)          CLI (vidc ...)                  │
│        └──────────┬──────────────┘                        │
│                 HTTP / 本地 IPC                            │
├──────────────────────────────────────────────────────────┤
│  服务层  FastAPI                                           │
│   /api/tasks  /api/resolve  /api/library  /api/settings   │
│   /api/events (SSE 实时进度)  /api/sniff                   │
├──────────────────────────────────────────────────────────┤
│  核心层                                                    │
│   TaskManager(状态机/并发/重试)  │  Library(索引/搜索)      │
│   Downloader(进度/续传/限速)      │  CookieStore           │
│   Organizer(模板/命名/冲突处理)   │  Config               │
├──────────────────────────────────────────────────────────┤
│  解析层（可插拔链）                                        │
│   ① yt-dlp 引擎（主）                                      │
│   ② 站点适配器 adapters/*.py（补充）                        │
│   ③ 通用嗅探器 Playwright（兜底）                           │
├──────────────────────────────────────────────────────────┤
│  工具层  ffmpeg / ffprobe（合并、转码、校验）               │
├──────────────────────────────────────────────────────────┤
│  存储  SQLite(tasks/media/sites) · config.toml · 文件系统   │
└──────────────────────────────────────────────────────────┘
```

### 为什么这样分层

- **yt-dlp 作为主引擎**：它已经覆盖 YouTube、Bilibili、大量国内站点，且持续维护。自己从零写解析器是重复造轮子且注定维护不动。
- **适配器层**：只补 yt-dlp 不支持的站点或抖音/小红书这类需要特殊接口的，接口约定清楚，坏一个不影响全局。
- **嗅探层兜底**：任何网页里的视频，只要能播放就能抓到流地址，这是"通用"的关键。
- **核心层与入口解耦**：Web 和 CLI 调同一套 API，避免两份逻辑。

---

## 6. 解析层设计（重点）

统一的返回结构 `MediaInfo`：

```python
MediaInfo(
  source_id, site, title, uploader, duration, thumbnail,
  formats=[Format(id, container, resolution, vcodec, acodec, filesize, is_audio_only)],
  is_playlist, entries=[MediaInfo...],
  subtitles={lang: [...]}, extra={}
)
```

**解析链**：按顺序尝试，命中即返回；全部失败则提示"可尝试嗅探"。

1. `yt_dlp.YoutubeDL.extract_info(url, download=False)` — 走 Python API 而非子进程，便于拿进度钩子和统一异常。
2. `adapters` 中标明支持该域名的模块。
3. 若用户显式点了"嗅探"，或无解析结果 → 启动 Playwright 打开页面，监听 `request` 事件，收集 `Content-Type: video/*` 或 URL 含 `.m3u8/.mpd/.mp4` 的请求，去重后列出候选。

**Cookie 与登录**：
- Cookie 按域名存在 `cookies/<site>.txt`（Netscape 格式，yt-dlp 原生支持）。
- 导入方式：`vidc cookies import --from chrome`（用 browser-cookie3 读浏览器库）、粘贴 Cookie 头、或手填。
- 提供给 yt-dlp 的 `cookiefile` 与嗅探器的 `context.add_cookies`。
- 检测到 403/登录页时，任务标记 `NEED_LOGIN` 并提示"该站点 Cookie 可能失效"。

**平台差异处理**：

| 来源 | 路线 |
|---|---|
| YouTube | yt-dlp 原生 |
| B 站 | yt-dlp 原生（需 Cookie 才能拿高清/大会员清晰度） |
| 抖音/快手/小红书 | 优先找现成 yt-dlp 提取器；不行则适配器调公开分享接口 / 嗅探 |
| 微博 | 适配器解析页面 `og:video` / 播放接口 |
| 任意网页 | 嗅探 |
| 付费课程 | Cookie + yt-dlp / 嗅探，仅限用户已购内容 |

---

## 7. 任务与下载引擎

**状态机**

```
PENDING → RESOLVING → QUEUED → DOWNLOADING → MERGING → COMPLETED
                       ↑            ↓
                    PAUSED ←────────┘
                       ↓
                    FAILED (可重试) / CANCELED
```

**调度**
- 全局并发默认 3；单站点默认 1（避免风控）；可调。
- 任务表字段：`id, url, status, site, title, format_selector, output_path, progress, speed, eta, retries, error, created_at, updated_at`。
- 重试：最多 3 次，指数退避；凡是 HTTP 5xx/超时/分片失败才重试，403/404/DRM 不重试。
- 暂停：yt-dlp 通过取消当前 download 并保留 `.part` 实现，恢复时从断点继续。

**合并与后处理**
- `ffmpeg -c copy` 合并 video+audio，优先 mp4；用户选 mkv 则在容器不支持时自动转封装。
- 纯音频：`-vn -c:a libmp3lame/-c:a aac`。
- 字幕：`--write-subs` 外挂，或多语言外挂；需要内嵌时用 ffmpeg `-c:s mov_text`。
- 元数据：`--embed-thumbnail --embed-metadata`。

**校验**
- 完成后 `ffprobe` 读时长和流；与解析结果时长偏差 > 5% 视为异常，标记 `SUSPECT`。

---

## 8. 存储与自动整理

**目录模板**（可在设置中改）：

```
{download_dir}/{site}/{uploader}/{upload_date}_{title} [{id}].{ext}
```

- 文件名清洗：非法字符替换、长度截断、Windows 保留名处理。
- 冲突：已存在同 ID 且大小一致 → 视为重复，跳过（P0）或覆盖（可配）。
- 播放列表：`{uploader}/{playlist_title}/{index:02d}_{title}.mp4`。

**媒体索引**（SQLite `media` 表）：`id, site, title, uploader, duration, path, size, format, downloaded_at, thumbnail_path`。
媒体库搜索走这张表，不扫盘；另有"重建索引"可全盘扫描恢复。

---

## 9. Web 界面设计

单页应用，左侧导航，右上角全局任务状态。

### 页面

1. **新建下载**
   - 大输入框：支持一次粘贴多行链接；自动识别播放列表并提示展开。
   - 解析结果卡片：封面、标题、时长、清晰度下拉（含"仅音频"）、字幕多选、保存目录、命名预览。
   - "全部加入队列" / "仅下载选中"。
2. **任务**
   - 列表：状态徽标、进度条、速度、预计剩余、站点图标。
   - 行内操作：暂停/继续/重试/打开文件/删除记录。
   - 顶部：全部暂停、全部重试失败、清除已完成、并发设置。
   - 展开行可见实时日志尾部。
3. **媒体库**
   - 封面网格 + 列表切换；搜索框；站点/作者/时间筛选；点击播放（本地文件用系统播放器打开）；显示文件路径。
4. **嗅探**
   - 输入 URL → 打开无头浏览器 → 等待 → 列出捕获的媒体流（分辨率、类型、大小）→ 选一个直接建任务。
   - 高级：自定义 Referer/UA/Cookie、等待时长。
5. **设置**
   - 下载目录、命名模板、并发数、限速、代理、ffmpeg 路径、Cookie 管理（按站点列表 + 导入/删除/测试）、适配器启停。
6. **诊断**
   - 依赖检查（ffmpeg/ffprobe/浏览器内核）、版本、最近错误日志导出。

### 交互细节
- 进度用 SSE（`/api/events`）推送，断线自动重连，不轮询。
- 任务操作乐观更新，服务端确认后回填。
- 所有失败给出"为什么 + 怎么办"的中文提示，而不是堆栈。

---

## 10. CLI 设计

```bash
vidc serve [--port 8765] [--open]            # 启动 Web 界面
vidc add <url>... [-f 1080p|best|audio] [-o DIR] [--subs zh,en] [--playlist]
vidc list [--status failed|active|done] [-w]  # -w 实时刷新
vidc pause <id> | resume <id> | retry <id> | rm <id>
vidc info <url>                               # 只解析不下
vidc sniff <url> [--header K:V]... [--wait 8]
vidc cookies import --from chrome --site bilibili
vidc cookies list | test <site>
vidc lib search "<kw>" [--open]
vidc doctor                                    # 依赖自检
vidc config get/set <key> <value>
```

CLI 与 Web 共用一个本地服务：CLI 检测到服务未启动时自动拉起后台服务，再通过 HTTP 调用；这样任务状态始终单一来源，不会出现 CLI 和界面看到两份队列。

---

## 11. 配置

`~/.config/vidc/config.toml`：

```toml
[download]
dir = "~/Downloads/vidc"
template = "{site}/{uploader}/{upload_date}_{title} [{id}]"
concurrency = 3
per_site_concurrency = 1
rate_limit = ""            # 如 "5M"
retries = 3

[format]
default = "1080p"          # best | 1080p | 720p | audio
container = "mp4"
write_subs = true
embed_thumbnail = true

[network]
proxy = ""
timeout = 30

[tools]
ffmpeg = ""                # 空则自动查找/下载

[cookies]
dir = "~/.config/vidc/cookies"
```

站点级覆盖：`[sites.bilibili] cookie = "..." concurrency = 1`。

---

## 12. 技术选型

| 组件 | 选择 | 理由 |
|---|---|---|
| 语言 | Python 3.11 | yt-dlp 原生生态，开发快 |
| 解析 | yt-dlp（Python API） | 覆盖面最大、维护活跃 |
| Web 服务 | FastAPI + uvicorn | 轻、异步、SSE 方便 |
| 前端 | 原生 HTML/CSS/JS 单页 | 免构建、启动快、易改 |
| 数据库 | SQLite（WAL） | 零部署、事务可靠 |
| 合并/转码 | ffmpeg / ffprobe | 事实标准；首次启动检测，缺失则引导安装 |
| 嗅探 | Playwright + Chromium | 能处理 JS 渲染和登录态 |
| Cookie | browser-cookie3 | 读取本机浏览器 Cookie |
| CLI | Typer | 参数友好、自动补全 |
| 打包 | 先用 venv + 启动脚本，稳定后 PyInstaller | 分阶段降低复杂度 |

---

## 13. 代码结构

```
vidc/
  __main__.py          # CLI 入口
  config.py
  db.py                # SQLite schema + DAO
  models.py            # MediaInfo / Task / Format
  core/
    task_manager.py    # 状态机、调度、并发
    downloader.py      # yt-dlp 封装、进度、续传
    organizer.py       # 模板、命名、冲突
    library.py         # 索引、搜索
    cookies.py
  resolve/
    chain.py           # 解析链调度
    ytdlp_engine.py
    sniffer.py         # Playwright
    adapters/
      __init__.py      # 注册/加载
      weibo.py         # 示例
  server/
    app.py             # FastAPI
    routes_*.py
  web/
    index.html app.js style.css
tests/
```

---

## 14. 里程碑

| 阶段 | 内容 | 验收 |
|---|---|---|
| M1 内核 | 配置/DB/解析链(yt-dlp)/下载/合并/CLI add·list | `vidc add` 能下一条 B 站 1080p |
| M2 服务 | FastAPI + 任务队列 + SSE + 基础 Web 页 | 浏览器粘贴链接下载，进度实时 |
| M3 体验 | 格式/字幕/模板/媒体库/并发/重试/暂停 | 批量 20 条，失败可重试，目录符合模板 |
| M4 覆盖 | 嗅探器 + 适配器框架 + Cookie 管理 | 非主流网页可嗅探下载；登录内容可下 |
| M5 打磨 | doctor、日志、打包、单测、跨平台验证 | 新机器一条命令装好可用 |

---

## 15. 风险与限制（需提前对齐）

1. **平台接口变动**：抖音/小红书等无公开稳定接口，适配器会失效。对策：适配器独立、失败可诊断、优先嗅探兜底。
2. **DRM 内容无法下载**：Netflix、部分课程平台的 Widevine 内容技术上不做破解，工具会明确提示"受 DRM 保护，不支持"。
3. **Cookie 与账号风险**：高频请求可能触发风控。对策：单站点低并发、可配限速、默认礼貌间隔。
4. **法律边界**：仅用于个人备份与已授权内容；不在工具内提供绕过付费/版权保护的机制。
5. **ffmpeg 依赖**：首次使用需安装；提供 `vidc doctor` 检测与一键安装指引。
6. **磁盘占用**：大合集可能几十 GB；下载前估算并检查余量。

---

## 16. 下一步

按 M1 → M2 顺序实现。建议第一步先落地"配置 + SQLite + 解析链 + 单任务下载 + CLI"，跑通一条真实链接后再接 Web 界面。
