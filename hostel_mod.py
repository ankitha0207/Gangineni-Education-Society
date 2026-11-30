"""Gender-isolated hostel attendance, student records, and outing registers."""
from datetime import datetime, timezone
from flask import abort, flash, g, redirect, render_template, request, url_for


def register(app, h):
    def assigned_gender():
        return "Girls" if g.user["role"] == "warden_girls" else "Boys"

    def dashboard(gender):
        students = h.q("""SELECT * FROM hostel_students WHERE gender=? AND active=1
                          ORDER BY room,full_name""", (gender,))
        all_students = h.q("SELECT * FROM hostel_students WHERE gender=? ORDER BY active DESC,room,full_name",
                           (gender,))
        day = h.today_ist().isoformat()
        attendance = h.q("""SELECT a.*,s.student_code,s.full_name,s.room FROM hostel_attendance a
                             JOIN hostel_students s ON s.id=a.student_id
                             WHERE s.gender=? ORDER BY a.day DESC,s.full_name""", (gender,))
        outings = h.q("""SELECT o.*,s.student_code,s.full_name,s.room FROM hostel_outings o
                         JOIN hostel_students s ON s.id=o.student_id
                         WHERE s.gender=? ORDER BY o.id DESC""", (gender,))
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        stats = dict(students=len(students),
                     present=h.q1("""SELECT COUNT(*) c FROM hostel_attendance a JOIN hostel_students s ON s.id=a.student_id
                                     WHERE s.gender=? AND a.day=? AND a.status='Present'""", (gender, day))["c"],
                     outside=h.q1("""SELECT COUNT(*) c FROM hostel_outings o JOIN hostel_students s ON s.id=o.student_id
                                     WHERE s.gender=? AND o.approval_status='Out'""", (gender,))["c"],
                     overdue=h.q1("""SELECT COUNT(*) c FROM hostel_outings o JOIN hostel_students s ON s.id=o.student_id
                                     WHERE s.gender=? AND o.approval_status='Out' AND o.expected_return<?""",
                                  (gender, now_utc))["c"])
        return render_template("hostel_dashboard.html", gender=gender, students=students,
                               all_students=all_students, day=day,
                               attendance=attendance, outings=outings, stats=stats,
                               now_utc=now_utc)

    def warden_dashboard():
        return dashboard(assigned_gender())
    h.DASHBOARDS["warden_girls"] = warden_dashboard
    h.DASHBOARDS["warden_boys"] = warden_dashboard

    @app.route("/hostel")
    @h.role_required("warden_girls", "warden_boys")
    def hostel_dashboard():
        return warden_dashboard()

    @app.route("/hostel/students", methods=["POST"])
    @h.role_required("warden_girls", "warden_boys")
    def hostel_student_new():
        gender = assigned_gender()
        code, name = h.clean("student_code", 40), h.clean("full_name", 100)
        if not code or not name:
            flash("Student ID and full name are required.", "err")
        else:
            try:
                h.db().execute(
                    """INSERT INTO hostel_students(student_code,full_name,gender,course,room,phone,guardian_name,guardian_phone)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (code, name, gender, h.clean("course", 100), h.clean("room", 20),
                     "".join(c for c in h.clean("phone", 20) if c.isdigit()),
                     h.clean("guardian_name", 100),
                     "".join(c for c in h.clean("guardian_phone", 20) if c.isdigit())))
                h.db().commit()
            except h.INTEGRITY_ERRORS as exc:
                h.db().rollback()
                if not h.is_unique_violation(exc):
                    raise
                flash("That hostel student ID is already registered.", "err")
            else:
                h.audit("HOSTEL STUDENT ADDED", f"{gender}: {code} {name}")
                flash("Hostel student registered.", "ok")
        return redirect(url_for("hostel_dashboard"))

    @app.route("/hostel/students/<int:student_id>/edit", methods=["POST"])
    @h.role_required("warden_girls", "warden_boys")
    def hostel_student_edit(student_id):
        gender = assigned_gender()
        student = h.q1("SELECT * FROM hostel_students WHERE id=? AND gender=?", (student_id, gender))
        if not student:
            abort(404)
        code, name = h.clean("student_code", 40), h.clean("full_name", 100)
        if not code or not name:
            flash("Student ID and full name are required.", "err")
        else:
            try:
                h.db().execute(
                    """UPDATE hostel_students SET student_code=?,full_name=?,course=?,room=?,phone=?,
                       guardian_name=?,guardian_phone=?,active=? WHERE id=? AND gender=?""",
                    (code, name, h.clean("course", 100), h.clean("room", 20),
                     "".join(c for c in h.clean("phone", 20) if c.isdigit()),
                     h.clean("guardian_name", 100),
                     "".join(c for c in h.clean("guardian_phone", 20) if c.isdigit()),
                     1 if request.form.get("active") else 0, student_id, gender))
                h.db().commit()
            except h.INTEGRITY_ERRORS as exc:
                h.db().rollback()
                if not h.is_unique_violation(exc):
                    raise
                flash("That hostel student ID is already in use.", "err")
            else:
                h.audit("HOSTEL STUDENT UPDATED", f"{gender}: {code} {name}")
                flash("Hostel student record updated.", "ok")
        return redirect(url_for("hostel_dashboard"))

    @app.route("/hostel/attendance", methods=["POST"])
    @h.role_required("warden_girls", "warden_boys")
    def hostel_attendance_mark():
        gender, day = assigned_gender(), h.clean("day", 10)
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            abort(400)
        students = h.q("SELECT id,student_code FROM hostel_students WHERE gender=? AND active=1", (gender,))
        count = 0
        for student in students:
            status = request.form.get(f"attendance_{student['id']}")
            if status not in ("Present", "Absent"):
                continue
            h.db().execute(
                """INSERT INTO hostel_attendance(student_id,day,status,marked_by) VALUES(?,?,?,?)
                   ON CONFLICT(student_id,day) DO UPDATE SET status=excluded.status,marked_by=excluded.marked_by,
                   marked_at=CURRENT_TIMESTAMP""",
                (student["id"], day, status, g.user["id"]))
            count += 1
        h.db().commit()
        h.audit("HOSTEL ATTENDANCE SAVED", f"{gender} {day}: {count} students")
        flash(f"Attendance saved for {count} hostel students.", "ok")
        return redirect(url_for("hostel_dashboard"))

    @app.route("/hostel/outings", methods=["POST"])
    @h.role_required("warden_girls", "warden_boys")
    def hostel_outing_new():
        gender = assigned_gender()
        student_id = request.form.get("student_id", type=int)
        student = h.q1("SELECT * FROM hostel_students WHERE id=? AND gender=? AND active=1",
                       (student_id, gender)) if student_id else None
        purpose = h.clean("purpose", 300)
        expected = h.clean("expected_return", 30)
        try:
            local = datetime.strptime(expected, "%Y-%m-%dT%H:%M").replace(tzinfo=h.IST)
            due_utc = local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if local <= datetime.now(h.IST):
                raise ValueError
        except ValueError:
            due_utc = None
        if not student or not purpose or not due_utc:
            flash("Choose a registered student, give the outing purpose, and set a future return time.", "err")
        else:
            cur = h.db().execute(
                """INSERT INTO hostel_outings(student_id,purpose,expected_return,requested_by)
                   VALUES(?,?,?,?)""", (student_id, purpose, due_utc, g.user["id"]))
            h.db().commit()
            h.audit("HOSTEL OUTING REQUESTED", f"{gender} outing #{cur.lastrowid} for {student['student_code']}")
            flash("Outing permission request recorded.", "ok")
        return redirect(url_for("hostel_dashboard"))

    @app.route("/hostel/outings/<int:outing_id>/action", methods=["POST"])
    @h.role_required("warden_girls", "warden_boys")
    def hostel_outing_action(outing_id):
        gender = assigned_gender()
        outing = h.q1("""SELECT o.* FROM hostel_outings o JOIN hostel_students s ON s.id=o.student_id
                         WHERE o.id=? AND s.gender=?""", (outing_id, gender))
        if not outing:
            abort(404)
        action = h.clean("action", 20)
        if action == "approve" and outing["approval_status"] == "Pending":
            expected, sql, args = "Pending", """UPDATE hostel_outings SET approval_status='Approved',approved_by=?,
                approved_at=CURRENT_TIMESTAMP WHERE id=? AND approval_status='Pending'""", (g.user["id"], outing_id)
            label = "approved"
        elif action == "reject" and outing["approval_status"] == "Pending":
            expected, sql, args = "Pending", """UPDATE hostel_outings SET approval_status='Rejected',approved_by=?,
                approved_at=CURRENT_TIMESTAMP,note=? WHERE id=? AND approval_status='Pending'""", (
                    g.user["id"], h.clean("note", 300), outing_id)
            label = "rejected"
        elif action == "out" and outing["approval_status"] == "Approved":
            expected, sql, args = "Approved", """UPDATE hostel_outings SET approval_status='Out',
                outgoing_at=CURRENT_TIMESTAMP WHERE id=? AND approval_status='Approved'""", (outing_id,)
            label = "outgoing time recorded"
        elif action == "in" and outing["approval_status"] == "Out":
            expected, sql, args = "Out", """UPDATE hostel_outings SET approval_status='Returned',
                incoming_at=CURRENT_TIMESTAMP WHERE id=? AND approval_status='Out'""", (outing_id,)
            label = "return time recorded"
        else:
            flash("That outing action is not available in its current state.", "err")
            return redirect(url_for("hostel_dashboard"))
        cur = h.db().execute(sql, args)
        if cur.rowcount != 1:
            h.db().rollback()
            flash(f"Outing status changed from {expected}. Reload and try again.", "warn")
            return redirect(url_for("hostel_dashboard"))
        h.db().commit()
        h.audit("HOSTEL OUTING " + action.upper(), f"#{outing_id} {gender}")
        flash(f"Outing {label}.", "ok")
        return redirect(url_for("hostel_dashboard"))

    @app.route("/admin/hostels")
    @h.role_required("admin")
    def admin_hostels():
        students = h.q("""SELECT * FROM hostel_students ORDER BY gender,room,full_name""")
        attendance = h.q("""SELECT a.*,s.student_code,s.full_name,s.gender,s.room FROM hostel_attendance a
                             JOIN hostel_students s ON s.id=a.student_id ORDER BY a.day DESC,a.id DESC""")
        outings = h.q("""SELECT o.*,s.student_code,s.full_name,s.gender,s.room FROM hostel_outings o
                         JOIN hostel_students s ON s.id=o.student_id ORDER BY o.id DESC""")
        return render_template("admin_hostels.html", students=students, attendance=attendance, outings=outings,
                               now_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
