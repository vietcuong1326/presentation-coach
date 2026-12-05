from typing import List
from fastapi import APIRouter, Depends, BackgroundTasks, Query, status
from app.core.security import AuthenticatedUser, get_current_user
from app.schemas.evaluation import EvaluationCreateResponse, EvaluationStatusResponse, EvaluationListItem
from app.schemas.file import FileMetadataResponse
from app.services.evaluation_service import evaluation_service, EvaluationService
from app.services.file_service import file_service, FileService

router = APIRouter(tags=["evaluations"])


def get_evaluation_service() -> EvaluationService:
    return evaluation_service


@router.post(
    "/projects/{project_id}/evaluations",
    response_model=EvaluationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_evaluation(
    project_id: str,
    background_tasks: BackgroundTasks,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """
    Start an evaluation for a project.
    Schedules AI pipeline asynchronously in the background to avoid blocking HTTP.
    """
    init_res = await service.start_evaluation(project_id, current_user.id)
    eval_id = init_res["id"]

    # Schedule background processing only if not already running
    if not init_res.get("already_running"):
        background_tasks.add_task(
            service.run_evaluation_pipeline,
            evaluation_id=eval_id,
            project_id=project_id,
            user_id=current_user.id,
        )

    return EvaluationCreateResponse(id=eval_id, status=init_res["status"])


@router.get(
    "/projects/{project_id}/evaluations",
    response_model=List[EvaluationListItem],
)
async def list_project_evaluations(
    project_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """List all evaluations for a project owned by authenticated user."""
    return await service.list_project_evaluations(project_id, current_user.id)


@router.get(
    "/evaluations",
    response_model=List[EvaluationListItem],
)
async def list_evaluations(
    limit: int = Query(30, ge=1, le=100),
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """List recent evaluations owned by the authenticated user across all projects."""
    return await service.list_user_evaluations(current_user.id, limit=limit)


@router.get("/evaluations/{evaluation_id}", response_model=EvaluationStatusResponse)
async def get_evaluation_status(
    evaluation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """Return status and safe error information for an evaluation."""
    return await service.get_evaluation_status(evaluation_id, current_user.id)


@router.get("/evaluations/{evaluation_id}/report")
async def get_evaluation_report(
    evaluation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """Return the latest generated coaching report for an evaluation."""
    return await service.get_latest_report(evaluation_id, current_user.id)


@router.get("/evaluations/{evaluation_id}/transcript")
async def get_evaluation_transcript(
    evaluation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """Return the transcript with timestamped segments."""
    return await service.get_transcript(evaluation_id, current_user.id)


@router.get("/evaluations/{evaluation_id}/files", response_model=List[FileMetadataResponse])
async def list_evaluation_files(
    evaluation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    """List uploaded files associated with an evaluation, with signed preview URLs."""
    return await file_service.list_evaluation_files(evaluation_id, current_user.id)


@router.delete("/evaluations/{evaluation_id}")
async def delete_evaluation(
    evaluation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: EvaluationService = Depends(get_evaluation_service),
):
    """Delete an evaluation and its associated private files if owned by authenticated user."""
    return await service.delete_evaluation(evaluation_id, current_user.id)

