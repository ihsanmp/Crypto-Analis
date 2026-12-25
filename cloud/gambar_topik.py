"""Gambar pendamping untuk yang sedang dibahas, selain chart harga (itu gambar.py).

    kalender  rilis ekonomi di hari yang ditanya user, atau di hari yang disebut jawaban
    makro     grafik kecil indikator AS yang ditanya (inflasi, suku bunga, tenaga kerja, ...)
    berita    judul berita terkait + gerak pasar (geopolitik, tarif, sebab harga bergerak)

    python cloud/gambar_topik.py "jadwal ekonomi hari ini" --jawaban jawaban.txt --keluar folder

Isinya diambil KODE dari sumbernya; model tidak ikut menggambar. Kalau datanya kosong,
fungsinya mengembalikan None dan tidak ada gambar yang dikirim: gambar kosong lebih buruk
daripada tidak ada gambar.
"""
import argparse
import html
import io
import math
import os
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from gambar import BULAN, HIJAU, LATAR, MERAH, NAIK, TEKS, WIB, _pillow  # noqa: E402

HARI = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
KARTU, GARIS_TIPIS = (28, 33, 47), (45, 51, 67)
KUNING, GARIS_DATA = (214, 158, 46), (51, 140, 237)
LEBAR, TEPI = 1080, 44
MAKS_BARIS = 11
# "Beberapa hari ke depan": agenda yang lebih jauh dari ini tidak digambar, kecuali memang
# jadwal itu yang ditanya.
HARI_DEKAT = 10


# ------------------------------------------------------------------ alat gambar

_GANTI = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'",
                        "\u201c": '"', "\u201d": '"', "\u2026": "...", "\u00a0": " "})


def _aman(teks):
    """Huruf bawaan Pillow hanya memuat Latin; sisanya tampil sebagai kotak kosong."""
    teks = unicodedata.normalize("NFC", str(teks or "").translate(_GANTI))
    return " ".join("".join(c for c in teks if ord(c) < 0x180).split())


class _Kanvas:
    """Kanvas 2x yang dikecilkan saat disimpan, dengan huruf besar untuk layar HP."""

    def __init__(self, tinggi):
        self.Image, ImageDraw, self.ImageFont = _pillow()
        self.S, self.tinggi, self._huruf = 2, tinggi, {}
        self.im = self.Image.new("RGB", (LEBAR * 2, int(tinggi) * 2), LATAR)
        self.d = ImageDraw.Draw(self.im)

    def f(self, n):
        if n not in self._huruf:
            self._huruf[n] = self.ImageFont.load_default(size=n * self.S)
        return self._huruf[n]

    def lebar(self, teks, n):
        return self.d.textlength(teks, font=self.f(n)) / self.S

    def teks(self, x, y, isi, n, warna=NAIK, jangkar="la"):
        self.d.text((x * self.S, y * self.S), isi, fill=warna, font=self.f(n), anchor=jangkar)

    def kotak(self, x1, y1, x2, y2, warna, r=0):
        k = [v * self.S for v in (x1, y1, x2, y2)]
        if r:
            self.d.rounded_rectangle(k, r * self.S, fill=warna)
        else:
            self.d.rectangle(k, fill=warna)

    def garis(self, titik, warna, tebal=1):
        self.d.line([(x * self.S, y * self.S) for x, y in titik], fill=warna,
                    width=max(1, round(tebal * self.S)), joint="curve")

    def bulat(self, x, y, r, warna):
        self.d.ellipse([(x - r) * self.S, (y - r) * self.S, (x + r) * self.S, (y + r) * self.S],
                       fill=warna)

    def bungkus(self, teks, n, lebar, maks):
        """Teks -> maksimal `maks` baris; sisanya dipotong dengan "..."."""
        baris, kini = [], ""
        for kata in _aman(teks).split():
            coba = f"{kini} {kata}".strip()
            if self.lebar(coba, n) <= lebar or not kini:
                kini = coba
            else:
                baris.append(kini)
                kini = kata
        baris.append(kini)
        if len(baris) > maks:
            akhir = baris[maks - 1]
            while akhir and self.lebar(akhir + "...", n) > lebar:
                akhir = akhir[:-1]
            baris = baris[:maks - 1] + [akhir.rstrip(" ,.") + "..."]
        return baris

    def kepala(self, judul, bawah):
        self.teks(TEPI, 30, _aman(judul), 50)
        self.teks(TEPI, 94, self.bungkus(bawah, 31, LEBAR - 2 * TEPI, 1)[0], 31, TEKS)

    def kaki(self, teks):
        self.teks(TEPI, self.tinggi - 44, self.bungkus(teks, 25, LEBAR - 2 * TEPI, 1)[0], 25, TEKS)

    def png(self):
        keluar = io.BytesIO()
        self.im.resize((LEBAR, int(self.tinggi)), self.Image.LANCZOS).save(
            keluar, "PNG", optimize=True)
        return keluar.getvalue()


def _hasil(berkas, png, ket):
    return {"simbol": None, "berkas": berkas + ".png", "png": png, "ket": ket, "harga": None}


def _koma(teks):
    """"0.2%" -> "0,2%": penulisan angka yang sama dengan jawaban bot."""
    return re.sub(r"(?<=\d)\.(?=\d)", ",", _aman(teks))


def _tgl(d, tahun=False):
    return f"{HARI[d.weekday()]} {d.day} {BULAN[d.month - 1]}" + (f" {d.year}" if tahun else "")


# ------------------------------------------------------------------ kalender ekonomi

# (kelompok, pola untuk nama acara MAUPUN kalimat jawaban, arti singkat). Urutannya penting:
# "FOMC Meeting Minutes" bukan keputusan bunga, "Unemployment Claims" bukan angka pengangguran.
ACARA = tuple((k, re.compile(p, re.I), a) for k, p, a in (
    ("risalah", r"\bminutes\b|risalah", "catatan rapat bank sentral"),
    ("ketua", r"fed chair(?:man|woman)?\b.*\b(?:speaks|testif\w+)|"
              r"(?:pidato|kesaksian) (?:ketua the fed|warsh)", "arah suku bunga"),
    ("klaim", r"(?:unemployment|jobless) claims?|klaim (?:awal )?(?:tunjangan )?pengangguran",
     "klaim pengangguran mingguan"),
    ("adp", r"\badp\b", "tenaga kerja swasta"),
    ("nfp", r"non-?farm|\bnfp\b|payrolls?\b|employment situation", "tambahan tenaga kerja"),
    ("kerja", r"unemployment rate|tingkat pengangguran|average hourly earnings", "pasar kerja"),
    ("jolts", r"\bjolts\b|job openings|lowongan kerja", "lowongan kerja"),
    ("pce", r"\bpce\b|personal income", "inflasi acuan The Fed"),
    ("ppi", r"\bppi\b|producer price|harga produsen", "harga di tingkat produsen"),
    ("cpi", r"\bcpi\b|consumer price|inflasi konsumen|(?:data|rilis|angka) inflasi",
     "inflasi konsumen"),
    ("fomc", r"\bfomc\b|federal funds rate|keputusan (?:suku )?bunga|suku bunga the fed|"
             r"rapat the fed", "suku bunga The Fed"),
    ("ritel", r"retail sales|penjualan (?:ritel|eceran)", "belanja konsumen"),
    ("deflator", r"gdp price index", "inflasi versi PDB"),
    ("pdb", r"\bgdp\b|\bpdb\b|produk domestik bruto", "pertumbuhan ekonomi"),
    ("ism", r"\bism\b|\bpmi\b", "aktivitas usaha"),
    ("yakin", r"consumer (?:confidence|sentiment)|(?:keyakinan|sentimen) konsumen",
     "keyakinan konsumen"),
    ("boj", r"\bboj\b|bank of japan|bank sentral jepang", "bank sentral"),
    ("ecb", r"\becb\b|main refinancing rate|bank sentral eropa", "bank sentral"),
    ("boe", r"\bboe\b|official bank rate|bank of england", "bank sentral"),
))
NEGARA = {"USD": "AS", "EUR": "Eropa", "GBP": "Inggris", "JPY": "Jepang", "CNY": "China",
          "AUD": "Australia", "CAD": "Kanada", "NZD": "Selandia Baru", "CHF": "Swiss"}
_SEBUT_NEGARA = {m: re.compile(p, re.I) for m, p in (
    ("EUR", r"eropa|\beuro\b|jerman|\becb\b"), ("GBP", r"inggris|\buk\b|\bboe\b"),
    ("JPY", r"jepang|\bboj\b"), ("CNY", r"china|tiongkok"), ("AUD", r"australia"),
    ("CAD", r"kanada"), ("NZD", r"selandia"), ("CHF", r"swiss"))}


def _negara_cocok(mata_uang, teks):
    """"CPI" tanpa nama negara berarti CPI AS, bukan CPI Inggris yang rilis lebih dulu."""
    disebut = {m for m, p in _SEBUT_NEGARA.items() if p.search(teks or "")}
    return mata_uang in disebut if mata_uang != "USD" else True


def kelompok(nama):
    return next((k for k, p, _ in ACARA if p.search(nama or "")), (nama or "").lower())


def acara_ekonomi(kini):
    """Rilis penting dari kalender pekan ini & depan, ditambah jadwal resmi 60 hari ke depan.

    Saringannya sama dengan kalender.baris_wib(), yaitu yang dibaca model: dampak tinggi semua
    negara dan dampak sedang AS.
    """
    import jadwal
    import kalender
    hari_ini = kini.astimezone(WIB).date()
    keluar, ada = [], set()
    for ambil in (lambda: kalender.kalender_rilis(False).get("rilis"),
                  lambda: kalender.kalender_rilis(True).get("rilis"),
                  lambda: jadwal.rilis_resmi(hari_ini - timedelta(days=1),
                                             hari_ini + timedelta(days=60), lain=False)):
        try:
            rilis = ambil() or []
        except Exception as e:
            print(f"[gambar] sumber kalender gagal: {type(e).__name__}", file=sys.stderr)
            continue
        baru = []
        for r in rilis:
            if not (r.get("dampak") == "tinggi"
                    or (r.get("dampak") == "sedang" and r.get("mata_uang") == "USD")):
                continue
            try:
                t = datetime.fromisoformat(r["waktu"]).astimezone(WIB)
            except (KeyError, TypeError, ValueError):
                continue
            k = kelompok(r["nama"])
            # CPI dari jadwal resmi tidak ditulis lagi bila kalender sudah memuatnya.
            if (k, r["mata_uang"], t.date()) in ada:
                continue
            baru.append({**r, "t": t, "kelompok": k})
        ada |= {(r["kelompok"], r["mata_uang"], r["t"].date()) for r in baru}
        keluar += baru
    return sorted(keluar, key=lambda r: (r["t"], r["dampak"] != "tinggi", r["nama"]))


_BULAN_ID = {**{b.lower(): i for i, b in enumerate(BULAN, 1)}, "agt": 8, "agus": 8, "may": 5,
             "aug": 8, "oct": 10, "dec": 12}
_NAMA_BULAN = (r"(jan|feb|mar|apr|mei|may|jun|jul|agu|agt|aug|sep|okt|oct|nov|des|dec)[a-z]*\.?")
_RE_TGL = re.compile(r"\b(?:(\d{1,2})\s*[-\u2013/]\s*)?(\d{1,2})\s+" + _NAMA_BULAN
                     + r"(?:\s+(20\d\d))?\b", re.I)
_RE_TGL_EN = re.compile(r"\b" + _NAMA_BULAN + r"\s+(\d{1,2})(?:,?\s+(20\d\d))?\b", re.I)
_RE_ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
_KATA_HARI = ((r"hari ini|(?:malam|sore|siang|pagi) ini|nanti malam|\btoday\b|\btonight\b", 0),
              (r"\bbesok\b|\btomorrow\b", 1), (r"\blusa\b", 2))


def tanggal_disebut(teks, kini):
    """Semua tanggal WIB yang disebut teks, tertulis maupun relatif ("besok", "Rabu")."""
    teks, hari_ini, hasil = teks or "", kini.astimezone(WIB).date(), set()

    def tambah(h, b, t):
        for tahun in ([int(t)] if t else [hari_ini.year, hari_ini.year + 1, hari_ini.year - 1]):
            try:
                d = date(tahun, b, int(h))
            except ValueError:
                continue
            if t or abs((d - hari_ini).days) <= 183:
                hasil.add(d)
                return
    for a, b, bulan, t in _RE_TGL.findall(teks):
        for h in (a, b):
            if h:
                tambah(h, _BULAN_ID[bulan.lower()[:3]], t)
    for bulan, h, t in _RE_TGL_EN.findall(teks):
        tambah(h, _BULAN_ID[bulan.lower()[:3]], t)
    for t, b, h in _RE_ISO.findall(teks):
        tambah(h, int(b), t)
    for pola, maju in _KATA_HARI:
        if re.search(pola, teks, re.I):
            hasil.add(hari_ini + timedelta(days=maju))
    for i, nama in enumerate(HARI):
        # "minggu" hampir selalu berarti pekan, jadi hari Minggu harus ditulis lengkap.
        pola = r"\bhari minggu\b" if nama == "Minggu" else rf"\b{nama}\b"
        if re.search(pola, teks, re.I):
            hasil.add(hari_ini + timedelta(days=(i - hari_ini.weekday()) % 7))
    return hasil


def hari_ditanya(teks, kini):
    """Hari-hari yang diminta pertanyaan soal jadwal, atau None bila tidak menyebut waktu."""
    low, hari_ini = (teks or "").lower(), kini.astimezone(WIB).date()

    def rentang(awal, n):
        return {awal + timedelta(days=i) for i in range(n)}
    if re.search(r"\b(?:minggu|pekan) depan\b|\bnext week\b", low):
        return rentang(hari_ini + timedelta(days=7 - hari_ini.weekday()), 7)
    if re.search(r"\bbulan depan\b", low):
        awal = (hari_ini.replace(day=28) + timedelta(days=4)).replace(day=1)
        return rentang(awal, 31)
    if re.search(r"\bbulan ini\b", low):
        return {d for d in rentang(hari_ini, 31) if d.month == hari_ini.month}
    if re.search(r"\bseminggu\b|\bsepekan\b|\b7 hari\b|beberapa hari", low):
        return rentang(hari_ini, 7)
    if re.search(r"\b(?:minggu|pekan) ini\b|\bthis week\b", low):
        return rentang(hari_ini, 7 - hari_ini.weekday())
    return tanggal_disebut(low, kini) or None


def pilih_hari(teks, jawaban, acara, kini, ditanya):
    """Hari yang digambar. `ditanya` = pertanyaannya memang soal jadwal rilis.

    1. Hari yang diminta user, bila ada rilis di sana.
    2. Rilis yang ditanya namanya ("kapan CPI?"): jadwal terdekatnya.
    3. Hari yang DIMAKSUD jawaban: tanggalnya disebut, dan rilis di tanggal itu juga disebut.
    """
    hari_ini = kini.astimezone(WIB).date()
    nanti = [r for r in acara if r["t"] > kini]
    if ditanya:
        minta = hari_ditanya(teks, kini)
        if minta:
            pas = {r["t"].date() for r in acara if r["t"].date() in minta
                   and r["t"].date() >= hari_ini}
            if pas:
                return pas
        else:
            nama = {k for k, p, _ in ACARA if p.search(teks or "")}
            if re.search(r"\binflasi\b", teks or "", re.I):
                nama.add("cpi")
            luar = {m for m, p in _SEBUT_NEGARA.items() if p.search(teks or "")}
            pas = [r["t"].date() for r in nanti if r["kelompok"] in nama
                   and r["mata_uang"] in (luar or {"USD"})]
            if pas:
                return {pas[0]}
            if not nama:
                pas = {r["t"].date() for r in nanti if (r["t"].date() - hari_ini).days < 7}
                if pas:
                    return pas
    disebut = tanggal_disebut(jawaban, kini)
    batas = 60 if ditanya else HARI_DEKAT
    hasil = set()
    for r in nanti:
        d = r["t"].date()
        # FOMC keluar 02:00 WIB: tanggal AS-nya sehari lebih awal, dan keduanya wajar ditulis.
        dekat = {d, (r["t"].astimezone(timezone.utc) - timedelta(hours=5)).date()}
        pola = next((p for k, p, _ in ACARA if k == r["kelompok"]), None)
        cocok = pola.search(jawaban or "") if pola else r["nama"].lower() in (jawaban or "").lower()
        if ((d - hari_ini).days <= batas and dekat & disebut and cocok
                and _negara_cocok(r["mata_uang"], jawaban)):
            hasil.add(d)
    return hasil


def _jarak_hari(d, hari_ini):
    n = (d - hari_ini).days
    return "hari ini" if n == 0 else "besok" if n == 1 else f"{n} hari lagi"


def kartu_kalender(teks, jawaban, ditanya, kini=None, acara=None):
    """Kalender rilis di hari yang dibahas, atau None bila tidak ada rilis penting."""
    kini = kini or datetime.now(timezone.utc)
    acara = acara_ekonomi(kini) if acara is None else acara
    hari = pilih_hari(teks, jawaban, acara, kini, ditanya)
    isi = [r for r in acara if r["t"].date() in hari]
    if not isi:
        return None
    lebih = 0
    if len(isi) > MAKS_BARIS:                # yang berdampak tinggi didahulukan
        urut = sorted(isi, key=lambda r: (r["dampak"] != "tinggi", r["t"]))
        lebih, isi = len(isi) - MAKS_BARIS, sorted(urut[:MAKS_BARIS], key=lambda r: r["t"])
    hari_ini = kini.astimezone(WIB).date()
    tanggal = sorted({r["t"].date() for r in isi})
    satu = len(tanggal) == 1
    rentang = (f"{_tgl(tanggal[0], True)}, {_jarak_hari(tanggal[0], hari_ini)}" if satu
               else f"{_tgl(tanggal[0])} - {_tgl(tanggal[-1], True)}")

    alat = _Kanvas(10)                        # hanya untuk mengukur panjang tulisan
    x_isi = 212
    baris = []
    for r in isi:
        nama = alat.bungkus(r["nama"], 37, LEBAR - TEPI - x_isi - 24, 2)
        arti = next((a for k, _, a in ACARA if k == r["kelompok"]), "")
        angka = [f"{n} {_koma(r[k])}" for n, k in (("perkiraan", "konsensus"),
                 ("sebelumnya", "sebelumnya"), ("hasil", "aktual")) if r.get(k)]
        baris.append((r, nama, arti, angka, 114 + 44 * (len(nama) - 1) + (40 if angka else 0)))
    tinggi = 150 + sum(b[4] + 12 for b in baris) + (0 if satu else 56 * len(tanggal)) + 64
    k = _Kanvas(tinggi)
    k.kepala("Kalender ekonomi", rentang + " · jam WIB")
    y, terakhir = 150, None
    for r, nama, arti, angka, t in baris:
        d = r["t"].date()
        if not satu and d != terakhir:
            k.teks(TEPI, y + 8, _tgl(d), 32)
            k.teks(TEPI + k.lebar(_tgl(d), 32) + 14, y + 11, _jarak_hari(d, hari_ini), 28, TEKS)
            y += 56
        terakhir = d
        lewat = r["t"] <= kini
        warna = TEKS if lewat else NAIK
        k.kotak(TEPI, y, LEBAR - TEPI, y + t, KARTU, 12)
        k.kotak(TEPI, y + 10, TEPI + 7, y + t - 10,
                MERAH if r["dampak"] == "tinggi" else KUNING, 3)
        k.teks(TEPI + 26, y + 15, f"{r['t']:%H:%M}", 42, warna)
        k.teks(TEPI + 26, y + 64, r["dampak"], 25,
               MERAH if r["dampak"] == "tinggi" else KUNING)
        for i, n in enumerate(nama):
            k.teks(x_isi, y + 13 + 44 * i, n, 37, warna)
        yb = y + 17 + 44 * len(nama)
        k.teks(x_isi, yb, " · ".join(x for x in (
            NEGARA.get(r["mata_uang"], r["mata_uang"]), arti, "sudah lewat" if lewat else "")
            if x), 28, TEKS)
        if angka:
            k.teks(x_isi, yb + 37, "   ".join(angka), 30, warna)
        y += t + 12
    sumber = ("jadwal resmi BLS, BEA, The Fed, FRED (rilis utama AS)"
              if all(r.get("resmi") for r in isi)
              else "Forex Factory" + (", BLS, BEA, The Fed" if any(r.get("resmi") for r in isi)
                                      else ""))
    k.kaki((f"+{lebih} rilis lain. " if lebih else "") + "Sumber: " + sumber)
    utama = [r for r in isi if r["dampak"] == "tinggi"] or isi
    ket = (f"📅 Kalender ekonomi {rentang}\n" + "\n".join(
        f"• {'' if satu else _tgl(r['t'].date()) + ' '}{r['t']:%H:%M} WIB {_aman(r['nama'])}"
        for r in utama[:4]))
    return _hasil(f"kalender_{tanggal[0]:%Y%m%d}", k.png(), ket)


# ------------------------------------------------------------------ indikator makro

# kunci: (pola, judul, seri FRED, olahan, satuan, garis acuan)
#   olahan: level | yoy (persen dari tahun lalu) | tambah (selisih bulanan) | bersih (likuiditas)
MAKRO = {k: (re.compile(p, re.I), *sisa) for k, p, *sisa in (
    ("pce", r"\bpce\b", "Inflasi inti PCE", "PCEPILFE", "yoy", "%", 2.0),
    ("ppi", r"\bppi\b|harga produsen", "Harga produsen (PPI)", "PPIFIS", "yoy", "%", None),
    ("cpi", r"\bcpi\b|inflasi(?!\s+(?:token|suplai|supply|koin))|inflation", "Inflasi konsumen (CPI)", "CPIAUCSL", "yoy", "%", 2.0),
    ("bunga", r"suku bunga|bunga acuan|\bfed\b|\bfomc\b|powell|hawkish|dovish|"
              r"rate (?:cut|hike)|interest rate|moneter|monetary",
     "Suku bunga The Fed", "DFF", "level", "%", None),
    ("riil", r"yield riil|real yield|bunga riil", "Yield riil 10 tahun", "DFII10", "level", "%",
     None),
    ("yield", r"\b(?:yields?|imbal hasil|obligasi)\s+(?:as|us|amerika|treasury|obligasi|bonds?|tenor|"
              r"pemerintah as|\d+)\b|\b(?:bond|treasury) yields?\b|\bus10y\b", "Yield AS 10 tahun",
     "DGS10", "level", "%", None),
    ("nfp", r"\bnfp\b|non-?farm|payrolls?|tenaga kerja|lapangan kerja",
     "Tambahan tenaga kerja (NFP)", "PAYEMS", "tambah", " ribu", None),
    ("kerja", r"pengangguran|unemployment|resesi|recession", "Tingkat pengangguran", "UNRATE",
     "level", "%", None),
    # "btc ke 100 ribu dolar" bukan pertanyaan soal kurs dolar; begitu juga likuiditas pool.
    ("dolar", r"\bdxy\b|(?:indeks|penguatan|pelemahan) dolar|dollar index|"
              r"\bdolar\s+(?:as\s+)?(?:menguat|melemah|naik|turun)", "Indeks dolar AS (broad)",
     "DTWEXBGS", "level", "", None),
    ("likuiditas", r"likuiditas (?:the fed|fed|global|dunia|makro|dolar|bersih)|net liquidity|"
                   r"neraca (?:the )?fed|\bq[te]\b|\btga\b|\brrp\b|reverse repo", "Likuiditas bersih The Fed", "WALCL", "bersih", " triliun $",
     None),
    ("kredit", r"spread kredit|credit spread|high yield", "Selisih bunga kredit berisiko",
     "BAMLH0A0HYM2", "level", "%", None),
    ("pdb", r"\bgdp\b|\bpdb\b|pertumbuhan ekonomi", "Pertumbuhan ekonomi (tahunan)",
     "A191RL1Q225SBEA", "level", "%", None),
    ("m2", r"\bm2\b|uang beredar|money supply", "Uang beredar M2 (tahunan)", "M2SL", "yoy", "%",
     None))}
BAWAAN_MAKRO = ("cpi", "bunga", "kerja", "yield")
# Grafiknya data AS. Untuk "inflasi Indonesia" gambar ini justru menyesatkan.
_LUAR_AS = re.compile(
    r"\bindonesia\b|\brupiah\b|\bidr\b|\bbi[ -]rate\b|bank indonesia|\bjepang\b|\bboj\b|\byen\b|"
    r"\beropa\b|\becb\b|\beuro\b|\binggris\b|\bboe\b|\bchina\b|\btiongkok\b|\bpboc\b|\bindia\b|"
    r"\bkorea\b|\baustralia\b|\bturki\b|\bargentina\b", re.I)
_AS = re.compile(r"\bas\b|amerika|\bus\b|\bfed\b|\bfomc\b", re.I)
_MAKRO_UMUM = re.compile(r"\b(?:makro|macro|ekonomi (?:as|amerika|global|dunia))\b", re.I)


def indikator_makro(teks, jawaban, maks=4):
    """Kunci MAKRO yang digambar: yang ditanya dulu, lalu yang paling banyak dibahas jawaban."""
    if _LUAR_AS.search(teks or "") and not _AS.search(teks or ""):
        return []
    ditanya = sorted((m.start(), k) for k, v in MAKRO.items() if (m := v[0].search(teks or "")))
    pilih = [k for _, k in ditanya]
    umum = _MAKRO_UMUM.search(teks or "")
    if not pilih and not umum:
        return []
    ramai = Counter({k: len(v[0].findall(jawaban or "")) for k, v in MAKRO.items()})
    pilih += [k for k, n in ramai.most_common() if n >= 2 and k not in pilih]
    if umum:
        pilih += [k for k in BAWAAN_MAKRO if k not in pilih]
    return pilih[:maks]


def _deret_makro(kunci):
    """[(tanggal, nilai)] siap gambar, sudah diolah, atau None."""
    import fred
    _, _, kode, olahan, _, _ = MAKRO[kunci]
    mulai = (date.today() - timedelta(days=3 * 366 + 40)).isoformat()
    d, err = fred.seri(kode, mulai)
    if not d:
        print(f"[gambar] {kode} gagal: {err}", file=sys.stderr)
        return None
    d = [(date.fromisoformat(t), v) for t, v in d]
    if olahan == "yoy":
        peta = {(t.year, t.month): v for t, v in d}
        # Lewat bulan, bukan mundur 12 titik: deret resmi bisa berlubang (CPI Okt 2025).
        d = [(t, (v / peta[(t.year - 1, t.month)] - 1) * 100) for t, v in d
             if peta.get((t.year - 1, t.month))]
    elif olahan == "tambah":
        d = [(b[0], b[1] - a[1]) for a, b in zip(d, d[1:]) if (b[0] - a[0]).days <= 31]
    elif olahan == "bersih":
        tga, rrp = fred.seri("WDTGAL", mulai)[0], fred.seri("RRPONTSYD", mulai)[0]
        if not tga or not rrp:
            return None

        def pada(deret, t):
            t = t.isoformat()
            return next((v for s, v in reversed(deret) if s <= t), None)
        # WALCL & WDTGAL dalam juta dolar, RRP dalam miliar.
        d = [(t, (v - pada(tga, t) - pada(rrp, t) * 1000) / 1e6) for t, v in d
             if pada(tga, t) is not None and pada(rrp, t) is not None]
    jarak = (d[-1][0] - d[-2][0]).days if len(d) > 1 else 0
    awal = d[-1][0] - timedelta(days=370 if jarak < 20 else 740)
    d = [x for x in d if x[0] >= awal]
    return d if len(d) >= 4 else None


def _nilai(v, satuan, desimal=2):
    a = f"{v:,.{desimal}f}"
    return a.replace(",", "_").replace(".", ",").replace("_", ".") + satuan


def _desimal(kunci):
    """Sama dengan rilis resminya: BLS/BEA satu angka di belakang koma, NFP bulat."""
    _, _, kode, olahan, _, _ = MAKRO[kunci]
    return 0 if olahan == "tambah" else 1 if olahan == "yoy" or kode in (
        "UNRATE", "A191RL1Q225SBEA") else 2


def kartu_makro(teks, jawaban, ambil=None):
    """Satu panel per indikator (satu sumbu per panel), atau None."""
    kunci = indikator_makro(teks, jawaban)
    if not kunci:
        return None
    ambil = ambil or _deret_makro
    with ThreadPoolExecutor(4) as ex:
        data = [(k, d) for k, d in zip(kunci, ex.map(ambil, kunci)) if d]
    if not data:
        return None
    lebar_p, tinggi_p = LEBAR - 2 * TEPI, 322
    k = _Kanvas(150 + len(data) * (tinggi_p + 18) + 56)
    k.kepala("Indikator ekonomi AS", "Angka terbaru dan geraknya 1-2 tahun terakhir")
    ket = ["📊 Indikator ekonomi AS"]
    for i, (kc, d) in enumerate(data):
        _, judul, _, olahan, satuan, acuan = MAKRO[kc]
        des = _desimal(kc)
        y0, x0 = 150 + i * (tinggi_p + 18), TEPI
        k.kotak(x0, y0, x0 + lebar_p, y0 + tinggi_p, KARTU, 14)
        (t, v), jarak = d[-1], (d[-1][0] - d[-2][0]).days
        bulanan = jarak >= 20
        lalu = d[-2] if bulanan else next(
            (x for x in reversed(d) if x[0] <= t - timedelta(days=30)), d[0])
        sebut = (lambda x: f"{BULAN[x.month - 1]} {x.year}") if bulanan else (
            lambda x: f"{x.day} {BULAN[x.month - 1]} {x.year}")
        kini, dulu = _nilai(v, satuan, des), _nilai(lalu[1], satuan, des)
        arah = ("tetap" if kini == dulu
                else "naik" if v > lalu[1] else "turun")
        k.teks(x0 + 26, y0 + 20, judul, 34)
        k.teks(x0 + 26, y0 + 70, kini, 58)
        k.teks(x0 + 26, y0 + 146, sebut(t), 28, TEKS)
        banding = f"{arah} dari {dulu}" if arah != "tetap" else f"sama, {dulu}"
        k.teks(x0 + 26, y0 + 184, banding, 28, TEKS)
        k.teks(x0 + 26, y0 + 220, f"({sebut(lalu[0])})", 26, TEKS)
        ket.append(f"• {judul}: {kini} ({sebut(t)}), "
                   + (banding if arah != "tetap" else "tidak berubah"))

        # bidang grafik di kanan
        x1, x2, y1, y2 = x0 + 430, x0 + lebar_p - 104, y0 + 82, y0 + tinggi_p - 58
        nilai = [b for _, b in d] + ([acuan] if acuan is not None else [])
        lo, hi = min(nilai), max(nilai)
        if olahan == "tambah":
            lo, hi = min(lo, 0), max(hi, 0)
        ruang = (hi - lo) * .08 or abs(hi) * .02 or 1
        lo, hi = lo - ruang, hi + ruang
        rentang = (d[-1][0] - d[0][0]).days or 1

        def X(s):
            return x1 + (s - d[0][0]).days / rentang * (x2 - x1)

        def Y(p):
            return y2 - (p - lo) / (hi - lo) * (y2 - y1)
        for p in (max(b for _, b in d), min(b for _, b in d)):
            k.garis([(x1, Y(p)), (x2, Y(p))], GARIS_TIPIS)
            k.teks(x2 + 14, Y(p), _nilai(p, "" if len(satuan) > 1 else satuan, des), 24, TEKS,
                   "lm")
        if acuan is not None:
            x = x1
            while x < x2:
                k.garis([(x, Y(acuan)), (min(x + 10, x2), Y(acuan))], KUNING, 1.5)
                x += 18
            # Di ujung yang garis datanya paling jauh, supaya tulisannya tidak tertimpa.
            kanan = abs(d[-1][1] - acuan) >= abs(d[0][1] - acuan)
            k.teks(x2 if kanan else x1, Y(acuan) - 6,
                   f"target {_nilai(acuan, satuan, 0)}", 24, KUNING,
                   "rs" if kanan else "ls")
        if olahan == "tambah":
            b = (x2 - x1) / len(d) * .32
            for s, p in d:
                k.kotak(X(s) - b, min(Y(p), Y(0)), X(s) + b, max(Y(p), Y(0)) + .5, GARIS_DATA)
            k.garis([(x1, Y(0)), (x2, Y(0))], TEKS)
        else:
            k.garis([(X(s), Y(p)) for s, p in d], GARIS_DATA, 3)
            k.bulat(X(t), Y(v), 10, KARTU)
            k.bulat(X(t), Y(v), 7, GARIS_DATA)
        for s, j in ((d[0][0], "la"), (d[-1][0], "ra")):
            k.teks(X(s), y2 + 14, f"{BULAN[s.month - 1]} {s.year}", 25, TEKS, j)
    k.kaki("Sumber: FRED (Federal Reserve Bank of St. Louis)")
    return _hasil("makro_" + "_".join(x for x, _ in data), k.png(), "\n".join(ket))


# ------------------------------------------------------------------ berita & gerak pasar

# Kata pencarian hanya dari daftar ini, bukan kalimat user: isi pesannya tidak ikut terkirim
# ke layanan luar. (pola di pesan/jawaban, kata cari Indonesia)
# Topik sesudah PASAR_MULAI adalah pasar, bukan peristiwa.
PASAR_MULAI = "IHSG"
TOPIK = tuple((re.compile(p, re.I), q) for p, q in (
    (r"\biran\b|teheran", "Iran"), (r"\bisrael\b|netanyahu|eisenkot", "Israel"),
    (r"hormuz", "Selat Hormuz"), (r"\bgaza\b|\bhamas\b|palestina", "Gaza"),
    (r"\blebanon\b|hizbullah|hezbollah", "Lebanon"), (r"houthi|laut merah|red sea", "Houthi"),
    (r"\brusia\b|\brussia\b|putin", "Rusia"), (r"\bukraina\b|\bukraine\b|zelensk", "Ukraina"),
    (r"\btaiwan\b", "Taiwan"), (r"\bchina\b|\btiongkok\b|xi jinping", "China"),
    (r"korea utara|north korea", "Korea Utara"), (r"venezuela", "Venezuela"),
    (r"\bopec\b", "OPEC"), (r"\btarif\b|\btariffs?\b|perang dagang|trade war", "tarif dagang"),
    (r"sanksi|sanctions?\b|embargo", "sanksi"), (r"\btrump\b", "Trump"),
    (r"shutdown|penutupan pemerintah", "government shutdown AS"),
    (r"the fed\b|\bfed\b|\bfomc\b|powell|suku bunga|bunga acuan", "The Fed suku bunga"),
    (r"inflasi|inflation|\bcpi\b|\bpce\b", "inflasi AS"),
    (r"resesi|recession", "resesi AS"), (r"\bihsg\b|bursa indonesia", "IHSG"),
    (r"\brupiah\b", "rupiah"), (r"\bminyak\b|\boil\b|\bbrent\b|\bwti\b", "harga minyak"),
    (r"\bemas\b|\bgold\b|\bxau", "harga emas"), (r"\bbitcoin\b|\bbtc\b", "Bitcoin"),
    (r"\bethereum\b|\beth\b", "Ethereum"), (r"\bsolana\b|\bsol\b", "Solana"),
    (r"\bkripto\b|\bcrypto\b", "kripto"), (r"wall street|bursa as|saham as", "Wall Street"),
))
_GEOPOLITIK = re.compile(
    r"geopoliti|\bperang\b(?! harga)|\bwar\b|\bkonflik\b|\bserangan\b|\brudal\b|\bnuklir\b|gencatan senjata|"
    r"ceasefire|\binvasi\b|\bmiliter\b|perang dagang|trade war|\bsanksi\b|\bembargo\b|\btarif\b|"
    r"\bhormuz\b|\bopec\b|\bgaza\b|\bhouthi\b|\biran\b|\bisrael\b|\brusia\b|\bukraina\b|"
    r"\btaiwan\b|\bshutdown\b", re.I)
_TANYA_BERITA = re.compile(r"\b(?:berita|kabar|news|headlines?|isu terbaru|sentimen berita)\b", re.I)
_TANYA_SEBAB = re.compile(
    r"\b(?:kenapa|mengapa|penyebab|sebab|gara-gara|apa yang (?:bikin|membuat|terjadi))\b.{0,60}"
    r"\b(?:naik|turun|anjlok|jatuh|ambruk|merah|hijau|terbang|melonjak|rally|dump|pump|crash|"
    r"koreksi|melemah|menguat)\b", re.I)
# Media yang punya redaksi. Tanpa saringan ini hasil pencarian memuat blog, situs daur ulang,
# dan artikel penangkal hoaks yang judulnya justru mengutip hoaksnya.
MEDIA = re.compile(
    r"^(?:Reuters|AP News|Associated Press|Bloomberg.*|BBC.*|Al Jazeera.*|Financial Times|"
    r"The Wall Street Journal|WSJ|The New York Times|The Washington Post|The Guardian|CNN.*|CNBC.*|"
    r"Axios|Politico|The Economist|Barron's|MarketWatch|Nikkei Asia|DW.*|France 24|VOA.*|NPR|"
    r"Kompas(?:\.com|\.id|\.tv|TV)?|detik\w*|Kontan.*|Bisnis\.com|Bisnis Indonesia|Tempo.*|"
    r"ANTARA News|Antara News|Katadata.*|Investor\.id|IDX Channel.*|Liputan6.*|"
    r"Media Indonesia|Republika.*|Kumparan.*|kumparan.*|CoinDesk|Cointelegraph|The Block|Decrypt)$",
    re.I)
_KATA_UMUM = set("yang dari dengan untuk pada akan bisa jadi juga dalam lebih atas usai saat "
                 "tidak kata sebut baru hari tahun ini itu oleh bagi soal hingga karena setelah "
                 "masih makin kembali with from that this have will into over after says "
                 "their about amid more than what when".split())
# Rangkuman akhir tahun dan daftar tokoh bukan kabar terbaru walau terbit hari ini.
_BUKAN_KABAR = re.compile(
    r"hoaks|hoax|cek fakta|^\s*\d+\s+\w+ (?:paling|ter\w+)|paling berpengaruh|peristiwa besar|"
    r"kaleidoskop|kilas balik|^\s*(?:foto|video|infografis)\b", re.I)
_KATA_PASAR = set("harga minyak emas pasar saham ekonomi bursa investor rupiah dolar inflasi bunga "
                  "bitcoin kripto pasokan ekspor impor energi obligasi yield".split())
UMUR_BERITA_HARI = 4
PASAR = (("Minyak Brent", "BZ=F"), ("Emas", "GC=F"), ("Dolar (DXY)", "DX-Y.NYB"),
          ("S&P 500", "^GSPC"), ("Bitcoin", "BTC-USD"))
PASAR_RI = (("IHSG", "^JKSE"), ("Dolar ke rupiah", "IDR=X"), ("Minyak Brent", "BZ=F"),
             ("Emas", "GC=F"), ("S&P 500", "^GSPC"))


def soal_berita(teks):
    """Pertanyaannya tentang peristiwa: berita, geopolitik, atau sebab harga bergerak."""
    return bool(_GEOPOLITIK.search(teks or "") or _TANYA_BERITA.search(teks or "")
                or _TANYA_SEBAB.search(teks or ""))


def topik_berita(teks, jawaban, aset="", maks=2):
    """Kata cari: topik di pertanyaan, lalu asetnya, lalu yang paling dibahas jawaban."""
    pilih = [q for p, q in TOPIK if p.search(teks or "")] or ([aset] if aset else [])
    nama = [q for _, q in TOPIK]
    pasar = [q for q in pilih if q in nama and nama.index(q) >= nama.index(PASAR_MULAI)]
    if pasar and pasar[0] != pilih[0]:
        # "dampak perang iran israel ke emas": "Iran harga emas" memberi berita yang menjawab,
        # "Iran Israel" memberi berita politiknya saja (diuji 26 Des 2026).
        pilih = [pilih[0], pasar[0]]
    if not pilih:
        ramai = sorted(((len(p.findall(jawaban or "")), -i, q)
                        for i, (p, q) in enumerate(TOPIK)), reverse=True)
        pilih = [q for n, _, q in ramai if n >= 2]
    return pilih[:maks]


def _kata(teks):
    return {w for w in re.findall(r"[a-z0-9]{4,}", _aman(teks).lower()) if w not in _KATA_UMUM}


def cari_berita(topik):
    """[{"judul","media","waktu"}] dari Google News berbahasa Indonesia; [] bila gagal."""
    q = " ".join(topik) + f" when:{UMUR_BERITA_HARI}d"
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
           + "&hl=id&gl=ID&ceid=ID:id")
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; riset-pasar/1.0)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            isi = r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"[gambar] berita gagal: {type(e).__name__}", file=sys.stderr)
        return []
    keluar = []
    for b in re.findall(r"<item>(.*?)</item>", isi, re.S):
        m = [re.search(p, b, re.S) for p in (r"<title>(.*?)</title>", r"<pubDate>(.*?)</pubDate>",
                                             r"<source[^>]*>(.*?)</source>")]
        if not all(m):
            continue
        judul, waktu, media = (html.unescape(x.group(1)).strip() for x in m)
        try:
            waktu = parsedate_to_datetime(waktu).astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if judul.endswith(" - " + media):
            judul = judul[:-len(media) - 3]
        keluar.append({"judul": judul, "media": media, "waktu": waktu})
    return keluar


def pilih_berita(daftar, jawaban, kini, maks=3):
    """Judul dari media dikenal yang paling nyambung dengan isi jawaban, tanpa judul kembar."""
    isi = _kata(jawaban)
    calon = []
    for b in daftar:
        kata = _kata(b["judul"])
        sama = len(kata & isi)
        umur = (kini - b["waktu"]).total_seconds() / 86400
        if (MEDIA.match(b["media"]) and sama >= 2 and -0.1 < umur <= UMUR_BERITA_HARI
                and not _BUKAN_KABAR.search(b["judul"])):
            calon.append((sama + 1.5 * bool(kata & _KATA_PASAR) - umur * .6, b, kata))
    hasil = []
    for _, b, kata in sorted(calon, key=lambda x: -x[0]):
        if all(len(kata & k) / max(1, min(len(kata), len(k))) < .5 for _, k in hasil):
            hasil.append((b, kata))
        if len(hasil) == maks:
            break
    return sorted((b for b, _ in hasil), key=lambda b: b["waktu"], reverse=True)


def gerak_pasar(teks, hari):
    """[(nama, persen)] perubahan harga selama `hari` hari kalender terakhir."""
    import market
    daftar = PASAR_RI if re.search(r"\bihsg\b|\brupiah\b|\bindonesia\b", teks or "", re.I) else PASAR

    def satu(x):
        nama, simbol = x
        try:
            c, _, err = market.tarik(simbol, "3mo", "1d", berjalan=True)
            batas = c[-1][0] - hari * 86400000
            lama = next(b for b in reversed(c[:-1]) if b[0] <= batas + 6 * 3600000)
            return nama, (c[-1][4] / lama[4] - 1) * 100
        except Exception as e:
            print(f"[gambar] harga {simbol} gagal: {type(e).__name__}", file=sys.stderr)
            return None
    with ThreadPoolExecutor(5) as ex:
        return [x for x in ex.map(satu, daftar) if x]


def _umur(waktu, kini):
    jam = (kini - waktu).total_seconds() / 3600
    return ("baru saja" if jam < 1 else f"{jam:.0f} jam lalu" if jam < 24
            else f"{jam / 24:.0f} hari lalu")


def kartu_berita(teks, jawaban, aset="", kini=None, berita=None, gerak=None):
    """Judul berita terkait di atas, gerak pasar di bawah; None bila beritanya kurang.

    Sengaja "gerak", bukan "reaksi": bahwa harganya bergerak KARENA berita itu tidak diuji.
    """
    kini = kini or datetime.now(timezone.utc)
    topik = topik_berita(teks, jawaban, aset)
    if not topik:
        return None
    sehari = bool(re.search(r"hari ini|barusan|24 jam|semalam|kemarin|tadi", teks or "", re.I))
    hari = 1 if sehari and _TANYA_SEBAB.search(teks or "") else 7
    with ThreadPoolExecutor(2) as ex:
        a = ex.submit(lambda: cari_berita(topik) if berita is None else berita)
        z = ex.submit(lambda: gerak_pasar(teks, hari) if gerak is None else gerak)
        isi, gerak = pilih_berita(a.result(), jawaban, kini), z.result()
    if len(isi) < 2:
        print(f"[gambar] berita {topik}: hanya {len(isi)} yang nyambung, tidak digambar",
              file=sys.stderr)
        return None
    alat = _Kanvas(10)
    judul = [alat.bungkus(b["judul"], 35, LEBAR - 2 * TEPI - 52, 3) for b in isi]
    t_berita = [72 + 44 * len(j) for j in judul]
    k = _Kanvas(150 + sum(t + 12 for t in t_berita)
                + (96 + 62 * len(gerak) + 20 if gerak else 0) + 60)
    k.kepala("Berita terkait", " dan ".join(topik))
    y = 150
    for b, j, t in zip(isi, judul, t_berita):
        k.kotak(TEPI, y, LEBAR - TEPI, y + t, KARTU, 12)
        k.kotak(TEPI, y + 10, TEPI + 7, y + t - 10, GARIS_DATA, 3)
        for i, x in enumerate(j):
            k.teks(TEPI + 28, y + 14 + 44 * i, x, 35)
        k.teks(TEPI + 28, y + t - 44, f"{_aman(b['media'])} · {_umur(b['waktu'], kini)}", 27, TEKS)
        y += t + 12
    lama = "1 hari" if hari == 1 else f"{hari} hari"
    if gerak:
        y += 14
        k.teks(TEPI, y, f"Gerak pasar, {lama} terakhir", 34)
        y += 62
        puncak = max(max(abs(p) for _, p in gerak), .5)
        x0, setengah = 640, 230
        for nama, p in gerak:
            k.teks(TEPI, y + 22, nama, 32, NAIK, "lm")
            x = x0 + p / puncak * setengah
            k.kotak(min(x0, x), y + 6, max(x0, x) + .5, y + 38, HIJAU if p >= 0 else MERAH, 4)
            k.garis([(x0, y - 4), (x0, y + 48)], TEKS)
            k.teks(LEBAR - TEPI, y + 22, f"{p:+.1f}%".replace(".", ","), 32, NAIK, "rm")
            y += 62
    k.kaki("Judul: Google News, hak cipta media masing-masing" + (" · Harga: Yahoo" if gerak else ""))
    ket = f"🌍 {' dan '.join(topik)}: berita terkait" + (
        f" dan gerak pasar {lama} terakhir\n" + " · ".join(
            f"{n} {p:+.1f}%".replace(".", ",") for n, p in gerak) if gerak else "")
    return _hasil("berita_" + re.sub(r"\W+", "_", "_".join(topik)).lower(), k.png(), ket)


# ------------------------------------------------------------------ pilihan

def menyebut_agenda(jawaban, kini=None):
    """Jawaban menyebut nama rilis DAN tanggal: baru sepadan mengambil kalendernya."""
    return (any(p.search(jawaban or "") for _, p, _ in ACARA)
            and bool(tanggal_disebut(jawaban, kini or datetime.now(timezone.utc))))


def pilih(teks, jawaban, minta_kalender, konsep=False, aset=""):
    """(gambar yang DITANYA, gambar yang hanya DISEBUT jawaban): dua daftar [(nama, fungsi)].

    Yang ditanya tampil paling atas; agenda yang sekadar disebut jawaban menyusul di belakang
    chart harga. Pertanyaan pengertian ("apa itu CPI") tidak diberi gambar.
    """
    if minta_kalender:
        utama = [("kalender", lambda: kartu_kalender(teks, jawaban, True))]
        if _TANYA_BERITA.search(teks) and re.search(r"\bma[ck]ro\b", teks, re.I):
            utama.append(("makro", lambda: kartu_makro(teks, jawaban)))
        return utama, []
    if konsep:
        return [], []
    utama = []
    if soal_berita(teks):
        utama.append(("berita", lambda: kartu_berita(teks, jawaban, aset)))
    if indikator_makro(teks, jawaban):
        utama.append(("makro", lambda: kartu_makro(teks, jawaban)))
    return utama, ([("agenda", lambda: kartu_kalender(teks, jawaban, False))]
                   if menyebut_agenda(jawaban) else [])


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("teks")
    ap.add_argument("--jawaban", default="", help="berkas berisi jawaban bot")
    ap.add_argument("--kalender", action="store_true", help="anggap pertanyaannya soal jadwal")
    ap.add_argument("--keluar", default=".", help="folder PNG")
    a = ap.parse_args()
    isi = open(a.jawaban, encoding="utf-8").read() if a.jawaban else a.teks
    for daftar in pilih(a.teks, isi, a.kalender):
        for nama, buat in daftar:
            g = buat()
            if not g:
                print(f"{nama}: tidak ada gambar")
                continue
            os.makedirs(a.keluar, exist_ok=True)
            with open(os.path.join(a.keluar, g["berkas"]), "wb") as f:
                f.write(g["png"])
            print(f"{nama}: {g['berkas']}\n{g['ket']}")


if __name__ == "__main__":
    main()
