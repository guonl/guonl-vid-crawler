# vidc · 本地视频与音乐下载器

粘贴链接即可下载。支持主流平台、国内站点、网易云音乐、任意网页里的视频流和需要登录的内容；带批量队列、画质/字幕/格式控制，视频和音乐分开保存、按站点和作者自动归档。提供本地 Web 界面和等价的命令行。

所有任务、索引、Cookie 都只保存在本机。

## 界面预览

以下截图使用演示数据。点击图片可查看大图。

[![视频库卡片视图，支持搜索和按站点筛选](docs/preview.png)](docs/preview.png)

| 新建下载 · 解析链接、选择画质 | 内置播放器 · 拖动进度、调整倍速 |
| --- | --- |
| [![新建视频下载](docs/new-download.png)](docs/new-download.png) | [![内置视频播放器](docs/player.png)](docs/player.png) |

点击视频库的卡片即可直接播放。服务端支持 Range 请求，拖动进度条时按需读取文件。MP4、WebM、M4A、MP3 等格式由浏览器解码，遇到不支持的格式可用系统播放器打开。

音乐库按来源筛选歌曲。右侧播放器显示封面、进度和同步歌词，支持切歌、调节音量和查看歌词翻译。

[![音乐库、独立播放器与同步歌词](docs/music.png)](docs/music.png)

## 功能

- 链接解析预览：标题、封面、时长、可选清晰度，先看后下
- 下载引擎：音视频分离流自动合并、断点续传、失败指数退避重试、限速、代理
- 任务队列：SQLite 持久化，崩溃或重启后自动恢复；全局/单站点并发控制；任务页按视频任务 / 音乐任务分类筛选
- 新建下载分区：分为「视频下载」和「音乐下载」两个页签，各自配置参数；贴错页签解析时会自动切换
- 批量下载：多行链接、播放列表/合集自动展开、重复链接去重
- 格式控制：最高画质 / 2160p / 1080p / 720p / 480p / 仅音频；mp4 / mkv / mp3 / m4a
- 音乐下载：网易云音乐、QQ 音乐单曲，登录 Cookie 下可选平台支持的最高音质（无损 FLAC / APE、320k、192k、128k），保留源格式并按歌手归档；音乐与视频分开保存（默认 `~/Downloads/vidc-music` 与 `~/Downloads/vidc`）
- 歌词与音乐播放器：下载时自动保存 `.lrc`（有翻译时存 `.tlyric.lrc`），下载前会重新拉取一次歌词；已下载的歌曲可在播放器里点「获取歌词」补齐。音乐库提供按来源筛选、搜索和专用播放器，歌词随播放进度滚动高亮，可点击歌词跳转
- 字幕：指定语言或全部，外挂下载
- 自动整理：`站点/作者/日期_标题 [ID]` 目录模板，按 ID 去重，重名自动加序号；音乐使用独立的模板 `download.music_template`
- 视频库与音乐库：SQLite 索引分开展示，关键词搜索、站点/来源下拉筛选、卡片 / 列表 / 文件夹 / 站点四种浏览方式、封面自动抓取或截帧并缓存、内置播放器在线播放（支持拖动进度）、定位到 Finder、删除到系统回收站、重建索引
- 网页嗅探：无头浏览器捕获页面里的 m3u8 / mp4 流，解析失败的站点也能下载
- Cookie 管理：从 Chrome / Edge / Safari / Firefox 读取，或直接粘贴；按站点自动匹配
- 环境诊断：ffmpeg、ffprobe、Playwright、Cookie 读取、目录权限、端口
- 界面主题：极简白 / 深空 / 暖砂 / 青屿 四套配色，左下角一键切换并记住选择
- 内置使用手册：功能说明、画质参数、命令行速查、配置位置与常见问题，带目录导航

## 安装

需要 Python 3.10+。ffmpeg 会优先使用系统安装的版本，没有时自动使用 `imageio-ffmpeg` 附带的二进制。

```bash
cd guonl-vid-crawler
python3 -m venv .venv
.venv/bin/pip install -e .
```

解析 YouTube 视频时，请确保启动 vidc 的环境能找到 Deno 或 Node.js（推荐 Node.js 24）。项目通过 `yt-dlp[default]` 安装配套的 EJS 组件。已有环境更新后请重新执行上面的安装命令并重启服务。

可选：启用网页嗅探

```bash
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
```

检查环境：

```bash
.venv/bin/vidc doctor
```

部署到服务器（systemd + Nginx + HTTPS + 安全加固）见 [docs/DEPLOY.md](docs/DEPLOY.md)。

## 快速开始

```bash
# 启动 Web 界面（默认 http://127.0.0.1:8765）
.venv/bin/vidc serve

# 或者只用命令行
.venv/bin/vidc add "https://www.bilibili.com/video/BV1xx411c7mD" -f 1080p
.venv/bin/vidc list -w
```

CLI 发现后台服务未启动时会自动拉起，所有命令与网页共用同一个任务队列。

## 命令

```bash
vidc serve [--port 8765] [--no-open]      # 启动 Web 界面
vidc add <url>... [-f 1080p|best|720p|audio] [--audio] [--container mp4]
         [--subs zh,en|all] [-o 目录] [--no-playlist]
vidc info <url>                            # 只解析，不下载
vidc list [-s 状态] [-w]                   # 任务列表，-w 实时刷新
vidc pause|resume|retry|cancel <id>
vidc rm <id> [--delete-file]
vidc sniff <url> [--wait 8] [--header "Referer: https://..."]
vidc lib search "关键词" [--site bilibili]
vidc lib rebuild                           # 扫描视频与音乐目录重建索引
vidc cookies import --site bilibili --from chrome
vidc cookies import --site bilibili --cookie "SESSDATA=xxx; bili_jct=yyy"
vidc cookies list
vidc doctor
vidc config list
vidc config set download.concurrency 4
```

## 配置

配置文件：`~/.config/vidc/config.toml`（可用 `VIDC_HOME` 环境变量改目录）。

```toml
[download]
dir = "~/Downloads/vidc"                 # 视频保存目录
music_dir = "~/Downloads/vidc-music"      # 音乐保存目录（音频自动存到这里）
template = "{site}/{uploader}/{upload_date}_{title} [{id}]"
music_template = "{site}/{uploader}/{upload_date}_{title} [{id}]"
concurrency = 3            # 全局并发
per_site_concurrency = 1   # 单站点并发，避免风控
rate_limit = ""            # 如 "5M"
retries = 3
min_free_gb = 1

[format]
default = "1080p"
container = "mp4"

[network]
proxy = ""                 # http:// 或 socks5://
timeout = 30

[tools]
ffmpeg = ""                # 留空自动查找

[cookies]
dir = "~/.config/vidc/cookies"
```

命名模板变量：`{site}` `{uploader}` `{upload_date}` `{title}` `{id}` `{ext}` `{playlist_title}`。模板不含扩展名时自动追加。`download.template` 用于视频，`download.music_template` 用于音乐；`{site}` 也是音乐来源文件夹名（如 `NeteaseMusic`）。

## 解析层

按顺序尝试，命中即返回：

1. **yt-dlp**：覆盖 YouTube、Bilibili 及上千站点，画质/字幕/播放列表开箱即用
2. **站点适配器**：`vidc/resolve/adapters/` 下的插件。
   - `douyin`：支持 `modal_id` 分享链接和视频页，用无头浏览器抓取页面播放流；会读取页面接口里的全部清晰度（1080P / 720P / 540P …），按所选画质下载对应的完整 mp4，旧视频的分离音视频流自动合并（需 Playwright + ffmpeg）
   - `netease`：网易云音乐单曲，通过网页接口读取歌曲信息、账号可用的全部音质（无损 FLAC / 320k / 192k / 128k）和歌词（LRC / 翻译 LRC），下载前刷新签名链接；完整歌曲需要导入网易云音乐 Cookie（站点名 `netease`，包含 `MUSIC_U`）
   - `qqmusic`：QQ 音乐单曲（兼容 `y.qq.com/n/ryqq/songDetail/…` 和 `n/ryqq_v2/songDetail/…`），通过 `musicu.fcg` 接口读取歌曲信息、账号可用的音质（FLAC / APE / 320k MP3 / 128k MP3 / AAC）和 LRC 歌词，下载前刷新 vkey 链接；会员音质需要导入 QQ 音乐 Cookie（站点名 `qqmusic`，包含 `uin`、`qqmusic_key`）
   - `ogvideo`：从任意网页的 Open Graph / HTML5 video 标签提取视频
3. **网页嗅探**：前两步都失败时，用无头浏览器抓取 m3u8 / mp4 直链

新增适配器只需在 `vidc/resolve/adapters/` 放一个模块：

```python
DOMAINS = ["example.com"]

def resolve(url, config):
    # 返回与 MediaInfo.to_dict() 相同结构的 dict，或 None
    ...
```

## 登录内容

1. 网页「设置 → Cookie 管理」或 `vidc cookies import`
2. 从浏览器读取需要系统授权（macOS 会弹钥匙串访问），也可以直接粘贴 Cookie 字符串
3. Cookie 按站点保存为 `~/.config/vidc/cookies/<site>.txt`，下载时自动匹配

任务因权限失败会标记为「需登录」并提示，而不是静默失败。

## 目录结构

```
vidc/
  __main__.py        CLI
  config.py          配置读写
  db.py              SQLite
  doctor.py          环境诊断
  core/
    tasks.py         任务状态机、调度、并发、重试
    downloader.py    yt-dlp 封装、进度、暂停/续传
    organizer.py     命名模板、归档、去重
    library.py       视频库 / 音乐库索引与搜索
    cookies.py       Cookie 导入与存储
  resolve/
    chain.py         解析链
    ytdlp_engine.py  yt-dlp 解析
    sniffer.py       Playwright 嗅探
    adapters/        站点适配器
  server/app.py      FastAPI + SSE
  web/               前端页面
```

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## 说明与边界

- 仅用于个人备份和你有权访问的内容。
- 不破解 DRM，不绕过付费墙；受 DRM 保护的内容会明确提示不支持。
- 抖音、小红书等平台没有稳定公开接口，适配器可能随平台改动失效；失效时用「嗅探」兜底。
- 高频请求可能触发平台风控，建议保持默认的单站点并发 1。
