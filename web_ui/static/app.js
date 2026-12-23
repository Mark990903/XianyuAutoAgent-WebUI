const state = {
  logs: [],
  prompts: [],
  drafts: {},
  activePromptKey: "classify",
  sandboxHistory: [],
  cachedItems: [],
  itemsBatchMode: false,
  selectedItemIds: new Set(),
  ws: null,
  wsFailCount: 0,
  appExited: false,
  updating: false,
  uptimeTimer: null,
  updateCheckTimer: null,
  cookieLoginPollTimer: null,
  botStartedAt: null,
  botRunning: false,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function toast(msg, type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("#toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401) {
      $("#auth-modal").classList.remove("hidden");
    }
    throw new Error(data.detail || data.error || `请求失败 (${res.status})`);
  }
  return data;
}

function formatDuration(sec) {
  const s = Math.max(0, Math.floor(sec));
  const h = String(Math.floor(s / 3600)).padStart(2, "0");
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const r = String(s % 60).padStart(2, "0");
  return `${h}:${m}:${r}`;
}

function formatTime(ts) {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

/* ---------- Navigation ---------- */
$$(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.tab;
    if (btn.classList.contains("active")) return;
    $$(".nav-item").forEach((b) => {
      b.classList.toggle("active", b === btn);
      if (b === btn) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    window.scrollTo(0, 0);
    if (tab === "dashboard") {
      const box = $("#log-container");
      box.scrollTop = box.scrollHeight;
    }
    if (tab === "config") loadConfig();
    if (tab === "items") loadItemsTab();
    if (tab === "prompts") {
      loadPrompts();
      loadItemsForSandbox();
    }
    if (tab === "history") loadChats();
  });
});

/* ---------- Status & Logs ---------- */
function renderStatus(data) {
  const bot = data.bot || data;
  state.botRunning = Boolean(bot.running);
  state.botStartedAt = bot.started_at || null;
  const running = state.botRunning;
  const label = running ? "运行中" : "已停止";
  $("#sidebar-status").classList.toggle("online", running);
  $("#sidebar-status").classList.toggle("offline", !running);
  $("#sidebar-status-text").textContent = label;
  $("#stat-running").textContent = label;
  $("#stat-running").dataset.tone = running ? "ok" : "idle";
  $("#stat-pid").textContent = running
    ? "自动值守中"
    : (bot.last_exit_code && bot.last_exit_code !== 0
      ? "上次异常中断，可复制诊断信息排查"
      : "当前未运行");
  $("#stat-heartbeat").textContent = bot.last_heartbeat_at
    ? `最近通讯 ${formatTime(bot.last_heartbeat_at)}`
    : (running ? "等待闲鱼响应" : "未连接");

  // A stopped worker may still have its last successful token check.
  const token = $("#stat-token");
  if (!running || bot.token_ok == null) {
    token.textContent = running ? "连接中" : "未启动";
    token.dataset.tone = "idle";
  } else {
    token.textContent = bot.token_ok ? "已连接" : "认证异常";
    token.dataset.tone = bot.token_ok ? "ok" : "error";
  }

  if (typeof data.model_name === "string") {
    $("#stat-model").textContent = data.model_name || "未配置";
    $("#stat-model").classList.toggle("long", data.model_name.length > 11);
    $("#sidebar-model").textContent = `模型 · ${data.model_name || "未配置"}`;
  }
  if (data.app_version) $("#sidebar-version").textContent = `v${data.app_version}`;
  if (typeof data.env_ready === "boolean") {
    $("#stat-env").textContent = data.env_ready ? "配置已就绪" : "请先配置密钥和 Cookie";
  }
  if (data.simulate_human_typing !== undefined) {
    $("#stat-typing").textContent = `拟人延迟已${data.simulate_human_typing === "True" ? "开启" : "关闭"}`;
  }

  $("#btn-start").disabled = running;
  $("#btn-stop").disabled = !running;
  $("#btn-restart").disabled = false;
  $("#btn-restart").classList.toggle("btn-primary", running);
  const saveCfgBtn = $("#btn-save-config");
  if (saveCfgBtn) {
    saveCfgBtn.textContent = running ? "保存并重启" : "保存配置";
  }
  updateUptimeDisplay();
}

function updateUptimeDisplay() {
  $("#stat-uptime").textContent = state.botRunning && state.botStartedAt
    ? formatDuration(Date.now() / 1000 - state.botStartedAt) : "00:00:00";
}

// Keep the full text for searching and inspection, including unrecognised log formats.
const logPrefix = /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?\s*\|\s*\w+\s*\|\s*\S+:\S+:\d+ - /;
const buyerLine = /^用户: (.*?) \(ID: [^)]+\), 商品: [^,]+, 会话: [^,]+, 消息: /;

function describeLog(entry) {
  const text = entry.text.replace(logPrefix, "");
  if (text.includes("尚未录入「我的商品」")) {
    return ["未录入", "warn", text];
  }
  if (text.includes("RGV587_ERROR") || text.includes("获取商品信息失败")) {
    return ["需录入", "warn", "商品尚未录入「我的商品」，已跳过自动回复（录入后立即生效）"];
  }
  if (["ERROR", "CRITICAL"].includes(entry.level)) return ["错误", "error", text];
  if (entry.level === "WARNING") return ["警告", "warn", text];
  if (buyerLine.test(text)) return ["买家", "buyer", text.replace(buyerLine, "$1 · ")];
  if (text.startsWith("机器人回复:")) return ["AI 回复", "reply", text.slice("机器人回复:".length).trimStart()];
  if (text.startsWith("卖家人工回复")) return ["卖家", "reply", text];
  if (entry.is_heartbeat) return ["心跳", "", text];
  if (entry.level === "DEBUG") return ["调试", "", text];
  if (/^(模拟人工输入|从.*获取商品信息|用户 |检测到系统消息)/.test(text)) return ["运行", "", text];
  return ["系统", "", text];
}

function textElement(tag, className, content) {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = content;
  return el;
}

function createLogRow(entry) {
  const [label, tone, message] = describeLog(entry);
  const row = document.createElement("details");
  row.className = "log-line";
  row.dataset.id = String(entry.id);
  const summary = document.createElement("summary");
  summary.title = "展开或收起原始日志";
  summary.append(
    textElement("time", "log-time", formatTime(entry.ts)),
    textElement("span", tone ? `log-label log-${tone}` : "log-label", label),
    textElement("span", "log-message", message)
  );
  row.append(summary, textElement("pre", "log-raw", entry.text));
  return row;
}

function logFilter() {
  const keyword = $("#log-filter").value.trim().toLowerCase();
  return (entry) => {
    if (entry.is_heartbeat) return false;
    if (entry.level === "DEBUG") return false;
    if (entry.text.includes("unregistered_item_skipped")) return false;
    if (keyword && !entry.text.toLowerCase().includes(keyword)) return false;
    return true;
  };
}

function renderLogs() {
  const box = $("#log-container");
  const visible = state.logs.filter(logFilter());
  $("#log-empty").textContent = state.logs.length ? "没有符合筛选条件的日志" : "暂无日志";
  box.replaceChildren(...visible.map(createLogRow));
  box.scrollTop = box.scrollHeight;
}

function appendLog(entry) {
  const box = $("#log-container");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  state.logs.push(entry);
  if (state.logs.length > 2000) {
    const removed = state.logs.shift();
    if (box.firstElementChild?.dataset.id === String(removed.id)) box.firstElementChild.remove();
  }
  if (!logFilter()(entry)) {
    $("#log-empty").textContent = "没有符合筛选条件的日志";
    return;
  }
  box.appendChild(createLogRow(entry));
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function setLogConnection(online) {
  const dot = $("#log-live");
  dot.classList.toggle("online", online);
  dot.title = online ? "实时日志已连接" : "日志连接中断，正在重连";
  dot.setAttribute("aria-label", dot.title);
}

function connectLogWS() {
  if (state.ws) {
    try { state.ws.close(); } catch (_) {}
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/logs`);
  state.ws = ws;

  ws.onopen = () => {
    state.wsFailCount = 0;
    setLogConnection(true);
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "log") appendLog(msg.data);
      if (msg.type === "status") renderStatus({ bot: msg.data });
      if (msg.type === "app_shutdown") showAppExitedPage();
    } catch (_) {}
  };
  ws.onclose = async () => {
    if (state.ws !== ws || state.appExited) return;
    setLogConnection(false);
    if (state.updating) return;
    state.wsFailCount += 1;
    if (state.wsFailCount >= 2) {
      try {
        const res = await fetch("/api/status", { cache: "no-store" });
        if (!res.ok) throw new Error("down");
        state.wsFailCount = 0;
      } catch (_) {
        showAppExitedPage();
        return;
      }
    }
    setTimeout(connectLogWS, 1800);
  };
}

async function refreshDashboard() {
  const [st, lg] = await Promise.all([
    api("/api/status"),
    api("/api/logs?hide_heartbeat=false&limit=500"),
  ]);
  renderStatus(st);
  state.logs = lg.logs || [];
  renderLogs();
}

$("#btn-start").addEventListener("click", async () => {
  try {
    const res = await api("/api/bot/start", { method: "POST" });
    renderStatus(res);
    toast("机器人已启动");
  } catch (e) {
    toast(e.message, "err");
  }
});

$("#btn-stop").addEventListener("click", async () => {
  try {
    const res = await api("/api/bot/stop", { method: "POST" });
    renderStatus(res);
    toast("机器人已停止");
  } catch (e) {
    toast(e.message, "err");
  }
});

$("#btn-restart").addEventListener("click", async () => {
  try {
    const res = await api("/api/bot/restart", { method: "POST" });
    renderStatus(res);
    toast("机器人已重启");
  } catch (e) {
    toast(e.message, "err");
  }
});

$("#log-filter").addEventListener("input", renderLogs);
$("#btn-copy-diag").addEventListener("click", async () => {
  try {
    const { report } = await api("/api/diagnostics");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(report);
    } else {
      const ta = document.createElement("textarea");
      ta.value = report;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast("已复制脱敏诊断报告，可直接发送给开发者排查");
  } catch (e) {
    toast(e.message, "err");
  }
});
$("#btn-clear-logs").addEventListener("click", async () => {
  try {
    await api("/api/logs/clear", { method: "POST" });
    state.logs = [];
    renderLogs();
  } catch (e) {
    toast(e.message, "err");
  }
});

/* ---------- Config ---------- */
async function loadConfig() {
  try {
    const { config } = await api("/api/config");
    $("#cfg-api-key").value = config.API_KEY || "";
    $("#cfg-model-name").value = config.MODEL_NAME || "qwen-max";
    $("#cfg-base-url").value = config.MODEL_BASE_URL || "";
    $("#cfg-cookies").value = config.COOKIES_STR || "";
    $("#cfg-toggle").value = config.TOGGLE_KEYWORDS || "。";
    $("#cfg-typing").value = config.SIMULATE_HUMAN_TYPING === "False" ? "False" : "True";
    syncPreset();
    checkCookieLoginAvailability();
  } catch (e) {
    toast(e.message, "err");
  }
}

async function checkCookieLoginAvailability() {
  const btn = $("#btn-cookie-login");
  if (!btn) return;
  try {
    const info = await api("/api/cookie-login/available");
    if (!info.available) {
      btn.disabled = true;
      btn.title = "当前环境未检测到本机 Chrome/Edge 浏览器，请手动粘贴 Cookie";
    } else if (!state.cookieLoginPollTimer) {
      btn.disabled = false;
      btn.title = `使用本机 ${info.browser_name} 打开闲鱼网页版扫码登录`;
    }
  } catch (_) {}
}

function stopCookieLoginPolling() {
  if (state.cookieLoginPollTimer) {
    clearInterval(state.cookieLoginPollTimer);
    state.cookieLoginPollTimer = null;
  }
}

function setCookieLoginUI(statusObj) {
  const btn = $("#btn-cookie-login");
  const cancelBtn = $("#btn-cookie-login-cancel");
  const banner = $("#cookie-login-banner");
  const st = statusObj.state || "idle";
  const active = st === "launching" || st === "waiting";

  btn.disabled = active;
  btn.textContent = active ? "等待扫码登录..." : "扫码一键获取 Cookie";
  cancelBtn.classList.toggle("hidden", !active);

  if (statusObj.message) {
    banner.textContent = statusObj.message;
    banner.className = "banner cookie-login-banner"
      + (st === "success" ? " ok" : "")
      + (st === "error" || st === "timeout" ? " err" : "");
    banner.classList.remove("hidden");
  }
}

async function pollCookieLoginStatus() {
  try {
    const res = await api("/api/cookie-login/status");
    setCookieLoginUI(res);
    if (res.state === "success") {
      stopCookieLoginPolling();
      if (res.cookie) {
        $("#cfg-cookies").value = res.cookie;
      }
      toast(state.botRunning ? "已自动获取闲鱼 Cookie，请点击右上角「保存并重启」生效" : "已自动获取闲鱼 Cookie，请点击右上角「保存配置」");
    } else if (["cancelled", "timeout", "error", "idle"].includes(res.state)) {
      stopCookieLoginPolling();
    }
  } catch (e) {
    stopCookieLoginPolling();
    setCookieLoginUI({ state: "error", message: `查询扫码状态失败：${e.message}` });
  }
}

$("#btn-cookie-login").addEventListener("click", async () => {
  stopCookieLoginPolling();
  const banner = $("#cookie-login-banner");
  banner.className = "banner cookie-login-banner";
  banner.textContent = "正在启动本机浏览器打开闲鱼网页版...";
  banner.classList.remove("hidden");
  $("#btn-cookie-login").disabled = true;
  $("#btn-cookie-login").textContent = "正在启动...";
  try {
    const res = await api("/api/cookie-login/start", { method: "POST" });
    setCookieLoginUI(res);
    state.cookieLoginPollTimer = setInterval(pollCookieLoginStatus, 1000);
  } catch (e) {
    setCookieLoginUI({ state: "error", message: e.message });
    toast(e.message, "err");
  }
});

$("#btn-cookie-login-cancel").addEventListener("click", async () => {
  stopCookieLoginPolling();
  try {
    const res = await api("/api/cookie-login/cancel", { method: "POST" });
    setCookieLoginUI(res);
  } catch (e) {
    setCookieLoginUI({ state: "cancelled", message: "已取消等待" });
  }
});

function collectConfig(restart) {
  return {
    API_KEY: $("#cfg-api-key").value.trim(),
    MODEL_NAME: $("#cfg-model-name").value.trim(),
    MODEL_BASE_URL: $("#cfg-base-url").value.trim(),
    COOKIES_STR: $("#cfg-cookies").value.replace(/[\r\n]+/g, "").trim(),
    TOGGLE_KEYWORDS: $("#cfg-toggle").value.trim(),
    SIMULATE_HUMAN_TYPING: $("#cfg-typing").value,
    restart,
  };
}

async function saveConfig(restart) {
  try {
    const res = await api("/api/config", {
      method: "PUT",
      body: JSON.stringify(collectConfig(restart)),
    });
    renderStatus({
      bot: res.bot,
      env_ready: res.env_ready,
      model_name: $("#cfg-model-name").value.trim(),
      simulate_human_typing: $("#cfg-typing").value,
    });
    toast(restart ? "配置已保存并重启机器人" : "配置已保存（可在「运行控制台」随时启动机器人）");
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-save-config").addEventListener("click", () => saveConfig(Boolean(state.botRunning)));

$("#btn-test-llm").addEventListener("click", async () => {
  const btn = $("#btn-test-llm");
  const banner = $("#llm-test-banner");
  banner.className = "banner";
  banner.textContent = "正在同时测试大模型接口与闲鱼 Cookie 登录态...";
  banner.classList.remove("hidden");
  btn.disabled = true;

  try {
    const [llmSettled, cookieSettled] = await Promise.allSettled([
      api("/api/config/test-llm", {
        method: "POST",
        body: JSON.stringify({
          API_KEY: $("#cfg-api-key").value.trim(),
          MODEL_BASE_URL: $("#cfg-base-url").value.trim(),
          MODEL_NAME: $("#cfg-model-name").value.trim(),
        }),
      }),
      api("/api/config/test-cookie", {
        method: "POST",
        body: JSON.stringify({
          COOKIES_STR: $("#cfg-cookies").value.replace(/[\r\n]+/g, "").trim(),
        }),
      }),
    ]);

    const llmRes = llmSettled.status === "fulfilled"
      ? llmSettled.value
      : { ok: false, error: llmSettled.reason?.message || "请求异常" };
    const cookieRes = cookieSettled.status === "fulfilled"
      ? cookieSettled.value
      : { ok: false, error: cookieSettled.reason?.message || "请求异常" };

    const llmLine = document.createElement("div");
    llmLine.className = `test-result-line ${llmRes.ok ? "ok" : "err"}`;
    llmLine.textContent = llmRes.ok
      ? `✅ 大模型：${llmRes.model} 连接成功，回复「${llmRes.reply}」（${llmRes.latency_ms}ms）`
      : `❌ 大模型：${llmRes.error}`;

    const cookieLine = document.createElement("div");
    cookieLine.className = `test-result-line ${cookieRes.ok ? "ok" : "err"}`;
    cookieLine.textContent = cookieRes.ok
      ? `✅ 闲鱼账号：Cookie 有效（账号 ID: ${cookieRes.unb}，${cookieRes.latency_ms}ms）`
      : `❌ 闲鱼账号：${cookieRes.error}`;

    const bothOk = Boolean(llmRes.ok && cookieRes.ok);
    const bothErr = Boolean(!llmRes.ok && !cookieRes.ok);
    banner.className = `banner ${bothOk ? "ok" : (bothErr ? "err" : "warn")}`;
    banner.replaceChildren(llmLine, cookieLine);
  } finally {
    btn.disabled = false;
  }
});

const API_KEY_GUIDES = [
  { match: "dashscope.aliyuncs.com", label: "前往阿里云百炼获取密钥 ↗", url: "https://bailian.console.aliyun.com/?apiKey=1#/api-key" },
  { match: "api.deepseek.com", label: "前往 DeepSeek 获取密钥 ↗", url: "https://platform.deepseek.com/api_keys" },
  { match: "open.bigmodel.cn", label: "前往智谱开放平台获取密钥 ↗", url: "https://open.bigmodel.cn/usercenter/apikeys" },
];

function syncApiKeyGuide(baseUrl) {
  const link = $("#api-key-guide-link");
  if (!link) return;
  const hit = API_KEY_GUIDES.find((g) => baseUrl.includes(g.match));
  if (hit) {
    link.href = hit.url;
    link.textContent = hit.label;
    link.classList.remove("hidden");
  } else {
    link.classList.add("hidden");
  }
}

function syncPreset() {
  const model = $("#cfg-model-name").value.trim();
  const url = $("#cfg-base-url").value.trim();
  for (const btn of $$(".preset-btn")) {
    const active = btn.dataset.model === model && btn.dataset.url === url;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }
  syncApiKeyGuide(url);
}
$("#cfg-model-name").addEventListener("input", syncPreset);
$("#cfg-base-url").addEventListener("input", syncPreset);
$$(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#cfg-base-url").value = btn.dataset.url;
    $("#cfg-model-name").value = btn.dataset.model;
    syncPreset();
    toast(`已填充 ${btn.textContent}，记得填写对应 API_KEY 并保存`);
  });
});

$$(".toggle-vis").forEach((btn) => {
  btn.addEventListener("click", () => {
    const input = document.getElementById(btn.dataset.target);
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    btn.textContent = show ? "隐藏" : "显示";
  });
});

/* ---------- Prompts & Sandbox ---------- */
async function loadPrompts() {
  try {
    const { prompts } = await api("/api/prompts");
    state.prompts = prompts;
    for (const p of prompts) {
      if (!(p.key in state.drafts)) {
        state.drafts[p.key] = p.content;
      }
    }
    selectPrompt(state.activePromptKey);
  } catch (e) {
    toast(e.message, "err");
  }
}

function renderPromptTabs() {
  const wrap = $("#prompt-tabs");
  wrap.innerHTML = "";
  for (const p of state.prompts) {
    const btn = document.createElement("button");
    btn.className = `prompt-tab ${p.key === state.activePromptKey ? "active" : ""}`;
    btn.textContent = p.title;
    btn.addEventListener("click", () => selectPrompt(p.key));
    wrap.appendChild(btn);
  }
}

function selectPrompt(key) {
  state.activePromptKey = key;
  renderPromptTabs();
  const p = state.prompts.find((x) => x.key === key);
  if (!p) return;
  $("#prompt-title").textContent = p.title;
  $("#prompt-desc").textContent = p.desc;
  const text = state.drafts[key] ?? p.content;
  $("#prompt-textarea").value = text;
  $("#prompt-len").textContent = `${text.length} 字`;
}

$("#prompt-textarea").addEventListener("input", (e) => {
  state.drafts[state.activePromptKey] = e.target.value;
  $("#prompt-len").textContent = `${e.target.value.length} 字`;
});

async function saveActivePrompt(restart) {
  const key = state.activePromptKey;
  const content = $("#prompt-textarea").value;
  try {
    await api(`/api/prompts/${key}`, {
      method: "PUT",
      body: JSON.stringify({ content }),
    });
    const p = state.prompts.find((x) => x.key === key);
    if (p) p.content = content;
    state.drafts[key] = content;
    if (restart) {
      await api("/api/bot/restart", { method: "POST" });
      toast("提示词已保存并重启机器人生效");
    } else {
      toast("提示词已保存（重启机器人后对线上生效，沙盒已可立即测试）");
    }
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-save-prompt").addEventListener("click", () => saveActivePrompt(false));
$("#btn-save-prompt-restart").addEventListener("click", () => saveActivePrompt(true));

$("#btn-reset-prompt").addEventListener("click", async () => {
  const key = state.activePromptKey;
  if (!confirm("确定要恢复为官方默认模板吗？当前修改将被覆盖。")) return;
  try {
    const res = await api(`/api/prompts/${key}/reset`, { method: "POST" });
    state.drafts[key] = res.content;
    const p = state.prompts.find((x) => x.key === key);
    if (p) p.content = res.content;
    selectPrompt(key);
    toast("已恢复默认模板");
  } catch (e) {
    toast(e.message, "err");
  }
});

async function loadItemsForSandbox() {
  try {
    const { items } = await api("/api/items");
    state.cachedItems = items;
    const sel = $("#sandbox-item-select");
    const current = sel.value;
    sel.innerHTML = '<option value="">-- 手动填写商品描述 --</option>';
    for (const it of items) {
      const opt = document.createElement("option");
      opt.value = it.item_id;
      opt.textContent = `[¥${it.price ?? "-"}] ${it.title}`;
      sel.appendChild(opt);
    }
    sel.value = current;
  } catch (_) {}
}

$("#sandbox-item-select").addEventListener("change", (e) => {
  const it = state.cachedItems.find((x) => x.item_id === e.target.value);
  if (it) {
    $("#sandbox-item-desc").value = `商品标题：${it.title}\n当前售价：${it.price}元\n商品详情：${it.description}`;
  }
});

/* ---------- My Items ---------- */
function resetItemForm() {
  $("#item-form-title").textContent = "录入商品";
  $("#item-input-id").value = "";
  $("#item-input-title").value = "";
  $("#item-input-price").value = "";
  $("#item-input-desc").value = "";
  $("#item-fetch-banner").classList.add("hidden");
}

function editItemIntoForm(it) {
  $("#item-form-title").textContent = "编辑商品";
  $("#item-input-id").value = it.item_id;
  $("#item-input-title").value = it.title || "";
  $("#item-input-price").value = it.price ?? "";
  $("#item-input-desc").value = it.description || "";
  $("#item-fetch-banner").classList.add("hidden");
  $("#item-input-title").focus();
}

function syncItemsBatchBar() {
  const bar = $("#items-batch-bar");
  const modeBtn = $("#btn-items-batch-mode");
  const delBtn = $("#btn-items-batch-delete");
  const selAll = $("#chk-items-select-all");
  const total = state.cachedItems.length;
  const count = state.selectedItemIds.size;

  if (!total && state.itemsBatchMode) {
    state.itemsBatchMode = false;
    state.selectedItemIds.clear();
  }

  modeBtn.disabled = total === 0;
  modeBtn.textContent = state.itemsBatchMode ? "退出批量" : "批量删除";
  bar.classList.toggle("hidden", !state.itemsBatchMode);
  delBtn.disabled = count === 0;
  delBtn.textContent = `删除选中 (${count})`;
  selAll.checked = total > 0 && count === total;
  selAll.indeterminate = count > 0 && count < total;
}

function renderItemsList() {
  const items = state.cachedItems;
  $("#items-count").textContent = items.length;
  const list = $("#items-list");
  list.innerHTML = "";
  syncItemsBatchBar();

  if (!items.length) {
    list.innerHTML = '<div class="chat-empty">还没有录入商品，在左侧添加你的第一个在售商品吧</div>';
    return;
  }

  for (const it of items) {
    const id = String(it.item_id);
    const checked = state.selectedItemIds.has(id);
    const card = document.createElement("div");
    card.className = `item-card${state.itemsBatchMode ? " batch-mode" : ""}${checked ? " selected" : ""}`;

    const head = document.createElement("div");
    head.className = "item-card-head";

    if (state.itemsBatchMode) {
      const titleWrap = document.createElement("div");
      titleWrap.className = "item-card-title-wrap";
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = checked;
      chk.setAttribute("aria-label", `选择 ${it.title || id}`);
      chk.addEventListener("click", (e) => e.stopPropagation());
      chk.addEventListener("change", () => {
        if (chk.checked) state.selectedItemIds.add(id);
        else state.selectedItemIds.delete(id);
        card.classList.toggle("selected", chk.checked);
        syncItemsBatchBar();
      });
      titleWrap.append(chk, textElement("div", "item-card-title", it.title || `商品 ${id}`));
      head.append(titleWrap, textElement("div", "item-card-price", `¥${it.price ?? "-"}`));

      card.addEventListener("click", () => {
        chk.checked = !chk.checked;
        chk.dispatchEvent(new Event("change"));
      });
    } else {
      head.append(
        textElement("div", "item-card-title", it.title || `商品 ${id}`),
        textElement("div", "item-card-price", `¥${it.price ?? "-"}`)
      );
    }

    const desc = textElement("div", "item-card-desc", it.description || "暂无详细描述");

    const foot = document.createElement("div");
    foot.className = "item-card-foot";
    const actions = document.createElement("div");
    actions.className = "item-card-actions";

    if (!state.itemsBatchMode) {
      const btnEdit = document.createElement("button");
      btnEdit.className = "btn btn-sm";
      btnEdit.textContent = "编辑";
      btnEdit.addEventListener("click", () => editItemIntoForm(it));

      const btnDel = document.createElement("button");
      btnDel.className = "btn btn-sm btn-danger";
      btnDel.textContent = "删除";
      btnDel.addEventListener("click", async () => {
        if (!confirm(`确定删除商品「${it.title}」吗？`)) return;
        try {
          await api(`/api/items/${encodeURIComponent(id)}`, { method: "DELETE" });
          toast("商品已删除");
          await loadItemsTab();
          await loadItemsForSandbox();
        } catch (e) {
          toast(e.message, "err");
        }
      });

      actions.append(btnEdit, btnDel);
    }

    foot.append(textElement("span", "", `编号 ${id}`), actions);
    card.append(head, desc, foot);
    list.appendChild(card);
  }
}

async function loadItemsTab() {
  try {
    const { items } = await api("/api/items");
    state.cachedItems = items;
    const validIds = new Set(items.map((it) => String(it.item_id)));
    for (const id of Array.from(state.selectedItemIds)) {
      if (!validIds.has(id)) state.selectedItemIds.delete(id);
    }
    renderItemsList();
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-items-batch-mode").addEventListener("click", () => {
  state.itemsBatchMode = !state.itemsBatchMode;
  if (!state.itemsBatchMode) state.selectedItemIds.clear();
  renderItemsList();
});

$("#btn-items-batch-cancel").addEventListener("click", () => {
  state.itemsBatchMode = false;
  state.selectedItemIds.clear();
  renderItemsList();
});

$("#chk-items-select-all").addEventListener("change", (e) => {
  if (e.target.checked) {
    state.selectedItemIds = new Set(state.cachedItems.map((it) => String(it.item_id)));
  } else {
    state.selectedItemIds.clear();
  }
  renderItemsList();
});

$("#btn-items-batch-delete").addEventListener("click", async () => {
  const ids = Array.from(state.selectedItemIds);
  if (!ids.length) return;
  if (!confirm(`确定要批量删除选中的 ${ids.length} 个商品吗？此操作不可撤销。`)) return;
  const btn = $("#btn-items-batch-delete");
  btn.disabled = true;
  try {
    const res = await api("/api/items/batch-delete", {
      method: "POST",
      body: JSON.stringify({ item_ids: ids }),
    });
    state.itemsBatchMode = false;
    state.selectedItemIds.clear();
    toast(`已批量删除 ${res.deleted ?? ids.length} 个商品`);
    await loadItemsTab();
    await loadItemsForSandbox();
  } catch (e) {
    toast(e.message, "err");
    syncItemsBatchBar();
  }
});

$("#btn-try-autofill").addEventListener("click", async () => {
  const raw = $("#item-input-id").value.trim();
  if (!raw) {
    toast("请先粘贴闲鱼商品链接或商品 ID", "err");
    return;
  }
  const btn = $("#btn-try-autofill");
  const banner = $("#item-fetch-banner");
  btn.disabled = true;
  btn.textContent = "读取中...";
  banner.classList.add("hidden");
  try {
    const res = await api("/api/items/fetch", {
      method: "POST",
      body: JSON.stringify({ input: raw }),
    });
    if (res.ok && res.item) {
      $("#item-input-id").value = res.item.item_id;
      $("#item-input-title").value = res.item.title || "";
      $("#item-input-price").value = res.item.price ?? "";
      $("#item-input-desc").value = res.item.description || "";
      await loadItemsTab();
      await loadItemsForSandbox();
      toast(`已自动读取并保存：${res.item.title}`);
    } else {
      if (res.item_id) $("#item-input-id").value = res.item_id;
      banner.className = "banner";
      banner.textContent = res.message || "闲鱼当前限制自动读取，请直接手动填写下方信息并保存。";
      banner.classList.remove("hidden");
      $("#item-input-title").focus();
    }
  } catch (e) {
    banner.className = "banner";
    banner.textContent = `自动读取未成功（${e.message}），可直接手动填写下方信息并保存。`;
    banner.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "尝试自动读取";
  }
});

$("#btn-save-item").addEventListener("click", async () => {
  const input = $("#item-input-id").value.trim();
  const title = $("#item-input-title").value.trim();
  const price = $("#item-input-price").value.trim() || "0";
  const description = $("#item-input-desc").value.trim();
  if (!input) return toast("请粘贴商品链接或商品 ID", "err");
  if (!title) return toast("请填写商品标题", "err");
  try {
    await api("/api/items", {
      method: "POST",
      body: JSON.stringify({ input, title, price, description }),
    });
    toast("商品已保存到本地库，AI 回复将优先读取");
    resetItemForm();
    await loadItemsTab();
    await loadItemsForSandbox();
  } catch (e) {
    toast(e.message, "err");
  }
});

$("#btn-reset-item-form").addEventListener("click", resetItemForm);
$("#btn-refresh-items").addEventListener("click", loadItemsTab);

const INTENT_LABELS = {
  price: "议价专家",
  tech: "技术专家",
  default: "默认客服",
  no_reply: "无需回复",
};

function renderSandboxMessages() {
  const box = $("#sandbox-messages");
  if (!state.sandboxHistory.length) {
    box.innerHTML = '<div class="chat-empty">输入买家消息，查看匹配的专家和回复</div>';
    return;
  }
  box.innerHTML = "";
  for (const m of state.sandboxHistory) {
    const div = document.createElement("div");
    div.className = `msg ${m.role}`;
    div.textContent = m.content;
    if (m.meta) {
      const meta = document.createElement("div");
      meta.className = "msg-meta";
      const badge = document.createElement("span");
      badge.className = `intent-badge ${m.meta.intent}`;
      badge.textContent = `命中：${INTENT_LABELS[m.meta.intent] || m.meta.intent}`;
      meta.appendChild(badge);
      const sec = ((m.meta.elapsed_ms || 0) / 1000).toFixed(1);
      const info = document.createElement("span");
      info.textContent = `耗时 ${sec} 秒`;
      meta.appendChild(info);
      div.appendChild(meta);
    }
    box.appendChild(div);
  }
  box.scrollTop = box.scrollHeight;
}

async function sendSandboxMessage() {
  const input = $("#sandbox-input");
  const text = input.value.trim();
  if (!text) return;

  const btn = $("#btn-sandbox-send");
  btn.disabled = true;
  input.value = "";

  const historyPayload = state.sandboxHistory.map((m) => ({
    role: m.role,
    content: m.content,
  }));

  state.sandboxHistory.push({ role: "user", content: text });
  renderSandboxMessages();

  try {
    const useDraft = $("#chk-use-draft").checked;
    const bargainCount = parseInt($("#sandbox-bargain").value || "0", 10) || 0;
    const res = await api("/api/sandbox/chat", {
      method: "POST",
      body: JSON.stringify({
        user_msg: text,
        item_desc: $("#sandbox-item-desc").value.trim(),
        history: historyPayload,
        bargain_count: bargainCount,
        prompt_overrides: useDraft ? state.drafts : null,
      }),
    });
    $("#sandbox-bargain").value = res.bargain_count;
    state.sandboxHistory.push({
      role: "assistant",
      content: res.no_reply ? "（判定为无需回复，线上不会发送消息）" : res.reply,
      meta: res,
    });
    renderSandboxMessages();
  } catch (e) {
    toast(e.message, "err");
  } finally {
    btn.disabled = false;
    input.focus();
  }
}

$("#btn-sandbox-send").addEventListener("click", sendSandboxMessage);
$("#sandbox-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing) $("#btn-sandbox-send").click();
});
$("#btn-clear-sandbox").addEventListener("click", () => {
  state.sandboxHistory = [];
  $("#sandbox-bargain").value = "0";
  renderSandboxMessages();
});

/* ---------- History ---------- */
async function loadChats() {
  try {
    const { chats } = await api("/api/chats");
    $("#chat-count").textContent = chats.length;
    const list = $("#chat-list");
    list.innerHTML = "";
    if (!chats.length) {
      list.innerHTML = '<div class="chat-empty">暂无聊天记录</div>';
      return;
    }
    for (const c of chats) {
      const el = document.createElement("button");
      el.className = "chat-list-item";
      const top = document.createElement("span");
      top.className = "chat-list-top";
      top.append(
        textElement("span", "", c.item_title || `商品 ${c.item_id}`),
        textElement("span", "", `${c.msg_count} 条 · 议价 ${c.bargain_count} 次`)
      );
      el.append(top, textElement("span", "chat-list-preview", c.last_message || ""));
      el.addEventListener("click", () => {
        $$(".chat-list-item").forEach((x) => x.classList.remove("active"));
        el.classList.add("active");
        loadChatDetail(c);
        if (window.matchMedia("(max-width: 720px)").matches) {
          $(".chat-detail-panel").scrollIntoView({ block: "nearest" });
        }
      });
      list.appendChild(el);
    }
  } catch (e) {
    toast(e.message, "err");
  }
}

function formatShortTime(tsStr) {
  if (!tsStr) return "";
  const m = String(tsStr).match(/(\d\d:\d\d)/);
  return m ? m[1] : tsStr;
}

async function loadChatDetail(chat) {
  $("#chat-detail-title").textContent = chat.item_title || `商品 ${chat.item_id}`;
  $("#chat-detail-meta").textContent = `售价 ¥${chat.item_price ?? "-"} · 议价 ${chat.bargain_count} 次`;
  const box = $("#chat-detail-messages");
  box.innerHTML = '<div class="chat-empty">加载中...</div>';
  try {
    const { messages } = await api(`/api/chats/${encodeURIComponent(chat.chat_id)}`);
    box.innerHTML = "";
    if (!messages.length) {
      box.innerHTML = '<div class="chat-empty">暂无消息</div>';
      return;
    }
    for (const m of messages) {
      const div = document.createElement("div");
      div.className = `msg ${m.role === "assistant" ? "assistant" : "user"}`;
      div.textContent = m.content;
      const meta = document.createElement("div");
      meta.className = "msg-meta";
      const t = formatShortTime(m.timestamp);
      meta.textContent = `${m.role === "assistant" ? "AI 回复" : "买家"}${t ? " · " + t : ""}`;
      div.appendChild(meta);
      box.appendChild(div);
    }
    box.scrollTop = box.scrollHeight;
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-refresh-history").addEventListener("click", loadChats);

/* ---------- Guide Modal ---------- */
const guideModal = $("#guide-modal");
const closeGuide = () => guideModal.classList.add("hidden");
$("#btn-open-guide").addEventListener("click", () => guideModal.classList.remove("hidden"));
$("#btn-close-guide-modal").addEventListener("click", closeGuide);
$("#btn-guide-ok").addEventListener("click", closeGuide);
guideModal.addEventListener("click", (e) => {
  if (e.target === guideModal) closeGuide();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !guideModal.classList.contains("hidden")) closeGuide();
});

/* ---------- Auto Update ---------- */
let latestUpdateInfo = null;
let updatePollTimer = null;

async function checkForUpdate(openModal = false) {
  if (openModal) {
    $("#update-modal").classList.remove("hidden");
    $("#upd-notes").textContent = "正在检查已发布最新版本...";
    $("#btn-apply-update").disabled = true;
  }
  try {
    const info = await api("/api/update/check");
    latestUpdateInfo = info;
    $("#sidebar-version").textContent = `v${info.current_version}`;
    $("#update-badge").classList.toggle("hidden", !info.has_update);

    if (openModal) {
      $("#upd-current").textContent = `v${info.current_version}`;
      $("#upd-latest").textContent = `v${info.latest_version}`;
      $("#upd-notes").textContent = info.release_notes || "暂无更新说明";

      const btn = $("#btn-apply-update");
      if (!info.has_update) {
        btn.textContent = "已是最新版本";
        btn.disabled = true;
      } else if (!info.can_self_update) {
        btn.textContent = "Docker/源码模式请手动更新";
        btn.disabled = true;
      } else if (!info.download_url) {
        btn.textContent = "未找到当前系统安装包";
        btn.disabled = true;
      } else {
        btn.textContent = `一键更新到 v${info.latest_version} 并重启`;
        btn.disabled = false;
      }
    }
  } catch (e) {
    if (openModal) {
      $("#upd-notes").textContent = `检查更新失败：${e.message}`;
    }
  }
}

function pollUpdateProgress() {
  if (updatePollTimer) clearInterval(updatePollTimer);
  updatePollTimer = setInterval(async () => {
    try {
      const { state: st } = await api("/api/update/status");
      $("#upd-progress-bar").style.width = `${st.progress_pct || 0}%`;
      $("#upd-progress-text").textContent = st.message || st.stage;
      if (st.stage === "error") {
        clearInterval(updatePollTimer);
        updatePollTimer = null;
        toast(st.error || "更新失败", "err");
        $("#btn-apply-update").disabled = false;
      } else if (st.stage === "restarting") {
        clearInterval(updatePollTimer);
        updatePollTimer = null;
        waitForServerReconnect();
      }
    } catch (_) {
      // Server exited to apply update — wait for new binary to come back online
      clearInterval(updatePollTimer);
      updatePollTimer = null;
      waitForServerReconnect();
    }
  }, 800);
}

function waitForServerReconnect() {
  state.updating = true;
  $("#upd-progress-bar").style.width = "100%";
  $("#upd-progress-text").textContent = "正在重启新版本，完成后将自动刷新页面...";
  let tries = 0;
  const timer = setInterval(async () => {
    tries += 1;
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (res.ok) {
        clearInterval(timer);
        toast("更新完成，正在刷新页面...");
        setTimeout(() => location.reload(), 600);
      }
    } catch (_) {
      if (tries > 40) {
        clearInterval(timer);
        $("#upd-progress-text").textContent = "重启耗时较长，请手动刷新页面或重新打开程序。";
      }
    }
  }, 1500);
}

function showAppExitedPage() {
  state.appExited = true;
  if (state.ws) {
    try { state.ws.close(); } catch (_) {}
  }
  document.body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100vh;font-family:-apple-system,BlinkMacSystemFont,sans-serif;color:#333;background:#f7f7f4;flex-direction:column;gap:12px;text-align:center;padding:24px;"><h2 style="margin:0;">闲鱼助手已安全退出</h2><p style="margin:0;color:#666;">后台机器人已停止，你可以关闭此浏览器标签页；重新启动程序后可点击下方按钮恢复连接。</p><button id="btn-reconnect-app" style="margin-top:6px;padding:9px 20px;border-radius:10px;border:1px solid #d8d8d0;background:#fff;color:#1e1e1a;font-size:14px;font-weight:600;cursor:pointer;">重新连接</button><p id="reconnect-hint" style="margin:0;font-size:13px;color:#c45100;min-height:20px;"></p></div>';
  const btn = document.getElementById("btn-reconnect-app");
  const hint = document.getElementById("reconnect-hint");
  if (btn) {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "检测中...";
      if (hint) hint.textContent = "";
      try {
        const res = await fetch("/api/status", { cache: "no-store" });
        if (res.ok) {
          location.reload();
          return;
        }
      } catch (_) {}
      btn.disabled = false;
      btn.textContent = "重新连接";
      if (hint) hint.textContent = "尚未检测到软件运行，请先启动闲鱼助手后再点重新连接。";
    });
  }
}

document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState !== "visible" || state.appExited || state.updating) return;
  try {
    const res = await fetch("/api/status", { cache: "no-store" });
    if (!res.ok) showAppExitedPage();
  } catch (_) {
    showAppExitedPage();
  }
});

$("#btn-check-update").addEventListener("click", () => checkForUpdate(true));
$("#btn-quit-app").addEventListener("click", async () => {
  if (!confirm("确定要彻底退出闲鱼助手吗？\n退出后将停止自动回复，且控制面板也会关闭。")) return;
  try {
    await api("/api/app/shutdown", { method: "POST" });
    showAppExitedPage();
  } catch (e) {
    toast(e.message, "err");
  }
});
$("#btn-close-update-modal").addEventListener("click", () => {
  $("#update-modal").classList.add("hidden");
});
$("#btn-apply-update").addEventListener("click", async () => {
  const btn = $("#btn-apply-update");
  btn.disabled = true;
  $("#upd-progress-wrap").classList.remove("hidden");
  $("#upd-progress-bar").style.width = "5%";
  $("#upd-progress-text").textContent = "正在发起更新...";
  try {
    await api("/api/update/apply", {
      method: "POST",
      body: JSON.stringify({ use_mirror: true }),
    });
    pollUpdateProgress();
  } catch (e) {
    toast(e.message, "err");
    btn.disabled = false;
    $("#upd-progress-text").textContent = `更新失败：${e.message}`;
  }
});

/* ---------- Auth ---------- */
$("#auth-password-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing) $("#auth-submit-btn").click();
});
$("#auth-submit-btn").addEventListener("click", async () => {
  const pwd = $("#auth-password-input").value;
  try {
    await api("/api/auth/login", { method: "POST", body: JSON.stringify({ password: pwd }) });
    $("#auth-modal").classList.add("hidden");
    $("#auth-error").classList.add("hidden");
    initApp();
  } catch (e) {
    $("#auth-error").textContent = e.message;
    $("#auth-error").classList.remove("hidden");
  }
});

async function initApp() {
  const auth = await api("/api/auth/status");
  if (auth.required && !auth.authenticated) {
    $("#auth-modal").classList.remove("hidden");
    return;
  }
  await refreshDashboard();
  connectLogWS();
  checkForUpdate(false);
  if (!state.updateCheckTimer) {
    state.updateCheckTimer = setInterval(() => {
      if (!state.appExited && !state.updating) checkForUpdate(false);
    }, 30 * 60 * 1000);
  }
  if (!state.uptimeTimer) {
    state.uptimeTimer = setInterval(updateUptimeDisplay, 1000);
  }
}

initApp();
