"""
Manually add a job to the loop inbox for AI screening.

Use this when you find a role from a university newsletter, careers portal,
LinkedIn, or any source the loop can't reach automatically.

The job will be screened (filtered + scored) on the next loop run.
Run the loop immediately after if you don't want to wait 3 days:
  python -m job_pipeline

Usage:
  python -m job_pipeline.add_job \\
    --company 'Canva' \\
    --role 'AI Research Intern' \\
    --url 'https://careers.canva.com/...' \\
    --type internship \\
    --notes 'From a careers newsletter. Deadline: 30 Sep.'

Arguments:
  --company     Company name (required)
  --role        Job title (required)
  --url         Apply link (optional but recommended)
  --type        internship | part_time | contract | casual  (default: internship)
  --location    Default: Sydney, NSW
  --notes       Any context: source, deadline, contact person
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

INBOX_FILE = Path(__file__).resolve().parent.parent / "manual_inbox.json"


def load_inbox() -> dict:
    if INBOX_FILE.exists():
        with open(INBOX_FILE) as f:
            return json.load(f)
    return {"pending": []}


def save_inbox(data: dict) -> None:
    with open(INBOX_FILE, "w") as f:
        json.dump(data, f, indent=2)


def main():
    parser = argparse.ArgumentParser(description="Add a job manually to the AI screening loop.")
    parser.add_argument("--company", required=True, help="Company name")
    parser.add_argument("--role", required=True, help="Job title")
    parser.add_argument("--url", default="", help="Apply link")
    parser.add_argument("--type", default="internship",
                        choices=["internship", "part_time", "contract", "casual", "graduate"],
                        dest="job_type", help="Job type")
    parser.add_argument("--location", default="Sydney, NSW")
    parser.add_argument("--notes", default="", help="Context: source, deadline, contact")
    args = parser.parse_args()

    job_id = "manual_" + hashlib.md5(
        f"{args.company}|{args.role}".lower().encode()
    ).hexdigest()[:10]

    job = {
        "id": job_id,
        "title": args.role,
        "company": args.company,
        "location": args.location,
        "type": args.job_type,
        "summary": args.notes,
        "url": args.url,
        "source": "manual",
    }

    inbox = load_inbox()

    # Check for duplicate in pending
    existing_ids = {j["id"] for j in inbox["pending"]}
    if job_id in existing_ids:
        print(f"Already in inbox: {args.company} - {args.role}")
        sys.exit(0)

    inbox["pending"].append(job)
    save_inbox(inbox)

    count = len(inbox["pending"])
    print(f"Added: {args.company} - {args.role}")
    if args.url:
        print(f"URL:   {args.url}")
    if args.notes:
        print(f"Notes: {args.notes}")
    print(f"\nInbox now has {count} pending job(s).")
    print("Run the loop now to screen immediately:")
    print("  python -m job_pipeline")


if __name__ == "__main__":
    main()
