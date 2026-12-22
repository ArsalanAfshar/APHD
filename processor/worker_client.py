from __future__ import annotations

import os

import requests


class WorkerClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None):
        self.base_url = (base_url or os.environ["WORKER_BASE_URL"]).rstrip("/")
        self.api_key = api_key or os.environ["PROCESSOR_API_KEY"]
        self.last_discovery_url_retry_after_seconds = 0
        self.last_discovery_candidate_retry_after_seconds = 0

    def check(self, *, creator_id: str, external_id: str, canonical_url: str, sha256: str | None = None, estimated_size: int | None = None, view_count: int | None = None, published_at: str | None = None) -> dict:
        payload = {
            "creator_id": creator_id,
            "external_id": external_id,
            "canonical_url": canonical_url,
            "sha256": sha256,
            "view_count": view_count,
            "published_at": published_at,
        }
        if type(estimated_size) is int and 0 < estimated_size <= 2**53 - 1:
            payload["estimated_size"] = estimated_size
        response = requests.post(
            f"{self.base_url}/internal/media/check",
            json=payload,
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code in {409, 413}:
            try:
                detail = response.json()
            except ValueError:
                detail = {"error": "processing_blocked"}
            return {"blocked": True, **detail}
        if response.status_code >= 400:
            raise RuntimeError(f"Worker source check rejected ({response.status_code}): {response.text[:300]}")
        return response.json()

    def list_thumbnail_repairs(self, limit: int = 50) -> list[dict]:
        response = requests.post(
            f"{self.base_url}/internal/media/thumbnail-repair/list",
            json={"limit": max(1, min(int(limit), 50))},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker thumbnail repair list rejected ({response.status_code}): {response.text[:300]}")
        return response.json().get("items", [])

    def repair_media_thumbnail(self, media_id: int, thumbnail_image_b64: str) -> dict:
        response = requests.post(
            f"{self.base_url}/internal/media/thumbnail-repair/complete",
            json={"media_id": media_id, "thumbnail_image_b64": thumbnail_image_b64},
            headers={"X-Processor-Key": self.api_key},
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker thumbnail repair rejected ({response.status_code}): {response.text[:300]}")
        return response.json()

    def submit_discovery_urls(self, urls: list[str]) -> dict:
        if not urls or len(urls) > 200:
            raise ValueError("Discovery URL submissions must contain 1 to 200 URLs")
        response = requests.post(
            f"{self.base_url}/internal/discovery/urls/submit",
            json={"urls": urls},
            headers={"X-Processor-Key": self.api_key},
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery URL submission rejected ({response.status_code}): {response.text[:300]}")
        return response.json()

    def claim_discovery_url(self) -> dict | None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/urls/claim",
            json={},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery URL claim rejected ({response.status_code}): {response.text[:300]}")
        result = response.json()
        self.last_discovery_url_retry_after_seconds = max(0, int(result.get("retry_after_seconds", 0) or 0))
        return result.get("candidate")

    def complete_discovery_url(self, candidate_id: int, *, outcome: str = "qualified", reason: str | None = None) -> None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/urls/complete",
            json={"candidate_id": candidate_id, "outcome": outcome, "reason": reason},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery URL completion rejected ({response.status_code})")

    def fail_discovery_url(self, candidate_id: int, error: str) -> None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/urls/fail",
            json={"candidate_id": candidate_id, "error": error[:300]},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery URL failure update rejected ({response.status_code})")

    def submit_discovery(self, items: list[dict]) -> dict:
        if not items or len(items) > 50:
            raise ValueError("Discovery submissions must contain 1 to 50 candidates")
        response = requests.post(
            f"{self.base_url}/internal/discovery/submit",
            json={"items": items},
            headers={"X-Processor-Key": self.api_key},
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery submission rejected ({response.status_code}): {response.text[:300]}")
        return response.json()

    def claim_candidate(self) -> dict | None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/claim",
            json={},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker discovery claim rejected ({response.status_code}): {response.text[:300]}")
        result = response.json()
        self.last_discovery_candidate_retry_after_seconds = max(0, int(result.get("retry_after_seconds", 0) or 0))
        return result.get("candidate")

    def complete_candidate(self, candidate_id: int) -> None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/complete",
            json={"candidate_id": candidate_id},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker candidate completion rejected ({response.status_code})")

    def fail_candidate(self, candidate_id: int, error: str) -> None:
        response = requests.post(
            f"{self.base_url}/internal/discovery/fail",
            json={"candidate_id": candidate_id, "error": error[:300]},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker candidate failure update rejected ({response.status_code})")

    def claim_job(self, *, creator_id: str, external_id: str, canonical_url: str) -> dict:
        response = requests.post(
            f"{self.base_url}/internal/jobs/claim",
            json={"creator_id": creator_id, "external_id": external_id, "canonical_url": canonical_url},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker job claim rejected ({response.status_code}): {response.text[:300]}")
        return response.json()

    def complete_job(self, job_id: int) -> None:
        response = requests.post(
            f"{self.base_url}/internal/jobs/complete",
            json={"job_id": job_id},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker job completion rejected ({response.status_code})")

    def fail_job(self, job_id: int, error: str) -> None:
        response = requests.post(
            f"{self.base_url}/internal/jobs/fail",
            json={"job_id": job_id, "error": error[:300]},
            headers={"X-Processor-Key": self.api_key},
            timeout=20,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Worker job failure update rejected ({response.status_code})")

    def ingest(self, payload: dict) -> dict:
        response = requests.post(
            f"{self.base_url}/internal/media/ingest",
            json=payload,
            headers={"X-Processor-Key": self.api_key},
            timeout=30,
        )
        if response.status_code >= 400:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:500]
            raise RuntimeError(f"Worker ingest rejected ({response.status_code}): {detail}")
        return response.json()
