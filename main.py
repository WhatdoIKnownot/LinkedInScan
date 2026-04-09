#!/usr/bin/env python3
"""LinkedIn job scanning agent entry point.

Usage:
    uv run python main.py
    uv run python main.py --test   # scan only 10 jobs

First-time setup:
    1. cp config.yaml.example config.yaml
    2. Fill in your LinkedIn credentials and Anthropic API key in config.yaml
    3. uv add playwright chromadb anthropic pyyaml pypdf2 pydantic
    4. uv run playwright install chromium
    5. Set agent.headless: false in config.yaml for the first run (to handle 2FA/CAPTCHA)
    6. uv run python main.py
    7. After first successful login, set agent.headless: true for subsequent runs
"""

import argparse
import sys

from linkedin_scanner.agent import LinkedInScanAgent
from linkedin_scanner.config import load_config


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="Test mode: scan only 10 jobs")
    parser.add_argument("--job-id", help="Analyze a single LinkedIn job ID directly")
    args = parser.parse_args()

    config = load_config("./config.yaml")
    agent = LinkedInScanAgent(config)

    print("=" * 60)
    print("LinkedIn Job Scanner")
    print("=" * 60)

    if args.job_id:
        print(f"[single] Analyzing job ID: {args.job_id}")
        stats = agent.run_single(args.job_id)
    elif args.test:
        print("[test mode] Attempting first 10 jobs regardless of match.")
        stats = agent.run(max_attempts=10)
    else:
        stats = agent.run()

    print("\n" + "=" * 60)
    print("Run complete:")
    print(f"  Jobs discovered : {stats.jobs_found}")
    print(f"  Already seen    : {stats.jobs_skipped}")
    print(f"  Processed + saved: {stats.jobs_processed}")
    print(f"  Errors          : {stats.jobs_failed}")
    print("=" * 60)


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n[agent] Interrupted by user.")
        sys.exit(0)
