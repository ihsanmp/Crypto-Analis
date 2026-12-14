"""Peristiwa MATERIAL resmi emiten (SEC 8-K) dalam 90 hari terakhir — untuk analisa saham.

Pola pemantau 8-K dari trader-news (Jakeschincariol/day-trader-skill, MIT): setiap 8-K
memuat nomor item yang menyatakan JENIS peristiwanya — pergantian direksi (5.02), restatement
(4.02), akuisisi (2.01), delisting (3.01). Berita bisa terlambat atau salah tafsir; 8-K adalah
pengumuman resmi emitennya sendiri, dan sinyal risiko seperti 4.02 sering tidak muncul di
judul berita sama sekali.

Sumber: data.sec.gov/submissions (SEC EDGAR, gratis; wajib kontak di User-Agent lewat secret
SEC_CONTACT). Hanya emiten bursa AS.

    python cloud/peristiwa_sec.py NVDA
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import seckontak  # noqa: E402

ITEM_8K = {
    "1.01": "perjanjian material", "1.02": "perjanjian material berakhir",
    "1.03": "KEBANGKRUTAN", "1.05": "insiden keamanan siber",
    "2.01": "akuisisi/penjualan aset", "2.02": "hasil keuangan (earnings)",
    "2.03": "utang baru", "2.04": "PERCEPATAN UTANG (default)",
    "2.05": "biaya restrukturisasi", "2.06": "PENURUNAN NILAI aset",
    "3.01": "PEMBERITAHUAN DELISTING", "3.02": "penjualan saham tak terdaftar",
    "3.03": "perubahan hak pemegang saham", "4.01": "pergantian auditor",
    "4.02": "LAPORAN KEUANGAN LAMA TIDAK LAGI BISA DIANDALKAN (restatement)",
    "5.01": "perubahan pengendali", "5.02": "pergantian direksi/pejabat",
    "5.03": "perubahan anggaran dasar/tahun buku", "5.07": "hasil RUPS",
    "7.01": "pengungkapan Reg FD", "8.01": "peristiwa lain",
}
# Risiko yang mengubah tesis — disebut di RISIKO bila ada. 2.02 (earnings) tidak di sini:
# sudah ditangani earnings.py & reaksi_earnings.py.
PENTING = {"1.03", "1.05", "2.04", "2.06", "3.01", "4.01", "4.02", "5.01", "5.02"}
JENDELA_HARI = 90
MAKS = 8


def ringkas_filing(rec, cik, hari_ini, jendela=JENDELA_HARI):
    batas = (hari_ini - timedelta(days=jendela)).isoformat()
    keluar = []
    for form, tgl, items, nomor in zip(rec.get("form", []), rec.get("filingDate", []),
                                       rec.get("items", []), rec.get("accessionNumber", [])):
        if form not in ("8-K", "8-K/A") or tgl < batas:
            continue
        kode = [i.strip() for i in (items or "").split(",") if i.strip() and i.strip() != "9.01"]
        penting = sorted(set(kode) & PENTING)
        baris = {"tanggal": tgl, "form": form,
                 "peristiwa": [ITEM_8K.get(k, f"item {k}") for k in kode]}
        if penting:
            baris["PENTING"] = True
            baris["tautan"] = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                               f"{nomor.replace('-', '')}/")
        keluar.append(baris)
    keluar.sort(key=lambda b: b["tanggal"], reverse=True)
    return keluar


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticker")
    a = ap.parse_args()
    t = a.ticker.upper().replace("$", "")
    hasil = {"ticker": t, "sumber": "SEC EDGAR 8-K (pengumuman resmi emiten)",
             "jendela_hari": JENDELA_HARI}
    alasan = seckontak.alasan_kosong()
    if alasan:
        hasil["tidak_tersedia"] = alasan
        print(json.dumps(hasil, ensure_ascii=False))
        return
    try:
        import reaksi_earnings
        import stockfund
        cik, _nama, err = stockfund.cari_cik(t)
        if err:
            raise RuntimeError(err)
        d = reaksi_earnings._ambil_json(
            f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json")
    except Exception as e:
        hasil["tidak_tersedia"] = f"{type(e).__name__}: {str(e)[:120]}"
        print(json.dumps(hasil, ensure_ascii=False))
        return
    daftar = ringkas_filing((d.get("filings") or {}).get("recent") or {}, cik,
                            datetime.now(timezone.utc).date())
    penting = [b for b in daftar if b.get("PENTING")]
    hasil.update({
        "jumlah_8k": len(daftar),
        "peristiwa_penting": penting,
        "lainnya": [{k: b[k] for k in ("tanggal", "peristiwa")}
                    for b in daftar if not b.get("PENTING")][:MAKS],
        "cara_pakai": ("Peristiwa PENTING (restatement 4.02, delisting 3.01, default 2.04, "
                       "penurunan nilai 2.06, kebangkrutan 1.03, pergantian direksi 5.02/"
                       "pengendali 5.01, auditor 4.01, insiden siber 1.05) WAJIB disebut di "
                       "RISIKO dengan tanggalnya. Isi detailnya tidak ada di sini — jangan "
                       "mengarang; cari beritanya bila perlu. Kosong = tidak ada 8-K penting "
                       "dalam 90 hari, bukan berarti tanpa risiko."),
    })
    print(json.dumps(hasil, ensure_ascii=False))


if __name__ == "__main__":
    main()
