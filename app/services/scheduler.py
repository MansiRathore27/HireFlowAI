## Interview slot creation, safe atomic booking (no double-booking), and .ics file generation.
from datetime import datetime, timezone
from typing import Optional, Tuple

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import Candidate, Slot


def create_slot(db: Session, job_id: int, start_time: datetime, end_time: datetime) -> Slot:
    ## Create and save a new interview slot for a job.
    slot = Slot(job_id=job_id, start_time=start_time, end_time=end_time, is_booked=False)
    db.add(slot)
    db.commit()
    db.refresh(slot)
    return slot


def book_slot(
    db: Session, token: str, slot_id: int
) -> Tuple[bool, str, Optional[Slot], Optional[Candidate]]:
    ## Book a free slot atomically inside a DB transaction so double-booking is impossible (U5).
    candidate = db.query(Candidate).filter(Candidate.booking_token == token).first()
    if not candidate:
        return False, "Invalid booking link.", None, None

    existing_slot = db.query(Slot).filter(Slot.candidate_id == candidate.id).first()
    if existing_slot:
        return False, "You have already booked an interview slot.", existing_slot, candidate

    ## Atomic conditional UPDATE works identically on SQLite and Postgres.
    stmt = (
        update(Slot)
        .where(
            Slot.id == slot_id,
            Slot.job_id == candidate.job_id,
            Slot.is_booked.is_(False),
        )
        .values(is_booked=True, candidate_id=candidate.id)
    )
    result = db.execute(stmt)
    if result.rowcount != 1:
        db.rollback()
        return False, "That slot is no longer available. Please pick another free slot.", None, candidate

    candidate.status = "SCHEDULED"
    db.commit()

    booked_slot = db.query(Slot).filter(Slot.id == slot_id).first()
    db.refresh(candidate)
    return True, "Your interview slot is confirmed!", booked_slot, candidate


def _format_ics_time(dt: datetime) -> str:
    ## Format a datetime into basic UTC iCalendar format (YYYYMMDDTHHMMSSZ).
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _escape_ics(value: str) -> str:
    ## Escape commas, semicolons, and newlines for valid RFC 5545 .ics text.
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def generate_ics(
    title: str,
    start_time: datetime,
    end_time: datetime,
    description: str,
    organizer_email: str,
    attendee_email: str,
) -> str:
    ## Build a simple .ics calendar invite file with no external calendar API needed.
    now_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uid = f"hireflow-{_format_ics_time(start_time)}-{abs(hash(attendee_email or title))}@hireflow"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//HireFlow AI//Interview Scheduler//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:REQUEST",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{now_stamp}",
        f"DTSTART:{_format_ics_time(start_time)}",
        f"DTEND:{_format_ics_time(end_time)}",
        f"SUMMARY:{_escape_ics(title)}",
        f"DESCRIPTION:{_escape_ics(description)}",
        f"ORGANIZER:mailto:{organizer_email or 'noreply@hireflow.local'}",
    ]
    if attendee_email:
        lines.append(f"ATTENDEE:mailto:{attendee_email}")
    lines.extend(["END:VEVENT", "END:VCALENDAR", ""])
    return "\r\n".join(lines)
