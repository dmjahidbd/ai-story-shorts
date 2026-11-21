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
  del: (p) => fetch(p, { method: "DELETE" }).then(_json),
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let ST = null;            // last /api/status
let logLen = 0;
let aiTouched = false;
let channelSig = "";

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
function fmtInterval(m) {
  if (m < 60) return `Every ${m} minutes`;
  if (m === 60) return "Every hour";
  if (m < 1440) return `Every ${m / 60} hours`;
  if (m === 1440) return "Daily";
  if (m === 10080) return "Weekly";
  return `Every ${m / 1440} days`;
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
  const res = await API.post("/api/channels", { name, youtube: true });
  if (!res.ok) { $("wYtMsg").textContent = `✗ ${res.error}`; return; }
  $("wChannelName").value = "";
  startSignIn(res.id, res, $("wYtMsg"));
};

// YouTube sign-in in a popup window. With a Web OAuth client (or on localhost) Google
// returns to /oauth2callback, which tells this page and closes the popup by itself.
// Otherwise Google ends on a "localhost" page: the dialog asks to paste that address.
function openPopup(url) {
  const w = 520, h = 680;
  const left = window.screenX + Math.max(0, (window.outerWidth - w) / 2);
  const top = window.screenY + Math.max(0, (window.outerHeight - h) / 2);
  return window.open(url, "ytSignIn", `popup=yes,width=${w},height=${h},left=${left},top=${top}`);
}

function closeOAuthDialog() { document.getElementById("oauthModal")?.remove(); }

function oauthDialog(cid, res, msgEl) {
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
        <p class="hint">This window closes by itself when it's done.</p>
        <div class="spinner-row"><span class="spinner"></span> Waiting for Google…</div>` : `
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
  m.querySelector(".modal-x").onclick = closeOAuthDialog;
  m.querySelector(".reopen").onclick = (e) => { e.preventDefault(); openPopup(res.auth_url); };
  const done = (name) => {
    closeOAuthDialog();
    msgEl.textContent = `✓ ${name || "Channel"} connected to YouTube`;
    channelSig = ""; refreshAll();
  };
  if (auto) {
    const onMsg = (ev) => {
      if (ev.origin !== location.origin || ev.data?.type !== "yt-signin") return;
      window.removeEventListener("message", onMsg);
      if (ev.data.ok) done(ev.data.channel); else err.textContent = `✗ ${ev.data.error}`;
    };
    window.addEventListener("message", onMsg);
    watchConnect(cid, msgEl, () => done());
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
  const pop = openPopup(res.auth_url);
  oauthDialog(cid, res, msgEl);
  if (!pop) {
    const e = document.querySelector("#oauthModal .oauth-err");
    if (e) e.textContent = "Your browser blocked the popup — click “Open Google sign-in again” below.";
  }
}

function watchConnect(cid, msgEl, onDone) {
  const t = setInterval(async () => {
    if (onDone && !document.getElementById("oauthModal")) { clearInterval(t); return; }
    const s = await API.get("/api/channels");
    const ch = s.channels.find((c) => c.id === cid);
    if (ch && ch.connected && (!onDone || ch.connected_at !== undefined || true)) {
      clearInterval(t);
      if (onDone) { onDone(); return; }
      msgEl.textContent = `✓ ${ch.name} connected`;
      channelSig = "";
      refreshAll();
    }
  }, 3000);
  setTimeout(() => clearInterval(t), 300000);
}

/* ---------------- keys ---------------- */
function renderKeyList(ul, keys) {
  ul.innerHTML = keys.length ? "" : "<li class='empty'>No keys yet.</li>";
  keys.forEach((k) => {
    const li = document.createElement("li");
    li.innerHTML = `<span><span class="tag">${esc(providerLabel(k.provider))}</span> <strong>${esc(k.label)}</strong> <span class="mono">${esc(k.masked)}</span></span>`;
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
$("addKey").onclick = async () => {
  const key = $("newKey").value.trim();
  if (!key) return;
  $("addKey").disabled = true;
  $("keyMsg").textContent = "Testing key…";
  try {
    const res = await API.post("/api/keys", {
      key, label: $("newKeyLabel").value.trim(), provider: $("newKeyProvider").value, test: true,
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
};

/* ---------------- AI settings ---------------- */
["scriptProvider", "scriptFallback", "imageProvider", "mGemini", "mOpenai", "mAnthropic",
  "iPollinations", "iGemini", "iOpenai", "renderBackend", "remoteUrl", "remoteToken", "musicMode", "musicVolume"].forEach((id) => {
  $(id).addEventListener("input", () => { aiTouched = true; });
  $(id).addEventListener("change", () => { aiTouched = true; });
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
    const n = s.keys.filter((k) => k.provider === p).length;
    return [p, `${providerLabel(p)} — ${n ? n + " key(s)" : (s.keyless.includes(p) ? "free, no key needed" : "no key yet")}`];
  }));
  $("scriptProvider").innerHTML = options(scriptNames, s.settings.script_provider);
  $("scriptFallback").checked = s.settings.script_fallback;
  $("imageProvider").innerHTML = options(s.image_providers, s.settings.image_provider);
  const sm = s.settings.script_models, im = s.settings.image_models;
  $("mGemini").value = sm.gemini || ""; $("mOpenai").value = sm.openai || ""; $("mAnthropic").value = sm.anthropic || "";
  $("iPollinations").value = im.pollinations || ""; $("iGemini").value = im.gemini || ""; $("iOpenai").value = im.openai || "";
}
$("saveAi").onclick = async () => {
  const res = await API.post("/api/settings", {
    script_provider: $("scriptProvider").value,
    script_fallback: $("scriptFallback").checked,
    script_models: { gemini: $("mGemini").value, openai: $("mOpenai").value, anthropic: $("mAnthropic").value },
    image_provider: $("imageProvider").value,
    image_models: { pollinations: $("iPollinations").value, gemini: $("iGemini").value, openai: $("iOpenai").value },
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

$("testRemote").onclick = async () => {
  $("aiMsg").textContent = "Testing server… (save settings first if you changed the URL)";
  const res = await API.post("/api/render/test");
  flash($("aiMsg"), res.ok ? "✓ Server reachable and its ffmpeg can render captions" : `✗ ${res.error}`, 10000);
};

/* ---------------- channels ---------------- */
function channelStatusText(ch) {
  const parts = [];
  if (ch.youtube) parts.push(ch.connected ? "✓ YouTube connected" : "⚠ not signed in");
  else parts.push("saves on Mac only");
  if (ch.running) parts.push("● generating now");
  else if (ch.queued) parts.push("queued");
  else if (ch.enabled) parts.push(`next video ${fmtWhen(ch.next_run) || "after first interval"}`);
  else parts.push("paused");
  return parts.join(" · ");
}

function renderChannels(s) {
  const sig = JSON.stringify(s.channels.map((c) => [c.id, c.connected, c.youtube]));
  const box = $("channelCards");
  if (sig === channelSig) {   // only refresh the status lines — don't wipe edits
    s.channels.forEach((ch) => {
      const el = box.querySelector(`[data-cid="${ch.id}"] .ch-status`);
      if (el) el.textContent = channelStatusText(ch);
    });
    return;
  }
  channelSig = sig;
  box.innerHTML = s.channels.length ? "" : "<p class='hint'>No channels yet — add one below.</p>";
  const intervals = Object.fromEntries(s.interval_options.map((m) => [String(m), fmtInterval(m)]));
  const scriptOpts = { "": "Use global setting", ...Object.fromEntries(s.script_providers.map((p) => [p, providerLabel(p)])) };
  const imageOpts = { "": "Use global setting", ...s.image_providers };
  s.channels.forEach((ch) => {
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
        <div class="field"><label>Niche</label><select class="ch-niche">${options(s.niches, ch.niche)}</select></div>
        <div class="field"><label>Language</label><select class="ch-language">${options(s.languages, ch.language)}</select></div>
        <div class="field"><label>How often</label><select class="ch-interval">${options(intervals, String(ch.interval_minutes))}</select></div>
        <div class="field"><label>Video length</label><select class="ch-length">${options(s.length_options, ch.length || "long")}</select></div>
        <div class="field ${ch.youtube ? "" : "hidden"}"><label>YouTube visibility</label>
          <select class="ch-privacy">${options({ public: "Public", unlisted: "Unlisted", private: "Private" }, ch.privacy)}</select></div>
      </div>
      <div class="field ch-custom ${ch.niche === "custom" ? "" : "hidden"}">
        <label>Describe your niche</label>
        <input class="ch-custom-niche" type="text" value="${esc(ch.custom_niche)}" placeholder="e.g. space facts and astronomy mysteries for teens">
      </div>
      <details class="adv"><summary>Advanced</summary>
        <div class="ch-grid">
          <div class="field"><label>Script provider</label><select class="ch-script">${options(scriptOpts, ch.script_provider || "")}</select></div>
          <div class="field"><label>Image provider</label><select class="ch-image">${options(imageOpts, ch.image_provider || "")}</select></div>
        </div>
        <label class="check ${ch.youtube ? "" : "hidden"}"><input type="checkbox" class="ch-kids" ${ch.made_for_kids ? "checked" : ""}>
          Made for kids (required by YouTube if your audience is children)</label>
      </details>
      <div class="ch-actions">
        <button class="btn btn-primary ch-save">Save</button>
        <button class="btn ch-gen">Generate now</button>
        <button class="btn ch-connect">${ch.youtube ? (ch.connected ? "Re-sign in" : "Sign in to YouTube") : "Connect YouTube"}</button>
        <button class="btn btn-danger ch-del">Delete</button>
      </div>
      <p class="ch-msg hint"></p>`;
    const q = (sel) => card.querySelector(sel);
    const msg = q(".ch-msg");
    q(".ch-niche").onchange = () => q(".ch-custom").classList.toggle("hidden", q(".ch-niche").value !== "custom");
    q(".ch-save").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}`, {
        name: q(".ch-name").value, enabled: q(".ch-enabled").checked, niche: q(".ch-niche").value,
        custom_niche: q(".ch-custom-niche").value, language: q(".ch-language").value,
        interval_minutes: parseInt(q(".ch-interval").value, 10), privacy: q(".ch-privacy").value,
        made_for_kids: q(".ch-kids").checked, script_provider: q(".ch-script").value,
        image_provider: q(".ch-image").value, length: q(".ch-length").value,
      });
      flash(msg, res.ok ? "✓ Saved" : `✗ ${res.error}`);
      channelSig = ""; refreshStatus();
    };
    q(".ch-gen").onclick = async () => {
      const res = await API.post("/api/generate", { channel_id: ch.id });
      flash(msg, res.ok ? (res.queued ? "Queued — starts after the current video." : "Started — watch the log.") : `✗ ${res.error}`);
      refreshStatus();
    };
    q(".ch-connect").onclick = async () => {
      const res = await API.post(`/api/channels/${ch.id}/connect`);
      startSignIn(ch.id, res, msg);
    };
    q(".ch-del").onclick = async () => {
      if (!confirm(`Delete channel "${ch.name}"? Its videos stay in app/output.`)) return;
      await API.del(`/api/channels/${ch.id}`);
      channelSig = ""; refreshAll();
    };
    box.appendChild(card);
  });
}

$("addChannel").onclick = async () => {
  const name = $("newChannelName").value.trim();
  if (!name) { flash($("channelMsg"), "Type a channel name first."); return; }
  const youtube = $("newChannelType").value === "yt";
  const res = await API.post("/api/channels", { name, youtube });
  if (!res.ok) { flash($("channelMsg"), `✗ ${res.error}`, 10000); return; }
  $("newChannelName").value = "";
  channelSig = "";
  if (youtube) {
    startSignIn(res.id, res, $("channelMsg"));
  } else flash($("channelMsg"), "✓ Channel added — set its niche and schedule above.");
  refreshAll();
};

/* ---------------- run / status ---------------- */
async function refreshStatus() {
  try {
    const s = await API.get("/api/status");
    ST = s;
    $("statusPill").textContent = s.running ? "running" : "idle";
    $("statusPill").className = "pill " + (s.running ? "pill-running" : "pill-idle");
    $("runInfo").textContent = s.running
      ? `generating for ${s.running_channel}${s.queue.length ? ` · ${s.queue.length} queued` : ""}`
      : "";
    $("cancelBtn").classList.toggle("hidden", !s.running && !s.queue.length);

    if (s.last_outcome && s.last_outcome.startsWith("failed")) {
      $("alert").classList.remove("hidden");
      $("alert").textContent = `⚠ Last run had a problem: ${s.last_outcome} — details in the Studio log.`;
    } else $("alert").classList.add("hidden");

    const sel = $("runChannel"), cur = sel.value;
    sel.innerHTML = s.channels.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
    if (s.channels.some((c) => c.id === cur)) sel.value = cur;

    const kp = $("newKeyProvider"), kcur = kp.value;
    kp.innerHTML = Object.entries(s.providers).map(([p, m]) =>
      `<option value="${p}">${esc(m.label)} — for ${m.uses.join(" & ")}</option>`).join("");
    if (kcur) kp.value = kcur;

    renderKeyList($("keyList"), s.keys);
    renderAi(s);
    renderChannels(s);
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
    Object.entries(u.api.per_key).forEach(([k, d]) => {
      const li = document.createElement("li");
      li.innerHTML = `<span>${esc(k)}: <strong>${d.requests}</strong> requests` +
        (d.errors ? ` <span class="bad-text">${d.errors} errors</span>` : " ✓") +
        (d.last_error ? `<span class="muted small"> — ${esc(d.last_error)}</span>` : "") + "</span>";
      rows.appendChild(li);
    });
  } catch (e) { /* ignore */ }
}

async function refreshVideos() {
  try {
    const v = await API.get("/api/videos");
    $("uVideos").textContent = v.videos.length;
    const rows = $("videoRows");
    rows.innerHTML = "";
    $("videoEmpty").className = v.videos.length ? "hint hidden" : "hint";
    const ytChannels = (ST?.channels || []).filter((c) => c.connected);
    v.videos.forEach((x) => {
      const tr = document.createElement("tr");
      let status;
      if (x.uploaded) {
        status = `<span class="tag-up">✓ <a href="https://youtu.be/${esc(x.youtube_id)}" target="_blank" rel="noopener">uploaded</a></span>` +
          (x.channel ? `<span class="muted small"> ${esc(x.channel)}</span>` : "");
      } else {
        status = `<span class="${x.offline ? "tag-off" : "tag-pending"}">${x.offline ? "on Mac" : "pending"}</span>`;
        if (ytChannels.length) {
          status += `<div class="up-to"><select>${ytChannels.map((c) =>
            `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("")}</select><button class="btn btn-small">Upload</button></div>`;
        }
      }
      tr.innerHTML = `<td class="date">${esc(x.date.replace("_", " "))}${x.made_for ? `<span class="topic-cell">for ${esc(x.made_for)}</span>` : ""}</td>
        <td class="title-cell"><a href="/api/video/${encodeURIComponent(x.date)}" target="_blank" rel="noopener">${esc(x.title)}</a>
          <span class="topic-cell">${esc(x.topic)}${x.images ? ` · images: ${esc([...new Set(x.images)].join(", "))}` : ""}</span></td>
        <td class="num">${fmtDur(x.duration)}</td><td>${status}</td>`;
      const btn = tr.querySelector(".up-to button");
      if (btn) {
        btn.onclick = async () => {
          btn.disabled = true; btn.textContent = "Uploading…";
          const res = await API.post(`/api/videos/${encodeURIComponent(x.date)}/upload`,
            { channel_id: tr.querySelector(".up-to select").value });
          if (!res.ok) alert(res.error);
          refreshVideos();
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

async function refreshAll() {
  await refreshStatus();
  await Promise.all([refreshUsage(), refreshVideos(), refreshLogs()]);
}
async function loop() {
  await refreshAll();
  setTimeout(loop, 5000);
}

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
    del.onclick = async () => { const r = await API.del(`/api/music/${encodeURIComponent(t)}`); renderMusic(r.tracks || []); };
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
  }
  $("musicFile").value = "";
  flash($("musicMsg"), "✓ Uploaded");
};
