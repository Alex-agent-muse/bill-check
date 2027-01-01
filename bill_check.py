#!/usr/bin/env python3
"""bill-check: itemised bill reconciliation + IHG milestone F&B voucher calculator.

The model only transcribes the bill into JSON; all arithmetic and the
alignment check happen here. If the itemised sum does not match the bill
total, the tool FAILs with a non-zero exit code and must not be reported
as reconciled.

Usage:
  bill-check check bill.json

bill.json:
{
  "currency": "EUR",
  "total": 597.80,               // bill total as printed
  "payable": 493.10,             // optional: amount due after vouchers
  "tip": 0,                      // optional global tip (counts as dining)
  "items": [
    {"name": "Room", "amount": 419.55, "category": "other"},
    {"name": "Dinner", "amount": 178.25, "category": "dining", "tip": 0}
  ],
  "ambassador": {                // optional
    "intercontinental": true,
    "credit_shown": false,       // ambassador credit already on the bill?
    "usd_rate": 0.8725           // local currency per 1 USD
  },
  "voucher_value_local": 17.45,  // optional override (else 20 * usd_rate)
  "expected_vouchers": 6         // optional cross-check
}

Voucher rule (fixed): InterContinental bill with no ambassador credit shown
-> deduct the US$20-equivalent ambassador credit from the dining total first
(and remind the user to have the hotel apply it). Dining total including
tips / US$20-equivalent per voucher; fractional part < 0.5 rounds down,
0.5-0.8 asks the user to choose, > 0.8 rounds up.
"""
import json
import sys
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
VOUCHER_USD = Decimal("20")
AMBASSADOR_USD = Decimal("20")


def D(x):
    return Decimal(str(x))


def money(x):
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def check(bill):
    errors = []
    items = bill.get("items")
    if not isinstance(items, list) or not items:
        return None, ["items must be a non-empty list"]
    if "total" not in bill:
        return None, ["total is required"]
    total = D(bill["total"])
    currency = bill.get("currency", "")

    lines = []
    items_sum = Decimal("0")
    dining = Decimal("0")
    other = Decimal("0")
    for i, it in enumerate(items):
        if not isinstance(it, dict) or "name" not in it or "amount" not in it:
            errors.append(f"items[{i}] needs name and amount")
            continue
        amt = D(it["amount"])
        tip = D(it.get("tip", 0))
        cat = it.get("category", "other")
        if cat not in ("dining", "other"):
            errors.append(f"items[{i}] category must be dining|other, got {cat!r}")
            continue
        items_sum += amt + tip
        if cat == "dining":
            dining += amt + tip
        else:
            other += amt + tip
        lines.append((it["name"], cat, amt, tip))
    global_tip = D(bill.get("tip", 0))
    items_sum += global_tip
    dining += global_tip
    if errors:
        return None, errors

    diff = money(items_sum - total)
    aligned = diff == 0
    if not aligned:
        errors.append(
            f"itemised sum {money(items_sum)} != bill total {money(total)} "
            f"(diff {diff:+}) -- DO NOT report as reconciled")

    amb = bill.get("ambassador") or {}
    rate = D(amb["usd_rate"]) if amb.get("usd_rate") else None
    voucher_local = (D(bill["voucher_value_local"])
                     if bill.get("voucher_value_local") else
                     (VOUCHER_USD * rate if rate else None))
    credit_local = Decimal("0")
    remind_ambassador = False
    if amb.get("intercontinental") and not amb.get("credit_shown"):
        if rate is None and not bill.get("voucher_value_local"):
            errors.append("ambassador credit applies but no usd_rate / "
                          "voucher_value_local given to value US$20")
        else:
            credit_local = voucher_local  # both are US$20-equivalent
            remind_ambassador = True

    dining_after = dining - credit_local
    vouchers = None
    choice = None
    ratio = None
    if voucher_local:
        if dining_after <= 0:
            vouchers = 0
            ratio = Decimal("0")
        else:
            ratio = dining_after / voucher_local
            whole = int(ratio)
            frac = ratio - whole
            if frac < Decimal("0.5"):
                vouchers = whole
            elif frac > Decimal("0.8"):
                vouchers = whole + 1
            else:
                choice = (whole, whole + 1)
                vouchers = None
    elif dining > 0:
        errors.append("dining total present but no voucher value "
                      "(give usd_rate or voucher_value_local)")

    if bill.get("expected_vouchers") is not None and vouchers is not None:
        if int(bill["expected_vouchers"]) != vouchers:
            errors.append(f"computed vouchers {vouchers} != expected "
                          f"{bill['expected_vouchers']}")

    payable_check = None
    if bill.get("payable") is not None and vouchers is not None and voucher_local:
        expected_payable = money(total - vouchers * voucher_local)
        payable_check = (expected_payable, D(bill["payable"]))
        if expected_payable != money(D(bill["payable"])):
            errors.append(f"payable mismatch: total - {vouchers} vouchers = "
                          f"{expected_payable}, bill says {money(D(bill['payable']))}")

    result = {
        "currency": currency, "lines": lines, "global_tip": global_tip,
        "items_sum": money(items_sum), "total": money(total), "diff": diff,
        "aligned": aligned, "dining": money(dining), "other": money(other),
        "credit_local": money(credit_local), "remind_ambassador": remind_ambassador,
        "dining_after": money(dining_after),
        "voucher_local": money(voucher_local) if voucher_local else None,
        "ratio": ratio, "vouchers": vouchers, "choice": choice,
        "payable_check": payable_check,
    }
    return result, errors


def main(argv):
    if len(argv) != 3 or argv[1] != "check":
        print(__doc__)
        return 3
    try:
        with open(argv[2], encoding="utf-8") as f:
            bill = json.load(f)
    except Exception as e:
        print(f"FAIL: cannot read bill JSON: {e}")
        return 3
    r, errors = check(bill)
    if r is None:
        for e in errors:
            print(f"FAIL: {e}")
        return 1
    cur = r["currency"]
    print("Items:")
    for name, cat, amt, tip in r["lines"]:
        extra = f" + tip {money(tip)}" if tip else ""
        print(f"  [{cat}] {name}: {money(amt)}{extra} {cur}")
    if r["global_tip"]:
        print(f"  [dining] tip: {money(r['global_tip'])} {cur}")
    print(f"Itemised sum: {r['items_sum']} {cur}")
    print(f"Bill total:   {r['total']} {cur}  diff {r['diff']:+}")
    print(f"Dining (incl. tips): {r['dining']} {cur}; other: {r['other']} {cur}")
    if r["remind_ambassador"]:
        print(f"Ambassador credit not on bill: deduct US$20-equivalent "
              f"{r['credit_local']} {cur} first -- remind user to have the "
              f"hotel apply it.")
        print(f"Dining after credit: {r['dining_after']} {cur}")
    if r["voucher_local"]:
        print(f"Voucher value: {r['voucher_local']} {cur} (US$20-equivalent)")
        if r["ratio"] is not None:
            print(f"Ratio: {r['dining_after']} / {r['voucher_local']} = "
                  f"{r['ratio']:.4f}")
        if r["choice"]:
            print(f"CHOICE NEEDED: fraction in 0.5-0.8 band -- use "
                  f"{r['choice'][0]} or {r['choice'][1]} vouchers, ask user.")
        else:
            print(f"Vouchers to use: {r['vouchers']} "
                  f"(deduction {money(r['vouchers'] * r['voucher_local'])} {cur})")
    if r["payable_check"]:
        print(f"Payable check: computed {r['payable_check'][0]} {cur}, "
              f"bill {money(r['payable_check'][1])} {cur}")
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        return 1
    if r["choice"]:
        return 2
    print("PASS: reconciled.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
