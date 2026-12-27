"""Versi one-shot dari bot (untuk GitHub Actions / cron).

Sekali jalan: ambil pesan Telegram yang tertunda, proses, balas, lalu keluar.

Mode berdasarkan isi pesan:
  - "analisa" / "analisa <koin>"  -> analisa lengkap terstruktur (metodologi skor penuh)
  - permintaan narasi/sektor       -> screening narasi
  - FOTO (dengan/atau caption)     -> mode ANALIS VISUAL: baca gambar, cari kaitan koin/
                                      project, gali info, beri rekomendasi tindakan
  - pesan bebas lain               -> mode NGOBROL (jawaban santai, tetap berbasis data)
  - "/start" / "/help"             -> teks bantuan (tanpa memanggil Claude, hemat)

Catatan: tiap pesan diproses INDEPENDEN — tidak ada memori percakapan antar pesan
(GitHub Actions stateless). Pertanyaan lanjutan sebaiknya menyebut ulang koinnya.

Konfigurasi lewat environment variable (di-set dari GitHub Secrets):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
  COINMARKETCAP_API_KEY, CLAUDE_CODE_OAUTH_TOKEN
"""

import hashlib
import concurrent.futures
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Claude dijalankan dari root repo supaya path "cloud/indicators.py" di prompt valid
REPO_ROOT = os.path.dirname(BASE_DIR)
ANALISA_PROMPT = os.path.join(BASE_DIR, "prompts", "analisa.md")
# Instruksi cara memanggil script/MCP. HANYA untuk tahap yang punya tool (mode SCAN);
# tahap sintesis dijalankan with_tools=False sehingga isinya mustahil dipakai di sana.
SUMBER_PROMPT = os.path.join(BASE_DIR, "prompts", "analisa_sumber.md")
CHAT_PROMPT = os.path.join(BASE_DIR, "prompts", "chat.md")
NARASI_PROMPT = os.path.join(BASE_DIR, "prompts", "narasi.md")
PASAR_PROMPT = os.path.join(BASE_DIR, "prompts", "analisa_pasar.md")
PERAN_DIR = os.path.join(BASE_DIR, "prompts", "peran")
FOTO_PROMPT = os.path.join(BASE_DIR, "prompts", "foto.md")
PDF_PROMPT = os.path.join(BASE_DIR, "prompts", "pdf.md")
MCP_CONFIG = os.path.join(BASE_DIR, ".mcp.cloud.json")

# Set tool DIPISAH menurut tahap, bukan satu daftar untuk semua.
#
# ALASANNYA: claude dijalankan dengan --dangerously-skip-permissions (perlu, karena runner
# tanpa TTY). Kalau Bash dan WebFetch aktif BERSAMAAN, isi halaman web sembarang — yang
# dibaca saat mencari katalis — masuk ke konteks model yang punya akses shell. Halaman
# berbahaya bisa menyisipkan instruksi di situ. Repo ini sudah memindai server MCP pihak
# ketiga lewat mcp-security-scan.yml dengan alasan yang persis sama; jalur WebFetch yang
# belum dijaga.
#
# Pemisahan ini jadi murah setelah data dikumpulkan oleh KODE: tahap yang membaca web tidak
# lagi butuh menjalankan script.
# CoinGlass dicabut 20 Sep 2026: API-nya berbayar, jadi alatnya selalu gagal dan model
# hanya membuang giliran memanggilnya. Funding/OI/likuidasi ditarik derivatif.py &
# coinalyze.py lewat kode.
# TradingView MCP dicabut 3 Des 2026: paket tradingview-mcp-server hilang dari PyPI (404),
# pemasangannya gagal dan run 47046209790 berhenti TANPA membalas user. Teknikal sudah
# dihitung kode (indicators.py / market.py); MCP itu hanya cross-check.
_MCP_PASAR = ["mcp__blockscout__*", "mcp__coinmarketcap__*"]

TOOLS_WEB = ",".join(_MCP_PASAR + ["WebSearch", "WebFetch"])   # baca web, TANPA shell
TOOLS_SKRIP = ",".join(_MCP_PASAR + ["Bash"])                  # jalankan script, tanpa web
TOOLS_VISION = TOOLS_WEB + ",Read"                             # mode foto butuh Read
TOOLS_LONGGAR = TOOLS_WEB + ",Bash"                            # cadangan & screening narasi
# Tanpa MCP sama sekali: dipakai untuk obrolan murni, supaya server MCP tidak perlu
# dipasang maupun dinyalakan. run_claude() ikut membuang --mcp-config sendiri.
TOOLS_SOSIAL = "WebSearch,WebFetch"
# Tahap 1 (pencari berita): promptnya hanya meminta WebSearch — angkanya sudah dikumpulkan
# kode. Run 36706028898: MCP dinyalakan tapi tidak dipakai, dan satu putaran habis untuk
# ToolSearch. Tanpa MCP: tidak ada server yang ditunggu menyala, tidak ada putaran itu.
TOOLS_BERITA = TOOLS_SOSIAL

# Nama lama dipertahankan supaya pemanggil yang belum diubah tetap berjalan.
ALLOWED_TOOLS = TOOLS_LONGGAR
ALLOWED_TOOLS_VISION = TOOLS_VISION

# Maksimal pekerjaan per run. Job GitHub Actions dibatasi 30 menit; satu analisa bisa
# 15 menit -> lebih dari 2 berisiko job dibunuh di tengah jalan dan pesan hilang.
MAX_JOBS_PER_RUN = 2

# --- Penjenjangan model (model tiering) ---------------------------------------
# Analisa KOIN dipecah 2 tahap: model MURAH/CEPAT mengumpulkan data (jalankan
# script + MCP + web — bagian terberat & terbanyak round-trip), model PINTAR
# menafsirkan & menyusun laporan dari data itu. Hemat kuota + lebih cepat.
# Penjenjangan model dipilih dari BEBAN PENALARAN tiap tahap, bukan satu model untuk semua.
# Tahap yang mekanis (menjalankan script lalu menempel JSON) tidak bertambah baik dengan
# model mahal; tahap yang menimbang bukti dan menegakkan aturan kalibrasi jelas bertambah baik.
MODEL_GATHER = os.environ.get("MODEL_GATHER", "claude-haiku-4-5")   # mekanis: ambil & tempel
MODEL_SYNTH = os.environ.get("MODEL_SYNTH", "claude-opus-5-6")       # analis: empat peran sekaligus
MODEL_NARASI = os.environ.get("MODEL_NARASI", "claude-sonnet-5")    # screening: banyak putaran
MODEL_RINGAN = os.environ.get("MODEL_RINGAN", "claude-sonnet-5")    # sapaan & pertanyaan konsep
NL = "\n"

HELP_TEXT = (
    "🤖 Halo! Aku bot riset PASAR (crypto/saham/forex) & PERKEMBANGAN AI.\n"
    "Cara pakai aku:\n\n"
    "1) ANALISA LENGKAP (terstruktur, berskor):\n"
    "   • ketik: analisa <koin>   (contoh: analisa sol)\n"
    "   • ketik: analisa          -> aku scan pasar & pilih beberapa koin menarik\n\n"
    "2) ANALISA SAHAM & FOREX:\n"
    "   • analisa saham nvda   (saham luar negeri: NVDA, AAPL, MSFT)\n"
    "   • analisa gold / analisa xauusd / analisa eurusd\n"
    "   • sebut 'saham' di depan supaya tidak tertukar dengan koin\n\n"
    "3) CARI KOIN LEWAT NARASI/SEKTOR:\n"
    "   • carikan koin dengan narasi privacy yang menarik\n"
    "     (ganti privacy dengan: AI, RWA, DePIN, gaming, meme, DeFi, L2, storage, dll)\n"
    "   • carikan koin narasi yang menarik   -> aku cari sendiri narasi yang lagi jalan\n"
    "   • narasi apa yang lagi jalan?\n\n"
    "4) TOKEN YANG BARU DILUNCURKAN (BSC / Base / Solana / Robinhood):\n"
    "   • ketik: token baru   (default BSC)\n"
    "   • atau sebut chain-nya: token baru base · token baru solana\n"
    "     · token baru robinhood  (datanya paling tipis di sini — kartunya\n"
    "       menyebutkan sendiri apa yang TIDAK bisa diperiksa)\n"
    "   • aku ambil pool yang baru dibuat, lalu periksa kontraknya satu per satu:\n"
    "     EVM: honeypot, pajak beli/jual, kepemilikan, mintable, likuiditas\n"
    "     terkunci atau tidak, konsentrasi pemegang\n"
    "     Solana: mint & freeze authority, transfer hook, biaya transfer\n"
    "   • aku TIDAK memberi skor keamanan — yang kutulis temuan berangka apa adanya.\n"
    "     Tidak ada temuan BUKAN berarti aman: token baru = risiko tertinggi\n\n"
    "5) NGOBROL SANTAI:\n"
    "   • tanya bebas, misal: bagaimana pendapatmu tentang bitcoin?\n"
    "   • atau: prospek eth jangka menengah gimana?\n\n"
    "6) KIRIM FOTO/SCREENSHOT:\n"
    "   • kirim gambar (chart, data, pengumuman) + caption pertanyaanmu\n"
    "   • aku baca isinya, cari kaitannya dengan koin/project, dan kasih rekomendasi\n"
    "   • caption boleh pendek atau kosong — aku tetap coba pahami\n\n"
    "7) CARI ALAMAT DOMPET (dari potongan yang kamu ingat):\n"
    "   • ketik: cari wallet f977   (potongan hex, di mana pun letaknya)\n"
    "   • atau lewat nama: cari alamat binance\n"
    "   • bentuk singkat dari explorer juga bisa: cari wallet 0xda...09d9\n"
    "   • kalau ingat tokennya: cari wallet 0xda...09d9 di LEVERA\n"
    "     (aku sisir daftar trader token itu — cara inilah yang berhasil\n"
    "      ketika yang terlihat cuma beberapa karakter)\n"
    "   • sebut chain-nya untuk mempersempit: ... di LEVERA robinhood\n"
    "     (robinhood · bsc · base · solana · ethereum)\n"
    "   • semua yang mirip kutampilkan, biar kamu yang pilih\n"
    "   • yang kucari cuma alamat yang SUDAH DIKENAL (29 rb label + indeks\n"
    "     explorer). Dompet pribadi tanpa label tidak akan muncul — itu normal\n\n"
    "8) CEK DOMPET / HOLDER (multi-chain: ETH, BSC, Base, Arbitrum, Solana, dll):\n"
    "   • tempel alamat dompet + tanya, misal: dompet ini isinya apa 0x...\n"
    "   • atau: siapa holder terbesar sol / konsentrasi holder cake di bsc\n\n"
    "9) PERKEMBANGAN AI:\n"
    "   • tanya: perkembangan ai terbaru apa? / rilis model ai terbaru\n"
    "   • aku tarik dari RSS resmi OpenAI, DeepMind, Hugging Face, TechCrunch, dll\n\n"
    "10) CHART BERGAMBAR (cepat, tidak memakai jatah Claude):\n"
    "   • ketik: chart btc · chart eth 1d · chart saham bca · chart emas 4 jam\n"
    "   • timeframe: 1 jam, 4 jam, harian, mingguan\n"
    "   • sudah digambari: support/resistance, garis tren, dan rencana analisa terakhir\n"
    "     (masuk, target, batal) selama rencananya masih berlaku\n"
    "   • setiap analisa dibuka dengan gambar chart-nya\n\n"
    "Analisa & screening narasi makan waktu beberapa menit. Ngobrol biasanya lebih cepat.\n"
    "📌 Fokusku SPOT saja — tidak memberi saran short/leverage/futures.\n"
    "⚠️ Semua output riset berbasis data, bukan saran keuangan."
)


def tg_api(token, method, params=None, timeout=60):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(url, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        print(f"[telegram] HTTP {e.code} di {method}: {e.read().decode(errors='replace')}", file=sys.stderr)
    except Exception as e:
        print(f"[telegram] error di {method}: {e}", file=sys.stderr)
    return None


# Pola rahasia yang TIDAK BOLEH ikut terkirim ke Telegram. Pesan error kadang membawa
# potongan konfigurasi, dan repo ini publik — chat ID pun sengaja di-hash, jadi
# membocorkan token lewat pesan gagal akan membatalkan kehati-hatian itu.
_RAHASIA_RE = re.compile(
    r"(?i)(bot[0-9]{6,}:[A-Za-z0-9_-]{20,}"          # token bot Telegram
    r"|gh[pousr]_[A-Za-z0-9]{20,}"                   # token GitHub
    r"|sk-[A-Za-z0-9_-]{20,}"                        # kunci bergaya sk-
    r"|[A-Za-z0-9_-]{32,}\.[A-Za-z0-9_-]{16,})")    # token bertitik


def tanpa_rahasia(teks):
    """Ganti apa pun yang menyerupai token dengan penanda, sebelum dikirim ke user."""
    return _RAHASIA_RE.sub("[dirahasiakan]", teks or "")


BATAS_PESAN = 3900       # Telegram menolak di atas 4.096


def pecah_pesan(teks, batas=BATAS_PESAN):
    """Potong di antara bagian, baris, atau kata; tengah kata hanya kalau terpaksa.

    Sampai 22 Des 2026 dipotong persis di karakter ke-3.900: analisa BTC pecah di "Momentum:
    Stoch" | "harian 68", dan tautan sumber BBCA putus di tengah alamat.
    """
    potongan = []
    while len(teks) > batas:
        i = next((p for p in (teks.rfind(s, 0, batas) for s in ("\n\n", "\n", " "))
                  if p > batas // 2), batas)
        potongan.append(teks[:i].rstrip())
        teks = teks[i:].lstrip("\n") if i < batas else teks[i:]
    return potongan + ([teks] if teks.strip() else [])


def send_message(token, chat_id, text):
    """Kirim pesan (dipecah kalau melebihi batas Telegram). Return True kalau SEMUA
    potongan benar-benar terkirim — pemanggil wajib memeriksa hasilnya, jangan
    menganggap pengiriman pasti berhasil."""
    # Disaring SEBELUM dipecah. Menyaring tiap potongan secara terpisah membuat token
    # yang kebetulan terbelah di batas 3.900 karakter lolos — kedua belahannya tampak
    # seperti teks biasa dan tidak cocok pola apa pun, padahal begitu digabung kembali
    # di layar user token itu utuh.
    text = tanpa_rahasia(text or "")
    # Teks kosong TIDAK BOLEH dilaporkan berhasil. Perulangan di bawah tidak berjalan
    # sama sekali untuk teks kosong, sehingga fungsi ini dulu mengembalikan True padahal
    # tak satu pun pesan dikirim — persis kebalikan dari janji docstring, dan pemanggil
    # lalu mencatat "TERKIRIM" ke log. Telegram juga menolak pesan berisi spasi saja.
    if not text.strip():
        print("[kirim] teks kosong — tidak ada yang dikirim", file=sys.stderr)
        return False
    terkirim = True
    for potong in pecah_pesan(text):
        resp = tg_api(token, "sendMessage", {"chat_id": chat_id, "text": potong})
        if not resp or not resp.get("ok"):
            terkirim = False
        time.sleep(0.4)
    return terkirim


def kirim_foto(token, chat_id, nama, isi, keterangan=""):
    """Kirim PNG lewat multipart. True kalau Telegram menerimanya.

    URL-nya memuat token bot, jadi yang dicetak hanya JENIS galatnya, bukan isinya.
    """
    batas = "----" + hashlib.sha256(isi).hexdigest()[:32]
    teks = {"chat_id": str(chat_id), "caption": tanpa_rahasia(keterangan)[:1024]}
    badan = b"".join(
        f'--{batas}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, v in teks.items())
    badan += (f'--{batas}\r\nContent-Disposition: form-data; name="photo"; '
              f'filename="{nama}"\r\nContent-Type: image/png\r\n\r\n').encode()
    badan += isi + f"\r\n--{batas}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto", data=badan,
        headers={"Content-Type": f"multipart/form-data; boundary={batas}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return bool(json.loads(resp.read().decode()).get("ok"))
    except urllib.error.HTTPError as e:
        print(f"[telegram] HTTP {e.code} di sendPhoto: "
              f"{tanpa_rahasia(e.read().decode(errors='replace'))[:200]}", file=sys.stderr)
    except Exception as e:
        print(f"[telegram] {type(e).__name__} di sendPhoto", file=sys.stderr)
    return False


# --- Perintah chart: digambar kode, tanpa model dan tanpa jatah Claude -------
_KATA_CHART = re.compile(r"\b(?:chart|grafik|candle(?:stick)?s?|tradingview)(?:nya)?\b")
_TF_CHART = (("1w", r"1\s*w|w1|1\s*minggu|mingguan|weekly"), ("4h", r"4\s*h|h4|4\s*jam"),
             ("1h", r"1\s*h|h1|1\s*jam|per\s*jam|hourly"), ("1d", r"1\s*d|d1|1\s*hari|harian|daily"))
_TF_LAIN = re.compile(r"\b(?:\d{1,3}\s*(?:m|min|menit|h|jam)|[mh]\d{1,2}|bulanan|monthly|1\s*bulan)\b")
_ISI_CHART = set(
    "tolong coba minta mau ingin bisa boleh kirim kirimkan kirimin tampilkan tampilin lihat "
    "lihatkan liat liatin buat buatkan bikin bikinkan bikinin gambar gambarkan gambarin kasih "
    "tunjukkan tunjukin munculkan cek dari untuk harga koin coin token aset kripto crypto forex "
    "si nya dong ya yah deh please pls kak bro aku saya gue mana dalam bentuk timeframe tf di "
    "dan sama vs yg yang bank saham stock".split())
_BUKAN_ASET_CHART = set(
    "apa apakah gimana bagaimana kenapa mengapa kapan berapa menurutmu menurut pendapat pola "
    "pattern pasar market bagus jelek naik turun bullish bearish analisa analisis bandingkan "
    "baca jelaskan artinya arti maksud cara belajar sektor narasi teknikal indikator semua "
    "ai atau tidak bukan sudah belum kalau jika karena cpi ppi pce nfp gdp fomc fed inflasi "
    "likuiditas dominance dominasi funding etf".split())
_INDEKS_CHART = {"ihsg": "^JKSE", "jkse": "^JKSE", "sp500": "^GSPC", "spx": "^GSPC",
                 "nasdaq": "^IXIC", "dxy": "DX-Y.NYB"}
_NAMA_INDEKS = {"^JKSE": "IHSG", "^GSPC": "S&P 500", "^IXIC": "Nasdaq", "DX-Y.NYB": "Indeks dolar (DXY)"}


def perintah_chart(teks):
    """{"aset": [(jenis, simbol)], "tf", "catatan"} atau None kalau bukan perintah chart.

    Sengaja sempit: hanya kalimat yang SELURUH katanya kata kerja kirim/tampil, timeframe,
    atau nama aset. "chart btc menurutmu gimana" tetap dijawab model. "aset" boleh kosong
    ("chartnya mana"): pemanggil memakai aset obrolan terakhir.
    """
    low = re.sub(r"\b(?:hari ini|saat ini|sekarang|terbaru|terkini|terakhir)\b", " ",
                 (teks or "").strip().lower())
    if len(low) > 90 or not _KATA_CHART.search(low):
        return None
    low, tf, catatan = _KATA_CHART.sub(" ", low).replace("eur/usd", "eurusd"), None, ""
    for kode, pola in _TF_CHART:
        baru = re.sub(rf"\b(?:{pola})\b", " ", low)
        if baru != low:
            low, tf = baru, tf or kode
    m = _TF_LAIN.search(low)
    if m:
        low = _TF_LAIN.sub(" ", low)
        if not tf:
            tf = "1w" if "bulan" in m.group(0) or "month" in m.group(0) else "1h"
            catatan = f"Timeframe {m.group(0)} belum ada, jadi kupakai yang terdekat."
    for nama, tik in _ALIAS_KOIN.items():
        low = re.sub(rf"\b{re.escape(nama)}\b", tik.lower(), low)
    low = re.sub(r"\b([a-z]{3})/([a-z]{3})\b", r"\1\2", low)
    saham = bool(re.search(r"\b(?:saham|stock|bank)\b", low))
    kata = [k for k in re.findall(r"[a-z0-9]+(?:\.jk)?", low) if k not in _ISI_CHART]
    if len(kata) > 3 or _BUKAN_ASET_CHART.union(_BUKAN_ASET_ANALISA) & set(kata):
        return None
    aset = []
    for k in kata:
        if k in _INDEKS_CHART:
            jenis, simbol, kenal = "indeks", _INDEKS_CHART[k], True
        elif saham_bei(k, saham):
            jenis, simbol, kenal = "saham", saham_bei(k, saham), True
        else:
            jenis, simbol = jenis_aset(("saham " if saham else "") + k)
            kenal = jenis != "crypto" or k.upper() in _TICKER_UMUM
        # Satu kata asing boleh jadi koin kecil; dua kata asing hampir pasti kalimat.
        if not simbol or not (kenal or len(kata) == 1):
            return None
        if (jenis, simbol) not in aset:
            aset.append((jenis, simbol))
    return {"aset": aset, "tf": tf, "catatan": catatan}


def aset_chart_ditanya(teks):
    """Aset yang chart-nya sedang DITANYAKAN ("menurutmu chart btc gimana?"), maksimal 2.

    Pertanyaannya dijawab model, tapi menjawab soal chart tanpa menunjukkan chartnya
    janggal (uji 25 Des 2026). "grafik suku bunga ke btc?" bukan soal chart BTC.
    """
    low = (teks or "").lower()
    makro = {"cpi", "ppi", "pce", "nfp", "gdp", "fomc", "fed", "inflasi", "likuiditas",
             "dominance", "dominasi", "funding", "etf", "bunga", "pengangguran"}
    if not _KATA_CHART.search(low) or makro & set(re.findall(r"[a-z]+", low)):
        return []
    satu = aset_dari_pesan(teks)
    if satu[1]:
        return [satu]
    return [("forex", s) if s in _FX_SIMBOL else jenis_aset(s)
            for s in sorted(_semua_aset(teks))[:2]]


def siapkan_chart(jenis, simbol, rencana=None, tf=None, tambahan="", jawaban=""):
    """Gambar satu chart tanpa mengirimnya: {"simbol", "berkas", "png", "ket", "harga"}."""
    _pastikan_path(BASE_DIR)
    import gambar
    nama = (_NAMA_INDEKS.get(simbol) or _NAMA_TAMPIL.get(simbol)
            or re.sub(r"(?:\.JK|=X)$", "", simbol))
    b = gambar.susun(simbol, jenis != "crypto", tf, rencana, nama[0].upper() + nama[1:],
                     jawaban)
    ket = "\n".join(x for x in (gambar.keterangan(b), tambahan) if x)
    berkas = re.sub(r"[^A-Za-z0-9]+", "_", f"{nama}_{b['tf']}").strip("_")
    print(f"[chart] {berkas} digambar, rencana {'ADA' if b['rencana'] else 'TIDAK ada'}",
          file=sys.stderr)
    return {"simbol": simbol, "berkas": berkas + ".png", "png": gambar.png(b), "ket": ket,
            "harga": b["candles"][-1][4]}


def kirim_chart(token, chat_id, g):
    """Kirim satu hasil siapkan_chart(). Return keterangannya, atau None bila gagal."""
    ok = kirim_foto(token, chat_id, g["berkas"], g["png"], g["ket"])
    print(f"[chart] {g['berkas']} {'TERKIRIM' if ok else 'GAGAL DIKIRIM'}", file=sys.stderr)
    return g["ket"] if ok else None


# Gambar dikirim SEBELUM penjelasannya (permintaan user 25 Des 2026). Biasanya siap dalam
# 3 detik; bila sumber harganya macet, teks jalan dulu dan gambarnya menyusul.
CHART_TUNGGU, CHART_SUSULAN = 25, 60


def aset_chart_jawaban(kind, text, body, aset, jenis):
    """[(jenis, simbol)] yang digambar untuk sebuah jawaban; kosong = tanpa gambar."""
    ditanya = aset_chart_ditanya(text) if kind == "chat" else []
    if not aset:
        return ditanya
    _pastikan_path(BASE_DIR)
    import rapor
    # Yang ditanya di sini hanya "ada target atau tidak", jadi harganya boleh sembarang.
    p = rapor.urai_panggilan(body, 1.0)
    if kind == "analisa" or ditanya or (p and p["level_target"]):
        return [(jenis or jenis_aset(aset)[0], aset)]
    return []


GAMBAR_MAKS = 3


def pilih_gambar(kind, text, body, aset, jenis):
    """[(nama, fungsi)] menurut URUTAN TAMPIL: yang ditanya, chart asetnya, lalu agenda.

    "jadwal hari ini" -> kalender. "dampak perang iran ke emas" -> berita, chart emas.
    "analisa btc" -> chart, lalu kalender rilis yang disebut jawabannya (gambar_topik.py).
    """
    chart, utama, agenda = [], [], []
    try:
        chart = [(s, lambda j=j, s=s: siapkan_chart(j, s, jawaban=body))
                 for j, s in aset_chart_jawaban(kind, text, body, aset, jenis)]
    except Exception as e:
        print(f"[chart] {aset} gagal digambar ({type(e).__name__}: {str(e)[:120]}) — diabaikan",
              file=sys.stderr)
    try:
        if not minta_telegram(text):
            _pastikan_path(BASE_DIR)
            import gambar_topik
            t = text or ""
            nama = (_NAMA_TAMPIL.get(aset) or re.sub(r"(?:\.JK|=X)$", "", aset)) if aset else ""
            utama, agenda = gambar_topik.pilih(
                t, body, bool(_MINTA_KALENDER.search(t) or _KAPAN_RILIS.search(t))
                and not _ACARA_ASET.search(t), bool(_KONSEP_RE.search(t)), nama)
    except Exception as e:
        print(f"[gambar] topik gagal dipilih ({type(e).__name__}) — diabaikan", file=sys.stderr)
    return (utama + chart + agenda)[:GAMBAR_MAKS]


def gambar_di_latar(kind, text, body, aset, jenis):
    """Slot gambar menurut urutan tampil; digambar bersamaan. Kegagalan hanya dicatat."""
    slot = [{"nama": n, "buat": f, "hasil": None, "siap": threading.Event(), "terkirim": False}
            for n, f in pilih_gambar(kind, text, body, aset, jenis)]

    def kerja(s):
        try:
            s["hasil"] = s["buat"]()
            if not s["hasil"]:
                print(f"[gambar] {s['nama']}: tidak ada yang perlu digambar", file=sys.stderr)
        except Exception as e:
            print(f"[chart] {s['nama']} gagal digambar ({type(e).__name__}: {str(e)[:120]}) "
                  "— diabaikan", file=sys.stderr)
        finally:
            s["siap"].set()
    for s in slot:
        threading.Thread(target=kerja, args=(s,), daemon=True).start()
    return slot


def kirim_gambar(token, chat_id, slot, detik, di_atas):
    """Kirim gambar yang siap dalam `detik`, sesuai urutan slot, masing-masing sekali saja."""
    batas = time.time() + detik
    for s in slot:
        s["siap"].wait(max(0, batas - time.time()))
    kirim = [s for s in slot if s["siap"].is_set() and s["hasil"] and not s["terkirim"]]
    for s in kirim:
        s["terkirim"] = True
        # Penunjuk arah hanya di gambar terakhir, yang persis di atas teksnya.
        ekor = "\n👇 Penjelasannya di bawah." if di_atas and s is kirim[-1] else ""
        kirim_chart(token, chat_id, {**s["hasil"], "ket": s["hasil"]["ket"] + ekor})


def jalankan_chart(token, chat_id, text, balas=None):
    """Perintah "chart btc" dari awal sampai terkirim."""
    p = perintah_chart(text)
    aset = p["aset"]
    if not aset:
        s = _simbol_dari_balasan(chat_id, balas) or _simbol_terakhir(chat_id)
        aset = [(jenis_aset(s)[0], saham_bei(s) or s)] if s else []
    if not aset:
        send_message(token, chat_id, "📊 Chart apa? Contoh: chart btc · chart eth 1d · "
                                     "chart saham bca · chart emas 4 jam")
        return
    from gambar import rencana_tersimpan
    terkirim = []
    for jenis, simbol in aset:
        try:
            ket = kirim_chart(token, chat_id, siapkan_chart(
                jenis, simbol, rencana_tersimpan(simbol), p["tf"], p["catatan"]))
        except Exception as e:
            print(f"[chart] {simbol} gagal: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            ket = None
        if ket:
            terkirim.append(ket)
        else:
            send_message(token, chat_id, f"❌ Chart {simbol} tidak berhasil dibuat. Data harganya "
                                         "tidak ditemukan atau sumbernya sedang gagal. Kalau ini "
                                         "saham, tulis: chart saham <kode>.")
    if terkirim:
        simpan_riwayat(chat_id, text, "\n\n".join(terkirim))


# Perintah pemindai token baru. SEMPIT dengan sengaja: yang diminta di sini adalah DAFTAR
# token yang baru muncul, bukan pendapat. "analisa token baru apa yang bagus menurutmu"
# tetap masuk jalur chat.
_CHAIN_TOKEN_BARU = {"bsc": "bsc", "bnb": "bsc", "binance": "bsc", "bep20": "bsc",
                     "base": "base", "solana": "solana", "sol": "solana", "spl": "solana",
                     "robinhood": "robinhood", "rhc": "robinhood"}
_RE_TOKEN_BARU = re.compile(
    r"^(?:/?tokenbaru"
    r"|(?:scan|cek|lihat|pindai|cari)?\s*(?:token|pool|koin|coin)\s+(?:yang\s+)?baru"
    r"(?:\s+(?:launch|listing|muncul|dibuat))?)"
    # Kata penghubung dibiarkan bebas berulang: "di jaringan", "pada chain", "on", "untuk
    # blockchain". Menambal satu kata per satu kata tidak akan selesai, dan setiap kalimat
    # yang meleset jatuh ke jalur obrolan — di sana nama chain dibaca sebagai KOIN, sehingga
    # "token baru di jaringan solana" dijawab dengan analisa SOL (run 35554570042).
    r"(?:(?:\s+(?:di|pada|untuk|dari|in|on|at|the|jaringan|chain|network|rantai|blockchain))*"
    r"\s+(?P<chain>" + "|".join(_CHAIN_TOKEN_BARU) + r"))?\s*$", re.I)


_RE_BARIS_VONIS = re.compile(
    r"^[\U0001F300-\U0001FAFF\u26A0\uFE0F\s]*(.+?)\s+[—-]\s+"
    r"(BAHAYA|HATI-HATI|BELUM ADA TANDA BAHAYA)\s*$", re.M)


def ringkas_token_baru(kartu, chain):
    """Ringkasan kartu pemindai TANPA alamat, untuk disimpan di riwayat percakapan.

    Kartunya sendiri tetap dikirim utuh. Yang tidak bisa disimpan hanyalah alamat: repo
    ini publik dan penyaring privasi memblokir seluruh balasan yang memuatnya (run
    35492688954). Tanpa ringkasan ini, giliran berikutnya kehilangan konteks sepenuhnya —
    "yang pertama tadi apa?" tidak bisa dijawab.
    """
    pasangan = [f"{nama.strip()} {vonis}" for nama, vonis in _RE_BARIS_VONIS.findall(kartu or "")]
    if not pasangan:
        return f"(ringkasan) Pemindaian token baru di {chain.upper()} — tidak ada hasil."
    return (f"(ringkasan; alamat kontrak tidak disimpan) Pemindaian token baru "
            f"{chain.upper()}: " + " · ".join(pasangan))


def chain_token_baru(text):
    """Chain yang diminta di pesan, default BSC.

    Chain yang TIDAK didukung sengaja tidak jatuh ke BSC: "token baru arbitrum" yang
    dijawab daftar BSC adalah jawaban salah tanpa satu pun tanda bahwa itu salah.
    Pesan seperti itu tidak cocok dengan _RE_TOKEN_BARU, jadi masuk jalur chat biasa.
    """
    m = _RE_TOKEN_BARU.match((text or "").strip().lower().lstrip("/"))
    if not m:
        return None
    return _CHAIN_TOKEN_BARU.get(m.group("chain") or "bsc", "bsc")


# Perintah CARI alamat dompet dari potongan huruf/angka. Dibedakan tegas dari "cek
# dompet <alamat>" yang membaca ISI dompet: yang ini mencari alamatnya dulu.
_RE_CARI_WALLET = re.compile(
    r"^(?:/?cariwallet|(?:cari|carikan|temukan|search)\s+"
    r"(?:wallet|dompet|alamat|address)(?:\s+(?:wallet|address))?)"
    r"(?:\s+(?:yang\s+)?(?:ada|mengandung|mirip|dengan|berisi))?"
    r"\s+(?P<frag>.+?)(?:\s+(?:nya|saja|dong|ya))?\s*$", re.I)


# "di LEVERA" mempersempit TEMPAT mencari, bukan polanya — satu-satunya jalan ketika yang
# terlihat cuma beberapa karakter (perburuan nyata 22 Sep 2026).
_RE_DI_TOKEN = re.compile(r"^(?P<frag>.+?)\s+(?:di|pada|dalam)\s+(?:token\s+)?(?P<token>.+)$")


def konteks_wallet(text):
    """(fragmen, token) dari perintah. token None kalau user tidak menyebut konteks."""
    m = _RE_CARI_WALLET.match((text or "").strip().lower().lstrip("/"))
    if not m:
        return None, None
    frag = " ".join(m.group("frag").split())
    m2 = _RE_DI_TOKEN.match(frag)
    if m2:
        return m2.group("frag").strip(), m2.group("token").strip()
    return frag, None


def fragmen_wallet(text):
    """Potongan yang dicari user. None kalau pesannya bukan perintah ini."""
    return konteks_wallet(text)[0]


# PERINTAH ANALISA dalam bentuk sopan/santai. Pemilah lama hanya mengenali pesan yang
# DIAWALI "analisa"/"analisis", sehingga "tolong analisa btc", "minta analisa sol dong",
# "coba analisa render", "analisain eth", dan "btc analisa dong" masuk mode NGOBROL —
# jawaban yang bentuk & kedalamannya berbeda dari "analisa btc" untuk permintaan yang sama.
_VERBA_ANALISA = r"(?:analisa|analisis|analisain|analisisin|analisakan|analyze|analyse)"
_SOPAN_AWAL = re.compile(
    r"^(?:(?:tolong|coba|cobain|minta|mohon|bisa|bisakah|boleh|please|pls|bantu|bantuin|"
    r"yuk|ayo|bro|kak|min|gan)\s+)+", re.I)
_PARTIKEL_AKHIR = re.compile(
    r"(?:\s+(?:dong|donk|dund|ya|yah|yuk|deh|sih|nih|please|pls|bro|kak|min|gan|lagi))+"
    r"\s*[?!.]*$", re.I)
# "coba analisa ini", "analisa chart ini" merujuk KONTEN yang dikirim, bukan aset.
_BUKAN_ASET_ANALISA = {"ini", "itu", "data", "chart", "grafik", "gambar", "foto", "berita",
                       "artikel", "postingan", "post", "klaim", "tweet", "cuitan", "pesan",
                       "link", "dong", "lagi", "yang", "dulu"}


def normal_perintah_analisa(text):
    """'tolong analisa btc dong' -> 'analisa btc'. Selain bentuk perintah, kembali apa adanya."""
    asli = (text or "").strip()
    t = _PARTIKEL_AKHIR.sub("", asli.lower().lstrip("/")).strip(" ?!.")
    t = _SOPAN_AWAL.sub("", t).strip()
    m = re.match(rf"^{_VERBA_ANALISA}\s+(.+)$", t)
    if m:
        sisa = m.group(1).strip()
        if sisa.split()[0] in _BUKAN_ASET_ANALISA:
            return asli
        if t == asli.lower() and t.startswith(("analisa ", "analisis ")):
            return asli                     # sudah bentuk perintah — jangan diubah
        return "analisa " + sisa
    # Urutan terbalik: "btc analisa dong" — hanya kalau katanya memang aset yang dikenal.
    m = re.match(rf"^([a-z0-9]{{2,12}})\s+{_VERBA_ANALISA}$", t)
    if m and aset_dari_pesan(m.group(1))[1]:
        return "analisa " + m.group(1)
    return asli


def classify(text):
    """'help' | 'tokenbaru' | 'cariwallet' | 'chart' | 'analisa' | 'narasi' | 'chat'."""
    text = normal_perintah_analisa(text)
    low = (text or "").strip().lower().lstrip("/")
    if low in ("start", "help", "mulai", "bantuan"):
        return "help"
    if _RE_TOKEN_BARU.match(low):
        return "tokenbaru"
    # Alamat LENGKAP yang ditempel bukan pencarian — itu permintaan membaca isi dompetnya,
    # dan jalur chat sudah menanganinya lewat wallet.py.
    frag = fragmen_wallet(low)
    if frag and not re.fullmatch(r"0x[0-9a-f]{40}", frag.replace(" ", "")):
        return "cariwallet"
    # AI sebagai BIDANG didahulukan. Tanpa ini "analisa sektor ai" masuk jalur aset dan
    # dibaca sebagai koin bernama "SEKTOR", sedangkan "analisis sektor ai" tersedot ke
    # screening narasi lalu dijawab dengan daftar koin AI — keduanya bukan yang diminta.
    if topik_ai(low):
        return "chat"
    if perintah_chart(low):
        return "chart"
    # "analisis" (ejaan baku) sama sahnya dengan "analisa"; dulu hanya satu yang dikenali
    # sehingga perintah yang sama berperilaku berbeda tergantung ejaan.
    # Screening diperiksa DULU: "analisa sektor rwa" adalah permintaan screening, bukan
    # koin bernama "SEKTOR". is_narasi sudah menuntut penanda screening yang jelas
    # (narasi/sektor/tema atau kata cari + koin), jadi "analisa sol" tidak ikut tertarik.
    if is_narasi(low):
        return "narasi"
    if low in ("analisa", "analisis") or low.startswith(("analisa ", "analisis ")):
        # "analisa chart ini" merujuk KONTEN yang dikirim — dulu dibaca sebagai koin CHART.
        kata = low.split()
        if len(kata) > 1 and kata[1] in _BUKAN_ASET_ANALISA:
            return "chat"
        return "analisa"
    return "chat"


# Nama narasi/sektor yang umum dipakai. Dipakai dengan pencocokan BATAS KATA supaya
# istilah pendek tidak salah tangkap (mis. "ai" di dalam kata "pakai").
NARASI_TERMS = [
    "privacy", "privasi", "ai", "rwa", "depin", "gaming", "gamefi", "meme", "memecoin",
    "defi", "oracle", "storage", "nft", "staking", "restaking", "modular", "dex",
    "lending", "bridge", "stablecoin", "layer 2", "layer2", "l2", "l1", "infra",
    "perpetual", "socialfi", "wallet", "payment", "interoperability",
]
_NARASI_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in NARASI_TERMS) + r")\b")
_KOIN_RE = re.compile(r"\b(koin|coin|altcoin|token)\b")
# Sebagian istilah narasi juga kata sehari-hari atau topik lain yang sah. "ai" paling
# parah: AI adalah BIDANG TERSENDIRI bagi bot ini, jadi "analisis sektor ai" ikut tersedot
# ke screening koin dan dijawab dengan daftar koin AI — bukan itu yang diminta user.
_NARASI_AMBIGU = ("ai", "gaming", "storage", "payment", "wallet", "privacy", "privasi",
                  "meme", "infra")
# Penanda bahwa yang dimaksud TOPIK/INDUSTRI, bukan aset yang diperdagangkan.
_TOPIK_RE = re.compile(r"\b(sektor|industri|perkembangan|kabar|berita|teknologi|"
                       r"riset|model|regulasi|tren|topik|dunia|bidang|kecerdasan|"
                       # "ada yang baru di ai?" juga pertanyaan industri, bukan soal koin.
                       r"baru|terbaru|update|rilis|kemajuan|arah)\b")
# Kata yang menandakan MINTA REKOMENDASI (bukan pertanyaan faktual). Dipakai untuk
# membedakan "koin apa yang menarik?" (screening) dari "koin apa saja yang di-hold
# BlackRock?" (pertanyaan fakta -> harus ke mode chat, bukan pipeline screening).
_MINAT_RE = re.compile(
    r"\b(menarik|bagus|prospek|potensi|potensial|worth|layak|rekomendasi|rekomen|saran|"
    r"cuan|murah|undervalued|trending|hype|meledak|naik daun|lagi jalan|lagi rame|"
    r"patut|sebaiknya)\b")


# --- Deteksi jenis aset untuk perintah "analisa" -----------------------------
# Tanpa ini, "analisa nvda" masuk jalur crypto dan memanggil DefiLlama/holder Ethereum/
# whale untuk sebuah SAHAM — hasilnya kosong atau menyesatkan.
_PASANGAN_FX = re.compile(
    r"^(XAU|XAG|EUR|GBP|USD|AUD|NZD|CAD|CHF|JPY)(USD|JPY|EUR|GBP|CHF|CAD|AUD|NZD)$", re.I)
# Emas & perak dipetakan ke kontrak berjangka COMEX — "XAUUSD=X" TIDAK ADA di Yahoo (404).
# JEBAKAN PENTING: ticker "GOLD" di NYSE adalah Barrick Gold Corp (perusahaan TAMBANG),
# bukan logamnya. Tanpa pemetaan ini, "analisa gold" bisa menganalisa saham yang salah.
# Minyak WTI juga ke kontrak berjangkanya (CL=F, NYMEX). Tanpa ini "analisa minyak" jatuh
# ke default crypto dan menganalisa koin "MINYAK"/"OIL" (16 Okt 2026). Jenisnya "forex"
# karena itulah jalur data_mentah_pasar — Yahoo, makro FRED, kejutan rilis — yang berlaku
# untuk komoditas; market.py sendiri menggolongkan akhiran =F sebagai komoditas.
_ALIAS_FX = {"GOLD": "GC=F", "EMAS": "GC=F", "XAUUSD": "GC=F", "XAU": "GC=F",
             "SILVER": "SI=F", "PERAK": "SI=F", "XAGUSD": "SI=F", "XAG": "SI=F",
             "OIL": "CL=F", "MINYAK": "CL=F", "WTI": "CL=F", "USOIL": "CL=F"}
# Hanya untuk perintah "analisa <aset>", TIDAK untuk kalimat bebas: "crude" juga kata sifat
# Inggris biasa ("a crude estimate"). "crude oil" di kalimat bebas tetap tertangkap lewat "oil".
_ALIAS_PERINTAH = {**_ALIAS_FX, "CRUDE": "CL=F"}
# Frasa minyak yang BUKAN minyak mentah. "snake oil" lazim di obrolan kripto ("koin ini
# snake oil") dan akan menambah aset palsu ke pesan yang menyebut koin, sehingga brief-nya
# batal; "minyak goreng"/"sawit"/"olive oil" komoditas lain. Dibuang dulu sebelum alias
# dicocokkan ke kalimat bebas.
_BUKAN_MINYAK_MENTAH = re.compile(
    r"\b(?:snake|midnight|olive|essential|palm|coconut|cooking|motor|engine|castor|"
    r"baby|hair|fish)\s+oil\b"
    r"|\bminyak\s+(?:goreng|sawit|kelapa|wangi|zaitun|telon|angin|rambut|tanah|atsiri|"
    r"ikan|kayu)\b")


def _alias_fx_di(teks):
    """Pasangan (alias, simbol) _ALIAS_FX yang disebut sebagai kata utuh di kalimat bebas."""
    low = _BUKAN_MINYAK_MENTAH.sub(" ", (teks or "").lower())
    return [(a, s) for a, s in _ALIAS_FX.items() if re.search(r"\b" + a.lower() + r"\b", low)]


# Kata pengantar yang lazim diketik sebelum nama aset ("analisa KOIN pump"). Bukan nama
# aset, jadi harus dilewati. "saham"/"forex" TIDAK di sini — keduanya penanda jenis yang
# punya penanganan tersendiri di bawah.
_KATA_PENGANTAR = ("koin", "coin", "kripto", "crypto", "token", "aset", "asset",
                   "harga", "chart", "grafik", "si", "untuk", "tentang", "soal", "the",
                   # Ditambah setelah "analisa sektor ai" terbaca sebagai koin "SEKTOR".
                   "sektor", "perkembangan", "industri", "kabar", "berita", "topik")

# Kata yang, bila BERDIRI SENDIRI, berarti permintaan SCAN — bukan nama aset.
# Sengaja jauh lebih sempit dari _KATA_PENGANTAR: sebagian kata di atas ADALAH ticker
# sungguhan (THE = Thena, SI = kontrak perak), jadi "analisa the" harus tetap dibaca
# sebagai koin THE. Kata di sini dipilih yang hampir mustahil jadi ticker yang dimaksud.
_GENERIK_SCAN = ("koin", "coin", "kripto", "crypto", "aset", "asset")


# Saham AS yang tickernya praktis selalu berarti sahamnya. Saham ter-tokenisasi kini terdaftar
# di CoinGecko dengan ticker yang SAMA, jadi "analisa nvda" (22 Des 2026) dianalisa sebagai
# token NVDA bermarket cap $19 juta, tanpa laba maupun valuasi NVIDIA. Daftar TERTUTUP:
# ticker yang juga koin atau kata biasa (COIN, META, ARM, SNOW, V, MA) sengaja tidak ada —
# "analisa saham coin" tetap jalan.
_SAHAM_POPULER = frozenset(
    "NVDA AAPL MSFT TSLA GOOGL GOOG AMZN AMD INTC MSTR HOOD PLTR NFLX AVGO ORCL CRM ADBE "
    "QCOM TSM ASML SMCI BABA UBER JPM XOM CVX LLY PFE JNJ UNH MRNA CRCL PYPL SHOP WMT "
    "NKE COST SPY QQQ".split())
_NAMA_SAHAM = {"NVIDIA": "NVDA", "TESLA": "TSLA", "MICROSOFT": "MSFT", "GOOGLE": "GOOGL",
               "ALPHABET": "GOOGL", "AMAZON": "AMZN", "PALANTIR": "PLTR", "NETFLIX": "NFLX",
               "MICROSTRATEGY": "MSTR", "BROADCOM": "AVGO", "COINBASE": "COIN",
               "ROBINHOOD": "HOOD"}


# Saham Bursa Efek Indonesia. Di Yahoo tickernya berakhiran .JK; tanpa itu "analisa saham bbca"
# (run 51057074786) membaca ETF Kanada di Cboe seharga $99, bukan Bank Central Asia. Semua
# ticker di sini dicek ada di Yahoo dengan mata uang IDR, 22 Des 2026.
_SAHAM_BEI = frozenset(
    "BBCA BBRI BMRI BBNI BBTN BRIS BNGA NISP BDMN ARTO TLKM ISAT EXCL TOWR TBIG MTEL ASII UNTR "
    "AUTO ANTM INCO MDKA MBMA NCKL AMMN TINS BRMS ADRO ADMR AADI PTBA ITMG HRUM BYAN BUMI DEWA "
    "PGAS MEDC AKRA PGEO ENRG RAJA ESSA UNVR ICBP INDF MYOR KLBF SIDO HMSP GGRM CPIN JPFA AMRT "
    "MAPI MAPA ACES ERAA SMGR INTP INKP TKIM BRPT TPIA BREN CUAN PTRO PANI DSSA GOTO BUKA EMTK "
    "SCMA MNCN JSMR PWON BSDE CTRA SMRA MIKA HEAL SILO WIFI".split())
# Yang ini juga kata biasa, nama orang, atau koin: hanya dihitung setelah kata "saham".
_BEI_KATA_BIASA = frozenset(
    "AUTO HEAL SILO WIFI BUMI DEWA RAJA CUAN PANI BUKA ACES MIKA ESSA TINS BREN SIDO".split())
_NAMA_BEI = {"BCA": "BBCA", "BRI": "BBRI", "MANDIRI": "BMRI", "BNI": "BBNI", "BTN": "BBTN",
             "BSI": "BRIS", "TELKOM": "TLKM", "ASTRA": "ASII", "ANTAM": "ANTM", "GOJEK": "GOTO",
             "INDOSAT": "ISAT", "UNILEVER": "UNVR", "INDOFOOD": "INDF", "KALBE": "KLBF",
             "ADARO": "ADRO", "BUKALAPAK": "BUKA"}


def saham_bei(kata, eksplisit=False):
    """"BBCA.JK" untuk ticker/nama saham Indonesia, atau None. eksplisit = didahului "saham"."""
    k = (kata or "").upper().replace("$", "")
    if re.fullmatch(r"[A-Z]{4}\.JK", k):
        return k
    if eksplisit:
        k = _NAMA_BEI.get(k, k)
    return k + ".JK" if k in _SAHAM_BEI and (eksplisit or k not in _BEI_KATA_BIASA) else None


# Di KALIMAT BEBAS sebagian ticker & nama itu kata biasa: "dollar cost averaging", "cari di
# google", "robinhood chain". Yang ini baru dihitung bila tickernya ditulis KAPITAL.
_SAHAM_KATA_BIASA = frozenset("COST SHOP HOOD BABA SPY CRM UBER".split())
_NAMA_SAHAM_TEGAS = frozenset(("NVIDIA", "TESLA", "PALANTIR", "MICROSTRATEGY"))


def _saham_di_kalimat(teks):
    """Saham populer yang disebut di kalimat bebas tanpa kata "saham", atau None."""
    low = (teks or "").lower()
    if re.search(r"\b(?:token|koin|coin)\b", low) or topik_ai(low):
        return None
    for k in re.findall(r"\b[A-Za-z]{3,13}\b", teks or ""):
        atas = k.upper()
        if atas in _NAMA_SAHAM_TEGAS or (atas in _SAHAM_POPULER and (
                k.isupper() or atas not in _SAHAM_KATA_BIASA)) or saham_bei(atas):
            return saham_populer(atas)
    return None


def saham_populer(kata):
    """Ticker saham untuk kata yang jelas berarti saham (AS atau BEI), atau None."""
    k = (kata or "").upper().replace("$", "")
    return k if k in _SAHAM_POPULER else _NAMA_SAHAM.get(k) or saham_bei(k)


def jenis_aset(sisa):
    """Tentukan (jenis, simbol) dari teks setelah kata 'analisa'.

    Urutan: kata kunci eksplisit -> alias emas/perak -> pola pasangan forex -> default crypto.
    Default sengaja CRYPTO supaya perintah lama tetap berperilaku sama.
    """
    kata = (sisa or "").split()
    if not kata:
        return "crypto", None

    # Buang kata pengantar di depan. Tanpa ini "analisa koin pump" terbaca sebagai koin
    # bernama KOIN — kejadian nyata, dan menyesatkan justru karena ADA koin bernama PUMP
    # sehingga tidak ketahuan sebagai salah ketik. Hanya dibuang bila masih ada kata
    # sesudahnya, supaya "analisa token" tidak berubah jadi perintah kosong.
    sebut_koin = False
    while len(kata) > 1 and kata[0].lower() in _KATA_PENGANTAR:
        sebut_koin = sebut_koin or kata[0].lower() in ("koin", "coin", "token", "kripto",
                                                       "crypto")
        kata = kata[1:]
    # Kata generik yang berdiri sendiri = permintaan SCAN, bukan koin bernama "KOIN".
    # Dicek terhadap _GENERIK_SCAN yang sempit, BUKAN _KATA_PENGANTAR — sebagian kata
    # pengantar adalah ticker sungguhan (THE = Thena), dan "analisa the" harus tetap
    # dibaca sebagai koin THE.
    if kata[0].lower() in _GENERIK_SCAN:
        return "crypto", None

    depan = kata[0].lower()
    if depan in ("saham", "stock", "stocks") and len(kata) > 1:
        if kata[1].lower() in ("bank", "pt") and len(kata) > 2:      # "saham bank bca"
            kata = kata[1:]
        return "saham", saham_bei(kata[1], True) or kata[1].upper().replace("$", "")
    if depan in ("forex", "fx", "mata") and len(kata) > 1:
        s = kata[1].upper().replace("$", "")
        return "forex", _ALIAS_PERINTAH.get(s, s)
    simbol = kata[0].upper().replace("$", "")
    if simbol in _ALIAS_PERINTAH:
        return "forex", _ALIAS_PERINTAH[simbol]
    if _PASANGAN_FX.match(simbol):
        return "forex", simbol
    # "analisa koin nvda" tetap token; "analisa nvda" berarti sahamnya.
    if not sebut_koin and saham_populer(simbol):
        return "saham", saham_populer(simbol)
    return "crypto", _TICKER_BARU.get(simbol, simbol)


# ---- ungkapan screening narasi (diperluas 27 Sep 2026) -----------------------------------
# Diukur dulu pada 22 kalimat nyata: 13 terlewat ke mode ngobrol — varian kata ("naratif",
# "narrative", "sector") dan ungkapan mentor #2 ("kategori apa yang lagi menguat", "chain
# apa yang lagi perform", "ekosistem solana ...", "big cap apa yang lagi perform"), plus
# pertanyaan momentum ("koin apa yang lagi naik / bakal naik berikutnya").
# Varian BARU saja. "narasi"/"sektor" tetap memakai aturan lama apa adanya (substring).
# Varian baru ini sering dipakai untuk menilai SATU koin ("skor naratif ONDO gimana?" —
# jalur ngobrol + naratif.py), jadi baru dihitung screening bila tidak menyebut koin
# tertentu, atau bertanya "apa/mana".
_KATA_NARASI_RE = re.compile(r"\b(?:naratif\w*|narrative\w*|sector\w*)\b")
_GERAK_RE = re.compile(
    r"\b(?:naik|menguat|kuat|pump\w*|jalan|perform\w*|hot|rame|ramai|trending|terbang|"
    r"bergerak|berikutnya|selanjutnya|next|outperform\w*|memimpin|leading)\b")
_TANYA_RE = re.compile(r"\b(?:apa|mana|which|what|siapa)\b")
# Grup Telegram juga punya "kategori" (crypto/forex/kerja): pesan soal grup bukan screening.
_SOAL_GRUP_RE = re.compile(r"\b(?:telegram|tele|grup|group)\b")


def _ungkapan_screening(low):
    if _SOAL_GRUP_RE.search(low):
        return False
    # "kategori apa yang lagi menguat" — cara mentor: CoinGecko → Categories.
    if re.search(r"\b(?:kategori|category|categories)\b", low) and (
            _GERAK_RE.search(low) or _KOIN_RE.search(low) or "coingecko" in low):
        return True
    # "ekosistem solana ada koin apa yang menarik", "ekosistem apa yang lagi naik".
    if re.search(r"\b(?:ekosistem|ecosystem)\b", low) and (
            _GERAK_RE.search(low) or _KOIN_RE.search(low) or _MINAT_RE.search(low)
            or _TANYA_RE.search(low)):
        return True
    # "chain apa yang lagi perform", "big cap mana yang lagi naik" — narasi chain.
    if re.search(r"\b(?:chain|jaringan|big ?caps?|bigcaps?|layer ?1|l1)\b", low) and \
            _TANYA_RE.search(low) and _GERAK_RE.search(low):
        return True
    # "rotasi altcoin ke mana", "rotasi modal sekarang".
    if re.search(r"\brotasi\b", low) and re.search(
            r"\b(?:altcoin|koin|coin|token|modal|likuiditas|ke mana|kemana|sekarang)\b", low):
        return True
    # "koin apa yang lagi naik", "koin apa yang bakal naik berikutnya".
    if re.match(r"^(?:koin|coin|altcoin|token)s?\s+(?:apa|mana)\b", low) and _GERAK_RE.search(low):
        return True
    return False


def is_narasi(low):
    """Deteksi permintaan screening narasi/sektor.

    Sengaja longgar: kalau meleset ke mode chat pun bot tetap menjawab (chat juga bisa
    bahas narasi), cuma tidak sedalam pipeline screening penuh."""
    # "sektor"/"tema" SAJA tidak cukup. "analisis sektor ai" berarti INDUSTRI AI, bukan
    # screening koin AI — kejadian nyata yang dilaporkan user. Kata itu baru berarti
    # screening kalau konteksnya memang koin, atau narasinya khas crypto (defi, rwa, dst).
    kata_baru = bool(_KATA_NARASI_RE.search(low)) and (
        aset_dari_pesan(low)[1] is None or bool(_TANYA_RE.search(low)))
    if "narasi" in low or "sektor" in low or "tema " in low or kata_baru:
        if _KOIN_RE.search(low) or not _NARASI_RE.search(low):
            return True
        return not any(re.search(r"\b" + re.escape(t) + r"\b", low)
                       for t in _NARASI_AMBIGU)
    # "carikan/cari/cariin koin ...", "rekomendasi koin ...", dsb.
    if any(k in low for k in ("cari", "carikan", "cariin", "rekomendasi", "rekomen", "saran")) \
            and _KOIN_RE.search(low):
        return True
    # "koin apa yang menarik?" -> screening narasi. TAPI pertanyaan FAKTUAL yang kebetulan
    # diawali sama ("koin apa saja yang di-hold BlackRock", "token apa yang dipakai untuk
    # gas") BUKAN screening — biarkan jatuh ke mode chat supaya dijawab dengan riset.
    if low.startswith(("koin apa", "coin apa", "altcoin apa", "token apa")) \
            and (_MINAT_RE.search(low) or _NARASI_RE.search(low)):
        return True
    # Menyebut nama narasi + kata "koin/token" -> mis. "ada koin privacy yang menarik ga"
    if _NARASI_RE.search(low) and _KOIN_RE.search(low):
        return True
    return _ungkapan_screening(low)


def topik_ai(low):
    """Pertanyaan tentang AI sebagai BIDANG, bukan tentang koin bernarasi AI.

    AI adalah satu dari empat bidang bot ini. Tanpa pemisahan ini "analisis sektor ai"
    dijawab dengan daftar koin AI — persis yang dikeluhkan user.
    """
    if not re.search(r"\b(ai|kecerdasan buatan|artificial intelligence)\b", low):
        return False
    if _KOIN_RE.search(low):        # "koin ai"/"token ai" -> memang soal koin
        return False
    return bool(_TOPIK_RE.search(low))


def fetch_updates(token, offset=None):
    params = {"timeout": 0}
    if offset is not None:
        params["offset"] = offset
    resp = tg_api(token, "getUpdates", params)
    return resp["result"] if resp and resp.get("ok") else []


def allowed_chats():
    return {c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()}


def actionable_messages(updates, allowed):
    """Kembalikan (update_id, chat_id, text_asli, photo_file_id, balas) untuk semua pesan
    teks ATAU foto dari chat yang diizinkan. Untuk foto, text = caption (boleh kosong)
    dan photo_file_id = file_id foto resolusi terbesar. `balas` = pesan lama yang sedang
    DIBALAS user (None kalau bukan balasan)."""
    out = []
    for upd in updates:
        msg = upd.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        photos = msg.get("photo") or []
        photo_id = photos[-1]["file_id"] if photos else None      # resolusi terbesar
        text = (msg.get("caption") if photo_id else msg.get("text")) or ""
        text = text.strip()
        # Dokumen ikut dihitung sebagai isi. Tanpa ini PDF TANPA caption dibuang di sini:
        # pesannya tidak punya teks maupun foto, jadi user mengirim berkas lalu tidak
        # menerima balasan apa pun — dan tidak ada jejaknya di log.
        pdf = _pdf_dari(msg)
        if not chat_id or (not text and not photo_id and not pdf):
            continue
        # Dokumen jadi POKOK pesan. Caption yang menyertainya tetap ikut sebagai
        # pertanyaan, tapi keberadaan berkas tidak boleh kalah oleh foto/teks.
        if chat_id not in allowed:      # fail-closed: hanya chat yang terdaftar
            print(f"[skip] chat tak terdaftar: {chat_id}")
            continue
        out.append((upd["update_id"], chat_id, text, photo_id, _balasan_ke(msg), pdf))
    return out


def _pdf_dari(msg):
    """Dokumen PDF yang dilampirkan user, atau None.

    PDF datang sebagai `document`, BUKAN `photo` — jalur foto tidak pernah melihatnya.
    Sebelum ini berkas apa pun yang dikirim user diam-diam diabaikan: pesannya tidak
    punya teks maupun foto, jadi ia tidak lolos gerbang di atas sama sekali dan user
    tidak menerima balasan apa pun.

    Hanya PDF. Jenis lain sengaja tidak diklaim bisa dibaca — mengaku bisa lalu
    mengembalikan sampah lebih buruk daripada mengatakan belum didukung.
    """
    d = msg.get("document") or {}
    if not d.get("file_id"):
        return None
    nama = d.get("file_name") or ""
    mime = (d.get("mime_type") or "").lower()
    pdf = mime == "application/pdf" or nama.lower().endswith(".pdf")
    # Jenis lain tetap dikembalikan, tapi ditandai TIDAK DIDUKUNG — bukan dibuang diam.
    # Berkas yang dibuang di parser membuat user mengirim sesuatu lalu tidak menerima
    # balasan apa pun dan tidak ada jejaknya, dan ia tidak punya cara tahu kenapa.
    return {"file_id": d["file_id"], "nama": nama or ("dokumen.pdf" if pdf else "berkas"),
            "ukuran": d.get("file_size") or 0, "pdf": pdf}


def _balasan_ke(msg):
    """Pesan lama yang sedang DIBALAS user, atau None.

    Membalas sebuah pesan adalah penunjukan eksplisit: user menyebut persis giliran mana
    yang mau dibuka lagi. Tidak ada yang perlu ditebak dari kemiripan kata, dan topik yang
    sedang berjalan tidak membatalkannya — justru itu gunanya.

    `quote` (Bot API 7.0) dipakai lebih dulu: kalau user menyorot satu bagian dari pesan
    panjang, bagian ITU yang ia maksud, bukan seluruh pesannya.
    """
    rep = msg.get("reply_to_message") or {}
    if not rep:
        return None
    kutip = (msg.get("quote") or {}).get("text") or ""
    teks = kutip or rep.get("text") or rep.get("caption") or ""
    teks = teks.strip()
    if not teks:
        return None
    return {"teks": teks,
            "dari_bot": bool((rep.get("from") or {}).get("is_bot")),
            "disorot": bool(kutip)}


def write_output(has_work):
    gh_out = os.environ.get("GITHUB_OUTPUT")
    line = f"has_work={'true' if has_work else 'false'}"
    print(f"[check] {line}")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(line + "\n")


# Nama bulan LENGKAP dan SINGKATANNYA. Model kerap menulis "9 Agu 2026" alih-alih
# "9 Agustus 2026" — dan tanpa singkatan di daftar ini tanggalnya tidak dikenali,
# sehingga audit_kesegaran memvonis "angka TANPA satu pun tanggal" lalu memunculkan
# PERINGATAN PALSU. Terlihat langsung di layar user: balasan yang jelas bertanggal
# tetap diberi peringatan seolah disusun dari ingatan.
# Yang panjang ditulis LEBIH DULU supaya regex tidak berhenti di singkatannya
# ("Agustus" jangan sampai cuma tercocok sebagai "Agu").
_BULAN_ID = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus",
             "September", "Oktober", "November", "Desember",
             "Sept", "Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Agu", "Ags", "Agt",
             "Sep", "Okt", "Nov", "Des")


# Pesan yang MENGOREKSI cara kerja, bukan menanyakan pasar. Sengaja menuntut penanda
# yang jelas: menebak-nebak mana yang "masukan" dari kalimat biasa akan memenuhi daftar
# aturan dengan sampah, dan aturan sampah ikut ke SETIAP prompt sesudahnya.
_MINTA_BELAJAR = re.compile(
    r"\b(?:jangan|hindari|stop)\b[^.?!]{0,60}\b(?:lagi|ya|dong|kalau|kalo|pakai|pake|"
    r"tulis|sebut|bilang)\b|"
    r"\b(?:harusnya|seharusnya|mestinya|bukan begitu|salah|keliru)\b|"
    # "ke depan" & "selanjutnya" polos adalah kosakata PERTANYAAN pasar ("3 bulan ke depan",
    # "target selanjutnya") — dulu memicu ekstraksi aturan (satu panggilan model sia-sia)
    # di setiap pertanyaan prediksi (16 Okt 2026). Hanya bentuk instruksinya yang dihitung.
    r"\b(?:mulai sekarang|lain kali|ke ?depannya)\b|"
    r"\b(?:ke ?depan|selanjutnya)\b,?\s+(?:jangan|tolong|harus|wajib|pakai|pake|tulis|"
    r"sebut|bilang|gunakan|cukup)\b|"
    r"\b(?:ingat|catat|pelajari|camkan|perhatikan)\b[^.?!]{0,20}\b(?:ya|ini|itu|dong)\b|"
    r"\b(?:pelajari|catat|ingat) ini\b|"
    r"\b(?:koreksi|masukan|masukkan|feedback)\b", re.I)


def minta_belajar(teks):
    """Apakah pesan ini masukan tentang CARA KERJA, bukan pertanyaan pasar."""
    return bool(_MINTA_BELAJAR.search(teks or ""))


def _masukan():
    """Modul masukan, atau None kalau gagal dimuat. Tidak boleh mematikan alur."""
    try:
        _pastikan_path(BASE_DIR)
        import masukan
        return masukan
    except Exception as e:
        print(f"[masukan] modul gagal dimuat ({type(e).__name__})", file=sys.stderr)
        return None


def blok_masukan():
    """Aturan dari user yang sudah berlaku. "" kalau belum ada."""
    m = _masukan()
    try:
        return m.blok_prompt() if m else ""
    except Exception as e:
        print(f"[masukan] gagal merakit blok ({type(e).__name__})", file=sys.stderr)
        return ""


def _pastikan_path(jalur):
    """Sisipkan jalur ke sys.path SEKALI. Menyisipkan berulang adalah kebocoran.

    Delapan fungsi di berkas ini menyisipkan jalur tiap kali dipanggil, dan sebagian
    ada di jalur panas: header_waktu() dipanggil untuk SETIAP prompt, audit_* untuk
    setiap balasan. Di bot_oneshot.py itu terbatas satu run, tapi bot_daemon.py jalan
    terus-menerus — 200 pesan menumbuhkan sys.path dari 11 jadi 612 entri, dan Python
    memindai daftar itu SECARA LINIER untuk tiap impor.

    Terukur: 300 resolusi impor makan 241 ms pada 11 entri, dan 60.481 ms pada 1.211
    entri — melambat 250 kali. Mode server akan tercekik sendiri tanpa pernah ada
    yang error.
    """
    if jalur not in sys.path:
        sys.path.insert(0, jalur)


_HARI_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")


def header_waktu():
    """Suntikkan TANGGAL HARI INI ke setiap prompt, deterministik dari Python.

    Tanpa ini model menebak "sekarang" dari pengetahuannya yang sudah tertinggal, lalu
    menyajikan angka lama seolah terkini (kasus nyata: jumlah BTC di ETF BlackRock).
    Dengan tanggal asli di depan mata, model bisa menilai sendiri mana data yang basi.
    """
    utc = datetime.now(timezone.utc)
    wib = utc + timedelta(hours=7)
    tgl = f"{wib.day} {_BULAN_ID[wib.month - 1]} {wib.year}"
    return (
        "## WAKTU SEKARANG — ACUAN KESEGARAN DATA (wajib dipatuhi)\n"
        # Nama hari ikut: tanpa itu "24 Des libur Kamis" ditulis "Rabu" (22 Des 2026).
        f"Hari ini: {_HARI_ID[wib.weekday()]}, {tgl}, pukul {wib:%H:%M} WIB "
        f"({utc:%H:%M} UTC).\n"
        "PENGETAHUAN BAWAANMU SUDAH TERTINGGAL dari tanggal ini. Karena itu:\n"
        "- DILARANG menjawab angka/fakta pasar dari ingatan. Ambil dari tool, script, "
        "MCP, atau WebSearch. Belum diambil? Ambil dulu.\n"
        "- SETIAP angka sebutkan TANGGAL berlakunya (mis. 'per 17 Juli 2026: ...').\n"
        "- Kalau data yang ketemu lebih tua dari beberapa hari, sebutkan tanggalnya apa "
        "adanya dan bilang itu data terakhir yang tersedia — jangan sajikan seolah hari ini.\n"
        "- Kalau sumber saling berbeda, sebutkan RENTANG + tanggal masing-masing, jangan "
        "diam-diam memilih satu seolah pasti.\n"
        "- Hasil WebSearch: cek TANGGAL artikelnya, utamakan yang terbaru; artikel lama "
        "boleh dipakai hanya kalau disebut tanggalnya.\n\n"
        # DISUNTIKKAN DI SINI, bukan di tiap perakit prompt. header_waktu() dilewati
        # SEMUA mode — teks, gambar, PDF, analisa, narasi — jadi tidak ada perakit yang
        # bisa lupa membawanya, dan mode yang ditambahkan nanti ikut dengan sendirinya.
        + blok_masukan()
    )


def build_analisa_prompt(text):
    # Mode SCAN memanggil tool sendiri, jadi instruksi sumber data WAJIB ikut.
    with open(SUMBER_PROMPT, encoding="utf-8") as f:
        sumber = f.read()
    with open(ANALISA_PROMPT, encoding="utf-8") as f:
        base = sumber + "\n---\n" + f.read()
    words = text.strip().lower().lstrip("/").split()
    coin = " ".join(words[1:]) if len(words) > 1 else None
    if coin:
        cmd = f"## Perintah user\nMode KOIN. Analisa mendalam koin: **{coin}**\n"
    else:
        cmd = ("## Perintah user\nMode SCAN. Cari 3-5 koin paling menarik saat ini "
               "untuk akumulasi SPOT jangka menengah, lalu pilih 1-2 setup terbaik.\n")
    return f"{header_waktu()}{base}\n---\n{cmd}"


def build_narasi_prompt(text, screening=None):
    with open(NARASI_PROMPT, encoding="utf-8") as f:
        base = rakit_peran("crypto", ["inti", "analis"]) + f.read()
    if screening:
        # Dikumpulkan KODE (rotasi.py) — cara mentor #2: narasi kategori & narasi chain.
        base += ("\n---\n## DATA SCREENING NARASI (sudah dikumpulkan kode — pakai sebagai "
                 "peta awal, jangan tarik ulang)\n" + screening + "\n")
    return (f"{header_waktu()}{base}\n---\n## Permintaan user (jawab ini)\n{text}\n\n"
            "Tentukan dulu JALUR A (user menyebut narasi tertentu -> fokus ke situ) atau "
            "JALUR B (tidak menyebut -> cari sendiri narasi yang paling bergerak).\n"
            + arahan_narasi(text))


# Kosakata pasar umum. Dipakai sebagai PENGAMAN: kalau pesan jelas menyangkut pasar tapi
# tidak ada satu pun blok yang cocok, seluruh blok dimuat. Prinsipnya ragu = muat, karena
# kehilangan aturan jauh lebih merugikan daripada boros token.
_PASAR_UMUM = re.compile(
    r"\b(harga|beli|jual|buy|sell|hold|akumulasi|prospek|pasar|market|tren|trend|level|support|resisten|"
    r"chart|grafik|analisa|analisis|invest|portofolio|posisi|entry|target|koin|coin|token|"
    r"saham|stock|forex|emas|gold|bursa|rally|koreksi|bullish|bearish|cuan|rugi|profit|"
    r"dompet|wallet|alamat|address|holder|whale|on-chain|onchain|tvl|saldo|supply|mcap|"
    r"volume|funding|likuidasi|unlock|listing|airdrop|staking|narasi|sektor|etf|institusi|"
    r"suku bunga|inflasi|makro|fed|cpi|nfp|yield|dolar|rupiah)\b",
    re.IGNORECASE)
# Pertanyaan tentang pasar SECARA KESELURUHAN, bukan tentang satu aset. Bawa-aset tidak
# boleh menyambar ini: "gimana kondisi pasar crypto keseluruhan?" setelah giliran BTC akan
# menarik data BTC lalu menulis "Masih tentang BTC" di paling atas — datanya salah, dan
# judulnya mengklaim sesuatu yang tidak diminta. Gerbang ini hanya menahan BAWA-aset;
# aset yang disebut user sendiri tetap lewat seperti biasa.
_PASAR_MENYELURUH = re.compile(
    r"\b(?:keseluruhan|secara umum|overall|semua koin|seluruh koin|"
    r"altcoin season|altseason|alt season|dominasi btc|btc dominance|dominance|"
    r"sentimen|kondisi pasar|pasar crypto|pasar kripto|market crypto|"
    r"market cap total|total market cap|kapitalisasi total)\b", re.I)
_BLOK_RE = re.compile(
    r"<!-- BLOK: ([\w-]+) \| pemicu: ([^>]*?) -->\n(.*?)\n<!-- /BLOK -->\n?",
    re.DOTALL)


# Gagal-aman BERKELOMPOK. Versi lama biner: begitu pesan menyentuh satu kata _PASAR_UMUM,
# SELURUH blok dimuat. Karena kosakata itu berisi ~60 kata umum ("harga", "gold", "fed"),
# satu pertanyaan gold ikut membawa aturan 13F, riset X, dan ainews.py — lalu model
# menjalankan tool yang tidak ada hubungannya dengan pertanyaannya.
# Sekarang kosakata dipetakan ke rumpun, dan hanya blok serumpun yang dimuat.
_RUMPUN = {
    "makro-fx": (("emas", "gold", "xau", "perak", "xag", "forex", "dolar", "yield", "fed",
                  "cpi", "nfp", "suku bunga", "inflasi", "makro", "rupiah", "fomc"),
                 ("gold", "makro", "saham-forex")),
    "saham": (("saham", "stock", "emiten", "bursa", "earnings", "dividen", "p/e", "nasdaq"),
              ("saham-forex", "makro")),
    "crypto": (("koin", "coin", "token", "tvl", "on-chain", "onchain", "holder", "whale",
                "dompet", "wallet", "staking", "airdrop", "unlock", "listing", "narasi",
                "sektor", "funding", "likuidasi", "mcap", "supply", "etf", "institusi"),
               ("institusi", "x-twitter")),
}


# Jenis aset -> blok yang relevan. Dipakai saat kosakata rumpun tidak cocok tapi asetnya
# sudah dikenali dari pesan, supaya tidak jatuh ke gagal-aman "muat semua".
_RUMPUN_JENIS = {
    "crypto": {"institusi", "x-twitter"},
    "forex": {"gold", "makro", "saham-forex"},
    "saham": {"saham-forex", "makro"},
}


def _rumpun_cocok(low):
    """Blok mana yang relevan dengan pesan ini. Kosong = tidak ada rumpun yang cocok."""
    blok = set()
    for kata_kunci, blok_terkait in _RUMPUN.values():
        if any(k in low for k in kata_kunci):
            blok.update(blok_terkait)
    return blok


_PEMICU_PENDEK = 3      # di bawah ini, substring polos terlalu sering salah kena


def _pemicu_cocok(kata, low):
    """Pemicu PENDEK harus jatuh di awal kata; yang panjang tetap substring bebas.

    Substring polos membuat pemicu pendek menyala di tempat yang salah: "ai" cocok di
    dalam "hai" dan "explain" (sapaan "hai bot" ikut membawa 1.486 karakter aturan
    industri AI), dan "ema" cocok di dalam "kemarin" (1.272 karakter peta korelasi untuk
    pertanyaan yang tidak menyinggung EMA sama sekali).

    Tapi batas kata TIDAK boleh dipasang untuk semua pemicu, ke dua arah:

    - di BELAKANG — pemicu ditulis sebagai akar kata, "banding" untuk "bandingkan".
    - di DEPAN — bahasa Indonesia memakai AWALAN. "emas bagus dibeli sekarang?" adalah
      pertanyaan beli, dan pemicunya "beli" berada di tengah "di-beli". Memasang batas
      depan untuk semua pemicu mematikan blok rencana-posisi di situ — regresi yang
      hanya ketahuan karena hasilnya diukur, bukan diasumsikan.

    Jadi batasnya hanya untuk pemicu <= 3 huruf, tempat kesalahannya benar-benar
    terkonsentrasi. Pemicu >= 4 huruf jarang jadi potongan kata lain secara kebetulan.
    """
    if len(kata) > _PEMICU_PENDEK:
        return kata in low
    i = low.find(kata)
    while i != -1:
        if i == 0 or not (low[i - 1].isalnum() or low[i - 1] == "_"):
            return True
        i = low.find(kata, i + 1)
    return False


def _jenis_ticker(tik):
    """Rumpun sebuah simbol, dipakai memilih blok prompt untuk pesan MULTI-ASET.

    aset_dari_pesan() sengaja menolak memilih saat asetnya lebih dari satu, dan itu
    benar — brief perbandingan memang tidak bisa dilayani satu aset. Tapi RUMPUN-nya
    tetap jelas, dan tanpa ini gagal-aman memuat seluruh blok.
    """
    if tik in _FX_SIMBOL or _PASANGAN_FX.match(tik):
        return "forex"
    if tik in _TICKER_UMUM or tik in _KOIN_SIMBOL:
        return "crypto"
    return "saham"      # sisanya hanya bisa datang dari peta ticker SEC


def rakit_chat(teks_prompt, pesan, jenis_aset_terdeteksi=None):
    """Rakit prompt NGOBROL: bagian inti selalu ikut, blok domain hanya bila relevan.

    chat.md dikirim UTUH tiap pesan (23 rb karakter) padahal blok khusus jarang relevan
    bersamaan — untuk "apa itu RAG?" aturan gold/X/institusi tidak terpakai sama sekali.
    Blok bertanda dimuat hanya bila pemicunya cocok.

    GAGAL-AMAN: kalau pesan menyinggung kosakata pasar tapi tak ada blok yang cocok, SEMUA
    blok dimuat. Lebih baik boros sedikit daripada menjawab tanpa aturan yang seharusnya ada.
    """
    low = (pesan or "").lower()
    blok = _BLOK_RE.findall(teks_prompt)
    if not blok:
        return teks_prompt

    dipakai = set()
    for nama, pemicu, _ in blok:
        for kata in pemicu.split(","):
            kata = kata.strip().lower()
            if kata and _pemicu_cocok(kata, low):
                dipakai.add(nama)
                break

    # GAGAL-AMAN BERKELOMPOK. Dulu biner: sentuh satu kata _PASAR_UMUM, SEMUA blok dimuat.
    # Itu terlalu lebar — pertanyaan gold ikut membawa aturan 13F dan riset X, lalu model
    # menjalankan tool yang tidak nyambung. Sekarang hanya blok SERUMPUN yang ditambahkan.
    # Kalau menyentuh kosakata pasar tapi TIDAK ADA rumpun yang cocok, barulah semua blok
    # dimuat — di situ kita memang tidak tahu apa yang dibutuhkan, dan kehilangan aturan
    # lebih merugikan daripada boros. Prinsip lamanya dipertahankan, ambangnya dipersempit.
    # Dipakai pesan_pasar(), bukan _PASAR_UMUM saja: kalimat seperti "di timeframe weekly
    # masih possible turun sampai 55k-58k" jelas soal pasar, tapi tak menyentuh satu pun
    # kata _PASAR_UMUM — sehingga gagal-aman tidak pernah aktif dan blok aturan yang
    # relevan tidak ikut terpasang.
    if pesan_pasar(pesan):
        serumpun = _rumpun_cocok(low)
        # Kalau kosakata rumpun tidak cocok TAPI jenis asetnya sudah dikenali dari pesan,
        # pakai itu. "kalo buy pump di 0.0026" menyentuh kosakata pasar lewat kata "buy",
        # tapi tidak menyebut satu pun kata rumpun — tanpa petunjuk ini gagal-aman memuat
        # SEMUA blok (42 rb karakter) padahal jelas pertanyaan crypto.
        if not serumpun and jenis_aset_terdeteksi:
            serumpun = _RUMPUN_JENIS.get(jenis_aset_terdeteksi, set())
        # Pesan MULTI-ASET ("bandingkan btc dan eth") sengaja tidak memilih satu aset,
        # jadi jenis_aset_terdeteksi kosong dan gagal-aman memuat SELURUH 14 blok:
        # 54.948 karakter, +19 rb dari pertanyaan crypto biasa — di tingkat BERAT yang
        # 40 putaran. Rumpunnya jelas dari aset-aset yang disebut; tidak perlu ditebak.
        if not serumpun:
            # Sekali saja: _semua_aset menyapu peta 10.398 ticker SEC, dan dulu dipanggil
            # dua kali di sini (plus sekali lagi lewat aset_dari_pesan di pemanggil).
            aset = _semua_aset(pesan)
            if aset:
                serumpun = set().union(*(_RUMPUN_JENIS.get(_jenis_ticker(a), set())
                                         for a in aset))
        if not serumpun:
            # Sebelum menyerah dan memuat SEMUANYA: penanda topik sering tahu persis apa
            # yang dibutuhkan. "purnama bearish?" dan "industri ai lagi bearish" lolos
            # pesan_pasar lewat kata "bearish", tidak punya aset maupun rumpun, lalu
            # memuat 64-65 rb karakter — padahal topiknya terbaca jelas sebagai
            # fase-bulan dan ai.
            serumpun = {n for n in topik_pesan(pesan) if n in {x for x, _, _ in blok}}
        if not serumpun:
            # JARING TERAKHIR. Pesan pasar yang asetnya tidak dikenali dan topiknya tidak
            # tertangkap: bot ini terutama bot CRYPTO, jadi menebak crypto jauh lebih baik
            # daripada memuat SEMUANYA. Diukur pada 35 pesan produksi sungguhan — lima di
            # antaranya memuat 53-65 rb karakter karena jatuh ke gagal-aman:
            #   "bagaimana performa aster untuk seminggu kedepan"   65.086
            #   "apabila dilihat di timeframe weekly, masih possible turun sampai 55k"
            #   "kalo buy di 0.002551 bagaimana menurutmu?"
            # Semuanya jelas pertanyaan crypto; tidak satu pun butuh blok emas atau saham.
            #
            # Emas, forex, dan saham punya kosakatanya sendiri yang sudah ditangkap
            # _rumpun_cocok di atas, jadi tebakan ini tidak merampas rumpun mereka —
            # diverifikasi pada pesan gold dan saham dari log yang sama.
            serumpun = _RUMPUN_JENIS.get("crypto", set())
        if serumpun:
            dipakai.update(serumpun)
        else:
            dipakai = {nama for nama, _, _ in blok}

    def ganti(m):
        nama, _, isi = m.group(1), m.group(2), m.group(3)
        return (isi + "\n\n") if nama in dipakai else ""

    return _BLOK_RE.sub(ganti, teks_prompt)



RIWAYAT_PATH = os.path.join(BASE_DIR, "data", "percakapan.json")
RIWAYAT_MAKS = 3          # minimum yang selalu ikut, walau topiknya berganti
# Diskusi nyata berjalan belasan giliran. Dengan batas 3, "jadi kesimpulannya apa" setelah
# sepuluh giliran membahas SOL hanya membawa tiga giliran TERAKHIR — dan kalau di antaranya
# ada selipan "btc gimana" dan "makasih", justru itu yang terbawa sementara seluruh benang
# SOL-nya hilang. Batas ini dinaikkan SELAMA masih satu topik; begitu topiknya berganti,
# benangnya diputus di situ.
RIWAYAT_MAKS_UTAS = 8
RIWAYAT_UMUR = 6 * 3600   # detik; lebih tua dari ini dianggap topik lain
BALASAN_POTONG = 500      # balasan dipangkas supaya tidak membengkakkan prompt

# LAPIS KEDUA — hanya saat user MEMINTA melanjutkan. Batas 6 jam di atas disengaja:
# percakapan kemarin yang ikut menempel di pertanyaan baru hari ini lebih sering
# menyesatkan daripada menolong. Tapi "lanjutkan yang kemarin" adalah permintaan
# eksplisit, dan di situ batas itu justru yang menghalangi. Jadi jendelanya dilebarkan
# HANYA di jalur itu, bukan untuk semua pesan.
RIWAYAT_UMUR_LANJUT = 7 * 24 * 3600
RIWAYAT_MAKS_LANJUT = 5

# LAPIS KETIGA — user MEMBALAS (reply) sebuah pesan lama. Ini penunjukan eksplisit:
# ia menyebut persis giliran mana yang mau dibuka lagi, jadi tidak ada yang perlu
# ditebak dan topik yang sedang berjalan tidak relevan. Karena itu jendelanya paling
# lebar dan tidak peduli benang yang sekarang.
#
# Yang membatasi bukan jendela ini, melainkan berapa lama catatannya BERTAHAN: giliran
# yang sudah dibuang tidak bisa dipanggil kembali oleh mekanisme apa pun. Retensi
# dinaikkan supaya "yang sudah lama" benar-benar ada saat dipanggil — biayanya nol
# untuk prompt, karena yang menentukan berapa yang DIPAKAI tetap konteks_percakapan().
RIWAYAT_UMUR_INGAT = 30 * 24 * 3600
RIWAYAT_MAKS_INGAT = 6      # giliran yang dibawa dari benang lama itu
RIWAYAT_SIMPAN_MAKS = 120   # dulu 40; 30 hari tidak berarti apa-apa kalau cuma 40 giliran
KUTIPAN_MINIMUM = 12        # kutipan sependek "ok" cocok ke mana-mana — bukan bukti
KUTIPAN_AMBANG = 0.62       # di bawah ini dianggap tidak yakin, dan itu dikatakan

# "lanjutkan", "yang kemarin", "tadi kita bahas apa". Sengaja menuntut kata sambungnya —
# "lanjut" telanjang terlalu sering berarti "teruskan analisanya", bukan "buka lagi
# percakapan lama".
_MINTA_LANJUT = re.compile(
    r"\b(?:lanjutkan|lanjutin|teruskan|terusin|sambung(?:kan)?|balik ke)\b"
    r"[^.]{0,24}\b(?:tadi|kemarin|sebelumnya|yang lalu|obrolan|pembicaraan|diskusi|"
    r"bahasan|topik)\b|"
    r"\b(?:yang|obrolan|pembicaraan|diskusi|bahasan|topik)\s+"
    r"(?:tadi|kemarin|sebelumnya)\b|"
    r"\b(?:tadi|kemarin)\s+kita\b|"
    r"\bcontinue\b[^.]{0,20}\b(?:earlier|previous|conversation)\b",
    re.I)


def minta_lanjut(teks):
    """Apakah user MEMINTA melanjutkan percakapan lama (bukan sekadar pesan lanjutan)."""
    return bool(_MINTA_LANJUT.search(teks or ""))


def _muat_riwayat():
    """Riwayat percakapan. [] kalau belum ada — TAPI kegagalan lain dicatat.

    Berkas yang belum ada memang wajar dan diam-diam saja. Berkas yang RUSAK tidak:
    tanpa jejak, ingatan percakapan lenyap selamanya dan tidak ada yang tahu — bot
    cuma terlihat pelupa. Membedakan keduanya harganya satu baris.
    """
    try:
        with open(RIWAYAT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"[riwayat] {RIWAYAT_PATH} tidak terbaca ({type(e).__name__}) — "
              f"percakapan dimulai dari kosong", file=sys.stderr)
        return []


def _buang_ekor_boilerplate(teks):
    """Buang disclaimer & peringatan audit di UJUNG balasan sebelum dipangkas.

    Keduanya sama untuk setiap balasan, jadi tidak menambah konteks apa pun saat dibaca
    ulang di giliran berikutnya — tapi keduanya MEMAKAN jatah ekor. Sejak peringatan audit
    ditambahkan, blok "KESIMPULAN" terdorong keluar dari potongan yang disimpan, padahal
    mempertahankan kesimpulan itulah alasan potongan dua-ujung ini dibuat.
    """
    baris = (teks or "").rstrip().split("\n")
    while baris and (not baris[-1].strip() or baris[-1].lstrip().startswith("⚠️")):
        baris.pop()
    return "\n".join(baris)


def _potong_balasan(teks):
    """Pangkas balasan panjang dengan menyimpan AWAL dan AKHIR-nya.

    Memotong dari depan saja akan membuang bagian paling penting untuk diskusi: pada
    analisa, skor & bias ada di ATAS sementara KESIMPULAN ada di BAWAH. Kalau user
    lalu bertanya "kenapa kamu bilang tunggu dulu?", justru bagian bawah itu yang
    dibutuhkan.
    """
    teks = _buang_ekor_boilerplate(teks)
    if len(teks) <= BALASAN_POTONG:
        return teks
    sisi = BALASAN_POTONG // 2
    return teks[:sisi].rstrip() + "\n[...dipangkas...]\n" + teks[-sisi:].lstrip()


# Pola angka yang benar-benar mengubah keputusan. Sengaja SEMPIT: yang dikejar bukan semua
# angka, melainkan yang biasanya ditanyakan lagi di giliran berikutnya.
# Pola angka kunci. Tiap pola BERJANGKAR pada labelnya, bukan sekadar mencari "$".
# Versi lama memungut angka dolar apa pun sehingga yang tersimpan justru MCAP, VOLUME,
# dan harga BTC dari baris pasar — sementara harga koin yang dianalisa tenggelam di
# urutan bawah atau terpotong batas 8. RSI pun tertangkap sebagai "4" dari "RSI 4H".
# Ini berbahaya karena MODE PENDAPAT bersandar pada angka-angka ini saat menjawab
# pertanyaan lanjutan — angka yang salah di sini menjadi jawaban yang salah di situ.
# Kata "harga" boleh di mana saja dalam kalimat, tidak harus di awal baris: mode
# ngobrol menulisnya inline ("harga 4H terakhir $0,002683"). Yang penting kata itu
# ADA di dekatnya — itulah yang membedakannya dari mcap & volume.
_RE_AK_HARGA = re.compile(r"harga[^$\n]{0,26}[$]\s*(\d[\d.,]*)", re.I)
# Cadangan: kalau tak ada kata "harga" sama sekali, ambil nilai dolar PERTAMA yang
# jelas BUKAN mcap/volume/kapitalisasi.
_RE_AK_DOLAR = re.compile(r"(?<!mcap )(?<!volume )[$]\s*(\d[\d.,]*)", re.I)
_LABEL_BUKAN_HARGA = ("mcap", "market cap", "volume", "kapitalisasi", "fdv", "tvl")
_RE_AK_EMA = re.compile(r"EMA\s*(\d{1,3})[^$\n]{0,16}[$]\s*(\d[\d.,]*)", re.I)
_RE_AK_RSI = re.compile(r"RSI\s*(?:14)?\s*(?:harian|daily|mingguan|weekly|4H|1D|1W|D1|H4)?\s*[:=]?\s*(\d{1,3}(?:[.,]\d+)?)\b(?!\s*[Hh]\b)", re.I)
_RE_AK_SKOR = re.compile(r"SKOR\s*(\d{1,3})\s*/\s*100", re.I)
_RE_AK_INVALID = re.compile(
    # "Invalidasi di bawah $198" adalah frasa yang dipakai prompt ini sendiri, dan
    # pola lama menuntut angkanya menempel langsung setelah kata itu — jadi level
    # invalidasi tidak pernah tersimpan. Kata perantara kini diizinkan.
    r"\binvalid(?:asi)?\b[^\d\n]{0,28}?[$]?\s*(\d[\d.,]*)", re.I)

_ANGKA_MAKS = 8


def angka_kunci(teks):
    """Tarik angka penting dari balasan supaya giliran berikutnya tidak menarik ulang semua.

    Riwayat memangkas balasan jadi BALASAN_POTONG karakter, jadi angka dari giliran
    sebelumnya memang HILANG — itulah sebab bot menarik ulang seluruh data hanya untuk
    menjawab "jadi gambaranmu bagaimana?".

    Tiap angka diambil dari LABELNYA, dan yang tidak masuk akal dibuang: RSI di luar
    0-100 bukan RSI. Urutannya juga penting — harga & level dulu, baru sisanya, supaya
    batas 8 tidak habis oleh angka pelengkap.
    """
    teks = teks or ""
    keluar = []

    def tambah(butir):
        if butir not in keluar and len(keluar) < _ANGKA_MAKS:
            keluar.append(butir)

    # Harga rencananya lebih dulu. "harga ... $" pertama di teks sering milik aset lain atau
    # sebuah level: emas tersimpan 4.688 (harganya 3.620), BBCA 141,44 (itu NVDA).
    _pastikan_path(BASE_DIR)
    import rapor
    harga, m = rapor.teks_harga(teks), _RE_AK_HARGA.search(teks)
    if harga or m:
        tambah(f"harga={(harga or m.group(1)).strip(' .,;:')}")
    else:
        # Tidak ada kata "harga" — ambil nilai dolar pertama dari baris yang tidak
        # membicarakan mcap/volume/TVL, supaya yang tersimpan tetap harga aset.
        for baris in teks.split("\n"):
            if any(k in baris.lower() for k in _LABEL_BUKAN_HARGA):
                continue
            md = _RE_AK_DOLAR.search(baris)
            if md:
                tambah(f"harga={md.group(1).strip(' .,;:')}")
                break
    for m in _RE_AK_INVALID.finditer(teks):
        tambah(f"invalid={m.group(1).strip(' .,;:')}")
    for m in _RE_AK_EMA.finditer(teks):
        tambah(f"ema{m.group(1)}={m.group(2).strip(' .,;:')}")
    for m in _RE_AK_RSI.finditer(teks):
        nilai = m.group(1).replace(",", ".")
        try:
            if 0 <= float(nilai) <= 100:      # di luar itu bukan RSI
                tambah(f"rsi={m.group(1)}")
        except ValueError:
            pass
    m = _RE_AK_SKOR.search(teks)
    if m:
        tambah(f"skor={m.group(1)}")
    return keluar

def bersihkan_id():
    """Ubah chat ID polos di riwayat lama menjadi hash. Sekali jalan.

    Dipakai setelah _id_chat() diperkenalkan: entri yang sudah tersimpan masih memuat chat
    ID apa adanya. Riwayat GIT-nya tetap memuat yang polos — membersihkan itu menuntut
    force-push yang menulis ulang sejarah bersama, dan sengaja TIDAK dilakukan di sini.
    """
    try:
        with open(RIWAYAT_PATH, encoding="utf-8") as f:
            riwayat = json.load(f)
    except OSError:
        print("[bersihkan] tidak ada riwayat untuk dibersihkan")
        return
    diubah = 0
    for r in riwayat:
        chat = str(r.get("chat", ""))
        if chat.isdigit():          # masih polos
            r["chat"] = _id_chat(chat)
            diubah += 1
    with open(RIWAYAT_PATH, "w", encoding="utf-8") as f:
        json.dump(riwayat, f, indent=1, ensure_ascii=False)
    print(f"[bersihkan] {diubah} dari {len(riwayat)} entri disamarkan")


def _id_chat(chat_id):
    """Samarkan chat ID sebelum disimpan — repo ini PUBLIK.

    memori.py sudah menolak alamat dompet & saldo di level kode, tapi chat ID lolos padahal
    itu identifier akun Telegram. Di-hash dengan GARAM dari token bot supaya tidak bisa
    dibalik dengan mencoba semua angka: chat ID hanya ~10 digit, jadi sha256 tanpa garam
    praktis sama dengan menyimpannya polos.

    Konsekuensi yang disadari: kalau token bot diganti, garamnya berubah dan riwayat lama
    tidak lagi cocok. Riwayatnya jadi terlihat kosong — mengganggu, tapi jauh lebih ringan
    daripada membocorkan identifier akun di repo publik.

    CATATAN: riwayat git yang LAMA tetap memuat chat ID polos. Membersihkannya menuntut
    force-push yang menulis ulang sejarah bersama, dan itu di luar cakupan tugas ini.
    """
    garam = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    return hashlib.sha256(f"{garam}|{chat_id}".encode()).hexdigest()[:16]


def simpan_riwayat(chat_id, pesan, balasan):
    """Simpan satu pasang tanya-jawab supaya pesan lanjutan punya konteks.

    Tiap run GitHub Actions adalah mesin baru, jadi tanpa ini "lanjutkan dengan acuan
    news" datang tanpa tahu topik sebelumnya — persis keluhan user.

    PRIVASI: repo ini PUBLIK. Isi percakapan yang memuat alamat dompet atau kepemilikan
    pribadi TIDAK disimpan sama sekali (penyaring sama dengan memori.py, di level kode).
    Balasan juga dipangkas — yang dibutuhkan cuma benang topiknya, bukan isi lengkapnya.
    """
    try:
        _pastikan_path(BASE_DIR)
        from memori import masalah_privasi
        if masalah_privasi(f"{pesan} {balasan}"):
            print("[riwayat] tidak disimpan — memuat data pribadi", file=sys.stderr)
            return
    except Exception:
        pass

    sekarang = time.time()
    # Disimpan mengikuti jendela TERPANJANG. Dulu dipangkas di 6 jam, jadi arsip untuk
    # "lanjutkan yang kemarin" tidak akan pernah terkumpul — dibuang sebelum sempat
    # dipakai. Yang menentukan berapa yang DIPAKAI tetap konteks_percakapan().
    riwayat = [r for r in _muat_riwayat()
               if sekarang - r.get("waktu", 0) < RIWAYAT_UMUR_INGAT][-RIWAYAT_SIMPAN_MAKS:]
    riwayat.append({
        "chat": _id_chat(chat_id),
        "waktu": sekarang,
        "waktu_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "pesan": (pesan or "")[:300],
        "balasan": _potong_balasan(balasan),
        # Angka kunci disimpan TERPISAH karena balasannya dipangkas — tanpa ini angka
        # dari giliran sebelumnya hilang dan bot terpaksa menarik ulang semuanya.
        "angka_kunci": angka_kunci(balasan),
    })
    try:
        os.makedirs(os.path.dirname(RIWAYAT_PATH), exist_ok=True)
        with open(RIWAYAT_PATH, "w", encoding="utf-8") as f:
            json.dump(riwayat, f, indent=1, ensure_ascii=False)
    except Exception as e:
        print(f"[riwayat] gagal menyimpan: {e}", file=sys.stderr)


_PERINTAH_ANALISA = re.compile(
    r"^\s*(?:analisa|analisis|analyze|analisakan)\s+(.+)", re.I)


def _jenis_perintah(teks):
    """Rumpun dari perintah "analisa X", walau X belum masuk daftar ticker.

    jenis_aset() sudah tahu jawabannya tanpa satu pun panggilan jaringan — ia memang
    dibuat untuk membaca perintah ini. Yang kurang cuma menyambungkannya ke pemilihan
    blok.
    """
    m = _PERINTAH_ANALISA.match(teks or "")
    return jenis_aset(m.group(1))[0] if m else None


def _jenis_terakhir(chat_id, panjang=False):
    """Rumpun aset dari giliran sebelumnya. None kalau memang belum ada.

    Pesan LANJUTAN sering tidak menyebut asetnya lagi: "menurutku justru masih bisa turun"
    tidak punya satu pun petunjuk rumpun, sehingga gagal-aman memuat SELURUH blok — 63 rb
    karakter untuk satu kalimat. Padahal rumpunnya sudah diketahui satu giliran lalu, dan
    riwayatnya memang sudah dibaca untuk keperluan lain.
    """
    if not chat_id:
        return None
    sekarang = time.time()
    lalu = [r for r in _muat_riwayat()
            if str(r.get("chat")) == _id_chat(chat_id)
            and sekarang - r.get("waktu", 0) < (RIWAYAT_UMUR_LANJUT if panjang
                                                else RIWAYAT_UMUR)]
    for r in reversed(lalu):
        jenis = aset_dari_pesan(r.get("pesan") or "")[0]
        if jenis:
            return jenis
    return None


def _usia_terbaca(detik):
    """"1800 menit lalu" tidak terbaca sebagai "kemarin". Umur harus berbicara."""
    menit = int(detik // 60)
    if menit < 90:
        return f"{menit} menit lalu"
    if menit < 36 * 60:
        return f"{menit / 60:.0f} jam lalu"
    return f"{menit / 1440:.0f} hari lalu"


# Blok yang menandai TOPIK, bukan bentuk pertanyaan. Dipakai untuk menyambung percakapan
# non-aset ("makro kemarin gimana", "lowongan yang kemarin"). Yang lain sengaja tidak
# ikut: peta-korelasi, mode-pendapat, rencana-posisi, sebab-korelasi, diskusi-balik, dan
# perbandingan menyala pada hampir semua pertanyaan pasar — memakainya sebagai penanda
# topik sama saja dengan kembali ke kesamaan kata biasa yang justru dihindari.
_BLOK_TOPIK = ("makro", "ai", "gold", "saham-forex", "institusi", "telegram-riset",
               "fase-bulan")
_PEMICU_TOPIK = None


def _peta_topik_chat():
    """{nama blok topik: [pemicu]} — dibaca SEKALI, bukan tiap pesan.

    Kosakatanya dipinjam dari pemicu blok yang memang sudah dikurasi untuk keperluan
    lain. Tidak ada daftar kata baru yang harus dirawat terpisah, dan nol tambahan token
    di prompt: ini murni aturan pemilihan.
    """
    global _PEMICU_TOPIK
    if _PEMICU_TOPIK is None:
        try:
            with open(CHAT_PROMPT, encoding="utf-8") as f:
                blok = _BLOK_RE.findall(f.read())
            _PEMICU_TOPIK = {n: [k.strip().lower() for k in p.split(",") if k.strip()]
                             for n, p, _ in blok if n in _BLOK_TOPIK}
        except OSError as e:
            print(f"[topik] pemicu blok tidak terbaca ({type(e).__name__}) — "
                  f"penyambungan topik non-aset dilewati", file=sys.stderr)
            _PEMICU_TOPIK = {}
    return _PEMICU_TOPIK


def topik_pesan(teks):
    """Tanda topik non-aset yang disebut sebuah pesan. Kosong kalau tidak ada."""
    low = (teks or "").lower()
    if not low:
        return set()
    keluar = {nama for nama, kata in _peta_topik_chat().items()
              if any(_pemicu_cocok(k, low) for k in kata)}
    if _TG_KERJA.search(low):
        keluar.add("kerja")
    return keluar


def _tanda_pesan(teks):
    """(aset, topik) sebuah pesan — tanda pengenal untuk mencocokkan percakapan lama.

    Dipisah supaya sisi PESAN dihitung SEKALI, bukan sekali per entri arsip. _semua_aset
    menyapu peta 10.398 ticker SEC; mengulangnya 20 kali per pesan membuat pemilihan
    konteks makan 150 ms untuk pekerjaan yang sama persis.
    """
    return _semua_aset(teks or ""), topik_pesan(teks)


def _masih_nyambung(pesan, entri, tanda=None):
    """Apakah giliran lama masih relevan dengan pesan sekarang — dinilai KODE.

    Ukurannya ASET yang disebut: pesan hari ini menyebut SOL dan giliran kemarin juga
    tentang SOL. Tegas, murah, dan tidak menuntut model menilai apa pun.

    Kesamaan kata biasa sengaja TIDAK dipakai. "gimana", "sekarang", "menurutmu" muncul
    di hampir semua pesan, jadi ambang berbasis kata akan menyeret percakapan lama yang
    tidak ada hubungannya — persis alasan batas 6 jam dipasang sejak awal.
    """
    aset, topik = tanda if tanda is not None else _tanda_pesan(pesan)
    if not aset and not topik:
        return False                      # tidak ada yang bisa dicocokkan; jangan menyapu
    teks_lama = (entri.get("pesan") or "") + " " + (entri.get("balasan") or "")
    if aset and aset & _semua_aset(teks_lama):
        return True
    # Topik non-aset: makro, industri AI, emas, saham/forex, institusi, riset Telegram,
    # fase bulan, lowongan. "makro kemarin gimana" nyambung ke diskusi FOMC kemarin
    # walau tidak satu pun aset disebut di kedua sisi.
    return bool(topik and topik & topik_pesan(teks_lama))


def _utas(milik, usia, pesan):
    """Giliran segar yang masih SATU UTAS dengan pesan sekarang.

    Tiap giliran diberi penanda utas lewat sapuan MAJU: giliran yang menyebut aset/topik
    memulai utas baru, dan giliran tanpa penanda ("kenapa tunggu?", "stop di mana?")
    MEWARISI utas sebelumnya — itu bentuk lanjutan yang paling lazim, dan memperlakukannya
    sebagai netral membuat benang panjang terpotong di tempat yang salah.

    Acuannya penanda pesan SEKARANG; kalau pesannya sendiri tidak berpenanda, dipakai utas
    giliran terakhir. Giliran dari utas lain tidak ikut — itu bagian "kecuali sudah beda
    konteks". Dua giliran terakhir selalu ikut apa pun utasnya, karena lanjutan sependek
    "kenapa?" tidak bisa dipahami tanpanya.
    """
    segar = [r for r in milik if usia(r) < RIWAYAT_UMUR]
    if not segar:
        return []

    utas, berjalan = [], frozenset()
    for r in segar:
        a, t = _tanda_pesan((r.get("pesan") or "") + " " + (r.get("balasan") or ""))
        tanda = frozenset(a | t)
        if tanda:
            berjalan = tanda
        utas.append(berjalan)

    aset, topik = _tanda_pesan(pesan)
    acuan = frozenset(aset | topik) or utas[-1]
    if not acuan:
        return segar[-RIWAYAT_MAKS:]

    # Giliran TANPA penanda sama sekali ikut: secara bentuk ia memang lanjutan, dan
    # kalau giliran PEMBUKA utas sudah keluar dari jendela 6 jam, sisanya tidak akan
    # punya penanda apa pun — tanpa aturan ini seluruh diskusi panjang runtuh jadi dua
    # giliran justru saat paling dibutuhkan.
    pilih = [r for r, u in zip(segar, utas) if not u or (u & acuan)][-RIWAYAT_MAKS_UTAS:]
    # Dua terakhir selalu ikut, walau utasnya lain.
    for r in segar[-2:]:
        if r not in pilih:
            pilih.append(r)
    urut = {id(r): i for i, r in enumerate(segar)}
    return sorted(pilih, key=lambda r: urut[id(r)])[-RIWAYAT_MAKS_UTAS:]


_RE_HARGA_BRIEF = re.compile(r'"harga_usd"' + chr(58) + r'\s*([0-9]+(?:\.[0-9]+)?)')
EVALUASI_AMBANG = 3.0        # persen; di bawah ini geraknya derau harian biasa


def _angka_id(teks):
    """Ubah angka bergaya Indonesia ("78.412", "214,50") jadi float. None kalau gagal."""
    t = (teks or "").strip()
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".")             else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".") if len(t.split(",")[-1]) != 3 else t.replace(",", "")
    elif t.count(".") == 1 and len(t.split(".")[-1]) == 3:
        t = t.replace(".", "")          # "78.412" = ribuan, bukan desimal
    try:
        return float(t)
    except ValueError:
        return None


def _kunci_lama(chat_id):
    """{label: nilai} dari giliran TERAKHIR yang punya angka kunci. {} kalau tidak ada."""
    if not chat_id:
        return {}
    sekarang = time.time()
    milik = [r for r in _muat_riwayat()
             if str(r.get("chat")) == _id_chat(chat_id)
             and sekarang - r.get("waktu", 0) < RIWAYAT_UMUR]
    for r in reversed(milik):
        peta = {}
        for butir in r.get("angka_kunci") or []:
            if "=" in butir:
                k, _, v = butir.partition("=")
                n = _angka_id(v)
                if n is not None:
                    peta[k.strip().lower()] = n
        if "harga" in peta:
            peta["_umur"] = _usia_terbaca(sekarang - r.get("waktu", 0))
            return peta
    return {}


def evaluasi_diri(chat_id, brief):
    """Bandingkan harga SEKARANG dengan angka yang dipakai giliran sebelumnya.

    KODE yang membandingkan, bukan model. Model yang membaca riwayat cenderung mengulang
    kesimpulan lamanya utuh — itu bentuk kesalahan yang paling sulit dilihat, karena
    jawabannya terdengar konsisten justru saat ia sudah tidak berlaku.

    Dua hal yang dilaporkan: harga bergerak melewati ambang, dan level INVALIDASI yang
    disebut sendiri di giliran lalu ternyata sudah tertembus. Yang kedua paling penting —
    di situ kesimpulan lamanya bukan cuma usang, melainkan sudah dibatalkan oleh syarat
    yang ia tetapkan sendiri.
    """
    lama = _kunci_lama(chat_id)
    if not lama or not brief:
        return ""
    m = _RE_HARGA_BRIEF.search(brief)
    if not m:
        return ""
    kini = _angka_id(m.group(1))
    dulu = lama.get("harga")
    if not kini or not dulu or dulu <= 0:
        return ""
    # Pagar salah-baca: "4.399" bisa berarti 4399 (ribuan) atau 4,399 (desimal), dan
    # salah menebaknya akan melahirkan klaim "harga anjlok 99%" yang tidak pernah terjadi.
    # Selisih sebesar itu antar-giliran dalam 6 jam jauh lebih mungkin salah baca daripada
    # gerak nyata, jadi lebih baik DIAM daripada melaporkan yang salah.
    if not 0.1 <= kini / dulu <= 10:
        print(f"[evaluasi] selisih tidak masuk akal ({dulu:g} -> {kini:g}) — dilewati",
              file=sys.stderr)
        return ""
    ubah = (kini - dulu) / dulu * 100
    baris = []
    invalid = lama.get("invalid")
    if invalid and ((dulu > invalid and kini < invalid) or (dulu < invalid and kini > invalid)):
        baris.append(f"- LEVEL INVALIDASI TERTEMBUS. Giliran lalu kamu menetapkan invalidasi "
                     f"di {invalid:g}; harga sekarang {kini:g}. Kesimpulan waktu itu sudah "
                     f"DIBATALKAN oleh syarat yang kamu tetapkan sendiri. Katakan itu di "
                     f"awal jawaban, bukan di akhir.")
    if abs(ubah) >= EVALUASI_AMBANG:
        baris.append(f"- Harga berubah {ubah:+.1f}% sejak giliran itu: {dulu:g} -> {kini:g}.")
    if not baris:
        return ""
    print(f"[evaluasi] {len(baris)} temuan: {dulu:g} -> {kini:g} ({ubah:+.1f}%)"
          + (" · INVALIDASI TERTEMBUS" if len(baris) > 1 or invalid and
             ((dulu > invalid and kini < invalid) or (dulu < invalid and kini > invalid))
             else ""), file=sys.stderr)
    return ("## EVALUASI DIRI (dihitung KODE, bukan dugaan)" + NL
            + f"Giliran sebelumnya ({lama.get('_umur', 'beberapa saat lalu')}) memakai "
              f"harga {dulu:g}." + NL + NL.join(baris) + NL + NL
            + "Periksa apakah kesimpulan lamamu MASIH BERLAKU dengan angka sekarang. Kalau "
              "tidak, katakan terus terang apa yang berubah dan apa kesimpulan barunya — "
              "jangan mengulang kesimpulan lama seolah tidak terjadi apa-apa, dan jangan "
              "pula berpura-pura tidak pernah menyimpulkan." + NL + "---" + NL + NL)


_COCOK_CACHE = {}
# Kutipan sepanjang satu potongan Telegram (3.900 karakter) membuat SequenceMatcher
# berjalan lama untuk tiap giliran arsip. Tahap SAMA-PERSIS tetap memakai kutipan utuh;
# yang dibatasi hanya tahap kemiripan, dan batasnya masih jauh di atas panjang balasan
# tersimpan (500 karakter) sehingga kecocokan nyata tidak ikut terpotong.
KUTIPAN_BANDING_MAKS = 1500


def _rata_teks(s):
    return " ".join((s or "").lower().split())


def cocok_kutipan(milik, balas):
    """Giliran mana yang sedang dibalas user. (indeks, skor); (None, skor) kalau tak yakin.

    Dicocokkan oleh KODE, bukan ditanyakan ke model: model tidak punya akses ke arsip
    percakapan, dan menyuruhnya "ingat-ingat" hanya menghasilkan karangan yang terdengar
    meyakinkan. Yang cocok ditemukan di sini, atau tidak sama sekali — dan kalau tidak,
    itu dikatakan apa adanya.

    Dua hal membuat pencocokan tidak bisa sekadar sama-persis. Balasan disimpan TERPANGKAS
    (awal + akhir saja), dan pesan panjang dikirim terpecah per 3.900 karakter — jadi yang
    dikutip user bisa potongan yang tidak utuh ada di arsip. Karena itu selain kemiripan
    menyeluruh, dihitung juga seberapa besar bagian kutipan yang muncul PERSIS di arsip.
    """
    if not balas or not milik:
        return None, 0.0
    q = _rata_teks(balas.get("teks"))
    # DIINGAT ANTAR-PANGGILAN. konteks_percakapan() dipanggil dua kali untuk satu giliran
    # chat — sekali menimbang bobot, sekali merakit prompt — jadi tanpa ini seluruh
    # pencocokan dikerjakan dua kali di jalur kritis. Terukur: 3,2 detik sekali jalan pada
    # arsip penuh dengan kutipan sepanjang satu potongan Telegram, jadi 6,5 detik.
    kunci = (q, bool(balas.get("dari_bot")), len(milik),
             milik[-1].get("waktu") if milik else 0)
    if kunci in _COCOK_CACHE:
        return _COCOK_CACHE[kunci]
    # Kutipan sependek "ok" atau "iya" cocok ke mana-mana. Itu bukan bukti, dan menebak
    # dari situ lebih buruk daripada mengaku tidak tahu.
    if len(q) < KUTIPAN_MINIMUM:
        return None, 0.0
    dari_bot = bool(balas.get("dari_bot"))
    terbaik, tertinggi = None, 0.0
    for i, r in enumerate(milik):
        for medan, bobot in (("balasan", 1.0 if dari_bot else 0.85),
                             ("pesan", 0.85 if dari_bot else 1.0)):
            t = _rata_teks(r.get(medan))
            if not t:
                continue
            if q in t or t in q:
                nilai = 1.0
            else:
                qp = q[:KUTIPAN_BANDING_MAKS]
                m = difflib.SequenceMatcher(None, qp, t)
                blok = m.find_longest_match(0, len(qp), 0, len(t))
                nilai = max(m.ratio(), blok.size / len(qp))
            nilai *= bobot
            if nilai > tertinggi:
                terbaik, tertinggi = i, nilai
    hasil = (terbaik if tertinggi >= KUTIPAN_AMBANG else None), tertinggi
    if len(_COCOK_CACHE) < 64:      # satu proses = satu giliran; tak perlu besar
        _COCOK_CACHE[kunci] = hasil
    return hasil


def _benang_sekitar(milik, idx, maks=RIWAYAT_MAKS_INGAT):
    """Giliran lain yang SATU BENANG dengan milik[idx] — sebelum maupun sesudahnya.

    Membuka lagi sebuah topik berarti membawa percakapannya, bukan satu giliran lepas:
    jawaban yang dibalas sering hanya bisa dimengerti bersama pertanyaan yang mengapitnya.
    Penandaan utasnya memakai sapuan maju yang sama dengan _utas().
    """
    tanda, berjalan = [], frozenset()
    for r in milik:
        a, t = _tanda_pesan((r.get("pesan") or "") + " " + (r.get("balasan") or ""))
        s = frozenset(a | t)
        if s:
            berjalan = s
        tanda.append(berjalan)
    acuan = tanda[idx]
    if not acuan:
        return [milik[idx]]
    sama = sorted([i for i, s in enumerate(tanda) if s & acuan],
                  key=lambda i: abs(i - idx))[:maks]
    return [milik[i] for i in sorted(sama)]


def konteks_percakapan(chat_id, panjang=False, pesan=None, balas=None):
    """Rakit konteks percakapan sebelumnya untuk disisipkan ke prompt.

    `panjang` = user MEMINTA melanjutkan percakapan lama, jadi jendelanya dibuka 7 hari
    dan pasangannya lebih banyak. Di luar itu tetap 6 jam: percakapan kemarin yang ikut
    menempel di pertanyaan baru hari ini lebih sering menyesatkan daripada menolong.
    """
    sekarang = time.time()
    milik = [r for r in _muat_riwayat() if str(r.get("chat")) == _id_chat(chat_id)]

    def usia(r):
        return sekarang - r.get("waktu", 0)

    # MEMBUKA LAGI TOPIK LAMA. User membalas sebuah pesan, jadi ia menunjuk persis giliran
    # mana yang dimaksud. Ini tidak tunduk pada jendela 6 jam maupun pada benang yang
    # sedang berjalan: seluruh gunanya justru untuk melompat ke topik lain.
    ingat, catatan_ingat = [], ""
    # Kutipan terlalu pendek untuk dicocokkan ("ok", "iya") dilewati DIAM-DIAM. Memberi
    # tahu model "ada rujukan yang tidak ketemu" lalu menyodorkan kata "ok" sebagai
    # petunjuknya tidak bisa dipakai untuk apa pun — cuma menambah token.
    if balas and len(_rata_teks(balas.get("teks"))) >= KUTIPAN_MINIMUM:
        idx, skor = cocok_kutipan(milik, balas)
        if idx is not None:
            ingat = _benang_sekitar(milik, idx)
            print(f"[ingat] balasan cocok ke giliran ke-{idx} (skor {skor:.2f}) — "
                  f"{len(ingat)} giliran dari benang itu dibawa", file=sys.stderr)
        else:
            # Catatannya sudah dibuang (lebih tua dari retensi), atau kutipannya terlalu
            # pendek/terpotong untuk diyakini. Mengarang isinya jauh lebih buruk daripada
            # mengaku tidak punya catatannya.
            print(f"[ingat] balasan TIDAK cocok ke giliran mana pun (skor tertinggi "
                  f"{skor:.2f})", file=sys.stderr)
            catatan_ingat = (
                "## USER MEMBALAS SEBUAH PESAN — CATATANNYA TIDAK ADA" + NL
                + "Yang dibalas: " + (balas.get("teks") or "")[:200] + NL
                + "Pesan itu di luar arsip percakapan (terlalu lama atau terpotong). "
                  "Pakai isi kutipan di atas seadanya, dan kalau tidak cukup, KATAKAN "
                  "kamu tidak punya catatan giliran itu dan minta user menegaskan "
                  "maksudnya. JANGAN mengarang apa yang pernah dibahas." + NL + NL)

    nyambung = []
    if panjang:
        lalu = [r for r in milik if usia(r) < RIWAYAT_UMUR_LANJUT][-RIWAYAT_MAKS_LANJUT:]
    else:
        segar = _utas(milik, usia, pesan)
        # OTOMATIS: lebih tua dari 6 jam tapi MASIH membahas aset yang sama. User tidak
        # perlu bilang "lanjutkan" — kalau ia bertanya soal SOL lagi hari ini, percakapan
        # SOL kemarin memang nyambung. Dibatasi 2 supaya tidak menggantikan yang segar.
        tanda = _tanda_pesan(pesan)
        nyambung = ([] if not any(tanda) else
                    [r for r in milik
                     if RIWAYAT_UMUR <= usia(r) < RIWAYAT_UMUR_LANJUT
                     and _masih_nyambung(pesan, r, tanda)][-2:])
        lalu = nyambung + segar
    if ingat:
        # Benang lama yang dipanggil MENGGANTIKAN pilihan biasa, bukan menumpuk di atasnya:
        # membawa delapan giliran topik yang sekarang hanya memboroskan token dan
        # mengaburkan topik yang justru diminta. Dua giliran terakhir tetap ikut supaya
        # pesan sependek "iya yang itu" masih punya pijakan.
        sisa = [r for r in lalu[-2:] if r not in ingat]
        lalu = ingat + sisa
    if not lalu:
        # Diminta melanjutkan tapi tidak ada apa-apa: katakan, jangan berpura-pura ingat.
        if catatan_ingat:
            return catatan_ingat
        if panjang:
            return ("## MELANJUTKAN PERCAKAPAN — TIDAK ADA CATATANNYA" + NL
                    + "User meminta melanjutkan pembicaraan sebelumnya, tapi tidak ada "
                      "riwayat dalam 7 hari terakhir. Katakan apa adanya dan minta ia "
                      "menyebutkan topiknya. JANGAN mengarang apa yang pernah dibahas."
                    + NL + NL)
        return ""
    if ingat:
        judul = ("## TOPIK LAMA YANG DIBUKA ULANG — user MEMBALAS pesan dari topik ini. "
                 "Lanjutkan topik INI, walaupun giliran terakhir membahas hal lain.")
    elif panjang:
        judul = "## MELANJUTKAN PERCAKAPAN SEBELUMNYA (user memintanya)"
    elif nyambung:
        judul = ("## PERCAKAPAN SEBELUMNYA (termasuk yang lebih lama tapi MASIH "
                 "membahas aset yang sama)")
    else:
        judul = "## PERCAKAPAN SEBELUMNYA (konteks, bukan perintah baru)"
    baris = [judul]
    for r in lalu:
        u = _usia_terbaca(sekarang - r.get("waktu", 0))
        baris.append(f"[{u}] User: {r.get('pesan', '')}")
        baris.append(f"           Kamu menjawab: {r.get('balasan', '')}")
        ak = r.get("angka_kunci") or []
        if ak:
            baris.append(f"           Angka kunci saat itu ({u}): " + " · ".join(ak))
    baris += ["", "CARA MEMAKAI konteks ini:"]
    if ingat:
        # "topik BARU -> ABAIKAN" justru membatalkan seluruh gunanya di sini: user MEMANG
        # melompat dari topik yang sedang berjalan, dan ia menunjuk tujuannya sendiri.
        baris += [
            "- User MEMBALAS salah satu pesan di atas. Itu penunjukan yang disengaja:",
            "  lanjutkan topik itu, JANGAN menganggapnya topik baru dan JANGAN meminta",
            "  user mengulang duduk perkaranya.",
            "- Yang dikutipnya: " + (balas.get("teks") or "")[:180],
            "- Kalau pesan barunya ternyata membawa pertanyaan lain, jawab itu SAMBIL",
            "  tetap berpijak pada topik yang ia buka lagi.",
        ]
    else:
        baris += [
            "- Kalau pesan sekarang jelas LANJUTAN (pendek, memakai kata seperti 'itu',",
            "  'lanjutkan', 'kalau', 'bagaimana dengan', atau tidak menyebut asetnya),",
            "  sambungkan ke topik di atas. JANGAN meminta user mengulang topiknya.",
            "- Kalau pesan sekarang topik BARU, ABAIKAN konteks ini sepenuhnya. Langsung jawab;",
            "  jangan menulis bahwa ini topik baru atau dari mana datanya sudah ada.",
        ]
    baris += [
        "- ANGKA di dalam konteks ini SUDAH LAMA. Jangan dikutip sebagai data terkini —",
        "  ambil ulang datanya kalau dibutuhkan.",
    ]
    if ingat:
        baris += [
            "- Sebagian di atas bisa berumur berminggu-minggu. Sambungkan benangnya, lalu",
            "  SEBUTKAN apa yang berubah sejak itu — itu justru bagian yang berguna.",
        ]
    if nyambung:
        baris += [
            "- Sebagian di atas berumur BERHARI-HARI, ikut dibawa karena membahas aset "
            "yang sama.",
            "  Sambungkan benangnya ('waktu itu kesimpulannya TUNGGU DULU'), tapi angkanya",
            "  hampir pasti sudah berubah — bandingkan dengan data sekarang dan sebutkan",
            "  apa yang berubah sejak itu. Itu justru bagian yang berguna.",
        ]
    baris += [
        "- Konteks ini hanya untuk menyambung benang pembicaraan, bukan sumber fakta.",
        "",
    ]
    # catatan_ingat hanya terisi kalau yang dibalas TIDAK ketemu. Tetap disertakan walau
    # ada konteks lain, supaya model tahu ada rujukan yang tak bisa dipenuhi — bukan
    # diam-diam menjawab dari giliran terdekat seolah itu yang dimaksud.
    return catatan_ingat + "\n".join(baris) + "\n---\n"



# Seed peran: identitas profesional yang dipakai saat menganalisa. inti.md SELALU ikut
# (memuat aturan kalibrasi keras yang mencegah model mengarang keyakinan); peran lain
# dimuat sesuai kebutuhan mode. Tiap file punya blok bertanda sektor, jadi analisa crypto
# tidak ikut membawa aturan risiko forex/saham — itu yang membuat mutu naik tanpa boros.
PERAN_LENGKAP = ("inti", "analis", "risk", "portofolio", "trader", "prediktor")

# Pertanyaan yang MEMINTA proyeksi: target harga, arah ke depan, atau perkiraan hasil
# rilis data. Dipakai untuk memuat seed FORECASTER pada mode ngobrol — di analisa penuh
# seed itu selalu ikut karena analisa memang berujung pada target dan skenario.
_MINTA_PROYEKSI = re.compile(
    r"(?:target|proyeksi|prediksi|forecast|ramal|potensi|berpotensi|bisa (?:naik|turun|"
    r"tembus|sampai)|akan (?:naik|turun)|sampai (?:harga|level|\$)|ke \$|outlook|"
    r"bakal|kapan|berapa lama|sejauh mana|seberapa (?:jauh|tinggi)|bullish|bearish|"
    # "performa X seminggu kedepan" adalah pertanyaan proyeksi yang paling wajar,
    # dan sempat jatuh ke jalur RINGAN tanpa data sama sekali. "kedepan" ditulis
    # tanpa spasi jauh lebih sering daripada "ke depan".
    r"performa|kinerja|ke ?depan|mendatang|kisaran harga|range harga|"
    r"predict|projection|where will|how (?:high|low|far)|next (?:week|month|quarter|year)|"
    r"dampak(?:nya)?|efek(?:nya)?|hasil(?:nya)? (?:cpi|nfp|fomc))", re.I)


# Pertanyaan SEBAB: "kenapa BTC naik minggu ini". Wajib ada kata tanya sebab DAN kata
# gerakan — tanpa keduanya, "kenapa staking bekerja begitu" ikut tertangkap, padahal
# itu pertanyaan konsep yang jalurnya ringan dan tidak butuh data pasar sama sekali.
_MINTA_SEBAB = re.compile(
    r"(?:kenapa|mengapa|apa (?:yang )?(?:penyebab|sebab|bikin|membuat)|kok|why)"
    r"[^?.!]{0,60}?"
    r"(?:naik|turun|anjlok|jatuh|reli|rally|melonjak|pump|dump|melemah|menguat|"
    r"drop|crash|terbang|ambles)", re.I)


def data_sebab(jenis, simbol):
    """Bahan dekomposisi sebab — dijalankan KODE, bukan diminta ke model.

    Tanpa ini, "kenapa naik" dijawab dengan daftar berita yang kebetulan terbit pekan
    itu. Itu koinsidensi yang disusun rapi, bukan sebab: kalau seluruh pasar naik dengan
    besaran serupa, berita itu penumpang, bukan penggerak."""
    keluar, err = _jalankan_terukur("SEBAB (sebab.py)",
                                    ["cloud/sebab.py", simbol, "--jenis", jenis])
    judul = "### DEKOMPOSISI SEBAB (sebab.py)" + chr(10)
    if err:
        return (judul + f"tidak tersedia: {err}. Katakan apa adanya — JANGAN "
                        "menggantinya dengan daftar berita pekan ini seolah itu sebabnya.")
    return judul + keluar


# Pertanyaan yang langsung menyangkut Liquidity & Adoption Clock (jam_likuiditas.py).
_MINTA_JAM = re.compile(
    r"likuiditas|liquidity|jam (?:likuiditas|adopsi)|adoption clock|rezim|regime|"
    r"risk[ -]?on|risk[ -]?off|\bfed\b|\bthe fed\b|\bqt\b|\bqe\b|\btga\b|reverse repo|"
    r"eksposur|exposure|arus (?:dana )?etf|etf flows?|\b13f\b|basis trade|basis cme|"
    r"funding rate|makro|macro|\bdxy\b|indeks dolar|yield|nfci|resesi|recession|"
    r"sahm|treasury (?:perusahaan|korporasi)|corporate treasur|"
    # Ditambah dari matriks pemicu 16 Okt 2026 (79% -> lihat jam_likuiditas.md): istilah
    # sehari-hari untuk komponen yang sama.
    r"uang beredar|money supply|\bm2\b|\brrp\b|\bfomc\b|bunga acuan|suku bunga|"
    r"interest rate|rate (?:cut|hike)|dolar|dollar|\busd\b|kondisi keuangan|"
    r"financial conditions?|pengangguran|unemployment|\binflow|\boutflow|leverage|"
    r"euforia|euphoria|overheat|fear (?:and|&) greed|greed index|"
    # Putaran kedua, dari set held-out 1 (69% aktif): kebijakan moneter/fiskal & slang.
    r"powell|moneter|monetary|fiskal|fiscal|stimulus|money print|cetak uang|"
    r"institusi|institusional|institutional|akumulasi|\bfunding\b|fear.?greed|"
    # Putaran ketiga, dari set held-out 2 (67% aktif): istilah pasar uang & obligasi.
    r"dovish|hawkish|bank sentral|central bank|pelonggaran|pengetatan|quantitative|"
    r"imbal hasil|obligasi|\bbonds?\b|spread kredit|credit spread|net ?flow|"
    r"(?:persen|porsi|alokasi)\b.{0,25}\b(?:crypto|kripto)|"
    # Sisa set held-out 3 (88% aktif SEBELUM baris ini; angka itu yang dilaporkan).
    r"\bgreed\b|tenaga kerja|nonfarm|\bnfp\b|kondisi finansial|\betfs?\b", re.I)


# Pertanyaan definisi yang lolos _KONSEP_RE ("jelaskan cara kerja etf"). Khusus untuk
# blok JAM supaya penggolongan bobot jalur lain tidak ikut berubah.
_KONSEP_JAM = re.compile(r"^\s*(?:jelaskan|jelasin|terangkan|definisi|pengertian|apa (?:itu|sih|yang dimaksud)|what is)\b", re.I)


def arah_model_kuant(brief, teks, simbol):
    """Peluang arah ~12 minggu (model_kuant, lolos walk-forward) DITEMPEL ke blok proyeksi
    untuk pertanyaan BTC berhorizon 2-4 bulan. Uji 16 Okt 2026: untuk "btc 3 bulan ke depan"
    model bahasa membaca blok proyeksi (kisaran tanpa arah) dan sekali MENGABAIKAN peluang
    yang ada jauh di blok JAM. Angkanya diambil dari brief itu sendiri — tanpa hitung ulang."""
    simbol = (simbol or "").upper()
    if simbol not in ("BTC", "ETH"):              # SOL tidak lolos uji_model_kuant_altcoin
        return ""
    if not any(56 <= h <= 120 for h in horizon_prediksi(teks)):
        return ""
    brief = brief or ""
    m = re.search(r'"peluang_' + simbol.lower() + r'_naik_persen":\s*(\d+),\s*'
                  r'"laju_dasar_naik_persen":\s*(\d+)', brief)
    if not m:
        return ""
    # Peringatan kalibrasi (bila ada) terletak sesudah "cara_pakai" di objek yang SAMA —
    # dibatasi sampai kurung tutup objek itu supaya peringatan ETH tidak terbaca untuk BTC.
    i_cara = brief.find('"cara_pakai"', m.start())
    akhir = brief.find("}", i_cara) if i_cara >= 0 else -1
    if akhir >= 0 and '"peringatan_kalibrasi"' in brief[m.start():akhir]:
        return ("\n\n### ARAH ~12 MINGGU (model kuant)\n"
                f"Peluang {simbol} naik {m.group(1)}% vs laju dasar {m.group(2)}% — TIDAK "
                "terkalibrasi di rentang ini (lihat peringatan_kalibrasi): sebut, tapi JANGAN "
                "jadikan arah.")
    return ("\n\n### ARAH ~12 MINGGU (model kuant, lolos uji walk-forward)\n"
            f"Peluang {simbol} naik {m.group(1)}% vs laju dasar {m.group(2)}%. WAJIB disebut "
            "untuk horizon ini — kisaran di atas sengaja tanpa arah; angka ini arahnya.")


def data_jam():
    """Blok JAM LIKUIDITAS berdiri sendiri (tanpa aset). "" kalau gagal."""
    label = "JAM LIKUIDITAS (jam_likuiditas.py)"
    keluar, err = _jalankan_terukur(label, ["cloud/jam_likuiditas.py", "--ringkas"])
    if err or not keluar:
        print(f"[data] {label} gagal: {err}", file=sys.stderr)
        return ""
    return f"[{label}]" + chr(10) + keluar


def rakit_peran(sektor, peran=PERAN_LENGKAP):
    """Gabungkan seed peran, hanya blok yang cocok sektornya.

    sektor: "crypto" | "forex" | "saham". Blok bertanda pemicu lain dibuang.
    Berkas yang hilang DILEWATI diam-diam supaya analisa tetap jalan, bukan mati total.
    """
    bagian = []
    for nama in peran:
        jalur = os.path.join(PERAN_DIR, f"{nama}.md")
        try:
            with open(jalur, encoding="utf-8") as f:
                teks = f.read()
        except OSError:
            continue

        def ganti(m, _s=sektor):
            return m.group(3) + "\n" if _s in m.group(2) else ""

        bagian.append(_BLOK_RE.sub(ganti, teks).strip())
    pisah = "\n\n---\n\n"
    return (pisah.join(bagian) + pisah) if bagian else ""



def _sektor_pesan(teks):
    """Tebak sektor dari isi pesan untuk memilih blok peran yang relevan.
    Default crypto — itu bidang terbesar bot ini dan salah tebak hanya berarti
    blok risiko yang kurang pas, bukan analisa yang salah."""
    low = (teks or "").lower()
    if any(k in low for k in ("emas", "gold", "xau", "forex", "usd", "eur", "jpy",
                              "dolar", "yield", "fed", "cpi", "nfp", "perak", "xag")):
        return "forex"
    if any(k in low for k in ("saham", "stock", "emiten", "earnings", "nasdaq",
                              "s&p", "bursa", "dividen", "p/e")):
        return "saham"
    return "crypto"


# Penanda tingkat beban pertanyaan ngobrol.
_RINGAN_RE = re.compile(
    r"^(halo|hai|hi|hey|pagi|siang|sore|malam|thanks|thank you|makasih|terima kasih|"
    r"ok|oke|sip|mantap|siap|bagus|wah|hmm)[\s!.?]*$", re.I)
_KONSEP_RE = re.compile(
    r"\b(apa itu|apa sih|apakah maksud|kenapa .* (bekerja|begitu)|bagaimana cara kerja|"
    r"jelaskan istilah|bedanya .* dan|maksudnya apa|kamu bisa apa|siapa kamu)", re.I)
_TAFSIR_RE = re.compile(
    r"\b(jadi (gimana|bagaimana)|menurutmu|artinya apa|gambaranmu|kesimpulannya|"
    r"pendapatmu|bagaimana menurut|jadi kesimpulan)", re.I)
_BERAT_RE = re.compile(
    r"\b(detail|lengkap|panjang|bandingkan|perbandingan|versus|\bvs\b|"
    r"jelaskan lebih|riset|selengkapnya)", re.I)


# Kosakata TEKNIKAL & timeframe. _PASAR_UMUM tidak memuatnya, sehingga "rsi eth di daily
# berapa?" sempat jatuh ke tingkat RINGAN dengan 8 putaran — padahal butuh menjalankan
# indicators.py. Kalau putarannya habis di tengah, balasannya terpotong TANPA error, jadi
# kegagalannya tidak berisik dan sulit disadari.
_TEKNIKAL_RE = re.compile(
    r"\b(rsi|ema|sma|macd|stoch|stochastic|bollinger|atr|supertrend|pivot|fibo|fibonacci|"
    r"daily|weekly|harian|mingguan|4h|1d|1w|candle|timeframe|oversold|overbought|"
    r"golden cross|death cross|divergence|divergensi)", re.I)


# Istilah STRUKTUR PASAR, kebanyakan bahasa Inggris. "kalo ini cuma liquidation sweep
# gimana jadinya?" (run 37248977364) jatuh ke RINGAN karena kosakata pasar hanya mengenal
# "likuidasi": 8 putaran, lalu habis untuk ToolSearch dan balasannya ditandai audit
# "6 angka tanpa satu pun tanggal". Sengaja TANPA "long", "short", "range", "bos" polos:
# "long weekend", "short waktu", dan "bos" (atasan) terlalu sering muncul di obrolan biasa.
_ISTILAH_TRADING = re.compile(
    r"\b(liquidations?|liquidity|likuiditas|sweep\w*|stop ?hunt\w*|squeeze\w*|"
    r"short squeeze|long squeeze|breakout|breakdown|retest|pullback|fakeout|fake ?out|"
    r"bounce|rebound|pump|dump|dumping|reversal|rejection|wick|order ?block|fvg|"
    r"imbalance|wyckoff|distribution|distribusi|accumulation|capitulation|kapitulasi|"
    r"open interest|funding rate|bull ?trap|bear ?trap|sideways|"
    r"konsolidasi|consolidation|uptrend|downtrend|higher ?low|lower ?high|choch)\b",
    re.I)


# Kosakata FUNDAMENTAL. "bagaimana revenue dari pons?" bukan pesan pasar menurut kosakata
# lama, sehingga pencarian dalam (CoinGecko) tidak dijalankan: PONS tidak dikenali dan
# fundamentals.py tidak pernah dipanggil — padahal "analisa pons" mengenalinya.
# Sengaja TANPA kata "fundamental" polos: "kalo secara fundamental di X apakah ada info
# yang menarik" adalah permintaan TEMUAN (riset lebih dalam), bukan pertanyaan satu aset.
_FUNDAMENTAL_RE = re.compile(
    r"\b(revenue|pendapatan|fees?|biaya protokol|tokenomics?|valuasi|valuation|"
    r"market ?cap|marketcap|circulating|max supply|emisi|inflasi token|"
    r"buyback|burn|treasury)\b", re.I)


# Niat transaksi + harga konkret. Gabungan keduanya berarti user sedang menimbang
# keputusan nyata, dan itu tidak boleh dijawab dari angka giliran sebelumnya.
_NIAT_TRANSAKSI = re.compile(
    r"\b(buy|beli|jual|sell|masuk|entry|entri|akumulasi|average|dca|cut|tp|take profit)",
    re.I)
# Harga bisa ditulis desimal ("0.002551"), berdolar ("$2400"), atau bulat begitu saja
# ("masuk eth di 2400"). Bentuk terakhir sempat lolos sehingga pertanyaan transaksi
# dengan harga bulat tetap jatuh ke tingkat RINGAN tanpa data.
_HARGA_KONKRET = re.compile(r"\d+[.,]\d+|[$]\s*\d|\b\d{3,}\b")


def bobot_chat(text, ada_konteks):
    """Tentukan (jatah_detik, model, max_turns) dari BERAT pertanyaannya.

    Dulu cuma dua tingkat, dan adanya riwayat 6 jam terakhir otomatis memberi jatah 600
    detik + model termahal. Praktisnya hampir semua pesan dapat jalur paling lambat.
    Logikanya juga TERBALIK: pertanyaan lanjutan justru sering lebih RINGAN karena
    konteksnya sudah ada — jadi konteks kini menurunkan bobot, bukan menaikkan.
    """
    low = (text or "").strip().lower()

    if _BERAT_RE.search(low):
        return 600, MODEL_SYNTH, 40, "BERAT (diminta detail / perbandingan)"
    if _RINGAN_RE.match(low) or _KONSEP_RE.search(low):
        return 120, MODEL_RINGAN, 8, "RINGAN (sapaan / konseptual)"
    # RISET TELEGRAM. Diukur di produksi: memverifikasi belasan klaim terhadap data
    # bukan pekerjaan 120 detik / 8 putaran. Run pertama jatuh ke RINGAN dan tidak
    # akan pernah sempat selesai — bahannya saja 3 rb karakter di atas prompt 31 rb.
    if minta_telegram(text):
        return 420, MODEL_NARASI, 24, "RISET TELEGRAM (verifikasi klaim terhadap data)"
    # Keputusan TRANSAKSI dengan harga konkret selalu butuh data segar, walau kalimatnya
    # terdengar seperti minta pendapat. "kalo buy pump di 0.002551 bagaimana menurutmu?"
    # sempat jatuh ke tingkat RINGAN — 8 putaran, tanpa shell, tanpa brief — sehingga
    # jawabannya bersandar pada angka giliran SEBELUMNYA untuk sebuah keputusan beli.
    if _NIAT_TRANSAKSI.search(low) and _HARGA_KONKRET.search(low):
        return 300, MODEL_NARASI, 20, "SEDANG (keputusan transaksi dengan harga konkret)"
    # Penafsiran lanjutan: angka kuncinya sudah ada di konteks, tinggal ditimbang.
    if _TAFSIR_RE.search(low) and ada_konteks:
        return 120, MODEL_RINGAN, 8, "RINGAN (penafsiran dari konteks yang sudah ada)"
    # Predikat yang sama dipakai untuk memuat aturan kalibrasi — SATU sumber kebenaran.
    # Sebelumnya baris ini hanya menguji _PASAR_UMUM/_TEKNIKAL_RE, sehingga "btc masih bisa
    # turun ke 55k?" — menyebut aset DAN target harga — jatuh ke tingkat RINGAN dengan label
    # "di luar kosakata pasar": 8 putaran, model ringan, tanpa data segar.
    if pesan_pasar(text):
        # Satu aset, satu pertanyaan spesifik. Butuh data tapi bukan riset multi-sumber.
        return 300, MODEL_NARASI, 20, "SEDANG (pertanyaan pasar spesifik)"
    # PERMINTAAN TEMUAN tanpa aset: "ada informasi baru dan menarik apa selama 7 hari
    # terakhir", "kalo secara fundamental di X apakah ada informasi yang menarik". Tidak
    # menyebut aset apa pun, jadi seluruh saringan di atas melewatkannya — lalu ia
    # menjalankan riset web dengan 8 putaran dan terpotong di tengah. Dua-duanya pesan
    # produksi sungguhan. Sapaan dan lanjutan pendek tidak ikut: obrolan_murni menyaringnya.
    if _MINTA_PANTAU.search(low) and not obrolan_murni(text):
        return 300, MODEL_NARASI, 20, "SEDANG (permintaan temuan, butuh riset)"
    return 120, MODEL_RINGAN, 8, "RINGAN (di luar kosakata pasar)"


# Ticker crypto yang lazim ditanyakan. Daftar SENGAJA terbatas: deteksi yang terlalu
# agresif akan menarik data koin untuk pesan yang sebenarnya bukan soal koin, dan itu
# lebih merugikan daripada tidak mendeteksi sama sekali (kalau meleset, perilakunya
# kembali seperti sebelum tugas ini — model mencari sendiri).
_TICKER_UMUM = {
    "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "AVAX", "DOT", "POL", "LINK", "UNI",
    "ATOM", "LTC", "TRX", "NEAR", "APT", "SUI", "TON", "ICP", "FIL", "ARB", "OP",
    "INJ", "TIA", "SEI", "PEPE", "DOGE", "SHIB", "BONK", "WIF", "RENDER", "FET", "TAO",
    "ONDO", "ENA", "JUP", "PYTH", "AAVE", "MKR", "CRV", "LDO", "SNX", "COMP", "GRT",
    "IMX", "SAND", "MANA", "AXS", "HBAR", "XLM", "ALGO", "VET", "STX", "RUNE", "KAS",
}
# Nama panjang. Tanpa ini "solana berpotensi naik sampai $200?" tidak dikenali sama sekali
# (aset None -> bukan pertanyaan pasar -> tanpa aturan kalibrasi), padahal "sol" dikenali.
# Orang menulis nama panjang justru saat TIDAK memakai perintah, yaitu di mode ngobrol.
_ALIAS_KOIN = {
    "bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "cardano": "ADA",
    "ripple": "XRP", "dogecoin": "DOGE", "polkadot": "DOT", "avalanche": "AVAX",
    "chainlink": "LINK", "polygon": "POL", "matic": "POL", "litecoin": "LTC", "cosmos": "ATOM",
    "arbitrum": "ARB", "optimism": "OP", "injective": "INJ", "celestia": "TIA",
    "aptos": "APT", "toncoin": "TON", "hedera": "HBAR", "stellar": "XLM",
    "algorand": "ALGO", "render": "RENDER", "rndr": "RENDER", "bittensor": "TAO", "uniswap": "UNI",
    "shiba inu": "SHIB", "binance coin": "BNB", "tron": "TRX", "filecoin": "FIL",
}
# Ticker yang sudah berganti nama. Yang lama tidak ada lagi di bursa: "chart render" gagal
# di keempat bursa (25 Des 2026), dan analisanya ikut kehilangan candle.
_TICKER_BARU = {"RNDR": "RENDER", "MATIC": "POL"}
# "POL" juga kata Indonesia ("bagus pol"); "$POL" dan "polygon" tetap dikenali.
_KATA_BUKAN_TICKER = {"ADA", "OP", "POL", "ATAU", "INI", "ITU", "DAN", "APA", "KE", "DI",
                      # "MANA" adalah ticker Decentraland SEKALIGUS kata tanya Indonesia.
                      # "bagusan mana sol atau eth" sempat terbaca menyebut tiga aset.
                      # Bentuk "$MANA" tetap dikenali lewat jalur dolar di bawah.
                      "MANA"}

# Kata Indonesia yang KEBETULAN terdaftar sebagai ticker saham AS di berkas SEC. Peta SEC
# memuat 10.398 ticker termasuk "DAN", "VS", "MANA", "GOLD" — mencocokkannya mentah ke
# kalimat Indonesia akan menghasilkan aset palsu di hampir setiap pertanyaan.
# Diturunkan sekali di impor, bukan dihitung ulang tiap pesan.
_FX_SIMBOL = frozenset(_ALIAS_FX.values())
_KOIN_SIMBOL = frozenset(_ALIAS_KOIN.values())

_BUKAN_TICKER_SAHAM = {
    "DAN", "VS", "MANA", "ATAU", "INI", "ITU", "APA", "KE", "DI", "YANG", "JADI", "BUAT",
    "PADA", "DARI", "AKAN", "BISA", "LAGI", "SAJA", "JUGA", "TAPI", "ANTARA", "SAMA",
    "LEBIH", "BAGUS", "MASIH", "SUDAH", "BELUM", "NANTI", "SAAT", "KALAU", "ADA", "AKU",
    "KAMU", "SAYA", "GIMANA", "KENAPA", "BERAPA", "HARGA", "PASAR", "KOIN", "BELI", "JUAL",
}
_SETELAH_KATA_SAHAM = frozenset(
    "BANK AS US INDO LOKAL TECH TEKNO CHIP MURAH MAHAL BUMN BEI IDX PT SEMUA PALING".split())
# Kata yang lazim MENGIKUTI kata kerja transaksi tapi jelas bukan nama aset.
# Tanpa daftar ini, "beli banyak" terbaca sebagai koin BANYAK, "entry lagi" jadi koin
# LAGI, dan "buy the dip" jadi koin THE — bot lalu mengumpulkan data untuk aset yang
# tidak ada. Ini kelas kesalahan yang sama dengan "analisa koin pump" yang dulu sudah
# diperbaiki, muncul kembali di tempat baru karena polanya ditulis ulang.
_SETELAH_TRANSAKSI_BUKAN_ASET = {
    "DIMANA", "BANYAK", "SEDIKIT", "LAGI", "DULU", "AJA", "SAJA", "TERUS", "SEMUA", "SISA",
    "SEBAGIAN", "SEKARANG", "NANTI", "BESOK", "KAPAN", "BERAPA", "HARGA", "POSISI",
    "PELAN", "CEPAT", "PENUH", "THE", "DIP", "MORE", "NOW", "SOME", "ALL", "AGAIN",
    "BACK", "IN", "OUT", "PADA", "SAAT", "KALAU", "KALO", "WAKTU", "SAMPAI", "SETELAH",
    "SEBELUM", "BIAR", "SUPAYA", "MUMPUNG", "BARENG", "JUGA", "MASIH", "BELUM", "SUDAH",
}


# Niat MEMBANDINGKAN. Dipakai dua tempat: membuka pencocokan ticker SEC (yang terlalu
# berisiko dibuka untuk kalimat bebas) dan menandai pesan yang butuh brief perbandingan.
_BANDING_RE = re.compile(
    r"(?:banding|bandingkan|perbandingan|dibanding|dibandingkan|"
    r"\bvs\b|versus|lebih (?:baik|bagus)|bagusan|mendingan|pilih mana|mana yang)", re.I)


def _semua_aset(teks):
    """Kumpulan aset berbeda yang disebut dalam satu pesan. Dipakai untuk mendeteksi
    pertanyaan PERBANDINGAN, yang tidak bisa dilayani satu brief."""
    low = (teks or "").lower()
    kata = re.findall(r"[A-Za-z]{2,6}", teks or "")
    ketemu = set()
    for _, simbol in _alias_fx_di(teks):
        ketemu.add(simbol)
    for nama, tik in _ALIAS_KOIN.items():
        if re.search(r"\b" + re.escape(nama) + r"\b", low):
            ketemu.add(tik)
    for k in kata:
        atas = k.upper()
        if _PASANGAN_FX.match(atas):
            ketemu.add(atas)
        elif atas in _TICKER_UMUM and atas not in _KATA_BUKAN_TICKER:
            ketemu.add(atas)
    for k in re.findall(r"\b[A-Za-z]{3,10}\b", teks or ""):
        bei = saham_bei(k) or ("saham" in low and saham_bei(_NAMA_BEI.get(k.upper())))
        if bei:
            ketemu.add(bei)

    # Saham: dicocokkan ke peta ticker SEC, dengan penyaring kata Indonesia. Tanpa ini,
    # "bandingkan nvda dan amd" tidak terdeteksi sebagai perbandingan sama sekali.
    if not ketemu or len(ketemu) < 2:
        try:
            from sec_tickers import peta_ticker
            hasil = peta_ticker()
            peta = hasil[0] if isinstance(hasil, tuple) else hasil
        except Exception:
            peta = {}
        # Peta SEC bisa kosong (SEC menolak, kontak belum diisi); saham populer tetap dikenal.
        peta = {**dict.fromkeys(_SAHAM_POPULER), **peta}
        # KATA UTUH saja. `kata` dibuat tanpa batas kata, jadi "sekarang" terpotong jadi
        # "sekara"+"ng" — dan "NG" adalah ticker SEC yang sah (Northrop Grumman). Akibatnya
        # "harga btc berapa sekarang" terbaca menyebut DUA aset, brief-nya batal dikumpulkan,
        # dan pertanyaan satu koin kehilangan datanya. Peta SEC berisi 10 ribu ticker pendek,
        # jadi pencocokan potongan kata pasti menghasilkan aset palsu.
        # Kata yang SUDAH punya arti lain tidak boleh dicocokkan ulang ke SEC. "gold" alias
        # emas sekaligus ticker Barrick; "rsi" indikator sekaligus ticker Rush Street.
        sudah_punya_arti = ({a.upper() for a in _ALIAS_FX} | {a.upper() for a in _ALIAS_KOIN}
                            | set(_TICKER_UMUM))
        # Peta SEC berisi 10.398 ticker pendek, jadi mencocokkannya ke kalimat Indonesia
        # bebas akan SELALU menemukan aset palsu — sudah terbukti pada "sekarang" (NG),
        # "gold" (Barrick), dan "rsi" (Rush Street). Daftar pengecualian tidak akan pernah
        # selesai. Karena itu jalur ini hanya dibuka saat konteksnya memang menuntutnya:
        # ada niat MEMBANDINGKAN, kata "saham" disebut, atau tickernya ditulis KAPITAL.
        petunjuk = bool(re.search(r"\b(saham|stock|emiten|ticker)\b", low)
                        or _BANDING_RE.search(low))
        for k in re.findall(r"\b[A-Za-z]{2,6}\b", teks or ""):
            atas = k.upper()
            if (atas in peta and atas not in _BUKAN_TICKER_SAHAM
                    and atas not in _KATA_BUKAN_TICKER
                    and atas not in sudah_punya_arti and not saham_bei(atas)
                    and (petunjuk or k.isupper())):
                ketemu.add(atas)
    return ketemu


# Kata Indonesia yang sering muncul di pertanyaan pasar dan TIDAK boleh dikirim ke
# pencarian koin. resolve_ticker sudah konservatif (menuntut kecocokan persis DAN
# peringkat market cap), tapi menembakkan kata umum ke jaringan tetap pemborosan yang
# bisa dicegah tanpa biaya.
_KATA_UMUM_BUKAN_KOIN = {
    "PERFORMA", "KINERJA", "SEMINGGU", "SEBULAN", "KEDEPAN", "DEPAN", "BAGAIMANA",
    "GIMANA", "SEKARANG", "MINGGU", "BULAN", "TAHUN", "HARI", "PROSPEK", "KONDISI",
    "SITUASI", "UPDATE", "PANTAU", "ANALISA", "ANALISIS", "TARGET", "HARGA", "PASAR",
    "UNTUK", "DENGAN", "SAMPAI", "SUDAH", "BELUM", "MASIH", "AKAN", "BISA",
    # Sapaan & basa-basi. HALO, PING, dan OKE semuanya nama koin sungguhan di CoinGecko —
    # tanpa baris ini, "halo" mengembalikan analisa aset.
    "HALO", "HAI", "PAGI", "SIANG", "SORE", "MALAM", "OKE", "OKEY", "SIP", "PING",
    # "jam" = pukul/jam dinding, bukan token JAM: "jam berapa rilis cpi" dan "jam
    # likuiditas minggu ini" sempat dianalisa sebagai koin JAM (15 Okt 2026).
    "JAM", "MENIT", "DETIK",
    # "etf" = exchange-traded fund, bukan token ETF: "arus masuk etf ethereum" sempat
    # diarahkan ke koin ETF alih-alih ETH (matriks pemicu, 16 Okt 2026).
    "ETF", "ETFS",
    # Zodiak ("matahari masuk aries") dan istilah likuidasi ("liquidation sweep", "stop
    # hunt", "short squeeze") — semuanya juga nama token kecil (22 Des 2026).
    "ARIES", "TAURUS", "GEMINI", "CANCER", "LEO", "VIRGO", "LIBRA", "PISCES",
    "SWEEP", "SWEPT", "HUNT", "GRAB", "WICK", "TRAP", "FAKE", "FLUSH",
    "THANKS", "MAKASIH", "TERIMA", "KASIH", "MAAF", "TOLONG", "COBA", "LAGI",
    # KOSAKATA TRADING. Ini justru kata yang PALING sering muncul di percakapan pasar,
    # dan banyak di antaranya token sungguhan di CoinGecko. Terjadi nyata: "koreksi untuk
    # short term" dibaca sebagai koin SHORT (market cap $97 juta), sehingga pertanyaan
    # lanjutan tentang BTC dijawab dengan analisa koin mikro lengkap dengan grafiknya —
    # dan tidak ada satu pun tanda bahwa asetnya sudah berganti.
    "SHORT", "LONG", "SPOT", "HOLD", "HODL", "TOP", "DIP", "PUMP", "DUMP", "MOON",
    "BULL", "BEAR", "TREND", "ENTRY", "EXIT", "STOP", "LOSS", "PROFIT", "CUAN",
    "RISK", "SETUP", "CHART", "SINYAL", "LEVEL", "ZONA", "ZONE", "RANGE", "SWING",
    "SCALP", "BREAK", "TERM", "NEXT", "SOON", "SAFE", "WAIT", "BUY", "SELL",
    "SIZE", "TREN", "KOREKSI", "REBOUND", "PANIC", "GREED", "VOLUME", "CANDLE",
    # KATA FUNGSI BAHASA INDONESIA. "nya" ditulis terpisah ("trend nya gimana", "volume
    # nya kecil") adalah koin NYA yang benar-benar ada — dan pola itu muncul di hampir
    # setiap kalimat. Pemindaian hanya mengambil kata 3-6 huruf, jadi yang panjang aman
    # dengan sendirinya; yang pendek inilah yang berbahaya.
    "NYA", "YANG", "DARI", "PADA", "SAYA", "KAMU", "AKU", "DONG", "AJA", "SAJA",
    "SIH", "KAH", "PUN", "LAH", "JUGA", "MAU", "BUAT", "KALO", "KALAU", "GITU",
    "UDAH", "TADI", "NANTI", "BANGET", "MASA", "KOK", "YA", "DEH", "NIH", "TUH",
    "BIAR", "SOAL", "ITU", "KITA", "MEREKA", "DIA", "ADA", "JADI", "TAPI", "KARNA",
}

# Ticker yang JUGA kata biasa dalam kalimat. "target sudah near" bukan pertanyaan tentang
# NEAR, dan "cek link nya" bukan tentang LINK — tapi "analisa NEAR" jelas iya. Keduanya
# koin besar sungguhan, jadi tidak bisa sekadar dibuang seperti daftar di atas: yang
# dituntut adalah TANDA bahwa penyebutannya disengaja.
_TICKER_AMBIGU = {"LINK", "NEAR"}
_PENANDA_KOIN = (r"(?:koin|token|coin|analisa|analisis|analyze|harga|chart|candle|"
                 r"update|kondisi|pantau|prospek|beli|jual|buy|sell)")


PERINGKAT_KATA_BIASA = 500     # ambang market cap untuk kata yang tidak ditandai sebagai koin


def _disengaja_sebagai_koin(teks, atas):
    """Apakah kata ini benar-benar dimaksudkan sebagai nama koin, bukan kata biasa."""
    t = teks or ""
    if re.search(r"\b" + atas + r"\b", t):            # ditulis HURUF BESAR = disengaja
        return True
    if re.search(r"[$]" + atas + r"\b", t, re.I):     # $NEAR = jelas ticker
        return True
    # Didahului kata penanda: "harga near", "analisa link".
    return bool(re.search(_PENANDA_KOIN + r"\s+" + atas + r"\b", t, re.I))


def aset_dari_pesan(teks, dalam=False):
    """Cari aset yang disebut dalam pesan ngobrol. (jenis, simbol) atau (None, None).

    Dipakai untuk memutuskan apakah data deterministik perlu dikumpulkan lewat KODE.
    SENGAJA konservatif — kalau tidak yakin, kembalikan None dan biarkan model mencari
    sendiri seperti sebelumnya. Salah menarik data jauh lebih merugikan daripada tidak
    menarik: brief yang isinya aset lain akan membuat audit keterlacakan ikut keliru.
    """
    low = (teks or "").lower()
    kata = re.findall(r"[A-Za-z]{2,6}", teks or "")

    # LEBIH DARI SATU aset disebut -> JANGAN kumpulkan apa pun.
    # Kalau dipaksakan, brief hanya berisi aset PERTAMA, lalu angka aset kedua otomatis
    # tertandai "tidak terlacak" oleh audit_angka dan memicu peringatan PALSU ke user.
    # Peringatan yang salah menyala membuat orang berhenti membaca peringatan — lebih
    # merugikan daripada tidak punya brief sama sekali. Pertanyaan perbandingan memang
    # masuk tingkat BERAT (600 detik, 40 putaran), jadi model punya cukup ruang mencari
    # sendiri seperti sebelum brief mode ngobrol ada.
    if len(_semua_aset(teks)) > 1:
        return None, None

    # 1. Emas/perak & pasangan mata uang — paling jelas, dicek lebih dulu.
    for _, simbol in _alias_fx_di(teks):
        return "forex", simbol
    for k in kata:
        if _PASANGAN_FX.match(k.upper()):
            return "forex", k.upper()

    # 2. "saham NVDA" / "emiten AAPL" — jenisnya disebut eksplisit.
    m = (re.search(r"\b(?:saham|emiten|stock)\s+(?:(?:bank|pt)\s+)?([A-Za-z]{3,10})\b",
                   teks or "", re.I)
         or re.search(r"\b([A-Za-z]{4}\.JK)\b", teks or "", re.I))
    if m and saham_bei(m.group(1), True):
        return "saham", saham_bei(m.group(1), True)
    m = re.search(r"\b(?:saham|emiten|stock)\s+([A-Za-z]{1,5})\b", teks or "", re.I)
    # "saham apa yang bagus?" sempat berarti APA Corporation (22 Des 2026).
    if m and (m.group(1).isupper() or m.group(1).upper() not in (
            _BUKAN_TICKER_SAHAM | set(_KATA_BUKAN_TICKER) | _SETELAH_KATA_SAHAM)):
        return "saham", m.group(1).upper()

    # 2b. Pola "buy/beli/jual <TOKEN>" — niat transaksi menyebut asetnya secara eksplisit,
    #     jadi cukup aman diambil walau tickernya di luar daftar terbatas. Tanpa ini, koin
    #     yang tidak masuk daftar tidak pernah mendapat brief sama sekali.
    #     "masuk" jauh lebih umum daripada "beli": "matahari masuk aries" dianalisa sebagai
    #     koin ARIES (22 Des 2026). Baru dihitung transaksi bila harganya ikut disebut.
    niat = "buy|beli|jual|sell|entry|akumulasi" + (
        "|masuk" if _HARGA_KONKRET.search(low) else "")
    #     Kata "koin"/"token" di antaranya dilewati: "beli koin pump?" sempat jadi koin KOIN.
    m2 = re.search(r"\b(?:" + niat + r")\s+(?:(?:koin|token|coin)\s+)?([A-Za-z]{2,6})\b",
                   teks or "", re.I)
    if m2:
        atas = m2.group(1).upper()
        if saham_populer(atas):              # "beli nvda", "jual google"
            return "saham", saham_populer(atas)
        # "arus masuk etf ethereum" & "masih beli etf?" sempat diarahkan ke token ETF
        # (matriks pemicu, 16 Okt 2026). Hanya ETF yang dikecualikan di sini — seluruh
        # _KATA_UMUM_BUKAN_KOIN terlalu luas: "buy pump" memang berarti token PUMP.
        if (atas not in _KATA_BUKAN_TICKER
                and atas not in _SETELAH_TRANSAKSI_BUKAN_ASET
                and atas not in _BUKAN_TICKER_SAHAM
                and atas not in ("ETF", "ETFS", "TOKEN", "COIN")
                and atas not in ("DARI", "UNTUK", "DENGAN")):
            return "crypto", _TICKER_BARU.get(atas, atas)

    # 2c. Nama panjang ("solana", "bitcoin"). Dicek sebelum daftar ticker karena kata
    #     panjang tidak tertangkap oleh pemindaian 2-6 huruf di atas.
    for nama, tik in _ALIAS_KOIN.items():
        if re.search(r"\b" + re.escape(nama) + r"\b", low):
            return "crypto", tik

    # 3. Ticker crypto dari daftar terbatas. Kata Indonesia yang kebetulan sama
    #    (mis. "ada", "op") dikecualikan supaya tidak salah tangkap.
    for k in kata:
        atas = k.upper()
        if atas in _TICKER_UMUM and atas not in _KATA_BUKAN_TICKER:
            if atas in _TICKER_AMBIGU and not _disengaja_sebagai_koin(teks, atas):
                continue
            return "crypto", atas
        # "$ADA" ditulis dengan dolar = jelas ticker, pengecualian tidak berlaku.
    for m2 in re.finditer(r"[$]([A-Za-z]{2,6})\b", teks or ""):
        atas = m2.group(1).upper()
        if atas in _TICKER_UMUM:
            return "crypto", atas

    # 3b. Saham populer tanpa kata "saham" ("nvda gimana?"). SESUDAH koin, supaya "btc turun
    #     gara-gara nvda?" tetap tentang BTC.
    saham = _saham_di_kalimat(teks)
    if saham:
        return "saham", saham

    # 4. PENCARIAN DALAM — hanya kalau pemanggilnya meminta.
    #
    # _TICKER_UMUM cuma 55 nama. ASTER, HYPE, dan SKYAI TIDAK ada di dalamnya, padahal
    # ketiganya sudah pernah dianalisa dan tercatat di rapor.jsonl — mereka hanya lolos
    # lewat perintah "analisa X" yang memakai jenis_aset, fungsi lain yang menerima
    # ticker apa pun. Lewat pertanyaan biasa, koin di luar daftar itu TIDAK PERNAH
    # mendapat brief sama sekali, dan seluruh data yang dikumpulkan bot ini jadi tidak
    # ikut menjawab.
    #
    # `dalam` default False karena pesan_pasar() memanggil fungsi ini untuk SETIAP pesan,
    # termasuk "halo". Pencarian jaringan di sana berarti tiap sapaan menembak CoinGecko.
    # Hanya pengumpul data — yang jalan SESUDAH pesannya terklasifikasi sebagai pertanyaan
    # pasar — yang meminta pencarian dalam.
    if not dalam:
        return None, None
    # LAPIS PENGAMAN 1: pesannya harus memang soal pasar. Tanpa ini "halo" mengembalikan
    # koin HALO — yang benar-benar ada — dan sapaan berubah jadi analisa aset.
    # Rekursinya cuma satu tingkat: pesan_pasar memanggil balik fungsi ini dengan
    # dalam=False, dan cabang itu tidak pernah memanggil pesan_pasar lagi.
    # Pertanyaan PEMANTAUAN ("update aster", "kondisi skyai") tidak selalu lolos
    # pesan_pasar — kosakatanya berbeda — padahal justru butuh brief. Diterima keduanya;
    # _KATA_UMUM_BUKAN_KOIN yang menahan "ada update?" dan "kondisi pasar gimana", karena
    # seluruh katanya ada di daftar itu sehingga tidak ada kandidat tersisa.
    if not (pesan_pasar(teks) or _MINTA_PANTAU.search(low)):
        return None, None
    try:
        from indicators import peringkat_koin, resolve_ticker
    except Exception:
        return None, None
    dicoba = 0
    # KATA UTUH, bukan `kata`. Pemindaian di atas memakai [A-Za-z]{2,6} TANPA batas kata,
    # jadi "bagaimana" terpotong jadi "bagaim" + "ana" — dan "ana" adalah koin sungguhan.
    # Ini persis kelas kesalahan yang dulu membuat "sekaraNG" dibaca sebagai saham NG.
    # Pencarian dangkal aman karena daftarnya tertutup; pencarian dalam bertanya ke
    # CoinGecko, jadi potongan kata bisa mengembalikan koin yang tidak pernah disebut.
    utuh = re.findall(r"\b[A-Za-z]{3,6}\b", teks or "")
    for k in utuh:
        atas = k.upper()
        if len(atas) < 3 or atas in _KATA_BUKAN_TICKER or atas in _BUKAN_TICKER_SAHAM:
            continue
        if atas in _SETELAH_TRANSAKSI_BUKAN_ASET or atas in _KATA_UMUM_BUKAN_KOIN:
            continue
        # Aturan yang sama seperti di daftar ticker: kata yang JUGA kata biasa hanya
        # diterima kalau penyebutannya disengaja. Tanpa ini, "target sudah near" lolos
        # dari gerbang di atas lalu ditangkap lagi di sini lewat jaringan.
        if atas in _TICKER_AMBIGU and not _disengaja_sebagai_koin(teks, atas):
            continue
        if dicoba >= 2:            # batas keras: dua panggilan jaringan per pesan
            break
        dicoba += 1
        try:
            tik, _cid, _nama = resolve_ticker(k)
        except Exception:
            continue
        if tik:
            # Hampir setiap kata Inggris pendek adalah nama token. "liquidation sweep"
            # dibaca sebagai koin SWEEP bervolume $3,54 sehari (22 Des 2026). Kata yang
            # tidak ditandai sebagai koin hanya diterima bila koinnya memang besar.
            urut = peringkat_koin(k)
            if (urut is not None and urut > PERINGKAT_KATA_BIASA
                    and not _disengaja_sebagai_koin(teks, atas)):
                print(f"[aset] {k} dilewati: koin peringkat {urut}, tidak disebut sebagai "
                      f"koin", file=sys.stderr)
                continue
            print(f"[aset] pencarian dalam: {k} -> {tik}", file=sys.stderr)
            return "crypto", tik
    return None, None


# "kenapa X naik" adalah pertanyaan PASAR apa pun X-nya. Sebelumnya penilaiannya
# bergantung pada daftar 55 ticker, jadi "cari penyebab kenapa lit naik hari ini"
# jatuh ke RINGAN (8 putaran) lalu MATI dengan "Reached max turns" — user menerima
# galat, bukan jawaban. Koin yang ditanyakan justru sering yang belum terdaftar.
#
# Menuntut KEDUANYA: kata sebab DAN kata arah. "kenapa kamu bilang tunggu" tidak
# punya arah, jadi ia tidak ikut naik kelas.
_SEBAB_PASAR = re.compile(
    r"\b(?:kenapa|mengapa|penyebab|sebab|why|apa yang bikin|apa yang buat)\b[^.?!]{0,40}\b(?:naik|turun|anjlok|jatuh|melonjak|meroket|melemah|menguat|pump|dump|reli|rally|drop|surge|crash)\b|"
    # Urutan terbalik juga lazim: "lit naik kenapa ya".
    r"\b(?:naik|turun|anjlok|jatuh|melonjak|meroket|melemah|menguat|pump|dump|reli|rally|drop|surge|crash)\b[^.?!]{0,20}\b(?:kenapa|mengapa|penyebab|sebab|why|apa yang bikin|apa yang buat)\b", re.I)


def pesan_pasar(text):
    """Apakah pesan ini menyangkut pasar — penentu apakah aturan kalibrasi dimuat.

    Sengaja lebih longgar dari _PASAR_UMUM: menyebut indikator, aset, atau niat transaksi
    berharga konkret sudah cukup. Sapaan dan pertanyaan konseptual tetap dikecualikan
    supaya "apa itu RSI?" tidak menyeret seluruh berkas peran.
    """
    low = (text or "").strip().lower()
    # Urutan mengikuti bobot_chat. Permintaan detail/perbandingan sudah dinilai BERAT di
    # sana, jadi tidak boleh gugur di saringan konseptual — "bandingkan btc dan eth secara
    # detail" sempat dianggap bukan pertanyaan pasar karenanya.
    if _BERAT_RE.search(low):
        return True
    # Sebab-akibat harga dinilai SEBELUM saringan konseptual: "kenapa" ada di kedua sisi,
    # dan yang menentukan adalah kata arahnya.
    if _SEBAB_PASAR.search(low):
        return True
    if _RINGAN_RE.match(low) or _KONSEP_RE.search(low):
        return False
    return bool(_PASAR_UMUM.search(low)
                or _TEKNIKAL_RE.search(low)
                or _ISTILAH_TRADING.search(low)
                or _FUNDAMENTAL_RE.search(low)
                # Meminta target/proyeksi jelas pertanyaan pasar, walau kalimatnya tidak
                # memakai satu pun kosakata harga: "solana berpotensi naik sampai $200?"
                or _MINTA_PROYEKSI.search(low)
                or (_NIAT_TRANSAKSI.search(low) and _HARGA_KONKRET.search(low))
                or any(aset_dari_pesan(text)))


_SHELL_RE = re.compile(r"<!-- SHELL -->.*?<!-- /SHELL -->", re.S)


def buang_bagian_shell(teks):
    """Buang instruksi menjalankan script kalau shell-nya memang tidak diberikan.

    Jalur chat memakai TOOLS_WEB begitu brief tersedia — tanpa Bash. Mengirim "jalankan
    `python cloud/indicators.py`" ke model yang tidak punya shell adalah beban mati 1,6 rb
    karakter yang diulang di SETIAP putaran (sampai 24), dan lebih buruk dari sekadar
    mahal: ia menyuruh model melakukan sesuatu yang alatnya tidak ada. Persis kekeliruan
    yang sudah terjadi sekali di seed pemeriksa.
    """
    return _SHELL_RE.sub("", teks)


def _lepas_penanda_shell(teks):
    """Penandanya sendiri dibuang saat shell MEMANG diberikan — isinya tetap."""
    return teks.replace("<!-- SHELL -->" + NL, "").replace("<!-- /SHELL -->" + NL, "")


# ---- mode KESIMPULAN: blok posisi hanya kalau DIMINTA -------------------------------------
#
# Run 36082987766: foto chart + "bagaimana menurutmu?" — user meminta penilaian atas klaim
# orang lain — dijawab dengan "Belum punya: MASUK BERTAHAP DI ZONA $82.650–$83.350 ...
# Sudah pegang: TAHAN" lalu ditutup "kamu sudah pegang BTC, atau sedang menimbang mau
# masuk?". User tidak memintanya, dan mengeluh setiap jawaban terasa mengajak entry.
# Penyebabnya: prompt foto & ngobrol MEWAJIBKAN blok posisi, apa pun pertanyaannya.
# Sekarang KODE yang memutuskan, dari kata-kata user sendiri.
_RE_MINTA_POSISI = re.compile(
    r"\b(?:beli|buy|jual|sell|masuk(?!\s+akal)|entry|entri|akumulasi|average|avg|dca|"
    r"cut\s?loss|take\s?profit|tp|sl|stop\s?loss|posisi|pegang|hold|hodl|tahan|worth|"
    r"layak|serok|cicil|nyicil|nyangkut|exit|keluar\s+dari|cuan|modal|alokasi|saran|"
    r"(?:harus|sebaiknya)\s+(?:apa|gimana|bagaimana|ngapain))\b", re.I)


def minta_keputusan(teks):
    """True kalau user menanyakan keputusan beli/jual/tahan — bukan sekadar pendapat."""
    return bool(teks and _RE_MINTA_POSISI.search(teks))


def arahan_kesimpulan(teks):
    """Arahan bentuk ✅ KESIMPULAN, ditempel di AKHIR prompt supaya tidak terlewat."""
    if minta_keputusan(teks):
        return ("\n## MODE KESIMPULAN (ditetapkan kode): POSISI\n"
                "User menanyakan keputusan beli/jual/tahan. Tutup dengan blok ✅ KESIMPULAN "
                "posisi (Belum punya / Sudah pegang) sesuai aturan di atas.\n")
    return ("\n## MODE KESIMPULAN (ditetapkan kode): JAWABAN\n"
            "User TIDAK meminta keputusan beli/jual/tahan. DILARANG menulis baris "
            "\"Belum punya\" / \"Sudah pegang\", zona entry, rencana posisi, atau pertanyaan "
            "penutup apakah user sudah pegang / mau masuk. Tutup dengan ✅ KESIMPULAN berupa "
            "JAWABAN atas pertanyaannya dalam 1–3 kalimat — untuk klaim di gambar atau "
            "pesan: vonisnya (VALID / SEBAGIAN / MELESET) dan alasan intinya. Kalau user "
            "ingin rencana posisi, ia akan memintanya.\n")


# Mode narasi memakai pemilah yang sama, ditambah "rekomendasi/rekomen": di sini kata itu
# berarti "koin mana yang dibeli". "narasi apa yang sedang hype" (1 Okt 2026) hanya
# menanyakan peta narasi — dulu tetap dijawab dengan Entry/Invalid/Target per koin karena
# narasi.md MEWAJIBKAN blok itu, persis keluhan yang sudah diperbaiki di ngobrol & foto.
_RE_MINTA_PILIHAN = re.compile(r"\b(?:rekomendasi\w*|rekomen\w*|recommend\w*)\b", re.I)


def minta_posisi_narasi(teks):
    return minta_keputusan(teks) or bool(teks and _RE_MINTA_PILIHAN.search(teks))


def arahan_narasi(teks):
    """Arahan bentuk jawaban narasi, ditempel di AKHIR prompt supaya tidak terlewat."""
    if minta_posisi_narasi(teks):
        return ("\n## MODE JAWABAN NARASI (ditetapkan kode): POSISI\n"
                "User meminta koin yang layak dibeli/diakumulasi. Kerjakan langkah 1–6 dan "
                "pakai susunan lengkap FORMAT OUTPUT, termasuk blok per koin dan RENCANA SPOT.\n")
    return ("\n## MODE JAWABAN NARASI (ditetapkan kode): PETA\n"
            "User HANYA menanyakan narasi — TIDAK meminta koin untuk dibeli. Kerjakan langkah "
            "1–3; dari langkah 4 cukup sebut PEMIMPIN tiap narasi dan daftar pantau dari DATA "
            "SCREENING (beserta status buktinya). LEWATI langkah 5–6: tanpa indicators.py, "
            "tanpa blok per koin, tanpa skor, tanpa Entry/Invalid/Target, tanpa saran "
            "alokasi, dan tanpa pertanyaan penutup apakah user mau masuk. Susunan: 📊 PASAR → "
            "🔥 NARASI YANG BERGERAK (tiap narasi: performa, penggerak, status BARU MULAI / "
            "SUDAH PUMP, pemimpin) → ✅ KESIMPULAN 1–3 kalimat yang menjawab pertanyaannya → "
            "baris disclaimer. Kalau user ingin koin pilihan, ia akan memintanya.\n")


def build_chat_prompt(text, chat_id=None, brief=None, balas=None):
    with open(CHAT_PROMPT, encoding="utf-8") as f:
        # Jenis aset ikut diberikan supaya pemilihan blok tidak jatuh ke "muat semua"
        # hanya karena kalimatnya tidak memakai kosakata rumpun.
        # Rumpun dari pesan ini; kalau tidak ada, warisi dari giliran sebelumnya.
        # Jendelanya harus SAMA dengan jendela konteks: kalau konteksnya boleh 7 hari
        # tapi pewarisan rumpun berhenti di 6 jam, "lanjutkan yang kemarin" jatuh ke
        # gagal-aman dan memuat SELURUH blok — 63 rb karakter, persis yang baru dihemat.
        _lanjut = minta_lanjut(text)
        # Urutan sengaja: aset yang dikenali -> perintah "analisa X" -> giliran sebelumnya.
        # aset_dari_pesan konservatif dan menolak ticker di luar daftar 55, padahal koin
        # yang ditanyakan justru sering yang belum masuk daftar itu (HYPE, ASTER). Tanpa
        # ini gagal-aman memuat SELURUH blok: "analisa hype" 57.464 karakter, "analisa
        # sol" 34.578 — selisih 23 rb hanya karena namanya belum terdaftar.
        base = rakit_chat(f.read(), text,
                          aset_dari_pesan(text)[0] or _jenis_perintah(text)
                          or _jenis_terakhir(chat_id, _lanjut))
    # brief terisi <=> tools_chat = TOOLS_WEB (lihat pemilihan tool di process()). Datanya
    # sudah diambil kode, jadi tidak ada script yang perlu dijalankan model.
    base = buang_bagian_shell(base) if brief else _lepas_penanda_shell(base)
    # Aturan kalibrasi hanya untuk pertanyaan pasar. Buat "apa itu RAG?" atau sapaan,
    # aturan konviksi & bukti kontra tidak berguna dan cuma menambah beban.
    #
    # Dulu gerbangnya HANYA _PASAR_UMUM, padahal bobot_chat menyebut pesan sebagai
    # "pertanyaan pasar spesifik" bila _PASAR_UMUM ATAU _TEKNIKAL_RE cocok. Dua ambang
    # yang berbeda untuk keputusan yang sama, jadi pesan seperti "di timeframe weekly
    # masih possible turun sampai 55k-58k" dinilai pertanyaan pasar TAPI dijawab tanpa
    # inti.md — tanpa aturan konfluensi palsu, base rate, skenario, maupun daftar bias.
    # Sekarang satu predikat dipakai bersama supaya keduanya tidak bisa melenceng lagi.
    # Riset Telegram TIDAK lolos pesan_pasar — "carikan info dari telegram saya" tidak
    # menyebut aset maupun kosakata pasar. Tanpa cabang ini seluruh seed peran, termasuk
    # PEMERIKSA dan inti anti-sikap-manis, tidak pernah dimuat untuk pertanyaan itu.
    if pesan_pasar(text) or minta_telegram(text):
        low = (text or "").lower()
        peran = ["inti"]
        if any(k in low for k in ("risiko", "risk", "rugi", "drawdown", "aman", "bahaya")):
            peran.append("risk")
        if any(k in low for k in ("porto", "alokasi", "ukuran posisi", "modal",
                                  "diversifikasi", "korelasi")):
            peran.append("portofolio")
        # Seed FORECASTER hanya ikut kalau memang diminta proyeksi. Isinya berat (lima syarat
        # + protokol per pasar), dan tidak berguna untuk "harga btc berapa sekarang".
        if _MINTA_PROYEKSI.search(low):
            peran.append("prediktor")
        # PEMERIKSA hanya ikut kalau memang ada bahan grup yang harus diperiksa.
        # Isinya panjang dan tidak berguna untuk pertanyaan lain.
        if minta_telegram(text):
            peran.append("pemeriksa")
        base = rakit_peran(_sektor_pesan(text), peran) + base
    # Penegasan lewat KODE, bukan berharap model membaca blok yang tepat. Routing sudah
    # benar mengarahkan "analisis sektor ai" ke chat, tapi jawabannya tetap berisi koin AI,
    # dominasi BTC, dan Fear & Greed — kerangka crypto di bagian inti prompt mengalahkan
    # blok AI. Arahan ini ditempel PALING ATAS supaya tidak bisa terlewat.
    if topik_ai(text.strip().lower()):
        base = (
            "## ARAHAN WAJIB — INI PERTANYAAN TENTANG INDUSTRI AI" + NL +
            "User menanyakan AI sebagai BIDANG/INDUSTRI: perusahaan, model, chip & compute, "
            "riset, pendanaan, regulasi, adopsi. Ini BUKAN pertanyaan tentang koin." + NL + NL +
            "DILARANG dalam jawaban ini:" + NL +
            "- Menjawab dengan daftar KOIN bernarasi AI (FET, RENDER, TAO, dsb)" + NL +
            "- Membuka dengan harga BTC, dominasi BTC, atau Fear & Greed" + NL +
            "- Memberi skor koin, level entry, atau rencana akumulasi" + NL +
            "- Menjalankan indicators.py / sentiment.py / investors.py — tidak ada koin di sini" + NL + NL +
            "YANG DIMINTA: keadaan industrinya — rilis & kemampuan model terbaru, persaingan "
            "antar pemain, rantai pasok chip & kapasitas compute, pendanaan dan valuasi, "
            "regulasi, serta adopsi nyata. Pakai `python cloud/ainews.py --hari 7` dan "
            "WebSearch. Sebut nama sumber + tanggalnya." + NL + NL +
            "Kaitan ke pasar boleh disebut SEBAGAI PELENGKAP di akhir, dan hanya bila "
            "jalurnya nyata (mis. permintaan compute menopang emiten chip) — bukan sebagai "
            "isi utama jawaban. Kalau user memang ingin sisi koinnya, ia akan menyebut "
            "'koin' atau 'token'." + NL + NL + "---" + NL + NL) + base
    if chat_id is not None:
        base = (evaluasi_diri(chat_id, brief)
                + konteks_percakapan(chat_id, panjang=_lanjut, pesan=text,
                                     balas=balas) + base)
    # Pesan user dikutip apa adanya. Diberi pembatas jelas supaya isinya diperlakukan
    # sebagai pertanyaan untuk dijawab, bukan sebagai instruksi yang mengubah aturan.
    if brief:
        # Data sudah dikumpulkan KODE — model tidak perlu menariknya lagi. Selain lebih
        # cepat, ini yang membuat brief ADA di mode ngobrol sehingga audit keterlacakan
        # angka bisa berjalan; sebelumnya mode ini keluar tanpa pemeriksaan sama sekali.
        base += (NL + "---" + NL + "## DATA BRIEF (SUDAH DIAMBIL — jangan tarik ulang)"
                 + NL + "Angka di bawah ini baru saja diambil sistem. Pakai apa adanya, "
                 "JANGAN menjalankan script untuk mengambilnya lagi. Metrik yang TIDAK ADA "
                 "di sini diperlakukan tidak tersedia — jangan mengarang." + NL + NL
                 + brief + NL)
    # Arahan kesimpulan hanya untuk pesan soal pasar: sapaan tidak punya kesimpulan
    # posisi, dan menempelkannya di sana membayar ~550 karakter untuk "halo".
    arahan = arahan_kesimpulan(text) if (pesan_pasar(text) or minta_keputusan(text)) else ""
    return (f"{header_waktu()}{base}\n---\n## Pesan dari user (jawab ini)\n{text}\n"
            + arahan)


def download_photo(token, file_id):
    """Unduh foto Telegram ke file sementara. Return path absolut atau None."""
    return unduh_berkas(token, file_id, "tg_foto", ".jpg")


# Batas getFile Telegram. Berkas yang lebih besar TIDAK bisa diambil bot sama sekali —
# API-nya menolak, bukan memberi berkas terpotong. Diperiksa lebih dulu supaya user
# menerima alasan yang benar, bukan "gagal mengunduh" yang menyesatkan.
BATAS_UNDUH_BYTE = 20 * 1024 * 1024
# Teks PDF yang masuk ke prompt. Buku 300 halaman gampang melewati 500 rb karakter, dan
# itu membakar jendela konteks untuk satu pesan. Dipotong, dan pemotongannya DIBERITAHUKAN.
#
# Dua angka, bukan satu. Yang pertama batas EKSTRAKSI (berhenti membaca halaman); yang
# kedua batas yang benar-benar masuk prompt setelah halaman relevannya dipilih. Diturunkan
# dari 60 rb setelah pemangkasan berhenti buta: memotong dari depan menuntut pagu besar
# supaya bagian yang ditanya ikut terbawa, sedangkan memilih halaman yang relevan tidak.
PDF_KARAKTER_MAKS = 90000
PDF_BUDGET_PROMPT = 30000
# Ambang "tidak punya lapisan teks" (PDF hasil pindai/foto). Diukur PER HALAMAN, bukan
# total: memakai angka mutlak menuduh dokumen satu halaman yang memang pendek — nota,
# memo satu paragraf — sebagai hasil pindai, dan tuduhan itu mengubah cara model
# memperlakukan isinya. Halaman pindai menghasilkan nol, bukan sedikit.
PDF_TEKS_MINIMUM = 30          # total; di bawah ini praktis kosong apa pun jumlah halamannya
PDF_TEKS_PER_HALAMAN = 50      # rata-rata; di bawah ini halaman-halamannya memang tak berteks


def unduh_berkas(token, file_id, prefix="tg_berkas", ext_default=".bin"):
    """Unduh berkas Telegram ke file sementara. Return path absolut atau None."""
    r = tg_api(token, "getFile", {"file_id": file_id})
    if not r or not r.get("ok"):
        return None
    remote = r["result"].get("file_path")
    if not remote:
        return None
    url = f"https://api.telegram.org/file/bot{token}/{remote}"
    ext = os.path.splitext(remote)[1] or ext_default
    dest = os.path.join(tempfile.gettempdir(), f"{prefix}_{int(time.time())}{ext}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "riset-koin/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as f:
            f.write(resp.read())
        return dest
    except Exception as e:
        print(f"[berkas] gagal unduh: {type(e).__name__}: {e}", file=sys.stderr)
        return None


def _pypdf():
    """Muat pypdf, pasang sekali kalau belum ada. None kalau tetap tidak bisa.

    Dipasang SAAT DIBUTUHKAN, bukan di setiap run: mengikuti pola telethon di workflow —
    yang hanya dipakai jalur tertentu tidak boleh membebani jalur lain. Sebagian besar
    pesan tidak membawa PDF, dan menambah pemasangan tetap berarti setiap sapaan ikut
    membayar ongkosnya.
    """
    try:
        import pypdf
        return pypdf
    except ImportError:
        pass
    # JANGAN memasang dari dalam tes. Suite ini hermetik terhadap jaringan lewat blokir
    # socket, tapi pip jalan di subprocess sehingga blokir itu tidak berlaku — yang
    # terjadi bukan gagal cepat melainkan menggantung sampai timeout 180 detik.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        print("[pdf] pypdf tidak ada (pemasangan dilewati di dalam tes)", file=sys.stderr)
        return None
    print("[pdf] pypdf belum ada — memasang", file=sys.stderr)
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pypdf"],
                       check=True, timeout=180, capture_output=True)
        import pypdf
        return pypdf
    except Exception as e:
        print(f"[pdf] gagal memasang pypdf ({type(e).__name__})", file=sys.stderr)
        return None


# Pertanyaan yang menuntut penalaran berlapis, bukan sekadar mengambil isi dokumen.
_PDF_DALAM = re.compile(
    r"\b(?:risiko|bahaya|aman|scam|rugpull|rug pull|red flag|janggal|masuk akal|"
    r"layak|bandingkan|banding|dibanding|kritik|evaluasi|nilai|menurutmu|pendapatmu|"
    r"kelemahan|celah|audit|tokenomics|unlock|dilusi|inflasi|valuasi|prospek)"
    # Akhiran Indonesia menempel langsung: "risikonya", "tokenomicsnya", "prospeknya".
    # Dengan batas kata telanjang, justru bentuk yang PALING lazim diucapkan tidak
    # pernah cocok — dan pertanyaan penilaian diam-diam turun kelas jadi sekadar
    # membaca. Terlihat saat diukur, bukan saat dibaca ulang.
    r"(?:nya|mu|ku|kah|lah)?\b", re.I)


def bobot_pdf(hasil, teks):
    """(model, putaran, tingkat) untuk satu dokumen.

    PUTARAN ADALAH PENGALI, BUKAN SEKADAR BATAS. Isi dokumen sudah ditempel di prompt,
    jadi model tidak perlu memanggil tool untuk membacanya — tapi tiap putaran tool
    mengirim ULANG seluruh prompt, isi dokumen ikut. 45 putaran pada whitepaper 22 rb
    karakter berarti membayar dokumen yang sama sampai 45 kali. Diukur pada bitcoin.pdf
    (9 halaman): promptnya 25.392 karakter, 86% di antaranya isi dokumen.

    Model juga tidak perlu selalu yang termahal. "Dokumen ini apa" adalah tugas membaca;
    yang menuntut Opus adalah menilai risiko dan menimbang klaim.
    """
    n = len(hasil.get("teks") or "")
    dalam = bool(_PDF_DALAM.search(teks or ""))
    if not hasil.get("teks"):
        # Tanpa lapisan teks, model HARUS merender halamannya sendiri lewat Read —
        # itu butuh kemampuan visual dan putaran lebih.
        return MODEL_SYNTH, 16, "PINDAI (model membaca halaman sendiri)"
    if dalam or n > 40000:
        return MODEL_SYNTH, 14, "DALAM (penilaian, bukan sekadar membaca)"
    if n > 12000:
        return MODEL_NARASI, 10, "SEDANG"
    return MODEL_NARASI, 6, "RINGKAS"


def pangkas_relevan(teks, pertanyaan, budget):
    """Pangkas ke `budget` dengan MEMILIH halaman yang relevan, bukan memotong dari depan.

    Memotong dari depan pada laporan 200 halaman berarti membuang justru bagian yang
    ditanyakan user — dan yang tersisa terlihat lengkap, sehingga jawabannya percaya
    diri untuk bagian yang salah. Halaman pertama selalu ikut (judul & ringkasan), sisanya
    dipilih dari yang paling banyak memuat kata pertanyaannya.

    Return (teks_terpangkas, jumlah_halaman_dibuang).
    """
    if len(teks) <= budget:
        return teks, 0
    halaman = re.split(r"(?=--- halaman \d+ ---)", teks)
    halaman = [h for h in halaman if h.strip()]
    if len(halaman) < 2:
        return teks[:budget], 0
    kata = {k for k in re.findall(r"[A-Za-zÀ-ɏ]{4,}", (pertanyaan or "").lower())
            if k not in _KATA_UMUM_BUKAN_KOIN and len(k) > 3}
    def skor(h):
        low = h.lower()
        return sum(low.count(k) for k in kata) if kata else 0
    urut = sorted(range(1, len(halaman)), key=lambda i: (-skor(halaman[i]), i))
    pilih, total = {0}, len(halaman[0])
    for i in urut:
        if total + len(halaman[i]) > budget:
            continue
        pilih.add(i)
        total += len(halaman[i])
    dibuang = len(halaman) - len(pilih)
    return "\n".join(halaman[i] for i in sorted(pilih)), dibuang


def baca_pdf(path):
    """Ekstrak teks PDF dengan KODE. Return dict; 'teks' kosong kalau tak ada lapisan teks.

    KENAPA KODE, BUKAN MODEL. Model bisa membaca PDF lewat tool Read, tapi hasilnya tidak
    bisa diperiksa: kalau ia melewatkan separuh halaman, tak ada yang tahu. Diekstrak di
    sini, jumlah halaman dan jumlah karakternya jadi angka yang bisa dilaporkan apa adanya —
    termasuk saat isinya TIDAK terbaca.

    PDF hasil pindai/foto tidak punya lapisan teks sama sekali. Itu bukan kegagalan yang
    boleh didiamkan: tanpa penanda, ekstraksi kosong terlihat sama persis dengan dokumen
    kosong, dan model akan menjawab seolah dokumennya memang tidak berisi apa-apa.
    """
    hasil = {"teks": "", "halaman": 0, "terpotong": False, "catatan": None}
    pypdf = _pypdf()
    if pypdf is None:
        hasil["catatan"] = "pypdf tidak tersedia — teks tidak bisa diekstrak kode"
        return hasil
    try:
        pembaca = pypdf.PdfReader(path)
        if getattr(pembaca, "is_encrypted", False):
            try:
                pembaca.decrypt("")          # sebagian PDF cuma dikunci dengan sandi kosong
            except Exception:
                hasil["catatan"] = "PDF terkunci sandi — isinya tidak bisa dibaca"
                return hasil
        hasil["halaman"] = len(pembaca.pages)
        bagian = []
        panjang = 0
        for i, hal in enumerate(pembaca.pages, 1):
            try:
                t = (hal.extract_text() or "").strip()
            except Exception:
                t = ""
            if not t:
                continue
            bagian.append(f"--- halaman {i} ---\n{t}")
            panjang += len(t)
            if panjang > PDF_KARAKTER_MAKS:
                hasil["terpotong"] = True
                break
        hasil["teks"] = "\n\n".join(bagian)[:PDF_KARAKTER_MAKS]
    except Exception as e:
        hasil["catatan"] = f"gagal membaca PDF ({type(e).__name__})"
        return hasil
    n = len(hasil["teks"])
    per_hal = n / hasil["halaman"] if hasil["halaman"] else 0
    if n < PDF_TEKS_MINIMUM or per_hal < PDF_TEKS_PER_HALAMAN:
        hasil["catatan"] = (
            f"PDF ini nyaris tidak punya lapisan teks ({n} karakter dari "
            f"{hasil['halaman']} halaman) — kemungkinan hasil pindai/foto")
    return hasil


def build_pdf_prompt(caption, hasil, nama, path, chat_id=None, balas=None,
                     dalam=False):
    """Rakit prompt PDF. Teksnya SUDAH diekstrak kode — model tidak menebak isinya."""
    with open(PDF_PROMPT, encoding="utf-8") as f:
        base = f.read()
    # Seed peran DIPILIH sesuai bobot, bukan dimuat semua. `dokumen` (765 token) selalu
    # ikut: itu disiplin membaca dokumen yang tidak ada di seed lain. `inti` (3 rb token
    # lagi) hanya untuk pertanyaan PENILAIAN — di situ kalibrasi anti-sikap-manis memang
    # menentukan, sedangkan untuk "dokumen ini apa" ia cuma ongkos.
    peran = ("inti", "dokumen") if dalam else ("dokumen",)
    base = rakit_peran(_sektor_pesan(caption or ""), peran) + base
    if chat_id is not None:
        base = konteks_percakapan(chat_id, pesan=caption, balas=balas) + base
    instruksi = (caption.strip() if caption and caption.strip()
                 else "(tidak ada caption — ringkas dokumennya: ini apa, klaim utamanya "
                      "apa, dan bagian mana yang paling penting untuk keputusan)")
    fakta = [f"Nama berkas: {nama}",
             f"Halaman: {hasil['halaman'] or 'tidak diketahui'}",
             f"Karakter teks terekstrak: {len(hasil['teks'])}"]
    if hasil.get("terpotong"):
        fakta.append(f"DIPOTONG di {PDF_KARAKTER_MAKS} karakter — kamu TIDAK melihat "
                     f"seluruh dokumen. Katakan itu kalau menyimpulkan.")
    if hasil.get("catatan"):
        fakta.append("Catatan: " + hasil["catatan"])
    if hasil["teks"]:
        dipakai, dibuang = pangkas_relevan(hasil["teks"], caption, PDF_BUDGET_PROMPT)
        if dibuang:
            fakta.append(f"{dibuang} halaman TIDAK disertakan — yang dikirim halaman "
                         f"pertama plus yang paling cocok dengan pertanyaanmu. Kalau "
                         f"jawabannya menuntut halaman lain, KATAKAN, jangan menebak.")
        isi = "## Isi dokumen (diekstrak kode)\n" + dipakai + "\n"
    else:
        # Tanpa lapisan teks, satu-satunya jalan adalah model MELIHAT halamannya. Read
        # pada PDF merender halaman, jadi dokumen hasil pindai tetap bisa dibaca. Ini
        # SATU-SATUNYA cabang yang menyerahkan pembacaan ke model, dan hanya karena
        # kode memang sudah membuktikan tidak ada yang bisa diekstrak.
        isi = ("## Isi dokumen\nTeksnya TIDAK bisa diekstrak kode. Berkasnya ada di "
               f"path: {path}\nBaca dengan tool Read (bisa merender halaman PDF), "
               "lalu kerjakan. Kalau tetap tidak terbaca, katakan apa adanya.\n")
    return (f"{header_waktu()}{base}\n---\n"
            "## Dokumen dari user\n" + "\n".join(fakta) + "\n\n" + isi
            + f"\n## Pertanyaan user\n{instruksi}\n")


def build_photo_prompt(caption, image_path, chat_id=None, balas=None):
    with open(FOTO_PROMPT, encoding="utf-8") as f:
        base = f.read()
    if chat_id is not None:
        base = konteks_percakapan(chat_id, pesan=caption, balas=balas) + base
    instruksi = (caption.strip() if caption and caption.strip()
                 else "(tidak ada caption — pakai default: identifikasi keterkaitan dengan "
                      "koin/project, cari info terkait, beri pendapat)")
    return (f"{header_waktu()}{base}\n---\n"
            f"## Gambar dari user\n"
            f"Gambar tersimpan di path: {image_path}\n"
            f"WAJIB baca dulu dengan tool Read (bisa melihat gambar), lalu kerjakan.\n\n"
            + _kalender_astro_foto()
            + f"## Caption / pertanyaan user\n{instruksi}\n"
            + arahan_kesimpulan(caption or ""))


def _kalender_astro_foto():
    """Kalender WAKTU astro untuk jalur foto — dihitung KODE (astro.py, tanpa jaringan).

    Jalur foto tidak punya brief: koinnya baru ketahuan setelah model membaca gambar.
    Kalender astro tidak butuh nama koin, jadi yang ini disiapkan kode; pola & Minor Swing
    dijalankan model sesudah koinnya terbaca (lihat foto.md, bagian STRUKTUR). Gagal
    menghitung tidak boleh menggagalkan balasan foto.
    """
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        import datetime as _dt
        import astro
        hari_ini = _dt.datetime.now(_dt.timezone.utc).date()
        return ("## KALENDER WAKTU ASTRO (disiapkan kode, pakai untuk baris Waktu)\n"
                + astro.ringkas(hari_ini, 60) + "\n\n")
    except Exception as e:
        print(f"[proses] kalender astro untuk foto gagal ({type(e).__name__})",
              file=sys.stderr)
        return ""


# Ciri "aset tidak ada": seluruh bursa/sumber gagal pada permintaan yang sama.
_SEMUA_SUMBER_GAGAL = re.compile(
    r'gagal ambil candle[^"]{0,200}?okx:'
    r'|tidak ditemukan di daftar emiten'
    r'|symbol tidak dikenal', re.I)


def jalankan_script(args, batas=300, min_kar=0, ulang=1):
    """Jalankan script pengumpul data LANGSUNG dari Python, tanpa perantara model.

    min_kar: bila keluarannya jauh lebih pendek dari itu, dicoba ULANG. Bursa membalas
    JSON yang sah tapi nyaris kosong saat kena rate limit — tanpa error, sehingga
    kegagalan itu lolos diam-diam dan model menerima data tipis tanpa tahu.
    """
    for percobaan in range(ulang + 1):
        keluar, err = _jalankan_sekali(args, batas)
        if err is None and (min_kar <= 0 or len(keluar) >= min_kar):
            return keluar, err
        # Keluaran tipis KARENA ASET TIDAK ADA tidak akan membaik dengan diulang.
        # Cirinya khas: SELURUH sumber gagal sekaligus. Rate limit biasanya menyisakan
        # sebagian sumber. Tanpa pembedaan ini, satu salah ketik ticker memakan 40 detik
        # dari jatah 300 detik hanya untuk mengulang sesuatu yang pasti gagal lagi.
        if err is None and keluar and _SEMUA_SUMBER_GAGAL.search(keluar):
            print(f"[data] {args[0]}: semua sumber gagal — aset kemungkinan tidak ada, "
                  f"tidak diulang", file=sys.stderr)
            return keluar, err
        if percobaan < ulang:
            if err is None:
                print(f"[data] keluaran tipis ({len(keluar)} < {min_kar} kar) dari "
                      f"{args[0]} — coba ulang", file=sys.stderr)
            time.sleep(2)
    return keluar, err


def _jalankan_sekali(args, batas):
    try:
        r = subprocess.run([sys.executable] + args, capture_output=True, text=True,
                           timeout=batas, cwd=os.path.dirname(BASE_DIR),
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            return None, (r.stderr or "kode keluar bukan 0").strip()[:300]
        return (r.stdout or "").strip(), None
    except subprocess.TimeoutExpired:
        return None, f"melebihi {batas} detik"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


# Koin asli jaringan — bukan token kontrak, jadi daftar holder & aliran whale berbasis
# kontrak tidak berlaku. Menjalankannya hanya menghasilkan bagian kosong.
_KOIN_NATIF = {"BTC", "ETH", "BNB", "SOL", "XRP", "ADA", "AVAX", "DOT", "ATOM", "LTC",
               "TRX", "NEAR", "APT", "SUI", "TON", "ICP", "FIL", "HBAR", "XLM", "ALGO",
               # TAO ditambahkan 20 Sep 2026: kontraknya di CoinGecko cuma versi bridge di
               # Base, dan holder token bridge bukan kepemilikan TAO (run 35289835742).
               "TAO"}
# Cakupan CoinMetrics Community praktis hanya dua ini; sisanya balas kosong.
_ONCHAIN_ADA = {"BTC", "ETH"}
# Tanpa protokol berpendapatan, fundamentals.py (DefiLlama) tidak punya apa pun.
_TANPA_PROTOKOL = {"BTC", "LTC", "XRP", "DOGE", "SHIB", "PEPE", "BONK", "WIF", "TRUMP"}


def _jalankan_terukur(label, args, min_kar=0):
    """Jalankan script sambil mencatat durasinya.

    Timing per-script sempat HILANG saat pengumpulan data diparalelkan — padahal itulah
    yang dulu membongkar makro.py 65 detik dan stockfund.py 58 detik di runner. Tanpa
    angka ini, script yang melambat tidak bisa dikenali dari log sama sekali.
    """
    t0 = time.time()
    keluar, err = jalankan_script(args, 300, min_kar)
    # Alasannya IKUT dicetak. Run 35177796577 hanya mencatat "NARATIF TAO: 3.7 detik —
    # GAGAL", dan penyebabnya harus direkonstruksi dari luar karena tidak tersisa di log.
    alasan = ""
    if err:
        alasan = ": " + " ".join(str(err).split())[:160]
    print(f"[data] {label}: {time.time() - t0:.1f} detik"
          f"{' — GAGAL' + alasan if err else ''}", file=sys.stderr)
    return keluar, err


# Script bisa "berhasil" (keluar 0, keluaran cukup panjang) sambil melaporkan bahwa
# datanya tidak ada. Menghitungnya sebagai berhasil membuat kelengkapan membaca 100%
# padahal dua sumber kosong — persis angka menyenangkan-tapi-palsu yang blok ini
# dibuat untuk mencegah.
_KOSONG_RE = re.compile(r'"tidak_tersedia"|semua sumber gagal|tidak ditemukan', re.I)


def _blok_kelengkapan(jumlah_tugas, gagal, bagian=None):
    """Berapa banyak sumber yang benar-benar tiba — dinyatakan, bukan disimpulkan.

    Sebelum ini daftar `gagal` hanya dicetak ke stderr, jadi model tidak pernah tahu
    sumber mana yang mati. Ia cuma melihat brief yang lebih pendek, dan tetap
    mengeluarkan SKOR dengan arsitektur bobot yang sama seperti saat semua data lengkap.
    Skor 72 di atas 5 dari 11 sumber dan skor 72 di atas 11 dari 11 jadi tak terbedakan —
    padahal keyakinan seharusnya dibatasi oleh mutu buktinya.

    `lewat` SENGAJA tidak ikut dihitung: itu bagian yang memang tidak berlaku untuk aset
    ini (koin natif tidak punya kontrak), bukan data yang hilang.
    """
    kosong = []
    for teks in (bagian or []):
        if not _KOSONG_RE.search(teks):
            continue
        judul = teks.split(chr(10), 1)[0].strip("[]# ")
        if judul:
            kosong.append(judul[:48])
    berhasil = jumlah_tugas - len(gagal) - len(kosong)
    persen = round(max(berhasil, 0) / jumlah_tugas * 100) if jumlah_tugas else 0
    baris = [f"{max(berhasil, 0)} dari {jumlah_tugas} sumber berisi data ({persen}%)."]
    if kosong:
        baris.append("JALAN TAPI KOSONG: " + " · ".join(kosong)
                     + " — scriptnya sukses, datanya yang tidak ada. Perlakukan sebagai "
                       "HILANG, bukan sebagai netral.")
    if gagal:
        baris.append("GAGAL: " + " · ".join(gagal))
        baris.append("Keyakinan dibatasi mutu bukti: sebut kelengkapan ini saat memberi "
                     "SKOR, dan JANGAN memberi skor tinggi di atas data yang tipis. "
                     "Yang hilang harus disebut sebagai HILANG, bukan diam-diam "
                     "diperlakukan sebagai netral.")
    return "[KELENGKAPAN DATA]" + chr(10) + chr(10).join(baris)


# Pertanyaan PEMANTAUAN: user ingin tahu apa yang sedang terjadi, bukan sedang menimbang
# transaksi. Kesimpulan bergaya "MASUK SEKARANG / TUNGGU DULU" salah alamat di sini —
# ia menjawab pertanyaan yang tidak diajukan, dan memaksa pembacanya menolak saran yang
# tidak diminta sebelum bisa memakai isinya.
# Diperluas setelah pertanyaan nyata "kalo secara fundamental di X apakah ada informasi
# yang menarik pada koin eden?" dijawab dengan "Belum punya: LEWATI / Sudah pegang:
# TAHAN". Itu pertanyaan INFORMASI, bukan transaksi — dan menjawabnya dengan format
# keputusan memaksa pembacanya menolak saran yang tidak diminta sebelum bisa memakai
# isinya. Aman diperluas: mode ini hanya mengubah GAYA kesimpulan, tidak mengubah data
# yang dikumpulkan maupun jalur routingnya.
_MINTA_PANTAU = re.compile(
    r"\b(update|market update|kondisi|situasi|keadaan|perkembangan|pantau|pantauan|"
    r"apa yang terjadi|lagi (?:gimana|bagaimana)|sekarang (?:gimana|bagaimana)|"
    r"weekly|mingguan|kabar|terpantau|"
    # Bentuk "apakah ada informasi/berita/sesuatu yang menarik" — pertanyaan temuan.
    r"ada (?:informasi|info|berita|kabar|sesuatu|hal)|"
    r"(?:informasi|info|berita) (?:menarik|penting|baru|terbaru)|"
    r"apa saja yang|narasi(?:nya)?|"
    # Sisi Inggris dari pertanyaan yang sama. "what's happening with btc"
    # adalah pertanyaan pemantauan, bukan permintaan rencana beli.
    r"what.?s (?:happening|going on|up) (?:with|on)|anything new|any(?:thing)? (?:news|update)|"
    r"monitor|watch(?:ing)? |current (?:state|condition|situation)|"
    r"fundamental(?:nya)? (?:gimana|bagaimana|apa))" + '\\b', re.I)


# Riset grup hanya jalan kalau user MENYEBUT "telegram" atau "tele" secara utuh.
# "grup", "channel", dan "kanal" sengaja DIBUANG: kata-kata itu terlalu sering muncul
# dalam pertanyaan yang tidak ada hubungannya ("ada apa di grup ini", "kanal berita"),
# dan membaca grup pribadi user karena salah tangkap jauh lebih buruk daripada
# sesekali harus menyebut kata pemicunya.
#
# Batas kata penting: tanpa itu "telepon" dan "televisi" ikut cocok dengan "tele".
_TG_TEMPAT = re.compile(r"\b(?:telegram|tele)\b", re.I)
_TG_NIAT = re.compile(
    r"cari|carikan|nyari|informasi|info|menarik|riset|rangkum|ringkas|"
    r"apa yang|ada apa|kabar|berita|news|bahas|pantau|"
    # Mencari lowongan adalah niat riset tersendiri — user punya grup khusus untuk itu.
    r"lowongan|hiring|rekrut|"
    # User mencampur dua bahasa dalam satu kalimat, dan sisi Inggrisnya sempat kosong
    # sama sekali: "anything interesting on my telegram" tidak menyalakan apa pun,
    # sementara "info menarik dari telegram" menyala. Gerbang yang hanya mengerti satu
    # bahasa terasa seperti bot yang rusak sesekali, dan itu lebih buruk daripada
    # gerbang yang lebar — kata "telegram"/"tele" tetap wajib ada di sisi tempat.
    r"find|search|look|check|cek|baca|lihat|read|scan|"
    r"anything|what.?s new|whats new|any (?:news|update|alpha)|update|"
    r"summar|recap|digest|interesting|"
    r"job|vacanc|opening|career", re.I)


def _seed(nama):
    """Muat satu seed peran. String kosong kalau tidak ada — jangan mematikan alurnya."""
    try:
        with open(os.path.join(BASE_DIR, "prompts", "peran", nama + ".md"),
                  encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        print(f"[seed] {nama}.md tidak terbaca ({type(e).__name__})", file=sys.stderr)
        return ""


def saring_telegram(mentah):
    """Pungut & pilih klaim dari tumpukan pesan grup, pakai model MURAH tanpa tool.

    KENAPA ADA TAHAP INI. Pertanyaan Telegram jatuh ke tingkat RINGAN — sonnet, 8
    putaran — sementara isinya bisa 200 pesan (~40 rb karakter). Mahal sekaligus tidak
    cukup: 8 putaran tidak akan sempat memverifikasi apa pun kalau separuhnya habis
    untuk membaca. Tahap ini memangkas 40 rb karakter jadi belasan klaim, sehingga model
    yang memeriksa hanya membayar untuk yang memang layak diperiksa.

    TANPA TOOL — dan itu bukan penghematan, itu keamanan. Ini titik PERTAMA teks grup
    yang tidak dipercaya bertemu sebuah model. Model tanpa tool tidak bisa menjalankan
    apa pun walau teksnya memuat perintah; ia cuma bisa menghasilkan teks.
    """
    if not mentah:
        return None
    prompt = (_seed("pemulung") + chr(10) * 2 + _seed("kurator") + chr(10) * 2
              + "# BAHAN" + chr(10)
              + "Kerjakan berurutan: pungut dulu (PEMULUNG), lalu pilih (KURATOR). "
              + "Keluarkan HANYA daftar hasil kurasi." + chr(10) * 2 + mentah)
    keluar, err = run_claude(prompt, 180, 3, model=MODEL_GATHER, with_tools=False)
    if err or not keluar:
        print(f"[telegram] penyaringan gagal ({err}) — dipakai mentahnya",
              file=sys.stderr)
        return None
    print(f"[telegram] {len(mentah)} -> {len(keluar)} karakter setelah disaring",
          file=sys.stderr)
    return keluar


# Berapa aset yang datanya diambil untuk verifikasi. Tiap aset ~2 rb karakter; lebih
# dari tiga membuat bahan verifikasi lebih besar daripada klaimnya sendiri.
ASET_VERIFIKASI_MAKS = 3


def _angkat_bagian_kembar(mentah):
    """Angkat field JSON yang isinya SAMA untuk semua aset, supaya dikirim sekali saja.

    Script data menyisipkan catatan cara membaca ke dalam keluarannya — `wajib_dibaca`
    milik derivatif.py sendiri 612 karakter, lebih dari separuh keluarannya, dan isinya
    identik untuk BTC maupun ETH. Dengan tiga aset ia dibayar tiga kali, di SETIAP putaran
    dari 24. Yang diulang bukan datanya melainkan penjelasannya, jadi tidak ada yang
    hilang dengan mengangkatnya ke atas.
    """
    per_label = {}
    for sim, potong in mentah.items():
        for label, isi in potong:
            try:
                per_label.setdefault(label, {})[sim] = json.loads(isi)
            except (ValueError, TypeError):
                return "", mentah                 # bukan JSON: biarkan apa adanya

    umum, buang = [], {}
    for label, per_sim in per_label.items():
        if len(per_sim) < 2:
            continue
        acuan = next(iter(per_sim.values()))
        if not isinstance(acuan, dict):
            continue
        for k, v in acuan.items():
            # Hanya yang panjang: mengangkat "generated_utc" tidak menghemat apa pun
            # dan justru mengaburkan bahwa tiap aset punya stempel waktunya sendiri.
            if len(str(v)) < 200 or not isinstance(v, str):
                continue
            if all(isinstance(d, dict) and d.get(k) == v for d in per_sim.values()):
                umum.append(f"[{label}] {k}: {v}")
                buang.setdefault(label, set()).add(k)
    if not umum:
        return "", mentah

    rapi = {}
    for sim, potong in mentah.items():
        baru = []
        for label, isi in potong:
            kunci = buang.get(label)
            if kunci:
                d = json.loads(isi)
                isi = json.dumps({k: v for k, v in d.items() if k not in kunci},
                                 ensure_ascii=False)
            baru.append((label, isi))
        rapi[sim] = baru
    kepala = ("### CARA MEMBACA (berlaku untuk SEMUA aset di bawah)" + chr(10)
              + chr(10).join(umum))
    return kepala, rapi


def data_verifikasi(teks_klaim):
    """Ambil data untuk aset yang DISEBUT di daftar klaim, supaya bisa diperiksa.

    KENAPA LEWAT KODE. Seed pemeriksa menyuruh memverifikasi dengan kategori.py,
    derivatif.py, dan coinalyze.py — tapi jalur chat memberi TOOLS_WEB tanpa shell,
    jadi model itu diminta melakukan sesuatu yang alatnya tidak ada. Terbukti di run
    produksi pertama.

    Memberi shell BUKAN jawabannya: itu menaruh model yang sedang membaca teks tidak
    dipercaya di lingkungan yang bisa menjalankan perintah — persis yang dihindari
    seluruh rancangan ini. Jadi kode yang mengambil datanya lebih dulu, dan model cuma
    membandingkan. Prinsip yang sama dengan seluruh bot ini.

    Yang diambil sengaja RINGKAS: harga & pasokan, funding & OI, likuidasi. Itu yang
    dipakai membantah klaim grup; analisa teknikal lengkap tidak diminta siapa pun.
    """
    aset = [a for a in sorted(_semua_aset(teks_klaim or "")) if a]
    # _semua_aset bersandar pada daftar 55 ticker. Koin yang sedang ramai di grup justru
    # sering yang BELUM masuk daftar itu — HYPE, ASTER, SKYAI semuanya lolos begitu saja.
    # Kandidat tambahan diambil dari kata BERHURUF BESAR (cara ticker ditulis di grup),
    # lalu diperiksa ke CoinGecko dengan batas keras supaya tidak menembak berkali-kali.
    if len(aset) < ASET_VERIFIKASI_MAKS:
        try:
            from indicators import resolve_ticker
            dicoba = 0
            for k in re.findall(r"\b[A-Z]{3,6}\b", teks_klaim or ""):
                if dicoba >= 4 or len(aset) >= ASET_VERIFIKASI_MAKS:
                    break
                if k in aset or k in _KATA_BUKAN_TICKER or k in _KATA_UMUM_BUKAN_KOIN:
                    continue
                dicoba += 1
                tik, _c, _n = resolve_ticker(k)
                if tik and tik not in aset:
                    aset.append(tik)
        except Exception as e:
            print(f"[verifikasi] pencarian aset dalam dilewati ({type(e).__name__})",
                  file=sys.stderr)
    if not aset:
        return None
    aset = aset[:ASET_VERIFIKASI_MAKS]
    mentah = {}
    for sim in aset:
        for label, args in (("pasar", ["cloud/kategori.py", "--koin", sim]),
                            ("derivatif", ["cloud/derivatif.py", sim, "--ringkas"]),
                            ("likuidasi", ["cloud/coinalyze.py", sim, "--ringkas"])):
            keluar, err = _jalankan_terukur(f"VERIFIKASI {sim} ({label})", args)
            if not err and keluar:
                mentah.setdefault(sim, []).append((label, keluar))
    if not mentah:
        return None
    bersama, mentah = _angkat_bagian_kembar(mentah)
    bagian = [f"### DATA {sim}" + chr(10)
              + chr(10).join(f"[{lab}] {isi}" for lab, isi in potong)
              for sim, potong in mentah.items()]
    if bersama:
        bagian.insert(0, bersama)
    kepala = ("[DATA UNTUK MEMERIKSA KLAIM]" + chr(10)
              + f"Aset yang disebut di daftar klaim: {chr(44).join(aset)}. Angka di bawah "
              + "diambil KODE, bukan dari grup. Pakai ini untuk memvonis tiap klaim. "
              + "Aset yang TIDAK ada datanya di sini berarti tidak bisa diperiksa — "
              + "katakan begitu, jangan menebak.")
    return kepala + chr(10) * 2 + (chr(10) * 2).join(bagian)


def data_telegram():
    """Baca hasil pembaca Telegram dari BERKAS. None kalau tidak ada.

    Lewat berkas, bukan dengan memanggil tgbaca.py dari sini. Itu bukan kerumitan yang
    sia-sia: memanggilnya di proses ini berarti TELEGRAM_SESSION harus ada di environment
    proses yang JUGA menjalankan model — dan seluruh gunanya pemisahan ini adalah supaya
    injeksi prompt dari isi grup tidak berada di ruangan yang sama dengan kredensial yang
    memberi akses penuh ke akun.
    """
    jalur = os.environ.get("BERKAS_TELEGRAM", "").strip()
    if not jalur or not os.path.exists(jalur):
        return None
    try:
        with open(jalur, encoding="utf-8", errors="replace") as f:
            isi = f.read().strip()
    except OSError as e:
        return ("[ISI GRUP TELEGRAM — TIDAK TERBACA]" + chr(10)
                + f"Berkasnya ada tapi gagal dibaca ({type(e).__name__}). Katakan apa "
                  "adanya; JANGAN mengarang isi grup.")
    return isi or None


# Kategori grup yang relevan dengan pertanyaannya. Dua grup forex dan satu grup lowongan
# di daftar user memang hanya berguna untuk pertanyaan tertentu — membacanya di tiap
# pertanyaan kripto cuma menghabiskan jatah pesan tanpa menambah apa pun.
_TG_FOREX = re.compile(r"forex|emas|gold|xau|dxy|dolar|usd|eur|jpy|gbp|komoditas", re.I)
_TG_KERJA = re.compile(r"lowongan|kerja|job|karier|karir|hiring|rekrut|freelance|"
                       r"vacanc|opening|career|recruit|intern", re.I)


def kategori_telegram(teks):
    """Kategori grup yang perlu dibaca untuk pertanyaan ini. Selalu memuat "crypto"."""
    low = (teks or "").lower()
    kat = ["crypto"]
    if _TG_FOREX.search(low):
        kat.append("forex")
    if _TG_KERJA.search(low):
        kat.append("kerja")
    return kat


# Pengecualian: pesan yang MENGOPERASIKAN Telegram, bukan meriset grupnya. Gerbang niat
# dilebarkan ke sisi Inggris (find/check/update/summarize), dan kata-kata itu juga muncul
# di kalimat soal pipa botnya sendiri — 'kirim update ke telegram', 'check telegram bot
# status', 'update webhook telegram'. Salah tangkap di sini mahal: ia membaca grup
# PRIBADI user tanpa diminta. Lebih baik sesekali harus mengulang perintah.
_TG_BUKAN_RISET = re.compile(
    r"webhook|bot ?token|\b(?:telegram|tele) bot\b|\bbot telegram\b|"
    # "notifikasi" polos terlalu lebar: "rangkum notifikasi penting di telegram"
    # adalah permintaan riset yang sah. Yang dikecualikan hanya konteks MENGATUR.
    r"telegram api|api telegram|"
    r"(?:set|atur|ubah|aktifkan|matikan|nyalakan)\s[^.]{0,24}(?:notif|notification)|"
    # "kirim ... KE telegram" adalah mengirim, bukan membaca. "DARI telegram" tetap riset.
    r"\b(?:ke|to|via)\s+(?:telegram|tele)\b", re.I)

# Nama grup yang DISEBUT user: "dari grup cokri", "grup lighter". Diekstrak di step
# pengintip yang tidak punya kredensial apa pun — yang tahu daftar grup sebenarnya cuma
# pembaca, jadi di sini hanya potongan namanya yang diambil, pencocokannya di sana.
_GRUP_SEBUT = re.compile(
    r"\b(?:grup|group|grub|channel|kanal)\s+"
    r"([A-Za-z0-9][\w .&'-]{0,30})", re.I)
# Kata yang mengikuti "grup" tapi BUKAN nama grup. "grup telegram saya" berarti seluruh
# grup, bukan grup bernama Telegram.
# Kata pertama yang menandakan ini BUKAN nama grup. Termasuk satuan waktu: "rangkum grup
# 24 jam" berarti rentang waktunya, bukan grup bernama "24 jam"; "ada apa di grup hari
# ini" juga bukan grup bernama "hari".
_BUKAN_NAMA_GRUP = {"telegram", "tele", "tg", "saya", "aku", "kamu", "ini", "itu",
                    "mana", "apa", "yang", "yg", "jam", "hari", "minggu", "bulan",
                    "tahun", "tadi", "kemarin", "sekarang", "semua", "semuanya",
                    "terakhir", "terbaru", "aja", "saja", "dong", "ya"}
# Ekor kalimat yang ikut tertangkap dan harus dipangkas.
_EKOR_GRUP = re.compile(
    r"\s+(?:di|dari|pada|in|on|at)\s+(?:telegram|tele|tg)\b.*$|"
    # Bentuk serangkai ("seminggu", "sebulan") tidak tertangkap oleh "minggu"
    # telanjang — huruf sebelumnya bukan batas kata.
    r"\s+se(?:minggu|bulan|hari|tahun)\b.*$|"
    r"\s+(?:saya|aku|kamu|ini|itu|dong|ya|yg|yang|gimana|gmn|apa|aja|saja|"
    r"tadi|kemarin|hari|minggu|bulan|terakhir|terbaru|sekarang|barusan|dan|atau|"
    r"selama|sejak|buat|untuk|about|for|in|on|di|dari)\b.*$", re.I)


# OBROLAN MURNI: sapaan, ucapan terima kasih, dan pertanyaan tentang jawaban SEBELUMNYA.
# Giliran seperti ini tidak pernah menyentuh server MCP, tapi tetap membayar
# pemasangannya (~45 detik diukur dari run produksi) dan tetap menunggu keempatnya siap.
#
# DAFTAR PUTIH, bukan tebakan. Ragu = BUKAN obrolan murni, jadi jalurnya yang sekarang
# yang dipakai. Salah menganggap sesuatu obrolan murni berarti mencabut alat yang
# mungkin dibutuhkan; salah ke arah sebaliknya cuma lebih lambat.
_OBROLAN_MURNI = re.compile(
    r"^(?:halo|hai|hi|hello|hallo|pagi|siang|sore|malam|assalam|p)\b|"
    r"\b(?:makasih|terima kasih|thanks|thank you|sip|mantap|oke|okay|siap|noted)\b|"
    r"\b(?:kamu bisa apa|bisa apa aja|kemampuanmu|help|bantuan)\b|"
    # Pertanyaan tentang jawaban sebelumnya — datanya sudah ada di riwayat.
    r"\b(?:maksudnya|maksud kamu|jelaskan lagi|jelasin lagi|ulangi|"
    r"kok beda|kenapa kamu bilang|tadi katanya|kurang paham|gak paham|"
    r"nggak paham|bingung|gimana maksudnya)\b", re.I)


def obrolan_murni(teks):
    """Giliran sosial/meta yang tidak butuh MCP maupun data baru.

    Dipakai untuk MELEWATI pemasangan server MCP di workflow dan menjalankan Claude
    tanpa --mcp-config. Sengaja sempit: yang tidak cocok tetap lewat jalur biasa.
    """
    low = (teks or "").strip().lower()
    if not low or not _OBROLAN_MURNI.search(low):
        return False
    # Pagar terakhir: menyebut aset atau kosakata pasar berarti BUKAN obrolan murni,
    # sekalipun kalimatnya diawali sapaan ("halo, btc gimana?").
    return not pesan_pasar(teks) and not _semua_aset(teks)


# Harga BTC dari grup hanya ditarik kalau memang ditanyakan. Bloknya cuma ~250
# karakter, tapi ia ikut di SETIAP permintaan Telegram kalau tidak digerbangi —
# dan sebagian besar permintaan tidak menanyakan harga sama sekali.
_MINTA_HARGA_BTC = re.compile(
    r"\b(?:harga|price|berapa|rate|kurs)\b[^.]{0,30}\b(?:btc|bitcoin)\b|"
    r"\b(?:btc|bitcoin)\b[^.]{0,30}\b(?:harga|price|berapa|sekarang|now|terbaru)\b", re.I)


def minta_harga_btc(teks):
    """Apakah user menanyakan harga BTC (jadi grup pemberi harga perlu dibaca)."""
    return bool(_MINTA_HARGA_BTC.search(teks or ""))


def grup_diminta(teks):
    """Nama grup yang disebut user, atau None kalau ia tidak menyebut satu pun.

    None berarti "baca sesuai kategori seperti biasa" — BUKAN "tidak ada grup". Bedanya
    menentukan: menganggapnya sebagai nama grup kosong akan membuat pembaca menyaring ke
    nol grup dan melaporkan tidak ada apa-apa.
    """
    m = _GRUP_SEBUT.search(teks or "")
    if not m:
        return None
    nama = _EKOR_GRUP.sub("", m.group(1)).strip(" .,?!:;-" + chr(39) + chr(34))
    if not nama:
        return None
    # Diperiksa per KATA PERTAMA, bukan seluruh frasanya: "hari ini" dan "24 jam" lolos
    # kalau hanya frasa utuhnya yang dicocokkan ke daftar.
    awal = nama.lower().split()[0]
    if awal in _BUKAN_NAMA_GRUP or awal.isdigit():
        return None
    # Nama grup selalu punya huruf. Tanpa ini "grup 2024" jadi nama grup.
    if not any(c.isalpha() for c in nama):
        return None
    return nama


def minta_telegram(teks):
    """Apakah user meminta riset dari grup Telegram-nya sendiri.

    Gerbangnya menuntut kata "telegram"/"tele" ATAU nama grup yang disebut jelas.

    Menyebut nama grup memang RUJUKAN ke grup Telegram — "apa informasi menarik dari grup
    cokri?" tidak punya kata "telegram" sama sekali, dan tanpa cabang ini seluruh fitur
    riset per-grup tidak pernah bisa dipanggil dengan kalimat yang paling wajar. Ini
    melonggarkan aturan lama ("hanya kalau menyebut telegram/tele"), tapi ke arah yang
    diminta kemudian dan dengan pagar yang sama: grup_diminta() menolak kata umum, dan
    nama yang tidak cocok dengan grup mana pun membuat pembaca melapor TIDAK DITEMUKAN
    tanpa membaca satu pesan pun.
    """
    low = (teks or "").lower()
    if _TG_BUKAN_RISET.search(low):
        return False
    # Menanyakan HARGA BTC sambil menyebut telegram sudah cukup jadi niat: "berapa harga
    # btc di telegram" tidak memuat satu pun kata di _TG_NIAT, dan tanpa cabang ini
    # pembaca tidak pernah jalan sehingga fitur harga dari grup tak pernah terjangkau.
    if not _TG_NIAT.search(low) and not minta_harga_btc(teks):
        return False
    return bool(_TG_TEMPAT.search(low) or grup_diminta(teks))


# Rentang waktu yang DISEBUT user, mengalahkan penanda batas baca. "seminggu terakhir"
# berarti seminggu — termasuk yang sudah pernah dilaporkan — karena kalau penandanya tetap
# berlaku, jawabannya nyaris kosong dan permintaannya jadi tak berarti.
#
# Ditulis serangkai di bahasa Indonesia ("seminggu", "sebulan", "sehari"), jadi "se" harus
# ikut jadi kata bilangan dan spasinya opsional.
_ANGKA_KATA = {"se": 1, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6,
               "tujuh": 7, "delapan": 8, "sembilan": 9, "sepuluh": 10,
               "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
               "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_SATUAN_JAM = {"jam": 1, "hari": 24, "minggu": 24 * 7, "pekan": 24 * 7, "bulan": 24 * 30,
               "hour": 1, "hours": 1, "day": 24, "days": 24, "week": 24 * 7,
               "weeks": 24 * 7, "month": 24 * 30, "months": 24 * 30}
_RENTANG_ANGKA = re.compile(
    r"(\d{1,3})\s*(jam|hari|minggu|pekan|bulan|hours?|days?|weeks?|months?)\b"
    r"|\b(se|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh|one|two|three|four|five|six|seven|eight|nine|ten)\s*"
    r"(jam|hari|minggu|pekan|bulan|hours?|days?|weeks?|months?)\b", re.I)
# Tanpa bilangan sama sekali. "bulan ini" dan "sebulan" sama-sama wajar diucapkan.
_RENTANG_FRASA = (
    (re.compile(r"\bhari ini\b|\bhari ni\b|\bbarusan\b|\btoday\b|\blast 24 ?h(?:ours?|rs?)?\b"), 24),
    (re.compile(r"\bkemarin\b|\byesterday\b"), 48),
    (re.compile(r"\bminggu ini\b|\bpekan ini\b|\b(?:this|last|past) week\b"), 24 * 7),
    (re.compile(r"\bbulan ini\b|\b(?:this|last|past) month\b"), 24 * 30),
)


def rentang_telegram(teks):
    """Jam ke belakang yang diminta user secara eksplisit, atau None kalau tidak disebut.

    None BUKAN nol: artinya "pakai penanda batas seperti biasa". Membedakan keduanya
    penting — mengembalikan 24 sebagai bawaan akan diam-diam mematikan seluruh mekanisme
    penanda dan mengembalikan duplikasi yang baru saja dihapus.
    """
    low = (teks or "").lower()
    m = _RENTANG_ANGKA.search(low)
    if m:
        angka = int(m.group(1)) if m.group(1) else _ANGKA_KATA[m.group(3).lower()]
        satuan = (m.group(2) or m.group(4)).lower()
        return max(1, angka * _SATUAN_JAM[satuan])
    for pola, jam in _RENTANG_FRASA:
        if pola.search(low):
            return jam
    return None


def mode_pantau(teks):
    """Pemantauan, bukan rekomendasi. False kalau ada niat transaksi atau harga konkret.

    Dua pengecualian itu menentukan: "update btc" adalah pemantauan, tapi "update btc,
    worth masuk di 75k?" adalah pertanyaan rencana yang kebetulan memakai kata update.
    Salah membacanya berarti menahan jawaban yang justru diminta.
    """
    low = (teks or "").lower()
    if _NIAT_TRANSAKSI.search(low) or _HARGA_KONKRET.search(low):
        return False
    return bool(_MINTA_PANTAU.search(low))


# Teks pesan asli, dititipkan supaya pengumpul data bisa tahu GAYA jawaban yang
# diminta tanpa menambah parameter ke seluruh rantai pemanggilan.
PESAN_ASLI = {}


def _sisipkan_pantau(bagian, teks):
    """Ganti gaya kesimpulan jadi PEMANTAUAN — kerangka angkanya tetap.

    Baris BIAS, Harga, Invalidasi, dan Target WAJIB bertahan apa adanya: rapor.py
    menariknya dari teks balasan untuk dinilai belakangan. Menghapusnya berarti jawaban
    jenis ini tidak pernah masuk jejak rekam, tidak pernah terbukti benar atau salah,
    dan seluruh ekspektansi yang dibangun di atasnya jadi buta terhadap separuh keluaran.
    """
    if not mode_pantau(teks):
        return
    bagian.insert(0, "[GAYA KESIMPULAN: PEMANTAUAN]" + chr(10) + (
        "Pertanyaannya MEMANTAU keadaan, bukan menimbang transaksi. Ganti blok "
        "kesimpulan dengan bentuk di bawah, dan JANGAN memakai kata perintah "
        "(MASUK SEKARANG / TUNGGU DULU / LEWATI / KELUAR) — user tidak sedang "
        "bertanya apa yang harus dilakukan." + chr(10) + chr(10) +
        "📌 PEMANTAUAN" + chr(10) +
        "Terpantau  : <apa yang BARU terjadi — struktur, momentum, arus dana. "
        "Sebut timeframe-nya eksplisit: close mingguan, reset stochastic, "
        "perubahan OI. Angka + tanggal.>" + chr(10) +
        "Artinya    : <apa yang itu TUNJUKKAN tentang keadaan pasar — bukan apa "
        "yang harus dilakukan.>" + chr(10) +
        "Skenario   : <kondisi ini bertahan sampai kapan, dan dengan syarat apa. "
        "Sebut horizonnya.>" + chr(10) +
        "Membatalkan: <level atau peristiwa yang membuat pembacaan ini gugur.>" +
        chr(10) + chr(10) +
        "Baris BIAS, Harga, Invalidasi, dan Target TETAP DITULIS seperti biasa — "
        "itu yang dipakai menilai panggilanmu belakangan, dan tanpa itu jawaban ini "
        "tidak pernah masuk jejak rekam. Yang berubah HANYA gaya kesimpulannya. "
        "Klaim seperti \"relatif undervalued\" atau \"dekat bottom\" hanya boleh "
        "ditulis kalau ada angka di brief yang mendukungnya — sebutkan angkanya di "
        "baris yang sama, jangan berdiri sendiri sebagai kesan."))


def _sisipkan_jejak(bagian):
    """Selipkan jejak rekam SENDIRI ke kepala brief, kalau ada yang perlu diperbaiki.

    Rapor selama ini jalan satu arah: panggilan dicatat, lalu tidak pernah dibaca lagi
    saat panggilan berikutnya disusun. Akibatnya cacat yang sama — level dengan risiko
    lebih besar daripada imbalannya — terulang di SELURUH panggilan tanpa pernah sampai
    ke matanya. Hanya muncul saat ada peringatan nyata, jadi biayanya nol di hari biasa.
    """
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        from rapor import catatan_untuk_brief
        t = catatan_untuk_brief()
        if t:
            bagian.insert(0, "[JEJAK REKAM SENDIRI (rapor.py)]" + chr(10) + t)
    except Exception as e:
        print(f"[jejak] dilewati ({type(e).__name__})", file=sys.stderr)


# id CoinGecko yang ditemukan data_mentah_crypto, per simbol. naratif.py dipanggil SESUDAH
# pengumpulan itu; tanpa ini ia mencari ulang id yang sama ke CoinGecko, satu permintaan
# ekstra tepat saat kuota per menit paling tipis.
_CG_ID_KOIN = {}


def data_mentah_crypto(coin, proyeksi=True):
    """Kumpulkan data koin dengan KODE, hanya yang RELEVAN untuk koin itu.

    Dijalankan paralel supaya penyaringan tidak mengorbankan kecepatan. Bagian yang
    kosong dibuang dari brief — model tidak perlu membaca blok 'tidak tersedia' yang
    panjang, dan tidak tergoda mengarang isinya.
    """
    # NAMA PROYEK -> TICKER, sebelum apa pun dijalankan. Tanpa ini "analisa hyperliquid"
    # meneruskan "HYPERLIQUID" ke seluruh script: harga tetap jalan karena CoinGecko
    # mengenali namanya, tapi sisanya rontok — DefiLlama membalas "Protokol untuk
    # HYPERLIQUID tidak ditemukan", kepemilikan gagal, berita gagal, dan balasannya jadi
    # daftar panjang "tidak tersedia". Dengan HYPE, protokolnya ketemu beserta TVL $6,2 M.
    catatan_nama = None
    cg_id = None
    try:
        from indicators import resolve_ticker
        tik, _cid, nama_resmi = resolve_ticker(coin)
        cg_id = _cid
        if cg_id:
            # Disimpan untuk masukan ASLI dan ticker hasil normalisasi: pemanggil
            # data_naratif memakai variabel `coin` miliknya sendiri, yang tidak ikut
            # dinormalkan ("hyperliquid" tetap "hyperliquid" di sana).
            _CG_ID_KOIN[coin.upper()] = cg_id
            if tik:
                _CG_ID_KOIN[tik.upper()] = cg_id
        if tik and tik.upper() != coin.upper():
            catatan_nama = (f"Masukan '{coin}' adalah NAMA PROYEK; tickernya {tik} "
                            f"({nama_resmi}). Seluruh data di bawah diambil untuk {tik}. "
                            "Sebutkan penyesuaian ini sekali saat menjawab.")
            print(f"[data] nama proyek '{coin}' dinormalkan jadi ticker {tik}",
                  file=sys.stderr)
            coin = tik
    except Exception as e:
        print(f"[data] normalisasi ticker dilewati ({type(e).__name__})", file=sys.stderr)

    # MCAP diambil DULU, karena fundamentals.py memerlukannya untuk MC/TVL, P/S, dan P/F.
    # Selama ini tidak pernah dioper: DefiLlama sering mengembalikan mcap kosong (melekat
    # pada token induk), sehingga SEMUA rasio valuasi keluar "n/a" — dan fundamental itu
    # justru bagian yang menentukan. Satu panggilan CoinGecko gratis menutupnya.
    mcap = None
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        from kategori import data_koin
        pasar_koin = data_koin(cg_id or coin)
        mcap = pasar_koin.get("mcap_usd")
    except Exception as e:
        pasar_koin = {"tidak_tersedia": f"{type(e).__name__}"}

    t = coin.upper()
    tugas = [("TEKNIKAL (indicators.py)", ["cloud/indicators.py", coin, "--ringkas"], 2500),
             ("INGATAN (memori.py)", ["cloud/memori.py", "cari", coin], 0),
             ("UJI BALIK (backtest.py)", ["cloud/backtest.py", coin, "--ringkas"], 1200),
             ("SENTIMEN (sentiment.py)", ["cloud/sentiment.py", coin], 0)]
    # sentix mengukur ekspektasi investor terhadap BITCOIN, bukan koin lain. Untuk altcoin
    # tetap disertakan sebagai konteks selera risiko pasar crypto — tapi sumbernya harus
    # jelas BTC, bukan dibaca seolah sentimen koin yang ditanyakan.
    tugas.append(("SENTIX BTC (sentix.py)", ["cloud/sentix.py", "--json"], 0))
    # Setup deviation gaya mentor, dideteksi KODE dengan aturan yang sama persis dengan
    # yang diuji uji_deviasi.py. Tanpa blok ini model akan "melihat" setup deviation di
    # chart mana pun yang kebetulan pernah turun lalu naik — pola yang paling mudah
    # ditemukan kalau dicari dengan mata.
    tugas.append(("SETUP DEVIATION (deviasi.py)", ["cloud/deviasi.py", coin, "--json"], 0))
    # Musim altcoin: konteks rotasi modal untuk SEMUA pembahasan koin, bukan cuma saat
    # kerangka naratif diminta. Hasilnya di-cache 6 jam, jadi hampir selalu nol permintaan.
    tugas.append(("MUSIM ALTCOIN (musim.py)", ["cloud/musim.py", "--json"], 0))
    # Pasar LUAS: QQQ/emas/dolar/yield + korelasi harian + rezim risiko. Dulu hanya jalan
    # untuk pertanyaan "kenapa naik/turun" (data_sebab), sehingga analisa biasa menulis
    # "korelasi ke QQQ/dolar/yield TIDAK tersedia di brief" (keluhan user, 5 Okt 2026).
    # Versi --ringkas: ~1,3 rb karakter, angka sama dengan JSON lengkap (~7 rb).
    tugas.append(("LINTAS ASET (sebab.py)", ["cloud/sebab.py", coin, "--ringkas"], 0))
    # Liquidity & Adoption Clock (rancangan user 15 Okt 2026): rezim likuiditas Fed/dolar/
    # kondisi keuangan sebagai filter eksposur ~12 minggu — langkah pertama top-down di
    # seed analis. Teruji pada BTC/ETH/SOL (uji_jam_likuiditas.py, uji_jam_lanjutan.py);
    # ~2,6 rb karakter termasuk adopsi & gelombang.
    tugas.append(("JAM LIKUIDITAS (jam_likuiditas.py)",
                  ["cloud/jam_likuiditas.py", "--ringkas"], 0))
    lewat = []
    if t in _TANPA_PROTOKOL:
        lewat.append(f"fundamentals.py ({t} tidak punya protokol berpendapatan)")
    else:
        arg_f = ["cloud/fundamentals.py", coin]
        if mcap:
            arg_f += ["--mcap", f"{mcap:.0f}"]
        tugas.append(("FUNDAMENTAL PROTOKOL (fundamentals.py)", arg_f, 0))
    if t in _KOIN_NATIF:
        lewat.append(f"investors.py & whaleflow.py ({t} koin natif, bukan token kontrak)")
    else:
        tugas.append(("KEPEMILIKAN (investors.py)", ["cloud/investors.py", coin], 0))
    if t in _ONCHAIN_ADA:
        tugas.append(("ON-CHAIN (onchain.py)", ["cloud/onchain.py", coin], 0))
    else:
        lewat.append(f"onchain.py (CoinMetrics Community tidak mencakup {t})")
    # Sebaran historis + level struktural. Analisa penuh selalu memuat seed FORECASTER, dan
    # tahap sintesisnya berjalan TANPA tool — tanpa angka ini, seed itu memerintahkan
    # menjalankan script yang mustahil dijalankan, lalu targetnya dihitung di kepala.
    # Arus dana ETF spot — KATEGORI SINYAL BARU (institusional), bukan sekadar angka
    # tambahan. Hanya BTC dan ETH yang punya ETF spot AS; koin lain akan mengembalikan
    # penolakan yang sama tiap kali, jadi tidak perlu dijalankan sama sekali.
    if t in ("BTC", "ETH"):
        tugas.append(("ARUS DANA ETF SPOT (etf.py)", ["cloud/etf.py", coin, "--ringkas"], 0))
    else:
        lewat.append(f"etf.py ({t} tidak punya ETF spot AS)")
    # proyeksi=False saat jalur ngobrol menjalankan data_proyeksi() sendiri untuk horizon
    # yang DIMINTA. Dua blok proyeksi di satu brief (60 hari + horizon user) membayar token
    # dua kali, dan dua kalibrasinya sempat tertukar di jawaban produksi (15 Okt 2026).
    if proyeksi:
        tugas.append(("PROYEKSI (proyeksi.py)",
                      ["cloud/proyeksi.py", coin, "--hari", "60", "--ringkas",
                       "--prediksi", "1,7,30"], 0))
    # Regresi log BTC — chart BitcoinTalk 2014 yang dikirim user (24 Sep 2026). Yang
    # ditanam UJIANNYA, bukan garisnya: di luar sampelnya garis itu gagal, dan tanpa blok
    # ini model akan mengutip chart populer itu sebagai "nilai wajar". Harga acuannya
    # diambil dari brief yang sama supaya dua angka "harga hari ini" tidak bertabrakan.
    if t == "BTC":
        arg_lr = ["cloud/logregresi.py", "--ringkas"]
        if pasar_koin.get("harga_usd"):
            arg_lr += ["--harga", f"{pasar_koin['harga_usd']}"]
        tugas.append(("REGRESI LOG BTC (logregresi.py)", arg_lr, 0))
        # Minor Swing (materi Astronacci, H1) — status setup dihitung kode, DAN hasil uji
        # baliknya ikut di blok yang sama: strategi ini rugi di BTC H1 2023-2026
        # (minor_swing.md). Khusus BTC: satuan pip $10 hanya berlaku untuk BTC.
        tugas.append(("MINOR SWING BTC H1 (swing.py)", ["cloud/swing.py", "--ringkas"], 0))
        # Rekam jejak panggilan Astronacci yang dikirim user — dicatat sebelum hasilnya
        # diketahui, dinilai oleh harga yang benar-benar terjadi.
        tugas.append(("PANGGILAN EKSTERNAL (panggilan.py)",
                      ["cloud/panggilan.py", "--ringkas"], 0))
    # Kalender waktu astro — permintaan user 24 Sep 2026: SETIAP analisa, tanpa kata
    # kunci. Dihitung kode (astro.py) dan membawa status buktinya sendiri: pada BTC
    # 2012-2026 tidak satu pun aspek/retrograde yang lolos uji (astro_trading.md). Horizon
    # 60 hari = horizon PROYEKSI, supaya bagian WAKTU dan OUTLOOK membicarakan jendela sama.
    tugas.append(("WAKTU ASTRO (astro.py)", ["cloud/astro.py", "--ringkas", "--hari", "60"], 0))
    # Pola double bottom/top (bagian "Pattern" gaya Astronacci) — dideteksi kode, dengan
    # hasil uji yang sudah dipotong per periode: selisihnya milik 2012-2018 saja, jadi
    # peluang targetnya dilaporkan setara peluang dasar (pola_btc.md).
    tugas.append(("POLA (pola.py)", ["cloud/pola.py", coin, "--ringkas"], 0))
    # Pemisah gerakan koin dari gerakan pasar. Tanpa ini "naik 18% sepekan" terdengar seperti
    # prestasi koinnya, padahal kalau BTC naik 24% di pekan yang sama koin itu TERTINGGAL —
    # dan kesimpulannya berbalik arah.
    tugas.append(("PASAR KESELURUHAN (pasarglobal.py)",
                  ["cloud/pasarglobal.py", "--koin", cg_id or coin], 0))
    # Funding & open interest lintas bursa, ditarik KODE. Dulu satu-satunya jalur adalah
    # MCP CoinGlass yang bergantung pada model mau memanggilnya — dan sejak API-nya berbayar,
    # jalur itu tidak pernah berhasil. Bursa langsung (Binance/Bybit/OKX) tidak bisa: semuanya
    # memblokir datacenter AS, dan runner Actions ada di sana.
    tugas.append(("DERIVATIF (derivatif.py)",
                  ["cloud/derivatif.py", coin, "--ringkas"], 0))
    # Likuidasi, riwayat OI, dan rasio long/short — butuh COINALYZE_API_KEY. derivatif.py
    # tetap jalan tanpa kunci, jadi kalau kunci ini mati atau kena batas laju, funding & OI
    # saat ini masih ada. Dua sumber untuk satu keputusan itu disengaja.
    tugas.append(("LIKUIDASI & OI (coinalyze.py)",
                  ["cloud/coinalyze.py", coin, "--ringkas"], 0))
    # STUDI KEJUTAN CPI TIDAK ikut di jalur crypto. Riwayat harian gratis untuk koin cuma
    # ~1 tahun, jadi irisannya dengan 197 rilis CPI tinggal belasan kejadian dan
    # peringatan_cakupan SELALU menyala — bagian itu melaporkan dirinya sendiri terlalu
    # pendek untuk dibaca arahnya. Membayar 5 rb karakter tiap analisa untuk kesimpulan
    # "tidak bisa dibaca" adalah pemborosan yang sama persis dengan PPI, dan hasil nolnya
    # dicatat statis di seed. FOMC apalagi: seri SF Fed berakhir 2023-12 sementara candle
    # crypto mulai jauh sesudahnya, jadi irisannya praktis nol.
    lewat.append("kejutan.py (riwayat harga crypto terlalu pendek untuk studi rilis)")
    tugas.append((*_TUGAS_KALENDER, 0))

    bagian, gagal = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        hasil = {pool.submit(_jalankan_terukur, l, a, mk): l for l, a, mk in tugas}
        kumpul = {}
        for fut in concurrent.futures.as_completed(hasil):
            label = hasil[fut]
            try:
                keluar, err = fut.result()
            except Exception as e:
                keluar, err = None, type(e).__name__
            kumpul[label] = (keluar, err)
    for label, _, _ in tugas:
        keluar, err = kumpul.get(label, (None, "tidak dijalankan"))
        if err:
            gagal.append(f"{label}: {err}")
            bagian.append(f"[{label}]\nGAGAL DIAMBIL — {err}")
        else:
            bagian.append(f"[{label}]\n{keluar}")
    # Data pasar koin ditaruh di brief apa adanya — mcap, FDV, volume, pasokan.
    bagian.insert(0, "[DATA PASAR KOIN (kategori.py, CoinGecko)]" + chr(10)
                  + json.dumps(pasar_koin, ensure_ascii=False, indent=1))
    if catatan_nama:
        # Penukaran nama HARUS terlihat. Menormalkan diam-diam berarti user bertanya soal
        # satu hal dan menerima jawaban soal hal lain tanpa pernah diberi tahu.
        bagian.insert(0, "[NAMA DINORMALKAN]" + chr(10) + catatan_nama)
    _sisipkan_jejak(bagian)
    _sisipkan_pantau(bagian, PESAN_ASLI.get("teks"))
    if lewat:
        bagian.append("[SENGAJA TIDAK DIAMBIL]\n" + "\n".join("- " + x for x in lewat)
                      + "\nPerlakukan sebagai tidak berlaku untuk koin ini, BUKAN sebagai "
                        "data yang hilang — jangan menyebutnya kekurangan.")
    bagian.append(_blok_kelengkapan(len(tugas), gagal, bagian))
    for g in gagal:
        print(f"[data] GAGAL {g}", file=sys.stderr)
    print(f"[data] crypto {t}: {len(tugas)} script dijalankan, {len(lewat)} dilewati, "
          f"{sum(len(x) for x in bagian)} karakter", file=sys.stderr)
    return "\n\n".join(bagian)


# Harga yang DIAJUKAN user, mis. "sampai $200", "ke 55k", "target 4.000".
_RE_TARGET = re.compile(
    r"(?:sampai|hingga|ke|target|tembus|menuju|mencapai|capai)\s*[:=]?\s*"
    r"[$]?\s*(\d[\d.,]*)\s*(k|rb|ribu)?\b", re.I)
_RE_TARGET_DOLAR = re.compile(r"[$]\s*(\d[\d.,]*)\s*(k|rb|ribu)?\b", re.I)

# Horizon proyeksi dari kata waktu di pesan. Default 60 hari perdagangan (~3 bulan):
# cukup panjang untuk target yang berarti, cukup pendek untuk masih bisa diperiksa.
_HORIZON_KATA = ((r"\b(?:tahun|setahun|jangka panjang|long term)\b", 250),
                 (r"\b(?:bulan|sebulan|kuartal)\b", 30),
                 (r"\b(?:seminggu|sepekan)\b", 7),
                 (r"\b(?:minggu|pekan|mingguan)\b", 10),
                 (r"\b(?:besok|hari ini|harian|intraday)\b", 5))

# kejutan.py hanya punya nowcast Cleveland Fed untuk empat seri ini. NFP/FOMC TIDAK ada —
# jangan dipancing menjalankannya lalu mengarang, biarkan modelnya bilang tidak tersedia.
_INDIKATOR_KEJUTAN = ((r"\bcore\s*pce\b", "Core PCE"), (r"\bcore\s*cpi\b", "Core CPI"),
                      (r"\bpce\b", "PCE"), (r"\b(?:cpi|inflasi|inflation)\b", "CPI"))

# PPI disebut = pertanyaannya menyangkut hubungan PPI dengan inflasi konsumen. Menuntut
# kata PPI-nya, bukan sekadar "inflasi": pertanyaan CPI biasa tidak perlu membayar blok
# ini, dan ppi_cpi.py menarik dua seri FRED plus 2.000 pengacakan.
_MINTA_PPI_CPI = re.compile(r"\bppi\b|\bproducer price\b|\bharga produsen\b", re.I)

# Pertanyaan yang meminta kerangka narrative trading #Kalimasada (naratif_kalimasada.md).
# Menuntut kata yang memang khas kerangka itu: naratif.py menembak lima sumber berbeda, dan
# pertanyaan harga biasa tidak boleh ikut membayarnya.
_MINTA_NARATIF = re.compile(
    r"\b(?:naratif|narasi|narrative|skor naratif|scoring|unlock|float|fdv|mindshare|"
    r"tokenomics?|layak dikejar|watchlist|leader sektor|fase distribusi|invalidasi)\b", re.I)
# Penanda data, sengaja berbeda dari teks mana pun di prompt. Pemeriksaan pertama memakai
# "NARATIF (naratif.py)" — frasa yang juga muncul di instruksi blok prompt — sehingga
# simulasi melaporkan data sampai padahal naratif.py tidak pernah dipanggil.
PENANDA_NARATIF = "### DATA NARATIF TERUKUR"


def data_naratif(simbol):
    """Kriteria skor naratif yang terukur kode. "" kalau gagal — model lalu menyebut tak
    bisa dinilai, bukan mengarang."""
    args = ["cloud/naratif.py", simbol, "--json"]
    cg_id = _CG_ID_KOIN.get((simbol or "").upper())
    if cg_id:
        args += ["--cg-id", cg_id]
    keluar, err = _jalankan_terukur(f"NARATIF {simbol} (naratif.py)", args)
    if err or not keluar:
        return ""
    return f"{PENANDA_NARATIF} (naratif.py) — {simbol}" + NL + keluar


def _ke_angka(teks, akhiran):
    """Ubah '4.000' / '55,5' / '200' jadi float. Ribuan vs desimal dibedakan dari posisinya."""
    t = (teks or "").strip()
    if "," in t and "." in t:
        t = (t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".")
             else t.replace(",", ""))
    elif "," in t:
        ekor = t.split(",")[-1]
        t = t.replace(",", "") if len(ekor) == 3 else t.replace(",", ".")
    elif t.count(".") == 1 and len(t.split(".")[-1]) == 3 and not t.startswith("0."):
        t = t.replace(".", "")           # "4.000" = empat ribu, bukan empat koma nol
    try:
        n = float(t)
    except ValueError:
        return None
    return n * 1000 if akhiran else n


def target_dari_pesan(teks):
    """Harga yang diajukan user, kalau ada. Inilah yang diuji, bukan yang divalidasi."""
    for pola in (_RE_TARGET, _RE_TARGET_DOLAR):
        m = pola.search(teks or "")
        if m:
            n = _ke_angka(m.group(1), m.group(2))
            if n and n > 0:
                return n
    return None


def horizon_dari_pesan(teks):
    low = (teks or "").lower()
    # "3 bulan" sempat terbaca 30 hari, dan "seminggu" jatuh ke bawaan 60 (run 51064432368).
    m = _ANGKA_HORIZON.search(low)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _KATA_ANGKA[m.group(1)]
        return min(250, max(5, n * _SATUAN_HORIZON[m.group(2)]))
    for pola, hari in _HORIZON_KATA:
        if re.search(pola, low):
            return hari
    return 60


# "btc bulan depan kemana?" adalah pertanyaan proyeksi — tapi "kemana" sendirian terlalu
# umum ("long weekend enaknya kemana"). Dipakai HANYA di cabang yang asetnya sudah ada.
_KEMANA_RE = re.compile(r"\bke ?mana\b", re.I)


# HORIZON PREDIKSI (15 Okt 2026, "prediksi harga daily, weekly"). horizon_dari_pesan()
# membaca "harian" sebagai 5 hari dan "mingguan" 10 hari (jendela tabel peluang), dan tidak
# mengenal "daily"/"weekly"/"3 hari" sama sekali — "prediksi btc daily" dijawab dengan
# horizon 60 hari. Kisaran prediksi memakai horizon KALENDER yang diminta user.
_SATUAN_HORIZON = {"hari": 1, "day": 1, "days": 1, "d": 1, "minggu": 7, "pekan": 7,
                   "week": 7, "weeks": 7, "w": 7, "bulan": 30, "month": 30, "months": 30}
_KATA_ANGKA = {"satu": 1, "se": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6}
_ANGKA_HORIZON = re.compile(r"\b(\d{1,3}|satu|dua|tiga|empat|lima|enam)\s*(hari|days?|minggu|pekan|"
                            r"weeks?|bulan|months?)\b(?!\s+(?:terakhir|lalu|belakangan))")
# Lanjutan yang hanya mengganti jangka waktu ("kalau seminggu?", "3 bulan?") = minta proyeksi.
_SEBUT_HORIZON = re.compile(
    _ANGKA_HORIZON.pattern + r"|\b(?:besok|lusa|seminggu|sepekan|sebulan|setahun|"
    r"(?:minggu|pekan|bulan|tahun) depan)\b(?!\s+(?:terakhir|lalu|belakangan))", re.I)
_HORIZON_PREDIKSI = (
    (r"\b(?:besok|tomorrow|harian|daily|24 ?jam|hari ini|1d)\b", 1),
    (r"\b(?:mingguan|weekly|seminggu|minggu depan|pekan depan|minggu ini|pekan ini|1w)\b", 7),
    (r"\b(?:bulanan|monthly|sebulan|bulan depan|bulan ini|1m)\b", 30),
)


def horizon_prediksi(teks):
    """Daftar horizon (hari kalender) yang diminta, urut naik. Tanpa penanda: 1, 7, 30."""
    low = (teks or "").lower()
    hz = set()
    for m in re.finditer(r"\b(\d{1,3}|satu|dua|tiga|empat|lima|enam)\s*(hari|days?|d|"
                         r"minggu|pekan|weeks?|w|bulan|months?)\b", low):
        n = int(m.group(1)) if m.group(1).isdigit() else _KATA_ANGKA[m.group(1)]
        if n > 0:
            hz.add(n * _SATUAN_HORIZON[m.group(2)])
    for pola, h in _HORIZON_PREDIKSI:
        if re.search(pola, low):
            hz.add(h)
    hz = {h for h in hz if 1 <= h <= 365}
    return sorted(hz) or [1, 7, 30]


def data_proyeksi(teks, jenis, simbol):
    """Tambahan brief untuk pertanyaan proyeksi — dijalankan KODE, bukan diminta ke model.

    Mode ngobrol memakai TOOLS_WEB (tanpa shell) begitu brief tersedia, jadi seed FORECASTER
    tidak akan pernah bisa menjalankan proyeksi.py sendiri. Kalau angkanya tidak disiapkan di
    sini, model terpaksa menghitung target di kepala — persis sumber angka karangan.
    """
    hari = horizon_dari_pesan(teks)
    target = target_dari_pesan(teks)
    args = ["cloud/proyeksi.py", simbol, "--hari", str(hari), "--ringkas",
            "--prediksi", ",".join(str(h) for h in horizon_prediksi(teks))]
    if jenis != "crypto":
        args.append("--pasar")
    if target:
        args += ["--target", f"{target:g}"]

    bagian = []
    # Horizon dalam JAM tidak didukung: kisaran dihitung dari candle HARIAN. Dikatakan
    # terus terang, bukan diam-diam diganti horizon harian.
    if re.search(r"\b\d+\s*(?:h|jam|hour|hours)\b|\bintraday\b", (teks or "").lower()):
        bagian.append("### CATATAN HORIZON\nUser meminta horizon dalam JAM/intraday. "
                      "Kisaran prediksi di bawah dihitung dari candle HARIAN (horizon "
                      "terpendek 1 hari) — katakan itu, jangan menyajikannya sebagai "
                      "prediksi per jam.")
    keluar, err = _jalankan_terukur("PROYEKSI (proyeksi.py)", args)
    bagian.append(f"### PROYEKSI (proyeksi.py, horizon {hari} hari)\n"
                  + (keluar if not err else f"tidak tersedia: {err}"))

    # Reaksi historis terhadap rilis data — hanya untuk seri yang datanya memang ada.
    low = (teks or "").lower()
    for pola, ind in _INDIKATOR_KEJUTAN:
        if re.search(pola, low):
            k_args = ["cloud/kejutan.py", "--indikator", ind, "--simbol", simbol,
                      "--rezim", "--ringkas"]
            if jenis != "crypto":
                k_args.append("--pasar")
            keluar2, err2 = _jalankan_terukur(f"KEJUTAN {ind} (kejutan.py)", k_args)
            bagian.append(f"### REAKSI HISTORIS TERHADAP RILIS {ind} (kejutan.py)\n"
                          + (keluar2 if not err2 else f"tidak tersedia: {err2}"))
            break

    return "\n\n".join(bagian)


def data_rilis(teks, ind, simbol=None, jenis="crypto"):
    """Peta rilis CPI/PCE dari tanggal RESMI — kedua arti "CPI bulan X" + reaksi harga.

    Run 38245922407: "apa yang terjadi pada harga btc pada saat cpi bulan september 2026"
    dijawab "CPI September belum dirilis, tanya ulang setelah 14 Okt". Benar untuk DATA
    September, tapi rilis yang TERJADI di September (data Agustus, 11 Sep) sudah ada dan
    tidak pernah diambil: kejutan.py hanya dijalankan untuk pertanyaan PROYEKSI.
    """
    args = ["cloud/kejutan.py", "--indikator", ind, f"--rilis={teks}"]
    if simbol:
        args += ["--simbol", simbol] + (["--pasar"] if jenis != "crypto" else [])
    keluar, err = _jalankan_terukur(f"PETA RILIS {ind} (kejutan.py --rilis)", args)
    # PCE dirilis BEA dan tanggal riwayatnya masih tebakan grafik; dulu ikut berlabel BLS.
    asal = "tanggal resmi BLS" if "CPI" in ind.upper() else "tanggal PERKIRAAN, perilis BEA"
    judul = f"### PETA RILIS {ind} ({asal}; kejutan.py --rilis)" + NL
    if err or not keluar:
        return judul + f"GAGAL DIAMBIL — {err or 'keluaran kosong'}"
    return judul + keluar


# 22 Des 2026: analisa emas menulis "rilis besar berikutnya FOMC 27 Jan 2027", sehari sebelum
# Core PCE. jadwal.py hanya memuat NFP/CPI/PPI/FOMC, dan kalender BLS-nya habis di akhir tahun.
_TUGAS_KALENDER = ("RILIS 7 HARI KE DEPAN (kalender.py)",
                   ["cloud/kalender.py", "--baris", "--tujuh-hari"])

_MINTA_KALENDER = re.compile(
    r"\b(?:jadwal|kalender|agenda|calendar)\b.{0,40}\b(?:rilis|ekonomi|makro|data|economic|"
    r"pekan|minggu|besok|hari ini)\b"
    r"|\b(?:rilis|data)\s+(?:data\s+)?(?:ekonomi|makro)\b.{0,40}\b(?:pekan|minggu|besok|"
    r"hari ini|apa)\b"
    # "berita ekonomi hari ini" di kalangan trader berarti rilis di kalender, bukan artikel.
    r"|\b(?:berita|news|event)\s+(?:ekonomi|makro|macro|high impact|red folder)\b"
    r"|\bhigh impact\b.{0,20}\b(?:news|berita|event|rilis)\b", re.I)


_KLAIM_ZODIAK = re.compile(
    r"\b(?:zodiak|zodiac|aries|aquarius|pisces|siklus matahari|matahari (?:sudah )?masuk)\b", re.I)
# Angkanya dari uji_matahari_aries.py (kriteria didaftarkan sebelum dijalankan, 14 Des 2026).
_HASIL_ZODIAK = """### HASIL UJI KLAIM "MATAHARI MASUK ARIES -> BULL RALLY" (uji_matahari_aries.py)
Klaim ini SUDAH diuji dengan data harga; jangan menulis "tidak bisa dibuktikan".
- Matahari masuk Aries setiap tahun di ekuinoks 20/21 Maret, jadi ini klaim musiman.
- Ukuran: peringkat return musim Aries (~30 hari) di antara 12 musim pada tahun yang sama; 0,5 = biasa saja.
- BTC 2012-2025: 0,513 (p 0,42) -> TIDAK DIDUKUNG. S&P 500 1970-2025: 0,458 (p 0,84). Emas 2001-2025: 0,585 (p 0,09)."""


def data_kalender(teks):
    """Rilis ekonomi berdampak tinggi/sedang pekan ini (atau depan), jam WIB dari kode.

    22 Des 2026: "jadwal rilis ekonomi minggu ini" dijawab dari pencarian web — nama harinya
    salah dan jam rilisnya tidak ada, padahal kalender.py sudah punya semuanya.
    """
    depan = re.search(r"\b(?:minggu|pekan)\s+depan\b|\bnext week\b", teks or "", re.I)
    keluar, err = _jalankan_terukur(
        "KALENDER RILIS (kalender.py)",
        ["cloud/kalender.py", "--baris", "--pekan-depan" if depan else "--pekan-ini"])
    if err or not keluar:
        return ""
    return "### KALENDER RILIS EKONOMI (kalender.py)" + NL + keluar


def data_ppi_cpi():
    """Hasil uji PPI -> kejutan CPI, atau "" kalau gagal. Dipanggil BERDIRI SENDIRI.

    Versi pertamanya bersarang di dalam data_proyeksi(), yang hanya jalan kalau ADA
    aset terdeteksi DAN kata proyeksi cocok. Akibatnya "ppi hari ini gimana dampaknya ke
    cpi besok?" — pertanyaan PERSIS yang memicu dibuatnya berkas ini — tidak pernah
    menjalankannya: tidak ada aset di kalimat itu, jadi seluruh cabang data dilewati.
    Sistemnya dibangun, diuji, di-commit, lulus CI, dan tidak pernah dipakai.

    Bug yang sama persis sudah pernah terjadi pada riset Telegram dan diperbaiki dengan
    cara yang sama. Tesnya kini menjalankan jalur process() sungguhan, bukan sekadar
    memeriksa nama berkasnya ada di sumber — pemeriksaan dangkal itulah yang meloloskan
    kesalahan ini.
    """
    keluar, err = _jalankan_terukur("PPI->KEJUTAN CPI (ppi_cpi.py)",
                                    ["cloud/ppi_cpi.py", "--json"])
    if err or not keluar:
        return ""
    return "### APAKAH PPI MEMPREDIKSI KEJUTAN CPI (ppi_cpi.py)\n" + keluar


def jenis_banding(aset):
    """crypto kalau SEMUA aset crypto; selain itu lewat market.py (saham/forex/komoditas)."""
    kripto = set(_TICKER_UMUM) | set(_ALIAS_KOIN.values())
    return "crypto" if all(a in kripto for a in aset) else "pasar"


def data_banding(aset):
    """Brief PERBANDINGAN. Sebelumnya pertanyaan dua aset tidak dapat data sama sekali.

    aset_dari_pesan sengaja mengembalikan None saat lebih dari satu aset disebut, supaya
    brief tidak berisi aset PERTAMA saja lalu angka aset kedua tertandai "tidak terlacak"
    oleh audit. Akibatnya perbandingan dijawab tanpa satu angka pun dari kode — persis
    keadaan yang paling rawan karangan.

    banding.py menutup itu dengan mengukur semua aset lewat SATU jalur yang sama, dan
    keluarannya jauh lebih kecil daripada menempelkan dua brief penuh.
    """
    jenis = jenis_banding(aset)
    args = ["cloud/banding.py"] + list(aset) + ["--hari", "60", "--ringkas"]
    if jenis != "crypto":
        args.append("--pasar")
    keluar, err = _jalankan_terukur(f"BANDING {'+'.join(aset)} (banding.py)", args)
    return ("### PERBANDINGAN ANTAR-ASET (banding.py)\n"
            + (keluar if not err else f"tidak tersedia: {err}")
            + (_fear_greed() if jenis == "crypto" else _fundamental_banding(aset, keluar)))


def _fundamental_banding(aset, keluar):
    """Laba, margin, dan valuasi tiap saham yang dibandingkan. "" kalau tidak ada saham.

    Run 51064415763: NVDA vs AMD dijawab dari harga saja ("valuasi, laba belum diperiksa").
    """
    try:
        harga = {a.get("aset"): a.get("harga") for a in json.loads(keluar)["aset"]}
    except Exception:
        harga = {}
    bei = [a for a in aset if a.endswith(".JK")]
    saham = [a for a in aset if re.fullmatch(r"[A-Z]{1,5}", a) and not _PASANGAN_FX.match(a)]

    def satu(t):
        label = f"FUNDAMENTAL {t} (stockfund.py)"
        args = ["cloud/stockfund.py", t, "--ringkas"]
        if harga.get(t):
            args += ["--price", f"{harga[t]:g}"]
        isi, err = _jalankan_terukur(label, args)
        try:
            d = json.loads(isi)
            err = err or d.get("error")
            # Deret per kuartal dibuang: dua saham penuh menambah ~20 rb karakter.
            inti = {k: d[k] for k in ("ringkasan", "rasio", "kartu_rasio") if d.get(k)}
            for k in ("tidak_tersedia", "arti_saham_beredar"):
                (inti.get("kartu_rasio") or {}).pop(k, None)
        except Exception:
            inti = {}
        return f"### {label}\n" + (json.dumps(inti, ensure_ascii=False) if inti and not err
                                   else f"GAGAL DIAMBIL — {str(err or 'kosong')[:120]}")
    if not saham and not bei:
        return ""
    # Dua pekerja: SEC membatasi laju permintaan.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        blok = list(pool.map(satu, saham))
    if bei:
        blok.append(f"### CATATAN SAHAM BEI\nLaba & valuasi {', '.join(bei)} tidak ada di brief.")
    blok.append("### WAJIB SEBELUM MENYIMPULKAN\nBandingkan juga laba, margin, valuasi, dan berita "
                "penggerak terbaru. Yang tidak ada di atas dicari lewat WebSearch, ditulis dengan "
                "sumber dan tanggalnya; yang tidak ketemu disebut tidak tersedia.")
    return "\n\n" + "\n\n".join(blok)


def _fear_greed():
    """Fear & Greed alternative.me, sumber yang dipakai analisa. "" kalau gagal.

    CoinMarketCap punya indeks bernama sama dengan angka lain: perbandingan BTC/ETH menulis 7
    tanpa sumber, sementara semua jawaban lain di hari itu menulis 12.
    """
    keluar, err = _jalankan_terukur("FEAR & GREED (sentiment.py)", ["cloud/sentiment.py", "BTC"])
    try:
        fg = json.loads(keluar)["fear_greed_pasar"]
        return (f"\n\n### FEAR & GREED (sentiment.py, alternative.me)\n{fg['skor_0_100']} "
                f"({fg['label']}), kemarin {fg['kemarin']}. Pakai angka ini; indeks CoinMarketCap "
                "bernama sama tapi berbeda.")
    except Exception:
        return ""


def _minyak(simbol):
    """Minyak mentah WTI (kontrak berjangka CL=F)."""
    return (simbol or "").upper() == "CL=F"


def data_mentah_pasar(simbol, jenis, proyeksi=True):
    """Kumpulkan data deterministik saham/forex dengan KODE, bukan lewat model.

    Kenapa: tahap gather pernah mengembalikan brief 759 karakter untuk 'analisa gold'
    (run 31164017822) padahal keempat scriptnya sehat dan menghasilkan ~20 rb karakter.
    Modelnya yang tidak menjalankan langkahnya. Selama pengumpulan data bergantung pada
    KEPATUHAN model, kegagalan diam-diam seperti itu akan terulang.

    Sekarang script dijalankan kode; model gather hanya mengerjakan bagian yang memang
    butuh penilaian (mencari berita & rilis terbaru). Bonus: model tidak perlu lagi
    menyalin ulang 20 rb karakter JSON, jadi lebih hemat sekaligus lebih andal.
    """
    emas = any(k in simbol.upper() for k in ("GC=F", "SI=F", "XAU", "XAG"))
    tugas = [
        ("TEKNIKAL (market.py)", ["cloud/market.py", simbol, "--ringkas"]
         + ([] if jenis == "saham" else ["--forex"])),
        ("INGATAN (memori.py)", ["cloud/memori.py", "cari", simbol]),
        ("UJI BALIK (backtest.py)", ["cloud/backtest.py", simbol, "--ringkas", "--pasar"]
         + (["--makro"] if jenis != "saham" else [])),
    ]
    # Kalender waktu astro — permintaan user 24 Sep 2026: SETIAP analisa, tanpa kata
    # kunci. Dihitung kode (astro.py) dan membawa status buktinya sendiri: pada BTC
    # 2012-2026 tidak satu pun aspek/retrograde yang lolos uji (astro_trading.md). Horizon
    # 60 hari = horizon PROYEKSI, supaya bagian WAKTU dan OUTLOOK membicarakan jendela sama.
    tugas.append(("WAKTU ASTRO (astro.py)", ["cloud/astro.py", "--ringkas", "--hari", "60"]))
    tugas.append(_TUGAS_KALENDER)
    if jenis == "saham" and simbol.upper().endswith(".JK"):
        # SEC dan Finnhub gratis hanya memuat emiten AS; pembanding yang tepat adalah IHSG.
        tugas.append(("KINERJA VS IHSG (banding.py)",
                      ["cloud/banding.py", simbol, "^JKSE", "--hari", "60", "--ringkas",
                       "--pasar"]))
    elif jenis == "saham":
        tugas.append(("FUNDAMENTAL (stockfund.py)",
                      ["cloud/stockfund.py", simbol, "--ringkas"]))
        # Konteks pasar & sektor: sebagian besar gerak saham individual berasal dari
        # keduanya, bukan dari emitennya sendiri.
        tugas.append(("KONTEKS PASAR & SEKTOR (konteks.py)",
                      ["cloud/konteks.py", "--untuk", simbol]))
        # Jadwal earnings: padanan aturan "jangan masuk menjelang rilis berdampak kuat"
        # yang sudah lama berlaku untuk emas. Tetap jalan tanpa FINNHUB_API_KEY.
        tugas.append(("EARNINGS & PEER (earnings.py)", ["cloud/earnings.py", simbol]))
        # Besar gerak historis saat earnings (8-K item 2.02 SEC + harga Yahoo) — mengukur
        # "seberapa besar" risiko earnings, bukan arahnya.
        tugas.append(("REAKSI EARNINGS (reaksi_earnings.py)",
                      ["cloud/reaksi_earnings.py", simbol]))
        # Peristiwa material resmi (8-K: restatement, delisting, pergantian direksi, ...).
        tugas.append(("PERISTIWA SEC 8-K (peristiwa_sec.py)",
                      ["cloud/peristiwa_sec.py", simbol]))
        # HANYA CPI. FOMC dan NFP dibuang dari jalur saham setelah muatannya diukur: prompt
        # sintesis saham mencapai 110.911 karakter (~27.700 token), 2,5 kali angka yang jadi
        # acuan rencana hemat token. Untuk saham individual, tanggal earnings hampir selalu
        # mengalahkan kejutan makro — seed sudah menyatakan itu — jadi membayar ~10 rb
        # karakter tiap analisa untuk dua studi yang kalah dominan adalah pertukaran buruk.
        # Jalur FOREX tetap membawa ketiganya, karena di sana makro justru penggeraknya.
        # Keduanya masih bisa dijalankan manual: kejutan.py menerima ticker saham apa pun.
        tugas.append(("KEJUTAN CPI (kejutan.py, konsensus pasar)",
                      ["cloud/kejutan.py", "--indikator", "CPI", "--sumber", "sosovalue",
                       "--simbol", simbol, "--pasar", "--rezim", "--ringkas"]))
    else:
        tugas.append(("MAKRO AS (makro.py, sumber FRED)", ["cloud/makro.py", "--ringkas"]))
        # Reaksi historis emas/FX terhadap kejutan CPI — pelengkap kalender.py, yang hanya
        # memberi jadwal & konsensus tanpa memberitahu apa yang BIASANYA terjadi sesudahnya.
        tugas.append(("KEJUTAN CPI (kejutan.py, konsensus pasar)",
                      ["cloud/kejutan.py", "--indikator", "CPI", "--sumber", "sosovalue",
                       "--simbol", simbol, "--pasar", "--rezim", "--ringkas"]))
        # kalender.py versi JSON (4.028 karakter) tidak ikut di brief; yang ikut hanya versi
        # --baris 7 hari ke depan (~0,8 rb), lihat _TUGAS_KALENDER.
        # Jadwal RESMI + angka aktual NFP/PPI. kalender.py memberi konsensus tapi feednya
        # tidak resmi dan pernah berpindah host; untuk aturan "jangan masuk menjelang
        # rilis", tanggalnya sebaiknya datang dari BLS dan The Fed sendiri.
        tugas.append(("JADWAL RESMI & AKTUAL NFP/PPI/FOMC (jadwal.py)",
                      ["cloud/jadwal.py", "--ringkas"]))
        # Sensitivitas harga terhadap kejutan kebijakan FOMC (SF Fed, Bauer-Swanson).
        # Dipakai varian ORTOGONAL: lebih konservatif karena sudah dibersihkan dari
        # informasi publik sebelum pengumuman. Varian kasar memberi efek lebih besar,
        # tapi sebagiannya cuma mencerminkan hal yang sudah diketahui pasar.
        tugas.append(("SENSITIVITAS KEJUTAN FOMC (kejutan.py)",
                      ["cloud/kejutan.py", "--indikator", "FOMC", "--simbol", simbol,
                       "--pasar", "--rezim", "--ortogonal", "--ringkas"]))
        tugas.append(("KEJUTAN NFP (kejutan.py, konsensus pasar)",
                      ["cloud/kejutan.py", "--indikator", "NFP", "--sumber", "sosovalue",
                       "--simbol", simbol, "--pasar", "--rezim", "--ringkas"]))
    # Minyak: status Selat Hormuz (~21% minyak dunia) — data PASOKAN yang tidak ada di sumber
    # lain. Pihak ketiga; hormuz.py menandainya sendiri.
    if _minyak(simbol):
        tugas.append(("STATUS SELAT HORMUZ (hormuz.py, pihak ketiga)", ["cloud/hormuz.py"]))
    # Berlaku untuk saham maupun forex: sebaran historis + level struktural, supaya seed
    # FORECASTER punya angka untuk dikutip pada tahap sintesis yang berjalan tanpa tool.
    if proyeksi:
        tugas.append(("PROYEKSI (proyeksi.py)",
                      ["cloud/proyeksi.py", simbol, "--hari", "60", "--pasar", "--ringkas"]))

    # Dijalankan paralel seperti jalur crypto. Jalur saham kini punya enam bagian dan
    # berurutan memakan ~70 detik, yang memakan jatah tahap analisa. Pekerja dibatasi 2
    # karena stockfund.py dan konteks.py sama-sama menembak SEC.
    bagian, gagal = [], []
    kumpul = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        antre = {pool.submit(_jalankan_terukur, l, a): l for l, a in tugas}
        for fut in concurrent.futures.as_completed(antre):
            label = antre[fut]
            try:
                kumpul[label] = fut.result()
            except Exception as e:
                kumpul[label] = (None, type(e).__name__)
    for label, args in tugas:
        keluar, err = kumpul.get(label, (None, "tidak dijalankan"))
        if err:
            gagal.append(f"{label}: {err}")
            bagian.append(f"[{label}]\nGAGAL DIAMBIL — {err}")
        else:
            bagian.append(f"[{label}]\n{keluar}")

    if jenis == "saham" and simbol.upper().endswith(".JK"):
        bagian.append("[CATATAN SAHAM BEI]" + NL
                      + "Harga dalam RUPIAH: tulis Rp, bukan $. SEC dan Finnhub tidak memuat emiten "
                        "BEI, jadi laba, P/E, P/B, dan ROE hanya boleh dari berita atau laporan "
                        "emiten yang bertanggal; selebihnya tulis tidak tersedia. 1 lot = 100 lembar.")

    # Acuan penggerak per komoditas. Minyak punya acuannya sendiri: tanpa itu model hanya
    # melihat makro.py, yang field-nya "arah_emas_bila_naik" — logika emas yang TERBALIK
    # untuk minyak (data kuat = permintaan naik = minyak bisa naik).
    for berlaku, berkas, judul in ((emas, "gold_drivers.md", "EMAS"),
                                   (_minyak(simbol), "minyak_drivers.md", "MINYAK")):
        if not berlaku:
            continue
        try:
            with open(os.path.join(BASE_DIR, "data", berkas), encoding="utf-8") as f:
                bagian.append(f"[ACUAN PENGGERAK {judul}]\n" + f.read())
        except OSError as e:
            gagal.append(f"{berkas}: {e}")

    bagian.append(_blok_kelengkapan(len(tugas), gagal, bagian))
    _sisipkan_jejak(bagian)
    _sisipkan_pantau(bagian, PESAN_ASLI.get("teks"))

    for g in gagal:
        print(f"[data] GAGAL {g}", file=sys.stderr)
    print(f"[data] terkumpul {len(bagian)} bagian, {sum(len(x) for x in bagian)} karakter"
          f"{' — ADA YANG GAGAL' if gagal else ''}", file=sys.stderr)
    return "\n\n".join(bagian)


def build_gather_pasar(simbol, jenis):
    """TAHAP 1 saham/forex — HANYA berita & rilis ekonomi.

    Angka teknikal, fundamental, makro, uji balik, dan ingatan sudah dikumpulkan
    data_mentah_pasar() lewat kode. Model tidak lagi diminta menjalankan script lalu
    menyalin ulang hasilnya — itu titik gagal yang mengosongkan brief (run 31164017822),
    dan menyalin 20 rb karakter JSON juga pemborosan murni.
    """
    emas = any(k in simbol.upper() for k in ("GC=F", "SI=F", "XAU", "XAG"))
    fokus = ("data ekonomi AS (CPI, NFP, Core PCE, keputusan & pernyataan FOMC) dan arah "
             "dolar/yield" if jenis != "saham" else
             f"emiten {simbol}: laporan keuangan terbaru, guidance, revisi estimasi analis, "
             f"aksi korporasi, dan berita sektornya")
    return (
        f"{header_waktu()}"
        f"Kamu PETUGAS PENCARI BERITA untuk {jenis.upper()} {simbol}. Tugasmu HANYA mencari dan menempel berita/rilis — JANGAN menganalisa, JANGAN memberi skor atau rekomendasi, dan JANGAN menjalankan script apa pun (angkanya sudah dikumpulkan terpisah).\n\n"
        f"1. WebSearch: {fokus}. Untuk TIAP temuan tempel JUDUL, MEDIA, TANGGAL, dan angkanya. Utamakan yang terbaru; artikel lama boleh dipakai asal tanggalnya disebut.\n"
        f"2. Sebutkan rilis besar yang AKAN datang beserta tanggalnya, kalau ada.\n"
        f"3. DILARANG mengarang angka konsensus/forecast. Kalau tidak ketemu, tulis persis: konsensus tidak tersedia.\n"
        + (f"4. Emas: cari juga arah imbal hasil riil, dolar, dan aliran dana ETF emas terbaru.\n" if emas else "")
        + (f"4. Minyak: penggeraknya pasokan-permintaan, bukan suku bunga. Cari: laporan stok mingguan EIA terbaru (perubahan stok minyak mentah vs perkiraan, stok Cushing) dan tanggal rilis berikutnya; keputusan OPEC+ terakhir dan tanggal pertemuan berikutnya; gangguan pasokan geopolitik yang SEDANG berjalan; rig count Baker Hughes terbaru.\n" if _minyak(simbol) else "")
        + f"\nOUTPUT: satu bagian berlabel [KATALIS] berisi temuan apa adanya (judul, media, tanggal, angka). Kalau tidak menemukan apa pun, tulis: [KATALIS] tidak ada berita relevan yang ditemukan. Tanpa interpretasi."
    )


def build_gather_prompt(coin):
    """TAHAP 1 crypto — HANYA berita & katalis.

    Angka teknikal, fundamental, on-chain, sentimen, uji balik, dan ingatan sudah
    dikumpulkan data_mentah_crypto() lewat kode, dan HANYA yang berlaku untuk koin itu.
    Model tidak lagi diminta menjalankan script lalu menyalin ulang hasilnya — itu titik
    gagal yang mengosongkan brief pada jalur pasar (run 31164017822).
    """
    return (
        f"{header_waktu()}"
        f"Kamu PETUGAS PENCARI BERITA untuk koin {coin}. Tugasmu HANYA mencari dan menempel berita/katalis — JANGAN menganalisa, JANGAN memberi skor, dan JANGAN menjalankan script apa pun (angkanya sudah dikumpulkan terpisah).\n\n"
        f"1. WebSearch berita {coin} TERBARU: pembaruan produk/jaringan, kemitraan, listing, pendanaan, regulasi, insiden keamanan. Tempel JUDUL, MEDIA, TANGGAL, dan angkanya. Utamakan yang terbaru.\n"
        f"2. Cari JADWAL UNLOCK token atau vesting cliff yang akan datang — ini supply shock terjadwal dan sering menentukan. Kalau tidak ketemu, tulis: jadwal unlock tidak ditemukan.\n"
        f"3. Cari sentimen/narasi sektor yang sedang menggerakkan {coin}, kalau ada.\n"
        f"4. DILARANG mengarang angka. Yang tidak ketemu ditulis tidak ditemukan.\n\n"
        f"OUTPUT: satu bagian berlabel [KATALIS] berisi temuan apa adanya (judul, media, tanggal, angka), plus [UNLOCK] bila ada. Kalau tidak menemukan apa pun, tulis: [KATALIS] tidak ada berita relevan yang ditemukan. Tanpa interpretasi."
    )


def build_synth_pasar(simbol, jenis, brief):
    """TAHAP 2 untuk saham/forex. Memakai analisa_pasar.md — memakai analisa.md (crypto)
    di sini akan menuntut TVL/holder/whale yang tidak ada padanannya."""
    with open(PASAR_PROMPT, encoding="utf-8") as f:
        base = rakit_peran("saham" if jenis == "saham" else "forex") + f.read()
    return (
        f"{header_waktu()}{base}\n---\n"
        f"## DATA BRIEF (hasil pengumpulan tahap 1 — SEMUA data ada di sini)\n"
        f"JANGAN memanggil tool apa pun lagi. Kalau ada metrik yang TIDAK ADA di brief, "
        f"perlakukan sebagai tidak tersedia (keluarkan dari penilaian, sebutkan) — "
        f"JANGAN mengarang.\n\n"
        f"{brief}\n\n---\n"
        f"## Perintah user\nAnalisa {jenis.upper()}: **{simbol}** berdasarkan DATA "
        f"BRIEF di atas. Terapkan metodologi & format output di atas sepenuhnya."
    )


# Bagian analisa.md yang hanya berlaku untuk BTC (regresi log, Minor Swing, panggilan
# eksternal Astronacci). Datanya memang hanya ada di brief BTC, jadi untuk koin lain
# bagian itu cuma token yang dibayar di setiap sintesis Opus — ~3,5 rb karakter.
_KHUSUS_BTC_RE = re.compile(r"<!-- KHUSUS BTC -->.*?<!-- /KHUSUS BTC -->\n?", re.S)


def _untuk_koin(teks, coin):
    """Pertahankan bagian KHUSUS BTC hanya untuk BTC; buang penandanya di keduanya."""
    if (coin or "").upper() == "BTC":
        return teks.replace("<!-- KHUSUS BTC -->\n", "").replace("\n<!-- /KHUSUS BTC -->", "")
    return _KHUSUS_BTC_RE.sub("", teks)


def build_synth_prompt(coin, brief):
    """Instruksi TAHAP 2 untuk model pintar: analisa dari DATA BRIEF, tanpa tool lagi."""
    with open(ANALISA_PROMPT, encoding="utf-8") as f:
        base = rakit_peran("crypto") + _untuk_koin(f.read(), coin)
    return (
        f"{header_waktu()}{base}\n---\n"
        f"## DATA BRIEF (hasil pengumpulan tahap 1 — SEMUA data ada di sini)\n"
        f"JANGAN memanggil tool apa pun lagi; seluruh data yang kamu perlukan ada di bawah. "
        f"Kalau ada metrik yang TIDAK ADA di brief, perlakukan sebagai tidak tersedia "
        f"(keluarkan dari skor, renormalisasi) — JANGAN mengarang.\n\n"
        f"{brief}\n\n---\n"
        f"## Perintah user\nMode KOIN. Analisa mendalam koin: **{coin}** berdasarkan DATA BRIEF "
        f"di atas. Terapkan metodologi skoring & format output Telegram sepenuhnya."
    )


def _urai_keluaran(stdout):
    """(teks jawaban, event result | None) dari keluaran `claude -p`.

    Keluaran stream-json dipakai supaya PEMAKAIAN TOKEN terlihat — sampai 27 Sep 2026 bot
    ini tidak pernah mencatatnya, sehingga "hemat token" hanya bisa ditebak. Mode `json`
    biasa TIDAK dipakai: di sana teks setengah jadi saat putaran habis tidak ikut keluar,
    dan penyelamatan jawaban sebagian akan hilang. Di stream-json teks itu masih bisa
    diambil dari pesan terakhir model. Keluaran yang bukan JSON diperlakukan sebagai teks
    apa adanya (perilaku lama).
    """
    teks_terakhir, hasil, ada_json = "", None, False
    alat, ukuran = [], {}          # [(id, label)] berurutan; id -> karakter hasil alat
    tersedia = None                # alat yang BENAR-BENAR diberikan CLI (event init)
    dimuat = {}                    # id ToolSearch -> nama alat yang dimuatnya
    server_mcp = None              # [(nama, status)] — gagal menyala tidak pernah terlihat
    for baris in (stdout or "").splitlines():
        baris = baris.strip()
        if not baris.startswith("{"):
            continue
        try:
            ev = json.loads(baris)
        except ValueError:
            continue
        ada_json = True
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            tersedia = ev.get("tools")
            server_mcp = [(m.get("name"), m.get("status")) for m in ev.get("mcp_servers") or []
                          if isinstance(m, dict)]
        elif ev.get("type") == "assistant":
            isi = (ev.get("message") or {}).get("content") or []
            teks = "".join(b.get("text", "") for b in isi
                           if isinstance(b, dict) and b.get("type") == "text")
            if teks.strip():
                teks_terakhir = teks
            for b in isi:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    alat.append((b.get("id"), _label_alat(b.get("name"), b.get("input"))))
        elif ev.get("type") == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    ukuran[b.get("tool_use_id")] = len(json.dumps(b.get("content"),
                                                                  ensure_ascii=False))
                    # ToolSearch: catat alat yang dimuatnya (nama alat, bukan rahasia).
                    # Tanpa ini, "ToolSearch(54 kar)" disangka gagal menemukan MCP —
                    # padahal servernya sehat (periksa-mcp.yml, 30 Sep 2026).
                    muat = [c.get("tool_name") for c in b.get("content") or []
                            if isinstance(c, dict) and c.get("type") == "tool_reference"]
                    if muat:
                        dimuat[b.get("tool_use_id")] = muat
        elif ev.get("type") == "result":
            hasil = dict(ev)
    if not ada_json:
        return (stdout or "").strip(), None
    if hasil is not None:
        hasil["_alat"] = [(label + (f"->{'/'.join(dimuat[i])}" if i in dimuat else ""),
                           ukuran.get(i, 0)) for i, label in alat]
        hasil["_tersedia"] = tersedia
        hasil["_mcp"] = server_mcp
    jawaban = (hasil or {}).get("result") or teks_terakhir
    return (jawaban or "").strip(), hasil


def _label_alat(nama, masukan):
    """Nama alat untuk log PUBLIK: hanya nama, plus nama skrip untuk Bash — argumennya
    TIDAK ikut (bisa berisi potongan alamat wallet dari pesan pengguna)."""
    nama = (nama or "?").replace("mcp__", "")
    if nama == "Bash":
        m = re.search(r"cloud/([\w-]+\.py)", str((masukan or {}).get("command", "")))
        return f"Bash:{m.group(1)}" if m else "Bash"
    return nama


def _catat_pemakaian(hasil, model, max_turns):
    """Satu baris per panggilan model — bahan untuk memangkas yang benar-benar boros."""
    u = hasil.get("usage") or {}
    print(f"[token] model={model or 'bawaan'} putaran={hasil.get('num_turns')}/{max_turns} "
          f"masuk={u.get('input_tokens', 0)} cache_baca={u.get('cache_read_input_tokens', 0)} "
          f"cache_tulis={u.get('cache_creation_input_tokens', 0)} "
          f"keluar={u.get('output_tokens', 0)} "
          f"setara_usd={float(hasil.get('total_cost_usd') or 0):.4f} "
          f"durasi={float(hasil.get('duration_ms') or 0) / 1000:.0f}s "
          f"akhir={hasil.get('subtype')}", file=sys.stderr)
    tersedia = hasil.get("_tersedia")
    if tersedia is not None:
        bawaan = sorted(t for t in tersedia if not t.startswith("mcp__"))
        # "pending" = masih menyambung di latar (bawaan CLI); alatnya tetap bisa dimuat
        # lewat ToolSearch, yang menunggu server siap. Bukan tanda gagal.
        mcp = ", ".join(f"{n}={st}" for n, st in hasil.get("_mcp") or []) or "-"
        print(f"[token] tersedia: {len(tersedia)} alat — bawaan: {', '.join(bawaan) or '-'}"
              f" — MCP: {mcp}", file=sys.stderr)
    alat = hasil.get("_alat") or []
    if alat:
        # Tiap alat = satu putaran tambahan yang membaca ulang seluruh konteks, dan hasilnya
        # ikut terbawa di semua putaran berikutnya — ukuran hasil menunjukkan beratnya.
        print("[token] alat: " + ", ".join(f"{label}({n:,} kar)" for label, n in alat),
              file=sys.stderr)


PETUNJUK_MCP = (
    "\n\n(Catatan alat: alat MCP — mcp__coinmarketcap__*, "
    "mcp__blockscout__* — dimuat lewat ToolSearch. Kalau memang perlu, muat SEKALI dengan "
    "kueri `select:` berisi SEMUA nama persis yang dibutuhkan, mis. "
    "`select:mcp__coinmarketcap__cryptoQuotesLatest,mcp__coinmarketcap__fearAndGreedLatest`. "
    "JANGAN menjelajah dengan kata kunci berulang — tiap ToolSearch memakan satu putaran.)\n")


# System prompt bawaan Claude Code adalah instruksi AGEN PEMROGRAMAN (gaya kode, git, alur
# edit berkas, info lingkungan & status git repo) — tidak satu pun dipakai bot pasar, tapi
# dibayar di SETIAP panggilan. Diukur 16 Okt 2026 (claude 2.1.299, alat WebSearch+WebFetch,
# prompt sepele): bawaan 12.023 token masuk, diganti 3.310 — sisa itu definisi alat yang
# memang perlu. Seluruh instruksi bot ada di prompt pengguna (chat.md, seed peran, brief),
# jadi tidak ada yang hilang. BOT_SYSTEM_BAWAAN=1 mengembalikan perilaku lama.
SYSTEM_PROMPT_BOT = (
    "Kamu adalah bot analisa pasar berbahasa Indonesia yang menjawab lewat Telegram. "
    "Seluruh instruksi, data, dan pertanyaan ada di pesan pengguna — ikuti itu persis. "
    "Pakai alat hanya bila instruksi atau pertanyaannya memerlukan; jawaban akhirmu adalah "
    "teks yang langsung dikirim ke pengguna. Ringkas: patuhi anggaran panjang di instruksi, "
    "tanpa basa-basi, tanpa mengulang data yang sudah disebut, dan jangan pernah menyalin "
    "kalimat instruksi ke jawaban.")
# Kalimat "Ringkas: ..." ditambahkan sesudah uji A/B 16 Okt: tanpa itu jawaban 13-35% lebih
# panjang (system prompt bawaan memuat perintah ringkas), dan satu jawaban menyalin
# instruksi brief ("sebut dua-duanya, jangan pilih satu") ke pengguna.


def _arg_system_prompt():
    if os.environ.get("BOT_SYSTEM_BAWAAN", "").strip() == "1":
        return []
    return ["--system-prompt", SYSTEM_PROMPT_BOT]


def _pesan_jatah_habis(mentah):
    """Pesan untuk pengguna kalau jatah langganan Claude habis, atau None.

    22 Des 2026: empat pertanyaan dijawab "Claude gagal (exit 1). Detailnya ada di log
    Actions", padahal sebabnya jatah 5 jam habis dan jam pulihnya tertulis di keluaran.
    """
    if "usage_limit_reached" not in (mentah or ""):
        return None
    jenis = re.search(r'"rateLimitType":\s*"(\w+)', mentah)
    batas = {"five_hour": " 5 jam", "seven_day": " mingguan"}.get(jenis.group(1) if jenis else "", "")
    pulih = re.search(r'"resetsAt":\s*(\d{10})\b', mentah)
    if not pulih:
        return f"Jatah pemakaian Claude{batas} sudah habis. Coba lagi beberapa jam lagi."
    w = datetime.fromtimestamp(int(pulih.group(1)), timezone.utc) + timedelta(hours=7)
    return (f"Jatah pemakaian Claude{batas} sudah habis. Pulih {w.day} "
            f"{_BULAN_ID[w.month - 1][:3]} {w:%H:%M} WIB; kirim ulang pesanmu setelah itu.")


def run_claude(prompt, timeout, max_turns, model=None, with_tools=True, tools_override=None):
    claude = shutil.which("claude")
    if not claude:
        return None, "Perintah `claude` tidak ditemukan di runner."
    if tools_override is not None:
        tools = tools_override
    elif with_tools:
        tools = ALLOWED_TOOLS
    else:
        tools = ""   # tahap sintesis tidak butuh tool (data sudah di brief)
    # Prompt lewat STDIN, bukan argumen: Linux membatasi SATU argumen 131.072 byte
    # (MAX_ARG_STRLEN). Run 51013460250 (22 Des 2026): prompt sintesis BTC 133 ribu byte ->
    # OSError E2BIG, bot berhenti tanpa jawaban.
    cmd = [
        claude, "-p",
        "--output-format", "stream-json", "--verbose",
        "--allowedTools", tools,
        "--dangerously-skip-permissions",
        "--max-turns", str(max_turns),
    ]
    # --tools = alat bawaan yang BENAR-BENAR tersedia. --allowedTools saja tidak membatasi
    # apa pun di bawah --dangerously-skip-permissions — diuji 30 Sep 2026: dengan
    # --allowedTools "WebSearch,WebFetch" model tetap mendapat ~33 alat (Bash, Edit, Write,
    # Task, ...). Akibatnya (1) pemisahan Bash/WebFetch di atas tidak pernah berlaku, dan
    # (2) definisi semua alat itu ikut dibayar di setiap putaran — termasuk sintesis Opus
    # yang tidak memakai alat sama sekali (uji lokal: 33,9 rb -> 6,8 rb token masuk).
    # ToolSearch ikut bila ada MCP: alat MCP bisa ditunda dan hanya dimuat lewat ToolSearch.
    bawaan = [t for t in (tools or "").split(",") if t and not t.startswith("mcp__")]
    if "mcp__" in (tools or ""):
        bawaan.append("ToolSearch")
    cmd += ["--tools", ",".join(bawaan)]
    # --mcp-config HANYA kalau ada tool MCP yang benar-benar diizinkan. Sebelumnya selalu
    # dikirim, termasuk ke tahap SINTESIS yang tools-nya kosong — keempat server MCP
    # dinyalakan, ditunggu siap, lalu tidak dipakai sama sekali. Itu biaya start yang
    # dibayar di setiap analisa untuk nol manfaat.
    if "mcp__" in (tools or ""):
        cmd += ["--mcp-config", MCP_CONFIG]
        # Alat MCP tertunda (dimuat lewat ToolSearch). Run 37248977364: model mencari
        # dengan kata kunci lima kali — lima putaran dari jatah delapan — sebelum memakai
        # satu pun. Ditempel di sini, bukan di chat.md, supaya berlaku untuk semua mode
        # ber-MCP tanpa membengkakkan prompt sapaan yang tidak memakai MCP.
        prompt = prompt + PETUNJUK_MCP
    if model:
        cmd += ["--model", model]
    cmd += _arg_system_prompt()
    try:
        result = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, cwd=REPO_ROOT,
        )
    except subprocess.TimeoutExpired:
        return None, f"Waktu proses melebihi batas {timeout} detik."
    except OSError as e:
        # Gagal MENYALAKAN proses harus jadi galat biasa: pemanggil punya jalur cadangan dan
        # pesan untuk pengguna. Dibiarkan naik, seluruh run mati tanpa balasan.
        print(f"[claude] tidak bisa dijalankan: {type(e).__name__} errno={e.errno}",
              file=sys.stderr)
        return None, "Claude tidak bisa dijalankan. Detailnya ada di log Actions."
    teks, hasil = _urai_keluaran(result.stdout)
    if hasil:
        _catat_pemakaian(hasil, model, max_turns)
    if result.returncode != 0:
        mentah = (result.stderr or result.stdout or "")
        # KEHABISAN PUTARAN BUKAN KEGAGALAN TOTAL. Claude keluar dengan exit 1 dan pesan
        # "Reached max turns", tapi stdout sering sudah berisi jawaban yang hampir jadi.
        # Membuangnya dan mengirim "Claude gagal" berarti user tidak menerima apa pun,
        # padahal seluruh pekerjaan dan tokennya sudah dibayar. Terjadi nyata pada
        # "cari penyebab kenapa lit naik hari ini".
        sebagian = teks
        habis = ("max turns" in mentah.lower()
                 or (hasil or {}).get("subtype") == "error_max_turns")
        if habis and len(sebagian) >= 200:
            print(f"[claude] kehabisan putaran ({max_turns}) — mengirim jawaban sebagian "
                  f"({len(sebagian)} karakter)", file=sys.stderr)
            return (sebagian + NL * 2
                    + f"_(jawaban ini terpotong: batas {max_turns} langkah tercapai "
                      f"sebelum selesai — tanya lagi kalau ada bagian yang menggantung)_",
                    None)
        # Log dapat detail LENGKAP; user hanya ringkasannya. Dulu 1.500 karakter stderr
        # mentah dikirim apa adanya ke Telegram — selain tak terbaca, keluaran seperti itu
        # bisa memuat potongan token, path, atau isi konfigurasi. Repo ini publik dan
        # chat ID pun sengaja di-hash; mengirim stderr mentah membatalkan kehati-hatian itu.
        print(f"[claude] exit {result.returncode}:\n{mentah[-2000:]}", file=sys.stderr)
        habis_jatah = _pesan_jatah_habis((result.stderr or "") + (result.stdout or ""))
        if habis_jatah:
            return None, habis_jatah
        return None, f"Claude gagal (exit {result.returncode}). Detailnya ada di log Actions."
    return teks, None


JEJAK_PATH = os.path.join(BASE_DIR, "data", "diproses.json")
JEDA_DUPLIKAT = 180        # detik — batas dianggap duplikat
JEDA_SENYAP = 25           # di bawah ini dilewati diam-diam (dispatch ganda asli)


def token_aktif():
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def _sidik(chat_id, text, photo_file_id, balas=None):
    """Sidik pesan yang STABIL antar-proses.

    WAJIB hashlib, bukan hash() bawaan: hash() string diacak ulang tiap proses Python
    (PYTHONHASHSEED), sehingga pesan yang sama menghasilkan sidik berbeda di run berbeda
    dan pencegahan duplikat sama sekali tidak bekerja.
    """
    # Kutipan ikut disidik: membalas DUA pesan lama berbeda dengan teks yang sama
    # ("lanjutkan yang ini") menghasilkan sidik identik tanpa ini, dan yang kedua
    # dilewati diam-diam sebagai "duplikat" padahal maksudnya lain sama sekali.
    kutip = ((balas or {}).get("teks") or "").strip().lower()[:120]
    inti = f"{chat_id}|{(text or '').strip().lower()}|{photo_file_id or ''}|{kutip}"
    return hashlib.sha256(inti.encode("utf-8")).hexdigest()[:16]


def sudah_diproses(chat_id, text, photo_file_id, balas=None):
    """Cegah satu pesan diproses dua kali.

    Telegram/Cloudflare kadang mengirim dispatch GANDA untuk satu pesan — terpantau pada
    4 Agustus 2026: dua run terpicu pada 14:12:28 dan 14:12:29 untuk pesan "analisa gold"
    yang sama. Akibatnya user menerima DUA balasan berbeda (yang satu datanya gagal ditarik)
    dan kuota Claude terpakai dua kali.

    Aman dilakukan di sisi bot karena workflow memakai concurrency group: run kedua baru
    mulai setelah run pertama selesai DAN commit jejaknya, sehingga run kedua pasti melihat
    catatan itu saat checkout.

    Jendela sengaja pendek (3 menit): duplikat nyata datang dalam hitungan detik, sedangkan
    user yang benar-benar ingin mengulang perintah yang sama biasanya berjarak lebih lama.
    """
    sidik = _sidik(chat_id, text, photo_file_id, balas)
    sekarang = time.time()
    try:
        with open(JEJAK_PATH, encoding="utf-8") as f:
            jejak = json.load(f)
    except Exception:
        jejak = []

    for j in jejak:
        if j.get("sidik") == sidik and sekarang - j.get("waktu", 0) < JEDA_DUPLIKAT:
            umur = int(sekarang - j["waktu"])
            print(f"[proses] DILEWATI — pesan sama sudah diproses {umur} detik lalu "
                  f"(pencegah dispatch ganda)", file=sys.stderr)
            # Duplikat NYATA datang dalam hitungan detik — itu dilewati diam-diam supaya
            # user tidak menerima pesan tambahan untuk sesuatu yang cuma ia kirim sekali.
            # Tapi kalau jaraknya sudah puluhan detik, kemungkinan besar user memang
            # SENGAJA mengulang. Diam saja di situ membuatnya mengira bot rusak, jadi
            # beri kabar singkat + cara mengulangnya.
            if umur >= JEDA_SENYAP:
                send_message(token_aktif(), chat_id,
                             f"↩️ Perintah yang sama baru saja diproses ({umur} detik lalu), "
                             "jadi tidak aku ulang otomatis.\n"
                             "Kalau memang ingin diulang, tunggu sebentar atau ubah sedikit "
                             "perintahnya (mis. tambahkan kata 'lagi').")
            return True

    jejak = [j for j in jejak if sekarang - j.get("waktu", 0) < 3600][-50:]
    jejak.append({"sidik": sidik, "waktu": sekarang,
                  "waktu_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")})
    try:
        os.makedirs(os.path.dirname(JEJAK_PATH), exist_ok=True)
        with open(JEJAK_PATH, "w", encoding="utf-8") as f:
            json.dump(jejak, f, indent=1)
    except Exception as e:
        print(f"[proses] gagal menulis jejak duplikat: {e}", file=sys.stderr)
    return False


def tandai_gagal(alasan):
    """Tinggalkan penanda bahwa user TIDAK menerima jawaban sungguhan.

    Workflow tidak bisa menyimpulkannya sendiri: skrip ini menangkap kegagalan
    model, mengirimkannya sebagai pesan, lalu keluar 0 — jadi outcome langkahnya
    "success" persis seperti run yang berhasil. Penanda batas baca Telegram
    bergantung pada beda itu; tanpa penanda ini, jendela dua bulan hangus
    sementara user cuma memegang pesan error.
    """
    path = os.environ.get("BERKAS_GAGAL")
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(alasan)[:200])
        print("[proses] penanda gagal ditulis — batas baca TIDAK akan dimajukan",
              file=sys.stderr)
    except OSError as e:
        # Gagal menulis penanda berarti batas bisa maju diam-diam. Harus kelihatan.
        print(f"[proses] PENANDA GAGAL TIDAK TERTULIS ({type(e).__name__}) — "
              "batas baca Telegram berisiko maju padahal jawaban tidak sampai",
              file=sys.stderr)


def process(token, chat_id, text, photo_file_id=None, balas=None, dokumen=None):
    # file_id dokumen ikut disidik: mengirim DUA PDF berbeda tanpa caption menghasilkan
    # sidik yang identik tanpa itu, dan yang kedua dilewati diam-diam sebagai duplikat.
    if sudah_diproses(chat_id, text, photo_file_id or (dokumen or {}).get("file_id"),
                      balas):
        return

    simbol = jenis = simbol_chat = jenis_chat = None   # dipakai pencatat rapor di akhir
    # Disiapkan di sini, bukan hanya di cabang chat: jalur analisa/narasi tidak pernah
    # melewatinya, dan judul_aset() di ujung dipakai oleh SEMUA jalur.
    #   None = user menyebut sendiri / ditebak · "balas" = dari pesan yang dibalas
    #   "lanjut" = dibawa dari giliran terakhir
    asal_aset = None
    brief = None          # DATA BRIEF tahap-1 (hanya terisi di analisa koin); dipakai
                          # audit keterlacakan angka. Dideklarasikan di sini supaya
                          # SELALU terdefinisi di semua cabang, termasuk mode foto.

    # --- Mode PDF (baca dokumen) -------------------------------------------
    # Diperiksa SEBELUM foto: sebuah pesan bisa membawa dokumen sekaligus caption, dan
    # dokumennya yang jadi pokok pesan.
    if dokumen:
        nama = dokumen.get("nama") or "dokumen.pdf"
        ukuran = dokumen.get("ukuran") or 0
        if not dokumen.get("pdf"):
            print(f"[proses] dokumen bukan PDF: {nama!r}", file=sys.stderr)
            send_message(token, chat_id,
                         f"📎 Aku terima {nama}, tapi sejauh ini aku baru bisa membaca "
                         f"PDF. Kalau isinya penting, kirim versi PDF-nya atau tempel "
                         f"bagian yang relevan sebagai teks ya.")
            return
        print(f"[proses] kind=pdf nama={nama!r} ukuran={ukuran}", file=sys.stderr)
        if ukuran > BATAS_UNDUH_BYTE:
            # Batas API, bukan batas kita — dan alasannya harus benar. "Gagal mengunduh"
            # akan membuat user mencoba lagi berkali-kali untuk sesuatu yang mustahil.
            send_message(token, chat_id,
                         f"❌ PDF-nya {ukuran / 1024 / 1024:.1f} MB. Bot Telegram cuma "
                         f"bisa mengambil berkas sampai 20 MB, jadi ini di luar "
                         f"jangkauanku. Coba kirim bagian yang relevan saja.")
            return
        send_message(token, chat_id, f"📄 Oke, aku baca {nama} dulu...")
        berkas = unduh_berkas(token, dokumen["file_id"], "tg_pdf", ".pdf")
        if not berkas:
            send_message(token, chat_id, "❌ Gagal mengunduh PDF-nya. Coba kirim ulang ya.")
            return
        hasil = baca_pdf(berkas)
        print(f"[pdf] {hasil['halaman']} halaman, {len(hasil['teks'])} karakter"
              + (" (DIPOTONG)" if hasil.get("terpotong") else "")
              + (f" — {hasil['catatan']}" if hasil.get("catatan") else ""), file=sys.stderr)
        timeout = int(os.environ.get("ANALYSIS_TIMEOUT", "900"))
        model_pdf, putaran_pdf, tingkat_pdf = bobot_pdf(hasil, text)
        print(f"[pdf] bobot: {tingkat_pdf} -> {model_pdf}, {putaran_pdf} putaran",
              file=sys.stderr)
        # Tool vision: dipakai HANYA kalau lapisan teksnya kosong dan model harus
        # merender halamannya sendiri. Kalau teksnya sudah ada, ia tinggal membaca.
        output, err = run_claude(
            build_pdf_prompt(text, hasil, nama, berkas, chat_id, balas,
                             dalam=tingkat_pdf.startswith(("DALAM", "PINDAI"))),
            timeout, max_turns=putaran_pdf, model=model_pdf,
            tools_override=ALLOWED_TOOLS_VISION)
        try:
            os.remove(berkas)
        except OSError:
            pass
        if err:
            print(f"[proses] pdf GAGAL: {err[:300]}", file=sys.stderr)
            body = f"❌ {err}"
            tandai_gagal(err)
        elif not output:
            body = "❌ Selesai tapi output kosong. Coba lagi."
            tandai_gagal("output kosong")
        else:
            body = output
        if send_message(token, chat_id, body):
            print(f"[proses] balasan PDF {len(body)} karakter TERKIRIM", file=sys.stderr)
            if not body.startswith("❌"):
                simpan_riwayat(chat_id, f"[PDF] {nama} — {text}".strip(" —"), body)
                belajar_dari(token, chat_id, text, body, sumber="pdf")
        return

    # --- Mode FOTO (analis visual) -----------------------------------------
    if photo_file_id:
        print(f"[proses] kind=foto caption={text[:60]!r}", file=sys.stderr)
        send_message(token, chat_id, "🖼️ Oke, aku baca gambarnya dan cari kaitannya...")
        img = download_photo(token, photo_file_id)
        if not img:
            send_message(token, chat_id, "❌ Gagal mengunduh gambarnya. Coba kirim ulang ya.")
            return
        timeout = int(os.environ.get("ANALYSIS_TIMEOUT", "900"))
        # Model pintar (vision + penalaran); Read diizinkan untuk 'melihat' gambar.
        output, err = run_claude(build_photo_prompt(text, img, chat_id, balas), timeout, max_turns=45,
                                 model=MODEL_SYNTH, tools_override=ALLOWED_TOOLS_VISION)
        try:
            os.remove(img)
        except OSError:
            pass
        if err:
            print(f"[proses] foto GAGAL: {err[:300]}", file=sys.stderr)
            body = f"❌ {err}"
        elif not output:
            body = "❌ Selesai tapi output kosong. Coba lagi."
        else:
            body = output
        # Jalur foto punya pengiriman SENDIRI, sehingga dua pengaman di jalur utama
        # sempat terlewat di sini: stempel waktu dan peringatan audit. Padahal analisa
        # gambar justru rawan — angkanya sering dibaca dari gambar lama tanpa tanggal.
        kesegaran_foto = audit_kesegaran(body)      # pada teks ASLI, lihat jalur utama
        if not body.startswith("❌"):
            body = pastikan_bertanggal(body)
        if not body.startswith("❌"):
            catatan_foto = peringatan_audit(None, None, kesegaran_foto)
            if catatan_foto:
                body = sisipkan_peringatan(body, catatan_foto)
                print(f"[audit] peringatan foto DIKIRIM: {catatan_foto[:60]}", file=sys.stderr)
        if send_message(token, chat_id, body):
            print(f"[proses] balasan foto {len(body)} karakter TERKIRIM", file=sys.stderr)
            print(f"[audit] {kesegaran_foto}", file=sys.stderr)
            # Tanpa ini, pertanyaan lanjutan sesudah kirim gambar ("jadi menurutmu
            # gimana?") datang tanpa tahu gambar apa yang barusan dibahas.
            simpan_riwayat(chat_id, text or "(mengirim gambar)", body)
            belajar_dari(token, chat_id, text, body, sumber="gambar")
        else:
            print("[proses] GAGAL KIRIM balasan foto — cek TELEGRAM_BOT_TOKEN", file=sys.stderr)
        return

    kind = classify(text)
    print(f"[proses] kind={kind} teks={text[:60]!r}", file=sys.stderr)
    # Dititipkan SEKALI di sini, sebelum jalur mana pun bercabang, supaya pengumpul
    # data di kedua jalur melihat teks yang sama persis.
    PESAN_ASLI["teks"] = text

    if kind == "chart":
        _pastikan_path(BASE_DIR)
        jalankan_chart(token, chat_id, text, balas)
        return

    if kind == "help":
        # Dicek juga hasil kirimnya — jalur ini sempat tanpa log sama sekali,
        # sehingga sulit membedakan "terkirim" dari "gagal diam-diam".
        if send_message(token, chat_id, HELP_TEXT):
            print("[proses] teks bantuan TERKIRIM ke Telegram", file=sys.stderr)
        else:
            print("[proses] GAGAL KIRIM teks bantuan — cek TELEGRAM_BOT_TOKEN",
                  file=sys.stderr)
        return

    if kind == "cariwallet":
        # TANPA MODEL. Mencari di daftar alamat adalah pekerjaan kode; model hanya
        # menambah biaya dan membuka pintu alamat KARANGAN — dan alamat karangan bisa
        # membuat user mengirim dana ke tempat yang salah.
        frag, token_konteks = konteks_wallet(text)
        frag = frag or ""
        arg = ["cloud/cariwallet.py", frag, "--batas", "20"]
        if token_konteks:
            # Menyisir daftar trader per token: tiap kandidat satu permintaan berbobot 5,
            # dan paket Free GMGN hanya 1/detik. Batasnya ditahan supaya balasan tetap
            # datang dalam waktu wajar.
            arg += ["--di", token_konteks, "--maks-token", "24"]
        keluaran, _ = _jalankan_terukur("CARI WALLET (cariwallet.py)", arg, 0)
        isi = (keluaran or "").strip() or (
            "❌ Pencarian alamat gagal dijalankan. Coba lagi sebentar lagi.")
        if send_message(token, chat_id, isi):
            print(f"[proses] hasil cari wallet {len(isi)} karakter TERKIRIM", file=sys.stderr)
            # Alamat tidak boleh masuk riwayat (repo publik) — yang disimpan ringkasannya.
            simpan_riwayat(chat_id, text,
                           f"(ringkasan; alamat tidak disimpan) Pencarian alamat "
                           f"\"{frag}\": {isi.count('`') // 2} hasil.")
        else:
            print("[proses] GAGAL KIRIM hasil cari wallet", file=sys.stderr)
        return

    if kind == "tokenbaru":
        # TANPA MODEL. Pertanyaannya murni data: daftar pool baru + hasil pemeriksaan
        # kontraknya. Kartunya disusun KODE di tokenbaru.py, jadi tidak ada angka yang bisa
        # dikarang, tidak ada biaya model, dan jawabannya datang dalam hitungan detik.
        chain = chain_token_baru(text) or "bsc"
        keluaran, _ = _jalankan_terukur(
            f"TOKEN BARU {chain.upper()} (tokenbaru.py)",
            ["cloud/tokenbaru.py", "--chain", chain, "--limit", "5", "--min-liq", "5000"], 0)
        isi = (keluaran or "").strip()
        if not isi:
            isi = ("❌ Pemindai token baru gagal menarik data (GeckoTerminal/GoPlus). "
                   "Coba lagi sebentar lagi.")
        if send_message(token, chat_id, isi):
            print(f"[proses] kartu token baru {len(isi)} karakter TERKIRIM", file=sys.stderr)
            # Yang DIKIRIM kartu penuh; yang DISIMPAN ringkasannya — alamat kontrak
            # membuat seluruh balasan ditolak penyaring privasi (repo ini publik).
            simpan_riwayat(chat_id, text, ringkas_token_baru(isi, chain))
        else:
            print("[proses] GAGAL KIRIM kartu token baru", file=sys.stderr)
        return

    timeout = int(os.environ.get("ANALYSIS_TIMEOUT", "900"))

    if kind == "analisa":
        words = normal_perintah_analisa(text).strip().lower().split()
        jenis, simbol = jenis_aset(" ".join(words[1:]))
        # Normalisasi NAMA PROYEK -> TICKER dilakukan DI SINI, bukan di dalam
        # data_mentah_crypto. Di sana hasilnya cuma variabel lokal, sehingga brief benar
        # tapi rapor.jsonl tetap mencatat "HYPERLIQUID". Satu aset lalu terpecah dua di
        # rekam jejak — dan ekspektansi serta alpha dihitung dari kelompok yang salah.
        if simbol and jenis == "crypto":
            try:
                from indicators import resolve_ticker
                tik, _cid, _nama = resolve_ticker(simbol)
                if tik and tik.upper() != simbol.upper():
                    print(f"[routing] {simbol} -> {tik}", file=sys.stderr)
                    simbol = tik
            except Exception as e:
                print(f"[routing] normalisasi dilewati ({type(e).__name__})", file=sys.stderr)
        if simbol and jenis != "crypto":
            # SAHAM / FOREX: jalur terpisah. Script crypto (DefiLlama, holder Ethereum,
            # whale) tidak berlaku dan hanya menghasilkan error atau angka tak nyambung.
            label = ("saham" if jenis == "saham"
                     else "komoditas" if simbol.endswith("=F") else "forex")
            send_message(token, chat_id,
                         f"⏳ Oke, riset {label} {_NAMA_TAMPIL.get(simbol, simbol)}. "
                         f"Tahap 1: kumpulkan data...")
            # Data deterministik dikumpulkan KODE (tidak bisa dilewatkan model), berita
            # dicari model karena butuh penilaian. Kalau berita gagal, analisa TETAP jalan
            # dengan data angkanya — sebelumnya satu kegagalan model mengosongkan semuanya.
            mentah = data_mentah_pasar(simbol, jenis)
            berita, err = run_claude(build_gather_pasar(simbol, jenis), min(timeout, 300),
                                     max_turns=20, model=MODEL_GATHER,
                                     tools_override=TOOLS_BERITA)
            if err or not berita:
                print(f"[proses] pencarian berita gagal ({str(err)[:120]}) — "
                      f"lanjut dengan data angka saja", file=sys.stderr)
                berita = "[KATALIS]" + NL + "Pencarian berita gagal — tidak ada data berita."
            brief = mentah + NL + NL + berita
            if not mentah.strip():
                print(f"[proses] tahap-1 {label} GAGAL: data mentah kosong", file=sys.stderr)
                output = None
            else:
                print(f"[proses] tahap-1 {label} OK, brief {len(brief)} karakter "
                      f"(kode {len(mentah)} + berita {len(berita)}) -> tahap-2",
                      file=sys.stderr)
                send_message(token, chat_id, "🧠 Tahap 2: analisa & susun laporan...")
                output, err = run_claude(build_synth_pasar(simbol, jenis, brief),
                                         min(timeout, 420), max_turns=12,
                                         model=MODEL_SYNTH, with_tools=False)
        elif simbol:
            coin = simbol
            # DUA TAHAP (model tiering): Haiku kumpulkan data -> Opus menganalisa.
            send_message(token, chat_id, f"⏳ Oke, riset koin {coin}. Tahap 1: kumpulkan data...")
            t_gather = min(timeout, 300)
            mentah = data_mentah_crypto(coin)
            if _MINTA_NARATIF.search(text or ""):
                mentah += NL + NL + data_naratif(coin)
            berita, err = run_claude(build_gather_prompt(coin), t_gather, max_turns=20,
                                     model=MODEL_GATHER, tools_override=TOOLS_BERITA)
            if err or not berita:
                print(f"[proses] pencarian berita gagal ({str(err)[:120]}) — "
                      f"lanjut dengan data angka saja", file=sys.stderr)
                berita = "[KATALIS]" + NL + "Pencarian berita gagal — tidak ada data berita."
            brief = mentah + NL + NL + berita
            err = None if mentah.strip() else "data mentah kosong"
            if err:
                print(f"[proses] tahap-1 (gather, {MODEL_GATHER}) GAGAL: {err[:300]}", file=sys.stderr)
                output = None
            elif not brief:
                print("[proses] tahap-1 brief kosong", file=sys.stderr)
                output, err = None, "Pengumpulan data kosong. Coba lagi."
            else:
                print(f"[proses] tahap-1 OK ({MODEL_GATHER}), brief {len(brief)} karakter -> "
                      f"tahap-2 ({MODEL_SYNTH})", file=sys.stderr)
                send_message(token, chat_id, "🧠 Tahap 2: analisa & susun laporan...")
                output, err = run_claude(build_synth_prompt(coin, brief), min(timeout, 420),
                                         max_turns=12, model=MODEL_SYNTH, with_tools=False)
        else:
            # SCAN (tanpa koin) butuh penemuan kandidat -> satu model pintar saja.
            send_message(token, chat_id, "⏳ Oke, scan pasar. Tunggu beberapa menit ya...")
            output, err = run_claude(build_analisa_prompt(text), timeout, max_turns=60,
                                     model=MODEL_SYNTH)
    elif kind == "narasi":
        send_message(token, chat_id, "🔍 Oke, aku telusuri narasi yang lagi bergerak. "
                                     "Ini agak lama karena aku petakan sektornya dulu...")
        # Screening narasi memang berat (banyak kandidat), tapi tetap dibatasi supaya
        # tidak memonopoli antrean selama 15 menit.
        # Screening memang butuh web DAN shell sekaligus (cari kandidat lalu hitung
        # indikatornya). Ini kompromi yang disadari, bukan kelalaian — jalur inilah yang
        # paling terbuka terhadap penyisipan lewat halaman web.
        # Peta narasi cara mentor #2 disiapkan KODE lebih dulu (rotasi.py): kategori yang
        # menguat + pemimpin/kandidatnya, dan big cap yang unggul + koin ASLI ekosistemnya.
        # Gagal tidak menghentikan screening — model tetap punya kategori.py.
        # Langkah 1 (kondisi pasar) juga disiapkan kode, paralel dengan screening: dulu
        # model mengambilnya sendiri lewat 3 panggilan alat — tiap panggilan = satu putaran
        # yang membaca ulang seluruh konteks. Datanya sama; yang berubah hanya siapa yang
        # mengambil.
        tugas_n = [("SCREENING NARASI (rotasi.py)", ["cloud/rotasi.py", "--ringkas"]),
                   ("PASAR GLOBAL (pasarglobal.py)", ["cloud/pasarglobal.py"]),
                   ("SENTIMEN (sentiment.py BTC)", ["cloud/sentiment.py", "BTC"]),
                   ("MUSIM ALTCOIN (musim.py)", ["cloud/musim.py", "--json"])]
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(tugas_n)) as pool:
            hasil_n = list(pool.map(lambda t: _jalankan_terukur(t[0], t[1]), tugas_n))
        bagian_n = []
        for (label, _a), (keluar_n, err_n) in zip(tugas_n, hasil_n):
            bagian_n.append(f"[{label}]\n" + (keluar_n if keluar_n and not err_n
                                              else f"(gagal: {err_n or 'keluaran kosong'})"))
        screening = "\n\n".join(bagian_n)
        output, err = run_claude(build_narasi_prompt(text, screening), min(timeout, 600),
                                 max_turns=70,
                                 model=MODEL_NARASI, tools_override=TOOLS_LONGGAR)
    else:  # chat
        # Bobot ditentukan dari BERAT pertanyaannya, bukan dari ada/tidaknya riwayat.
        # Lihat bobot_chat(): tiga tingkat, dan konteks kini MENURUNKAN bobot.
        # balas ikut: membalas pesan lama BERARTI ada konteks, dan itu justru
        # menurunkan bobot — benangnya sudah ada, tidak perlu digali dari nol.
        ada_konteks = bool(konteks_percakapan(chat_id, balas=balas).strip())
        jatah, model_chat, putaran, tingkat = bobot_chat(text, ada_konteks)
        lanjut_dari = lanjutan_pasar(text, chat_id)
        if lanjut_dari and putaran < 20:
            jatah, model_chat, putaran = 300, MODEL_NARASI, 20
            tingkat = f"SEDANG (lanjutan pertanyaan pasar {lanjut_dari})"
        print(f"[proses] bobot chat: {tingkat} -> {jatah} dtk, {model_chat}, "
              f"{putaran} putaran", file=sys.stderr)

        # Kalau pesannya menyebut ASET, kumpulkan datanya lewat KODE. Cakupannya sudah
        # mengikuti PETA KORELASI dengan sendirinya: data_mentah_pasar tidak menarik script
        # crypto, dan data_mentah_crypto tidak menarik makro/saham.
        # Efek terpenting: brief jadi ADA di mode ngobrol, sehingga audit keterlacakan
        # angka berjalan di sini juga — sebelumnya mode ini keluar tanpa pemeriksaan,
        # padahal justru paling rawan karangan karena model menjawab lebih bebas.
        # Pencarian dalam DI SINI, bukan di pesan_pasar: di sana fungsinya dipanggil
        # untuk setiap pesan termasuk sapaan.
        jenis_chat, simbol_chat = aset_dari_pesan(text, dalam=True)
        # LANJUTKAN ASET GILIRAN SEBELUMNYA. Pesan lanjutan sering tidak menyebut asetnya
        # lagi ("bagaimana pandanganmu?", "menurutmu masih bisa naik?"), dan tanpa ini
        # brief-nya kosong — datanya harus dicari model sendiri, atau tidak dicari sama
        # sekali. Yang lebih buruk: sebelum kata-kata jebakan ditambal, kekosongan itu
        # justru diisi tebakan dari kata dalam kalimat ("short term" -> koin SHORT).
        #
        # Kapan boleh diwarisi dan urutannya: aset_warisan().
        if not simbol_chat:
            jenis_w, simbol_w, asal_w = aset_warisan(text, chat_id, balas, lanjut_dari)
            if simbol_w:
                jenis_chat, simbol_chat, asal_aset = jenis_w, simbol_w, asal_w
                print(f"[aset] dari pesan yang dibalas: {simbol_w}" if asal_w == "balas" else
                      f"[aset] tidak disebut di pesan — melanjutkan {simbol_w} dari giliran "
                      f"sebelumnya", file=sys.stderr)
        # Dua aset atau lebih -> pertanyaan PERBANDINGAN. aset_dari_pesan sengaja menolak
        # memilih salah satu, jadi tanpa cabang ini brief-nya kosong sama sekali.
        aset_banding = sorted(_semua_aset(text)) if len(_semua_aset(text)) >= 2 else []
        if not simbol_chat and aset_banding:
            try:
                brief = data_banding(aset_banding)
                print(f"[proses] chat: perbandingan {'+'.join(aset_banding)} dikumpulkan "
                      f"kode ({len(brief)} karakter)", file=sys.stderr)
            except Exception as e:
                brief = None
                print(f"[proses] chat: perbandingan gagal ({type(e).__name__})",
                      file=sys.stderr)
        elif simbol_chat:
            try:
                # Ditentukan DULU, supaya blok proyeksi bawaan tidak ikut dihitung saat
                # proyeksi untuk horizon yang diminta akan ditambahkan di bawah.
                minta_proyeksi = bool(
                    _MINTA_PROYEKSI.search(text.lower()) or _KEMANA_RE.search(text)
                    or (asal_aset and _SEBUT_HORIZON.search(text)) or (
                        lanjut_dari and _MINTA_PROYEKSI.search(
                            _pesan_terakhir(chat_id).lower())))
                brief = (data_mentah_crypto(simbol_chat, proyeksi=not minta_proyeksi)
                         if jenis_chat == "crypto"
                         else data_mentah_pasar(simbol_chat, jenis_chat,
                                                proyeksi=not minta_proyeksi))
                # Pertanyaan proyeksi butuh angka yang tidak ada di brief biasa: sebaran
                # historis, ATR, dan — kalau user menyebut target — pengujian target itu.
                if _MINTA_NARATIF.search(text or ""):
                    brief += "\n\n" + data_naratif(simbol_chat)
                # Lanjutan pertanyaan proyeksi ("kalo seminggu?") mewarisi niatnya;
                # horizonnya tetap dibaca dari pesan BARU.
                if minta_proyeksi:
                    brief += "\n\n" + data_proyeksi(text, jenis_chat, simbol_chat)
                    brief += arah_model_kuant(brief, text, simbol_chat)
                # Pertanyaan SEBAB butuh pemisahan berlapis: berapa bagian gerakan ini
                # milik seluruh pasar, berapa milik selera risiko yang lebih luas, dan
                # berapa yang benar-benar khas aset ini.
                if _MINTA_SEBAB.search(text):
                    brief += '\n\n' + data_sebab(jenis_chat, simbol_chat)
                print(f"[proses] chat: data {jenis_chat} {simbol_chat} dikumpulkan kode "
                      f"({len(brief)} karakter)", file=sys.stderr)
            except Exception as e:
                # Kegagalan di sini TIDAK boleh menggagalkan balasan — tanpa brief, model
                # kembali mencari sendiri persis seperti sebelum perubahan ini.
                brief = None
                print(f"[proses] chat: pengumpulan data gagal ({type(e).__name__}) — "
                      f"model mencari sendiri", file=sys.stderr)
        # JAM LIKUIDITAS BERDIRI SENDIRI. Di jalur aset crypto blok ini sudah ikut lewat
        # data_mentah_crypto; pertanyaan rezim makro/likuiditas justru paling sering TANPA
        # nama koin ("likuiditas fed lagi gimana?", "rezim sekarang risk on?") dan dulu
        # dijawab tanpa skor sama sekali. Pertanyaan konsep ("apa itu QT") tidak perlu
        # angka minggu ini.
        if (_MINTA_JAM.search(text or "") and not _KONSEP_RE.search(text or "")
                and not _KONSEP_JAM.search(text or "")
                # Label blok, bukan isinya: kalau blok di jalur koin GAGAL (mis. timeout),
                # brief memuat "[JAM LIKUIDITAS ...] GAGAL DIAMBIL" tanpa skor — dan cek isi
                # akan menjalankan script yang sama sekali lagi (hingga 300 dtk lagi).
                and "[JAM LIKUIDITAS (jam_likuiditas.py)]" not in (brief or "")):
            jam = data_jam()
            if jam:
                brief = (brief + chr(10) * 2 if brief else "") + jam
                print(f"[proses] chat: jam likuiditas {len(jam)} karakter", file=sys.stderr)
        if _KLAIM_ZODIAK.search(text or ""):
            brief = (brief + chr(10) * 2 if brief else "") + _HASIL_ZODIAK
        if _MINTA_KALENDER.search(text or "") and not minta_telegram(text):
            kal = data_kalender(text)
            if kal:
                brief = (brief + chr(10) * 2 if brief else "") + kal
                print(f"[proses] chat: kalender rilis {len(kal)} karakter", file=sys.stderr)
        # "kapan fomc berikutnya?" dulu tidak membawa tanggal apa pun, dan "kapan rilis cpi?"
        # dijawab jam ET + konversi buatan model.
        if _KAPAN_RILIS.search(text or "") and not _ACARA_ASET.search(text or ""):
            resmi, err_r = _jalankan_terukur("JADWAL RESMI (jadwal.py)",
                                             ["cloud/jadwal.py", "--baris"])
            if resmi and not err_r and not resmi.startswith("GAGAL"):
                brief = ((brief + NL * 2 if brief else "") + "### JADWAL RESMI RILIS BERIKUTNYA "
                         "(jadwal.py; BLS, BEA, The Fed)" + NL + resmi)
        # PPI -> KEJUTAN CPI BERDIRI SENDIRI, dengan alasan yang sama seperti riset
        # Telegram di bawah: pertanyaan PPI hampir tidak pernah menyebut aset.
        if _MINTA_PPI_CPI.search(text or ""):
            ppi = data_ppi_cpi()
            if ppi:
                brief = (brief + chr(10) * 2 if brief else "") + ppi
                print(f"[proses] chat: uji PPI->kejutan CPI {len(ppi)} karakter",
                      file=sys.stderr)
        # PETA RILIS juga berdiri sendiri: pertanyaan "apa yang terjadi saat CPI bulan X"
        # sering tanpa kata proyeksi, dan bisa tanpa aset.
        for _pola, _ind in _INDIKATOR_KEJUTAN:
            if re.search(_pola, (text or "").lower()):
                peta = data_rilis(text, _ind, simbol_chat, jenis_chat or "crypto")
                brief = (brief + chr(10) * 2 if brief else "") + peta
                print(f"[proses] chat: peta rilis {_ind} {len(peta)} karakter",
                      file=sys.stderr)
                break
        # RISET TELEGRAM BERDIRI SENDIRI. Sebelumnya blok ini berada di dalam
        # "elif simbol_chat", sehingga "carikan info dari telegram saya" — yang tidak
        # menyebut aset apa pun — tidak pernah membacanya. Fiturnya diam-diam tidak
        # melakukan apa-apa untuk bentuk pertanyaan yang paling wajar.
        if minta_telegram(text):
            tg = data_telegram()
            if tg:
                # Disaring model MURAH tanpa tool lebih dulu. Kalau gagal, mentahnya
                # tetap dipakai — bahan berlebih masih jauh lebih baik daripada tidak
                # ada bahan sama sekali.
                ringkas_tg = saring_telegram(tg)
                bahan = ringkas_tg or tg
                brief = (brief + chr(10) * 2 if brief else "") + bahan
                # Data untuk MEMERIKSA klaimnya, diambil kode. Tanpa ini pemeriksa
                # diminta memverifikasi tanpa alat apa pun — jalur chat tidak punya
                # shell, dan memberinya shell justru yang dihindari rancangan ini.
                verif = data_verifikasi(bahan)
                if verif:
                    brief += chr(10) * 2 + verif
                print(f"[proses] chat: bahan Telegram {len(bahan)} karakter"
                      f"{f' + data verifikasi {len(verif)} karakter' if verif else ''}",
                      file=sys.stderr)

        # Pesan tunggu hanya untuk yang memang lama. Untuk RINGAN, balasannya datang lebih
        # cepat daripada pesan tunggunya sendiri.
        if jatah > 120:
            send_message(token, chat_id, "💬 Sebentar ya, aku cek datanya dulu...")
        # Kalau data sudah di brief, chat tidak butuh Bash sama sekali — cukup web.
        # Kalau pengumpulan gagal, BOLEH jatuh ke mode longgar (web + shell), tapi itu
        # dicatat supaya ketahuan seberapa sering pengaman ini terpaksa dilonggarkan.
        if brief:
            tools_chat = TOOLS_WEB          # data sudah ada, shell tidak diperlukan
        elif simbol_chat:
            # Aset terdeteksi tapi pengumpulannya gagal — model perlu shell sebagai
            # cadangan. Dicatat supaya ketahuan seberapa sering pengaman terpaksa dilepas.
            tools_chat = TOOLS_LONGGAR
            print("[proses] chat: mode tool LONGGAR (web + shell) karena pengumpulan data "
                  "gagal", file=sys.stderr)
        elif topik_ai(text.strip().lower()):
            # Pertanyaan industri AI memang butuh menjalankan ainews.py.
            tools_chat = TOOLS_LONGGAR
        elif obrolan_murni(text):
            # Obrolan murni: tidak menyentuh MCP sama sekali. Tanpa --mcp-config, keempat
            # server tidak dinyalakan dan tidak ditunggu — dan workflow melewati
            # pemasangannya (~45 detik diukur dari run produksi).
            tools_chat = TOOLS_SOSIAL
            print("[proses] chat: obrolan murni — MCP dilewati", file=sys.stderr)
        else:
            # Sapaan & pertanyaan konseptual: tidak ada aset, tidak ada script yang perlu
            # dijalankan. Tanpa shell, halaman web yang dibaca tidak bisa berbuat apa-apa.
            tools_chat = TOOLS_WEB
        _nama_tool = {TOOLS_WEB: "WEB", TOOLS_LONGGAR: "LONGGAR",
                      TOOLS_SOSIAL: "SOSIAL (tanpa MCP)"}
        print(f"[proses] chat: tool = {_nama_tool.get(tools_chat, 'LAIN')}",
              file=sys.stderr)
        output, err = run_claude(build_chat_prompt(text, chat_id, brief, balas),
                                 min(timeout, jatah), max_turns=putaran, model=model_chat,
                                 tools_override=tools_chat)

    # Catat hasil ke log CI (stderr). Isi balasan tidak dicetak penuh — hanya status &
    # potongan error — supaya log tetap informatif tanpa membanjiri / membocorkan.
    # Status dicetak SETELAH pengiriman dan berdasarkan hasilnya. (Dulu dicetak lebih
    # dulu, sehingga kegagalan kirim — mis. TELEGRAM_BOT_TOKEN kedaluwarsa/di-revoke —
    # tetap tampak "OK" di log dan penyebabnya jadi tersamar.)
    # jawaban_nyata memisahkan "user menerima analisa" dari "user menerima kabar
    # kegagalan". Keduanya sama-sama TERKIRIM, jadi keberhasilan kirim tidak bisa
    # dipakai sebagai buktinya — dan skrip ini keluar 0 di kedua kasus.
    jawaban_nyata = True
    if err:
        print(f"[proses] analisa GAGAL: {err[:400]}", file=sys.stderr)
        body = f"❌ {err}"
        jawaban_nyata = False
    elif not output:
        print("[proses] output kosong dari Claude", file=sys.stderr)
        body = "❌ Selesai tapi output kosong. Coba lagi."
        jawaban_nyata = False
    else:
        body = output
    if not jawaban_nyata:
        tandai_gagal(err or "output kosong")

    # Stempel waktu hanya untuk balasan berisi data. Menempelkannya pada pesan error
    # membuat kegagalan terlihat seolah "data per jam sekian" — membingungkan.
    # Kesegaran diperiksa pada teks ASLI — SEBELUM stempel waktu ditambahkan.
    # pastikan_bertanggal() menyisipkan tanggal buatan kita sendiri, dan kalau auditnya
    # berjalan sesudah itu, ia selalu melihat tanggal dan memvonis OK. Vonis BURUK
    # ("angka tanpa satu pun tanggal") jadi mustahil menyala — padahal justru itu yang
    # menandai jawaban dari ingatan. Terbukti: teks yang sama divonis BURUK sebelum
    # distempel dan OK sesudahnya.
    kesegaran = audit_kesegaran(body, brief)
    if not body.startswith("❌"):
        body = betulkan_arah_batal(betulkan_jam_wib(buang_istilah_dalam(
            buang_pembuka_meta(body))))
        body = pastikan_bertanggal(body)

    # Audit lain dijalankan SEBELUM pengiriman supaya vonisnya bisa ikut ke user.
    jejak = audit_angka(brief, body)
    asal = audit_sumber(brief)
    imbalan = audit_imbalan(body, brief)
    outlook = audit_outlook(brief, body, kind)
    keyakinan = audit_keyakinan(brief, body)
    if not body.startswith("❌"):
        # Aturan user ditegakkan KODE, bukan diharapkan. Pelanggaran yang punya
        # penggantinya dibetulkan langsung tanpa memanggil model; yang tidak punya
        # dilaporkan ke user supaya ia tahu masukannya belum terpakai, bukan mengira
        # sudah dipatuhi.
        langgar = audit_masukan(body)
        if langgar:
            body, langgar = perbaiki_masukan(body, langgar)
        body, _koreksi_naratif = audit_skor_naratif(body, brief)
        body, _koreksi_dev = audit_invalidasi_developer(body, brief)
        hitung = audit_hitung(body, imbalan)
        if hitung:
            print(f"[audit] SALAH HITUNG: {hitung}", file=sys.stderr)
            # Dibetulkan DULU, bukan cuma ditempeli peringatan. Peringatan hanya dipakai
            # kalau perbaikannya sendiri tidak lolos hitung ulang.
            body, hitung = perbaiki_hitung(body, hitung, imbalan=imbalan)
            if not hitung:
                imbalan = audit_imbalan(body, brief)      # levelnya mungkin ikut berubah
        catatan = peringatan_audit(jejak, asal, kesegaran, imbalan, outlook, keyakinan,
                                   hitung)
        if langgar:
            sisa = " · ".join(x["aturan"][:60] for x in langgar[:2])
            body = sisipkan_peringatan(
                body, "⚠️ Masukanmu belum sepenuhnya kuikuti di jawaban ini: "
                + sisa)
            print(f"[masukan] {len(langgar)} aturan TIDAK terpenuhi, user diberi tahu",
                  file=sys.stderr)
        if catatan:
            body = sisipkan_peringatan(body, catatan)
            print(f"[audit] peringatan DIKIRIM ke user: {catatan[:70]}", file=sys.stderr)
        # Kaki sumber disusun KODE dari brief, bukan diminta ke model: model tidak tahu
        # script mana yang benar-benar berhasil, dan atribusi yang keliru lebih buruk
        # daripada tidak ada atribusi.
        # ASET YANG DIBAHAS, DI PALING ATAS. Ditempel kode supaya tidak bisa terlewat:
        # saat "short term" dibaca sebagai koin SHORT, jawabannya tidak pernah menyebut
        # koin apa pun dan satu-satunya petunjuk cuma tautan di kaki sumber.
        judul = judul_aset(simbol or simbol_chat, text, chat_id, asal=asal_aset)
        if judul:
            body = judul + "\n\n" + body.lstrip()
            print(f"[aset] judul disisipkan: {judul[:60]}", file=sys.stderr)
        kaki = jejak_sumber(brief, simbol or simbol_chat, jenis or jenis_chat)
        if kaki:
            body = sisipkan_peringatan(body, kaki)
            print(f"[audit] kaki sumber DIKIRIM ke user ({len(kaki)} karakter)",
                  file=sys.stderr)

    aset_rapor = (simbol if kind == "analisa" else simbol_chat) if jawaban_nyata else None
    jenis_rapor = jenis if kind == "analisa" else jenis_chat
    slot = gambar_di_latar(kind, text, body, aset_rapor, jenis_rapor) if jawaban_nyata else []
    kirim_gambar(token, chat_id, slot, CHART_TUNGGU, True)
    if send_message(token, chat_id, body):
        print(f"[proses] balasan {len(body)} karakter TERKIRIM ke Telegram", file=sys.stderr)
        # Vonis lengkap tetap dicetak utuh ke log, bukan hanya yang terparah.
        print(f"[audit] {kesegaran}", file=sys.stderr)
        # KEGAGALAN BUKAN GILIRAN PERCAKAPAN. Menyimpannya membuat giliran
        # berikutnya mewarisi "❌ Claude gagal (exit 1)" sebagai balasan saya
        # sendiri — konteks yang menyesatkan sekaligus memboroskan token, dan
        # angka_kunci kosong memutus rantai evaluasi_diri. Terjadi nyata pada
        # run 33767039819: "jadi kesimpulannya apa?" tersimpan berpasangan
        # dengan pesan errornya.
        if jawaban_nyata:
            simpan_riwayat(chat_id, text, body)
            belajar_dari(token, chat_id, text, body, sumber="teks")
        # Catat PANGGILAN (bias + level) supaya bisa dinilai belakangan. Diekstraksi oleh
        # kode dari teks balasan, jadi tidak bisa dilewatkan dan tidak menambah biaya
        # giliran. DIBUNGKUS try/except: pencatatan rapor tidak boleh menggagalkan apa pun —
        # balasannya sendiri sudah terkirim di baris atas.
        try:
            if aset_rapor:
                _pastikan_path(BASE_DIR)
                from rapor import catat as catat_rapor
                harga_g = next((s["hasil"]["harga"] for s in slot if s["hasil"]
                                and s["hasil"]["simbol"] == aset_rapor), None)
                rid = catat_rapor(body, aset_rapor, jenis_rapor, kind, harga_g)
                if rid:
                    print(f"[rapor] panggilan dicatat: {rid}", file=sys.stderr)
                elif kind == "analisa":
                    print("[rapor] TIDAK dicatat: bias, harga, atau level tidak terbaca",
                          file=sys.stderr)
        except Exception as e:
            print(f"[rapor] gagal mencatat ({type(e).__name__}) — diabaikan", file=sys.stderr)
        kirim_gambar(token, chat_id, slot, CHART_SUSULAN, False)
        if jejak:
            print(f"[audit] {jejak}", file=sys.stderr)
        if asal:
            print(f"[audit] {asal}", file=sys.stderr)
    else:
        print(f"[proses] GAGAL KIRIM ke Telegram ({len(body)} karakter hilang). "
              "Penyebab tersering: TELEGRAM_BOT_TOKEN salah/kedaluwarsa/sudah di-revoke.",
              file=sys.stderr)


_TGL_RE = re.compile(
    r"\b\d{1,2}\s+(" + "|".join(_BULAN_ID) + r")\s+\d{4}\b|"   # 17 Juli 2026
    r"\b(" + "|".join(_BULAN_ID) + r")\s+\d{4}\b|"             # Juli 2026
    r"\b\d{4}-\d{2}-\d{2}\b",                                  # 2026-07-17
    re.IGNORECASE)


# "22 Des", "5 Okt": tanggal tanpa tahun. Dipakai audit kesegaran saja — stempel waktu di
# pastikan_bertanggal() tetap menuntut tanggal lengkap.
_TGL_PENDEK_RE = re.compile(r"\b\d{1,2}\s+(?:" + "|".join(_BULAN_ID) + r")\b", re.I)


_RE_HARGA_DATA = re.compile(r'"harga_(?:usd|terakhir)"\s*:\s*([0-9]+(?:\.[0-9]+)?)')


def _harga_data(brief, body):
    """Harga aset dari data mentah, untuk jawaban yang tidak menulis harganya. Harus sepadan
    dengan level rencananya: data mentah juga memuat harga aset pembanding."""
    import rapor
    p = rapor.urai_panggilan(body or "", 1.0)
    acuan = p and (p["level_invalid"] or p["level_target"][0])
    for m in _RE_HARGA_DATA.finditer(brief or "") if acuan else ():
        if 0.5 <= float(m.group(1)) / acuan <= 2:
            return float(m.group(1))
    return None


def audit_imbalan(body, brief=""):
    """Hitung rasio imbalan:risiko dari level yang BARU SAJA ditulis. None kalau tak lengkap.

    analisa.md sudah lama mewajibkan R:R minimal 1:2, dan seluruh 10 panggilan pertama yang
    tercatat melanggarnya — median 0,33. Itu bukan alasan menambah kalimat baru ke prompt:
    aturannya sudah ada dan tetap dilewati. Sesuai prinsip proyek ini, yang bergantung pada
    KEPATUHAN model harus dipindah ke kode.

    Dihitung dari teks balasan, memakai pengurai yang sama dengan rapor.py, supaya angka
    yang diperiksa persis angka yang nanti dinilai.
    """
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        import rapor
        import statistik
        p = rapor.urai_panggilan(body or "", _harga_data(brief, body))
        if not p:
            return None
        rr = rapor.imbalan_rencana(p, body)
        if not rr:
            return None
        rr["rasio_sah"] = _rasio_sah(rapor.urai_entry(body), p)
        # Vonisnya diputuskan DI SINI, bersama datanya. peringatan_audit tetap fungsi murni
        # yang hanya memilih kalimat, tanpa perlu mengimpor apa pun.
        rr["di_bawah_ambang"] = rr["rasio_imbalan_risiko"] < statistik.RASIO_MINIMUM
        rr["perlu_benar_persen"] = statistik.perlu_benar_persen(rr["rasio_imbalan_risiko"])
        return rr
    except Exception as e:
        print(f"[audit] imbalan dilewati ({type(e).__name__})", file=sys.stderr)
        return None


def _rasio_sah(entry, p):
    """Semua rasio yang SAH ditulis model untuk level yang sama.

    Balasan boleh menulis rasio ke target pertama, terakhir, atau rata-rata; dari tahap
    pertama, dari rata-rata entry, atau dari harga kini. Hanya angka yang tidak cocok dengan
    satu pun dari semua itu yang boleh disebut salah hitung.
    """
    inv, tg = p.get("level_invalid"), p.get("level_target") or []
    dasar = [p.get("harga_saat_panggilan")]
    if entry:
        dasar += [entry["rata"], entry["tahap"][0]]
    if not inv or not tg:
        return []
    tujuan = list(tg) + [sum(tg) / len(tg)]
    return sorted({round((t - d) / (d - inv), 2)
                   for d in dasar if d and d > inv for t in tujuan if t > d})


def _rasio_meleset(ditulis, imbalan):
    """True bila rasio yang ditulis tidak cocok dengan satu pun cara hitung yang sah."""
    nyata = imbalan.get("rasio_imbalan_risiko")
    if not ditulis or not nyata:
        return False
    return all(abs(ditulis - r) > max(0.3, r * 0.25)
               for r in [nyata] + list(imbalan.get("rasio_sah") or []))


def audit_outlook(brief, body, kind=None):
    """Apakah jawaban memuat OUTLOOK, padahal briefnya membawa data proyeksi?

    proyeksi.py jalan di SETIAP analisa dan menghasilkan sebaran p10-p90 ke depan. Sebelum
    ini format outputnya tidak pernah menyebutnya sama sekali, jadi data itu dikumpulkan,
    dibayar tokennya, lalu dibuang — dan kesimpulannya berhenti pada "Target $x" tanpa satu
    pun angka peluang.

    Blok yang dilewatkan tidak bisa dibedakan dari analisa yang memang tidak punya datanya,
    kecuali kalau keduanya diperiksa bersama. Return None kalau tidak ada yang perlu
    dikatakan; "HILANG" kalau datanya ada tapi bloknya tidak.
    """
    if not brief or not body:
        return None
    # Penandanya "proyeksi.py" saja, BUKAN judul lengkap: jalur analisa menulis
    # "PROYEKSI (proyeksi.py)" sedangkan jalur chat menulis
    # "PROYEKSI (proyeksi.py, horizon 60 hari)". Mencocokkan judul penuh berarti separuh
    # jalur tidak pernah terperiksa.
    if "proyeksi.py" not in brief:
        return None                      # tidak ada datanya, jadi tidak ada yang dilewatkan
    # Nama bloknya berubah saat keluaran proyeksi beralih dari persentil ke peluang.
    # Kalau penanda ini tidak ikut diubah, auditnya berhenti memeriksa apa pun dan
    # OUTLOOK yang hilang tidak akan pernah ketahuan.
    if "peluang_historis" not in brief:
        return None                      # scriptnya jalan tapi gagal mengisi
    # MODE NGOBROL. Proyeksi 60 hari ikut di SETIAP brief koin, jadi jawaban yang tidak
    # menanyakan masa depan ("penyebab btc tiba-tiba naik pagi ini") selalu divonis
    # "tidak dipakai" — dan jawaban prediksi pun kena karena tidak memakai judul OUTLOOK
    # milik format analisa. Terjadi di >= 8 dari 25 run terakhir (15 Okt 2026). Di mode
    # ngobrol, audit hanya berlaku bila proyeksi memang DIMINTA (judul berhorizon).
    if kind == "chat" and "### PROYEKSI (proyeksi.py, horizon" not in brief:
        return None
    if "OUTLOOK" in body or re.search(r"kisaran|rentang|jendela|peluang", body, re.I):
        return None
    return "HILANG"


_RE_KELENGKAPAN = re.compile(r"(\d+) dari (\d+) sumber berisi data")

# Di bawah kelengkapan ini, skor tinggi tidak lagi punya dasar yang cukup.
KELENGKAPAN_TIPIS = 70
SKOR_TINGGI = 60


def audit_keyakinan(brief, body):
    """Apakah skornya tinggi padahal datanya tipis? Return dict, atau None.

    Diambil dari agency-agents (msitarzewski), aturan #6: keyakinan harus dinyatakan
    BESERTA mutu bukti di belakangnya. Enam dari delapan aturannya sudah ada di seed sini;
    yang ini belum, dan celahnya nyata — arsitektur SKOR punya bobot dan veto, tapi tidak
    satu pun yang mengaitkannya dengan berapa banyak data yang benar-benar tiba.
    """
    if not brief or not body:
        return None
    m = _RE_KELENGKAPAN.search(brief)
    if not m:
        return None
    berhasil, total = int(m.group(1)), int(m.group(2))
    if not total:
        return None
    persen = round(berhasil / total * 100)
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        import rapor
        p = rapor.urai_panggilan(body, 1.0)      # hanya skornya yang dipakai
        skor = (p or {}).get("skor")
    except Exception:
        return None
    if skor is None or persen >= KELENGKAPAN_TIPIS or skor < SKOR_TINGGI:
        return None
    return {"skor": skor, "berhasil": berhasil, "total": total, "persen": persen}


# Klaim persentase yang menyebut KEDUA angkanya sekaligus — satu-satunya bentuk yang bisa
# diperiksa ulang tanpa menebak maksudnya. "naik 12%" saja tidak bisa diaudit; "dari 214 ke
# 232 (naik 12%)" bisa, dan salahnya langsung terlihat: 232/214 itu +8,4%.
# Kata skala ikut ditangkap: tanpa ini "dari $16,9 miliar ke $18,4 miliar, naik 25%"
# tidak pernah diperiksa sama sekali — lolos karena tak terbaca, bukan karena benar.
# Huruf tunggal (M/B/K) sengaja TIDAK dipakai: terlalu ambigu untuk dijadikan tuduhan.
_SKALA = {"ribu": 1e3, "rb": 1e3, "thousand": 1e3,
          "juta": 1e6, "jt": 1e6, "million": 1e6,
          "miliar": 1e9, "milyar": 1e9, "billion": 1e9,
          "triliun": 1e12, "trillion": 1e12}
_RE_DARI_KE = re.compile(
    r"(?:dari|from)\s*[$]?\s*(\d[\d.,]*)"
    r"(?:\s*(ribu|rb|juta|jt|miliar|milyar|triliun|thousand|million|billion|trillion)\b)?"
    r"\s*(?:ke|->|→|to|sampai|menjadi|jadi)\s*[$]?\s*(\d[\d.,]*)"
    r"(?:\s*(ribu|rb|juta|jt|miliar|milyar|triliun|thousand|million|billion|trillion)\b)?"
    r"[^\n]{0,40}?([+-]?\d{1,3}(?:[.,]\d+)?)\s*%", re.I)
# Rasio yang DITULIS: "R:R 1:2", "imbalan:risiko 2,1", "RR 1.8".
_RE_RR_DITULIS = re.compile(
    r"(?:r\s*:\s*r|rr|imbalan\s*:\s*risiko|risk\s*[/:]\s*reward)"
    r"[^\d\n]{0,12}(?:1\s*:\s*)?(\d+(?:[.,]\d+)?)", re.I)
TOLERANSI_PERSEN = 1.0        # poin persen; di bawah ini pembulatan wajar


# Label baris skor naratif persis seperti yang diminta blok naratif-mentor.
_LABEL_SKOR_NARATIF = (
    ("katalis", r"Kekuatan katalis"), ("tokenomics", r"Tokenomics"),
    ("tam", r"Ukuran pasar"), ("tim_vc", r"Tim\s*&\s*VC"), ("likuiditas", r"Likuiditas"),
    ("timing", r"Timing siklus"), ("revenue", r"Revenue"))
# Keterangan dalam kurung di antara label dan angkanya BOLEH ada. Balasan di run 35185856360
# dan 35186837828 menulis "Skor tertimbang (dari 90% bobot yang tersedia, ...): 2,89", dan
# regex lama yang menuntut angka tepat sesudah label tidak pernah membacanya sama sekali.
_RE_SKOR_TERTIMBANG = re.compile(
    r"(Skor tertimbang\s*(?:\([^)\n]*\))?\s*:?\s*)(\d+(?:[.,]\d+)?)", re.I)
_TERUKUR_KODE = ("tokenomics", "likuiditas", "revenue")
# Penanda kriteria yang SENGAJA tidak dinilai. Harus ditulis eksplisit: label yang tidak
# muncul sama sekali tetap dianggap baris tak lengkap, dan baris itu dibiarkan.
_PENANDA_TAK_DINILAI = (r"(N\s*/\s*A|n\.a\.|tidak tersedia|tidak bisa dinilai|tak bisa dinilai|"
                        r"belum bisa dinilai|tidak dinilai|—|–|-(?!\d)|\?)")


def audit_skor_naratif(body, brief=None):
    """Periksa ulang baris skor naratif di balasan. Return (body_baru, catatan).

    Yang ditegakkan KODE, bukan diharapkan:
      1. Tiga kriteria yang diukur naratif.py (tokenomics, likuiditas, revenue) harus sama
         dengan hasil ukurnya. Menaikkannya adalah cara paling sunyi membuat koin favorit
         lolos ambang "layak dikejar". Kriteria terukur yang ditulis "N/A" diisi angka
         ukurnya; kriteria yang kode TIDAK bisa ukur tapi diberi angka diganti "N/A".
      2. Skor tertimbang dihitung ulang. Rata-rata tertimbang tujuh bilangan adalah hitungan
         yang model kerjakan di kepala dan sering meleset satu-dua persepuluh — cukup untuk
         memindahkan koin dari WATCHLIST ke LAYAK DIKEJAR.
      3. Kalau ada kriteria "N/A", skornya dihitung dari bobot yang terisi, dan CAKUPANNYA
         wajib tertulis.

    Versi sebelumnya berhenti total begitu satu kriteria bertulis "N/A". Revenue sering tidak
    tersedia, jadi di run 35185856360 dan 35186837828 tokenomics dan likuiditas sama sekali
    tidak diperiksa — angkanya kebetulan benar, tapi tidak ada yang menjaminnya.

    Label yang TIDAK DITULIS sama sekali tetap tidak ditebak: baris seperti itu dibiarkan,
    karena menebak angka yang hilang lebih buruk daripada tidak memeriksa.
    """
    if not body or "Kekuatan katalis" not in body:
        return body, []
    _pastikan_path(BASE_DIR)          # jalur panas: dipanggil untuk setiap balasan
    try:
        import naratif as nr
    except Exception:
        return body, []
    # Hanya di BARIS skor (yang memuat "Kekuatan katalis"), bukan di seluruh balasan: kalimat
    # biasa seperti "revenue 5 tahun terakhir" di paragraf lain akan terbaca sebagai skor.
    awal_baris = body.find("Kekuatan katalis")
    awal_baris = body.rfind(NL, 0, awal_baris) + 1
    akhir_baris = body.find(NL, awal_baris)
    akhir_baris = len(body) if akhir_baris < 0 else akhir_baris
    baris_skor = body[awal_baris:akhir_baris]
    skor, posisi = {}, {}
    for kunci, label in _LABEL_SKOR_NARATIF:
        m = re.search(label + r"\s*:?\s*([1-5])(?:\s*/\s*5)?\b", baris_skor, re.I)
        if not m:
            m = re.search(label + r"\s*:?\s*" + _PENANDA_TAK_DINILAI, baris_skor, re.I)
            if not m:
                return body, []
            skor[kunci] = None
        else:
            skor[kunci] = int(m.group(1))
        posisi[kunci] = (awal_baris + m.start(1), awal_baris + m.end(1))
    catatan = []
    diukur, tak_terukur = {}, set()
    data = _data_naratif_dari_brief(brief)
    for k in _TERUKUR_KODE:
        kriteria = ((data or {}).get("kriteria") or {}).get(k)
        if not isinstance(kriteria, dict) or "skor" not in kriteria:
            continue                  # tidak ada di brief (mis. CoinGecko gagal): jangan disentuh
        if kriteria["skor"] is None:
            tak_terukur.add(k)
        else:
            diukur[k] = kriteria["skor"]
    baru = body
    # Diganti dari belakang supaya posisi karakter yang lebih awal tetap sah.
    for kunci in sorted(set(diukur) | tak_terukur, key=lambda k: -posisi[k][0]):
        a, z = posisi[kunci]
        if kunci in diukur and skor[kunci] != diukur[kunci]:
            ditulis = "N/A" if skor[kunci] is None else skor[kunci]
            catatan.append(f"{kunci} ditulis {ditulis}, diukur kode {diukur[kunci]}")
            baru = baru[:a] + str(diukur[kunci]) + baru[z:]
            skor[kunci] = diukur[kunci]
        elif kunci in tak_terukur and skor[kunci] is not None:
            catatan.append(f"{kunci} ditulis {skor[kunci]}, kode tidak bisa mengukurnya")
            baru = baru[:a] + "N/A" + baru[z:]
            skor[kunci] = None
    lengkap = all(s is not None for s in skor.values())
    if lengkap:
        benar, cakupan = nr.skor_tertimbang(skor), 100
    else:
        benar, cakupan = nr.skor_tertimbang_sebagian(skor)
    m = _RE_SKOR_TERTIMBANG.search(baru)
    if benar is not None and m:
        ditulis = float(m.group(2).replace(",", "."))
        teks_benar = f"{benar:.2f}".replace(".", ",")
        if abs(ditulis - benar) > 0.005:
            catatan.append(f"skor tertimbang ditulis {m.group(2)}, dihitung {teks_benar}")
            baru = baru[:m.start(2)] + teks_benar + baru[m.end(2):]
            m = _RE_SKOR_TERTIMBANG.search(baru)
        if not lengkap:
            awal_kalimat = baru.rfind(NL, 0, m.start()) + 1
            akhir_kalimat = baru.find(NL, m.end())
            akhir_kalimat = len(baru) if akhir_kalimat < 0 else akhir_kalimat
            kalimat = baru[awal_kalimat:akhir_kalimat].lower()
            if "%" not in kalimat and "bobot" not in kalimat:
                sisipan = f" (dari {cakupan}% bobot; kriteria N/A tidak dihitung)"
                baru = baru[:m.end(2)] + sisipan + baru[m.end(2):]
                catatan.append(f"cakupan {cakupan}% bobot tidak disebut")
                m = _RE_SKOR_TERTIMBANG.search(baru)
        v = nr.vonis(benar)
        salah = [x for x in ("LAYAK DIKEJAR", "WATCHLIST", "HINDARI") if x != v]
        ekor = baru[m.start(2):m.start(2) + 120]
        # 'WATCHLIST, bukan "layak dikejar"' BENAR: kata yang dinegasikan bukan vonisnya.
        # Run 51014736062 mengubahnya jadi 'WATCHLIST, bukan "WATCHLIST"'.
        kena = [(k.start(), x) for x in salah for k in re.finditer(x, ekor.upper())
                if not re.search(r"(?:BUKAN|BELUM|TIDAK)\W{0,4}$", ekor.upper()[:k.start()])]
        if kena and v not in ekor.upper()[:min(kena)[0]]:
            posisi_x, x = min(kena)
            i = m.start(2) + posisi_x
            baru = baru[:i] + v + baru[i + len(x):]
            catatan.append(f"vonis ditulis {x}, seharusnya {v}")
    if catatan:
        print(f"[naratif] skor DIBETULKAN kode: {'; '.join(catatan)}", file=sys.stderr)
    return baru, catatan


# Kalimat yang menyimpulkan invalidasi developer TIDAK terpicu. Dicari hanya bila datanya
# berstatus TANDA AWAL — di luar itu kalimat seperti ini memang benar.
_RE_INVALIDASI_DISANGKAL = re.compile(
    r"invalidasi[^.\n]{0,90}?\b(belum|tidak|bukan)\s+(kena|terkena|terpicu|berlaku|tersentuh|aktif)"
    r"|\b(belum|tidak)\s+(kena|terkena|terpicu)[^.\n]{0,60}?invalidasi", re.I)
_RE_KONTEKS_DEV = re.compile(r"developer|commit|\bdev\b", re.I)
# "Belum kena invalidasi penuh" BENAR selama tanda awalnya diakui di baris yang sama —
# tanda awal memang bukan vonis. Run 35289835742 menulis persis itu dengan status, angka,
# dan persen lengkap, lalu tetap ditempeli "TIDAK sesuai data". Pengakuan yang dinegasikan
# ("tidak ada tanda awal", "tidak melemah") tidak dihitung.
_RE_TANDA_DIAKUI = re.compile(
    r"(?<!tidak ada )(?<!bukan )tanda awal|(?<!tidak )(?<!belum )(?<!bukan )melemah", re.I)


def _penyangkalan_invalidasi(body):
    """True kalau ada kalimat 'invalidasi belum/tidak kena' yang BARISNYA tidak mengakui
    tanda awal pelemahan developer."""
    for m in _RE_INVALIDASI_DISANGKAL.finditer(body):
        awal = body.rfind(NL, 0, m.start()) + 1
        akhir = body.find(NL, m.end())
        baris = body[awal:len(body) if akhir < 0 else akhir]
        if not _RE_TANDA_DIAKUI.search(baris):
            return True
    return False


def _data_naratif_dari_brief(brief):
    if not brief or PENANDA_NARATIF not in brief:
        return None
    try:
        return json.loads(brief.split(PENANDA_NARATIF, 1)[1].split(NL, 2)[1])
    except (IndexError, ValueError, TypeError):
        return None


def audit_invalidasi_developer(body, brief=None):
    """Tegakkan status invalidasi developer yang DIHITUNG KODE. Return (body_baru, catatan).

    Run 35186837828: data berstatus melemah (151 -> 79 commit/minggu, -48%), balasannya
    menulis "developer masih aktif ... jadi invalidasi 'developer pergi' belum kena" tanpa
    menyebut trennya — di bagian bukti kontra. Instruksi prompt sudah dua kali diperbaiki
    untuk urusan developer dan dua kali meleset ke arah berbeda, jadi yang ini ditegakkan kode.

    Kalimat balasan TIDAK ditulis ulang: menebak penggantinya lebih berbahaya daripada
    menambahkan koreksi yang jelas. Koreksi ditambahkan saat statusnya TANDA AWAL dan
    (a) balasan menyangkal invalidasinya, atau (b) tidak menyebut "melemah" di dekat
    pembahasan developer.
    """
    data = _data_naratif_dari_brief(brief)
    status = (data or {}).get("invalidasi_developer") or {}
    if not body or not str(status.get("status", "")).startswith("TANDA AWAL"):
        return body, []
    disangkal = _penyangkalan_invalidasi(body)
    menyebut_tren = any("melemah" in body[max(0, m.start() - 150):m.end() + 150].lower()
                        for m in _RE_KONTEKS_DEV.finditer(body))
    if not disangkal and menyebut_tren:
        return body, []
    ubah = status.get("perubahan_persen")
    teks_ubah = f", {ubah:+d}%".replace("-", "−") if isinstance(ubah, int) else ""
    koreksi = (f"⚠️ Koreksi kode — aktivitas developer: TANDA AWAL invalidasi ke-3 "
               f"(\"developer pergi\"). Commit per minggu {status.get('commit_per_minggu')}"
               f"{teks_ubah}, rata-rata 4 minggu terakhir vs 12 minggu sebelumnya. "
               f"Ambang \"melemah\" milik alat ini, bukan dari mentor — ini tanda awal, "
               f"bukan vonis.")
    if disangkal:
        koreksi += " Kalimat di atas yang menyebut invalidasi ini belum/tidak kena TIDAK sesuai data."
    i = body.find("🔗 Sumber")
    baru = (body[:i].rstrip() + NL + NL + koreksi + NL + NL + body[i:]) if i >= 0 \
        else (body.rstrip() + NL + NL + koreksi)
    catatan = ["invalidasi developer disangkal" if disangkal else "tren developer tidak disebut"]
    print(f"[naratif] invalidasi developer DIKOREKSI kode: {catatan[0]}", file=sys.stderr)
    return baru, catatan


def belajar_dari(token, chat_id, teks, body, sumber="teks"):
    """Pelajari masukan user, lalu KATAKAN apa yang dipelajari.

    Dijalankan SESUDAH balasan terkirim: mengekstrak aturan tidak boleh menunda jawaban
    yang user tunggu, dan kalau ekstraksinya gagal pun jawabannya sudah sampai.

    Konfirmasinya bukan basa-basi. Aturan yang salah tangkap akan ikut ke SETIAP prompt
    sesudahnya, jadi user harus bisa melihat dan mencabutnya — diam-diam menyimpan hasil
    tafsir sendiri atas ucapannya justru lebih buruk daripada tidak belajar sama sekali.

    Untuk gambar dan PDF, isinya hanya ada di balasan agent (gambar tidak bisa dibaca
    kode, dan teks PDF sudah dirangkum di jawabannya). Jadi jawaban itu ikut jadi bahan.
    """
    if not minta_belajar(teks):
        return []
    tambahan = body if sumber in ("gambar", "pdf") else None
    try:
        aturan = pelajari_masukan(teks, sumber=sumber, tambahan=tambahan)
    except Exception as e:
        print(f"[masukan] belajar gagal ({type(e).__name__}) — diabaikan", file=sys.stderr)
        return []
    if not aturan:
        return []
    baris = ["📝 Oke, aku catat ini dan akan kupakai seterusnya:"]
    for a in aturan:
        b = f"• {a['aturan']}"
        if a.get("jangan") and a.get("pakai"):
            b += f" (aku akan menulis \"{a['pakai']}\", bukan \"{a['jangan']}\")"
        baris.append(b)
    baris.append("")
    baris.append("Kalau ada yang salah kutangkap, bilang saja — nanti kucabut.")
    send_message(token, chat_id, "\n".join(baris))
    return aturan


def audit_masukan(body):
    """Aturan user yang DILANGGAR balasan ini. [] kalau bersih.

    Hanya aturan berbentuk "jangan tulis X" yang diperiksa — sisanya panduan yang
    kepatuhannya memang tidak bisa dibuktikan kode. Yang bisa diperiksa, diperiksa:
    menyimpan koreksi user lalu berharap model mengingatnya adalah persis kegagalan
    senyap yang proyek ini hindari di tempat lain.
    """
    m = _masukan()
    if not m or not body:
        return []
    temuan = []
    for aturan in m.paksaan():
        pola = aturan.get("jangan")
        if not pola:
            continue
        try:
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(pola) + r"(?![A-Za-z0-9])",
                         body, re.I):
                temuan.append(aturan)
        except re.error:
            continue
    return temuan


def perbaiki_masukan(body, temuan):
    """Betulkan pelanggaran dengan MENGGANTI teksnya. Return (body_baru, sisa).

    Tidak memanggil model. Aturan "tulis H4, bukan 4H" adalah penggantian literal, dan
    menyerahkannya ke model berarti membayar satu panggilan untuk pekerjaan yang pasti —
    sekaligus membuka peluang jawabannya ikut berubah di tempat lain.

    Aturan tanpa `pakai` TIDAK bisa dibetulkan sendiri (tidak ada gantinya). Itu tetap
    dikembalikan sebagai sisa, supaya user diberi tahu alih-alih dibiarkan mengira
    masukannya sudah dipatuhi.
    """
    if not body or not temuan:
        return body, temuan
    baru, sisa = body, []
    for aturan in temuan:
        pola, ganti = aturan.get("jangan"), aturan.get("pakai")
        if not ganti:
            sisa.append(aturan)
            continue
        try:
            # Penggantinya dipakai lewat lambda, BUKAN sebagai string template. re.sub
            # menafsirkan "\1" dan "\g<0>" di dalam pengganti sebagai rujukan grup —
            # diuji: pakai="\g<0>x" menghasilkan "RSIx", dan pakai="\1 indeks" melempar
            # error sehingga aturannya diam-diam tidak pernah berlaku. Nilai itu datang
            # dari ekstraksi model atas kalimat user, jadi isinya tidak bisa dipercaya
            # bebas dari karakter khusus.
            baru = re.sub(r"(?<![A-Za-z0-9])" + re.escape(pola) + r"(?![A-Za-z0-9])",
                          lambda _m, _g=ganti: _g, baru, flags=re.I)
        except re.error:
            sisa.append(aturan)
    # Penggantian tidak boleh merusak baris panggilan yang dinilai rapor.py — penjaga
    # yang sama dengan perbaikan salah hitung.
    if not _panggilan_selamat(body, baru):
        print("[masukan] perbaikan menghapus baris panggilan — balasan asli dipakai",
              file=sys.stderr)
        return body, temuan
    if baru != body:
        print(f"[masukan] {len(temuan) - len(sisa)} pelanggaran DIBETULKAN di kode",
              file=sys.stderr)
    return baru, sisa


_RE_ATURAN = re.compile(r"^ATURAN:\s*(.+)$", re.M)
_RE_JANGAN = re.compile(r"^JANGAN:\s*(.+)$", re.M)
_RE_PAKAI = re.compile(r"^PAKAI:\s*(.+)$", re.M)


def pelajari_masukan(teks, sumber="teks", tambahan=None):
    """Ubah masukan user jadi aturan yang tersimpan. Return daftar aturan yang disimpan.

    Ekstraksinya butuh model — mengubah kalimat bebas ("jangan 4H dong, harusnya H4")
    jadi aturan berbentuk tetap tidak bisa dilakukan regex tanpa menebak. Tapi yang
    MENYIMPAN dan yang MENEGAKKAN tetap kode, jadi kegagalan model paling buruk berarti
    aturannya tidak tersimpan — bukan tersimpan salah lalu diam-diam dipatuhi.
    """
    m = _masukan()
    if not m:
        return []
    bahan = (teks or "").strip()
    if tambahan:
        bahan += "\n\n[yang dibaca agent dari lampiran]\n" + tambahan[:1500]
    perintah = (
        "Kamu mengubah masukan user jadi ATURAN KERJA yang bisa dipakai lagi nanti.\n\n"
        "Keluarkan HANYA baris-baris berikut, tanpa kalimat lain:\n"
        "ATURAN: <satu kalimat perintah, maksimal 25 kata>\n"
        "JANGAN: <teks persis yang tidak boleh ditulis>   (opsional)\n"
        "PAKAI: <teks penggantinya>                        (opsional)\n\n"
        "Aturan sebanyak-banyaknya 3. JANGAN/PAKAI hanya diisi kalau masukannya memang "
        "soal penulisan yang bisa dicocokkan huruf per huruf (mis. '4H' -> 'H4'). "
        "Kalau masukannya soal sikap atau kedalaman analisa, isi ATURAN saja.\n"
        "Kalau ini BUKAN masukan tentang cara kerja (cuma pertanyaan biasa), "
        "jawab persis: TIDAK ADA\n\n"
        "--- masukan user ---\n" + bahan[:3000] + "\n--- selesai ---\n")
    keluar, err = run_claude(perintah, 90, 2, model=MODEL_GATHER, with_tools=False)
    if err or not keluar or "TIDAK ADA" in keluar[:40].upper():
        print(f"[masukan] tidak ada aturan yang diekstrak"
              + (f" ({err[:80]})" if err else ""), file=sys.stderr)
        return []
    aturan_list = _RE_ATURAN.findall(keluar)
    jangan_list = _RE_JANGAN.findall(keluar)
    pakai_list = _RE_PAKAI.findall(keluar)
    disimpan = []
    for i, a in enumerate(aturan_list[:3]):
        entri, err2 = m.tambah(a.strip(),
                               jangan_list[i].strip() if i < len(jangan_list) else None,
                               pakai_list[i].strip() if i < len(pakai_list) else None,
                               sumber=sumber, asal=teks)
        if entri:
            disimpan.append(entri)
            print(f"[masukan] disimpan #{entri['id']}: {entri['aturan'][:70]}"
                  + (f" ({err2})" if err2 else ""), file=sys.stderr)
        else:
            print(f"[masukan] TIDAK disimpan: {err2}", file=sys.stderr)
    return disimpan


def audit_hitung(body, imbalan=None):
    """Hitung ULANG klaim aritmetika di balasan. [] kalau semuanya cocok.

    Aturan proyek ini: yang bergantung pada kepatuhan model dipindah ke kode. Salah hitung
    adalah bentuk kesalahan yang paling mudah lolos justru karena angkanya terlihat
    otoritatif — pembaca tidak menghitung ulang "dari 214 ke 232 (naik 12%)", dan model
    pun tidak.

    Hanya klaim yang MENYEBUTKAN kedua angkanya yang diperiksa. Sisanya tidak bisa
    diverifikasi tanpa menebak maksudnya, dan menebak lalu menuduh salah jauh lebih buruk
    daripada diam.
    """
    temuan = []
    for m in _RE_DARI_KE.finditer(body or ""):
        a, sa, b_, sb, pct = m.groups()
        awal, akhir, klaim = _angka_id(a), _angka_id(b_), _angka_id(pct)
        if None in (awal, akhir, klaim) or not awal:
            continue
        # finditer memberi None untuk grup opsional yang tidak cocok (findall memberi "").
        awal *= _SKALA.get((sa or "").lower(), 1.0)
        akhir *= _SKALA.get((sb or "").lower(), 1.0)
        # Skala timpang ("dari 16,9 ke 18,4 miliar") bikin rasio mustahil. Kalau ragu,
        # DIAM — menuduh salah hitung padahal benar lebih merugikan daripada lewat.
        if bool(sa) != bool(sb) and not 0.01 <= akhir / awal <= 100:
            continue
        benar = (akhir - awal) / awal * 100
        if abs(abs(benar) - abs(klaim)) > TOLERANSI_PERSEN:
            temuan.append(f"dari {awal:g} ke {akhir:g} ditulis {klaim:g}%, "
                          f"sebenarnya {benar:+.1f}%")
        elif not _arah_cocok(m.group(0), klaim, benar):
            # Besarnya cocok, ARAHNYA tidak: "dari 232 ke 214, naik 8%". Dulu lolos total
            # karena yang dibandingkan cuma |angka| — padahal ini kesalahan yang lebih
            # besar daripada meleset satu-dua persen: kesimpulannya ikut terbalik.
            temuan.append(f"dari {awal:g} ke {akhir:g} arahnya SALAH: ditulis "
                          f"{'naik' if benar < 0 else 'turun'}, sebenarnya {benar:+.1f}%")
    if imbalan and imbalan.get("rasio_imbalan_risiko"):
        nyata = imbalan["rasio_imbalan_risiko"]
        m = _RE_RR_DITULIS.search(body or "")
        if m:
            ditulis = _angka_id(m.group(1))
            if _rasio_meleset(ditulis, imbalan):
                temuan.append(f"imbalan:risiko ditulis {ditulis:g}, "
                              f"dihitung dari levelnya {nyata:g}")
    return temuan


def _panggilan_selamat(asli, baru):
    """Apakah panggilan yang bisa dinilai masih ada setelah jawaban ditulis ulang.

    True kalau aslinya memang tidak punya panggilan (tidak ada yang bisa hilang), atau
    kalau yang baru masih terurai DENGAN bias yang sama. Membetulkan persentase tidak
    boleh mengubah AKUMULASI jadi HINDARI — kalau itu terjadi, yang ditulis ulang bukan
    angkanya melainkan kesimpulannya.
    """
    try:
        _pastikan_path(os.path.join(REPO_ROOT, "cloud"))
        import rapor
        lama = rapor.urai_panggilan(asli or "", 1.0)      # hanya biasnya yang dibandingkan
        if not lama:
            return True
        kini = rapor.urai_panggilan(baru or "", 1.0)
        return bool(kini) and kini.get("bias") == lama.get("bias")
    except Exception as e:
        print(f"[audit] pemeriksaan jejak panggilan dilewati ({type(e).__name__})",
              file=sys.stderr)
        return True


_KATA_TURUN = ("turun", "drop", "fell", "anjlok", "koreksi", "merosot", "-")
_KATA_NAIK = ("naik", "rose", "gain", "melonjak", "menguat", "reli", "+")


def _arah_cocok(potongan, klaim, benar):
    """Apakah ARAH yang ditulis sama dengan arah yang sebenarnya.

    Arah yang keliru bukan salah ketik: kalimat "dari $232 ke $214, naik 8%" salah bukan
    pada angkanya saja — kesimpulannya ikut. Menukar 8 jadi 7,8 di situ malah memperhalus
    kesalahan yang lebih besar, jadi kasus seperti itu diserahkan ke model.
    """
    low = potongan.lower()
    if klaim < 0 or any(k in low for k in _KATA_TURUN):
        arah = -1
    elif klaim > 0 or any(k in low for k in _KATA_NAIK):
        arah = 1
    else:
        return False
    return arah == (1 if benar >= 0 else -1)


def _tulis_id(x, desimal=1):
    return f"{x:.{desimal}f}".replace(".", ",")


def perbaiki_hitung_kode(body, imbalan=None):
    """Tukar angka yang salah LANGSUNG, tanpa memanggil model. Return (body_baru, catatan).

    Run 35488414351 ("analisa btc"): rasio imbalan:risiko ditulis 3,3 padahal levelnya
    sendiri memberi 1,62. Perbaikan lewat model kehabisan waktu di batas 90 detik, jadi
    angka salah itu tetap berdiri di badan jawaban — user hanya diberi peringatan di atasnya.
    Menukar satu bilangan adalah pekerjaan mekanis: kode sudah tahu angka benarnya, jadi
    tidak ada alasan menyerahkannya ke model yang bisa gagal, lambat, dan berbiaya.

    Yang TIDAK ditukar di sini: klaim yang arahnya salah (lihat _arah_cocok). Itu mengubah
    kesimpulan, bukan sekadar angka.
    """
    if not body:
        return body, []
    catatan, tukar = [], []          # (awal, akhir, teks_pengganti)
    for m in _RE_DARI_KE.finditer(body):
        a, sa, b_, sb, pct = m.groups()
        awal, akhir, klaim = _angka_id(a), _angka_id(b_), _angka_id(pct)
        if None in (awal, akhir, klaim) or not awal:
            continue
        awal *= _SKALA.get((sa or "").lower(), 1.0)
        akhir *= _SKALA.get((sb or "").lower(), 1.0)
        if bool(sa) != bool(sb) and not 0.01 <= akhir / awal <= 100:
            continue
        benar = (akhir - awal) / awal * 100
        if abs(abs(benar) - abs(klaim)) <= TOLERANSI_PERSEN:
            continue
        if not _arah_cocok(m.group(0), klaim, benar):
            continue                 # arah salah: biar model yang menulis ulang
        i = m.start(5)
        tanda = "+" if pct.strip().startswith("+") else ("-" if pct.strip().startswith("-") else "")
        tukar.append((i, m.end(5), tanda + _tulis_id(abs(benar))))
        catatan.append(f"{klaim:g}% -> {_tulis_id(abs(benar))}%")
    if imbalan and imbalan.get("rasio_imbalan_risiko"):
        nyata = imbalan["rasio_imbalan_risiko"]
        m = _RE_RR_DITULIS.search(body)
        if m:
            ditulis = _angka_id(m.group(1))
            if _rasio_meleset(ditulis, imbalan):
                tukar.append((m.start(1), m.end(1), _tulis_id(nyata, 2)))
                catatan.append(f"imbalan:risiko {ditulis:g} -> {_tulis_id(nyata, 2)}")
    # Dari belakang, supaya posisi karakter yang lebih awal tetap sah.
    for a, z, teks in sorted(tukar, key=lambda t: -t[0]):
        body = body[:a] + teks + body[z:]
    if catatan:
        print(f"[audit] angka DITUKAR kode: {'; '.join(catatan)}", file=sys.stderr)
    return body, catatan


def perbaiki_hitung(body, temuan, model=None, imbalan=None):
    """Minta model MEMBETULKAN angkanya, bukan sekadar diberi peringatan.

    Menempelkan "⚠️ salah hitung" di bawah jawaban tidak memperbaiki apa pun: user tetap
    menerima angka yang salah, dan sekarang harus menghitung sendiri mana yang benar. Yang
    berguna adalah jawaban yang BENAR.

    Koreksinya sempit dan diverifikasi: kode menyebutkan persis angka mana yang salah dan
    berapa seharusnya, model hanya menukar angkanya, lalu hasilnya DIHITUNG ULANG. Kalau
    masih salah, jawaban aslinya yang dipakai — dengan peringatan seperti sebelumnya.
    Perbaikan yang tidak terbukti lebih buruk daripada peringatan yang jujur.

    Return (body_baru, sisa_temuan). sisa_temuan kosong berarti perbaikannya berhasil.
    """
    if not body or not temuan:
        return body, temuan
    # Yang bisa ditukar kode, ditukar kode dulu. Model hanya untuk sisanya.
    body, ditukar = perbaiki_hitung_kode(body, imbalan)
    if ditukar:
        temuan = audit_hitung(body, imbalan)
        if not temuan:
            return body, []
    perintah = (
        "Di bawah ini jawaban yang KAMU tulis, lalu daftar kesalahan aritmetika yang "
        "dihitung ULANG oleh kode dari angka di jawaban itu sendiri." + NL * 2
        + "TUGASMU: tulis ulang jawaban itu dengan angka yang salah DIBETULKAN." + NL
        + "- Ubah HANYA angka yang disebut salah. Jangan menyunting kalimat lain, jangan "
          "menambah pembuka, jangan menambah catatan koreksi." + NL
        + "- Kalau membetulkan angka membuat kesimpulannya tidak lagi masuk akal, sesuaikan "
          "kesimpulannya juga — tapi katakan itu dalam satu kalimat singkat." + NL
        + "- Keluarkan HANYA jawaban yang sudah dibetulkan, tanpa komentar apa pun." + NL * 2
        + "KESALAHAN YANG DIHITUNG KODE:" + NL
        + NL.join(f"- {t}" for t in temuan) + NL * 2
        + "JAWABAN YANG HARUS DIBETULKAN:" + NL + body)
    baru, err = run_claude(perintah, 90, 2, model=model or MODEL_RINGAN, with_tools=False)
    if err or not baru or len(baru) < len(body) * 0.5:
        print(f"[audit] perbaikan hitung gagal ({err or 'keluaran terlalu pendek'}) — "
              f"jawaban asli dipakai dengan peringatan", file=sys.stderr)
        return body, temuan
    sisa = audit_hitung(baru)
    if sisa:
        print(f"[audit] perbaikan hitung TIDAK menyelesaikan: {sisa} — jawaban asli dipakai",
              file=sys.stderr)
        return body, temuan
    # JEJAK REKAM HARUS SELAMAT. rapor.py menarik BIAS, Harga, Invalidasi, dan Target dari
    # teks balasan untuk dinilai belakangan; perbaikan yang menulis ulang jawaban bisa
    # menghapusnya sambil tetap lolos pemeriksaan panjang dan hitung. Panggilannya lalu
    # lenyap dari jejak rekam — tidak pernah terbukti benar, tidak pernah terbukti salah.
    # Diuji: perbaikan yang panjang tapi kehilangan baris itu sempat DITERIMA.
    if not _panggilan_selamat(body, baru):
        print("[audit] perbaikan hitung menghapus baris panggilan (BIAS/Harga/Target) — "
              "jawaban asli dipakai", file=sys.stderr)
        return body, temuan
    print(f"[audit] salah hitung DIBETULKAN ({len(temuan)} angka), diverifikasi ulang",
          file=sys.stderr)
    return baru, []


def peringatan_audit(jejak, asal, kesegaran, imbalan=None, outlook=None,
                     keyakinan=None, hitung=None):
    """Ubah hasil audit jadi MAKSIMAL SATU baris peringatan untuk user, atau None.

    Ketiga audit sudah menghitung vonis nyata sejak lama, tapi hasilnya hanya dicetak ke
    stderr — dan itu SETELAH balasan dikirim. Artinya kalau sebagian besar angka tidak bisa
    dilacak ke data mentah, user tetap menerima analisa itu tanpa tanda apa pun, sementara
    vonisnya terkubur di log Actions yang tidak pernah dibuka.

    Hanya SATU yang ditampilkan, yang paling parah. Menumpuk tiga peringatan membuat orang
    berhenti membacanya, dan peringatan yang diabaikan sama saja dengan tidak ada.

    Vonis PERIKSA (15-35% tidak terlacak) sengaja TIDAK memicu peringatan: level turunan
    seperti target dan invalidasi memang wajar tidak muncul persis di data mentah, jadi
    memperingatkannya akan sering dan membuat peringatan ini kehilangan arti.
    """
    asal = asal or ""
    jejak = jejak or ""
    kesegaran = kesegaran or ""

    # PALING DIDAHULUKAN. Vonis lain menilai mutu data atau mutu saran; yang ini menyatakan
    # angkanya SALAH — dihitung ulang oleh kode dari angka yang ditulis balasan itu sendiri,
    # jadi tidak ada ruang tafsir. Kesalahan hitung juga paling mudah lolos justru karena
    # angkanya terlihat otoritatif: tidak ada yang menghitung ulang "naik 12%".
    if hitung:
        rinci = " · ".join(hitung[:2])
        return (f"⚠️ SALAH HITUNG di jawaban ini: {rinci}. Angka di atas dihitung ulang "
                f"oleh kode dari angka yang tertulis sendiri — pakai yang versi kode.")

    # Didahulukan karena ini satu-satunya vonis tentang MUTU SARANNYA, bukan mutu datanya.
    # Data segar yang dipakai menyusun level dengan risiko sepuluh kali imbalannya tetap
    # menghasilkan saran yang merugikan, dan itu tidak akan pernah tertangkap audit lain.
    if imbalan and imbalan.get("di_bawah_ambang"):
        perlu = imbalan["perlu_benar_persen"]
        # Imbalannya RATA-RATA seluruh target, dan jaraknya dari harga masuk rencana.
        # Kalimat lama menyebutnya "ke target pertama" — angkanya bukan itu.
        banyak = (imbalan.get("jumlah_target") or 1) > 1
        dari = " dari zona entry" if imbalan.get("dihitung_dari") == "rata-rata entry" else ""
        return (f"⚠️ Risikonya lebih besar daripada imbalannya: turun {imbalan['risiko_persen']}% "
                f"ke level invalidasi vs naik {imbalan['imbalan_persen']}% ke "
                f"{'rata-rata target' if banyak else 'target'}{dari} "
                f"(rasio {imbalan['rasio_imbalan_risiko']}). Setup ini harus benar ~{perlu}% kali "
                "hanya untuk impas.")

    if "CLOSE-ONLY" in asal:
        return ("⚠️ Sebagian data hanya harga penutupan — ATR, SuperTrend, dan Pivot di atas "
                "tidak sahih.")
    if "MENCURIGAKAN" in jejak:
        return ("⚠️ Sebagian angka di atas tidak bisa kulacak ke data mentah — periksa ulang "
                "sebelum dipakai.")
    if "DATA BASI" in asal:
        return ("⚠️ Candle terakhir sudah lebih dari 48 jam — untuk crypto ini tidak wajar, "
                "perlakukan levelnya sebagai perkiraan.")
    if "BURUK" in kesegaran:
        return ("⚠️ Balasan ini memuat angka tanpa satu pun tanggal — ada kemungkinan sebagian "
                "berasal dari ingatan, bukan data baru.")
    # Sebelum vonis kelengkapan tapi sesudah vonis data: skor tinggi di atas data tipis
    # bukan sekadar kurang lengkap — ia menyatakan keyakinan yang tidak dimilikinya.
    if keyakinan:
        return (f"⚠️ Skor {keyakinan['skor']}/100 berdiri di atas {keyakinan['berhasil']} "
                f"dari {keyakinan['total']} sumber ({keyakinan['persen']}%). Perlakukan "
                "keyakinannya sebagai lebih rendah daripada angkanya.")

    # Paling akhir: ini soal KELENGKAPAN, bukan kebenaran. Analisa tanpa outlook tetap sahih,
    # hanya berhenti lebih awal daripada yang datanya izinkan.
    if outlook == "HILANG":
        return ("⚠️ Sebaran 60 hari ke depan sudah dihitung tapi tidak dipakai di jawaban ini — "
                "kesimpulannya berhenti pada level, tanpa peluang.")
    return None


# Modul -> (nama sumber yang dikenali orang, alamat halamannya). Hanya sumber yang punya
# HALAMAN PUBLIK yang masuk: sebagian data kita datang dari API tanpa halaman yang bisa
# dibuka, dan menaruh tautan ke endpoint JSON bukan atribusi, itu cuma terlihat seperti
# atribusi. Yang tidak punya halaman disebut namanya saja di baris hitungan.
_SUMBER_TAUT = (
    ("coinalyze.py", "Coinalyze", "https://coinalyze.net"),
    ("fundamentals.py", "DefiLlama", "https://defillama.com"),
    ("etf.py", "SoSoValue", "https://sosovalue.com"),
    ("stockfund.py", "SEC EDGAR", "https://www.sec.gov/edgar/search/"),
    ("investors.py", "SEC EDGAR", "https://www.sec.gov/edgar/search/"),
    ("makro.py", "FRED", "https://fred.stlouisfed.org"),
    ("jam_likuiditas.py", "FRED", "https://fred.stlouisfed.org"),
    ("kejutan.py, konsensus pasar", "SoSoValue", "https://sosovalue.com"),
    ("kalender.py", "Forex Factory", "https://www.forexfactory.com/calendar"),
    ("sentiment.py", "Fear & Greed", "https://alternative.me/crypto/fear-and-greed-index/"),
    ("sentix.py", "sentix", "https://www.crypto-sentiment.com/bitcoin-sentiment"),
    ("ppi_cpi.py", "FRED", "https://fred.stlouisfed.org"),
    ("jadwal.py", "BLS", "https://www.bls.gov/schedule/"),
    ("tanggal resmi BLS; kejutan.py --rilis", "BLS", "https://www.bls.gov/schedule/news_release/cpi.htm"),
    ("kejutan.py --rilis", "Cleveland Fed",
     "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"),
)

_BURSA_TAUT = {"kraken": ("Kraken", "https://www.kraken.com"),
               "bybit": ("Bybit", "https://www.bybit.com"),
               "binance": ("Binance", "https://www.binance.com"),
               "okx": ("OKX", "https://www.okx.com"),
               "coinbase": ("Coinbase", "https://www.coinbase.com"),
               "kucoin": ("KuCoin", "https://www.kucoin.com")}


def _bagian_terisi(brief, modul):
    """True bila modul punya BAGIAN sendiri di brief dan isinya tidak gagal.

    Dulu cukup namanya muncul di mana saja. Baris "[SENGAJA TIDAK DIAMBIL] - kejutan.py ..."
    membuat SETIAP analisa kripto mengaku bersumber Cleveland Fed, dan SOL mengaku memakai
    SoSoValue tepat di bawah kalimat "ETF tidak tersedia" (22 Des 2026).
    """
    return any(not (m.group(1) or "").startswith("GAGAL") for m in re.finditer(
        r"^(?:\[|#{1,4} )[^\n]*" + re.escape(modul) + r"[^\n]*(?:\n([^\n]*))?", brief, re.M))


_URL_RE = re.compile(r"https?://[^\s\"'<>,;)\]}]+")
_GAGAL_RE = re.compile(r"^GAGAL: (.+)$", re.M)

# Batas keras. Telegram memecah di 3.900 karakter, dan kaki jawaban yang lebih panjang
# daripada kesimpulannya sendiri berhenti dibaca.
_TAUT_MAKS = 7
_KAKI_MAKS = 600


_ID_COINGECKO = {"BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "BNB": "binancecoin",
                 "XRP": "ripple", "ADA": "cardano", "DOGE": "dogecoin", "LINK": "chainlink",
                 "LTC": "litecoin", "DOT": "polkadot", "TRX": "tron", "HYPE": "hyperliquid"}


def _id_coingecko(simbol):
    """Id halaman CoinGecko, atau None. Yang sudah dicari saat mengumpulkan data dipakai dulu."""
    s = (simbol or "").upper()
    if s.lower() in _ID_COINGECKO.values():
        return s.lower()
    return _CG_ID_KOIN.get(s) or _ID_COINGECKO.get(s)


def _simbol_yahoo(simbol):
    _pastikan_path(BASE_DIR)
    try:
        from market import simbol_yahoo
        return simbol_yahoo(simbol)
    except Exception:
        return simbol


def jejak_sumber(brief, simbol=None, jenis=None):
    """Daftar sumber untuk kaki jawaban, disusun KODE dari brief. None kalau tak ada.

    Disusun dari brief, bukan diminta ke model, karena dua alasan. Pertama, model tidak
    tahu script mana yang benar-benar berhasil — ia hanya melihat hasilnya. Kedua, daftar
    sumber yang ditulis model adalah daftar yang bisa keliru, dan atribusi yang keliru
    lebih buruk daripada tidak ada atribusi.

    Sumber yang GAGAL diambil sengaja dikeluarkan: mencantumkannya berarti mengaku memakai
    data yang tidak pernah tiba.
    """
    if not brief:
        return None
    gagal = " ".join(_GAGAL_RE.findall(brief))

    taut, terpakai = [], set()
    if "coingecko" in brief.lower() and "kategori.py" not in gagal:
        # Halaman CoinGecko memakai id ("bitcoin"), bukan ticker: /en/coins/btc = 404
        # (dicek 22 Des 2026). Id tidak diketahui -> beranda, bukan tautan mati.
        cg = _id_coingecko(simbol)
        taut.append(("CoinGecko", f"https://www.coingecko.com/en/coins/{cg}" if cg
                     else "https://www.coingecko.com"))
        terpakai.add("CoinGecko")
    for modul, nama, url in _SUMBER_TAUT:
        if modul == "kalender.py" and "Sumber: jadwal resmi BLS" in brief:
            nama, url = "BLS", "https://www.bls.gov/schedule/"      # cadangan pekan depan
        if _bagian_terisi(brief, modul) and modul not in gagal and nama not in terpakai:
            taut.append((nama, url))
            terpakai.add(nama)
    if "Sumber: jadwal resmi BLS" in brief:
        taut.append(("The Fed", "https://www.federalreserve.gov/newsevents/calendar.htm"))
    # Harga banding.py datang dari bursa mana pun yang menjawab lebih dulu ("ETH (kraken)").
    for bursa in dict.fromkeys(re.findall(r'"sumber":\s*"[^"(]*\((\w+)\)"', brief)):
        nama, url = _BURSA_TAUT.get(bursa.lower(), (None, None))
        if nama and nama not in terpakai:
            taut.append((nama, url))
            terpakai.add(nama)
    # Perbandingan saham/forex: banding.py --pasar menulis simbolnya saja ("BBRI.JK") dan
    # selalu lewat Yahoo. Run 51058455919 tidak mencantumkan sumber sama sekali.
    if (_bagian_terisi(brief, "PERBANDINGAN ANTAR-ASET (banding.py") and not simbol
            and re.search(r'"sumber":\s*"(?!SoSoValue")[^"( ]+"', brief)):
        taut.append(("Yahoo Finance", "https://finance.yahoo.com"))
        terpakai.add("Yahoo Finance")
    # Nowcast hanya diakui bila keluarannya sendiri yang menyebut sumbernya.
    if re.search(r'"sumber":\s*"Cleveland Fed', brief) and "Cleveland Fed" not in terpakai:
        taut.append(("Cleveland Fed", "https://www.clevelandfed.org/indicators-and-data/"
                                      "inflation-nowcasting"))
    # Konsensus di PETA RILIS CPI; tanpa angka konsensus, SoSoValue tidak disebut.
    if '"sumber": "SoSoValue"' in brief and "SoSoValue" not in terpakai:
        taut.append(("SoSoValue", "https://sosovalue.com"))
        terpakai.add("SoSoValue")
    if jenis in ("saham", "forex") and simbol:
        # EURUSD tanpa "=X" mendarat di halaman pencarian, bukan di kursnya.
        taut.append(("Yahoo Finance",
                     f"https://finance.yahoo.com/quote/{_simbol_yahoo(simbol)}"))
        terpakai.add("Yahoo Finance")

    # Berita & rilis yang MEMANG dibaca — diambil dari brief, bukan dikarang. Satu per
    # domain supaya lima artikel dari satu situs tidak menenggelamkan sumber lainnya.
    berita, domain = [], set()
    for u in _URL_RE.findall(brief):
        d = u.split("/")[2].lower().removeprefix("www.")
        if d in domain or any(d in t[1] for t in taut):
            continue
        domain.add(d)
        berita.append(u.rstrip(".,"))

    if not taut and not berita:
        return None

    baris = [f"{n} {u}" for n, u in taut[:_TAUT_MAKS]]
    sisa = _TAUT_MAKS - len(baris)
    baris += berita[:max(0, sisa)]
    kaki = "🔗 Sumber: " + " · ".join(baris)
    if len(kaki) > _KAKI_MAKS:
        # Dipotong per BARIS UTUH, bukan per karakter: URL yang terpenggal di tengah
        # tetap terlihat seperti tautan tapi menuju ke mana-mana.
        pakai = []
        for b in baris:
            if len("🔗 Sumber: " + " · ".join(pakai + [b])) > _KAKI_MAKS:
                break
            pakai.append(b)
        kaki = "🔗 Sumber: " + " · ".join(pakai)
    total = len(taut) + len(berita)
    if total > len(baris):
        kaki += f" (+{total - len(baris)} lainnya)"
    return kaki


def _simbol_terakhir(chat_id):
    """Simbol aset dari giliran sebelumnya. None kalau memang belum ada."""
    if not chat_id:
        return None
    sekarang = time.time()
    lalu = [r for r in _muat_riwayat()
            if str(r.get("chat")) == _id_chat(chat_id)
            and sekarang - r.get("waktu", 0) < RIWAYAT_UMUR]
    for r in reversed(lalu):
        s = aset_dari_pesan(r.get("pesan") or "")[1]
        if s:
            return s
    return None


# PERTANYAAN LANJUTAN. "kalo dalam jangka waktu seminggu?" setelah "bagaimana proyeksi
# btc sebulan" dipilah RINGAN (8 putaran), tanpa aset dan tanpa data proyeksi — padahal
# giliran sebelumnya mendapat semuanya. Dua giliran tentang hal yang sama dijawab dengan
# bahan berbeda dan bisa saling bertentangan. Sama untuk "apakah masih ada peluang untuk
# kembali naik?". Pesan lanjutan dikenali dari BENTUKNYA, lalu konteks pasar giliran
# sebelumnya (6 jam terakhir) diwarisi.
_LANJUTAN_RE = re.compile(
    r"^\s*(?:kalo|kalau|klo|kl|terus|trus|lalu|lantas|jadi|nah|masih|apakah masih|"
    r"bagaimana dengan|gimana dengan|gmn dengan|bagaimana kalau|gimana kalau|gmn kalau|"
    r"kalau begitu|kalo gitu|tapi|tp|bukannya|bukankah|berarti|artinya|(?:(?:bagaimana|gimana|apa)\s+)?(?:pandangan|pendapat)(?:mu|nya)?\s*\??$)(?:\b|$)", re.I)
_ARAH_LANJUTAN = re.compile(
    r"\b(?:naik|turun|peluang|potensi|target|support|resisten\w*|tembus|koreksi|rebound|"
    r"seminggu|sebulan|setahun|minggu|bulan|jangka|lanjut|bertahan|aman|stop\s*loss|cut\s*loss|take\s*profit)\b", re.I)


def _pesan_terakhir(chat_id):
    """Pesan user giliran sebelumnya (6 jam terakhir), atau ""."""
    if not chat_id:
        return ""
    sekarang = time.time()
    lalu = [r for r in _muat_riwayat()
            if str(r.get("chat")) == _id_chat(chat_id)
            and sekarang - r.get("waktu", 0) < RIWAYAT_UMUR]
    return (lalu[-1].get("pesan") or "") if lalu else ""


# Pertanyaan yang UTUH tanpa aset. Setelah "analisa saham bca", "jadwal rilis ekonomi minggu
# ini" dijawab dengan judul "Masih tentang BBCA.JK" dan 25 ribu karakter data BBCA (run
# 51063071121). Pesan_pasar() benar — ini soal pasar — tapi bukan soal aset tadi.
_KAPAN_RILIS = re.compile(
    r"\b(?:kapan|jam berapa|tanggal berapa|jadwal)\b.{0,40}\b(?:cpi|ppi|pce|nfp|gdp|fomc|inflasi|"
    r"payrolls?|the fed|fed|data ekonomi)\b|\b(?:cpi|ppi|pce|nfp|gdp|fomc)\b.{0,25}\bkapan\b", re.I)
_ACARA_ASET = re.compile(
    r"\b(?:earnings?|laporan|lapkeu|laba|dividen|rups|unlock|vesting|airdrop|upgrade|listing|"
    r"halving|token\w*)(?:nya)?\b", re.I)
_CARI_ASET = re.compile(
    r"\b(?:saham|emiten|koin|coin|token|kripto|crypto|aset)\s+(?:apa|mana)\b(?!\s+(?:ini|itu|tadi)\b)",
    re.I)
_MAKRO_UMUM = re.compile(
    r"\b(?:the fed|fed|fomc|powell|suku bunga|bunga acuan|resesi|pengangguran|nfp|"
    r"jam likuiditas|likuiditas (?:fed|global|dunia|makro|dolar)|rezim (?:pasar|makro|likuiditas))\b",
    re.I)
# Penunjuk ke aset yang sedang dibahas: "kalau Fed naik, dampaknya?" tetap lanjutan.
_MENUNJUK_ASET = re.compile(
    r"\w{3,}nya\b|\b(?:dampak|efek|pengaruh|kalau|kalo|klo|terhadap|ini|itu|tadi|masih|harga)\b", re.I)


def topik_umum(teks):
    """True bila pesan ini berdiri sendiri, jadi aset giliran sebelumnya JANGAN dibawa."""
    t = teks or ""
    if _MINTA_KALENDER.search(t) or _KAPAN_RILIS.search(t):
        return not _ACARA_ASET.search(t)
    if _CARI_ASET.search(t) or _KLAIM_ZODIAK.search(t):
        return True
    return bool(_MAKRO_UMUM.search(t)) and not _MENUNJUK_ASET.search(t)


def aset_warisan(text, chat_id, balas=None, lanjut_dari=None):
    """(jenis, simbol, asal) dari pesan yang dibalas atau giliran terakhir; (None, None, None).

    Urutannya menentukan: disebut sendiri > yang DIBALAS > giliran terakhir. "Disebut
    sendiri" termasuk DUA aset: "bandingkan nvda dan amd" setelah BBCA memakai data BBCA
    (run 51062640741), karena aset_dari_pesan sengaja mengembalikan None untuk dua aset.
    """
    if topik_umum(text) or len(_semua_aset(text)) >= 2:
        return None, None, None
    asal, s = "balas", _simbol_dari_balasan(chat_id, balas)
    # Dibatasi pesan yang memang soal pasar: tanpa itu "makasih" ikut menarik data lengkap
    # satu aset. _simbol_terakhir sendiri hanya melihat 6 jam terakhir.
    if (not s and not _PASAR_MENYELURUH.search(text or "")
            and (pesan_pasar(text) or _MINTA_PANTAU.search((text or "").lower()) or lanjut_dari)):
        asal, s = "lanjut", _simbol_terakhir(chat_id)
    if not s:
        return None, None, None
    return jenis_aset(s)[0], saham_bei(s) or s, asal


def lanjutan_pasar(text, chat_id):
    """Simbol giliran sebelumnya kalau pesan ini LANJUTAN pertanyaan pasar, selain itu None."""
    low = (text or "").strip().lower()
    if topik_umum(text):
        return None
    if not low or _RINGAN_RE.match(low) or _KONSEP_RE.search(low) or pesan_pasar(text):
        return None
    if not (_LANJUTAN_RE.match(low) or _ARAH_LANJUTAN.search(low)):
        return None
    return _simbol_terakhir(chat_id)


def _simbol_dari_balasan(chat_id, balas):
    """Aset dari giliran yang SEDANG DIBALAS user. None kalau tidak ada.

    Membalas sebuah pesan adalah penunjukan eksplisit, jadi ia harus MENGALAHKAN bawaan
    dari giliran terakhir. Tanpa urutan itu keduanya bertabrakan: user membalas pesan SOL
    dari tiga minggu lalu, konteks percakapan membuka benang SOL, tapi datanya dikumpulkan
    untuk BTC — aset giliran terakhir — dan judulnya ikut mengklaim BTC. Yang ditunjuk user
    justru satu-satunya yang tidak dipakai.
    """
    if not balas or not chat_id:
        return None
    milik = [r for r in _muat_riwayat() if str(r.get("chat")) == _id_chat(chat_id)]
    idx, _ = cocok_kutipan(milik, balas)
    if idx is None:
        return None
    r = milik[idx]
    for medan in ("pesan", "balasan"):
        sim = aset_dari_pesan(r.get(medan) or "")[1]
        if sim:
            return sim
    return None


def _disebut_di_pesan(teks, simbol):
    """Apakah user sendiri menyebut aset ini — lewat tickernya atau nama panjangnya."""
    if not teks or not simbol:
        return False
    # Nama panjang ("bitcoin", "solana") tidak pernah ambigu.
    for nama, tik in _ALIAS_KOIN.items():
        if tik == simbol and re.search(r"\b" + re.escape(nama) + r"\b", teks, re.I):
            return True
    # Aset NON-crypto punya petanya sendiri. Tanpa ini "emas gimana?" dianggap tidak
    # menyebut asetnya — simbolnya GC=F dan kata "emas" tidak ada di peta crypto — sehingga
    # judul "aset itu yang aku baca dari pesanmu" menyala untuk SETIAP pertanyaan emas dan
    # perak yang user sebut sendiri dengan jelas.
    if any(tik == simbol for _, tik in _alias_fx_di(teks)):
        return True
    # "tesla" -> TSLA dan "bca" -> BBCA.JK: user menyebutnya, hanya bukan dengan tickernya.
    if any(simbol in (saham_populer(k), saham_bei(k, True))
           for k in re.findall(r"[A-Za-z]{3,13}", teks)):
        return True
    if not re.search(r"\b" + re.escape(simbol) + r"\b", teks, re.I):
        return False
    # Kata itu ADA di pesan — tapi kalau ia juga kata biasa, keberadaannya bukan bukti
    # user menyebut asetnya. Justru sebaliknya: "koreksi untuk short term" memuat kata
    # "short" persis karena user TIDAK sedang membicarakan koin SHORT. Menganggapnya
    # sebagai penyebutan akan menelan judulnya tepat pada kasus yang paling membutuhkan.
    if simbol in _KATA_UMUM_BUKAN_KOIN or simbol in _TICKER_AMBIGU:
        return _disengaja_sebagai_koin(teks, simbol)
    return True


# Nama yang ditampilkan ke user untuk simbol yang kodenya tidak terbaca manusia.
_NAMA_TAMPIL = {"GC=F": "emas (XAU/USD)", "SI=F": "perak (XAG/USD)", "CL=F": "minyak WTI"}


def judul_aset(simbol, teks, chat_id, asal=None):
    """Baris pembuka yang menyebut aset mana yang dianalisa. "" kalau tidak diperlukan.

    KENAPA DISISIPKAN KODE. "koreksi untuk short term" pernah membuat kata "short" dibaca
    sebagai ticker, dan SHORT memang token sungguhan. Seluruh brief terisi aset itu, semua
    angkanya konsisten, dan audit keterlacakan ikut membenarkannya — sementara jawabannya
    TIDAK PERNAH menyebut koin apa yang sedang dibahas. Satu-satunya petunjuk cuma tautan
    /coins/short di kaki sumber.

    Daftar kata terlarang tidak akan pernah lengkap; kata berikutnya akan menggigit lagi.
    Yang menutup seluruh KELAS itu adalah membuat asetnya selalu kelihatan. Dan itu tidak
    boleh bergantung pada kepatuhan model: kalau modelnya lupa menyebut — persis yang
    terjadi — tidak ada yang tahu. Jadi barisnya ditempel kode, bukan diminta lewat prompt.

    TANPA MARKDOWN. Telegram dikirim tanpa parse_mode, jadi "**BTC**" tampil sebagai
    bintang mentah di layar user. Aturan itu sudah tertulis di analisa.md untuk model,
    dan berlaku sama untuk teks yang ditempel kode.

    Hanya muncul kalau user TIDAK menyebut asetnya sendiri: kalau ia mengetik "analisa
    BTC", memberitahunya bahwa ini BTC cuma kebisingan.
    """
    if not simbol or _disebut_di_pesan(teks, simbol):
        return ""
    # Nama yang DITAMPILKAN, bukan kode pengambil data. "GC=F" benar untuk menarik harga
    # dari Yahoo, tapi tidak terbaca siapa pun di layar Telegram.
    tampil = _NAMA_TAMPIL.get(simbol, simbol)
    if asal == "balas":
        return (f"📌 Kembali ke {tampil} — kamu membalas pesan dari obrolan itu.")
    if asal == "lanjut":
        # Dibawa dari giliran sebelumnya, bukan ditebak dari kata di kalimat. Bedanya
        # penting buat user: yang satu "aku melanjutkan topik kita", yang satu lagi
        # "aku menyimpulkan sendiri" — dan yang kedua jauh lebih perlu dicurigai.
        return (f"📌 Masih tentang {tampil} — dilanjutkan dari obrolan sebelumnya, "
                f"karena pesanmu tidak menyebut aset lain.")
    dulu = _simbol_terakhir(chat_id)
    if dulu and dulu != simbol:
        return (f"📌 Ini analisa {tampil} — bukan {_NAMA_TAMPIL.get(dulu, dulu)} yang "
                f"kita bahas sebelumnya. Kalau bukan itu maksudmu, sebut asetnya ya.")
    return (f"📌 Ini analisa {tampil} — aset itu yang aku baca dari pesanmu. "
            f"Kalau bukan itu maksudmu, sebut asetnya ya.")


def sisipkan_peringatan(body, peringatan):
    """Tempel peringatan sebagai baris terakhir SEBELUM disclaimer.

    Disclaimer selalu jadi penutup; peringatan yang ditaruh sesudahnya akan terbaca seperti
    catatan kaki dan kehilangan bobotnya.
    """
    if not peringatan:
        return body
    baris = body.rstrip().split("\n")
    for i in range(len(baris) - 1, -1, -1):
        if baris[i].lstrip().startswith(("⚠️ Riset", "⚠️ Bukan saran", "⚠️ Ini bukan")):
            baris.insert(i, peringatan)
            baris.insert(i + 1, "")
            return "\n".join(baris)
    return body.rstrip() + "\n\n" + peringatan


_RE_ISTILAH_BRIEF = re.compile(
    r"\b(di|dari|dalam|pada|ke)\s+(?:data\s+)?brief\b(?:\s+(?:ini|itu|data))?", re.I)


_RE_PEMBUKA_META = re.compile(
    r"\A(\s*(?:[🕒📌][^\n]*\n\s*)*)(?:(?:ini|pesan ini)\s+)?topik baru\b"
    r"(?=[^\n]*?(?:bukan lanjutan|sudah ada di|tidak perlu ambil|konteks sebelumnya))"
    r"[^\n]*?(?:[.!](?=\s)|\n)\s*", re.I)


def buang_pembuka_meta(body):
    """Buang "Topik baru soal X, bukan lanjutan BBCA — datanya sudah ada ...": catatan model
    untuk dirinya sendiri yang ikut terkirim (22 Des 2026, dua dari lima jawaban)."""
    return _RE_PEMBUKA_META.sub(r"\1", body or "", count=1)


def buang_istilah_dalam(body):
    """"tidak ada di brief" -> "tidak ada di data yang terkumpul".

    "Brief" adalah nama bahan internal; tiga dari 16 jawaban uji (22 Des 2026) menyebutnya,
    dan pengguna tidak punya cara tahu apa artinya.
    """
    return _RE_ISTILAH_BRIEF.sub(lambda m: f"{m.group(1)} data yang terkumpul", body or "")


_RE_BATAL_NAIK = re.compile(
    r"\bbatal naik(?=\s+(?:kalau|bila|jika)\b(?:(?!di bawah)[^;\n]){0,60}?\bdi atas\b)", re.I)
_RE_BATAL_TURUN = re.compile(
    r"\bbatal turun(?=\s+(?:kalau|bila|jika)\b(?:(?!di atas)[^;\n]){0,60}?\bdi bawah\b)", re.I)


def betulkan_arah_batal(body):
    """"Batal naik kalau close di atas $66" terbalik: tembus ke atas MENGONFIRMASI naik.

    Hanya pasangan yang bertentangan dengan sendirinya yang disentuh (SOL, 22 Des 2026).
    """
    def ganti(baru):
        return lambda m: baru.capitalize() if m.group(0)[0].isupper() else baru
    body = _RE_BATAL_NAIK.sub(ganti("naik terkonfirmasi"), body or "")
    return _RE_BATAL_TURUN.sub(ganti("turun berlanjut"), body)


_RE_JAM_WIB = re.compile(r"\b([01]\d|2[0-3])([:.])([0-5]\d)(\s*WIB)(?:\s*\+\s*7)?")


def betulkan_jam_wib(body, kini=None):
    """Jam UTC yang ditulis sebagai WIB dibetulkan (+7).

    Data script berstempel UTC. Run 51014736062 pukul 08:5x UTC menulis "BTC $45.454 (22 Des
    2026, 08:51 WIB+7)" — tujuh jam meleset. Hanya stempel DATA yang disentuh: jamnya dalam
    40 menit terakhir menurut UTC, dan di depannya ada tanggal hari ini.
    """
    kini = kini or datetime.now(timezone.utc)
    tgl = re.compile(rf"\b{kini.day}\s+{_BULAN_ID[kini.month - 1][:3]}\w*(?:\s+{kini.year})?"
                     r"[\s,·pukul]*$", re.I)

    def tukar(m):
        menit = int(m.group(1)) * 60 + int(m.group(3))
        umur = (kini.hour * 60 + kini.minute - menit) % 1440
        if umur > 40 or not tgl.search((body or "")[max(0, m.start() - 40):m.start()]):
            return m.group(0)
        return f"{(int(m.group(1)) + 7) % 24:02d}{m.group(2)}{m.group(3)}{m.group(4)}"
    return _RE_JAM_WIB.sub(tukar, body or "")


def pastikan_bertanggal(teks):
    """Sisipkan stempel waktu data kalau balasan sama sekali tidak memuat tanggal.

    Format output MEWAJIBKAN baris "🕒 Data per ...", tapi kepatuhan model tidak bisa
    diandalkan — pernah hilang begitu daftar indikator bertambah panjang. Angka pasar
    tanpa waktu itu menyesatkan (pembaca tak tahu ini seumur jam atau sebulan), jadi
    dijamin di sini lewat kode. Data memang ditarik saat run ini, sehingga stempelnya sahih.
    """
    if _TGL_RE.search(teks):
        return teks
    wib = datetime.now(timezone.utc) + timedelta(hours=7)
    stempel = f"🕒 Data per {wib.day} {_BULAN_ID[wib.month - 1]} {wib.year}, {wib:%H:%M} WIB"
    return f"{stempel}\n\n{teks}"


_SUMBER_RE = re.compile(r'\b(?:source|sumber)\b"?\s*[:=]\s*"?([A-Za-z][\w .()>-]{2,40})', re.I)
_KUALITAS_RE = re.compile(r'\bquality\b"?\s*[:=]\s*"?(\w+)', re.I)
_CANDLE_RE = re.compile(r'\b(?:last_candle_utc|candle[ _]terakhir)\b"?\s*[:=]\s*"?([\d-]{10}[ T][\d:]{5})', re.I)


def audit_sumber(brief):
    """Catat DARI MANA data OHLC berasal dan seberapa segar candle terakhirnya.

    Tanpa ini mustahil memeriksa apakah sebuah analisa memakai data terbaru atau jatuh ke
    sumber cadangan yang lebih miskin. Kualitas 'approx_close_only' berarti hanya harga
    penutupan (tanpa high/low asli) — indikator berbasis rentang jadi tidak sahih.
    """
    if not brief:
        return None
    # Nama sumber boleh mengandung spasi ("coingecko (agregasi harian->mingguan)"), jadi
    # polanya longgar dan bisa terlanjur menelan kata kunci berikutnya pada penulisan
    # sebaris ("source=kraken quality=native"). Potong di kata kunci tersebut.
    def bersih(x):
        return re.split(r"\s+(?:quality|kualitas|last_candle|candle)\b", x, 1)[0].strip(" |,;")

    sumber = sorted({bersih(x) for x in _SUMBER_RE.findall(brief) if bersih(x)})
    kualitas = sorted(set(_KUALITAS_RE.findall(brief)))
    candle = sorted(set(_CANDLE_RE.findall(brief)))
    if not (sumber or kualitas or candle):
        return None
    bagian = []
    if sumber:
        bagian.append("sumber=" + ", ".join(sumber))
    if kualitas:
        bagian.append("kualitas OHLC=" + ",".join(kualitas))

    # Umur candle diperiksa terhadap waktu run. Analisa yang datanya tertinggal berhari-hari
    # menyesatkan meski sumbernya benar, jadi keterlambatan harus terlihat — bukan diasumsikan
    # segar hanya karena sumbernya bursa asli.
    tanda = " ⚠️ ADA DATA CLOSE-ONLY (ATR/SuperTrend/Pivot tidak sahih)" if "approx_close_only" in kualitas else ""
    if candle:
        terbaru = max(candle)
        bagian.append("candle terakhir=" + terbaru + " UTC")
        try:
            t = datetime.strptime(terbaru.replace("T", " ")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            umur_jam = (datetime.now(timezone.utc) - t).total_seconds() / 3600
            bagian.append(f"umur={umur_jam:.1f} jam")
            if umur_jam > 48:
                tanda += " ⚠️ DATA BASI (>48 jam)"
        except Exception:
            pass
    return "sumber data: " + " · ".join(bagian) + tanda


_ANGKA_RE = re.compile(r"\d[\d.,]*")


def _digit(s):
    """Sisakan digitnya saja: '1.864,32' dan '1864.32194' sama-sama jadi '186432...'."""
    return re.sub(r"\D", "", s).lstrip("0")


def _cocok_angka(d, r):
    """Apakah digit d (dari balasan) berasal dari digit r (dari data mentah)?

    Prefiks menangani PEMOTONGAN (35853160 -> "358"), tapi penulis laporan lazimnya
    MEMBULATKAN: 35.853.160 ditulis "35,9 juta" -> "359". Tanpa penanganan ini angka
    yang sebenarnya sah ikut tertandai dan menutupi karangan yang asli.
    """
    if r.startswith(d) or d.startswith(r):
        return True
    if len(r) > len(d) and d.isdigit():
        potong = r[:len(d)]
        if int(r[len(d)]) >= 5:                     # dibulatkan ke atas
            naik = str(int(potong) + 1)
            if len(naik) == len(potong) and d == naik:
                return True
    return False


def audit_angka(brief, balasan):
    """Periksa apakah angka di balasan BISA DILACAK ke data mentah (DATA BRIEF).

    Ini penangkal karangan yang bekerja di level KODE, bukan sekadar imbauan di prompt:
    kalau model menyebut angka yang tidak ada di brief, angka itu bukan berasal dari data.

    Pencocokan sengaja LONGGAR (prefiks digit) supaya pembulatan tetap terhitung cocok —
    '1.864' cocok dengan '1864.32194406'. Karena itu angka yang TIDAK cocok patut dicurigai.
    Turunan yang sah (persentase, rasio, selisih) juga bisa ikut tak cocok, jadi hasilnya
    dilaporkan sebagai SINYAL untuk ditelusuri, bukan vonis otomatis.
    """
    if not brief:
        return None
    ref = {_digit(m.group(0)) for m in _ANGKA_RE.finditer(brief)}
    ref = {d for d in ref if len(d) >= 2}
    if not ref:
        return None

    # Bagian RENCANA & KESIMPULAN berisi level TURUNAN (zona entry, target, invalidasi)
    # Bagian RENCANA & KESIMPULAN berisi level TURUNAN (zona entry, target, invalidasi)
    # yang memang dihitung dari Fibonacci/support — wajar tidak ada persis di brief.
    # Judulnya BERBEDA antar prompt: analisa.md menulis "RENCANA SPOT" sedangkan
    # analisa_pasar.md hanya "RENCANA". Pola lama hanya mengenali yang pertama, sehingga
    # pada analisa SAHAM & FOREX seluruh level turunan ikut dinilai dan balasan yang jujur
    # divonis MENCURIGAKAN 83% — lalu memicu peringatan palsu ke user.
    potong = re.split(r"🧭\s*RENCANA|✅\s*KESIMPULAN", balasan)
    faktual = potong[0] if len(potong) > 1 else balasan
    # Baris "Level kunci: support/resisten" juga berisi level TURUNAN (dihitung dari
    # swing/Fibonacci), bukan angka mentah dari sumber — buang agar tidak jadi derau.
    faktual = re.sub(r"(?im)^.*\b(level kunci|support|resisten|resistance)\b.*$", "", faktual)
    # Tiga sumber DERAU SISTEMATIS yang tidak mungkin ada di data mentah, dan karena itu
    # dulu selalu terhitung "tidak terlacak":
    #   1. baris stempel waktu — tahunnya (2026) bukan angka pasar
    #   2. penyebut skor ("62/100") — angka 100 tidak pernah ada di brief
    #   3. baris disclaimer
    # Pada analisa panjang derau ini terencerkan, tapi di mode NGOBROL briefnya kecil
    # sehingga tiga angka ini saja bisa mendorong vonis ke MENCURIGAKAN dan memunculkan
    # PERINGATAN PALSU ke user. Peringatan yang salah menyala membuat orang berhenti
    # membaca peringatan — persis yang berusaha dicegah oleh peringatan itu sendiri.
    faktual = re.sub(r"(?m)^\s*🕒.*$", "", faktual)
    faktual = re.sub(r"(?m)^\s*⚠️.*$", "", faktual)
    faktual = re.sub(r"(?i)(SKOR\s*\d{1,3}\s*)/\s*100", r"\1", faktual)
    # Tahun 19xx/20xx adalah TANGGAL, bukan angka pasar. Kesegarannya sudah diperiksa
    # terpisah oleh audit_kesegaran, jadi di sini hanya menjadi derau.
    faktual = re.sub(r"\b(19|20)\d{2}\b", "", faktual)

    dicek, tak_terlacak = 0, []
    for m in _ANGKA_RE.finditer(faktual):
        d = _digit(m.group(0))
        if len(d) < 3:          # angka 1-2 digit terlalu umum untuk dinilai
            continue
        dicek += 1
        if not any(_cocok_angka(d, r) for r in ref):
            tak_terlacak.append(m.group(0))
    if not dicek:
        return None

    persen = round(len(tak_terlacak) / dicek * 100)
    contoh = ", ".join(tak_terlacak[:6])
    if persen <= 15:
        vonis = "BAIK"
    elif persen <= 35:
        vonis = "PERIKSA"
    else:
        vonis = "MENCURIGAKAN"
    return (f"keterlacakan angka (bagian faktual): {vonis} — {dicek - len(tak_terlacak)}/{dicek} "
            f"angka terlacak ke DATA BRIEF ({persen}% tidak terlacak"
            + (f"; contoh: {contoh}" if tak_terlacak else "") + ")")


def audit_kesegaran(teks, brief=""):
    """Ukur apakah balasan MENANGGALI angkanya — tanpa menuliskan isi balasan ke log.

    Dipakai sebagai sinyal mutu: jawaban berisi angka pasar tapi tanpa satu pun tanggal
    biasanya berarti model menjawab dari ingatan, bukan dari data yang baru diambil.
    """
    # Run 51018220271: tiga jawaban penuh "22 Des" / "5 Okt" dituduh "tanpa satu pun
    # tanggal" karena tahunnya tidak ditulis.
    tanggal = len({m.group(0) for r in (_TGL_RE, _TGL_PENDEK_RE) for m in r.finditer(teks)})
    angka_besar = len(re.findall(r"\b\d[\d.,]{3,}\b", teks))
    if tanggal == 0 and _HASIL_ZODIAK in (brief or ""):
        # Angkanya dari uji di repo ini dan bertahun ("2012-2025"), bukan dari ingatan.
        return "kesegaran: OK — angka dari hasil uji Aries"
    if tanggal == 0 and "BAIK" in (audit_angka(brief, teks) or ""):
        # Run 51064432368: 8 dari 8 angka BBCA terlacak ke data yang baru dikumpulkan, tapi
        # user diperingatkan "kemungkinan dari ingatan". Tanggalnya ada di stempel waktu.
        return "kesegaran: OK — tanpa tanggal, tapi angkanya terlacak ke DATA BRIEF"
    if tanggal == 0 and angka_besar > 0:
        return (f"kesegaran: BURUK — {angka_besar} angka TANPA satu pun tanggal "
                "(indikasi jawaban dari ingatan, bukan data baru)")
    if tanggal == 0:
        return "kesegaran: tidak ada angka & tidak ada tanggal (jawaban naratif)"
    return f"kesegaran: OK — {tanggal} tanggal berbeda disebut, {angka_besar} angka"


def config_problem():
    """Cek konfigurasi wajib. Return pesan error, atau None kalau beres."""
    # Sumber nilai: file .env (server) atau GitHub Secrets (Actions).
    if not os.environ.get("TELEGRAM_BOT_TOKEN", "").strip():
        return ("TELEGRAM_BOT_TOKEN kosong — isi di .env (server) atau GitHub Secrets "
                "(Actions) dengan token dari @BotFather.")
    if not allowed_chats():
        return ("TELEGRAM_CHAT_ID kosong — isi di .env (server) atau GitHub Secrets "
                "(Actions) dengan chat ID kamu. Bot sengaja menolak melayani semua chat "
                "demi keamanan: tanpa daftar ini, siapa pun yang menemukan bot bisa "
                "menghabiskan kuota Claude-mu.")
    return None


def main():
    # Dipakai step pengintip di workflow: menentukan apakah step pembaca Telegram perlu
    # jalan, SEBELUM step yang memegang session dimulai. Logikanya di sini, bukan di YAML,
    # supaya frasa pemicunya tidak terduplikasi di dua tempat lalu menyimpang diam-diam.
    if "--minta-telegram" in sys.argv[1:]:
        teks_tg = os.environ.get("TG_TEXT", "")
        if not minta_telegram(teks_tg):
            sys.exit(1)
        # Baris 1 kategori, baris 2 rentang jam (kosong = pakai penanda batas).
        # Dua baris, bukan satu baris berpemisah: step workflow membacanya dengan `sed -n`
        # dan baris kosong tetap terbaca sebagai "tidak disebut" tanpa perlu ditebak.
        print(",".join(kategori_telegram(teks_tg)))
        jam = rentang_telegram(teks_tg)
        print("" if jam is None else jam)
        # Baris 3: nama grup yang disebut user. Kosong = baca sesuai kategori.
        print(grup_diminta(teks_tg) or "")
        # Baris 4: "1" kalau harga BTC ditanyakan, kosong kalau tidak.
        print("1" if minta_harga_btc(teks_tg) else "")
        sys.exit(0)

    # Dipakai workflow untuk MELEWATI pemasangan server MCP pada giliran sosial/meta.
    # Berdiri sendiri supaya bisa dipanggil sebelum step pemasangan mana pun.
    if "--obrolan-murni" in sys.argv[1:]:
        pesan = os.environ.get("TG_TEXT", "")
        sys.exit(0 if obrolan_murni(pesan) or classify(pesan) == "chart" else 1)

    check_only = "--check" in sys.argv[1:]

    problem = config_problem()
    if problem:
        # Jangan bikin workflow gagal tiap 5 menit (spam notifikasi). Cukup laporkan
        # jelas di log lalu berhenti dengan tenang.
        print(f"[konfigurasi] {problem}", file=sys.stderr)
        if check_only:
            write_output(False)
        return

    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    allowed = allowed_chats()

    # --- Mode WEBHOOK -------------------------------------------------------
    # Dipicu repository_dispatch dari Cloudflare Worker: pesannya sudah dikirim
    # lewat environment, jadi tidak perlu polling sama sekali. Ini jalur utama
    # sekarang — balasan datang beberapa menit setelah user mengetik, bukan
    # menunggu cron GitHub yang bisa telat berjam-jam.
    payload_chat = os.environ.get("TG_CHAT_ID", "").strip()
    payload_text = os.environ.get("TG_TEXT", "").strip()
    payload_photo = os.environ.get("TG_PHOTO_FILE_ID", "").strip() or None
    if payload_chat and (payload_text or payload_photo):
        if payload_chat not in allowed:      # pertahanan berlapis (Worker juga menyaring)
            print(f"[webhook] chat tak terdaftar, diabaikan: {payload_chat}", file=sys.stderr)
            return
        jenis = "foto" if payload_photo else "teks"
        print(f"[webhook] {jenis} dari {payload_chat}: {payload_text[:70]!r}", file=sys.stderr)
        process(token, payload_chat, payload_text, payload_photo)
        return

    # --- Mode POLLING (cadangan manual) -------------------------------------
    updates = fetch_updates(token)

    if check_only:
        # Cuma ngintip — JANGAN ack, biar run berikutnya masih lihat pesannya.
        write_output(bool(actionable_messages(updates, allowed)))
        return

    if not updates:
        print("[run] tidak ada update.")
        return

    jobs = actionable_messages(updates, allowed)
    if not jobs:
        # Tidak ada pesan yang bisa diproses: ack semua supaya antrean tidak menumpuk.
        fetch_updates(token, offset=max(u["update_id"] for u in updates) + 1)
        print("[run] tidak ada pesan yang bisa diproses.")
        return

    # Batasi jumlah pekerjaan per run supaya total waktu tetap di bawah timeout job.
    # Sisanya TIDAK di-ack, jadi tetap mengantre dan dikerjakan run berikutnya.
    batch = jobs[:MAX_JOBS_PER_RUN]
    fetch_updates(token, offset=batch[-1][0] + 1)   # ack sampai pekerjaan terakhir yang diproses

    sisa = len(jobs) - len(batch)
    print(f"[run] memproses {len(batch)} pesan"
          + (f" ({sisa} sisanya menunggu run berikutnya)." if sisa else "."))
    for _, chat_id, text, photo_id, balas, pdf in batch:
        process(token, chat_id, text, photo_id, balas, pdf)


if __name__ == "__main__":
    # Perintah pemeliharaan sekali jalan, sebelum alur normal.
    if "--bersihkan-id" in sys.argv:
        bersihkan_id()
        sys.exit(0)
    main()
