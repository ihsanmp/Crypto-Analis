"""Rantai bursa: Binance sebagai cadangan, tanpa candle basi dan tanpa memperpendek riwayat."""
import io
import os
import sys
import time
import urllib.error

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cloud"))
import indicators as ind  # noqa: E402

HARI = 86400000


def candle(n, umur=0.5, harga=1.0):
    """n candle harian; yang terakhir dibuka `umur` hari lalu."""
    akhir = time.time() * 1000 - umur * HARI
    return [[int(akhir - (n - 1 - i) * HARI), harga, harga, harga, harga, 1.0] for i in range(n)]


def http(kode):
    return urllib.error.HTTPError("https://contoh", kode, "x", {}, io.BytesIO())


@pytest.fixture
def bursa(monkeypatch):
    """bursa(kraken=..., binance=...): isi = candle, galat, atau fungsi(ticker, interval)."""
    monkeypatch.setattr(ind, "_DEAD", set())
    monkeypatch.setattr(ind, "src_coingecko_ohlc", lambda *a: 1 / 0)
    monkeypatch.setattr(ind, "src_coingecko_chart", lambda *a: 1 / 0)
    panggil = []

    def pasang(**isi):
        def buat(nama, x):
            def f(t, i):
                panggil.append((nama, t, i))
                h = x(t, i) if callable(x) else x
                if isinstance(h, Exception):
                    raise h
                return h
            return f
        monkeypatch.setattr(ind, "EXCHANGES", [(n, buat(n, x)) for n, x in isi.items()])
        return panggil
    return pasang


def test_urutan_dan_alamat(monkeypatch):
    assert [n for n, _ in ind.EXCHANGES] == ["kraken", "binance", "coinbase", "okx"]
    minta = []
    monkeypatch.setattr(ind, "http_json", lambda u: minta.append(u) or
                        [[1, "1", "2", "0.5", "1.5", "9", 0]])
    assert ind.src_binance("BTC", "4h") == [[1, 1.0, 2.0, 0.5, 1.5, 9.0]]
    assert minta[0].startswith("https://data-api.binance.vision/") and "symbol=BTCUSDT" in minta[0]
    ind.src_binance("币安人生", "1d")
    assert minta[1].isascii()


def test_kraken_tetap_dipakai_bila_riwayatnya_cukup(bursa):
    p = bursa(kraken=candle(721), binance=candle(1000))
    assert ind.fetch_base("BTC", None, "1d")[1] == "kraken"
    assert [x[0] for x in p] == ["kraken"], "tidak boleh ada permintaan tambahan"


def test_koin_di_luar_kraken_memakai_binance(bursa):
    bursa(kraken=RuntimeError("Unknown asset pair"), binance=candle(1000), okx=candle(300))
    c, sumber, mutu, err = ind.fetch_base("LUNC", None, "1d")
    assert (len(c), sumber, mutu, err) == (1000, "binance", "native", None)


@pytest.mark.parametrize("umur", [466.7, 1039.7, 4])
def test_candle_basi_ditolak(bursa, umur):
    """MKR & XMR di Binance: HTTP 200, 1.000 candle, tapi berhenti bertahun-tahun lalu."""
    bursa(kraken=RuntimeError("x"), binance=candle(1000, umur), okx=candle(300, harga=7.0))
    c, sumber, _, _ = ind.fetch_base("XMR", None, "1d")
    assert sumber == "okx" and c[-1][4] == 7.0


def test_hanya_ada_data_basi_berarti_gagal_dan_alasannya_disebut(bursa):
    bursa(kraken=RuntimeError("x"), binance=candle(1000, 466.7))
    c, sumber, _, err = ind.fetch_base("MKR", None, "1d")
    assert c is None and sumber is None and "data basi (candle terakhir 467 hari lalu)" in err
    assert ind.mingguan_cadangan("MKR", None, "kraken", 0) is None


def test_listing_baru_tidak_menggantikan_riwayat_yang_lebih_panjang(bursa):
    bursa(kraken=RuntimeError("x"), binance=candle(93), coinbase=candle(250), okx=candle(180))
    c, sumber, _, _ = ind.fetch_base("BARU", None, "1d")
    assert (len(c), sumber) == (250, "coinbase")


def test_pasangan_yang_tidak_ada_tidak_mematikan_bursa(bursa):
    """Dulu satu koin tak dikenal membuat Kraken dilewati untuk semua koin berikutnya."""
    bursa(kraken=lambda t, i: candle(721) if t == "BTC" else RuntimeError("Unknown asset pair"),
          binance=lambda t, i: http(400))
    assert ind.fetch_base("ANEH", None, "1d")[0] is None
    assert ind.fetch_base("BTC", None, "1d")[1] == "kraken"


@pytest.mark.parametrize("galat", [http(451), http(503), urllib.error.URLError("x"), TimeoutError()])
def test_bursa_yang_terblokir_tidak_dicoba_lagi(bursa, galat):
    p = bursa(kraken=galat, binance=candle(1000))
    for tf in ("1d", "4h"):
        assert ind.fetch_base("BTC", None, tf)[1] == "binance"
    assert [x[0] for x in p].count("kraken") == 1
