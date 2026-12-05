import asyncio
from typing import List, Optional, Dict, Any
from uuid import uuid4
import httpx

from app.core.config import settings
from app.core.errors import AppException


class FileRepository:
    def __init__(self):
        self.base_url = settings.SUPABASE_URL.rstrip("/")
        self.service_key = settings.SUPABASE_SERVICE_ROLE_KEY
        self.bucket = "presentations"
        self.headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
        }

    async def get_or_create_pending_evaluation(self, project_id: str, user_id: str) -> str:
        """Finds or creates a PENDING evaluation for this project to attach files to."""
        url = f"{self.base_url}/rest/v1/evaluations"
        params = {
            "project_id": f"eq.{project_id}",
            "user_id": f"eq.{user_id}",
            "status": "eq.PENDING",
            "order": "created_at.desc",
            "limit": "1",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.get(url, params=params, headers=self.headers)
            if res.status_code == 200:
                rows = res.json()
                if rows:
                    return rows[0]["id"]

            # Create new PENDING evaluation
            post_payload = {
                "project_id": project_id,
                "user_id": user_id,
                "status": "PENDING",
                "rubric_version": "v2.1",
            }
            create_res = await client.post(
                url,
                json=post_payload,
                headers={**self.headers, "Content-Type": "application/json", "Prefer": "return=representation"},
            )
            if create_res.status_code in (200, 201):
                return create_res.json()[0]["id"]
            raise AppException(
                code="DATABASE_ERROR",
                message=f"Failed to initialize evaluation for file upload: {create_res.text}",
                status_code=500,
            )

    async def upload_to_storage(self, storage_path: str, file_bytes: bytes, mime_type: str) -> str:
        """Uploads private binary bytes to Supabase Storage bucket with retries and extended write timeout."""
        url = f"{self.base_url}/storage/v1/object/{self.bucket}/{storage_path}"
        headers = {
            **self.headers,
            "Content-Type": mime_type,
            "x-upsert": "true",
        }
        timeout = httpx.Timeout(connect=15.0, read=120.0, write=300.0, pool=15.0)
        max_attempts = 3
        last_exc: Optional[Exception] = None
        resp: Optional[httpx.Response] = None

        for attempt in range(max_attempts):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(url, content=file_bytes, headers=headers)
                if resp.status_code in (200, 201):
                    return storage_path
                if resp.status_code in (502, 503, 504) and attempt < max_attempts - 1:
                    await asyncio.sleep(1.0 * (2 ** attempt))
                    continue
                break
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                last_exc = exc
                if attempt < max_attempts - 1:
                    await asyncio.sleep(1.0 * (2 ** attempt))
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise AppException(
                        code="STORAGE_TIMEOUT",
                        message="Uploading file to storage timed out. Please try a smaller file or retry.",
                        status_code=504,
                    )
                raise AppException(
                    code="STORAGE_ERROR",
                    message=f"Network error while uploading file to storage: {exc}",
                    status_code=502,
                )

        if resp is None or resp.status_code not in (200, 201):
            err_text = resp.text if resp is not None else str(last_exc or "Unknown error")
            raise AppException(
                code="STORAGE_ERROR",
                message=f"Failed to store private file in storage: {err_text}",
                status_code=500,
            )
        return storage_path

    async def create_file_record(
        self,
        evaluation_id: str,
        user_id: str,
        file_role: str,
        storage_path: str,
        original_filename: str,
        mime_type: str,
        size_bytes: int,
    ) -> Dict[str, Any]:
        """Creates record in evaluation_files table."""
        url = f"{self.base_url}/rest/v1/evaluation_files"
        payload = {
            "evaluation_id": evaluation_id,
            "user_id": user_id,
            "file_role": file_role,
            "storage_bucket": self.bucket,
            "storage_path": storage_path,
            "original_filename": original_filename,
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "processing_status": "UPLOADED",
        }
        headers = {
            **self.headers,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code not in (200, 201):
                raise AppException(
                    code="DATABASE_ERROR",
                    message=f"Failed to persist file metadata: {resp.text}",
                    status_code=500,
                )
            return resp.json()[0]

    async def list_files_by_evaluation(self, evaluation_id: str, user_id: str) -> List[Dict[str, Any]]:
        url = f"{self.base_url}/rest/v1/evaluation_files"
        params = {
            "evaluation_id": f"eq.{evaluation_id}",
            "user_id": f"eq.{user_id}",
            "order": "created_at.desc",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code == 200:
                return resp.json()
            return []

    async def get_file_by_id(self, file_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        url = f"{self.base_url}/rest/v1/evaluation_files"
        params = {
            "id": f"eq.{file_id}",
            "user_id": f"eq.{user_id}",
            "limit": "1",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code == 200:
                rows = resp.json()
                return rows[0] if rows else None
            return None

    async def list_latest_project_files(self, project_id: str, user_id: str) -> List[Dict[str, Any]]:
        """Returns files for the latest PENDING evaluation, or the most recent evaluation with files."""
        url = f"{self.base_url}/rest/v1/evaluations"
        params = {
            "project_id": f"eq.{project_id}",
            "user_id": f"eq.{user_id}",
            "order": "created_at.desc",
            "limit": "10",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params=params, headers=self.headers)
            if resp.status_code != 200:
                return []
            evaluations = resp.json()

        # Prefer PENDING evaluation if it has files, otherwise fall back to most recent evaluation with files
        pending_evals = [e for e in evaluations if e.get("status") == "PENDING"]
        other_evals = [e for e in evaluations if e.get("status") != "PENDING"]
        for ev in pending_evals + other_evals:
            files = await self.list_files_by_evaluation(ev["id"], user_id)
            if files:
                return files
        return []

    async def create_signed_url(self, storage_path: str, expires_in: int = 3600) -> Optional[str]:
        """Generates a short-lived signed URL for a private object in Supabase Storage."""
        base_url = getattr(self, "base_url", None)
        service_key = getattr(self, "service_key", None)
        if not base_url or not service_key:
            return None
        url = f"{base_url}/storage/v1/object/sign/{self.bucket}/{storage_path}"
        headers = {
            **self.headers,
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json={"expiresIn": expires_in}, headers=headers)
            if resp.status_code != 200:
                return None
            data = resp.json()
            signed_path = data.get("signedURL") or data.get("signedUrl")
            if not signed_path:
                return None
            if signed_path.startswith("http://") or signed_path.startswith("https://"):
                return signed_path
            if signed_path.startswith("/storage/v1"):
                return f"{base_url}{signed_path}"
            if not signed_path.startswith("/"):
                signed_path = f"/{signed_path}"
            return f"{base_url}/storage/v1{signed_path}"
        except Exception:
            return None

    async def download_from_storage(self, storage_path: str) -> bytes:
        """Downloads private file bytes from Supabase Storage."""
        url = f"{self.base_url}/storage/v1/object/{self.bucket}/{storage_path}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(url, headers=self.headers)
            if resp.status_code != 200:
                raise AppException(
                    code="STORAGE_ERROR",
                    message="Failed to download file from private storage.",
                    status_code=500,
                )
            return resp.content

    async def delete_from_storage(self, storage_paths: List[str]) -> bool:
        """Deletes private objects from Supabase Storage bucket to avoid orphans."""
        if not storage_paths:
            return True
        url = f"{self.base_url}/storage/v1/object/{self.bucket}"
        headers = {
            **self.headers,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.request("DELETE", url, json={"prefixes": storage_paths}, headers=headers)
            return resp.status_code in (200, 204)


file_repository = FileRepository()

