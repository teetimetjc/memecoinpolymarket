"""Kalshi liquidity-rewards market maker for a SMALL account.

Keeps one resting buy-YES and one resting buy-NO order in each chosen market, priced at the
reward program's Reference Price (full credit under Kalshi's Liquidity Incentive rules, usually
a tick or two behind the front of the queue). Earns rewards for resting; if both sides fill the
pair pays $1 for less than $1.

SAFETY
- Default mode is DRY: reads public data and logs what it WOULD do. Live needs --live, an API key
  on disk, AND the sheet's "LIP Control" tab set to RUNNING (it starts HALTED).
- Hard caps: contracts per side, total dollars committed, loss per market (one-sided fills),
  loss per day. Any breach: cancel everything in that market (or all) and stop it for the day.
- Volatility pause: if the YES midpoint moves 5c+ within 5 minutes, cancel and wait 15 minutes.
- post_only orders: never takes liquidity when placing; only a stop-loss exit takes.
- Kill switch: set "LIP Control"!B1 to HALTED and every order is canceled within ~30 s.

    python lip_maker.py --markets KXGTAONLINE-GTA6ONLINE-28 --contracts 35            # dry run
    KALSHI_KEY_ID=... KALSHI_KEY_FILE=/home/bot/kalshi.key python lip_maker.py --live ...
"""
import argparse
import base64
import json
import os
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone

import requests

HOST = "https://api.elections.kalshi.com"
API = "/trade-api/v2"
SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"
CONTROL, LOGTAB, HEALTH, REVIEW = "LIP Control", "LIP Log", "LIP Health", "Weekly Review"


def now():
    return time.time()


def iso(t=None):
    return datetime.fromtimestamp(t or now(), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def money(p):
    return f"{p:.4f}"


# ---------------------------------------------------------------- Kalshi client

class Kalshi:
    def __init__(self, live):
        self.s = requests.Session()
        self.live = live
        self.key = None
        if live:
            from cryptography.hazmat.primitives import serialization
            self.key_id = os.environ["KALSHI_KEY_ID"]
            with open(os.environ["KALSHI_KEY_FILE"], "rb") as fh:
                self.key = serialization.load_pem_private_key(fh.read(), password=None)

    def _sign(self, method, path):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        ts = str(int(now() * 1000))
        msg = f"{ts}{method}{path.split('?')[0]}".encode()
        if isinstance(self.key, Ed25519PrivateKey):
            sig = self.key.sign(msg)
        else:
            sig = self.key.sign(msg, padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                                 salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
        return {"KALSHI-ACCESS-KEY": self.key_id, "KALSHI-ACCESS-TIMESTAMP": ts,
                "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode()}

    def req(self, method, path, params=None, body=None, auth=False, tries=4):
        url = HOST + API + path
        delay = 1.0
        for i in range(tries):
            h = self._sign(method, API + path) if auth else {}
            try:
                r = self.s.request(method, url, params=params, json=body, headers=h, timeout=20)
            except requests.RequestException as e:
                err = repr(e)[:200]
            else:
                if r.status_code in (200, 201, 204):
                    return r.json() if r.content else {}
                err = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"{method} {path}: {err}")
            if i == tries - 1:
                raise RuntimeError(f"{method} {path}: {err}")
            time.sleep(delay)
            delay *= 2

    # public
    def market(self, t):
        return self.req("GET", f"/markets/{t}")["market"]

    def book(self, t):
        ob = self.req("GET", f"/markets/{t}/orderbook").get("orderbook_fp") or {}
        side = lambda k: [(f(p, 0), f(q, 0)) for p, q in ob.get(k) or []]
        return side("yes_dollars"), side("no_dollars")

    def program(self, t, series):
        d = self.req("GET", "/incentive_programs", {"status": "active", "type": "liquidity",
                                                    "series_ticker": series, "limit": 10000})
        best = None
        for x in d.get("incentive_programs", []):
            if x.get("market_ticker") == t and (best is None or (x.get("period_reward") or 0) > (best.get("period_reward") or 0)):
                best = x
        return best

    # private
    def resting(self, t):
        d = self.req("GET", "/portfolio/orders", {"ticker": t, "status": "resting", "limit": 200}, auth=True)
        return d.get("orders", [])

    def position(self, t):
        d = self.req("GET", "/portfolio/positions", {"ticker": t, "count_filter": "position"}, auth=True)
        for p in d.get("market_positions", []):
            if p.get("ticker") == t:
                return f(p.get("position_fp"), 0), f(p.get("market_exposure_dollars"), 0), f(p.get("realized_pnl_dollars"), 0), f(p.get("fees_paid_dollars"), 0)
        return 0.0, 0.0, 0.0, 0.0

    def account_value(self):
        b = self.req("GET", "/portfolio/balance", auth=True)
        cash = f(b.get("balance_dollars"))
        if cash is None:
            cash = (b.get("balance") or 0) / 100
        pv = f(b.get("portfolio_value_dollars"))
        if pv is None:
            pv = (b.get("portfolio_value") or 0) / 100
        return cash, pv

    def shard_balances(self):
        """{exchange_index: available dollars} for every shard."""
        b = self.req("GET", "/portfolio/balance", auth=True)
        return {int(x["exchange_index"]): f(x.get("balance"), 0.0) for x in b.get("balance_breakdown") or []}

    def shard_cash(self, idx):
        b = self.req("GET", "/portfolio/balance", {"exchange_index": idx, "subaccount": 0}, auth=True)
        cash = f(b.get("balance_dollars"))
        return cash if cash is not None else (b.get("balance") or 0) / 100

    def transfer(self, src, dst, dollars):
        """Move cash between exchange shards (Kalshi runs e.g. baseball on its own shard)."""
        body = {"source": "event_contract", "destination": "event_contract", "amount": int(round(dollars * 10000)),
                "source_exchange_shard": src, "destination_exchange_shard": dst,
                "client_transfer_id": str(uuid.uuid4())}
        return self.req("POST", "/portfolio/intra_exchange_instance_transfer", body=body, auth=True, tries=1)

    def create(self, t, side, price, count, post_only=True, tif="good_till_canceled", reduce_only=False):
        body = {"ticker": t, "side": side, "price": money(price), "count": f"{count:.2f}",
                "time_in_force": tif, "self_trade_prevention_type": "maker",
                "client_order_id": f"lip-{uuid.uuid4().hex[:20]}", "cancel_order_on_pause": True}
        if post_only:
            body["post_only"] = True
        if reduce_only:
            body["reduce_only"] = True
        return self.req("POST", "/portfolio/events/orders", body=body, auth=True, tries=1)

    def amend(self, o, t, price, total_count):
        body = {"ticker": t, "side": o["book_side"], "price": money(price), "count": f"{total_count:.2f}"}
        return self.req("POST", f"/portfolio/events/orders/{o['order_id']}/amend", body=body, auth=True, tries=1)

    def cancel(self, o, t):
        return self.req("DELETE", f"/portfolio/events/orders/{o['order_id']}", {"market_ticker": t}, auth=True)


# ---------------------------------------------------------------- reward math (Kalshi's published rules)

def reference(levels, target, mine=()):
    """Walk down bids (excluding our own size); Reference = first level where cumulative >= target/5.
    Returns (ref_price, reached_target, best_bid)."""
    own = {}
    for p, q in mine:
        own[round(p, 4)] = own.get(round(p, 4), 0) + q
    lv = sorted(((p, q - own.get(round(p, 4), 0)) for p, q in levels), reverse=True)
    lv = [(p, q) for p, q in lv if q > 0]
    if not lv:
        return None, False, None
    cum, ref = 0.0, None
    for p, q in lv:
        cum += q
        if ref is None and cum >= target / 5:
            ref = p
    return ref, cum >= target, lv[0][0]


def others_score(levels, target, df, tick, mine=()):
    """Qualifying score of everyone else's bids on one side (Kalshi LIP rules), our own size removed."""
    from rewards_scan import side_score
    own = {}
    for p, q in mine:
        own[round(p, 4)] = own.get(round(p, 4), 0) + q
    lv = [(p, q - own.get(round(p, 4), 0)) for p, q in levels]
    ok, ref, raw, best, ahead = side_score([(p, q) for p, q in lv if q > 0], target, df, tick)
    return raw


def my_share(want, price, ref, others, df, tick):
    if want < 1 or ref is None:
        return 0.0
    mine = want * df ** max(0, round((ref - price) / tick))
    return mine / (others + mine)


# ---------------------------------------------------------------- sheet

class Sheet:
    def __init__(self):
        self.ok = False
        try:
            import google.auth
            from google.auth.transport.requests import Request
            scopes = ["https://www.googleapis.com/auth/spreadsheets"]
            raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
            if raw:
                from google.oauth2 import service_account
                self.creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
            else:
                self.creds, _ = google.auth.default(scopes=scopes)
            self.Request = Request
            have = {s["properties"]["title"] for s in self._api("GET", "", params={"fields": "sheets.properties.title"})["sheets"]}
            for tab in (CONTROL, LOGTAB, HEALTH, REVIEW):
                if tab not in have:
                    self._api("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": tab}}}]})
                    if tab == CONTROL:
                        self.put(CONTROL, [["State", "HALTED", "Type RUNNING to let the LIVE bot trade; HALTED cancels all orders within ~30s"],
                                           ["Note", "", "Dry runs ignore this cell"]])
                    if tab == LOGTAB:
                        self.append(LOGTAB, [["utc", "mode", "market", "event", "detail"]])
            self.ok = True
        except Exception as e:
            print(iso(), "sheet disabled:", repr(e)[:300], flush=True)

    def _api(self, method, path, **kw):
        if not self.creds.valid:
            self.creds.refresh(self.Request())
        r = requests.request(method, f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}{path}",
                             headers={"Authorization": f"Bearer {self.creds.token}"}, timeout=60, **kw)
        r.raise_for_status()
        return r.json()

    def append(self, tab, rows):
        rng = requests.utils.quote(f"'{tab}'!A1", safe="")
        self._api("POST", f"/values/{rng}:append", params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"}, json={"values": rows})

    def put(self, tab, rows):
        rng = requests.utils.quote(f"'{tab}'!A1", safe="")
        self._api("PUT", f"/values/{rng}", params={"valueInputOption": "RAW"}, json={"values": rows})

    def state(self):
        rng = requests.utils.quote(f"'{CONTROL}'!B1", safe="")
        v = self._api("GET", f"/values/{rng}").get("values", [[""]])
        return str(v[0][0]).strip().upper() if v and v[0] else ""


# ---------------------------------------------------------------- phone alerts (Pushover)

class Notify:
    """Pushover alerts. Keys come from PUSHOVER_USER / PUSHOVER_TOKEN (set in /home/bot/lip.env)."""
    STATE = "notify_state.json"

    def __init__(self):
        self.user, self.token = os.environ.get("PUSHOVER_USER", ""), os.environ.get("PUSHOVER_TOKEN", "")
        try:
            self.state = json.load(open(self.STATE))
        except Exception:
            self.state = {}

    def ok(self):
        return bool(self.user and self.token)

    def once(self, key, title, msg, priority=0, every=None):
        """Send unless `key` was already sent (or sent less than `every` seconds ago)."""
        last = self.state.get(key)
        if last and (every is None or now() - last < every):
            return
        if not self.ok():
            return
        try:
            r = requests.post("https://api.pushover.net/1/messages.json", timeout=20,
                              data={"token": self.token, "user": self.user, "title": title,
                                    "message": msg, "priority": priority})
            if r.status_code != 200:
                print(iso(), "pushover failed", r.status_code, r.text[:150], flush=True)
                return
        except requests.RequestException as e:
            print(iso(), "pushover failed", repr(e)[:150], flush=True)
            return
        self.state[key] = now()
        self.save()

    def save(self):
        try:
            json.dump(self.state, open(self.STATE, "w"))
        except OSError:
            pass


def location_deadline(first, t):
    """Kalshi's API location check lasts a week: roll the known expiry forward 7 days at a time."""
    if not first:
        return None
    d = datetime.fromisoformat(first).timestamp()
    while d < t - 3 * 3600:
        d += 7 * 86400
    return d


# ---------------------------------------------------------------- the bot

class Bot:
    def __init__(self, a):
        self.a = a
        self.k = Kalshi(a.live)
        self.sheet = Sheet() if not a.no_sheet else None
        self.mode = "LIVE" if a.live else "DRY"
        self.mids = {t: [] for t in a.markets}          # (ts, mid) history for the volatility guard
        self.paused_until = {t: 0.0 for t in a.markets}
        self.stopped = {}                                # market -> reason (until next UTC day)
        self.day = datetime.now(timezone.utc).date()
        self.day_start_pnl = {}
        self.meta = {}
        self.last_program = 0.0
        self.status = {}
        self.notify = Notify()
        self.held = {}                                   # market -> $ of our orders resting now
        self.order_value = {}                            # market -> $ of wanted orders not yet resting
        self.committed = {}                              # market -> $ in positions + new-money orders
        self._last_pick = now() - a.auto_every * 60 + 60  # first auto-pick after 1 minute (commitments known)

    def log(self, market, event, detail=""):
        key = (market, event, str(detail))
        seen = self.__dict__.setdefault("_seen", {})
        if now() - seen.get(key, 0) < 600:   # don't repeat the same line within 10 minutes
            return
        seen[key] = now()
        print(iso(), self.mode, market, event, detail, flush=True)
        low = str(detail).lower()
        if self.mode == "LIVE" and "error" in event and any(w in low for w in
                ("http 401", "http 403", "locat", "verif", "geo", "unauthorized", "forbidden")):
            self.notify.once("auth-error", "Kalshi bot: action needed",
                             f"Kalshi is refusing the bot ({event}). Re-verify your location in the Kalshi app. "
                             f"Detail: {str(detail)[:200]}", priority=1, every=6 * 3600)
        if self.sheet and self.sheet.ok:
            try:
                self.sheet.append(LOGTAB, [[iso(), self.mode, market, event, str(detail)[:400]]])
            except Exception as e:
                print(iso(), "sheet log failed", repr(e)[:150], flush=True)

    def meta_for(self, t):
        m = self.k.market(t)
        series = m.get("series_ticker") or t.split("-")[0]
        prog = self.k.program(t, series)
        steps = [f(r.get("step")) for r in m.get("price_ranges") or [] if f(r.get("step"))]
        return {"status": m.get("status"), "shard": int(m.get("exchange_index") or 0), "tick": min(steps) if steps else 0.01,
                                "target": f((prog or {}).get("target_size_fp")),
                                "reward_day": ((prog or {}).get("period_reward") or 0) / 10000 /
                                max((datetime.fromisoformat(prog["end_date"].replace("Z", "+00:00")).timestamp() -
                                     datetime.fromisoformat(prog["start_date"].replace("Z", "+00:00")).timestamp()) / 86400, 1 / 24) if prog else 0,
                                "program_end": (prog or {}).get("end_date", ""),
                                "program_id": (prog or {}).get("id", ""),
                                "df": ((prog or {}).get("discount_factor_bps") or 10000) / 10000}

    def refresh_meta(self):
        for t in self.a.markets:
            try:
                new = self.meta_for(t)
                old = (self.meta.get(t) or {}).get("program_id")
                if old and old != new.get("program_id"):
                    self.program_ended(t, old)
                self.meta[t] = new
            except Exception as e:
                self.log(t, "meta-error", repr(e)[:200])
        self.last_program = now()

    def program_ended(self, t, prog):
        """A reward week ended: record what we estimate Kalshi owes, to compare with the real payout."""
        est = self.notify.state.get("accrued", {}).get(f"{t}|{prog}", 0.0)
        verdict = "should pay" if est >= 1 else "under Kalshi's $1 minimum, expect $0"
        self.log(t, "program-ended", f"program {prog}: our estimate ${est:.2f} ({verdict})")
        self.notify.once(f"ended-{t}-{prog}", "Kalshi reward week ended",
                         f"{t}: bot estimates ${est:.2f} earned ({verdict}). Kalshi usually pays within hours.")

    def cancel_all(self, t, why):
        if not self.a.live:
            self.log(t, "would-cancel-all", why)
            return
        try:
            for o in self.k.resting(t):
                self.k.cancel(o, t)
            self.log(t, "canceled-all", why)
        except Exception as e:
            self.log(t, "cancel-error", repr(e)[:200])

    def step(self, t, allowed):
        m = self.meta.get(t) or {}
        st = self.status.setdefault(t, {})
        if t in self.stopped:
            st.update(state=f"stopped: {self.stopped[t]}")
            return
        if not allowed:
            self.cancel_all(t, "control cell is not RUNNING")
            st.update(state="halted by control cell")
            return
        unwind = False
        if m.get("status") not in ("active", "open") or not m.get("target"):
            held = self.k.position(t)[0] if (self.a.live and m.get("status") in ("active", "open")) else 0.0
            if not held:
                self.cancel_all(t, f"market status {m.get('status')} / no active reward program")
                st.update(state="no program or market closed")
                return
            unwind = True       # rewards ended but we still hold a position: keep pairing it off + loss limits
            m = dict(m, target=m.get("target") or 100.0)
        yes, no = self.k.book(t)
        orders = self.k.resting(t) if self.a.live else []
        my_yes = [(f(o["yes_price_dollars"]), f(o["remaining_count_fp"], 0)) for o in orders if o["book_side"] == "bid"]
        my_no = [(round(1 - f(o["yes_price_dollars"]), 4), f(o["remaining_count_fp"], 0)) for o in orders if o["book_side"] == "ask"]
        ref_y, ok_y, best_y = reference(yes, m["target"], my_yes)
        ref_n, ok_n, best_n = reference(no, m["target"], my_no)
        if best_y is None or best_n is None or ref_y is None or ref_n is None:
            self.cancel_all(t, "book too thin")
            st.update(state="book too thin")
            return
        mid = (best_y + (1 - best_n)) / 2
        h = self.mids[t]
        h.append((now(), mid))
        while h and now() - h[0][0] > self.a.vol_window * 60:
            h.pop(0)
        swing = max(x for _, x in h) - min(x for _, x in h)
        if swing >= self.a.vol_move:
            self.paused_until[t] = now() + self.a.vol_pause * 60
            self.mids[t] = []
            self.cancel_all(t, f"price swung {swing:.3f} in {self.a.vol_window} min; pausing {self.a.vol_pause} min")

        # inventory and loss checks
        pos, exposure, realized, fees = self.k.position(t) if self.a.live else (0.0, 0.0, 0.0, 0.0)
        unreal = 0.0
        if pos > 0:      # long YES; exit value = best YES bid
            unreal = pos * best_y - exposure
        elif pos < 0:    # long NO; exit value = best NO bid
            unreal = -pos * best_n - exposure
        pnl = realized - fees + unreal
        self.day_start_pnl.setdefault(t, pnl)
        day_pnl = pnl - self.day_start_pnl[t]
        st.update(position=pos, exposure=round(exposure, 2), unrealized=round(unreal, 2), realized=round(realized, 2),
                  day_pnl=round(day_pnl, 2), ref_yes=ref_y, ref_no=ref_n, best_yes=best_y, best_no=best_n,
                  target_met_without_us=int(ok_y and ok_n), reward_day=round(m.get("reward_day", 0), 2))
        total_day = day_pnl + sum(float(self.status.get(x, {}).get("day_pnl") or 0)
                                  for x in self.a.markets if x != t)
        if total_day <= -self.a.max_day_loss and t not in self.stopped:
            for x in self.a.markets:     # total daily loss across ALL markets: stop everything for the day
                if x != t:
                    self.cancel_all(x, f"total daily loss {total_day:.2f}")
                    self.stopped[x] = f"total daily loss {total_day:.2f}"
        if unreal <= -self.a.max_unpaired_loss or day_pnl <= -self.a.max_day_loss or total_day <= -self.a.max_day_loss:
            why = f"loss limit: unrealized {unreal:.2f}, today {day_pnl:.2f}, all markets today {total_day:.2f}"
            self.cancel_all(t, why)
            if self.a.live and pos != 0:
                try:  # exit the one-sided position at the current best price (takes liquidity)
                    if pos > 0:
                        r = self.k.create(t, "ask", best_y, abs(pos), post_only=False, tif="immediate_or_cancel", reduce_only=True)
                    else:
                        r = self.k.create(t, "bid", round(1 - best_n, 4), abs(pos), post_only=False, tif="immediate_or_cancel", reduce_only=True)
                    self.log(t, "exit", f"sold {r.get('fill_count')} of {abs(pos)}")
                except Exception as e:
                    self.log(t, "exit-error", repr(e)[:200])
            self.stopped[t] = why
            st.update(state=f"stopped: {why}")
            return

        # volatility pause: no quoting, but the loss checks above still ran (a fast move is exactly when they matter)
        if now() < self.paused_until[t]:
            st.update(state=f"volatility pause until {iso(self.paused_until[t])}")
            return

        # desired orders: N per side, minus what we already hold on that side
        n = 0.0 if unwind else self.a.per_market.get(t, self.a.contracts)
        want_y = max(0.0, n - max(pos, 0))
        want_n = max(0.0, n - max(-pos, 0))
        if pos > 0:      # always offer to pair off a one-sided position (locks in YES+NO = $1)
            want_n = max(want_n, pos)
        elif pos < 0:
            want_y = max(want_y, -pos)
        tick = m["tick"]
        p_y = min(ref_y, round(1 - best_n - tick, 4))   # never at/through the YES ask
        p_n = min(ref_n, round(1 - best_y - tick, 4))   # never at/through the NO ask
        # $1-minimum guard: project this program's payout (accrued so far + current share for the time left).
        # Below --min-payout: don't quote (only pair off / protect a position we already hold).
        df_, prog = m.get("df", 1.0), m.get("program_id", "")
        oth_y = others_score(yes, m["target"], df_, tick, my_yes)
        oth_n = others_score(no, m["target"], df_, tick, my_no)
        rate = lambda wy, wn: 0.5 * (my_share(wy, p_y, ref_y, oth_y, df_, tick) +
                                     my_share(wn, p_n, ref_n, oth_n, df_, tick)) * m.get("reward_day", 0) / 86400
        acc = self.notify.state.setdefault("accrued", {})
        key = f"{t}|{prog}"
        last = self.__dict__.setdefault("_acc_t", {}).get(key)
        if last and ok_y and ok_n:      # snapshots only pay when the whole book reaches target on both sides
            acc[key] = acc.get(key, 0.0) + rate(sum(q for _, q in my_yes), sum(q for _, q in my_no)) * (now() - last)
        self._acc_t[key] = now()
        left = 0.0
        if m.get("program_end"):
            left = max(0.0, datetime.fromisoformat(m["program_end"].replace("Z", "+00:00")).timestamp() - now())
        projected = acc.get(key, 0.0) + rate(want_y, want_n) * left
        skipped = self.__dict__.setdefault("_skip", {})
        need = self.a.min_payout * (1.25 if skipped.get(key) else 1.0)   # hysteresis: no flip-flopping
        if self.a.auto and t == self.notify.state.get("focus"):
            need = self.a.stay_min      # already in it: keep quoting while the week still clears Kalshi's $1 minimum
        if not unwind and n > 0 and projected < need:
            skipped[key] = True
            want_y, want_n = (0.0, abs(pos)) if pos > 0 else (abs(pos), 0.0)
            lastlog = self.__dict__.setdefault("_skiplog", {})
            if now() - lastlog.get(key, 0) > 1800:
                lastlog[key] = now()
                self.log(t, "skip", f"projected payout ${projected:.2f} < ${need:.2f} this program "
                                    f"(accrued ${acc.get(key, 0):.2f}, {left / 3600:.0f}h left); not quoting")
        else:
            skipped.pop(key, None)
        st.update(projected=round(projected, 2), accrued=round(acc.get(key, 0.0), 2))

        # pairing-off orders need no new money; everything else counts against the TOTAL cap
        red_y, red_n = min(want_y, max(-pos, 0)), min(want_n, max(pos, 0))
        new_cost = (want_y - red_y) * p_y + (want_n - red_n) * p_n
        others = sum(v for x, v in self.committed.items() if x != t)
        room = self.a.max_dollars - others - exposure
        if new_cost > room:
            scale = max(0.0, room) / max(new_cost, 1e-9)
            want_y = red_y + float(int((want_y - red_y) * scale))
            want_n = red_n + float(int((want_n - red_n) * scale))
        held = sum(f(o["remaining_count_fp"], 0) * (f(o["yes_price_dollars"]) if o["book_side"] == "bid"
                   else 1 - f(o["yes_price_dollars"])) for o in orders)
        self.order_value[t] = max(0.0, want_y * p_y + want_n * p_n - held)   # $ of orders not yet resting
        self.held[t] = held
        self.committed[t] = exposure + (want_y - red_y) * p_y + (want_n - red_n) * p_n
        st.update(state="quoting", want_yes=f"{want_y:.0f} @ {p_y:.2f}", want_no=f"{want_n:.0f} @ {p_n:.2f}")
        self.sync(t, "bid", p_y, want_y, [o for o in orders if o["book_side"] == "bid"])
        self.sync(t, "ask", round(1 - p_n, 4), want_n, [o for o in orders if o["book_side"] == "ask"])

    def sync(self, t, side, yes_price, want, mine):
        """Make our resting orders on one side equal to `want` contracts at `yes_price`."""
        label = "YES" if side == "bid" else "NO"
        show = yes_price if side == "bid" else 1 - yes_price
        if not self.a.live:
            key = (t, side)
            last = getattr(self, "_dry", {}).get(key)
            if last != (round(yes_price, 4), want):
                self.__dict__.setdefault("_dry", {})[key] = (round(yes_price, 4), want)
                self.log(t, "would-quote", f"buy {label} {want:.0f} @ {show:.2f}")
            return
        try:
            for extra in mine[1:]:
                self.k.cancel(extra, t)
            o = mine[0] if mine else None
            if want < 1:
                if o:
                    self.k.cancel(o, t)
                    self.log(t, "cancel", f"{label} (nothing wanted)")
                return
            if o is None:
                r = self.k.create(t, side, yes_price, want)
                self.log(t, "place", f"buy {label} {want:.0f} @ {show:.2f} -> resting {r.get('remaining_count')}")
                return
            cur_p, rem, filled = f(o["yes_price_dollars"]), f(o["remaining_count_fp"], 0), f(o["fill_count_fp"], 0)
            if abs(cur_p - yes_price) > 1e-6 or abs(rem - want) >= 1:
                self.k.amend(o, t, yes_price, filled + want)
                self.log(t, "amend", f"{label} {rem:.0f}@{(cur_p if side == 'bid' else 1 - cur_p):.2f} -> {want:.0f}@{show:.2f}")
        except Exception as e:
            self.log(t, "order-error", f"{label}: {repr(e)[:250]}")
            if "insufficient" in repr(e) and want >= 1:
                dst = (self.meta.get(t) or {}).get("shard", 0)   # fund every market on this shard at once
                self.fund(t, sum(v for x, v in self.order_value.items()
                                 if (self.meta.get(x) or {}).get("shard", 0) == dst))

    def fund(self, t, need):
        """Top up the market's exchange shard from shard 0 (or the other way) by just enough for `need` dollars."""
        dst = (self.meta.get(t) or {}).get("shard", 0)
        last = self.__dict__.setdefault("_funded", {})
        if now() - last.get(dst, 0) < 60:
            return
        last[dst] = now()
        try:
            bal = self.k.shard_balances()        # available cash per shard (resting orders already held back)
            have = bal.get(dst, 0.0)
            short = round(need - have + 0.50, 2)
            if short < 0.50:
                return
            for src, avail in sorted(bal.items(), key=lambda kv: -kv[1]):
                if src == dst or avail < 0.51:
                    continue
                amt = round(min(short, avail - 0.01), 2)
                try:
                    self.k.transfer(src, dst, amt)
                except Exception as e:
                    self.log(t, "fund-try", f"${amt:.2f} from shard {src}: {repr(e)[:150]}")
                    continue
                self.log(t, "fund", f"moved ${amt:.2f} from shard {src} to shard {dst} (shard had ${have:.2f}, need ${need:.2f})")
                short -= amt
                if short < 0.50:
                    return
            self.log(t, "fund-short", f"shard {dst} has ${have:.2f}, need ${need:.2f}; shards: {bal}")
        except Exception as e:
            self.log(t, "fund-error", repr(e)[:250])

    # ------------------------------------------------------------ auto-picker (one focus market)
    def evaluate(self, t, budget, band=True):
        """Live check of one market: how much would ALL of `budget` in it pay for the rest of this program?"""
        m = self.meta_for(t)
        if m["status"] not in ("active", "open") or not m["target"] or not m["program_end"]:
            return None
        yes, no = self.k.book(t)
        orders = self.k.resting(t) if (self.a.live and t in self.a.markets) else []
        my_yes = [(f(o["yes_price_dollars"]), f(o["remaining_count_fp"], 0)) for o in orders if o["book_side"] == "bid"]
        my_no = [(round(1 - f(o["yes_price_dollars"]), 4), f(o["remaining_count_fp"], 0)) for o in orders if o["book_side"] == "ask"]
        ref_y, ok_y, best_y = reference(yes, m["target"], my_yes)
        ref_n, ok_n, best_n = reference(no, m["target"], my_no)
        if not (ok_y and ok_n) or None in (ref_y, ref_n, best_y, best_n):
            return None
        tick = m["tick"]
        p_y = min(ref_y, round(1 - best_n - tick, 4))
        p_n = min(ref_n, round(1 - best_y - tick, 4))
        lo, hi = self.a.auto_min_price, 1 - self.a.auto_min_price
        if band and not (lo <= p_y <= hi and lo <= p_n <= hi):
            return None
        n = int(budget // (p_y + p_n))
        if n < 1:
            return None
        oth_y = others_score(yes, m["target"], m["df"], tick, my_yes)
        oth_n = others_score(no, m["target"], m["df"], tick, my_no)
        share = 0.5 * (my_share(n, p_y, ref_y, oth_y, m["df"], tick) + my_share(n, p_n, ref_n, oth_n, m["df"], tick))
        left = datetime.fromisoformat(m["program_end"].replace("Z", "+00:00")).timestamp() - now()
        return {"n": n, "share": share, "future": share * m["reward_day"] * max(0.0, left) / 86400,
                "left_h": left / 3600, "p_y": p_y, "p_n": p_n, "meta": m}

    def candidates(self):
        """Calm, mid-priced markets from the VM's 30-minute rewards scan, best projected week first."""
        import csv
        try:
            rows = list(csv.DictReader(open(self.a.auto_scan)))
        except Exception as e:
            self.log("*", "auto-error", f"can't read scan {self.a.auto_scan}: {repr(e)[:120]}")
            return []
        out = []
        for r in rows:
            try:
                if r["both_sides_reach_target"] != "1" or r.get("range_7d", "") == "" or r.get("max_hourly_move", "") == "":
                    continue
                series = r["ticker"].split("-", 1)[0].upper()
                if any(w and w in series for w in self.a.auto_exclude.upper().split(",")):
                    continue          # e.g. weather: a single storm forecast can jump the price overnight
                ry, rn = float(r["yes_ref"]), float(r["no_ref"])
                end = datetime.strptime(r["program_end_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
                days = (end - now()) / 86400
                if (min(ry, rn) < self.a.auto_min_price or max(ry, rn) > 1 - self.a.auto_min_price
                        or float(r["range_7d"]) > self.a.auto_max_range or float(r["max_hourly_move"]) > 0.08
                        or float(r["spread"] or 1) > 0.04 or float(r["days_to_market_close"] or 0) < self.a.auto_min_days
                        or days < 1):
                    continue
                out.append((float(r["est_usd_per_day"] or 0) * days, r["ticker"]))
            except (ValueError, KeyError):
                continue
        out.sort(reverse=True)
        return [t for _, t in out[:self.a.auto_top]]

    def shadow_add(self, t, ev, ours):
        """Weekly review: what each checked market would have earned by our own math, with the same money,
        accumulated over its reward week. Compared with Kalshi's real payout for the market we were in."""
        sh = self.notify.state.setdefault("shadow", {})
        m = ev["meta"]
        key = f"{t}|{m.get('program_id', '')}"
        e = sh.setdefault(key, {"t": t, "end": m.get("program_end", ""), "est": 0.0, "last": now(), "ours": False})
        dt = min(now() - e["last"], 3600.0)
        e["est"] = round(e["est"] + ev["share"] * m.get("reward_day", 0) * dt / 86400, 4)
        e["last"], e["ours"] = now(), e["ours"] or ours

    def review_flush(self):
        """When a reward week has ended, write one row per market checked that week to the Weekly Review tab."""
        sh = self.notify.state.get("shadow", {})
        done = []
        for key, e in sh.items():
            try:
                end = datetime.fromisoformat(e["end"].replace("Z", "+00:00")).timestamp()
            except Exception:
                done.append(key)
                continue
            if now() > end + 3600:
                done.append(key)
        rows = []
        for key in done:
            e = sh.pop(key)
            prog = key.split("|", 1)[1]
            our_acc = self.notify.state.get("accrued", {}).get(key, "") if e.get("ours") else ""
            if e["est"] >= 0.25 or e.get("ours"):
                rows.append([e["end"][:16], e["t"], "yes" if e.get("ours") else "", round(e["est"], 2),
                             round(our_acc, 2) if our_acc != "" else "", "", prog])
        if rows:
            rows.sort(key=lambda r: -r[3])
            self.log("*", "weekly-review", f"{len(rows)} markets; best by our math: {rows[0][1]} ${rows[0][3]:.2f}")
            if self.sheet and self.sheet.ok:
                try:
                    if not self.notify.state.get("review_header"):
                        rows.insert(0, ["week_end_utc", "market", "ours", "est_by_our_math", "bot_accrued_est",
                                        "actual_paid (fill in)", "program_id"])
                        self.notify.state["review_header"] = True
                    self.sheet.append(REVIEW, rows)
                except Exception as ex:
                    self.log("*", "review-error", repr(ex)[:150])

    def add_market(self, t, n, meta):
        if t not in self.a.markets:
            self.a.markets.append(t)
        self.a.per_market[t] = float(n)
        self.meta[t] = meta
        self.mids.setdefault(t, [])
        self.paused_until.setdefault(t, 0.0)

    def drop_market(self, t):
        self.cancel_all(t, "auto-picker moved to a better market")
        for d in (self.status, self.committed, self.order_value, self.held, self.mids, self.paused_until):
            d.pop(t, None)
        self.a.per_market.pop(t, None)
        if t in self.a.markets:
            self.a.markets.remove(t)

    def auto_pick(self, state):
        """Every --auto-every minutes: keep ONE focus market, the one where all our spare money earns the most
        this program week. Only joins if that projects >= --min-payout x1.25; only leaves a market once it
        holds no position (so nothing is ever stranded) and the new one is clearly better."""
        if not self.a.auto or state != "RUNNING" or now() - getattr(self, "_last_pick", 0) < self.a.auto_every * 60:
            return
        self._last_pick = now()
        focus = self.notify.state.get("focus")
        if focus and focus not in self.a.markets:          # restart: re-adopt the saved focus market
            try:
                self.add_market(focus, self.notify.state.get("focus_n", 0), self.meta_for(focus))
            except Exception as e:
                self.log(focus, "auto-error", repr(e)[:150])
        for pk in list(self.notify.state.get("parked", [])):
            try:
                flat = (not self.a.live) or self.k.position(pk)[0] == 0
            except Exception:
                continue
            if pk == focus:
                self.notify.state["parked"].remove(pk)
            elif flat:
                self.notify.state["parked"].remove(pk)
                self.drop_market(pk)
                self.log(pk, "unpark", "position closed; market dropped")
            else:
                self.a.per_market[pk] = 0.0
        pos = 0.0
        if focus and self.a.live:
            pos = self.k.position(focus)[0]
        others = sum(v for x, v in self.committed.items() if x != focus)
        budget = max(0.0, self.a.max_dollars - others)
        best, cur = None, None
        names = self.candidates()
        if focus and focus not in names:
            names.append(focus)
        report = []
        for t in names:
            try:
                ev = self.evaluate(t, budget, band=(t != focus))   # the price band only gates JOINING
            except Exception as e:
                self.log(t, "auto-error", repr(e)[:150])
                continue
            if ev is None:
                continue
            report.append(f"{t} ${ev['future']:.2f} ({ev['share']:.1%}, {ev['n']}/side)")
            self.shadow_add(t, ev, t == focus)
            if t == focus:
                cur = ev
            elif best is None or ev["future"] > best[1]["future"]:
                best = (t, ev)
        self.log("*", "auto-scan", f"budget ${budget:.2f}; " + "; ".join(report[:6]) if report else f"budget ${budget:.2f}; nothing qualifies")
        if focus:
            prog = (self.meta.get(focus) or {}).get("program_id", "")
            accrued = self.notify.state.get("accrued", {}).get(f"{focus}|{prog}", 0.0)
            # leaving a program before it reaches $1 forfeits what it accrued
            keep_value = (cur["future"] if cur else 0.0) + (accrued if accrued < 1 else 0.0)
            if cur:     # resize to the money available now
                self.a.per_market[focus] = float(cur["n"])
                self.notify.state["focus_n"] = cur["n"]
            if best is None:
                return
            # stay while this week still clears the $1 minimum with margin (what's earned so far counts)
            healthy = cur is not None and accrued + cur["future"] >= self.a.stay_min
            if healthy:       # never leave a market mid-week while its week still pays; re-decide when it ends
                self._weak = 0
                return
            # competitors' orders come and go, so one weak reading isn't enough: need 2 in a row (~1 hour)
            self._weak = getattr(self, "_weak", 0) + 1
            if self._weak < 2:
                self.log(focus, "auto-hold", f"projected ${accrued + (cur['future'] if cur else 0):.2f} < ${self.a.stay_min:.2f}; re-checking before leaving")
                return
            self._weak = 0
        if best is None or best[1]["future"] < self.a.min_payout * 1.25:
            return
        t, ev = best
        if focus and pos != 0:
            # holding contracts: don't dump them. Park the market: no new offers there, only a resting
            # order that pairs off / sells what we hold (loss limits still apply). Dropped once flat.
            self.a.per_market[focus] = 0.0
            parked = self.notify.state.setdefault("parked", [])
            if focus not in parked:
                parked.append(focus)
            self.log(focus, "park", f"holding {pos:+.0f}; moving to {t}, leaving only an exit order here")
        elif focus:
            self.drop_market(focus)
        self.add_market(t, ev["n"], ev["meta"])
        self.notify.state.update(focus=t, focus_n=ev["n"])
        self.notify.save()
        msg = (f"Now quoting {t}: {ev['n']} per side at {ev['p_y']:.3f} YES / {ev['p_n']:.3f} NO, "
               f"~{ev['share']:.1%} of the pot, projected ${ev['future']:.2f} over the {ev['left_h']:.0f}h left in this reward week.")
        self.log(t, "auto-pick", msg + (f" (left {focus})" if focus else ""))
        self.notify.once(f"pick-{t}-{int(now())}", "Kalshi bot picked a market", msg)

    def resize_budget(self, value):
        """--budget-pct: the TOTAL cap follows the account (winnings get reinvested, a drawdown shrinks it).
        Only moves when the change is >= $2 so orders aren't reshuffled on every price wiggle."""
        if not self.a.budget_pct:
            return
        want = round(self.a.budget_pct * value, 2)
        if self.a.budget_cap:
            want = min(want, self.a.budget_cap)
        if abs(want - self.a.max_dollars) >= 2.0:
            self.log("*", "budget", f"account ${value:.2f} -> total cap ${self.a.max_dollars:.2f} -> ${want:.2f}")
            self.a.max_dollars = want
            self._last_pick = 0.0      # let the picker resize the focus market now

    def balance_report(self):
        """Hourly: raw balance per shard into the log, to see where cash actually sits."""
        if now() - getattr(self, "_last_bal", 0) < 3600:
            return
        self._last_bal = now()
        try:
            raw = self.k.req("GET", "/portfolio/balance", auth=True)
            per = {i: self.k.req("GET", "/portfolio/balance", {"exchange_index": i, "subaccount": 0}, auth=True)
                   for i in sorted({0} | {(self.meta.get(x) or {}).get("shard", 0) for x in self.a.markets})}
            shards = {x: (self.meta.get(x) or {}).get("shard") for x in self.a.markets}
            self.log("*", "balances", json.dumps({"all": raw, "per_shard": per, "market_shard": shards})[:390])
        except Exception as e:
            self.log("*", "balances-error", repr(e)[:200])

    def remind(self):
        if not self.notify.ok():
            return
        self.notify.once("hello", "Kalshi bot", "Phone alerts are on. You'll get a reminder 24h and 2h before "
                         "your Kalshi location check expires.")
        d = location_deadline(self.a.location_expires, now())
        if d is None:
            return
        when = datetime.fromtimestamp(d, timezone.utc).astimezone(
            timezone(timedelta(hours=-6))).strftime("%a %b %d, %I:%M %p CST")
        for lead, label, pri in ((86400, "in 24 hours", 0), (7200, "in 2 hours", 1), (0, "NOW", 1)):
            if d - lead <= now() < d + 3 * 3600:
                self.notify.once(f"loc-{int(d)}-{lead}", "Re-verify Kalshi location",
                                 f"Your Kalshi API location check expires {label} ({when}). Open the Kalshi app "
                                 f"and re-verify your location so the bot keeps trading.", priority=pri)

    def heartbeat(self, state):
        acct = getattr(self, "account", None)
        rows = [["Updated UTC", iso(), "mode", self.mode, "control", state,
                 "cash $", round(acct[0], 2) if acct else "", "positions $", round(acct[1], 2) if acct else "",
                 "floor $", self.a.account_floor]]
        keys = ["state", "position", "exposure", "unrealized", "realized", "day_pnl", "want_yes", "want_no",
                "ref_yes", "ref_no", "best_yes", "best_no", "target_met_without_us", "reward_day", "accrued", "projected"]
        rows.append(["market"] + keys)
        for t in self.a.markets:
            s = self.status.get(t, {})
            rows.append([t] + [s.get(k, "") for k in keys])
        self.notify.save()
        print(iso(), "heartbeat", json.dumps(rows[2:]), flush=True)
        if self.sheet and self.sheet.ok:
            try:
                self.sheet.put(HEALTH, rows)
            except Exception as e:
                print(iso(), "heartbeat sheet failed", repr(e)[:150], flush=True)

    def run(self):
        stop = {"now": False}
        signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
        self.log("*", "start", f"markets={self.a.markets} contracts={self.a.per_market or self.a.contracts} max_dollars={self.a.max_dollars} "
                               f"max_unpaired_loss={self.a.max_unpaired_loss} max_day_loss={self.a.max_day_loss}")
        focus = self.notify.state.get("focus") if self.a.auto else None
        if focus and focus in self.a.markets and self.notify.state.get("focus_n"):
            self.a.per_market[focus] = float(self.notify.state["focus_n"])
            self.log(focus, "auto-resume", f"focus market, {self.notify.state['focus_n']} per side")
        elif focus and focus not in self.a.markets:
            try:
                self.add_market(focus, self.notify.state.get("focus_n", 0), self.meta_for(focus))
                self.log(focus, "auto-resume", f"focus market, {self.notify.state.get('focus_n', 0)} per side")
            except Exception as e:
                self.log(focus, "auto-error", repr(e)[:150])
        for pk in self.notify.state.get("parked", []) if self.a.auto else []:
            if pk == focus:
                continue
            if pk not in self.a.markets:
                try:
                    self.add_market(pk, 0, self.meta_for(pk))
                except Exception as e:
                    self.log(pk, "auto-error", repr(e)[:150])
                    continue
            self.a.per_market[pk] = 0.0
            self.log(pk, "auto-resume", "parked market, exit order only")
        t_end = now() + self.a.minutes * 60 if self.a.minutes else None
        last_beat = last_ctrl = 0.0
        state = "RUNNING" if not self.a.live else "HALTED"
        while not stop["now"] and (t_end is None or now() < t_end):
            if datetime.now(timezone.utc).date() != self.day:   # new day: reset daily stops and baselines
                self.day, self.stopped, self.day_start_pnl = datetime.now(timezone.utc).date(), {}, {}
            if now() - self.last_program > 3600:
                self.refresh_meta()
            if self.a.live and now() - last_ctrl > 25:
                last_ctrl = now()
                try:
                    state = self.sheet.state() if self.sheet and self.sheet.ok else "HALTED"
                except Exception as e:
                    print(iso(), "control read failed; treating as HALTED", repr(e)[:150], flush=True)
                    state = "HALTED"
            if self.a.live and now() - getattr(self, "_last_floor", 0) > 60:
                self._last_floor = now()
                try:
                    cash, pv = self.k.account_value()
                    self.account = (cash, pv)
                    self.resize_budget(cash + pv)
                    if cash + pv < self.a.account_floor:
                        open(self.a.floor_file, "w").write(f"{iso()} account ${cash + pv:.2f} < floor ${self.a.account_floor:.2f}\n")
                except Exception as e:
                    print(iso(), "balance check failed", repr(e)[:150], flush=True)
            if self.a.live and os.path.exists(self.a.floor_file):
                if not getattr(self, "_floor_done", False):
                    self._floor_done = True
                    for t in self.a.markets:
                        self.cancel_all(t, "ACCOUNT FLOOR HIT: " + open(self.a.floor_file).read().strip())
                    self.log("*", "FLOOR-STOP", "trading disabled until the floor file is deleted: " + self.a.floor_file)
                state = "FLOOR HIT"
            if self.a.live:
                self.remind()
                self.balance_report()
                if now() - getattr(self, "_last_review", 0) > 3600:
                    self._last_review = now()
                    self.review_flush()
            try:
                self.auto_pick(state)
            except Exception as e:
                self.log("*", "auto-error", repr(e)[:250])
            for t in self.a.markets:
                try:
                    self.step(t, state == "RUNNING")
                except Exception as e:
                    self.log(t, "step-error", repr(e)[:250])
            if now() - last_beat > 300:
                last_beat = now()
                self.heartbeat(state)
            time.sleep(self.a.poll)
        for t in self.a.markets:
            self.cancel_all(t, "bot stopping")
        self.heartbeat("STOPPED")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", required=True, help="comma-separated market tickers")
    ap.add_argument("--contracts", type=float, default=35, help="contracts per side")
    ap.add_argument("--max-dollars", type=float, default=40, help="TOTAL cap on money committed across all markets (positions + orders that add risk); earlier markets in the list get first claim")
    ap.add_argument("--max-unpaired-loss", type=float, default=5, help="$ loss on a one-sided position that stops a market")
    ap.add_argument("--max-day-loss", type=float, default=10, help="$ loss per UTC day, per market AND across all markets together, that stops trading")
    ap.add_argument("--vol-move", type=float, default=0.05)
    ap.add_argument("--vol-window", type=float, default=5, help="minutes")
    ap.add_argument("--vol-pause", type=float, default=15, help="minutes")
    ap.add_argument("--poll", type=float, default=10)
    ap.add_argument("--minutes", type=float, default=0)
    ap.add_argument("--account-floor", type=float, default=55,
                    help="if cash + positions falls below this, cancel everything and stop for good")
    ap.add_argument("--floor-file", default="FLOOR_HIT")
    ap.add_argument("--location-expires", default="",
                    help="ISO time your Kalshi API location check expires, e.g. 2026-12-20T16:53:00-06:00 "
                         "(rolls forward weekly)")
    ap.add_argument("--min-payout", type=float, default=2.0,
                    help="don't quote a market whose projected payout this program is below this ($1 Kalshi minimum + margin)")
    ap.add_argument("--budget-pct", type=float, default=0, help="if set (e.g. 0.8), the TOTAL cap = this share of the account value, updated as it grows or shrinks")
    ap.add_argument("--budget-cap", type=float, default=0, help="optional hard ceiling for the dynamic cap (0 = none)")
    ap.add_argument("--auto", action="store_true", help="auto-pick ONE focus market with all spare money")
    ap.add_argument("--auto-scan", default="/home/bot/data/rewards_scan.csv", help="rewards_scan.py output to pick from")
    ap.add_argument("--auto-every", type=float, default=30, help="minutes between picks")
    ap.add_argument("--auto-top", type=int, default=8, help="how many scan candidates to check live")
    ap.add_argument("--auto-min-price", type=float, default=0.20, help="both sides priced between this and 1 minus this")
    ap.add_argument("--auto-min-days", type=float, default=30, help="market must close at least this many days out")
    ap.add_argument("--auto-max-range", type=float, default=0.15, help="max 7-day price range")
    ap.add_argument("--stay-min", type=float, default=1.0,
                    help="keep the focus market while accrued + projected this week >= this (Kalshi pays from $1)")
    ap.add_argument("--auto-exclude", default="PRECIP,RAIN,SNOW,TEMP,HIGH,LOWT,HURR,TORNADO,WIND,HEAT",
                    help="comma list: skip markets whose series contains any of these (default: weather)")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--no-sheet", action="store_true")
    a = ap.parse_args()
    raw, a.markets, a.per_market = a.markets, [], {}
    for item in (m.strip() for m in raw.split(",")):
        if not item:
            continue
        t, _, n = item.partition(":")      # TICKER or TICKER:contracts_per_side
        a.markets.append(t)
        if n:
            a.per_market[t] = float(n)
    Bot(a).run()


if __name__ == "__main__":
    main()
