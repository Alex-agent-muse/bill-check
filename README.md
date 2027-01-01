# bill-check

Itemised bill reconciliation + IHG milestone F&B voucher calculator.

The agent only transcribes a bill photo into JSON; **all arithmetic happens
in this program**. If the itemised sum does not match the printed bill
total, it FAILs with a non-zero exit code — never report such a bill as
reconciled, and never estimate voucher counts from impression.

## Usage

```sh
bill-check check bill.json
# or: python3 bill_check.py check bill.json
```

```json
{
  "currency": "EUR",
  "total": 597.80,
  "payable": 493.10,
  "items": [
    {"name": "Room+city tax", "amount": 419.55, "category": "other"},
    {"name": "Dining", "amount": 110.00, "category": "dining", "tip": 0}
  ],
  "ambassador": {"intercontinental": true, "credit_shown": false, "usd_rate": 0.8725},
  "voucher_value_local": 17.45,
  "expected_vouchers": 6
}
```

- `items[].category`: `dining` or `other`; per-item `tip` and a global
  `tip` count toward dining (voucher-eligible spend includes tips).
- `ambassador.usd_rate`: local currency per 1 USD. `voucher_value_local`
  overrides the computed US$20-equivalent voucher value.
- `payable` / `expected_vouchers`: optional cross-checks; mismatch FAILs.

## Voucher rule (fixed in code)

InterContinental bill with no ambassador credit shown → deduct the
US$20-equivalent ambassador credit from the dining total first (the tool
prints a reminder to have the hotel apply it). Then:

```
ratio = dining_total_incl_tips_after_credit / US$20-equivalent
fraction < 0.5  -> round down
0.5 - 0.8       -> CHOICE NEEDED (exit 2), ask the user
fraction > 0.8  -> round up
```

Exit codes: `0` reconciled, `1` mismatch/FAIL, `2` voucher choice needed,
`3` usage/IO error.

## Tests

```sh
python3 tests/test_bill_check.py
```

Includes the Chantilly 2026-12-31 case (total 597.80, payable 493.10,
6 vouchers × 17.45 = 104.70).

MIT licensed.
