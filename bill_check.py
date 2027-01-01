#!/usr/bin/env python3
"""bill-check: generic itemised bill reconciliation with plugins.

Core (this file) knows nothing about any loyalty programme. It only:
  1. sums the itemised entries (amount + tip),
  2. checks the sum aligns with the printed bill total,
  3. totals per category,
  4. runs any requested plugins and aggregates their verdicts.
Misalignment FAILs with a non-zero exit code -- never report such a bill
as reconciled, and never do bill arithmetic by impression.

Usage:
  bill-check check bill.json [--plugin NAME ...]

Exactly one bill path is accepted; extra paths or unknown options are a
usage error (exit 3), never silently ignored. Plugin names must match
[A-Za-z0-9_]+ -- a bill JSON can never point at an arbitrary .py file.

bill.json:
{
  "currency": "EUR",
  "total": 597.80,
  "tip": 0,                        // optional global tip
  "tip_category": "dining",        // required when tip is non-zero: the
                                   // category the global tip counts toward
                                   // (never silently assumed to be "other")
  "items": [
    {"name": "Room", "amount": 419.55, "category": "other"},
    {"name": "Dinner", "amount": 110.00, "category": "dining", "tip": 5}
  ],
  "plugins": ["ihg_voucher"],
  "plugin_config": {"ihg_voucher": { ... plugin-specific ... }}
}

All amounts are parsed as Decimal (never float) and must be JSON numbers:
strings, null, booleans, NaN and Infinity are input errors (exit 3).
Alignment is exact: the itemised sum must equal the total to the last
digit given (no rounding to cents, so 3-decimal currencies work too).

Plugin interface (low coupling): a plugin is a Python module in the
plugins/ directory next to this script (or $BILL_CHECK_PLUGIN_DIR) with:

  NAME = "ihg_voucher"
  def run(bill, context, config):
      '''Return (lines, errors, exit_code).
      lines: list[str] to print; errors: list[str] (non-empty => FAIL);
      exit_code: None, or e.g. 2 when a user choice is needed.
      context: {currency, total, items_sum, aligned, category_totals,
                items} with Decimal values.'''

Exit codes: 0 reconciled, 1 mismatch/FAIL (incl. plugin not found or
crashed), 2 a plugin needs a user choice, 3 usage/input/IO error.
"""
import importlib.util
import json
import math
import os
import re
import sys
from decimal import Decimal, ROUND_HALF_UP, localcontext

CENT = Decimal("0.01")
# Used with fullmatch() everywhere: a "$" anchor would let a trailing
# newline through ("ihg_voucher\n"), which then failed later as a
# misleading "plugin not found" instead of an invalid-name error.
PLUGIN_NAME_RE = re.compile(r"[A-Za-z0-9_]+")


def to_decimal(value, field, errors):
    """Strict number -> Decimal, or None with an error appended.

    Accepts int / float / Decimal (JSON numbers arrive as int or Decimal).
    Rejects bool, str, None, NaN and Infinity -- a transcribed bill with
    "1,234.50" or null must fail loudly, not be guessed at.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        errors.append(f"{field} is not a number: {value!r}")
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            errors.append(f"{field} is not a finite number: {value!r}")
            return None
        return Decimal(str(value))
    dec = value if isinstance(value, Decimal) else Decimal(value)
    if not dec.is_finite():
        errors.append(f"{field} is not a finite number: {value!r}")
        return None
    if dec and (dec.adjusted() > 9000 or dec.as_tuple().exponent < -9000):
        errors.append(f"{field} is out of range: {value!r}")
        return None
    return dec


def money(x):
    """Round to cents for display; safe for very large magnitudes."""
    with localcontext() as ctx:
        ctx.prec = max(50, (x.adjusted() + 10) if x else 50)
        return x.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(x):
    """Exact decimal for display: at least 2 decimals, never rounded."""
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
    """Escape control characters so a name cannot forge an output line."""
    return s if s.isprintable() else repr(s)


def reconcile(bill):
    """Generic core. Returns (context, errors).

    context is None on input-format errors (caller exits 3); on a plain
    misalignment context is returned with errors non-empty (exit 1).
    Arithmetic runs at high precision so huge amounts stay exact
    (Decimal's default 28 digits would round 1e400 + 1 back to 1e400).
    Accepted numbers span adjusted() <= 9000 down to exponent >= -9000,
    so an exact sum can need 18001 significant digits (1e9000 + 1e-9000);
    precision must exceed that span or the small term rounds away and a
    wrong total PASSes.
    """
    with localcontext() as ctx:
        ctx.prec = 20050
        return _reconcile(bill)


def _reconcile(bill):
    errors = []
    if not isinstance(bill, dict):
        return None, [f"bill must be a JSON object, got {type(bill).__name__}"]
    currency = bill.get("currency", "")
    if not isinstance(currency, str):
        errors.append(f"currency is not a string: {currency!r}")
    items = bill.get("items")
    if not isinstance(items, list) or not items:
        errors.append("items must be a non-empty list")
        items = []
    if "total" not in bill:
        errors.append("total is required")
        total = None
    else:
        total = to_decimal(bill["total"], "total", errors)
    lines = []
    items_sum = Decimal("0")
    category_totals = {}
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            errors.append(f"items[{i}] is not an object: {it!r}")
            continue
        name = it.get("name")
        if not isinstance(name, str):
            errors.append(f"items[{i}].name is not a string: {name!r}")
        cat = it.get("category", "other")
        if not isinstance(cat, str):
            errors.append(f"items[{i}].category is not a string: {cat!r}")
        if "amount" not in it:
            errors.append(f"items[{i}].amount is required")
            amt = None
        else:
            amt = to_decimal(it["amount"], f"items[{i}].amount", errors)
        tip = to_decimal(it.get("tip", 0), f"items[{i}].tip", errors)
        if amt is None or tip is None or not isinstance(name, str) \
                or not isinstance(cat, str):
            continue
        items_sum += amt + tip
        category_totals[cat] = category_totals.get(cat, Decimal("0")) + amt + tip
        lines.append((name, cat, amt, tip))
    global_tip = to_decimal(bill.get("tip", 0), "tip", errors)
    tip_category = bill.get("tip_category")
    if tip_category is not None and not isinstance(tip_category, str):
        errors.append(f"tip_category is not a string: {tip_category!r}")
    if global_tip:
        # A non-zero global tip must say which category it counts toward.
        # Defaulting to "other" silently undercounts e.g. dining vouchers.
        if tip_category is None:
            errors.append("tip_category is required when tip is non-zero "
                          "(refusing to assume 'other')")
        elif isinstance(tip_category, str) and not tip_category.strip():
            errors.append(f"tip_category must not be blank: {tip_category!r}")
    if errors:
        return None, errors
    if global_tip:
        items_sum += global_tip
        category_totals[tip_category] = \
            category_totals.get(tip_category, Decimal("0")) + global_tip
    diff = items_sum - total
    aligned = diff == 0
    if not aligned:
        errors.append(f"itemised sum {fmt(items_sum)} != bill total "
                      f"{fmt(total)} (diff {fmt(diff) if diff < 0 else '+' + fmt(diff)})"
                      f" -- DO NOT report as reconciled")
    context = {
        "currency": currency, "total": total,
        "items_sum": items_sum, "diff": diff, "aligned": aligned,
        "category_totals": category_totals,
        "items": lines, "global_tip": global_tip,
    }
    return context, errors


def load_plugin(name):
    """Load plugins/<name>.py. Raises ValueError on an invalid name so a
    bill JSON can never execute an arbitrary .py via path traversal."""
    if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid plugin name: {name!r} "
                         f"(only letters, digits and underscore allowed)")
    dirs = []
    if os.environ.get("BILL_CHECK_PLUGIN_DIR"):
        dirs.append(os.environ["BILL_CHECK_PLUGIN_DIR"])
    dirs.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "plugins"))
    for d in dirs:
        path = os.path.join(d, name + ".py")
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location(f"bill_check_plugin_{name}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def main(argv):
    if len(argv) < 2 or argv[1] != "check":
        print(__doc__)
        return 3
    plugin_names = []
    paths = []
    args = argv[2:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--plugin":
            if i + 1 >= len(args):
                print("FAIL: --plugin needs a plugin name")
                return 3
            plugin_names.append(args[i + 1])
            i += 2
        elif arg.startswith("-"):
            print(f"FAIL: unknown option: {arg!r}")
            return 3
        else:
            paths.append(arg)
            i += 1
    if len(paths) != 1:
        print(f"FAIL: expected exactly one bill JSON path, got {len(paths)}: "
              f"{paths!r}")
        return 3
    path = paths[0]
    for name in plugin_names:
        if not PLUGIN_NAME_RE.fullmatch(name):
            print(f"FAIL: invalid plugin name: {name!r} "
                  f"(only letters, digits and underscore allowed)")
            return 3
    try:
        with open(path, encoding="utf-8") as f:
            bill = json.load(f, parse_float=Decimal,
                             parse_constant=_reject_constant)
    except Exception as e:
        print(f"FAIL: cannot read bill JSON: {e}")
        return 3
    ctx, errors = reconcile(bill)
    if ctx is None:
        for e in errors:
            print(f"FAIL: {e}")
        return 3
    cur = esc(ctx["currency"])
    print("Items:")
    for name, cat, amt, tip in ctx["items"]:
        extra = f" + tip {fmt(tip)}" if tip else ""
        print(f"  [{esc(cat)}] {esc(name)}: {fmt(amt)}{extra} {cur}")
    if ctx["global_tip"]:
        print(f"  tip: {fmt(ctx['global_tip'])} {cur}")
    print(f"Itemised sum: {fmt(ctx['items_sum'])} {cur}")
    diff = ctx["diff"]
    print(f"Bill total:   {fmt(ctx['total'])} {cur}  "
          f"diff {fmt(diff) if diff < 0 else '+' + fmt(diff)}")
    for cat, tot in sorted(ctx["category_totals"].items()):
        print(f"Category {esc(cat)}: {fmt(tot)} {cur}")

    names = plugin_names or bill.get("plugins") or []
    if not isinstance(names, list) or \
            not all(isinstance(n, str) for n in names):
        print(f"FAIL: plugins must be a list of plugin names: {names!r}")
        return 3
    for name in names:
        if not PLUGIN_NAME_RE.fullmatch(name):
            print(f"FAIL: invalid plugin name: {name!r} "
                  f"(only letters, digits and underscore allowed)")
            return 3
    configs = bill.get("plugin_config") or {}
    if not isinstance(configs, dict) or \
            not all(isinstance(v, dict) for v in configs.values()):
        print("FAIL: plugin_config must be an object of per-plugin objects")
        return 3
    exit_code = 0
    for name in names:
        try:
            mod = load_plugin(name)
        except Exception as e:
            errors.append(f"plugin {name} failed to load: {e}")
            continue
        if mod is None:
            errors.append(f"plugin not found: {name}")
            continue
        try:
            lines, perrors, pcode = mod.run(bill, ctx, configs.get(name) or {})
        except Exception as e:
            errors.append(f"plugin {name} crashed: {e}")
            continue
        print(f"Plugin {name}:")
        for line in lines:
            print(f"  {line}")
        errors.extend(f"[{name}] {e}" for e in perrors)
        if pcode:
            exit_code = max(exit_code, pcode)
    if errors:
        for e in errors:
            print(f"FAIL: {e}")
        return 1
    if exit_code:
        return exit_code
    print("PASS: reconciled.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
