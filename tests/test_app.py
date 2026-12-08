"""Tests for trust points, borrowing limits and the Turso client.

Run from the project folder with:  python -m unittest discover tests
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import closing
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import campus_store as store  # noqa: E402
import workflows  # noqa: E402
from fake_turso import FakeTurso  # noqa: E402


class TrustRules(unittest.TestCase):
    """Runs against a local SQLite file. A subclass repeats it through the Turso client."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.sqlite3")
        self.configure()
        store.initialize(self.path, True, "rvce.edu.in")
        with closing(store.connect(self.path)) as db:
            workflows.init_db(db)
            db.execute("BEGIN IMMEDIATE")
            with db:
                workflows.seed_demo(db)

    def configure(self):
        os.environ.pop("TURSO_DATABASE_URL", None)

    def tearDown(self):
        os.environ.pop("TURSO_DATABASE_URL", None)
        os.environ.pop("TURSO_AUTH_TOKEN", None)
        self.tmp.cleanup()

    def db(self):
        return closing(store.connect(self.path))

    def user(self, db, user_id):
        return dict(db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def act(self, user_id, **data):
        with self.db() as db:
            return workflows.action(db, self.user(db, user_id), data)

    def points(self, user_id):
        with self.db() as db:
            return db.execute("SELECT points FROM users WHERE id=?", (user_id,)).fetchone()["points"]

    def due(self, days=2):
        return (workflows.campus_today() + timedelta(days=days)).isoformat()

    def borrow(self, borrower, item, lender, due=None):
        loan = self.act(borrower, action="request_loan", itemId=item, dueDate=due or self.due())["loanId"]
        self.act(lender, action="accept_loan", loanId=loan)
        self.act(lender, action="handover", loanId=loan)
        return loan

    def test_deposit_held_and_returned_with_bonus(self):
        with self.db() as db:
            db.execute("UPDATE listings SET depositPoints=20 WHERE id='calculators-2'")
            owner = db.execute("SELECT ownerId FROM listings WHERE id='calculators-2'").fetchone()["ownerId"]
        borrower = "nina" if owner != "nina" else "sam"
        start, lender_start = self.points(borrower), self.points(owner)
        loan = self.borrow(borrower, "calculators-2", owner)
        self.assertEqual(self.points(borrower), start - 20)
        self.act(owner, action="return_loan", loanId=loan)
        self.assertEqual(self.points(borrower), start + workflows.ON_TIME_BONUS)
        self.assertEqual(self.points(owner), lender_start + workflows.LENDER_BONUS)

    def test_overdue_item_blocks_new_requests(self):
        loan = self.borrow("nina", "books-2", "meera" if self.owner("books-2") == "meera" else self.owner("books-2"))
        with self.db() as db:
            db.execute("UPDATE loans SET dueDate=? WHERE id=?", (self.due(-2), loan))
        with self.assertRaisesRegex(ValueError, "overdue"):
            self.act("nina", action="request_loan", itemId="boards-3", dueDate=self.due())

    def test_loan_limit(self):
        items = [row for row in self.available_items(exclude_owner="nina")][:3]
        for item_id, owner in items[:2]:
            self.borrow("nina", item_id, owner)
        with self.assertRaisesRegex(ValueError, "items on loan at a time"):
            self.act("nina", action="request_loan", itemId=items[2][0], dueDate=self.due())

    def test_usn_required(self):
        with self.db() as db:
            db.execute("UPDATE users SET usn='' WHERE id='nina'")
        item_id, _ = self.available_items(exclude_owner="nina")[0]
        with self.assertRaisesRegex(ValueError, "USN"):
            self.act("nina", action="request_loan", itemId=item_id, dueDate=self.due())

    def test_not_enough_points(self):
        with self.db() as db:
            db.execute("UPDATE users SET points=5 WHERE id='nina'")
        item_id, _ = self.available_items(exclude_owner="nina")[0]
        with self.assertRaisesRegex(ValueError, "10-point deposit"):
            self.act("nina", action="request_loan", itemId=item_id, dueDate=self.due())

    def test_late_return_costs_points(self):
        item_id, owner = self.available_items(exclude_owner="nina")[0]
        start, lender_start = self.points("nina"), self.points(owner)
        loan = self.borrow("nina", item_id, owner)
        with self.db() as db:
            db.execute("UPDATE loans SET dueDate=? WHERE id=?", (self.due(-1), loan))
        self.act(owner, action="return_loan", loanId=loan)
        penalty = workflows.LATE_PENALTY_PER_DAY
        self.assertEqual(self.points("nina"), start - penalty)
        self.assertEqual(self.points(owner), lender_start + penalty + workflows.LENDER_BONUS)

    def test_problem_on_return_holds_deposit_until_moderator_decides(self):
        item_id, owner = self.available_items(exclude_owner="nina")[0]
        start, lender_start = self.points("nina"), self.points(owner)
        loan = self.borrow("nina", item_id, owner)
        self.act(owner, action="return_loan", loanId=loan, issue="The screen is cracked.")
        self.assertEqual(self.points("nina"), start - 10)
        with self.db() as db:
            report = db.execute("SELECT id FROM workflow_reports WHERE loanId=?", (loan,)).fetchone()["id"]
        self.act("admin", action="resolve_report", reportId=report, resolution="Partial damage.", forfeitPoints="6")
        self.assertEqual(self.points("nina"), start - 6)
        self.assertEqual(self.points(owner), lender_start + 6)

    def test_lost_item(self):
        item_id, owner = self.available_items(exclude_owner="nina")[0]
        start = self.points("nina")
        loan = self.borrow("nina", item_id, owner)
        report = self.act(owner, action="report", loanId=loan, reason="Never returned.")["reportId"]
        self.act("admin", action="resolve_report", reportId=report, resolution="Lost.", forfeitPoints=10, markLost="on")
        with self.db() as db:
            self.assertEqual(db.execute("SELECT status FROM loans WHERE id=?", (loan,)).fetchone()["status"], "lost")
            self.assertEqual(db.execute("SELECT status FROM listings WHERE id=?", (item_id,)).fetchone()["status"], "archived")
        self.assertEqual(self.points("nina"), start - 10)

    def test_cancel_after_accept_refunds(self):
        item_id, owner = self.available_items(exclude_owner="nina")[0]
        start = self.points("nina")
        loan = self.act("nina", action="request_loan", itemId=item_id, dueDate=self.due())["loanId"]
        self.act(owner, action="accept_loan", loanId=loan)
        self.assertEqual(self.points("nina"), start - 10)
        self.act("nina", action="cancel_loan", loanId=loan)
        self.assertEqual(self.points("nina"), start)

    def test_state_includes_trust(self):
        with self.db() as db:
            state = workflows.state(db, self.user(db, "aisha"))
        self.assertIn("points", state["trust"])
        self.assertTrue(all("borrowerRecord" in loan for loan in state["loans"]))

    def owner(self, item_id):
        with self.db() as db:
            return db.execute("SELECT ownerId FROM listings WHERE id=?", (item_id,)).fetchone()["ownerId"]

    def available_items(self, exclude_owner):
        with self.db() as db:
            return [(row["id"], row["ownerId"]) for row in db.execute(
                "SELECT id,ownerId FROM listings WHERE status='available' AND ownerId NOT IN (?, 'admin') ORDER BY id",
                (exclude_owner,))]


class TrustRulesOverTurso(TrustRules):
    def configure(self):
        self.fake = FakeTurso(self.path)
        os.environ["TURSO_DATABASE_URL"] = self.fake.url
        os.environ["TURSO_AUTH_TOKEN"] = self.fake.token

    def tearDown(self):
        self.fake.stop()
        super().tearDown()

    def test_rows_blobs_and_errors(self):
        import sqlite3
        with self.db() as db:
            db.execute("INSERT INTO media VALUES (?,?,?,?)", ("abc", b"\x00\x01binary\xff", "image/png", 0))
            row = db.execute("SELECT * FROM media WHERE id=?", ("abc",)).fetchone()
            self.assertEqual(row["data"], b"\x00\x01binary\xff")
            self.assertEqual(dict(row)["mime"], "image/png")
            self.assertEqual(row[0], "abc")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO media VALUES (?,?,?,?)", ("abc", b"", "image/png", 0))
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM media WHERE id='abc'")
            db.rollback()
            self.assertIsNotNone(db.execute("SELECT 1 FROM media WHERE id='abc'").fetchone())


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ServerOverTurso(unittest.TestCase):
    """Starts server.py against the fake Turso API and walks a borrow over HTTP."""

    def test_http_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeTurso(os.path.join(tmp, "remote.sqlite3"))
            port = free_port()
            env = dict(os.environ, TURSO_DATABASE_URL=fake.url, TURSO_AUTH_TOKEN=fake.token,
                       CAMPUS_PORT=str(port), CAMPUS_DB=os.path.join(tmp, "unused.sqlite3"))
            process = subprocess.Popen([sys.executable, str(ROOT / "server.py")], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    try:
                        if urllib.request.urlopen(base + "/healthz").read() == b"ok":
                            break
                    except OSError:
                        time.sleep(0.1)
                cookie = ""

                def post(action, **data):
                    nonlocal cookie
                    request = urllib.request.Request(base + "/api/action", json.dumps({"action": action, **data}).encode(),
                                                     {"Content-Type": "application/json", "Cookie": cookie})
                    with urllib.request.urlopen(request) as response:
                        header = response.headers.get("Set-Cookie")
                        if header:
                            cookie = header.split(";")[0]
                        return json.loads(response.read())

                state = post("demo-login", persona="aisha")
                self.assertEqual(state["user"]["id"], "aisha")
                self.assertEqual(state["trust"]["points"], state["user"]["points"])
                item = next(row for row in state["listings"] if row["status"] == "available" and row["ownerId"] == "meera")
                due = (workflows.campus_today() + timedelta(days=1)).isoformat()
                state = post("request_loan", itemId=item["id"], dueDate=due)
                self.assertTrue(state["result"]["loanId"])
                post("demo-login", persona="meera")
                state = post("accept_loan", loanId=state["result"]["loanId"])
                loan = next(row for row in state["loans"] if row["itemId"] == item["id"])
                self.assertEqual(loan["depositStatus"], "held")
                self.assertEqual(loan["otherUsn"], "1RV23CS001")
            finally:
                process.terminate()
                process.wait(10)
                fake.stop()


class MailHookSignIn(unittest.TestCase):
    """Sends a sign-in code through a stand-in mail hook and signs in with it."""

    def test_otp_through_mail_hook(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        sent = []

        class Hook(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ok = data["secret"] == "hook-secret"
                if ok:
                    sent.append(data)
                body = json.dumps({"ok": ok}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        hook = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
        threading.Thread(target=hook.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as tmp:
            port = free_port()
            env = dict(os.environ, CAMPUS_PORT=str(port), CAMPUS_DB=os.path.join(tmp, "db.sqlite3"),
                       MAIL_WEBHOOK_URL=f"http://127.0.0.1:{hook.server_port}/exec",
                       MAIL_WEBHOOK_SECRET="hook-secret", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
            env.pop("TURSO_DATABASE_URL", None)
            process = subprocess.Popen([sys.executable, str(ROOT / "server.py")], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    try:
                        if urllib.request.urlopen(base + "/healthz").read() == b"ok":
                            break
                    except OSError:
                        time.sleep(0.1)

                def post(action, **data):
                    request = urllib.request.Request(base + "/api/action", json.dumps({"action": action, **data}).encode(),
                                                     {"Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        return json.loads(response.read()), response.headers.get("Set-Cookie")

                state, _ = post("request-otp", email="new.cs24@rvce.edu.in")
                self.assertTrue(state["config"]["otpAvailable"])
                codes = [mail for mail in sent if "sign-in code" in mail["subject"]]
                self.assertEqual(codes[0]["to"], "new.cs24@rvce.edu.in")
                code = codes[0]["body"].split("code is ")[1][:6]
                state, cookie = post("verify-otp", email="new.cs24@rvce.edu.in", code=code, name="New Student")
                self.assertEqual(state["user"]["name"], "New Student")
                self.assertEqual(state["user"]["points"], 100)
                self.assertIn("campus_session=", cookie)
            finally:
                process.terminate()
                process.wait(10)
                hook.shutdown()


if __name__ == "__main__":
    unittest.main()
