"""sentix Bitcoin Sentiment — didigitalkan KODE dari grafik resminya.

SUMBER: https://www.crypto-sentiment.com/bitcoin-sentiment (sentix GmbH).

KENAPA DIDIGITALKAN, BUKAN DIAMBIL ANGKANYA. Sentix TIDAK menerbitkan angka, API, atau
JSON untuk indikator ini — satu-satunya bentuk publiknya adalah gambar PNG. Membiarkan
model "membaca" grafik itu berarti model menebak angka dari gambar, persis yang dilarang
proyek ini. Jadi garisnya diurai piksel demi piksel oleh kode, dengan skala yang
diturunkan dari GEOMETRI grafik itu sendiri (garis nol dan label sumbu), tanpa OCR.

Divalidasi terhadap angka resmi di legenda: digitasi titik terakhir 0,315 vs legenda
0,324 pada grafik 5 Sep 2026 — selisih 0,009, kurang dari satu piksel.

DESAIN BARU (±Des 2026): warna, zona, dan sumbu berubah; label waktu hanya teks bulan
berjarak tak seragam. Skala nilai dari garis nol + garis bantu tiap 0,2 (dicek silang:
batas dalam zona merah selalu 0,35; ujung sumbunya ikut data). Sumbu WAKTU ditanggali dengan mencocokkan garis
harga BTC (abu) di grafik ke harga BTC asli — korelasi 0,994, rentang 3 Des 2024 s/d
29 Nov 2026. Validasi: titik terakhir -0,152 vs label resmi -0,15 (3 Des 2026).

APA INDIKATOR INI, DAN APA YANG BUKAN:
  - Ekspektasi investor untuk SATU BULAN ke depan, disurvei MINGGUAN. Rentangnya kira-kira
    -0,4 sampai +0,6 pada grafik ini.
  - Menurut Sentix sendiri ia KONTRARIAN: ekstrem negatif biasanya mendahului kenaikan,
    optimisme tinggi adalah peringatan konsolidasi, dan divergensi menandai titik balik.
  - Ini SENTIMEN, bukan VALUASI. Ia mengukur emosi pasar (serakah vs takut), bukan apakah
    harga Bitcoin mahal atau murah secara fundamental. Menyebutnya pengukur valuasi akan
    membuat pembaca mengira ada dasar nilai wajar di baliknya — padahal tidak ada.
  - "H1" di legendanya adalah HORIZON 1 bulan, BUKAN timeframe 1 jam. Jangan
    diperlakukan seperti label candle.

Pemakaian:
    python cloud/sentix.py              # bacaan terkini
    python cloud/sentix.py --json
    python cloud/sentix.py --uji        # ukur apakah sinyal kontrariannya bekerja
"""

import argparse
import bisect
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(BASE_DIR, "data", "sentix_cache.json")
# Pindah ±Des 2026 ke /images/sentix_charts/ — alamat lama membalas 404 (HTML), dan bot
# hanya melihat "bukan PNG" tanpa tahu sebabnya (run 47056999113).
URL_GAMBAR = "https://www.crypto-sentiment.com/images/sentix_charts/sntm_bitcoins.png"
URL_HALAMAN = "https://www.crypto-sentiment.com/bitcoin-sentiment"
UA = "Mozilla/5.0 (riset-koin)"

WARNA_GARIS = (40, 104, 139)       # garis sentimen biru
WARNA_ZONA_MERAH = (229, 195, 196)
WARNA_ZONA_KREM = (232, 233, 203)
TOLERANSI_WARNA = 18
# Survei mingguan: bacaan lebih tua dari ini sudah melewati satu siklus survei.
UMUR_BASI_HARI = 9
# Ambang zona ekstrem, dibaca dari arsiran zona pada grafik resminya.
AMBANG_OPTIMIS = 0.35             # diukur ulang di dua grafik desain baru (3 & 20 Des 2026)
AMBANG_PESIMIS = -0.35


# Desain grafik BARU (±Des 2026): garis biru terang, zona optimis merah muda di atas, garis
# nol navy tebal, garis bantu putus-putus tiap 0,2, sumbu kanan 0,6 .. -0,4. Label waktu
# hanya teks bulan berjarak tak seragam — tanpa tanda kuartal seperti desain lama.
WARNA_GARIS_2 = (64, 140, 255)
WARNA_ZONA_MERAH_2 = (249, 217, 211)
WARNA_GRID_2 = (219, 227, 238)
ZONA_MERAH_2 = 0.35           # batas dalam zona optimis: tetap, berapa pun panjang sumbunya
WARNA_BTC_2 = (122, 136, 156)  # garis harga BTC (abu) — dipakai menanggali sumbu waktu
LANGKAH_GRID_2 = 0.2          # dicek silang: batas dalam zona merah = 0,35


class GagalKalibrasi(Exception):
    """Tata letak grafik tidak lagi seperti yang diharapkan. Lebih baik berhenti daripada
    mengeluarkan angka dari skala yang salah — angka yang salah tapi terlihat presisi jauh
    lebih berbahaya daripada 'tidak tersedia'."""


def _pillow():
    """Muat Pillow, pasang sekali kalau belum ada. None kalau tetap tidak bisa."""
    try:
        from PIL import Image
        return Image
    except ImportError:
        pass
    # Jangan memasang dari dalam tes: pip jalan di subprocess sehingga blokir jaringan
    # suite tidak berlaku, dan yang terjadi adalah menggantung sampai timeout.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pillow"],
                       check=True, timeout=180, capture_output=True)
        from PIL import Image
        return Image
    except Exception:
        return None


def unduh(tujuan):
    """Unduh PNG lewat curl. Return (ok, last_modified_utc: date|None, err)."""
    header = tujuan + ".hdr"
    try:
        p = subprocess.run(["curl", "-s", "-L", "--max-time", "45", "-A", UA,
                            "-D", header, "-o", tujuan, URL_GAMBAR],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        if p.returncode != 0 or not os.path.exists(tujuan) or os.path.getsize(tujuan) < 1000:
            return False, None, "gambar sentix gagal diunduh"
        with open(tujuan, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return False, None, "berkas yang diunduh bukan PNG"
        tgl = None
        try:
            with open(header, encoding="latin-1") as f:
                for baris in f:
                    if baris.lower().startswith("last-modified:"):
                        tgl = parsedate_to_datetime(baris.split(":", 1)[1].strip()).date()
        except Exception:
            pass
        return True, tgl, None
    finally:
        try:
            os.remove(header)
        except OSError:
            pass


def _dekat(c, t, tol=TOLERANSI_WARNA):
    return all(abs(a - b) <= tol for a, b in zip(c, t))


def _kelompok(nilai, jarak_maks=1):
    kel, cur = [], []
    for v in nilai:
        if cur and v - cur[-1] > jarak_maks:
            kel.append(cur)
            cur = []
        cur.append(v)
    if cur:
        kel.append(cur)
    return kel


def kalibrasi(px, W, H):
    """Turunkan skala dari geometri grafik. Raise GagalKalibrasi kalau tak meyakinkan."""
    # Area plot: rentang kolom yang berarsir zona merah pada satu baris di bagian atas.
    baris_zona = next((y for y in range(20, H // 2)
                       if sum(1 for x in range(W) if px[x, y] == WARNA_ZONA_MERAH) > W // 2),
                      None)
    if baris_zona is None:
        raise GagalKalibrasi("zona merah tidak ditemukan — tata letak berubah")
    merah = [x for x in range(W) if px[x, baris_zona] == WARNA_ZONA_MERAH]
    kiri, kanan = min(merah), max(merah)

    # Garis nol: baris dengan piksel hitam terbanyak di area plot.
    skor = [(sum(1 for x in range(kiri, kanan) if sum(px[x, y]) < 60), y)
            for y in range(20, H - 20)]
    skor.sort(reverse=True)
    if skor[0][0] < (kanan - kiri) * 0.8:
        raise GagalKalibrasi("garis nol tidak utuh")
    baris_nol = [y for n, y in skor if n >= skor[0][0] * 0.9]
    nol = sum(baris_nol) / len(baris_nol)

    # Label sumbu kanan: blok glif gelap di kolom tepat di kanan area plot. Jaraknya
    # rata = 0,1 per blok. Dicari di beberapa kolom dan dipilih yang paling banyak blok.
    # Label yang sah membentuk DERET HITUNG yang berjangkar di garis nol. Blok lain di kolom
    # yang sama — judul, legenda, sudut bingkai — tidak jatuh di kelipatan jarak itu, jadi
    # disaring di sini. Versi pertama memilih kolom dengan blok TERBANYAK, dan satu kolom
    # menangkap glif ekstra di atas label 0,6: jarak pertamanya 40, bukan 27, dan
    # kalibrasinya (dengan benar) ditolak.
    terbaik = []
    for x0 in range(kanan + 2, min(kanan + 14, W)):
        ys = [y for y in range(15, H - 15) if sum(px[x0, y]) < 300]
        diatas = sorted(p for p in (sum(k) / len(k) for k in _kelompok(ys) if len(k) >= 3)
                        if p < nol - 5)
        if len(diatas) < 4:
            continue
        gaps = sorted(b - a for a, b in zip(diatas, diatas[1:]))
        jarak = gaps[len(gaps) // 2]                  # median: kebal satu-dua pencilan
        if jarak < 5:
            continue
        sah = [p for p in diatas
               if abs((nol - p) / jarak - round((nol - p) / jarak)) < 0.15
               and round((nol - p) / jarak) >= 1]
        if len(sah) > len(terbaik):
            terbaik = sah
    if len(terbaik) < 4:
        raise GagalKalibrasi(f"label sumbu kanan cuma {len(terbaik)}, butuh minimal 4")
    terbaik.sort()
    selang = [b - a for a, b in zip(terbaik, terbaik[1:])]
    rata = sum(selang) / len(selang)
    # Jarak antar-label harus rata. Kalau tidak, yang terdeteksi bukan label sumbu.
    if max(abs(s - rata) for s in selang) > 2.0:
        raise GagalKalibrasi(f"jarak label tidak rata: {[round(s, 1) for s in selang]}")
    # Label "0.0" harus segaris dengan garis nol — pemeriksa silang dua temuan terpisah.
    if abs((terbaik[-1] + rata) - nol) > 3.0:
        raise GagalKalibrasi("label nol tidak segaris dengan garis nol")

    # Tanda sumbu bawah (kuartal): segmen gelap pendek tepat di bawah tepi plot.
    bawah = max((y for y in range(H) if px[(kiri + kanan) // 2, y] == WARNA_ZONA_KREM),
                default=None)
    if bawah is None:
        raise GagalKalibrasi("tepi bawah plot tidak ditemukan")
    tanda = []
    for y0 in range(bawah + 1, min(bawah + 6, H)):
        xs = [x for x in range(kiri - 3, kanan + 3) if sum(px[x, y0]) < 400]
        cand = [sum(k) / len(k) for k in _kelompok(xs) if len(k) <= 3]
        if len(cand) > len(tanda):
            tanda = cand
    tanda = [t for t in tanda if kiri - 3 <= t <= kanan + 1]
    if len(tanda) < 4:
        raise GagalKalibrasi(f"tanda sumbu waktu cuma {len(tanda)}")
    selang_x = [b - a for a, b in zip(tanda, tanda[1:])]
    rata_x = sum(selang_x) / len(selang_x)
    if max(abs(s - rata_x) for s in selang_x) > 2.5:
        raise GagalKalibrasi("jarak tanda kuartal tidak rata")

    # Tepi ATAS area plot: baris pertama berarsir zona merah. Pemindaian garis WAJIB
    # dibatasi di antara tepi atas dan bawah ini — lihat digitasi().
    atas = next(y for y in range(H) if px[(kiri + kanan) // 2, y] == WARNA_ZONA_MERAH)
    return {"kiri": kiri, "kanan": kanan, "atas": atas, "bawah": bawah, "nol": nol,
            "px_per_satuan": rata * 10, "tanda_kuartal": tanda}


def _awal_kuartal(d):
    return date(d.year, ((d.month - 1) // 3) * 3 + 1, 1)


def _geser_kuartal(d, n):
    bulan = d.month - 1 + 3 * n
    return date(d.year + bulan // 12, bulan % 12 + 1, 1)


def pasang_tanggal(kal, x_terakhir, tgl_grafik):
    """Beri tanggal tiap kolom. Tanda kuartal terakhir = awal kuartal terakhir sebelum
    tanggal grafik; dicek silang dengan memastikan titik terakhir jatuh dekat tanggal itu.
    """
    tanda = kal["tanda_kuartal"]
    for geser in (0, -1, 1):
        akhir = _geser_kuartal(_awal_kuartal(tgl_grafik), geser)
        tgl_tanda = [_geser_kuartal(akhir, i - (len(tanda) - 1)) for i in range(len(tanda))]
        rata = (tanda[-1] - tanda[0]) / (len(tanda) - 1)
        hari_per_px = ((tgl_tanda[-1] - tgl_tanda[-2]).days) / rata
        perkiraan = tgl_tanda[-1] + timedelta(days=(x_terakhir - tanda[-1]) * hari_per_px)
        if abs((perkiraan - tgl_grafik).days) <= 21:
            return tanda, tgl_tanda
    raise GagalKalibrasi("titik terakhir tidak jatuh dekat tanggal grafik")


def x_ke_tanggal(x, tanda, tgl_tanda):
    """Interpolasi linier per kuartal — kuartal tidak sama panjang dalam hari."""
    i = max(1, min(bisect.bisect_left(tanda, x), len(tanda) - 1))
    x0, x1 = tanda[i - 1], tanda[i]
    d0, d1 = tgl_tanda[i - 1], tgl_tanda[i]
    return d0 + timedelta(days=(x - x0) / (x1 - x0) * (d1 - d0).days)


def _desain_baru(px, W, H):
    y = H // 4
    return sum(1 for x in range(W) if _dekat(px[x, y], WARNA_ZONA_MERAH_2, 6)) > W // 3


def kalibrasi_2(px, W, H):
    """Skala desain baru dari GEOMETRI: garis nol + garis bantu, dicek silang dua jangkar."""
    baris_merah = [y for y in range(H)
                   if sum(1 for x in range(0, W, 2) if _dekat(px[x, y], WARNA_ZONA_MERAH_2, 6))
                   > W // 6]
    if not baris_merah:
        raise GagalKalibrasi("zona merah (desain baru) tidak ditemukan — tata letak berubah")
    atas = baris_merah[0]
    xs = [x for x in range(W) if _dekat(px[x, atas + 3], WARNA_ZONA_MERAH_2, 6)]
    kiri, kanan = min(xs), max(xs)
    lebar = kanan - kiri

    gelap = [y for y in range(atas, H) if sum(1 for x in range(kiri, kanan, 2)
                                             if sum(px[x, y]) < 200) > 0.8 * lebar / 2]
    if not gelap:
        raise GagalKalibrasi("garis nol tidak utuh")
    nol = sum(gelap) / len(gelap)

    grid = [y for y in range(atas, H) if sum(1 for x in range(kiri, kanan, 2)
                                            if _dekat(px[x, y], WARNA_GRID_2, 8)) > 0.25 * lebar / 2]
    garis = [sum(k) / len(k) for k in _kelompok(grid)]
    if len(garis) < 2:
        raise GagalKalibrasi(f"garis bantu cuma {len(garis)}")
    jarak = sorted(abs(g - nol) for g in garis)
    langkah = jarak[0]
    if langkah < 20:
        raise GagalKalibrasi("garis bantu terlalu rapat — bukan grid")
    for g in garis:
        k = abs(g - nol) / langkah
        if abs(k - round(k)) > 0.05:
            raise GagalKalibrasi("garis bantu tidak berjarak rata dari garis nol")
    ppu = langkah / LANGKAH_GRID_2
    bawah = max(garis)
    # Jangkar independen untuk asumsi "grid tiap 0,2": batas dalam zona merah, 0,35. Dulu yang
    # dipakai ujung sumbu (0,6 dan -0,4), padahal ujungnya ikut data: 20 Des 2026 sentimen jatuh
    # ke -0,40, sumbunya memanjang ke -0,6, dan grafik yang benar ditolak setiap kali.
    batas = (nol - baris_merah[-1] - 1) / ppu
    if abs(batas - ZONA_MERAH_2) > 0.015:
        raise GagalKalibrasi(f"batas zona merah {batas:.3f}, harusnya {ZONA_MERAH_2}")
    if atas >= nol or bawah <= nol:
        raise GagalKalibrasi("garis nol di luar sumbu")
    return {"kiri": kiri, "kanan": kanan, "atas": atas, "bawah": bawah, "nol": nol,
            "px_per_satuan": ppu, "desain": 2}


def _garis(px, kal, warna, tol):
    """Pusat vertikal garis berwarna `warna` per kolom plot, kolom kosong diinterpolasi."""
    xs, pusat = [], []
    for x in range(kal["kiri"] + 1, kal["kanan"]):
        ys = [y for y in range(kal["atas"], int(round(kal["bawah"])) + 1)
              if _dekat(px[x, y], warna, tol)]
        if ys:
            # Pusat potongan TERPANJANG, bukan rata-rata semua piksel: titik akhir digambar
            # sebagai bulatan besar, dan rata-rata kolom itu tertarik ke ekor garis yang
            # masuk ke bulatan (-0,168 vs label resmi -0,15, cek 3 Des 2026).
            potong = max(_kelompok(ys), key=len)
            xs.append(x)
            pusat.append(sum(potong) / len(potong))
    if len(xs) < 0.6 * (kal["kanan"] - kal["kiri"]):
        return None
    peta = dict(zip(xs, pusat))
    penuh = {}
    for x in range(xs[0], xs[-1] + 1):
        if x in peta:
            penuh[x] = peta[x]
        else:
            a = max(k for k in xs if k < x)
            b = min(k for k in xs if k > x)
            penuh[x] = peta[a] + (peta[b] - peta[a]) * (x - a) / (b - a)
    return penuh


def _titik_akhir(px, kal, warna=WARNA_GARIS_2, tol=30, lebar=16):
    """Nilai titik terakhir dari BULATAN penanda di ujung garis (desain baru).

    Segmen terakhir bisa curam dan menyatu dengan bulatan di kolom paling kanan, sehingga
    sampel kolom biasa tercampur (-0,168 vs label resmi -0,15, 3 Des 2026). Di beberapa
    kolom sebelum tepi, bulatan tampil sebagai potongan TERPISAH dari garis; pusat
    potongan itu stabil antar-kolom — itulah titik akhirnya. None bila tidak terlihat."""
    calon = []
    for x in range(kal["kanan"] - lebar, kal["kanan"]):
        ys = [y for y in range(kal["atas"], int(round(kal["bawah"])) + 1)
              if _dekat(px[x, y], warna, tol)]
        potong = _kelompok(ys)
        if len(potong) >= 2:
            calon.append(potong)
    if len(calon) < 2:
        return None
    # Bulatan = potongan paling atas atau paling bawah yang pusatnya stabil antar-kolom.
    for pilih in (0, -1):
        pusat = [sum(p[pilih]) / len(p[pilih]) for p in calon]
        if max(pusat) - min(pusat) <= 2.0:
            y = sorted(pusat)[len(pusat) // 2]
            return round((kal["nol"] - y) / kal["px_per_satuan"], 3)
    return None


def _korelasi(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    sa = sum((x - ma) ** 2 for x in a) ** 0.5
    sb = sum((y - mb) ** 2 for y in b) ** 0.5
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa and sb else 0.0


def tanggali_dari_btc(btc, harga, tgl_akhir, mundur_maks=10):
    """Cari (tanggal kolom pertama, tanggal kolom terakhir) yang membuat garis BTC di grafik
    paling cocok dengan harga BTC asli. Desain baru tidak punya tanda waktu yang bisa dibaca
    tanpa OCR; bentuk garis harga BTC-nya sendiri adalah jam yang bisa diverifikasi.
    Return (awal, akhir, korelasi)."""
    import math
    hari_ada = sorted(harga)
    log_p = {d: math.log(v) for d, v in harga.items() if v and v > 0}
    xs = sorted(btc)[::3]
    x0, x1 = min(btc), max(btc)
    tinggi = [-btc[x] for x in xs]                    # y piksel naik ke bawah
    def harga_pada(d):
        i = bisect.bisect_right(hari_ada, d) - 1
        return log_p.get(hari_ada[i]) if i >= 0 else None
    terbaik = (-2, None, None)
    for mundur in range(0, mundur_maks + 1):
        akhir = tgl_akhir - timedelta(days=mundur)
        for rentang in range(300, 1500, 2):
            awal = akhir - timedelta(days=rentang)
            seri = [harga_pada(awal + timedelta(days=(x - x0) / (x1 - x0) * rentang)) for x in xs]
            if None in seri:
                continue
            r = _korelasi(tinggi, seri)
            if r > terbaik[0]:
                terbaik = (r, awal, akhir)
    return terbaik[1], terbaik[2], terbaik[0]


def digitasi(path, tgl_grafik, harga=None):
    """Urai grafik jadi deret mingguan [(tanggal, nilai)]. Raise GagalKalibrasi.
    `harga` ({date: close} BTC) hanya dipakai desain baru untuk menanggali sumbu waktu."""
    Image = _pillow()
    if Image is None:
        raise GagalKalibrasi("Pillow tidak tersedia")
    img = Image.open(path).convert("RGB")
    W, H = img.size
    px = img.load()
    if _desain_baru(px, W, H):
        return _digitasi_2(px, W, H, tgl_grafik, harga)
    kal = kalibrasi(px, W, H)

    kolom = []
    for x in range(kal["kiri"] + 1, kal["kanan"]):
        # HANYA di dalam area plot. Versi pertama memindai dari baris 15, dan bilah judul
        # grafik berwarna biru tua yang mirip warna garis sentimen: rata-rata tiap kolom
        # tertarik ke atas. Hasilnya bacaan terkini 0,55 padahal legenda resmi 0,324, dan
        # 69 dari 137 minggu terbaca "optimis ekstrem" dengan NOL minggu pesimis — padahal
        # garisnya jelas turun ke -0,33 beberapa kali. Kalibrasi skalanya benar; yang
        # tercemar adalah piksel yang dianggap garis.
        ys = [y for y in range(kal["atas"], kal["bawah"] + 1) if _dekat(px[x, y], WARNA_GARIS)]
        if ys:
            kolom.append((x, (kal["nol"] - sum(ys) / len(ys)) / kal["px_per_satuan"]))
    if len(kolom) < 100:
        raise GagalKalibrasi(f"garis sentimen cuma {len(kolom)} kolom")
    # Sentimen sentix adalah selisih proporsi, jadi secara definisi berada di [-1, 1].
    # Nilai di luar itu berarti skala yang dipakai salah, bukan pasar yang ekstrem.
    if any(abs(v) > 1.0 for _, v in kolom):
        raise GagalKalibrasi("nilai di luar [-1, 1] — skala salah")

    tanda, tgl_tanda = pasang_tanggal(kal, kolom[-1][0], tgl_grafik)
    per_tgl = [(x_ke_tanggal(x, tanda, tgl_tanda), v) for x, v in kolom]
    # Satu nilai per minggu: kolom terdekat ke tiap tanggal mingguan, mundur dari akhir.
    mingguan, tgl = [], per_tgl[-1][0]
    semua_tgl = [t for t, _ in per_tgl]
    while tgl >= per_tgl[0][0]:
        i = min(range(len(semua_tgl)), key=lambda k: abs((semua_tgl[k] - tgl).days))
        mingguan.append((tgl, round(per_tgl[i][1], 3)))
        tgl -= timedelta(days=7)
    mingguan.reverse()
    return mingguan, kal


def _digitasi_2(px, W, H, tgl_grafik, harga=None):
    kal = kalibrasi_2(px, W, H)
    senti = _garis(px, kal, WARNA_GARIS_2, 30)
    btc = _garis(px, kal, WARNA_BTC_2, 20)
    if not senti:
        raise GagalKalibrasi("garis sentimen tidak utuh")
    if not btc:
        raise GagalKalibrasi("garis harga BTC tidak utuh — sumbu waktu tak bisa ditanggali")
    harga = harga if harga is not None else _harga_btc_harian()
    if not harga:
        raise GagalKalibrasi("riwayat harga BTC tidak tersedia untuk menanggali grafik")
    awal, akhir, r = tanggali_dari_btc(btc, harga, tgl_grafik)
    if awal is None or r < 0.97:
        raise GagalKalibrasi(f"garis BTC tidak cocok dengan harga asli (korelasi {r:.3f})")
    x0, x1 = min(btc), max(btc)
    hari = (akhir - awal).days
    def x_untuk(d):
        return x0 + (d - awal).days / hari * (x1 - x0)
    kunci = sorted(senti)
    mingguan, d = [], akhir
    while d >= awal:
        x = min(max(round(x_untuk(d)), kunci[0]), kunci[-1])
        sekitar = [senti[k] for k in (x - 1, x, x + 1) if k in senti]
        y = sum(sekitar) / len(sekitar)
        mingguan.append((d, round((kal["nol"] - y) / kal["px_per_satuan"], 3)))
        d -= timedelta(days=7)
    mingguan.reverse()
    akhir_bulat = _titik_akhir(px, kal)
    if akhir_bulat is not None and abs(akhir_bulat - mingguan[-1][1]) <= 0.05:
        mingguan[-1] = (mingguan[-1][0], akhir_bulat)
    if any(abs(v) > 1.0 for _, v in mingguan):
        raise GagalKalibrasi("nilai di luar [-1, 1] — skala salah")
    kal.update({"tanggal_awal": awal.isoformat(), "tanggal_akhir": akhir.isoformat(),
                "korelasi_btc": round(r, 4)})
    return mingguan, kal


def _harga_btc_harian():
    """Harga BTC harian: Yahoo (tanpa kunci) lalu FRED sebagai cadangan."""
    try:
        import jam_likuiditas as jl
        h = jl.harga_yahoo("BTC-USD")
        if h:
            return {date.fromisoformat(t): v for t, v in h.items()}
    except Exception:
        pass
    try:
        return _harga_btc()
    except Exception:
        return {}


def zona(v):
    if v >= AMBANG_OPTIMIS:
        return "OPTIMIS EKSTREM (kontrarian: waspada konsolidasi)"
    if v <= AMBANG_PESIMIS:
        return "PESIMIS EKSTREM (kontrarian: biasanya mendahului kenaikan)"
    if v >= 0:
        return "netral condong optimis"
    return "netral condong pesimis"


def ambil(paksa=False):
    """Bacaan terkini + riwayat. Return dict; kunci 'tidak_tersedia' kalau gagal."""
    import tempfile
    d = tempfile.mkdtemp(prefix="sentix_")
    png = os.path.join(d, "sntm.png")
    ok, tgl_grafik, err = unduh(png)
    if not ok:
        return {"tidak_tersedia": err, "sumber": URL_HALAMAN}
    tgl_grafik = tgl_grafik or datetime.now(timezone.utc).date()
    try:
        deret, kal = digitasi(png, tgl_grafik)
    except GagalKalibrasi as e:
        return {"tidak_tersedia": f"grafik tidak bisa diurai dengan yakin: {e}",
                "sumber": URL_HALAMAN}
    finally:
        try:
            os.remove(png)
            os.rmdir(d)
        except OSError:
            pass

    hari_ini = datetime.now(timezone.utc).date()
    t_akhir, v_akhir = deret[-1]
    # Desain baru: header Last-Modified server kini = waktu unduh, bukan waktu survei.
    # Tanggal titik terakhir (dari pencocokan garis BTC) yang dipakai untuk umur data.
    if kal.get("tanggal_akhir"):
        tgl_grafik = t_akhir
    umur = (hari_ini - tgl_grafik).days
    ringkas = lambda n: [v for _, v in deret[-n:]]
    hasil = {
        "indikator": "sentix Bitcoin Sentiment (ekspektasi investor 1 bulan, survei mingguan)",
        "sumber": URL_HALAMAN,
        "tanggal_grafik": tgl_grafik.isoformat(),
        "umur_hari": umur,
        "bacaan_terkini": v_akhir,
        "zona": zona(v_akhir),
        "empat_minggu_terakhir": ringkas(4),
        "perubahan_4_minggu": round(v_akhir - deret[-5][1], 3) if len(deret) >= 5 else None,
        "rentang_riwayat": f"{deret[0][0].isoformat()} s/d {t_akhir.isoformat()}",
        "jumlah_minggu": len(deret),
        "wajib_dibaca": (
            "Angka ini DIDIGITALKAN KODE dari grafik resmi sentix — sentix tidak menerbitkan "
            "angkanya. Presisinya sekitar +/-0,01 (divalidasi: desain lama 0,315 vs legenda "
            "0,324; desain baru -0,152 vs label -0,15). Tanggal tiap titik pada desain baru "
            "diturunkan dari pencocokan garis BTC di grafik dengan harga BTC asli. Sebut "
            "sebagai perkiraan dua desimal, bukan tiga. "
            "Ini SENTIMEN, bukan VALUASI: ia mengukur ekspektasi dan emosi investor, bukan "
            "apakah harga mahal atau murah. Sentix sendiri membacanya secara KONTRARIAN — "
            "ekstrem negatif biasanya mendahului kenaikan, optimisme tinggi adalah "
            "peringatan. 'H1' di legendanya berarti horizon 1 bulan, BUKAN timeframe 1 jam. "
            "Survei mingguan: sebut umurnya."),
    }
    if umur > UMUR_BASI_HARI:
        hasil["peringatan_basi"] = (f"Grafik berumur {umur} hari — melewati satu siklus "
                                    f"survei mingguan. Sebutkan bahwa bacaannya lama.")
    hasil["_deret"] = [(t.isoformat(), v) for t, v in deret]
    return hasil


def _harga_btc():
    """Harga BTC harian dari FRED (CBBTCUSD). Return {date: close}.

    Lewat fred.py: fredgraph diblokir dari runner GitHub (16 Okt 2026)."""
    import fred
    data, _ = fred.seri("CBBTCUSD")
    keluar = {}
    for t, v in data or []:
        try:
            keluar[date.fromisoformat(t)] = v
        except ValueError:
            continue
    return keluar


def uji_kontrarian(deret, harga, maju_hari=28):
    """Apakah sentimen EKSTREM mendahului arah harga yang berlawanan?

    Klaim sentix adalah klaim kontrarian yang bisa diperiksa: kalau benar, return 4 minggu
    sesudah zona pesimis ekstrem harus lebih baik daripada sesudah zona optimis ekstrem.
    Dibandingkan juga dengan SELURUH minggu, supaya "naik sesudah pesimis" tidak dikira
    sinyal padahal BTC memang cenderung naik di periode itu.
    """
    tgl_harga = sorted(harga)

    def harga_pada(d):
        i = bisect.bisect_right(tgl_harga, d) - 1
        return harga[tgl_harga[i]] if i >= 0 else None

    def ret(d):
        a, b = harga_pada(d), harga_pada(d + timedelta(days=maju_hari))
        if not a or not b or d + timedelta(days=maju_hari) > tgl_harga[-1]:
            return None
        return (b - a) / a * 100

    grup = {"semua": [], "pesimis_ekstrem": [], "optimis_ekstrem": [], "netral": []}
    for t, v in deret:
        r = ret(date.fromisoformat(t) if isinstance(t, str) else t)
        if r is None:
            continue
        grup["semua"].append(r)
        if v <= AMBANG_PESIMIS:
            grup["pesimis_ekstrem"].append(r)
        elif v >= AMBANG_OPTIMIS:
            grup["optimis_ekstrem"].append(r)
        else:
            grup["netral"].append(r)

    def ringkas(xs):
        if not xs:
            return {"n": 0}
        s = sorted(xs)
        return {"n": len(xs), "median_persen": round(s[len(s) // 2], 2),
                "rata_persen": round(sum(xs) / len(xs), 2),
                "naik_persen": round(sum(1 for x in xs if x > 0) / len(xs) * 100, 1)}

    hasil = {k: ringkas(v) for k, v in grup.items()}
    hasil["horizon_hari"] = maju_hari
    semua = hasil["semua"]
    # Tiap sisi dinilai TERPISAH terhadap seluruh minggu. Menuntut kedua sisi cukup sampel
    # sebelum mengatakan apa pun (versi pertama) mengubur temuan yang justru relevan untuk
    # keputusan: pada grafik 5 Sep 2026 sisi pesimis cuma n=1, tapi sisi optimis n=15
    # memperlihatkan BTC naik LEBIH dari rata-rata sesudah zona "peringatan" — kebalikan
    # klaim kontrarian. User yang menjual di zona merah perlu tahu itu.
    catatan = []
    for nama, label, harap_lebih_baik in (("pesimis_ekstrem", "pesimis ekstrem", True),
                                          ("optimis_ekstrem", "optimis ekstrem", False)):
        g = hasil[nama]
        if g.get("n", 0) < 5:
            catatan.append(f"{label}: n={g.get('n', 0)}, terlalu sedikit untuk dinilai")
            continue
        lebih_baik = g["median_persen"] > semua["median_persen"]
        cocok = lebih_baik == harap_lebih_baik
        catatan.append(
            f"{label} (n={g['n']}): median {maju_hari} hari sesudahnya {g['median_persen']}% "
            f"vs seluruh minggu {semua['median_persen']}% -> "
            + ("SEARAH klaim kontrarian" if cocok else "BERLAWANAN dengan klaim kontrarian"))
    hasil["vonis"] = (
        "; ".join(catatan)
        + ". Minggu-minggu yang berdekatan saling tumpang tindih, jadi jumlah KEJADIAN "
          "independennya jauh lebih kecil dari n — anggap ini petunjuk, bukan bukti. Riwayat "
          "grafiknya pun hanya sejak Jan 2024.")
    return hasil


def main():
    ap = argparse.ArgumentParser(description="sentix Bitcoin Sentiment, didigitalkan kode")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--uji", action="store_true", help="ukur sinyal kontrarian vs harga BTC")
    args = ap.parse_args()
    hasil = ambil()
    if hasil.get("tidak_tersedia"):
        print(json.dumps(hasil, indent=2, ensure_ascii=False) if args.json
              else "TIDAK TERSEDIA: " + hasil["tidak_tersedia"])
        return 1
    if args.uji:
        harga = _harga_btc()
        if not harga:
            hasil["uji_kontrarian"] = {"tidak_tersedia": "harga BTC FRED gagal diambil"}
        else:
            hasil["uji_kontrarian"] = uji_kontrarian(hasil["_deret"], harga)
    hasil.pop("_deret", None)
    if args.json:
        print(json.dumps(hasil, indent=2, ensure_ascii=False))
        return 0
    for k, v in hasil.items():
        print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
