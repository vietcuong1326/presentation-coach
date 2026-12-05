from typing import List
from fastapi import APIRouter, Depends, UploadFile, File, Form, status
from app.core.security import AuthenticatedUser, get_current_user
from app.schemas.file import FileMetadataResponse, SlideContent
from app.services.file_service import file_service, FileService

router = APIRouter(prefix="/projects", tags=["files"])


def get_file_service() -> FileService:
    return file_service


@router.get("/{project_id}/files", response_model=List[FileMetadataResponse])
async def list_project_files(
    project_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: FileService = Depends(get_file_service),
):
    """List latest uploaded files for a project with short-lived private signed URLs."""
    return await service.list_project_files(project_id, current_user.id)


@router.get("/{project_id}/files/{file_id}/slides", response_model=List[SlideContent])
async def get_file_slides_preview(
    project_id: str,
    file_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: FileService = Depends(get_file_service),
):
    """Extract and return slide text preview for an uploaded slide file."""
    return await service.get_file_slides_preview(project_id, file_id, current_user.id)


@router.post("/{project_id}/files", response_model=FileMetadataResponse, status_code=status.HTTP_201_CREATED)
async def upload_project_file(
    project_id: str,
    file_role: str = Form(...),
    file: UploadFile = File(...),
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: FileService = Depends(get_file_service),
):
    """
    Upload slide (PDF/PPTX) or media (MP3/WAV/M4A/MP4) file for a presentation project.
    Validates ownership, file role, size limits, and stores file privately.
    """
    content = await file.read()
    return await service.upload_project_file(
        project_id=project_id,
        user_id=current_user.id,
        file_role=file_role.upper(),
        original_filename=file.filename or "uploaded_file",
        file_bytes=content,
        content_type=file.content_type,
    )

