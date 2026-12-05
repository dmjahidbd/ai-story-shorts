const API = {
  base: window.location.origin,
  get: (p) => fetch(API.base + p).then((r) => r.json()),
  post: (p, body) => fetch(API.base + p, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => r.json()),
  del: (p) => fetch(API.base + p, { method: "DELETE" }).then((r) => r.json()),
};

const $ = (id) => document.getElementById(id);
let logLen = 0;
let settingsTouched = false;
let notificationSettingsLoaded = false;

/* ---------------- wizard ---------------- */
function wGoto(step) {
  document.querySelectorAll(".wstep").forEach((el) => {
    el.classList.toggle("hidden", el.dataset.step !== String(step));
  });
  document.querySelectorAll("#wizardSteps li").forEach((li, i) => {
    li.classList.toggle("on", i < step);
  });
  if (step === 4) wRenderChecklist();
}

let wChoseOffline = false;

async function wRefresh() {
  const s = await API.get("/api/setup");
  renderKeyList($("wKeyList"), (await API.get("/api/keys")).keys);
  $("wNext1").disabled = !(s.text_provider || s.gemini);
  $("wNext2").disabled = !s.youtube && !wChoseOffline;
  $("wConnectYt").disabled = !s.youtube_secret || s.youtube;
  if (s.youtube) $("wYtMsg").textContent = "✓ YouTube connected";
  if (wChoseOffline) $("wYtMsg").textContent = "Offline mode selected — videos will be saved on your Mac.";
  return s;
}

$("wOffline").addEventListener("click", async () => {
  await API.post("/api/mode", { mode: "offline" });
  wChoseOffline = true;
  $("wNext2").disabled = false;
  $("wYtMsg").textContent = "Offline mode selected — videos will be saved on your Mac.";
});

function wRenderChecklist() {
  API.get("/api/setup").then((s) => {
    const items = [
      ["Text generation API key", s.text_provider || s.gemini],
      ["YouTube channel or offline mode", s.youtube || wChoseOffline],
      ["Schedule saved", s.schedule],
    ];
    $("wChecklist").innerHTML = items.map(([label, ok]) =>
      `<li class="${ok ? "ok" : "bad"}">${ok ? "✓" : "✗"} ${label}</li>`).join("");
    const allOk = items.every(([, ok]) => ok);
    $("wFinish").disabled = !allOk;
    $("wFinish").textContent = allOk
      ? "Create my first video now"
      : "Finish the steps above first";
  });
}

$("openWizard").addEventListener("click", () => {
  $("wizard").classList.remove("hidden");
  wGoto(1);
  wRefresh();
});
document.querySelectorAll("[data-goto]").forEach((btn) => {
  btn.addEventListener("click", () => wGoto(parseInt(btn.dataset.goto, 10)));
});

$("wTestKey").addEventListener("click", async () => {
  const key = $("wKey").value.trim();
  if (!key) return;
  $("wKeyMsg").textContent = "Testing key...";
  const res = await API.post("/api/test_key", { key });
  if (res.ok) {
    await API.post("/api/keys", { key, label: "main key" });
    $("wKeyMsg").textContent = "✓ Key works and was saved.";
    $("wKey").value = "";
    wRefresh();
  } else {
    $("wKeyMsg").textContent = `✗ ${res.error || "Test failed"}`;
  }
});
$("wKey").addEventListener("keydown", (e) => { if (e.key === "Enter") $("wTestKey").click(); });
$("wAddFreemodelKey").addEventListener("click", async () => {
  const key = $("wFreemodelKey").value.trim();
  if (!key) return;
  const btn = $("wAddFreemodelKey");
  btn.disabled = true;
  $("wFreemodelKeyMsg").textContent = "Testing FreeModel key...";
  try {
    const res = await API.post("/api/freemodel-key", {
      key,
      model: $("wFreemodelModel").value.trim(),
    });
    $("wFreemodelKeyMsg").textContent = res.ok
      ? "✓ FreeModel key works and was saved. It will be selected automatically if no other text provider is configured."
      : `✗ ${res.error || "Could not save FreeModel key"}`;
    if (res.ok) {
      $("wFreemodelKey").value = "";
      await wRefresh();
    }
  } catch (e) {
    $("wFreemodelKeyMsg").textContent = "Could not test FreeModel key. Check the connection and try again.";
  } finally {
    btn.disabled = false;
  }
});
$("wFreemodelKey").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("wAddFreemodelKey").click();
});

$("wUploadSecret").addEventListener("click", async () => {
  const f = $("wSecret").files[0];
  if (!f) { $("wSecretMsg").textContent = "Pick the downloaded JSON file first."; return; }
  const content = await f.text();
  const res = await API.post("/api/youtube/secret", { content });
  $("wSecretMsg").textContent = res.ok ? "✓ client_secret.json saved" : `✗ ${res.error}`;
  if (res.ok) wRefresh();
});

$("wConnectYt").addEventListener("click", async () => {
  const res = await API.post("/api/youtube/auth", {});
  if (!res.ok) { $("wYtMsg").textContent = `✗ ${res.error}`; return; }
  wChoseOffline = false;
  $("wYtMsg").textContent = "Browser window opened — finish the Google sign-in, then press Continue.";
  setInterval(async () => {
    const s = await API.get("/api/setup");
    if (s.youtube) {
      $("wYtMsg").textContent = "✓ YouTube connected";
      $("wNext2").disabled = false;
    }
  }, 3000);
});

$("wSave3").addEventListener("click", async () => {
  const current = await API.get("/api/status");
  await API.post("/api/settings", {
    language: $("wLang").value,
    niche: $("wNiche").value,
    interval_minutes: parseInt($("wInterval").value, 10),
    script_provider: current.settings.script_provider || "gemini",
    freemodel_model: current.freemodel_model || "gpt-6-luna",
    image_provider: current.settings.image_provider || "stock",
    nvidia_image_model: current.nvidia_image_model || "black-forest-labs/flux.1-schnell",
  });
});

$("wFinish").addEventListener("click", async () => {
  await API.post("/api/setup_done", {});
  $("wizard").classList.add("hidden");
  await API.post("/api/generate", {});
  refreshStatus();
});
$("wSkip").addEventListener("click", async () => {
  await API.post("/api/setup_done", {});
  $("wizard").classList.add("hidden");
});

/* ---------------- main panel ---------------- */
function fmtWhen(ts) {
  if (!ts) return "";
  const ms = ts * 1000 - Date.now();
  if (ms <= 0) return "soon";
  const m = Math.round(ms / 60000);
  if (m < 60) return `next in ~${m} min`;
  const h = Math.floor(m / 60);
  return `next in ~${h}h ${m % 60}m`;
}

function fmtDur(s) {
  if (!s) return "—";
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.round(s % 60)).padStart(2, "0")}`;
}

function renderKeyList(ul, keys) {
  ul.innerHTML = "";
  if (!keys.length) {
    ul.innerHTML = "<li style='color:var(--muted);font-size:0.8rem'>No keys yet.</li>";
    return;
  }
  keys.forEach((k) => {
    const li = document.createElement("li");
    const span = document.createElement("span");
    span.innerHTML = `<strong>${k.label}</strong> <span class="mono">${k.masked}</span>`;
    const del = document.createElement("button");
    del.className = "key-del";
    del.textContent = "✕";
    del.onclick = async () => { await API.del(`/api/keys/${k.id}`); refreshAll(); };
    li.appendChild(span);
    li.appendChild(del);
    ul.appendChild(li);
  });
}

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
  $("notifyTelegramEnabled").checked = !!telegram.enabled;
  $("notifyTelegramChat").value = telegram.chat_id || "";
  $("notifyWhatsappEnabled").checked = !!whatsapp.enabled;
  $("notifyTwilioSid").value = whatsapp.account_sid || "";
  $("notifyWhatsappFrom").value = whatsapp.from_number || "";
  $("notifyWhatsappTo").value = whatsapp.to_number || "";
  notificationSettingsLoaded = true;
}

async function refreshStatus() {
  try {
    const s = await API.get("/api/status");
    renderNotificationSettings(s.notifications);
    const notificationStatus = s.notifications || {};
    const activeNotifications = Object.entries(notificationStatus)
      .filter(([, channel]) => channel.enabled && channel.configured)
      .map(([name]) => name);
    $("notificationSettingsStatus").textContent = activeNotifications.length
      ? `Enabled alerts: ${activeNotifications.join(", ")}.`
      : "No complete notification channel is enabled; critical failures will only appear in the Studio log.";
    $("statusPill").textContent = s.running ? "running" : "idle";
    $("statusPill").className = "pill " + (s.running ? "pill-running" : "pill-idle");
    $("nextRun").textContent = s.running ? "generating video…" : fmtWhen(s.next_run);
    $("generateBtn").disabled = s.running;

    if (s.last_upload_error) {
      $("alert").classList.remove("hidden");
      $("alert").textContent = `⚠ Upload remains pending: ${s.last_upload_error}. Check the Studio log for details.`;
    } else if (s.last_outcome && s.last_outcome.startsWith("failed")) {
      $("alert").classList.remove("hidden");
      $("alert").textContent = `⚠ Last run had a problem: ${s.last_outcome} — details in the Studio log below.`;
    } else {
      $("alert").classList.add("hidden");
    }

    if (!settingsTouched) {
      $("language").value = s.settings.language;
      $("niche").value = s.settings.niche;
      $("interval").value = String(s.settings.interval_minutes);
      $("scriptProvider").value = s.settings.script_provider || "gemini";
      $("imageProvider").value = s.settings.image_provider || "stock";
    }
    const freemodelKey = s.freemodel_key || {};
    $("freemodelKeyStatus").textContent = freemodelKey.configured
      ? `Saved FreeModel key: ${freemodelKey.masked}`
      : "No FreeModel key saved.";
    if (!settingsTouched && document.activeElement !== $("freemodelModel")) {
      $("freemodelModel").value = s.freemodel_model || "gpt-6-luna";
    }
    $("removeFreemodelKey").classList.toggle("hidden", !freemodelKey.configured);
    $("scriptProvider").querySelector('option[value="freemodel"]').disabled = !freemodelKey.configured;
    const nvidiaKey = s.nvidia_key || {};
    $("nvidiaKeyStatus").textContent = nvidiaKey.configured
      ? `Saved NVIDIA key: ${nvidiaKey.masked}`
      : "No NVIDIA key saved.";
    if (document.activeElement !== $("nvidiaModel")) {
      $("nvidiaModel").value = s.nvidia_model || "nvidia/nemotron-3.5-bolt-e4b";
    }
    if (!settingsTouched && document.activeElement !== $("nvidiaImageModel")) {
      $("nvidiaImageModel").value = s.nvidia_image_model || "black-forest-labs/flux.1-schnell";
    }
    $("removeNvidiaKey").classList.toggle("hidden", !nvidiaKey.configured);
    $("scriptProvider").querySelector('option[value="nvidia"]').disabled = !nvidiaKey.configured;
    $("imageProvider").querySelector('option[value="nvidia"]').disabled = !nvidiaKey.configured;
    $("ytStatus").textContent = s.mode === "offline"
      ? "Offline mode — videos are saved on your Mac, not uploaded."
      : `Uploading to: ${s.channels.find((c) => c.id === s.mode)?.name || "channel"}`;

    // upload destination select
    const sel = $("modeSelect");
    sel.innerHTML = '<option value="offline">Offline — save on this Mac only</option>';
    s.channels.forEach((ch) => {
      const o = document.createElement("option");
      o.value = ch.id;
      o.textContent = ch.name + (ch.connected ? "" : " (not connected)");
      sel.appendChild(o);
    });
    if (![...sel.options].some((o) => o.value === s.mode)) sel.value = "offline";
    else sel.value = s.mode;

    // channel list
    const ul = $("channelList");
    ul.innerHTML = "";
    if (!s.channels.length) {
      ul.innerHTML = "<li style='color:var(--muted);font-size:0.8rem'>No channels yet — offline mode active.</li>";
    }
    s.channels.forEach((ch) => {
      const li = document.createElement("li");
      const span = document.createElement("span");
      span.innerHTML = `<strong>${ch.name}</strong> <span class="mono">${ch.connected ? "✓ connected" : "waiting for sign-in…"}</span>`;
      const del = document.createElement("button");
      del.className = "key-del";
      del.textContent = "✕";
      del.title = "Remove";
      del.onclick = async () => {
        await API.del(`/api/channels/${ch.id}`);
        refreshAll();
      };
      li.appendChild(span);
      li.appendChild(del);
      ul.appendChild(li);
    });
    renderKeyList($("keyList"), s.keys);
  } catch (e) {
    $("statusPill").textContent = "offline";
  }
}

async function refreshUsage() {
  try {
    const u = await API.get("/api/usage");
    const g = u.gemini;
    $("uGemini").textContent = g.requests_today;
    $("uGeminiSub").textContent = `of ~${g.estimated_daily_per_key} per key/day, ${g.keys_total} key(s)`;
    $("uYt").textContent = u.youtube.uploads_today;
    $("uVideos").textContent = (await API.get("/api/videos")).videos.length;
    $("uVideosSub").textContent = "total in library";
    const rows = $("uKeyRows");
    rows.innerHTML = "";
    Object.entries(g.per_key).forEach(([k, d]) => {
      const li = document.createElement("li");
      li.innerHTML = `<span>${k}: <strong>${d.requests}</strong> requests` +
        (d.errors ? ` <span class="bad-text">${d.errors} errors</span>` : " ✓") +
        (d.last_error ? `<span class="muted small"> — ${d.last_error}</span>` : "");
      rows.appendChild(li);
    });
  } catch (e) { /* ignore */ }
}

async function refreshVideos() {
  try {
    const v = await API.get("/api/videos");
    const rows = $("videoRows");
    rows.innerHTML = "";
    $("videoEmpty").className = v.videos.length ? "hint hidden" : "hint";
    v.videos.forEach((x) => {
      const tr = document.createElement("tr");
      const status = x.uploaded
        ? `<td class="tag-up">✓ <a href="https://youtu.be/${x.youtube_id}" target="_blank" rel="noopener">uploaded</a>${x.channel ? `<span class="muted small"> (${x.channel})</span>` : ""}</td>`
        : x.offline
          ? `<td class="tag-off">saved offline</td>`
          : `<td class="tag-pending">pending upload</td>`;
      tr.innerHTML = `<td class="date">${x.date}</td>
        <td class="title-cell">${x.title}<span class="topic-cell">${x.topic}</span></td>
        <td class="num">${fmtDur(x.duration)}</td>${status}`;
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
      box.textContent = text;
      box.scrollTop = box.scrollHeight;
      logLen = text.length;
    }
  } catch (e) { /* ignore */ }
}

["language", "niche", "interval", "scriptProvider", "freemodelModel", "imageProvider", "nvidiaImageModel"].forEach((id) => {
  $(id).addEventListener("change", () => { settingsTouched = true; });
});

$("modeSelect").addEventListener("change", async () => {
  const res = await API.post("/api/mode", { mode: $("modeSelect").value });
  if (!res.ok) alert(res.error || "Failed");
  refreshStatus();
});

$("addChannel").addEventListener("click", async () => {
  const name = $("newChannelName").value.trim();
  if (!name) return;
  const res = await API.post("/api/channels", { name });
  $("channelMsg").textContent = res.ok
    ? "Browser window opened — finish the sign-in for this channel."
    : (res.error || "Failed");
  if (res.ok) {
    $("newChannelName").value = "";
    const t = setInterval(async () => {
      const s = await API.get("/api/status");
      const ch = s.channels.find((c) => c.id === res.id);
      if (ch && ch.connected) {
        clearInterval(t);
        $("channelMsg").textContent = `✓ ${ch.name} connected`;
        refreshAll();
      }
    }, 3000);
    setTimeout(() => { clearInterval(t); $("channelMsg").textContent = ""; }, 120000);
  }
});

$("saveSettings").addEventListener("click", async () => {
  const btn = $("saveSettings");
  btn.disabled = true;
  try {
    const res = await API.post("/api/settings", {
      language: $("language").value,
      niche: $("niche").value,
      interval_minutes: parseInt($("interval").value, 10),
      script_provider: $("scriptProvider").value,
      freemodel_model: $("freemodelModel").value.trim(),
      image_provider: $("imageProvider").value,
      nvidia_image_model: $("nvidiaImageModel").value.trim(),
    });
    if (!res.ok) {
      alert(res.error || "Failed to save settings");
      return;
    }
    settingsTouched = false;
    await refreshStatus();
  } finally {
    btn.disabled = false;
  }
});

$("addKey").addEventListener("click", async () => {
  const key = $("newKey").value.trim();
  const label = $("newKeyLabel").value.trim();
  if (!key) return;
  const res = await API.post("/api/keys", { key, label });
  $("keyMsg").textContent = res.ok ? "Key added." : (res.error || "Failed");
  if (res.ok) { $("newKey").value = ""; $("newKeyLabel").value = ""; }
  refreshAll();
  setTimeout(() => { $("keyMsg").textContent = ""; }, 4000);
});
$("newKey").addEventListener("keydown", (e) => { if (e.key === "Enter") $("addKey").click(); });

$("addNvidiaKey").addEventListener("click", async () => {
  const key = $("nvidiaKey").value.trim();
  if (!key) return;
  const btn = $("addNvidiaKey");
  btn.disabled = true;
  $("nvidiaKeyMsg").textContent = "Testing NVIDIA key...";
  try {
    const res = await API.post("/api/nvidia-key", {
      key,
      model: $("nvidiaModel").value.trim(),
    });
    $("nvidiaKeyMsg").textContent = res.ok
      ? "✓ NVIDIA key works and was saved. Select NVIDIA in Settings to use it."
      : `✗ ${res.error || "Could not save NVIDIA key"}`;
    if (res.ok) {
      $("nvidiaKey").value = "";
      await refreshAll();
    }
  } catch (e) {
    $("nvidiaKeyMsg").textContent = "Could not test NVIDIA key. Check the connection and try again.";
  } finally {
    btn.disabled = false;
  }
});
$("nvidiaKey").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("addNvidiaKey").click();
});
$("addFreemodelKey").addEventListener("click", async () => {
  const key = $("freemodelKey").value.trim();
  if (!key) return;
  const btn = $("addFreemodelKey");
  btn.disabled = true;
  $("freemodelKeyMsg").textContent = "Testing FreeModel key...";
  try {
    const res = await API.post("/api/freemodel-key", {
      key,
      model: $("freemodelModel").value.trim(),
    });
    $("freemodelKeyMsg").textContent = res.ok
      ? "✓ FreeModel key works and was saved. Select FreeModel in Settings to use it."
      : `✗ ${res.error || "Could not save FreeModel key"}`;
    if (res.ok) {
      $("freemodelKey").value = "";
      await refreshAll();
    }
  } catch (e) {
    $("freemodelKeyMsg").textContent = "Could not test FreeModel key. Check the connection and try again.";
  } finally {
    btn.disabled = false;
  }
});
$("freemodelKey").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("addFreemodelKey").click();
});
$("removeFreemodelKey").addEventListener("click", async () => {
  const res = await API.del("/api/freemodel-key");
  $("freemodelKeyMsg").textContent = res.ok ? "FreeModel key removed." : "Could not remove FreeModel key.";
  if (res.ok) await refreshAll();
});
$("removeNvidiaKey").addEventListener("click", async () => {
  const res = await API.del("/api/nvidia-key");
  $("nvidiaKeyMsg").textContent = res.ok ? "NVIDIA key removed." : "Could not remove NVIDIA key.";
  if (res.ok) await refreshAll();
});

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

$("generateBtn").addEventListener("click", async () => {
  const res = await API.post("/api/generate", {});
  if (!res.ok) alert(res.error || "Failed");
  refreshStatus();
});

$("uploadBtn").addEventListener("click", async () => {
  const res = await API.post("/api/upload", {});
  if (!res.ok) alert(res.error || "Failed");
  refreshAll();
});

async function refreshAll() {
  await refreshStatus();
  await refreshUsage();
  await refreshVideos();
  await refreshLogs();
}

async function loop() {
  await refreshAll();
  setTimeout(loop, 5000);
}

/* first load: show wizard if setup not done */
API.get("/api/setup").then((s) => {
  if (!s.setup_done) {
    $("wizard").classList.remove("hidden");
    wGoto(1);
    wRefresh();
  }
});

loop();
