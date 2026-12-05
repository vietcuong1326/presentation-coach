import time
from uuid import uuid4
import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.main import app
from app.core.config import settings
from app.schemas.feedback import AnalysisReportPayload, CriterionResult, EvaluationSummary
from app.schemas.project import ProjectResponse
from app.services.ai_evaluator.pipeline import AIEvaluationPipeline
from app.services.transcription.service import TranscriptionService
from app.services.evaluation_service import EvaluationService
from app.repositories.evaluation_repository import EvaluationRepository
from app.repositories.file_repository import FileRepository
from app.repositories.project_repository import project_repository
from app.api.routes.evaluations import get_evaluation_service

TEST_JWT_SECRET = "test-secret-key-12345678901234567890123456789012"
USER_A_ID = "00000000-0000-0000-0000-000000000001"
USER_B_ID = "00000000-0000-0000-0000-000000000002"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
EVAL_ID = "22222222-2222-2222-2222-222222222222"


def make_valid_report_dict():
    return {
        "evaluation_summary": {
            "headline": "Well organized presentation with clear delivery.",
            "overall_feedback": "The presentation effectively introduces key concepts with strong slide alignment.",
            "evidence_coverage": {
                "evaluated_criteria": 10,
                "not_evaluated_criteria": 1,
            },
        },
        "strengths": [
            {
                "title": "Clear introductory hook",
                "description": "Presenter sets the context in slide 1 before presenting details.",
                "evidence_ids": ["ev-1"],
                "related_criteria": ["CONTENT"],
            }
        ],
        "improvements": [
            {
                "id": "fb-1",
                "title": "Bridge transitions between slides",
                "severity": "MEDIUM",
                "scope": "GROUP",
                "member_id": None,
                "observation": "Abrupt jump between slide 2 and slide 3.",
                "impact": "Audience might miss the logical connection.",
                "recommendation": "Add a connective phrase when advancing slides.",
                "example": "Having explored the challenge, let's now examine our proposed solution.",
                "evidence_ids": ["ev-2"],
                "related_criteria": ["LOGICAL_ORGANIZATION"],
            }
        ],
        "criterion_results": [
            {
                "criterion_id": "CONTENT",
                "scope": "GROUP",
                "member_id": None,
                "status": "EVALUATED",
                "score": 4,
                "level": "GOOD",
                "reason": "Comprehensive coverage of topic objectives.",
                "evidence_ids": ["ev-1"],
                "confidence": 0.9,
            },
            {
                "criterion_id": "MCQ_TEST",
                "scope": "GROUP",
                "member_id": None,
                "status": "NOT_EVALUATED",
                "score": None,
                "level": None,
                "reason": "No MCQ test questions were found in slides or attached files.",
                "evidence_ids": [],
                "confidence": None,
            },
        ],
        "priority_actions": [
            {
                "title": "Rehearse transition sentences",
                "steps": ["Write 1 bridge sentence", "Practice aloud with slides"],
                "related_feedback_ids": ["fb-1"],
            }
        ],
    }


# --- D3-03: Pydantic Schema Validation Tests ---
def test_valid_report_payload_schema():
    data = make_valid_report_dict()
    payload = AnalysisReportPayload(**data)
    assert payload.evaluation_summary.headline == data["evaluation_summary"]["headline"]
    assert len(payload.strengths) == 1
    assert len(payload.improvements) == 1
    assert payload.criterion_results[1].status == "NOT_EVALUATED"
    assert payload.criterion_results[1].score is None


def test_malformed_report_payload_rejected():
    data = make_valid_report_dict()
    data["criterion_results"][0]["score"] = 10
    with pytest.raises(ValidationError):
        AnalysisReportPayload(**data)


# --- D3-01: Transcription Service Mock Test ---
class MockTranscriptionService(TranscriptionService):
    async def transcribe_audio(self, audio_bytes: bytes, filename: str = "audio.mp3"):
        return {
            "language": "en",
            "full_text": "Good morning everyone. Today we discuss artificial intelligence in healthcare.",
            "segments": [
                {"start": 0.0, "end": 2.5, "text": "Good morning everyone."},
                {"start": 2.5, "end": 6.0, "text": "Today we discuss artificial intelligence in healthcare."},
            ],
            "provider": "whisper",
        }


# --- D3-05: AI Evaluation Pipeline Mock Test ---
class MockAIEvaluationPipeline(AIEvaluationPipeline):
    async def evaluate_presentation(self, project_meta, slide_pages, transcript):
        return AnalysisReportPayload(**make_valid_report_dict())


class MockFileRepository(FileRepository):
    async def get_or_create_pending_evaluation(self, project_id: str, user_id: str):
        return EVAL_ID

    async def list_files_by_evaluation(self, evaluation_id: str, user_id: str):
        return [
            {
                "file_role": "AUDIO",
                "storage_path": "test/path/audio.mp3",
                "original_filename": "speech.mp3",
            }
        ]


class MockEvaluationRepository(EvaluationRepository):
    def __init__(self):
        self.evaluations_db = {
            EVAL_ID: {
                "id": EVAL_ID,
                "project_id": PROJECT_ID,
                "user_id": USER_A_ID,
                "status": "PENDING",
                "rubric_version": "v2.0",
                "created_at": "2026-11-21T12:00:00Z",
            }
        }
        self.transcripts_db = {}
        self.reports_db = {}

    async def create(self, project_id: str, user_id: str):
        rec = {
            "id": EVAL_ID,
            "project_id": project_id,
            "user_id": user_id,
            "status": "PENDING",
            "rubric_version": "v2.0",
            "created_at": "2026-11-21T12:00:00Z",
        }
        self.evaluations_db[EVAL_ID] = rec
        return rec

    async def get_by_id(self, evaluation_id: str, user_id: str):
        row = self.evaluations_db.get(evaluation_id)
        if row and str(row["user_id"]) == str(user_id):
            return row
        return None

    async def update_status(self, evaluation_id: str, status: str, error_code=None, error_message=None):
        if evaluation_id in self.evaluations_db:
            self.evaluations_db[evaluation_id]["status"] = status
            self.evaluations_db[evaluation_id]["error_code"] = error_code
            self.evaluations_db[evaluation_id]["error_message"] = error_message
            return True
        return False

    async def save_transcript(self, evaluation_id, language, full_text, segments, provider="whisper"):
        rec = {
            "id": uuid4(),
            "evaluation_id": evaluation_id,
            "language": language,
            "full_text": full_text,
            "segments": segments,
            "provider": provider,
            "created_at": "2026-11-21T12:05:00Z",
        }
        self.transcripts_db[evaluation_id] = rec
        return rec

    async def get_transcript(self, evaluation_id: str, user_id: str):
        if not await self.get_by_id(evaluation_id, user_id):
            return None
        return self.transcripts_db.get(evaluation_id)

    async def save_analysis_report(self, evaluation_id, report_json, evaluated_count, not_evaluated_count, version=1):
        rec = {
            "id": uuid4(),
            "evaluation_id": evaluation_id,
            "version": version,
            "report_json": report_json,
            "evaluated_count": evaluated_count,
            "not_evaluated_count": not_evaluated_count,
            "created_at": "2026-11-21T12:10:00Z",
        }
        self.reports_db[evaluation_id] = rec
        return rec

    async def get_latest_report(self, evaluation_id: str, user_id: str):
        if not await self.get_by_id(evaluation_id, user_id):
            return None
        return self.reports_db.get(evaluation_id)


ACTIVE_MOCK_SERVICE = None


@pytest.fixture(autouse=True)
def setup_eval_test_env(monkeypatch):
    global ACTIVE_MOCK_SERVICE
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    mock_repo = MockEvaluationRepository()
    mock_file_repo = MockFileRepository()
    mock_transcriber = MockTranscriptionService()
    mock_evaluator = MockAIEvaluationPipeline()
    ACTIVE_MOCK_SERVICE = EvaluationService(
        eval_repo=mock_repo,
        file_repo=mock_file_repo,
        transcriber=mock_transcriber,
        evaluator=mock_evaluator,
    )

    async def mock_bytes(storage_path: str):
        return b"fake-audio-file-content"

    monkeypatch.setattr(ACTIVE_MOCK_SERVICE, "get_file_bytes", mock_bytes)
    app.dependency_overrides[get_evaluation_service] = lambda: ACTIVE_MOCK_SERVICE

    async def mock_get_proj(p_id: str, u_id: str):
        if p_id == PROJECT_ID and u_id == USER_A_ID:
            return ProjectResponse(
                id=PROJECT_ID,
                user_id=USER_A_ID,
                title="AI Healthcare Presentation",
                presentation_type="INDIVIDUAL",
                created_at="2026-11-21T12:00:00Z",
                updated_at="2026-11-21T12:00:00Z",
            )
        return None

    monkeypatch.setattr(project_repository, "get_by_id", mock_get_proj)
    yield
    app.dependency_overrides.clear()


def make_auth_header(user_id: str):
    payload = {
        "sub": user_id,
        "email": f"{user_id}@test.com",
        "role": "authenticated",
        "exp": int(time.time()) + 3600,
    }
    token = jwt.encode(payload, TEST_JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_create_evaluation_starts_background_task():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            f"/api/projects/{PROJECT_ID}/evaluations",
            headers=make_auth_header(USER_A_ID),
        )
        assert res.status_code == 201
        data = res.json()
        assert data["status"] == "PENDING"
        assert "id" in data


@pytest.mark.asyncio
async def test_get_evaluation_status_and_ownership():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Owner User A can read status
        res = await client.get(
            f"/api/evaluations/{EVAL_ID}",
            headers=make_auth_header(USER_A_ID),
        )
        assert res.status_code == 200
        assert res.json()["id"] == EVAL_ID

        # Unauthorized User B receives 404
        res_b = await client.get(
            f"/api/evaluations/{EVAL_ID}",
            headers=make_auth_header(USER_B_ID),
        )
        assert res_b.status_code == 404
        assert res_b.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_full_pipeline_execution_and_report_retrieval():
    global ACTIVE_MOCK_SERVICE
    # Execute full pipeline synchronously for test
    await ACTIVE_MOCK_SERVICE.run_evaluation_pipeline(EVAL_ID, PROJECT_ID, USER_A_ID)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Check report
        res = await client.get(
            f"/api/evaluations/{EVAL_ID}/report",
            headers=make_auth_header(USER_A_ID),
        )
        assert res.status_code == 200
        rep_data = res.json()
        assert "report_json" in rep_data
        report = rep_data["report_json"]
        assert len(report["strengths"]) == 1
        assert len(report["improvements"]) == 1
        assert report["improvements"][0]["recommendation"] is not None

        # 2. Check transcript
        trans_res = await client.get(
            f"/api/evaluations/{EVAL_ID}/transcript",
            headers=make_auth_header(USER_A_ID),
        )
        assert trans_res.status_code == 200
        trans = trans_res.json()
        assert "artificial intelligence" in trans["full_text"]
        assert len(trans["segments"]) == 2

        # 3. User B cannot access report (returns 404)
        rep_b = await client.get(
            f"/api/evaluations/{EVAL_ID}/report",
            headers=make_auth_header(USER_B_ID),
        )
        assert rep_b.status_code == 404


@pytest.mark.asyncio
async def test_gemini_transcription_and_evaluation_switch(monkeypatch):
    """Test AI_PROVIDER='gemini' branch execution and parsing."""
    import json
    import httpx
    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "dummy-gemini-key")

    trans_service = TranscriptionService()

    class MockRespTrans:
        status_code = 200
        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps({
                                        "language": "en",
                                        "full_text": "Good morning and welcome to our presentation.",
                                        "segments": [
                                            {"start": 0.0, "end": 2.5, "text": "Good morning and welcome to our presentation."}
                                        ],
                                    })
                                }
                            ]
                        }
                    }
                ]
            }

    async def mock_post(*args, **kwargs):
        return MockRespTrans()

    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    res = await trans_service.transcribe_audio(b"fake-audio-bytes", "test.mp3")
    assert res["provider"] == "gemini"
    assert res["full_text"] == "Good morning and welcome to our presentation."
    assert len(res["segments"]) == 1

    # Test Gemini Evaluator
    evaluator = AIEvaluationPipeline()
    valid_rep = make_valid_report_dict()

    class MockRespEval:
        status_code = 200
        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(valid_rep),
                                }
                            ]
                        }
                    }
                ]
            }

    async def mock_post_eval(*args, **kwargs):
        return MockRespEval()

    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post_eval)

    rep = await evaluator.evaluate_presentation(
        project_meta={"title": "Gemini Demo", "members": []},
        slide_pages=[],
        transcript={"full_text": "Hello world", "segments": []},
    )
    assert rep.evaluation_summary.headline == valid_rep["evaluation_summary"]["headline"]


def test_rubric_v2_structure_and_prompt():
    from app.services.ai_evaluator.rubric_data import RUBRIC_CRITERIA, RUBRIC_LEVELS, RUBRIC_VERSION

    assert RUBRIC_VERSION == "v2.1"
    assert len(RUBRIC_CRITERIA) == 12
    assert RUBRIC_LEVELS == {
        5: "EXCELLENT",
        4: "GOOD",
        3: "SATISFACTORY",
        2: "LIMITED",
        1: "UNSATISFACTORY",
    }
    for crit in RUBRIC_CRITERIA:
        assert set(crit["level_descriptors"].keys()) == {1, 2, 3, 4, 5}

    pipeline = AIEvaluationPipeline()
    prompt = pipeline.build_user_prompt(
        project_meta={"title": "AI Demo", "presentation_type": "GROUP", "members": [{"id": "m1", "name": "Alice", "start_time_seconds": 0, "end_time_seconds": 60}]},
        slide_pages=[{"page_number": 1, "text": "Intro slide"}],
        transcript={"full_text": "Hello everyone", "segments": []},
        supplementary_docs=[{"filename": "quiz.pdf", "page_number": 1, "text": "Q1: What is AI? A) ... B) ..."}],
    )
    assert "LOGICAL_ORGANIZATION" in prompt
    assert "MCQ_TEST" in prompt
    assert "quiz.pdf" in prompt
    assert "5=EXCELLENT, 4=GOOD, 3=SATISFACTORY, 2=LIMITED, 1=UNSATISFACTORY" in prompt


def test_parse_and_validate_report_allows_evaluated_mcq_and_normalizes_not_evaluated():
    pipeline = AIEvaluationPipeline()
    raw = make_valid_report_dict()
    raw["criterion_results"][1] = {
        "criterion_id": "MCQ_TEST",
        "scope": "GROUP",
        "member_id": None,
        "status": "EVALUATED",
        "score": 5,
        "level": "EXCELLENT",
        "reason": "Quiz questions are clear and aligned with key concepts.",
        "evidence_ids": ["ev-3"],
        "confidence": 0.92,
    }
    raw["criterion_results"].append(
        {
            "criterion_id": "SPEECH_PACE",
            "scope": "INDIVIDUAL",
            "member_id": "m1",
            "status": "NOT_EVALUATED",
            "score": 1,  # should be cleared to None
            "level": "UNSATISFACTORY",  # should be cleared to None
            "reason": "No audio uploaded.",
            "evidence_ids": [],
            "confidence": 0.2,
        }
    )
    validated = pipeline._parse_and_validate_report(raw)
    assert validated.criterion_results[1].status == "EVALUATED"
    assert validated.criterion_results[1].score == 5
    assert validated.criterion_results[2].status == "NOT_EVALUATED"
    assert validated.criterion_results[2].score is None
    assert validated.criterion_results[2].level is None
    assert validated.evaluation_summary.evidence_coverage.evaluated_criteria == 2
    assert validated.evaluation_summary.evidence_coverage.not_evaluated_criteria == 1


def test_map_keyframes_to_members_attribution():
    from app.services.ai_evaluator.pipeline import map_keyframes_to_members

    members = [
        {"id": "m1", "name": "Alice", "start_time_seconds": 0, "end_time_seconds": 30},
        {"id": "m2", "name": "Bob", "start_time_seconds": 25, "end_time_seconds": 60},
    ]
    frames = [
        {"timestamp_seconds": 10.0, "mime_type": "image/jpeg", "image_base64": "abc"},
        {"timestamp_seconds": 28.0, "mime_type": "image/jpeg", "image_base64": "def"},
        {"timestamp_seconds": 75.0, "mime_type": "image/jpeg", "image_base64": "ghi"},
    ]
    mapped = map_keyframes_to_members(frames, members)
    assert len(mapped) == 3
    assert mapped[0]["member_id"] == "m1"
    assert "Alice" in mapped[0]["label"]
    assert mapped[1]["member_id"] is None
    assert "ambiguous attribution" in mapped[1]["label"]
    assert mapped[2]["member_id"] is None


@pytest.mark.asyncio
async def test_multimodal_video_payloads_gemini_and_openai(monkeypatch):
    import json
    import httpx

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "fake-openai-key")

    valid_rep = make_valid_report_dict()
    captured_payloads = []

    class MockResp:
        status_code = 200
        def json(self):
            return {
                "candidates": [{"content": {"parts": [{"text": json.dumps(valid_rep)}]}}],
                "choices": [{"message": {"content": json.dumps(valid_rep)}}],
            }

    async def mock_post(self, url, **kwargs):
        captured_payloads.append((url, kwargs.get("json")))
        return MockResp()

    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    pipeline = AIEvaluationPipeline()
    keyframes = [{"timestamp_seconds": 12.0, "mime_type": "image/jpeg", "image_base64": "ZmFrZQ=="}]

    # Gemini with keyframes
    await pipeline.evaluate_with_gemini(
        project_meta={"title": "Video Demo", "members": []},
        slide_pages=[],
        transcript={"full_text": "Hello", "segments": []},
        video_keyframes=keyframes,
    )
    gemini_parts = captured_payloads[0][1]["contents"][0]["parts"]
    assert any("inline_data" in p for p in gemini_parts)

    # OpenAI with keyframes
    await pipeline.evaluate_with_openai(
        project_meta={"title": "Video Demo", "members": []},
        slide_pages=[],
        transcript={"full_text": "Hello", "segments": []},
        video_keyframes=keyframes,
    )
    openai_user_content = captured_payloads[1][1]["messages"][1]["content"]
    assert isinstance(openai_user_content, list)
    assert any(part.get("type") == "image_url" for part in openai_user_content)

    # Audio-only fallback (no keyframes)
    await pipeline.evaluate_with_openai(
        project_meta={"title": "Audio Demo", "members": []},
        slide_pages=[],
        transcript={"full_text": "Hello", "segments": []},
        video_keyframes=None,
    )
    audio_only_content = captured_payloads[2][1]["messages"][1]["content"]
    assert isinstance(audio_only_content, str)
    assert "Video Keyframes: (None" in audio_only_content


@pytest.mark.asyncio
async def test_evaluation_service_streams_video_to_disk(monkeypatch):
    from pathlib import Path

    mock_repo = MockEvaluationRepository()

    class VideoMockFileRepository(FileRepository):
        async def list_files_by_evaluation(self, evaluation_id: str, user_id: str):
            return [
                {
                    "id": str(uuid4()),
                    "evaluation_id": EVAL_ID,
                    "user_id": USER_A_ID,
                    "file_role": "VIDEO",
                    "storage_path": "test/path/video.mp4",
                    "original_filename": "talk.mp4",
                }
            ]

    mock_file_repo = VideoMockFileRepository()
    mock_transcriber = MockTranscriptionService()
    captured = {}

    class CapturingEvaluator(MockAIEvaluationPipeline):
        async def evaluate_presentation(self, project_meta, slide_pages, transcript, **kwargs):
            captured["video_keyframes"] = kwargs.get("video_keyframes")
            return await super().evaluate_presentation(project_meta, slide_pages, transcript)

    service = EvaluationService(
        eval_repo=mock_repo,
        file_repo=mock_file_repo,
        transcriber=mock_transcriber,
        evaluator=CapturingEvaluator(),
    )

    async def fake_download_to_path(storage_path: str, dest_path: Path) -> bool:
        dest_path.write_bytes(b"fake-streamed-mp4")
        return True

    def fake_extract_audio(video_path: Path, output_audio_path: Path) -> Path:
        assert video_path.exists()
        output_audio_path.write_bytes(b"fake-mp3")
        return output_audio_path

    def fake_extract_keyframes(video_path: Path, **_kwargs):
        assert video_path.exists()
        return [{"timestamp_seconds": 0.0, "mime_type": "image/jpeg", "image_base64": "ZmFrZQ=="}]

    monkeypatch.setattr(service, "download_file_to_path", fake_download_to_path)
    monkeypatch.setattr("app.services.evaluation_service.extract_audio_from_video", fake_extract_audio)
    monkeypatch.setattr("app.services.evaluation_service.extract_keyframes_from_video", fake_extract_keyframes)

    await service.run_evaluation_pipeline(EVAL_ID, PROJECT_ID, USER_A_ID)

    assert mock_repo.evaluations_db[EVAL_ID]["status"] in ("COMPLETED", "PARTIAL")
    assert len(captured["video_keyframes"]) == 1


@pytest.mark.asyncio
async def test_ai_pipeline_attaches_slide_images_for_openai_and_gemini(monkeypatch):
    import json
    import httpx

    pipeline = AIEvaluationPipeline()
    project_meta = {"title": "Vision Slide Test", "presentation_type": "INDIVIDUAL"}
    slide_pages = [{"page_number": 1, "text": "Title slide"}]
    slide_images = [
        {"page_number": 1, "mime_type": "image/jpeg", "image_base64": "c2xpZGUx", "source": "rendered_page"},
        {"page_number": 2, "mime_type": "image/jpeg", "image_base64": "c2xpZGUy", "source": "embedded_image"},
    ]
    transcript = {"full_text": "Hello everyone.", "segments": []}

    prompt = pipeline.build_user_prompt(
        project_meta, slide_pages, transcript, slide_images=slide_images
    )
    assert "[Slide 1 Image]" in prompt
    assert "[Slide 2 Embedded Graphic]" in prompt

    captured_payloads = []

    class FakeResp:
        def __init__(self, data):
            self.status_code = 200
            self._data = data
            self.text = json.dumps(data)

        def json(self):
            return self._data

    async def fake_post(self, url, **kwargs):
        captured_payloads.append((url, kwargs["json"]))
        report_json = json.dumps(make_valid_report_dict())
        if "generativelanguage.googleapis.com" in url:
            return FakeResp({"candidates": [{"content": {"parts": [{"text": report_json}]}}]})
        return FakeResp({"choices": [{"message": {"content": report_json}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(pipeline, "api_key", "test-openai-key")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-gemini-key")

    await pipeline.evaluate_with_openai(project_meta, slide_pages, transcript, slide_images=slide_images)
    openai_url, openai_body = captured_payloads[-1]
    assert "openai.com" in openai_url
    user_parts = openai_body["messages"][1]["content"]
    assert isinstance(user_parts, list)
    assert any(p.get("text") == "[Slide 1 Image]" for p in user_parts)
    assert any(p.get("type") == "image_url" for p in user_parts)

    await pipeline.evaluate_with_gemini(project_meta, slide_pages, transcript, slide_images=slide_images)
    gemini_url, gemini_body = captured_payloads[-1]
    assert "generativelanguage.googleapis.com" in gemini_url
    gemini_parts = gemini_body["contents"][0]["parts"]
    assert any(p.get("text") == "[Slide 2 Embedded Graphic]" for p in gemini_parts)
    assert any("inline_data" in p for p in gemini_parts)


@pytest.mark.asyncio
async def test_evaluation_service_passes_slide_images_from_pdf(monkeypatch):
    import fitz

    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((50, 72), "Slide 1 Visuals")
    pdf_bytes = doc.tobytes()
    doc.close()

    mock_repo = MockEvaluationRepository()

    class SlideMockFileRepository(FileRepository):
        async def list_files_by_evaluation(self, evaluation_id: str, user_id: str):
            return [
                {
                    "id": str(uuid4()),
                    "evaluation_id": EVAL_ID,
                    "user_id": USER_A_ID,
                    "file_role": "SLIDES",
                    "storage_path": "test/path/slides.pdf",
                    "original_filename": "slides.pdf",
                }
            ]

    captured = {}

    class CapturingEvaluator(MockAIEvaluationPipeline):
        async def evaluate_presentation(self, project_meta, slide_pages, transcript, **kwargs):
            captured["slide_images"] = kwargs.get("slide_images")
            return await super().evaluate_presentation(project_meta, slide_pages, transcript)

    service = EvaluationService(
        eval_repo=mock_repo,
        file_repo=SlideMockFileRepository(),
        transcriber=MockTranscriptionService(),
        evaluator=CapturingEvaluator(),
    )

    async def fake_get_file_bytes(_storage_path: str) -> bytes:
        return pdf_bytes

    monkeypatch.setattr(service, "get_file_bytes", fake_get_file_bytes)
    await service.run_evaluation_pipeline(EVAL_ID, PROJECT_ID, USER_A_ID)

    assert mock_repo.evaluations_db[EVAL_ID]["status"] in ("COMPLETED", "PARTIAL")
    assert len(captured["slide_images"]) == 1
    assert captured["slide_images"][0]["page_number"] == 1
    assert captured["slide_images"][0]["source"] == "rendered_page"


@pytest.mark.asyncio
async def test_gemini_edge_cases_fences_empty_safety_rate_limit_and_missing_criteria(monkeypatch):
    import json
    import httpx
    from app.core.errors import AppException
    from app.services.ai_evaluator.pipeline import parse_llm_json, extract_gemini_text

    # 1. Markdown code fences + surrounding text
    fenced = "Here is the evaluation:\n```json\n" + json.dumps(make_valid_report_dict()) + "\n```\n"
    parsed = parse_llm_json(fenced)
    assert parsed["evaluation_summary"]["headline"] == make_valid_report_dict()["evaluation_summary"]["headline"]

    # 2. Empty response & malformed JSON
    with pytest.raises(AppException) as empty_exc:
        parse_llm_json("   ")
    assert empty_exc.value.code == "AI_OUTPUT_FORMAT_ERROR"

    with pytest.raises(AppException) as bad_exc:
        parse_llm_json("{not valid json")
    assert bad_exc.value.code == "AI_OUTPUT_FORMAT_ERROR"

    # 3. Safety block / empty candidates
    with pytest.raises(AppException) as safety_exc:
        extract_gemini_text({"promptFeedback": {"blockReason": "SAFETY"}})
    assert safety_exc.value.code == "AI_EVALUATION_ERROR"

    with pytest.raises(AppException) as nocand_exc:
        extract_gemini_text({"candidates": []})
    assert nocand_exc.value.code == "AI_EVALUATION_ERROR"

    # 4. Rate limit 429 retry then success + missing criteria filled to 11
    pipeline = AIEvaluationPipeline()
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-gemini-key")

    async def no_sleep(_sec):
        return None

    monkeypatch.setattr("app.services.ai_evaluator.pipeline.asyncio.sleep", no_sleep)

    calls = {"count": 0}

    class FakeResp:
        def __init__(self, status_code, data):
            self.status_code = status_code
            self._data = data
            self.text = json.dumps(data)

        def json(self):
            return self._data

    async def fake_post_429_then_ok(self, url, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResp(429, {"error": {"message": "Rate limit exceeded"}})
        return FakeResp(200, {
            "candidates": [{"content": {"parts": [{"text": fenced}]}}]
        })

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post_429_then_ok)
    report = await pipeline.evaluate_with_gemini(
        {"title": "Test", "presentation_type": "INDIVIDUAL"},
        [{"page_number": 1, "text": "Slide 1"}],
        {"full_text": "Hello", "segments": []},
    )
    assert calls["count"] == 2
    assert len(report.criterion_results) == 12
    assert report.evaluation_summary.evidence_coverage.evaluated_criteria == 1
    assert report.evaluation_summary.evidence_coverage.not_evaluated_criteria == 11


@pytest.mark.asyncio
async def test_duplicate_evaluation_prevention_and_error_code_preservation(monkeypatch):
    from app.core.errors import AppException

    mock_repo = MockEvaluationRepository()
    service = EvaluationService(
        eval_repo=mock_repo,
        file_repo=MockFileRepository(),
        transcriber=MockTranscriptionService(),
        evaluator=MockAIEvaluationPipeline(),
    )

    first = await service.start_evaluation(PROJECT_ID, USER_A_ID)
    assert first["status"] == "PENDING"
    assert first["already_running"] is False

    second = await service.start_evaluation(PROJECT_ID, USER_A_ID)
    assert second["status"] == "PROCESSING"
    assert second["already_running"] is True

    # Verify AI error code is preserved
    class FailingEvaluator(MockAIEvaluationPipeline):
        async def evaluate_presentation(self, project_meta, slide_pages, transcript, **kwargs):
            raise AppException(code="AI_OUTPUT_FORMAT_ERROR", message="Bad JSON", status_code=500)

    async def mock_bytes(_path: str):
        return b"audio"

    service_ai_fail = EvaluationService(
        eval_repo=mock_repo,
        file_repo=MockFileRepository(),
        transcriber=MockTranscriptionService(),
        evaluator=FailingEvaluator(),
    )
    monkeypatch.setattr(service_ai_fail, "get_file_bytes", mock_bytes)
    await service_ai_fail.run_evaluation_pipeline(EVAL_ID, PROJECT_ID, USER_A_ID)
    assert mock_repo.evaluations_db[EVAL_ID]["status"] == "FAILED"
    assert mock_repo.evaluations_db[EVAL_ID]["error_code"] == "AI_OUTPUT_FORMAT_ERROR"

    # Verify DB failure preserves DATABASE_ERROR
    class DbFailRepo(MockEvaluationRepository):
        async def save_analysis_report(self, *args, **kwargs):
            raise AppException(code="DATABASE_ERROR", message="DB down", status_code=500)

    db_fail_repo = DbFailRepo()
    service_db_fail = EvaluationService(
        eval_repo=db_fail_repo,
        file_repo=MockFileRepository(),
        transcriber=MockTranscriptionService(),
        evaluator=MockAIEvaluationPipeline(),
    )
    monkeypatch.setattr(service_db_fail, "get_file_bytes", mock_bytes)
    await service_db_fail.run_evaluation_pipeline(EVAL_ID, PROJECT_ID, USER_A_ID)
    assert db_fail_repo.evaluations_db[EVAL_ID]["status"] == "FAILED"
    assert db_fail_repo.evaluations_db[EVAL_ID]["error_code"] == "DATABASE_ERROR"


def test_anti_hallucination_duration_missing_data_and_cross_checks(tmp_path):
    from app.core.errors import AppException
    from app.schemas.transcript import TranscriptSegment
    from app.services.file_processing.media_extractor import (
        probe_media_duration_seconds,
        probe_media_duration_from_bytes,
    )
    from app.services.transcription.service import sanitize_transcript_segments

    # 1 & 2. Authoritative duration: 3-min (180s) vs 6-min (360s) & missing metadata -> None
    assert probe_media_duration_seconds(tmp_path / "missing.mp4") is None
    assert probe_media_duration_from_bytes(b"") is None

    raw_segments = [
        TranscriptSegment(start=0.0, end=5.0, text="Welcome to our talk."),
        TranscriptSegment(start=0.0, end=5.0, text="Welcome to our talk."),  # duplicate
        TranscriptSegment(start=175.0, end=190.0, text="Thank you."),  # end clamped to 180
        TranscriptSegment(start=350.0, end=360.0, text="Hallucinated 6-minute segment."),  # dropped
    ]
    cleaned = sanitize_transcript_segments(raw_segments, max_duration_seconds=180.0)
    assert len(cleaned) == 2
    assert cleaned[1].end == 180.0

    pipeline = AIEvaluationPipeline()
    prompt_with_dur = pipeline.build_user_prompt(
        {"title": "3-Min Talk", "presentation_type": "INDIVIDUAL"},
        [{"page_number": 1, "text": "Intro"}],
        {"full_text": "Welcome to our talk.", "segments": []},
        media_metadata={"actual_duration_seconds": 180.0},
    )
    assert "Actual Media Duration: 180.00s" in prompt_with_dur
    assert "Total Extracted Slides: 1" in prompt_with_dur

    prompt_no_dur = pipeline.build_user_prompt(
        {"title": "Unknown Dur", "presentation_type": "INDIVIDUAL"},
        [],
        {"full_text": "", "segments": []},
    )
    assert "Unknown / Unavailable" in prompt_no_dur

    # 3, 4, 5, 9, 10. Missing-data gating & null score handling
    raw_report = make_valid_report_dict()
    raw_report["criterion_results"] = [
        {
            "criterion_id": "LAYOUT_VISUAL_DESIGN",
            "scope": "GROUP",
            "member_id": None,
            "status": "EVALUATED",
            "score": 5,
            "level": "EXCELLENT",
            "reason": "Great colors on Slide 12.",
            "evidence_ids": [],
            "confidence": 0.9,
        },
        {
            "criterion_id": "SPEECH_PACE",
            "scope": "INDIVIDUAL",
            "member_id": "fake-member",
            "status": "EVALUATED",
            "score": 4,
            "level": "GOOD",
            "reason": "Too fast at 360s.",
            "evidence_ids": [],
            "confidence": 0.8,
        },
        {
            "criterion_id": "AUDIENCE_ENGAGEMENT",
            "scope": "INDIVIDUAL",
            "member_id": "fake-member",
            "status": "EVALUATED",
            "score": 4,
            "level": "GOOD",
            "reason": "Good eye contact.",
            "evidence_ids": [],
            "confidence": 0.8,
        },
        {
            "criterion_id": "BODY_LANGUAGE",
            "scope": "INDIVIDUAL",
            "member_id": "fake-member",
            "status": "EVALUATED",
            "score": 4,
            "level": "GOOD",
            "reason": "Natural gestures and eye contact.",
            "evidence_ids": [],
            "confidence": 0.8,
        },
        {
            "criterion_id": "CONTENT",
            "scope": "GROUP",
            "member_id": None,
            "status": "EVALUATED",
            "score": None,  # null score on EVALUATED -> downgraded
            "level": None,
            "reason": "Some content.",
            "evidence_ids": [],
            "confidence": 0.5,
        },
    ]

    ctx_no_media_no_slides = pipeline._build_validation_context(
        project_meta={"title": "Empty", "presentation_type": "INDIVIDUAL", "members": []},
        slide_pages=[],
        transcript={"full_text": "", "segments": []},
        supplementary_docs=[],
        video_keyframes=[],
        slide_images=[],
        media_metadata={"actual_duration_seconds": 180.0},
    )
    validated_empty = pipeline._parse_and_validate_report(
        raw_report, fill_missing_criteria=True, validation_context=ctx_no_media_no_slides
    )
    by_id = {c.criterion_id: c for c in validated_empty.criterion_results}
    assert by_id["LAYOUT_VISUAL_DESIGN"].status == "NOT_EVALUATED"
    assert by_id["LAYOUT_VISUAL_DESIGN"].score is None
    assert by_id["SPEECH_PACE"].status == "NOT_EVALUATED"
    assert by_id["SPEECH_PACE"].member_id is None
    assert by_id["AUDIENCE_ENGAGEMENT"].status == "NOT_EVALUATED"
    assert by_id["BODY_LANGUAGE"].status == "NOT_EVALUATED"
    assert by_id["BODY_LANGUAGE"].score is None
    assert by_id["CONTENT"].status == "NOT_EVALUATED"
    assert validated_empty.evaluation_summary.evidence_coverage.evaluated_criteria == 0
    assert validated_empty.evaluation_summary.evidence_coverage.not_evaluated_criteria == 12

    # 6, 7, 11, 12. Cross-checks for fabricated quotes, out-of-range timestamps, slide refs, and speaker IDs
    raw_cross = make_valid_report_dict()
    raw_cross["improvements"][0]["member_id"] = "unknown-speaker-99"
    raw_cross["improvements"][0]["observation"] = (
        'At 360s on Slide 12 the speaker said "this exact fabricated sentence never appeared anywhere".'
    )
    ctx_real = pipeline._build_validation_context(
        project_meta={
            "title": "Group Talk",
            "presentation_type": "GROUP",
            "members": [{"id": "m1", "name": "Alice"}],
        },
        slide_pages=[{"page_number": 1, "text": "Actual slide one text."}],
        transcript={"full_text": "Actual spoken transcript.", "segments": []},
        media_metadata={"actual_duration_seconds": 180.0},
    )
    validated_cross = pipeline._parse_and_validate_report(raw_cross, validation_context=ctx_real)
    obs = validated_cross.improvements[0].observation
    assert validated_cross.improvements[0].member_id is None
    assert "exceeds actual media duration" in obs
    assert "exceeds extracted slide count" in obs
    assert "could not be verified verbatim" in obs

    # 8. Invalid out-of-range score rejected
    bad_score_report = make_valid_report_dict()
    bad_score_report["criterion_results"][0]["score"] = 6
    with pytest.raises(AppException) as val_exc:
        pipeline._parse_and_validate_report(bad_score_report)
    assert val_exc.value.code == "AI_OUTPUT_VALIDATION_ERROR"


def test_group_presentation_all_members_included_and_validated():
    pipeline = AIEvaluationPipeline()
    members = [
        {"id": "mem-1", "name": "Alice", "start_time_seconds": 0, "end_time_seconds": 60},
        {"id": "mem-2", "name": "Bob", "start_time_seconds": 60, "end_time_seconds": 120},
        {"id": "mem-3", "name": "Charlie", "start_time_seconds": 120, "end_time_seconds": 180},
        {"id": "mem-4", "name": "Diana", "start_time_seconds": 180, "end_time_seconds": 240},
    ]
    # 60 segments (15 per member, >4000 chars total) so members 3 & 4 fall past segments[:30] and full_text[:4000]
    segments = []
    for idx in range(60):
        start = idx * 4.0
        end = start + 3.5
        speaker_tag = f"SPEAKER_{idx // 15 + 1}_UNIQUE_PHRASE_{idx}"
        filler = " detailed explanation of presentation topic and supporting evidence"
        segments.append({"start": start, "end": end, "text": f"{speaker_tag}{filler}"})
    full_text = " ".join(s["text"] for s in segments)

    project_meta = {
        "title": "4-Member Group Talk",
        "presentation_type": "GROUP",
        "members": members,
    }
    prompt = pipeline.build_user_prompt(
        project_meta=project_meta,
        slide_pages=[{"page_number": 1, "text": "Group Slide"}],
        transcript={"full_text": full_text, "segments": segments},
    )
    # All 4 speakers' transcript segments must reach the prompt
    assert "SPEAKER_1_UNIQUE_PHRASE_0" in prompt
    assert "SPEAKER_2_UNIQUE_PHRASE_15" in prompt
    assert "SPEAKER_3_UNIQUE_PHRASE_30" in prompt
    assert "SPEAKER_4_UNIQUE_PHRASE_45" in prompt

    # Simulate LLM returning only 2 members (one by UUID, one by name) and omitting members 3 & 4
    partial_group_report = make_valid_report_dict()
    partial_group_report["criterion_results"] = [
        {
            "criterion_id": "SPEECH_PACE",
            "scope": "INDIVIDUAL",
            "member_id": "mem-1",
            "status": "EVALUATED",
            "score": 4,
            "level": "GOOD",
            "reason": "Steady pace.",
            "evidence_ids": [],
            "confidence": 0.8,
        },
        {
            "criterion_id": "SPEECH_PACE",
            "scope": "INDIVIDUAL",
            "member_id": "Bob",  # name instead of UUID
            "status": "EVALUATED",
            "score": 4,
            "level": "GOOD",
            "reason": "Clear pacing.",
            "evidence_ids": [],
            "confidence": 0.8,
        },
    ]
    ctx = pipeline._build_validation_context(
        project_meta=project_meta,
        slide_pages=[{"page_number": 1, "text": "Group Slide"}],
        transcript={"full_text": full_text, "segments": segments},
        media_metadata={"actual_duration_seconds": 240.0},
    )
    validated = pipeline._parse_and_validate_report(
        partial_group_report, fill_missing_criteria=True, validation_context=ctx
    )
    speech_results = [c for c in validated.criterion_results if c.criterion_id == "SPEECH_PACE"]
    speech_member_ids = {c.member_id for c in speech_results}
    assert speech_member_ids == {"mem-1", "mem-2", "mem-3", "mem-4"}

    # All 4 INDIVIDUAL criteria must exist for all 4 members (4 * 4 = 16)
    individual_criteria = {"AUDIENCE_ENGAGEMENT", "SPEECH_PACE", "LANGUAGE_SKILLS", "BODY_LANGUAGE"}
    for crit_id in individual_criteria:
        m_ids = {c.member_id for c in validated.criterion_results if c.criterion_id == crit_id}
        assert m_ids == {"mem-1", "mem-2", "mem-3", "mem-4"}
