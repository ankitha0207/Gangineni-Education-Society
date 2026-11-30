"""Visitor management: receptionist registers a visitor (photo + OTP), Admin approves, then entry/exit are recorded."""
import csv, hmac, hashlib, io, os, re, secrets, time
from flask import render_template, request, redirect, url_for, flash, g, abort, session, Response
import sms
from uploads import save_photo, send_photo

OTP_MINUTES, MAX_ATTEMPTS, MAX_SENDS = 5, 5, 3
STATUSES = ("OTP Pending", "Awaiting Approval", "Approved", "Rejected", "Checked In", "Checked Out", "Cancelled")


def clean_mobile(raw):
    d = re.sub(r"[\s\-()]", "", raw or "")
    d = re.sub(r"^(\+91|91|0)(?=\d{10}$)", "", d)
    return d if re.fullmatch(r"[6-9]\d{9}", d) else None


def register(app, h):
    photo_dir = os.path.join(h.INST, "uploads", "visitors")

    def otp_hash(vid, otp):
        return hmac.new(h.SECRET.encode(), f"visitor:{vid}:{otp}".encode(), hashlib.sha256).hexdigest()

    def send_otp(v):
        """Create a new 6-digit OTP, store only its hash, text it to the visitor's mobile."""
        otp = f"{secrets.randbelow(10**6):06d}"
        ok, err = sms.send_sms(v["mobile"], f"GES visitor OTP: {otp}. Valid for {OTP_MINUTES} minutes. Do not share it.", h.INST)
        if not ok:
            return False, err
        h.run("UPDATE visitors SET otp_hash=?, otp_expires=?, otp_attempts=0, otp_sends=otp_sends+1 WHERE id=?",
              (otp_hash(v["id"], otp), time.time() + OTP_MINUTES * 60, v["id"]))
        if sms.demo_mode():
            session["demo_otp"] = {"id": v["id"], "otp": otp}
        return True, None

    def get_visitor(vid):
        v = h.q1("SELECT * FROM visitors WHERE id=?", (vid,))
        if not v:
            abort(404)
        return v

    # ------------------------------------------------------------ receptionist
    def reception_dashboard():
        day = h.today_ist().isoformat()
        cols = {s: h.q("SELECT * FROM visitors WHERE status=? ORDER BY id DESC", (s,))
                for s in ("OTP Pending", "Awaiting Approval", "Approved", "Checked In")}
        done = h.q("""SELECT * FROM visitors WHERE status IN ('Checked Out','Rejected','Cancelled')
                      AND date(created_at,'+5 hours','+30 minutes')=? ORDER BY id DESC""", (day,))
        return render_template("dash_receptionist.html", cols=cols, done=done)
    h.DASHBOARDS["receptionist"] = reception_dashboard

    @app.route("/reception/new", methods=["GET", "POST"])
    @h.role_required("receptionist")
    def visitor_new():
        d = {}
        if request.method == "POST":
            d = {k: h.clean(k, 150) for k in ("name", "mobile", "meet_person", "purpose")}
            mobile = clean_mobile(d["mobile"])
            if not (d["name"] and d["meet_person"] and d["purpose"]):
                flash("Visitor name, person to meet and purpose of visit are required.", "err")
            elif not mobile:
                flash("Enter a valid 10-digit Indian mobile number.", "err")
            else:
                photo, err = save_photo(request.files.get("photo"), photo_dir)
                if err:
                    flash(err, "err")
                else:
                    vid = h.run("INSERT INTO visitors(name,mobile,meet_person,purpose,photo,created_by) VALUES(?,?,?,?,?,?)",
                                (d["name"], mobile, d["meet_person"], d["purpose"], photo, g.user["id"])).lastrowid
                    ok, e2 = send_otp(h.q1("SELECT * FROM visitors WHERE id=?", (vid,)))
                    h.audit("VISITOR REGISTERED", f"#{vid} {d['name']} to meet {d['meet_person']}")
                    flash("Visitor registered. An OTP has been sent to the visitor's mobile." if ok else
                          f"Visitor registered, but the OTP could not be sent: {e2} Use Resend OTP.", "ok" if ok else "warn")
                    return redirect(url_for("visitor_detail", vid=vid))
        staff = [r[0] for r in h.q("""SELECT full_name FROM users WHERE active=1 AND role IN ('faculty','employee','hr','ceo','chairman','admin')
                                       ORDER BY full_name""")]
        return render_template("visitor_new.html", d=d, staff=staff)

    @app.route("/reception/visitor/<int:vid>")
    @h.role_required("receptionist", "admin")
    def visitor_detail(vid):
        v = get_visitor(vid)
        demo = session.get("demo_otp") if sms.demo_mode() else None
        if demo and demo["id"] != vid:
            demo = None
        by = h.q1("SELECT full_name FROM users WHERE id=?", (v["decided_by"],)) if v["decided_by"] else None
        return render_template("visitor_detail.html", v=v, demo=demo, decided_by=by["full_name"] if by else None,
                               minutes=OTP_MINUTES, remaining=max(0, int((v["otp_expires"] or 0) - time.time())))

    @app.route("/visitors/<int:vid>/photo")
    @h.role_required("receptionist", "admin")
    def visitor_photo(vid):
        return send_photo(photo_dir, get_visitor(vid)["photo"])

    @app.route("/reception/visitor/<int:vid>/verify", methods=["POST"])
    @h.role_required("receptionist")
    def visitor_verify(vid):
        v = get_visitor(vid)
        if v["status"] != "OTP Pending":
            flash("This visitor is not waiting for OTP verification.", "warn")
            return redirect(url_for("visitor_detail", vid=vid))
        otp = re.sub(r"\D", "", request.form.get("otp", ""))[:6]
        if not v["otp_hash"] or time.time() > (v["otp_expires"] or 0):
            flash("The OTP has expired. Please resend a new OTP.", "err")
        elif v["otp_attempts"] >= MAX_ATTEMPTS:
            flash("Too many wrong attempts. Please resend a new OTP.", "err")
        elif len(otp) == 6 and hmac.compare_digest(v["otp_hash"], otp_hash(vid, otp)):
            h.run("UPDATE visitors SET status='Awaiting Approval', verified_at=CURRENT_TIMESTAMP, otp_hash=NULL, otp_expires=NULL WHERE id=?", (vid,))
            session.pop("demo_otp", None)
            h.audit("VISITOR OTP VERIFIED", f"#{vid} {v['name']} - sent to Admin for approval")
            flash("OTP verified. The request has been sent to the Admin for approval.", "ok")
        else:
            h.run("UPDATE visitors SET otp_attempts=otp_attempts+1 WHERE id=?", (vid,))
            h.audit("VISITOR OTP WRONG", f"#{vid}")
            flash("Incorrect OTP. Please check and try again.", "err")
        return redirect(url_for("visitor_detail", vid=vid))

    @app.route("/reception/visitor/<int:vid>/resend", methods=["POST"])
    @h.role_required("receptionist")
    def visitor_resend(vid):
        v = get_visitor(vid)
        if v["status"] != "OTP Pending":
            abort(400)
        if v["otp_sends"] >= MAX_SENDS:
            flash("The OTP has already been sent 3 times. Please cancel this request and register the visitor again.", "err")
        else:
            ok, err = send_otp(v)
            flash("A new OTP has been sent." if ok else err, "ok" if ok else "err")
        return redirect(url_for("visitor_detail", vid=vid))

    def move(vid, allowed_from, new_status, col, flash_msg, action):
        v = get_visitor(vid)
        if v["status"] not in allowed_from:                      # entry is only possible after Admin approval
            h.audit("ACCESS DENIED", f"visitor #{vid}: cannot go from {v['status']} to {new_status}")
            flash(f"Not allowed: this visitor is '{v['status']}'.", "err")
        else:
            h.run(f"UPDATE visitors SET status=?{', ' + col + '=CURRENT_TIMESTAMP' if col else ''} WHERE id=?", (new_status, vid))
            h.audit(action, f"#{vid} {v['name']}")
            flash(flash_msg, "ok")
        return redirect(url_for("visitor_detail", vid=vid))

    @app.route("/reception/visitor/<int:vid>/checkin", methods=["POST"])
    @h.role_required("receptionist")
    def visitor_checkin(vid):
        return move(vid, ("Approved",), "Checked In", "checkin_at", "Entry recorded. The visitor may enter.", "VISITOR CHECK-IN")

    @app.route("/reception/visitor/<int:vid>/checkout", methods=["POST"])
    @h.role_required("receptionist")
    def visitor_checkout(vid):
        return move(vid, ("Checked In",), "Checked Out", "checkout_at", "Exit recorded.", "VISITOR CHECK-OUT")

    @app.route("/reception/visitor/<int:vid>/cancel", methods=["POST"])
    @h.role_required("receptionist")
    def visitor_cancel(vid):
        return move(vid, ("OTP Pending", "Awaiting Approval", "Approved"), "Cancelled", None, "Visitor request cancelled.", "VISITOR CANCELLED")

    def filtered(args):
        where, a = [], []
        day = args.get("date", "")
        if day:
            where.append("date(created_at,'+5 hours','+30 minutes')=?"); a.append(day)
        st = args.get("status", "")
        if st in STATUSES:
            where.append("status=?"); a.append(st)
        s = args.get("q", "").strip()[:60]
        if s:
            like = "%" + s.replace("%", "").replace("_", "") + "%"
            where.append("(name LIKE ? OR mobile LIKE ? OR meet_person LIKE ?)"); a += [like] * 3
        return h.q("SELECT * FROM visitors" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT 500", a)

    @app.route("/reception/records")
    @h.role_required("receptionist")
    def visitor_records():
        rows = filtered(request.args)
        return render_template("visitor_records.html", rows=rows, statuses=STATUSES, f=request.args, admin=False)

    # ------------------------------------------------------------ admin approval + records
    @app.route("/admin/visitors")
    @h.role_required("admin")
    def admin_visitors():
        waiting = h.q("SELECT * FROM visitors WHERE status='Awaiting Approval' ORDER BY id")
        rows = filtered(request.args) if request.args else h.q("SELECT * FROM visitors ORDER BY id DESC LIMIT 100")
        return render_template("visitor_records.html", rows=rows, statuses=STATUSES, f=request.args, admin=True, waiting=waiting)

    @app.route("/admin/visitors/<int:vid>/decision", methods=["POST"])
    @h.role_required("admin")
    def visitor_decision(vid):
        v = get_visitor(vid)
        decision, note = request.form.get("decision", ""), h.clean("note", 300)
        if v["status"] != "Awaiting Approval" or decision not in ("approve", "reject"):
            flash("This request is not waiting for approval.", "warn")
        elif decision == "reject" and len(note) < 3:
            flash("Please enter a reason for rejecting the visitor.", "err")
        else:
            new = "Approved" if decision == "approve" else "Rejected"
            h.run("UPDATE visitors SET status=?, decided_by=?, decided_at=CURRENT_TIMESTAMP, decision_note=? WHERE id=?",
                  (new, g.user["id"], note, vid))
            h.audit("VISITOR " + new.upper(), f"#{vid} {v['name']} to meet {v['meet_person']}")
            flash(f"Visitor {v['name']} {new.lower()}.", "ok")
        return redirect(request.referrer or url_for("admin_visitors"))

    @app.route("/admin/visitors/export.csv")
    @h.role_required("admin")
    def visitors_export():
        def safe(x):                                           # stops spreadsheet formula injection
            x = "" if x is None else str(x)
            return "'" + x if x[:1] in ("=", "+", "-", "@") else x
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["ID", "Name", "Mobile", "Meeting", "Purpose", "Status", "Registered (UTC)", "Approved/Rejected (UTC)",
                    "Entry (UTC)", "Exit (UTC)", "Admin note"])
        for v in filtered(request.args):
            w.writerow([safe(x) for x in (v["id"], v["name"], v["mobile"], v["meet_person"], v["purpose"], v["status"],
                                          v["created_at"], v["decided_at"], v["checkin_at"], v["checkout_at"], v["decision_note"])])
        h.audit("VISITOR RECORDS EXPORTED")
        return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=ges-visitors.csv"})
