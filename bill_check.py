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
  "categories": ["dining", "other"],  // optional whitelist: when declared,
                                   // every item category and tip_category
                                   // must be in it (exit 3 otherwise)
  "items": [
    {"name": "Room", "amount": 419.55, "category": "other"},
    {"name": "Dinner", "amount": 110.00, "category": "dining", "tip": 5}
  ],
  "plugins": ["ihg_voucher"],
  "plugin_config": {"ihg_voucher": { ... plugin-specific ... }},
  "note": "free-text remark"       // optional, ignored by checks;
                                   // items may carry "note" too
}

All amounts are parsed as Decimal (never float) and must be JSON numbers:
strings, null, booleans, NaN and Infinity are input errors (exit 3).
Alignment is exact: the itemised sum must equal the total to the last
digit given (no rounding to cents, so 3-decimal currencies work too).
Unknown keys are input errors (exit 3), at the top level and inside
items: a misspelled "plugin" or "catagory" must never be silently
ignored while the bill PASSes. Duplicate JSON keys anywhere are an
input error too: a second "plugins" key must not silently replace the
first and skip the plugin. A null value inside plugin_config is an
input error (omit the key instead): "payable": null must not silently
skip the payable cross-check. A tip_category that is not a category
on the bill but is a near-miss spelling of one (e.g. "dinning" or
"dinner" beside "dining") is likewise an error, as are two item
categories that are near-miss spellings of each other; a genuinely
distinct custom category (e.g. "service_charge") is allowed and
creates its own category total. Declaring "categories" (a whitelist)
is the thorough form: every item category and the tip_category must
then be in the list, and categories explicitly declared as distinct
(e.g. both "dining" and "dinner") are trusted as distinct and exempt
from the near-miss check. The whitelist is only as good as the
declaration -- a typo repeated in both the whitelist and an item
still passes -- so declare the smallest set that fits the bill.
plugin_config entries must belong to a requested plugin -- config for
a plugin that is not run is refused, not ignored.

Plugin interface (low coupling): a plugin is a Python module in the
plugins/ directory next to this script (or $BILL_CHECK_PLUGIN_DIR) with:

  NAME = "ihg_voucher"
  def run(bill, context, config):
      '''Return (lines, errors, exit_code).
      lines: list[str] to print; errors: list[str] (non-empty => FAIL);
      exit_code: None, or e.g. 2 when a user choice is needed.
      context: {currency, total, items_sum, aligned, category_totals,
                items, declared_categories} with Decimal values;
                declared_categories is the sorted "categories"
                whitelist, or None when none was declared.'''

Exit codes: 0 reconciled, 1 mismatch/FAIL (incl. plugin not found or
crashed), 2 a plugin needs a user choice, 3 usage/input/IO error.
"""
import difflib
import importlib.util
import json
import math
import os
import re
import sys
from decimal import Decimal, localcontext

# Used with fullmatch() everywhere: a "$" anchor would let a trailing
# newline through ("ihg_voucher\n"), which then failed later as a
# misleading "plugin not found" instead of an invalid-name error.
PLUGIN_NAME_RE = re.compile(r"[A-Za-z0-9_]+")
KNOWN_BILL_KEYS = {"currency", "total", "tip", "tip_category",
                   "categories", "items", "plugins", "plugin_config",
                   "note"}
KNOWN_ITEM_KEYS = {"name", "amount", "category", "tip", "note"}


def _unknown_key_errors(obj, known, where):
    """Unknown keys are errors, never ignored: "plugin" for "plugins"
    would otherwise skip the plugin and PASS, "catagory" would silently
    file the item under "other" and undercount its real category."""
    errors = []
    for k in obj:
        if k in known:
            continue
        hint = ""
        if isinstance(k, str):
            close = difflib.get_close_matches(k, sorted(known), n=1,
                                              cutoff=0.6)
            if close:
                hint = f" -- did you mean {close[0]!r}?"
        errors.append(f"{where} has unknown key {k!r} "
                      f"(known: {', '.join(sorted(known))}){hint} "
                      f"refusing to ignore it")
    return errors


def _edit_distance(a, b, cap=2):
    """Levenshtein distance, early-capped above `cap` (returns cap+1)."""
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




def fmt(x):
    """Exact decimal for display: at least 2 decimals, never rounded.
    Extreme magnitudes use exact scientific notation (1E+9000) instead
    of expanding to thousands of digits."""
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
    errors.extend(_unknown_key_errors(bill, KNOWN_BILL_KEYS, "bill"))
    if "note" in bill and not isinstance(bill["note"], str):
        errors.append(f"note is not a string: {bill['note']!r}")
    if "plugins" in bill:
        plugins = bill["plugins"]
        if not isinstance(plugins, list) or \
                not all(isinstance(n, str) for n in plugins):
            errors.append(f"plugins must be a list of plugin names: "
                          f"{plugins!r}")
        else:
            for n in plugins:
                if not PLUGIN_NAME_RE.fullmatch(n):
                    errors.append(f"invalid plugin name: {n!r} (only "
                                  f"letters, digits and underscore allowed)")
            if len(set(plugins)) != len(plugins):
                errors.append(f"plugins contains duplicates: {plugins!r}")
    if "plugin_config" in bill:
        configs = bill["plugin_config"]
        if not isinstance(configs, dict) or \
                not all(isinstance(v, dict) for v in configs.values()):
            errors.append("plugin_config must be an object of "
                          "per-plugin objects")
        else:
            for n in configs:
                if not isinstance(n, str) or \
                        not PLUGIN_NAME_RE.fullmatch(n):
                    errors.append(f"invalid plugin name in plugin_config: "
                                  f"{n!r} (only letters, digits and "
                                  f"underscore allowed)")
            # A null anywhere in plugin_config would be read by a
            # plugin as "not configured" and silently skip whatever
            # check that key was meant to run ("payable": null). The
            # core does not know plugin keys, but null-as-absent is
            # never a safe meaning for a transcribed bill: omit the
            # key instead. Checked here so it is an input error
            # (exit 3), not a plugin FAIL.
            def _null_scan(obj, where):
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        if v is None:
                            errors.append(
                                f"{where}.{k} is null -- omit the key "
                                f"instead of null, refusing to silently "
                                f"skip its check")
                        else:
                            _null_scan(v, f"{where}.{k}")
                elif isinstance(obj, list):
                    for j, v in enumerate(obj):
                        if v is None:
                            errors.append(
                                f"{where}[{j}] is null -- omit it "
                                f"instead of null, refusing to silently "
                                f"skip its check")
                        else:
                            _null_scan(v, f"{where}[{j}]")
            _null_scan(configs, "plugin_config")
    declared = None
    if "categories" in bill:
        cats = bill["categories"]
        if not isinstance(cats, list) or not cats or \
                not all(isinstance(c, str) and c.strip() for c in cats):
            errors.append(f"categories must be a non-empty list of "
                          f"non-blank category names: {cats!r}")
        else:
            seen = {}
            for c in cats:
                key = c.strip().casefold()
                if key in seen:
                    errors.append(
                        f"categories contains duplicate/variant entries "
                        f"{seen[key]!r} and {c!r} -- declare each "
                        f"category once, in one spelling")
                seen[key] = c
            declared = set(cats)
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
    item_categories = set()
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            errors.append(f"items[{i}] is not an object: {it!r}")
            continue
        errors.extend(_unknown_key_errors(it, KNOWN_ITEM_KEYS,
                                          f"items[{i}]"))
        name = it.get("name")
        if not isinstance(name, str):
            errors.append(f"items[{i}].name is not a string: {name!r}")
        if "note" in it and not isinstance(it["note"], str):
            errors.append(f"items[{i}].note is not a string: "
                          f"{it['note']!r}")
        cat = it.get("category", "other")
        if not isinstance(cat, str):
            errors.append(f"items[{i}].category is not a string: {cat!r}")
        elif not cat.strip():
            errors.append(f"items[{i}].category must not be blank: {cat!r}")
        else:
            item_categories.add(cat)
            if declared is not None and cat not in declared:
                close = difflib.get_close_matches(cat, sorted(declared),
                                                  n=1, cutoff=0.6)
                hint = f" -- did you mean {close[0]!r}?" if close else ""
                errors.append(
                    f"items[{i}].category {cat!r} is not in declared "
                    f"categories {sorted(declared)!r}{hint} -- check "
                    f"spelling, or add it to categories if it is a "
                    f"genuinely distinct category")
        if "amount" not in it:
            errors.append(f"items[{i}].amount is required")
            amt = None
        else:
            amt = to_decimal(it["amount"], f"items[{i}].amount", errors)
        tip = to_decimal(it.get("tip", 0), f"items[{i}].tip", errors)
        if amt is None or tip is None or not isinstance(name, str) \
                or not isinstance(cat, str) or not cat.strip():
            continue
        items_sum += amt + tip
        category_totals[cat] = category_totals.get(cat, Decimal("0")) + amt + tip
        lines.append((name, cat, amt, tip))
    # Two item categories that are near-miss spellings of each other
    # ("dining" + "dinner") split one intended total in two and
    # silently undercount whatever a plugin reads from it. Explicitly
    # declaring both in "categories" trusts them as distinct.
    for a in sorted(item_categories):
        for b in sorted(item_categories):
            if a >= b:
                continue
            if declared is not None:
                # Whitelist governs: both declared = explicitly
                # distinct; either undeclared already errored above.
                continue
            if _similar_category(a, b):
                errors.append(
                    f"categories {a!r} and {b!r} are similar spellings "
                    f"-- unify the spelling, rename the distinct "
                    f"category to something less similar, or declare "
                    f"both in categories if they are genuinely "
                    f"distinct; refusing to split a category total")
    global_tip = to_decimal(bill.get("tip", 0), "tip", errors)
    tip_category = bill.get("tip_category")
    if "tip_category" in bill and tip_category is None:
        errors.append("tip_category is null -- omit the key instead of "
                      "null, refusing to silently skip its check")
    elif tip_category is not None and not isinstance(tip_category, str):
        errors.append(f"tip_category is not a string: {tip_category!r}")
    if global_tip and tip_category is None:
        # A non-zero global tip must say which category it counts toward.
        # Defaulting to "other" silently undercounts e.g. dining vouchers.
        errors.append("tip_category is required when tip is non-zero "
                      "(refusing to assume 'other')")
    if isinstance(tip_category, str):
        # Validated even when tip is zero: a dormant misspelling must
        # not become live the day a tip is added.
        if not tip_category.strip():
            errors.append(f"tip_category must not be blank: {tip_category!r}")
        elif declared is not None and tip_category not in declared:
            close = difflib.get_close_matches(tip_category,
                                              sorted(declared),
                                              n=1, cutoff=0.6)
            hint = f" -- did you mean {close[0]!r}?" if close else ""
            errors.append(
                f"tip_category {tip_category!r} is not in declared "
                f"categories {sorted(declared)!r}{hint} -- check "
                f"spelling, or add it to categories if it is a "
                f"genuinely distinct category")
        elif tip_category not in item_categories and not (
                declared is not None and tip_category in declared):
            # A near-miss of an existing category ("dinning"/"dinner"
            # beside "dining") would create a separate category and
            # silently keep the tip out of the intended total. A
            # distinct custom category far from all existing ones is
            # allowed, as is one explicitly declared in categories.
            similar = sorted(c for c in item_categories
                             if _similar_category(tip_category, c))
            if similar:
                errors.append(
                    f"tip_category {tip_category!r} is not a category on "
                    f"this bill but is similar to {similar!r} -- check "
                    f"spelling, refusing to create a separate category "
                    f"for the tip (if it is a genuinely distinct "
                    f"category, rename it to something less similar, "
                    f"or declare it in categories)")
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
        "declared_categories": sorted(declared)
        if declared is not None else None,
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


def _no_duplicate_keys(pairs):
    """object_pairs_hook: duplicate JSON keys are an input error.
    Plain json.load keeps the last value, so a duplicated "plugins"
    key (["ihg_voucher"] then []) silently skipped the plugin and
    PASSed; the same trick on "total"/"amount"/"payable" would
    silently replace the checked number."""
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key {k!r} in JSON object -- "
                             f"refusing to let the later value "
                             f"silently replace the earlier one")
        obj[k] = v
    return obj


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
    if len(set(plugin_names)) != len(plugin_names):
        print(f"FAIL: duplicate --plugin names: {plugin_names!r}")
        return 3
    try:
        with open(path, encoding="utf-8") as f:
            bill = json.load(f, parse_float=Decimal,
                             parse_constant=_reject_constant,
                             object_pairs_hook=_no_duplicate_keys)
    except Exception as e:
        print(f"FAIL: cannot read bill JSON: {e}")
        return 3
    ctx, errors = reconcile(bill)
    if ctx is None:
        for e in errors:
            print(f"FAIL: {e}")
        return 3
    # plugins/plugin_config structure was validated in reconcile();
    # here only the CLI-vs-bill selection remains. Config for a plugin
    # that is not run (e.g. a misspelled "ihg_voucherr") is refused,
    # never silently ignored.
    names = plugin_names or bill.get("plugins") or []
    configs = bill.get("plugin_config") or {}
    stray = sorted(set(configs) - set(names))
    if stray:
        for n in stray:
            close = difflib.get_close_matches(n, names, n=1, cutoff=0.6)
            hint = f" -- did you mean {close[0]!r}?" if close else ""
            print(f"FAIL: plugin_config has config for {n!r}, which is "
                  f"not a requested plugin{hint} refusing to ignore it")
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
            errors.append(f"plugin {name} crashed: "
                          f"{type(e).__name__}: {e}")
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
