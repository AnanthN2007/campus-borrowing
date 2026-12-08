"""A small sqlite3-compatible client for a Turso (libSQL) database over its HTTP API.

The app was written against Python's sqlite3 module. Free hosts such as Render
wipe local files on every restart, so production keeps its data in Turso instead.
This module talks to Turso's documented ``/v2/pipeline`` endpoint with the
standard library only, and offers the parts of the sqlite3 connection API the
app uses: execute, executemany, executescript, commit, rollback, in_transaction,
``with connection:`` blocks, cursors and rows that work like ``sqlite3.Row``.

Each Connection keeps one server-side stream (identified by a "baton"), so
transactions, savepoints and PRAGMAs behave as they would on one SQLite
connection.
"""

import base64
import http.client
import json
import queue
import sqlite3
import threading
from urllib.parse import urlsplit


class Row:
    """A read-only row addressable by column name or position, like sqlite3.Row."""

    __slots__ = ("_columns", "_values", "_index")

    def __init__(self, columns, values, index):
        self._columns = columns
        self._values = values
        self._index = index

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._index[key]]

    def keys(self):
        return list(self._columns)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        return isinstance(other, Row) and self._columns == other._columns and self._values == other._values

    def __repr__(self):
        return f"Row({dict(zip(self._columns, self._values))!r})"


class Cursor:
    def __init__(self, columns=(), rows=(), rowcount=-1, lastrowid=None):
        self._columns = tuple(columns)
        index = {name: position for position, name in enumerate(self._columns)}
        self._rows = [Row(self._columns, tuple(values), index) for values in rows]
        self._position = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid
        self.description = tuple((name, None, None, None, None, None, None) for name in self._columns) or None

    def fetchone(self):
        if self._position >= len(self._rows):
            return None
        row = self._rows[self._position]
        self._position += 1
        return row

    def fetchall(self):
        rows = self._rows[self._position:]
        self._position = len(self._rows)
        return rows

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row


def encode_value(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode()}
    raise sqlite3.InterfaceError(f"Unsupported parameter type {type(value).__name__}.")


def decode_value(value):
    kind = value.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        return int(value["value"])
    if kind == "float":
        return float(value["value"])
    if kind == "text":
        return value["value"]
    if kind == "blob":
        data = value.get("base64", "")
        return base64.b64decode(data + "=" * (-len(data) % 4))
    raise sqlite3.InterfaceError(f"Unsupported value type {kind!r} from the database.")


def split_script(script):
    """Split SQL on semicolons that are outside quotes and comments."""
    statements, current, quote, index = [], [], None, 0
    while index < len(script):
        char = script[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
            current.append(char)
        elif script.startswith("--", index):
            end = script.find("\n", index)
            index = len(script) if end == -1 else end
            continue
        elif char == ";":
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
        else:
            current.append(char)
        index += 1
    statement = "".join(current).strip()
    if statement:
        statements.append(statement)
    return statements


def raise_for_error(error):
    message = error.get("message") or "The database rejected the statement."
    code = error.get("code") or ""
    if "CONSTRAINT" in code.upper() or "constraint failed" in message.lower():
        raise sqlite3.IntegrityError(message)
    raise sqlite3.OperationalError(message)


class _HttpPool:
    """Reuse keep-alive HTTPS connections, since each statement is one request."""

    def __init__(self):
        self._pools = {}
        self._lock = threading.Lock()

    def _pool(self, origin):
        with self._lock:
            return self._pools.setdefault(origin, queue.LifoQueue())

    def post(self, url, body, headers, timeout):
        parts = urlsplit(url)
        origin = (parts.scheme, parts.netloc)
        pool = self._pool(origin)
        path = parts.path or "/"
        for attempt in range(2):
            try:
                connection = pool.get_nowait()
            except queue.Empty:
                factory = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
                connection = factory(parts.netloc, timeout=timeout)
            try:
                connection.request("POST", path, body=body, headers=headers)
                response = connection.getresponse()
                payload = response.read()
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError,
                    http.client.CannotSendRequest, http.client.BadStatusLine):
                connection.close()
                if attempt:
                    raise
                continue
            except OSError:
                connection.close()
                raise
            if response.getheader("Connection", "").lower() == "close":
                connection.close()
            else:
                pool.put(connection)
            return response.status, payload
        raise sqlite3.OperationalError("The database connection failed.")


_HTTP = _HttpPool()


class Connection:
    def __init__(self, url, auth_token, timeout=15):
        parts = urlsplit(url)
        scheme = "http" if parts.scheme == "http" else "https"
        self._base_url = f"{scheme}://{parts.netloc}"
        self._headers = {"Content-Type": "application/json"}
        if auth_token:
            self._headers["Authorization"] = f"Bearer {auth_token}"
        self._timeout = timeout
        self._baton = None
        self._in_transaction = False
        self._setup = ["PRAGMA foreign_keys = ON"]
        self.row_factory = None
        self.isolation_level = None

    @property
    def in_transaction(self):
        return self._in_transaction

    def _pipeline(self, requests):
        body = {"baton": self._baton, "requests": requests}
        status, payload = _HTTP.post(self._base_url + "/v2/pipeline", json.dumps(body).encode(),
                                     self._headers, self._timeout)
        if status != 200:
            text = payload.decode("utf-8", "replace")[:300]
            raise sqlite3.OperationalError(f"The database returned HTTP {status}: {text}")
        data = json.loads(payload)
        self._baton = data.get("baton")
        if data.get("base_url"):
            self._base_url = data["base_url"].rstrip("/")
        return data["results"]

    def _run(self, statements):
        """Run (sql, params) pairs in one round trip and return the last result."""
        setup, self._setup = self._setup, []
        requests = [{"type": "execute", "stmt": {"sql": sql}} for sql in setup]
        requests += [{"type": "execute", "stmt": {"sql": sql, "args": [encode_value(value) for value in params]}}
                     for sql, params in statements]
        results = self._pipeline(requests)
        last = None
        for result in results:
            if result.get("type") != "ok":
                raise_for_error(result.get("error") or {})
            last = result["response"]["result"]
        return last

    def _track(self, sql):
        words = sql.lstrip().split(None, 2)
        first = words[0].upper() if words else ""
        if first == "BEGIN":
            self._in_transaction = True
        elif first in ("COMMIT", "END") or (first == "ROLLBACK" and (len(words) < 2 or words[1].upper() != "TO")):
            self._in_transaction = False

    @staticmethod
    def _cursor(result):
        columns = [column.get("name") or "" for column in result.get("cols", [])]
        rows = [[decode_value(value) for value in row] for row in result.get("rows", [])]
        lastrowid = result.get("last_insert_rowid")
        return Cursor(columns, rows, result.get("affected_row_count", -1),
                      int(lastrowid) if lastrowid is not None else None)

    def execute(self, sql, params=()):
        if sql.strip().upper().replace(" ", "").startswith("PRAGMAJOURNAL_MODE"):
            return Cursor()
        if isinstance(params, dict):
            raise sqlite3.InterfaceError("Named parameters are not supported by this client.")
        try:
            result = self._run([(sql, tuple(params))])
        except sqlite3.OperationalError:
            if self._baton is None:
                self._in_transaction = False
            raise
        self._track(sql)
        return self._cursor(result)

    def executemany(self, sql, seq_of_params):
        statements = [(sql, tuple(params)) for params in seq_of_params]
        if not statements:
            return Cursor()
        result = self._run(statements)
        return self._cursor(result)

    def executescript(self, script):
        statements = [(sql, ()) for sql in split_script(script)
                      if not sql.upper().replace(" ", "").startswith("PRAGMAJOURNAL_MODE")]
        if self._in_transaction:
            statements.insert(0, ("COMMIT", ()))
            self._in_transaction = False
        for sql, _ in statements:
            self._track(sql)
        if statements:
            self._run(statements)
        return Cursor()

    def cursor(self):
        return self

    def commit(self):
        if self._in_transaction:
            self.execute("COMMIT")

    def rollback(self):
        if self._in_transaction:
            self.execute("ROLLBACK")

    def close(self):
        if self._baton is None:
            return
        try:
            self._pipeline([{"type": "close"}])
        except (OSError, sqlite3.Error, ValueError, KeyError):
            pass
        finally:
            self._baton = None
            self._in_transaction = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            self.commit()
        else:
            try:
                self.rollback()
            except sqlite3.Error:
                pass
        return False


def connect(url, auth_token=""):
    return Connection(url, auth_token)
