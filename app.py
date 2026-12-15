import os
import secrets
import uuid
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from functools import wraps
from pathlib import Path
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from smart_matches import init_smart_matches

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "findora.db"
SECRET_PATH = BASE_DIR / ".secret_key"


def load_secret_key():
    key = os.environ.get("FINDORA_SECRET_KEY")
    if key:
        return key
    if not SECRET_PATH.exists():
        SECRET_PATH.write_text(secrets.token_hex(32))
    return SECRET_PATH.read_text().strip()


app = Flask(__name__)
app.secret_key = load_secret_key()
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
MAIL_SERVER = "smtp.gmail.com"
MAIL_PORT = 587

MAIL_USERNAME = os.environ.get("FINDORA_EMAIL", "")
MAIL_PASSWORD = os.environ.get("FINDORA_EMAIL_PASSWORD", "")

UPLOAD_FOLDER = os.path.join(app.static_folder, "uploads", "lost_items")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
CLAIM_STATUSES = ["Pending review", "More proof needed", "Verified", "Rejected", "Returned"]
CLOSED_CLAIM_STATUSES = ["Rejected", "Returned"]
BLOCKING_CLAIM_STATUSES = ["Pending review", "Verified", "Returned"]


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user'
        );
        CREATE TABLE IF NOT EXISTS lost_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            item_name TEXT NOT NULL,
            category TEXT NOT NULL,
            color TEXT NOT NULL,
            brand TEXT,
            lost_location TEXT NOT NULL,
            lost_date TEXT,
            unique_features TEXT NOT NULL,
            photo_path TEXT,
            status TEXT NOT NULL DEFAULT 'Submitted',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS found_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_name TEXT NOT NULL,
            category TEXT NOT NULL,
            color TEXT NOT NULL,
            brand TEXT,
            found_location TEXT NOT NULL,
            found_date TEXT,
            private_features TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'In custody'
        );
        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lost_report_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            proof_description TEXT NOT NULL,
            evidence_reference TEXT,
            status TEXT NOT NULL DEFAULT 'Pending review',
            admin_notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(lost_report_id) REFERENCES lost_reports(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        """)
        columns = [row["name"] for row in db.execute("PRAGMA table_info(lost_reports)")]
        if "photo_path" not in columns:
            db.execute("ALTER TABLE lost_reports ADD COLUMN photo_path TEXT")


def valid_past_date(value):
    if not value:
        return True
    try:
        return datetime.strptime(value, "%Y-%m-%d").date() <= date.today()
    except ValueError:
        return False


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in as an administrator.", "warning")
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


@app.errorhandler(413)
def file_too_large(error):
    flash("The photo is too large. Please upload an image under 5 MB.", "danger")
    return redirect(request.path)


@app.route("/")
def home():
    return render_template("home.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or "@" not in email or len(password) < 8:
            flash("Enter your name, a valid email and a password with at least 8 characters.", "danger")
            return render_template("register.html")
        try:
            with get_db() as db:
                db.execute(
                    "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
                    (name, email, generate_password_hash(password))
                )
            flash("Account created. You can now log in.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("That email is already registered.", "danger")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with get_db() as db:
            user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["name"] = user["name"]
            session["role"] = user["role"]
            return redirect(url_for("admin_dashboard" if user["role"] == "admin" else "dashboard"))
        flash("Incorrect email or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("home"))


@app.route("/dashboard")
@login_required
def dashboard():
    user_id = session["user_id"]
    matches = app.extensions["smart_matches"]["user_matches"](user_id)

    with get_db() as db:
        reports = db.execute(
            "SELECT * FROM lost_reports WHERE user_id = ? ORDER BY id DESC", (user_id,)
        ).fetchall()
        claims = db.execute(
            "SELECT * FROM claims WHERE user_id = ? ORDER BY id DESC", (user_id,)
        ).fetchall()
        found_count = db.execute(
            "SELECT COUNT(*) FROM found_reports WHERE status != 'Returned'"
        ).fetchone()[0]

    claimed_ids = {c["lost_report_id"] for c in claims if c["status"] in BLOCKING_CLAIM_STATUSES}

    return render_template(
        "dashboard.html",
        reports=reports,
        claims=claims,
        claimed_ids=claimed_ids,
        lost_count=len(reports),
        found_count=found_count,
        claim_count=len(claims),
        recent_reports=reports[:5],
        matches=matches
    )


@app.route("/report-lost", methods=["GET", "POST"])
@login_required
def report_lost():
    if request.method == "POST":
        fields = [
            request.form.get("item_name", "").strip(),
            request.form.get("category", "").strip(),
            request.form.get("color", "").strip(),
            request.form.get("lost_location", "").strip(),
            request.form.get("unique_features", "").strip()
        ]

        if not all(fields):
            flash("Please complete all required fields.", "danger")
            return render_template("report_lost.html")

        lost_date = request.form.get("lost_date", "")
        if not valid_past_date(lost_date):
            flash("The lost date must be a valid date that is not in the future.", "danger")
            return render_template("report_lost.html")

        photo = request.files.get("item_photo")
        photo_path = None

        if photo and photo.filename:
            original_name = secure_filename(photo.filename)
            extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""

            if extension not in ALLOWED_IMAGE_EXTENSIONS:
                flash("Please upload JPG, JPEG, PNG or WEBP images only.", "danger")
                return render_template("report_lost.html")

            new_filename = f"{uuid.uuid4().hex}.{extension}"
            photo.save(os.path.join(UPLOAD_FOLDER, new_filename))
            photo_path = f"uploads/lost_items/{new_filename}"

        with get_db() as db:
            cursor = db.execute("""
                INSERT INTO lost_reports
                (user_id, item_name, category, color, brand, lost_location,
                 lost_date, unique_features, photo_path)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session["user_id"], fields[0], fields[1], fields[2],
                request.form.get("brand", "").strip(), fields[3],
                lost_date, fields[4], photo_path
            ))

        app.extensions["smart_matches"]["match_lost_report"](cursor.lastrowid)
        flash("Your lost-item report has been submitted privately.", "success")
        return redirect(url_for("dashboard"))

    return render_template("report_lost.html")


@app.route("/claim/<int:report_id>", methods=["GET", "POST"])
@login_required
def submit_claim(report_id):
    with get_db() as db:
        report = db.execute(
            "SELECT * FROM lost_reports WHERE id = ? AND user_id = ?",
            (report_id, session["user_id"])
        ).fetchone()
        latest = db.execute(
            "SELECT * FROM claims WHERE lost_report_id = ? ORDER BY id DESC LIMIT 1",
            (report_id,)
        ).fetchone()
    if not report:
        abort(404)
    if report["status"] == "Returned" or (latest and latest["status"] in BLOCKING_CLAIM_STATUSES):
        flash("A claim for this item is already being handled.", "warning")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        proof = request.form.get("proof_description", "").strip()
        evidence = request.form.get("evidence_reference", "").strip()
        if len(proof) < 20:
            flash("Please provide at least 20 characters describing your ownership proof.", "danger")
            return render_template("claim.html", report=report)
        with get_db() as db:
            if latest and latest["status"] == "More proof needed":
                db.execute("""
                    UPDATE claims SET proof_description = ?, evidence_reference = ?,
                    status = 'Pending review' WHERE id = ?
                """, (proof, evidence, latest["id"]))
            else:
                db.execute("""
                    INSERT INTO claims (lost_report_id, user_id, proof_description, evidence_reference)
                    VALUES (?, ?, ?, ?)
                """, (report_id, session["user_id"], proof, evidence))
        flash("Your ownership claim has been sent to the Findora verification team.", "success")
        return redirect(url_for("dashboard"))
    return render_template("claim.html", report=report)


@app.route("/admin")
@admin_required
def admin_dashboard():
    pending_matches = app.extensions["smart_matches"]["pending_count"]()
    with get_db() as db:
        lost = db.execute("""
            SELECT lost_reports.*, users.name AS reporter_name, users.email AS reporter_email
            FROM lost_reports JOIN users ON users.id = lost_reports.user_id
            ORDER BY lost_reports.id DESC
        """).fetchall()
        found = db.execute("SELECT * FROM found_reports ORDER BY id DESC").fetchall()
        claims = db.execute("""
            SELECT claims.*, users.name AS claimant_name, users.email AS claimant_email,
                   lost_reports.item_name
            FROM claims
            JOIN users ON users.id = claims.user_id
            JOIN lost_reports ON lost_reports.id = claims.lost_report_id
            ORDER BY claims.id DESC
        """).fetchall()
    return render_template(
        "admin.html",
        lost=lost,
        found=found,
        claims=claims,
        claim_statuses=CLAIM_STATUSES,
        closed_statuses=CLOSED_CLAIM_STATUSES,
        open_claims=sum(c["status"] not in CLOSED_CLAIM_STATUSES for c in claims),
        pending_matches=pending_matches
    )


@app.route("/admin/add-found", methods=["POST"])
@admin_required
def add_found():
    required = ["item_name", "category", "color", "found_location", "private_features"]
    values = [request.form.get(k, "").strip() for k in required]
    if not all(values):
        flash("Complete all required found-item fields.", "danger")
        return redirect(url_for("admin_dashboard"))
    found_date = request.form.get("found_date", "")
    if not valid_past_date(found_date):
        flash("The found date must be a valid date that is not in the future.", "danger")
        return redirect(url_for("admin_dashboard"))
    with get_db() as db:
        cursor = db.execute("""
            INSERT INTO found_reports
            (item_name, category, color, brand, found_location, found_date, private_features)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            values[0], values[1], values[2], request.form.get("brand", "").strip(),
            values[3], found_date, values[4]
        ))
    match_count = app.extensions["smart_matches"]["match_found_report"](cursor.lastrowid)
    flash("Private found-item record added. It is not visible to public users.", "success")
    if match_count:
        flash(f"{match_count} smart match(es) found. Open Smart Matches to review.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/claim/<int:claim_id>", methods=["POST"])
@admin_required
def update_claim(claim_id):
    status = request.form.get("status", "")
    notes = request.form.get("admin_notes", "").strip()
    if status not in CLAIM_STATUSES:
        abort(400)
    with get_db() as db:
        claim = db.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        if not claim:
            abort(404)
        if claim["status"] in CLOSED_CLAIM_STATUSES:
            flash("This claim is already closed.", "warning")
            return redirect(url_for("admin_dashboard"))
        db.execute("UPDATE claims SET status = ?, admin_notes = ? WHERE id = ?",
                   (status, notes, claim_id))
    if status == "Returned":
        app.extensions["smart_matches"]["close_returned"](claim["lost_report_id"])
    elif status == "Rejected":
        app.extensions["smart_matches"]["reopen"](claim["lost_report_id"])
    flash("Claim status updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.cli.command("create-admin")
def create_admin():
    import getpass
    name = input("Admin name: ").strip()
    email = input("Admin email: ").strip().lower()
    password = getpass.getpass("Admin password (minimum 12 characters): ")
    if len(password) < 12:
        print("Password must contain at least 12 characters.")
        return
    try:
        with get_db() as db:
            db.execute(
                "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, 'admin')",
                (name, email, generate_password_hash(password))
            )
        print("Administrator account created.")
    except sqlite3.IntegrityError:
        print("That email already exists.")


init_db()
init_smart_matches(app, get_db, login_required, admin_required)

if __name__ == "__main__":
    app.run(debug=os.environ.get("FINDORA_DEBUG") == "1")