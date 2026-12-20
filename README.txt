RESUMEMATCH JOB FINDER — SETUP

1) Create and activate a virtual environment:
   python -m venv .venv
   Windows: .venv\Scripts\activate
   macOS/Linux: source .venv/bin/activate

2) Install packages:
   pip install -r requirements.txt

3) Download the spaCy English model (required once):
   python -m spacy download en_core_web_sm

4) Run:
   streamlit run app.py

FEATURES
- PDF resume upload only.
- PyMuPDF extracts selectable text from PDF pages.
- spaCy PhraseMatcher detects skills from a built-in skills vocabulary.
- spaCy sentence segmentation builds a short extractive profile summary.
- Experience is estimated from explicit "X years experience" statements and employment date ranges.
- Role suggestions are based on detected skill groups.
- Public job feeds: Arbeitnow and Remotive; no API key.
- Date filters: last 24 hours, last 3 days, last 1 week.
- CSV export and session-only saved jobs; no database.

IMPORTANT LIMITATIONS
- Scanned/image-only PDFs are not OCR processed in this version.
- Skill extraction is limited to the built-in vocabulary; add domain skills to SKILL_LIBRARY.
- Experience is an estimate, not a verified calculation.
- Match score is transparent keyword matching, not a trained AI model.
- Arbeitnow may contain few India-based roles; Remotive is focused on remote roles.
- LinkedIn, Indeed, Naukri and Foundit are opened as external search links, not scraped.
- Contact details are shown only if explicitly present in a public job description.
- Resume content is not written to disk by this app, but it remains in Streamlit session memory while the session is active.
