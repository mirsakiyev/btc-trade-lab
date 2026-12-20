# Task 1.1 — In-memory ledger kernel (accounting portion of A1)

Status: approved for implementation. This is a project-authored task
specification. All prices and amounts below are synthetic test values.

## Scope

One paper account in USDT holding at most one net position in a linear
USDT-margined perpetual. The account receives immutable events, each carrying
a stable ID supplied by the caller:

- **Fill**: side (`buy`/`sell`), quantity, price, fee rate, liquidity role
  (`maker`/`taker`), and intent (`open` to open from flat or add on the same
  side, `reduce` for reduce-only).
- **Funding**: a signed USDT amount (negative is a debit, positive a credit).
- **Order rejection**: a reason, with no cash effect.

Out of scope: order matching, stops, persistence, crash recovery, leverage,
margin, liquidation, risk sizing, data feeds, Pine translation, UI, and any
placeholder for them. This kernel books fills that it is given. It does not
show that stops execute end to end, or that the account recovers from a crash.

Python 3.12 standard library only.

## Accounting conventions

1. **Numbers.** `decimal.Decimal`, computed in a local context that does not
   depend on the caller's decimal context. Inputs may be `Decimal`, `str`, or
   `int` where appropriate. Reject `float`, `bool`, NaN or infinite values,
   non-positive quantity or price, and invalid side, role, or intent.
2. **Precision.** Cash postings (realized P&L, fees, funding) are quantized to
   8 USDT decimal places with `ROUND_HALF_EVEN`. Fill price and quantity are
   stored exactly as given. This precision is a simulator convention for the
   offline fixtures and is subject to later validation against the contract.
   Supported inputs (also a simulator convention): every number must have an
   adjusted exponent in [−18, 18] (zero exempt) and at most 34 significant
   digits. Fee rates must not be negative; maker rebates are a later decision.
3. **Record.** An append-only event record. Opening cash is recorded once. Cash,
   signed position, average entry cost, gross realized P&L, fees, funding, and
   marked equity are all derived from the record.
4. **Cash.** Cash changes only by realized P&L, signed funding, and fees.
   Each fill incurs one fee: `|quantity| × price × fee rate`. A rejection is an
   audit event with zero cash effect.
5. **Position rules.**
   - Opening from flat and adding on the same side are valid. An addition may
     be larger than the existing position.
   - A reduction must oppose an open position and cannot exceed its absolute
     size.
   - A reduce-only fill while flat is rejected.
   - No fill may reverse through zero. A new opposite position needs a separate
     opening event after the position is closed.
6. **Identity and atomicity.**
   - Event identity is checked before any validation that depends on the
     position.
   - An identical redelivery returns `duplicate` and changes nothing, including
     after a full close.
   - Reusing an ID with different content fails.
   - An invalid event leaves cash, position, the event record, fees, and the
     set of accepted IDs unchanged. A corrected event may reuse an ID that was
     never accepted.
7. **Cost basis.** Enough cost basis is carried through partial exits that no
   rounding residual is lost.
   - At final close, total gross realized P&L for the position equals total
     sell proceeds minus total buy cost, rounded once to posting precision.
   - Quantity is then zero and the cost basis is cleared.
8. **Equity.** While a position is open, equity = cash + q × mark − q × average
   entry, where q is the signed quantity. When flat, equity = cash.

## Acceptance checks

Each case starts at 10,000 USDT, with a fee rate of 0.0005 per fill unless the
case says otherwise. Expected values are computed independently of the kernel.

| Case | Events | Expected |
|---|---|---|
| A1 | Buy 0.01 at 60,000; funding −0.06; sell 0.01 at 59,450 | Gross −5.50; fees 0.30000 and 0.29725; net −6.15725; equity 9,993.84275; flat |
| Short | Sell 0.01 at 60,000; buy 0.01 at 60,550 | Equity 9,993.89725 |
| Partial exits | Buy 0.10 at 100,000; sell 0.04 at 99,800; sell 0.06 at 99,700 | Realized −8 and −18; equity 9,964.013 |
| Rounding, long (no fees) | Buy 0.01 at 100; buy 0.02 at 101; sell 0.01 at 101 three times | Gross +0.01000000; equity 10,000.01000000; same result as one 0.03 exit |
| Rounding, short (no fees) | Sell 0.01 at 101; sell 0.02 at 100; buy 0.01 at 100 three times | Gross +0.01000000; equity 10,000.01000000; same result as one 0.03 exit |

Also tested:

- A funding credit of +0.06.
- A rejection while flat.
- Unrealized P&L on open long and short positions.
- Same-ID retries of funding and closing fills.
- Conflicting IDs.
- Invalid inputs.
- Over-closes and stale reduce-only fills.
- Atomicity after a failed event.
- Reproducible randomized sequences, with net cash flows at flat checked
  against an independent calculation.

Command: `python -B -m unittest discover -s tests -t . -v`
