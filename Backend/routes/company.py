import re
from decimal import Decimal

from flask import Blueprint, render_template, request, session, redirect, abort

from database import get_db_connection
from db_procs import call_proc
from accounts import create_account, AccountValidationError
from routes.applications import is_sponsor_session
from routes.drivers import get_sponsor_company
from routes.rewards import effective_point_value, points_per_dollar, reprice_sponsor_catalog
from security import check_csrf

company_bp = Blueprint('company', __name__)

# Sponsor.sponsor_name is VARCHAR(100)
MAX_COMPANY_NAME_LENGTH = 100


class CompanyError(ValueError):
    pass


# Company Profile: renames the logged-in sponsor's own company. The name shows up in the
# driver sign-up and application dropdowns, so it can't match another sponsor's name.
def update_company_name(sponsor_id, name):
    if not name:
        raise CompanyError('Enter a company name.')
    if len(name) > MAX_COMPANY_NAME_LENGTH:
        raise CompanyError(f'Company name must be {MAX_COMPANY_NAME_LENGTH} characters or fewer.')

    try:
        call_proc('RenameSponsor', sponsor_id, name)
    except ValueError as exc:
        raise CompanyError(str(exc)) from None


# Point Value: the dollar value of one of this sponsor's points (Sponsor.point_value is
# DECIMAL(10,2), so whole cents). Changing it reprices the sponsor's GG.deals rewards from their
# dollar prices, in the same transaction. Orders already placed keep the points they cost.
MIN_POINT_VALUE = Decimal('0.01')
MAX_POINT_VALUE = Decimal('100.00')


def parse_point_value(raw):
    raw = (raw or '').strip().lstrip('$').strip()
    if not re.fullmatch(r'\d{1,3}(\.\d{1,2})?|\.\d{1,2}', raw):
        raise CompanyError('Enter a dollar amount like 0.01, with at most 2 decimal places.')
    value = Decimal(raw)
    if not MIN_POINT_VALUE <= value <= MAX_POINT_VALUE:
        raise CompanyError(f'The point value must be from ${MIN_POINT_VALUE} to ${MAX_POINT_VALUE:,.2f}.')
    return value


def update_point_value(sponsor_id, raw):
    """Save the new point value and reprice the catalog; returns how many rewards were repriced."""
    value = parse_point_value(raw)
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('UPDATE Sponsor SET point_value = %s WHERE sponsor_id = %s', (value, sponsor_id))
            repriced = reprice_sponsor_catalog(cur, sponsor_id, value)
        conn.commit()
        return repriced
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Sponsor Users: everyone with a sponsor login at the same company, plus which one is the
# logged-in user, so coworkers can manage each other's access.
def get_company_users(username):
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id, su.sponsor_id
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            me = cur.fetchone()
            if not me:
                return None, []
            cur.execute("""
                SELECT su.sponsor_user_id, su.first_name, su.last_name, u.username, (u.account_locked OR u.login_locked) AS account_locked
                FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE su.sponsor_id = %s
                ORDER BY su.last_name, su.first_name
            """, (me['sponsor_id'],))
            return me['sponsor_user_id'], cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
        return None, []
    finally:
        if conn and conn.open:
            conn.close()


# Deactivate Sponsor User: locks a coworker's login (UserAccount.account_locked, the same flag the
# admin Sponsor Users page uses) so a former employee can't log in. Returns False if the login
# doesn't belong to the same company.
def deactivate_sponsor_user(username, sponsor_user_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id FROM SponsorUser su
                JOIN UserAccount u ON su.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('DeactivateSponsorUser',
                           row['sponsor_user_id'], sponsor_user_id, out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise CompanyError(str(exc)) from None

def render_company_page(company, status=200, **extra):
    my_id, users = get_company_users(session['username'])
    point_value = effective_point_value(company['point_value']) if company else None
    return render_template('sponsor_company.html', company=company, values=extra.pop('values', {}),
                           point_value=point_value,
                           points_per_dollar=points_per_dollar(point_value) if company else None,
                           min_point_value=MIN_POINT_VALUE, max_point_value=MAX_POINT_VALUE,
                           repriced=request.args.get('repriced', type=int),
                           saved=request.args.get('saved') == '1',
                           deactivated=request.args.get('deactivated') == '1',
                           added=request.args.get('added') == '1',
                           users=users, my_sponsor_user_id=my_id,
                           max_length=MAX_COMPANY_NAME_LENGTH, **extra), status


@company_bp.route('/sponsor/company', methods=['GET', 'POST'])
def sponsor_company():
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    company = get_sponsor_company(session['username'])
    if request.method == 'POST':
        check_csrf()
        if not company:
            abort(403)
        values = {'sponsor_name': request.form.get('sponsor_name', '').strip()}
        try:
            # The company always comes from the sponsor's own account, never from the form
            update_company_name(company['sponsor_id'], values['sponsor_name'])
            return redirect('/sponsor/company?saved=1')
        except CompanyError as exc:
            return render_company_page(company, 400, values=values, error=str(exc))

    return render_company_page(company)


@company_bp.post('/sponsor/company/point-value')
def sponsor_point_value_form():
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    # The company always comes from the sponsor's own account, never from the form
    company = get_sponsor_company(session['username'])
    if not company:
        abort(403)
    raw = request.form.get('point_value', '')
    try:
        repriced = update_point_value(company['sponsor_id'], raw)
    except CompanyError as exc:
        return render_company_page(company, 400, point_error=str(exc), point_input=raw)
    return redirect(f'/sponsor/company?repriced={repriced}#point-value')


@company_bp.route('/sponsor/company/users/<int:sponsor_user_id>/deactivate', methods=['POST'])
def deactivate_company_user(sponsor_user_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    try:
        if not deactivate_sponsor_user(session['username'], sponsor_user_id):
            abort(404)
    except CompanyError as exc:
        return render_company_page(get_sponsor_company(session['username']), 409, users_error=str(exc))
    return redirect('/sponsor/company?deactivated=1')

@company_bp.route('/sponsor/company/users/new', methods=['GET', 'POST'])
def add_company_user():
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
        data = {**values, 'sponsor_id': str(company['sponsor_id']), 'company_name': '',
                'password': request.form.get('password', ''),
                'confirm_password': request.form.get('confirm_password', '')}
        try:
            create_account(data, 'Sponsor')
            return redirect('/sponsor/company?added=1')
        except AccountValidationError as exc:
            error = str(exc)

    return render_template('sponsor_user_form.html', company=company, values=values,
                           error=error), (400 if error else 200)
