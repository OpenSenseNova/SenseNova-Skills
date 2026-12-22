from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
from typing_extensions import override

from sn_image_base.configs import global_configs, is_valid_base_url
from sn_image_base.exceptions import BadConfigurationError
from sn_image_base.utils.error_utils import U1HttpErrorBase

from .core import ensure_output_path
from .core.client_base import DEFAULT_POLL_INTERVAL, T2IBaseClient
from .nano_banana import mime_type_to_suffix

DEFAULT_MODEL_SIZE: Literal["2K", "4K"] = "2K"
DEFAULT_ASPECT_RATIO = "16:9"
OUTPUT_DIR = Path("/tmp/openclaw-sn-image")
# The generator endpoint accepts only these ratios.
ASPECT_RATIOS = ("1:1", "16:9", "9:16")
MAX_ATTEMPTS = 4


class MagicHourText2ImageClient(T2IBaseClient):
    """Async client for Magic Hour project-based image generation."""

    SUBMIT_PATH = "/ai-image-generator"
    RESULT_PATH = "/image-projects"

    @override
    async def generate(
        self,
        prompt: str,
        negative_prompt: str = "",
        *,
        model: str | None = None,
        image_size: Literal["2K", "4K", "2k", "4k"] = DEFAULT_MODEL_SIZE,
        aspect_ratio: str = DEFAULT_ASPECT_RATIO,
        output_path: Path | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        **kwargs: Any,
    ) -> dict:
        resolved_model = model or self.model or global_configs.SN_IMAGE_GEN_MODEL
        if not resolved_model:
            raise BadConfigurationError(
                f"Model is not set. {global_configs.get_env_var_help('SN_IMAGE_GEN_MODEL')}"
            )
        if poll_interval < 0:
            raise ValueError("poll_interval must be greater than or equal to zero")
        if negative_prompt:
            raise ValueError(
                "Magic Hour has no negative prompt. Describe what to avoid in --prompt."
            )
        if aspect_ratio not in ASPECT_RATIOS:
            raise ValueError(
                f"Invalid aspect ratio for Magic Hour: {aspect_ratio}. "
                f"Supported: {', '.join(ASPECT_RATIOS)}"
            )

        payload = self.build_payload(
            prompt=prompt,
            model=resolved_model,
            image_size=image_size,
            aspect_ratio=aspect_ratio,
        )
        if output_path is None:
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            output_path = OUTPUT_DIR / f"t2i_{time.strftime('%Y%m%d_%H%M%S')}.png"
        output_path = ensure_output_path(output_path)

        deadline = asyncio.get_running_loop().time() + self._timeout
        client = await self._get_client()
        try:
            # Magic Hour returns the original project when a key repeats, so a
            # retried submission is not charged twice.
            submitted = await self._request(
                client,
                "POST",
                self.get_api_url(),
                poll_interval,
                json=payload,
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            project_id = submitted.get("id")
            if not project_id:
                return self._failure(
                    "InvalidResponse", "Magic Hour submission did not return a project id"
                )

            image_url = await self._poll_result(client, project_id, poll_interval, deadline)
            # A separate client keeps the API key off the download request.
            async with httpx.AsyncClient(
                timeout=self._timeout, verify=self._ssl_verify, follow_redirects=True
            ) as download_client:
                download = await download_client.get(image_url)
                download.raise_for_status()
            mime_type = download.headers.get("content-type", "").split(";")[0].strip()
            if not mime_type.startswith("image/") or not download.content:
                return self._failure("InvalidImage", "Magic Hour output is not an image")

            saved_path = output_path.with_suffix(mime_type_to_suffix(mime_type))
            saved_path.write_bytes(download.content)
            return {
                "status": "ok",
                "output": str(saved_path),
                "task_id": project_id,
                "message": "Image generated successfully",
            }
        except U1HttpErrorBase as exc:
            details = f"\n{exc.detail}" if exc.detail else ""
            return self._failure(type(exc).__name__, f"HTTP {exc.code}: {exc.message}{details}")
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return self._failure(type(exc).__name__, str(exc))

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        poll_interval: float,
        **kwargs: Any,
    ) -> dict:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = await client.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt == MAX_ATTEMPTS:
                    raise
            else:
                transient = response.status_code == 429 or response.status_code >= 500
                if not transient or attempt == MAX_ATTEMPTS:
                    return self.parse_response(response)
            await asyncio.sleep(poll_interval * attempt)
        raise AssertionError("unreachable")

    async def _poll_result(
        self,
        client: httpx.AsyncClient,
        project_id: str,
        poll_interval: float,
        deadline: float,
    ) -> str:
        url = f"{self.base_url.rstrip('/')}{self.RESULT_PATH}/{quote(project_id, safe='')}"
        while asyncio.get_running_loop().time() < deadline:
            project = await self._request(client, "GET", url, poll_interval)
            status = project.get("status")
            if status == "complete":
                downloads = project.get("downloads") or []
                if not downloads:
                    raise ValueError(f"Magic Hour project {project_id} has no download URL")
                return downloads[0]["url"]
            if status in {"error", "canceled"}:
                reason = (project.get("error") or {}).get("message") or status
                raise ValueError(f"Magic Hour project {project_id} failed: {reason}")
            await asyncio.sleep(poll_interval)
        raise ValueError(
            f"Magic Hour project {project_id} did not finish within {self._timeout:g}s. "
            "It may still finish on your account."
        )

    @property
    @override
    def api_key(self) -> str:
        api_key = self._api_key or global_configs.SN_IMAGE_GEN_API_KEY
        if not api_key:
            raise ValueError(
                "API key is missing: " + global_configs.get_env_var_help("SN_IMAGE_GEN_API_KEY")
            )
        return api_key

    @property
    @override
    def base_url(self) -> str:
        base_url = self._base_url or global_configs.SN_IMAGE_GEN_BASE_URL
        if not base_url:
            raise ValueError(
                "Base URL is missing: " + global_configs.get_env_var_help("SN_IMAGE_GEN_BASE_URL")
            )
        if not is_valid_base_url(base_url):
            raise ValueError(f"Base URL is not valid: {base_url}")
        return base_url

    @override
    def get_api_url(self, model: str | None = None) -> str:
        return f"{self.base_url.rstrip('/')}{self.SUBMIT_PATH}"

    @override
    def build_payload(
        self, prompt: str, model: str, *, image_size: str, aspect_ratio: str, **kwargs: Any
    ) -> dict:
        return {
            "model": model,
            "style": {"prompt": prompt},
            "image_count": 1,
            "resolution": image_size.lower(),
            "aspect_ratio": aspect_ratio,
        }

    @property
    @override
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _failure(error_type: str, error: str) -> dict:
        return {"status": "failed", "error_type": error_type, "error": error}
