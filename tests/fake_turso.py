"""A stand-in for Turso's /v2/pipeline HTTP API, backed by a local SQLite file.

It exists only so the tests can exercise turso_db.py without a Turso account.
"""

import base64
import json
import secrets
import socket
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "base64": base64.b64encode(value).decode().rstrip("=")}
    return {"type": "text", "value": value}


def decode(value):
    kind = value["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(value["value"])
    if kind == "float":
        return float(value["value"])
    if kind == "blob":
        data = value["base64"]
        return base64.b64decode(data + "=" * (-len(data) % 4))
    return value["value"]


class FakeTurso:
    def __init__(self, path, token="test-token"):
        self.path, self.token, self.streams, self.lock = path, token, {}, threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def setup(self):
                super().setup()
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            def do_POST(self):
                if self.path != "/v2/pipeline" or self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self.reply(401, {"error": "unauthorized"})
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.reply(200, fake.pipeline(body))

            def reply(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def pipeline(self, body):
        baton = body.get("baton")
        with self.lock:
            db = self.streams.pop(baton, None) if baton else None
        if db is None:
            db = sqlite3.connect(self.path, timeout=15, isolation_level=None, check_same_thread=False)
        results, closed = [], False
        for request in body["requests"]:
            if request["type"] == "close":
                db.close()
                closed = True
                results.append({"type": "ok", "response": {"type": "close"}})
                continue
            stmt = request["stmt"]
            try:
                cursor = db.execute(stmt["sql"], [decode(arg) for arg in stmt.get("args", [])])
                rows = cursor.fetchall()
                results.append({"type": "ok", "response": {"type": "execute", "result": {
                    "cols": [{"name": column[0], "decltype": None} for column in cursor.description or []],
                    "rows": [[encode(value) for value in row] for row in rows],
                    "affected_row_count": cursor.rowcount if cursor.rowcount >= 0 else 0,
                    "last_insert_rowid": str(cursor.lastrowid) if cursor.lastrowid is not None else None,
                }}})
            except sqlite3.Error as error:
                code = "SQLITE_CONSTRAINT" if isinstance(error, sqlite3.IntegrityError) else "SQLITE_ERROR"
                results.append({"type": "error", "error": {"message": str(error), "code": code}})
        new_baton = None
        if not closed:
            new_baton = secrets.token_hex(8)
            with self.lock:
                self.streams[new_baton] = db
        return {"baton": new_baton, "base_url": None, "results": results}

    def stop(self):
        self.server.shutdown()
