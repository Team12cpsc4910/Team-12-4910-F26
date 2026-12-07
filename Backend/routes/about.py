from flask import Blueprint, render_template, jsonify
from datetime import datetime
from database import get_db_connection
from pymysql.cursors import DictCursor

about_bp = Blueprint("about", __name__)


# About page feature: loads team #, sprint/version #, release date, product name,
# and product description from the AboutPage table instead of hardcoding them in the HTML.
def fetch_about_info():
    conn = get_db_connection()
    try:
        with conn.cursor(DictCursor) as cur:
            cur.execute(
                "SELECT team_number, version_number, release_date, "
                "product_name, product_description "
                "FROM AboutPage"
            )
            return cur.fetchone()
    finally:
        conn.close()


# Renders the About page with the database values; if the database can't be reached,
# the page shows an "unavailable" message instead of crashing.
@about_bp.route("/about")
def get_about():
    try:
        about = fetch_about_info()
    except Exception:
        about = None
    return render_template("about.html", about=about)


@about_bp.route("/api/about")
def api_about():
    try:
        about = fetch_about_info()
        if not about:
            return jsonify({"available": False})
            
        release_date = about['release_date']
        if isinstance(release_date, datetime):
            release_date = release_date.strftime('%m/%d/%Y') 
            
        return jsonify({
            "available": True,
            "team_number": about['team_number'],
            "version_number": about['version_number'],
            "release_date": release_date,
            "product_name": about['product_name'],
            "product_description": about['product_description']
        })
    except Exception as e:
        print("API ERROR:", e)
        return jsonify({"available": False})