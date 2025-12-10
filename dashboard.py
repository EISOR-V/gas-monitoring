import sqlite3
from flask import Flask, render_template, jsonify, request, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash
import serial
import threading
import time
from datetime import datetime, timedelta
import json

SERIAL_PORT = 'COM28'  # Nano → PC
BAUD_RATE = 9600       # Must match Nano

DB_FILE = 'alerts.db'
buzzer_state = False
alert_level = "SAFE"
gas_value = 0
motion_detected = False
latest_alert = ""
danger_history = ""

# Configuration defaults
config = {
    'threshold_warning': 300,
    'threshold_danger': 500,
    'email_alerts': False,
    'sms_alerts': False
}

# DB setup
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    
    # Main alerts table
    c.execute('''
    CREATE TABLE IF NOT EXISTS gas_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        alert_level TEXT,
        gas_value INTEGER,
        motion_detected INTEGER,
        location_id INTEGER DEFAULT 1
    )
    ''')
    
    # Users table
    c.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT DEFAULT 'viewer',
        email TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    
    # Sensor configuration
    c.execute('''
    CREATE TABLE IF NOT EXISTS sensor_config (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sensor_type TEXT,
        threshold_warning INTEGER,
        threshold_danger INTEGER,
        last_calibrated DATETIME DEFAULT CURRENT_TIMESTAMP,
        notes TEXT
    )
    ''')
    
    # Notifications log
    c.execute('''
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        alert_id INTEGER,
        notification_type TEXT,
        recipient TEXT,
        sent_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        status TEXT
    )
    ''')
    
    # Access logs
    c.execute('''
    CREATE TABLE IF NOT EXISTS access_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        action TEXT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        details TEXT
    )
    ''')
    
    # Alert responses
    c.execute('''
    CREATE TABLE IF NOT EXISTS alert_responses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        alert_id INTEGER,
        responded_by TEXT,
        response_time DATETIME DEFAULT CURRENT_TIMESTAMP,
        action_taken TEXT,
        notes TEXT
    )
    ''')
    
    # Locations
    c.execute('''
    CREATE TABLE IF NOT EXISTS locations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        location_name TEXT,
        description TEXT
    )
    ''')
    
    # Daily statistics
    c.execute('''
    CREATE TABLE IF NOT EXISTS daily_stats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date DATE UNIQUE,
        total_alerts INTEGER DEFAULT 0,
        danger_count INTEGER DEFAULT 0,
        warning_count INTEGER DEFAULT 0,
        avg_gas_value REAL,
        max_gas_value INTEGER,
        motion_events INTEGER DEFAULT 0
    )
    ''')
    
    # Insert default admin user (username: admin, password: admin123)
    try:
        c.execute("INSERT INTO users (username, password_hash, role, email) VALUES (?, ?, ?, ?)",
                  ('admin', generate_password_hash('admin123'), 'admin', 'admin@example.com'))
    except:
        pass
    
    # Insert default location
    try:
        c.execute("INSERT INTO locations (location_name, description) VALUES (?, ?)",
                  ('Main Area', 'Primary monitoring location'))
    except:
        pass
    
    # Insert default sensor config
    try:
        c.execute("INSERT INTO sensor_config (sensor_type, threshold_warning, threshold_danger, notes) VALUES (?, ?, ?, ?)",
                  ('MQ2', 300, 500, 'Default gas sensor thresholds'))
    except:
        pass
    
    conn.commit()
    conn.close()

init_db()

# Serial reader thread
def read_serial():
    global alert_level, gas_value, motion_detected, latest_alert, danger_history
    try:
        ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=1)
        time.sleep(2)
        print(f"Serial port {SERIAL_PORT} opened successfully")
    except Exception as e:
        print(f"Error: Could not open serial port. {e}")
        return

    while True:
        try:
            line = ser.readline().decode('utf-8', errors='ignore').strip()
        except Exception as e:
            print(f"Serial read error: {e}")
            continue

        if not line or "," not in line:
            continue

        parts = line.split(',')
        if len(parts) != 3:
            continue

        try:
            alert_level, gas_value_str, pir_state_str = parts
            gas_value = int(gas_value_str)
            motion_detected = (pir_state_str == "1")
        except Exception as e:
            print(f"Parse error: {e}")
            continue

        save_to_db(alert_level, gas_value, motion_detected)
        update_daily_stats(alert_level, gas_value, motion_detected)

        if alert_level == "DANGER":
            latest_alert = f"⚠️ DANGER ALERT! Gas: {gas_value}, Motion: {'YES' if motion_detected else 'NO'}"
            danger_history += latest_alert + "<br>"
            danger_history = danger_history[-2000:]
            
        time.sleep(0.05)

def save_to_db(alert_level, gas_value, motion_detected):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO gas_alerts (alert_level, gas_value, motion_detected) VALUES (?, ?, ?)",
              (alert_level, gas_value, int(motion_detected)))
    conn.commit()
    conn.close()

def update_daily_stats(alert_level, gas_value, motion_detected):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    today = datetime.now().date()
    
    c.execute("SELECT * FROM daily_stats WHERE date = ?", (today,))
    row = c.fetchone()
    
    if row:
        total_alerts = row[2] + 1
        danger_count = row[3] + (1 if alert_level == "DANGER" else 0)
        warning_count = row[4] + (1 if alert_level == "WARNING" else 0)
        motion_events = row[7] + (1 if motion_detected else 0)
        
        c.execute("SELECT AVG(gas_value), MAX(gas_value) FROM gas_alerts WHERE DATE(timestamp) = ?", (today,))
        stats = c.fetchone()
        avg_gas = stats[0] if stats[0] else 0
        max_gas = stats[1] if stats[1] else 0
        
        c.execute("""UPDATE daily_stats SET total_alerts=?, danger_count=?, warning_count=?, 
                     avg_gas_value=?, max_gas_value=?, motion_events=? WHERE date=?""",
                  (total_alerts, danger_count, warning_count, avg_gas, max_gas, motion_events, today))
    else:
        c.execute("""INSERT INTO daily_stats (date, total_alerts, danger_count, warning_count, 
                     avg_gas_value, max_gas_value, motion_events) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                  (today, 1, 1 if alert_level == "DANGER" else 0, 1 if alert_level == "WARNING" else 0,
                   gas_value, gas_value, 1 if motion_detected else 0))
    
    conn.commit()
    conn.close()

def get_latest_data():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT * FROM gas_alerts ORDER BY id DESC LIMIT 1")
    row = c.fetchone()
    conn.close()
    if row:
        return {"id": row[0], "timestamp": row[1], "alert_level": row[2], 
                "gas_value": row[3], "motion_detected": bool(row[4])}
    return {}

def get_danger_history(limit=50):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""SELECT id, timestamp, alert_level, gas_value, motion_detected 
                 FROM gas_alerts WHERE alert_level='DANGER' ORDER BY id DESC LIMIT ?""", (limit,))
    rows = c.fetchall()
    conn.close()
    history = []
    for r in rows:
        history.append({"id": r[0], "timestamp": r[1], "alert_level": r[2], 
                       "gas_value": r[3], "motion_detected": bool(r[4])})
    return history

def get_recent_alerts(hours=24, limit=100):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    time_threshold = datetime.now() - timedelta(hours=hours)
    c.execute("""SELECT id, timestamp, alert_level, gas_value, motion_detected 
                 FROM gas_alerts WHERE timestamp > ? ORDER BY id DESC LIMIT ?""", 
              (time_threshold, limit))
    rows = c.fetchall()
    conn.close()
    alerts = []
    for r in rows:
        alerts.append({"id": r[0], "timestamp": r[1], "alert_level": r[2], 
                      "gas_value": r[3], "motion_detected": bool(r[4])})
    return alerts

def get_statistics(days=7):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    date_threshold = datetime.now().date() - timedelta(days=days)
    c.execute("""SELECT date, total_alerts, danger_count, warning_count, 
                 avg_gas_value, max_gas_value, motion_events 
                 FROM daily_stats WHERE date > ? ORDER BY date DESC""", (date_threshold,))
    rows = c.fetchall()
    conn.close()
    stats = []
    for r in rows:
        stats.append({"date": r[0], "total_alerts": r[1], "danger_count": r[2],
                     "warning_count": r[3], "avg_gas_value": r[4], 
                     "max_gas_value": r[5], "motion_events": r[6]})
    return stats

def log_access(user_id, action, details=""):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO access_logs (user_id, action, details) VALUES (?, ?, ?)",
              (user_id, action, details))
    conn.commit()
    conn.close()

def get_sensor_config():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT * FROM sensor_config WHERE sensor_type='MQ2' LIMIT 1")
    row = c.fetchone()
    conn.close()
    if row:
        return {"id": row[0], "threshold_warning": row[2], "threshold_danger": row[3],
                "last_calibrated": row[4], "notes": row[5]}
    return {"threshold_warning": 300, "threshold_danger": 500}

def update_sensor_config(threshold_warning, threshold_danger, notes=""):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""UPDATE sensor_config SET threshold_warning=?, threshold_danger=?, 
                 last_calibrated=?, notes=? WHERE sensor_type='MQ2'""",
              (threshold_warning, threshold_danger, datetime.now(), notes))
    conn.commit()
    conn.close()

# Flask App
app = Flask(__name__)
app.secret_key = 'your-secret-key-change-this-in-production'

# Login required decorator
def login_required(f):
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    wrapper.__name__ = f.__name__
    return wrapper

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("SELECT id, password_hash, role FROM users WHERE username=?", (username,))
        user = c.fetchone()
        conn.close()
        
        if user and check_password_hash(user[1], password):
            session['user_id'] = user[0]
            session['username'] = username
            session['role'] = user[2]
            log_access(user[0], 'login', f'User {username} logged in')
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error='Invalid credentials')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    if 'user_id' in session:
        log_access(session['user_id'], 'logout', f'User {session["username"]} logged out')
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
@login_required
def index():
    return render_template('dashboard.html', username=session.get('username'), role=session.get('role'))

@app.route('/data')
@login_required
def data():
    return jsonify({
        "latest": get_latest_data(),
        "history": get_danger_history(50),
        "buzzer_state": buzzer_state,
        "current_gas": gas_value,
        "current_level": alert_level,
        "motion": motion_detected
    })

@app.route('/recent_alerts')
@login_required
def recent_alerts():
    hours = request.args.get('hours', 24, type=int)
    return jsonify(get_recent_alerts(hours))

@app.route('/statistics')
@login_required
def statistics():
    days = request.args.get('days', 7, type=int)
    return jsonify(get_statistics(days))

@app.route('/toggle_buzzer', methods=['POST'])
@login_required
def toggle_buzzer():
    global buzzer_state
    buzzer_state = not buzzer_state
    log_access(session['user_id'], 'buzzer_toggle', f'Buzzer {"ON" if buzzer_state else "OFF"}')
    return jsonify({"buzzer_state": buzzer_state})

@app.route('/config', methods=['GET', 'POST'])
@login_required
def config_page():
    if request.method == 'POST':
        if session.get('role') != 'admin':
            return jsonify({"error": "Unauthorized"}), 403
        
        data = request.get_json()
        threshold_warning = data.get('threshold_warning', 300)
        threshold_danger = data.get('threshold_danger', 500)
        notes = data.get('notes', '')
        
        update_sensor_config(threshold_warning, threshold_danger, notes)
        log_access(session['user_id'], 'config_update', 
                  f'Updated thresholds: W={threshold_warning}, D={threshold_danger}')
        return jsonify({"success": True, "message": "Configuration updated"})
    
    return jsonify(get_sensor_config())

@app.route('/respond_alert', methods=['POST'])
@login_required
def respond_alert():
    data = request.get_json()
    alert_id = data.get('alert_id')
    action_taken = data.get('action_taken', '')
    notes = data.get('notes', '')
    
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""INSERT INTO alert_responses (alert_id, responded_by, action_taken, notes) 
                 VALUES (?, ?, ?, ?)""",
              (alert_id, session['username'], action_taken, notes))
    conn.commit()
    conn.close()
    
    log_access(session['user_id'], 'alert_response', f'Responded to alert #{alert_id}')
    return jsonify({"success": True})

@app.route('/export_csv')
@login_required
def export_csv():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT timestamp, alert_level, gas_value, motion_detected FROM gas_alerts ORDER BY id DESC LIMIT 1000")
    rows = c.fetchall()
    conn.close()
    
    csv_data = "Timestamp,Alert Level,Gas Value,Motion Detected\n"
    for row in rows:
        csv_data += f"{row[0]},{row[1]},{row[2]},{row[3]}\n"
    
    log_access(session['user_id'], 'export_csv', 'Exported alert data to CSV')
    return csv_data, 200, {'Content-Type': 'text/csv', 
                            'Content-Disposition': 'attachment; filename=alerts.csv'}

@app.route('/access_logs')
@login_required
def access_logs():
    if session.get('role') != 'admin':
        return jsonify({"error": "Unauthorized"}), 403
    
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""SELECT al.timestamp, u.username, al.action, al.details 
                 FROM access_logs al 
                 LEFT JOIN users u ON al.user_id = u.id 
                 ORDER BY al.id DESC LIMIT 100""")
    rows = c.fetchall()
    conn.close()
    
    logs = []
    for r in rows:
        logs.append({"timestamp": r[0], "username": r[1], "action": r[2], "details": r[3]})
    
    return jsonify(logs)

# Start serial thread
threading.Thread(target=read_serial, daemon=True).start()

if __name__ == '__main__':
    print("Starting Gas Monitoring System...")
    print("Default login - Username: admin, Password: admin123")
    app.run(host='0.0.0.0', port=5000, debug=True)