from flask import Blueprint, render_template, request, session, redirect, abort, flash

from database import get_db_connection
from db_procs import call_proc
from security import check_csrf, with_admin_note

applications_bp = Blueprint('applications', __name__)

# DriverApp.app is VARCHAR(255), so the driver's message has to fit in it
MAX_APPLICATION_LENGTH = 255
MAX_REJECT_REASON_LENGTH = 255


class ApplicationError(ValueError):
    pass


# Driver Applications tab: lists the logged-in driver's applications that are still
# waiting on a sponsor decision, so the driver can see where they've already applied.
def get_pending_applications(username):
    applications = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.app_id, s.sponsor_name, a.state,
                       (SELECT MIN(l.datetime) FROM DriverAppLog l WHERE l.app_id = a.app_id) AS submitted
                FROM DriverApp a
                JOIN DriverUser d ON a.driver_id = d.driver_id
                JOIN UserAccount u ON d.user_id = u.user_id
                JOIN Sponsor s ON a.sponsor_id = s.sponsor_id
                WHERE u.username = %s AND LOWER(a.state) = 'pending'
                ORDER BY a.app_id DESC
            """, (username,))
            applications = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return applications


def get_approved_applications(username):
    applications = []
    conn = None

    try:
        conn = get_db_connection()

        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.app_id,
                       a.sponsor_id,
                       s.sponsor_name,
                       a.state,
                       (SELECT MAX(l.datetime)
                        FROM DriverAppLog l
                        WHERE l.app_id = a.app_id) AS decided,
                       -- An approved application doesn't mean the driver is still a member:
                       -- they may have been dropped since. 'Active' only for a current membership.
                       ds.status AS membership_status
                FROM DriverApp a
                JOIN DriverUser d ON a.driver_id = d.driver_id
                JOIN UserAccount u ON d.user_id = u.user_id
                JOIN Sponsor s ON a.sponsor_id = s.sponsor_id
                LEFT JOIN DriverSponsor ds
                       ON ds.driver_id = a.driver_id AND ds.sponsor_id = a.sponsor_id
                WHERE u.username = %s
                AND LOWER(a.state) = 'approved'
                ORDER BY a.app_id DESC
            """, (username,))

            applications = cur.fetchall()

    except Exception as e:
        print(f"Database error: {e}")

    finally:
        if conn and conn.open:
            conn.close()

    return applications


def get_rejected_applications(username):
    applications = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT a.app_id, s.sponsor_name, a.state,
                       (SELECT MAX(l.datetime) FROM DriverAppLog l WHERE l.app_id = a.app_id) AS decided,
                       (SELECT l.reason FROM DriverAppLog l WHERE l.app_id = a.app_id
                        ORDER BY l.app_log_id DESC LIMIT 1) AS reason
                FROM DriverApp a
                JOIN DriverUser d ON a.driver_id = d.driver_id
                JOIN UserAccount u ON d.user_id = u.user_id
                JOIN Sponsor s ON a.sponsor_id = s.sponsor_id
                WHERE u.username = %s AND LOWER(a.state) = 'rejected'
                ORDER BY a.app_id DESC
            """, (username,))
            applications = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return applications


@applications_bp.route('/applications')
def applications():
    if 'username' not in session:
        return redirect('/')

    return render_template(
        'applications.html',
        pending=get_pending_applications(session['username']),
        approved=get_approved_applications(session['username']),
        rejected=get_rejected_applications(session['username'])
    )

# Sponsor dropdown for the application form; an empty list just shows "no sponsors" instead of crashing
def get_sponsors():
    sponsors = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('SELECT sponsor_id, sponsor_name FROM Sponsor ORDER BY sponsor_name')
            sponsors = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return sponsors


# Submit Application: saves a pending DriverApp row for the logged-in driver.
# The log_new_app trigger records the "App submitted" entry in DriverAppLog.
def submit_application(username, sponsor_id, message):
    if not sponsor_id.isdigit():
        raise ApplicationError('Please choose a sponsor.')
    if not message:
        raise ApplicationError('Please tell the sponsor why you want to join their program.')
    if len(message) > MAX_APPLICATION_LENGTH:
        raise ApplicationError(f'Your message must be {MAX_APPLICATION_LENGTH} characters or fewer.')

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT d.driver_id FROM DriverUser d
                JOIN UserAccount u ON d.user_id = u.user_id
                WHERE u.username = %s
            """, (username,))
            row = cur.fetchone()
            if not row:
                raise ApplicationError('Only driver accounts can submit applications.')
    finally:
        conn.close()

    try:
        call_proc('SubmitDriverApplication',
                  row['driver_id'], int(sponsor_id), message, out_count=1)
    except ValueError as exc:
        raise ApplicationError(str(exc)) from None


@applications_bp.route('/applications/new', methods=['GET', 'POST'])
def new_application():
    if 'username' not in session:
        return redirect('/')

    error = None
    values = {}
    if request.method == 'POST':
        check_csrf()
        values = {k: request.form.get(k, '').strip() for k in ('sponsor_id', 'message')}
        try:
            submit_application(session['username'], values['sponsor_id'], values['message'])
            flash('Application submitted. You can follow its status below.', 'success')
            return redirect('/applications')
        except ApplicationError as exc:
            error = str(exc)

    return render_template('application_form.html', sponsors=get_sponsors(), values=values,
                           error=error, max_length=MAX_APPLICATION_LENGTH), (400 if error else 200)


# Same role check as the dashboard: the "sponsor" test login or a real sponsor account
def is_sponsor_session():
    return session['username'] == 'sponsor' or session.get('user_type', '').lower() == 'sponsor'


# The logged-in sponsor user's company, so every sponsor query only touches that company's applications
def find_sponsor_id(cur, username):
    cur.execute("""
        SELECT su.sponsor_id
        FROM SponsorUser su
        JOIN UserAccount u ON su.user_id = u.user_id
        WHERE u.username = %s
    """, (username,))
    sponsor = cur.fetchone()
    return sponsor['sponsor_id'] if sponsor else None


# Sponsor Applications tab: lists every pending application drivers have submitted to the sponsor's company.
def get_sponsor_applications(username):
    applications = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(cur, username)
            if sponsor_id:
                cur.execute("""
                    SELECT a.app_id, d.first_name, d.last_name, a.state,
                           (SELECT MIN(l.datetime) FROM DriverAppLog l WHERE l.app_id = a.app_id) AS submitted
                    FROM DriverApp a
                    JOIN DriverUser d ON a.driver_id = d.driver_id
                    WHERE a.sponsor_id = %s AND LOWER(a.state) = 'pending'
                    ORDER BY a.app_id DESC
                """, (sponsor_id,))
                applications = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return applications

# Allow the sponsor to see decisions after they disappear from Pending.
def get_reviewed_sponsor_applications(username):
    applications = []
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(cur, username)
            if sponsor_id:
                cur.execute("""
                    SELECT a.app_id, d.first_name, d.last_name, a.state,
                           (SELECT MAX(l.datetime) FROM DriverAppLog l
                            WHERE l.app_id = a.app_id) AS decided
                    FROM DriverApp a
                    JOIN DriverUser d ON a.driver_id = d.driver_id
                    WHERE a.sponsor_id = %s AND LOWER(a.state) IN ('approved', 'rejected')
                    ORDER BY a.app_id DESC LIMIT 50
                """, (sponsor_id,))
                applications = cur.fetchall()
    except Exception as e:
        print(f"Database error: {e}")
    finally:
        if conn and conn.open:
            conn.close()
    return applications

# View Application: one application with the driver's message, or None if it
# doesn't exist or was sent to a different sponsor company.
def get_sponsor_application(username, app_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            sponsor_id = find_sponsor_id(cur, username)
            if not sponsor_id:
                return None
            cur.execute("""
                SELECT a.app_id, a.app, a.state, d.first_name, d.last_name, u.email,
                       (SELECT MIN(l.datetime) FROM DriverAppLog l WHERE l.app_id = a.app_id) AS submitted,
                       (SELECT MAX(l.datetime) FROM DriverAppLog l WHERE l.app_id = a.app_id) AS decided,
                       (SELECT l.reason FROM DriverAppLog l WHERE l.app_id = a.app_id
                        ORDER BY l.app_log_id DESC LIMIT 1) AS decision_reason
                FROM DriverApp a
                JOIN DriverUser d ON a.driver_id = d.driver_id
                JOIN UserAccount u ON d.user_id = u.user_id
                WHERE a.app_id = %s AND a.sponsor_id = %s
            """, (app_id, sponsor_id))
            return cur.fetchone()
    finally:
        conn.close()


# Approve Application: marks the application approved and adds the driver to the sponsor's
# program in one transaction. Approval unlocks the sponsor's catalog on the driver dashboard.
# Returns False if the application doesn't exist or belongs to a different sponsor company.
def approve_application(username, app_id, reason):
    reason = (reason or '').strip()

    if not reason:
        raise ApplicationError(
            'Please enter a reason for approving this application.'
        )

    if len(reason) > 255:
        raise ApplicationError(
            'The reason must be 255 characters or fewer.'
        )

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id
                FROM DriverApp a
                JOIN SponsorUser su ON su.sponsor_id = a.sponsor_id
                JOIN UserAccount u ON u.user_id = su.user_id
                WHERE a.app_id = %s AND u.username = %s
            """, (app_id, username))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('EnrollDriverWithSponsor',
                   app_id, row['sponsor_user_id'],
                   reason, out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise ApplicationError(str(exc)) from None


def reject_application(username, app_id, reason):
    reason = (reason or '').strip()
    if not reason:
        raise ApplicationError('Please enter a reason for rejecting this application.')
    if len(reason) > MAX_REJECT_REASON_LENGTH:
        raise ApplicationError(f'The reason must be {MAX_REJECT_REASON_LENGTH} characters or fewer.')

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT su.sponsor_user_id
                FROM DriverApp a
                JOIN SponsorUser su ON su.sponsor_id = a.sponsor_id
                JOIN UserAccount u ON u.user_id = su.user_id
                WHERE a.app_id = %s AND u.username = %s
            """, (app_id, username))
            row = cur.fetchone()
            if not row:
                return False
    finally:
        conn.close()

    try:
        result = call_proc('RejectDriverApplication',
                           app_id, row['sponsor_user_id'], with_admin_note(reason), out_count=1)
        return bool(result['out'][0])
    except ValueError as exc:
        raise ApplicationError(str(exc)) from None


@applications_bp.route('/sponsor/applications')
def sponsor_applications():
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    return render_template('sponsor_applications.html',
                        pending=get_sponsor_applications(session['username']),
                        reviewed=get_reviewed_sponsor_applications(session['username']),
                        approved=request.args.get('approved') == '1',
                        rejected=request.args.get('rejected') == '1')


@applications_bp.route('/sponsor/applications/<int:app_id>')
def view_sponsor_application(app_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')

    application = get_sponsor_application(session['username'], app_id)
    if not application:
        abort(404)
    return render_template('sponsor_application.html', application=application)


@applications_bp.route('/sponsor/applications/<int:app_id>/approve', methods=['POST'])
def approve_sponsor_application(app_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    reason = request.form.get('approval_reason', '')

    try:
        if not approve_application(session['username'], app_id, reason):
            abort(404)
    except ApplicationError as exc:
        application = get_sponsor_application(session['username'], app_id)
        return render_template('sponsor_application.html', application=application, error=str(exc)), 409
    return redirect('/sponsor/applications?approved=1')


@applications_bp.route('/sponsor/applications/<int:app_id>/reject', methods=['POST'])
def reject_sponsor_application(app_id):
    if 'username' not in session:
        return redirect('/')
    if not is_sponsor_session():
        return redirect('/dashboard')
    check_csrf()

    reason = request.form.get('reason', '')
    try:
        if not reject_application(session['username'], app_id, reason):
            abort(404)
    except ApplicationError as exc:
        application = get_sponsor_application(session['username'], app_id)
        return render_template('sponsor_application.html', application=application,
                               error=str(exc), reason=reason), 400
    return redirect('/sponsor/applications?rejected=1')
