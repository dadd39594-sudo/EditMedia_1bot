import os
import io
import sys
import json
import atexit
import tempfile
import subprocess
try:
    import fcntl
except ImportError:
    fcntl = None
import html
import hmac
import requests
import telebot
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory
import firebase_admin
from firebase_admin import credentials, firestore
import cloudinary
import cloudinary.uploader
from urllib.parse import quote

app = Flask(__name__, template_folder='templates', static_folder='static')

# Initialize Telebot client for Flask API calls (Force Join verification)
BOT_TOKEN = os.environ.get("BOT_TOKEN")
bot_api = telebot.TeleBot(BOT_TOKEN) if BOT_TOKEN else None

# ==========================================
# 0. INITIALIZE FIREBASE ADMIN IN FLASK SCOPE
# ==========================================
db = None
try:
    if not firebase_admin._apps:
        firebase_json_str = os.environ.get("FIREBASE_CRED_JSON")
        if firebase_json_str:
            cred_dict = json.loads(firebase_json_str)
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
        else:
            firebase_admin.initialize_app()
    db = firestore.client()
    print("✅ Flask Scope: Firebase Admin initialized successfully!", flush=True)
except Exception as e:
    print(f"⚠️ Flask Scope: Firebase initialization error: {e}", flush=True)
    db = None

def get_user_ref(user_id):
    """Returns Firestore document reference for user."""
    if db is None or not user_id:
        return None
    return db.collection("users").document(str(user_id))

def verify_and_deduct_credits(user_id, amount=1):
    """
    Atomically checks if user has >= amount credits in Firebase using a Firestore Transaction.
    Returns (True, remaining_credits, None) if success and deducted.
    Returns (False, current_credits, error_message) if insufficient credits or banned.
    """
    if not user_id:
        return False, 0, "User ID is required"

    if db is None:
        # Fallback if running without Firebase credentials in local/test environment
        return True, 999, None

    try:
        user_ref = get_user_ref(user_id)
        transaction = db.transaction()

        @firestore.transactional
        def _deduct_in_transaction(txn, ref):
            doc = ref.get(transaction=txn)
            if not doc.exists:
                initial_credits = 10
                if initial_credits < amount:
                    return False, initial_credits, "Insufficient Credits"
                new_credits = initial_credits - amount
                txn.set(ref, {
                    "id": int(user_id) if str(user_id).isdigit() else user_id,
                    "credits": new_credits,
                    "referrals": 0,
                    "is_banned": False
                })
                return True, new_credits, None

            user_data = doc.to_dict() or {}
            if user_data.get("is_banned", False):
                return False, 0, "Account has been suspended"

            current_credits = user_data.get("credits", 0)
            if current_credits < amount:
                return False, current_credits, "Insufficient Credits"

            new_credits = current_credits - amount
            txn.update(ref, {"credits": new_credits})
            return True, new_credits, None

        return _deduct_in_transaction(transaction, user_ref)
    except Exception as e:
        print(f"Error checking/deducting credits for {user_id}: {e}", flush=True)
        return False, 0, f"Database operation failed: {str(e)}"

# ==========================================
# ১. FLASK WEB APP & BACKEND APIS
# ==========================================
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/style.css')
def serve_css():
    return send_from_directory('static', 'style.css')

@app.route('/script.js')
def serve_js():
    return send_from_directory('static', 'script.js')

@app.route('/log')
def view_log():
    expected_key = os.environ.get("LOG_SECRET") or os.environ.get("ADMIN_ID")
    provided_key = request.args.get("key", "")
    if not expected_key or not provided_key or not hmac.compare_digest(str(provided_key), str(expected_key)):
        return "403 Forbidden: Invalid or missing log key.", 403
    try:
        with open("bot_debug.log", "r", encoding="utf-8") as f:
            logs = html.escape(f.read())
        return f"<h1>Bot CCTV Logs:</h1><pre style='font-size: 15px; color: green;'>{logs}</pre>"
    except Exception as e:
        return f"Log file error: {html.escape(str(e))}", 500

# Force Join Channel Membership Verification API
@app.route('/api/check_membership', methods=['POST'])
def check_membership():
    try:
        data = request.get_json(silent=True) or request.form or {}
        user_id = data.get('user_id')

        raw_channels = os.environ.get('REQUIRED_CHANNELS', '@yourchannel1')
        channels = [c.strip() for c in raw_channels.split(',') if c.strip()]

        if not channels or not user_id or not bot_api:
            return jsonify({"channels": [], "unjoined": []})

        unjoined = []
        for ch in channels:
            try:
                member = bot_api.get_chat_member(ch, int(user_id))
                # Allowed active statuses: creator, administrator, member, restricted
                if member.status not in ['creator', 'administrator', 'member', 'restricted']:
                    clean_ch = ch.replace('@', '').strip()
                    unjoined.append({
                        "id": ch,
                        "name": ch,
                        "url": f"https://t.me/{clean_ch}"
                    })
            except Exception:
                # If error occurs (user not in channel, etc.), consider unjoined
                clean_ch = ch.replace('@', '').strip()
                unjoined.append({
                    "id": ch,
                    "name": ch,
                    "url": f"https://t.me/{clean_ch}"
                })

        return jsonify({"channels": unjoined, "unjoined": unjoined})
    except Exception as e:
        return jsonify({"error": str(e), "channels": [], "unjoined": []}), 500

# 1. API: Get User Credits and Referrals from Firebase
@app.route('/api/get_user', methods=['GET', 'POST'])
def get_user():
    try:
        if request.method == 'POST':
            data = request.get_json(silent=True) or request.form or {}
            user_id = data.get('user_id')
        else:
            user_id = request.args.get('user_id')

        if not user_id:
            return jsonify({"error": "user_id is required", "credits": 0, "referrals": 0}), 400

        if db is None:
            return jsonify({
                "user_id": str(user_id),
                "credits": 10,
                "referrals": 0,
                "status": "dev_mode"
            })

        user_ref = get_user_ref(user_id)
        doc = user_ref.get()
        if doc.exists:
            user_data = doc.to_dict() or {}
            return jsonify({
                "user_id": str(user_id),
                "credits": user_data.get("credits", 0),
                "referrals": user_data.get("referrals", 0),
                "is_banned": user_data.get("is_banned", False),
                "name": user_data.get("name", "")
            })
        else:
            # First-time user record creation with 10 default credits
            new_data = {
                "id": int(user_id) if str(user_id).isdigit() else user_id,
                "credits": 10,
                "referrals": 0,
                "is_banned": False
            }
            user_ref.set(new_data)
            return jsonify({
                "user_id": str(user_id),
                "credits": 10,
                "referrals": 0,
                "is_banned": False
            })
    except Exception as e:
        return jsonify({"error": str(e), "credits": 0, "referrals": 0}), 500

# 2. API: Deduct Credit (Universal Credit Deduction System)
@app.route('/api/deduct_credit', methods=['POST'])
def deduct_credit():
    try:
        data = request.get_json(silent=True) or request.form or {}
        user_id = data.get('user_id')
        if not user_id:
            return jsonify({"error": "user_id is required"}), 400

        can_proceed, remaining_credits, err_msg = verify_and_deduct_credits(user_id, amount=1)
        if not can_proceed:
            return jsonify({"error": err_msg or "Insufficient Credits", "credits": remaining_credits}), 403

        return jsonify({
            "success": True,
            "credits": remaining_credits
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# 2. API: Image Upload via Cloudinary (Does NOT deduct credits)
# Cloudinary Configuration (loaded securely from environment variables)
CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.environ.get("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.environ.get("CLOUDINARY_API_SECRET")
CLOUDINARY_CONFIGURED = bool(
    os.environ.get("CLOUDINARY_URL")
    or (CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET)
)

if CLOUDINARY_CLOUD_NAME and CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET:
    cloudinary.config(
        cloud_name=CLOUDINARY_CLOUD_NAME,
        api_key=CLOUDINARY_API_KEY,
        api_secret=CLOUDINARY_API_SECRET,
        secure=True
    )
elif os.environ.get("CLOUDINARY_URL"):
    cloudinary.config(secure=True)
else:
    print("⚠️ Warning: Cloudinary credentials not set in environment variables.", flush=True)

ALLOWED_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

@app.route('/api/upload', methods=['POST'])
def upload_to_cloudinary():
    if not CLOUDINARY_CONFIGURED:
        return jsonify({'error': 'Cloud storage is not configured on the server.'}), 500

    user_id = request.form.get('user_id', '').strip()
    if not user_id or not user_id.isdigit():
        return jsonify({'error': 'Valid Telegram user_id is required.'}), 401

    if db is not None:
        try:
            user_ref = get_user_ref(user_id)
            doc = user_ref.get() if user_ref else None
            if doc and doc.exists and (doc.to_dict() or {}).get("is_banned", False):
                return jsonify({'error': 'Account has been suspended.'}), 403
        except Exception as e:
            print(f"Upload ban-check warning for {user_id}: {e}", flush=True)

    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    mimetype = (file.mimetype or '').lower()
    if not mimetype.startswith('image/') and ext not in ALLOWED_IMAGE_EXTS:
        return jsonify({'error': 'Only image files are allowed.'}), 400

    file.stream.seek(0, os.SEEK_END)
    file_size = file.stream.tell()
    file.stream.seek(0)
    if file_size <= 0:
        return jsonify({'error': 'Uploaded file is empty.'}), 400
    if file_size > MAX_UPLOAD_BYTES:
        return jsonify({'error': 'File too large. Maximum allowed size is 10 MB.'}), 413

    try:
        result = cloudinary.uploader.upload(file, resource_type="image")
        return jsonify({'url': result.get('secure_url')})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


ALLOWED_DM_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.pdf', '.zip'}
MAX_DM_BYTES = 20 * 1024 * 1024  # 20 MB

@app.route('/api/send_to_dm', methods=['POST'])
def send_file_to_dm():
    import json as _json

    bot_token = (
        os.environ.get("BOT_TOKEN")
        or os.environ.get("TELEGRAM_BOT_TOKEN")
        or globals().get("BOT_TOKEN")
    )
    if not bot_token:
        return jsonify({'error': 'Bot token is not configured on the server.'}), 500

    user_id = request.form.get('user_id', '').strip()
    if not user_id or not user_id.isdigit():
        return jsonify({'error': 'Valid Telegram user_id is required.'}), 401

    if db is not None:
        try:
            user_ref = get_user_ref(user_id)
            doc = user_ref.get() if user_ref else None
            if doc and doc.exists and (doc.to_dict() or {}).get("is_banned", False):
                return jsonify({'error': 'Account has been suspended.'}), 403
        except Exception as e:
            print(f"Send-to-DM ban-check warning for {user_id}: {e}", flush=True)

    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded.'}), 400

    file = request.files['file']
    custom_name = request.form.get('filename', '').strip()
    filename = os.path.basename(custom_name or file.filename or 'editmedia_output.png')
    ext = os.path.splitext(filename)[1].lower()
    mimetype = (file.mimetype or 'application/octet-stream').lower()

    if ext not in ALLOWED_DM_EXTS and not mimetype.startswith('image/') and mimetype != 'application/pdf':
        return jsonify({'error': 'Unsupported file type. Only images and PDFs are allowed.'}), 400

    file.stream.seek(0, os.SEEK_END)
    file_size = file.stream.tell()
    file.stream.seek(0)
    if file_size <= 0:
        return jsonify({'error': 'File is empty.'}), 400
    if file_size > MAX_DM_BYTES:
        return jsonify({'error': 'File too large for DM (Max 20 MB).'}), 413

    size_kb = round(file_size / 1024, 1)
    size_label = f"{round(size_kb / 1024, 2)} MB" if size_kb >= 1024 else f"{size_kb} KB"
    safe_fname = html.escape(filename)
    caption = (
        "<b>◈ ᴇᴅɪᴛᴍᴇᴅɪᴀ ᴘʀᴏ sᴛᴜᴅɪᴏ</b>\n"
        f"▸ <b>ꜰɪʟᴇ:</b> <code>{safe_fname}</code>\n"
        f"▸ <b>sɪᴢᴇ:</b> {size_label}\n"
        "✓ <i>ᴅᴇʟɪᴠᴇʀᴇᴅ ɪɴ ᴏʀɪɢɪɴᴀʟ ǫᴜᴀʟɪᴛʏ</i>"
    )
    reply_markup = _json.dumps({
        "inline_keyboard": [[
            {"text": "✕ ᴅᴇʟᴇᴛᴇ ᴍᴇssᴀɢᴇ", "callback_data": "delete_msg", "style": "danger"}
        ]]
    })

    try:
        tg_url = f"https://api.telegram.org/bot{bot_token}/sendDocument"
        resp = requests.post(
            tg_url,
            data={
                "chat_id": user_id,
                "caption": caption,
                "parse_mode": "HTML",
                "reply_markup": reply_markup
            },
            files={"document": (filename, file.stream, mimetype)},
            timeout=30
        )
        res_json = resp.json()
        if res_json.get("ok"):
            return jsonify({'ok': True, 'message': 'File sent to your Telegram DM!'})
        desc = res_json.get("description", "Telegram refused the file.")
        return jsonify({'error': f"Telegram API: {desc}"}), 502
    except Exception as e:
        return jsonify({'error': f"Failed to send file: {str(e)}"}), 500

# ==========================================
# ২. TELEBOT (pyTelegramBotAPI) BOT
# ==========================================
bot_code = r"""
import re
import threading
import os
import sys
import json
import html
import urllib.parse
from urllib.parse import quote
import asyncio
import time
from datetime import datetime
import requests
import inspect

print("✅ Bot script is starting...", flush=True)

# --- Keep existing Asyncio Event Loop logic intact ---
try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())
print("✅ Asyncio loop initialized before Telebot!", flush=True)
# -----------------------------------------------------

try:
    import telebot
    from telebot.types import (
        InlineKeyboardMarkup,
        InlineKeyboardButton,
        WebAppInfo
    )
    import firebase_admin
    from firebase_admin import credentials, firestore
    print("✅ Telebot & Firebase libraries loaded!", flush=True)
except Exception as e:
    print(f"❌ MODULE ERROR: {e}", flush=True)
    sys.exit(1)

# Ensure InlineKeyboardButton accepts Telegram API 9.4 'style' across all Telebot versions
try:
    _sig = inspect.signature(InlineKeyboardButton.__init__)
    if "style" not in _sig.parameters and not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _sig.parameters.values()):
        _orig_ikb_init = InlineKeyboardButton.__init__
        def _safe_ikb_init(self, *args, **kwargs):
            style = kwargs.pop("style", None)
            _orig_ikb_init(self, *args, **kwargs)
            if style:
                setattr(self, "style", style)
        InlineKeyboardButton.__init__ = _safe_ikb_init
except Exception:
    pass

# Initialize Firebase
try:
    if not firebase_admin._apps:
        firebase_json_str = os.environ.get("FIREBASE_CRED_JSON")
        if firebase_json_str:
            cred_dict = json.loads(firebase_json_str)
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
        else:
            firebase_admin.initialize_app()
    db = firestore.client()
    print("✅ Firebase initialized successfully!", flush=True)
except Exception as e:
    print(f"⚠️ Firebase initialization failed: {e}", flush=True)
    db = None

# Configuration
BOT_TOKEN = os.environ.get("BOT_TOKEN")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://google.com")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))

if BOT_TOKEN:
    try:
        requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/deleteWebhook")
        print("✅ Webhook cleared!", flush=True)
    except Exception as e:
        print(f"⚠️ Could not clear webhook: {e}", flush=True)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# State trackers
admin_states = {}
user_states = {}

# --- HELPER FUNCTIONS ---
def esc(text):
    return html.escape(str(text)) if text else ""

def _is_rich_html(text):
    t = str(text)
    return any(tag in t for tag in ("<h1>", "<h2>", "<h3>", "<table>", "<details>", "<hr>", "<hr/>"))

def safe_edit_message(text, chat_id, message_id, reply_markup=None):
    # Safely edits a message; auto-routes Bot API 10.3 Rich HTML via edit_rich_message.
    if _is_rich_html(text):
        return edit_rich_message(chat_id, message_id, text, reply_markup=reply_markup)
    try:
        return bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=reply_markup
        )
    except Exception as e:
        if "message is not modified" in str(e).lower():
            return None
        print(f"⚠️ safe_edit_message error: {e}", flush=True)
        return None

_CACHED_BOT_INFO = None
def get_bot_info():
    # Caches bot.get_me() to avoid repeated Telegram API calls.
    global _CACHED_BOT_INFO
    if _CACHED_BOT_INFO is None:
        _CACHED_BOT_INFO = bot.get_me()
    return _CACHED_BOT_INFO


# ==========================================
# BOT API 10.3 RICH MESSAGE & MINI APP ENGINE
# ==========================================
_SMALL_CAPS_SRC = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_SMALL_CAPS_DST = "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ"
_SMALL_CAPS_MAP = str.maketrans(_SMALL_CAPS_SRC, _SMALL_CAPS_DST)

def to_small_caps(text):
    # Converts ASCII letters to Small Caps while preserving emojis and numbers.
    return str(text).translate(_SMALL_CAPS_MAP)

def styled_btn(text, callback_data=None, url=None, web_app_url=None, style=None, copy_text=None):
    # Builds a Bot API 10.3 inline button (Small Caps + Mini App + primary/success/danger styles).
    btn = {"text": to_small_caps(text)}
    if web_app_url:
        btn["web_app"] = {"url": str(web_app_url)}
    elif url:
        btn["url"] = str(url)
    elif callback_data:
        btn["callback_data"] = str(callback_data)
    elif copy_text:
        btn["copy_text"] = {"text": str(copy_text)}
    if style in ("primary", "success", "danger"):
        btn["style"] = style
    return btn

class StyledMarkup(telebot.types.JsonSerializable):
    # Compatible with BOTH pyTelegramBotAPI and Bot API 10.3 raw HTTP calls.
    def __init__(self, rows):
        self._data = {"inline_keyboard": [row for row in rows if row]}
    def to_dict(self):
        return self._data
    def to_json(self):
        return json.dumps(self._data)

def styled_markup(rows):
    # Wraps rows of styled_btn() dicts into a StyledMarkup object.
    return StyledMarkup(rows)

def _serialize_markup(reply_markup):
    if reply_markup is None:
        return None
    if isinstance(reply_markup, dict):
        return reply_markup
    if hasattr(reply_markup, "to_dict"):
        return reply_markup.to_dict()
    return None

def _rich_html_to_fallback(rich_html):
    # Converts Rich Message HTML blocks into standard Telegram HTML for safe fallback.
    nl = chr(10)
    text = str(rich_html)
    text = re.sub(r"<h[1-6][^>]*>(.*?)</h[1-6]>", lambda m: nl + "<b>" + m.group(1) + "</b>" + nl, text, flags=re.S)
    text = re.sub(r"<hr[^>]*/?>", nl + "───────────────" + nl, text)
    text = re.sub(r"<summary[^>]*>(.*?)</summary>", lambda m: nl + "<b>▸ " + m.group(1) + "</b>" + nl, text, flags=re.S)
    text = re.sub(r"</?(details|table|thead|tbody|ul|ol)[^>]*>", nl, text)
    text = re.sub(r"<tr[^>]*>", "", text)
    text = re.sub(r"</tr>", nl, text)
    text = re.sub(r"<t[hd][^>]*>(.*?)</t[hd]>", lambda m: m.group(1) + " | ", text, flags=re.S)
    text = re.sub(r" \| " + nl, nl, text)
    text = re.sub(r"<li[^>]*>(.*?)</li>", lambda m: "• " + m.group(1) + nl, text, flags=re.S)
    text = re.sub(r"<p[^>]*>(.*?)</p>", lambda m: m.group(1) + nl, text, flags=re.S)
    text = re.sub(r"<br[^>]*/?>", nl, text)
    while nl + nl + nl in text:
        text = text.replace(nl + nl + nl, nl + nl)
    return text.strip()

def _tg_raw_api(method, payload):
    url = f"https://api.telegram.org/bot{bot.token}/{method}"
    resp = requests.post(url, json=payload, timeout=15)
    return resp.json()

def send_rich_message(chat_id, rich_html, reply_markup=None, fallback_text=None):
    # Sends a Telegram Bot API 10.3 Rich Message with automatic standard HTML fallback.
    markup_dict = _serialize_markup(reply_markup)
    payload = {
        "chat_id": chat_id,
        "rich_message": {"html": rich_html}
    }
    if markup_dict:
        payload["reply_markup"] = markup_dict
    try:
        res = _tg_raw_api("sendRichMessage", payload)
        if res.get("ok"):
            return res.get("result")
        print(f"⚠️ sendRichMessage fallback ({res.get('description')})", flush=True)
    except Exception as e:
        print(f"⚠️ sendRichMessage error: {e}", flush=True)

    fb_payload = {
        "chat_id": chat_id,
        "text": fallback_text or _rich_html_to_fallback(rich_html),
        "parse_mode": "HTML"
    }
    if markup_dict:
        fb_payload["reply_markup"] = markup_dict
    try:
        res = _tg_raw_api("sendMessage", fb_payload)
        if res.get("ok"):
            return res.get("result")
    except Exception as e:
        print(f"⚠️ sendMessage fallback error: {e}", flush=True)
    return None

def edit_rich_message(chat_id, message_id, rich_html, reply_markup=None, fallback_text=None):
    # Edits a message using Bot API 10.3 rich_message with safe fallback.
    markup_dict = _serialize_markup(reply_markup)
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "rich_message": {"html": rich_html}
    }
    if markup_dict:
        payload["reply_markup"] = markup_dict
    try:
        res = _tg_raw_api("editMessageText", payload)
        if res.get("ok"):
            return res.get("result")
        desc = str(res.get("description", "")).lower()
        if "message is not modified" in desc:
            return None
        print(f"⚠️ editMessageText rich fallback ({res.get('description')})", flush=True)
    except Exception as e:
        print(f"⚠️ editMessageText rich error: {e}", flush=True)

    fb_payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": fallback_text or _rich_html_to_fallback(rich_html),
        "parse_mode": "HTML"
    }
    if markup_dict:
        fb_payload["reply_markup"] = markup_dict
    try:
        res = _tg_raw_api("editMessageText", fb_payload)
        if res.get("ok"):
            return res.get("result")
        desc = str(res.get("description", "")).lower()
        if "message is not modified" in desc:
            return None
    except Exception as e:
        print(f"⚠️ editMessageText fallback error: {e}", flush=True)
    return None


prompt_messages = {}
admin_broadcast_drafts = {}

class _AnyContentTypes(list):
    # Matches ALL Telegram content types including Bot API 10.3 rich_message & unknown types.
    def __contains__(self, item):
        return True

_ANY_CONTENT_TYPES = _AnyContentTypes([
    "text", "photo", "video", "document", "audio", "voice",
    "sticker", "animation", "video_note", "poll", "location",
    "contact", "rich_message", "unknown"
])

def clear_broadcast_draft(user_id):
    # Clears any pending broadcast draft and auto-deletes its kept forwarded source post.
    draft = admin_broadcast_drafts.pop(user_id, None)
    if isinstance(draft, dict) and draft.get("mode") == "copy":
        safe_delete_message(draft.get("from_chat_id"), draft.get("message_id"))

def build_copied_broadcast_markup(raw_json):
    # Preserves any URL/WebApp buttons from forwarded message and appends Delete Message button.
    rows = []
    rm = raw_json.get("reply_markup") if isinstance(raw_json, dict) else None
    if isinstance(rm, dict) and isinstance(rm.get("inline_keyboard"), list):
        for row in rm["inline_keyboard"]:
            clean_row = []
            if isinstance(row, list):
                for btn in row:
                    if isinstance(btn, dict) and btn.get("text"):
                        if btn.get("url") or btn.get("web_app") or btn.get("copy_text"):
                            clean_row.append(btn)
            if clean_row:
                rows.append(clean_row)
    rows.append([styled_btn("✕ Delete Message", callback_data="delete_msg", style="danger")])
    return styled_markup(rows)

def extract_forwarded_url_rows(raw_json):
    # Extracts safe URL/WebApp/Copy buttons from a forwarded message.
    rows = []
    rm = raw_json.get("reply_markup") if isinstance(raw_json, dict) else None
    if isinstance(rm, dict) and isinstance(rm.get("inline_keyboard"), list):
        for row in rm["inline_keyboard"]:
            clean_row = []
            if isinstance(row, list):
                for btn in row:
                    if isinstance(btn, dict) and btn.get("text"):
                        if btn.get("url") or btn.get("web_app") or btn.get("copy_text"):
                            clean_row.append(btn)
            if clean_row:
                rows.append(clean_row)
    return rows

def compose_broadcast_markup(custom_rows):
    # Combines custom user buttons with the mandatory Delete Message button.
    final_rows = list(custom_rows or [])
    final_rows.append([styled_btn("✕ Delete Message", callback_data="delete_msg", style="danger")])
    return styled_markup(final_rows)

def render_broadcast_builder(user_id, chat_id, notice=None):
    # Renders the interactive Broadcast Builder card with button list, Live Preview & Confirm.
    draft = admin_broadcast_drafts.get(user_id)
    if not draft:
        return
    custom_rows = draft.get("custom_rows", [])
    btn_count = sum(len(r) for r in custom_rows)
    btn_rows_html = ""
    if btn_count > 0:
        idx = 1
        for row in custom_rows:
            for b in row:
                st = b.get("style") or "default"
                lbl = esc(b.get("text", "Button"))
                btn_rows_html += f"<tr><td><b>{idx}. {lbl}</b></td><td>{esc(st)}</td></tr>"
                idx += 1
    else:
        btn_rows_html = "<tr><td><i>No custom buttons yet</i></td><td>—</td></tr>"

    notice_html = f"<p><b>{esc(notice)}</b></p>" if notice else ""
    post_type = esc(draft.get("post_type", "Rich Post"))
    card_html = (
        "<h2>✦ Rich Broadcast Builder</h2>"
        f"{notice_html}"
        "<p>Add custom colored buttons, check <b>Live Preview</b>, or tap <b>Confirm &amp; Send All</b>.</p>"
        "<table>"
        "<thead><tr><th>Property</th><th>Details</th></tr></thead>"
        "<tbody>"
        f"<tr><td><b>✦ Post Type</b></td><td><b>{post_type}</b></td></tr>"
        f"<tr><td><b>⊕ Custom Buttons</b></td><td><b>{btn_count}</b></td></tr>"
        "</tbody>"
        "</table>"
        "<table>"
        "<thead><tr><th>Added Button</th><th>Color</th></tr></thead>"
        f"<tbody>{btn_rows_html}</tbody>"
        "</table>"
    )
    kb_rows = [
        [
            styled_btn("⊕ Add Button", callback_data="admin_bc_add_btn", style="primary"),
            styled_btn("◎ Live Preview", callback_data="admin_bc_live_preview", style="primary")
        ]
    ]
    if btn_count > 0:
        kb_rows.append([styled_btn("✕ Clear Buttons", callback_data="admin_bc_clear_btns", style="danger")])
    kb_rows.append([styled_btn("✓ Confirm & Send All", callback_data="admin_broadcast_confirm", style="success")])
    kb_rows.append([
        styled_btn("↺ Different Post", callback_data="admin_broadcast_rich", style="primary"),
        styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")
    ])
    update_prompt_rich(user_id, chat_id, card_html, reply_markup=styled_markup(kb_rows), keep_prompt=True)

def copy_message_smart(chat_id, from_chat_id, message_id, reply_markup=None):
    # Copies any Telegram message (including Bot API 10.3 Rich Messages) with safe markup fallback.
    payload = {
        "chat_id": chat_id,
        "from_chat_id": from_chat_id,
        "message_id": message_id
    }
    markup_dict = _serialize_markup(reply_markup)
    if markup_dict:
        payload["reply_markup"] = markup_dict
    res = _tg_raw_api("copyMessage", payload)
    if res.get("ok"):
        return True
    desc = str(res.get("description", "")).lower()
    if markup_dict and not any(k in desc for k in ("blocked", "deactivated", "chat not found", "user not found")):
        payload.pop("reply_markup", None)
        res2 = _tg_raw_api("copyMessage", payload)
        if res2.get("ok"):
            return True
    return False

def parse_rich_broadcast_input(raw_text):
    # Parses plain text or Rich HTML + optional BTN: lines into Bot API 10.3 Rich Broadcast payload.
    src_lines = str(raw_text or "").splitlines()
    body_lines = []
    custom_rows = []

    for raw_ln in src_lines:
        stripped = raw_ln.strip()
        if stripped.upper().startswith("BTN:"):
            spec = stripped[4:].strip()
            parts = [p.strip() for p in spec.split("|") if p.strip()]
            if len(parts) >= 2:
                label = parts[0]
                target = parts[1]
                style = parts[2].lower() if len(parts) >= 3 else "primary"
                if style not in ("primary", "success", "danger"):
                    style = "primary"
                low_t = target.lower()
                if low_t.startswith("webapp:"):
                    w_url = target[7:].strip()
                    if w_url:
                        custom_rows.append([styled_btn(label, web_app_url=w_url, style=style)])
                elif low_t.startswith(("http://", "https://")):
                    custom_rows.append([styled_btn(label, url=target, style=style)])
                else:
                    custom_rows.append([styled_btn(label, callback_data=target, style=style)])
            continue
        body_lines.append(raw_ln)

    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()

    low_body = " ".join(body_lines).lower()
    has_rich_tags = any(
        tag in low_body
        for tag in ("<h1>", "<h2>", "<h3>", "<table>", "<details>", "<p>", "<ul>", "<ol>", "<hr")
    )

    if has_rich_tags:
        rich_html = chr(10).join(body_lines).strip()
    else:
        if not body_lines:
            rich_html = "<h2>◉ Announcement</h2>"
        else:
            title = esc(body_lines[0].strip())
            rest = body_lines[1:]
            while rest and not rest[0].strip():
                rest.pop(0)
            if rest:
                body_html = "<br/>".join(esc(ln) for ln in rest)
                rich_html = f"<h2>◉ {title}</h2><p>{body_html}</p>"
            else:
                rich_html = f"<h2>◉ {title}</h2>"

    final_rows = list(custom_rows)
    final_rows.append([styled_btn("✕ Delete Message", callback_data="delete_msg", style="danger")])
    return rich_html, custom_rows, styled_markup(final_rows)

def safe_delete_message(chat_id, message_id):
    # Deletes user/admin input messages to keep chat clean.
    try:
        bot.delete_message(chat_id, message_id)
    except Exception:
        pass

def update_prompt_rich(user_id, fallback_chat_id, rich_html, reply_markup=None, keep_prompt=False):
    # Edits the active Rich prompt message in-place; falls back to sending a new Rich message.
    target = prompt_messages.get(user_id) if keep_prompt else prompt_messages.pop(user_id, None)
    if target:
        p_chat_id, p_msg_id = target
        res = edit_rich_message(p_chat_id, p_msg_id, rich_html, reply_markup=reply_markup)
        if res is not None:
            return res
    sent = send_rich_message(fallback_chat_id, rich_html, reply_markup=reply_markup)
    if keep_prompt and isinstance(sent, dict) and sent.get("message_id"):
        prompt_messages[user_id] = (fallback_chat_id, sent["message_id"])
    return sent

def safe_answer_callback(call_id, text=None, show_alert=False):
    # Safely answers a callback query, preventing crashes on expired queries.
    try:
        return bot.answer_callback_query(call_id, text=text, show_alert=show_alert)
    except Exception as e:
        print(f"⚠️ safe_answer_callback warning: {e}", flush=True)
        return None

def get_user_ref(user_id):
    if db is None:
        return None
    return db.collection("users").document(str(user_id))

def get_user_data(user_id):
    ref = get_user_ref(user_id)
    if ref:
        doc = ref.get()
        if doc.exists:
            return doc.to_dict()
    return None

def is_user_banned(user_id):
    if user_id == ADMIN_ID:
        return False
    data = get_user_data(user_id)
    return bool(data.get("is_banned", False)) if data else False

def build_main_keyboard(user):
    # Builds Bot API 10.3 StyledMarkup with monochrome text-icons & native Mini App button.
    safe_name = urllib.parse.quote(str(getattr(user, "first_name", "") or "User"))
    safe_username = urllib.parse.quote(str(getattr(user, "username", "") or ""))
    base_url = str(WEBAPP_URL).rstrip("/")
    sep = "&" if "?" in base_url else "?"
    webapp_link = f"{base_url}{sep}user_id={user.id}&name={safe_name}&username={safe_username}"

    if webapp_link.lower().startswith("https://"):
        launch_btn = styled_btn("◈ Launch EditMedia Studio", web_app_url=webapp_link, style="primary")
    else:
        launch_btn = styled_btn("◈ Open EditMedia Studio", url=webapp_link, style="primary")

    rows = [
        [launch_btn],
        [
            styled_btn("❖ How to Use", callback_data="how_to_use", style="primary"),
            styled_btn("✦ Refer & Earn", callback_data="refer_earn", style="success")
        ],
        [
            styled_btn("» Send Request", callback_data="user_request", style="success"),
            styled_btn("◎ Support", callback_data="support", style="primary")
        ]
    ]
    if str(user.id) == str(ADMIN_ID):
        rows.append([styled_btn("⌘ Admin Control Panel", callback_data="admin_panel", style="danger")])
    return styled_markup(rows)

def get_admin_panel_components():
    # Returns Bot API 10.3 Rich Message HTML & styled keyboard for Admin Panel.
    total_users = "N/A"
    banned_users = "N/A"
    total_credits = "N/A"
    if db is not None:
        try:
            docs = list(db.collection("users").stream())
            total_users = len(docs)
            banned_count = 0
            credits_sum = 0
            for d in docs:
                info = d.to_dict() or {}
                if info.get("is_banned", False):
                    banned_count += 1
                credits_sum += int(info.get("credits", 0) or 0)
            banned_users = banned_count
            total_credits = credits_sum
        except Exception as e:
            print(f"Admin stats error: {e}", flush=True)

    text = (
        "<h2>⌘ Admin Control Center</h2>"
        "<p>Manage users, credits, moderation, and live broadcasts from one dashboard.</p>"
        "<table>"
        "<thead><tr><th>Metric</th><th>Live Value</th></tr></thead>"
        "<tbody>"
        f"<tr><td><b>◇ Total Users</b></td><td><b>{total_users}</b></td></tr>"
        f"<tr><td><b>⊘ Banned Users</b></td><td><b>{banned_users}</b></td></tr>"
        f"<tr><td><b>◆ Total Credits</b></td><td><b>{total_credits}</b></td></tr>"
        "</tbody>"
        "</table>"
        "<details>"
        "<summary>▸ Quick Admin Controls</summary>"
        "<ul>"
        "<li><b>Broadcast:</b> Supports text, photos, videos &amp; files in background.</li>"
        "<li><b>Credits:</b> Add, deduct, or reset any user balance with instant alerts.</li>"
        "<li><b>Moderation:</b> Instantly suspend or restore user access by ID.</li>"
        "</ul>"
        "</details>"
    )
    keyboard = styled_markup([
        [styled_btn("◉ Broadcast Message", callback_data="admin_broadcast", style="primary")],
        [
            styled_btn("◆ Manage Credits", callback_data="admin_credits", style="success"),
            styled_btn("⊘ Ban / Unban", callback_data="admin_ban_menu", style="danger")
        ],
        [styled_btn("‹ Back to Main Menu", callback_data="main_menu", style="primary")]
    ])
    return text, keyboard

def get_welcome_text(user, credits_val, referrals_val):
    # Returns Bot API 10.3 Rich Message HTML for the main user dashboard.
    first_name = esc(getattr(user, "first_name", "") or "Creator")
    status_badge = "⌘ Admin" if str(user.id) == str(ADMIN_ID) else "✓ Active"
    return (
        "<h2>◈ EditMedia Pro Studio</h2>"
        f"<p>Welcome back, <b>{first_name}</b>! Launch the Mini App below to edit photos, build PDFs, and host files on Cloudinary CDN.</p>"
        "<table>"
        "<thead><tr><th>Account</th><th>Details</th></tr></thead>"
        "<tbody>"
        f"<tr><td><b>≡ User ID</b></td><td><code>{user.id}</code></td></tr>"
        f"<tr><td><b>◆ Credits</b></td><td><b>{credits_val}</b></td></tr>"
        f"<tr><td><b>◇ Referrals</b></td><td><b>{referrals_val}</b></td></tr>"
        f"<tr><td><b>✦ Status</b></td><td>{status_badge}</td></tr>"
        "</tbody>"
        "</table>"
        "<details>"
        "<summary>▸ Studio Features &amp; Rewards</summary>"
        "<ul>"
        "<li><b>Mini App Studio:</b> Fast photo editing, PDF maker &amp; Cloudinary CDN inside Telegram.</li>"
        "<li><b>Refer &amp; Earn:</b> Share your invite link to get <b>+5 free credits</b> per friend.</li>"
        "<li><b>Custom Requests:</b> Need credits or a new tool? Tap Send Request anytime.</li>"
        "</ul>"
        "</details>"
    )

# --- START COMMAND ---
@bot.message_handler(commands=['start'])
def start_handler(message):
    user = message.from_user
    if not user:
        return

    # Clear any pending admin/user states and active prompts
    admin_states.pop(user.id, None)
    user_states.pop(user.id, None)
    prompt_messages.pop(user.id, None)
    clear_broadcast_draft(user.id)

    if is_user_banned(user.id):
        banned_html = (
            "<h2>⊘ Access Restricted</h2>"
            "<p>Your account has been suspended from using <b>EditMedia Pro</b>.</p>"
            "<table>"
            "<thead><tr><th>Account</th><th>Status</th></tr></thead>"
            "<tbody>"
            f"<tr><td><b>≡ User ID</b></td><td><code>{user.id}</code></td></tr>"
            "<tr><td><b>⊘ Status</b></td><td><b>Suspended</b></td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("◎ Contact Support", url="https://t.me/DASFAIRSELLER01", style="primary")]
        ])
        send_rich_message(message.chat.id, banned_html, reply_markup=kb)
        return

    user_ref = get_user_ref(user.id)
    user_data = get_user_data(user.id)

    # New user onboarding
    if user_data is None and user_ref:
        referrer_id = None
        cmd_parts = message.text.split() if message.text else []
        if len(cmd_parts) > 1 and cmd_parts[1].isdigit():
            possible_ref = int(cmd_parts[1])
            if possible_ref != user.id:
                referrer_id = possible_ref

        now_str = datetime.utcnow().strftime("%d %b %Y, %I:%M %p UTC")
        user_data = {
            "id": user.id,
            "name": user.first_name + (" " + user.last_name if user.last_name else ""),
            "username": user.username or "",
            "date": now_str,
            "credits": 10,
            "referrals": 0,
            "referred_by": referrer_id,
            "is_banned": False
        }
        user_ref.set(user_data)

        # Process referral reward
        if referrer_id:
            ref_user_ref = get_user_ref(referrer_id)
            ref_data = get_user_data(referrer_id)
            if ref_data and ref_user_ref:
                ref_user_ref.update({
                    "credits": firestore.Increment(5),
                    "referrals": firestore.Increment(1)
                })
                new_ref_bal = int(ref_data.get("credits", 10) or 0) + 5
                bonus_html = (
                    "<h2>✦ Referral Bonus Earned</h2>"
                    "<p>A new user joined <b>EditMedia Pro</b> using your invite link!</p>"
                    "<table>"
                    "<thead><tr><th>Reward</th><th>Details</th></tr></thead>"
                    "<tbody>"
                    "<tr><td><b>⊕ Bonus</b></td><td><b>+5 Credits</b></td></tr>"
                    f"<tr><td><b>◆ New Balance</b></td><td><b>{new_ref_bal} Credits</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                ref_kb = styled_markup([
                    [styled_btn("◈ Open Main Menu", callback_data="main_menu", style="primary")]
                ])
                try:
                    send_rich_message(referrer_id, bonus_html, reply_markup=ref_kb)
                except Exception:
                    pass

        # Send Rich alert to Admin
        if ADMIN_ID != 0:
            profile_link = f"@{esc(user.username)}" if user.username else f"<a href='tg://user?id={user.id}'>Open Profile</a>"
            alert_html = (
                "<h2>✦ New User Joined</h2>"
                "<p>A new member has just registered on <b>EditMedia Pro</b>.</p>"
                "<table>"
                "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                "<tbody>"
                f"<tr><td><b>◇ Name</b></td><td>{esc(user_data['name'])}</td></tr>"
                f"<tr><td><b>» Profile</b></td><td>{profile_link}</td></tr>"
                f"<tr><td><b>≡ User ID</b></td><td><code>{user.id}</code></td></tr>"
                f"<tr><td><b>▸ Joined</b></td><td>{esc(now_str)}</td></tr>"
                "</tbody>"
                "</table>"
            )
            try:
                send_rich_message(ADMIN_ID, alert_html)
            except Exception as e:
                print(f"Failed to notify admin: {e}", flush=True)

    credits_val = user_data.get("credits", 10) if user_data else 10
    referrals_val = user_data.get("referrals", 0) if user_data else 0

    welcome_text = get_welcome_text(user, credits_val, referrals_val)
    keyboard = build_main_keyboard(user)
    send_rich_message(message.chat.id, welcome_text, reply_markup=keyboard)

# --- TEXT / MEDIA INPUT HANDLER (STATE DISPATCHER) ---
@bot.message_handler(func=lambda m: not (getattr(m, 'text', None) and str(m.text).startswith('/start')), content_types=_ANY_CONTENT_TYPES)
def message_dispatcher(message):
    user_id = message.from_user.id

    # 1. USER ONE-TIME REQUEST TO ADMIN (Auto-delete + In-place Rich Edit)
    if user_id in user_states and user_states[user_id] == "awaiting_request":
        user_states.pop(user_id, None)
        if ADMIN_ID != 0:
            sender_name = esc(message.from_user.first_name if message.from_user else "User")
            sender_un = f"@{esc(message.from_user.username)}" if getattr(message.from_user, "username", None) else "None"
            admin_alert_html = (
                "<h2>» New User Request</h2>"
                "<p>A user submitted a new request. Their message is attached below.</p>"
                "<table>"
                "<thead><tr><th>Sender</th><th>Details</th></tr></thead>"
                "<tbody>"
                f"<tr><td><b>◇ Name</b></td><td>{sender_name}</td></tr>"
                f"<tr><td><b>◎ Username</b></td><td>{sender_un}</td></tr>"
                f"<tr><td><b>≡ User ID</b></td><td><code>{user_id}</code></td></tr>"
                "</tbody>"
                "</table>"
            )
            try:
                send_rich_message(ADMIN_ID, admin_alert_html)
                bot.copy_message(chat_id=ADMIN_ID, from_chat_id=user_id, message_id=message.message_id)
            except Exception as e:
                print(f"Failed to forward user request to admin: {e}", flush=True)

        safe_delete_message(message.chat.id, message.message_id)
        sent_html = (
            "<h2>✓ Request Delivered</h2>"
            "<p>Your message has been forwarded directly to the Admin team. We will review it shortly.</p>"
            "<table>"
            "<thead><tr><th>Status</th><th>Value</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>✓ Delivery</b></td><td><b>Sent to Admin</b></td></tr>"
            f"<tr><td><b>≡ Your ID</b></td><td><code>{user_id}</code></td></tr>"
            "</tbody>"
            "</table>"
        )
        back_main_kb = styled_markup([
            [styled_btn("‹ Back to Main Menu", callback_data="main_menu", style="primary")]
        ])
        update_prompt_rich(user_id, message.chat.id, sent_html, reply_markup=back_main_kb)
        return

    back_to_admin_kb = styled_markup([
        [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
    ])

    # 2. ADMIN STATE PROCESSORS (Auto-delete + In-place Rich Edit + Rich User Alerts)
    if str(user_id) == str(ADMIN_ID) and user_id in admin_states:
        state = admin_states.pop(user_id, None)

        # ADMIN BROADCAST
        # ADMIN RICH MESSAGE BROADCAST (PREVIEW + CONFIRM)
        # ADMIN BROADCAST BUTTON BUILDER (STEP 1/2: TITLE)
        if state == "broadcast_btn_title":
            btn_title = (message.text or "").strip()
            safe_delete_message(message.chat.id, message.message_id)
            draft = admin_broadcast_drafts.get(user_id)
            if not draft:
                update_prompt_rich(user_id, message.chat.id, "<h2>✕ Draft Expired</h2><p>Please start a new Rich Broadcast.</p>", reply_markup=back_to_admin_kb)
                return
            if not btn_title:
                render_broadcast_builder(user_id, message.chat.id, notice="✕ Button title cannot be empty.")
                return
            draft["pending_btn"] = {"text": btn_title[:48]}
            admin_states[user_id] = "broadcast_btn_url"
            step2_html = (
                "<h2>⊕ Add Button (Step 2/2)</h2>"
                f"<p>Button Title: <b>{esc(btn_title[:48])}</b></p>"
                "<p>Now send the <b>Button URL</b>. It must start with <code>https://</code>, <code>http://</code>, <code>tg://</code>, or <code>@username</code>.</p>"
                "<table>"
                "<thead><tr><th>Valid Examples</th></tr></thead>"
                "<tbody>"
                "<tr><td><code>https://t.me/YourChannel</code></td></tr>"
                "<tr><td><code>@DASFAIRSELLER01</code></td></tr>"
                "</tbody>"
                "</table>"
            )
            step2_kb = styled_markup([
                [styled_btn("‹ Cancel Button", callback_data="admin_bc_back_builder", style="danger")]
            ])
            update_prompt_rich(user_id, message.chat.id, step2_html, reply_markup=step2_kb, keep_prompt=True)
            return

        # ADMIN BROADCAST BUTTON BUILDER (STEP 2/2: URL -> COLOR PICKER)
        if state == "broadcast_btn_url":
            raw_url = (message.text or "").strip()
            safe_delete_message(message.chat.id, message.message_id)
            draft = admin_broadcast_drafts.get(user_id)
            if not draft or not draft.get("pending_btn", {}).get("text"):
                update_prompt_rich(user_id, message.chat.id, "<h2>✕ Draft Expired</h2><p>Please start a new Rich Broadcast.</p>", reply_markup=back_to_admin_kb)
                return

            norm_url = None
            low_u = raw_url.lower()
            if low_u.startswith(("https://", "http://", "tg://")) and len(raw_url) > 6 and " " not in raw_url:
                norm_url = raw_url
            elif raw_url.startswith("@") and len(raw_url) > 2 and " " not in raw_url:
                norm_url = f"https://t.me/{raw_url[1:]}"

            if not norm_url:
                draft["pending_btn"] = {}
                render_broadcast_builder(
                    user_id,
                    message.chat.id,
                    notice="✕ Invalid URL! Must start with https://, http://, tg:// or @username. Button cancelled."
                )
                return

            draft["pending_btn"]["url"] = norm_url
            b_title = esc(draft["pending_btn"]["text"])
            color_html = (
                "<h2>✦ Choose Button Color</h2>"
                "<p>Pick a color style for your new button:</p>"
                "<table>"
                "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                "<tbody>"
                f"<tr><td><b>▸ Title</b></td><td><b>{b_title}</b></td></tr>"
                f"<tr><td><b>» Link</b></td><td><code>{esc(norm_url)}</code></td></tr>"
                "</tbody>"
                "</table>"
            )
            color_kb = styled_markup([
                [
                    styled_btn("○ Normal (Default)", callback_data="admin_bc_color_default"),
                    styled_btn("◉ Red (Danger)", callback_data="admin_bc_color_danger", style="danger")
                ],
                [
                    styled_btn("◈ Blue (Primary)", callback_data="admin_bc_color_primary", style="primary"),
                    styled_btn("✦ Green (Success)", callback_data="admin_bc_color_success", style="success")
                ],
                [styled_btn("‹ Cancel Button", callback_data="admin_bc_back_builder", style="danger")]
            ])
            update_prompt_rich(user_id, message.chat.id, color_html, reply_markup=color_kb, keep_prompt=True)
            return

        if state == "broadcast_rich":
            raw_json = getattr(message, "json", None) or {}
            is_rich_msg = (
                getattr(message, "content_type", None) == "rich_message"
                or getattr(message, "rich_message", None) is not None
                or "rich_message" in raw_json
            )
            is_forwarded = any(
                raw_json.get(k) is not None
                for k in ("forward_origin", "forward_date", "forward_from", "forward_from_chat", "forward_sender_name")
            ) or any(
                getattr(message, k, None) is not None
                for k in ("forward_origin", "forward_date", "forward_from", "forward_from_chat")
            )
            raw_text = message.text or ""

            if is_rich_msg or is_forwarded or not raw_text.strip():
                clear_broadcast_draft(user_id)
                base_rows = extract_forwarded_url_rows(raw_json)
                post_type = "Bot API 10.3 Rich Message" if is_rich_msg else ("Forwarded Post" if is_forwarded else "Media Post")
                draft = {
                    "mode": "copy",
                    "from_chat_id": message.chat.id,
                    "message_id": message.message_id,
                    "is_rich": is_rich_msg,
                    "post_type": post_type,
                    "custom_rows": base_rows,
                    "pending_btn": {}
                }
                draft["markup"] = compose_broadcast_markup(draft["custom_rows"])
                admin_broadcast_drafts[user_id] = draft
                render_broadcast_builder(user_id, message.chat.id)
                return

            safe_delete_message(message.chat.id, message.message_id)
            rich_html, custom_rows, _ = parse_rich_broadcast_input(raw_text)
            clear_broadcast_draft(user_id)
            draft = {
                "mode": "html",
                "html": rich_html,
                "is_rich": True,
                "post_type": "Rich HTML / Text",
                "custom_rows": list(custom_rows),
                "pending_btn": {}
            }
            draft["markup"] = compose_broadcast_markup(draft["custom_rows"])
            admin_broadcast_drafts[user_id] = draft
            render_broadcast_builder(user_id, message.chat.id)
            return

        if state == "broadcast":
            def _run_broadcast():
                progress_html = (
                    "<h2>◉ Broadcast in Progress</h2>"
                    "<p>Delivering your message to all registered users in the background...</p>"
                    "<table>"
                    "<thead><tr><th>Status</th><th>State</th></tr></thead>"
                    "<tbody>"
                    "<tr><td><b>▸ Engine</b></td><td><b>Running</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                update_prompt_rich(user_id, message.chat.id, progress_html, keep_prompt=True)

                users_ref = db.collection("users").stream() if db else []
                sent_count = 0
                failed_count = 0

                for doc in users_ref:
                    uid = doc.id
                    if not uid.isdigit():
                        continue
                    try:
                        bot.copy_message(chat_id=int(uid), from_chat_id=message.chat.id, message_id=message.message_id)
                        sent_count += 1
                        time.sleep(0.05)
                    except Exception:
                        failed_count += 1

                safe_delete_message(message.chat.id, message.message_id)
                done_html = (
                    "<h2>✓ Broadcast Completed</h2>"
                    "<p>Your broadcast campaign has finished delivering across all users.</p>"
                    "<table>"
                    "<thead><tr><th>Metric</th><th>Count</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>✓ Delivered</b></td><td><b>{sent_count}</b></td></tr>"
                    f"<tr><td><b>✕ Failed / Blocked</b></td><td><b>{failed_count}</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                done_kb = styled_markup([
                    [styled_btn("◉ New Broadcast", callback_data="admin_broadcast", style="success")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, done_html, reply_markup=done_kb, keep_prompt=False)
                return
            threading.Thread(target=_run_broadcast, daemon=True).start()
            return

        # ADMIN BAN USER
        elif state == "ban":
            text_val = message.text.strip() if message.text else ""
            safe_delete_message(message.chat.id, message.message_id)
            if not text_val.isdigit():
                err_html = (
                    "<h2>✕ Invalid User ID</h2>"
                    "<p>Please provide a valid numeric Telegram User ID to suspend.</p>"
                )
                retry_kb = styled_markup([
                    [styled_btn("⊘ Try Again", callback_data="admin_act_ban", style="danger")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, err_html, reply_markup=retry_kb)
                return

            target_id = int(text_val)
            target_ref = get_user_ref(target_id)
            if target_ref and target_ref.get().exists:
                target_ref.update({"is_banned": True})
                ok_html = (
                    "<h2>⊘ User Suspended</h2>"
                    "<p>The account has been banned from accessing the bot and Mini App.</p>"
                    "<table>"
                    "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                    "<tr><td><b>⊘ Status</b></td><td><b>Banned</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                ok_kb = styled_markup([
                    [styled_btn("⊘ Ban Another", callback_data="admin_act_ban", style="danger")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, ok_html, reply_markup=ok_kb)

                user_ban_html = (
                    "<h2>⊘ Account Suspended</h2>"
                    "<p>Your access to <b>EditMedia Pro</b> has been restricted by an administrator.</p>"
                    "<table>"
                    "<thead><tr><th>Account</th><th>Status</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                    "<tr><td><b>⊘ Status</b></td><td><b>Banned</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                ban_kb = styled_markup([
                    [styled_btn("◎ Contact Support", url="https://t.me/DASFAIRSELLER01", style="primary")]
                ])
                try:
                    send_rich_message(target_id, user_ban_html, reply_markup=ban_kb)
                except Exception:
                    pass
            else:
                nf_html = (
                    "<h2>✕ User Not Found</h2>"
                    f"<p>No registered record found for User ID <code>{target_id}</code>.</p>"
                )
                update_prompt_rich(user_id, message.chat.id, nf_html, reply_markup=back_to_admin_kb)
            return

        # ADMIN UNBAN USER
        elif state == "unban":
            text_val = message.text.strip() if message.text else ""
            safe_delete_message(message.chat.id, message.message_id)
            if not text_val.isdigit():
                err_html = (
                    "<h2>✕ Invalid User ID</h2>"
                    "<p>Please provide a valid numeric Telegram User ID to restore.</p>"
                )
                retry_kb = styled_markup([
                    [styled_btn("✓ Try Again", callback_data="admin_act_unban", style="success")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, err_html, reply_markup=retry_kb)
                return

            target_id = int(text_val)
            target_ref = get_user_ref(target_id)
            if target_ref and target_ref.get().exists:
                target_ref.update({"is_banned": False})
                ok_html = (
                    "<h2>✓ User Restored</h2>"
                    "<p>The account has been unbanned and can now use EditMedia Pro again.</p>"
                    "<table>"
                    "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                    "<tr><td><b>✓ Status</b></td><td><b>Active</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                ok_kb = styled_markup([
                    [styled_btn("✓ Unban Another", callback_data="admin_act_unban", style="success")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, ok_html, reply_markup=ok_kb)

                user_unban_html = (
                    "<h2>✓ Account Restored</h2>"
                    "<p>Good news! Your access to <b>EditMedia Pro</b> has been restored.</p>"
                    "<table>"
                    "<thead><tr><th>Account</th><th>Status</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                    "<tr><td><b>✓ Status</b></td><td><b>Active</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                unban_kb = styled_markup([
                    [styled_btn("◈ Open Main Menu", callback_data="main_menu", style="primary")]
                ])
                try:
                    send_rich_message(target_id, user_unban_html, reply_markup=unban_kb)
                except Exception:
                    pass
            else:
                nf_html = (
                    "<h2>✕ User Not Found</h2>"
                    f"<p>No registered record found for User ID <code>{target_id}</code>.</p>"
                )
                update_prompt_rich(user_id, message.chat.id, nf_html, reply_markup=back_to_admin_kb)
            return

        # ADMIN ADD / EDIT CREDITS
        elif state == "credit":
            parts = message.text.split() if message.text else []
            safe_delete_message(message.chat.id, message.message_id)
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                target_id = int(parts[0])
                amount = int(parts[1])
                target_ref = get_user_ref(target_id)
                target_doc = target_ref.get() if target_ref else None

                if target_doc and target_doc.exists:
                    old_credits = int((target_doc.to_dict() or {}).get("credits", 10) or 0)
                    target_ref.update({"credits": amount})
                    diff = amount - old_credits
                    diff_str = f"+{diff}" if diff > 0 else str(diff)

                    admin_ok_html = (
                        "<h2>✓ Credits Updated</h2>"
                        "<p>User credit balance has been updated and an alert was delivered.</p>"
                        "<table>"
                        "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                        "<tbody>"
                        f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                        f"<tr><td><b>◇ Previous</b></td><td>{old_credits}</td></tr>"
                        f"<tr><td><b>✦ Change</b></td><td><b>{diff_str}</b></td></tr>"
                        f"<tr><td><b>◆ New Balance</b></td><td><b>{amount}</b></td></tr>"
                        "</tbody>"
                        "</table>"
                    )
                    admin_ok_kb = styled_markup([
                        [styled_btn("⊕ Edit Another", callback_data="admin_act_credit", style="success")],
                        [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                    ])
                    update_prompt_rich(user_id, message.chat.id, admin_ok_html, reply_markup=admin_ok_kb)

                    if diff > 0:
                        action_label = "✦ Credits Added"
                        summary_line = f"<b>+{diff} credits</b> have been added to your account."
                    elif diff < 0:
                        action_label = "△ Credits Deducted"
                        summary_line = f"<b>{diff} credits</b> have been deducted from your account."
                    else:
                        action_label = "◆ Balance Updated"
                        summary_line = "Your credit balance has been synced by an administrator."

                    user_alert_html = (
                        "<h2>◆ Credit Update Alert</h2>"
                        f"<p>{summary_line}</p>"
                        "<table>"
                        "<thead><tr><th>Detail</th><th>Amount</th></tr></thead>"
                        "<tbody>"
                        f"<tr><td><b>▸ Action</b></td><td>{action_label}</td></tr>"
                        f"<tr><td><b>✦ Change</b></td><td><b>{diff_str}</b></td></tr>"
                        f"<tr><td><b>◆ New Balance</b></td><td><b>{amount} Credits</b></td></tr>"
                        "</tbody>"
                        "</table>"
                        "<details>"
                        "<summary>▸ Need More Credits?</summary>"
                        "<p>Invite friends for +5 free credits each, or send a direct request below.</p>"
                        "</details>"
                    )
                    req_kb = styled_markup([
                        [
                            styled_btn("» Send Request", callback_data="user_request", style="success"),
                            styled_btn("◈ Main Menu", callback_data="main_menu", style="primary")
                        ]
                    ])
                    try:
                        send_rich_message(target_id, user_alert_html, reply_markup=req_kb)
                    except Exception as e:
                        print(f"Could not notify user {target_id}: {e}", flush=True)
                else:
                    nf_html = (
                        "<h2>✕ User Not Found</h2>"
                        f"<p>No registered record found for User ID <code>{target_id}</code>.</p>"
                    )
                    update_prompt_rich(user_id, message.chat.id, nf_html, reply_markup=back_to_admin_kb)
            else:
                bad_html = (
                    "<h2>✕ Invalid Format</h2>"
                    "<p>Provide both <b>User ID</b> and <b>Amount</b> separated by a space.</p>"
                    "<table>"
                    "<thead><tr><th>Format</th><th>Example</th></tr></thead>"
                    "<tbody>"
                    "<tr><td><code>USER_ID AMOUNT</code></td><td><code>123456789 50</code></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                retry_kb = styled_markup([
                    [styled_btn("⊕ Try Again", callback_data="admin_act_credit", style="success")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, bad_html, reply_markup=retry_kb)
            return

        # ADMIN RESET CREDITS
        elif state == "reset":
            text_val = message.text.strip() if message.text else ""
            safe_delete_message(message.chat.id, message.message_id)
            if not text_val.isdigit():
                err_html = (
                    "<h2>✕ Invalid User ID</h2>"
                    "<p>Please send a valid numeric User ID to reset credits.</p>"
                )
                retry_kb = styled_markup([
                    [styled_btn("↺ Try Again", callback_data="admin_act_reset", style="primary")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, err_html, reply_markup=retry_kb)
                return

            target_id = int(text_val)
            target_ref = get_user_ref(target_id)
            target_doc = target_ref.get() if target_ref else None

            if target_doc and target_doc.exists:
                old_credits = int((target_doc.to_dict() or {}).get("credits", 10) or 0)
                new_credits = 10
                target_ref.update({"credits": new_credits})

                admin_reset_html = (
                    "<h2>✓ Credits Reset</h2>"
                    "<p>The user balance has been reset to the default starting amount.</p>"
                    "<table>"
                    "<thead><tr><th>Field</th><th>Value</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>≡ User ID</b></td><td><code>{target_id}</code></td></tr>"
                    f"<tr><td><b>◇ Previous</b></td><td>{old_credits}</td></tr>"
                    f"<tr><td><b>◆ New Balance</b></td><td><b>{new_credits}</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                reset_kb = styled_markup([
                    [styled_btn("↺ Reset Another", callback_data="admin_act_reset", style="success")],
                    [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
                ])
                update_prompt_rich(user_id, message.chat.id, admin_reset_html, reply_markup=reset_kb)

                user_reset_html = (
                    "<h2>↺ Credit Reset Alert</h2>"
                    "<p>Your account balance has been reset to the default credit limit by an administrator.</p>"
                    "<table>"
                    "<thead><tr><th>Detail</th><th>Amount</th></tr></thead>"
                    "<tbody>"
                    f"<tr><td><b>◇ Previous</b></td><td>{old_credits} Credits</td></tr>"
                    f"<tr><td><b>◆ New Balance</b></td><td><b>{new_credits} Credits</b></td></tr>"
                    "</tbody>"
                    "</table>"
                )
                req_kb = styled_markup([
                    [
                        styled_btn("» Send Request", callback_data="user_request", style="success"),
                        styled_btn("◈ Main Menu", callback_data="main_menu", style="primary")
                    ]
                ])
                try:
                    send_rich_message(target_id, user_reset_html, reply_markup=req_kb)
                except Exception as e:
                    print(f"Could not notify user {target_id}: {e}", flush=True)
            else:
                nf_html = (
                    "<h2>✕ User Not Found</h2>"
                    f"<p>No registered record found for User ID <code>{target_id}</code>.</p>"
                )
                update_prompt_rich(user_id, message.chat.id, nf_html, reply_markup=back_to_admin_kb)
            return

# --- CALLBACK QUERY NAVIGATION ---
@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    user = call.from_user
    data = call.data
    chat_id = call.message.chat.id
    message_id = call.message.message_id

    if is_user_banned(user.id):
        safe_answer_callback(call.id, "⛔ You are banned from using this bot.", show_alert=True)
        return

    # USER REQUEST CALLBACK
    if data == "admin_bc_add_btn":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        draft = admin_broadcast_drafts.get(user.id)
        if not draft:
            safe_answer_callback(call.id, "Draft expired. Send your post again.", show_alert=True)
            return
        admin_states[user.id] = "broadcast_btn_title"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        step1_html = (
            "<h2>⊕ Add Button (Step 1/2)</h2>"
            "<p>Send the <b>Button Title</b> you want to display (for example: <code>Join Channel</code> or <code>Open Store</code>).</p>"
        )
        step1_kb = styled_markup([
            [styled_btn("‹ Back to Builder", callback_data="admin_bc_back_builder", style="danger")]
        ])
        safe_edit_message(step1_html, call.message.chat.id, call.message.message_id, reply_markup=step1_kb)
        safe_answer_callback(call.id)
        return

    if data == "admin_bc_back_builder":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states.pop(user.id, None)
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        draft = admin_broadcast_drafts.get(user.id)
        if draft:
            draft["pending_btn"] = {}
            render_broadcast_builder(user.id, call.message.chat.id)
        else:
            safe_answer_callback(call.id, "Draft expired.", show_alert=True)
            return
        safe_answer_callback(call.id)
        return

    if data.startswith("admin_bc_color_"):
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        draft = admin_broadcast_drafts.get(user.id)
        if not draft or not draft.get("pending_btn", {}).get("url"):
            safe_answer_callback(call.id, "Button draft expired.", show_alert=True)
            return
        color_key = data.replace("admin_bc_color_", "", 1)
        style_val = None if color_key == "default" else color_key
        p_btn = draft["pending_btn"]
        new_btn = styled_btn(p_btn["text"], url=p_btn["url"], style=style_val)
        draft.setdefault("custom_rows", []).append([new_btn])
        draft["pending_btn"] = {}
        draft["markup"] = compose_broadcast_markup(draft["custom_rows"])
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        render_broadcast_builder(user.id, call.message.chat.id, notice="✓ Button added successfully!")
        safe_answer_callback(call.id, "Button added!")
        return

    if data == "admin_bc_clear_btns":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        draft = admin_broadcast_drafts.get(user.id)
        if not draft:
            safe_answer_callback(call.id, "Draft expired.", show_alert=True)
            return
        draft["custom_rows"] = []
        draft["markup"] = compose_broadcast_markup([])
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        render_broadcast_builder(user.id, call.message.chat.id, notice="✓ All custom buttons cleared.")
        safe_answer_callback(call.id, "Buttons cleared!")
        return

    if data == "admin_bc_live_preview":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        draft = admin_broadcast_drafts.get(user.id)
        if not draft:
            safe_answer_callback(call.id, "Draft expired.", show_alert=True)
            return
        markup = compose_broadcast_markup(draft.get("custom_rows", []))
        draft["markup"] = markup
        if draft.get("mode") == "copy":
            ok = copy_message_smart(
                chat_id=call.message.chat.id,
                from_chat_id=draft["from_chat_id"],
                message_id=draft["message_id"],
                reply_markup=markup
            )
        else:
            ok = bool(send_rich_message(call.message.chat.id, draft["html"], reply_markup=markup))
        if ok:
            safe_answer_callback(call.id, "Live preview sent below!")
        else:
            safe_answer_callback(call.id, "Could not generate preview.", show_alert=True)
        return

    if data == "admin_broadcast_media":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states[user.id] = "broadcast"
        clear_broadcast_draft(user.id)
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>» Standard / Media Broadcast</h2>"
            "<p>Send or forward any message to deliver it to all users in the background.</p>"
            "<table>"
            "<thead><tr><th>Engine</th><th>Supported Media</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>▸ Copy Engine</b></td><td>Text, Photo, Video, Document, Audio &amp; Sticker</td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("‹ Back to Broadcast Center", callback_data="admin_broadcast", style="primary")],
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)
        return

    if data == "admin_broadcast_rich":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        clear_broadcast_draft(user.id)
        admin_states[user.id] = "broadcast_rich"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>✦ Rich Message Broadcast</h2>"
            "<p><b>Forward any Rich Message</b> from your post-maker bot, OR send text / Rich HTML directly.</p>"
            "<table>"
            "<thead><tr><th>Input Method</th><th>What Happens</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>» Forward Rich Post</b></td><td>Copied 1:1 with tables, headings &amp; media (no forward tag)</td></tr>"
            "<tr><td><b>▸ Text / Rich HTML</b></td><td>Auto-formatted with Live Preview &amp; optional <code>BTN:</code></td></tr>"
            "</tbody>"
            "</table>"
            "<details>"
            "<summary>▸ Manual Button Syntax (Optional)</summary>"
            "<p><code>BTN: Label | https://link | success</code></p>"
            "</details>"
        )
        kb = styled_markup([
            [styled_btn("‹ Back to Broadcast Center", callback_data="admin_broadcast", style="primary")],
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)
        return

    if data == "admin_broadcast_confirm":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        draft = admin_broadcast_drafts.pop(user.id, None)
        if not draft:
            safe_answer_callback(call.id, "Draft expired or already sent.", show_alert=True)
            return
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        safe_answer_callback(call.id, "Starting Rich Broadcast...")

        def _run_rich_broadcast():
            is_copy_mode = draft.get("mode") == "copy"
            mode_label = "Forwarded Rich Post (1:1)" if (is_copy_mode and draft.get("is_rich")) else ("Forwarded Post (1:1)" if is_copy_mode else "Rich Message 10.3")
            progress_html = (
                "<h2>✦ Rich Broadcast Running</h2>"
                "<p>Delivering your post to all registered users in the background...</p>"
                "<table>"
                "<thead><tr><th>Engine</th><th>Status</th></tr></thead>"
                "<tbody>"
                f"<tr><td><b>▸ {mode_label}</b></td><td><b>Delivering</b></td></tr>"
                "</tbody>"
                "</table>"
            )
            update_prompt_rich(user.id, call.message.chat.id, progress_html, keep_prompt=True)

            users_ref = db.collection("users").stream() if db else []
            sent_count = 0
            failed_count = 0
            for doc in users_ref:
                uid = doc.id
                if not uid.isdigit():
                    continue
                try:
                    if is_copy_mode:
                        ok = copy_message_smart(
                            chat_id=int(uid),
                            from_chat_id=draft["from_chat_id"],
                            message_id=draft["message_id"],
                            reply_markup=draft.get("markup")
                        )
                    else:
                        ok = bool(send_rich_message(int(uid), draft["html"], reply_markup=draft.get("markup")))
                    if ok:
                        sent_count += 1
                    else:
                        failed_count += 1
                    time.sleep(0.06)
                except Exception:
                    failed_count += 1

            if is_copy_mode:
                safe_delete_message(draft["from_chat_id"], draft["message_id"])

            done_html = (
                "<h2>✓ Rich Broadcast Completed</h2>"
                "<p>Your post has finished delivering across all registered users.</p>"
                "<table>"
                "<thead><tr><th>Metric</th><th>Count</th></tr></thead>"
                "<tbody>"
                f"<tr><td><b>✓ Delivered</b></td><td><b>{sent_count}</b></td></tr>"
                f"<tr><td><b>✕ Failed / Blocked</b></td><td><b>{failed_count}</b></td></tr>"
                f"<tr><td><b>✦ Format</b></td><td><b>{mode_label}</b></td></tr>"
                "</tbody>"
                "</table>"
            )
            done_kb = styled_markup([
                [styled_btn("✦ New Rich Broadcast", callback_data="admin_broadcast_rich", style="success")],
                [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
            ])
            update_prompt_rich(user.id, call.message.chat.id, done_html, reply_markup=done_kb, keep_prompt=False)

        threading.Thread(target=_run_rich_broadcast, daemon=True).start()
        return

    if data == "delete_msg":
        try:
            if call.message:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            safe_answer_callback(call.id)
        except Exception:
            safe_answer_callback(call.id, "Unable to delete this message.", show_alert=True)
        return

    if data == "user_request":
        user_states[user.id] = "awaiting_request"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>» Send a Request</h2>"
            "<p>Type your message below (request more credits, report a bug, or suggest a feature) and send it here.</p>"
            "<details>"
            "<summary>▸ Supported Formats</summary>"
            "<ul>"
            "<li>Text messages, screenshots, photos, videos &amp; documents.</li>"
            "<li>Your message will auto-clean and update this card upon delivery.</li>"
            "</ul>"
            "</details>"
        )
        kb = styled_markup([
            [styled_btn("✕ Cancel & Back", callback_data="main_menu", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # MAIN MENU
    elif data == "main_menu":
        admin_states.pop(user.id, None)
        user_states.pop(user.id, None)
        prompt_messages.pop(user.id, None)
        clear_broadcast_draft(user.id)
        user_data = get_user_data(user.id)
        credits_val = user_data.get("credits", 10) if user_data else 10
        referrals_val = user_data.get("referrals", 0) if user_data else 0
        text = get_welcome_text(user, credits_val, referrals_val)
        keyboard = build_main_keyboard(user)
        safe_edit_message(text, chat_id=chat_id, message_id=message_id, reply_markup=keyboard)
        safe_answer_callback(call.id)

    # HOW TO USE MENU
    elif data == "how_to_use":
        text = (
            "<h2>❖ How to Use EditMedia Pro</h2>"
            "<p>Everything you need for fast photo editing, PDF tools, and instant image hosting right inside Telegram.</p>"
            "<table>"
            "<thead><tr><th>Feature</th><th>What It Does</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>◈ Image CDN</b></td><td>Upload photos &amp; generate instant shareable links.</td></tr>"
            "<tr><td><b>✦ Smart Editor</b></td><td>Compress, resize &amp; enhance images without losing quality.</td></tr>"
            "<tr><td><b>≡ PDF Builder</b></td><td>Convert multiple images into clean PDFs in seconds.</td></tr>"
            "<tr><td><b>◇ Referrals</b></td><td>Earn <b>+5 free credits</b> for every friend you invite.</td></tr>"
            "</tbody>"
            "</table>"
            "<details>"
            "<summary>▸ Quick Start Guide</summary>"
            "<ul>"
            "<li>Tap <b>Launch EditMedia Studio</b> from the Main Menu.</li>"
            "<li>Select your photo or tool inside the Mini App.</li>"
            "<li>Export, copy the link, or save your edited media instantly.</li>"
            "</ul>"
            "</details>"
        )
        kb = styled_markup([
            [
                styled_btn("✦ Refer & Earn", callback_data="refer_earn", style="success"),
                styled_btn("◎ Support", callback_data="support", style="primary")
            ],
            [styled_btn("‹ Back to Main Menu", callback_data="main_menu", style="primary")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # REFER & EARN MENU
    elif data == "refer_earn":
        user_data = get_user_data(user.id)
        referrals_val = user_data.get("referrals", 0)
        credits_val = user_data.get("credits", 0)
        bot_info = get_bot_info()
        invite_link = f"https://t.me/{bot_info.username}?start={user.id}"
        promo_text = "Check out EditMedia Pro! The best smart image processing Mini App on Telegram. Edit photos, build PDFs & host images instantly!"
        encoded_promo = urllib.parse.quote(promo_text)
        share_url = f"https://t.me/share/url?url={urllib.parse.quote(invite_link)}&text={encoded_promo}"
        text = (
            "<h2>✦ Refer &amp; Earn Free Credits</h2>"
            "<p>Invite your friends using your unique link below and get rewarded automatically when they join!</p>"
            "<table>"
            "<thead><tr><th>Reward Info</th><th>Value</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>⊕ Per Referral</b></td><td><b>+5 Credits</b></td></tr>"
            f"<tr><td><b>◇ Your Referrals</b></td><td><b>{referrals_val}</b></td></tr>"
            f"<tr><td><b>◆ Your Balance</b></td><td><b>{credits_val} Credits</b></td></tr>"
            "</tbody>"
            "</table>"
            f"<p><b>▸ Your Invite Link:</b><br/><code>{esc(invite_link)}</code></p>"
        )
        kb = styled_markup([
            [styled_btn("» Share With Friends", url=share_url, style="success")],
            [styled_btn("❐ Copy Invite Link", copy_text=invite_link, style="primary")],
            [styled_btn("‹ Back to Main Menu", callback_data="main_menu", style="primary")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # SUPPORT MENU
    elif data == "support":
        text = (
            "<h2>◎ Support &amp; Assistance</h2>"
            "<p>Facing any issue or need help with credits? Reach out to our official support channels below.</p>"
            "<table>"
            "<thead><tr><th>Channel</th><th>Contact</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>◈ Admin</b></td><td>@DASFAIRSELLER01</td></tr>"
            "<tr><td><b>⌘ Support Bot</b></td><td>@DASASISSTANT_BOT</td></tr>"
            "<tr><td><b>≡ Your ID</b></td><td><code>" + str(user.id) + "</code></td></tr>"
            "</tbody>"
            "</table>"
            "<details>"
            "<summary>▸ Tip for Faster Help</summary>"
            "<p>Include your User ID and a screenshot of the issue when messaging support.</p>"
            "</details>"
        )
        kb = styled_markup([
            [
                styled_btn("◈ Message Admin", url="https://t.me/DASFAIRSELLER01", style="primary"),
                styled_btn("⌘ Support Bot", url="https://t.me/DASASISSTANT_BOT", style="success")
            ],
            [styled_btn("» Send Request Here", callback_data="user_request", style="success")],
            [styled_btn("‹ Back to Main Menu", callback_data="main_menu", style="primary")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # MAIN ADMIN PANEL
    elif data == "admin_panel":
        if user.id != ADMIN_ID:
            safe_answer_callback(call.id, "⛔ Access Denied. Admin only.", show_alert=True)
            return

        admin_states.pop(ADMIN_ID, None)
        text, keyboard = get_admin_panel_components()
        safe_edit_message(text, chat_id=chat_id, message_id=message_id, reply_markup=keyboard)
        safe_answer_callback(call.id)

    # CANCEL ADMIN ACTION (SMART CANCEL)
    elif data == "admin_cancel":
        if user.id != ADMIN_ID:
            safe_answer_callback(call.id, "⛔ Access Denied.", show_alert=True)
            return

        admin_states.pop(ADMIN_ID, None)
        text, keyboard = get_admin_panel_components()
        safe_edit_message(text, chat_id=chat_id, message_id=message_id, reply_markup=keyboard)
        safe_answer_callback(call.id, "Action cancelled.")

    # ADMIN: BROADCAST INITIATE
    elif data == "admin_broadcast":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states.pop(user.id, None)
        clear_broadcast_draft(user.id)
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>◉ Broadcast Center</h2>"
            "<p>Choose how you want to deliver your announcement to all registered users.</p>"
            "<table>"
            "<thead><tr><th>Mode</th><th>Best For</th></tr></thead>"
            "<tbody>"
            "<tr><td><b>✦ Rich Message</b></td><td>Bot API 10.3 headings, tables, details &amp; styled buttons</td></tr>"
            "<tr><td><b>» Standard / Media</b></td><td>Photos, videos, files, stickers &amp; forwarded posts</td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("✦ Rich Message Broadcast", callback_data="admin_broadcast_rich", style="primary")],
            [styled_btn("» Standard / Media Broadcast", callback_data="admin_broadcast_media", style="success")],
            [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN: MANAGE CREDITS MENU
    elif data == "admin_credits":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        text = (
            "<h2>◆ Manage User Credits</h2>"
            "<p>Select an action below to add, update, or reset credits for any registered user.</p>"
        )
        kb = styled_markup([
            [
                styled_btn("⊕ Add / Edit Credits", callback_data="admin_act_credit", style="success"),
                styled_btn("↺ Reset Credits", callback_data="admin_act_reset", style="primary")
            ],
            [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN ACTION: ADD / EDIT CREDITS PROMPT
    elif data == "admin_act_credit":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states[user.id] = "credit"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>⊕ Add / Edit Credits</h2>"
            "<p>Send the <b>User ID</b> and the new <b>Credit Amount</b> separated by a space.</p>"
            "<table>"
            "<thead><tr><th>Format</th><th>Example</th></tr></thead>"
            "<tbody>"
            "<tr><td><code>USER_ID AMOUNT</code></td><td><code>123456789 50</code></td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN ACTION: RESET CREDITS PROMPT
    elif data == "admin_act_reset":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states[user.id] = "reset"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>↺ Reset User Credits</h2>"
            "<p>Send the <b>User ID</b> whose credits you want to reset back to default (<b>10</b>).</p>"
            "<table>"
            "<thead><tr><th>Format</th><th>Example</th></tr></thead>"
            "<tbody>"
            "<tr><td><code>USER_ID</code></td><td><code>123456789</code></td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN: BAN / UNBAN MENU
    elif data == "admin_ban_menu":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        text = (
            "<h2>⊘ Ban / Unban Users</h2>"
            "<p>Choose whether to suspend or restore a user's access to EditMedia Pro.</p>"
        )
        kb = styled_markup([
            [
                styled_btn("⊘ Ban User", callback_data="admin_act_ban", style="danger"),
                styled_btn("✓ Unban User", callback_data="admin_act_unban", style="success")
            ],
            [styled_btn("‹ Back to Admin Panel", callback_data="admin_panel", style="primary")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN ACTION: BAN PROMPT
    elif data == "admin_act_ban":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states[user.id] = "ban"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>⊘ Ban User</h2>"
            "<p>Send the <b>User ID</b> you want to suspend from using the bot and Mini App.</p>"
            "<table>"
            "<thead><tr><th>Format</th><th>Example</th></tr></thead>"
            "<tbody>"
            "<tr><td><code>USER_ID</code></td><td><code>123456789</code></td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

    # ADMIN ACTION: UNBAN PROMPT
    elif data == "admin_act_unban":
        if str(user.id) != str(ADMIN_ID):
            safe_answer_callback(call.id, "Unauthorized!", show_alert=True)
            return
        admin_states[user.id] = "unban"
        prompt_messages[user.id] = (call.message.chat.id, call.message.message_id)
        text = (
            "<h2>✓ Unban User</h2>"
            "<p>Send the <b>User ID</b> whose access you want to restore.</p>"
            "<table>"
            "<thead><tr><th>Format</th><th>Example</th></tr></thead>"
            "<tbody>"
            "<tr><td><code>USER_ID</code></td><td><code>123456789</code></td></tr>"
            "</tbody>"
            "</table>"
        )
        kb = styled_markup([
            [styled_btn("✕ Cancel", callback_data="admin_cancel", style="danger")]
        ])
        safe_edit_message(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
        safe_answer_callback(call.id)

print("🚀 Starting bot.infinity_polling()...", flush=True)
bot.infinity_polling()
"""

_bot_lock_file = None
_bot_process = None
_bot_log_file = None

def start_bot_once():
    """Ensures only a single bot subprocess runs even with multiple Gunicorn workers."""
    global _bot_lock_file, _bot_process, _bot_log_file
    lock_path = os.path.join(tempfile.gettempdir(), "editmedia_bot.lock")
    try:
        _bot_lock_file = open(lock_path, "w")
        if fcntl is not None:
            fcntl.flock(_bot_lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("ℹ️ Bot already running in another worker. Skipping duplicate launch.", flush=True)
        if _bot_lock_file:
            _bot_lock_file.close()
            _bot_lock_file = None
        return

    with open("bot.py", "w", encoding="utf-8") as f:
        f.write(bot_code)

    _bot_log_file = open("bot_debug.log", "w", encoding="utf-8")
    _bot_process = subprocess.Popen(
        [sys.executable, "bot.py"],
        stdout=_bot_log_file,
        stderr=subprocess.STDOUT
    )

    def _cleanup_bot():
        global _bot_process, _bot_log_file, _bot_lock_file
        if _bot_process and _bot_process.poll() is None:
            _bot_process.terminate()
            try:
                _bot_process.wait(timeout=3)
            except Exception:
                _bot_process.kill()
        if _bot_log_file:
            try:
                _bot_log_file.close()
            except Exception:
                pass
        if _bot_lock_file:
            try:
                if fcntl is not None:
                    fcntl.flock(_bot_lock_file.fileno(), fcntl.LOCK_UN)
                _bot_lock_file.close()
            except Exception:
                pass

    atexit.register(_cleanup_bot)
    print(f"✅ Single bot subprocess launched (PID: {_bot_process.pid})", flush=True)

start_bot_once()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)