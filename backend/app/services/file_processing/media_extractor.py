import base64
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.core.errors import AppException

logger = logging.getLogger(__name__)


def is_ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def extract_audio_from_video(video_path: Path, output_audio_path: Path) -> Path:
    """
    Extracts audio track from an MP4 video file using FFmpeg.
    Video is an audio source only in MVP (no computer vision / pose tracking).
    """
    if not is_ffmpeg_available():
        raise AppException(
            code="FFMPEG_NOT_FOUND",
            message=(
                "FFmpeg is not installed or not in system PATH. "
                "For MVP, please upload audio files directly (MP3, WAV, M4A) or install FFmpeg."
            ),
            status_code=400,
        )

    output_audio_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg",
        "-y",               # Overwrite output
        "-i", str(video_path),
        "-vn",              # Disable video recording
        "-ac", "1",         # Mono audio (optimal for speech-to-text)
        "-ar", "16000",     # 16kHz sample rate
        "-acodec", "libmp3lame",
        "-b:a", "48k",      # Compact 48kbps MP3 (~3.6MB per 10 min)
        str(output_audio_path),
    ]

    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return output_audio_path
    except subprocess.CalledProcessError as e:
        err_msg = e.stderr.decode("utf-8", errors="ignore")
        raise AppException(
            code="MEDIA_EXTRACTION_ERROR",
            message=f"Failed to extract audio track from video: {err_msg[:300]}",
            status_code=400,
        )


def extract_audio_bytes_from_video(video_bytes: bytes) -> bytes:
    """Extract audio track from in-memory MP4 video bytes into MP3 bytes."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as in_f:
        in_f.write(video_bytes)
        in_path = Path(in_f.name)
    out_path = in_path.with_suffix(".mp3")
    try:
        extract_audio_from_video(in_path, out_path)
        return out_path.read_bytes()
    finally:
        if in_path.exists():
            in_path.unlink()
        if out_path.exists():
            out_path.unlink()


def probe_media_duration_seconds(media_path: Path) -> Optional[float]:
    """
    Authoritative media duration detection (in seconds) using ffprobe or ffmpeg stderr.
    Returns None when duration cannot be reliably determined (never invents a duration).
    """
    if not media_path.exists() or media_path.stat().st_size == 0:
        return None

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            res = subprocess.run(
                [
                    ffprobe_bin,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(media_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            if res.returncode == 0:
                val = res.stdout.decode("utf-8", errors="ignore").strip()
                if val and val != "N/A":
                    return round(max(0.0, float(val)), 2)
        except Exception:
            pass

    if is_ffmpeg_available():
        try:
            res = subprocess.run(
                ["ffmpeg", "-i", str(media_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            stderr_text = res.stderr.decode("utf-8", errors="ignore")
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_text)
            if match:
                h, m, s = int(match.group(1)), int(match.group(2)), float(match.group(3))
                return round(h * 3600 + m * 60 + s, 2)
        except Exception:
            pass
    return None


def probe_media_duration_from_bytes(media_bytes: bytes, filename: str = "media.mp3") -> Optional[float]:
    """Probes authoritative media duration from in-memory audio/video bytes."""
    if not media_bytes or (not shutil.which("ffprobe") and not is_ffmpeg_available()):
        return None
    suffix = Path(filename).suffix.lower() or ".mp3"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp_f:
        tmp_f.write(media_bytes)
        tmp_path = Path(tmp_f.name)
    try:
        return probe_media_duration_seconds(tmp_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _probe_video_duration_seconds(video_path: Path) -> Optional[float]:
    """Backward-compatible alias for probing video duration."""
    return probe_media_duration_seconds(video_path)


def extract_keyframes_from_video(
    video_path: Path,
    interval_seconds: float = 8.0,
    max_frames: int = 16,
    max_width: int = 640,
) -> List[Dict[str, Any]]:
    """
    Extract bounded, compressed JPEG keyframes with timestamps directly from a video file Path on disk.
    Returns an empty list safely for invalid, audio-only, or FFmpeg-unavailable inputs.
    """
    if not video_path.exists() or video_path.stat().st_size == 0 or not is_ffmpeg_available() or max_frames <= 0:
        return []

    duration = _probe_video_duration_seconds(video_path)
    effective_interval = max(1.0, float(interval_seconds))
    if duration and duration > 0 and (duration / effective_interval) > max_frames:
        effective_interval = duration / max_frames

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        out_pattern = str(tmp_path / "frame_%04d.jpg")
        vf_filter = f"fps=1/{effective_interval:.4f},scale='min({int(max_width)},iw)':-2"
        cmd = [
            "ffmpeg",
            "-y",
            "-i", str(video_path),
            "-vf", vf_filter,
            "-q:v", "5",
            "-frames:v", str(int(max_frames)),
            out_pattern,
        ]

        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
            )
            if res.returncode != 0:
                logger.warning(
                    "FFmpeg keyframe extraction returned non-zero (%s): %s",
                    res.returncode,
                    res.stderr.decode("utf-8", errors="ignore")[:200],
                )
                return []
        except Exception as exc:
            logger.warning("FFmpeg keyframe extraction failed safely: %s", exc)
            return []

        frame_files = sorted(tmp_path.glob("frame_*.jpg"))
        keyframes: List[Dict[str, Any]] = []
        for idx, frame_file in enumerate(frame_files[:max_frames]):
            raw = frame_file.read_bytes()
            if not raw:
                continue
            keyframes.append({
                "timestamp_seconds": round(idx * effective_interval, 2),
                "mime_type": "image/jpeg",
                "image_base64": base64.b64encode(raw).decode("ascii"),
            })
        return keyframes


def extract_keyframes_from_video_bytes(
    video_bytes: bytes,
    interval_seconds: float = 8.0,
    max_frames: int = 16,
    max_width: int = 640,
) -> List[Dict[str, Any]]:
    """
    Extract bounded, compressed JPEG keyframes with timestamps from MP4 video bytes.
    Returns an empty list safely for invalid, audio-only, or FFmpeg-unavailable inputs.
    """
    if not video_bytes or not is_ffmpeg_available() or max_frames <= 0:
        return []

    with tempfile.TemporaryDirectory() as tmp_dir:
        in_path = Path(tmp_dir) / "input.mp4"
        in_path.write_bytes(video_bytes)
        return extract_keyframes_from_video(
            in_path,
            interval_seconds=interval_seconds,
            max_frames=max_frames,
            max_width=max_width,
        )

