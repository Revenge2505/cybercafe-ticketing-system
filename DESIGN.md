# Cyber Counter: design notes

This document explains why the project is built the way it is: the problem, the choices made, what each choice costs, and what I would change next.

## 1. The problem

A cybercafe counter has to answer, all day:

- Which PCs and consoles are free, and when does each busy one run out?
- Who is waiting, and who has booked a station for later?
- How much came in today, how much by UPI and how much in cash, and who still owes money?

Small cafes often track this on paper or in their heads, which leads to forgotten over-time, lost bookings and cash that doesn't add up. The app replaces that with a live board and a payment log that can't be quietly edited.

## 2. Two versions, on purpose

| | `index.html` (root) | `backend/` |
|---|---|---|
| Runs on | Any browser, GitHub Pages | A Python server on the counter PC |
| Data lives in | That browser only (localStorage) | One SQLite file shared by every device |
| Rules enforced by | The page | The server |
| Good for | Trying it out, a one-PC cafe | Several counters or phones, real use |

I built the browser-only version first because it ships in one file with nothing to install. Its limit is that data can't be shared: two counters would each have their own copy, and clearing the browser erases everything. The backend version fixes that, and it moves the rules that involve money onto the server, where they can be tested and can't be skipped by a modified page.

## 3. Architecture

```
 Counter PC / phone / tablet            Counter PC
 ┌──────────────────────────┐   HTTP   ┌───────────────────────────────┐
 │ static/index.html        │  JSON    │ app.py     Flask routes       │
 │  · draws the board       │ ───────▶ │  · checks input, staff PIN    │
 │  · quick checks for UX   │ ◀─────── │  · one transaction per change │
 │  · polls every 5 s       │  state   │ logic.py   pure rules         │
 └──────────────────────────┘          │ db.py      SQLite schema      │
                                       │            cyber_counter.db   │
                                       └───────────────────────────────┘
```

- `logic.py` holds the business rules as pure functions: no database, no clock, no Flask. Times and money go in as numbers, so each rule is easy to test.
- `db.py` holds the schema and the transaction helper.
- `app.py` holds the HTTP layer: it reads requests, calls the rules, writes to the database and returns the new state.

Keeping the rules apart from the web framework means I could switch Flask for FastAPI without touching or re-testing them.

## 4. Data model decisions

- **Money is whole rupees (`INTEGER`).** Floating point gets currency wrong (0.1 + 0.2 ≠ 0.3). Cafe prices are whole rupees anyway.
- **Time is milliseconds since the epoch (`INTEGER`).** It is the same number in Python and JavaScript, needs no time-zone parsing, and is easy to compare and subtract.
- **Payments are never deleted, only voided.** A deleted row would make the day's cash impossible to check. A voided row stays visible and simply isn't counted.
- **Refunds are negative payments.** The day's total is then just a sum.
- **Stations and plans are soft-deleted (`removed = 1`).** Old sessions and payments still point at them, so history stays correct after the setup changes.
- **Pay-later amounts live in a `dues` table**, not as a flag on the session. One session can owe for several things (the session, an extension, over-time), and settling turns each due into a real payment with its own label.
- **One running session per station is enforced by the database:**
  ```sql
  CREATE UNIQUE INDEX one_running_session ON sessions(station_id) WHERE ended_at IS NULL;
  ```
  The code checks first, but if two counters press Start on the same PC at the same moment, the index guarantees only one wins. The other gets a 409 error.

## 5. The server is the source of truth

The page still checks things like "this ticket is for a different station type" and "that booking clashes", because instant feedback is nicer than a round trip. **The server checks everything again**, because anyone can send requests without the page. Examples:

- An over-time charge below zero is refused.
- A plan can't be used on the wrong kind of station.
- A booking can't overlap another booking or a session still running.
- Every amount and method is validated (`UPI`, `Cash`, or `Due` where allowed).

The end-of-session bill (over-time minutes, suggested charge, minutes going back on a ticket) comes from the server's `/bill` endpoint, so every counter shows the same numbers.

## 6. Concurrency

- Each change runs in a single `BEGIN IMMEDIATE` transaction, which takes SQLite's write lock up front. Two simultaneous changes run one after the other, and a change either fully happens or doesn't happen at all. For example, a failed setup save leaves nothing half-saved, and there's a test for that.
- **WAL mode** lets the page keep reading state while a write is in progress.
- SQLite is the right size here: one cafe, a handful of devices, a few writes a minute. It needs no separate database server. If this became a multi-branch product, I'd move to PostgreSQL. The SQL is standard enough for that to be a small change.

## 7. Business rules

| Rule | Why |
|---|---|
| 2 minutes' grace before over-time counts | Customers need a moment to save and log off. Charging for 30 seconds causes arguments. |
| Over-time uses the per-minute rate of the shortest plan, rounded **up** to ₹5 | It's fair to the customer and avoids handling odd change. Staff can edit the suggestion. |
| Unused ticket minutes go back on the ticket | A prepaid ticket is the customer's money, so leaving early shouldn't lose it. |
| A booking advance is subtracted at check-in | Otherwise the customer would pay twice. |
| Queue tokens restart at 1 each day | Short numbers are easier to call out. |
| Ticket codes skip 0/O and 1/I/L | They get read aloud and typed by hand. |

## 8. API design

Each change is a small, specific endpoint, for example `POST /api/sessions`, `POST /api/sessions/<id>/extend`, `POST /api/sessions/<id>/stop`, `POST /api/tickets`, `POST /api/bookings` and `PUT /api/setup`. They don't share one generic "save everything" call. That way the server knows the intent of each change and can apply the right rules.

Every change responds with the **full current state**. That keeps the page simple: it never patches its own copy, it redraws from what the server says. The cost is payload size, so the state covers only the last 31 days plus anything still open (running sessions, unpaid dues, future bookings, unused tickets). For years of history I'd add paged endpoints such as `GET /api/payments?day=…`.

Status codes are meaningful: `201` created, `400` bad input, `401` PIN needed, `404` not found, `409` clash with existing data.

## 9. Keeping counters in sync

- **Polling every 5 seconds.** It's simple, it survives the server restarting, and it's plenty fast for a cafe. WebSockets or Server-Sent Events would push changes instantly but add moving parts. That would be my next step if instant updates mattered.
- The page skips a refresh while a dialog is open or a form is being typed in, so a background update never wipes what staff are entering.
- **Clock skew:** countdowns compare the session's start (server time) with "now". If a phone's clock is two minutes off, its timers would be wrong. Each state response includes the server's time, and the page keeps the difference (`skew`), so every device counts down the same.

## 10. Security

- An optional staff **PIN** (`COUNTER_PIN`) protects every API call. It's checked with `hmac.compare_digest`, which takes the same time for right and wrong guesses, so an attacker can't work out the PIN by timing responses.
- All user text (names, phone numbers) is escaped before it goes into the page, so a name like `<script>` shows up as text instead of running.
- SQL uses parameters (`?`), never string building, so input can't change a query.
- **Known limits:** the app has one shared PIN rather than per-staff accounts, no HTTPS by default and no rate limiting. It's designed for a cafe's own Wi-Fi, not the open internet. Putting it online would need real logins, HTTPS (for example behind Caddy or nginx) and an audit log of who did what.

## 11. Testing

`backend/test_app.py` has 22 tests in two layers:

- **Unit tests** for the pure rules (grace period, ₹5 rounding, booking overlap edges, ticket codes).
- **API tests** using Flask's test client with a **temporary database** and a **fake clock**. The clock is passed into `create_app`, so a test can say "45 minutes pass" and check the result exactly. That includes refunds to tickets, dues settled on stop, advances used at check-in, clashes refused, tokens resetting the next day, voids not counted, a failed setup save leaving nothing changed, and the PIN guard.

Injecting the clock is what makes time-based rules testable. Without it, tests would need to sleep or would be flaky.

## 12. Frontend choices

- **No framework.** It's one HTML file with plain JavaScript. For a single screen with a dozen interactions, React would add a build step and dependencies without much benefit. The trade-off is that rendering is done by rebuilding HTML strings, which is fine at this size but would get messy if the app grew a lot.
- **Designed for the counter and the phone.** Large tap targets, timers readable from a step back, and a layout that stacks on narrow screens.
- **Colour carries meaning, backed by text.** Busy, ending soon, time up, free and booked each have a colour and a written label.

## 13. What I'd do next

1. Push updates with Server-Sent Events instead of polling.
2. Add per-staff logins and an audit log (who started, stopped or voided what).
3. Write a small agent for each PC that locks the screen and unlocks it with a ticket code.
4. Add UPI QR codes generated per payment, with the amount filled in.
5. Add paged history endpoints and a monthly report.
6. Package with Docker for one-command setup.

## 14. Questions I expect, and short answers

- **Why SQLite and not MySQL or Postgres?** One cafe and a few devices: SQLite is a single file, needs no server, and handles this easily. The schema is standard SQL if it ever needs to move.
- **How do you stop two people starting the same PC?** A partial unique index on running sessions, plus a check in code for a friendly message.
- **Why integers for money?** Floating-point rounding errors. Rupees are whole numbers here.
- **What happens if the server restarts mid-change?** Each change is one transaction, so it either fully happened or not at all.
- **Why return the whole state after every change?** It keeps the client simple and always correct. The cost is size, which I limit with a 31-day window.
- **How did you test time-based logic?** I injected a fake clock into the app, so tests control "now".
- **Why a separate `logic.py`?** Business rules with no framework or database are fast to test and survive a framework change.
