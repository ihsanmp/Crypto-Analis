"""Alat uji ujung-ke-ujung tidak boleh meluluskan bot yang bisu, atau membocorkan rahasia."""
import json
import os
import sys

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "cloud"))
import bot_oneshot as bot  # noqa: E402
import uji_tanya as u  # noqa: E402


def test_nilai_menolak_bot_bisu_dan_pesan_galat():
    assert u.nilai(["jawaban yang cukup panjang untuk pengguna"])[0]
    for kiriman, galat in (([], None), (["❌ Claude gagal (exit 1)."], None), (["ok"], None),
                           (["⏳ sebentar ya, aku kumpulkan datanya"], "OSError"),
                           (["⏳ aku kumpulkan data dulu", "❌ Selesai tapi kosong."], None)):
        assert not u.nilai(kiriman, galat)[0], (kiriman, galat)


def test_samarkan_secret_dan_alamat(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "rahasia12345")
    monkeypatch.setenv("SEC_CONTACT", "orang@contoh.test")
    evm, sol = "0x" + "aB" * 20, "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    keluar = u.samarkan(f"kunci rahasia12345 orang@contoh.test {evm} {sol} BTC $97.000")
    for bocor in ("rahasia12345", "orang@contoh.test", evm, sol):
        assert bocor not in keluar
    assert "BTC $97.000" in keluar


def test_jalankan_tidak_menyentuh_telegram(monkeypatch):
    asli_kirim, asli_jejak = bot.send_message, bot.JEJAK_PATH
    monkeypatch.setattr(bot, "send_message", asli_kirim)
    monkeypatch.setattr(bot, "JEJAK_PATH", asli_jejak)

    def palsu(token, chat, teks, *a, **k):
        assert token == "" and chat == u.CHAT_UJI
        bot.send_message(token, chat, "jawaban untuk " + teks)
    monkeypatch.setattr(bot, "process", palsu)
    kiriman, galat, _ = u.jalankan("analisa btc")
    assert kiriman == ["jawaban untuk analisa btc"] and galat is None
    assert bot.JEJAK_PATH != asli_jejak

    def meledak(*a, **k):
        raise OSError(7, "Argument list too long")
    monkeypatch.setattr(bot, "process", meledak)
    assert u.jalankan("analisa btc")[1] == "OSError"


def test_workflow_tanpa_token_telegram_dan_tanpa_commit():
    isi = open(os.path.join(AKAR, ".github", "workflows", "uji-tanya.yml"),
               encoding="utf-8").read()
    assert "secrets.TELEGRAM" not in isi and "git push" not in isi
    assert "contents: read" in isi
    # Masukan bebas tidak boleh disisipkan langsung ke skrip shell.
    for baris in isi.splitlines():
        if "run:" in baris or baris.strip().startswith("python"):
            assert "inputs.teks" not in baris and "matrix.tanya" not in baris, baris


def test_daftar_untuk_matrix(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["uji_tanya.py", "--daftar"])
    assert u.main() == 0
    daftar = json.loads(capsys.readouterr().out)
    assert len(daftar) == len(set(daftar)) >= 12
    monkeypatch.setattr(sys, "argv", ["uji_tanya.py", "--daftar", "--teks", "analisa sol"])
    u.main()
    assert json.loads(capsys.readouterr().out) == ["analisa sol"]


def test_riwayat_uji_ditulis_sebelum_pertanyaan(monkeypatch):
    """">>" mengisi giliran sebelumnya tanpa menjawabnya (tidak memakai jatah Claude)."""
    urutan = []
    monkeypatch.setattr(bot, "send_message", bot.send_message)
    monkeypatch.setattr(bot, "JEJAK_PATH", bot.JEJAK_PATH)
    monkeypatch.setattr(bot, "simpan_riwayat", lambda c, p, b: urutan.append(("lama", c, p)))
    monkeypatch.setattr(bot, "process", lambda tok, c, teks: urutan.append(("tanya", c, teks)))
    u.jalankan("analisa saham bca >> jadwal rilis ekonomi minggu ini")
    assert urutan == [("lama", u.CHAT_UJI, "analisa saham bca"),
                      ("tanya", u.CHAT_UJI, "jadwal rilis ekonomi minggu ini")]
