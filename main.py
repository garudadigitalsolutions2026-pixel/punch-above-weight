"""
Resume/Job Matching Agent — CLI Orchestrator

Usage:
  py main.py --resume my_resume.pdf --role "AP Accountant" --location "Prague"
  py main.py --resume my_resume.pdf --role "financial analyst" --top 5

For web UI:
  streamlit run app.py
"""

import argparse
import os
import re
from pathlib import Path
from dotenv import load_dotenv

from resume_parser import parse_resume, extract_contact_info, extract_location_from_text
from job_scraper import fetch_all_jobs
from gemini_agent import analyze_jobs, generate_related_roles

load_dotenv()


def save_results(results: list, output_dir: str = "output") -> str:
    Path(output_dir).mkdir(exist_ok=True)
    summary_lines = ["# Job Match Report\n"]

    for i, item in enumerate(results, 1):
        job = item["job"]
        score = item["score"]
        raw_slug = f"{i:02d}_{job.company}_{job.title}"
        slug = re.sub(r"[^\w\-]", "_", raw_slug)[:60]

        summary_lines.append(
            f"## {i}. {job.title} @ {job.company} — Score: {score}/100\n"
            f"- **Source**: {job.source}\n"
            f"- **URL**: {job.url}\n"
            f"- **Location**: {job.location}\n"
            f"- **Assessment**: {item['summary']}\n"
            f"- **Matched Skills**: {', '.join(item['matched_skills'][:8]) or 'N/A'}\n"
            f"- **Missing Skills**: {', '.join(item['missing_skills'][:5]) or 'None'}\n"
        )

        (Path(output_dir) / f"{slug}_resume.txt").write_text(
            item["tailored_resume"], encoding="utf-8"
        )
        (Path(output_dir) / f"{slug}_cover_letter.txt").write_text(
            item["cover_letter"], encoding="utf-8"
        )

    report_path = Path(output_dir) / "report.md"
    report_path.write_text("\n".join(summary_lines), encoding="utf-8")
    return str(report_path)


def main():
    parser = argparse.ArgumentParser(description="Resume/Job Matching Agent")
    parser.add_argument("--resume", required=True)
    parser.add_argument("--role", required=True, help="e.g. 'AP Accountant'")
    parser.add_argument("--location", default="", help="e.g. 'Prague' (auto-detected from resume if omitted)")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--jobs-per-source", type=int, default=20)
    parser.add_argument("--no-expand", action="store_true", help="Skip role expansion")
    args = parser.parse_args()

    print("=" * 60)
    print("  JOB HUNT AGENT")
    print("=" * 60)

    # Step 1: Parse resume
    print(f"\n[1/4] Parsing resume: {args.resume}")
    resume_text = parse_resume(args.resume)
    contacts = extract_contact_info(resume_text)
    print(f"      Parsed ({len(resume_text):,} chars)")
    if contacts["email"]:
        print(f"      Email: {contacts['email']}")

    location = args.location or extract_location_from_text(resume_text)
    if location:
        print(f"      Location: {location}")

    # Step 2: Expand role with Gemini
    if args.no_expand:
        related_roles = [args.role]
    else:
        print(f"\n[2/4] Expanding role variants for: '{args.role}'")
        related_roles = generate_related_roles(args.role)
        print(f"      Searching for: {related_roles}")

    # Step 3: Fetch jobs
    loc_display = f" in {location}" if location else " (worldwide)"
    print(f"\n[3/4] Fetching jobs{loc_display}...")
    jobs = fetch_all_jobs(
        args.role,
        related_roles=related_roles,
        location=location,
        limit_per_source=args.jobs_per_source,
    )
    if not jobs:
        print("No jobs found. Try a broader role or remove location filter.")
        return

    # Step 4: Analyze with Gemini
    print(f"\n[4/4] Analyzing {len(jobs)} jobs with Gemini AI (top {args.top})...")
    top_matches = analyze_jobs(
        resume_text, jobs, top_n=args.top, candidate_location=location
    )

    report_path = save_results(top_matches, output_dir="output")

    # Console summary
    print("\n" + "=" * 60)
    print("  TOP MATCHES")
    print("=" * 60)
    cand_loc = (top_matches[0].get("candidate_location") or location) if top_matches else location
    if cand_loc:
        print(f"\n  Candidate: {cand_loc}")

    for i, item in enumerate(top_matches, 1):
        job = item["job"]
        loc = job.location.lower()
        cand_city = (cand_loc or "").lower().split(",")[0].strip()
        if cand_city and cand_city in loc:
            flag = "[LOCAL]"
        elif any(w in loc for w in ["remote", "worldwide", "anywhere", "global"]):
            flag = "[REMOTE]"
        else:
            flag = "[RELOCATE]"

        print(f"\n{i}. [{item['score']:>3}/100] {job.title} @ {job.company}  {flag}")
        print(f"   Location : {job.location}")
        print(f"   Source   : {job.source}")
        print(f"   URL      : {job.url}")
        print(f"   Match    : {item['summary']}")
        print(f"   Strengths: {', '.join(item['matched_skills'][:5]) or 'N/A'}")
        print(f"   Gaps     : {', '.join(item['missing_skills'][:3]) or 'None'}")

    print(f"\n✓ Saved to output/  |  Report: {report_path}")
    print("  Tip: Run 'streamlit run app.py' for the web UI")


if __name__ == "__main__":
    main()
