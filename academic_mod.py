"""Admin management for academic cohorts and batch-wise student reports."""
import csv
import io
import re
from flask import Response, abort, flash, redirect, render_template, request, url_for


def register(app, h):
    @app.route("/admin/academic-years", methods=["GET", "POST"])
    @h.role_required("admin")
    def admin_academic_years():
        if request.method == "POST":
            action = request.form.get("action", "")
            start_year = request.form.get("start_year", type=int)
            suffix = h.clean("code_suffix", 12).upper()
            if action == "create":
                if not start_year or not 2000 <= start_year <= 2095 or not re.fullmatch(r"[A-Z0-9]{2,12}", suffix):
                    flash("Enter a start year from 2000 to 2095 and a 2–12 character registration suffix.", "err")
                elif h.q1("SELECT 1 FROM academic_batches WHERE start_year=?", (start_year,)):
                    flash("A batch with that start year already exists.", "err")
                else:
                    h.run("INSERT INTO academic_batches(start_year,end_year,code_suffix) VALUES(?,?,?)",
                          (start_year, start_year + 4, suffix))
                    h.audit("ACADEMIC BATCH ADDED", f"{start_year}–{start_year + 4}; suffix {suffix}")
                    flash("Academic batch added.", "ok")
            elif action == "update":
                batch_id = request.form.get("batch_id", type=int)
                batch = h.q1("SELECT * FROM academic_batches WHERE id=?", (batch_id,))
                if (not batch or not start_year or not 2000 <= start_year <= 2095
                        or not re.fullmatch(r"[A-Z0-9]{2,12}", suffix)):
                    flash("Enter a valid start year and a 2–12 character registration suffix.", "err")
                elif h.q1("SELECT 1 FROM academic_batches WHERE start_year=? AND id<>?",
                          (start_year, batch_id)):
                    flash("A batch with that start year already exists.", "err")
                else:
                    prefix = f"{start_year % 100:02d}{suffix}"
                    collision = False
                    for row in h.q("SELECT reg_code,batch_id FROM admission_requests WHERE reg_code IS NOT NULL"):
                        code = row["reg_code"]
                        if code.startswith(prefix) and code[len(prefix):].isdigit() and row["batch_id"] != batch_id:
                            collision = True
                            break
                    if collision:
                        flash("That registration prefix is already used by another batch; existing codes were not changed.", "err")
                    else:
                        h.run("UPDATE academic_batches SET start_year=?,end_year=?,code_suffix=? WHERE id=?",
                              (start_year, start_year + 4, suffix, batch_id))
                        h.audit("ACADEMIC BATCH UPDATED",
                                f"batch #{batch_id}: {batch['start_year']}–{batch['end_year']} -> {start_year}–{start_year + 4}; suffix {suffix}")
                        flash("Academic batch updated. Previously generated registration numbers were preserved.", "ok")
            elif action == "toggle":
                batch_id = request.form.get("batch_id", type=int)
                batch = h.q1("SELECT * FROM academic_batches WHERE id=?", (batch_id,))
                if not batch:
                    abort(404)
                active = 0 if batch["active"] else 1
                h.run("UPDATE academic_batches SET active=? WHERE id=?", (active, batch_id))
                h.audit("ACADEMIC BATCH STATUS CHANGED", f"{batch['start_year']}–{batch['end_year']}: {'active' if active else 'inactive'}")
                flash(f"Batch {'activated' if active else 'deactivated'}.", "ok")
            else:
                abort(400)
            return redirect(url_for("admin_academic_years"))

        batches = h.q("""SELECT b.*,
                         (SELECT COUNT(*) FROM students s WHERE s.batch_id=b.id) student_count,
                         (SELECT COUNT(*) FROM admission_requests a WHERE a.batch_id=b.id) admission_count
                         FROM academic_batches b ORDER BY b.start_year DESC""")
        return render_template("admin_academic_years.html", batches=batches)

    @app.route("/admin/academic-years/<int:batch_id>/students")
    @h.role_required("admin")
    def admin_batch_students(batch_id):
        batch = h.q1("SELECT * FROM academic_batches WHERE id=?", (batch_id,))
        if not batch:
            abort(404)
        search = request.args.get("q", "").strip()[:80]
        course = request.args.get("course", "").strip()[:100]
        like = "%" + search.replace("%", "").replace("_", "") + "%"
        current_rows = h.q("""SELECT u.id, u.full_name, s.roll_no registration_number, s.programme,
                                     a.admission_date, 'Current student' record_type
                              FROM students s JOIN users u ON u.id=s.user_id
                              LEFT JOIN admissions a ON a.user_id=s.user_id
                              WHERE s.batch_id=? AND (?='' OR u.full_name LIKE ? OR s.roll_no LIKE ? OR s.programme LIKE ?)
                                AND (?='' OR s.programme=?) ORDER BY u.full_name""",
                            (batch_id, search, like, like, like, course, course))
        admission_rows = h.q("""SELECT id, student_name full_name, reg_code registration_number,
                                       course programme, admission_date, status record_type
                                FROM admission_requests
                                WHERE batch_id=? AND (?='' OR student_name LIKE ? OR reg_code LIKE ? OR course LIKE ?)
                                  AND (?='' OR course=?) ORDER BY student_name""",
                              (batch_id, search, like, like, like, course, course))
        courses = sorted({row["programme"] for row in current_rows + admission_rows if row["programme"]})
        return render_template("admin_batch_students.html", batch=batch, current_rows=current_rows,
                               admission_rows=admission_rows, search=search, course=course, courses=courses)

    @app.route("/admin/academic-years/<int:batch_id>/report.csv")
    @h.role_required("admin")
    def admin_batch_report(batch_id):
        batch = h.q1("SELECT * FROM academic_batches WHERE id=?", (batch_id,))
        if not batch:
            abort(404)
        search = request.args.get("q", "").strip()[:80]
        course = request.args.get("course", "").strip()[:100]
        like = "%" + search.replace("%", "").replace("_", "") + "%"
        rows = h.q("""SELECT 'Current student' record_type,u.full_name,s.roll_no registration_number,
                             s.programme,a.admission_date
                      FROM students s JOIN users u ON u.id=s.user_id
                      LEFT JOIN admissions a ON a.user_id=s.user_id
                      WHERE s.batch_id=? AND (?='' OR u.full_name LIKE ? OR s.roll_no LIKE ? OR s.programme LIKE ?)
                        AND (?='' OR s.programme=?)
                      UNION ALL
                      SELECT 'Admission' record_type,a.student_name,a.reg_code,a.course,a.admission_date
                      FROM admission_requests a
                      WHERE a.batch_id=? AND (?='' OR a.student_name LIKE ? OR a.reg_code LIKE ? OR a.course LIKE ?)
                        AND (?='' OR a.course=?)
                      ORDER BY 2""",
                    (batch_id, search, like, like, like, course, course,
                     batch_id, search, like, like, like, course, course))
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(("Record type", "Student", "Registration / roll number", "Programme", "Admission date"))
        def safe(value):
            value = "" if value is None else str(value)
            return "'" + value if value[:1] in ("=", "+", "-", "@") else value
        writer.writerows(tuple(safe(value) for value in row) for row in rows)
        filename = f"ges-batch-{batch['start_year']}-{batch['end_year']}.csv"
        h.audit("ACADEMIC BATCH REPORT EXPORTED", f"{batch['start_year']}–{batch['end_year']}")
        return Response(output.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})
