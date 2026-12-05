import asyncio
import inspect
import logging
import tempfile
from pathlib import Path
from typing import Dict, Any, Optional, List
from datetime import datetime, timezone
import httpx

from app.core.config import settings
from app.core.errors import AppException
from app.repositories.project_repository import project_repository, ProjectRepository
from app.repositories.project_share_repository import (
    project_share_repository,
    ProjectShareRepository,
)
from app.repositories.file_repository import file_repository, FileRepository
from app.repositories.evaluation_repository import evaluation_repository, EvaluationRepository
from app.services.file_processing.pdf_extractor import (
    extract_text_from_pdf,
    extract_images_from_pdf,
)
from app.services.file_processing.pptx_extractor import (
    extract_text_from_pptx,
    extract_images_from_pptx,
)
from app.services.file_processing.media_extractor import (
    extract_audio_from_video,
    extract_keyframes_from_video,
    probe_media_duration_seconds,
    probe_media_duration_from_bytes,
)
from app.services.transcription.service import transcription_service, TranscriptionService
from app.services.ai_evaluator.pipeline import ai_evaluation_pipeline, AIEvaluationPipeline
from app.schemas.evaluation import EvaluationStatusResponse

logger = logging.getLogger(__name__)


class EvaluationService:
    def __init__(
        self,
        eval_repo: EvaluationRepository = evaluation_repository,
        file_repo: FileRepository = file_repository,
        transcriber: TranscriptionService = transcription_service,
        evaluator: AIEvaluationPipeline = ai_evaluation_pipeline,
        proj_repo: Optional[ProjectRepository] = None,
    ):
        self.eval_repo = eval_repo
        self.file_repo = file_repo
        self.transcriber = transcriber
        self.evaluator = evaluator
        self.proj_repo = proj_repo or project_repository
        self._active_evaluations: set[str] = set()

    async def get_file_bytes(self, storage_path: str) -> bytes:
        """Downloads private file bytes from Supabase storage."""
        dl_url = f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/presentations/{storage_path}"
        headers = {"Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(dl_url, headers=headers)
            if resp.status_code == 200:
                return resp.content
            return b""

    async def download_file_to_path(self, storage_path: str, dest_path: Path) -> bool:
        """Streams a private file from Supabase storage directly to disk to avoid RAM spikes."""
        dl_url = f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/presentations/{storage_path}"
        headers = {"Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}"}
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream("GET", dl_url, headers=headers) as resp:
                if resp.status_code != 200:
                    return False
                with dest_path.open("wb") as out_f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        if chunk:
                            out_f.write(chunk)
        return dest_path.exists() and dest_path.stat().st_size > 0

    async def start_evaluation(self, project_id: str, user_id: str) -> Dict[str, Any]:
        """Verifies ownership and initializes or retrieves the PENDING evaluation for this project."""
        project = await self.proj_repo.get_by_id(project_id, user_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Project not found or not owned by user.",
                status_code=404,
            )

        # Retrieve existing PENDING evaluation that has uploaded files attached
        eval_id = await self.file_repo.get_or_create_pending_evaluation(project_id, user_id)
        if eval_id in self._active_evaluations:
            return {"id": eval_id, "status": "PROCESSING", "already_running": True}

        existing = await self.eval_repo.get_by_id(eval_id, user_id)
        if existing and existing.get("status") == "PROCESSING":
            return {"id": eval_id, "status": "PROCESSING", "already_running": True}

        self._active_evaluations.add(eval_id)
        return {"id": eval_id, "status": "PENDING", "already_running": False}

    async def run_evaluation_pipeline(self, evaluation_id: str, project_id: str, user_id: str):
        """Asynchronous execution of extraction, transcription and AI evaluation."""
        try:
            await self.eval_repo.update_status(evaluation_id, "PROCESSING")

            # 1. Fetch project metadata
            project = await self.proj_repo.get_by_id(project_id, user_id)
            if not project:
                raise Exception("Project missing during evaluation processing")

            project_meta = project.model_dump()

            # 2. Fetch uploaded files
            files = await self.file_repo.list_files_by_evaluation(evaluation_id, user_id)

            slide_file = next((f for f in files if f.get("file_role") == "SLIDES"), None)
            media_file = next((f for f in files if f.get("file_role") in ("AUDIO", "VIDEO")), None)

            # 3. Extract slides text and images if present
            slide_pages = []
            slide_images: List[Dict[str, Any]] = []
            if slide_file:
                file_bytes = await self.get_file_bytes(slide_file["storage_path"])
                if file_bytes:
                    ext = slide_file["original_filename"].split(".")[-1].lower()
                    if ext == "pdf":
                        slide_pages = extract_text_from_pdf(file_bytes)
                        try:
                            slide_images = await asyncio.to_thread(extract_images_from_pdf, file_bytes)
                        except Exception as img_exc:
                            logger.warning(f"[{evaluation_id}] PDF slide image extraction skipped: {img_exc}")
                    elif ext == "pptx":
                        slide_pages = extract_text_from_pptx(file_bytes)
                        try:
                            slide_images = await asyncio.to_thread(extract_images_from_pptx, file_bytes)
                        except Exception as img_exc:
                            logger.warning(f"[{evaluation_id}] PPTX slide image extraction skipped: {img_exc}")

            # 3b. Extract supplementary documents (REPORT / OTHER) if present (e.g. for MCQ_TEST / references)
            supplementary_docs: List[Dict[str, Any]] = []
            for f in files:
                if f.get("file_role") in ("REPORT", "OTHER"):
                    doc_bytes = await self.get_file_bytes(f["storage_path"])
                    if not doc_bytes:
                        continue
                    fname = f.get("original_filename", "document")
                    ext = fname.split(".")[-1].lower() if "." in fname else ""
                    if ext == "pdf":
                        for page in extract_text_from_pdf(doc_bytes):
                            supplementary_docs.append({**page, "filename": fname})
                    elif ext == "pptx":
                        for page in extract_text_from_pptx(doc_bytes):
                            supplementary_docs.append({**page, "filename": fname})
                    elif ext in ("txt", "md"):
                        supplementary_docs.append({
                            "filename": fname,
                            "page_number": 1,
                            "text": doc_bytes.decode("utf-8", errors="replace"),
                        })

            # 4. Transcribe audio and extract video keyframes if media file present
            transcript_data = {"full_text": "", "segments": []}
            video_keyframes: List[Dict[str, Any]] = []
            actual_duration_seconds: Optional[float] = None
            media_type: str = "NONE"
            if media_file:
                original_name = media_file["original_filename"]
                ext = original_name.split(".")[-1].lower()
                is_video = media_file.get("file_role") == "VIDEO" or ext == "mp4"
                media_type = "VIDEO" if is_video else "AUDIO"

                audio_payload = b""
                audio_filename = original_name

                if is_video:
                    # Stream video to a single temporary file on disk (avoids holding full MP4 in RAM)
                    with tempfile.TemporaryDirectory() as tmp_dir:
                        video_path = Path(tmp_dir) / "input.mp4"
                        audio_path = Path(tmp_dir) / "extracted_audio.mp3"
                        logger.info(f"[{evaluation_id}] Streaming video from storage to disk...")
                        downloaded = await self.download_file_to_path(media_file["storage_path"], video_path)
                        if not downloaded:
                            raise Exception("Failed to download uploaded video from storage.")
                        actual_duration_seconds = await asyncio.to_thread(probe_media_duration_seconds, video_path)
                        logger.info(
                            f"[{evaluation_id}] Extracting audio & keyframes via FFmpeg (actual_duration_seconds={actual_duration_seconds})..."
                        )
                        await asyncio.to_thread(extract_audio_from_video, video_path, audio_path)
                        audio_payload = audio_path.read_bytes()
                        audio_filename = "extracted_audio.mp3"
                        video_keyframes = await asyncio.to_thread(extract_keyframes_from_video, video_path)
                else:
                    logger.info(f"[{evaluation_id}] Downloading audio from storage...")
                    audio_payload = await self.get_file_bytes(media_file["storage_path"])
                    if audio_payload:
                        actual_duration_seconds = await asyncio.to_thread(
                            probe_media_duration_from_bytes, audio_payload, original_name
                        )

                if audio_payload:
                    logger.info(
                        f"[{evaluation_id}] Transcribing audio ({len(audio_payload)} bytes, actual_duration_seconds={actual_duration_seconds})..."
                    )
                    transcribe_kwargs: Dict[str, Any] = {
                        "audio_bytes": audio_payload,
                        "filename": audio_filename,
                    }
                    transcribe_params = inspect.signature(self.transcriber.transcribe_audio).parameters
                    if actual_duration_seconds is not None and (
                        "max_duration_seconds" in transcribe_params
                        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in transcribe_params.values())
                    ):
                        transcribe_kwargs["max_duration_seconds"] = actual_duration_seconds
                    transcript_res = await self.transcriber.transcribe_audio(**transcribe_kwargs)
                    transcript_data = transcript_res
                    logger.info(
                        f"[{evaluation_id}] Transcript extracted: chars={len(transcript_res.get('full_text', ''))}, "
                        f"segments={len(transcript_res.get('segments', []))}"
                    )
                    # Save transcript
                    await self.eval_repo.save_transcript(
                        evaluation_id=evaluation_id,
                        language=transcript_res.get("language", "en"),
                        full_text=transcript_res.get("full_text", ""),
                        segments=transcript_res.get("segments", []),
                        provider=transcript_res.get("provider", "whisper"),
                    )

            media_metadata: Dict[str, Any] = {
                "media_type": media_type,
                "actual_duration_seconds": actual_duration_seconds,
                "total_slide_pages": len(slide_pages),
                "total_slide_images": len(slide_images),
                "keyframe_timestamps": [kf.get("timestamp_seconds") for kf in video_keyframes],
            }
            logger.info(f"[{evaluation_id}] Evaluation input metadata: {media_metadata}")

            # 5. Run AI Evaluator Pipeline
            eval_kwargs: Dict[str, Any] = {
                "project_meta": project_meta,
                "slide_pages": slide_pages,
                "transcript": transcript_data,
            }
            if supplementary_docs:
                eval_kwargs["supplementary_docs"] = supplementary_docs
            if video_keyframes:
                eval_kwargs["video_keyframes"] = video_keyframes
            if slide_images:
                eval_kwargs["slide_images"] = slide_images
            eval_params = inspect.signature(self.evaluator.evaluate_presentation).parameters
            if "media_metadata" in eval_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in eval_params.values()
            ):
                eval_kwargs["media_metadata"] = media_metadata
            report = await self.evaluator.evaluate_presentation(**eval_kwargs)

            # 6. Save Analysis Report
            eval_count = report.evaluation_summary.evidence_coverage.evaluated_criteria
            not_eval_count = report.evaluation_summary.evidence_coverage.not_evaluated_criteria

            await self.eval_repo.save_analysis_report(
                evaluation_id=evaluation_id,
                report_json=report.model_dump(),
                evaluated_count=eval_count,
                not_evaluated_count=not_eval_count,
                version=1,
            )

            # 7. Final status
            final_status = "PARTIAL" if not_eval_count > 0 else "COMPLETED"
            await self.eval_repo.update_status(evaluation_id, final_status)

        except Exception as e:
            err_code = e.code if isinstance(e, AppException) else "PIPELINE_ERROR"
            err_msg = e.message if isinstance(e, AppException) else str(e)
            logger.error(f"Evaluation pipeline failed for {evaluation_id} ({err_code}): {err_msg}", exc_info=True)
            await self.eval_repo.update_status(
                evaluation_id=evaluation_id,
                status="FAILED",
                error_code=err_code,
                error_message=f"Evaluation failed: {err_msg[:400]}",
            )
        finally:
            self._active_evaluations.discard(evaluation_id)

    async def _get_readable_evaluation(self, evaluation_id: str, user_id: str) -> Dict[str, Any]:
        eval_row = await self.eval_repo.get_by_id(evaluation_id, user_id)
        if eval_row:
            return eval_row
        raw_eval = await self.eval_repo.get_by_id_raw(evaluation_id)
        if raw_eval and await project_share_repository.is_shared_with_user(
            str(raw_eval["project_id"]), user_id
        ):
            return raw_eval
        raise AppException(
            code="RESOURCE_NOT_FOUND",
            message="Evaluation not found or not accessible by user.",
            status_code=404,
        )

    async def get_evaluation_status(self, evaluation_id: str, user_id: str) -> EvaluationStatusResponse:
        eval_row = await self._get_readable_evaluation(evaluation_id, user_id)
        return EvaluationStatusResponse(**eval_row)

    async def get_latest_report(self, evaluation_id: str, user_id: str) -> Dict[str, Any]:
        eval_row = await self._get_readable_evaluation(evaluation_id, user_id)
        owner_id = str(eval_row["user_id"])
        report_row = await self.eval_repo.get_latest_report(evaluation_id, owner_id)
        if not report_row:
            if eval_row.get("status") in ("PENDING", "PROCESSING"):
                return {
                    "status": eval_row["status"],
                    "message": "Evaluation is currently processing. Please check back shortly.",
                }
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Report not found for this evaluation.",
                status_code=404,
            )
        return report_row

    async def list_user_evaluations(self, user_id: str, limit: int = 30) -> List[Dict[str, Any]]:
        evals = await self.eval_repo.list_by_user(user_id, limit)
        successful_evals = [e for e in evals if e.get("status") in ("COMPLETED", "PARTIAL")]
        projects = await self.proj_repo.list_by_user(user_id)
        proj_map = {str(p.id): p for p in projects}
        results = []
        for e in successful_evals:
            p = proj_map.get(str(e.get("project_id")), None)
            e_dict = dict(e)
            e_dict["project_title"] = p.title if p else "Presentation Project"
            e_dict["presentation_type"] = p.presentation_type if p else "INDIVIDUAL"
            results.append(e_dict)
        return results

    async def list_project_evaluations(self, project_id: str, user_id: str) -> List[Dict[str, Any]]:
        project = await self.proj_repo.get_by_id(project_id, user_id)
        if not project:
            if await project_share_repository.is_shared_with_user(project_id, user_id):
                project = await self.proj_repo.get_by_id_raw(project_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Project not found or not accessible by user.",
                status_code=404,
            )
        evals = await self.eval_repo.list_by_project(project_id, str(project.user_id))
        successful_evals = [e for e in evals if e.get("status") in ("COMPLETED", "PARTIAL")]
        results = []
        for e in successful_evals:
            e_dict = dict(e)
            e_dict["project_title"] = project.title
            e_dict["presentation_type"] = project.presentation_type
            results.append(e_dict)
        return results

    async def get_transcript(self, evaluation_id: str, user_id: str) -> Dict[str, Any]:
        """Verify read access before returning transcript so unauthorized callers receive 404."""
        eval_row = await self._get_readable_evaluation(evaluation_id, user_id)
        transcript = await self.eval_repo.get_transcript(evaluation_id, str(eval_row["user_id"]))
        if not transcript:
            return {"transcript": None}
        return transcript

    async def delete_evaluation(self, evaluation_id: str, user_id: str) -> Dict[str, str]:
        """Delete an owned evaluation and clean up associated private storage objects."""
        await self.get_evaluation_status(evaluation_id, user_id)
        files = await self.file_repo.list_files_by_evaluation(evaluation_id, user_id)
        storage_paths = [f["storage_path"] for f in files if f.get("storage_path")]
        if storage_paths:
            try:
                await self.file_repo.delete_from_storage(storage_paths)
            except Exception as e:
                logger.warning(f"Failed to cleanup storage objects for evaluation {evaluation_id}: {e}")

        deleted = await self.eval_repo.delete(evaluation_id, user_id)
        if not deleted:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Evaluation not found or not owned by user.",
                status_code=404,
            )
        return {"status": "deleted"}


evaluation_service = EvaluationService()
