# Gangineni Education Society (GES) - Education Management Website  (Upgrade)
Sujathanagar, Visakhapatnam, Andhra Pradesh

## What is new in this upgrade
1. Complaint escalation: HR Mam -> CEO Mam -> Chairman Sir. Each authority can respond, resolve, close or escalate.
   Full history with names and timestamps. Admin can oversee and act on every complaint.
2. Employee admissions: employees submit prospective-student details and PDF/JPG/PNG documents, track progress, and see timestamped histories. Admin reviews employee-wise records and makes final decisions. Existing student profile, admission, academic and contact permissions remain Admin-controlled.
3. Visitors login (Receptionist): photo, name, mobile, person to meet, purpose -> OTP to the visitor's mobile -> Admin
   approval -> entry (check-in) -> exit (check-out). Entry is impossible before Admin approval. Records + CSV export for Admin.
4. Faculty session-based attendance: faculty select a scheduled session (1st 9:00 AM–9:50 AM, 2nd 9:50 AM–10:40 AM,
   3rd 10:40 AM–11:40 AM, 4th 11:40 AM–12:30 PM, 5th 1:20 PM–2:10 PM, 6th 2:10 PM–3:00 PM,
   7th 3:00 PM–4:00 PM, 8th 4:00 PM–5:00 PM) or enter custom Extra
   Session times, submit a classroom photo, subject and topic, then immediately mark the linked student roster. Catalogue
   subjects use their programme/year; an Other subject requires faculty to select its programme and academic year. Each
   session is stored separately, duplicate submissions are blocked, and student records are read-only to Admin for
   monitoring and CSV export; no approval is required.
5. Library staff dashboard: book inventory, issue/return timestamps, damaged copies and complete loan history.
6. Separate girls' and boys' warden dashboards: gender-isolated hostel records, daily attendance, outing permissions and exact in/out times.
7. Blue-and-white responsive interface; the GES website name is pink.
Everything that existed before (student / faculty / admin logins, attendance, marks, notices, permissions, activity log) is unchanged.

## Upgrade 2 - tasks, fee limits, registration codes, bills & receipts, year-wise classes
1. **Work assignment** - Admin > Tasks > Assign a task: title, description, instructions, assigned date, deadline, priority and
   photographs / reference images / PDFs. Each employee sees only their own tasks (Employee menu > My Tasks), can open the
   attachments, and must Accept or Reject (rejection reason optional). After accepting they update progress and mark it completed.
   Status (Assigned / Accepted / Rejected / In Progress / Completed) is saved immediately and the Admin board refreshes itself every few seconds.
   Admin can add more files and reassign a rejected task.
2. **Fee limits (Admin only)** - Admin > Admission fee limits: minimum and maximum fee. No other role can open or change this page, and the
   amounts are never shown on any employee page; they appear only inside the error message an employee gets for a fee outside the range.
   Until Admin sets both limits, employees cannot register students (safe default).
3. **Registration codes** - Employee > My Admissions > Register student admission now asks for the admission fee and academic batch. On the server the fee is
   checked against the limits; if invalid nothing is saved and no code is issued. If valid, the next number for that batch is taken from the database
   inside one locked transaction together with saving the admission, so codes never repeat, never skip because of a failed attempt, and stay correct
   when several employees register at the same moment. The code is shown on the Employee
   dashboard / My Admissions and on the Admin dashboard / Admissions. Admission enquiries submitted before this upgrade have no code.
4. **Admission Bills & Receipts** - inside each registered student's card (employee) employees upload bills, receipts and supporting
   documents (PDF/JPG/PNG, 8 MB each, real file content is checked), as many times as the student pays. Each file is stored under a
   random name in instance/uploads/payments, linked to the registration code, and served only to the employee who registered the student and to Admin.
   Admin > Bills & receipts: search by student name or code, filter, download, verify or reject (reason required), and open a student's complete document history.
   Files and their history are never deleted.
5. **Programme / year classification** - Academic Details and Student Attendance now go Programme > Year (First Year ... Fourth Year) > Section.
   Faculty must pick the programme and year before any student list is shown. Admin > Programmes adds programmes and their duration
   (B.Sc. Agriculture, 4 years, is created automatically). Class records are filtered by the subject's programme / year and the section written in the class details.
   Both Student Attendance pages (faculty and admin) can also be filtered by section.

## Upgrade 3 - academic years, batches and registration numbers
1. **Academic batches (Admin only)** - Admin > Academic years & batches manages four-year admission cohorts, such as 2023–2027 and 2027–2031. Batches can be added, edited, activated or deactivated. New admission records are assigned to the selected batch; existing student records are linked using their saved admission date where available.
2. **Batch registration numbers** - Each batch has its own sequential counter. New codes use the batch admission year's last two digits, followed by the Admin-managed suffix and a three-digit sequence (2027–2031 → 27BSCAG001; 2028–2032 → 28BSCAG001). This follows the supplied examples where the year is the admission year. Editing a batch's year or suffix never rewrites codes already issued, and the database uniqueness constraint prevents duplicates.
3. **Batch reports** - Admin can search and filter batch student/admission lists by programme and download CSV reports. Admin can set a student's batch when creating or editing their account.
4. **Safe upgrade** - The schema migration adds nullable batch links and cohort settings without removing student or admission data. Existing registration numbers remain unchanged.

## Programme management
Admin > Programmes supports adding programmes, editing names and durations, activating/deactivating, and a confirmed Delete action. The list opens on active programmes; inactive and archived programmes remain available under their own filter for reactivation. Name edits update matching student, subject, attendance and admission labels without deleting their linked history. Delete archives programmes rather than removing their database rows, preserving historical records and preventing the programme from being selected for new admissions. Only active programmes appear in new programme selections and the active programme count.
B.Tech CSE is excluded from new programme selections and cannot be reactivated; its existing student, subject, attendance and academic records are retained.

## Management work assignments, notice board and profile photos
Work assignments are managed from the Management login. Management can assign work to active Employees or Faculty, add reference images or PDFs, edit assignments and monitor status; Employees and Faculty can accept, reject, update progress and complete their own assignments. Existing task rows and attachments are retained. The Admin dashboard and navigation no longer offer the task board.

Management > Notice Board Management supports dated notices, optional expiry dates, drafts, publishing, editing, attachments and confirmed archiving/restoration. Only Management roles can change notices. Published, in-date notices appear on the existing Student, Faculty and Employee dashboards and Notice Board page. Archiving preserves the notice and its attachments.

Admin can optionally upload or replace JPG/JPEG/PNG profile photos while creating or editing accounts. Management users can update their own profile photo. Accounts without a photo use the default avatar. Profile photos are stored separately and are not included in the 30-day cleanup.

The database update is additive: it adds the user profile-photo column, notice date/expiry/publication/archive fields, and a notice-attachment table. Existing users and notices are preserved; legacy notices are backfilled with their creation date and remain published. Work assignments use the existing task tables.

## Admin accounts, search and photo retention
Admin > Accounts lists active accounts by default; use the status tabs to find inactive accounts and edit/reactivate them. Dashboard totals for students, employees, faculty and library staff count active accounts only. Admin > Global search searches accounts, programmes, complaints, work assignments, admissions and faculty attendance.
Complaint submissions accept an optional JPG/PNG picture. Faculty attendance, complaint and employee-task images (not PDFs or other records) are removed after 30 days. Cleanup runs on application startup and every six hours while the web service is running; it can also be run manually with `flask --app app cleanup-expired-images`.
The additive database upgrade adds a complaint-photo reference and marks B.Tech CSE inactive without deleting linked data.

New tests: `python -m unittest tests.test_features`.

## Neon PostgreSQL database
The website uses Neon PostgreSQL by default. After rotating the previously exposed Neon password, keep the new connection string in the project `.env` file as `DATABASE_URL=...`; never commit or share the value. `python test_neon.py` checks connectivity only and does not migrate records.

To migrate the existing local database, back up `instance\ges.db`, set `DATABASE_URL`, then run `python migrate_to_neon.py` once from the project folder. The migration copies database records to Neon, preserves IDs, and leaves the SQLite file and uploaded files in place. It stops rather than overwriting data if the Neon app tables are not empty. After migration, start the website with `python app.py`; the app uses Neon by default. SQLite is retained only for automated tests (`GES_USE_SQLITE=1`).

## Logins on the home page
Student - Faculty - Employee - Visitors (Receptionist) - Library - Warden 1 (Girls) - Warden 2 (Boys) - Management - Admin

## HOW TO UPGRADE YOUR EXISTING SITE (keeps all your data)
1. Stop the running site (click in the VS Code terminal, press Ctrl+C).
2. SAFETY COPY: copy your file  instance\ges.db  to another folder (for example the Desktop).
3. Extract this zip somewhere (Right-click > Extract All). Open the extracted folder called `ges`.
4. Select EVERYTHING inside it (Ctrl+A), copy (Ctrl+C), go to your OLD GES project folder, paste (Ctrl+V) and choose
   "Replace the files in the destination". Your `instance` folder (database), your `venv` folder and your own
   `static\img\logo.png` are not touched, because they are not in this zip.
5. Add your Neon connection string to the `.env` file as `DATABASE_URL=...`. In VS Code, open the old project folder and run:
       venv\Scripts\activate
       python migrate_to_neon.py
       python app.py
   The migration must finish before starting the website. It copies records to Neon and leaves the SQLite database and uploaded files in place.
6. Open http://127.0.0.1:5000 . The website now reads and writes application records in Neon.
7. Create library and warden accounts under Admin > Accounts > Add account. Choose Library Staff, Warden 1 (Girls Hostel), or Warden 2 (Boys Hostel). These new roles do not receive default passwords.
8. For existing demonstration staff, use Admin > Accounts > Add account, or run `python add_demo_staff.py` for the demo accounts below; change demo passwords before real use.
9. Admin > Permissions controls employee access to existing student records. Admin > Employee admission enquiries reviews prospective students submitted by employees.

## Demo logins (testing only - change before real use)
| Login        | Username                                           | Password      |
|--------------|----------------------------------------------------|---------------|
| Admin        | admin                                              | Admin@123     |
| Faculty      | faculty1 / faculty2 / faculty3                     | Faculty@123   |
| Student      | ges2401 ... ges2405                                | Student@123   |
| Employee     | employee1 (all views), employee2 (admissions only) | Employee@123  |
| Receptionist | reception1                                         | Reception@123 |
| Management   | hr1, ceo1, chairman1                               | Manage@123    |
These demo accounts are created automatically only in SQLite test mode. Neon receives accounts from the migrated database; a blank Neon database is not seeded with demo logins.

## Visitor OTP (SMS)
Without an SMS provider the site runs in DEMO MODE: the OTP is printed in the terminal and shown on the receptionist's screen
so you can test. That is NOT secure for real use, because the receptionist can see the OTP. For real use set these
environment variables before starting (Twilio account needed; other Indian SMS gateways can be added in sms.py):
    GES_SMS_PROVIDER=twilio   TWILIO_SID=...   TWILIO_TOKEN=...   TWILIO_FROM=+1...
With a provider set, the OTP is only sent to the visitor's phone and never displayed.
OTP rules: 6 digits, valid 5 minutes, stored only as a hash, 5 wrong tries, 3 sends per visitor.

## Live photographs
The camera button works on laptops (the browser asks permission) and on phones (opens the camera). The server records the
upload time itself and the Admin reviews every photo. A website cannot technically prove a photo was taken "live", so Admin
review is the safeguard. Photos are stored in instance\uploads and shown only to those allowed
(visitor photos: receptionist + Admin; faculty photos: that faculty member + Admin).

## Times
All times are shown in Indian Standard Time (IST).

## Tests
    python -m unittest tests.test_upgrade
Covers access control for every role, the complaint chain, the visitor flow, faculty attendance and the upgrade of an
old-format database (needs a copy of an old database: set GES_OLD_DB to its path, or skip that one test).

## Security summary
Hashed passwords, server-side role checks on every page, CSRF tokens on every form, parameterised SQL, 2-hour sessions,
login lockout, security headers, photo content checks (real JPG/PNG only, 8 MB max), CSV formula-injection protection, and an
audit log of logins, approvals, escalations, admission views and denied attempts.
For production: use HTTPS, a production server (e.g. waitress or gunicorn) and set GES_SECRET.
