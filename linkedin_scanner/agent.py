from __future__ import annotations

from datetime import datetime, timezone

from .claude_analyzer import ClaudeAnalyzer
from .config import Config
from .job_store import JobStore
from .linkedin_scraper import LinkedInScraper
from .models import AgentRunStats, JobPosting, OutputRecord
from .output_writer import OutputWriter
from .resume_parser import ResumeParser

_RELEVANCE_KEYWORDS = [
    "director",
    "vp",
    "vice president",
    "engineering",
    "staff",
    "principal",
    "head of",
]

_BAY_AREA_TERMS = {
    "san francisco", "sf", "bay area", "san jose", "silicon valley",
    "palo alto", "mountain view", "sunnyvale", "santa clara", "oakland",
    "berkeley", "redwood city", "san mateo", "fremont", "cupertino",
    "san ramon", "walnut creek", "foster city", "burlingame", "menlo park",
    "south bay", "east bay", "san carlos", "belmont", "los altos",
    "milpitas", "campbell", "saratoga", "pleasanton", "dublin", "livermore",
    "hayward", "union city", "newark", "san leandro", "alameda",
    "emeryville", "daly city", "south san francisco", "san bruno",
    "san rafael", "novato", "petaluma",
}

_REMOTE_TERMS = {"remote", "united states", "anywhere", "us", "usa"}


class LinkedInScanAgent:
    def __init__(self, config: Config) -> None:
        self._config = config
        self._resume_parser = ResumeParser(config.paths.resume_pdf)
        self._job_store = JobStore(config.paths.chroma_db_dir)
        self._scraper = LinkedInScraper(config)
        self._analyzer = ClaudeAnalyzer(config.anthropic)
        self._writer = OutputWriter(config.paths.target_dir)

    def run_single(self, job_id: str) -> AgentRunStats:
        """Fetch and analyze a single job by LinkedIn job ID, bypassing all filters."""
        stats = AgentRunStats()

        resume_text = self._resume_parser.get_summary(
            self._config.anthropic.api_key, self._config.anthropic.model
        )
        resume_raw = self._resume_parser.get_cached_text()
        print(f"[agent] Resume summary ready ({len(resume_text)} chars).")

        self._scraper.start()
        try:
            job = self._scraper._fetch_job_by_id(job_id)
            if job is None:
                print(f"[agent] Could not fetch job {job_id}.")
                stats.jobs_failed += 1
                return stats

            stats.jobs_found += 1
            print(f"[agent] Processing: {job.title} @ {job.company} [{job.job_id}]")

            match, recommendations, cover_letter = self._analyzer.analyze_job(
                job,
                resume_text,
                min_cover_letter_score=self._config.agent.min_cover_letter_score,
            )
            if match is None:
                print("[agent] Analysis failed.")
                stats.jobs_failed += 1
                return stats

            print(f"[agent] Match score: {match.overall_score}/100")
            record = OutputRecord(
                job=job,
                match_analysis=match,
                resume_recommendations=recommendations,
                cover_letter=cover_letter,
                generated_at=datetime.now(timezone.utc).isoformat(),
            )
            filename = self._writer.write(record, resume_text=resume_raw)
            self._job_store.mark_seen(job, filename)
            stats.jobs_processed += 1
        except Exception as e:
            print(f"[agent] ERROR: {e}")
            stats.jobs_failed += 1
        finally:
            self._scraper.stop()

        return stats

    def run(self, max_attempts: int | None = None) -> AgentRunStats:
        stats = AgentRunStats()

        # Generate/load condensed resume summary once; cached to disk by PDF hash
        print("[agent] Loading resume summary...")
        resume_text = self._resume_parser.get_summary(
            self._config.anthropic.api_key, self._config.anthropic.model
        )
        resume_raw = self._resume_parser.get_cached_text()
        print(f"[agent] Resume summary ready ({len(resume_text)} chars).")

        db_stats = self._job_store.get_stats()
        print(f"[agent] Job store: {db_stats['total_jobs_seen']} jobs already seen.")

        print("[agent] Starting LinkedIn scraper...")
        self._scraper.start()

        try:
            for job in self._scraper.iter_jobs(max_attempts=max_attempts):
                stats.jobs_found += 1

                # Dedup check
                if self._job_store.is_seen(job.job_id):
                    print(f"[agent] SKIP (already seen): {job.title} @ {job.company} [{job.job_id}]")
                    stats.jobs_skipped += 1
                    continue

                # Relevance pre-filter — skip clearly off-target roles before API call
                if not self._is_relevant_job(job):
                    print(f"[agent] SKIP (not relevant): {job.title} @ {job.company} [{job.job_id}]")
                    stats.jobs_skipped += 1
                    continue

                # Location filter — skip roles outside SF Bay Area and not remote
                if not self._is_location_ok(job):
                    print(f"[agent] SKIP (location): {job.title} @ {job.company} — {job.location}")
                    stats.jobs_skipped += 1
                    continue

                # Semantic dedup — skip near-duplicate postings already in the store
                if self._job_store.is_similar(job, self._config.agent.semantic_dedup_threshold):
                    print(f"[agent] SKIP (semantically similar): {job.title} @ {job.company} [{job.job_id}]")
                    stats.jobs_skipped += 1
                    continue

                # Haiku triage — cheap pre-score before full Sonnet analysis
                if self._config.anthropic.enable_triage:
                    triage_score = self._analyzer.triage_job(job, resume_text)
                    if 0 <= triage_score < self._config.anthropic.triage_score_threshold:
                        print(f"[agent] SKIP (triage score {triage_score}): {job.title} @ {job.company} [{job.job_id}]")
                        stats.jobs_skipped += 1
                        continue
                    # triage_score == -1 means API error — fall through to full analysis

                print(f"[agent] Processing: {job.title} @ {job.company} [{job.job_id}]")

                try:
                    match, recommendations, cover_letter = self._analyzer.analyze_job(
                        job,
                        resume_text,
                        min_cover_letter_score=self._config.agent.min_cover_letter_score,
                    )
                    if match is None:
                        print("[agent] Analysis failed — skipping job.")
                        stats.jobs_failed += 1
                        continue

                    print(f"[agent] Match score: {match.overall_score}/100")
                    if not cover_letter:
                        print(
                            f"[agent] Cover letter skipped "
                            f"(score {match.overall_score}, threshold {self._config.agent.min_cover_letter_score})"
                        )

                    record = OutputRecord(
                        job=job,
                        match_analysis=match,
                        resume_recommendations=recommendations,
                        cover_letter=cover_letter,
                        generated_at=datetime.now(timezone.utc).isoformat(),
                    )

                    filename = self._writer.write(record, resume_text=resume_raw)
                    self._job_store.mark_seen(job, filename)
                    stats.jobs_processed += 1

                except Exception as e:
                    print(f"[agent] ERROR processing job {job.job_id}: {e}")
                    stats.jobs_failed += 1

        finally:
            self._scraper.stop()

        return stats

    @staticmethod
    def _is_relevant_job(job: JobPosting) -> bool:
        text = (job.title + " " + job.description).lower()
        return sum(1 for kw in _RELEVANCE_KEYWORDS if kw in text) >= 2

    @staticmethod
    def _is_location_ok(job: JobPosting) -> bool:
        loc = job.location.lower()
        if any(t in loc for t in _REMOTE_TERMS):
            return True
        return any(t in loc for t in _BAY_AREA_TERMS)
