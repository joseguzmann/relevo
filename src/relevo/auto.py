"""Automatic email sending. Off by default; the person turns it on in the Correos tab.

Which ready emails may leave without a person is code, not a model: anything in doubt waits in "Pendientes de
revisión" and goes out only when the person sends it from its panel. The pace is slow on purpose: one email every
12-20 minutes, only in the day (Quito), and at most DAILY_CAP a day counting the ones the person sent by hand.
"""
from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("relevo.auto")
TZ = ZoneInfo("America/Guayaquil")
HOURS = (8, 20)          # local hours when automatic sends may go out
DAILY_CAP = 25           # emails a day (automatic + by hand)
GAP = (12, 20)           # minutes between two automatic sends
MAX_AGE_DAYS = 30        # older postings wait for review (Jose 22-dic: 14-15 days is fine to send)
RESEND_DAYS = 14         # an address written to less than this many days ago waits for review
# Text that should never be in a finished email: header lines inside the body, placeholders, template leftovers.
ODD = re.compile(r"^\s*(to|from|subject|cc|bcc)\s*:|\[[^\]\n]{2,40}\]|\{\{|\}\}|(?-i:TODO)|lorem ipsum", re.I | re.M)
STOP = "🛑 "  # reasons an approval cannot skip: the panel must be fixed first
EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[a-z]{2,}$", re.I)


def on(store) -> bool:
    return store.meta_get("auto_email") == "1"


def set_on(store, value: bool) -> None:
    store.meta_set("auto_email", "1" if value else "0")
    if value:
        store.meta_set("auto_next", "")  # the first one may go out right away


def _when(raw) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def age_days(item: dict, now: datetime) -> float:
    posted = _when(item["data"].get("job", {}).get("posted_at")) or _when(item["created_at"])
    return (now - posted).total_seconds() / 86400 if posted else 0.0


def local_day(raw: str) -> str:
    t = _when(raw)
    return t.astimezone(TZ).date().isoformat() if t else ""


def reasons(item: dict, sent_to: dict, earlier_to: set, now: datetime, test: bool) -> list[str]:
    """Why this email must wait for the person. Empty list = it may go out on its own.
    sent_to: address -> last time we wrote to it. An item the person approved skips the soft checks."""
    out: list[str] = []
    panel = item["data"]
    mail = panel.get("email", {})
    to = (mail.get("to") or "").strip().lower()
    approved = bool(panel.get("approved"))
    if item["status"] == "unclear":
        out.append("Envío dudoso: mirá en Gmail si salió")
    if item["status"] == "failed" and not approved:
        out.append(f"No se envió: {item.get('reason') or 'error'}")
    if test:
        out.append("Es una prueba")
    if not all(mail.get(k) for k in ("to", "subject", "body")):
        out.append(STOP + "Correo incompleto")
    elif not EMAIL.match(to):
        out.append(STOP + f"Dirección rara: {to[:60]}")
    if mail.get("cv") and not Path(mail["cv"]).exists():
        out.append(STOP + "Falta el PDF del CV")
    text = mail.get("subject", "") + "\n" + mail.get("body", "")
    odd = ODD.search(text)
    if odd:  # a placeholder or header would go out as is: never skipped by an approval, the text must be fixed
        line = text[text.rfind("\n", 0, odd.start()) + 1:].split("\n", 1)[0].strip()
        out.append(STOP + f"Corregí el texto antes de enviar: «{line[:90]}»")
    if approved:
        return out  # the person said send: only the hard checks above stop it
    warning = panel.get("warning") or {}
    if warning.get("discard"):
        out.append("La relectura dice que te descarta: " + (warning.get("text") or "")[:160])
    last = sent_to.get(to)
    if last and (now - last).days < RESEND_DAYS:
        out.append(f"Ya le escribimos a esta dirección hace {(now - last).days} días")

    days = age_days(item, now)
    if days > MAX_AGE_DAYS:
        out.append(f"Aviso de hace {int(days)} días")
    return out


def classify(store, now: datetime | None = None, is_test=lambda item: False) -> tuple[list, list]:
    """(review, queue): open email items that need the person, and the ones that may go out alone, freshest first."""
    now = now or datetime.now(timezone.utc)
    items = store.by_route("email")
    sent_to: dict = {}
    for i in items:
        if i["status"] == "sent":
            to, at = (i["data"].get("email", {}).get("to") or "").strip().lower(), _when(i["updated_at"])
            if at and (to not in sent_to or at > sent_to[to]):
                sent_to[to] = at
    review, queue = [], []
    for it in sorted((i for i in items if i["status"] in ("ready", "failed", "unclear")), key=lambda i: i["id"]):
        why = reasons(it, sent_to, set(), now, is_test(it))
        (review if why else queue).append({**it, "why": why})
    queue.sort(key=lambda i: age_days(i, now))
    return review, queue


def sent_today(store, now: datetime | None = None) -> int:
    today = (now or datetime.now(timezone.utc)).astimezone(TZ).date().isoformat()
    return sum(1 for i in store.by_route("email") if i["status"] == "sent" and local_day(i["updated_at"]) == today)


def daytime(now: datetime) -> bool:
    return HOURS[0] <= now.astimezone(TZ).hour < HOURS[1]


def next_at(store) -> datetime | None:
    return _when(store.meta_get("auto_next"))


def tick(cfg, store, send, is_test=lambda item: False, now: datetime | None = None) -> int | None:
    """Sends at most one email. Returns the item id it sent, or None."""
    now = now or datetime.now(timezone.utc)
    if not on(store) or not daytime(now) or not Path(cfg.token).exists():
        return None
    if sent_today(store, now) >= DAILY_CAP:
        return None
    wait = next_at(store)
    if wait and now < wait:
        return None
    _, queue = classify(store, now, is_test)
    for it in queue:
        data = {**it["data"], "auto": True}
        if it["status"] == "failed":
            store.finish(it["id"], "ready", "approved again by the person")
        if not store.save_data(it["id"], data) or not store.claim(it["id"]):
            continue  # the person touched it meanwhile
        store.meta_set("auto_next", (now + timedelta(minutes=random.uniform(*GAP))).isoformat(timespec="seconds"))
        send(cfg, store, it["id"])
        log.info("auto-sent item %s", it["id"])
        return it["id"]
    return None


def loop(cfg, store, send, is_test) -> None:
    while True:
        try:
            tick(cfg, store, send, is_test)
        except Exception:
            log.exception("auto tick failed")
        time.sleep(60)
