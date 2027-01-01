import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from bill_check import check

passed = 0
def ok(cond, msg):
    global passed
    assert cond, msg
    passed += 1

# Chantilly 2026-12-31 figures: total 597.80, payable 493.10,
# 6 vouchers x EUR17.45 = 104.70 deduction (597.80-104.70=493.10).
chantilly = {
    "currency": "EUR", "total": 597.80, "payable": 493.10,
    "items": [
        {"name": "Room+city tax", "amount": 419.55, "category": "other"},
        {"name": "Dining", "amount": 110.00, "category": "dining"},
        {"name": "Other charges", "amount": 68.25, "category": "other"},
    ],
    "voucher_value_local": 17.45, "expected_vouchers": 6,
}
r, e = check(chantilly)
ok(not e, e)
ok(r["aligned"] and r["vouchers"] == 6, r)  # 110/17.45=6.30 -> floor

# Misalignment must FAIL
bad = dict(chantilly, total=600.00)
r, e = check(bad)
ok(e and not r["aligned"], (r, e))

# Ambassador: InterContinental, credit not shown -> deduct US$20 equiv first
amb = {
    "currency": "EUR", "total": 200,
    "items": [{"name": "Dinner", "amount": 200, "category": "dining", "tip": 0}],
    "ambassador": {"intercontinental": True, "credit_shown": False, "usd_rate": 0.9},
}
r, e = check(amb)
ok(not e, e)
ok(r["remind_ambassador"] and str(r["credit_local"]) == "18.00", r)
ok(r["vouchers"] == 10, r)  # (200-18)/18=10.11 -> 10

# Credit already shown -> no deduction
amb2 = dict(amb, ambassador={"intercontinental": True, "credit_shown": True, "usd_rate": 0.9})
r, e = check(amb2)
ok(not r["remind_ambassador"] and r["vouchers"] == 11, r)  # 200/18=11.11

# Rounding bands: voucher=20 local
def band(dining):
    b = {"currency": "USD", "total": dining,
         "items": [{"name": "D", "amount": dining, "category": "dining"}],
         "voucher_value_local": 20}
    return check(b)[0]
ok(band(109)["vouchers"] == 5, "frac .45 down")
ok(band(110)["choice"] == (5, 6), "frac .5 choice")
ok(band(116)["choice"] == (5, 6), "frac .8 choice")
ok(band(117)["vouchers"] == 6, "frac .85 up")

# Tips count toward dining
b = {"currency": "USD", "total": 117,
     "items": [{"name": "D", "amount": 100, "category": "dining", "tip": 17}],
     "voucher_value_local": 20}
r, e = check(b)
ok(not e and r["vouchers"] == 6, (r, e))

# Payable mismatch FAILs
b = dict(chantilly, payable=490.00)
r, e = check(b)
ok(any("payable" in x for x in e), e)

# Empty items FAIL
r, e = check({"total": 1, "items": []})
ok(r is None and e, e)

print(f"{passed} tests passed")
