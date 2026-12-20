# 部署说明

vidc 是单机应用：一个 Python 进程同时提供 Web 界面、HTTP API、任务调度和下载。没有内置账号体系，**默认只监听 `127.0.0.1`**，适合装在自己的电脑或内网服务器上。

本文分两部分：[本地部署](#一本地部署)（macOS / Linux / Windows 桌面）和 [服务器部署](#二服务器部署)（Linux + systemd + Nginx）。

---

## 0. 先了解这几个位置

| 内容 | 默认位置 | 说明 |
| --- | --- | --- |
| 应用数据目录 | `~/.config/vidc` | 由环境变量 `VIDC_HOME` 决定 |
| 配置文件 | `$VIDC_HOME/config.toml` | 可用 `VIDC_CONFIG` 单独指定 |
| 数据库 | `$VIDC_HOME/vidc.db` | 任务队列 + 媒体库索引（SQLite WAL，会同时存在 `-wal` / `-shm`） |
| Cookie | `$VIDC_HOME/cookies/<站点>.txt` | 登录内容用 |
| 下载目录 | `~/Downloads/vidc` | 由 `download.dir` 决定 |
| 端口 | `127.0.0.1:8765` | 由 `server.host` / `server.port` 决定 |

备份只需要这三样：`$VIDC_HOME` 整个目录、下载目录、`config.toml`（就在 `$VIDC_HOME` 里）。数据库没有手工迁移步骤，程序启动时会自动建表。

---

## 一、本地部署

### 1.1 macOS

```bash
# 1) 依赖
brew install python@3.11 ffmpeg

# 2) 代码和虚拟环境
cd ~/Documents/workspace            # 换成你的路径
git clone <repo> guonl-vid-crawler  # 已有代码则跳过
cd guonl-vid-crawler
python3.11 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e .

# 3) 可选：启用网页嗅探 / 抖音适配器（需要 Chromium）
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium

# 4) 体检
.venv/bin/vidc doctor

# 5) 启动
.venv/bin/vidc serve
```

浏览器会自动打开 `http://127.0.0.1:8765`。想用命令行：`.venv/bin/vidc add "链接" -f 1080p`，服务没启动时 CLI 会自动拉起一个后台服务。

Apple Silicon 上 Homebrew 在 `/opt/homebrew`，`ffmpeg`、`ffprobe` 会一起装好；`vidc doctor` 里两项都显示「正常」即可。

### 1.2 Linux 桌面（Ubuntu / Debian 为例）

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ffmpeg

cd ~/guonl-vid-crawler
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e .
.venv/bin/vidc doctor
.venv/bin/vidc serve
```

其他发行版把 `apt install` 换成 `dnf install python3 python3-pip ffmpeg` 即可。

### 1.3 Windows

```powershell
winget install Python.Python.3.12
winget install Gyan.FFmpeg

cd $HOME\guonl-vid-crawler
py -3 -m venv .venv
.venv\Scripts\pip install -U pip
.venv\Scripts\pip install -e .
.venv\Scripts\vidc doctor
.venv\Scripts\vidc serve
```

如果不想污染用户目录，先设置数据目录：

```powershell
setx VIDC_HOME "D:\vidc-data"
```

（设置后重开终端生效。）

### 1.4 常用参数

```bash
vidc serve --port 9000        # 换端口
vidc serve --host 0.0.0.0     # 允许局域网访问（注意下面的安全提醒）
vidc serve --no-open          # 不自动开浏览器，适合放进启动脚本
```

也可以写进配置，之后 `vidc serve` 直接生效：

```bash
vidc config set server.port 9000
vidc config set download.dir "~/Videos/vidc"
```

### 1.5 开机自启（可选）

**macOS（launchd）** —— 保存为 `~/Library/LaunchAgents/com.local.vidc.plist`，把用户名和路径换成自己的：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.local.vidc</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/guonl-vid-crawler/.venv/bin/vidc</string>
    <string>serve</string>
    <string>--no-open</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>VIDC_HOME</key><string>/Users/you/.config/vidc</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/tmp/vidc.log</string>
  <key>StandardErrorPath</key><string>/tmp/vidc.err.log</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.vidc.plist
# 停止：launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.local.vidc.plist
```

**Linux 桌面（systemd --user）**

```ini
# ~/.config/systemd/user/vidc.service
[Unit]
Description=vidc video downloader
After=network-online.target

[Service]
ExecStart=%h/guonl-vid-crawler/.venv/bin/vidc serve --no-open
Restart=on-failure
RestartSec=5
Environment=PATH=/usr/local/bin:/usr/bin:/bin

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now vidc
```

---

## 二、服务器部署

以下以 Ubuntu 22.04/24.04 为例，目标结构：

```
/opt/vidc                 程序 + 虚拟环境
/var/lib/vidc             VIDC_HOME（配置、数据库、Cookie）
/data/vidc/downloads      下载目录
systemd 服务 vidc         以专用用户运行，只监听 127.0.0.1:8765
Nginx                     对外 80/443，反向代理 + 访问认证
```

### 2.1 安装系统依赖

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ffmpeg nginx
```

需要网页嗅探、抖音适配器时再加 Chromium：

```bash
sudo apt install -y libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
  libgbm1 libpango-1.0-0 libcairo2 libasound2
# 或安装完 playwright 后执行：.venv/bin/python -m playwright install-deps chromium
```

### 2.2 创建运行用户和目录

```bash
sudo useradd --system --create-home --home-dir /var/lib/vidc --shell /usr/sbin/nologin vidc
sudo mkdir -p /opt/vidc /data/vidc/downloads
sudo chown -R vidc:vidc /var/lib/vidc /data/vidc
sudo chown vidc:vidc /opt/vidc
```

### 2.3 部署代码

```bash
sudo -u vidc git clone <repo> /opt/vidc
cd /opt/vidc
sudo -u vidc python3 -m venv .venv
sudo -u vidc .venv/bin/pip install -U pip
sudo -u vidc .venv/bin/pip install -e .

# 可选：嗅探 / 抖音
sudo -u vidc .venv/bin/pip install playwright
sudo -u vidc .venv/bin/python -m playwright install chromium   # 系统库缺失时加 --with-deps 并用 root 执行
```

> 没有 git 仓库时可以本地 `rsync -av --exclude .venv ./ user@server:/opt/vidc/` 上传。

检查：

```bash
sudo -u vidc VIDC_HOME=/var/lib/vidc /opt/vidc/.venv/bin/vidc doctor
```

### 2.4 写配置

```bash
sudo -u vidc VIDC_HOME=/var/lib/vidc /opt/vidc/.venv/bin/vidc config set download.dir /data/vidc/downloads
sudo -u vidc VIDC_HOME=/var/lib/vidc /opt/vidc/.venv/bin/vidc config set server.host 127.0.0.1
sudo -u vidc VIDC_HOME=/var/lib/vidc /opt/vidc/.venv/bin/vidc config set server.port 8765
sudo -u vidc VIDC_HOME=/var/lib/vidc /opt/vidc/.venv/bin/vidc config set download.concurrency 2
```

生成的 `/var/lib/vidc/config.toml` 也可以直接编辑：

```toml
[download]
dir = "/data/vidc/downloads"
template = "{site}/{uploader}/{upload_date}_{title} [{id}]"
concurrency = 2
per_site_concurrency = 1
retries = 3
min_free_gb = 5

[format]
default = "1080p"
container = "mp4"

[server]
host = "127.0.0.1"
port = 8765

[tools]
ffmpeg = ""      # 留空则用 PATH 里的 ffmpeg

[cookies]
dir = "/var/lib/vidc/cookies"
```

> 服务器上 curl / yt-dlp 拿不到登录态时，Cookie 只能手动粘贴（设置页「Cookie 管理」或 `vidc cookies import --site bilibili --cookie "..."`）。

### 2.5 systemd 服务

```ini
# /etc/systemd/system/vidc.service
[Unit]
Description=vidc video downloader
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=vidc
Group=vidc
WorkingDirectory=/opt/vidc
Environment=VIDC_HOME=/var/lib/vidc
Environment=PATH=/usr/local/bin:/usr/bin:/bin
ExecStart=/opt/vidc/.venv/bin/vidc serve --host 127.0.0.1 --port 8765 --no-open
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now vidc
sudo systemctl status vidc
sudo journalctl -u vidc -f        # 看日志
```

先在本机验证：

```bash
curl -s http://127.0.0.1:8765/api/health
```

> **不要用 `--workers` 多进程**：任务调度、SQLite 和队列都是单进程设计，多进程会重复调度、互相抢任务。并发能力靠 `download.concurrency` 调整。

### 2.6 Nginx 反向代理

```nginx
# /etc/nginx/sites-available/vidc
server {
    listen 80;
    server_name vidc.example.com;

    # 登录（强烈建议，见 2.7）
    auth_basic "vidc";
    auth_basic_user_file /etc/nginx/.htpasswd;

    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # 内置播放器依赖 Range 请求，且要边下边播
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    # 实时进度推送（SSE），必须关掉缓冲
    location /api/events {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        gzip off;
        proxy_read_timeout 24h;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/vidc /etc/nginx/sites-enabled/vidc
sudo nginx -t && sudo systemctl reload nginx
```

> 上面的 `auth_basic` 依赖 `/etc/nginx/.htpasswd`，请先按 2.7 生成；暂时不需要认证就先注释掉那两行，否则 `nginx -t` 会报文件不存在。

HTTPS（有域名时）：

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d vidc.example.com
```

### 2.7 访问安全（务必看）

程序本身**没有登录功能**，谁能打开页面，谁就能提交下载、读取 Cookie 列表、删除任务记录和播放已有文件。所以：

1. **首选**：不要暴露公网。用 Tailscale / WireGuard / SSH 隧道访问：
   ```bash
   ssh -N -L 8765:127.0.0.1:8765 user@server
   # 然后本地打开 http://127.0.0.1:8765
   ```
2. **必须公网时**：至少加一层认证，例如 Nginx 基础认证：
   ```bash
   sudo apt install -y apache2-utils
   sudo htpasswd -c /etc/nginx/.htpasswd admin
   ```
   并在 server 块里启用 `auth_basic`（见上面的配置）。
3. 防火墙只开 80/443，不要开 8765：
   ```bash
   sudo ufw allow OpenSSH
   sudo ufw allow 'Nginx Full'
   sudo ufw enable
   ```
4. Cookie 文件权限保持在运行用户可读即可：
   ```bash
   chmod 700 /var/lib/vidc/cookies
   ```

### 2.8 磁盘与清理

- 下载目录会持续增长，建议单独挂盘或定期清理：
  ```bash
  sudo du -sh /data/vidc/downloads
  ```
- `download.min_free_gb` 会阻止剩余空间不足时开始新任务（默认 1GB，服务器建议调大）。
- 删除任务只删记录，勾选「删除文件」才会动磁盘；媒体库「移除」默认保留文件。

### 2.9 升级

```bash
cd /opt/vidc
sudo -u vidc git pull
sudo -u vidc .venv/bin/pip install -e .
sudo systemctl restart vidc
```

数据库自动兼容，无需手工迁移；重启后未完成的任务会自动恢复（断点续传）。

### 2.10 备份

```bash
# 停服务后备份数据目录最稳妥
sudo systemctl stop vidc
sudo tar czf /backup/vidc-$(date +%F).tgz -C /var/lib vidc
sudo systemctl start vidc
```

下载目录按需另备（体积大）。

---

## 三、排障

| 现象 | 排查 |
| --- | --- |
| 端口被占用，起不来 | `lsof -i :8765`（macOS/Linux）；改 `server.port` 或结束占用进程 |
| 页面能开但没有任务更新、显示「重连中」 | 反向代理把 SSE 缓冲了：确认 `/api/events` 关闭 `proxy_buffering` |
| 内置播放器不能拖动/一直转圈 | 代理未透传 Range 或设置了缓冲；确认关闭 `proxy_buffering` |
| 下载任务失败「空间不足」 | `download.min_free_gb` 与实际磁盘；清理或调小 |
| 下载结束提示「未找到 ffprobe」 | 装完整 ffmpeg（含 ffprobe），或忽略——只是跳过封面嵌入 |
| 抖音/嗅探提示需要 Playwright | 装 playwright + Chromium，并确认系统库齐全 |
| Permission denied 写入下载目录 | 运行用户对 `download.dir` 无写权限：`chown -R vidc:vidc /data/vidc` |
| 提示「需登录」 | 站点 Cookie 过期，重新导入 |
| 换了机器/挪了文件，媒体库打不开 | 媒体库存的是绝对路径，重新 `vidc lib rebuild` 或改 `download.dir` 后重建索引 |
| 打开页面是空白/旧样式 | 强刷（Cmd+Shift+R / Ctrl+F5） |

日志：本地直接看终端输出；systemd 用 `journalctl -u vidc -f`。

---

## 四、检查清单

部署完成后确认：

- [ ] `vidc doctor` 全部正常（ffmpeg、ffprobe、目录权限、端口）
- [ ] `curl http://127.0.0.1:8765/api/health` 返回 `{"ok": true, ...}`
- [ ] 网页能打开，右上角显示「已连接」
- [ ] 粘一个视频链接能解析、能下载、下载完出现在媒体库
- [ ] 媒体库点卡片能在页面里播放并拖动进度
- [ ] 服务重启后任务继续、媒体库仍在
- [ ] 对外暴露时已加认证或仅走内网/VPN
