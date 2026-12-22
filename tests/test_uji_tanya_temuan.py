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
