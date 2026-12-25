"""gambar_topik.py: kalender ekonomi, indikator makro, dan berita sebagai gambar pendamping."""
import io
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cloud"))

import bot_oneshot as bot  # noqa: E402
import gambar_topik as g  # noqa: E402
import jadwal  # noqa: E402
import kalender  # noqa: E402
import rapor  # noqa: E402

KINI = datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc)          # Selasa 22 Des 09:00 WIB


def rilis(nama, waktu, dampak="tinggi", uang="USD", **k):
    t = datetime.fromisoformat(waktu).replace(tzinfo=timezone.utc)
    return {"nama": nama, "mata_uang": uang, "waktu": t.isoformat(), "dampak": dampak,
            "konsensus": None, "sebelumnya": None, "aktual": None, "t": t.astimezone(g.WIB),
            "kelompok": g.kelompok(nama), **k}


ACARA = [rilis("CB Consumer Confidence", "2026-12-22T15:00"),
         rilis("Core PCE Price Index m/m", "2026-12-23T13:30", konsensus="0.2%"),
         rilis("CPI y/y", "2027-01-06T07:00", uang="GBP"),
         rilis("NFP (Employment Situation)", "2027-01-08T13:30"),
         rilis("CPI", "2027-01-13T13:30"),
         rilis("Keputusan FOMC", "2027-01-27T19:00")]


def hari(teks, jawaban="", ditanya=True, acara=ACARA, kini=KINI):
    return sorted(d.isoformat() for d in g.pilih_hari(teks, jawaban, acara, kini, ditanya))


# ---------------------------------------------------------------- hari yang digambar

@pytest.mark.parametrize("teks, hasil", [
    ("jadwal ekonomi hari ini", ["2026-12-22"]),
    ("kalender ekonomi besok", ["2026-12-23"]),
    ("jadwal rilis ekonomi hari rabu", ["2026-12-23"]),
    ("jadwal rilis ekonomi minggu ini", ["2026-12-22", "2026-12-23"]),
    ("kalender ekonomi 8 januari", ["2027-01-08"]),
    ("jadwal ekonomi bulan depan", ["2027-01-06", "2027-01-08", "2027-01-13", "2027-01-28"]),
    ("kapan rilis cpi?", ["2027-01-13"]),                    # bukan CPI Inggris 6 Januari
    ("kapan rilis cpi inggris?", ["2027-01-06"]),
    ("kapan rilis data inflasi?", ["2027-01-13"]),
    ("kapan fomc berikutnya?", ["2027-01-28"]),              # 02:00 WIB = tanggal 28
    ("kalender ekonomi dong", ["2026-12-22", "2026-12-23"]),
])
def test_hari_menurut_pertanyaan(teks, hasil):
    assert hari(teks) == hasil


def test_tidak_ada_rilis_berarti_tidak_ada_gambar():
    assert hari("jadwal ekonomi lusa", "Tidak ada rilis penting.") == []
    assert g.kartu_kalender("jadwal ekonomi lusa", "Tidak ada.", True, KINI, ACARA) is None


def test_hari_yang_dimaksud_jawaban_menggantikan_hari_kosong():
    assert hari("ada berita ekonomi lusa?", "Tidak ada. Yang terdekat NFP 8 Jan 2027.") == [
        "2027-01-08"]


@pytest.mark.parametrize("jawaban, hasil", [
    ("Agenda: Core PCE besok pukul 20:30 WIB", ["2026-12-23"]),
    ("Agenda: Core PCE Rabu 23 Des", ["2026-12-23"]),
    ("Core PCE (2026-12-23) jadi penentu", ["2026-12-23"]),
    ("Core PCE lebih rendah bulan lalu", []),                # tanpa tanggal
    ("Harga bertahan sejak 23 Des", []),                     # tanggal tanpa rilis
    ("Besok NFP keluar", []),                                # rilisnya bukan besok
    ("CPI 13 Jan 2027 menentukan", []),                      # lebih dari 10 hari lagi
])
def test_agenda_dari_jawaban_analisa(jawaban, hasil):
    assert hari("analisa btc", jawaban, ditanya=False) == hasil


def test_fomc_cocok_dengan_tanggal_as_maupun_wib():
    kini = datetime(2027, 1, 25, 2, 0, tzinfo=timezone.utc)
    for tulis in ("FOMC 27 Jan", "FOMC 28 Jan 02:00 WIB", "FOMC 27-28 Jan"):
        assert hari("analisa btc", tulis, False, kini=kini) == ["2027-01-28"], tulis


def test_cpi_inggris_tidak_menumpang_cpi_as():
    kini = datetime(2027, 1, 5, 2, 0, tzinfo=timezone.utc)
    jawab = "Support dari 6 Jan bertahan. CPI 13 Jan jadi penentu."
    assert hari("analisa btc", jawab, False, kini=kini) == ["2027-01-13"]


def test_rentang_tanggal_dan_pergantian_tahun():
    assert g.tanggal_disebut("rapat 30-31 Desember lalu 2 Januari", KINI) == {
        date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 2)}
    assert g.tanggal_disebut("minggu ini ramai", KINI) == set()


# ---------------------------------------------------------------- isi kalender

def test_kalender_gabungan_tanpa_rilis_kembar(monkeypatch):
    ff = {"nama": "Non-Farm Employment Change", "mata_uang": "USD", "dampak": "tinggi",
          "waktu": "2027-01-08T13:30:00+00:00", "konsensus": "50K"}
    monkeypatch.setattr(kalender, "kalender_rilis", lambda d=False: {"rilis": [] if d else [
        ff, {**ff, "nama": "Unemployment Rate"}, {**ff, "nama": "Pidato", "dampak": "rendah"},
        {**ff, "nama": "Trade Balance", "mata_uang": "EUR", "dampak": "sedang"},
        {**ff, "nama": "Rusak", "waktu": None}]})
    monkeypatch.setattr(jadwal, "rilis_resmi", lambda *a, **k: [
        {**ff, "nama": "NFP (Employment Situation)", "konsensus": None, "resmi": True},
        {**ff, "nama": "CPI", "waktu": "2027-01-13T13:30:00+00:00", "resmi": True}])
    assert [r["nama"] for r in g.acara_ekonomi(KINI)] == [
        "Non-Farm Employment Change", "Unemployment Rate", "CPI"]


def test_satu_sumber_kalender_mati_yang_lain_tetap_dipakai(monkeypatch):
    monkeypatch.setattr(kalender, "kalender_rilis", lambda d=False: 1 / 0)
    monkeypatch.setattr(jadwal, "rilis_resmi", lambda *a, **k: [
        {"nama": "CPI", "mata_uang": "USD", "dampak": "tinggi",
         "waktu": "2027-01-13T13:30:00+00:00"}])
    assert len(g.acara_ekonomi(KINI)) == 1


def _ukuran(png):
    from PIL import Image
    return Image.open(io.BytesIO(png)).size


def test_kartu_kalender_terbentuk_dan_keterangannya_lengkap():
    pytest.importorskip("PIL")
    k = g.kartu_kalender("jadwal rilis ekonomi minggu ini", "", True, KINI, ACARA)
    assert _ukuran(k["png"])[0] == g.LEBAR and k["simbol"] is None and k["harga"] is None
    assert "Rabu 23 Des 20:30 WIB Core PCE" in k["ket"]
    satu = g.kartu_kalender("jadwal ekonomi besok", "", True, KINI, ACARA)
    assert "Rabu 23 Des 2026, besok" in satu["ket"]


def test_hari_yang_ramai_dibatasi_dan_yang_penting_didahulukan():
    pytest.importorskip("PIL")
    ramai = [rilis(f"Data {i} " + "panjang " * 12, "2026-12-23T13:30", "sedang")
             for i in range(20)] + [ACARA[1]]
    k = g.kartu_kalender("jadwal ekonomi besok", "", True, KINI, ramai)
    assert "Core PCE" in k["ket"] and _ukuran(k["png"])[1] < 2400


# ---------------------------------------------------------------- jadwal cadangan

def test_pekan_depan_memakai_jadwal_resmi_bila_feed_mati(monkeypatch, capsys):
    monkeypatch.setattr(kalender, "_get", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(jadwal, "rilis_bls", lambda: {"berikutnya": [
        {"acara": "CPI", "tanggal": "2027-01-13"}, {"acara": "PPI", "tanggal": "2027-01-14"},
        {"acara": "PCE", "tanggal": "2027-01-28"}]})
    monkeypatch.setattr(jadwal, "fomc", lambda: {"berikutnya": [
        {"tanggal_keputusan": "2027-01-27"}]})
    monkeypatch.setattr(jadwal, "rilis_fred", lambda ada=(), peta=None: (
        [{"acara": "Unemployment Claims", "tanggal": "2027-01-14"}], None))
    monkeypatch.setattr(jadwal, "acara_fed", lambda: {
        "acara": [{"acara": "FOMC Meeting Minutes", "tanggal": "2027-01-13", "jam": "14:00"}],
        "libur": [{"tanggal": "2027-01-18", "nama": "MLK"}, {"tanggal": "2027-01-15",
                                                              "nama": "Uji"}]})
    r = kalender._pekan_depan_resmi(datetime(2027, 1, 6, tzinfo=timezone.utc))
    assert r["diperiksa"] == ["CPI", "PPI", "PCE", "FOMC", "Unemployment Claims",
                              "risalah FOMC"]
    assert [x["nama"] for x in r["libur"]] == ["Uji"]
    assert [x["nama"] for x in r["berikutnya"]] == ["Keputusan FOMC", "PCE"]
    r = r["rilis"]
    assert [(x["nama"], x["dampak"]) for x in r] == [
        ("CPI", "tinggi"), ("FOMC Meeting Minutes", "tinggi"), ("PPI", "tinggi"),
        ("Unemployment Claims", "sedang")]
    assert r[1]["waktu"] == "2027-01-13T19:00:00+00:00"
    assert r[0]["waktu"] == "2027-01-13T13:30:00+00:00" and r[0]["konsensus"] is None
    f = jadwal.rilis_resmi(date(2027, 1, 25), date(2027, 1, 31), lain=False)
    assert [(x["nama"], x["waktu"][11:16]) for x in f] == [("Keputusan FOMC", "19:00"),
                                                           ("PCE", "13:30")]
    monkeypatch.setattr(jadwal, "rilis_bls", lambda: 1 / 0)
    assert kalender._pekan_depan_resmi() is None


@pytest.mark.parametrize("balasan", [
    ('{"status": "REQUEST_NOT_PROCESSED", "message": ["batas harian"]}', None, False),
    ("", "HTTP 503", False), ("<html>", None, False)])
def test_bls_menolak_lalu_fred_dipakai(monkeypatch, balasan):
    import fred
    simpan = []
    monkeypatch.setattr(jadwal, "_ambil", lambda *a, **k: balasan)
    monkeypatch.setattr(jadwal, "_muat_cache", lambda: {"bls_nilai": {"t": 1}, "lain": 2})
    monkeypatch.setattr(jadwal, "_simpan_cache", simpan.append)
    monkeypatch.setattr(fred, "seri", lambda kode, mulai=None: (
        [(f"2026-{b:02d}-01", 159000.0 + b) for b in range(6, 12)], None))
    h = jadwal.nilai_terbaru()
    assert "FRED" in h["sumber"] and "tidak_tersedia" not in h
    assert "November" in str(h)
    if "NOT_PROCESSED" in balasan[0]:
        assert simpan == [{"lain": 2}]                       # penolakan tidak diingat 12 jam
    monkeypatch.setattr(fred, "seri", lambda *a, **k: (None, "HTTP 500"))
    assert "cadangan FRED" in jadwal.nilai_terbaru()["tidak_tersedia"]


# ---------------------------------------------------------------- makro

@pytest.mark.parametrize("teks, kunci", [
    ("gimana suku bunga the fed sekarang?", ["bunga"]),
    ("inflasi as dan pengangguran gimana?", ["cpi", "kerja"]),
    ("kondisi makro sekarang gimana?", ["cpi", "bunga", "kerja", "yield"]),
    ("yield us 10 tahun naik terus ya", ["yield"]),
    ("dampak suku bunga fed ke rupiah", ["bunga"]),
    ("inflasi indonesia gimana?", []), ("suku bunga bi rate naik?", []),
    ("btc bisa ke 100 ribu dolar?", []), ("yield staking eth berapa?", []),
    ("likuiditas pool token ini aman?", []), ("inflasi token sol berapa?", []),
    ("analisa btc", []), ("halo", [])])
def test_indikator_yang_digambar(teks, kunci):
    assert g.indikator_makro(teks, "") == kunci


def test_indikator_lain_dari_jawaban_menyusul_yang_ditanya():
    assert g.indikator_makro("suku bunga fed?", "PCE naik, PCE inti tinggi. CPI 3%.") == [
        "bunga", "pce"]


def test_deret_makro_diolah_dengan_benar(monkeypatch):
    import fred
    bulan = [f"{t}-{b:02d}-01" for t in (2025, 2026) for b in range(1, 13)]
    cpi = [(t, 100.0 + i) for i, t in enumerate(bulan) if t != "2025-10-01"]
    monkeypatch.setattr(fred, "seri", lambda kode, mulai=None: (cpi, None))
    d = dict(g._deret_makro("cpi"))
    assert date(2026, 10, 1) not in d                        # pembandingnya tidak pernah terbit
    assert d[date(2026, 11, 1)] == pytest.approx((122 / 110 - 1) * 100)
    nfp = dict(g._deret_makro("nfp"))
    assert date(2025, 11, 1) not in nfp and nfp[date(2025, 12, 1)] == 1.0
    monkeypatch.setattr(fred, "seri", lambda kode, mulai=None: {
        "WALCL": ([(f"2026-12-{h:02d}", 6_600_000.0) for h in (2, 9, 16, 23)], None),
        "WDTGAL": ([("2026-12-02", 800_000.0)], None),
        "RRPONTSYD": ([("2026-12-01", 5.0)], None)}[kode])
    assert g._deret_makro("likuiditas")[-1][1] == pytest.approx(5.795)
    monkeypatch.setattr(fred, "seri", lambda *a, **k: (None, "HTTP 500"))
    assert g._deret_makro("cpi") is None


def test_kartu_makro_memakai_angka_seperti_rilis_resmi():
    pytest.importorskip("PIL")
    awal = date(2024, 12, 1)
    d = [(awal + timedelta(days=30 * i), 3.0 + i * .031) for i in range(24)]
    k = g.kartu_makro("inflasi as?", "", ambil=lambda kunci: d)
    assert "Inflasi konsumen (CPI): 3,7%" in k["ket"] and k["png"][:4] == b"\x89PNG"
    n = g.kartu_makro("nfp?", "", ambil=lambda kunci: [(t, -6.0) for t, _ in d])
    assert "-6 ribu" in n["ket"] and "tidak berubah" in n["ket"]
    assert g.kartu_makro("inflasi as?", "", ambil=lambda kunci: None) is None


# ---------------------------------------------------------------- berita

JAWAB_IRAN = "Iran dan Israel masih tegang. Selat Hormuz rawan, pasokan minyak terganggu, blokade."


def berita(judul, media="Reuters", jam=5):
    return {"judul": judul, "media": media, "waktu": KINI - timedelta(hours=jam)}


def test_berita_disaring_media_relevansi_umur_dan_kembar():
    daftar = [berita("Iran ancam blokade Selat Hormuz"),
              berita("Iran ancam blokade penuh Selat Hormuz", "CNBC Indonesia", 6),
              berita("Israel gelar rapat soal pasokan minyak Iran", "Kompas.com", 20),
              berita("Iran blokade Hormuz menurut blog", "BlogAcak"),
              berita("Cek Fakta: Iran blokade Hormuz", "Tempo.co"),
              berita("Israel juara basket", "detiksport"),
              berita("5 Jenderal Paling Berpengaruh di Perang Iran Israel", "CNBC Indonesia"),
              berita("Peristiwa Besar 2026: Iran, Israel, Hormuz", "CNBC Indonesia"),
              berita("Iran blokade Hormuz tahun lalu", "Reuters", 24 * 30)]
    assert [b["media"] for b in g.pilih_berita(daftar, JAWAB_IRAN, KINI)] == [
        "Reuters", "Kompas.com"]


def test_kartu_berita_butuh_dua_berita():
    pytest.importorskip("PIL")
    dua = [berita("Iran ancam blokade Selat Hormuz"),
           berita("Israel gelar rapat soal pasokan minyak Iran", "Kompas.com", 20)]
    gerak = [("Minyak Brent", 1.3), ("Emas", -2.4)]
    k = g.kartu_berita("dampak perang iran israel?", JAWAB_IRAN, "", KINI, dua, gerak)
    assert "Iran dan Israel" in k["ket"] and "Emas -2,4%" in k["ket"]
    assert g.kartu_berita("perang iran?", JAWAB_IRAN, "", KINI, dua[:1], gerak) is None
    assert g.kartu_berita("perang iran?", JAWAB_IRAN, "", KINI, dua, [])       # harga mati


def test_kata_cari_tidak_memuat_isi_pesan():
    pesan = "nama saya Budi rekening 12345, gimana dampak perang iran?"
    assert g.topik_berita(pesan, "") == ["Iran"]
    assert g.topik_berita("dampak perang iran israel ke harga emas", "") == ["Iran", "harga emas"]
    assert g.topik_berita("perang iran israel", "") == ["Iran", "Israel"]
    assert g.topik_berita("btc dan eth hari ini", "") == ["Bitcoin", "Ethereum"]
    assert g.topik_berita("berita nvda hari ini", "Ekspor ke China, China lagi", "NVDA") == ["NVDA"]


@pytest.mark.parametrize("teks, ya", [
    ("kenapa btc turun hari ini?", True), ("berita kripto hari ini", True),
    ("dampak perang iran ke emas", True), ("tarif trump ke china gimana", True),
    ("analisa btc", False), ("perang harga ev", False), ("kenapa tunggu?", False)])
def test_pertanyaan_soal_peristiwa(teks, ya):
    assert g.soal_berita(teks) is ya


# ---------------------------------------------------------------- pilihan & urutan kirim

def nama(teks, jawaban="", aset=None, kind="chat"):
    return [n for n, _ in bot.pilih_gambar(kind, teks, jawaban, aset, "crypto" if aset else None)]


def test_urutan_gambar_menurut_yang_dibahas(monkeypatch):
    monkeypatch.setattr(bot, "aset_chart_jawaban",
                        lambda kind, t, b, aset, j: [(j, aset)] if aset else [])
    agenda = "Agenda: CPI 13 Jan 2027."
    assert nama("jadwal ekonomi hari ini", agenda) == ["kalender"]
    assert nama("kapan rilis cpi?", agenda) == ["kalender"]
    assert nama("berita ekonomi hari ini") == ["kalender"]
    assert nama("berita makro hari ini") == ["kalender", "makro"]
    assert nama("analisa btc", agenda, "BTC", "analisa") == ["BTC", "agenda"]
    assert nama("analisa btc", "Harga naik.", "BTC", "analisa") == ["BTC"]
    assert nama("dampak perang iran ke btc", agenda, "BTC") == ["berita", "BTC", "agenda"]
    assert nama("dampak perang iran ke suku bunga fed", agenda, "BTC") == ["berita", "makro", "BTC"]
    assert nama("apa itu cpi?", agenda) == []
    assert nama("kapan laporan laba bbca?", "Laporan keuangan 20 Jan") == []
    assert nama("halo", "Halo juga!") == []


def test_gagal_memilih_topik_tidak_menghilangkan_chart(monkeypatch):
    monkeypatch.setattr(bot, "aset_chart_jawaban", lambda *a: [("crypto", "BTC")])
    monkeypatch.setattr(g, "pilih", lambda *a: 1 / 0)
    assert nama("analisa btc", "", "BTC") == ["BTC"]


def _slot(monkeypatch, isi):
    """isi: [(nama, jeda, hasil?)] -> urutan kirim [(berkas, penunjuk arah?)]."""
    urutan = []

    def buat(n, jeda, ada):
        def f():
            time.sleep(jeda)
            return {"simbol": None, "berkas": n, "png": b"x", "ket": n, "harga": None} if ada else None
        return f
    monkeypatch.setattr(bot, "pilih_gambar", lambda *a: [(n, buat(n, j, a_)) for n, j, a_ in isi])
    monkeypatch.setattr(bot, "kirim_chart",
                        lambda t, c, x: urutan.append((x["berkas"], "di bawah" in x["ket"])))
    return bot.gambar_di_latar("chat", "", "", None, None), urutan


def test_urutan_tetap_walau_yang_pertama_paling_lambat(monkeypatch):
    slot, urutan = _slot(monkeypatch, [("a", .2, True), ("kosong", 0, False), ("b", 0, True)])
    bot.kirim_gambar("", "1", slot, 5, True)
    assert urutan == [("a", False), ("b", True)]             # penunjuk hanya di gambar terakhir
    bot.kirim_gambar("", "1", slot, 5, False)
    assert len(urutan) == 2                                  # tidak dikirim dua kali


def test_yang_terlambat_menyusul_sesudah_teks(monkeypatch):
    slot, urutan = _slot(monkeypatch, [("cepat", 0, True), ("lambat", .5, True)])
    bot.kirim_gambar("", "1", slot, .1, True)
    assert urutan == [("cepat", True)]
    bot.kirim_gambar("", "1", slot, 5, False)
    assert urutan == [("cepat", True), ("lambat", False)]


def test_kalender_tampil_di_atas_jawabannya(monkeypatch, tmp_path):
    urutan = []
    monkeypatch.setattr(bot, "JEJAK_PATH", str(tmp_path / "j.json"))
    monkeypatch.setattr(bot, "simpan_riwayat", lambda *a: None)
    monkeypatch.setattr(bot, "_muat_riwayat", lambda: [])
    monkeypatch.setattr(bot, "send_message", lambda t, c, b: urutan.append(("teks", b)) or True)
    monkeypatch.setattr(bot, "kirim_foto", lambda t, c, n, p, k="": urutan.append((n, k)) or True)
    monkeypatch.setattr(bot, "data_kalender", lambda t: "### KALENDER")
    monkeypatch.setattr(bot, "run_claude", lambda *a, **k: ("Besok ada Core PCE. " * 20, None))
    monkeypatch.setattr(bot, "belajar_dari", lambda *a, **k: None)
    monkeypatch.setattr(rapor, "catat", lambda *a, **k: None)
    monkeypatch.setattr(g, "kartu_kalender", lambda *a: {
        "simbol": None, "berkas": "kalender.png", "png": b"x", "ket": "📅", "harga": None})
    bot.process("", "1", "jadwal ekonomi besok")
    nyata = [x for x in urutan if x[0] == "kalender.png" or "Core PCE" in x[1]]
    assert [x[0] for x in nyata] == ["kalender.png", "teks"]
    assert nyata[0][1].endswith("👇 Penjelasannya di bawah.")


def test_kalender_cadangan_menyebut_yang_diperiksa(monkeypatch, capsys):
    """Run 51824194809: bot menulis CPI/NFP/FOMC "belum ada jadwalnya", padahal sudah dicek."""
    monkeypatch.setattr(kalender, "ambil", lambda *a, **k: (None, False, None, "HTTP 404"))
    cpi = {"nama": "CPI", "mata_uang": "USD", "dampak": "tinggi", "konsensus": None,
           "sebelumnya": None, "aktual": None, "waktu": "2099-01-13T13:30:00+00:00"}
    monkeypatch.setattr(kalender, "_pekan_depan_resmi", lambda kini=None: {
        "rilis": [], "diperiksa": ["NFP", "CPI", "FOMC"], "berikutnya": [cpi],
        "libur": [{"tanggal": "2027-01-01", "nama": "New Year's Day"}]})
    monkeypatch.setattr(sys, "argv", ["kalender.py", "--baris", "--pekan-depan"])
    kalender.main()
    keluar = capsys.readouterr().out
    assert keluar.startswith("Pekan depan: Senin ") and "Libur bank AS: Jumat 1 Jan" in keluar
    assert "NFP, CPI, FOMC" in keluar and "memang TIDAK rilis pekan depan" in keluar
    assert "sesudah pekan itu:\n- Selasa 13 Jan 20:30 WIB · USD · CPI" in keluar
    kaki = bot.jejak_sumber("### KALENDER RILIS EKONOMI (kalender.py)\n" + keluar)
    assert "bls.gov/schedule" in kaki and "federalreserve.gov/newsevents" in kaki and "forexfactory" not in kaki


def test_kalender_fed_diringkas_sebelum_disimpan(monkeypatch, tmp_path):
    import json
    acara = [
        {"title": "FOMC Minutes", "type": "FOMC", "month": "2099-12", "days": "30",
         "time": "2:00 p.m."},
        {"title": "FOMC Minutes", "type": "FOMC", "month": "2020-01", "days": "3",
         "time": "2:00 p.m."},
        {"title": "Speech - Chair A. Contoh", "type": "Speeches", "month": "2099-12",
         "days": "1, 2", "time": "12:30 p.m."},
        {"title": "Speech - Vice Chair B. Contoh", "type": "Speeches", "month": "2099-12",
         "days": "1", "time": "9:00 a.m."},
        {"title": "Holiday - New Year&#39;s Day", "type": "Other", "month": "2099-01",
         "days": "1"},
        {"title": "H.15 - Selected Interest Rates", "type": "Stat", "month": "2099-12",
         "days": "1", "time": "4:15 p.m."}, {"title": None}]
    isi = ("\ufeff" + json.dumps({"events": acara})).encode()
    monkeypatch.setattr(jadwal, "CACHE_PATH", str(tmp_path / "c.json"))
    monkeypatch.setattr(jadwal.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(isi))
    assert jadwal.acara_fed() == {"acara": [
        {"acara": "FOMC Meeting Minutes", "tanggal": "2099-12-30", "jam": "14:00"},
        {"acara": "Pidato Ketua The Fed", "tanggal": "2099-12-01", "jam": "12:30"},
        {"acara": "Pidato Ketua The Fed", "tanggal": "2099-12-02", "jam": "12:30"}],
        "libur": [{"tanggal": "2099-01-01", "nama": "New Year's Day"}]}
    assert "H.15" not in (tmp_path / "c.json").read_text(encoding="utf-8")
    # Halaman berubah bentuk: gagal dengan tenang, bukan menjatuhkan seluruh kalender.
    monkeypatch.setattr(jadwal, "CACHE_PATH", str(tmp_path / "d.json"))
    monkeypatch.setattr(jadwal.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"<html>"))
    assert jadwal.acara_fed() is None


def test_pekan_depan_senin_sampai_minggu_menurut_wib():
    f = kalender.rentang_pekan_depan
    assert f(datetime(2026, 12, 25, 18, 9, tzinfo=timezone.utc)) == (
        "Pekan depan: Senin 28 Des 2026 sampai Minggu 3 Jan 2027.")
    # Minggu 17:30 UTC sudah Senin di WIB, jadi "pekan depan" ikut bergeser.
    assert "Senin 4 Jan 2027" in f(datetime(2026, 12, 27, 17, 30, tzinfo=timezone.utc))


def test_pidato_ketua_the_fed_tidak_kembar_dengan_forex_factory():
    assert g.kelompok("Fed Chairman Warsh Speaks") == g.kelompok("Pidato Ketua The Fed") == "ketua"
    assert g.kelompok("FOMC Minutes") == g.kelompok("FOMC Meeting Minutes") == "risalah"
