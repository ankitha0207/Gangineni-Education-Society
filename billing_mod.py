"""Admin-only admission-fee limits + Admission Bills & Receipts (upload by employees, verification by Admin)."""
import os
from flask import render_template, request, redirect, url_for, flash, g, abort
import fees
from uploads import read_documents, write_documents, send_document

DOC_TYPES = ("Admission fee bill", "Payment receipt", "Supporting document")
VERIFICATION = ("Pending", "Verified", "Rejected")


def register(app, h):
    folder = os.path.join(h.INST, "uploads", "payments")

    def label():
        return f'{g.user["full_name"]} ({g.user["role"]})'

    def event(doc_id, action, note=""):
        h.db().execute("INSERT INTO payment_doc_events(doc_id,actor_id,actor_label,action,note) VALUES(?,?,?,?,?)",
                       (doc_id, g.user["id"], label(), action, note))

    # ------------------------------------------------------------ fee limits (ADMIN ONLY - no other role can read or change them)
    @app.route("/admin/fee-limits", methods=["GET", "POST"])
    @h.role_required("admin")
    def admin_fee_limits():
        if request.method == "POST":
            lo, e1 = fees.parse_amount(request.form.get("min_fee", ""))
            hi, e2 = fees.parse_amount(request.form.get("max_fee", ""))
            if e1 or e2:
                flash("Minimum fee: " + e1 if e1 else "Maximum fee: " + e2, "err")
            elif lo > hi:
                flash("The minimum fee cannot be greater than the maximum fee.", "err")
            else:
                for k, v in (("fee_min_paise", lo), ("fee_max_paise", hi)):
                    h.db().execute("""INSERT INTO app_settings(key,value,updated_by) VALUES(?,?,?)
                                      ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_by=excluded.updated_by,
                                      updated_at=CURRENT_TIMESTAMP""", (k, str(v), g.user["id"]))
                h.db().commit()
                h.audit("FEE LIMITS UPDATED", f"min {fees.inr(lo)} / max {fees.inr(hi)}")
                flash("Admission fee limits saved. They apply to every new registration from now on.", "ok")
                return redirect(url_for("admin_fee_limits"))
        lim = fees.get_limits(h.db())
        meta = h.q1("""SELECT s.updated_at, u.full_name FROM app_settings s LEFT JOIN users u ON u.id=s.updated_by
                       WHERE s.key='fee_max_paise'""")
        return render_template("admin_fee_limits.html", lim=lim, meta=meta, d=request.form if request.method == "POST" else {})

    # ------------------------------------------------------------ employee: upload bills / receipts for a registered student
    def own_registration(aid):
        a = h.q1("SELECT * FROM admission_requests WHERE id=? AND created_by=?", (aid, g.user["id"]))
        if not a:
            abort(404)
        return a

    @app.route("/employee/admissions/<int:aid>/payments", methods=["POST"])
    @h.role_required("employee")
    @h.needs_perm("admissions")
    def employee_payment_upload(aid):
        a = own_registration(aid)
        kind = h.clean("doc_type", 30)
        ref = h.clean("reference", 120)
        amount, err = None, None
        if not a["reg_code"]:
            err = "Bills and receipts can only be added to a student who has a registration code."
        elif kind not in DOC_TYPES:
            err = "Choose the document type."
        if not err and request.form.get("amount", "").strip():
            amount, err = fees.parse_amount(request.form.get("amount"))
        files, ferr = (None, None)
        if not err:
            files, ferr = read_documents(request.files.getlist("files"), 5, "payment document")
            err = ferr or (None if files else "Choose at least one PDF, JPG or PNG file.")
        if err:
            flash(err, "err")
        else:
            write_documents(files, folder)
            for stored, orig, _d, _k in files:
                cur = h.db().execute(
                    """INSERT INTO payment_docs(admission_id,reg_code,doc_type,amount_paise,reference,stored_name,original_name,uploaded_by)
                       VALUES(?,?,?,?,?,?,?,?)""", (aid, a["reg_code"], kind, amount, ref, stored, orig, g.user["id"]))
                event(cur.lastrowid, "Uploaded", f"{kind}: {orig}")
            h.db().commit()
            h.audit("PAYMENT DOCUMENT UPLOADED", f"{a['reg_code']}: {len(files)} x {kind}")
            flash(f"{len(files)} file(s) saved against registration code {a['reg_code']}.", "ok")
        return redirect(url_for("employee_admissions") + f"#reg-{aid}")

    @app.route("/admissions/<int:aid>/payments/<int:pid>")
    @h.role_required("employee", "admin")
    def payment_document(aid, pid):
        d = h.q1("""SELECT p.*, a.created_by FROM payment_docs p JOIN admission_requests a ON a.id=p.admission_id
                    WHERE p.id=? AND a.id=?""", (pid, aid))
        if not d:
            abort(404)
        if g.user["role"] == "employee" and (d["created_by"] != g.user["id"] or not g.perms.get("admissions")):
            h.audit("ACCESS DENIED", f"payment document {pid}")
            abort(403)
        h.audit("PAYMENT DOCUMENT VIEWED", f"{d['reg_code']} #{pid}")
        return send_document(folder, d["stored_name"], d["original_name"])

    # ------------------------------------------------------------ admin: every bill / receipt, search, verification, history
    @app.route("/admin/bills")
    @h.role_required("admin")
    def admin_bills():
        qtext = request.args.get("q", "").strip()[:60]
        ver = request.args.get("status", "")
        typ = request.args.get("type", "")
        where, args = [], []
        if qtext:
            like = "%" + qtext.replace("\\", "").replace("%", "").replace("_", "") + "%"
            where.append("(a.student_name LIKE ? OR p.reg_code LIKE ?)"); args += [like, like]
        if ver in VERIFICATION:
            where.append("p.verification=?"); args.append(ver)
        if typ in DOC_TYPES:
            where.append("p.doc_type=?"); args.append(typ)
        rows = h.q("""SELECT p.*, a.student_name, a.course, e.full_name employee_name, v.full_name verifier_name
                      FROM payment_docs p JOIN admission_requests a ON a.id=p.admission_id
                      LEFT JOIN users e ON e.id=p.uploaded_by LEFT JOIN users v ON v.id=p.verified_by"""
                   + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY p.id DESC LIMIT 300", args)
        pending = h.q1("SELECT COUNT(*) c FROM payment_docs WHERE verification='Pending'")["c"]
        return render_template("admin_bills.html", rows=rows, q=qtext, ver=ver, typ=typ, types=DOC_TYPES,
                               vstat=VERIFICATION, pending=pending)

    @app.route("/admin/bills/student/<int:aid>")
    @h.role_required("admin")
    def admin_bills_student(aid):
        a = h.q1("""SELECT a.*, u.full_name employee_name FROM admission_requests a JOIN users u ON u.id=a.created_by WHERE a.id=?""", (aid,))
        if not a:
            abort(404)
        docs = [dict(d, events=h.q("SELECT * FROM payment_doc_events WHERE doc_id=? ORDER BY id", (d["id"],)))
                for d in h.q("""SELECT p.*, e.full_name employee_name, v.full_name verifier_name FROM payment_docs p
                                LEFT JOIN users e ON e.id=p.uploaded_by LEFT JOIN users v ON v.id=p.verified_by
                                WHERE p.admission_id=? ORDER BY p.id""", (aid,))]
        verified_total = sum(d["amount_paise"] or 0 for d in docs if d["doc_type"] == "Payment receipt" and d["verification"] == "Verified")
        return render_template("admin_bills_student.html", a=a, docs=docs, verified_total=verified_total)

    @app.route("/admin/bills/<int:pid>/verify", methods=["POST"])
    @h.role_required("admin")
    def admin_bill_verify(pid):
        d = h.q1("SELECT * FROM payment_docs WHERE id=?", (pid,))
        if not d:
            abort(404)
        decision, note = request.form.get("decision", ""), h.clean("note", 300)
        back = request.form.get("back", "")
        dest = url_for("admin_bills_student", aid=d["admission_id"]) if back == "student" else url_for("admin_bills")
        if decision not in ("Verified", "Rejected"):
            abort(400)
        if decision == "Rejected" and len(note) < 3:
            flash("Please enter a reason for rejecting this document.", "err")
        else:
            h.db().execute("""UPDATE payment_docs SET verification=?, verified_by=?, verified_at=CURRENT_TIMESTAMP, verify_note=? WHERE id=?""",
                           (decision, g.user["id"], note, pid))
            event(pid, decision, note)
            h.db().commit()
            h.audit("PAYMENT DOCUMENT " + decision.upper(), f"{d['reg_code']} #{pid}")
            flash(f"Document {decision.lower()}.", "ok")
        return redirect(dest)
