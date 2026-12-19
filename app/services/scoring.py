## Pure-Python hybrid scoring, explainability, and gap-based interview questions (no ML libraries).
from typing import Dict, List

from app.models import Candidate, Job
from app.services.llm import call_llm, parse_json_from_llm
from app.services.resume import anonymize_text, parse_skill_list, skill_in_text


def score_candidate(candidate: Candidate, job: Job) -> Dict[str, object]:
    ## Score candidate using: 0.60 * skill_match + 0.25 * experience_fit + 0.15 * llm_relevance.
    required = parse_skill_list(job.required_skills)

    ## In bias-blind mode, strip personal identifiers before any matching or LLM call.
    if job.bias_blind:
        scoring_text = anonymize_text(
            candidate.resume_text or "",
            name=candidate.name or "",
            email=candidate.email or "",
            phone=candidate.phone or "",
        )
    else:
        scoring_text = candidate.resume_text or ""

    text_lower = scoring_text.lower()
    matched = [skill for skill in required if skill_in_text(skill, text_lower)]
    missing = [skill for skill in required if skill not in matched]

    if required:
        skill_match = (len(matched) / len(required)) * 100.0
    else:
        skill_match = 100.0

    min_exp = float(job.min_experience or 0.0)
    cand_exp = float(candidate.experience_years or 0.0)
    if min_exp <= 0 or cand_exp >= min_exp:
        experience_fit = 100.0
    else:
        experience_fit = (cand_exp / min_exp) * 100.0

    ## Ask LLM for a 0-100 relevance rating and one-line explanation; fall back cleanly.
    llm_relevance = skill_match
    reason = ""
    prompt = (
        "You are an HR screening assistant. Rate how well this resume fits the job description "
        "from 0 to 100 and give ONE concise sentence explaining why.\n"
        f"Job Title: {job.title}\n"
        f"Required Skills: {', '.join(required)}\n"
        f"Job Description: {(job.description or '')[:800]}\n"
        f"Resume Text: {scoring_text[:2500]}\n\n"
        'Respond strictly in JSON: {"relevance": 75, "reason": "One-line reason here"}'
    )
    parsed = parse_json_from_llm(call_llm(prompt))
    if isinstance(parsed, dict):
        try:
            rel_val = float(parsed.get("relevance", skill_match))
            llm_relevance = max(0.0, min(100.0, rel_val))
        except (TypeError, ValueError):
            llm_relevance = skill_match
        raw_reason = str(parsed.get("reason", "")).strip()
        if raw_reason:
            reason = raw_reason

    ## Deterministic fallback reason when no LLM key is configured.
    if not reason:
        if required:
            base = f"Matched {len(matched)}/{len(required)} skills"
            if missing:
                missing_preview = ", ".join(s.title() for s in missing[:4])
                base += f", missing {missing_preview}"
            else:
                base += ", covering all required skills"
        else:
            base = "No required skills listed; scored on experience"

        if min_exp > 0 and cand_exp < min_exp:
            base += f" ({cand_exp:g}y vs {min_exp:g}y exp required)"
        reason = base

    final_score = round(0.60 * skill_match + 0.25 * experience_fit + 0.15 * llm_relevance, 1)

    return {
        "score": final_score,
        "skill_match": round(skill_match, 1),
        "experience_fit": round(experience_fit, 1),
        "llm_relevance": round(llm_relevance, 1),
        "matched_skills": matched,
        "missing_skills": missing,
        "reason": reason,
    }


def generate_interview_questions(
    job_title: str, missing_skills: List[str], reason: str = ""
) -> List[str]:
    ## Generate 5 gap-based interview questions from missing skills and weak areas (U3).
    clean_missing = [s.strip() for s in missing_skills if s.strip()]
    missing_label = ", ".join(clean_missing) if clean_missing else "none explicitly missing"

    prompt = (
        "Generate exactly 5 practical, job-specific interview questions focusing on the "
        "candidate's missing skills and weak areas.\n"
        f"Job Title: {job_title}\n"
        f"Missing Skills: {missing_label}\n"
        f"Screening Note: {reason}\n\n"
        'Respond strictly as a JSON list of 5 strings: ["Q1", "Q2", "Q3", "Q4", "Q5"]'
    )
    parsed = parse_json_from_llm(call_llm(prompt))
    if isinstance(parsed, list):
        questions = [str(q).strip() for q in parsed if str(q).strip()]
        if len(questions) >= 5:
            return questions[:5]

    ## Safe template fallback so 5 useful questions are always generated without an LLM key.
    questions: List[str] = []
    for skill in clean_missing[:5]:
        questions.append(
            f"Explain how you would use {skill.title()} in a {job_title} project."
        )

    extras = [
        f"Walk through the most challenging {job_title} problem you solved recently and what you learned.",
        "Describe a time you had to learn a new tool or technology quickly to deliver a deadline.",
        "How do you test, debug, and ensure quality in your work before handing it off?",
        "If you joined this team next week, what would your approach be during the first 30 days?",
        "Tell us about a technical trade-off you made and why you chose that option.",
    ]
    for q in extras:
        if len(questions) >= 5:
            break
        questions.append(q)

    return questions[:5]
