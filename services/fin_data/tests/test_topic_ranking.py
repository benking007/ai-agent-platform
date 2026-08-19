from datetime import datetime

from core.db import (
    get_connection,
    init_db,
    list_yp_topic_by_date,
    replace_yp_topic_stocks,
    upsert_yp_topic_daily,
)
from services.topic_ranking import rank_topics
from clients.sources import get_source_handlers


def _seed_topics(db_path, date):
    init_db(db_path)
    ids = upsert_yp_topic_daily(
        [
            {
                "sPlateCode": "BIG",
                "sPlateName": "Large Theme",
                "iConsTotal": 228,
                "driveLogic": "large constituent count",
            },
            {
                "sPlateCode": "SMALL",
                "sPlateName": "Active Theme",
                "iConsTotal": 12,
                "driveLogic": "strong limit-up ratio",
            },
        ],
        date,
        db_path=db_path,
    )
    return [
        {
            "id": ids[0],
            "source_id": "yp_topic",
            "date": date,
            "plate_code": "BIG",
            "plate_name": "Large Theme",
            "cons_total": 228,
        },
        {
            "id": ids[1],
            "source_id": "yp_topic",
            "date": date,
            "plate_code": "SMALL",
            "plate_name": "Active Theme",
            "cons_total": 12,
        },
    ], ids


def _insert_daily_kline(db_path, rows):
    conn = get_connection(db_path)
    try:
        conn.executemany(
            """
            INSERT OR REPLACE INTO daily_kline (
                trade_date, ts_code, code, name, pct_chg, amount, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["trade_date"],
                    row["ts_code"],
                    row["code"],
                    row["name"],
                    row["pct_chg"],
                    row["amount"],
                    datetime.now().isoformat(timespec="seconds"),
                )
                for row in rows
            ],
        )
        conn.commit()
    finally:
        conn.close()


def test_rank_topics_prefers_limit_up_ratio_over_constituent_count(temp_db):
    date = "2026-04-30"
    topics, _ = _seed_topics(temp_db, date)

    ranked = rank_topics(
        topics,
        date,
        db_path=temp_db,
        limit_cpt_data={
            "items": [
                {"ts_code": "BIG", "name": "Large Theme", "up_nums": 0, "cons_nums": 228, "days": 1},
                {"ts_code": "SMALL", "name": "Active Theme", "up_nums": 3, "cons_nums": 12, "days": 3},
            ]
        },
    )

    assert ranked[0]["plate_code"] == "SMALL"
    assert ranked[0]["score"] > ranked[1]["score"]
    assert ranked[0]["factors"]["heat"] == 0.25
    assert "zero_limit_up" in ranked[1]["decay_applied"]
    assert "score" in ranked[0]
    assert "factors" in ranked[0]
    assert "tags" in ranked[0]


def test_list_yp_topic_by_date_uses_daily_kline_fallback(temp_db, monkeypatch):
    monkeypatch.setenv("FIN_DATA_TOPIC_RANKING_FETCH_TUSHARE", "0")
    date = "2026-04-30"
    _, ids = _seed_topics(temp_db, date)
    replace_yp_topic_stocks(
        ids[0],
        date,
        [
            {"code": "000001", "name": "Flat A"},
            {"code": "000002", "name": "Flat B"},
        ],
        db_path=temp_db,
    )
    replace_yp_topic_stocks(
        ids[1],
        date,
        [{"code": "000003", "name": "Limit Up C"}],
        db_path=temp_db,
    )
    _insert_daily_kline(
        temp_db,
        [
            {"trade_date": date, "ts_code": "000001.SZ", "code": "000001", "name": "Flat A", "pct_chg": 2.0, "amount": 100},
            {"trade_date": date, "ts_code": "000002.SZ", "code": "000002", "name": "Flat B", "pct_chg": -1.0, "amount": 100},
            {"trade_date": date, "ts_code": "000003.SZ", "code": "000003", "name": "Limit Up C", "pct_chg": 10.1, "amount": 1000},
        ],
    )

    rows = list_yp_topic_by_date(date, db_path=temp_db, allow_recompute=True)

    assert rows[0]["plate_code"] == "SMALL"
    assert rows[0]["factor_sources"]["heat"] == "yp_topic_stocks_daily_kline"
    assert rows[0]["factors"]["fund"] == 1.0
    assert rows[0]["stocks"][0]["code"] == "000003"


def test_list_yp_topic_by_date_default_uses_fast_path(temp_db, monkeypatch):
    monkeypatch.setenv("FIN_DATA_TOPIC_RANKING_FETCH_TUSHARE", "0")
    date = "2026-04-30"
    _, ids = _seed_topics(temp_db, date)
    replace_yp_topic_stocks(
        ids[1],
        date,
        [{"code": "000003", "name": "Limit Up C"}],
        db_path=temp_db,
    )
    _insert_daily_kline(
        temp_db,
        [
            {"trade_date": date, "ts_code": "000003.SZ", "code": "000003", "name": "Limit Up C", "pct_chg": 10.1, "amount": 1000},
        ],
    )

    rows = list_yp_topic_by_date(date, db_path=temp_db)

    assert rows[0]["plate_code"] == "BIG"
    assert rows[0]["rank"] == 1
    assert "score" not in rows[0]
    assert rows[1]["stocks"][0]["code"] == "000003"


def test_list_yp_topic_by_date_uses_persisted_score(temp_db):
    date = "2026-04-30"
    _seed_topics(temp_db, date)
    conn = get_connection(temp_db)
    try:
        conn.execute(
            """
            UPDATE yp_topic_daily
               SET score=?, factors_json=?, tags_json=?, ranked_at=?
             WHERE plate_code=?
            """,
            (0.1, '{"heat": 0.1}', '[]', "2026-04-30T10:00:00+08:00", "BIG"),
        )
        conn.execute(
            """
            UPDATE yp_topic_daily
               SET score=?, factors_json=?, tags_json=?, ranked_at=?
             WHERE plate_code=?
            """,
            (0.9, '{"heat": 0.9}', '["hot"]', "2026-04-30T10:00:00+08:00", "SMALL"),
        )
        conn.commit()
    finally:
        conn.close()

    rows = list_yp_topic_by_date(date, limit_topics=1, db_path=temp_db)

    assert [r["plate_code"] for r in rows] == ["SMALL"]
    assert rows[0]["rank"] == 1
    assert rows[0]["factors"] == {"heat": 0.9}
    assert rows[0]["tags"] == ["hot"]


def test_yp_topic_latest_uses_persisted_score_without_stocks(temp_db):
    date = "2026-04-30"
    _seed_topics(temp_db, date)
    conn = get_connection(temp_db)
    try:
        conn.execute(
            """
            UPDATE yp_topic_daily
               SET score=?, factors_json=?, tags_json=?, ranked_at=?
             WHERE plate_code=?
            """,
            (0.1, '{"heat": 0.1}', '[]', "2026-04-30T10:00:00+08:00", "BIG"),
        )
        conn.execute(
            """
            UPDATE yp_topic_daily
               SET score=?, factors_json=?, tags_json=?, ranked_at=?
             WHERE plate_code=?
            """,
            (0.9, '{"heat": 0.9}', '["hot"]', "2026-04-30T10:00:00+08:00", "SMALL"),
        )
        conn.commit()
    finally:
        conn.close()

    rows = get_source_handlers("yp_topic")["get_latest"](limit=2, db_path=temp_db)

    assert [r["plate_code"] for r in rows] == ["SMALL", "BIG"]
    assert rows[0]["rank"] == 1
    assert rows[0]["factors"] == {"heat": 0.9}
    assert rows[0]["tags"] == ["hot"]
    assert "stocks" not in rows[0]


def test_yp_topic_latest_falls_back_to_cons_total_without_score(temp_db):
    date = "2026-04-30"
    _seed_topics(temp_db, date)

    rows = get_source_handlers("yp_topic")["get_latest"](limit=1, db_path=temp_db)

    assert [r["plate_code"] for r in rows] == ["BIG"]
    assert rows[0]["rank"] == 1
    assert "score" not in rows[0]
    assert "stocks" not in rows[0]
