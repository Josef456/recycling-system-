"""Recycling Inventory System (Flask + SQLite). Run: python app.py"""
import os
import hmac
import math
import secrets
import sqlite3
import csv
import io
from datetime import date
from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE, "recycling.db"))
CURRENCY = os.environ.get("CURRENCY", "UGX")
ADMIN_USERNAME = os.environ.get("APP_USERNAME")
ADMIN_PASSWORD = os.environ.get("APP_PASSWORD")
METHODS = ["Cash", "Mobile money", "Bank transfer", "Cheque"]
REASONS = ["Moisture", "Contamination", "Spoilage", "Theft", "Spillage",
           "Weighing error", "Rejected by buyer", "Other"]

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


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
    with sqlite3.connect(DB_PATH) as c:
        c.executescript(open(os.path.join(BASE, "schema.sql")).read())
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
    return dict(currency=CURRENCY, today=date.today().isoformat(), csrf_value=csrf_token(),
                authenticated=bool(session.get("authenticated")),
                tabs=[("dashboard", "Dashboard"), ("intake", "Intake"), ("sorting", "Sorting"),
                      ("sales", "Sales"), ("losses", "Losses"), ("payments", "Payments"),
                      ("profit", "Profit"), ("materials", "Materials")])


@app.before_request
def protect_pages():
    csrf_token()
    if request.method == "POST":
        submitted = request.form.get("csrf_token", "")
        if not hmac.compare_digest(submitted, session["csrf_token"]):
            abort(400, description="Invalid form token. Reload the page and try again.")
    if request.endpoint not in ("login", "static") and not session.get("authenticated"):
        return redirect(url_for("login"))


@app.errorhandler(ValueError)
def invalid_form(error):
    if request.endpoint:
        flash(str(error), "error")
        return redirect(url_for(request.endpoint))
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
                db().execute("insert into users(username,password_hash,created_at) values(?,?,?)",
                             ("Admin", generate_password_hash(password), date.today().isoformat()))
                db().commit()
                session.clear()
                session["authenticated"] = True
                csrf_token()
                return redirect(url_for("dashboard"))
        else:
            user = db().execute("select * from users where lower(username)=lower(?)", (username,)).fetchone()
            if user and check_password_hash(user["password_hash"], password):
                session.clear()
                session["authenticated"] = True
                csrf_token()
                return redirect(url_for("dashboard"))
            flash("Incorrect username or password.", "error")
    return render_template("login.html", first_setup=first_setup)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- pages ----------
@app.route("/export/<kind>.csv")
def export_csv(kind):
    exports = {
        "intakes": ("Date,Supplier,Material,Gross kg,Net kg,Price,Cost\n", "select i.date,p.name,m.name,i.gross,i.net,i.price,i.cost from intakes i join parties p on p.id=i.party_id join materials m on m.id=i.material_id order by i.id"),
        "sorting": ("Date,Input material,Input kg,Loss kg,Processing cost\n", "select s.date,m.name,s.kg,s.loss_kg,s.process_cost from sorts s join materials m on m.id=s.material_id order by s.id"),
        "sales": ("Date,Buyer,Material,Kg,Price,Revenue,COGS\n", "select s.date,p.name,m.name,s.kg,s.price,s.revenue,s.cogs from sales s join parties p on p.id=s.party_id join materials m on m.id=s.material_id order by s.id"),
        "losses": ("Date,Material,Kg,Value,Reason\n", "select l.date,m.name,l.kg,l.value,l.reason from losses l join materials m on m.id=l.material_id order by l.id"),
        "payments": ("Date,Type,Party,Amount,Method\n", "select y.date,case y.kind when 's' then 'Paid supplier' else 'Received from buyer' end,p.name,y.amount,y.method from payments y join parties p on p.id=y.party_id order by y.id"),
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
    pur = q("select coalesce(sum(cost),0) v, coalesce(sum(net),0) k from intakes")[0]
    sal = q("select coalesce(sum(revenue),0) r, coalesce(sum(cogs),0) c from sales")[0]
    los = q("select coalesce(sum(value),0) v, coalesce(sum(kg),0) k from losses")[0]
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
    return render_template("dashboard.html", cards=cards,
                           tables=[("Stock by material", ["Material", "Kg", "Avg cost/kg", "Value"], rows)])


def balances(kind):
    if kind == "s":
        sql = """select p.name, coalesce((select sum(cost) from intakes where party_id=p.id),0)
                 - coalesce((select sum(amount) from payments where party_id=p.id and kind='s'),0) bal
                 from parties p where p.kind='s'"""
    else:
        sql = """select p.name, coalesce((select sum(revenue) from sales where party_id=p.id),0)
                 - coalesce((select sum(amount) from payments where party_id=p.id and kind='b'),0) bal
                 from parties p where p.kind='b'"""
    return q(sql)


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
        db().execute("insert into intakes(date,party_id,material_id,gross,net,price,cost) values(?,?,?,?,?,?,?)",
                     (f["date"], pid, material["id"], gross, net, price, cost))
        db().execute("update materials set stock_kg=stock_kg+?, stock_value=stock_value+? where id=?",
                     (net, cost, material["id"]))
        if paid > 0:
            db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                         (f["date"], "s", pid, paid, method))
        return done("intake", "Intake saved")
    rows = [[r["date"], r["party"], r["mat"], fmt(r["net"]), fmt(r["price"]), fmt(r["cost"])] for r in q(
        """select i.date, p.name party, m.name mat, i.net, i.price, i.cost from intakes i
           join parties p on p.id=i.party_id join materials m on m.id=i.material_id order by i.id desc limit 30""")]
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
        return done("sorting", "Batch saved")
    rows = []
    for s in q("select s.*, m.name mat from sorts s join materials m on m.id=s.material_id order by s.id desc limit 30"):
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
        db().execute("insert into sales(date,party_id,material_id,kg,price,revenue,cogs) values(?,?,?,?,?,?,?)",
                     (f["date"], pid, m["id"], kg, price, kg * price, cogs))
        if paid > 0:
            db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                         (f["date"], "b", pid, paid, method))
        return done("sales", "Sale saved")
    rows = [[r["date"], r["party"], r["mat"], fmt(r["kg"]), fmt(r["revenue"]), fmt(r["revenue"] - r["cogs"])] for r in q(
        """select s.*, p.name party, m.name mat from sales s join parties p on p.id=s.party_id
           join materials m on m.id=s.material_id order by s.id desc limit 30""")]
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
        db().execute("insert into losses(date,material_id,kg,value,reason) values(?,?,?,?,?)",
                     (f["date"], m["id"], kg, v, reason))
        return done("losses", "Loss recorded")
    rows = [[r["date"], r["name"], fmt(r["kg"]), fmt(r["value"]), r["reason"]] for r in q(
        "select l.*, m.name from losses l join materials m on m.id=l.material_id order by l.id desc limit 30")]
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
        db().execute("insert into payments(date,kind,party_id,amount,method) values(?,?,?,?,?)",
                     (f["date"], kind, p["id"], amt, method))
        return done("payments", "Saved")
    hist = [[r["date"], "Paid supplier" if r["kind"] == "s" else "Received", r["name"], fmt(r["amount"]), r["method"]] for r in q(
        "select y.*, p.name from payments y join parties p on p.id=y.party_id order by y.id desc limit 30")]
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
    rows = []
    for m in q("select * from materials order by name"):
        s = q("select coalesce(sum(kg),0) k, coalesce(sum(revenue),0) r, coalesce(sum(cogs),0) c from sales where material_id=?", m["id"])[0]
        l = q("select coalesce(sum(kg),0) k, coalesce(sum(value),0) v from losses where material_id=?", m["id"])[0]
        net = s["r"] - s["c"] - l["v"]
        rows.append([m["name"], fmt(s["k"]), fmt(s["r"]), fmt(s["c"]), fmt(l["k"]), fmt(l["v"]), fmt(net),
                     fmt(net / s["k"]) if s["k"] else "-", f"{fmt(net / s['r'] * 100)}%" if s["r"] else "-"])
    return render(f"Profitability by material ({CURRENCY})", tables=[("", ["Material", "Kg sold", "Revenue", "Cost of goods",
                  "Loss kg", "Loss value", "Net profit", "Per kg", "Margin"], rows)],
                  hint="Net profit = revenue - cost of goods sold - value of losses (weighted-average cost).")


@app.route("/materials", methods=["GET", "POST"])
def materials():
    if request.method == "POST":
        f, act = request.form, request.form.get("action")
        try:
            if act not in ("add", "save", "delete"):
                raise ValueError("Choose a valid material action.")
            name = f.get("name", "").strip()
            if act == "add" and name:
                db().execute("insert into materials(name,buy_price,sell_price) values(?,?,?)",
                             (name, num("buy"), num("sell")))
            elif act == "save" and name:
                material = form_material("id")
                db().execute("update materials set name=?, buy_price=?, sell_price=? where id=?",
                             (name, num("buy"), num("sell"), material["id"]))
            elif act == "delete":
                material = form_material("id")
                used = any(q(f"select 1 from {t} where material_id=? limit 1", material["id"]) for t in ("intakes", "sales", "losses", "sorts", "sort_outputs"))
                if used or material["stock_kg"] > 0.001:
                    return fail("materials", "This material has history or stock; rename it instead")
                db().execute("delete from materials where id=?", (material["id"],))
            elif act in ("add", "save"):
                raise ValueError("Enter a material name.")
            return done("materials", "Saved")
        except sqlite3.IntegrityError:
            return fail("materials", "A material with that name already exists")
    return render_template("materials.html", mats=q("select * from materials order by name"))


if __name__ == "__main__":
    if not ADMIN_USERNAME or not ADMIN_PASSWORD:
        raise SystemExit("Set APP_USERNAME and APP_PASSWORD before starting the application.")
    init_db()
    app.run(debug=False, port=int(os.environ.get("PORT", "5000")))
