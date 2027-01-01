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

bill.json:
{
  "currency": "EUR",
  "total": 597.80,
  "tip": 0,                        // optional global tip
  "tip_category": "dining",        // category the global tip counts toward
  "items": [
    {"name": "Room", "amount": 419.55, "category": "other"},
    {"name": "Dinner", "amount": 110.00, "category": "dining", "tip": 5}
  ],
  "plugins": ["ihg_voucher"],
  "plugin_config": {"ihg_voucher": { ... plugin-specific ... }}
}

Plugin interface (low coupling): a plugin is a Python module in the
plugins/ directory next to this script (or $BILL_CHECK_PLUGIN_DIR) with:

  NAME = "ihg_voucher"
  def run(bill, context, config):
      '''Return (lines, errors, exit_code).
      lines: list[str] to print; errors: list[str] (non-empty => FAIL);
      exit_code: None, or e.g. 2 when a user choice is needed.
      context: {currency, total, items_sum, aligned, category_totals,
                items} with Decimal values.'''
"""
import importlib.util
import json
import os
import sys
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def D(x):
    return Decimal(str(x))


def money(x):
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def reconcile(bill):
    """Generic core. Returns (context, errors)."""
    errors = []
    items = bill.get("items")
    if not isinstance(items, list) or not items:
        return None, ["items must be a non-empty list"]
    if "total" not in bill:
        return None, ["total is required"]
    total = D(bill["total"])
    lines = []
    items_sum = Decimal("0")
    category_totals = {}
    for i, it in enumerate(items):
        if not isinstance(it, dict) or "name" not in it or "amount" not in it:
            errors.append(f"items[{i}] needs name and amount")
            continue
        amt, tip = D(it["amount"]), D(it.get("tip", 0))
        cat = it.get("category", "other")
        items_sum += amt + tip
        category_totals[cat] = category_totals.get(cat, Decimal("0")) + amt + tip
        lines.append((it["name"], cat, amt, tip))
    global_tip = D(bill.get("tip", 0))
    if global_tip:
        cat = bill.get("tip_category", "other")
        items_sum += global_tip
        category_totals[cat] = category_totals.get(cat, Decimal("0")) + global_tip
    if errors:
        return None, errors
    diff = money(items_sum - total)
    aligned = diff == 0
    if not aligned:
        errors.append(f"itemised sum {money(items_sum)} != bill total "
                      f"{money(total)} (diff {diff:+}) -- DO NOT report as reconciled")
    context = {
        "currency": bill.get("currency", ""), "total": money(total),
        "items_sum": money(items_sum), "diff": diff, "aligned": aligned,
        "category_totals": {k: money(v) for k, v in category_totals.items()},
        "items": lines, "global_tip": global_tip,
    }
    return context, errors


def load_plugin(name):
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


def main(argv):
    if len(argv) < 3 or argv[1] != "check":
        print(__doc__)
        return 3
    plugin_names = []
    args = argv[2:]
    path = None
    i = 0
    while i < len(args):
        if args[i] == "--plugin" and i + 1 < len(args):
            plugin_names.append(args[i + 1]); i += 2
        else:
            path = args[i]; i += 1
    try:
        with open(path, encoding="utf-8") as f:
            bill = json.load(f)
    except Exception as e:
        print(f"FAIL: cannot read bill JSON: {e}")
        return 3
    ctx, errors = reconcile(bill)
    if ctx is None:
        for e in errors:
            print(f"FAIL: {e}")
        return 1
    cur = ctx["currency"]
    print("Items:")
    for name, cat, amt, tip in ctx["items"]:
        extra = f" + tip {money(tip)}" if tip else ""
        print(f"  [{cat}] {name}: {money(amt)}{extra} {cur}")
    if ctx["global_tip"]:
        print(f"  tip: {money(ctx['global_tip'])} {cur}")
    print(f"Itemised sum: {ctx['items_sum']} {cur}")
    print(f"Bill total:   {ctx['total']} {cur}  diff {ctx['diff']:+}")
    for cat, tot in sorted(ctx["category_totals"].items()):
        print(f"Category {cat}: {tot} {cur}")

    exit_code = 0
    names = plugin_names or bill.get("plugins") or []
    configs = bill.get("plugin_config") or {}
    for name in names:
        mod = load_plugin(name)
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
