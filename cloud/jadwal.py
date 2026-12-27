"""Jadwal rilis RESMI + angka aktual NFP/PPI — semuanya tanpa kunci API.

Kenapa ini perlu padahal kalender.py sudah ada: kalender.py bersandar pada feed Forex
Factory, yang TIDAK RESMI, berbatas laju ketat, dan pernah berpindah host. Untuk aturan
"jangan masuk menjelang rilis berdampak kuat", tanggalnya sebaiknya datang dari penerbitnya
sendiri. Feed FF tetap dipakai untuk KONSENSUS — itu yang tidak diterbitkan BLS maupun Fed.

Tiga sumber, semuanya gratis dan tanpa pendaftaran:

  - bls.ics                    jadwal rilis resmi BLS (Employment Situation/NFP, CPI, PPI)
  - api.bls.gov v1             angka aktual; tanpa kunci dibatasi 25 permintaan/hari
  - federalreserve.gov         tanggal rapat FOMC, termasuk penanda rapat berproyeksi

LINGKUPNYA SEMPIT DENGAN SENGAJA: berkas ini TIDAK menghitung kejutan. Ketiga sumber di
atas memang tidak menyimpan konsensus historis, tapi itu bukan lagi jalan buntu — konsensus
pasar sejak 2010 tersedia lewat riwayat SoSoValue, dan kejutan FOMC lewat seri SF Fed.
Keduanya diolah kejutan.py, bukan di sini.

Yang harus dijaga: "perubahan terhadap bulan lalu" pada nilai_terbaru BUKAN kejutan terhadap
ekspektasi. Yang menggerakkan harga adalah selisih terhadap konsensus.

Pemakaian:
    python cloud/jadwal.py
    python cloud/jadwal.py --ringkas
"""

import argparse
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(BASE_DIR, "data", "jadwal_cache.json")
CACHE_UMUR = 12 * 3600

ICS_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FED_URL = "https://www.federalreserve.gov/json/calendar.json"
BLS_API = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
UA = {"User-Agent": "Crypto-Analis Research bot"}
TIMEOUT = 45

# Hanya rilis yang benar-benar menggerakkan pasar. Sisanya (JOLTS regional dll) diabaikan
# supaya keluarannya tidak membengkak jadi daftar puluhan acara.
ACARA_PENTING = {
    "employment situation": "NFP (Employment Situation)",
    "consumer price index": "CPI",
    "producer price index": "PPI",
}

SERI_BLS = {
    "NFP": ("CES0000000001", "level total nonfarm, ribuan pekerja, SA"),
    "PPI": ("WPSFD4", "PPI Final Demand, indeks, SA"),
}


def _muat_cache():
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _simpan_cache(c):
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
    except Exception as e:
        print(f"[jadwal] gagal menyimpan cache: {e}")


def _ambil(kunci, url, data=None, headers=None, paksa=False, urai=None):
    """Ambil dengan cache 12 jam. Return (teks, dari_cache, error).

    `urai` meringkas isinya SEBELUM disimpan, karena cache ini ikut ter-commit.
    """
    cache = _muat_cache()
    simpan = cache.get(kunci) or {}
    if not paksa and simpan.get("teks") and time.time() - simpan.get("waktu", 0) < CACHE_UMUR:
        return simpan["teks"], True, None
    try:
        h = dict(UA)
        if headers:
            h.update(headers)
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h),
                                    timeout=TIMEOUT) as r:
            teks = r.read().decode(errors="replace")
        if urai:
            teks = urai(teks)
    except Exception as e:
        kode = getattr(e, "code", None)
        pesan = f"{type(e).__name__}" + (f" {kode}" if kode else "")
        if simpan.get("teks"):
            return simpan["teks"], True, f"{pesan} (pakai cache lama)"
        return None, False, pesan
    cache[kunci] = {"teks": teks, "waktu": time.time()}
    _simpan_cache(cache)
    return teks, False, None


def rilis_bls(paksa=False):
    """Jadwal rilis RESMI dari kalender ICS milik BLS."""
    teks, dari_cache, err = _ambil("bls_ics", ICS_URL, paksa=paksa)
    teks = teks or ""

    # Format ICS: pasangan DTSTART/SUMMARY di dalam blok VEVENT.
    acara = []
    hari_ini = datetime.now(timezone.utc).date()
    for blok in teks.split("BEGIN:VEVENT")[1:]:
        m_t = re.search(r"DTSTART[^:]*:(\d{8})", blok)
        m_s = re.search(r"SUMMARY:(.+)", blok)
        if not (m_t and m_s):
            continue
        judul = m_s.group(1).strip()
        cocok = next((label for kunci, label in ACARA_PENTING.items()
                      if kunci in judul.lower()), None)
        if not cocok:
            continue
        try:
            tgl = datetime.strptime(m_t.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if tgl < hari_ini:
            continue
        acara.append({"acara": cocok, "tanggal": tgl.isoformat(),
                      "hari_lagi": (tgl - hari_ini).days})
    tambahan, galat_fred = rilis_fred({a["acara"] for a in acara})
    acara += tambahan
    tabel = rilis_tabel({a["acara"] for a in acara})
    acara = sorted(acara + tabel, key=lambda x: x["tanggal"])
    if not acara and err:
        return {"tidak_tersedia": err}

    hasil = {"berikutnya": acara[:6], "dari_cache": dari_cache,
             "sumber": "kalender ICS resmi BLS (bls.gov/schedule)"
                       + (" + jadwal rilis FRED" if tambahan else "")
                       + (" + jadwal resmi OMB 2027" if tabel else "")}
    kosong = [a for a in RILIS_FRED if a not in {x["acara"] for x in acara}]
    if kosong and not galat_fred:
        # Versi pertama menyuruh model berkata "belum terbit". Itu keliru: berkas ICS BLS hanya
        # memuat tahun berjalan, sedangkan halaman jadwal 2027-nya sudah terbit sejak Oktober.
        hasil["tanggal_tidak_ditemukan"] = (
            ", ".join(kosong) + ": tidak ada di sumber bot, dan itu BUKAN berarti belum terbit. "
            "Arahkan ke bls.gov/schedule atau bea.gov; JANGAN menebak tanggalnya.")
    if galat_fred and kosong:
        hasil["tidak_lengkap"] = (f"{galat_fred}: tanggal yang tidak ada di sini BUKAN berarti "
                                  "tidak ada rilis")
    if err:
        hasil["peringatan"] = err
    dekat = [a for a in acara[:6] if a["hari_lagi"] <= 2]
    if dekat:
        hasil["peringatan_rilis_dekat"] = (
            f"{dekat[0]['acara']} kurang dari 3 hari lagi ({dekat[0]['tanggal']}) — "
            "gap risk tinggi. Untuk yang BELUM punya posisi, bias default TUNGGU DULU.")
    return hasil


JADWAL_TABEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data",
                            "jadwal_resmi_2027.json")


def rilis_tabel(sudah_ada=()):
    """Rilis berikutnya dari jadwal resmi OMB, hanya untuk acara yang BLS & FRED tidak punya."""
    try:
        with open(JADWAL_TABEL, encoding="utf-8") as f:
            tabel = json.load(f)["rilis"]
    except (OSError, ValueError, KeyError):
        return []
    hari_ini = datetime.now(timezone.utc).date()
    keluar = []
    for acara, tanggal in tabel.items():
        nanti = [t for t in tanggal if t >= hari_ini.isoformat()]
        if nanti and acara not in sudah_ada:
            tgl = datetime.strptime(nanti[0], "%Y-%m-%d").date()
            keluar.append({"acara": acara, "tanggal": nanti[0],
                           "hari_lagi": (tgl - hari_ini).days, "dari": "OMB"})
    return keluar


_HARI = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def waktu_utc(tanggal, jam_et="08:30"):
    """"2027-01-13" 08:30 ET -> datetime UTC. Musim panas AS dihitung sendiri (Minggu ke-2 Maret
    s/d Minggu ke-1 November) karena Windows tidak punya tzdata."""
    t = datetime.strptime(f"{tanggal} {jam_et}", "%Y-%m-%d %H:%M")

    def minggu_ke(bulan, ke):
        satu = datetime(t.year, bulan, 1)
        return satu + timedelta(days=(6 - satu.weekday()) % 7 + 7 * (ke - 1), hours=2)
    panas = minggu_ke(3, 2) <= t < minggu_ke(11, 1)
    return (t + timedelta(hours=4 if panas else 5)).replace(tzinfo=timezone.utc)


def jam_wib(tanggal, jam_et="08:30"):
    """"2027-01-13" 08:30 ET -> "Rabu 13 Jan 2027 20:30 WIB"."""
    w = waktu_utc(tanggal, jam_et) + timedelta(hours=7)
    return f"{_HARI[w.weekday()]} {w.day} {_BULAN[w.month - 1]} {w.year} {w:%H:%M} WIB"


def baris_jadwal(bls, rapat):
    """Rilis berikutnya tiap indikator, siap baca, jam WIB dihitung kode. "" kalau kosong."""
    baris, terlihat = [], set()
    for a in bls.get("berikutnya") or []:
        if a["acara"] in terlihat:
            continue
        terlihat.add(a["acara"])
        t = datetime.strptime(a["tanggal"], "%Y-%m-%d")
        lalu = t.replace(day=1) - timedelta(days=1)
        baris.append((a["tanggal"], f"- {a['acara']}, data {_BULAN[lalu.month - 1]} {lalu.year}: "
                      f"{jam_wib(a['tanggal'])} (08:30 ET) · {a['hari_lagi']} hari lagi"))
    for r in (rapat.get("berikutnya") or [])[:1]:
        baris.append((r["tanggal_keputusan"], f"- FOMC, keputusan suku bunga: "
                      f"{jam_wib(r['tanggal_keputusan'], '14:00')} (14:00 ET tanggal "
                      f"{r['tanggal_keputusan']}) · {r['hari_lagi']} hari lagi · "
                      + ("dengan" if r["disertai_proyeksi_ekonomi"] else "tanpa")
                      + " proyeksi ekonomi"))
    baris = [b for _, b in sorted(baris)]
    for k in ("tanggal_tidak_ditemukan", "tidak_lengkap"):
        if bls.get(k) and baris:
            baris.append(f"Catatan: {bls[k]}")
    return "\n".join(baris)


# Release id FRED (dicek di fred.stlouisfed.org/release?rid=..., 22 Des 2026).
RILIS_FRED = {"NFP (Employment Situation)": 50, "CPI": 10, "PPI": 46,
              "PCE (Personal Income and Outlays)": 54}


# Dipakai hanya saat kalender pekan depan Forex Factory belum terbit (404 pada 26 Des 2026).
RILIS_FRED_LAIN = {"Unemployment Claims": 180, "JOLTS Job Openings": 192, "GDP": 53,
                   "Retail Sales": 9, "ADP Employment Change": 194}
_JAM_ET = {"JOLTS Job Openings": "10:00", "ADP Employment Change": "08:15", "FOMC": "14:00"}
_DAMPAK_SEDANG = {"Unemployment Claims", "JOLTS Job Openings", "ADP Employment Change"}


def _urai_fed(teks):
    """Risalah FOMC, pidato Ketua The Fed, dan hari libur dari kalender The Fed (JSON).

    Berkas aslinya 570 KB dan mulai dari 2012, jadi hanya yang belum lewat yang disimpan.
    Pejabat selain Ketua dilewati: Forex Factory pun menandai pidatonya berdampak rendah.
    """
    batas = (datetime.now(timezone.utc).date() - timedelta(days=2)).isoformat()
    keluar = {"acara": [], "libur": []}
    for e in json.loads(teks.lstrip("\ufeff"))["events"]:
        judul = html.unescape(e.get("title") or "")
        libur = re.match(r"Holiday - (.+)", judul)
        if judul == "FOMC Minutes":
            nama = "FOMC Meeting Minutes"
        elif e.get("type") in ("Speeches", "Testimony") and re.search(
                r"(?<!Vice )\bChair(?:man|woman)?\b", judul):
            nama = ("Kesaksian" if e["type"] == "Testimony" else "Pidato") + " Ketua The Fed"
        elif not libur:
            continue
        m = re.match(r"(\d{1,2}):(\d\d) ([ap])", e.get("time") or "")
        for hari in re.findall(r"\d+", e.get("days") or ""):
            tgl = f"{e.get('month')}-{int(hari):02d}"
            if tgl < batas:
                continue
            if libur:
                keluar["libur"].append({"tanggal": tgl, "nama": libur.group(1).strip()})
            elif m:
                jam = int(m.group(1)) % 12 + 12 * (m.group(3) == "p")
                keluar["acara"].append({"acara": nama, "tanggal": tgl,
                                        "jam": f"{jam:02d}:{m.group(2)}"})
    return json.dumps(keluar)


def acara_fed():
    """{"acara", "libur"} dari kalender resmi The Fed; None bila tidak terbaca."""
    teks, _, _ = _ambil("fed_kalender", FED_URL, urai=_urai_fed)
    return json.loads(teks) if teks else None


def rilis_resmi(awal, akhir, lain=True, diperiksa=None):
    """Rilis AS dari sumber RESMI saja (BLS, BEA, The Fed, FRED) dengan awal <= tanggal <= akhir.

    Bentuknya sama dengan kalender.kalender_rilis()["rilis"], tanpa konsensus: sumber resmi
    tidak menerbitkan konsensus, dan angka itu tidak boleh dikarang. `lain=False`: hanya NFP,
    CPI, PPI, PCE, FOMC, dan acara The Fed. `diperiksa` (list) diisi nama rilis yang jadwalnya memang terbaca,
    supaya "tidak ada di daftar" bisa dibedakan dari "tidak sempat dicek".
    """
    acara = list(rilis_bls().get("berikutnya") or [])
    acara += [{"acara": "FOMC", "tanggal": r["tanggal_keputusan"]}
              for r in fomc().get("berikutnya") or []]
    if lain:
        acara += rilis_fred(peta=RILIS_FRED_LAIN)[0]
    if diperiksa is not None:
        diperiksa += dict.fromkeys(a["acara"] for a in acara)
    # Run 51826886060: risalah FOMC 30 Des tidak disebut, padahal berdampak tinggi.
    fed = acara_fed()
    if fed:
        acara += fed["acara"]
        if diperiksa is not None:
            diperiksa.append("risalah FOMC")
    keluar = []
    for a in acara:
        if not awal.isoformat() <= a["tanggal"] <= akhir.isoformat():
            continue
        nama = a["acara"]
        keluar.append({
            "nama": "Keputusan FOMC" if nama == "FOMC" else nama,
            "mata_uang": "USD", "waktu": waktu_utc(
                a["tanggal"], a.get("jam") or _JAM_ET.get(nama, "08:30")).isoformat(), "dampak": "sedang" if nama in _DAMPAK_SEDANG else "tinggi",
            "konsensus": None, "sebelumnya": None, "aktual": None, "resmi": True})
    return sorted(keluar, key=lambda x: x["waktu"])


def rilis_fred(sudah_ada=(), peta=None):
    """Tanggal rilis dari FRED untuk acara yang belum ada di kalender BLS. (daftar, galat).

    Kalender ICS BLS hanya memuat tahun berjalan: 22 Des 2026 isinya habis di 30 Desember,
    sehingga NFP dan CPI Januari hilang dari semua analisa. PCE memang bukan rilis BLS.
    Galat tidak pernah memuat URL, karena URL-nya memuat kunci.
    """
    kunci = os.environ.get("FRED_API_KEY", "").strip()
    if not kunci:
        return [], "FRED_API_KEY kosong"
    hari_ini = datetime.now(timezone.utc).date()
    keluar, galat = [], None
    for acara, rid in (peta or RILIS_FRED).items():
        if acara in sudah_ada:
            continue
        url = "https://api.stlouisfed.org/fred/release/dates?" + urllib.parse.urlencode({
            "release_id": rid, "api_key": kunci, "file_type": "json", "sort_order": "asc",
            "realtime_start": hari_ini.isoformat(), "realtime_end": "9999-12-31",
            "include_release_dates_with_no_data": "true", "limit": 2})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA),
                                        timeout=20) as r:
                data = json.loads(r.read().decode())
        except Exception as e:
            kode = getattr(e, "code", None)
            galat = f"FRED {type(e).__name__}" + (f" {kode}" if kode else "")
            continue
        for d in data.get("release_dates") or []:
            try:
                tgl = datetime.strptime(d["date"], "%Y-%m-%d").date()
            except (KeyError, ValueError):
                continue
            if tgl >= hari_ini:
                keluar.append({"acara": acara, "tanggal": tgl.isoformat(),
                               "hari_lagi": (tgl - hari_ini).days, "dari": "FRED"})
    return keluar, galat


def fomc(paksa=False):
    """Tanggal rapat FOMC. Tanda bintang di situs = rapat disertai proyeksi ekonomi."""
    teks, dari_cache, err = _ambil("fomc", FOMC_URL, paksa=paksa)
    if err and not teks:
        return {"tidak_tersedia": err}

    BULAN = {b: i for i, b in enumerate(
        ["January", "February", "March", "April", "May", "June", "July", "August",
         "September", "October", "November", "December"], 1)}
    hari_ini = datetime.now(timezone.utc).date()
    rapat = []

    # Halaman dikelompokkan per tahun; tahunnya HARUS diambil dari judul kelompok, bukan
    # ditebak dari tanggal sekarang — halaman memuat tahun lalu sampai tahun depan.
    potong = re.split(r"(\d{4})\s+FOMC Meetings", teks)
    for i in range(1, len(potong) - 1, 2):
        try:
            tahun = int(potong[i])
        except ValueError:
            continue
        blok = potong[i + 1]
        bulan = re.findall(r'fomc-meeting__month[^"]*">\s*<strong>([^<]+)</strong>', blok)
        hari = re.findall(r'fomc-meeting__date[^"]*">\s*([^<]+?)\s*<', blok)
        for b, h in zip(bulan, hari):
            nama_bulan = b.strip().split("/")[0].strip()
            if nama_bulan not in BULAN:
                continue
            proyeksi = "*" in h
            # "27-28" -> keputusan keluar pada hari TERAKHIR rapat.
            angka = re.findall(r"\d{1,2}", h)
            if not angka:
                continue
            try:
                tgl = datetime(tahun, BULAN[nama_bulan], int(angka[-1]),
                               tzinfo=timezone.utc).date()
            except ValueError:
                continue
            if tgl >= hari_ini:
                rapat.append({"tanggal_keputusan": tgl.isoformat(),
                              "hari_lagi": (tgl - hari_ini).days,
                              "disertai_proyeksi_ekonomi": proyeksi})
    rapat.sort(key=lambda x: x["tanggal_keputusan"])
    # Halaman memuat beberapa tahun sekaligus; duplikat mungkin muncul dari tabel ringkasan.
    unik, terlihat = [], set()
    for r in rapat:
        if r["tanggal_keputusan"] not in terlihat:
            terlihat.add(r["tanggal_keputusan"])
            unik.append(r)

    hasil = {"berikutnya": unik[:4], "dari_cache": dari_cache,
             "sumber": "federalreserve.gov/monetarypolicy/fomccalendars.htm",
             "catatan": ("Rapat berproyeksi ekonomi (dot plot) biasanya bergerak lebih besar "
                         "daripada rapat biasa. Tanggal di sini adalah hari KEPUTUSAN.")}
    if err:
        hasil["peringatan"] = err
    return hasil


def nilai_terbaru(paksa=False):
    """Angka aktual NFP & PPI langsung dari BLS. Tanpa kunci: 25 permintaan/hari."""
    tahun = datetime.now(timezone.utc).year
    badan = json.dumps({"seriesid": [s for s, _ in SERI_BLS.values()],
                        "startyear": str(tahun - 1), "endyear": str(tahun)}).encode()
    teks, dari_cache, err = _ambil("bls_nilai", BLS_API, data=badan,
                                   headers={"Content-Type": "application/json"}, paksa=paksa)
    if err and not teks:
        return _nilai_dari_fred(f"BLS: {err}")
    try:
        data = json.loads(teks)
    except ValueError:
        return _nilai_dari_fred("BLS: balasan bukan JSON")
    if data.get("status") != "REQUEST_SUCCEEDED":
        # Penolakan BLS datang sebagai HTTP 200, jadi _ambil() telanjur menyimpannya: 12 jam
        # berikutnya semua analisa memakai penolakan yang sama. Dibuang, lalu FRED dipakai
        # (seri dan angkanya sama; jatah BLS tanpa kunci dihitung per IP yang dipakai bersama).
        cache = _muat_cache()
        if cache.pop("bls_nilai", None) is not None:
            _simpan_cache(cache)
        return _nilai_dari_fred(f"BLS: {data.get('status')}")

    per_id = {s.get("seriesID"): (s.get("data") or [])
              for s in (data.get("Results") or {}).get("series", [])}
    return _susun_nilai(per_id, {
        "dari_cache": dari_cache,
        "sumber": "api.bls.gov v1 (tanpa kunci, 25 permintaan/hari)"})


_FRED_BLS = {"CES0000000001": "PAYEMS", "WPSFD4": "PPIFIS"}   # seri BLS yang sama di FRED
_BULAN_EN = ("January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December")


def _nilai_dari_fred(sebab):
    import fred
    mulai = (datetime.now(timezone.utc) - timedelta(days=200)).date().isoformat()
    per_id, galat = {}, []
    for sid, kode in _FRED_BLS.items():
        data, err = fred.seri(kode, mulai)
        if not data:
            galat.append(f"{kode} {err}")
            continue
        per_id[sid] = [{"value": v, "periodName": _BULAN_EN[int(t[5:7]) - 1], "year": t[:4]}
                       for t, v in reversed(data)]
    if not per_id:
        return {"tidak_tersedia": f"{sebab}; cadangan FRED: " + "; ".join(galat)}
    return _susun_nilai(per_id, {"dari_cache": False,
                                 "sumber": f"FRED (cadangan, {sebab}); seri dan angka BLS"})


def _susun_nilai(per_id, hasil):
    for nama, (sid, arti) in SERI_BLS.items():
        titik = per_id.get(sid) or []
        if len(titik) < 2:
            hasil[nama] = {"tidak_tersedia": f"data {sid} kosong"}
            continue
        baru, lama = titik[0], titik[1]
        try:
            n_baru, n_lama = float(baru["value"]), float(lama["value"])
        except (KeyError, ValueError):
            hasil[nama] = {"tidak_tersedia": "nilai tidak terbaca"}
            continue
        # "arti" dibuang --ringkas; satuannya wajib ikut supaya 158858 tidak dibaca
        # sebagai dolar atau persen.
        item = {"seri": sid, "satuan": arti,
                "periode": f"{baru.get('periodName')} {baru.get('year')}",
                "nilai": n_baru}
        if nama == "NFP":
            item["perubahan_ribu_pekerja"] = round(n_baru - n_lama)
        else:
            item["perubahan_mom_persen"] = round((n_baru - n_lama) / n_lama * 100, 2)
        hasil[nama] = item
    return hasil


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paksa", action="store_true", help="abaikan cache")
    ap.add_argument("--ringkas", action="store_true", help="buang panduan statis")
    ap.add_argument("--baris", action="store_true", help="rilis berikutnya, siap baca, jam WIB")
    args = ap.parse_args()

    if args.baris:
        print(baris_jadwal(rilis_bls(args.paksa), fomc(args.paksa)) or "GAGAL: jadwal kosong")
        return
    keluar = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "rilis_bls": rilis_bls(args.paksa),
        "fomc": fomc(args.paksa),
        "nilai_terbaru": nilai_terbaru(args.paksa),
        # KLAIM DI SINI PERNAH USANG DAN BERTABRAKAN dengan isi brief yang sama: dulu
        # tertulis bahwa studi kejutan NFP/PPI/FOMC mustahil, padahal kejutan.py sudah
        # menyediakan ketiganya di brief yang persis sama. Model menerima perintah yang
        # membantah data yang sedang dipegangnya. Sekarang isinya menunjuk ke sumbernya.
        "lingkup": (
            "Berkas ini memberi JADWAL RESMI dan ANGKA AKTUAL saja — bukan kejutan. "
            "Reaksi menurut arah kejutan ADA dan dihitung terpisah oleh kejutan.py: NFP "
            "dan CPI/PPI dari konsensus pasar tersimpan, FOMC dari seri SF Fed. Pakai "
            "angka dari sana, jangan menyimpulkan arah dari berkas ini."),
        "jebakan": (
            "'Perubahan terhadap bulan lalu' di bagian nilai_terbaru BUKAN kejutan "
            "terhadap ekspektasi. NFP -23 ribu bisa disambut naik kalau konsensus "
            "memperkirakan lebih buruk. Untuk arah, baca keluaran kejutan.py."),
    }
    if args.ringkas:
        from backtest import buang_panduan
        keluar = buang_panduan(keluar)
    print(json.dumps(keluar, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
