from __future__ import annotations

import re
from typing import Dict, List, Optional

import chromadb
from chromadb.utils import embedding_functions

from .models import JobPosting


class JobStore:
    """ChromaDB-backed store for tracking processed LinkedIn jobs.

    Primary dedup: O(1) exact match on LinkedIn's numeric job_id.
    Embeddings stored for semantic queries / future analytics.
    """

    COLLECTION_NAME = "scanned_jobs"

    def __init__(self, chroma_db_path: str) -> None:
        self._client = chromadb.PersistentClient(path=chroma_db_path)
        self._ef = embedding_functions.DefaultEmbeddingFunction()
        self._collection = self._client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            embedding_function=self._ef,
            metadata={"hnsw:space": "cosine"},
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def is_seen(self, job_id: str) -> bool:
        """Return True if this job_id has already been processed."""
        result = self._collection.get(ids=[job_id])
        return len(result["ids"]) > 0

    def mark_seen(self, job: JobPosting, output_filename: str) -> None:
        """Persist job to the store so future runs skip it."""
        document = f"{job.title} at {job.company}. {job.description[:500]}"
        self._collection.add(
            ids=[job.job_id],
            documents=[document],
            metadatas=[
                {
                    "title": job.title,
                    "company": job.company,
                    "location": job.location,
                    "url": job.url,
                    "scraped_at": job.scraped_at,
                    "output_file": output_filename,
                }
            ],
        )

    def is_similar(self, job: JobPosting, threshold: float = 0.12) -> bool:
        """Return True if a near-identical job is already stored (cosine distance < threshold)."""
        if self._collection.count() == 0:
            return False
        document = f"{job.title} at {job.company}. {job.description[:500]}"
        results = self._collection.query(
            query_texts=[document],
            n_results=1,
            include=["distances"],
        )
        if not results["distances"] or not results["distances"][0]:
            return False
        return results["distances"][0][0] < threshold

    def get_all_seen_ids(self) -> List[str]:
        result = self._collection.get(include=[])
        return result["ids"]

    def get_stats(self) -> Dict:
        count = self._collection.count()
        if count == 0:
            return {"total_jobs_seen": 0, "most_recent_scraped_at": None}
        result = self._collection.get(include=["metadatas"])
        dates = [m.get("scraped_at", "") for m in result["metadatas"]]
        most_recent = max(dates) if dates else None
        return {"total_jobs_seen": count, "most_recent_scraped_at": most_recent}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def extract_job_id_from_url(url: str) -> Optional[str]:
        match = re.search(r"/jobs/view/(\d+)", url)
        return match.group(1) if match else None
