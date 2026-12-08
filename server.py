"""Campus Borrow local HTTP server. Run with Python 3.10 or later."""

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import timedelta
from email.message import EmailMessage
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import campus_store as store
import workflows

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
HOST = os.getenv("CAMPUS_HOST", "127.0.0.1")
PORT = int(os.getenv("CAMPUS_PORT") or os.getenv("PORT") or "8000")
CONFIGURED_DOMAIN = os.getenv("CAMPUS_DOMAIN", "").strip().lower().lstrip("@")
DOMAIN = CONFIGURED_DOMAIN or "rvce.edu.in"
ADMIN_EMAIL = os.getenv("CAMPUS_ADMIN_EMAIL", "").strip().lower()
PUBLIC_ORIGIN = os.getenv("CAMPUS_PUBLIC_ORIGIN", "").rstrip("/")
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_MODE = os.getenv("SMTP_MODE", "starttls").lower()
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
# Render's free tier blocks outbound SMTP, so mail can go through an HTTPS hook
# instead, such as the Google Apps Script in mail_webhook.gs.
MAIL_WEBHOOK_URL = os.getenv("MAIL_WEBHOOK_URL", "").strip()
MAIL_WEBHOOK_SECRET = os.getenv("MAIL_WEBHOOK_SECRET", "")
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
COOKIE = "campus_session"
PHOTO_LIMIT = 2 * 1024 * 1024
MAX_BODY = 15 * 1024 * 1024
SESSION_DAYS = 14


def is_loopback(address):
    if address == "localhost":
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


DEMO = is_loopback(HOST) and not PUBLIC_ORIGIN and os.getenv("CAMPUS_DEMO", "1") == "1"
DB_PATH = Path(os.getenv("CAMPUS_DB", ROOT / ".campus" / ("demo.sqlite3" if DEMO else "production.sqlite3")))
CONFIG = {"demo": DEMO, "collegeDomain": DOMAIN, "otpAvailable": bool((SMTP_HOST and SMTP_FROM) or MAIL_WEBHOOK_URL),
          "googleClientId": GOOGLE_CLIENT_ID}


class RequestError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def send_email_by_webhook(email, subject, body):
    payload = json.dumps({"secret": MAIL_WEBHOOK_SECRET, "to": email, "subject": subject, "body": body}).encode()
    request = urllib.request.Request(MAIL_WEBHOOK_URL, payload, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        text = response.read().decode("utf-8", "replace")
    try:
        result = json.loads(text)
    except ValueError:
        result = {}
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise OSError(f"The mail hook refused the message: {str(result.get('error', 'unexpected reply'))[:80]}")


def send_email(email, subject, body):
    if not CONFIG["otpAvailable"]:
        raise RequestError("College email verification is unavailable. Email delivery is not configured.", 503)
    if MAIL_WEBHOOK_URL:
        return send_email_by_webhook(email, subject, body)
    message = EmailMessage()
    message["From"] = SMTP_FROM
    message["To"] = email
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    default_port = {"starttls": 587, "ssl": 465, "plain": 25}[SMTP_MODE]
    port = int(os.getenv("SMTP_PORT", str(default_port)))
    if SMTP_MODE == "ssl":
        connection = smtplib.SMTP_SSL(SMTP_HOST, port, timeout=10, context=context)
    else:
        connection = smtplib.SMTP(SMTP_HOST, port, timeout=10)
    with connection as smtp:
        if SMTP_MODE == "starttls":
            smtp.starttls(context=context)
        if SMTP_USER:
            smtp.login(SMTP_USER, os.getenv("SMTP_PASSWORD", ""))
        smtp.send_message(message)


def text_field(data, key, limit, required=True, default=""):
    value = data.get(key, default)
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise RequestError(f"Enter a valid {key} of up to {limit} characters.")
    return value.strip()


def school_email(data):
    email = text_field(data, "email", 254).lower()
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@" + re.escape(DOMAIN), email):
        raise RequestError(f"Use your @{DOMAIN} college email address.")
    return email


def session_user(db, token):
    if not token:
        return None
    row = db.execute(
        """SELECT users.* FROM sessions JOIN users ON users.id=sessions.userId
        WHERE token=? AND expiresAt>?""",
        (hashlib.sha256(token.encode()).hexdigest(), store.stamp()),
    ).fetchone()
    return dict(row) if row else None


def start_session(db, user_id, previous_token):
    token = secrets.token_urlsafe(32)
    if previous_token:
        db.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256(previous_token.encode()).hexdigest(),))
    db.execute("DELETE FROM sessions WHERE expiresAt<=?", (store.stamp(),))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (
        hashlib.sha256(token.encode()).hexdigest(), user_id,
        store.stamp(store.now() + timedelta(days=SESSION_DAYS)),
    ))
    return token


def prepare_otp(db, data):
    email = school_email(data)
    previous = db.execute("SELECT issuedAt FROM otp WHERE email=?", (email,)).fetchone()
    if previous and previous["issuedAt"] > store.stamp(store.now() - timedelta(seconds=60)):
        raise RequestError("Please wait a minute before requesting another code.", 429)
    previous_count = db.execute("SELECT COUNT(*) FROM otp WHERE issuedAt>?", (
        store.stamp(store.now() - timedelta(minutes=1)),
    )).fetchone()[0]
    if previous_count >= 30:
        raise RequestError("Email verification is busy. Please try again in a minute.", 429)
    code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_hex(16)
    digest = salt + ":" + hashlib.pbkdf2_hmac("sha256", code.encode(), bytes.fromhex(salt), 150_000).hex()
    db.execute(
        """INSERT INTO otp (email,digest,issuedAt,expiresAt,attempts) VALUES (?,?,?,?,0)
        ON CONFLICT(email) DO UPDATE SET
        digest=excluded.digest,issuedAt=excluded.issuedAt,expiresAt=excluded.expiresAt,attempts=0""",
        (email, digest, store.stamp(), store.stamp(store.now() + timedelta(minutes=10))),
    )
    return email, code, digest


def verify_otp(db, data):
    email = school_email(data)
    code = text_field(data, "code", 6)
    record = db.execute("SELECT * FROM otp WHERE email=?", (email,)).fetchone()
    if not record or record["expiresAt"] <= store.stamp() or record["attempts"] >= 5:
        return None
    salt, digest = record["digest"].split(":")
    candidate = hashlib.pbkdf2_hmac("sha256", code.encode(), bytes.fromhex(salt), 150_000).hex()
    if not hmac.compare_digest(candidate, digest):
        db.execute("UPDATE otp SET attempts=attempts+1 WHERE email=?", (email,))
        return None
    db.execute("DELETE FROM otp WHERE email=?", (email,))
    name = text_field(data, "name", 80, required=False)
    profile = [text_field(data, key, 80, required=False) for key in ("branch", "year", "residence")]
    return find_or_create_user(db, email, name, profile)


def find_or_create_user(db, email, name="", profile=("", "", "")):
    user = db.execute("SELECT id,role FROM users WHERE email=?", (email,)).fetchone()
    if user:
        if email == ADMIN_EMAIL and user["role"] != "admin":
            db.execute("UPDATE users SET role='admin' WHERE id=?", (user["id"],))
        return user["id"]
    user_id = secrets.token_hex(12)
    role = "admin" if email == ADMIN_EMAIL else "member"
    db.execute(
        "INSERT INTO users (id,name,email,role,verified,createdAt,branch,year,residence) VALUES (?,?,?,?,1,?,?,?,?)",
        (user_id, (name or email.split("@")[0])[:80], email, role, store.stamp(), *profile),
    )
    return user_id


def verify_google_credential(data):
    """Check a Google sign-in token and return the college email and name it vouches for."""
    if not GOOGLE_CLIENT_ID:
        raise RequestError("Google sign-in is not configured.", 503)
    credential = data.get("credential")
    if not isinstance(credential, str) or not 20 < len(credential) < 8192:
        raise RequestError("The Google sign-in response was invalid.")
    url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": credential})
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            claims = json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise RequestError("Google could not confirm this sign-in. Please try again.", 401) from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise RequestError("Google sign-in is unreachable right now. Please try again.", 503) from error
    email = str(claims.get("email", "")).lower()
    if (claims.get("aud") != GOOGLE_CLIENT_ID or claims.get("iss") not in GOOGLE_ISSUERS
            or str(claims.get("email_verified")).lower() != "true"
            or int(claims.get("exp", 0)) < time.time()):
        raise RequestError("Google could not confirm this sign-in. Please try again.", 401)
    if claims.get("hd") != DOMAIN or not email.endswith("@" + DOMAIN):
        raise RequestError(f"Sign in with your @{DOMAIN} college Google account.", 403)
    return email, str(claims.get("name", ""))[:80]


def save_photo(db, value, private=False):
    if not isinstance(value, str):
        raise RequestError("Use a JPEG, PNG, or WebP image.")
    existing = re.fullmatch(r"/media/([a-f0-9]{32})", value)
    if existing and not private and db.execute("SELECT 1 FROM media WHERE id=? AND private=0", (existing[1],)).fetchone():
        return value
    match = re.fullmatch(r"data:(image/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=]+)", value)
    if not match or len(match[2]) > 4 * ((PHOTO_LIMIT + 2) // 3):
        raise RequestError("Use a JPEG, PNG, or WebP image of up to 2 MB.")
    try:
        raw = base64.b64decode(match[2], validate=True)
    except binascii.Error as error:
        raise RequestError("The image data is invalid.") from error
    mime = match[1]
    signatures = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n", "image/webp": b"RIFF"}
    if len(raw) > PHOTO_LIMIT or not raw.startswith(signatures[mime]) or (
        mime == "image/webp" and raw[8:12] != b"WEBP"
    ):
        raise RequestError("The uploaded file does not match its image format.")
    image_id = secrets.token_hex(16)
    db.execute("INSERT INTO media VALUES (?,?,?,?)", (image_id, raw, mime, private))
    return f"/media/{image_id}"


def listing_action(db, user, action, data):
    listing_id = data.get("id") if action != "create-listing" else secrets.token_hex(12)
    old = db.execute("SELECT * FROM listings WHERE id=?", (str(listing_id),)).fetchone()
    if action != "create-listing":
        if not old:
            raise RequestError("Listing not found.", 404)
        if old["ownerId"] != user["id"] and user["role"] != "admin":
            raise RequestError("You can only manage your own listings.", 403)
    if old and old["status"] == "reserved":
        loan = db.execute(
            "SELECT 1 FROM loans WHERE itemId=? AND status IN ('accepted','borrowed')", (listing_id,),
        ).fetchone()
        if loan:
            raise RequestError("Close the active loan before changing this listing.", 409)
    if action in ("update-listing-status", "delete-listing"):
        status = "archived" if action == "delete-listing" else data.get("status")
        if status not in ("available", "reserved", "archived"):
            raise RequestError("Choose a valid listing status.")
        db.execute("UPDATE listings SET status=?,updatedAt=? WHERE id=?", (status, store.stamp(), listing_id))
        return {"id": listing_id}
    old = dict(old) if old else {}
    payload = old | data
    title = text_field(payload, "title", 100)
    description = text_field(payload, "description", 2000)
    condition = text_field(payload, "condition", 40)
    try:
        max_days = int(payload.get("maxDays"))
        if isinstance(payload.get("maxDays"), bool) or float(payload.get("maxDays")) != max_days:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise RequestError("Enter a whole-number loan duration.")
    if not 1 <= max_days <= 90:
        raise RequestError("Choose a loan duration between 1 and 90 days.")
    deposit = payload.get("depositPoints", 10)
    if isinstance(deposit, bool) or not isinstance(deposit, (int, str)) or not str(deposit).strip().isdigit():
        raise RequestError(f"Enter a deposit of 0 to {workflows.MAX_DEPOSIT} trust points.")
    deposit = int(deposit)
    if not 0 <= deposit <= workflows.MAX_DEPOSIT:
        raise RequestError(f"Enter a deposit of 0 to {workflows.MAX_DEPOSIT} trust points.")
    category_id = text_field(payload, "categoryId", 64)
    spot_id = text_field(payload, "spotId", 64)
    if not db.execute("SELECT 1 FROM categories WHERE id=?", (category_id,)).fetchone():
        raise RequestError("Choose an existing category.")
    if not db.execute("SELECT 1 FROM spots WHERE id=?", (spot_id,)).fetchone():
        raise RequestError("Choose an existing pickup spot.")
    photos = data.get("photos", json.loads(old.get("photos", "[]")))
    if not isinstance(photos, list) or len(photos) > 5:
        raise RequestError("Choose up to five listing photos.")
    encoded_photos = json.dumps([save_photo(db, value) for value in photos])
    if old:
        db.execute(
            """UPDATE listings SET title=?,description=?,maxDays=?,categoryId=?,spotId=?,
            condition=?,photos=?,depositPoints=?,updatedAt=? WHERE id=?""",
            (title, description, max_days, category_id, spot_id, condition, encoded_photos, deposit,
             store.stamp(), listing_id),
        )
    else:
        db.execute(
            """INSERT INTO listings
            (id,ownerId,title,description,maxDays,categoryId,spotId,condition,photos,depositPoints,createdAt,updatedAt)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (listing_id, user["id"], title, description, max_days, category_id,
             spot_id, condition, encoded_photos, deposit, store.stamp(), store.stamp()),
        )
    return {"id": listing_id}


def admin_action(db, user, action, data):
    if user["role"] != "admin":
        raise RequestError("Administrator access is required.", 403)
    if action in ("set-user-status", "set-user-verification"):
        user_id = text_field(data, "id", 64)
        target = db.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if not target:
            raise RequestError("User not found.", 404)
        if target["role"] == "admin":
            raise RequestError("Administrator accounts are protected.", 403)
        if action == "set-user-status":
            status = data.get("status")
            if status not in ("active", "suspended"):
                raise RequestError("Choose a valid user status.")
            db.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
        else:
            if not isinstance(data.get("verified"), bool):
                raise RequestError("Choose whether the user is verified.")
            db.execute("UPDATE users SET verified=? WHERE id=?", (data["verified"], user_id))
        return {"id": user_id}
    name = text_field(data, "name", 100)
    target_id = text_field(data, "id", 64) if action.startswith("update-") else secrets.token_hex(8)
    if action.endswith("-spot"):
        description = text_field(data, "description", 300, required=False)
        if action == "create-spot":
            db.execute("INSERT INTO spots VALUES (?,?,?)", (target_id, name, description))
        elif not db.execute("UPDATE spots SET name=?,description=? WHERE id=?", (name, description, target_id)).rowcount:
            raise RequestError("Pickup spot not found.", 404)
    elif action == "create-category":
        db.execute("INSERT INTO categories VALUES (?,?)", (target_id, name))
    elif not db.execute("UPDATE categories SET name=? WHERE id=?", (name, target_id)).rowcount:
        raise RequestError("Category not found.", 404)
    return {"id": target_id}


def member_action(db, user, action, data):
    if not user:
        raise RequestError("Sign in to continue.", 401)
    if user["status"] != "active" or not user["verified"]:
        raise RequestError("Your account must be active and verified to continue.", 403)
    if action in ("create-listing", "update-listing", "update-listing-status", "delete-listing"):
        return listing_action(db, user, action, data)
    if action == "update-profile":
        current = user | data
        fields = [text_field(current, key, 80, required=key == "name") for key in ("name", "branch", "year", "residence")]
        bio = text_field(current, "bio", 1000, required=False)
        usn = re.sub(r"\s+", "", text_field(current, "usn", 20, required=False) or "").upper()
        if usn and not re.fullmatch(r"[0-9A-Z]{8,12}", usn):
            raise RequestError("Enter your USN as printed on your college ID, such as 1RV24CS001.")
        if usn and db.execute("SELECT 1 FROM users WHERE usn=? AND id!=?", (usn, user["id"])).fetchone():
            raise RequestError("That USN is already linked to another account. Contact a moderator if it is yours.")
        avatar = save_photo(db, current["avatar"]) if current["avatar"] else ""
        db.execute("UPDATE users SET name=?,branch=?,year=?,residence=?,bio=?,avatar=?,usn=? WHERE id=?",
                   (*fields, bio, avatar, usn, user["id"]))
        return {"id": user["id"]}
    if action in ("set-user-status", "set-user-verification", "create-category", "update-category",
                  "create-spot", "update-spot"):
        return admin_action(db, user, action, data)
    result = workflows.action(db, user, data, lambda value: save_photo(db, value, private=True))
    if result is None:
        raise RequestError("Unknown action.", 404)
    return result
 

class Handler(BaseHTTPRequestHandler):
    server_version = "CampusBorrow"

    def allowed_host(self):
        host = self.headers.get("Host", "")
        if not host or any(character in host for character in "/\\@?#"):
            return False
        if PUBLIC_ORIGIN:
            return host.lower() == urlsplit(PUBLIC_ORIGIN).netloc.lower()
        try:
            hostname = urlsplit(f"http://{host}").hostname
        except ValueError:
            return False
        if is_loopback(HOST):
            return hostname is not None and is_loopback(hostname)
        return hostname is not None

    def send_bytes(self, content, mime, status=200, token=None, max_age=0):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", f"private, max-age={max_age}" if max_age else "no-store")
        if token is not None:
            set_cookie = cookies.SimpleCookie()
            set_cookie[COOKIE] = token
            set_cookie[COOKIE]["httponly"] = True
            set_cookie[COOKIE]["samesite"] = "Lax"
            set_cookie[COOKIE]["path"] = "/"
            set_cookie[COOKIE]["max-age"] = SESSION_DAYS * 86400 if token else 0
            if PUBLIC_ORIGIN.startswith("https://"):
                set_cookie[COOKIE]["secure"] = True
            self.send_header("Set-Cookie", set_cookie[COOKIE].OutputString())
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_json(self, payload, status=200, token=None):
        self.send_bytes(json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", status, token)

    def read_token(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return ""
        return jar[COOKIE].value if COOKIE in jar else ""

    def app_state(self, db, user):
        demo = DEMO and is_loopback(self.client_address[0])
        eligible = user if user and user["status"] == "active" and user["verified"] else None
        state = store.base_state(db, eligible, CONFIG | {"demo": demo})
        if user and not eligible:
            state["user"] = store.public_user(user, user)
        state.update(workflows.state(db, eligible))
        records = state.pop("records", {})
        for row in state.get("users", []):
            row["record"] = records.get(row["id"], {"onTime": 0, "late": 0, "lost": 0})
        if state.get("user"):
            state["user"]["record"] = records.get(state["user"]["id"], {"onTime": 0, "late": 0, "lost": 0})
        return state

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path == "/healthz":
            return self.health()
        if not self.allowed_host():
            return self.send_json({"error": "Invalid request host."}, 403)
        try:
            path = urlsplit(self.path).path
        except ValueError:
            return self.send_json({"error": "Invalid URL."}, 400)
        if path == "/api/state":
            with closing(store.connect(DB_PATH)) as db:
                db.execute("BEGIN")
                return self.send_json(self.app_state(db, session_user(db, self.read_token())))
        if path.startswith("/api/"):
            return self.send_json({"error": "Not found."}, 404)
        media = re.fullmatch(r"/media/([a-f0-9]{32})", path)
        if media:
            return self.serve_media(path, media[1])
        target = (WEB / path.lstrip("/")).resolve()
        if not target.is_relative_to(WEB.resolve()) or "\\" in path:
            return self.send_json({"error": "Not found."}, 404)
        if not target.is_file():
            if "." in target.name and path != "/":
                return self.send_json({"error": "Not found."}, 404)
            target = WEB / "index.html"
        if not target.is_file():
            return self.send_json({"error": "The web frontend is unavailable."}, 503)
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if mime.startswith("text/"):
            mime += "; charset=utf-8"
        self.send_bytes(target.read_bytes(), mime)

    def health(self):
        """A cheap check for uptime pingers. It also confirms the database answers."""
        try:
            with closing(store.connect(DB_PATH)) as db:
                db.execute("SELECT 1").fetchone()
        except Exception as error:
            self.log_error("Health check failed: %s", type(error).__name__)
            return self.send_bytes(b"database unavailable", "text/plain; charset=utf-8", 503)
        self.send_bytes(b"ok", "text/plain; charset=utf-8")

    def log_message(self, format, *args):
        if self.path != "/healthz":
            super().log_message(format, *args)

    def serve_media(self, path, media_id):
        with closing(store.connect(DB_PATH)) as db:
            record = db.execute("SELECT data,mime,private FROM media WHERE id=?", (media_id,)).fetchone()
            if record and record["private"]:
                user = session_user(db, self.read_token())
                allowed = user and user["verified"] and user["status"] == "active" and db.execute(
                    """SELECT 1 FROM loan_photos JOIN loans ON loans.id=loan_photos.loanId
                    WHERE loan_photos.url=? AND (?='admin' OR ? IN (lenderId, borrowerId))""",
                    (path, user["role"], user["id"]),
                ).fetchone()
                if not allowed:
                    record = None
            if not record:
                return self.send_json({"error": "Image not found."}, 404)
            self.send_bytes(record["data"], record["mime"])

    def do_POST(self):
        try:
            if not self.allowed_host():
                raise RequestError("Invalid request host.", 403)
            if urlsplit(self.path).path != "/api/action":
                raise RequestError("Not found.", 404)
            origin = self.headers.get("Origin")
            allowed_origin = PUBLIC_ORIGIN or f"http://{self.headers['Host']}"
            if origin and origin != allowed_origin:
                raise RequestError("Cross-site requests are unavailable.", 403)
            if self.headers.get_content_type() != "application/json":
                raise RequestError("Send an application/json request.", 415)
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise RequestError("Invalid content length.") from error
            if not 0 < content_length <= MAX_BODY:
                raise RequestError("The request is empty or too large.", 413)
            try:
                data = json.loads(self.rfile.read(content_length))
            except (ValueError, UnicodeDecodeError) as error:
                raise RequestError("The request body is not valid JSON.") from error
            if not isinstance(data, dict) or not isinstance(data.get("action"), str):
                raise RequestError("Choose an action.")
            self.perform_action(data)
        except RequestError as error:
            self.send_json({"error": str(error)}, error.status)
        except sqlite3.IntegrityError:
            self.send_json({"error": "That change conflicts with an existing record."}, 409)
        except ValueError as error:
            self.send_json({"error": str(error)}, 400)
        except Exception as error:
            self.log_error("Action failed: %s", type(error).__name__)
            self.send_json({"error": "The request could not be completed."}, 500)

    def perform_action(self, data):
        action = data["action"]
        previous_token = self.read_token()
        token, result, delivery, invalid = None, {}, None, False
        google = verify_google_credential(data) if action == "google-login" else None
        with closing(store.connect(DB_PATH)) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                user = session_user(db, previous_token)
                if action == "demo-login":
                    if not DEMO or not is_loopback(self.client_address[0]):
                        raise RequestError("Demo access is unavailable.", 403)
                    persona = data.get("persona", "")
                    if persona not in ("aisha", "arjun", "meera", "admin"):
                        raise RequestError("Choose a demo persona.")
                    token = start_session(db, persona, previous_token)
                elif action == "logout":
                    if previous_token:
                        db.execute("DELETE FROM sessions WHERE token=?",
                                   (hashlib.sha256(previous_token.encode()).hexdigest(),))
                    token = ""
                elif action == "request-otp":
                    if not CONFIG["otpAvailable"]:
                        raise RequestError("College email verification is unavailable. Email delivery is not configured.", 503)
                    delivery = prepare_otp(db, data)
                    result = {"sent": True}
                elif action == "google-login":
                    email, name = google
                    token = start_session(db, find_or_create_user(db, email, name), previous_token)
                elif action == "verify-otp":
                    user_id = verify_otp(db, data)
                    invalid = user_id is None
                    if not invalid:
                        token = start_session(db, user_id, previous_token)
                else:
                    result = member_action(db, user, action, data)
            if invalid:
                raise RequestError("The code is incorrect or expired.")
            if delivery:
                email, code, digest = delivery
                try:
                    send_email(email, "Your Campus Borrow sign-in code",
                               f"Your sign-in code is {code}. It expires in 10 minutes.")
                except (smtplib.SMTPException, OSError) as error:
                    db.execute("DELETE FROM otp WHERE email=? AND digest=?", (email, digest))
                    self.log_error("OTP delivery failed: %s", type(error).__name__)
                    raise RequestError("The code could not be delivered. Please retry in a moment.", 503) from error
            db.execute("BEGIN")
            user = session_user(db, previous_token if token is None else token)
            response = self.app_state(db, user) | {"result": result}
        self.send_json(response, token=token)


def run_reminders(stop):
    while not stop.is_set():
        try:
            with closing(store.connect(DB_PATH)) as db:
                workflows.reminders(db, send_email if CONFIG["otpAvailable"] else None)
        except Exception as error:
            print(f"Reminder check failed ({type(error).__name__}).", flush=True)
        stop.wait(60)


def main():
    if SMTP_MODE not in ("starttls", "ssl", "plain"):
        raise SystemExit("SMTP_MODE must be starttls, ssl, or plain.")
    if not DEMO and not (GOOGLE_CLIENT_ID or CONFIG["otpAvailable"]):
        print("Warning: set GOOGLE_CLIENT_ID, MAIL_WEBHOOK_URL or SMTP, or nobody can sign in.", flush=True)
    if MAIL_WEBHOOK_URL and not MAIL_WEBHOOK_SECRET:
        raise SystemExit("Set MAIL_WEBHOOK_SECRET to the secret in the mail hook script.")
    if not DEMO and not CONFIGURED_DOMAIN:
        raise SystemExit("Set CAMPUS_DOMAIN to the college-approved email domain for production.")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", DOMAIN):
        raise SystemExit("CAMPUS_DOMAIN must be a valid email domain.")
    if ADMIN_EMAIL and not ADMIN_EMAIL.endswith(f"@{DOMAIN}"):
        raise SystemExit("CAMPUS_ADMIN_EMAIL must be a member of CAMPUS_DOMAIN.")
    if PUBLIC_ORIGIN:
        origin = urlsplit(PUBLIC_ORIGIN)
        if origin.scheme not in ("http", "https") or not origin.hostname or origin.path or origin.query or origin.fragment:
            raise SystemExit("CAMPUS_PUBLIC_ORIGIN must be an HTTP(S) origin with no path.")
    store.initialize(DB_PATH, DEMO, DOMAIN)
    with closing(store.connect(DB_PATH)) as db:
        workflows.init_db(db)
        if DEMO:
            db.execute("BEGIN IMMEDIATE")
            with db:
                workflows.seed_demo(db)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    stop = threading.Event()
    threading.Thread(target=run_reminders, args=(stop,), daemon=True).start()
    print(f"Campus Borrow running at http://{HOST}:{server.server_port} ({'demo' if DEMO else 'production'}).", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()

