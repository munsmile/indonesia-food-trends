import os
import tempfile
from datetime import date, timedelta

import numpy as np
import pytest

os.environ["IDFT_DATA_DIR"] = tempfile.mkdtemp()

from idft import db  # noqa: E402
from idft.analysis import analyze_week  # noqa: E402
from idft.food_filter import classify, match_keyword  # noqa: E402

WEEK_END = date(2026, 12, 20)
KWS = [{"id": i, "name": i.title(), "category": "main", "terms": [i], "exclude": []}
       for i in ("flat", "both", "onlywiki", "spiky", "falling")]


@pytest.fixture(scope="module")
def table():
    rng = np.random.default_rng(0)
    conn = db.connect()
    rows = []
    start = WEEK_END - timedelta(days=80)
    for d in range(81):
        day = start + timedelta(days=d)
        this_week = day > WEEK_END - timedelta(days=7)
        noise = lambda base: base * (1 + rng.normal(0, 0.05))  # noqa: E731
        rows += [
            (day, "google_trends", "flat", "interest", noise(50)),
            (day, "wikipedia", "flat", "views", noise(100)),
            (day, "news", "flat", "articles", 2),
            (day, "google_trends", "both", "interest", noise(40) * (2 if this_week else 1)),
            (day, "news", "both", "articles", 6 if this_week else 2),
            (day, "wikipedia", "onlywiki", "views", noise(60) * (2 if this_week else 1)),
            (day, "google_trends", "onlywiki", "interest", noise(30)),
            (day, "google_trends", "spiky", "interest", 200 if day == WEEK_END - timedelta(days=2) else noise(30)),
            (day, "google_trends", "falling", "interest", noise(60) * (0.4 if this_week else 1)),
            (day, "wikipedia", "falling", "views", noise(80) * (0.4 if this_week else 1)),
        ]
    db.upsert_daily(conn, rows)
    conn.commit()
    t = analyze_week(conn, WEEK_END, KWS).set_index("keyword")
    conn.close()
    return t


def test_signals(table):
    assert table.loc["both", "signal"] == "strong_up"
    assert table.loc["onlywiki", "signal"] == "weak_up"
    assert table.loc["flat", "signal"] == "flat"
    assert table.loc["spiky", "signal"] == "spike"
    assert table.loc["falling", "signal"] == "strong_down"


def test_index_and_rank(table):
    assert table["rank"].min() == 1
    assert table.loc["both", "momentum"] > 0.5
    assert table.loc["spiky", "peak_day"] == (WEEK_END - timedelta(days=2)).isoformat()


def test_food_filter():
    assert match_keyword("Resep Nasi Goreng Kampung enak") == "nasi-goreng"
    assert match_keyword("Soto ayam lamongan") == "soto-ayam"
    assert match_keyword("Mental tempe pemain timnas") is None
    assert classify("Resep cromboloni viral")[0]
    assert not classify("Hasil Liga Inggris tadi malam")[0]


def test_news_term_overlap():
    from idft.collectors.news import _belongs
    from idft.config import keyword_map
    k = keyword_map()
    assert not _belongs("6 Tempat Makan Pecel Lele Enak di Bandung", k["pecel"])
    assert _belongs("6 Tempat Makan Pecel Lele Enak di Bandung", k["pecel-lele"])
    assert _belongs("Sambal pecel khas Madiun", k["pecel"])
    assert not _belongs("Soto Ayam Lamongan", k["soto"])
    assert not _belongs("Jalan Pacu Rendang Majalengka Rusak", k["rendang"])
