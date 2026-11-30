import os
from db import use_sqlite, connect_postgres

print('ENV DATABASE_URL:', os.getenv('DATABASE_URL'))
print('use_sqlite() =>', use_sqlite())
if not use_sqlite():
    try:
        conn = connect_postgres()
        cur = conn.cursor()
        cur.execute('SELECT version();')
        print('Postgres version:', cur.fetchone()[0])
    except Exception as e:
        print('Postgres connection error:', e)
else:
    print('Using SQLite backend')
