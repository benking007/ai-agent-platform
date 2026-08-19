import core.db as db_mod
from services import paper_trade


def test_close_external_position_supports_partial_close(temp_db, monkeypatch):
    db_mod.init_db(temp_db)
    monkeypatch.setattr(paper_trade, "get_connection", lambda: db_mod.get_connection(temp_db))

    run_id = paper_trade.create_strategy_run(
        "2026-07-22",
        {"core": [], "watch": [], "report_path": None},
        strategy_name="redk-short-wave",
        strategy_version="test",
    )
    created = paper_trade.import_external_position(
        strategy_name="redk-short-wave",
        strategy_version="test",
        trade_date="2026-07-22",
        symbol="600001",
        stock_name="测试股票",
        buy_price=10.0,
        quantity=100,
        run_id=run_id,
    )
    position_id = created["position_id"]

    partial = paper_trade.close_external_position(
        position_id,
        sell_price=11.0,
        quantity=40,
        close_reason="止盈1 [redk_tp1_done]",
    )
    assert partial["partial_closed"] is True
    assert partial["remaining_quantity"] == 60

    conn = db_mod.get_connection(temp_db)
    try:
        pos = conn.execute("SELECT status, quantity, remark FROM paper_positions WHERE id = ?", (position_id,)).fetchone()
        sell_trade = conn.execute("SELECT quantity, amount, remark FROM paper_trades WHERE position_id = ? AND side = ? ORDER BY id DESC LIMIT 1", (position_id, "sell")).fetchone()
        assert pos["status"] == "open"
        assert pos["quantity"] == 60
        assert "redk_tp1_done" in pos["remark"]
        assert sell_trade["quantity"] == 40
        assert sell_trade["amount"] == 440.0
    finally:
        conn.close()

    full = paper_trade.close_external_position(
        position_id,
        sell_price=12.0,
        close_reason="止盈2",
    )
    assert full["closed"] is True
    assert full["sell_quantity"] == 60

    conn = db_mod.get_connection(temp_db)
    try:
        pos = conn.execute("SELECT status, quantity, sell_amount FROM paper_positions WHERE id = ?", (position_id,)).fetchone()
        assert pos["status"] == "closed"
        assert pos["quantity"] == 60
        assert pos["sell_amount"] == 720.0
    finally:
        conn.close()
