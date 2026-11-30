"""Work assignment: Admin assigns tasks (with photographs / documents) to individual employees;
each employee sees only their own tasks, accepts or rejects them, reports progress and completes them.
Every status change is written to the database straight away, so the Admin sees it on the next page load
(and the Admin task board also refreshes itself every few seconds)."""
import os
from datetime import datetime
from flask import render_template, request, redirect, url_for, flash, g, abort, jsonify
from uploads import read_documents, write_documents, send_document

PRIORITIES = ("Low", "Medium", "High", "Urgent")
TASK_STATUSES = ("Assigned", "Accepted", "Rejected", "In Progress", "Completed")
OPEN_STATUSES = ("Assigned", "Accepted", "In Progress")


def _valid_date(v):
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def register(app, h):
    folder = os.path.join(h.INST, "uploads", "tasks")

    def label():
        return f'{g.user["full_name"]} ({g.user["role"]})'

    def log(tid, action, frm=None, to=None, progress=None, note=""):
        h.db().execute(
            "INSERT INTO task_history(task_id,actor_id,actor_label,action,from_status,to_status,progress,note) VALUES(?,?,?,?,?,?,?,?)",
            (tid, g.user["id"], label(), action, frm, to, progress, note))

    def attach(tid, prepared):
        for stored, orig, _data, kind in prepared:
            h.db().execute("INSERT INTO task_files(task_id,stored_name,original_name,kind,uploaded_by) VALUES(?,?,?,?,?)",
                           (tid, stored, orig, kind, g.user["id"]))

    def employees():
        return h.q("""SELECT u.id, u.full_name, u.username FROM users u WHERE u.role='employee' AND u.active=1 ORDER BY u.full_name""")

    def with_details(rows):
        out = []
        for t in rows:
            out.append(dict(t, files=h.q("SELECT * FROM task_files WHERE task_id=? ORDER BY id", (t["id"],)),
                            history=h.q("SELECT * FROM task_history WHERE task_id=? ORDER BY id DESC", (t["id"],))))
        return out

    # ------------------------------------------------------------ dashboards
    def task_stats(uid=None):
        w, a = ("WHERE assigned_to=?", (uid,)) if uid else ("", ())
        c = {s: 0 for s in TASK_STATUSES}
        for r in h.q(f"SELECT status, COUNT(*) n FROM tasks {w} GROUP BY status", a):
            c[r["status"]] = r["n"]
        return c
    h.task_stats = task_stats

    # ------------------------------------------------------------ files (Admin: any task; employee: only their own)
    @app.route("/tasks/<int:tid>/files/<int:fid>")
    @h.role_required("employee", "admin")
    def task_file(tid, fid):
        f = h.q1("""SELECT f.*, t.assigned_to FROM task_files f JOIN tasks t ON t.id=f.task_id WHERE f.id=? AND t.id=?""", (fid, tid))
        if not f:
            abort(404)
        if g.user["role"] == "employee" and f["assigned_to"] != g.user["id"]:
            h.audit("ACCESS DENIED", f"task file {fid}")
            abort(403)
        return send_document(folder, f["stored_name"], f["original_name"])

    # ------------------------------------------------------------ Admin
    @app.route("/admin/tasks")
    @h.role_required("admin")
    def admin_tasks():
        status = request.args.get("status", "")
        emp = request.args.get("employee", type=int)
        where, args = [], []
        if status in TASK_STATUSES:
            where.append("t.status=?"); args.append(status)
        if emp:
            where.append("t.assigned_to=?"); args.append(emp)
        rows = h.q("""SELECT t.*, u.full_name employee_name FROM tasks t JOIN users u ON u.id=t.assigned_to"""
                   + (" WHERE " + " AND ".join(where) if where else "")
                   + " ORDER BY CASE t.status WHEN 'Rejected' THEN 0 WHEN 'Assigned' THEN 1 WHEN 'Accepted' THEN 2 WHEN 'In Progress' THEN 3 ELSE 4 END, t.deadline, t.id DESC LIMIT 300", args)
        return render_template("admin_tasks.html", rows=rows, counts=task_stats(), statuses=TASK_STATUSES,
                               selected=status, emps=employees(), esel=emp)

    @app.route("/admin/tasks/status.json")
    @h.role_required("admin")
    def admin_tasks_status():
        rows = h.q("SELECT id, status, progress FROM tasks")
        return jsonify(counts=task_stats(), tasks={str(r["id"]): {"status": r["status"], "progress": r["progress"]} for r in rows})

    @app.route("/admin/tasks/new", methods=["GET", "POST"])
    @h.role_required("admin")
    def admin_task_new():
        d = request.form if request.method == "POST" else {}
        if request.method == "POST":
            title, desc = h.clean("title", 150), h.clean("description", 4000)
            instr, prio = h.clean("instructions", 4000), h.clean("priority", 10)
            assigned, deadline = h.clean("assigned_date", 10) or h.today_ist().isoformat(), h.clean("deadline", 10)
            eid = request.form.get("assigned_to", type=int)
            emp = h.q1("SELECT id FROM users WHERE id=? AND role='employee' AND active=1", (eid,)) if eid else None
            files, err = read_documents(request.files.getlist("files"), 10, "attachment")
            if not title or not desc:
                err = "A title and a detailed description are required."
            elif not emp:
                err = "Choose the employee who should receive this task."
            elif prio not in PRIORITIES:
                err = "Choose a priority."
            elif not (_valid_date(assigned) and _valid_date(deadline)):
                err = "Enter a valid assigned date and deadline."
            elif deadline < assigned:
                err = "The deadline cannot be earlier than the assigned date."
            if err:
                flash(err, "err")
            else:
                tid = h.db().execute(
                    """INSERT INTO tasks(title,description,instructions,priority,assigned_to,assigned_by,assigned_date,deadline)
                       VALUES(?,?,?,?,?,?,?,?)""", (title, desc, instr, prio, emp["id"], g.user["id"], assigned, deadline)).lastrowid
                write_documents(files, folder)
                attach(tid, files)
                log(tid, "Assigned", None, "Assigned", 0, f"Task assigned. Deadline {deadline}.")
                h.db().commit()
                h.audit("TASK ASSIGNED", f"#{tid} {title} -> employee {emp['id']}")
                flash("Task assigned. The employee will see it on their dashboard.", "ok")
                return redirect(url_for("admin_task_detail", tid=tid))
        return render_template("admin_task_form.html", emps=employees(), priorities=PRIORITIES, d=d)

    @app.route("/admin/tasks/<int:tid>")
    @h.role_required("admin")
    def admin_task_detail(tid):
        rows = h.q("SELECT t.*, u.full_name employee_name, u.username employee_username FROM tasks t JOIN users u ON u.id=t.assigned_to WHERE t.id=?", (tid,))
        if not rows:
            abort(404)
        return render_template("admin_task_detail.html", t=with_details(rows)[0], emps=employees())

    @app.route("/admin/tasks/<int:tid>/files", methods=["POST"])
    @h.role_required("admin")
    def admin_task_add_files(tid):
        if not h.q1("SELECT 1 FROM tasks WHERE id=?", (tid,)):
            abort(404)
        files, err = read_documents(request.files.getlist("files"), 10, "attachment")
        if not err and not files:
            err = "Choose at least one photograph or document."
        if err:
            flash(err, "err")
        else:
            write_documents(files, folder)
            attach(tid, files)
            log(tid, "Attachments added", note=", ".join(f[1] for f in files))
            h.db().commit()
            h.audit("TASK FILES ADDED", f"#{tid}: {len(files)} file(s)")
            flash(f"{len(files)} file(s) added to the task.", "ok")
        return redirect(url_for("admin_task_detail", tid=tid))

    @app.route("/admin/tasks/<int:tid>/reassign", methods=["POST"])
    @h.role_required("admin")
    def admin_task_reassign(tid):
        t = h.q1("SELECT * FROM tasks WHERE id=?", (tid,))
        if not t:
            abort(404)
        eid = request.form.get("assigned_to", type=int)
        emp = h.q1("SELECT id, full_name FROM users WHERE id=? AND role='employee' AND active=1", (eid,)) if eid else None
        deadline = h.clean("deadline", 10) or t["deadline"]
        if not emp or not _valid_date(deadline) or deadline < t["assigned_date"]:
            flash("Choose an employee and a valid deadline.", "err")
        elif t["status"] not in ("Rejected", "Assigned"):
            flash("Only tasks that are still waiting for a response, or were rejected, can be reassigned.", "err")
        else:
            cur = h.db().execute("""UPDATE tasks SET assigned_to=?, deadline=?, status='Assigned', progress=0, rejection_reason='',
                                    rejected_at=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN('Rejected','Assigned')""",
                                 (emp["id"], deadline, tid))
            if cur.rowcount == 1:
                log(tid, "Reassigned", t["status"], "Assigned", 0, f"Assigned to {emp['full_name']}. " + h.clean("note", 300))
                h.db().commit()
                h.audit("TASK REASSIGNED", f"#{tid} -> employee {emp['id']}")
                flash("Task reassigned and reset to 'Assigned'.", "ok")
            else:
                h.db().rollback()
                flash("The task changed while you were editing. Reload and try again.", "warn")
        return redirect(url_for("admin_task_detail", tid=tid))

    # ------------------------------------------------------------ Employee (sees only their own tasks)
    @app.route("/employee/tasks")
    @h.role_required("employee")
    def employee_tasks():
        status = request.args.get("status", "")
        w, a = ["t.assigned_to=?"], [g.user["id"]]
        if status in TASK_STATUSES:
            w.append("t.status=?"); a.append(status)
        rows = h.q("SELECT t.*, u.full_name assigned_by_name FROM tasks t LEFT JOIN users u ON u.id=t.assigned_by WHERE " + " AND ".join(w)
                   + " ORDER BY CASE t.status WHEN 'Assigned' THEN 0 WHEN 'Accepted' THEN 1 WHEN 'In Progress' THEN 2 ELSE 3 END, t.deadline, t.id DESC", a)
        return render_template("employee_tasks.html", rows=with_details(rows), counts=task_stats(g.user["id"]),
                               statuses=TASK_STATUSES, selected=status)

    def own_task(tid):
        t = h.q1("SELECT * FROM tasks WHERE id=? AND assigned_to=?", (tid, g.user["id"]))
        if not t:
            h.audit("ACCESS DENIED", f"task {tid}")
            abort(404)
        return t

    def transition(tid, allowed_from, set_sql, args, action, to_status, progress, note, ok_msg):
        t = own_task(tid)
        q = f"UPDATE tasks SET {set_sql}, updated_at=CURRENT_TIMESTAMP WHERE id=? AND assigned_to=? AND status IN ({','.join('?' * len(allowed_from))})"
        cur = h.db().execute(q, (*args, tid, g.user["id"], *allowed_from))
        if cur.rowcount != 1:
            h.db().rollback()
            flash(f"This task is '{t['status']}' and cannot be changed that way.", "err")
        else:
            log(tid, action, t["status"], to_status, progress, note)
            h.db().commit()
            h.audit("TASK " + action.upper(), f"#{tid} {t['title']}: {t['status']} -> {to_status}")
            flash(ok_msg, "ok")
        return redirect(url_for("employee_tasks") + f"#task-{tid}")

    @app.route("/employee/tasks/<int:tid>/accept", methods=["POST"])
    @h.role_required("employee")
    def employee_task_accept(tid):
        return transition(tid, ("Assigned",), "status='Accepted', accepted_at=CURRENT_TIMESTAMP", (), "Accepted", "Accepted", 0,
                          "Task accepted.", "Task accepted. You can now update its progress.")

    @app.route("/employee/tasks/<int:tid>/reject", methods=["POST"])
    @h.role_required("employee")
    def employee_task_reject(tid):
        reason = h.clean("reason", 500)
        return transition(tid, ("Assigned",), "status='Rejected', rejected_at=CURRENT_TIMESTAMP, rejection_reason=?", (reason,),
                          "Rejected", "Rejected", 0, reason or "No reason given.", "Task rejected. The Admin has been notified.")

    @app.route("/employee/tasks/<int:tid>/progress", methods=["POST"])
    @h.role_required("employee")
    def employee_task_progress(tid):
        t = own_task(tid)
        pct = request.form.get("progress", type=int)
        note = h.clean("note", 500)
        if pct is None or not 0 <= pct <= 99:
            flash("Enter progress between 0 and 99 per cent (use 'Mark completed' when the work is finished).", "err")
            return redirect(url_for("employee_tasks") + f"#task-{tid}")
        return transition(tid, ("Accepted", "In Progress"), "status=?, progress=?",
                          ("In Progress" if (pct > 0 or t["status"] == "In Progress") else "Accepted", pct),
                          "Progress updated", "In Progress" if (pct > 0 or t["status"] == "In Progress") else "Accepted", pct,
                          note, "Progress updated.")

    @app.route("/employee/tasks/<int:tid>/complete", methods=["POST"])
    @h.role_required("employee")
    def employee_task_complete(tid):
        return transition(tid, ("Accepted", "In Progress"), "status='Completed', progress=100, completed_at=CURRENT_TIMESTAMP", (),
                          "Completed", "Completed", 100, h.clean("note", 500), "Task marked as completed.")
