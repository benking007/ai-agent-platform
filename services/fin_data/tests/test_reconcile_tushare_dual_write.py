from scripts import reconcile_tushare_dual_write as reconcile


class RecordingCursor:
    def __init__(self, *, missing: int = 0):
        self.missing = missing
        self.executions = []
        self._one = None
        self._many = []

    def execute(self, sql, params):
        self.executions.append((sql, params))
        if sql.startswith("SELECT sample_rows.ts_code"):
            self._many = [
                {"ts_code": "600000.SH", "business_date": "2026-09-02"}
            ]
            return
        self._many = []
        if " AS d0" in sql:
            self._one = {"d0": 0}
        elif "SELECT COUNT(*) AS n" in sql:
            is_missing_count = "c.id IS NULL" in sql and "LEFT JOIN" in sql
            self._one = {"n": self.missing if is_missing_count else 0}
        else:
            raise AssertionError(f"unexpected SQL: {sql}")

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many


def test_adj_factor_uses_sargable_range_and_split_instrument_joins():
    cursor = RecordingCursor()

    result = reconcile.reconcile_pair(
        cursor,
        reconcile._pairs()["adj_factor"],
        start_date="2025-09-02",
        end_date="2026-09-02",
        sample_limit=10,
    )

    sql_text = "\n".join(sql for sql, _ in cursor.executions)
    assert "CASE WHEN" not in sql_text
    assert "STR_TO_DATE(m.trade_date,'%%Y%%m%%d') BETWEEN" not in sql_text
    assert "m.trade_date BETWEEN %s AND %s" in sql_text
    assert "ci.symbol=m.ts_code" in sql_text
    assert "ci.code=m.ts_code" in sql_text
    assert not any(
        sql.startswith("SELECT sample_rows.ts_code")
        for sql, _ in cursor.executions
    )
    assert result["samples"] == []
    assert len(result["instrument_join_branches"]) == 2

    mirror_params = {
        params
        for sql, params in cursor.executions
        if "m.trade_date BETWEEN %s AND %s" in sql
    }
    assert mirror_params == {("20250902", "20260902")}
    canonical_params = {
        params
        for sql, params in cursor.executions
        if "c.trade_date BETWEEN %s AND %s" in sql
    }
    assert canonical_params == {("2025-09-02", "2026-09-02")}


def test_adj_factor_samples_union_branches_only_when_a_diff_exists():
    cursor = RecordingCursor(missing=1)

    result = reconcile.reconcile_pair(
        cursor,
        reconcile._pairs()["adj_factor"],
        start_date="2025-09-02",
        end_date="2026-09-02",
        sample_limit=10,
    )

    sample_sql, sample_params = next(
        (sql, params)
        for sql, params in cursor.executions
        if sql.startswith("SELECT sample_rows.ts_code")
    )
    assert " UNION ALL " in sample_sql
    assert "ci.symbol=m.ts_code" in sample_sql
    assert "ci.code=m.ts_code" in sample_sql
    assert "ORDER BY sample_rows.sort_date DESC,sample_rows.ts_code" in sample_sql
    assert sample_params == (
        "20250902",
        "20260902",
        "20250902",
        "20260902",
        10,
    )
    assert result["samples"] == [
        {"ts_code": "600000.SH", "business_date": "2026-09-02"}
    ]
