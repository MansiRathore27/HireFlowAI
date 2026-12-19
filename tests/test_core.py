## Core unit and end-to-end tests for HireFlow AI (no LLM key or SMTP needed).
import os
import tempfile
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

## Configure safe test env values before importing the FastAPI app.
os.environ["HR_USERNAME"] = "admin"
os.environ["HR_PASSWORD"] = "secret123"
os.environ["EMAIL_DRY_RUN"] = "true"
os.environ["LLM_API_KEY"] = ""
os.environ["APP_SECRET"] = "test-secret"

from app.main import app
from app.models import Base, Candidate, EmailLog, Job, Slot, get_db
from app.services.autopilot import run_autopilot
from app.services.resume import anonymize_text, compute_text_hash, extract_fields, is_duplicate
from app.services.scheduler import book_slot, create_slot, generate_ics
from app.services.scoring import generate_interview_questions, score_candidate


def _make_test_db():
    ## Create an isolated temporary SQLite database for each test run.
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    test_engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    return TestSession, test_engine, path


def _cleanup_db(engine, path):
    engine.dispose()
    if os.path.exists(path):
        os.remove(path)


def test_resume_parsing_and_anonymize():
    ## Verify field extraction (including synonym skills) and bias-blind redaction (U2).
    sample = (
        "Ananya Rao\n"
        "ananya.rao@example.com\n"
        "+91-9876543210\n"
        "B.Tech Computer Science, National University\n"
        "She has 3.5 years of experience with JS, Postgres, Docker, and Python.\n"
        "https://linkedin.com/in/ananyarao\n"
    )
    fields = extract_fields(sample, extra_skills=["javascript", "postgresql"])
    assert fields["name"] == "Ananya Rao"
    assert fields["email"] == "ananya.rao@example.com"
    assert fields["experience_years"] == 3.5
    assert "javascript" in fields["skills"]
    assert "postgresql" in fields["skills"]
    assert "docker" in fields["skills"]

    cleaned = anonymize_text(sample, name="Ananya Rao", email="ananya.rao@example.com", phone="+91-9876543210")
    low = cleaned.lower()
    assert "ananya" not in low
    assert "rao" not in low
    assert "ananya.rao@example.com" not in low
    assert "national university" not in low
    assert "linkedin.com" not in low
    assert " she " not in f" {low} "


def test_scoring_and_gap_questions():
    ## Verify hybrid scoring formula fallback and 5 gap-based questions (U1, U3).
    job = Job(
        title="Python Developer",
        description="API development",
        required_skills="python, fastapi, docker, aws",
        min_experience=2.0,
        cutoff_score=60.0,
        top_n=2,
        bias_blind=True,
    )
    cand = Candidate(
        name="Rahul Das",
        email="rahul@example.com",
        phone="9999999999",
        resume_text="Rahul Das\n3 years experience\nSkills: Python, FastAPI, Git.",
        experience_years=3.0,
    )
    res = score_candidate(cand, job)
    ## Matched 2/4 skills = 50, exp = 100, fallback llm_relevance = 50
    ## final = 0.60*50 + 0.25*100 + 0.15*50 = 62.5
    assert res["score"] == 62.5
    assert set(res["matched_skills"]) == {"python", "fastapi"}
    assert set(res["missing_skills"]) == {"docker", "aws"}
    assert "Matched 2/4 skills" in res["reason"]

    qs = generate_interview_questions(job.title, res["missing_skills"], res["reason"])
    assert len(qs) == 5
    assert any("Docker" in q for q in qs)
    assert any("Aws" in q for q in qs)


def test_duplicate_detection_and_autopilot_idempotency():
    ## Verify duplicate checks and that running Autopilot twice never sends duplicate emails (U4).
    TestSession, test_engine, path = _make_test_db()
    db = TestSession()
    try:
        job = Job(
            title="Backend Engineer",
            required_skills="python, sql, docker",
            min_experience=2.0,
            cutoff_score=50.0,
            top_n=2,
            bias_blind=True,
        )
        db.add(job)
        db.commit()
        db.refresh(job)

        txt1 = "Alice\nalice@example.com\n3 years\nPython SQL Docker"
        c1 = Candidate(
            job_id=job.id,
            name="Alice",
            email="alice@example.com",
            resume_text=txt1,
            text_hash=compute_text_hash(txt1),
            experience_years=3.0,
            status="NEW",
        )
        db.add(c1)
        db.commit()

        assert is_duplicate(db, job.id, "alice@example.com", "different-hash") is True
        assert is_duplicate(db, job.id, "other@example.com", compute_text_hash(txt1)) is True
        assert is_duplicate(db, job.id, "bob@example.com", "unique-hash") is False

        first_run = run_autopilot(db, job)
        assert first_run["scored"] == 1
        assert first_run["shortlisted"] == 1
        assert first_run["invites_sent"] == 1
        assert db.query(EmailLog).count() == 1

        ## Second run must be completely idempotent.
        second_run = run_autopilot(db, job)
        assert second_run["scored"] == 0
        assert second_run["invites_sent"] == 0
        assert second_run["skipped_already_invited"] == 1
        assert db.query(EmailLog).count() == 1
    finally:
        db.close()
        _cleanup_db(test_engine, path)


def test_atomic_slot_booking_and_ics():
    ## Verify double-booking is blocked and .ics calendar output is valid (U5).
    TestSession, test_engine, path = _make_test_db()
    db = TestSession()
    try:
        job = Job(title="QA Engineer", required_skills="python", min_experience=1.0)
        db.add(job)
        db.commit()
        db.refresh(job)

        c1 = Candidate(job_id=job.id, name="One", email="one@example.com", booking_token="tok-1", status="SHORTLISTED")
        c2 = Candidate(job_id=job.id, name="Two", email="two@example.com", booking_token="tok-2", status="SHORTLISTED")
        db.add_all([c1, c2])
        db.commit()

        start = datetime(2026, 5, 1, 10, 0)
        slot = create_slot(db, job.id, start, start + timedelta(minutes=30))

        ok1, _, booked1, _ = book_slot(db, "tok-1", slot.id)
        assert ok1 is True
        assert booked1.is_booked is True

        ## Second candidate trying the same slot must be blocked.
        ok2, _, _, _ = book_slot(db, "tok-2", slot.id)
        assert ok2 is False

        ics = generate_ics("Interview: QA", start, start + timedelta(minutes=30), "Desc", "hr@co.com", "one@example.com")
        assert "BEGIN:VCALENDAR" in ics
        assert "BEGIN:VEVENT" in ics
        assert "SUMMARY:Interview: QA" in ics
    finally:
        db.close()
        _cleanup_db(test_engine, path)


def test_end_to_end_http_flow():
    ## Smoke test the full HTTP workflow: health, auth, seed, autopilot, book, scorecard, resume download.
    TestSession, test_engine, path = _make_test_db()

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)

        assert client.get("/health").json() == {"status": "ok"}

        ## Unauthenticated access redirects to login.
        unauth = client.get("/", follow_redirects=False)
        assert unauth.status_code == 303
        assert "/login" in unauth.headers["location"]

        ## Sign in.
        login = client.post("/login", data={"username": "admin", "password": "secret123"}, follow_redirects=False)
        assert login.status_code == 303

        ## Load demo seed data.
        seed = client.post("/seed", follow_redirects=False)
        assert seed.status_code == 303
        job_url = seed.headers["location"].split("?")[0]
        assert job_url.startswith("/jobs/")

        ## Trigger Autopilot twice to verify idempotency via HTTP.
        client.post(f"{job_url}/autopilot", follow_redirects=True)
        client.post(f"{job_url}/autopilot", follow_redirects=True)

        db = TestSession()
        try:
            job_id = int(job_url.split("/")[-1])
            shortlisted = db.query(Candidate).filter(Candidate.job_id == job_id, Candidate.status == "SHORTLISTED").all()
            assert len(shortlisted) >= 1
            cand = shortlisted[0]
            slot = db.query(Slot).filter(Slot.job_id == job_id, Slot.is_booked.is_(False)).first()
            token = cand.booking_token
            cand_id = cand.id
            slot_id = slot.id
            ## Invites should equal shortlisted count (no duplicates from 2nd click).
            assert db.query(EmailLog).count() == len(shortlisted)
        finally:
            db.close()

        ## Resume bytes are served straight from DB.
        resume_resp = client.get(f"/candidates/{cand_id}/resume")
        assert resume_resp.status_code == 200
        assert len(resume_resp.content) > 20

        ## Public candidate booking link works without login.
        public_client = TestClient(app)
        assert public_client.get(f"/book/{token}").status_code == 200
        book_resp = public_client.post(f"/book/{token}", data={"slot_id": str(slot_id)}, follow_redirects=True)
        assert book_resp.status_code == 200
        ics_resp = public_client.get(f"/book/{token}/ics")
        assert ics_resp.status_code == 200
        assert "BEGIN:VCALENDAR" in ics_resp.text

        ## Submit interview scorecard and mark Selected.
        result_resp = client.post(
            f"/candidates/{cand_id}/result",
            data={"rating": "5", "comments": "Strong backend skills", "decision": "SELECTED"},
            follow_redirects=True,
        )
        assert result_resp.status_code == 200
        assert "SELECTED" in result_resp.text
        assert client.get("/").status_code == 200
    finally:
        app.dependency_overrides.clear()
        _cleanup_db(test_engine, path)
