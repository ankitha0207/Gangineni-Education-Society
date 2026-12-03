"""Work assignments for Management: employees and faculty see only their own work and update its status."""
import os
from datetime import datetime
from flask import render_template, request, redirect, url_for, flash, g, abort, jsonify
from uploads import read_documents, write_documents, send_document

PRIORITIES = ("Low", "Medium", "High", "Urgent")
TASK_STATUSES = ("Assigned", "Accepted", "Rejected", "In Progress", "Completed")
TASK_LABELS = {"Assigned": "Pending"}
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
        for stored, orig, _, kind in prepared:
            h.db().execute("INSERT INTO task_files(task_id,stored_name,original_name,kind,uploaded_by) VALUES(?,?,?,?,?)",
                           (tid, stored, orig, kind, g.user["id"]))

    def assignees(role=None):
        where, args = "u.role IN ('employee','faculty') AND u.active=1", ()
        if role in ("employee", "faculty"):
            where, args = "u.role=? AND u.active=1", (role,)
        return h.q(f"SELECT u.id,u.full_name,u.username,u.role FROM users u WHERE {where} ORDER BY u.role,u.full_name", args)

    def staff_tasks():
        status = request.args.get("status", "")
        where, args = ["t.assigned_to=?"], [g.user["id"]]
        if status == "Pending":
            status = "Assigned"
        if status in TASK_STATUSES:
            where.append("t.status=?")
            args.append(status)
        rows = h.q("""SELECT t.*,u.full_name assigned_by_name FROM tasks t
                       LEFT JOIN users u ON u.id=t.assigned_by WHERE """ + " AND ".join(where)
                    + " ORDER BY CASE t.status WHEN 'Assigned' THEN 0 WHEN 'Accepted' THEN 1 WHEN 'In Progress' THEN 2 ELSE 3 END, t.deadline,t.id DESC",
                    args)
        return render_template("employee_tasks.html", rows=with_details(rows), counts=task_stats(g.user["id"]),
                               statuses=TASK_STATUSES, labels=TASK_LABELS, selected=status)

    def own_tasks_url():
        return url_for("faculty_tasks" if g.user["role"] == "faculty" else "employee_tasks")

    def task_detail_url(tid):
        endpoint = "management_task_detail" if request.path.startswith("/management/") else "admin_task_detail"
        return url_for(endpoint, tid=tid)

    def enforce_task_portal():
        management_path = request.path.startswith("/management/")
        management_user = g.user["role"] in ("hr", "ceo", "chairman")
        if management_path != management_user:
            h.audit("ACCESS DENIED", f'{request.method} {request.path}')
            abort(403)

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

    # ------------------------------------------------------------ files (Management/Admin: any task; assignee: their own)
    @app.route("/tasks/<int:tid>/files/<int:fid>")
    @h.role_required("employee", "faculty", "admin", "hr", "ceo", "chairman")
    def task_file(tid, fid):
        f = h.q1("""SELECT f.*, t.assigned_to FROM task_files f JOIN tasks t ON t.id=f.task_id WHERE f.id=? AND t.id=?""", (fid, tid))
        if not f:
            abort(404)
        if g.user["role"] in ("employee", "faculty") and f["assigned_to"] != g.user["id"]:
            h.audit("ACCESS DENIED", f"task file {fid}")
            abort(403)
        return send_document(folder, f["stored_name"], f["original_name"])

    # ------------------------------------------------------------ Management task board and legacy Admin access
    @app.route("/management/tasks", endpoint="management_tasks")
    @app.route("/admin/tasks")
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_tasks():
        enforce_task_portal()
        status = request.args.get("status", "")
        emp = request.args.get("employee", type=int)
        where, args = [], []
        if status == "Pending":
            status = "Assigned"
        if status in TASK_STATUSES:
            where.append("t.status=?"); args.append(status)
        if emp:
            where.append("t.assigned_to=?"); args.append(emp)
        rows = h.q("""SELECT t.*,u.full_name assignee_name,u.username assignee_username,u.role assignee_role
                       FROM tasks t JOIN users u ON u.id=t.assigned_to"""
                   + (" WHERE " + " AND ".join(where) if where else "")
                   + " ORDER BY CASE t.status WHEN 'Rejected' THEN 0 WHEN 'Assigned' THEN 1 WHEN 'Accepted' THEN 2 WHEN 'In Progress' THEN 3 ELSE 4 END,t.deadline,t.id DESC LIMIT 300", args)
        manager_view = request.path.startswith("/management/")
        return render_template("admin_tasks.html", rows=rows, counts=task_stats(), statuses=TASK_STATUSES,
                               labels=TASK_LABELS, selected=status, assignees=assignees(), esel=emp,
                               manager_view=manager_view)

    @app.route("/management/tasks/status.json", endpoint="management_task_status")
    @app.route("/admin/tasks/status.json")
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_tasks_status():
        enforce_task_portal()
        rows = h.q("SELECT id, status, progress FROM tasks")
        return jsonify(counts=task_stats(), tasks={str(r["id"]): {"status": r["status"], "progress": r["progress"]} for r in rows})

    @app.route("/management/tasks/new", methods=["GET", "POST"], endpoint="management_task_new")
    @app.route("/admin/tasks/new", methods=["GET", "POST"])
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_task_new():
        enforce_task_portal()
        d = request.form if request.method == "POST" else {}
        if request.method == "POST":
            title, desc = h.clean("title", 150), h.clean("description", 4000)
            instr, prio = h.clean("instructions", 4000), h.clean("priority", 10)
            assigned, deadline = h.clean("assigned_date", 10) or h.today_ist().isoformat(), h.clean("deadline", 10)
            eid = request.form.get("assigned_to", type=int)
            assignee = h.q1("SELECT id,full_name,role FROM users WHERE id=? AND role IN ('employee','faculty') AND active=1",
                            (eid,)) if eid else None
            files, err = read_documents(request.files.getlist("files"), 10, "attachment")
            if not title or not desc:
                err = "A title and a detailed description are required."
            elif not assignee:
                err = "Choose an active employee or faculty member."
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
                       VALUES(?,?,?,?,?,?,?,?)""", (title, desc, instr, prio, assignee["id"], g.user["id"], assigned, deadline)).lastrowid
                write_documents(files, folder)
                attach(tid, files)
                log(tid, "Assigned", None, "Assigned", 0, f"Task assigned. Deadline {deadline}.")
                h.db().commit()
                h.audit("TASK ASSIGNED", f"#{tid} {title} -> {assignee['role']} {assignee['id']}")
                flash("Task assigned. The assignee will see it on their dashboard.", "ok")
                return redirect(task_detail_url(tid))
        return render_template("admin_task_form.html", employees=assignees("employee"),
                               faculty=assignees("faculty"), priorities=PRIORITIES, d=d,
                               management_view=request.path.startswith("/management/"), t=None)

    @app.route("/management/tasks/<int:tid>", endpoint="management_task_detail")
    @app.route("/admin/tasks/<int:tid>")
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_task_detail(tid):
        enforce_task_portal()
        rows = h.q("SELECT t.*,u.full_name assignee_name,u.username assignee_username,u.role assignee_role FROM tasks t JOIN users u ON u.id=t.assigned_to WHERE t.id=?", (tid,))
        if not rows:
            abort(404)
        manager_view = request.path.startswith("/management/")
        return render_template("admin_task_detail.html", t=with_details(rows)[0],
                               employees=assignees("employee"), faculty=assignees("faculty"),
                               manager_view=manager_view)

    @app.route("/management/tasks/<int:tid>/files", methods=["POST"], endpoint="management_task_add_files")
    @app.route("/admin/tasks/<int:tid>/files", methods=["POST"])
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_task_add_files(tid):
        enforce_task_portal()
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
        return redirect(task_detail_url(tid))

    @app.route("/management/tasks/<int:tid>/edit", methods=["GET", "POST"])
    @h.role_required("hr", "ceo", "chairman")
    def management_task_edit(tid):
        task = h.q1("""SELECT t.*,u.full_name assignee_name,u.username assignee_username,u.role assignee_role
                       FROM tasks t JOIN users u ON u.id=t.assigned_to WHERE t.id=?""", (tid,))
        if not task:
            abort(404)
        if request.method == "POST":
            title, desc = h.clean("title", 150), h.clean("description", 4000)
            instr, priority = h.clean("instructions", 4000), h.clean("priority", 10)
            assigned, deadline = h.clean("assigned_date", 10), h.clean("deadline", 10)
            assignee_id = request.form.get("assigned_to", type=int)
            assignee = h.q1("""SELECT id,full_name,role FROM users
                               WHERE id=? AND role IN ('employee','faculty') AND active=1""", (assignee_id,)) if assignee_id else None
            if not title or not desc or not assignee:
                flash("Title, description and an active employee or faculty assignee are required.", "err")
            elif priority not in PRIORITIES or not (_valid_date(assigned) and _valid_date(deadline)) or deadline < assigned:
                flash("Choose a valid priority, assigned date and deadline.", "err")
            elif assignee_id != task["assigned_to"] and task["status"] == "Completed":
                flash("Completed assignments cannot be reassigned. Create a new assignment instead.", "err")
            else:
                changed_assignee = assignee_id != task["assigned_to"]
                h.db().execute(
                    """UPDATE tasks SET title=?,description=?,instructions=?,priority=?,assigned_to=?,assigned_date=?,deadline=?,
                       status=CASE WHEN ? THEN 'Assigned' ELSE status END,
                       progress=CASE WHEN ? THEN 0 ELSE progress END,
                       rejection_reason=CASE WHEN ? THEN '' ELSE rejection_reason END,
                       accepted_at=CASE WHEN ? THEN NULL ELSE accepted_at END,
                       rejected_at=CASE WHEN ? THEN NULL ELSE rejected_at END,
                       completed_at=CASE WHEN ? THEN NULL ELSE completed_at END,
                       updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (title, desc, instr, priority, assignee_id, assigned, deadline,
                     changed_assignee, changed_assignee, changed_assignee, changed_assignee,
                     changed_assignee, changed_assignee, tid))
                log(tid, "Reassigned" if changed_assignee else "Details edited", task["status"],
                    "Assigned" if changed_assignee else task["status"],
                    0 if changed_assignee else task["progress"],
                    f"Updated by Management. Assignee: {assignee['full_name']} ({assignee['role']}).")
                h.db().commit()
                h.audit("TASK EDITED", f"#{tid} {title}")
                flash("Assignment updated.", "ok")
                return redirect(url_for("management_task_detail", tid=tid))
        d = request.form if request.method == "POST" else task
        return render_template("admin_task_form.html", t=task, d=d,
                               employees=assignees("employee"), faculty=assignees("faculty"),
                               priorities=PRIORITIES, management_view=True)

    @app.route("/management/tasks/<int:tid>/reassign", methods=["POST"], endpoint="management_task_reassign")
    @app.route("/admin/tasks/<int:tid>/reassign", methods=["POST"])
    @h.role_required("admin", "hr", "ceo", "chairman")
    def admin_task_reassign(tid):
        enforce_task_portal()
        t = h.q1("SELECT * FROM tasks WHERE id=?", (tid,))
        if not t:
            abort(404)
        eid = request.form.get("assigned_to", type=int)
        assignee = h.q1("SELECT id,full_name,role FROM users WHERE id=? AND role IN ('employee','faculty') AND active=1",
                        (eid,)) if eid else None
        deadline = h.clean("deadline", 10) or t["deadline"]
        if not assignee or not _valid_date(deadline) or deadline < t["assigned_date"]:
            flash("Choose an active employee or faculty member and a valid deadline.", "err")
        elif t["status"] not in ("Rejected", "Assigned"):
            flash("Only tasks that are still waiting for a response, or were rejected, can be reassigned.", "err")
        else:
            cur = h.db().execute("""UPDATE tasks SET assigned_to=?, deadline=?, status='Assigned', progress=0, rejection_reason='',
                                    rejected_at=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN('Rejected','Assigned')""",
                                 (assignee["id"], deadline, tid))
            if cur.rowcount == 1:
                log(tid, "Reassigned", t["status"], "Assigned", 0,
                    f"Assigned to {assignee['full_name']} ({assignee['role']}). " + h.clean("note", 300))
                h.db().commit()
                h.audit("TASK REASSIGNED", f"#{tid} -> {assignee['role']} {assignee['id']}")
                flash("Task reassigned and reset to 'Assigned'.", "ok")
            else:
                h.db().rollback()
                flash("The task changed while you were editing. Reload and try again.", "warn")
        return redirect(task_detail_url(tid))

    # ------------------------------------------------------------ Employees and faculty (own assignments only)
    @app.route("/employee/tasks")
    @h.role_required("employee")
    def employee_tasks():
        return staff_tasks()

    @app.route("/faculty/tasks")
    @h.role_required("faculty")
    def faculty_tasks():
        return staff_tasks()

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
        return redirect(own_tasks_url() + f"#task-{tid}")

    @app.route("/faculty/tasks/<int:tid>/accept", methods=["POST"], endpoint="faculty_task_accept")
    @app.route("/employee/tasks/<int:tid>/accept", methods=["POST"])
    @h.role_required("employee", "faculty")
    def employee_task_accept(tid):
        return transition(tid, ("Assigned",), "status='Accepted', accepted_at=CURRENT_TIMESTAMP", (), "Accepted", "Accepted", 0,
                          "Task accepted.", "Task accepted. You can now update its progress.")

    @app.route("/faculty/tasks/<int:tid>/reject", methods=["POST"], endpoint="faculty_task_reject")
    @app.route("/employee/tasks/<int:tid>/reject", methods=["POST"])
    @h.role_required("employee", "faculty")
    def employee_task_reject(tid):
        reason = h.clean("reason", 500)
        return transition(tid, ("Assigned",), "status='Rejected', rejected_at=CURRENT_TIMESTAMP, rejection_reason=?", (reason,),
                          "Rejected", "Rejected", 0, reason or "No reason given.", "Task rejected. Management has been notified.")

    @app.route("/faculty/tasks/<int:tid>/progress", methods=["POST"], endpoint="faculty_task_progress")
    @app.route("/employee/tasks/<int:tid>/progress", methods=["POST"])
    @h.role_required("employee", "faculty")
    def employee_task_progress(tid):
        t = own_task(tid)
        pct = request.form.get("progress", type=int)
        note = h.clean("note", 500)
        if pct is None or not 0 <= pct <= 99:
            flash("Enter progress between 0 and 99 per cent (use 'Mark completed' when the work is finished).", "err")
            return redirect(own_tasks_url() + f"#task-{tid}")
        return transition(tid, ("Accepted", "In Progress"), "status=?, progress=?",
                          ("In Progress" if (pct > 0 or t["status"] == "In Progress") else "Accepted", pct),
                          "Progress updated", "In Progress" if (pct > 0 or t["status"] == "In Progress") else "Accepted", pct,
                          note, "Progress updated.")

    @app.route("/faculty/tasks/<int:tid>/complete", methods=["POST"], endpoint="faculty_task_complete")
    @app.route("/employee/tasks/<int:tid>/complete", methods=["POST"])
    @h.role_required("employee", "faculty")
    def employee_task_complete(tid):
        return transition(tid, ("Accepted", "In Progress"), "status='Completed', progress=100, completed_at=CURRENT_TIMESTAMP", (),
                          "Completed", "Completed", 100, h.clean("note", 500), "Task marked as completed.")
