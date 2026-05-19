# LinkedIn Job Scanner

An AI-powered agent that scrapes LinkedIn for job postings, scores each one against your resume, and generates tailored resume edits and cover letters using Claude.

## How it works

1. Searches LinkedIn for jobs matching your configured keywords and locations
2. Runs a fast Haiku triage score to skip poor matches cheaply
3. Runs a full Sonnet analysis on promising jobs: match score, resume recommendations, cover letter
4. Writes results to `./target/run<date>/<score-label>_<score>_<company>_<title>_<job-id>/`
   - `analysis.json` — full structured analysis
   - `cover_letter.txt` — cover letter (only if score ≥ threshold)
   - `resume_updated.md` — resume with recommendations applied

Uses ChromaDB for semantic deduplication so repeat runs skip jobs already analyzed.

## Prerequisites

- Python 3.10+
- [uv](https://docs.astral.sh/uv/getting-started/installation/) for package management
- An [Anthropic API key](https://console.anthropic.com/)
- A LinkedIn account

## Setup

**1. Clone and install dependencies**

```bash
uv sync
uv run playwright install chromium
```

**2. Configure**

```bash
cp config.yaml.example config.yaml
```

Edit `config.yaml`:

| Field | Description |
|---|---|
| `linkedin.email` / `linkedin.password` | Your LinkedIn credentials |
| `anthropic.api_key` | Your Anthropic API key (`sk-ant-...`) |
| `search.keywords` | Job titles to search for |
| `search.locations` | LinkedIn location strings |
| `paths.resume_pdf` | Path to your resume PDF |
| `agent.headless` | Set `false` for the first run to handle 2FA/CAPTCHA manually |

**3. Add your resume**

Place your resume PDF at the path specified in `paths.resume_pdf` (default: `./resume/ViPrabhakar.pdf`).

## Running

**First run** — set `agent.headless: false` in `config.yaml` so you can complete LinkedIn's 2FA or CAPTCHA in the browser window. After a successful login, the session is saved to `linkedin_session.pkl` and you can switch back to `headless: true`.

```bash
uv run python main.py
```

**Test mode** — processes only the first 10 jobs regardless of match score, useful for verifying your setup:

```bash
uv run python main.py --test
```

**Single job** — analyze one job by its LinkedIn job ID, bypassing all filters:

```bash
uv run python main.py --job-id 1234567890
```

## Output

Results are written to `./target/run<MMDDYYYY>/`. Each job gets its own folder named:

```
<high|medium|low>_<score>_<company>_<title>_<job-id>/
```

- **high** = score ≥ 70, **medium** = 45–69, **low** = < 45
- `analysis.json` contains the full match breakdown including strong matches, gaps, and keyword analysis
- `resume_updated.md` can be uploaded to Google Drive and opened with Google Docs

## Configuration reference

```yaml
search:
  keywords:         # LinkedIn search terms
  locations:        # LinkedIn location strings
  include_remote:   # adds remote filter to "United States" searches
  date_posted:      # past_week | past_month
  max_jobs_per_run: # circuit breaker across all location passes
  delay_between_jobs_seconds:   # politeness delay
  delay_between_pages_seconds:  # politeness delay

anthropic:
  model:                  # main analysis model (default: claude-sonnet-4-6)
  triage_model:           # cheap pre-score model (default: claude-haiku-*)
  enable_triage:          # set false to skip triage and always run full analysis
  triage_score_threshold: # jobs below this triage score are skipped

agent:
  headless:               # run browser headlessly (false on first run)
  min_cover_letter_score: # only write cover letters for jobs above this score
  semantic_dedup_threshold: # cosine similarity threshold for dedup (0–1)
```
