"""
Clipping Story Pipeline — Download long videos, find highlights, clip and format as reels.

All CPU-compatible. Uses:
- yt-dlp: Download from YouTube, Facebook, TikTok, etc.
- faster-whisper: Transcribe audio to text (CPU mode)
- FFmpeg: Clip and format as vertical video (9:16)
- Gemini/OpenRouter/Pollinations: AI highlight detection from transcript
"""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# yt-dlp: Download video
# ---------------------------------------------------------------------------

def download_video(url: str, save_dir: str) -> str:
    """Download a video from any supported URL. Returns the file path."""
    os.makedirs(save_dir, exist_ok=True)
    out_path = os.path.join(save_dir, "%(id)s.%(ext)s")
    cmd = [
        "yt-dlp", "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "-o", out_path, "--no-playlist", "--quiet", "--no-warnings",
        "--extractor-args", "youtube:include_dash_manifest=false",
        url
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {result.stderr[:500]}")
    # Find the downloaded file
    for f in os.listdir(save_dir):
        if f.endswith((".mp4", ".mkv", ".webm")):
            return os.path.join(save_dir, f)
    raise RuntimeError("No video file found after download")


# ---------------------------------------------------------------------------
# faster-whisper: Transcribe audio
# ---------------------------------------------------------------------------

def transcribe_video(video_path: str, language: str = None) -> list:
    """
    Transcribe a video using faster-whisper (CPU mode, base model).
    Returns list of segments: [{"start": 0.0, "end": 5.0, "text": "..."}]
    """
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise ImportError(
            "faster-whisper not installed. Install with: pip install faster-whisper"
        )

    # Extract audio first
    audio_path = video_path + ".wav"
    subprocess.run(
        ["ffmpeg", "-y", "-i", video_path, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", audio_path],
        capture_output=True, timeout=300
    )

    # Load model (base is fast on CPU, ~70MB)
    model = WhisperModel("base", device="cpu", compute_type="int8")

    segments_gen, info = model.transcribe(
        audio_path,
        language=language,
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
    )

    segments = []
    for seg in segments_gen:
        segments.append({
            "start": round(seg.start, 2),
            "end": round(seg.end, 2),
            "text": seg.text.strip(),
        })

    # Clean up audio
    if os.path.exists(audio_path):
        os.remove(audio_path)

    return segments


# ---------------------------------------------------------------------------
# AI Highlight Detection
# ---------------------------------------------------------------------------

def find_highlights(segments: list, num_clips: int = 5, clip_duration: int = 60,
                    llm_json=None) -> list:
    """
    Find the most engaging moments from transcript segments.
    Uses AI if llm_json callable is provided, otherwise uses heuristic scoring.

    Returns list of clips: [{"start": 10.0, "end": 70.0, "title": "...", "score": 0.95}]
    """
    # Build full transcript with timestamps
    full_text = " ".join(seg["text"] for seg in segments)
    total_duration = segments[-1]["end"] if segments else 0

    # Try AI first
    if llm_json:
        ai_clips = _ai_find_highlights(full_text, segments, num_clips, clip_duration, llm_json)
        if ai_clips:
            return ai_clips

    # Fallback: heuristic scoring
    return _heuristic_highlights(segments, num_clips, clip_duration)


def _ai_find_highlights(full_text: str, segments: list, num_clips: int,
                        clip_duration: int, llm_json) -> list:
    """Use AI to find the most engaging moments."""
    prompt = f"""
Analyze this video transcript and find the {num_clips} most engaging, viral-worthy moments.
Each clip should be about {clip_duration} seconds.

Transcript:
{full_text[:8000]}

Return a JSON object with a "clips" array. Each clip has:
- "start": start time in seconds (integer)
- "end": end time in seconds (integer, about {clip_duration} seconds after start)
- "title": catchy title for the clip (one sentence)
- "score": engagement score 0-1

Rules:
- Clips must not overlap
- Choose moments with emotional impact, surprises, key insights, or humor
- Start and end times must be within the video duration
- Return exactly {num_clips} clips or fewer if not enough content
"""
    try:
        data = llm_json(prompt, check=lambda d: isinstance(d.get("clips"), list))
        clips = []
        for c in data["clips"]:
            clips.append({
                "start": float(c["start"]),
                "end": float(c["end"]),
                "title": c.get("title", "Highlight"),
                "score": float(c.get("score", 0.5)),
            })
        return clips
    except Exception:
        return []


def _heuristic_highlights(segments: list, num_clips: int, clip_duration: int) -> list:
    """
    Heuristic highlight detection based on:
    - Exclamation marks, questions, emotional words
    - Longer segments (more content = more engagement)
    - Pacing changes (silence before/after = topic change)
    """
    emotional_words = {
        "amazing", "incredible", "shocking", "unbelievable", "wow", "crazy",
        "insane", "mind-blowing", "surprising", "unexpected", "secret",
        "hidden", "truth", "revealed", "exposed", "never", "always",
        "best", "worst", "dangerous", "important", "critical",
    }

    # Score each segment
    scored = []
    for seg in segments:
        text = seg["text"].lower()
        score = 0
        # Emotional words
        for word in emotional_words:
            if word in text:
                score += 2
        # Exclamation/question
        score += text.count("!") * 1.5
        score += text.count("?") * 1.0
        # Length bonus (longer = more content)
        score += len(text.split()) * 0.1
        # Pacing: silence before this segment
        if scored:
            gap = seg["start"] - scored[-1]["seg"]["end"]
            if 1.0 < gap < 5.0:
                score += 1  # Topic change indicator
        scored.append({"seg": seg, "score": score})

    # Merge into clip-sized windows
    total_duration = segments[-1]["end"] if segments else 0
    clips = []
    window_start = 0

    while window_start < total_duration - clip_duration:
        window_end = window_start + clip_duration
        # Sum scores in this window
        window_score = sum(
            s["score"] for s in scored
            if s["seg"]["start"] >= window_start and s["seg"]["end"] <= window_end
        )
        # Count words in window
        window_text = " ".join(
            s["seg"]["text"] for s in scored
            if s["seg"]["start"] >= window_start and s["seg"]["end"] <= window_end
        )
        clips.append({
            "start": round(window_start, 1),
            "end": round(window_end, 1),
            "score": window_score,
            "text": window_text[:200],
        })
        window_start += clip_duration / 2  # 50% overlap for better coverage

    # Sort by score, pick top N non-overlapping
    clips.sort(key=lambda c: c["score"], reverse=True)
    selected = []
    for clip in clips:
        if any(
            abs(clip["start"] - s["start"]) < clip_duration / 2
            for s in selected
        ):
            continue
        selected.append(clip)
        if len(selected) >= num_clips:
            break

    # Generate titles from text
    for clip in selected:
        words = clip["text"].split()[:10]
        clip["title"] = " ".join(words) + "..." if len(words) >= 5 else clip["text"][:80]

    return selected


# ---------------------------------------------------------------------------
# FFmpeg: Clip and format as vertical video
# ---------------------------------------------------------------------------

def clip_video(input_path: str, start: float, end: float, output_path: str,
               add_captions: bool = False, caption_text: str = None) -> str:
    """
    Clip a segment from the input video and format as vertical (9:16).
    Returns the output file path.
    """
    duration = end - start
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Build FFmpeg command
    # 1. Clip the segment
    # 2. Scale to vertical (9:16) — crop center and scale
    # 3. Add captions if requested
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start),
        "-i", input_path,
        "-t", str(duration),
        # Video filter: crop center, scale to 1080x1920
        "-vf", "crop=h=ih*2:w=iw*2:x=(iw-iw*2)/2:y=(ih-ih*2)/2,scale=1080:1920,setpts=PTS-STARTPTS",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg clip failed: {result.stderr[:500]}")

    return output_path


# ---------------------------------------------------------------------------
# Full Pipeline
# ---------------------------------------------------------------------------

def process_video(url: str, output_dir: str, num_clips: int = 5,
                  clip_duration: int = 60, language: str = None,
                  llm_json=None, progress_cb=None) -> list:
    """
    Full clipping pipeline:
    1. Download video
    2. Transcribe
    3. Find highlights
    4. Clip each highlight

    Returns list of clip info: [{"path": "...", "title": "...", "start": 0, "end": 60}]
    """
    import uuid
    job_id = str(uuid.uuid4())[:8]
    work_dir = os.path.join(output_dir, "clips", job_id)

    # Step 1: Download
    if progress_cb:
        progress_cb("downloading", "Downloading video...")
    video_path = download_video(url, work_dir)
    if progress_cb:
        progress_cb("downloaded", f"Downloaded: {os.path.basename(video_path)}")

    # Step 2: Transcribe
    if progress_cb:
        progress_cb("transcribing", "Transcribing audio...")
    segments = transcribe_video(video_path, language)
    if progress_cb:
        progress_cb("transcribed", f"Transcribed {len(segments)} segments")

    if not segments:
        raise RuntimeError("No speech detected in video")

    # Step 3: Find highlights
    if progress_cb:
        progress_cb("analyzing", "Finding best moments...")
    highlights = find_highlights(segments, num_clips, clip_duration, llm_json)
    if progress_cb:
        progress_cb("analyzed", f"Found {len(highlights)} highlights")

    if not highlights:
        raise RuntimeError("No highlights found")

    # Step 4: Clip each highlight
    clips = []
    for i, hl in enumerate(highlights):
        clip_name = f"clip_{i+1}_{hl['title'][:30].replace(' ', '_')}.mp4"
        clip_path = os.path.join(work_dir, clip_name)
        if progress_cb:
            progress_cb("clipping", f"Clipping: {hl['title'][:50]}...")
        clip_video(video_path, hl["start"], hl["end"], clip_path)
        clips.append({
            "path": clip_path,
            "title": hl["title"],
            "start": hl["start"],
            "end": hl["end"],
            "score": hl.get("score", 0),
        })

    return clips


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Clipping Story Pipeline")
    parser.add_argument("url", help="Video URL (YouTube, Facebook, etc.)")
    parser.add_argument("-o", "--output", default="app/output/clips", help="Output directory")
    parser.add_argument("-n", "--num-clips", type=int, default=5, help="Number of clips")
    parser.add_argument("-d", "--duration", type=int, default=60, help="Clip duration in seconds")
    parser.add_argument("-l", "--language", help="Source language")
    args = parser.parse_args()

    clips = process_video(args.url, args.output, args.num_clips, args.duration, args.language)
    for c in clips:
        print(f"✓ {c['title']} ({c['start']:.0f}s - {c['end']:.0f}s) → {c['path']}")
