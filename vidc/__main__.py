from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import typer

from . import __version__
from .config import APP_DIR, Config
from .doctor import run_checks
from .models import STATUS_LABELS
from .util import human_duration, human_size

app = typer.Typer(
    help="vidc — 本地视频下载器（Web 界面 + 命令行）",
    no_args_is_help=True,
    add_completion=False,
)
lib_app = typer.Typer(help="媒体库操作", no_args_is_help=True)
cookies_app = typer.Typer(help="Cookie 管理", no_args_is_help=True)
app.add_typer(lib_app, name="lib")
app.add_typer(cookies_app, name="cookies")


# --------------------------------------------------------------------- helpers
def _base(cfg: Config) -> str:
    return f"http://{cfg.server_host}:{cfg.server_port}"


def _alive(cfg: Config) -> bool:
    try:
        resp = httpx.get(f"{_base(cfg)}/api/health", timeout=1.0)
        return resp.status_code == 200
    except Exception:
        return False


def ensure_server(cfg: Config) -> str:
    base = _base(cfg)
    if _alive(cfg):
        return base
    APP_DIR.mkdir(parents=True, exist_ok=True)
    log_path = APP_DIR / "server.log"
    with log_path.open("ab") as log:
        subprocess.Popen(
            [sys.executable, "-m", "vidc", "serve", "--no-open"],
            stdout=log,
            stderr=log,
            start_new_session=True,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
    typer.echo("正在启动后台服务…")
    for _ in range(60):
        if _alive(cfg):
            return base
        time.sleep(0.25)
    tail = ""
    try:
        tail = log_path.read_text(encoding="utf-8", errors="ignore")[-800:]
    except OSError:
        pass
    typer.secho(f"服务启动失败，日志：{log_path}\n{tail}", fg=typer.colors.RED)
    raise typer.Exit(1)


def _request(cfg: Config, method: str, path: str, **kwargs):
    base = ensure_server(cfg)
    try:
        resp = httpx.request(method, base + path, timeout=180, **kwargs)
    except httpx.HTTPError as exc:
        typer.secho(f"请求失败: {exc}", fg=typer.colors.RED)
        raise typer.Exit(1) from exc
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except ValueError:
            detail = resp.text
        typer.secho(f"错误: {detail}", fg=typer.colors.RED)
        raise typer.Exit(1)
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.text


def _print_tasks(tasks: list[dict]) -> None:
    if not tasks:
        typer.echo("没有任务")
        return
    header = f"{'ID':12}  {'状态':6}  {'进度':>6}  {'速度':>9}  {'站点':8}  标题"
    typer.echo(header)
    typer.echo("-" * min(110, len(header) + 40))
    for task in tasks:
        status = STATUS_LABELS.get(task["status"], task["status"])
        progress = f"{task.get('progress') or 0:.0f}%"
        speed = human_size(task.get("speed") or 0) + "/s" if task.get("speed") else "-"
        title = (task.get("title") or task.get("url") or "")[:60]
        typer.echo(
            f"{task['id']:12}  {status:6}  {progress:>6}  {speed:>9}  "
            f"{(task.get('site') or '-'):8}  {title}"
        )
        if task.get("error"):
            first = str(task["error"]).splitlines()[0][:120]
            typer.secho(f"{'':12}  └ {first}", fg=typer.colors.YELLOW)


# --------------------------------------------------------------------- commands
@app.command()
def version() -> None:
    """显示版本。"""
    typer.echo(f"vidc {__version__}")


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host", help="监听地址"),
    port: int | None = typer.Option(None, "--port", help="端口"),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="启动后打开浏览器"),
) -> None:
    """启动本地 Web 界面（前台运行）。"""
    import uvicorn

    from .server.app import create_app

    cfg = Config()
    host = host or cfg.server_host
    port = port or cfg.server_port
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    typer.secho(f"vidc 正在运行： {url}", fg=typer.colors.GREEN)
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")


@app.command()
def add(
    urls: list[str] = typer.Argument(..., help="一个或多个视频链接"),
    fmt: str = typer.Option("1080p", "-f", "--format", help="best/1080p/720p/480p/audio"),
    audio: bool = typer.Option(False, "--audio", help="仅下载音频"),
    container: str = typer.Option("mp4", "--container", help="mp4/mkv/mp3/m4a"),
    subs: str = typer.Option("", "--subs", help="字幕语言，逗号分隔，如 zh,en 或 all"),
    out: str = typer.Option("", "-o", "--out", help="覆盖下载目录"),
    no_playlist: bool = typer.Option(False, "--no-playlist", help="不展开播放列表"),
) -> None:
    """解析并加入下载队列。"""
    cfg = Config()
    payload = {
        "urls": urls,
        "format": fmt,
        "audio_only": audio,
        "container": container,
        "subs": [s.strip() for s in subs.split(",") if s.strip()],
        "dir": out,
        "expand_playlist": not no_playlist,
    }
    typer.echo(f"正在解析 {len(urls)} 个链接…")
    data = _request(cfg, "POST", "/api/tasks", json=payload)
    for item in data.get("results", []):
        if item.get("ok"):
            count = item.get("count") or len(item.get("task_ids") or [])
            label = item.get("title") or item["url"]
            typer.secho(f"✓ {label}（{count} 个任务）", fg=typer.colors.GREEN)
        elif item.get("skipped"):
            typer.secho(f"- 跳过 {item['url']}：{item.get('error')}", fg=typer.colors.YELLOW)
        else:
            typer.secho(f"✗ {item['url']}\n  {item.get('error')}", fg=typer.colors.RED)
    typer.echo(f"已创建 {data.get('created', 0)} 个任务")


@app.command("list")
def list_cmd(
    status: str = typer.Option("", "-s", "--status", help="按状态过滤"),
    watch: bool = typer.Option(False, "-w", "--watch", help="持续刷新"),
) -> None:
    """列出任务。"""
    cfg = Config()
    while True:
        data = _request(
            cfg, "GET", "/api/tasks", params={"status": status or None, "limit": 200}
        )
        if watch:
            typer.echo("\033[2J\033[H", nl=False)
            stats = data.get("stats", {})
            typer.secho(
                f"vidc  {time.strftime('%H:%M:%S')}  下载中 {stats.get('active', 0)}  "
                f"队列 {stats.get('queued', 0)}  总计 {stats.get('total', 0)}",
                fg=typer.colors.CYAN,
            )
        _print_tasks(data.get("tasks", []))
        if not watch:
            break
        time.sleep(1.5)


def _task_action(cfg: Config, task_id: str, action: str, label: str) -> None:
    _request(cfg, "POST", f"/api/tasks/{task_id}/{action}")
    typer.secho(f"已{label} {task_id}", fg=typer.colors.GREEN)


@app.command()
def pause(task_id: str) -> None:
    """暂停任务。"""
    _task_action(Config(), task_id, "pause", "暂停")


@app.command()
def resume(task_id: str) -> None:
    """继续任务。"""
    _task_action(Config(), task_id, "resume", "继续")


@app.command()
def retry(task_id: str) -> None:
    """重试任务。"""
    _task_action(Config(), task_id, "retry", "重试")


@app.command()
def cancel(task_id: str) -> None:
    """取消任务。"""
    _task_action(Config(), task_id, "cancel", "取消")


@app.command("rm")
def remove(
    task_id: str,
    delete_file: bool = typer.Option(False, "--delete-file", help="同时删除已下载文件"),
) -> None:
    """删除任务记录。"""
    _request(Config(), "DELETE", f"/api/tasks/{task_id}", params={"delete_file": delete_file})
    typer.secho(f"已删除 {task_id}", fg=typer.colors.GREEN)


@app.command()
def info(url: str, playlist: bool = typer.Option(False, "--playlist")) -> None:
    """只解析链接，不下载。"""
    data = _request(Config(), "POST", "/api/resolve", json={"url": url, "playlist": playlist})
    typer.secho(data.get("title") or "(无标题)", fg=typer.colors.CYAN, bold=True)
    if data.get("uploader"):
        typer.echo(f"作者: {data['uploader']}")
    if data.get("duration"):
        typer.echo(f"时长: {human_duration(data['duration'])}")
    typer.echo(f"站点: {data.get('site') or '-'}")
    if data.get("is_playlist"):
        typer.echo(f"播放列表，共 {len(data.get('entries') or [])} 个条目")
        for entry in (data.get("entries") or [])[:20]:
            typer.echo(f"  - {entry.get('title')}  {entry.get('url')}")
        return
    typer.echo("可用格式:")
    seen = set()
    for item in data.get("formats") or []:
        if item.get("height"):
            key = (item.get("height"), item.get("ext"))
        else:
            key = (item.get("id"), item.get("ext"))
        if key in seen:
            continue
        seen.add(key)
        size = human_size(item.get("filesize") or 0) if item.get("filesize") else "-"
        detail = item.get("note") if not item.get("height") and item.get("note") else (item.get("vcodec") or "-")
        typer.echo(
            f"  {(item.get('resolution') or '-'):>6}  {item.get('ext') or '-':>4}  "
            f"{detail:>12}  {size}"
        )


@app.command()
def sniff(
    url: str,
    wait: float = typer.Option(8, "--wait", help="等待秒数"),
    header: list[str] = typer.Option([], "--header", help="自定义请求头 K:V，可多次"),
) -> None:
    """用无头浏览器抓取网页中的视频流。"""
    headers = {}
    for item in header:
        if ":" in item:
            key, value = item.split(":", 1)
            headers[key.strip()] = value.strip()
    data = _request(Config(), "POST", "/api/sniff", json={"url": url, "wait": wait, "headers": headers})
    results = data.get("results") or []
    if not results:
        typer.secho("没有捕获到媒体流。可以增大 --wait 或先登录/设置 Cookie。", fg=typer.colors.YELLOW)
        return
    for index, item in enumerate(results, 1):
        typer.echo(
            f"[{index}] {item['type']:5} {item.get('size_text') or '-':>9}  {item['url']}"
        )


@app.command()
def doctor() -> None:
    """检查运行环境。"""
    cfg = Config()
    checks = run_checks(cfg)
    for check in checks:
        mark = "✓" if check["ok"] else "✗"
        color = typer.colors.GREEN if check["ok"] else typer.colors.RED
        typer.secho(f"{mark} {check['name']}: {check['detail']}", fg=color)
        if not check["ok"] and check.get("hint"):
            typer.echo(f"    {check['hint']}")
    if not any(c["ok"] is False for c in checks[:5]):
        typer.echo("核心依赖正常。")


@lib_app.command("search")
def lib_search(
    query: str = typer.Argument("", help="关键词"),
    site: str = typer.Option("", "--site"),
    limit: int = typer.Option(30, "--limit"),
) -> None:
    """搜索已下载的媒体。"""
    data = _request(Config(), "GET", "/api/library", params={"q": query, "site": site, "limit": limit})
    items = data.get("items", [])
    if not items:
        typer.echo("没有匹配的媒体")
        return
    for item in items:
        mark = "" if item.get("exists") else " [文件缺失]"
        typer.echo(
            f"{item['id']:>4}  {human_size(item['size']):>9}  "
            f"{(item.get('site') or '-'):10}  {item['title'][:50]}{mark}"
        )


@lib_app.command("rebuild")
def lib_rebuild() -> None:
    """扫描下载目录，重建媒体索引。"""
    data = _request(Config(), "POST", "/api/library/rebuild")
    typer.secho(
        f"索引完成：新增 {data.get('added', 0)}，已存在 {data.get('skipped', 0)}",
        fg=typer.colors.GREEN,
    )


@cookies_app.command("list")
def cookies_list() -> None:
    """列出已保存的 Cookie。"""
    data = _request(Config(), "GET", "/api/cookies")
    items = data.get("cookies", [])
    if not items:
        typer.echo("还没有导入 Cookie")
        return
    for item in items:
        expired = f"，已过期 {item['expired']}" if item.get("expired") else ""
        typer.echo(f"{item['site']:12}  {item['count']} 条{expired}  {item['path']}")


@cookies_app.command("import")
def cookies_import(
    site: str = typer.Option(..., "--site", help="站点名，如 bilibili"),
    browser: str = typer.Option("", "--from", help="chrome/edge/safari/firefox"),
    domain: str = typer.Option("", "--domain", help="Cookie 域名，如 .bilibili.com"),
    cookie: str = typer.Option("", "--cookie", help="直接粘贴 Cookie 字符串"),
) -> None:
    """从浏览器或字符串导入 Cookie。"""
    payload = {"site": site, "browser": browser, "domain": domain, "cookie": cookie}
    data = _request(Config(), "POST", "/api/cookies/import", json=payload)
    typer.secho(f"已保存 {data.get('site')} 的 {data.get('count')} 条 Cookie", fg=typer.colors.GREEN)


@cookies_app.command("remove")
def cookies_remove(site: str) -> None:
    """删除某个站点的 Cookie。"""
    _request(Config(), "DELETE", f"/api/cookies/{site}")
    typer.secho(f"已删除 {site}", fg=typer.colors.GREEN)


@app.command("config")
def config_cmd(
    action: str = typer.Argument("list", help="get / set / list"),
    key: str = typer.Argument("", help="配置项，如 download.concurrency"),
    value: str = typer.Argument("", help="配置值"),
) -> None:
    """查看或修改配置。"""
    cfg = Config()
    if action == "list":
        typer.echo(json.dumps(cfg.as_dict(), ensure_ascii=False, indent=2))
    elif action == "get":
        typer.echo(json.dumps(cfg.get(key), ensure_ascii=False))
    elif action == "set":
        if not key:
            typer.secho("需要指定配置项，例如 download.concurrency", fg=typer.colors.RED)
            raise typer.Exit(1)
        cfg.set(key, value)
        cfg.save()
        typer.secho(f"{key} = {cfg.get(key)}", fg=typer.colors.GREEN)
    else:
        typer.secho("用法: vidc config [list|get|set] [key] [value]", fg=typer.colors.RED)
        raise typer.Exit(1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
