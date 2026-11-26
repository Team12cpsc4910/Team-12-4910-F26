import csv
import io
import re

import pymysql
from flask import Blueprint, render_template, request, redirect, session, g, abort, Response
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db_connection
from routes.applications import get_sponsors
from security import login_required, check_csrf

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
                       u.username, u.email, u.account_locked, s.sponsor_name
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
                       u.username, u.email, u.account_locked, u.failed_logins,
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
        with conn.cursor() as cur:
            cur.execute('SELECT user_id FROM SponsorUser WHERE sponsor_user_id = %s FOR UPDATE',
                        (sponsor_user_id,))
            sponsor_user = cur.fetchone()
            if not sponsor_user:
                return False

            cur.execute('SELECT sponsor_id FROM Sponsor WHERE sponsor_id = %s', (values['sponsor_id'],))
            if not cur.fetchone():
                raise AdminError('Choose a sponsor company.')

            cur.execute("""
                SELECT user_id FROM UserAccount
                WHERE (username = %s OR email = %s) AND user_id != %s
            """, (values['username'], values['email'], sponsor_user['user_id']))
            if cur.fetchone():
                raise AdminError('That username or email is already used by another account.')

            cur.execute("""
                UPDATE UserAccount
                SET username = %s, email = %s, account_locked = %s
                WHERE user_id = %s
            """, (values['username'], values['email'], values['account_locked'], sponsor_user['user_id']))
            if not values['account_locked']:
                cur.execute('UPDATE UserAccount SET failed_logins = 0 WHERE user_id = %s',
                            (sponsor_user['user_id'],))

            cur.execute("""
                UPDATE SponsorUser
                SET first_name = %s, last_name = %s, sponsor_id = %s
                WHERE sponsor_user_id = %s
            """, (values['first_name'], values['last_name'], values['sponsor_id'], sponsor_user_id))
        conn.commit()
        return True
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
                       u.username, u.email, u.account_locked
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
                       u.username, u.email, u.account_locked, u.failed_logins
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
            cur.execute('SELECT user_id FROM AdminUser WHERE admin_user_id = %s FOR UPDATE',
                        (admin_user_id,))
            admin_user = cur.fetchone()
            if not admin_user:
                return False

            cur.execute("""
                SELECT user_id FROM UserAccount
                WHERE (username = %s OR email = %s) AND user_id != %s
            """, (values['username'], values['email'], admin_user['user_id']))
            if cur.fetchone():
                raise AdminError('That username or email is already used by another account.')

            cur.execute("""
                UPDATE UserAccount
                SET username = %s, email = %s, account_locked = %s
                WHERE user_id = %s
            """, (values['username'], values['email'], values['account_locked'], admin_user['user_id']))
            if not values['account_locked']:
                cur.execute('UPDATE UserAccount SET failed_logins = 0 WHERE user_id = %s',
                            (admin_user['user_id'],))

            cur.execute("""
                UPDATE AdminUser
                SET first_name = %s, last_name = %s
                WHERE admin_user_id = %s
            """, (values['first_name'], values['last_name'], admin_user_id))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def validate_new_password(new_password, confirm_password):
    if not 8 <= len(new_password) <= 128:
        raise AdminError('Password must be 8–128 characters.')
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
            cur.execute('SELECT password_hash FROM UserAccount WHERE user_id = %s FOR UPDATE', (user_id,))
            account = cur.fetchone()
            if not account or not check_password_hash(account['password_hash'], current_password):
                raise AdminError('Your current password is incorrect.')
            if check_password_hash(account['password_hash'], new_password):
                raise AdminError('Your new password must be different from your current password.')

            cur.execute('UPDATE UserAccount SET password_hash = %s WHERE user_id = %s',
                        (generate_password_hash(new_password), user_id))

            try:
                cur.execute("""
                    INSERT INTO PasswordChangeLog (user_id, changed_by_user_id, change_type)
                    VALUES (%s, %s, 'Self Change')
                """, (user_id, user_id))
            except pymysql.MySQLError as e:
                print(f"Password change log error: {e}")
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

            try:
                cur.execute("""
                    INSERT INTO PasswordChangeLog (user_id, changed_by_user_id, change_type)
                    VALUES (%s, %s, 'Admin Reset')
                """, (user_id, admin_user_id))
            except pymysql.MySQLError as e:
                print(f"Password change log error: {e}")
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
                    u.username, u.account_locked, d.application_status,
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
                    (SELECT COUNT(*) FROM UserAccount WHERE account_locked = TRUE) AS locked_accounts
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
                           updated=request.args.get('updated') == '1')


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


@admin_bp.route('/admin/drivers/<int:driver_id>/assume', methods=['POST'])
@login_required
def assume_driver(driver_id):
    require_admin()
    check_csrf()

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT u.user_id, u.username, u.user_type, u.account_locked
                FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                WHERE d.driver_id = %s
            """, (driver_id,))
            driver = cur.fetchone()
    finally:
        conn.close()

    if not driver:
        abort(404)
    if driver['account_locked']:
        return redirect('/admin/drivers?locked=1')

    session['impersonator'] = {'user_id': g.user['user_id'],
                               'username': g.user['username'],
                               'user_type': g.user['user_type']}
    session['user_id'] = driver['user_id']
    session['username'] = driver['username']
    session['user_type'] = driver['user_type']
    # Start impersonation with a clean sponsorship/cart context
    session.pop('active_sponsor_id', None)
    session.pop('cart', None)
    return redirect('/dashboard')


@admin_bp.route('/admin/stop-assuming', methods=['POST'])
def stop_assuming():
    check_csrf()
    admin = session.pop('impersonator', None)
    if not admin:
        return redirect('/dashboard')

    session['user_id'] = admin['user_id']
    session['username'] = admin['username']
    session['user_type'] = admin['user_type']
    session.pop('active_sponsor_id', None)
    session.pop('cart', None)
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


def get_sales_by_sponsor():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.sponsor_id, s.sponsor_name,
                       COUNT(r.redemption_id) AS total_redemptions,
                       COALESCE(SUM(r.points_spent), 0) AS total_points,
                       COALESCE(SUM(r.points_spent), 0) * s.point_value AS total_sales
                FROM Sponsor s
                LEFT JOIN RewardRedemption r ON r.sponsor_id = s.sponsor_id
                GROUP BY s.sponsor_id, s.sponsor_name, s.point_value
                ORDER BY s.sponsor_name
            """)
            return cur.fetchall()
    finally:
        conn.close()


def get_sales_by_driver(sponsor_id=None):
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
                WHERE %s IS NULL OR r.sponsor_id = %s
                GROUP BY d.driver_id, d.first_name, d.last_name, s.sponsor_id, s.sponsor_name, s.point_value
                ORDER BY s.sponsor_name, total_points DESC, d.last_name, d.first_name
            """, (sponsor_id, sponsor_id))
            return cur.fetchall()
    finally:
        conn.close()


def get_sales_details(sponsor_id=None):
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
                WHERE %s IS NULL OR r.sponsor_id = %s
                ORDER BY r.redeemed_at DESC, r.redemption_id DESC
            """, (sponsor_id, sponsor_id))
            return cur.fetchall()
    finally:
        conn.close()


@admin_bp.route('/admin/reports')
@login_required
def admin_reports():
    require_admin()
    sponsor_id = request.args.get('sponsor_id', type=int)
    detailed = request.args.get('view') == 'detailed'
    return render_template('admin_reports.html', detailed=detailed,
                           sponsor_sales=get_sales_by_sponsor(),
                           driver_sales=None if detailed else get_sales_by_driver(sponsor_id),
                           sales_details=get_sales_details(sponsor_id) if detailed else None,
                           selected_sponsor_id=sponsor_id)


def get_point_report(driver_id=None, sponsor_id=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.first_name, d.last_name, p.datetime, p.points_change, p.reason,
                       COALESCE(CONCAT(su.first_name, ' ', su.last_name), 'System') AS changed_by,
                       s.sponsor_name
                FROM PointChangeLog p
                JOIN DriverUser d ON p.driver_id = d.driver_id
                LEFT JOIN SponsorUser su ON p.sponsor_user_id = su.sponsor_user_id
                LEFT JOIN Sponsor s ON su.sponsor_id = s.sponsor_id
                WHERE (%s IS NULL OR p.driver_id = %s)
                  AND (%s IS NULL OR EXISTS (
                      SELECT 1 FROM DriverSponsor ds
                      WHERE ds.driver_id = p.driver_id AND ds.sponsor_id = %s
                  ))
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

    if report == 'sales-by-sponsor':
        header = ['Sponsor', 'Redemptions', 'Points Spent', 'Sales']
        rows = [[r['sponsor_name'], r['total_redemptions'], r['total_points'], f"{r['total_sales']:.2f}"]
                for r in get_sales_by_sponsor()]
    elif report == 'sales-by-driver':
        header = ['Driver', 'Sponsor', 'Redemptions', 'Points Spent', 'Sales']
        rows = [[f"{r['first_name']} {r['last_name']}", r['sponsor_name'], r['total_redemptions'],
                 r['total_points'], f"{r['total_sales']:.2f}"]
                for r in get_sales_by_driver(sponsor_id)]
    elif report == 'sales-details':
        header = ['Date', 'Driver', 'Sponsor', 'Product', 'Points Spent', 'Sale', 'Status']
        rows = [[r['redeemed_at'], f"{r['first_name']} {r['last_name']}", r['sponsor_name'], r['product_name'],
                 r['points_spent'], f"{r['sale_amount']:.2f}", r['status']]
                for r in get_sales_details(sponsor_id)]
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


def get_application_log(sponsor_id=None):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT l.app_log_id, l.datetime, l.reason, a.app_id, a.state,
                       d.first_name, d.last_name, s.sponsor_name
                FROM DriverAppLog l
                JOIN DriverApp a ON l.app_id = a.app_id
                JOIN DriverUser d ON a.driver_id = d.driver_id
                JOIN Sponsor s ON a.sponsor_id = s.sponsor_id
                WHERE %s IS NULL OR a.sponsor_id = %s
                ORDER BY l.datetime DESC, l.app_log_id DESC
            """, (sponsor_id, sponsor_id))
            return cur.fetchall()
    finally:
        conn.close()


@admin_bp.route('/admin/application-log')
@login_required
def admin_application_log():
    require_admin()
    sponsor_id = request.args.get('sponsor_id', type=int)
    return render_template('admin_application_log.html', sponsors=get_sponsors(),
                           log=get_application_log(sponsor_id), selected_sponsor_id=sponsor_id)