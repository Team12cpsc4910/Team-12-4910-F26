"""
Wrapper around pymysql CALL + OUT params. 
"""
import pymysql
from database import get_db_connection


def call_proc(name, *in_args, out_count=0, conn=None):
    """Call a stored procedure. Returns {'out': [OUT values]}.

    If conn is passed, the proc runs in that connection's transaction and no
    commit/rollback happens here — the caller owns the transaction boundary.
    Otherwise a new connection is opened, committed on success, rolled back on
    error, and closed.
    """
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            padded = tuple(in_args) + tuple(0 for _ in range(out_count))
            cur.callproc(name, padded)

            out_vals = []
            if out_count:
                select_sql = ', '.join(
                    f'@_{name}_{len(in_args) + i}' for i in range(out_count)
                )
                cur.execute(f'SELECT {select_sql}')
                row = cur.fetchone()
                out_vals = list(row.values()) if row else [None] * out_count

        if own_conn:
            conn.commit()
        return {'out': out_vals}

    except pymysql.err.OperationalError as exc:
        if own_conn:
            conn.rollback()
        if exc.args and exc.args[0] == 1644:
            raise ValueError(exc.args[1]) from None
        raise
    except Exception:
        if own_conn:
            conn.rollback()
        raise
    finally:
        if own_conn:
            conn.close()