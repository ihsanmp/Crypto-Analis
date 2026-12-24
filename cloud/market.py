"""OHLC + indikator untuk SAHAM dan FOREX — memakai mesin indikator yang sama dengan crypto.

Kenapa cukup satu file kecil: cloud/indicators.py sebenarnya AGNOSTIK ASET — ia hanya butuh
deret candle [ts_ms, open, high, low, close, volume]. Jadi seluruh perhitungan (EMA
13/21/33/50/100/200, RSI14, Stoch 5-3-3, Bollinger+MidBand, ATR, SuperTrend, Pivot,
Fibonacci, struktur, volume) dipakai ulang apa adanya. Yang ditambahkan di sini hanya
penarik datanya.

SUMBER: Yahoo Finance chart API — gratis, tanpa API key, mencakup saham global dan pasangan
forex. Sudah diuji hidup untuk AAPL dan EURUSD=X.

BATASAN YANG HARUS DISAMPAIKAN APA ADANYA:
  - Yahoo Finance adalah API TIDAK RESMI. Bisa berubah, membatasi laju, atau memblokir IP
    datacenter sewaktu-waktu. Kalau gagal, katakan datanya tidak tersedia — jangan mengarang.
  - Saham & forex TIDAK buka 24 jam. Di luar sesi, candle terakhir adalah penutupan sesi
    sebelumnya — itu wajar, bukan data basi. Akhir pekan & libur bursa juga kosong.
  - Yahoo tidak menyediakan candle 4 jam; 4H di sini DIBANGUN dari candle 1 jam.
  - Volume forex dari Yahoo umumnya nol/tidak bermakna — jangan menilai breakout dari volume
    pada pasangan mata uang.

Pemakaian:
    python cloud/market.py AAPL              # saham
    python cloud/market.py EURUSD --forex    # forex (otomatis jadi EURUSD=X)
    python cloud/market.py BBCA.JK           # bursa non-AS pakai akhiran Yahoo
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from indicators import aggregate_weekly, analyze  # noqa: E402  (mesin indikator dipakai ulang)

UA = {"User-Agent": "Mozilla/5.0 (compatible; riset-pasar/1.0)"}
YF = "https://query1.finance.yahoo.com/v8/finance/chart/"
TIMEOUT = 20


_PASANGAN = re.compile(r"^(EUR|GBP|USD|AUD|NZD|CAD|CHF|JPY)(USD|JPY|EUR|GBP|CHF|CAD|AUD|NZD)$")
_LOGAM = {"XAUUSD": "GC=F", "XAGUSD": "SI=F"}


def simbol_yahoo(simbol):
    """Pasangan mata uang -> akhiran =X; XAU/XAGUSD -> kontrak berjangka.

    Cek sumber di runner 18 Okt 2026: bot merutekan "analisa eurusd" dengan simbol mentah
    EURUSD. Hanya market.py main yang menambah =X (lewat --forex); backtest, proyeksi,
    kejutan, dan banding memanggil tarik() langsung -> Yahoo 404 di LIMA blok setiap
    analisa forex. Dinormalkan di sini supaya semua pemanggil ikut benar. Ticker ambigu
    (GOLD = Barrick Gold) sengaja TIDAK dipetakan di lapisan ini."""
    s = (simbol or "").upper()
    if s in _LOGAM:
        return _LOGAM[s]
    m = _PASANGAN.match(s)
    if m and m.group(1) != m.group(2):
        return s + "=X"
    return simbol


def penutupan_sebelumnya(harian, meta):
    """Penutupan sesi SEBELUM sesi harga terakhir. None kalau tak bisa dipastikan.

    `chartPreviousClose` adalah penutupan sebelum AWAL rentang grafik. Dengan range=2y itu
    harga dua tahun lalu: emas tertulis 2.628 padahal kemarin 3.636 (run 51021065203).
    """
    waktu = (meta or {}).get("regularMarketTime")
    if not waktu:
        return (meta or {}).get("previousClose")
    geser = meta.get("gmtoffset") or 0

    def hari(detik):
        return datetime.fromtimestamp(detik + geser, tz=timezone.utc).date()
    lalu = [c[4] for c in harian or [] if hari(c[0] / 1000) < hari(waktu)]
    return round(lalu[-1], 8) if lalu else meta.get("previousClose")


JEDA_TUTUP = 20 * 60       # Yahoo menunda harga sampai ~15 menit; tunggu candle-nya final


def masih_berjalan(detik, meta, sekarang=None):
    """True bila candle berwaktu `detik` milik sesi yang belum tutup.

    Saham punya jam tutup, jadi candle hari ini SAH begitu bursanya tutup. Aturan lama
    (buang semua yang bertanggal hari ini, UTC) membuat analisa BBCA jam 19.53 WIB memakai
    penutupan 21 Des, padahal bursa Jakarta sudah tutup empat jam (run 51062217204).
    Forex, komoditas, dan kripto berdagang hampir 24 jam: tetap memakai tanggal UTC.
    """
    sekarang = sekarang or datetime.now(timezone.utc).timestamp()
    meta = meta or {}
    sesi = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    if (meta.get("instrumentType") in ("EQUITY", "ETF", "INDEX")
            and sesi.get("start") and sesi.get("end")):
        geser = meta.get("gmtoffset") or 0
        if (detik + geser) // 86400 < (sesi["start"] + geser) // 86400:
            return False
        return sekarang < sesi["end"] + JEDA_TUTUP

    def hari(d):
        return datetime.fromtimestamp(d, tz=timezone.utc).date()
    return hari(detik) >= hari(sekarang)


def tarik(simbol, rentang, interval, berjalan=False):
    """Ambil candle dari Yahoo. Return (candles, meta, error).

    berjalan=True menyertakan candle yang belum tutup: untuk GAMBAR, bukan untuk indikator."""
    simbol = simbol_yahoo(simbol)
    try:
        import yahoo   # cadangan host query2 + coba ulang saat 429/5xx/timeout
        d = yahoo.chart(simbol, f"range={rentang}&interval={interval}", timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        return None, None, f"HTTP {e.code}"
    except Exception as e:
        return None, None, f"{type(e).__name__}"

    hasil = ((d.get("chart") or {}).get("result") or [None])[0]
    if not hasil:
        err = ((d.get("chart") or {}).get("error") or {}).get("description")
        return None, None, err or "simbol tidak ditemukan"

    ts = hasil.get("timestamp") or []
    q = ((hasil.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = (q.get("open") or [], q.get("high") or [], q.get("low") or [],
                     q.get("close") or [], q.get("volume") or [])
    candles = []
    for i, t in enumerate(ts):
        try:
            # Candle yang belum lengkap (nilai None) dibuang — bukan ditambal, supaya
            # indikator tidak dihitung dari angka karangan.
            if None in (o[i], h[i], l[i], c[i]):
                continue
            candles.append([int(t) * 1000, float(o[i]), float(h[i]), float(l[i]),
                            float(c[i]), float((v[i] if i < len(v) and v[i] else 0) or 0)])
        except (IndexError, TypeError):
            continue
    # Buang HANYA candle yang masih berjalan (lihat masih_berjalan), bukan candle terakhir
    # secara membabi buta. Yahoo mengirim hari perdagangan yang belum settle dengan close
    # None — itu sudah tersaring di atas. Kalau setelah itu candle terakhir dibuang lagi
    # (drop_unclosed), satu hari perdagangan yang SAH ikut hilang: pernah membuat analisa
    # NVDA memakai candle 30 Juli padahal 31 Juli sudah tutup dan tersedia.
    if not berjalan:
        candles = [c for c in candles if not masih_berjalan(c[0] / 1000, hasil.get("meta"))]
    if len(candles) < 40:
        return None, hasil.get("meta"), f"candle terlalu sedikit ({len(candles)})"
    return candles, hasil.get("meta"), None


def ke_4jam(satu_jam):
    """Yahoo tidak punya candle 4 jam — dibangun dari 1 jam (4 batang per kelompok)."""
    keluar = []
    for i in range(0, len(satu_jam) - 3, 4):
        grup = satu_jam[i:i + 4]
        keluar.append([grup[0][0], grup[0][1], max(g[2] for g in grup),
                       min(g[3] for g in grup), grup[-1][4], sum(g[5] for g in grup)])
    return keluar


_PANDUAN_STATIS = ("acuan", "cara_baca", "cara_pakai", "arti", "acuan_penilaian")


def buang_panduan(obj):
    """Buang panduan statis rekursif. Peringatan AKTIF (mis. quality/indikator_rentang)
    sengaja TIDAK termasuk — itu pengaman mutu, bukan hiasan."""
    if isinstance(obj, dict):
        return {k: buang_panduan(v) for k, v in obj.items() if k not in _PANDUAN_STATIS}
    if isinstance(obj, list):
        return [buang_panduan(v) for v in obj]
    return obj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("simbol", help="AAPL, MSFT, NVDA, EURUSD, XAUUSD (fokus: saham luar negeri)")
    ap.add_argument("--forex", action="store_true", help="tambahkan akhiran =X untuk pasangan mata uang")
    ap.add_argument("--ringkas", action="store_true",
                    help="buang panduan statis (acuan/cara_baca) — hemat token")
    args = ap.parse_args()

    simbol = args.simbol.upper().replace("$", "")
    # Komoditas dipetakan ke kontrak berjangka; "XAUUSD=X" tidak ada di Yahoo (404).
    # "GOLD" di NYSE adalah Barrick Gold Corp (saham tambang), BUKAN logamnya.
    KOMODITAS = {"GOLD": "GC=F", "EMAS": "GC=F", "XAUUSD": "GC=F", "XAU": "GC=F",
                 "SILVER": "SI=F", "PERAK": "SI=F", "XAGUSD": "SI=F", "XAG": "SI=F",
                 "OIL": "CL=F", "MINYAK": "CL=F", "WTI": "CL=F"}
    if simbol in KOMODITAS:
        simbol = KOMODITAS[simbol]
    elif args.forex and not simbol.endswith(("=X", "=F")):
        simbol += "=X"
    jenis = "komoditas" if simbol.endswith("=F") else ("forex" if simbol.endswith("=X") else "saham")

    hasil = {
        "simbol": simbol,
        "jenis": jenis,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "sumber": "Yahoo Finance (gratis, tanpa API key, API TIDAK RESMI)",
        "peringatan": [
            "Yahoo Finance API tidak resmi — bisa berubah/memblokir sewaktu-waktu.",
            "Pasar TIDAK 24 jam: di luar sesi, candle terakhir = penutupan sesi sebelumnya "
            "(wajar, bukan data basi). Akhir pekan & libur bursa kosong.",
            "4H dibangun dari candle 1 jam (Yahoo tidak menyediakan 4H).",
        ],
    }
    if jenis == "forex":
        hasil["peringatan"].append(
            "Volume forex dari Yahoo umumnya nol — JANGAN menilai breakout dari volume.")
    elif jenis == "komoditas":
        # Kontrak berjangka PUNYA volume sungguhan (CL=F ~200 rb kontrak/hari), jadi
        # peringatan "volume nol" milik forex salah di sini. Jebakannya lain: pergantian
        # kontrak front-month.
        hasil["peringatan"].append(
            "Volume = kontrak berjangka front-month: bermakna, tapi melonjak/anjlok di "
            "sekitar pergantian kontrak (roll) — jangan baca lonjakan di hari roll sebagai "
            "breakout.")

    # Harian: 2 tahun supaya EMA200 terisi. Weekly dibangun dari harian (identik weekly asli).
    harian, meta, err = tarik(simbol, "2y", "1d")
    if err:
        hasil["error"] = f"Gagal mengambil data harian: {err}"
        hasil["saran"] = ("Cek penulisan simbol. Bursa non-AS perlu akhiran Yahoo "
                          "(mis. BBCA.JK, VOD.L). Forex pakai --forex (EURUSD -> EURUSD=X).")
        print(json.dumps(buang_panduan(hasil) if args.ringkas else hasil, indent=2, ensure_ascii=False))
        return

    if meta:
        hasil["profil"] = {
            "nama_bursa": meta.get("fullExchangeName"),
            "mata_uang": meta.get("currency"),
            "harga_terakhir": meta.get("regularMarketPrice"),
            "penutupan_sebelumnya": penutupan_sebelumnya(harian, meta),
            "zona_waktu": meta.get("exchangeTimezoneName"),
        }

    tf = {}
    tf["1d"] = analyze(harian, drop_unclosed=False)
    tf["1d"]["source"] = "yahoo finance"
    tf["1d"]["quality"] = "native"

    mingguan = aggregate_weekly(harian)
    # Buang pekan yang MASIH BERJALAN. Penyaringan harian hanya membuang candle bertanggal
    # hari ini, sehingga pekan berjalan tetap terbentuk — dan pada hari Selasa isinya baru
    # SATU hari (Senin). Memakainya berarti menilai "Weekly" dari data satu hari.
    # Contoh nyata: AAPL pada Selasa 4 Agu 2026 menghasilkan candle mingguan berisi Senin saja.
    if mingguan:
        senin_ini = datetime.now(timezone.utc).toordinal() - datetime.now(timezone.utc).weekday()
        akhir = datetime.fromtimestamp(mingguan[-1][0] / 1000, tz=timezone.utc)
        senin_terakhir = akhir.toordinal() - akhir.weekday()
        if senin_terakhir >= senin_ini:
            mingguan = mingguan[:-1]

    if len(mingguan) >= 40:
        tf["1w"] = analyze(mingguan, drop_unclosed=False)
        tf["1w"]["source"] = "yahoo finance (agregasi harian->mingguan)"
        tf["1w"]["quality"] = "exact"
    else:
        tf["1w"] = {"error": f"candle mingguan tidak cukup ({len(mingguan)})"}

    satu_jam, _, err_h = tarik(simbol, "60d", "1h")
    if err_h or not satu_jam:
        tf["4h"] = {"error": f"data 1 jam tidak tersedia ({err_h or 'kosong'})"}
    else:
        empat = ke_4jam(satu_jam)
        tf["4h"] = analyze(empat, drop_unclosed=False) if len(empat) >= 40 else {
            "error": f"candle 4 jam tidak cukup ({len(empat)})"}
        if "error" not in tf["4h"]:
            tf["4h"]["source"] = "yahoo finance (agregasi 1 jam->4 jam)"
            tf["4h"]["quality"] = "exact"

    hasil["timeframes"] = tf
    hasil["indicator_settings"] = ("EMA 13/21/33/50/100/200 (cross 13x21), RSI 14 (Wilder), "
                                   "Stoch 5-3-3, BB+MidBand EMA 20 (mult 2 & 1), ATR 14 + "
                                   "trailing 3x, SuperTrend 10x3, Pivot standar, Fibonacci")
    print(json.dumps(buang_panduan(hasil) if args.ringkas else hasil, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
