import atexit
import io
import os
import re
import shutil
import sqlite3
import tempfile
import unittest


TEMP_ROOT = tempfile.mkdtemp(prefix="recycling-tests-")
atexit.register(shutil.rmtree, TEMP_ROOT, ignore_errors=True)
os.environ["DB_PATH"] = os.path.join(TEMP_ROOT, "unused.sqlite3")

import app as inventory
from werkzeug.security import generate_password_hash


class InventoryFeatureTests(unittest.TestCase):
    def setUp(self):
        self.db_path = os.path.join(TEMP_ROOT, f"test-{self._testMethodName}.sqlite3")
        if os.path.exists(self.db_path):
            os.unlink(self.db_path)
        inventory.DB_PATH = self.db_path
        inventory.app.config.update(TESTING=True, MAX_CONTENT_LENGTH=10 * 1024 * 1024)
        inventory.init_db()
        with sqlite3.connect(self.db_path) as connection:
            cursor = connection.execute(
                "insert into users(username,password_hash,created_at,role) values(?,?,?,'admin')",
                ("Admin", generate_password_hash("password123"), "2026-01-01"),
            )
            self.admin_id = cursor.lastrowid
            self.material_id = connection.execute("select id from materials order by id limit 1").fetchone()[0]
        self.client = inventory.app.test_client()
        with self.client.session_transaction() as browser_session:
            browser_session["authenticated"] = True
            browser_session["user_id"] = self.admin_id
            browser_session["csrf_token"] = "test-csrf"
        self.token = "test-csrf"

    def post(self, url, data):
        data["csrf_token"] = self.token
        return self.client.post(url, data=data)

    def value(self, sql, params=()):
        with sqlite3.connect(self.db_path) as connection:
            return connection.execute(sql, params).fetchone()[0]

    def create_intake(self, date, supplier="Supplier A", gross=100, price=2):
        return self.post("/intake", {
            "date": date, "party": supplier, "material": self.material_id,
            "gross": str(gross), "tare": "0", "deduct": "0", "price": str(price),
            "paid": "0", "method": "Cash",
        })

    def test_inventory_corrections_guard_history_and_reverse_stock(self):
        self.create_intake("2026-03-01")
        self.post("/sales", {
            "date": "2026-03-02", "party": "Buyer A", "material": self.material_id,
            "kg": "10", "price": "5", "paid": "0", "method": "Cash",
        })
        self.create_intake("2026-03-03", supplier="Supplier B", gross=100, price=3)
        edit_page = self.client.get("/transactions/intake/2")
        self.assertEqual(edit_page.status_code, 200)

        blocked = self.post("/transactions/intake/1", {
            "date": "2026-03-01", "party": "Supplier A", "material": self.material_id,
            "gross": "110", "tare": "0", "deduct": "0", "price": "2",
        })
        self.assertEqual(blocked.status_code, 302)
        self.assertEqual(self.value("select gross from intakes where id=1"), 100)

        updated = self.post("/transactions/intake/2", {
            "date": "2026-03-03", "party": "Supplier B", "material": self.material_id,
            "gross": "120", "tare": "0", "deduct": "0", "price": "3",
        })
        self.assertEqual(updated.status_code, 302)
        self.assertEqual(self.value("select stock_kg from materials where id=?", (self.material_id,)), 210)

        voided = self.post("/transactions/intake/2/void", {})
        self.assertEqual(voided.status_code, 302)
        self.assertEqual(self.value("select stock_kg from materials where id=?", (self.material_id,)), 90)
        self.assertEqual(self.value("select voided from intakes where id=2"), 1)

    def test_reports_statements_and_documents_render(self):
        self.create_intake("2026-04-04")
        self.post("/sales", {
            "date": "2026-04-05", "party": "Buyer B", "material": self.material_id,
            "kg": "10", "price": "5", "paid": "0", "method": "Cash",
        })
        report = self.client.get("/reports?period=month&start=2026-04-01&end=2026-04-30")
        self.assertEqual(report.status_code, 200)
        self.assertIn(b"2026-04", report.data)
        statements = self.client.get("/statements?party=2&start=2026-04-01&end=2026-04-30")
        self.assertEqual(statements.status_code, 200)
        document = self.client.get("/document/sale/1")
        self.assertEqual(document.status_code, 200)
        self.assertIn(b"Sales invoice", document.data)
        for path in ("/", "/transactions", "/profit", "/materials", "/users", "/account"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_low_stock_threshold_appears_on_dashboard(self):
        created = self.post("/materials", {
            "action": "add", "name": "Alert cardboard", "buy": "1", "sell": "2",
            "min_stock": "15",
        })
        self.assertEqual(created.status_code, 302)
        dashboard = self.client.get("/")
        self.assertIn(b"Low-stock alerts", dashboard.data)
        self.assertIn(b"Alert cardboard", dashboard.data)
        self.assertIn(b"15", dashboard.data)

    def test_sales_losses_and_payments_can_be_corrected_and_voided(self):
        self.create_intake("2026-06-01", gross=50, price=4)
        self.post("/sales", {
            "date": "2026-06-02", "party": "Buyer C", "material": self.material_id,
            "kg": "10", "price": "10", "paid": "0", "method": "Cash",
        })
        self.post("/transactions/sale/1", {
            "date": "2026-06-02", "party": "Buyer C", "material": self.material_id,
            "kg": "8", "price": "12",
        })
        self.assertEqual(self.value("select kg from sales where id=1"), 8)
        self.assertEqual(self.value("select stock_kg from materials where id=?", (self.material_id,)), 42)
        self.post("/transactions/sale/1/void", {})
        self.assertEqual(self.value("select stock_kg from materials where id=?", (self.material_id,)), 50)

        self.post("/losses", {
            "date": "2026-06-03", "material": self.material_id, "kg": "5", "reason": "Other",
        })
        self.post("/transactions/loss/1", {
            "date": "2026-06-04", "material": self.material_id, "kg": "6", "reason": "Other",
        })
        self.assertEqual(self.value("select kg from losses where id=1"), 6)
        self.post("/transactions/loss/1/void", {})
        self.assertEqual(self.value("select stock_kg from materials where id=?", (self.material_id,)), 50)

        self.post("/payments", {
            "date": "2026-06-05", "kind": "s", "party": "Supplier A",
            "amount": "40", "method": "Cash",
        })
        self.post("/transactions/payment/1", {
            "date": "2026-06-06", "kind": "s", "party": "Supplier A",
            "amount": "60", "method": "Cheque",
        })
        self.assertEqual(self.value("select amount from payments where id=1"), 60)
        self.post("/transactions/payment/1/void", {})
        self.assertEqual(self.value("select voided from payments where id=1"), 1)

    def test_admin_creates_staff_and_audit_logs(self):
        response = self.post("/users", {
            "action": "create", "username": "worker", "password": "long-password",
            "role": "staff",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.value("select role from users where username='worker'"), "staff")
        self.assertEqual(self.value("select count(*) from activity_log where action='create' and entity_type='user'"), 1)

        self.post("/logout", {})
        login_page = self.client.get("/login")
        login_token = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data).group(1).decode()
        login = self.client.post("/login", data={"username": "worker", "password": "long-password",
                                                 "csrf_token": login_token})
        self.assertEqual(login.status_code, 302)
        self.assertEqual(self.client.get("/users").status_code, 403)
        self.assertEqual(self.value("select count(*) from activity_log where action='sign in' and username='worker'"), 1)

    def test_first_login_bootstraps_admin(self):
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("delete from users")
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
            browser_session["csrf_token"] = self.token
        setup = self.client.post("/login", data={
            "username": "Admin", "password": "admin", "confirm_password": "admin",
            "csrf_token": self.token,
        })
        self.assertEqual(setup.status_code, 302)
        self.assertEqual(self.value("select role from users where username='Admin'"), "admin")
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_backup_download_and_restore(self):
        self.create_intake("2026-05-01")
        backup = self.client.get("/admin/backup")
        self.assertEqual(backup.status_code, 200)
        self.assertTrue(backup.data.startswith(b"SQLite format 3"))

        restored = self.client.post(
            "/admin/restore",
            data={"csrf_token": self.token,
                  "backup": (io.BytesIO(backup.data), "backup.sqlite3")},
            content_type="multipart/form-data",
        )
        self.assertEqual(restored.status_code, 302)
        self.assertEqual(self.value("select count(*) from intakes"), 1)

    def test_existing_database_migrates_without_losing_stock(self):
        legacy_path = os.path.join(TEMP_ROOT, "legacy.sqlite3")
        if os.path.exists(legacy_path):
            os.unlink(legacy_path)
        with sqlite3.connect(legacy_path) as connection:
            connection.executescript("""
                create table users(id integer primary key, username text unique not null, password_hash text not null, created_at text not null);
                create table materials(id integer primary key, name text unique not null, buy_price real default 0, sell_price real default 0, stock_kg real default 0, stock_value real default 0);
                create table parties(id integer primary key, name text not null, kind text not null, unique(name,kind));
                create table intakes(id integer primary key, date text, party_id int, material_id int, gross real, net real, price real, cost real);
                create table sorts(id integer primary key, date text, material_id int, kg real, loss_kg real, process_cost real);
                create table sales(id integer primary key, date text, party_id int, material_id int, kg real, price real, revenue real, cogs real);
                create table losses(id integer primary key, date text, material_id int, kg real, value real, reason text);
                create table payments(id integer primary key, date text, kind text, party_id int, amount real, method text);
                insert into materials(name,stock_kg,stock_value) values('Legacy PET',12.5,31.25);
            """)
        inventory.DB_PATH = legacy_path
        inventory.init_db()
        with sqlite3.connect(legacy_path) as connection:
            self.assertEqual(connection.execute("select stock_kg,stock_value,min_stock from materials where name='Legacy PET'").fetchone(),
                             (12.5, 31.25, 0.0))
            self.assertIn("voided", {r[1] for r in connection.execute("pragma table_info(sales)")})
            self.assertIn("role", {r[1] for r in connection.execute("pragma table_info(users)")})
        inventory.DB_PATH = self.db_path


if __name__ == "__main__":
    unittest.main()
