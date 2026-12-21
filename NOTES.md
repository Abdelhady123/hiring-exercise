# Notes

## How I worked

1. Read the complaints, the log, the database and the provider export side by
   side, and traced each named order through all four.
2. Called the provider's sandbox to check its documentation. Four points turned
   out to be wrong (below), and they explain most of the complaints.
3. Split the work into tickets (`TICKETS.md`). Each one got its own branch, its
   own tests, a full test run, and a merge into `main`.
4. For every fix I ran the new tests against the old code too, to make sure
   they catch the bug and do not just pass.
5. Ran the repair on a copy of `data/` twice, checked every complaint by hand
   on the result, and started the service on both the old and the repaired data.

## What the provider really does

| The documentation says | What the sandbox does |
|---|---|
| A timed-out request was not processed. | It was processed: the order exists and is billed. |
| Never send a reference twice. | It is safe: the reply is `duplicate_reference` with the existing order. |
| An out-of-stock order reserves nothing. | The lines before the missing product stay held under the reference. |
| A 429 wait applies to that request only. | It applies to every call, and calling during it starts it again. |

## What I changed

| File | Change | Complaint |
|---|---|---|
| `app/provider_client.py` | One reference for all tries of a purchase. `duplicate_reference` gives back the existing order. A purchase that fails is undone at the provider (cancelled, refunded, released) before the 503. | 1, 2 |
| `app/provider_client.py` | Amounts are rounded to the cent, not cut off. | 3b |
| `app/pricing.py` | Percent off per unit, rounded half up, then times the quantity. Every third mug free, cheapest first, across sizes. All sums in `Decimal`. | 3a, 4 |
| `app/provider_client.py`, `app/main.py` | A shared "do not call before" time. Waits up to 2 s are slept off; longer ones answer 503 at once with `Retry-After`, rounded up. | 6 |
| `app/provider_client.py` | A refused purchase releases its held stock. | 5 |
| `app/reports.py` | Only confirmed orders are counted. | 7 |
| `app/orders.py`, `app/db.py` | Same request with a different cart gives 409. `charged` comes from the provider. Cancelling is safe to repeat and always refunds. Two identical requests at once make one order (see the claims below). | rules |
| `app/db.py`, `app/main.py` | Credit above 25.00 gives 409, checked under a write lock. | rules |
| `app/db.py`, `app/orders.py` | Purchases claimed in the database: one order across workers, restarts and crashes. | 1, 2 |
| `app/db.py`, `app/provider_client.py` | The provider's wait kept in the database for every worker. | 6 |
| `app/provider_client.py`, `app/main.py` | Short waits do not use up a try; an invalid request answers 502. | 6 |
| `app/repair.py` | The data repair (below). | all |

## The repair

It reads the files named by `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG`,
changes the provider only through its API, and knows no order numbers. Each
step looks at the current state and acts only on what is still wrong, so the
second run does nothing.

It can run while the service takes orders: purchases being placed at that
moment are left alone.

1. Release every hold that does not belong to a purchase in progress.
2. A purchase stored more than once: keep the oldest, cancel and refund the others.
3. Provider orders with no confirmed order of ours (and not in progress): cancel and refund them.
4. Work out every order's lines and total again with the corrected prices.
5. Bill every confirmed order exactly its total, then set `charged` to what is billed.
6. Forget purchases whose request died, so they can be tried again.
7. Check the rules, print anything still wrong, and exit with an error if there is any.

On this week's data it released 22 holds, cancelled 3 repeat orders and 54
extra provider orders (35 customers), repriced 208 orders, refunded 135.00 over
19 orders, and billed 2.85 missing over 218 orders.

## Decisions and why

- **Under-billed orders are billed the missing amount.** Mostly one cent lost to
  the cut-off rounding. The task says the price list applies to old orders, and
  finance called the 19.98 kettle wrong. Leaving it would leave complaint 3 open.
- **Over-billed orders are refunded the difference.** Nobody may pay more than
  their orders cost.
- **Customers told the order failed, and who never tried again, are refunded.**
  They believe they have no order. Shipping it would surprise them.
- **Of a purchase stored twice, the oldest is kept.** The others are cancelled,
  not deleted, as the rules ask.
- **Credit already above 25.00 stays.** Two customers hold 30.00 and 40.00.
  Taking back an apology does more harm than the excess. New credit for them is refused.
- **No unique index on customer + request_id.** Old databases contain repeats
  and the service must still start on them. Instead, a purchase is claimed in a
  separate `purchases` table before the provider is called (T11).
- **A short wait does not use up a try.** Only failures count against the 3
  tries; short waits are capped at 5 per order so a request cannot loop forever (T13).
- **An invalid request answers 502.** It is our fault, not the customer's, so
  it is not reported as out of stock (T13).
- **Money stays stored as REAL.** Every value written is rounded to the cent
  and every sum is done in `Decimal`, so no error builds up. Changing the
  columns to whole cents means migrating every existing database, which is a
  bigger risk than the gain here.

## Second round: closing what the first round left open

| Was a worry | Now |
|---|---|
| The duplicate-request lock held in one process only | Purchases are claimed in the database: one order across workers and restarts (T11) |
| The provider's wait held in one process only | Kept in the database, shared by every worker (T12) |
| A crash between billing and saving left an untracked order | The claim keeps the reference; the retry finds the order instead of billing again (T11) |
| The repair needed the service stopped | It leaves purchases in progress alone (T14) |
| A short wait used up a try | It no longer does (T13) |
| Failure paths untested | Tested; this found a real bug in the repair, fixed (T15) |

Checked end to end on a copy of the real data: the server with 2 worker
processes, 10 identical requests at once gave one 201, nine 200 and one charge;
the repair ran while it was serving and its second run found nothing to do.

## What I would still worry about

- **Extra charges of a cent or two.** Correct by the price list, but some
  customers may ask about them. Support should know.
- **A second week of data may hold cases this week did not.** The final check
  reports anything the steps did not fix, and exits with an error.
- **A provider that is down while an order is undone.** What is left behind is
  found by the repair, so it should run regularly, not only once.
- **SQLite under heavy load.** Claims use short write locks; many workers on
  one SQLite file would contend. A larger shop would move to a server database.

## What I left out

- Storing money as whole cents (see Decisions).
- A scheduled reconciliation job: the repair does this job, but nothing runs it on a timer yet.
