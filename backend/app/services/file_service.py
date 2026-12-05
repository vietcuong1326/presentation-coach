import re
from pathlib import Path
from uuid import uuid4
from typing import List, Dict, Any, Optional

from app.core.config import settings
from app.core.errors import AppException
from app.repositories.project_repository import project_repository, ProjectRepository
from app.repositories.project_share_repository import project_share_repository
from app.repositories.file_repository import file_repository, FileRepository
from app.repositories.evaluation_repository import evaluation_repository, EvaluationRepository
from app.services.file_processing.pdf_extractor import extract_text_from_pdf
from app.services.file_processing.pptx_extractor import extract_text_from_pptx
from app.schemas.file import FileMetadataResponse, SlideContent


class FileService:
    def __init__(
        self,
        repo: FileRepository = file_repository,
        proj_repo: ProjectRepository = project_repository,
        eval_repo: EvaluationRepository = evaluation_repository,
    ):
        self.repo = repo
        self.proj_repo = proj_repo
        self.eval_repo = eval_repo

    def sanitize_filename(self, filename: str) -> str:
        # Keep alphanumeric, dot, dash, underscore
        clean = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
        return clean[:100]

    async def upload_project_file(
        self,
        project_id: str,
        user_id: str,
        file_role: str,
        original_filename: str,
        file_bytes: bytes,
        content_type: Optional[str] = None,
    ) -> FileMetadataResponse:
        # 1. Verify project ownership
        project = await self.proj_repo.get_by_id(project_id, user_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Project not found or not owned by user.",
                status_code=404,
            )

        # 2. Validate file role, size, and extension
        allowed_roles = {"SLIDES", "AUDIO", "VIDEO", "REPORT", "OTHER"}
        if file_role not in allowed_roles:
            raise AppException(
                code="UNSUPPORTED_FILE_ROLE",
                message=f"Unsupported file role '{file_role}'. Allowed: {', '.join(sorted(allowed_roles))}",
                status_code=400,
            )

        size_bytes = len(file_bytes)
        if size_bytes == 0:
            raise AppException(
                code="EMPTY_FILE",
                message="Uploaded file is empty.",
                status_code=400,
            )
        ext = Path(original_filename).suffix.lower()

        if file_role == "SLIDES":
            max_bytes = settings.MAX_SLIDE_SIZE_MB * 1024 * 1024
            if size_bytes > max_bytes:
                raise AppException(
                    code="FILE_TOO_LARGE",
                    message=f"Slide file exceeds maximum limit of {settings.MAX_SLIDE_SIZE_MB}MB.",
                    status_code=400,
                )
            if ext not in (".pdf", ".pptx"):
                raise AppException(
                    code="UNSUPPORTED_FILE_TYPE",
                    message="Unsupported slide format. Allowed: .pdf, .pptx",
                    status_code=400,
                )
        elif file_role in ("AUDIO", "VIDEO"):
            max_bytes = settings.MAX_MEDIA_SIZE_MB * 1024 * 1024
            if size_bytes > max_bytes:
                raise AppException(
                    code="FILE_TOO_LARGE",
                    message=f"Media file exceeds maximum limit of {settings.MAX_MEDIA_SIZE_MB}MB.",
                    status_code=400,
                )
            if ext not in (".mp3", ".wav", ".m4a", ".mp4"):
                raise AppException(
                    code="UNSUPPORTED_FILE_TYPE",
                    message="Unsupported media format. Allowed: .mp3, .wav, .m4a, .mp4",
                    status_code=400,
                )

        # 3. Get or create pending evaluation
        eval_id = await self.repo.get_or_create_pending_evaluation(project_id, user_id)

        # 4. Storage path: {user_id}/{project_id}/{file_uuid}_{clean_name}
        file_uuid = uuid4()
        clean_name = self.sanitize_filename(original_filename)
        storage_path = f"{user_id}/{project_id}/{file_uuid}_{clean_name}"

        # 5. Upload to Supabase Storage
        actual_mime = content_type or "application/octet-stream"
        await self.repo.upload_to_storage(storage_path, file_bytes, actual_mime)

        # 6. Extract text if SLIDES
        extracted_slides: Optional[List[SlideContent]] = None
        if file_role == "SLIDES":
            if ext == ".pdf":
                raw_slides = extract_text_from_pdf(file_bytes)
            elif ext == ".pptx":
                raw_slides = extract_text_from_pptx(file_bytes)
            else:
                raw_slides = []
            extracted_slides = [SlideContent(**s) for s in raw_slides]

        # 7. Persist metadata record
        record = await self.repo.create_file_record(
            evaluation_id=eval_id,
            user_id=user_id,
            file_role=file_role,
            storage_path=storage_path,
            original_filename=original_filename,
            mime_type=actual_mime,
            size_bytes=size_bytes,
        )

        preview_url = await self.repo.create_signed_url(record["storage_path"])

        return FileMetadataResponse(
            id=record["id"],
            project_id=project.id,
            user_id=project.user_id,
            file_role=record["file_role"],
            original_filename=record["original_filename"],
            mime_type=record["mime_type"],
            size_bytes=record["size_bytes"],
            processing_status=record["processing_status"],
            storage_path=record["storage_path"],
            created_at=record["created_at"],
            preview_url=preview_url,
            extracted_slides=extracted_slides,
        )

    async def _build_file_responses(
        self,
        records: List[Dict[str, Any]],
        project_id: str,
        user_id: str,
    ) -> List[FileMetadataResponse]:
        results: List[FileMetadataResponse] = []
        for record in records:
            preview_url = await self.repo.create_signed_url(record["storage_path"])
            results.append(
                FileMetadataResponse(
                    id=record["id"],
                    project_id=project_id,
                    user_id=user_id,
                    file_role=record["file_role"],
                    original_filename=record["original_filename"],
                    mime_type=record.get("mime_type"),
                    size_bytes=record.get("size_bytes") or 0,
                    processing_status=record.get("processing_status") or "UPLOADED",
                    storage_path=record["storage_path"],
                    created_at=record["created_at"],
                    preview_url=preview_url,
                )
            )
        return results

    async def _get_readable_project(self, project_id: str, user_id: str):
        project = await self.proj_repo.get_by_id(project_id, user_id)
        if not project and await project_share_repository.is_shared_with_user(project_id, user_id):
            project = await self.proj_repo.get_by_id_raw(project_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Project not found or not accessible by user.",
                status_code=404,
            )
        return project

    async def list_project_files(self, project_id: str, user_id: str) -> List[FileMetadataResponse]:
        project = await self._get_readable_project(project_id, user_id)
        owner_id = str(project.user_id)
        records = await self.repo.list_latest_project_files(project_id, owner_id)
        return await self._build_file_responses(records, str(project.id), owner_id)

    async def list_evaluation_files(self, evaluation_id: str, user_id: str) -> List[FileMetadataResponse]:
        evaluation = await self.eval_repo.get_by_id(evaluation_id, user_id)
        if not evaluation:
            raw_eval = await self.eval_repo.get_by_id_raw(evaluation_id)
            if raw_eval and await project_share_repository.is_shared_with_user(
                str(raw_eval["project_id"]), user_id
            ):
                evaluation = raw_eval
        if not evaluation:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Evaluation not found or not accessible by user.",
                status_code=404,
            )
        owner_id = str(evaluation["user_id"])
        records = await self.repo.list_files_by_evaluation(evaluation_id, owner_id)
        return await self._build_file_responses(records, str(evaluation["project_id"]), owner_id)

    async def get_file_slides_preview(self, project_id: str, file_id: str, user_id: str) -> List[SlideContent]:
        project = await self._get_readable_project(project_id, user_id)
        record = await self.repo.get_file_by_id(file_id, str(project.user_id))
        if not record or record.get("file_role") != "SLIDES":
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Slide file not found or not owned by user.",
                status_code=404,
            )
        ext = Path(record["original_filename"]).suffix.lower()
        file_bytes = await self.repo.download_from_storage(record["storage_path"])
        if ext == ".pdf":
            raw_slides = extract_text_from_pdf(file_bytes)
        elif ext == ".pptx":
            raw_slides = extract_text_from_pptx(file_bytes)
        else:
            raw_slides = []
        return [SlideContent(**s) for s in raw_slides]


file_service = FileService()

