import sqlite3
from flask import Flask, render_template, jsonify, request, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime
import os

# -----------------------------
# GLOBAL VARIABLES
# -----------------------------
DB_FILE = 'alerts.db'
buzzer_state = False
alert_level = "SAFE"
gas_value = 0
motion_detected = False

# -----------------------------
# INITIALIZE DATABASE
# -----------------------------
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    c.execute('''
    CREATE TABLE IF NOT EXISTS gas_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        alert_level TEXT,
        gas_value INTEGER,
        motion_detected INTEGER
    )''')

    c.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT DEFAULT 'viewer'
    )''')

    # Create default admin user if missing
    try:
        c.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                  ('admin', generate_password_hash('admin123'), 'admin'))
    except:
        pass

    conn.commit()
    conn.close()

init_db()

# -----------------------------
# SAVE DATA - FIXED: ONLY SAVE LOW, MILD, DANGER
# -----------------------------
def save_to_db(alert_level, gas_value, motion_detected):
    # ONLY save if alert level is LOW, MILD, or DANGER (not SAFE)
    if alert_level.upper() not in ['LOW', 'MILD', 'DANGER']:
        print(f"Skipping SAFE alert - not saved to database")
        return
    
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO gas_alerts (alert_level, gas_value, motion_detected) VALUES (?, ?, ?)",
              (alert_level, gas_value, int(motion_detected)))
    conn.commit()
    conn.close()
    print(f"✓ Alert saved: {alert_level} (Gas: {gas_value})")

def get_latest_data():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT * FROM gas_alerts ORDER BY id DESC LIMIT 1")
    row = c.fetchone()
    conn.close()

    if row:
        return {
            "id": row[0],
            "timestamp": row[1],
            "alert_level": row[2],
            "gas_value": row[3],
            "motion_detected": bool(row[4])
        }
    return {}

def get_alert_history(limit=50):
    """Get recent alerts (LOW, MILD, DANGER only)"""
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT * FROM gas_alerts ORDER BY id DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    
    alerts = []
    for row in rows:
        alerts.append({
            "id": row[0],
            "timestamp": row[1],
            "alert_level": row[2],
            "gas_value": row[3],
            "motion_detected": bool(row[4])
        })
    return alerts

def get_alert_stats():
    """Get statistics for alerts"""
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    
    # Total alerts (LOW, MILD, DANGER only)
    c.execute("SELECT COUNT(*) FROM gas_alerts")
    total = c.fetchone()[0]
    
    # Count by level
    c.execute("SELECT alert_level, COUNT(*) FROM gas_alerts GROUP BY alert_level")
    level_counts = dict(c.fetchall())
    
    # Today's alerts
    c.execute("SELECT COUNT(*) FROM gas_alerts WHERE DATE(timestamp) = DATE('now')")
    today_count = c.fetchone()[0]
    
    conn.close()
    
    return {
        "total_alerts": total,
        "today_alerts": today_count,
        "danger_count": level_counts.get("DANGER", 0),
        "mild_count": level_counts.get("MILD", 0),
        "low_count": level_counts.get("LOW", 0)
    }

# -----------------------------
# FLASK APP
# -----------------------------
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'mysecret_change_in_production')

# -----------------------------
# LOGIN REQUIRED WRAPPER
# -----------------------------
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return wrapper

# -----------------------------
# LOGIN PAGE
# -----------------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']

        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("SELECT id, password_hash, role FROM users WHERE username=?", (username,))
        user = c.fetchone()
        conn.close()

        if user and check_password_hash(user[1], password):
            session['user_id'] = user[0]
            session['username'] = username
            session['role'] = user[2]
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error="Invalid username or password")

    return render_template('login.html')

# -----------------------------
# LOGOUT
# -----------------------------
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

# -----------------------------
# ESP32 POSTS SENSOR DATA HERE - FIXED
# -----------------------------
@app.route('/update_sensor', methods=['POST'])
def update_sensor():
    global alert_level, gas_value, motion_detected

    data = request.get_json()
    alert_level = data.get("alert_level", "SAFE").upper()
    gas_value = int(data.get("gas_value", 0))
    motion_detected = int(data.get("motion", 0)) == 1

    print(f"Received: Level={alert_level}, Gas={gas_value}, Motion={motion_detected}")

    # Only save to database if alert is LOW, MILD, or DANGER
    save_to_db(alert_level, gas_value, motion_detected)

    return jsonify({"status": "ok", "saved": alert_level in ['LOW', 'MILD', 'DANGER']})

# -----------------------------
# DASHBOARD
# -----------------------------
@app.route('/')
@login_required
def index():
    return render_template('dashboard.html',
                           username=session.get('username'),
                           role=session.get('role'))

# -----------------------------
# DATA API FOR JAVASCRIPT
# -----------------------------
@app.route('/data')
@login_required
def data():
    return jsonify({
        "latest": get_latest_data(),
        "current_gas": gas_value,
        "current_level": alert_level,
        "motion": motion_detected,
        "buzzer_state": buzzer_state
    })

# -----------------------------
# ALERT HISTORY API - NEW
# -----------------------------
@app.route('/api/alerts')
@login_required
def get_alerts():
    limit = request.args.get('limit', 50, type=int)
    return jsonify(get_alert_history(limit))

# -----------------------------
# ALERT STATISTICS API - NEW
# -----------------------------
@app.route('/api/stats')
@login_required
def get_stats():
    return jsonify(get_alert_stats())

# -----------------------------
# HEALTH CHECK - FOR MONITORING
# -----------------------------
@app.route('/health')
def health_check():
    return jsonify({
        "status": "healthy",
        "timestamp": datetime.now().isoformat()
    })

# -----------------------------
# RUN APP
# -----------------------------
if __name__ == '__main__':
    print("=" * 50)
    print("🚨 Gas Monitoring System Starting...")
    print("=" * 50)
    print("✓ Only LOW, MILD, DANGER alerts will be saved")
    print("✓ SAFE signals are ignored")
    print("=" * 50)
    
    # Use environment variables for production
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('FLASK_ENV') != 'production'
    
    app.run(host='0.0.0.0', port=port, debug=debug)