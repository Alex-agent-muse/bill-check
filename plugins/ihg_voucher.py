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
Categories differing from the dining category only by case/whitespace
(e.g. "dining" and "Dining" on one bill) are an error too -- counting
only the exact-spelling part would silently undercount vouchers.
Unknown config keys are errors, never silently ignored: a misspelled
"payble" must not skip the payable cross-check and still PASS.
The payable cross-check is exact (no rounding to cents), like the core.
Rounding up can make the deduction exceed the dining total: that is not
capped (rule undecided) but the deduction amount is always printed.
"""
import math
from decimal import Decimal, localcontext
from fractions import Fraction

NAME = "ihg_voucher"
VOUCHER_USD = Decimal("20")
KNOWN_CONFIG_KEYS = {"dining_category", "payable", "expected_vouchers",
                     "voucher_value_local", "ambassador"}
KNOWN_AMBASSADOR_KEYS = {"intercontinental", "credit_shown", "usd_rate"}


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


def _unknown_key_errors(config, known, prefix=""):
    return [f"unknown config key {prefix + str(k)!r} (known: "
            f"{', '.join(sorted(known))}) -- check spelling, "
            f"refusing to ignore it"
            for k in config if k not in known]


def _ratio_display(ratio):
    """Exact ratio for display; never a rounded decimal that appears to
    cross a rounding-band threshold (5.49996 must not print as 5.5000
    while rounding down). Terminating decimals print exactly; others
    print the exact fraction with an approximation."""
    den, twos, fives = ratio.denominator, 0, 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den == 1:
        digits = max(twos, fives)
        with localcontext() as ctx:
            ctx.prec = len(str(abs(ratio.numerator))) + digits + 10
            return fmt(Decimal(ratio.numerator) / Decimal(ratio.denominator))
    with localcontext() as ctx:
        ctx.prec = 30
        approx = Decimal(ratio.numerator) / Decimal(ratio.denominator)
    return f"{ratio} (approx {approx:.6f})"


def run(bill, context, config):
    # Same span argument as the core: exact arithmetic over the accepted
    # number range can need 18001 significant digits.
    with localcontext() as ctx:
        ctx.prec = 20050
        return _run(bill, context, config)


def _run(bill, context, config):
    lines, errors = [], []
    cur = esc(context["currency"])
    if not isinstance(config, dict):
        return lines, [f"config is not an object: {config!r}"], None
    errors.extend(_unknown_key_errors(config, KNOWN_CONFIG_KEYS))
    cat = config.get("dining_category", "dining")
    if not isinstance(cat, str):
        errors.append(f"dining_category is not a string: {cat!r}")
        return lines, errors, None
    variants = sorted(c for c in context["category_totals"]
                      if c != cat
                      and c.strip().casefold() == cat.strip().casefold())
    if variants:
        errors.append(f"categories {variants!r} differ from dining_category "
                      f"{cat!r} only by case/whitespace -- unify the "
                      f"spelling, refusing to count only part of dining")
    if cat not in context["category_totals"]:
        present = ", ".join(sorted(esc(c) for c in context["category_totals"]))
        errors.append(f"dining_category {cat!r} not on this bill "
                      f"(categories present: {present}) -- check for a "
                      f"case/spelling mismatch, refusing to assume 0")
        return lines, errors, None
    dining = context["category_totals"][cat]

    amb = config.get("ambassador") or {}
    if not isinstance(amb, dict):
        errors.append(f"ambassador config is not an object: {amb!r}")
        return lines, errors, None
    errors.extend(_unknown_key_errors(amb, KNOWN_AMBASSADOR_KEYS,
                                      prefix="ambassador."))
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
        # Exact rational band decision: a rounded Decimal ratio could
        # cross the 0.5/0.8 thresholds, and its rounded display did
        # (5.49996 printed as 5.5000 while rounding down).
        ratio = Fraction(dining_after) / Fraction(voucher_local)
        lines.append(f"Ratio: {fmt(dining_after)} / {fmt(voucher_local)} "
                     f"= {_ratio_display(ratio)}")
        whole = ratio.numerator // ratio.denominator
        frac = ratio - whole
        if frac < Fraction(1, 2):
            vouchers, choice = whole, None
        elif frac > Fraction(4, 5):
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
        # Exact, like the core alignment: rounding to cents here let a
        # 3-decimal-currency payable off by 0.004 PASS.
        expected = context["total"] - deduction
        lines.append(f"Payable check: computed {fmt(expected)} {cur}, "
                     f"bill {fmt(payable)} {cur}")
        if expected != payable:
            errors.append(f"payable mismatch: total - {vouchers} vouchers = "
                          f"{fmt(expected)}, bill says {fmt(payable)}")
    return lines, errors, None
