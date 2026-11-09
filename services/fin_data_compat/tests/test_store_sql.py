from compat.store import _mysql_sql


def test_placeholders_outside_literals_and_comments_only():
    sql="SELECT 'why?', \"a?\", `b?` FROM t WHERE x=? -- y=?\nAND z=? /* ? */ # ?"
    assert _mysql_sql(sql,True)==(
        "SELECT 'why?', \"a?\", `b?` FROM t WHERE x=%s -- y=?\nAND z=%s /* ? */ # ?")


def test_percent_is_doubled_only_when_params_are_bound():
    sql="UPDATE t SET a=? WHERE b LIKE '%x%' AND c % 2 = 0"
    assert _mysql_sql(sql,True)=="UPDATE t SET a=%s WHERE b LIKE '%%x%%' AND c %% 2 = 0"
    assert _mysql_sql(sql,True) % ("1",)=="UPDATE t SET a=1 WHERE b LIKE '%x%' AND c % 2 = 0"
    assert _mysql_sql("SELECT 1 FROM t WHERE b LIKE '%x%'",False)=="SELECT 1 FROM t WHERE b LIKE '%x%'"


def test_quote_escapes_do_not_end_literals():
    assert _mysql_sql("SELECT 'it''s ?', 'a\\'?' FROM t WHERE x=?",True)==(
        "SELECT 'it''s ?', 'a\\'?' FROM t WHERE x=%s")
    assert _mysql_sql("SELECT 'open ?",True)=="SELECT 'open ?"
