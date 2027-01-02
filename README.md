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
  "categories": ["dining", "other"],
  "plugins": ["ihg_voucher"],
  "plugin_config": {
    "ihg_voucher": {"payable": 493.10, "expected_vouchers": 6,
                    "voucher_value_local": 17.45}
  },
  "note": "optional free-text remark, ignored by checks"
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
range, so `1e9000 + 1e-9000` does not round back to `1e9000` (extreme
magnitudes print in exact scientific notation, e.g. `1E+9000`). A
non-zero global `tip` requires an explicit `tip_category`; it is never
silently assumed to be `"other"`. Plugin names must match
`[A-Za-z0-9_]+` in full (a trailing newline is invalid, exit `3`); a
bill JSON can never point at an arbitrary `.py` file.

Unknown keys are input errors (exit `3`) everywhere — top level, inside
items, and in plugin config — with a "did you mean" hint where one is
close: a misspelled `plugin` must not skip the plugin and PASS, and a
misspelled `catagory` must not silently file an item under `other`.
The one deliberate exception is `note`: a free-text string remark is
allowed at the top level and inside items, ignored by every check
(a non-string `note` is still an error). Duplicate JSON keys anywhere
are an input error too — a second `plugins` key must not silently
replace the first and skip the plugin. A `null` value inside
`plugin_config` is an input error (omit the key instead): `payable:
null` must not silently skip the payable cross-check.
`plugin_config` entries must belong to a requested plugin; config for
a plugin that is not run is refused, not ignored.

Categories: any custom category (`spa`, `service_charge`, …) is
allowed by default, including a tip-only category with no items in
it. The restriction is near-miss spellings: a `tip_category` that is
not a category on the bill but is within edit distance 1 of one
(distance 2 for longer names, distance 3 with a shared 3-letter
prefix — `dinning`/`dinnig`/`dinner` beside `dining`, a
case/whitespace variant, a plural/stem variant like `dinners`, or a
prefix/token variant like `dining_tip`, `dining room` or
`tip_dining`) is an error, and so are two item categories
that are near-miss spellings of each other, because they would split
one intended total and silently undercount whatever reads it. The
thorough form is declaring a whitelist, `"categories": ["dining",
"other"]`: every item category and the `tip_category` must then be
in the list (exit `3` otherwise, with a "did you mean" hint), and
categories explicitly declared as distinct — both `dining` and
`dinner` in the list — are trusted as distinct and exempt from the
near-miss check. Boundary: the whitelist is only as good as the
declaration; a typo repeated in both the whitelist and an item still
passes, so declare the smallest set that fits the bill. Without a
whitelist the near-miss check is a heuristic: distinct pairs like
`lounge`/`lunch` pass, but a genuinely distinct category that close
to an existing one (e.g. `diving` beside `dining`) must be renamed
or declared — for a money tool, a loud rename beats a silent
undercount.

## Writing a plugin

Drop `plugins/<name>.py` next to `bill_check.py` (or in
`$BILL_CHECK_PLUGIN_DIR`):

```python
NAME = "my_plugin"
def run(bill, context, config):
    """Return (lines, errors, exit_code).
    context: {currency, total, items_sum, diff, aligned, category_totals,
              items, global_tip, declared_categories}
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
printed (`5.49996` never displays as `5.5000`). Non-terminating ratios
print the exact fraction plus an approximation **truncated down**,
never rounded, and labelled as such (`approx 5.499999, truncated down;
exact value > shown`), so the approximation can never appear to cross
a 0.5/0.8 threshold it does not cross. Voucher value and
exchange rate must be positive; a `dining_category` that is not on the
bill is an error, never silently 0, and categories differing from it
only by case/whitespace (`dining` + `Dining`) or by a near-miss
spelling (`dining` + `dinning`) are an error rather than
a partial count. Unknown config keys (e.g. a misspelled `payble`) are
errors, never silently ignored; a `null` config value (`payable`,
`expected_vouchers`, `voucher_value_local`, `ambassador`,
`ambassador.usd_rate`) is an error, never read as "not configured"
(omit the key instead), and a non-object `ambassador` (`[]`, `0`,
`""`) is an error, never treated as unconfigured. The `payable`
cross-check is exact
with no rounding to cents. A dining/voucher ratio of `1E+4000` or more
(e.g. dining `1e9000`) is a friendly FAIL (exit `1`) explaining that
an exact voucher count cannot be reported at that magnitude — check
for an exponent/transcription error — never a crash or traceback; the
core still reconciles such amounts exactly on its own. Rounding up can make the deduction exceed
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
