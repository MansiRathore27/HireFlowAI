## FastAPI application defining all HireFlow AI routes (HR pages, APIs, and public booking link).
import io
import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote_plus

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.models import Candidate, EmailLog, Interview, Job, Slot, get_db, init_db, utc_now
from app.services.autopilot import run_autopilot
from app.services.mailer import send_booking_confirmation_email, send_final_decision_email
from app.services.resume import (
    anonymize_text,
    compute_text_hash,
    display_name,
    extract_fields,
    extract_text,
    is_duplicate,
    parse_skill_list,
)
from app.services.scheduler import book_slot, create_slot, generate_ics
from app.services.scoring import generate_interview_questions


@asynccontextmanager
async def lifespan(app: FastAPI):
    ## Create database tables automatically when the server starts (works on SQLite & Postgres).
    init_db()
    yield


app = FastAPI(title="HireFlow AI", lifespan=lifespan)

## Signed cookie session middleware powered by itsdangerous.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.APP_SECRET,
    session_cookie="hireflow_session",
    same_site="lax",
)

templates_dir = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(templates_dir))


def is_logged_in(request: Request) -> bool:
    ## Check whether the current browser session belongs to the HR user.
    return request.session.get("hr_user") == settings.HR_USERNAME


def redirect_with_msg(url: str, msg: str, kind: str = "success") -> RedirectResponse:
    ## Helper to redirect with a short banner message shown at the top of the next page.
    sep = "&" if "?" in url else "?"
    return RedirectResponse(
        url=f"{url}{sep}msg={quote_plus(msg)}&kind={quote_plus(kind)}",
        status_code=303,
    )


def status_badge_class(status: str) -> str:
    ## Map candidate status values to Bootstrap badge colors for clean UI display.
    mapping = {
        "NEW": "secondary",
        "SCORED": "info",
        "SHORTLISTED": "primary",
        "SCHEDULED": "warning text-dark",
        "INTERVIEWED": "info",
        "SELECTED": "success",
        "ON_HOLD": "warning text-dark",
        "REJECTED": "danger",
        "REJECTED_SCREENING": "danger",
        "DUPLICATE": "dark",
    }
    return mapping.get(status, "secondary")


def compute_funnel(db: Session, job_id: Optional[int] = None) -> dict:
    ## Count candidates across each stage: Applied -> Shortlisted -> Scheduled -> Interviewed -> Selected.
    query = db.query(Candidate)
    if job_id is not None:
        query = query.filter(Candidate.job_id == job_id)
    candidates = query.all()

    applied = sum(1 for c in candidates if c.status != "DUPLICATE")
    shortlisted = sum(
        1
        for c in candidates
        if c.status in {"SHORTLISTED", "SCHEDULED", "INTERVIEWED", "SELECTED", "ON_HOLD", "REJECTED"}
    )
    scheduled = sum(
        1
        for c in candidates
        if c.status in {"SCHEDULED", "INTERVIEWED", "SELECTED", "ON_HOLD", "REJECTED"}
    )
    interviewed = sum(
        1 for c in candidates if c.status in {"INTERVIEWED", "SELECTED", "ON_HOLD", "REJECTED"}
    )
    selected = sum(1 for c in candidates if c.status == "SELECTED")

    return {
        "applied": applied,
        "shortlisted": shortlisted,
        "scheduled": scheduled,
        "interviewed": interviewed,
        "selected": selected,
    }


def base_context(request: Request, **extra) -> dict:
    ## Shared template context injected into every page.
    ctx = {
        "request": request,
        "logged_in": is_logged_in(request),
        "hr_user": request.session.get("hr_user"),
        "msg": request.query_params.get("msg", ""),
        "kind": request.query_params.get("kind", "success"),
        "llm_live": bool(settings.LLM_API_KEY),
        "email_dry_run": settings.EMAIL_DRY_RUN or not (settings.SMTP_USER and settings.SMTP_PASSWORD),
        "base_url": settings.BASE_URL,
        "badge_class": status_badge_class,
        "display_name": display_name,
    }
    ctx.update(extra)
    return ctx


## ----------------------------- Public Health Check -----------------------------


@app.get("/health")
def health_check():
    ## Lightweight endpoint used by Render to verify the service is healthy.
    return {"status": "ok"}


## ----------------------------- Authentication Routes -----------------------------


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    ## Show the HR login page (or bounce straight to dashboard if already signed in).
    if is_logged_in(request):
        return RedirectResponse(url="/", status_code=303)
    return templates.TemplateResponse(request, "login.html", base_context(request))


@app.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    ## Validate credentials against env vars using constant-time comparison.
    user_ok = secrets.compare_digest(username.strip(), settings.HR_USERNAME)
    pass_ok = secrets.compare_digest(password, settings.HR_PASSWORD)
    if user_ok and pass_ok:
        request.session["hr_user"] = settings.HR_USERNAME
        return redirect_with_msg("/", "Welcome back to HireFlow AI.")
    return redirect_with_msg("/login", "Invalid username or password.", kind="danger")


@app.post("/logout")
def logout(request: Request):
    ## Clear the HR session cookie and redirect to the login page.
    request.session.clear()
    return redirect_with_msg("/login", "You have been logged out.", kind="info")


## ----------------------------- Dashboard & Job Routes -----------------------------


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    ## Show recruitment funnel counts, all jobs, create-job form, and recent email logs.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    jobs = db.query(Job).order_by(Job.created_at.desc()).all()
    funnel = compute_funnel(db)
    email_logs = db.query(EmailLog).order_by(EmailLog.created_at.desc()).limit(25).all()

    job_stats = []
    for job in jobs:
        total = db.query(Candidate).filter(Candidate.job_id == job.id).count()
        shortlisted_count = (
            db.query(Candidate)
            .filter(
                Candidate.job_id == job.id,
                Candidate.status.in_(["SHORTLISTED", "SCHEDULED", "INTERVIEWED", "SELECTED"]),
            )
            .count()
        )
        job_stats.append({"job": job, "total": total, "shortlisted": shortlisted_count})

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        base_context(request, funnel=funnel, job_stats=job_stats, email_logs=email_logs),
    )


@app.post("/jobs")
def create_job(
    request: Request,
    title: str = Form(...),
    description: str = Form(""),
    required_skills: str = Form(""),
    min_experience: float = Form(0.0),
    cutoff_score: float = Form(60.0),
    top_n: int = Form(5),
    bias_blind: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    ## Create a new open role with scoring settings and optional bias-blind mode.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    job = Job(
        title=title.strip(),
        description=description.strip(),
        required_skills=required_skills.strip(),
        min_experience=max(0.0, float(min_experience)),
        cutoff_score=max(0.0, min(100.0, float(cutoff_score))),
        top_n=max(1, int(top_n)),
        bias_blind=bool(bias_blind),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return redirect_with_msg(f"/jobs/{job.id}", f"Job '{job.title}' created!")


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(job_id: int, request: Request, db: Session = Depends(get_db)):
    ## Show job details, uploaded candidates table, interview slots, and Autopilot button.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    candidates = (
        db.query(Candidate)
        .filter(Candidate.job_id == job.id)
        .order_by(Candidate.score.desc().nullslast(), Candidate.id.asc())
        .all()
    )
    slots = (
        db.query(Slot)
        .filter(Slot.job_id == job.id)
        .order_by(Slot.start_time.asc())
        .all()
    )
    funnel = compute_funnel(db, job_id=job.id)
    new_count = sum(1 for c in candidates if c.status == "NEW")

    ## Use request base URL for accurate booking links in local and Render environments.
    active_base = settings.BASE_URL
    if "localhost" in active_base and request.base_url.hostname not in {"localhost", "127.0.0.1"}:
        active_base = str(request.base_url).rstrip("/")

    return templates.TemplateResponse(
        request,
        "job_detail.html",
        base_context(
            request,
            job=job,
            candidates=candidates,
            slots=slots,
            funnel=funnel,
            new_count=new_count,
            active_base=active_base,
        ),
    )


## ----------------------------- Resume Upload & Autopilot -----------------------------


@app.post("/jobs/{job_id}/upload")
async def upload_resumes(
    job_id: int,
    request: Request,
    files: List[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    ## Handle bulk PDF/DOCX/TXT upload, parse fields, save file bytes in DB, and detect duplicates.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    extra_skills = parse_skill_list(job.required_skills)
    added = 0
    duplicates = 0
    empty_files = 0

    for upload in files:
        if not upload.filename:
            continue
        file_bytes = await upload.read()
        if not file_bytes:
            empty_files += 1
            continue

        text = extract_text(file_bytes, upload.filename)
        text_hash = compute_text_hash(text)
        parsed = extract_fields(text, extra_skills=extra_skills)
        dup = is_duplicate(db, job.id, parsed["email"], text_hash)

        candidate = Candidate(
            job_id=job.id,
            name=parsed["name"],
            email=parsed["email"],
            phone=parsed["phone"],
            resume_file=file_bytes,
            resume_filename=upload.filename,
            resume_text=text,
            text_hash=text_hash,
            skills=", ".join(parsed["skills"]),
            experience_years=parsed["experience_years"],
            education=parsed["education"],
            status="DUPLICATE" if dup else "NEW",
            reason="Duplicate email or identical resume text detected for this job." if dup else "",
        )
        db.add(candidate)
        db.flush()

        if dup:
            duplicates += 1
        else:
            added += 1

    db.commit()
    summary = f"Uploaded {added} new resume(s)."
    if duplicates:
        summary += f" {duplicates} marked as DUPLICATE."
    if empty_files:
        summary += f" Skipped {empty_files} empty file(s)."
    return redirect_with_msg(f"/jobs/{job.id}", summary)


@app.post("/jobs/{job_id}/autopilot")
def trigger_autopilot(job_id: int, request: Request, db: Session = Depends(get_db)):
    ## Run Autopilot pipeline: score NEW -> shortlist top-N -> generate questions -> send invites.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    summary = run_autopilot(db, job)
    msg = (
        f"Autopilot finished: scored {summary['scored']}, "
        f"shortlisted {summary['shortlisted']}, "
        f"screened out {summary['rejected_screening']}, "
        f"invites sent {summary['invites_sent']}"
    )
    if summary["skipped_already_invited"]:
        msg += f" ({summary['skipped_already_invited']} already invited — skipped safely)"
    return redirect_with_msg(f"/jobs/{job.id}", msg)


@app.post("/jobs/{job_id}/slots")
def add_slot(
    job_id: int,
    request: Request,
    start_time: str = Form(...),
    duration_minutes: int = Form(30),
    db: Session = Depends(get_db),
):
    ## Add an interview time slot for candidates to pick on their self-scheduling page.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    try:
        start_dt = datetime.fromisoformat(start_time)
    except ValueError:
        return redirect_with_msg(f"/jobs/{job.id}", "Please enter a valid date and time.", kind="danger")

    duration = max(15, min(240, int(duration_minutes)))
    end_dt = start_dt + timedelta(minutes=duration)
    create_slot(db, job.id, start_dt, end_dt)
    return redirect_with_msg(f"/jobs/{job.id}", "Interview slot added.")


## ----------------------------- Candidate Routes -----------------------------


@app.get("/candidates/{candidate_id}", response_class=HTMLResponse)
def candidate_detail(candidate_id: int, request: Request, db: Session = Depends(get_db)):
    ## Show explainable score (U1), anonymized text (U2), 5 questions (U3), and scorecard form.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    cand = db.query(Candidate).filter(Candidate.id == candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")

    job = cand.job
    try:
        questions = json.loads(cand.questions or "[]")
    except json.JSONDecodeError:
        questions = []

    matched = [s.strip() for s in (cand.matched_skills or "").split(",") if s.strip()]
    missing = [s.strip() for s in (cand.missing_skills or "").split(",") if s.strip()]
    parsed_skills = [s.strip() for s in (cand.skills or "").split(",") if s.strip()]

    redacted_text = anonymize_text(
        cand.resume_text or "",
        name=cand.name or "",
        email=cand.email or "",
        phone=cand.phone or "",
    )
    interviews = (
        db.query(Interview)
        .filter(Interview.candidate_id == cand.id)
        .order_by(Interview.created_at.desc())
        .all()
    )
    email_logs = (
        db.query(EmailLog)
        .filter(EmailLog.to_email == (cand.email or "no-email@hireflow.local"))
        .order_by(EmailLog.created_at.desc())
        .all()
    )

    active_base = settings.BASE_URL
    if "localhost" in active_base and request.base_url.hostname not in {"localhost", "127.0.0.1"}:
        active_base = str(request.base_url).rstrip("/")

    return templates.TemplateResponse(
        request,
        "candidate.html",
        base_context(
            request,
            candidate=cand,
            job=job,
            questions=questions,
            matched=matched,
            missing=missing,
            parsed_skills=parsed_skills,
            redacted_text=redacted_text,
            interviews=interviews,
            email_logs=email_logs,
            active_base=active_base,
        ),
    )


@app.get("/candidates/{candidate_id}/resume")
def download_resume(candidate_id: int, request: Request, db: Session = Depends(get_db)):
    ## Serve the stored resume bytes straight from the database (persists across Render redeploys).
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    cand = db.query(Candidate).filter(Candidate.id == candidate_id).first()
    if not cand or not cand.resume_file:
        raise HTTPException(status_code=404, detail="Resume file not found")

    filename = cand.resume_filename or f"resume_{cand.id}.txt"
    media_type = "application/octet-stream"
    if filename.lower().endswith(".pdf"):
        media_type = "application/pdf"
    elif filename.lower().endswith(".docx"):
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif filename.lower().endswith(".txt"):
        media_type = "text/plain"

    return StreamingResponse(
        io.BytesIO(cand.resume_file),
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@app.post("/candidates/{candidate_id}/override")
def override_candidate(
    candidate_id: int,
    request: Request,
    action: str = Form(...),
    db: Session = Depends(get_db),
):
    ## Let HR manually shortlist or reject a candidate at any time.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    cand = db.query(Candidate).filter(Candidate.id == candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")

    if action == "shortlist":
        cand.status = "SHORTLISTED"
        if not cand.booking_token:
            cand.booking_token = secrets.token_urlsafe(16)
        try:
            existing_qs = json.loads(cand.questions or "[]")
        except json.JSONDecodeError:
            existing_qs = []
        if not existing_qs:
            missing_list = [s.strip() for s in (cand.missing_skills or "").split(",") if s.strip()]
            cand.questions = json.dumps(
                generate_interview_questions(cand.job.title, missing_list, cand.reason or "")
            )
        msg = "Candidate manually shortlisted."
    elif action == "reject":
        cand.status = "REJECTED"
        msg = "Candidate manually rejected."
    else:
        return redirect_with_msg(f"/jobs/{cand.job_id}", "Unknown override action.", kind="danger")

    db.commit()
    referer = request.headers.get("referer", "")
    target = f"/candidates/{cand.id}" if f"/candidates/{cand.id}" in referer else f"/jobs/{cand.job_id}"
    return redirect_with_msg(target, msg)


@app.post("/candidates/{candidate_id}/result")
def submit_interview_result(
    candidate_id: int,
    request: Request,
    rating: int = Form(...),
    comments: str = Form(""),
    decision: str = Form(...),
    db: Session = Depends(get_db),
):
    ## Save the interview scorecard, update final status, and trigger the offer/rejection/hold email.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    cand = db.query(Candidate).filter(Candidate.id == candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")

    clean_decision = decision.strip().upper()
    if clean_decision not in {"SELECTED", "ON_HOLD", "REJECTED"}:
        return redirect_with_msg(f"/candidates/{cand.id}", "Invalid decision selected.", kind="danger")

    interview = Interview(
        candidate_id=cand.id,
        rating=max(1, min(5, int(rating))),
        comments=comments.strip(),
        decision=clean_decision,
    )
    db.add(interview)
    cand.status = clean_decision
    db.commit()

    ## Trigger final decision email (LLM drafted with safe template fallback).
    send_final_decision_email(db, cand, cand.job, clean_decision, comments.strip())
    cand.final_email_sent = True
    db.commit()

    return redirect_with_msg(
        f"/candidates/{cand.id}",
        f"Scorecard saved ({clean_decision}). Decision email logged/sent!",
    )


## ----------------------------- Public Self-Scheduling Routes (U5) -----------------------------


@app.get("/book/{token}", response_class=HTMLResponse)
def book_slot_page(token: str, request: Request, db: Session = Depends(get_db)):
    ## Public page (no login) where a shortlisted candidate picks a free interview slot.
    cand = db.query(Candidate).filter(Candidate.booking_token == token).first()
    if not cand:
        return templates.TemplateResponse(
            request,
            "book_slot.html",
            base_context(request, error="This booking link is invalid or has expired."),
            status_code=404,
        )

    existing_slot = db.query(Slot).filter(Slot.candidate_id == cand.id).first()
    free_slots = (
        db.query(Slot)
        .filter(Slot.job_id == cand.job_id, Slot.is_booked.is_(False))
        .order_by(Slot.start_time.asc())
        .all()
    )
    return templates.TemplateResponse(
        request,
        "book_slot.html",
        base_context(
            request,
            candidate=cand,
            job=cand.job,
            existing_slot=existing_slot,
            free_slots=free_slots,
            token=token,
        ),
    )


@app.post("/book/{token}")
def book_slot_submit(
    token: str,
    request: Request,
    slot_id: int = Form(...),
    db: Session = Depends(get_db),
):
    ## Atomically lock the chosen slot and email confirmation with an .ics calendar attachment.
    ok, message, booked_slot, cand = book_slot(db, token, slot_id)
    if not ok:
        return redirect_with_msg(f"/book/{token}", message, kind="danger")

    ics_text = generate_ics(
        title=f"Interview: {cand.job.title}",
        start_time=booked_slot.start_time,
        end_time=booked_slot.end_time,
        description=f"Interview with HireFlow AI team for {cand.job.title}.",
        organizer_email=settings.EMAIL_FROM,
        attendee_email=cand.email,
    )
    send_booking_confirmation_email(db, cand, cand.job, booked_slot, ics_text)
    return redirect_with_msg(f"/book/{token}", message, kind="success")


@app.get("/book/{token}/ics")
def download_ics(token: str, db: Session = Depends(get_db)):
    ## Public download endpoint for the candidate's .ics calendar invite file.
    cand = db.query(Candidate).filter(Candidate.booking_token == token).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Invalid booking link")

    slot = db.query(Slot).filter(Slot.candidate_id == cand.id).first()
    if not slot:
        raise HTTPException(status_code=404, detail="No booked slot found")

    ics_text = generate_ics(
        title=f"Interview: {cand.job.title}",
        start_time=slot.start_time,
        end_time=slot.end_time,
        description=f"Interview with HireFlow AI team for {cand.job.title}.",
        organizer_email=settings.EMAIL_FROM,
        attendee_email=cand.email,
    )
    return Response(
        content=ics_text,
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="interview.ics"'},
    )


## ----------------------------- Demo Seed Route -----------------------------


@app.post("/seed")
def seed_demo_data(request: Request, db: Session = Depends(get_db)):
    ## Load 1 demo job (bias-blind ON), 3 interview slots, and 5 sample resumes for instant demo.
    if not is_logged_in(request):
        return RedirectResponse(url="/login", status_code=303)

    demo_title = "Backend Python Developer (Demo)"
    existing = db.query(Job).filter(Job.title == demo_title).first()
    if existing:
        return redirect_with_msg(
            f"/jobs/{existing.id}",
            "Demo job already exists — click Autopilot to run screening!",
            kind="info",
        )

    job = Job(
        title=demo_title,
        description=(
            "Build reliable REST APIs using Python, FastAPI, PostgreSQL, and Docker. "
            "Experience deploying cloud apps on AWS with CI/CD pipelines is a big plus."
        ),
        required_skills="python, fastapi, postgresql, docker, aws, rest",
        min_experience=2.0,
        cutoff_score=60.0,
        top_n=3,
        bias_blind=True,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    ## Create 3 upcoming interview slots starting tomorrow.
    base_time = (utc_now() + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    for offset_hours in (0, 2, 4):
        start_dt = base_time + timedelta(hours=offset_hours)
        create_slot(db, job.id, start_dt, start_dt + timedelta(minutes=30))

    sample_resumes = [
        (
            "aarav_sharma.txt",
            "Aarav Sharma\naarav.sharma@example.com\n+91-9876543210\n"
            "B.Tech Computer Science, National Institute of Technology\n"
            "Summary: Backend engineer with 3 years of experience building scalable REST APIs.\n"
            "Skills: Python, FastAPI, PostgreSQL, Docker, AWS, Git, Pytest.\n"
            "He led the deployment pipeline and improved API latency by 40%.\n",
        ),
        (
            "priya_nair.txt",
            "Priya Nair\npriya.nair@example.com\n+91-9811122233\n"
            "M.Tech Software Systems, Anna University\n"
            "Summary: Python developer with 2.5 years of experience in microservices.\n"
            "Skills: Python, FastAPI, Postgres, REST API, Docker, Linux, CI/CD.\n"
            "She designed automated tests and backend services for an e-commerce app.\n",
        ),
        (
            "rohan_verma.txt",
            "Rohan Verma\nrohan.verma@example.com\n+91-9900112233\n"
            "B.E. Information Technology, Delhi Technological University\n"
            "Summary: Full-stack developer with 2 years of experience.\n"
            "Skills: Python, Flask, PostgreSQL, REST, React, JavaScript, SQL.\n"
            "Mr. Verma built customer dashboards and internal APIs.\n",
        ),
        (
            "meera_patel.txt",
            "Meera Patel\nmeera.patel@example.com\n+91-9700998877\n"
            "BCA, Gujarat University\n"
            "Summary: Junior developer with 1 year of experience in frontend web apps.\n"
            "Skills: HTML, CSS, JavaScript, React, Python, Git.\n"
            "Ms. Patel enjoys designing responsive landing pages.\n",
        ),
        (
            "kabir_joshi.txt",
            "Kabir Joshi\nkabir.joshi@example.com\n+91-9654321098\n"
            "MBA Marketing, Mumbai University\n"
            "Summary: Business analyst with 4 years of experience in sales reporting.\n"
            "Skills: Excel, Power BI, Tableau, Communication, Agile.\n"
            "He worked closely with regional sales teams.\n",
        ),
    ]

    extra_skills = parse_skill_list(job.required_skills)
    for filename, content in sample_resumes:
        file_bytes = content.encode("utf-8")
        parsed = extract_fields(content, extra_skills=extra_skills)
        cand = Candidate(
            job_id=job.id,
            name=parsed["name"],
            email=parsed["email"],
            phone=parsed["phone"],
            resume_file=file_bytes,
            resume_filename=filename,
            resume_text=content,
            text_hash=compute_text_hash(content),
            skills=", ".join(parsed["skills"]),
            experience_years=parsed["experience_years"],
            education=parsed["education"],
            status="NEW",
        )
        db.add(cand)

    db.commit()
    return redirect_with_msg(
        f"/jobs/{job.id}",
        "Loaded 1 demo job (Bias-blind ON), 3 slots, and 5 sample resumes. Click Autopilot!",
    )
