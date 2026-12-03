import os
import re
import sqlite3
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import DictCursor

load_dotenv(Path(__file__).resolve().with_name(".env"))

INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg2.IntegrityError)

_AUTO_ID_TABLES = frozenset(
    {
        "academic_batches",
        "admission_documents",
        "admission_history",
        "admission_requests",
        
        "attendance",
        "audit_log",
        "book_loans",
        "books",
        "class_student_attendance",
        "complaint_history",
        "complaints",
        "faculty_attendance",
        "hostel_attendance",
        "hostel_outings",
        "hostel_students",
        "marks",
        "notices",
        "notice_files",
        "payment_doc_events",
        "payment_docs",
        "programmes",
        "subjects",
        "task_files",
        "task_history",
        "tasks",
        "users",
        "visitors",
    }
)


def use_sqlite():
    return os.environ.get("GES_USE_SQLITE") == "1"


def is_unique_violation(error):
    return isinstance(error, psycopg2.errors.UniqueViolation) or (
        isinstance(error, sqlite3.IntegrityError)
        and "UNIQUE constraint failed" in str(error)
    )


def _replace_qmark_placeholders(sql):
    output = []
    quote = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            output.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    output.append(sql[index + 1])
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
            output.append(char)
        elif char == "?":
            output.append("%s")
        else:
            output.append(char)
        index += 1
    return "".join(output)


def _adapt_sql(query):
    sql = query.strip()
    sql = re.sub(r"\bPRAGMA\s+foreign_keys\s*=\s*(?:ON|OFF)\s*;?", "", sql, flags=re.I)
    if not sql:
        return ""

    sql = re.sub(r"\bBEGIN\s+IMMEDIATE\b", "BEGIN", sql, flags=re.I)
    sql = re.sub(
        r"date\s*\(\s*created_at\s*,\s*'\+5 hours'\s*,\s*'\+30 minutes'\s*\)",
        "(created_at::timestamp + INTERVAL '5 hours 30 minutes')::date",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"admission_date\s+GLOB\s+'\[0-9\]\[0-9\]\[0-9\]\[0-9\]\*'",
        "admission_date ~ '^[0-9]{4}'",
        sql,
        flags=re.I,
    )
    sql = re.sub(
        r"(\b(?:WHERE|AND|OR)\s+)([a-z_][a-z0-9_]*\.)?username\s*=\s*\?",
        lambda match: f"{match.group(1)}lower({match.group(2) or ''}username)=lower(?)",
        sql,
        flags=re.I,
    )
    if re.search(r"\b(?:FROM|UPDATE)\s+programmes\b", sql, flags=re.I):
        sql = re.sub(r"(?<![a-z0-9_])name\s*=\s*\?", "lower(name)=lower(?)", sql, flags=re.I)
    sql = re.sub(r"MAX\s*\(\s*last_no\s*,\s*\?\s*,\s*\?\s*\)", "GREATEST(last_no, ?, ?)", sql, flags=re.I)
    sql = re.sub(r"ORDER\s+BY\s+title\s+COLLATE\s+NOCASE", "ORDER BY lower(title)", sql, flags=re.I)
    sql = re.sub(r"\s+COLLATE\s+NOCASE\b", "", sql, flags=re.I)
    sql = re.sub(r"\bLIKE\b", "ILIKE", sql, flags=re.I)
    sql = _replace_qmark_placeholders(sql)
    sql = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", sql, flags=re.I)
    return sql


def _prepare_statement(query, adapt=True):
    sql = _adapt_sql(query) if adapt else query.strip()
    if not sql:
        return "", False
    # Ensure sql is a string for regex operations (psycopg2 may supply bytes)
    if isinstance(sql, (bytes, bytearray)):
        sql = sql.decode('utf-8')
    ignore_conflicts = bool(re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", sql, flags=re.I))
    if ignore_conflicts:
        sql = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, flags=re.I)
        sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"

    insert = re.match(
        r'\s*INSERT\s+INTO\s+(?:"([a-z_][a-z0-9_]*)"|([a-z_][a-z0-9_]*))(?=\s|\()',
        sql,
        flags=re.I,
    )
    table_name = (insert.group(1) or insert.group(2)).lower() if insert else None
    should_return_id = (
        insert is not None
        and table_name in _AUTO_ID_TABLES
        and not re.search(r"\bRETURNING\b", sql, flags=re.I)
    )
    if should_return_id:
        sql = sql.rstrip().rstrip(";") + " RETURNING id"
    return sql, should_return_id


class PostgresCursor(DictCursor):
    @property
    def lastrowid(self):
        return getattr(self, "_lastrowid", None)

    def execute(self, query, vars=None):
        self._lastrowid = None
        sql, should_return_id = _prepare_statement(
            query, adapt=not getattr(self, "_preserve_sql_literals", False)
        )
        if not sql:
            return self

        result = super().execute(sql, vars)
        if should_return_id:
            row = super().fetchone()
            self._lastrowid = row["id"] if row is not None else None
        return result


class PostgresConnection(psycopg2.extensions.connection):
    def cursor(self, *args, **kwargs):
        kwargs.setdefault("cursor_factory", PostgresCursor)
        return super().cursor(*args, **kwargs)

    def execute(self, query, vars=None):
        if (
            query.strip().upper() in {"BEGIN", "BEGIN IMMEDIATE"}
            and self.get_transaction_status()
            == psycopg2.extensions.TRANSACTION_STATUS_INTRANS
        ):
            return self.cursor()
        cursor = self.cursor()
        cursor.execute(query, vars)
        return cursor

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)


def connect_postgres():
    database_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Add your Neon connection string to the environment or .env file."
        )
    if database_url.startswith("postgres://"):
        database_url = "postgresql://" + database_url[len("postgres://"):]
    kwargs = {
        "connection_factory": PostgresConnection,
        "connect_timeout": 15,
    }
    if (
        "sslmode=" not in database_url
        and "localhost" not in database_url
        and "127.0.0.1" not in database_url
    ):
        kwargs["sslmode"] = "require"
    return psycopg2.connect(database_url, **kwargs)
