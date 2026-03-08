from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from fastapi import UploadFile

from app.config import settings

logger = logging.getLogger(__name__)


@dataclass
class MediaMetadata:
    title: str
    duration: float | None
    media_type: str
    supported_outputs: list[str]


def _run_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _safe_title_from_url(url: str) -> str:
    path = urlparse(url).path
    name = Path(path).stem or "media"
    sanitized = "".join(char if char.isalnum() or char in {"-", "_"} else "-" for char in name)
    return sanitized[:80] or "media"


def analyze_media(url: str) -> MediaMetadata:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        url,
    ]
    result = _run_command(command)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or "ffprobe failed"
        raise RuntimeError(message)

    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams", [])
    format_info = payload.get("format", {})

    has_video = any(stream.get("codec_type") == "video" for stream in streams)
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)

    if has_video:
        media_type = "video"
        supported_outputs = ["video", "mp3"] if has_audio else ["video"]
    elif has_audio:
        media_type = "audio"
        supported_outputs = ["mp3"]
    else:
        media_type = "unknown"
        supported_outputs = []

    duration_value = format_info.get("duration")
    duration = float(duration_value) if duration_value not in (None, "N/A") else None
    tags = format_info.get("tags", {})
    title = tags.get("title") or _safe_title_from_url(url)

    return MediaMetadata(
        title=title,
        duration=duration,
        media_type=media_type,
        supported_outputs=supported_outputs,
    )


def build_output_path(job_id: str, output_kind: str) -> tuple[Path, str]:
    extension = "mp3" if output_kind == "mp3" else "mp4"
    file_name = f"{job_id}.{extension}"
    file_path = settings.storage_dir / file_name
    public_path = f"/files/{file_name}"
    return file_path, public_path


async def save_upload_file(job_id: str, upload: UploadFile) -> Path:
    suffix = Path(upload.filename or "upload.bin").suffix
    destination = settings.tmp_dir / f"{job_id}{suffix}"
    total_size = 0
    with destination.open("wb") as buffer:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > settings.max_upload_bytes:
                await upload.close()
                destination.unlink(missing_ok=True)
                max_mb = settings.max_upload_bytes // (1024 * 1024)
                raise ValueError(f"Upload exceeds maximum allowed size ({max_mb} MB).")
            buffer.write(chunk)
    await upload.close()
    return destination


def delete_file_if_exists(path_value: str | Path | None) -> None:
    if not path_value:
        return
    path = Path(path_value)
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def process_media(url: str, output_kind: str, destination: Path) -> None:
    if output_kind == "mp3":
        command = [
            "ffmpeg",
            "-y",
            "-i",
            url,
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(destination),
        ]
    else:
        command = [
            "ffmpeg",
            "-y",
            "-i",
            url,
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(destination),
        ]

    result = _run_command(command)
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip() or "ffmpeg failed"
        raise RuntimeError(message)


# ---------------------------------------------------------------------------
# yt-dlp helpers
# ---------------------------------------------------------------------------

def analyze_ytdlp(url: str) -> MediaMetadata | None:
    """Extract metadata via yt-dlp.  Returns *None* when the URL is not recognised."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "no_color": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return None

            # Handle playlists – take the first entry
            if info.get("_type") == "playlist":
                entries = list(info.get("entries") or [])
                if not entries:
                    return None
                info = entries[0]

            title = info.get("title") or "media"
            duration = info.get("duration")

            formats = info.get("formats") or []
            has_video = any((f.get("vcodec") or "none") != "none" for f in formats)
            has_audio = any((f.get("acodec") or "none") != "none" for f in formats)

            # Fallback when no format list is available
            if not formats:
                has_video = True
                has_audio = True

            if has_video:
                media_type = "video"
                supported_outputs = ["video", "mp3"] if has_audio else ["video"]
            elif has_audio:
                media_type = "audio"
                supported_outputs = ["mp3"]
            else:
                media_type = "video"
                supported_outputs = ["video", "mp3"]

            return MediaMetadata(
                title=title,
                duration=float(duration) if duration else None,
                media_type=media_type,
                supported_outputs=supported_outputs,
            )
    except Exception:
        logger.debug("yt-dlp could not handle URL: %s", url, exc_info=True)
        return None


def download_ytdlp(
    url: str,
    output_kind: str,
    destination: Path,
    progress_callback: "callable | None" = None,
) -> None:
    """Download media with yt-dlp and place the result at *destination*."""
    stem = str(destination.with_suffix(""))

    if output_kind == "mp3":
        ydl_opts: dict = {
            "format": "bestaudio/best",
            "outtmpl": f"{stem}.%(ext)s",
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
    else:
        ydl_opts = {
            "format": (
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "best[ext=mp4]/"
                "bestvideo+bestaudio/best"
            ),
            "outtmpl": f"{stem}.%(ext)s",
            "merge_output_format": "mp4",
            "postprocessors": [
                {
                    "key": "FFmpegVideoRemuxer",
                    "preferedformat": "mp4",
                }
            ],
        }

    ydl_opts.update({
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "retries": 10,
        "file_access_retries": 3,
        "external_downloader": "aria2c",
        "external_downloader_args": {
            "aria2c": [
                "--min-split-size=1M",
                "--max-connection-per-server=16",
                "--max-concurrent-downloads=16",
                "--split=16",
            ]
        },
    })

    if progress_callback:
        def _progress_hook(d: dict) -> None:
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                downloaded = d.get("downloaded_bytes", 0)
                if total and total > 0:
                    progress_callback(int(downloaded * 100 / total))
        ydl_opts["progress_hooks"] = [_progress_hook]

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    # Fallback: if post-processor left a different extension, rename it
    if not destination.exists():
        for candidate in sorted(destination.parent.glob(f"{destination.stem}.*")):
            if candidate.is_file() and candidate.suffix != ".part":
                candidate.rename(destination)
                break

    if not destination.exists():
        raise RuntimeError("yt-dlp finished but the output file was not found.")


def compute_expiry_iso() -> str:
    expiry = datetime.now(timezone.utc) + timedelta(hours=settings.file_ttl_hours)
    return expiry.isoformat()


# ---------------------------------------------------------------------------
# faster-whisper transcription
# ---------------------------------------------------------------------------

_whisper_model = None
_whisper_lock = threading.Lock()


def _get_whisper_model():
    """Lazy-load the whisper model (singleton)."""
    global _whisper_model
    if _whisper_model is None:
        with _whisper_lock:
            if _whisper_model is None:
                from faster_whisper import WhisperModel
                logger.info(
                    "Loading faster-whisper model=%s device=%s compute=%s",
                    settings.whisper_model, settings.whisper_device, settings.whisper_compute_type,
                )
                _whisper_model = WhisperModel(
                    settings.whisper_model,
                    device=settings.whisper_device,
                    compute_type=settings.whisper_compute_type,
                )
                logger.info("Whisper model loaded.")
    return _whisper_model


def _extract_audio_wav(source_path: str, job_id: str) -> Path:
    """Extract audio from media file to 16kHz mono WAV (whisper input format)."""
    wav_path = settings.tmp_dir / f"{job_id}_audio.wav"
    cmd = [
        "ffmpeg", "-y", "-i", source_path,
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        str(wav_path),
    ]
    result = _run_command(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"Audio extraction failed: {(result.stderr or result.stdout).strip()}")
    return wav_path


def _format_srt_time(seconds: float) -> str:
    """Format seconds as SRT timestamp HH:MM:SS,mmm"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _format_vtt_time(seconds: float) -> str:
    """Format seconds as WebVTT timestamp HH:MM:SS.mmm"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def transcribe_audio(source_path: str, job_id: str, language: str | None = None) -> dict:
    """
    Transcribe audio/video file to SRT, VTT and TXT.
    Returns dict with keys: language, segments, srt_path, vtt_path, txt_path, duration.
    """
    # Extract audio to WAV
    wav_path = _extract_audio_wav(source_path, job_id)

    try:
        model = _get_whisper_model()

        transcribe_opts: dict = {"beam_size": 5, "vad_filter": True}
        if language:
            transcribe_opts["language"] = language

        segments_iter, info = model.transcribe(str(wav_path), **transcribe_opts)

        detected_language = info.language
        duration = info.duration

        # Collect segments
        segments = []
        for seg in segments_iter:
            segments.append({
                "start": seg.start,
                "end": seg.end,
                "text": seg.text.strip(),
            })

        # Generate SRT
        srt_path = settings.storage_dir / f"{job_id}.srt"
        with srt_path.open("w", encoding="utf-8") as f:
            for i, seg in enumerate(segments, 1):
                f.write(f"{i}\n")
                f.write(f"{_format_srt_time(seg['start'])} --> {_format_srt_time(seg['end'])}\n")
                f.write(f"{seg['text']}\n\n")

        # Generate VTT
        vtt_path = settings.storage_dir / f"{job_id}.vtt"
        with vtt_path.open("w", encoding="utf-8") as f:
            f.write("WEBVTT\n\n")
            for i, seg in enumerate(segments, 1):
                f.write(f"{i}\n")
                f.write(f"{_format_vtt_time(seg['start'])} --> {_format_vtt_time(seg['end'])}\n")
                f.write(f"{seg['text']}\n\n")

        # Generate TXT (plain text)
        txt_path = settings.storage_dir / f"{job_id}.txt"
        with txt_path.open("w", encoding="utf-8") as f:
            for seg in segments:
                f.write(seg["text"] + "\n")

        return {
            "language": detected_language,
            "duration": duration,
            "segments": segments,
            "srt_path": str(srt_path),
            "vtt_path": str(vtt_path),
            "txt_path": str(txt_path),
            "srt_public": f"/files/{job_id}.srt",
            "vtt_public": f"/files/{job_id}.vtt",
            "txt_public": f"/files/{job_id}.txt",
        }
    finally:
        # Clean up temp WAV
        delete_file_if_exists(wav_path)
