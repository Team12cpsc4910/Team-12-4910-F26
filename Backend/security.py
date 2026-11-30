import secrets
from functools import wraps

from flask import session, request, abort, redirect, g

from database import get_db_connection


def csrf_token():
    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_hex(32)

    return session['_csrf_token']


def check_csrf():
    submitted_token = request.form.get('csrf_token', '')
    stored_token = session.get('_csrf_token', '')

    if not submitted_token or not stored_token:
        abort(400)

    if not secrets.compare_digest(submitted_token, stored_token):
        abort(400)


def load_user():
    g.user = None

    user_id = session.get('user_id')

    if not user_id:
        return

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, email, user_type, account_locked, login_locked, auth_version
                FROM UserAccount
                WHERE user_id = %s
                """,
                (user_id,)
            )

            g.user = cur.fetchone()
            
            actor = session.get('impersonator')

            if actor:
                cur.execute("""
                    SELECT account_locked, login_locked,
                           auth_version, user_type
                    FROM UserAccount
                    WHERE user_id = %s
                """, (actor['user_id'],))

                original_user = cur.fetchone()

                if (
                    not original_user
                    or original_user['account_locked']
                    or original_user['login_locked']
                    or original_user['auth_version'] != actor.get('auth_version')
                    or original_user['user_type'] != actor.get('user_type')
                    or original_user['user_type'] not in ('Admin', 'Sponsor')
                ):
                    g.user = None

                elif original_user['user_type'] == 'Sponsor':
                    cur.execute("""
                        SELECT ds.driver_sponsor_id
                        FROM SponsorUser su
                        JOIN DriverSponsor ds
                            ON su.sponsor_id = ds.sponsor_id
                        JOIN DriverUser d
                            ON ds.driver_id = d.driver_id
                        WHERE su.user_id = %s
                          AND d.user_id = %s
                          AND ds.sponsor_id = %s
                          AND ds.status = 'Active'
                          AND NOT EXISTS (
                              SELECT 1
                              FROM DriverSponsor other
                              WHERE other.driver_id = d.driver_id
                                AND other.sponsor_id != ds.sponsor_id
                          )
                    """, (
                        actor['user_id'],
                        user_id,
                        actor.get('sponsor_id')
                    ))

                    if not cur.fetchone():
                        g.user = None
        
    finally:
        conn.close()

    # A deactivated (locked) account loses access immediately, even mid-session
    if (
        not g.user
        or g.user['account_locked']
        or g.user['login_locked']
        or session.get('auth_version') != g.user['auth_version']
    ):
        session.clear()
        g.user = None


def load_driver_sponsorship():
    """Resolve the logged-in driver's active sponsorship for this request.

    Populates g.driver, g.driver_sponsorships, g.active_sponsor. Non-drivers
    get empty/None values so every template can safely reference the context keys.
    Falls back to the first active sponsorship when the session has no pick
    (or the pick is no longer active).
    """
    g.active_sponsor = None
    g.driver_sponsorships = []
    g.driver = None

    if not g.user or g.user['user_type'] != 'Driver':
        return

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT driver_id, first_name, last_name, application_status "
                "FROM DriverUser WHERE user_id = %s",
                (g.user['user_id'],))
            row = cur.fetchone()
            if not row:
                return
            g.driver = dict(row)

            cur.execute(
                """
                SELECT ds.driver_sponsor_id, ds.sponsor_id, ds.points, ds.status,
                       s.sponsor_name
                FROM DriverSponsor ds
                JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                WHERE ds.driver_id = %s AND ds.status = 'Active'
                ORDER BY ds.joined_at
                """,
                (row['driver_id'],))
            g.driver_sponsorships = cur.fetchall()

        picked = session.get('active_sponsor_id')
        active = next(
            (r for r in g.driver_sponsorships if r['sponsor_id'] == picked), None)
        if not active and g.driver_sponsorships:
            active = g.driver_sponsorships[0]
            session['active_sponsor_id'] = active['sponsor_id']
        g.active_sponsor = active
    finally:
        conn.close()


# When an admin is viewing as a sponsor user, actions they take are logged under the sponsor
# user's account, so the log reason gets "[by admin <username>]" to show who really did it.
def with_admin_note(reason, limit=255):
    actor = session.get('impersonator')
    if not actor or actor.get('user_type') != 'Admin':
        return reason
    note = f" [by admin {actor['username']}]"
    return reason[:max(limit - len(note), 0)] + note


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if g.user is None:
            return redirect('/')

        return view(*args, **kwargs)

    return wrapped_view
