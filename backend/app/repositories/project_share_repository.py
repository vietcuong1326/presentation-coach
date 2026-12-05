from typing import List, Optional, Dict, Any
import httpx

from app.core.config import settings
from app.core.errors import AppException
from app.schemas.project import ProjectShareResponse


class ProjectShareRepository:
    def __init__(self):
        self.base_url = settings.SUPABASE_URL.rstrip("/")
        self.service_key = settings.SUPABASE_SERVICE_ROLE_KEY
        self.headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    async def find_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """Look up an existing Supabase Auth user by email (case-insensitive)."""
        target_email = email.strip().lower()
        url = f"{self.base_url}/auth/v1/admin/users"
        params = {"page": 1, "per_page": 1000}

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code != 200:
                raise AppException(
                    code="AUTH_LOOKUP_ERROR",
                    message="Failed to look up user by email.",
                    status_code=500,
                )
            data = resp.json()
            users = data.get("users", []) if isinstance(data, dict) else data
            for user in users:
                if (user.get("email") or "").strip().lower() == target_email:
                    return user
        return None

    async def create_share(
        self,
        project_id: str,
        owner_id: str,
        shared_with_user_id: str,
        shared_with_email: str,
    ) -> ProjectShareResponse:
        url = f"{self.base_url}/rest/v1/project_shares"
        payload = {
            "project_id": project_id,
            "owner_id": owner_id,
            "shared_with_user_id": shared_with_user_id,
            "shared_with_email": shared_with_email.strip().lower(),
            "role": "VIEWER",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload, headers=self.headers)
            if resp.status_code == 409 or "duplicate" in resp.text.lower():
                raise AppException(
                    code="ALREADY_SHARED",
                    message="This project is already shared with that email.",
                    status_code=409,
                )
            if resp.status_code not in (200, 201):
                raise AppException(
                    code="DATABASE_ERROR",
                    message=f"Failed to share project: {resp.text}",
                    status_code=500,
                )
            return ProjectShareResponse(**resp.json()[0])

    async def list_shares_by_project(
        self, project_id: str, owner_id: str
    ) -> List[ProjectShareResponse]:
        url = f"{self.base_url}/rest/v1/project_shares"
        params = {
            "project_id": f"eq.{project_id}",
            "owner_id": f"eq.{owner_id}",
            "select": "*",
            "order": "created_at.desc",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code != 200:
                raise AppException(
                    code="DATABASE_ERROR",
                    message=f"Failed to list project shares: {resp.text}",
                    status_code=500,
                )
            return [ProjectShareResponse(**row) for row in resp.json()]

    async def delete_share(self, project_id: str, share_id: str, owner_id: str) -> bool:
        url = f"{self.base_url}/rest/v1/project_shares"
        params = {
            "id": f"eq.{share_id}",
            "project_id": f"eq.{project_id}",
            "owner_id": f"eq.{owner_id}",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(url, params=params, headers=self.headers)
            if resp.status_code not in (200, 204):
                raise AppException(
                    code="DATABASE_ERROR",
                    message=f"Failed to revoke share: {resp.text}",
                    status_code=500,
                )
            if resp.status_code == 200 and not resp.json():
                return False
            return True

    async def list_shared_project_ids(self, user_id: str) -> List[str]:
        url = f"{self.base_url}/rest/v1/project_shares"
        params = {
            "shared_with_user_id": f"eq.{user_id}",
            "select": "project_id",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code != 200:
                return []
            return [row["project_id"] for row in resp.json()]

    async def is_shared_with_user(self, project_id: str, user_id: str) -> bool:
        url = f"{self.base_url}/rest/v1/project_shares"
        params = {
            "project_id": f"eq.{project_id}",
            "shared_with_user_id": f"eq.{user_id}",
            "select": "id",
            "limit": "1",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code != 200:
                return False
            return len(resp.json()) > 0


project_share_repository = ProjectShareRepository()

