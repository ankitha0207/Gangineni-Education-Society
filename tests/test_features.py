"""Tests for: task assignment, admin-only fee limits, sequential registration codes, bills & receipts,
programme / year-wise classification.  Run:  python -m unittest tests.test_features"""
import io, os, shutil, sqlite3, sys, threading, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.test_upgrade import Base, PNG, FAKE_PNG, tok

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


class Features(Base):
    def setUp(self):
        super().setUp()
        for attr, group, user, pw in (("student", "student", "ges2401", "Student@123"), ("fac", "faculty", "faculty1", "Faculty@123"),
                                      ("emp", "employee", "employee1", "Employee@123"), ("emp2", "employee", "employee2", "Employee@123"),
                                      ("rec", "receptionist", "reception1", "Reception@123"), ("hr", "management", "hr1", "Manage@123"), ("ceo", "management", "ceo1", "Manage@123"),
                                      ("chair", "management", "chairman1", "Manage@123"),
                                      ("admin", "admin", "admin", "Admin@123")):
            setattr(self, attr, self.client(group, user, pw))
        self.emp_id = self.sql("SELECT id FROM users WHERE username='employee1'")[0][0]
        self.emp2_id = self.sql("SELECT id FROM users WHERE username='employee2'")[0][0]

    # ---- helpers
    def limits(self, lo="10000", hi="50000"):
        self.post(self.admin, "/admin/fee-limits", {"min_fee": lo, "max_fee": hi})

    def register(self, client=None, name="Student X", fee="20000", **extra):
        data = {"student_name": name, "phone": "9848012345", "course": "B.Sc. Agriculture",
                "admission_date": "2026-07-01", "admission_fee": fee, **extra}
        r = self.post(client or self.emp, "/employee/admissions", data, "/employee/admissions")
        return r.get_data(as_text=True)

    def codes(self):
        return [r[0] for r in self.sql("SELECT reg_code FROM admission_requests WHERE reg_code IS NOT NULL ORDER BY id")]

    # ================================================================ fee limits
    def test_fee_limits_are_admin_only(self):
        self.limits()
        for n in ("student", "fac", "emp", "emp2", "rec", "hr", "ceo", "chair"):
            c = getattr(self, n)
            self.assertEqual(c.get("/admin/fee-limits").status_code, 403, n)
            t = tok(c.get("/dashboard").get_data(as_text=True))
            self.assertEqual(c.post("/admin/fee-limits", data={"min_fee": "1", "max_fee": "2", "_csrf": t}).status_code, 403, n)
        self.assertEqual(self.admin.get("/admin/fee-limits").status_code, 200)
        self.assertEqual(self.sql("SELECT value FROM app_settings WHERE key='fee_min_paise'")[0][0], "1000000")   # employee POST changed nothing
        for n in ("emp", "emp2"):                       # the configuration is not shown anywhere an employee can look
            for url in ("/dashboard", "/employee/admissions", "/employee/students"):
                h = getattr(self, n).get(url).get_data(as_text=True)
                self.assertNotIn("10,000", h); self.assertNotIn("50,000", h); self.assertNotIn("fee limit", h.lower())

    def test_fee_limit_validation(self):
        for lo, hi in (("5000", "1000"), ("abc", "100"), ("-5", "100"), ("", "100"), ("10", "1e9")):
            self.post(self.admin, "/admin/fee-limits", {"min_fee": lo, "max_fee": hi})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM app_settings")[0][0], 0)
        self.limits("12000", "48000.50")
        self.limits("15000", "60000")                  # edit / update later
        self.assertEqual(self.sql("SELECT value FROM app_settings WHERE key='fee_max_paise'")[0][0], "6000000")
        self.assertIn("FEE LIMITS UPDATED", self.sql("SELECT group_concat(action) FROM audit_log")[0][0])

    # ================================================================ registration + codes
    def test_registration_blocked_until_limits_exist(self):
        h = self.register()
        self.assertIn("not been set by the Admin", h)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM admission_requests")[0][0], 0)

    def test_fee_validated_on_backend_and_no_code_for_invalid(self):
        self.limits("10000", "50000")
        for bad in ("9999.99", "50000.01", "0", "-20000", "abc", "", "1e5", "20000.123"):
            h = self.register(fee=bad, name="Bad " + bad)
            self.assertIn("no registration code was generated", h.lower(), bad)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM admission_requests")[0][0], 0)
        self.assertEqual(self.sql("SELECT last_no FROM reg_counter")[0][0], 0)             # nothing consumed by rejected attempts
        h = self.register(fee="5000")
        self.assertIn("₹10,000", h); self.assertIn("₹50,000", h)                            # clear message with the permitted range
        # boundaries are allowed, and the sequence starts at 001 with no gaps left by the failures above
        self.register(fee="10000", name="Low"); self.register(fee="50000", name="High"); self.register(fee="20000", name="Mid")
        self.assertEqual(self.codes(), ["26BSCAG001", "26BSCAG002", "26BSCAG003"])

    def test_sequence_format_and_permanence(self):
        self.limits()
        for i in range(1, 5):
            h = self.register(name=f"S{i}")
            self.assertIn(f"26BSCAG{i:03d}", h)
        self.assertEqual(self.codes(), ["26BSCAG001", "26BSCAG002", "26BSCAG003", "26BSCAG004"])
        # the code stays with the student through status changes, admin review and a later change of the fee limits
        self.post(self.emp, "/employee/admissions/2/status", {"status": "Application Submitted"}, "/employee/admissions")
        self.post(self.admin, "/admin/admissions/2/review", {"status": "Approved"}, "/admin/admissions")
        self.limits("1", "2")
        self.assertEqual(self.codes(), ["26BSCAG001", "26BSCAG002", "26BSCAG003", "26BSCAG004"])
        self.assertEqual(self.sql("SELECT reg_code FROM admission_requests WHERE id=2")[0][0], "26BSCAG002")
        # visible on the Employee Dashboard and the Admin Dashboard
        self.assertIn("26BSCAG004", self.emp.get("/dashboard").get_data(as_text=True))
        self.assertIn("26BSCAG004", self.admin.get("/dashboard").get_data(as_text=True))
        self.assertIn("26BSCAG003", self.admin.get("/admin/admissions").get_data(as_text=True))

    def test_codes_unique_under_simultaneous_registrations(self):
        self.limits()
        emps = [self.client("employee", "employee1", "Employee@123") for _ in range(8)]
        csrf = [tok(c.get("/employee/admissions").get_data(as_text=True)) for c in emps]
        out = []

        def go(i):
            r = emps[i].post("/employee/admissions", data={
                "student_name": f"Parallel {i}", "phone": "9848012345", "course": "MBA", "admission_date": "2026-07-01",
                "admission_fee": "20000", "_csrf": csrf[i]}, follow_redirects=True, content_type="multipart/form-data")
            out.append(r.status_code)
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(out, [200] * 8)
        self.assertEqual(sorted(self.codes()), [f"26BSCAG{i:03d}" for i in range(1, 9)])

    def test_database_refuses_duplicate_codes(self):
        self.limits(); self.register(name="A")
        con = sqlite3.connect(self.db_path)
        code = self.codes()[0]
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("""INSERT INTO admission_requests(created_by,student_name,phone,course,admission_date,reg_code)
                           VALUES(1,'dup','9848012345','x','2026-07-01',?)""", (code,))
        con.close()

    def test_batch_registration_sequences_and_settings_preserve_codes(self):
        self.limits()
        batch_2027 = self.sql("SELECT id FROM academic_batches WHERE start_year=2027")[0][0]
        batch_2028 = self.sql("SELECT id FROM academic_batches WHERE start_year=2028")[0][0]
        self.register(name="Cohort 2027 A", admission_date="2027-07-01", batch_id=str(batch_2027))
        self.register(name="Cohort 2027 B", admission_date="2027-07-01", batch_id=str(batch_2027))
        self.register(name="Cohort 2028 A", admission_date="2028-07-01", batch_id=str(batch_2028))
        self.assertEqual(self.codes(), ["27BSCAG001", "27BSCAG002", "28BSCAG001"])

        self.post(self.admin, "/admin/academic-years", {
            "action": "update", "batch_id": str(batch_2027), "start_year": "2027", "code_suffix": "AGRI"
        }, "/admin/academic-years")
        self.assertEqual(self.codes()[0], "27BSCAG001")
        self.register(name="Cohort 2027 C", admission_date="2027-07-01", batch_id=str(batch_2027))
        self.assertEqual(self.codes(), ["27BSCAG001", "27BSCAG002", "28BSCAG001", "27AGRI003"])
        page = self.admin.get(f"/admin/academic-years/{batch_2027}/students?q=Cohort+2027").get_data(as_text=True)
        self.assertIn("Cohort 2027 A", page)
        self.assertNotIn("Cohort 2028 A", page)
        report = self.admin.get(f"/admin/academic-years/{batch_2027}/report.csv?q=Cohort+2027")
        self.assertEqual(report.mimetype, "text/csv")
        self.assertIn(b"Cohort 2027 C", report.data)
        self.assertEqual(self.emp.get("/admin/academic-years").status_code, 403)

    def test_admin_batch_activation_controls_admissions(self):
        self.limits()
        self.post(self.admin, "/admin/academic-years", {
            "action": "create", "start_year": "2032", "code_suffix": "BSCAG"
        }, "/admin/academic-years")
        batch_id = self.sql("SELECT id FROM academic_batches WHERE start_year=2032")[0][0]
        self.post(self.admin, "/admin/academic-years", {
            "action": "toggle", "batch_id": str(batch_id)
        }, "/admin/academic-years")
        self.register(name="Inactive batch", admission_date="2032-07-01", batch_id=str(batch_id))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM admission_requests")[0][0], 0)
        self.post(self.admin, "/admin/academic-years", {
            "action": "toggle", "batch_id": str(batch_id)
        }, "/admin/academic-years")
        self.register(name="Active batch", admission_date="2032-07-01", batch_id=str(batch_id))
        self.assertEqual(self.codes(), ["32BSCAG001"])

    # ================================================================ bills & receipts
    def reg_one(self, name="Bill Student"):
        self.limits(); self.register(name=name)
        return self.sql("SELECT id FROM admission_requests ORDER BY id DESC LIMIT 1")[0][0]

    def upload(self, client, aid, data=None, content=PDF, fname="receipt.pdf"):
        return self.post(client, f"/employee/admissions/{aid}/payments",
                         dict({"doc_type": "Payment receipt", "amount": "10000", "reference": "RCPT-1"}, **(data or {})),
                         "/employee/admissions", files={"files": (io.BytesIO(content), fname)})

    def test_bills_and_receipts_flow(self):
        aid = self.reg_one()
        self.upload(self.emp, aid)
        self.upload(self.emp, aid, {"doc_type": "Admission fee bill", "amount": ""}, PNG, "bill.png")
        self.upload(self.emp, aid, {"amount": "5000", "reference": "RCPT-2"})                 # a second receipt: further payment
        rows = self.sql("SELECT reg_code, doc_type, amount_paise FROM payment_docs ORDER BY id")
        self.assertEqual([r[0] for r in rows], ["26BSCAG001"] * 3)
        self.assertEqual(len(rows), 3)
        page = self.emp.get("/employee/admissions").get_data(as_text=True)
        self.assertIn("Admission Bills &amp; Receipts", page); self.assertIn("receipt.pdf", page)
        r = self.emp.get(f"/admissions/{aid}/payments/1")
        self.assertEqual(r.status_code, 200); self.assertEqual(r.data, PDF)                    # view / download
        self.assertEqual(self.admin.get(f"/admissions/{aid}/payments/1").status_code, 200)

    def test_bills_access_control_and_file_checks(self):
        aid = self.reg_one()
        self.upload(self.emp, aid)
        for n in ("emp2", "fac", "student", "rec", "hr"):
            self.assertIn(getattr(self, n).get(f"/admissions/{aid}/payments/1").status_code, (403, 404), n)
        self.assertEqual(self.emp2.post(f"/employee/admissions/{aid}/payments", data={"_csrf": tok(self.emp2.get("/dashboard").get_data(as_text=True))}).status_code, 404)
        for n in ("emp", "emp2", "fac", "student"):
            self.assertEqual(getattr(self, n).get("/admin/bills").status_code, 403, n)
        before = self.sql("SELECT COUNT(*) FROM payment_docs")[0][0]
        self.upload(self.emp, aid, content=b"MZ\x90 not a document", fname="evil.pdf")          # wrong content, right name
        self.upload(self.emp, aid, {"doc_type": "Hack"})                                        # bad type
        self.upload(self.emp, aid, {"amount": "abc"})                                           # bad amount
        self.upload(self.emp, aid, content=b"%PDF-" + b"0" * (8 * 1024 * 1024 + 10))            # too big
        self.assertEqual(self.sql("SELECT COUNT(*) FROM payment_docs")[0][0], before)
        # a legacy request without a registration code cannot receive payment documents
        self.sql("INSERT INTO admission_requests(created_by,student_name,phone,course,admission_date) VALUES(?,?,?,?,?)",
                 (self.emp_id, "Legacy", "9848012345", "MBA", "2026-01-01"))
        lid = self.sql("SELECT id FROM admission_requests WHERE student_name='Legacy'")[0][0]
        self.upload(self.emp, lid)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM payment_docs WHERE admission_id=?", (lid,))[0][0], 0)
        # stored under a random name inside instance/uploads/payments, never the user's file name
        stored = self.sql("SELECT stored_name FROM payment_docs")[0][0]
        self.assertTrue(os.path.exists(os.path.join(self.A.INST, "uploads", "payments", stored)))
        self.assertNotIn("receipt", stored)

    def test_admin_search_verify_and_history(self):
        aid = self.reg_one("Searchable Person")
        self.upload(self.emp, aid); self.upload(self.emp, aid, {"amount": "5000"})
        self.assertIn("Searchable Person", self.admin.get("/admin/bills?q=searchable").get_data(as_text=True))
        self.assertIn("26BSCAG001", self.admin.get("/admin/bills?q=26BSCAG001").get_data(as_text=True))
        self.assertNotIn("Searchable Person", self.admin.get("/admin/bills?q=nobody").get_data(as_text=True))
        self.post(self.admin, "/admin/bills/1/verify", {"decision": "Verified", "note": "Matches bank entry"}, "/admin/bills")
        self.post(self.admin, "/admin/bills/2/verify", {"decision": "Rejected", "note": ""}, "/admin/bills")          # reason required
        self.assertEqual(self.sql("SELECT verification FROM payment_docs WHERE id=2")[0][0], "Pending")
        self.post(self.admin, "/admin/bills/2/verify", {"decision": "Rejected", "note": "Blurry scan"}, "/admin/bills")
        self.assertEqual([r[0] for r in self.sql("SELECT verification FROM payment_docs ORDER BY id")], ["Verified", "Rejected"])
        h = self.admin.get(f"/admin/bills/student/{aid}").get_data(as_text=True)
        for s in ("Uploaded", "Verified", "Blurry scan", "₹10,000"):
            self.assertIn(s, h)
        self.assertIn("Verified", self.emp.get("/employee/admissions").get_data(as_text=True))                          # employee sees the outcome
        self.assertEqual(self.emp.post("/admin/bills/1/verify", data={"decision": "Verified", "_csrf": tok(self.emp.get("/dashboard").get_data(as_text=True))}).status_code, 403)

    # ================================================================ tasks
    def assign(self, title="Prepare admission files", employee=None, files=True, **extra):
        data = {"title": title, "description": "Sort and file every admission form.", "instructions": "Use the blue folders.",
                "priority": "High", "assigned_to": str(employee or self.emp_id), "assigned_date": "2026-11-27",
                "deadline": "2026-12-05", **extra}
        f = {"files": [(io.BytesIO(PNG), "reference.png"), (io.BytesIO(PDF), "checklist.pdf")]} if files else None
        t = tok(self.admin.get("/admin/tasks/new").get_data(as_text=True))
        return self.admin.post("/admin/tasks/new", data=dict(data, _csrf=t, **(f or {})), content_type="multipart/form-data", follow_redirects=True)

    def test_task_assignment_visibility_and_files(self):
        r = self.assign()
        self.assertIn("Prepare admission files", r.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT status, priority FROM tasks")[0], ("Assigned", "High"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM task_files")[0][0], 2)
        mine, other = (self.emp.get("/employee/tasks").get_data(as_text=True), self.emp2.get("/employee/tasks").get_data(as_text=True))
        self.assertIn("Prepare admission files", mine); self.assertIn("reference.png", mine)
        self.assertNotIn("Prepare admission files", other)
        self.assertEqual(self.emp.get("/tasks/1/files/1").data, PNG)                  # the assigned employee can open the photograph
        self.assertEqual(self.emp.get("/tasks/1/files/2").status_code, 200)           # ...and the PDF
        self.assertEqual(self.admin.get("/tasks/1/files/1").status_code, 200)
        self.assertEqual(self.emp2.get("/tasks/1/files/1").status_code, 403)          # another employee cannot
        for n in ("fac", "student", "rec", "hr"):
            self.assertEqual(getattr(self, n).get("/tasks/1/files/1").status_code, 403, n)
            self.assertEqual(getattr(self, n).get("/admin/tasks").status_code, 403, n)
            self.assertEqual(getattr(self, n).get("/employee/tasks").status_code, 403, n)
        self.assertEqual(self.emp.get("/admin/tasks").status_code, 403)

    def test_task_validation(self):
        self.assign(title="")
        self.assign(deadline="2026-11-01")                      # before the assigned date
        self.assign(priority="Whenever")
        self.assign(employee=self.sql("SELECT id FROM users WHERE username='faculty1'")[0][0])      # not an employee
        t = tok(self.admin.get("/admin/tasks/new").get_data(as_text=True))
        self.admin.post("/admin/tasks/new", data={"title": "x", "description": "y", "priority": "Low", "assigned_to": str(self.emp_id),
                        "assigned_date": "2026-11-27", "deadline": "2026-12-01", "_csrf": t, "files": (io.BytesIO(b"plain text"), "a.pdf")},
                        content_type="multipart/form-data")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks")[0][0], 0)

    def test_accept_reject_progress_complete_reflected_for_admin(self):
        self.assign("Task A", files=False); self.assign("Task B", files=False)
        poll = lambda: self.admin.get("/admin/tasks/status.json").get_json()
        self.assertEqual(poll()["tasks"]["1"]["status"], "Assigned")
        # employee 2 cannot act on employee 1's tasks
        t2 = tok(self.emp2.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.emp2.post("/employee/tasks/1/accept", data={"_csrf": t2}).status_code, 404)
        # accept -> immediately "Accepted" for the admin
        self.post(self.emp, "/employee/tasks/1/accept", page="/employee/tasks")
        self.assertEqual(poll()["tasks"]["1"]["status"], "Accepted")
        self.assertIn("Accepted", self.admin.get("/admin/tasks").get_data(as_text=True))
        # reject with a reason
        self.post(self.emp, "/employee/tasks/2/reject", {"reason": "On leave that week"}, "/employee/tasks")
        self.assertEqual(poll()["tasks"]["2"]["status"], "Rejected")
        self.assertIn("On leave that week", self.admin.get("/admin/tasks/2").get_data(as_text=True))
        # a decided task cannot be flipped again
        self.post(self.emp, "/employee/tasks/2/accept", page="/employee/tasks")
        self.assertEqual(self.sql("SELECT status FROM tasks WHERE id=2")[0][0], "Rejected")
        self.post(self.emp, "/employee/tasks/1/reject", {"reason": "changed my mind"}, "/employee/tasks")
        self.assertEqual(self.sql("SELECT status FROM tasks WHERE id=1")[0][0], "Accepted")
        # progress is only possible after accepting
        self.post(self.emp, "/employee/tasks/2/progress", {"progress": "40"}, "/employee/tasks")
        self.assertEqual(self.sql("SELECT progress FROM tasks WHERE id=2")[0][0], 0)
        self.post(self.emp, "/employee/tasks/1/progress", {"progress": "150"}, "/employee/tasks")          # out of range
        self.assertEqual(self.sql("SELECT progress FROM tasks WHERE id=1")[0][0], 0)
        self.post(self.emp, "/employee/tasks/1/progress", {"progress": "40", "note": "half done"}, "/employee/tasks")
        self.assertEqual(self.sql("SELECT status, progress FROM tasks WHERE id=1")[0], ("In Progress", 40))
        self.assertEqual(poll()["tasks"]["1"], {"status": "In Progress", "progress": 40})
        self.post(self.emp, "/employee/tasks/1/complete", {"note": "all filed"}, "/employee/tasks")
        self.assertEqual(self.sql("SELECT status, progress FROM tasks WHERE id=1")[0], ("Completed", 100))
        counts = poll()["counts"]
        self.assertEqual((counts["Completed"], counts["Rejected"], counts["Assigned"]), (1, 1, 0))
        hist = self.admin.get("/admin/tasks/1").get_data(as_text=True)
        for s in ("Accepted", "half done", "Completed", "all filed"):
            self.assertIn(s, hist)
        # admin dashboard shows the rejection and the admin can reassign it
        self.assertIn("Tasks rejected by employees", self.admin.get("/dashboard").get_data(as_text=True))
        self.post(self.admin, "/admin/tasks/2/reassign", {"assigned_to": str(self.emp2_id), "deadline": "2026-12-10"}, "/admin/tasks/2")
        self.assertEqual(self.sql("SELECT status, assigned_to FROM tasks WHERE id=2")[0], ("Assigned", self.emp2_id))
        self.assertIn("Task B", self.emp2.get("/employee/tasks").get_data(as_text=True))

    def test_task_actions_need_csrf(self):
        self.assign(files=False)
        self.assertEqual(self.emp.post("/employee/tasks/1/accept").status_code, 400)
        self.assertEqual(self.admin.post("/admin/tasks/new", data={"title": "x"}).status_code, 400)

    # ================================================================ programme / year classification
    def test_academic_details_programme_and_year_sections(self):
        h = self.admin.get("/academics").get_data(as_text=True)
        for s in ("B.Sc. Agriculture", "B.Tech CSE", "B.Tech ECE", "First Year", "Fourth Year"):
            self.assertIn(s, h)
        h = self.admin.get("/academics?programme=B.Sc.+Agriculture").get_data(as_text=True)
        for s in ("First Year", "Second Year", "Third Year", "Fourth Year"):
            self.assertIn(s, h)
        h = self.admin.get("/academics?programme=B.Tech+CSE&year=2").get_data(as_text=True)
        self.assertIn("Anil Kumar", h); self.assertNotIn("Divya Sree", h)                 # ECE student not under CSE
        self.assertIn("Second Year", h)
        h = self.admin.get("/academics?programme=B.Tech+CSE&year=1").get_data(as_text=True)
        self.assertNotIn("Anil Kumar", h); self.assertIn("No students in First Year", h)
        self.assertEqual(self.fac.get("/academics?programme=B.Tech+CSE&year=2").status_code, 200)

    def test_new_programme_gets_year_wise_sections(self):
        self.post(self.admin, "/admin/programmes", {"name": "B.Sc. Horticulture", "duration_years": "3"}, "/admin/programmes")
        h = self.admin.get("/academics?programme=B.Sc.+Horticulture").get_data(as_text=True)
        self.assertIn("Third Year", h); self.assertNotIn("Fourth Year", h)
        self.assertEqual(self.emp.get("/admin/programmes").status_code, 403)
        self.post(self.admin, "/admin/users/new", {"role": "student", "username": "agri1", "password": "Passw0rd!", "full_name": "Agri Student",
                  "roll_no": "27AG001", "programme": "B.Sc. Agriculture", "year": "1", "section": "A"})
        self.assertIn("Agri Student", self.admin.get("/academics?programme=B.Sc.+Agriculture&year=1").get_data(as_text=True))

    def test_programme_edit_archive_preserves_academic_history(self):
        old_name, new_name = "B.Sc. Crop Science", "B.Sc. Crop Production"
        self.post(self.admin, "/admin/programmes", {"name": old_name, "duration_years": "4"}, "/admin/programmes")
        pid = self.sql("SELECT id FROM programmes WHERE name=?", (old_name,))[0][0]
        self.post(self.admin, "/admin/users/new", {
            "role": "student", "username": "cropstudent", "password": "Passw0rd!",
            "full_name": "Crop Student", "roll_no": "CROP001", "programme": old_name,
            "year": "1", "section": "A"
        }, "/admin/users/new")
        uid = self.sql("SELECT id FROM users WHERE username='cropstudent'")[0][0]
        self.post(self.admin, "/admin/subjects", {
            "code": "CROP101", "name": "Crop Systems", "programme": old_name, "year": "1"
        }, "/admin/subjects")
        sid = self.sql("SELECT id FROM subjects WHERE code='CROP101'")[0][0]
        self.sql("INSERT INTO attendance(student_id,subject_id,day,status) VALUES(?,?,?,?)",
                 (uid, sid, "2026-07-01", "P"))
        self.sql("INSERT INTO marks(student_id,subject_id,exam,score,max_score) VALUES(?,?,?,?,?)",
                 (uid, sid, "Mid-1", 25, 30))
        batch_id = self.sql("SELECT id FROM academic_batches WHERE start_year=2026")[0][0]
        self.sql("""INSERT INTO admission_requests(created_by,student_name,phone,course,admission_date,
                    reg_code,admission_fee_paise,batch_id) VALUES(?,?,?,?,?,?,?,?)""",
                 (self.emp_id, "Crop Applicant", "9848012345", old_name, "2026-07-01",
                  "26CROP001", 2000000, batch_id))

        self.post(self.admin, f"/admin/programmes/{pid}/edit",
                  {"name": new_name, "duration_years": "3"}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT programme FROM students WHERE user_id=?", (uid,))[0][0], new_name)
        self.assertEqual(self.sql("SELECT programme FROM subjects WHERE id=?", (sid,))[0][0], new_name)
        self.assertEqual(self.sql("SELECT course,reg_code FROM admission_requests WHERE student_name='Crop Applicant'")[0],
                         (new_name, "26CROP001"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attendance WHERE student_id=?", (uid,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM marks WHERE student_id=?", (uid,))[0][0], 1)

        self.post(self.admin, f"/admin/programmes/{pid}/status", {"active": "0"}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 0)
        self.post(self.admin, f"/admin/programmes/{pid}/status", {"active": "1"}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 1)
        self.assertIn("data-confirm=", self.admin.get("/admin/programmes").get_data(as_text=True))
        csrf = tok(self.emp.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.emp.post(f"/admin/programmes/{pid}/delete", data={"_csrf": csrf}).status_code, 403)
        self.post(self.admin, f"/admin/programmes/{pid}/delete", {}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 0)
        self.assertEqual(self.sql("SELECT roll_no,programme FROM students WHERE user_id=?", (uid,))[0],
                         ("CROP001", new_name))
        self.assertEqual(self.sql("SELECT reg_code FROM admission_requests WHERE student_name='Crop Applicant'")[0][0],
                         "26CROP001")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attendance WHERE student_id=?", (uid,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM marks WHERE student_id=?", (uid,))[0][0], 1)

    def test_unused_programme_can_be_deleted(self):
        self.post(self.admin, "/admin/programmes", {"name": "B.Sc. Temporary Studies", "duration_years": "2"},
                  "/admin/programmes")
        pid = self.sql("SELECT id FROM programmes WHERE name='B.Sc. Temporary Studies'")[0][0]
        self.post(self.admin, f"/admin/programmes/{pid}/delete", {}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM programmes WHERE id=?", (pid,))[0][0], 0)

    def test_student_attendance_by_programme_year_section(self):
        self.post(self.admin, "/admin/users/new", {"role": "student", "username": "sectionb", "password": "Passw0rd!", "full_name": "Other Section Student",
                  "roll_no": "24GES999", "programme": "B.Tech CSE", "year": "2", "section": "B"})
        # faculty must choose programme and year first: no student names before that
        for url in ("/attendance", "/attendance?programme=B.Tech+CSE", "/faculty/student-attendance", "/faculty/student-attendance?programme=B.Tech+CSE"):
            h = self.fac.get(url).get_data(as_text=True)
            self.assertNotIn("Anil Kumar", h, url); self.assertNotIn("Divya Sree", h, url)
        self.assertEqual(self.fac.get("/attendance").status_code, 302)
        self.assertEqual(self.fac.get("/attendance?programme=B.Tech+CSE&year=2").status_code, 302)
        # class records appear only under their own programme / year
        self.post(self.fac, "/faculty/attendance", {"subject_id": "1", "topic": "Trees", "class_details": "B.Tech CSE Year 2 Sec A Room 4",
                  "session": "1st Session"}, "/faculty/attendance", files={"photo": (io.BytesIO(PNG), "c.png")})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM faculty_attendance")[0][0], 1)
        h = self.fac.get("/attendance?programme=B.Tech+CSE&year=2").get_data(as_text=True)
        self.assertIn("Anil Kumar", h); self.assertIn("Other Section Student", h); self.assertNotIn("Divya Sree", h)
        h = self.fac.get("/attendance?programme=B.Tech+CSE&year=2&section=B").get_data(as_text=True)
        self.assertIn("Other Section Student", h); self.assertNotIn("Anil Kumar", h)
        h = self.fac.get("/faculty/student-attendance?programme=B.Tech+CSE&year=2&section=A").get_data(as_text=True)
        self.assertIn("Anil Kumar", h); self.assertNotIn("Other Section Student", h); self.assertNotIn("Divya Sree", h)
        self.assertIn("Trees", self.fac.get("/faculty/student-attendance?programme=B.Tech+CSE&year=2").get_data(as_text=True))
        self.assertNotIn("Trees", self.fac.get("/faculty/student-attendance?programme=B.Tech+CSE&year=2&section=B").get_data(as_text=True))
        self.assertNotIn("Trees", self.fac.get("/faculty/student-attendance?programme=B.Tech+ECE&year=2").get_data(as_text=True))
        h = self.admin.get("/admin/student-attendance?programme=B.Tech+CSE&year=2").get_data(as_text=True)
        self.assertIn("Room 4", h)
        self.assertIn("Room 4", self.admin.get("/admin/student-attendance?programme=B.Tech+CSE&year=2&section=A").get_data(as_text=True))
        self.assertNotIn("Room 4", self.admin.get("/admin/student-attendance?programme=B.Tech+CSE&year=2&section=B").get_data(as_text=True))
        self.assertNotIn("Room 4", self.admin.get("/admin/student-attendance?programme=B.Tech+ECE").get_data(as_text=True))
        self.assertEqual(self.student.get("/attendance?programme=B.Tech+CSE&year=2").status_code, 302)   # students still go to their own page


class MigrationOnRealDatabase(Base):
    """Start the upgraded app on a copy of the database from the uploaded GES-website.zip."""
    old_db = True

    def setUp(self):
        real = os.environ.get("GES_REAL_DB")           # path to a copy of your live ges.db
        if not real or not os.path.exists(real):
            self.skipTest("set GES_REAL_DB to a copy of your ges.db to run this check")
        sys.modules["tests.test_upgrade"].OLD_DB = real
        super().setUp()

    def test_existing_data_survives_and_new_tables_appear(self):
        con = sqlite3.connect(self.db_path)
        before = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("users", "students", "subjects", "marks", "attendance", "notices")}
        con.close()
        import importlib
        importlib.reload(self.A)
        con = sqlite3.connect(self.db_path); con.execute("PRAGMA foreign_keys=ON")
        after = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
        self.assertEqual(before, after)
        for t in ("tasks", "task_files", "task_history", "payment_docs", "payment_doc_events", "programmes", "reg_counter", "app_settings"):
            self.assertTrue(con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone(), t)
        self.assertIn("reg_code", [r[1] for r in con.execute("PRAGMA table_info(admission_requests)")])
        self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertTrue(con.execute("SELECT COUNT(*) FROM programmes WHERE name='B.Sc. Agriculture'").fetchone()[0])
        con.close()
        self.assertEqual(self.app.test_client().get("/").status_code, 200)        # site starts on the migrated database


if __name__ == "__main__":
    unittest.main()
