from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel


class JobPosting(BaseModel):
    job_id: str
    title: str
    company: str
    location: str
    url: str
    date_posted: Optional[str] = None
    employment_type: Optional[str] = None
    seniority_level: Optional[str] = None
    description: str
    scraped_at: str
    connections: List[str] = []  # 2nd/3rd-degree connection names at this company


class ResumeRecommendation(BaseModel):
    section: str
    current_text: Optional[str] = None
    suggested_text: str
    rationale: str


class ClassifiedItem(BaseModel):
    item: str
    classification: str  # "High", "Medium", or "Low"


class MatchAnalysis(BaseModel):
    overall_score: int
    score_rationale: str
    strong_matches: List[ClassifiedItem]
    gaps: List[ClassifiedItem]
    keywords_present: List[str]
    keywords_missing: List[str]


class OutputRecord(BaseModel):
    job: JobPosting
    match_analysis: MatchAnalysis
    resume_recommendations: List[ResumeRecommendation]
    cover_letter: str
    generated_at: str


class AgentRunStats(BaseModel):
    jobs_found: int = 0
    jobs_skipped: int = 0
    jobs_processed: int = 0
    jobs_failed: int = 0
