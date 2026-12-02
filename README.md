# Cyber Counter

A front-desk app for cybercafes and gaming lounges: a live board of every PC and console, a waiting list, prepaid time tickets, bookings, a UPI/cash payment log and daily reports.

**[Try the live demo](https://revenge2505.github.io/cybercafe-ticketing-system/)** (browser-only version with sample data)

## Features

- **Floor board**: a live tile for every PC, gaming PC and console, with countdown timers, an ending-soon warning, over-time tracking and an optional beep when time runs out
- **Waiting list**: hands out token numbers and seats people at the next free station
- **Prepaid time tickets**: sells a code for a set number of minutes, and unused minutes stay on the ticket
- **Bookings**: reserves stations in advance with optional advance payment and blocks clashing bookings
- **Payments**: logs UPI, cash and pay-later payments, plus other sales like printing or snacks; payments are voided, never deleted
- **Reports**: daily totals, UPI/cash split, last 7 days, by rate plan, hours per station, unpaid balances and CSV export
- **Setup**: your own stations, rate plans and café name

## Two versions

| | Root `index.html` | `backend/` (Python) |
|---|---|---|
| Install | None, open in a browser | Python 3.10+ and Flask |
| Data | Saved in that one browser | One SQLite database shared by every device |
| Best for | Trying it out, a single counter PC | Real use with several counters or phones |

## Run the server version

```bash
cd backend
pip install -r requirements.txt
python app.py
```

Then open `http://localhost:8000` on the counter PC. Other devices on the same Wi-Fi can open `http://<counter-pc-ip>:8000`, and every screen stays in sync.

Optional settings:

```bash
COUNTER_PIN=4321 python app.py        # require a staff PIN on every device
CYBER_DB=/path/to/cafe.db python app.py   # choose where the database file lives
```

Back up by downloading from **Setup → Download backup**, or by copying the `.db` file while the server is stopped.

## Tests

```bash
cd backend
pytest -q
```

22 tests cover the money rules (over-time with a grace period, ₹5 rounding, ticket refunds, booking advances) and the API (clash detection, pay-later dues, voids, setup changes, PIN protection), using a temporary database and a fake clock.

## Tech

- **Backend:** Python, Flask, SQLite (WAL mode, transactions, a partial unique index so a station can't be started twice)
- **Frontend:** a single HTML file with plain JavaScript, no build step, works on phones

## Project structure

```
index.html            browser-only version (GitHub Pages demo)
DESIGN.md             design decisions and trade-offs
backend/
  app.py              Flask routes: JSON API + serves the page
  logic.py            business rules as pure, tested functions
  db.py               SQLite schema and transaction helper
  test_app.py         pytest suite
  static/index.html   the page, talking to the API
```

See [DESIGN.md](DESIGN.md) for why it's built this way.
