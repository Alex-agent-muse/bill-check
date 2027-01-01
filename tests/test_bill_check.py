import sys, os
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
ok(str(ctx["category_totals"]["dining"]) == "110.00", ctx)

# Misalignment FAILs in core, no plugin needed
ctx, e = reconcile(dict(chantilly, total=600.00))
ok(e and not ctx["aligned"], (ctx, e))

# Core is category-agnostic
ctx, e = reconcile({"total": 10, "items": [{"name": "x", "amount": 10, "category": "spa"}]})
ok(not e and str(ctx["category_totals"]["spa"]) == "10.00", (ctx, e))

# Empty items FAIL
ctx, e = reconcile({"total": 1, "items": []})
ok(ctx is None and e, e)

# Plugin discovery
ok(load_plugin("ihg_voucher") is not None, "plugin load")
ok(load_plugin("nope") is None, "missing plugin")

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

print(f"{passed} tests passed")
