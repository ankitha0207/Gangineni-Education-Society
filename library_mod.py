"""Role-restricted library catalogue, borrowing, and return management."""
from datetime import datetime
from flask import abort, flash, g, redirect, render_template, request, url_for


def register(app, h):
    def library_home():
        books = h.q("SELECT * FROM books ORDER BY title COLLATE NOCASE")
        loans = h.q("""SELECT l.*, b.title book_title FROM book_loans l JOIN books b ON b.id=l.book_id
                       ORDER BY l.issued_at DESC""")
        stats = dict(titles=len(books),
                     copies=h.q1("SELECT COALESCE(SUM(total_quantity),0) c FROM books")["c"],
                     available=h.q1("SELECT COALESCE(SUM(available_quantity),0) c FROM books")["c"],
                     issued=h.q1("SELECT COUNT(*) c FROM book_loans WHERE returned_at IS NULL")["c"],
                     damaged=h.q1("SELECT COALESCE(SUM(damaged_quantity),0) c FROM books")["c"])
        return render_template("library_dashboard.html", books=books, loans=loans, stats=stats,
                               today=h.today_ist().isoformat())
    h.DASHBOARDS["library"] = library_home

    @app.route("/library")
    @h.role_required("library")
    def library_dashboard():
        return library_home()

    @app.route("/library/books/new", methods=["POST"])
    @h.role_required("library")
    def library_book_new():
        title, author = h.clean("title", 180), h.clean("author", 120)
        publisher, category, isbn = h.clean("publisher", 120), h.clean("category", 80), h.clean("isbn", 30)
        quantity = request.form.get("quantity", type=int)
        if not title or not author or quantity is None or quantity < 1:
            flash("Book title, author, and a positive quantity are required.", "err")
        else:
            try:
                h.db().execute(
                    """INSERT INTO books(title,author,publisher,category,isbn,total_quantity,available_quantity)
                       VALUES(?,?,?,?,?,?,?)""",
                    (title, author, publisher, category, isbn or None, quantity, quantity))
                h.db().commit()
            except h.INTEGRITY_ERRORS:
                h.db().rollback()
                flash("That ISBN is already registered.", "err")
            else:
                h.audit("LIBRARY BOOK ADDED", f"{title} ({quantity} copies)")
                flash("Book added to the inventory.", "ok")
        return redirect(url_for("library_dashboard"))

    @app.route("/library/books/<int:book_id>/edit", methods=["POST"])
    @h.role_required("library")
    def library_book_edit(book_id):
        book = h.q1("SELECT * FROM books WHERE id=?", (book_id,))
        if not book:
            abort(404)
        title, author = h.clean("title", 180), h.clean("author", 120)
        publisher, category, isbn = h.clean("publisher", 120), h.clean("category", 80), h.clean("isbn", 30)
        quantity = request.form.get("quantity", type=int)
        if not title or not author or quantity is None or quantity < 1:
            flash("Book title, author, and a positive quantity are required.", "err")
        else:
            outstanding = h.q1("SELECT COUNT(*) c FROM book_loans WHERE book_id=? AND returned_at IS NULL",
                               (book_id,))["c"]
            if quantity < outstanding + book["damaged_quantity"]:
                flash("Total copies cannot be lower than issued plus damaged copies.", "err")
            else:
                try:
                    h.db().execute(
                        """UPDATE books SET title=?,author=?,publisher=?,category=?,isbn=?,total_quantity=?,
                           available_quantity=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                        (title, author, publisher, category, isbn or None, quantity,
                         quantity - outstanding - book["damaged_quantity"], book_id))
                    h.db().commit()
                except h.INTEGRITY_ERRORS:
                    h.db().rollback()
                    flash("That ISBN is already registered to another book.", "err")
                else:
                    h.audit("LIBRARY BOOK UPDATED", f"#{book_id} {title}")
                    flash("Book information updated.", "ok")
        return redirect(url_for("library_dashboard"))

    @app.route("/library/loans/issue", methods=["POST"])
    @h.role_required("library")
    def library_issue():
        book_id, student_id = request.form.get("book_id", type=int), h.clean("student_id", 40)
        student_name, due = h.clean("student_name", 120), h.clean("due_at", 10)
        if not book_id or not student_id or not student_name:
            flash("Select a book and provide the student's ID and name.", "err")
            return redirect(url_for("library_dashboard"))
        due_at = None
        if due:
            try:
                due_at = datetime.strptime(due, "%Y-%m-%d").date().isoformat()
            except ValueError:
                flash("Enter a valid due date.", "err")
                return redirect(url_for("library_dashboard"))
        try:
            cur = h.db().execute(
                "UPDATE books SET available_quantity=available_quantity-1,updated_at=CURRENT_TIMESTAMP WHERE id=? AND available_quantity>0",
                (book_id,))
            if cur.rowcount != 1:
                h.db().rollback()
                flash("The selected book is unavailable.", "err")
                return redirect(url_for("library_dashboard"))
            loan = h.db().execute(
                """INSERT INTO book_loans(book_id,student_id,student_name,issued_by,due_at)
                   VALUES(?,?,?,?,?)""", (book_id, student_id, student_name, g.user["id"], due_at))
            h.db().commit()
        except h.INTEGRITY_ERRORS:
            h.db().rollback()
            flash("The issue could not be recorded. Check the selected book and try again.", "err")
            return redirect(url_for("library_dashboard"))
        h.audit("BOOK ISSUED", f"Loan #{loan.lastrowid}, book #{book_id}, student {student_id}")
        flash("Book issue recorded with the server timestamp.", "ok")
        return redirect(url_for("library_dashboard"))

    @app.route("/library/loans/<int:loan_id>/return", methods=["POST"])
    @h.role_required("library")
    def library_return(loan_id):
        loan = h.q1("SELECT * FROM book_loans WHERE id=? AND returned_at IS NULL", (loan_id,))
        if not loan:
            abort(404)
        condition = h.clean("condition", 20)
        if condition not in ("Good", "Damaged"):
            abort(400)
        try:
            cur = h.db().execute(
                """UPDATE book_loans SET returned_at=CURRENT_TIMESTAMP,returned_by=?,return_condition=?
                   WHERE id=? AND returned_at IS NULL""", (g.user["id"], condition, loan_id))
            if cur.rowcount != 1:
                h.db().rollback()
                flash("This loan has already been returned.", "warn")
                return redirect(url_for("library_dashboard"))
            if condition == "Good":
                h.db().execute("UPDATE books SET available_quantity=available_quantity+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                               (loan["book_id"],))
            else:
                h.db().execute("UPDATE books SET damaged_quantity=damaged_quantity+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                               (loan["book_id"],))
            h.db().commit()
        except h.INTEGRITY_ERRORS:
            h.db().rollback()
            raise
        h.audit("BOOK RETURNED", f"Loan #{loan_id}, condition {condition}")
        flash("Book return recorded.", "ok")
        return redirect(url_for("library_dashboard"))

    @app.route("/admin/library")
    @h.role_required("admin")
    def admin_library():
        books = h.q("SELECT * FROM books ORDER BY title COLLATE NOCASE")
        loans = h.q("""SELECT l.*,b.title book_title FROM book_loans l JOIN books b ON b.id=l.book_id
                       ORDER BY l.issued_at DESC""")
        return render_template("admin_library.html", books=books, loans=loans,
                               today=h.today_ist().isoformat())
