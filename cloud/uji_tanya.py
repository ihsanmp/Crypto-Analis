#!/usr/bin/env python3
"""Uji ujung-ke-ujung: jalankan process() bot SUNGGUHAN untuk satu pertanyaan, tanpa Telegram.

Dipakai workflow uji-tanya.yml — satu job per pertanyaan. Bedanya dengan pytest: data, model,
dan batas sistem operasinya asli. Run 51013460250 (22 Des 2026) lolos semua tes unit, tapi
bot bisu karena prompt melewati batas argumen Linux; hanya uji seperti ini yang melihatnya.

Yang diganti HANYA pengiriman: send_message() menampung balasan, bukan mengirim. Jejak
duplikat dialihkan ke berkas sementara. Repo publik -> log publik: nilai secret dan alamat
wallet disamarkan sebelum dicetak.

  python cloud/uji_tanya.py --daftar            # JSON untuk matrix
  python cloud/uji_tanya.py --teks "analisa btc"
  python cloud/uji_tanya.py --teks "analisa saham bca >> jadwal rilis ekonomi minggu ini"
      # sebelum ">>" hanya dicatat sebagai riwayat obrolan, tidak dijawab (tanpa jatah Claude)
Keluar 1 bila tidak ada jawaban, jawabannya pesan galat, atau process() melempar galat.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

CHAT_UJI = "9"          # bukan chat siapa pun: tidak ada riwayat pengguna yang terbawa
MIN_JAWABAN = 15        # karakter; "Halo juga!" pun lebih panjang dari ini

# Satu pertanyaan per jalur yang berbeda, bukan variasi kalimat dari jalur yang sama.
PERTANYAAN = [
    "analisa btc",
    "analisa eth",
    "analisa hype",
    "analisa nvda",
    "analisa minyak",
    "analisa eurusd",
    "penyebab btc turun hari ini",
    "bandingkan btc dan eth secara detail",
    "probabilitas btc 3 bulan ke depan",
    "jam likuiditas sekarang gimana",
    "carikan koin narasi AI yang layak dibeli",
    "jadwal rilis ekonomi minggu ini",
    "kalo ini cuma liquidation sweep gimana jadinya?",
    "apakah bull run mulai saat matahari masuk aries?",
    "apa itu funding rate",
    "halo",
    # Ditambah setelah ronde pertama: kalimat yang sebelumnya salah dibaca.
    "analisa emas",
    "nvda gimana kondisinya?",
    "beli koin pump sekarang gimana?",
    "worth masuk sol di 60?",
]

_ALAMAT = re.compile(r"0x[0-9a-fA-F]{40,64}|\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
_RAHASIA = re.compile(r"KEY|TOKEN|SECRET|CONTACT|HASH|SESSION")


def samarkan(teks):
    """Buang nilai secret dari environment dan alamat wallet."""
    for nama, nilai in os.environ.items():
        if _RAHASIA.search(nama.upper()) and len(nilai.strip()) >= 6:
            teks = teks.replace(nilai.strip(), "***")
    return _ALAMAT.sub("<alamat>", teks)


def nilai(kiriman, galat=None):
    """(lulus, alasan) dari daftar pesan yang seharusnya dikirim ke pengguna."""
    if galat:
        return False, f"process() melempar {galat}"
    if not kiriman:
        return False, "tidak ada balasan sama sekali"
    akhir = kiriman[-1].strip()
    if akhir.startswith("❌"):
        return False, "balasan terakhir adalah pesan galat"
    if len(akhir) < MIN_JAWABAN:
        return False, f"balasan terakhir hanya {len(akhir)} karakter"
    return True, "ada jawaban"


def jalankan(teks):
    import bot_oneshot as bot
    kiriman, urutan = [], []

    def tampung(token, chat_id, isi):
        kiriman.append(isi)
        urutan.append("teks")
        return True
    bot.send_message = tampung
    lampiran = []

    def tampung_foto(token, chat_id, nama, isi, keterangan=""):
        lampiran.append(keterangan)
        urutan.append("foto")
        if os.environ.get("UJI_GAMBAR"):
            os.makedirs(os.environ["UJI_GAMBAR"], exist_ok=True)
            with open(os.path.join(os.environ["UJI_GAMBAR"], nama), "wb") as f:
                f.write(isi)
        print(f"[uji] foto {nama} {len(isi) / 1024:.0f} KB | "
              + keterangan.replace("\n", " / "))
        return True
    bot.kirim_foto = tampung_foto
    bot.JEJAK_PATH = os.path.join(tempfile.mkdtemp(prefix="uji_tanya_"), "diproses.json")
    galat = None
    # Ronde 1-5 selalu tanpa riwayat, jadi bug "Masih tentang BBCA" lolos ke pengguna.
    *sebelumnya, teks = [x.strip() for x in teks.split(">>")]
    for lama in sebelumnya:
        bot.simpan_riwayat(CHAT_UJI, lama, "(giliran sebelumnya, diisi oleh uji)")
    mulai = time.time()
    try:
        bot.process("", CHAT_UJI, teks)
    except Exception as e:               # apa pun yang membuat bot bisu harus terlihat
        import traceback
        traceback.print_exc()
        galat = type(e).__name__
    print("[uji] urutan kirim: " + (" -> ".join(urutan) or "tidak ada"))
    if lampiran and not kiriman:         # perintah "chart ..." menjawab dengan gambar saja
        kiriman = [lampiran[0]]
    return kiriman, galat, time.time() - mulai


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--daftar", action="store_true", help="cetak daftar pertanyaan (JSON)")
    p.add_argument("--teks", default="", help="pertanyaan yang diuji")
    a = p.parse_args()
    if a.daftar:
        # "chart btc || chart eth 1d" = dua pertanyaan terpisah dalam satu run.
        minta = [x.strip() for x in a.teks.split("||") if x.strip()]
        print(json.dumps(minta or PERTANYAAN, ensure_ascii=False))
        return 0
    if not a.teks.strip():
        p.error("isi --teks atau --daftar")
    kiriman, galat, detik = jalankan(a.teks.strip())
    lulus, alasan = nilai(kiriman, galat)
    print("=====JAWABAN=====")
    if kiriman:
        import bot_oneshot as bot
        # Dicetak terpotong seperti di Telegram, supaya potongan yang jelek terlihat.
        pecah = getattr(bot, "pecah_pesan", lambda t: [t])
        print("\n=====POTONGAN BERIKUTNYA=====\n".join(pecah(samarkan(kiriman[-1]))))
    else:
        print("(kosong)")
    print("=====AKHIR=====")
    print(f"[uji] {'LULUS' if lulus else 'GAGAL'} | {alasan} | {len(kiriman)} pesan | "
          f"{len(kiriman[-1]) if kiriman else 0} karakter | {detik:.0f} dtk | {a.teks.strip()}")
    return 0 if lulus else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
