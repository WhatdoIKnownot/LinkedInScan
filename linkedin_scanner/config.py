from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

import yaml


@dataclass
class LinkedInConfig:
    email: str
    password: str
    session_cookie_path: str = "./linkedin_session.pkl"


@dataclass
class AnthropicConfig:
    api_key: str
    model: str = "claude-sonnet-4-6"
    triage_model: str = "claude-haiku-4-5-20251001"
    triage_score_threshold: int = 45
    enable_triage: bool = True


@dataclass
class SearchConfig:
    keywords: List[str]
    locations: List[str]
    include_remote: bool = True
    date_posted: str = "past_month"
    max_jobs_per_run: int = 100
    delay_between_jobs_seconds: float = 3.0
    delay_between_pages_seconds: float = 5.0


@dataclass
class PathsConfig:
    resume_pdf: str = "./resume/ViPrabhakar.pdf"
    target_dir: str = "./target"
    chroma_db_dir: str = "./chroma_db"


@dataclass
class AgentConfig:
    headless: bool = False
    max_retries: int = 3
    retry_delay_seconds: float = 10.0
    min_cover_letter_score: int = 70
    semantic_dedup_threshold: float = 0.12


@dataclass
class Config:
    linkedin: LinkedInConfig
    anthropic: AnthropicConfig
    search: SearchConfig
    paths: PathsConfig
    agent: AgentConfig


def load_config(path: str = "./config.yaml") -> Config:
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"Config file not found at '{path}'. "
            "Copy config.yaml.example to config.yaml and fill in your credentials."
        )

    with open(path) as f:
        raw = yaml.safe_load(f)

    li = raw["linkedin"]
    ant = raw["anthropic"]
    search = raw["search"]
    paths = raw.get("paths", {})
    agent = raw.get("agent", {})

    return Config(
        linkedin=LinkedInConfig(
            email=li["email"],
            password=li["password"],
            session_cookie_path=li.get("session_cookie_path", "./linkedin_session.pkl"),
        ),
        anthropic=AnthropicConfig(
            api_key=ant["api_key"],
            model=ant.get("model", "claude-sonnet-4-6"),
            triage_model=ant.get("triage_model", "claude-haiku-4-5-20251001"),
            triage_score_threshold=ant.get("triage_score_threshold", 45),
            enable_triage=ant.get("enable_triage", True),
        ),
        search=SearchConfig(
            keywords=search["keywords"],
            locations=search.get("locations", ["San Francisco Bay Area", "United States"]),
            include_remote=search.get("include_remote", True),
            date_posted=search.get("date_posted", "past_month"),
            max_jobs_per_run=search.get("max_jobs_per_run", 100),
            delay_between_jobs_seconds=search.get("delay_between_jobs_seconds", 3.0),
            delay_between_pages_seconds=search.get("delay_between_pages_seconds", 5.0),
        ),
        paths=PathsConfig(
            resume_pdf=paths.get("resume_pdf", "./resume/ViPrabhakar.pdf"),
            target_dir=paths.get("target_dir", "./target"),
            chroma_db_dir=paths.get("chroma_db_dir", "./chroma_db"),
        ),
        agent=AgentConfig(
            headless=agent.get("headless", False),
            max_retries=agent.get("max_retries", 3),
            retry_delay_seconds=agent.get("retry_delay_seconds", 10.0),
            min_cover_letter_score=agent.get("min_cover_letter_score", 70),
            semantic_dedup_threshold=agent.get("semantic_dedup_threshold", 0.12),
        ),
    )
