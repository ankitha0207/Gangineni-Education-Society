"""Employee login (admission details by permission) + admin hub, admission editing and employee permissions."""
import os
import secrets
from datetime import datetime
from flask import render_template, request, redirect, url_for, flash, g, abort, send_from_directory
from werkzeug.utils import secure_filename
import fees

FEE_STATUS = ("Paid", "Partial", "Pending")
ADMISSION_TYPES = ("Regular", "Lateral Entry", "Management Quota", "Transfer", "Other")
REQUEST_STATUSES = ("Enquiry", "Application Submitted", "Documents Pending", "Approved", "Rejected")
EMPLOYEE_STATUSES = REQUEST_STATUSES[:3]
MAX_DOCUMENT = 8 * 1024 * 1024


def _read_documents(files):
    prepared = []
    for file in files:
        if not file or not file.filename:
            continue
        data = file.read(MAX_DOCUMENT + 1)
        name = secure_filename(file.filename)[:120]
        if not name or len(data) > MAX_DOCUMENT:
            return None, "Each admission document must have a valid filename and be smaller than 8 MB."
        if data.startswith(b"%PDF-"):
            ext = ".pdf"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif data.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        else:
            return None, "Admission documents must be PDF, JPG or PNG files."
        prepared.append((secrets.token_hex(16) + ext, name, data))
    if len(prepared) > 5:
        return None, "You can upload at most five admission documents at once."
    return prepared, None


def _valid_date(value):
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def register(app, h):
    # ------------------------------------------------------------ employee dashboard
    def employee_dashboard():
        e = h.q1("SELECT * FROM employees WHERE user_id=?", (g.user["id"],))
        stats = {}
        recent = []
        my_regs = []
        if g.perms.get("admissions"):
            stats = dict(students=h.q1("SELECT COUNT(*) c FROM students")["c"],
                         admitted=h.q1("SELECT COUNT(*) c FROM admissions")["c"],
                         pending_fee=h.q1("SELECT COUNT(*) c FROM admissions WHERE fee_status!='Paid'")["c"],
                         admission_requests=h.q1("SELECT COUNT(*) c FROM admission_requests WHERE created_by=?",
                                                 (g.user["id"],))["c"])
            my_regs = h.q("""SELECT id, reg_code, student_name, course, admission_fee_paise, created_at FROM admission_requests
                             WHERE created_by=? AND reg_code IS NOT NULL ORDER BY id DESC LIMIT 6""", (g.user["id"],))
            recent = h.q("""SELECT u.id, u.full_name, s.roll_no, s.programme, a.admission_no, a.admission_date
                            FROM admissions a JOIN students s ON s.user_id=a.user_id JOIN users u ON u.id=a.user_id
                            ORDER BY a.admission_date DESC, a.user_id DESC LIMIT 6""")
        return render_template("dash_employee.html", e=e, stats=stats, recent=recent, my_regs=my_regs,
                               tasks=h.task_stats(g.user["id"]),
                               notices=h.q("SELECT * FROM notices ORDER BY id DESC LIMIT 4"))
    h.DASHBOARDS["employee"] = employee_dashboard

    @app.route("/employee/admissions", methods=["GET", "POST"])
    @h.role_required("employee")
    @h.needs_perm("admissions")
    def employee_admissions():
        if request.method == "POST":
            name, phone = h.clean("student_name", 100), "".join(c for c in h.clean("phone", 20) if c.isdigit())
            course, day = h.clean("course", 100), h.clean("admission_date", 10)
            batch_id = request.form.get("batch_id", type=int)
            if not name or len(phone) < 10 or len(phone) > 15 or not course or not _valid_date(day):
                flash("Student name, a valid 10–15 digit phone, course and valid admission date are required.", "err")
            elif h.q1("SELECT 1 FROM programmes WHERE lower(trim(name))=lower(trim(?)) AND active=0",
                      (course,)):
                flash("This programme is inactive and cannot be selected for a new admission.", "err")
            else:
                if not batch_id:
                    batch = h.q1("SELECT id FROM academic_batches WHERE start_year=? AND active=1",
                                 (int(day[:4]),))
                    batch_id = batch["id"] if batch else None
                batch = h.q1("SELECT id FROM academic_batches WHERE id=? AND active=1", (batch_id,)) if batch_id else None
                docs, error = _read_documents(request.files.getlist("documents"))
                fee, fee_err = fees.parse_amount(request.form.get("admission_fee", ""))
                if not batch:
                    flash("Select an active academic batch for this admission.", "err")
                elif error:
                    flash(error, "err")
                elif fee_err:
                    flash("Admission fee: " + fee_err + " No registration code was generated.", "err")
                else:
                    con = h.db()
                    # One locked transaction: check the Admin's fee limits, take the next number from the database
                    # counter and save the registration together.  If anything fails nothing is saved and no number is used,
                    # and two employees registering at the same moment are forced to queue, so a code is never repeated.
                    con.execute("BEGIN IMMEDIATE")
                    try:
                        lim = fees.get_limits(con)
                        if lim is None:
                            con.rollback()
                            flash("Admission fee limits have not been set by the Admin yet, so students cannot be registered. "
                                  "No registration code was generated.", "err")
                            return redirect(url_for("employee_admissions"))
                        if not lim[0] <= fee <= lim[1]:
                            con.rollback()
                            h.audit("REGISTRATION BLOCKED (FEE)", f"{name}: fee outside permitted range")
                            flash(f"The admission fee {fees.inr(fee)} is not allowed. The permitted fee range is "
                                  f"{fees.inr(lim[0])} to {fees.inr(lim[1])}. Registration was blocked and no registration code was generated.", "err")
                            return redirect(url_for("employee_admissions"))
                        code = fees.next_registration_code(con, batch_id)
                        c = con.execute(
                            """INSERT INTO admission_requests(created_by,student_name,dob,gender,phone,email,address,
                               guardian_name,guardian_phone,course,admission_date,previous_institution,notes,reg_code,admission_fee_paise,batch_id)
                               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (g.user["id"], name, h.clean("dob", 10), h.clean("gender", 20), phone,
                             h.clean("email", 120), h.clean("address", 300), h.clean("guardian_name", 100),
                             "".join(ch for ch in h.clean("guardian_phone", 20) if ch.isdigit()), course, day,
                             h.clean("previous_institution", 150), h.clean("notes", 1000), code, fee, batch_id))
                        aid = c.lastrowid
                        con.execute(
                            "INSERT INTO admission_history(admission_id,actor_id,actor_label,to_status,note) VALUES(?,?,?,?,?)",
                            (aid, g.user["id"], g.user["full_name"], "Enquiry",
                             f"Admission registered. Registration code {code}. Fee {fees.inr(fee)}."))
                        folder = os.path.join(h.INST, "uploads", "admissions")
                        os.makedirs(folder, exist_ok=True)
                        for stored, original, data in docs:
                            with open(os.path.join(folder, stored), "wb") as target:
                                target.write(data)
                            con.execute(
                                "INSERT INTO admission_documents(admission_id,uploaded_by,stored_name,original_name) VALUES(?,?,?,?)",
                                (aid, g.user["id"], stored, original))
                        con.commit()
                    except ValueError as exc:
                        con.rollback()
                        flash(str(exc), "err")
                        return redirect(url_for("employee_admissions"))
                    except Exception:
                        con.rollback()
                        raise
                    h.audit("ADMISSION REGISTERED", f"#{aid} {name} ({course}) code {code}")
                    flash(f"Registration successful. Registration code: {code}", "ok")
                    return redirect(url_for("employee_admissions"))
        rows = [dict(row,
                     documents=h.q("SELECT * FROM admission_documents WHERE admission_id=? ORDER BY id", (row["id"],)),
                     payments=h.q("SELECT * FROM payment_docs WHERE admission_id=? ORDER BY id DESC", (row["id"],)),
                     history=h.q("SELECT * FROM admission_history WHERE admission_id=? ORDER BY id DESC", (row["id"],)))
                for row in h.q("""SELECT a.*, u.full_name employee_name,
                                         b.start_year batch_start_year, b.end_year batch_end_year
                                  FROM admission_requests a JOIN users u ON u.id=a.created_by
                                  LEFT JOIN academic_batches b ON b.id=a.batch_id
                                  WHERE a.created_by=? ORDER BY a.id DESC""",
                               (g.user["id"],))]
        today = h.today_ist().isoformat()
        batch = h.q1("SELECT id FROM academic_batches WHERE start_year=? AND active=1",
                     (h.today_ist().year,))
        return render_template("employee_admissions.html", rows=rows, statuses=EMPLOYEE_STATUSES,
                               doc_types=("Admission fee bill", "Payment receipt", "Supporting document"),
                               batches=h.q("SELECT * FROM academic_batches WHERE active=1 ORDER BY start_year"),
                               selected_batch_id=batch["id"] if batch else None, today=today)

    @app.route("/employee/admissions/<int:aid>/status", methods=["POST"])
    @h.role_required("employee")
    @h.needs_perm("admissions")
    def employee_admission_status(aid):
        admission = h.q1("SELECT * FROM admission_requests WHERE id=? AND created_by=?", (aid, g.user["id"]))
        if not admission:
            abort(404)
        status, note = h.clean("status", 40), h.clean("note", 500)
        if status not in EMPLOYEE_STATUSES or admission["status"] in ("Approved", "Rejected"):
            flash("This admission status cannot be set by an employee.", "err")
        else:
            cur = h.db().execute(
                """UPDATE admission_requests SET status=?,updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND status=? AND status IN('Enquiry','Application Submitted','Documents Pending')""",
                (status, aid, admission["status"]))
            if cur.rowcount != 1:
                h.db().rollback()
                flash("Admission status changed while you were editing. Reload and try again.", "warn")
            else:
                h.db().execute(
                    """INSERT INTO admission_history(admission_id,actor_id,actor_label,from_status,to_status,note)
                       VALUES(?,?,?,?,?,?)""",
                    (aid, g.user["id"], g.user["full_name"], admission["status"], status, note))
                h.db().commit()
                h.audit("ADMISSION STATUS UPDATED", f"#{aid}: {admission['status']} -> {status}")
                flash("Admission progress updated.", "ok")
        return redirect(url_for("employee_admissions"))

    @app.route("/admissions/<int:aid>/documents/<int:did>")
    @h.role_required("employee", "admin")
    def admission_document(aid, did):
        doc = h.q1("""SELECT d.* FROM admission_documents d JOIN admission_requests a ON a.id=d.admission_id
                      WHERE d.id=? AND a.id=?""", (did, aid))
        if not doc:
            abort(404)
        if g.user["role"] == "employee" and doc["uploaded_by"] != g.user["id"]:
            h.audit("ACCESS DENIED", f"admission document {did}")
            abort(403)
        folder = os.path.join(h.INST, "uploads", "admissions")
        return send_from_directory(folder, doc["stored_name"], as_attachment=True,
                                  download_name=doc["original_name"], max_age=0)

    # ------------------------------------------------------------ student admission views (read-only)
    @app.route("/employee/students")
    @h.role_required("employee")
    @h.needs_perm("admissions")
    def employee_students():
        search = request.args.get("q", "").strip()[:60]
        prog = request.args.get("programme", "")
        where, args = [], []
        if search:
            like = "%" + search.replace("%", "").replace("_", "") + "%"
            where.append("(u.full_name LIKE ? OR s.roll_no LIKE ? OR a.admission_no LIKE ?)")
            args += [like] * 3
        if prog:
            where.append("s.programme=?"); args.append(prog)
        rows = h.q("""SELECT u.id, u.full_name, s.roll_no, s.programme, s.year, s.section, a.admission_no, a.admission_date,
                      a.admission_type, a.fee_status FROM students s JOIN users u ON u.id=s.user_id
                      LEFT JOIN admissions a ON a.user_id=s.user_id""" + (" WHERE " + " AND ".join(where) if where else "")
                   + " ORDER BY s.roll_no", args)
        progs = [r[0] for r in h.q("SELECT DISTINCT programme FROM students ORDER BY 1")]
        return render_template("employee_students.html", rows=rows, progs=progs, prog=prog, search=search)

    @app.route("/employee/students/<int:uid>")
    @h.role_required("employee")
    @h.needs_perm("admissions")
    def employee_student(uid):
        st = h.q1("SELECT s.*, u.full_name, u.email FROM students s JOIN users u ON u.id=s.user_id WHERE s.user_id=?", (uid,))
        if not st:
            abort(404)
        adm = h.q1("SELECT * FROM admissions WHERE user_id=?", (uid,))
        subj = overall = None
        exams = {}
        if g.perms.get("academics"):
            subj, overall = h.attendance_summary(uid)
            for r in h.q("""SELECT m.exam, s.code, s.name, m.score, m.max_score FROM marks m JOIN subjects s ON s.id=m.subject_id
                            WHERE m.student_id=? ORDER BY m.exam, s.code""", (uid,)):
                pct = 100 * r["score"] / r["max_score"] if r["max_score"] else 0
                exams.setdefault(r["exam"], []).append(dict(r, pct=round(pct, 1), grade=h.grade(pct)))
        h.audit("EMPLOYEE VIEWED STUDENT", f'{st["roll_no"]} {st["full_name"]}')
        return render_template("employee_student.html", st=st, adm=adm, subj=subj, overall=overall, exams=exams)

    # ------------------------------------------------------------ admin hub + admission editing + employee permissions
    @app.route("/admin")
    @h.role_required("admin")
    def admin_home():
        c = dict(visitors=h.q1("SELECT COUNT(*) c FROM visitors WHERE status='Awaiting Approval'")["c"],
                 facatt=h.q1("SELECT COUNT(*) c FROM faculty_attendance WHERE verification='Pending'")["c"],
                 complaints=h.q1("SELECT COUNT(*) c FROM complaints WHERE status IN ('Pending','In Review','Escalated')")["c"],
                 admissions=h.q1("SELECT COUNT(*) c FROM admission_requests WHERE status NOT IN('Approved','Rejected')")["c"],
                 bills=h.q1("SELECT COUNT(*) c FROM payment_docs WHERE verification='Pending'")["c"],
                 tasks=h.q1("SELECT COUNT(*) c FROM tasks WHERE status='Rejected'")["c"])
        return render_template("admin_home.html", c=c)

    @app.route("/admin/admissions")
    @h.role_required("admin")
    def admin_admission_requests():
        status = request.args.get("status", "")
        where, args = [], []
        if status in REQUEST_STATUSES:
            where.append("a.status=?")
            args.append(status)
        rows = [dict(row,
                     documents=h.q("SELECT * FROM admission_documents WHERE admission_id=? ORDER BY id", (row["id"],)),
                     bills=h.q1("SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN verification='Pending' THEN 1 ELSE 0 END), 0) pend FROM payment_docs WHERE admission_id=?", (row["id"],)),
                     history=h.q("SELECT * FROM admission_history WHERE admission_id=? ORDER BY id DESC", (row["id"],)))
                for row in h.q("""SELECT a.*, u.full_name employee_name, u.username employee_username,
                                         b.start_year batch_start_year, b.end_year batch_end_year
                                  FROM admission_requests a JOIN users u ON u.id=a.created_by
                                  LEFT JOIN academic_batches b ON b.id=a.batch_id"""
                               + (" WHERE " + " AND ".join(where) if where else "")
                               + " ORDER BY a.created_at DESC", args)]
        return render_template("admin_admissions.html", rows=rows, statuses=REQUEST_STATUSES, selected=status)

    @app.route("/admin/admissions/<int:aid>/review", methods=["POST"])
    @h.role_required("admin")
    def admin_admission_review(aid):
        admission = h.q1("SELECT * FROM admission_requests WHERE id=?", (aid,))
        if not admission:
            abort(404)
        status, note = h.clean("status", 40), h.clean("note", 500)
        if status not in REQUEST_STATUSES:
            abort(400)
        cur = h.db().execute(
            """UPDATE admission_requests SET status=?,reviewed_by=?,reviewed_at=CURRENT_TIMESTAMP,
               review_note=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status=?""",
            (status, g.user["id"], note, aid, admission["status"]))
        if cur.rowcount != 1:
            h.db().rollback()
            flash("Admission status changed while you were reviewing. Reload and try again.", "warn")
        else:
            h.db().execute(
                """INSERT INTO admission_history(admission_id,actor_id,actor_label,from_status,to_status,note)
                   VALUES(?,?,?,?,?,?)""",
                (aid, g.user["id"], g.user["full_name"], admission["status"], status, note))
            h.db().commit()
            h.audit("ADMISSION REVIEWED", f"#{aid}: {admission['status']} -> {status}")
            flash("Admission review saved.", "ok")
        return redirect(url_for("admin_admission_requests"))

    @app.route("/admin/students/<int:uid>/admission", methods=["GET", "POST"])
    @h.role_required("admin")
    def admin_admission(uid):
        st = h.q1("SELECT s.*, u.full_name FROM students s JOIN users u ON u.id=s.user_id WHERE s.user_id=?", (uid,))
        if not st:
            abort(404)
        adm = h.q1("SELECT * FROM admissions WHERE user_id=?", (uid,))
        if request.method == "POST":
            no, dt = h.clean("admission_no", 40), h.clean("admission_date", 10)
            typ, fee = h.clean("admission_type", 40), h.clean("fee_status", 10)
            if not no or fee not in FEE_STATUS or typ not in ADMISSION_TYPES:
                flash("Admission number, admission type and fee status are required.", "err")
            elif h.q1("SELECT 1 FROM admissions WHERE admission_no=? AND user_id<>?", (no, uid)):
                flash("That admission number is already used by another student.", "err")
            else:
                vals = (no, dt or None, typ, h.clean("previous_institution", 150), h.clean("previous_score", 30), fee,
                        1 if request.form.get("documents_verified") else 0, h.clean("remarks", 500))
                if adm:
                    h.run("""UPDATE admissions SET admission_no=?, admission_date=?, admission_type=?, previous_institution=?,
                             previous_score=?, fee_status=?, documents_verified=?, remarks=?, updated_at=CURRENT_TIMESTAMP WHERE user_id=?""", vals + (uid,))
                else:
                    h.run("""INSERT INTO admissions(admission_no,admission_date,admission_type,previous_institution,previous_score,
                             fee_status,documents_verified,remarks,user_id) VALUES(?,?,?,?,?,?,?,?,?)""", vals + (uid,))
                h.audit("ADMISSION SAVED", f'{st["roll_no"]} {st["full_name"]} ({no})')
                flash("Admission details saved.", "ok")
                return redirect(url_for("admin_users", role="student"))
        return render_template("admin_admission.html", st=st, adm=adm, types=ADMISSION_TYPES, fees=FEE_STATUS,
                               d=request.form if request.method == "POST" else (adm or {}))

    @app.route("/admin/employee-permissions", methods=["POST"])
    @h.role_required("admin")
    def admin_employee_permissions():
        eid = request.form.get("employee_id", type=int)
        e = h.q1("SELECT u.username FROM employees e JOIN users u ON u.id=e.user_id WHERE e.user_id=?", (eid,))
        if not e:
            abort(400)
        a, ac, c = (1 if request.form.get(k) else 0 for k in ("can_admissions", "can_academics", "can_contact"))
        h.run("UPDATE employees SET can_admissions=?, can_academics=?, can_contact=? WHERE user_id=?", (a, ac, c, eid))
        h.audit("PERMISSIONS CHANGED", f"employee {e['username']}: admissions={a} academics={ac} contact={c}")
        flash(f"Permissions updated for {e['username']}.", "ok")
        return redirect(url_for("admin_permissions"))
