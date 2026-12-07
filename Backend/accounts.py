import re
import pymysql
from werkzeug.security import generate_password_hash
from database import get_db_connection
from db_procs import call_proc

class AccountValidationError(ValueError):
    pass


# Admin accounts are the most privileged, so their passwords must be longer than everyone else's.
# Only enforced when a password is set or changed, so existing admin passwords still log in.
MIN_PASSWORD_LENGTH = 8
ADMIN_MIN_PASSWORD_LENGTH = 16


# Name and email rules, shared by account creation and by sponsors editing a driver's info
def validate_name_and_email(data):
    if not all(1 <= len(data.get(k, '')) <= 50 for k in ('first_name','last_name')):
        raise AccountValidationError('Enter first and last names of up to 50 characters each.')
    email = data.get('email', '')
    if len(email) > 100 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise AccountValidationError('Enter a valid email address.')


def validate_account(data, role):
    if role not in ('Driver', 'Sponsor', 'Admin'):
        raise AccountValidationError('Choose a valid account type.')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{3,50}', data.get('username', '')):
        raise AccountValidationError('Username must be 3–50 letters, numbers, periods, underscores, or hyphens.')
    validate_name_and_email(data)
    password = data.get('password', '')
    min_length = ADMIN_MIN_PASSWORD_LENGTH if role == 'Admin' else MIN_PASSWORD_LENGTH
    if not min_length <= len(password) <= 128:
        if role == 'Admin':
            raise AccountValidationError(f'Admin passwords must be {min_length}–128 characters.')
        raise AccountValidationError(f'Password must be {min_length}–128 characters.')
    if not any(c.isupper() for c in password):
        raise AccountValidationError('Password must contain at least 1 uppercase letter.')
    if not any(c.isdigit() for c in password):
        raise AccountValidationError('Password must contain at least 1 number.')
    if password != data.get('confirm_password'):
        raise AccountValidationError('Passwords do not match.')


# Driver self-registration does not mean an application was submitted.
# Sponsors can still create already-approved drivers directly.
def create_account(data, role, *, allow_new_company=False, driver_status='Not Applied'):
    """Create a user account (Driver, Sponsor, or Admin).

    Validation stays here in Python; all writes go through stored procedures so
    the multi-table inserts (UserAccount + role table + DriverSponsor) are atomic.
    """
    validate_account(data, role)

    company = data.get('company_name', '').strip()
    if company and (not allow_new_company or role != 'Sponsor'):
        raise AccountValidationError('New companies can only be created with a sponsor account by an administrator.')
    if len(company) > 100:
        raise AccountValidationError('Company name must be at most 100 characters.')
    sponsor_id = data.get('sponsor_id', '')
    if company and sponsor_id:
        raise AccountValidationError('Choose an existing sponsor or enter a new company, not both.')
    if role != 'Admin' and not company and not str(sponsor_id).isdigit():
        raise AccountValidationError('Choose a sponsor company.')

    hashed = generate_password_hash(data['password'])

    if role == 'Driver':
            result = call_proc(
                'CreateDriverAccount',
                data['username'], data['email'], hashed,
                data['first_name'], data['last_name'],
                int(sponsor_id) if sponsor_id else None,
                driver_status,
                0,
                out_count=2,
            )
            return result['out'][1]   # user_id

    if role == 'Sponsor':
            if company:
                conn = get_db_connection()
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            'SELECT sponsor_id FROM Sponsor '
                            'WHERE LOWER(sponsor_name) = LOWER(%s)',
                            (company,))
                        if cur.fetchone():
                            raise AccountValidationError(
                                f'A sponsor named "{company}" already exists. '
                                'Pick it from the dropdown instead.')
                finally:
                    conn.close()
                
                conn = get_db_connection()
                try:
                    created = call_proc('CreateSponsor', company, '0.01',
                                        out_count=1, conn=conn)
                    sponsor_id = created['out'][0]

                    result = call_proc(
                        'CreateSponsorAccount',
                        data['username'], data['email'], hashed,
                        int(sponsor_id), data['first_name'], data['last_name'],
                        out_count=1,
                        conn=conn,
                    )
                    conn.commit()
                    return result['out'][0]
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()

            result = call_proc(
                'CreateSponsorAccount',
                data['username'], data['email'], hashed,
                int(sponsor_id), data['first_name'], data['last_name'],
                out_count=1,
            )
            return result['out'][0]
        
    if role == 'Admin':
        result = call_proc(
            'CreateAdminAccount',
            data['username'], data['email'], hashed,
            data['first_name'], data['last_name'],
            out_count=1,
        )
        return result['out'][0]
