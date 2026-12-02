import importlib
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import psycopg2

from db import _adapt_sql, _prepare_statement, connect_postgres, is_unique_violation


class PostgresSqlCompatibilityTests(unittest.TestCase):
    def test_adapts_parameters_and_case_insensitive_search(self):
        self.assertEqual(
            _adapt_sql("SELECT * FROM users WHERE full_name LIKE ?"),
            "SELECT * FROM users WHERE full_name ILIKE %s",
        )
        self.assertEqual(
            _adapt_sql("SELECT * FROM users WHERE username=?"),
            "SELECT * FROM users WHERE lower(username)=lower(%s)",
        )
        self.assertEqual(
            _adapt_sql("UPDATE users SET username=? WHERE id=?"),
            "UPDATE users SET username=%s WHERE id=%s",
        )
        self.assertEqual(
            _adapt_sql("UPDATE users SET username=? WHERE username=?"),
            "UPDATE users SET username=%s WHERE lower(username)=lower(%s)",
        )
        self.assertEqual(
            _adapt_sql("SELECT id FROM programmes WHERE name=?"),
            "SELECT id FROM programmes WHERE lower(name)=lower(%s)",
        )
        self.assertEqual(
            _adapt_sql("SELECT '?' AS symbol, ? AS parameter"),
            "SELECT '?' AS symbol, %s AS parameter",
        )

    def test_adapts_sqlite_schema_declarations(self):
        self.assertEqual(
            _adapt_sql("CREATE TABLE sample(id INTEGER PRIMARY KEY AUTOINCREMENT)"),
            "CREATE TABLE sample(id SERIAL PRIMARY KEY)",
        )

    def test_adapts_sqlite_date_and_pattern_operators(self):
        self.assertEqual(
            _adapt_sql(
                "SELECT date(created_at,'+5 hours','+30 minutes') "
                "FROM visitors WHERE admission_date GLOB '[0-9][0-9][0-9][0-9]*'"
            ),
            "SELECT (created_at::timestamp + INTERVAL '5 hours 30 minutes')::date "
            "FROM visitors WHERE admission_date ~ '^[0-9]{4}'",
        )

    def test_insert_statements_preserve_sqlite_lastrowid_behavior(self):
        insert, returns_id = _prepare_statement(
            'INSERT INTO "users"(username) VALUES(?)'
        )
        self.assertEqual(insert, 'INSERT INTO "users"(username) VALUES(%s) RETURNING id')
        self.assertTrue(returns_id)

        ignored, returns_id = _prepare_statement(
            "INSERT OR IGNORE INTO reg_counter(id,last_no) VALUES(?,?)"
        )
        self.assertEqual(
            ignored,
            "INSERT INTO reg_counter(id,last_no) VALUES(%s,%s) ON CONFLICT DO NOTHING",
        )
        self.assertFalse(returns_id)

    def test_bulk_insert_literals_are_not_rewritten(self):
        insert, returns_id = _prepare_statement(
            "INSERT INTO users(full_name) VALUES ('LIKE ?')",
            adapt=False,
        )
        self.assertEqual(
            insert,
            "INSERT INTO users(full_name) VALUES ('LIKE ?') RETURNING id",
        )
        self.assertTrue(returns_id)

    def test_unique_violation_detection_supports_both_backends(self):
        self.assertTrue(
            is_unique_violation(psycopg2.errors.UniqueViolation("duplicate key"))
        )
        self.assertTrue(
            is_unique_violation(
                sqlite3.IntegrityError("UNIQUE constraint failed: items.code")
            )
        )
        self.assertFalse(is_unique_violation(ValueError("unrelated error")))

    def test_connect_postgres_normalizes_scheme_and_enforces_ssl_for_remote(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgres://user:pass@ep-demo.neon.tech/neondb"}, clear=False):
            with patch("db.psycopg2.connect") as mock_connect:
                connect_postgres()
                mock_connect.assert_called_once()
                args, kwargs = mock_connect.call_args
                self.assertEqual(args[0], "postgresql://user:pass@ep-demo.neon.tech/neondb")
                self.assertEqual(kwargs["sslmode"], "require")
                self.assertEqual(kwargs["connect_timeout"], 15)

    def test_production_env_vars_and_healthz_endpoint(self):
        tmp = tempfile.mkdtemp()
        env = {
            "GES_USE_SQLITE": "1",
            "GES_INSTANCE": tmp,
            "SECRET_KEY": "render-secret-key-test",
            "RENDER": "true",
        }
        with patch.dict(os.environ, env, clear=False):
            import app as ges_app
            reloaded = importlib.reload(ges_app)
            self.assertEqual(reloaded.app.config["SECRET_KEY"], "render-secret-key-test")
            self.assertTrue(reloaded.app.config["SESSION_COOKIE_SECURE"])
            self.assertTrue(hasattr(reloaded.H, "INTEGRITY_ERRORS"))
            self.assertTrue(hasattr(reloaded.H, "is_unique_violation"))
            resp = reloaded.app.test_client().get("/healthz")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_data(as_text=True), "ok")


if __name__ == "__main__":
    unittest.main()
