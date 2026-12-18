"""Binance USDⓈ-M Vadeli işlemler istemcisi (yalnızca botun ihtiyacı olan uçlar)."""
import hashlib
import hmac
import time
from urllib.parse import urlencode

import requests

BASE = "https://fapi.binance.com"


class BinanceError(Exception):
    """definite=True: istek kesin reddedildi / hiç gönderilmedi. False: sonuç belirsiz."""

    def __init__(self, msg, definite=False, code=None):
        super().__init__(msg)
        self.definite, self.code = definite, code


class Binance:
    def __init__(self, key="", secret=""):
        self.key, self.secret = key, secret
        self.http = requests.Session()
        self.ban_until = 0.0

    def _request(self, method, path, params=None, signed=False):
        if time.time() < self.ban_until:
            raise BinanceError("Binance istek sınırı koruması aktif, bekleniyor", definite=True)
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if signed:
            params["timestamp"] = int(time.time() * 1000)
            params["recvWindow"] = 10000
            headers["X-MBX-APIKEY"] = self.key
        query = urlencode(params)
        if signed:
            query += "&signature=" + hmac.new(self.secret.encode(), query.encode(),
                                              hashlib.sha256).hexdigest()
        try:
            r = self.http.request(method, f"{BASE}{path}?{query}", headers=headers, timeout=15)
        except requests.RequestException as e:
            raise BinanceError(f"Bağlantı hatası: {type(e).__name__}")
        if r.status_code != 200:
            code, msg = None, r.text[:200]
            try:
                j = r.json()
                code, msg = j.get("code"), j.get("msg", msg)
            except ValueError:
                pass
            if r.status_code in (418, 429):
                try:
                    wait = int(r.headers.get("Retry-After"))
                except (TypeError, ValueError):
                    wait = 900 if r.status_code == 418 else 60
                self.ban_until = time.time() + wait
            if r.status_code == 451:
                msg = "Bu sunucu konumundan erişim engelli (451). " + msg
            raise BinanceError(f"Binance {r.status_code} kod {code}: {msg}",
                               definite=400 <= r.status_code < 500, code=code)
        try:
            return r.json()
        except ValueError:
            raise BinanceError("Binance geçersiz yanıt döndürdü")

    # ---- herkese açık ----
    def contracts(self):
        """İşlem gören USDT sürekli (perpetual) sözleşmeler ve kuralları."""
        out = {}
        for s in self._request("GET", "/fapi/v1/exchangeInfo").get("symbols", []):
            try:
                if (s["contractType"], s["status"], s["quoteAsset"]) != ("PERPETUAL", "TRADING", "USDT"):
                    continue
                f = {x["filterType"]: x for x in s["filters"]}
                lot = f.get("MARKET_LOT_SIZE") or f["LOT_SIZE"]
                out[s["symbol"]] = {
                    "base": s["baseAsset"], "tick": f["PRICE_FILTER"]["tickSize"],
                    "step": lot["stepSize"], "min_qty": float(lot["minQty"]),
                    "max_qty": float(lot["maxQty"]),
                    "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 5))}
            except (KeyError, ValueError, TypeError):
                continue
        return out

    def tickers_24h(self):
        return self._request("GET", "/fapi/v1/ticker/24hr")

    def prices(self):
        return {x["symbol"]: float(x["price"]) for x in self._request("GET", "/fapi/v1/ticker/price")}

    def klines(self, symbol, interval, limit=300):
        return self._request("GET", "/fapi/v1/klines",
                             {"symbol": symbol, "interval": interval, "limit": limit})

    # ---- hesap ----
    def position_mode(self):
        """True = Hedge modu, False = tek yönlü (One-way)."""
        d = self._request("GET", "/fapi/v1/positionSide/dual", signed=True)
        return str(d.get("dualSidePosition")).lower() == "true"

    def position_risk(self):
        out = {}
        for p in self._request("GET", "/fapi/v3/positionRisk", signed=True):
            out[p["symbol"]] = {"amt": float(p["positionAmt"]), "entry": float(p["entryPrice"]),
                                "mark": float(p["markPrice"])}
        return out

    def set_isolated(self, symbol):
        try:
            self._request("POST", "/fapi/v1/marginType",
                          {"symbol": symbol, "marginType": "ISOLATED"}, signed=True)
        except BinanceError as e:
            if e.code != -4046:  # -4046: zaten izole
                raise

    def set_leverage(self, symbol, leverage):
        return self._request("POST", "/fapi/v1/leverage",
                             {"symbol": symbol, "leverage": int(leverage)}, signed=True)

    # ---- emirler ----
    def create_order(self, symbol, side, quantity, client_id, reduce_only=False):
        p = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": quantity,
             "newClientOrderId": client_id, "newOrderRespType": "RESULT"}
        if reduce_only:
            p["reduceOnly"] = "true"
        return self._request("POST", "/fapi/v1/order", p, signed=True)

    def get_order(self, symbol, client_id):
        return self._request("GET", "/fapi/v1/order",
                             {"symbol": symbol, "origClientOrderId": client_id}, signed=True)

    def algo_order(self, symbol, side, order_type, trigger_price, client_id):
        """Zarar durdur / kâr al: 9 Aralık 2025'ten beri ayrı uçtan gönderilmeli."""
        return self._request("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": order_type,
            "triggerPrice": trigger_price, "closePosition": "true", "workingType": "MARK_PRICE",
            "clientAlgoId": client_id}, signed=True)

    def open_algo_orders(self, symbol):
        return self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}, signed=True) or []

    def cancel_algo_all(self, symbol):
        return self._request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol}, signed=True)
