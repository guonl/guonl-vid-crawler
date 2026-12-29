/* vidc web ui */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = {
  page: "new",
  tasks: [],
  filter: "",
  taskKind: "video",
  downloadKind: "video",
  settings: null,
  connected: false,
  sniffHeaders: {},
  libraryView: "card",
};

const PAGE_TITLES = {
  new: "新建下载",
  tasks: "任务",
  library: "视频库",
  music: "音乐库",
  sniff: "网页嗅探",
  settings: "设置",
  manual: "使用手册",
};

const PAGE_SUBTITLES = {
  new: "粘贴链接，选择格式，批量加入下载队列。",
  tasks: "视频任务与音乐任务分开查看，支持暂停、重试与断点续传",
  library: "已下载的视频，可以直接在页面里播放",
  music: "已下载的音乐、同步歌词与专用播放器",
  sniff: "用无头浏览器抓取页面里的视频流",
  settings: "下载参数、环境诊断与登录凭据",
  manual: "每个功能怎么用，以及出问题时的排查思路",
};

const SOURCE_LABELS = {
  neteasemusic: "网易云音乐",
  netease: "网易云音乐",
  bilibili: "哔哩哔哩",
  youtube: "YouTube",
  douyin: "抖音",
  kuaishou: "快手",
  xiaohongshu: "小红书",
  weibo: "微博",
  twitter: "X",
  instagram: "Instagram",
  vimeo: "Vimeo",
  soundcloud: "SoundCloud",
  qqmusic: "QQ 音乐",
  kugou: "酷狗音乐",
  qishui: "汽水音乐",
};

function sourceLabel(site) {
  const raw = String(site || "").trim();
  if (!raw) return "未知来源";
  return SOURCE_LABELS[raw.toLowerCase()] || raw;
}

const STATUS_META = {
  PENDING: ["待解析", "queued"],
  RESOLVING: ["解析中", "running"],
  QUEUED: ["排队中", "queued"],
  DOWNLOADING: ["下载中", "running"],
  MERGING: ["合并中", "running"],
  PAUSED: ["已暂停", "paused"],
  COMPLETED: ["已完成", "done"],
  FAILED: ["失败", "error"],
  NEED_LOGIN: ["需登录", "warn"],
  CANCELED: ["已取消", "muted"],
};

const ACTIVE = new Set(["DOWNLOADING", "MERGING", "RESOLVING"]);

/* ------------------------------------------------------------------ utils */
function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtSize(bytes) {
  const n = Number(bytes) || 0;
  if (n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function fmtSpeed(bytes) {
  const n = Number(bytes) || 0;
  return n > 0 ? `${fmtSize(n)}/s` : "";
}

function fmtDuration(seconds) {
  const n = Math.round(Number(seconds) || 0);
  if (n <= 0) return "";
  const h = Math.floor(n / 3600);
  const m = Math.floor((n % 3600) / 60);
  const s = n % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
           : `${m}:${String(s).padStart(2, "0")}`;
}

function fmtEta(seconds) {
  const n = Math.round(Number(seconds) || 0);
  if (n <= 0) return "";
  if (n < 60) return `${n} 秒`;
  const m = Math.floor(n / 60);
  if (m < 60) return `${m} 分 ${n % 60} 秒`;
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}

function fmtTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false });
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const resp = await fetch(path, opts);
  if (!resp.ok) {
    let message = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      message = data.detail || JSON.stringify(data);
    } catch (_) {
      try { message = await resp.text(); } catch (_) {}
    }
    throw new Error(message);
  }
  const type = resp.headers.get("content-type") || "";
  return type.includes("json") ? resp.json() : resp.text();
}

function toast(message, kind = "info") {
  let el = $("#toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    document.body.appendChild(el);
  }
  el.className = `toast show ${kind}`;
  el.textContent = message;
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.className = "toast"; }, 3200);
}

/* ---------------------------------------------------------------- confirm */
function confirmAction(message, options = {}) {
  const {
    title = "请确认",
    okText = "确定",
    cancelText = "取消",
    danger = false,
  } = options;
  const modal = $("#confirm");
  const ok = $("#confirm-ok");
  const cancel = $("#confirm-cancel");
  const previous = document.activeElement;

  $("#confirm-title").textContent = title;
  $("#confirm-text").textContent = message;
  ok.textContent = okText;
  cancel.textContent = cancelText;
  ok.className = `btn ${danger ? "danger-solid" : "primary"}`;
  modal.classList.toggle("modal-danger", danger);
  modal.classList.remove("hidden");
  ok.focus();

  return new Promise((resolve) => {
    function finish(result) {
      modal.classList.add("hidden");
      ok.removeEventListener("click", onOk);
      cancel.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKey);
      if (previous && previous.focus) previous.focus();
      resolve(result);
    }
    function onOk() { finish(true); }
    function onCancel() { finish(false); }
    function onBackdrop(event) {
      if (event.target === modal) finish(false);
    }
    function onKey(event) {
      if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
      }
    }
    ok.addEventListener("click", onOk);
    cancel.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKey);
  });
}

/* ---------------------------------------------------------------- sidebar */
function applySidebar(collapsed) {
  document.documentElement.dataset.sidebar = collapsed ? "collapsed" : "expanded";
  try {
    localStorage.setItem("vidc.sidebar", collapsed ? "collapsed" : "expanded");
  } catch (_) {}
  const btn = $("#btn-collapse");
  if (!btn) return;
  const label = collapsed ? "展开侧边栏" : "收起侧边栏";
  btn.setAttribute("aria-expanded", String(!collapsed));
  btn.setAttribute("aria-label", label);
  btn.title = label;
}

applySidebar(document.documentElement.dataset.sidebar === "collapsed");

$("#btn-collapse").addEventListener("click", () => {
  applySidebar(document.documentElement.dataset.sidebar !== "collapsed");
});

/* --------------------------------------------------------------- navigation */
function showPage(page) {
  state.page = page;
  $$(".nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.page === page));
  $$(".page").forEach((section) => section.classList.toggle("active", section.id === `page-${page}`));
  $("#page-title").textContent = PAGE_TITLES[page] || page;
  $("#page-sub").textContent = PAGE_SUBTITLES[page] || "";
  if (page === "tasks") renderTasks();
  if (page === "library") loadLibrary();
  if (page === "music") {
    window.scrollTo(0, 0);
    loadMusic();
    updateActiveLyric(true);
  }
  if (page === "new") loadNewPageInfo();
  if (page === "settings") loadSettings();
  if (page === "manual") updateManualToc();
  updateToolbars();
}

/* ------------------------------------------------------------ sticky tools */
const toolbars = $$(".toolbar");

function appbarHeight() {
  return parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--appbar-h")) || 60;
}

function updateToolbars() {
  const limit = appbarHeight() + 1;
  toolbars.forEach((bar) => {
    if (!bar.offsetParent) return;
    bar.classList.toggle("stuck", bar.getBoundingClientRect().top <= limit);
  });
}

window.addEventListener("scroll", updateToolbars, { passive: true });
window.addEventListener("resize", updateToolbars, { passive: true });

/* --------------------------------------------------------------- manual toc */
const manualSections = $$("#page-manual .doc-block");

function updateManualToc() {
  if (state.page !== "manual" || !manualSections.length) return;
  let current = manualSections[0].id;
  const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
  if (atBottom) {
    current = manualSections[manualSections.length - 1].id;
  } else {
    manualSections.forEach((section) => {
      if (section.getBoundingClientRect().top <= 90) current = section.id;
    });
  }
  $$("#page-manual .manual-toc a").forEach((link) => {
    link.classList.toggle("active", link.getAttribute("href") === `#${current}`);
  });
}

window.addEventListener("scroll", updateManualToc, { passive: true });
window.addEventListener("resize", updateManualToc, { passive: true });

$$(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => showPage(btn.dataset.page));
});

/* ------------------------------------------------------------------ events */
function connect() {
  const source = new EventSource("/api/events");
  source.onopen = () => setConnected(true);
  source.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      onSnapshot(data);
      setConnected(true);
    } catch (err) { /* ignore malformed frame */ }
  };
  source.onerror = () => {
    setConnected(false);
    source.close();
    setTimeout(connect, 3000);
  };
}

function setConnected(ok) {
  if (state.connected === ok) return;
  state.connected = ok;
  $("#conn-dot").className = `dot ${ok ? "ok" : "bad"}`;
  $("#conn-text").textContent = ok ? "已连接" : "重连中…";
}

function onSnapshot(data) {
  state.tasks = data.tasks || [];
  const stats = data.stats || {};
  $("#stat-active").textContent = stats.active ?? 0;
  $("#stat-queued").textContent = stats.queued ?? 0;
  $("#stat-library").textContent = (data.library && data.library.video_count) || 0;
  $("#stat-music").textContent = (data.library && data.library.music_count) || 0;
  updateTaskKindCounts();
  $("#nav-queue").textContent = (stats.queued ?? 0) + (stats.active ?? 0);
  $("#nav-queue").classList.toggle("hidden", !((stats.queued ?? 0) + (stats.active ?? 0)));
  if (state.page === "tasks") renderTasks();
}

/* ------------------------------------------------------------------- theme */
const THEMES = ["light", "dark", "warm", "forest"];
const THEME_KEY = "vidc.theme";
const THEME_LABELS = {
  light: "极简白",
  dark: "深空",
  warm: "暖砂",
  forest: "青屿",
};

function applyTheme(theme) {
  const next = THEMES.includes(theme) ? theme : "light";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem(THEME_KEY, next); } catch (_) {}
  $$("#theme-menu button[data-theme]").forEach((btn) => {
    btn.setAttribute("aria-selected", String(btn.dataset.theme === next));
  });
  const current = $(".theme-current");
  if (current) current.textContent = THEME_LABELS[next] || next;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
    if (bg) meta.content = bg;
  }
}

applyTheme(document.documentElement.dataset.theme || "light");

const themePicker = $("#theme-picker");
const themeTrigger = $("#theme-trigger");

function setThemeMenu(open) {
  themePicker.classList.toggle("open", open);
  themeTrigger.setAttribute("aria-expanded", String(open));
  if (open) positionThemeMenu();
}

function positionThemeMenu() {
  const menu = $("#theme-menu");
  const rect = themeTrigger.getBoundingClientRect();
  const margin = 8;
  const width = Math.min(Math.max(184, Math.round(rect.width)), innerWidth - margin * 2);
  menu.style.width = `${width}px`;
  const height = menu.offsetHeight;
  const openUp = innerHeight - rect.bottom < height + margin + 8 && rect.top > height + margin;
  const left = Math.min(Math.max(rect.left, margin), innerWidth - width - margin);
  themePicker.classList.toggle("menu-below", !openUp);
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(openUp ? rect.top - height - margin : rect.bottom + margin)}px`;
}

themeTrigger.addEventListener("click", () => {
  setThemeMenu(!themePicker.classList.contains("open"));
});

$("#theme-menu").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-theme]");
  if (!btn) return;
  applyTheme(btn.dataset.theme);
  setThemeMenu(false);
  themeTrigger.focus();
});

document.addEventListener("click", (event) => {
  if (!themePicker.classList.contains("open")) return;
  if (!themePicker.contains(event.target)) setThemeMenu(false);
});

window.addEventListener("resize", () => {
  if (themePicker.classList.contains("open")) positionThemeMenu();
});

/* ------------------------------------------------------------------- tasks */
function taskKindOf(task) {
  if (task.kind === "music" || task.kind === "video") return task.kind;
  if (task.audio_only) return "music";
  return MUSIC_LEVELS.includes(String(task.format_selector || "").toLowerCase()) ? "music" : "video";
}

function setTaskKind(kind) {
  state.taskKind = kind === "music" || kind === "video" ? kind : "";
  $$("#task-kinds button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.kind === state.taskKind);
  });
}

function setTaskFilter(filter) {
  state.filter = filter || "";
  $$("#task-filters button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.filter === state.filter);
  });
}

function updateTaskKindCounts() {
  const counts = { video: 0, music: 0 };
  state.tasks.forEach((task) => { counts[taskKindOf(task)] += 1; });
  const set = (id, value) => {
    const el = $(id);
    if (el) el.textContent = value;
  };
  set("#count-task-video", counts.video);
  set("#count-task-music", counts.music);
  set("#count-task-all", state.tasks.length);
}

function enterTasksPage(kind) {
  setTaskKind(kind);
  setTaskFilter("");
  showPage("tasks");
}

function matchFilter(task) {
  if (state.taskKind && taskKindOf(task) !== state.taskKind) return false;
  if (!state.filter) return true;
  if (state.filter === "ACTIVE") return ACTIVE.has(task.status);
  return task.status === state.filter;
}

function renderTasks() {
  const container = $("#task-list");
  const tasks = state.tasks.filter(matchFilter);
  updateTaskKindCounts();
  if (!tasks.length) {
    const kindName = state.taskKind === "music" ? "音乐" : state.taskKind === "video" ? "视频" : "";
    let message;
    const hasKindTasks = state.tasks.some(
      (task) => !state.taskKind || taskKindOf(task) === state.taskKind
    );
    if (hasKindTasks) {
      message = `没有符合筛选条件的${kindName ? `${kindName}任务` : "任务"}。`;
    } else if (state.taskKind === "music") {
      message = "还没有音乐任务，去「新建下载 → 音乐下载」粘贴歌曲链接吧。";
    } else if (state.taskKind === "video") {
      message = "还没有视频任务，去「新建下载 → 视频下载」粘贴链接吧。";
    } else {
      message = "还没有任务，去「新建下载」粘贴链接吧。";
    }
    container.innerHTML = `<div class="empty">${message}</div>`;
    return;
  }
  const empty = container.querySelector(".empty");
  if (empty) empty.remove();

  const existing = new Map($$(".task", container).map((el) => [el.dataset.id, el]));
  tasks.forEach((task) => {
    let el = existing.get(task.id);
    if (!el) {
      el = createTaskEl(task);
      container.appendChild(el);
    }
    existing.delete(task.id);
    updateTaskEl(el, task);
  });
  existing.forEach((el) => el.remove());
}

function createTaskEl(task) {
  const el = document.createElement("div");
  el.className = "task";
  el.dataset.id = task.id;
  el.innerHTML = `
    <div class="task-main">
      <div class="task-head">
        <span class="chip"></span>
        <span class="task-title"></span>
        <span class="task-site"></span>
      </div>
      <div class="bar"><div class="bar-fill"></div></div>
      <div class="task-meta"></div>
      <div class="task-note"></div>
      <div class="task-error"></div>
    </div>
    <div class="task-actions"></div>`;
  return el;
}

function updateTaskEl(el, task) {
  const [label, kind] = STATUS_META[task.status] || [task.status, "muted"];
  el.dataset.status = task.status;
  const chip = el.querySelector(".chip");
  chip.textContent = label;
  chip.className = `chip ${kind}`;

  el.querySelector(".task-title").textContent = task.title || task.url;
  el.querySelector(".task-title").title = task.url || "";
  const site = el.querySelector(".task-site");
  const kindLabel = taskKindOf(task) === "music" ? "音乐" : "视频";
  site.textContent = [kindLabel, task.site ? sourceLabel(task.site) : ""].filter(Boolean).join(" · ");
  site.classList.remove("hidden");

  const progress = Number(task.progress) || 0;
  const fill = el.querySelector(".bar-fill");
  fill.style.width = `${task.status === "COMPLETED" ? 100 : progress}%`;
  fill.className = `bar-fill ${kind}`;

  const parts = [];
  const quality = qualityLabel(task.format_selector);
  if (quality) parts.push(quality);
  if (task.status === "COMPLETED") {
    if (task.total_bytes) parts.push(fmtSize(task.total_bytes));
    if (task.duration) parts.push(fmtDuration(task.duration));
    if (task.finished_at) parts.push(fmtTime(task.finished_at));
  } else if (task.status === "DOWNLOADING" || task.status === "MERGING") {
    parts.push(`${progress.toFixed(0)}%`);
    if (task.total_bytes) parts.push(`${fmtSize(task.downloaded_bytes)} / ${fmtSize(task.total_bytes)}`);
    if (task.speed) parts.push(fmtSpeed(task.speed));
    if (task.eta) parts.push(`剩余 ${fmtEta(task.eta)}`);
  } else if (task.status === "QUEUED" || task.status === "PENDING") {
    parts.push(`创建于 ${fmtTime(task.created_at)}`);
  } else if (task.status === "PAUSED") {
    if (task.output_path) parts.push(task.output_path);
    else parts.push(`已暂停于 ${progress.toFixed(0)}%`);
  } else if (task.status === "CANCELED") {
    parts.push("已取消");
  }
  el.querySelector(".task-meta").textContent = parts.join(" · ");

  const noteEl = el.querySelector(".task-note");
  noteEl.textContent = task.note || "";
  noteEl.classList.toggle("hidden", !task.note);

  const errorEl = el.querySelector(".task-error");
  const errorText = task.error || "";
  errorEl.textContent = errorText;
  errorEl.classList.toggle("hidden", !errorText);

  el.querySelector(".task-actions").innerHTML = taskActions(task);
}

function taskActions(task) {
  const btn = (action, label, extra = "") =>
    `<button class="btn tiny ghost ${extra}" data-action="${action}">${label}</button>`;
  switch (task.status) {
    case "DOWNLOADING":
    case "MERGING":
      return btn("pause", "暂停");
    case "QUEUED":
    case "PENDING":
      return btn("pause", "暂停") + btn("delete", "移除");
    case "PAUSED":
      return btn("resume", "继续") + btn("delete", "移除");
    case "FAILED":
    case "NEED_LOGIN":
    case "CANCELED":
      return btn("retry", "重试") + btn("delete", "移除", "danger");
    case "COMPLETED":
      return btn("open", "打开") + btn("reveal", "定位") + btn("delete", "删除记录", "danger");
    default:
      return "";
  }
}

$("#task-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const card = button.closest(".task");
  const id = card.dataset.id;
  const action = button.dataset.action;
  button.disabled = true;
  try {
    if (action === "open") {
      await openTaskFile(id);
    } else if (action === "reveal") {
      await api(`/api/tasks/${id}/open?reveal=true`, { method: "POST" });
    } else if (action === "delete") {
      const okToDelete = await confirmAction(
        "删除这条任务记录？（不会删除已下载的文件）",
        { title: "删除任务记录", okText: "删除", danger: true }
      );
      if (!okToDelete) return;
      await api(`/api/tasks/${id}`, { method: "DELETE" });
    } else {
      await api(`/api/tasks/${id}/${action}`, { method: "POST" });
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

async function openTaskFile(taskId) {
  const task = state.tasks.find((t) => String(t.id) === String(taskId));
  if (!task) return;
  const mediaId = Number(task.media_id) || 0;
  if (!mediaId) {
    toast("还没有这个文件的媒体索引，请先到视频库或音乐库点“重建索引”", "warn");
    return;
  }
  let item;
  try {
    item = await api(`/api/library/${mediaId}`);
  } catch (err) {
    toast(err.message, "error");
    return;
  }
  if (!item.exists) {
    toast("文件不存在，可能已被移动或删除", "warn");
    return;
  }
  if (taskKindOf(task) === "music" || item.kind === "music") {
    await openMusicItem(item);
    return;
  }
  openPlayer(item);
}

async function openMusicItem(item) {
  showPage("music");
  clearTimeout(musicTimer);
  $("#music-search").value = "";
  $("#music-source").value = "";
  await fetchMusic();
  const inList = musicById(item.id);
  if (!inList) {
    musicState.items = [item, ...musicState.items];
    renderMusicList(musicState.items);
  }
  playMusic(inList || item);
  const row = document.querySelector(`#music-list .music-row[data-id="${item.id}"]`);
  if (row) row.scrollIntoView({ block: "nearest" });
}

$("#task-filters").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-filter]");
  if (!btn) return;
  setTaskFilter(btn.dataset.filter);
  renderTasks();
});

$("#task-kinds").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-kind]");
  if (!btn) return;
  setTaskKind(btn.dataset.kind);
  renderTasks();
});

$$("[data-bulk]").forEach((button) => {
  button.addEventListener("click", async () => {
    const action = button.dataset.bulk;
    if (action === "clear_completed") {
      const okToClear = await confirmAction(
        "清除所有已完成的任务记录？（文件保留）",
        { title: "清除已完成任务", okText: "清除" }
      );
      if (!okToClear) return;
    }
    button.disabled = true;
    try {
      const data = await api(`/api/bulk/${action}`, { method: "POST" });
      toast(`已处理 ${data.affected ?? 0} 个任务`, "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      button.disabled = false;
    }
  });
});

/* ---------------------------------------------------------------- new page */
const DOWNLOAD_DESC = {
  video: "支持 YouTube、Bilibili、抖音等站点及播放列表",
  music: "支持网易云音乐、QQ 音乐单曲，自动保存歌词",
};

async function loadNewPageInfo() {
  try {
    const settings = await api("/api/settings");
    state.settings = settings;
    const videoDir = getPath(settings, "download.dir");
    const musicDir = getPath(settings, "download.music_dir") || "";
    if (videoDir) $("#opt-dir").placeholder = `默认：${videoDir}`;
    if (musicDir) {
      $("#music-dir-hint").textContent = `保存到 ${musicDir}（歌词随歌曲一起保存，可在设置中修改）`;
    }
  } catch (_) {}
}

function setDownloadKind(kind) {
  state.downloadKind = kind === "music" ? "music" : "video";
  $$("#download-kind button").forEach((btn) => {
    const active = btn.dataset.kind === state.downloadKind;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  $("#download-video").classList.toggle("hidden", state.downloadKind !== "video");
  $("#download-music").classList.toggle("hidden", state.downloadKind !== "music");
  $("#download-desc").textContent = DOWNLOAD_DESC[state.downloadKind];
  try { localStorage.setItem("vidc.downloadKind", state.downloadKind); } catch (_) {}
}

$("#download-kind").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-kind]");
  if (btn) setDownloadKind(btn.dataset.kind);
});

$$("#page-new .paste").forEach((button) => {
  button.addEventListener("click", async () => {
    const input = document.getElementById(button.dataset.input);
    input.focus();
    try {
      const links = (await navigator.clipboard.readText()).trim();
      if (!links) return toast("剪贴板为空", "warn");
      input.value = [input.value.trimEnd(), links].filter(Boolean).join("\n");
      input.scrollTop = input.scrollHeight;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    } catch {
      toast("无法读取剪贴板，请在输入框中手动粘贴", "warn");
    }
  });
});

function currentOptions() {
  const subs = $("#opt-subs").value.split(",").map((s) => s.trim()).filter(Boolean);
  return {
    format: $("#opt-audio").checked ? "audio" : $("#opt-format").value,
    audio_only: $("#opt-audio").checked,
    container: $("#opt-container").value,
    subs,
    dir: $("#opt-dir").value.trim(),
    expand_playlist: $("#opt-expand").checked,
  };
}

function urlsFromInput() {
  return $("#urls").value.split("\n").map((s) => s.trim()).filter(Boolean);
}

function musicUrlsFromInput() {
  return $("#music-urls").value.split("\n").map((s) => s.trim()).filter(Boolean);
}

const MUSIC_LEVELS = ["lossless", "exhigh", "higher", "standard"];
const MUSIC_LABELS = {
  lossless: "无损 FLAC",
  exhigh: "320k MP3",
  higher: "192k 高音质",
  standard: "128k MP3",
};

function qualityLabel(value) {
  const label = String(value || "").toLowerCase();
  if (!label) return "";
  if (label === "audio") return "仅音频";
  if (label === "best" || label === "highest") return "最高画质";
  return MUSIC_LABELS[label] || label;
}

function musicFormatsOf(info) {
  return (info.formats || []).filter((f) => MUSIC_LEVELS.includes(f.id));
}

$("#btn-resolve").addEventListener("click", async () => {
  const urls = urlsFromInput();
  if (!urls.length) return toast("先粘贴至少一个视频链接", "warn");
  const button = $("#btn-resolve");
  button.disabled = true;
  $("#preview").innerHTML = `<div class="hint">正在解析…</div>`;
  try {
    const info = await api("/api/resolve", { method: "POST", body: { url: urls[0], playlist: true } });
    if (musicFormatsOf(info).length) {
      setDownloadKind("music");
      $("#music-urls").value = urls[0];
      renderMusicPreview(info, urls.length);
      toast("识别为音乐链接，已切换到音乐下载", "info");
      return;
    }
    renderPreview(info, urls.length);
  } catch (err) {
    $("#preview").innerHTML = `<div class="preview-error">${esc(err.message)}</div>`;
  } finally {
    button.disabled = false;
  }
});

function effectiveHeight(value, heights) {
  if (!heights.length) return 0;
  const label = String(value || "").toLowerCase();
  if (!label || label === "best" || label === "highest" || label === "audio") return heights[0];
  const match = label.match(/(\d{3,4})/);
  if (!match) return heights[0];
  const target = Number(match[1]);
  return heights.find((h) => h <= target) || heights[heights.length - 1];
}

function effectiveMusicLevel(value, formats) {
  const available = formats.map((f) => f.id);
  const label = String(value || "").toLowerCase();
  const index = MUSIC_LEVELS.indexOf(label);
  if (index >= 0) {
    const lower = available.find((id) => MUSIC_LEVELS.indexOf(id) >= index);
    return lower || available[available.length - 1];
  }
  return available[0];
}

function clearDynamicOptions() {
  $$("#opt-format option.dynamic").forEach((opt) => opt.remove());
  const select = $("#opt-format");
  if (![...select.options].some((opt) => opt.value === select.value)) select.value = "best";
}

function ensureQualityOptions(heights) {
  const select = $("#opt-format");
  const audio = [...select.options].find((opt) => opt.value === "audio");
  heights.forEach((h) => {
    const value = `${h}p`;
    if ([...select.options].some((opt) => opt.value === value)) return;
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = value;
    opt.className = "dynamic";
    select.insertBefore(opt, audio || null);
  });
}

function syncQualityChips() {
  const chips = $$("#preview .quality-chip");
  if (!chips.length) return;
  const heights = chips
    .map((chip) => Number(chip.dataset.height))
    .sort((a, b) => b - a);
  const active = effectiveHeight($("#opt-format").value, heights);
  chips.forEach((chip) => {
    chip.classList.toggle("active", Number(chip.dataset.height) === active);
  });
}

$("#opt-format").addEventListener("change", syncQualityChips);

$("#preview").addEventListener("click", (event) => {
  const chip = event.target.closest(".quality-chip");
  if (!chip) return;
  const select = $("#opt-format");
  const value = chip.dataset.quality;
  if ([...select.options].some((opt) => opt.value === value)) {
    select.value = value;
  }
  syncQualityChips();
});

function renderPreview(info, total) {
  clearDynamicOptions();
  const select = $("#opt-format");
  const formats = (info.formats || []).filter((f) => f.height);
  const sizes = new Map();
  formats.forEach((f) => {
    const size = Number(f.filesize) || 0;
    sizes.set(f.height, Math.max(sizes.get(f.height) || 0, size));
  });
  const heights = [...new Set(formats.map((f) => f.height))]
    .sort((a, b) => b - a)
    .slice(0, 8);
  ensureQualityOptions(heights);
  const active = effectiveHeight(select.value, heights);
  const chips = heights.map((h) => {
    const size = sizes.get(h) || 0;
    const title = size ? `约 ${fmtSize(size)}` : "";
    return `<button type="button" class="pill pill-btn quality-chip${h === active ? " active" : ""}" data-height="${h}" data-quality="${h}p" title="${title}">${h}p</button>`;
  }).join("");
  const meta = [
    info.uploader || "",
    fmtDuration(info.duration),
    sourceLabel(info.site),
    total > 1 ? `已粘贴 ${total} 个链接，此处预览第一个` : "",
  ].filter(Boolean).join(" · ");
  let entries = "";
  if (info.is_playlist) {
    const list = (info.entries || []).slice(0, 6).map((e) =>
      `<li>${esc(e.title)}${e.duration ? ` <span class="muted">${fmtDuration(e.duration)}</span>` : ""}</li>`
    ).join("");
    entries = `<div class="preview-entries"><strong>播放列表 ${info.entries.length} 个条目</strong><ul>${list}</ul></div>`;
  }
  $("#preview").innerHTML = `
    <div class="preview-card">
      ${info.thumbnail ? `<img src="${esc(info.thumbnail)}" alt="" onerror="this.style.display='none'">` : `<div class="thumb-fallback">${esc((info.site || "V")[0])}</div>`}
      <div class="preview-body">
        <h3>${esc(info.title)}</h3>
        <div class="muted">${esc(meta)}</div>
        <div class="pill-row">${chips || `<span class="pill">默认画质</span>`}</div>
        ${chips ? `<div class="preview-hint">点击清晰度标签可切换下载画质，按所选档位下载</div>` : ""}
        ${entries}
      </div>
    </div>`;
}

$("#btn-add").addEventListener("click", async () => {
  const urls = urlsFromInput();
  if (!urls.length) return toast("先粘贴至少一个视频链接", "warn");
  const button = $("#btn-add");
  button.disabled = true;
  const hint = $("#add-hint");
  hint.textContent = "正在解析并创建任务…";
  try {
    const data = await api("/api/tasks", { method: "POST", body: { urls, ...currentOptions() } });
    const failures = data.results.filter((r) => !r.ok && !r.skipped);
    if (data.created > 0) {
      hint.textContent = `已创建 ${data.created} 个任务`;
      toast(`已加入 ${data.created} 个视频任务`, "success");
      $("#urls").value = "";
      $("#preview").innerHTML = "";
      const created = data.results.find((r) => r.ok && r.kind);
      const kind = created && created.kind === "music" ? "music" : "video";
      if (!failures.length) enterTasksPage(kind);
      if (kind === "music") toast("检测到音乐链接，已归入音乐任务", "info");
    }
    if (failures.length) {
      const text = failures.map((f) => `${f.url}\n  ${f.error}`).join("\n\n");
      hint.textContent = `${failures.length} 个链接解析失败`;
      $("#preview").innerHTML = `<div class="preview-error">${esc(text)}</div>`;
    }
  } catch (err) {
    hint.textContent = "";
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

/* ---------------------------------------------------------- music download */
function renderMusicPreview(info, total) {
  const formats = musicFormatsOf(info);
  const select = $("#music-quality");
  const activeLevel = effectiveMusicLevel(select.value, formats);
  if (formats.length) select.value = activeLevel;
  const chips = formats.map((f) => {
    const title = f.filesize ? `约 ${fmtSize(f.filesize)}` : "";
    const label = f.note || MUSIC_LABELS[f.id] || f.id;
    return `<button type="button" class="pill pill-btn quality-chip${f.id === activeLevel ? " active" : ""}" data-level="${f.id}" data-quality="${f.id}" title="${title}">${esc(label)}</button>`;
  }).join("");
  const meta = [
    info.uploader || "",
    fmtDuration(info.duration),
    sourceLabel(info.site),
    total > 1 ? `已粘贴 ${total} 个链接，此处预览第一个` : "",
  ].filter(Boolean).join(" · ");
  $("#music-preview").innerHTML = `
    <div class="preview-card">
      ${info.thumbnail ? `<img src="${esc(info.thumbnail)}" alt="" onerror="this.style.display='none'">` : `<div class="thumb-fallback">${esc((info.site || "M")[0])}</div>`}
      <div class="preview-body">
        <h3>${esc(info.title)}</h3>
        <div class="muted">${esc(meta)}</div>
        <div class="pill-row">${chips || `<span class="pill">默认音质</span>`}</div>
        ${chips ? `<div class="preview-hint">点击音质标签可切换下载音质；歌曲和歌词会保存到音乐目录</div>` : ""}
      </div>
    </div>`;
}

function syncMusicQualityChips() {
  const chips = $$("#music-preview .quality-chip");
  if (!chips.length) return;
  const formats = chips.map((chip) => ({ id: chip.dataset.level }));
  const active = effectiveMusicLevel($("#music-quality").value, formats);
  chips.forEach((chip) => chip.classList.toggle("active", chip.dataset.level === active));
}

$("#music-quality").addEventListener("change", syncMusicQualityChips);

$("#music-preview").addEventListener("click", (event) => {
  const chip = event.target.closest(".quality-chip");
  if (!chip) return;
  const select = $("#music-quality");
  const value = chip.dataset.quality;
  if ([...select.options].some((opt) => opt.value === value)) select.value = value;
  syncMusicQualityChips();
});

$("#btn-music-resolve").addEventListener("click", async () => {
  const urls = musicUrlsFromInput();
  if (!urls.length) return toast("先粘贴至少一个音乐链接", "warn");
  const button = $("#btn-music-resolve");
  button.disabled = true;
  $("#music-preview").innerHTML = `<div class="hint">正在解析…</div>`;
  try {
    const info = await api("/api/resolve", { method: "POST", body: { url: urls[0], playlist: true } });
    if (!musicFormatsOf(info).length) {
      setDownloadKind("video");
      $("#urls").value = urls[0];
      renderPreview(info, urls.length);
      toast("这不是音乐链接，已切换到视频下载", "info");
      return;
    }
    renderMusicPreview(info, urls.length);
  } catch (err) {
    $("#music-preview").innerHTML = `<div class="preview-error">${esc(err.message)}</div>`;
  } finally {
    button.disabled = false;
  }
});

$("#btn-music-add").addEventListener("click", async () => {
  const urls = musicUrlsFromInput();
  if (!urls.length) return toast("先粘贴至少一个音乐链接", "warn");
  const button = $("#btn-music-add");
  button.disabled = true;
  const hint = $("#music-add-hint");
  hint.textContent = "正在解析并创建任务…";
  try {
    const data = await api("/api/tasks", {
      method: "POST",
      body: {
        urls,
        format: $("#music-quality").value || "lossless",
        audio_only: false,
        container: "mp3",
        subs: [],
        dir: "",
        expand_playlist: true,
      },
    });
    const failures = data.results.filter((r) => !r.ok && !r.skipped);
    if (data.created > 0) {
      hint.textContent = `已创建 ${data.created} 个音乐任务`;
      toast(`已加入 ${data.created} 个音乐任务`, "success");
      $("#music-urls").value = "";
      $("#music-preview").innerHTML = "";
      const created = data.results.find((r) => r.ok);
      const kind = !created || !created.kind || created.kind === "music" ? "music" : "video";
      if (!failures.length) enterTasksPage(kind);
      if (kind !== "music") toast("检测到非音乐链接，已归入视频任务", "warn");
    }
    if (failures.length) {
      const text = failures.map((f) => `${f.url}\n  ${f.error}`).join("\n\n");
      hint.textContent = `${failures.length} 个链接解析失败`;
      $("#music-preview").innerHTML = `<div class="preview-error">${esc(text)}</div>`;
    }
  } catch (err) {
    hint.textContent = "";
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

/* ----------------------------------------------------------------- library */
let libraryTimer = null;

function loadLibrary() {
  clearTimeout(libraryTimer);
  libraryTimer = setTimeout(fetchLibrary, 120);
}

async function fetchLibrary() {
  const q = $("#lib-search").value.trim();
  const site = $("#lib-site").value.trim();
  const grid = $("#library-grid");
  try {
    const data = await api(`/api/library?q=${encodeURIComponent(q)}&site=${encodeURIComponent(site)}&limit=300&kind=video`);
    populateSites(data.sites || [], site);
    renderLibrary(data.items || []);
  } catch (err) {
    grid.className = "library-grid";
    grid.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

function populateSiteSelect(select, sites, current, allLabel) {
  const keep = current || select.value || "";
  const options = [`<option value="">${esc(allLabel)}</option>`].concat(
    sites.map((entry) => {
      const value = entry.site || "";
      const count = Number(entry.count) || 0;
      return `<option value="${esc(value)}">${esc(sourceLabel(value))}${count ? ` · ${count}` : ""}</option>`;
    })
  );
  const signature = options.join("|");
  if (select._signature === signature) return;
  select._signature = signature;
  select.innerHTML = options.join("");
  const match = [...select.options].some((opt) => opt.value === keep);
  select.value = match ? keep : "";
}

function populateSites(sites, current) {
  populateSiteSelect($("#lib-site"), sites, current, "全部站点");
}

function thumbMarkup(item) {
  const image = item.thumbnail || item.exists
    ? `<img src="/api/library/${item.id}/thumbnail?v=${encodeURIComponent(item.downloaded_at || 0)}" loading="lazy" alt="" onerror="this.remove()">`
    : "";
  return `<span class="thumb-mark"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"></circle><path d="M10 8.5l5.5 3.5-5.5 3.5z"></path></svg></span>${image}`;
}

function libActions(item) {
  return `<div class="media-actions">
    <button class="btn tiny ghost" data-lib-action="play">播放</button>
    <button class="btn tiny ghost" data-lib-action="reveal">定位</button>
    <button class="btn tiny ghost" data-lib-action="remove">移除</button>
    ${item && item.exists ? `<button class="btn tiny ghost danger" data-lib-action="delete">删除</button>` : ""}
  </div>`;
}

function mediaCard(item) {
  return `
    <article class="media-card lib-item ${item.exists ? "" : "missing"}" data-id="${item.id}">
      <div class="media-thumb">
        ${thumbMarkup(item)}
        <span class="media-play" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M8 5.5v13l11-6.5z"></path></svg></span>
        <span class="media-site">${esc(sourceLabel(item.site))}</span>
        ${item.exists ? "" : `<span class="media-missing">文件缺失</span>`}
      </div>
      <div class="media-body">
        <h4 title="${esc(item.title)}">${esc(item.title)}</h4>
        <div class="muted">${fmtSize(item.size)} · ${esc(item.format || "")}${item.downloaded_at ? ` · ${fmtTime(item.downloaded_at)}` : ""}</div>
        ${libActions(item)}
      </div>
    </article>`;
}

function mediaRow(item) {
  const meta = [sourceLabel(item.site), item.format, fmtSize(item.size), item.downloaded_at ? fmtTime(item.downloaded_at) : ""]
    .filter(Boolean).join(" · ");
  return `
    <article class="media-row lib-item ${item.exists ? "" : "missing"}" data-id="${item.id}">
      <div class="media-row-thumb">
        ${thumbMarkup(item)}
        ${item.exists ? "" : `<span class="media-missing">文件缺失</span>`}
      </div>
      <div class="media-row-body">
        <h4 title="${esc(item.title)}">${esc(item.title)}</h4>
        <div class="muted">${esc(meta)}</div>
      </div>
      ${libActions(item)}
    </article>`;
}

function groupItems(items, keyOf) {
  const groups = new Map();
  items.forEach((item) => {
    const key = keyOf(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  });
  return [...groups.entries()].map(([name, list]) => ({ name, items: list }));
}

function renderGroups(grid, groups) {
  grid.className = "library-groups";
  grid.innerHTML = groups.map((group) => {
    const bytes = group.items.reduce((sum, item) => sum + (Number(item.size) || 0), 0);
    return `
      <section class="lib-group">
        <header class="lib-group-head">
          <h3>${esc(group.name)}</h3>
          <span class="lib-group-meta">${group.items.length} 个 · ${fmtSize(bytes)}</span>
        </header>
        <div class="media-rows">${group.items.map(mediaRow).join("")}</div>
      </section>`;
  }).join("");
}

function renderLibrary(items) {
  const grid = $("#library-grid");
  grid._items = items;
  if (!items.length) {
    grid.className = "library-grid";
    grid.innerHTML = `<div class="empty">没有找到视频。下载完成后会自动出现在这里。</div>`;
    return;
  }

  if (state.libraryView === "folder") {
    const groups = groupItems(items, (item) => (item.dir ? item.dir.split("/").join(" / ") : "根目录"))
      .sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
    renderGroups(grid, groups);
    return;
  }

  if (state.libraryView === "site") {
    const groups = groupItems(items, (item) => sourceLabel(item.site))
      .sort((a, b) => b.items.length - a.items.length || a.name.localeCompare(b.name, "zh-CN"));
    renderGroups(grid, groups);
    return;
  }

  if (state.libraryView === "list") {
    grid.className = "library-groups";
    grid.innerHTML = `<div class="media-rows">${items.map(mediaRow).join("")}</div>`;
    return;
  }

  grid.className = "library-grid";
  grid.innerHTML = items.map(mediaCard).join("");
}

function setLibraryView(view, persist = true) {
  state.libraryView = ["card", "list", "folder", "site"].includes(view) ? view : "card";
  $$("#lib-view button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === state.libraryView);
  });
  if (persist) {
    try { localStorage.setItem("vidc.libraryView", state.libraryView); } catch (_) {}
  }
  const grid = $("#library-grid");
  if (grid._items) renderLibrary(grid._items);
}

$("#lib-view").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-view]");
  if (btn) setLibraryView(btn.dataset.view);
});

$("#lib-search").addEventListener("input", loadLibrary);
$("#lib-site").addEventListener("change", fetchLibrary);

$("#library-grid").addEventListener("click", async (event) => {
  const card = event.target.closest(".lib-item");
  if (!card) return;
  const id = card.dataset.id;
  const item = ($("#library-grid")._items || []).find((entry) => String(entry.id) === id);
  const actionEl = event.target.closest("[data-lib-action]");
  const action = actionEl ? actionEl.dataset.libAction : "play";
  if (action === "play") {
    if (item) openPlayer(item);
    return;
  }
  if (action === "remove") {
    const okToRemove = await confirmAction(
      "从视频库移除这条记录？（文件保留）",
      { title: "移除记录", okText: "移除" }
    );
    if (!okToRemove) return;
    try {
      await api(`/api/library/${id}`, { method: "DELETE" });
      fetchLibrary();
    } catch (err) { toast(err.message, "error"); }
    return;
  }
  if (action === "delete") {
    const name = item ? item.title : "这个视频";
    const okToTrash = await confirmAction(
      `删除「${name}」？\n文件会移到系统回收站，需要时可以还原。`,
      { title: "删除到回收站", okText: "删除", danger: true }
    );
    if (!okToTrash) return;
    try {
      await api(`/api/library/${id}/trash`, { method: "POST" });
      toast("已移到回收站", "success");
      fetchLibrary();
    } catch (err) { toast(err.message, "error"); }
    return;
  }
  try {
    await api(`/api/library/${id}/open?reveal=${action === "reveal"}`, { method: "POST" });
  } catch (err) {
    toast(err.message, "error");
  }
});

$("#btn-lib-rebuild").addEventListener("click", async () => {
  const button = $("#btn-lib-rebuild");
  button.disabled = true;
  try {
    const data = await api("/api/library/rebuild", { method: "POST" });
    toast(`索引完成：新增 ${data.added}，已存在 ${data.skipped}`, "success");
    fetchLibrary();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

/* ------------------------------------------------------------------- music */
let musicTimer = null;

const musicAudio = $("#music-audio");

const musicState = {
  items: [],
  current: null,
  lines: [],
  active: -1,
  dragging: false,
  lyricsToken: 0,
};

function loadMusic() {
  clearTimeout(musicTimer);
  musicTimer = setTimeout(fetchMusic, 120);
}

async function fetchMusic() {
  const q = $("#music-search").value.trim();
  const source = $("#music-source").value.trim();
  const list = $("#music-list");
  try {
    const data = await api(`/api/library?kind=music&q=${encodeURIComponent(q)}&site=${encodeURIComponent(source)}&limit=500`);
    populateSiteSelect($("#music-source"), data.sites || [], source, "全部来源");
    musicState.items = data.items || [];
    renderMusicList(musicState.items);
  } catch (err) {
    musicState.items = [];
    list.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
    syncPlayerControls();
  }
}

function musicById(id) {
  return musicState.items.find((item) => String(item.id) === String(id));
}

function currentMusicIndex() {
  if (!musicState.current) return -1;
  return musicState.items.findIndex((item) => String(item.id) === String(musicState.current.id));
}

function musicRow(item, index) {
  const isCurrent = musicState.current && String(musicState.current.id) === String(item.id);
  const meta = [
    item.uploader || "",
    fmtDuration(item.duration),
    item.format ? String(item.format).toUpperCase() : "",
    fmtSize(item.size),
  ].filter(Boolean).join(" · ");
  const indexMark = isCurrent
    ? `<svg viewBox="0 0 24 24"><path d="M8 9v6"></path><path d="M12 6v12"></path><path d="M16 9v6"></path></svg>`
    : String(index + 1).padStart(2, "0");
  return `
    <article class="music-row${isCurrent ? " current" : ""}${item.exists ? "" : " missing"}" data-id="${item.id}" role="button" tabindex="0">
      <span class="music-index">${indexMark}</span>
      <div class="music-cover">${thumbMarkup(item)}</div>
      <div class="music-info">
        <h4 title="${esc(item.title)}">${esc(item.title)}${item.exists ? "" : ` <span class="music-missing">文件缺失</span>`}</h4>
        <div class="muted">${esc(meta)}</div>
      </div>
      <span class="music-source">${esc(sourceLabel(item.site))}</span>
      <div class="music-actions">
        <button class="btn tiny ghost" type="button" data-music-action="reveal">定位</button>
        <button class="btn tiny ghost" type="button" data-music-action="remove">移除</button>
        ${item.exists ? `<button class="btn tiny ghost danger" type="button" data-music-action="delete">删除</button>` : ""}
      </div>
    </article>`;
}

function renderMusicList(items) {
  const list = $("#music-list");
  if (!items.length) {
    const filtered = $("#music-search").value.trim() || $("#music-source").value.trim();
    list.innerHTML = `<div class="empty">${filtered ? "没有符合条件的歌曲。" : "音乐库是空的。去「新建下载」粘贴歌曲链接，下载后会自动出现在这里。"}</div>`;
    syncPlayerControls();
    return;
  }
  list.innerHTML = items.map((item, index) => musicRow(item, index)).join("");
  syncPlayerControls();
}

function syncPlayState() {
  const playing = !!musicState.current && !musicAudio.paused && !musicAudio.ended;
  $("#mp-toggle").classList.toggle("playing", playing);
  $("#mp-toggle .ico-play").classList.toggle("hidden", playing);
  $("#mp-toggle .ico-pause").classList.toggle("hidden", !playing);
  const label = playing ? "暂停" : "播放";
  $("#mp-toggle").title = label;
  $("#mp-toggle").setAttribute("aria-label", label);
  $$("#music-list .music-row").forEach((row) => {
    row.classList.toggle("playing", playing && row.classList.contains("current"));
  });
}

function syncPlayerControls() {
  const has = currentMusicIndex() >= 0;
  $("#mp-toggle").disabled = !has;
  $("#mp-prev").disabled = !has;
  $("#mp-next").disabled = !has;
  $("#mp-open").disabled = !has;
  $("#btn-music-playall").disabled = !musicState.items.some((item) => item.exists);
  syncPlayState();
}

function parseLrc(text) {
  const lines = [];
  const stampRe = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
  String(text || "").split(/\r?\n/).forEach((raw) => {
    const stamps = [];
    let match;
    stampRe.lastIndex = 0;
    while ((match = stampRe.exec(raw))) {
      const minutes = Number(match[1]);
      const seconds = Number(match[2]);
      const frac = match[3] ? Number(match[3].padEnd(3, "0")) / 1000 : 0;
      stamps.push(minutes * 60 + seconds + frac);
    }
    if (!stamps.length) return;
    const content = raw.replace(stampRe, "").trim();
    if (!content) return;
    stamps.forEach((time) => lines.push({ time, text: content }));
  });
  lines.sort((a, b) => a.time - b.time);
  return lines;
}

function mergeLyrics(original, translation) {
  if (!original.length) return [];
  return original.map((line) => {
    let best = null;
    let bestDiff = Infinity;
    translation.forEach((entry) => {
      const diff = Math.abs(entry.time - line.time);
      if (diff < bestDiff) { bestDiff = diff; best = entry; }
    });
    return { ...line, trans: best && bestDiff <= 1.2 ? best.text : "" };
  });
}

function renderLyrics() {
  const box = $("#mp-lyrics");
  if (!musicState.current) {
    box.innerHTML = `<div class="mp-lyrics-empty">暂无歌词</div>`;
    return;
  }
  if (!musicState.lines.length) {
    const item = musicState.current;
    const canFetch = item && item.exists
      && ["netease", "neteasemusic", "qqmusic"].includes(String(item.site || "").toLowerCase());
    box.innerHTML = `<div class="mp-lyrics-empty">暂无歌词<br><span>支持歌词的歌曲下载时会自动保存 .lrc 文件</span>${canFetch ? `<button class="btn tiny ghost mp-fetch-lyrics" id="mp-fetch-lyrics" type="button">获取歌词</button>` : ""}</div>`;
    return;
  }
  box.innerHTML = musicState.lines.map((line, index) => `
    <p class="mp-line" data-index="${index}">
      <span class="mp-line-text">${esc(line.text)}</span>
      ${line.trans ? `<span class="mp-line-trans">${esc(line.trans)}</span>` : ""}
    </p>`).join("");
  musicState.active = -1;
  box.scrollTop = 0;
  updateActiveLyric(true);
}

async function loadMusicLyrics(item, token) {
  const box = $("#mp-lyrics");
  box.innerHTML = `<div class="mp-lyrics-empty">歌词加载中…</div>`;
  let data = {};
  try {
    data = await api(`/api/library/${item.id}/lyrics`);
  } catch (_) {}
  if (token !== musicState.lyricsToken) return;
  musicState.lines = mergeLyrics(parseLrc(data.lrc || ""), parseLrc(data.translation || ""));
  musicState.active = -1;
  renderLyrics();
}

function updateActiveLyric(forceScroll = false) {
  const lines = musicState.lines;
  if (!lines.length) return;
  const box = $("#mp-lyrics");
  const time = musicAudio.currentTime || 0;
  let index = -1;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].time <= time + 0.15) index = i;
    else break;
  }
  if (index === musicState.active && !forceScroll) return;
  musicState.active = index;
  const els = $$(".mp-line", box);
  els.forEach((el, i) => el.classList.toggle("active", i === index));
  const active = els[index];
  if (active && box.offsetParent !== null) {
    const top = active.offsetTop - box.clientHeight / 2 + active.offsetHeight / 2;
    box.scrollTo({ top: Math.max(0, top), behavior: forceScroll ? "auto" : "smooth" });
  }
}

function updateMusicCover(item) {
  const cover = $("#mp-cover");
  if (item && (item.thumbnail || item.exists)) {
    cover.onerror = () => cover.classList.add("hidden");
    cover.src = `/api/library/${item.id}/thumbnail?v=${encodeURIComponent(item.downloaded_at || 0)}`;
    cover.classList.remove("hidden");
  } else {
    cover.classList.add("hidden");
    cover.removeAttribute("src");
  }
}

function playMusic(item, options = {}) {
  if (!item) return;
  if (!item.exists) {
    toast("文件缺失，可能已被移动或删除", "warn");
    return;
  }
  musicState.current = item;
  musicState.lines = [];
  musicState.active = -1;
  musicState.lyricsToken += 1;
  const token = musicState.lyricsToken;

  $("#mp-title").textContent = item.title || "未命名";
  $("#mp-title").title = item.title || "";
  $("#mp-artist").textContent = [item.uploader || "", fmtDuration(item.duration)].filter(Boolean).join(" · ") || sourceLabel(item.site);
  const sourceEl = $("#mp-source");
  sourceEl.textContent = sourceLabel(item.site);
  sourceEl.classList.remove("hidden");
  const formatEl = $("#mp-format");
  const formatText = item.format ? String(item.format).toUpperCase() : "";
  formatEl.textContent = formatText;
  formatEl.classList.toggle("hidden", !formatText);
  updateMusicCover(item);

  $$("#music-list .music-row").forEach((row) => {
    row.classList.toggle("current", String(row.dataset.id) === String(item.id));
  });

  const seek = $("#mp-seek");
  seek.disabled = false;
  seek.value = 0;
  setRangeFill(seek);
  $("#mp-current").textContent = "0:00";
  $("#mp-duration").textContent = fmtDuration(item.duration) || "0:00";

  musicAudio.src = `/api/library/${item.id}/stream`;
  musicAudio.load();
  syncPlayerControls();
  loadMusicLyrics(item, token);
  if (options.autoplay !== false) {
    const promise = musicAudio.play();
    if (promise && promise.catch) promise.catch(() => {});
  }
  syncPlayState();
  if (window.matchMedia && window.matchMedia("(max-width: 1180px)").matches) {
    $("#music-player").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

function toggleMusicPlay() {
  if (!musicState.current) return;
  if (musicAudio.paused) {
    if (musicAudio.ended) musicAudio.currentTime = 0;
    const promise = musicAudio.play();
    if (promise && promise.catch) promise.catch(() => {});
  } else {
    musicAudio.pause();
  }
}

function playMusicByOffset(offset) {
  const playable = musicState.items.filter((item) => item.exists);
  if (!playable.length) return;
  let index = playable.findIndex((item) => musicState.current && String(item.id) === String(musicState.current.id));
  if (index < 0) index = offset > 0 ? -1 : 0;
  const next = (index + offset + playable.length) % playable.length;
  playMusic(playable[next]);
}

function resetMusicPlayer() {
  musicState.current = null;
  musicState.lines = [];
  musicState.active = -1;
  musicState.lyricsToken += 1;
  musicAudio.pause();
  musicAudio.removeAttribute("src");
  musicAudio.load();
  $("#mp-title").textContent = "未在播放";
  $("#mp-title").title = "";
  $("#mp-artist").textContent = "从左侧列表选择一首歌";
  $("#mp-source").classList.add("hidden");
  $("#mp-format").classList.add("hidden");
  updateMusicCover(null);
  const seek = $("#mp-seek");
  seek.value = 0;
  seek.disabled = true;
  setRangeFill(seek);
  $("#mp-current").textContent = "0:00";
  $("#mp-duration").textContent = "0:00";
  $("#mp-lyrics").innerHTML = `<div class="mp-lyrics-empty">暂无歌词</div>`;
  $$("#music-list .music-row").forEach((row) => row.classList.remove("current", "playing"));
  syncPlayerControls();
}

$("#music-search").addEventListener("input", loadMusic);
$("#music-source").addEventListener("change", fetchMusic);

$("#music-list").addEventListener("click", async (event) => {
  const row = event.target.closest(".music-row");
  if (!row) return;
  const id = row.dataset.id;
  const item = musicById(id);
  const actionEl = event.target.closest("[data-music-action]");
  if (actionEl) {
    const action = actionEl.dataset.musicAction;
    if (action === "reveal") {
      try { await api(`/api/library/${id}/open?reveal=true`, { method: "POST" }); }
      catch (err) { toast(err.message, "error"); }
      return;
    }
    if (action === "remove") {
      const okToRemove = await confirmAction("从音乐库移除这首歌？（文件保留）", { title: "移除记录", okText: "移除" });
      if (!okToRemove) return;
      try {
        await api(`/api/library/${id}`, { method: "DELETE" });
        if (musicState.current && String(musicState.current.id) === String(id)) resetMusicPlayer();
        fetchMusic();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
    if (action === "delete") {
      const name = item ? item.title : "这首歌";
      const okToTrash = await confirmAction(`删除「${name}」？\n文件会移到系统回收站（同名歌词会一起移入），需要时可以还原。`, { title: "删除到回收站", okText: "删除", danger: true });
      if (!okToTrash) return;
      try {
        await api(`/api/library/${id}/trash`, { method: "POST" });
        toast("已移到回收站", "success");
        if (musicState.current && String(musicState.current.id) === String(id)) resetMusicPlayer();
        fetchMusic();
      } catch (err) { toast(err.message, "error"); }
      return;
    }
  }
  if (!item) return;
  if (musicState.current && String(musicState.current.id) === id) toggleMusicPlay();
  else playMusic(item);
});

$("#music-list").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const row = event.target.closest(".music-row");
  if (!row || event.target.closest("button")) return;
  event.preventDefault();
  row.click();
});

$("#btn-music-playall").addEventListener("click", () => {
  const first = musicState.items.find((item) => item.exists);
  if (first) playMusic(first);
});

$("#btn-music-rebuild").addEventListener("click", async () => {
  const button = $("#btn-music-rebuild");
  button.disabled = true;
  try {
    const data = await api("/api/library/rebuild", { method: "POST" });
    toast(`索引完成：新增 ${data.added}，已存在 ${data.skipped}`, "success");
    fetchMusic();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

$("#mp-toggle").addEventListener("click", toggleMusicPlay);
$("#mp-prev").addEventListener("click", () => playMusicByOffset(-1));
$("#mp-next").addEventListener("click", () => playMusicByOffset(1));
$("#mp-open").addEventListener("click", async () => {
  if (!musicState.current) return;
  try {
    await api(`/api/library/${musicState.current.id}/open`, { method: "POST" });
  } catch (err) { toast(err.message, "error"); }
});

const musicSeek = $("#mp-seek");
function setRangeFill(input) {
  const min = Number(input.min) || 0;
  const max = Number(input.max) || 100;
  const value = Number(input.value) || 0;
  const ratio = max > min ? (value - min) / (max - min) : 0;
  input.style.setProperty("--fill", `${Math.min(100, Math.max(0, ratio * 100))}%`);
}
const endSeekDrag = () => { musicState.dragging = false; };
musicSeek.addEventListener("pointerdown", () => { musicState.dragging = true; });
musicSeek.addEventListener("input", () => {
  const duration = musicAudio.duration;
  if (!Number.isFinite(duration) || duration <= 0) return;
  const target = (Number(musicSeek.value) / 1000) * duration;
  $("#mp-current").textContent = fmtDuration(target) || "0:00";
  setRangeFill(musicSeek);
  musicAudio.currentTime = target;
});
musicSeek.addEventListener("change", endSeekDrag);
musicSeek.addEventListener("pointerup", endSeekDrag);
musicSeek.addEventListener("pointercancel", endSeekDrag);

const musicVolume = $("#mp-volume");
musicVolume.addEventListener("input", () => {
  const value = Math.min(100, Math.max(0, Number(musicVolume.value) || 0));
  musicAudio.volume = value / 100;
  setRangeFill(musicVolume);
  try { localStorage.setItem("vidc.musicVolume", String(value)); } catch (_) {}
});
try {
  const savedVolume = Number(localStorage.getItem("vidc.musicVolume"));
  if (Number.isFinite(savedVolume) && savedVolume >= 0 && savedVolume <= 100 && localStorage.getItem("vidc.musicVolume") !== null) {
    musicVolume.value = String(savedVolume);
  }
} catch (_) {}
musicAudio.volume = musicVolume.valueAsNumber / 100;
setRangeFill(musicVolume);
setRangeFill(musicSeek);

musicAudio.addEventListener("play", syncPlayState);
musicAudio.addEventListener("pause", syncPlayState);
musicAudio.addEventListener("ended", () => {
  const playable = musicState.items.filter((item) => item.exists);
  if (playable.length > 1) playMusicByOffset(1);
  else syncPlayState();
});
musicAudio.addEventListener("timeupdate", () => {
  const duration = musicAudio.duration;
  if (Number.isFinite(duration) && duration > 0) {
    if (!musicState.dragging) {
      musicSeek.value = Math.round((musicAudio.currentTime / duration) * 1000);
      setRangeFill(musicSeek);
      $("#mp-current").textContent = fmtDuration(musicAudio.currentTime) || "0:00";
    }
    $("#mp-duration").textContent = fmtDuration(duration) || "0:00";
  }
  updateActiveLyric();
});
musicAudio.addEventListener("loadedmetadata", () => {
  if (Number.isFinite(musicAudio.duration) && musicAudio.duration > 0) {
    $("#mp-duration").textContent = fmtDuration(musicAudio.duration) || "0:00";
  }
});
musicAudio.addEventListener("error", () => {
  if (!musicState.current) return;
  toast("无法播放这首歌：文件可能已损坏或格式不受支持", "error");
});

$("#mp-lyrics").addEventListener("click", async (event) => {
  const fetchBtn = event.target.closest("#mp-fetch-lyrics");
  if (fetchBtn) {
    const item = musicState.current;
    if (!item) return;
    const token = musicState.lyricsToken;
    fetchBtn.disabled = true;
    fetchBtn.textContent = "获取中…";
    try {
      const data = await api(`/api/library/${item.id}/lyrics/fetch`, { method: "POST" });
      if (token !== musicState.lyricsToken) return;
      musicState.lines = mergeLyrics(parseLrc(data.lrc || ""), parseLrc(data.translation || ""));
      musicState.active = -1;
      renderLyrics();
      toast("歌词已保存到歌曲文件旁");
    } catch (err) {
      if (token === musicState.lyricsToken) {
        fetchBtn.disabled = false;
        fetchBtn.textContent = "获取歌词";
      }
      toast(err.message || "没有获取到歌词", "warn");
    }
    return;
  }
  const line = event.target.closest(".mp-line");
  if (!line || !musicState.current) return;
  const entry = musicState.lines[Number(line.dataset.index)];
  if (!entry || musicAudio.readyState < 1) return;
  musicAudio.currentTime = Math.max(0, entry.time + 0.01);
  if (musicAudio.paused) {
    const promise = musicAudio.play();
    if (promise && promise.catch) promise.catch(() => {});
  }
  updateActiveLyric(true);
});

/* ----------------------------------------------------------------- player */
const AUDIO_EXTS = new Set(["mp3", "m4a", "aac", "wav", "opus", "ogg", "flac"]);

const playerSpeed = $("#player-speed");
playerSpeed.addEventListener("change", () => {
  $("#player .player-stage > :not(.hidden)").playbackRate = Number(playerSpeed.value);
});

function openPlayer(item) {
  const overlay = $("#player");
  const video = $("#player-video");
  const audio = $("#player-audio");
  const isAudio = AUDIO_EXTS.has((item.format || "").toLowerCase());
  const element = isAudio ? audio : video;
  const other = isAudio ? video : audio;

  [video, audio].forEach((el) => {
    el.pause();
    el.removeAttribute("src");
    el.load();
  });
  other.classList.add("hidden");
  element.classList.remove("hidden");

  const title = $("#player-title");
  title.title = title.textContent = item.title || "未命名";
  $("#player-meta").textContent = [sourceLabel(item.site), item.format?.toUpperCase(), fmtSize(item.size), fmtDuration(item.duration)]
    .filter(Boolean).join(" · ");

  const hint = $("#player-hint");
  if (item.playable) {
    hint.textContent = "";
    hint.classList.add("hidden");
  } else {
    hint.textContent = `浏览器通常无法直接播放 ${item.format || "该"} 格式，可以用「系统播放器打开」。`;
    hint.classList.remove("hidden");
  }

  overlay.dataset.id = item.id;
  overlay.classList.remove("hidden");
  document.body.classList.add("playing");
  element.src = `/api/library/${item.id}/stream`;
  element.playbackRate = Number(playerSpeed.value);
  const promise = element.play();
  if (promise && promise.catch) promise.catch(() => {});
  $("#player-close").focus();
}

function closePlayer() {
  const overlay = $("#player");
  if (overlay.classList.contains("hidden")) return;
  overlay.classList.add("hidden");
  overlay.dataset.id = "";
  document.body.classList.remove("playing");
  [$("#player-video"), $("#player-audio")].forEach((el) => {
    el.pause();
    el.removeAttribute("src");
    el.load();
  });
}

function showPlayerError() {
  if ($("#player").classList.contains("hidden")) return;
  const hint = $("#player-hint");
  hint.textContent = "内置播放器无法解码该文件（编码或容器不兼容），可以用「系统播放器打开」。";
  hint.classList.remove("hidden");
}

$("#player-close").addEventListener("click", closePlayer);

$("#player").addEventListener("click", (event) => {
  if (event.target === $("#player")) closePlayer();
});

$("#player-open").addEventListener("click", async () => {
  const id = $("#player").dataset.id;
  if (!id) return;
  try {
    await api(`/api/library/${id}/open`, { method: "POST" });
  } catch (err) {
    toast(err.message, "error");
  }
});

for (const media of [$("#player-video"), $("#player-audio")]) {
  media.addEventListener("error", showPlayerError);
  media.addEventListener("play", () => musicAudio.pause());
  media.addEventListener("ratechange", () => {
    if (!media.classList.contains("hidden") && media.hasAttribute("src")) {
      const speed = String(media.playbackRate);
      if (![...playerSpeed.options].some(option => option.value === speed)) {
        playerSpeed.add(new Option(speed + "×", speed));
      }
      playerSpeed.value = speed;
    }
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  closePlayer();
  setThemeMenu(false);
});

/* ------------------------------------------------------------------- sniff */
$("#btn-sniff").addEventListener("click", async () => {
  const url = $("#sniff-url").value.trim();
  if (!url) return toast("请输入网页链接", "warn");
  const button = $("#btn-sniff");
  const status = $("#sniff-status");
  const headers = {};
  $("#sniff-headers").value.split(";").forEach((chunk) => {
    const idx = chunk.indexOf(":");
    if (idx > 0) headers[chunk.slice(0, idx).trim()] = chunk.slice(idx + 1).trim();
  });
  state.sniffHeaders = headers;
  button.disabled = true;
  status.textContent = "正在启动无头浏览器…";
  $("#sniff-results").innerHTML = "";
  try {
    const data = await api("/api/sniff", {
      method: "POST",
      body: { url, wait: Number($("#sniff-wait").value) || 8, headers },
    });
    const results = data.results || [];
    status.textContent = results.length ? `捕获到 ${results.length} 个媒体流` : "没有捕获到媒体流，可以增大等待时间或补充 Referer。";
    renderSniffResults(results);
  } catch (err) {
    status.textContent = "";
    $("#sniff-results").innerHTML = `<div class="preview-error">${esc(err.message)}</div>`;
  } finally {
    button.disabled = false;
  }
});

function renderSniffResults(results) {
  const box = $("#sniff-results");
  if (!results.length) { box.innerHTML = ""; return; }
  box.innerHTML = results.map((item, index) => `
    <div class="sniff-item">
      <div class="sniff-head">
        <span class="pill">${esc(item.type)}</span>
        <span class="muted">${esc(item.size_text || "")}</span>
        <span class="sniff-url" title="${esc(item.url)}">${esc(item.url)}</span>
      </div>
      <div class="sniff-actions">
        <button class="btn tiny primary" data-sniff-index="${index}">下载此流</button>
        <button class="btn tiny ghost" data-copy-index="${index}">复制地址</button>
      </div>
    </div>`).join("");
  box._results = results;
}

$("#sniff-results").addEventListener("click", async (event) => {
  const results = $("#sniff-results")._results || [];
  const downloadBtn = event.target.closest("[data-sniff-index]");
  const copyBtn = event.target.closest("[data-copy-index]");
  if (copyBtn) {
    const item = results[Number(copyBtn.dataset.copyIndex)];
    if (item) {
      try { await navigator.clipboard.writeText(item.url); toast("地址已复制", "success"); }
      catch (_) { toast(item.url, "info"); }
    }
    return;
  }
  if (!downloadBtn) return;
  const item = results[Number(downloadBtn.dataset.sniffIndex)];
  if (!item) return;
  downloadBtn.disabled = true;
  try {
    await api("/api/tasks", {
      method: "POST",
      body: {
        urls: [item.url],
        format: "best",
        container: "mp4",
        headers: { ...state.sniffHeaders, Referer: item.referer || item.page_url || "" },
        force: true,
      },
    });
    toast("已加入下载队列", "success");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    downloadBtn.disabled = false;
  }
});

/* ---------------------------------------------------------------- settings */
const SETTINGS_FIELDS = [
  ["download.dir", "视频目录", "text"],
  ["download.template", "视频命名模板", "text"],
  ["download.music_dir", "音乐目录", "text"],
  ["download.music_template", "音乐命名模板", "text"],
  ["download.concurrency", "全局并发", "number"],
  ["download.per_site_concurrency", "单站点并发", "number"],
  ["download.rate_limit", "限速（如 5M）", "text"],
  ["download.retries", "失败重试", "number"],
  ["download.min_free_gb", "最小剩余空间 (GB)", "number"],
  ["format.default", "默认画质", "text"],
  ["format.container", "默认容器", "text"],
  ["network.proxy", "代理地址", "text"],
  ["network.timeout", "网络超时 (秒)", "number"],
  ["tools.ffmpeg", "ffmpeg 路径", "text"],
  ["server.port", "服务端口", "number"],
  ["cookies.dir", "Cookie 目录", "text"],
];

function getPath(obj, path) {
  return path.split(".").reduce((node, key) => (node == null ? undefined : node[key]), obj);
}

function setPath(obj, path, value) {
  const keys = path.split(".");
  let node = obj;
  keys.slice(0, -1).forEach((key) => { node = node[key] = node[key] || {}; });
  node[keys[keys.length - 1]] = value;
}

async function loadSettings() {
  try {
    state.settings = await api("/api/settings");
    renderSettings(state.settings);
    loadDoctor();
    loadCookies();
    loadAdapters();
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderSettings(settings) {
  const form = $("#settings-form");
  form.innerHTML = SETTINGS_FIELDS.map(([path, label, type]) => {
    const value = getPath(settings, path);
    const input = type === "number"
      ? `<input type="number" step="any" data-path="${path}" value="${esc(value)}">`
      : `<input type="text" data-path="${path}" value="${esc(value)}">`;
    return `<label class="field"><span>${label}</span>${input}</label>`;
  }).join("");
}

$("#btn-save-settings").addEventListener("click", async () => {
  const patch = {};
  $$("#settings-form input").forEach((input) => {
    const path = input.dataset.path;
    let value = input.value.trim();
    if (input.type === "number") value = value === "" ? 0 : Number(value);
    setPath(patch, path, value);
  });
  const button = $("#btn-save-settings");
  button.disabled = true;
  try {
    state.settings = await api("/api/settings", { method: "PUT", body: patch });
    $("#settings-hint").textContent = "已保存";
    toast("设置已保存", "success");
    setTimeout(() => { $("#settings-hint").textContent = ""; }, 2500);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
  }
});

async function loadDoctor() {
  const box = $("#doctor-list");
  box.innerHTML = `<div class="empty">检查中…</div>`;
  try {
    const data = await api("/api/doctor");
    box.innerHTML = (data.checks || []).map((check) => `
      <div class="doctor-row">
        <span class="doctor-mark ${check.ok ? "ok" : "bad"}">${check.ok ? "正常" : "异常"}</span>
        <div>
          <strong>${esc(check.name)}</strong>
          <div class="muted">${esc(check.detail)}</div>
          ${!check.ok && check.hint ? `<div class="hint">${esc(check.hint)}</div>` : ""}
        </div>
      </div>`).join("");
  } catch (err) {
    box.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

$("#btn-doctor").addEventListener("click", loadDoctor);

async function loadCookies() {
  const box = $("#cookie-list");
  try {
    const data = await api("/api/cookies");
    const items = data.cookies || [];
    box.innerHTML = items.length ? items.map((item) => `
      <div class="cookie-row">
        <div>
          <strong>${esc(item.site)}</strong>
          <span class="muted">${item.count} 条${item.expired ? ` · ${item.expired} 条已过期` : ""}</span>
          <div class="muted small">${esc((item.domains || []).join(", "))}</div>
        </div>
        <button class="btn tiny ghost danger" data-cookie-delete="${esc(item.site)}">删除</button>
      </div>`).join("") : `<div class="empty">还没有导入 Cookie。</div>`;
  } catch (err) {
    box.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

$("#cookie-list").addEventListener("click", async (event) => {
  const btn = event.target.closest("[data-cookie-delete]");
  if (!btn) return;
  try {
    await api(`/api/cookies/${encodeURIComponent(btn.dataset.cookieDelete)}`, { method: "DELETE" });
    loadCookies();
  } catch (err) { toast(err.message, "error"); }
});

$("#btn-cookie-import").addEventListener("click", async () => {
  const site = $("#cookie-site").value.trim();
  if (!site) return toast("请填写站点名称", "warn");
  const button = $("#btn-cookie-import");
  button.disabled = true;
  try {
    const data = await api("/api/cookies/import", {
      method: "POST",
      body: {
        site,
        browser: $("#cookie-browser").value,
        domain: $("#cookie-domain").value.trim(),
        cookie: $("#cookie-text").value.trim(),
      },
    });
    $("#cookie-hint").textContent = `已保存 ${data.count} 条 Cookie`;
    $("#cookie-text").value = "";
    loadCookies();
  } catch (err) {
    $("#cookie-hint").textContent = err.message;
  } finally {
    button.disabled = false;
  }
});

async function loadAdapters() {
  const box = $("#adapter-list");
  try {
    const data = await api("/api/adapters");
    box.innerHTML = (data.adapters || []).map((item) => `
      <div class="adapter-row">
        <strong>${esc(item.name)}</strong>
        <span class="muted">${esc((item.domains || []).join(", "))}</span>
      </div>`).join("") || `<div class="empty">没有适配器。</div>`;
  } catch (err) {
    box.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

/* -------------------------------------------------------------------- boot */
$("#footer-year").textContent = new Date().getFullYear();
try {
  setLibraryView(localStorage.getItem("vidc.libraryView") || "card", false);
} catch (_) {
  setLibraryView("card", false);
}
try {
  setDownloadKind(localStorage.getItem("vidc.downloadKind") || "video");
} catch (_) {
  setDownloadKind("video");
}
showPage("new");
connect();
