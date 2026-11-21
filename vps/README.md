# Render server for your VPS

Runs only the last render step (captions + narration → final MP4) for the
studio on your Mac. Everything else is still made on the Mac.

## Install (Ubuntu/Debian VPS)

```bash
sudo apt update && sudo apt install -y ffmpeg fonts-liberation python3-venv
mkdir -p ~/render && cd ~/render          # copy render_server.py here
python3 -m venv .venv && .venv/bin/pip install fastapi uvicorn python-multipart
ffmpeg -hide_banner -filters | grep " ass "   # must print a line — Ubuntu's ffmpeg has libass
```

## Run

```bash
export RENDER_TOKEN=$(openssl rand -hex 24); echo "$RENDER_TOKEN"   # copy this token
.venv/bin/uvicorn render_server:app --host 0.0.0.0 --port 8100
```

To keep it running after you log out, use `tmux`, or a systemd service with
`Environment=RENDER_TOKEN=...`.

## Connect the studio

Panel → **AI providers** → *My own render server (VPS)*:
- Server URL: `http://YOUR_VPS_IP:8100`
- Access token: the token printed above

Press **Save AI settings**, then **Test server**. Pick **My own server / VPS**
under *Video rendering* (or leave **Auto**, which uses it when the Mac can't).

## Security

- Requests without the token are rejected. Plain `http://` sends the token
  and your video files unencrypted. For anything long-term, put the server
  behind HTTPS (for example Caddy as a reverse proxy) and use `https://`.
- Allow port 8100 in the firewall only for your own IP if you can, e.g.
  `sudo ufw allow from YOUR_HOME_IP to any port 8100`.

## Your own AI video service instead

If you run a different service on the VPS, it only needs to follow the same
contract: `GET /health` → `{"ass": true}`, and `POST /render` (multipart
fields `video`, `audio`, `captions`, header `Authorization: Bearer <token>`)
→ the finished MP4 as the response body.
