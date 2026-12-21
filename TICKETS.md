# Tickets

One branch per ticket, cut from `main`. Each ticket is done when its tests are
written, the full suite passes (`uv run pytest`), and the branch is merged back
into `main`.

Decisions taken (see NOTES.md for the reasoning):

- Orders that were under-billed are billed the missing amount (mostly one cent lost to rounding), so the provider bills the price list.
- Credit already above 25.00 is left alone; only new credit is refused.
- Provider orders that have no confirmed order of ours are cancelled and refunded.

What calling the provider showed (the docs are wrong on these):

- A timed-out `create_order` IS processed: the order exists and is billed.
- Sending the same reference again after a timeout is safe: one order only.
  A reference refused with 422 can be sent again.
- A 422 on a multi-line cart leaves the earlier lines held under the reference.
- A 429 wait is global, not per request, and calling during the wait restarts it.

---

## T1 - Stop double charges on timeout  (`fix/duplicate-charges`)

Complaints 1, 2, 3b.

- `app/provider_client.py`: one reference per purchase, reused on every try.
  After a timeout, look the order up by reference before trying again; a
  `duplicate_reference` reply carries the existing order, use it.
- After 3 failed tries: if an order exists under the reference, cancel and
  refund it, release any hold, then 503.
- Amount in cents is rounded, not truncated (19.99 -> 1999).
- Tests: timeout then ok -> one provider order, one charge; three timeouts ->
  503 and no live provider order; kettle billed 1999.

## T2 - Correct prices  (`fix/pricing`)

Complaints 3a, 4.

- `app/pricing.py`: exact decimal maths; percent off per unit, half-up, then x quantity;
  buy 2 get 1 free counts all mugs, one free per 3, cheapest units free.
- Tests: 4 coffee 24.84, 3 green tea 12.03, 6 medium mugs 24.00, 5 mugs,
  mixed sizes, spoons, rounding edge cases.

## T3 - Respect the provider's wait  (`fix/provider-busy`)

Complaint 6.

- `app/provider_client.py`: shared "do not call before" time. Wait <= 2 s: sleep
  and carry on. Longer: 503 at once with `Retry-After` (whole seconds, rounded up),
  without calling the provider.
- `app/orders.py`, `app/main.py`: new `ProviderBusy` error -> 503 + header.
- Tests: 30 s wait -> 503, `Retry-After: 30`, no further provider call, and the
  next request inside the window is also 503 without a call; short waits go through.

## T4 - Release held stock on refusal  (`fix/stock-holds`)

Complaint 5.

- `app/provider_client.py`: after any refusal (422), release the reference.
- Tests: multi-line cart refused -> no holds, stock unchanged.

## T5 - Daily report counts confirmed orders only  (`fix/daily-report`)

Complaint 7.

- `app/reports.py` / `app/db.py`: leave cancelled orders out.
- Tests: a cancelled order is not in orders, revenue or units.

## T6 - Order rules from the README  (`fix/order-rules`)

- Same customer + request_id with a different cart -> 409.
- `charged` is what the provider billed (from its reply), not our total.
- Cancel: works when the provider already shows the order cancelled; refund
  is always made; `charged` taken from the provider.
- Tests for each.

## T7 - Shop credit limit  (`fix/credit-limit`)

- Credit that would take a customer above 25.00 -> 409 (compared in cents).
- Tests: up to 25.00 accepted, 25.01 refused.

## T8 - Repair the data  (`feature/repair`)

- `app/repair.py`, in order: release holds; cancel duplicate orders of ours
  (keep the oldest); cancel and refund provider orders that are not ours; make
  sure our cancelled orders are cancelled and refunded at the provider; reprice
  every order; refund over-billing and set `charged` to what is billed; log every
  money change; finish with a self-check of the rules.
- Safe to run twice; no order numbers in the code.
- Tests: a broken data set built in the test, repaired twice, rules hold,
  second run changes nothing. Plus a run on a copy of `data/`.

## T9 - Two identical requests at once  (`fix/concurrent-requests`)

Bonus.

- A lock per customer + request_id, so only one copy runs at a time.
- Test: two threads, same request -> one order, one charge, one 201 and one 200.

## T10 - NOTES.md  (`docs/notes`)

- What was wrong, what changed, decisions, remaining worries, what was left.

---

## Second round: everything the first round left open

## T11 - One purchase across workers and crashes  (`fix/shared-purchase-claims`)

- A purchase is claimed in a `purchases` table before the provider is called;
  copies wait for its order. The "order already saved?" check runs under the
  same lock as the claim.
- The claim keeps the provider reference: after a crash, a retry reuses it and
  finds the order instead of billing again.
- Tests: another worker's claim, a copy giving up, crash recovery, an undone
  reference not reused, races repeated 15 times.

## T12 - The provider's wait shared by every worker  (`fix/shared-provider-wait`)

- The wait is one row in the database, only ever extended.
- Tests: wait stored, a wait set by another worker respected, never shortened.

## T13 - Provider replies  (`fix/provider-replies`)

- A short wait no longer uses up one of the 3 tries (cap: 5 per order).
- A 422 that is not about stock answers 502, not "out of stock".
- Tests: every reply kind, with fake replies for those the sandbox rarely sends.

## T14 - Repair while the service runs  (`fix/repair-while-running`)

- Purchases in progress are left alone; dead ones are settled and forgotten.
- Tests: in-flight hold and order untouched, dead purchase settled, the repair
  looping while 12 orders are placed at once.

## T15 - Failure paths  (`test/error-paths`)

- Tests for cancel and refund failures, unfindable duplicates, and the repair
  command's output and exit code.
- Found and fixed: a failed rebill left `charged` out of step with the provider.
