import hashlib
import os
import secrets
import smtplib
import ssl

from email.message import EmailMessage
from urllib.parse import urlencode

from flask import (
    Blueprint,
    current_app,
    redirect,
    render_template,
    request,
    session
)

from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)

from database import get_db_connection
from security import check_csrf
from routes.admin import validate_new_password, AdminError
from accounts import ADMIN_MIN_PASSWORD_LENGTH


recovery_bp = Blueprint('recovery', __name__)

GENERIC = (
    'If an eligible account matches that email, '
    'a password reset link will be sent.'
)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def send_reset_email(email, token):
    origin = os.environ['PASSWORD_RESET_ORIGIN'].rstrip('/')

    if not origin.startswith('https://'):
        raise ValueError(
            'PASSWORD_RESET_ORIGIN must use HTTPS'
        )

    link = origin + '/reset-password?' + urlencode({
        'token': token
    })

    message = EmailMessage()

    message['From'] = os.environ['SMTP_FROM']
    message['To'] = email
    message['Subject'] = 'Good Driver password reset'

    message.set_content(
        'Use this link within 30 minutes '
        'to reset your password:\n'
        + link
        + '\nIf you did not request this, ignore this email.'
    )

    with smtplib.SMTP(
        os.environ['SMTP_HOST'],
        int(os.getenv('SMTP_PORT', '587')),
        timeout=10
    ) as smtp:

        smtp.starttls(context=ssl.create_default_context())

        smtp.login(
            os.environ['SMTP_USERNAME'],
            os.environ['SMTP_PASSWORD']
        )

        smtp.send_message(message)


@recovery_bp.route(
    '/forgot-password',
    methods=['GET', 'POST']
)
def forgot_password():

    message = None

    if request.method == 'POST':
        check_csrf()

        email = request.form.get(
            'email', ''
        ).strip()[:100]

        token = secrets.token_urlsafe(32)
        recipient = None

        conn = get_db_connection()

        try:
            with conn.cursor() as cur:

                cur.execute("""
                    SELECT user_id, email, account_locked
                    FROM UserAccount
                    WHERE email = %s
                    FOR UPDATE
                """, (email,))

                user = cur.fetchone()

                if user and not user['account_locked']:

                    cur.execute("""
                        SELECT user_id
                        FROM PasswordResetToken
                        WHERE user_id = %s
                        AND requested_at >
                            UTC_TIMESTAMP() - INTERVAL 60 SECOND
                    """, (user['user_id'],))

                    if not cur.fetchone():

                        cur.execute("""
                            INSERT INTO PasswordResetToken (
                                user_id,
                                token_hash,
                                requested_at,
                                expires_at
                            )
                            VALUES (
                                %s,
                                %s,
                                UTC_TIMESTAMP(),
                                UTC_TIMESTAMP() + INTERVAL 30 MINUTE
                            )
                            ON DUPLICATE KEY UPDATE
                                token_hash = %s,
                                requested_at = UTC_TIMESTAMP(),
                                expires_at =
                                    UTC_TIMESTAMP() + INTERVAL 30 MINUTE
                        """, (
                            user['user_id'],
                            digest(token),
                            digest(token)
                        ))

                        recipient = user['email']

            conn.commit()

        except Exception:
            conn.rollback()
            raise

        finally:
            conn.close()

        if recipient:
            try:
                send_reset_email(recipient, token)

            except Exception:
                current_app.logger.error(
                    'Password reset email delivery failed; '
                    'check SMTP configuration.'
                )

        message = GENERIC

    return render_template(
        'recovery.html',
        mode='request',
        message=message
    )


@recovery_bp.route(
    '/reset-password',
    methods=['GET', 'POST']
)
def reset_password():

    token = (
        request.form.get('token', '')
        if request.method == 'POST'
        else request.args.get('token', '')
    )

    error = None

    if not 40 <= len(token) <= 100:
        return render_template(
            'recovery.html',
            mode='invalid'
        ), 400

    if request.method == 'POST':
        check_csrf()

        password = request.form.get(
            'new_password', ''
        )

        try:
            validate_new_password(
                password,
                request.form.get('confirm_password', '')
            )

        except AdminError as exc:
            error = str(exc)

        if not error:

            conn = get_db_connection()

            try:
                with conn.cursor() as cur:

                    cur.execute("""
                        SELECT user_id
                        FROM PasswordResetToken
                        WHERE token_hash = %s
                    """, (digest(token),))

                    record = cur.fetchone()
                    user = None

                    if record:

                        cur.execute("""
                            SELECT user_id,
                                   account_locked,
                                   password_hash,
                                   user_type
                            FROM UserAccount
                            WHERE user_id = %s
                            FOR UPDATE
                        """, (record['user_id'],))

                        user = cur.fetchone()

                        cur.execute("""
                            SELECT user_id
                            FROM PasswordResetToken
                            WHERE user_id = %s
                            AND token_hash = %s
                            AND expires_at > UTC_TIMESTAMP()
                            FOR UPDATE
                        """, (
                            record['user_id'],
                            digest(token)
                        ))

                        record = cur.fetchone()

                    if (
                        not record
                        or not user
                        or user['account_locked']
                    ):
                        error = (
                            'This reset link is invalid or expired. '
                            'Request a new one.'
                        )

                    elif (
                        user['user_type'].lower() == 'admin'
                        and len(password) < ADMIN_MIN_PASSWORD_LENGTH
                    ):
                        error = (
                            'Admin passwords must be at least '
                            f'{ADMIN_MIN_PASSWORD_LENGTH} characters.'
                        )

                    elif check_password_hash(
                        user['password_hash'],
                        password
                    ):
                        error = 'Choose a different password.'

                    else:

                        cur.execute("""
                            UPDATE UserAccount
                            SET password_hash = %s
                            WHERE user_id = %s
                        """, (
                            generate_password_hash(password),
                            user['user_id']
                        ))

                        cur.execute("""
                            INSERT INTO PasswordChangeLog (
                                user_id,
                                changed_by_user_id,
                                change_type
                            )
                            VALUES (%s, %s, 'Email Reset')
                        """, (
                            user['user_id'],
                            user['user_id']
                        ))

                conn.commit()

            except Exception:
                conn.rollback()
                raise

            finally:
                conn.close()

            if not error:
                session.clear()
                return redirect('/password-reset-complete')

    return render_template(
        'recovery.html',
        mode='reset',
        token=token,
        error=error
    ), (400 if error else 200)


@recovery_bp.get('/password-reset-complete')
def reset_complete():

    return render_template(
        'recovery.html',
        mode='complete'
    )
