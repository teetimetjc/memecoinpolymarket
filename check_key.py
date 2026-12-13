"""Confirms the Kalshi API key works: prints your balance and resting orders. Places nothing."""
import lip_maker as L

k = L.Kalshi(True)
b = k.req("GET", "/portfolio/balance", auth=True)
bal = b.get("balance_dollars") or (b.get("balance", 0) / 100)
o = k.req("GET", "/portfolio/orders", {"status": "resting", "limit": 200}, auth=True).get("orders", [])
print(f"KALSHI KEY WORKS. Cash balance ${float(bal):.2f}; resting orders: {len(o)}")
