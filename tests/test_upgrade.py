import importlib, os, re, shutil, sqlite3, sys, tempfile, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import io
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 200          # passes the signature check but is not a real picture
try:
    from PIL import Image
    _b = io.BytesIO(); Image.new("RGB", (40, 30), (200, 30, 100)).save(_b, "PNG"); PNG = _b.getvalue()
except ImportError:
    PNG = FAKE_PNG
OLD_DB = os.environ.get("GES_OLD_DB", "/home/claude/old_ges.db")


def tok(h): return re.search(r'name="_csrf" value="([^"]+)"', h).group(1)


class Base(unittest.TestCase):
    old_db = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["GES_INSTANCE"] = self.tmp
        os.environ["GES_USE_SQLITE"] = "1"
        os.environ.pop("GES_SMS_PROVIDER", None)
        if self.old_db:
            shutil.copy(OLD_DB, os.path.join(self.tmp, "ges.db"))
        import app as A
        self.A = importlib.reload(A)
        self.app = self.A.app
        self.db_path = self.A.DB

    def client(self, group, user, pw):
        c = self.app.test_client()
        t = tok(c.get(f"/login/{group}").get_data(as_text=True))
        r = c.post(f"/login/{group}", data={"username": user, "password": pw, "_csrf": t}, follow_redirects=True)
        c.ok = "Invalid username" not in r.get_data(as_text=True)
        return c

    def post(self, c, url, data=None, page=None, files=None):
        t = tok(c.get(page or url).get_data(as_text=True))
        return c.post(url, data=dict(data or {}, _csrf=t, **(files or {})), follow_redirects=True, content_type="multipart/form-data")

    def sql(self, q, a=()):
        con = sqlite3.connect(self.db_path); r = con.execute(q, a).fetchall(); con.commit(); con.close(); return r


class Fresh(Base):
    def setUp(self):
        super().setUp()
        self.student = self.client("student", "ges2401", "Student@123")
        self.fac = self.client("faculty", "faculty1", "Faculty@123")
        self.emp = self.client("employee", "employee1", "Employee@123")
        self.emp2 = self.client("employee", "employee2", "Employee@123")
        self.rec = self.client("receptionist", "reception1", "Reception@123")
        self.hr = self.client("management", "hr1", "Manage@123")
        self.ceo = self.client("management", "ceo1", "Manage@123")
        self.chair = self.client("management", "chairman1", "Manage@123")
        self.admin = self.client("admin", "admin", "Admin@123")

    def test_all_six_logins_and_dashboards(self):
        for n in ("student", "fac", "emp", "emp2", "rec", "hr", "ceo", "chair", "admin"):
            c = getattr(self, n); self.assertTrue(c.ok, n)
            self.assertEqual(c.get("/dashboard").status_code, 200, n)
        self.assertIn("Reception desk", self.rec.get("/dashboard").get_data(as_text=True))
        self.assertIn("CEO Mam", self.ceo.get("/dashboard").get_data(as_text=True))
        self.assertIn("Employee dashboard", self.emp.get("/dashboard").get_data(as_text=True))

    def test_wrong_login_group_rejected(self):
        self.assertFalse(self.client("admin", "hr1", "Manage@123").ok)
        self.assertFalse(self.client("student", "employee1", "Employee@123").ok)
        self.assertFalse(self.client("management", "admin", "Admin@123").ok)
        self.assertFalse(self.client("employee", "reception1", "Reception@123").ok)

    def test_rbac_matrix(self):
        deny = {"student": ["/employee/students", "/admin", "/admin/academic-years", "/reception/new", "/faculty/attendance", "/admin/visitors", "/admin/faculty-attendance"],
                "emp": ["/attendance", "/academics", "/admin", "/admin/academic-years", "/reception/new", "/faculty/attendance", "/marks/enter", "/attendance/mark", "/admin/users"],
                "rec": ["/attendance", "/academics", "/employee/students", "/admin", "/admin/visitors", "/faculty/attendance", "/admin/users"],
                "hr": ["/attendance", "/academics", "/employee/students", "/admin", "/reception/new", "/admin/audit"],
                "fac": ["/admin", "/admin/faculty-attendance", "/employee/students", "/reception/new", "/admin/visitors"]}
        for who, urls in deny.items():
            for u in urls:
                self.assertEqual(getattr(self, who).get(u).status_code, 403, f"{who} {u}")
        for u in ("/employee/students", "/reception/new", "/faculty/attendance", "/visitors/1/photo"):
            self.assertEqual(self.app.test_client().get(u).status_code, 302, u)      # not signed in -> login

    def test_every_page_renders_for_its_roles(self):
        self.new_visitor(); self.mark()
        pages = {"student": ["/dashboard", "/attendance", "/academics", "/notices", "/complaints", "/password"],
                 "fac": ["/dashboard", "/faculty/attendance", "/faculty/tasks", "/attendance", "/academics", "/notices", "/complaints", "/attendance/mark?subject=1", "/marks/enter?subject=1"],
                 "emp": ["/dashboard", "/employee/students", "/employee/students/5", "/employee/tasks", "/notices", "/complaints"],
                 "rec": ["/dashboard", "/reception/new", "/reception/records", "/reception/visitor/1", "/notices", "/complaints"],
                 "hr": ["/dashboard", "/complaints", "/complaints?view=escalated", "/complaints?view=closed", "/notices",
                        "/management/tasks", "/management/tasks/new", "/management/notices", "/management/notices/new"],
                 "admin": ["/dashboard", "/admin", "/admin/users", "/admin/users?role=hr", "/admin/users/new", "/admin/users/5/edit", "/admin/users/6/edit",
                           "/admin/permissions", "/admin/subjects", "/admin/audit", "/admin/academic-years", "/admin/visitors", "/admin/visitors?status=Approved", "/reception/visitor/1",
                           "/admin/faculty-attendance", "/admin/faculty-attendance/1", "/admin/students/5/admission", "/complaints?level=2", "/attendance", "/academics", "/notices"]}
        for who, urls in pages.items():
            for u in urls:
                r = getattr(self, who).get(u, follow_redirects=True)
                self.assertEqual(r.status_code, 200, f"{who} {u}")
                self.assertNotIn("Traceback", r.get_data(as_text=True))

    def test_csrf_on_new_routes(self):
        self.assertEqual(self.hr.post("/complaints/1/action", data={"action": "resolve"}).status_code, 400)

    # ---------------------------------------------------------------- complaints
    def test_complaint_escalation_chain(self):
        self.post(self.student, "/complaints", {"category": "Facilities", "description": "The library AC is not working at all."})
        cid = self.sql("select id from complaints")[0][0]
        self.assertEqual(self.sql("select level,status from complaints")[0], (1, "Pending"))
        act = lambda c, a, n="": self.post(c, f"/complaints/{cid}/action", {"action": a, "note": n}, "/complaints")
        self.assertEqual(self.student.post(f"/complaints/{cid}/action", data={"action": "resolve", "note": "x", "_csrf": "x"}).status_code, 400)
        self.assertEqual(self.student.get("/complaints").status_code, 200)
        t = tok(self.student.get("/complaints").get_data(as_text=True))
        self.assertEqual(self.student.post(f"/complaints/{cid}/action", data={"action": "resolve", "note": "hack", "_csrf": t}).status_code, 403)
        # CEO cannot act while it is with HR
        t = tok(self.ceo.get("/complaints").get_data(as_text=True))
        self.assertEqual(self.ceo.post(f"/complaints/{cid}/action", data={"action": "resolve", "note": "skip", "_csrf": t}).status_code, 403)
        self.assertIn("complaint #1 updated".lower(), act(self.hr, "respond", "Looking into it").get_data(as_text=True).lower())
        self.assertEqual(self.sql("select status from complaints")[0][0], "In Review")
        self.assertIn("Please write", act(self.hr, "resolve", "").get_data(as_text=True))
        self.assertIn("escalated to CEO Mam", act(self.hr, "escalate", "Needs budget").get_data(as_text=True))
        self.assertEqual(self.sql("select level,status from complaints")[0], (2, "Escalated"))
        t = tok(self.hr.get("/complaints").get_data(as_text=True))
        self.assertEqual(self.hr.post(f"/complaints/{cid}/action", data={"action": "resolve", "note": "late", "_csrf": t}).status_code, 403)
        act(self.ceo, "escalate", "Chairman approval needed")
        self.assertEqual(self.sql("select level from complaints")[0][0], 3)
        self.assertIn("highest authority", act(self.chair, "escalate").get_data(as_text=True))
        act(self.chair, "resolve", "Approved and fixed")
        self.assertEqual(self.sql("select status from complaints")[0][0], "Resolved")
        self.assertIn("already closed", act(self.chair, "respond", "again").get_data(as_text=True))
        acts = [r[0] for r in self.sql("select action from complaint_history order by id")]
        self.assertEqual(acts, ["Submitted", "Responded", "Escalated", "Escalated", "Resolved"])
        h = self.student.get("/complaints").get_data(as_text=True)
        for s in ("Submitted", "Escalated", "Approved and fixed", "CEO Mam", "Chairman Sir"):
            self.assertIn(s, h)
        self.assertIn("Closed by me", self.chair.get("/complaints?view=closed").get_data(as_text=True))
        self.assertIn("library AC", self.chair.get("/complaints?view=closed").get_data(as_text=True))

    def test_admin_oversight_and_other_roles_submit(self):
        self.post(self.fac, "/complaints", {"category": "Academic", "description": "Projector in room 204 is broken."})
        self.post(self.rec, "/complaints", {"category": "Facilities", "description": "Visitor waiting area needs more chairs."})
        self.post(self.emp, "/complaints", {"category": "Other", "description": "Printer in the admissions office is down."})
        self.assertEqual(self.sql("select count(*) from complaints")[0][0], 3)
        self.assertIn("Projector", self.admin.get("/complaints").get_data(as_text=True))
        self.assertIn("Projector", self.hr.get("/complaints").get_data(as_text=True))
        self.assertNotIn("Projector", self.student.get("/complaints").get_data(as_text=True))     # privacy
        self.post(self.admin, "/complaints/1/action", {"action": "escalate", "note": "to CEO"}, "/complaints")
        self.assertEqual(self.sql("select level from complaints where id=1")[0][0], 2)
        self.assertEqual(self.hr.post("/complaints", data={"category": "Other", "description": "management cannot submit", "_csrf": tok(self.hr.get("/complaints").get_data(as_text=True))}).status_code, 403)

    # ---------------------------------------------------------------- employee
    def test_employee_permissions(self):
        r = self.emp.get("/employee/students/5").get_data(as_text=True)
        self.assertIn("ADM-2024-0001", r); self.assertIn("9848000001", r); self.assertIn("Mid-1", r)
        r2 = self.emp2.get("/employee/students/5").get_data(as_text=True)
        self.assertIn("ADM-2024-0001", r2); self.assertNotIn("9848000001", r2); self.assertNotIn("Mid-1", r2)
        self.assertIn("Anil", self.emp.get("/employee/students?q=anil").get_data(as_text=True))
        self.assertNotIn("Sravani", self.emp.get("/employee/students?q=anil").get_data(as_text=True))
        self.assertEqual(self.emp.get("/employee/students/1").status_code, 404)     # an admin id is not a student
        t = tok(self.emp.get("/employee/students").get_data(as_text=True))
        self.assertEqual(self.emp.post("/employee/students/5", data={"_csrf": t}).status_code, 405)   # read-only
        eid = self.sql("select id from users where username='employee1'")[0][0]
        self.post(self.admin, "/admin/employee-permissions", {"employee_id": eid}, "/admin/permissions")   # revoke all
        self.assertEqual(self.emp.get("/employee/students").status_code, 403)
        self.assertIn("Permission required", self.emp.get("/employee/students").get_data(as_text=True))
        self.assertIn("EMPLOYEE VIEWED STUDENT", str(self.sql("select action from audit_log")))

    def test_admin_admission_edit(self):
        r = self.post(self.admin, "/admin/students/6/admission", {"admission_no": "ADM-X-1", "admission_type": "Regular", "fee_status": "Paid", "admission_date": "2025-06-01"})
        self.assertIn("Admission details saved", r.get_data(as_text=True))
        self.assertIn("already used", self.post(self.admin, "/admin/students/7/admission", {"admission_no": "ADM-X-1", "admission_type": "Regular", "fee_status": "Paid"}).get_data(as_text=True))
        self.assertEqual(self.emp.get("/admin/students/6/admission").status_code, 403)

    # ---------------------------------------------------------------- visitors
    def new_visitor(self, **kw):
        d = {"name": "Ramesh Kumar", "mobile": "98480 12345", "meet_person": "Dr. K. Ramesh", "purpose": "Admission enquiry"}
        d.update(kw)
        import io
        return self.post(self.rec, "/reception/new", d, files={"photo": (io.BytesIO(PNG), "v.png")})

    def otp(self, html):
        return re.search(r'class="otp">(\d{6})<', html).group(1)

    def test_visitor_full_flow(self):
        r = self.new_visitor().get_data(as_text=True)
        self.assertIn("Visitor #1", r); self.assertIn("OTP verification", r)
        self.assertEqual(self.sql("select status,mobile from visitors")[0], ("OTP Pending", "9848012345"))
        otp = self.otp(r)
        self.assertNotIn(otp, str(self.sql("select otp_hash from visitors")))                 # only a hash is stored
        self.assertIn("Not allowed", self.post(self.rec, "/reception/visitor/1/checkin", {}, "/reception/visitor/1").get_data(as_text=True))
        wrong = "000000" if otp != "000000" else "111111"
        self.assertIn("Incorrect OTP", self.post(self.rec, "/reception/visitor/1/verify", {"otp": wrong}, "/reception/visitor/1").get_data(as_text=True))
        r = self.post(self.rec, "/reception/visitor/1/verify", {"otp": otp}, "/reception/visitor/1").get_data(as_text=True)
        self.assertIn("sent to the Admin for approval", r)
        self.assertEqual(self.sql("select status from visitors")[0][0], "Awaiting Approval")
        self.assertIn("Not allowed", self.post(self.rec, "/reception/visitor/1/checkin", {}, "/reception/visitor/1").get_data(as_text=True))   # no entry before approval
        self.assertIn("Ramesh Kumar", self.admin.get("/admin/visitors").get_data(as_text=True))
        self.assertEqual(self.rec.post("/admin/visitors/1/decision", data={"decision": "approve", "_csrf": tok(self.rec.get("/dashboard").get_data(as_text=True))}).status_code, 403)
        self.post(self.admin, "/admin/visitors/1/decision", {"decision": "approve", "note": "ok"}, "/admin/visitors")
        self.assertEqual(self.sql("select status from visitors")[0][0], "Approved")
        self.assertIn("Entry recorded", self.post(self.rec, "/reception/visitor/1/checkin", {}, "/reception/visitor/1").get_data(as_text=True))
        self.assertIn("Exit recorded", self.post(self.rec, "/reception/visitor/1/checkout", {}, "/reception/visitor/1").get_data(as_text=True))
        row = self.sql("select status,checkin_at,checkout_at,decided_at from visitors")[0]
        self.assertTrue(all(row)); self.assertEqual(row[0], "Checked Out")
        self.assertIn("Checked Out", self.rec.get("/reception/records").get_data(as_text=True))
        csv = self.admin.get("/admin/visitors/export.csv").get_data(as_text=True)
        self.assertIn("Ramesh Kumar", csv)

    def test_visitor_rejection_and_validation(self):
        self.assertIn("valid 10-digit", self.new_visitor(mobile="12345").get_data(as_text=True))
        self.assertIn("required", self.new_visitor(purpose="").get_data(as_text=True))
        import io
        r = self.post(self.rec, "/reception/new", {"name": "A", "mobile": "9848012345", "meet_person": "B", "purpose": "C"}, files={"photo": (io.BytesIO(b"not an image"), "x.png")})
        self.assertIn("real JPG or PNG", r.get_data(as_text=True))
        self.assertEqual(self.sql("select count(*) from visitors")[0][0], 0)
        otp = self.otp(self.new_visitor(name="=cmd()").get_data(as_text=True))
        self.post(self.rec, "/reception/visitor/1/verify", {"otp": otp}, "/reception/visitor/1")
        self.assertIn("reason", self.post(self.admin, "/admin/visitors/1/decision", {"decision": "reject"}, "/admin/visitors").get_data(as_text=True))
        self.post(self.admin, "/admin/visitors/1/decision", {"decision": "reject", "note": "Not expected"}, "/admin/visitors")
        self.assertEqual(self.sql("select status from visitors")[0][0], "Rejected")
        self.assertIn("Not allowed", self.post(self.rec, "/reception/visitor/1/checkin", {}, "/reception/visitor/1").get_data(as_text=True))
        self.assertIn("'=cmd()", self.admin.get("/admin/visitors/export.csv").get_data(as_text=True))       # CSV formula injection blocked

    def test_otp_expiry_attempts_and_resend(self):
        otp = self.otp(self.new_visitor().get_data(as_text=True))
        self.sql("update visitors set otp_expires=? where id=1", (time.time() - 5,))
        self.assertIn("expired", self.post(self.rec, "/reception/visitor/1/verify", {"otp": otp}, "/reception/visitor/1").get_data(as_text=True))
        r = self.post(self.rec, "/reception/visitor/1/resend", {}, "/reception/visitor/1").get_data(as_text=True)
        otp2 = self.otp(r)
        for _ in range(5):
            self.post(self.rec, "/reception/visitor/1/verify", {"otp": "000001" if otp2 != "000001" else "000002"}, "/reception/visitor/1")
        self.assertIn("Too many wrong attempts", self.post(self.rec, "/reception/visitor/1/verify", {"otp": otp2}, "/reception/visitor/1").get_data(as_text=True))
        self.post(self.rec, "/reception/visitor/1/resend", {}, "/reception/visitor/1")
        self.assertIn("already been sent 3 times", self.post(self.rec, "/reception/visitor/1/resend", {}, "/reception/visitor/1").get_data(as_text=True))

    def test_photo_checks_work_without_pillow(self):
        import io as _io
        saved = sys.modules.get("PIL"); sys.modules["PIL"] = None          # simulate a PC where Pillow is not installed
        try:
            r = self.post(self.rec, "/reception/new", {"name": "A", "mobile": "9848012345", "meet_person": "B", "purpose": "C"}, files={"photo": (_io.BytesIO(FAKE_PNG), "p.png")})
            self.assertIn("Visitor #1", r.get_data(as_text=True))
            r = self.post(self.rec, "/reception/new", {"name": "A", "mobile": "9848012345", "meet_person": "B", "purpose": "C"}, files={"photo": (_io.BytesIO(b"<html>"), "p.png")})
            self.assertIn("real JPG or PNG", r.get_data(as_text=True))
        finally:
            if saved is None: sys.modules.pop("PIL", None)
            else: sys.modules["PIL"] = saved

    def test_visitor_photo_access(self):
        self.new_visitor()
        self.assertEqual(self.rec.get("/visitors/1/photo").status_code, 200)
        self.assertEqual(self.admin.get("/visitors/1/photo").status_code, 200)
        for c in (self.student, self.emp, self.hr, self.fac):
            self.assertEqual(c.get("/visitors/1/photo").status_code, 403)

    # ---------------------------------------------------------------- faculty attendance
    def mark(self, c=None, photo=True, **kw):
        import io
        d = {"subject_id": "1", "topic": "Linked lists", "class_details": "B.Tech CSE Yr2 Sec A Room 204", "session": "1st Session"}
        d.update(kw)
        return self.post(c or self.fac, "/faculty/attendance", d, files={"photo": (io.BytesIO(PNG), "p.png")} if photo else None)

    def test_faculty_smart_attendance(self):
        self.assertIn("photograph is required", self.mark(photo=False).get_data(as_text=True))
        self.assertIn("topic", self.mark(topic="").get_data(as_text=True).lower())
        self.assertIn("valid session", self.mark(session="unknown").get_data(as_text=True))
        r = self.mark().get_data(as_text=True)
        self.assertIn("Student attendance is now available", r); self.assertIn("Linked lists", r)
        row = self.sql("select verification,day,photo,marked_at,session_name,session_start,session_end from faculty_attendance")[0]
        self.assertEqual(row[0], "Pending"); self.assertTrue(row[2].endswith((".png", ".jpg"))); self.assertTrue(row[3])
        self.assertEqual(row[1], self.A.today_ist().isoformat())
        self.assertEqual(row[4:], ("1st Session", "09:00", "09:50"))
        self.assertIn("already been recorded for this session", self.mark().get_data(as_text=True))
        self.assertIn("already been recorded for this session",
                      self.mark(class_details="B.Tech CSE Yr2 Sec A Room 205").get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM faculty_attendance")[0][0], 1)
        self.assertIn("Linked lists", self.admin.get("/admin/faculty-attendance").get_data(as_text=True))
        self.assertEqual(self.sql("select count(*) from faculty_attendance")[0][0], 1)
        self.assertEqual(self.admin.get("/faculty/attendance/1/photo").status_code, 200)
        self.assertEqual(self.fac.get("/faculty/attendance/1/photo").status_code, 200)
        fac2 = self.client("faculty", "faculty2", "Faculty@123")
        self.assertEqual(fac2.get("/faculty/attendance/1/photo").status_code, 404)
        for c in (self.student, self.emp, self.rec, self.hr):
            self.assertEqual(c.get("/faculty/attendance/1/photo").status_code, 403)
        detail = self.admin.get("/admin/faculty-attendance/1")
        self.assertIn("Session", detail.get_data(as_text=True))
        self.assertNotIn("name=\"decision\"", detail.get_data(as_text=True))
        self.assertIn(self.admin.post("/admin/faculty-attendance/1/review",
                                      data={"decision": "verify", "_csrf": tok(detail.get_data(as_text=True))}).status_code,
                      (404, 405))
        self.assertEqual(self.sql("select verification,verified_by from faculty_attendance")[0], ("Pending", None))
        admin_token = tok(self.admin.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.admin.post("/attendance/mark", data={"_csrf": admin_token}).status_code, 403)
        self.assertIn("Submitted", self.fac.get("/faculty/attendance").get_data(as_text=True))
        self.assertIn("faculty2", str(self.sql("select username from users")) )
        self.assertIn("Smt. P. Lakshmi", self.admin.get("/admin/faculty-attendance").get_data(as_text=True))   # listed as not yet marked today

    def test_faculty_can_mark_students_without_admin_permission(self):
        fac3 = self.client("faculty", "faculty3", "Faculty@123")
        self.assertEqual(self.sql("SELECT can_attendance FROM faculty WHERE user_id="
                                  "(SELECT id FROM users WHERE username='faculty3')")[0][0], 0)
        self.mark(c=fac3)
        page = fac3.get("/faculty/attendance/1/students")
        self.assertEqual(page.status_code, 200)
        response = self.post(fac3, "/faculty/attendance/1/students",
                             {"st_5": "P", "st_6": "A", "st_7": "P"},
                             "/faculty/attendance/1/students")
        self.assertIn("Student attendance saved", response.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance")[0][0], 3)

    def test_extra_session_uses_custom_times(self):
        response = self.mark(session="Extra Session", custom_start="15:10", custom_end="16:00")
        self.assertIn("Student attendance is now available", response.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT session_name,session_start,session_end,class_time FROM faculty_attendance")[0],
                         ("Extra Session", "15:10", "16:00", "3:10 PM – 4:00 PM"))

    def test_other_subject_can_open_a_programme_linked_roster(self):
        response = self.mark(subject_id="", subject_other="Environmental Studies",
                             programme="B.Tech ECE", academic_year="2",
                             class_details="B.Tech ECE Yr2 Sec A Room 204")
        self.assertIn("Student attendance is now available", response.get_data(as_text=True))
        page = self.fac.get("/faculty/attendance/1/students")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Environmental Studies", page.get_data(as_text=True))
        self.post(self.fac, "/faculty/attendance/1/students",
                  {"st_8": "P", "st_9": "A"}, "/faculty/attendance/1/students")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance")[0][0], 2)
        history = self.client("student", "ges2404", "Student@123").get("/attendance/8").get_data(as_text=True)
        self.assertIn("Environmental Studies", history)
        self.assertIn("1st Session", history)
        admin_page = self.admin.get("/admin/student-attendance?programme=B.Tech+ECE&year=2&session=1st+Session")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn("Environmental Studies", admin_page.get_data(as_text=True))
        export = self.admin.get("/admin/student-attendance?programme=B.Tech+ECE&year=2&download=csv")
        self.assertIn(b"Environmental Studies", export.data)
        self.assertIn(b"1st Session", export.data)
        self.assertIn("Environmental Studies",
                      self.fac.get("/faculty/student-attendance?programme=B.Tech+ECE&year=2").get_data(as_text=True))
        duplicate = self.mark(subject_id="", subject_other="Environmental Studies",
                              programme="B.Tech ECE", academic_year="2",
                              class_details="B.Tech ECE Yr2 Sec A Room 204")
        self.assertIn("already been recorded for this session", duplicate.get_data(as_text=True))

    def test_other_subject_requires_a_valid_programme_and_year(self):
        response = self.mark(subject_id="", subject_other="Environmental Studies",
                             programme="Invalid programme", academic_year="2")
        self.assertIn("valid programme and academic year", response.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM faculty_attendance")[0][0], 0)

    def test_sessions_keep_independent_student_attendance_and_admin_exports(self):
        self.mark()
        response = self.post(self.fac, "/faculty/attendance/1/students",
                             {"st_5": "P", "st_6": "A", "st_7": "P"},
                             "/faculty/attendance/1/students")
        self.assertIn("Student attendance saved", response.get_data(as_text=True))
        self.mark(session="2nd Session")
        second_id = self.sql("SELECT id FROM faculty_attendance WHERE session_name='2nd Session'")[0][0]
        response = self.post(self.fac, f"/faculty/attendance/{second_id}/students",
                             {"st_5": "A", "st_6": "P", "st_7": "A"},
                             f"/faculty/attendance/{second_id}/students")
        self.assertIn("Student attendance saved", response.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT session_name,status FROM class_student_attendance c "
                                  "JOIN faculty_attendance a ON a.id=c.faculty_attendance_id "
                                  "ORDER BY a.id,c.student_id"),
                         [("1st Session", "P"), ("1st Session", "A"), ("1st Session", "P"),
                          ("2nd Session", "A"), ("2nd Session", "P"), ("2nd Session", "A")])
        student_history = self.student.get("/attendance/5").get_data(as_text=True)
        self.assertIn("1st Session", student_history)
        self.assertIn("2nd Session", student_history)
        self.assertIn("9:00 AM – 9:50 AM", student_history)
        faculty_id = self.sql("SELECT id FROM users WHERE username='faculty1'")[0][0]
        url = ("/admin/student-attendance?faculty=%s&programme=B.Tech+CSE&year=2&date=%s"
               "&session=1st+Session&download=csv") % (faculty_id, self.A.today_ist().isoformat())
        export = self.admin.get(url)
        self.assertEqual(export.status_code, 200)
        self.assertIn("attachment; filename=ges-student-attendance.csv", export.headers["Content-Disposition"])
        self.assertIn(b"1st Session", export.data)
        self.assertNotIn(b"2nd Session", export.data)
        class_export = self.admin.get(
            "/admin/faculty-attendance?programme=B.Tech+CSE&year=2&session=2nd+Session&download=csv")
        self.assertIn(b"2nd Session", class_export.data)

    # ---------------------------------------------------------------- existing features still work
    def test_existing_features_intact(self):
        self.assertIn("Welcome", self.student.get("/dashboard").get_data(as_text=True))
        self.assertEqual(self.student.get("/attendance/6").status_code, 403)
        csrf = tok(self.fac.get("/faculty/attendance").get_data(as_text=True))
        self.fac.post("/attendance/mark", data={
            "subject": 1, "day": "2026-11-20", "st_5": "A", "st_6": "P", "_csrf": csrf},
            follow_redirects=True)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance")[0][0], 0)
        self.post(self.fac, "/marks/enter", {"subject": 1, "exam": "Mid-2", "max_score": "30", "m_5": "25"}, "/marks/enter?subject=1&exam=Mid-2")
        self.assertIn("Mid-2", self.student.get("/academics", follow_redirects=True).get_data(as_text=True))
        self.post(self.admin, "/admin/users/new", {"role": "employee", "username": "emp9", "password": "Passw0rd!", "full_name": "New Emp", "department": "Office"})
        self.assertEqual(self.sql("select count(*) from employees where user_id=(select id from users where username='emp9')")[0][0], 1)
        self.assertTrue(self.client("employee", "emp9", "Passw0rd!").ok)
        self.post(self.admin, "/admin/users/new", {"role": "hr", "username": "hr9", "password": "Passw0rd!", "full_name": "Second HR"})
        self.assertTrue(self.client("management", "hr9", "Passw0rd!").ok)
        self.assertIn("Home", self.app.test_client().get("/").get_data(as_text=True))
        h = self.app.test_client().get("/").get_data(as_text=True)
        for s in ("Employee Login", "Visitors Login", "Management Login", "Faculty Login", "Student Login", "Admin Login"):
            self.assertIn(s, h)
        for s in ("Library Login", "Warden 1 Login", "Warden 2 Login"):
            self.assertIn(s, h)
        with open(os.path.join(os.path.dirname(self.A.__file__), "static/css/style.css"), encoding="utf-8") as theme:
            self.assertIn("--navy:#173f70", theme.read())

    def create_role_user(self, role, username):
        self.post(self.admin, "/admin/users/new", {
            "role": role, "username": username, "password": "Passw0rd!",
            "full_name": username.title(), "email": username + "@ges.edu.in"})
        client = self.client(role, username, "Passw0rd!")
        self.assertTrue(client.ok, role)
        return client

    def test_employee_admission_workflow_and_document_permissions(self):
        import io
        self.post(self.admin, "/admin/fee-limits", {"min_fee": "1000", "max_fee": "100000"})     # Admin must configure fee limits first
        record = {"student_name": "Prospective Student", "phone": "9848012345", "admission_fee": "25000",
                  "course": "B.Tech ECE", "admission_date": "2026-07-01"}
        self.post(self.emp, "/employee/admissions", record, files={
            "documents": (io.BytesIO(PNG), "identity.png")})
        admission = self.sql("SELECT id,status,created_by FROM admission_requests")[0]
        self.assertEqual(admission[1], "Enquiry")
        self.assertEqual(admission[2], self.sql("SELECT id FROM users WHERE username='employee1'")[0][0])
        self.assertEqual(self.emp2.get(f"/admissions/{admission[0]}/documents/1").status_code, 403)
        self.assertEqual(self.admin.get(f"/admissions/{admission[0]}/documents/1").status_code, 200)
        self.post(self.emp, f"/employee/admissions/{admission[0]}/status",
                  {"status": "Application Submitted", "note": "Application received"}, "/employee/admissions")
        self.post(self.admin, f"/admin/admissions/{admission[0]}/review",
                  {"status": "Approved", "note": "Documents verified"}, "/admin/admissions")
        self.assertEqual(self.sql("SELECT status FROM admission_requests")[0][0], "Approved")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM admission_history")[0][0], 3)
        self.assertIn("Prospective Student", self.admin.get("/admin/admissions").get_data(as_text=True))
        self.assertEqual(self.emp.post(f"/admin/admissions/{admission[0]}/review",
                                       data={"status": "Rejected", "_csrf": tok(self.emp.get("/employee/admissions").get_data(as_text=True))}).status_code, 403)

    def test_library_inventory_issue_and_return_workflow(self):
        library = self.create_role_user("library", "library1")
        self.post(library, "/library/books/new", {
            "title": "Library Systems", "author": "A. Writer", "publisher": "GES Press",
            "category": "Reference", "isbn": "9780000000001", "quantity": "1"}, "/library")
        book_id = self.sql("SELECT id FROM books")[0][0]
        self.post(library, "/library/loans/issue", {
            "book_id": str(book_id), "student_id": "24GES001", "student_name": "Anil Kumar",
            "due_at": "2099-01-01"}, "/library")
        self.assertEqual(self.sql("SELECT available_quantity FROM books")[0][0], 0)
        self.assertTrue(self.sql("SELECT issued_at FROM book_loans")[0][0])
        self.post(library, "/library/loans/1/return", {"condition": "Damaged"}, "/library")
        self.assertEqual(self.sql("SELECT available_quantity,damaged_quantity FROM books")[0], (0, 1))
        self.assertTrue(self.sql("SELECT returned_at FROM book_loans")[0][0])
        self.assertIn("Library Systems", self.admin.get("/admin/library").get_data(as_text=True))
        self.assertEqual(self.emp.get("/library").status_code, 403)

    def test_warden_gender_isolation_attendance_and_outing_history(self):
        girls = self.create_role_user("warden_girls", "girlswarden")
        boys = self.create_role_user("warden_boys", "boyswarden")
        self.post(girls, "/hostel/students", {
            "student_code": "GH-001", "full_name": "Girls Hostel Student", "room": "G-2"}, "/hostel")
        sid = self.sql("SELECT id FROM hostel_students WHERE student_code='GH-001'")[0][0]
        self.assertNotIn("Girls Hostel Student", boys.get("/hostel").get_data(as_text=True))
        self.assertEqual(boys.post(f"/hostel/outings/{sid}/action",
                                   data={"action": "approve", "_csrf": tok(boys.get("/hostel").get_data(as_text=True))}).status_code, 404)
        self.post(girls, "/hostel/attendance", {
            "day": self.A.today_ist().isoformat(), f"attendance_{sid}": "Absent"}, "/hostel")
        self.assertEqual(self.sql("SELECT status FROM hostel_attendance")[0][0], "Absent")
        self.post(girls, "/hostel/outings", {
            "student_id": str(sid), "purpose": "Family visit", "expected_return": "2099-01-01T18:30"}, "/hostel")
        self.post(girls, "/hostel/outings/1/action", {"action": "approve"}, "/hostel")
        self.post(girls, "/hostel/outings/1/action", {"action": "out"}, "/hostel")
        self.post(girls, "/hostel/outings/1/action", {"action": "in"}, "/hostel")
        outing = self.sql("SELECT approval_status,outgoing_at,incoming_at FROM hostel_outings")[0]
        self.assertEqual(outing[0], "Returned")
        self.assertTrue(outing[1] and outing[2])
        self.assertIn("Girls Hostel Student", self.admin.get("/admin/hostels").get_data(as_text=True))

    def test_student_attendance_requires_linked_class_record(self):
        self.post(self.admin, "/admin/users/new", {
            "role": "student", "username": "sectionb", "password": "Passw0rd!",
            "full_name": "Other Section Student", "roll_no": "24GES999",
            "programme": "B.Tech ECE", "year": "2", "section": "B"})
        csrf = tok(self.fac.get("/faculty/attendance").get_data(as_text=True))
        self.fac.post("/attendance/mark", data={
            "subject": "1", "day": self.A.today_ist().isoformat(), "st_5": "A", "_csrf": csrf},
            follow_redirects=True)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance")[0][0], 0)
        self.mark(subject_id="5", class_details="B.Tech ECE Yr2 Sec A Room 204")
        self.assertNotIn("Other Section Student",
                         self.fac.get("/faculty/attendance/1/students").get_data(as_text=True))
        response = self.post(self.fac, "/faculty/attendance/1/students",
                             {"st_8": "P", "st_9": "A"},
                             "/faculty/attendance/1/students")
        self.assertIn("Student attendance saved", response.get_data(as_text=True))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance")[0][0], 2)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM attendance WHERE day=?", (self.A.today_ist().isoformat(),))[0][0], 2)
        self.post(self.fac, "/faculty/attendance/1/students", {"st_8": "A", "st_9": "P"},
                  "/faculty/attendance/1/students")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM class_student_attendance WHERE verification='Verified'")[0][0], 0)
        self.assertIn("Linked student attendance", self.admin.get("/admin/faculty-attendance/1").get_data(as_text=True))

    def test_additive_role_migration_preserves_existing_records(self):
        path = os.path.join(self.tmp, "pre_upgrade.db")
        con = sqlite3.connect(path)
        con.execute("PRAGMA foreign_keys=ON")
        legacy_schema = self.A.SCHEMA.replace(
            ",'library','warden_girls','warden_boys'", "").replace(
            ", photo TEXT NOT NULL DEFAULT ''", "").replace(
            "email TEXT DEFAULT '', profile_photo TEXT NOT NULL DEFAULT '',",
            "email TEXT DEFAULT '',").replace(
            ",\n  notice_date TEXT NOT NULL DEFAULT '', expires_on TEXT NOT NULL DEFAULT '',\n"
            "  published INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0", "")
        con.executescript(legacy_schema + self.A.SCHEMA_V2)
        con.execute("INSERT INTO users(username,password_hash,role,full_name) VALUES('preserved','hash','admin','Preserved User')")
        uid = con.execute("SELECT id FROM users WHERE username='preserved'").fetchone()[0]
        con.execute("INSERT INTO notices(title,body,posted_by,created_at) VALUES(?,?,?,?)",
                    ("Preserved notice", "Existing notice body.", uid, "2024-03-15 09:00:00"))
        con.execute("INSERT INTO complaints(user_id,category,description) VALUES(?,?,?)",
                    (uid, "Other", "Existing complaint retained through the photo-column migration."))
        con.execute("INSERT INTO students(user_id,roll_no,programme,year) VALUES(?,?,?,?)",
                    (uid, "KEEP-001", "B.Tech CSE", 2))
        con.execute("INSERT INTO admissions(user_id,admission_no,admission_date) VALUES(?,?,?)",
                    (uid, "KEEP-ADM", "2024-07-15"))
        con.executescript(self.A.SCHEMA_V3)
        con.execute("ALTER TABLE admission_requests ADD COLUMN reg_code TEXT")
        con.execute("ALTER TABLE admission_requests ADD COLUMN admission_fee_paise INTEGER")
        con.execute("CREATE UNIQUE INDEX ux_admission_reg_code ON admission_requests(reg_code) WHERE reg_code IS NOT NULL")
        con.execute("""INSERT INTO admission_requests(created_by,student_name,phone,course,admission_date,reg_code)
                       VALUES(?,?,?,?,?,?)""", (uid, "Existing applicant", "9848012345", "B.Sc. Agriculture",
                                                "2026-07-01", "27BSCAG001"))
        con.execute("UPDATE reg_counter SET last_no=1 WHERE id=1")
        con.commit()
        self.A.upgrade(con)
        self.assertEqual(con.execute("SELECT full_name FROM users WHERE id=?", (uid,)).fetchone()[0], "Preserved User")
        self.assertIn("profile_photo", [row[1] for row in con.execute("PRAGMA table_info(users)")])
        self.assertEqual(con.execute("SELECT profile_photo FROM users WHERE id=?", (uid,)).fetchone()[0], "")
        self.assertEqual(con.execute(
            "SELECT notice_date,expires_on,published,archived FROM notices WHERE title='Preserved notice'").fetchone(),
            ("2024-03-15", "", 1, 0))
        self.assertIn("photo", [row[1] for row in con.execute("PRAGMA table_info(complaints)")])
        self.assertEqual(con.execute("SELECT photo FROM complaints WHERE user_id=?", (uid,)).fetchone()[0], "")
        self.assertEqual(con.execute("SELECT admission_no FROM admissions WHERE user_id=?", (uid,)).fetchone()[0], "KEEP-ADM")
        self.assertEqual(con.execute("""SELECT b.start_year FROM students s
                                        JOIN academic_batches b ON b.id=s.batch_id WHERE s.user_id=?""",
                                     (uid,)).fetchone()[0], 2024)
        self.assertEqual(con.execute("SELECT reg_code FROM admission_requests WHERE student_name='Existing applicant'").fetchone()[0],
                         "27BSCAG001")
        self.assertEqual(con.execute("""SELECT b.start_year,b.last_no FROM admission_requests a
                                        JOIN academic_batches b ON b.id=a.batch_id WHERE a.student_name='Existing applicant'""").fetchone(),
                         (2027, 1))
        con.execute("INSERT INTO users(username,password_hash,role,full_name) VALUES('new_library','hash','library','New Library')")
        con.commit()
        self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
        con.close()


class Upgrade(Base):
    old_db = True

    def test_old_database_keeps_all_data(self):
        self.assertEqual(self.sql("select count(*) from users")[0][0], 9)
        self.assertEqual(self.sql("select count(*) from marks")[0][0] > 0, True)
        self.assertEqual(len(self.sql("PRAGMA foreign_key_check")), 0)
        self.assertEqual(self.sql("select count(*) from complaints")[0][0], 2)
        self.assertEqual(self.sql("select count(*) from complaint_history")[0][0], 3)      # 2 submitted + 1 earlier response
        self.assertEqual(self.sql("select count(*) from users where username like 'hr1'")[0][0], 0)   # nothing added to a live DB
        con = sqlite3.connect(self.db_path); con.execute("PRAGMA foreign_keys=ON")
        con.execute("INSERT INTO users(username,password_hash,role,full_name) VALUES('x','h','receptionist','X')"); con.close()
        self.assertTrue(self.client("admin", "admin", "Admin@123").ok)
        self.assertTrue(self.client("student", "ges2401", "Student@123").ok)
        adm = self.client("admin", "admin", "Admin@123")
        h = adm.get("/complaints").get_data(as_text=True)
        self.assertIn("Library AC", h); self.assertIn("Resolved", h); self.assertIn("Fixed it", h)
        stu = self.client("student", "ges2401", "Student@123")
        self.assertIn("Fixed it", stu.get("/complaints").get_data(as_text=True))
        self.post(adm, "/complaints/2/action", {"action": "escalate", "note": "test"}, "/complaints")
        self.assertEqual(self.sql("select level from complaints where id=2")[0][0], 2)

    def test_second_start_is_harmless(self):
        import app as A2
        importlib.reload(A2)
        self.assertEqual(self.sql("select count(*) from users")[0][0], 10 if False else 9)
        self.assertEqual(self.sql("select count(*) from complaint_history")[0][0], 3)


if __name__ == "__main__":
    unittest.main()
