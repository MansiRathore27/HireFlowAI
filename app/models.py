## Database connection setup and SQLAlchemy table definitions.
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from app.config import settings


def utc_now() -> datetime:
    ## Return current UTC time as a naive datetime so SQLite and Postgres behave identically.
    return datetime.now(timezone.utc).replace(tzinfo=None)


## SQLite needs check_same_thread=False for FastAPI; Postgres benefits from pool_pre_ping.
if settings.DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        settings.DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
else:
    engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Job(Base):
    ## Represents an open role created by HR.
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, default="")
    required_skills = Column(Text, default="")
    min_experience = Column(Float, default=0.0)
    cutoff_score = Column(Float, default=60.0)
    top_n = Column(Integer, default=5)
    bias_blind = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)

    candidates = relationship("Candidate", back_populates="job", cascade="all, delete-orphan")
    slots = relationship("Slot", back_populates="job", cascade="all, delete-orphan")


class Candidate(Base):
    ## Stores each uploaded resume (bytes + parsed text), score, questions, and pipeline status.
    __tablename__ = "candidates"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False, index=True)
    name = Column(String(200), default="Unknown Candidate")
    email = Column(String(200), default="")
    phone = Column(String(50), default="")
    ## Save raw resume bytes in DB because Render disk is temporary across redeploys.
    resume_file = Column(LargeBinary, nullable=True)
    resume_filename = Column(String(255), default="")
    resume_text = Column(Text, default="")
    text_hash = Column(String(64), default="", index=True)
    skills = Column(Text, default="")
    experience_years = Column(Float, default=0.0)
    education = Column(String(255), default="")
    score = Column(Float, nullable=True)
    matched_skills = Column(Text, default="")
    missing_skills = Column(Text, default="")
    reason = Column(Text, default="")
    questions = Column(Text, default="[]")
    status = Column(String(40), default="NEW", index=True)
    booking_token = Column(String(64), nullable=True, unique=True, index=True)
    ## Flags make autopilot and decision emails safe to re-run without duplicates.
    invite_sent = Column(Boolean, default=False)
    final_email_sent = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)

    job = relationship("Job", back_populates="candidates")
    interviews = relationship("Interview", back_populates="candidate", cascade="all, delete-orphan")
    slot = relationship("Slot", back_populates="candidate", uselist=False)


class Slot(Base):
    ## An interview time slot created by HR for a specific job.
    __tablename__ = "slots"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, ForeignKey("jobs.id"), nullable=False, index=True)
    start_time = Column(DateTime, nullable=False)
    end_time = Column(DateTime, nullable=False)
    is_booked = Column(Boolean, default=False, index=True)
    candidate_id = Column(Integer, ForeignKey("candidates.id"), nullable=True)

    job = relationship("Job", back_populates="slots")
    candidate = relationship("Candidate", back_populates="slot")


class Interview(Base):
    ## Interview scorecard submitted after meeting the candidate.
    __tablename__ = "interviews"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(Integer, ForeignKey("candidates.id"), nullable=False, index=True)
    rating = Column(Integer, nullable=False)
    comments = Column(Text, default="")
    decision = Column(String(30), nullable=False)
    created_at = Column(DateTime, default=utc_now)

    candidate = relationship("Candidate", back_populates="interviews")


class EmailLog(Base):
    ## Tracks every email sent or dry-run logged for easy demo verification.
    __tablename__ = "email_logs"

    id = Column(Integer, primary_key=True, index=True)
    to_email = Column(String(200), default="")
    subject = Column(String(255), default="")
    body = Column(Text, default="")
    status = Column(String(30), default="dry_run")
    has_attachment = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)


def init_db() -> None:
    ## Create all tables automatically on app startup (no manual migration needed).
    Base.metadata.create_all(bind=engine)


def get_db():
    ## FastAPI dependency that opens a DB session per request and always closes it.
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
