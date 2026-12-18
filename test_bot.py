import math
import tempfile

import pytest

import bot as botmod
from binance import BinanceError
from bot import Bot, default_config, evaluate, ratio_candles, validate

SEC = 900
NOW = 2_000_000 * SEC + 10  # mum kapanışından 10 sn sonra


def rows(closes, sec=SEC, end=NOW):
    boundary = (int(end) // sec) * sec
    n = len(closes)
    return [[(boundary - (n - i) * sec) * 1000, c, c * 1.01, c * 0.99, c, 100 + i % 7]
            for i, c in enumerate(closes)]


class Fake:
    def __init__(self, fail=None, stop_fail=False):
        self.px = {"ETHUSDT": 100.0, "SOLUSDT": 50.0, "ADAUSDT": 10.0}
        self.btc = [100.0] * 10
        self.fail, self.stop_fail = fail, stop_fail
        self.calls, self.pos, self.algos = [], {}, []
        self.dual = False

    def contracts(self):
        return {s: {"base": s[:-4], "tick": "0.01", "step": "0.1", "min_qty": 0.1, "max_qty": 1e6,
                    "min_notional": 5} for s in self.px}

    def prices(self):
        return {**self.px, "BTCUSDT": self.btc[-1]}

    def tickers_24h(self):
        return [{"symbol": "ETHUSDT", "priceChangePercent": "-12", "quoteVolume": "90000000"},
                {"symbol": "SOLUSDT", "priceChangePercent": "15", "quoteVolume": "90000000"},
                {"symbol": "ADAUSDT", "priceChangePercent": "-20", "quoteVolume": "1000"},  # hacim az
                {"symbol": "BTCUSDT", "priceChangePercent": "5", "quoteVolume": "9e9"}]

    def klines(self, symbol, interval, limit=300):
        if symbol == "BTCUSDT" and interval == "1m":
            return rows(self.btc, 60, NOW)[-limit:]
        return rows([100 + 10 * math.sin(i / 9) for i in range(300)])

    def position_mode(self):
        return self.dual

    def position_risk(self):
        return {s: {"amt": a, "entry": 0, "mark": 0} for s, a in self.pos.items()}

    def set_isolated(self, s):
        self.calls.append(("isolated", s))

    def set_leverage(self, s, lev):
        self.calls.append(("leverage", s, lev))

    def create_order(self, symbol, side, qty, cid, reduce_only=False):
        self.calls.append(("order", symbol, side, qty, reduce_only))
        if self.fail:
            raise BinanceError("x", definite=self.fail == "red")
        q = float(qty)
        self.pos[symbol] = self.pos.get(symbol, 0) + (q if side == "BUY" else -q)
        if reduce_only:
            self.pos[symbol] = 0
        self.last = (symbol, q)

    def get_order(self, symbol, cid):
        if self.fail:
            raise BinanceError("yok")
        return {"status": "FILLED", "executedQty": str(self.last[1]), "avgPrice": str(self.px[symbol])}

    def algo_order(self, symbol, side, typ, trigger, cid):
        self.calls.append(("algo", symbol, side, typ, trigger))
        if self.stop_fail:
            raise BinanceError("-4120", definite=True, code=-4120)
        self.algos.append({"clientAlgoId": cid, "algoStatus": "NEW"})

    def open_algo_orders(self, symbol):
        return self.algos

    def cancel_algo_all(self, symbol):
        self.calls.append(("cancel_algo", symbol))
        self.algos = []


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def make(live=True, **kw):
    b = Bot(Fake(**kw), live, tempfile.mkdtemp())
    b.running = True
    b.contracts = b.client.contracts()
    b.contracts_at = NOW
    return b


def force_signal(monkeypatch, long=False, short=False):
    monkeypatch.setattr(botmod, "evaluate", lambda cfg, rows: (long, short, ["test"]))


def test_all_indicators_run_on_ratio_and_flat():
    cfg = default_config()
    for item in cfg["indikatorler"].values():
        item["al"] = item["sat"] = True
    coin = rows([100 + 10 * math.sin(i / 9) for i in range(300)])
    btc = rows([50 + 3 * math.cos(i / 7) for i in range(300)])
    ratio = ratio_candles(coin, btc)
    assert len(ratio) == 300
    evaluate(cfg, ratio)
    evaluate(cfg, rows([5.0] * 300))  # düz piyasada sıfıra bölme olmasın


def test_validation():
    validate(default_config())
    for change in ({"kaldirac": 20}, {"kaldirac": 10, "zarar_durdur": 8}, {"zarar_durdur": 0},
                   {"interval": "7m"}, {"btc_yuzde": 0}):
        with pytest.raises(ValueError):
            validate({**default_config(), **change})


def test_scan_picks_liquid_losers_and_gainers():
    b = make(live=False)
    b._scan(NOW)
    got = {c["symbol"]: c["yon"] for c in b.candidates}
    assert got == {"ETHUSDT": 1, "SOLUSDT": -1}  # ADA hacimsiz, BTC hariç


def test_dip_signal_opens_live_long_with_exchange_stops(monkeypatch):
    force_signal(monkeypatch, long=True)
    b = make()
    b.prices = b.client.prices()
    b._scan(NOW)
    b._entries(NOW)
    assert "ETHUSDT" in b.positions and b.positions["ETHUSDT"]["dir"] == 1
    kinds = [c[0] for c in b.client.calls]
    assert kinds[:3] == ["isolated", "leverage", "order"]
    assert ("order", "ETHUSDT", "BUY", "0.2", False) in b.client.calls
    algos = [c for c in b.client.calls if c[0] == "algo"]
    assert [(a[3], a[2]) for a in algos] == [("STOP_MARKET", "SELL"), ("TAKE_PROFIT_MARKET", "SELL")]
    assert algos[0][4] == "98" and algos[1][4] == "104"
    assert "SOLUSDT" not in b.positions  # tepe sinyali yok, short açılmadı


def test_top_signal_opens_short(monkeypatch):
    force_signal(monkeypatch, short=True)
    b = make(live=False)
    b.prices = b.client.prices()
    b._scan(NOW)
    b._entries(NOW)
    assert list(b.positions) == ["SOLUSDT"] and b.positions["SOLUSDT"]["dir"] == -1


def test_btc_drop_closes_longs_and_blocks_new_longs(monkeypatch):
    force_signal(monkeypatch, long=True)
    b = make()
    b.prices = b.client.prices()
    b._scan(NOW)
    b._entries(NOW)
    assert "ETHUSDT" in b.positions
    b.client.btc = [100, 100, 100, 100, 100, 100, 99.5, 99.4, 99.0, 99.0]  # %-1 (5 dk)
    b._guard(NOW)
    assert not b.positions and b.block_long > NOW and b.block_short == 0
    assert b.trades[0]["islem"] == "KAPAT (BTC düşüş)"
    b.cand_stamp = {}
    b._entries(NOW + 900)
    assert not b.positions and b.cand_info["ETHUSDT"]["sinyal"] == "BTC engeli"


def test_btc_rise_closes_shorts_only(monkeypatch):
    b = make(live=False)
    b.prices = b.client.prices()
    b.open("SOLUSDT", -1, 50.0)
    b.open("ETHUSDT", 1, 100.0)
    b.client.btc = [100] * 5 + [100, 100.2, 100.5, 101, 101.2]
    b._guard(NOW)
    assert list(b.positions) == ["ETHUSDT"] and b.block_short > NOW


def test_stop_order_failure_closes_position_and_stops_bot():
    b = make(stop_fail=True)
    b.open("ETHUSDT", 1, 100.0)
    assert not b.positions and not b.running
    assert b.client.calls[-1][0] == "cancel_algo"
    assert [c for c in b.client.calls if c[0] == "order"][-1][2:] == ("SELL", "0.2", True)


def test_exchange_closed_position_is_noticed():
    b = make()
    b.open("ETHUSDT", 1, 100.0)
    b.client.pos["ETHUSDT"] = 0  # borsadaki stop çalıştı
    b.prices = b.client.prices()
    b._sync_exchange()
    assert not b.positions and ("cancel_algo", "ETHUSDT") in b.client.calls


def test_rejected_order_skips_symbol_but_bot_keeps_running():
    b = make(fail="red")
    b.open("ETHUSDT", 1, 100.0)
    assert b.running and not b.positions and not b.pending and b.blacklist["ETHUSDT"] > 0


def test_unknown_order_result_stops_bot_and_blocks_restart():
    b = make(fail="timeout")
    b.open("ETHUSDT", 1, 100.0)
    assert not b.running and b.pending
    with pytest.raises(ValueError):
        b.start()


def test_limits_and_hedge_mode():
    b = make(live=False)
    b.config["max_pozisyon"] = 1
    assert b._block_reason(1, NOW) is None
    b.open("ETHUSDT", 1, 100.0)
    assert b._block_reason(1, NOW) == "pozisyon sınırı"
    live = make()
    live.running = False
    live.client.dual = True
    with pytest.raises(ValueError):
        live.start()


def test_signature_and_algo_params():
    from binance import Binance
    c = Binance("k", "s")
    sent = {}

    class R:
        status_code = 200
        headers = {}

        def json(self):
            return {}

    c.http.request = lambda m, url, headers, timeout: sent.update(url=url, headers=headers, m=m) or R()
    c.algo_order("ETHUSDT", "SELL", "STOP_MARKET", "98", "abc")
    assert sent["m"] == "POST" and "/fapi/v1/algoOrder?" in sent["url"]
    for part in ("algoType=CONDITIONAL", "triggerPrice=98", "closePosition=true", "clientAlgoId=abc", "signature="):
        assert part in sent["url"]
    assert sent["headers"]["X-MBX-APIKEY"] == "k"


def test_full_tick_paper_and_live(monkeypatch):
    force_signal(monkeypatch, long=True)
    for live in (False, True):
        b = make(live=live)
        b.tick(now=NOW)   # ilk tur: tarama + giriş
        assert "ETHUSDT" in b.positions and b.candidates
        b.client.px["ETHUSDT"] = 97.0   # zarar durdur fiyatının altı
        b.client.pos["ETHUSDT"] = 0.2 if live else 0
        b.tick(now=NOW + 5)
        assert "ETHUSDT" not in b.positions
        assert b.trades[0]["islem"] == "KAPAT (zarar durdur)" and b.trades[0]["kz"] < 0
        snap = b.snapshot()
        assert snap["btc"]["fiyat"] == 100.0 and snap["adaylar"]
