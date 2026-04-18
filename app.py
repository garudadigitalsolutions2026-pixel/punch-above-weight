"""
Punch Above Weight — Job Hunt Agent
Built by Dattaeswar Tangeti
"""

import os
import re
import json
import hashlib
import tempfile
from datetime import datetime
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from resume_parser import parse_resume, extract_contact_info
from job_scraper import fetch_all_jobs, EU_CAPITALS, is_city_match, resolve_apply_urls_parallel
from gemini_agent import analyze_jobs, generate_related_roles, init_gemini


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

MAX_USES = 3
USAGE_FILE = Path("usage_data.json")
CONTACT_EMAIL = "dattaeswar.tangeti@gmail.com"
CONTACT_LINKEDIN = "https://www.linkedin.com/in/dattaeswar-tangeti"

# API key — .env wins for local dev; st.secrets wins on Streamlit Cloud
_API_KEY = os.getenv("GEMINI_API_KEY", "")
if not _API_KEY:
    try:
        _API_KEY = st.secrets.get("GEMINI_API_KEY", "")
    except Exception:
        pass

if _API_KEY:
    os.environ["GEMINI_API_KEY"] = _API_KEY


# ---------------------------------------------------------------------------
# Rate limiting — 3 runs per IP, persisted to JSON
# ---------------------------------------------------------------------------

def _get_client_id() -> str:
    try:
        ip = str(st.context.ip_address or "unknown")
    except Exception:
        ip = "unknown"
    return hashlib.sha256(ip.encode()).hexdigest()[:20]


def _load_usage() -> dict:
    if USAGE_FILE.exists():
        try:
            return json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_usage(data: dict) -> None:
    try:
        USAGE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_use_count(client_id: str) -> int:
    return _load_usage().get(client_id, {}).get("count", 0)


def _increment_use(client_id: str) -> int:
    data = _load_usage()
    entry = data.get(client_id, {"count": 0, "first_used": datetime.utcnow().isoformat()})
    entry["count"] = entry.get("count", 0) + 1
    entry["last_used"] = datetime.utcnow().isoformat()
    data[client_id] = entry
    _save_usage(data)
    return entry["count"]


# ---------------------------------------------------------------------------
# Popular roles catalogue
# ---------------------------------------------------------------------------

POPULAR_ROLES = {
    "💻 Technology": [
        "Software Engineer",
        "Data Analyst",
        "Data Scientist",
        "DevOps / Cloud Engineer",
        "Product Manager",
        "UI/UX Designer",
        "Cybersecurity Analyst",
        "Machine Learning Engineer",
        "Full Stack Developer",
        "QA / Test Engineer",
    ],
    "💰 Finance & Accounting": [
        "Financial Analyst",
        "AP Accountant (Accounts Payable)",
        "AR Accountant (Accounts Receivable)",
        "General Ledger Accountant",
        "FP&A Analyst",
        "Controller",
        "Tax Specialist",
        "Audit Manager",
        "Treasury Analyst",
        "Payroll Specialist",
    ],
    "📊 Business & Operations": [
        "Business Analyst",
        "Project Manager",
        "Operations Manager",
        "Supply Chain Analyst",
        "Procurement Specialist",
        "Strategy Consultant",
        "Account Executive / Sales",
        "Customer Success Manager",
        "Business Development Manager",
        "Logistics Coordinator",
    ],
    "🎨 Marketing & Creative": [
        "Digital Marketing Manager",
        "Content Writer / Copywriter",
        "SEO Specialist",
        "Social Media Manager",
        "Graphic Designer",
        "Brand Manager",
        "Performance Marketing Analyst",
        "Art Director",
        "Video Editor / Motion Designer",
        "Email Marketing Specialist",
    ],
    "👥 Human Resources": [
        "HR Manager",
        "Recruiter / Talent Acquisition",
        "HR Business Partner",
        "Compensation & Benefits Specialist",
        "Learning & Development Manager",
        "People Operations Manager",
        "HR Analyst",
        "Employer Branding Specialist",
        "Payroll & HR Coordinator",
        "HRIS Specialist",
    ],
    "🔧 Engineering": [
        "Mechanical Engineer",
        "Electrical Engineer",
        "Civil / Structural Engineer",
        "Automation Engineer",
        "Manufacturing / Process Engineer",
        "R&D Engineer",
        "Quality Engineer",
        "Chemical Engineer",
        "Embedded Systems Engineer",
        "Robotics Engineer",
    ],
    "🏥 Healthcare & Life Sciences": [
        "Clinical Research Associate",
        "Regulatory Affairs Specialist",
        "Medical Device Sales",
        "Pharmacist",
        "Nurse / Nursing Manager",
        "Healthcare Administrator",
        "Lab Technician / Analyst",
        "Medical Writer",
        "Biostatistician",
        "Hospital Manager",
    ],
    "✏️ Custom": ["✏️ Enter custom role..."],
}


# ---------------------------------------------------------------------------
# Page setup
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Punch Above Weight",
    page_icon="🥊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom CSS — dark premium look
st.markdown("""
<style>
/* ── Global ── */
html, body, [data-testid="stAppViewContainer"] {
    background-color: #0D0F14;
    color: #F0F0F0;
}
[data-testid="stSidebar"] {
    background: linear-gradient(180deg, #111827 0%, #0D0F14 100%);
    border-right: 1px solid #1F2937;
}

/* ── Hero header ── */
.hero {
    background: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
    border: 1px solid #e94560;
    border-radius: 16px;
    padding: 2rem 2.5rem;
    margin-bottom: 1.5rem;
    position: relative;
    overflow: hidden;
}
.hero::before {
    content: "🥊";
    font-size: 8rem;
    position: absolute;
    right: 1.5rem;
    top: 50%;
    transform: translateY(-50%);
    opacity: 0.08;
}
.hero h1 {
    font-size: 2.6rem;
    font-weight: 800;
    background: linear-gradient(90deg, #e94560, #f5a623);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    margin: 0 0 0.3rem 0;
    line-height: 1.2;
}
.hero p {
    color: #9CA3AF;
    font-size: 1.05rem;
    margin: 0;
}
.hero .badge {
    display: inline-block;
    background: #e94560;
    color: white;
    font-size: 0.7rem;
    font-weight: 700;
    letter-spacing: 0.1em;
    padding: 0.2em 0.7em;
    border-radius: 20px;
    text-transform: uppercase;
    margin-bottom: 0.6rem;
}

/* ── Score cards ── */
.score-card {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 12px;
    padding: 1rem 1.2rem;
    margin-bottom: 0.8rem;
    transition: border-color 0.2s;
}
.score-card:hover { border-color: #e94560; }

/* ── Usage meter ── */
.usage-bar {
    display: flex;
    gap: 0.4rem;
    align-items: center;
    margin: 0.5rem 0;
}
.usage-dot {
    width: 12px; height: 12px; border-radius: 50%;
    background: #e94560;
}
.usage-dot.empty {
    background: #1F2937;
    border: 1px solid #374151;
}

/* ── Profile card ── */
.profile-card {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 12px;
    padding: 1rem;
    text-align: center;
    margin-bottom: 1rem;
}
.profile-card h4 { margin: 0.5rem 0 0.2rem; font-size: 0.95rem; color: #F9FAFB; }
.profile-card p { margin: 0; font-size: 0.75rem; color: #6B7280; }

/* ── Blocked screen ── */
.blocked {
    background: linear-gradient(135deg, #1a0a0a, #2d0e0e);
    border: 2px solid #e94560;
    border-radius: 16px;
    padding: 2.5rem;
    text-align: center;
    margin: 2rem 0;
}
.blocked h2 { color: #e94560; font-size: 2rem; margin-bottom: 0.5rem; }
.blocked p { color: #9CA3AF; font-size: 1rem; margin: 0.5rem 0; }
.blocked a { color: #f5a623; text-decoration: none; font-weight: 600; }

/* ── Buttons ── */
[data-testid="stButton"] > button[kind="primary"] {
    background: linear-gradient(90deg, #e94560, #c73652) !important;
    border: none !important;
    color: white !important;
    font-weight: 700 !important;
    font-size: 1.05rem !important;
    border-radius: 10px !important;
    padding: 0.6rem 1.2rem !important;
    transition: opacity 0.2s !important;
}
[data-testid="stButton"] > button[kind="primary"]:hover { opacity: 0.88 !important; }

/* ── Metric cards ── */
[data-testid="stMetricValue"] { font-size: 1rem !important; }

/* ── Expanders ── */
[data-testid="stExpander"] {
    background: #111827;
    border: 1px solid #1F2937;
    border-radius: 10px;
    margin-bottom: 0.5rem;
}

/* ── Sidebar labels ── */
[data-testid="stSidebar"] label { color: #D1D5DB !important; font-size: 0.85rem !important; }
[data-testid="stSidebar"] .stSelectbox > div > div { background: #1F2937; border-color: #374151; }
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Rate limit gate — check BEFORE rendering anything heavy
# ---------------------------------------------------------------------------

client_id = _get_client_id()
use_count = _get_use_count(client_id)

if use_count >= MAX_USES:
    # Hero still shows
    st.markdown("""
    <div class="hero">
        <span class="badge">🥊 Punch Above Weight</span>
        <h1>Punch Above Weight</h1>
        <p>AI-powered job hunt engine for Europe's top cities</p>
    </div>
    """, unsafe_allow_html=True)

    st.markdown(f"""
    <div class="blocked">
        <h2>🔒 Free Quota Reached</h2>
        <p>You've used all <strong>{MAX_USES} free searches</strong> from this device.</p>
        <p style="margin-top:1.2rem; font-size:1.1rem;">
            Want more access? Ping me personally — I'll sort you out.
        </p>
        <p style="margin-top:1.5rem;">
            📧 <a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a><br/>
            💼 <a href="{CONTACT_LINKEDIN}" target="_blank">LinkedIn — Dattaeswar Tangeti</a>
        </p>
        <p style="margin-top:1.5rem; font-size:0.85rem; color:#4B5563;">
            Built with ❤️ by Dattaeswar · Powered by Gemini AI
        </p>
    </div>
    """, unsafe_allow_html=True)
    st.stop()


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------

with st.sidebar:
    # Profile photo + bio
    photo_path = None
    for fname in ["profile.jpg", "profile.png", "photo.jpg", "photo.png", "avatar.jpg"]:
        if Path(fname).exists():
            photo_path = fname
            break

    if photo_path:
        st.image(photo_path, width=120, use_container_width=False)
    else:
        st.markdown("🧑‍💼", unsafe_allow_html=False)

    st.markdown("""
    <div style='margin-bottom:0.8rem;'>
        <div style='font-weight:700; font-size:1rem; color:#F9FAFB;'>Dattaeswar Tangeti</div>
        <div style='font-size:0.75rem; color:#6B7280;'>Finance × AI × Product</div>
        <div style='font-size:0.75rem; color:#6B7280; margin-top:0.2rem;'>Prague 🇨🇿</div>
    </div>
    """, unsafe_allow_html=True)

    # Usage meter
    remaining = MAX_USES - use_count
    dots_html = "".join(
        f'<div class="usage-dot{"" if i < use_count else " empty"}"></div>'
        for i in range(MAX_USES)
    )
    st.markdown(f"""
    <div style='margin-bottom:1rem;'>
        <div style='font-size:0.75rem; color:#6B7280; margin-bottom:0.3rem;'>
            Free searches: <strong style='color:#F9FAFB;'>{remaining} / {MAX_USES} remaining</strong>
        </div>
        <div class="usage-bar">{dots_html}</div>
    </div>
    """, unsafe_allow_html=True)

    st.divider()
    st.header("⚙️ Search Settings")

    # Job category + role picker
    category = st.selectbox(
        "Job Category",
        options=list(POPULAR_ROLES.keys()),
        index=1,
    )
    role_options = POPULAR_ROLES[category]
    role_pick = st.selectbox("Job Role", options=role_options)

    if role_pick.startswith("✏️"):
        custom_role = st.text_input("Custom role", placeholder="e.g. Sous Chef, Legal Counsel")
        role = custom_role.strip()
    else:
        role = role_pick.split("(")[0].strip().rstrip(" /").strip()

    # City
    city_options = ["🌐 Worldwide (no filter)"] + EU_CAPITALS
    city_selection = st.selectbox(
        "Target City",
        options=city_options,
        index=city_options.index("Prague (Czech Republic)")
        if "Prague (Czech Republic)" in city_options else 0,
        help="Jobs must be physically here. Remote excluded.",
    )
    city = "" if city_selection.startswith("🌐") else city_selection

    # Language
    language_pref = st.selectbox(
        "Working Language",
        options=["English", "German", "French", "Czech", "Spanish", "Dutch", "Polish", "Any"],
        index=0,
    )

    st.divider()

    top_n = st.slider("Top CVs to draft", 1, 10, 5)
    jobs_per_source = st.slider("Jobs per source", 10, 40, 20)
    expand_roles = st.toggle("AI role expansion", value=True,
                             help="Gemini adds Junior/Senior/variant titles automatically.")

    st.divider()
    st.markdown("""
    <div style='background:#1a1200; border:1px solid #78350f; border-left:3px solid #f59e0b;
                border-radius:8px; padding:0.7rem 0.85rem; margin-bottom:0.5rem;'>
        <div style='font-size:0.78rem; font-weight:700; color:#fbbf24; margin-bottom:0.3rem;'>
            💡 Upload the right CV
        </div>
        <div style='font-size:0.74rem; color:#d97706; line-height:1.6;'>
            Searching for a <strong>UX Designer</strong> role? Upload a <strong>design CV</strong>.<br/>
            Searching for a <strong>Finance Analyst</strong>? Upload your <strong>finance CV</strong>.<br/>
            Mismatched CV → generic output + low match scores.
        </div>
    </div>
    """, unsafe_allow_html=True)
    st.caption(
        "**City sources:** LinkedIn · Expats.cz · ArbeitNow\n\n"
        "**Worldwide:** Remotive · WeWorkRemotely · RemoteOK · Jobicy\n\n"
        "📌 Target city always wins over resume location."
    )


# ---------------------------------------------------------------------------
# Hero header
# ---------------------------------------------------------------------------

st.markdown("""
<div class="hero">
    <span class="badge">🥊 AI Job Hunt Engine</span>
    <h1>Punch Above Weight</h1>
    <p>Upload resume → AI finds matching jobs across Europe → auto-drafts tailored CVs + cover letters in seconds</p>
</div>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Upload row
# ---------------------------------------------------------------------------

col_up, col_how = st.columns([3, 2])
with col_up:
    uploaded = st.file_uploader(
        "📄 Drop your resume here (PDF or DOCX)",
        type=["pdf", "docx"],
        help="Never stored — processed in memory and deleted immediately.",
    )
with col_how:
    st.markdown("""
    <div style='background:#111827; border:1px solid #1F2937; border-radius:12px; padding:1rem 1.2rem;'>
        <div style='font-weight:700; color:#F9FAFB; margin-bottom:0.6rem;'>⚡ How it works</div>
        <div style='font-size:0.82rem; color:#9CA3AF; line-height:1.8;'>
            1️⃣ Upload resume<br/>
            2️⃣ Pick role + city + language<br/>
            3️⃣ Click <strong style='color:#e94560;'>Run</strong><br/>
            4️⃣ Get tailored CVs + cover letters<br/>
            5️⃣ Click <strong>Clear</strong> to start fresh
        </div>
    </div>
    <div style='margin-top:0.75rem; background:#1a1200; border:1px solid #78350f; border-left:4px solid #f59e0b; border-radius:10px; padding:0.85rem 1rem;'>
        <div style='font-weight:700; color:#fbbf24; font-size:0.88rem; margin-bottom:0.45rem;'>⚠️ CV–Role Match Matters</div>
        <div style='font-size:0.79rem; color:#d97706; line-height:1.75;'>
            The AI tailors your CV <em>and</em> scores matches based on <strong>your uploaded resume</strong>.
            If your CV is for a different field (e.g. uploading an accountant CV while searching for a UX Designer role),
            the output will be generic and low-quality.<br/><br/>
            <strong style='color:#fbbf24;'>Golden rule:</strong> Upload the CV you actually use for the role you are targeting.
            Different career? Upload a different CV.
        </div>
    </div>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

validation_ok = True
if not uploaded:
    st.warning("Upload your resume to continue.")
    validation_ok = False
if not role:
    st.warning("Select or type a job role in the sidebar.")
    validation_ok = False
if not _API_KEY:
    st.error("⚠️ Service configuration error — contact Dattaeswar.")
    validation_ok = False


# ---------------------------------------------------------------------------
# Run / Clear buttons
# ---------------------------------------------------------------------------

has_results = bool(st.session_state.get("results"))

btn_c1, btn_c2 = st.columns([5, 1])
with btn_c1:
    run = st.button(
        f"🚀 Find Jobs & Draft CVs  ({remaining} search{'es' if remaining != 1 else ''} left)",
        type="primary",
        use_container_width=True,
        disabled=not validation_ok,
    )
with btn_c2:
    clear = st.button(
        "🗑️ Clear",
        use_container_width=True,
        disabled=not has_results,
        help="Close current analysis.",
    )

if clear:
    for key in ["results", "search_meta"]:
        st.session_state.pop(key, None)
    st.rerun()


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

if run and validation_ok:
    # Consume one credit
    new_count = _increment_use(client_id)

    suffix = Path(uploaded.name).suffix
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(uploaded.read())
        tmp_path = tmp.name

    try:
        # 1. Parse
        with st.status("📄 Parsing resume...", expanded=False) as s:
            resume_text = parse_resume(tmp_path)
            contacts = extract_contact_info(resume_text)
            location = city
            s.update(label="✅ Resume parsed", state="complete")

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Resume", f"{len(resume_text):,} chars")
        c2.metric("Email", contacts.get("email") or "—")
        c3.metric("Phone", contacts.get("phone") or "—")
        c4.metric("Searching in", location or "Worldwide")

        # 2. Role expansion
        related_roles = [role]
        if expand_roles:
            with st.status(f"🧠 Expanding '{role}' variants...", expanded=False) as s:
                init_gemini()
                related_roles = generate_related_roles(role)
                s.update(label=f"✅ {len(related_roles)} role variants found", state="complete")
            st.info("**Searching:** " + " · ".join(f"`{r}`" for r in related_roles))

        # 3. Scrape
        is_city_mode = bool(location)
        with st.status(f"🔍 Scraping {location or 'worldwide'}...", expanded=False) as s:
            jobs = fetch_all_jobs(
                role,
                related_roles=related_roles,
                location=location,
                limit_per_source=jobs_per_source,
            )
            s.update(label=f"✅ {len(jobs)} jobs found", state="complete")

        if not jobs:
            st.error(
                "No jobs found. Try:\n"
                "- Shorter role name\n"
                "- 'Worldwide' mode for remote-friendly search"
            )
            st.stop()

        st.success(f"**{len(jobs)} jobs in {location or 'Worldwide'}** — Gemini AI scoring now...")

        # 4. Analyze
        candidate_ctx = location
        if language_pref and language_pref != "Any":
            candidate_ctx = f"{location} | Working language: {language_pref}"

        with st.status("🤖 Scoring & drafting CVs with Gemini AI...", expanded=True) as s:
            st.write(f"Scoring {len(jobs)} jobs in parallel, then tailoring top {top_n}...")
            results = analyze_jobs(
                resume_text, jobs, top_n=top_n, candidate_location=candidate_ctx
            )
            s.update(label="✅ Analysis complete!", state="complete")

        # 5. Resolve apply URLs
        with st.status("🔗 Fetching direct apply links...", expanded=False) as s:
            top_jobs = [item["job"] for item in results]
            resolved = resolve_apply_urls_parallel(top_jobs, max_workers=5)
            for item, rjob in zip(results, resolved):
                item["job"].apply_url = rjob.apply_url
            s.update(label="✅ Apply links ready", state="complete")

        st.session_state.results = results
        st.session_state.search_meta = {
            "role": role,
            "city": location or "Worldwide",
            "language": language_pref,
            "n_jobs": len(jobs),
            "top_n": top_n,
        }

    finally:
        os.unlink(tmp_path)

    st.rerun()


# ---------------------------------------------------------------------------
# Results — always rendered from session_state
# ---------------------------------------------------------------------------

if not st.session_state.get("results"):
    st.stop()

results = st.session_state.results
meta = st.session_state.get("search_meta", {})
search_city = meta.get("city", "")

st.divider()

# Results header
hcol, clr_col = st.columns([6, 1])
with hcol:
    st.markdown(
        f"### 🏆 Top {meta.get('top_n', len(results))} Matches — "
        f"**{meta.get('role','')}** in **{meta.get('city','Worldwide')}**"
    )
    st.caption(
        f"Language: {meta.get('language','Any')} · "
        f"{meta.get('n_jobs',0)} jobs scraped · "
        f"Top {meta.get('top_n', len(results))} scored by Gemini AI"
    )
with clr_col:
    if st.button("🗑️ Clear", key="clr2"):
        for key in ["results", "search_meta"]:
            st.session_state.pop(key, None)
        st.rerun()

# Post-analysis CV mismatch warning
_avg_score = sum(item["score"] for item in results) / len(results) if results else 0
if _avg_score < 35:
    st.markdown("""
    <div style='background:#1a0d0d; border:1px solid #7f1d1d; border-left:5px solid #ef4444;
                border-radius:10px; padding:1rem 1.2rem; margin-bottom:1rem;'>
        <div style='font-weight:800; color:#f87171; font-size:1rem; margin-bottom:0.4rem;'>
            🚨 Low Match — Your CV may not suit this role
        </div>
        <div style='font-size:0.85rem; color:#fca5a5; line-height:1.8;'>
            All top matches scored below <strong>35/100</strong>. This usually means one of:<br/>
            &nbsp;&nbsp;• Your uploaded CV is from a <strong>different field</strong> than the role you searched<br/>
            &nbsp;&nbsp;• Your experience level doesn't match the job requirements<br/>
            &nbsp;&nbsp;• The role title is too niche — try a broader search term<br/><br/>
            <strong style='color:#f87171;'>Recommended action:</strong> Upload a CV tailored to
            <em>this</em> role, or try a role that matches your actual background.
            The AI can only tailor what you give it.
        </div>
    </div>
    """, unsafe_allow_html=True)

# Job result cards
for i, item in enumerate(results, 1):
    job = item["job"]
    score = item["score"]

    badge = "🟢" if score >= 70 else "🟡" if score >= 45 else "🔴"
    score_color = "#22c55e" if score >= 70 else "#f59e0b" if score >= 45 else "#ef4444"

    if search_city and is_city_match(job.location, search_city):
        loc_flag = "📍 LOCAL"
    elif any(w in job.location.lower() for w in ["remote", "worldwide", "anywhere", "global"]):
        loc_flag = "🌐 REMOTE"
    else:
        loc_flag = "✈️ RELOCATE"

    with st.expander(
        f"{badge} #{i} · **{job.title}** @ {job.company}  |  "
        f"Score: {score}/100  |  {loc_flag}  |  {job.source}",
        expanded=(i == 1),
    ):
        left, right = st.columns([1, 1])

        with left:
            st.markdown(f"""
            <div style='margin-bottom:0.8rem;'>
                <div style='font-size:0.85rem; color:#9CA3AF; line-height:2;'>
                    🏢 <strong>{job.company}</strong><br/>
                    📍 {job.location}<br/>
                    🔗 {job.source}
                </div>
            </div>
            """, unsafe_allow_html=True)

            # Score bar
            st.markdown(
                f"<div style='background:#1F2937; border-radius:6px; height:6px; margin-bottom:0.8rem;'>"
                f"<div style='background:{score_color}; width:{score}%; height:100%; border-radius:6px;'></div>"
                f"</div>",
                unsafe_allow_html=True,
            )

            apply_url = job.apply_url if job.apply_url and job.apply_url != job.url else job.url
            apply_label = "🎯 Apply at Company" if job.apply_url and job.apply_url != job.url else "📋 View on Job Board"
            st.link_button(apply_label, apply_url, use_container_width=True)
            if job.apply_url and job.apply_url != job.url:
                st.caption(f"Job board: [{job.source}]({job.url})")

            st.markdown("---")
            st.markdown(f"**Assessment:** {item['summary']}")

            if item["matched_skills"]:
                st.markdown("**Matched:** " + " ".join(f"`{s}`" for s in item["matched_skills"][:8]))
            if item["missing_skills"]:
                st.markdown("**Missing:** " + " ".join(f"`{s}`" for s in item["missing_skills"][:5]))

            reqs = item.get("requirements", {})
            if reqs.get("must_have"):
                st.markdown("**Must-Have:** " + " · ".join(reqs["must_have"][:4]))
            if reqs.get("key_tools"):
                st.markdown("**Key Tools:** " + " ".join(f"`{t}`" for t in reqs["key_tools"][:6]))

        with right:
            tab_res, tab_cov = st.tabs(["📄 Tailored Resume", "✉️ Cover Letter"])
            safe = re.sub(r"[^\w]", "_", f"{job.company}_{job.title}")[:40]

            with tab_res:
                st.text_area(
                    "resume", item["tailored_resume"], height=340,
                    key=f"res_{i}", label_visibility="collapsed",
                )
                st.download_button(
                    "⬇️ Download Resume (.txt)",
                    data=item["tailored_resume"],
                    file_name=f"{i:02d}_{safe}_resume.txt",
                    mime="text/plain",
                    key=f"dlr_{i}",
                    use_container_width=True,
                )

            with tab_cov:
                st.text_area(
                    "cover", item["cover_letter"], height=340,
                    key=f"cov_{i}", label_visibility="collapsed",
                )
                st.download_button(
                    "⬇️ Download Cover Letter (.txt)",
                    data=item["cover_letter"],
                    file_name=f"{i:02d}_{safe}_cover.txt",
                    mime="text/plain",
                    key=f"dlc_{i}",
                    use_container_width=True,
                )


# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------

st.divider()
st.markdown(f"""
<div style='text-align:center; color:#4B5563; font-size:0.8rem; padding:1rem 0;'>
    Built by <a href='{CONTACT_LINKEDIN}' target='_blank' style='color:#e94560; text-decoration:none;'>
    Dattaeswar Tangeti</a> · Powered by Gemini AI · Prague 🇨🇿<br/>
    Questions or access requests → <a href='mailto:{CONTACT_EMAIL}' style='color:#f5a623;'>{CONTACT_EMAIL}</a>
</div>
""", unsafe_allow_html=True)
