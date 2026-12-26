# Pending change for Tuesday Dec 29 (dynamic 80% budget + resume fix + weekly review)

Apply with: `sed -n "/^```diff$/,/^```$/p" docs/pending_tuesday.md | sed "1d;\$d" | git apply`

```diff
diff --git a/lip_maker.py b/lip_maker.py
index 69b3d60..c0b40d6 100644
--- a/lip_maker.py
+++ b/lip_maker.py
@@ -31,7 +31,7 @@ import requests
 HOST = "https://api.elections.kalshi.com"
 API = "/trade-api/v2"
 SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"
-CONTROL, LOGTAB, HEALTH = "LIP Control", "LIP Log", "LIP Health"
+CONTROL, LOGTAB, HEALTH, REVIEW = "LIP Control", "LIP Log", "LIP Health", "Weekly Review"
 
 
 def now():
@@ -230,7 +230,7 @@ class Sheet:
                 self.creds, _ = google.auth.default(scopes=scopes)
             self.Request = Request
             have = {s["properties"]["title"] for s in self._api("GET", "", params={"fields": "sheets.properties.title"})["sheets"]}
-            for tab in (CONTROL, LOGTAB, HEALTH):
+            for tab in (CONTROL, LOGTAB, HEALTH, REVIEW):
                 if tab not in have:
                     self._api("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": tab}}}]})
                     if tab == CONTROL:
@@ -666,6 +666,50 @@ class Bot:
         out.sort(reverse=True)
         return [t for _, t in out[:self.a.auto_top]]
 
+    def shadow_add(self, t, ev, ours):
+        """Weekly review: what each checked market would have earned by our own math, with the same money,
+        accumulated over its reward week. Compared with Kalshi's real payout for the market we were in."""
+        sh = self.notify.state.setdefault("shadow", {})
+        m = ev["meta"]
+        key = f"{t}|{m.get('program_id', '')}"
+        e = sh.setdefault(key, {"t": t, "end": m.get("program_end", ""), "est": 0.0, "last": now(), "ours": False})
+        dt = min(now() - e["last"], 3600.0)
+        e["est"] = round(e["est"] + ev["share"] * m.get("reward_day", 0) * dt / 86400, 4)
+        e["last"], e["ours"] = now(), e["ours"] or ours
+
+    def review_flush(self):
+        """When a reward week has ended, write one row per market checked that week to the Weekly Review tab."""
+        sh = self.notify.state.get("shadow", {})
+        done = []
+        for key, e in sh.items():
+            try:
+                end = datetime.fromisoformat(e["end"].replace("Z", "+00:00")).timestamp()
+            except Exception:
+                done.append(key)
+                continue
+            if now() > end + 3600:
+                done.append(key)
+        rows = []
+        for key in done:
+            e = sh.pop(key)
+            prog = key.split("|", 1)[1]
+            our_acc = self.notify.state.get("accrued", {}).get(key, "") if e.get("ours") else ""
+            if e["est"] >= 0.25 or e.get("ours"):
+                rows.append([e["end"][:16], e["t"], "yes" if e.get("ours") else "", round(e["est"], 2),
+                             round(our_acc, 2) if our_acc != "" else "", "", prog])
+        if rows:
+            rows.sort(key=lambda r: -r[3])
+            self.log("*", "weekly-review", f"{len(rows)} markets; best by our math: {rows[0][1]} ${rows[0][3]:.2f}")
+            if self.sheet and self.sheet.ok:
+                try:
+                    if not self.notify.state.get("review_header"):
+                        rows.insert(0, ["week_end_utc", "market", "ours", "est_by_our_math", "bot_accrued_est",
+                                        "actual_paid (fill in)", "program_id"])
+                        self.notify.state["review_header"] = True
+                    self.sheet.append(REVIEW, rows)
+                except Exception as ex:
+                    self.log("*", "review-error", repr(ex)[:150])
+
     def add_market(self, t, n, meta):
         if t not in self.a.markets:
             self.a.markets.append(t)
@@ -714,6 +758,7 @@ class Bot:
             if ev is None:
                 continue
             report.append(f"{t} ${ev['future']:.2f} ({ev['share']:.1%}, {ev['n']}/side)")
+            self.shadow_add(t, ev, t == focus)
             if t == focus:
                 cur = ev
             elif best is None or ev["future"] > best[1]["future"]:
@@ -746,6 +791,19 @@ class Bot:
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
@@ -801,7 +859,10 @@ class Bot:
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
@@ -827,6 +888,7 @@ class Bot:
                 try:
                     cash, pv = self.k.account_value()
                     self.account = (cash, pv)
+                    self.resize_budget(cash + pv)
                     if cash + pv < self.a.account_floor:
                         open(self.a.floor_file, "w").write(f"{iso()} account ${cash + pv:.2f} < floor ${self.a.account_floor:.2f}\n")
                 except Exception as e:
@@ -841,6 +903,9 @@ class Bot:
             if self.a.live:
                 self.remind()
                 self.balance_report()
+                if now() - getattr(self, "_last_review", 0) > 3600:
+                    self._last_review = now()
+                    self.review_flush()
             try:
                 self.auto_pick(state)
             except Exception as e:
@@ -879,6 +944,8 @@ def main():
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
