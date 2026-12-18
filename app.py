import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import Flask, flash, redirect, render_template, request, url_for


def create_app(test_config=None):
    app = Flask(__name__, template_folder="templates")
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "local-development-key"),
        DATABASE=str(Path(app.instance_path) / "support.sqlite"),
    )

    if test_config:
        app.config.update(test_config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    initialize_database(app.config["DATABASE"])

    @app.get("/")
    def home():
        view = request.args.get("view", "overview")
        if view not in {"overview", "students", "grades", "timetable", "fees"}:
            view = "overview"

        query = request.args.get("q", "").strip()
        with closing(connect_database(app.config["DATABASE"])) as connection:
            students = connection.execute(
                """
                SELECT s.*,
                    COALESCE(AVG(g.score * 100.0 / g.max_score), 0) AS average_grade,
                    COALESCE((SELECT SUM(p.amount) FROM fee_payments p
                              WHERE p.student_id = s.id), 0) AS fees_paid
                FROM students s
                LEFT JOIN grades g ON g.student_id = s.id
                WHERE (? = '' OR s.name LIKE ? OR s.student_number LIKE ?)
                GROUP BY s.id
                ORDER BY s.name
                """,
                (query, "%" + query + "%", "%" + query + "%"),
            ).fetchall()
            grade_rows = connection.execute(
                """
                SELECT g.*, s.name AS student_name, s.student_number
                FROM grades g JOIN students s ON s.id = g.student_id
                ORDER BY g.created_at DESC, g.id DESC
                """
            ).fetchall()
            timetable_rows = connection.execute(
                """
                SELECT t.*, s.name AS student_name, s.student_number
                FROM timetable t JOIN students s ON s.id = t.student_id
                ORDER BY CASE t.day
                    WHEN 'Monday' THEN 1 WHEN 'Tuesday' THEN 2
                    WHEN 'Wednesday' THEN 3 WHEN 'Thursday' THEN 4
                    WHEN 'Friday' THEN 5 WHEN 'Saturday' THEN 6 ELSE 7 END,
                    t.start_time
                """
            ).fetchall()
            payment_rows = connection.execute(
                """
                SELECT p.*, s.name AS student_name, s.student_number
                FROM fee_payments p JOIN students s ON s.id = p.student_id
                ORDER BY p.paid_on DESC, p.id DESC
                """
            ).fetchall()
            totals = connection.execute(
                """
                SELECT COUNT(*) AS student_count,
                    COALESCE((SELECT SUM(tuition_fee) FROM students), 0) AS fees_due,
                    COALESCE((SELECT SUM(amount) FROM fee_payments), 0) AS fees_paid,
                    (SELECT COUNT(*) FROM grades) AS grade_count,
                    (SELECT COUNT(*) FROM timetable) AS class_count
                FROM students
                """
            ).fetchone()

        return render_template(
            "index.html",
            view=view,
            query=query,
            students=students,
            grades=grade_rows,
            timetable=timetable_rows,
            payments=payment_rows,
            totals=totals,
            today=datetime.now().strftime("%A, %B %d, %Y"),
            today_iso=datetime.now().date().isoformat(),
        )

    @app.post("/students")
    def add_student():
        fields = {
            "name": request.form.get("name", "").strip(),
            "email": request.form.get("email", "").strip(),
            "student_number": request.form.get("student_number", "").strip(),
            "class_name": request.form.get("class_name", "").strip(),
            "tuition_fee": request.form.get("tuition_fee", "").strip(),
        }
        try:
            tuition_fee = parse_amount(fields["tuition_fee"], "Tuition fee", allow_zero=True)
            if not fields["name"] or not fields["student_number"] or not fields["class_name"]:
                raise ValueError("Name, student ID, and class are required.")
            if len(fields["name"]) > 100 or len(fields["student_number"]) > 30:
                raise ValueError("Name or student ID is longer than allowed.")
            if len(fields["class_name"]) > 80:
                raise ValueError("Class name must be 80 characters or fewer.")
            if fields["email"] and (
                len(fields["email"]) > 254
                or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", fields["email"])
            ):
                raise ValueError("Please enter a valid email address.")
            with closing(connect_database(app.config["DATABASE"])) as connection:
                with connection:
                    connection.execute(
                        """
                        INSERT INTO students (name, email, student_number, class_name, tuition_fee)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            fields["name"], fields["email"], fields["student_number"],
                            fields["class_name"], tuition_fee,
                        ),
                    )
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("home", view="students"))
        except sqlite3.IntegrityError:
            flash("That student ID is already in use.", "danger")
            return redirect(url_for("home", view="students"))
        flash("Student added successfully.", "success")
        return redirect(url_for("home", view="students"))

    @app.post("/grades")
    def add_grade():
        try:
            student_id = parse_id(request.form.get("student_id", ""))
            subject = request.form.get("subject", "").strip()
            assessment = request.form.get("assessment", "").strip()
            score = parse_amount(request.form.get("score", ""), "Score", allow_zero=True)
            max_score = parse_amount(request.form.get("max_score", ""), "Maximum score")
            if not subject or not assessment or len(subject) > 80 or len(assessment) > 100:
                raise ValueError("Enter a subject and an assessment (up to 100 characters).")
            if score > max_score:
                raise ValueError("Score cannot be greater than the maximum score.")
            with closing(connect_database(app.config["DATABASE"])) as connection:
                with connection:
                    if not connection.execute(
                        "SELECT 1 FROM students WHERE id = ?", (student_id,)
                    ).fetchone():
                        raise ValueError("Please choose a valid student.")
                    connection.execute(
                        """
                        INSERT INTO grades (student_id, subject, assessment, score, max_score)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (student_id, subject, assessment, score, max_score),
                    )
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("home", view="grades"))
        flash("Grade recorded successfully.", "success")
        return redirect(url_for("home", view="grades"))

    @app.post("/timetable")
    def add_timetable_entry():
        try:
            student_id = parse_id(request.form.get("student_id", ""))
            subject = request.form.get("subject", "").strip()
            day = request.form.get("day", "")
            start_time = request.form.get("start_time", "")
            end_time = request.form.get("end_time", "")
            room = request.form.get("room", "").strip()
            if not subject or len(subject) > 80 or len(room) > 60:
                raise ValueError("Enter a subject and a room of 60 characters or fewer.")
            if day not in {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}:
                raise ValueError("Please select a valid day.")
            try:
                start = datetime.strptime(start_time, "%H:%M")
                end = datetime.strptime(end_time, "%H:%M")
            except ValueError:
                raise ValueError("Please enter valid class times.")
            if end <= start:
                raise ValueError("Class end time must be after its start time.")
            with closing(connect_database(app.config["DATABASE"])) as connection:
                with connection:
                    if not connection.execute(
                        "SELECT 1 FROM students WHERE id = ?", (student_id,)
                    ).fetchone():
                        raise ValueError("Please choose a valid student.")
                    overlap = connection.execute(
                        """
                        SELECT 1 FROM timetable
                        WHERE student_id = ? AND day = ?
                          AND start_time < ? AND end_time > ?
                        """,
                        (student_id, day, end_time, start_time),
                    ).fetchone()
                    if overlap:
                        raise ValueError("This class overlaps another class in the student's timetable.")
                    connection.execute(
                        """
                        INSERT INTO timetable (student_id, subject, day, start_time, end_time, room)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (student_id, subject, day, start_time, end_time, room),
                    )
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("home", view="timetable"))
        flash("Class added to the timetable.", "success")
        return redirect(url_for("home", view="timetable"))

    @app.post("/fees")
    def add_fee_payment():
        try:
            student_id = parse_id(request.form.get("student_id", ""))
            amount = parse_amount(request.form.get("amount", ""), "Payment amount")
            note = request.form.get("note", "").strip()
            paid_on = request.form.get("paid_on", "").strip() or datetime.now().date().isoformat()
            if len(note) > 120:
                raise ValueError("Payment note must be 120 characters or fewer.")
            try:
                datetime.strptime(paid_on, "%Y-%m-%d")
            except ValueError:
                raise ValueError("Please enter a valid payment date.")
            with closing(connect_database(app.config["DATABASE"])) as connection:
                with connection:
                    if not connection.execute(
                        "SELECT 1 FROM students WHERE id = ?", (student_id,)
                    ).fetchone():
                        raise ValueError("Please choose a valid student.")
                    connection.execute(
                        """
                        INSERT INTO fee_payments (student_id, amount, note, paid_on)
                        VALUES (?, ?, ?, ?)
                        """,
                        (student_id, amount, note, paid_on),
                    )
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("home", view="fees"))
        flash("Fee payment recorded.", "success")
        return redirect(url_for("home", view="fees"))

    @app.post("/support")
    def support():
        fields = {
            "name": request.form.get("name", ""),
            "email": request.form.get("email", ""),
            "reference": request.form.get("reference", ""),
            "message": request.form.get("message", ""),
        }

        try:
            create_support_ticket(app.config["DATABASE"], **fields)
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("index.html", form=fields), 400

        flash("Your support request is in. Our team will be in touch shortly.", "success")
        return redirect(url_for("home") + "#support")

    return app


def initialize_database(database_path):
    with closing(sqlite3.connect(database_path)) as connection:
        with connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS support_tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    reference TEXT,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS students (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    student_number TEXT NOT NULL UNIQUE,
                    class_name TEXT NOT NULL,
                    tuition_fee REAL NOT NULL DEFAULT 0 CHECK (tuition_fee >= 0),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS grades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                    subject TEXT NOT NULL,
                    assessment TEXT NOT NULL,
                    score REAL NOT NULL CHECK (score >= 0),
                    max_score REAL NOT NULL CHECK (max_score > 0),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS timetable (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                    subject TEXT NOT NULL,
                    day TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    room TEXT NOT NULL DEFAULT ''
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS fee_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                    amount REAL NOT NULL CHECK (amount > 0),
                    note TEXT NOT NULL DEFAULT '',
                    paid_on TEXT NOT NULL
                )
                """
            )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS students (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        email TEXT NOT NULL DEFAULT '',
                        student_number TEXT NOT NULL UNIQUE,
                        class_name TEXT NOT NULL,
                        tuition_fee REAL NOT NULL DEFAULT 0 CHECK (tuition_fee >= 0),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS grades (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                        subject TEXT NOT NULL,
                        assessment TEXT NOT NULL,
                        score REAL NOT NULL CHECK (score >= 0),
                        max_score REAL NOT NULL CHECK (max_score > 0),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS timetable (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                        subject TEXT NOT NULL,
                        day TEXT NOT NULL,
                        start_time TEXT NOT NULL,
                        end_time TEXT NOT NULL,
                        room TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS fee_payments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                        amount REAL NOT NULL CHECK (amount > 0),
                        note TEXT NOT NULL DEFAULT '',
                        paid_on TEXT NOT NULL
                    )
                    """
                )


def connect_database(database_path):
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def parse_id(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError("Please select a valid student.")
    if parsed < 1:
        raise ValueError("Please select a valid student.")
    return parsed


def parse_amount(value, label, allow_zero=False):
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid number.")
    if not 0 <= amount <= 1_000_000_000 or (amount == 0 and not allow_zero):
        qualifier = "zero or greater" if allow_zero else "greater than zero"
        raise ValueError(f"{label} must be {qualifier}.")
    return round(amount, 2)


def create_support_ticket(database_path, name, email, reference, message):
    name = name.strip()
    email = email.strip()
    reference = reference.strip()
    message = message.strip()

    if not name or not email or not message:
        raise ValueError("Please complete your name, email, and message.")
    if len(name) > 100 or len(email) > 254 or len(reference) > 80:
        raise ValueError("One or more fields are longer than allowed.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Please enter a valid email address.")
    if len(message) > 2000:
        raise ValueError("Please keep your message under 2,000 characters.")

    with closing(sqlite3.connect(database_path)) as connection:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO support_tickets (name, email, reference, message)
                VALUES (?, ?, ?, ?)
                """,
                (name, email, reference, message),
            )
            return cursor.lastrowid


app = create_app()


if __name__ == "__main__":
    app.run(debug=True)
