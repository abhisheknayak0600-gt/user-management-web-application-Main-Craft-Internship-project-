from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3
import re
from pathlib import Path
from datetime import datetime

app = Flask(__name__)
app.secret_key = "userflow-secret-key"

DB = Path(__file__).resolve().parent / "database.db"
ROLES = ["admin", "editor", "viewer"]


# DATABASE CONNECTION
def connect_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


# CHECK WHETHER ADMIN EXISTS
def check_admin(conn, exclude_user_id=None):

    if exclude_user_id is None:
        result = conn.execute("""
            SELECT id FROM users
            WHERE role = 'admin'
            LIMIT 1
        """).fetchone()
    else:
        result = conn.execute("""
            SELECT id FROM users
            WHERE role = 'admin' AND id != ?
            LIMIT 1
        """, (exclude_user_id,)).fetchone()

    return result is not None


# CREATE DATABASE
def init_db():

    conn = connect_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL DEFAULT 'viewer',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    columns = [
        row["name"]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    ]

    if "role" not in columns:
        conn.execute("""
            ALTER TABLE users
            ADD COLUMN role TEXT NOT NULL DEFAULT 'viewer'
        """)

    # Add registration date to existing database
    if "created_at" not in columns:
        conn.execute("""
            ALTER TABLE users
            ADD COLUMN created_at TEXT
        """)

    # Normalize roles
    conn.execute("DROP INDEX IF EXISTS one_admin")

    conn.execute("""
        UPDATE users
        SET role = LOWER(TRIM(role))
    """)

    conn.execute("""
        UPDATE users
        SET role = 'viewer'
        WHERE role NOT IN ('admin', 'editor', 'viewer')
        OR role IS NULL
    """)

    # Keep only one Admin
    conn.execute("""
        UPDATE users
        SET role = 'viewer'
        WHERE role = 'admin'
        AND id NOT IN (
            SELECT id FROM users
            WHERE role = 'admin'
            ORDER BY id
            LIMIT 1
        )
    """)

    # Database-level single Admin restriction
    conn.execute("""
        CREATE UNIQUE INDEX one_admin
        ON users(role)
        WHERE role = 'admin'
    """)

    conn.commit()
    conn.close()


init_db()


# VALIDATION
def validate_user(name, email, role):

    if not name or not email or not role:
        return "All fields are required!"

    if len(name) > 100:
        return "Name is too long!"

    if len(email) > 150:
        return "Email is too long!"

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return "Enter a valid email!"

    if role not in ROLES:
        return "Invalid role!"

    return None


# DASHBOARD PAGE
@app.route("/")
def index():

    conn = connect_db()

    stats = conn.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN role='admin' THEN 1 ELSE 0 END) AS admins,
            SUM(CASE WHEN role='editor' THEN 1 ELSE 0 END) AS editors,
            SUM(CASE WHEN role='viewer' THEN 1 ELSE 0 END) AS viewers
        FROM users
    """).fetchone()

    recent_users = conn.execute("""
        SELECT * FROM users
        ORDER BY
            CASE WHEN role = 'admin' THEN 0 ELSE 1 END ASC,
            id ASC
        LIMIT 5
    """).fetchall()

    admin_exists = check_admin(conn)

    conn.close()

    return render_template(
        "index.html",
        stats=stats,
        users=recent_users,
        admin_exists=admin_exists,
        next_page="dashboard"
    )


# ALL USERS PAGE + SEARCH + SORT + FILTER
@app.route("/users")
def users_page():

    search = request.args.get("search", "").strip()
    role = request.args.get("role", "all").strip().lower()
    sort = request.args.get("sort", "oldest").strip().lower()

    if role not in ["all"] + ROLES:
        role = "all"

    # Allowed sorting options
    sort_options = {
        "oldest": "id ASC",
        "newest": "id DESC",
        "name_asc": "LOWER(name) ASC, id ASC",
        "name_desc": "LOWER(name) DESC, id ASC"
    }

    if sort not in sort_options:
        sort = "oldest"

    query = "SELECT * FROM users WHERE 1=1"
    values = []

    # Search by ID, User ID, name and email
    if search:

        search_value = f"%{search}%"

        query += """
            AND (
                CAST(id AS TEXT) LIKE ?
                OR ('USR-' || printf('%04d', id)) LIKE ?
                OR name LIKE ?
                OR email LIKE ?
            )
        """

        values.extend([search_value] * 4)

    # Role filter
    if role in ROLES:
        query += " AND role = ?"
        values.append(role)

    # Admin first, then selected sorting
    query += """
        ORDER BY
            CASE WHEN role = 'admin' THEN 0 ELSE 1 END ASC,
    """ + sort_options[sort]

    conn = connect_db()

    users = conn.execute(query, values).fetchall()

    admin_exists = check_admin(conn)

    conn.close()

    return render_template(
        "users.html",
        users=users,
        search=search,
        selected_role=role,
        selected_sort=sort,
        admin_exists=admin_exists
    )


# ADD USER
@app.route("/add", methods=["GET", "POST"])
def add_user():

    if request.method == "GET":

        conn = connect_db()
        admin_exists = check_admin(conn)
        conn.close()

        return render_template(
            "add_user.html",
            form={},
            admin_exists=admin_exists
        )

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    role = request.form.get("role", "").strip().lower()
    next_page = request.form.get("next_page", "users")

    destination = (
        url_for("index")
        if next_page == "dashboard"
        else url_for("users_page")
    )

    error = validate_user(name, email, role)

    if error:
        flash(error, "error")
        return redirect(destination)

    conn = connect_db()

    try:

        existing_email = conn.execute("""
            SELECT id FROM users
            WHERE LOWER(email) = LOWER(?)
        """, (email,)).fetchone()

        if existing_email:
            flash("Email already exists!", "error")
            return redirect(destination)

        if role == "admin" and check_admin(conn):
            flash("Only one Admin is allowed!", "error")
            return redirect(destination)

        registration_date = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        conn.execute("""
            INSERT INTO users (name, email, role, created_at)
            VALUES (?, ?, ?, ?)
        """, (name, email, role, registration_date))

        conn.commit()

        flash("User added successfully!", "success")

    except sqlite3.IntegrityError:

        flash(
            "Email already exists or Admin already assigned!",
            "error"
        )

    finally:
        conn.close()

    return redirect(destination)


# EDIT USER
@app.route("/edit/<int:user_id>", methods=["GET", "POST"])
def edit_user(user_id):

    conn = connect_db()

    user = conn.execute("""
        SELECT * FROM users WHERE id = ?
    """, (user_id,)).fetchone()

    if user is None:
        conn.close()
        flash("User not found!", "error")
        return redirect(url_for("users_page"))

    admin_taken_by_other = check_admin(
        conn,
        exclude_user_id=user_id
    )

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        role = request.form.get("role", "").strip().lower()

        error = validate_user(name, email, role)

        if error:
            conn.close()
            flash(error, "error")
            return redirect(url_for("edit_user", user_id=user_id))

        duplicate_email = conn.execute("""
            SELECT id FROM users
            WHERE LOWER(email) = LOWER(?)
            AND id != ?
        """, (email, user_id)).fetchone()

        if duplicate_email:
            conn.close()
            flash("Email already exists!", "error")
            return redirect(url_for("edit_user", user_id=user_id))

        if role == "admin" and admin_taken_by_other:
            conn.close()
            flash("Another Admin is already assigned!", "error")
            return redirect(url_for("edit_user", user_id=user_id))

        try:

            conn.execute("""
                UPDATE users
                SET name = ?, email = ?, role = ?
                WHERE id = ?
            """, (name, email, role, user_id))

            conn.commit()

            flash("User updated successfully!", "success")

        except sqlite3.IntegrityError:

            flash(
                "Email already exists or Admin already assigned!",
                "error"
            )

        finally:
            conn.close()

        return redirect(url_for("users_page"))

    conn.close()

    return render_template(
        "edit_user.html",
        user=user,
        admin_taken_by_other=admin_taken_by_other
    )


# DELETE USER
@app.route("/delete/<int:user_id>", methods=["POST"])
def delete_user(user_id):

    conn = connect_db()

    conn.execute("""
        DELETE FROM users WHERE id = ?
    """, (user_id,))

    conn.commit()
    conn.close()

    flash("User deleted successfully!", "success")

    return redirect(url_for("users_page"))


# RUN APPLICATION
if __name__ == "__main__":
    app.run(debug=True)