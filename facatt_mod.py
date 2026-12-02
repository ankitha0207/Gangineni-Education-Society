"""Faculty class reports and session-linked student attendance."""
import csv
import io
import os
import re
from datetime import datetime
from flask import Response, render_template, request, redirect, url_for, flash, g, abort
from uploads import save_photo, send_photo

SESSIONS = {
    "1st Session": ("09:00", "09:50"),
    "2nd Session": ("09:50", "10:40"),
    "3rd Session": ("10:40", "11:40"),
    "4th Session": ("11:40", "12:30"),
    "5th Session": ("13:20", "14:10"),
    "6th Session": ("14:10", "15:00"),
    "7th Session": ("15:00", "16:00"),
    "8th Session": ("16:00", "17:00"),
    "Extra Session": None,
}


def display_time(value):
    return datetime.strptime(value, "%H:%M").strftime("%I:%M %p").lstrip("0")


def csv_safe(value):
    value = "" if value is None else str(value)
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


def admin_filter_clauses(filters):
    where, args = [], []
    faculty = filters.get("faculty", type=int)
    programme = filters.get("programme", "")
    year = filters.get("year", type=int)
    day = filters.get("date", "")
    session = filters.get("session", "")
    if faculty:
        where.append("a.faculty_id=?")
        args.append(faculty)
    if programme:
        where.append("COALESCE(NULLIF(a.programme,''),sb.programme)=?")
        args.append(programme)
    if year:
        where.append("COALESCE(a.academic_year,sb.year)=?")
        args.append(year)
    if day:
        where.append("a.day=?")
        args.append(day)
    if session in SESSIONS:
        where.append("a.session_name=?")
        args.append(session)
    return where, args


def register(app, h):
    photo_dir = os.path.join(h.INST, "uploads", "faculty_attendance")

    @app.route("/faculty/attendance", methods=["GET", "POST"])
    @h.role_required("faculty")
    def faculty_attendance():
        uid, today = g.user["id"], h.today_ist().isoformat()
        subjects = h.q("SELECT * FROM subjects ORDER BY programme, code")
        d = {}
        if request.method == "POST":
            d = {k: h.clean(k, 200) for k in (
                "subject_id", "subject_other", "topic", "class_details", "session",
                "custom_start", "custom_end", "programme", "academic_year")}
            sub = h.q1("SELECT * FROM subjects WHERE id=?", (int(d["subject_id"]),)) if d["subject_id"].isdigit() else None
            subject_text = f'{sub["code"]} – {sub["name"]}' if sub else d["subject_other"]
            programme = sub["programme"] if sub else d["programme"]
            try:
                academic_year = int(sub["year"] if sub else d["academic_year"])
            except (TypeError, ValueError):
                academic_year = None
            err = None
            if d["subject_id"] and not sub:
                err = "Choose a valid catalogue subject or leave it blank for an Other subject."
            elif not subject_text:
                err = "Choose the subject (or type it under 'Other subject')."
            elif len(d["topic"]) < 3:
                err = "Please enter the topic being taught."
            elif len(d["class_details"]) < 3:
                err = "Please enter the class details (programme, year, section, room)."
            elif d["session"] not in SESSIONS:
                err = "Choose a valid session."
            elif not sub and (programme not in h.programme_names()
                              or academic_year not in h.programme_years(programme)):
                err = "Choose a valid programme and academic year for the Other subject."
            elif SESSIONS[d["session"]] is None:
                if not (d["custom_start"] and d["custom_end"]):
                    err = "Enter both times for the Extra Session."
                else:
                    try:
                        start_value = datetime.strptime(d["custom_start"], "%H:%M")
                        end_value = datetime.strptime(d["custom_end"], "%H:%M")
                    except ValueError:
                        err = "Enter valid Extra Session times."
                    else:
                        if end_value <= start_value:
                            err = "The Extra Session end time must be later than its start."
                        start = start_value.strftime("%H:%M")
                        end = end_value.strftime("%H:%M")
            else:
                start, end = SESSIONS[d["session"]]
            section_match = SECTION_RE.search(d["class_details"])
            section_key = section_match.group(1).upper() if section_match else ""
            if programme and academic_year:
                class_key = f"{programme.casefold()}|{academic_year}|{section_key}"
            else:
                class_key = re.sub(r"\s+", " ", d["class_details"].strip()).casefold()
            if not err and h.q1(
                    """SELECT 1 FROM faculty_attendance WHERE faculty_id=? AND day=?
                       AND lower(trim(class_key))=lower(trim(?)) AND session_name=?""",
                    (uid, today, class_key, d["session"])):
                err = "This class has already been recorded for this session today."
            photo = None
            if not err:
                photo, err = save_photo(request.files.get("photo"), photo_dir)
            if err:
                flash(err, "err")
            else:
                class_time = f"{display_time(start)} – {display_time(end)}"
                try:
                    cid = h.run("""INSERT INTO faculty_attendance(
                                       faculty_id,day,subject_id,subject_text,programme,academic_year,topic,
                                       class_details,class_key,class_time,photo,session_name,session_start,session_end)
                                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (uid, today, sub["id"] if sub else None, subject_text, programme, academic_year,
                                 d["topic"], d["class_details"], class_key, class_time, photo, d["session"],
                                 start, end)).lastrowid
                except h.INTEGRITY_ERRORS as exc:
                    if photo:
                        try:
                            os.remove(os.path.join(photo_dir, photo))
                        except FileNotFoundError:
                            pass
                    if not any(index in str(exc) for index in
                               ("ux_facatt_session_class", "ux_facatt_session_class_key")):
                        raise
                    flash("This class has already been recorded for this session today.", "err")
                    return redirect(url_for("faculty_attendance"))
                h.audit("FACULTY ATTENDANCE MARKED", f"#{cid} {subject_text}: {d['topic']}")
                flash("Your attendance and class report have been recorded. Student attendance is now available.", "ok")
                return redirect(url_for("faculty_class_students", aid=cid))
        mine = h.q("SELECT * FROM faculty_attendance WHERE faculty_id=? ORDER BY id DESC LIMIT 40", (uid,))
        choices = []
        for name, times in SESSIONS.items():
            if times:
                start, end = times
                timing = f"{display_time(start)} – {display_time(end)}"
                label = f"{name} ({timing})"
            else:
                start, end, timing, label = "", "", "Custom timing", "Extra Session (custom timing)"
            choices.append((name, label, timing, start, end))
        programmes = h.programme_names()
        year_options = sorted({year for programme in programmes for year in h.programme_years(programme)})
        return render_template("facatt_my.html", subjects=subjects, d=d, mine=mine, today=today,
                               session_choices=choices, programmes=programmes, year_options=year_options)

    SECTION_RE = re.compile(r"\bsec(?:tion)?\s*[:\-]?\s*([A-Za-z0-9]{1,5})\b", re.IGNORECASE)

    @app.route("/faculty/student-attendance")
    @h.role_required("faculty")
    def faculty_student_attendance():
        prog = request.args.get("programme", "")
        year = request.args.get("year", type=int)
        section = request.args.get("section", "")[:5]
        available = h.q1(
            """SELECT 1 FROM faculty_attendance WHERE faculty_id=?
               AND (subject_id IS NOT NULL OR (programme<>'' AND academic_year IS NOT NULL)) LIMIT 1""",
            (g.user["id"],))
        if not available:
            return render_template("faculty_student_attendance.html", step=0, overview=[], others=[],
                                   prog="", year=None, rows=[], students=[], sections=[], section="",
                                   years=[], counts={})
        if not (prog and year):
            # Step 1: the faculty member picks the programme and the year before any student list is opened.
            others = h.q("""SELECT * FROM faculty_attendance WHERE faculty_id=? AND subject_id IS NULL ORDER BY id DESC LIMIT 20""",
                         (g.user["id"],))
            return render_template("faculty_student_attendance.html", step=1, overview=h.class_overview(), others=others,
                                   prog=prog, year=None, rows=[], students=[], sections=[], section="", years=[], counts={})
        # Step 2: class records (this faculty member's) and students of that programme + year (+ section).
        recs = h.q("""SELECT a.*,(SELECT COUNT(*) FROM class_student_attendance c WHERE c.faculty_attendance_id=a.id) marked_count
                      FROM faculty_attendance a LEFT JOIN subjects sb ON sb.id=a.subject_id
                      WHERE a.faculty_id=? AND COALESCE(NULLIF(a.programme,''),sb.programme)=?
                        AND COALESCE(a.academic_year,sb.year)=? ORDER BY a.id DESC LIMIT 100""",
                   (g.user["id"], prog, year))
        rows = []
        for r in recs:
            m = SECTION_RE.search(r["class_details"] or "")
            if section and m and m.group(1).upper() != section.upper():
                continue
            rows.append(dict(r, section=m.group(1).upper() if m else ""))
        where, args = "s.programme=? AND s.year=? AND u.active=1", [prog, year]
        if section:
            where += " AND upper(s.section)=upper(?)"; args.append(section)
        students = []
        for st in h.q("SELECT u.id,u.full_name,s.roll_no,s.section FROM students s JOIN users u ON u.id=s.user_id WHERE " + where
                      + " ORDER BY s.section, s.roll_no", args):
            _, overall = h.attendance_summary(st["id"])
            students.append(dict(st, overall=overall))
        return render_template("faculty_student_attendance.html", step=2, prog=prog, year=year, section=section, rows=rows,
                               students=students, sections=h.class_sections(prog, year), years=h.programme_years(prog),
                               counts={y: n for y, n in dict(dict(h.class_overview()).get(prog, [])).items()},
                               overview=[], others=[])

    @app.route("/faculty/attendance/<int:aid>/students", methods=["GET", "POST"])
    @h.role_required("faculty")
    def faculty_class_students(aid):
        record = h.q1("""SELECT * FROM faculty_attendance WHERE id=? AND faculty_id=?""",
                      (aid, g.user["id"]))
        if not record:
            abort(404)
        catalogue_subject = h.q1("SELECT * FROM subjects WHERE id=?", (record["subject_id"],)) if record["subject_id"] else None
        programme = record["programme"] or (catalogue_subject["programme"] if catalogue_subject else "")
        academic_year = record["academic_year"] or (catalogue_subject["year"] if catalogue_subject else None)
        if not programme or not academic_year:
            abort(400, "This legacy report has no programme or academic year linked to its subject.")
        subject = catalogue_subject or {
            "id": None, "code": "Other", "name": record["subject_text"],
            "programme": programme, "year": academic_year,
        }
        section = re.search(r"\bsec(?:tion)?\s*[:\-]?\s*([A-Za-z0-9]{1,5})\b",
                            record["class_details"], re.IGNORECASE)
        roster_where = "s.programme=? AND s.year=? AND u.active=1"
        roster_args = [aid, programme, academic_year]
        if section:
            roster_where += " AND upper(s.section)=?"
            roster_args.append(section.group(1).upper())
        students = h.q("""SELECT u.id,u.full_name,s.roll_no,
                          (SELECT c.status FROM class_student_attendance c
                           WHERE c.faculty_attendance_id=? AND c.student_id=u.id) cur
                          FROM students s JOIN users u ON u.id=s.user_id WHERE """
                       + roster_where + " ORDER BY s.roll_no", roster_args)
        if request.method == "POST":
            h.db().execute("BEGIN IMMEDIATE")
            submitted = h.q1(
                "SELECT COUNT(*) count FROM class_student_attendance WHERE faculty_attendance_id=?",
                (aid,))["count"] > 0
            if not record["session_name"]:
                h.db().rollback()
                flash("This legacy class report has no session. Submit a new session-based class report first.", "err")
                return redirect(url_for("faculty_class_students", aid=aid))
            if submitted:
                h.db().rollback()
                flash("Student attendance for this class session has already been submitted.", "err")
                return redirect(url_for("faculty_class_students", aid=aid))
            statuses = {student["id"]: request.form.get(f"st_{student['id']}") for student in students}
            if not students or any(status not in ("P", "A") for status in statuses.values()):
                h.db().rollback()
                flash("Mark every listed student Present or Absent before submitting.", "err")
                return redirect(url_for("faculty_class_students", aid=aid))
            for student in students:
                status = statuses[student["id"]]
                h.db().execute(
                    """INSERT INTO class_student_attendance(faculty_attendance_id,student_id,status,marked_by)
                       VALUES(?,?,?,?)""",
                    (aid, student["id"], status, g.user["id"]))
                if record["subject_id"]:
                    h.db().execute(
                        """INSERT INTO attendance(student_id,subject_id,day,status,marked_by) VALUES(?,?,?,?,?)
                           ON CONFLICT(student_id,subject_id,day) DO UPDATE SET
                           status=excluded.status,marked_by=excluded.marked_by""",
                        (student["id"], record["subject_id"], record["day"], status, g.user["id"]))
            h.db().commit()
            h.audit("CLASS STUDENT ATTENDANCE SAVED",
                    f"class attendance #{aid} {record['subject_text']} {record['day']}: {len(students)} students")
            flash(f"Student attendance saved for {len(students)} students and linked to this session.", "ok")
            return redirect(url_for("faculty_class_students", aid=aid))
        submitted = h.q1(
            "SELECT COUNT(*) count FROM class_student_attendance WHERE faculty_attendance_id=?",
            (aid,))["count"] > 0
        return render_template("faculty_class_students.html", record=record, subject=subject, students=students,
                               submitted=submitted, locked=submitted or not record["session_name"])

    @app.route("/faculty/attendance/<int:aid>/photo")
    @h.role_required("faculty", "admin")
    def faculty_attendance_photo(aid):
        a = h.q1("SELECT * FROM faculty_attendance WHERE id=?", (aid,))
        if not a or (g.user["role"] == "faculty" and a["faculty_id"] != g.user["id"]):
            abort(404)
        return send_photo(photo_dir, a["photo"])

    # ---------------------------------------------------------- admin monitoring
    @app.route("/admin/faculty-attendance")
    @h.role_required("admin")
    def admin_faculty_attendance():
        f = request.args
        where, args = admin_filter_clauses(f)
        if not f:
            where.append("a.day=?")
            args.append(h.today_ist().isoformat())
        if f.get("status") in ("Pending", "Verified", "Rejected"):
            where.append("a.verification=?")
            args.append(f["status"])
        where_sql = " WHERE " + " AND ".join(where) if where else ""
        if f.get("download") == "csv":
            records = h.q("""SELECT a.day,a.marked_at,a.session_name,a.session_start,a.session_end,
                                   u.full_name,COALESCE(NULLIF(a.programme,''),sb.programme) programme,
                                   COALESCE(a.academic_year,sb.year) year,
                                   a.subject_text,a.topic,a.class_details,a.class_time
                            FROM faculty_attendance a JOIN users u ON u.id=a.faculty_id
                            LEFT JOIN subjects sb ON sb.id=a.subject_id"""
                          + where_sql + " ORDER BY a.day DESC,a.id DESC", args)
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["Date", "Faculty", "Programme", "Academic year", "Session", "Start time",
                             "End time", "Subject", "Topic", "Class", "Timings"])
            for record in records:
                writer.writerow([csv_safe(record[key]) for key in
                                 ("day", "full_name", "programme", "year", "session_name",
                                  "session_start", "session_end", "subject_text", "topic",
                                  "class_details", "class_time")])
            h.audit("FACULTY ATTENDANCE EXPORTED")
            return Response(output.getvalue(), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=ges-faculty-attendance.csv"})
        rows = h.q("""SELECT a.*,u.full_name,
                      COALESCE(NULLIF(a.programme,''),sb.programme) effective_programme,
                      COALESCE(a.academic_year,sb.year) effective_year
                      FROM faculty_attendance a JOIN users u ON u.id=a.faculty_id
                      LEFT JOIN subjects sb ON sb.id=a.subject_id"""
                   + where_sql + " ORDER BY a.id DESC LIMIT 300", args)
        staff = h.q("SELECT id, full_name FROM users WHERE role='faculty' ORDER BY full_name")
        day = f.get("date", h.today_ist().isoformat()) if not f else f.get("date", "")
        missing = []
        if day:
            missing = h.q("""SELECT u.full_name FROM users u WHERE u.role='faculty' AND u.active=1 AND u.id NOT IN
                             (SELECT faculty_id FROM faculty_attendance WHERE day=?) ORDER BY u.full_name""", (day,))
        programme, year = f.get("programme", ""), f.get("year", type=int)
        return render_template("admin_facatt.html", rows=rows, staff=staff, day=day,
                               fsel=f.get("faculty", type=int), st=f.get("status", ""),
                               prog=programme, year=year, ssession=f.get("session", ""),
                               progs=h.programme_names(), years=h.programme_years(programme) if programme else [],
                               sessions=SESSIONS, missing=missing)

    @app.route("/admin/student-attendance")
    @h.role_required("admin")
    def admin_student_attendance():
        prog, year, section = request.args.get("programme", ""), request.args.get("year", type=int), request.args.get("section", "")[:5]
        where, args = admin_filter_clauses(request.args)
        if section:
            where.append("""EXISTS (SELECT 1 FROM students sx
                             WHERE sx.programme=COALESCE(NULLIF(a.programme,''),sb.programme)
                               AND sx.year=COALESCE(a.academic_year,sb.year) AND upper(sx.section)=upper(?))""")
            args.append(section)
        where_sql = " WHERE " + " AND ".join(where) if where else ""
        if request.args.get("download") == "csv":
            export_where = list(where)
            export_args = list(args)
            if section:
                export_where.append("upper(st.section)=upper(?)")
                export_args.append(section)
            export_where_sql = " WHERE " + " AND ".join(export_where) if export_where else ""
            records = h.q("""SELECT a.day,u.full_name faculty_name,
                                    COALESCE(NULLIF(a.programme,''),sb.programme) programme,
                                    COALESCE(a.academic_year,sb.year) year,a.class_details,
                                    a.subject_text,a.session_name,a.session_start,a.session_end,
                                    su.full_name student_name,st.roll_no,c.status,c.marked_at
                             FROM class_student_attendance c
                             JOIN faculty_attendance a ON a.id=c.faculty_attendance_id
                             JOIN users u ON u.id=a.faculty_id
                             LEFT JOIN subjects sb ON sb.id=a.subject_id
                             JOIN students st ON st.user_id=c.student_id
                             JOIN users su ON su.id=st.user_id"""
                          + export_where_sql + " ORDER BY a.day DESC,a.id DESC,st.roll_no", export_args)
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["Date", "Faculty", "Programme", "Academic year", "Class", "Subject", "Session",
                             "Start time", "End time", "Roll number", "Student", "Attendance", "Submitted at"])
            for record in records:
                writer.writerow([csv_safe(record[key]) for key in
                                 ("day", "faculty_name", "programme", "year", "class_details", "subject_text",
                                  "session_name", "session_start", "session_end", "roll_no", "student_name",
                                  "status", "marked_at")])
            h.audit("STUDENT ATTENDANCE EXPORTED")
            return Response(output.getvalue(), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=ges-student-attendance.csv"})
        rows = h.q("""SELECT a.id,a.day,a.marked_at,a.subject_text,a.class_details,a.class_time,
                      a.session_name,a.session_start,a.session_end,
                      u.full_name faculty_name,sb.code,
                      COALESCE(NULLIF(a.programme,''),sb.programme) effective_programme,
                      COALESCE(a.academic_year,sb.year) effective_year,
                      COUNT(c.id) marked_count,
                      SUM(CASE WHEN c.status='P' THEN 1 ELSE 0 END) present_count,
                      SUM(CASE WHEN c.status='A' THEN 1 ELSE 0 END) absent_count
                      FROM faculty_attendance a JOIN users u ON u.id=a.faculty_id
                      LEFT JOIN subjects sb ON sb.id=a.subject_id
                      LEFT JOIN class_student_attendance c ON c.faculty_attendance_id=a.id"""
                   + where_sql
                   + " GROUP BY a.id, u.full_name, sb.code, sb.programme, sb.year ORDER BY a.day DESC,a.id DESC", args)
        out = []
        for r in rows:
            m = SECTION_RE.search(r["class_details"] or "")
            sec = m.group(1).upper() if m else ""
            if section and sec != section.upper():
                continue
            out.append(dict(r, section=sec))
        staff = h.q("SELECT id,full_name FROM users WHERE role='faculty' ORDER BY full_name")
        return render_template("admin_student_attendance.html", rows=out[:300], prog=prog, year=year, section=section,
                               progs=h.programme_names(), years=h.programme_years(prog) if prog else [],
                               sections=h.class_sections(prog, year) if prog and year else [],
                               staff=staff, fsel=request.args.get("faculty", type=int),
                               day=request.args.get("date", ""), ssession=request.args.get("session", ""),
                               sessions=SESSIONS)

    @app.route("/admin/faculty-attendance/<int:aid>")
    @h.role_required("admin")
    def admin_faculty_attendance_detail(aid):
        a = h.q1("SELECT a.*, u.full_name FROM faculty_attendance a JOIN users u ON u.id=a.faculty_id WHERE a.id=?", (aid,))
        if not a:
            abort(404)
        students = h.q("""SELECT c.status,c.marked_at,c.verification,c.admin_remark,s.roll_no,u.full_name FROM class_student_attendance c
                          JOIN students s ON s.user_id=c.student_id JOIN users u ON u.id=s.user_id
                          WHERE c.faculty_attendance_id=? ORDER BY s.roll_no""", (aid,))
        return render_template("admin_facatt_detail.html", a=a, students=students)
