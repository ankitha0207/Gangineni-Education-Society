"""Tests for: task assignment, admin-only fee limits, sequential registration codes, bills & receipts,
programme / year-wise classification.  Run:  python -m unittest tests.test_features"""
import io, os, shutil, sqlite3, sys, threading, time, unittest
from datetime import timedelta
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
            expected = 200 if n == "hr" else 403
            self.assertEqual(getattr(self, n).get("/tasks/1/files/1").status_code, expected, n)
            self.assertEqual(getattr(self, n).get("/admin/tasks").status_code, 403, n)
            self.assertEqual(getattr(self, n).get("/employee/tasks").status_code, 403, n)
        self.assertEqual(self.emp.get("/admin/tasks").status_code, 403)

    def test_task_validation(self):
        self.assign(title="")
        self.assign(deadline="2026-11-01")                      # before the assigned date
        self.assign(priority="Whenever")
        self.assign(employee=self.sql("SELECT id FROM users WHERE username='ges2401'")[0][0])      # not staff
        t = tok(self.admin.get("/admin/tasks/new").get_data(as_text=True))
        self.admin.post("/admin/tasks/new", data={"title": "x", "description": "y", "priority": "Low", "assigned_to": str(self.emp_id),
                        "assigned_date": "2026-11-27", "deadline": "2026-12-01", "_csrf": t, "files": (io.BytesIO(b"plain text"), "a.pdf")},
                        content_type="multipart/form-data")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks")[0][0], 0)

    def test_management_assigns_work_to_faculty_and_employees(self):
        today = self.A.today_ist()
        assigned_date = today.isoformat()
        deadline = (today + timedelta(days=7)).isoformat()
        faculty_id = self.sql("SELECT id FROM users WHERE username='faculty1'")[0][0]
        data = {"title": "Faculty lesson plan", "description": "Prepare the lesson plan for next week.",
                "instructions": "Share it with the department.", "priority": "High",
                "assigned_to": str(faculty_id), "assigned_date": assigned_date, "deadline": deadline}
        response = self.post(self.hr, "/management/tasks/new", data, files={
            "files": [(io.BytesIO(PNG), "lesson.png"), (io.BytesIO(PDF), "lesson.pdf")]
        })
        self.assertIn("Task assigned", response.get_data(as_text=True))
        task_id = self.sql("SELECT id FROM tasks WHERE title='Faculty lesson plan'")[0][0]
        self.assertEqual(self.sql("SELECT assigned_to,status FROM tasks WHERE id=?", (task_id,))[0],
                         (faculty_id, "Assigned"))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM task_files WHERE task_id=?", (task_id,))[0][0], 2)
        self.assertIn("Faculty lesson plan", self.fac.get("/faculty/tasks").get_data(as_text=True))
        fac2 = self.client("faculty", "faculty2", "Faculty@123")
        self.assertNotIn("Faculty lesson plan", fac2.get("/faculty/tasks").get_data(as_text=True))
        file_response = self.fac.get(f"/tasks/{task_id}/files/1")
        self.assertEqual(file_response.status_code, 200)
        file_response.close()

        edit = dict(data, title="Updated faculty lesson plan")
        self.post(self.hr, f"/management/tasks/{task_id}/edit", edit)
        self.assertEqual(self.sql("SELECT title FROM tasks WHERE id=?", (task_id,))[0][0],
                         "Updated faculty lesson plan")
        self.post(self.fac, f"/faculty/tasks/{task_id}/accept", page="/faculty/tasks")
        self.assertEqual(self.sql("SELECT status FROM tasks WHERE id=?", (task_id,))[0][0], "Accepted")

        employee_data = dict(data, title="Employee office work",
                             assigned_to=str(self.emp_id), priority="Medium")
        self.post(self.hr, "/management/tasks/new", employee_data)
        employee_task = self.sql("SELECT id FROM tasks WHERE title='Employee office work'")[0][0]
        self.assertIn("Employee office work", self.emp.get("/employee/tasks").get_data(as_text=True))
        self.post(self.emp, f"/employee/tasks/{employee_task}/reject",
                  {"reason": "Schedule conflict"}, "/employee/tasks")
        self.assertEqual(self.sql("SELECT status,rejection_reason FROM tasks WHERE id=?", (employee_task,))[0],
                         ("Rejected", "Schedule conflict"))
        self.assertEqual(self.hr.get("/management/tasks/status.json").get_json()["tasks"][str(employee_task)]["status"],
                         "Rejected")
        self.assertIn("1 rejected", self.hr.get("/dashboard").get_data(as_text=True))

        self.assertNotIn('href="/admin/tasks"', self.admin.get("/dashboard").get_data(as_text=True))
        self.assertNotIn('href="/admin/tasks"', self.admin.get("/admin").get_data(as_text=True))
        self.assertEqual(self.admin.get("/management/tasks").status_code, 403)
        self.assertEqual(self.hr.get("/admin/tasks").status_code, 403)

    def test_account_photos_optional_editable_and_excluded_from_cleanup(self):
        no_photo = self.post(self.admin, "/admin/users/new", {
            "role": "employee", "username": "photodefault", "password": "Passw0rd!",
            "full_name": "Default Avatar User",
        }, "/admin/users/new")
        self.assertIn("created.", no_photo.get_data(as_text=True))
        default_id = self.sql("SELECT id FROM users WHERE username='photodefault'")[0][0]
        default_user = self.client("employee", "photodefault", "Passw0rd!")
        self.assertIn("/static/img/default-profile.svg",
                      default_user.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.sql("SELECT profile_photo FROM users WHERE id=?", (default_id,))[0][0], "")

        self.post(self.admin, "/admin/users/new", {
            "role": "employee", "username": "profilephoto", "password": "Passw0rd!",
            "full_name": "Profile Photo User", "department": "Office",
        }, "/admin/users/new", files={"profile_photo": (io.BytesIO(PNG), "profile.png")})
        uid = self.sql("SELECT id FROM users WHERE username='profilephoto'")[0][0]
        first_photo = self.sql("SELECT profile_photo FROM users WHERE id=?", (uid,))[0][0]
        first_path = os.path.join(self.A.PROFILE_PHOTO_DIR, first_photo)
        self.assertTrue(os.path.isfile(first_path))
        user = self.client("employee", "profilephoto", "Passw0rd!")
        self.assertIn(f"/users/{uid}/photo", user.get("/dashboard").get_data(as_text=True))
        photo_response = user.get(f"/users/{uid}/photo")
        self.assertEqual(photo_response.status_code, 200)
        photo_response.close()

        edit = {"username": "profilephoto", "full_name": "Profile Photo User Edited", "email": "",
                "department": "Office", "designation": "", "phone": "", "active": "on"}
        self.post(self.admin, f"/admin/users/{uid}/edit", edit, f"/admin/users/{uid}/edit",
                  files={"profile_photo": (io.BytesIO(PNG), "replacement.jpg")})
        new_photo = self.sql("SELECT profile_photo FROM users WHERE id=?", (uid,))[0][0]
        self.assertNotEqual(first_photo, new_photo)
        self.assertFalse(os.path.exists(first_path))
        self.assertTrue(os.path.isfile(os.path.join(self.A.PROFILE_PHOTO_DIR, new_photo)))

        user_count = self.sql("SELECT COUNT(*) FROM users")[0][0]
        invalid = self.post(self.admin, "/admin/users/new", {
            "role": "employee", "username": "invalidphoto", "password": "Passw0rd!",
            "full_name": "Invalid Photo User",
        }, "/admin/users/new", files={"profile_photo": (io.BytesIO(b"not an image"), "bad.png")})
        self.assertIn("real JPG or PNG", invalid.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM users")[0][0], user_count)

        manager_id = self.sql("SELECT id FROM users WHERE username='hr1'")[0][0]
        self.post(self.hr, "/profile/photo", {}, "/dashboard",
                  files={"profile_photo": (io.BytesIO(PNG), "manager.png")})
        manager_photo = self.sql("SELECT profile_photo FROM users WHERE id=?", (manager_id,))[0][0]
        manager_path = os.path.join(self.A.PROFILE_PHOTO_DIR, manager_photo)
        self.assertTrue(os.path.isfile(manager_path))
        old_time = time.time() - 40 * 24 * 60 * 60
        os.utime(manager_path, (old_time, old_time))
        with self.app.app_context():
            self.A.cleanup_expired_uploads()
        self.assertTrue(os.path.isfile(manager_path))
        self.assertEqual(self.sql("SELECT profile_photo FROM users WHERE id=?", (manager_id,))[0][0],
                         manager_photo)
        replacement_path = os.path.join(self.A.PROFILE_PHOTO_DIR, new_photo)
        self.post(self.admin, f"/admin/users/{uid}/delete", {}, "/admin/users")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM users WHERE id=?", (uid,))[0][0], 0)
        self.assertFalse(os.path.exists(replacement_path))

    def test_management_notice_lifecycle_visibility_and_permissions(self):
        today = self.A.today_ist()
        notice_date = today.isoformat()
        expires = (today + timedelta(days=5)).isoformat()
        response = self.post(self.hr, "/management/notices/new", {
            "title": "Campus safety notice", "body": "Please use the west entrance this week.",
            "category": "General", "notice_date": notice_date, "expires_on": expires,
            "published": "1",
        }, files={"files": [(io.BytesIO(PNG), "campus.png"), (io.BytesIO(PDF), "details.pdf")]})
        self.assertIn("Notice created.", response.get_data(as_text=True))
        notice_id = self.sql("SELECT id FROM notices WHERE title='Campus safety notice'")[0][0]
        self.assertEqual(self.sql("SELECT published,archived FROM notices WHERE id=?", (notice_id,))[0], (1, 0))
        files = self.sql("SELECT id,stored_name,kind FROM notice_files WHERE notice_id=? ORDER BY id", (notice_id,))
        self.assertEqual([row[2] for row in files], ["image", "document"])
        self.post(self.hr, f"/management/notices/{notice_id}/edit", {
            "title": "Campus safety notice updated", "body": "Use the west entrance this week.",
            "category": "General", "notice_date": notice_date, "expires_on": expires,
            "published": "1",
        })
        self.assertEqual(self.sql("SELECT title FROM notices WHERE id=?", (notice_id,))[0][0],
                         "Campus safety notice updated")
        for role in ("student", "fac", "emp"):
            page = getattr(self, role).get("/notices").get_data(as_text=True)
            self.assertIn("Campus safety notice updated", page, role)
            dashboard = getattr(self, role).get("/dashboard").get_data(as_text=True)
            self.assertIn("Campus safety notice updated", dashboard, role)
        image_response = self.student.get(f"/notices/{notice_id}/files/{files[0][0]}")
        pdf_response = self.emp.get(f"/notices/{notice_id}/files/{files[1][0]}")
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response.mimetype, "application/pdf")
        image_response.close()
        pdf_response.close()

        draft = self.post(self.hr, "/management/notices/new", {
            "title": "Draft only", "body": "Not yet published.", "category": "Academic",
            "notice_date": notice_date, "expires_on": "", "published": "0",
        }, "/management/notices/new")
        self.assertIn("Notice created.", draft.get_data(as_text=True))
        draft_id = self.sql("SELECT id FROM notices WHERE title='Draft only'")[0][0]
        self.assertNotIn("Draft only", self.student.get("/notices").get_data(as_text=True))
        self.post(self.hr, f"/management/notices/{draft_id}/publish", {}, "/management/notices")
        self.assertIn("Draft only", self.student.get("/notices").get_data(as_text=True))

        past = today - timedelta(days=10)
        yesterday = today - timedelta(days=1)
        self.post(self.hr, "/management/notices/new", {
            "title": "Expired notice", "body": "This has expired.", "category": "General",
            "notice_date": past.isoformat(), "expires_on": yesterday.isoformat(), "published": "1",
        })
        self.assertNotIn("Expired notice", self.student.get("/notices").get_data(as_text=True))

        list_page = self.hr.get("/management/notices").get_data(as_text=True)
        self.assertIn("data-confirm=", list_page)
        self.post(self.hr, f"/management/notices/{notice_id}/archive", {"action": "archive"},
                  "/management/notices")
        self.assertEqual(self.sql("SELECT archived FROM notices WHERE id=?", (notice_id,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM notice_files WHERE notice_id=?", (notice_id,))[0][0], 2)
        self.assertEqual(self.student.get(f"/notices/{notice_id}/files/{files[0][0]}").status_code, 404)
        manager_file = self.hr.get(f"/notices/{notice_id}/files/{files[0][0]}")
        self.assertEqual(manager_file.status_code, 200)
        manager_file.close()
        self.assertNotIn("Campus safety notice", self.student.get("/notices").get_data(as_text=True))
        self.post(self.hr, f"/management/notices/{notice_id}/archive", {"action": "restore"},
                  "/management/notices?status=archived")
        self.assertEqual(self.sql("SELECT archived FROM notices WHERE id=?", (notice_id,))[0][0], 0)
        self.assertIn("Campus safety notice updated", self.student.get("/notices").get_data(as_text=True))

        for client in (self.admin, self.fac, self.emp):
            self.assertEqual(client.get("/management/notices").status_code, 403)
            token = tok(client.get("/dashboard").get_data(as_text=True))
            self.assertEqual(client.post("/management/notices/new", data={"_csrf": token}).status_code, 403)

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
        self.assertIn("1 rejected", self.hr.get("/dashboard").get_data(as_text=True))
        self.post(self.admin, "/admin/tasks/2/reassign", {"assigned_to": str(self.emp2_id), "deadline": "2026-12-10"}, "/admin/tasks/2")
        self.assertEqual(self.sql("SELECT status, assigned_to FROM tasks WHERE id=2")[0], ("Assigned", self.emp2_id))
        self.assertIn("Task B", self.emp2.get("/employee/tasks").get_data(as_text=True))

    def test_task_actions_need_csrf(self):
        self.assign(files=False)
        self.assertEqual(self.emp.post("/employee/tasks/1/accept").status_code, 400)
        self.assertEqual(self.admin.post("/admin/tasks/new", data={"title": "x"}).status_code, 400)

    def test_account_edit_status_filters_and_active_dashboard_counts(self):
        uid = self.sql("SELECT id FROM users WHERE username='ges2401'")[0][0]
        student = self.sql("SELECT * FROM students WHERE user_id=?", (uid,))[0]
        batch_id = self.sql("SELECT batch_id FROM students WHERE user_id=?", (uid,))[0][0]
        edit = {
            "username": "ges2401", "full_name": "Anil Kumar Updated", "email": "anil@example.test",
            "roll_no": student[1], "programme": student[2], "year": str(student[3]),
            "section": student[4], "dob": student[5], "phone": student[6],
            "guardian": student[7], "address": student[8], "batch_id": str(batch_id),
        }
        self.post(self.admin, f"/admin/users/{uid}/edit", edit, f"/admin/users/{uid}/edit")
        self.assertEqual(self.sql("SELECT full_name,active FROM users WHERE id=?", (uid,))[0],
                         ("Anil Kumar Updated", 0))
        active = self.admin.get("/admin/users").get_data(as_text=True)
        inactive = self.admin.get("/admin/users?status=inactive").get_data(as_text=True)
        self.assertNotIn("Anil Kumar Updated", active)
        self.assertIn("Anil Kumar Updated", inactive)
        dashboard = self.admin.get("/dashboard").get_data(as_text=True)
        self.assertIn("<b>4</b><span>Students</span>", dashboard)
        self.assertIn("<b>2</b><span>Employees</span>", dashboard)
        self.assertIn("<b>3</b><span>Faculty</span>", dashboard)
        faculty_id = self.sql("SELECT id FROM users WHERE username='faculty1'")[0][0]
        self.post(self.admin, "/admin/permissions", {
            "faculty_id": str(faculty_id), "can_marks": "on", "can_attendance": "on",
        }, "/admin/permissions")
        self.assertEqual(self.sql("SELECT can_marks,can_attendance,can_notices FROM faculty WHERE user_id=?",
                                  (faculty_id,))[0], (1, 1, 1))

        edit.update({"active": "on", "full_name": "Anil Kumar Restored"})
        self.post(self.admin, f"/admin/users/{uid}/edit", edit, f"/admin/users/{uid}/edit")
        self.assertEqual(self.sql("SELECT full_name,active FROM users WHERE id=?", (uid,))[0],
                         ("Anil Kumar Restored", 1))
        self.assertIn("<b>5</b><span>Students</span>", self.admin.get("/dashboard").get_data(as_text=True))

        self.post(self.admin, "/admin/users/new", {
            "role": "library", "username": "librarian1", "password": "Passw0rd!",
            "full_name": "Library User",
        }, "/admin/users/new")
        self.assertIn("<b>1</b><span>Librarians</span>", self.admin.get("/dashboard").get_data(as_text=True))
        lib_id = self.sql("SELECT id FROM users WHERE username='librarian1'")[0][0]
        self.post(self.admin, f"/admin/users/{lib_id}/edit", {
            "username": "librarian1", "full_name": "Library User",
        }, f"/admin/users/{lib_id}/edit")
        self.assertIn("<b>0</b><span>Librarians</span>", self.admin.get("/dashboard").get_data(as_text=True))

        unchanged = dict(edit, full_name="Must Not Save", password="short")
        self.post(self.admin, f"/admin/users/{uid}/edit", unchanged, f"/admin/users/{uid}/edit")
        self.assertEqual(self.sql("SELECT full_name FROM users WHERE id=?", (uid,))[0][0],
                         "Anil Kumar Restored")

    def test_admin_can_open_and_edit_every_account_type(self):
        for role, username in (
                ("library", "libraryedit"), ("warden_girls", "girlsedit"),
                ("warden_boys", "boysedit")):
            self.post(self.admin, "/admin/users/new", {
                "role": role, "username": username, "password": "Passw0rd!",
                "full_name": username.title(),
            }, "/admin/users/new")

        for uid, role, username in self.sql("SELECT id,role,username FROM users ORDER BY id"):
            with self.subTest(role=role):
                edit_url = f"/admin/users/{uid}/edit"
                page = self.admin.get(edit_url)
                self.assertEqual(page.status_code, 200, role)
                self.assertIn(username, page.get_data(as_text=True))
                data = {
                    "username": f"account{uid}edit",
                    "full_name": f"Edited {username}",
                    "email": f"account{uid}@example.test",
                    "active": "on",
                }
                if role == "student":
                    profile = self.sql(
                        "SELECT roll_no,programme,year,section,dob,phone,guardian,address,batch_id "
                        "FROM students WHERE user_id=?", (uid,))
                    roll, programme, year, section, dob, phone, guardian, address, batch_id = profile[0]
                    data.update({
                        "roll_no": roll, "programme": programme, "year": str(year),
                        "section": section, "dob": dob, "phone": "9876543210",
                        "guardian": guardian, "address": address, "batch_id": str(batch_id or ""),
                    })
                elif role in ("faculty", "employee"):
                    profile_table = "faculty" if role == "faculty" else "employees"
                    profile = self.sql(
                        f"SELECT department,designation,phone FROM {profile_table} WHERE user_id=?", (uid,))[0]
                    department, designation, _ = profile
                    data.update({
                        "department": (department or "") + " Updated",
                        "designation": designation, "phone": "9876543210",
                    })

                response = self.post(self.admin, edit_url, data, edit_url)
                self.assertIn("Account updated.", response.get_data(as_text=True), role)
                saved = self.sql(
                    "SELECT username,full_name,email,active FROM users WHERE id=?", (uid,))[0]
                self.assertEqual(saved, (data["username"], data["full_name"], data["email"], 1))
                if role == "student":
                    self.assertEqual(
                        self.sql("SELECT phone FROM students WHERE user_id=?", (uid,))[0][0],
                        "9876543210")
                elif role in ("faculty", "employee"):
                    profile_table = "faculty" if role == "faculty" else "employees"
                    self.assertEqual(
                        self.sql(f"SELECT phone FROM {profile_table} WHERE user_id=?", (uid,))[0][0],
                        "9876543210")

    def test_accounts_search_indexes_name_registration_username_email_phone_and_role(self):
        uid = self.sql("SELECT id FROM users WHERE username='ges2401'")[0][0]
        self.sql("UPDATE users SET full_name=?,email=? WHERE id=?",
                 ("Searchable Student", "accountsearch@example.test", uid))
        self.sql("UPDATE students SET roll_no=?,phone=? WHERE user_id=?",
                 ("REG-SEARCH-12", "9876501234", uid))
        faculty_id = self.sql("SELECT id FROM users WHERE username='faculty1'")[0][0]
        self.sql("UPDATE users SET email=? WHERE id=?", ("facultysearch@example.test", faculty_id))
        self.sql("UPDATE faculty SET phone=? WHERE user_id=?", ("9876505678", faculty_id))
        employee_id = self.sql("SELECT id FROM users WHERE username='employee1'")[0][0]
        self.sql("UPDATE users SET email=? WHERE id=?", ("employeesearch@example.test", employee_id))
        self.sql("UPDATE employees SET phone=? WHERE user_id=?", ("9876509876", employee_id))
        self.post(self.admin, "/admin/users/new", {
            "role": "library", "username": "librarysearch", "password": "Passw0rd!",
            "full_name": "Searchable Librarian", "email": "librarysearch@example.test",
        }, "/admin/users/new")
        for role, username in (("warden_girls", "girlssearch"), ("warden_boys", "boyssearch")):
            self.post(self.admin, "/admin/users/new", {
                "role": role, "username": username, "password": "Passw0rd!",
                "full_name": username.title(),
            }, "/admin/users/new")
        response = self.admin.get("/admin/users")
        html = response.get_data(as_text=True)
        for term in ("Searchable Student", "REG-SEARCH-12", "ges2401",
                     "accountsearch@example.test", "9876501234", "student",
                     "facultysearch@example.test", "9876505678",
                     "employeesearch@example.test", "9876509876",
                     "Searchable Librarian", "librarysearch@example.test", "librarian",
                     "reception1", "hr1", "ceo1", "chairman1",
                     "girlssearch", "warden_girls", "boyssearch", "warden_boys"):
            self.assertIn(term.lower(), html.lower())
        self.assertIn('id="account-search"', html)
        self.assertIn("admin-users-search.js", html)
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        self.assertNotIn("(() => {", html)
        search_script = self.admin.get("/static/js/admin-users-search.js")
        self.assertEqual(search_script.status_code, 200)
        script_text = search_script.get_data(as_text=True)
        search_script.close()
        self.assertIn("addEventListener('input', filterAccounts)", script_text)

    def test_complaint_picture_upload_and_access(self):
        self.post(self.student, "/complaints", {
            "category": "Facilities", "description": "There is a leak near the library entrance.",
        }, files={"photo": (io.BytesIO(PNG), "leak.png")})
        complaint = self.sql("SELECT id,photo FROM complaints")[0]
        self.assertTrue(complaint[1])
        filepath = os.path.join(self.A.INST, "uploads", "complaints", complaint[1])
        self.assertTrue(os.path.isfile(filepath))
        self.assertEqual(self.student.get(f"/complaints/{complaint[0]}/photo").status_code, 200)
        self.assertEqual(self.admin.get(f"/complaints/{complaint[0]}/photo").status_code, 200)
        self.assertIn("Complaint picture", self.student.get("/complaints").get_data(as_text=True))
        self.assertEqual(self.emp.get(f"/complaints/{complaint[0]}/photo").status_code, 404)

    def test_expired_image_cleanup_keeps_records_and_non_image_files(self):
        self.post(self.student, "/complaints", {
            "category": "Facilities", "description": "This old complaint has a picture attached.",
        }, files={"photo": (io.BytesIO(PNG), "complaint.png")})
        complaint_id, complaint_photo = self.sql("SELECT id,photo FROM complaints")[0]
        self.post(self.fac, "/faculty/attendance", {
            "subject_id": "5", "topic": "Old classroom photo", "class_details": "B.Tech ECE Yr2 Sec A Room 204",
            "session": "1st Session",
        }, files={"photo": (io.BytesIO(PNG), "class.png")})
        faculty_id, faculty_photo = self.sql("SELECT id,photo FROM faculty_attendance")[0]
        self.post(self.rec, "/reception/new", {
            "name": "Unexpired-scope visitor", "mobile": "9848012345",
            "meet_person": "Office", "purpose": "Scope boundary check",
        }, files={"photo": (io.BytesIO(PNG), "visitor.png")})
        visitor_id, visitor_photo = self.sql("SELECT id,photo FROM visitors")[0]
        self.assign(title="Old task with files")
        task_id = self.sql("SELECT id FROM tasks")[0][0]
        files = self.sql("SELECT id,stored_name,kind FROM task_files ORDER BY id")
        image_file = next(row for row in files if row[2] == "image")
        pdf_file = next(row for row in files if row[2] != "image")
        self.sql("UPDATE complaints SET created_at='2000-01-01 00:00:00' WHERE id=?", (complaint_id,))
        self.sql("UPDATE faculty_attendance SET marked_at='2000-01-01 00:00:00' WHERE id=?", (faculty_id,))
        self.sql("UPDATE task_files SET uploaded_at='2000-01-01 00:00:00'")
        paths = [
            os.path.join(self.A.INST, "uploads", "complaints", complaint_photo),
            os.path.join(self.A.INST, "uploads", "faculty_attendance", faculty_photo),
            os.path.join(self.A.INST, "uploads", "tasks", image_file[1]),
            os.path.join(self.A.INST, "uploads", "tasks", pdf_file[1]),
            os.path.join(self.A.INST, "uploads", "visitors", visitor_photo),
        ]
        self.assertTrue(all(os.path.isfile(path) for path in paths))
        with self.app.app_context():
            removed = self.A.cleanup_expired_uploads()
        self.assertEqual(removed, 3)
        self.assertFalse(os.path.exists(paths[0]))
        self.assertFalse(os.path.exists(paths[1]))
        self.assertFalse(os.path.exists(paths[2]))
        self.assertTrue(os.path.exists(paths[3]))
        self.assertTrue(os.path.exists(paths[4]))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM complaints WHERE id=?", (complaint_id,))[0][0], 1)
        self.assertEqual(self.sql("SELECT photo FROM complaints WHERE id=?", (complaint_id,))[0][0], "")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM faculty_attendance WHERE id=?", (faculty_id,))[0][0], 1)
        self.assertEqual(self.sql("SELECT photo FROM faculty_attendance WHERE id=?", (faculty_id,))[0][0], "")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM tasks WHERE id=?", (task_id,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM task_files WHERE id=?", (image_file[0],))[0][0], 0)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM task_files WHERE id=?", (pdf_file[0],))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM visitors WHERE id=?", (visitor_id,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM students")[0][0], 5)

    def test_new_faculty_sessions_and_removed_program_selection(self):
        page = self.fac.get("/faculty/attendance").get_data(as_text=True)
        self.assertIn("7th Session", page)
        self.assertIn("8th Session", page)
        for session, start, end in (("7th Session", "15:00", "16:00"), ("8th Session", "16:00", "17:00")):
            response = self.post(self.fac, "/faculty/attendance", {
                "subject_id": "5", "topic": f"Session {session}", "class_details": f"B.Tech ECE Yr2 Sec A {session}",
                "session": session,
            }, files={"photo": (io.BytesIO(PNG), "period.png")})
            self.assertIn("attendance and class report have been recorded", response.get_data(as_text=True))
            self.assertEqual(self.sql("SELECT session_start,session_end FROM faculty_attendance WHERE session_name=?",
                                      (session,))[0], (start, end))
        self.assertNotIn("B.Tech CSE", self.admin.get("/academics").get_data(as_text=True))
        with self.app.app_context():
            available_programmes = self.A.programme_names()
        self.assertNotIn("B.Tech CSE", available_programmes)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM students WHERE programme='B.Tech CSE'")[0][0], 3)
        self.post(self.admin, "/admin/programmes", {"name": "B.Tech CSE", "duration_years": "4"},
                  "/admin/programmes")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM programmes WHERE lower(name)='b.tech cse' AND active=1")[0][0], 0)
        self.sql("INSERT INTO programmes(name,duration_years,active) VALUES('B.Tech CSE',4,0)")
        cse_id = self.sql("SELECT id FROM programmes WHERE lower(name)='b.tech cse'")[0][0]
        self.post(self.admin, f"/admin/programmes/{cse_id}/status", {"active": "1"}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (cse_id,))[0][0], 0)

    def test_admin_global_search_across_record_types(self):
        self.post(self.admin, "/admin/programmes", {
            "name": "GlobalProbe Programme", "duration_years": "3",
        }, "/admin/programmes")
        self.post(self.admin, "/admin/users/new", {
            "role": "library", "username": "globalprobe", "password": "Passw0rd!",
            "full_name": "GlobalProbe Account",
        }, "/admin/users/new")
        self.post(self.student, "/complaints", {
            "category": "Other", "description": "GlobalProbe complaint content is searchable.",
        })
        self.assign(title="GlobalProbe task")
        self.sql("""INSERT INTO admission_requests(created_by,student_name,phone,course,admission_date)
                    VALUES(?,?,?,?,?)""", (self.emp_id, "GlobalProbe Applicant", "9848012345",
                                           "GlobalProbe Programme", "2026-07-01"))
        self.post(self.fac, "/faculty/attendance", {
            "subject_id": "5", "topic": "GlobalProbe topic", "class_details": "B.Tech ECE Yr2 Sec A Search",
            "session": "1st Session",
        }, files={"photo": (io.BytesIO(PNG), "search.png")})
        result = self.admin.get("/admin/search?q=GlobalProbe").get_data(as_text=True)
        for label in ("GlobalProbe Programme", "GlobalProbe Account", "GlobalProbe complaint",
                      "GlobalProbe task", "GlobalProbe Applicant", "GlobalProbe topic"):
            self.assertIn(label, result)
        self.assertEqual(self.emp.get("/admin/search?q=GlobalProbe").status_code, 403)

    # ================================================================ programme / year classification
    def test_academic_details_programme_and_year_sections(self):
        h = self.admin.get("/academics").get_data(as_text=True)
        for s in ("B.Sc. Agriculture", "B.Tech ECE", "First Year", "Fourth Year"):
            self.assertIn(s, h)
        self.assertNotIn("B.Tech CSE", h)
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
        active_page = self.admin.get("/admin/programmes").get_data(as_text=True)
        self.assertNotIn(new_name, active_page)
        self.assertIn(new_name, self.admin.get("/admin/programmes?status=inactive").get_data(as_text=True))
        with self.app.app_context():
            available_programmes = self.A.programme_names()
        self.assertNotIn(new_name, available_programmes)
        rejected_admission = self.post(self.emp, "/employee/admissions", {
            "student_name": "Inactive Programme Applicant", "phone": "9848012345",
            "course": new_name, "admission_date": "2026-07-01",
        }, "/employee/admissions")
        self.assertIn("inactive and cannot be selected", rejected_admission.get_data(as_text=True))
        self.assertEqual(self.sql(
            "SELECT COUNT(*) FROM admission_requests WHERE student_name='Inactive Programme Applicant'")[0][0], 0)
        self.post(self.admin, f"/admin/programmes/{pid}/status", {"active": "1"}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 1)
        self.assertIn("data-confirm=", self.admin.get("/admin/programmes").get_data(as_text=True))
        csrf = tok(self.emp.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.emp.post(f"/admin/programmes/{pid}/delete", data={"_csrf": csrf}).status_code, 403)
        self.post(self.admin, f"/admin/programmes/{pid}/delete", {}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 0)
        deleted_page = self.admin.get("/admin/programmes").get_data(as_text=True)
        self.assertNotIn(new_name, deleted_page)
        self.assertNotIn(new_name, self.admin.get("/admin/programmes").get_data(as_text=True))
        self.assertIn(new_name, self.admin.get("/admin/programmes?status=inactive").get_data(as_text=True))
        self.assertEqual(self.sql("SELECT roll_no,programme FROM students WHERE user_id=?", (uid,))[0],
                         ("CROP001", new_name))
        self.assertEqual(self.sql("SELECT reg_code FROM admission_requests WHERE student_name='Crop Applicant'")[0][0],
                         "26CROP001")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attendance WHERE student_id=?", (uid,))[0][0], 1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM marks WHERE student_id=?", (uid,))[0][0], 1)

    def test_unused_programme_delete_archives_and_blocks_new_admission(self):
        initial_active_count = self.sql("SELECT COUNT(*) FROM programmes WHERE active=1")[0][0]
        self.post(self.admin, "/admin/programmes", {"name": "B.Sc. Temporary Studies", "duration_years": "2"},
                  "/admin/programmes")
        pid = self.sql("SELECT id FROM programmes WHERE name='B.Sc. Temporary Studies'")[0][0]
        active_page = self.admin.get("/admin/programmes").get_data(as_text=True)
        self.assertIn("B.Sc. Temporary Studies", active_page)
        self.assertIn(f"Active programmes ({initial_active_count + 1})", active_page)
        self.post(self.admin, f"/admin/programmes/{pid}/status", {"active": "0"}, "/admin/programmes")
        for _ in range(2):
            self.assertNotIn("B.Sc. Temporary Studies",
                             self.admin.get("/admin/programmes").get_data(as_text=True))
        self.assertIn("B.Sc. Temporary Studies",
                      self.admin.get("/admin/programmes?status=inactive").get_data(as_text=True))
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 0)
        with self.app.app_context():
            self.assertNotIn("B.Sc. Temporary Studies", self.A.programme_names())
        self.assertNotIn("B.Sc. Temporary Studies",
                         self.emp.get("/employee/admissions").get_data(as_text=True))
        rejected_admission = self.post(self.emp, "/employee/admissions", {
            "student_name": "Archived Programme Applicant", "phone": "9848012345",
            "course": "B.Sc. Temporary Studies", "admission_date": "2026-07-01",
        }, "/employee/admissions")
        self.assertIn("inactive and cannot be selected", rejected_admission.get_data(as_text=True))
        self.assertEqual(self.sql(
            "SELECT COUNT(*) FROM admission_requests WHERE student_name='Archived Programme Applicant'")[0][0], 0)
        self.post(self.admin, f"/admin/programmes/{pid}/status", {"active": "1"}, "/admin/programmes")
        self.assertIn("B.Sc. Temporary Studies",
                      self.admin.get("/admin/programmes").get_data(as_text=True))
        self.post(self.admin, f"/admin/programmes/{pid}/delete", {}, "/admin/programmes")
        self.assertEqual(self.sql("SELECT active FROM programmes WHERE id=?", (pid,))[0][0], 0)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM programmes WHERE id=?", (pid,))[0][0], 1)
        self.assertNotIn("B.Sc. Temporary Studies",
                         self.admin.get("/admin/programmes").get_data(as_text=True))
        self.assertIn(f"Active programmes ({initial_active_count})",
                      self.admin.get("/admin/programmes").get_data(as_text=True))
        self.assertIn("B.Sc. Temporary Studies",
                      self.admin.get("/admin/programmes?status=inactive").get_data(as_text=True))

    def test_student_attendance_by_programme_year_section(self):
        self.post(self.admin, "/admin/users/new", {"role": "student", "username": "sectionb", "password": "Passw0rd!", "full_name": "Other Section Student",
                  "roll_no": "24GES999", "programme": "B.Tech ECE", "year": "2", "section": "B"})
        # faculty must choose programme and year first: no student names before that
        for url in ("/attendance", "/attendance?programme=B.Tech+ECE", "/faculty/student-attendance", "/faculty/student-attendance?programme=B.Tech+ECE"):
            h = self.fac.get(url).get_data(as_text=True)
            self.assertNotIn("Divya Sree", h, url); self.assertNotIn("Karthik Reddy", h, url)
        self.assertEqual(self.fac.get("/attendance").status_code, 302)
        self.assertEqual(self.fac.get("/attendance?programme=B.Tech+ECE&year=2").status_code, 302)
        # class records appear only under their own programme / year
        self.post(self.fac, "/faculty/attendance", {"subject_id": "5", "topic": "Trees", "class_details": "B.Tech ECE Year 2 Sec A Room 4",
                  "session": "1st Session"}, "/faculty/attendance", files={"photo": (io.BytesIO(PNG), "c.png")})
        self.assertEqual(self.sql("SELECT COUNT(*) FROM faculty_attendance")[0][0], 1)
        h = self.fac.get("/attendance?programme=B.Tech+ECE&year=2").get_data(as_text=True)
        self.assertIn("Divya Sree", h); self.assertIn("Other Section Student", h); self.assertNotIn("Anil Kumar", h)
        h = self.fac.get("/attendance?programme=B.Tech+ECE&year=2&section=B").get_data(as_text=True)
        self.assertIn("Other Section Student", h); self.assertNotIn("Divya Sree", h)
        h = self.fac.get("/faculty/student-attendance?programme=B.Tech+ECE&year=2&section=A").get_data(as_text=True)
        self.assertIn("Divya Sree", h); self.assertNotIn("Other Section Student", h); self.assertIn("Karthik Reddy", h)
        self.assertIn("Trees", self.fac.get("/faculty/student-attendance?programme=B.Tech+ECE&year=2").get_data(as_text=True))
        self.assertNotIn("Trees", self.fac.get("/faculty/student-attendance?programme=B.Tech+ECE&year=2&section=B").get_data(as_text=True))
        h = self.admin.get("/admin/student-attendance?programme=B.Tech+ECE&year=2").get_data(as_text=True)
        self.assertIn("Room 4", h)
        self.assertIn("Room 4", self.admin.get("/admin/student-attendance?programme=B.Tech+ECE&year=2&section=A").get_data(as_text=True))
        self.assertNotIn("Room 4", self.admin.get("/admin/student-attendance?programme=B.Tech+ECE&year=2&section=B").get_data(as_text=True))
        self.assertEqual(self.student.get("/attendance?programme=B.Tech+ECE&year=2").status_code, 302)   # students still go to their own page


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
