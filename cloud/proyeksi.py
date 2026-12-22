"""Proyeksi target harga yang DITURUNKAN dari data, plus penguji target yang diajukan user.

Dua kebutuhan berbeda, dan yang kedua justru lebih penting:

1. "Sejauh apa harga masuk akal bergerak dalam N hari?" -> sebaran dari sejarahnya sendiri,
   bukan angka bulat yang enak didengar.
2. "Solana berpotensi naik sampai $200, betul?" -> ini HIPOTESIS yang harus DIUJI. Tanpa
   alat, model cenderung mencari level yang kebetulan dekat $200 lalu menyebutnya
   konfluensi. Dengan --target, angka itu diukur: berapa ATR jauhnya, persentil berapa dari
   gerakan historis, dan berapa sering harga benar-benar mencapainya dalam jendela sepanjang
   itu. Kalau jawabannya 4% dari kejadian, itu yang dilaporkan.

SEMUA angka di sini turunan HARGA. Itu SATU kategori sinyal, bukan konfluensi — lihat
aturan konfluensi di seed peran. Proyeksi ini tidak tahu apa-apa soal on-chain, makro, arus
dana, atau posisi, dan tidak boleh disajikan seolah tahu.

Pemakaian:
    python cloud/proyeksi.py SOL --hari 60
    python cloud/proyeksi.py SOL --hari 60 --target 200
    python cloud/proyeksi.py GOLD --pasar --hari 30 --target 4000
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PERSENTIL = (10, 25, 50, 75, 90)
# Tangga level yang dilaporkan. Angkanya sama dengan persentil di atas, tapi yang
# DISAJIKAN adalah peluangnya, bukan label p-nya: "p75" menuntut pembacanya membalik
# sendiri jadi 25%, dan arah pembalikannya BERBEDA untuk sisi atas dan sisi bawah
# (p90 puncak = peluang 10%, tapi p10 dasar = peluang 10%). Itu jebakan yang sudah
# memakan tempat sendiri di analisa.md hanya untuk menjelaskannya.
#
# Peluangnya DICACAH LANGSUNG dari jendela, bukan diturunkan dengan membalik persentil:
# salah tanda menghasilkan angka yang terlihat meyakinkan tapi terbalik, dan mencacah
# tidak bisa salah tanda. Hubungan peluang <-> persentil dipakai sebagai pemeriksa silang
# di tes, bukan sebagai cara menghitungnya.


# PREDIKSI HARGA PENUTUPAN per horizon — permintaan user 15 Okt 2026 ("prediksi harga
# daily, weekly"). Metodenya jalan acak: median = harga terakhir, lebar = sigma 90 hari *
# akar(h). Itu pemenang uji sebelumnya untuk harga PENUTUP (uji_timesfm.py: TimesFM 6-11%
# lebih buruk, sebaran empiris juga kalah). Kalibrasinya diukur uji_prediksi.py, aturan
# ditetapkan sebelum melihat hasil, BTC 2012-2026 — angkanya disematkan di sini supaya
# ikut ke setiap jawaban.
JENDELA_SIGMA = 90
Z_KUANTIL = {10: -1.2816, 25: -0.6745, 50: 0.0, 75: 0.6745, 90: 1.2816}
# Horizon 1 hari memakai EWMA (RiskMetrics lambda 0,94), bukan sigma 90 hari: satu-satunya
# yang lolos uji_garch.py (kriteria dikunci 28 Okt 2026 sebelum dijalankan) — QLIKE lebih
# baik di 6/6 aset, BTC p 0,0067, unggul di kedua paruh, cakupan tidak memburuk. Untuk 7 &
# 30 hari tidak ada yang lolos (GARCH lebih tajam tapi kisarannya terlalu lebar, 84-91%).
LAMBDA_EWMA = 0.94
HORIZON_EWMA = {1}
KALIBRASI_PREDIKSI = {
    # horizon: (cakupan p10-p90 semua / 2019-2026, cakupan p25-p75 semua / 2019-2026,
    #           porsi ditutup lebih tinggi)
    1: ("83,7% / 83,6%", "62,1% / 61,5%", "52,5%"),     # EWMA (uji_garch.py)
    7: ("79,5% / 82,7%", "57,7% / 60,7%", "55,3%"),
    30: ("75,0% / 76,3%", "51,0% / 51,3%", "58,5%"),
}


def _label_horizon(h):
    return {1: "besok (1 hari)", 7: "1 minggu", 14: "2 minggu", 30: "1 bulan"}.get(
        h, f"{h} hari")


def candle_dalam(hari, pasar):
    """Jumlah candle harian dalam `hari` hari KALENDER.

    Kripto berdagang tiap hari; saham, forex, dan komoditas lima hari sepekan. Sampai 22 Des
    2026 "OUTLOOK 60 HARI (s/d 20 Februari)" untuk BBCA dicacah dari 60 candle = ~84 hari,
    jadi jangkauannya melebar melewati tanggal yang ditulis.
    """
    return max(1, round(hari * 5 / 7)) if pasar else hari


def prediksi_harga(candles, horizon, simbol="", pasar=False):
    """Kisaran harga PENUTUPAN di akhir tiap horizon, beserta kalibrasi terukurnya."""
    import math
    import statistics
    tutup = [c[4] for c in candles if c[4]]
    if len(tutup) < JENDELA_SIGMA + 2:
        return {"tidak_tersedia": f"riwayat {len(tutup)} hari, perlu > {JENDELA_SIGMA}"}
    r = [math.log(tutup[j] / tutup[j - 1]) for j in range(len(tutup) - JENDELA_SIGMA, len(tutup))]
    sigma = statistics.pstdev(r)
    # EWMA atas SELURUH riwayat, dimulai dari varians 90 hari pertama.
    semua = [math.log(tutup[j] / tutup[j - 1]) for j in range(1, len(tutup))]
    v = statistics.pvariance(semua[:JENDELA_SIGMA])
    for x in semua:
        v = LAMBDA_EWMA * v + (1 - LAMBDA_EWMA) * x * x
    sigma_ewma = math.sqrt(v)
    harga = tutup[-1]
    baris = []
    for h in horizon:
        n = candle_dalam(h, pasar)
        s_h = (sigma_ewma if h in HORIZON_EWMA else sigma) * math.sqrt(n)
        q = {p: harga * math.exp(z * s_h) for p, z in Z_KUANTIL.items()}
        naik = [tutup[i + n] > tutup[i] for i in range(len(tutup) - n)]
        item = {
            "horizon": _label_horizon(h), "horizon_hari": h,
            "kisaran_80_persen": [round(q[10], 8), round(q[90], 8)],
            "kisaran_50_persen": [round(q[25], 8), round(q[75], 8)],
            "titik_tengah": round(q[50], 8),
            # Jarak KEDUA sisi ditulis eksplisit. Versi pertama memberi "lebar total" 5,08%
            # dan model menulisnya "±5%" — padahal -2,5% s/d +2,6%.
            "jarak_80_dari_harga": f"{(q[10] / harga - 1) * 100:+.1f}% s/d "
                                   f"{(q[90] / harga - 1) * 100:+.1f}%",
            "jarak_50_dari_harga": f"{(q[25] / harga - 1) * 100:+.1f}% s/d "
                                   f"{(q[75] / harga - 1) * 100:+.1f}%",
            # Rentang & peringatan sampel pendek: bila sumber harga jatuh ke cadangan ber-
            # riwayat ~1 tahun, "31,5% dari 276 jendela" sempat disajikan sebagai "base rate
            # historis BTC" (uji 16 Okt 2026), padahal run sebelumnya 42,9% dari 631.
            "riwayat_aset_ini_ditutup_lebih_tinggi": (
                f"{100 * sum(naik) / len(naik):.1f}% dari {len(naik)} jendela "
                f"(riwayat {len(tutup) / candle_dalam(365, pasar):.1f} tahun"
                + ("; SAMPEL PENDEK — bukan laju dasar jangka panjang, sebut begitu)"
                   if len(tutup) < 3 * candle_dalam(365, pasar) else ")")
                if naik else None),
        }
        kal = KALIBRASI_PREDIKSI.get(h)
        item["kalibrasi_terukur"] = (
            {"kisaran_80_benar": kal[0], "kisaran_50_benar": kal[1],
             "btc_ditutup_lebih_tinggi_2012_2026": kal[2],
             "diuji_pada": ("BTC harian 2012-2026 (semua / 2019-2026), "
                            + ("uji_garch.py (EWMA)" if h in HORIZON_EWMA else "uji_prediksi.py")),
             # Arah pembacaannya sempat terbalik di jawaban produksi ("80-84% berarti
             # lebih sempit dari kenyataan") karena tercampur kalibrasi tabel puncak/dasar.
             "wajib_dibaca": ("benar LEBIH dari 80% = kisaran ini sedikit LEBIH LEBAR dari perlu "
                      "(konservatif); KURANG dari 80% = sedikit lebih sempit, lebih sering "
                      "ditembus")}
            if kal else
            "horizon ini BELUM diukur kalibrasinya (yang diukur: 1, 7, 30 hari) — sebut begitu")
        baris.append(item)
    return {
        "metode": (f"jalan acak: titik tengah = harga terakhir (TANPA arah), lebar dari "
                   f"volatilitas {JENDELA_SIGMA} hari terakhir ({sigma * 100:.2f}% per hari) "
                   "x akar(horizon); horizon 1 hari memakai volatilitas EWMA 0,94 "
                   f"({sigma_ewma * 100:.2f}% per hari) — lebih cepat bereaksi, lolos uji "
                   "uji_garch.py"),
        "per_horizon": baris,
        "wajib_dibaca": (
            "Sajikan sebagai KISARAN per horizon (80% dan 50%), JANGAN satu angka dan JANGAN "
            "'harga akan ke $X'. Titik tengah = harga sekarang karena metode ini sengaja "
            "tidak menebak arah — secara historis arah harian BTC hampir 50:50 (52,5% naik). "
            "Sebut kalibrasinya: kisaran 80% benar sekitar 75-84% dari waktu. "
            + ("Kalibrasi diukur pada BTC; altcoin berekor lebih gemuk — kisarannya lebih "
               "sering ditembus. " if simbol.upper() not in ("BTC", "BITCOIN") else "")
            + "Kalau ada level struktural (support/resisten) di dalam kisaran, sebut sebagai "
            "titik yang perlu dilewati. Arah boleh dibahas dari data LAIN di brief, tapi "
            "kisaran ini tidak memuatnya."),
    }


def peluang_sentuh(nilai, ambang_persen, naik):
    """Berapa persen jendela yang benar-benar mencapai ambang itu. Dicacah, bukan dibalik.

    `naik=True` untuk level DI ATAS harga (dihitung dari sebaran puncak), False untuk level
    DI BAWAH (dari sebaran dasar). Ambang dan nilai sama-sama dalam persen dari harga acuan.
    """
    if not nilai:
        return None
    if naik:
        kena = sum(1 for x in nilai if x >= ambang_persen)
    else:
        kena = sum(1 for x in nilai if x <= ambang_persen)
    return round(kena / len(nilai) * 100, 1)


def _persentil(nilai, p):
    """Persentil linier. Ditulis sendiri supaya tidak menambah ketergantungan."""
    if not nilai:
        return None
    s = sorted(nilai)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100
    bawah, atas = int(k), min(int(k) + 1, len(s) - 1)
    return s[bawah] + (s[atas] - s[bawah]) * (k - bawah)


def _rentang_tanggal(candles):
    """Rentang tanggal candle — wajib menyertai setiap klaim frekuensi historis."""
    if not candles:
        return None
    def t(c):
        return datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc).date().isoformat()
    return f"{t(candles[0])} s/d {t(candles[-1])}"


def ambil(simbol, pasar, rentang="2y"):
    """Pinjam penarik data yang dipakai analisa supaya angkanya konsisten."""
    if pasar:
        from market import tarik
        KOM = {"GOLD": "GC=F", "EMAS": "GC=F", "XAUUSD": "GC=F", "SILVER": "SI=F",
               "PERAK": "SI=F", "XAGUSD": "SI=F", "OIL": "CL=F", "WTI": "CL=F"}
        s = KOM.get(simbol.upper(), simbol.upper())
        c, _, err = tarik(s, rentang, "1d")
        return c, s, "native", err
    from indicators import fetch_base, resolve_cg_id
    s = simbol.upper()
    c, sumber, kualitas, err = fetch_base(s, resolve_cg_id(s), "1d")
    return c, f"{s} ({sumber})", kualitas, err


def sebaran_gerakan(candles, n_hari, pakai_high):
    """Sebaran gerakan N hari ke depan: yang TERCAPAI dan yang TERTUTUP.

    Dua-duanya perlu. "Tercapai" (high tertinggi dalam jendela) menjawab "apakah harganya
    pernah sampai" — itu yang relevan untuk target. "Tertutup" (close di akhir jendela)
    menjawab "apakah bertahan di sana". Target yang tercapai lalu balik lagi bukan hal sama.
    """
    tercapai, tertutup, terdalam = [], [], []
    for i in range(len(candles) - n_hari):
        acuan = candles[i][4]
        if not acuan:
            continue
        jendela = candles[i + 1:i + 1 + n_hari]
        if not jendela:
            continue
        puncak = max((c[2] if pakai_high else c[4]) for c in jendela)
        dasar = min((c[3] if pakai_high else c[4]) for c in jendela)
        akhir = jendela[-1][4]
        if not (puncak and dasar and akhir):
            continue
        tercapai.append((puncak - acuan) / acuan * 100)
        terdalam.append((dasar - acuan) / acuan * 100)
        tertutup.append((akhir - acuan) / acuan * 100)
    return tercapai, terdalam, tertutup


def level_struktural(candles, harga, pakai_high):
    """Swing high/low sebelumnya — level yang benar-benar pernah diuji pasar."""
    from indicators import pivots
    tinggi = [c[2] if pakai_high else c[4] for c in candles]
    rendah = [c[3] if pakai_high else c[4] for c in candles]
    atas = sorted({round(tinggi[i], 8) for i in pivots(tinggi, 5, "high")
                   if tinggi[i] and tinggi[i] > harga})
    bawah = sorted({round(rendah[i], 8) for i in pivots(rendah, 5, "low")
                    if rendah[i] and rendah[i] < harga}, reverse=True)
    return atas[:4], bawah[:4]


# Jarak invalidasi yang lazim dipakai, dari yang rapat sampai yang selebar swing low.
JARAK_STOP = (5, 10, 15, 20, 30)
RASIO_DIWAJIBKAN = 2.0        # analisa.md meminta minimal 1:2


def target_atau_stop(candles, n_hari, stop, target, pakai_high):
    """(% jendela target kena DULUAN, % jendela stop kena duluan). None kalau riwayat kurang.

    `uji_target` hanya bertanya apakah target pernah tersentuh. Run 51021073571 mengutipnya
    sebagai "stop -5% ke target +10% kena di 68,5%", padahal sebagian jendela itu kena stop
    lebih dulu. Candle yang menyentuh keduanya dihitung stop: urutannya tidak diketahui.
    """
    menang = kalah = n = 0
    for i in range(len(candles) - n_hari):
        acuan = candles[i][4]
        if not acuan:
            continue
        n += 1
        atas, bawah = acuan * (1 + target / 100.0), acuan * (1 - stop / 100.0)
        for c in candles[i + 1:i + 1 + n_hari]:
            if (c[3] if pakai_high else c[4]) <= bawah:
                kalah += 1
                break
            if (c[2] if pakai_high else c[4]) >= atas:
                menang += 1
                break
    return (round(menang / n * 100, 1), round(kalah / n * 100, 1)) if n else None


def kelayakan(candles, harga, n_hari, pakai_high, rasio=RASIO_DIWAJIBKAN):
    """Untuk tiap jarak invalidasi: target apa yang DIBUTUHKAN, dan seberapa sering
    gerakan sebesar itu benar-benar terjadi.

    Kenapa ini ada. analisa.md mewajibkan R:R minimal 1:2, tapi kalimat itu saja tidak bilang
    target mana yang realistis. (Klaim lama "delapan dari sepuluh panggilan di bawah 1"
    dicabut 22 Des 2026: rasionya dihitung dari harga pasar, bukan dari zona entry.)

    Yang berubah kalau tabel ini hadir: aturan R:R berhenti jadi imbauan dan jadi FAKTA
    YANG BISA DIPERIKSA. Dengan invalidasi 30% di bawah harga, target untuk R:R 2 adalah
    +60% — dan sebaran historis bisa bilang gerakan sebesar itu terjadi di berapa persen
    jendela. Kalau jawabannya 3%, setupnya memang tidak layak diambil, dan yang harus
    diperbaiki adalah invalidasinya, bukan targetnya dipaksa mendekat.

    Ini juga menutup jalan pintas yang paling menggoda: memasang target dekat supaya
    terlihat mudah tercapai. Target dekat memperkecil imbalan tanpa memperkecil risiko.
    """
    if not harga or not candles:
        return None
    baris = []
    for stop in JARAK_STOP:
        butuh = harga * (1 + stop * rasio / 100.0)
        u = uji_target(candles, harga, butuh, n_hari, None, pakai_high)
        if "tidak_tersedia" in u:
            continue
        duluan = target_atau_stop(candles, n_hari, stop, stop * rasio, pakai_high)
        baris.append({
            "invalidasi_persen": -stop,
            "invalidasi_harga": round(harga * (1 - stop / 100.0), 8),
            "target_dibutuhkan_persen": round(stop * rasio, 1),
            "target_dibutuhkan_harga": round(butuh, 8),
            "peluang_historis_persen": u.get("peluang_historis_persen"),
            "target_sebelum_stop_persen": duluan[0] if duluan else None,
            "stop_duluan_persen": duluan[1] if duluan else None,
        })
    if not baris:
        return None
    layak = [b for b in baris if (b["peluang_historis_persen"] or 0) >= 25]
    return {
        "rasio_diwajibkan": rasio,
        "horizon_hari": n_hari,
        # Riwayat kripto gratis cuma ~1 tahun. "0%" di sini berarti TIDAK PERNAH DALAM
        # RENTANG INI, bukan mustahil — dan bedanya besar. Rentangnya wajib ikut supaya
        # angka nol tidak dikutip sebagai hukum alam.
        "jendela_riwayat": _rentang_tanggal(candles),
        "baris": baris,
        "stop_terlebar_yang_masih_layak_persen": (
            min(b["invalidasi_persen"] for b in layak) if layak else None),
        "wajib_dibaca": (
            "Baca dari BAWAH ke atas: makin lebar invalidasi, makin besar target yang "
            "dibutuhkan, dan makin jarang gerakan sebesar itu terjadi. Pilih jarak "
            "invalidasi yang peluang historisnya masih masuk akal, JANGAN memaksakan "
            "target mendekat supaya terlihat mudah — target dekat memperkecil imbalan "
            "tanpa memperkecil risiko. Kalau tidak ada satu baris "
            "pun yang peluangnya memadai, setup ini memang TIDAK LAYAK DIAMBIL — katakan "
            "begitu, jangan diperhalus jadi target yang lebih dekat. Peluang 0% berarti "
            "TIDAK PERNAH TERJADI dalam `jendela_riwayat` yang tertulis — bukan mustahil; "
            "sebut rentangnya saat mengutipnya. `peluang_historis_persen` hanya menghitung "
            "target TERSENTUH, termasuk yang kena stop lebih dulu. Untuk peluang rencana "
            f"berhasil kutip `target_sebelum_stop_persen`; impasnya {100 / (1 + rasio):.0f}% "
            f"pada R:R 1:{rasio:g}."),
    }


def uji_target(candles, harga, target, n_hari, atr, pakai_high):
    """Ukur target yang DIAJUKAN. Ini penawar utama terhadap penjangkaran angka user."""
    if not harga or not target or target <= 0:
        return {"tidak_tersedia": "harga atau target tidak sah"}

    jarak = (target - harga) / harga * 100
    arah = "naik" if target > harga else "turun"
    tercapai, terdalam, _ = sebaran_gerakan(candles, n_hari, pakai_high)
    relevan = tercapai if target > harga else terdalam
    if not relevan:
        return {"tidak_tersedia": f"riwayat kurang dari {n_hari} hari"}

    if target > harga:
        kena = [x for x in relevan if x >= jarak]
    else:
        kena = [x for x in relevan if x <= jarak]

    hasil = {
        "target": target,
        "harga_saat_ini": round(harga, 8),
        "arah": arah,
        "jarak_persen": round(jarak, 2),
        "horizon_hari": n_hari,
        "jarak_dalam_atr": round(abs(target - harga) / atr, 1) if atr else None,
        "peluang_historis_persen": round(len(kena) / len(relevan) * 100, 1),
        "jendela_diuji": len(relevan),
        "gerakan_terekstrem_yang_pernah_terjadi_persen": round(
            max(relevan) if target > harga else min(relevan), 1),
    }
    hasil["jendela_riwayat"] = _rentang_tanggal(candles)
    if hasil["peluang_historis_persen"] == 0:
        # "Tidak pernah" WAJIB disertai rentangnya. Data crypto gratis cuma ~1 tahun; tanpa
        # tanggalnya, kalimat ini terbaca seperti klaim sepanjang sejarah aset.
        hasil["catatan"] = (f"Dalam riwayat yang tersedia ({hasil['jendela_riwayat']}), harga "
                            f"TIDAK PERNAH bergerak sejauh itu dalam {n_hari} hari. Sebutkan "
                            f"apa adanya BESERTA rentang tanggalnya — bukan 'tidak pernah "
                            f"dalam sejarah'.")
    hasil["peringatan_metode"] = (
        "Jendela saling tumpang tindih, jadi kejadiannya TIDAK independen — peluang di atas "
        "adalah frekuensi historis kasar, bukan probabilitas. Riwayatnya juga terbatas pada "
        "rentang data yang ada, dan rezim pasar bisa berbeda.")
    return hasil


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("simbol")
    ap.add_argument("--pasar", action="store_true", help="saham/forex/komoditas via market.py")
    ap.add_argument("--hari", type=int, default=30, help="horizon proyeksi (hari kalender)")
    ap.add_argument("--target", type=float, help="uji target harga yang diajukan")
    ap.add_argument("--ringkas", action="store_true", help="buang panduan statis")
    ap.add_argument("--prediksi", help="kisaran harga penutupan per horizon, mis. 1,7,30")
    args = ap.parse_args()

    keluar = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "simbol": args.simbol.upper(),
        "horizon_hari": args.hari,
        "lingkup": ("SEMUA angka di sini turunan HARGA — satu kategori sinyal. Bukan "
                    "konfluensi, dan tidak memuat on-chain, makro, arus dana, atau posisi."),
    }

    n_candle = candle_dalam(args.hari, args.pasar)
    if args.pasar:
        keluar["horizon_dalam_candle"] = f"{n_candle} hari bursa = {args.hari} hari kalender"

    candles, sumber, kualitas, err = ambil(args.simbol, args.pasar)
    if err or not candles:
        keluar["tidak_tersedia"] = err or "candle kosong"
        print(json.dumps(keluar, indent=2, ensure_ascii=False))
        return

    pakai_high = kualitas != "approx_close_only"
    keluar["sumber"] = sumber
    keluar["kualitas"] = kualitas
    keluar["candle_harian"] = len(candles)
    if not pakai_high:
        keluar["peringatan_kualitas"] = (
            "Sumbernya close-only: high/low harian bukan angka asli. Sebaran 'tercapai' "
            "dihitung dari CLOSE, sehingga cenderung MEREMEHKAN jangkauan sebenarnya. "
            "Sebutkan batas ini saat mengutip.")

    from indicators import atr_series
    tinggi = [c[2] for c in candles]
    rendah = [c[3] for c in candles]
    tutup = [c[4] for c in candles]
    harga = tutup[-1]
    atr_list = atr_series(tinggi, rendah, tutup, 14)
    atr = atr_list[-1] if atr_list else None

    keluar["harga_terkini"] = round(harga, 8)
    keluar["atr14"] = round(atr, 8) if atr else None
    keluar["atr14_persen_dari_harga"] = round(atr / harga * 100, 2) if atr and harga else None

    tercapai, terdalam, tertutup = sebaran_gerakan(candles, n_candle, pakai_high)
    if tercapai:
        def tangga(nilai, naik, acuan=None, hanya_sisi=False):
            """Tangga level + peluang menyentuhnya. Levelnya dari persentil sebaran itu
            sendiri supaya rentangnya realistis; yang DILAPORKAN peluangnya."""
            baris = []
            for p in PERSENTIL:
                pct = _persentil(nilai, p)
                if pct is None:
                    continue
                # "Menyentuh ke atas" level yang sudah DI BAWAH harga (atau sebaliknya)
                # selalu benar dan tidak bermakna — sempat muncul "-1,27%, peluang 90%".
                if hanya_sisi and ((naik and pct <= 0) or (not naik and pct >= 0)):
                    continue
                baris.append({
                    "harga": round(harga * (1 + pct / 100), 8),
                    "persen_dari_harga": round(pct, 2),
                    "peluang_persen": peluang_sentuh(acuan if acuan is not None else nilai,
                                                     pct, naik),
                })
            # Urut dari yang paling mungkin ke yang paling jarang — itu urutan yang
            # dipakai saat membaca, dan menaruh yang ekstrem di atas membuatnya
            # terbaca seperti kasus dasar.
            baris.sort(key=lambda b: -(b["peluang_persen"] or 0))
            return baris

        keluar["peluang_historis"] = {
            "jendela_diuji": len(tercapai),
            "jendela_riwayat": _rentang_tanggal(candles),
            "menyentuh_ke_atas": tangga(tercapai, True, hanya_sisi=True),
            "menyentuh_ke_bawah": tangga(terdalam, False, hanya_sisi=True),
            "menutup_di_atas": tangga(tertutup, True),
            # Bukan "cara_baca" — dibuang --ringkas. Peringatan "ini BUKAN ramalan" dan
            # "frekuensi, bukan probabilitas" harus sampai ke model.
            "wajib_dibaca": (
                f"Peluang gerakan {args.hari} hari, dicacah dari tiap jendela sepanjang "
                "riwayat yang ada. `peluang_persen` = berapa persen jendela yang benar-benar "
                "mencapai level itu. Ini BUKAN ramalan dan BUKAN probabilitas sejati: "
                "jendelanya saling tumpang tindih sehingga kejadiannya tidak independen, dan "
                "angkanya frekuensi masa lalu. Sebut sebagai 'secara historis terjadi di N% "
                "jendela', bukan 'peluangnya N%'. "
                "`menyentuh_ke_atas` = harga PERNAH menyentuh level itu; `menutup_di_atas` = "
                "harga BERAKHIR di atasnya. Bedanya besar: level yang tersentuh lalu balik "
                "lagi bukan hal yang sama dengan level yang bertahan — pakai yang menyentuh "
                "untuk target, yang menutup untuk skenario."),
        }
    else:
        keluar["peluang_historis"] = {
            "tidak_tersedia": f"riwayat kurang dari {n_candle} hari perdagangan"}

    try:
        k = kelayakan(candles, harga, n_candle, pakai_high)
        if k:
            k["horizon_hari"] = args.hari
            keluar["kelayakan_imbalan_risiko"] = k
        else:
            # HILANG DIAM-DIAM adalah kegagalan tersendiri. Tabel ini tidak bisa dihitung
            # kalau riwayatnya lebih pendek daripada horizonnya — dan itu berubah-ubah
            # antar-run karena sumber OHLC dicoba berurutan sampai ada yang berhasil.
            # Tanpa baris ini, blok yang absen tak bisa dibedakan dari blok yang lupa.
            keluar["kelayakan_tidak_tersedia"] = (
                f"riwayat {len(candles)} candle tidak cukup untuk jendela {args.hari} hari "
                f"(sumber: {sumber}). Aturan R:R 1:2 tetap berlaku, tapi peluang historis "
                "targetnya TIDAK bisa diperiksa — katakan begitu, jangan menebak.")
    except Exception as e:
        keluar["kelayakan_tidak_tersedia"] = f"{type(e).__name__}: {e}"

    # KALIBRASI TERUKUR, bukan asumsi. Diuji walk-forward di uji_sebaran.py atas BTC, ETH,
    # dan SOL (1.068 titik asal, horizon 60): interval p10-p90 dari metode ini secara
    # historis memuat hasil sebenarnya hanya ~72-80% kali, bukan 80% sebagaimana namanya
    # menyiratkan — dan sisi BAWAH yang paling sering meleset. Menyebut "p10" tanpa
    # menyebut ini membuat pembacanya mengira risikonya sudah terhitung penuh.
    keluar["kalibrasi_terukur"] = {
        # Berlaku untuk tabel PUNCAK/DASAR di atas, BUKAN prediksi_harga — keduanya pernah
        # tercampur dan "lebih sempit, terutama di sisi bawah" ditempel ke kisaran prediksi
        # yang justru sedikit lebih lebar dari perlu.
        "berlaku_untuk": ("peluang_historis & kelayakan_imbalan_risiko (puncak/dasar yang "
                          "TERCAPAI dalam jendela) — BUKAN prediksi_harga, yang punya "
                          "kalibrasinya sendiri"),
        "cakupan_p10_p90_sebenarnya_persen": "72-80 (puncak) · 72-74 (dasar)",
        "target_nominal_persen": 80,
        "diuji_pada": "BTC/ETH/SOL, 1.068 titik asal, horizon 60 hari",
        # BUKAN "arti" — kata itu ada di _PANDUAN_STATIS dan dibuang --ringkas, padahal
        # justru kalimat inilah aturan kerasnya.
        "wajib_dibaca": ("Interval ini lebih SEMPIT daripada kenyataan, terutama di sisi bawah. "
                 "Perlakukan p10 dasar sebagai batas yang masih bisa ditembus lebih sering "
                 "daripada 1 dari 10 kali. JANGAN menyajikannya sebagai batas risiko yang "
                 "sudah terhitung penuh."),
    }

    atas, bawah = level_struktural(candles, harga, pakai_high)
    keluar["level_struktural"] = {
        "resisten_di_atas": atas, "support_di_bawah": bawah,
        "cara_pakai": ("Level ini pernah DIUJI pasar, jadi lebih bermakna daripada angka "
                       "bulat. Target di atas resisten terdekat harus melewatinya dulu — "
                       "sebutkan urutannya, jangan melompat langsung ke target."),
    }

    try:
        from indicators import fib_from_swing
        keluar["fib_ekstensi"] = fib_from_swing(tinggi, rendah, tutup)
    except Exception as e:
        keluar["fib_ekstensi"] = {"tidak_tersedia": f"{type(e).__name__}"}

    if args.target is not None:
        keluar["uji_target"] = uji_target(candles, harga, args.target, n_candle, atr, pakai_high)
        if "horizon_hari" in keluar["uji_target"]:
            keluar["uji_target"]["horizon_hari"] = args.hari

    if args.prediksi:
        try:
            hz = sorted({int(x) for x in args.prediksi.split(",") if x.strip()})
            keluar["prediksi_harga"] = prediksi_harga(candles, hz, args.simbol, args.pasar)
        except ValueError:
            keluar["prediksi_harga"] = {"tidak_tersedia": f"horizon tidak sah: {args.prediksi}"}

    if args.ringkas:
        from backtest import buang_panduan
        keluar = buang_panduan(keluar)
    print(json.dumps(keluar, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
