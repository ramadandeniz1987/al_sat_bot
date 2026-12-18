"""Web paneli. Tek süreç çalışmalı (gunicorn -w 1), aksi halde bot iki kez emir verir."""
import hmac
import os
import threading
from datetime import timedelta

from flask import Flask, jsonify, redirect, render_template, request, session

from bot import INTERVALS, Bot
from indicators import INDICATORS
from binance import Binance, BinanceError

PASSWORD = os.environ.get("PANEL_PASSWORD", "")
if len(PASSWORD) < 10:
    raise SystemExit("PANEL_PASSWORD ortam değişkeni en az 10 karakter olmalı")

LIVE = os.environ.get("LIVE_TRADING", "").lower() == "true"
KEY, SECRET = os.environ.get("BINANCE_API_KEY", ""), os.environ.get("BINANCE_API_SECRET", "")
DATA_DIR = os.environ.get("DATA_DIR", "")
if LIVE and not (KEY and SECRET and DATA_DIR):
    raise SystemExit("Canlı mod için BINANCE_API_KEY, BINANCE_API_SECRET ve kalıcı diskteki DATA_DIR gerekli")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32)
app.config.update(SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12))

bot = Bot(Binance(KEY, SECRET), LIVE, DATA_DIR or "data")
threading.Thread(target=bot.run_forever, daemon=True).start()
login_guard = threading.Lock()


@app.get("/healthz")
def healthz():
    return "ok"


@app.route("/giris", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        with login_guard:
            if hmac.compare_digest(request.form.get("sifre", "").encode(), PASSWORD.encode()):
                session.permanent = True
                session["ok"] = True
                return redirect("/")
            threading.Event().wait(2)  # deneme yanılmayı yavaşlat
            error = "Şifre yanlış"
    return render_template("login.html", error=error)


@app.before_request
def guard():
    if request.path not in ("/giris", "/healthz") and not session.get("ok"):
        return redirect("/giris")


@app.get("/")
def index():
    meta = {k: {"ad": v[0], "p": v[2]} for k, v in INDICATORS.items()}
    return render_template("index.html", meta=meta, intervals=list(INTERVALS))


@app.get("/api/durum")
def status():
    return jsonify(bot.snapshot())


@app.post("/api/<action>")
def action(action):
    if not request.is_json:
        return jsonify(hata="JSON bekleniyor"), 415
    try:
        if action == "ayar":
            bot.set_config(request.get_json())
        elif action == "baslat":
            bot.start()
        elif action == "durdur":
            bot.stop()
        elif action == "kapat":
            bot.close_all()
        elif action == "sifirla":
            bot.reset()
        else:
            return jsonify(hata="Bilinmeyen işlem"), 404
    except (ValueError, TypeError, AttributeError, BinanceError) as e:
        return jsonify(hata=str(e)), 400
    return jsonify(bot.snapshot())


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)))
