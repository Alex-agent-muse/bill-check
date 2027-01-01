# bill-check

Generic itemised bill reconciliation, with plugins for programme-specific
calculations. The agent only transcribes a bill into JSON; **all arithmetic
happens in this program**. If the itemised sum does not match the printed
total, it FAILs with a non-zero exit code — never report such a bill as
reconciled, never estimate from impression.

The core knows nothing about any loyalty programme: it sums items
(amount + tip), checks alignment with the total, totals per category, and
runs requested plugins. Programme rules live in plugins (low coupling).

## Usage

```sh
bill-check check bill.json [--plugin NAME ...]
# or: python3 bill_check.py check bill.json
```

```json
{
  "currency": "EUR",
  "total": 597.80,
  "items": [
    {"name": "Room+city tax", "amount": 419.55, "category": "other"},
    {"name": "Dining", "amount": 110.00, "category": "dining", "tip": 0}
  ],
  "plugins": ["ihg_voucher"],
  "plugin_config": {
    "ihg_voucher": {"payable": 493.10, "expected_vouchers": 6,
                    "voucher_value_local": 17.45}
  }
}
```

Exit codes: `0` reconciled, `1` mismatch/FAIL (including plugin not found
or crashed), `2` a plugin needs a user choice, `3` usage/input/IO error.

Exactly one bill path is accepted — extra paths or unknown options exit
`3`, never silently ignored. Amounts must be JSON numbers (parsed as
`Decimal`, never float): strings like `"1,234.50"`, `null`, booleans,
`NaN` and `Infinity` are input errors naming the field. Alignment is
exact, with no rounding to cents, so 3-decimal currencies reconcile
correctly — and arithmetic precision covers the full accepted number
range, so `1e9000 + 1e-9000` does not round back to `1e9000`. A
non-zero global `tip` requires an explicit `tip_category`; it is never
silently assumed to be `"other"`. Plugin names must match
`[A-Za-z0-9_]+` in full (a trailing newline is invalid, exit `3`); a
bill JSON can never point at an arbitrary `.py` file.

## Writing a plugin

Drop `plugins/<name>.py` next to `bill_check.py` (or in
`$BILL_CHECK_PLUGIN_DIR`):

```python
NAME = "my_plugin"
def run(bill, context, config):
    """Return (lines, errors, exit_code).
    context: {currency, total, items_sum, diff, aligned, category_totals,
              items, global_tip}
    (Decimal values). Non-empty errors => FAIL; exit_code e.g. 2 = ask user.
    """
    return ["hello"], [], None
```

## Built-in plugin: ihg_voucher

IHG milestone F&B vouchers. Config: `dining_category` (default `dining`,
tips included), `voucher_value_local` or `ambassador.usd_rate` (local per
1 USD) to value the US$20 voucher, optional `payable` / `expected_vouchers`
cross-checks, and `ambassador: {intercontinental, credit_shown}` — an
InterContinental bill with no ambassador credit shown deducts the
US$20-equivalent credit from dining first (with a reminder to have the
hotel apply it). Rounding: fraction <0.5 down, 0.5–0.8 ask the user
(exit 2), >0.8 up — decided on the exact ratio, which is also what is
printed (`5.49996` never displays as `5.5000`). Voucher value and
exchange rate must be positive; a `dining_category` that is not on the
bill is an error, never silently 0, and categories differing from it
only by case/whitespace (`dining` + `Dining`) are an error rather than
a partial count. Unknown config keys (e.g. a misspelled `payble`) are
errors, never silently ignored, and the `payable` cross-check is exact
with no rounding to cents. Rounding up can make the deduction exceed
the dining total — that is
not capped (no rule decided), but the deduction amount is always
printed and the excess is called out.

## Tests

```sh
python3 tests/test_bill_check.py
```

Includes the Chantilly 2026-12-31 case (total 597.80, payable 493.10,
6 vouchers × 17.45 = 104.70).

MIT licensed.
