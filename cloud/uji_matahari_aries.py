"""Uji klaim "Matahari masuk Aries -> bull rally" — DIDAFTARKAN SEBELUM DIJALANKAN (14 Des 2026).

Klaim (time trader yang diikuti user, gambar "Siklus Matahari 2027: Aquarius -> Pisces ->
Aries"): sesudah Matahari masuk Aries, bersiap menikmati bull rally.

FAKTA ASTRONOMI: dalam zodiak tropis, Matahari masuk 0° Aries tepat di ekuinoks Maret —
SETIAP TAHUN, 20/21 Maret. Urutan Aquarius -> Pisces -> Aries juga terjadi tiap tahun di
tanggal yang hampir sama. Jadi klaim ini setara dengan klaim MUSIMAN: "musim Aries
(± 21 Mar - 20 Apr) dan sesudahnya cenderung naik", dan bisa diuji pada tiap tahun data.

UKURAN (ditetapkan sebelum melihat hasil):
  Musim     : 12 musim zodiak per tahun, dari masuknya Matahari ke tiap tanda (dihitung
              astro.py, bukan tabel tanggal).
  H1 (utama): return MUSIM ARIES (masuk Aries -> masuk Taurus, ~30 hari).
  H2        : return 90 hari sesudah masuk Aries ("rally" yang berlanjut).
  Pembanding: dalam TAHUN YANG SAMA, jendela sepanjang itu yang dimulai di 11 musim lain.
              Statistik = peringkat persentil musim Aries di antara 12 (0 = terburuk,
              1 = terbaik), dirata-rata lintas tahun. Nol (tanpa efek) = 0,5.
  p         : simulasi 100 rb kali peringkat acak seragam per tahun (satu sisi: Aries lebih
              baik).
  Aset      : BTC (Bitstamp 2012-2026) = UTAMA; S&P 500 & emas (riwayat Yahoo)
              sebagai pembanding berriwayat panjang.
HASIL (dijalankan sesudah commit kriteria 96c0fbe): BTC 2012-2025 persentil 0,513 p 0,42
-> TIDAK DIDUKUNG; S&P 500 1970-2025 0,458 p 0,84; emas 2001-2025 0,585 p 0,09.
KRITERIA: klaim DIDUKUNG untuk BTC bila rata-rata persentil Aries > 0,5 dengan p < 0,025
(Bonferroni 2 horizon) PADA H1. Selain itu: tidak didukung. Hasil apa adanya.

    python cloud/uji_matahari_aries.py
"""
import csv
import datetime as dt
import gzip
import json
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import astro  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TANDA = astro.ZODIAK              # "Aries", "Taurus", ...
UJI_ACAK = 100_000
BENIH = 20261214


def masuk_tanda(tahun):
    """{nama tanda: datetime UTC masuknya Matahari} untuk tanda yang dimasuki di `tahun`."""
    keluar = {}
    t = dt.datetime(tahun, 1, 1, tzinfo=dt.timezone.utc)
    akhir = dt.datetime(tahun + 1, 1, 1, tzinfo=dt.timezone.utc)
    def tanda_di(x):
        return int(astro.posisi(x)["Matahari"][0] // 30)
    sebelum = tanda_di(t)
    while t < akhir:
        t2 = t + dt.timedelta(hours=6)
        s = tanda_di(t2)
        if s != sebelum:
            a, b = t, t2                              # biseksi ke 1 menit
            while (b - a) > dt.timedelta(minutes=1):
                m = a + (b - a) / 2
                if tanda_di(m) == sebelum:
                    a = m
                else:
                    b = m
            keluar[TANDA[s]] = b
            sebelum = s
        t = t2
    return keluar


def muat_btc():
    tutup = {}
    with gzip.open(os.path.join(BASE_DIR, "data", "btc_daily_bitstamp.csv.gz"), "rt",
                   encoding="utf-8") as f:
        for b in csv.DictReader(f):
            try:
                c = float(b["close"])
            except (TypeError, ValueError):
                continue
            if c > 0:
                tutup[dt.date.fromisoformat(b["dt"][:10])] = c
    return tutup


def muat_yahoo(simbol):
    import jam_likuiditas as jl
    return {dt.date.fromisoformat(t): v for t, v in jl.harga_yahoo(simbol).items() if v}


def harga_pada(tutup, hari_urut, d):
    """Penutupan hari perdagangan pertama >= d."""
    import bisect
    i = bisect.bisect_left(hari_urut, d)
    return tutup[hari_urut[i]] if i < len(hari_urut) else None


def uji(tutup, nama):
    hari = sorted(tutup)
    tahun_awal, tahun_akhir = hari[0].year, hari[-1].year
    baris = []
    for th in range(tahun_awal, tahun_akhir + 1):
        masuk = masuk_tanda(th)
        masuk_th_depan = masuk_tanda(th + 1)
        awal_musim = sorted(masuk.items(), key=lambda kv: kv[1])
        if len(awal_musim) != 12:
            continue
        def ret(mulai, selesai):
            a = harga_pada(tutup, hari, mulai.date())
            b = harga_pada(tutup, hari, selesai.date())
            if not a or not b or selesai.date() > hari[-1] or mulai.date() < hari[0]:
                return None
            return b / a - 1
        # H1: return tiap musim (masuk tanda -> masuk tanda berikutnya)
        urut = awal_musim + [(TANDA[(TANDA.index(awal_musim[-1][0]) + 1) % 12],
                              min(v for v in masuk_th_depan.values()))]
        musim = {urut[i][0]: ret(urut[i][1], urut[i + 1][1]) for i in range(12)}
        # H2: 90 hari sesudah masuk tiap tanda
        r90 = {k: ret(v, v + dt.timedelta(days=90)) for k, v in masuk.items()}
        if any(v is None for v in musim.values()) or any(v is None for v in r90.values()):
            continue
        pers = {}
        for lab, data in (("H1", musim), ("H2", r90)):
            lain = [v for k, v in data.items() if k != "Aries"]
            pers[lab] = sum(1 for v in lain if v < data["Aries"]) / len(lain)
        baris.append({"tahun": th, "masuk_aries_utc": masuk["Aries"].isoformat(timespec="minutes"),
                      "aries_30h_persen": round(musim["Aries"] * 100, 1),
                      "aries_90h_persen": round(r90["Aries"] * 100, 1),
                      "median_musim_lain_persen": round(statistics.median(
                          v for k, v in musim.items() if k != "Aries") * 100, 1),
                      "persentil_H1": round(pers["H1"], 3), "persentil_H2": round(pers["H2"], 3)})
    n = len(baris)
    rng = random.Random(BENIH)
    hasil = {"aset": nama, "tahun": n,
             "rentang": f"{baris[0]['tahun']}-{baris[-1]['tahun']}" if baris else None}
    for lab in ("H1", "H2"):
        amati = statistics.fmean(b[f"persentil_{lab}"] for b in baris)
        lebih = sum(1 for _ in range(UJI_ACAK)
                    if statistics.fmean(rng.randrange(12) / 11 for _ in range(n)) >= amati)
        hasil[lab] = {"rata2_persentil_aries": round(amati, 3),
                      "p_satu_sisi": round((lebih + 1) / (UJI_ACAK + 1), 4)}
    hasil["aries_naik"] = f"{sum(1 for b in baris if b['aries_30h_persen'] > 0)} dari {n}"
    hasil["median_aries_30h_persen"] = round(statistics.median(b["aries_30h_persen"] for b in baris), 1)
    hasil["median_aries_90h_persen"] = round(statistics.median(b["aries_90h_persen"] for b in baris), 1)
    hasil["per_tahun"] = baris
    return hasil


def main():
    semua = {"didaftarkan": "2026-12-14"}
    for nama, muat in (("BTC", muat_btc), ("S&P 500", lambda: muat_yahoo("^GSPC")),
                       ("Emas", lambda: muat_yahoo("GC=F"))):
        h = uji(muat(), nama)
        semua[nama] = h
        print(f"{nama} {h['rentang']} ({h['tahun']} th): H1 musim Aries persentil "
              f"{h['H1']['rata2_persentil_aries']} p {h['H1']['p_satu_sisi']} · H2 90h "
              f"{h['H2']['rata2_persentil_aries']} p {h['H2']['p_satu_sisi']} · naik "
              f"{h['aries_naik']} · median Aries 30h {h['median_aries_30h_persen']}%, "
              f"90h {h['median_aries_90h_persen']}%")
    b = semua["BTC"]["H1"]
    semua["vonis_btc"] = ("DIDUKUNG" if b["rata2_persentil_aries"] > 0.5 and b["p_satu_sisi"] < 0.025
                          else "TIDAK DIDUKUNG")
    print("VONIS BTC:", semua["vonis_btc"])
    with open(os.path.join(BASE_DIR, "data", "uji_matahari_aries.json"), "w", encoding="utf-8",
              newline="\n") as f:
        json.dump(semua, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
