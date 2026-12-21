# Order service

A small shop sells kettles, tea, coffee and mugs. This service takes the orders.
For each order it asks a **fulfilment provider** to reserve the stock, ship it
and bill the customer.

In the week of 2 to 8 November things went wrong: customers were charged more
than once, prices were wrong, stock was blocked and orders failed. This
repository finds why, fixes the service, repairs that week's data and proves
it with tests.

> The original task is kept unchanged at the end, under
> [The original task](#the-original-task).

---

## At a glance

| | |
|---|---|
| Complaints | **7 of 7 resolved**, each checked on the repaired data |
| Service | 15 tickets, each on its own branch with its own tests |
| Works with several workers | Yes: one order per purchase and one shared provider wait, across processes |
| Data repair | `app/repair.py`: fixes the week, safe to run twice, safe while the service runs |
| Tests | **125 of 125 pass**, list in [TEST-CASES.md](TEST-CASES.md) |
| Code covered by tests | **99%** (statements and branches) |
| Notes | [NOTES.md](NOTES.md): changes, decisions, open worries |

---

## 1. The root cause

Most problems come from one thing: **the provider does not behave the way its
documentation says.** I called its sandbox to find out what it really does.

| # | The documentation says | What the provider really does | What it caused |
|---|---|---|---|
| A | A timed-out request was not processed | It **was** processed: the order exists and is billed | Double charges |
| B | Never send a reference twice | Sending it again is safe: you get the existing order back | (This is the way out of A) |
| C | A refused order reserves nothing | The products before the missing one **stay held** | Stock blocked |
| D | A "please wait" is for that one request | It is for **every** call, and calling early **restarts** it | Lunchtime failures |

---

## 2. The issues and how each was resolved

### Issue 1 and 2: Customers charged two or four times

- **What customers saw:** one order, but the card was charged two or four times.
- **Why:** after a timeout the service tried again with a **new** reference.
  Because of A, every try became another paid order.
- **Fix:** all tries for one purchase use **one** reference. If every try fails,
  anything left at the provider is cancelled, refunded and released before the
  customer is told "failed".
- **Repair:** 54 extra orders cancelled and refunded, for 35 customers.

### Issue 3a: Discounts priced wrong

- **What finance saw:** four bags of coffee at 24.82; the price list says 24.84.
- **Why:** the discount was taken off the whole line instead of one unit.
- **Fix:** take the discount off one unit, round half up to the cent, then
  multiply. All money maths is now exact (`Decimal`).
- **Repair:** 208 orders repriced.

### Issue 3b: Provider billed a cent less

- **What finance saw:** a 19.99 kettle billed as 19.98.
- **Why:** the amount in cents was cut off (1998.99 became 1998).
- **Fix:** round to the nearest cent.
- **Repair:** 218 orders billed the missing amount, 2.85 in all.

### Issue 4: Mug deal gave too few free mugs

- **What the customer saw:** six mugs, paid for five; should be four.
- **Why:** only one mug was ever free, however many were bought.
- **Fix:** one free for every three mugs, any size, cheapest first.
- **Repair:** repriced with the rest, and the over-payments refunded:
  135.00 back over 19 orders.

### Issue 5: Refused as out of stock

- **What the customer saw:** "out of stock" for a grinder the warehouse had.
- **Why:** because of C, refused orders left stock held.
- **Fix:** a refused order always releases its held stock.
- **Repair:** 22 holds released.

### Issue 6: Orders failing at lunchtime

- **What operations saw:** 31 orders failed in 7 minutes after one "wait 30 seconds".
- **Why:** because of D, the service called again at once, which kept the wait going.
- **Fix:** the service remembers the wait for every request. A wait of 2 seconds
  or less is waited out. A longer one answers **503 at once** with a
  `Retry-After` header, without calling the provider.

### Issue 7: Daily report too high

- **What finance saw:** cancelled orders counted in orders and revenue.
- **Fix:** only confirmed orders count. 3 November now shows 71 orders, not 74.

### Other rules that were missing

| Rule from the task | Now |
|---|---|
| Same request, different cart | Refused with 409 |
| `charged` is what the customer really paid | Taken from the provider's bill |
| Cancelling gives the money back | Always refunds, safe to repeat |
| Credit never above 25.00 | Refused with 409, safe when two requests arrive together |
| Two identical requests at the same moment | One order, one charge, even on different workers |
| Purchase stored twice in our database | 3 found; the copies cancelled and refunded |

### Found while reviewing the first round of fixes

| Problem | Fix |
|---|---|
| The duplicate-request guard and the provider wait lived in one process's memory, so a second worker or a restart ignored them | Both are kept in the database (T11, T12) |
| A crash after the provider billed but before we saved the order left an order nobody tracked | The purchase keeps its provider reference; a retry finds that order instead of billing again (T11) |
| A copy of a request could slip in just after the first copy saved, and bill again | The "already saved?" check now runs under the same lock as the claim (T11, caught by the tests) |
| A short "please wait" used up one of the 3 tries | Only real failures count (T13) |
| A provider "invalid request" was shown to the customer as "out of stock" | It now answers 502 (T13) |
| The repair could cancel an order being placed at that moment | It leaves purchases in progress alone (T14) |
| If rebilling failed, the repair left `charged` showing the wrong amount | `charged` always follows the provider (T15, caught by the tests) |

---

## 3. The data repair

Run it with `uv run python -m app.repair`. It can run while the service is
taking orders: purchases being placed at that moment are left alone.

It reads the files named by `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG`,
changes the provider only through its API, and does not depend on any order
number. Every step only acts on what is still wrong, so **the second run does
nothing**.

| Step | What it does | This week |
|---|---|---|
| 1 | Release stock still held (not by a purchase in progress) | 22 holds |
| 2 | Purchase stored twice: keep the oldest, cancel and refund the rest | 3 orders |
| 3 | Provider orders that are not ours: cancel and refund | 54 orders |
| 4 | Work out every order's price again | 208 orders |
| 5 | Bill each order exactly its price; set `charged` to match | 19 refunded, 218 topped up |
| 6 | Forget purchases whose request died, so they can be tried again | 0 |
| 7 | Check every rule, print anything still wrong | 0 problems |

---

## 4. Decisions

| Decision | Why |
|---|---|
| Bill the missing cent or two on under-billed orders | The task says old orders follow the price list, and finance called the 19.98 kettle wrong |
| Refund over-billed orders | Nobody may pay more than their orders cost |
| Refund customers told "failed" who never tried again | They believe they have no order |
| Of a purchase stored twice, keep the oldest | Orders are cancelled, never deleted |
| Leave credit already above 25.00 | Taking back an apology does more harm; new credit is refused |
| Claim purchases in a separate table, not a unique index on orders | Old databases hold repeats and the service must still start on them |
| A short wait does not use up a try (at most 5 per order) | The task says to wait and carry on; the cap stops endless waiting |
| An invalid request answers 502, not 409 | It is our fault, not the customer's and not out of stock |
| Keep money stored as REAL | Every value is rounded to the cent and summed in `Decimal`; migrating every database to cents is a bigger risk than the gain |

---

## 5. Quality

- **125 tests, all passing**, the whole suite run 3 times in a row with the same result.
- **Every new test was run against the old code**, to prove it catches the bug.
- **Concurrency tests** (identical requests at once, the repair running while
  orders are placed) were each repeated 5 to 15 times.
- **Checked on the real server**: 2 worker processes, 10 identical requests at
  once gave one order and one charge; the repair ran while it served.
- **Two QC passes** over the tests. The first added 22 cases for limits and
  edge cases; the second added tests for every failure path. The tests found
  2 real bugs, both fixed (see "Found while reviewing" above).
- **99% of the code is covered.** What is left cannot run inside the tests:
  the "wrong Python version" exit, and the repair's start-up lines, which a
  separate test runs as a real command.

| Part | Covered |
|---|---|
| Prices, orders, report, database, provider client, API | 100% |
| Repair | 98% (its start-up lines run in a separate process, not counted) |
| **Total** | **99%** |

The full list of test cases with results is in [TEST-CASES.md](TEST-CASES.md).

---

## 6. How to run it

| | |
|---|---|
| Install | `uv sync` |
| Run the tests | `uv run pytest` |
| List the test cases with results | `uv run python tools/test_cases.py` |
| Start the service | `uv run uvicorn app.main:app`, then open http://127.0.0.1:8000/docs |
| Repair the data | `uv run python -m app.repair` |
| Put `data/` back as it was | `uv run python tools/reset_data.py` |

`data/` is left as it was received, so the repair can be run on it.

---

## 7. How the work was done

Each fix was a ticket ([TICKETS.md](TICKETS.md)) on its own branch, tested,
then merged into `main`. The git history shows the order.

| Ticket | What | Branch |
|---|---|---|
| T1 | Double charges, cut-off cents | `fix/duplicate-charges` |
| T2 | Prices and the mug deal | `fix/pricing` |
| T3 | Waiting when the provider is busy | `fix/provider-busy` |
| T4 | Stock left held | `fix/stock-holds` |
| T5 | Daily report | `fix/daily-report` |
| T6 | Order rules | `fix/order-rules` |
| T7 | Credit limit | `fix/credit-limit` |
| T8 | Data repair | `feature/repair` |
| T9 | Identical requests at once | `fix/concurrent-requests` |
| T10 | Notes | `docs/notes` |
| QC | Extra tests and the test-case list | `test/qc-coverage` |
| T11 | One purchase across workers and crashes | `fix/shared-purchase-claims` |
| T12 | Provider wait shared by every worker | `fix/shared-provider-wait` |
| T13 | Short waits, invalid requests | `fix/provider-replies` |
| T14 | Repair while the service runs | `fix/repair-while-running` |
| T15 | Failure paths tested | `test/error-paths` |

---

## 8. Still worth watching

- **Customers billed a cent or two extra** may ask why. Support should know.
- **The repair should run regularly**, not only once: if the provider is down
  while a failed order is being undone, the repair is what finds the leftover.
- **SQLite under heavy load.** Many workers on one SQLite file would wait on
  each other's short write locks. A bigger shop would use a database server.
- **A new week of data may hold new kinds of problems.** The repair's final
  check reports anything it could not fix and exits with an error.

---

# The original task


A small shop sells kettles, tea, coffee and mugs. This service takes the orders.
For each order it asks a **fulfilment provider** to reserve the stock, ship it
and bill the customer.

During the week of 2 to 8 November things went wrong. Customers, finance and
operations sent the complaints in `evidence/complaints.md`. The warehouse is
holding every order from that week until our data is right, so nothing has been
shipped yet and everything can still be corrected.

## Get it running

You only need **uv**. It installs everything else, including Python 3.12, so
you do not need to install Python yourself.

1. Install uv, if you do not have it, and then open a new terminal:
   - macOS and Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Windows (PowerShell):
     `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. In this folder, install Python 3.12 and the packages: `uv sync`
3. Run the tests: `uv run pytest`

It works when the last line says `27 passed`. Steps 2 and 3 take a minute or
two; step 2 needs the internet once.

If the Python version is wrong, every command stops at once with one line that
says which version is needed.

## Your task

1. **Fix the service** so that none of the complaints can happen again.
2. **Put right what is already wrong.** `data/` holds our database and the
   provider's sandbox as they were at the end of that week. Write the repair in
   `app/repair.py`. The complaints are examples: every order with the same
   problem must be put right, not only the ones that are named.
3. **Add tests** for what you fix.
4. **Write `NOTES.md`**: what you changed, the decisions you made and why, and
   what you would still worry about.
5. **Save your AI conversation** in a folder called `AI-LOG`. This one is yours
   to do by hand, not your AI tool's (see below).

Every listed complaint must be resolved by the end.

This is a live shop with real customers and real money. Anything you do to
their orders or payments is your decision to justify.

You have **2 hours** in all. That includes getting it running (about 10
minutes) and recording and uploading a short video at the end (about 20
minutes, see below), which leaves about 90 minutes for the work itself.

This is more work than one person can type in that time,
and that is on purpose: we expect you to use AI tools, and we want to see how
you direct them and how you check what they give you. Any tools are allowed.
You may not finish everything. Decide what matters most, do that well, and tell
us in `NOTES.md` what you left and why.

You will be asked to explain your solution afterwards, on a short call.

## Running it

| | |
|---|---|
| Run the tests | `uv run pytest` |
| Start the service | `uv run uvicorn app.main:app` (then open http://127.0.0.1:8000/docs) |
| Run the repair | `uv run python -m app.repair` |
| Put `data/` back as you got it | `uv run python tools/reset_data.py` |

The commands are the same on Windows (PowerShell), macOS and Linux.

## What you have

| | |
|---|---|
| `app/` | The service. `main.py` is the HTTP API, `orders.py` creates and cancels orders, `pricing.py` and `catalog.py` work out prices, `provider_client.py` talks to the provider, `db.py` stores things, `reports.py` is the daily report, `repair.py` is where the repair goes. |
| `provider/` | The provider's sandbox. It is compiled: treat it as a black box and do not decompile or disassemble it. Find out what it does by calling it; `tools/try_provider.py` is a scratch file for that. |
| `docs/provider-api.md` | The provider's documentation. It is known to be out of date. Where the documentation and the provider disagree, the provider is right. |
| `data/orders.db` | Our database at the end of that week (SQLite). |
| `data/provider-state.json` | The provider's sandbox with that week's orders in it. Change it only by calling the provider, never by hand: the provider checks the file. |
| `data/service.log` | The service's log for that week. The service keeps adding to it. |
| `data/original/` | Untouched copies of the three files above, for `tools/reset_data.py`. |
| `evidence/complaints.md` | The complaints. |
| `evidence/provider-export.csv`, `provider-holds.csv` | What the provider's account manager sent us: their orders and their held stock at the end of that week. It is the same as `provider.list_orders()` and `provider.list_holds()` give you. |
| `tests/` | The tests we have. They pass. |

## The rules

### Orders

- A customer's app sends a cart together with a `request_id` that it makes up
  for that purchase. One customer plus one `request_id` is **one purchase**:
  however often that request arrives, there is one order for it and the
  customer pays once. A repeated request gets the same order back, with status
  200 instead of 201.
- Two different customers may happen to use the same `request_id`. Those are
  two purchases.
- The same customer and `request_id` with a different cart is refused with
  status 409.
- A quantity is between 1 and 1,000. A product listed twice in a cart counts as
  one line with the quantities added up.
- For each order we ask the provider to create one order with the same items,
  and to bill the customer the order's total, in cents.
- Every confirmed order of ours has exactly one live order at the provider, and
  every live order at the provider belongs to exactly one confirmed order of
  ours.
- `charged` on an order is what the customer has really paid for it, which is
  what the provider has billed for it.
- No customer may be left out of pocket: nobody ends up having paid more than
  their orders cost.
- Cancelling an order cancels it at the provider and gives the money back.
  Orders are never deleted: an order that should not exist is cancelled.
- If the provider does not have the stock, the order is refused with status
  409. Nothing may stay reserved at the provider for an order that was refused.
- If the provider cannot be reached, we try up to 3 times for one request, then
  answer 503.
- If the provider asks us to wait, we do not call it again until the wait is
  over. For a wait of 2 seconds or less we wait and then carry on. For a longer
  wait we answer 503 at once, with a `Retry-After` header that gives the wait
  in whole seconds, rounded up.

### Shop credit

- Support can give a customer shop credit, to say sorry. A customer never
  holds more than 25.00 of shop credit: credit that would take them above that
  is refused with status 409.

### Prices

| Product | SKU | Price | Deal |
|---|---|---|---|
| Kettle | `KETTLE` | 19.99 | |
| Coffee grinder | `GRINDER` | 34.90 | |
| Teapot | `TEAPOT` | 24.00 | 10% off |
| Green tea, 100 g | `TEA-GREEN` | 4.45 | 10% off |
| Black tea, 100 g | `TEA-BLACK` | 3.80 | |
| Coffee beans, 250 g | `COFFEE` | 7.30 | 15% off |
| Paper filters, 100 | `FILTERS` | 2.25 | 30% off |
| Teaspoon | `SPOON` | 1.20 | 3 for 3.00 |
| Large mug | `MUG-LARGE` | 8.50 | Buy 2, get 1 free |
| Medium mug | `MUG-MEDIUM` | 6.00 | Buy 2, get 1 free |
| Small mug | `MUG-SMALL` | 4.50 | Buy 2, get 1 free |

- **Percent off** applies to the price of one unit. The result is rounded to
  the cent, and half a cent rounds up. Then it is multiplied by the quantity.
  Green tea at 4.45 less 10% is 4.005, so one costs 4.01 and three cost 12.03.
- **3 for 3.00**: every full set of three teaspoons costs 3.00, the rest cost
  the normal price. Four teaspoons cost 4.20.
- **Buy 2, get 1 free** counts all mugs in the order together, whatever their
  size. For every three mugs, one is free, and the free ones are the cheapest
  mugs in the order. With six mugs the two cheapest are free; with five, one.
- A line's `unit_price` is the price in the table. Its `line_total` is what
  that product's units cost after the deals. An order's total is the sum of
  its line totals. All of them are whole cents.
- These prices and deals also apply to the orders that are already in the
  database.

### The daily report

For one date, the report covers the confirmed orders placed on that date.
Cancelled orders are left out. `orders` is how many there are, `revenue` is the
sum of their totals, and `units_sold` is the number of units per product.

## The repair

`uv run python -m app.repair` must put right the files named by the
environment variables `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG` (when
they are not set, these are the three files in `data/`; `app/config.py` reads
them). It must be safe to run twice.

We will run your repair on the data you have, and on a second week of data that
has the same kinds of problems in different orders. So it must not depend on
particular order numbers. We run it twice, then start your service on the
repaired data and use it.

## Keep these as they are

We check your work through the API and the provider, so these must not change:

- The paths of the API, and the names of the fields in what it returns. Money
  is a number like `19.99`.
- `uv run uvicorn app.main:app` starts the service, on an empty database and on
  an existing one such as `data/orders.db`.
- `uv run python -m app.repair` runs the repair.
- The products, prices and deals.
- The environment variables `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG`.
- `provider/`: we replace it with our own copy of the same provider.
- No new packages. `uv sync` installs everything you need.

## AI-LOG

This step is for you, the candidate, to do by hand at the end. It is not a job
for your AI tool.

Save every conversation you had with an AI tool into a folder called `AI-LOG`.
Use the tool's own export, share or download button, or select the conversation
and paste it into a text file. Include all of it, also the dead ends. If you
used several tools or sessions, include each one.

Do not ask the AI to write the log or to repeat its conversation. A retelling
is not the conversation, and some tools end the session when asked for it.

## The video

Finish with a screen recording of 2 to 5 minutes, with your voice. It is part
of the 2 hours, so stop working in time to make it. In it:

- show the code you ended up with,
- explain what was built: what was wrong and what you changed,
- explain the decisions you made and why.

Any recording tool will do. Upload it somewhere we can open it and paste the
link in our submit form.

## If you're new to Python

- Run one test file: `uv run pytest tests/test_orders.py`. Run one test:
  `uv run pytest -k timeout`. Add `-x` to stop at the first failure and `-s`
  to see what your `print(...)` calls print.
- To stop and look around at some line, put `breakpoint()` there and run the
  test with `-s`. Type a variable's name to see it, `c` to continue.
- Look at the database: `uv run python -m sqlite3 data/orders.db`, then for
  example `select * from orders limit 5;` and `.quit`.
- Try something quickly: `uv run python`, then `import app, provider`.
- Tests never touch `data/`: each one gets an empty database and an empty
  provider (see `tests/conftest.py`).

## If you have time

Make order creation safe when two identical requests arrive at the same moment.

## How to submit

Push your work to your own GitHub repository, or zip the folder and share a
link to the zip. Paste the link in our submit form, together with the link to
your video. Check that both links can be opened by someone who is not signed in
as you.

If you use git, commit as you go: it shows us the order you worked in.
