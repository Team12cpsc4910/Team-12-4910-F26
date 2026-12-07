import pymysql
from flask import Blueprint, render_template, request, session, redirect, abort, g

from accounts import create_account, validate_name_and_email, AccountValidationError
from database import get_db_connection
from db_procs import call_proc
from routes.applications import is_sponsor_session, find_sponsor_id
from security import check_csrf, login_required, with_admin_note

drivers_bp = Blueprint('drivers', __name__)

# Cap on a single point change, so a typo can't hand out a huge balance
MAX_POINTS_PER_CHANGE = 10000
# PointChangeLog.reason is VARCHAR(255)
MAX_REASON_LENGTH = 255


class PointsError(ValueError):
    pass


class DropError(ValueError):
    pass


# Sponsor Drivers tab: every driver in the logged-in sponsor's program, so the sponsor
# can pick one to view.
def get_sponsor_drivers(username):
    drivers = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(cur, username)
            if sponsor_id:
                cur.execute("""
                    SELECT d.driver_id, d.first_name, d.last_name, ds.points,
                           CASE ds.status
                               WHEN 'Active'   THEN 'Approved'
                               WHEN 'Inactive' THEN 'Dropped'
                               ELSE ds.status
                           END AS application_status
                    FROM DriverSponsor ds
                    JOIN DriverUser d ON d.driver_id = ds.driver_id
                    WHERE ds.sponsor_id = %s AND ds.status IN ('Active', 'Inactive')
                    ORDER BY d.last_name, d.first_name
                """, (sponsor_id,))
                drivers = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return drivers


# Driver Profile: one driver's account details, status, and point history, or None if the
# driver doesn't exist or belongs to a different sponsor company.
def get_sponsor_driver(username, driver_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(cur, username)
            if not sponsor_id:
                return None, []
            cur.execute("""
                SELECT d.driver_id, d.first_name, d.last_name, ds.points,
                       CASE ds.status
                           WHEN 'Active'   THEN 'Approved'
                           WHEN 'Inactive' THEN 'Dropped'
                           ELSE ds.status
                       END AS application_status,
                       u.username, u.email, (u.account_locked OR u.login_locked) AS account_locked,
                       s.sponsor_name, ds.driver_sponsor_id
                FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                JOIN DriverSponsor ds ON ds.driver_id = d.driver_id
                JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                WHERE d.driver_id = %s AND ds.sponsor_id = %s
                  AND ds.status IN ('Active', 'Inactive')
            """, (driver_id, sponsor_id))
            driver = cur.fetchone()
            if not driver:
                return None, []

            cur.execute("""
                SELECT p.datetime, p.points_change, p.reason,
                       COALESCE(CONCAT(su.first_name, ' ', su.last_name), 'Unknown') AS changed_by
                FROM PointChangeLog p
                JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
                LEFT JOIN SponsorUser su ON p.sponsor_user_id = su.sponsor_user_id
                WHERE ds.driver_id = %s AND ds.sponsor_id = %s
                ORDER BY p.datetime DESC, p.point_log_id DESC
            """, (driver_id, sponsor_id))
            return driver, cur.fetchall()
    finally:
        conn.close()

@drivers_bp.post('/sponsor/drivers/<int:driver_id>/assume')
@login_required
def sponsor_assume_driver(driver_id):
    check_csrf()

    if g.user['user_type'] != 'Sponsor':
        abort(403)

    if session.get('impersonator'):
        abort(403)

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(
                cur, g.user['username']
            )

            if not sponsor_id:
                abort(403)

            cur.execute("""
                SELECT u.user_id, u.username,
                       u.user_type, u.account_locked,
                       u.login_locked, u.auth_version
                FROM DriverUser d
                JOIN UserAccount u
                    ON d.user_id = u.user_id
                JOIN DriverSponsor ds
                    ON d.driver_id = ds.driver_id
                WHERE d.driver_id = %s
                  AND ds.sponsor_id = %s
                  AND ds.status = 'Active'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM DriverSponsor other
                      WHERE other.driver_id = d.driver_id
                        AND other.sponsor_id != ds.sponsor_id
                  )
            """, (driver_id, sponsor_id))

            driver = cur.fetchone()

    finally:
        conn.close()

    if not driver:
        abort(403)

    if driver['account_locked'] or driver['login_locked']:
        abort(403)

    session['impersonator'] = {
        'user_id': g.user['user_id'],
        'username': g.user['username'],
        'user_type': g.user['user_type'],
        'auth_version': g.user['auth_version'],
        'sponsor_id': sponsor_id
    }

    session['user_id'] = driver['user_id']
    session['username'] = driver['username']
    session['user_type'] = driver['user_type']
    session['auth_version'] = driver['auth_version']
    session['active_sponsor_id'] = sponsor_id

    session.pop('cart', None)
    session.pop('_csrf_token', None)

    return redirect('/dashboard')



@drivers_bp.route('/sponsor/drivers')
def sponsor_drivers():
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    return render_template('sponsor_drivers.html', drivers=get_sponsor_drivers(session['username']),
                           added=request.args.get('added') == '1')


# The logged-in sponsor user's company (id, name, point value), or None if the account isn't linked to one
def get_sponsor_company(username):
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT s.sponsor_id, s.sponsor_name, s.point_value
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                JOIN Sponsor s ON su.sponsor_id = s.sponsor_id
                WHERE u.username = %s
            """, (username,))
            return cur.fetchone()
    except Exception as e:
        print(f"Database error: {e}")
        return None
    finally:
        if conn and conn.open:
            conn.close()


# Add Driver: a sponsor onboards a driver directly into their own program. The driver is
# created already Approved, since the sponsor is adding them without an application.
@drivers_bp.route('/sponsor/drivers/new', methods=['GET', 'POST'])
def add_sponsor_driver():
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    company = get_sponsor_company(session['username'])
    error = None
    values = {}
    if request.method == 'POST':
        check_csrf()
        if not company:
            abort(403)
        values = {k: request.form.get(k, '').strip() for k in ('username', 'email', 'first_name', 'last_name')}
        values['email'] = values['email'].lower()
        # The company always comes from the sponsor's own account, never from the form
        data = {**values, 'sponsor_id': str(company['sponsor_id']), 'company_name': '',
                'password': request.form.get('password', ''),
                'confirm_password': request.form.get('confirm_password', '')}
        try:
            create_account(data, 'Driver', driver_status='Approved')
            return redirect('/sponsor/drivers?added=1')
        except AccountValidationError as exc:
            error = str(exc)

    return render_template('sponsor_driver_form.html', company=company, values=values,
                           error=error), (400 if error else 200)


# Add/Deduct Points: rewards or penalizes an approved driver in the sponsor's program, recording
# the reason and which sponsor user made the change. Returns False if the driver isn't in the
# sponsor's program.
def change_driver_points(username, driver_id, points, reason, *, deduct=False):
    verb = 'deducting' if deduct else 'adding'
    if not points.isdigit() or not 1 <= int(points) <= MAX_POINTS_PER_CHANGE:
        raise PointsError(f'Enter a whole number of points from 1 to {MAX_POINTS_PER_CHANGE:,}.')
    if not reason:
        raise PointsError(f'Enter a reason for {verb} these points.')
    if len(reason) > MAX_REASON_LENGTH:
        raise PointsError(f'The reason must be {MAX_REASON_LENGTH} characters or fewer.')
    change = -int(points) if deduct else int(points)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('ChangeDriverPoints',
                           row['sponsor_user_id'], driver_id, change, with_admin_note(reason),
                           out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise PointsError(str(exc)) from None


def render_driver_profile(driver, history, **extra):
    return render_template('sponsor_driver.html', driver=driver, history=history,
                           max_points=MAX_POINTS_PER_CHANGE, max_reason=MAX_REASON_LENGTH,
                           values=extra.pop('values', {}), **extra)


# Drop Driver: removes an approved driver from the sponsor's program by marking them 'Dropped'.
# Catalog access and point changes require 'Approved', so the driver loses access right away;
# their account, balance, and point history are kept. Returns False if the driver isn't in the
# sponsor's program.
def drop_driver(username, driver_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('DropDriverFromSponsor',
                           row['sponsor_user_id'], driver_id, out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise DropError(str(exc)) from None


# Edit Driver Info: a sponsor corrects a driver's name or email. Username, password, points, and
# status aren't editable here. Returns False if the driver isn't one the sponsor can view.
def update_driver_info(username, driver_id, values):
    validate_name_and_email(values)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('UpdateDriverAccount',
                           row['sponsor_user_id'], driver_id,
                           values['first_name'], values['last_name'], values['email'],
                           out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise AccountValidationError(str(exc)) from None


@drivers_bp.route('/sponsor/drivers/<int:driver_id>')
def sponsor_driver_profile(driver_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    driver, history = get_sponsor_driver(session['username'], driver_id)
    if not driver:
        abort(404)
    points_added = request.args.get('points_added', '')
    points_deducted = request.args.get('points_deducted', '')
    return render_driver_profile(driver, history,
                                 points_added=points_added if points_added.isdigit() else None,
                                 points_deducted=points_deducted if points_deducted.isdigit() else None,
                                 dropped=request.args.get('dropped') == '1',
                                 info_updated=request.args.get('updated') == '1')


@drivers_bp.route('/sponsor/drivers/<int:driver_id>/info', methods=['POST'])
def update_sponsor_driver_info(driver_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    values = {k: request.form.get(k, '').strip() for k in ('first_name', 'last_name', 'email')}
    values['email'] = values['email'].lower()
    try:
        if not update_driver_info(session['username'], driver_id, values):
            abort(404)
    except AccountValidationError as exc:
        driver, history = get_sponsor_driver(session['username'], driver_id)
        if not driver:
            abort(404)
        return render_driver_profile(driver, history, info_values=values, info_error=str(exc)), 400
    return redirect(f'/sponsor/drivers/{driver_id}?updated=1')


@drivers_bp.route('/sponsor/drivers/<int:driver_id>/drop', methods=['POST'])
def drop_sponsor_driver(driver_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    try:
        if not drop_driver(session['username'], driver_id):
            abort(404)
    except DropError as exc:
        driver, history = get_sponsor_driver(session['username'], driver_id)
        if not driver:
            abort(404)
        return render_driver_profile(driver, history, drop_error=str(exc)), 409
    return redirect(f'/sponsor/drivers/{driver_id}?dropped=1')


# Shared by the Add Points and Deduct Points forms; form_name says which form shows the error
def handle_points_form(driver_id, *, deduct):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    form_name = 'deduct' if deduct else 'add'
    values = {k: request.form.get(k, '').strip() for k in ('points', 'reason')}
    try:
        if not change_driver_points(session['username'], driver_id, values['points'], values['reason'],
                                    deduct=deduct):
            abort(404)
    except PointsError as exc:
        driver, history = get_sponsor_driver(session['username'], driver_id)
        if not driver:
            abort(404)
        return render_driver_profile(driver, history, values=values, points_error=str(exc),
                                     error_form=form_name), 400
    from routes.alerts import add_point_alert
    company = get_sponsor_company(session['username'])
    sponsor_name = company['sponsor_name'] if company else 'Your sponsor'
    add_point_alert(driver_id, f"{sponsor_name} {'removed' if deduct else 'added'} "
                               f"{int(values['points']):,} points: {values['reason']}")
    result = 'points_deducted' if deduct else 'points_added'
    return redirect(f"/sponsor/drivers/{driver_id}?{result}={int(values['points'])}")


@drivers_bp.route('/sponsor/drivers/<int:driver_id>/points', methods=['POST'])
def add_sponsor_driver_points(driver_id):
    return handle_points_form(driver_id, deduct=False)


@drivers_bp.route('/sponsor/drivers/<int:driver_id>/points/deduct', methods=['POST'])
def deduct_sponsor_driver_points(driver_id):
    return handle_points_form(driver_id, deduct=True)
