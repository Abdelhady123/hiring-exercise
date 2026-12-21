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
| `app/orders.py`, `app/db.py` | Same request with a different cart gives 409. `charged` comes from the provider. Cancelling is safe to repeat and always refunds. A lock per purchase, so two identical requests at once make one order. | rules |
| `app/db.py`, `app/main.py` | Credit above 25.00 gives 409, checked under a write lock. | rules |
| `app/repair.py` | The data repair (below). | all |

## The repair

It reads the files named by `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG`,
changes the provider only through its API, and knows no order numbers. Each
step looks at the current state and acts only on what is still wrong, so the
second run does nothing.

1. Release every hold. With the service stopped, none of them belongs to a request in progress.
2. A purchase stored more than once: keep the oldest, cancel and refund the others.
3. Provider orders with no confirmed order of ours: cancel and refund them.
4. Work out every order's lines and total again with the corrected prices.
5. Bill every confirmed order exactly its total, then set `charged` to what is billed.
6. Check the rules, print anything still wrong, and exit with an error if there is any.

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
  and the service must still start on them, so a lock in the service does the job.
- **A short wait counts as one of the 3 tries.** This keeps a request from
  looping forever on a provider that stays busy.

## What I would still worry about

- **One process only.** The purchase lock and the provider wait are kept in
  memory. With more than one worker they must move to shared storage, for example
  a pending row with a unique key.
- **Repair while the service runs.** Step 1 could release the hold of a live
  request. It must run with the service stopped.
- **A clean-up that fails.** If the provider stops answering while a failed
  purchase is being undone, a billed order can stay behind. The repair finds it,
  so running it regularly as a reconciliation would be safer.
- **Extra charges of a cent or two.** Correct by the price list, but some
  customers may ask about them. Support should know.
- **Money stored as floating point.** Every calculation goes through `Decimal`,
  but storing whole cents would be safer.
- **A second week of data may hold cases this week did not.** For example, a
  confirmed order whose provider order was cancelled is handled but was not seen
  here. The final check reports anything the steps did not fix.

## What I left out

- Moving the lock and the wait to shared storage, which only matters with more
  than one worker.
- Changing the database to store cents, which is a bigger change than this time allowed.
