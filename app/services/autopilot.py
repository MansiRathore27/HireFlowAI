## Autopilot orchestrator: scores new resumes, shortlists, creates links, and sends invites (U4).
import json
import secrets
from typing import Dict

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Candidate, Job
from app.services.mailer import send_invite_email
from app.services.scoring import generate_interview_questions, score_candidate


def run_autopilot(db: Session, job: Job) -> Dict[str, int]:
    ## Run the full screening-to-invite pipeline idempotently (safe to click twice).
    summary = {
        "scored": 0,
        "shortlisted": 0,
        "rejected_screening": 0,
        "invites_sent": 0,
        "skipped_already_invited": 0,
    }

    ## Step 1: Score every candidate in this job with status NEW.
    new_candidates = (
        db.query(Candidate)
        .filter(Candidate.job_id == job.id, Candidate.status == "NEW")
        .order_by(Candidate.id.asc())
        .all()
    )
    for cand in new_candidates:
        result = score_candidate(cand, job)
        cand.score = result["score"]
        cand.matched_skills = ", ".join(result["matched_skills"])
        cand.missing_skills = ", ".join(result["missing_skills"])
        cand.reason = result["reason"]
        cand.status = "SCORED"
        summary["scored"] += 1

    db.flush()

    ## Step 2: Shortlist top-N candidates above cutoff among SCORED candidates.
    already_shortlisted_count = (
        db.query(Candidate)
        .filter(
            Candidate.job_id == job.id,
            Candidate.status.in_(
                ["SHORTLISTED", "SCHEDULED", "INTERVIEWED", "SELECTED", "ON_HOLD"]
            ),
        )
        .count()
    )
    remaining_slots = max(0, int(job.top_n or 0) - already_shortlisted_count)

    scored_candidates = (
        db.query(Candidate)
        .filter(Candidate.job_id == job.id, Candidate.status == "SCORED")
        .order_by(Candidate.score.desc(), Candidate.id.asc())
        .all()
    )
    for cand in scored_candidates:
        if (cand.score or 0.0) >= float(job.cutoff_score or 0.0) and remaining_slots > 0:
            cand.status = "SHORTLISTED"
            remaining_slots -= 1
            summary["shortlisted"] += 1
        else:
            cand.status = "REJECTED_SCREENING"
            summary["rejected_screening"] += 1

    db.flush()

    ## Step 3: For each shortlisted candidate, generate token + questions + send invite once.
    shortlisted = (
        db.query(Candidate)
        .filter(Candidate.job_id == job.id, Candidate.status == "SHORTLISTED")
        .order_by(Candidate.id.asc())
        .all()
    )
    for cand in shortlisted:
        if not cand.booking_token:
            cand.booking_token = secrets.token_urlsafe(16)

        ## Generate gap-based interview questions if not already saved.
        try:
            existing_qs = json.loads(cand.questions or "[]")
        except json.JSONDecodeError:
            existing_qs = []

        if not existing_qs:
            missing_list = [s.strip() for s in (cand.missing_skills or "").split(",") if s.strip()]
            qs = generate_interview_questions(job.title, missing_list, cand.reason or "")
            cand.questions = json.dumps(qs)

        if cand.invite_sent:
            summary["skipped_already_invited"] += 1
            continue

        booking_url = f"{settings.BASE_URL}/book/{cand.booking_token}"
        send_invite_email(db, cand, job, booking_url)
        cand.invite_sent = True
        summary["invites_sent"] += 1

    db.commit()
    return summary
