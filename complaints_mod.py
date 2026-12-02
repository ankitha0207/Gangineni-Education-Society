"""Complaint management with escalation: HR Mam -> CEO Mam -> Chairman Sir (Admin can oversee everything)."""
import os
from flask import render_template, request, redirect, url_for, flash, g, abort
from uploads import save_photo, send_photo

SUBMITTERS = ("student", "faculty", "employee", "receptionist")
HANDLERS = ("hr", "ceo", "chairman")
OPEN = ("Pending", "In Review", "Escalated")
CLOSED = ("Resolved", "Rejected")
ACTIONS = ("respond", "resolve", "reject", "escalate")


def register(app, h):
    photo_dir = os.path.join(h.INST, "uploads", "complaints")

    def who():
        return f'{h.ROLE_LABEL[g.user["role"]]} ({g.user["full_name"]})'

    def log(cid, action, frm, to, note):
        h.run("INSERT INTO complaint_history(complaint_id,actor_id,actor_label,action,from_level,to_level,note) VALUES(?,?,?,?,?,?,?)",
              (cid, g.user["id"], who(), action, frm, to, note))

    def histories(ids):
        out = {i: [] for i in ids}
        if ids:
            for r in h.q(f"SELECT * FROM complaint_history WHERE complaint_id IN ({','.join('?' * len(ids))}) ORDER BY id", list(ids)):
                out[r["complaint_id"]].append(r)
        return out

    @app.route("/complaints", methods=["GET", "POST"])
    @h.login_required
    def complaints():
        role = g.user["role"]
        if request.method == "POST":
            if role not in SUBMITTERS:
                abort(403)
            cat, desc = h.clean("category", 40), h.clean("description", 3000)
            if cat not in h.COMPLAINT_CATEGORIES or len(desc) < 10:
                flash("Choose a category and describe the issue (at least 10 characters).", "err")
            else:
                photo, err = save_photo(request.files.get("photo"), photo_dir, required=False)
                if err:
                    flash(err, "err")
                    photo = None
                else:
                    try:
                        c = h.run("INSERT INTO complaints(user_id,category,description,photo,level) VALUES(?,?,?,?,1)",
                                  (g.user["id"], cat, desc, photo or ""))
                    except Exception:
                        if photo:
                            try:
                                os.remove(os.path.join(photo_dir, photo))
                            except FileNotFoundError:
                                pass
                        raise
                    log(c.lastrowid, "Submitted", None, 1, "")
                    h.audit("COMPLAINT SUBMITTED", f"#{c.lastrowid} {cat}")
                    flash("Your complaint has been submitted to HR Mam. You can follow its progress here.", "ok")
                    return redirect(url_for("complaints"))
        if role in SUBMITTERS:
            rows = h.q("SELECT * FROM complaints WHERE user_id=? ORDER BY id DESC", (g.user["id"],))
            return render_template("complaints.html", rows=rows, cats=h.COMPLAINT_CATEGORIES,
                                   hist=histories([r["id"] for r in rows]), LEVEL_NAME=h.LEVEL_NAME)
        # ---- handlers (HR / CEO / Chairman) and Admin
        base = """SELECT c.*, u.full_name, u.username, u.role AS urole FROM complaints c JOIN users u ON u.id=c.user_id"""
        view = request.args.get("view", "inbox")
        if role == "admin":
            lvl = request.args.get("level", type=int)
            st = request.args.get("status", "")
            where, args = [], []
            if st in OPEN + CLOSED:
                where.append("c.status=?"); args.append(st)
            if lvl in (1, 2, 3):
                where.append("c.level=?"); args.append(lvl)
            rows = h.q(base + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY c.id DESC", args)
            return render_template("complaints_manage.html", rows=rows, hist=histories([r["id"] for r in rows]),
                                   view="admin", st=st, lvl=lvl, LEVEL_NAME=h.LEVEL_NAME, my_level=None, OPEN=OPEN)
        me = h.LEVEL_OF_ROLE[role]
        if view == "escalated":
            rows = h.q(base + " WHERE c.level>? AND c.status IN ('Pending','In Review','Escalated') ORDER BY c.id DESC", (me,))
        elif view == "closed":
            rows = h.q(base + " WHERE c.status IN ('Resolved','Rejected') AND c.id IN "
                       "(SELECT complaint_id FROM complaint_history WHERE actor_id=?) ORDER BY c.id DESC", (g.user["id"],))
        else:
            view = "inbox"
            rows = h.q(base + " WHERE c.level=? AND c.status IN ('Pending','In Review','Escalated') ORDER BY c.id", (me,))
        return render_template("complaints_manage.html", rows=rows, hist=histories([r["id"] for r in rows]),
                               view=view, st="", lvl=None, LEVEL_NAME=h.LEVEL_NAME, my_level=me, OPEN=OPEN)

    @app.route("/complaints/<int:cid>/photo")
    @h.login_required
    def complaint_photo(cid):
        complaint = h.q1("SELECT * FROM complaints WHERE id=?", (cid,))
        if not complaint:
            abort(404)
        role = g.user["role"]
        allowed = role == "admin" or (
            role in SUBMITTERS and complaint["user_id"] == g.user["id"])
        if role in HANDLERS:
            allowed = complaint["level"] >= h.LEVEL_OF_ROLE[role] or bool(
                h.q1("SELECT 1 FROM complaint_history WHERE complaint_id=? AND actor_id=?",
                     (cid, g.user["id"])))
        if not allowed:
            h.audit("ACCESS DENIED", f"complaint photo #{cid}")
            abort(404)
        return send_photo(photo_dir, complaint["photo"])

    @app.route("/complaints/<int:cid>/action", methods=["POST"])
    @h.role_required("hr", "ceo", "chairman", "admin")
    def complaint_action(cid):
        c = h.q1("SELECT * FROM complaints WHERE id=?", (cid,))
        if not c:
            abort(404)
        role = g.user["role"]
        if role != "admin" and h.LEVEL_OF_ROLE[role] != c["level"]:
            h.audit("ACCESS DENIED", f"complaint #{cid} is not at this authority's level")
            abort(403)
        if c["status"] not in OPEN:
            flash("This complaint is already closed.", "warn")
            return redirect(url_for("complaints"))
        action, note = request.form.get("action", ""), h.clean("note", 3000)
        if action not in ACTIONS:
            abort(400)
        lvl = c["level"]
        if action != "escalate" and len(note) < 3:
            flash("Please write a short note or response.", "err")
            return redirect(url_for("complaints"))
        if action == "respond":
            h.run("UPDATE complaints SET status='In Review', response=?, responded_at=CURRENT_TIMESTAMP WHERE id=?", (note, cid))
            log(cid, "Responded", lvl, lvl, note)
        elif action == "resolve":
            h.run("UPDATE complaints SET status='Resolved', response=?, responded_at=CURRENT_TIMESTAMP, resolved_at=CURRENT_TIMESTAMP WHERE id=?", (note, cid))
            log(cid, "Resolved", lvl, lvl, note)
        elif action == "reject":
            h.run("UPDATE complaints SET status='Rejected', response=?, responded_at=CURRENT_TIMESTAMP, resolved_at=CURRENT_TIMESTAMP WHERE id=?", (note, cid))
            log(cid, "Closed (not actionable)", lvl, lvl, note)
        else:
            if lvl >= 3:
                flash("This complaint is already with the Chairman, the highest authority.", "warn")
                return redirect(url_for("complaints"))
            h.run("UPDATE complaints SET status='Escalated', level=? WHERE id=?", (lvl + 1, cid))
            log(cid, "Escalated", lvl, lvl + 1, note)
            flash(f"Complaint #{cid} escalated to {h.LEVEL_NAME[lvl + 1]}.", "ok")
            h.audit("COMPLAINT ESCALATED", f"#{cid} {h.LEVEL_NAME[lvl]} -> {h.LEVEL_NAME[lvl + 1]}")
            return redirect(url_for("complaints"))
        h.audit("COMPLAINT " + action.upper(), f"#{cid}")
        flash(f"Complaint #{cid} updated.", "ok")
        return redirect(url_for("complaints"))

    def management_dashboard():
        role = g.user["role"]
        me = h.LEVEL_OF_ROLE[role]
        inbox = h.q("""SELECT c.*, u.full_name, u.role AS urole FROM complaints c JOIN users u ON u.id=c.user_id
                       WHERE c.level=? AND c.status IN ('Pending','In Review','Escalated') ORDER BY c.id LIMIT 6""", (me,))
        stats = dict(
            inbox=h.q1("SELECT COUNT(*) c FROM complaints WHERE level=? AND status IN ('Pending','In Review','Escalated')", (me,))["c"],
            higher=h.q1("SELECT COUNT(*) c FROM complaints WHERE level>? AND status IN ('Pending','In Review','Escalated')", (me,))["c"],
            closed=h.q1("SELECT COUNT(DISTINCT complaint_id) c FROM complaint_history h JOIN complaints c ON c.id=h.complaint_id "
                        "WHERE h.actor_id=? AND c.status IN ('Resolved','Rejected')", (g.user["id"],))["c"],
            total=h.q1("SELECT COUNT(*) c FROM complaints")["c"])
        return render_template("dash_management.html", inbox=inbox, stats=stats, me_level=me, LEVEL_NAME=h.LEVEL_NAME,
                               notices=h.q("SELECT * FROM notices ORDER BY id DESC LIMIT 4"))
    for r in HANDLERS:
        h.DASHBOARDS[r] = management_dashboard
