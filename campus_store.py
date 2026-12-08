"""SQLite storage for Campus Borrow."""

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

CATEGORIES = [
    ("books", "Books & notes"), ("calculators", "Calculators"),
    ("chargers", "Chargers & cables"), ("umbrellas", "Umbrellas"),
    ("boards", "Development boards"), ("stationery", "Stationery"),
]
SPOTS = [
    ("library", "Main Library", "Meet by the main entrance."),
    ("union", "Canteen", "Meet at the seating area by the entrance."),
    ("engineering", "Admin Block", "Meet in the reception area."),
]
DEMO_USNS = {"aisha": "1RV23CS001", "arjun": "1RV24EE002", "meera": "1RV22ME003",
             "sam": "1RV24MA004", "nina": "1RV23DE005", "admin": ""}
USERS = [
    ("aisha", "Aisha Sharma", "Computer Science", "3", "Cedar Hall",
     "Usually around the library after class. Happy to share study gear."),
    ("arjun", "Arjun Patel", "Electrical Engineering", "2", "Maple Hall",
     "I enjoy building small projects and helping others get started."),
    ("meera", "Meera Rao", "Mechanical Engineering", "4", "Oak Hall",
     "I can usually meet by the Admin Block."),
    ("admin", "Campus Team", "Student Services", "", "",
     "Campus lending moderation and pickup point support."),
    ("sam", "Sam Wilson", "Mathematics", "2", "Cedar Hall",
     "You can usually find me working in the library."),
    ("nina", "Nina Das", "Design", "3", "Maple Hall",
     "Happy to lend supplies for studio work."),
]
SEED_ITEMS = [
    ["Linear Algebra Textbook", "Data Structures Notes", "Engineering Mathematics",
     "Organic Chemistry Study Guide", "Introduction to Algorithms", "Physics Lab Notes"],
    ["Casio fx-991EX Calculator", "TI-84 Plus Graphing Calculator", "Casio fx-82MS",
     "TI-30X IIS Scientific Calculator", "HP 10bII+ Financial Calculator", "Casio fx-570ES Plus"],
    ["USB-C Laptop Charger", "USB-C to HDMI Adapter", "Braided USB-C Cable",
     "Portable Power Bank", "Universal Travel Adapter", "Lightning Charging Cable"],
    ["Compact Folding Umbrella", "Large Navy Umbrella", "Clear Bubble Umbrella",
     "Windproof Black Umbrella", "Pocket Umbrella", "Yellow Stick Umbrella"],
    ["Arduino Uno R3", "Raspberry Pi 4", "ESP32 Dev Kit", "Arduino Nano",
     "Micro:bit V2 Starter Kit", "Raspberry Pi Pico"],
    ["Precision Drawing Set", "A3 Cutting Mat", "Mechanical Pencil Set",
     "Color Marker Set", "Scientific Ruler Kit", "Portable Hole Punch"],
]
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
    bio TEXT DEFAULT '', avatar TEXT DEFAULT '', role TEXT DEFAULT 'member',
    status TEXT DEFAULT 'active', verified INTEGER DEFAULT 0, createdAt TEXT NOT NULL,
    branch TEXT DEFAULT '', year TEXT DEFAULT '', residence TEXT DEFAULT '',
    usn TEXT DEFAULT '', points INTEGER NOT NULL DEFAULT 100
);
CREATE TABLE IF NOT EXISTS categories (id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS spots (
    id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
    id TEXT PRIMARY KEY, ownerId TEXT NOT NULL REFERENCES users(id),
    title TEXT NOT NULL, description TEXT NOT NULL, maxDays INTEGER NOT NULL,
    categoryId TEXT NOT NULL REFERENCES categories(id), spotId TEXT NOT NULL REFERENCES spots(id),
    condition TEXT NOT NULL, photos TEXT DEFAULT '[]', status TEXT DEFAULT 'available',
    createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL, depositPoints INTEGER NOT NULL DEFAULT 10
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, userId TEXT NOT NULL REFERENCES users(id), expiresAt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS otp (
    email TEXT PRIMARY KEY, digest TEXT NOT NULL, issuedAt TEXT NOT NULL,
    expiresAt TEXT NOT NULL, attempts INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS media (id TEXT PRIMARY KEY, data BLOB NOT NULL, mime TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc)


def stamp(value=None):
    return (value or now()).isoformat(timespec="seconds")


# Columns added after the first release. Older databases gain them on startup.
MIGRATIONS = [
    ("users", "usn", "TEXT DEFAULT ''"),
    ("users", "points", "INTEGER NOT NULL DEFAULT 100"),
    ("listings", "depositPoints", "INTEGER NOT NULL DEFAULT 10"),
]


def remote_database():
    """The Turso database URL and token, when production keeps its data there."""
    return os.getenv("TURSO_DATABASE_URL", "").strip(), os.getenv("TURSO_AUTH_TOKEN", "").strip()


def connect(path):
    url, token = remote_database()
    if url:
        import turso_db
        return turso_db.connect(url, token)
    db = sqlite3.connect(path, timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def add_missing_columns(db, migrations):
    for table, column, definition in migrations:
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def initialize(path, demo, domain):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        add_missing_columns(db, MIGRATIONS)
        db.execute("BEGIN IMMEDIATE")
        with db:
            if db.execute("SELECT 1 FROM metadata WHERE key='mode'").fetchone() is None:
                mode = "demo" if demo else "production"
                db.execute("INSERT INTO metadata VALUES ('mode', ?)", (mode,))
                db.executemany("INSERT INTO categories VALUES (?, ?)", CATEGORIES)
                db.executemany("INSERT INTO spots VALUES (?, ?, ?)", SPOTS)
                if demo:
                    seed_demo(db, domain)
            mode = db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()["value"]
            if (mode == "demo") != demo:
                raise ValueError("The selected database belongs to a different deployment mode.")
    finally:
        db.close()


def seed_demo(db, domain):
    for user_id, name, branch, year, residence, bio in USERS:
        db.execute(
            """INSERT INTO users (id,name,email,bio,role,verified,createdAt,branch,year,residence,usn)
            VALUES (?,?,?,?,?,1,?,?,?,?,?)""",
            (user_id, name, f"{user_id}@{domain}", bio,
             "admin" if user_id == "admin" else "member", stamp(), branch, year, residence,
             DEMO_USNS.get(user_id, "")),
        )
    for index in range(6):
        for category_index, titles in enumerate(SEED_ITEMS):
            category_id, category_name = CATEGORIES[category_index]
            owner = ("arjun", "meera", "sam", "nina", "aisha")[(index + category_index) % 5]
            created = stamp(now() - timedelta(days=index, hours=category_index))
            description = [
                "Available for short-term borrowing. Message me to coordinate a pickup on campus.",
                "Well cared for and ready to borrow. I can usually meet after classes.",
                "Happy to lend this for a class, assignment, or campus project. Please return it in the same condition.",
            ][(index + category_index) % 3]
            if category_name == "Books & notes":
                description = "Available for the semester's coursework and revision. Message me to arrange a pickup."
            db.execute(
                """INSERT INTO listings
                (id,ownerId,title,description,maxDays,categoryId,spotId,condition,createdAt,updatedAt)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (f"{category_id}-{index + 1}", owner, titles[index], description,
                 (3, 7, 5, 2, 7, 3)[category_index], category_id,
                 SPOTS[(index + category_index) % len(SPOTS)][0],
                 ("Like new", "Good", "Fair")[(index + category_index) % 3], created, created),
            )


def public_user(row, viewer):
    user = dict(row)
    user["verified"] = bool(user["verified"])
    if not viewer or (viewer["id"] != user["id"] and viewer["role"] != "admin"):
        user.pop("email", None)
        user.pop("usn", None)
    return user


def base_state(db, user, config):
    if user:
        source = db.execute("SELECT * FROM users ORDER BY name") if user["role"] == "admin" else db.execute(
            "SELECT * FROM users WHERE status='active' OR id=? ORDER BY name", (user["id"],),
        )
        users = [public_user(row, user) for row in source]
        listings = db.execute(
            """SELECT listings.* FROM listings JOIN users ON users.id=listings.ownerId
            WHERE (listings.status != 'archived' AND users.status='active' AND users.verified=1)
              OR ownerId=? OR ?='admin' ORDER BY listings.createdAt DESC""",
            (user["id"], user["role"]),
        )
    elif config["demo"]:
        users = [public_user(row, None) for row in db.execute(
            "SELECT * FROM users WHERE status='active' AND verified=1 ORDER BY name",
        )]
        listings = db.execute(
            """SELECT listings.* FROM listings JOIN users ON users.id=ownerId
            WHERE listings.status='available' AND users.status='active' AND users.verified=1
            ORDER BY listings.createdAt DESC"""
        )
    else:
        users, listings = [], []
    return {
        "user": public_user(user, user) if user else None,
        "users": users,
        "listings": [dict(row) | {"photos": json.loads(row["photos"])} for row in listings],
        "categories": [dict(row) for row in db.execute("SELECT * FROM categories ORDER BY rowid")],
        "spots": [dict(row) for row in db.execute("SELECT * FROM spots ORDER BY rowid")],
        "threads": [], "messages": [], "reports": [], "notifications": [], "saved": [],
        "config": config,
    }

