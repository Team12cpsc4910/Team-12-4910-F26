import re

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
    'order_alerts': ('order', 'Order placed', 'Get a summary of what you bought each time you place an order.'),
    'point_alerts': ('points', 'Point changes', 'Get an alert when your sponsor adds or removes points.'),
}

# Alerts every driver gets and can't turn off: alert type -> (label, description)
REQUIRED_ALERTS = {
    'status': ('Program status', 'Sent when an administrator drops you from a sponsor. '
                                 "This alert is required and can't be turned off."),
}


def add_required_alert(cur, driver_id, alert_type, message):
    """Record a required alert (a key of REQUIRED_ALERTS), ignoring the driver's settings.

    Takes the caller's cursor so the alert is saved in the same transaction as the change
    it reports: if the alert can't be saved, the change is rolled back too, so a driver is
    never changed without being told.
    """
    if alert_type not in REQUIRED_ALERTS:
        raise ValueError(f'Unknown required alert type: {alert_type}')
    cur.execute("""
        INSERT INTO DriverNotification (driver_id, type, message)
        VALUES (%s, %s, %s)
    """, (driver_id, alert_type, message[:MAX_ALERT_LENGTH]))


def add_alert(setting, message, *, user_id=None, driver_id=None, unique=False):
    """Record an alert for one driver, unless they turned that kind of alert off.

    `setting` is a key of ALERT_SETTINGS. Pass the driver's user_id or driver_id.
    `message` is the text, or a function (cursor, driver_id) -> text for messages built
    from the database. Called after the action is committed and never raises: an alert
    problem (for example the alerts table missing on a test database) must not undo or
    fail the action. With unique=True the same message is only recorded once.
    """
    alert_type = ALERT_SETTINGS[setting][0]
    if not user_id and not driver_id:
        return False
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
            if callable(message):
                message = message(cur, driver['driver_id'])
            message = message[:MAX_ALERT_LENGTH]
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


def order_summary(cur, driver_id, redemption_ids):
    """One-line record of an order, e.g. "Orders #42, #43 placed: Hades (2,499 pts),
    Celeste (1,999 pts). Total: 4,498 points." Built from the saved order rows, so it
    shows exactly what was bought. Long carts end with "+ N more" to fit the column."""
    ids = sorted(set(redemption_ids))
    placeholders = ', '.join(['%s'] * len(ids))
    cur.execute(f"""
        SELECT redemption_id, product_name, points_spent
        FROM RewardRedemption
        WHERE driver_id = %s AND redemption_id IN ({placeholders})
        ORDER BY redemption_id
    """, (driver_id, *ids))
    rows = cur.fetchall()

    # Only this driver's orders count, and a long list of numbers would crowd out the rewards
    found = [row['redemption_id'] for row in rows] or ids
    if len(found) == 1:
        header = f'Order #{found[0]} placed'
    elif len(found) <= 3:
        header = 'Orders ' + ', '.join(f'#{i}' for i in found) + ' placed'
    else:
        header = f'{len(found)} orders placed'
    if not rows:
        return header + '.'
    total = f" Total: {sum(row['points_spent'] for row in rows):,} points."
    items = [f"{row['product_name']} ({row['points_spent']:,} pts)" for row in rows]
    # Keep as many rewards as fit, then say how many more there were
    for shown in range(len(items), 0, -1):
        rest = len(items) - shown
        listed = ', '.join(items[:shown]) + (f' + {rest} more' if rest else '')
        message = f'{header}: {listed}.{total}'
        if len(message) <= MAX_ALERT_LENGTH:
            return message
    return f'{header}: {len(items)} rewards.{total}'


def add_order_alert(user_id, redemption_ids):
    """Order summary alert after checkout. The message starts with the order numbers,
    so a resubmitted checkout doesn't record it twice."""
    if not redemption_ids:
        return False
    return add_alert('order_alerts', lambda cur, driver_id: order_summary(cur, driver_id, redemption_ids),
                     user_id=user_id, unique=True)


ONE_ORDER = re.compile(r'^Order #(\d+) placed')
SEVERAL_ORDERS = re.compile(r'^(Orders #\d+|\d+ orders placed)')


def order_link(alert):
    """Where an order alert should link: that order's page, or the order list for several."""
    if alert['type'] != 'order':
        return None
    message = alert['message'] or ''
    one = ONE_ORDER.match(message)
    if one:
        return f'/driver/orders/{one.group(1)}'
    return '/dashboard#orders' if SEVERAL_ORDERS.match(message) else None


def alert_link(alert):
    """Where an alert should link, or None. A program status change links to Applications,
    where the driver can see their programs and apply again."""
    if alert['type'] == 'status':
        return '/applications'
    return order_link(alert)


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
                for alert in alerts:
                    alert['link'] = alert_link(alert)
                if any(not alert['is_read'] for alert in alerts):
                    cur.execute('UPDATE DriverNotification SET is_read = TRUE WHERE driver_id = %s AND is_read = FALSE',
                                (settings['driver_id'],))
                    conn.commit()
    finally:
        conn.close()
    # The page still shows which alerts were new on this visit
    g.unread_alerts = 0
    return render_template('driver_alerts.html', settings=settings, alerts=alerts,
                           alert_settings=ALERT_SETTINGS, required_alerts=REQUIRED_ALERTS,
                           saved=request.args.get('saved') == '1')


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
