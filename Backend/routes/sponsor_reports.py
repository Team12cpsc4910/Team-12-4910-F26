"""Sponsor reports: driver point tracking and the audit log, for the logged-in sponsor's own
drivers only."""
from urllib.parse import urlencode

from flask import Blueprint, abort, g, render_template, request

from database import get_db_connection
from report_utils import ReportFilterError, csv_response, date_range_label, parse_date_range
from routes.rewards import require_role, sponsor_id_for_user
from security import login_required

sponsor_reports_bp = Blueprint('sponsor_reports', __name__)


def get_program_drivers(cur, sponsor_id):
    """Every driver who is or was in the sponsor's program, with their current balance."""
    cur.execute("""
        SELECT d.driver_id, d.first_name, d.last_name, u.username, ds.points,
               CASE ds.status WHEN 'Active' THEN 'Active' ELSE 'Dropped' END AS status
        FROM DriverSponsor ds
        JOIN DriverUser d ON d.driver_id = ds.driver_id
        JOIN UserAccount u ON u.user_id = d.user_id
        WHERE ds.sponsor_id = %s AND ds.status IN ('Active', 'Inactive')
        ORDER BY d.last_name, d.first_name
    """, (sponsor_id,))
    return cur.fetchall()


def get_point_changes(cur, sponsor_id, driver_id=None, start=None, end=None):
    """Point changes for the sponsor's drivers, newest first. Changes no sponsor user made
    (reward orders, refunds, automatic awards) show as System."""
    cur.execute("""
        SELECT p.point_log_id, p.`datetime`, p.points_change, p.reason,
               d.driver_id, d.first_name, d.last_name,
               COALESCE(NULLIF(TRIM(CONCAT_WS(' ', su.first_name, su.last_name)), ''), 'System') AS changed_by
        FROM PointChangeLog p
        JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
        JOIN DriverUser d ON d.driver_id = ds.driver_id
        LEFT JOIN SponsorUser su
               ON su.sponsor_user_id = p.sponsor_user_id AND su.sponsor_id = ds.sponsor_id
        WHERE ds.sponsor_id = %s
          AND (%s IS NULL OR ds.driver_id = %s)
          AND (%s IS NULL OR p.`datetime` >= %s)
          AND (%s IS NULL OR p.`datetime` < %s)
        ORDER BY p.`datetime` DESC, p.point_log_id DESC
    """, (sponsor_id, driver_id, driver_id, start, start, end, end))
    return cur.fetchall()


def build_point_report():
    """Filters from the query string -> everything the page and the CSV need."""
    driver_id = request.args.get('driver_id', type=int)
    error = None
    try:
        start, end, dates = parse_date_range(request.args)
    except ReportFilterError as exc:
        start = end = None
        dates = {key: (request.args.get(key) or '')[:10] for key in ('start', 'end')}
        error = str(exc)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            sponsor_id = sponsor_id_for_user(cur, g.user['user_id'])
            if sponsor_id is None:
                abort(403)
            drivers = get_program_drivers(cur, sponsor_id)
            selected = next((d for d in drivers if d['driver_id'] == driver_id), None)
            if driver_id and not selected:
                error = error or 'Choose a driver from your program.'
            changes = [] if error else get_point_changes(cur, sponsor_id, driver_id, start, end)
    finally:
        conn.close()

    # One summary row per driver in the report: current balance plus the changes in range
    summary = []
    for driver in ([selected] if selected else drivers):
        mine = [c['points_change'] for c in changes if c['driver_id'] == driver['driver_id']]
        summary.append({**driver,
                        'added': sum(p for p in mine if p > 0),
                        'removed': sum(p for p in mine if p < 0),
                        'change_count': len(mine)})
    filters = {'driver_id': selected['driver_id'] if selected else None,
               'start': dates['start'], 'end': dates['end']}
    return {
        'drivers': drivers, 'selected': selected, 'selected_driver_id': driver_id if selected else None,
        'dates': dates, 'range_label': date_range_label(dates if not error else {}),
        'changes': changes, 'summary': summary, 'error': error,
        'filtered': any(filters.values()),
        'filter_query': urlencode({key: value for key, value in filters.items() if value}),
    }


@sponsor_reports_bp.get('/sponsor/reports')
@login_required
def sponsor_reports():
    require_role('Sponsor')
    return point_report_page()


@sponsor_reports_bp.get('/sponsor/reports/points')
@login_required
def point_report_page():
    require_role('Sponsor')
    report = build_point_report()
    return render_template('sponsor_point_report.html', report_tab='points', **report), (400 if report['error'] else 200)


@sponsor_reports_bp.get('/sponsor/reports/points.csv')
@login_required
def point_report_csv():
    require_role('Sponsor')
    report = build_point_report()
    if report['error']:
        abort(400)
    balances = {d['driver_id']: d['points'] for d in report['drivers']}
    rows = [[c['datetime'].strftime('%Y-%m-%d %H:%M'), f"{c['first_name']} {c['last_name']}",
             balances.get(c['driver_id'], 0), c['points_change'], c['changed_by'], c['reason']]
            for c in report['changes']]
    return csv_response('driver-point-report.csv',
                        ['Date', 'Driver', 'Driver Total Points', 'Change', 'Changed By', 'Reason'], rows)


# ---------------------------------------------------------------------------
# Audit log: applications, point changes, password changes, and login attempts
# ---------------------------------------------------------------------------

AUDIT_CATEGORIES = {
    'applications': 'Driver application',
    'points': 'Point change',
    'passwords': 'Password change',
    'logins': 'Login attempt',
}

# Drivers who are or were in the sponsor's program (password and login events are limited to them)
PROGRAM_DRIVERS = """
    SELECT DISTINCT ds.driver_id FROM DriverSponsor ds
    WHERE ds.sponsor_id = %s AND ds.status IN ('Active', 'Inactive')
"""

DATE_FILTER = "AND (%s IS NULL OR {col} >= %s) AND (%s IS NULL OR {col} < %s)"


def audit_events(cur, sponsor_id, category, start, end):
    """Audit events for the sponsor's drivers, newest first, as uniform rows:
    when, category, driver, username, detail, reason, actor."""
    dates = (start, start, end, end)
    events = []

    if category in ('', 'applications'):
        # Applications made to this sponsor (including drivers it rejected)
        cur.execute("""
            SELECT l.`datetime` AS `when`, d.first_name, d.last_name, u.username,
                   CONCAT(UPPER(LEFT(a.state, 1)), LOWER(SUBSTRING(a.state, 2))) AS detail,
                   l.reason, NULL AS actor
            FROM DriverAppLog l
            JOIN DriverApp a ON a.app_id = l.app_id
            JOIN DriverUser d ON d.driver_id = a.driver_id
            JOIN UserAccount u ON u.user_id = d.user_id
            WHERE a.sponsor_id = %s
        """ + DATE_FILTER.format(col='l.`datetime`'), (sponsor_id, *dates))
        events += [{**row, 'category': 'applications'} for row in cur.fetchall()]

    if category in ('', 'points'):
        cur.execute("""
            SELECT p.`datetime` AS `when`, d.first_name, d.last_name, u.username,
                   CONCAT(IF(p.points_change > 0, '+', ''), FORMAT(p.points_change, 0), ' points') AS detail,
                   p.reason,
                   COALESCE(NULLIF(TRIM(CONCAT_WS(' ', su.first_name, su.last_name)), ''), 'System') AS actor
            FROM PointChangeLog p
            JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
            JOIN DriverUser d ON d.driver_id = ds.driver_id
            JOIN UserAccount u ON u.user_id = d.user_id
            LEFT JOIN SponsorUser su
                   ON su.sponsor_user_id = p.sponsor_user_id AND su.sponsor_id = ds.sponsor_id
            WHERE ds.sponsor_id = %s
        """ + DATE_FILTER.format(col='p.`datetime`'), (sponsor_id, *dates))
        events += [{**row, 'category': 'points'} for row in cur.fetchall()]

    if category in ('', 'passwords'):
        cur.execute("""
            SELECT pc.`datetime` AS `when`, d.first_name, d.last_name, u.username,
                   pc.change_type AS detail, NULL AS reason,
                   CASE WHEN pc.changed_by_user_id = pc.user_id THEN 'Driver'
                        WHEN by_user.user_type = 'Admin' THEN 'Administrator'
                        ELSE by_user.username END AS actor
            FROM PasswordChangeLog pc
            JOIN DriverUser d ON d.user_id = pc.user_id
            JOIN UserAccount u ON u.user_id = d.user_id
            LEFT JOIN UserAccount by_user ON by_user.user_id = pc.changed_by_user_id
            WHERE d.driver_id IN (""" + PROGRAM_DRIVERS + """)
        """ + DATE_FILTER.format(col='pc.`datetime`'), (sponsor_id, *dates))
        events += [{**row, 'category': 'passwords'} for row in cur.fetchall()]

    if category in ('', 'logins'):
        cur.execute("""
            SELECT la.`datetime` AS `when`, d.first_name, d.last_name, u.username,
                   la.status AS detail, NULL AS reason, NULL AS actor
            FROM LoginAttemptLog la
            JOIN DriverUser d ON d.user_id = la.user_id
            JOIN UserAccount u ON u.user_id = d.user_id
            WHERE d.driver_id IN (""" + PROGRAM_DRIVERS + """)
        """ + DATE_FILTER.format(col='la.`datetime`'), (sponsor_id, *dates))
        events += [{**row, 'category': 'logins'} for row in cur.fetchall()]

    events.sort(key=lambda e: e['when'], reverse=True)
    return events


def build_audit_report():
    category = request.args.get('category', '')
    error = None
    if category not in ('', *AUDIT_CATEGORIES):
        error, category = 'Choose a valid audit log category.', ''
    try:
        start, end, dates = parse_date_range(request.args)
    except ReportFilterError as exc:
        start = end = None
        dates = {key: (request.args.get(key) or '')[:10] for key in ('start', 'end')}
        error = error or str(exc)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            sponsor_id = sponsor_id_for_user(cur, g.user['user_id'])
            if sponsor_id is None:
                abort(403)
            events = [] if error else audit_events(cur, sponsor_id, category, start, end)
    finally:
        conn.close()

    counts = {key: sum(1 for e in events if e['category'] == key) for key in AUDIT_CATEGORIES}
    filters = {'category': category, 'start': dates['start'], 'end': dates['end']}
    return {
        'events': events, 'counts': counts, 'categories': AUDIT_CATEGORIES,
        'category': category, 'dates': dates, 'error': error,
        'range_label': date_range_label(dates if not error else {}),
        'filtered': any(filters.values()),
        'filter_query': urlencode({key: value for key, value in filters.items() if value}),
    }


@sponsor_reports_bp.get('/sponsor/reports/audit')
@login_required
def audit_report_page():
    require_role('Sponsor')
    report = build_audit_report()
    return render_template('sponsor_audit_report.html', report_tab='audit', **report), (400 if report['error'] else 200)


@sponsor_reports_bp.get('/sponsor/reports/audit.csv')
@login_required
def audit_report_csv():
    require_role('Sponsor')
    report = build_audit_report()
    if report['error']:
        abort(400)
    rows = [[e['when'].strftime('%Y-%m-%d %H:%M'), AUDIT_CATEGORIES[e['category']],
             f"{e['first_name']} {e['last_name']}", e['username'], e['detail'],
             e['reason'] or '', e['actor'] or '']
            for e in report['events']]
    return csv_response('driver-audit-log.csv',
                        ['Date', 'Category', 'Driver', 'Username', 'Details', 'Reason', 'Changed By'], rows)
