# AI Story Shorts — Mac Edition

Fully automatic faceless YouTube Shorts, running on your Mac:
topic → Gemini script → voiceover → visuals → cinematic render → YouTube upload,
controlled from a web panel at http://localhost:8000.

## What's inside

```
ai-story-shorts/
├── setup.sh                 ← run this first (one time)
├── Start Panel.command      ← double-click to open the control panel
├── install_autostart.sh     ← make it run automatically at login
├── uninstall_autostart.sh
├── README.md                ← this file
└── app/
    ├── server.py            ← web panel + scheduler
    ├── pipeline.py          ← the video generator
    ├── youtube.py           ← YouTube upload (your own OAuth)
    ├── youtube_auth.py      ← one-time YouTube connection
    ├── config.json          ← niches, voice, video settings
    └── static/              ← the web panel frontend
```

## Setup — 10 minutes, one time

### Step 1 — Install
Open Terminal, then:

```bash
cd path/to/ai-story-shorts
bash setup.sh
```

Installs ffmpeg (via Homebrew if missing), Deno when Homebrew is available, and
all Python packages into a private `.venv`. Deno and yt-dlp's EJS scripts are
required for YouTube clipping downloads; they let yt-dlp solve YouTube's current
JavaScript challenge. Nothing is installed system-wide except Homebrew/ffmpeg/Deno.

### Step 2 — Open the panel
Double-click **Start Panel.command** (or `bash start_server.sh`). Your browser
opens the control panel. A setup wizard appears the first time and walks you
through everything below — you can reopen it any time with the **Setup**
button (top right).

### Step 3 — Gemini API key (wizard step 1)
1. Go to https://aistudio.google.com/apikey and create a key (free).
2. Google AI Pro subscribers: claim your monthly API credits first at
   https://aistudio.google.com/learn/claim-google-ai-plan-credits-in-ai-studio —
   they attach to your key and get used automatically.
3. Paste the key in the wizard — it's live-tested before saving. Add several
   keys for automatic failover.

### Step 4 — Connect YouTube (wizard step 2, one time, ~10 minutes)
The app uploads through your own Google account, so it needs an OAuth key:

1. Go to https://console.cloud.google.com → create a project (e.g. "story-shorts").
2. In "APIs & Services > Library", enable **YouTube Data API v3**.
3. In "APIs & Services > OAuth consent screen": choose External, add yourself
   as a test user, add the scope `.../auth/youtube.upload`.
4. In "APIs & Services > Credentials": Create Credentials → OAuth client ID →
   type **Desktop app** → Download JSON.
5. Upload that JSON file in the wizard, press **Connect YouTube**, and finish
   the Google sign-in in the browser window that opens.

The wizard marks each step green as it's completed; the "Create my first
video now" button unlocks when everything is connected.

### Multiple channels & offline mode
- **Upload destination** (Settings card) chooses where videos go:
  **Offline — save on this Mac only**, or any connected channel.
- **YouTube channels** card manages channels: type a name, click
  **Add channel** — a browser window opens; sign in with the Google account
  that owns that channel. Each channel keeps its own token
  (`token_<id>.json`). Add as many as you like.
- Offline mode still generates and renders everything — videos are saved in
  `app/output/YYYY-MM-DD/` and marked "saved offline" in the panel. Switch to
  a channel any time and press **Upload pending videos** to publish them.
- The videos table shows which channel each video went to.

### Step 5 — Usage & limits
The panel shows a **Usage today** card: Gemini requests today (per key, with
errors), YouTube uploads today vs the ~6/day API quota, and total videos.
If a run fails, a warning banner appears at the top with the reason — the
Studio log below the videos table has the full details.

## Daily automatic operation

Run once:

```bash
bash install_autostart.sh
```

The studio then starts at login and keeps running. It generates and uploads on
your configured interval (default: every hour) as long as your Mac is on.

**Important:** your Mac must be awake when videos are generated. For a daily
9:00 run, let your Mac wake itself (one time, in Terminal):

```bash
sudo pmset repeat wakeorpoweron MTWRFSU 08:50:00
```

Or: System Settings → Battery → Schedule → "Start up or wake" daily at 08:50.

## Where videos are stored

`app/output/YYYY-MM-DD/` — `final.mp4` plus `metadata.json` (title,
description, tags). Uploaded videos are tracked in `app/uploads.json` so
nothing is ever uploaded twice.

## Visual safety checks

The Shorts pipeline uses the local NudeNet detector to scan each scene image
before rendering. Images flagged for exposed nudity are replaced with a neutral
graphic; if the scanner is unavailable or errors, generation stops. The upload
queue scans the scene images again and keeps a video pending if the scan fails
or flags possible nudity. Install the dependency with `bash setup.sh` or
`pip install -r requirements.txt` before generating or uploading.

This detects nudity only and cannot guarantee full YouTube-policy compliance.
It does not review narration, metadata, thumbnails, violence, dangerous acts,
copyright, or other policy areas, and an automated detector can miss content.
Manually review every video before publishing.

## Troubleshooting

- **"YouTube not connected"** — redo step 4.
- **Upload fails with quota error** — Google's default YouTube API quota allows
  roughly 6 uploads per day. Keep the interval at daily, or request a quota
  increase in Google Cloud Console.
- **"all Gemini keys failed"** — add another key, or wait for the free tier
  daily reset (midnight US Pacific). The pipeline already retries with
  fallback models automatically.
- Logs: the Studio log panel, or `app/output/` and `studio.log`.

## Costs

Everything runs on free tiers: Gemini free API quota (plus your AI Pro
credits), edge-tts voiceover (free), Openverse images (free, CC-licensed).
The only requirement is your Mac being on.

## Version control (GitHub) — Mac and VPS run the same code

- Code lives in GitHub. Secrets and per-machine state (`keys.json`, `token_*.json`,
  `client_secret.json`, `channels.json`, `config.json`, `output/`, `music/`) are **not** in git.
- `app/config.defaults.json` holds shared settings (in git); `app/config.json` holds only
  this machine's overrides (what you save in the panel).
- Make a change on the Mac → `git add -A && git commit -m "..."` → `./scripts/deploy_vps.sh`
  (pushes to GitHub and updates + restarts the VPS).
- On another machine: `./scripts/update_from_github.sh`.
- Mac first-time: `./scripts/get_ffmpeg_mac.sh` (ffmpeg with captions).
- Run the schedule on **one** machine at a time (VPS recommended), or videos get posted twice.
