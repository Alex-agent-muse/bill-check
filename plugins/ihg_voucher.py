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
"""
from decimal import Decimal, ROUND_HALF_UP

NAME = "ihg_voucher"
CENT = Decimal("0.01")
VOUCHER_USD = Decimal("20")


def D(x):
    return Decimal(str(x))


def money(x):
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def run(bill, context, config):
    lines, errors = [], []
    cur = context["currency"]
    cat = config.get("dining_category", "dining")
    dining = context["category_totals"].get(cat, Decimal("0"))
    amb = config.get("ambassador") or {}
    rate = D(amb["usd_rate"]) if amb.get("usd_rate") else None
    voucher_local = (D(config["voucher_value_local"])
                     if config.get("voucher_value_local") else
                     (VOUCHER_USD * rate if rate else None))
    lines.append(f"Dining ({cat}, incl. tips): {money(dining)} {cur}")
    if not voucher_local:
        if dining > 0:
            errors.append("no voucher value (give usd_rate or voucher_value_local)")
        return lines, errors, None

    credit = Decimal("0")
    if amb.get("intercontinental") and not amb.get("credit_shown"):
        credit = voucher_local  # ambassador credit is also US$20-equivalent
        lines.append(f"Ambassador credit not on bill: deduct {money(credit)} {cur} "
                     f"first -- remind user to have the hotel apply it.")
    dining_after = dining - credit
    if credit:
        lines.append(f"Dining after credit: {money(dining_after)} {cur}")
    lines.append(f"Voucher value: {money(voucher_local)} {cur} (US$20-equivalent)")

    if dining_after <= 0:
        vouchers, choice = 0, None
    else:
        ratio = dining_after / voucher_local
        lines.append(f"Ratio: {money(dining_after)} / {money(voucher_local)} = {ratio:.4f}")
        whole, frac = int(ratio), ratio - int(ratio)
        if frac < Decimal("0.5"):
            vouchers, choice = whole, None
        elif frac > Decimal("0.8"):
            vouchers, choice = whole + 1, None
        else:
            vouchers, choice = None, (whole, whole + 1)

    if choice:
        lines.append(f"CHOICE NEEDED: fraction in 0.5-0.8 band -- use {choice[0]} "
                     f"or {choice[1]} vouchers, ask user.")
        return lines, errors, 2
    lines.append(f"Vouchers to use: {vouchers} "
                 f"(deduction {money(vouchers * voucher_local)} {cur})")
    if config.get("expected_vouchers") is not None and int(config["expected_vouchers"]) != vouchers:
        errors.append(f"computed vouchers {vouchers} != expected {config['expected_vouchers']}")
    if config.get("payable") is not None:
        expected = money(context["total"] - vouchers * voucher_local)
        lines.append(f"Payable check: computed {expected} {cur}, "
                     f"bill {money(D(config['payable']))} {cur}")
        if expected != money(D(config["payable"])):
            errors.append(f"payable mismatch: total - {vouchers} vouchers = {expected}, "
                          f"bill says {money(D(config['payable']))}")
    return lines, errors, None
