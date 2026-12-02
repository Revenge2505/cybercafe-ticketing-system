"""Tests for the business rules and the API.  Run:  pytest -q"""
import pytest

import logic
from app import create_app
from logic import DAY, MINUTE

T0 = 1_780_000_000_000   # a fixed "now" so every test sees the same clock


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += minutes * MINUTE


@pytest.fixture
def clock():
    return Clock(T0)


@pytest.fixture
def client(tmp_path, clock):
    app = create_app(db_path=str(tmp_path / "test.db"), clock=clock, pin="")
    return app.test_client()


def state(client):
    return client.get("/api/state").get_json()["state"]


def station(st, name):
    return next(s for s in st["stations"] if s["name"] == name)


def plan(st, type_, minutes, price=None):
    return next(p for p in st["plans"] if p["type"] == type_ and p["min"] == minutes
                and (price is None or p["price"] == price))


def running(st, station_id):
    return next(s for s in st["sessions"] if s["st"] == station_id and not s["end"])


def total(st, kind=None):
    return sum(p["amt"] for p in st["pays"] if not p["void"] and (kind is None or p["cat"] == kind))


def start(client, st, name, minutes, **extra):
    stn = station(st, name)
    body = {"station_id": stn["id"], "plan_id": plan(st, stn["type"], minutes)["id"], "method": "UPI", **extra}
    return client.post("/api/sessions", json=body)


# ---------- pure rules ----------

def test_overtime_has_grace_period():
    assert logic.overtime_minutes(0, 60, 61 * MINUTE) == 0
    assert logic.overtime_minutes(0, 60, 62 * MINUTE) == 0
    assert logic.overtime_minutes(0, 60, 66 * MINUTE) == 4


def test_overtime_charge_rounds_up_to_five_rupees():
    assert logic.overtime_charge(4, 20, 30) == 5      # ₹2.67 -> ₹5
    assert logic.overtime_charge(10, 20, 30) == 10    # ₹6.67 -> ₹10
    assert logic.overtime_charge(0, 20, 30) == 0


def test_booking_overlap_edges():
    assert logic.overlaps(0, 60, 30 * MINUTE, 60)
    assert not logic.overlaps(0, 60, 60 * MINUTE, 60)   # back-to-back is fine


def test_ticket_codes_avoid_confusing_letters_and_are_unique():
    taken = set()
    for _ in range(300):
        code = logic.new_ticket_code(taken)
        assert code not in taken and not set(code[3:]) & set("0O1IL")
        taken.add(code)


# ---------- API ----------

def test_fresh_database_has_default_stations_and_plans(client):
    st = state(client)
    assert len(st["stations"]) == 12 and len(st["plans"]) == 7 and st["pays"] == []


def test_start_session_records_payment(client):
    st = state(client)
    assert start(client, st, "PC 01", 60).status_code == 201
    st = state(client)
    assert running(st, station(st, "PC 01")["id"])["min"] == 60
    assert total(st) == 35


def test_cannot_start_two_sessions_on_one_station(client):
    st = state(client)
    start(client, st, "PC 01", 60)
    r = start(client, st, "PC 01", 30)
    assert r.status_code == 409


def test_plan_must_match_station_type(client):
    st = state(client)
    r = client.post("/api/sessions", json={"station_id": station(st, "PS5 01")["id"],
                                           "plan_id": plan(st, "PC", 60)["id"], "method": "UPI"})
    assert r.status_code == 400


def test_pay_later_creates_due_then_settles_on_stop(client, clock):
    st = state(client)
    start(client, st, "PS5 01", 60, method="Due")
    st = state(client)
    s = running(st, station(st, "PS5 01")["id"])
    assert s["dues"][0]["amt"] == 120 and total(st) == 0
    clock.advance(30)
    client.post(f"/api/sessions/{s['id']}/stop", json={"overtime_charge": 0, "method": "Cash"})
    st = state(client)
    assert total(st) == 120 and [p["m"] for p in st["pays"]] == ["Cash"]
    assert next(x for x in st["sessions"] if x["id"] == s["id"])["dues"] == []


def test_bill_suggests_overtime_after_grace(client, clock):
    st = state(client)
    start(client, st, "PC 01", 30)
    sid = running(state(client), station(st, "PC 01")["id"])["id"]
    clock.advance(36)    # 6 minutes over, 2 free -> 4 billable at ₹20/30 min
    bill = client.get(f"/api/sessions/{sid}/bill").get_json()
    assert bill["overtime_minutes"] == 4 and bill["suggested_overtime_charge"] == 5


def test_ticket_unused_minutes_go_back_on_the_ticket(client, clock):
    st = state(client)
    client.post("/api/tickets", json={"plan_id": plan(st, "PC", 180)["id"], "method": "Cash", "customer": "Vikram"})
    code = state(client)["tickets"][0]["code"]
    client.post("/api/sessions", json={"station_id": station(st, "PC 02")["id"], "ticket_code": code})
    st = state(client)
    sid = running(st, station(st, "PC 02")["id"])["id"]
    assert st["tickets"][0]["left"] == 0
    clock.advance(45)
    client.post(f"/api/sessions/{sid}/stop", json={"overtime_charge": 0, "method": "UPI"})
    st = state(client)
    assert st["tickets"][0]["left"] == 135
    assert total(st) == 90           # paid once, when the ticket was sold


def test_ticket_only_works_on_its_station_type(client):
    st = state(client)
    client.post("/api/tickets", json={"plan_id": plan(st, "Gaming PC", 60)["id"], "method": "UPI"})
    code = state(client)["tickets"][0]["code"]
    r = client.post("/api/sessions", json={"station_id": station(st, "PC 01")["id"], "ticket_code": code})
    assert r.status_code == 400


def test_booking_clash_is_refused(client, clock):
    st = state(client)
    rig = station(st, "Rig 02")["id"]
    body = {"station_id": rig, "starts_at": T0 + 60 * MINUTE, "minutes": 120, "customer": "Karthik"}
    assert client.post("/api/bookings", json=body).status_code == 201
    clash = dict(body, starts_at=T0 + 120 * MINUTE, customer="Neha")
    assert client.post("/api/bookings", json=clash).status_code == 409
    after = dict(body, starts_at=T0 + 180 * MINUTE, customer="Neha")
    assert client.post("/api/bookings", json=after).status_code == 201


def test_cannot_book_a_station_while_it_is_still_in_use(client):
    st = state(client)
    start(client, st, "PC 03", 60)
    r = client.post("/api/bookings", json={"station_id": station(st, "PC 03")["id"],
                                           "starts_at": T0 + 30 * MINUTE, "minutes": 60, "customer": "A"})
    assert r.status_code == 409


def test_booking_advance_is_used_at_check_in(client):
    st = state(client)
    rig = station(st, "Rig 02")["id"]
    client.post("/api/bookings", json={"station_id": rig, "starts_at": T0, "minutes": 60,
                                       "customer": "Karthik", "advance": 50, "method": "UPI"})
    bid = state(client)["bookings"][0]["id"]
    start(client, st, "Rig 02", 60, booking_id=bid)
    st = state(client)
    assert total(st, "Advance") == 50 and total(st, "Session") == 10    # ₹60 plan - ₹50 advance
    assert st["bookings"][0]["status"] == "done"


def test_cancel_with_refund_records_negative_payment(client):
    st = state(client)
    client.post("/api/bookings", json={"station_id": station(st, "PC 03")["id"], "starts_at": T0 + DAY,
                                       "minutes": 60, "customer": "Arjun", "advance": 30, "method": "Cash"})
    bid = state(client)["bookings"][0]["id"]
    client.post(f"/api/bookings/{bid}/status", json={"status": "cancel", "refund": True})
    assert total(state(client)) == 0


def test_queue_tokens_count_up_and_reset_each_day(client, clock):
    client.post("/api/queue", json={"customer": "Faizan", "type": "Gaming PC"})
    client.post("/api/queue", json={"customer": "Meera", "type": "PC"})
    assert [q["tok"] for q in state(client)["queue"]] == [1, 2]
    clock.advance(24 * 60)
    client.post("/api/queue", json={"customer": "Next day", "type": "PC"})
    assert state(client)["queue"][-1]["tok"] == 1


def test_voided_payment_is_kept_but_not_counted(client):
    client.post("/api/payments", json={"description": "Printing", "amount": 40, "method": "Cash"})
    pid = state(client)["pays"][0]["id"]
    client.post(f"/api/payments/{pid}/void", json={"voided": True})
    st = state(client)
    assert len(st["pays"]) == 1 and total(st) == 0


def test_setup_cannot_remove_a_station_in_use(client):
    st = state(client)
    start(client, st, "PC 01", 60)
    keep = [s for s in st["stations"] if s["name"] != "PC 01"]
    r = client.put("/api/setup", json={"cafe": "X", "stations": keep, "plans": st["plans"]})
    assert r.status_code == 409
    assert len(state(client)["stations"]) == 12      # nothing half-saved


def test_setup_adds_and_renames(client):
    st = state(client)
    stations = st["stations"] + [{"id": "new-1", "name": "Xbox 01", "type": "Xbox"}]
    stations[0] = dict(stations[0], name="Front PC")
    client.put("/api/setup", json={"cafe": "Arena", "stations": stations, "plans": st["plans"]})
    st = state(client)
    assert st["cafe"] == "Arena" and st["stations"][0]["name"] == "Front PC" and st["stations"][-1]["type"] == "Xbox"


def test_bad_input_is_rejected(client):
    assert client.post("/api/payments", json={"description": "x", "amount": -5}).status_code == 400
    assert client.post("/api/payments", json={"description": "x", "amount": 5, "method": "Card"}).status_code == 400
    assert client.post("/api/queue", data="not json").status_code == 400


def test_pin_protects_the_api(tmp_path, clock):
    c = create_app(db_path=str(tmp_path / "pin.db"), clock=clock, pin="4321").test_client()
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/state", headers={"X-Counter-Pin": "4321"}).status_code == 200
