"""
Gemini-powered agent for:
 1. Role expansion — generate related job titles from user input
 2. Scoring resume vs job (parallel — up to 5 concurrent Gemini calls)
 3. Tailoring resume per job (ATS-optimized, structured sections)
 4. Generating a compelling cover letter per job
"""

import os
import re
import sys
import json
from typing import List
from concurrent.futures import ThreadPoolExecutor, as_completed
from google import genai
from job_scraper import Job

# Safe console print — strips non-ASCII chars on Windows cp1252 terminals
def _p(msg: str) -> None:
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode())


# ---------------------------------------------------------------------------
# Model setup — singleton client, auto-detect best available model
# ---------------------------------------------------------------------------

_CANDIDATE_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-2.0-flash-001",
]

_active_model: str = ""
_client = None


def init_gemini():
    global _client
    if _client:
        return _client
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not set. Add it to your .env file.")
    _client = genai.Client(api_key=api_key)
    _detect_model(_client)
    return _client


def _detect_model(client) -> None:
    global _active_model
    if _active_model:
        return
    _p("[Gemini] Detecting best available model...")
    for name in _CANDIDATE_MODELS:
        try:
            client.models.generate_content(model=name, contents="hi")
            _active_model = name
            _p(f"[Gemini] Using: {name}")
            return
        except Exception:
            continue
    raise RuntimeError(
        "No Gemini model available. Check your API key at https://aistudio.google.com/apikey"
    )


def _call(prompt: str) -> str:
    """Single Gemini call. Thread-safe (each call creates no shared state)."""
    client = init_gemini()
    response = client.models.generate_content(model=_active_model, contents=prompt)
    return response.text.strip()


def _parse_json(raw: str) -> dict:
    """Strip markdown fences and parse JSON."""
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw.strip())


# ---------------------------------------------------------------------------
# Role expansion — "AP Accountant" → 8 related titles
# ---------------------------------------------------------------------------

_ROLE_EXPANSION_PROMPT = """\
You are a senior recruiter who knows how job titles vary across companies and countries.

Given this job role: "{role}"

Generate 7-9 related job titles that:
1. Cover junior → senior variants (Junior, Mid-level, Senior, Lead)
2. Include all common naming alternatives used in Czech Republic / EU job market
3. Include closely related roles the candidate would realistically qualify for
4. Are actually posted on job boards (no made-up titles)

Return ONLY a JSON array of strings. No explanation, no markdown.

Example for "Financial Analyst":
["Financial Analyst", "Junior Financial Analyst", "Senior Financial Analyst", "FP&A Analyst", "Finance Analyst", "Business Analyst", "Financial Planning Analyst", "Finance Specialist", "Budget Analyst"]"""


def generate_related_roles(role: str) -> List[str]:
    """Use Gemini to expand one role into 8 related job titles."""
    init_gemini()
    prompt = _ROLE_EXPANSION_PROMPT.format(role=role)
    try:
        raw = _call(prompt)
        titles = _parse_json(raw)
        if isinstance(titles, list):
            # Deduplicate, keep original role first
            seen = {role.lower()}
            result = [role]
            for t in titles:
                if isinstance(t, str) and t.lower() not in seen:
                    seen.add(t.lower())
                    result.append(t)
            return result[:9]
    except Exception as e:
        _p(f"[Gemini] Role expansion failed: {e}")
    return [role]


# ---------------------------------------------------------------------------
# Location extraction
# ---------------------------------------------------------------------------

def extract_candidate_location(resume_text: str) -> str:
    prompt = (
        "Extract the candidate's current city and country from this resume.\n"
        'Return ONLY JSON: {"city": "...", "country": "...", "full": "City, Country"}\n'
        'If not found, return {"city": "", "country": "", "full": ""}\n'
        "No markdown, no explanation.\n\n"
        f"RESUME (first 600 chars):\n{resume_text[:600]}"
    )
    try:
        data = _parse_json(_call(prompt))
        return data.get("full", "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Match scoring — domain-aware (penalises completely unrelated fields)
# ---------------------------------------------------------------------------

_SCORE_PROMPT = """\
You are a senior technical recruiter scoring how well a resume matches a job.

CANDIDATE LOCATION: {location}

RESUME:
{resume}

JOB TITLE: {title}
COMPANY: {company}
JOB LOCATION: {job_location}
JOB DESCRIPTION:
{description}

Score this resume against this SPECIFIC job. Be strict and honest.

Scoring rules:
- Base 0–100: skills match, experience depth, seniority alignment
- Job in candidate's city OR remote/worldwide → no location penalty
- Different continent required, no remote → -20 pts
- Candidate's domain is ENTIRELY different from job domain (e.g. finance person for UX design, accountant for software engineer) → score MAX 15
- Over/under-qualified by more than 2 seniority levels → -15 pts

IMPORTANT: If the candidate's core experience is irrelevant to this job domain, say so clearly in summary.

Return ONLY valid JSON:
{{
  "score": <integer 0-100>,
  "matched_skills": ["up to 8 specific skills/tools that actually appear in BOTH resume and job"],
  "missing_skills": ["up to 5 important skills the job requires that are absent from resume"],
  "summary": "<2 crisp sentences: domain fit verdict + most decisive factor>"
}}"""


def score_match(resume_text: str, job: Job, candidate_location: str = "") -> dict:
    prompt = _SCORE_PROMPT.format(
        location=candidate_location or "Unknown",
        resume=resume_text[:3000],
        title=job.title,
        company=job.company,
        job_location=job.location,
        description=job.description[:2000],
    )
    try:
        return _parse_json(_call(prompt))
    except Exception as e:
        _p(f"[Gemini] Score error '{job.title}': {e}")
        return {"score": 0, "matched_skills": [], "missing_skills": [], "summary": "Scoring error."}


# ---------------------------------------------------------------------------
# Step 1 of new algorithm: extract structured job requirements
# ---------------------------------------------------------------------------

_REQUIREMENTS_PROMPT = """\
Extract structured requirements from this job posting.

JOB TITLE: {title}
JOB DESCRIPTION:
{description}

Return ONLY valid JSON:
{{
  "must_have": ["3-6 non-negotiable requirements from the job"],
  "nice_to_have": ["2-4 preferred/bonus requirements"],
  "key_tools": ["specific tools, software, frameworks, languages mentioned"],
  "domain": "<one word: the job's industry/field, e.g. 'design', 'finance', 'engineering', 'marketing'>",
  "seniority": "<junior|mid|senior|lead|management>"
}}"""


def extract_job_requirements(job: Job) -> dict:
    prompt = _REQUIREMENTS_PROMPT.format(
        title=job.title,
        description=job.description[:2000],
    )
    try:
        return _parse_json(_call(prompt))
    except Exception:
        return {"must_have": [], "nice_to_have": [], "key_tools": [], "domain": "", "seniority": "mid"}


# ---------------------------------------------------------------------------
# Step 2: ATS-optimized resume tailored to extracted requirements
# ---------------------------------------------------------------------------

_TAILOR_PROMPT = """\
You are an expert ATS resume writer. Tailor this resume to get past ATS screening and impress the hiring manager.

ORIGINAL RESUME:
{resume}

TARGET JOB: {title} at {company}

EXTRACTED JOB REQUIREMENTS:
Must-have: {must_have}
Nice-to-have: {nice_to_have}
Key tools/skills: {key_tools}

JOB DESCRIPTION (full):
{description}

Rewrite the resume. Strict rules:
1. TRUTHFUL — rephrase and reframe only, never fabricate skills or experience
2. ADDRESS REQUIREMENTS — each must-have requirement should appear in experience bullets if candidate has relevant experience
3. KEYWORDS — inject exact key_tools phrases into skills section if candidate genuinely has them
4. ACTION VERBS — every bullet starts with strong past-tense verb (Designed, Built, Reduced, Led, Shipped)
5. QUANTIFY — preserve all numbers/percentages from original; add estimates where obvious
6. SUMMARY — 3-sentence Professional Summary: role target + top matching strength + value proposition
7. STRUCTURE — sections in this order: PROFESSIONAL SUMMARY | EXPERIENCE | SKILLS | EDUCATION | CERTIFICATIONS (if any)
8. HONESTY — if a must-have is genuinely absent, do not pretend it exists

Return ONLY the complete tailored resume as plain text."""


def tailor_resume(resume_text: str, job: Job, requirements: dict = None) -> str:
    reqs = requirements or {}
    prompt = _TAILOR_PROMPT.format(
        resume=resume_text[:3000],
        title=job.title,
        company=job.company,
        must_have=", ".join(reqs.get("must_have", [])) or "see job description",
        nice_to_have=", ".join(reqs.get("nice_to_have", [])) or "see job description",
        key_tools=", ".join(reqs.get("key_tools", [])) or "see job description",
        description=job.description[:1500],
    )
    try:
        return _call(prompt)
    except Exception as e:
        _p(f"[Gemini] Tailor error '{job.title}': {e}")
        return resume_text


# ---------------------------------------------------------------------------
# Step 3: Cover letter anchored to specific job requirements
# ---------------------------------------------------------------------------

_COVER_PROMPT = """\
You are a top career coach. Write a cover letter that gets an interview.

CANDIDATE RESUME:
{resume}

TARGET JOB: {title} at {company}

JOB REQUIREMENTS:
Must-have: {must_have}
Key tools: {key_tools}

JOB DESCRIPTION:
{description}

Rules:
- Max 3 paragraphs, max 280 words
- Para 1: Hook line (NOT "I am writing to apply") + your single strongest match to a must-have requirement
- Para 2: 2-3 achievements from the resume that DIRECTLY address the must-have requirements (use specific numbers)
- Para 3: 1 sentence on why this company specifically, then confident call to action
- Do NOT address "Dear Hiring Manager" — open straight with the hook
- Tone: confident, specific, no fluff

Return ONLY the cover letter text."""


def generate_cover_letter(resume_text: str, job: Job, requirements: dict = None) -> str:
    reqs = requirements or {}
    prompt = _COVER_PROMPT.format(
        resume=resume_text[:3000],
        title=job.title,
        company=job.company,
        must_have=", ".join(reqs.get("must_have", [])) or "see job description",
        key_tools=", ".join(reqs.get("key_tools", [])) or "see job description",
        description=job.description[:1500],
    )
    try:
        return _call(prompt)
    except Exception as e:
        _p(f"[Gemini] Cover letter error '{job.title}': {e}")
        return ""


# ---------------------------------------------------------------------------
# Batch processing — parallel scoring, sequential tailoring
# ---------------------------------------------------------------------------

def analyze_jobs(
    resume_text: str,
    jobs: list,
    top_n: int = 5,
    candidate_location: str = "",
) -> list:
    init_gemini()

    # Auto-detect location if not provided
    location = candidate_location
    if not location:
        _p("[Gemini] Detecting candidate location from resume...")
        location = extract_candidate_location(resume_text)
        if location:
            _p(f"[Gemini] Detected location: {location}")
        else:
            _p("[Gemini] Location not detected — scoring without location penalty")

    # Parallel scoring (5 threads — stays within Gemini free tier rate limits)
    _p(f"[Gemini] Scoring {len(jobs)} jobs in parallel...")
    results = []
    scored = 0

    def _score_one(job: Job) -> dict:
        match = score_match(resume_text, job, candidate_location=location)
        return {
            "job": job,
            "score": match.get("score", 0),
            "matched_skills": match.get("matched_skills", []),
            "missing_skills": match.get("missing_skills", []),
            "summary": match.get("summary", ""),
            "candidate_location": location,
        }

    with ThreadPoolExecutor(max_workers=5) as executor:
        future_map = {executor.submit(_score_one, job): job for job in jobs}
        for future in as_completed(future_map):
            job = future_map[future]
            scored += 1
            try:
                result = future.result()
                results.append(result)
                bar = scored * 20 // len(jobs) if jobs else 20
                _p(
                    f"  [{scored:>2}/{len(jobs)}] {result['score']:>3}/100 "
                    f"{'█' * bar}{'░' * (20-bar)} "
                    f"{job.title[:40]} @ {job.company[:20]}"
                )
            except Exception as e:
                _p(f"  [{scored}/{len(jobs)}] ERROR: {job.title}: {e}")

    results.sort(key=lambda x: x["score"], reverse=True)
    top = results[:top_n]

    # New algorithm: extract requirements → tailor to requirements → write cover letter
    _p(f"\n[Gemini] Extracting requirements + tailoring CVs for top {top_n}...")
    for i, item in enumerate(top, 1):
        job = item["job"]
        _p(f"  [{i}/{top_n}] Extracting requirements: {job.title[:40]}")
        reqs = extract_job_requirements(job)
        item["requirements"] = reqs
        _p(f"         Must-have: {reqs.get('must_have', [])[:3]}")
        _p(f"  [{i}/{top_n}] Tailoring CV...")
        item["tailored_resume"] = tailor_resume(resume_text, job, requirements=reqs)
        _p(f"  [{i}/{top_n}] Writing cover letter...")
        item["cover_letter"] = generate_cover_letter(resume_text, job, requirements=reqs)

    return top
