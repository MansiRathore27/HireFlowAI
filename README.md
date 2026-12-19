# HireFlow AI

**HireFlow AI** is a lightweight, deployment-ready recruitment automation web app built with **FastAPI**, **Jinja2 + Bootstrap 5**, and **SQLAlchemy** (SQLite locally, PostgreSQL on Render).

> *"HireFlow AI doesn't just rank resumes. It explains every decision, hides bias, prepares the interview, and schedules it, all on autopilot."*

---

## Features Built

- **Explainable Scoring (U1):** Pure-Python hybrid score (`0.60 * skill_match + 0.25 * experience_fit + 0.15 * llm_relevance`) with matched skills, missing skills, and a clear reason (works even without an LLM API key).
- **Bias-Blind Mode (U2):** Strips name, email, phone, URLs, gender words, and college/education lines before scoring, and hides candidate names until shortlisting completes.
- **Gap-Based Interview Questions (U3):** Generates 5 targeted interview questions from missing skills and weak areas (LLM with safe template fallback).
- **Autopilot (U4):** One idempotent button scores all `NEW` resumes, shortlists top-N above cutoff, generates booking links + questions, and sends/logs invite emails without duplicates.
- **Candidate Self-Scheduling (U5):** Public `/book/{token}` link lets candidates pick a free slot atomically (no double-booking) and downloads/attaches a `.ics` calendar file.
- **Bulk Resume Upload & Deduplication:** Parses PDF/DOCX/TXT in memory and stores resume bytes in the database so nothing is lost on Render redeploys.
- **Scorecard, Final Emails & Dashboard Funnel:** Tracks Applied -> Shortlisted -> Scheduled -> Interviewed -> Selected and logs all sent/dry-run emails.

---

## 1. Run Locally

```bash
## 1. Go into the project folder
cd hireflow

## 2. Create and activate a virtual environment (optional, recommended)
python -m venv .venv
## Windows PowerShell:
.venv\Scripts\Activate.ps1
## macOS / Linux:
source .venv/bin/activate

## 3. Install lightweight dependencies
pip install -r requirements.txt

## 4. Copy env template (optional — sensible defaults work out of the box)
cp .env.example .env

## 5. Start the server
uvicorn app.main:app --reload
```

Open `http://localhost:8000` in your browser.
- Default local login: `admin` / `admin123`
- API docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`
- Click **Load Demo Job & 5 Resumes** on the dashboard for an instant demo!

---

## 2. Run Automated Tests

```bash
pip install pytest httpx
pytest -v
```

---

## 3. Deploy to Render (One-Click Blueprint — No Docker)

This repo already includes [`render.yaml`](./render.yaml) which sets up:
- **1 Web Service** (`hireflow-ai`, Python `3.11.9`, health check `/health`)
- **1 Free PostgreSQL Database** (`hireflow-db`, automatically linked to `DATABASE_URL`)

### Steps
1. Push this `hireflow` folder to a **GitHub repository**.
2. Go to [Render Dashboard](https://dashboard.render.com) -> **New +** -> **Blueprint**.
3. Connect your GitHub repository and select the branch.
4. Render detects `render.yaml` automatically. Fill in the prompted environment variables:
   - `HR_PASSWORD`: choose a strong password for the HR login
   - `BASE_URL`: your Render URL (e.g. `https://hireflow-ai.onrender.com`) — can also be updated after the first deploy
   - `LLM_API_KEY`: *(optional)* Gemini API key; leave blank to use built-in rule-based scoring & templates
   - `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_FROM`: *(optional)* leave blank while `EMAIL_DRY_RUN=true`
5. Click **Apply** and wait for the build to finish.
6. Verify `https://<your-app>.onrender.com/health` returns `{"status":"ok"}`.
7. Log in at `https://<your-app>.onrender.com`, click **Load Demo Job & 5 Resumes**, add/use slots, and click **Run Autopilot**!

> **Note:** Render's free web service sleeps after inactivity and has a temporary disk. Because HireFlow stores resume bytes inside **PostgreSQL** (`resume_file` column) and creates tables automatically on startup, uploaded resumes remain safe across redeploys.

---

## 4. Environment Variables

| Variable | Required | Default | Purpose |
|----------|----------|---------|---------|
| `APP_SECRET` | Yes (auto-generated on Render) | `change-me` | Signs HR login session cookie |
| `HR_USERNAME` | Yes | `admin` | HR login username |
| `HR_PASSWORD` | Yes | `admin123` | HR login password |
| `DATABASE_URL` | Yes (linked on Render) | `sqlite:///./hireflow.db` | SQLite locally, Postgres on Render (`postgres://` auto-converted) |
| `LLM_API_KEY` | Optional | *(empty)* | Gemini API key for relevance rating, questions & email drafts |
| `LLM_MODEL` | Optional | `gemini-2.0-flash` | Gemini model name |
| `SMTP_HOST` | Optional | `smtp.gmail.com` | SMTP server host |
| `SMTP_PORT` | Optional | `587` | SMTP server port (STARTTLS) |
| `SMTP_USER` | Optional | *(empty)* | SMTP login username |
| `SMTP_PASSWORD` | Optional | *(empty)* | SMTP password / Gmail App Password |
| `EMAIL_FROM` | Optional | `SMTP_USER` / `noreply@hireflow.local` | Sender address |
| `EMAIL_DRY_RUN` | Optional | `true` | If `true`, logs emails to DB instead of sending via SMTP |
| `BASE_URL` | Optional | `http://localhost:8000` | Public base URL used in candidate booking links |
