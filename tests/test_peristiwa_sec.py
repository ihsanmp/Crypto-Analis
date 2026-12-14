import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "cloud"))
import peristiwa_sec as ps  # noqa: E402

REC = {"form": ["8-K", "10-Q", "8-K", "8-K", "8-K"],
       "filingDate": ["2026-12-01", "2026-11-20", "2026-11-05", "2026-10-01", "2026-07-01"],
       "items": ["5.02,9.01", "", "2.02,9.01", "4.02", "3.01"],
       "accessionNumber": ["0001-26-000001", "x", "0001-26-000002", "0001-26-000003",
                           "0001-26-000004"]}


def test_hanya_8k_dalam_jendela_dan_yang_penting_ditandai():
    r = ps.ringkas_filing(REC, 320193, date(2026, 12, 14))
    assert [b["tanggal"] for b in r] == ["2026-12-01", "2026-11-05", "2026-10-01"]
    assert r[0]["PENTING"] and "pergantian direksi" in r[0]["peristiwa"][0]
    assert "tautan" in r[0] and "/320193/" in r[0]["tautan"]
    assert not r[1].get("PENTING")                        # 2.02 earnings: bukan di sini
    assert "restatement" in r[2]["peristiwa"][0] and r[2]["PENTING"]
    # 9.01 (lampiran) tidak dihitung sebagai peristiwa
    assert all("item 9.01" not in p for b in r for p in b["peristiwa"])
