import json, os, subprocess, sys, tempfile
from decimal import Decimal, localcontext
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "plugins"))
from bill_check import reconcile, load_plugin
import ihg_voucher

passed = 0
def ok(cond, msg):
    global passed
    assert cond, msg
    passed += 1

# --- generic core ---
# Chantilly 2026-12-31: total 597.80
chantilly = {
    "currency": "EUR", "total": 597.80,
    "items": [
        {"name": "Room+city tax", "amount": 419.55, "category": "other"},
        {"name": "Dining", "amount": 110.00, "category": "dining"},
        {"name": "Other charges", "amount": 68.25, "category": "other"},
    ],
}
ctx, e = reconcile(chantilly)
ok(not e and ctx["aligned"], (ctx, e))
ok(ctx["category_totals"]["dining"] == Decimal("110.00"), ctx)

# Misalignment FAILs in core, no plugin needed
ctx, e = reconcile(dict(chantilly, total=600.00))
ok(e and not ctx["aligned"], (ctx, e))

# Core is category-agnostic
ctx, e = reconcile({"total": 10, "items": [{"name": "x", "amount": 10, "category": "spa"}]})
ok(not e and ctx["category_totals"]["spa"] == Decimal("10.00"), (ctx, e))

# Empty items FAIL
ctx, e = reconcile({"total": 1, "items": []})
ok(ctx is None and e, e)

# Plugin discovery
ok(load_plugin("ihg_voucher") is not None, "plugin load")
ok(load_plugin("nope") is None, "missing plugin")

# --- input-format validation (must-fix/suggestions 6, 8, 9) ---
for bad, frag in [
    ({"total": 1, "items": [{"name": "x", "amount": "1,234.50"}]}, "items[0].amount"),
    ({"total": 1, "items": [{"name": "x", "amount": None}]}, "items[0].amount"),
    ({"total": 1, "items": [{"name": "x", "amount": True}]}, "items[0].amount"),
    ({"total": "abc", "items": [{"name": "x", "amount": 1}]}, "total"),
    ({"total": float("inf"), "items": [{"name": "x", "amount": 1}]}, "total"),
    ({"total": 1, "tip": "x", "items": [{"name": "x", "amount": 1}]}, "tip"),
    ({"total": 1, "items": [{"name": "x", "amount": 1, "tip": "x"}]}, "items[0].tip"),
    ({"total": 2, "items": [{"name": "x", "amount": 1, "category": None},
                            {"name": "y", "amount": 1, "category": "dining"}]},
     "items[0].category"),
    ({"total": 1, "items": [{"name": "x", "amount": 1, "category": ["dining"]}]},
     "items[0].category"),
    ([{"name": "x", "amount": 1}], "JSON object"),
]:
    ctx, e = reconcile(bad)
    ok(ctx is None and any(frag in x for x in e), (bad, e))

# Exact alignment: sub-cent difference is a misalignment (3-decimal currency)
ctx, e = reconcile({"currency": "KWD", "total": Decimal("10.000"),
                    "items": [{"name": "x", "amount": Decimal("10.004"),
                               "category": "dining"}]})
ok(e and not ctx["aligned"], (ctx, e))
ctx, e = reconcile({"currency": "KWD", "total": Decimal("10.004"),
                    "items": [{"name": "x", "amount": Decimal("10.004"),
                               "category": "dining"}]})
ok(not e and ctx["aligned"], (ctx, e))

# Huge magnitudes stay exact (no float anywhere)
big = Decimal("1E+400")
with localcontext() as _c:
    _c.prec = 10050
    big_plus_1 = big + 1
ctx, e = reconcile({"total": big_plus_1,
                    "items": [{"name": "x", "amount": big},
                              {"name": "y", "amount": 1}]})
ok(not e and ctx["aligned"], (ctx, e))
ctx, e = reconcile({"total": big,
                    "items": [{"name": "x", "amount": big},
                              {"name": "y", "amount": 1}]})
ok(e and not ctx["aligned"], (ctx, e))

# Plugin-name traversal is rejected, never executed
for evil in ["/abs/path/e", "../../e", "..\\e", "a/b", "a.py", "", "a b", None]:
    try:
        load_plugin(evil)
        ok(False, f"load_plugin({evil!r}) should raise")
    except ValueError:
        ok(True, evil)

# --- ihg_voucher plugin ---
# Chantilly: payable 493.10, 6 vouchers x 17.45 = 104.70
ctx, _ = reconcile(chantilly)
lines, e, code = ihg_voucher.run(chantilly, ctx,
    {"payable": 493.10, "expected_vouchers": 6, "voucher_value_local": 17.45})
ok(not e and code is None, (lines, e))
ok(any("Vouchers to use: 6" in l for l in lines), lines)

def plugin(dining, cfg=None, tip=0):
    bill = {"currency": "USD", "total": dining + tip,
            "items": [{"name": "D", "amount": dining, "category": "dining", "tip": tip}]}
    ctx, _ = reconcile(bill)
    return ihg_voucher.run(bill, ctx, cfg or {"voucher_value_local": 20})

lines, e, code = plugin(109); ok(any("use: 5" in l for l in lines), lines)   # .45 down
lines, e, code = plugin(110); ok(code == 2, lines)                            # .5 choice
lines, e, code = plugin(116); ok(code == 2, lines)                            # .8 choice
lines, e, code = plugin(117); ok(any("use: 6" in l for l in lines), lines)   # .85 up
lines, e, code = plugin(100, tip=17); ok(any("use: 6" in l for l in lines), lines)  # tips count

# Ambassador deduction
cfg = {"ambassador": {"intercontinental": True, "credit_shown": False, "usd_rate": 0.9}}
lines, e, code = plugin(200, cfg)
ok(any("Ambassador credit" in l for l in lines) and any("use: 10" in l for l in lines), lines)
cfg2 = {"ambassador": {"intercontinental": True, "credit_shown": True, "usd_rate": 0.9}}
lines, e, code = plugin(200, cfg2)
ok(not any("Ambassador credit" in l for l in lines) and any("use: 11" in l for l in lines), lines)

# Payable mismatch is a plugin error
ctx, _ = reconcile(chantilly)
lines, e, code = ihg_voucher.run(chantilly, ctx,
    {"payable": 490.00, "voucher_value_local": 17.45})
ok(any("payable" in x for x in e), e)

# Negative / zero voucher value and rate are errors, never negative vouchers
for cfg, frag in [
    ({"voucher_value_local": -20}, "voucher_value_local must be > 0"),
    ({"voucher_value_local": 0}, "voucher_value_local must be > 0"),
    ({"ambassador": {"usd_rate": -0.9}}, "usd_rate must be > 0"),
    ({"ambassador": {"usd_rate": 0}}, "usd_rate must be > 0"),
    ({"voucher_value_local": "20"}, "voucher_value_local is not a number"),
]:
    lines, e, code = plugin(100, cfg)
    ok(any(frag in x for x in e), (cfg, lines, e))

# Dining category not on the bill (case mismatch) errors instead of 0
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 100, "category": "Dining"}]}
ctx, _ = reconcile(bill)
lines, e, code = ihg_voucher.run(bill, ctx, {"voucher_value_local": 20})
ok(any("not on this bill" in x for x in e), (lines, e))

# Round-up deduction exceeding dining is printed, not capped
lines, e, code = plugin(19, {"voucher_value_local": 20})   # ratio .95 -> 1
ok(any("use: 1" in l and "deduction 20.00" in l for l in lines), lines)
ok(any("exceeds dining" in l for l in lines), lines)

# --- CLI (exit codes 0/1/2/3, arg parsing, plugin failures) ---
SCRIPT = os.path.join(os.path.dirname(__file__), "..", "bill_check.py")
tmp = tempfile.mkdtemp()

def write_bill(name, obj=None, raw=None):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(raw if raw is not None else json.dumps(obj))
    return p

def cli(*args, env=None):
    e = dict(os.environ, **(env or {}))
    r = subprocess.run([sys.executable, SCRIPT, *args],
                       capture_output=True, text=True, env=e)
    return r.returncode, r.stdout + r.stderr

good = write_bill("good.json", chantilly)
bad_total = write_bill("bad.json", dict(chantilly, total=600.00))
choice = write_bill("choice.json", {
    "currency": "USD", "total": 110,
    "items": [{"name": "D", "amount": 110, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})

code, out = cli("check", good); ok(code == 0 and "PASS" in out, (code, out))
code, out = cli("check", bad_total); ok(code == 1 and "FAIL" in out, (code, out))
code, out = cli("check", choice); ok(code == 2 and "CHOICE" in out, (code, out))
code, out = cli("check", os.path.join(tmp, "missing.json"))
ok(code == 3, (code, out))
code, out = cli("check"); ok(code == 3, (code, out))
code, out = cli("bogus", good); ok(code == 3, (code, out))

# Multiple files: the first must not be silently ignored
code, out = cli("check", bad_total, good); ok(code == 3, (code, out))
code, out = cli("check", good, good); ok(code == 3, (code, out))
# Unknown / misspelled options are usage errors, not paths
code, out = cli("check", "--bogus", good); ok(code == 3, (code, out))
code, out = cli("check", good, "--plugni", "ihg_voucher"); ok(code == 3, (code, out))
code, out = cli("check", good, "--plugin"); ok(code == 3, (code, out))

# Global tip counts toward its category
gtip = write_bill("gtip.json", {
    "currency": "USD", "total": 117, "tip": 17, "tip_category": "dining",
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})
code, out = cli("check", gtip)
ok(code == 0 and "Vouchers to use: 6" in out, (code, out))

# Plugin not found / plugin crash -> FAIL exit 1
code, out = cli("check", good, "--plugin", "nope")
ok(code == 1 and "plugin not found" in out, (code, out))
plugdir = os.path.join(tmp, "plugins"); os.makedirs(plugdir)
with open(os.path.join(plugdir, "boom.py"), "w") as f:
    f.write("NAME='boom'\ndef run(bill, context, config):\n"
            "    raise RuntimeError('kaboom')\n")
code, out = cli("check", good, "--plugin", "boom",
                env={"BILL_CHECK_PLUGIN_DIR": plugdir})
ok(code == 1 and "crashed" in out and "kaboom" in out, (code, out))

# Plugin-name traversal via CLI and via bill JSON -> exit 3, never executed
code, out = cli("check", good, "--plugin", "../../e"); ok(code == 3, (code, out))
evil = write_bill("evil.json", dict(chantilly, plugins=["/abs/path/e"]))
code, out = cli("check", evil); ok(code == 3 and "invalid plugin name" in out,
                                    (code, out))
evil2 = write_bill("evil2.json", dict(chantilly, plugins=["../../e"]))
code, out = cli("check", evil2); ok(code == 3, (code, out))

# Negative voucher value via CLI -> FAIL exit 1, no negative vouchers
neg = write_bill("neg.json", {
    "currency": "USD", "total": 100,
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": -20}}})
code, out = cli("check", neg)
ok(code == 1 and "must be > 0" in out and "Vouchers to use: -" not in out,
   (code, out))

# Malformed numbers in JSON -> exit 3 with a field message, no traceback
for raw, frag in [
    ('{"total": 1, "items": [{"name": "x", "amount": "1,234.50"}]}',
     "items[0].amount is not a number"),
    ('{"total": "abc", "items": [{"name": "x", "amount": 1}]}',
     "total is not a number"),
    ('{"total": Infinity, "items": [{"name": "x", "amount": 1}]}',
     "cannot read bill JSON"),
    ('{"total": 1, "items": [{"name": "x", "amount": NaN}]}',
     "cannot read bill JSON"),
    ('[{"name": "x", "amount": 1}]', "JSON object"),
    ('{"total": 1e400, "items": [{"name": "x", "amount": 1e400}]}', "PASS"),
    ('{"total": 1, "items": [{"name": "x", "amount": 1, "category": null}]}',
     "items[0].category is not a string"),
]:
    p = write_bill("raw.json", raw=raw)
    code, out = cli("check", p)
    ok("Traceback" not in out and frag in out, (raw, code, out))
    ok(code == (0 if frag == "PASS" else 3), (raw, code, out))

# Newline in an item name cannot forge a PASS line
forge = write_bill("forge.json", {
    "currency": "EUR", "total": 999,
    "items": [{"name": "x\nPASS: reconciled.", "amount": 1, "category": "dining"}]})
code, out = cli("check", forge)
ok(code == 1 and "\nPASS: reconciled." not in out, (code, out))

# --- D-class defects (post-merge re-review) ---
# D1: dining/Dining split must error, not silently count only "dining".
# Since G2 the core itself rejects similar item categories (exit 3);
# the plugin check remains as defence for contexts built elsewhere,
# exercised here with a hand-built context.
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 60, "category": "dining"},
                  {"name": "D2", "amount": 40, "category": "Dining"}]}
ctx, e = reconcile(bill)
ok(ctx is None and any("similar spellings" in x for x in e), e)
def split_ctx(cat2):
    return {"currency": "USD", "total": Decimal("100"),
            "category_totals": {"dining": Decimal("60"),
                                cat2: Decimal("40")}}
lines, e, code = ihg_voucher.run(bill, split_ctx("Dining"),
                                 {"voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))
ok(not any("Vouchers to use" in l for l in lines), lines)
# Whitespace variant and configured-category variant likewise
lines, e, code = ihg_voucher.run(bill, split_ctx(" dining"),
                                 {"voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))
lines, e, code = ihg_voucher.run(bill, split_ctx("Dining"),
    {"dining_category": "Dining", "voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))

# D1b: global tip_category "Dining" beside "dining" items is now
# rejected by the core itself (N4 similar-category check, stronger
# than the old plugin-only error); the plugin split check above
# still covers item categories.
bill = {"currency": "USD", "total": 117, "tip": 17, "tip_category": "Dining",
        "items": [{"name": "D", "amount": 100, "category": "dining"}]}
ctx, e = reconcile(bill)
ok(ctx is None and any("tip_category 'Dining'" in x and "similar" in x
                       for x in e), e)

# D1c: non-zero global tip without tip_category is an input error (exit 3),
# never silently "other"; zero tip needs no category
ctx, e = reconcile({"total": 117, "tip": 17,
                    "items": [{"name": "D", "amount": 100, "category": "dining"}]})
ok(ctx is None and any("tip_category is required" in x for x in e), e)
ctx, e = reconcile({"total": 100, "tip": 0,
                    "items": [{"name": "D", "amount": 100, "category": "dining"}]})
ok(ctx is not None and not e, e)
notipcat = write_bill("notipcat.json", {
    "currency": "USD", "total": 117, "tip": 17,
    "items": [{"name": "D", "amount": 100, "category": "dining"}]})
code, out = cli("check", notipcat)
ok(code == 3 and "tip_category is required" in out, (code, out))

# D5: misspelled/unknown config keys error instead of being ignored
for cfg, frag in [
    ({"voucher_value_local": 20, "payble": 0}, "unknown config key 'payble'"),
    ({"voucher_value_local": 20, "expected_voucher": 5},
     "unknown config key 'expected_voucher'"),
    ({"ambassador": {"usd_rat": 0.9}}, "unknown config key 'ambassador.usd_rat'"),
]:
    lines, e, code = plugin(100, cfg)
    ok(any(frag in x for x in e), (cfg, lines, e))
typo = write_bill("typo.json", {
    "currency": "USD", "total": 100,
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20, "payble": 0}}})
code, out = cli("check", typo)
ok(code == 1 and "unknown config key 'payble'" in out, (code, out))

# D4: payable cross-check is exact; 0.004 off (3-decimal currency) FAILs
lines, e, code = plugin(100, {"voucher_value_local": 20,
                              "payable": Decimal("0.004")})
ok(any("payable mismatch" in x for x in e), (lines, e))
ok(any("bill 0.004" in l for l in lines), lines)

# D2/D2b: plugin name with trailing newline is invalid (exit 3), fullmatch
try:
    load_plugin("ihg_voucher\n")
    ok(False, "load_plugin with newline should raise")
except ValueError:
    ok(True, "newline plugin name")
code, out = cli("check", good, "--plugin", "ihg_voucher\n")
ok(code == 3 and "invalid plugin name" in out, (code, out))
nl = write_bill("nl.json", dict(chantilly, plugins=["ihg_voucher\n"]))
code, out = cli("check", nl)
ok(code == 3 and "invalid plugin name" in out, (code, out))

# D3: 1e9000 + 1e-9000 against total 1e9000 is a misalignment, not PASS
huge, tiny = Decimal("1E+9000"), Decimal("1E-9000")
ctx, e = reconcile({"total": huge,
                    "items": [{"name": "x", "amount": huge},
                              {"name": "y", "amount": tiny}]})
ok(e and not ctx["aligned"], "1e9000+1e-9000 must not align with 1e9000")
with localcontext() as _c:
    _c.prec = 20050
    huge_plus_tiny = huge + tiny
ctx, e = reconcile({"total": huge_plus_tiny,
                    "items": [{"name": "x", "amount": huge},
                              {"name": "y", "amount": tiny}]})
ok(not e and ctx["aligned"], "exact huge+tiny total must align")

# D6: ratio display is exact -- 5.49996 rounds down and must not print 5.5000
lines, e, code = plugin(Decimal("109.9992"), {"voucher_value_local": 20})
ok(any("use: 5" in l for l in lines), lines)
ok(any("= 5.49996" in l for l in lines), lines)
ok(not any("5.5000" in l for l in lines), lines)
# Non-terminating ratio prints the exact fraction
ctx, _ = reconcile(chantilly)
lines, e, code = ihg_voucher.run(chantilly, ctx, {"voucher_value_local": 17.45})
ok(any("2200/349" in l for l in lines), lines)

# --- N-class defects (Call2Claude re-review) ---
# N1: non-terminating ratio just below 5.5 must not print approx 5.500000
lines, e, code = plugin(Decimal("16.499999983"), {"voucher_value_local": 3})
ok(not e and any("use: 5" in l for l in lines), (lines, e))
ok(any("approx 5.499999, truncated down" in l for l in lines), lines)
ok(not any("5.500000" in l for l in lines), lines)
# Just above 5.8: truncated approx reads 5.800000 but is labelled
# truncated (exact > shown) and the decision is round-up, not choice
lines, e, code = plugin(Decimal("17.4000004"), {"voucher_value_local": 3})
ok(code is None and any("use: 6" in l for l in lines), (lines, e))
ok(any("approx 5.800000, truncated down; exact value > shown" in l
       for l in lines), lines)
# Ordinary non-terminating ratio truncates, never rounds up
lines, e, code = plugin(100, {"voucher_value_local": 30})
ok(any("10/3 (approx 3.333333, truncated down" in l for l in lines), lines)

# N2: misspelled top-level key ("plugin") errors, plugin not skipped+PASS
ctx, e = reconcile({"total": 100, "plugin": ["ihg_voucher"],
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining"}]})
ok(ctx is None and any("unknown key 'plugin'" in x
                       and "did you mean 'plugins'" in x for x in e), e)
n2 = write_bill("n2.json", {
    "currency": "USD", "total": 100,
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugin": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})
code, out = cli("check", n2)
ok(code == 3 and "unknown key 'plugin'" in out and "PASS" not in out,
   (code, out))
# Any other unknown top-level key likewise; config for a plugin that
# is not run (misspelled name, or no plugin requested) is refused
ctx, e = reconcile({"total": 1, "currancy": "USD",
                    "items": [{"name": "x", "amount": 1}]})
ok(ctx is None and any("unknown key 'currancy'" in x for x in e), e)
stray = write_bill("stray.json", {
    "currency": "USD", "total": 100,
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucherr": {"voucher_value_local": 20}}})
code, out = cli("check", stray)
ok(code == 3 and "not a requested plugin" in out
   and "did you mean 'ihg_voucher'" in out, (code, out))
dormant = write_bill("dormant.json", {
    "currency": "USD", "total": 100,
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})
code, out = cli("check", dormant)
ok(code == 3 and "not a requested plugin" in out, (code, out))
ctx, e = reconcile({"total": 1, "plugins": ["ihg_voucher", "ihg_voucher"],
                    "items": [{"name": "x", "amount": 1}]})
ok(ctx is None and any("duplicates" in x for x in e), e)

# N3: misspelled item key ("catagory") errors instead of filing as other
ctx, e = reconcile({"total": 117, "items": [
    {"name": "D", "amount": 100, "category": "dining"},
    {"name": "D2", "amount": 17, "catagory": "dining"}]})
ok(ctx is None and any("items[1] has unknown key 'catagory'" in x
                       and "did you mean 'category'" in x for x in e), e)
n3 = write_bill("n3.json", {
    "currency": "USD", "total": 117,
    "items": [{"name": "D", "amount": 100, "category": "dining"},
              {"name": "D2", "amount": 17, "catagory": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})
code, out = cli("check", n3)
ok(code == 3 and "unknown key 'catagory'" in out and "PASS" not in out,
   (code, out))
ctx, e = reconcile({"total": 1, "items": [
    {"name": "x", "ammount": 1, "amount": 1}]})
ok(ctx is None and any("unknown key 'ammount'" in x
                       and "did you mean 'amount'" in x for x in e), e)
ctx, e = reconcile({"total": 1, "items": [
    {"name": "x", "amount": 1, "category": "  "}]})
ok(ctx is None and any("category must not be blank" in x for x in e), e)

# N4: tip_category near-miss ("dinning", transposed "dinnig") errors;
# a distinct custom category far from existing ones stays allowed
for bad_cat in ("dinning", "dinnig", "diningg"):
    ctx, e = reconcile({"total": 117, "tip": 17, "tip_category": bad_cat,
                        "items": [{"name": "D", "amount": 100,
                                   "category": "dining"}]})
    ok(ctx is None and any("similar to ['dining']" in x for x in e),
       (bad_cat, e))
n4 = write_bill("n4.json", {
    "currency": "USD", "total": 117, "tip": 17, "tip_category": "dinning",
    "items": [{"name": "D", "amount": 100, "category": "dining"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}})
code, out = cli("check", n4)
ok(code == 3 and "tip_category 'dinning'" in out and "PASS" not in out,
   (code, out))
# Distinct custom tip category: allowed, creates its own total
ctx, e = reconcile({"total": 117, "tip": 17,
                    "tip_category": "service_charge",
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining"}]})
ok(not e and ctx["category_totals"]["service_charge"] == Decimal("17"),
   (ctx, e))
# Tip-only custom category (no item in it) and short distinct names
ctx, e = reconcile({"total": 117, "tip": 17, "tip_category": "spa",
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining"}]})
ok(not e and ctx["category_totals"]["spa"] == Decimal("17"), (ctx, e))
ctx, e = reconcile({"total": 12, "tip": 2, "tip_category": "sea",
                    "items": [{"name": "T", "amount": 10,
                               "category": "tea"}]})
ok(not e and ctx["category_totals"]["sea"] == Decimal("2"), (ctx, e))
# Item category near-miss beside dining: core rejects since G2;
# plugin check kept as defence (hand-built context). A lone
# near-miss category gets a spelling hint, not a silent 0
bill = {"currency": "USD", "total": 117,
        "items": [{"name": "D", "amount": 100, "category": "dining"},
                  {"name": "D2", "amount": 17, "category": "dinning"}]}
ctx, e = reconcile(bill)
ok(ctx is None and any("similar spellings" in x for x in e), e)
lines, e, code = ihg_voucher.run(bill,
    {"currency": "USD", "total": Decimal("117"),
     "category_totals": {"dining": Decimal("100"),
                         "dinning": Decimal("17")}},
    {"voucher_value_local": 20})
ok(any("similar to dining_category" in x for x in e), (lines, e))
ok(not any("Vouchers to use" in l for l in lines), lines)
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 100, "category": "dinning"}]}
ctx, _ = reconcile(bill)
lines, e, code = ihg_voucher.run(bill, ctx, {"voucher_value_local": 20})
ok(any("not on this bill" in x and "similar" in x for x in e), (lines, e))

# N5: dining 1e9000 is a friendly plugin error (exit 1), no crash,
# no traceback, compact scientific-notation output; core alone still
# reconciles the same magnitude exactly
n5 = write_bill("n5.json", raw=(
    '{"currency": "USD", "total": 1e9000, "items": [{"name": "D", '
    '"amount": 1e9000, "category": "dining"}], '
    '"plugins": ["ihg_voucher"], "plugin_config": '
    '{"ihg_voucher": {"voucher_value_local": 20}}}'))
code, out = cli("check", n5)
ok(code == 1 and "too large to report an exact voucher count" in out,
   (code, out))
ok("Traceback" not in out and "crashed" not in out
   and "integer string conversion" not in out, out)
ok("1E+9000" in out and len(out) < 2000, out)
core_huge = write_bill("core_huge.json", raw=(
    '{"currency": "USD", "total": 1e9000, "items": [{"name": "D", '
    '"amount": 1e9000, "category": "dining"}]}'))
code, out = cli("check", core_huge)
ok(code == 0 and "PASS" in out and "1E+9000" in out, (code, out))
# Tiny voucher value -> same friendly error, not a crash
lines, e, code = plugin(100, {"voucher_value_local": Decimal("1E-9000")})
ok(any("too large to report an exact voucher count" in x for x in e),
   (lines, e))
# Huge expected_vouchers -> friendly error, not a crash on printing it
lines, e, code = plugin(100, {"voucher_value_local": 20,
                              "expected_vouchers": Decimal("1E+9000")})
ok(any("expected_vouchers is too large" in x for x in e), (lines, e))
# Huge but printable magnitudes still work exactly
lines, e, code = plugin(Decimal("1E+100"), {"voucher_value_local": 20})
ok(not e and any("= 5E+98" in l for l in lines), (lines, e))
ok(any(l.startswith("Vouchers to use: 5" + "0" * 98 + " ")
       for l in lines), lines)
# Tiny dining: truncated scientific approximation, 0 vouchers, no crash
lines, e, code = plugin(Decimal("1E-100"), {"voucher_value_local": 3})
ok(not e and any("approx 3.33333E-101, truncated down" in l
                 for l in lines), (lines, e))
ok(any("use: 0" in l for l in lines), lines)

# --- G-class defects (Call2Claude re-review) ---
# G1: tip_category "dinner" beside "dining" items (edit distance 3)
# used to PASS with the tip outside dining (5 vouchers, should be 6).
# Undeclared: similar-category check now catches distance-3/shared-
# prefix. Declared whitelist without "dinner": whitelist error.
# Both declared: explicitly distinct, allowed.
g1 = {"currency": "USD", "total": 117, "tip": 17, "tip_category": "dinner",
      "items": [{"name": "D", "amount": 100, "category": "dining"}],
      "plugins": ["ihg_voucher"],
      "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}}
ctx, e = reconcile(g1)
ok(ctx is None and any("tip_category 'dinner'" in x and "similar" in x
                       for x in e), e)
code, out = cli("check", write_bill("g1.json", g1))
ok(code == 3 and "PASS" not in out, (code, out))
ctx, e = reconcile(dict(g1, categories=["dining", "other"]))
ok(ctx is None and any("tip_category 'dinner' is not in declared "
                       "categories" in x for x in e), e)
ctx, e = reconcile(dict(g1, categories=["dining", "dinner"]))
ok(not e and ctx["category_totals"]["dinner"] == Decimal("17"), (ctx, e))
# Distinct pair sharing only a short prefix stays allowed undeclared
ctx, e = reconcile({"total": 30, "items": [
    {"name": "L", "amount": 10, "category": "lounge"},
    {"name": "Lu", "amount": 20, "category": "lunch"}]})
ok(not e, e)

# G2: items dining 60 + dinner 40 used to PASS counting only dining
# (3 vouchers, should be 5 if dinner was meant as dining).
g2 = {"currency": "USD", "total": 100,
      "items": [{"name": "D", "amount": 60, "category": "dining"},
                {"name": "D2", "amount": 40, "category": "dinner"}],
      "plugins": ["ihg_voucher"],
      "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}}
ctx, e = reconcile(g2)
ok(ctx is None and any("'dinner' and 'dining'" in x
                       or "'dining' and 'dinner'" in x for x in e), e)
code, out = cli("check", write_bill("g2.json", g2))
ok(code == 3 and "PASS" not in out
   and "Vouchers to use" not in out, (code, out))
ctx, e = reconcile(dict(g2, categories=["dining", "other"]))
ok(ctx is None and any("items[1].category 'dinner' is not in "
                       "declared categories" in x for x in e), e)
# Both declared distinct: counts dining only, explicitly (3 vouchers)
code, out = cli("check", write_bill(
    "g2_declared.json", dict(g2, categories=["dining", "dinner"])))
ok(code == 0 and "Vouchers to use: 3" in out and "PASS" in out,
   (code, out))
# K1: prefix/token/plural variants escaped the edit-distance check
# ("dining_tip" beside "dining", distance >= 4, split the total and
# undercounted vouchers while PASSing). Undeclared: exit 3.
# Whitelist without it: whitelist error. Both declared: allowed.
k1 = {"currency": "USD", "total": 117,
      "items": [{"name": "D", "amount": 100, "category": "dining"},
                {"name": "T", "amount": 17, "category": "dining_tip"}],
      "plugins": ["ihg_voucher"],
      "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}}
ctx, e = reconcile(k1)
ok(ctx is None and any("similar spellings" in x for x in e), e)
code, out = cli("check", write_bill("k1.json", k1))
ok(code == 3 and "PASS" not in out
   and "Vouchers to use" not in out, (code, out))
ctx, e = reconcile(dict(k1, categories=["dining", "other"]))
ok(ctx is None and any("items[1].category 'dining_tip' is not in "
                       "declared categories" in x for x in e), e)
code, out = cli("check", write_bill(
    "k1_declared.json", dict(k1, categories=["dining", "dining_tip"])))
ok(code == 0 and "Vouchers to use: 5" in out and "PASS" in out,
   (code, out))
# Other K1 shapes: separator suffix, token inside, plural/stem
for variant in ("dining room", "tip_dining", "dinners", "meals"):
    base = "meal" if variant == "meals" else "dining"
    ctx, e = reconcile({"total": 30, "items": [
        {"name": "A", "amount": 10, "category": base},
        {"name": "B", "amount": 20, "category": variant}]})
    ok(ctx is None and any("similar spellings" in x for x in e),
       (variant, e))
# ...without misfiring on genuinely distinct categories
for pair in (("lounge", "lunch"), ("spa", "service_charge"),
             ("tea", "teahouse"), ("bar", "minibar")):
    ctx, e = reconcile({"total": 30, "items": [
        {"name": "A", "amount": 10, "category": pair[0]},
        {"name": "B", "amount": 20, "category": pair[1]}]})
    ok(not e, (pair, e))

# Whitelist validation: shape, duplicates/variants, default "other"
for cats, frag in [([], "categories must be a non-empty list"),
                   ("dining", "categories must be a non-empty list"),
                   ([1], "categories must be a non-empty list"),
                   ([""], "categories must be a non-empty list"),
                   (None, "categories must be a non-empty list"),
                   (["dining", "dining"], "duplicate/variant"),
                   (["dining", "Dining"], "duplicate/variant")]:
    ctx, e = reconcile({"total": 1, "categories": cats,
                        "items": [{"name": "x", "amount": 1,
                                   "category": "dining"}]})
    ok(ctx is None and any(frag in x for x in e), (cats, e))
ctx, e = reconcile({"total": 1, "categories": ["dining"],
                    "items": [{"name": "x", "amount": 1}]})
ok(ctx is None and any("items[0].category 'other' is not in declared"
                       in x for x in e), e)
# Declared-but-unused and tip-only declared categories are fine
ctx, e = reconcile({"total": 117, "tip": 17, "tip_category": "spa",
                    "categories": ["dining", "spa", "parking"],
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining"}]})
ok(not e and ctx["declared_categories"] == ["dining", "parking", "spa"],
   (ctx, e))

# G3: null optional config used to be read as absent and PASS with
# the cross-check skipped. Core rejects nulls in plugin_config
# (exit 3); plugin rejects them too (direct API).
for key in ("payable", "expected_vouchers", "voucher_value_local",
            "ambassador"):
    cfg = {"voucher_value_local": 20, key: None}
    if key == "voucher_value_local":
        cfg = {"voucher_value_local": None}
    bill = {"currency": "USD", "total": 100,
            "items": [{"name": "D", "amount": 100, "category": "dining"}],
            "plugins": ["ihg_voucher"],
            "plugin_config": {"ihg_voucher": cfg}}
    ctx, e = reconcile(bill)
    ok(ctx is None and any("is null" in x for x in e), (key, e))
    code, out = cli("check", write_bill(f"g3_{key}.json", bill))
    ok(code == 3 and "is null" in out and "PASS" not in out,
       (key, code, out))
    lines, e, code = plugin(100, cfg)
    ok(any("is null" in x for x in e), (key, lines, e))
# Nested null: ambassador.usd_rate
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 100, "category": "dining"}],
        "plugins": ["ihg_voucher"],
        "plugin_config": {"ihg_voucher": {
            "ambassador": {"intercontinental": True, "usd_rate": None}}}}
code, out = cli("check", write_bill("g3_rate.json", bill))
ok(code == 3 and "usd_rate is null" in out and "PASS" not in out,
   (code, out))
lines, e, code = plugin(100, {"ambassador": {"usd_rate": None}})
ok(any("ambassador.usd_rate is null" in x for x in e), (lines, e))
# tip_category null likewise (core)
ctx, e = reconcile({"total": 100, "tip_category": None,
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining"}]})
ok(ctx is None and any("tip_category is null" in x for x in e), e)

# Nit: ambassador []/0/"" used to be treated as unconfigured via or {}
for amb in ([], 0, "", False):
    lines, e, code = plugin(100, {"voucher_value_local": 20,
                                  "ambassador": amb})
    ok(any("ambassador config is not an object" in x for x in e),
       (amb, lines, e))
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 100, "category": "dining"}],
        "plugins": ["ihg_voucher"],
        "plugin_config": {"ihg_voucher": {"voucher_value_local": 20,
                                          "ambassador": []}}}
code, out = cli("check", write_bill("amb_list.json", bill))
ok(code == 1 and "ambassador config is not an object" in out
   and "PASS" not in out, (code, out))

# G4: duplicate JSON keys -- the later value must not silently win
for raw, frag in [
    ('{"currency": "USD", "total": 100, "items": [{"name": "D", '
     '"amount": 100, "category": "dining"}], "plugins": '
     '["ihg_voucher"], "plugins": [], "plugin_config": '
     '{"ihg_voucher": {"voucher_value_local": 20}}}',
     "duplicate key 'plugins'"),
    ('{"total": 999, "total": 100, "items": [{"name": "D", '
     '"amount": 100, "category": "dining"}]}',
     "duplicate key 'total'"),
    ('{"total": 100, "items": [{"name": "D", "amount": 1, '
     '"amount": 100, "category": "dining"}]}',
     "duplicate key 'amount'"),
    ('{"total": 100, "items": [{"name": "D", "amount": 100, '
     '"category": "dining"}], "plugins": ["ihg_voucher"], '
     '"plugin_config": {"ihg_voucher": {"voucher_value_local": 20, '
     '"payable": 999, "payable": 0}}}',
     "duplicate key 'payable'"),
]:
    code, out = cli("check", write_bill("g4.json", raw=raw))
    ok(code == 3 and frag in out and "PASS" not in out, (raw, code, out))

# note: top-level and item remarks are allowed (string), ignored by
# checks; non-string note and other unknown keys still error
ctx, e = reconcile({"total": 100, "note": "paid by card ending 1234",
                    "items": [{"name": "D", "amount": 100,
                               "category": "dining",
                               "note": "with Mengli"}]})
ok(not e and ctx["aligned"], (ctx, e))
code, out = cli("check", write_bill("note.json", {
    "currency": "USD", "total": 100, "note": "remark",
    "items": [{"name": "D", "amount": 100, "category": "dining",
               "note": "item remark"}],
    "plugins": ["ihg_voucher"],
    "plugin_config": {"ihg_voucher": {"voucher_value_local": 20}}}))
ok(code == 0 and "Vouchers to use: 5" in out and "PASS" in out,
   (code, out))
for bad, frag in [
    ({"total": 1, "note": 123,
      "items": [{"name": "x", "amount": 1}]}, "note is not a string"),
    ({"total": 1, "note": None,
      "items": [{"name": "x", "amount": 1}]}, "note is not a string"),
    ({"total": 1, "items": [{"name": "x", "amount": 1, "note": ["a"]}]},
     "items[0].note is not a string"),
    ({"total": 1, "notes": "typo",
      "items": [{"name": "x", "amount": 1}]}, "unknown key 'notes'"),
]:
    ctx, e = reconcile(bad)
    ok(ctx is None and any(frag in x for x in e), (bad, e))

print(f"{passed} tests passed")
