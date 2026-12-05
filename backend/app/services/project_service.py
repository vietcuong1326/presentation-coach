from typing import List, Optional
from app.core.errors import AppException
from app.schemas.project import (
    ProjectCreate,
    ProjectUpdate,
    ProjectResponse,
    ProjectShareResponse,
)
from app.repositories.project_repository import project_repository, ProjectRepository
from app.repositories.project_share_repository import (
    project_share_repository,
    ProjectShareRepository,
)


class ProjectService:
    def __init__(
        self,
        repo: ProjectRepository = project_repository,
        share_repo: ProjectShareRepository = project_share_repository,
    ):
        self.repo = repo
        self.share_repo = share_repo

    def check_warnings(self, project: ProjectResponse) -> List[str]:
        warnings: List[str] = []
        members = project.members
        # Check overlaps
        timed_members = [
            m for m in members
            if m.start_time_seconds is not None and m.end_time_seconds is not None
        ]
        sorted_members = sorted(timed_members, key=lambda x: x.start_time_seconds)
        for i in range(len(sorted_members) - 1):
            curr_m = sorted_members[i]
            next_m = sorted_members[i + 1]
            if curr_m.end_time_seconds > next_m.start_time_seconds:
                warnings.append(
                    f"Speaking time overlap detected between '{curr_m.name}' ({curr_m.start_time_seconds}s-{curr_m.end_time_seconds}s) "
                    f"and '{next_m.name}' ({next_m.start_time_seconds}s-{next_m.end_time_seconds}s). Please review."
                )

        # Check duration limit
        if project.expected_duration_seconds:
            for m in timed_members:
                if m.end_time_seconds > project.expected_duration_seconds:
                    warnings.append(
                        f"Member '{m.name}' end time ({m.end_time_seconds}s) exceeds project expected duration ({project.expected_duration_seconds}s)."
                    )
        return warnings

    async def create_project(self, user_id: str, project_in: ProjectCreate) -> ProjectResponse:
        created = await self.repo.create(user_id, project_in)
        created.warnings = self.check_warnings(created)
        return created

    async def list_projects(self, user_id: str) -> List[ProjectResponse]:
        projects = await self.repo.list_by_user(user_id)
        for p in projects:
            p.warnings = self.check_warnings(p)
        return projects

    async def list_shared_projects(self, user_id: str) -> List[ProjectResponse]:
        project_ids = await self.share_repo.list_shared_project_ids(user_id)
        projects = await self.repo.list_by_ids(project_ids)
        for p in projects:
            p.warnings = self.check_warnings(p)
        return projects

    async def get_project(self, project_id: str, user_id: str) -> ProjectResponse:
        project = await self.repo.get_by_id(project_id, user_id)
        if not project:
            is_shared = await self.share_repo.is_shared_with_user(project_id, user_id)
            if is_shared:
                project = await self.repo.get_by_id_raw(project_id)
                if project:
                    project.is_shared = True
                    project.access_role = "VIEWER"
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found.",
                status_code=404,
            )
        project.warnings = self.check_warnings(project)
        return project

    async def update_project(self, project_id: str, user_id: str, update_in: ProjectUpdate) -> ProjectResponse:
        updated = await self.repo.update(project_id, user_id, update_in)
        if not updated:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found.",
                status_code=404,
            )
        updated.warnings = self.check_warnings(updated)
        return updated

    async def delete_project(self, project_id: str, user_id: str) -> dict:
        deleted = await self.repo.delete(project_id, user_id)
        if not deleted:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found.",
                status_code=404,
            )
        return {"status": "ok", "message": "Project deleted successfully."}

    async def share_project(
        self,
        project_id: str,
        owner_id: str,
        owner_email: Optional[str],
        target_email: str,
    ) -> ProjectShareResponse:
        project = await self.repo.get_by_id(project_id, owner_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found or you are not the owner.",
                status_code=404,
            )

        normalized_target = target_email.strip().lower()
        if owner_email and normalized_target == owner_email.strip().lower():
            raise AppException(
                code="INVALID_SHARE_TARGET",
                message="You cannot share a project with yourself.",
                status_code=400,
            )

        target_user = await self.share_repo.find_user_by_email(normalized_target)
        if not target_user or not target_user.get("id"):
            raise AppException(
                code="USER_NOT_FOUND",
                message="No registered account found for this email.",
                status_code=404,
            )

        return await self.share_repo.create_share(
            project_id=project_id,
            owner_id=owner_id,
            shared_with_user_id=target_user["id"],
            shared_with_email=normalized_target,
        )

    async def list_project_shares(
        self, project_id: str, owner_id: str
    ) -> List[ProjectShareResponse]:
        project = await self.repo.get_by_id(project_id, owner_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found or you are not the owner.",
                status_code=404,
            )
        return await self.share_repo.list_shares_by_project(project_id, owner_id)

    async def revoke_project_share(
        self, project_id: str, share_id: str, owner_id: str
    ) -> dict:
        project = await self.repo.get_by_id(project_id, owner_id)
        if not project:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="The requested project was not found or you are not the owner.",
                status_code=404,
            )
        deleted = await self.share_repo.delete_share(project_id, share_id, owner_id)
        if not deleted:
            raise AppException(
                code="RESOURCE_NOT_FOUND",
                message="Share record not found.",
                status_code=404,
            )
        return {"status": "ok", "message": "Share access revoked."}


project_service = ProjectService()

