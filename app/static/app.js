// session expired / not logged in -> go to the login page
const _json = (r) => {
  if (r.status === 401) { location.href = "/login"; return new Promise(() => {}); }
  return r.json();
};
const API = {
  get: (p) => fetch(p).then(_json),
  post: (p, body) => fetch(p, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  }).then(_json),
  put: (p, body) => fetch(p, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  }).then(_json),
  postForm: (p, formData) => fetch(p, {
    method: "POST",
    body: formData,
  }).then(_json),
  del: (p) => fetch(p, { method: "DELETE" }).then(_json),
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[<>"']/g, (c) =>
  ({ "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let ST = null;            // last /api/status
let logLen = 0;
let aiTouched = false;
let channelSig = "";
let isPaused = false;     // global pause state
let notificationSettingsLoaded = false;

function flash(el, text, ms = 6000) {
  el.textContent = text;
  if (ms) setTimeout(() => { if (el.textContent === text) el.textContent = ""; }, ms);
}

function fmtWhen(ts) {
  if (!ts) return "";
  const ms = ts * 1000 - Date.now();
  if (ms <= 0) return "due now";
  const m = Math.round(ms / 60000);
  if (m < 60) return `in ~${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return `in ~${h}h ${m % 60}m`;
  return `in ~${Math.round(h / 24)} days`;
}
function fmtNextRun(iso, ts) {
  if (!iso) return "";
  const d = new Date(iso + "Z");
  const now = new Date();
  const diff = d - now;
  const isTomorrow = d.getDate() !== now.getDate() && diff < 86400000;
  const dateStr = d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  const timeStr = d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" });
  if (diff <= 0) return `⚡ Due now`;
  if (diff < 3600000) {
    const m = Math.round(diff / 60000);
    return `⏱ ${timeStr} (${m} min)`;
  }
  if (diff < 86400000) {
    const h = Math.floor(diff / 3600000);
    const mm = Math.round((diff % 3600000) / 60000);
    return `⏱ ${timeStr} (~${h}h ${mm}m)`;
  }
  return `📅 ${isTomorrow ? "Tomorrow" : dateStr} at ${timeStr}`;
}
function fmtDur(s) {
  if (!s) return "—";
  return `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
}
function options(map, selected) {
  return Object.entries(map).map(([v, label]) =>
    `<option value="${esc(v)}" ${v === selected ? "selected" : ""}>${esc(label)}</option>`).join("");
}
function providerLabel(p) { return ST?.providers?.[p]?.label || p; }

/* ============ SCROLLABLE CONTAINER HEIGHT ADJUSTMENT ============ */
function initScrollHandle(handleId, contentId) {
  const handle = $(handleId);
  const content = $(contentId);
  if (!handle || !content) return;
  let startY, startH;
  handle.addEventListener("mousedown", (e) => {
    startY = e.clientY;
    startH = content.clientHeight;
    const onMove = (ev) => {
      const diff = ev.clientY - startY;
      content.style.height = Math.max(150, startH + diff) + "px";
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
    e.preventDefault();
  });
}
initScrollHandle("queueScrollHandle", "queueScrollContent");
initScrollHandle("videoScrollHandle", "videoScrollContent");
initScrollHandle("logScrollHandle", "logScrollContent");

/* ============ SETTINGS PANEL ============ */
$("openSettings").onclick = () => {
  $("settingsPanel").classList.remove("hidden");
};
$("closeSettings").onclick = () => {
  $("settingsPanel").classList.add("hidden");
};
$("settingsPanel").querySelector(".settings-overlay").onclick = () => {
  $("settingsPanel").classList.add("hidden");
};

/* ============ GLOBAL RUN / PAUSE ============ */
$("globalRunBtn").onclick = async () => {
  if (isPaused) {
    // Resume
    const res = await API.post("/api/resume");
    if (res.ok) {
      isPaused = false;
      $("globalRunBtn").classList.add("hidden");
      $("globalPauseBtn").classList.remove("hidden");
      $("pauseReason").classList.add("hidden");
      $("statusPill").textContent = "running";
      $("statusPill").className = "pill pill-running";
    } else {
      flash($("runInfo"), `✗ ${res.error || "Resume failed"}`, 5000);
    }
  } else {
    // Run — generate now for first enabled channel
    const channels = ST?.channels?.filter(c => c.enabled) || [];
    if (channels.length === 0) {
      flash($("runInfo"), "No enabled channels — add one first.", 5000);
      return;
    }
    const res = await API.post("/api/generate", { channel_id: channels[0].id });
    if (res.ok) {
      $("globalRunBtn").classList.add("hidden");
      $("globalPauseBtn").classList.remove("hidden");
      flash($("runInfo"), res.queued ? "Queued" : "Started");
    } else {
      flash($("runInfo"), `✗ ${res.error}`, 5000);
    }
  }
};
$("globalPauseBtn").onclick = async () => {
  const res = await API.post("/api/pause");
  if (res.ok) {
    isPaused = true;
    $("globalRunBtn").classList.remove("hidden");
    $("globalPauseBtn").classList.add("hidden");
    $("statusPill").textContent = "paused";
    $("statusPill").className = "pill pill-paused";
    const reason = res.reason || "Paused by user";
    $("pauseReason").textContent = `⚠ ${reason}`;
    $("pauseReason").classList.remove("hidden");
  }
};

/* ---------------- wizard ---------------- */
function wGoto(step) {
  document.querySelectorAll(".wstep").forEach((el) => el.classList.toggle("hidden", el.dataset.step !== String(step)));
  document.querySelectorAll("#wizardSteps li").forEach((li, i) => li.classList.toggle("on", i < step));
  if (step === 3) wRenderChecklist();
}
function openWizard() { $("wizard").classList.remove("hidden"); wGoto(1); wRefresh(); }
async function closeWizard() {
  await API.post("/api/setup_done");
  $("wizard").classList.add("hidden");
  refreshAll();
}
async function wRefresh() {
  const s = await API.get("/api/status");
  renderKeyList($("wKeyList"), s.keys.filter((k) => s.script_providers.includes(k.provider)));
  const conn = s.channels.filter((c) => c.connected).map((c) => c.name);
  if (conn.length) $("wYtMsg").textContent = `✓ Connected: ${conn.join(", ")}`;
  if (s.youtube_secret) $("wSecretMsg").textContent = "✓ client_secret.json is uploaded";
}
async function wRenderChecklist() {
  const s = await API.get("/api/setup");
  const items = [
    ["AI key for script writing", s.gemini, "required to make videos"],
    ["YouTube channel connected", s.youtube, "optional — otherwise videos stay on your Mac"],
  ];
  $("wChecklist").innerHTML = items.map(([label, ok, note]) =>
    `<li class="${ok ? "ok" : "bad"}">${ok ? "✓" : "○"} ${label} <span class="muted small">— ${note}</span></li>`).join("");
}
$("openWizard").onclick = openWizard;
$("wClose").onclick = closeWizard;
$("wFinish").onclick = closeWizard;
document.querySelectorAll("[data-goto]").forEach((b) => { b.onclick = () => wGoto(parseInt(b.dataset.goto, 10)); });

$("wTestKey").onclick = async () => {
  const key = $("wKey").value.trim();
  if (!key) return;
  $("wKeyMsg").textContent = "Testing key… (can take up to a minute)";
  const res = await API.post("/api/keys", { key, provider: $("wKeyProvider").value, label: "", test: true });
  $("wKeyMsg").textContent = res.ok ? "✓ Key works and was saved." : `✗ ${res.error || "Test failed"}`;
  if (res.ok) { $("wKey").value = ""; wRefresh(); }
};
$("wKey").addEventListener("keydown", (e) => { if (e.key === "Enter") $("wTestKey").click(); });

async function uploadSecret(fileInput, msgEl) {
  const f = fileInput.files[0];
  if (!f) { msgEl.textContent = "Pick the downloaded JSON file first."; return false; }
  const res = await API.post("/api/youtube/secret", { content: await f.text() });
  msgEl.textContent = res.ok ? "✓ client_secret.json saved" : `✗ ${res.error}`;
  return res.ok;
}
$("wUploadSecret").onclick = () => uploadSecret($("wSecret"), $("wSecretMsg"));
$("wConnectYt").onclick = async () => {
  const name = $("wChannelName").value.trim() || "My channel";
  const pop = window.open("", "_blank", "width=520,height=680");
  if (!pop) { $("wYtMsg").textContent = "Popup blocked — allow popups and try again."; return; }
  const res = await API.post("/api/channels", { name, youtube: true });
  if (!res.ok) { pop.close(); $("wYtMsg").textContent = `✗ ${res.error}`; return; }
  $("wChannelName").value = "";
  pop.location.href = res.auth_url;
  pop.focus();
  oauthDialog(res.id, res, $("wYtMsg"), pop);
};

// YouTube sign-in in a popup window
let _popupCounter = 0;
function openPopup(url) {
  _popupCounter++;
  const w = 520, h = 680;
  const left = Math.max(0, Math.round((screen.width - w) / 2));
  const top = Math.max(0, Math.round((screen.height - h) / 2));
  const name = "ytSignIn" + _popupCounter;
  const pop = window.open(url, name, `popup=yes,width=${w},height=${h},left=${left},top=${top},menubar=no,toolbar=no,location=no`);
  if (pop) pop.focus();
  return pop;
}

function closeOAuthDialog() { document.getElementById("oauthModal")?.remove(); }

function oauthDialog(cid, res, msgEl, pop) {
  closeOAuthDialog();
  const auto = res.mode === "auto";
  const m = document.createElement("div");
  m.id = "oauthModal";
  m.className = "modal-backdrop";
  m.innerHTML = `
    <div class="modal" role="dialog" aria-modal="true" aria-label="Sign in to YouTube">
      <div class="modal-head"><h3>Sign in to YouTube</h3><button class="btn btn-small modal-x" title="Close">✕</button></div>
      ${auto ? `
        <p>A Google window opened. Choose the account that owns the channel and press <strong>Allow</strong>.</p>
        <p class="hint">After you allow, the window will close automatically and this page will update.</p>
        <div class="spinner-row"><span class="spinner"></span> <span class="oauth-wait-text">Waiting for Google…</span></div>` : `
        <ol class="oauth-steps">
          <li>In the Google window, choose the account that owns the channel and press <strong>Allow</strong>.</li>
          <li>The window then shows <em>"localhost refused to connect"</em> — that's expected.
              Copy the <strong>whole address</strong> from its address bar.</li>
          <li>Paste it here:</li>
        </ol>
        <div class="row"><input class="oauth-url" type="text" placeholder="http://localhost:8799/?state=...&code=...">
          <button class="btn btn-primary oauth-go">Finish</button></div>
        <p class="hint small">Want it automatic? Upload a Google <em>Web application</em> OAuth client
          (redirect URI <span class="mono">${esc(res.callback || "")}</span>) in Setup guide → YouTube.</p>`}
      <p class="oauth-err hint"></p>
      <p class="hint small">No window? <a class="reopen" href="${esc(res.auth_url)}">Open Google sign-in again</a></p>
    </div>`;
  document.body.appendChild(m);
  const err = m.querySelector(".oauth-err");
  const waitText = m.querySelector(".oauth-wait-text");
  m.querySelector(".modal-x").onclick = closeOAuthDialog;
  m.querySelector(".reopen").onclick = (e) => {
    e.preventDefault();
    if (pop && !pop.closed) { pop.focus(); }
    else openPopup(res.auth_url);
  };
  const done = (name) => {
    closeOAuthDialog();
    msgEl.textContent = `✓ ${name || "Channel"} connected to YouTube`;
    channelSig = ""; refreshAll();
  };
  if (auto) {
    let pollCount = 0;
    const pollInterval = 1000;
    const maxPolls = 120;
    const pollTimer = setInterval(async () => {
      pollCount++;
      if (pollCount > maxPolls) {
        clearInterval(pollTimer);
        err.textContent = "Timed out waiting for sign-in. Try again.";
        return;
      }
      if (waitText) {
        const secs = pollCount * (pollInterval / 1000);
        waitText.textContent = `Waiting for Google… (${secs}s)`;
      }
      try {
        const s = await API.get("/api/channels");
        const ch = s.channels.find((c) => c.id === cid);
        if (ch && ch.connected) {
          clearInterval(pollTimer);
          done(ch.name);
        }
      } catch (e) { /* ignore */ }
    }, pollInterval);

    const onMsg = (ev) => {
      if (ev.data && ev.data.type === "yt-signin") {
        window.removeEventListener("message", onMsg);
        clearInterval(pollTimer);
        if (ev.data.ok) done(ev.data.channel);
        else err.textContent = `✗ ${ev.data.error}`;
      }
    };
    window.addEventListener("message", onMsg);

    const onStorage = (ev) => {
      if (ev.key === "yt_oauth_callback") {
        try {
          const data = JSON.parse(ev.newValue);
          if (data && data.type === "yt-signin") {
            window.removeEventListener("storage", onStorage);
            clearInterval(pollTimer);
            if (data.ok) done(data.channel);
            else err.textContent = `✗ ${data.error}`;
          }
        } catch(e) {}
      }
    };
    window.addEventListener("storage", onStorage);

    if (pop) {
      const checkClosed = setInterval(() => {
        if (pop && pop.closed) {
          clearInterval(checkClosed);
          if (waitText) waitText.textContent = "Window closed — checking connection…";
        }
      }, 500);
      setTimeout(() => clearInterval(checkClosed), 30000);
    }
    return;
  }
  const input = m.querySelector(".oauth-url");
  const go = m.querySelector(".oauth-go");
  setTimeout(() => input.focus(), 50);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
  go.onclick = async () => {
    const url = input.value.trim();
    if (!url) { err.textContent = "Paste the address first."; return; }
    go.disabled = true; err.textContent = "Connecting…";
    const r = await API.post(`/api/channels/${cid}/oauth`, { url });
    go.disabled = false;
    if (r.ok) done(r.channel); else err.textContent = `✗ ${r.error}`;
  };
}

function startSignIn(cid, res, msgEl) {
  if (!res.ok) { msgEl.textContent = `✗ ${res.error}`; return; }
  const pop = window.open("", "_blank", "width=520,height=680");
  if (!pop) {
    msgEl.textContent = "Popup blocked — allow popups and try again.";
    return;
  }
  pop.location.href = res.auth_url;
  pop.focus();
  oauthDialog(cid, res, msgEl, pop);
}

/* ---------------- keys ---------------- */
function renderKeyList(ul, keys) {
  ul.innerHTML = keys.length ? "" : "<li class='empty'>No keys yet.</li>";
  keys.forEach((k) => {
    const li = document.createElement("li");
    const purpose = ST?.key_purposes?.[k.purpose || "general"] || "General / compatible roles";
    li.innerHTML = `<span><span class="tag">${esc(providerLabel(k.provider))}</span> <span class="tag">${esc(purpose)}</span> <strong>${esc(k.label)}</strong> <span class="mono">${esc(k.masked)}</span></span>`;
    const del = document.createElement("button");
    del.className = "key-del"; del.textContent = "✕"; del.title = "Remove key";
    del.onclick = async () => {
      if (!confirm(`Remove key "${k.label}"?`)) return;
      await API.del(`/api/keys/${k.id}`); refreshAll(); wRefresh();
    };
    li.appendChild(del);
    ul.appendChild(li);
  });
}
function renderNewKeyPurposes() {
  const provider = $("newKeyProvider")?.value;
  const purposeSelect = $("newKeyPurpose");
  if (!purposeSelect) return;
  const supported = ST?.provider_purposes?.[provider] || ["general"];
  const selected = purposeSelect.value;
  purposeSelect.innerHTML = supported.map((purpose) =>
    `<option value="${esc(purpose)}">${esc(ST?.key_purposes?.[purpose] || purpose)}</option>`).join("");
  if (supported.includes(selected)) purposeSelect.value = selected;
}
$("addKey").onclick = async () => {
  const key = $("newKey").value.trim();
  if (!key) return;
  $("addKey").disabled = true;
  $("keyMsg").textContent = "Testing key…";
  try {
    const res = await API.post("/api/keys", {
      key, label: $("newKeyLabel").value.trim(), provider: $("newKeyProvider").value,
      purpose: $("newKeyPurpose").value || "general", test: true,
    });
    flash($("keyMsg"), res.ok ? "✓ Key works and was added." : `✗ ${res.error || "Failed"}`, 10000);
    if (res.ok) { $("newKey").value = ""; $("newKeyLabel").value = ""; }
    refreshAll();
  } finally { $("addKey").disabled = false; }
};
$("newKey").addEventListener("keydown", (e) => { if (e.key === "Enter") $("addKey").click(); });
$("newKeyProvider").onchange = () => {
  const p = ST?.providers?.[$("newKeyProvider").value];
  if (p) $("keyMsg").innerHTML = `Get a key: <a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.url)}</a>`;
  renderNewKeyPurposes();
};

/* ---------------- AI settings ---------------- */
["scriptProvider", "scriptFallback", "imageProvider", "mGemini", "mOpenai", "mAnthropic", "mNvidia", "mFreemodel",
  "iPollinations", "iGemini", "iOpenai", "iNvidia", "renderBackend", "remoteUrl", "remoteToken", "musicMode", "musicVolume"].forEach((id) => {
  $(id)?.addEventListener("input", () => { aiTouched = true; });
  $(id)?.addEventListener("change", () => { aiTouched = true; });
});
["mOpenrouter"].forEach((id) => {
  $(id)?.addEventListener("input", () => { aiTouched = true; });
  $(id)?.addEventListener("change", () => { aiTouched = true; });
});
function renderAi(s) {
  const lf = s.local_ffmpeg;
  const avail = s.render_available.length ? s.render_available.join(" → ") : "none!";
  $("renderInfo").innerHTML = (lf.captions
    ? "✓ This computer's ffmpeg can render captions."
    : "⚠ This computer's ffmpeg can't render captions yet (install <span class='mono'>ffmpeg-full</span>).") +
    ` Will use: <strong>${esc(avail)}</strong>` +
    (s.render_available.length ? "" : " — add a Rendi key or a server below.");
  renderMusic(s.music_tracks);
  if (aiTouched) return;
  $("musicMode").innerHTML = options(s.music_modes, s.settings.music_mode);
  $("musicVolume").value = Math.round((s.settings.music_volume ?? 0.18) * 100);
  $("renderBackend").innerHTML = options(s.render_backends, s.settings.render_backend);
  $("remoteUrl").value = s.settings.remote_render_url || "";
  $("remoteToken").placeholder = s.settings.remote_render_token_set
    ? "token saved — leave empty to keep it" : "token from the server's .env";
  const scriptNames = Object.fromEntries(s.script_providers.map((p) => {
    const n = s.keys.filter((k) => k.provider === p
      && ["general", "script"].includes(k.purpose || "general")).length;
    return [p, `${providerLabel(p)} — ${n ? n + " key(s)" : (s.keyless.includes(p) ? "free, no key needed" : "no key yet")}`];
  }));
  $("scriptProvider").innerHTML = options(scriptNames, s.settings.script_provider);
  $("scriptFallback").checked = s.settings.script_fallback;
  $("imageProvider").innerHTML = options(s.image_providers, s.settings.image_provider);
  const sm = s.settings.script_models, im = s.settings.image_models;
  $("mGemini").value = sm.gemini || ""; $("mOpenai").value = sm.openai || ""; $("mAnthropic").value = sm.anthropic || "";
  $("mOpenrouter").value = sm.openrouter || ""; $("mNvidia").value = sm.nvidia || "";
  $("mFreemodel").value = sm.freemodel || "gpt-6-luna";
  $("iPollinations").value = im.pollinations || ""; $("iGemini").value = im.gemini || ""; $("iOpenai").value = im.openai || "";
  $("iNvidia").value = im.nvidia || "";
}
$("saveAi").onclick = async () => {
  const res = await API.post("/api/settings", {
    script_provider: $("scriptProvider").value,
    script_fallback: $("scriptFallback").checked,
    script_models: { gemini: $("mGemini").value, openai: $("mOpenai").value, anthropic: $("mAnthropic").value, openrouter: $("mOpenrouter").value, nvidia: $("mNvidia").value, freemodel: $("mFreemodel").value },
    image_provider: $("imageProvider").value,
    image_models: { pollinations: $("iPollinations").value, gemini: $("iGemini").value, openai: $("iOpenai").value, nvidia: $("iNvidia").value },
    render_backend: $("renderBackend").value,
    remote_render_url: $("remoteUrl").value,
    remote_render_token: $("remoteToken").value,
    music_mode: $("musicMode").value,
    music_volume: (parseInt($("musicVolume").value, 10) || 0) / 100,
  });
  $("remoteToken").value = "";
  flash($("aiMsg"), res.ok ? "✓ Saved" : `✗ ${res.error}`);
  aiTouched = false;
  refreshStatus();
};

function renderNotificationSettings(settings) {
  if (!settings || notificationSettingsLoaded) return;
  const email = settings.email || {};
  const telegram = settings.telegram || {};
  const whatsapp = settings.whatsapp || {};
  $("notifyEmailEnabled").checked = !!email.enabled;
  $("notifySmtpHost").value = email.smtp_host || "";
  $("notifySmtpPort").value = email.smtp_port || 587;
  $("notifyEmailUser").value = email.username || "";
  $("notifyEmailSender").value = email.sender || "";
  $("notifyEmailRecipient").value = email.recipient || "";
  $("notifyEmailSsl").checked = !!email.use_ssl;
  $("notifyEmailPassword").placeholder = email.password_saved
    ? "Password saved — leave blank to keep it" : "SMTP password / app password";
  $("notifyTelegramEnabled").checked = !!telegram.enabled;
  $("notifyTelegramChat").value = telegram.chat_id || "";
  $("notifyTelegramToken").placeholder = telegram.bot_token_saved
    ? "Token saved — leave blank to keep it" : "Bot token";
  $("notifyWhatsappEnabled").checked = !!whatsapp.enabled;
  $("notifyTwilioSid").placeholder = whatsapp.credentials_saved
    ? "Credentials saved — leave blank to keep the SID" : "Twilio Account SID";
  $("notifyWhatsappFrom").value = whatsapp.from_number || "";
  $("notifyWhatsappTo").value = whatsapp.to_number || "";
  $("notifyTwilioToken").placeholder = whatsapp.credentials_saved
    ? "Credentials saved — leave blank to keep the token" : "Twilio auth token";
  notificationSettingsLoaded = true;
}

async function saveNotificationSettings(sendTest) {
  const saveButton = $("saveNotifications");
  const testButton = $("testNotifications");
  saveButton.disabled = true;
  testButton.disabled = true;
  $("notificationSettingsMsg").textContent = "Saving notification settings...";
  const settings = {
    email: {
      enabled: $("notifyEmailEnabled").checked,
      smtp_host: $("notifySmtpHost").value.trim(),
      smtp_port: parseInt($("notifySmtpPort").value, 10) || 587,
      username: $("notifyEmailUser").value.trim(),
      password: $("notifyEmailPassword").value,
      sender: $("notifyEmailSender").value.trim(),
      recipient: $("notifyEmailRecipient").value.trim(),
      use_ssl: $("notifyEmailSsl").checked,
    },
    telegram: {
      enabled: $("notifyTelegramEnabled").checked,
      bot_token: $("notifyTelegramToken").value.trim(),
      chat_id: $("notifyTelegramChat").value.trim(),
    },
    whatsapp: {
      enabled: $("notifyWhatsappEnabled").checked,
      account_sid: $("notifyTwilioSid").value.trim(),
      auth_token: $("notifyTwilioToken").value.trim(),
      from_number: $("notifyWhatsappFrom").value.trim(),
      to_number: $("notifyWhatsappTo").value.trim(),
    },
  };
  try {
    const saved = await API.post("/api/notifications", settings);
    if (!saved.ok) {
      $("notificationSettingsMsg").textContent = `✗ ${saved.error || "Could not save notification settings"}`;
      return;
    }
    $("notifyEmailPassword").value = "";
    $("notifyTelegramToken").value = "";
    $("notifyTwilioToken").value = "";
    notificationSettingsLoaded = false;
    await refreshStatus();
    if (!sendTest) {
      $("notificationSettingsMsg").textContent = "✓ Notification settings saved.";
      return;
    }
    $("notificationSettingsMsg").textContent = "Settings saved. Sending test notification...";
    const tested = await API.post("/api/notifications/test", {});
    $("notificationSettingsMsg").textContent = tested.ok
      ? `✓ Test notification sent via ${(tested.sent || []).join(", ")}.`
      : `✗ ${tested.error || "Test notification failed"}`;
  } catch (e) {
    $("notificationSettingsMsg").textContent = "Could not save or test notifications; check the Studio connection.";
  } finally {
    saveButton.disabled = false;
    testButton.disabled = false;
  }
}

$("saveNotifications").addEventListener("click", () => saveNotificationSettings(false));
$("testNotifications").addEventListener("click", () => saveNotificationSettings(true));

$("testRemote").onclick = async () => {
  $("aiMsg").textContent = "Testing server… (save settings first if you changed the URL)";
  const res = await API.post("/api/render/test");
  flash($("aiMsg"), res.ok ? "✓ Server reachable and its ffmpeg can render captions" : `✗ ${res.error}`, 10000);
};

/* ---------------- channels ---------------- */
function channelStatusText(ch) {
  const parts = [];
  if (ch.youtube) parts.push(ch.connected ? "✓ YouTube connected" : "⚠ not signed in");
  else parts.push("saves locally only");
  if (ch.running) parts.push("● generating now");
  else if (ch.queued) parts.push("queued — generating next");
  else if (ch.enabled) {
    const uploaded = ch.today_count || 0;
    const pending = ch.pending_count || 0;
    const daily = ch.daily_quota || 1;
    const quota = `${uploaded}/${daily}`;
    const pendingBadge = pending > 0 ? ` · 📦 ${pending} ready` : "";
    const nextInfo = fmtNextRun(ch.next_run_iso, ch.next_run);
    parts.push(`${nextInfo || "generating..."} · today: ${quota}${pendingBadge}`);
  }
  else parts.push("paused — change niche and enable to start");
  return parts.join(" · ");
}

function renderChannels(s) {
  const shortsChannels = (s.channels || []).filter(ch => (ch.type || "shorts") === "shorts");
  const sig = JSON.stringify(shortsChannels.map((c) => [c.id, c.connected, c.youtube, c.client_secret_file, c.voice, c.voice_style]));
  const box = $("channelCards");
  if (sig === channelSig) {
    shortsChannels.forEach((ch) => {
      const el = box.querySelector(`[data-cid="${ch.id}"] .ch-status`);
      if (el) el.textContent = channelStatusText(ch);
    });
    return;
  }
  channelSig = sig;
  box.innerHTML = shortsChannels.length ? "" : "<p class='hint'>No shorts channels yet — add one below.</p>";
  const dailyOpts = s.daily_video_options || {};
  const scriptOpts = { "": "Use global setting", ...Object.fromEntries(s.script_providers.map((p) => [p, providerLabel(p)])) };
  const imageOpts = { "": "Use global setting", ...s.image_providers };
  const voiceOpts = { "": "Use current default", ...(s.voice_options || {}) };
  shortsChannels.forEach((ch) => {
    const card = document.createElement("div");
    card.className = "ch-card";
    card.dataset.cid = ch.id;
    const nicheOptsSelected = options(s.niches, ch.niche || "mixed");
    const channelVoiceOpts = { ...voiceOpts };
    if (ch.voice && !channelVoiceOpts[ch.voice]) channelVoiceOpts[ch.voice] = `Saved voice — ${ch.voice}`;
    card.innerHTML = `
      <div class="ch-head">
        <input class="ch-name" type="text" value="${esc(ch.name)}" aria-label="Channel name">
        <label class="switch"><input type="checkbox" class="ch-enabled" ${ch.enabled ? "checked" : ""}> Auto-schedule</label>
      </div>
      <p class="ch-status hint">${esc(channelStatusText(ch))}</p>
      <div class="ch-grid">
        <div class="field"><label>Niche</label>
          <select class="ch-niche">${nicheOptsSelected}</select>
          <p class="hint small">One niche per channel. Duplicate this channel to use a different niche.</p>
        </div>
        <div class="field"><label>Language</label><select class="ch-language">${options(s.languages, ch.language)}</select></div>
        <div class="field"><label>Videos per day</label><select class="ch-daily">${options(dailyOpts, String(ch.daily_video_count || 1))}</select></div>
        <div class="field"><label>Video length</label><select class="ch-length">${options(s.length_options, ch.length || "long")}</select></div>
        <div class="field"><label>Narration voice</label>
          <select class="ch-voice">${options(channelVoiceOpts, ch.voice || "")}</select>
          <p class="hint small">Choose a voice matching this channel's language.</p>
        </div>
        <div class="field"><label>Voice audio style</label>
          <select class="ch-voice-style">${options(s.voice_styles || {}, ch.voice_style || "original")}</select>
          <p class="hint small">Optional sound treatment for generated narration; this is not voice cloning.</p>
        </div>
        <div class="field ${ch.youtube ? "" : "hidden"}"><label>YouTube visibility</label>
          <select class="ch-privacy">${options({ public: "Public", unlisted: "Unlisted", private: "Private" }, ch.privacy)}</select></div>
      </div>
      <div class="field ch-custom ${(ch.niche || "mixed") === "custom" ? "" : "hidden"}">
        <label>Describe your custom niche</label>
        <input class="ch-custom-niche" type="text" value="${esc(ch.custom_niche)}" placeholder="e.g. space facts and astronomy mysteries for teens">
      </div>
      <details class="adv"><summary>Advanced</summary>
        <div class="ch-grid">
          <div class="field"><label>Script provider</label><select class="ch-script">${options(scriptOpts, ch.script_provider || "")}</select></div>
          <div class="field"><label>Image provider</label><select class="ch-image">${options(imageOpts, ch.image_provider || "")}</select></div>
        </div>
        <label class="check ${ch.youtube ? "" : "hidden"}"><input type="checkbox" class="ch-kids" ${ch.made_for_kids ? "checked" : ""}>
          Made for kids (required by YouTube if your audience is children)</label>
        <div class="field ${ch.youtube ? "" : "hidden"}" style="margin-top:8px">
          <label>OAuth client_secret.json (for this channel)</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-secret-input" accept=".json" style="flex:1">
            <button class="btn ch-secret-upload">Upload</button>
            <button class="btn btn-danger ch-secret-del ${ch.client_secret_file ? "" : "hidden"}">Remove</button>
            <span class="ch-secret-status hint small">${ch.client_secret_file ? "✓ JSON uploaded" : "Using global JSON"}</span>
          </div>
          <p class="hint small">Upload a separate Google OAuth client_secret.json for this channel.</p>
        </div>
      </details>
      <details class="adv">
        <summary>Video editing</summary>
        <div class="field">
          <label>Watermark text</label>
          <input type="text" class="ch-watermark" value="${esc(ch.watermark_text || "")}" placeholder="e.g. My Channel Name">
          <p class="hint small">Text shown at bottom-right of every video. Leave empty for no watermark.</p>
        </div>
        <div class="field">
          <label>Custom thumbnail</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-thumb-input" accept="image/*" style="flex:1">
            <button class="btn ch-thumb-upload">Upload</button>
            <button class="btn btn-danger ch-thumb-del ${ch.thumbnail_file ? "" : "hidden"}">Remove</button>
            <span class="ch-thumb-status hint small">${ch.thumbnail_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">1280×720 recommended. Used when uploading to YouTube.</p>
        </div>
        <div class="field">
          <label>Intro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-intro-input" accept="video/*" style="flex:1">
            <button class="btn ch-intro-upload">Upload</button>
            <button class="btn btn-danger ch-intro-del ${ch.intro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-intro-status hint small">${ch.intro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played before each video (1-3 seconds).</p>
        </div>
        <div class="field">
          <label>Outro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-outro-input" accept="video/*" style="flex:1">
            <button class="btn ch-outro-upload">Upload</button>
            <button class="btn btn-danger ch-outro-del ${ch.outro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-outro-status hint small">${ch.outro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played after each video (1-3 seconds).</p>
        </div>
        <button class="btn ch-save-watermark">Save watermark</button>
      </details>
      <details class="adv">
        <summary>Social media</summary>
        <p class="hint small">After YouTube upload, videos are auto-posted to connected platforms.</p>
        <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
          <span class="muted small">Post to:</span>
          <button class="social-icon-btn ch-social-fb ${ch.fb_page_id ? 'connected' : ''}" title="Select Facebook Page">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.fb_page_id ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><path d="M18 2h-3a5 5 0 0 0-5 5v3H7v4h3v8h4v-8h3l1-4h-4V7a1 1 0 0 1 1-1h3z"/></svg>
          </button>
          <select class="ch-fb-page" style="flex:1;min-width:120px;">
            <option value="">— Page —</option>
            ${s.social_media && s.social_media.facebook ? s.social_media.facebook.map(p => `<option value="${p.id}" ${ch.fb_page_id === p.id ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("") : ""}
          </select>
          <button class="social-icon-btn ch-social-ig ${ch.meta && ch.meta.instagram && ch.meta.instagram.connected ? 'connected' : ''}" title="Connect Instagram">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.meta && ch.meta.instagram && ch.meta.instagram.connected ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><rect x="2" y="2" width="20" height="20" rx="5" ry="5"/><path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z"/><line x1="17.5" y1="6.5" x2="17.51" y2="6.5"/></svg>
          </button>
          <button class="social-icon-btn ch-social-tt ${ch.tiktok && ch.tiktok.connected ? 'connected' : ''}" title="Connect TikTok">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.tiktok && ch.tiktok.connected ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><path d="M9 12a4 4 0 1 0 4 4V4a5 5 0 0 0 5 5"/></svg>
          </button>
        </div>
      </details>
      <div class="ch-actions">
        <button class="btn btn-primary ch-save">Save</button>
        <button class="btn ch-gen">Generate now</button>
        <button class="btn ch-dup" title="Duplicate this channel with same settings, then change niche">⧉ Duplicate</button>
        <button class="btn ch-connect">${ch.youtube ? (ch.connected ? "Re-sign in" : "Sign in to YouTube") : "Connect YouTube"}</button>
        <button class="btn btn-danger ch-del">Delete</button>
      </div>
      <p class="ch-msg hint"></p>`;
    const q = (sel) => card.querySelector(sel);
    const msg = q(".ch-msg");
    // Facebook Page selector
    const fbPageSelect = q(".ch-fb-page");
    if (fbPageSelect) {
      fbPageSelect.onchange = async () => {
        const res = await API.post(`/api/channels/${ch.id}/fb-page`, { fb_page_id: fbPageSelect.value });
        if (res.ok) {
          flash(msg, fbPageSelect.value ? "✓ Facebook Page selected" : "✓ Facebook Page cleared");
          const fbBtn = q(".ch-social-fb");
          if (fbBtn) {
            fbBtn.classList.toggle('connected', !!fbPageSelect.value);
            fbBtn.querySelector('svg').setAttribute('fill', fbPageSelect.value ? 'currentColor' : 'none');
          }
          channelSig = ""; refreshStatus();
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    // Instagram connect button
    const igBtn = q(".ch-social-ig");
    if (igBtn) {
      igBtn.onclick = async () => {
        try {
          const r = await API.post(`/api/channels/${ch.id}/meta/connect`);
          if (!r.ok) { flash(msg, r.error || "Failed"); return; }
          const pop = window.open(r.auth_url, 'meta-signin-' + Date.now(), 'width=520,height=680,menubar=no,toolbar=no,location=no');
          if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
          let attempts = 0;
          const poll = setInterval(async () => {
            attempts++;
            try {
              const st = await API.get("/api/status");
              const chData = (st.channels || []).find(c => c.id === ch.id);
              if (chData && chData.meta && chData.meta.instagram && chData.meta.instagram.connected) {
                clearInterval(poll);
                igBtn.classList.add('connected');
                igBtn.querySelector('svg').setAttribute('fill', 'currentColor');
                refresh();
              }
            } catch(e) {}
            if (pop && pop.closed) { clearInterval(poll); }
            if (attempts >= 120) { clearInterval(poll); flash(msg, "Timeout"); }
          }, 1000);
        } catch(e) { flash(msg, "Error: " + e.message); }
      };
    }
    // TikTok connect button
    const ttBtn = q(".ch-social-tt");
    if (ttBtn) {
      ttBtn.onclick = async () => {
        const r = await API.post("/api/social-media/connect", { platform: "tiktok" });
        if (!r.ok) { flash(msg, r.error || "TikTok not configured"); return; }
        const pop = window.open(r.url, 'tiktok-signin-' + Date.now(), 'width=520,height=680,menubar=no,toolbar=no,location=no');
        if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
        let attempts = 0;
        const poll = setInterval(async () => {
          attempts++;
          try {
            const st = await API.get("/api/status");
            const tkAccounts = (st.social_media || {}).tiktok || [];
            if (tkAccounts.length > (s?.social_media?.tiktok?.length || 0)) {
              clearInterval(poll);
              ttBtn.classList.add('connected');
              ttBtn.querySelector('svg').setAttribute('fill', 'currentColor');
              refresh();
            }
          } catch(e) {}
          if (pop && pop.closed) { clearInterval(poll); }
          if (attempts >= 120) { clearInterval(poll); flash(msg, "Timeout"); }
        }, 1000);
      };
    }
    q(".ch-niche").onchange = () => {
      q(".ch-custom").classList.toggle("hidden", q(".ch-niche").value !== "custom");
    };
    q(".ch-save").onclick = async () => {
      const niche = q(".ch-niche").value;
      const fbPageVal = q(".ch-fb-page") ? q(".ch-fb-page").value : "";
      const res = await API.post(`/api/channels/${ch.id}`, {
        name: q(".ch-name").value, enabled: q(".ch-enabled").checked,
        niche: niche,
        custom_niche: q(".ch-custom-niche").value,
        language: q(".ch-language").value,
        privacy: q(".ch-privacy").value,
        made_for_kids: q(".ch-kids").checked,
        script_provider: q(".ch-script").value,
        image_provider: q(".ch-image").value,
        length: q(".ch-length").value,
        daily_video_count: parseInt(q(".ch-daily").value, 10) || 1,
        voice: q(".ch-voice").value,
        voice_style: q(".ch-voice-style").value,
        fb_page_id: fbPageVal,
      });
      flash(msg, res.ok ? "✓ Saved" : `✗ ${res.error}`);
      channelSig = ""; refreshStatus();
    };
    q(".ch-gen").onclick = async () => {
      const res = await API.post("/api/generate", { channel_id: ch.id });
      if (res.ok) {
        flash(msg, res.message || "Added to queue.");
      } else {
        flash(msg, `✗ ${res.error}`);
      }
      refreshStatus();
    };
    q(".ch-dup").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}/duplicate`);
      flash(msg, res.ok ? `✓ Duplicated as "${res.name}" — change niche and enable` : `✗ ${res.error}`);
      channelSig = ""; refreshAll();
    };
    q(".ch-connect").onclick = async () => {
      const pop = window.open("", "_blank", "width=520,height=680");
      if (!pop) {
        flash(msg, "Popup blocked — please allow popups for this site and try again.");
        return;
      }
      const res = await API.post(`/api/channels/${ch.id}/connect`);
      if (!res.ok) { pop.close(); flash(msg, `✗ ${res.error}`); return; }
      pop.location.href = res.auth_url;
      pop.focus();
      oauthDialog(ch.id, res, msg, pop);
    };
    q(".ch-del").onclick = async () => {
      if (!confirm(`Delete channel "${ch.name}"? Its videos stay in app/output.`)) return;
      await API.del(`/api/channels/${ch.id}`);
      channelSig = ""; refreshAll();
    };
    const secretInput = q(".ch-secret-input");
    const secretUpload = q(".ch-secret-upload");
    const secretDel = q(".ch-secret-del");
    const secretStatus = q(".ch-secret-status");
    if (secretUpload) {
      secretUpload.onclick = async () => {
        const f = secretInput.files[0];
        if (!f) { flash(msg, "Pick a client_secret.json file first."); return; }
        secretUpload.disabled = true;
        const res = await API.post(`/api/channels/${ch.id}/client-secret`, { content: await f.text() });
        secretUpload.disabled = false;
        if (res.ok) {
          secretDel.classList.remove("hidden");
          secretStatus.textContent = "✓ JSON uploaded";
          flash(msg, "✓ client_secret.json saved for this channel");
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    if (secretDel) {
      secretDel.onclick = async () => {
        if (!confirm("Remove the JSON file for this channel? It will use the global JSON again.")) return;
        const res = await API.del(`/api/channels/${ch.id}/client-secret`);
        if (res.ok) {
          secretDel.classList.add("hidden");
          secretStatus.textContent = "Using global JSON";
          flash(msg, "✓ JSON removed — using global setting");
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    // Video editing: watermark save
    const saveWatermark = q(".ch-save-watermark");
    if (saveWatermark) {
      saveWatermark.onclick = async () => {
        const res = await API.post(`/api/channels/${ch.id}/video-edit`, { watermark_text: q(".ch-watermark").value });
        flash(msg, res.ok ? "✓ Watermark saved" : `✗ ${res.error}`);
      };
    }
    // Video editing: asset upload helpers
    const uploadAsset = async (type, inputEl, uploadBtn, delBtn, statusEl) => {
      const f = inputEl.files[0];
      if (!f) { flash(msg, "Pick a file first."); return; }
      uploadBtn.disabled = true;
      uploadBtn.textContent = "Uploading…";
      try {
        const formData = new FormData();
        formData.append("type", type);
        formData.append("file", f);
        const res = await API.postForm(`/api/channels/${ch.id}/upload-asset`, formData);
        if (res.ok) {
          delBtn.classList.remove("hidden");
          statusEl.textContent = "✓ Uploaded";
          flash(msg, `✓ ${type} uploaded`);
        } else flash(msg, `✗ ${res.error}`);
      } finally {
        uploadBtn.disabled = false;
        uploadBtn.textContent = "Upload";
      }
    };
    const deleteAsset = async (type, delBtn, statusEl) => {
      if (!confirm(`Remove the ${type}?`)) return;
      const res = await API.del(`/api/channels/${ch.id}/asset/${type}`);
      if (res.ok) {
        delBtn.classList.add("hidden");
        statusEl.textContent = "None";
        flash(msg, `✓ ${type} removed`);
      } else flash(msg, `✗ ${res.error}`);
    };
    // Thumbnail
    const thumbUpload = q(".ch-thumb-upload");
    if (thumbUpload) {
      thumbUpload.onclick = () => uploadAsset("thumbnail", q(".ch-thumb-input"), thumbUpload, q(".ch-thumb-del"), q(".ch-thumb-status"));
    }
    const thumbDel = q(".ch-thumb-del");
    if (thumbDel) thumbDel.onclick = () => deleteAsset("thumbnail", thumbDel, q(".ch-thumb-status"));
    // Intro
    const introUpload = q(".ch-intro-upload");
    if (introUpload) {
      introUpload.onclick = () => uploadAsset("intro", q(".ch-intro-input"), introUpload, q(".ch-intro-del"), q(".ch-intro-status"));
    }
    const introDel = q(".ch-intro-del");
    if (introDel) introDel.onclick = () => deleteAsset("intro", introDel, q(".ch-intro-status"));
    // Outro
    const outroUpload = q(".ch-outro-upload");
    if (outroUpload) {
      outroUpload.onclick = () => uploadAsset("outro", q(".ch-outro-input"), outroUpload, q(".ch-outro-del"), q(".ch-outro-status"));
    }
    const outroDel = q(".ch-outro-del");
    if (outroDel) outroDel.onclick = () => deleteAsset("outro", outroDel, q(".ch-outro-status"));
    box.appendChild(card);
  });
}

$("addChannel").onclick = async () => {
  const name = $("newChannelName").value.trim();
  if (!name) { flash($("channelMsg"), "Type a channel name first."); return; }
  const youtube = $("newChannelType").value === "yt";
  const pop = youtube ? window.open("", "_blank", "width=520,height=680") : null;
  if (youtube && !pop) { flash($("channelMsg"), "Popup blocked — allow popups and try again."); return; }
  const res = await API.post("/api/channels", { name, youtube });
  if (!res.ok) { if (pop) pop.close(); flash($("channelMsg"), `✗ ${res.error}`, 10000); return; }
  $("newChannelName").value = "";
  channelSig = "";
  if (youtube) {
    pop.location.href = res.auth_url;
    pop.focus();
    oauthDialog(res.id, res, $("channelMsg"), pop);
  } else flash($("channelMsg"), "✓ Channel added — set its niche and schedule above.");
  refreshAll();
};

/* ============ LONG VIDEO CHANNELS ============ */
let longChannelSig = "";

function renderLongVideoChannels(s) {
  const longChannels = (s.channels || []).filter(ch => ch.type === "long_video");
  const sig = JSON.stringify(longChannels.map((c) => [c.id, c.connected, c.youtube, c.client_secret_file, c.scenes, c.voice, c.custom_instruction]));
  const box = $("longChannelCards");
  if (sig === longChannelSig) {
    longChannels.forEach((ch) => {
      const el = box.querySelector(`[data-cid="${ch.id}"] .ch-status`);
      if (el) el.textContent = channelStatusText(ch);
    });
    return;
  }
  longChannelSig = sig;
  box.innerHTML = longChannels.length ? "" : "<p class='hint'>No long video channels yet — add one above.</p>";
  const dailyOpts = s.daily_video_options || {};
  const scriptOpts = { "": "Use global setting", ...Object.fromEntries(s.script_providers.map((p) => [p, providerLabel(p)])) };
  const imageOpts = { "": "Use global setting", ...s.image_providers };
  const voiceOpts = { "": "Use channel default", ...(s.voice_options || {}) };
  longChannels.forEach((ch) => {
    const card = document.createElement("div");
    card.className = "ch-card";
    card.dataset.cid = ch.id;
    const nicheOptsSelected = options(s.niches, ch.niche || "mixed");
    const channelVoiceOpts = { ...voiceOpts };
    if (ch.voice && !channelVoiceOpts[ch.voice]) channelVoiceOpts[ch.voice] = `Saved voice — ${ch.voice}`;
    const voiceOptsSelected = options(channelVoiceOpts, ch.voice || "");
    card.innerHTML = `
      <div class="ch-head">
        <input class="ch-name" type="text" value="${esc(ch.name)}" aria-label="Channel name">
        <label class="switch"><input type="checkbox" class="ch-enabled" ${ch.enabled ? "checked" : ""}> Auto-schedule</label>
      </div>
      <p class="ch-status hint">${esc(channelStatusText(ch))}</p>
      <div class="ch-grid">
        <div class="field"><label>Niche</label>
          <select class="ch-niche">${nicheOptsSelected}</select>
          <p class="hint small">One niche per channel. Duplicate this channel to use a different niche.</p>
        </div>
        <div class="field"><label>Language</label><select class="ch-language">${options(s.languages, ch.language)}</select></div>
        <div class="field"><label>Videos per day</label><select class="ch-daily">${options(dailyOpts, String(ch.daily_video_count || 1))}</select></div>
        <div class="field"><label>Number of scenes (1 scene ≈ 10 seconds)</label>
          <input class="ch-scenes" type="number" min="3" max="200" value="${ch.scenes || 12}">
          <p class="hint small">Short: 6 (~1 min) · Medium: 12 (~2 min) · Long: 60 (~10 min) · Extra long: 120 (~20 min)</p>
        </div>
        <div class="field"><label>Voice</label>
          <select class="ch-voice">${voiceOptsSelected}</select>
        </div>
        <div class="field"><label>Custom instruction (optional)</label>
          <textarea class="ch-custom-instruction" rows="2" placeholder="e.g. Focus on scientific facts, use simple language">${esc(ch.custom_instruction || "")}</textarea>
        </div>
        <div class="field ${ch.youtube ? "" : "hidden"}"><label>YouTube visibility</label>
          <select class="ch-privacy">${options({ public: "Public", unlisted: "Unlisted", private: "Private" }, ch.privacy)}</select></div>
      </div>
      <div class="field ch-custom ${(ch.niche || "mixed") === "custom" ? "" : "hidden"}">
        <label>Describe your custom niche</label>
        <input class="ch-custom-niche" type="text" value="${esc(ch.custom_niche)}" placeholder="e.g. space facts and astronomy mysteries for teens">
      </div>
      <details class="adv"><summary>Advanced</summary>
        <div class="ch-grid">
          <div class="field"><label>Script provider</label><select class="ch-script">${options(scriptOpts, ch.script_provider || "")}</select></div>
          <div class="field"><label>Image provider</label><select class="ch-image">${options(imageOpts, ch.image_provider || "")}</select></div>
        </div>
        <label class="check ${ch.youtube ? "" : "hidden"}"><input type="checkbox" class="ch-kids" ${ch.made_for_kids ? "checked" : ""}>
          Made for kids (required by YouTube if your audience is children)</label>
        <div class="field ${ch.youtube ? "" : "hidden"}" style="margin-top:8px">
          <label>OAuth client_secret.json (for this channel)</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-secret-input" accept=".json" style="flex:1">
            <button class="btn ch-secret-upload">Upload</button>
            <button class="btn btn-danger ch-secret-del ${ch.client_secret_file ? "" : "hidden"}">Remove</button>
            <span class="ch-secret-status hint small">${ch.client_secret_file ? "✓ JSON uploaded" : "Using global JSON"}</span>
          </div>
          <p class="hint small">Upload a separate Google OAuth client_secret.json for this channel.</p>
        </div>
      </details>
      <details class="adv">
        <summary>Video editing</summary>
        <div class="field">
          <label>Watermark text</label>
          <input type="text" class="ch-watermark" value="${esc(ch.watermark_text || "")}" placeholder="e.g. My Channel Name">
          <p class="hint small">Text shown at bottom-right of every video. Leave empty for no watermark.</p>
        </div>
        <div class="field">
          <label>Custom thumbnail</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-thumb-input" accept="image/*" style="flex:1">
            <button class="btn ch-thumb-upload">Upload</button>
            <button class="btn btn-danger ch-thumb-del ${ch.thumbnail_file ? "" : "hidden"}">Remove</button>
            <span class="ch-thumb-status hint small">${ch.thumbnail_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">1280×720 recommended. Used when uploading to YouTube.</p>
        </div>
        <div class="field">
          <label>Intro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-intro-input" accept="video/*" style="flex:1">
            <button class="btn ch-intro-upload">Upload</button>
            <button class="btn btn-danger ch-intro-del ${ch.intro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-intro-status hint small">${ch.intro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played before each video (1-3 seconds).</p>
        </div>
        <div class="field">
          <label>Outro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-outro-input" accept="video/*" style="flex:1">
            <button class="btn ch-outro-upload">Upload</button>
            <button class="btn btn-danger ch-outro-del ${ch.outro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-outro-status hint small">${ch.outro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played after each video (1-3 seconds).</p>
        </div>
        <button class="btn ch-save-watermark">Save watermark</button>
      </details>
      <details class="adv">
        <summary>Social media</summary>
        <p class="hint small">After YouTube upload, videos are auto-posted to connected platforms.</p>
        <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
          <span class="muted small">Post to:</span>
          <button class="social-icon-btn ch-social-fb ${ch.fb_page_id ? 'connected' : ''}" title="Select Facebook Page">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.fb_page_id ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><path d="M18 2h-3a5 5 0 0 0-5 5v3H7v4h3v8h4v-8h3l1-4h-4V7a1 1 0 0 1 1-1h3z"/></svg>
          </button>
          <select class="ch-fb-page" style="flex:1;min-width:120px;">
            <option value="">— Page —</option>
            ${s.social_media && s.social_media.facebook ? s.social_media.facebook.map(p => `<option value="${p.id}" ${ch.fb_page_id === p.id ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("") : ""}
          </select>
          <button class="social-icon-btn ch-social-ig ${ch.meta && ch.meta.instagram && ch.meta.instagram.connected ? 'connected' : ''}" title="Connect Instagram">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.meta && ch.meta.instagram && ch.meta.instagram.connected ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><rect x="2" y="2" width="20" height="20" rx="5" ry="5"/><path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z"/><line x1="17.5" y1="6.5" x2="17.51" y2="6.5"/></svg>
          </button>
          <button class="social-icon-btn ch-social-tt ${ch.tiktok && ch.tiktok.connected ? 'connected' : ''}" title="Connect TikTok">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.tiktok && ch.tiktok.connected ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="2"><path d="M9 12a4 4 0 1 0 4 4V4a5 5 0 0 0 5 5"/></svg>
          </button>
        </div>
      </details>
      <div class="ch-actions">
        <button class="btn btn-primary ch-save">Save</button>
        <button class="btn ch-gen">Generate now</button>
        <button class="btn ch-dup" title="Duplicate this channel with same settings, then change niche">⧉ Duplicate</button>
        <button class="btn ch-connect">${ch.youtube ? (ch.connected ? "Re-sign in" : "Sign in to YouTube") : "Connect YouTube"}</button>
        <button class="btn btn-danger ch-del">Delete</button>
      </div>
      <p class="ch-msg hint"></p>`;
    const q = (sel) => card.querySelector(sel);
    const msg = q(".ch-msg");
    // Facebook Page selector
    const fbPageSelect = q(".ch-fb-page");
    if (fbPageSelect) {
      fbPageSelect.onchange = async () => {
        const res = await API.post(`/api/channels/${ch.id}/fb-page`, { fb_page_id: fbPageSelect.value });
        if (res.ok) {
          flash(msg, fbPageSelect.value ? "✓ Facebook Page selected" : "✓ Facebook Page cleared");
          const fbBtn = q(".ch-social-fb");
          if (fbBtn) {
            fbBtn.classList.toggle('connected', !!fbPageSelect.value);
            fbBtn.querySelector('svg').setAttribute('fill', fbPageSelect.value ? 'currentColor' : 'none');
          }
          longChannelSig = ""; refreshStatus();
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    // Instagram connect button
    const igBtn = q(".ch-social-ig");
    if (igBtn) {
      igBtn.onclick = async () => {
        try {
          const r = await API.post(`/api/channels/${ch.id}/meta/connect`);
          if (!r.ok) { flash(msg, r.error || "Failed"); return; }
          const pop = window.open(r.auth_url, 'meta-signin-' + Date.now(), 'width=520,height=680,menubar=no,toolbar=no,location=no');
          if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
          let attempts = 0;
          const poll = setInterval(async () => {
            attempts++;
            try {
              const st = await API.get("/api/status");
              const chData = (st.channels || []).find(c => c.id === ch.id);
              if (chData && chData.meta && chData.meta.instagram && chData.meta.instagram.connected) {
                clearInterval(poll);
                igBtn.classList.add('connected');
                igBtn.querySelector('svg').setAttribute('fill', 'currentColor');
                refresh();
              }
            } catch(e) {}
            if (pop && pop.closed) { clearInterval(poll); }
            if (attempts >= 120) { clearInterval(poll); flash(msg, "Timeout"); }
          }, 1000);
        } catch(e) { flash(msg, "Error: " + e.message); }
      };
    }
    // TikTok connect button
    const ttBtn = q(".ch-social-tt");
    if (ttBtn) {
      ttBtn.onclick = async () => {
        const r = await API.post("/api/social-media/connect", { platform: "tiktok" });
        if (!r.ok) { flash(msg, r.error || "TikTok not configured"); return; }
        const pop = window.open(r.url, 'tiktok-signin-' + Date.now(), 'width=520,height=680,menubar=no,toolbar=no,location=no');
        if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
        let attempts = 0;
        const poll = setInterval(async () => {
          attempts++;
          try {
            const st = await API.get("/api/status");
            const tkAccounts = (st.social_media || {}).tiktok || [];
            if (tkAccounts.length > (s?.social_media?.tiktok?.length || 0)) {
              clearInterval(poll);
              ttBtn.classList.add('connected');
              ttBtn.querySelector('svg').setAttribute('fill', 'currentColor');
              refresh();
            }
          } catch(e) {}
          if (pop && pop.closed) { clearInterval(poll); }
          if (attempts >= 120) { clearInterval(poll); flash(msg, "Timeout"); }
        }, 1000);
      };
    }
    q(".ch-niche").onchange = () => {
      q(".ch-custom").classList.toggle("hidden", q(".ch-niche").value !== "custom");
    };
    q(".ch-save").onclick = async () => {
      const niche = q(".ch-niche").value;
      const fbPageVal = q(".ch-fb-page") ? q(".ch-fb-page").value : "";
      const res = await API.post(`/api/channels/${ch.id}`, {
        name: q(".ch-name").value, enabled: q(".ch-enabled").checked,
        niche: niche,
        custom_niche: q(".ch-custom-niche").value,
        language: q(".ch-language").value,
        privacy: q(".ch-privacy").value,
        made_for_kids: q(".ch-kids").checked,
        script_provider: q(".ch-script").value,
        image_provider: q(".ch-image").value,
        length: "long",
        daily_video_count: parseInt(q(".ch-daily").value, 10) || 1,
        scenes: parseInt(q(".ch-scenes").value, 10) || 12,
        voice: q(".ch-voice").value,
        custom_instruction: q(".ch-custom-instruction").value,
        fb_page_id: fbPageVal,
      });
      flash(msg, res.ok ? "✓ Saved" : `✗ ${res.error}`);
      longChannelSig = ""; refreshStatus();
    };
    q(".ch-gen").onclick = async () => {
      const res = await API.post("/api/generate", { channel_id: ch.id });
      if (res.ok) {
        flash(msg, res.message || "Added to queue.");
      } else {
        flash(msg, `✗ ${res.error}`);
      }
      refreshStatus();
    };
    q(".ch-dup").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}/duplicate`);
      flash(msg, res.ok ? `✓ Duplicated as "${res.name}" — change niche and enable` : `✗ ${res.error}`);
      longChannelSig = ""; refreshAll();
    };
    q(".ch-connect").onclick = async () => {
      const pop = window.open("", "_blank", "width=520,height=680");
      if (!pop) { flash(msg, "Popup blocked — please allow popups for this site and try again."); return; }
      const res = await API.post(`/api/channels/${ch.id}/connect`);
      if (!res.ok) { pop.close(); flash(msg, `✗ ${res.error}`); return; }
      pop.location.href = res.auth_url;
      pop.focus();
      oauthDialog(ch.id, res, msg, pop);
    };
    q(".ch-del").onclick = async () => {
      if (!confirm(`Delete channel "${ch.name}"? Its videos stay in app/output.`)) return;
      await API.del(`/api/channels/${ch.id}`);
      longChannelSig = ""; refreshAll();
    };
    const secretInput = q(".ch-secret-input");
    const secretUpload = q(".ch-secret-upload");
    const secretDel = q(".ch-secret-del");
    const secretStatus = q(".ch-secret-status");
    if (secretUpload) {
      secretUpload.onclick = async () => {
        const f = secretInput.files[0];
        if (!f) { flash(msg, "Pick a client_secret.json file first."); return; }
        secretUpload.disabled = true;
        const res = await API.post(`/api/channels/${ch.id}/client-secret`, { content: await f.text() });
        secretUpload.disabled = false;
        if (res.ok) {
          secretDel.classList.remove("hidden");
          secretStatus.textContent = "✓ JSON uploaded";
          flash(msg, "✓ client_secret.json saved for this channel");
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    if (secretDel) {
      secretDel.onclick = async () => {
        if (!confirm("Remove the JSON file for this channel? It will use the global JSON again.")) return;
        const res = await API.del(`/api/channels/${ch.id}/client-secret`);
        if (res.ok) {
          secretDel.classList.add("hidden");
          secretStatus.textContent = "Using global JSON";
          flash(msg, "✓ JSON removed — using global setting");
        } else flash(msg, `✗ ${res.error}`);
      };
    }
    const saveWatermark = q(".ch-save-watermark");
    if (saveWatermark) {
      saveWatermark.onclick = async () => {
        const res = await API.post(`/api/channels/${ch.id}/video-edit`, { watermark_text: q(".ch-watermark").value });
        flash(msg, res.ok ? "✓ Watermark saved" : `✗ ${res.error}`);
      };
    }
    const uploadAsset = async (type, inputEl, uploadBtn, delBtn, statusEl) => {
      const f = inputEl.files[0];
      if (!f) { flash(msg, "Pick a file first."); return; }
      uploadBtn.disabled = true;
      uploadBtn.textContent = "Uploading…";
      try {
        const formData = new FormData();
        formData.append("type", type);
        formData.append("file", f);
        const res = await API.postForm(`/api/channels/${ch.id}/upload-asset`, formData);
        if (res.ok) {
          delBtn.classList.remove("hidden");
          statusEl.textContent = "✓ Uploaded";
          flash(msg, `✓ ${type} uploaded`);
        } else flash(msg, `✗ ${res.error}`);
      } finally {
        uploadBtn.disabled = false;
        uploadBtn.textContent = "Upload";
      }
    };
    const deleteAsset = async (type, delBtn, statusEl) => {
      if (!confirm(`Remove the ${type}?`)) return;
      const res = await API.del(`/api/channels/${ch.id}/asset/${type}`);
      if (res.ok) {
        delBtn.classList.add("hidden");
        statusEl.textContent = "None";
        flash(msg, `✓ ${type} removed`);
      } else flash(msg, `✗ ${res.error}`);
    };
    const thumbUpload = q(".ch-thumb-upload");
    if (thumbUpload) thumbUpload.onclick = () => uploadAsset("thumbnail", q(".ch-thumb-input"), thumbUpload, q(".ch-thumb-del"), q(".ch-thumb-status"));
    const thumbDel = q(".ch-thumb-del");
    if (thumbDel) thumbDel.onclick = () => deleteAsset("thumbnail", thumbDel, q(".ch-thumb-status"));
    const introUpload = q(".ch-intro-upload");
    if (introUpload) introUpload.onclick = () => uploadAsset("intro", q(".ch-intro-input"), introUpload, q(".ch-intro-del"), q(".ch-intro-status"));
    const introDel = q(".ch-intro-del");
    if (introDel) introDel.onclick = () => deleteAsset("intro", introDel, q(".ch-intro-status"));
    const outroUpload = q(".ch-outro-upload");
    if (outroUpload) outroUpload.onclick = () => uploadAsset("outro", q(".ch-outro-input"), outroUpload, q(".ch-outro-del"), q(".ch-outro-status"));
    const outroDel = q(".ch-outro-del");
    if (outroDel) outroDel.onclick = () => deleteAsset("outro", outroDel, q(".ch-outro-status"));
    box.appendChild(card);
  });
}

$("addLongChannel").onclick = async () => {
  const name = $("newLongChannelName").value.trim();
  if (!name) { flash($("longChannelMsg"), "Type a channel name first."); return; }
  const youtube = $("newLongChannelType").value === "yt";
  const pop = youtube ? window.open("", "_blank", "width=520,height=680") : null;
  if (youtube && !pop) { flash($("longChannelMsg"), "Popup blocked — allow popups and try again."); return; }
  const res = await API.post("/api/channels", { name, youtube, is_long_video: true });
  if (!res.ok) { if (pop) pop.close(); flash($("longChannelMsg"), `✗ ${res.error}`, 10000); return; }
  $("newLongChannelName").value = "";
  longChannelSig = "";
  if (youtube) {
    pop.location.href = res.auth_url;
    pop.focus();
    oauthDialog(res.id, res, $("longChannelMsg"), pop);
  } else flash($("longChannelMsg"), "✓ Channel added — set its niche, scenes, and schedule above.");
  refreshAll();
};

/* ============ CHANNEL QUOTA (merged summary + comparison) ============ */
function renderQuotaSummary(s) {
  const rows = $("quotaRows");
  const empty = $("quotaEmpty");
  rows.innerHTML = "";
  const channels = s?.channels || [];
  if (channels.length === 0) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  channels.forEach(ch => {
    if (!ch.enabled) return;
    const niche = ch.niche === "mixed" ? "Mixed" : ch.niche === "custom" ? (ch.custom_niche || "Custom") : (ch.niche || "—").replace(/_/g, " ");
    const lang = (ch.language || "en").toUpperCase();
    const daily = ch.daily_video_count || 1;
    const done = ch.today_count || 0;
    const pending = ch.pending_count || 0;
    const generating = ch.running ? 1 : 0;
    const connected = ch.connected ? '✓' : '✗';
    const pct = Math.min(100, Math.round((done / daily) * 100));
    const barClass = pct >= 100 ? "full" : pct >= 75 ? "warn" : "";
    let nextUploadHtml = "—";
    if (ch.next_run) {
      nextUploadHtml = `<span class="countdown-timer" data-ts="${ch.next_run}">calculating...</span>`;
    }
    const genBadge = generating ? '<span class="tag-generating">●</span>' : '—';
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${esc(ch.name)}</strong></td>
      <td>${esc(niche)}</td>
      <td>${lang}</td>
      <td class="num">${daily}</td>
      <td class="num">${done}</td>
      <td class="num">${pending > 0 ? '📦 ' + pending : '0'}</td>
      <td>${genBadge}</td>
      <td>${connected}</td>
      <td><div class="quota-bar"><div class="quota-bar-fill ${barClass}" style="width:${pct}%"></div></div> ${pct}%</td>
      <td>${nextUploadHtml}</td>
    `;
    rows.appendChild(tr);
  });
  updateCountdowns();
}

function updateCountdowns() {
  document.querySelectorAll('.countdown-timer[data-ts]').forEach(el => {
    const ts = parseFloat(el.dataset.ts);
    const ms = ts * 1000 - Date.now();
    if (ms <= 0) {
      el.textContent = "⚡ Due now";
      el.style.color = "var(--green)";
    } else {
      const totalSec = Math.round(ms / 1000);
      const h = Math.floor(totalSec / 3600);
      const m = Math.floor((totalSec % 3600) / 60);
      const s = totalSec % 60;
      el.textContent = `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
      el.style.color = "var(--gold)";
    }
  });
}
// Update countdowns every second
setInterval(updateCountdowns, 1000);

/* ============ STEP-BY-STEP PROGRESS ============ */
const PROGRESS_STEPS = [
  { key: "topic", label: "Topic" },
  { key: "script", label: "Script" },
  { key: "voiceover", label: "Voiceover" },
  { key: "images", label: "Images" },
  { key: "video", label: "Video" },
  { key: "metadata", label: "Metadata" }
];

function buildProgressHtml(progress, status) {
  // If progress is a number (old format), show percentage bar
  if (typeof progress === "number") {
    const pct = Math.min(100, Math.round(progress));
    return `<div class="progress-bar"><div class="progress-bar-fill" style="width:${pct}%"></div></div>
      <span class="muted small">${pct}%</span>`;
  }
  // If progress is an object with step info, show step-by-step
  if (progress && typeof progress === "object") {
    const currentStage = progress.stage || "";
    const detail = progress.detail || "";
    const totalScenes = progress.total_scenes || 0;
    const doneScenes = progress.done_scenes || 0;
    const stageIdx = PROGRESS_STEPS.findIndex(s => s.key === currentStage);
    let html = '<div class="step-progress">';
    PROGRESS_STEPS.forEach((step, i) => {
      let cls = "step-item";
      let icon = "○";
      if (i < stageIdx || (step.key === "done" && currentStage === "done")) {
        cls += " step-done";
        icon = "✓";
      } else if (i === stageIdx) {
        cls += " step-active";
        icon = "●";
      } else {
        icon = "○";
      }
      let sub = "";
      if (i === stageIdx && totalScenes > 0) {
        sub = ` <span class="muted small">(${doneScenes}/${totalScenes})</span>`;
      }
      html += `<span class="${cls}">${icon} ${step.label}${sub}</span>`;
    });
    html += '</div>';
    if (detail) {
      html += `<div class="muted small step-detail">${esc(detail)}</div>`;
    }
    return html;
  }
  // Default: no progress info
  return '<span class="muted small">—</span>';
}

/* ============ QUEUE TABLE (generating + queued, with priority controls) ============ */
function renderQueue(s) {
  const rows = $("queueRows");
  const empty = $("queueEmpty");
  const countEl = $("queueCount");
  rows.innerHTML = "";

  const items = [];

  // Currently generating (position #1 — running)
  if (s.running) {
    const ch = s.channels?.find(c => c.id === s.running_channel_id);
    const etaSec = s.running_eta || 0;
    const etaDisplay = etaSec > 0 ? `<span class="countdown-timer" data-ts="${(Date.now()/1000 + etaSec).toFixed(1)}">calculating...</span>` : "Estimating…";
    const prog = s.running_progress || null;
    const chType = ch?.type || "shorts";
    items.push({
      queueIndex: -1,  // -1 = running (not in S.queue)
      channel: ch?.name || s.running_channel || "Unknown",
      type: chType,
      status: "generating",
      statusLabel: "● Generating",
      estimated: etaDisplay,
      progress: prog,
      action: "cancel"
    });
  }

  // Queued items (position #2, #3, #4, ...)
  if (s.queue && s.queue.length > 0) {
    s.queue.forEach((q, i) => {
      const ch = s.channels?.find(c => c.id === q.channel_id);
      let statusLabel = i === 0 ? "⏩ Next" : `#${i + 2}`;
      // Show topic info for batch items
      if (q.trigger && q.trigger.startsWith("topic:")) {
        const topic = q.trigger.slice(6);
        statusLabel = i === 0 ? `⏩ Next — ${topic.slice(0, 30)}…` : `#${i + 2} — ${topic.slice(0, 25)}…`;
      } else if (q.trigger && q.trigger.startsWith("batch-")) {
        statusLabel = i === 0 ? "⏩ Next batch" : `#${i + 2} batch`;
      }
      const chType = ch?.type || "shorts";
      items.push({
        queueIndex: i,  // 0-based index in S.queue
        channel: ch?.name || q.channel_id || "Unknown",
        type: chType,
        status: "queued",
        statusLabel,
        estimated: "~10-20 min",
        progress: 0,
        action: "control"
      });
    });
  }

  setTimeout(updateCountdowns, 50);

  const total = items.length;
  countEl.textContent = total > 0 ? `(${total})` : "";

  if (total === 0) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  items.forEach((item) => {
    const tr = document.createElement("tr");
    const posNum = item.queueIndex === -1 ? "▶" : (item.queueIndex + 2);
    const typeLabel = item.type === "long_video" ? "🎬 Long" : "📱 Shorts";
    const progressHtml = buildProgressHtml(item.progress, item.status);

    let priorityHtml = "—";
    let actionHtml;
    if (item.action === "cancel") {
      priorityHtml = "—";
      actionHtml = `<button class="btn btn-small btn-danger queue-cancel">Cancel</button>`;
    } else if (item.action === "control") {
      const idx = item.queueIndex;
      const canMoveUp = idx > 0;
      const canMoveDown = idx < (s.queue?.length || 0) - 1;
      priorityHtml = `
        <button class="btn btn-xs queue-move-up" title="Move up" ${canMoveUp ? "" : "disabled"}>↑</button>
        <button class="btn btn-xs queue-move-down" title="Move down" ${canMoveDown ? "" : "disabled"}>↓</button>
        <button class="btn btn-xs queue-bump" title="Bump to front">⬆</button>
      `;
      actionHtml = `<button class="btn btn-small btn-danger queue-remove">✗</button>`;
    } else {
      actionHtml = "—";
    }

    tr.innerHTML = `
      <td class="mono small">${posNum}</td>
      <td>${esc(item.channel)}</td>
      <td class="muted small">${typeLabel}</td>
      <td><span class="tag-${item.status}">${item.statusLabel}</span></td>
      <td class="muted small">${item.estimated}</td>
      <td>${progressHtml}</td>
      <td>${priorityHtml}</td>
      <td>${actionHtml}</td>
    `;

    // Cancel running
    const cancelBtn = tr.querySelector(".queue-cancel");
    if (cancelBtn) {
      cancelBtn.onclick = async () => {
        const res = await API.post("/api/cancel");
        flash($("runInfo"), res.cancelled ? "Cancelled." : "Nothing was running.");
        refreshStatus();
      };
    }

    // Move up
    const moveUpBtn = tr.querySelector(".queue-move-up");
    if (moveUpBtn) {
      moveUpBtn.onclick = async () => {
        const res = await API.post("/api/queue/move", { index: item.queueIndex, direction: "up" });
        if (res.ok) refreshStatus();
      };
    }

    // Move down
    const moveDownBtn = tr.querySelector(".queue-move-down");
    if (moveDownBtn) {
      moveDownBtn.onclick = async () => {
        const res = await API.post("/api/queue/move", { index: item.queueIndex, direction: "down" });
        if (res.ok) refreshStatus();
      };
    }

    // Bump to front
    const bumpBtn = tr.querySelector(".queue-bump");
    if (bumpBtn) {
      bumpBtn.onclick = async () => {
        const res = await API.post("/api/queue/bump", { index: item.queueIndex });
        if (res.ok) refreshStatus();
      };
    }

    // Remove from queue
    const removeBtn = tr.querySelector(".queue-remove");
    if (removeBtn) {
      removeBtn.onclick = async () => {
        const res = await API.post("/api/queue/remove", { index: item.queueIndex });
        if (res.ok) refreshStatus();
      };
    }

    rows.appendChild(tr);
  });
}

/* ============ RUN / STATUS ============ */
async function refreshStatus() {
  try {
    const s = await API.get("/api/status");
    ST = s;
    renderNotificationSettings(s.notifications);
    const notificationStatus = s.notifications || {};
    const enabledNotifications = Object.entries(notificationStatus)
      .filter(([, channel]) => channel.enabled && channel.configured)
      .map(([name]) => name);
    $("notificationSettingsStatus").textContent = enabledNotifications.length
      ? `Enabled alerts: ${enabledNotifications.join(", ")}.`
      : "No complete notification channel is enabled; critical failures will only appear in the Studio log.";
    const hasRunning = s.running;
    const hasQueue = s.queue && s.queue.length > 0;
    const hasPending = s.pending_uploads > 0;

    // Status pill
    if (isPaused) {
      $("statusPill").textContent = "paused";
      $("statusPill").className = "pill pill-paused";
    } else if (hasRunning) {
      $("statusPill").textContent = "running";
      $("statusPill").className = "pill pill-running";
    } else {
      $("statusPill").textContent = "idle";
      $("statusPill").className = "pill pill-idle";
    }

    // Run/Pause buttons
    if (isPaused) {
      $("globalRunBtn").classList.remove("hidden");
      $("globalPauseBtn").classList.add("hidden");
    } else if (hasRunning || hasQueue) {
      $("globalRunBtn").classList.add("hidden");
      $("globalPauseBtn").classList.remove("hidden");
    } else {
      $("globalRunBtn").classList.remove("hidden");
      $("globalPauseBtn").classList.add("hidden");
    }

    // Run info text
    const pendingInfo = hasPending ? ` · 📦 ${s.pending_uploads} video${s.pending_uploads > 1 ? 's' : ''} ready to upload` : '';
    if (hasRunning) {
      $("runInfo").textContent = `generating for ${s.running_channel}${hasQueue ? ` · ${s.queue.length} queued` : ""}${pendingInfo}`;
    } else if (hasPending) {
      $("runInfo").textContent = `📦 ${s.pending_uploads} video${s.pending_uploads > 1 ? 's' : ''} ready to upload`;
    } else {
      $("runInfo").textContent = "";
    }

    // Alert on failure
    if (s.last_upload_error) {
      $("alert").classList.remove("hidden");
      $("alert").textContent = `⚠ Upload remains pending: ${s.last_upload_error}. Check the affected channel and Studio log.`;
    } else if (s.last_outcome && s.last_outcome.startsWith("failed")) {
      $("alert").classList.remove("hidden");
      $("alert").textContent = `⚠ Last run had a problem: ${s.last_outcome} — details in the Studio log.`;
    } else {
      $("alert").classList.add("hidden");
    }

    // Channel select in settings
    const sel = $("runChannel"), cur = sel.value;
    sel.innerHTML = (s.channels || []).map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
    if (s.channels.some((c) => c.id === cur)) sel.value = cur;

    // Key provider select
    const kp = $("newKeyProvider"), kcur = kp.value;
    kp.innerHTML = Object.entries(s.providers || {}).map(([p, m]) =>
      `<option value="${p}">${esc(m.label)} — for ${m.uses.join(" & ")}</option>`).join("");
    if (kcur) kp.value = kcur;

    renderKeyList($("keyList"), s.keys || []);
    renderAi(s);
    renderChannels(s);
    renderLongVideoChannels(s);
    renderQuotaSummary(s);
    renderQueue(s);
    renderDrive(s);
    loadMetaSettings(s);
  } catch (e) {
    $("statusPill").textContent = "offline";
  }
}

async function refreshUsage() {
  try {
    const u = await API.get("/api/usage");
    $("uApi").textContent = u.api.requests_today;
    $("uApiSub").textContent = `${u.api.errors_today} errors · ${u.api.keys_total} key(s)`;
    $("uYt").textContent = u.youtube.uploads_today;
    const rows = $("uKeyRows");
    rows.innerHTML = "";
    Object.entries(u.api.per_key || {}).forEach(([k, d]) => {
      const li = document.createElement("li");
      li.innerHTML = `<span>${esc(k)}: <strong>${d.requests}</strong> requests` +
        (d.errors ? ` <span class="bad-text">${d.errors} errors</span>` : " ✓") +
        (d.last_error ? `<span class="muted small"> — ${esc(d.last_error)}</span>` : "") + "</span>";
      rows.appendChild(li);
    });
  } catch (e) { /* ignore */ }
}

/* ============ STATISTICS (merged into Usage section) ============ */
function renderStatistics(s) {
  const videos = s.videos || [];
  const channels = s.channels || [];
  const totalVideos = videos.length;
  const uploaded = videos.filter(v => v.uploaded).length;
  const pending = s.pending_uploads || 0;
  const activeChannels = channels.filter(c => c.enabled).length;
  const successRate = totalVideos > 0 ? Math.round((uploaded / totalVideos) * 100) : 0;

  // Merged usage section elements
  $("uVideosSub").textContent = `uploaded: ${uploaded}`;
  $("statPending").textContent = pending;
  $("statChannels").textContent = activeChannels;
  $("statChannelsSub").textContent = `${channels.length} total`;
  $("statSuccessRate").textContent = totalVideos > 0 ? `${successRate}%` : '—';
  $("statSuccessSub").textContent = `${uploaded}/${totalVideos}`;
}

async function refreshVideos() {
  try {
    const v = await API.get("/api/videos");
    $("uVideos").textContent = v.videos.length;
    // Update statistics with video data
    if (ST) {
      ST.videos = v.videos;
      renderStatistics(ST);
    }
    const rows = $("videoRows");
    rows.innerHTML = "";
    $("videoCount").textContent = `(${v.videos.length})`;
    $("videoEmpty").className = v.videos.length ? "hint hidden" : "hint";
    const ytChannels = (ST?.channels || []).filter((c) => c.connected);
    v.videos.forEach((x) => {
      const tr = document.createElement("tr");
      const safetyReview = x.safety_review || {};
      const safetyStatus = safetyReview.status || "not_checked";
      const safetyLabels = {
        passed: "✓ scan passed (images + video frames)",
        unsafe: "⚠ unsafe — upload blocked",
        blocked: "⚠ unsafe — upload blocked",
        not_checked: "? not checked — upload blocked",
        scan_error: "? scan error — upload blocked",
        repair_failed: "⚠ review required — upload blocked",
      };
      let status;
      let actionHtml = "<span class='muted'>—</span>";
      if (x.uploaded) {
        status = `<span class="tag-up">✓ <a href="https://youtu.be/${esc(x.youtube_id)}" target="_blank" rel="noopener">uploaded</a></span>` +
          (x.channel ? `<span class="muted small"> ${esc(x.channel)}</span>` : "");
      } else if (x.pending_upload) {
        status = `<span class="tag-ready">📦 Ready</span>`;
        actionHtml = `<button class="btn btn-small btn-primary video-upload-btn" data-date="${esc(x.date)}">Upload</button>`;
      } else {
        status = `<span class="${x.offline ? "tag-off" : "tag-pending"}">${x.offline ? "local" : "pending"}</span>`;
      }
      if (!x.uploaded) {
        status = `${status}<br><span class="muted small">Safety: ${esc(safetyLabels[safetyStatus] || safetyStatus)}</span>`;
      }
      if (!x.uploaded && x.safety_blocked) {
        const repairable = ["unsafe", "blocked", "repair_failed"].includes(safetyStatus);
        actionHtml = repairable
          ? `<button class="btn btn-small btn-primary video-safety-repair-btn" data-date="${esc(x.date)}">Replace &amp; rebuild</button>`
          : `<button class="btn btn-small video-safety-check-btn" data-date="${esc(x.date)}">Check safety</button>`;
      }
      const ytLink = x.youtube_url
        ? `<a href="${esc(x.youtube_url)}" target="_blank" rel="noopener" title="Watch on YouTube">▶ Watch</a>`
        : `<span class="muted">—</span>`;
      // Format time: upload time if uploaded, scheduled time if pending
      let timeStr = "—";
      if (x.uploaded && x.upload_time) {
        const d = new Date(x.upload_time);
        timeStr = d.toLocaleString(undefined, {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});
      } else if (x.pending_upload && x.scheduled_time) {
        const d = new Date(x.scheduled_time * 1000);
        timeStr = `⏱ ${d.toLocaleString(undefined, {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'})}`;
      }
      tr.innerHTML = `<td class="date">${esc(x.date.replace("_", " "))}${x.made_for ? `<span class="topic-cell">for ${esc(x.made_for)}</span>` : ""}</td>
        <td class="title-cell"><a href="/api/video/${encodeURIComponent(x.date)}" target="_blank" rel="noopener">${esc(x.title)}</a>
          <span class="topic-cell">${esc(x.topic)}${x.images ? ` · images: ${esc([...new Set(x.images)].join(", "))}` : ""}</span>
          ${x.safety_blocked ? `<span class="muted small">Held for visual-safety review: ${esc(safetyReview.error || "manual review required")}</span>` : ""}</td>
        <td class="num">${fmtDur(x.duration)}</td><td class="muted small">${timeStr}</td><td class="yt-link">${ytLink}</td><td>${status}</td><td>${actionHtml}</td>`;
      const safetyCheckBtn = tr.querySelector(".video-safety-check-btn");
      if (safetyCheckBtn) {
        safetyCheckBtn.onclick = async () => {
          safetyCheckBtn.disabled = true;
          safetyCheckBtn.textContent = "Checking…";
          try {
            const result = await API.post(`/api/videos/${encodeURIComponent(x.date)}/safety-check`, {});
            if (!result.ok) throw new Error(result.error || result.message || "Safety scan failed");
            flash($("runMsg"), result.message, 10000);
          } catch (error) {
            flash($("runMsg"), `✗ ${error.message}`, 12000);
          }
          setTimeout(() => refreshAll(), 500);
        };
      }
      const safetyRepairBtn = tr.querySelector(".video-safety-repair-btn");
      if (safetyRepairBtn) {
        safetyRepairBtn.onclick = async () => {
          if (!confirm("Replace the flagged scene images with neutral graphics and rebuild this same video?")) return;
          safetyRepairBtn.disabled = true;
          safetyRepairBtn.textContent = "Queueing repair…";
          try {
            const result = await API.post(`/api/videos/${encodeURIComponent(x.date)}/safety-repair`, {});
            if (!result.ok) throw new Error(result.error || "Could not queue the safety repair");
            flash($("runMsg"), result.message, 12000);
          } catch (error) {
            flash($("runMsg"), `✗ ${error.message}`, 12000);
          }
          setTimeout(() => refreshAll(), 1000);
        };
      }
      // Upload button handler
      const uploadBtn = tr.querySelector(".video-upload-btn");
      if (uploadBtn) {
        uploadBtn.onclick = async () => {
          const date = uploadBtn.dataset.date;
          uploadBtn.disabled = true;
          uploadBtn.textContent = "Uploading…";
          try {
            const res = await API.post(`/api/videos/${encodeURIComponent(date)}/upload`, { channel_id: "" });
            if (res.ok) {
              uploadBtn.textContent = "✓";
              uploadBtn.className = "btn btn-small";
            } else {
              uploadBtn.textContent = "✗";
              uploadBtn.className = "btn btn-small btn-danger";
            }
          } catch (e) {
            uploadBtn.textContent = "✗";
            uploadBtn.className = "btn btn-small btn-danger";
          }
          setTimeout(() => refreshAll(), 1500);
        };
      }
      rows.appendChild(tr);
    });
  } catch (e) { /* ignore */ }
}

async function refreshLogs() {
  try {
    const l = await API.get("/api/logs");
    const box = $("logBox");
    const text = l.logs.join("\n");
    if (text.length !== logLen) {
      const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
      box.textContent = text;
      if (atBottom) box.scrollTop = box.scrollHeight;
      logLen = text.length;
    }
  } catch (e) { /* ignore */ }
}

const diagnosticCommands = {
  status: "status",
  errors: "errors",
  safety: "safety",
  storage: "storage",
  all: "all",
};

async function runDiagnosticCommand(command) {
  const displayCommand = String(command ?? "").slice(0, 64);
  document.querySelectorAll("[data-diagnostic], #runDiagnosticCommand").forEach((item) => { item.disabled = true; });
  $("diagnosticCommand").textContent = `$ ${displayCommand || "(empty command)"}`;
  $("diagnosticOutput").textContent = "Running check...";
  $("diagnosticMessage").textContent = "";
  try {
    const result = await API.post("/api/diagnostics/command", { command });
    const help = result.help ? `\n${result.help}` : "";
    $("diagnosticOutput").textContent = result.ok
      ? result.output
      : `Command rejected: ${result.error || "unknown error"}${help}`;
  } catch (e) {
    $("diagnosticOutput").textContent = "Could not reach the Studio diagnostics endpoint.";
  } finally {
    document.querySelectorAll("[data-diagnostic], #runDiagnosticCommand").forEach((item) => { item.disabled = false; });
  }
}

document.querySelectorAll("[data-diagnostic]").forEach((button) => {
  button.addEventListener("click", () => runDiagnosticCommand(diagnosticCommands[button.dataset.diagnostic]));
});

$("diagnosticForm").addEventListener("submit", (event) => {
  event.preventDefault();
  runDiagnosticCommand($("diagnosticInput").value);
});


$("copyDiagnostic").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("diagnosticOutput").textContent);
    $("diagnosticMessage").textContent = "Output copied.";
  } catch (e) {
    $("diagnosticMessage").textContent = "Copy is unavailable in this browser context.";
  }
});

(async () => {
  try {
    const result = await API.get("/api/diagnostics/status");
    if (result.ok) {
      $("diagnosticsTerminal").classList.remove("hidden");
      $("diagnosticOutput").textContent = result.output;
    }
  } catch (e) { /* the endpoint may be waiting for a backend restart */ }
})();

/* ============ SETTINGS PANEL BUTTONS ============ */
$("generateBtn").onclick = async () => {
  const res = await API.post("/api/generate", { channel_id: $("runChannel").value });
  flash($("runMsg"), res.ok ? (res.queued ? "Queued — starts after the current video." : "Started — watch the Studio log.") : `✗ ${res.error}`);
  refreshStatus();
};
$("cancelBtn").onclick = async () => {
  if (!confirm("Stop the video being generated now (and clear the queue)?")) return;
  const res = await API.post("/api/cancel");
  flash($("runMsg"), res.cancelled ? "Cancelled." : "Nothing was running — queue cleared.");
  refreshStatus();
};
$("uploadBtn").onclick = async () => {
  const res = await API.post("/api/upload");
  flash($("runMsg"), `Uploaded ${res.uploaded} video(s) — see the log.`);
  refreshAll();
};

/* ============ GOOGLE DRIVE BACKUP ============ */
function renderDrive(s) {
  const connected = s?.drive_connected || false;
  const statusEl = $("driveStatus");
  const connectBtn = $("driveConnectBtn");
  const disconnectBtn = $("driveDisconnectBtn");
  if (connected) {
    statusEl.textContent = "✓ Google Drive connected — videos are backed up automatically";
    statusEl.className = "hint";
    connectBtn.classList.add("hidden");
    disconnectBtn.classList.remove("hidden");
  } else {
    statusEl.textContent = "Not connected — click below to connect your Google Drive";
    statusEl.className = "hint muted";
    connectBtn.classList.remove("hidden");
    disconnectBtn.classList.add("hidden");
  }
}
$("driveConnectBtn").onclick = async () => {
  const msgEl = $("driveMsg");
  // Pre-open popup before any async work
  const pop = window.open("", "_blank", "width=520,height=680");
  if (!pop) {
    msgEl.textContent = "Popup blocked — allow popups and try again.";
    return;
  }
  try {
    const res = await API.post("/api/drive/connect");
    if (!res.ok) {
      pop.close();
      msgEl.textContent = `✗ ${res.error || "Failed to start"}`;
      return;
    }
    pop.location.href = res.auth_url;
    pop.focus();
    msgEl.textContent = "Waiting for Google sign-in…";
    // Listen for postMessage from callback
    const onMsg = (ev) => {
      if (ev.data && ev.data.type === "drive-signin") {
        window.removeEventListener("message", onMsg);
        clearInterval(pollTimer);
        if (ev.data.ok) {
          msgEl.textContent = "✓ Google Drive connected!";
          refreshAll();
        } else {
          msgEl.textContent = `✗ ${ev.data.message || "Sign-in failed"}`;
        }
        setTimeout(() => { msgEl.textContent = ""; }, 5000);
      }
    };
    window.addEventListener("message", onMsg);
    // Listen for localStorage broadcast
    const onStorage = (ev) => {
      if (ev.key === "drive_oauth_callback") {
        try {
          const data = JSON.parse(ev.newValue);
          if (data.type === "drive-signin") {
            window.removeEventListener("storage", onStorage);
            clearInterval(pollTimer);
            if (data.ok) {
              msgEl.textContent = "✓ Google Drive connected!";
              refreshAll();
            } else {
              msgEl.textContent = `✗ ${data.message || "Sign-in failed"}`;
            }
            setTimeout(() => { msgEl.textContent = ""; }, 5000);
          }
        } catch (e) { /* ignore */ }
      }
    };
    window.addEventListener("storage", onStorage);
    // Polling fallback
    let pollCount = 0;
    const pollTimer = setInterval(async () => {
      pollCount++;
      if (pollCount > 60) {
        clearInterval(pollTimer);
        window.removeEventListener("message", onMsg);
        window.removeEventListener("storage", onStorage);
        msgEl.textContent = "Sign-in timed out — try again.";
        return;
      }
      try {
        const s = await API.get("/api/status");
        if (s.drive_connected) {
          clearInterval(pollTimer);
          window.removeEventListener("message", onMsg);
          window.removeEventListener("storage", onStorage);
          msgEl.textContent = "✓ Google Drive connected!";
          setTimeout(() => { msgEl.textContent = ""; }, 5000);
          refreshAll();
        }
      } catch (e) { /* ignore */ }
    }, 1000);
    // Check if popup closed
    if (pop) {
      const checkClosed = setInterval(() => {
        if (pop && pop.closed) {
          clearInterval(checkClosed);
          msgEl.textContent = "Window closed — checking connection…";
        }
      }, 500);
      setTimeout(() => clearInterval(checkClosed), 30000);
    }
  } catch (e) {
    pop.close();
    msgEl.textContent = `✗ ${e.message || "Error"}`;
  }
};
$("driveDisconnectBtn").onclick = async () => {
  if (!confirm("Disconnect Google Drive? Future videos will not be backed up.")) return;
  const res = await API.post("/api/drive/disconnect");
  if (res.ok) {
    flash($("driveMsg"), "✓ Google Drive disconnected");
    refreshAll();
  } else {
    flash($("driveMsg"), `✗ ${res.error || "Failed"}`);
  }
};

// ---------------------------------------------------------------- Meta settings
$("saveMetaSettings").onclick = async () => {
  const msgEl = $("metaSettingsMsg");
  const res = await API.post("/api/meta/settings", {
    meta_app_id: $("metaAppId").value,
    meta_app_secret: $("metaAppSecret").value,
  });
  flash(msgEl, res.ok ? "✓ Meta credentials saved" : `✗ ${res.error || "Failed"}`);
};

// Load Meta settings from status
function loadMetaSettings(s) {
  if (s && s.meta_app_id_set) {
    $("metaAppId").value = "***configured***";
    $("metaAppSecret").value = "";
  }
}

// Listen for Meta OAuth callback via postMessage / localStorage
window.addEventListener("message", (ev) => {
  if (ev.data && ev.data.type === "meta-signin") {
    refreshAll();
  }
});
window.addEventListener("storage", (ev) => {
  if (ev.key === "meta_oauth_callback") {
    refreshAll();
  }
});

/* ============ SOCIAL MEDIA PAGE ============ */

// Meta settings on Social Media page
$("smSaveMeta").onclick = async () => {
  const msgEl = $("smMetaMsg");
  const res = await API.post("/api/meta/settings", {
    meta_app_id: $("smMetaAppId").value,
    meta_app_secret: $("smMetaAppSecret").value,
  });
  flash(msgEl, res.ok ? "✓ Meta credentials saved" : `✗ ${res.error || "Failed"}`);
};

function loadSocialMediaSettings(s) {
  if (s && s.meta_app_id_set) {
    $("smMetaAppId").value = "***configured***";
    $("smMetaAppSecret").value = "***configured***";
    $("smMetaStatus").classList.remove("hidden");
  } else {
    $("smMetaAppId").value = "";
    $("smMetaAppSecret").value = "";
    $("smMetaStatus").classList.add("hidden");
  }
  if (s && s.tiktok_client_key_set) {
    $("tiktokKey").value = "***configured***";
    $("tiktokStatus").textContent = "✓ TikTok credentials configured";
  }
}

// ---------------------------------------------------------------- TikTok settings
$("saveTikTokSettings").onclick = async () => {
  const msgEl = $("tiktokStatus");
  const res = await API.post("/api/tiktok/settings", {
    tiktok_client_key: $("tiktokKey").value.trim(),
    tiktok_client_secret: $("tiktokSecret").value.trim(),
  });
  if (res.ok) {
    msgEl.textContent = "✓ TikTok credentials configured";
    $("tiktokKey").value = "***configured***";
    $("tiktokSecret").value = "";
  } else {
    msgEl.textContent = `✗ ${res.error}`;
  }
};

// Connect TikTok
$("smConnectTikTok").onclick = async () => {
  const res = await API.post("/api/social-media/connect", { platform: "tiktok" });
  if (res.ok && res.url) {
    const pop = window.open(res.url, 'tiktok-signin-' + Date.now(), 'width=520,height=680,menubar=no,toolbar=no,location=no');
    if (!pop || pop.closed) {
      flash($("smTikTokEmpty"), "Popup blocked");
      return;
    }
    let attempts = 0;
    const poll = setInterval(async () => {
      attempts++;
      try {
        const st = await API.get("/api/status");
        const tkAccounts = (st.social_media || {}).tiktok || [];
        if (tkAccounts.length > (status?.social_media?.tiktok?.length || 0)) {
          clearInterval(poll);
          pop.close();
          refreshAll();
        }
      } catch(e) {}
      if (pop && pop.closed) { clearInterval(poll); refreshAll(); }
      if (attempts >= 120) { clearInterval(poll); flash($("smTikTokEmpty"), "Timeout"); }
    }, 1000);
  } else {
    flash($("smTikTokEmpty"), res.error || "Failed to start connection");
  }
};

// Connect Instagram (disabled — Instagram product not available in this Meta app)
$("smConnectInstagram").onclick = async () => {
  flash($("smMetaMsg"), "Instagram posting is not available yet — the Instagram product is not enabled in your Meta app. Try connecting Facebook Pages instead.");
  return;
  const res = await API.post("/api/social-media/connect", { platform: "instagram" });
  if (res.ok && res.url) {
    const currentCount = (status?.social_media?.instagram || []).length;
    const pop = window.open(res.url, "meta-signin-" + Date.now(), "width=520,height=680,menubar=no,toolbar=no,location=no");
    if (!pop || pop.closed) {
      flash($("smInstagramEmpty"), "Popup blocked — please allow popups for this site.");
      return;
    }
    // Poll for a NEW account (count increased)
    const start = Date.now();
    const check = async () => {
      if (Date.now() - start > 120000) return;
      const st = await API.get("/api/status");
      const newCount = (st.social_media?.instagram || []).length;
      if (newCount > currentCount) {
        refreshAll();
        return;
      }
      setTimeout(check, 2000);
    };
    check();
  } else {
    flash($("smInstagramEmpty"), res.error || "Failed to start connection");
  }
};

// Connect Facebook (can add multiple pages)
$("smConnectFacebook").onclick = async () => {
  const res = await API.post("/api/social-media/connect", { platform: "facebook" });
  if (res.ok && res.url) {
    const currentCount = (status?.social_media?.facebook || []).length;
    const pop = window.open(res.url, "meta-signin-" + Date.now(), "width=520,height=680,menubar=no,toolbar=no,location=no");
    if (!pop || pop.closed) {
      flash($("smFacebookEmpty"), "Popup blocked — please allow popups for this site.");
      return;
    }
    // Poll for a NEW page (count increased)
    const start = Date.now();
    const check = async () => {
      if (Date.now() - start > 120000) return;
      const st = await API.get("/api/status");
      const newCount = (st.social_media?.facebook || []).length;
      if (newCount > currentCount) {
        refreshAll();
        return;
      }
      setTimeout(check, 2000);
    };
    check();
  } else {
    flash($("smFacebookEmpty"), res.error || "Failed to start connection");
  }
};

// Render social media accounts
function renderSocialMediaAccounts(s) {
  const sm = s?.social_media || {};
  
  // Instagram
  const igList = $("smInstagramList");
  const igEmpty = $("smInstagramEmpty");
  const igCount = $("smIgCount");
  const igAccounts = sm.instagram || [];
  if (igAccounts.length > 0) {
    igEmpty.classList.add("hidden");
    igCount.textContent = `(${igAccounts.length})`;
    igCount.classList.remove("hidden");
    igList.innerHTML = igAccounts.map((acc, i) => `
      <div class="channel-card" style="margin-bottom:0.5rem;">
        <div class="ch-head">
          <span class="ch-name">📸 ${esc(acc.name || "Instagram")} #${i+1}</span>
          <span class="tag-connected">Connected</span>
          <button class="btn btn-small btn-danger sm-disconnect" data-platform="instagram" data-account-id="${acc.id}">Disconnect</button>
        </div>
        <p class="muted small">${esc(acc.username || acc.id)}</p>
      </div>
    `).join("");
  } else {
    igEmpty.classList.remove("hidden");
    igCount.classList.add("hidden");
    igList.innerHTML = "";
  }

  // Facebook
  const fbList = $("smFacebookList");
  const fbEmpty = $("smFacebookEmpty");
  const fbCount = $("smFbCount");
  const fbAccounts = sm.facebook || [];
  if (fbAccounts.length > 0) {
    fbEmpty.classList.add("hidden");
    fbCount.textContent = `(${fbAccounts.length})`;
    fbCount.classList.remove("hidden");
    fbList.innerHTML = fbAccounts.map((acc, i) => `
      <div class="channel-card" style="margin-bottom:0.5rem;">
        <div class="ch-head">
          <span class="ch-name">👍 ${esc(acc.name || "Facebook Page")} #${i+1}</span>
          <span class="tag-connected">Connected</span>
          <button class="btn btn-small btn-danger sm-disconnect" data-platform="facebook" data-account-id="${acc.id}">Disconnect</button>
        </div>
        <p class="muted small">${esc(acc.page_id || acc.id)}</p>
      </div>
    `).join("");
  } else {
    fbEmpty.classList.remove("hidden");
    fbCount.classList.add("hidden");
    fbList.innerHTML = "";
  }

  // TikTok
  const tkList = $("smTikTokList");
  const tkEmpty = $("smTikTokEmpty");
  const tkCount = $("smTikTokCount");
  const tkAccounts = sm.tiktok || [];
  if (tkAccounts.length > 0) {
    tkEmpty.classList.add("hidden");
    tkCount.textContent = `(${tkAccounts.length})`;
    tkCount.classList.remove("hidden");
    tkList.innerHTML = tkAccounts.map((acc, i) => `
      <div class="channel-card" style="margin-bottom:0.5rem;">
        <div class="ch-head">
          <span class="ch-name">🎵 ${esc(acc.name || "TikTok")} #${i+1}</span>
          <span class="tag-connected">Connected</span>
          <button class="btn btn-small btn-danger sm-disconnect" data-platform="tiktok" data-account-id="${acc.id}">Disconnect</button>
        </div>
        <p class="muted small">${esc(acc.open_id || acc.id)}</p>
      </div>
    `).join("");
  } else {
    tkEmpty.classList.remove("hidden");
    tkCount.classList.add("hidden");
    tkList.innerHTML = "";
  }

  // Disconnect handlers
  [igList, fbList, tkList].forEach(list => {
    list.querySelectorAll(".sm-disconnect").forEach(btn => {
      btn.onclick = async () => {
        const platform = btn.dataset.platform;
        const accountId = btn.dataset.accountId;
        if (!confirm(`Disconnect this ${platform} account?`)) return;
        const res = await API.post("/api/social-media/disconnect", { platform, account_id: accountId });
        if (res.ok) refreshAll();
      };
    });
  });

  // Linking section
  renderSocialMediaLinking(s);
}

// Render linking section
function renderSocialMediaLinking(s) {
  const linkingList = $("smLinkingList");
  const linkingEmpty = $("smLinkingEmpty");
  const channels = s?.channels || [];
  const sm = s?.social_media || {};
  const igAccounts = sm.instagram || [];
  const fbAccounts = sm.facebook || [];

  const ytChannels = channels.filter(ch => ch.enabled && (ch.youtube_channel_id || ch.youtube_token));
  if (ytChannels.length === 0) {
    linkingEmpty.classList.remove("hidden");
    linkingList.innerHTML = "";
    return;
  }
  linkingEmpty.classList.add("hidden");

  linkingList.innerHTML = ytChannels.map(ch => {
    const linked = ch.social_media_links || {};
    const igLinked = linked.instagram || [];
    const fbLinked = linked.facebook || [];
    
    let igHtml = igAccounts.length > 0 ? `
      <div class="field" style="margin-top:0.3rem;">
        <label>Instagram:</label>
        ${igAccounts.map(acc => `
          <label class="check">
            <input type="checkbox" class="sm-link-check" data-channel-id="${ch.id}" data-platform="instagram" data-account-id="${acc.id}" ${igLinked.includes(acc.id) ? "checked" : ""}>
            ${esc(acc.name || acc.username)}
          </label>
        `).join("")}
      </div>
    ` : '<p class="muted small">No Instagram accounts connected</p>';

    let fbHtml = fbAccounts.length > 0 ? `
      <div class="field" style="margin-top:0.3rem;">
        <label>Facebook:</label>
        ${fbAccounts.map(acc => `
          <label class="check">
            <input type="checkbox" class="sm-link-check" data-channel-id="${ch.id}" data-platform="facebook" data-account-id="${acc.id}" ${fbLinked.includes(acc.id) ? "checked" : ""}>
            ${esc(acc.name || acc.page_id)}
          </label>
        `).join("")}
      </div>
    ` : '<p class="muted small">No Facebook Pages connected</p>';

    return `
      <div class="channel-card" style="margin-bottom:0.5rem;">
        <div class="ch-head">
          <span class="ch-name">${ch.type === "long_video" ? "🎬" : "📱"} ${esc(ch.name)}</span>
          <span class="muted small">${esc(ch.youtube_channel_name || ch.id)}</span>
        </div>
        ${igHtml}
        ${fbHtml}
        <button class="btn btn-small sm-save-links" data-channel-id="${ch.id}">Save links</button>
        <p class="hint small" style="margin-top:0.3rem;"></p>
      </div>
    `;
  }).join("");

  // Save link handlers
  linkingList.querySelectorAll(".sm-save-links").forEach(btn => {
    btn.onclick = async () => {
      const channelId = btn.dataset.channelId;
      const checks = btn.parentElement.querySelectorAll(".sm-link-check");
      const links = { instagram: [], facebook: [] };
      checks.forEach(c => {
        if (c.checked) {
          links[c.dataset.platform].push(c.dataset.accountId);
        }
      });
      const msgEl = btn.parentElement.querySelector("p.hint");
      const res = await API.post("/api/social-media/link", { channel_id: channelId, links });
      flash(msgEl, res.ok ? "✓ Links saved" : `✗ ${res.error || "Failed"}`);
      if (res.ok) refreshAll();
    };
  });
}

/* ============ PAGE NAVIGATION ============ */
function switchPage(pageName) {
  // Hide all pages
  document.querySelectorAll(".page").forEach(p => p.classList.remove("active"));
  // Show target page
  const target = document.getElementById(`page-${pageName}`);
  if (target) target.classList.add("active");
  // Update nav menu
  document.querySelectorAll(".nav-item").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.page === pageName);
  });
  // Save preference
  localStorage.setItem("aistudio_page", pageName);
  if (pageName === "charactervideo") setTimeout(refreshCharacterVideoPage, 0);
}
// Handle nav clicks
document.querySelectorAll(".nav-item").forEach(btn => {
  btn.onclick = () => switchPage(btn.dataset.page);
});
// Restore last page
const savedPage = localStorage.getItem("aistudio_page");
if (savedPage) switchPage(savedPage);

/* ============ POLLING LOOP ============ */
async function refreshAll() {
  await refreshStatus();
  await Promise.all([refreshUsage(), refreshVideos(), refreshLogs()]);
  renderSocialMediaAccounts(status);
  loadSocialMediaSettings(status);
}
async function loop() {
  await refreshAll();
  setTimeout(loop, 5000);
}

/* ============ THEME TOGGLE ============ */
function applyTheme(theme) {
  document.body.classList.toggle("light", theme === "light");
  const btn = $("themeToggle");
  if (btn) btn.textContent = theme === "light" ? "☀️ Theme" : "🌙 Theme";
  localStorage.setItem("aistudio_theme", theme);
}
// Load saved theme
const savedTheme = localStorage.getItem("aistudio_theme") || "dark";
applyTheme(savedTheme);
$("themeToggle").onclick = () => {
  const current = document.body.classList.contains("light") ? "light" : "dark";
  applyTheme(current === "light" ? "dark" : "light");
};

API.get("/api/setup").then((s) => { if (!s.setup_done) openWizard(); });
loop();

/* ---------------- music library ---------------- */
let musicSig = "";
function renderMusic(tracks) {
  const sig = JSON.stringify(tracks || []);
  if (sig === musicSig) return;
  musicSig = sig;
  const ul = $("musicList");
  ul.innerHTML = tracks.length ? "" : "<li class='empty'>No tracks — the generated ambient pad is used.</li>";
  tracks.forEach((t) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="mono">${esc(t)}</span>`;
    const del = document.createElement("button");
    del.className = "btn btn-small btn-danger"; del.textContent = "Remove";
    del.onclick = async () => {
      const r = await API.del(`/api/music/${encodeURIComponent(t)}`);
      renderMusic(r.tracks || []);
      refreshClipMusicTracks();
    };
    li.appendChild(del); ul.appendChild(li);
  });
}
$("musicUpload").onclick = async () => {
  const files = [...$("musicFile").files];
  if (!files.length) { flash($("musicMsg"), "Choose audio files first."); return; }
  for (const f of files) {
    $("musicMsg").textContent = `Uploading ${f.name}…`;
    const r = await fetch("/api/music", { method: "POST", headers: { "X-Filename": encodeURIComponent(f.name) }, body: f }).then(_json);
    if (!r.ok) { flash($("musicMsg"), `✗ ${f.name}: ${r.error}`, 8000); return; }
    renderMusic(r.tracks);
    refreshClipMusicTracks();
  }
  $("musicFile").value = "";
  flash($("musicMsg"), "✓ Uploaded");
};

/* ============ CLIPPING STORY ============ */

let clipChannelSig = "";
let clipMusicTracks = [];

function renderClipMusicOptions() {
  document.querySelectorAll(".clip-music-track").forEach((select) => {
    const selected = select.dataset.selected || select.value;
    select.innerHTML = `<option value="">No background music</option>${clipMusicTracks.map((track) =>
      `<option value="${esc(track)}">${esc(track)}</option>`).join("")}`;
    select.value = clipMusicTracks.includes(selected) ? selected : "";
    select.dataset.selected = select.value;
  });
}

async function refreshClipMusicTracks() {
  try {
    const response = await API.get("/api/music");
    clipMusicTracks = response.tracks || [];
    renderClipMusicOptions();
  } catch (error) {
    console.warn("Could not load music tracks for clipping:", error.message);
  }
}
refreshClipMusicTracks();

function renderClipChannels(s) {
  const clipChannels = (s.channels || []).filter(ch => ch.type === "clipping");
  const sig = JSON.stringify([
    clipChannels.map((c) => [c.id, c.name, c.enabled, c.clip_uploads_per_day, c.clip_duration,
      c.clip_sources, c.connected, c.youtube, c.fb_page_id, c.post_to_facebook, c.watermark_text,
      c.thumbnail_file, c.intro_file, c.outro_file, !!c.meta?.instagram?.connected, !!c.tiktok?.connected]),
    (s.social_media?.facebook || []).map((p) => [p.id, p.name]),
    (s.social_media?.tiktok || []).map((a) => [a.id, a.open_id, a.display_name]),
  ]);
  const box = $("clipChannelCards");
  if (!box) return;
  if (sig === clipChannelSig) {
    clipChannels.forEach((ch) => {
      const el = box.querySelector(`[data-cid="${ch.id}"] .ch-status`);
      if (el) el.textContent = channelStatusText(ch);
    });
    return;
  }
  clipChannelSig = sig;
  box.innerHTML = clipChannels.length ? "" : "<p class='hint'>No clipping channels yet — add one above.</p>";
  clipChannels.forEach((ch) => {
    const card = document.createElement("div");
    card.className = "ch-card";
    card.dataset.cid = ch.id;
    card.innerHTML = `
      <div class="ch-head">
        <input class="ch-name" type="text" value="${esc(ch.name)}" aria-label="Channel name">
        <label class="switch"><input type="checkbox" class="ch-enabled" ${ch.enabled ? "checked" : ""}> Auto-schedule</label>
      </div>
      <p class="ch-status hint">${esc(channelStatusText(ch))}</p>
      <div class="ch-grid">
        <div class="field"><label>Clips uploaded per day</label><select class="ch-daily">${Array.from({ length: 100 }, (_, i) => i + 1).map((n) => `<option value="${n}" ${Number(ch.clip_uploads_per_day || 5) === n ? "selected" : ""}>${n}</option>`).join("")}</select></div>
        <div class="field"><label>Default clip length (sec)</label>
          <select class="ch-clip-length">
            <option value="30" ${ch.clip_duration == 30 ? "selected" : ""}>30s</option>
            <option value="60" ${ch.clip_duration == 60 || !ch.clip_duration ? "selected" : ""}>60s</option>
            <option value="90" ${ch.clip_duration == 90 ? "selected" : ""}>90s</option>
            <option value="120" ${ch.clip_duration == 120 ? "selected" : ""}>120s</option>
          </select></div>
      </div>
      <details class="adv">
        <summary>Video editing</summary>
        <div class="field">
          <label>Watermark text</label>
          <input type="text" class="ch-watermark" value="${esc(ch.watermark_text || "")}" placeholder="e.g. My Channel Name">
          <p class="hint small">Text shown on the video. Leave empty for no watermark.</p>
        </div>
        <div class="field">
          <label>Custom thumbnail</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-thumb-input" accept="image/*" style="flex:1">
            <button class="btn ch-thumb-upload">Upload</button>
            <button class="btn btn-danger ch-thumb-del ${ch.thumbnail_file ? "" : "hidden"}">Remove</button>
            <span class="ch-thumb-status hint small">${ch.thumbnail_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">1280×720 recommended. Used when uploading to YouTube.</p>
        </div>
        <div class="field">
          <label>Intro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-intro-input" accept="video/*" style="flex:1">
            <button class="btn ch-intro-upload">Upload</button>
            <button class="btn btn-danger ch-intro-del ${ch.intro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-intro-status hint small">${ch.intro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played before each video (1–3 seconds).</p>
        </div>
        <div class="field">
          <label>Outro clip</label>
          <div class="row" style="gap:8px;align-items:center">
            <input type="file" class="ch-outro-input" accept="video/*" style="flex:1">
            <button class="btn ch-outro-upload">Upload</button>
            <button class="btn btn-danger ch-outro-del ${ch.outro_file ? "" : "hidden"}">Remove</button>
            <span class="ch-outro-status hint small">${ch.outro_file ? "✓ Uploaded" : "None"}</span>
          </div>
          <p class="hint small">Short MP4 clip played after each video (1–3 seconds).</p>
        </div>
        <button class="btn ch-save-watermark">Save watermark</button>
      </details>
      <details class="adv">
        <summary>Social media</summary>
        <p class="hint small">Choose the Facebook Page for this channel and connect the other available platforms.</p>
        <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
          <span class="muted small">Post to:</span>
          <button class="social-icon-btn ch-social-fb ${ch.fb_page_id ? "connected" : ""}" title="Select Facebook Page">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.fb_page_id ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2"><path d="M18 2h-3a5 5 0 0 0-5 5v3H7v4h3v8h4v-8h3l1-4h-4V7a1 1 0 0 1 1-1h3z"/></svg>
          </button>
          <select class="ch-fb-page" style="flex:1;min-width:120px;">
            <option value="">— Page —</option>
            ${(s.social_media?.facebook || []).map((p) => `<option value="${p.id}" ${ch.fb_page_id === p.id ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("")}
          </select>
          <button class="social-icon-btn ch-social-ig ${ch.meta?.instagram?.connected ? "connected" : ""}" title="Connect Instagram">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.meta?.instagram?.connected ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2"><rect x="2" y="2" width="20" height="20" rx="5" ry="5"/><path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z"/><line x1="17.5" y1="6.5" x2="17.51" y2="6.5"/></svg>
          </button>
          <button class="social-icon-btn ch-social-tt ${ch.tiktok?.connected ? "connected" : ""}" title="Connect TikTok">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="${ch.tiktok?.connected ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2"><path d="M9 12a4 4 0 1 0 4 4V4a5 5 0 0 0 5 5"/></svg>
          </button>
        </div>
      </details>
      <div class="ch-actions">
        <button class="btn btn-primary ch-save">Save</button>
        <button class="btn ch-gen">Generate</button>
        <button class="btn ch-dup">⧉ Duplicate</button>
        <button class="btn ch-connect">${ch.youtube ? (ch.connected ? "Re-sign in" : "Sign in") : "Connect YouTube"}</button>
        <button class="btn btn-danger ch-del">Delete</button>
      </div>
      <div class="clip-links-container">
        <div class="clip-links-header">
          <span class="muted small">📥 Video Links</span>
        </div>
        <button class="btn btn-small clip-add-video-btn">+ Add Video</button>
      </div>
      <p class="ch-msg hint"></p>`;
    const q = (sel) => card.querySelector(sel);
    const msg = q(".ch-msg");
    const fbPageSelect = q(".ch-fb-page");
    if (fbPageSelect) fbPageSelect.onchange = () => {
      q(".ch-social-fb")?.classList.toggle("connected", !!fbPageSelect.value);
    };
    const igBtn = q(".ch-social-ig");
    if (igBtn) {
      igBtn.onclick = async () => {
        try {
          const res = await API.post(`/api/channels/${ch.id}/meta/connect`);
          if (!res.ok) { flash(msg, res.error || "Failed"); return; }
          const pop = window.open(res.auth_url, `meta-signin-${Date.now()}`, "width=520,height=680,menubar=no,toolbar=no,location=no");
          if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
          let attempts = 0;
          const poll = setInterval(async () => {
            attempts++;
            try {
              const status = await API.get("/api/status");
              const channel = (status.channels || []).find((item) => item.id === ch.id);
              if (channel?.meta?.instagram?.connected) {
                clearInterval(poll);
                refreshAll();
              }
            } catch (e) {}
            if (pop.closed || attempts >= 120) clearInterval(poll);
            if (attempts >= 120) flash(msg, "Timeout");
          }, 1000);
        } catch (e) { flash(msg, `Error: ${e.message}`); }
      };
    }
    const ttBtn = q(".ch-social-tt");
    if (ttBtn) {
      ttBtn.onclick = async () => {
        const res = await API.post("/api/social-media/connect", { platform: "tiktok" });
        if (!res.ok) { flash(msg, res.error || "TikTok not configured"); return; }
        const pop = window.open(res.url, `tiktok-signin-${Date.now()}`, "width=520,height=680,menubar=no,toolbar=no,location=no");
        if (!pop || pop.closed) { flash(msg, "Popup blocked"); return; }
        let attempts = 0;
        const poll = setInterval(async () => {
          attempts++;
          try {
            const status = await API.get("/api/status");
            const accounts = status.social_media?.tiktok || [];
            if (accounts.length > (s.social_media?.tiktok || []).length) {
              clearInterval(poll);
              refreshAll();
            }
          } catch (e) {}
          if (pop.closed || attempts >= 120) clearInterval(poll);
          if (attempts >= 120) flash(msg, "Timeout");
        }, 1000);
      };
    }
    q(".ch-save").onclick = async () => {
      const clipSources = [...card.querySelectorAll(".clip-url-box")].map((linkBox) => ({
        id: linkBox.dataset.sourceId,
        url: linkBox.querySelector(".clip-url-input").value.trim(),
        source_file_id: linkBox.querySelector(".clip-url-input").value.trim()
          ? "" : (linkBox.dataset.sourceFileId || ""),
        source_file_name: linkBox.querySelector(".clip-url-input").value.trim()
          ? "" : (linkBox.dataset.sourceFileName || ""),
        num_clips: parseInt(linkBox.querySelector(".clip-count-input").value, 10) || 5,
        auto_reframe: linkBox.querySelector(".clip-auto-reframe").checked,
        voice_style: linkBox.querySelector(".clip-voice-style").value,
        music_track: linkBox.querySelector(".clip-music-track").value,
        transition_effect: linkBox.querySelector(".clip-transition-effect").value,
      }));
      const fbPageId = fbPageSelect?.value || "";
      const res = await API.post(`/api/channels/${ch.id}`, {
        name: q(".ch-name").value,
        enabled: q(".ch-enabled").checked,
        clip_uploads_per_day: parseInt(q(".ch-daily").value, 10) || 5,
        clip_duration: parseInt(q(".ch-clip-length").value, 10) || 60,
        clip_sources: clipSources,
        fb_page_id: fbPageId,
        post_to_facebook: !!fbPageId,
      });
      if (!res.ok) {
        flash(msg, `✗ ${res.error}`);
        return;
      }
      clipChannelSig = "";
      await refreshAll();
      const updatedCard = box.querySelector(`[data-cid="${ch.id}"]`);
      if (updatedCard) flash(updatedCard.querySelector(".ch-msg"), "✓ Saved; new source links will start processing in the clipping queue.");
    };
    q(".ch-gen").onclick = async () => {
      const res = await API.post("/api/clipping/generate", { channel_id: ch.id });
      if (res.ok) flash(msg, `✓ Queued ${res.queued} source link(s) in Clipping Story.`);
      else flash(msg, `✗ ${res.error}`);
      renderClipJobs();
    };
    q(".ch-dup").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}/duplicate`);
      flash(msg, res.ok ? `✓ Duplicated as "${res.name}"` : `✗ ${res.error}`);
      clipChannelSig = ""; refreshAll();
    };
    q(".ch-connect").onclick = async () => {
      const pop = window.open("", "_blank", "width=520,height=680");
      if (!pop) { flash(msg, "Popup blocked"); return; }
      const res = await API.post(`/api/channels/${ch.id}/connect`);
      if (!res.ok) { pop.close(); flash(msg, `✗ ${res.error}`); return; }
      pop.location.href = res.auth_url;
      pop.focus();
      oauthDialog(ch.id, res, msg, pop);
    };
    q(".ch-del").onclick = async () => {
      if (!confirm(`Delete channel "${ch.name}"?`)) return;
      await API.del(`/api/channels/${ch.id}`);
      clipChannelSig = ""; refreshAll();
    };
    q(".ch-save-watermark").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}/video-edit`, { watermark_text: q(".ch-watermark").value });
      flash(msg, res.ok ? "✓ Watermark saved" : `✗ ${res.error}`);
      if (res.ok) { clipChannelSig = ""; refreshStatus(); }
    };
    const uploadAsset = async (type, inputEl, uploadBtn, delBtn, statusEl) => {
      const file = inputEl.files[0];
      if (!file) { flash(msg, "Pick a file first."); return; }
      uploadBtn.disabled = true;
      uploadBtn.textContent = "Uploading…";
      try {
        const formData = new FormData();
        formData.append("type", type);
        formData.append("file", file);
        const res = await API.postForm(`/api/channels/${ch.id}/upload-asset`, formData);
        if (res.ok) {
          delBtn.classList.remove("hidden");
          statusEl.textContent = "✓ Uploaded";
          flash(msg, `✓ ${type} uploaded`);
          clipChannelSig = "";
        } else flash(msg, `✗ ${res.error}`);
      } finally {
        uploadBtn.disabled = false;
        uploadBtn.textContent = "Upload";
      }
    };
    const deleteAsset = async (type, delBtn, statusEl) => {
      if (!confirm(`Remove the ${type}?`)) return;
      const res = await API.del(`/api/channels/${ch.id}/asset/${type}`);
      if (res.ok) {
        delBtn.classList.add("hidden");
        statusEl.textContent = "None";
        flash(msg, `✓ ${type} removed`);
        clipChannelSig = "";
        refreshStatus();
      } else flash(msg, `✗ ${res.error}`);
    };
    q(".ch-thumb-upload").onclick = () => uploadAsset("thumbnail", q(".ch-thumb-input"), q(".ch-thumb-upload"), q(".ch-thumb-del"), q(".ch-thumb-status"));
    q(".ch-thumb-del").onclick = () => deleteAsset("thumbnail", q(".ch-thumb-del"), q(".ch-thumb-status"));
    q(".ch-intro-upload").onclick = () => uploadAsset("intro", q(".ch-intro-input"), q(".ch-intro-upload"), q(".ch-intro-del"), q(".ch-intro-status"));
    q(".ch-intro-del").onclick = () => deleteAsset("intro", q(".ch-intro-del"), q(".ch-intro-status"));
    q(".ch-outro-upload").onclick = () => uploadAsset("outro", q(".ch-outro-input"), q(".ch-outro-upload"), q(".ch-outro-del"), q(".ch-outro-status"));
    q(".ch-outro-del").onclick = () => deleteAsset("outro", q(".ch-outro-del"), q(".ch-outro-status"));
    // Persisted source links belong to the clipping channel, not the regular video queue.
    const clipLinksContainer = q(".clip-links-container");
    if (clipLinksContainer) {
      const addVideoBtn = q(".clip-add-video-btn");
      if (addVideoBtn) {
        addVideoBtn.onclick = () => {
          const linkBox = createClipBox(ch.id);
          clipLinksContainer.insertBefore(linkBox, addVideoBtn);
        };
      }
      const savedSources = Array.isArray(ch.clip_sources) ? ch.clip_sources : [];
      (savedSources.length ? savedSources : [{}]).forEach((source) => {
        const linkBox = createClipBox(ch.id, source, ch.clip_duration);
        clipLinksContainer.insertBefore(linkBox, addVideoBtn);
      });
    }
    box.appendChild(card);
  });
}

// Add clipping channel button
$("addClipChannel").onclick = async () => {
  const name = $("newClipChannelName").value.trim();
  if (!name) { flash($("clipChannelMsg"), "Type a channel name first."); return; }
  const youtube = true;
  const pop = window.open("", "_blank", "width=520,height=680");
  if (!pop) { flash($("clipChannelMsg"), "Popup blocked — allow popups and try again."); return; }
  const res = await API.post("/api/channels", { name, youtube, is_clipping: true });
  if (!res.ok) { if (pop) pop.close(); flash($("clipChannelMsg"), `✗ ${res.error}`, 10000); return; }
  $("newClipChannelName").value = "";
  clipChannelSig = "";
  pop.location.href = res.auth_url;
  pop.focus();
  oauthDialog(res.id, res, $("clipChannelMsg"), pop);
  refreshAll();
};

// Clipping Story — simplified per-box URL system
let clipBoxCounter = 0;

async function uploadClipSourceFile(box, file) {
  const channelId = box.dataset.channelId || "";
  const sourceId = box.dataset.sourceId || "";
  const status = box.querySelector(".clip-source-file-status");
  let uploadId = "";
  try {
    const start = await API.post("/api/clipping/source-upload/start", {
      channel_id: channelId,
      source_id: sourceId,
      filename: file.name,
      size: file.size,
    });
    if (!start.ok) throw new Error(start.error || "Could not start source upload");
    uploadId = start.upload_id;

    for (let index = 0; index < start.chunk_count; index++) {
      const offset = index * start.chunk_size;
      const chunk = file.slice(offset, Math.min(file.size, offset + start.chunk_size));
      const form = new FormData();
      form.append("file", chunk, file.name);
      const response = await API.postForm(
        `/api/clipping/source-upload/${encodeURIComponent(uploadId)}/chunk/${index}`,
        form,
      );
      if (!response.ok) throw new Error(response.error || `Upload chunk ${index + 1} failed`);
      status.textContent = `Uploading ${Math.round(((index + 1) / start.chunk_count) * 100)}%`;
    }

    const result = await API.post(
      `/api/clipping/source-upload/${encodeURIComponent(uploadId)}/complete`, {},
    );
    if (!result.ok) throw new Error(result.error || "Could not finish source upload");
    box.dataset.sourceFileId = result.source_file_id;
    box.dataset.sourceFileName = result.filename || file.name;
    box.querySelector(".clip-url-input").value = "";
    box.querySelector(".clip-source-file").value = "";
    box.querySelector(".clip-remove-source-btn").classList.remove("hidden");
    status.textContent = `✓ Uploaded: ${result.filename || file.name}`;
    return result.source_file_id;
  } catch (error) {
    if (uploadId) {
      try { await API.del(`/api/clipping/source-upload/${encodeURIComponent(uploadId)}`); } catch (_) {}
    }
    throw error;
  }
}

function createClipBox(channelId, source = {}, defaultDuration = 60) {
  clipBoxCounter++;
  const box = document.createElement("div");
  box.className = "clip-url-box";
  if (channelId) box.dataset.channelId = channelId;
  box.dataset.sourceId = source.id || `clip-source-${Date.now()}-${clipBoxCounter}`;
  box.dataset.sourceFileId = source.source_file_id || "";
  box.dataset.sourceFileName = source.source_file_name || "";

  box.innerHTML = `
    <div class="clip-url-box-header">
      <span class="box-num">Link #${clipBoxCounter}</span>
      <button class="btn btn-small clip-remove-btn" title="Remove">✕</button>
    </div>
    <div class="clip-source-upload">
      <label>Source video file (recommended)</label>
      <div class="row">
        <input type="file" class="clip-source-file" accept="video/*,.mp4,.m4v,.mov,.mkv,.webm,.avi,.mpeg,.mpg">
        <button class="btn btn-small btn-ghost clip-remove-source-btn ${source.source_file_id ? "" : "hidden"}">Remove saved file</button>
      </div>
      <span class="clip-source-file-status hint small">${source.source_file_id ? `Saved: ${esc(source.source_file_name || "source video")}` : "Choose a video you own or have permission to clip, then click Clip now."}</span>
    </div>
    <details class="clip-url-fallback" ${source.url ? "open" : ""}>
      <summary>Use a public video URL instead (may be blocked)</summary>
      <div class="field">
        <label>Direct video URL</label>
        <input type="url" class="clip-url-input" value="${esc(source.url || "")}" placeholder="Directly downloadable video URL">
      </div>
    </details>
    <div class="clip-url-box-grid">
      <div class="field">
        <label>Clips to extract</label>
        <input type="number" min="1" max="20" value="${Number(source.num_clips || 5)}" class="clip-count-input">
      </div>
      <div class="field">
        <label>Framing</label>
        <label class="check"><input type="checkbox" class="clip-auto-reframe" ${source.auto_reframe === true || !Object.prototype.hasOwnProperty.call(source, "auto_reframe") ? "checked" : ""}> Auto-frame face</label>
      </div>
      <div class="field">
        <label>Voice treatment</label>
        <select class="clip-voice-style">
          <option value="original" ${source.voice_style === "clear" || source.voice_style === "warm" || source.voice_style === "deeper" ? "" : "selected"}>Original</option>
          <option value="clear" ${source.voice_style === "clear" ? "selected" : ""}>Clear speech</option>
          <option value="warm" ${source.voice_style === "warm" ? "selected" : ""}>Warm</option>
          <option value="deeper" ${source.voice_style === "deeper" ? "selected" : ""}>Slightly deeper</option>
        </select>
      </div>
      <div class="field">
        <label>Background music</label>
        <select class="clip-music-track" data-selected="${esc(source.music_track || "")}">
          <option value="">No background music</option>
          ${clipMusicTracks.map((track) => `<option value="${esc(track)}" ${source.music_track === track ? "selected" : ""}>${esc(track)}</option>`).join("")}
        </select>
        <span class="hint small">Upload royalty-free tracks in Settings → AI providers → My music tracks.</span>
      </div>
      <div class="field">
        <label>Transition effect</label>
        <select class="clip-transition-effect">
          <option value="none" ${source.transition_effect && source.transition_effect !== "none" ? "" : "selected"}>None</option>
          <option value="fade" ${source.transition_effect === "fade" ? "selected" : ""}>Cinematic fade in/out</option>
          <option value="flash" ${source.transition_effect === "flash" ? "selected" : ""}>White flash in/out</option>
        </select>
      </div>
    </div>
    <div class="clip-url-box-actions">
      <button class="btn btn-primary btn-small clip-start-btn">🎬 Clip</button>
    </div>
    <p class="clip-url-box-msg"></p>
  `;

  const musicSelect = box.querySelector(".clip-music-track");
  musicSelect.onchange = () => { musicSelect.dataset.selected = musicSelect.value; };

  const clipBtn = box.querySelector(".clip-start-btn");
  clipBtn.onclick = async () => {
    const url = box.querySelector(".clip-url-input").value.trim();
    const file = box.querySelector(".clip-source-file").files?.[0];
    let sourceFileId = url ? "" : (box.dataset.sourceFileId || "");
    if (!url && !file && !sourceFileId) {
      showBoxMsg(box, "Choose a source video file, or expand the URL option.", "err");
      return;
    }
    const numClips = parseInt(box.querySelector(".clip-count-input").value) || 5;
    const channelId = box.dataset.channelId || "";
    const channelCard = box.closest(".ch-card");
    const clipDuration = parseInt(channelCard?.querySelector(".ch-clip-length")?.value, 10) || defaultDuration || 60;

    clipBtn.disabled = true;
    clipBtn.textContent = file ? "⏳ Uploading..." : "⏳ Queuing...";
    showBoxMsg(box, file
      ? "Uploading the video and starting clipping… keep this page open."
      : "Adding this source to the separate clipping queue...");

    try {
      if (file) {
        showBoxMsg(box, "Uploading source video…");
        sourceFileId = await uploadClipSourceFile(box, file);
      }
      const payload = {
        num_clips: numClips, clip_duration: clipDuration,
        channel_id: channelId, source_id: box.dataset.sourceId, upload_mode: "schedule",
        auto_reframe: box.querySelector(".clip-auto-reframe").checked,
        voice_style: box.querySelector(".clip-voice-style").value,
        music_track: box.querySelector(".clip-music-track").value,
        transition_effect: box.querySelector(".clip-transition-effect").value,
      };
      if (sourceFileId) payload.source_file_id = sourceFileId;
      else payload.urls = [url];
      const res = await API.post("/api/clipping/start", payload);
      if (res.ok) {
        showBoxMsg(box, res.existing
          ? "⏳ This source is already queued or processing. See Live Clipping Progress."
          : `✓ Queued immediately. Up to ${numClips} clips will be prepared before their upload slots.`, "ok");
        renderClipJobs();
        renderClipQueue();
      } else {
        showBoxMsg(box, `✗ ${res.error || "Failed"}`, "err");
      }
    } catch (e) {
      showBoxMsg(box, `✗ ${e.message}`, "err");
    }
    clipBtn.disabled = false;
    clipBtn.textContent = "🎬 Clip now";
  };

  const removeSourceBtn = box.querySelector(".clip-remove-source-btn");
  removeSourceBtn.onclick = async () => {
    const sourceFileId = box.dataset.sourceFileId;
    if (!sourceFileId || !confirm("Remove this uploaded source file from the server?")) return;
    removeSourceBtn.disabled = true;
    try {
      const response = await API.del(`/api/clipping/sources/${encodeURIComponent(sourceFileId)}`);
      if (!response.ok) throw new Error(response.error || "Could not remove source file");
      box.dataset.sourceFileId = "";
      box.dataset.sourceFileName = "";
      box.querySelector(".clip-source-file-status").textContent = "No uploaded source file.";
      removeSourceBtn.classList.add("hidden");
      showBoxMsg(box, "✓ Uploaded source removed.", "ok");
    } catch (error) {
      showBoxMsg(box, `✗ ${error.message}`, "err");
    } finally {
      removeSourceBtn.disabled = false;
    }
  };

  const urlInput = box.querySelector(".clip-url-input");
  urlInput.oninput = () => {
    if (urlInput.value.trim() && box.dataset.sourceFileId) {
      box.querySelector(".clip-source-file-status").textContent = "The URL is used unless you choose a new source file.";
    }
  };

  const removeBtn = box.querySelector(".clip-remove-btn");
  if (removeBtn) removeBtn.onclick = () => box.remove();

  return box;
}

function showBoxMsg(box, msg, type) {
  const el = box.querySelector(".clip-url-box-msg");
  el.textContent = msg;
  el.className = "clip-url-box-msg" + (type ? ` ${type}` : "");
}

async function renderClipCookies() {
  const status = $("clipCookiesStatus");
  const removeButton = $("removeClipCookies");
  if (!status) return;
  try {
    const response = await API.get("/api/clipping/cookies");
    status.textContent = response.configured
      ? "✓ YouTube cookies are saved for clipping URL downloads."
      : "No cookies saved. Source-file upload remains available.";
    if (removeButton) removeButton.disabled = !response.configured;
  } catch (error) {
    status.textContent = `Could not check cookie status: ${error.message}`;
  }
}

const uploadClipCookiesButton = $("uploadClipCookies");
if (uploadClipCookiesButton) uploadClipCookiesButton.onclick = async () => {
  const input = $("clipCookiesFile");
  const status = $("clipCookiesStatus");
  const file = input?.files?.[0];
  if (!file) {
    if (status) status.textContent = "Choose your Netscape-format cookies.txt file first.";
    return;
  }
  const form = new FormData();
  form.append("file", file);
  uploadClipCookiesButton.disabled = true;
  try {
    const response = await API.postForm("/api/clipping/cookies", form);
    if (status) status.textContent = response.ok
      ? `✓ ${response.message}`
      : `✗ ${response.error || "Upload failed"}`;
    if (response.ok && input) input.value = "";
    await renderClipCookies();
  } catch (error) {
    if (status) status.textContent = `✗ ${error.message}`;
  } finally {
    uploadClipCookiesButton.disabled = false;
  }
};

const removeClipCookiesButton = $("removeClipCookies");
if (removeClipCookiesButton) removeClipCookiesButton.onclick = async () => {
  if (!confirm("Remove the saved YouTube cookies used by Clipping Story?")) return;
  const status = $("clipCookiesStatus");
  removeClipCookiesButton.disabled = true;
  try {
    const response = await API.del("/api/clipping/cookies");
    if (status) status.textContent = response.ok
      ? `✓ ${response.message}`
      : `✗ ${response.error || "Remove failed"}`;
    await renderClipCookies();
  } catch (error) {
    if (status) status.textContent = `✗ ${error.message}`;
    removeClipCookiesButton.disabled = false;
  }
};

// Render active clip jobs
function renderClipJobs() {
  const list = $("clipJobList");
  const empty = $("clipJobEmpty");
  if (!list) return;

  API.get("/api/clipping/jobs").then(r => {
    const jobs = r.jobs || [];
    const active = jobs.filter(j => !["done", "error"].includes(j.status));
    const recent = jobs.filter(j => ["done", "error"].includes(j.status)).slice(0, 3);
    const show = [...active, ...recent].slice(0, 8);

    if (show.length === 0) {
      list.innerHTML = "";
      empty.style.display = "";
      return;
    }
    empty.style.display = "none";

    list.innerHTML = show.map(j => {
      const statusIcon = j.status === "done" ? "✅" : j.status === "error" ? "❌" : "⏳";
      const urlCount = (j.urls || []).length || (j.url ? 1 : 0);
      const sourceLabel = (j.source_labels || [])[0] || j.url || (j.urls && j.urls[0]) || "";
      const urlShort = String(sourceLabel).replace(/https?:\/\//, "").substring(0, 60);
      const clips = j.clips ? j.clips.length : 0;
      const pct = Math.max(0, Math.min(100, Number(j.progress_percent) || 0));
      const stageLabels = {
        queued: "Waiting in clipping queue",
        starting: "Starting",
        downloading: "Downloading source video",
        downloaded: "Download complete",
        transcribing: "Transcribing audio",
        transcribed: "Transcription complete",
        analyzing: "Finding highlights",
        analyzed: "Highlights found",
        clipping: "Creating clips",
        done: "Complete",
        error: "Failed",
      };
      const stage = stageLabels[j.progress_stage || j.status] || j.status;
      const queueDetail = j.queue_position ? `Queue position ${j.queue_position}` : "";
      const videoProgress = j.video_count > 1
        ? `Video ${j.video_index || 1} of ${j.video_count}`
        : "";
      const clipProgress = j.clip_total
        ? `Clip ${j.clip_current} of ${j.clip_total}`
        : "";
      const detail = [queueDetail, videoProgress, clipProgress].filter(Boolean).join(" · ");
      return `
        <div class="card clip-job-card" style="padding:0.75rem;margin-bottom:0.5rem;">
          <div class="clip-job-heading">
            <strong>${statusIcon} ${esc(stage)}${detail ? ` · ${esc(detail)}` : ""}</strong>
            <span class="muted small">${pct}%</span>
          </div>
          <div class="progress-bar clip-job-progress" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100">
            <div class="progress-bar-fill" style="width:${pct}%"></div>
          </div>
          <p class="clip-job-message">${esc(j.message || j.status)}</p>
          <p class="muted small">${urlCount} video(s) · ${clips} clips created · ${esc(urlShort)} · Target: ${j.num_clips} clips/video at ${j.clip_duration}s</p>
          ${j.status === "error" ? `<button class="btn btn-small clip-job-retry" data-job-id="${esc(j.id)}">↻ Restart</button>` : ""}
        </div>
      `;
    }).join("");
    list.querySelectorAll(".clip-job-retry").forEach((button) => {
      button.onclick = async () => {
        button.disabled = true;
        button.textContent = "Restarting…";
        try {
          const response = await API.post(
            `/api/clipping/jobs/${encodeURIComponent(button.dataset.jobId)}/retry`, {},
          );
          if (!response.ok) {
            button.disabled = false;
            button.textContent = "↻ Restart";
            button.title = response.error || "Could not restart this clipping job";
            return;
          }
          renderClipJobs();
          renderClipQueue();
        } catch (error) {
          button.disabled = false;
          button.textContent = "↻ Restart";
          button.title = error.message || "Could not restart this clipping job";
        }
      };
    });
  });
}

const clipUploadsInProgress = new Set();
const clipUploadErrors = new Map();

function renderClipQueue() {
  const queueList = $("clipQueueList");
  const queueEmpty = $("clipQueueEmpty");
  const uploadList = $("clipUploadQueue");
  const uploadEmpty = $("clipUploadQueueEmpty");
  if (!queueList || !uploadList) return;
  API.get("/api/clipping/queue").then((response) => {
    const generation = response.generation || [];
    queueList.innerHTML = generation.map((job, index) => `
      <div class="clip-queue-row">
        <strong>#${index + 1} · ${esc(job.status || "queued")}</strong>
        <span>${esc(job.name || job.channel_id || "Clipping job")}</span>
        <span class="muted small">${esc((job.source_labels || [])[0] || job.url || (job.urls || [""])[0] || "")}</span>
        <span>${Number(job.num_clips || 0)} clips requested</span>
      </div>`).join("");
    if (queueEmpty) queueEmpty.style.display = generation.length ? "none" : "";

    const uploads = response.uploads || [];
    uploadList.innerHTML = uploads.map((item) => {
      const uploading = clipUploadsInProgress.has(item.clip_path);
      const error = clipUploadErrors.get(item.clip_path) || item.last_error || "";
      return `
        <div class="clip-queue-row">
          <strong>${esc(item.title || "Clip")}</strong>
          <span>${esc(item.channel_name || "Clipping channel")}</span>
          <span>${item.retry_after > Date.now() / 1000 ? "Retrying later" : `Upload: ${new Date(item.upload_at * 1000).toLocaleString()}`}</span>
          <button class="btn btn-small clip-upload-now" data-path="${esc(item.clip_path)}" ${uploading ? "disabled" : ""}>${uploading ? "Uploading…" : "Upload now"}</button>
          <span class="clip-upload-status small ${error ? "bad-text" : ""}" aria-live="polite">${uploading ? "Uploading to YouTube…" : esc(error)}</span>
        </div>`;
    }).join("");
    if (uploadEmpty) uploadEmpty.style.display = uploads.length ? "none" : "";
    uploadList.querySelectorAll(".clip-upload-now").forEach((button) => {
      button.onclick = () => uploadClipNow(button.dataset.path, button);
    });
  }).catch((error) => {
    if (queueEmpty) { queueEmpty.style.display = ""; queueEmpty.textContent = `Clipping queue unavailable: ${error.message}`; }
  });
}

function renderClipLogs() {
  const list = $("clipLogList");
  const empty = $("clipLogEmpty");
  if (!list) return;
  API.get("/api/clipping/logs").then((response) => {
    const logs = (response.logs || []).slice(-100).reverse();
    list.innerHTML = logs.map((entry) => `
      <div class="clip-log-row">
        <time>${new Date(entry.time * 1000).toLocaleTimeString()}</time>
        <span>${esc(entry.message || "")}</span>
      </div>`).join("");
    if (empty) empty.style.display = logs.length ? "none" : "";
  }).catch((error) => {
    if (empty) { empty.style.display = ""; empty.textContent = `Clipping log unavailable: ${error.message}`; }
  });
}

// Render completed clips
function renderClipVideos() {
  const rows = $("clipVideoRows");
  const empty = $("clipVideoEmpty");
  const count = $("clipVideoCount");
  if (!rows) return;

  API.get("/api/clipping/clips").then(r => {
    const clips = r.clips || [];
    if (clips.length === 0) {
      rows.innerHTML = "";
      empty.style.display = "";
      count.textContent = "";
      return;
    }
    empty.style.display = "none";
    count.textContent = `(${clips.length})`;

    rows.innerHTML = clips.map(c => {
      const date = new Date(c.created_at * 1000).toLocaleDateString();
      const duration = Math.round(c.end - c.start);
      const source = (c.source_url || "").replace(/https?:\/\//, "").substring(0, 40);
      const uploading = clipUploadsInProgress.has(c.path);
      const uploadError = clipUploadErrors.get(c.path) || "";
      const uploaded = c.uploaded ? "✅ Uploaded" : (c.scheduled_time ? "⏱ Scheduled" : "📦 Ready");
      const scheduleTime = c.scheduled_time
        ? new Date(c.scheduled_time * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})
        : "—";
      const actionBtn = c.uploaded
        ? (c.youtube_url ? `<a href="${esc(c.youtube_url)}" target="_blank" class="btn btn-small">▶</a>` : "✅")
        : `<button class="btn btn-small clip-video-upload" data-path="${esc(c.path)}" ${uploading ? "disabled" : ""}>${uploading ? "Uploading…" : "⬆ Upload"}</button><span class="clip-upload-status small ${uploadError ? "bad-text" : ""}" aria-live="polite">${uploading ? "Uploading to YouTube…" : esc(uploadError)}</span>`;
      return `
        <tr>
          <td>${date}</td>
          <td>${esc(c.title || "Clip")}</td>
          <td>${duration}s</td>
          <td class="muted small">${esc(source)}</td>
          <td>${c.scheduled_time ? scheduleTime : "—"}</td>
          <td>${uploaded}</td>
          <td>${actionBtn}</td>
        </tr>
      `;
    }).join("");
    rows.querySelectorAll(".clip-video-upload").forEach((button) => {
      button.onclick = () => uploadClipNow(button.dataset.path, button);
    });
  });
}

// Upload a clip now
async function uploadClipNow(clipPath, button = null) {
  if (!clipPath || clipUploadsInProgress.has(clipPath)) return;
  clipUploadsInProgress.add(clipPath);
  clipUploadErrors.delete(clipPath);
  const rowStatus = button?.closest(".clip-queue-row, tr")?.querySelector(".clip-upload-status");
  const scheduleStatus = $("clipUploadMsg");
  const originalText = button?.textContent || "⬆ Upload";
  if (button) {
    button.disabled = true;
    button.textContent = "Uploading…";
  }
  if (rowStatus) rowStatus.textContent = "Uploading to YouTube…";
  if (scheduleStatus) flash(scheduleStatus, "Uploading clip to YouTube…", 0);

  try {
    const res = await API.post("/api/clipping/upload", { clip_path: clipPath });
    if (!res.ok) throw new Error(res.error || "Upload failed");
    clipUploadErrors.delete(clipPath);
    if (rowStatus) rowStatus.textContent = "✓ Uploaded";
    if (scheduleStatus) flash(scheduleStatus, "✓ Clip uploaded successfully.");
  } catch (error) {
    const message = error.message || "Upload failed";
    clipUploadErrors.set(clipPath, message);
    if (rowStatus) rowStatus.textContent = `✗ ${message}`;
    if (scheduleStatus) flash(scheduleStatus, `✗ ${message}`, 0);
  } finally {
    clipUploadsInProgress.delete(clipPath);
    if (button?.isConnected) {
      button.disabled = false;
      button.textContent = originalText;
      button.title = clipUploadErrors.get(clipPath) || "";
    }
    refreshStatus();
    renderClipQueue();
    renderClipVideos();
  }
}

// Add to polling loop
const _origRefreshAll = refreshAll;
refreshAll = async () => {
  await _origRefreshAll();
  renderClipChannels(ST);
  renderClipCookies();
  renderClipJobs();
  renderClipQueue();
  renderClipLogs();
  renderClipVideos();
  if ($("page-charactervideo")?.classList.contains("active")) refreshCharacterVideoPage();
};

/* ============ INDEPENDENT CHARACTER VIDEO PROFILES ============ */
let characterVideoData = null;
let characterVideoBusy = false;
let characterVideoJobSignature = "";
let characterVideoColabSettings = null;

function updateColabNotebookLink(url) {
  const download = $("cvDownloadColabNotebook");
  const launch = $("cvLaunchColab");
  download?.setAttribute("aria-disabled", url ? "false" : "true");
  launch?.setAttribute("aria-disabled", url ? "false" : "true");
  if (!launch) return;
  if (!url) {
    launch.href = "#";
    return;
  }
  const notebookUrl = new URL("/colab/character_video_lipsync.ipynb", url).toString();
  const colabUrl = new URL("https://colab.research.google.com/notebook");
  colabUrl.searchParams.set("url", notebookUrl);
  launch.href = colabUrl.toString();
}

function updateColabRuntimeUI(data = {}) {
  const connected = data.google_connected === true;
  const status = data.runtime_status || "disconnected";
  const runButton = $("cvColabRunAll");
  const stopButton = $("cvColabStop");
  const connectButton = $("cvColabConnectGoogle");
  const disconnectButton = $("cvColabDisconnectGoogle");
  if (!runButton || !stopButton || !connectButton || !disconnectButton) return;
  const busy = ["connecting", "starting", "running", "ready", "processing", "stopping"].includes(status)
    || (status === "error" && Boolean(data.runtime_name));
  const statusLabels = {
    disconnected: "GPU is stopped",
    connecting: "Connecting to Google Colab…",
    starting: `Starting ${data.runtime_accelerator || "GPU"} runtime / preparing worker…`,
    running: `${data.runtime_accelerator || "Colab GPU"} worker is running`,
    ready: `${data.runtime_accelerator || "Colab GPU"} worker is ready`,
    processing: `${data.runtime_accelerator || "Colab GPU"} is processing a lip-sync job`,
    idle: "Worker is idle; the Colab runtime can be started again",
    stopping: "Stopping and releasing the Colab GPU…",
    error: "Colab GPU worker failed — see logs below",
  };
  $("cvColabRuntimeStatus").textContent = `${connected ? "✓ Google connected · " : "Google not connected · "}${statusLabels[status] || status}`;
  $("cvColabRuntimeError").textContent = data.runtime_error ? `Error: ${data.runtime_error}` : "";
  connectButton.classList.toggle("hidden", connected);
  disconnectButton.classList.toggle("hidden", !connected);
  runButton.disabled = !connected || !data.public_base_url || busy;
  stopButton.disabled = !connected || (!data.runtime_name && !busy && status !== "error");
}

function renderCharacterVideoOptions(data) {
  const visual = $("cvVisualStyle");
  const language = $("cvLanguage");
  const voice = $("cvVoice");
  const treatment = $("cvVoiceTreatment");
  const destination = $("cvDestination");
  const niche = $("cvNiche");
  if (niche) {
    const selectedNiche = niche.value || "history_disasters";
    niche.innerHTML = (data.niches || []).map(item =>
      `<option value="${esc(item.id)}" title="${esc(item.description || "")}">${esc(item.name)}</option>`).join("");
    niche.value = [...niche.options].some(option => option.value === selectedNiche)
      ? selectedNiche : "history_disasters";
    toggleCharacterVideoCustomNiche();
  }
  if (visual && !visual.dataset.ready) {
    visual.innerHTML = options(data.visual_styles || {}, "realistic");
    visual.dataset.ready = "1";
  }
  if (language && !language.dataset.ready) {
    language.innerHTML = options(data.languages || {}, "en");
    language.dataset.ready = "1";
  }
  if (voice && !voice.dataset.ready) {
    voice.innerHTML = options({ "": "Use language default", ...(data.voices || {}) }, "");
    voice.dataset.ready = "1";
  }
  if (treatment && !treatment.dataset.ready) {
    treatment.innerHTML = options(data.voice_treatments || {}, "natural");
    treatment.dataset.ready = "1";
  }
  if (destination) {
    const selected = destination.value || "none|";
    destination.innerHTML = `<option value="none|">Review only — no upload</option>${(data.destinations || []).map((item) => {
      const value = `${item.platform}|${item.id}`;
      return `<option value="${esc(value)}">${esc(item.platform.toUpperCase())} — ${esc(item.name)}</option>`;
    }).join("")}`;
    destination.value = [...destination.options].some(option => option.value === selected)
      ? selected : "none|";
  }
}

function renderCharacterVideoProfiles(data) {
  const list = $("cvProfileList");
  const empty = $("cvProfileEmpty");
  if (!list) return;
  const profiles = [...(data.profiles || [])].sort((a, b) =>
    (Number(a.created_at || a.updated_at) || 0) - (Number(b.created_at || b.updated_at) || 0));
  empty.classList.toggle("hidden", profiles.length > 0);
  list.innerHTML = profiles.map((profile) => {
    const destination = profile.destination_platform === "none"
      ? "No upload destination (review only)"
      : `${profile.destination_platform}: ${((data.destinations || []).find(item =>
        item.platform === profile.destination_platform && item.id === profile.destination_id) || {}).name || "saved destination"}`;
    const refs = (profile.references || []).map((ref) =>
      `<li><a href="${esc(ref.url)}" target="_blank" rel="noopener">${esc(ref.kind)}: ${esc(ref.filename)}</a> (${Math.ceil((ref.size || 0) / 1024)} KB)</li>`).join("");
    const niche = profile.niche === "custom" ? profile.custom_niche :
      ((data.niches || []).find(item => item.id === profile.niche) || {}).name || profile.niche || "History disasters";
    const autoSummary = profile.auto_generate
      ? `Automatic generation enabled · target ${profile.daily_video_target || 1}/day${profile.auto_publish ? " · auto-publish allowed" : " · preview approval required"}`
      : `Automatic generation paused · target ${profile.daily_video_target || 1}/day`;
    const format = profile.content_mode === "avatar_advice" ? "Avatar advice / podcast" : "Cinematic story";
    const source = profile.visual_source === "uploaded_clips" ? "uploaded motion" : "AI motion";
    return `<article class="cv-profile-card" data-profile-id="${esc(profile.id)}">
      <div class="cv-profile-heading"><strong>${esc(profile.name)}</strong><span class="tag">${esc(format)} · ${esc(source)}</span></div>
      <p class="hint small">Niche: ${esc(niche)} · ${profile.target_runtime_minutes} min · ${profile.scene_duration_seconds}s scenes · ${esc(profile.aspect_ratio)} · ${esc(profile.language)} · ${esc(destination)}</p>
      <p class="hint small">${esc(autoSummary)}</p>
      <p class="small">${esc(profile.character_description || "No character bible yet.").slice(0, 360)}</p>
      <details class="cv-profile-references"><summary>References (${(profile.references || []).length})</summary><ul>${refs || "<li class='muted'>No references uploaded.</li>"}</ul></details>
      <div class="cv-profile-primary-action"><button class="btn btn-primary cv-job-create" data-id="${esc(profile.id)}">▶ Generate now</button><span class="hint small">Starts ${profile.content_mode === "avatar_advice" ? "advice and scene" : "story and scene"} planning for this profile.</span></div>
      <div class="row"><button class="btn btn-small cv-profile-edit" data-id="${esc(profile.id)}">Edit / Save</button><button class="btn btn-small cv-profile-duplicate" data-id="${esc(profile.id)}">⧉ Duplicate to customize</button><button class="btn btn-small cv-profile-toggle" data-id="${esc(profile.id)}">${profile.auto_generate ? "Pause automatic generation" : "Enable automatic generation"}</button><button class="btn btn-small btn-danger cv-profile-delete" data-id="${esc(profile.id)}">Delete</button></div>
    </article>`;
  }).join("");
  list.querySelectorAll(".cv-profile-edit").forEach(button => {
    button.onclick = () => editCharacterVideoProfile(button.dataset.id);
  });
  list.querySelectorAll(".cv-job-create").forEach(button => {
    button.onclick = () => createCharacterVideoDraft(button.dataset.id);
  });
  list.querySelectorAll(".cv-profile-duplicate").forEach(button => {
    button.onclick = () => duplicateCharacterVideoProfile(button.dataset.id);
  });
  list.querySelectorAll(".cv-profile-toggle").forEach(button => {
    button.onclick = () => toggleCharacterVideoAutomation(button.dataset.id);
  });
  list.querySelectorAll(".cv-profile-delete").forEach(button => {
    button.onclick = () => deleteCharacterVideoProfile(button.dataset.id);
  });
}

function renderCharacterVideoJobs(data) {
  const list = $("cvJobList");
  const empty = $("cvJobEmpty");
  if (!list) return;
  const jobs = data.jobs || [];
  empty.classList.toggle("hidden", jobs.length > 0);
  list.innerHTML = jobs.map((job) => {
    const profile = job.profile_snapshot || {};
    const story = job.story_plan;
    const sceneProgress = Array.isArray(job.scene_progress) ? job.scene_progress : [];
    const scenePlan = Array.isArray(job.scene_plan) ? job.scene_plan : [];
    const totalScenes = Number(job.total_scene_count || story?.planned_scene_count || 0);
    const nextScene = Number(job.next_scene_index || 1);
    const activePlanning = ["story_planning", "scene_planning"].includes(job.status);
    const hasUnknownSubmission = sceneProgress.some(scene => scene.status === "submit_unknown");
    const hasCompletePlan = !!story && totalScenes > 0 && scenePlan.length === totalScenes;
    const canGenerate = hasCompletePlan && ["plan_ready", "interrupted", "failed"].includes(job.status) &&
      !(job.status === "failed" && hasUnknownSubmission);
    const generationAction = canGenerate
      ? `<button class="btn btn-small btn-primary cv-generate" data-id="${esc(job.id)}">${job.status === "plan_ready" ? "Generate scenes" : "Resume / retry failed scenes"}</button>` : "";
    const planTitle = profile.content_mode === "avatar_advice" ? "Advice-show blueprint" : "Story blueprint";
    const storyHtml = story ? `<details class="cv-story-plan"><summary>${planTitle} · ${esc(story.title)} · ${(scenePlan.length || 0)}/${totalScenes} scenes</summary>
      <p><strong>${esc(story.genre)}</strong> · ${esc(story.logline)}</p><p>${esc(story.synopsis)}</p>
      <h4>Character bible</h4><ul>${(story.characters || []).map(character => `<li><strong>${esc(character.name)}</strong> — ${esc(character.visual_identity)}; ${esc(character.personality)}; wardrobe: ${esc(character.default_wardrobe)}; voice: ${esc(character.voice_notes)}; mannerisms: ${esc(character.mannerisms)}</li>`).join("")}</ul>
      <h4>Global continuity rules</h4><ul>${(story.continuity_rules || []).map(rule => `<li>${esc(rule)}</li>`).join("")}</ul>
      <p class="hint small">${esc(story.user_character_constraints || "")} ${esc(story.user_story_constraints || "")}</p>
      <details><summary>Review saved scene plan (${scenePlan.length})</summary><div class="cv-scenes-plan">${scenePlan.map(scene => `<details class="cv-scene"><summary>Scene ${scene.index} · ${esc(scene.scene_title)} · ${scene.duration_seconds}s</summary><p><strong>Setting:</strong> ${esc(scene.location)} · ${esc(scene.time_of_day)} · ${esc(scene.environment)}</p><p><strong>Action / emotion:</strong> ${esc(scene.action)} · ${esc(scene.emotion)}</p><p><strong>Camera:</strong> ${esc(scene.camera_direction)}</p><p><strong>Visual prompt:</strong> ${esc(scene.visual_prompt)}</p><p><strong>Dialogue:</strong> ${(scene.dialogue || []).map(line => `${esc(line.speaker)}: ${esc(line.line)} (${esc(line.delivery)})`).join(" · ") || "None"}</p><p><strong>Narration:</strong> ${esc(scene.narration || "—")}</p><p><strong>Continuity:</strong> ${(scene.continuity_constraints || []).map(esc).join(" · ")}</p><p><strong>Reference IDs:</strong> ${(scene.reference_asset_ids || []).map(esc).join(", ") || "none"}</p></details>`).join("")}</div></details>
      </details>` : "";
    const actions = ["failed", "interrupted", "canceled"].includes(job.status)
      ? `<button class="btn btn-small cv-job-restart" data-id="${esc(job.id)}">Resume job</button>`
        : ["draft", "queued", "running", "planning", "story_planning", "scene_planning"].includes(job.status)
        ? `<button class="btn btn-small cv-job-cancel" data-id="${esc(job.id)}">Cancel</button>` : "";
    const scenes = sceneProgress.length
      ? `<div class="cv-scene-progress">${sceneProgress.map(scene => {
        const unknown = scene.status === "submit_unknown";
        const canRetry = ["failed", "submit_unknown"].includes(scene.status);
        return `<div class="cv-scene-progress-row"><span>Scene ${scene.index}: <strong>${esc(scene.status || "pending")}</strong> · ${Number(scene.progress) || 0}%</span><span>${esc(scene.error || "")}</span>${canRetry ? `<button class="btn btn-xs cv-scene-retry" data-id="${esc(job.id)}" data-scene="${scene.index}" data-unknown="${unknown}">${unknown ? "Retry after checking provider" : "Retry scene"}</button>` : ""}</div>`;
      }).join("")}</div>` : `<p class="muted small">${hasCompletePlan ? "Scenes will appear here when the separate worker starts." : "No scene tasks have been submitted."}</p>`;
    const previewReady = ["preview_ready", "approved", "scheduled", "publishing", "published", "publish_unknown",
      "lipsync_queued", "lipsync_processing", "lipsync_failed"].includes(job.status);
    const preview = previewReady ? `<div class="cv-preview"><video controls playsinline preload="metadata" src="/api/character-videos/jobs/${encodeURIComponent(job.id)}/preview"></video><p class="hint small">${esc(job.audio_disclaimer || "Review generated scene motion and narration before publishing.")}</p></div>` : "";
    const lipsyncAction = profile.content_mode === "avatar_advice"
      && ["preview_ready", "lipsync_failed"].includes(job.status) && job.lipsync_status !== "completed"
      ? `<button class="btn btn-small cv-lipsync" data-id="${esc(job.id)}">${job.status === "lipsync_failed" ? "Retry Colab lip sync" : "Queue free Colab lip sync"}</button>` : "";
    const lipsyncNote = job.status === "lipsync_queued"
      ? "Waiting for a running Colab notebook to claim this video."
      : job.status === "lipsync_processing" ? "Colab is processing this video; publishing is paused."
        : job.status === "lipsync_failed" ? "Lip sync failed. The original preview is preserved; retry after checking the Colab activity output."
          : "";
    const approveButton = job.status === "preview_ready"
      ? `<button class="btn btn-small btn-primary cv-approve" data-id="${esc(job.id)}">Approve preview</button>` : "";
    const publishButton = job.status === "approved" && profile.destination_platform !== "none"
      ? `<button class="btn btn-small btn-primary cv-publish" data-id="${esc(job.id)}">Publish now</button><input class="cv-schedule-time" type="datetime-local" aria-label="Schedule publishing time"><button class="btn btn-small cv-schedule" data-id="${esc(job.id)}">Schedule</button>` : "";
    const scheduledInfo = job.status === "scheduled"
      ? `<p class="hint small">Scheduled: ${new Date((job.scheduled_publish_at || 0) * 1000).toLocaleString()} <button class="btn btn-xs cv-unschedule" data-id="${esc(job.id)}">Unschedule</button></p>` : "";
    const publication = job.publication ? `<p class="hint small">Published to ${esc(job.publication.platform)} · ${esc(job.publication.url || job.publication.remote_id || "")}</p>` : "";
    const generationPercent = Number(job.progress_percent) || 0;
    const planPercent = Number(job.plan_progress_percent) || (totalScenes ? Math.round(scenePlan.length * 100 / totalScenes) : 0);
    return `<article class="cv-job-card"><div class="cv-profile-heading"><strong>${esc(profile.name || "Character video job")}</strong><span class="tag">${esc(job.status || "unknown")}</span></div>
      <p class="hint small">${new Date((job.created_at || 0) * 1000).toLocaleString()} · ${esc(profile.target_runtime_minutes || "—")} min target · ${esc(profile.visual_style || "—")}</p>
      ${story ? `<p class="small">Scene plan: ${scenePlan.length}/${totalScenes} · ${planPercent}%</p>` : ""}
      <div class="cv-progress"><span style="width:${Math.max(0, Math.min(100, generationPercent))}%"></span></div>
      <p class="small">Video generation: ${generationPercent}% · ${esc(job.error || (activePlanning ? "The isolated worker is preparing the saved profile's content and scene plan." : job.status === "plan_ready" ? (profile.visual_source === "uploaded_clips" ? "Scene plan saved; ready to use your private avatar movement clips." : "Scene plan saved; checking for an eligible motion-video model.") : "Motion generation only runs after the selected source is available and any provider passes capability and price checks."))}</p>${generationAction}${storyHtml}${scenes}${preview}${lipsyncNote ? `<p class="hint small">${esc(lipsyncNote)}</p>` : ""}${lipsyncAction}${approveButton}${publishButton}${scheduledInfo}${publication}
      <div class="row">${actions}<button class="btn btn-small btn-danger cv-job-delete" data-id="${esc(job.id)}">Delete</button></div></article>`;
  }).join("");
  list.querySelectorAll(".cv-job-cancel").forEach(button => {
    button.onclick = () => characterVideoJobAction(button.dataset.id, "cancel");
  });
  list.querySelectorAll(".cv-job-restart").forEach(button => {
    button.onclick = () => characterVideoJobAction(button.dataset.id, "restart");
  });
  list.querySelectorAll(".cv-job-delete").forEach(button => {
    button.onclick = () => deleteCharacterVideoJob(button.dataset.id);
  });
  list.querySelectorAll(".cv-generate").forEach(button => {
    button.onclick = () => startCharacterVideoGeneration(button.dataset.id, button);
  });
  list.querySelectorAll(".cv-scene-retry").forEach(button => {
    button.onclick = () => retryCharacterVideoScene(button.dataset.id, Number(button.dataset.scene), button.dataset.unknown === "true");
  });
  list.querySelectorAll(".cv-lipsync").forEach(button => {
    button.onclick = () => queueCharacterVideoLipsync(button.dataset.id, button);
  });
  list.querySelectorAll(".cv-approve").forEach(button => {
    button.onclick = () => approveCharacterVideo(button.dataset.id);
  });
  list.querySelectorAll(".cv-publish").forEach(button => {
    button.onclick = () => publishCharacterVideo(button.dataset.id);
  });
  list.querySelectorAll(".cv-schedule").forEach(button => {
    button.onclick = () => scheduleCharacterVideo(button.dataset.id, button);
  });
  list.querySelectorAll(".cv-unschedule").forEach(button => {
    button.onclick = () => unscheduleCharacterVideo(button.dataset.id);
  });
}

function renderCharacterVideoLogs(logs) {
  const list = $("cvLogList");
  const empty = $("cvLogEmpty");
  if (!list) return;
  const entries = (logs || []).slice(-100).reverse();
  empty.classList.toggle("hidden", entries.length > 0);
  list.innerHTML = entries.map((entry) => `<div class="cv-log-row"><time>${new Date(entry.time * 1000).toLocaleTimeString()}</time><span>${esc(entry.message || "")}</span></div>`).join("");
}

function renderCharacterVideoKeySelect(elementId, keys, role, savedId, useLegacy = false) {
  const select = $(elementId);
  if (!select) return;
  const compatible = (keys || []).filter(key => key.provider === "openrouter"
    && ["general", role].includes(key.purpose || "general"));
  const autoLabel = useLegacy ? "Use saved legacy video key" : "Auto-select compatible OpenRouter key";
  const optionsHtml = [`<option value="">${autoLabel}</option>`, ...compatible.map(key => {
    const purpose = ST?.key_purposes?.[key.purpose || "general"] || "General";
    return `<option value="${esc(key.id)}">${esc(key.label)} · ${esc(purpose)} · ${esc(key.masked)}</option>`;
  })].join("");
  const current = select.value;
  select.innerHTML = optionsHtml;
  if (document.activeElement !== select) {
    select.value = compatible.some(key => key.id === savedId) ? savedId : "";
  } else if (compatible.some(key => key.id === current)) {
    select.value = current;
  }
}

function renderCharacterVideoKeySelectors(data) {
  const provider = data.provider || {};
  renderCharacterVideoKeySelect("cvScriptKeySelect", data.api_keys, "script", provider.script_key_id);
  renderCharacterVideoKeySelect("cvVideoKeySelect", data.api_keys, "video", provider.video_key_id,
    provider.legacy_api_key_configured === true);
}

async function refreshCharacterVideoPage() {
  if (characterVideoBusy) return;
  characterVideoBusy = true;
  try {
    const data = await API.get("/api/character-videos");
    if (!data.ok) throw new Error(data.error || "Could not load character-video data");
    characterVideoData = data;
    renderCharacterVideoOptions(data);
    renderCharacterVideoProfiles(data);
    const jobSignature = JSON.stringify((data.jobs || []).map(job => [
      job.id, job.updated_at, job.status, job.progress_percent, job.next_scene_index,
      job.lipsync_status, job.error,
      (job.scene_plan || []).length, (job.scene_progress || []).length,
    ]));
    if (jobSignature !== characterVideoJobSignature) {
      characterVideoJobSignature = jobSignature;
      renderCharacterVideoJobs(data);
    }
    const provider = data.provider || {};
    const colab = data.colab || {};
    characterVideoColabSettings = colab;
    if (document.activeElement !== $("cvColabStudioUrl")) {
      $("cvColabStudioUrl").value = colab.public_base_url || "";
    }
    updateColabNotebookLink(colab.public_base_url);
    updateColabRuntimeUI(colab);
    $("cvColabTokenStatus").textContent = colab.worker_token_configured
      ? "Worker token is saved; the secret is not returned by the server."
      : "Create a worker token before enabling or queueing lip sync.";
    renderCharacterVideoKeySelectors(data);
    $("cvProviderStatus").textContent = `OpenRouter keys · script: ${provider.script_key_configured ? "configured" : "auto / unavailable"} · video: ${provider.video_key_configured ? "configured" : "not configured"} · ${provider.free_only ? "free-only mode" : "billable models explicitly enabled"} · public reference URL: ${provider.public_base_url ? "configured" : "not configured"}`;
    if (document.activeElement !== $("cvAllowPaid")) $("cvAllowPaid").checked = provider.allow_paid_models === true;
    if (document.activeElement !== $("cvPublicBaseUrl")) $("cvPublicBaseUrl").value = provider.public_base_url || "";
    $("cvModelSelect").dataset.savedModelId = provider.selected_model_id || "";
    const logs = await API.get("/api/character-videos/logs");
    renderCharacterVideoLogs(logs.logs || []);
  } catch (error) {
    flash($("cvProfileMessage"), `✗ ${error.message}`);
  } finally {
    characterVideoBusy = false;
  }
}

async function refreshCharacterVideoColabSettings() {
  const data = await API.get("/api/character-videos/colab/settings");
  if (!data.ok) throw new Error(data.error || "Could not load Colab settings");
  characterVideoColabSettings = data;
  if (document.activeElement !== $("cvColabStudioUrl")) {
    $("cvColabStudioUrl").value = data.public_base_url || "";
  }
  updateColabNotebookLink(data.public_base_url);
  updateColabRuntimeUI(data);
  $("cvColabTokenStatus").textContent = data.worker_token_configured
    ? "Worker token is saved; the secret is not returned by the server."
    : data.google_connected
      ? "Google is connected; the app manages a short-lived worker token automatically."
      : "Connect Google to run lip sync in Studio, or use the manual notebook fallback.";
}

async function refreshCharacterVideoColabLogs() {
  const data = await API.get("/api/character-videos/colab/logs");
  if (!data.ok) throw new Error(data.error || "Could not load Colab worker logs");
  const logs = (data.logs || []).slice(-150).reverse();
  const output = $("cvColabWorkerLogs");
  output.innerHTML = logs.length
    ? logs.map((entry) => {
      const time = new Date(Number(entry.time || 0) * 1000).toLocaleTimeString();
      const job = entry.job_id ? ` · job ${esc(entry.job_id).slice(0, 8)}` : "";
      return `<div class="cv-log-row"><time>${esc(time)}</time><span><strong>${esc(entry.level || "info")}${job}:</strong> ${esc(entry.message || "")}</span></div>`;
    }).join("")
    : "<p class='muted small'>No Colab worker activity received yet. Launch Colab and start its worker cell to see updates.</p>";
  $("cvColabLogStatus").textContent = `Updated ${new Date().toLocaleTimeString()}`;
  const status = await API.get("/api/character-videos/colab/runtime/status");
  if (status.ok) {
    const settings = characterVideoColabSettings || {};
    updateColabRuntimeUI({ ...settings, ...status });
    characterVideoColabSettings = { ...settings, ...status };
  }
}

function readCharacterVideoProfileForm() {
  const [destinationPlatform, destinationId = ""] = $("cvDestination").value.split("|");
  return {
    name: $("cvProfileName").value.trim(),
    content_mode: $("cvContentMode").value,
    visual_source: $("cvVisualSource").value,
    niche: $("cvNiche").value,
    custom_niche: $("cvCustomNiche").value.trim(),
    daily_video_target: Number($("cvDailyTarget").value),
    auto_generate: $("cvAutoGenerate").checked,
    auto_publish: $("cvAutoPublish").checked,
    use_colab_lipsync: $("cvUseColabLipsync").checked,
    target_runtime_minutes: Number($("cvRuntime").value),
    scene_duration_seconds: Number($("cvSceneDuration").value),
    aspect_ratio: $("cvAspectRatio").value,
    visual_style: $("cvVisualStyle").value,
    language: $("cvLanguage").value,
    voice_id: $("cvVoice").value,
    voice_treatment: $("cvVoiceTreatment").value,
    character_description: $("cvCharacterDescription").value,
    story_instructions: $("cvStoryInstructions").value,
    destination_platform: destinationPlatform || "none",
    destination_id: destinationId,
  };
}

function fillCharacterVideoForm(profile) {
  $("cvProfileId").value = profile.id || "";
  $("cvProfileName").value = profile.name || "";
  $("cvContentMode").value = profile.content_mode || "cinematic_story";
  $("cvVisualSource").value = profile.visual_source || "ai_video";
  $("cvNiche").value = profile.niche || "history_disasters";
  $("cvCustomNiche").value = profile.custom_niche || "";
  $("cvDailyTarget").value = profile.daily_video_target || 1;
  $("cvAutoGenerate").checked = profile.auto_generate === true;
  $("cvAutoPublish").checked = profile.auto_publish === true;
  $("cvUseColabLipsync").checked = profile.use_colab_lipsync === true;
  toggleCharacterVideoCustomNiche();
  $("cvRuntime").value = profile.target_runtime_minutes || 10;
  $("cvSceneDuration").value = profile.scene_duration_seconds || 10;
  $("cvAspectRatio").value = profile.aspect_ratio || "16:9";
  $("cvVisualStyle").value = profile.visual_style || "realistic";
  $("cvLanguage").value = profile.language || "en";
  $("cvVoice").value = profile.voice_id || "";
  $("cvVoiceTreatment").value = profile.voice_treatment || "natural";
  $("cvCharacterDescription").value = profile.character_description || "";
  $("cvStoryInstructions").value = profile.story_instructions || "";
  $("cvDestination").value = `${profile.destination_platform || "none"}|${profile.destination_id || ""}`;
  toggleCharacterVideoMode();
  renderCharacterVideoReferences(profile);
}

function editCharacterVideoProfile(profileId) {
  const profile = (characterVideoData?.profiles || []).find(item => item.id === profileId);
  if (!profile) return;
  fillCharacterVideoForm(profile);
  flash($("cvProfileMessage"), `Editing ${profile.name}`);
  $("cvProfileForm").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderCharacterVideoReferences(profile) {
  const list = $("cvReferenceList");
  if (!list) return;
  const refs = profile?.references || [];
  list.innerHTML = refs.length ? `<ul>${refs.map(ref => `<li><a href="${esc(ref.url)}" target="_blank" rel="noopener">${esc(ref.kind)}: ${esc(ref.filename)}</a>${ref.character_name ? ` · ${esc(ref.character_name)}` : " · shared reference"} <button class="btn btn-xs btn-danger cv-reference-delete" data-profile-id="${esc(profile.id)}" data-reference-id="${esc(ref.id)}">Remove</button></li>`).join("")}</ul>` : "<p class='muted small'>No uploaded reference assets.</p>";
  list.querySelectorAll(".cv-reference-delete").forEach(button => {
    button.onclick = async () => {
      const result = await API.del(`/api/character-videos/profiles/${encodeURIComponent(button.dataset.profileId)}/references/${encodeURIComponent(button.dataset.referenceId)}`);
      flash($("cvReferenceMessage"), result.ok ? "✓ Reference removed" : `✗ ${result.error}`);
      await refreshCharacterVideoPage();
      const profileNow = (characterVideoData?.profiles || []).find(item => item.id === button.dataset.profileId);
      if (profileNow) renderCharacterVideoReferences(profileNow);
    };
  });
}

async function createCharacterVideoDraft(profileId) {
  const result = await API.post(`/api/character-videos/profiles/${encodeURIComponent(profileId)}/generate`, {});
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function deleteCharacterVideoProfile(profileId) {
  if (!confirm("Delete this profile? Saved jobs must be removed first.")) return;
  const result = await API.del(`/api/character-videos/profiles/${encodeURIComponent(profileId)}`);
  flash($("cvProfileMessage"), result.ok ? "✓ Profile deleted" : `✗ ${result.error}`);
  if (result.ok && $("cvProfileId").value === profileId) fillCharacterVideoForm({});
  await refreshCharacterVideoPage();
}

async function duplicateCharacterVideoProfile(profileId) {
  const result = await API.post(`/api/character-videos/profiles/${encodeURIComponent(profileId)}/duplicate`, {});
  if (!result.ok) {
    flash($("cvProfileMessage"), `✗ ${result.error}`);
    return;
  }
  await refreshCharacterVideoPage();
  const duplicate = (characterVideoData?.profiles || []).find(item => item.id === result.profile.id) || result.profile;
  fillCharacterVideoForm(duplicate);
  flash($("cvProfileMessage"), `✓ Duplicated as ${duplicate.name}. Edit the copy below and save; automatic generation remains paused.`);
  $("cvProfileForm").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function toggleCharacterVideoAutomation(profileId) {
  const profile = (characterVideoData?.profiles || []).find(item => item.id === profileId);
  if (!profile) return;
  const updated = {
    name: profile.name, content_mode: profile.content_mode || "cinematic_story",
    visual_source: profile.visual_source || "ai_video",
    niche: profile.niche, custom_niche: profile.custom_niche || "",
    daily_video_target: profile.daily_video_target || 1,
    auto_generate: profile.auto_generate !== true, auto_publish: profile.auto_publish === true,
    use_colab_lipsync: profile.use_colab_lipsync === true,
    target_runtime_minutes: profile.target_runtime_minutes,
    scene_duration_seconds: profile.scene_duration_seconds, aspect_ratio: profile.aspect_ratio,
    visual_style: profile.visual_style, language: profile.language, voice_id: profile.voice_id || "",
    voice_treatment: profile.voice_treatment || "natural",
    character_description: profile.character_description || "",
    story_instructions: profile.story_instructions || "",
    destination_platform: profile.destination_platform || "none",
    destination_id: profile.destination_id || "",
  };
  const result = await API.put(`/api/character-videos/profiles/${encodeURIComponent(profileId)}`, updated);
  flash($("cvProfileMessage"), result.ok
    ? `✓ Automatic generation ${updated.auto_generate ? "enabled" : "paused"}; saved profile settings are unchanged.`
    : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

function toggleCharacterVideoCustomNiche() {
  const isCustom = $("cvNiche")?.value === "custom";
  $("cvCustomNicheField")?.classList.toggle("hidden", !isCustom);
  $("cvCustomNiche")?.toggleAttribute("required", isCustom);
}

function toggleCharacterVideoMode(applyDefaults = false) {
  const isAvatar = $("cvContentMode")?.value === "avatar_advice";
  $("cvVisualSourceField")?.classList.toggle("hidden", !isAvatar);
  $("cvLipsyncField")?.classList.toggle("hidden", !isAvatar);
  if (!isAvatar) $("cvVisualSource").value = "ai_video";
  if (isAvatar && applyDefaults) {
    $("cvVisualSource").value = "uploaded_clips";
    $("cvRuntime").value = 1;
    $("cvSceneDuration").value = 10;
    $("cvAspectRatio").value = "9:16";
  }
}

function updateCharacterVideoReferenceFields() {
  const isVideo = $("cvReferenceKind")?.value === "video";
  $("cvMovementType")?.classList.toggle("hidden", !isVideo);
  if ($("cvReferenceFile")) {
    $("cvReferenceFile").accept = isVideo
      ? "video/mp4,video/quicktime,video/webm,video/x-matroska"
      : $("cvReferenceKind").value === "audio" ? "audio/*" : "image/jpeg,image/png,image/webp";
  }
}

async function characterVideoJobAction(jobId, action) {
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/${action}`, {});
  flash($("cvProfileMessage"), result.ok
    ? `✓ Job ${action === "cancel" ? "canceled" : "restarted in its saved planning/generation queue"}`
    : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function queueCharacterVideoLipsync(jobId, button) {
  button.disabled = true;
  button.textContent = "Queueing…";
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/lipsync`, {});
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function generateCharacterVideoStory(jobId, button) {
  button.disabled = true;
  button.textContent = "Writing story…";
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/story`, {});
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function planCharacterVideoScenes(jobId, button) {
  button.disabled = true;
  button.textContent = "Planning scenes…";
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/scenes`, { batch_size: 6 });
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function deleteCharacterVideoJob(jobId) {
  const result = await API.del(`/api/character-videos/jobs/${encodeURIComponent(jobId)}`);
  flash($("cvProfileMessage"), result.ok ? "✓ Draft/job deleted" : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function startCharacterVideoGeneration(jobId, button) {
  button.disabled = true;
  button.textContent = "Checking provider…";
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/generate`, {});
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function retryCharacterVideoScene(jobId, sceneIndex, unknownSubmission) {
  let confirmUnknown = false;
  if (unknownSubmission) {
    confirmUnknown = confirm("The provider may already have accepted this scene. Check its provider activity first. Retry anyway? This could create a duplicate and may incur charges if you enabled billable models.");
    if (!confirmUnknown) return;
  }
  const result = await API.post(
    `/api/character-videos/jobs/${encodeURIComponent(jobId)}/scenes/${sceneIndex}/retry`,
    { confirm_unknown_submission: confirmUnknown });
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function approveCharacterVideo(jobId) {
  if (!confirm("Approve this preview? Publishing remains a separate action you must trigger.")) return;
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/approve`, {});
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function publishCharacterVideo(jobId) {
  if (!confirm("Publish this approved video to the selected destination now?")) return;
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/publish`, {});
  flash($("cvProfileMessage"), result.ok ? "✓ Published" : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function scheduleCharacterVideo(jobId, button) {
  const input = button.parentElement.querySelector(".cv-schedule-time");
  if (!input?.value) { flash($("cvProfileMessage"), "Choose a future date and time first."); return; }
  const scheduledDate = new Date(input.value);
  if (!Number.isFinite(scheduledDate.getTime()) || scheduledDate <= new Date()) {
    flash($("cvProfileMessage"), "The scheduled time must be in the future.");
    return;
  }
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/schedule`, {
    publish_at: scheduledDate.toISOString(),
  });
  flash($("cvProfileMessage"), result.ok ? result.message : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

async function unscheduleCharacterVideo(jobId) {
  const result = await API.post(`/api/character-videos/jobs/${encodeURIComponent(jobId)}/unschedule`, {});
  flash($("cvProfileMessage"), result.ok ? "✓ Publishing unscheduled; preview remains approved" : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
}

$("cvProfileForm").onsubmit = async (event) => {
  event.preventDefault();
  const generateAfterSave = event.submitter?.id === "cvSaveGenerate";
  const profileId = $("cvProfileId").value;
  const url = profileId
    ? `/api/character-videos/profiles/${encodeURIComponent(profileId)}`
    : "/api/character-videos/profiles";
  const response = await fetch(url, {
    method: profileId ? "PUT" : "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(readCharacterVideoProfileForm()),
  }).then(_json);
  if (!response.ok) {
    flash($("cvProfileMessage"), `✗ ${response.error || "Profile save failed"}`);
    return;
  }
  fillCharacterVideoForm(response.profile);
  flash($("cvProfileMessage"), generateAfterSave
    ? "✓ Profile saved; starting story and scene planning…"
    : "✓ Profile saved independently");
  await refreshCharacterVideoPage();
  if (generateAfterSave) {
    await createCharacterVideoDraft(response.profile.id);
    $("cvJobList").scrollIntoView({ behavior: "smooth", block: "start" });
  }
};

$("cvNewProfile").onclick = () => {
  $("cvProfileForm").reset();
  $("cvProfileId").value = "";
  $("cvNiche").value = "history_disasters";
  $("cvContentMode").value = "cinematic_story";
  $("cvVisualSource").value = "ai_video";
  $("cvCustomNiche").value = "";
  $("cvDailyTarget").value = 1;
  $("cvAutoGenerate").checked = false;
  $("cvAutoPublish").checked = false;
  toggleCharacterVideoCustomNiche();
  $("cvRuntime").value = 10;
  $("cvSceneDuration").value = 10;
  $("cvAspectRatio").value = "16:9";
  $("cvVisualStyle").value = "realistic";
  $("cvVoiceTreatment").value = "natural";
  toggleCharacterVideoMode();
  updateCharacterVideoReferenceFields();
  $("cvDestination").value = "none|";
  $("cvReferenceList").innerHTML = "<p class='muted small'>Save the profile before uploading references.</p>";
  flash($("cvProfileMessage"), "New profile");
};

$("cvNiche").onchange = toggleCharacterVideoCustomNiche;
$("cvContentMode").onchange = () => toggleCharacterVideoMode(true);
$("cvReferenceKind").onchange = updateCharacterVideoReferenceFields;
updateCharacterVideoReferenceFields();
$("cvAutoPublish").onchange = () => {
  if ($("cvAutoPublish").checked && $("cvDestination").value === "none|") {
    flash($("cvProfileMessage"), "Select a connected publishing destination before enabling auto-publish.");
  }
};
$("cvOpenModelSettings").onclick = () => {
  $("openSettings")?.click();
  setTimeout(() => $("cvProviderSettings")?.scrollIntoView({ behavior: "smooth", block: "start" }), 100);
};
$("cvSaveColabSettings").onclick = async () => {
  const button = $("cvSaveColabSettings");
  button.disabled = true;
  const status = $("cvColabTokenStatus");
  status.textContent = "Saving public Studio URL…";
  try {
    const result = await API.post("/api/character-videos/colab/settings", {
      public_base_url: $("cvColabStudioUrl").value.trim(),
    });
    if (!result.ok) {
      status.textContent = `✗ ${result.error || "Could not save Colab settings"}`;
      return;
    }
    characterVideoColabSettings = result;
    $("cvColabStudioUrl").value = result.public_base_url || "";
    updateColabNotebookLink(result.public_base_url);
    updateColabRuntimeUI(result);
    status.textContent = "✓ Public Studio URL saved.";
  } finally {
    button.disabled = false;
  }
};
$("cvColabConnectGoogle").onclick = async () => {
  const popup = window.open("about:blank", `colab-signin-${Date.now()}`, "width=520,height=700");
  if (!popup) {
    $("cvColabRuntimeStatus").textContent = "Allow popups, then click Connect Google again.";
    return;
  }
  let completed = false;
  const finish = async (result) => {
    if (completed) return;
    completed = true;
    window.removeEventListener("message", onMessage);
    window.removeEventListener("storage", onStorage);
    $("cvColabRuntimeStatus").textContent = result.ok ? result.message : `✗ ${result.message}`;
    await refreshCharacterVideoColabSettings();
    await refreshCharacterVideoColabLogs();
  };
  const onMessage = (event) => {
    if (event.origin === window.location.origin && event.data?.type === "colab-signin") finish(event.data);
  };
  const onStorage = (event) => {
    if (event.key === "colab_oauth_callback" && event.newValue) {
      try {
        const result = JSON.parse(event.newValue);
        if (result.type === "colab-signin") finish({ ok: result.ok, message: result.message });
      } catch (_) {}
    }
  };
  window.addEventListener("message", onMessage);
  window.addEventListener("storage", onStorage);
  try {
    const result = await API.post("/api/character-videos/colab/connect", {});
    if (!result.ok) {
      popup.close();
      await finish({ ok: false, message: result.error || "Could not start Google sign-in" });
      return;
    }
    popup.location.href = result.auth_url;
    popup.focus();
    if (result.mode === "paste") {
      $("cvColabAuthPasteRow").classList.remove("hidden");
      $("cvColabRuntimeStatus").textContent = "Complete Google sign-in, then paste its redirect URL below.";
    } else {
      $("cvColabRuntimeStatus").textContent = "Waiting for Google sign-in…";
    }
  } catch (error) {
    popup.close();
    await finish({ ok: false, message: error.message || "Could not start Google sign-in" });
  }
};
$("cvColabFinishAuth").onclick = async () => {
  const button = $("cvColabFinishAuth");
  button.disabled = true;
  try {
    const result = await API.post("/api/character-videos/colab/finish-auth", {
      code_or_url: $("cvColabAuthReturn").value.trim(),
    });
    if (!result.ok) throw new Error(result.error || "Google authorization failed");
    $("cvColabAuthReturn").value = "";
    $("cvColabAuthPasteRow").classList.add("hidden");
    $("cvColabRuntimeStatus").textContent = result.message;
    await refreshCharacterVideoColabSettings();
  } catch (error) {
    $("cvColabRuntimeStatus").textContent = `✗ ${error.message}`;
  } finally {
    button.disabled = false;
  }
};
$("cvColabRunAll").onclick = async () => {
  const button = $("cvColabRunAll");
  button.disabled = true;
  try {
    const result = await API.post("/api/character-videos/colab/run", {});
    if (!result.ok) throw new Error(result.error || "Could not start Colab GPU worker");
    $("cvColabRuntimeStatus").textContent = result.message;
    await refreshCharacterVideoColabLogs();
  } catch (error) {
    $("cvColabRuntimeStatus").textContent = `✗ ${error.message}`;
  } finally {
    button.disabled = false;
    await refreshCharacterVideoColabSettings();
  }
};
$("cvColabStop").onclick = async () => {
  if (!confirm("Stop and delete the Colab GPU runtime? Any current lip-sync job may be interrupted.")) return;
  const button = $("cvColabStop");
  button.disabled = true;
  try {
    const result = await API.post("/api/character-videos/colab/stop", {});
    if (!result.ok) throw new Error(result.error || "Could not stop the Colab GPU");
    $("cvColabRuntimeStatus").textContent = result.message;
    await refreshCharacterVideoColabLogs();
  } catch (error) {
    $("cvColabRuntimeStatus").textContent = `✗ ${error.message}`;
  } finally {
    button.disabled = false;
    await refreshCharacterVideoColabSettings();
  }
};
$("cvColabDisconnectGoogle").onclick = async () => {
  if (!confirm("Disconnect Google Colab access? Stop and release the GPU first.")) return;
  try {
    const result = await API.post("/api/character-videos/colab/disconnect", {});
    if (!result.ok) throw new Error(result.error || "Could not disconnect Google");
    await refreshCharacterVideoColabSettings();
  } catch (error) {
    $("cvColabRuntimeStatus").textContent = `✗ ${error.message}`;
  }
};
$("cvDownloadColabNotebook").onclick = (event) => {
  if (!characterVideoColabSettings?.public_base_url) {
    event.preventDefault();
    $("cvColabTokenStatus").textContent = "Save the public Studio URL before downloading the notebook.";
  }
};
$("cvLaunchColab").onclick = (event) => {
  if (!characterVideoColabSettings?.public_base_url) {
    event.preventDefault();
    $("cvColabTokenStatus").textContent = "Save the public Studio URL before launching Colab.";
  }
};
$("cvRefreshColabLogs").onclick = async () => {
  const button = $("cvRefreshColabLogs");
  button.disabled = true;
  try {
    await refreshCharacterVideoColabLogs();
  } catch (error) {
    $("cvColabLogStatus").textContent = `✗ ${error.message}`;
  } finally {
    button.disabled = false;
  }
};
$("cvCreateColabToken").onclick = async () => {
  if (characterVideoColabSettings?.worker_token_configured
      && !confirm("Rotate the Colab worker token? Any notebook using the old token will stop claiming new jobs.")) return;
  const result = await API.post("/api/character-videos/colab/worker-token", {});
  if (!result.ok) {
    $("cvColabTokenStatus").textContent = `✗ ${result.error || "Could not create token"}`;
    return;
  }
  $("cvColabWorkerToken").value = result.token;
  characterVideoColabSettings = { ...(characterVideoColabSettings || {}), worker_token_configured: true };
  $("cvColabTokenStatus").textContent = "Token created. Copy it once to Colab Secrets; the Studio stores only its hash.";
};
$("cvCopyColabToken").onclick = async () => {
  const token = $("cvColabWorkerToken").value;
  if (!token) {
    $("cvColabTokenStatus").textContent = "Create a token first; it cannot be retrieved later.";
    return;
  }
  try {
    await navigator.clipboard.writeText(token);
    $("cvColabTokenStatus").textContent = "Worker token copied. Save it once in Colab Secrets as STUDIO_WORKER_TOKEN.";
  } catch (_) {
    $("cvColabTokenStatus").textContent = "Clipboard access was denied; select and copy the token field manually.";
  }
};
$("cvManageShorts").onclick = () => switchPage("shorts");
$("cvManageSocial").onclick = () => switchPage("socialmedia");

$("cvUploadReference").onclick = async () => {
  const profileId = $("cvProfileId").value;
  const file = $("cvReferenceFile").files[0];
  if (!profileId) { flash($("cvReferenceMessage"), "Save the profile before adding reference files."); return; }
  if (!file) { flash($("cvReferenceMessage"), "Choose an image or audio file first."); return; }
  if (!$("cvReferenceAuthorized").checked) { flash($("cvReferenceMessage"), "Confirm you own or are authorized to use this reference."); return; }
  const form = new FormData();
  form.append("kind", $("cvReferenceKind").value);
  form.append("character_name", $("cvReferenceCharacter").value.trim());
  form.append("movement_type", $("cvMovementType").value);
  form.append("authorized", "true");
  form.append("file", file);
  const result = await API.postForm(`/api/character-videos/profiles/${encodeURIComponent(profileId)}/references`, form);
  if (!result.ok) { flash($("cvReferenceMessage"), `✗ ${result.error}`); return; }
  $("cvReferenceFile").value = "";
  $("cvReferenceCharacter").value = "";
  $("cvReferenceAuthorized").checked = false;
  updateCharacterVideoReferenceFields();
  flash($("cvReferenceMessage"), "✓ Private authorized reference saved");
  await refreshCharacterVideoPage();
  const profile = (characterVideoData?.profiles || []).find(item => item.id === profileId);
  if (profile) renderCharacterVideoReferences(profile);
};

$("cvSaveProvider").onclick = async () => {
  const allowPaid = $("cvAllowPaid").checked;
  const confirmed = $("cvPaidConfirm").checked;
  if (allowPaid && !confirmed) {
    flash($("cvProviderStatus"), "Confirm that billable API calls can incur charges before enabling them.");
    return;
  }
  const result = await API.post("/api/character-videos/provider-settings", {
    script_key_id: $("cvScriptKeySelect").value,
    video_key_id: $("cvVideoKeySelect").value,
    selected_model_id: $("cvModelSelect").value,
    public_base_url: $("cvPublicBaseUrl").value.trim(),
    allow_paid_models: allowPaid,
    confirm_paid_models: confirmed,
  });
  if (!result.ok) { flash($("cvProviderStatus"), `✗ ${result.error}`); return; }
  $("cvOpenRouterKey").value = "";
  flash($("cvProviderStatus"), `✓ Saved · ${result.free_only ? "free-only mode" : "billable models explicitly enabled"}`);
  await refreshCharacterVideoPage();
};

$("cvRefreshModels").onclick = async () => {
  const list = $("cvProviderModels");
  list.innerHTML = "<p class='hint'>Checking current model catalog and prices…</p>";
  try {
    const result = await API.get("/api/character-videos/providers");
    if (!result.ok) throw new Error(result.error || "Model discovery failed");
    const models = result.models || [];
    const savedModelId = $("cvModelSelect").dataset.savedModelId || "";
    const allowPaid = $("cvAllowPaid").checked;
    $("cvModelSelect").innerHTML = `<option value="">Choose an eligible model</option>${models.map(model => {
      const eligible = allowPaid ? model.eligible_billable_reference_video : model.eligible_free_reference_video;
      const prices = Object.entries(model.pricing_skus || {}).map(([sku, price]) => `${sku}: ${price}`).join(" · ");
      return `<option value="${esc(model.id)}" ${eligible ? "" : "disabled"}>${esc(model.name)} · ${esc(prices || "price unknown")}${eligible ? "" : " · not eligible"}</option>`;
    }).join("")}`;
    if ([...$("cvModelSelect").options].some(option => option.value === savedModelId)) {
      $("cvModelSelect").value = savedModelId;
    }
    list.innerHTML = `<p class="hint">${result.free_reference_models || 0} model(s) currently pass free + explicit reference checks out of ${models.length}. Models are displayed for transparency; this does not start generation.</p>` + models.map(model => {
      const prices = Object.entries(model.pricing_skus || {}).map(([sku, price]) => `${sku}: ${price}`).join(" · ");
      const caps = model.capabilities || {};
      const reference = caps.reference_conditioning ? "reference input: supported" : "reference input: not verified";
      const duration = Array.isArray(caps.supported_durations) ? caps.supported_durations.join(", ") + " sec" : "duration: unknown";
      return `<div class="cv-model-row"><strong>${esc(model.name)}</strong><span class="small">${esc(model.id)}</span><span class="small">${esc(prices || "price: unknown")} · ${esc(reference)} · ${esc(duration)} · ${caps.cost_verified_zero ? "verified $0" : "not free-eligible"}</span></div>`;
    }).join("") || "<p class='hint'>No video models returned by the provider.</p>";
  } catch (error) {
    list.innerHTML = `<p class="bad-text">${esc(error.message)}</p>`;
  }
};

$("cvAllowPaid").onchange = () => $("cvRefreshModels").click();

$("cvClearApiKey").onclick = async () => {
  const result = await API.post("/api/character-videos/provider-settings", {
    clear_api_key: true, selected_model_id: $("cvModelSelect").value,
    script_key_id: "", video_key_id: "",
    public_base_url: $("cvPublicBaseUrl").value.trim(),
    allow_paid_models: false, confirm_paid_models: false,
  });
  flash($("cvProviderStatus"), result.ok ? "✓ Character-video key selections cleared; free-only mode enabled" : `✗ ${result.error}`);
  await refreshCharacterVideoPage();
};
