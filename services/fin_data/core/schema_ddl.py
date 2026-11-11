"""Drop a column that already exists. New databases never create it."""
from __future__ import annotations


def table_columns(conn, table):
    from core.db_config import is_mysql
    cursor = conn.cursor()
    try:
        if is_mysql():
            cursor.execute('SHOW COLUMNS FROM ' + table)
        else:
            cursor.execute('PRAGMA table_info(' + table + ')')
        mysql = is_mysql()
        names = set()
        for row in cursor.fetchall():
            if isinstance(row, dict):
                names.add(row.get('Field') or row.get('name'))
            else:
                names.add(row[0] if mysql else row[1])
        return names
    finally:
        close = getattr(cursor, 'close', None)
        if close is not None:
            close()


def drop_column(conn, table, column):
    if column not in table_columns(conn, table):
        return False
    conn.execute('ALTER TABLE ' + table + ' DROP COLUMN ' + column)
    return True
