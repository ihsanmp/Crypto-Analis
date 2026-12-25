"""Chart bergambar: rute perintah, rencana yang layak digambar, isi PNG, dan pengirimannya."""
import io
import os
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from email import message_from_bytes

import pytest

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "cloud"))
import bot_oneshot as bot  # noqa: E402
import gambar  # noqa: E402
import rapor  # noqa: E402

JAM4 = 4 * 3600 * 1000


def candle(harga, vol=10.0, t0=1_790_000_000_000):
    """Deret candle 4 jam dari daftar harga penutupan."""
    keluar, lalu = [], harga[0]
    for i, h in enumerate(harga):
        keluar.append([t0 + i * JAM4, lalu, max(lalu, h) * 1.002, min(lalu, h) * .998, h, vol])
        lalu = h
    return keluar


def gelombang(n=180, bawah=100.0, atas=110.0, periode=20):
    """Bolak-balik antara dua level: support & resistance-nya jelas."""
    s = periode // 2
    return [bawah + (atas - bawah) * (i % periode if i % periode <= s else periode - i % periode) / s
            for i in range(n)]


# ---------------------------------------------------------------- rute perintah

@pytest.mark.parametrize("teks, aset, tf", [
    ("chart btc", [("crypto", "BTC")], None),
    ("Chart ETH 1d", [("crypto", "ETH")], "1d"),
    ("tolong kirim chart sol 1 jam dong", [("crypto", "SOL")], "1h"),
    ("grafik bbca", [("saham", "BBCA.JK")], None),
    ("chart saham bca", [("saham", "BBCA.JK")], None),
    ("chart bank bri mingguan", [("saham", "BBRI.JK")], "1w"),
    ("tampilkan grafik emas", [("forex", "GC=F")], None),
    ("chart eur/usd harian", [("forex", "EURUSD")], "1d"),
    ("chart nvda", [("saham", "NVDA")], None),
    ("chart ihsg", [("indeks", "^JKSE")], None),
    ("chart bitcoin hari ini", [("crypto", "BTC")], None),
    ("chart btc dan eth", [("crypto", "BTC"), ("crypto", "ETH")], None),
    ("mana chartnya?", [], None),
])
def test_perintah_chart_dikenali(teks, aset, tf):
    assert bot.classify(teks) == "chart"
    p = bot.perintah_chart(teks)
    assert (p["aset"], p["tf"]) == (aset, tf)


@pytest.mark.parametrize("teks", [
    "chart ini gimana", "analisa chart ini", "chart btc menurutmu gimana?", "cara baca chart",
    "pola chart apa yang bagus", "chart pola segitiga", "analisa btc", "chart sektor ai",
    "jelaskan grafik cpi", "chart cpi", "kenapa chart btc turun", "bandingkan chart btc dan eth",
    "grafik suku bunga", "halo", "", None,
])
def test_pertanyaan_tentang_chart_tetap_dijawab_model(teks):
    assert bot.perintah_chart(teks) is None


def test_timeframe_yang_tidak_ada_disebut_bukan_diam_diam_diganti():
    p = bot.perintah_chart("chart btc 15 menit")
    assert p["tf"] == "1h" and "15 menit belum ada" in p["catatan"]


# ---------------------------------------------------------------- support/resistance & tren

def test_area_hanya_yang_berulang_dan_tidak_bertumpuk():
    c = candle(gelombang() + [105.0] * 3)
    zona = gambar.zona_harga(c)
    assert len(zona) == 2 and all(z["uji"] >= 2 for z in zona)
    assert zona[0]["atas"] < 105 < zona[1]["bawah"]


def test_garis_tren_yang_jauh_dari_harga_tidak_digambar():
    naik = [100 + i * .3 + (3 if i % 12 < 6 else 0) for i in range(100)]
    assert gambar.garis_tren(candle(naik))
    assert gambar.garis_tren(candle(naik + [naik[-1] + i * 3 for i in range(1, 25)])) is None


# ---------------------------------------------------------------- rencana

JAWABAN = """BIAS SPOT: {bias}
Harga ${harga}
Entry   40% $97,0-99,0
        60% $93,0-95,0
Invalid $90,0 (close harian di bawah ini)
Target  $108,0 → $115,0
"""


def rencana(bias="TAHAN", harga="105,0"):
    return gambar.rencana_dari_jawaban(JAWABAN.format(bias=bias, harga=harga))


def test_rencana_dibaca_dari_jawaban():
    r = rencana()
    assert (r["bias"], r["batal"], r["target"]) == ("TAHAN", 90.0, [108.0, 115.0])
    assert r["entry"] == pytest.approx(95.6) and r["zona_entry"] == [(97.0, 99.0), (93.0, 95.0)]
    r, _ = gambar.periksa_rencana(r, candle([105.0] * 40))
    assert r["kotak"] and gambar.skenario(105.0, r, 50)[0] == [0, 105.0]
    assert gambar._masuk(r, 105.0) == "tunggu turun ke 93,00-99,00 bertahap"


def test_hindari_digambar_bersyarat_dan_jalurnya_tidak_mulai_dari_harga_kini():
    r, _ = gambar.periksa_rencana(rencana("HINDARI"), candle([105.0] * 40))
    assert r["kotak"]
    assert gambar._masuk(r, 105.0).startswith("baru masuk kalau turun")
    assert gambar.skenario(105.0, r, 50)[0][1] == pytest.approx(95.6)


def test_level_salah_urai_tidak_merusak_skala():
    r = gambar.rencana_dari_jawaban("BIAS: HINDARI\nHarga $1.0716\nInvalid $1.0595\n"
                                    "Target $1.0930 → $10930\n")
    assert r["target"] == [1.093]


def test_angka_dengan_koma_penutup_kalimat():
    # Analisa EURUSD 22 Des 2026: "Target $1.0930, imbalan 2,0%" tercatat 10930.
    p = rapor.urai_panggilan("BIAS: HINDARI\nHarga $1.0716, turun\nInvalid $1.0595.\n"
                             "Target $1.0930, imbalan 2,0%\n")
    assert (p["harga_saat_panggilan"], p["level_invalid"], p["level_target"]) == (1.0716, 1.0595, [1.093])


def test_invalid_yang_ditulis_dengan_kata():
    p = rapor.urai_panggilan("BIAS: HINDARI entry baru\nHarga $3.620,10\n"
                             "Invalid: close di bawah $3.310 (sekitar 4,1%)\nTarget: $3.723 → $3.881\n")
    assert p["level_invalid"] == 3310.0


def simpanan(hari_lalu, **ganti):
    t = datetime.now(timezone.utc) - timedelta(days=hari_lalu)
    return {"aset": "BTC", "bias": "TAHAN", "harga_saat_panggilan": 45232.0, "level_entry": 42450.0,
            "level_target": [47300.0, 50000.0], "level_invalid": 39600.0, "status": "TERBUKA",
            "tanggal_utc": t.strftime("%Y-%m-%d %H:%M"), **ganti}


def test_rencana_tersimpan_hanya_yang_terakhir_dan_masih_terbuka():
    lama = simpanan(3)
    assert gambar.rencana_tersimpan("BTC", [lama])["entry"] == 42450.0
    assert gambar.rencana_tersimpan("ETH", [lama]) is None
    assert gambar.rencana_tersimpan("BTC", [simpanan(20)]) is None
    # Yang terbaru sudah selesai: rencana sebelumnya tidak boleh hidup lagi.
    assert gambar.rencana_tersimpan("BTC", [lama, simpanan(1, status="INVALID_KENA")]) is None


@pytest.mark.parametrize("jalan, pesan", [
    ([45232, 46000, 47900, 49359], "tanpa menyentuh harga masuk"),   # BTC 22-25 Des 2026
    ([45232, 42000, 39000, 41000], "sudah batal"),
    ([45232, 42400, 48000, 50500], "selesai"),
])
def test_rencana_basi_tidak_digambar(jalan, pesan):
    r = gambar.rencana_tersimpan("BTC", [simpanan(1)])
    c = candle([45232.0] * 40 + jalan, t0=int(r["tanggal"].timestamp() * 1000) - 40 * JAM4)
    sisa, catatan = gambar.periksa_rencana(r, c)
    assert sisa is None and pesan in catatan


def test_rencana_yang_sudah_terisi_menuju_target_berikutnya():
    r = gambar.rencana_tersimpan("BTC", [simpanan(1)])
    c = candle([45232.0] * 40 + [42400.0, 48000.0], t0=int(r["tanggal"].timestamp() * 1000) - 40 * JAM4)
    r, _ = gambar.periksa_rencana(r, c)
    assert r["terisi"] and gambar._masuk(r, 48000.0) == "sudah masuk di 42.450"
    assert [y for _, y in gambar.skenario(48000.0, r, 50)] == [48000.0, 50000.0]


# ---------------------------------------------------------------- gambar

@pytest.fixture
def pasar_palsu(monkeypatch):
    def pasang(c, asli=True):
        monkeypatch.setattr(gambar, "ambil", lambda *a: (c, "Uji", asli))
    return pasang


@pytest.mark.parametrize("r, vol, asli", [
    (None, 10.0, True), ("TAHAN", 10.0, True), ("HINDARI", 0.0, True), (None, 0.0, False)])
def test_png_jadi_dan_ukurannya_tetap(pasar_palsu, r, vol, asli):
    Image = pytest.importorskip("PIL.Image")
    pasar_palsu(candle(gelombang() + [105.0] * 3, vol), asli)
    b = gambar.susun("UJI", rencana=rencana(r) if r else None)
    im = Image.open(io.BytesIO(gambar.png(b)))
    assert im.format == "PNG" and im.size == (1280, 1080)
    assert bool(b["rencana"]) == bool(r) and len(gambar.keterangan(b)) < 1024


def test_semua_huruf_di_gambar_ada_di_fontnya(pasar_palsu, monkeypatch):
    # Tampil sebagai kotak kosong: minus U+2212 di label "Batal", dan en dash di
    # "sedang di area 3.644\u20133.662" (chart emas, 25 Des 2026).
    ImageFont, ImageDraw = pytest.importorskip("PIL.ImageFont"), pytest.importorskip("PIL.ImageDraw")
    f, asli, tergambar = ImageFont.load_default(size=40), ImageDraw.ImageDraw.text, []
    kosong = bytes(f.getmask("\uffff"))
    monkeypatch.setattr(ImageDraw.ImageDraw, "text",
                        lambda self, xy, teks, *a, **k: tergambar.append(teks) or asli(self, xy, teks, *a, **k))
    for akhir in (105.0, 100.1, 109.9):           # di antara area, lalu di dalam area
        pasar_palsu(candle(gelombang() + [akhir] * 3))
        for r in (None, rencana(), rencana("HINDARI")):
            gambar.png(gambar.susun("UJI", rencana=r, nama="Emas \u2013 XAU"))
    assert any("sedang di area" in t for t in tergambar) and any("Batal" in t for t in tergambar)
    assert not [h for h in set("".join(tergambar)) - {" "} if bytes(f.getmask(h)) == kosong]


def test_label_harga_tidak_bertumpuk_dan_tetap_di_bidang():
    y = gambar._sebar([100, 105, 110, 480, 495], 60, 30, 500)
    assert all(b - a >= 60 for a, b in zip(y, y[1:])) and y[0] >= 30 and y[-1] <= 500


@pytest.mark.parametrize("bias, wajib", [
    ("TAHAN", ["Sikap: TAHAN", "tunggu turun ke", "bukan ramalan"]),
    ("HINDARI", ["Belum untuk dibeli sekarang", "baru kalau turun ke"])])
def test_keterangan_menjelaskan_maksud_rencana(pasar_palsu, bias, wajib):
    pasar_palsu(candle(gelombang() + [105.0] * 3))
    ket = gambar.keterangan(gambar.susun("UJI", rencana=rencana(bias)))
    assert all(w in ket for w in wajib)
    assert "108,00 (+13,0%)" in ket and "90,00 (-5,9%)" in ket


def test_tanpa_rencana_gambarnya_tetap_menjelaskan_posisi_harga(pasar_palsu):
    pasar_palsu(candle(gelombang() + [105.0] * 3))
    k = gambar.kondisi(gambar.susun("UJI"))
    assert "EMA 21 & 50" in k and "support terdekat" in k and "resistance terdekat" in k


# ---------------------------------------------------------------- pengiriman

TOKEN = "123456789:" + "A" * 35


def test_kirim_foto_multipart_utuh(monkeypatch):
    terima = {}

    class Balas(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=0):
        terima["url"], terima["tipe"], terima["isi"] = req.full_url, req.headers["Content-type"], req.data
        return Balas(b'{"ok": true}')
    monkeypatch.setattr(bot.urllib.request, "urlopen", urlopen)
    isi = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
    assert bot.kirim_foto(TOKEN, 42, "BTC_4h.png", isi, "Harga 5.950 → naik 📊")
    assert terima["url"].endswith("/sendPhoto")
    pesan = message_from_bytes(b"Content-Type: " + terima["tipe"].encode() + b"\r\n\r\n" + terima["isi"])
    bagian = {p.get_param("name", header="content-disposition"): p for p in pesan.get_payload()}
    assert bagian["chat_id"].get_payload() == "42"
    assert bagian["caption"].get_payload(decode=True).decode() == "Harga 5.950 → naik 📊"
    assert bagian["photo"].get_filename() == "BTC_4h.png"
    assert isi in terima["isi"]


@pytest.mark.parametrize("galat", [
    urllib.error.URLError(f"https://api.telegram.org/bot{TOKEN}/sendPhoto"),
    urllib.error.HTTPError(f"https://api.telegram.org/bot{TOKEN}/x", 400, "x", {},
                           io.BytesIO(f"bot{TOKEN} salah".encode()))])
def test_kirim_foto_gagal_tidak_membocorkan_token(monkeypatch, capsys, galat):
    monkeypatch.setattr(bot.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(galat))
    assert bot.kirim_foto(TOKEN, 1, "a.png", b"x") is False
    assert "A" * 20 not in capsys.readouterr().err


@pytest.fixture
def jalur(monkeypatch, tmp_path, pasar_palsu):
    """process() asli; model, jaringan, dan Telegram diganti pencatat."""
    pytest.importorskip("PIL")
    catat = {"foto": [], "pesan": [], "riwayat": [], "model": 0, "urutan": []}
    monkeypatch.setattr(bot, "JEJAK_PATH", str(tmp_path / "j.json"))
    monkeypatch.setattr(bot, "send_message", lambda t, c, isi: catat["urutan"].append("teks") or catat["pesan"].append(isi) or True)
    monkeypatch.setattr(bot, "kirim_foto", lambda t, c, nama, isi, ket="": catat["urutan"].append("foto")
                        or catat["foto"].append((nama, ket)) or True)
    monkeypatch.setattr(bot, "simpan_riwayat", lambda c, p, b: catat["riwayat"].append((p, b)))
    monkeypatch.setattr(bot, "_muat_riwayat", lambda: [])
    monkeypatch.setattr(gambar, "rencana_tersimpan", lambda *a: None)

    def model(*a, **k):
        catat["model"] += 1
        return None, "tidak boleh dipanggil"
    monkeypatch.setattr(bot, "run_claude", model)
    pasar_palsu(candle(gelombang() + [105.0] * 3))
    return catat


def test_perintah_chart_dari_awal_sampai_terkirim_tanpa_model(jalur):
    bot.process("", "1", "chart btc dan eth 1d")
    assert [n for n, _ in jalur["foto"]] == ["BTC_1d.png", "ETH_1d.png"]
    assert jalur["model"] == 0 and jalur["pesan"] == [] and len(jalur["riwayat"]) == 1


def test_chart_tanpa_aset_bertanya_balik(jalur):
    bot.process("", "1", "chart")
    assert jalur["foto"] == [] and "Contoh: chart btc" in jalur["pesan"][0]


def test_data_gagal_dikabarkan_bukan_diam(jalur, monkeypatch):
    monkeypatch.setattr(gambar, "ambil", lambda *a: (_ for _ in ()).throw(RuntimeError("HTTP 404")))
    bot.process("", "1", "chart zzqqxx")
    assert jalur["foto"] == [] and "tidak berhasil" in jalur["pesan"][0]
    assert jalur["riwayat"] == []


@pytest.mark.parametrize("rusak", [False, True])
def test_analisa_disusul_gambar_dan_gambar_rusak_tidak_mengganggu_teks(jalur, monkeypatch, rusak):
    monkeypatch.setattr(bot, "data_mentah_pasar", lambda *a, **k: "HARGA 105,0")
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (JAWABAN.format(bias="TAHAN", harga="105,0")
                                                            + "Penjelasan. " * 30, None))
    monkeypatch.setattr(bot, "belajar_dari", lambda *a, **k: None)
    monkeypatch.setattr(rapor, "catat", lambda *a, **k: None)
    if rusak:
        monkeypatch.setattr(gambar, "png", lambda b: 1 / 0)
    bot.process("", "1", "analisa nvda")
    assert any("Target" in p for p in jalur["pesan"])
    assert len(jalur["foto"]) == (0 if rusak else 1)
    if not rusak:
        assert jalur["foto"][0][0].startswith("NVDA") and "Sikap: TAHAN" in jalur["foto"][0][1]


# ---------------------------------------------------------------- temuan uji server 25 Des 2026

@pytest.mark.parametrize("teks, aset", [
    ("menurutmu chart btc sekarang gimana?", [("crypto", "BTC")]),
    ("bandingkan chart btc dan eth", [("crypto", "BTC"), ("crypto", "ETH")]),
    ("kenapa chart nvda turun", [("saham", "NVDA")]),
    ("grafik emas bagus gak?", [("forex", "GC=F")]),
    ("cara baca chart", []), ("btc gimana?", []), ("", []), (None, []),
    ("grafik suku bunga pengaruhnya ke btc?", []),
])
def test_pertanyaan_soal_chart_disertai_chartnya(teks, aset):
    assert bot.aset_chart_ditanya(teks) == aset


@pytest.mark.parametrize("teks, foto", [
    ("menurutmu chart nvda sekarang gimana?", 1), ("menurutmu nvda sekarang gimana?", 0)])
def test_gambar_menyusul_jawaban_obrolan_yang_menanyakan_chart(jalur, monkeypatch, teks, foto):
    monkeypatch.setattr(bot, "data_mentah_pasar", lambda *a, **k: "HARGA 105,0")
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: ("Tren masih turun. " * 30, None))
    monkeypatch.setattr(bot, "belajar_dari", lambda *a, **k: None)
    monkeypatch.setattr(rapor, "catat", lambda *a, **k: None)
    bot.process("", "1", teks)
    assert jalur["pesan"] and len(jalur["foto"]) == foto


@pytest.mark.parametrize("teks, simbol", [
    ("render gimana?", "RENDER"), ("rndr gimana?", "RENDER"), ("polygon gimana?", "POL"),
    ("matic gimana?", "POL"), ("beli rndr di 5?", "RENDER"), ("$POL gimana?", "POL")])
def test_ticker_yang_berganti_nama(teks, simbol):
    assert bot.aset_dari_pesan(teks) == ("crypto", simbol)


def test_pol_sebagai_kata_biasa_bukan_koin():
    assert bot.aset_dari_pesan("bagus pol nih botnya") == (None, None)
    assert bot.jenis_aset("matic") == ("crypto", "POL") and bot.jenis_aset("rndr")[1] == "RENDER"


# ---------------------------------------------------------------- temuan analisa BTC asli 25 Des 2026

TANPA_HARGA = """📊 PASAR
NVDA $105,0 · Dominasi 54,44% · Fear & Greed 15

BIAS SPOT: TAHAN
Entry   40% $97,0-99,0
        60% $93,0-95,0
Invalid $90,0 (close harian di bawah ini)
Target  $108,0 → $115,0
""" + "Penjelasan. " * 30


@pytest.fixture
def analisa(jalur, monkeypatch):
    jalur["rapor"] = []
    monkeypatch.setattr(bot, "data_mentah_pasar", lambda *a, **k: "DATA")
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (jalur.get("jawaban", TANPA_HARGA), None))
    monkeypatch.setattr(bot, "belajar_dari", lambda *a, **k: None)
    monkeypatch.setattr(rapor, "catat", lambda *a: jalur["rapor"].append(a))
    return jalur


def test_gambar_di_atas_penjelasan_di_bawah(analisa):
    bot.process("", "1", "analisa nvda")
    assert analisa["urutan"][-2:] == ["foto", "teks"] and "Target" in analisa["pesan"][-1]
    ket = analisa["foto"][0][1]
    assert "Sikap: TAHAN" in ket and ket.endswith("👇 Penjelasannya di bawah.")
    assert analisa["rapor"][0][1] == "NVDA" and analisa["rapor"][0][4] == 105.0


def test_rencana_tergambar_walau_harganya_tidak_ditulis_sama_sekali(analisa):
    analisa["jawaban"] = TANPA_HARGA.replace("NVDA $105,0 · ", "")
    assert rapor.urai_panggilan(analisa["jawaban"]) is None
    bot.process("", "1", "analisa nvda")
    assert "108,00" in analisa["foto"][0][1] and "90,00" in analisa["foto"][0][1]
    assert analisa["rapor"][0][4] == 105.0


def test_chart_lambat_tidak_menahan_teks(analisa, monkeypatch):
    import time
    asli = bot.siapkan_chart
    monkeypatch.setattr(bot, "CHART_TUNGGU", 0.05)
    monkeypatch.setattr(bot, "siapkan_chart", lambda *a, **k: time.sleep(0.4) or asli(*a, **k))
    bot.process("", "1", "analisa nvda")
    assert analisa["urutan"][-2:] == ["teks", "foto"] and "Target" in analisa["pesan"][-1]
    assert "di bawah." not in analisa["foto"][0][1].splitlines()[-1]


@pytest.mark.parametrize("nama", ["aset_chart_jawaban", "siapkan_chart"])
def test_kegagalan_gambar_tidak_menahan_teks(analisa, monkeypatch, nama):
    monkeypatch.setattr(bot, nama, lambda *a, **k: 1 / 0)
    bot.process("", "1", "analisa nvda")
    assert analisa["foto"] == [] and "Target" in analisa["pesan"][-1] and analisa["rapor"]


def test_foto_ditolak_telegram_teks_tetap_terkirim(analisa, monkeypatch, capsys):
    monkeypatch.setattr(bot, "kirim_foto", lambda *a: False)
    bot.process("", "1", "analisa nvda")
    assert "Target" in analisa["pesan"][-1] and "GAGAL DIKIRIM" in capsys.readouterr().err


def test_jawaban_gagal_tidak_disertai_gambar(analisa, monkeypatch):
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: (None, "gagal"))
    bot.process("", "1", "analisa nvda")
    assert analisa["foto"] == [] and analisa["pesan"]


@pytest.mark.parametrize("baris, harga", [
    ("Harga $105,0 · EMA21", 105.0), ("Harga kini: $105,0", 105.0), ("• Harga: $105,0", 105.0),
    ("📊 SOL $105,0 · 24j -2%", 105.0),
    ("BTC $49.416 · Dominasi 54%", None),        # aset lain: jangan dipakai
    ("Harga 24 jam naik\nSOL $105,0", 24.0),     # perilaku lama, tidak diubah
])
def test_harga_di_jawaban(baris, harga):
    p = rapor.urai_panggilan(baris + "\nBIAS: TAHAN\nInvalid $90,0\nTarget $108,0 → $115,0\n")
    assert (p and p["harga_saat_panggilan"]) == harga


def test_angka_kunci_menyimpan_harga_aset_bukan_level_lain():
    teks = ("Kalau harga menembus $4.688 trennya pulih.\nBIAS: HINDARI\nHarga $3.620,10\n"
            "Invalid $3.310\nTarget $3.723 → $3.881\n")
    assert "harga=3.620,10" in bot.angka_kunci(teks)
    assert "harga=4.688" not in bot.angka_kunci(teks)
    assert "harga=4.688" in bot.angka_kunci("Kalau harga menembus $4.688 trennya pulih.")


# Potongan jawaban asli "analisa btc" 26 Des 2026 (run 51818863365): tidak ada baris harga.
BTC_ASLI = """⚡ TLDR
BTC memantul +9,4% sepekan ke $49.510, tapi belum terbukti berbalik arah. Masuk di harga
sekarang belum sepadan risikonya. Tunggu pullback ke $44.300–47.700.

🧮 SKOR 61/100 (Fund 88 · Tek 47)
🎯 BIAS SPOT: TAHAN
EMA21 harian $48.712 (harga di atas 1,6%) · RSI harian 47

🧭 RENCANA SPOT (bersyarat)
Entry   40% $46.700–47.700
        35% $45.700–46.700
        25% $44.300–45.700
Invalid $42.450 (close harian di bawah ini)
Target  $51.078 → $55.922 → $58.267
R:R     1:2,3 dari rata-rata entry ~$46.300, risiko ~8,3%
"""


def test_jawaban_btc_asli_tanpa_baris_harga():
    assert rapor.urai_panggilan(BTC_ASLI) is None
    r = gambar.rencana_dari_jawaban(BTC_ASLI, 49484.0)
    assert (r["entry"], r["batal"], r["target"]) == (46300.0, 42450.0, [51078.0, 55922.0, 58267.0])
    assert "harga=49.510" in bot.angka_kunci(BTC_ASLI)


def test_audit_rasio_tetap_jalan_tanpa_baris_harga():
    data = '{"pembanding": {"harga_usd": 1576.2}, "harga_usd": 49484.0}'
    rr = bot.audit_imbalan(BTC_ASLI, data)
    assert rr["rasio_imbalan_risiko"] == pytest.approx(2.28, abs=0.01)
    assert not bot._rasio_meleset(2.3, rr) and bot._rasio_meleset(4.0, rr)
    # Data mentah tanpa harga yang sepadan: diam, bukan menebak.
    assert bot.audit_imbalan(BTC_ASLI, '{"harga_usd": 1576.2}') is None
    assert bot.audit_imbalan(BTC_ASLI) is None
