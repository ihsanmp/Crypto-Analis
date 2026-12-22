"""Temuan uji ujung-ke-ujung 22 Des 2026 (run 51014736062): 16 pertanyaan "lulus", isinya tidak."""
import os
import sys
from datetime import datetime, timezone

import pytest

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "cloud"))
import bot_oneshot as bot  # noqa: E402
import derivatif  # noqa: E402,F401
import indicators  # noqa: E402
import kalender  # noqa: E402
import rapor  # noqa: E402

KINI = datetime(2026, 12, 22, 8, 58, tzinfo=timezone.utc)

# ---- imbalan:risiko dihitung dari ZONA ENTRY. Teks rencana & level persis dari run itu.
RENCANA = {
    "btc": ("Harga $45.448 · EMA21 harian $48.917", """Entry   40% $43.500–44.000
        35% $42.450–43.000
        25% $41.300–41.800
Invalid $39.900 (close harian di bawah ini)
Target  $47.585 → $50.331 → $53.355""", "2,6", 2.58),
    "eth": ("Harga $1.468 · EMA21 harian $1.514", """Entry   40% $1.384–1.412
        35% $1.340–1.364
        25% $1.303–1.325
Invalid $1.240 (close harian di bawah ini)
Target  $1.594 → $1.691 → $1.835""", "2,9", 2.86),
    "nvda": ("Harga $135,02 · EMA21 harian $137,50", """Entry   40% $129,6–131,7
        35% $126,5–128,4
        25% $122,5–123,5
Invalid $117 (close harian di bawah ini)
Target  $146,9 → $150,4 → $154,0""", "2,1", 2.15),
    "hype": ("Harga $64,52 · EMA21 harian $63,84", """Entry   40% $62,0–63,0
        35% $60,0–61,0
        25% $57,5–58,5
Invalid $54,6 (tesis gugur bila close harian di bawah ini)
Target  $72,1 → $75,6 → $80,8""", "2,5", 2.55),
    # Entry DI ATAS harga kini (tunggu tembus). Dulu dihitung 5,31 dari harga pasar.
    "eurusd": ("Harga $1,0710 · RSI harian 31", """Entry   bertahap $1,0895–$1,0915
Invalid $1,0784 (close harian di bawahnya)
Target  $1,1045 → $1,1161""", "1,2", 1.64),
}


def _balasan(nama, ditulis=None):
    harga, rencana, asli, _ = RENCANA[nama]
    return (f"🧮 SKOR 57/100\n🎯 BIAS SPOT: TAHAN\n\n{harga}\n\n{rencana}\n"
            f"R:R     1:{ditulis or asli} bila semua entry terisi\n")


@pytest.mark.parametrize("nama", sorted(RENCANA))
def test_rasio_yang_benar_tidak_ditimpa(nama):
    body = _balasan(nama)
    im = bot.audit_imbalan(body)
    assert im["rasio_imbalan_risiko"] == RENCANA[nama][3]
    assert im["dihitung_dari"] == "rata-rata entry"
    assert bot.audit_hitung(body, im) == []
    assert bot.perbaiki_hitung_kode(body, im) == (body, [])


def test_rasio_yang_memang_salah_tetap_dibetulkan():
    body = _balasan("btc", "6,5")
    im = bot.audit_imbalan(body)
    assert bot.audit_hitung(body, im)
    baru, catatan = bot.perbaiki_hitung_kode(body, im)
    assert "1:2,58 " in baru and catatan


def test_entry_tak_terbaca_atau_bertentangan_berarti_diam():
    dasar = "BIAS: TAHAN\nHarga $100\n{}\nInvalid $90\nTarget $120\nR:R 1:9\n"
    assert bot.audit_imbalan(dasar.format("Entry   tunggu konfirmasi dulu")) is None
    assert bot.audit_imbalan(dasar.format("Entry   $85–88")) is None      # di bawah invalid
    assert bot.audit_imbalan(dasar.format(""))["dihitung_dari"] == "harga saat panggilan"


def test_peringatan_menyebut_dasar_yang_benar():
    body = ("BIAS: TAHAN\nHarga $100\nEntry   $98–$100\nInvalid $80\nTarget $103 → $107\n")
    p = bot.peringatan_audit("", "", "", bot.audit_imbalan(body))
    assert "rata-rata target dari zona entry" in p and "target pertama" not in p


def test_target_rencana_bukan_target_produksi():
    t = ("BIAS: TAHAN\n• OPEC+: target produksi Desember tetap (29 Nov)\nHarga $82,45\n"
         "Invalid $75,50\nEntry   bertahap $79,07–$80,56, setelah ada close harian\n"
         "Target  $88,09 → $93,50\n")
    p = rapor.urai_panggilan(t)
    assert p["level_target"] == [88.09, 93.5] and round(p["level_entry"], 3) == 79.815


def test_rasio_lama_dari_harga_pasar_tidak_dituduhkan_ke_model():
    """rapor.jsonl berisi 16 rasio dari harga pasar; analisa berikutnya dibekali
    "10 dari 16 panggilan berasio buruk". Hanya rasio berdasar jelas yang boleh dihitung."""
    lama = [{"status": "TERBUKA", "bias": "TAHAN", "rasio_imbalan_risiko": 0.5}] * 10
    assert "peringatan_rasio" not in rapor._hitung(lama)
    baru = [dict(e, dihitung_dari="rata-rata entry") for e in lama]
    assert "10 dari 10" in rapor._hitung(lama + baru)["peringatan_rasio"]


# ---- aset yang dibaca
@pytest.mark.parametrize("perintah,harap", [
    ("nvda", ("saham", "NVDA")), ("NVDA", ("saham", "NVDA")), ("tesla", ("saham", "TSLA")),
    ("token nvda", ("crypto", "NVDA")), ("koin nvda", ("crypto", "NVDA")),
    ("hype", ("crypto", "HYPE")), ("btc", ("crypto", "BTC")), ("coin", ("crypto", None)),
    ("arm", ("crypto", "ARM")), ("saham arm", ("saham", "ARM")),
])
def test_analisa_ticker_saham_populer(perintah, harap):
    assert bot.jenis_aset(perintah) == harap


@pytest.mark.parametrize("pesan,harap", [
    ("apakah bull run mulai saat matahari masuk aries?", (None, None)),
    ("kalo ini cuma liquidation sweep gimana jadinya?", (None, None)),
    ("btc udah masuk fase distribusi?", ("crypto", "BTC")),
    ("masuk pump di 0.0025?", ("crypto", "PUMP")),
    ("beli koin pump?", ("crypto", "PUMP")), ("beli koin apa ya", (None, None)),
    ("nvda gimana?", ("saham", "NVDA")), ("beli nvda sekarang?", ("saham", "NVDA")),
    ("btc turun gara-gara nvda?", ("crypto", "BTC")),
    ("dollar cost averaging bagus gak?", (None, None)),
])
def test_aset_dari_kalimat(pesan, harap, monkeypatch):
    monkeypatch.setattr(indicators, "resolve_ticker", lambda k: (None, None, None))
    assert bot.aset_dari_pesan(pesan, dalam=True) == harap


def test_kata_biasa_butuh_koin_besar(monkeypatch):
    urut = {"aster": 60, "kabut": 2400}
    monkeypatch.setattr(indicators, "resolve_ticker",
                        lambda k: (k.upper(), k, k) if k.lower() in urut else (None,) * 3)
    monkeypatch.setattr(indicators, "peringkat_koin", lambda k: urut.get(k.lower()))
    assert bot.aset_dari_pesan("prediksi aster bulan ini", dalam=True) == ("crypto", "ASTER")
    assert bot.aset_dari_pesan("pasar lagi bearish penuh kabut", dalam=True) == (None, None)
    assert bot.aset_dari_pesan("harga kabut berapa", dalam=True) == ("crypto", "KABUT")


# ---- waktu, istilah, tautan
def test_jam_utc_yang_ditulis_wib_dibetulkan():
    assert "15:51 WIB)" in bot.betulkan_jam_wib("BTC $45.454 (22 Des 2026, 08:51 WIB+7)", KINI)
    for benar in ("Data per 22 Des 2026 15:49 WIB", "FOMC 27 Jan 08:50 WIB",
                  "rilis besok 08:50 WIB"):
        assert bot.betulkan_jam_wib(benar, KINI) == benar


def test_header_memuat_nama_hari():
    assert bot._HARI_ID[KINI.weekday()] == "Selasa"
    assert any(f"Hari ini: {x}," in bot.header_waktu() for x in bot._HARI_ID)


def test_istilah_brief_tidak_sampai_ke_pengguna():
    k = bot.buang_istilah_dalam("Konsensusnya tidak ada di brief; on-chain kosong di brief ini")
    assert "brief" not in k and k.count("data yang terkumpul") == 2


def test_tautan_sumber_bukan_halaman_mati(monkeypatch):
    monkeypatch.setattr(bot, "_CG_ID_KOIN", {})
    assert "coins/bitcoin" in bot.jejak_sumber("coingecko", "BTC", "crypto")
    tak_dikenal = bot.jejak_sumber("coingecko", "ZZZQ", "crypto")
    assert "coins/zzzq" not in tak_dikenal and "https://www.coingecko.com" in tak_dikenal
    assert "quote/EURUSD=X" in bot.jejak_sumber("x", "EURUSD", "forex")
    assert "quote/NVDA" in bot.jejak_sumber("x", "NVDA", "saham")


def test_vonis_yang_dinegasikan_tidak_ditukar():
    body = ("Kekuatan katalis 3 · Tokenomics 3 · Ukuran pasar 4 · Tim & VC 4 · Likuiditas 3 · "
            "Timing siklus 3 · Revenue 2\nSkor tertimbang 3,20 → WATCHLIST (2,5-3,5), bukan "
            "\"layak dikejar\".")
    baru, _ = bot.audit_skor_naratif(body)
    assert 'bukan "layak dikejar"' in baru
    salah = body.replace("WATCHLIST (2,5-3,5), bukan \"layak dikejar\"", "LAYAK DIKEJAR")
    assert "WATCHLIST" in bot.audit_skor_naratif(salah)[0]


# ---- kalender rilis
def test_kalender_dalam_wib_dengan_nama_hari():
    kal = {"rilis": [
        {"nama": "Core PCE", "mata_uang": "USD", "waktu": "2026-12-23T08:30:00-05:00",
         "dampak": "tinggi", "konsensus": "0.2%", "sebelumnya": "0.3%", "aktual": None},
        {"nama": "Kredit", "mata_uang": "AUD", "waktu": "2026-12-21T19:30:00-05:00",
         "dampak": "sedang", "konsensus": None, "sebelumnya": None, "aktual": None},
        {"nama": "Rusak", "mata_uang": "USD", "waktu": None, "dampak": "tinggi",
         "konsensus": None, "sebelumnya": None, "aktual": None}]}
    k = kalender.baris_wib(kal, KINI)
    assert k == ("- Rabu 23 Des 20:30 WIB · USD · Core PCE · dampak tinggi · konsensus 0.2% · "
                 "sebelumnya 0.3%")
    assert "SUDAH LEWAT" in kalender.baris_wib(kal, datetime(2026, 12, 24, tzinfo=timezone.utc))


def test_pertanyaan_jadwal_mengambil_kalender():
    for q in ("jadwal rilis ekonomi minggu ini", "kalender ekonomi besok",
              "data ekonomi apa minggu depan"):
        assert bot._MINTA_KALENDER.search(q), q
    for q in ("jadwal unlock hype", "analisa btc", "halo", "data btc hari ini"):
        assert not bot._MINTA_KALENDER.search(q), q


# ================= ronde kedua (run 51018220271, 20 pertanyaan) =================
def test_tanggal_tanpa_tahun_tetap_tanggal():
    asli = "BTC 24 jam terakhir (data 22 Des, 09:10 UTC) naik ke $45.519; puncak $86.973 (5 Okt)"
    assert "OK" in bot.audit_kesegaran(asli)
    assert "BURUK" in bot.audit_kesegaran("BTC $45.519, puncak $86.973, support $42.451")
    # Stempel waktu tetap ditambahkan: "22 Des" saja tidak menyebut jam maupun tahun.
    assert bot.pastikan_bertanggal(asli).startswith("🕒 Data per ")


def test_sumber_yang_sengaja_tidak_diambil_tidak_dicantumkan():
    brief = ("[LIKUIDASI & OI (coinalyze.py)]\n{}\n"
             "[KEPEMILIKAN (investors.py)]\nGAGAL DIAMBIL — timeout\n"
             "[SENGAJA TIDAK DIAMBIL]\n- kejutan.py (riwayat terlalu pendek)\n- etf.py (tidak berlaku)\n")
    k = bot.jejak_sumber(brief, "SOL", "crypto")
    assert "Coinalyze" in k
    for palsu in ("Cleveland", "SoSoValue", "SEC EDGAR"):
        assert palsu not in k, palsu


def test_sumber_kejutan_menurut_isinya():
    pasar = '[KEJUTAN CPI (kejutan.py, konsensus pasar)]\n{"sumber": "konsensus pasar SoSoValue"}\n'
    assert "SoSoValue" in bot.jejak_sumber(pasar, None, None)
    assert "Cleveland" not in bot.jejak_sumber(pasar, None, None)
    nowcast = '### REAKSI (kejutan.py)\n{"sumber": "Cleveland Fed inflation nowcasting"}\n'
    assert "Cleveland Fed" in bot.jejak_sumber(nowcast, None, None)


def test_arah_batal_yang_terbalik_dibetulkan():
    asli = ("Batal naik kalau close daily tembus balik di atas $66; batal turun kalau break di "
            "bawah $52,92.")
    assert bot.betulkan_arah_batal(asli) == (
        "Naik terkonfirmasi kalau close daily tembus balik di atas $66; turun berlanjut kalau "
        "break di bawah $52,92.")
    for benar in ("Batal naik kalau close di bawah $52", "batal turun bila close di atas $66"):
        assert bot.betulkan_arah_batal(benar) == benar


def test_kalender_tujuh_hari_membuang_yang_lewat():
    rilis = [{"waktu": w} for w in ("2026-12-21T08:30:00-05:00", "2026-12-23T08:30:00-05:00",
                                    "2026-12-31T08:30:00-05:00", None)]
    assert kalender._belum_lewat(rilis, KINI, 7) == [rilis[1]]


def test_semua_jalur_analisa_membawa_kalender():
    src = open(os.path.join(AKAR, "cloud", "bot_oneshot.py"), encoding="utf-8").read()
    assert "tugas.append((*_TUGAS_KALENDER, 0))" in src      # crypto
    assert "    tugas.append(_TUGAS_KALENDER)\n    if jenis ==" in src.replace("\r\n", "\n")


def test_jadwal_fred_menutup_kalender_bls_yang_habis(monkeypatch):
    import io
    import json as _json
    import jadwal
    diminta = []

    def buka(req, timeout=0):
        diminta.append(req.full_url)
        rid = req.full_url.split("release_id=")[1].split("&")[0]
        if rid == "46":
            raise OSError("https://api?api_key=RAHASIA")
        return io.BytesIO(_json.dumps({"release_dates": [
            {"release_id": int(rid), "date": "2099-01-08"}, {"date": "2020-01-01"}]}).encode())
    monkeypatch.setenv("FRED_API_KEY", "RAHASIA")
    monkeypatch.setattr(jadwal.urllib.request, "urlopen", buka)
    hasil, galat = jadwal.rilis_fred({"CPI"})
    assert {h["acara"][:3] for h in hasil} == {"NFP", "PCE"} and len(diminta) == 3
    assert all(h["tanggal"] == "2099-01-08" for h in hasil)
    assert "RAHASIA" not in galat and "OSError" in galat
    monkeypatch.delenv("FRED_API_KEY")
    assert jadwal.rilis_fred() == ([], "FRED_API_KEY kosong")


def test_klaim_zodiak_dijawab_dengan_hasil_uji():
    for q in ("apakah bull run mulai saat matahari masuk aries?", "siklus matahari 2027 gimana"):
        assert bot._KLAIM_ZODIAK.search(q), q
    for q in ("analisa btc", "libra masih ada?", "minyak masuk zona beli"):
        assert not bot._KLAIM_ZODIAK.search(q), q
    assert "0,513" in bot._HASIL_ZODIAK and "TIDAK DIDUKUNG" in bot._HASIL_ZODIAK


def test_perbandingan_memakai_fear_greed_yang_sama(monkeypatch):
    isi = '{"fear_greed_pasar": {"skor_0_100": 12, "label": "Extreme Fear", "kemarin": 14}}'
    monkeypatch.setattr(bot, "_jalankan_terukur", lambda label, args, *a: (isi, None))
    assert "12 (Extreme Fear), kemarin 14" in bot.data_banding(["BTC", "ETH"])
    assert "FEAR" not in bot.data_banding(["NVDA", "AMD"])
    monkeypatch.setattr(bot, "_jalankan_terukur", lambda label, args, *a: (None, "timeout"))
    assert bot._fear_greed() == ""


# ---------- ronde ketiga (22 Des 2026) ----------

def test_jatah_claude_habis_dijelaskan_dengan_jam_pulih(monkeypatch):
    galat = ('{"type":"assistant","api_error":"usage_limit_reached","api_error_params":{"rate_limit_info":'
             '{"status":"rejected","resetsAt":1797942000,"rateLimitType":"five_hour"}}}')
    pesan = bot._pesan_jatah_habis(galat)
    assert "5 jam" in pesan and "22 Des 19:20 WIB" in pesan and "exit" not in pesan
    assert "beberapa jam lagi" in bot._pesan_jatah_habis('"usage_limit_reached"')
    for lain in ("", None, '{"api_error":"overloaded"}', '{"error":"rate_limit"}'):
        assert bot._pesan_jatah_habis(lain) is None

    class Hasil:
        returncode, stdout, stderr = 1, galat, ""
    monkeypatch.setattr(bot.shutil, "which", lambda n: "claude")
    monkeypatch.setattr(bot.subprocess, "run", lambda *a, **k: Hasil())
    teks, err = bot.run_claude("halo", 10, 1, with_tools=False)
    assert teks is None and "Pulih 22 Des 19:20 WIB" in err


def test_penutupan_sebelumnya_bukan_harga_dua_tahun_lalu():
    import market
    from datetime import datetime, timezone

    def d(*a):
        return datetime(*a, tzinfo=timezone.utc).timestamp()
    emas = [[d(2026, 12, 18, 5) * 1000, 0, 0, 0, 3677.9, 0], [d(2026, 12, 21, 5) * 1000, 0, 0, 0, 3635.9, 0]]
    meta = {"chartPreviousClose": 2628.2, "gmtoffset": -18000, "regularMarketTime": d(2026, 12, 22, 12)}
    assert market.penutupan_sebelumnya(emas, meta) == 3635.9
    # Bursa sudah tutup: harga terakhir = candle terakhir, jadi yang dipakai sesi sebelumnya.
    nvda = [[d(2026, 12, 18, 14, 30) * 1000, 0, 0, 0, 141.22, 0], [d(2026, 12, 21, 14, 30) * 1000, 0, 0, 0, 141.44, 0]]
    assert market.penutupan_sebelumnya(nvda, dict(meta, regularMarketTime=d(2026, 12, 21, 21))) == 141.22
    assert market.penutupan_sebelumnya(nvda, {"chartPreviousClose": 134.7}) is None
    assert market.penutupan_sebelumnya([], meta) is None


def test_target_dihitung_hanya_bila_stop_belum_kena():
    import proyeksi

    def c(tinggi, rendah, tutup):
        return [0, tutup, tinggi, rendah, tutup, 0]
    datar = c(100, 100, 100)
    assert proyeksi.target_atau_stop([datar, c(111, 99, 110), datar], 2, 5, 10, True) == (100.0, 0.0)
    # Jatuh ke stop dulu, baru menyentuh target: uji_target bilang kena, padahal rugi.
    jatuh = [datar, c(100, 94, 95), c(111, 95, 110)]
    assert proyeksi.target_atau_stop(jatuh, 2, 5, 10, True) == (0.0, 100.0)
    assert proyeksi.target_atau_stop([datar, c(111, 94, 100), datar], 2, 5, 10, True) == (0.0, 100.0)
    assert proyeksi.target_atau_stop([datar, datar], 5, 5, 10, True) is None
    k = proyeksi.kelayakan([datar] + jatuh * 30, 100, 2, True)
    for b in k["baris"]:
        assert b["target_sebelum_stop_persen"] <= b["peluang_historis_persen"]
        assert b["target_sebelum_stop_persen"] + b["stop_duluan_persen"] <= 100
    assert "impasnya 33%" in k["wajib_dibaca"]


def test_jarak_ema13_ema21_tidak_bisa_disangka_jarak_harga():
    import indicators
    candles = [[i * 86400000, 100 - i * .3, 101 - i * .3, 99 - i * .3, 100 - i * .3, 1] for i in range(120)]
    a = indicators.analyze(candles, drop_unclosed=False)
    assert "ema_gap_pct" not in a and not [k for k in a if k.startswith("harga_vs_ema")]
    assert a["jarak_ema13_ke_ema21_persen"] > 0


def test_jawaban_uji_aries_tidak_dituduh_dari_ingatan():
    isi = "BTC 2012-2025: skor 0,513 (p 0,42), tidak didukung."
    assert "BURUK" not in bot.audit_kesegaran(isi, "x\n\n" + bot._HASIL_ZODIAK)
    assert "BURUK" in bot.audit_kesegaran(isi) and "BURUK" in bot.audit_kesegaran(isi, "brief lain")


def test_perbandingan_mencantumkan_bursa_asal_harga():
    brief = ('### PERBANDINGAN ANTAR-ASET (banding.py)\n{"aset": [{"sumber": "BTC (kraken)"}, '
             '{"sumber": "ETH (kraken)"}, {"sumber": "X (entahapa)"}]}')
    kaki = bot.jejak_sumber(brief)
    assert kaki.count("Kraken https://www.kraken.com") == 1 and "entahapa" not in kaki


# ---------- ronde keempat (22 Des 2026) ----------

def test_saham_bei_diarahkan_ke_jakarta():
    """"analisa saham bbca" membaca ETF Cboe seharga $99, bukan Bank Central Asia."""
    for q, harap in (("saham bbca", "BBCA.JK"), ("bbri", "BBRI.JK"), ("BBCA.JK", "BBCA.JK"),
                     ("saham bca", "BBCA.JK"), ("saham bank bca", "BBCA.JK"), ("saham buka", "BUKA.JK"),
                     ("saham telkom", "TLKM.JK"), ("nvda", "NVDA"), ("saham coin", "COIN")):
        assert bot.jenis_aset(q) == ("saham", harap), q
    # Kata biasa tidak ikut berubah jadi saham tanpa kata "saham".
    for q in ("raja", "buka", "bumi", "wifi", "btc", "bri"):
        assert bot.jenis_aset(q)[0] == "crypto", q
    for q, harap in (("harga tlkm sekarang", "TLKM.JK"), ("prospek saham bank mandiri", "BMRI.JK"),
                     ("beli bbri sekarang?", "BBRI.JK"), ("BBCA.JK gimana?", "BBCA.JK")):
        assert bot.aset_dari_pesan(q) == ("saham", harap), q
    assert bot._semua_aset("bandingkan bbca dan bbri") == {"BBCA.JK", "BBRI.JK"}
    assert bot._semua_aset("bandingkan saham bca dan mandiri") == {"BBCA.JK", "BMRI.JK"}
    assert bot.jenis_banding(["BBCA.JK", "BBRI.JK"]) == "pasar"


def test_saham_apa_bukan_apa_corporation():
    for q in ("saham apa yang bagus sekarang?", "saham bank mana yang menarik?", "saham as lagi turun?"):
        assert bot.aset_dari_pesan(q)[0] != "saham", q
    assert bot.aset_dari_pesan("saham APA gimana?") == ("saham", "APA")
    assert bot.aset_dari_pesan("saham intc gimana?") == ("saham", "INTC")


def test_kalimat_biasa_tidak_menyebut_saham_bei():
    for q in ("raja minyak dunia siapa", "cuan berapa hari ini", "buka posisi sekarang aman?",
              "bumi makin panas", "wifi mati", "halo", "bca lagi error ya", "panik jual btc"):
        assert not [a for a in bot._semua_aset(q) if a.endswith(".JK")], q


def test_brief_saham_bei_tanpa_sumber_amerika(monkeypatch):
    dijalankan = []
    monkeypatch.setattr(bot, "_jalankan_terukur", lambda label, args, *a: (dijalankan.append(args[0]), ("{}", None))[1])
    brief = bot.data_mentah_pasar("BBCA.JK", "saham")
    assert "^JKSE" not in brief and "KINERJA VS IHSG" in brief and "RUPIAH" in brief
    assert "cloud/market.py" in dijalankan and "cloud/proyeksi.py" in dijalankan
    for m in ("stockfund", "earnings", "reaksi_earnings", "peristiwa_sec", "konteks"):
        assert f"cloud/{m}.py" not in dijalankan, m
    assert "SEC EDGAR" not in (bot.jejak_sumber(brief, "BBCA.JK", "saham") or "")
    dijalankan.clear()
    assert "RUPIAH" not in bot.data_mentah_pasar("NVDA", "saham") and "cloud/stockfund.py" in dijalankan


def test_rencana_rupiah_terbaca_pengurai():
    import rapor
    isi = ("BIAS: AKUMULASI\nHarga Rp5.975\nEntry 50% Rp5.800-5.850\n      50% Rp5.700\n"
           "Invalid Rp5.500\nTarget Rp6.200 -> Rp6.600")
    e = rapor.urai_entry(isi)
    p = rapor.urai_panggilan(isi)
    assert e["rata"] == 5762.5 and p["harga_saat_panggilan"] == 5975 and p["level_invalid"] == 5500 and p["level_target"] == [6200, 6600]


def test_judul_aset_tidak_muncul_kalau_nama_perusahaan_disebut():
    assert bot._disebut_di_pesan("analisa tesla", "TSLA") and bot._disebut_di_pesan("saham bca", "BBCA.JK")
    assert bot._disebut_di_pesan("analisa bbca", "BBCA.JK") and not bot._disebut_di_pesan("lanjut?", "TSLA")


def test_jadwal_rilis_yang_belum_terbit_dikatakan(monkeypatch):
    import jadwal
    ics = "BEGIN:VEVENT\nDTSTART:20990108\nSUMMARY:Employment Situation\nEND:VEVENT"
    monkeypatch.setattr(jadwal, "_ambil", lambda *a, **k: (ics, False, None))
    monkeypatch.setattr(jadwal, "rilis_fred", lambda ada=(): ([], None))
    monkeypatch.setattr(jadwal, "rilis_tabel", lambda ada=(): [])
    h = jadwal.rilis_bls()
    c = h["tanggal_tidak_ditemukan"]
    assert "CPI" in c and "NFP" not in c and "JANGAN menebak" in c
    assert "BUKAN berarti belum terbit" in c        # klaim lama "belum terbit" ternyata keliru
    monkeypatch.setattr(jadwal, "rilis_fred", lambda ada=(): ([], "FRED TimeoutError"))
    h = jadwal.rilis_bls()
    assert "tanggal_tidak_ditemukan" not in h and "TimeoutError" in h["tidak_lengkap"]


def test_perbandingan_saham_mencantumkan_yahoo():
    kepala = "### PERBANDINGAN ANTAR-ASET (banding.py)\n"
    saham = kepala + '{"aset": [{"sumber": "BBRI.JK"}, {"sumber": "BMRI.JK"}]}'
    assert "Yahoo Finance https://finance.yahoo.com" in bot.jejak_sumber(saham)
    assert "Yahoo" not in bot.jejak_sumber(kepala + '{"aset": [{"sumber": "BTC (kraken)"}]}')
    assert bot.jejak_sumber(kepala + "tidak tersedia: timeout") is None


# ---- uji manual user 22 Des 2026: BBCA terbawa ke pertanyaan berikutnya
@pytest.fixture
def setelah_bbca(monkeypatch):
    import time
    monkeypatch.setattr(bot, "_muat_riwayat", lambda: [
        {"chat": bot._id_chat("9"), "waktu": time.time() - 60,
         "pesan": "analisa saham bca", "balasan": "TAHAN"}])


@pytest.mark.parametrize("teks", [
    "jadwal rilis ekonomi minggu ini", "bandingkan nvda dan amd", "btc vs eth",
    "kapan rilis cpi?", "kapan fomc berikutnya?", "jam berapa nfp keluar",
    "saham apa yang bagus sekarang?", "koin apa yang bagus?", "likuiditas fed lagi gimana?",
    "apakah bull run mulai saat matahari masuk aries?", "the fed bakal naikin bunga lagi?",
    "makasih"])
def test_topik_baru_tidak_mewarisi_aset(setelah_bbca, teks):
    lanjut = bot.lanjutan_pasar(teks, "9")
    assert lanjut is None and bot.aset_warisan(teks, "9", None, lanjut)[1] is None


@pytest.mark.parametrize("teks", [
    "kalau seminggu?", "menurutmu masih bisa naik?", "target harganya berapa?",
    "jadwal rilis laporan keuangannya kapan?", "kapan bagi dividen?", "entry dimana?",
    "kalau cpi naik dampaknya gimana?", "kalau the fed naikin bunga gimana?",
    "stop loss nya dimana", "bagaimana pandanganmu?", "pengaruh suku bunga gimana?"])
def test_pertanyaan_lanjutan_tetap_mewarisi_aset(setelah_bbca, teks):
    assert bot.aset_dari_pesan(teks)[1] is None
    lanjut = bot.lanjutan_pasar(teks, "9")
    assert bot.aset_warisan(teks, "9", None, lanjut) == ("saham", "BBCA.JK", "lanjut")


@pytest.mark.parametrize("teks,blok", [
    ("jadwal rilis ekonomi minggu ini", "BLOK-KALENDER"),
    ("bandingkan nvda dan amd", "BLOK-BANDING AMD NVDA"),
    ("kalau seminggu?", "BLOK-ASET BBCA.JK")])
def test_urutan_pesan_user_lewat_process(setelah_bbca, monkeypatch, tmp_path, teks, blok):
    """Jalur process() SUNGGUHAN dengan riwayat, yang tidak pernah ada di ronde 1-5."""
    prompt, keluar = [], []
    monkeypatch.setattr(bot, "JEJAK_PATH", str(tmp_path / "d.json"))
    monkeypatch.setattr(bot, "simpan_riwayat", lambda *a, **k: None)
    monkeypatch.setattr(bot, "send_message", lambda t, c, isi, *a, **k: (keluar.append(isi), True)[1])
    monkeypatch.setattr(bot, "data_kalender", lambda t: "BLOK-KALENDER")
    monkeypatch.setattr(bot, "data_banding", lambda a: "BLOK-BANDING " + " ".join(a))
    monkeypatch.setattr(bot, "data_mentah_pasar", lambda s, *a, **k: "BLOK-ASET " + s)
    monkeypatch.setattr(bot, "data_proyeksi", lambda *a, **k: "")
    monkeypatch.setattr(bot, "run_claude",
                        lambda p, *a, **k: (prompt.append(p), ("jawaban yang cukup panjang", None))[1])
    bot.process("tok", "9", teks)
    assert blok in prompt[-1]
    warisan = blok.endswith("BBCA.JK")
    assert ("BLOK-ASET" in prompt[-1]) is warisan
    assert ("Masih tentang" in keluar[-1]) is warisan


def test_pesan_panjang_tidak_putus_di_tengah_tautan():
    tautan = "https://finansial.bisnis.com/read/2026/bca"
    teks = "isi " * 960 + "\nSumber: " + tautan + " · " + tautan + "\n\nBukan saran keuangan."
    pecah = bot.pecah_pesan(teks)
    assert len(pecah) == 2 and all(len(p) <= bot.BATAS_PESAN for p in pecah)
    assert sum(p.count(tautan) for p in pecah) == 2
    assert "".join("".join(pecah).split()) == "".join(teks.split()), "tidak ada isi yang hilang"
    assert bot.pecah_pesan("x" * 9000) == ["x" * 3900, "x" * 3900, "x" * 1200]
    assert bot.pecah_pesan("pendek") == ["pendek"]


def _utc(*a):
    return datetime(*a, tzinfo=timezone.utc).timestamp()


def test_candle_hari_ini_dipakai_setelah_bursa_tutup():
    from market import masih_berjalan
    bbca = {"instrumentType": "EQUITY", "gmtoffset": 25200, "currentTradingPeriod": {"regular": {
        "start": _utc(2026, 12, 22, 2), "end": _utc(2026, 12, 22, 9, 15)}}}
    candle = _utc(2026, 12, 22, 2)
    assert not masih_berjalan(candle, bbca, _utc(2026, 12, 22, 12, 53)), "bursa sudah tutup"
    assert masih_berjalan(candle, bbca, _utc(2026, 12, 22, 7)), "bursa masih buka"
    assert masih_berjalan(candle, bbca, _utc(2026, 12, 22, 9, 20)), "harga Yahoo masih tertunda"
    assert not masih_berjalan(_utc(2026, 12, 21, 2), bbca, _utc(2026, 12, 22, 7))
    # Sydney buka 23.00 UTC: tanggal UTC-nya "kemarin" padahal sesinya masih berjalan.
    asx = {"instrumentType": "EQUITY", "gmtoffset": 39600, "currentTradingPeriod": {"regular": {
        "start": _utc(2026, 12, 21, 23), "end": _utc(2026, 12, 22, 5)}}}
    assert masih_berjalan(_utc(2026, 12, 21, 23), asx, _utc(2026, 12, 22, 2))
    # Forex & komoditas, atau meta kosong: tetap tanggal UTC.
    for meta in ({**bbca, "instrumentType": "CURRENCY"}, {**bbca, "instrumentType": "FUTURE"}, {}, None):
        assert masih_berjalan(candle, meta, _utc(2026, 12, 22, 23))
        assert not masih_berjalan(candle, meta, _utc(2026, 12, 23, 0, 1))


def test_kalender_menyebut_cakupan_dan_libur():
    kal = {"rilis": [
        {"waktu": "2026-12-23T08:30:00-05:00", "mata_uang": "USD", "dampak": "tinggi"},
        {"waktu": "2026-12-25T02:02:00-05:00", "mata_uang": "EUR", "dampak": "libur"},
        {"waktu": "2026-12-25T02:03:00-05:00", "mata_uang": "EUR", "dampak": "libur"},
        {"waktu": "2026-12-25T08:00:00-05:00", "mata_uang": "USD", "dampak": "libur"}]}
    teks = kalender.cakupan(kal)
    assert "Jumat 25 Des (EUR, USD)" in teks and "BUKAN data belum tersedia" in teks
    assert kalender.cakupan({"rilis": []}) == ""


@pytest.mark.parametrize("teks,hari", [
    ("kalau seminggu?", 7), ("probabilitas btc 3 bulan ke depan", 90), ("2 minggu lagi?", 14),
    ("target sebulan", 30), ("besok gimana", 5), ("target btc?", 60), ("btc setahun", 250),
    ("turun 3 hari terakhir, targetnya?", 60)])
def test_horizon_jendela_proyeksi(teks, hari):
    assert bot.horizon_dari_pesan(teks) == hari


@pytest.mark.parametrize("teks,proyeksi", [
    ("kalau seminggu?", True), ("kalau 3 bulan?", True), ("stop loss nya dimana", False)])
def test_lanjutan_jangka_waktu_memicu_proyeksi(setelah_bbca, monkeypatch, tmp_path, teks, proyeksi):
    diminta = []
    monkeypatch.setattr(bot, "JEJAK_PATH", str(tmp_path / "d.json"))
    monkeypatch.setattr(bot, "simpan_riwayat", lambda *a, **k: None)
    monkeypatch.setattr(bot, "send_message", lambda *a, **k: True)
    monkeypatch.setattr(bot, "data_mentah_pasar", lambda s, *a, **k: "BLOK-ASET " + s)
    monkeypatch.setattr(bot, "data_proyeksi", lambda t, j, s: (diminta.append((t, s)), "P")[1])
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: ("jawaban yang cukup panjang", None))
    bot.process("tok", "9", teks)
    assert diminta == ([(teks, "BBCA.JK")] if proyeksi else [])


def test_banding_saham_membawa_laba_dan_valuasi(monkeypatch):
    import json
    perintah = []

    def jalan(label, args, *a):
        perintah.append(args)
        if "stockfund.py" in args[0]:
            if args[1] == "AMD":
                return json.dumps({"ticker": "AMD", "error": "HTTP 403"}), None
            return json.dumps({"ringkasan": {"revenue_yoy_persen": 62.5}, "rasio": {"pe_ttm": 25.1},
                               "kartu_rasio": {"roe_ttm_persen": 90, "tidak_tersedia": ["x"]},
                               "metrik": {"revenue": "deret-panjang"}}), None
        return json.dumps({"aset": [{"aset": "NVDA", "sumber": "NVDA", "harga": 141.44}]}), None
    monkeypatch.setattr(bot, "_jalankan_terukur", jalan)
    brief = bot.data_banding(["AMD", "NVDA"])
    assert ["cloud/stockfund.py", "NVDA", "--ringkas", "--price", "141.44"] in perintah
    assert '"pe_ttm": 25.1' in brief and "deret-panjang" not in brief and "tidak_tersedia" not in brief
    assert "### FUNDAMENTAL AMD (stockfund.py)\nGAGAL DIAMBIL — HTTP 403" in brief
    assert "SEC EDGAR" in bot.jejak_sumber(brief)
    perintah.clear()
    assert "Laba & valuasi BBRI.JK, BMRI.JK tidak ada" in bot.data_banding(["BBRI.JK", "BMRI.JK"])
    assert "FUNDAMENTAL" not in bot.data_banding(["EURUSD", "GC=F"])
    assert not any("stockfund.py" in p[0] for p in perintah), "SEC hanya untuk emiten AS"


def test_angka_terlacak_tidak_dituduh_dari_ingatan():
    brief = '{"harga": 5975.0, "ema21": 5839.93, "supertrend": 6011.59}'
    assert "OK" in bot.audit_kesegaran("Harga Rp5.975, EMA21 5.839,93, supertrend 6.011,59", brief)
    assert "BURUK" in bot.audit_kesegaran("Harga Rp7.125, EMA21 7.332,10, target 8.450", brief)
    assert "BURUK" in bot.audit_kesegaran("Harga Rp5.975, EMA21 5.839,93")


def test_horizon_saham_dalam_hari_kalender(monkeypatch, capsys):
    """"60 hari (s/d 20 Feb)" untuk saham = 43 candle, bukan 60 (~84 hari kalender)."""
    import json
    import proyeksi
    assert [proyeksi.candle_dalam(h, True) for h in (1, 7, 30, 60, 365)] == [1, 5, 21, 43, 261]
    assert proyeksi.candle_dalam(60, False) == 60
    candles = [[i * 86400000, 100 + i % 7, 103 + i % 7, 97 + i % 7, 100 + i % 5, 1.0]
               for i in range(300)]
    monkeypatch.setattr(proyeksi, "ambil", lambda s, p: (candles, s, "native", None))
    for pasar, n in ((["--pasar"], 43), ([], 60)):
        monkeypatch.setattr(sys, "argv", ["proyeksi.py", "X", "--hari", "60", "--target", "103",
                                          "--prediksi", "7"] + pasar)
        proyeksi.main()
        d = json.loads(capsys.readouterr().out)
        assert d["horizon_hari"] == 60 and d["peluang_historis"]["jendela_diuji"] == 300 - n
        assert d["kelayakan_imbalan_risiko"]["horizon_hari"] == 60
        assert d["uji_target"].get("horizon_hari", 60) == 60
    saham, koin = (proyeksi.prediksi_harga(candles, [7], "X", p)["per_horizon"][0]
                   for p in (True, False))
    assert saham["horizon_hari"] == koin["horizon_hari"] == 7
    assert saham["kisaran_80_persen"][1] < koin["kisaran_80_persen"][1]


def test_banding_perubahan_dalam_hari_kalender(monkeypatch):
    import banding
    candles = [[i * 86400000, 100.0 + i, 101.0 + i, 99.0 + i, 100.0 + i, 1.0] for i in range(300)]
    monkeypatch.setattr(banding, "_ambil", lambda s, p: (candles, s, "native", None))
    for pasar, n7, n30 in ((True, 5, 21), (False, 7, 30)):
        b = banding.satu_aset("X", pasar, 60)
        assert b["perubahan_7h_persen"] == pytest.approx((399 / (399 - n7) - 1) * 100, abs=0.01)
        assert b["perubahan_30h_persen"] == pytest.approx((399 / (399 - n30) - 1) * 100, abs=0.01)
        # Saham: candle terakhir sudah tutup dan harus ikut dihitung di EMA/RSI.
        assert b["ema21_harian"] == pytest.approx(389 if pasar else 388, abs=0.01)


# --- "kapan rilis cpi?" 22 Des 2026, run 51066126968 ---

def test_cpi_november_memakai_tanggal_jadwal_resmi():
    """Tertulis 8 Des (tebakan grafik) padahal 10 Des; tabel `rilis` berhenti di Agustus."""
    import kejutan as k
    d = k._tanggal_resmi({"riwayat": [
        {"bulan_target": "2026-11", "tanggal_rilis": "2026-12-08", "aktual_mom_persen": -0.083}]}, "CPI")
    r = d["riwayat"][0]
    assert r["tanggal_rilis"] == "2026-12-10" and r["tanggal_sumber"] == "BLS (jadwal resmi)"
    # Rilis yang tampaknya digeser jauh tidak dipaksa ke jadwal lama.
    d = k._tanggal_resmi({"riwayat": [{"bulan_target": "2026-11", "tanggal_rilis": "2026-12-20"}]}, "CPI")
    assert d["riwayat"][0]["tanggal_rilis"] == "2026-12-20"


def test_peta_rilis_membawa_konsensus_dan_jam_wib():
    import datetime as dt
    import kejutan as k
    d = k._tanggal_resmi({"riwayat": [{"bulan_target": "2026-11", "tanggal_rilis": "2026-12-08",
                                       "aktual_mom_persen": -0.083}]}, "CPI")
    p = k.peta_rilis("CPI", d, None, hari_ini=dt.date(2026, 12, 22))
    assert p["rilis_berikutnya"]["jadwal_rilis_wib"] == "Rabu 13 Jan 2027 20:30 WIB"
    assert p["rilis_terakhir"]["mom_vs_konsensus_pasar"]["konsensus"] == "-0.1%"
    assert "reaksi_harga" not in p["rilis_terakhir"]


def test_jam_wib_mengikuti_musim_panas_as():
    import jadwal
    assert jadwal.jam_wib("2027-03-12").endswith("20:30 WIB")      # Jumat sebelum jam digeser
    assert jadwal.jam_wib("2027-03-31").endswith("19:30 WIB")
    assert jadwal.jam_wib("2027-11-05").endswith("19:30 WIB")      # berakhir Minggu 7 Nov
    assert jadwal.jam_wib("2027-11-10").endswith("20:30 WIB")
    assert jadwal.jam_wib("2027-01-27", "14:00") == "Kamis 28 Jan 2027 02:00 WIB"


def test_tabel_jadwal_resmi_cocok_dengan_tabel_cpi():
    import json as _json
    import kejutan as k
    t = _json.load(open(os.path.join(AKAR, "cloud", "data", "jadwal_resmi_2027.json"), encoding="utf-8"))
    assert all(len(v) == 12 and [x[5:7] for x in v] == [f"{i:02d}" for i in range(1, 13)]
               for v in t["rilis"].values())
    bls = [v for v in k._tabel_bls()["jadwal"].values() if v.startswith("2027")]
    assert t["rilis"]["CPI"][:len(bls)] == bls


def test_kapan_rilis_membawa_jadwal_resmi():
    for q in ("kapan rilis cpi?", "kapan fomc berikutnya", "jadwal nfp", "cpi kapan keluar"):
        assert bot._KAPAN_RILIS.search(q) and not bot._ACARA_ASET.search(q), q
    for q in ("analisa btc", "kapan earnings nvda", "kapan unlock token arb"):
        assert not (bot._KAPAN_RILIS.search(q) and not bot._ACARA_ASET.search(q)), q
    import jadwal
    b = jadwal.baris_jadwal(
        {"berikutnya": [{"acara": "CPI", "tanggal": "2027-01-13", "hari_lagi": 22},
                        {"acara": "CPI", "tanggal": "2027-02-11", "hari_lagi": 51}]},
        {"berikutnya": [{"tanggal_keputusan": "2027-01-27", "hari_lagi": 36,
                         "disertai_proyeksi_ekonomi": False}]})
    assert b.count("CPI") == 1 and "data Des 2026: Rabu 13 Jan 2027 20:30 WIB" in b
    assert "Kamis 28 Jan 2027 02:00 WIB" in b and "tanpa proyeksi" in b
    assert jadwal.baris_jadwal({}, {}) == ""


def test_peta_rilis_dicantumkan_sumbernya():
    j = bot.jejak_sumber("### PETA RILIS CPI (tanggal resmi BLS; kejutan.py --rilis)\n{}")
    assert "bls.gov" in j and "clevelandfed.org" in j
    g = bot.jejak_sumber("### PETA RILIS CPI (tanggal resmi BLS; kejutan.py --rilis)\nGAGAL DIAMBIL — x")
    assert not g or "bls.gov" not in g


def test_pembuka_meta_dibuang():
    b = bot.buang_pembuka_meta(
        "Topik baru soal jadwal rilis CPI, bukan lanjutan BBCA/NVDA-AMD — datanya sudah ada di data "
        "yang terkumpul, tidak perlu ambil ulang.\n\n**CPI berikutnya** 13 Januari.")
    assert b == "**CPI berikutnya** 13 Januari."
    for utuh in ("Topik baru di pasar minggu ini adalah AI.\n\nIsi.", "CPI naik. Topik baru, bukan lanjutan."):
        assert bot.buang_pembuka_meta(utuh) == utuh


def test_peta_rilis_pce_tidak_mengaku_bersumber_bls(monkeypatch):
    monkeypatch.setattr(bot, "_jalankan_terukur", lambda *a, **k: ("{}", None))
    j = bot.data_rilis("kapan rilis pce", "PCE")
    assert "BLS" not in j and "BEA" in j
    kaki = bot.jejak_sumber(j)
    assert "bls.gov" not in kaki and "clevelandfed.org" in kaki
    assert "tanggal resmi BLS" in bot.data_rilis("kapan rilis cpi", "CPI")


def test_konsensus_cpi_mencantumkan_sosovalue():
    judul = "### PETA RILIS CPI (tanggal resmi BLS; kejutan.py --rilis)\n"
    isi = '{"mom_vs_konsensus_pasar": {"konsensus": "-0.1%", "sumber": "SoSoValue"}}'
    j = bot.jejak_sumber(judul + isi)
    assert j.count("https://sosovalue.com") == 1 and "bls.gov" in j
    assert "sosovalue.com" not in bot.jejak_sumber(judul + "{}")
    # Perbandingan kripto + CPI tidak boleh ikut mengaku memakai Yahoo.
    banding = '\n### PERBANDINGAN ANTAR-ASET (banding.py)\n{"sumber": "ETH (kraken)"}'
    j = bot.jejak_sumber(judul + isi + banding)
    assert "Kraken" in j and "sosovalue.com" in j and "yahoo" not in j.lower()
