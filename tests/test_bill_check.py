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
# D1: dining/Dining split must error, not silently count only "dining"
bill = {"currency": "USD", "total": 100,
        "items": [{"name": "D", "amount": 60, "category": "dining"},
                  {"name": "D2", "amount": 40, "category": "Dining"}]}
ctx, e = reconcile(bill); ok(not e, e)
lines, e, code = ihg_voucher.run(bill, ctx, {"voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))
ok(not any("Vouchers to use" in l for l in lines), lines)
# Whitespace variant and configured-category variant likewise
bill["items"][1]["category"] = " dining"
ctx, _ = reconcile(bill)
lines, e, code = ihg_voucher.run(bill, ctx, {"voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))
bill["items"][1]["category"] = "Dining"
ctx, _ = reconcile(bill)
lines, e, code = ihg_voucher.run(bill, ctx,
    {"dining_category": "Dining", "voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))

# D1b: global tip_category "Dining" beside "dining" items errors in plugin
bill = {"currency": "USD", "total": 117, "tip": 17, "tip_category": "Dining",
        "items": [{"name": "D", "amount": 100, "category": "dining"}]}
ctx, e = reconcile(bill); ok(not e, e)
lines, e, code = ihg_voucher.run(bill, ctx, {"voucher_value_local": 20})
ok(any("only by case/whitespace" in x for x in e), (lines, e))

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

print(f"{passed} tests passed")
