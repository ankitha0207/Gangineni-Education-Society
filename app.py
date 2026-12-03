"""Gangineni Education Society (GES) - Education Management System.
Flask + Neon PostgreSQL, role-based access control (student / faculty / admin)."""
import os, sqlite3, secrets, time, functools, threading
import fees
from datetime import date, datetime, timedelta, timezone
from flask import (Flask, g, render_template, request, redirect, url_for,
                   session, flash, abort)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
from db import INTEGRITY_ERRORS, connect_postgres, is_unique_violation, use_sqlite
from uploads import read_documents, save_photo, send_document, send_photo, write_documents

BASE = os.path.dirname(os.path.abspath(__file__))
INST = os.environ.get("GES_INSTANCE") or os.path.join(BASE, "instance")
os.makedirs(INST, exist_ok=True)
DB = os.path.join(INST, "ges.db")
PROFILE_PHOTO_DIR = os.path.join(INST, "uploads", "profile_photos")
NOTICE_UPLOAD_DIR = os.path.join(INST, "uploads", "notices")

def _secret():
    p = os.path.join(INST, "secret.key")
    if not os.path.exists(p):
        with open(p, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    with open(p, "r", encoding="utf-8") as f:
        return f.read().strip()

_cookie_secure_env = os.environ.get("SESSION_COOKIE_SECURE")
if _cookie_secure_env is not None:
    _cookie_secure = _cookie_secure_env.strip().lower() in ("1", "true", "yes")
else:
    _cookie_secure = bool(os.environ.get("RENDER") or os.environ.get("GES_COOKIE_SECURE") == "1")

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or os.environ.get("GES_SECRET") or _secret(),
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_cookie_secure,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    MAX_CONTENT_LENGTH=42 * 1024 * 1024)

ROLES = ("student", "faculty", "admin", "employee", "receptionist", "hr", "ceo", "chairman",
         "library", "warden_girls", "warden_boys")
LOGIN_GROUPS = {"student": ("student",), "faculty": ("faculty",), "employee": ("employee",),
                "receptionist": ("receptionist",), "management": ("hr", "ceo", "chairman"), "admin": ("admin",)}
LOGIN_GROUPS.update({"library": ("library",), "warden_girls": ("warden_girls",), "warden_boys": ("warden_boys",)})
MANAGEMENT_ROLES = LOGIN_GROUPS["management"]
LOGIN_TITLES = {"student": "Student", "faculty": "Faculty", "employee": "Employee",
                "receptionist": "Receptionist (Visitors)", "management": "Management", "admin": "Admin",
                "library": "Library Staff", "warden_girls": "Warden 1 (Girls Hostel)",
                "warden_boys": "Warden 2 (Boys Hostel)"}
LEVEL_OF_ROLE = {"hr": 1, "ceo": 2, "chairman": 3}
LEVEL_NAME = {1: "HR Mam", 2: "CEO Mam", 3: "Chairman Sir"}
ROLE_LABEL = {"student": "Student", "faculty": "Faculty", "admin": "Admin", "employee": "Employee",
              "receptionist": "Receptionist", "hr": "HR Mam", "ceo": "CEO Mam", "chairman": "Chairman Sir",
              "library": "Library Staff", "warden_girls": "Warden 1 (Girls Hostel)",
              "warden_boys": "Warden 2 (Boys Hostel)"}
DASHBOARDS = {}      # filled by the new modules: role -> function
IST = timezone(timedelta(hours=5, minutes=30))   # India has no daylight saving, so a fixed offset is exact

def today_ist():
    return datetime.now(IST).date()
EXAMS = ("Mid-1", "Mid-2", "Semester")
COMPLAINT_CATEGORIES = ("Academic", "Infrastructure", "Facilities", "Examination",
                        "Staff / Administration", "Suggestion", "Other")
NOTICE_CATEGORIES = ("General", "Examination", "Holiday", "Event", "Academic", "Urgent")
STATUSES = ("Pending", "In Review", "Resolved", "Rejected")

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN('student','faculty','admin','employee','receptionist','hr','ceo','chairman','library','warden_girls','warden_boys')),
  full_name TEXT NOT NULL, email TEXT DEFAULT '', profile_photo TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS students(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  roll_no TEXT UNIQUE NOT NULL, programme TEXT NOT NULL, year INTEGER NOT NULL,
  section TEXT DEFAULT 'A', dob TEXT DEFAULT '', phone TEXT DEFAULT '',
  guardian TEXT DEFAULT '', address TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS faculty(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  department TEXT DEFAULT '', designation TEXT DEFAULT '', phone TEXT DEFAULT '',
  can_marks INTEGER NOT NULL DEFAULT 0,
  can_attendance INTEGER NOT NULL DEFAULT 0,
  can_notices INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS subjects(
  id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL, programme TEXT NOT NULL, year INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS attendance(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES students(user_id) ON DELETE CASCADE,
  subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
  day TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN('P','A')),
  marked_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  UNIQUE(student_id, subject_id, day));
CREATE TABLE IF NOT EXISTS marks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  student_id INTEGER NOT NULL REFERENCES students(user_id) ON DELETE CASCADE,
  subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
  exam TEXT NOT NULL, score REAL NOT NULL, max_score REAL NOT NULL,
  updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id, subject_id, exam));
CREATE TABLE IF NOT EXISTS notices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'General',
  posted_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  notice_date TEXT NOT NULL DEFAULT '', expires_on TEXT NOT NULL DEFAULT '',
  published INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS complaints(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  category TEXT NOT NULL, description TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Pending', response TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, responded_at TEXT,
  level INTEGER NOT NULL DEFAULT 1, resolved_at TEXT, photo TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, actor TEXT,
  action TEXT NOT NULL, detail TEXT DEFAULT '', ip TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""

# ---------------------------------------------------------------- database
def db():
    if "db" not in g:
        if use_sqlite():
            g.db = sqlite3.connect(DB, timeout=20)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys=ON")
        else:
            g.db = connect_postgres()
    return g.db

@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d:
        d.close()

def q(sql, args=()):
    return db().execute(sql, args).fetchall()

def q1(sql, args=()):
    return db().execute(sql, args).fetchone()

def current_notices(limit=4):
    day = today_ist().isoformat()
    return q("""SELECT * FROM notices
                WHERE published=1 AND archived=0 AND notice_date<>'' AND substr(notice_date,1,10)<=?
                  AND (expires_on='' OR expires_on>=?)
                ORDER BY notice_date DESC,id DESC LIMIT ?""", (day, day, limit))

def run(sql, args=()):
    c = db().execute(sql, args)
    db().commit()
    return c

def audit(action, detail="", uid=None, actor=None):
    u = getattr(g, "user", None)
    uid = uid if uid is not None else (u["id"] if u else None)
    actor = actor or (f'{u["username"]} ({u["role"]})' if u else "anonymous")
    run("INSERT INTO audit_log(user_id,actor,action,detail,ip) VALUES(?,?,?,?,?)",
        (uid, actor, action, detail[:500], request.remote_addr or ""))

SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS employees(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  department TEXT DEFAULT '', designation TEXT DEFAULT '', phone TEXT DEFAULT '',
  can_admissions INTEGER NOT NULL DEFAULT 0, can_academics INTEGER NOT NULL DEFAULT 0,
  can_contact INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS admissions(
  user_id INTEGER PRIMARY KEY REFERENCES students(user_id) ON DELETE CASCADE,
  admission_no TEXT UNIQUE NOT NULL, admission_date TEXT, admission_type TEXT DEFAULT 'Regular',
  previous_institution TEXT DEFAULT '', previous_score TEXT DEFAULT '',
  fee_status TEXT NOT NULL DEFAULT 'Pending' CHECK(fee_status IN('Paid','Partial','Pending')),
  documents_verified INTEGER NOT NULL DEFAULT 0, remarks TEXT DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS visitors(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, mobile TEXT NOT NULL, meet_person TEXT NOT NULL, purpose TEXT NOT NULL, photo TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'OTP Pending' CHECK(status IN('OTP Pending','Awaiting Approval','Approved','Rejected','Checked In','Checked Out','Cancelled')),
  otp_hash TEXT, otp_expires REAL, otp_attempts INTEGER NOT NULL DEFAULT 0, otp_sends INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, verified_at TEXT,
  decided_by INTEGER REFERENCES users(id) ON DELETE SET NULL, decided_at TEXT, decision_note TEXT DEFAULT '',
  checkin_at TEXT, checkout_at TEXT);
CREATE TABLE IF NOT EXISTS faculty_attendance(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  faculty_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  day TEXT NOT NULL, marked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL, subject_text TEXT NOT NULL,
  programme TEXT NOT NULL DEFAULT '', academic_year INTEGER,
  topic TEXT NOT NULL, class_details TEXT NOT NULL, class_key TEXT NOT NULL DEFAULT '',
  class_time TEXT DEFAULT '', photo TEXT NOT NULL,
  session_name TEXT NOT NULL DEFAULT '', session_start TEXT NOT NULL DEFAULT '', session_end TEXT NOT NULL DEFAULT '',
  verification TEXT NOT NULL DEFAULT 'Pending' CHECK(verification IN('Pending','Verified','Rejected')),
  verified_by INTEGER REFERENCES users(id) ON DELETE SET NULL, verified_at TEXT, admin_remark TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS complaint_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  complaint_id INTEGER NOT NULL REFERENCES complaints(id) ON DELETE CASCADE,
  actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL, actor_label TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL, from_level INTEGER, to_level INTEGER, note TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS admission_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_by INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  student_name TEXT NOT NULL, dob TEXT DEFAULT '', gender TEXT DEFAULT '', phone TEXT NOT NULL,
  email TEXT DEFAULT '', address TEXT DEFAULT '', guardian_name TEXT DEFAULT '', guardian_phone TEXT DEFAULT '',
  course TEXT NOT NULL, admission_date TEXT NOT NULL, previous_institution TEXT DEFAULT '',
  notes TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'Enquiry'
    CHECK(status IN('Enquiry','Application Submitted','Documents Pending','Approved','Rejected')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL, reviewed_at TEXT, review_note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS admission_documents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admission_id INTEGER NOT NULL REFERENCES admission_requests(id) ON DELETE CASCADE,
  uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL, stored_name TEXT NOT NULL,
  original_name TEXT NOT NULL, uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS admission_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admission_id INTEGER NOT NULL REFERENCES admission_requests(id) ON DELETE CASCADE,
  actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL, actor_label TEXT NOT NULL DEFAULT '',
  from_status TEXT, to_status TEXT NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_admission_requests_employee ON admission_requests(created_by, id DESC);
CREATE INDEX IF NOT EXISTS ix_admission_requests_status ON admission_requests(status, id DESC);
CREATE TABLE IF NOT EXISTS class_student_attendance(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  faculty_attendance_id INTEGER NOT NULL REFERENCES faculty_attendance(id) ON DELETE CASCADE,
  student_id INTEGER NOT NULL REFERENCES students(user_id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK(status IN('P','A')),
  marked_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  marked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  verification TEXT NOT NULL DEFAULT 'Pending' CHECK(verification IN('Pending','Verified','Rejected')),
  verified_by INTEGER REFERENCES users(id) ON DELETE SET NULL, verified_at TEXT, admin_remark TEXT DEFAULT '',
  UNIQUE(faculty_attendance_id, student_id));
CREATE INDEX IF NOT EXISTS ix_class_student_attendance ON class_student_attendance(faculty_attendance_id, status);
CREATE TABLE IF NOT EXISTS books(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
  publisher TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '', isbn TEXT UNIQUE,
  total_quantity INTEGER NOT NULL CHECK(total_quantity >= 0),
  available_quantity INTEGER NOT NULL CHECK(available_quantity >= 0),
  damaged_quantity INTEGER NOT NULL DEFAULT 0 CHECK(damaged_quantity >= 0),
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS book_loans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE RESTRICT,
  student_id TEXT NOT NULL, student_name TEXT NOT NULL, issued_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, due_at TEXT,
  returned_at TEXT, returned_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  return_condition TEXT NOT NULL DEFAULT 'Good' CHECK(return_condition IN('Good','Damaged')));
CREATE INDEX IF NOT EXISTS ix_book_loans_pending ON book_loans(returned_at, due_at);
CREATE TABLE IF NOT EXISTS hostel_students(
  id INTEGER PRIMARY KEY AUTOINCREMENT, student_code TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL,
  gender TEXT NOT NULL CHECK(gender IN('Girls','Boys')), course TEXT DEFAULT '', room TEXT DEFAULT '',
  phone TEXT DEFAULT '', guardian_name TEXT DEFAULT '', guardian_phone TEXT DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS hostel_attendance(
  id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES hostel_students(id) ON DELETE CASCADE,
  day TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN('Present','Absent')),
  marked_by INTEGER REFERENCES users(id) ON DELETE SET NULL, marked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(student_id, day));
CREATE TABLE IF NOT EXISTS hostel_outings(
  id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES hostel_students(id) ON DELETE CASCADE,
  purpose TEXT NOT NULL, expected_return TEXT NOT NULL, approval_status TEXT NOT NULL DEFAULT 'Pending'
    CHECK(approval_status IN('Pending','Approved','Rejected','Out','Returned')),
  requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL, approved_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, approved_at TEXT, outgoing_at TEXT, incoming_at TEXT,
  note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_hostel_attendance_day ON hostel_attendance(day, student_id);
CREATE INDEX IF NOT EXISTS ix_hostel_outings_status ON hostel_outings(approval_status, expected_return);
CREATE INDEX IF NOT EXISTS ix_visitors_status ON visitors(status, created_at);
CREATE INDEX IF NOT EXISTS ix_facatt_day ON faculty_attendance(day, faculty_id);
CREATE INDEX IF NOT EXISTS ix_chist ON complaint_history(complaint_id, id);
"""


SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS app_settings(
  key TEXT PRIMARY KEY, value TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS reg_counter(id INTEGER PRIMARY KEY CHECK(id=1), last_no INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO reg_counter(id,last_no) VALUES(1,0);
CREATE TABLE IF NOT EXISTS programmes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL COLLATE NOCASE,
  duration_years INTEGER NOT NULL DEFAULT 4 CHECK(duration_years BETWEEN 1 AND 6),
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  instructions TEXT NOT NULL DEFAULT '',
  priority TEXT NOT NULL DEFAULT 'Medium' CHECK(priority IN('Low','Medium','High','Urgent')),
  assigned_to INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  assigned_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  assigned_date TEXT NOT NULL, deadline TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Assigned' CHECK(status IN('Assigned','Accepted','Rejected','In Progress','Completed')),
  progress INTEGER NOT NULL DEFAULT 0 CHECK(progress BETWEEN 0 AND 100),
  rejection_reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  accepted_at TEXT, rejected_at TEXT, completed_at TEXT);
CREATE TABLE IF NOT EXISTS task_files(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  stored_name TEXT NOT NULL, original_name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'document',
  uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL, uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS task_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL, actor_label TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL, from_status TEXT, to_status TEXT, progress INTEGER, note TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_tasks_assignee ON tasks(assigned_to, status);
CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status, deadline);
CREATE INDEX IF NOT EXISTS ix_task_history ON task_history(task_id, id);
CREATE TABLE IF NOT EXISTS payment_docs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  admission_id INTEGER NOT NULL REFERENCES admission_requests(id) ON DELETE CASCADE,
  reg_code TEXT NOT NULL,
  doc_type TEXT NOT NULL CHECK(doc_type IN('Admission fee bill','Payment receipt','Supporting document')),
  amount_paise INTEGER, reference TEXT NOT NULL DEFAULT '',
  stored_name TEXT NOT NULL, original_name TEXT NOT NULL,
  uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL, uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  verification TEXT NOT NULL DEFAULT 'Pending' CHECK(verification IN('Pending','Verified','Rejected')),
  verified_by INTEGER REFERENCES users(id) ON DELETE SET NULL, verified_at TEXT, verify_note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS payment_doc_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER NOT NULL REFERENCES payment_docs(id) ON DELETE CASCADE,
  actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL, actor_label TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_payment_docs_adm ON payment_docs(admission_id, id);
CREATE INDEX IF NOT EXISTS ix_payment_docs_code ON payment_docs(reg_code);
"""

SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS academic_batches(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  start_year INTEGER NOT NULL UNIQUE CHECK(start_year BETWEEN 2000 AND 2099),
  end_year INTEGER NOT NULL CHECK(end_year=start_year+4),
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN(0,1)),
  code_suffix TEXT NOT NULL DEFAULT 'BSCAG',
  last_no INTEGER NOT NULL DEFAULT 0 CHECK(last_no>=0));
"""

NEW_USERS_DDL = """CREATE TABLE users_new(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL COLLATE NOCASE, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN('student','faculty','admin','employee','receptionist','hr','ceo','chairman','library','warden_girls','warden_boys')),
  full_name TEXT NOT NULL, email TEXT DEFAULT '', profile_photo TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);"""

SCHEMA_V5 = """
CREATE TABLE IF NOT EXISTS notice_files(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  notice_id INTEGER NOT NULL REFERENCES notices(id) ON DELETE CASCADE,
  stored_name TEXT NOT NULL, original_name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN('image','document')),
  uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_notice_files_notice ON notice_files(notice_id,id);
"""

def upgrade(con):
    """Bring a database made by an older GES version up to date WITHOUT losing any data."""
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if row and not all(role in row[0] for role in ("receptionist", "library", "warden_girls", "warden_boys")):
        user_cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
        photo_expr = "profile_photo" if "profile_photo" in user_cols else "''"
        con.execute("PRAGMA foreign_keys=OFF")
        con.executescript("BEGIN;" + NEW_USERS_DDL +
                          "INSERT INTO users_new(id,username,password_hash,role,full_name,email,profile_photo,active,created_at) "
                          f"SELECT id,username,password_hash,role,full_name,email,{photo_expr},active,created_at FROM users;"
                          "DROP TABLE users; ALTER TABLE users_new RENAME TO users; COMMIT;")
        con.execute("PRAGMA foreign_keys=ON")
    user_cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
    if "profile_photo" not in user_cols:
        con.execute("ALTER TABLE users ADD COLUMN profile_photo TEXT NOT NULL DEFAULT ''")
    cols = [r[1] for r in con.execute("PRAGMA table_info(complaints)")]
    if "level" not in cols:
        con.execute("ALTER TABLE complaints ADD COLUMN level INTEGER NOT NULL DEFAULT 1")
    if "resolved_at" not in cols:
        con.execute("ALTER TABLE complaints ADD COLUMN resolved_at TEXT")
    if "photo" not in cols:
        con.execute("ALTER TABLE complaints ADD COLUMN photo TEXT NOT NULL DEFAULT ''")
    con.executescript(SCHEMA_V2)
    facatt_cols = {r[1] for r in con.execute("PRAGMA table_info(faculty_attendance)")}
    facatt_additions = {
        "class_key": "TEXT NOT NULL DEFAULT ''",
        "session_name": "TEXT NOT NULL DEFAULT ''",
        "session_start": "TEXT NOT NULL DEFAULT ''",
        "session_end": "TEXT NOT NULL DEFAULT ''",
        "programme": "TEXT NOT NULL DEFAULT ''",
        "academic_year": "INTEGER",
    }
    for name, declaration in facatt_additions.items():
        if name not in facatt_cols:
            con.execute(f"ALTER TABLE faculty_attendance ADD COLUMN {name} {declaration}")
    con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_facatt_session_class
                   ON faculty_attendance(faculty_id,day,lower(trim(class_details)),session_name)
                   WHERE session_name<>''""")
    con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_facatt_session_class_key
                   ON faculty_attendance(faculty_id,day,lower(trim(class_key)),session_name)
                   WHERE session_name<>'' AND class_key<>''""")
    adm_cols = [r[1] for r in con.execute("PRAGMA table_info(admission_requests)")]
    if "reg_code" not in adm_cols:
        con.execute("ALTER TABLE admission_requests ADD COLUMN reg_code TEXT")
    if "admission_fee_paise" not in adm_cols:
        con.execute("ALTER TABLE admission_requests ADD COLUMN admission_fee_paise INTEGER")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_admission_reg_code ON admission_requests(reg_code) WHERE reg_code IS NOT NULL")
    con.executescript(SCHEMA_V3)
    con.executescript(SCHEMA_V4)
    notice_cols = {r[1] for r in con.execute("PRAGMA table_info(notices)")}
    notice_additions = {
        "notice_date": "TEXT NOT NULL DEFAULT ''",
        "expires_on": "TEXT NOT NULL DEFAULT ''",
        "published": "INTEGER NOT NULL DEFAULT 1",
        "archived": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, declaration in notice_additions.items():
        if name not in notice_cols:
            con.execute(f"ALTER TABLE notices ADD COLUMN {name} {declaration}")
    con.execute("UPDATE notices SET notice_date=substr(created_at,1,10) WHERE notice_date=''")
    con.executescript(SCHEMA_V5)
    for table in ("students", "admission_requests"):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if "batch_id" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN batch_id INTEGER REFERENCES academic_batches(id) ON DELETE SET NULL")
    con.execute("CREATE INDEX IF NOT EXISTS ix_students_batch ON students(batch_id, user_id)")
    con.execute("CREATE INDEX IF NOT EXISTS ix_admission_requests_batch ON admission_requests(batch_id, id DESC)")
    ensure_academic_batches(con)
    seed_programmes(con)
    con.execute("UPDATE programmes SET active=0 WHERE lower(trim(name))='b.tech cse'")
    # keep the history of complaints filed before this upgrade
    for c in con.execute("SELECT * FROM complaints WHERE id NOT IN (SELECT complaint_id FROM complaint_history)").fetchall():
        con.execute("INSERT INTO complaint_history(complaint_id,actor_id,actor_label,action,to_level,note,created_at) VALUES(?,?,?,?,?,?,?)",
                    (c[0], c[1], "Complainant", "Submitted", 1, "", c[6]))
        if c[5]:
            con.execute("INSERT INTO complaint_history(complaint_id,actor_label,action,from_level,to_level,note,created_at) VALUES(?,?,?,?,?,?,?)",
                        (c[0], "Admin (before upgrade)", "Resolved" if c[4] == "Resolved" else "Responded", 1, 1, c[5], c[7] or c[6]))
    con.commit()

def seed_programmes(con):
    """Programme list for the year-wise classification: every programme already used by a student or subject,
    plus B.Sc. Agriculture.  Admin can add more under Admin > Programmes."""
    found = {}
    for name, yr in con.execute("SELECT programme, MAX(year) FROM students GROUP BY programme UNION ALL SELECT programme, MAX(year) FROM subjects GROUP BY programme"):
        if name and name.strip().casefold() != "b.tech cse":
            found[name] = max(found.get(name, 4), yr or 4, 4)
    found.setdefault("B.Sc. Agriculture", 4)
    for name, yrs in sorted(found.items()):
        con.execute("INSERT OR IGNORE INTO programmes(name,duration_years) VALUES(?,?)", (name, min(yrs, 6)))

def ensure_academic_batches(con):
    """Create four-year cohorts and safely associate records that already have an admission year."""
    current_year = datetime.now().year
    years = set(range(2023, max(current_year + 5, 2027) + 1))

    def add_year(value):
        try:
            year = int(str(value)[:4])
        except (TypeError, ValueError):
            return
        if 2000 <= year <= 2099:
            years.add(year)

    for row in con.execute("SELECT admission_date FROM admissions WHERE admission_date IS NOT NULL"):
        add_year(row[0])
    for row in con.execute("SELECT admission_date, reg_code FROM admission_requests"):
        code = row[1] or ""
        if len(code) >= 2 and code[:2].isdigit():
            years.add(2000 + int(code[:2]))
        else:
            add_year(row[0])

    for year in sorted(years):
        con.execute("INSERT OR IGNORE INTO academic_batches(start_year,end_year) VALUES(?,?)",
                    (year, year + 4))

    con.execute("""UPDATE students SET batch_id=(
                     SELECT b.id FROM admissions a JOIN academic_batches b
                     ON b.start_year=CAST(substr(a.admission_date,1,4) AS INTEGER)
                     WHERE a.user_id=students.user_id)
                   WHERE batch_id IS NULL AND EXISTS(
                     SELECT 1 FROM admissions a WHERE a.user_id=students.user_id
                       AND a.admission_date GLOB '[0-9][0-9][0-9][0-9]*')""")
    for row in con.execute("SELECT id, admission_date, reg_code FROM admission_requests WHERE batch_id IS NULL").fetchall():
        code = row[2] or ""
        year = 2000 + int(code[:2]) if len(code) >= 2 and code[:2].isdigit() else None
        if year is None:
            try:
                year = int(str(row[1])[:4])
            except (TypeError, ValueError):
                continue
        batch = con.execute("SELECT id FROM academic_batches WHERE start_year=?", (year,)).fetchone()
        if batch:
            con.execute("UPDATE admission_requests SET batch_id=? WHERE id=?", (batch[0], row[0]))

    legacy_counter = con.execute("SELECT last_no FROM reg_counter WHERE id=1").fetchone()
    legacy_last_no = legacy_counter[0] if legacy_counter else 0
    legacy_batch = con.execute("SELECT id FROM academic_batches WHERE start_year=2027").fetchone()
    if legacy_batch:
        max_existing = 0
        for (code,) in con.execute("SELECT reg_code FROM admission_requests WHERE reg_code IS NOT NULL"):
            if code.startswith("27BSCAG") and code[7:].isdigit():
                max_existing = max(max_existing, int(code[7:]))
        con.execute("UPDATE academic_batches SET last_no=MAX(last_no,?,?) WHERE id=?",
                    (legacy_last_no, max_existing, legacy_batch[0]))

DEMO_STAFF = [("employee1", "Employee@123", "employee", "Admissions Officer", (1, 1, 1)),
              ("employee2", "Employee@123", "employee", "Office Assistant", (1, 0, 0)),
              ("reception1", "Reception@123", "receptionist", "Front Desk Receptionist", None),
              ("hr1", "Manage@123", "hr", "HR Mam", None),
              ("ceo1", "Manage@123", "ceo", "CEO Mam", None),
              ("chairman1", "Manage@123", "chairman", "Chairman Sir", None)]

def ensure_demo_staff(con):
    """Create the demo staff logins that do not exist yet (used on a fresh install, or by add_demo_staff.py)."""
    made = []
    for un, pw, role, name, perms in DEMO_STAFF:
        if con.execute("SELECT 1 FROM users WHERE username=?", (un,)).fetchone():
            continue
        uid = con.execute("INSERT INTO users(username,password_hash,role,full_name,email) VALUES(?,?,?,?,?)",
                          (un, generate_password_hash(pw), role, name, f"{un}@ges.edu.in")).lastrowid
        if role == "employee":
            con.execute("INSERT INTO employees(user_id,department,designation,can_admissions,can_academics,can_contact) VALUES(?,?,?,?,?,?)",
                        (uid, "Admissions Office", name, *perms))
        made.append((un, pw, role))
    con.commit()
    return made

def seed_admissions(con):
    for i, (uid, roll) in enumerate(con.execute("SELECT user_id, roll_no FROM students ORDER BY user_id").fetchall(), 1):
        con.execute("INSERT OR IGNORE INTO admissions(user_id,admission_no,admission_date,admission_type,previous_institution,previous_score,fee_status,documents_verified,remarks) VALUES(?,?,?,?,?,?,?,?,?)",
                    (uid, f"ADM-2024-{i:04d}", "2024-07-15", "Regular" if i % 3 else "Management Quota",
                     "Sample Junior College, Visakhapatnam", f"{82 - i}%", "Paid" if i % 2 else "Partial", 1, "Demo record"))
    con.commit()

def init_db(seed=True):
    if not use_sqlite():
        con = connect_postgres()
        try:
            con.execute("SELECT pg_advisory_xact_lock(8429103)")
            for schema in (SCHEMA, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4, SCHEMA_V5):
                con.executescript(schema)
            con.executescript("""
                ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_photo TEXT NOT NULL DEFAULT '';
                ALTER TABLE notices ADD COLUMN IF NOT EXISTS notice_date TEXT NOT NULL DEFAULT '';
                ALTER TABLE notices ADD COLUMN IF NOT EXISTS expires_on TEXT NOT NULL DEFAULT '';
                ALTER TABLE notices ADD COLUMN IF NOT EXISTS published INTEGER NOT NULL DEFAULT 1;
                ALTER TABLE notices ADD COLUMN IF NOT EXISTS archived INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE complaints ADD COLUMN IF NOT EXISTS level INTEGER NOT NULL DEFAULT 1;
                ALTER TABLE complaints ADD COLUMN IF NOT EXISTS resolved_at TEXT;
                ALTER TABLE complaints ADD COLUMN IF NOT EXISTS photo TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS class_key TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS session_name TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS session_start TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS session_end TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS programme TEXT NOT NULL DEFAULT '';
                ALTER TABLE faculty_attendance ADD COLUMN IF NOT EXISTS academic_year INTEGER;
                ALTER TABLE admission_requests ADD COLUMN IF NOT EXISTS reg_code TEXT;
                ALTER TABLE admission_requests ADD COLUMN IF NOT EXISTS admission_fee_paise INTEGER;
                ALTER TABLE admission_requests ADD COLUMN IF NOT EXISTS batch_id INTEGER REFERENCES academic_batches(id) ON DELETE SET NULL;
                ALTER TABLE students ADD COLUMN IF NOT EXISTS batch_id INTEGER REFERENCES academic_batches(id) ON DELETE SET NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS ux_facatt_session_class
                  ON faculty_attendance(faculty_id,day,lower(trim(class_details)),session_name)
                  WHERE session_name<>'';
                CREATE UNIQUE INDEX IF NOT EXISTS ux_facatt_session_class_key
                  ON faculty_attendance(faculty_id,day,lower(trim(class_key)),session_name)
                  WHERE session_name<>'' AND class_key<>'';
                CREATE UNIQUE INDEX IF NOT EXISTS ux_admission_reg_code
                  ON admission_requests(reg_code) WHERE reg_code IS NOT NULL;
                CREATE INDEX IF NOT EXISTS ix_students_batch ON students(batch_id,user_id);
                CREATE INDEX IF NOT EXISTS ix_admission_requests_batch ON admission_requests(batch_id,id DESC);
                CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username_ci ON users(lower(username));
                CREATE UNIQUE INDEX IF NOT EXISTS ux_programmes_name_ci ON programmes(lower(name));
            """)
            con.execute("UPDATE notices SET notice_date=substr(created_at,1,10) WHERE notice_date=''")
            has_users = con.execute("SELECT EXISTS(SELECT 1 FROM users LIMIT 1)").fetchone()[0]
            if seed and has_users:
                ensure_academic_batches(con)
                seed_programmes(con)
            con.execute("UPDATE programmes SET active=0 WHERE lower(trim(name))='b.tech cse'")
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
        return

    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    upgrade(con)
    if seed and con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed_demo(con)
        ensure_demo_staff(con)
        seed_admissions(con)
        ensure_academic_batches(con)
        seed_programmes(con)
    con.execute("UPDATE notices SET notice_date=substr(created_at,1,10) WHERE notice_date=''")
    con.commit(); con.close()

def cleanup_expired_uploads():
    """Remove only expired image files and their image references, retaining all business records."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    expired = (
        ("faculty_attendance", "faculty_attendance",
         "SELECT id,photo stored_name FROM faculty_attendance WHERE photo<>'' AND marked_at<=?"),
        ("complaints", "complaints",
         "SELECT id,photo stored_name FROM complaints WHERE photo<>'' AND created_at<=?"),
        ("task_files", "tasks",
         "SELECT id,stored_name FROM task_files WHERE kind='image' AND uploaded_at<=?"),
    )
    removed = 0
    for table, folder, statement in expired:
        for row in q(statement, (cutoff,)):
            name = row["stored_name"]
            if not name or os.path.basename(name) != name:
                app.logger.error("Skipping unsafe expired upload reference in %s id=%s", table, row["id"])
                continue
            path = os.path.join(INST, "uploads", folder, name)
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                app.logger.exception("Could not remove expired image in %s id=%s", table, row["id"])
                continue
            try:
                if table == "task_files":
                    cursor = db().execute(
                        "DELETE FROM task_files WHERE id=? AND stored_name=? AND kind='image' AND uploaded_at<=?",
                        (row["id"], name, cutoff))
                else:
                    cursor = db().execute(
                        f"UPDATE {table} SET photo='' WHERE id=? AND photo=? AND "
                        + ("marked_at" if table == "faculty_attendance" else "created_at") + "<=?",
                        (row["id"], name, cutoff))
                db().commit()
                removed += cursor.rowcount
            except Exception:
                db().rollback()
                app.logger.exception("Could not clear expired image reference in %s id=%s", table, row["id"])
    return removed

def _image_cleanup_scheduler():
    while True:
        threading.Event().wait(6 * 60 * 60)
        try:
            with app.app_context():
                cleanup_expired_uploads()
        except Exception:
            app.logger.exception("Scheduled image cleanup failed")

@app.cli.command("cleanup-expired-images")
def cleanup_expired_images_command():
    with app.app_context():
        removed = cleanup_expired_uploads()
    print(f"Removed {removed} expired image file(s) and reference(s).")

def seed_demo(con):
    def user(un, pw, role, name):
        return con.execute(
            "INSERT INTO users(username,password_hash,role,full_name,email) VALUES(?,?,?,?,?)",
            (un, generate_password_hash(pw), role, name, f"{un}@ges.edu.in")).lastrowid
    user("admin", "Admin@123", "admin", "GES Administrator")
    fac = [("faculty1", "Dr. K. Ramesh", "Computer Science", "Professor", 1, 1, 1),
           ("faculty2", "Smt. P. Lakshmi", "Electronics", "Asst. Professor", 1, 1, 0),
           ("faculty3", "Sri. V. Naidu", "Mathematics", "Lecturer", 0, 0, 0)]
    fids = []
    for un, name, dep, des, m, a, n in fac:
        uid = user(un, "Faculty@123", "faculty", name)
        con.execute("INSERT INTO faculty VALUES(?,?,?,?,?,?,?)", (uid, dep, des, "", m, a, n))
        fids.append(uid)
    subs = [("CS201", "Data Structures", "B.Tech CSE", 2), ("CS202", "Database Systems", "B.Tech CSE", 2),
            ("CS203", "Operating Systems", "B.Tech CSE", 2), ("MA201", "Engineering Mathematics III", "B.Tech CSE", 2),
            ("EC201", "Signals & Systems", "B.Tech ECE", 2), ("EC202", "Analog Circuits", "B.Tech ECE", 2),
            ("EC203", "Electromagnetic Theory", "B.Tech ECE", 2)]
    sid = {}
    for c, n, p, y in subs:
        sid[c] = con.execute("INSERT INTO subjects(code,name,programme,year) VALUES(?,?,?,?)", (c, n, p, y)).lastrowid
    studs = [("ges2401", "Anil Kumar", "B.Tech CSE"), ("ges2402", "Sravani Devi", "B.Tech CSE"),
             ("ges2403", "Ravi Teja", "B.Tech CSE"), ("ges2404", "Divya Sree", "B.Tech ECE"),
             ("ges2405", "Karthik Reddy", "B.Tech ECE")]
    today = date.today()
    for i, (un, name, prog) in enumerate(studs, 1):
        uid = user(un, "Student@123", "student", name)
        con.execute("INSERT INTO students(user_id,roll_no,programme,year,section,dob,phone,guardian,address) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (uid, f"24GES{i:03d}", prog, 2, "A", f"200{3 + i % 2}-0{i}-1{i}", f"98480000{i:02d}",
                     f"Parent of {name}", "Sujathanagar, Visakhapatnam"))
        for code, (c, n, p, y) in zip(sid, subs):
            if p != prog:
                continue
            for d in range(1, 11):
                day = (today - timedelta(days=d)).isoformat()
                st = "A" if (uid * 7 + d * 3 + sid[code]) % 5 == 0 else "P"
                con.execute("INSERT INTO attendance(student_id,subject_id,day,status,marked_by) VALUES(?,?,?,?,?)",
                            (uid, sid[code], day, st, fids[0]))
            con.execute("INSERT INTO marks(student_id,subject_id,exam,score,max_score,updated_by) VALUES(?,?,?,?,?,?)",
                        (uid, sid[code], "Mid-1", 14 + (uid * 3 + sid[code]) % 15, 30, fids[0]))
    con.execute("INSERT INTO notices(title,body,category,posted_by) VALUES(?,?,?,1)",
                ("Welcome to the new academic year",
                 "Classes commence as per the academic calendar. Students are requested to collect their ID cards from the office.", "General"))
    con.execute("INSERT INTO notices(title,body,category,posted_by) VALUES(?,?,?,1)",
                ("Mid-2 examination schedule", "Mid-2 examinations begin next month. The detailed timetable will be displayed on this board.", "Examination"))
    con.execute("INSERT INTO notices(title,body,category,posted_by) VALUES(?,?,?,1)",
                ("Holiday notice", "The institution will remain closed on public holidays as per the state government calendar.", "Holiday"))

# ---------------------------------------------------------------- security
FAILS = {}

@app.before_request
def load_user():
    g.user, g.perms = None, {}
    uid = session.get("uid")
    if uid:
        u = q1("SELECT * FROM users WHERE id=? AND active=1", (uid,))
        if u and u["role"] == session.get("role"):
            g.user = u
            if u["role"] == "faculty":
                f = q1("SELECT * FROM faculty WHERE user_id=?", (uid,))
                g.perms = {"marks": bool(f and f["can_marks"]),
                           "attendance": bool(f and f["can_attendance"]),
                           "notices": bool(f and f["can_notices"])}
            elif u["role"] == "admin":
                g.perms = {"marks": True, "attendance": True, "notices": True}
            elif u["role"] == "employee":
                e = q1("SELECT * FROM employees WHERE user_id=?", (uid,))
                g.perms = {"admissions": bool(e and e["can_admissions"]), "academics": bool(e and e["can_academics"]),
                           "contact": bool(e and e["can_contact"])}
        else:
            session.clear()
    if request.method == "POST":
        tok = session.get("_csrf", "")
        if not tok or not secrets.compare_digest(tok, request.form.get("_csrf", "")):
            abort(400, "Invalid or missing security token. Please go back and retry.")

@app.context_processor
def inject():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    logo = "img/logo.png" if os.path.exists(os.path.join(BASE, "static", "img", "logo.png")) else "img/logo.svg"
    return dict(csrf_token=lambda: session["_csrf"], me=g.user, perms=g.perms, logo=logo, ROLE_LABEL=ROLE_LABEL, LEVEL_NAME=LEVEL_NAME,
                today=today_ist().isoformat(), year=today_ist().year,
                programme_names=programme_names, YEAR_NAMES=YEAR_NAMES)

@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
    r.headers["Cache-Control"] = "no-store" if g.get("user") else r.headers.get("Cache-Control", "no-cache")
    r.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data: blob:; script-src 'self'; frame-ancestors 'none'")
    return r

def login_required(f):
    @functools.wraps(f)
    def w(*a, **k):
        if not g.user:
            flash("Please sign in to continue.", "warn")
            return redirect(url_for("home"))
        return f(*a, **k)
    return w

def role_required(*roles):
    def deco(f):
        @functools.wraps(f)
        def w(*a, **k):
            if not g.user:
                flash("Please sign in to continue.", "warn")
                return redirect(url_for("home"))
            if g.user["role"] not in roles:
                audit("ACCESS DENIED", f'{request.method} {request.path}')
                abort(403)
            return f(*a, **k)
        return w
    return deco

def needs_perm(flag):
    """Admin always passes; faculty need the flag granted by Admin."""
    def deco(f):
        @functools.wraps(f)
        def w(*a, **k):
            if not g.perms.get(flag):
                audit("PERMISSION DENIED", f'{flag}: {request.path}')
                return render_template("locked.html", flag=flag), 403
            return f(*a, **k)
        return w
    return deco

@app.errorhandler(400)
def e400(e): return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request")), 400
@app.errorhandler(403)
def e403(e): return render_template("error.html", code=403, msg="You do not have permission to open this page."), 403
@app.errorhandler(404)
def e404(e): return render_template("error.html", code=404, msg="That page could not be found."), 404

def clean(key, maxlen=200):
    return request.form.get(key, "").strip()[:maxlen]

def grade(pct):
    for lim, gr in ((90, "O"), (80, "A+"), (70, "A"), (60, "B+"), (50, "B"), (40, "C")):
        if pct >= lim:
            return gr
    return "F"

# ---------------------------------------------------------------- public / auth
@app.route("/healthz")
def healthz():
    try:
        q1("SELECT 1")
        return "ok", 200
    except Exception:
        return "db unavailable", 503

@app.route("/")
def home():
    notices = current_notices(3)
    return render_template("home.html", notices=notices)

@app.route("/login/<role>", methods=["GET", "POST"])
def login(role):
    if role not in LOGIN_GROUPS:
        abort(404)
    if g.user:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        un, pw = clean("username", 60), request.form.get("password", "")[:128]
        key = (un.lower(), request.remote_addr)
        n, ts = FAILS.get(key, (0, 0))
        if n >= 5 and time.time() - ts < 600:
            flash("Too many failed attempts. Please try again after 10 minutes.", "err")
        else:
            grp = LOGIN_GROUPS[role]
            u = q1("SELECT * FROM users WHERE username=? AND role IN (%s) AND active=1" % ",".join("?" * len(grp)), (un, *grp))
            if u and check_password_hash(u["password_hash"], pw):
                FAILS.pop(key, None)
                session.clear()
                session.update(uid=u["id"], role=u["role"], _csrf=secrets.token_hex(16))
                session.permanent = True
                g.user = u
                audit("LOGIN", f"{role} login", u["id"], f'{u["username"]} ({u["role"]})')
                return redirect(url_for("dashboard"))
            FAILS[key] = (n + 1, time.time())
            audit("LOGIN FAILED", f"{role} login as '{un}'", None, "anonymous")
            flash("Invalid username or password for this login type.", "err")
    return render_template("login.html", role=role, title=LOGIN_TITLES[role])

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    audit("LOGOUT")
    session.clear()
    flash("You have been signed out.", "ok")
    return redirect(url_for("home"))

@app.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        old, new, new2 = (request.form.get(k, "") for k in ("old", "new", "new2"))
        if not check_password_hash(g.user["password_hash"], old):
            flash("Current password is incorrect.", "err")
        elif len(new) < 8 or new != new2:
            flash("New password must be at least 8 characters and match the confirmation.", "err")
        else:
            run("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), g.user["id"]))
            audit("PASSWORD CHANGED")
            flash("Password updated.", "ok")
            return redirect(url_for("dashboard"))
    return render_template("password.html")


@app.route("/profile/photo", methods=["POST"])
@role_required("admin", *MANAGEMENT_ROLES)
def profile_photo_update():
    photo, err = save_photo(request.files.get("profile_photo"), PROFILE_PHOTO_DIR)
    if err:
        flash(err, "err")
        return redirect(url_for("dashboard"))
    old_photo = g.user["profile_photo"]
    try:
        db().execute("UPDATE users SET profile_photo=? WHERE id=?", (photo, g.user["id"]))
        db().commit()
    except Exception:
        db().rollback()
        try:
            os.remove(os.path.join(PROFILE_PHOTO_DIR, photo))
        except FileNotFoundError:
            pass
        except OSError:
            app.logger.exception("Could not remove unreferenced profile photo %s", photo)
        raise
    if old_photo:
        try:
            os.remove(os.path.join(PROFILE_PHOTO_DIR, os.path.basename(old_photo)))
        except FileNotFoundError:
            pass
        except OSError:
            app.logger.exception("Could not remove replaced profile photo for user %s", g.user["id"])
    audit("PROFILE PHOTO UPDATED")
    flash("Profile photo updated.", "ok")
    return redirect(url_for("dashboard"))


@app.route("/users/<int:uid>/photo")
@login_required
def user_profile_photo(uid):
    user = q1("SELECT profile_photo FROM users WHERE id=?", (uid,))
    if not user or not user["profile_photo"]:
        abort(404)
    if uid != g.user["id"] and g.user["role"] != "admin" and g.user["role"] not in MANAGEMENT_ROLES:
        audit("ACCESS DENIED", f"profile photo for user {uid}")
        abort(404)
    return send_photo(PROFILE_PHOTO_DIR, user["profile_photo"])

# ---------------------------------------------------------------- dashboards
def attendance_summary(uid):
    st = q1("SELECT * FROM students WHERE user_id=?", (uid,))
    rows = q("""WITH records AS (
                    SELECT a.subject_id,a.status FROM attendance a
                    WHERE a.student_id=? AND NOT EXISTS (
                      SELECT 1 FROM class_student_attendance c
                      JOIN faculty_attendance fa ON fa.id=c.faculty_attendance_id
                      WHERE c.student_id=a.student_id AND fa.subject_id=a.subject_id AND fa.day=a.day)
                    UNION ALL
                    SELECT fa.subject_id,c.status FROM class_student_attendance c
                    JOIN faculty_attendance fa ON fa.id=c.faculty_attendance_id
                    WHERE c.student_id=? AND fa.subject_id IS NOT NULL)
                SELECT s.id,s.code,s.name,COUNT(r.subject_id) total,
                       SUM(CASE WHEN r.status='P' THEN 1 ELSE 0 END) present
                FROM subjects s LEFT JOIN records r ON r.subject_id=s.id
                WHERE s.programme=? AND s.year=? GROUP BY s.id ORDER BY s.code""",
             (uid, uid, st["programme"], st["year"]))
    out, tot, pres = [], 0, 0
    for r in rows:
        t, p = r["total"], r["present"] or 0
        out.append(dict(code=r["code"], name=r["name"], total=t, present=p, pct=round(100 * p / t, 1) if t else None))
        tot += t; pres += p
    custom_rows = q("""SELECT fa.subject_text name,COUNT(c.id) total,
                              SUM(CASE WHEN c.status='P' THEN 1 ELSE 0 END) present
                       FROM class_student_attendance c
                       JOIN faculty_attendance fa ON fa.id=c.faculty_attendance_id
                       WHERE c.student_id=? AND fa.subject_id IS NULL
                         AND fa.programme=? AND fa.academic_year=?
                       GROUP BY fa.subject_text ORDER BY fa.subject_text""",
                    (uid, st["programme"], st["year"]))
    for r in custom_rows:
        t, p = r["total"], r["present"] or 0
        out.append(dict(code="Other", name=r["name"], total=t, present=p,
                        pct=round(100 * p / t, 1) if t else None))
        tot += t; pres += p
    return out, (round(100 * pres / tot, 1) if tot else None)

@app.route("/dashboard")
@login_required
def dashboard():
    role = g.user["role"]
    if role in DASHBOARDS:
        return DASHBOARDS[role]()
    if role == "student":
        st = q1("SELECT * FROM students WHERE user_id=?", (g.user["id"],))
        subj, overall = attendance_summary(g.user["id"])
        mk = q("""SELECT s.name, m.exam, m.score, m.max_score FROM marks m JOIN subjects s ON s.id=m.subject_id
                  WHERE m.student_id=? ORDER BY m.updated_at DESC LIMIT 5""", (g.user["id"],))
        notices = current_notices(4)
        return render_template("dash_student.html", st=st, subj=subj, overall=overall, mk=mk, notices=notices)
    if role == "faculty":
        f = q1("SELECT * FROM faculty WHERE user_id=?", (g.user["id"],))
        att = q("SELECT * FROM faculty_attendance WHERE faculty_id=? AND day=? ORDER BY id DESC", (g.user["id"], today_ist().isoformat()))
        return render_template("dash_faculty.html", f=f, att_today=att,
                               notices=current_notices(4),
                               mine=q("SELECT * FROM complaints WHERE user_id=? ORDER BY id DESC LIMIT 3", (g.user["id"],)))
    if role != "admin":
        abort(403)
    stats = dict(
        students=0, employees=0, faculty=0, librarians=0,
        notices=q1("SELECT COUNT(*) c FROM notices")["c"],
        open_c=q1("SELECT COUNT(*) c FROM complaints WHERE status IN('Pending','In Review','Escalated')")["c"],
        visitors=q1("SELECT COUNT(*) c FROM visitors WHERE status='Awaiting Approval'")["c"],
        facatt=q1("SELECT COUNT(*) c FROM faculty_attendance WHERE day=?", (today_ist().isoformat(),))["c"],
        admissions=q1("SELECT COUNT(*) c FROM admission_requests WHERE status NOT IN('Approved','Rejected')")["c"],
        library_loans=q1("SELECT COUNT(*) c FROM book_loans WHERE returned_at IS NULL")["c"],
        hostel_out=q1("SELECT COUNT(*) c FROM hostel_outings WHERE approval_status='Out'")["c"],
        registrations=q1("SELECT COUNT(*) c FROM admission_requests WHERE reg_code IS NOT NULL")["c"],
        bills_pending=q1("SELECT COUNT(*) c FROM payment_docs WHERE verification='Pending'")["c"])
    account_counts = {r["role"]: r["c"] for r in
                      q("SELECT role, COUNT(*) c FROM users WHERE active=1 GROUP BY role")}
    stats.update(students=account_counts.get("student", 0), employees=account_counts.get("employee", 0),
                 faculty=account_counts.get("faculty", 0), librarians=account_counts.get("library", 0))
    return render_template("dash_admin.html", stats=stats,
                           recent_regs=q("""SELECT a.reg_code, a.student_name, a.course, a.admission_fee_paise, a.created_at, u.full_name employee_name
                                            FROM admission_requests a JOIN users u ON u.id=a.created_by
                                            WHERE a.reg_code IS NOT NULL ORDER BY a.id DESC LIMIT 5"""),
                           log=q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 8"),
                           pending=q("""SELECT c.*, u.full_name, u.role FROM complaints c JOIN users u ON u.id=c.user_id
                                        WHERE c.status IN('Pending','In Review','Escalated') ORDER BY c.id DESC LIMIT 4"""))

# ---------------------------------------------------------------- programme / year classification
YEAR_NAMES = {1: "First Year", 2: "Second Year", 3: "Third Year", 4: "Fourth Year", 5: "Fifth Year", 6: "Sixth Year"}

def programme_names():
    """Every programme: those Admin defined plus any already used by a student or subject."""
    names = [r[0] for r in q("SELECT name FROM programmes WHERE active=1 ORDER BY name")
             if r[0].strip().casefold() != "b.tech cse"]
    archived = {r[0].strip().casefold() for r in q("SELECT name FROM programmes WHERE active=0")}
    for r in q("SELECT programme FROM students UNION SELECT programme FROM subjects ORDER BY 1"):
        if (r[0] and r[0].strip().casefold() != "b.tech cse"
                and r[0].strip().casefold() not in archived
                and r[0].lower() not in [n.lower() for n in names]):
            names.append(r[0])
    return sorted(names, key=str.lower)

def programme_years(prog):
    """Year numbers (1..n) that exist for a programme: its duration, or more if a student is already in a later year."""
    row = q1("SELECT duration_years FROM programmes WHERE name=?", (prog,))
    top = max(row[0] if row else 4, q1("SELECT COALESCE(MAX(year),0) m FROM students WHERE programme=?", (prog,))["m"])
    return list(range(1, min(top, 6) + 1))

def student_counts():
    """{programme: {year: count}} for active students."""
    out = {}
    for r in q("SELECT s.programme, s.year, COUNT(*) c FROM students s JOIN users u ON u.id=s.user_id WHERE u.active=1 GROUP BY s.programme, s.year"):
        out.setdefault(r["programme"], {})[r["year"]] = r["c"]
    return out

def class_sections(prog, year):
    return [r[0] for r in q("SELECT DISTINCT s.section FROM students s JOIN users u ON u.id=s.user_id WHERE s.programme=? AND s.year=? AND u.active=1 ORDER BY 1",
                            (prog, year))]

def class_overview():
    """For the programme -> year selection pages: [(programme, [(year, count)])] for every programme."""
    counts = student_counts()
    return [(p, [(y, counts.get(p, {}).get(y, 0)) for y in programme_years(p)]) for p in programme_names()]

@app.template_filter("yearname")
def fmt_year(v):
    try:
        return YEAR_NAMES.get(int(v), f"Year {int(v)}")
    except (TypeError, ValueError):
        return v or ""

@app.template_filter("inr")
def fmt_inr(v):
    return fees.inr(v)

# ---------------------------------------------------------------- attendance
def can_view_student(uid):
    return g.user["role"] in ("faculty", "admin") or g.user["id"] == uid

@app.route("/attendance")
@login_required
def attendance():
    if g.user["role"] == "student":
        return redirect(url_for("attendance_detail", uid=g.user["id"]))
    if g.user["role"] not in ("faculty", "admin"):
        abort(403)
    if g.user["role"] == "faculty" and not q1(
            """SELECT 1 FROM faculty_attendance a LEFT JOIN subjects s ON s.id=a.subject_id
               WHERE a.faculty_id=? AND (a.programme<>'' OR s.programme IS NOT NULL) LIMIT 1""",
            (g.user["id"],)):
        flash("Submit Mark My Attendance before opening student attendance.", "warn")
        return redirect(url_for("faculty_attendance"))
    prog = request.args.get("programme", "")
    year = request.args.get("year", type=int)
    section = request.args.get("section", "")[:5]
    # Faculty choose the programme and year first; only then is a student list shown.
    if g.user["role"] == "faculty" and not (prog and year):
        return render_template("attendance_select.html", overview=class_overview(), target="attendance",
                               title="Student Attendance", prog=prog)
    where, args = [], []
    if prog:
        where.append("s.programme=?"); args.append(prog)
    if year:
        where.append("s.year=?"); args.append(year)
    if section:
        where.append("upper(s.section)=upper(?)"); args.append(section)
    rows = q("SELECT u.id, u.full_name, s.roll_no, s.programme, s.year, s.section FROM students s JOIN users u ON u.id=s.user_id"
             + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.programme, s.year, s.section, s.roll_no", args)
    data = []
    for r in rows:
        _, overall = attendance_summary(r["id"])
        data.append(dict(r, overall=overall))
    sections = class_sections(prog, year) if prog and year else []
    return render_template("attendance_list.html", data=data, progs=programme_names(), prog=prog, year=year,
                           years=programme_years(prog) if prog else [], section=section, sections=sections,
                           counts=student_counts().get(prog, {}) if prog else {})

@app.route("/attendance/<int:uid>")
@login_required
def attendance_detail(uid):
    if not can_view_student(uid):
        audit("ACCESS DENIED", f"attendance of student {uid}")
        abort(403)
    st = q1("SELECT s.*, u.full_name FROM students s JOIN users u ON u.id=s.user_id WHERE s.user_id=?", (uid,))
    if not st:
        abort(404)
    subj, overall = attendance_summary(uid)
    recent = q("""SELECT day,status,name,session_name,class_time,session_start FROM (
                    SELECT a.day,a.status,s.name,'' session_name,'' class_time,'' session_start
                    FROM attendance a JOIN subjects s ON s.id=a.subject_id
                    WHERE a.student_id=? AND NOT EXISTS (
                      SELECT 1 FROM class_student_attendance c
                      JOIN faculty_attendance fa ON fa.id=c.faculty_attendance_id
                      WHERE c.student_id=a.student_id AND fa.subject_id=a.subject_id AND fa.day=a.day)
                    UNION ALL
                    SELECT fa.day,c.status,COALESCE(s.name,fa.subject_text) name,
                           fa.session_name,fa.class_time,fa.session_start
                    FROM class_student_attendance c
                    JOIN faculty_attendance fa ON fa.id=c.faculty_attendance_id
                    LEFT JOIN subjects s ON s.id=fa.subject_id WHERE c.student_id=?)
                  ORDER BY day DESC,name,session_start DESC LIMIT 40""",
                (uid, uid))
    return render_template("attendance_detail.html", st=st, subj=subj, overall=overall, recent=recent)

@app.route("/attendance/mark", methods=["GET", "POST"])
@role_required("faculty", "admin")
def attendance_mark():
    if g.user["role"] == "admin":
        if request.method == "POST":
            abort(403)
        return redirect(url_for("admin_student_attendance"))
    if g.user["role"] == "faculty":
        if request.method == "POST":
            flash("Use the session-linked student roster from Student Attendance; standalone marking is disabled.", "warn")
            return redirect(url_for("faculty_student_attendance"))
        return redirect(url_for("faculty_student_attendance"))
    abort(403)

# ---------------------------------------------------------------- academics
@app.route("/academics")
@login_required
def academics():
    if g.user["role"] == "student":
        return redirect(url_for("academics_detail", uid=g.user["id"]))
    if g.user["role"] not in ("faculty", "admin"):
        abort(403)
    prog = request.args.get("programme", "")
    year = request.args.get("year", type=int)
    if not prog:                                  # overview: every programme with its years and head-counts
        return render_template("academics_list.html", prog="", progs=programme_names(), overview=class_overview(), groups=[])
    years = programme_years(prog)
    shown = [year] if year in years else years
    groups = []
    for y in shown:                               # one section per academic year
        rows = q("SELECT u.id, u.full_name, s.roll_no, s.programme, s.year, s.section FROM students s JOIN users u ON u.id=s.user_id "
                 "WHERE s.programme=? AND s.year=? ORDER BY s.section, s.roll_no", (prog, y))
        groups.append(dict(year=y, rows=rows))
    return render_template("academics_list.html", prog=prog, progs=programme_names(), overview=[], groups=groups,
                           years=years, year=year if year in years else None, counts=student_counts().get(prog, {}))

@app.route("/academics/<int:uid>")
@login_required
def academics_detail(uid):
    if not can_view_student(uid):
        audit("ACCESS DENIED", f"academics of student {uid}")
        abort(403)
    st = q1("SELECT s.*, u.full_name, u.email FROM students s JOIN users u ON u.id=s.user_id WHERE s.user_id=?", (uid,))
    if not st:
        abort(404)
    rows = q("""SELECT m.exam, s.code, s.name, m.score, m.max_score FROM marks m JOIN subjects s ON s.id=m.subject_id
                WHERE m.student_id=? ORDER BY m.exam, s.code""", (uid,))
    exams = {}
    for r in rows:
        pct = 100 * r["score"] / r["max_score"] if r["max_score"] else 0
        e = exams.setdefault(r["exam"], dict(rows=[], score=0, max=0, fail=False))
        e["rows"].append(dict(r, pct=round(pct, 1), grade=grade(pct)))
        e["score"] += r["score"]; e["max"] += r["max_score"]; e["fail"] |= pct < 40
    for e in exams.values():
        e["pct"] = round(100 * e["score"] / e["max"], 1) if e["max"] else 0
        e["result"] = "FAIL" if e["fail"] else "PASS"
    return render_template("academics_detail.html", st=st, exams=exams)

@app.route("/marks/enter", methods=["GET", "POST"])
@role_required("faculty", "admin")
@needs_perm("marks")
def marks_enter():
    subjects = q("SELECT * FROM subjects ORDER BY programme, code")
    sub_id = request.values.get("subject", type=int)
    exam = request.values.get("exam", EXAMS[0])
    if exam not in EXAMS:
        exam = EXAMS[0]
    sub = q1("SELECT * FROM subjects WHERE id=?", (sub_id,)) if sub_id else None
    students, maxs = [], 100 if exam == "Semester" else 30
    if sub:
        students = q("""SELECT u.id, u.full_name, s.roll_no,
                        (SELECT score FROM marks m WHERE m.student_id=u.id AND m.subject_id=? AND m.exam=?) cur,
                        (SELECT max_score FROM marks m WHERE m.student_id=u.id AND m.subject_id=? AND m.exam=?) curmax
                        FROM students s JOIN users u ON u.id=s.user_id
                        WHERE s.programme=? AND s.year=? AND u.active=1 ORDER BY s.roll_no""",
                     (sub["id"], exam, sub["id"], exam, sub["programme"], sub["year"]))
        for s in students:
            if s["curmax"]:
                maxs = s["curmax"]; break
    if request.method == "POST" and sub:
        try:
            mx = float(request.form.get("max_score", maxs))
            assert 0 < mx <= 1000
        except (ValueError, AssertionError):
            flash("Maximum marks must be a number between 1 and 1000.", "err")
            return redirect(url_for("marks_enter", subject=sub["id"], exam=exam))
        n, bad = 0, []
        for s in students:
            v = request.form.get(f"m_{s['id']}", "").strip()
            if v == "":
                continue
            try:
                sc = float(v)
                assert 0 <= sc <= mx
            except (ValueError, AssertionError):
                bad.append(s["roll_no"]); continue
            run("""INSERT INTO marks(student_id,subject_id,exam,score,max_score,updated_by) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(student_id,subject_id,exam) DO UPDATE SET score=excluded.score,
                   max_score=excluded.max_score, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP""",
                (s["id"], sub["id"], exam, sc, mx, g.user["id"]))
            n += 1
        audit("MARKS SAVED", f'{sub["code"]} {exam}: {n} students')
        flash(f"Marks saved for {n} students." + (f" Skipped invalid entries: {', '.join(bad)}." if bad else ""),
              "warn" if bad else "ok")
        return redirect(url_for("marks_enter", subject=sub["id"], exam=exam))
    return render_template("marks_enter.html", subjects=subjects, sub=sub, exam=exam, exams=EXAMS,
                           students=students, maxs=maxs)

# ---------------------------------------------------------------- notices
@app.route("/notices")
@login_required
def notices():
    cat = request.args.get("category", "")
    day = today_ist().isoformat()
    where = ["n.published=1", "n.archived=0", "n.notice_date<>''",
             "substr(n.notice_date,1,10)<=?", "(n.expires_on='' OR n.expires_on>=?)"]
    args = [day, day]
    if cat in NOTICE_CATEGORIES:
        where.append("n.category=?")
        args.append(cat)
    rows = q("""SELECT n.*, u.full_name author FROM notices n LEFT JOIN users u ON u.id=n.posted_by
                WHERE """ + " AND ".join(where) + " ORDER BY n.notice_date DESC,n.id DESC", args)
    return render_template("notices.html", rows=_notices_with_files(rows), cats=NOTICE_CATEGORIES, cat=cat)


def _notices_with_files(rows):
    result = []
    for row in rows:
        item = dict(row)
        item["files"] = q("SELECT * FROM notice_files WHERE notice_id=? ORDER BY id", (row["id"],))
        result.append(item)
    return result


def _valid_iso_date(value):
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


@app.route("/management/notices")
@role_required(*MANAGEMENT_ROLES)
def management_notices():
    status = request.args.get("status", "active")
    if status not in ("active", "draft", "archived", "all"):
        status = "active"
    where = []
    if status == "active":
        where.extend(("n.archived=0", "n.published=1"))
    elif status == "draft":
        where.extend(("n.archived=0", "n.published=0"))
    elif status == "archived":
        where.append("n.archived=1")
    rows = q("""SELECT n.*, u.full_name author FROM notices n LEFT JOIN users u ON u.id=n.posted_by"""
             + (" WHERE " + " AND ".join(where) if where else "")
             + " ORDER BY n.notice_date DESC,n.id DESC LIMIT 300")
    return render_template("management_notices.html", rows=_notices_with_files(rows), selected=status)


@app.route("/management/notices/new", methods=["GET", "POST"], endpoint="management_notice_new")
@app.route("/notices/new", methods=["GET", "POST"], endpoint="notice_form")
@app.route("/management/notices/<int:nid>/edit", methods=["GET", "POST"], endpoint="management_notice_edit")
@app.route("/notices/<int:nid>/edit", methods=["GET", "POST"], endpoint="notice_edit")
@role_required(*MANAGEMENT_ROLES)
def management_notice_form(nid=None):
    n = q1("SELECT * FROM notices WHERE id=?", (nid,)) if nid else None
    if nid and not n:
        abort(404)
    if request.method == "POST":
        title, body, cat = clean("title", 150), clean("body", 4000), clean("category", 30)
        notice_date = request.form.get("notice_date", "").strip()
        expires_on = request.form.get("expires_on", "").strip()
        published = 1 if request.form.get("published") == "1" else 0
        prepared, upload_error = read_documents(request.files.getlist("files"), 10, "notice attachment")
        err = upload_error
        if not title or not body or cat not in NOTICE_CATEGORIES:
            err = "Title, category and message are required."
        elif not _valid_iso_date(notice_date) or (expires_on and not _valid_iso_date(expires_on)):
            err = "Enter a valid notice date and optional expiry date."
        elif expires_on and expires_on < notice_date:
            err = "The expiry date cannot be earlier than the notice date."
        if err:
            flash(err, "err")
        else:
            written = []
            try:
                if prepared:
                    write_documents(prepared, NOTICE_UPLOAD_DIR)
                    written = [item[0] for item in prepared]
                if n:
                    db().execute("""UPDATE notices SET title=?,body=?,category=?,notice_date=?,expires_on=?,published=?,archived=0
                                    WHERE id=?""",
                                 (title, body, cat, notice_date, expires_on, published, nid))
                    notice_id = nid
                else:
                    cur = db().execute("""INSERT INTO notices(title,body,category,posted_by,notice_date,expires_on,published)
                                          VALUES(?,?,?,?,?,?,?)""",
                                       (title, body, cat, g.user["id"], notice_date, expires_on, published))
                    notice_id = cur.lastrowid
                for stored, original, _, kind in prepared:
                    db().execute("""INSERT INTO notice_files(notice_id,stored_name,original_name,kind,uploaded_by)
                                    VALUES(?,?,?,?,?)""",
                                 (notice_id, stored, original, kind, g.user["id"]))
                db().commit()
            except Exception:
                db().rollback()
                for stored in written:
                    try:
                        os.remove(os.path.join(NOTICE_UPLOAD_DIR, stored))
                    except FileNotFoundError:
                        pass
                    except OSError:
                        app.logger.exception("Could not remove unreferenced notice upload %s", stored)
                raise
            audit("NOTICE UPDATED" if n else "NOTICE CREATED", f"#{notice_id} {title}")
            flash("Notice saved." if n else "Notice created.", "ok")
            return redirect(url_for("management_notices"))
    return render_template("notice_form.html", n=n, cats=NOTICE_CATEGORIES, today=today_ist().isoformat(), files=q(
        "SELECT * FROM notice_files WHERE notice_id=? ORDER BY id", (nid,)) if nid else [])


@app.route("/management/notices/<int:nid>/publish", methods=["POST"])
@role_required(*MANAGEMENT_ROLES)
def management_notice_publish(nid):
    notice = q1("SELECT title FROM notices WHERE id=?", (nid,))
    if not notice:
        abort(404)
    run("UPDATE notices SET published=1,archived=0 WHERE id=?", (nid,))
    audit("NOTICE PUBLISHED", f"#{nid} {notice['title']}")
    flash("Notice published.", "ok")
    return redirect(url_for("management_notices"))


@app.route("/management/notices/<int:nid>/archive", methods=["POST"])
@role_required(*MANAGEMENT_ROLES)
def notice_archive(nid):
    n = q1("SELECT title,archived FROM notices WHERE id=?", (nid,))
    if not n:
        abort(404)
    restore = request.form.get("action") == "restore"
    run("UPDATE notices SET archived=? WHERE id=?", (0 if restore else 1, nid))
    audit("NOTICE RESTORED" if restore else "NOTICE ARCHIVED", f"#{nid} {n['title']}")
    flash("Notice restored." if restore else "Notice archived.", "ok")
    return redirect(url_for("management_notices", status="archived" if restore else "active"))


@app.route("/notices/<int:nid>/files/<int:fid>")
@login_required
def notice_file(nid, fid):
    notice = q1("SELECT * FROM notices WHERE id=?", (nid,))
    stored = q1("SELECT * FROM notice_files WHERE id=? AND notice_id=?", (fid, nid))
    if not notice or not stored:
        abort(404)
    day = today_ist().isoformat()
    visible = (notice["published"] and not notice["archived"] and notice["notice_date"]
               and notice["notice_date"][:10] <= day
               and (not notice["expires_on"] or notice["expires_on"] >= day))
    if not visible and g.user["role"] not in MANAGEMENT_ROLES:
        abort(404)
    return send_document(NOTICE_UPLOAD_DIR, stored["stored_name"], stored["original_name"])

# ---------------------------------------------------------------- complaints
# ---------------------------------------------------------------- admin
@app.route("/admin/users")
@role_required("admin")
def admin_users():
    role = request.args.get("role", "")
    status = request.args.get("status", "active")
    if status not in ("active", "inactive", "all"):
        status = "active"
    where, args = [], []
    if role in ROLES:
        where.append("u.role=?")
        args.append(role)
    if status != "all":
        where.append("u.active=?")
        args.append(1 if status == "active" else 0)
    rows = q("""SELECT u.*, s.roll_no, s.programme,
                       COALESCE(s.phone, f.phone, e.phone, '') AS phone,
                       COALESCE(f.department, e.department, '') AS department,
                       COALESCE(f.designation, e.designation, '') AS designation
                FROM users u
                LEFT JOIN students s ON s.user_id=u.id
                LEFT JOIN faculty f ON f.user_id=u.id
                LEFT JOIN employees e ON e.user_id=u.id
                """ + ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY u.role, u.full_name", args)
    return render_template("admin_users.html", rows=rows, role=role, status=status)

@app.route("/admin/search")
@role_required("admin")
def admin_search():
    term = request.args.get("q", "").strip()[:100]
    accounts, programmes, complaints_found = [], [], []
    tasks_found, admissions_found, attendance_found = [], [], []
    if term:
        like = f"%{term}%"
        for r in q("""SELECT u.id,u.full_name,u.username,u.role,u.active,
                             COALESCE(s.roll_no,'') roll_no,
                             COALESCE(s.programme,f.department,e.department,'') detail
                      FROM users u LEFT JOIN students s ON s.user_id=u.id
                      LEFT JOIN faculty f ON f.user_id=u.id LEFT JOIN employees e ON e.user_id=u.id
                      WHERE u.full_name LIKE ? OR u.username LIKE ? OR u.email LIKE ?
                         OR COALESCE(s.roll_no,'') LIKE ? OR COALESCE(s.programme,'') LIKE ?
                         OR COALESCE(f.department,'') LIKE ? OR COALESCE(e.department,'') LIKE ?
                         OR COALESCE(s.phone,'') LIKE ? OR COALESCE(f.phone,'') LIKE ?
                         OR COALESCE(e.phone,'') LIKE ?
                      ORDER BY u.full_name LIMIT 15""",
                     (like,) * 10):
            accounts.append(dict(type="Account", title=r["full_name"],
                                 detail=f'{ROLE_LABEL[r["role"]]} · {r["username"]}'
                                        + (f' · {r["roll_no"]}' if r["roll_no"] else "")
                                        + (f' · {r["detail"]}' if r["detail"] else "")
                                        + (" · Inactive" if not r["active"] else ""),
                                 url=url_for("admin_user_edit", uid=r["id"])))
        for r in q("SELECT id,name,active FROM programmes WHERE name LIKE ? ORDER BY name LIMIT 15", (like,)):
            programmes.append(dict(type="Programme", title=r["name"],
                                   detail="Active" if r["active"] else "Inactive / archived",
                                   url=url_for("admin_programmes") + f'#programme-{r["id"]}'))
        for r in q("""SELECT c.id,c.category,c.description,c.status,u.full_name
                      FROM complaints c JOIN users u ON u.id=c.user_id
                      WHERE c.category LIKE ? OR c.description LIKE ? OR u.full_name LIKE ?
                         OR CAST(c.id AS TEXT) LIKE ?
                      ORDER BY c.id DESC LIMIT 15""", (like,) * 4):
            complaints_found.append(dict(type="Complaint", title=f'#{r["id"]} · {r["category"]}',
                                         detail=f'{r["full_name"]} · {r["status"]} · {r["description"][:120]}',
                                         url=url_for("complaints") + f'#complaint-{r["id"]}'))
        for r in q("""SELECT t.id,t.title,t.status,u.full_name
                      FROM tasks t JOIN users u ON u.id=t.assigned_to
                      WHERE t.title LIKE ? OR t.description LIKE ? OR u.full_name LIKE ?
                         OR CAST(t.id AS TEXT) LIKE ?
                      ORDER BY t.id DESC LIMIT 15""", (like,) * 4):
            tasks_found.append(dict(type="Work assignment", title=f'#{r["id"]} · {r["title"]}',
                                    detail=f'{r["full_name"]} · {r["status"]}',
                                    url=url_for("admin_task_detail", tid=r["id"])))
        for r in q("""SELECT a.id,a.student_name,a.course,a.reg_code,a.status,a.phone
                      FROM admission_requests a
                      WHERE a.student_name LIKE ? OR a.course LIKE ? OR a.reg_code LIKE ?
                         OR a.phone LIKE ? OR CAST(a.id AS TEXT) LIKE ?
                      ORDER BY a.id DESC LIMIT 15""", (like,) * 5):
            admissions_found.append(dict(type="Admission", title=f'#{r["id"]} · {r["student_name"]}',
                                         detail=f'{r["course"]} · {r["status"]}'
                                                + (f' · {r["reg_code"]}' if r["reg_code"] else ""),
                                         url=url_for("admin_admission_requests") + f'#admission-{r["id"]}'))
        for r in q("""SELECT a.id,a.subject_text,a.topic,a.class_details,a.day,u.full_name
                      FROM faculty_attendance a JOIN users u ON u.id=a.faculty_id
                      WHERE a.subject_text LIKE ? OR a.topic LIKE ? OR a.class_details LIKE ?
                         OR a.programme LIKE ? OR u.full_name LIKE ? OR CAST(a.id AS TEXT) LIKE ?
                      ORDER BY a.id DESC LIMIT 15""", (like,) * 6):
            attendance_found.append(dict(type="Faculty attendance", title=f'#{r["id"]} · {r["subject_text"]}',
                                         detail=f'{r["full_name"]} · {r["day"]} · {r["topic"]} · {r["class_details"]}',
                                         url=url_for("admin_faculty_attendance_detail", aid=r["id"])))
    return render_template("admin_search.html", term=term, groups=(
        ("Accounts", accounts), ("Programmes", programmes), ("Complaints", complaints_found),
        ("Work assignments", tasks_found), ("Admissions", admissions_found),
        ("Faculty attendance", attendance_found)))

def admin_batch_options(include_inactive=False):
    where = "" if include_inactive else "WHERE active=1"
    return q(f"SELECT * FROM academic_batches {where} ORDER BY start_year DESC")

def current_batch_id():
    batch = q1("SELECT id FROM academic_batches WHERE start_year=? AND active=1", (today_ist().year,))
    return batch["id"] if batch else None

@app.route("/admin/users/new", methods=["GET", "POST"])
@role_required("admin")
def admin_user_new():
    if request.method == "POST":
        role, un, pw = clean("role", 20), clean("username", 40), request.form.get("password", "")
        name = clean("full_name", 100)
        if role not in ROLES or not un or not name or len(pw) < 8:
            flash("Role, username, full name and a password of at least 8 characters are required.", "err")
        elif q1("SELECT 1 FROM users WHERE username=?", (un,)):
            flash("That username is already taken.", "err")
        else:
            roll = clean("roll_no", 30)
            if role == "student" and (not roll or q1("SELECT 1 FROM students WHERE roll_no=?", (roll,))):
                flash("A unique roll number is required for students.", "err")
                return render_template("admin_user_form.html", u=None, d=request.form, batches=admin_batch_options(),
                                       default_batch_id=current_batch_id())
            student_programme = clean("programme", 60)
            if role == "student" and (
                    not student_programme
                    or student_programme.strip().casefold() == "b.tech cse"
                    or student_programme.casefold() not in {p.casefold() for p in programme_names()}):
                flash("Choose an available programme for the student.", "err")
                return render_template("admin_user_form.html", u=None, d=request.form, batches=admin_batch_options(),
                                       default_batch_id=current_batch_id())
            batch_id = request.form.get("batch_id", type=int)
            if role == "student":
                if batch_id and not q1("SELECT 1 FROM academic_batches WHERE id=? AND active=1", (batch_id,)):
                    flash("Select an active academic batch for the student.", "err")
                    return render_template("admin_user_form.html", u=None, d=request.form, batches=admin_batch_options(),
                                           default_batch_id=current_batch_id())
                if not batch_id:
                    batch = q1("SELECT id FROM academic_batches WHERE start_year=? AND active=1", (today_ist().year,))
                    batch_id = batch["id"] if batch else None
            profile_photo, photo_error = save_photo(
                request.files.get("profile_photo"), PROFILE_PHOTO_DIR, required=False)
            if photo_error:
                flash(photo_error, "err")
                return render_template("admin_user_form.html", u=None, d=request.form, batches=admin_batch_options(),
                                       default_batch_id=current_batch_id())
            try:
                cursor = db().execute(
                    "INSERT INTO users(username,password_hash,role,full_name,email,profile_photo) VALUES(?,?,?,?,?,?)",
                    (un, generate_password_hash(pw), role, name, clean("email", 100), profile_photo or ""))
                uid = cursor.lastrowid
                if role == "student":
                    db().execute("INSERT INTO students(user_id,roll_no,programme,year,section,dob,phone,guardian,address,batch_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (uid, roll, student_programme, request.form.get("year", 1, type=int),
                                  clean("section", 5) or "A", clean("dob", 10), clean("phone", 15),
                                  clean("guardian", 100), clean("address", 200), batch_id))
                elif role == "faculty":
                    db().execute("INSERT INTO faculty(user_id,department,designation,phone) VALUES(?,?,?,?)",
                                 (uid, clean("department", 60), clean("designation", 60), clean("phone", 15)))
                elif role == "employee":
                    db().execute("INSERT INTO employees(user_id,department,designation,phone) VALUES(?,?,?,?)",
                                 (uid, clean("department", 60), clean("designation", 60), clean("phone", 15)))
                db().commit()
            except Exception:
                db().rollback()
                if profile_photo:
                    try:
                        os.remove(os.path.join(PROFILE_PHOTO_DIR, profile_photo))
                    except FileNotFoundError:
                        pass
                    except OSError:
                        app.logger.exception("Could not remove unreferenced profile photo %s", profile_photo)
                raise
            audit("USER CREATED", f"{role} {un}")
            flash(f"{role.title()} account '{un}' created.", "ok")
            return redirect(url_for("admin_users"))
        return render_template("admin_user_form.html", u=None, d=request.form, batches=admin_batch_options(),
                               default_batch_id=current_batch_id())
    return render_template("admin_user_form.html", u=None, d={}, batches=admin_batch_options(),
                           default_batch_id=current_batch_id())

@app.route("/admin/users/<int:uid>/edit", methods=["GET", "POST"])
@role_required("admin")
def admin_user_edit(uid):
    u = q1("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        abort(404)
    d = (q1("SELECT * FROM students WHERE user_id=?", (uid,)) or q1("SELECT * FROM faculty WHERE user_id=?", (uid,))
         or q1("SELECT * FROM employees WHERE user_id=?", (uid,)) or {})
    batches = admin_batch_options(include_inactive=True)
    if request.method == "POST":
        name = clean("full_name", 100)
        if not name:
            flash("Full name is required.", "err")
            return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        active = 1 if request.form.get("active") else 0
        if uid == g.user["id"]:
            active = 1
        new_un = clean("username", 40)
        if not new_un or " " in new_un:
            flash("Username is required and cannot contain spaces.", "err")
            return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        if q1("SELECT 1 FROM users WHERE username=? AND id<>?", (new_un, uid)):
            flash("That username is already taken.", "err")
            return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        pw = request.form.get("password", "")
        if pw and len(pw) < 8:
            flash("The new password must be at least 8 characters. No account changes were saved.", "err")
            return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        student_batch_id = None
        if u["role"] == "student":
            roll = clean("roll_no", 30)
            student_programme = clean("programme", 60)
            dup = q1("SELECT 1 FROM students WHERE roll_no=? AND user_id<>?", (roll, uid))
            batch_value = request.form.get("batch_id", "")
            student_batch_id = request.form.get("batch_id", type=int)
            invalid_batch = batch_value and (
                not student_batch_id or not q1("SELECT 1 FROM academic_batches WHERE id=?", (student_batch_id,)))
            current_student = q1("SELECT programme FROM students WHERE user_id=?", (uid,))
            allowed_programmes = {p.casefold() for p in programme_names()}
            current_programme = current_student["programme"].strip().casefold() if current_student else ""
            normalized_programme = student_programme.strip().casefold()
            if (not roll or dup or invalid_batch or not student_programme
                    or (normalized_programme not in allowed_programmes
                        and normalized_programme != current_programme)):
                flash("A unique roll number, valid programme and valid academic batch are required for students.", "err")
                return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        uploaded_photo, photo_error = save_photo(
            request.files.get("profile_photo"), PROFILE_PHOTO_DIR, required=False)
        if photo_error:
            flash(photo_error, "err")
            return render_template("admin_user_form.html", u=u, d=d, batches=batches)
        new_profile_photo = uploaded_photo or u["profile_photo"]
        try:
            if new_un != u["username"]:
                db().execute("UPDATE users SET username=? WHERE id=?", (new_un, uid))
            db().execute("UPDATE users SET full_name=?, email=?, active=?, profile_photo=? WHERE id=?",
                         (name, clean("email", 100), active, new_profile_photo, uid))
            if u["role"] == "student":
                roll = clean("roll_no", 30)
                db().execute("""UPDATE students SET roll_no=?, programme=?, year=?, section=?, dob=?, phone=?, guardian=?, address=?, batch_id=? WHERE user_id=?""",
                             (roll, clean("programme", 60), request.form.get("year", 1, type=int), clean("section", 5),
                              clean("dob", 10), clean("phone", 15), clean("guardian", 100), clean("address", 200),
                              student_batch_id, uid))
            elif u["role"] == "faculty":
                db().execute("UPDATE faculty SET department=?, designation=?, phone=? WHERE user_id=?",
                             (clean("department", 60), clean("designation", 60), clean("phone", 15), uid))
            elif u["role"] == "employee":
                db().execute("UPDATE employees SET department=?, designation=?, phone=? WHERE user_id=?",
                             (clean("department", 60), clean("designation", 60), clean("phone", 15), uid))
            if pw:
                db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), uid))
            db().commit()
        except Exception:
            db().rollback()
            if uploaded_photo:
                try:
                    os.remove(os.path.join(PROFILE_PHOTO_DIR, uploaded_photo))
                except FileNotFoundError:
                    pass
                except OSError:
                    app.logger.exception("Could not remove unreferenced profile photo %s", uploaded_photo)
            raise
        if new_un != u["username"]:
            audit("USERNAME CHANGED", f"{u['username']} -> {new_un}")
        if pw:
            audit("PASSWORD RESET", f"{u['username']}")
        if uploaded_photo and u["profile_photo"]:
            try:
                os.remove(os.path.join(PROFILE_PHOTO_DIR, os.path.basename(u["profile_photo"])))
            except FileNotFoundError:
                pass
            except OSError:
                app.logger.exception("Could not remove replaced profile photo for user %s", uid)
        audit("USER UPDATED", f"{u['role']} {u['username']}" + ("" if active else " (deactivated)"))
        flash("Account updated.", "ok")
        return redirect(url_for("admin_users"))
    return render_template("admin_user_form.html", u=u, d=d, batches=batches)

@app.route("/admin/users/<int:uid>/delete", methods=["POST"])
@role_required("admin")
def admin_user_delete(uid):
    u = q1("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        abort(404)
    if uid == g.user["id"] or u["role"] == "admin":
        flash("Administrator accounts cannot be deleted here.", "err")
    else:
        run("DELETE FROM users WHERE id=?", (uid,))
        audit("USER DELETED", f"{u['role']} {u['username']}")
        if u["profile_photo"]:
            try:
                os.remove(os.path.join(PROFILE_PHOTO_DIR, os.path.basename(u["profile_photo"])))
            except FileNotFoundError:
                pass
            except OSError:
                app.logger.exception("Could not remove profile photo for deleted user %s", uid)
        flash("Account and its records deleted.", "ok")
    return redirect(url_for("admin_users"))

@app.route("/admin/permissions", methods=["GET", "POST"])
@role_required("admin")
def admin_permissions():
    if request.method == "POST":
        fid = request.form.get("faculty_id", type=int)
        f = q1("SELECT u.username FROM faculty f JOIN users u ON u.id=f.user_id WHERE f.user_id=?", (fid,))
        if not f:
            abort(400)
        m, a = (1 if request.form.get(k) else 0 for k in ("can_marks", "can_attendance"))
        run("UPDATE faculty SET can_marks=?, can_attendance=? WHERE user_id=?", (m, a, fid))
        audit("PERMISSIONS CHANGED", f"{f['username']}: marks={m} attendance={a}")
        flash(f"Permissions updated for {f['username']}.", "ok")
        return redirect(url_for("admin_permissions"))
    rows = q("SELECT u.id, u.full_name, u.username, u.active, f.* FROM faculty f JOIN users u ON u.id=f.user_id ORDER BY u.full_name")
    emps = q("SELECT u.id, u.full_name, u.username, u.active, e.* FROM employees e JOIN users u ON u.id=e.user_id ORDER BY u.full_name")
    return render_template("admin_permissions.html", rows=rows, emps=emps)

@app.route("/admin/subjects", methods=["GET", "POST"])
@role_required("admin")
def admin_subjects():
    if request.method == "POST":
        code, name, prog = clean("code", 20), clean("name", 100), clean("programme", 60)
        yr = request.form.get("year", type=int)
        if not (code and name and prog and yr and 1 <= yr <= 6):
            flash("All subject fields are required.", "err")
        elif prog.casefold() not in {p.casefold() for p in programme_names()}:
            flash("Choose an available programme.", "err")
        elif q1("SELECT 1 FROM subjects WHERE code=?", (code,)):
            flash("Subject code already exists.", "err")
        else:
            run("INSERT INTO subjects(code,name,programme,year) VALUES(?,?,?,?)", (code, name, prog, yr))
            audit("SUBJECT ADDED", f"{code} {name}")
            flash("Subject added.", "ok")
        return redirect(url_for("admin_subjects"))
    return render_template("admin_subjects.html", rows=q("SELECT * FROM subjects ORDER BY programme, year, code"))

@app.route("/admin/subjects/<int:sid>/delete", methods=["POST"])
@role_required("admin")
def admin_subject_delete(sid):
    s = q1("SELECT * FROM subjects WHERE id=?", (sid,))
    if s:
        run("DELETE FROM subjects WHERE id=?", (sid,))
        audit("SUBJECT DELETED", f"{s['code']} (its attendance and marks removed)")
        flash("Subject deleted.", "ok")
    return redirect(url_for("admin_subjects"))

@app.route("/admin/programmes", methods=["GET", "POST"])
@role_required("admin")
def admin_programmes():
    status = request.args.get("status", "active")
    if status not in ("active", "inactive", "all"):
        status = "active"
    if request.method == "POST":
        name, yrs = clean("name", 60), request.form.get("duration_years", type=int)
        if not name or not yrs or not 1 <= yrs <= 6:
            flash("Programme name and a duration of 1 to 6 years are required.", "err")
        elif name.strip().casefold() == "b.tech cse":
            flash("B.Tech CSE is no longer an available programme.", "err")
        else:
            row = q1("SELECT id FROM programmes WHERE name=?", (name,))
            if row:
                run("UPDATE programmes SET duration_years=?, active=1 WHERE id=?", (yrs, row["id"]))
                audit("PROGRAMME UPDATED", f"{name}: {yrs} years")
                flash("Programme updated.", "ok")
            else:
                run("INSERT INTO programmes(name,duration_years) VALUES(?,?)", (name, yrs))
                audit("PROGRAMME ADDED", f"{name}: {yrs} years")
                flash("Programme added. Its year-wise sections now appear under Academic Details and Student Attendance.", "ok")
        return redirect(url_for("admin_programmes"))
    counts = student_counts()
    active_count = q1("SELECT COUNT(*) AS c FROM programmes WHERE active=1")["c"]
    programme_filter = {"active": "WHERE p.active=1", "inactive": "WHERE p.active=0", "all": ""}[status]
    programmes = []
    for row in q(f"""SELECT p.*,
                           (SELECT COUNT(*) FROM students s WHERE lower(trim(s.programme))=lower(trim(p.name))) student_records,
                           (SELECT COUNT(*) FROM subjects s WHERE lower(trim(s.programme))=lower(trim(p.name))) subject_records,
                           (SELECT COUNT(*) FROM faculty_attendance f WHERE lower(trim(f.programme))=lower(trim(p.name))) attendance_records,
                           (SELECT COUNT(*) FROM admission_requests a WHERE lower(trim(a.course))=lower(trim(p.name))) admission_records
                    FROM programmes p {programme_filter} ORDER BY p.name"""):
        programme = dict(row)
        programme["year_counts"] = [(year, counts.get(row["name"], {}).get(year, 0))
                                    for year in programme_years(row["name"])]
        programmes.append(programme)
    return render_template("admin_programmes.html", programmes=programmes, status=status,
                           active_count=active_count)

@app.route("/admin/programmes/<int:pid>/edit", methods=["POST"])
@role_required("admin")
def admin_programme_edit(pid):
    programme = q1("SELECT * FROM programmes WHERE id=?", (pid,))
    if not programme:
        abort(404)
    name, yrs = clean("name", 60), request.form.get("duration_years", type=int)
    if not name or not yrs or not 1 <= yrs <= 6:
        flash("Programme name and a duration of 1 to 6 years are required.", "err")
        return redirect(url_for("admin_programmes"))
    if name.strip().casefold() == "b.tech cse":
        flash("B.Tech CSE is no longer an available programme.", "err")
        return redirect(url_for("admin_programmes"))
    con = db()
    con.execute("BEGIN IMMEDIATE")
    try:
        duplicate = con.execute("SELECT 1 FROM programmes WHERE name=? AND id<>?", (name, pid)).fetchone()
        if duplicate:
            con.rollback()
            flash("A programme with that name already exists.", "err")
            return redirect(url_for("admin_programmes"))
        old_name = programme["name"]
        for table, column in (("students", "programme"), ("subjects", "programme"),
                              ("faculty_attendance", "programme"), ("admission_requests", "course")):
            con.execute(f"UPDATE {table} SET {column}=? WHERE lower(trim({column}))=lower(trim(?))",
                        (name, old_name))
        con.execute("UPDATE programmes SET name=?,duration_years=? WHERE id=?", (name, yrs, pid))
        con.commit()
    except Exception:
        con.rollback()
        raise
    audit("PROGRAMME UPDATED", f"{old_name} -> {name}; duration {yrs} years")
    flash("Programme updated; associated student and academic records were preserved.", "ok")
    return redirect(url_for("admin_programmes"))

@app.route("/admin/programmes/<int:pid>/status", methods=["POST"])
@role_required("admin")
def admin_programme_status(pid):
    programme = q1("SELECT * FROM programmes WHERE id=?", (pid,))
    if not programme:
        abort(404)
    active = request.form.get("active")
    if active not in ("0", "1"):
        abort(400)
    active = int(active)
    if active and programme["name"].strip().casefold() == "b.tech cse":
        flash("B.Tech CSE is no longer an available programme.", "err")
        return redirect(url_for("admin_programmes"))
    run("UPDATE programmes SET active=? WHERE id=?", (active, pid))
    audit("PROGRAMME STATUS CHANGED", f"{programme['name']}: {'active' if active else 'inactive'}")
    flash(f"Programme {'activated' if active else 'deactivated'}.", "ok")
    return redirect(url_for("admin_programmes"))

@app.route("/admin/programmes/<int:pid>/delete", methods=["POST"])
@role_required("admin")
def admin_programme_delete(pid):
    con = db()
    con.execute("BEGIN IMMEDIATE")
    programme = con.execute("SELECT * FROM programmes WHERE id=?", (pid,)).fetchone()
    if not programme:
        con.rollback()
        abort(404)
    references = {}
    for key, table, column in (("students", "students", "programme"),
                               ("subjects", "subjects", "programme"),
                               ("attendance", "faculty_attendance", "programme"),
                               ("admissions", "admission_requests", "course")):
        references[key] = con.execute(
            f"SELECT COUNT(*) FROM {table} WHERE lower(trim({column}))=lower(trim(?))",
            (programme["name"],)).fetchone()[0]
    has_records = any(references.values())
    con.execute("UPDATE programmes SET active=0 WHERE id=?", (pid,))
    con.commit()
    if has_records or programme["name"].casefold() == "b.sc. agriculture".casefold():
        audit("PROGRAMME ARCHIVED", f"{programme['name']}; linked records retained")
        flash("Programme archived because it is a built-in or has linked records. Student, registration, attendance and academic history were retained.", "warn")
    else:
        audit("PROGRAMME DELETED (ARCHIVED)", programme["name"])
        flash("Programme removed from active lists and archived to prevent new selections.", "ok")
    return redirect(url_for("admin_programmes"))

@app.route("/admin/audit")
@role_required("admin")
def admin_audit():
    page = max(request.args.get("page", 1, type=int), 1)
    rows = q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 50 OFFSET ?", ((page - 1) * 50,))
    return render_template("admin_audit.html", rows=rows, page=page)

def _to_ist(v):
    d = datetime.fromisoformat(str(v)[:19].replace("T", " "))      # stored as UTC by the database
    return d.replace(tzinfo=timezone.utc).astimezone(IST)

@app.template_filter("dt")
def fmt_dt(v):
    try:
        return _to_ist(v).strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return v or ""

@app.template_filter("tm")
def fmt_tm(v):
    try:
        return _to_ist(v).strftime("%I:%M %p")
    except Exception:
        return v or ""

@app.template_filter("dmy")
def fmt_dmy(v):
    try:
        return datetime.fromisoformat(str(v)[:10]).strftime("%d %b %Y")
    except Exception:
        return v or ""

# ---------------------------------------------------------------- new modules (plug into the same login system)
import types
import complaints_mod, employee_mod, visitors_mod, facatt_mod, library_mod, hostel_mod, tasks_mod, billing_mod, academic_mod
H = types.SimpleNamespace(
    q=q, q1=q1, run=run, audit=audit, clean=clean, db=db, INST=INST, login_required=login_required,
    role_required=role_required, needs_perm=needs_perm, DASHBOARDS=DASHBOARDS, LEVEL_NAME=LEVEL_NAME,
    LEVEL_OF_ROLE=LEVEL_OF_ROLE, ROLE_LABEL=ROLE_LABEL, COMPLAINT_CATEGORIES=COMPLAINT_CATEGORIES,
    today_ist=today_ist, IST=IST, attendance_summary=attendance_summary, grade=grade, SECRET=app.config["SECRET_KEY"],
    programme_names=programme_names, programme_years=programme_years, class_overview=class_overview,
    class_sections=class_sections, YEAR_NAMES=YEAR_NAMES,
    current_notices=current_notices,
    INTEGRITY_ERRORS=INTEGRITY_ERRORS, is_unique_violation=is_unique_violation)
for _m in (complaints_mod, employee_mod, visitors_mod, facatt_mod, library_mod, hostel_mod, tasks_mod, billing_mod, academic_mod):
    _m.register(app, H)

init_db()
with app.app_context():
    cleanup_expired_uploads()
if not any(thread.name == "ges-image-cleanup" and thread.is_alive() for thread in threading.enumerate()):
    threading.Thread(target=_image_cleanup_scheduler, name="ges-image-cleanup", daemon=True).start()

if __name__ == "__main__":
    app.run(
        debug=os.environ.get("GES_DEBUG") == "1",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", 5000)),
    )
