"""Cyber Counter server: a JSON API over SQLite, plus the counter web page.

Run:  python app.py            (serves http://0.0.0.0:8000)
Env:  CYBER_DB=path/to.db      database file (default: cyber_counter.db)
      COUNTER_PIN=1234         if set, every API call needs this staff PIN
"""
import hmac
import json
import os
import sqlite3
import time
from datetime import datetime

from flask import Flask, Response, g, jsonify, request

import db
import logic
from logic import DAY, MINUTE

HISTORY_DAYS = 31   # how much history the page gets in one /api/state call
METHODS = {"UPI", "Cash"}


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def create_app(db_path=None, clock=None, pin=None):
    app = Flask(__name__, static_folder="static", static_url_path="")
    app.config["DB_PATH"] = db_path or os.environ.get("CYBER_DB", "cyber_counter.db")
    app.config["CLOCK"] = clock or (lambda: int(time.time() * 1000))
    app.config["PIN"] = pin if pin is not None else os.environ.get("COUNTER_PIN", "")

    boot = db.connect(app.config["DB_PATH"])
    db.init(boot)
    boot.close()

    # ---------- plumbing ----------
    def conn():
        if "conn" not in g:
            g.conn = db.connect(app.config["DB_PATH"])
        return g.conn

    def now():
        return app.config["CLOCK"]()

    @app.teardown_appcontext
    def close_conn(_exc):
        c = g.pop("conn", None)
        if c is not None:
            c.close()

    @app.before_request
    def check_pin():
        pin = app.config["PIN"]
        if pin and request.path.startswith("/api/"):
            sent = request.headers.get("X-Counter-Pin", "")
            if not hmac.compare_digest(sent, pin):
                return jsonify(error="Staff PIN needed"), 401

    @app.errorhandler(ApiError)
    def api_error(e):
        return jsonify(error=e.message), e.status

    @app.errorhandler(sqlite3.IntegrityError)
    def integrity_error(e):
        return jsonify(error="That change clashes with something already saved. Refresh and try again."), 409

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ApiError("Expected a JSON object")
        return data

    def text(data, key, required=False, limit=80):
        value = str(data.get(key) or "").strip()[:limit]
        if required and not value:
            raise ApiError(f"{key} is required")
        return value

    def whole(data, key, minimum=0):
        try:
            value = int(data.get(key) or 0)
        except (TypeError, ValueError):
            raise ApiError(f"{key} must be a whole number")
        if value < minimum:
            raise ApiError(f"{key} must be at least {minimum}")
        return value

    def method(data, allow_due=False):
        m = data.get("method", "UPI")
        if m in METHODS or (allow_due and m == "Due"):
            return m
        raise ApiError("method must be UPI or Cash" + (" or Due" if allow_due else ""))

    def one(sql, args, missing):
        row = conn().execute(sql, args).fetchone()
        if row is None:
            raise ApiError(missing, 404)
        return row

    def pay(c, amount, how, kind, label="", station_id=None, customer=""):
        if amount:
            c.execute("INSERT INTO payments(at, amount, method, kind, plan_label, station_id, customer)"
                      " VALUES (?, ?, ?, ?, ?, ?, ?)", (now(), amount, how, kind, label, station_id, customer))

    def plan_label(p):
        return f"{p['type']} · {p['name']}"

    def running(station_id):
        return conn().execute("SELECT * FROM sessions WHERE station_id = ? AND ended_at IS NULL",
                              (station_id,)).fetchone()

    # ---------- state: everything the page draws ----------
    def state():
        c, t = conn(), now()
        since = t - HISTORY_DAYS * DAY
        dues = {}
        for d in c.execute("SELECT * FROM dues"):
            dues.setdefault(d["session_id"], []).append(
                {"amt": d["amount"], "plan": d["plan_label"], "cat": d["kind"]})
        sessions = [{
            "id": str(s["id"]), "st": str(s["station_id"]), "cust": s["customer"], "phone": s["phone"],
            "start": s["started_at"], "min": s["paid_minutes"], "end": s["ended_at"],
            "ticket": s["ticket_code"], "dues": dues.get(s["id"], []),
        } for s in c.execute(
            "SELECT * FROM sessions WHERE started_at >= ? OR ended_at IS NULL"
            " OR id IN (SELECT session_id FROM dues) ORDER BY started_at", (since,))]
        return {
            "now": t,
            "cafe": db.get_setting(c, "cafe", "Cyber Counter"),
            "sample": False,
            "historyDays": HISTORY_DAYS,
            "seq": {"tok": int(db.get_setting(c, "tok", "0")), "day": db.get_setting(c, "tok_day")},
            "stations": [{"id": str(r["id"]), "name": r["name"], "type": r["type"], "ooo": bool(r["out_of_order"])}
                         for r in c.execute("SELECT * FROM stations WHERE removed = 0 ORDER BY id")],
            "plans": [{"id": str(r["id"]), "name": r["name"], "type": r["type"], "min": r["minutes"], "price": r["price"]}
                      for r in c.execute("SELECT * FROM plans WHERE removed = 0 ORDER BY id")],
            "sessions": sessions,
            "tickets": [{"code": r["code"], "type": r["type"], "min": r["minutes"], "left": r["minutes_left"],
                         "cust": r["customer"], "sold": r["sold_at"]}
                        for r in c.execute("SELECT * FROM tickets WHERE minutes_left > 0 OR sold_at >= ?"
                                           " ORDER BY sold_at", (since,))],
            "bookings": [{"id": str(r["id"]), "st": str(r["station_id"]), "cust": r["customer"], "phone": r["phone"],
                          "at": r["starts_at"], "min": r["minutes"], "adv": r["advance"],
                          "advM": r["advance_method"], "status": r["status"]}
                         for r in c.execute("SELECT * FROM bookings WHERE status = 'open' OR starts_at >= ?"
                                            " ORDER BY starts_at", (since,))],
            "queue": [{"id": str(r["id"]), "tok": r["token"], "cust": r["customer"], "type": r["type"], "at": r["joined_at"]}
                      for r in c.execute("SELECT * FROM queue ORDER BY joined_at")],
            "pays": [{"id": str(r["id"]), "at": r["at"], "amt": r["amount"], "m": r["method"], "cat": r["kind"],
                      "plan": r["plan_label"], "st": str(r["station_id"] or ""), "cust": r["customer"],
                      "void": bool(r["voided"])}
                     for r in c.execute("SELECT * FROM payments WHERE at >= ? ORDER BY at", (since,))],
        }

    def done(status=200):
        return jsonify(state=state()), status

    @app.get("/")
    def page():
        return app.send_static_file("index.html")

    @app.get("/api/state")
    def get_state():
        return jsonify(state=state())

    # ---------- sessions ----------
    @app.post("/api/sessions")
    def start_session():
        data, c = body(), conn()
        station = one("SELECT * FROM stations WHERE id = ? AND removed = 0", (data.get("station_id"),),
                      "No such station")
        if station["out_of_order"]:
            raise ApiError(f"{station['name']} is out of order")
        if running(station["id"]):
            raise ApiError(f"{station['name']} is already in use", 409)
        customer, phone = text(data, "customer"), text(data, "phone", limit=20)
        with db.transaction(c):
            if data.get("ticket_code"):
                code = text(data, "ticket_code", limit=10).upper()
                ticket = one("SELECT * FROM tickets WHERE code = ?", (code,), "No ticket with that code")
                if ticket["minutes_left"] <= 0:
                    raise ApiError("This ticket has no time left")
                if ticket["type"] != station["type"]:
                    raise ApiError(f"This is a {ticket['type']} ticket. Pick a {ticket['type']} station.")
                minutes = ticket["minutes_left"]
                c.execute("UPDATE tickets SET minutes_left = 0 WHERE code = ?", (code,))
                cur = c.execute("INSERT INTO sessions(station_id, customer, phone, started_at, paid_minutes, ticket_code)"
                                " VALUES (?, ?, ?, ?, ?, ?)",
                                (station["id"], customer or ticket["customer"], phone, now(), minutes, code))
            else:
                plan = one("SELECT * FROM plans WHERE id = ? AND removed = 0", (data.get("plan_id"),), "Pick a plan")
                if plan["type"] != station["type"]:
                    raise ApiError("That plan is for a different kind of station")
                how = method(data, allow_due=True)
                credit = 0
                if data.get("booking_id"):
                    booking = one("SELECT * FROM bookings WHERE id = ? AND status = 'open'", (data["booking_id"],),
                                  "That booking is no longer open")
                    credit = booking["advance"]
                amount = logic.amount_after_advance(plan["price"], credit)
                cur = c.execute("INSERT INTO sessions(station_id, customer, phone, started_at, paid_minutes)"
                                " VALUES (?, ?, ?, ?, ?)", (station["id"], customer, phone, now(), plan["minutes"]))
                if how == "Due":
                    if amount:
                        c.execute("INSERT INTO dues(session_id, amount, plan_label, kind) VALUES (?, ?, ?, 'Session')",
                                  (cur.lastrowid, amount, plan_label(plan)))
                else:
                    pay(c, amount, how, "Session", plan_label(plan), station["id"], customer)
            if data.get("booking_id"):
                c.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (data["booking_id"],))
            if data.get("queue_id"):
                c.execute("DELETE FROM queue WHERE id = ?", (data["queue_id"],))
        return done(201)

    @app.post("/api/sessions/<int:sid>/extend")
    def extend_session(sid):
        data, c = body(), conn()
        s = one("SELECT * FROM sessions WHERE id = ? AND ended_at IS NULL", (sid,), "That session has ended")
        station = one("SELECT * FROM stations WHERE id = ?", (s["station_id"],), "No such station")
        plan = one("SELECT * FROM plans WHERE id = ? AND removed = 0", (data.get("plan_id"),), "Pick a plan")
        if plan["type"] != station["type"]:
            raise ApiError("That plan is for a different kind of station")
        how = method(data, allow_due=True)
        with db.transaction(c):
            c.execute("UPDATE sessions SET paid_minutes = paid_minutes + ? WHERE id = ?", (plan["minutes"], sid))
            if how == "Due":
                c.execute("INSERT INTO dues(session_id, amount, plan_label, kind) VALUES (?, ?, ?, 'Extension')",
                          (sid, plan["price"], plan_label(plan)))
            else:
                pay(c, plan["price"], how, "Extension", plan_label(plan), s["station_id"], s["customer"])
        return done()

    @app.get("/api/sessions/<int:sid>/bill")
    def session_bill(sid):
        """What ending this session now would cost, so the page can show it before confirming."""
        c, t = conn(), now()
        s = one("SELECT * FROM sessions WHERE id = ? AND ended_at IS NULL", (sid,), "That session has ended")
        station = one("SELECT * FROM stations WHERE id = ?", (s["station_id"],), "No such station")
        base = c.execute("SELECT * FROM plans WHERE type = ? AND removed = 0 ORDER BY minutes, price LIMIT 1",
                         (station["type"],)).fetchone()
        over = logic.overtime_minutes(s["started_at"], s["paid_minutes"], t)
        due = c.execute("SELECT COALESCE(SUM(amount), 0) FROM dues WHERE session_id = ?", (sid,)).fetchone()[0]
        return jsonify(
            overtime_minutes=over,
            suggested_overtime_charge=logic.overtime_charge(over, base["price"], base["minutes"]) if base else 0,
            dues=due,
            ticket_minutes_back=logic.unused_minutes(s["started_at"], s["paid_minutes"], t) if s["ticket_code"] else 0,
        )

    @app.post("/api/sessions/<int:sid>/stop")
    def stop_session(sid):
        data, c, t = body(), conn(), now()
        s = one("SELECT * FROM sessions WHERE id = ? AND ended_at IS NULL", (sid,), "That session has ended")
        station = one("SELECT * FROM stations WHERE id = ?", (s["station_id"],), "No such station")
        overtime = whole(data, "overtime_charge")   # staff may change the suggestion, never below 0
        how = method(data, allow_due=True)
        with db.transaction(c):
            c.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (t, sid))
            if overtime:
                label = f"{station['type']} · over time"
                if how == "Due":
                    c.execute("INSERT INTO dues(session_id, amount, plan_label, kind) VALUES (?, ?, ?, 'Overtime')",
                              (sid, overtime, label))
                else:
                    pay(c, overtime, how, "Overtime", label, s["station_id"], s["customer"])
            if how != "Due":
                settle_dues(c, s, how)
            if s["ticket_code"]:
                back = logic.unused_minutes(s["started_at"], s["paid_minutes"], t)
                c.execute("UPDATE tickets SET minutes_left = minutes_left + ? WHERE code = ?", (back, s["ticket_code"]))
        return done()

    def settle_dues(c, s, how):
        for d in c.execute("SELECT * FROM dues WHERE session_id = ?", (s["id"],)).fetchall():
            pay(c, d["amount"], how, d["kind"], d["plan_label"], s["station_id"], s["customer"])
        c.execute("DELETE FROM dues WHERE session_id = ?", (s["id"],))

    @app.post("/api/sessions/<int:sid>/settle")
    def settle(sid):
        data, c = body(), conn()
        s = one("SELECT * FROM sessions WHERE id = ?", (sid,), "No such session")
        how = method(data)
        with db.transaction(c):
            settle_dues(c, s, how)
        return done()

    # ---------- tickets ----------
    @app.post("/api/tickets")
    def sell_ticket():
        data, c = body(), conn()
        plan = one("SELECT * FROM plans WHERE id = ? AND removed = 0", (data.get("plan_id"),), "Pick a plan")
        how, customer = method(data), text(data, "customer")
        with db.transaction(c):
            taken = {r[0] for r in c.execute("SELECT code FROM tickets")}
            code = logic.new_ticket_code(taken)
            c.execute("INSERT INTO tickets(code, type, minutes, minutes_left, customer, sold_at) VALUES (?, ?, ?, ?, ?, ?)",
                      (code, plan["type"], plan["minutes"], plan["minutes"], customer, now()))
            pay(c, plan["price"], how, "Ticket", plan_label(plan), None, customer)
        return done(201)

    # ---------- bookings ----------
    @app.post("/api/bookings")
    def add_booking():
        data, c, t = body(), conn(), now()
        station = one("SELECT * FROM stations WHERE id = ? AND removed = 0", (data.get("station_id"),),
                      "No such station")
        starts, minutes = whole(data, "starts_at"), whole(data, "minutes", 15)
        customer, phone = text(data, "customer", required=True), text(data, "phone", limit=20)
        advance, how = whole(data, "advance"), method(data)
        if starts < t - 5 * MINUTE:
            raise ApiError("That time has already passed")
        with db.transaction(c):
            for b in c.execute("SELECT * FROM bookings WHERE station_id = ? AND status = 'open'", (station["id"],)):
                if logic.overlaps(starts, minutes, b["starts_at"], b["minutes"]):
                    raise ApiError(f"Clashes with {b['customer']}'s booking", 409)
            s = running(station["id"])
            if s and logic.end_of(s["started_at"], s["paid_minutes"]) > starts:
                raise ApiError(f"{station['name']} is in use until then. Pick a later time or another station.", 409)
            c.execute("INSERT INTO bookings(station_id, customer, phone, starts_at, minutes, advance, advance_method)"
                      " VALUES (?, ?, ?, ?, ?, ?, ?)", (station["id"], customer, phone, starts, minutes, advance, how))
            pay(c, advance, how, "Advance", f"Booking · {station['name']}", station["id"], customer)
        return done(201)

    @app.post("/api/bookings/<int:bid>/status")
    def booking_status(bid):
        data, c = body(), conn()
        b = one("SELECT * FROM bookings WHERE id = ? AND status = 'open'", (bid,), "That booking is no longer open")
        status = data.get("status")
        if status not in ("cancel", "noshow"):
            raise ApiError("status must be cancel or noshow")
        with db.transaction(c):
            c.execute("UPDATE bookings SET status = ? WHERE id = ?", (status, bid))
            if status == "cancel" and data.get("refund") and b["advance"]:
                name = c.execute("SELECT name FROM stations WHERE id = ?", (b["station_id"],)).fetchone()["name"]
                pay(c, -b["advance"], b["advance_method"], "Refund", f"Booking · {name}", b["station_id"], b["customer"])
        return done()

    # ---------- waiting list ----------
    @app.post("/api/queue")
    def join_queue():
        data, c = body(), conn()
        customer, kind = text(data, "customer", required=True), text(data, "type", required=True)
        today = datetime.fromtimestamp(now() / 1000).strftime("%Y-%m-%d")
        with db.transaction(c):
            token = int(db.get_setting(c, "tok", "0")) + 1 if db.get_setting(c, "tok_day") == today else 1
            db.set_setting(c, "tok", token)
            db.set_setting(c, "tok_day", today)
            c.execute("INSERT INTO queue(token, customer, type, joined_at) VALUES (?, ?, ?, ?)",
                      (token, customer, kind, now()))
        return done(201)

    @app.delete("/api/queue/<int:qid>")
    def leave_queue(qid):
        with db.transaction(conn()) as c:
            c.execute("DELETE FROM queue WHERE id = ?", (qid,))
        return done()

    # ---------- payments ----------
    @app.post("/api/payments")
    def other_sale():
        data, c = body(), conn()
        what, amount, how = text(data, "description", required=True), whole(data, "amount", 1), method(data)
        with db.transaction(c):
            pay(c, amount, how, "Other", what)
        return done(201)

    @app.post("/api/payments/<int:pid>/void")
    def void_payment(pid):
        data, c = body(), conn()
        one("SELECT id FROM payments WHERE id = ?", (pid,), "No such payment")
        with db.transaction(c):
            c.execute("UPDATE payments SET voided = ? WHERE id = ?", (1 if data.get("voided", True) else 0, pid))
        return done()

    # ---------- setup ----------
    @app.post("/api/stations/<int:sid>/service")
    def back_in_service(sid):
        with db.transaction(conn()) as c:
            c.execute("UPDATE stations SET out_of_order = 0 WHERE id = ?", (sid,))
        return done()

    @app.put("/api/setup")
    def save_setup():
        """Replace the café name, station list and rate plans in one go.
        Items with a numeric id are updated, others are added, missing ones are removed
        (kept in the database as removed, so old payments still point at them)."""
        data, c = body(), conn()
        stations, plans = data.get("stations"), data.get("plans")
        if not isinstance(stations, list) or not isinstance(plans, list):
            raise ApiError("stations and plans must be lists")
        with db.transaction(c):
            db.set_setting(c, "cafe", text(data, "cafe") or "Cyber Counter")
            keep = set()
            for s in stations:
                name, kind = text(s, "name", required=True), text(s, "type", required=True)
                sid = str(s.get("id", ""))
                if sid.isdigit() and c.execute("SELECT 1 FROM stations WHERE id = ?", (sid,)).fetchone():
                    c.execute("UPDATE stations SET name = ?, type = ?, out_of_order = ?, removed = 0 WHERE id = ?",
                              (name, kind, int(bool(s.get("ooo"))), sid))
                    keep.add(int(sid))
                else:
                    keep.add(c.execute("INSERT INTO stations(name, type, out_of_order) VALUES (?, ?, ?)",
                                       (name, kind, int(bool(s.get("ooo"))))).lastrowid)
            for r in c.execute("SELECT id, name FROM stations WHERE removed = 0").fetchall():
                if r["id"] not in keep:
                    if running(r["id"]):
                        raise ApiError(f"{r['name']} is in use and can't be removed", 409)
                    c.execute("UPDATE stations SET removed = 1 WHERE id = ?", (r["id"],))
            keep = set()
            for p in plans:
                row = (text(p, "name", required=True), text(p, "type", required=True), whole(p, "min", 1), whole(p, "price"))
                pid = str(p.get("id", ""))
                if pid.isdigit() and c.execute("SELECT 1 FROM plans WHERE id = ?", (pid,)).fetchone():
                    c.execute("UPDATE plans SET name = ?, type = ?, minutes = ?, price = ?, removed = 0 WHERE id = ?",
                              row + (pid,))
                    keep.add(int(pid))
                else:
                    keep.add(c.execute("INSERT INTO plans(name, type, minutes, price) VALUES (?, ?, ?, ?)", row).lastrowid)
            for r in c.execute("SELECT id FROM plans WHERE removed = 0").fetchall():
                if r["id"] not in keep:
                    c.execute("UPDATE plans SET removed = 1 WHERE id = ?", (r["id"],))
        return done()

    @app.get("/api/export")
    def export():
        c = conn()
        tables = ["settings", "stations", "plans", "tickets", "sessions", "dues", "bookings", "queue", "payments"]
        dump = {t: [dict(r) for r in c.execute(f"SELECT * FROM {t}")] for t in tables}
        stamp = datetime.fromtimestamp(now() / 1000).strftime("%Y-%m-%d")
        return Response(json.dumps(dump, ensure_ascii=False, indent=1), mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="cyber-counter-backup-{stamp}.json"'})

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
