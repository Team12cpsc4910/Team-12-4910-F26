"""
Wrapper around pymysql CALL + OUT params. 
"""
import pymysql
from database import get_db_connection


def call_proc(name, *in_args, out_count=0):
    """Call a stored procedure. Returns {'out': [OUT values]}.
    Raises ValueError on SIGNAL, pymysql.* on other DB errors.
    """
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

        conn.commit()
        return {'out': out_vals}
    except pymysql.err.OperationalError as exc:
        conn.rollback()
        if exc.args and exc.args[0] == 1644:
            raise ValueError(exc.args[1]) from None
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()