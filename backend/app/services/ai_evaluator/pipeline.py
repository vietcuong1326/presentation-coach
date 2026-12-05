import asyncio
import json
import logging
import re
from typing import Dict, Any, List, Optional
import httpx

from pydantic import ValidationError

from app.core.config import settings
from app.core.errors import AppException
from app.schemas.feedback import AnalysisReportPayload, CriterionResult
from app.services.ai_evaluator.rubric_data import RUBRIC_CRITERIA, RUBRIC_LEVELS

logger = logging.getLogger(__name__)


def parse_llm_json(raw_text: Optional[str]) -> Dict[str, Any]:
    """
    Robustly parses a JSON object from LLM output:
    - Rejects empty responses with AI_OUTPUT_FORMAT_ERROR
    - Strips Markdown code fences (```json ... ```)
    - Falls back to extracting the outermost {...} object if extra prose surrounds JSON
    """
    if not raw_text or not isinstance(raw_text, str) or not raw_text.strip():
        raise AppException(
            code="AI_OUTPUT_FORMAT_ERROR",
            message="Model returned an empty response instead of JSON.",
            status_code=500,
        )

    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as first_err:
        start_idx = cleaned.find("{")
        end_idx = cleaned.rfind("}")
        if start_idx != -1 and end_idx > start_idx:
            try:
                parsed = json.loads(cleaned[start_idx : end_idx + 1])
            except json.JSONDecodeError:
                raise AppException(
                    code="AI_OUTPUT_FORMAT_ERROR",
                    message=f"Model output could not be parsed as JSON: {first_err}",
                    status_code=500,
                )
        else:
            raise AppException(
                code="AI_OUTPUT_FORMAT_ERROR",
                message=f"Model output could not be parsed as JSON: {first_err}",
                status_code=500,
            )

    if not isinstance(parsed, dict):
        raise AppException(
            code="AI_OUTPUT_FORMAT_ERROR",
            message="Model output JSON must be an object.",
            status_code=500,
        )
    return parsed


def extract_gemini_text(data: Dict[str, Any], error_code: str = "AI_EVALUATION_ERROR") -> str:
    """Safely extracts generated text from a Gemini generateContent JSON response."""
    prompt_feedback = data.get("promptFeedback") or {}
    if prompt_feedback.get("blockReason"):
        raise AppException(
            code=error_code,
            message=f"Gemini blocked the request ({prompt_feedback.get('blockReason')}).",
            status_code=500,
        )

    candidates = data.get("candidates") or []
    if not candidates:
        raise AppException(
            code=error_code,
            message="Gemini returned no candidates.",
            status_code=500,
        )

    cand = candidates[0] or {}
    parts = (cand.get("content") or {}).get("parts") or []
    text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
    combined = "\n".join(text_chunks).strip()

    if not combined:
        finish_reason = cand.get("finishReason", "UNKNOWN")
        raise AppException(
            code=error_code,
            message=f"Gemini returned empty content (finishReason={finish_reason}).",
            status_code=500,
        )
    return combined


SYSTEM_EVALUATION_PROMPT = """You are an expert English Presentation Coach evaluating a student's presentation according to the official Rubric v2.1 (12 criteria across 2 sections).

CORE PRODUCT PRINCIPLES:
1. FEEDBACK-FIRST, SCORE-SECOND: Your primary purpose is to provide clear, actionable coaching in English. Scores are strictly secondary.
2. EVIDENCE-BASED: Never criticize without observable evidence from the slide text, attached documents, or transcript. Quote phrases or reference timestamps/slides.
3. MISSING EVIDENCE MEANS NOT_EVALUATED: If a criterion cannot be evaluated due to missing evidence (e.g., no audio/transcript for oral criteria, or no MCQ questions found in slides/attached files for MCQ_TEST), you MUST set status to 'NOT_EVALUATED' and score to null. NEVER assign score 0 or 1 for missing data!
4. SPECIAL CRITERION RULES:
   - LAYOUT_VISUAL_DESIGN: When rendered slide images ([Slide X Image]) are attached, inspect them directly for visual layout, whitespace, text density, typography readability, color contrast, visual hierarchy, charts/diagrams, and relevance of graphics (also inform CONTENT and CREATIVITY_ORIGINALITY where visuals add or lack clarity). If only embedded graphics ([Slide X Embedded Graphic]) are attached, evaluate the graphics' clarity and relevance and note in the reason that full slide layout/background could not be inspected. If no slide images are attached, evaluate based on extracted slide text structure/density and note that visual graphics, colors, and typography were not directly inspected.
   - MCQ_TEST: Inspect the slides and any attached supplementary documents for multiple-choice quiz (MCQ) questions. If MCQ questions are present, evaluate them using the rubric descriptors; if no MCQ questions are found, set status to 'NOT_EVALUATED' and score to null.
   - AUDIENCE_ENGAGEMENT: Evaluate how presenters capture and maintain audience attention using thought-provoking questions, interactive prompts/activities, and verbal audience participation cues from the transcript.
   - BODY_LANGUAGE & VIDEO KEYFRAMES: When sampled video keyframes with timestamps are provided, inspect them for observable non-verbal delivery cues: eye contact (camera/audience vs reading slides/notes), hand gestures, posture, and facial expressions. Cite exact frame timestamp(s) and describe only what is directly visible; never infer personality, intelligence, or internal emotion, and never perform face recognition. If no keyframes are provided (audio-only) OR if keyframes show only slides/screen recording with no presenter visible, do NOT fabricate visual observations: set BODY_LANGUAGE status to 'NOT_EVALUATED' and score to null, and state the visual limitation in reason.
   - INDIVIDUAL SCOPE (AUDIENCE_ENGAGEMENT, SPEECH_PACE, LANGUAGE_SKILLS, BODY_LANGUAGE): When presentation_type is GROUP and group members with time ranges are provided, evaluate these 4 criteria separately for each member (scope='INDIVIDUAL', member_id set to that member's ID), using the member attribution labels on video keyframes when unambiguous. Otherwise evaluate them once with member_id=null.
5. NON-REDUNDANT: Do not repeat the same feedback item under multiple criteria. Merge duplicate observations into one clear improvement item.
6. NO HALLUCINATION & STRICT GROUNDING:
   - Never invent or estimate media duration; use ONLY the authoritative `Actual Media Duration` provided by the backend (or state unknown if None).
   - Never invent timestamps beyond `Actual Media Duration`, never invent slide numbers beyond `Total Extracted Slides`, and never invent transcript quotes, gestures, facial expressions, posture, or student names.
   - If a required data source is missing (no slides, no transcript, no audio, or no video frames), mark the dependent criterion `NOT_EVALUATED` with `score: null` and state the missing data explicitly.
7. CONSTRUCTIVE & ACTIONABLE: Every improvement must include observation, impact on audience, practical recommendation, and a concrete example rewrite.

You must output a single valid JSON object adhering strictly to the schema provided."""


def format_slide_image_label(slide_img: Dict[str, Any]) -> str:
    page_num = slide_img.get("page_number", "?")
    if slide_img.get("source") == "embedded_image":
        return f"[Slide {page_num} Embedded Graphic]"
    return f"[Slide {page_num} Image]"


def map_keyframes_to_members(
    video_keyframes: Optional[List[Dict[str, Any]]],
    members: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Annotate each video keyframe with unambiguous member attribution based on time ranges."""
    if not video_keyframes:
        return []

    member_list = members or []
    annotated: List[Dict[str, Any]] = []
    for kf in video_keyframes:
        ts = float(kf.get("timestamp_seconds", 0.0))
        matches = []
        for m in member_list:
            start = m.get("start_time_seconds")
            end = m.get("end_time_seconds")
            if start is not None and end is not None and float(start) <= ts <= float(end):
                matches.append(m)

        if len(matches) == 1:
            m = matches[0]
            m_id = m.get("id") or m.get("name")
            label = f"[Video Frame at {ts:.1f}s — Member: {m.get('name')} (member_id: {m_id})]"
            attr_member_id = str(m_id) if m_id is not None else None
        elif len(matches) > 1:
            names = ", ".join(str(m.get("name", "Unknown")) for m in matches)
            label = f"[Video Frame at {ts:.1f}s — Overlapping members: {names} (ambiguous attribution)]"
            attr_member_id = None
        else:
            label = f"[Video Frame at {ts:.1f}s]"
            attr_member_id = None

        annotated.append({
            **kf,
            "label": label,
            "member_id": attr_member_id,
        })
    return annotated


class AIEvaluationPipeline:
    def __init__(self):
        self.api_key = settings.OPENAI_API_KEY
        self.model = settings.OPENAI_EVALUATION_MODEL or "gpt-4o-mini"

    def build_user_prompt(
        self,
        project_meta: Dict[str, Any],
        slide_pages: List[Dict[str, Any]],
        transcript: Dict[str, Any],
        supplementary_docs: Optional[List[Dict[str, Any]]] = None,
        video_keyframes: Optional[List[Dict[str, Any]]] = None,
        slide_images: Optional[List[Dict[str, Any]]] = None,
        media_metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        members = project_meta.get("members") or []
        members_text = ""
        if members:
            members_text = "\nGroup Members & Approximate Time Ranges (evaluate INDIVIDUAL criteria for EVERY member below using their exact member_id):\n"
            for m in members:
                m_id = m.get("id") or m.get("name")
                members_text += f"- {m.get('name')} (member_id: {m_id}): {m.get('start_time_seconds')}s - {m.get('end_time_seconds')}s\n"

        slides_text = "Presentation Slides:\n"
        if slide_pages:
            for s in slide_pages:
                slides_text += f"[Slide {s.get('page_number')}]: {s.get('text')}\n"
        else:
            slides_text += "(No slide text provided)\n"

        docs_text = ""
        if supplementary_docs:
            docs_text = "\nAttached Supplementary Documents:\n"
            for d in supplementary_docs:
                docs_text += f"[{d.get('filename', 'Document')} - Page {d.get('page_number', 1)}]: {d.get('text', '')}\n"

        transcript_text = "Speech Transcript (from Audio):\n"
        full_text = transcript.get("full_text", "")
        segments = transcript.get("segments") or []
        if full_text or segments:
            if full_text:
                transcript_text += full_text[:16000] + ("..." if len(full_text) > 16000 else "")
            if segments:
                if project_meta.get("presentation_type") == "GROUP" and members:
                    transcript_text += "\n\nTimestamped Segments by Group Member:\n"
                    max_per_member = max(12, 120 // max(1, len(members)))
                    assigned_indices = set()
                    for m in members:
                        m_id = m.get("id") or m.get("name")
                        m_start = m.get("start_time_seconds")
                        m_end = m.get("end_time_seconds")
                        m_segs = []
                        if m_start is not None and m_end is not None:
                            for idx, seg in enumerate(segments):
                                seg_start = float(seg.get("start") or 0.0)
                                seg_end = float(seg.get("end") or seg_start)
                                seg_mid = (seg_start + seg_end) / 2.0
                                if float(m_start) <= seg_mid <= float(m_end):
                                    m_segs.append(seg)
                                    assigned_indices.add(idx)
                        transcript_text += f"\n[Member: {m.get('name')} (member_id: {m_id}) | {m_start}s - {m_end}s]:\n"
                        if m_segs:
                            step = max(1, len(m_segs) // max_per_member)
                            for seg in m_segs[::step][:max_per_member]:
                                transcript_text += f"  [{seg.get('start')}s - {seg.get('end')}s]: {seg.get('text')}\n"
                        else:
                            transcript_text += "  (No timestamped segments matched this time range)\n"
                    unassigned = [seg for idx, seg in enumerate(segments) if idx not in assigned_indices]
                    if unassigned:
                        transcript_text += "\n[Unassigned / Other Segments]:\n"
                        step = max(1, len(unassigned) // 30)
                        for seg in unassigned[::step][:30]:
                            transcript_text += f"  [{seg.get('start')}s - {seg.get('end')}s]: {seg.get('text')}\n"
                else:
                    transcript_text += "\n\nKey Timestamped Segments:\n"
                    step = max(1, len(segments) // 120)
                    for seg in segments[::step][:120]:
                        transcript_text += f"[{seg.get('start')}s - {seg.get('end')}s]: {seg.get('text')}\n"
        else:
            transcript_text += "(No audio transcript available)\n"

        if slide_images:
            slide_images_text = "\nSlide Visuals Attached (inspect attached slide images for layout, readability, contrast, charts, and graphics):\n"
            for img in slide_images:
                slide_images_text += f"- {format_slide_image_label(img)}\n"
        else:
            slide_images_text = "\nSlide Visuals: (None — text-only slide evaluation)\n"

        annotated_frames = map_keyframes_to_members(video_keyframes, project_meta.get("members"))
        if annotated_frames:
            keyframes_text = "\nVideo Keyframes Attached (inspect attached images for observable eye contact, gestures, posture):\n"
            for kf in annotated_frames:
                keyframes_text += f"- {kf['label']}\n"
        else:
            keyframes_text = "\nVideo Keyframes: (None — audio-only upload or no video frames extracted)\n"

        rubric_lines: List[str] = []
        current_cat = None
        for c in RUBRIC_CRITERIA:
            if c["category_label"] != current_cat:
                current_cat = c["category_label"]
                rubric_lines.append(f"\n{current_cat}:")
            rubric_lines.append(f"{c['number']}. {c['id']} — {c['name']} (Scope: {c['scope']})")
            for score_val in (5, 4, 3, 2, 1):
                lvl = RUBRIC_LEVELS[score_val]
                desc = c["level_descriptors"][score_val]
                rubric_lines.append(f"   - {score_val} ({lvl}): {desc}")
        rubric_block = "\n".join(rubric_lines)

        actual_dur = (media_metadata or {}).get("actual_duration_seconds")
        actual_dur_line = (
            f"{actual_dur:.2f}s (authoritative FFprobe measurement — do NOT estimate or exceed this)"
            if actual_dur is not None
            else "Unknown / Unavailable (do NOT invent or estimate media duration)"
        )
        total_slides = max(
            len(slide_pages or []),
            max((int(img.get("page_number", 0)) for img in (slide_images or [])), default=0),
        )

        prompt = f"""EVALUATE THIS PRESENTATION:

Project Information:
- Title: {project_meta.get('title')}
- Topic: {project_meta.get('topic', 'N/A')}
- Objectives: {project_meta.get('objectives', 'N/A')}
- Target Audience: {project_meta.get('target_audience', 'N/A')}
- Presentation Type: {project_meta.get('presentation_type', 'INDIVIDUAL')}
- Expected Duration (Target): {project_meta.get('expected_duration_seconds', 'Flexible')}s
- Actual Media Duration: {actual_dur_line}
- Total Extracted Slides: {total_slides}
{members_text}

{slides_text}
{slide_images_text}
{docs_text}
{transcript_text}
{keyframes_text}

RUBRIC CRITERIA TO EVALUATE (1 to 5 scale: 5=EXCELLENT, 4=GOOD, 3=SATISFACTORY, 2=LIMITED, 1=UNSATISFACTORY):
{rubric_block}

JSON Output Structure:
{{
  "evaluation_summary": {{
    "headline": "Short 1-sentence verdict",
    "overall_feedback": "Constructive 2-3 paragraph coaching summary grounded in materials",
    "evidence_coverage": {{
      "evaluated_criteria": <int>,
      "not_evaluated_criteria": <int>
    }}
  }},
  "strengths": [
    {{
      "title": "Clear strength title",
      "description": "Specific explanation with evidence",
      "evidence_ids": ["ev-1"],
      "related_criteria": ["CONTENT"]
    }}
  ],
  "improvements": [
    {{
      "id": "fb-1",
      "title": "Clear action-oriented title",
      "severity": "HIGH" | "MEDIUM" | "LOW",
      "scope": "GROUP" | "INDIVIDUAL",
      "member_id": null,
      "observation": "What was observed in slide or speech",
      "impact": "Why it affects audience understanding",
      "recommendation": "Concrete suggestion to improve",
      "example": "Sample phrase or slide rewrite",
      "evidence_ids": ["ev-2"],
      "related_criteria": ["LOGICAL_ORGANIZATION"]
    }}
  ],
  "criterion_results": [
    {{
      "criterion_id": "CONTENT",
      "scope": "GROUP" | "INDIVIDUAL",
      "member_id": null,
      "status": "EVALUATED" | "NOT_EVALUATED",
      "score": 1..5 or null,
      "level": "EXCELLENT" | "GOOD" | "SATISFACTORY" | "LIMITED" | "UNSATISFACTORY" or null,
      "reason": "Clear explanation grounded in evidence or explaining why not evaluated",
      "evidence_ids": [],
      "confidence": 0.0 to 1.0 or null
    }}
  ],
  "priority_actions": [
    {{
      "title": "Action title",
      "steps": ["Step 1", "Step 2"],
      "related_feedback_ids": ["fb-1"]
    }}
  ]
}}
"""
        return prompt

    def _collect_labeled_images(
        self,
        slide_images: Optional[List[Dict[str, Any]]],
        annotated_frames: List[Dict[str, Any]],
    ) -> List[tuple]:
        items: List[tuple] = []
        for img in slide_images or []:
            b64 = img.get("image_base64", "")
            if not b64:
                continue
            items.append((
                format_slide_image_label(img),
                img.get("mime_type", "image/jpeg"),
                b64,
            ))
        for kf in annotated_frames:
            b64 = kf.get("image_base64", "")
            if not b64:
                continue
            items.append((
                kf["label"],
                kf.get("mime_type", "image/jpeg"),
                b64,
            ))
        return items

    async def evaluate_presentation(
        self,
        project_meta: Dict[str, Any],
        slide_pages: List[Dict[str, Any]],
        transcript: Dict[str, Any],
        supplementary_docs: Optional[List[Dict[str, Any]]] = None,
        video_keyframes: Optional[List[Dict[str, Any]]] = None,
        slide_images: Optional[List[Dict[str, Any]]] = None,
        media_metadata: Optional[Dict[str, Any]] = None,
    ) -> AnalysisReportPayload:
        is_gemini = (settings.AI_PROVIDER or "").lower().strip() == "gemini" or (bool(settings.GEMINI_API_KEY) and not self.api_key)
        if is_gemini:
            return await self.evaluate_with_gemini(
                project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
            )
        return await self.evaluate_with_openai(
            project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
        )

    def _build_validation_context(
        self,
        project_meta: Dict[str, Any],
        slide_pages: List[Dict[str, Any]],
        transcript: Dict[str, Any],
        supplementary_docs: Optional[List[Dict[str, Any]]] = None,
        video_keyframes: Optional[List[Dict[str, Any]]] = None,
        slide_images: Optional[List[Dict[str, Any]]] = None,
        media_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        slides_text = "\n".join((s.get("text") or "") for s in (slide_pages or []))
        docs_text = "\n".join((d.get("text") or "") for d in (supplementary_docs or []))
        transcript_text = (transcript or {}).get("full_text") or ""
        total_slides = max(
            len(slide_pages or []),
            max((int(img.get("page_number", 0)) for img in (slide_images or [])), default=0),
        )
        members_list = project_meta.get("members") or []
        member_ids_ordered: List[str] = []
        member_name_to_id: Dict[str, str] = {}
        for m in members_list:
            m_id = m.get("id") or m.get("name")
            if m_id:
                m_id_str = str(m_id)
                member_ids_ordered.append(m_id_str)
                if m.get("name"):
                    member_name_to_id[str(m["name"]).strip().lower()] = m_id_str
        valid_member_ids = set(member_ids_ordered)
        return {
            "has_slides": bool(slide_pages or slide_images),
            "has_transcript": bool(transcript_text.strip()),
            "has_keyframes": bool(video_keyframes),
            "has_docs": bool(supplementary_docs),
            "total_slides": total_slides,
            "actual_duration_seconds": (media_metadata or {}).get("actual_duration_seconds"),
            "presentation_type": project_meta.get("presentation_type", "INDIVIDUAL"),
            "valid_member_ids": valid_member_ids,
            "member_ids_ordered": member_ids_ordered,
            "member_name_to_id": member_name_to_id,
            "source_corpus": f"{transcript_text}\n{slides_text}\n{docs_text}",
        }

    async def evaluate_with_openai(
        self,
        project_meta: Dict[str, Any],
        slide_pages: List[Dict[str, Any]],
        transcript: Dict[str, Any],
        supplementary_docs: Optional[List[Dict[str, Any]]] = None,
        video_keyframes: Optional[List[Dict[str, Any]]] = None,
        slide_images: Optional[List[Dict[str, Any]]] = None,
        media_metadata: Optional[Dict[str, Any]] = None,
    ) -> AnalysisReportPayload:
        if not self.api_key:
            raise AppException(
                code="API_KEY_MISSING",
                message="OpenAI API key is required for AI evaluation.",
                status_code=500,
            )

        user_prompt = self.build_user_prompt(
            project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
        )
        validation_context = self._build_validation_context(
            project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
        )
        logger.info(
            "AI evaluation request (provider=openai, model=%s, slides=%d, slide_images=%d, keyframes=%d, transcript_chars=%d, actual_duration=%s)",
            self.model,
            len(slide_pages or []),
            len(slide_images or []),
            len(video_keyframes or []),
            len((transcript or {}).get("full_text") or ""),
            validation_context["actual_duration_seconds"],
        )
        annotated_frames = map_keyframes_to_members(video_keyframes, project_meta.get("members"))
        labeled_images = self._collect_labeled_images(slide_images, annotated_frames)

        if labeled_images:
            user_content: Any = [{"type": "text", "text": user_prompt}]
            for label, mime, b64 in labeled_images:
                user_content.append({"type": "text", "text": label})
                user_content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "low"},
                })
        else:
            user_content = user_prompt

        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_EVALUATION_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
        }

        last_error = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=120.0) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        choices = data.get("choices") or []
                        content = ((choices[0].get("message") or {}).get("content") if choices else None)
                        parsed_json = parse_llm_json(content)
                        return self._parse_and_validate_report(
                            parsed_json, fill_missing_criteria=True, validation_context=validation_context
                        )

                    err_text = resp.text
                    try:
                        err_json = resp.json()
                        err_detail = err_json.get("error", {}).get("message", err_text)
                    except Exception:
                        err_detail = err_text[:200]
                    last_error = f"OpenAI evaluation failed ({resp.status_code}): {err_detail}"
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                        await asyncio.sleep(1.0)
                        continue
                    raise AppException(
                        code="AI_EVALUATION_ERROR",
                        message=last_error,
                        status_code=500,
                    )
            except AppException:
                raise
            except (httpx.TimeoutException, httpx.RequestError) as e:
                last_error = f"Network error communicating with AI evaluation service: {str(e)}"
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                raise AppException(
                    code="AI_NETWORK_ERROR",
                    message=last_error,
                    status_code=500,
                )

        raise AppException(
            code="AI_EVALUATION_ERROR",
            message=last_error or "OpenAI evaluation failed.",
            status_code=500,
        )

    async def evaluate_with_gemini(
        self,
        project_meta: Dict[str, Any],
        slide_pages: List[Dict[str, Any]],
        transcript: Dict[str, Any],
        supplementary_docs: Optional[List[Dict[str, Any]]] = None,
        video_keyframes: Optional[List[Dict[str, Any]]] = None,
        slide_images: Optional[List[Dict[str, Any]]] = None,
        media_metadata: Optional[Dict[str, Any]] = None,
    ) -> AnalysisReportPayload:
        if not settings.GEMINI_API_KEY:
            raise AppException(
                code="API_KEY_MISSING",
                message="Google Gemini API key is required when AI_PROVIDER is set to 'gemini'.",
                status_code=500,
            )

        user_prompt = self.build_user_prompt(
            project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
        )
        validation_context = self._build_validation_context(
            project_meta, slide_pages, transcript, supplementary_docs, video_keyframes, slide_images, media_metadata
        )
        annotated_frames = map_keyframes_to_members(video_keyframes, project_meta.get("members"))
        labeled_images = self._collect_labeled_images(slide_images, annotated_frames)

        gemini_parts: List[Dict[str, Any]] = [{"text": user_prompt}]
        for label, mime, b64 in labeled_images:
            gemini_parts.append({"text": label})
            gemini_parts.append({
                "inline_data": {
                    "mime_type": mime,
                    "data": b64,
                }
            })

        model_name = settings.GEMINI_MODEL or "gemini-3.5-flash"
        candidates = [model_name]
        for fallback in ("gemini-3.5-flash", "gemini-3-flash-preview"):
            if fallback not in candidates:
                candidates.append(fallback)

        payload = {
            "system_instruction": {
                "parts": [{"text": SYSTEM_EVALUATION_PROMPT}],
            },
            "contents": [
                {
                    "parts": gemini_parts,
                }
            ],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.2,
            },
        }

        last_error = None
        for candidate in candidates:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate}:generateContent?key={settings.GEMINI_API_KEY}"
            for attempt in range(2):
                try:
                    async with httpx.AsyncClient(timeout=120.0) as client:
                        resp = await client.post(url, json=payload)
                        if resp.status_code == 200:
                            data = resp.json()
                            content = extract_gemini_text(data, error_code="AI_EVALUATION_ERROR")
                            parsed_json = parse_llm_json(content)
                            return self._parse_and_validate_report(
                                parsed_json, fill_missing_criteria=True, validation_context=validation_context
                            )

                        err_text = resp.text
                        try:
                            err_json = resp.json()
                            err_detail = err_json.get("error", {}).get("message", err_text)
                        except Exception:
                            err_detail = err_text[:200]
                        last_error = f"Gemini evaluation failed on {candidate} ({resp.status_code}): {err_detail}"

                        if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                            await asyncio.sleep(1.0)
                            continue
                        if resp.status_code in (404, 429, 503) and candidate != candidates[-1]:
                            break
                        raise AppException(
                            code="AI_EVALUATION_ERROR",
                            message=last_error,
                            status_code=500,
                        )
                except AppException:
                    raise
                except (httpx.TimeoutException, httpx.RequestError) as e:
                    last_error = f"Network error communicating with Gemini evaluation service on {candidate}: {str(e)}"
                    if attempt == 0:
                        await asyncio.sleep(1.0)
                        continue
                    if candidate != candidates[-1]:
                        break
                    raise AppException(
                        code="AI_NETWORK_ERROR",
                        message=last_error,
                        status_code=500,
                    )

        raise AppException(
            code="AI_EVALUATION_ERROR",
            message=last_error or "All candidate Gemini models failed for evaluation.",
            status_code=500,
        )

    def _apply_grounding_and_missing_data_checks(
        self,
        parsed_json: Dict[str, Any],
        validation_context: Dict[str, Any],
    ) -> None:
        """
        Deterministically enforces missing-data rules, member ID validity,
        and logs/flags out-of-range timestamps, slide numbers, or unverified quotes.
        """
        has_slides = validation_context.get("has_slides", False)
        has_transcript = validation_context.get("has_transcript", False)
        has_keyframes = validation_context.get("has_keyframes", False)
        has_docs = validation_context.get("has_docs", False)
        total_slides = validation_context.get("total_slides", 0)
        actual_dur = validation_context.get("actual_duration_seconds")
        presentation_type = validation_context.get("presentation_type", "INDIVIDUAL")
        valid_member_ids = validation_context.get("valid_member_ids") or set()
        member_name_to_id = validation_context.get("member_name_to_id") or {}
        normalized_corpus = re.sub(r"\s+", " ", (validation_context.get("source_corpus") or "").lower())

        def _resolve_member_id(raw_m_id: Any) -> Optional[str]:
            if raw_m_id is None or presentation_type != "GROUP":
                return None
            s_id = str(raw_m_id).strip()
            if s_id in valid_member_ids:
                return s_id
            return member_name_to_id.get(s_id.lower())

        def _missing_reason(crit_id: str) -> Optional[str]:
            if crit_id == "LAYOUT_VISUAL_DESIGN" and not has_slides:
                return "No slides were uploaded or extracted; visual design cannot be evaluated."
            if crit_id in ("SPEECH_PACE", "LANGUAGE_SKILLS") and not has_transcript:
                return "No audio transcript is available; oral delivery cannot be evaluated."
            if crit_id == "AUDIENCE_ENGAGEMENT" and not has_transcript and not has_keyframes:
                return "Neither audio transcript nor video keyframes are available; audience engagement cannot be evaluated."
            if crit_id == "BODY_LANGUAGE" and not has_keyframes:
                return "No video keyframes are available; body language and non-verbal communication cannot be evaluated."
            if crit_id == "MCQ_TEST" and not has_slides and not has_docs:
                return "No slides or supplementary documents were provided to inspect for MCQ questions."
            if crit_id in (
                "CONTENT",
                "LOGICAL_ORGANIZATION",
                "CREATIVITY_ORIGINALITY",
                "SIGNIFICANCE_RELEVANCE",
                "SCALE_FEASIBILITY",
                "REFERENCES_SOURCES",
            ) and not has_slides and not has_transcript and not has_docs:
                return "No slides, transcript, or supporting documents are available to evaluate this criterion."
            return None

        # 1. Enforce missing-data gating & member ID validity on criterion_results
        for crit in parsed_json.get("criterion_results", []):
            if not isinstance(crit, dict):
                continue
            crit_id = crit.get("criterion_id", "")
            missing_msg = _missing_reason(crit_id)
            if missing_msg and crit.get("status") == "EVALUATED":
                logger.warning("Downgrading unsupported criterion %s to NOT_EVALUATED: %s", crit_id, missing_msg)
                crit["status"] = "NOT_EVALUATED"
                crit["score"] = None
                crit["level"] = None
                crit["confidence"] = None
                crit["reason"] = missing_msg
            elif crit.get("status") == "EVALUATED" and crit.get("score") is None:
                logger.warning("Downgrading criterion %s with null score to NOT_EVALUATED", crit_id)
                crit["status"] = "NOT_EVALUATED"
                crit["level"] = None
                crit["confidence"] = None

            m_id = crit.get("member_id")
            if m_id is not None:
                resolved_id = _resolve_member_id(m_id)
                if resolved_id is not None:
                    crit["member_id"] = resolved_id
                else:
                    logger.warning("Clearing invalid member_id=%s on criterion %s", m_id, crit_id)
                    crit["member_id"] = None
                    if crit.get("scope") == "INDIVIDUAL" and presentation_type != "GROUP":
                        crit["scope"] = "GROUP"

        # 2. Validate member_id and cross-check timestamps, slide refs, and quotes on improvements & criteria
        for imp in parsed_json.get("improvements", []):
            if not isinstance(imp, dict):
                continue
            m_id = imp.get("member_id")
            if m_id is not None:
                resolved_id = _resolve_member_id(m_id)
                if resolved_id is not None:
                    imp["member_id"] = resolved_id
                else:
                    logger.warning("Clearing invalid member_id=%s on improvement %s", m_id, imp.get("id"))
                    imp["member_id"] = None
                    if imp.get("scope") == "INDIVIDUAL" and presentation_type != "GROUP":
                        imp["scope"] = "GROUP"

        def _check_text_claims(text: str, item_label: str) -> str:
            if not text:
                return text
            flags: List[str] = []

            if actual_dur is not None and actual_dur > 0:
                for sec_match in re.findall(r"\b(\d+(?:\.\d+)?)s\b", text):
                    if float(sec_match) > actual_dur + 2.0:
                        logger.warning(
                            "TIMESTAMP_OUT_OF_RANGE in %s: %ss > actual_duration %.2fs",
                            item_label,
                            sec_match,
                            actual_dur,
                        )
                        flags.append(f"timestamp {sec_match}s exceeds actual media duration ({actual_dur:.1f}s)")
                for mm_ss in re.findall(r"\b(\d{1,2}):(\d{2})\b", text):
                    total_sec = int(mm_ss[0]) * 60 + int(mm_ss[1])
                    if total_sec > actual_dur + 2.0:
                        logger.warning(
                            "TIMESTAMP_OUT_OF_RANGE in %s: %s:%s (%ds) > actual_duration %.2fs",
                            item_label,
                            mm_ss[0],
                            mm_ss[1],
                            total_sec,
                            actual_dur,
                        )
                        flags.append(f"timestamp {mm_ss[0]}:{mm_ss[1]} exceeds actual media duration ({actual_dur:.1f}s)")

            for slide_ref in re.findall(r"\bSlide\s+(\d+)\b", text, re.IGNORECASE):
                slide_num = int(slide_ref)
                if slide_num > total_slides:
                    logger.warning(
                        "SLIDE_REF_OUT_OF_RANGE in %s: Slide %d > total_slides %d",
                        item_label,
                        slide_num,
                        total_slides,
                    )
                    flags.append(f"Slide {slide_num} exceeds extracted slide count ({total_slides})")

            for quote in re.findall(r'"([^"]{20,})"', text):
                norm_q = re.sub(r"\s+", " ", quote.strip().lower())
                if norm_q and norm_q not in normalized_corpus:
                    logger.warning("UNVERIFIED_QUOTE in %s: %r", item_label, quote[:80])
                    flags.append("quoted excerpt could not be verified verbatim in source text")

            if flags:
                unique_flags = "; ".join(dict.fromkeys(flags))
                return f"{text} [Verification note: {unique_flags}]"
            return text

        for imp in parsed_json.get("improvements", []):
            if isinstance(imp, dict) and imp.get("observation"):
                imp["observation"] = _check_text_claims(imp["observation"], f"improvement:{imp.get('id')}")

        for crit in parsed_json.get("criterion_results", []):
            if isinstance(crit, dict) and crit.get("reason") and crit.get("status") == "EVALUATED":
                crit["reason"] = _check_text_claims(crit["reason"], f"criterion:{crit.get('criterion_id')}")

    def _parse_and_validate_report(
        self,
        parsed_json: Dict[str, Any],
        fill_missing_criteria: bool = False,
        validation_context: Optional[Dict[str, Any]] = None,
    ) -> AnalysisReportPayload:
        if not isinstance(parsed_json, dict):
            raise AppException(
                code="AI_OUTPUT_VALIDATION_ERROR",
                message="Evaluation report JSON must be an object.",
                status_code=500,
            )

        # Normalize top-level list fields if model returned null
        for list_key in ("strengths", "improvements", "criterion_results", "priority_actions"):
            if parsed_json.get(list_key) is None:
                parsed_json[list_key] = []

        # Normalize criterion_results consistency
        seen_criteria = set()
        for crit in parsed_json.get("criterion_results", []):
            if not isinstance(crit, dict):
                continue
            if crit.get("criterion_id"):
                seen_criteria.add(crit["criterion_id"])
            status = crit.get("status")
            if status == "NOT_EVALUATED":
                crit["score"] = None
                crit["level"] = None
                crit["confidence"] = None
            elif status == "EVALUATED":
                raw_score = crit.get("score")
                if isinstance(raw_score, float) and raw_score.is_integer():
                    crit["score"] = int(raw_score)
                elif isinstance(raw_score, str) and raw_score.strip().isdigit():
                    crit["score"] = int(raw_score.strip())
                if isinstance(crit.get("score"), int) and crit["score"] in RUBRIC_LEVELS:
                    crit["level"] = RUBRIC_LEVELS[crit["score"]]

        if validation_context is not None:
            self._apply_grounding_and_missing_data_checks(parsed_json, validation_context)

        seen_criteria = set()
        seen_pairs = set()
        for crit in parsed_json.get("criterion_results", []):
            if not isinstance(crit, dict):
                continue
            cid = crit.get("criterion_id")
            if cid:
                seen_criteria.add(cid)
                mid = str(crit["member_id"]) if crit.get("member_id") is not None else None
                seen_pairs.add((cid, mid))

        if fill_missing_criteria:
            presentation_type = (validation_context or {}).get("presentation_type", "INDIVIDUAL")
            member_ids_ordered = (validation_context or {}).get("member_ids_ordered") or []
            for c in RUBRIC_CRITERIA:
                if c["scope"] == "INDIVIDUAL" and presentation_type == "GROUP" and member_ids_ordered:
                    for m_id in member_ids_ordered:
                        if (c["id"], m_id) not in seen_pairs:
                            parsed_json["criterion_results"].append({
                                "criterion_id": c["id"],
                                "scope": "INDIVIDUAL",
                                "member_id": m_id,
                                "status": "NOT_EVALUATED",
                                "score": None,
                                "level": None,
                                "reason": "Criterion was omitted for this member by the evaluator and could not be verified.",
                                "evidence_ids": [],
                                "confidence": None,
                            })
                elif c["id"] not in seen_criteria:
                    parsed_json["criterion_results"].append({
                        "criterion_id": c["id"],
                        "scope": c["scope"],
                        "member_id": None,
                        "status": "NOT_EVALUATED",
                        "score": None,
                        "level": None,
                        "reason": "Criterion was omitted by the evaluator and could not be verified.",
                        "evidence_ids": [],
                        "confidence": None,
                    })

        # Calculate counts
        eval_count = sum(1 for c in parsed_json.get("criterion_results", []) if isinstance(c, dict) and c.get("status") == "EVALUATED")
        not_eval_count = sum(1 for c in parsed_json.get("criterion_results", []) if isinstance(c, dict) and c.get("status") == "NOT_EVALUATED")
        summary = parsed_json.get("evaluation_summary")
        if isinstance(summary, dict):
            if not isinstance(summary.get("evidence_coverage"), dict):
                summary["evidence_coverage"] = {}
            summary["evidence_coverage"]["evaluated_criteria"] = eval_count
            summary["evidence_coverage"]["not_evaluated_criteria"] = not_eval_count

        # Validate with Pydantic
        try:
            return AnalysisReportPayload(**parsed_json)
        except ValidationError as exc:
            raise AppException(
                code="AI_OUTPUT_VALIDATION_ERROR",
                message=f"Model output failed schema validation: {exc.errors()[0].get('msg', str(exc))}",
                status_code=500,
            )


ai_evaluation_pipeline = AIEvaluationPipeline()

