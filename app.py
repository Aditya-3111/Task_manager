from flask import Flask, render_template, request, redirect, url_for, session, jsonify, abort
import json, os, datetime, uuid
from collections import defaultdict
import mysql.connector
from mysql.connector import errorcode
import bcrypt
from dotenv import load_dotenv
# Load .env file
load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY")

# ---------- MySQL CONFIG ----------
DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
    "database": os.getenv("DB_NAME"),
    "raise_on_warnings": True,
    "autocommit": True
}

USERS_FILE = "users.json"
TASKS_FILE = "tasks.json"

# ---------- DB CONNECTION HELPERS ----------
def get_conn_without_db():
    return mysql.connector.connect(
        host=DB_CONFIG["host"],
        user=DB_CONFIG["user"],
        password=DB_CONFIG["password"]
    )

def get_db():
    return mysql.connector.connect(**DB_CONFIG)

# ---------- INIT DB & MIGRATION ----------
def init_db_and_tables():
    # create database if not exists
    try:
        conn0 = get_conn_without_db()
        cur0 = conn0.cursor()
        cur0.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_CONFIG['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
        cur0.close()
        conn0.close()
    except mysql.connector.Error as err:
        print("DB init error:", err)
        raise

    conn = get_db()
    cur = conn.cursor()

    # users table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        username VARCHAR(150) PRIMARY KEY,
        name VARCHAR(255),
        password TEXT,
        role VARCHAR(50)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """)

    # tasks table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id VARCHAR(100) PRIMARY KEY,
        task TEXT,
        assign_by VARCHAR(150),
        assign_to VARCHAR(150),
        deadline DATE,
        assign_date DATETIME,
        completed TINYINT(1) DEFAULT 0,
        completion_time DATETIME NULL,
        rejected TINYINT(1) DEFAULT 0,
        reject_reason TEXT,
        duration_days INT DEFAULT 0
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """)

    # history table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS history (
        hid BIGINT AUTO_INCREMENT PRIMARY KEY,
        task_id VARCHAR(100),
        assign_by VARCHAR(150),
        assign_to VARCHAR(150),
        assign_date DATETIME,
        completed TINYINT(1) DEFAULT 0,
        completion_time DATETIME NULL,
        rejected TINYINT(1) DEFAULT 0,
        reject_reason TEXT,
        duration_hours DOUBLE DEFAULT 0,
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """)

    # feedbacks table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS feedbacks (
        fid BIGINT AUTO_INCREMENT PRIMARY KEY,
        task_id VARCHAR(100),
        by_user VARCHAR(150),
        message TEXT,
        time DATETIME,
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """)

    conn.commit()
    cur.close()
    conn.close()

    # migrate JSON if present
    migrate_json_to_db_if_present()

def migrate_json_to_db_if_present():
    # Migrate users.json -> users table (insert-ignore)
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r") as f:
                users = json.load(f)
        except Exception:
            users = []
        if users:
            conn = get_db()
            cur = conn.cursor()
            for u in users:
                # password in JSON might already be bcrypt hashed; insert as-is
                try:
                    cur.execute("""
                        INSERT IGNORE INTO users (username, name, password, role)
                        VALUES (%s, %s, %s, %s)
                    """, (u.get("username"), u.get("name"), u.get("password"), u.get("role")))
                except Exception as ex:
                    print("migrate users error:", ex)
            conn.commit()
            cur.close()
            conn.close()
        # Optionally keep or remove JSON file. Kept intentionally.

    # Migrate tasks.json -> tasks/history/feedbacks
    if os.path.exists(TASKS_FILE):
        try:
            with open(TASKS_FILE, "r") as f:
                tasks = json.load(f)
        except Exception:
            tasks = []
        if tasks:
            conn = get_db()
            cur = conn.cursor()
            for t in tasks:
                tid = t.get("id") or str(uuid.uuid4())
                # parse deadline and assign_date safely
                dl = None
                if t.get("deadline"):
                    try:
                        dl = datetime.datetime.strptime(t.get("deadline"), "%Y-%m-%d").date()
                    except:
                        dl = None
                ad = None
                if t.get("assign_date"):
                    try:
                        ad = datetime.datetime.strptime(t.get("assign_date"), "%Y-%m-%d %H:%M:%S")
                    except:
                        ad = None
                try:
                    cur.execute("""
                        INSERT IGNORE INTO tasks (id, task, assign_by, assign_to, deadline, assign_date, completed, completion_time, rejected, reject_reason, duration_days)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """, (
                        tid,
                        t.get("task"),
                        t.get("assign_by"),
                        t.get("assign_to"),
                        dl,
                        ad,
                        1 if t.get("completed") else 0,
                        t.get("completion_time") if t.get("completion_time") else None,
                        1 if t.get("rejected") else 0,
                        t.get("reject_reason"),
                        int(t.get("duration_days", 0))
                    ))
                except Exception as ex:
                    print("migrate task insert error:", ex)

                # history rows
                for h in t.get("history", []) if isinstance(t.get("history", []), list) else []:
                    had = None
                    if h.get("assign_date"):
                        try:
                            had = datetime.datetime.strptime(h.get("assign_date"), "%Y-%m-%d %H:%M:%S")
                        except:
                            had = None
                    try:
                        cur.execute("""
                            INSERT INTO history (task_id, assign_by, assign_to, assign_date, completed, completion_time, rejected, reject_reason, duration_hours)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """, (
                            tid,
                            h.get("assign_by"),
                            h.get("assign_to"),
                            had,
                            1 if h.get("completed") else 0,
                            h.get("completion_time") if h.get("completion_time") else None,
                            1 if h.get("rejected") else 0,
                            h.get("reject_reason"),
                            float(h.get("duration_hours", 0))
                        ))
                    except Exception as ex:
                        print("migrate history error:", ex)

                # feedbacks
                for fb in t.get("feedbacks", []) if isinstance(t.get("feedbacks", []), list) else []:
                    ftime = None
                    if fb.get("time"):
                        try:
                            ftime = datetime.datetime.strptime(fb.get("time"), "%Y-%m-%d %H:%M:%S")
                        except:
                            ftime = None
                    try:
                        cur.execute("""
                            INSERT INTO feedbacks (task_id, by_user, message, time)
                            VALUES (%s,%s,%s,%s)
                        """, (
                            tid,
                            fb.get("by"),
                            fb.get("message"),
                            ftime
                        ))
                    except Exception as ex:
                        print("migrate feedback error:", ex)
            conn.commit()
            cur.close()
            conn.close()
        # kept JSON file intentionally

# Initialize DB
init_db_and_tables()

# ---------- UTILS / DATA ACCESS ----------
def read_users():
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT username, name, password, role FROM users")
    rows = cur.fetchall() or []
    cur.close()
    conn.close()
    return rows

def save_users(data):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM users")
    for u in data:
        cur.execute("""
            INSERT INTO users (username, name, password, role)
            VALUES (%s,%s,%s,%s)
        """, (u.get("username"), u.get("name"), u.get("password"), u.get("role")))
    conn.commit()
    cur.close()
    conn.close()

def read_tasks():
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT id, task, assign_by, assign_to,
               DATE_FORMAT(deadline, '%Y-%m-%d') as deadline,
               DATE_FORMAT(assign_date, '%Y-%m-%d %H:%i:%s') as assign_date,
               completed, DATE_FORMAT(completion_time, '%Y-%m-%d %H:%i:%s') as completion_time,
               rejected, reject_reason, duration_days
        FROM tasks
    """)
    tasks = cur.fetchall() or []
    # attach history & feedbacks for each task
    for t in tasks:
        tid = t.get("id")
        ch = conn.cursor(dictionary=True)
        ch.execute("""
            SELECT assign_by, assign_to,
                   DATE_FORMAT(assign_date, '%Y-%m-%d %H:%i:%s') as assign_date,
                   completed, DATE_FORMAT(completion_time, '%Y-%m-%d %H:%i:%s') as completion_time,
                   rejected, reject_reason, duration_hours
            FROM history WHERE task_id=%s ORDER BY hid ASC
        """, (tid,))
        hrows = ch.fetchall() or []
        hist = []
        for hr in hrows:
            hist.append({
                "assign_by": hr.get("assign_by") or "",
                "assign_to": hr.get("assign_to") or "",
                "assign_date": hr.get("assign_date") or (t.get("assign_date") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                "completed": bool(hr.get("completed")),
                "completion_time": hr.get("completion_time") or "",
                "rejected": bool(hr.get("rejected")),
                "reject_reason": hr.get("reject_reason") or "",
                "duration_hours": float(hr.get("duration_hours") or 0.0)
            })
        ch.close()
        t["history"] = hist

        cf = conn.cursor(dictionary=True)
        cf.execute("""
            SELECT by_user, message, DATE_FORMAT(time, '%Y-%m-%d %H:%i:%s') as time FROM feedbacks WHERE task_id=%s ORDER BY fid ASC
        """, (tid,))
        frows = cf.fetchall() or []
        fbs = []
        for fr in frows:
            fbs.append({
                "by": fr.get("by_user") or "",
                "message": fr.get("message") or "",
                "time": fr.get("time") or ""
            })
        cf.close()
        t["feedbacks"] = fbs

        t["completed"] = bool(t.get("completed"))
        t["rejected"] = bool(t.get("rejected"))
        t["work_summary"] = compute_work_summary(t)
    cur.close()
    conn.close()
    return tasks

def save_tasks(data):
    conn = get_db()
    cur = conn.cursor()
    # wipe all and re-insert (keeps parity with JSON-based save)
    cur.execute("DELETE FROM feedbacks")
    cur.execute("DELETE FROM history")
    cur.execute("DELETE FROM tasks")
    for t in data:
        tid = t.get("id") or str(uuid.uuid4())
        dl = None
        if t.get("deadline"):
            try:
                dl = datetime.datetime.datetime.strptime(t.get("deadline"), "%Y-%m-%d").date()
            except:
                try:
                    dl = datetime.datetime.strptime(t.get("deadline"), "%Y-%m-%d").date()
                except:
                    dl = None
        ad = None
        if t.get("assign_date"):
            try:
                ad = datetime.datetime.strptime(t.get("assign_date"), "%Y-%m-%d %H:%M:%S")
            except:
                ad = None
        cur.execute("""
            INSERT INTO tasks (id, task, assign_by, assign_to, deadline, assign_date, completed, completion_time, rejected, reject_reason, duration_days)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (
            tid,
            t.get("task"),
            t.get("assign_by"),
            t.get("assign_to"),
            dl,
            ad,
            1 if t.get("completed") else 0,
            t.get("completion_time") if t.get("completion_time") else None,
            1 if t.get("rejected") else 0,
            t.get("reject_reason"),
            int(t.get("duration_days", 0))
        ))
        for h in t.get("history", []):
            had = None
            if h.get("assign_date"):
                try:
                    had = datetime.datetime.strptime(h.get("assign_date"), "%Y-%m-%d %H:%M:%S")
                except:
                    had = None
            cur.execute("""
                INSERT INTO history (task_id, assign_by, assign_to, assign_date, completed, completion_time, rejected, reject_reason, duration_hours)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (
                tid,
                h.get("assign_by"),
                h.get("assign_to"),
                had,
                1 if h.get("completed") else 0,
                h.get("completion_time") if h.get("completion_time") else None,
                1 if h.get("rejected") else 0,
                h.get("reject_reason"),
                float(h.get("duration_hours", 0))
            ))
        for fb in t.get("feedbacks", []):
            ftime = None
            if fb.get("time"):
                try:
                    ftime = datetime.datetime.strptime(fb.get("time"), "%Y-%m-%d %H:%M:%S")
                except:
                    ftime = None
            cur.execute("""
                INSERT INTO feedbacks (task_id, by_user, message, time)
                VALUES (%s,%s,%s,%s)
            """, (
                tid,
                fb.get("by"),
                fb.get("message"),
                ftime
            ))
    conn.commit()
    cur.close()
    conn.close()

def ensure_id(t):
    if not t.get("id"):
        t["id"] = str(uuid.uuid4())
    return t

def ensure_history_for_task(t):
    ensure_id(t)
    if not isinstance(t.get("history"), list):
        assign_date = t.get("assign_date") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        entry = {
            "assign_by": t.get("assign_by",""),
            "assign_to": t.get("assign_to",""),
            "assign_date": assign_date,
            "completed": bool(t.get("completed", False)),
            "completion_time": t.get("completion_time", "") or "",
            "rejected": bool(t.get("rejected", False)),
            "reject_reason": t.get("reject_reason","") or "",
            "duration_hours": float(t.get("duration_days", 0)) * 24.0
        }
        t["history"] = [entry]
    if not isinstance(t.get("feedbacks"), list):
        f = t.get("feedback") or ""
        if f:
            t["feedbacks"] = [{"by": t.get("assign_by",""), "message": f, "time": t.get("completion_time", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))}]
        else:
            t["feedbacks"] = []
    t["work_summary"] = compute_work_summary(t)
    return t

def compute_work_summary(t):
    summary = defaultdict(float)
    for h in t.get("history", []):
        user = h.get("assign_to") or "unknown"
        try:
            dur = float(h.get("duration_hours", 0.0))
        except:
            dur = 0.0
        summary[user] += dur
    arr = [{"user": u, "hours": round(h, 2)} for u,h in summary.items()]
    arr.sort(key=lambda x: x["hours"], reverse=True)
    return arr

def find_task_index_by_id(task_id):
    tasks = read_tasks()
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            return i
    return None

def update_work_summary():
    # kept for parity — computes summaries from history stored in DB
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id FROM tasks")
    rows = cur.fetchall() or []
    for r in rows:
        tid = r.get("id")
        # compute but not stored; function preserved
        c2 = conn.cursor()
        c2.execute("SELECT assign_to, SUM(duration_hours) as total FROM history WHERE task_id=%s GROUP BY assign_to", (tid,))
        _ = c2.fetchall()
        c2.close()
    cur.close()
    conn.close()

# Ensure master user exists (bcrypt hashed password, same default as before)
def ensure_master_user():
    users = read_users()
    if not any(u.get("role")=="master" for u in users):
        conn = get_db()
        cur = conn.cursor()
        hashed_pw = bcrypt.hashpw("Aditya@m".encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        try:
            cur.execute("""
                INSERT IGNORE INTO users (username, name, password, role)
                VALUES (%s,%s,%s,%s)
            """, ("Adityamaster", "Aditya Master", hashed_pw, "master"))
            conn.commit()
        except Exception as ex:
            print("ensure_master_user error:", ex)
        cur.close()
        conn.close()

ensure_master_user()

# ---------- ROUTES (preserve all logic) ----------
@app.route("/", methods=["GET","POST"])
def login_page():
    if request.method == "POST":
        username = request.form["userid"]
        password = request.form["password"].encode("utf-8")
        users = read_users()
        for u in users:
            stored_pw = u.get("password") or ""
            try:
                # stored_pw expected to be bcrypt hash
                if u["username"] == username and bcrypt.checkpw(password, stored_pw.encode("utf-8")):
                    session["logged_in"] = True
                    session["username"] = u["username"]
                    session["role"] = u["role"]
                    if u["role"] == "master":
                        return redirect(url_for("master_page"))
                    elif u["role"] == "admin":
                        return redirect(url_for("admin_page"))
                    else:
                        return redirect(url_for("user_page"))
            except Exception:
                # in case stored password is not bcrypt, skip (fail login)
                pass
        return render_template("login.html", error="Invalid credentials")
    return render_template("login.html")

# ---------- MASTER ----------
@app.route("/master")
def master_page():
    if not session.get("logged_in") or session["role"] != "master":
        return redirect(url_for("login_page"))
    users = read_users()
    admins = [u for u in users if u.get("role") == "admin"]
    tasks = read_tasks()
    tasks = [ensure_history_for_task(t) for t in tasks]
    now_date = datetime.date.today().isoformat()
    return render_template("master.html", admins=admins, tasks=tasks, now_date=now_date)

@app.route("/master/create_admin", methods=["POST"])
def create_admin():
    conn = get_db()
    cur = conn.cursor()
    raw_pw = request.form["password"]
    hashed_pw = bcrypt.hashpw(raw_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    cur.execute("""
        INSERT INTO users (username, name, password, role)
        VALUES (%s,%s,%s,%s)
    """, (request.form["username"], request.form["name"], hashed_pw, "admin"))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("master_page"))

@app.route("/master/edit_admin", methods=["POST"])
def edit_admin():
    username = request.form["old_username"]
    new_username = request.form["username"]
    new_name = request.form["name"]
    new_pw = request.form["password"].strip()
    conn = get_db()
    cur = conn.cursor()
    if new_username != username:
        # fetch role just in case
        cur.execute("SELECT role FROM users WHERE username=%s", (username,))
        row = cur.fetchone()
        role = row[0] if row else "admin"
        cur.execute("DELETE FROM users WHERE username=%s", (username,))
        pw_to_store = bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8") if new_pw else ""
        cur.execute("INSERT INTO users (username, name, password, role) VALUES (%s,%s,%s,%s)", (new_username, new_name, pw_to_store, role))
    else:
        if new_pw:
            hashed_pw = bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            cur.execute("UPDATE users SET name=%s, password=%s WHERE username=%s", (new_name, hashed_pw, username))
        else:
            cur.execute("UPDATE users SET name=%s WHERE username=%s", (new_name, username))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("master_page"))

@app.route("/master/delete_admin/<username>")
def delete_admin(username):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE username=%s AND role='admin'", (username,))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("master_page"))

@app.route("/master/get_task/<task_id>")
def get_task_for_chart(task_id):
    tasks = read_tasks()
    for task in tasks:
        if task.get("id") == task_id:
            return jsonify(task)
    return jsonify({"error": "Task not found"}), 404

# ---------- ADMIN ----------
@app.route("/admin")
def admin_page():
    if not session.get("logged_in") or session["role"] != "admin":
        return redirect(url_for("login_page"))
    users = read_users()
    user_list = [u for u in users if u.get("role") == "user"]
    tasks = read_tasks()
    enriched = []
    for t in tasks:
        t = ensure_history_for_task(t)
        if t.get("assign_by") == session["username"]:
            enriched.append(t)
    now_date = datetime.date.today().isoformat()
    return render_template("admin.html", users=user_list, tasks=enriched, now_date=now_date)

@app.route("/admin/create_user", methods=["POST"])
def create_user():
    conn = get_db()
    cur = conn.cursor()
    raw_pw = request.form["password"]
    hashed_pw = bcrypt.hashpw(raw_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    cur.execute("""
        INSERT INTO users (username, name, password, role)
        VALUES (%s,%s,%s,%s)
    """, (request.form["username"], request.form["name"], hashed_pw, "user"))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("admin_page"))

@app.route("/admin/edit_user", methods=["POST"])
def edit_user():
    username = request.form["old_username"]
    new_username = request.form["username"]
    new_name = request.form["name"]
    new_pw = request.form["password"].strip()
    conn = get_db()
    cur = conn.cursor()
    if new_username != username:
        cur.execute("SELECT role FROM users WHERE username=%s", (username,))
        row = cur.fetchone()
        role = row[0] if row else "user"
        cur.execute("DELETE FROM users WHERE username=%s", (username,))
        pw_to_store = bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8") if new_pw else ""
        cur.execute("INSERT INTO users (username, name, password, role) VALUES (%s,%s,%s,%s)", (new_username, new_name, pw_to_store, role))
    else:
        if new_pw:
            hashed_pw = bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            cur.execute("UPDATE users SET name=%s, password=%s WHERE username=%s", (new_name, hashed_pw, username))
        else:
            cur.execute("UPDATE users SET name=%s WHERE username=%s", (new_name, username))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("admin_page"))

@app.route("/admin/delete_user/<username>")
def delete_user(username):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE username=%s AND role='user'", (username,))
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("admin_page"))

@app.route("/admin/assign_task", methods=["POST"])
def assign_task():
    try:
        deadline_str = request.form["deadline"]
        deadline_date = datetime.datetime.datetime.strptime(deadline_str, "%Y-%m-%d").date()
    except Exception:
        # fallback in case of parsing issues
        try:
            deadline_date = datetime.datetime.strptime(request.form["deadline"], "%Y-%m-%d").date()
            deadline_str = request.form["deadline"]
        except Exception:
            return "<h3 style='color:red'>Invalid deadline format</h3><a href='/admin'>Back</a>"

    today = datetime.date.today()
    if deadline_date < today:
        return "<h3 style='color:red'>Deadline must be a future date</h3><a href='/admin'>Back</a>"

    assign_date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tid = str(uuid.uuid4())
    # Insert task + initial history
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO tasks (id, task, assign_by, assign_to, deadline, assign_date, completed, completion_time, rejected, reject_reason, duration_days)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (
            tid,
            request.form["task"],
            session["username"],
            request.form["assign_to"],
            datetime.datetime.strptime(deadline_str, "%Y-%m-%d").date(),
            datetime.datetime.strptime(assign_date, "%Y-%m-%d %H:%M:%S"),
            0,
            None,
            0,
            "",
            0
        ))
        cur.execute("""
            INSERT INTO history (task_id, assign_by, assign_to, assign_date, completed, completion_time, rejected, reject_reason, duration_hours)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (tid, session["username"], request.form["assign_to"], datetime.datetime.strptime(assign_date, "%Y-%m-%d %H:%M:%S"), 0, None, 0, "", 0.0))
        conn.commit()
    except Exception as ex:
        print("assign_task db error:", ex)
        conn.rollback()
    finally:
        cur.close()
        conn.close()

    return redirect(url_for("admin_page"))

@app.route("/admin/delete_task/<task_id>")
def delete_task(task_id):
    # allow delete only for creator admin or master
    tasks = read_tasks()
    idx = None
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            idx = i
            break
    if idx is None:
        return redirect(url_for("admin_page"))
    t = tasks[idx]
    if session.get("role") == "master" or (session.get("role") == "admin" and t.get("assign_by") == session.get("username")):
        conn = get_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM tasks WHERE id=%s", (task_id,))
        conn.commit()
        cur.close()
        conn.close()
    return redirect(url_for("admin_page"))

@app.route("/admin/feedback/<task_id>", methods=["POST"])
def give_feedback(task_id):
    if not session.get("logged_in") or session.get("role") not in ("admin","master"):
        abort(403)
    # load task
    tasks = read_tasks()
    idx = None
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            idx = i
            break
    if idx is None:
        return redirect(url_for("admin_page"))
    t = tasks[idx]
    if session.get("role") == "admin" and t.get("assign_by") != session.get("username"):
        abort(403)
    if not t.get("completed"):
        abort(403)
    message = request.form.get("feedback","").strip()
    if message:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO feedbacks (task_id, by_user, message, time)
            VALUES (%s,%s,%s,%s)
        """, (task_id, session["username"], message, datetime.datetime.now()))
        conn.commit()
        cur.close()
        conn.close()
    if session.get("role") == "admin":
        return redirect(url_for("admin_page"))
    else:
        return redirect(url_for("master_page"))

@app.route("/admin/reassign_task/<task_id>", methods=["POST"])
def reassign_task(task_id):
    if not session.get("logged_in") or session.get("role") not in ("admin","master"):
        abort(403)
    tasks = read_tasks()
    idx = None
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            idx = i
            break
    if idx is None:
        return redirect(url_for("admin_page"))
    t = tasks[idx]
    if session.get("role") == "admin" and t.get("assign_by") != session.get("username"):
        abort(403)
    if not t.get("rejected"):
        abort(403)
    new_assign_to = request.form["assign_to"]
    assign_date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO history (task_id, assign_by, assign_to, assign_date, completed, completion_time, rejected, reject_reason, duration_hours)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (task_id, session["username"], new_assign_to, datetime.datetime.strptime(assign_date, "%Y-%m-%d %H:%M:%S"), 0, None, 0, "", 0.0))
        cur.execute("""
            UPDATE tasks SET assign_to=%s, assign_date=%s, rejected=0, reject_reason='', completed=0, completion_time=NULL, duration_days=0 WHERE id=%s
        """, (new_assign_to, datetime.datetime.strptime(assign_date, "%Y-%m-%d %H:%M:%S"), task_id))
        conn.commit()
    except Exception as ex:
        print("reassign_task error:", ex)
        conn.rollback()
    finally:
        cur.close()
        conn.close()
    return redirect(url_for("admin_page"))

# ---------- USER ----------
@app.route("/user")
def user_page():
    if not session.get("logged_in") or session["role"] != "user":
        return redirect(url_for("login_page"))
    tasks = read_tasks()
    enriched = []
    for t in tasks:
        t = ensure_history_for_task(t)
        if t.get("assign_to") == session["username"] or any(h.get("assign_to") == session["username"] for h in t.get("history", [])):
            enriched.append(t)
    return render_template("user.html", tasks=enriched)

@app.route("/user/complete/<task_id>")
def complete_task(task_id):
    if not session.get("logged_in") or session["role"] != "user":
        return redirect(url_for("login_page"))
    tasks = read_tasks()
    idx = None
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            idx = i
            break
    if idx is None:
        return redirect(url_for("user_page"))
    t = ensure_history_for_task(tasks[idx])
    now = datetime.datetime.datetime.now()
    latest = None
    # find the latest history entry for this user that's not completed/rejected
    for h in reversed(t["history"]):
        if h.get("assign_to") == session["username"] and not h.get("completed") and not h.get("rejected"):
            latest = h
            break
    if latest:
        latest["completed"] = True
        latest["completion_time"] = now.strftime("%Y-%m-%d %H:%M:%S")
        try:
            assign_dt = datetime.datetime.strptime(latest["assign_date"], "%Y-%m-%d %H:%M:%S")
            duration = (now - assign_dt).total_seconds() / 3600.0
            latest["duration_hours"] = round(duration, 2)
            t["duration_days"] = int((now - assign_dt).days)
        except:
            latest["duration_hours"] = 0.0

        # persist changes to DB: update latest matching history row and task fields
        conn = get_db()
        cur = conn.cursor()
        try:
            # update history row matching task_id and assign_date and assign_to (best-effort)
            cur.execute("""
                UPDATE history SET completed=1, completion_time=%s, duration_hours=%s
                WHERE task_id=%s AND assign_to=%s AND (completion_time IS NULL OR completion_time='')
                ORDER BY hid DESC LIMIT 1
            """, (now.strftime("%Y-%m-%d %H:%M:%S"), latest["duration_hours"], task_id, session["username"]))
            cur.execute("""
                UPDATE tasks SET completed=1, completion_time=%s, duration_days=%s WHERE id=%s
            """, (now.strftime("%Y-%m-%d %H:%M:%S"), t.get("duration_days", 0), task_id))
            conn.commit()
        except Exception as ex:
            print("complete_task db error:", ex)
            conn.rollback()
        finally:
            cur.close()
            conn.close()
    return redirect(url_for("user_page"))

@app.route("/user/reject_task/<task_id>", methods=["POST"])
def reject_task(task_id):
    if not session.get("logged_in") or session["role"] != "user":
        return redirect(url_for("login_page"))
    tasks = read_tasks()
    idx = None
    for i, t in enumerate(tasks):
        if t.get("id") == task_id:
            idx = i
            break
    if idx is None:
        return redirect(url_for("user_page"))
    t = ensure_history_for_task(tasks[idx])
    now = datetime.datetime.datetime.now()
    latest = None
    for h in reversed(t["history"]):
        if h.get("assign_to") == session["username"] and not h.get("completed") and not h.get("rejected"):
            latest = h
            break
    if latest:
        latest["rejected"] = True
        latest["reject_reason"] = request.form.get("reason","")
        try:
            assign_dt = datetime.datetime.strptime(latest["assign_date"], "%Y-%m-%d %H:%M:%S")
            duration = (now - assign_dt).total_seconds() / 3600.0
            latest["duration_hours"] = round(duration, 2)
            t["duration_days"] = int((now - assign_dt).days)
        except:
            latest["duration_hours"] = 0.0

        # persist to DB
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute("""
                UPDATE history SET rejected=1, reject_reason=%s, duration_hours=%s
                WHERE task_id=%s AND assign_to=%s AND (completed=0) AND (rejected=0)
                ORDER BY hid DESC LIMIT 1
            """, (latest["reject_reason"], latest["duration_hours"], task_id, session["username"]))
            cur.execute("""
                UPDATE tasks SET rejected=1, reject_reason=%s WHERE id=%s
            """, (latest["reject_reason"], task_id))
            conn.commit()
        except Exception as ex:
            print("reject_task db error:", ex)
            conn.rollback()
        finally:
            cur.close()
            conn.close()
    return redirect(url_for("user_page"))

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))

@app.route("/task_work_summary/<task_id>")
def task_work_summary(task_id):
    conn = get_db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id FROM tasks WHERE id=%s", (task_id,))
    row = cur.fetchone()
    if not row:
        cur.close()
        conn.close()
        return jsonify([])
    cur.execute("SELECT assign_to, SUM(duration_hours) as hours FROM history WHERE task_id=%s GROUP BY assign_to", (task_id,))
    sums = cur.fetchall() or []
    result = [{"user": s.get("assign_to"), "hours": round(float(s.get("hours") or 0), 2)} for s in sums]
    cur.close()
    conn.close()
    return jsonify(result)

if __name__ == "__main__":
    app.run(debug=True)
