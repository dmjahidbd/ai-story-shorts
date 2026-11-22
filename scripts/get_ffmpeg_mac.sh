#!/bin/bash
# Mac only: download a static ffmpeg/ffprobe with libass (captions) into app/bin.
set -e
cd "$(dirname "$0")/../app" && mkdir -p bin && cd bin
curl -L -o ff.zip https://evermeet.cx/ffmpeg/getrelease/ffmpeg/zip
curl -L -o fp.zip https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip
unzip -o ff.zip && unzip -o fp.zip && rm ff.zip fp.zip
xattr -c ffmpeg ffprobe
./ffmpeg -hide_banner -filters | grep -q " ass " && echo "ffmpeg with captions ready in app/bin"
