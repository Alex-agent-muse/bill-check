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
(e.g. "dining" and "Dining" on one bill) are an error too, as are
near-miss spellings of it (e.g. "dinning" beside "dining") -- counting
only the exact-spelling part would silently undercount vouchers. A
genuinely distinct category that close to the dining category must be
renamed; distinct custom categories far from it are unaffected.
Unknown config keys are errors, never silently ignored: a misspelled
"payble" must not skip the payable cross-check and still PASS. A null
config value ("payable": null, likewise expected_vouchers,
voucher_value_local, ambassador, ambassador.usd_rate) is an error,
never read as "not configured" -- omit the key instead; the core
also rejects nulls in plugin_config as an input error (exit 3). An
"ambassador" that is not an object ([], 0, "") is an error, never
treated as unconfigured. Categories explicitly declared distinct in
the bill's "categories" whitelist are exempt from the near-miss
check: declaring both "dining" and "dinner" trusts them as distinct.
Non-terminating ratios print the exact fraction plus an approximation
truncated down (never rounded), labelled as such, so the approximation
can never appear to cross a 0.5/0.8 band threshold it does not cross.
A dining/voucher ratio of 1E+4000 or more is a friendly error, not a
crash: an exact voucher count that large cannot even be printed
(Python's integer-to-string limit), and is almost certainly an
exponent/transcription error.
The payable cross-check is exact (no rounding to cents), like the core.
Rounding up can make the deduction exceed the dining total: that is not
capped (rule undecided) but the deduction amount is always printed.
"""
import difflib
import math
import re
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
    """Exact decimal; extreme magnitudes in exact scientific notation
    (1E+9000) instead of expanding to thousands of digits."""
    if x == 0:
        return "0.00"
    with localcontext() as ctx:
        ctx.prec = max(50, len(x.as_tuple().digits) + 10)
        if x.adjusted() > 50 or x.adjusted() < -50:
            return format(x.normalize(), "E")
        s = format(x.normalize(), "f")
    if "." not in s:
        return s + ".00"
    whole, frac = s.split(".")
    return whole + "." + frac.ljust(2, "0")


def esc(s):
    return s if isinstance(s, str) and s.isprintable() else repr(s)


def _unknown_key_errors(config, known, prefix=""):
    errors = []
    for k in config:
        if k in known:
            continue
        hint = ""
        if isinstance(k, str):
            close = difflib.get_close_matches(k, sorted(known), n=1,
                                              cutoff=0.6)
            if close:
                hint = f" -- did you mean {prefix + close[0]!r}?"
        errors.append(f"unknown config key {prefix + str(k)!r} (known: "
                      f"{', '.join(sorted(known))}){hint} "
                      f"refusing to ignore it")
    return errors


def _edit_distance(a, b, cap=2):
    """Levenshtein distance, early-capped above `cap` (returns cap+1).
    Duplicated from the core: plugins stay low-coupling."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def _category_stem(name):
    """Crude plural stem: dinners->dinner, dishes->dish,
    categories->category. Only used to compare category names for
    similarity, never to rename or merge them."""
    if len(name) > 4 and name.endswith("ies"):
        return name[:-3] + "y"
    if len(name) > 5 and name.endswith(("ches", "shes", "sses",
                                       "xes", "zes")):
        return name[:-2]
    if len(name) > 4 and name.endswith("s") and not name.endswith("ss"):
        return name[:-1]
    return name


def _similar_category(a, b):
    """True if a looks like a variant of b rather than a distinct
    category (K1: edit distance alone missed "dining_tip" beside
    "dining", distance >= 4, which split the total and undercounted
    vouchers while PASSing). Similar means any of:
    - equal ignoring case/whitespace, or equal plural stems
      ("dinners"/"dinner");
    - edit distance 1, distance 2 for longer names ("dinnig"), or
      distance 3 with a shared 3-letter prefix ("dinner"/"dining";
      the prefix requirement keeps "lounge"/"lunch" allowed);
    - one name is a prefix of the other, separators ignored
      ("dining"/"dining_tip", "dining"/"dining room",
      "dining"/"diningroom"), or one name appears as a whole
      separator-delimited token inside the other ("dining"/
      "tip_dining"). The shorter name needs >= 4 characters so
      short distinct names ("tea"/"teahouse", "bar"/"car") stay
      allowed.
    Distinct custom categories far from every existing one ("spa",
    "service_charge") are not similar and stay allowed; a genuinely
    distinct category this close to another must be renamed, or both
    declared in "categories" as explicitly distinct (caller exempts
    declared pairs) -- silently splitting a category total
    undercounts money, the worse failure for this tool.
    KEEP IN SYNC: duplicated in core bill_check.py and
    plugins/ihg_voucher.py (plugins stay low-coupling, no import of
    the core); change both together."""
    na, nb = a.strip().casefold(), b.strip().casefold()
    if na == nb:
        return True
    if not na or not nb:
        return False
    # Plural/stem variants, compared on stems as well as raw names
    # ("dinners" vs "dining": stems "dinner"/"dining" hit the
    # distance-3/shared-prefix rule below).
    sa, sb = _category_stem(na), _category_stem(nb)
    if sa == sb and len(sa) >= 3:
        return True
    # Prefix / token containment, separators ignored.
    ca = re.sub(r"[\s_\-]+", "", na)
    cb = re.sub(r"[\s_\-]+", "", nb)
    short, long_ = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    if len(short) >= 4 and long_.startswith(short):
        return True
    tokens_a = [t for t in re.split(r"[\s_\-]+", na) if t]
    tokens_b = [t for t in re.split(r"[\s_\-]+", nb) if t]
    if len(tokens_a) == 1 and len(tokens_a[0]) >= 4 \
            and tokens_a[0] in tokens_b:
        return True
    if len(tokens_b) == 1 and len(tokens_b[0]) >= 4 \
            and tokens_b[0] in tokens_a:
        return True
    if min(len(na), len(nb)) < 4 and na[0] != nb[0]:
        return False  # short distinct names: "tea" vs "sea", "bar"/"car"
    for x, y in ((na, nb), (sa, sb)):
        dist = _edit_distance(x, y, cap=3)
        if dist <= 1 or (dist == 2 and max(len(x), len(y)) >= 6):
            return True
        if dist == 3 and max(len(x), len(y)) >= 6:
            prefix = 0
            for cx, cy in zip(x, y):
                if cx != cy:
                    break
                prefix += 1
            if prefix >= 3:
                return True
    return False

def _floor_log10(ratio):
    """floor(log10(ratio)) for a positive Fraction, exactly."""
    exp = int((ratio.numerator.bit_length()
               - ratio.denominator.bit_length()) * 0.30103)
    while ratio < Fraction(10) ** exp:
        exp -= 1
    while ratio >= Fraction(10) ** (exp + 1):
        exp += 1
    return exp


def _truncated_approx(ratio):
    """Approximation truncated DOWN (floor), never rounded: a ratio of
    5.49999999... shows 5.499999, never 5.500000, so the approximation
    cannot appear to cross a 0.5/0.8 band threshold it does not cross.
    Callers label it as truncated; the exact value is always >= shown
    (strictly greater for non-terminating ratios). Extreme magnitudes
    use truncated scientific notation with 6 significant digits."""
    if ratio and (abs(ratio) < Fraction(1, 1000000)
                  or abs(ratio) >= 10 ** 15):
        exp = _floor_log10(abs(ratio))
        scaled = ratio * Fraction(10) ** (5 - exp)
        floored = scaled.numerator // scaled.denominator
        sign = "-" if floored < 0 else ""
        digits = str(abs(floored)).rjust(6, "0")
        mantissa = digits[:-5] + "." + digits[-5:]
        return f"{sign}{mantissa}E{exp:+d}"
    scaled = (ratio.numerator * 1000000) // ratio.denominator
    sign = "-" if scaled < 0 else ""
    mag = abs(scaled)
    return f"{sign}{mag // 1000000}.{mag % 1000000:06d}"


def _ratio_display(ratio):
    """Exact ratio for display; never a rounded decimal that appears to
    cross a rounding-band threshold. Terminating decimals print
    exactly; others print the exact fraction with a truncated-down
    approximation. Fractions with huge numerator/denominator (which
    would hit Python's integer-to-string limit) print only the
    truncated approximation, labelled as such."""
    if max(ratio.numerator.bit_length(),
           ratio.denominator.bit_length()) > 512:
        return (f"approx {_truncated_approx(ratio)} (truncated down; "
                f"exact value >= shown; exact fraction omitted -- "
                f"numerator/denominator too large to print)")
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
    return (f"{ratio} (approx {_truncated_approx(ratio)}, truncated "
            f"down; exact value > shown)")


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
    if not cat.strip():
        errors.append(f"dining_category must not be blank: {cat!r}")
        return lines, errors, None
    variants = sorted(c for c in context["category_totals"]
                      if c != cat
                      and c.strip().casefold() == cat.strip().casefold())
    if variants:
        errors.append(f"categories {variants!r} differ from dining_category "
                      f"{cat!r} only by case/whitespace -- unify the "
                      f"spelling, refusing to count only part of dining")
    declared = context.get("declared_categories") or []
    similar = sorted(c for c in context["category_totals"]
                     if c != cat and c not in variants
                     and not (cat in declared and c in declared)
                     and _similar_category(c, cat))
    if cat not in context["category_totals"]:
        present = ", ".join(sorted(esc(c) for c in context["category_totals"]))
        hint = (f" category {similar!r} is similar to dining_category "
                f"-- check spelling;" if similar else "")
        errors.append(f"dining_category {cat!r} not on this bill "
                      f"(categories present: {present}) --{hint} check "
                      f"for a case/spelling mismatch, refusing to assume 0")
        return lines, errors, None
    if similar:
        # e.g. "dinning" beside "dining": counting only the exact
        # spelling would silently undercount vouchers.
        errors.append(f"categories {similar!r} are similar to "
                      f"dining_category {cat!r} (possible spelling "
                      f"variant) -- unify the spelling, rename the "
                      f"distinct category to something less similar, "
                      f"or declare both in categories; refusing to "
                      f"count only part of dining")
    dining = context["category_totals"][cat]

    # Present-but-null / present-but-wrong-type optional config is an
    # error, never "not configured": "payable": null used to skip the
    # payable cross-check and PASS, "ambassador": []/0/"" was read as
    # unconfigured via `or {}`. Omit the key to leave it unset.
    amb = config.get("ambassador", {})
    if not isinstance(amb, dict):
        errors.append(f"ambassador config is not an object: {amb!r} "
                      f"-- if it is null, omit the key instead of "
                      f"null/[]/0/\"\"")
        return lines, errors, None
    errors.extend(_unknown_key_errors(amb, KNOWN_AMBASSADOR_KEYS,
                                      prefix="ambassador."))
    for flag in ("intercontinental", "credit_shown"):
        if flag in amb and not isinstance(amb[flag], bool):
            errors.append(f"ambassador.{flag} is not a boolean: {amb[flag]!r}")
    rate = None
    if "usd_rate" in amb:
        if amb["usd_rate"] is None:
            errors.append("ambassador.usd_rate is null -- omit the key "
                          "instead of null, refusing to silently skip it")
        else:
            rate = _number(amb["usd_rate"], "ambassador.usd_rate", errors,
                           positive=True)
    voucher_local = None
    if "voucher_value_local" in config:
        if config["voucher_value_local"] is None:
            errors.append("voucher_value_local is null -- omit the key "
                          "instead of null, refusing to silently skip it")
        else:
            voucher_local = _number(config["voucher_value_local"],
                                    "voucher_value_local", errors,
                                    positive=True)
    elif rate is not None:
        voucher_local = VOUCHER_USD * rate
    payable = None
    if "payable" in config:
        if config["payable"] is None:
            errors.append("payable is null -- omit the key instead of "
                          "null, refusing to silently skip the payable "
                          "cross-check")
        else:
            payable = _number(config["payable"], "payable", errors)
    expected_vouchers = None
    if "expected_vouchers" in config:
        ev = config["expected_vouchers"]
        if ev is None:
            errors.append("expected_vouchers is null -- omit the key "
                          "instead of null, refusing to silently skip "
                          "the cross-check")
            ev = 0  # placeholder; errors already recorded
        # Integer check without int(ev) on a huge Decimal, and a
        # magnitude cap: printing a >4300-digit expected count would
        # hit Python's integer-to-string limit and crash the plugin.
        if isinstance(ev, bool) or not isinstance(ev, (int, float, Decimal)) \
                or (isinstance(ev, float) and not math.isfinite(ev)) \
                or (isinstance(ev, Decimal) and not ev.is_finite()) \
                or ev < 0 \
                or (isinstance(ev, float) and not ev.is_integer()) \
                or (isinstance(ev, Decimal)
                    and ev != ev.to_integral_value()):
            errors.append(f"expected_vouchers is not a non-negative "
                          f"integer: {ev!r}")
        elif (isinstance(ev, Decimal) and ev and ev.adjusted() > 4000) \
                or (isinstance(ev, int) and ev.bit_length() > 13288):
            errors.append("expected_vouchers is too large (over 1E+4000) "
                          "-- check for an exponent/transcription error")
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
        if ratio >= 10 ** 4000:
            # Friendly error instead of crashing on Python's 4300-digit
            # integer-to-string limit when printing the voucher count
            # (dining 1E+9000 did exactly that). The core still
            # reconciles such amounts exactly; only the voucher count
            # is unreportable at this magnitude.
            errors.append(
                f"dining/voucher ratio is too large to report an exact "
                f"voucher count (ratio >= 1E+4000; dining after credit "
                f"{fmt(dining_after)} {cur}, voucher value "
                f"{fmt(voucher_local)} {cur}) -- check for an "
                f"exponent/transcription error; refusing to compute "
                f"vouchers at this magnitude")
            return lines, errors, None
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
