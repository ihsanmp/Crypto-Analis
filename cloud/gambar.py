"""Chart bergambar: candle, support/resistance, dan rencana entry/target/batal dari analisa.

    python cloud/gambar.py BTC --tf 4h --png btc.png
    python cloud/gambar.py BBCA.JK --pasar --png bbca.png

Semua garis dihitung KODE dari candle dan dari rencana yang tertulis di jawaban; model tidak
ikut menggambar, jadi tidak ada level yang bisa dikarang.

Yang TIDAK diklaim: area dan garis tren di proyek ini tidak lolos uji sebagai penunjuk arah.
Garis putih putus-putus adalah urutan kejadian yang diharapkan RENCANA, bukan ramalan.
"""
import argparse
import io
import math
import os
import sys
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WIB = timezone(timedelta(hours=7))
BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
NAMA_TF = {"1h": "1 jam", "4h": "4 jam", "1d": "harian", "1w": "mingguan"}
N_TAMPIL = {"1h": 170, "4h": 180, "1d": 170, "1w": 130}
MASA_DEPAN = 0.30            # ruang rencana di kanan, porsi dari jumlah candle
BIAS_TANPA_BELI = ("KURANGI", "HINDARI")
UMUR_RENCANA_HARI = 14


def angka(x):
    """12345.6 -> "12.346"; 0.04291 -> "0,04291". Gaya penulisan yang sama dengan jawaban bot."""
    a = abs(x)
    d = 0 if a >= 1000 else 2 if a >= 10 else 4 if a >= 0.1 else 5 if a >= 0.01 else 8
    return f"{x:,.{d}f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ------------------------------------------------------------------ candle

def ambil(simbol, pasar, tf):
    """(candles, nama sumber, asli) termasuk candle yang masih berjalan. RuntimeError bila gagal."""
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    import indicators
    dasar = "1d" if tf == "1w" else tf
    if pasar:
        import market
        rentang = {"1h": "1mo", "4h": "60d", "1d": "1y", "1w": "5y"}[tf]
        c, _, err = market.tarik(simbol, rentang, "1h" if tf == "4h" else dasar, berjalan=True)
        if err or not c:
            raise RuntimeError(err or "candle kosong")
        sumber, asli = "Yahoo Finance", True
        if tf == "4h":
            c = market.ke_4jam(c) + ([_gabung(c[len(c) // 4 * 4:])] if len(c) % 4 else [])
    else:
        c, sumber, mutu, err = indicators.fetch_base(simbol, None, dasar)
        if not c:
            _, cg, _ = indicators.resolve_ticker(simbol)
            if cg:
                c, sumber, mutu, err = indicators.fetch_base(simbol, cg, dasar)
        if not c:
            raise RuntimeError(err or "candle kosong")
        asli = mutu == "native"
        sumber = {"okx": "OKX", "coingecko": "CoinGecko"}.get(sumber, sumber.capitalize())
    if tf == "1w":
        c = indicators.aggregate_weekly(c)
    if len(c) < 30:
        raise RuntimeError(f"candle terlalu sedikit ({len(c)})")
    return c, sumber, asli


def _gabung(g):
    return [g[0][0], g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4],
            sum(x[5] for x in g)]


def atr(c, n=14):
    tr = [max(b[2] - b[3], abs(b[2] - a[4]), abs(b[3] - a[4])) for a, b in zip(c, c[1:])]
    return sum(tr[-n:]) / len(tr[-n:])


# ------------------------------------------------------------------ hitungan

def zona_harga(c, maks=2):
    """Area yang berulang kali membalikkan harga: titik swing yang berdekatan digabung.

    Maksimal `maks` di atas dan di bawah harga kini. {"bawah","atas","uji"}; `uji` = berapa
    titik swing jatuh di situ. Angka ini jumlah kejadian, bukan peluang.
    """
    from indicators import pivots
    a, harga = atr(c), c[-1][4]
    titik = sorted([(c[i][2], i) for i in pivots([x[2] for x in c], 5, "high")]
                   + [(c[i][3], i) for i in pivots([x[3] for x in c], 5, "low")])
    grup = []
    for p, i in titik:
        if grup and p - grup[-1][0][0] <= .9 * a:
            grup[-1].append((p, i))
        else:
            grup.append([(p, i)])
    zona = []
    for g in grup:
        if len(g) < 2:             # sekali tersentuh belum "area yang berulang kali membalik"
            continue
        lo, hi = g[0][0], g[-1][0]
        kurang = max(0.0, 0.45 * a - (hi - lo)) / 2
        zona.append({"bawah": lo - kurang, "atas": hi + kurang, "uji": len(g),
                     # Yang dekat harga dan baru saja diuji lebih berguna daripada yang jauh.
                     "_nilai": (len(g) + max(i for _, i in g) / len(c)
                                - abs((lo + hi) / 2 - harga) / a / 8)})
    keluar = []
    for sisi in ([z for z in zona if (z["bawah"] + z["atas"]) / 2 >= harga],
                 [z for z in zona if (z["bawah"] + z["atas"]) / 2 < harga]):
        dipilih = []
        for z in sorted(sisi, key=lambda z: -z["_nilai"]):
            # Dua area yang nyaris menempel terbaca sebagai satu area lebar.
            if len(dipilih) < maks and all(max(z["bawah"], y["bawah"]) - min(z["atas"], y["atas"])
                                           > .5 * a for y in keluar + dipilih):
                dipilih.append(z)
        keluar += dipilih
    for z in keluar:
        del z["_nilai"]
    return sorted(keluar, key=lambda z: z["bawah"])


def garis_tren(c):
    """[i1, harga1, i2, harga2] dari dua swing terakhir yang garisnya belum ditembus, atau None."""
    from indicators import pivots
    a, n = atr(c), len(c)
    for kind, kol, arah in (("low", 3, 1), ("high", 2, -1)):
        p = pivots([x[kol] for x in c], 5, kind)
        for j in range(len(p) - 1, 0, -1):
            for i in range(j - 1, max(-1, j - 5), -1):
                i1, i2 = p[i], p[j]
                y1, y2 = c[i1][kol], c[i2][kol]
                if i2 - i1 < 8 or n - i2 > n * 0.4 or arah * (y2 - y1) < 0.5 * a:
                    continue
                m = (y2 - y1) / (i2 - i1)
                if abs(c[-1][4] - (y1 + m * (n - 1 - i1))) > 3 * a:    # sudah jauh dari harga
                    continue
                if all(arah * (c[k][4] - (y1 + m * (k - i1))) > -0.15 * a for k in range(i1, n)):
                    return [i1, y1, i2, y2]
    return None


def rencana_dari_jawaban(isi, harga=None):
    """Rencana yang tertulis di jawaban bot, memakai pengurai rapor.py. None bila tak terbaca.

    `harga` dari candle lebih dipercaya daripada harga di teks, yang kadang tidak ditulis.
    """
    import rapor
    p = rapor.urai_panggilan(isi or "", harga)
    if not p:
        return None
    e = rapor.urai_entry(isi)
    h = harga or p["harga_saat_panggilan"]

    def wajar(y):                      # satu angka salah urai membuat seluruh candle jadi garis
        return y and h / 4 < y < h * 4
    return {"bias": p["bias"], "harga": h,
            "batal": p["level_invalid"] if wajar(p["level_invalid"]) else None,
            "target": sorted(t for t in p["level_target"] if wajar(t)), "entry": e["rata"] if e else None,
            "zona_entry": e["zona"] if e else [], "tanggal": None}


def rencana_tersimpan(simbol, baris=None, kini=None):
    """Rencana TERBUKA terakhir untuk aset ini di rapor.jsonl, paling tua UMUR_RENCANA_HARI."""
    import rapor
    kini = kini or datetime.now(timezone.utc)
    for p in reversed(baris if baris is not None else rapor._muat()):
        if (p.get("aset") or "").upper() != simbol.upper():
            continue
        try:
            t = datetime.strptime(p["tanggal_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            return None
        # Hanya yang TERAKHIR yang diperiksa: rencana lama yang masih "TERBUKA" sudah
        # digantikan panggilan sesudahnya, menggambarnya berarti menghidupkan level basi.
        if p.get("status") != "TERBUKA" or kini - t > timedelta(days=UMUR_RENCANA_HARI):
            return None
        return {"bias": p.get("bias"), "harga": p.get("harga_saat_panggilan"),
                "batal": p.get("level_invalid"), "target": sorted(p.get("level_target") or []),
                "entry": p.get("level_entry"), "zona_entry": [], "tanggal": t}
    return None


def periksa_rencana(r, c):
    """(rencana layak gambar | None, catatan). Rencana yang batal atau terlewat tidak digambar.

    25 Des 2026: rencana BTC 22 Des (masuk 42.450, target 47.300) masih "terbuka" padahal harga
    49.359 dan tidak pernah turun ke 42.450. Menggambarnya berarti menyajikan level basi.
    """
    if not r or not (r["target"] or r["batal"]):
        return None, None
    harga = c[-1][4]
    r = dict(r, terisi=False)
    masuk = r["entry"] or r["harga"] or harga
    if r.get("tanggal"):
        awal = min(r["tanggal"].timestamp() * 1000, c[-1][0])
        lalu = [x for x in c if x[0] >= awal]
        rendah, tinggi = min(x[3] for x in lalu), max(x[2] for x in lalu)
        tgl = f"{r['tanggal'].astimezone(WIB).day} {BULAN[r['tanggal'].astimezone(WIB).month - 1]}"
        if r["batal"] and rendah <= r["batal"]:
            return None, f"Rencana {tgl} sudah batal: harga menyentuh {angka(r['batal'])}."
        r["terisi"] = not r["entry"] or (rendah <= masuk if masuk <= r["harga"] else tinggi >= masuk)
        if r["target"] and not r["terisi"] and tinggi >= r["target"][0]:
            return None, (f"Rencana {tgl} tidak digambar: harga sudah mencapai target "
                          f"{angka(r['target'][0])} tanpa menyentuh harga masuk {angka(masuk)}. "
                          "Minta analisa baru untuk level yang berlaku sekarang.")
        if r["target"] and tinggi >= r["target"][-1]:
            return None, f"Rencana {tgl} selesai: target terakhir {angka(r['target'][-1])} tercapai."
    r["target"] = [t for t in r["target"] if t > masuk]
    # Kotak beli hanya untuk rencana yang lengkap dan urutannya masuk akal. HINDARI/KURANGI
    # sering tetap menulis rencana BERSYARAT ("baru masuk kalau ..."): digambar bila harga
    # masuknya ditulis, dan syaratnya disebut di kalimatnya.
    r["kotak"] = bool((r["bias"] not in BIAS_TANPA_BELI or r["entry"]) and r["target"] and r["batal"]
                      and r["batal"] < masuk < r["target"][0])
    r["masuk"] = masuk
    return r, None


def skenario(harga, r, lebar):
    """Titik [candle ke depan, harga] jalur yang diharapkan rencana. [] bila bukan rencana beli.

    HINDARI/KURANGI: jalurnya mulai di harga masuk, bukan di harga kini. Garis dari harga kini
    ke target akan terbaca "bakal naik", padahal analisanya menyuruh jangan beli sekarang.
    """
    if not r or not r["kotak"]:
        return []
    m, t = r["masuk"], r["target"]
    if r["terisi"]:                # sudah masuk: tinggal menuju target yang belum tercapai
        t = [y for y in t if y > harga]
        titik, m = [(0, harga)], min(m, harga)
        if not t:
            return []
    elif m < harga * 0.997:          # menunggu turun ke zona beli
        titik = [(0, harga), (.32, m)]
    elif m > harga * 1.003:        # menunggu tembus ke atas
        titik = [(0, harga), (.32, m)]
    else:
        titik = [(0, harga)]
    if r["bias"] in BIAS_TANPA_BELI and not r["terisi"]:
        titik = [(.32, m)]
    x = titik[-1][0]
    sisa = (0.94 - x) / (2 * len(t) - 1)
    bawah = m
    for i, y in enumerate(t):
        x += sisa
        titik.append((x, y))
        if i < len(t) - 1:
            x += sisa
            titik.append((x, y - .25 * (y - bawah)))
            bawah = y
    return [[a * lebar, b] for a, b in titik]


def susun(simbol, pasar=False, tf=None, rencana=None, nama=None, jawaban=""):
    """Bahan gambar: candle + semua garis. Timeframe dipilih supaya rencananya muat.

    `jawaban` = teks analisa; rencananya dibaca dari sana.
    """
    minta = tf
    if pasar:
        import market
        simbol = market.simbol_yahoo(simbol)
    tf = tf or ("1d" if pasar and not simbol.endswith(("=X", "=F")) else "4h")
    semua, sumber, asli = ambil(simbol, pasar, tf)
    c = semua[-N_TAMPIL[tf]:]
    if jawaban:
        rencana = rencana_dari_jawaban(jawaban, c[-1][4])
    if not minta and tf == "4h" and rencana:
        lo, hi = min(x[3] for x in c), max(x[2] for x in c)
        level = [y for y in [rencana["batal"], *rencana["target"]] if y]
        if any(y < lo - .4 * (hi - lo) or y > hi + .4 * (hi - lo) for y in level):
            tf = "1d"
            semua, sumber, asli = ambil(simbol, pasar, tf)
            c = semua[-N_TAMPIL[tf]:]
    import indicators
    tutup = [x[4] for x in semua]

    def garis(n):
        e = indicators.ema(tutup, n)
        e = [None] * (len(tutup) - len(e)) + e
        return e[-len(c):]
    r, catatan = periksa_rencana(rencana, c)
    lebar = max(12, round(len(c) * (MASA_DEPAN if r and r["kotak"] else .26)))
    return {"nama": nama or simbol, "tf": tf, "nama_tf": NAMA_TF[tf], "sumber": sumber,
            "asli": asli, "candles": c, "ema21": garis(21), "ema50": garis(50),
            "zona": zona_harga(c) if asli else [], "tren": garis_tren(c) if asli else None,
            "rencana": r, "catatan": catatan, "lebar_depan": lebar,
            "skenario": skenario(c[-1][4], r, lebar),
            "dibuat": datetime.now(WIB).strftime("%d ") + BULAN[datetime.now(WIB).month - 1]
            + datetime.now(WIB).strftime(" %Y %H:%M WIB")}


def _pct(x, dasar):
    return f"{(x / dasar - 1) * 100:+.1f}%".replace(".", ",")


def _tgl(r):
    t = r["tanggal"].astimezone(WIB)
    return f"{t.day} {BULAN[t.month - 1]}"


def _masuk(r, harga):
    """"tunggu turun ke 5.600" — kalimat masuknya, sesuai letak harga sekarang."""
    z = [y for a in r["zona_entry"] for y in a]
    teks = angka(r["masuk"])
    if z and max(z) - min(z) > .002 * r["masuk"]:
        teks = f"{angka(min(z))}-{angka(max(z))}" + (" bertahap" if len(r["zona_entry"]) > 1 else "")
    if r["terisi"]:
        return f"sudah masuk di {teks}"
    tunggu = "baru masuk kalau" if r["bias"] in BIAS_TANPA_BELI else "tunggu"
    if r["masuk"] < harga * .997 and not (z and harga <= max(z)):
        return f"{tunggu} turun ke {teks}"
    if r["masuk"] > harga * 1.003 and not (z and harga >= min(z)):
        return f"{tunggu} naik ke {teks}"
    return f"masuk di {teks}"


# Font bawaan Pillow tidak punya ketiga garis ini; tampilnya kotak kosong.
_GARIS = str.maketrans("\u2013\u2014\u2212", "---")


def kondisi(b):
    """Isi chart dalam satu-dua kalimat, untuk chart tanpa rencana."""
    harga, e1, e2 = b["candles"][-1][4], b["ema21"][-1], b["ema50"][-1]
    if not e1 or not e2:
        teks = []
    elif harga > max(e1, e2):
        teks = ["Harga di atas EMA 21 & 50"]
    elif harga < min(e1, e2):
        teks = ["Harga di bawah EMA 21 & 50"]
    else:
        teks = ["Harga di antara EMA 21 & 50"]
    di = [z for z in b["zona"] if z["bawah"] <= harga <= z["atas"]]
    atas = [z for z in b["zona"] if z["bawah"] > harga]
    bawah = [z for z in b["zona"] if z["atas"] < harga]
    if di:
        teks.append(f"sedang di area {angka(di[0]['bawah'])}-{angka(di[0]['atas'])}")
    if bawah:
        teks.append(f"support terdekat {angka(bawah[-1]['atas'])}")
    if atas:
        teks.append(f"resistance terdekat {angka(atas[0]['bawah'])}")
    return " · ".join(teks)


def _level(r):
    return sorted(y for y in [r["batal"], *r["target"]] if y)


def ringkas(b):
    """Maksud gambarnya dalam satu baris; ditulis DI gambar supaya tetap ada saat diteruskan."""
    r, harga = b["rencana"], b["candles"][-1][4]
    if not r:
        return kondisi(b)
    if r["kotak"]:
        teks = (f"{_masuk(r, harga)} · target {' / '.join(angka(t) for t in r['target'])}"
                f" · batal di {angka(r['batal'])}")
    else:
        teks = "level yang dipantau: " + " / ".join(angka(y) for y in _level(r))
    return f"Rencana {_tgl(r)}: {teks}" if r.get("tanggal") else teks[0].upper() + teks[1:]


def keterangan(b):
    """Teks di bawah gambar: apa yang ditunggu, ke mana, dan kapan rencananya batal."""
    c, r = b["candles"], b["rencana"]
    harga = c[-1][4]
    baris = [f"📊 {b['nama']} · {b['nama_tf']} · {angka(harga)}"]
    if r:
        baris.append(f"Sikap: {r['bias']}" + (f" (rencana {_tgl(r)})" if r.get("tanggal") else ""))
    if r and r["kotak"]:
        m = r["masuk"]
        teks = _masuk(r, harga)
        if r["bias"] in BIAS_TANPA_BELI:
            baris.append("⛔ Belum untuk dibeli sekarang. Rencana di bawah hanya berlaku kalau "
                         "syaratnya terpenuhi.")
        baris.append("🟦 Masuk: " + teks.replace("baru masuk kalau", "baru kalau").removeprefix("masuk "))
        baris.append("🟩 Target: " + ", lalu ".join(f"{angka(t)} ({_pct(t, m)})" for t in r["target"]))
        baris.append(f"🟥 Batal: kalau turun ke {angka(r['batal'])} ({_pct(r['batal'], m)})")
        baris.append("Persentase dihitung dari harga masuk. Garis putus-putus = jalur yang "
                     "diharapkan rencana, bukan ramalan.")
    elif r:
        baris.append("Tidak ada rencana beli yang lengkap, jadi hanya levelnya yang ditandai: "
                     + ", ".join(angka(y) for y in _level(r)))
    else:
        baris.append(kondisi(b) + ".")
        if b["catatan"]:
            baris.append(b["catatan"])
    if b["zona"]:
        baris.append("🟪 Ungu: support/resistance, area tempat harga berulang kali berbalik.")
    if not b["asli"]:
        baris.append("Sumber hanya memberi harga penutupan, jadi digambar sebagai garis.")
    baris.append(f"Data {b['sumber']}, {b['dibuat']}")
    return "\n".join(baris)


# ------------------------------------------------------------------ PNG

LATAR, GRID, TEKS = (19, 23, 34), (33, 38, 51), (164, 170, 184)
NAIK, TURUN = (255, 255, 255), (240, 190, 70)
UNGU, HIJAU, MERAH, BIRU = (103, 58, 183), (38, 166, 154), (239, 83, 80), (66, 133, 244)


def _pillow():
    import sentix                      # memasang Pillow sekali bila runner belum punya
    if sentix._pillow() is None:
        raise RuntimeError("Pillow tidak tersedia")
    from PIL import Image, ImageDraw, ImageFont
    return Image, ImageDraw, ImageFont


def _halus(titik, langkah):
    """Lengkung kosinus antar titik: tidak pernah melewati level yang dituju."""
    keluar = []
    for (x1, y1), (x2, y2) in zip(titik, titik[1:]):
        for k in range(langkah):
            s = k / langkah
            keluar.append((x1 + (x2 - x1) * s, y1 + (y2 - y1) * (1 - math.cos(math.pi * s)) / 2))
    return keluar + [tuple(titik[-1])]


def _sebar(y, jarak, atas, bawah):
    """Geser posisi label (urut dari atas) supaya tidak bertumpuk dan tetap di dalam bidang."""
    y = list(y)
    for i in range(1, len(y)):
        y[i] = max(y[i], y[i - 1] + jarak)
    if y and y[-1] > bawah:
        y[-1] = bawah
        for i in range(len(y) - 2, -1, -1):
            y[i] = min(y[i], y[i + 1] - jarak)
    return [max(v, atas) for v in y]


def png(b, lebar=1280, tinggi=1080):
    """Bahan -> bytes PNG. Huruf dibuat besar: di HP gambar ini tampil selebar ~400 titik."""
    Image, ImageDraw, ImageFont = _pillow()
    S = 2                              # digambar 2x lalu dikecilkan: garis jadi halus
    W, H = lebar * S, tinggi * S

    def huruf(n):
        return ImageFont.load_default(size=n * S)
    f = {n: huruf(n) for n in (22, 24, 27, 40)}
    c, r = b["candles"], b["rencana"]
    kotak = bool(r and r["kotak"])
    n, depan, harga = len(c), b["lebar_depan"], c[-1][4]
    kiri, kanan, atas, bawah = 16 * S, W - 188 * S, 132 * S, H - 54 * S
    lo, hi = min(x[3] for x in c), max(x[2] for x in c)
    if r:
        for y in [r["batal"], r["masuk"] if kotak else None, *r["target"]]:
            if y:
                lo, hi = min(lo, y), max(hi, y)
    ada_volume = max(x[5] for x in c) > 0
    lo, hi = lo - (.17 if ada_volume else .05) * (hi - lo), hi + .04 * (hi - lo)
    lb = (kanan - kiri) / (n + depan)
    tepi = kiri + (n + 1) * lb         # batas candle terakhir | ruang rencana

    def X(i):
        return kiri + (i + .5) * lb

    def Y(p):
        return bawah - (p - lo) / (hi - lo) * (bawah - atas)
    im = Image.new("RGB", (W, H), LATAR)
    d = ImageDraw.Draw(im)

    # kisi harga & tanggal
    kasar = (hi - lo) / 8
    pangkat = 10.0 ** math.floor(math.log10(kasar))
    jarak = next(m * pangkat for m in (1, 2, 2.5, 5, 10) if m * pangkat >= kasar)
    label_y = [k * jarak for k in range(math.ceil(lo / jarak), math.floor(hi / jarak) + 1)]
    for p in label_y:
        d.line([(kiri, Y(p)), (kanan, Y(p))], fill=GRID, width=S)
    tiap = max(1, round(n / 6))
    for i in range(tiap // 2, n, tiap):
        t = datetime.fromtimestamp(c[i][0] / 1000, WIB)
        teks = f"{t.day} {BULAN[t.month - 1]}" + (f" {t.year % 100}" if b["tf"] == "1w" else "")
        d.line([(X(i), atas), (X(i), bawah)], fill=GRID, width=S)
        d.text((X(i), bawah + 12 * S), teks, fill=TEKS, font=f[24], anchor="ma")

    # lapisan tembus pandang: area, kotak rencana, volume
    lap = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(lap)
    for z in b["zona"]:
        g.rectangle([kiri, Y(z["atas"]), tepi if kotak else kanan, Y(z["bawah"])],
                    fill=UNGU + (105,))
    if kotak:
        g.rectangle([tepi, Y(r["target"][-1]), kanan, Y(r["masuk"])], fill=HIJAU + (66,))
        g.rectangle([tepi, Y(r["masuk"]), kanan, Y(r["batal"])], fill=MERAH + (78,))
        for a, z in r["zona_entry"]:
            g.rectangle([tepi, Y(max(a, z)), kanan, Y(min(a, z))], fill=BIRU + (110,))
    if ada_volume:
        vmaks = max(x[5] for x in c)
        for i, x in enumerate(c):
            t = x[5] / vmaks * .13 * (bawah - atas)
            w = (HIJAU if x[4] >= x[1] else MERAH) if b["asli"] else TEKS
            g.rectangle([X(i) - lb * .36, bawah - t, X(i) + lb * .36, bawah], fill=w + (100,))
    im.paste(lap, (0, 0), lap)
    d = ImageDraw.Draw(im)

    # EMA: hijau saat EMA21 di atas EMA50, merah saat di bawah
    for nama in ("ema50", "ema21"):
        for i in range(1, n):
            a, z = b[nama][i - 1], b[nama][i]
            if a and z and b["ema21"][i] and b["ema50"][i] and lo < a < hi and lo < z < hi:
                d.line([(X(i - 1), Y(a)), (X(i), Y(z))], width=2 * S,
                       fill=(76, 175, 80) if b["ema21"][i] >= b["ema50"][i] else (229, 57, 53))
    if b["asli"]:
        for i, x in enumerate(c):
            w = NAIK if x[4] >= x[1] else TURUN
            d.line([(X(i), Y(x[2])), (X(i), Y(x[3]))], fill=w, width=S)
            y1, y2 = sorted((Y(x[1]), Y(x[4])))
            d.rectangle([X(i) - lb * .34, y1, X(i) + lb * .34, max(y2, y1 + S)], fill=w)
    else:
        d.line([(X(i), Y(x[4])) for i, x in enumerate(c)], fill=NAIK, width=2 * S)
    if b["tren"]:
        i1, y1, i2, y2 = b["tren"]
        m = (y2 - y1) / (i2 - i1)
        ujung = n - 1 + (0 if kotak else depan * .4)
        d.line([(X(i1), Y(y1)), (X(ujung), Y(y1 + m * (ujung - i1)))], fill=NAIK, width=2 * S)

    def putus(x1, x2, y, warna, isi=8, kosong=6):
        while x1 < x2:
            d.line([(x1, y), (min(x2, x1 + isi * S), y)], fill=warna, width=S)
            x1 += (isi + kosong) * S
    putus(kiri, kanan, Y(harga), (120, 126, 140), 3, 5)

    # jalur rencana
    if b["skenario"]:
        titik = [(X(n - 1 + i), Y(p)) for i, p in b["skenario"]]
        jalur, jauh, garis = _halus(titik, 160), 0, []
        for a, z in zip(jalur, jalur[1:]):
            if jauh % (22 * S) < 14 * S:
                garis.append(a)
            elif garis:
                d.line(garis, fill=NAIK, width=3 * S, joint="curve")
                garis = []
            jauh += math.dist(a, z)
        d.line([*garis, jalur[-1]], fill=NAIK, width=3 * S, joint="curve")
        x2, y2 = jalur[-1]
        d.polygon([(x2, y2), (x2 - 9 * S, y2 + 17 * S), (x2 + 9 * S, y2 + 17 * S)], fill=NAIK)
        for p in ([] if r["terisi"] else [r["masuk"]]):
            x = next(x for x, y in titik if abs(y - Y(p)) < 1)
            d.ellipse([x - 7 * S, Y(p) - 7 * S, x + 7 * S, Y(p) + 7 * S], fill=BIRU, outline=NAIK,
                      width=2 * S)

    # nama area: di ruang kosong kanan, atau di kiri bila kanan dipakai rencana
    for z in b["zona"]:
        jenis = ("Resistance" if z["bawah"] > harga else "Support" if z["atas"] < harga
                 else "Area kini")
        x, jangkar = (kiri + 8 * S, "lm") if kotak else (kanan - 8 * S, "rm")
        d.text((x, (Y(z["atas"]) + Y(z["bawah"])) / 2), f"{jenis} · {z['uji']}x mantul",
               fill=(224, 212, 250), font=f[22], anchor=jangkar, stroke_width=3 * S,
               stroke_fill=LATAR)

    # kolom kanan: nama level + harganya, dihubungkan ke ketinggian sebenarnya
    tanda = [(harga, "Harga kini", (255, 255, 255), LATAR)]
    if r:
        m = r["masuk"]
        for i, t in enumerate(r["target"], 1):
            nama = "Target" if len(r["target"]) == 1 else f"Target {i}"
            tanda.append((t, f"{nama} {_pct(t, m)}" if kotak else "Level",
                          HIJAU if kotak else BIRU, NAIK))
        if kotak:
            tanda.append((m, "Rata2 masuk" if len(r["zona_entry"]) > 1 else "Masuk", BIRU, NAIK))
        if r["batal"]:
            tanda.append((r["batal"], f"Batal {_pct(r['batal'], m)}" if kotak else "Level",
                          MERAH if kotak else BIRU, NAIK))
    tanda.sort(key=lambda x: -x[0])
    t2 = 30 * S                        # setengah tinggi kartu
    pos = _sebar([Y(x[0]) for x in tanda], 2 * t2 + 3 * S, atas + t2, bawah - t2)
    for p in label_y:
        if atas < Y(p) < bawah - 10 * S and all(abs(Y(p) - y) > t2 + 14 * S for y in pos):
            d.text((kanan + 14 * S, Y(p)), angka(p), fill=TEKS, font=f[24], anchor="lm")
    for y, (p, teks, w, tw) in zip(pos, tanda):
        if teks != "Harga kini":
            putus(tepi if kotak else kiri, kanan, Y(p), w)
        d.line([(kanan, Y(p)), (kanan + 10 * S, y)], fill=w, width=2 * S)
        d.rounded_rectangle([kanan + 8 * S, y - t2, W - 4 * S, y + t2], 5 * S, fill=w)
        d.text((kanan + 15 * S, y - 13 * S), teks, fill=tw, font=f[22], anchor="lm")
        d.text((kanan + 15 * S, y + 12 * S), angka(p), fill=tw, font=f[27], anchor="lm")

    # kepala: apa ini, berapa harganya, dan apa maksudnya
    ganti = round((harga / c[-2][4] - 1) * 100, 2) + 0.0
    d.text((kiri, 12 * S), f"{b['nama']} · {b['nama_tf']}".translate(_GARIS), fill=NAIK, font=f[40])
    if r:                              # lencana sikap, terbaca sebelum yang lain
        x = kiri + d.textlength(f"{b['nama']} · {b['nama_tf']}", font=f[40]) + 22 * S
        w = {"AKUMULASI": HIJAU, "KURANGI": MERAH, "HINDARI": MERAH}.get(r["bias"], (214, 158, 46))
        d.rounded_rectangle([x, 17 * S, x + d.textlength(r["bias"], font=f[27]) + 26 * S, 57 * S],
                            8 * S, fill=w)
        d.text((x + 13 * S, 37 * S), r["bias"], fill=NAIK, font=f[27], anchor="lm")
    d.text((W - 10 * S, 12 * S), angka(harga), fill=HIJAU if ganti >= 0 else MERAH, font=f[40],
           anchor="ra")
    teks, n_huruf = ringkas(b), 28
    while n_huruf > 17 and d.textlength(teks, font=huruf(n_huruf)) > W - 26 * S:
        n_huruf -= 1
    d.text((kiri, 70 * S), teks.translate(_GARIS), fill=(255, 224, 130) if r else TEKS, font=huruf(n_huruf))
    keluar = io.BytesIO()
    im.resize((lebar, tinggi), Image.LANCZOS).save(keluar, "PNG", optimize=True)
    return keluar.getvalue()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("simbol")
    ap.add_argument("--pasar", action="store_true", help="saham/forex/komoditas (Yahoo)")
    ap.add_argument("--tf", choices=list(NAMA_TF))
    ap.add_argument("--png")
    ap.add_argument("--jawaban", help="berkas teks jawaban analisa yang rencananya digambar")
    a = ap.parse_args()
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    r = rencana_tersimpan(a.simbol)
    if a.jawaban:
        with open(a.jawaban, encoding="utf-8") as f:
            r = rencana_dari_jawaban(f.read())
    b = susun(a.simbol, a.pasar, a.tf, r)
    if a.png:
        with open(a.png, "wb") as f:
            f.write(png(b))
    print(keterangan(b))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
