import csv
import io
import re

import pymysql
from flask import Blueprint, render_template, request, redirect, session, g, abort, Response
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db_connection
from accounts import MIN_PASSWORD_LENGTH, ADMIN_MIN_PASSWORD_LENGTH
from routes.applications import get_sponsors
from security import login_required, check_csrf
from db_procs import call_proc
from pymysql.cursors import DictCursor
from urllib.parse import urlencode
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from audit_log import AUDIT_CATEGORIES, audit_csv_rows, audit_events
from report_utils import ReportFilterError, date_range_label, parse_date_range


admin_bp = Blueprint('admin', __name__)

USERNAME_PATTERN = r'[A-Za-z0-9_.-]{3,50}'
EMAIL_PATTERN = r'[^\s@]+@[^\s@]+\.[^\s@]+'


class AdminError(ValueError):
    pass


def require_admin():
    if g.user['user_type'].lower() != 'admin':
        abort(403)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT admin_user_id FROM AdminUser WHERE user_id = %s', (g.user['user_id'],))
            if not cur.fetchone():
                abort(403)
    finally:
        conn.close()


def get_sponsor_users():
    sponsor_users = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id, su.first_name, su.last_name,
                       u.username, u.email, (u.account_locked OR u.login_locked) AS account_locked, s.sponsor_name
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                JOIN Sponsor s ON su.sponsor_id = s.sponsor_id
                ORDER BY s.sponsor_name, su.last_name, su.first_name
            """)
            sponsor_users = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return sponsor_users


def get_sponsor_user(sponsor_user_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id, su.user_id, su.first_name, su.last_name,
                       u.username, u.email, u.account_locked, u.login_locked, u.failed_logins,
                       s.sponsor_id, s.sponsor_name
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                JOIN Sponsor s ON su.sponsor_id = s.sponsor_id
                WHERE su.sponsor_user_id = %s
            """, (sponsor_user_id,))
            return cur.fetchone()
    finally:
        conn.close()


def update_sponsor_user(sponsor_user_id, values):
    if not all(1 <= len(values[k]) <= 50 for k in ('first_name', 'last_name')):
        raise AdminError('Enter first and last names of up to 50 characters each.')
    if not re.fullmatch(USERNAME_PATTERN, values['username']):
        raise AdminError('Username must be 3–50 letters, numbers, periods, underscores, or hyphens.')
    if len(values['email']) > 100 or not re.fullmatch(EMAIL_PATTERN, values['email']):
        raise AdminError('Enter a valid email address.')
    if not values['sponsor_id'].isdigit():
        raise AdminError('Choose a sponsor company.')

    conn = get_db_connection()

    try:
        result = call_proc(
            'UpdateSponsorAccount',
            sponsor_user_id,
            values['first_name'],
            values['last_name'],
            values['username'],
            values['email'],
            int(values['sponsor_id']),
            bool(values['account_locked']),
            out_count=1,
            conn=conn
        )

        updated = bool(result['out'][0])

        if updated and not values['account_locked']:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE UserAccount
                    SET failed_logins = 0,
                        login_locked = FALSE
                    WHERE user_id = (
                        SELECT user_id
                        FROM SponsorUser
                        WHERE sponsor_user_id = %s
                    )
                """, (sponsor_user_id,))

        conn.commit()
        return updated

    except ValueError as exc:
        conn.rollback()
        raise AdminError(str(exc)) from None

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

def get_admin_users():
    admin_users = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.admin_user_id, a.first_name, a.last_name,
                       u.username, u.email, (u.account_locked OR u.login_locked) AS account_locked
                FROM AdminUser a
                JOIN UserAccount u ON a.user_id = u.user_id
                ORDER BY a.last_name, a.first_name, u.username
            """)
            admin_users = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return admin_users


def get_admin_user(admin_user_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.admin_user_id, a.first_name, a.last_name,
                       u.username, u.email, u.account_locked, u.login_locked, u.failed_logins
                FROM AdminUser a
                JOIN UserAccount u ON a.user_id = u.user_id
                WHERE a.admin_user_id = %s
            """, (admin_user_id,))
            return cur.fetchone()
    finally:
        conn.close()


def update_admin_user(admin_user_id, values):
    if not all(1 <= len(values[k]) <= 50 for k in ('first_name', 'last_name')):
        raise AdminError('Enter first and last names of up to 50 characters each.')
    if not re.fullmatch(USERNAME_PATTERN, values['username']):
        raise AdminError('Username must be 3–50 letters, numbers, periods, underscores, or hyphens.')
    if len(values['email']) > 100 or not re.fullmatch(EMAIL_PATTERN, values['email']):
        raise AdminError('Enter a valid email address.')

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute(
                'SELECT user_id FROM AdminUser '
                'WHERE admin_user_id = %s FOR UPDATE',
                (admin_user_id,)
            )

            admin_user = cur.fetchone()

            if not admin_user:
                return False

            cur.execute("""
                SELECT user_id FROM UserAccount
                WHERE (username = %s OR email = %s)
                AND user_id != %s
            """, (
                values['username'],
                values['email'],
                admin_user['user_id']
            ))

            if cur.fetchone():
                raise AdminError(
                    'That username or email is already used by another account.'
                )

            cur.execute("""
                UPDATE UserAccount
                SET username = %s,
                    email = %s,
                    account_locked = %s
                WHERE user_id = %s
            """, (
                values['username'],
                values['email'],
                values['account_locked'],
                admin_user['user_id']
            ))

            if not values['account_locked']:
                cur.execute("""
                    UPDATE UserAccount
                    SET failed_logins = 0,
                        login_locked = FALSE
                    WHERE user_id = %s
                """, (admin_user['user_id'],))

            cur.execute("""
                UPDATE AdminUser
                SET first_name = %s,
                    last_name = %s
                WHERE admin_user_id = %s
            """, (
                values['first_name'],
                values['last_name'],
                admin_user_id
            ))

        conn.commit()
        return True

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

def validate_new_password(new_password, confirm_password, user_type=None):
    if user_type and user_type.lower() == 'admin':
        if not ADMIN_MIN_PASSWORD_LENGTH <= len(new_password) <= 128:
            raise AdminError(f'Admin passwords must be {ADMIN_MIN_PASSWORD_LENGTH}–128 characters.')
    elif not MIN_PASSWORD_LENGTH <= len(new_password) <= 128:
        raise AdminError(f'Password must be {MIN_PASSWORD_LENGTH}–128 characters.')
    if not any(c.isupper() for c in new_password):
        raise AdminError('Password must contain at least 1 uppercase letter.')
    if not any(c.isdigit() for c in new_password):
        raise AdminError('Password must contain at least 1 number.')
    if new_password != confirm_password:
        raise AdminError('New passwords do not match.')


def change_own_password(user_id, current_password, new_password, confirm_password):
    validate_new_password(new_password, confirm_password)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT password_hash, user_type FROM UserAccount WHERE user_id = %s', (user_id,))
            account = cur.fetchone()
            if not account or not check_password_hash(account['password_hash'], current_password):
                raise AdminError('Your current password is incorrect.')
            validate_new_password(new_password, confirm_password, account['user_type'])
            if check_password_hash(account['password_hash'], new_password):
                raise AdminError('Your new password must be different from your current password.')

            cur.execute('UPDATE UserAccount SET password_hash = %s WHERE user_id = %s',
                        (generate_password_hash(new_password), user_id))

            cur.execute("""
                INSERT INTO PasswordChangeLog (
                    user_id,
                    changed_by_user_id,
                    change_type
                )
                VALUES (%s, %s, 'Self Change')
            """, (user_id, user_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# The driver or sponsor account an admin is resetting, or None if it doesn't exist or is an admin account.
def get_resettable_user(user_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT user_id, username, user_type FROM UserAccount
                WHERE user_id = %s AND LOWER(user_type) IN ('driver', 'sponsor')
            """, (user_id,))
            return cur.fetchone()
    finally:
        conn.close()


def reset_user_password(admin_user_id, user_id, new_password, confirm_password):
    validate_new_password(new_password, confirm_password)
    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT user_id FROM UserAccount
                WHERE user_id = %s AND LOWER(user_type) IN ('driver', 'sponsor')
                FOR UPDATE
            """, (user_id,))
            if not cur.fetchone():
                return False

            cur.execute('UPDATE UserAccount SET password_hash = %s, failed_logins = 0 WHERE user_id = %s',
                        (generate_password_hash(new_password), user_id))

            cur.execute("""
                INSERT INTO PasswordChangeLog (
                    user_id,
                    changed_by_user_id,
                    change_type
                )
                VALUES (%s, %s, 'Admin Reset')
            """, (user_id, admin_user_id))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()



def get_drivers():
    drivers = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    d.driver_id, d.user_id, d.first_name, d.last_name,
                    u.username, (u.account_locked OR u.login_locked) AS account_locked, d.application_status,
                    COUNT(DISTINCT ds.driver_sponsor_id) AS sponsor_count,
                    COALESCE(SUM(ds.points), 0)          AS total_points,
                    MIN(s.sponsor_name)                  AS sponsor_name,
                    GROUP_CONCAT(s.sponsor_name SEPARATOR ', ') AS all_sponsor_names
                FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                LEFT JOIN DriverSponsor ds ON ds.driver_id = d.driver_id AND ds.status = 'Active'
                LEFT JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                GROUP BY d.driver_id
                ORDER BY d.last_name, d.first_name
            """)
            drivers = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return drivers


# Keeps the drop alert within DriverNotification.message (VARCHAR(255)) for normal sponsor
# names; with an unusually long name the end of the reason is cut off
MAX_DROP_REASON_LENGTH = 100


# Admin driver page: one driver's account plus every sponsor program they've been in.
# Returns None if there's no such driver.
def get_admin_driver(driver_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.driver_id, d.user_id, d.first_name, d.last_name, d.application_status,
                       u.username, u.email, (u.account_locked OR u.login_locked) AS account_locked
                FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                WHERE d.driver_id = %s
            """, (driver_id,))
            driver = cur.fetchone()
            if not driver:
                return None
            cur.execute("""
                SELECT ds.sponsor_id, s.sponsor_name, ds.points, ds.status, ds.joined_at
                FROM DriverSponsor ds
                JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                WHERE ds.driver_id = %s
                ORDER BY ds.status = 'Active' DESC, s.sponsor_name
            """, (driver_id,))
            driver['sponsorships'] = cur.fetchall()
            return driver
    finally:
        conn.close()


def drop_message(sponsor_name, points, reason):
    message = (f'An administrator dropped you from {sponsor_name}. You can no longer use their '
               f'catalog, but your {points:,} points with them are kept.')
    return message + (f' Reason: {reason}' if reason else '')


# Admin Drop Driver: ends one driver's membership in one sponsor's program (status 'Inactive',
# the same as a sponsor dropping them) and sends the driver a required alert in the same
# transaction. The account, balance, and point history are kept. If it was their last active
# sponsor, the driver's overall status becomes 'Dropped'. Returns the sponsor's name, or None if
# the driver was never in that program.
def admin_drop_driver(driver_id, sponsor_id, reason):
    from routes.alerts import add_required_alert

    reason = ' '.join(reason.split())
    if len(reason) > MAX_DROP_REASON_LENGTH:
        raise AdminError(f'The reason must be {MAX_DROP_REASON_LENGTH} characters or fewer.')

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # Lock the membership so two admins (or an admin and the sponsor) can't drop it twice
            cur.execute("""
                SELECT ds.driver_sponsor_id, ds.status, ds.points, s.sponsor_name
                FROM DriverSponsor ds
                JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                WHERE ds.driver_id = %s AND ds.sponsor_id = %s
                FOR UPDATE
            """, (driver_id, sponsor_id))
            membership = cur.fetchone()
            if not membership:
                return None
            if membership['status'] != 'Active':
                raise AdminError(f"This driver isn't active with {membership['sponsor_name']}, "
                                 'so there is nothing to drop.')

            cur.execute("UPDATE DriverSponsor SET status = 'Inactive' WHERE driver_sponsor_id = %s",
                        (membership['driver_sponsor_id'],))
            cur.execute("""
                SELECT 1 FROM DriverSponsor WHERE driver_id = %s AND status = 'Active' LIMIT 1
            """, (driver_id,))
            if not cur.fetchone():
                cur.execute("""
                    UPDATE DriverUser SET application_status = 'Dropped'
                    WHERE driver_id = %s AND application_status = 'Approved'
                """, (driver_id,))
            add_required_alert(cur, driver_id, 'status',
                               drop_message(membership['sponsor_name'], membership['points'], reason))
        conn.commit()
        return membership['sponsor_name']
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Admin dashboard summary: a few system-wide counts. Read-only; returns None if the
# database can't be reached so the dashboard still loads.
def get_admin_overview():
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    (SELECT COUNT(*) FROM DriverUser) AS drivers,
                    (SELECT COUNT(DISTINCT driver_id) FROM DriverSponsor WHERE status = 'Active') AS active_drivers,
                    (SELECT COUNT(*) FROM Sponsor) AS sponsors,
                    (SELECT COUNT(*) FROM DriverApp WHERE LOWER(state) = 'pending') AS pending_applications,
                    (SELECT COUNT(*) FROM RewardRedemption WHERE status = 'Requested') AS open_orders,
                    (SELECT COUNT(*) FROM UserAccount WHERE account_locked = TRUE OR login_locked = TRUE) AS locked_accounts
            """)
            return cur.fetchone()
    except Exception as e:
        print(f"Database error: {e}")
        return None
    finally:
        if conn and conn.open:
            conn.close()


@admin_bp.route('/admin/sponsor-users')
@login_required
def admin_sponsor_users():
    require_admin()
    return render_template('admin_sponsor_users.html', sponsor_users=get_sponsor_users(),
                           password_reset=request.args.get('password_reset') == '1')


@admin_bp.route('/admin/sponsor-users/<int:sponsor_user_id>')
@login_required
def admin_sponsor_user(sponsor_user_id):
    require_admin()
    sponsor_user = get_sponsor_user(sponsor_user_id)
    if not sponsor_user:
        abort(404)
    return render_template('admin_sponsor_user.html', sponsor_user=sponsor_user,
                           updated=request.args.get('updated') == '1',
                           locked=request.args.get('locked') == '1')


@admin_bp.route('/admin/sponsor-users/<int:sponsor_user_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_sponsor_user(sponsor_user_id):
    require_admin()
    sponsor_user = get_sponsor_user(sponsor_user_id)
    if not sponsor_user:
        abort(404)

    error = None
    fields = ('first_name', 'last_name', 'username', 'email', 'sponsor_id')
    values: dict = {k: str(sponsor_user[k]) for k in fields}
    values['account_locked'] = bool(sponsor_user['account_locked'])

    if request.method == 'POST':
        check_csrf()
        values = {k: request.form.get(k, '').strip() for k in fields}
        values['email'] = values['email'].lower()
        values['account_locked'] = request.form.get('account_locked') == 'on'
        try:
            if not update_sponsor_user(sponsor_user_id, values):
                abort(404)
            return redirect(f'/admin/sponsor-users/{sponsor_user_id}?updated=1')
        except AdminError as exc:
            error = str(exc)

    return render_template('admin_sponsor_user_form.html', sponsor_user=sponsor_user, values=values,
                           sponsors=get_sponsors(), error=error), (400 if error else 200)


@admin_bp.route('/admin/admin-users')
@login_required
def admin_admin_users():
    require_admin()
    return render_template('admin_admin_users.html', admin_users=get_admin_users())


@admin_bp.route('/admin/admin-users/<int:admin_user_id>')
@login_required
def admin_admin_user(admin_user_id):
    require_admin()
    admin_user = get_admin_user(admin_user_id)
    if not admin_user:
        abort(404)
    return render_template('admin_admin_user.html', admin_user=admin_user,
                           updated=request.args.get('updated') == '1')


@admin_bp.route('/admin/admin-users/<int:admin_user_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_admin_user(admin_user_id):
    require_admin()
    admin_user = get_admin_user(admin_user_id)
    if not admin_user:
        abort(404)

    is_self = admin_user['username'] == g.user['username']
    error = None
    fields = ('first_name', 'last_name', 'username', 'email')
    values: dict = {k: admin_user[k] or '' for k in fields}
    values['account_locked'] = bool(admin_user['account_locked'])

    if request.method == 'POST':
        check_csrf()
        values = {k: request.form.get(k, '').strip() for k in fields}
        values['email'] = values['email'].lower()
        values['account_locked'] = request.form.get('account_locked') == 'on'
        try:
            if is_self and values['account_locked']:
                raise AdminError("You can't lock your own account.")
            if not update_admin_user(admin_user_id, values):
                abort(404)
            if is_self:
                session['username'] = values['username']
            return redirect(f'/admin/admin-users/{admin_user_id}?updated=1')
        except AdminError as exc:
            error = str(exc)

    return render_template('admin_admin_user_form.html', admin_user=admin_user, values=values,
                           is_self=is_self, error=error), (400 if error else 200)


@admin_bp.route('/admin/password', methods=['GET', 'POST'])
@login_required
def admin_change_password():
    require_admin()
    error = None
    if request.method == 'POST':
        check_csrf()
        try:
            change_own_password(g.user['user_id'],
                                request.form.get('current_password', ''),
                                request.form.get('new_password', ''),
                                request.form.get('confirm_password', ''))
            return redirect('/profile?password_changed=1')
        except AdminError as exc:
            error = str(exc)

    return render_template('admin_password_form.html', error=error), (400 if error else 200)


@admin_bp.route('/admin/drivers')
@login_required
def admin_drivers():
    require_admin()
    return render_template('admin_drivers.html', drivers=get_drivers(),
                           locked=request.args.get('locked') == '1',
                           password_reset=request.args.get('password_reset') == '1')


def render_admin_driver(driver, **extra):
    return render_template('admin_driver.html', driver=driver, max_reason=MAX_DROP_REASON_LENGTH, **extra)


@admin_bp.route('/admin/drivers/<int:driver_id>')
@login_required
def admin_driver(driver_id):
    require_admin()
    driver = get_admin_driver(driver_id)
    if not driver:
        abort(404)
    return render_admin_driver(driver, dropped=request.args.get('dropped', type=int))


@admin_bp.route('/admin/drivers/<int:driver_id>/sponsors/<int:sponsor_id>/drop', methods=['POST'])
@login_required
def admin_drop_driver_from_sponsor(driver_id, sponsor_id):
    require_admin()
    check_csrf()
    reason = request.form.get('reason', '')
    try:
        sponsor_name = admin_drop_driver(driver_id, sponsor_id, reason)
    except AdminError as exc:
        driver = get_admin_driver(driver_id)
        if not driver:
            abort(404)
        return render_admin_driver(driver, drop_error=str(exc), drop_sponsor_id=sponsor_id,
                                   drop_reason=reason), 400
    if not sponsor_name:
        abort(404)
    return redirect(f'/admin/drivers/{driver_id}?dropped={sponsor_id}')


@admin_bp.route('/admin/drivers/<int:driver_id>/assume', methods=['POST'])
@login_required
def assume_driver(driver_id):
    require_admin()
    check_csrf()

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT u.user_id, u.username, u.user_type, u.account_locked, u.login_locked, u.auth_version
                FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                WHERE d.driver_id = %s
            """, (driver_id,))
            driver = cur.fetchone()
    finally:
        conn.close()

    if not driver:
        abort(404)
    if driver['account_locked'] or driver['login_locked']:
        return redirect('/admin/drivers?locked=1')

    session['impersonator'] = {'user_id': g.user['user_id'],
                               'username': g.user['username'],
                               'user_type': g.user['user_type'],
                               'auth_version': g.user['auth_version']}
    session['user_id'] = driver['user_id']
    session['username'] = driver['username']
    session['user_type'] = driver['user_type']
    session['auth_version'] = driver['auth_version']
    return redirect('/dashboard')


# Assume a sponsor user: the admin sees the site exactly as that sponsor user does until they
# choose "Return to Admin". Locked accounts can't be assumed, and you can't assume from inside
# another assumed identity.
@admin_bp.route('/admin/sponsor-users/<int:sponsor_user_id>/assume', methods=['POST'])
@login_required
def assume_sponsor_user(sponsor_user_id):
    if session.get('impersonator'):
        abort(403)
    require_admin()
    check_csrf()

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT u.user_id, u.username, u.user_type, u.account_locked, u.login_locked, u.auth_version
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE su.sponsor_user_id = %s
            """, (sponsor_user_id,))
            sponsor_user = cur.fetchone()
    finally:
        conn.close()

    if not sponsor_user:
        abort(404)
    if sponsor_user['account_locked'] or sponsor_user['login_locked']:
        return redirect(f'/admin/sponsor-users/{sponsor_user_id}?locked=1')

    session['impersonator'] = {'user_id': g.user['user_id'],
                               'username': g.user['username'],
                               'user_type': g.user['user_type'],
                               'auth_version': g.user['auth_version'],
                               'return_to': f'/admin/sponsor-users/{sponsor_user_id}'}
    session['user_id'] = sponsor_user['user_id']
    session['username'] = sponsor_user['username']
    session['user_type'] = sponsor_user['user_type']
    session['auth_version'] = sponsor_user['auth_version']
    return redirect('/dashboard')


@admin_bp.route('/admin/stop-assuming', methods=['POST'])
@login_required
def stop_assuming():
    check_csrf()

    original_user = session.get('impersonator')

    if not original_user:
        return redirect('/dashboard')

    session.clear()

    session['user_id'] = original_user['user_id']
    session['username'] = original_user['username']
    session['user_type'] = original_user['user_type']
    session['auth_version'] = original_user['auth_version']

    # Send the admin back to the sponsor user they were viewing as
    if original_user.get('return_to'):
        return redirect(original_user['return_to'])

    if original_user['user_type'] == 'Sponsor':
        return redirect('/sponsor/drivers')

    return redirect('/admin/drivers')

@admin_bp.route('/admin/users/<int:user_id>/reset-password', methods=['GET', 'POST'])
@login_required
def admin_reset_password(user_id):
    require_admin()
    target = get_resettable_user(user_id)
    if not target:
        abort(404)

    error = None
    if request.method == 'POST':
        check_csrf()
        try:
            if not reset_user_password(g.user['user_id'], user_id,
                                       request.form.get('new_password', ''),
                                       request.form.get('confirm_password', '')):
                abort(404)
            if target['user_type'].lower() == 'driver':
                return redirect('/admin/drivers?password_reset=1')
            return redirect('/admin/sponsor-users?password_reset=1')
        except AdminError as exc:
            error = str(exc)

    return render_template('admin_reset_password.html', target=target, error=error), (400 if error else 200)


# Sales reports: a sale is a reward order that wasn't cancelled (cancelled orders are refunded).
# Every report takes the same filters: sponsor, driver (within that sponsor), and a date range
# on when the order was placed (start inclusive, end exclusive, as datetimes or None).
SALE_FILTER = """
    r.status <> 'Cancelled'
    AND (%s IS NULL OR r.sponsor_id = %s)
    AND (%s IS NULL OR r.driver_id = %s)
    AND (%s IS NULL OR r.redeemed_at >= %s)
    AND (%s IS NULL OR r.redeemed_at < %s)
"""


def sale_filter_params(sponsor_id, driver_id, start, end):
    return (sponsor_id, sponsor_id, driver_id, driver_id, start, start, end, end)


def get_sales_by_sponsor(sponsor_id=None, driver_id=None, start=None, end=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # Every sponsor is listed (with zeros), unless one sponsor is chosen
            cur.execute("""
                SELECT s.sponsor_id, s.sponsor_name, s.point_value,
                       COUNT(r.redemption_id) AS total_redemptions,
                       COALESCE(SUM(r.points_spent), 0) AS total_points,
                       COALESCE(SUM(r.points_spent), 0) * s.point_value AS total_sales
                FROM Sponsor s
                LEFT JOIN RewardRedemption r ON r.sponsor_id = s.sponsor_id AND """ + SALE_FILTER + """
                WHERE %s IS NULL OR s.sponsor_id = %s
                GROUP BY s.sponsor_id, s.sponsor_name, s.point_value
                ORDER BY s.sponsor_name
            """, (*sale_filter_params(sponsor_id, driver_id, start, end), sponsor_id, sponsor_id))
            return cur.fetchall()
    finally:
        conn.close()


def get_sales_by_driver(sponsor_id=None, driver_id=None, start=None, end=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.driver_id, d.first_name, d.last_name, s.sponsor_id, s.sponsor_name,
                       COUNT(r.redemption_id) AS total_redemptions,
                       SUM(r.points_spent) AS total_points,
                       SUM(r.points_spent) * s.point_value AS total_sales
                FROM RewardRedemption r
                JOIN DriverUser d ON r.driver_id = d.driver_id
                JOIN Sponsor s ON r.sponsor_id = s.sponsor_id
                WHERE """ + SALE_FILTER + """
                GROUP BY d.driver_id, d.first_name, d.last_name, s.sponsor_id, s.sponsor_name, s.point_value
                ORDER BY s.sponsor_name, total_points DESC, d.last_name, d.first_name
            """, sale_filter_params(sponsor_id, driver_id, start, end))
            return cur.fetchall()
    finally:
        conn.close()


def get_sales_details(sponsor_id=None, driver_id=None, start=None, end=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT r.redemption_id, r.redeemed_at, r.product_name, r.points_spent, r.status,
                       r.points_spent * s.point_value AS sale_amount,
                       s.sponsor_name, d.first_name, d.last_name
                FROM RewardRedemption r
                JOIN DriverUser d ON r.driver_id = d.driver_id
                JOIN Sponsor s ON r.sponsor_id = s.sponsor_id
                WHERE """ + SALE_FILTER + """
                ORDER BY r.redeemed_at DESC, r.redemption_id DESC
            """, sale_filter_params(sponsor_id, driver_id, start, end))
            return cur.fetchall()
    finally:
        conn.close()


def get_sponsor_driver_choices(sponsor_id):
    """Drivers who are or were in one sponsor's program, for the sales report's driver filter."""
    if not sponsor_id:
        return []
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT d.driver_id, d.first_name, d.last_name, u.username
                FROM DriverSponsor ds
                JOIN DriverUser d ON d.driver_id = ds.driver_id
                JOIN UserAccount u ON u.user_id = d.user_id
                WHERE ds.sponsor_id = %s
                ORDER BY d.last_name, d.first_name
            """, (sponsor_id,))
            return cur.fetchall()
    finally:
        conn.close()


def sales_filters(with_driver=True):
    """Sponsor, driver, and date filters from the query string, checked. A driver can only be
    chosen within a sponsor. Returns a dict; 'error' is set if a filter is invalid."""
    sponsors = get_sponsors()
    sponsor_id = request.args.get('sponsor_id', type=int)
    driver_id = request.args.get('driver_id', type=int) if with_driver else None
    error = None
    try:
        start, end, dates = parse_date_range(request.args)
    except ReportFilterError as exc:
        start = end = None
        dates = {key: (request.args.get(key) or '')[:10] for key in ('start', 'end')}
        error = str(exc)
    if sponsor_id and not any(s['sponsor_id'] == sponsor_id for s in sponsors):
        error, sponsor_id = error or 'Choose a valid sponsor.', None
    drivers = get_sponsor_driver_choices(sponsor_id)
    if driver_id and not sponsor_id:
        error, driver_id = error or 'Choose a sponsor before choosing a driver.', None
    elif driver_id and not any(d['driver_id'] == driver_id for d in drivers):
        error, driver_id = error or "Choose one of this sponsor's drivers.", None
    query = {'sponsor_id': sponsor_id, 'driver_id': driver_id,
             'start': dates['start'], 'end': dates['end']}
    return {
        'sponsors': sponsors, 'drivers': drivers, 'error': error,
        'sponsor_id': sponsor_id, 'driver_id': driver_id, 'start': start, 'end': end, 'dates': dates,
        'range_label': date_range_label(dates if not error else {}),
        'filtered': any(query.values()),
        'sales_query': urlencode({key: value for key, value in query.items() if value}),
    }


@admin_bp.route('/admin/reports')
@login_required
def admin_reports():
    require_admin()
    detailed = request.args.get('view') == 'detailed'
    f = sales_filters()
    args = (f['sponsor_id'], f['driver_id'], f['start'], f['end'])
    ok = not f['error']
    return render_template('admin_reports.html', detailed=detailed, filters=f,
                           sponsor_sales=get_sales_by_sponsor(*args) if ok else [],
                           driver_sales=get_sales_by_driver(*args) if ok and not detailed else [],
                           sales_details=get_sales_details(*args) if ok and detailed else [],
                           selected_sponsor_id=f['sponsor_id'],
                           sales_query=f['sales_query']), (400 if f['error'] else 200)


def get_point_report(driver_id=None, sponsor_id=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.first_name, d.last_name, p.datetime, p.points_change, p.reason,
                       COALESCE(CONCAT(su.first_name, ' ', su.last_name), 'System') AS changed_by,
                       s.sponsor_name
                FROM PointChangeLog p
                JOIN DriverSponsor ds ON p.driver_sponsor_id = ds.driver_sponsor_id
                JOIN DriverUser d ON ds.driver_id = d.driver_id
                JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                LEFT JOIN SponsorUser su ON p.sponsor_user_id = su.sponsor_user_id
                WHERE (%s IS NULL OR ds.driver_id = %s)
                  AND (%s IS NULL OR ds.sponsor_id = %s)
                ORDER BY p.datetime DESC, p.point_log_id DESC
            """, (driver_id, driver_id, sponsor_id, sponsor_id))
            return cur.fetchall()
    finally:
        conn.close()


@admin_bp.route('/admin/reports/points')
@login_required
def admin_point_report():
    require_admin()
    driver_id = request.args.get('driver_id', type=int)
    sponsor_id = request.args.get('sponsor_id', type=int)
    return render_template(
        'admin_point_report.html',
        drivers=get_drivers(),
        sponsors=get_sponsors(),
        report=get_point_report(driver_id, sponsor_id),
        selected_driver_id=driver_id,
        selected_sponsor_id=sponsor_id,
    )


# Invoices: the program's fee is 1% of each sponsor's sales. One invoice per sponsor for the
# chosen dates, with a line per driver: their purchases, sales, and the fee those sales generated.
FEE_RATE = Decimal('0.01')
FEE_PERCENT = f'{(FEE_RATE * 100).normalize():f}'  # "1"


def fee_for(amount):
    return (Decimal(str(amount or 0)) * FEE_RATE).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def build_invoices(sponsor_id, start, end):
    """One invoice per sponsor (or just the chosen one), including sponsors with no sales."""
    sponsors = get_sales_by_sponsor(sponsor_id, None, start, end)
    lines = get_sales_by_driver(sponsor_id, None, start, end)
    invoices = []
    for sponsor in sponsors:
        drivers = []
        for line in lines:
            if line['sponsor_id'] == sponsor['sponsor_id']:
                sales = Decimal(str(line['total_sales'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                drivers.append({**line, 'sales': sales, 'fee': fee_for(sales)})
        invoices.append({
            **sponsor,
            'drivers': drivers,
            'sales': sum((d['sales'] for d in drivers), Decimal('0.00')),
            # The total is the sum of the driver lines, so the invoice always adds up
            'fee_due': sum((d['fee'] for d in drivers), Decimal('0.00')),
        })
    return invoices


def invoice_filters():
    """Sponsor and date filters for invoices (no driver filter: an invoice covers every driver)."""
    f = sales_filters(with_driver=False)
    query = {'sponsor_id': f['sponsor_id'], 'start': f['dates']['start'], 'end': f['dates']['end']}
    f['filtered'] = any(query.values())
    f['sales_query'] = urlencode({key: value for key, value in query.items() if value})
    return f


@admin_bp.route('/admin/reports/invoices')
@login_required
def admin_invoices():
    require_admin()
    f = invoice_filters()
    invoices = [] if f['error'] else build_invoices(f['sponsor_id'], f['start'], f['end'])
    return render_template('admin_invoices.html', filters=f, invoices=invoices,
                           fee_percent=FEE_PERCENT, issued=date.today(),
                           selected_sponsor_id=f['sponsor_id'],
                           invoice_query=f['sales_query']), (400 if f['error'] else 200)


def csv_safe(value):
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


@admin_bp.route('/admin/reports/download/<report>')
@login_required
def admin_report_csv(report):
    require_admin()
    sponsor_id = request.args.get('sponsor_id', type=int)
    driver_id = request.args.get('driver_id', type=int)

    if report in ('sales-by-sponsor', 'sales-by-driver', 'sales-details'):
        f = sales_filters()
        if f['error']:
            abort(400)
        args = (f['sponsor_id'], f['driver_id'], f['start'], f['end'])
    if report == 'sales-by-sponsor':
        header = ['Sponsor', 'Redemptions', 'Points Spent', 'Sales']
        rows = [[r['sponsor_name'], r['total_redemptions'], r['total_points'], f"{r['total_sales']:.2f}"]
                for r in get_sales_by_sponsor(*args)]
    elif report == 'sales-by-driver':
        header = ['Driver', 'Sponsor', 'Redemptions', 'Points Spent', 'Sales']
        rows = [[f"{r['first_name']} {r['last_name']}", r['sponsor_name'], r['total_redemptions'],
                 r['total_points'], f"{r['total_sales']:.2f}"]
                for r in get_sales_by_driver(*args)]
    elif report == 'sales-details':
        header = ['Date', 'Driver', 'Sponsor', 'Product', 'Points Spent', 'Sale', 'Status']
        rows = [[r['redeemed_at'], f"{r['first_name']} {r['last_name']}", r['sponsor_name'], r['product_name'],
                 r['points_spent'], f"{r['sale_amount']:.2f}", r['status']]
                for r in get_sales_details(*args)]
    elif report == 'invoices':
        f = invoice_filters()
        if f['error']:
            abort(400)
        period = f['range_label']
        header = ['Sponsor', 'Period', 'Driver', 'Purchases', 'Points Spent', 'Sales', f'Fee ({FEE_PERCENT}%)']
        rows = []
        for invoice in build_invoices(f['sponsor_id'], f['start'], f['end']):
            for line in invoice['drivers']:
                rows.append([invoice['sponsor_name'], period, f"{line['first_name']} {line['last_name']}",
                             line['total_redemptions'], line['total_points'], f"{line['sales']:.2f}", f"{line['fee']:.2f}"])
            rows.append([invoice['sponsor_name'], period, 'Total fee due', invoice['total_redemptions'],
                         invoice['total_points'], f"{invoice['sales']:.2f}", f"{invoice['fee_due']:.2f}"])
    elif report == 'audit-log':
        audit = build_admin_audit_log()
        if audit['filters']['error']:
            abort(400)
        header, rows = audit_csv_rows(audit['events'], with_sponsor=True)
    elif report == 'points':
        header = ['Driver', 'Date', 'Change', 'Changed By', 'Reason', 'Sponsor']
        rows = [[f"{r['first_name']} {r['last_name']}", r['datetime'], r['points_change'],
                 r['changed_by'], r['reason'], r['sponsor_name'] or '']
                for r in get_point_report(driver_id, sponsor_id)]
    else:
        abort(404)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows([[csv_safe(value) for value in row] for row in rows])
    return Response(output.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename={report}.csv'})


def build_admin_audit_log():
    """Audit log filters (sponsor, category, dates) from the query string -> the page/CSV data."""
    f = sales_filters(with_driver=False)
    category = request.args.get('category', '')
    if category not in ('', *AUDIT_CATEGORIES):
        f['error'], category = f['error'] or 'Choose a valid audit log category.', ''
    events = []
    if not f['error']:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                events = audit_events(cur, sponsor_id=f['sponsor_id'], category=category,
                                      start=f['start'], end=f['end'])
        finally:
            conn.close()

    filters = {'sponsor_id': f['sponsor_id'], 'category': category,
               'start': f['dates']['start'], 'end': f['dates']['end']}
    query = urlencode({key: value for key, value in filters.items() if value})
    return {
        'filters': f, 'category': category, 'categories': AUDIT_CATEGORIES, 'events': events,
        'counts': {key: sum(1 for e in events if e['category'] == key) for key in AUDIT_CATEGORIES},
        'range_label': f['range_label'], 'filtered': any(filters.values()),
        'card_links': {key: '/admin/audit-log?' + urlencode(
                           {k: v for k, v in {**filters, 'category': key}.items() if v})
                       for key in AUDIT_CATEGORIES},
        'csv_url': '/admin/reports/download/audit-log' + ('?' + query if query else ''),
        'selected_sponsor_id': f['sponsor_id'],
    }


@admin_bp.route('/admin/audit-log')
@login_required
def admin_audit_log():
    require_admin()
    report = build_admin_audit_log()
    return render_template('admin_audit_log.html', **report), (400 if report['filters']['error'] else 200)


@admin_bp.route('/admin/application-log')
@login_required
def admin_application_log():
    # The application log is now one category of the full audit log
    require_admin()
    sponsor_id = request.args.get('sponsor_id', type=int)
    return redirect('/admin/audit-log?category=applications'
                    + (f'&sponsor_id={sponsor_id}' if sponsor_id else ''))
