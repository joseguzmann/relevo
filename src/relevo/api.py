"""The API the phone talks to, and the app's static files. Every route but login needs a session."""
import asyncio
import hashlib
import json
import hmac
import os
import secrets
import threading
import time
import urllib.request
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import base64
from datetime import datetime, timezone

from relevo import auto, filler, forms, push, route, worker
from relevo.store import Store

cfg = worker.Config()
Path(cfg.data).mkdir(exist_ok=True)
store = Store(f"{cfg.data}/relevo.db")
pem, public_key = push.keys(cfg.data)
WEB = Path(__file__).parent / "web"
secret_file = Path(cfg.data) / "session.key"
if not secret_file.exists():
    secret_file.write_text(secrets.token_hex(32))
    secret_file.chmod(0o600)
SECRET = secret_file.read_text().encode()
fill_key_file = Path(cfg.data) / "fill.key"  # the Safari shortcut's key: it can only read answers of open items
if not fill_key_file.exists():
    fill_key_file.write_text(secrets.token_urlsafe(24))
    fill_key_file.chmod(0o600)
DAYS = 30
fails = {"n": 0, "until": 0.0}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def no_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache")  # a route may set its own (index: no-store)
    return response


def check_passcode(given: str) -> bool:
    stored = os.environ.get("RELEVO_PASSCODE_HASH", "")
    if "$" not in stored:
        return False
    salt, want = stored.split("$", 1)
    got = hashlib.pbkdf2_hmac("sha256", given.encode(), salt.encode(), 300_000).hex()
    return hmac.compare_digest(got, want)


def sign(expires: int) -> str:
    return f"{expires}.{hmac.new(SECRET, str(expires).encode(), hashlib.sha256).hexdigest()}"


def valid_session(raw: str) -> bool:
    expires = raw.split(".")[0]
    return expires.isdigit() and int(expires) >= time.time() and hmac.compare_digest(raw, sign(int(expires)))


def session(request: Request) -> None:
    if not valid_session(request.cookies.get("relevo", "")):
        raise HTTPException(401)


# The live apply browser (a headed container on the Gateway that Relevo fills; the person solves the captcha and
# submits by hand). It is reached ONLY through here, behind the passcode, so it is phone-only: no public endpoint.
# The host bridge launches `relevo-live` on relevo-net; these routes proxy to it.
LIVE_HOST = os.environ.get("RELEVO_LIVE_HOST", "127.0.0.1:6083")


@app.get("/live/{path:path}", dependencies=[Depends(session)])
async def live_static(path: str, request: Request):
    """Serve the noVNC page and its assets from the live container, only to an authenticated session."""
    url = f"http://{LIVE_HOST}/{path or 'vnc_lite.html'}"
    if request.url.query:
        url += "?" + request.url.query

    def fetch():
        with urllib.request.urlopen(url, timeout=15) as r:
            return r.read(), r.headers.get_content_type()

    try:
        body, ctype = await run_in_threadpool(fetch)
    except Exception:
        raise HTTPException(502, "El navegador en vivo no está arriba.")
    return Response(content=body, media_type=ctype)


@app.websocket("/live-ws")
async def live_ws(ws: WebSocket):
    """Bridge the browser's VNC websocket to the live container. Rejects anyone without a valid session cookie."""
    import websockets

    if not valid_session(ws.cookies.get("relevo", "")):
        await ws.close(code=1008)
        return
    # Transparent to subprotocols: echo back exactly what the client (noVNC) offered, and ask websockify for the same.
    # noVNC may offer none; forcing one the client did not send makes the browser drop the socket ("something went wrong").
    offered = [s.strip() for s in ws.headers.get("sec-websocket-protocol", "").split(",") if s.strip()]
    await ws.accept(subprotocol=offered[0] if offered else None)
    try:
        async with websockets.connect(f"ws://{LIVE_HOST}/websockify", subprotocols=offered or None,
                                      max_size=None, open_timeout=15) as up:
            async def c2s():
                try:
                    while True:
                        await up.send(await ws.receive_bytes())
                except Exception:
                    pass

            async def s2c():
                try:
                    async for m in up:
                        await ws.send_bytes(m)
                except Exception:
                    pass

            await asyncio.gather(c2s(), s2c())
    except Exception:
        pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


@app.post("/api/login")
async def login(request: Request, response: Response):
    if time.time() < fails["until"]:
        raise HTTPException(429, "wait a moment")
    body = await request.json()
    if not check_passcode(str(body.get("passcode", ""))):
        fails["n"] += 1
        if fails["n"] >= 5:
            fails.update(n=0, until=time.time() + 300)
        raise HTTPException(401)
    fails["n"] = 0
    response.set_cookie("relevo", sign(int(time.time()) + DAYS * 86400), max_age=DAYS * 86400, httponly=True,
                        secure=True, samesite="strict")
    return {"ok": True}


@app.get("/api/me", dependencies=[Depends(session)])
def me():
    return {"vapid": public_key}


@app.post("/api/subscribe", dependencies=[Depends(session)])
async def subscribe(request: Request):
    store.add_sub(await request.json())
    return {"ok": True}


@app.get("/api/items", dependencies=[Depends(session)])
def items():
    keep = ("title", "company", "match")
    return [{"id": i["id"], "route": i["route"], "status": i["status"], "reason": i["reason"], "origin": origin(i),
             "warning": i["data"].get("warning"),
             "job": {k: i["data"].get("job", {}).get(k) for k in keep}} for i in store.list()]


def origin(it: dict) -> dict:
    panel = it["data"]
    out = route.origin(panel.get("job", {}), it["route"], panel.get("email", {}).get("to", ""))
    out["support"] = route.support(it["route"], panel.get("target", ""), panel.get("job", {}).get("url", ""))
    return out


def need(item_id: int) -> dict:
    item = store.get(item_id)
    if not item:
        raise HTTPException(404)
    return item


@app.get("/api/items/{item_id}", dependencies=[Depends(session)])
def item(item_id: int):
    it = need(item_id)
    return {**it, "origin": origin(it)}


@app.put("/api/items/{item_id}", dependencies=[Depends(session)])
async def edit(item_id: int, request: Request):
    it, body = need(item_id), await request.json()
    panel = it["data"]
    for f in panel.get("fields", []):
        if f["id"] in body.get("fields", {}) and f["kind"] != "file":
            f["value"] = body["fields"][f["id"]]
            f["state"] = "ready" if f["value"] not in (None, "", []) else "missing"
    if "email" in body and "email" in panel:
        panel["email"].update({k: body["email"][k] for k in ("to", "subject", "body") if k in body["email"]})
    if "accepted_unknown" in body:
        panel["accepted_unknown"] = [u for u in body["accepted_unknown"] if u in panel.get("unknown", [])]
    if not store.save_data(item_id, panel):
        raise HTTPException(409, "this one can no longer be edited")
    if it["status"] == "failed":  # `failed` means nothing went out, so it can be tried again
        store.finish(item_id, "ready")
    return store.get(item_id)


def blockers(it: dict) -> list[str]:
    panel = it["data"]
    out = [f.get("label", "") for f in panel.get("fields", []) if f.get("required") and f.get("value") in (None, "", [])]
    out += [u[:80] for u in panel.get("unknown", []) if u not in panel.get("accepted_unknown", [])]
    if it["route"] == "email" and not all(panel.get("email", {}).get(k) for k in ("to", "subject", "body")):
        out.append("email incomplete")
    return out


@app.post("/api/items/{item_id}/send", dependencies=[Depends(session)])
def send(item_id: int):
    it = need(item_id)
    if it["route"] == "manual":
        raise HTTPException(400, "this one has no way out from here")
    if it["route"] == "email" and not Path(cfg.token).exists():
        raise HTTPException(503, "Gmail todavía no está conectado. No se envió nada.")
    missing = blockers(it)
    if missing:
        raise HTTPException(400, {"missing": missing})
    if not store.claim(item_id):
        raise HTTPException(409, "already sent or being sent")
    threading.Thread(target=worker.send, args=(cfg, store, item_id), daemon=True).start()
    return {"status": "sending"}


@app.post("/api/items/{item_id}/trylive", dependencies=[Depends(session)])
def trylive(item_id: int):
    """Manual items: try to fill ANY form in the live browser (general filler). The person reviews + submits."""
    it = need(item_id)
    if it["route"] != "manual" and it["status"] not in ("manual", "failed"):
        raise HTTPException(400, "this one already has a form or email route")
    if not store.claim(item_id, ("manual", "failed")):
        raise HTTPException(409, "already sent or being sent")
    threading.Thread(target=worker.try_live, args=(cfg, store, item_id), daemon=True).start()
    return {"status": "sending"}


@app.post("/api/items/{item_id}/livecmd", dependencies=[Depends(session)])
async def livecmd(item_id: int, request: Request):
    """Drive the live browser from the app while solving the captcha: 'down'/'up' to scroll, 'submit' to send."""
    if need(item_id)["status"] != "captcha":
        raise HTTPException(409, "esta no está esperando el captcha")
    cmd = str((await request.json()).get("cmd", ""))
    if cmd not in ("down", "up", "submit"):
        raise HTTPException(400, "comando inválido")
    worker.live_cmd(cfg, item_id).write_text(cmd)
    return {"ok": True}


@app.get("/api/items/{item_id}/shot", dependencies=[Depends(session)])
def shot(item_id: int):
    path = worker.after_shot(cfg, need(item_id)["id"])
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")


@app.post("/api/items/{item_id}/code", dependencies=[Depends(session)])
async def code(item_id: int, request: Request):
    if need(item_id)["status"] != "code":
        raise HTTPException(409, "this one is not waiting for a code")
    value = "".join(ch for ch in str((await request.json()).get("code", "")) if ch.isalnum())
    if not 4 <= len(value) <= 12:
        raise HTTPException(400, "Ese código no parece válido")
    worker.code_file(cfg, item_id).write_text(value)
    store.finish(item_id, "sending", "code entered, waiting for the ATS")
    return {"ok": True}


@app.get("/api/items/{item_id}/live", dependencies=[Depends(session)])
def live(item_id: int):
    path = worker.live_file(cfg, need(item_id)["id"])
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


@app.post("/api/items/{item_id}/tap", dependencies=[Depends(session)])
async def tap(item_id: int, request: Request):
    """A tap on the live picture, as a fraction of its width and height. The worker clicks the same spot."""
    if need(item_id)["status"] != "captcha":
        raise HTTPException(409, "this one is not waiting for a captcha")
    body = await request.json()
    x, y = float(body.get("x", -1)), float(body.get("y", -1))
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise HTTPException(400, "tap outside the picture")
    with worker.taps_file(cfg, item_id).open("a") as f:
        f.write(f"{x:.4f},{y:.4f}\n")
    return {"ok": True}


@app.get("/api/fillkey", dependencies=[Depends(session)])
def fill_key():
    return {"key": fill_key_file.read_text().strip()}


def same_form(a: str, b: str) -> bool:
    return bool(a and b) and forms.find(a)[1].lower() == forms.find(b)[1].lower() != ""


@app.get("/api/fill/script")
def fill_script(url: str, k: str):
    """What the Safari shortcut runs on the page open there: the approved answers and the CV, nothing else."""
    if not hmac.compare_digest(k.encode(), fill_key_file.read_text().strip().encode()):
        raise HTTPException(403)
    open_items = [i for i in store.list() if i["route"] in forms.HAND and i["status"] in ("ready", "failed")]
    it = next((i for i in open_items if same_form(url, i["data"].get("target", ""))), None)
    if it is None and not url and len(open_items) == 1:  # the shortcut sent no address: the page itself checks it
        it = open_items[0]
    if it is None:
        return PlainTextResponse("completion('Relevo: esta página no tiene una postulación abierta en Relevo.');",
                                 media_type="text/plain; charset=utf-8")
    probe = Path(cfg.data) / "fill-probe"
    if probe.exists():  # a one-off tiny script: does the shortcut run anything at all on the page?
        probe.unlink()
        token = secrets.token_urlsafe(12)
        reports[token] = it["id"]
        src = f"https://{cfg.site.split('//')[-1].rstrip('/')}/api/fill/report?t={token}&m="
        return PlainTextResponse(f"new Image().src = {json.dumps(src)} + encodeURIComponent('probe ran on ' + location.href);"
                                 f" completion('Relevo: prueba OK');", media_type="text/plain; charset=utf-8")
    missing = blockers(it)
    if missing:
        text = json.dumps("Relevo: falta en la app: " + " · ".join(missing))
        return PlainTextResponse(f"completion({text});", media_type="text/plain; charset=utf-8")
    fields, cv = [], None
    for f in it["data"]["fields"]:
        if f["value"] in (None, "", []):
            continue
        value = f["value"]
        if f["kind"] == "file":
            cv = Path(value)
        elif f["id"] == "dateAvailable":
            value = filler.us_date(str(value))
        fields.append({"id": f["id"], "kind": f["kind"], "label": f["label"][:60], "value": value})
    token = secrets.token_urlsafe(12)
    reports[token] = it["id"]
    data = {"report": f"https://{cfg.site.split('//')[-1].rstrip('/')}/api/fill/report?t={token}",
            "page": it["data"].get("form_url") or it["data"]["target"], "fields": fields, "cv": {"name": cv.name, "b64": base64.b64encode(cv.read_bytes()).decode()} if cv else None}
    script = (WEB / f"fill-{it['route']}.js").read_text().replace("__DATA__", json.dumps(data, ensure_ascii=False))
    store.finish(it["id"], "ready", "filled in Safari, waiting for the person to submit")
    return PlainTextResponse(script, media_type="text/plain; charset=utf-8")


reports: dict[str, int] = {}  # one token per script handed out: the page tells Relevo how the fill went


@app.get("/api/fill/report")
def fill_report(t: str, m: str = ""):
    item_id = reports.get(t)
    if item_id is not None:
        with (Path(cfg.data) / f"fill-{item_id}.log").open("a") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {m[:1500]}\n")
    return Response(content=base64.b64decode("R0lGODlhAQABAAAAACH5BAEAAAAALAAAAAABAAEAAAIBAAA="), media_type="image/gif")


@app.post("/api/items/{item_id}/done", dependencies=[Depends(session)])
def done_by_hand(item_id: int):
    """The person submitted it in Safari. Their word records it, as with an unclear send."""
    it = need(item_id)
    if it["route"] not in forms.HAND or it["status"] not in ("ready", "failed"):
        raise HTTPException(409, "nothing to record")
    worker.outbox(cfg, it, worker.form_material(it["data"], it["route"]) + " (filled by Relevo in Safari, submitted by the person)")
    store.finish(item_id, "sent", "submitted by the person in Safari")
    return store.get(item_id)


@app.get("/api/items/{item_id}/sent", dependencies=[Depends(session)])
def sent(item_id: int):
    path = worker.evidence(cfg, need(item_id)["id"])
    return json.loads(path.read_text()) if path.exists() else []


@app.post("/api/items/{item_id}/resolve", dependencies=[Depends(session)])
async def resolve(item_id: int, request: Request):
    it = need(item_id)
    if it["status"] != "unclear":
        raise HTTPException(409, "nothing to resolve")
    worker.resolve(cfg, store, it, bool((await request.json()).get("sent")))
    return store.get(item_id)


@app.post("/api/items/{item_id}/discard", dependencies=[Depends(session)])
def discard(item_id: int):
    if need(item_id)["status"] in ("ready", "failed", "manual"):
        store.finish(item_id, "dropped", "discarded by the person")
    return {"ok": True}


def mail_card(it: dict, why: list | None = None) -> dict:
    panel = it["data"]
    mail, job = panel.get("email", {}), panel.get("job", {})
    return {"id": it["id"], "status": it["status"], "company": job.get("company"), "title": job.get("title"),
            "match": job.get("match"), "to": mail.get("to"), "subject": mail.get("subject"), "why": why or [],
            "doubt": (panel.get("warning") or {}).get("text"), "auto": bool(panel.get("auto")),
            "at": it["updated_at"], "age": round(auto.age_days(it, datetime.now(timezone.utc)))}


@app.get("/api/emails", dependencies=[Depends(session)])
def emails():
    review, queue = auto.classify(store, is_test=worker.is_test)
    today = datetime.now(timezone.utc).astimezone(auto.TZ).date().isoformat()
    days: dict[str, int] = {}
    sent_now = []
    for it in store.by_route("email"):
        if it["status"] != "sent":
            continue
        day = auto.local_day(it["updated_at"])
        if day == today:
            sent_now.append(mail_card(it))
        else:
            days[day] = days.get(day, 0) + 1
    nxt = auto.next_at(store)
    return {"auto": auto.on(store), "cap": auto.DAILY_CAP, "hours": list(auto.HOURS), "gap": list(auto.GAP),
            "gmail": Path(cfg.token).exists(), "sent_today": len(sent_now),
            "next_at": nxt.isoformat() if nxt else None,
            "sending": [mail_card(i) for i in store.by_route("email") if i["status"] == "sending"],
            "review": [mail_card(i, i["why"]) for i in review], "queue": [mail_card(i) for i in queue],
            "dropped": [mail_card(i) for i in store.by_route("email") if i["status"] == "dropped"][:60],
            "today": sorted(sent_now, key=lambda c: c["at"], reverse=True),
            "days": [{"day": d, "n": n} for d, n in sorted(days.items(), reverse=True)]}


@app.get("/api/emails/day/{day}", dependencies=[Depends(session)])
def emails_day(day: str):
    cards = [mail_card(i) for i in store.by_route("email") if i["status"] == "sent" and auto.local_day(i["updated_at"]) == day]
    return sorted(cards, key=lambda c: c["at"], reverse=True)


@app.post("/api/emails/{item_id}/approve", dependencies=[Depends(session)])
def emails_approve(item_id: int):
    """The person says send it: it joins the queue (only hard problems, like a broken address, still stop it)."""
    it = need(item_id)
    if it["route"] != "email" or it["status"] not in ("ready", "failed"):
        raise HTTPException(409, "this one cannot be approved")
    if not store.save_data(item_id, {**it["data"], "approved": True}):
        raise HTTPException(409, "this one can no longer be edited")
    return {"ok": True}


@app.post("/api/emails/{item_id}/restore", dependencies=[Depends(session)])
def emails_restore(item_id: int):
    it = need(item_id)
    if it["route"] != "email" or it["status"] != "dropped":
        raise HTTPException(409, "nothing to restore")
    store.finish(item_id, "ready", "restored by the person")
    return {"ok": True}


@app.put("/api/emails/auto", dependencies=[Depends(session)])
async def emails_auto(request: Request):
    auto.set_on(store, bool((await request.json()).get("on")))
    return {"auto": auto.on(store)}


@app.on_event("startup")
def start():
    threading.Thread(target=worker.loop, args=(cfg, store, pem), daemon=True).start()
    threading.Thread(target=auto.loop, args=(cfg, store, worker.send, worker.is_test), daemon=True).start()


@app.get("/")
def index():
    # The CDN keeps .js and .css for hours whatever we send, so each version gets its own URL.
    version = hashlib.sha256((WEB / "app.js").read_bytes() + (WEB / "app.css").read_bytes()).hexdigest()[:10]
    # The app shell must never be reused: it carries the asset hashes, so a stale copy pins the phone to an old
    # version (several "the phone shows the old view" rounds came from this). no-store = always refetch the shell.
    return HTMLResponse((WEB / "index.html").read_text().replace("?v=2", f"?v={version}"),
                        headers={"Cache-Control": "no-store, max-age=0"})


@app.get("/sw.js")
def service_worker():
    return FileResponse(WEB / "sw.js", media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=WEB), name="web")
