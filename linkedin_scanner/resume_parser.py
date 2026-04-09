from __future__ import annotations

import hashlib
import os

import anthropic
import PyPDF2


class ResumeParser:
    def __init__(self, pdf_path: str) -> None:
        self._pdf_path = pdf_path
        self._cached_text: str | None = None
        self._cached_summary: str | None = None
        # Cache file lives alongside the PDF
        self._summary_cache_path = os.path.join(
            os.path.dirname(pdf_path), ".resume_summary.txt"
        )

    def get_cached_text(self) -> str:
        if self._cached_text is None:
            self._cached_text = self._extract_text()
        return self._cached_text

    def get_summary(self, api_key: str, model: str) -> str:
        """Return a ~400-token structured resume summary, cached to disk by PDF hash."""
        if self._cached_summary is not None:
            return self._cached_summary

        pdf_hash = self._pdf_hash()

        # Try disk cache first
        if os.path.exists(self._summary_cache_path):
            with open(self._summary_cache_path) as f:
                content = f.read()
            stored_hash, _, summary = content.partition("|")
            if stored_hash == pdf_hash and summary:
                print("[resume] Loaded summary from cache.")
                self._cached_summary = summary
                return self._cached_summary

        # Generate summary via Claude
        print("[resume] Generating resume summary (one-time)...")
        raw_text = self.get_cached_text()
        client = anthropic.Anthropic(api_key=api_key)
        response = client.messages.create(
            model=model,
            max_tokens=600,
            temperature=0,
            system="You are a precise resume analyst. Extract only factual information from the resume provided.",
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Condense this resume into a structured profile under 400 tokens. Include:\n"
                        "- Name and current role/company\n"
                        "- Total years of engineering leadership experience\n"
                        "- Top 5 technical skills (comma-separated)\n"
                        "- Top 5 leadership achievements with metrics (bullet points)\n"
                        "- 3 domain specializations (e.g. fintech, payments, platform)\n\n"
                        "Be concise and factual. No filler sentences.\n\n"
                        f"RESUME:\n{raw_text}"
                    ),
                }
            ],
        )
        summary = response.content[0].text.strip()

        # Write to disk cache
        with open(self._summary_cache_path, "w") as f:
            f.write(f"{pdf_hash}|{summary}")

        print(f"[resume] Summary generated ({len(summary)} chars).")
        self._cached_summary = summary
        return self._cached_summary

    def _extract_text(self) -> str:
        pages: list[str] = []
        with open(self._pdf_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            for page in reader.pages:
                text = page.extract_text()
                if text:
                    pages.append(text)
        return "\n".join(pages)

    def _pdf_hash(self) -> str:
        with open(self._pdf_path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
