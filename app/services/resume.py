## Resume parsing, field extraction, duplicate detection, and bias-blind anonymization.
import hashlib
import io
import re
from typing import Dict, List, Optional

import pdfplumber
from docx import Document
from sqlalchemy.orm import Session

from app.models import Candidate

## Small synonym map so common shorthand matches the canonical skill name.
SYNONYM_MAP: Dict[str, str] = {
    "js": "javascript",
    "ts": "typescript",
    "py": "python",
    "ml": "machine learning",
    "ai": "artificial intelligence",
    "dl": "deep learning",
    "k8s": "kubernetes",
    "postgres": "postgresql",
    "mongo": "mongodb",
    "node": "node.js",
    "nodejs": "node.js",
    "reactjs": "react",
    "react.js": "react",
    "nextjs": "next.js",
    "cicd": "ci/cd",
    "gcp": "google cloud",
    "amazon web services": "aws",
    "rest api": "rest",
    "restful": "rest",
    "fast api": "fastapi",
    "html5": "html",
    "css3": "css",
    "cpp": "c++",
    "sklearn": "scikit-learn",
}

## Common skills list used to populate a candidate profile when parsing resumes.
COMMON_SKILLS: List[str] = [
    "python", "java", "javascript", "typescript", "c++", "c#", "go", "sql",
    "postgresql", "mysql", "mongodb", "redis", "html", "css", "react", "next.js",
    "angular", "vue", "node.js", "express", "fastapi", "django", "flask",
    "rest", "graphql", "docker", "kubernetes", "aws", "azure", "google cloud",
    "git", "linux", "ci/cd", "jenkins", "github actions", "terraform",
    "machine learning", "deep learning", "data analysis", "pandas", "excel",
    "power bi", "tableau", "pytest", "unit testing", "agile", "communication",
    "leadership", "problem solving", "figma", "tailwind", "bootstrap",
]

## Gender words and honorifics removed during bias-blind mode (U2).
GENDER_PATTERN = re.compile(
    r"\b(he|she|him|her|his|hers|himself|herself|mr\.?|mrs\.?|ms\.?|miss|male|female|man|woman|gentleman|lady)\b",
    flags=re.IGNORECASE,
)

## Lines containing education or personal profile markers removed in bias-blind mode.
PERSONAL_LINE_PATTERN = re.compile(
    r"\b(college|university|institute|school|academy|alma\s*mater|photo|photograph|\[image\]|"
    r"date\s*of\s*birth|dob|gender|marital\s*status|nationality|religion|caste|address|father'?s\s*name)\b",
    flags=re.IGNORECASE,
)

EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_PATTERN = re.compile(r"(?:\+?\d[\d\s\-()]{8,}\d)")
URL_PATTERN = re.compile(r"(?:https?://\S+|www\.\S+|linkedin\.com/\S+|github\.com/\S+)", flags=re.IGNORECASE)
EXP_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)(?:\s+of)?(?:\s+experience|\s+exp)?",
    flags=re.IGNORECASE,
)
EDU_LINE_PATTERN = re.compile(
    r"\b(b\.?\s*tech|b\.?\s*e\.?|b\.?\s*sc|m\.?\s*tech|m\.?\s*sc|mba|bca|mca|bachelor|master|ph\.?\s*d|university|college|institute)\b",
    flags=re.IGNORECASE,
)


def normalize_skill(skill: str) -> str:
    ## Lowercase, trim whitespace, and map shorthand aliases to canonical names.
    cleaned = skill.strip().lower()
    return SYNONYM_MAP.get(cleaned, cleaned)


def parse_skill_list(raw_skills: str) -> List[str]:
    ## Split a comma-separated skills string into clean, unique, normalized items.
    seen = set()
    result = []
    for item in (raw_skills or "").split(","):
        norm = normalize_skill(item)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def skill_in_text(skill: str, text_lower: str) -> bool:
    ## Check if a skill (or one of its synonyms) appears cleanly in the text.
    canonical = normalize_skill(skill)
    candidates = [canonical]
    for alias, target in SYNONYM_MAP.items():
        if target == canonical:
            candidates.append(alias)

    for term in candidates:
        ## Use non-alphanumeric boundaries so symbols like C++ and CI/CD still match properly.
        pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
        if re.search(pattern, text_lower):
            return True
    return False


def extract_text(file_bytes: bytes, filename: str) -> str:
    ## Extract plain text from PDF, DOCX, or TXT bytes in memory (nothing saved to disk).
    lower_name = (filename or "").lower()
    try:
        if lower_name.endswith(".pdf"):
            parts = []
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                for page in pdf.pages:
                    parts.append(page.extract_text() or "")
            return "\n".join(parts).strip()

        if lower_name.endswith(".docx"):
            doc = Document(io.BytesIO(file_bytes))
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                    if row_text:
                        parts.append(row_text)
            return "\n".join(parts).strip()

        return file_bytes.decode("utf-8", errors="ignore").strip()
    except Exception:
        ## Return empty string if a single file is corrupted so bulk uploads keep going.
        return ""


def compute_text_hash(text: str) -> str:
    ## Create a stable SHA-256 hash after collapsing extra spaces and lowercasing.
    normalized = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def extract_fields(text: str, extra_skills: Optional[List[str]] = None) -> Dict[str, object]:
    ## Extract name, email, phone, experience years, education, and skills using simple rules.
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    text_lower = (text or "").lower()

    email_match = EMAIL_PATTERN.search(text or "")
    email = email_match.group(0).lower() if email_match else ""

    phone_match = PHONE_PATTERN.search(text or "")
    phone = phone_match.group(0).strip() if phone_match else ""

    ## Pick the first clean header line as the candidate name.
    name = "Unknown Candidate"
    for line in lines[:5]:
        low = line.lower()
        if any(skip in low for skip in ("resume", "curriculum vitae", "cv", "@", "http", "www.")):
            continue
        if re.search(r"\d{5,}", line):
            continue
        if 2 <= len(line) <= 60:
            name = re.sub(r"\s+", " ", line).strip(" -:|,")
            break

    ## Take the largest plausible years-of-experience mention (ignore typos > 40).
    exp_years = 0.0
    for match in EXP_PATTERN.findall(text or ""):
        try:
            val = float(match)
            if 0 <= val <= 40 and val > exp_years:
                exp_years = val
        except ValueError:
            continue

    education = ""
    for line in lines:
        if EDU_LINE_PATTERN.search(line):
            education = line[:200]
            break

    ## Match common skills plus any job-specific required skills.
    pool = list(COMMON_SKILLS)
    if extra_skills:
        for s in extra_skills:
            norm = normalize_skill(s)
            if norm and norm not in pool:
                pool.append(norm)

    found_skills = [s for s in pool if skill_in_text(s, text_lower)]

    return {
        "name": name,
        "email": email,
        "phone": phone,
        "experience_years": round(exp_years, 1),
        "education": education,
        "skills": found_skills,
    }


def is_duplicate(db: Session, job_id: int, email: str, text_hash: str) -> bool:
    ## Check if this email or identical resume text already exists for the same job.
    query = db.query(Candidate).filter(
        Candidate.job_id == job_id,
        Candidate.status != "DUPLICATE",
    )
    if text_hash and query.filter(Candidate.text_hash == text_hash).first():
        return True
    if email and query.filter(Candidate.email == email.lower()).first():
        return True
    return False


def anonymize_text(text: str, name: str = "", email: str = "", phone: str = "") -> str:
    ## Remove name, email, phone, URLs, gender words, and college/photo lines before scoring (U2).
    if not text:
        return ""

    kept_lines = []
    for line in text.splitlines():
        if PERSONAL_LINE_PATTERN.search(line):
            kept_lines.append("[REDACTED PERSONAL/EDUCATION LINE]")
            continue
        cleaned = EMAIL_PATTERN.sub("[REDACTED EMAIL]", line)
        cleaned = URL_PATTERN.sub("[REDACTED LINK]", cleaned)
        cleaned = PHONE_PATTERN.sub("[REDACTED PHONE]", cleaned)
        kept_lines.append(cleaned)

    result = "\n".join(kept_lines)

    ## Remove the full candidate name and each word of it (length >= 3).
    if name and name.lower() != "unknown candidate":
        result = re.sub(re.escape(name), "[REDACTED NAME]", result, flags=re.IGNORECASE)
        for part in re.split(r"\s+", name):
            if len(part) >= 3:
                result = re.sub(
                    r"\b" + re.escape(part) + r"\b",
                    "[REDACTED NAME]",
                    result,
                    flags=re.IGNORECASE,
                )

    ## Also redact exact stored email/phone if formatting differed slightly.
    if email:
        result = re.sub(re.escape(email), "[REDACTED EMAIL]", result, flags=re.IGNORECASE)
    if phone:
        result = re.sub(re.escape(phone), "[REDACTED PHONE]", result, flags=re.IGNORECASE)

    ## Remove pronouns and honorifics that can signal gender.
    result = GENDER_PATTERN.sub("[REDACTED]", result)
    return result


PRE_SHORTLIST_STATUSES = {"NEW", "SCORED", "REJECTED_SCREENING", "DUPLICATE"}


def display_name(candidate: Candidate, bias_blind: bool) -> str:
    ## Hide real name in the HR UI when bias-blind is ON until shortlisting is done.
    if bias_blind and candidate.status in PRE_SHORTLIST_STATUSES:
        return f"Candidate #{candidate.id}"
    return candidate.name or f"Candidate #{candidate.id}"
