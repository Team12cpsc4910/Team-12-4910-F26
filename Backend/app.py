import os
from flask import Flask, render_template, request, send_from_directory, g
from database import get_db_connection
from security import load_user, csrf_token, load_driver_sponsorship
from routes.about import about_bp
from routes.login import auth_bp
from routes.accounts import accounts_bp
from routes.applications import applications_bp
from routes.drivers import drivers_bp
from routes.company import company_bp
from routes.rewards import rewards_bp, redemption_key, cart_count
from routes.admin import admin_bp
from routes.recovery import recovery_bp
from routes.alerts import alerts_bp, unread_alert_count
from routes.sponsor_reports import sponsor_reports_bp

app = Flask(__name__, template_folder='../frontend', static_folder='../frontend')

app.secret_key = os.getenv('FLASK_SECRET_KEY') or os.urandom(32)

app.config.update(
    SESSION_COOKIE_SECURE=os.getenv('COOKIE_SECURE', 'true').lower() == 'true',
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    MAX_CONTENT_LENGTH=16 * 1024,
    TRUSTED_FORM_ORIGINS=set(os.getenv(
        'TRUSTED_FORM_ORIGINS',
        'https://team12-backend-api.duckdns.org,https://main.d13wzj1s6istn6.amplifyapp.com'
    ).split(',')),
)
app.jinja_env.globals['csrf_token'] = csrf_token
app.jinja_env.globals['redemption_key'] = redemption_key
app.jinja_env.globals['cart_count'] = cart_count
app.jinja_env.globals['unread_alert_count'] = unread_alert_count
app.before_request(load_user)
app.before_request(load_driver_sponsorship)
app.register_blueprint(about_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(recovery_bp)
app.register_blueprint(accounts_bp)
app.register_blueprint(applications_bp)
app.register_blueprint(drivers_bp)
app.register_blueprint(company_bp)
app.register_blueprint(rewards_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(alerts_bp)
app.register_blueprint(sponsor_reports_bp)


@app.context_processor
def inject_sponsorship():
    return {
        'active_sponsors': getattr(g, 'driver_sponsorships', []),
        'active_sponsor': getattr(g, 'active_sponsor', None),
    }


@app.route('/')
def home():
    return render_template('index.html')


@app.get('/style.css')
def stylesheet():
    return send_from_directory(app.static_folder, 'style.css')


@app.get("/api/health")
def health():
    return {
        "status": "ok"
    }


@app.after_request
def response_headers(response):
    response.headers['Access-Control-Allow-Origin'] = 'https://main.d13wzj1s6istn6.amplifyapp.com'
    if request.endpoint != 'static':
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.errorhandler(500)
def unavailable(error):
    return 'The service is temporarily unavailable. Please try again later.', 503


if __name__ == "__main__":
    app.run(debug=True)