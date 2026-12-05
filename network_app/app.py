import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from flask import Flask, abort, redirect, render_template, send_from_directory, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer

ROOT = Path(__file__).resolve().parent
SENDER = "network@ireic.ca"
TOPICS = {"general": "IREI updates and announcements", "education": "Financial and investment education",
          "events": "Podcasts and events", "consultations": "Industry engagement and consultations",
          "opportunities": "Volunteer and collaboration opportunities"}
FIELDS = {"first_name": "First name", "last_name": "Last name", "organization": "Organization",
          "sector": "Sector", "location": "Location", "expertise": "Expertise",
          "background": "Professional background", "interests": "Interests"}
CONSENT = ("I agree to receive IREI Network emails from Impact Real Estate Infrastructure Canada Corp. "
           "These include IREI updates, financial and investment education, podcasts and events, "
           "consultations, and volunteer and collaboration opportunities. I can unsubscribe at any time.")
app = Flask(__name__, static_folder=None)
app.config.update(SECRET_KEY=os.environ["NETWORK_SECRET"], SESSION_COOKIE_NAME="irei_network",
                  SESSION_COOKIE_PATH="/network", SESSION_COOKIE_SECURE=True,
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=4), MAX_CONTENT_LENGTH=65536)
ORIGIN = os.environ["NETWORK_ORIGIN"].rstrip("/")
ADDRESS = os.environ["NETWORK_MAILING_ADDRESS"].strip()
DB = Path(os.environ["NETWORK_DB"]).resolve()
if len(app.secret_key) < 32 or not ADDRESS or urlsplit(ORIGIN).scheme != "https" or not urlsplit(ORIGIN).hostname:
    raise ValueError("Set a strong NETWORK_SECRET, HTTPS NETWORK_ORIGIN and physical mailing address.")
if DB.is_relative_to(ROOT.parent):
    raise ValueError("Store NETWORK_DB outside the website directory.")
# The private settings file lives beside the database, outside the website tree.
ADMIN_PASSWORD = os.environ.get("NETWORK_ADMIN_PASSWORD")
if ADMIN_PASSWORD is None:
    config_path = DB.parent / "network-settings.json"
    ADMIN_PASSWORD = json.loads(config_path.read_text(encoding="utf-8-sig")).get("admin_password")
if not isinstance(ADMIN_PASSWORD, str) or not ADMIN_PASSWORD.strip():
    raise ValueError("Set admin_password in the private network-settings.json file.")
signer = URLSafeTimedSerializer(app.secret_key, salt="network-member-v1")
now = lambda: int(time.time())


@contextmanager
def database():
    db = sqlite3.connect(DB, timeout=12, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def initialize():
    with database() as db:
        db.executescript((ROOT / "schema.sql").read_text())


def limited(db, key, maximum, seconds):
    bucket = hmac.new(app.secret_key.encode(), key.encode(), hashlib.sha256).hexdigest()
    db.execute("DELETE FROM limits WHERE expires<=?", (now(),))
    row = db.execute("SELECT count FROM limits WHERE bucket=?", (bucket,)).fetchone()
    if row and row[0] >= maximum:
        return True
    db.execute("INSERT INTO limits VALUES(?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1",
               (bucket, now()+seconds))
    return False


def page(view, **values):
    session.setdefault("csrf", secrets.token_urlsafe(32))
    return render_template("network.html", view=view, csrf=session["csrf"], topics=TOPICS,
                           fields=FIELDS, address=ADDRESS, consent=CONSENT, **values)


@app.before_request
def check_post():
    if request.method == "POST" and ("csrf" not in session or not hmac.compare_digest(
            session["csrf"].encode(), request.form.get("csrf", "").encode())):
        abort(403)


@app.after_request
def headers(response):
    response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                             "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                             "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
    return response


def link(member, action, nonce=None):
    payload = [member["id"], member["generation"], action, nonce]
    return ORIGIN + "/network/" + action + "/" + signer.dumps(payload)


def enqueue(db, member, kind, nonce=None):
    db.execute("INSERT INTO deliveries(member,generation,kind,nonce,updated) VALUES(?,?,?,?,?)",
               (member["id"], member["generation"], kind, nonce, now()))


@app.route("/network/join", methods=["GET", "POST"])
@app.route("/network/access", methods=["GET", "POST"])
def join():
    refresh = request.path.endswith("/access")
    if request.method == "GET":
        return page("access" if refresh else "join")
    try:
        email = validate_email(request.form.get("email",""), check_deliverability=False,
                               allow_smtputf8=False).ascii_email.lower()
    except EmailNotValidError:
        return page("message", message="Enter a valid email address and try again."), 400
    if not refresh and request.form.get("consent") != "yes":
        abort(400)
    result = "If this address is eligible, an email with your next step will arrive shortly."
    with database() as db:
        if limited(db, "requests:"+str(request.remote_addr), 50, 3600) or limited(db, "email:"+email, 1, 120):
            return page("message", message=result)
        if not refresh:
            db.execute("INSERT OR IGNORE INTO members(email) VALUES(?)", (email,))
        m = db.execute("SELECT * FROM members WHERE email=?", (email,)).fetchone()
        if m and m["active"]:
            enqueue(db, m, "access")
        elif m and not refresh:
            nonce = secrets.token_urlsafe(24)
            names = {k: request.form.get(k,"").strip()[:200] for k in ("first_name","last_name")}
            wording = CONSENT + " " + ADDRESS + " " + SENDER
            db.execute("UPDATE members SET pending=?,requested=?,pending_names=?,consent_text=? WHERE id=?",
                       (nonce, now(), json.dumps(names), wording, m["id"]))
            enqueue(db, m, "confirm", nonce)
    return page("message", message=result)


@app.route("/network/<any(confirm,profile,preferences,unsubscribe):action>/<token>", methods=["GET","POST"])
def member_page(action, token):
    age = {"confirm":86400, "profile":30*86400, "preferences":30*86400, "unsubscribe":None}[action]
    try:
        ident, generation, purpose, nonce = signer.loads(token, max_age=age)
    except BadSignature:
        return page("expired"), 410
    with database() as db:
        m = db.execute("SELECT * FROM members WHERE id=?", (ident,)).fetchone()
        if not m or purpose != action or generation != m["generation"]:
            return page("expired"), 410
        if action == "confirm" and (not nonce or nonce != m["pending"] or now()-m["requested"]>86400):
            return page("expired"), 410
        if action in ("profile","preferences") and not m["active"]:
            return page("message", message="Confirm your subscription first."), 409
        if request.method == "GET":
            return page(action, profile=json.loads(m["profile"]), selected=json.loads(m["topics"]))
        if action == "confirm":
            profile = json.loads(m["profile"])
            profile.update(json.loads(m["pending_names"]))
            db.execute("""UPDATE members SET active=1,pending=NULL,pending_names=NULL,
                       profile=?,topics='["general"]' WHERE id=?""", (json.dumps(profile),ident))
            for event, at in [("requested",m["requested"]),("confirmed",now())]:
                db.execute("INSERT INTO consent_log(member,event,at,source,wording) VALUES(?,?,?,?,?)",
                           (ident,event,at,"website signup",m["consent_text"]))
            return page("welcome", profile_link=link(m,"profile"))
        if action == "unsubscribe":
            db.execute("UPDATE members SET active=0,pending=NULL,pending_names=NULL,generation=generation+1 WHERE id=?", (ident,))
            db.execute("INSERT INTO consent_log(member,event,at,source,wording) VALUES(?,?,?,?,?)",
                       (ident,"unsubscribed",now(),"email link","All Network emails"))
            return page("message", message="You have unsubscribed from all IREI Network campaigns.")
        if action == "profile":
            values = {k:request.form.get(k,"").strip()[:500] for k in FIELDS}
            db.execute("UPDATE members SET profile=? WHERE id=?", (json.dumps(values),ident))
        else:
            chosen = [k for k in TOPICS if k in request.form.getlist("topics")]
            db.execute("UPDATE members SET topics=? WHERE id=?", (json.dumps(chosen),ident))
    return page("message", message="Your changes have been saved.")


@app.route("/network/admin/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        with database() as db:
            if limited(db, "login:"+str(request.remote_addr), 10, 900):
                return page("message", message="Please try again in 15 minutes."), 429
        if hmac.compare_digest(ADMIN_PASSWORD.encode(), request.form.get("password","").encode()):
            session.clear()
            session.permanent = True
            session["admin"] = True
            return redirect(url_for("admin"))
        return page("login", error="Login unsuccessful."), 401
    return page("login")


@app.post("/network/admin/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/network/admin/send-email", methods=["GET","POST"])
def admin():
    if not session.get("admin"):
        return redirect(url_for("login"))
    with database() as db:
        if request.method == "POST":
            topic = request.form.get("topic")
            subject = request.form.get("subject","").strip()
            body = request.form.get("body","").strip()
            key = request.form.get("request_key","")
            if topic not in TOPICS or not 0<len(subject)<=180 or any(ord(c)<32 for c in subject) or not 0<len(body)<=20000 or len(key)!=32:
                abort(400)
            campaign = db.execute("INSERT OR IGNORE INTO campaigns(request_key,topic,subject,body,created) VALUES(?,?,?,?,?)",
                                  (key,topic,subject,body,now()))
            if campaign.rowcount:
                db.execute("""INSERT INTO deliveries(member,generation,kind,campaign,updated)
                              SELECT m.id,m.generation,'campaign',?,? FROM members m WHERE m.active=1
                              AND EXISTS(SELECT 1 FROM json_each(m.topics) WHERE value=?)""",
                           (campaign.lastrowid,now(),topic))
            return redirect(url_for("admin"),code=303)
        counts = dict(db.execute("SELECT j.value,count(*) FROM members m,json_each(m.topics) j WHERE m.active=1 GROUP BY j.value"))
        history = list(db.execute("""SELECT c.id,c.subject,d.status,count(d.id) AS n FROM campaigns c
                    LEFT JOIN deliveries d ON d.campaign=c.id WHERE c.id IN
                    (SELECT id FROM campaigns ORDER BY id DESC LIMIT 20) GROUP BY c.id,d.status ORDER BY c.id DESC"""))
    return page("admin",counts=counts,history=history,key=secrets.token_hex(16))


@app.get("/network/admin/subscribers")
def subscribers():
    if not session.get("admin"):
        return redirect(url_for("login"))
    cursor = max(0, request.args.get("after", default=0, type=int))
    with database() as db:
        rows = list(db.execute("""SELECT id,email,profile,topics FROM members
                               WHERE active=1 AND id>? ORDER BY id LIMIT 51""", (cursor,)))
    members = [(r["email"], json.loads(r["profile"]), json.loads(r["topics"])) for r in rows[:50]]
    return page("subscribers", members=members, next_id=rows[49]["id"] if len(rows)>50 else None)

@app.get("/network/brand/logo.webp")
def brand_logo():
    return send_from_directory(ROOT.parent / "assets", "irei-logo.webp")
