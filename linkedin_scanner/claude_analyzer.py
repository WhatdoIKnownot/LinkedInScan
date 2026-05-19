from __future__ import annotations

import json
import re
import time
from typing import List, Optional, Tuple


def _parse_json_str(value: str):
    """Parse a JSON string (object or array) that may have markdown fences or trailing content."""
    value = re.sub(r"^```(?:json)?\s*", "", value.strip())
    value = re.sub(r"\s*```$", "", value)
    obj, _ = json.JSONDecoder().raw_decode(value.strip())
    return obj


_MA_STRING_LIST_FIELDS = ("keywords_present", "keywords_missing")
_MA_OBJECT_LIST_FIELDS = ("strong_matches", "gaps")


def _normalize_match_analysis(ma: dict) -> dict:
    """Ensure list fields in match_analysis are actual lists, not JSON strings."""
    for key in _MA_STRING_LIST_FIELDS:
        if key in ma and isinstance(ma[key], str):
            try:
                ma[key] = _parse_json_str(ma[key])
            except Exception:
                ma[key] = []
    for key in _MA_OBJECT_LIST_FIELDS:
        if key in ma and isinstance(ma[key], str):
            try:
                ma[key] = _parse_json_str(ma[key])
            except Exception:
                ma[key] = []
        # Ensure each item is a dict with required fields
        if key in ma and isinstance(ma[key], list):
            normalized = []
            for item in ma[key]:
                if isinstance(item, str):
                    normalized.append({"item": item, "classification": "Medium"})
                elif isinstance(item, dict):
                    normalized.append(item)
            ma[key] = normalized
    return ma

import anthropic

from .config import AnthropicConfig
from .models import JobPosting, MatchAnalysis, ResumeRecommendation

# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------

_TRIAGE_JOB_TOOL = {
    "name": "triage_job",
    "description": "Score job-candidate match 0-100.",
    "input_schema": {
        "type": "object",
        "properties": {
            "score": {"type": "integer", "description": "0-100 match score"},
            "reason": {"type": "string", "description": "One sentence rationale"},
        },
        "required": ["score", "reason"],
    },
}

_ANALYZE_JOB_TOOL = {
    "name": "analyze_job",
    "description": "Structured analysis of a job against the candidate's profile.",
    "input_schema": {
        "type": "object",
        "properties": {
            "match_analysis": {
                "type": "object",
                "properties": {
                    "overall_score": {
                        "type": "integer",
                        "description": "Match score 0–100",
                    },
                    "score_rationale": {
                        "type": "string",
                        "description": "2-3 sentences explaining the score",
                    },
                    "strong_matches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item": {"type": "string", "description": "The matched skill or experience"},
                                "classification": {"type": "string", "enum": ["High", "Medium", "Low"], "description": "High = extremely important to the role, Medium = relevant but secondary, Low = minor alignment"},
                            },
                            "required": ["item", "classification"],
                        },
                        "description": "Candidate strengths aligned to JD, each classified by importance to the role",
                    },
                    "gaps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item": {"type": "string", "description": "The missing requirement or gap"},
                                "classification": {"type": "string", "enum": ["High", "Medium", "Low"], "description": "High = critical gap that is hard to overcome and not easily incorporated, Medium = notable gap but partially bridgeable, Low = minor or nice-to-have gap"},
                            },
                            "required": ["item", "classification"],
                        },
                        "description": "Missing requirements or gaps, each classified by severity",
                    },
                    "keywords_present": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "JD keywords in the resume",
                    },
                    "keywords_missing": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "JD keywords absent from resume",
                    },
                },
                "required": [
                    "overall_score",
                    "score_rationale",
                    "strong_matches",
                    "gaps",
                    "keywords_present",
                    "keywords_missing",
                ],
            },
            "resume_recommendations": {
                "type": "array",
                "description": "4-6 targeted resume edits for this role",
                "items": {
                    "type": "object",
                    "properties": {
                        "section": {"type": "string", "description": "Resume section"},
                        "current_text": {"type": "string", "description": "Text to replace, or null"},
                        "suggested_text": {"type": "string", "description": "Replacement text"},
                        "rationale": {"type": "string", "description": "Why this improves ATS fit"},
                    },
                    "required": ["section", "suggested_text", "rationale"],
                },
            },
            "cover_letter": {
                "type": "string",
                "description": "Cover letter body (3-4 paragraphs, <400 words). Empty if score below threshold.",
            },
        },
        "required": ["match_analysis", "resume_recommendations", "cover_letter"],
    },
}

_SYSTEM_INSTRUCTIONS = (
    "You are a senior technical recruiter and career coach specializing in engineering leadership "
    "roles at fintech and payments companies. Analyze job descriptions with precision and honesty. "
    "Provide targeted, specific resume edits — never generic advice. "
    "When writing cover letters: confident, direct, first-person voice. No hollow openers like "
    "'excited to apply', 'passionate about', 'I believe', or 'at the intersection of'."
)

_TRIAGE_SYSTEM_INSTRUCTIONS = (
    "You are a recruiter. Score the match between the candidate profile and the job description. "
    "Return a score 0-100 and one sentence rationale."
)

# ---------------------------------------------------------------------------
# JD preprocessing
# ---------------------------------------------------------------------------

_KEEP_HEADERS = re.compile(
    r"^(requirements?|qualifications?|what you.ll do|responsibilities|"
    r"skills|experience|about the role|your role|what we.re looking for|"
    r"the role|role overview|key responsibilities|what you.ll bring|"
    r"who you are|minimum qualifications?|preferred qualifications?)",
    re.IGNORECASE,
)

_DROP_HEADERS = re.compile(
    r"^(about (us|the company|our company|papaya)|benefits?|compensation|"
    r"eeo|equal opportunity|why (join|work)|perks?|what we offer|"
    r"our values?|culture)",
    re.IGNORECASE,
)

_SECTION_SPLIT = re.compile(r"\n(?=[A-Z][^\n]{3,60}\n)", re.MULTILINE)


def _preprocess_jd(description: str, max_chars: int = 2000) -> str:
    """Extract relevant JD sections; fall back to plain truncation if no headers found."""
    parts = _SECTION_SPLIT.split(description)
    if len(parts) <= 1:
        # No section structure detected — plain truncation
        return description[:max_chars]

    kept: list[str] = []
    drop_next = False
    for part in parts:
        header_line = part.strip().split("\n")[0]
        if _DROP_HEADERS.match(header_line):
            drop_next = True
            continue
        if _KEEP_HEADERS.match(header_line):
            drop_next = False
            kept.append(part.strip())
        elif not drop_next:
            kept.append(part.strip())

    result = "\n\n".join(kept) if kept else description
    return result[:max_chars]


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class ClaudeAnalyzer:
    """Single Claude API call per job using tool use for structured output and prompt caching."""

    def __init__(self, config: AnthropicConfig) -> None:
        self._client = anthropic.Anthropic(api_key=config.api_key, timeout=120.0)
        self._model = config.model
        self._triage_model = config.triage_model

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def triage_job(self, job: JobPosting, resume_text: str) -> int:
        """Quick Haiku pre-score. Returns 0-100, or -1 on failure."""
        prompt = (
            f"JOB TITLE: {job.title}\n"
            f"COMPANY: {job.company}\n\n"
            f"JOB DESCRIPTION:\n{job.description[:1500]}"
        )
        result = self._call_claude_tool(
            system=_TRIAGE_SYSTEM_INSTRUCTIONS,
            resume_text=resume_text,
            user=prompt,
            tools=[_TRIAGE_JOB_TOOL],
            tool_name="triage_job",
            model=self._triage_model,
            max_tokens=150,
            log_prefix="claude/triage",
        )
        if result is None:
            return -1
        try:
            return int(result["score"])
        except (KeyError, ValueError, TypeError):
            return -1

    def analyze_job(
        self,
        job: JobPosting,
        resume_text: str,
        min_cover_letter_score: int = 70,
    ) -> Tuple[Optional[MatchAnalysis], List[ResumeRecommendation], str]:
        """Analyze a job in a single API call. Returns (match, recommendations, cover_letter)."""

        connections_line = (
            f"\nCONNECTIONS AT COMPANY: {', '.join(job.connections)}"
            if job.connections else ""
        )
        prompt = f"""Analyze this job opportunity against the candidate's profile.

JOB TITLE: {job.title}
COMPANY: {job.company}
LOCATION: {job.location}{connections_line}

JOB DESCRIPTION:
{_preprocess_jd(job.description)}

TASKS:
1. Score the match (overall_score 0–100) with rationale, strong matches, gaps, and keyword analysis.
2. Provide 4–6 specific, actionable resume recommendations to tailor the candidate's resume for this exact role. Focus on quantifiable achievements, exact JD keywords to incorporate, and reframing existing experience.
3. Write a cover letter ONLY if overall_score >= {min_cover_letter_score}. Otherwise set cover_letter to "".

COVER LETTER INSTRUCTIONS (when writing one):
- CANDIDATE: Vikas Prabhakar, San Carlos, CA
- CURRENT ROLE: Engineering Director at Papaya Payments (reports to CTO)
- 3–4 paragraphs, under 400 words
- Para 1: Specific hook connecting {job.company}'s domain/mission to Vikas's expertise
- Para 2: Most relevant leadership achievement mapped to their biggest stated need (use numbers)
- Para 3: Second achievement + forward-looking value proposition
- Para 4: Brief, direct close
- NO subject line, NO address block, NO salutation — just body paragraphs"""

        result = self._call_claude_tool(
            system=_SYSTEM_INSTRUCTIONS,
            resume_text=resume_text,
            user=prompt,
            max_tokens=3000,
        )
        if result is None:
            return None, [], ""

        match: Optional[MatchAnalysis] = None
        try:
            ma = result["match_analysis"]
            if isinstance(ma, str):
                ma = _parse_json_str(ma)
            ma = _normalize_match_analysis(ma)
            match = MatchAnalysis(**ma)
        except Exception as e:
            print(f"[claude] MatchAnalysis validation error: {e}")
            return None, [], ""

        recommendations: List[ResumeRecommendation] = []
        for item in result.get("resume_recommendations", []):
            try:
                if isinstance(item, str):
                    item = _parse_json_str(item)
                recommendations.append(ResumeRecommendation(**item))
            except Exception as e:
                print(f"[claude] ResumeRecommendation validation error: {e}")

        cover_letter = result.get("cover_letter", "")
        return match, recommendations, cover_letter

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _call_claude_tool(
        self,
        system: str,
        resume_text: str,
        user: str,
        tools: list | None = None,
        tool_name: str = "analyze_job",
        model: str | None = None,
        max_tokens: int = 1500,
        log_prefix: str = "claude",
    ) -> Optional[dict]:
        """Call Claude with tool use and prompt caching. Returns the tool input dict."""
        if tools is None:
            tools = [_ANALYZE_JOB_TOOL]
        if model is None:
            model = self._model

        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = self._client.beta.messages.create(
                    model=model,
                    max_tokens=max_tokens,
                    system=[
                        {"type": "text", "text": system},
                        {
                            "type": "text",
                            "text": f"CANDIDATE RESUME SUMMARY:\n{resume_text}",
                            "cache_control": {"type": "ephemeral"},
                        },
                    ],
                    tools=tools,
                    tool_choice={"type": "tool", "name": tool_name},
                    messages=[{"role": "user", "content": user}],
                    betas=["prompt-caching-2024-07-31"],
                )
                for block in response.content:
                    if block.type == "tool_use":
                        usage = response.usage
                        cache_read = getattr(usage, "cache_read_input_tokens", 0)
                        cache_created = getattr(usage, "cache_creation_input_tokens", 0)
                        print(
                            f"[{log_prefix}] Tokens — in: {usage.input_tokens}, out: {usage.output_tokens}"
                            + (f", cache_read: {cache_read}" if cache_read else "")
                            + (f", cache_created: {cache_created}" if cache_created else "")
                        )
                        return block.input
                print(f"[{log_prefix}] No tool_use block in response.")
                return None

            except (anthropic.RateLimitError, anthropic.APITimeoutError) as e:
                label = "Rate limit" if isinstance(e, anthropic.RateLimitError) else "Timeout"
                wait = 60 * (attempt + 1)
                print(f"[{log_prefix}] {label}. Waiting {wait}s (attempt {attempt+1}/{max_retries})...")
                time.sleep(wait)
            except anthropic.APIStatusError as e:
                if e.status_code >= 500:
                    wait = 10 * (attempt + 1)
                    print(f"[{log_prefix}] Server error {e.status_code}. Waiting {wait}s...")
                    time.sleep(wait)
                else:
                    print(f"[{log_prefix}] API error {e.status_code}: {e.message}")
                    return None
            except Exception as e:
                print(f"[{log_prefix}] Unexpected error: {e}")
                return None
        print(f"[{log_prefix}] Max retries exhausted.")
        return None
