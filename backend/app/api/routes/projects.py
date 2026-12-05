from typing import List
from fastapi import APIRouter, Depends, status
from app.core.security import AuthenticatedUser, get_current_user
from app.schemas.project import (
    ProjectCreate,
    ProjectUpdate,
    ProjectResponse,
    ProjectShareCreate,
    ProjectShareResponse,
)
from app.services.project_service import project_service, ProjectService

router = APIRouter(prefix="/projects", tags=["projects"])


def get_project_service() -> ProjectService:
    return project_service


@router.get("", response_model=List[ProjectResponse])
async def list_projects(
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """List all projects owned by the authenticated user."""
    return await service.list_projects(current_user.id)


@router.get("/shared", response_model=List[ProjectResponse])
async def list_shared_projects(
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """List all projects shared with the authenticated user."""
    return await service.list_shared_projects(current_user.id)


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    project_in: ProjectCreate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Create a new presentation project."""
    return await service.create_project(current_user.id, project_in)


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Get project details if owned by authenticated user."""
    return await service.get_project(project_id, current_user.id)


@router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str,
    update_in: ProjectUpdate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Update project fields if owned by authenticated user."""
    return await service.update_project(project_id, current_user.id, update_in)


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Delete a project if owned by authenticated user."""
    return await service.delete_project(project_id, current_user.id)


@router.get("/{project_id}/shares", response_model=List[ProjectShareResponse])
async def list_project_shares(
    project_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """List users this project is shared with (owner only)."""
    return await service.list_project_shares(project_id, current_user.id)


@router.post(
    "/{project_id}/shares",
    response_model=ProjectShareResponse,
    status_code=status.HTTP_201_CREATED,
)
async def share_project(
    project_id: str,
    share_in: ProjectShareCreate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Share a project (read-only) with a registered user by email (owner only)."""
    return await service.share_project(
        project_id=project_id,
        owner_id=current_user.id,
        owner_email=current_user.email,
        target_email=share_in.email,
    )


@router.delete("/{project_id}/shares/{share_id}")
async def revoke_project_share(
    project_id: str,
    share_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    service: ProjectService = Depends(get_project_service),
):
    """Revoke a user's shared access to a project (owner only)."""
    return await service.revoke_project_share(project_id, share_id, current_user.id)
