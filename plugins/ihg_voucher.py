"""IHG milestone F&B voucher plugin for bill-check.

Config (bill.json -> plugin_config.ihg_voucher):
{
  "dining_category": "dining",       // category counted as dining (incl. tips)
  "payable": 493.10,                 // optional cross-check after vouchers
  "expected_vouchers": 6,            // optional cross-check
  "voucher_value_local": 17.45,      // optional override of US$20-equivalent
  "ambassador": {
    "intercontinental": true,
    "credit_shown": false,           // ambassador credit already on bill?
    "usd_rate": 0.8725               // local currency per 1 USD
  }
}

Rule: InterContinental bill with no ambassador credit shown -> deduct the
US$20-equivalent ambassador credit from the dining total first (remind the
user to have the hotel apply it). Dining incl. tips / US$20-equivalent;
fraction <0.5 down, 0.5-0.8 user choice (exit 2), >0.8 up.

Voucher value and exchange rate must be positive numbers; a dining
category that does not exist on the bill is an error, never silently 0.
Rounding up can make the deduction exceed the dining total: that is not
capped (rule undecided) but the deduction amount is always printed.
"""
import math
from decimal import Decimal, ROUND_HALF_UP, localcontext

NAME = "ihg_voucher"
CENT = Decimal("0.01")
VOUCHER_USD = Decimal("20")


def _number(value, field, errors, positive=False):
    """Strict config number -> Decimal, or None with an error appended."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        errors.append(f"{field} is not a number: {value!r}")
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            errors.append(f"{field} is not a finite number: {value!r}")
            return None
        dec = Decimal(str(value))
    else:
        dec = value if isinstance(value, Decimal) else Decimal(value)
        if not dec.is_finite():
            errors.append(f"{field} is not a finite number: {value!r}")
            return None
        if dec and (dec.adjusted() > 9000 or dec.as_tuple().exponent < -9000):
            errors.append(f"{field} is out of range: {value!r}")
            return None
    if positive and dec <= 0:
        errors.append(f"{field} must be > 0: {value!r}")
        return None
    return dec


def money(x):
    with localcontext() as ctx:
        ctx.prec = max(50, (x.adjusted() + 10) if x else 50)
        return x.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x):
    if x == 0:
        return "0.00"
    with localcontext() as ctx:
        ctx.prec = max(50, len(x.as_tuple().digits) + 10)
        s = format(x.normalize(), "f")
    if "." not in s:
        return s + ".00"
    whole, frac = s.split(".")
    return whole + "." + frac.ljust(2, "0")


def esc(s):
    return s if isinstance(s, str) and s.isprintable() else repr(s)


def run(bill, context, config):
    with localcontext() as ctx:
        ctx.prec = 10050
        return _run(bill, context, config)


def _run(bill, context, config):
    lines, errors = [], []
    cur = esc(context["currency"])
    cat = config.get("dining_category", "dining")
    if not isinstance(cat, str):
        return lines, [f"dining_category is not a string: {cat!r}"], None
    if cat not in context["category_totals"]:
        present = ", ".join(sorted(esc(c) for c in context["category_totals"]))
        return lines, [f"dining_category {cat!r} not on this bill "
                       f"(categories present: {present}) -- check for a "
                       f"case/spelling mismatch, refusing to assume 0"], None
    dining = context["category_totals"][cat]

    amb = config.get("ambassador") or {}
    if not isinstance(amb, dict):
        return lines, [f"ambassador config is not an object: {amb!r}"], None
    for flag in ("intercontinental", "credit_shown"):
        if flag in amb and not isinstance(amb[flag], bool):
            errors.append(f"ambassador.{flag} is not a boolean: {amb[flag]!r}")
    rate = None
    if amb.get("usd_rate") is not None:
        rate = _number(amb["usd_rate"], "ambassador.usd_rate", errors,
                       positive=True)
    voucher_local = None
    if config.get("voucher_value_local") is not None:
        voucher_local = _number(config["voucher_value_local"],
                                "voucher_value_local", errors, positive=True)
    elif rate is not None:
        voucher_local = VOUCHER_USD * rate
    payable = None
    if config.get("payable") is not None:
        payable = _number(config["payable"], "payable", errors)
    expected_vouchers = None
    if config.get("expected_vouchers") is not None:
        ev = config["expected_vouchers"]
        if isinstance(ev, bool) or not isinstance(ev, (int, float, Decimal)) \
                or not (ev == ev and abs(ev) != float("inf")) \
                or ev != int(ev) or ev < 0:
            errors.append(f"expected_vouchers is not a non-negative "
                          f"integer: {ev!r}")
        else:
            expected_vouchers = int(ev)
    if errors:
        return lines, errors, None

    lines.append(f"Dining ({esc(cat)}, incl. tips): {fmt(dining)} {cur}")
    if voucher_local is None:
        if dining > 0:
            errors.append("no voucher value (give usd_rate or voucher_value_local)")
        return lines, errors, None

    credit = Decimal("0")
    if amb.get("intercontinental") and not amb.get("credit_shown"):
        credit = voucher_local  # ambassador credit is also US$20-equivalent
        lines.append(f"Ambassador credit not on bill: deduct {fmt(credit)} {cur} "
                     f"first -- remind user to have the hotel apply it.")
    dining_after = dining - credit
    if credit:
        lines.append(f"Dining after credit: {fmt(dining_after)} {cur}")
    lines.append(f"Voucher value: {fmt(voucher_local)} {cur} (US$20-equivalent)")

    if dining_after <= 0:
        vouchers, choice = 0, None
    else:
        ratio = dining_after / voucher_local
        lines.append(f"Ratio: {fmt(dining_after)} / {fmt(voucher_local)} = {ratio:.4f}")
        whole, frac = int(ratio), ratio - int(ratio)
        if frac < Decimal("0.5"):
            vouchers, choice = whole, None
        elif frac > Decimal("0.8"):
            vouchers, choice = whole + 1, None
        else:
            vouchers, choice = None, (whole, whole + 1)

    if choice:
        lines.append(f"CHOICE NEEDED: fraction in 0.5-0.8 band -- use {choice[0]} "
                     f"vouchers (deduction {fmt(choice[0] * voucher_local)} {cur}) "
                     f"or {choice[1]} vouchers (deduction "
                     f"{fmt(choice[1] * voucher_local)} {cur}), ask user.")
        return lines, errors, 2
    deduction = vouchers * voucher_local
    lines.append(f"Vouchers to use: {vouchers} "
                 f"(deduction {fmt(deduction)} {cur})")
    if deduction > dining_after:
        lines.append(f"Note: deduction {fmt(deduction)} {cur} exceeds dining "
                     f"after credit {fmt(dining_after)} {cur} by "
                     f"{fmt(deduction - dining_after)} {cur} -- not capped "
                     f"(no rule decided); confirm with user/hotel.")
    if expected_vouchers is not None and expected_vouchers != vouchers:
        errors.append(f"computed vouchers {vouchers} != expected {expected_vouchers}")
    if payable is not None:
        expected = money(context["total"] - deduction)
        lines.append(f"Payable check: computed {fmt(expected)} {cur}, "
                     f"bill {fmt(money(payable))} {cur}")
        if expected != money(payable):
            errors.append(f"payable mismatch: total - {vouchers} vouchers = "
                          f"{fmt(expected)}, bill says {fmt(money(payable))}")
    return lines, errors, None
