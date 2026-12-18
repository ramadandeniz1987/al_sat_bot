"""Binance vadeli botu: tarayıcı, BTC koruması, dip/tepe sinyalleri, çoklu pozisyon.
Yalnızca tek yönlü (One-way) mod ve izole marj. Ters yönlü (dip→long, tepe→short) çalışır."""
import json
import os
import threading
import time
import uuid
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from binance import BinanceError
from indicators import INDICATORS

INTERVALS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}
FEE = 0.0005  # tahmini taker komisyonu (tek yön)
MAX_LEVERAGE = 10
EXCLUDED = {"BTCUSDT", "BTCDOMUSDT", "DEFIUSDT", "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT"}
STATE_KEYS = ("config", "running", "positions", "pending", "trades", "day", "day_pnl",
              "block_long", "block_short", "blacklist")


def default_config():
    return {
        "interval": "15m", "teminat": 10.0, "kaldirac": 2, "yon": "ikisi",
        "zarar_durdur": 2.0, "kar_al": 4.0, "iz_suren": 0.0, "gunluk_zarar": 5.0, "max_pozisyon": 2,
        "min_hacim": 50.0, "adet": 5, "tarama_sn": 60,
        "pump_aktif": True, "pump_yuzde": 4.5, "pump_dk": 7,
        "btc_aktif": True, "btc_yuzde": 0.8, "btc_dk": 5, "btc_bekleme": 30,
        "oran_sinyali": True, "usdt_onay": False,
        "al_kurali": "hepsi", "sat_kurali": "hepsi", "min_oy": 2,
        "indikatorler": {k: {"al": k in ("rsi", "bollinger"), "sat": k in ("rsi", "bollinger"),
                             "p": dict(v[2])} for k, v in INDICATORS.items()},
    }


NUMBERS = [  # alan, en az, en çok, tam sayı mı
    ("teminat", 1, 1e5, False), ("kaldirac", 1, MAX_LEVERAGE, True), ("zarar_durdur", 0.1, 50, False),
    ("kar_al", 0, 90, False), ("iz_suren", 0, 50, False), ("gunluk_zarar", 0, 1e5, False),
    ("max_pozisyon", 1, 10, True), ("min_hacim", 1, 10000, False), ("adet", 1, 20, True),
    ("tarama_sn", 30, 600, True), ("pump_yuzde", 1, 50, False), ("pump_dk", 1, 30, True),
    ("btc_yuzde", 0.1, 10, False), ("btc_dk", 1, 30, True), ("btc_bekleme", 1, 720, True),
    ("min_oy", 1, 9, True)]


def validate(raw):
    """al = long sinyali, sat = short sinyali."""
    cfg = default_config()
    cfg["interval"] = raw.get("interval")
    if cfg["interval"] not in INTERVALS:
        raise ValueError("Geçersiz mum aralığı")
    cfg["yon"] = raw.get("yon")
    if cfg["yon"] not in ("long", "short", "ikisi"):
        raise ValueError("Geçersiz yön")
    for k, lo, hi, integer in NUMBERS:
        x = float(raw.get(k, cfg[k]))
        if not lo <= x <= hi:
            raise ValueError(f"{k} {lo} ile {hi} arasında olmalı")
        if integer and x != int(x):
            raise ValueError(f"{k} tam sayı olmalı")
        cfg[k] = int(x) if integer else x
    if cfg["zarar_durdur"] * cfg["kaldirac"] > 50:
        raise ValueError("Zarar durdur % × kaldıraç 50'yi geçemez (tasfiyeye çok yaklaşır)")
    for k in ("pump_aktif", "btc_aktif", "oran_sinyali", "usdt_onay"):
        cfg[k] = bool(raw.get(k, cfg[k]))
    for k in ("al_kurali", "sat_kurali"):
        cfg[k] = raw.get(k, cfg[k])
        if cfg[k] not in ("hepsi", "herhangi", "en_az"):
            raise ValueError("Geçersiz birleştirme kuralı")
    for key, (name, _, defaults) in INDICATORS.items():
        item = raw.get("indikatorler", {}).get(key, {})
        params = {}
        for pname, dv in defaults.items():
            v = item.get("p", {}).get(pname, dv)
            if pname == "mod":
                if v not in ("kesisim", "trend"):
                    raise ValueError(f"{name}: geçersiz mod")
            else:
                v = float(v)
                if not 0 < v <= (150 if pname not in ("al_alti", "sat_ustu", "esik") else 100):
                    raise ValueError(f"{name}: {pname} aralık dışında")
                if pname in ("periyot", "hizli", "yavas", "sinyal", "d") and (v < 2 or v != int(v)):
                    raise ValueError(f"{name}: {pname} en az 2 olan tam sayı olmalı")
            params[pname] = v
        if "hizli" in params and params["hizli"] >= params["yavas"]:
            raise ValueError(f"{name}: hızlı periyot yavaştan küçük olmalı")
        cfg["indikatorler"][key] = {"al": bool(item.get("al")), "sat": bool(item.get("sat")), "p": params}
    chosen = cfg["indikatorler"].values()
    if cfg["yon"] != "short" and not any(i["al"] for i in chosen):
        raise ValueError("En az bir long sinyali seçin")
    if cfg["yon"] != "long" and not any(i["sat"] for i in chosen):
        raise ValueError("En az bir short sinyali seçin")
    return cfg


def evaluate(cfg, candles):
    d = {k: [float(x[i]) for x in candles] for k, i in (("h", 2), ("l", 3), ("c", 4), ("v", 5))}
    votes, notes = {"al": [], "sat": []}, []
    for key, item in cfg["indikatorler"].items():
        if not (item["al"] or item["sat"]):
            continue
        up, down, note = INDICATORS[key][1](d, item["p"])
        if item["al"]:
            votes["al"].append(up)
        if item["sat"]:
            votes["sat"].append(down)
        tags = [t for t, on in (("LONG", up and item["al"]), ("SHORT", down and item["sat"])) if on]
        notes.append(note + (" → " + " ".join(tags) if tags else ""))

    def combine(v, rule):
        if not v:
            return False
        if rule == "hepsi":
            return all(v)
        if rule == "herhangi":
            return any(v)
        return sum(v) >= cfg["min_oy"]

    return combine(votes["al"], cfg["al_kurali"]), combine(votes["sat"], cfg["sat_kurali"]), notes


def ratio_candles(coin, btc):
    """COIN/BTC oran mumları. Yüksek/düşük, açılış ve kapanış oranlarından yaklaşık hesaplanır."""
    b = {int(r[0]): r for r in btc}
    out = []
    for r in coin:
        x = b.get(int(r[0]))
        if not x or float(x[1]) <= 0 or float(x[4]) <= 0:
            continue
        ro, rc = float(r[1]) / float(x[1]), float(r[4]) / float(x[4])
        out.append([r[0], ro, max(ro, rc), min(ro, rc), rc, float(r[5])])
    return out


def round_step(x, step, mode=ROUND_DOWN):
    st = Decimal(str(step))
    return (Decimal(str(x)) / st).to_integral_value(rounding=mode) * st


def fmt(d):
    return "0" if d == 0 else format(d.normalize(), "f")


class Bot:
    def __init__(self, client, live, data_dir):
        self.client, self.live = client, live
        self.path = os.path.join(data_dir, "state-live.json" if live else "state-paper.json")
        os.makedirs(data_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.config, self.running = default_config(), False
        self.positions, self.pending, self.trades = {}, None, []
        self.day, self.day_pnl, self.block_long, self.block_short, self.blacklist = "", 0.0, 0.0, 0.0, {}
        self.status, self.logs = "Durduruldu", []
        self.contracts, self.contracts_at = {}, 0.0
        self.prices, self.history, self.eligible = {}, {}, set()
        self.candidates, self.cand_info, self.cand_stamp, self.last_scan = [], {}, {}, 0.0
        self.btc, self.btc_cache, self.setup_done, self._snap, self.ex = {}, {}, set(), None, {}
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.__dict__.update({k: v for k, v in json.load(f).items() if k in STATE_KEYS})

    def save(self):
        with open(self.path + ".tmp", "w") as f:
            json.dump({k: getattr(self, k) for k in STATE_KEYS}, f)
        os.replace(self.path + ".tmp", self.path)

    def log(self, msg):
        self.logs = ([time.strftime("%d.%m %H:%M:%S UTC ", time.gmtime()) + msg] + self.logs)[:100]
        print(msg, flush=True)

    # ---- yönetim ----
    def set_config(self, raw):
        with self.lock:
            if self.running:
                raise ValueError("Önce botu durdurun")
            if self.positions or self.pending:
                raise ValueError("Açık pozisyon veya belirsiz emir varken ayar değiştirilemez")
            self.config = validate(raw)
            self.save()

    def start(self):
        with self.lock:
            if self.pending:
                raise ValueError("Sonucu belirsiz bir emir var. Binance'i kontrol edip 'Kaydı sıfırla'ya basın")
            self._refresh_contracts(time.time(), force=True)
            if self.live:
                if self.client.position_mode():
                    raise ValueError("Binance'te pozisyon modunu 'Tek yönlü (One-way)' yapın")
                self.client.position_risk()  # anahtarları doğrula
            self.running, self.status = True, "Çalışıyor"
            self.cand_stamp, self.setup_done, self.last_scan = {}, set(), 0.0
            self.log("Bot başlatıldı")
            self.save()

    def stop(self, reason="Durduruldu"):
        with self.lock:
            self.running, self.status = False, reason
            self.log(reason)
            self.save()

    def reset(self):
        with self.lock:
            if self.running:
                raise ValueError("Önce botu durdurun")
            self.positions, self.pending = {}, None
            self.log("Pozisyon ve emir kaydı sıfırlandı (borsada emir gönderilmedi)")
            self.save()

    def close_all(self):
        with self.lock:
            self.prices = self.client.prices()
            for pos in list(self.positions.values()):
                self.close(pos, self.prices.get(pos["symbol"], pos["entry"]), "elle")
            self.stop("Elle kapatma sonrası durduruldu")

    def _refresh_contracts(self, now, force=False):
        if force or not self.contracts or now - self.contracts_at > 3600:
            self.contracts, self.contracts_at = self.client.contracts(), now

    # ---- emir ----
    def _send(self, symbol, side, qty, reduce=False):
        """('ok', emir) | ('rejected', None) | ('unknown', None). Belirsizlikte botu durdurur."""
        cid = "bot" + uuid.uuid4().hex[:24]
        self.pending = {"id": cid, "symbol": symbol, "side": side}
        self.save()  # emirden ÖNCE yaz: çökme olursa tekrar emir verilmesin
        try:
            self.client.create_order(symbol, side, qty, cid, reduce)
        except BinanceError as e:
            if e.definite:
                self.pending = None
                self.save()
                self.log(f"{symbol} emir reddedildi: {e}")
                return "rejected", None
            self.log(f"Emir yanıtı alınamadı, sorgulanıyor: {e}")
        for _ in range(8):
            try:
                o = self.client.get_order(symbol, cid)
                if o.get("status") in ("FILLED", "CANCELED", "EXPIRED", "REJECTED"):
                    self.pending = None
                    self.save()
                    if float(o.get("executedQty") or 0) <= 0:
                        self.log(f"{symbol} emir gerçekleşmedi")
                        return "rejected", None
                    return "ok", o
            except BinanceError as e:
                self.log(f"Emir sorgusu başarısız: {e}")
            time.sleep(1)
        self.stop("Emrin sonucu belirsiz. Binance'te pozisyonlarınızı HEMEN kontrol edin")
        return "unknown", None

    @staticmethod
    def _avg(o):
        qty = float(o["executedQty"])
        return float(o.get("avgPrice") or 0) or float(o.get("cumQuote") or 0) / qty

    def _algo_alive(self, symbol, cid):
        for _ in range(4):
            try:
                if any(a.get("clientAlgoId") == cid and a.get("algoStatus") == "NEW"
                       for a in self.client.open_algo_orders(symbol)):
                    return True
            except BinanceError as e:
                self.log(f"Stop sorgusu başarısız: {e}")
            time.sleep(1)
        return False

    def _cleanup(self, symbol):
        try:
            self.client.cancel_algo_all(symbol)
        except BinanceError as e:
            self.log(f"{symbol} kalan stop emirleri iptal edilemedi, kontrol edin: {e}")

    def open(self, symbol, d, price):
        """d: 1 long, -1 short."""
        c, info, now = self.config, self.contracts[symbol], time.time()
        qty = round_step(c["teminat"] * c["kaldirac"] / price, info["step"])
        if float(qty) < info["min_qty"] or float(qty) * price < info["min_notional"]:
            self.blacklist[symbol] = now + 3600
            self.log(f"{symbol}: teminat × kaldıraç en küçük emir için yetersiz, 1 saat atlanıyor")
            return
        qty = min(qty, Decimal(str(info["max_qty"])))
        tick = info["tick"]
        entry, fee_qty = price, float(qty)
        if self.live:
            try:
                if (symbol, c["kaldirac"]) not in self.setup_done:
                    self.client.set_isolated(symbol)
                    self.client.set_leverage(symbol, c["kaldirac"])
                    self.setup_done.add((symbol, c["kaldirac"]))
            except BinanceError as e:
                self.blacklist[symbol] = now + 3600
                self.log(f"{symbol}: marj/kaldıraç ayarlanamadı, 1 saat atlanıyor: {e}")
                return
            status, o = self._send(symbol, "BUY" if d == 1 else "SELL", fmt(qty))
            if status != "ok":
                if status == "rejected":
                    self.blacklist[symbol] = now + 3600
                return
            entry, fee_qty = self._avg(o), float(o["executedQty"])
        stop = round_step(entry * (1 - d * c["zarar_durdur"] / 100), tick, ROUND_HALF_UP)
        target = (round_step(entry * (1 + d * c["kar_al"] / 100), tick, ROUND_HALF_UP)
                  if c["kar_al"] else None)
        pos = {"symbol": symbol, "dir": d, "qty": fee_qty, "entry": entry, "peak": entry,
               "stop": float(stop), "target": float(target) if target else None,
               "stop_id": "bs" + uuid.uuid4().hex[:20], "tp_id": "bt" + uuid.uuid4().hex[:20],
               "opened": now}
        self.positions[symbol] = pos
        self._record("LONG AÇ" if d == 1 else "SHORT AÇ", symbol, entry, fee_qty, None)
        if not self.live:
            return
        side = "SELL" if d == 1 else "BUY"
        protected = False
        try:
            self.client.algo_order(symbol, side, "STOP_MARKET", fmt(stop), pos["stop_id"])
            if target:
                self.client.algo_order(symbol, side, "TAKE_PROFIT_MARKET", fmt(target), pos["tp_id"])
            protected = self._algo_alive(symbol, pos["stop_id"])
        except BinanceError as e:
            self.log(f"{symbol} zarar durdur emri gönderilemedi: {e}")
        if not protected:
            self.log(f"{symbol}: borsada zarar durdur doğrulanamadı, pozisyon kapatılıyor")
            if self.close(pos, price, "stop yok"):
                self._cleanup(symbol)
            self.stop(f"{symbol} zarar durdur doğrulanamadı. Binance'te pozisyonu ve açık emirleri kontrol edin")

    def close(self, pos, price, reason):
        """True: pozisyon kapandı ve kayıttan silindi."""
        s = pos["symbol"]
        if not self.live:
            self._finish(pos, price, reason)
            return True
        try:
            amt = self.client.position_risk().get(s, {}).get("amt", 0.0)
        except BinanceError as e:
            self.log(f"{s} pozisyon sorgulanamadı, sonra denenecek: {e}")
            return False
        if abs(amt) < 1e-12:
            self._finish(pos, price, "borsada kapanmış, tahmini")
            self._cleanup(s)
            return True
        qty = round_step(abs(amt), self.contracts.get(s, {}).get("step", "0.00000001"))
        status, o = self._send(s, "SELL" if pos["dir"] == 1 else "BUY", fmt(qty), reduce=True)
        if status == "rejected":
            self.stop(f"{s} kapatma emri başarısız. Binance'te pozisyonu kontrol edin")
        if status != "ok":
            return False
        if float(o["executedQty"]) < float(qty) * 0.999:
            pos["qty"] = abs(amt) - float(o["executedQty"])
            self.stop(f"{s} kapatma kısmen gerçekleşti. Binance'te kalanı kontrol edin")
            return False
        pos["qty"] = float(o["executedQty"])
        self._finish(pos, self._avg(o), reason)
        self._cleanup(s)
        return True

    def _finish(self, pos, exit_price, reason):
        pnl = ((exit_price - pos["entry"]) * pos["dir"] * pos["qty"]
               - (pos["entry"] + exit_price) * pos["qty"] * FEE)
        self.day_pnl += pnl
        self.positions.pop(pos["symbol"], None)
        self._record(f"KAPAT ({reason})", pos["symbol"], exit_price, pos["qty"], pnl)

    def _record(self, side, symbol, price, qty, pnl):
        self.trades = ([{"zaman": time.strftime("%d.%m %H:%M", time.gmtime()), "parite": symbol,
                         "islem": side, "fiyat": price, "miktar": qty, "kz": pnl}] + self.trades)[:200]
        self.log(f"{symbol} {side} {qty:g} @ {price:.8g}" + (f" K/Z {pnl:+.2f} USDT" if pnl is not None else ""))
        self.save()

    # ---- döngü ----
    def tick(self, now=None):
        with self.lock:
            if not self.running:
                return
            now = now or time.time()
            today = time.strftime("%Y-%m-%d", time.gmtime(now))
            if today != self.day:
                self.day, self.day_pnl = today, 0.0
            self._refresh_contracts(now)
            self.prices = self.client.prices()
            self._track(now)
            self._guard(now)
            if self.live and self.running:
                self._sync_exchange()
            if self.running:
                self._protect()
            if self.running and now - self.last_scan >= self.config["tarama_sn"]:
                self._scan(now)
            if self.running:
                self._entries(now)
            self.save()

    def _track(self, now):
        c = self.config
        if not c["pump_aktif"]:
            return
        for s in (self.eligible or self.contracts):
            p = self.prices.get(s)
            if p:
                h = self.history.setdefault(s, [])
                h.append((now, p))
                while h and h[0][0] < now - c["pump_dk"] * 60:
                    h.pop(0)

    def _guard(self, now):
        """BTC ani hareket koruması: sert düşüşte long'lar, sert yükselişte short'lar kapanır."""
        c = self.config
        rows = self.client.klines("BTCUSDT", "1m", c["btc_dk"] + 2)
        price = float(rows[-1][4])
        ref = float(rows[-(c["btc_dk"] + 1)][4]) if len(rows) > c["btc_dk"] else float(rows[0][4])
        change = (price / ref - 1) * 100
        self.btc = {"fiyat": price, "degisim": change}
        if not c["btc_aktif"]:
            return
        for sign, attr, name, victims in ((-1, "block_long", "düşüş", 1), (1, "block_short", "yükseliş", -1)):
            if change * sign >= c["btc_yuzde"]:
                if now >= getattr(self, attr):
                    self.log(f"BTC ani {name}: %{change:+.2f} ({c['btc_dk']} dk). "
                             f"{'Long' if victims == 1 else 'Short'} pozisyonlar kapatılıyor, "
                             f"{c['btc_bekleme']} dk yeni işlem yok")
                setattr(self, attr, now + c["btc_bekleme"] * 60)
                for pos in [p for p in self.positions.values() if p["dir"] == victims]:
                    self.close(pos, self.prices.get(pos["symbol"], pos["entry"]), f"BTC {name}")
                    if not self.running:
                        return

    def _sync_exchange(self):
        ex = self.ex = self.client.position_risk()
        for s, pos in list(self.positions.items()):
            amt = ex.get(s, {}).get("amt", 0.0)
            if abs(amt) < 1e-12:
                self.log(f"{s} borsada kapanmış (stop veya kâr al çalışmış olabilir)")
                self._finish(pos, self.prices.get(s, pos["entry"]), "borsada kapanmış, tahmini")
                self._cleanup(s)
            elif abs(abs(amt) - pos["qty"]) > 1e-12:
                pos["qty"] = abs(amt)

    def _protect(self):
        c = self.config
        for pos in list(self.positions.values()):
            price, d = self.prices.get(pos["symbol"]), pos["dir"]
            if not price:
                continue
            pos["peak"] = max(pos["peak"], price) if d == 1 else min(pos["peak"], price)
            reason = None
            if (price - pos["stop"]) * d <= 0:
                reason = "zarar durdur"
            elif pos["target"] and (price - pos["target"]) * d >= 0:
                reason = "kâr al"
            elif c["iz_suren"] and (price - pos["peak"] * (1 - d * c["iz_suren"] / 100)) * d <= 0:
                reason = "iz süren stop"
            if reason:
                self.close(pos, price, reason)
                if not self.running:
                    return

    def _scan(self, now):
        c = self.config
        self.last_scan = now
        try:
            rows = []
            for t in self.client.tickers_24h():
                s = t["symbol"]
                if s in self.contracts and s not in EXCLUDED and float(t["quoteVolume"]) >= c["min_hacim"] * 1e6:
                    rows.append((s, float(t["priceChangePercent"])))
        except (BinanceError, KeyError, ValueError) as e:
            self.log(f"Tarama başarısız: {e}")
            return
        self.eligible = {r[0] for r in rows}
        rows.sort(key=lambda r: r[1])
        n, cands = c["adet"], {}
        for s, ch in [r for r in rows[:n] if r[1] < 0]:
            cands[s] = {"symbol": s, "tur": "24s düşen", "degisim": ch, "yon": 1}
        for s, ch in [r for r in rows[-n:] if r[1] > 0][::-1]:
            cands[s] = {"symbol": s, "tur": "24s yükselen", "degisim": ch, "yon": -1}
        if c["pump_aktif"]:
            for s, h in self.history.items():
                if s in self.eligible and len(h) > 1:
                    last = h[-1][1]
                    up = (last / min(p for _, p in h) - 1) * 100
                    down = (1 - last / max(p for _, p in h)) * 100
                    if up >= c["pump_yuzde"]:
                        cands[s] = {"symbol": s, "tur": f"ani pump ({c['pump_dk']} dk)", "degisim": up, "yon": -1}
                    elif down >= c["pump_yuzde"]:
                        cands[s] = {"symbol": s, "tur": f"ani dump ({c['pump_dk']} dk)", "degisim": -down, "yon": 1}
        self.candidates = list(cands.values())[:30]

    def _block_reason(self, want, now):
        c = self.config
        if (want == 1 and c["yon"] == "short") or (want == -1 and c["yon"] == "long"):
            return "yön kapalı"
        if now < (self.block_long if want == 1 else self.block_short):
            return "BTC engeli"
        if c["gunluk_zarar"] and self.day_pnl <= -c["gunluk_zarar"]:
            return "günlük zarar sınırı"
        if len(self.positions) >= c["max_pozisyon"]:
            return "pozisyon sınırı"
        return None

    def _entries(self, now):
        c = self.config
        sec = INTERVALS[c["interval"]]
        boundary = (int(now) // sec) * sec
        if now < boundary + 3:
            return
        expected = boundary - sec  # son kapanmış mumun açılış zamanı
        for cand in list(self.candidates):
            s, want = cand["symbol"], cand["yon"]
            if not self.running:
                return
            if s in self.positions or self.blacklist.get(s, 0) > now or self.cand_stamp.get(s) == expected:
                continue
            why = self._block_reason(want, now)
            if why:
                self.cand_info[s] = {"sinyal": why, "not": ""}
                continue
            if self.live and self.ex.get(s, {}).get("amt"):
                self.cand_info[s] = {"sinyal": "borsada başka pozisyon var", "not": ""}
                continue
            self.cand_stamp[s] = expected
            try:
                coin = [r for r in self.client.klines(s, c["interval"], 300) if r[0] / 1000 + sec <= now]
                if self.btc_cache.get("stamp") != (expected, c["interval"]):
                    self.btc_cache = {"stamp": (expected, c["interval"]),
                                      "rows": [r for r in self.client.klines("BTCUSDT", c["interval"], 300)
                                               if r[0] / 1000 + sec <= now]}
            except BinanceError as e:
                self.log(f"{s} mum verisi alınamadı: {e}")
                continue
            charts = []
            if c["oran_sinyali"]:
                charts.append(("oran", ratio_candles(coin, self.btc_cache["rows"])))
            if c["usdt_onay"] or not c["oran_sinyali"]:
                charts.append(("usdt", coin))
            ok, notes = True, []
            for name, rows in charts:
                if len(rows) < 60:
                    ok = False
                    notes.append(f"{name}: yetersiz mum")
                    continue
                longs, shorts, n = evaluate(c, rows)
                notes += [f"{name}: {x}" for x in n]
                ok = ok and ((longs and not shorts) if want == 1 else (shorts and not longs))
            label = "LONG" if want == 1 else "SHORT"
            self.cand_info[s] = {"sinyal": (label + " sinyali var") if ok else "sinyal yok", "not": " | ".join(notes)}
            if ok:
                price = self.prices.get(s) or float(coin[-1][4])
                self.open(s, want, price)
                if not self.running or len(self.positions) >= c["max_pozisyon"]:
                    return

    def run_forever(self, pause=5):
        while True:
            try:
                self.tick()
                if self.running:
                    self.status = "Çalışıyor"
            except Exception as e:  # döngü ölmesin
                self.status = f"Hata, tekrar denenecek: {e}"
                self.log(self.status)
            time.sleep(pause)

    def snapshot(self):
        if not self.lock.acquire(timeout=2):
            return self._snap or {}
        try:
            now = time.time()
            pos = []
            for p in self.positions.values():
                price = self.prices.get(p["symbol"])
                pos.append({**p, "fiyat": price,
                            "kz_yuzde": (price / p["entry"] - 1) * 100 * p["dir"] * self.config["kaldirac"] if price else None})
            self._snap = {
                "canli": self.live, "calisiyor": self.running, "durum": self.status,
                "btc": {**self.btc, "long_engel_dk": max(0, (self.block_long - now) / 60),
                        "short_engel_dk": max(0, (self.block_short - now) / 60)},
                "pozisyonlar": pos, "islemler": self.trades[:40], "kayitlar": self.logs[:30],
                "adaylar": [{**c, **self.cand_info.get(c["symbol"], {})} for c in self.candidates],
                "gunluk_kz": self.day_pnl, "belirsiz": self.pending, "config": self.config,
                "toplam_kz": sum(t["kz"] or 0 for t in self.trades)}
            return self._snap
        finally:
            self.lock.release()
