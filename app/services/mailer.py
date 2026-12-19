## Email sending service with safe SMTP handling, .ics attachment support, and dry-run logging.
import smtplib
from email.message import EmailMessage
from typing import Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Candidate, EmailLog, Job, Slot
from app.services.llm import call_llm


def send_email(
    db: Session,
    to_email: str,
    subject: str,
    body: str,
    attachment_name: Optional[str] = None,
    attachment_content: Optional[str] = None,
) -> EmailLog:
    ## Send an email via SMTP, or log it safely to EmailLog when EMAIL_DRY_RUN=true or SMTP is missing.
    recipient = (to_email or "").strip() or "no-email@hireflow.local"
    has_attachment = bool(attachment_name and attachment_content)
    smtp_ready = bool(settings.SMTP_USER and settings.SMTP_PASSWORD)

    if settings.EMAIL_DRY_RUN or not smtp_ready or not (to_email or "").strip():
        log = EmailLog(
            to_email=recipient,
            subject=subject,
            body=body,
            status="dry_run",
            has_attachment=has_attachment,
        )
        db.add(log)
        db.commit()
        db.refresh(log)
        return log

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.EMAIL_FROM
    msg["To"] = recipient
    msg.set_content(body)

    if has_attachment:
        msg.add_attachment(
            attachment_content.encode("utf-8"),
            maintype="text",
            subtype="calendar",
            filename=attachment_name,
        )

    status = "sent"
    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
    except Exception as exc:
        ## Never crash the request if SMTP rejects or times out.
        status = "failed"
        body = f"{body}\n\n[SMTP error: {exc}]"

    log = EmailLog(
        to_email=recipient,
        subject=subject,
        body=body,
        status=status,
        has_attachment=has_attachment,
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


def send_invite_email(db: Session, candidate: Candidate, job: Job, booking_url: str) -> EmailLog:
    ## Send the interview self-scheduling invite email containing the unique booking link.
    subject = f"Interview Invitation: {job.title} — HireFlow AI"
    body = (
        f"Hi {candidate.name},\n\n"
        f"Congratulations! You have been shortlisted for the {job.title} role.\n"
        f"Please pick your preferred interview slot using the personal link below:\n\n"
        f"{booking_url}\n\n"
        f"Best regards,\nHireFlow AI Recruiting Team"
    )
    return send_email(db, candidate.email, subject, body)


def send_booking_confirmation_email(
    db: Session, candidate: Candidate, job: Job, slot: Slot, ics_text: str
) -> EmailLog:
    ## Confirm the booked slot and attach the generated .ics calendar invite file.
    time_label = slot.start_time.strftime("%Y-%m-%d %H:%M")
    end_label = slot.end_time.strftime("%H:%M")
    subject = f"Interview Confirmed: {job.title} ({time_label} UTC)"
    body = (
        f"Hi {candidate.name},\n\n"
        f"Your interview for {job.title} is confirmed for {time_label} - {end_label} UTC.\n"
        f"A calendar file (interview.ics) is attached to this email so you can add it to your calendar.\n\n"
        f"Best regards,\nHireFlow AI Recruiting Team"
    )
    return send_email(
        db,
        candidate.email,
        subject,
        body,
        attachment_name="interview.ics",
        attachment_content=ics_text,
    )


def send_final_decision_email(
    db: Session, candidate: Candidate, job: Job, decision: str, comments: str = ""
) -> EmailLog:
    ## Draft an offer, hold, or rejection email with LLM, falling back to a polite template.
    decision_upper = decision.upper()
    if decision_upper == "SELECTED":
        subject = f"Offer Update: {job.title} — Welcome aboard!"
        fallback_body = (
            f"Hi {candidate.name},\n\n"
            f"We are delighted to share that you have been selected for the {job.title} position! "
            f"Our HR team will follow up shortly with your formal offer letter and onboarding details.\n\n"
            f"Congratulations and welcome to the team!\nHireFlow AI Recruiting Team"
        )
    elif decision_upper == "ON_HOLD":
        subject = f"Application Status Update: {job.title}"
        fallback_body = (
            f"Hi {candidate.name},\n\n"
            f"Thank you for interviewing for the {job.title} role. Your application is currently on hold "
            f"while we complete our remaining interviews. We will update you soon.\n\n"
            f"Best regards,\nHireFlow AI Recruiting Team"
        )
    else:
        subject = f"Application Update: {job.title}"
        fallback_body = (
            f"Hi {candidate.name},\n\n"
            f"Thank you for taking the time to interview for the {job.title} position. "
            f"After careful review, we will not be moving forward with your application at this time. "
            f"We appreciate your interest and wish you every success ahead.\n\n"
            f"Warm regards,\nHireFlow AI Recruiting Team"
        )

    prompt = (
        f"Write a short, warm, professional plain-text HR email body (no subject line) "
        f"for candidate {candidate.name} regarding the {job.title} role.\n"
        f"Final Decision: {decision_upper}\n"
        f"Internal Context (do not reveal harshly): {comments or 'Good interview process.'}\n"
        "Keep it under 120 words and sign off as 'HireFlow AI Recruiting Team'."
    )
    body = call_llm(prompt) or fallback_body
    return send_email(db, candidate.email, subject, body)
