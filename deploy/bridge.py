#!/usr/bin/env python3
"""Runs on the Gateway host every few minutes: the only link between Vigía and Relevo, so Relevo stays isolated.
Vigía -> data/inbox/candidates.json. data/outbox/*.json -> Vigía applications."""
import json
import os
import subprocess
from datetime import date
from pathlib import Path

BASE = Path("/srv/apps/relevo")
MIN_MATCH = int(os.environ.get("RELEVO_MIN_MATCH", "7"))
EMAIL_MIN_MATCH = int(os.environ.get("RELEVO_EMAIL_MIN_MATCH", "6"))  # 5+ years by email: the reader lowers match for the gap
WINDOW_HOURS = int(os.environ.get("RELEVO_WINDOW_HOURS", "168"))
SINCE = os.environ.get("RELEVO_SINCE", "")  # older jobs stay in the backlog: they are prepared on request, not notified
REFS = Path("/srv/apps/visits/refs/refs.json")
EXPORT = r'''
import json, re, sqlite3, sys
args = json.loads(sys.argv[1])
c = sqlite3.connect("/data/vigia.db"); c.row_factory = sqlite3.Row
acted = {r[0] for r in c.execute("select job_id from actions")}
acted |= {r[0] for r in c.execute("select job_id from applications where job_id is not null")}
rows = c.execute("""select j.id,j.title,j.company,j.url,j.description,j.posted_at,j.seen_in,j.flags,j.location,j.first_seen,j.verdict,r.match,r.why,r.years,r.blockers,r.eligible
  from jobs j join job_readings r on r.job_id=j.id
  where r.match>=? and r.eligible in ('yes','unclear') and j.verdict in ('fit','review','out') and j.first_seen>=datetime('now',?)
  order by r.match desc, j.first_seen desc""", (args["email_min_match"], "-%d hours" % args["hours"])).fetchall()
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
NOT_CONTACT = ("example.com", "sentry.io", "wixpress", ".png", ".jpg")
def has_email(text):
    return any(not any(b in e.lower() for b in NOT_CONTACT) for e in EMAIL.findall(text or ""))
out = []
for r in rows:
    if r["id"] in acted or r["id"] in args["shortlist"]:
        continue
    # Jose, 2026-12-15: a post that does not say where it hires ('unclear') still goes out, but only by email (one click
    # for him; an unstated country is noted, not a reason to hold). Forms and DMs keep eligible='yes'.
    unclear = r["eligible"] == "unclear"
    if unclear and not has_email(r["description"]):
        continue
    reasons = json.loads(r["flags"] or "{}").get("reasons") or []
    only_years = bool(reasons) and all("years" in x for x in reasons)
    normal = r["verdict"] != "out" and (r["years"] or 0) <= 4 and r["match"] >= args["min_match"]
    # Jose, 2026-12-03: a job asking 5+ years goes out only by email (one click for him); forms and DMs keep <= 4.
    email_only = not normal and has_email(r["description"]) and (r["verdict"] != "out" or only_years) and (
        (r["years"] or 0) > 4 or r["verdict"] == "out")
    if not normal and not email_only:
        continue
    email_only = email_only or unclear
    if "bairesdev" in (r["company"] or "").lower():
        continue
    flags = json.loads(r["flags"] or "{}")
    seen = json.loads(r["seen_in"] or "[]")
    urls = [s.get("url", "") for s in seen]
    hist = [dict(h) for h in c.execute("select number,title,status from applications where lower(company)=lower(?)", (r["company"],))]
    out.append({"id": r["id"], "title": r["title"], "company": r["company"], "url": r["url"], "urls": urls,
                "sources": sorted({s.get("source", "") for s in seen} - {""}), "location": r["location"], "first_seen": r["first_seen"],
                "description": r["description"], "posted_at": r["posted_at"], "match": r["match"], "why": r["why"],
                "blockers": r["blockers"], "category": flags.get("category"), "stack": flags.get("stack"), "history": hist,
                "email_only": email_only})
print(json.dumps(out, ensure_ascii=False))
'''
RECORD = r'''
import json, sys
from vigia import applications as apps
r = json.load(sys.stdin)
a = apps.add(job_id=r["job_id"], family=r["family"], channel="email" if r["route"] == "email" else "company",
             cv=r["cv"], material=r["material"], notes="Sent by Relevo after approval in the app.")
print(a["number"])
'''


def vigia(code: str, *args: str, stdin: str | None = None) -> str:
    p = subprocess.run(["docker", "exec", "-i", "vigia", "python3", "-c", code, *args], input=stdin,
                       capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError(p.stderr[-300:])
    return p.stdout


def shortlist() -> list[int]:
    path = BASE / "kit" / "shortlist.txt"
    return [int(x) for x in path.read_text().split()] if path.exists() else []


def write(path: Path, data: list) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def remember(number: int, record: dict) -> None:
    """The site's stats page names each code with its application."""
    refs = json.loads(REFS.read_text())
    for channel, code in record.get("codes", {}).items():
        refs[code] = {"number": number, "channel": channel, "company": record.get("company", ""),
                      "date": date.today().isoformat()}
    REFS.write_text(json.dumps(refs, indent=2, ensure_ascii=False) + "\n")


def main() -> None:
    (BASE / "data/inbox").mkdir(parents=True, exist_ok=True)
    (BASE / "data/outbox/done").mkdir(parents=True, exist_ok=True)
    out = vigia(EXPORT, json.dumps({"min_match": MIN_MATCH, "email_min_match": min(EMAIL_MIN_MATCH, MIN_MATCH), "hours": WINDOW_HOURS, "shortlist": shortlist()}))
    jobs = json.loads(out)
    write(BASE / "data/inbox/backlog.json", jobs)
    write(BASE / "data/inbox/candidates.json", [j for j in jobs if SINCE and j["first_seen"][:19] >= SINCE])
    for f in sorted((BASE / "data/outbox").glob("*.json")):
        number = vigia(RECORD, stdin=f.read_text()).strip()
        remember(int(number), json.loads(f.read_text()))
        f.rename(BASE / "data/outbox/done" / f"{number}-{f.name}")


if __name__ == "__main__":
    main()
