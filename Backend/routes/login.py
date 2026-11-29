import csv
import io

from flask import Blueprint, request, render_template, session, redirect, g, Response
from markupsafe import escape
from werkzeug.security import check_password_hash, generate_password_hash
import secrets
from database import get_db_connection
from db_procs import call_proc
from security import login_required, check_csrf
from routes.rewards import get_sponsor_catalog, require_role, CatalogValidationError
from routes.admin import change_own_password, AdminError, csv_safe, get_admin_overview
from pymysql.cursors import DictCursor

DUMMY_PASSWORD_HASH = generate_password_hash(
    secrets.token_urlsafe(32)
)

auth_bp = Blueprint('auth', __name__)

# index.html stays plain HTML because Amplify serves it as-is (no Jinja), so a failed login
# re-shows the page with the error placed where this HTML comment sits in the login card.
LOGIN_ERROR_MARKER = '<!-- login-error -->'


def login_page_with_error(message, username=''):
    page = render_template('index.html')
    page = page.replace(LOGIN_ERROR_MARKER,
                        f'<p class="auth-error" role="alert">{escape(message)}</p>', 1)
    # Keep what they typed so only the password needs re-entering
    if username:
        page = page.replace('name="username"',
                            f'name="username" value="{escape(username[:50])}"', 1)
    return page

def record_login(user_id, status='Success'):
    if user_id is None:
        # LoginAttemptLog.user_id is NOT NULL + FK to UserAccount, so unknown
        # usernames have no row to reference and cannot be logged.
        return
    try:
        call_proc('CreateLoginLog', user_id, status)
    except Exception as e:
        print(f"Login log error: {e}")

@auth_bp.route('/login', methods=['POST'])
def login():
    username = (request.form.get('username') or '').strip()
    password = request.form.get('password') or ''

    if not username or not password:
        return login_page_with_error('Enter your username and password.', username)

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT user_id, username, password_hash,
                       user_type, account_locked,
                       login_locked, auth_version
                FROM UserAccount
                WHERE username = %s
                FOR UPDATE
            """, (username,))

            user = cur.fetchone()

            valid = bool(
                user and check_password_hash(
                    user['password_hash'],
                    password
                )
            )

            blocked = False

            if user:
                blocked = (
                    user['account_locked']
                    or user['login_locked']
                )

                if blocked:
                    status = 'Locked'
                elif valid:
                    status = 'Success'
                else:
                    status = 'Failure'

                cur.execute(
                    'CALL CreateLoginLog(%s, %s)',
                    (user['user_id'], status)
                )

            else:
                check_password_hash(
                    DUMMY_PASSWORD_HASH,
                    password
                )

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

    if user and valid and not blocked:
        session.clear()

        session.update(
            user_id=user['user_id'],
            username=user['username'],
            user_type=user['user_type'],
            auth_version=user['auth_version']
        )

        # Pick a default active sponsor so the first dashboard render isn't blank
        if user['user_type'] == 'Driver':
            conn2 = get_db_connection()
            try:
                with conn2.cursor() as cur:
                    cur.execute("""
                        SELECT ds.sponsor_id
                        FROM DriverSponsor ds
                        JOIN DriverUser d ON d.driver_id = ds.driver_id
                        WHERE d.user_id = %s AND ds.status = 'Active'
                        ORDER BY ds.joined_at LIMIT 1
                    """, (user['user_id'],))
                    row = cur.fetchone()
                session['active_sponsor_id'] = row['sponsor_id'] if row else None
            finally:
                conn2.close()

        record_login(user['user_id'], 'Success')
        return redirect('/dashboard')

    return login_page_with_error(
        'Invalid username or password. '
        'If your account is locked, use Forgot password '
        'or contact an administrator.',
        username
    )

def get_sponsor_point_report(username):
    report = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor(DictCursor) as cur:
            cur.execute("""
                SELECT su.sponsor_id
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            sponsor = cur.fetchone()

            if sponsor:
                cur.execute("""
                    SELECT d.first_name,
                           d.last_name,
                           p.`datetime`,
                           p.points_change,
                           p.reason,
                           COALESCE(
                               NULLIF(TRIM(CONCAT_WS(' ', su.first_name, su.last_name)), ''),
                               'Unknown'
                           ) AS changed_by
                    FROM PointChangeLog p
                    JOIN DriverSponsor ds ON ds.driver_sponsor_id = p.driver_sponsor_id
                    JOIN DriverUser    d  ON d.driver_id          = ds.driver_id
                    LEFT JOIN SponsorUser su
                           ON p.sponsor_user_id = su.sponsor_user_id
                          AND su.sponsor_id     = ds.sponsor_id
                    WHERE ds.sponsor_id = %s
                    ORDER BY p.`datetime` DESC, p.point_log_id DESC
                """, (sponsor['sponsor_id'],))
                report = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return report


@auth_bp.route('/sponsor/point-report/download')
@login_required
def sponsor_point_report_csv():
    require_role('Sponsor')
    rows = [[f"{r['first_name']} {r['last_name']}", r['datetime'], r['points_change'], r['changed_by'], r['reason']]
            for r in get_sponsor_point_report(g.user['username'])]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Driver', 'Date', 'Change', 'Changed By', 'Reason'])
    writer.writerows([[csv_safe(value) for value in row] for row in rows])
    return Response(output.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=driver-point-report.csv'})


@auth_bp.route('/dashboard')
def dashboard():
    if g.user is None:
        return redirect('/')

    current_user = session['username']
    user_type = session.get('user_type')

    if user_type == "Admin":
        return render_template('admin_dashboard.html', overview=get_admin_overview())

    elif user_type == "Sponsor":
        catalog_filters = {key: request.args.get(key, '') for key in
                           ('search', 'availability', 'min_points', 'max_points', 'sort')}
        try:
            catalog = get_sponsor_catalog(
                session.get('user_id'),
                search=catalog_filters['search'].strip()[:100],
                availability=catalog_filters['availability'],
                min_points=catalog_filters['min_points'],
                max_points=catalog_filters['max_points'],
                sort=catalog_filters['sort'] or 'name'
            )
            catalog_error = None
        except CatalogValidationError as exc:
            catalog = []
            catalog_error = str(exc)

        return render_template(
            'sponsor_dashboard.html',
            report=get_sponsor_point_report(current_user),
            catalog=catalog,
            catalog_filters=catalog_filters,
            catalog_error=catalog_error,
        )

    elif user_type == "Driver":
        driver_name = g.driver['first_name'] if g.driver else None
        status = g.driver['application_status'] if g.driver else None
        active = g.active_sponsor

        points = active['points'] if active else 0
        sponsor_name = active['sponsor_name'] if active else None
        approved = active is not None
        dropped = status == 'Dropped'
        dropped_by = sponsor_name if dropped else None
        rejected = status == 'Rejected'

        history = []
        catalog = []
        redemptions = []

        if g.driver:
            conn = get_db_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT p.datetime,
                               p.points_change,
                               p.reason,
                               s.sponsor_name,
                               COALESCE(CONCAT(su.first_name, ' ', su.last_name), 'System') AS changed_by
                        FROM PointChangeLog p
                        JOIN DriverSponsor ds ON p.driver_sponsor_id = ds.driver_sponsor_id
                        JOIN Sponsor s ON ds.sponsor_id = s.sponsor_id
                        LEFT JOIN SponsorUser su ON p.sponsor_user_id = su.sponsor_user_id
                        WHERE ds.driver_id = %s
                        ORDER BY p.datetime DESC
                    """, (g.driver['driver_id'],))
                    history = cur.fetchall()

                    cur.execute("""
                        SELECT r.redemption_id, r.product_name, r.points_spent,
                               r.status, r.redeemed_at, r.fulfilled_at,
                               s.sponsor_name
                        FROM RewardRedemption r
                        LEFT JOIN Sponsor s ON s.sponsor_id = r.sponsor_id
                        WHERE r.driver_id = %s
                        ORDER BY r.redeemed_at DESC, r.redemption_id DESC
                    """, (g.driver['driver_id'],))
                    redemptions = cur.fetchall()

                    if active:
                        cur.execute("""
                            SELECT product_id, product_name, description, point_cost,
                                   availability AS available
                            FROM ProductCatalog
                            WHERE sponsor_id = %s AND catalog_enabled = TRUE
                              AND content_rating IN ('G', 'PG')
                            ORDER BY product_name
                        """, (active['sponsor_id'],))
                        catalog = cur.fetchall()
            except Exception as e:
                print(f"Database error: {e}")
            finally:
                conn.close()

        redeemable = [item for item in catalog if item['available'] and 0 < item['point_cost']]
        affordable = sorted((item for item in redeemable if item['point_cost'] <= points),
                            key=lambda item: item['point_cost'], reverse=True)[:4]
        next_reward = None if affordable else min(redeemable, key=lambda item: item['point_cost'], default=None)

        return render_template(
            'driver_dashboard.html',
            driver_name=driver_name,
            sponsor_name=sponsor_name,
            status=status,
            affordable=affordable,
            next_reward=next_reward,
            points=points,
            history=history,
            catalog=catalog,
            redemptions=redemptions,
            approved=approved,
            dropped=dropped,
            dropped_by=dropped_by,
            rejected=rejected
        )

    else:
        session.clear()
        return redirect('/')


@auth_bp.route('/profile', methods=['GET', 'POST'])
def profile():
    if g.user is None:
        return redirect('/')

    current_user = session['username']
    user_type = session.get('user_type')

    error = None
    submitted = {}
    if request.method == 'POST':
        check_csrf()
        submitted = {k: request.form.get(k, '').strip() for k in ('first_name', 'last_name', 'email')}
        error = profile_error(**submitted)

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:

            # Emails are unique, so say so instead of failing on the UPDATE
            if request.method == 'POST' and not error:
                cur.execute('SELECT 1 FROM UserAccount WHERE email = %s AND username <> %s',
                            (submitted['email'], current_user))
                if cur.fetchone():
                    error = 'That email address is already used by another account.'

            if request.method == 'POST' and not error:
                new_email = submitted['email']
                first_name = submitted['first_name']
                last_name = submitted['last_name']

                cur.execute("""
                    UPDATE UserAccount
                    SET email = %s
                    WHERE username = %s
                """, (new_email, current_user))

                if user_type == 'Admin':
                    cur.execute("""
                        UPDATE AdminUser
                        SET first_name = %s,
                            last_name = %s
                        WHERE user_id = (
                            SELECT user_id
                            FROM UserAccount
                            WHERE username = %s
                        )
                    """, (first_name, last_name, current_user))

                elif user_type == 'Sponsor':
                    cur.execute("""
                        UPDATE SponsorUser
                        SET first_name = %s,
                            last_name = %s
                        WHERE user_id = (
                            SELECT user_id
                            FROM UserAccount
                            WHERE username = %s
                        )
                    """, (first_name, last_name, current_user))

                elif user_type == 'Driver':
                    cur.execute("""
                        UPDATE DriverUser
                        SET first_name = %s,
                            last_name = %s
                        WHERE user_id = (
                            SELECT user_id
                            FROM UserAccount
                            WHERE username = %s
                        )
                    """, (first_name, last_name, current_user))

                conn.commit()
                # Redirect so a refresh doesn't resubmit the form
                return redirect('/profile?saved=1')

            if user_type == 'Admin':
                cur.execute("""
                    SELECT
                        u.username,
                        u.email,
                        u.user_type,
                        a.first_name,
                        a.last_name
                    FROM UserAccount u
                    JOIN AdminUser a
                        ON u.user_id = a.user_id
                    WHERE u.username = %s
                """, (current_user,))

            elif user_type == 'Sponsor':
                cur.execute("""
                    SELECT
                        u.username,
                        u.email,
                        u.user_type,
                        s.first_name,
                        s.last_name
                    FROM UserAccount u
                    JOIN SponsorUser s
                        ON u.user_id = s.user_id
                    WHERE u.username = %s
                """, (current_user,))

            elif user_type == 'Driver':
                cur.execute("""
                    SELECT
                        u.username,
                        u.email,
                        u.user_type,
                        d.first_name,
                        d.last_name
                    FROM UserAccount u
                    JOIN DriverUser d
                        ON u.user_id = d.user_id
                    WHERE u.username = %s
                """, (current_user,))

            user = cur.fetchone()

    finally:
        conn.close()

    # Keep what the user typed so they only have to fix the problem
    if error and user:
        user = dict(user, **submitted)

    return render_template('profile.html', user=user, error=error,
                           saved=request.args.get('saved') == '1',
                           password_changed=request.args.get('password_changed') == '1'), (400 if error else 200)


PROFILE_NAME_MAX = 50
PROFILE_EMAIL_MAX = 100


def profile_error(first_name, last_name, email):
    """Message for the first problem with the submitted profile fields, or None."""
    if not first_name or not last_name:
        return 'Please enter your first and last name.'
    if len(first_name) > PROFILE_NAME_MAX or len(last_name) > PROFILE_NAME_MAX:
        return f'Names must be {PROFILE_NAME_MAX} characters or fewer.'
    if not email or '@' not in email or ' ' in email or len(email) > PROFILE_EMAIL_MAX:
        return 'Please enter a valid email address.'
    return None

# Change Password: any real (database) account changes its own password by confirming the current
# one. Reuses the admin page's change_own_password, so complexity rules and logging stay in one place.
@auth_bp.route('/password', methods=['GET', 'POST'])
@login_required
def change_password():
    # An admin assuming a driver is acting as that driver, so they can't change the driver's password
    if session.get('impersonator'):
        return redirect('/profile')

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

    return render_template('password_form.html', error=error), (400 if error else 200)


@auth_bp.route('/logout')
def logout():
    session.clear()
    return redirect('/')

@auth_bp.get('/login-history')
@login_required
def login_history():
    from datetime import date
    from flask import abort

    if session.get('impersonator'):
        abort(403)

    admin = g.user['user_type'].lower() == 'admin'

    if admin:
        from routes.admin import require_admin
        require_admin()

    start = request.args.get('start', '')
    end = request.args.get('end', '')

    sort = 'ASC' if request.args.get('sort') == 'asc' else 'DESC'

    conditions = []
    params = []

    if not admin:
        conditions.append('l.user_id = %s')
        params.append(g.user['user_id'])

    try:
        if start:
            conditions.append('l.datetime >= %s')
            params.append(date.fromisoformat(start))

        if end:
            conditions.append(
                'l.datetime < DATE_ADD(%s, INTERVAL 1 DAY)'
            )
            params.append(date.fromisoformat(end))

        if start and end and start > end:
            abort(400)

    except ValueError:
        abort(400)

    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''

    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT u.username, l.status, l.datetime
                FROM LoginAttemptLog l
                JOIN UserAccount u ON u.user_id = l.user_id
                """
                + where
                + ' ORDER BY l.datetime ' + sort
                + ', l.login_log_id ' + sort
                + ' LIMIT 500',
                params
            )

            rows = cur.fetchall()

    finally:
        conn.close()

    return render_template(
        'login_history.html',
        rows=rows,
        start=start,
        end=end,
        sort=sort.lower()
    )
