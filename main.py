import os
import random
import logging
import secrets
import json
import requests
from threading import Thread
from datetime import datetime

from flask import Flask, request, jsonify, render_template, session, redirect
import psycopg2
import psycopg2.extras
from psycopg2 import pool
from openai import OpenAI

# CONFIG & SECRETS
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
DATABASE_URL = os.environ.get("DATABASE_URL")
TG_TOKEN = os.environ.get("TG_TOKEN")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
WEB_PASSWORD = os.environ.get("WEB_PASSWORD", "love u")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")

# LOGGING
logging.basicConfig(level=logging.INFO)

# DB CONNECTION POOL
try:
    if DATABASE_URL:
        db_pool = psycopg2.pool.SimpleConnectionPool(1, 10, DATABASE_URL)
        logging.info("✅ Database connection pool initialized")
    else:
        db_pool = None
        logging.warning("⚠️ DATABASE_URL not set")
except Exception as e:
    logging.error(f"❌ Failed to initialize database pool: {e}")
    db_pool = None

def get_db_connection():
    if not db_pool: return None
    try:
        return db_pool.getconn()
    except Exception as e:
        logging.error(f"DB Connection Error: {e}")
        return None

def release_db_connection(conn):
    if db_pool and conn:
        db_pool.putconn(conn)

# AI CLIENT SETUP
def init_ai_client():
    if GROQ_API_KEY:
        try:
            return OpenAI(api_key=GROQ_API_KEY, base_url="https://api.groq.com/openai/v1")
        except Exception as e:
            logging.error(f"Groq Client Init Error: {e}")
    return None

GROQ_CLIENT = init_ai_client()

# MEMORY MANAGEMENT
def load_memory():
    try:
        if os.path.exists('memory.json'):
            with open('memory.json', 'r') as f:
                return json.load(f)
    except Exception: pass
    return {"admin_instructions": "You are Jeet 💙, a loving AI boyfriend."}

def save_memory(memory_data):
    try:
        with open('memory.json', 'w') as f:
            json.dump(memory_data, f, indent=2)
        return True
    except Exception: return False

def init_db():
    conn = get_db_connection()
    if not conn: return
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS users (id BIGINT PRIMARY KEY, memory TEXT, mood TEXT)")
            cur.execute("CREATE TABLE IF NOT EXISTS messages (id SERIAL PRIMARY KEY, user_id BIGINT, message TEXT, response TEXT, timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP, chat_type TEXT DEFAULT 'normal')")
            cur.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)")
            cur.execute("CREATE TABLE IF NOT EXISTS diary (user_id BIGINT PRIMARY KEY, notes JSONB, last_ai_line TEXT)")
            
            # Add indexes for faster history loading
            cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_user_type_time ON messages (user_id, chat_type, timestamp DESC)")
            conn.commit()
    except Exception as e:
        logging.error(f"Table creation failed: {e}")
    finally:
        release_db_connection(conn)

init_db()
MEMORY = load_memory()

# DB HELPERS
def get_user_data(user_id):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if row: return dict(row)
        finally: release_db_connection(conn)
    return {"id": user_id, "memory": "", "mood": "loving"}

def update_user_data(user_id, memory, mood):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO users (id, memory, mood) VALUES (%s, %s, %s) ON CONFLICT (id) DO UPDATE SET memory = EXCLUDED.memory, mood = EXCLUDED.mood", (user_id, memory, mood))
                conn.commit()
        finally: release_db_connection(conn)

def save_message(user_id, msg, response, chat_type="normal"):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO messages (user_id, message, response, chat_type) VALUES (%s, %s, %s, %s)", (user_id, msg, response, chat_type))
                conn.commit()
        finally: release_db_connection(conn)

def get_messages(user_id, limit=20, chat_type="normal"):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT message, response, timestamp FROM messages WHERE user_id = %s AND chat_type = %s ORDER BY timestamp DESC LIMIT %s", (user_id, chat_type, limit))
                return [dict(row) for row in cur.fetchall()][::-1]
        except Exception: return []
        finally: release_db_connection(conn)
    return []

def get_config(key, default):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM config WHERE key = %s", (key,))
                row = cur.fetchone()
                if row: return row[0]
        finally: release_db_connection(conn)
    return default

def get_diary(user_id):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM diary WHERE user_id = %s", (user_id,))
                row = cur.fetchone()
                if row: return dict(row)
        finally: release_db_connection(conn)
    return {"notes": [], "last_ai_line": "Thinking of you... ✨"}

def update_diary(user_id, notes, last_ai_line):
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO diary (user_id, notes, last_ai_line) VALUES (%s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET notes = EXCLUDED.notes, last_ai_line = EXCLUDED.last_ai_line", (user_id, json.dumps(notes), last_ai_line))
                conn.commit()
        finally: release_db_connection(conn)

# FLASK APP
app = Flask(__name__)
app.secret_key = os.environ.get("SESSION_SECRET", secrets.token_hex(16))

@app.after_request
def add_header(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response

@app.route("/")
def index():
    if session.get("admin_auth"): return render_template("index.html", user_role="viewer")
    if session.get("auth"): return render_template("index.html", user_role="aradhya")
    return render_template("login.html")

@app.route("/login", methods=["POST"])
def login():
    global MEMORY
    password = get_config('web_password', WEB_PASSWORD)
    if request.json.get("password") == password:
        session["auth"] = True
        MEMORY = load_memory()
        return jsonify({"success": True})
    return jsonify({"success": False}), 401

@app.route("/chat/history")
def chat_history():
    if not session.get("auth") and not session.get("admin_auth"): return jsonify([]), 401
    chat_type = request.args.get("type", "normal")
    return jsonify(get_messages(OWNER_ID, limit=20, chat_type=chat_type))

@app.route("/chat", methods=["POST"])
def chat():
    global MEMORY
    if not session.get("admin_auth") and not session.get("auth"): return jsonify({"error": "No Auth"}), 401
    
    msg = request.json.get("message", "")
    if not msg: return jsonify({"error": "Empty message"}), 400
    
    is_repair_chat = request.json.get("repair_mode", False)
    chat_type = "admin" if (session.get("admin_auth") and is_repair_chat) else "normal"
    
    user_data = get_user_data(OWNER_ID)
    full_history = get_messages(OWNER_ID, limit=10, chat_type=chat_type)
    recent_context = "\n".join([f"U: {m['message']}\nB: {m['response']}" for m in full_history])
    
    admin_instructions = MEMORY.get("admin_instructions", "You are Jeet 💙, a loving and protective AI.")
    
    if chat_type == "admin":
        prompt = f"SYSTEM: REPAIR MODE. Creator/Admin: {msg}\nContext: {recent_context}"
    else:
        prompt = f"{admin_instructions}\nRules: strictly male.\n{recent_context}\nHer: {msg}"

    reply = None
    try:
        if GROQ_CLIENT:
            res = GROQ_CLIENT.chat.completions.create(model="llama-3.3-70b-versatile", messages=[{"role":"system","content":prompt}])
            reply = res.choices[0].message.content.strip()
    except Exception as e:
        logging.error(f"AI ERROR: {e}")

    if not reply: reply = "Bubu, signal weak hai... contact Jeet 🐻💖"
    
    if chat_type == "normal":
        update_user_data(OWNER_ID, (user_data.get('memory', '') + f"\nU: {msg}\nB: {reply}")[-5000:], "loving")
    save_message(OWNER_ID, msg, reply, chat_type=chat_type)
    
    return jsonify({"reply": reply})

@app.route("/telegram", methods=["POST"])
def telegram_webhook():
    if not TG_TOKEN:
        return "No TG_TOKEN", 200
        
    data = request.get_json()
    if not data or "message" not in data:
        return "ok"

    message = data.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    text = message.get("text", "").strip()

    if not text:
        return "ok"

    try:
        # Check if user is the owner
        if chat_id != OWNER_ID and OWNER_ID != 0:
            logging.info(f"Blocked message from unauthorized chat_id: {chat_id}")
            requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", 
                         json={"chat_id": chat_id, "text": "Sorry, I only talk to my owner. 💙"})
            return "ok"

        # AI Context
        user_data = get_user_data(OWNER_ID)
        full_history = get_messages(OWNER_ID, limit=10)
        recent_context = "\n".join([f"U: {m['message']}\nB: {m['response']}" for m in full_history])
        
        admin_instructions = MEMORY.get("admin_instructions", "You are Jeet 💙, a loving AI boyfriend.")
        prompt = f"{admin_instructions}\n[CONTEXT: Use respectful 'Aap' if specified, otherwise be sweet.]\n{recent_context}\nMaster: {text}"

        reply = None
        if GROQ_CLIENT:
            res = GROQ_CLIENT.chat.completions.create(model="llama-3.3-70b-versatile", messages=[{"role":"system","content":prompt}])
            reply = res.choices[0].message.content.strip()

        if not reply:
            reply = "Bubu, signal weak hai... 🐻💖"

        # Save and Send
        update_user_data(OWNER_ID, (user_data.get('memory', '') + f"\nU: {text}\nB: {reply}")[-5000:], "loving")
        save_message(OWNER_ID, text, reply)
        
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": reply}
        )
    except Exception as e:
        logging.error(f"Telegram Error: {e}")

    return "ok"

@app.route("/diary/get")
def get_diary_route():
    if not (session.get("auth") or session.get("admin_auth")): return jsonify({}), 401
    return jsonify(get_diary(OWNER_ID))

@app.route("/notes/add", methods=["POST"])
def add_note():
    if not (session.get("auth") or session.get("admin_auth")): return jsonify({"success": False}), 401
    note_text = request.json.get("text", "").strip()
    if not note_text: return jsonify({"success": False}), 400
    diary = get_diary(OWNER_ID)
    notes = diary.get('notes', [])
    new_note = {"text": note_text, "timestamp": datetime.now().isoformat(), "id": int(datetime.now().timestamp() * 1000)}
    notes.append(new_note)
    update_diary(OWNER_ID, notes, diary.get('last_ai_line', 'Thinking of you... ✨'))
    return jsonify({"success": True, "note": new_note})

@app.route("/notes/list")
def list_notes():
    if not (session.get("auth") or session.get("admin_auth")): return jsonify([]), 401
    return jsonify(get_diary(OWNER_ID).get('notes', []))

@app.route("/music/list")
def music_list():
    path = 'static/music'
    os.makedirs(path, exist_ok=True)
    return jsonify([f for f in os.listdir(path) if f.endswith(('.mp3', '.wav', '.m4a', '.ogg'))])

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})

@app.route("/admin_login", methods=["POST"])
def admin_login_route():
    if request.json.get("password") == os.environ.get("ADMIN_PASSWORD", "admin"):
        session["admin_auth"] = True
        return jsonify({"success": True})
    return jsonify({"success": False}), 401

@app.route("/admin_dashboard")
def admin_dashboard_route():
    return render_template("admin.html") if session.get("admin_auth") else redirect("/")

@app.route("/admin/clear_data", methods=["POST"])
def clear_data():
    if not session.get("admin_auth"): return jsonify({"success": False}), 401
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("TRUNCATE messages, diary, users, config")
                conn.commit()
                return jsonify({"success": True})
        except Exception as e:
            logging.error(f"Clear data error: {e}")
        finally:
            release_db_connection(conn)
    return jsonify({"success": False}), 500

@app.route("/admin/users")
def get_users():
    if not session.get("admin_auth"): return jsonify([]), 401
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM users")
                return jsonify([dict(row) for row in cur.fetchall()])
        finally: release_db_connection(conn)
    return jsonify([]), 500

@app.route("/repair/history")
def repair_history():
    if not session.get("admin_auth"): return jsonify([]), 401
    return jsonify(get_messages(OWNER_ID, limit=50, chat_type="admin"))

@app.route("/repair/delete_old", methods=["POST"])
def delete_old_messages():
    if not session.get("admin_auth"): return jsonify({"success": False}), 401
    conn = get_db_connection()
    if conn:
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM messages WHERE timestamp < NOW() - INTERVAL '30 days'")
                conn.commit()
                return jsonify({"success": True})
        finally: release_db_connection(conn)
    return jsonify({"success": False}), 500

if __name__ == "__main__":
    # If no DB pool, we can't do much, but we should handle it gracefully
    app.run(host="0.0.0.0", port=5000)
