"""SQLite-backed lending, wanted requests, and moderation."""

import sqlite3
from datetime import date, datetime, timezone, timedelta
import logging
from uuid import uuid4


LOGGER = logging.getLogger(__name__)

# Trust points stand in for a security deposit. They cannot be bought or cashed.
START_POINTS = 100
MAX_DEPOSIT = 50
LATE_PENALTY_PER_DAY = 5
ON_TIME_BONUS = 5
LENDER_BONUS = 2
BASE_LOAN_LIMIT = 2
MAX_LOAN_LIMIT = 5


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS wanted (
            id TEXT PRIMARY KEY, requesterId TEXT NOT NULL, title TEXT NOT NULL,
            categoryId TEXT NOT NULL, description TEXT NOT NULL, startDate TEXT NOT NULL,
            dueDate TEXT NOT NULL, urgent INTEGER NOT NULL, neededBy TEXT NOT NULL,
            pickupPoint TEXT NOT NULL, status TEXT NOT NULL, createdAt TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS offers (
            id TEXT PRIMARY KEY, wantedId TEXT NOT NULL REFERENCES wanted(id),
            itemId TEXT NOT NULL, lenderId TEXT NOT NULL, borrowerId TEXT NOT NULL,
            message TEXT NOT NULL, status TEXT NOT NULL, createdAt TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer
            ON offers(wantedId,itemId) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS loans (
            id TEXT PRIMARY KEY, itemId TEXT NOT NULL, lenderId TEXT NOT NULL,
            borrowerId TEXT NOT NULL, wantedId TEXT REFERENCES wanted(id),
            offerId TEXT REFERENCES offers(id), startDate TEXT NOT NULL, dueDate TEXT NOT NULL,
            pickupPoint TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
            createdAt TEXT NOT NULL, acceptedAt TEXT, handedAt TEXT, returnedAt TEXT,
            depositPoints INTEGER NOT NULL DEFAULT 0, depositStatus TEXT NOT NULL DEFAULT 'none',
            depositRefunded INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_loan
            ON loans(itemId) WHERE status IN ('accepted','borrowed');
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_request
            ON loans(itemId,borrowerId) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS loan_photos (
            id TEXT PRIMARY KEY, loanId TEXT NOT NULL REFERENCES loans(id),
            userId TEXT NOT NULL, stage TEXT NOT NULL, url TEXT NOT NULL, createdAt TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS loan_messages (
            id TEXT PRIMARY KEY, loanId TEXT NOT NULL REFERENCES loans(id),
            senderId TEXT NOT NULL, message TEXT NOT NULL, createdAt TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS loan_ratings (
            id TEXT PRIMARY KEY, loanId TEXT NOT NULL REFERENCES loans(id),
            reviewerId TEXT NOT NULL, revieweeId TEXT NOT NULL, score INTEGER NOT NULL,
            comment TEXT NOT NULL, createdAt TEXT NOT NULL, UNIQUE(loanId,reviewerId)
        );
        CREATE TABLE IF NOT EXISTS workflow_reports (
            id TEXT PRIMARY KEY, loanId TEXT REFERENCES loans(id), itemId TEXT,
            reporterId TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL,
            resolution TEXT, resolvedBy TEXT, createdAt TEXT NOT NULL, resolvedAt TEXT
        );
        CREATE TABLE IF NOT EXISTS workflow_notifications (
            id TEXT PRIMARY KEY, userId TEXT NOT NULL, kind TEXT NOT NULL,
            message TEXT NOT NULL, loanId TEXT REFERENCES loans(id), readAt TEXT,
            reminderKey TEXT UNIQUE, emailSentAt TEXT, createdAt TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS workflow_notification_inbox
            ON workflow_notifications(userId,createdAt);
        CREATE TABLE IF NOT EXISTS points_ledger (
            id TEXT PRIMARY KEY, userId TEXT NOT NULL, delta INTEGER NOT NULL,
            reason TEXT NOT NULL, loanId TEXT, createdAt TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS points_ledger_user ON points_ledger(userId,createdAt);
    """)
    for column, definition in (("depositPoints", "INTEGER NOT NULL DEFAULT 0"),
                               ("depositStatus", "TEXT NOT NULL DEFAULT 'none'"),
                               ("depositRefunded", "INTEGER NOT NULL DEFAULT 0")):
        if column not in {row[1] for row in db.execute("PRAGMA table_info(loans)")}:
            db.execute(f"ALTER TABLE loans ADD COLUMN {column} {definition}")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def campus_today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


def one(db, sql, *params):
    row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


def rows(db, sql, *params):
    return [dict(row) for row in db.execute(sql, params)]


def put(db, table, **record):
    record = {"id": uuid4().hex, "createdAt": now(), **record}
    columns = ",".join(record)
    binds = ",".join("?" for _ in record)
    db.execute(f"INSERT INTO {table} ({columns}) VALUES ({binds})", tuple(record.values()))
    return record["id"]


def field(data, name, default=None):
    snake = "".join("_" + char.lower() if char.isupper() else char for char in name)
    return data.get(name, data.get(snake, default))


def clean(data, name, limit=1000, required=False):
    value = field(data, name, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{name} is required.")
    if len(value) > limit:
        raise ValueError(f"{name} must be at most {limit} characters.")
    return value


def dates(data):
    try:
        start = date.fromisoformat(field(data, "startDate") or campus_today().isoformat())
        due = date.fromisoformat(field(data, "dueDate"))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid borrowing start and return date.") from None
    if start < campus_today() or due < start:
        raise ValueError("Choose a start date today or later and a return date on or after it.")
    return start.isoformat(), due.isoformat()


def pickup_point(db, data, default=""):
    spot_id = clean(data, "pickupPoint", 120) or default
    if spot_id and not one(db, "SELECT id FROM spots WHERE id=?", spot_id):
        raise ValueError("Choose an existing campus pickup point.")
    return spot_id


def entity(db, table, key, name):
    if not isinstance(key, str):
        raise ValueError(f"{name} could not be found.")
    record = one(db, f"SELECT * FROM {table} WHERE id=?", key)
    if not record:
        raise ValueError(f"{name} could not be found.")
    return record


def notify(db, user_id, kind, message, loan_id=None, reminder_key=None):
    put(db, "workflow_notifications", userId=user_id, kind=kind, message=message,
        loanId=loan_id, reminderKey=reminder_key)


def due_state(loan):
    if loan["status"] == "returned":
        return "returned"
    if loan["status"] not in ("accepted", "borrowed"):
        return "scheduled"
    remaining = (date.fromisoformat(loan["dueDate"]) - campus_today()).days
    if remaining < 0:
        return "overdue"
    if remaining == 0:
        return "due_today"
    return "due_soon" if remaining <= 2 else "scheduled"


def returned_late(loan):
    """Whole days past the due date, judged by the campus (IST) calendar."""
    if not loan.get("returnedAt"):
        return 0
    returned = datetime.fromisoformat(loan["returnedAt"]).astimezone(timezone(timedelta(hours=5, minutes=30))).date()
    return max(0, (returned - date.fromisoformat(loan["dueDate"])).days)


def track_records(db):
    """On-time and late returns for every borrower, keyed by user id."""
    records = {}
    for loan in rows(db, "SELECT borrowerId,dueDate,returnedAt,status FROM loans WHERE status IN ('returned','lost')"):
        record = records.setdefault(loan["borrowerId"], {"onTime": 0, "late": 0, "lost": 0})
        if loan["status"] == "lost":
            record["lost"] += 1
        elif returned_late(loan):
            record["late"] += 1
        else:
            record["onTime"] += 1
    return records


def loan_limit(record):
    return min(MAX_LOAN_LIMIT, BASE_LOAN_LIMIT + (record or {}).get("onTime", 0) // 3)


def adjust_points(db, user_id, delta, reason, loan_id=None):
    if not delta:
        return
    db.execute("UPDATE users SET points=points+? WHERE id=?", (delta, user_id))
    put(db, "points_ledger", userId=user_id, delta=delta, reason=reason, loanId=loan_id)


def borrower_status(db, user_id):
    user = one(db, "SELECT id,points,usn FROM users WHERE id=?", user_id) or {}
    record = track_records(db).get(user_id, {"onTime": 0, "late": 0, "lost": 0})
    overdue = rows(db, """SELECT id FROM loans WHERE borrowerId=? AND status='borrowed' AND dueDate<?""",
                   user_id, campus_today().isoformat())
    active = one(db, "SELECT COUNT(*) AS count FROM loans WHERE borrowerId=? AND status IN ('accepted','borrowed')",
                 user_id)["count"]
    return {"points": user.get("points", 0), "usn": user.get("usn") or "", "record": record,
            "limit": loan_limit(record), "active": active, "overdue": len(overdue)}


def check_borrower(db, user_id, deposit, own=True):
    """Apply the overdue block, the loan limit and the deposit to a borrower."""
    status = borrower_status(db, user_id)
    you = "You" if own else "The borrower"
    your = "your" if own else "their"
    if not status["usn"]:
        raise ValueError("Add your USN to your profile before borrowing." if own
                         else "The borrower must add their USN before this loan can go ahead.")
    if status["overdue"]:
        raise ValueError(f"{you} must return {your} overdue item before borrowing anything else.")
    if status["active"] >= status["limit"]:
        raise ValueError(f"{you} can have {status['limit']} items on loan at a time. "
                         "Returning items on time raises the limit.")
    if status["points"] < deposit:
        raise ValueError(f"This item needs a {deposit}-point deposit and {your} balance is {status['points']} points.")
    return status


def hold_deposit(db, loan, item, check=True):
    deposit = int(item.get("depositPoints") or 0)
    if check:
        check_borrower(db, loan["borrowerId"], deposit, own=False)
    db.execute("UPDATE loans SET depositPoints=?,depositStatus=? WHERE id=?",
               (deposit, "held" if deposit else "none", loan["id"]))
    adjust_points(db, loan["borrowerId"], -deposit, f"Deposit held for {item['title']}", loan["id"])


def settle_deposit(db, loan, item, forfeit, reason):
    """Return the held deposit, less a forfeit that goes to the lender."""
    held = int(loan.get("depositPoints") or 0) if loan.get("depositStatus") == "held" else 0
    forfeit = max(0, min(int(forfeit), held))
    refund = held - forfeit
    adjust_points(db, loan["borrowerId"], refund, f"Deposit returned for {item['title']}", loan["id"])
    adjust_points(db, loan["lenderId"], forfeit, f"{reason} for {item['title']}", loan["id"])
    status = "none" if not held else "refunded" if not forfeit else "forfeited" if not refund else "partial"
    db.execute("UPDATE loans SET depositStatus=?,depositRefunded=? WHERE id=?", (status, refund, loan["id"]))
    return refund, forfeit


def by_loan(db, table, loan_ids, columns="*"):
    grouped = {loan_id: [] for loan_id in loan_ids}
    for start in range(0, len(loan_ids), 200):
        chunk = loan_ids[start:start + 200]
        marks = ",".join("?" for _ in chunk)
        for row in rows(db, f"SELECT {columns} FROM {table} WHERE loanId IN ({marks}) ORDER BY createdAt", *chunk):
            grouped[row["loanId"]].append(row)
    return grouped


def state(db, user):
    uid = user["id"] if user else None
    wanted = rows(db, "SELECT * FROM wanted WHERE status='open' OR requesterId=? ORDER BY createdAt DESC", uid)
    for request in wanted:
        request["urgent"] = bool(request["urgent"])
    if not user:
        return dict(wanted=wanted, offers=[], loans=[], notifications=[], reports=[], ratings=[],
                    trust=None, records={})
    offers = rows(db, "SELECT * FROM offers WHERE borrowerId=? OR lenderId=? ORDER BY createdAt DESC", uid, uid)
    loans = rows(db, "SELECT * FROM loans WHERE borrowerId=? OR lenderId=? ORDER BY createdAt DESC", uid, uid)
    loan_ids = [loan["id"] for loan in loans]
    related = {key: by_loan(db, table, loan_ids) for key, table in
               (("photos", "loan_photos"), ("messages", "loan_messages"), ("ratings", "loan_ratings"))}
    report_rows = by_loan(db, "workflow_reports", loan_ids, "loanId,status,createdAt")
    records = track_records(db)
    usns = {row["id"]: row["usn"] for row in rows(db, "SELECT id,usn FROM users")}
    for loan in loans:
        for key in related:
            loan[key] = related[key][loan["id"]]
        loan["dueState"] = due_state(loan)
        loan["lateDays"] = returned_late(loan)
        reports = report_rows[loan["id"]]
        loan["disputeState"] = "open" if any(report["status"] == "open" for report in reports) else ("resolved" if reports else "none")
        other = loan["lenderId"] if loan["borrowerId"] == uid else loan["borrowerId"]
        if loan["status"] in ("accepted", "borrowed", "returned", "lost") or loan["lenderId"] == uid:
            loan["otherUsn"] = usns.get(other, "")
        loan["borrowerRecord"] = records.get(loan["borrowerId"], {"onTime": 0, "late": 0, "lost": 0})
    notifications = rows(db, """SELECT id,userId,kind,message,loanId,readAt,createdAt
        FROM workflow_notifications WHERE userId=? ORDER BY createdAt DESC""", uid)
    if user.get("role") == "admin":
        reports = rows(db, "SELECT * FROM workflow_reports ORDER BY status='open' DESC,createdAt DESC")
    else:
        reports = rows(db, "SELECT * FROM workflow_reports WHERE reporterId=? ORDER BY createdAt DESC", uid)
    if user.get("role") == "admin":
        report_loans = {loan["id"]: loan for loan in rows(db, """SELECT id,lenderId,borrowerId,status,depositPoints,
            depositStatus FROM loans WHERE id IN (SELECT loanId FROM workflow_reports WHERE loanId IS NOT NULL)""")}
        for report in reports:
            report["loan"] = report_loans.get(report["loanId"])
    ratings = rows(db, """SELECT revieweeId, ROUND(AVG(score), 2) AS averageRating,
        COUNT(*) AS ratingCount FROM loan_ratings GROUP BY revieweeId""")
    trust = borrower_status(db, uid)
    trust.pop("usn", None)
    trust.update(startPoints=START_POINTS, maxDeposit=MAX_DEPOSIT, latePenalty=LATE_PENALTY_PER_DAY,
                 onTimeBonus=ON_TIME_BONUS, lenderBonus=LENDER_BONUS,
                 ledger=rows(db, "SELECT * FROM points_ledger WHERE userId=? ORDER BY createdAt DESC LIMIT 30", uid))
    return dict(wanted=wanted, offers=offers, loans=loans, notifications=notifications,
                reports=reports, ratings=ratings, trust=trust, records=records)


def loan_members(loan, uid):
    if uid not in (loan["borrowerId"], loan["lenderId"]):
        raise ValueError("This loan is private to its borrower and lender.")
    return loan["lenderId"] if uid == loan["borrowerId"] else loan["borrowerId"]


def require_available(item):
    if item["status"] != "available":
        raise ValueError("This item is currently unavailable.")


def check_length(item, start, due):
    duration = (date.fromisoformat(due) - date.fromisoformat(start)).days
    if item.get("maxDays") and duration > item["maxDays"]:
        raise ValueError(f"The lender allows borrowing this item for up to {item['maxDays']} days.")


def reserve(db, item_id):
    result = db.execute("UPDATE listings SET status='reserved',updatedAt=? WHERE id=? AND status='available'",
                        (now(), item_id))
    if result.rowcount != 1:
        raise ValueError("This item is currently unavailable.")


def release(db, item_id):
    db.execute("UPDATE listings SET status='available',updatedAt=? WHERE id=? AND status='reserved'", (now(), item_id))


def wanted_action(db, user, data, name):
    uid = user["id"]
    if name == "create_wanted":
        start, due = dates(data)
        category = clean(data, "categoryId", 80) or clean(data, "category", 80)
        if category and not one(db, "SELECT id FROM categories WHERE id=?", category):
            raise ValueError("Choose an existing item category.")
        request_id = put(db, "wanted", requesterId=uid, title=clean(data, "title", 120, True),
                         categoryId=category,
                         description=clean(data, "description", 2000), startDate=start, dueDate=due,
                         urgent=int(field(data, "urgent") is True), neededBy=clean(data, "neededBy", 60),
                         pickupPoint=pickup_point(db, data), status="open")
        return {"wantedId": request_id}

    if name in ("close_wanted", "make_offer"):
        wanted = entity(db, "wanted", field(data, "wantedId"), "Wanted request")
        if wanted["status"] != "open":
            raise ValueError("This wanted request is already closed.")
        if name == "close_wanted":
            if uid != wanted["requesterId"]:
                raise ValueError("Only the requester can close this request.")
            db.execute("UPDATE wanted SET status='closed' WHERE id=?", (wanted["id"],))
            pending = rows(db, "SELECT lenderId FROM offers WHERE wantedId=? AND status='pending'", wanted["id"])
            db.execute("UPDATE offers SET status='declined' WHERE wantedId=? AND status='pending'", (wanted["id"],))
            for offer in pending:
                notify(db, offer["lenderId"], "wanted_closed", f"The request for {wanted['title']} was closed.")
            return {"wantedId": wanted["id"]}
        item = entity(db, "listings", field(data, "itemId"), "Item")
        if item["ownerId"] != uid or wanted["requesterId"] == uid:
            raise ValueError("Offer one of your own items to another student.")
        require_available(item)
        check_length(item, wanted["startDate"], wanted["dueDate"])
        if one(db, "SELECT id FROM offers WHERE wantedId=? AND itemId=? AND status='pending'",
               wanted["id"], item["id"]):
            raise ValueError("You already offered this item for this request.")
        offer_id = put(db, "offers", wantedId=wanted["id"], itemId=item["id"], lenderId=uid,
                       borrowerId=wanted["requesterId"], message=clean(data, "message"), status="pending")
        notify(db, wanted["requesterId"], "offer", f"{user['name']} offered {item['title']} for your wanted request.")
        return {"offerId": offer_id}

    offer = entity(db, "offers", field(data, "offerId"), "Offer")
    expected_actor = offer["lenderId"] if name == "cancel_offer" else offer["borrowerId"]
    if uid != expected_actor or offer["status"] != "pending":
        raise ValueError("This offer cannot be updated by you.")
    status = {"accept_offer": "accepted", "decline_offer": "declined", "cancel_offer": "cancelled"}[name]
    result = {"offerId": offer["id"]}
    wanted = entity(db, "wanted", offer["wantedId"], "Wanted request")
    item = entity(db, "listings", offer["itemId"], "Item")
    db.execute("UPDATE offers SET status=? WHERE id=?", (status, offer["id"]))
    if name == "accept_offer":
        if wanted["status"] != "open" or wanted["dueDate"] < campus_today().isoformat():
            raise ValueError("This wanted request has closed or expired.")
        check_length(item, wanted["startDate"], wanted["dueDate"])
        check_borrower(db, uid, int(item.get("depositPoints") or 0))
        reserve(db, item["id"])
        result["loanId"] = put(db, "loans", itemId=item["id"], lenderId=offer["lenderId"], borrowerId=uid,
                               wantedId=wanted["id"], offerId=offer["id"], startDate=wanted["startDate"],
                               dueDate=wanted["dueDate"], pickupPoint=wanted["pickupPoint"] or item["spotId"] or "",
                               message=offer["message"], status="accepted", acceptedAt=now())
        hold_deposit(db, entity(db, "loans", result["loanId"], "Loan"), item, check=False)
        db.execute("UPDATE wanted SET status='matched' WHERE id=?", (wanted["id"],))
        other_offers = rows(db, "SELECT lenderId FROM offers WHERE wantedId=? AND status='pending'", wanted["id"])
        db.execute("UPDATE offers SET status='declined' WHERE wantedId=? AND status='pending'", (wanted["id"],))
        for other in other_offers:
            notify(db, other["lenderId"], "offer_declined", f"The request for {wanted['title']} was matched with another offer.")
    else:
        other = offer["borrowerId"] if name == "cancel_offer" else offer["lenderId"]
        notify(db, other, name, f"The offer of {item['title']} was {status}.")
    if name == "accept_offer":
        notify(db, offer["lenderId"], name, f"The offer of {item['title']} was accepted.", result["loanId"])
    return result


def request_loan(db, user, data):
    item = entity(db, "listings", field(data, "itemId"), "Item")
    if item["ownerId"] == user["id"]:
        raise ValueError("Choose an item owned by another student.")
    require_available(item)
    start, due = dates(data)
    check_length(item, start, due)
    if one(db, "SELECT id FROM loans WHERE itemId=? AND borrowerId=? AND status='pending'", item["id"], user["id"]):
        raise ValueError("You already have a pending request for this item.")
    check_borrower(db, user["id"], int(item.get("depositPoints") or 0))
    loan_id = put(db, "loans", itemId=item["id"], lenderId=item["ownerId"], borrowerId=user["id"],
                  startDate=start, dueDate=due, pickupPoint=pickup_point(db, data, item["spotId"]),
                  message=clean(data, "message"), status="pending")
    notify(db, item["ownerId"], "loan_request", f"{user['name']} requested to borrow {item['title']}.", loan_id)
    return {"loanId": loan_id}


def loan_transition(db, loan, item, user_id, other, name, issue=""):
    permitted = {
        "accept_loan": (("pending",), ("lenderId",), "accepted", "acceptedAt"),
        "decline_loan": (("pending",), ("lenderId",), "declined", None),
        "cancel_loan": (("pending", "accepted"), ("borrowerId", "lenderId"), "cancelled", None),
        "handover": (("accepted",), ("lenderId",), "borrowed", "handedAt"),
        "return_loan": (("borrowed",), ("lenderId",), "returned", "returnedAt"),
    }
    states, actors, updated, timestamp = permitted[name]
    if loan["status"] not in states or all(loan[actor] != user_id for actor in actors):
        raise ValueError("This loan cannot be updated by you in its current state.")
    if name == "accept_loan":
        if loan["dueDate"] < campus_today().isoformat():
            raise ValueError("This borrowing request has expired.")
        check_length(item, loan["startDate"], loan["dueDate"])
        reserve(db, item["id"])
        hold_deposit(db, loan, item)
    if name == "cancel_loan" and loan["status"] == "accepted":
        settle_deposit(db, loan, item, 0, "Deposit")
    if name == "return_loan" or (name == "cancel_loan" and loan["status"] == "accepted"):
        release(db, item["id"])
    if name == "cancel_loan" and loan["wantedId"]:
        db.execute("UPDATE wanted SET status='open' WHERE id=? AND status='matched'", (loan["wantedId"],))
        db.execute("UPDATE offers SET status='cancelled' WHERE id=?", (loan["offerId"],))
    if timestamp:
        db.execute(f"UPDATE loans SET status=?,{timestamp}=? WHERE id=?", (updated, now(), loan["id"]))
    else:
        db.execute("UPDATE loans SET status=? WHERE id=?", (updated, loan["id"]))
    label = {"borrowed": "handed over", "returned": "returned"}.get(updated, updated)
    notify(db, other, name, f"The loan for {item['title']} was {label}.", loan["id"])
    if name == "return_loan":
        settle_return(db, entity(db, "loans", loan["id"], "Loan"), item, issue)
        for participant in (loan["borrowerId"], loan["lenderId"]):
            notify(db, participant, "rating_reminder",
                   f"You can now review the other participant in the {item['title']} loan.", loan["id"])


def settle_return(db, loan, item, issue=""):
    """Refund the deposit on return, unless the lender reports a problem."""
    if issue:
        put(db, "workflow_reports", loanId=loan["id"], itemId=item["id"], reporterId=loan["lenderId"],
            reason=issue, status="open")
        for admin in rows(db, "SELECT id FROM users WHERE role='admin' AND status='active'"):
            notify(db, admin["id"], "report", f"A problem was reported on the return of {item['title']}.", loan["id"])
    if issue or one(db, "SELECT id FROM workflow_reports WHERE loanId=? AND status='open'", loan["id"]):
        if loan["depositStatus"] == "held":
            notify(db, loan["borrowerId"], "deposit_on_hold",
                   f"Your {loan['depositPoints']}-point deposit for {item['title']} is on hold while a moderator reviews a reported problem.",
                   loan["id"])
        return
    late = returned_late(loan)
    refund, forfeit = settle_deposit(db, loan, item, late * LATE_PENALTY_PER_DAY, "Late return points")
    if late:
        notify(db, loan["borrowerId"], "late_return",
               f"{item['title']} came back {late} day{'s' if late != 1 else ''} late, so {forfeit} deposit points went to the lender.",
               loan["id"])
    else:
        adjust_points(db, loan["borrowerId"], ON_TIME_BONUS, f"On-time return of {item['title']}", loan["id"])
    adjust_points(db, loan["lenderId"], LENDER_BONUS, f"Lent {item['title']}", loan["id"])


def loan_action(db, user, data, name, save_photo):
    uid = user["id"]
    loan = entity(db, "loans", field(data, "loanId"), "Loan")
    other = loan_members(loan, uid)
    item = entity(db, "listings", loan["itemId"], "Item")
    if name == "add_photo":
        stage = field(data, "stage")
        options = {"handover": ("accepted", "borrowed"), "return": ("borrowed", "returned")}
        if not isinstance(stage, str) or stage not in options or loan["status"] not in options[stage]:
            raise ValueError("Photos are available at the corresponding loan stage.")
        if not save_photo or not isinstance(field(data, "photo"), str):
            raise ValueError("Choose a photo to upload.")
        photo_id = put(db, "loan_photos", loanId=loan["id"], userId=uid, stage=stage,
                       url=save_photo(field(data, "photo")))
        notify(db, other, "photo", f"{user['name']} uploaded a {stage} photo for {item['title']}.", loan["id"])
        return {"loanId": loan["id"], "photoId": photo_id}

    if name == "send_message":
        message_id = put(db, "loan_messages", loanId=loan["id"], senderId=uid,
                         message=clean(data, "message", 2000, True))
        notify(db, other, "message", f"{user['name']} sent a message about {item['title']}.", loan["id"])
        return {"loanId": loan["id"], "messageId": message_id}

    if name == "rate":
        if loan["status"] != "returned":
            raise ValueError("You can review the other participant after the item is returned.")
        score = field(data, "score")
        if type(score) is not int or not 1 <= score <= 5:
            raise ValueError("Choose a rating from 1 to 5.")
        if one(db, "SELECT id FROM loan_ratings WHERE loanId=? AND reviewerId=?", loan["id"], uid):
            raise ValueError("You already reviewed this loan.")
        rating_id = put(db, "loan_ratings", loanId=loan["id"], reviewerId=uid, revieweeId=other,
                        score=score, comment=clean(data, "comment"))
        notify(db, other, "rating", f"{user['name']} left a review for the {item['title']} loan.", loan["id"])
        return {"loanId": loan["id"], "ratingId": rating_id}

    issue = clean(data, "issue", 2000) if name == "return_loan" else ""
    loan_transition(db, loan, item, uid, other, name, issue)
    return {"loanId": loan["id"]}


def reporting(db, user, data, name):
    uid = user["id"]
    if name == "resolve_report":
        if user.get("role") != "admin":
            raise ValueError("Only an administrator can resolve reports.")
        report = entity(db, "workflow_reports", field(data, "reportId"), "Report")
        if report["status"] != "open":
            raise ValueError("This report has already been resolved.")
        resolution = clean(data, "resolution", 2000, True)
        forfeit = field(data, "forfeitPoints", 0)
        if forfeit in ("", None):
            forfeit = 0
        try:
            forfeit = int(forfeit)
        except (TypeError, ValueError):
            raise ValueError("Enter a whole number of deposit points.") from None
        mark_lost = field(data, "markLost") in (True, "on", "true", "1")
        db.execute("""UPDATE workflow_reports SET status='resolved',resolution=?,resolvedBy=?,resolvedAt=?
            WHERE id=?""", (resolution, uid, now(), report["id"]))
        loan = one(db, "SELECT * FROM loans WHERE id=?", report["loanId"]) if report["loanId"] else None
        if loan:
            item = entity(db, "listings", loan["itemId"], "Item")
            if mark_lost:
                if loan["status"] != "borrowed":
                    raise ValueError("Only an item that is still on loan can be marked as lost.")
                db.execute("UPDATE loans SET status='lost',returnedAt=? WHERE id=?", (now(), loan["id"]))
                db.execute("UPDATE listings SET status='archived',updatedAt=? WHERE id=?", (now(), item["id"]))
                loan["status"] = "lost"
            if forfeit and loan["status"] not in ("returned", "lost"):
                raise ValueError("Settle the deposit once the item is returned or marked as lost.")
            open_reports = one(db, "SELECT id FROM workflow_reports WHERE loanId=? AND status='open'", loan["id"])
            if loan["status"] in ("returned", "lost") and loan["depositStatus"] == "held" and not open_reports:
                refund, taken = settle_deposit(db, loan, item, forfeit, "Deposit points")
                notify(db, loan["borrowerId"], "deposit_settled",
                       f"A moderator settled your {item['title']} deposit: {refund} points back to you, {taken} to the lender.",
                       loan["id"])
                if taken:
                    notify(db, loan["lenderId"], "deposit_settled",
                           f"You received {taken} deposit points for {item['title']}.", loan["id"])
        notify(db, report["reporterId"], "report_resolved", f"An administrator resolved your report. {resolution}", report["loanId"])
        return {"reportId": report["id"]}

    loan_id = field(data, "loanId")
    if loan_id:
        loan = entity(db, "loans", loan_id, "Loan")
        loan_members(loan, uid)
        item_id = loan["itemId"]
    else:
        item_id = field(data, "itemId")
    item = entity(db, "listings", item_id, "Item")
    report_id = put(db, "workflow_reports", loanId=loan_id or None, itemId=item_id, reporterId=uid,
                    reason=clean(data, "reason", 2000, True), status="open")
    for admin in rows(db, "SELECT id FROM users WHERE role='admin' AND status='active'"):
        notify(db, admin["id"], "report", f"A new report concerns {item['title']}.", loan_id)
    return {"reportId": report_id}


WANTED_ACTIONS = {"create_wanted", "close_wanted", "make_offer", "accept_offer", "decline_offer", "cancel_offer"}
LOAN_ACTIONS = {"accept_loan", "decline_loan", "cancel_loan", "handover", "return_loan", "add_photo", "send_message", "rate"}
WORKFLOW_ACTIONS = WANTED_ACTIONS | LOAN_ACTIONS | {"request_loan", "report", "resolve_report",
                                                   "read_notification", "set_availability"}


def action(db, user, data, save_photo=None):
    name = data.get("action")
    if not isinstance(name, str) or name not in WORKFLOW_ACTIONS:
        return None
    if not user or not user.get("verified") or user.get("status") != "active":
        raise ValueError("Sign in with an active, verified account.")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
        with db:
            return apply_action(db, user, data, name, save_photo)
    db.execute("SAVEPOINT lending_action")
    try:
        return apply_action(db, user, data, name, save_photo)
    except Exception:
        db.execute("ROLLBACK TO lending_action")
        raise
    finally:
        db.execute("RELEASE lending_action")


def apply_action(db, user, data, name, save_photo):
    if name in WANTED_ACTIONS:
        return wanted_action(db, user, data, name)
    if name in LOAN_ACTIONS:
        return loan_action(db, user, data, name, save_photo)
    if name == "request_loan":
        return request_loan(db, user, data)
    if name in ("report", "resolve_report"):
        return reporting(db, user, data, name)
    if name == "read_notification":
        key = field(data, "notificationId")
        if not isinstance(key, str):
            raise ValueError("Notification could not be found.")
        cursor = db.execute("""UPDATE workflow_notifications SET readAt=COALESCE(readAt,?)
            WHERE id=? AND userId=?""", (now(), key, user["id"]))
        if cursor.rowcount != 1:
            raise ValueError("Notification could not be found.")
        return {"notificationId": key}

    item = entity(db, "listings", field(data, "itemId"), "Item")
    if item["ownerId"] != user["id"]:
        raise ValueError("Only the owner can change availability.")
    if item["status"] not in ("available", "archived"):
        raise ValueError("Availability cannot be changed during a loan.")
    available = field(data, "available")
    if not isinstance(available, bool):
        raise ValueError("Choose whether the item is available.")
    status = "available" if available else "archived"
    db.execute("UPDATE listings SET status=?,updatedAt=? WHERE id=?", (status, now(), item["id"]))
    return {"itemId": item["id"], "status": status}


def reminders(db, send_email=None):
    """Record once per stage and retry unsent SMTP reminders while still current."""
    templates = {
        "due_soon": "{title} is due soon, on {dueDate}.",
        "due_today": "{title} is due today, {dueDate}.",
        "overdue": "{title} was due on {dueDate} and is now overdue.",
    }
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    active = rows(db, """SELECT loans.*,listings.title FROM loans JOIN listings ON listings.id=loans.itemId
        WHERE loans.status='borrowed'""")
    deliveries = []
    for loan in active:
        stage = due_state(loan)
        if stage not in templates:
            continue
        message = templates[stage].format(**loan)
        members = rows(db, "SELECT id,email FROM users WHERE id IN (?,?) AND status='active'",
                       loan["borrowerId"], loan["lenderId"])
        recipients = [(member, stage) for member in members]
        if stage == "overdue":
            admins = rows(db, "SELECT id,email FROM users WHERE role='admin' AND status='active'")
            recipients.extend((admin, "overdue_escalation") for admin in admins)
        for recipient, kind in recipients:
            key = f"{loan['id']}:{kind}:{recipient['id']}"
            existing = one(db, "SELECT emailSentAt FROM workflow_notifications WHERE reminderKey=?", key)
            if not existing:
                notify(db, recipient["id"], kind, message, loan["id"], key)
            if send_email and recipient["email"] and (not existing or not existing["emailSentAt"]):
                deliveries.append((key, recipient["email"], message, loan["id"]))
    db.commit()

    for key, email, message, loan_id in deliveries:
        current = one(db, "SELECT status FROM loans WHERE id=?", loan_id)
        if current and current["status"] == "borrowed":
            try:
                sent = send_email(email, "Campus Borrow return reminder", message)
            except Exception as error:
                LOGGER.warning("Return reminder email delivery failed (%s); delivery will be retried.",
                               type(error).__name__)
                continue
            if sent is not False:
                db.execute("UPDATE workflow_notifications SET emailSentAt=? WHERE reminderKey=?", (now(), key))
                db.commit()



def seed_demo(db):
    """Populate only the demo database, without restoring items edited by users."""
    if not db.execute("INSERT OR IGNORE INTO metadata VALUES ('workflows_demo','1')").rowcount:
        return
    today = campus_today()
    tomorrow = today + timedelta(days=1)
    due_soon = tomorrow.isoformat()
    future_due = (today + timedelta(days=3)).isoformat()
    accounts = {user["id"]: user for user in rows(db, "SELECT * FROM users")}
    aisha, arjun, meera = (accounts[key] for key in ("aisha", "arjun", "meera"))
    wanted_id = action(db, aisha, dict(action="create_wanted", title="Scientific calculator for midterms",
                         description="Looking for a scientific calculator for an afternoon exam. I can collect it at the library.",
                         categoryId="calculators", dueDate=due_soon, pickupPoint="library", neededBy="11:00",
                         urgent=True))["wantedId"]
    action(db, meera, dict(action="make_offer", wantedId=wanted_id, itemId="calculators-1",
                           message="My Casio is free this week. I can meet at the library."))
    action(db, arjun, dict(action="create_wanted", title="USB-C laptop charger",
                           description="My charger stopped working and I need a replacement for a few days.",
                           categoryId="chargers", dueDate=future_due, pickupPoint="engineering"))
    action(db, meera, dict(action="create_wanted", title="Arduino kit for electronics lab",
                           description="I need a board to test my circuit before Friday's lab.",
                           categoryId="boards", dueDate=due_soon, pickupPoint="union"))
    loan_id = action(db, aisha, dict(action="request_loan", itemId="books-1", dueDate=due_soon,
                                    message="Could we meet at the library after class?"))["loanId"]
    action(db, arjun, dict(action="accept_loan", loanId=loan_id))
    action(db, arjun, dict(action="send_message", loanId=loan_id, message="Yes, I can meet by the main doors at 4."))
    action(db, arjun, dict(action="handover", loanId=loan_id))
    action(db, meera, dict(action="request_loan", itemId="books-5", dueDate=due_soon,
                           message="Could I use this for tomorrow's assignment?"))
    completed = action(db, aisha, dict(action="request_loan", itemId="chargers-1", dueDate=due_soon))["loanId"]
    sam = accounts["sam"]
    action(db, sam, dict(action="accept_loan", loanId=completed))
    action(db, sam, dict(action="handover", loanId=completed))
    action(db, sam, dict(action="return_loan", loanId=completed))
    action(db, aisha, dict(action="rate", loanId=completed, score=5, comment="Easy pickup and the charger worked well."))
    action(db, sam, dict(action="rate", loanId=completed, score=5, comment="Returned on time."))
