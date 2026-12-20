"""
ResumeMatch Job Finder: Streamlit app.

Folder layouts supported (pick one):

  A) flat                           B) your original structure
     app.py                            app.py
     job_finder.py                     assets/style.css      <- dark theme CSS
     resume_analyzer.py                connectors/public_jobs.py   <- job_finder.py
     resumematch_dark_theme.css        services/resume_matcher.py  <- resume_analyzer.py

Run:  streamlit run app.py
"""

import hashlib
from pathlib import Path

import pandas as pd
import streamlit as st

# ---- imports: work with either folder layout ------------------------------
try:
    from connectors.public_jobs import search_public_jobs, get_platform_link_groups
except ImportError:
    from job_finder import search_public_jobs, get_platform_link_groups

try:
    from services.resume_matcher import analyze_resume, rank_jobs, filter_jobs_by_date
except ImportError:
    from resume_analyzer import analyze_resume, rank_jobs, filter_jobs_by_date

# ---- page setup -----------------------------------------------------------
st.set_page_config(page_title="ResumeMatch Job Finder", page_icon="🎯", layout="wide")

BASE = Path(__file__).parent
for css_file in (BASE / "assets" / "style.css", BASE / "resumematch_dark_theme.css"):
    if css_file.exists():
        st.markdown(f"<style>{css_file.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)
        break

DEFAULT_STATE = {
    "resume_profile": None,    # result of analyze_resume()
    "all_jobs": [],            # every job found, already scored against the resume
    "search_done": False,
    "search_errors": [],
    "searched_roles": [],
    "searched_location": "",
    "saved_jobs": [],
    "platform_groups": {},
    "roles_text": "",
}
for key, default in DEFAULT_STATE.items():
    if key not in st.session_state:
        st.session_state[key] = default

DATE_OPTIONS = ["Last 24 hours", "Last 3 days", "Last 1 week", "Last 2 weeks", "Last 1 month", "Any time"]

# ---- sidebar ----------------------------------------------------------------
st.sidebar.title("🎯 ResumeMatch")
page = st.sidebar.radio("Navigation", ["Resume Job Search", "Saved Jobs", "About"])
st.sidebar.divider()
st.sidebar.caption(f"Saved jobs: {len(st.session_state.saved_jobs)}")
if st.session_state.resume_profile:
    st.sidebar.caption(f"Skills found: {len(st.session_state.resume_profile['skills'])}")
    st.sidebar.caption(f"Experience: {st.session_state.resume_profile['experience_label']}")


# ---- helpers ----------------------------------------------------------------
def job_identity(job):
    return job.get("job_url") or f"{job.get('title', '')}|{job.get('company', '')}"


def job_key(job):
    return hashlib.md5(job_identity(job).encode("utf-8")).hexdigest()[:12]


def is_saved(job):
    return job_identity(job) in {job_identity(x) for x in st.session_state.saved_jobs}


def save_job(job):
    if not is_saved(job):
        st.session_state.saved_jobs.append(job)
        st.toast("Job saved")


def remove_saved(job):
    st.session_state.saved_jobs = [x for x in st.session_state.saved_jobs if job_identity(x) != job_identity(job)]


@st.cache_data(show_spinner=False, max_entries=8)
def cached_analysis(pdf_bytes):
    """Analyzing the same PDF twice is free."""
    return analyze_resume(pdf_bytes)


def jobs_to_csv(jobs):
    df = pd.DataFrame(jobs)
    if df.empty:
        return b""
    if "matched_skills" in df:
        df["matched_skills"] = df["matched_skills"].apply(lambda x: ", ".join(x) if isinstance(x, list) else x)
    preferred = ["title", "company", "location", "match_score", "matched_skills", "posted_display", "posted",
                 "experience", "salary", "source", "job_url", "email", "phone", "remote", "description"]
    cols = [c for c in preferred if c in df.columns] + [c for c in df.columns if c not in preferred]
    return df[cols].to_csv(index=False).encode("utf-8")


def parse_roles(text):
    return [r.strip() for r in text.split(",") if r.strip()]


def run_job_search(profile, roles, location):
    """Search live job feeds, then score every job against the resume."""
    with st.spinner("Searching job feeds (this can take a few seconds)..."):
        jobs, errors = search_public_jobs(roles, location, max_results=300)
    ranked = rank_jobs(jobs, {**profile, "roles": roles})   # adds match_score + matched_skills
    st.session_state.all_jobs = ranked
    st.session_state.search_errors = errors
    st.session_state.searched_roles = roles
    st.session_state.searched_location = location
    st.session_state.platform_groups = get_platform_link_groups(roles, location)
    st.session_state.search_done = True


def show_job(job, prefix, saved_page=False):
    key = f"{prefix}_{job_key(job)}"
    with st.container(border=True):
        left, right = st.columns([5, 1])
        with left:
            st.subheader(job.get("title") or "Untitled role")
            badge = " · 🌍 Remote" if job.get("remote") else ""
            st.write(f"**{job.get('company') or 'Company not specified'}** · "
                     f"{job.get('location') or 'Location not specified'}{badge}")
            posted = job.get("posted_display") or job.get("posted") or "Date unavailable"
            st.caption(f"{job.get('source', 'Source')} · Posted: {posted}")
        with right:
            if job.get("match_score") is not None:
                st.metric("Match", f"{job['match_score']}%")
                st.progress(min(max(job["match_score"], 0), 100) / 100)

        matched = job.get("matched_skills") or []
        if matched:
            st.markdown("**Matches your skills:** " + " ".join(f"`{s}`" for s in matched[:12]))

        description = job.get("description") or ""
        if description:
            st.write(description[:600] + ("…" if len(description) > 600 else ""))
            if len(description) > 600:
                with st.expander("Read full description"):
                    st.write(description)

        meta = []
        if job.get("experience") and job["experience"] != "Not specified":
            meta.append(f"Experience: {job['experience']}")
        if job.get("salary"):
            meta.append(f"Salary: {job['salary']}")
        if meta:
            st.caption(" | ".join(meta))
        contacts = []
        if job.get("email"):
            contacts.append(f"Email: {job['email']}")
        if job.get("phone"):
            contacts.append(f"Phone: {job['phone']}")
        if contacts:
            st.caption(" · ".join(contacts))

        a, b = st.columns(2)
        with a:
            if job.get("job_url"):
                st.link_button("Open job / Apply", job["job_url"], use_container_width=True)
        with b:
            if saved_page:
                if st.button("✖ Remove", key=f"rm_{key}", use_container_width=True):
                    remove_saved(job)
                    st.rerun()
            elif is_saved(job):
                st.button("★ Saved", key=f"saved_{key}", disabled=True, use_container_width=True)
            elif st.button("☆ Save job", key=f"save_{key}", use_container_width=True):
                save_job(job)
                st.rerun()


# ============================================================================
# PAGE 1: Resume Job Search
# ============================================================================
if page == "Resume Job Search":
    st.title("Find jobs using your PDF resume")
    st.write("Upload a PDF. The app reads your skills, job titles and experience straight from the resume, "
             "searches live job feeds, and ranks every job by how well it matches you.")

    with st.container(border=True):
        uploaded = st.file_uploader("Upload resume (PDF only)", type=["pdf"])
        location = st.text_input("Preferred location (comma separated)", "Surat, Ahmedabad, Vadodara, Pune")
        run_search = st.button("Analyze resume and find matching jobs", type="primary", use_container_width=True)

    if run_search:
        if not uploaded:
            st.error("Please upload your PDF resume.")
        elif uploaded.size > 8 * 1024 * 1024:
            st.error("Please upload a PDF smaller than 8 MB.")
        else:
            try:
                with st.spinner("Reading and analyzing your resume..."):
                    profile = cached_analysis(uploaded.getvalue())
                st.session_state.resume_profile = profile
                st.session_state.roles_text = ", ".join(profile["roles"])
                run_job_search(profile, profile["roles"], location)
            except ValueError as exc:      # unreadable / scanned PDF
                st.error(str(exc))
            except Exception as exc:
                st.error(f"Could not analyze this PDF: {exc}")

    # ---- resume analysis ----------------------------------------------------
    profile = st.session_state.resume_profile
    if profile:
        st.divider()
        st.header("Resume analysis")
        c1, c2, c3 = st.columns(3)
        c1.metric("Skills identified", len(profile["skills"]))
        c2.metric("Experience estimate", profile["experience_label"])
        c3.metric("Suggested job roles", len(profile["roles"]))

        with st.expander("Profile summary", expanded=True):
            st.write(profile["summary"])
            if profile.get("experience_note"):
                st.caption(profile["experience_note"])

        st.markdown("**Detected skills** (read from your resume)")
        if profile["skills"]:
            st.markdown(" ".join(f"`{s}`" for s in profile["skills"]))
        else:
            st.info("No skills confidently identified. Add a 'Skills' section to your resume.")

        st.markdown("**Suggested job titles**")
        sources = profile.get("role_sources", {})
        if profile["roles"]:
            for role in profile["roles"]:
                st.markdown(f"- {role}  \n  <small style='color:#9aa5b8'>{sources.get(role, '')}</small>",
                            unsafe_allow_html=True)
        else:
            st.warning("No job titles were found in your resume. Type the roles you want below.")

        # Let the person edit the titles and search again without re-uploading.
        st.markdown("**Job titles to search** (edit if needed)")
        edit_a, edit_b = st.columns([4, 1])
        roles_text = edit_a.text_input("Titles, separated by commas", key="roles_text", label_visibility="collapsed")
        if edit_b.button("Search again", use_container_width=True):
            roles = parse_roles(roles_text)
            if roles:
                run_job_search(profile, roles, st.session_state.searched_location or location)
            else:
                st.error("Enter at least one job title.")

    # ---- matching jobs ------------------------------------------------------
    if st.session_state.search_done:
        st.divider()
        st.header("Matching jobs")
        all_jobs = st.session_state.all_jobs
        st.caption(f"Searched for: {', '.join(st.session_state.searched_roles[:3]) or 'all roles'}"
                   f"  ·  Location: {st.session_state.searched_location or 'any'}")

        # Filters apply instantly, no new search needed.
        f1, f2, f3, f4 = st.columns(4)
        date_range = f1.selectbox("Posted within", DATE_OPTIONS, index=3)
        min_score = f2.slider("Minimum match %", 0, 100, 20, step=5)
        sort_by = f3.selectbox("Sort by", ["Best match", "Newest first"])
        show_n = f4.selectbox("Jobs to show", [10, 25, 50, 100], index=1)
        g1, g2, g3 = st.columns([1, 1, 2])
        remote_only = g1.checkbox("Remote only")
        include_undated = g2.checkbox("Include jobs without a date", value=True)
        all_sources = sorted({j.get("source", "") for j in all_jobs if j.get("source")})
        chosen_sources = g3.multiselect("Sources", all_sources, default=all_sources)

        jobs = filter_jobs_by_date(all_jobs, date_range, include_undated=include_undated)
        jobs = [j for j in jobs if j.get("match_score", 0) >= min_score]
        if remote_only:
            jobs = [j for j in jobs if j.get("remote")]
        if chosen_sources:
            jobs = [j for j in jobs if j.get("source") in chosen_sources]
        if sort_by == "Newest first":
            jobs.sort(key=lambda j: (str(j.get("posted") or ""), j.get("match_score", 0)), reverse=True)
        else:
            jobs.sort(key=lambda j: (j.get("match_score", 0), str(j.get("posted") or "")), reverse=True)

        m1, m2, m3 = st.columns(3)
        m1.metric("Jobs found", len(all_jobs))
        m2.metric("After filters", len(jobs))
        m3.metric("Best match", f"{jobs[0]['match_score']}%" if jobs else "–")

        if jobs:
            for job in jobs[:show_n]:
                show_job(job, "res")
            if len(jobs) > show_n:
                st.caption(f"Showing {show_n} of {len(jobs)}. Increase 'Jobs to show' to see more.")
            st.download_button("Download results as CSV", jobs_to_csv(jobs), "resume_matched_jobs.csv", "text/csv")
        else:
            st.info("No jobs match these filters. Try a longer date range, lower the minimum match, "
                    "include jobs without a date, or use the platform links below.")

        if st.session_state.search_errors:
            with st.expander(f"Source connection notes ({len(st.session_state.search_errors)})"):
                for err in st.session_state.search_errors:
                    st.write(f"• {err}")

        groups = st.session_state.platform_groups
        if groups:
            st.subheader("Search more platforms")
            st.caption("These links open external job searches. Some sites cannot be searched directly, "
                       "so those open a Google search limited to that site.")
            tabs = st.tabs(list(groups.keys()))
            for tab, links in zip(tabs, groups.values()):
                with tab:
                    cols = st.columns(3)
                    for i, (name, url) in enumerate(links.items()):
                        cols[i % 3].link_button(f"Search on {name}", url, use_container_width=True)

# ============================================================================
# PAGE 2: Saved Jobs
# ============================================================================
elif page == "Saved Jobs":
    st.title("Saved jobs")
    saved = st.session_state.saved_jobs
    if not saved:
        st.info("You have not saved any jobs yet. Use '☆ Save job' on a job card.")
    else:
        top_a, top_b = st.columns([4, 1])
        top_a.caption(f"{len(saved)} saved job(s). Saved jobs stay until you close this browser tab.")
        if top_b.button("Clear all", use_container_width=True):
            st.session_state.saved_jobs = []
            st.rerun()
        for job in list(saved):
            show_job(job, "saved", saved_page=True)
        st.download_button("Export saved jobs", jobs_to_csv(saved), "saved_jobs.csv", "text/csv")

# ============================================================================
# PAGE 3: About
# ============================================================================
else:
    st.title("About this app")
    st.markdown("""
    **ResumeMatch** is a local, no-database job finder.

    - **PDF text extraction:** PyMuPDF.
    - **Skills:** read from your resume's own Skills section, "Tech stack" lines and repeated technical terms.
      There is no built-in skill list.
    - **Job roles:** taken from the titles written in your Experience section, your headline and your objective.
    - **Experience estimate:** calculated from job date ranges (overlaps counted once) and any
      "X years of experience" statement.
    - **Job discovery:** Arbeitnow, Remotive, RemoteOK, Jobicy, Himalayas, Working Nomads,
      We Work Remotely and The Muse, plus Adzuna if you set `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`.
    - **Match score (0-100):** 60 points for skills found in the job, 25 for how closely the job title fits your roles,
      15 for experience fit.

    It does not scrape LinkedIn, Indeed, Naukri or Foundit. Search links are provided instead.
    Resume content is processed in your session only and is not saved to a database or file by this code.
    """)
