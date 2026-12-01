import io
import json
import base64
import logging
from typing import Dict, Any, List, Optional
import httpx

from app.core.config import settings
from app.core.errors import AppException
from app.schemas.transcript import TranscriptSegment
from app.services.ai_evaluator.pipeline import extract_gemini_text, parse_llm_json

logger = logging.getLogger(__name__)


def sanitize_transcript_segments(
    segments: List[TranscriptSegment],
    max_duration_seconds: Optional[float] = None,
) -> List[TranscriptSegment]:
    """
    Deterministically validates transcript segments against authoritative media duration
    and removes consecutive duplicate segments.
    """
    cleaned: List[TranscriptSegment] = []
    seen_keys = set()
    dropped_oob = 0
    clamped_count = 0

    for seg in segments:
        start = max(0.0, round(float(seg.start), 2))
        end = max(start, round(float(seg.end), 2))
        text = (seg.text or "").strip()
        if not text:
            continue

        if max_duration_seconds is not None and max_duration_seconds > 0:
            if start > max_duration_seconds + 1.0:
                dropped_oob += 1
                continue
            if start > max_duration_seconds:
                start = round(max_duration_seconds, 2)
            if end > max_duration_seconds:
                end = round(max_duration_seconds, 2)
                clamped_count += 1
            if end < start:
                end = start

        dedup_key = (start, end, text.lower())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        cleaned.append(TranscriptSegment(start=start, end=end, text=text))

    if dropped_oob or clamped_count:
        logger.warning(
            "Transcript timestamp sanitization: max_duration=%ss, dropped_out_of_bounds=%d, clamped=%d",
            max_duration_seconds,
            dropped_oob,
            clamped_count,
        )
    return cleaned


class TranscriptionService:
    def __init__(self):
        self.api_key = settings.OPENAI_API_KEY
        self.model = settings.OPENAI_TRANSCRIPTION_MODEL or "whisper-1"

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        filename: str = "audio.mp3",
        max_duration_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Transcribes presentation audio using configured AI provider (OpenAI Whisper or Google Gemini).
        Returns full text and timestamped segments bounded by authoritative media duration when known.
        """
        is_gemini = (settings.AI_PROVIDER or "").lower().strip() == "gemini" or (bool(settings.GEMINI_API_KEY) and not self.api_key)
        if is_gemini:
            return await self.transcribe_with_gemini(audio_bytes, filename, max_duration_seconds=max_duration_seconds)
        return await self.transcribe_with_whisper(audio_bytes, filename, max_duration_seconds=max_duration_seconds)

    async def transcribe_with_whisper(
        self,
        audio_bytes: bytes,
        filename: str = "audio.mp3",
        max_duration_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Transcribes audio using OpenAI Whisper API."""
        if not self.api_key:
            raise AppException(
                code="API_KEY_MISSING",
                message="OpenAI API key is required for speech-to-text transcription.",
                status_code=500,
            )

        url = "https://api.openai.com/v1/audio/transcriptions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
        }

        mime = "audio/mpeg"
        if filename.endswith(".wav"):
            mime = "audio/wav"
        elif filename.endswith(".m4a"):
            mime = "audio/m4a"
        elif filename.endswith(".mp4"):
            mime = "audio/mp4"

        # Whisper expects multipart/form-data
        files = {
            "file": (filename, audio_bytes, mime),
        }
        data = {
            "model": self.model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "segment",
        }

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(url, headers=headers, data=data, files=files)
                if resp.status_code != 200:
                    err_text = resp.text
                    try:
                        err_json = resp.json()
                        err_detail = err_json.get("error", {}).get("message", err_text)
                    except Exception:
                        err_detail = err_text[:200]
                    raise AppException(
                        code="TRANSCRIPTION_ERROR",
                        message=f"Whisper transcription failed ({resp.status_code}): {err_detail}",
                        status_code=500,
                    )
                payload = resp.json()

                full_text = payload.get("text", "").strip()
                raw_segments = payload.get("segments", [])

                segments: List[TranscriptSegment] = []
                for s in raw_segments:
                    segments.append(
                        TranscriptSegment(
                            start=round(float(s.get("start", 0.0)), 2),
                            end=round(float(s.get("end", 0.0)), 2),
                            text=s.get("text", "").strip(),
                        )
                    )

                segments = sanitize_transcript_segments(segments, max_duration_seconds=max_duration_seconds)

                return {
                    "language": payload.get("language", "en"),
                    "full_text": full_text,
                    "segments": [seg.model_dump() for seg in segments],
                    "provider": "whisper",
                }
        except httpx.RequestError as e:
            raise AppException(
                code="TRANSCRIPTION_NETWORK_ERROR",
                message=f"Network error communicating with Whisper API: {str(e)}",
                status_code=500,
            )

    async def transcribe_with_gemini(
        self,
        audio_bytes: bytes,
        filename: str = "audio.mp3",
        max_duration_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Transcribes presentation audio using Google Gemini multimodal audio."""
        if not settings.GEMINI_API_KEY:
            raise AppException(
                code="API_KEY_MISSING",
                message="Google Gemini API key is required when AI_PROVIDER is set to 'gemini'.",
                status_code=500,
            )

        b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
        ext = filename.split(".")[-1].lower()
        mime = "audio/mp3" if ext in ("mp3", "mp4") else f"audio/{ext}"

        model_name = settings.GEMINI_MODEL or "gemini-3.5-flash"
        candidates = [model_name]
        for fallback in ("gemini-3.5-flash", "gemini-3-flash-preview"):
            if fallback not in candidates:
                candidates.append(fallback)

        duration_hint = ""
        if max_duration_seconds is not None and max_duration_seconds > 0:
            duration_hint = (
                f" The authoritative audio duration is {max_duration_seconds:.2f} seconds. "
                f"Every segment start/end timestamp MUST be within 0.0 and {max_duration_seconds:.2f} seconds. "
                "Do NOT repeat or duplicate segments."
            )

        prompt = (
            "Transcribe this English presentation audio track accurately."
            + duration_hint
            + " Return ONLY a valid JSON object matching this schema:\n"
            "{\n"
            '  "language": "en",\n'
            '  "full_text": "complete speech transcript",\n'
            '  "segments": [\n'
            '    {"start": 0.0, "end": 3.5, "text": "transcribed segment"}\n'
            "  ]\n"
            "}"
        )

        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "inline_data": {
                                "mime_type": mime,
                                "data": b64_audio,
                            }
                        },
                        {
                            "text": prompt,
                        },
                    ]
                }
            ],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.1,
            },
        }

        last_error = None
        for candidate in candidates:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate}:generateContent?key={settings.GEMINI_API_KEY}"
            try:
                async with httpx.AsyncClient(timeout=120.0) as client:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        raw_text = extract_gemini_text(data, error_code="TRANSCRIPTION_ERROR")
                        parsed = parse_llm_json(raw_text)

                        raw_segments = parsed.get("segments") or []
                        segments: List[TranscriptSegment] = []
                        for s in raw_segments:
                            if not isinstance(s, dict):
                                continue
                            segments.append(
                                TranscriptSegment(
                                    start=round(float(s.get("start", 0.0)), 2),
                                    end=round(float(s.get("end", 0.0)), 2),
                                    text=(s.get("text") or "").strip(),
                                )
                            )

                        segments = sanitize_transcript_segments(segments, max_duration_seconds=max_duration_seconds)

                        return {
                            "language": parsed.get("language") or "en",
                            "full_text": (parsed.get("full_text") or "").strip(),
                            "segments": [seg.model_dump() for seg in segments],
                            "provider": "gemini",
                        }

                    err_text = resp.text
                    try:
                        err_json = resp.json()
                        err_detail = err_json.get("error", {}).get("message", err_text)
                    except Exception:
                        err_detail = err_text[:200]
                    last_error = f"Gemini audio transcription failed on {candidate} ({resp.status_code}): {err_detail}"
                    if resp.status_code in (404, 503) and candidate != candidates[-1]:
                        continue
                    raise AppException(
                        code="TRANSCRIPTION_ERROR",
                        message=last_error,
                        status_code=500,
                    )
            except json.JSONDecodeError as e:
                raise AppException(
                    code="TRANSCRIPTION_FORMAT_ERROR",
                    message=f"Gemini output could not be parsed as JSON: {str(e)}",
                    status_code=500,
                )
            except httpx.RequestError as e:
                last_error = f"Network error communicating with Gemini API on {candidate}: {str(e)}"
                if candidate != candidates[-1]:
                    continue
                raise AppException(
                    code="TRANSCRIPTION_NETWORK_ERROR",
                    message=last_error,
                    status_code=500,
                )

        raise AppException(
            code="TRANSCRIPTION_ERROR",
            message=last_error or "All candidate Gemini models failed for transcription.",
            status_code=500,
        )


transcription_service = TranscriptionService()

