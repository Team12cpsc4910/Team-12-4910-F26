from flask import Blueprint, render_template, request, redirect, g

from database import get_db_connection
from security import login_required, check_csrf
from routes.rewards import require_role

alerts_bp = Blueprint('alerts', __name__)

# DriverNotification.message is VARCHAR(255)
MAX_ALERT_LENGTH = 255
RECENT_ALERT_LIMIT = 30

# Each alert a driver can turn on or off: DriverUser column -> (alert type, label, description).
# The column names are fixed here, never taken from the request.
ALERT_SETTINGS = {
    'order_alerts': ('order', 'Order placed', 'Get an alert each time you place a reward order.'),
    'point_alerts': ('points', 'Point changes', 'Get an alert when your sponsor adds or removes points.'),
}


def add_alert(setting, message, *, user_id=None, driver_id=None, unique=False):
    """Record an alert for one driver, unless they turned that kind of alert off.

    `setting` is a key of ALERT_SETTINGS. Pass the driver's user_id or driver_id.
    Called after the action is committed and never raises: an alert problem (for example
    the alerts table missing on a test database) must not undo or fail the action.
    With unique=True the same message is only recorded once (a resubmitted checkout).
    """
    alert_type = ALERT_SETTINGS[setting][0]
    if not user_id and not driver_id:
        return False
    message = message[:MAX_ALERT_LENGTH]
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            column = 'user_id' if user_id else 'driver_id'
            cur.execute(f'SELECT driver_id, {setting} AS enabled FROM DriverUser WHERE {column} = %s',
                        (user_id or driver_id,))
            driver = cur.fetchone()
            if not driver or not driver['enabled']:
                return False
            if unique:
                cur.execute("""
                    SELECT notification_id FROM DriverNotification
                    WHERE driver_id = %s AND type = %s AND message = %s
                """, (driver['driver_id'], alert_type, message))
                if cur.fetchone():
                    return False
            cur.execute("""
                INSERT INTO DriverNotification (driver_id, type, message)
                VALUES (%s, %s, %s)
            """, (driver['driver_id'], alert_type, message))
        conn.commit()
        return True
    except Exception as e:
        print(f"Alert error: {e}")
        return False
    finally:
        if conn and conn.open:
            conn.close()


def add_order_alert(user_id, message):
    """"Order placed" alert; the message includes the order number, so it's only recorded once."""
    return add_alert('order_alerts', message, user_id=user_id, unique=True)


def add_point_alert(driver_id, message):
    """Alert for points a sponsor added or removed."""
    return add_alert('point_alerts', message, driver_id=driver_id)


def unread_alert_count():
    """Unread alerts for the logged-in driver, for the bell in the header. 0 on any problem."""
    user = g.get('user')
    if not user or (user.get('user_type') or '').lower() != 'driver' or not user.get('user_id'):
        return 0
    if 'unread_alerts' not in g:
        g.unread_alerts = 0
        conn = None
        try:
            conn = get_db_connection()
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*) AS unread
                    FROM DriverNotification n
                    JOIN DriverUser d ON n.driver_id = d.driver_id
                    WHERE d.user_id = %s AND n.is_read = FALSE
                """, (user['user_id'],))
                g.unread_alerts = cur.fetchone()['unread']
        except Exception as e:
            print(f"Alert error: {e}")
        finally:
            if conn and conn.open:
                conn.close()
    return g.unread_alerts


# Alerts page: the driver's alert settings and their recent alerts. Opening it marks them read.
@alerts_bp.get('/alerts')
@login_required
def driver_alerts():
    require_role('Driver')
    settings, alerts = None, []
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT driver_id, {", ".join(ALERT_SETTINGS)} FROM DriverUser WHERE user_id = %s',
                        (g.user['user_id'],))
            settings = cur.fetchone()
            if settings:
                cur.execute("""
                    SELECT notification_id, type, message, created_at, is_read
                    FROM DriverNotification
                    WHERE driver_id = %s
                    ORDER BY created_at DESC, notification_id DESC
                    LIMIT %s
                """, (settings['driver_id'], RECENT_ALERT_LIMIT))
                alerts = cur.fetchall()
                if any(not alert['is_read'] for alert in alerts):
                    cur.execute('UPDATE DriverNotification SET is_read = TRUE WHERE driver_id = %s AND is_read = FALSE',
                                (settings['driver_id'],))
                    conn.commit()
    finally:
        conn.close()
    # The page still shows which alerts were new on this visit
    g.unread_alerts = 0
    return render_template('driver_alerts.html', settings=settings, alerts=alerts,
                           alert_settings=ALERT_SETTINGS, saved=request.args.get('saved') == '1')


@alerts_bp.post('/alerts/settings')
@login_required
def update_alert_settings():
    require_role('Driver')
    check_csrf()
    # An unchecked checkbox isn't sent, so every setting missing from the form is off
    values = [request.form.get(setting) == 'on' for setting in ALERT_SETTINGS]
    assignments = ', '.join(f'{setting} = %s' for setting in ALERT_SETTINGS)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(f'UPDATE DriverUser SET {assignments} WHERE user_id = %s',
                        (*values, g.user['user_id']))
        conn.commit()
    finally:
        conn.close()
    return redirect('/alerts?saved=1')
