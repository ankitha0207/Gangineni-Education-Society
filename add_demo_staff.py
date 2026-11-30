"""OPTIONAL: add demo logins for the new roles to your EXISTING database (run once, then change the passwords!).
    python add_demo_staff.py
Nothing already in your database is changed or removed."""
import sqlite3
import app as ges

if ges.use_sqlite():
    con = sqlite3.connect(ges.DB)
else:
    con = ges.connect_postgres()
made = ges.ensure_demo_staff(con)
con.close()
if made:
    print("Created these accounts (change their passwords after first login):")
    for username, password, role in made:
        print(f"   {role:<13} username: {username:<11} password: {password}")
else:
    print("All demo staff accounts already exist. Nothing to do.")
