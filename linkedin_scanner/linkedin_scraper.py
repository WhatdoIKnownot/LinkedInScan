from __future__ import annotations

import hashlib
import pickle
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, List, Optional
from urllib.parse import quote_plus

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from .config import Config, SearchConfig
from .models import JobPosting

# ---------------------------------------------------------------------------
# Selectors — update here when LinkedIn changes their DOM
# ---------------------------------------------------------------------------
SELECTORS = {
    "login_email": "input[name='session_key'], input[autocomplete='username'], #username",
    "login_password": "input[name='session_password'], input[type='password'], #password",
    "login_button": "button[type='submit']",
    "nav_me": "div.global-nav__me",                            # presence = logged in
    "feed_identity": "div.feed-identity-module",               # alternate logged-in signal
    "captcha_frame": "iframe[title*='challenge'], iframe[title*='security']",
    "verification_input": "input[name='pin']",
    "job_list_items": "li.scaffold-layout__list-item",
    "job_card_link": "a.job-card-container__link",
    "job_card_id_attr": "data-job-id",
    "job_title_detail": "h1",
    "job_company_detail": ".job-details-jobs-unified-top-card__company-name a, .job-details-jobs-unified-top-card__company-name span, a[data-tracking-control-name='public_jobs_topcard-org-name']",
    "job_location_detail": ".job-details-jobs-unified-top-card__primary-description-without-tagline, .job-details-jobs-unified-top-card__primary-description-container",
    "job_description_detail": ".jobs-description__content, .jobs-description-content__text, #job-details, div[class*='jobs-description']",
    "job_date_posted": ".job-details-jobs-unified-top-card__primary-description-without-tagline span, .tvm__text",
    "job_employment_type": ".job-details-jobs-unified-top-card__job-insight span, .job-details-jobs-unified-top-card__workplace-type",
    "limited_banner": "div.artdeco-empty-state__message",
    "connections": [
        ".jobs-premium-applicant-insights a.artdeco-entity-lockup__title",
        ".jobs-premium-applicant-insights__social-connections a",
        ".hirer-social-proof-shared-connections a",
        "[class*='social-proof'] a[href*='/in/']",
        ".job-details-connections-section a",
    ],
}

# LinkedIn URL date filter codes
DATE_FILTER = {
    "past_week": "r604800",
    "past_month": "r2592000",
}


class LinkedInScraper:
    def __init__(self, config: Config) -> None:
        self._config = config
        self._search: SearchConfig = config.search
        self._cookie_path = Path(config.linkedin.session_cookie_path)
        self._playwright = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=self._config.agent.headless,
            slow_mo=0,
            args=["--disable-blink-features=AutomationControlled"],
        )
        self._context = self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self._page = self._context.new_page()
        self._authenticate()

    def stop(self) -> None:
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def _authenticate(self) -> None:
        page = self._page
        assert page is not None

        # Try loading saved session first
        if self._cookie_path.exists():
            age_seconds = time.time() - self._cookie_path.stat().st_mtime
            if age_seconds < 43200:  # 12 hours
                with open(self._cookie_path, "rb") as f:
                    cookies = pickle.load(f)
                self._context.add_cookies(cookies)
                page.goto("https://www.linkedin.com/feed/", timeout=30000)
                page.wait_for_timeout(2000)
                if self._is_logged_in():
                    print("[auth] Reused saved session.")
                    return

        # Fresh login
        print("[auth] Logging in to LinkedIn...")
        page.goto("https://www.linkedin.com/login", timeout=30000, wait_until="domcontentloaded")
        page.wait_for_timeout(2000)
        page.wait_for_selector(SELECTORS["login_email"], timeout=30000)

        page.type(SELECTORS["login_email"], self._config.linkedin.email, delay=60)
        page.type(SELECTORS["login_password"], self._config.linkedin.password, delay=55)
        page.click(SELECTORS["login_button"])

        # Wait for navigation
        page.wait_for_timeout(3000)

        # Handle CAPTCHA / 2FA / verification
        if page.url.startswith("https://www.linkedin.com/checkpoint"):
            print(
                "\n[auth] LinkedIn is asking for verification (2FA/CAPTCHA).\n"
                "       Complete it in the browser window, then press ENTER here to continue..."
            )
            input()
            page.goto("https://www.linkedin.com/feed/", timeout=30000)

        page.wait_for_timeout(3000)
        if not self._is_logged_in():
            raise RuntimeError(
                "Login failed. Check your credentials in config.yaml. "
                "If LinkedIn is showing a CAPTCHA, set agent.headless: false and try again."
            )

        # Persist session cookies
        cookies = self._context.cookies()
        with open(self._cookie_path, "wb") as f:
            pickle.dump(cookies, f)
        print("[auth] Login successful. Session saved.")

    def _is_logged_in(self) -> bool:
        page = self._page
        assert page is not None
        url = page.url
        # URL-based check: logged in if we're on feed/jobs/mynetwork, not on login/checkpoint
        if any(p in url for p in ["/feed", "/jobs", "/mynetwork", "/messaging"]):
            return True
        if any(p in url for p in ["login", "checkpoint", "authwall"]):
            return False
        # Fall back to DOM selector check
        try:
            page.wait_for_selector(
                f"{SELECTORS['nav_me']}, {SELECTORS['feed_identity']}",
                timeout=5000,
            )
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Job Search
    # ------------------------------------------------------------------

    def iter_jobs(self, max_attempts: Optional[int] = None) -> Generator[JobPosting, None, None]:
        """Yield JobPosting objects for all search combinations (keyword × location).

        max_attempts: if set, stop after this many job IDs attempted (regardless of success).
        Otherwise uses max_jobs_per_run from config (counts only successfully yielded jobs).
        """
        jobs_attempted = 0
        jobs_collected = 0

        for keyword in self._search.keywords:
            for location in self._search.locations:
                is_remote_pass = (
                    self._search.include_remote and location == "United States"
                )
                print(
                    f"\n[search] keyword='{keyword}' location='{location}'"
                    f"{'  [REMOTE]' if is_remote_pass else ''}"
                )

                for job, attempted in self._search_jobs(keyword, location, is_remote_pass):
                    jobs_attempted += attempted
                    if job is not None:
                        yield job
                        jobs_collected += 1

                    if max_attempts is not None and jobs_attempted >= max_attempts:
                        print(f"[search] Test mode: reached {max_attempts} attempts. Stopping.")
                        return
                    if max_attempts is None and jobs_collected >= self._search.max_jobs_per_run:
                        print(f"[search] Reached max_jobs_per_run={self._search.max_jobs_per_run}. Stopping.")
                        return

    def _search_jobs(
        self, keyword: str, location: str, remote: bool
    ) -> Generator[tuple, None, None]:
        """Yields (JobPosting | None, 1) — one tuple per job ID attempted."""
        page = self._page
        assert page is not None

        date_code = DATE_FILTER.get(self._search.date_posted, "r2592000")
        start = 0

        while True:
            url = self._build_search_url(keyword, location, date_code, remote, start)
            print(f"[search] Fetching page start={start}: {url}")

            try:
                page.goto(url, timeout=30000)
                page.wait_for_timeout(3000)
            except Exception as e:
                print(f"[search] Navigation error: {e}")
                break

            # Check for rate-limit / limited banner
            if self._is_rate_limited():
                print("[search] Rate limit detected. Waiting 60s...")
                time.sleep(60)
                page.goto(url, timeout=30000)
                page.wait_for_timeout(3000)

            # Collect job IDs from cards before any navigation
            cards = page.query_selector_all(SELECTORS["job_list_items"])
            if not cards:
                print("[search] No more job cards found.")
                break

            job_ids = []
            for card in cards:
                try:
                    link_el = card.query_selector(SELECTORS["job_card_link"])
                    href = link_el.get_attribute("href") if link_el else ""
                    job_id = self._extract_job_id(card, href or "")
                    if job_id:
                        job_ids.append(job_id)
                except Exception as e:
                    print(f"[search] Error reading card: {e}")

            jobs_attempted_on_page = 0
            for job_id in job_ids:
                job = self._fetch_job_by_id(job_id)
                jobs_attempted_on_page += 1
                yield job, 1
                time.sleep(self._search.delay_between_jobs_seconds)

            if jobs_attempted_on_page == 0:
                break

            start += 25
            time.sleep(self._search.delay_between_pages_seconds)

    def _build_search_url(
        self, keyword: str, location: str, date_code: str, remote: bool, start: int
    ) -> str:
        params = [
            f"keywords={quote_plus(keyword)}",
            f"location={quote_plus(location)}",
            f"f_TPR={date_code}",
            "f_JT=F",       # Full-time
            "f_E=5%2C6",    # Seniority: Director(5), Executive(6) — VP roles are tagged as one of these, not 4 (Mid-Senior)
            "sortBy=DD",    # Most recent first
        ]
        if remote:
            params.append("f_WT=2")  # Remote work type
        params.append(f"start={start}")
        return "https://www.linkedin.com/jobs/search/?" + "&".join(params)

    def _fetch_job_by_id(self, job_id: str) -> Optional[JobPosting]:
        page = self._page
        assert page is not None

        job_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
        try:
            page.goto(job_url, timeout=30000, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)

            # Try CSS selectors first, fall back to body text parsing
            title = self._get_text(page, SELECTORS["job_title_detail"])
            company = self._get_text(page, SELECTORS["job_company_detail"])
            location = self._get_text(page, SELECTORS["job_location_detail"])
            description = self._get_text(page, SELECTORS["job_description_detail"])
            date_posted = self._get_text(page, SELECTORS["job_date_posted"])
            employment_type = self._get_text(page, SELECTORS["job_employment_type"])

            if not title or not description:
                parsed = self._parse_job_from_body(page)
                title = title or parsed.get("title")
                company = company or parsed.get("company")
                location = location or parsed.get("location")
                description = description or parsed.get("description")
                date_posted = date_posted or parsed.get("date_posted")

            if not title or not description:
                print(f"[scrape] Skipping job {job_id} — missing title or description")
                return None

            connections = self._scrape_connections(page)
            if connections:
                print(f"[scrape] Connections at {company}: {', '.join(connections)}")

            return JobPosting(
                job_id=job_id,
                title=title.strip(),
                company=company.strip() if company else "Unknown",
                location=location.strip() if location else "",
                url=job_url,
                date_posted=date_posted.strip() if date_posted else None,
                employment_type=employment_type.strip() if employment_type else None,
                seniority_level=self._infer_seniority(title),
                description=description.strip(),
                scraped_at=datetime.now(timezone.utc).isoformat(),
                connections=connections,
            )

        except Exception as e:
            print(f"[scrape] Error extracting job {job_id}: {e}")
            return None

    def _parse_job_from_body(self, page: Page) -> dict:
        """Parse job fields from body text when CSS selectors fail."""
        try:
            body = page.inner_text("body")
        except Exception:
            return {}

        # Strip nav header (everything up to and including "Learning\n\n")
        nav_end = body.find("Learning\n\n")
        if nav_end != -1:
            body = body[nav_end + len("Learning\n\n"):]

        # Body now starts with: Company\n\nTitle\n\nLocation · Date...\n\n...About the job\n\nDescription
        parts = body.split("\n\n")
        result: dict = {}

        if len(parts) >= 1:
            result["company"] = parts[0].strip()
        if len(parts) >= 2:
            result["title"] = parts[1].strip()
        if len(parts) >= 3:
            loc_line = parts[2].strip()
            # "San Francisco, CA · Reposted 2 days ago · ..." — split on " · "
            loc_parts = loc_line.split(" · ")
            result["location"] = loc_parts[0].strip()
            if len(loc_parts) > 1:
                result["date_posted"] = loc_parts[1].strip()

        # Description follows "About the job"
        about_marker = "About the job\n\n"
        idx = body.find(about_marker)
        if idx != -1:
            result["description"] = body[idx + len(about_marker):].strip()

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _scrape_connections(self, page: Page) -> List[str]:
        """Extract 2nd/3rd-degree connection names shown on the job detail page."""
        for selector in SELECTORS["connections"]:
            try:
                els = page.query_selector_all(selector)
                names = [el.inner_text().strip() for el in els]
                names = [n for n in names if n]
                if names:
                    return names
            except Exception:
                continue
        return []

    def _extract_job_id(self, card, href: str) -> Optional[str]:
        # Try data-job-id attribute on card or its children
        job_id = card.get_attribute(SELECTORS["job_card_id_attr"])
        if job_id:
            return job_id

        # Try parsing from href
        match = re.search(r"/jobs/view/(\d+)", href)
        if match:
            return match.group(1)

        # Fallback: content hash (unstable but better than nothing)
        text = card.inner_text()
        if text:
            return "hash_" + hashlib.md5(text.encode()).hexdigest()[:12]

        return None

    def _get_text(self, page: Page, selector: str) -> Optional[str]:
        try:
            el = page.query_selector(selector)
            return el.inner_text() if el else None
        except Exception:
            return None

    def _is_rate_limited(self) -> bool:
        page = self._page
        assert page is not None
        try:
            el = page.query_selector(SELECTORS["limited_banner"])
            if el:
                text = el.inner_text().lower()
                return "limit" in text or "restricted" in text
        except Exception:
            pass
        return False

    @staticmethod
    def _infer_seniority(title: str) -> str:
        t = title.lower()
        if "vp" in t or "vice president" in t:
            return "VP"
        if "director" in t:
            return "Director"
        return "Unknown"
