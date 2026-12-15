import re
from datetime import datetime
from difflib import SequenceMatcher

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

MIN_SCORE = 40
MIN_NAME_SIMILARITY = 0.6
MIN_DESCRIPTION_SIMILARITY = 0.5

WEIGHTS = {
    "name": 30,
    "description": 30,
    "category": 10,
    "color": 10,
    "brand": 8,
    "location": 7,
    "date": 5,
}

PHRASES = {
    "cell phone": "phone",
    "mobile phone": "phone",
    "smart phone": "phone",
    "ear buds": "earbuds",
    "air pods": "earbuds",
    "pen drive": "pendrive",
    "flash drive": "pendrive",
    "power bank": "powerbank",
    "identity card": "id card",
    "water bottle": "bottle",
}

SYNONYMS = {
    "mobile": "phone",
    "cellphone": "phone",
    "smartphone": "phone",
    "iphone": "phone",
    "airpods": "earbuds",
    "earphones": "earbuds",
    "earphone": "earbuds",
    "headphones": "headphone",
    "headset": "headphone",
    "backpack": "bag",
    "rucksack": "bag",
    "purse": "wallet",
    "spectacles": "glasses",
    "specs": "glasses",
    "eyeglasses": "glasses",
    "spectacle": "glasses",
    "glasses": "glasses",
    "flask": "bottle",
    "grey": "gray",
}

STOPWORDS = {
    "a", "an", "and", "are", "at", "be", "by", "for", "from", "has", "have",
    "i", "in", "inside", "is", "it", "its", "my", "near", "of", "on", "or",
    "that", "the", "there", "this", "to", "was", "with", "item", "color",
    "colour", "lost", "found", "some", "very",
}


def tokenize(text):
    text = " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))
    for phrase, replacement in PHRASES.items():
        text = re.sub(rf"\b{phrase}\b", replacement, text)
    tokens = set()
    for word in text.split():
        if word in STOPWORDS:
            continue
        if word not in SYNONYMS and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.add(SYNONYMS.get(word, word))
    return tokens


def tokens_alike(a, b):
    if a == b:
        return True
    if min(len(a), len(b)) < 4 or not (a.isalpha() and b.isalpha()):
        return False
    return a[0] == b[0] and SequenceMatcher(None, a, b).ratio() >= 0.8


def text_similarity(first, second):
    a, b = tokenize(first), tokenize(second)
    if not a or not b:
        return 0.0
    remaining = sorted(b)
    matched = 0
    for token in sorted(a):
        for other in remaining:
            if tokens_alike(token, other):
                remaining.remove(other)
                matched += 1
                break
    containment = matched / min(len(a), len(b))
    dice = 2 * matched / (len(a) + len(b))
    return (containment + dice) / 2


def date_similarity(lost_date, found_date):
    try:
        lost = datetime.strptime(lost_date, "%Y-%m-%d")
        found = datetime.strptime(found_date, "%Y-%m-%d")
    except (ValueError, TypeError):
        return None
    days = (found - lost).days
    if days < -1:
        return 0.0
    if days <= 1:
        return 1.0
    if days <= 3:
        return 0.7
    if days <= 7:
        return 0.4
    return 0.0


def calculate_match_score(lost, found):
    parts = {
        "name": text_similarity(lost["item_name"], found["item_name"]),
        "description": text_similarity(lost["unique_features"], found["private_features"]),
        "category": text_similarity(lost["category"], found["category"]),
        "color": text_similarity(lost["color"], found["color"]),
        "location": text_similarity(lost["lost_location"], found["found_location"]),
    }
    if tokenize(lost["brand"]) and tokenize(found["brand"]):
        parts["brand"] = text_similarity(lost["brand"], found["brand"])
    date_score = date_similarity(lost["lost_date"], found["found_date"])
    if date_score is not None:
        parts["date"] = date_score

    if parts["name"] < MIN_NAME_SIMILARITY and parts["description"] < MIN_DESCRIPTION_SIMILARITY:
        return 0

    available = sum(WEIGHTS[key] for key in parts)
    earned = sum(WEIGHTS[key] * value for key, value in parts.items())
    return round(earned * 100 / available)


def match_label(score):
    if score >= 75:
        return "Strong match"
    if score >= 55:
        return "Likely match"
    return "Possible match"


def init_smart_matches(app, database, login_required, admin_required):
    blueprint = Blueprint("smart_matches", __name__)

    def init_tables():
        with database() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    notification_type TEXT DEFAULT 'match',
                    match_id INTEGER,
                    is_read INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lost_report_id INTEGER NOT NULL,
                    found_report_id INTEGER NOT NULL,
                    match_score INTEGER NOT NULL,
                    status TEXT DEFAULT 'Pending review',
                    notified_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(lost_report_id, found_report_id),
                    FOREIGN KEY(lost_report_id) REFERENCES lost_reports(id),
                    FOREIGN KEY(found_report_id) REFERENCES found_reports(id)
                )
            """)
            db.execute("""
                DELETE FROM notifications
                WHERE title = 'New smart match'
            """)
            db.execute("""
                UPDATE lost_reports SET status = 'Matched'
                WHERE status = 'Submitted'
                AND id IN (SELECT lost_report_id FROM matches WHERE status = 'Confirmed')
            """)
            db.execute("""
                UPDATE found_reports SET status = 'Matched'
                WHERE status = 'In custody'
                AND id IN (SELECT found_report_id FROM matches WHERE status = 'Confirmed')
            """)
            returned = db.execute(
                "SELECT DISTINCT lost_report_id FROM claims WHERE status = 'Returned'"
            ).fetchall()
            for row in returned:
                mark_returned(db, row["lost_report_id"])
            db.execute("""
                DELETE FROM matches WHERE status = 'Pending review' AND (
                    lost_report_id IN (SELECT id FROM lost_reports WHERE status != 'Submitted')
                    OR found_report_id IN (SELECT id FROM found_reports WHERE status != 'In custody')
                )
            """)

    def notify(db, user_id, match_id, title, message):
        db.execute(
            "INSERT INTO notifications (user_id, title, message, match_id) VALUES (?, ?, ?, ?)",
            (user_id, title, message, match_id),
        )

    def drop_pending(db, lost_id, found_id=None):
        db.execute(
            "DELETE FROM matches WHERE status = 'Pending review' AND (lost_report_id = ? OR found_report_id = ?)",
            (lost_id, found_id),
        )

    def mark_returned(db, lost_id):
        db.execute("UPDATE lost_reports SET status = 'Returned' WHERE id = ?", (lost_id,))
        db.execute("""
            UPDATE found_reports SET status = 'Returned'
            WHERE id IN (SELECT found_report_id FROM matches WHERE lost_report_id = ? AND status = 'Confirmed')
        """, (lost_id,))
        drop_pending(db, lost_id)

    def close_returned(lost_id):
        with database() as db:
            mark_returned(db, lost_id)

    def reopen(lost_id):
        with database() as db:
            db.execute("""
                UPDATE found_reports SET status = 'In custody'
                WHERE status = 'Matched'
                AND id IN (SELECT found_report_id FROM matches WHERE lost_report_id = ? AND status = 'Confirmed')
            """, (lost_id,))
            db.execute(
                "UPDATE matches SET status = 'Rejected' WHERE lost_report_id = ? AND status = 'Confirmed'",
                (lost_id,),
            )
            db.execute(
                "UPDATE lost_reports SET status = 'Submitted' WHERE id = ? AND status = 'Matched'",
                (lost_id,),
            )

    def save_match(db, lost, found):
        score = calculate_match_score(lost, found)
        if score < MIN_SCORE:
            return False
        db.execute("""
            INSERT INTO matches (lost_report_id, found_report_id, match_score)
            VALUES (?, ?, ?)
            ON CONFLICT(lost_report_id, found_report_id)
            DO UPDATE SET match_score = excluded.match_score
            WHERE matches.status = 'Pending review'
        """, (lost["id"], found["id"], score))
        status = db.execute(
            "SELECT status FROM matches WHERE lost_report_id = ? AND found_report_id = ?",
            (lost["id"], found["id"]),
        ).fetchone()["status"]
        return status == "Pending review"

    def match_lost_report(lost_id):
        with database() as db:
            lost = db.execute(
                "SELECT * FROM lost_reports WHERE id = ? AND status = 'Submitted'", (lost_id,)
            ).fetchone()
            if not lost:
                return 0
            candidates = db.execute("SELECT * FROM found_reports WHERE status = 'In custody'").fetchall()
            return sum(save_match(db, lost, found) for found in candidates)

    def match_found_report(found_id):
        with database() as db:
            found = db.execute(
                "SELECT * FROM found_reports WHERE id = ? AND status = 'In custody'", (found_id,)
            ).fetchone()
            if not found:
                return 0
            candidates = db.execute("SELECT * FROM lost_reports WHERE status = 'Submitted'").fetchall()
            return sum(save_match(db, lost, found) for lost in candidates)

    def refresh_matches():
        with database() as db:
            rows = db.execute("SELECT id FROM lost_reports WHERE status = 'Submitted'").fetchall()
        for row in rows:
            match_lost_report(row["id"])

    def pending_count():
        refresh_matches()
        with database() as db:
            return db.execute("SELECT COUNT(*) FROM matches WHERE status = 'Pending review'").fetchone()[0]

    def user_matches(user_id):
        with database() as db:
            rows = db.execute("""
                SELECT matches.match_score, matches.status,
                       lost_reports.id AS lost_id, lost_reports.item_name AS lost_name,
                       lost_reports.status AS lost_status
                FROM matches
                JOIN lost_reports ON lost_reports.id = matches.lost_report_id
                WHERE lost_reports.user_id = ? AND matches.status = 'Confirmed'
                ORDER BY matches.id DESC
            """, (user_id,)).fetchall()
        return [dict(row, label=match_label(row["match_score"])) for row in rows]

    @blueprint.route("/smart-matches")
    @login_required
    def view():
        user_id = session["user_id"]
        is_admin = session.get("role") == "admin"
        if is_admin:
            refresh_matches()
        query = """
            SELECT matches.id, matches.match_score, matches.status,
                   lost_reports.id AS lost_id, lost_reports.item_name AS lost_name,
                   lost_reports.category AS lost_category, lost_reports.color AS lost_color,
                   lost_reports.brand AS lost_brand, lost_reports.lost_location,
                   lost_reports.lost_date, lost_reports.unique_features,
                   lost_reports.status AS lost_status,
                   found_reports.item_name AS found_name, found_reports.category AS found_category,
                   found_reports.color AS found_color, found_reports.brand AS found_brand,
                   found_reports.found_location, found_reports.found_date,
                   {private_column}
                   (SELECT status FROM claims WHERE claims.lost_report_id = lost_reports.id
                    ORDER BY claims.id DESC LIMIT 1) AS claim_status
            FROM matches
            JOIN lost_reports ON lost_reports.id = matches.lost_report_id
            JOIN found_reports ON found_reports.id = matches.found_report_id
        """.format(private_column="found_reports.private_features," if is_admin else "")
        params = ()
        if not is_admin:
            query += " WHERE lost_reports.user_id = ? AND matches.status = 'Confirmed'"
            params = (user_id,)
        query += " ORDER BY matches.status = 'Pending review' DESC, matches.match_score DESC, matches.id DESC"
        with database() as db:
            rows = db.execute(query, params).fetchall()
            notifications = db.execute(
                "SELECT * FROM notifications WHERE user_id = ? AND is_read = 0 ORDER BY id DESC",
                (user_id,),
            ).fetchall()
            db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user_id,))
        matches = [dict(row, label=match_label(row["match_score"])) for row in rows]
        return render_template(
            "smart_matches.html",
            matches=matches,
            notifications=notifications,
            is_admin=is_admin,
        )

    @blueprint.route("/admin/match/<int:match_id>", methods=["POST"])
    @admin_required
    def update(match_id):
        status = request.form.get("status", "")
        if status not in ("Confirmed", "Rejected"):
            abort(400)
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            match = db.execute("""
                SELECT matches.status, matches.lost_report_id, matches.found_report_id,
                       lost_reports.user_id, lost_reports.item_name,
                       lost_reports.status AS lost_status, found_reports.status AS found_status
                FROM matches
                JOIN lost_reports ON lost_reports.id = matches.lost_report_id
                JOIN found_reports ON found_reports.id = matches.found_report_id
                WHERE matches.id = ?
            """, (match_id,)).fetchone()
            if not match or match["status"] != "Pending review":
                flash("This match has already been decided or is no longer available.", "warning")
                return redirect(url_for("smart_matches.view"))
            if status == "Confirmed":
                if match["lost_status"] != "Submitted" or match["found_status"] != "In custody":
                    flash("One of these items is no longer available for matching.", "warning")
                    return redirect(url_for("smart_matches.view"))
                db.execute(
                    "UPDATE matches SET status = 'Confirmed', notified_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (match_id,),
                )
                db.execute("UPDATE lost_reports SET status = 'Matched' WHERE id = ?", (match["lost_report_id"],))
                db.execute("UPDATE found_reports SET status = 'Matched' WHERE id = ?", (match["found_report_id"],))
                drop_pending(db, match["lost_report_id"], match["found_report_id"])
                notify(
                    db, match["user_id"], match_id, "Match confirmed",
                    f"The team confirmed a match for your {match['item_name']}. Submit a claim to get it back.",
                )
                flash("Match accepted. The user can now see it.", "success")
            else:
                db.execute("UPDATE matches SET status = 'Rejected' WHERE id = ?", (match_id,))
                flash("Match rejected. The user will not see it.", "success")
        return redirect(url_for("smart_matches.view"))

    init_tables()
    app.register_blueprint(blueprint)
    app.extensions["smart_matches"] = {
        "match_lost_report": match_lost_report,
        "match_found_report": match_found_report,
        "user_matches": user_matches,
        "pending_count": pending_count,
        "close_returned": close_returned,
        "reopen": reopen,
    }