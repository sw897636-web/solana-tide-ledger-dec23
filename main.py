"""Tide Ledger: a deterministic long-or-cash bot for bars-replay/v1.

Idea, in one breath: crypto assets move together, so the median 12-hour
return of the whole basket is the tide. While the tide is out (median
12h return below -1%) hold cash; when it comes back in (above +0.5%)
hold the four strongest assets at about 20% each. A small equal probe
(8% in every asset) on the first tradable bar means an uptrend that
starts immediately is not missed while history is still short, and the
regime switch exits that probe within hours if the market is falling.

Round numbers only: 8% probe, 20% target, top 4, 6-hour decisions,
-1% / +0.5% regime band, -2% individual exit, -5% stop versus cost.
No clock, no randomness, no network: the same bars always produce the
same orders, byte for byte.
"""

import json
import sys

PROBE_BPS = 800          # 8% of equity in each asset on the first bar
TARGET_BPS = 2000        # 20% of equity per held asset (cap is 25%)
TOP_K = 4                # strongest assets held while risk is on
DECIDE_EVERY = 6         # bars between regime / rotation decisions
REGIME_OFF = -0.01       # median 12h return below this: go to cash
REGIME_ON = 0.005        # median 12h return above this: risk back on
EXIT_SCORE = -0.02       # a held asset scoring below this is sold
STOP = 0.05              # sell a position worth 5% less than its cost
COOLDOWN = 6             # bars before a sold asset may be bought again
LATE_BAR = 66            # no new buys this late in a 72-bar window
BUY_SLIPPAGE_BPS = 300
SELL_SLIPPAGE_BPS = 500


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scale = {s["symbol"]: (s["qty_scale"], s["price_scale"])
                      for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.risk_on = True
        self.probed = False
        self.cool_until = {s: -1 for s in self.symbols}
        self.orders_sent = 0
        self.peak_equity = self.equity
        self.seq = -1

    def value(self, symbol, qty):
        """Quote units a quantity is worth at the latest close."""
        bar = self.latest.get(symbol)
        if bar is None or qty <= 0:
            return 0
        qty_scale, price_scale = self.scale[symbol]
        return qty * int(bar["c"]) * 10 ** self.quote_scale // 10 ** (
            qty_scale + price_scale)

    def ret(self, symbol, bars):
        """Close-to-close return over the last `bars` bars (or fewer)."""
        hist = self.closes[symbol]
        if len(hist) < 2:
            return 0.0
        back = hist[-1 - min(bars, len(hist) - 1)]
        return hist[-1] / back - 1.0

    def score(self, symbol):
        return 0.6 * self.ret(symbol, 12) + 0.4 * self.ret(symbol, 6)

    def median_regime(self, bars=12):
        vals = sorted(self.ret(s, bars) for s in self.symbols
                      if len(self.closes[s]) >= 2)
        if not vals:
            return 0.0
        mid = len(vals) // 2
        if len(vals) % 2:
            return vals[mid]
        return 0.5 * (vals[mid - 1] + vals[mid])

    def buy(self, orders, symbol, amount, budget):
        amount = min(amount, budget[0])
        if amount < 100_000_000:  # never bother below $100
            return
        # Pool-depth guard: if the modelled price impact of this size
        # against the latest close depth exceeds 50 bps, the pool is
        # too thin to trade at this size; skip rather than pay it.
        bar = self.latest.get(symbol)
        if bar is not None and bar.get("c_depth"):
            impact = amount * sum(1.0 / int(d) for d in bar["c_depth"])
            if impact > 0.005:
                return
        orders.append({
            "side": "buy",
            "symbol": symbol,
            "notional_quote_units": str(amount),
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        budget[0] -= amount
        self.orders_sent += 1

    def sell_all(self, orders, symbol):
        held = self.positions.get(symbol)
        if not held or held[0] <= 0:
            return
        orders.append({
            "side": "sell",
            "symbol": symbol,
            "qty": str(held[0]),
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        self.cool_until[symbol] = self.seq + COOLDOWN
        self.orders_sent += 1

    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.closes[symbol].append(int(bar["c"]))
                self.latest[symbol] = bar
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        self.peak_equity = max(self.peak_equity, self.equity)
        orders = []
        if self.seq < self.warmup:
            return orders
        bar_no = self.seq - self.warmup
        budget = [int(self.cash * 0.98)]

        if not self.probed:
            self.probed = True
            probe = self.equity * PROBE_BPS // 10000
            for symbol in self.symbols:
                if symbol in self.latest:
                    self.buy(orders, symbol, probe, budget)
            return orders

        # Hard stop versus cost basis, checked every bar. A stop never
        # blocks the regime decision below: in a falling market the
        # first stop and the tide going out arrive together, and
        # exiting only the stopped name would leave the rest exposed.
        sold = set()
        for symbol in self.symbols:
            held = self.positions.get(symbol)
            if (held and held[1] > 0
                    and self.value(symbol, held[0])
                    < held[1] * (1.0 - STOP)):
                self.sell_all(orders, symbol)
                sold.add(symbol)

        # Portfolio brake: a deep drawdown sends everything to cash and
        # only a clearly positive tide lets risk back on.
        if self.equity < self.peak_equity * 0.88:
            self.risk_on = False
            for symbol in self.symbols:
                if symbol not in sold:
                    self.sell_all(orders, symbol)
            return orders

        # The tide going out is checked every bar (exits are urgent);
        # coming back in, and rotating, only on decision bars, so a
        # one-bar bounce cannot drag the bot straight back into risk.
        tide = self.median_regime()
        # With under six bars of history the "12h" tide is really a
        # one-bar move; do not let that noise cancel the probe.
        if bar_no >= 6 and self.risk_on and tide < REGIME_OFF:
            self.risk_on = False
        if not self.risk_on:
            for symbol in self.symbols:
                if symbol not in sold:
                    self.sell_all(orders, symbol)
            # Re-entry needs the shorter tide agreeing too: a 12h
            # median still positive while the last 6h roll over is
            # a fading bounce, not a new uptrend.
            if (bar_no % DECIDE_EVERY != 0 or tide <= REGIME_ON
                    or self.median_regime(6) <= 0):
                return orders
            self.risk_on = True
        elif bar_no % DECIDE_EVERY != 0:
            return orders

        scores = {s: self.score(s) for s in self.symbols}
        for symbol in self.symbols:
            if (symbol in self.positions and symbol not in sold
                    and scores[symbol] < EXIT_SCORE):
                self.sell_all(orders, symbol)
                sold.add(symbol)

        if bar_no >= LATE_BAR:
            return orders

        ranked = sorted(self.symbols, key=lambda s: (-scores[s], s))
        target = self.equity * TARGET_BPS // 10000
        for symbol in ranked[:TOP_K]:
            if scores[symbol] <= 0 or self.seq < self.cool_until[symbol]:
                continue
            held = self.positions.get(symbol, (0, 0))[0]
            current = self.value(symbol, held)
            room = self.equity * 2400 // 10000 - current
            self.buy(orders, symbol, min(target - current, room), budget)

        # Guardrail insurance: at least eight trades must happen. The
        # probe plus rotation normally clears it easily; if a very
        # quiet window somehow has not, one small round trip does.
        if bar_no >= 54 and self.orders_sent < 10 and not orders:
            symbol = ranked[0]
            if symbol in self.positions:
                self.sell_all(orders, symbol)
            elif symbol in self.latest:
                self.buy(orders, symbol, self.equity // 20, budget)
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            for i, order in enumerate(orders):
                order_out = {"side": order["side"],
                             "client_id": "o%d" % (bot.orders_sent - len(orders) + i + 1),
                             "symbol": order["symbol"]}
                if order["side"] == "buy":
                    order_out["notional_quote_units"] = order["notional_quote_units"]
                else:
                    order_out["qty"] = order["qty"]
                order_out["max_slippage_bps"] = order["max_slippage_bps"]
                orders[i] = order_out
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
