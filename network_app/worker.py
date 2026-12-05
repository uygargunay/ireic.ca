"""Run periodically with python -m network_app.worker. SMTP acceptance is not inbox delivery."""
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .app import ADDRESS, SENDER, database, initialize, link, now


def message_for(db, job):
    member = db.execute("SELECT * FROM members WHERE id=?", (job["member"],)).fetchone()
    if member["generation"] != job["generation"]:
        return
    kind = job["kind"]
    if kind == "confirm":
        if member["active"] or member["pending"] != job["nonce"] or now()-member["requested"] > 86400:
            return
        subject = "Confirm your IREI Network subscription"
        body = "Confirm your email address within 24 hours:\n" + link(member,"confirm",job["nonce"])
    elif not member["active"]:
        return
    elif kind == "access":
        subject = "Your IREI Network links"
        body = "Use the personal links below to update your details."
    else:
        campaign = db.execute("SELECT * FROM campaigns WHERE id=?", (job["campaign"],)).fetchone()
        if campaign["topic"] not in json.loads(member["topics"]):
            return
        subject, body = campaign["subject"], campaign["body"]
    msg = EmailMessage()
    msg["From"] = "IREI Network <"+SENDER+">"
    msg["Reply-To"] = SENDER
    msg["To"] = member["email"]
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="ireic.ca")
    links = [label+"\n"+link(member, action) for label, action in
             [("Update my profile","profile"),("Manage my communication preferences","preferences"),
              ("Unsubscribe","unsubscribe")]]
    msg.set_content("\n\n".join([body, *links, "Impact Real Estate Infrastructure Canada Corp.\n"+ADDRESS+"\n"+SENDER]))
    return msg


def deliver(msg):
    host = os.environ["NETWORK_SMTP_HOST"]
    mode = os.environ.get("NETWORK_SMTP_MODE","starttls")
    port = int(os.environ.get("NETWORK_SMTP_PORT",465 if mode=="tls" else 587))
    if mode == "tls":
        client = smtplib.SMTP_SSL(host,port,timeout=15,context=ssl.create_default_context())
    elif mode == "starttls" or (mode=="local" and host in {"localhost","127.0.0.1","::1"}):
        client = smtplib.SMTP(host,port,timeout=15)
    else:
        raise ValueError("Configure STARTTLS or implicit TLS for external SMTP.")
    try:
        if mode == "starttls":
            client.starttls(context=ssl.create_default_context())
        if os.environ.get("NETWORK_SMTP_USER"):
            client.login(os.environ["NETWORK_SMTP_USER"],os.environ["NETWORK_SMTP_PASSWORD"])
        client.send_message(msg)
    finally:
        client.close()


def send_one():
    with database() as db:
        db.execute("UPDATE deliveries SET status='uncertain' WHERE status='sending' AND updated<?",(now()-600,))
        job = db.execute("""SELECT * FROM deliveries WHERE status='queued'
                            OR (status='retry' AND updated<?) ORDER BY id LIMIT 1""",(now()-300,)).fetchone()
        if not job:
            return False
        db.execute("UPDATE deliveries SET status='sending',attempts=attempts+1,updated=? WHERE id=?", (now(),job["id"]))
    # Check consent and topic after claiming, immediately before SMTP handoff.
    with database() as db:
        msg = message_for(db,job)
    status = "skipped"
    if msg:
        try:
            deliver(msg)
            status = "accepted"
        except (smtplib.SMTPResponseException,smtplib.SMTPRecipientsRefused) as exc:
            code = exc.smtp_code if hasattr(exc,"smtp_code") else next(iter(exc.recipients.values()))[0]
            status = "retry" if 400<=code<500 and job["attempts"]<3 else "failed"
        except (ConnectionRefusedError,TimeoutError,OSError,smtplib.SMTPException):
            # A lost acknowledgement can follow a successful SMTP handoff.
            status = "uncertain"
    with database() as db:
        db.execute("UPDATE deliveries SET status=?,updated=? WHERE id=?", (status,now(),job["id"]))
    return True


if __name__ == "__main__":
    initialize()
    for _ in range(int(os.environ.get("NETWORK_BATCH_SIZE",50))):
        if not send_one():
            break
