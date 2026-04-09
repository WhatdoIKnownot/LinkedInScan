from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from .models import OutputRecord, ResumeRecommendation


class OutputWriter:
    def __init__(self, target_dir: str) -> None:
        run_folder = "run" + datetime.now().strftime("%m%d%Y")
        self._target = Path(target_dir) / run_folder
        self._target.mkdir(parents=True, exist_ok=True)

    def write(self, record: OutputRecord, resume_text: Optional[str] = None) -> str:
        """Write OutputRecord to a job folder. Returns the folder name."""
        folder_name = self._make_folder_name(record)
        job_dir = self._target / folder_name
        job_dir.mkdir(parents=True, exist_ok=True)

        # analysis.json
        analysis_path = job_dir / "analysis.json"
        with open(analysis_path, "w", encoding="utf-8") as f:
            json.dump(record.model_dump(), f, indent=2, ensure_ascii=False)
        print(f"[output] Wrote {analysis_path}")

        # cover_letter.txt
        if record.cover_letter:
            cl_path = job_dir / "cover_letter.txt"
            with open(cl_path, "w", encoding="utf-8") as f:
                f.write(record.cover_letter)
            print(f"[output] Wrote {cl_path}")

        # resume_updated.pdf
        if resume_text:
            updated_text = _apply_recommendations(resume_text, record.resume_recommendations)
            resume_path = job_dir / "resume_updated.pdf"
            _write_resume_pdf(str(resume_path), updated_text, record)
            print(f"[output] Wrote {resume_path}")

        return folder_name

    @staticmethod
    def _score_label(score: int) -> str:
        if score >= 70:
            return "high"
        if score >= 45:
            return "medium"
        return "low"

    @staticmethod
    def _make_folder_name(record: OutputRecord) -> str:
        company = re.sub(r"[^a-z0-9]", "_", record.job.company.lower()).strip("_")
        company = re.sub(r"_+", "_", company)[:30]

        title = re.sub(r"[^a-z0-9]", "_", record.job.title.lower()).strip("_")
        title = re.sub(r"_+", "_", title)[:40]

        score = record.match_analysis.overall_score
        label = OutputWriter._score_label(score)
        return f"{label}_{score}_{company}_{title}_{record.job.job_id}"


def _apply_recommendations(resume_text: str, recommendations: List[ResumeRecommendation]) -> str:
    """Apply resume recommendations to the raw resume text.

    - If current_text is present and found: replace it inline.
    - Otherwise: find the target section header and insert suggested_text after it.
    - Last resort: append at the end.
    """
    lines = resume_text.splitlines()

    for rec in recommendations:
        # Inline replacement
        if rec.current_text and rec.current_text.strip() in "\n".join(lines):
            full = "\n".join(lines)
            full = full.replace(rec.current_text.strip(), rec.suggested_text.strip(), 1)
            lines = full.splitlines()
            continue

        # Find the target section. If rec.section has a "—" (e.g. "Experience — Stripe"),
        # prefer the specific part (after "—") so we land under the right role, not the header.
        parts = [p.strip().lower() for p in rec.section.split("—")]
        specific_key = parts[-1] if len(parts) > 1 else None
        broad_key = parts[0]

        insert_at = None
        # Try specific key first (e.g. "stripe"), then fall back to broad (e.g. "experience")
        for key in filter(None, [specific_key, broad_key]):
            for i, line in enumerate(lines):
                if key in line.lower():
                    insert_at = i + 1
                    break
            if insert_at is not None:
                break

        if insert_at is not None:
            lines.insert(insert_at, rec.suggested_text.strip())
        else:
            lines.append(rec.suggested_text.strip())

    return "\n".join(lines)


def _write_resume_pdf(path: str, resume_text: str, record: OutputRecord) -> None:
    """Render the updated resume text to a clean PDF."""
    doc = SimpleDocTemplate(
        path,
        pagesize=LETTER,
        leftMargin=0.85 * inch,
        rightMargin=0.85 * inch,
        topMargin=0.85 * inch,
        bottomMargin=0.85 * inch,
    )

    styles = getSampleStyleSheet()
    normal = ParagraphStyle(
        "ResumeNormal",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        alignment=TA_LEFT,
    )
    section_header = ParagraphStyle(
        "SectionHeader",
        parent=styles["Normal"],
        fontSize=11,
        leading=15,
        spaceBefore=10,
        spaceAfter=2,
        fontName="Helvetica-Bold",
    )

    story = []

    for line in resume_text.splitlines():
        stripped = line.strip()

        if not stripped:
            story.append(Spacer(1, 0.05 * inch))
            continue

        # Detect all-caps section headers (e.g. EXPERIENCE, EDUCATION)
        if stripped.isupper() and len(stripped) > 2:
            story.append(Paragraph(stripped, section_header))
        else:
            # Escape HTML special chars for ReportLab
            safe = stripped.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            story.append(Paragraph(safe, normal))

    doc.build(story)
