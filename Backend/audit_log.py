"""Audit log shared by the sponsor and admin reports: driver applications, point changes,
password changes, and login attempts, as one newest-first list of uniform rows."""

AUDIT_CATEGORIES = {
    'applications': 'Driver application',
    'points': 'Point change',
    'passwords': 'Password change',
    'logins': 'Login attempt',
}

DATE_FILTER = "AND (%s IS NULL OR {col} >= %s) AND (%s IS NULL OR {col} < %s)"

# Drivers who are or were in a sponsor's program
PROGRAM_DRIVERS = """
    SELECT ds.driver_id FROM DriverSponsor ds
    WHERE ds.sponsor_id = %s AND ds.status IN ('Active', 'Inactive')
"""

# Who an account belongs to, for password and login rows (any role)
ACCOUNT_OWNER = """
    JOIN UserAccount u ON u.user_id = {user_col}
    LEFT JOIN DriverUser d ON d.user_id = u.user_id
    LEFT JOIN SponsorUser su ON su.user_id = u.user_id
    LEFT JOIN Sponsor sp ON sp.sponsor_id = su.sponsor_id
    LEFT JOIN AdminUser au ON au.user_id = u.user_id
"""
OWNER_COLUMNS = """
    COALESCE(NULLIF(TRIM(CONCAT_WS(' ', d.first_name, d.last_name)), ''),
             NULLIF(TRIM(CONCAT_WS(' ', su.first_name, su.last_name)), ''),
             NULLIF(TRIM(CONCAT_WS(' ', au.first_name, au.last_name)), ''),
             u.username) AS name,
    u.username, u.user_type AS role, sp.sponsor_name
"""


def account_scope(sponsor_id, drivers_only):
    """WHERE clause + params limiting password/login rows to the right accounts:
    a sponsor's own report sees only its drivers; an admin filtering by sponsor also sees that
    sponsor's own users; an admin with no sponsor filter sees everyone."""
    if sponsor_id is None:
        return '1 = 1', ()
    if drivers_only:
        return 'd.driver_id IN (' + PROGRAM_DRIVERS + ')', (sponsor_id,)
    return '(d.driver_id IN (' + PROGRAM_DRIVERS + ') OR su.sponsor_id = %s)', (sponsor_id, sponsor_id)


def audit_events(cur, *, sponsor_id=None, drivers_only=False, category='', start=None, end=None):
    """Audit events, newest first. Each row has: when, category, name, username, role,
    sponsor_name, detail, reason, actor. `start`/`end` are datetimes (end exclusive) or None."""
    dates = (start, start, end, end)
    events = []

    if category in ('', 'applications'):
        cur.execute("""
            SELECT l.`datetime` AS `when`,
                   TRIM(CONCAT_WS(' ', d.first_name, d.last_name)) AS name, u.username,
                   u.user_type AS role, s.sponsor_name,
                   COALESCE(
                       CONCAT(UPPER(LEFT(l.new_state, 1)),
                              LOWER(SUBSTRING(l.new_state, 2))),
                       'Not recorded'
                   ) AS detail,
                   l.reason, NULL AS actor
            FROM DriverAppLog l
            JOIN DriverApp a ON a.app_id = l.app_id
            JOIN DriverUser d ON d.driver_id = a.driver_id
            JOIN UserAccount u ON u.user_id = d.user_id
            JOIN Sponsor s ON s.sponsor_id = a.sponsor_id
            WHERE (%s IS NULL OR a.sponsor_id = %s)
        """ + DATE_FILTER.format(col='l.`datetime`'), (sponsor_id, sponsor_id, *dates))
        events += [{**row, 'category': 'applications'} for row in cur.fetchall()]

    if category in ('', 'points'):
        cur.execute("""
            SELECT p.`datetime` AS `when`,
                   TRIM(CONCAT_WS(' ', d.first_name, d.last_name)) AS name, u.username,
                   u.user_type AS role, s.sponsor_name,
                   CONCAT(IF(p.points_change > 0, '+', ''), FORMAT(p.points_change, 0), ' points') AS detail,
                   p.reason,
                   COALESCE(NULLIF(TRIM(CONCAT_WS(' ', su.first_name, su.last_name)), ''), 'System') AS actor
            FROM PointChangeLog p
            JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
            JOIN DriverUser d ON d.driver_id = ds.driver_id
            JOIN UserAccount u ON u.user_id = d.user_id
            JOIN Sponsor s ON s.sponsor_id = ds.sponsor_id
            LEFT JOIN SponsorUser su
                   ON su.sponsor_user_id = p.sponsor_user_id AND su.sponsor_id = ds.sponsor_id
            WHERE (%s IS NULL OR ds.sponsor_id = %s)
        """ + DATE_FILTER.format(col='p.`datetime`'), (sponsor_id, sponsor_id, *dates))
        events += [{**row, 'category': 'points'} for row in cur.fetchall()]

    scope_sql, scope_params = account_scope(sponsor_id, drivers_only)

    if category in ('', 'passwords'):
        cur.execute("""
            SELECT pc.`datetime` AS `when`, """ + OWNER_COLUMNS + """,
                   pc.change_type AS detail, NULL AS reason,
                   CASE WHEN pc.changed_by_user_id = pc.user_id THEN 'Self'
                        WHEN by_user.user_type = 'Admin' THEN 'Administrator'
                        ELSE by_user.username END AS actor
            FROM PasswordChangeLog pc
            """ + ACCOUNT_OWNER.format(user_col='pc.user_id') + """
            LEFT JOIN UserAccount by_user ON by_user.user_id = pc.changed_by_user_id
            WHERE """ + scope_sql + """
        """ + DATE_FILTER.format(col='pc.`datetime`'), (*scope_params, *dates))
        events += [{**row, 'category': 'passwords'} for row in cur.fetchall()]

    if category in ('', 'logins'):
        cur.execute("""
            SELECT la.`datetime` AS `when`, """ + OWNER_COLUMNS + """,
                   la.status AS detail, NULL AS reason, NULL AS actor
            FROM LoginAttemptLog la
            """ + ACCOUNT_OWNER.format(user_col='la.user_id') + """
            WHERE """ + scope_sql + """
        """ + DATE_FILTER.format(col='la.`datetime`'), (*scope_params, *dates))
        events += [{**row, 'category': 'logins'} for row in cur.fetchall()]

        # Unknown username attempts are visible only in unfiltered admin reports.
        if sponsor_id is None and not drivers_only:
            cur.execute("""
                SELECT la.`datetime` AS `when`,
                       'Unknown user' AS name,
                       COALESCE(la.attempted_username, 'Unknown') AS username,
                       'Unknown' AS role,
                       NULL AS sponsor_name,
                       la.status AS detail,
                       'Username does not exist' AS reason,
                       NULL AS actor
                FROM LoginAttemptLog la
                WHERE la.user_id IS NULL
                  AND la.attempted_username IS NOT NULL
            """ + DATE_FILTER.format(col='la.`datetime`'), dates)

            events += [
                {**row, 'category': 'logins'}
                for row in cur.fetchall()
            ]

    events.sort(key=lambda e: e['when'], reverse=True)
    return events


def audit_csv_rows(events, *, with_sponsor=False):
    """CSV header + rows for an audit log download."""
    header = ['Date', 'Category', 'User', 'Username', 'Role'] + (['Sponsor'] if with_sponsor else []) \
        + ['Details', 'Reason', 'Changed By']
    rows = [[e['when'].strftime('%Y-%m-%d %H:%M'), AUDIT_CATEGORIES[e['category']], e['name'], e['username'],
             e['role']] + ([e['sponsor_name'] or ''] if with_sponsor else [])
            + [e['detail'], e['reason'] or '', e['actor'] or '']
            for e in events]
    return header, rows
