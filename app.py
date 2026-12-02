"""Recycling Inventory System (Flask + SQLite). Run: python app.py"""
import os
import hmac
import math
import secrets
import sqlite3
import csv
import io
import tempfile
from contextlib import closing
from datetime import date, datetime
from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE, "recycling.db"))
CURRENCY = os.environ.get("CURRENCY", "UGX")
METHODS = ["Cash", "Mobile money", "Bank transfer", "Cheque"]
REASONS = ["Moisture", "Contamination", "Spoilage", "Theft", "Spillage",
           "Weighing error", "Rejected by buyer", "Other"]

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  MAX_CONTENT_LENGTH=100 * 1024 * 1024)


# ---------- database helpers ----------
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def q(sql, *args):
    return db().execute(sql, args).fetchall()


def init_db():
    with closing(sqlite3.connect(DB_PATH)) as c:
        with c:
            with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as schema_file:
                c.executescript(schema_file.read())
            migrations = {
                "users": {"role": "text not null default 'admin'", "active": "integer not null default 1"},
                "materials": {"min_stock": "real not null default 0"},
                "intakes": {"voided": "integer not null default 0"},
                "sorts": {"voided": "integer not null default 0"},
                "sales": {"voided": "integer not null default 0"},
                "losses": {"voided": "integer not null default 0"},
                "payments": {"voided": "integer not null default 0"},
            }
            for table, columns in migrations.items():
                existing = {row[1] for row in c.execute(f"pragma table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        c.execute(f"alter table {table} add column {name} {definition}")
            if not c.execute("select 1 from materials").fetchone():
                for n in ["PET plastic", "HDPE plastic", "Cardboard", "Aluminium cans", "Scrap metal"]:
                    c.execute("insert into materials(name) values(?)", (n,))


def get_party(name, kind):
    name = name.strip()
    row = db().execute("select id from parties where lower(name)=lower(?) and kind=?", (name, kind)).fetchone()
    if row:
        return row["id"]
    return db().execute("insert into parties(name, kind) values(?,?)", (name, kind)).lastrowid


def get_mat(mid):
    return db().execute("select * from materials where id=?", (mid,)).fetchone()


def avg_cost(m):
    return m["stock_value"] / m["stock_kg"] if m["stock_kg"] > 0 else 0


# ---------- small utilities ----------
def num(key, required=False):
    raw = request.form.get(key)
    if raw is None or not raw.strip():
        if required:
            raise ValueError(f"Enter a value for {key}.")
        return 0.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"Enter a valid number for {key}.") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{key} must be a finite, non-negative number.")
    return value


def form_date():
    try:
        return date.fromisoformat(request.form.get("date", ""))
    except ValueError as exc:
        raise ValueError("Enter a valid date.") from exc


def form_material(key="material"):
    raw = request.form.get(key, "")
    try:
        material_id = int(raw)
    except ValueError as exc:
        raise ValueError("Choose a valid material.") from exc
    material = get_mat(material_id)
    if not material:
        raise ValueError("Choose a valid material.")
    return material


def form_choice(key, choices):
    value = request.form.get(key, "")
    if value not in choices:
        raise ValueError(f"Choose a valid {key}.")
    return value


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@app.template_filter("fmt")
def fmt(v):
    return f"{(v or 0):,.2f}".rstrip("0").rstrip(".")


def opts(pairs):
    return [(str(v), l) for v, l in pairs]


def mat_opts():
    return opts((m["id"], m["name"]) for m in q("select id,name from materials order by name"))


def field(name, label, type="text", **kw):
    return dict(name=name, label=label, type=type, **kw)


def names(kind):
    return [r["name"] for r in q("select name from parties where kind=? order by name", kind)]


def log_action(action, entity_type, entity_id=None, details=""):
    user = g.get("user")
    db().execute(
        "insert into activity_log(date,user_id,username,action,entity_type,entity_id,details) values(?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), user["id"] if user else None,
         user["username"] if user else "system", action, entity_type, entity_id, details[:500]),
    )


def require_admin():
    if not g.get("user") or g.user["role"] != "admin":
        abort(403)


def validate_range(start, end):
    try:
        start_date = date.fromisoformat(start) if start else None
        end_date = date.fromisoformat(end) if end else None
    except ValueError as exc:
        raise ValueError("Choose valid start and end dates.") from exc
    if start_date and end_date and start_date > end_date:
        raise ValueError("The start date must be on or before the end date.")
    return start_date.isoformat() if start_date else None, end_date.isoformat() if end_date else None


def ensure_no_later_movements(material_ids, before_date, table, record_id):
    material_ids = sorted({int(mid) for mid in material_ids if mid is not None})
    if not material_ids:
        return
    marks = ",".join("?" for _ in material_ids)
    params = tuple(material_ids + [before_date]) * 5
    rows = q(
        f"""select 'intakes' source,id,date from intakes where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sales',id,date from sales where voided=0 and material_id in ({marks}) and date>=?
            union all select 'losses',id,date from losses where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sorts',id,date from sorts where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sort_outputs',o.id,s.date from sort_outputs o join sorts s on s.id=o.sort_id
              where s.voided=0 and o.material_id in ({marks}) and s.date>=?""",
        *params,
    )
    if any(not (row["source"] == table and row["id"] == record_id) for row in rows):
        raise ValueError(
            "This stock transaction has later material movements. Correct the later records first to preserve weighted-average costing."
        )


def movement_rows(material_id=None, limit=20):
    where = "" if material_id is None else "where material_id=?"
    args = () if material_id is None else (material_id,)
    rows = q(
        f"""select * from (
          select i.date, 'Intake' type, m.name material, i.net kg, i.cost value, i.material_id
            from intakes i join materials m on m.id=i.material_id where i.voided=0
          union all select s.date, 'Sale', m.name, -s.kg, s.revenue, s.material_id
            from sales s join materials m on m.id=s.material_id where s.voided=0
          union all select l.date, 'Loss', m.name, -l.kg, -l.value, l.material_id
            from losses l join materials m on m.id=l.material_id where l.voided=0
          union all select s.date, 'Sorted input', m.name, -s.kg, 0, s.material_id
            from sorts s join materials m on m.id=s.material_id where s.voided=0
          union all select s.date, 'Sorted output', m.name, o.kg, 0, o.material_id
            from sort_outputs o join sorts s on s.id=o.sort_id join materials m on m.id=o.material_id where s.voided=0
        ) movement {where} order by date desc limit ?""",
        *(args + (limit,)),
    )
    return rows


def render(title, fields=(), tables=(), hint="", datalist=None, button="Save", export_type=None):
    return render_template("page.html", title=title, fields=fields, tables=tables,
                           hint=hint, datalist=datalist or [], button=button, export_type=export_type)


def done(endpoint, msg="Saved"):
    db().commit()
    flash(msg)
    return redirect(url_for(endpoint))


def fail(endpoint, msg):
    flash(msg, "error")
    return redirect(url_for(endpoint))


@app.context_processor
def inject():
    tabs = [("dashboard", "Dashboard"), ("intake", "Intake"), ("sorting", "Sorting"),
            ("sales", "Sales"), ("losses", "Losses"), ("payments", "Payments"),
            ("transactions", "Transactions"), ("reports", "Reports"),
            ("statements", "Statements"), ("profit", "Profit"),
            ("materials", "Materials")]
    if g.get("user") and g.user["role"] == "admin":
        tabs.append(("users", "Users & audit"))
    return dict(currency=CURRENCY, today=date.today().isoformat(), csrf_value=csrf_token(),
                authenticated=bool(session.get("authenticated")), current_user=g.get("user"),
                tabs=tabs)


@app.before_request
def protect_pages():
    csrf_token()
    if request.method == "POST":
        submitted = request.form.get("csrf_token", "")
        if not hmac.compare_digest(submitted, session["csrf_token"]):
            abort(400, description="Invalid form token. Reload the page and try again.")
    if request.endpoint not in ("login", "static") and not session.get("authenticated"):
        return redirect(url_for("login"))
    g.user = None
    if session.get("authenticated"):
        user_id = session.get("user_id")
        user = db().execute("select * from users where id=? and active=1", (user_id,)).fetchone() if user_id else None
        if not user:
            session.clear()
            return redirect(url_for("login"))
        g.user = user


@app.errorhandler(ValueError)
def invalid_form(error):
    if request.endpoint:
        flash(str(error), "error")
        return redirect(url_for(request.endpoint, **(request.view_args or {})))
    abort(400)


@app.route("/login", methods=["GET", "POST"])
def login():
    first_setup = db().execute("select 1 from users limit 1").fetchone() is None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if first_setup:
            confirm = request.form.get("confirm_password", "")
            if username.lower() != "admin":
                flash("The first account must use username Admin.", "error")
            elif password != "admin":
                flash("The first account password must be admin.", "error")
            elif confirm != password:
                flash("Password and confirmation do not match.", "error")
            else:
                cursor = db().execute(
                    "insert into users(username,password_hash,created_at,role) values(?,?,?,'admin')",
                    ("Admin", generate_password_hash(password), date.today().isoformat()),
                )
                db().commit()
                session.clear()
                session["authenticated"] = True
                session["user_id"] = cursor.lastrowid
                g.user = db().execute("select * from users where id=?", (cursor.lastrowid,)).fetchone()
                log_action("first setup", "user", cursor.lastrowid)
                db().commit()
                csrf_token()
                return redirect(url_for("dashboard"))
        else:
            user = db().execute("select * from users where lower(username)=lower(?) and active=1", (username,)).fetchone()
            if user and check_password_hash(user["password_hash"], password):
                session.clear()
                session["authenticated"] = True
                session["user_id"] = user["id"]
                g.user = user
                log_action("sign in", "user", user["id"])
                db().commit()
                csrf_token()
                return redirect(url_for("dashboard"))
            flash("Incorrect username or password.", "error")
    return render_template("login.html", first_setup=first_setup)


@app.route("/logout", methods=["POST"])
def logout():
    if g.get("user"):
        log_action("sign out", "user", g.user["id"])
        db().commit()
    session.clear()
    return redirect(url_for("login"))


TRANSACTION_TABLES = {
    "intake": "intakes",
    "sale": "sales",
    "loss": "losses",
    "payment": "payments",
}


def load_transaction(kind, record_id):
    table = TRANSACTION_TABLES.get(kind)
    if not table:
        abort(404)
    joins = {
        "intake": "select t.*,p.name party,m.name material from intakes t join parties p on p.id=t.party_id join materials m on m.id=t.material_id where t.id=?",
        "sale": "select t.*,p.name party,m.name material from sales t join parties p on p.id=t.party_id join materials m on m.id=t.material_id where t.id=?",
        "loss": "select t.*,m.name material from losses t join materials m on m.id=t.material_id where t.id=?",
        "payment": "select t.*,p.name party from payments t join parties p on p.id=t.party_id where t.id=?",
    }
    row = db().execute(joins[kind], (record_id,)).fetchone()
    if not row:
        abort(404)
    return row


def change_stock(material_id, kg, value):
    material = get_mat(material_id)
    if not material:
        raise ValueError("The transaction references a missing material.")
    new_kg = material["stock_kg"] + kg
    new_value = material["stock_value"] + value
    if new_kg < -1e-8 or new_value < -1e-6:
        raise ValueError("There is not enough stock to reverse this transaction.")
    if abs(new_kg) < 1e-8:
        new_kg = 0
    if abs(new_value) < 1e-6:
        new_value = 0
    db().execute("update materials set stock_kg=?,stock_value=? where id=?",
                 (new_kg, new_value, material_id))


def all_material_movements_after(material_ids, start_date):
    marks = ",".join("?" for _ in material_ids)
    params = tuple(material_ids) + (start_date,)
    return q(
        f"""select 'intakes' source,id,date from intakes where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sales',id,date from sales where voided=0 and material_id in ({marks}) and date>=?
            union all select 'losses',id,date from losses where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sorts',id,date from sorts where voided=0 and material_id in ({marks}) and date>=?
            union all select 'sort_outputs',o.id,s.date from sort_outputs o join sorts s on s.id=o.sort_id
              where s.voided=0 and o.material_id in ({marks}) and s.date>=?""",
        *(params * 5),
    )


def edit_transaction(kind, record_id, row):
    f = request.form
    tx_date = form_date().isoformat()
    if kind == "payment":
        amount = num("amount", required=True)
        if amount <= 0:
            raise ValueError("Amount must be greater than zero.")
        pay_kind = form_choice("kind", ("s", "b"))
        method = form_choice("method", METHODS)
        party_name = f.get("party", "").strip()
        if not party_name:
            raise ValueError("Enter a party name.")
        party_id = get_party(party_name, pay_kind)
        db().execute("update payments set date=?,kind=?,party_id=?,amount=?,method=? where id=?",
                     (tx_date, pay_kind, party_id, amount, method, record_id))
        return

    original_material = row["material_id"]
    material = form_material()
    original_date = min(row["date"], tx_date)
    material_ids = [original_material, material["id"]]
    movement_table = TRANSACTION_TABLES[kind]
    movements = all_material_movements_after(sorted(set(material_ids)), original_date)
    if any(not (m["source"] == movement_table and m["id"] == record_id) for m in movements):
        raise ValueError(
            "This stock transaction has later material movements. Correct the later records first to preserve weighted-average costing."
        )

    if kind == "intake":
        gross = num("gross", required=True)
        tare, deduction = num("tare"), num("deduct")
        price = num("price", required=True)
        net = gross - tare - deduction
        if net <= 0:
            raise ValueError("Net weight must be above zero.")
        party_name = f.get("party", "").strip()
        if not party_name:
            raise ValueError("Enter a supplier.")
        party_id = get_party(party_name, "s")
        change_stock(original_material, -row["net"], -row["cost"])
        cost = net * price
        change_stock(material["id"], net, cost)
        db().execute("update intakes set date=?,party_id=?,material_id=?,gross=?,net=?,price=?,cost=? where id=?",
                     (tx_date, party_id, material["id"], gross, net, price, cost, record_id))
    elif kind == "sale":
        kg, price = num("kg", required=True), num("price", required=True)
        party_name = f.get("party", "").strip()
        if kg <= 0 or not party_name:
            raise ValueError("Enter a buyer and a positive sale weight.")
        party_id = get_party(party_name, "b")
        change_stock(original_material, row["kg"], row["cogs"])
        new_material = get_mat(material["id"])
        if kg > new_material["stock_kg"] + 1e-9:
            raise ValueError(f"Sale weight cannot exceed {fmt(new_material['stock_kg'])} kg in stock.")
        cogs = kg * avg_cost(new_material)
        change_stock(material["id"], -kg, -cogs)
        db().execute("update sales set date=?,party_id=?,material_id=?,kg=?,price=?,revenue=?,cogs=? where id=?",
                     (tx_date, party_id, material["id"], kg, price, kg * price, cogs, record_id))
    else:
        kg, reason = num("kg", required=True), form_choice("reason", REASONS)
        if kg <= 0:
            raise ValueError("Loss weight must be above zero.")
        change_stock(original_material, row["kg"], row["value"])
        new_material = get_mat(material["id"])
        if kg > new_material["stock_kg"] + 1e-9:
            raise ValueError(f"Loss weight cannot exceed {fmt(new_material['stock_kg'])} kg in stock.")
        value = kg * avg_cost(new_material)
        change_stock(material["id"], -kg, -value)
        db().execute("update losses set date=?,material_id=?,kg=?,value=?,reason=? where id=?",
                     (tx_date, material["id"], kg, value, reason, record_id))


@app.route("/transactions")
def transactions():
    transactions = []
    queries = [
        ("intake", "Intake", "select i.id,i.date,p.name party,m.name material,i.cost amount,i.voided from intakes i join parties p on p.id=i.party_id join materials m on m.id=i.material_id"),
        ("sale", "Sale", "select s.id,s.date,p.name party,m.name material,s.revenue amount,s.voided from sales s join parties p on p.id=s.party_id join materials m on m.id=s.material_id"),
        ("loss", "Loss", "select l.id,l.date,'' party,m.name material,l.value amount,l.voided from losses l join materials m on m.id=l.material_id"),
        ("payment", "Payment/receipt", "select y.id,y.date,p.name party,case y.kind when 's' then 'Supplier payment' else 'Buyer receipt' end material,y.amount,y.voided from payments y join parties p on p.id=y.party_id"),
    ]
    for kind, label, sql in queries:
        for row in q(sql + " order by 2 desc,1 desc limit 100"):
            transactions.append({**dict(row), "kind": kind, "label": label})
    transactions.sort(key=lambda item: (item["date"], item["id"]), reverse=True)
    return render_template("transactions.html", transactions=transactions[:200])


@app.route("/transactions/<kind>/<int:record_id>", methods=["GET", "POST"])
def transaction_edit(kind, record_id):
    row = load_transaction(kind, record_id)
    if row["voided"]:
        abort(410, description="Voided transactions cannot be changed.")
    if request.method == "POST":
        try:
            edit_transaction(kind, record_id, row)
            log_action("edit", kind, record_id)
            db().commit()
            flash("Transaction updated.")
            return redirect(url_for("transactions"))
        except sqlite3.IntegrityError:
            db().rollback()
            flash("That party name already exists or could not be saved.", "error")
    materials = q("select id,name from materials order by name")
    return render_template("transaction_edit.html", kind=kind, row=row, materials=materials,
                           methods=METHODS, reasons=REASONS)


@app.route("/transactions/<kind>/<int:record_id>/void", methods=["POST"])
def transaction_void(kind, record_id):
    row = load_transaction(kind, record_id)
    if row["voided"]:
        abort(410, description="This transaction is already voided.")
    try:
        if kind != "payment":
            ensure_no_later_movements([row["material_id"]], row["date"], TRANSACTION_TABLES[kind], record_id)
            if kind == "intake":
                change_stock(row["material_id"], -row["net"], -row["cost"])
            elif kind == "sale":
                change_stock(row["material_id"], row["kg"], row["cogs"])
            elif kind == "loss":
                change_stock(row["material_id"], row["kg"], row["value"])
    except ValueError as error:
        db().rollback()
        return fail("transactions", str(error))
    db().execute(f"update {TRANSACTION_TABLES[kind]} set voided=1 where id=?", (record_id,))
    log_action("void", kind, record_id)
    return done("transactions", "Transaction voided")


# ---------- pages ----------
@app.route("/export/<kind>.csv")
def export_csv(kind):
    exports = {
        "intakes": ("Date,Supplier,Material,Gross kg,Net kg,Price,Cost\n", "select i.date,p.name,m.name,i.gross,i.net,i.price,i.cost from intakes i join parties p on p.id=i.party_id join materials m on m.id=i.material_id where i.voided=0 order by i.id"),
        "sorting": ("Date,Input material,Input kg,Loss kg,Processing cost\n", "select s.date,m.name,s.kg,s.loss_kg,s.process_cost from sorts s join materials m on m.id=s.material_id where s.voided=0 order by s.id"),
        "sales": ("Date,Buyer,Material,Kg,Price,Revenue,COGS\n", "select s.date,p.name,m.name,s.kg,s.price,s.revenue,s.cogs from sales s join parties p on p.id=s.party_id join materials m on m.id=s.material_id where s.voided=0 order by s.id"),
        "losses": ("Date,Material,Kg,Value,Reason\n", "select l.date,m.name,l.kg,l.value,l.reason from losses l join materials m on m.id=l.material_id where l.voided=0 order by l.id"),
        "payments": ("Date,Type,Party,Amount,Method\n", "select y.date,case y.kind when 's' then 'Paid supplier' else 'Received from buyer' end,p.name,y.amount,y.method from payments y join parties p on p.id=y.party_id where y.voided=0 order by y.id"),
    }
    if kind not in exports:
        abort(404)
    header, sql = exports[kind]
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(header.strip().split(','))
    writer.writerows([tuple(r) for r in q(sql)])
    return Response(stream.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={kind}.csv"})


@app.route("/")
def dashboard():
    mats = q("select * from materials order by name")
    pur = q("select coalesce(sum(cost),0) v, coalesce(sum(net),0) k from intakes where voided=0")[0]
    sal = q("select coalesce(sum(revenue),0) r, coalesce(sum(cogs),0) c from sales where voided=0")[0]
    los = q("select coalesce(sum(value),0) v, coalesce(sum(kg),0) k from losses where voided=0")[0]
    owed = sum(max(0, x["bal"]) for x in balances("s"))
    owing = sum(max(0, x["bal"]) for x in balances("b"))
    cards = [("Stock on hand", fmt(sum(m["stock_kg"] for m in mats)) + " kg"),
             ("Stock value", f"{CURRENCY} {fmt(sum(m['stock_value'] for m in mats))}"),
             ("Purchases", f"{CURRENCY} {fmt(pur['v'])}"), ("Sales", f"{CURRENCY} {fmt(sal['r'])}"),
             ("Gross profit", f"{CURRENCY} {fmt(sal['r'] - sal['c'])}"),
             ("Net after losses", f"{CURRENCY} {fmt(sal['r'] - sal['c'] - los['v'])}"),
             ("Loss rate", f"{fmt(los['k'] / pur['k'] * 100 if pur['k'] else 0)}%"),
             ("Owed to suppliers", f"{CURRENCY} {fmt(owed)}"), ("Owed by buyers", f"{CURRENCY} {fmt(owing)}")]
    rows = [[m["name"], fmt(m["stock_kg"]), fmt(avg_cost(m)), fmt(m["stock_value"])] for m in mats]
    alerts = [[m["name"], fmt(m["stock_kg"]), fmt(m["min_stock"])] for m in mats
              if m["min_stock"] > 0 and m["stock_kg"] <= m["min_stock"]]
    movement = [[r["date"], r["type"], r["material"], fmt(r["kg"]), fmt(r["value"])]
                for r in movement_rows(limit=12)]
    return render_template("dashboard.html", cards=cards,
                           tables=[("Stock by material", ["Material", "Kg", "Avg cost/kg", "Value"], rows),
                                   ("Low-stock alerts", ["Material", "On hand (kg)", "Alert below (kg)"], alerts),
                                   ("Recent inventory movement", ["Date", "Movement", "Material", "Kg (+/-)", "Value"], movement)])


def balances(kind):
    if kind == "s":
        sql = """select p.name, coalesce((select sum(cost) from intakes where party_id=p.id and voided=0),0)
                 - coalesce((select sum(amount) from payments where party_id=p.id and kind='s' and voided=0),0) bal
                 from parties p where p.kind='s'"""
    else:
        sql = """select p.name, coalesce((select sum(revenue) from sales where party_id=p.id and voided=0),0)
                 - coalesce((select sum(amount) from payments where party_id=p.id and kind='b' and voided=0),0) bal
                 from parties p where p.kind='b'"""
    return q(sql)


def date_filter(column, start, end):
    clauses, params = "", []
    if start:
        clauses += f" and {column}>=?"
        params.append(start)
    if end:
        clauses += f" and {column}<=?"
        params.append(end)
    return clauses, params


@app.route("/reports")
def reports():
    period = request.args.get("period", "day")
    if period not in ("day", "month", "custom"):
        raise ValueError("Choose a valid reporting period.")
    start_arg, end_arg = request.args.get("start", ""), request.args.get("end", "")
    if not start_arg and not end_arg and period == "day":
        start_arg = end_arg = date.today().isoformat()
    elif not start_arg and not end_arg and period == "month":
        today = date.today()
        start_arg, end_arg = today.replace(day=1).isoformat(), today.isoformat()
    start, end = validate_range(start_arg, end_arg)
    date_clause, params = date_filter("date", start, end)
    intake = q(f"select coalesce(sum(cost),0) total from intakes where voided=0{date_clause}", *params)[0]["total"]
    sales_total = q(f"select coalesce(sum(revenue),0) total from sales where voided=0{date_clause}", *params)[0]["total"]
    cogs = q(f"select coalesce(sum(cogs),0) total from sales where voided=0{date_clause}", *params)[0]["total"]
    loss_total = q(f"select coalesce(sum(value),0) total from losses where voided=0{date_clause}", *params)[0]["total"]
    group_expr = "date" if period != "month" else "substr(date,1,7)"
    rows = q(
        f"""select {group_expr} period, sum(purchases) purchases, sum(revenue) revenue, sum(cogs) cogs, sum(losses) losses
            from (
              select date,cost purchases,0 revenue,0 cogs,0 losses from intakes where voided=0{date_clause}
              union all
              select date,0,revenue,cogs,0 from sales where voided=0{date_clause}
              union all
              select date,0,0,0,value from losses where voided=0{date_clause}
            ) grouped group by {group_expr} order by period desc""",
        *(params * 3),
    )
    report_rows = [[r["period"], fmt(r["purchases"]), fmt(r["revenue"]), fmt(r["cogs"]),
                    fmt(r["losses"]), fmt(r["revenue"] - r["cogs"] - r["losses"])] for r in rows]
    return render_template("reports.html", start=start or "", end=end or "", period=period, currency=CURRENCY,
                           purchases=fmt(intake), revenue=fmt(sales_total), cogs=fmt(cogs),
                           losses=fmt(loss_total), net_profit=fmt(sales_total - cogs - loss_total),
                           rows=report_rows)


@app.route("/statements")
def statements():
    start, end = validate_range(request.args.get("start", ""), request.args.get("end", ""))
    parties = q("select id,name,kind from parties order by kind,name")
    try:
        party_id = int(request.args.get("party", ""))
    except ValueError:
        party_id = 0
    party = db().execute("select * from parties where id=?", (party_id,)).fetchone() if party_id else None
    statement_rows, opening, closing = [], 0.0, 0.0
    if party:
        if party["kind"] == "s":
            events = q(
                """select date,'Delivery' description,cost amount,'debit' direction from intakes
                   where party_id=? and voided=0
                   union all select date,'Payment',amount,'credit' from payments where party_id=? and kind='s' and voided=0
                   order by date,description""",
                party_id, party_id,
            )
        else:
            events = q(
                """select date,'Sale' description,revenue amount,'debit' direction from sales
                   where party_id=? and voided=0
                   union all select date,'Receipt',amount,'credit' from payments where party_id=? and kind='b' and voided=0
                   order by date,description""",
                party_id, party_id,
            )
        for event in events:
            value = event["amount"] if event["direction"] == "debit" else -event["amount"]
            if start and event["date"] < start:
                opening += value
                continue
            if end and event["date"] > end:
                continue
            closing += value
            statement_rows.append([event["date"], event["description"],
                                   fmt(event["amount"] if event["direction"] == "debit" else 0),
                                   fmt(event["amount"] if event["direction"] == "credit" else 0),
                                   fmt(opening + closing)])
    return render_template("statements.html", parties=parties, selected_party=party,
                           start=start or "", end=end or "", rows=statement_rows,
                           opening=fmt(opening), closing=fmt(opening + closing))


@app.route("/document/<kind>/<int:record_id>")
def transaction_document(kind, record_id):
    row = load_transaction(kind, record_id)
    if row["voided"]:
        abort(410, description="Voided transactions do not have printable documents.")
    if kind == "intake":
        title, party_label = "Supplier delivery receipt", "Supplier"
        detail = f"{fmt(row['net'])} kg × {fmt(row['price'])}"
        amount = row["cost"]
        party = row["party"]
    elif kind == "sale":
        title, party_label = "Sales invoice", "Buyer"
        detail = f"{fmt(row['kg'])} kg × {fmt(row['price'])}"
        amount = row["revenue"]
        party = row["party"]
    elif kind == "payment":
        title = "Payment receipt" if row["kind"] == "s" else "Buyer receipt"
        party_label = "Party"
        detail = row["method"]
        amount = row["amount"]
        party = row["party"]
    else:
        abort(404)
    return render_template("document.html", title=title, party_label=party_label,
                           party=party, date=row["date"], reference=f"{kind.upper()}-{record_id:06d}",
                           material=row["material"] if kind in ("intake", "sale") else detail,
                           detail=detail, amount=fmt(amount), currency=CURRENCY)


@app.route("/users", methods=["GET", "POST"])
def users():
    require_admin()
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "create":
                username = request.form.get("username", "").strip()
                password = request.form.get("password", "")
                role = form_choice("role", ("admin", "staff"))
                if not 3 <= len(username) <= 50:
                    raise ValueError("Username must contain 3 to 50 characters.")
                if len(password) < 8:
                    raise ValueError("Staff passwords must be at least 8 characters.")
                cursor = db().execute(
                    "insert into users(username,password_hash,created_at,role) values(?,?,?,?)",
                    (username, generate_password_hash(password), date.today().isoformat(), role),
                )
                log_action("create", "user", cursor.lastrowid, f"role={role}")
                return done("users", "User created.")
            if action in ("toggle", "role", "reset"):
                user_id = int(request.form.get("user_id", ""))
                target = db().execute("select * from users where id=?", (user_id,)).fetchone()
                if not target:
                    raise ValueError("Choose an existing user.")
                if action == "toggle":
                    active = 0 if target["active"] else 1
                    if user_id == g.user["id"] and not active:
                        raise ValueError("You cannot deactivate your own account.")
                    if target["role"] == "admin" and active == 0:
                        count = db().execute("select count(*) from users where role='admin' and active=1").fetchone()[0]
                        if count <= 1:
                            raise ValueError("At least one active administrator must remain.")
                    db().execute("update users set active=? where id=?", (active, user_id))
                    log_action("activate" if active else "deactivate", "user", user_id)
                elif action == "role":
                    role = form_choice("role", ("admin", "staff"))
                    if target["role"] == "admin" and role != "admin":
                        count = db().execute("select count(*) from users where role='admin' and active=1").fetchone()[0]
                        if target["active"] and count <= 1:
                            raise ValueError("At least one active administrator must remain.")
                    db().execute("update users set role=? where id=?", (role, user_id))
                    log_action("change role", "user", user_id, f"role={role}")
                else:
                    password = request.form.get("password", "")
                    if len(password) < 8:
                        raise ValueError("Passwords must be at least 8 characters.")
                    db().execute("update users set password_hash=? where id=?",
                                 (generate_password_hash(password), user_id))
                    log_action("reset password", "user", user_id)
                return done("users", "User updated.")
            raise ValueError("Choose a valid user action.")
        except sqlite3.IntegrityError:
            db().rollback()
            return fail("users", "That username is already in use.")
    user_rows = q("select id,username,role,active,created_at from users order by username")
    activity = q("select date,username,action,entity_type,entity_id,details from activity_log order by id desc limit 100")
    return render_template("users.html", users=user_rows, activity=activity)


@app.route("/account", methods=["GET", "POST"])
def account():
    if request.method == "POST":
        old_password = request.form.get("old_password", "")
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        user = g.user
        if not check_password_hash(user["password_hash"], old_password):
            flash("Current password did not match.", "error")
        elif len(new_password) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif new_password != confirm:
            flash("New passwords do not match.", "error")
        else:
            db().execute("update users set password_hash=? where id=?",
                         (generate_password_hash(new_password), user["id"]))
            log_action("change password", "user", user["id"])
            db().commit()
            flash("Password changed.")
            return redirect(url_for("account"))
    return render_template("account.html")


@app.route("/admin/backup")
def backup_download():
    require_admin()
    handle, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(handle)
    try:
        target = sqlite3.connect(path)
        try:
            db().backup(target)
        finally:
            target.close()
        with open(path, "rb") as backup_file:
            data = backup_file.read()
        log_action("download backup", "database")
        db().commit()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return Response(data, mimetype="application/vnd.sqlite3",
                        headers={"Content-Disposition": f"attachment; filename=recycling-backup-{stamp}.sqlite3"})
    finally:
        os.unlink(path)


@app.route("/admin/restore", methods=["POST"])
def backup_restore():
    require_admin()
    upload = request.files.get("backup")
    if not upload or not upload.filename:
        return fail("users", "Choose a SQLite backup file.")
    handle, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(handle)
    safe_handle, safe_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(safe_handle)
    try:
        upload.save(path)
        source = sqlite3.connect(path)
        try:
            if source.execute("pragma integrity_check").fetchone()[0] != "ok":
                return fail("users", "The uploaded database failed its integrity check.")
            table_names = {r[0] for r in source.execute("select name from sqlite_master where type='table'")}
            required = {"users", "materials", "intakes", "sales", "losses", "payments", "activity_log"}
            if not required.issubset(table_names):
                return fail("users", "This file is not a compatible recycling inventory backup.")
            if not source.execute("select 1 from users where role='admin' and active=1 limit 1").fetchone():
                return fail("users", "The backup must contain an active administrator account.")
            safe_target = sqlite3.connect(safe_path)
            try:
                db().backup(safe_target)
            finally:
                safe_target.close()
            try:
                source.backup(db())
                db().commit()
            except sqlite3.DatabaseError:
                db().rollback()
                safe_source = sqlite3.connect(safe_path)
                try:
                    safe_source.backup(db())
                finally:
                    safe_source.close()
                db().commit()
                raise
        finally:
            source.close()
        log_action("restore backup", "database")
        return done("users", "Backup restored.")
    except sqlite3.DatabaseError:
        db().rollback()
        return fail("users", "The uploaded file is not a valid SQLite backup.")
    finally:
        os.unlink(path)
        os.unlink(safe_path)


@app.route("/intake", methods=["GET", "POST"])
def intake():
    if request.method == "POST":
        f = request.form
        form_date()
        material = form_material()
        gross, tare, ded = num("gross", required=True), num("tare"), num("deduct")
        price, paid = num("price", required=True), num("paid")
        net = gross - tare - ded
        if net <= 0 or not f.get("party", "").strip():
            return fail("intake", "Enter a supplier and make sure net weight is above zero")
        if paid > 0:
            method = form_choice("method", METHODS)
        pid, cost = get_party(f["party"], "s"), net * price
        cursor = db().execute("insert into intakes(date,party_id,material_id,gross,net,price,cost) values(?,?,?,?,?,?,?)",
                     (f["date"], pid, material["id"], gross, net, price, cost))
        db().execute("update materials set stock_kg=stock_kg+?, stock_value=stock_value+? where id=?",
                     (net, cost, material["id"]))
        if paid > 0:
            db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                         (f["date"], "s", pid, paid, method))
        log_action("create", "intake", cursor.lastrowid)
        return done("intake", "Intake saved")
    rows = [[r["date"], r["party"], r["mat"], fmt(r["net"]), fmt(r["price"]), fmt(r["cost"])] for r in q(
        """select i.date, p.name party, m.name mat, i.net, i.price, i.cost from intakes i
           join parties p on p.id=i.party_id join materials m on m.id=i.material_id where i.voided=0 order by i.id desc limit 30""")]
    fields = [field("date", "Date", "date", required=True), field("party", "Supplier", list="names", required=True),
              field("material", "Material", "select", options=mat_opts(), required=True),
              field("gross", "Gross kg", "number", required=True), field("tare", "Tare kg", "number"),
              field("deduct", "Deduction kg (moisture, dirt)", "number"),
              field("price", "Price per kg", "number", required=True), field("paid", "Paid now", "number"),
              field("method", "Method", "select", options=opts((x, x) for x in METHODS))]
    return render("Record delivery", fields, [("Recent intakes", ["Date", "Supplier", "Material", "Net kg", "Price", "Cost"], rows)],
                  "Net weight = gross - tare - deduction. New suppliers are created automatically.", names("s"), "Save intake", "intakes")


@app.route("/sorting", methods=["GET", "POST"])
def sorting():
    if request.method == "POST":
        f = request.form
        form_date()
        kg, pc = num("kg", required=True), num("pc")
        m = form_material()
        outs = []
        for i in (1, 2, 3):
            output_kg = num(f"k{i}")
            output_id = request.form.get(f"m{i}", "")
            if output_kg > 0:
                output_material = form_material(f"m{i}")
                outs.append((output_material["id"], output_kg))
            elif output_id:
                form_material(f"m{i}")
        reason = request.form.get("reason", "")
        if reason and reason not in REASONS:
            raise ValueError("Choose a valid loss reason.")
        total = sum(k for _, k in outs)
        if kg <= 0 or kg > m["stock_kg"] + 1e-9:
            return fail("sorting", f"Input must be above 0 and at most {fmt(m['stock_kg'])} kg in stock")
        if not outs or total > kg + 1e-9:
            return fail("sorting", "Add outputs that do not exceed the input weight")
        a, loss = avg_cost(m), max(0, kg - total)
        db().execute("update materials set stock_kg=stock_kg-?, stock_value=stock_value-? where id=?", (kg, kg * a, m["id"]))
        sid = db().execute("insert into sorts(date,material_id,kg,loss_kg,process_cost) values(?,?,?,?,?)",
                           (f["date"], m["id"], kg, loss, pc)).lastrowid
        for mid, k in outs:
            db().execute("update materials set stock_kg=stock_kg+?, stock_value=stock_value+? where id=?",
                         (k, k * a + pc * k / total, mid))
            db().execute("insert into sort_outputs(sort_id,material_id,kg) values(?,?,?)", (sid, mid, k))
        if loss > 0:
            db().execute("insert into losses(date,material_id,kg,value,reason) values(?,?,?,?,?)",
                         (f["date"], m["id"], loss, loss * a, reason or "Sorting loss"))
        log_action("create", "sort", sid)
        return done("sorting", "Batch saved")
    rows = []
    for s in q("select s.*, m.name mat from sorts s join materials m on m.id=s.material_id where s.voided=0 order by s.id desc limit 30"):
        outs = ", ".join(f"{o['name']} {fmt(o['kg'])}" for o in q(
            "select m.name, o.kg from sort_outputs o join materials m on m.id=o.material_id where o.sort_id=?", s["id"]))
        rows.append([s["date"], s["mat"], fmt(s["kg"]), outs, fmt(s["loss_kg"]), fmt((s["kg"] - s["loss_kg"]) / s["kg"] * 100)])
    mo = mat_opts()
    fields = [field("date", "Date", "date", required=True),
              field("material", "Input material", "select", options=mo, required=True),
              field("kg", "Input kg", "number", required=True), field("pc", "Processing cost", "number")]
    for i in (1, 2, 3):
        fields += [field(f"m{i}", f"Output {i} material", "select", options=mo), field(f"k{i}", f"Output {i} kg", "number")]
    fields.append(field("reason", "Reason for loss", "select", options=opts((x, x) for x in REASONS)))
    return render("Sorting / processing batch", fields,
                  [("Recent batches", ["Date", "Input", "In kg", "Outputs", "Loss kg", "Yield %"], rows)],
                  "Weight not accounted for in outputs is booked as a loss at the input's average cost.", button="Save batch", export_type="sorting")


@app.route("/sales", methods=["GET", "POST"])
def sales():
    if request.method == "POST":
        f = request.form
        form_date()
        kg, price, paid = num("kg", required=True), num("price", required=True), num("paid")
        m = form_material()
        if kg <= 0 or kg > m["stock_kg"] + 1e-9 or not f.get("party", "").strip():
            return fail("sales", f"Enter a buyer and a weight up to {fmt(m['stock_kg'])} kg")
        if paid > 0:
            method = form_choice("method", METHODS)
        pid, cogs = get_party(f["party"], "b"), kg * avg_cost(m)
        db().execute("update materials set stock_kg=stock_kg-?, stock_value=stock_value-? where id=?", (kg, cogs, m["id"]))
        cursor = db().execute("insert into sales(date,party_id,material_id,kg,price,revenue,cogs) values(?,?,?,?,?,?,?)",
                     (f["date"], pid, m["id"], kg, price, kg * price, cogs))
        if paid > 0:
            db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                         (f["date"], "b", pid, paid, method))
        log_action("create", "sale", cursor.lastrowid)
        return done("sales", "Sale saved")
    rows = [[r["date"], r["party"], r["mat"], fmt(r["kg"]), fmt(r["revenue"]), fmt(r["revenue"] - r["cogs"])] for r in q(
        """select s.*, p.name party, m.name mat from sales s join parties p on p.id=s.party_id
           join materials m on m.id=s.material_id where s.voided=0 order by s.id desc limit 30""")]
    fields = [field("date", "Date", "date", required=True), field("party", "Buyer", list="names", required=True),
              field("material", "Material", "select", options=mat_opts(), required=True),
              field("kg", "Kg sold", "number", required=True), field("price", "Price per kg", "number", required=True),
              field("paid", "Received now", "number"), field("method", "Method", "select", options=opts((x, x) for x in METHODS))]
    return render("Sell stock", fields, [("Recent sales", ["Date", "Buyer", "Material", "Kg", "Revenue", "Profit"], rows)],
                  datalist=names("b"), button="Save sale", export_type="sales")


@app.route("/losses", methods=["GET", "POST"])
def losses():
    if request.method == "POST":
        f = request.form
        form_date()
        kg = num("kg", required=True)
        m = form_material()
        reason = form_choice("reason", REASONS)
        if kg <= 0 or kg > m["stock_kg"] + 1e-9:
            return fail("losses", f"Weight must be above 0 and at most {fmt(m['stock_kg'])} kg")
        v = kg * avg_cost(m)
        db().execute("update materials set stock_kg=stock_kg-?, stock_value=stock_value-? where id=?", (kg, v, m["id"]))
        cursor = db().execute("insert into losses(date,material_id,kg,value,reason) values(?,?,?,?,?)",
                     (f["date"], m["id"], kg, v, reason))
        log_action("create", "loss", cursor.lastrowid)
        return done("losses", "Loss recorded")
    rows = [[r["date"], r["name"], fmt(r["kg"]), fmt(r["value"]), r["reason"]] for r in q(
        "select l.*, m.name from losses l join materials m on m.id=l.material_id where l.voided=0 order by l.id desc limit 30")]
    fields = [field("date", "Date", "date", required=True),
              field("material", "Material", "select", options=mat_opts(), required=True),
              field("kg", "Kg lost", "number", required=True),
              field("reason", "Reason", "select", options=opts((x, x) for x in REASONS), required=True)]
    return render("Record loss, reject or write-off", fields,
                  [("Loss history", ["Date", "Material", "Kg", "Value", "Reason"], rows)], button="Save loss", export_type="losses")


@app.route("/payments", methods=["GET", "POST"])
def payments():
    if request.method == "POST":
        f = request.form
        form_date()
        amt = num("amount", required=True)
        kind = form_choice("kind", ("s", "b"))
        method = form_choice("method", METHODS)
        party = f.get("party", "").strip()
        if not party:
            raise ValueError("Enter a party name.")
        p = db().execute("select id from parties where lower(name)=lower(?) and kind=?", (party, kind)).fetchone()
        if not p or amt <= 0:
            return fail("payments", "Party not found (record an intake or sale first) or amount is zero")
        cursor = db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                     (f["date"], kind, p["id"], amt, method))
        log_action("create", "payment", cursor.lastrowid)
        return done("payments", "Saved")
    hist = [[r["date"], "Paid supplier" if r["kind"] == "s" else "Received", r["name"], fmt(r["amount"]), r["method"]] for r in q(
        "select y.*, p.name from payments y join parties p on p.id=y.party_id where y.voided=0 order by y.id desc limit 30")]
    bal = lambda k: [[b["name"], fmt(b["bal"])] for b in balances(k) if abs(b["bal"]) > 0.005]
    fields = [field("date", "Date", "date", required=True),
              field("kind", "Type", "select", options=[("s", "Payment to supplier"), ("b", "Receipt from buyer")], required=True),
              field("party", "Name", list="names", required=True), field("amount", "Amount", "number", required=True),
              field("method", "Method", "select", options=opts((x, x) for x in METHODS), required=True)]
    return render("Record payment or receipt", fields,
                  [("Owed to suppliers", ["Supplier", "Balance"], bal("s")), ("Owed by buyers", ["Buyer", "Balance"], bal("b")),
                   ("Recent transactions", ["Date", "Type", "Party", "Amount", "Method"], hist)],
                  datalist=names("s") + names("b"), export_type="payments")


@app.route("/profit")
def profit():
    start, end = validate_range(request.args.get("start", ""), request.args.get("end", ""))
    rows = []
    for m in q("select * from materials order by name"):
        date_clause, params = date_filter("date", start, end)
        s = q(f"select coalesce(sum(kg),0) k, coalesce(sum(revenue),0) r, coalesce(sum(cogs),0) c from sales where material_id=? and voided=0{date_clause}", m["id"], *params)[0]
        l = q(f"select coalesce(sum(kg),0) k, coalesce(sum(value),0) v from losses where material_id=? and voided=0{date_clause}", m["id"], *params)[0]
        net = s["r"] - s["c"] - l["v"]
        rows.append([m["name"], fmt(s["k"]), fmt(s["r"]), fmt(s["c"]), fmt(l["k"]), fmt(l["v"]), fmt(net),
                     fmt(net / s["k"]) if s["k"] else "-", f"{fmt(net / s['r'] * 100)}%" if s["r"] else "-"])
    return render_template("profit.html", rows=rows, start=start or "", end=end or "",
                           currency=CURRENCY, title=f"Profitability by material ({CURRENCY})")


@app.route("/materials", methods=["GET", "POST"])
def materials():
    if request.method == "POST":
        f, act = request.form, request.form.get("action")
        try:
            if act not in ("add", "save", "delete"):
                raise ValueError("Choose a valid material action.")
            name = f.get("name", "").strip()
            if act == "add" and name:
                cursor = db().execute("insert into materials(name,buy_price,sell_price,min_stock) values(?,?,?,?)",
                                      (name, num("buy"), num("sell"), num("min_stock")))
                log_action("create", "material", cursor.lastrowid)
            elif act == "save" and name:
                material = form_material("id")
                db().execute("update materials set name=?, buy_price=?, sell_price=?, min_stock=? where id=?",
                             (name, num("buy"), num("sell"), num("min_stock"), material["id"]))
                log_action("edit", "material", material["id"], f"name={name}")
            elif act == "delete":
                material = form_material("id")
                used = any(q(f"select 1 from {t} where material_id=? limit 1", material["id"]) for t in ("intakes", "sales", "losses", "sorts", "sort_outputs"))
                if used or material["stock_kg"] > 0.001:
                    return fail("materials", "This material has history or stock; rename it instead")
                db().execute("delete from materials where id=?", (material["id"],))
                log_action("delete", "material", material["id"])
            elif act in ("add", "save"):
                raise ValueError("Enter a material name.")
            return done("materials", "Saved")
        except sqlite3.IntegrityError:
            return fail("materials", "A material with that name already exists")
    return render_template("materials.html", mats=q("select * from materials order by name"))


if __name__ == "__main__":
    init_db()
    app.run(debug=False, port=int(os.environ.get("PORT", "5000")))
