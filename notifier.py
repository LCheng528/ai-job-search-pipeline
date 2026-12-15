"""
notifier.py — sends the shortlist email via Gmail SMTP.

Requires env var: GMAIL_APP_PASSWORD
  Generate at: myaccount.google.com → Security → 2-Step Verification → App passwords
  Name: "Job Search Loop"

The sending address (schedule.notification_from in config.json) must have 2FA enabled and an app password set.
"""
import logging
import os
import re
import smtplib
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

log = logging.getLogger(__name__)

_SMTP_HOST = "smtp.gmail.com"
_SMTP_PORT = 587


def _format_job_block(job: dict) -> str:
    angle = job.get("angle", "")
    raw_skills = job.get("skills_order", "")
    if isinstance(raw_skills, list):
        raw_skills = ",".join(raw_skills)
    skills = raw_skills.replace(",", " → ").strip() if raw_skills else "AI → Programming → Software → Tools → Languages"
    projects = job.get("projects_first", "recommender")
    visa_note = job.get("visa_note", "")
    resume_path = job.get("resume_path", "")
    company_slug = re.sub(r"[^\w]", "", job["company"].replace(" ", ""))
    resume_saved = f"Resume saved: Resume_{company_slug}.docx" if resume_path else ""

    lines = [
        f"{job['company']} — {job['title']}",
        f"Score: {job.get('score', '?')}/10 | Type: {job.get('type', '')} | Location: {job.get('location', '')}",
        f"Why it fits: {job.get('why_fits', '')}",
        f"Visa: {job.get('visa_status', 'CHECK')} — {visa_note}" if visa_note else f"Visa: {job.get('visa_status', 'CHECK')}",
        f"Company: {job['company_brief']}" if job.get("company_brief") else None,
        f"Resume angle (Experience Bank): {angle}",
        f"Skills order: {skills}",
        f"Projects first: {projects}",
    ]
    if resume_saved:
        lines.append(resume_saved)

    cover = job.get("cover_letter", "")
    if cover:
        lines += ["", "COVER LETTER DRAFT:", "---", cover, "---"]
    else:
        lines.append('To apply: open Claude Code → "let\'s work on ' + job["company"] + ' — ' + job["title"] + '"')

    lines.append(f"Apply: {job.get('url', '')}")
    return "\n".join(l for l in lines if l is not None)


def send_shortlist(shortlist: list, config: dict, briefing: str = "") -> bool:
    """Email the shortlist. Returns True on success."""
    app_pw = os.environ.get("GMAIL_APP_PASSWORD")
    if not app_pw:
        log.error("GMAIL_APP_PASSWORD not set — skipping email. Set it and re-run to notify.")
        return False

    schedule = config.get("schedule", {})
    from_addr = schedule["notification_from"]
    to_addr = schedule["notification_email"]
    today = date.today().strftime("%d %b %Y")
    n = len(shortlist)
    plural = "s" if n != 1 else ""

    lines = [
        "Hi,",
        "",
        f"The job search loop ran today and found {n} role{plural} worth your attention.",
    ]
    if briefing:
        lines += ["", briefing]
    lines.append("")
    for job in shortlist:
        lines += ["---", "", _format_job_block(job), ""]

    lines += [
        "---",
        "",
        'To act on any of these: open Claude Code and say "let\'s work on [Company] — [Role]".',
        "To change search settings: edit loop/config.json in your project.",
    ]

    msg = MIMEMultipart()
    msg["From"] = f"Job Alerts <{from_addr}>"
    msg["To"] = to_addr
    msg["Subject"] = f"Job Search Loop — {n} new AI role{plural} found {today}"
    msg["Date"] = __import__("email.utils", fromlist=["formatdate"]).formatdate(localtime=True)
    msg["Message-ID"] = __import__("email.utils", fromlist=["make_msgid"]).make_msgid(domain="gmail.com")
    msg.attach(MIMEText("\n".join(lines), "plain", "utf-8"))

    try:
        with smtplib.SMTP(_SMTP_HOST, _SMTP_PORT) as smtp:
            smtp.starttls()
            smtp.login(from_addr, app_pw)
            smtp.sendmail(from_addr, to_addr, msg.as_string())
        log.info(f"Email sent → {to_addr}  ({n} job{plural})")
        return True
    except Exception as e:
        log.error(f"Email failed: {e}")
        return False
