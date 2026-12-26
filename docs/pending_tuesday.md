# Pending change for Tuesday Dec 29 (dynamic 80% budget + resume fix)

Apply with: `sed -n "/^```diff$/,/^```$/p" docs/pending_tuesday.md | sed "1d;\$d" | git apply`

```diff
diff --git a/lip_maker.py b/lip_maker.py
index 69b3d60..23579c5 100644
--- a/lip_maker.py
+++ b/lip_maker.py
@@ -746,6 +746,19 @@ class Bot:
         self.log(t, "auto-pick", msg + (f" (left {focus})" if focus else ""))
         self.notify.once(f"pick-{t}-{int(now())}", "Kalshi bot picked a market", msg)
 
+    def resize_budget(self, value):
+        """--budget-pct: the TOTAL cap follows the account (winnings get reinvested, a drawdown shrinks it).
+        Only moves when the change is >= $2 so orders aren't reshuffled on every price wiggle."""
+        if not self.a.budget_pct:
+            return
+        want = round(self.a.budget_pct * value, 2)
+        if self.a.budget_cap:
+            want = min(want, self.a.budget_cap)
+        if abs(want - self.a.max_dollars) >= 2.0:
+            self.log("*", "budget", f"account ${value:.2f} -> total cap ${self.a.max_dollars:.2f} -> ${want:.2f}")
+            self.a.max_dollars = want
+            self._last_pick = 0.0      # let the picker resize the focus market now
+
     def balance_report(self):
         """Hourly: raw balance per shard into the log, to see where cash actually sits."""
         if now() - getattr(self, "_last_bal", 0) < 3600:
@@ -801,7 +814,10 @@ class Bot:
         self.log("*", "start", f"markets={self.a.markets} contracts={self.a.per_market or self.a.contracts} max_dollars={self.a.max_dollars} "
                                f"max_unpaired_loss={self.a.max_unpaired_loss} max_day_loss={self.a.max_day_loss}")
         focus = self.notify.state.get("focus") if self.a.auto else None
-        if focus and focus not in self.a.markets:
+        if focus and focus in self.a.markets and self.notify.state.get("focus_n"):
+            self.a.per_market[focus] = float(self.notify.state["focus_n"])
+            self.log(focus, "auto-resume", f"focus market, {self.notify.state['focus_n']} per side")
+        elif focus and focus not in self.a.markets:
             try:
                 self.add_market(focus, self.notify.state.get("focus_n", 0), self.meta_for(focus))
                 self.log(focus, "auto-resume", f"focus market, {self.notify.state.get('focus_n', 0)} per side")
@@ -827,6 +843,7 @@ class Bot:
                 try:
                     cash, pv = self.k.account_value()
                     self.account = (cash, pv)
+                    self.resize_budget(cash + pv)
                     if cash + pv < self.a.account_floor:
                         open(self.a.floor_file, "w").write(f"{iso()} account ${cash + pv:.2f} < floor ${self.a.account_floor:.2f}\n")
                 except Exception as e:
@@ -879,6 +896,8 @@ def main():
                          "(rolls forward weekly)")
     ap.add_argument("--min-payout", type=float, default=2.0,
                     help="don't quote a market whose projected payout this program is below this ($1 Kalshi minimum + margin)")
+    ap.add_argument("--budget-pct", type=float, default=0, help="if set (e.g. 0.8), the TOTAL cap = this share of the account value, updated as it grows or shrinks")
+    ap.add_argument("--budget-cap", type=float, default=0, help="optional hard ceiling for the dynamic cap (0 = none)")
     ap.add_argument("--auto", action="store_true", help="auto-pick ONE focus market with all spare money")
     ap.add_argument("--auto-scan", default="/home/bot/data/rewards_scan.csv", help="rewards_scan.py output to pick from")
     ap.add_argument("--auto-every", type=float, default=30, help="minutes between picks")
diff --git a/vm/lip_settings.env b/vm/lip_settings.env
index 31b75af..14fd2c0 100644
--- a/vm/lip_settings.env
+++ b/vm/lip_settings.env
@@ -2,4 +2,4 @@
 # The VM checks GitHub every 5 minutes; when this file (or the code) changes it restarts the bot.
 # Hard limits: --max-dollars (total committed), --max-unpaired-loss (per market), --max-day-loss
 # (per market and all markets together), --account-floor (stop everything below this account value).
-LIP_ARGS=--markets KXMLBOPENINGDAY-27-27APR30:0,KXMLBCBATERMS-27DEC01CAP-YES:15 --max-dollars 56 --max-unpaired-loss 5 --max-day-loss 10 --account-floor 55 --location-expires 2026-12-26T11:17:00-06:00 --auto --live
+LIP_ARGS=--markets KXMLBOPENINGDAY-27-27APR30:0,KXMLBCBATERMS-27DEC01CAP-YES:15 --max-dollars 56 --max-unpaired-loss 5 --max-day-loss 10 --account-floor 55 --location-expires 2026-12-26T11:17:00-06:00 --budget-pct 0.8 --auto --live
```
