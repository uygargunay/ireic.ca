"""Run with python -m unittest network_app.test_flow. Uses only a temporary DB and loopback SMTP."""
import os
import re
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from urllib.parse import urlsplit
from unittest.mock import patch
from pathlib import Path
import json
from aiosmtpd.controller import Controller


class Inbox:
    def __init__(self):
        self.messages = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(BytesParser(policy=policy.default).parsebytes(envelope.content))
        return "250 accepted"


class Flow(unittest.TestCase):
    def test_subscription_and_campaign(self):
        from socket import socket
        with socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        inbox = Inbox()
        smtp = Controller(inbox,hostname="127.0.0.1",port=port)
        smtp.start()
        self.addCleanup(smtp.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, NETWORK_DB=tmp.name+"/test.sqlite",
                         NETWORK_ORIGIN="https://localhost",NETWORK_SECRET="test"*16,
                         NETWORK_MAILING_ADDRESS="Test mailing address",NETWORK_SMTP_HOST="127.0.0.1",
                         NETWORK_SMTP_MODE="local",NETWORK_SMTP_PORT=str(port),NETWORK_SMTP_USER="")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NETWORK_ADMIN_PASSWORD", None)
        (Path(tmp.name) / "network-settings.json").write_text(json.dumps({"admin_password":"test-password"}))
        from .app import app, database, initialize
        from .worker import send_one
        initialize()
        client = app.test_client()

        def get(path):
            return client.get(path,base_url="https://localhost")

        def post(path, data):
            html = get(path).text
            csrf = re.search(r'name="csrf" value="([^"]+)"',html)[1]
            return client.post(path,data={**data,"csrf":csrf},base_url="https://localhost")

        def email_link(action):
            body = inbox.messages[-1].get_content()
            return urlsplit(re.search(r'https://localhost/network/'+action+r'/[^\s]+',body)[0]).path

        def queue(topic):
            path = "/network/admin/send-email"
            key = re.search(r'name="request_key" value="([^"]+)"',get(path).text)[1]
            form = {"request_key":key,"topic":topic,"subject":"Test update","body":"Network news"}
            for _ in range(2):
                self.assertEqual(post(path,form).status_code,303)

        signup = {"email":"Member@Example.org","consent":"yes"}
        self.assertEqual(post("/network/join",{"email":signup["email"]}).status_code,400)
        self.assertEqual(post("/network/join",signup).status_code,200)
        post("/network/join",signup)
        self.assertTrue(send_one())
        confirm = email_link("confirm")
        self.assertEqual(get(confirm).status_code,200)
        with database() as db:
            self.assertEqual(db.execute("SELECT count(*),sum(active) FROM members").fetchone()[:],(1,0))
        self.assertIn("Skip for now",post(confirm,{}).text)
        self.assertEqual(get(confirm).status_code,410)
        self.assertEqual(get("/network/admin/send-email").status_code,302)
        self.assertEqual(post("/network/admin/login",{"password":"wrong"}).status_code,401)
        self.assertEqual(post("/network/admin/login",{"password":"test-password"}).status_code,302)
        queue("general")
        self.assertTrue(send_one())
        self.assertFalse(send_one())
        self.assertEqual(inbox.messages[-1]["Subject"],"Test update")
        pref, unsub = email_link("preferences"),email_link("unsubscribe")
        self.assertEqual(post(email_link("profile"),{"organization":"Housing society"}).status_code,200)
        self.assertIn("Housing society", get("/network/admin/subscribers").text)
        queue("general")
        post(pref,{"topics":"events"})
        self.assertTrue(send_one())
        self.assertEqual(len(inbox.messages),2)
        queue("events")
        post(unsub,{})
        self.assertTrue(send_one())
        self.assertEqual(len(inbox.messages),2)
        with database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM campaigns").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM consent_log").fetchone()[0],3)
            db.execute("DELETE FROM limits")
        post("/network/join",signup)
        self.assertTrue(send_one())
        post(email_link("confirm"),{})
        self.assertEqual(get(unsub).status_code,410)
        with database() as db:
            self.assertEqual(db.execute("SELECT count(*),sum(active) FROM members").fetchone()[:],(1,1))
