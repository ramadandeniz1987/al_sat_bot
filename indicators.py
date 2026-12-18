"""İndikatörler. Her biri son KAPANMIŞ mum için (al_sinyali, sat_sinyali, açıklama) döndürür."""


def sma(v, n):
    return [None if i < n - 1 else sum(v[i - n + 1:i + 1]) / n for i in range(len(v))]


def ema(v, n):
    out, prev, k = [], None, 2 / (n + 1)
    seed = []
    for x in v:
        if x is None:
            out.append(None)
            continue
        if prev is None:
            seed.append(x)
            if len(seed) == n:
                prev = sum(seed) / n
        else:
            prev = x * k + prev * (1 - k)
        out.append(prev)
    return out


def wilder(v, n):
    out, prev = [], None
    for i in range(len(v)):
        if i == n - 1:
            prev = sum(v[:n]) / n
        elif i >= n:
            prev = (prev * (n - 1) + v[i]) / n
        out.append(prev)
    return out


def rsi(c, n):
    d = [c[i] - c[i - 1] for i in range(1, len(c))]
    up = wilder([max(x, 0) for x in d], n)
    dn = wilder([max(-x, 0) for x in d], n)
    out = [None]
    for u, l in zip(up, dn):
        if u is None:
            out.append(None)
        elif u == 0 and l == 0:
            out.append(50.0)
        else:
            out.append(100.0 if l == 0 else 100 - 100 / (1 + u / l))
    return out


def true_range(h, l, c):
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
                            for i in range(1, len(c))]


def cross_up(a, b):
    return a[-2] <= b[-2] and a[-1] > b[-1]


def cross_down(a, b):
    return a[-2] >= b[-2] and a[-1] < b[-1]


def ma_signal(fn, name, d, p):
    f, s = fn(d["c"], int(p["hizli"])), fn(d["c"], int(p["yavas"]))
    if p["mod"] == "kesisim":
        buy, sell = cross_up(f, s), cross_down(f, s)
    else:  # trend
        buy, sell = f[-1] > s[-1], f[-1] < s[-1]
    return buy, sell, f"{name} hızlı {f[-1]:.6g} / yavaş {s[-1]:.6g}"


def sig_ema(d, p):
    return ma_signal(ema, "EMA", d, p)


def sig_sma(d, p):
    return ma_signal(sma, "SMA", d, p)


def sig_rsi(d, p):
    r = rsi(d["c"], int(p["periyot"]))[-1]
    return r < p["al_alti"], r > p["sat_ustu"], f"RSI {r:.1f}"


def sig_macd(d, p):
    f, s = ema(d["c"], int(p["hizli"])), ema(d["c"], int(p["yavas"]))
    m = [None if a is None or b is None else a - b for a, b in zip(f, s)]
    sg = ema(m, int(p["sinyal"]))
    if p["mod"] == "kesisim":
        buy, sell = cross_up(m, sg), cross_down(m, sg)
    else:
        buy, sell = m[-1] > sg[-1], m[-1] < sg[-1]
    return buy, sell, f"MACD {m[-1]:.6g} / sinyal {sg[-1]:.6g}"


def sig_bollinger(d, p):
    n = int(p["periyot"])
    w = d["c"][-n:]
    mid = sum(w) / n
    sd = (sum((x - mid) ** 2 for x in w) / n) ** 0.5
    lo, hi, c = mid - p["sapma"] * sd, mid + p["sapma"] * sd, d["c"][-1]
    return c < lo, c > hi, f"Bollinger alt {lo:.6g} / üst {hi:.6g}"


def sig_stoch(d, p):
    n = int(p["periyot"])
    k = []
    for i in range(n - 1, len(d["c"])):
        hh, ll = max(d["h"][i - n + 1:i + 1]), min(d["l"][i - n + 1:i + 1])
        k.append(50.0 if hh == ll else 100 * (d["c"][i] - ll) / (hh - ll))
    dd = sma(k, int(p["d"]))[-1]
    return (k[-1] < p["al_alti"] and k[-1] > dd,
            k[-1] > p["sat_ustu"] and k[-1] < dd,
            f"Stokastik K {k[-1]:.1f} / D {dd:.1f}")


def sig_supertrend(d, p):
    h, l, c, n = d["h"], d["l"], d["c"], int(p["periyot"])
    atr = wilder(true_range(h, l, c), n)
    up = dn = None
    trend = []
    for i in range(n - 1, len(c)):
        mid = (h[i] + l[i]) / 2
        u, b = mid + p["carpan"] * atr[i], mid - p["carpan"] * atr[i]
        if up is None:
            up, dn, t = u, b, 1
        else:
            prev_up, prev_dn = up, dn
            up = u if u < prev_up or c[i - 1] > prev_up else prev_up
            dn = b if b > prev_dn or c[i - 1] < prev_dn else prev_dn
            t = 1 if c[i] > prev_up else -1 if c[i] < prev_dn else trend[-1]
        trend.append(t)
    if p["mod"] == "kesisim":
        buy, sell = trend[-2] < 0 < trend[-1], trend[-2] > 0 > trend[-1]
    else:
        buy, sell = trend[-1] > 0, trend[-1] < 0
    return buy, sell, "Supertrend " + ("yukarı" if trend[-1] > 0 else "aşağı")


def sig_adx(d, p):
    h, l, c, n = d["h"], d["l"], d["c"], int(p["periyot"])
    plus, minus = [], []
    for i in range(1, len(c)):
        u, v = h[i] - h[i - 1], l[i - 1] - l[i]
        plus.append(u if u > v and u > 0 else 0)
        minus.append(v if v > u and v > 0 else 0)
    tr = wilder(true_range(h, l, c)[1:], n)
    pdi, mdi = wilder(plus, n), wilder(minus, n)
    dx = []
    for t, a, b in zip(tr, pdi, mdi):
        if t is None:
            continue
        a, b = (100 * a / t, 100 * b / t) if t else (0, 0)
        dx.append(100 * abs(a - b) / (a + b) if a + b else 0)
    adx = wilder(dx, n)[-1]
    strong = adx >= p["esik"]
    last_up = pdi[-1] > mdi[-1]
    return strong and last_up, strong and not last_up, f"ADX {adx:.1f}"


def sig_volume(d, p):
    n = int(p["periyot"])
    avg = sum(d["v"][-n - 1:-1]) / n
    ok = d["v"][-1] > avg * p["carpan"]
    ratio = d["v"][-1] / avg if avg else 0
    return ok, ok, f"Hacim ortalamanın {ratio:.2f} katı"


# anahtar: (ekran adı, fonksiyon, {parametre: varsayılan})
INDICATORS = {
    "ema": ("EMA", sig_ema, {"hizli": 9, "yavas": 21, "mod": "kesisim"}),
    "sma": ("SMA", sig_sma, {"hizli": 20, "yavas": 50, "mod": "trend"}),
    "rsi": ("RSI", sig_rsi, {"periyot": 14, "al_alti": 30, "sat_ustu": 70}),
    "macd": ("MACD", sig_macd, {"hizli": 12, "yavas": 26, "sinyal": 9, "mod": "kesisim"}),
    "bollinger": ("Bollinger Bantları", sig_bollinger, {"periyot": 20, "sapma": 2.0}),
    "stoch": ("Stokastik", sig_stoch, {"periyot": 14, "d": 3, "al_alti": 20, "sat_ustu": 80}),
    "supertrend": ("Supertrend", sig_supertrend, {"periyot": 10, "carpan": 3.0, "mod": "trend"}),
    "adx": ("ADX (trend gücü)", sig_adx, {"periyot": 14, "esik": 25}),
    "hacim": ("Hacim filtresi", sig_volume, {"periyot": 20, "carpan": 1.5}),
}
