const state = {
  logs: [],
  prompts: [],
  drafts: {},
  activePromptKey: "classify",
  sandboxHistory: [],
  cachedItems: [],
  ws: null,
  uptimeTimer: null,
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
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b === btn));
    $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    if (tab === "config") loadConfig();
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

  const pill = $("#sidebar-status");
  pill.classList.toggle("online", state.botRunning);
  pill.classList.toggle("offline", !state.botRunning);
  $("#sidebar-status-text").textContent = state.botRunning ? "运行中" : "已停止";

  $("#stat-running").textContent = state.botRunning ? "运行中" : "已停止";
  $("#stat-running").style.color = state.botRunning ? "var(--success)" : "var(--danger)";
  $("#stat-pid").textContent = bot.pid ? `PID: ${bot.pid}` : `退出码: ${bot.last_exit_code ?? "-"}`;
  $("#stat-heartbeat").textContent = `最近心跳: ${formatTime(bot.last_heartbeat_at)}`;

  if (bot.token_ok === true) {
    $("#stat-token").textContent = "已连接";
    $("#stat-token").style.color = "var(--success)";
  } else if (bot.token_ok === false) {
    $("#stat-token").textContent = "认证异常";
    $("#stat-token").style.color = "var(--danger)";
  } else {
    $("#stat-token").textContent = state.botRunning ? "连接中..." : "未启动";
    $("#stat-token").style.color = "var(--muted)";
  }

  if (data.model_name) {
    $("#stat-model").textContent = data.model_name;
    $("#sidebar-model").textContent = `模型: ${data.model_name}`;
  }
  if (data.app_version) {
    $("#sidebar-version").textContent = `v${data.app_version}`;
  }
  if (typeof data.env_ready === "boolean") {
    $("#stat-env").textContent = data.env_ready ? "配置已就绪" : "请先配置 Key/Cookie";
  }
  if (data.simulate_human_typing !== undefined) {
    $("#stat-typing").textContent = `拟人延迟: ${data.simulate_human_typing === "True" ? "开启" : "关闭"}`;
  }

  $("#btn-start").disabled = state.botRunning;
  $("#btn-stop").disabled = !state.botRunning;
  updateUptimeDisplay();
}

function updateUptimeDisplay() {
  if (state.botRunning && state.botStartedAt) {
    $("#stat-uptime").textContent = formatDuration(Date.now() / 1000 - state.botStartedAt);
  } else {
    $("#stat-uptime").textContent = "00:00:00";
  }
}

function renderLogs() {
  const hideHb = $("#chk-hide-heartbeat").checked;
  const keyword = $("#log-filter").value.trim().toLowerCase();
  const box = $("#log-container");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;

  box.innerHTML = "";
  const frag = document.createDocumentFragment();
  for (const entry of state.logs) {
    if (hideHb && entry.is_heartbeat) continue;
    if (keyword && !entry.text.toLowerCase().includes(keyword)) continue;
    const div = document.createElement("div");
    div.className = `log-line level-${entry.level || "INFO"}`;
    div.textContent = entry.text;
    frag.appendChild(div);
  }
  box.appendChild(frag);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function appendLog(entry) {
  state.logs.push(entry);
  if (state.logs.length > 2000) state.logs.shift();

  const hideHb = $("#chk-hide-heartbeat").checked;
  const keyword = $("#log-filter").value.trim().toLowerCase();
  if (hideHb && entry.is_heartbeat) return;
  if (keyword && !entry.text.toLowerCase().includes(keyword)) return;

  const box = $("#log-container");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const div = document.createElement("div");
  div.className = `log-line level-${entry.level || "INFO"}`;
  div.textContent = entry.text;
  box.appendChild(div);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function connectLogWS() {
  if (state.ws) {
    try { state.ws.close(); } catch (_) {}
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/logs`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "log") appendLog(msg.data);
      if (msg.type === "status") renderStatus({ bot: msg.data });
    } catch (_) {}
  };
  ws.onclose = () => {
    setTimeout(connectLogWS, 3000);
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

$("#chk-hide-heartbeat").addEventListener("change", renderLogs);
$("#log-filter").addEventListener("input", renderLogs);
$("#btn-clear-logs").addEventListener("click", async () => {
  await api("/api/logs/clear", { method: "POST" });
  state.logs = [];
  renderLogs();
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
    $("#cfg-log-level").value = config.LOG_LEVEL || "DEBUG";
    $("#cfg-ui-pwd").value = config.WEB_UI_PASSWORD || "";
  } catch (e) {
    toast(e.message, "err");
  }
}

function collectConfig(restart) {
  return {
    API_KEY: $("#cfg-api-key").value.trim(),
    MODEL_NAME: $("#cfg-model-name").value.trim(),
    MODEL_BASE_URL: $("#cfg-base-url").value.trim(),
    COOKIES_STR: $("#cfg-cookies").value.replace(/[\r\n]+/g, "").trim(),
    TOGGLE_KEYWORDS: $("#cfg-toggle").value.trim(),
    SIMULATE_HUMAN_TYPING: $("#cfg-typing").value,
    LOG_LEVEL: $("#cfg-log-level").value,
    WEB_UI_PASSWORD: $("#cfg-ui-pwd").value.trim(),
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
    toast(restart ? "配置已保存并重启机器人" : "配置已保存到 .env");
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-save-config").addEventListener("click", () => saveConfig(false));
$("#btn-save-restart").addEventListener("click", () => saveConfig(true));

$("#btn-test-llm").addEventListener("click", async () => {
  const banner = $("#llm-test-banner");
  banner.className = "banner";
  banner.textContent = "正在测试大模型接口连通性...";
  banner.classList.remove("hidden");
  try {
    const res = await api("/api/config/test-llm", {
      method: "POST",
      body: JSON.stringify({
        API_KEY: $("#cfg-api-key").value.trim(),
        MODEL_BASE_URL: $("#cfg-base-url").value.trim(),
        MODEL_NAME: $("#cfg-model-name").value.trim(),
      }),
    });
    if (res.ok) {
      banner.className = "banner ok";
      banner.textContent = `连接成功！模型 ${res.model} 回复「${res.reply}」，耗时 ${res.latency_ms}ms`;
    } else {
      banner.className = "banner err";
      banner.textContent = `连接失败：${res.error}`;
    }
  } catch (e) {
    banner.className = "banner err";
    banner.textContent = `测试异常：${e.message}`;
  }
});

$$(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#cfg-base-url").value = btn.dataset.url;
    $("#cfg-model-name").value = btn.dataset.model;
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
    renderPromptTabs();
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
  $("#prompt-title").textContent = `${p.title} (${p.filename})`;
  $("#prompt-desc").textContent = ` — ${p.desc}`;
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

async function fetchItemByInput() {
  const inputEl = $("#sandbox-fetch-input");
  const raw = inputEl.value.trim();
  if (!raw) {
    toast("请先粘贴闲鱼商品链接或商品 ID", "err");
    return;
  }
  const btn = $("#btn-fetch-item");
  btn.disabled = true;
  btn.textContent = "拉取中...";
  try {
    const { item } = await api("/api/items/fetch", {
      method: "POST",
      body: JSON.stringify({ input: raw }),
    });
    await loadItemsForSandbox();
    $("#sandbox-item-select").value = item.item_id;
    $("#sandbox-item-desc").value = `商品标题：${item.title}\n当前售价：${item.price}元\n商品详情：${item.description}`;
    inputEl.value = "";
    toast(`已拉取商品：${item.title}`);
  } catch (e) {
    toast(e.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "一键拉取";
  }
}

$("#btn-fetch-item").addEventListener("click", fetchItemByInput);
$("#sandbox-fetch-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") fetchItemByInput();
});

function renderSandboxMessages() {
  const box = $("#sandbox-messages");
  if (!state.sandboxHistory.length) {
    box.innerHTML = '<div class="chat-empty">在下方输入买家消息（例如「最低多少钱」「成色怎么样」），查看专家路由与回复效果</div>';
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
      badge.textContent = `专家: ${m.meta.intent}`;
      meta.appendChild(badge);
      const info = document.createElement("span");
      info.textContent = `耗时 ${m.meta.elapsed_ms}ms · ${m.meta.model}`;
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
  if (e.key === "Enter") sendSandboxMessage();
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
      const el = document.createElement("div");
      el.className = "chat-list-item";
      el.innerHTML = `
        <div class="chat-list-top">
          <span>会话 ${c.chat_id}</span>
          <span>${c.msg_count} 条 · 议价 ${c.bargain_count} 次</span>
        </div>
        <div class="chat-list-preview">${(c.last_message || "").replace(/</g, "&lt;")}</div>
      `;
      el.addEventListener("click", () => {
        $$(".chat-list-item").forEach((x) => x.classList.remove("active"));
        el.classList.add("active");
        loadChatDetail(c);
      });
      list.appendChild(el);
    }
  } catch (e) {
    toast(e.message, "err");
  }
}

async function loadChatDetail(chat) {
  $("#chat-detail-title").textContent = `会话 ${chat.chat_id}（商品 ${chat.item_id}）`;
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
      meta.textContent = `${m.role === "assistant" ? "AI/卖家" : "买家"} · ${m.timestamp || ""}`;
      div.appendChild(meta);
      box.appendChild(div);
    }
    box.scrollTop = box.scrollHeight;
  } catch (e) {
    toast(e.message, "err");
  }
}

$("#btn-refresh-history").addEventListener("click", loadChats);

/* ---------- Auto Update ---------- */
let latestUpdateInfo = null;
let updatePollTimer = null;

async function checkForUpdate(openModal = false) {
  if (openModal) {
    $("#update-modal").classList.remove("hidden");
    $("#upd-notes").textContent = "正在连接 GitHub 检查最新版本...";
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
      $("#upd-release-link").href = info.html_url || "#";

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

$("#btn-check-update").addEventListener("click", () => checkForUpdate(true));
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
      body: JSON.stringify({ use_mirror: $("#chk-use-mirror").checked }),
    });
    pollUpdateProgress();
  } catch (e) {
    toast(e.message, "err");
    btn.disabled = false;
    $("#upd-progress-text").textContent = `更新失败：${e.message}`;
  }
});

/* ---------- Auth ---------- */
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
  if (!state.uptimeTimer) {
    state.uptimeTimer = setInterval(updateUptimeDisplay, 1000);
  }
}

initApp();
