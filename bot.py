import os
import json
import logging
import re
import threading
import subprocess
import html
from datetime import datetime
from flask import Flask
from telebot import TeleBot, types
from telebot.apihelper import ApiTelegramException
from telebot.types import MessageEntity

BOT_TOKEN = "9010876911:AAHgqBnfBl-xWg1mlscyMjkRHCysvbskxdo"
ADMIN_IDS = [8498419947, 7110890463]

# 📁 RENDER SAFE PATH
DATA_FILE = os.path.join(os.getcwd(), "data.json")
WELCOME_DIR = os.path.join(os.getcwd(), "welcome_files")
os.makedirs(WELCOME_DIR, exist_ok=True)

# 💎 PREMIUM EMOJIS
# Hardcoded map hata diya. Ab premium emoji data.json ke "premium_emoji_map" me rehte hain
# (admin panel > Learn Emoji se sikhaye jaate hain) aur admin ke bheje exact premium emoji (ID + position) save hote hain.

COLOR_MAP = {"blue": "primary", "green": "success", "red": "danger"}

DEFAULT_CAPTIONS = {
    "video": "✅How to Use ✅\n  Pls Video Ko Pura Dekhna\n        ✅ Setup Video ✅\n\n✅ yeh working hy  ✅",
    "document": "📥 📌 🎥\n\n👆 DOWNLOAD & USE FAST 💸\n\n💎 yeh must hy  💎\n\n🔥 nice work 🔥",
    "photo": "✅✅✅✅✅✅✅✅\n\n✅ DOWNLOAD & USE FAST ✅\n\n✅ yeh must hy  ✅\n\n✅ must   ✅",
    "voice": "✅ Voice Message ✅",
    "audio": "✅ Audio File ✅"
}

logging.basicConfig(format='%(asctime)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

bot = TeleBot(BOT_TOKEN, threaded=True)

DEFAULT_DATA = {
    "welcome_contents": [],
    "users": [],
    "stats": {"approved": 0, "channels": {}},
    "pinned_content": None,
    "join_enabled": True,
    "premium_emoji_map": {}
}

FE0F = "️"


def _norm_emoji(glyph):
    # phone keyboard ka emoji FE0F ke saath ya bina aa sakta hai - dono ko ek hi key banate hain
    return glyph.replace(FE0F, "")


def normalize_emoji_map(raw):
    """{emoji: [id, ...]} ko saaf karta hai (FE0F hatata hai, IDs str banata hai, duplicates hatata hai)."""
    out = {}
    if isinstance(raw, dict):
        for glyph, ids in raw.items():
            key = _norm_emoji(str(glyph))
            if not key:
                continue
            for i in (ids if isinstance(ids, list) else [ids]):
                i = str(i)
                if i not in out.setdefault(key, []):
                    out[key].append(i)
    return out


def load_data():
    try:
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, 'r') as f:
                loaded = json.load(f)
                for key in DEFAULT_DATA:
                    if key not in loaded: 
                        loaded[key] = DEFAULT_DATA[key]
                loaded["premium_emoji_map"] = normalize_emoji_map(loaded.get("premium_emoji_map"))
                return loaded
    except Exception as e: 
        logger.error(f"Load: {e}")
    return DEFAULT_DATA.copy()

def save_data(d):
    def conv(obj):
        if isinstance(obj, MessageEntity): 
            return {"type": obj.type, "offset": obj.offset, "length": obj.length, "custom_emoji_id": obj.custom_emoji_id}
        if isinstance(obj, dict): 
            return {k: conv(v) for k, v in obj.items()}
        if isinstance(obj, list): 
            return [conv(i) for i in obj]
        return obj
    with open(DATA_FILE, 'w') as f: 
        json.dump(conv(d), f, indent=4)

data = load_data()
for key in DEFAULT_DATA:
    if key not in data: 
        data[key] = DEFAULT_DATA[key]
save_data(data)

user_states = {}

def is_admin(uid): 
    return uid in ADMIN_IDS

def _u16(s):
    return len(s.encode("utf-16-le")) // 2


def entities_to_dicts(entities):
    """Telegram ki MessageEntity list -> json me save hone layak dicts (premium emoji ID, bold, link sab exact)."""
    out = []
    for ent in entities or []:
        try:
            d = ent.to_dict()
        except Exception:
            continue
        if d.get("custom_emoji_id") is not None:
            d["custom_emoji_id"] = str(d["custom_emoji_id"])
        out.append(d)
    return out


def to_tg_entities(dicts):
    return [types.MessageEntity.de_json(dict(d)) for d in dicts]


_emoji_cache = {"keys": None, "rx": None}


def _emoji_regex():
    emap = data.get("premium_emoji_map") or {}
    keys = tuple(sorted(k for k, ids in emap.items() if k and ids))
    if _emoji_cache["keys"] != keys:
        rx = None
        if keys:
            alts = "|".join("".join(re.escape(c) + FE0F + "?" for c in k)
                            for k in sorted(keys, key=len, reverse=True))
            # ZWJ / skin-tone se judi badi sequence (jaise 🏳️‍🌈, 👍🏽) ka sirf ek hissa match na ho
            # (FE0F? ke saath: regex backtrack karke FE0F chhod kar tukda match na kar sake)
            rx = re.compile(r"(?<!‍)(?:" + alts + r")(?!️?[‍\U0001F3FB-\U0001F3FF])")
        _emoji_cache["keys"], _emoji_cache["rx"] = keys, rx
    return _emoji_cache["rx"]


def finalize_entities(text, entities=None):
    """Exact entities me wo learned emoji bhi jodta hai jo plain likhe gaye hain.
    Jahan admin ka exact premium emoji pehle se hai wahan learned wala nahi lagta."""
    ents = [dict(e) for e in (entities or [])]
    rx = _emoji_regex() if text else None
    if rx:
        emap = data.get("premium_emoji_map", {})
        taken = [(e["offset"], e["offset"] + e["length"]) for e in ents if e.get("type") == "custom_emoji"]
        pos16 = last = 0
        for m in rx.finditer(text):
            pos16 += _u16(text[last:m.start()])
            last = m.start()
            length = _u16(m.group(0))
            if any(pos16 < te and ts < pos16 + length for ts, te in taken):
                continue
            ids = emap.get(_norm_emoji(m.group(0)))
            if ids:
                ents.append({"type": "custom_emoji", "offset": pos16, "length": length,
                             "custom_emoji_id": str(ids[0])})
    ents.sort(key=lambda e: (e["offset"], -e["length"]))
    return ents


def apply_edits(text, entities, edits):
    """edits = [(start, end, new_text)] (python string index, overlap nahi). Text badalta hai aur
    saari entities ke UTF-16 offset/length sahi shift karta hai. (new_text, entities, remap) lautata hai."""
    edits = sorted(edits, key=lambda e: (e[0], e[1]))
    out, last, spans = [], 0, []
    for st, en, new in edits:
        out.append(text[last:st])
        out.append(new)
        last = en
        spans.append((_u16(text[:st]), _u16(text[:en]), _u16(new)))
    out.append(text[last:])

    def remap(p, is_end):
        delta = 0
        for rs, re_, nl in spans:
            if rs == re_:                      # sirf insert
                if p > rs or (p == rs and not is_end):
                    delta += nl
            elif p >= re_:
                delta += nl - (re_ - rs)
            elif p > rs:                       # replace hue hisse ke andar
                return rs + delta + (nl if is_end else 0)
        return p + delta

    new_ents = []
    for ent in entities:
        a, b = ent["offset"], ent["offset"] + ent["length"]
        na, nb = remap(a, False), remap(b, True)
        if nb > na:
            d = dict(ent)
            d["offset"], d["length"] = na, nb - na
            new_ents.append(d)
    return "".join(out), new_ents, remap


def render_text(text, entities, user_name, channel_name, header=""):
    """{name}, {channel} bharta hai, "text" ko blockquote banata hai (quote ke " hat jaate hain),
    header jodta hai - aur premium emoji/bold/link ki entities ko saath saath sahi shift karta hai."""
    text = text or ""
    name = user_name or "User"
    chan = channel_name or "Channel"
    edits, quotes = [], []
    if header:
        edits.append((0, 0, header))
    for m in re.finditer(r"\{name\}|\{channel\}", text):
        edits.append((m.start(), m.end(), name if m.group(0) == "{name}" else chan))
    for m in re.finditer(r'"([^"]+)"', text):
        edits.append((m.start(), m.start() + 1, ""))
        edits.append((m.end() - 1, m.end(), ""))
        quotes.append((m.start() + 1, m.end() - 1))
    new_text, ents, remap = apply_edits(text, [dict(e) for e in (entities or [])], edits)
    for qs, qe in quotes:
        a, b = remap(_u16(text[:qs]), False), remap(_u16(text[:qe]), True)
        if b > a:
            ents.append({"type": "blockquote", "offset": a, "length": b - a})
    return new_text, ents


def extract_button_icon(text):
    """Button text me learned premium emoji ho to use button ka icon bana deta hai."""
    rx = _emoji_regex()
    if rx:
        m = rx.search(text)
        if m:
            ids = data.get("premium_emoji_map", {}).get(_norm_emoji(m.group(0)))
            clean = (text[:m.start()] + text[m.end():]).strip()
            if ids and clean:
                return clean, str(ids[0])
    return text, None


def button_label_and_icon(message, li, label_raw):
    """Button line ka label + icon. Line me admin ne premium emoji seedha bheja ho to uski exact ID,
    warna learned map se. li = message ki line number (0 = content number wali line)."""
    raw = message.text or ""
    lead16 = _u16(raw[:len(raw) - len(raw.lstrip())])
    stripped_lines = raw.strip().split('\n')
    ls = sum(_u16(l) + 1 for l in stripped_lines[:li])
    label_end = ls + _u16(label_raw)
    for ent in message.entities or []:
        if ent.type != "custom_emoji":
            continue
        st = ent.offset - lead16
        if ls <= st and st + ent.length <= label_end:
            b = label_raw.encode("utf-16-le")
            rel = (st - ls) * 2
            clean = (b[:rel] + b[rel + ent.length * 2:]).decode("utf-16-le", "ignore").strip()
            if clean:
                return clean, str(ent.custom_emoji_id)
            break  # label sirf emoji tha
    return extract_button_icon(label_raw.strip())


def capture_caption(message, cap):
    """Admin ne caption likha hai to uski exact entities save hoti hain; default caption par khaali (learned map send ke waqt lagta hai)."""
    if message.caption:
        return message.caption, entities_to_dicts(message.caption_entities)
    return cap, []

def colored_btn(text, url=None, callback=None, color="primary", icon_emoji_id=None):
    if url:
        return types.InlineKeyboardButton(text, url=url, style=color, icon_custom_emoji_id=icon_emoji_id)
    return types.InlineKeyboardButton(text, callback_data=callback, style=color, icon_custom_emoji_id=icon_emoji_id)

def build_keyboard_with_rows(buttons_list, icons=True):
    mrk = types.InlineKeyboardMarkup(row_width=2)
    buttons_by_row = {}
    for b in buttons_list:
        row = b.get("row", 0)
        if row not in buttons_by_row:
            buttons_by_row[row] = []
        icon_id = b.get("icon_emoji_id", None) if icons else None
        buttons_by_row[row].append(colored_btn(b['text'], url=b["url"], color=b.get("color", "primary"), icon_emoji_id=icon_id))
    for row_num in sorted(buttons_by_row.keys()):
        row_buttons = buttons_by_row[row_num]
        if len(row_buttons) == 1:
            mrk.add(row_buttons[0])
        else:
            mrk.add(*row_buttons)
    return mrk

def _strip_tags(text):
    return html.unescape(re.sub(r'<[^>]+>', '', text or ""))


def send(chat_id, text, reply_markup=None, **kwargs):
    """ADMIN / system messages: HTML mode, normal emoji. (Premium emoji sirf users ko jaane wale content me lagte hain.)"""
    try:
        return bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=reply_markup, **kwargs)
    except ApiTelegramException as e:
        if "can't parse entities" not in str(e):
            raise
        logger.warning(f"HTML parse fail, plain text bhej raha hoon: {e}")
        return bot.send_message(chat_id, _strip_tags(text), reply_markup=reply_markup, **kwargs)


def send_html(chat_id, text, reply_markup=None):
    return send(chat_id, text, reply_markup=reply_markup, disable_web_page_preview=True)


def _with_fallback(call, ents, buttons):
    """call(entities, icons). Premium emoji / button icon ki wajah se 400 aaye (jaise owner ka Premium khatam)
    to wahi message plain emoji ke saath dobara bhejta hai, taaki user ko message mile hi."""
    try:
        return call(ents, True)
    except ApiTelegramException as e:
        has_premium = (any(x.get("type") == "custom_emoji" for x in ents)
                       or any(b.get("icon_emoji_id") for b in (buttons or [])))
        if e.error_code != 400 or not has_premium:
            raise
        logger.warning(f"Premium emoji ke saath send fail ({e}) - plain emoji se dobara bhej raha hoon")
        return call([x for x in ents if x.get("type") != "custom_emoji"], False)


def send_premium(chat_id, text, entities=None, buttons=None):
    """USER-FACING text: exact entities + learned premium emoji, parse_mode nahi (isliye <, & safe)."""
    ents = finalize_entities(text, entities)

    def call(ents_, icons):
        kw = {"disable_web_page_preview": True}
        if ents_:
            kw["entities"] = to_tg_entities(ents_)
        if buttons:
            kw["reply_markup"] = build_keyboard_with_rows(buttons, icons=icons)
        return bot.send_message(chat_id, text, **kw)

    return _with_fallback(call, ents, buttons)


def send_media_with_caption(func, chat_id, file_id, caption="", entities=None, buttons=None, **kwargs):
    if 'filename' in kwargs:
        kwargs['visible_file_name'] = kwargs.pop('filename')
    ents = finalize_entities(caption, entities) if caption else []

    def call(ents_, icons):
        if hasattr(file_id, "seek"):
            file_id.seek(0)
        kw = dict(kwargs)
        if caption:
            kw["caption"] = caption
            if ents_:
                kw["caption_entities"] = to_tg_entities(ents_)
        if buttons:
            kw["reply_markup"] = build_keyboard_with_rows(buttons, icons=icons)
        return func(chat_id, file_id, **kw)

    return _with_fallback(call, ents, buttons)


def send_text_item(chat_id, item, user_name="User", channel_name="Channel", header=""):
    txt, ents = render_text(item.get("content", ""), item.get("entities"), user_name, channel_name, header)
    send_premium(chat_id, txt, ents, buttons=item.get("buttons"))


def send_media_item(chat_id, item, user_name="User", channel_name="Channel"):
    """False = purane local-file item ki file nahi mili."""
    cap, cap_ents = render_text(item.get("caption", ""), item.get("caption_entities"), user_name, channel_name)
    buttons = item.get("buttons") or None
    if item.get("is_file_id", False):
        file_source, opened = item.get("content"), False
    else:
        file_path = item.get("content", "")
        if not os.path.exists(file_path):
            return False
        file_source, opened = open(file_path, 'rb'), True
    try:
        if item["type"] == "video":
            send_media_with_caption(bot.send_video, chat_id, file_source, cap, cap_ents, buttons, supports_streaming=True)
        elif item["type"] == "photo":
            send_media_with_caption(bot.send_photo, chat_id, file_source, cap, cap_ents, buttons)
        elif item["type"] == "document":
            send_media_with_caption(bot.send_document, chat_id, file_source, cap, cap_ents, buttons, visible_file_name=item.get("filename", "file"))
        elif item["type"] == "voice":
            send_media_with_caption(bot.send_voice, chat_id, file_source, cap, cap_ents)
        elif item["type"] == "audio":
            send_media_with_caption(bot.send_audio, chat_id, file_source, cap, cap_ents)
    finally:
        if opened:
            file_source.close()
    return True


def send_pinned_content(chat_id, user_name="User", channel_name="Channel"):
    pinned_idx = data.get("pinned_content")
    if pinned_idx is not None:
        contents = data.get("welcome_contents", [])
        if 0 <= pinned_idx < len(contents):
            item = contents[pinned_idx]
            try:
                if item["type"] == "text":
                    send_text_item(chat_id, item, user_name, channel_name, header="📌 PINNED\n━━━━━━━━━━━━━\n")
                    return True
                elif item["type"] in ["video", "photo", "document", "voice", "audio"]:
                    return send_media_item(chat_id, item, user_name, channel_name)
            except Exception as e:
                logger.error(f"Pin: {e}")
    return False


def send_welcome_contents(chat_id, user_name="User", channel_name="Channel"):
    pin_sent = send_pinned_content(chat_id, user_name, channel_name)
    contents = data.get("welcome_contents", [])
    sent = False
    if contents:
        for item in contents:
            try:
                if item["type"] == "text":
                    if not pin_sent:
                        send_text_item(chat_id, item, user_name, channel_name)
                    sent = True
                elif item["type"] in ["video", "photo", "document", "voice", "audio"]:
                    if send_media_item(chat_id, item, user_name, channel_name):
                        sent = True
            except Exception as e:
                logger.error(f"Welcome: {e}")
    return sent or pin_sent

# 🌐 JOIN HANDLER (FIXED)
@bot.chat_join_request_handler()
def handle_join(update: types.ChatJoinRequest):
    user = update.from_user
    chat = update.chat
    uid, name, chat_id, channel = user.id, user.first_name, chat.id, chat.title
    ckey = str(chat_id)
    
    if "channels" not in data["stats"]: 
        data["stats"]["channels"] = {}
    if ckey not in data["stats"]["channels"]: 
        data["stats"]["channels"][ckey] = {"name": channel, "approved": 0}
    
    try:
        if data.get("join_enabled", True):
            bot.approve_chat_join_request(chat_id, uid)
            data["stats"]["approved"] += 1
            data["stats"]["channels"][ckey]["approved"] += 1
        
        if uid not in data["users"]: 
            data["users"].append(uid)
        save_data(data)
        
        send_premium(uid, f"HELLO {name} 🌹")
        
        sent = send_welcome_contents(uid, name, channel)
        if not sent: 
            send(uid, f"")
    except Exception as e:
        logger.error(f"Join: {e}")

# ⚙️ COMMANDS
@bot.message_handler(commands=['start'])
def start(message: types.Message):
    user = message.from_user
    if user.id not in data["users"]: 
        data["users"].append(user.id)
        save_data(data)
    
    if is_admin(user.id):
        join_status = "🟢 ON" if data.get("join_enabled", True) else "🔴 OFF"
        text = f"""╔══════════════════════╗\n║  🏆 <b>ALL-IN-ONE BOT</b>  ║\n╚══════════════════════╝\n👑 <b>Admin:</b> {user.first_name}\n📋 /welcome | /stats | /pin | /help\n\n📥 <b>Join Accept:</b> {join_status}\n\n<i>💡 Admin = Normal | Forward = Forward Tag</i>\n<i>💎 Learned Premium Emojis: {len(data.get('premium_emoji_map', {}))}</i>"""
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            colored_btn("START ✅", callback="join_on", color="success"),
            colored_btn("OFF 🔴", callback="join_off", color="danger")
        )
        markup.add(colored_btn("Welcome", callback="welcome_menu", color="primary"), colored_btn("Stats", callback="stats", color="success"))
        markup.add(colored_btn("Learn Emoji", callback="learn_emoji", color="primary"), colored_btn("Clear Emojis", callback="clear_emoji", color="danger"))
        send_html(message.chat.id, text, reply_markup=markup)
    else:
        send_premium(message.chat.id, f"HELLO {user.first_name} 🌹")
        
        sent = send_welcome_contents(message.chat.id, user.first_name, "Channel")
        if not sent: 
            send(message.chat.id, "")

@bot.message_handler(commands=['pin'])
def pin_cmd(message: types.Message):
    if not is_admin(message.from_user.id): 
        send(message.chat.id, "❌ Admin only!")
        return
    contents = data.get("welcome_contents", [])
    if not contents: 
        send(message.chat.id, "⚠️ Pehle /welcome से content add karo!")
        return
    t = "📌 <b>PIN CONTENT</b>\n\n"
    for i, item in enumerate(contents, 1):
        prev = item.get("content", item.get("filename", ""))[:30] if item["type"] == "text" else item.get("filename", item["type"].upper())
        t += f"  {i}. {'📝' if item['type']=='text' else '📁'} {prev}\n"
    t += "\n✏️ Number (0=unpin):"
    user_states[message.from_user.id] = "pin_select"
    send_html(message.chat.id, t)

@bot.message_handler(commands=['unpin'])
def unpin_cmd(message: types.Message):
    if not is_admin(message.from_user.id): 
        send(message.chat.id, "❌ Admin only!")
        return
    data["pinned_content"] = None
    save_data(data)
    send(message.chat.id, "✅ Pin removed!")

@bot.message_handler(commands=['welcome'])
def welcome_cmd(message: types.Message):
    if not is_admin(message.from_user.id): 
        send(message.chat.id, "❌ Admin only!")
        return
    contents = data.get("welcome_contents", [])
    pinned = data.get("pinned_content")
    text = f"🎨 <b>WELCOME BUILDER</b>\n\n📝 Contents: {len(contents)}\n"
    if pinned is not None: 
        text += f"📌 <b>PINNED:</b> #{pinned+1}\n"
    text += "\n"
    if contents:
        text += "<b>Current:</b>\n"
        for i, item in enumerate(contents, 1):
            t = item["type"]
            prev = item["content"][:30] if t == "text" else item.get("filename", t.upper())
            text += f"  {i}. {'📝' if t=='text' else '📁'} {prev} [{len(item.get('buttons',[]))}🔘] {'📌' if pinned==i-1 else ''}\n"
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(colored_btn("Add Text", callback="add_text", color="primary"), colored_btn("Add File", callback="add_file", color="success"))
    markup.add(colored_btn("Add Button", callback="btn_add", color="danger"), colored_btn("Pin Content", callback="pin_menu", color="primary"))
    markup.add(colored_btn("Edit", callback="edit_menu", color="danger"), colored_btn("Delete", callback="delete_menu", color="danger"))
    markup.add(colored_btn("Preview", callback="preview", color="success"), colored_btn("Clear All", callback="clear", color="danger"))
    send_html(message.chat.id, text, reply_markup=markup)

@bot.message_handler(commands=['stats'])
def stats_cmd(message: types.Message):
    ch = data.get("stats", {}).get("channels", {})
    pinned = data.get("pinned_content")
    join_status = "🟢 ON" if data.get("join_enabled", True) else "🔴 OFF"
    text = f"📊 <b>STATS</b>\n\n✅ Approved: {data['stats']['approved']}\n📢 Channels: {len(ch)}\n📝 Contents: {len(data.get('welcome_contents',[]))}\n👥 Users: {len(data.get('users',[]))}\n💎 Emojis: {len(data.get('premium_emoji_map', {}))}\n📥 Join: {join_status}"
    if pinned is not None: 
        text += f"\n📌 Pinned: #{pinned+1}"
    send_html(message.chat.id, text)

@bot.message_handler(commands=['help'])
def help_cmd(message: types.Message):
    text = "📋 <b>COMMANDS ✅</b>\n\n/welcome | /stats | /pin | /unpin | /help\n\n📥 <b>START/OFF Buttons</b> se join on/off karo!\n🧠 <b>Learn Emoji</b> button se premium emoji sikhao\n\n💡 <b>Button Format:</b>\n<code>Text ✅ | URL/color/row:1</code>"
    send_html(message.chat.id, text)

# 🎛️ CALLBACKS
@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call: types.CallbackQuery):
    uid = call.from_user.id
    if not is_admin(uid): 
        bot.answer_callback_query(call.id, "❌ Admin only!", show_alert=True)
        return
    cmd = call.data
    contents = data.get("welcome_contents", [])
    bot.answer_callback_query(call.id)
    
    if cmd == "join_on":
        data["join_enabled"] = True
        save_data(data)
        send(call.message.chat.id, "🟢 <b>Join Accept ON!</b>")
        return
    elif cmd == "join_off":
        data["join_enabled"] = False
        save_data(data)
        send(call.message.chat.id, "🔴 <b>Join Accept OFF!</b>")
        return
    
    if cmd == "welcome_menu": 
        welcome_cmd(call.message)
    elif cmd == "stats": 
        stats_cmd(call.message)
    elif cmd == "pin_menu":
        if not contents: 
            send(call.message.chat.id, "⚠️ Pehle content add!")
            return
        t = "📌 <b>PIN CONTENT</b>\n\n"
        for i, item in enumerate(contents, 1):
            prev = item.get("content", item.get("filename", ""))[:30] if item["type"] == "text" else item.get("filename", item["type"].upper())
            t += f"{i}. {'📝' if item['type']=='text' else '📁'} {prev}\n"
        t += "\nNumber (0=unpin):"
        user_states[uid] = "pin_select"
        send_html(call.message.chat.id, t)
    elif cmd == "add_text": 
        user_states[uid] = "adding_text"
        send_html(call.message.chat.id, "📝 Welcome text ✅\n\nUse {name} | {channel} | \"text\" for quotes\n\n/cancel")
    elif cmd == "add_file": 
        user_states[uid] = "adding_file"
        send_html(call.message.chat.id, "📁 File bhejo 📁\n\nCaption me premium emoji seedha daalo (exact save honge). Plain emoji tabhi premium banenge jab 🧠 Learn Emoji se sikhaye ho.\n\n/cancel")
    elif cmd == "btn_add":
        if not contents: 
            send(call.message.chat.id, "⚠️ Pehle text add!")
            return
        user_states[uid] = "adding_button"
        t = "🔘 <b>ADD BUTTONS</b>\n\nKis content ke niche?\n\n"
        for i, item in enumerate(contents, 1):
            prev = item.get("content", item.get("filename", ""))[:30] if item["type"] == "text" else item.get("filename", item["type"].upper())
            t += f"<b>Content {i}:</b> {'📝' if item['type']=='text' else '📁'} {prev}\n"
        t += "\n<b>Format:</b>\n<code>Content Number\nButton1 ✅ | URL/blue/row:1\nButton2 🚀 | URL/green/row:1</code>\n\n/cancel"
        send_html(call.message.chat.id, t)
    elif cmd == "edit_menu":
        if not contents: 
            send(call.message.chat.id, "⚠️ No content!")
            return
        t = "✏️ <b>SELECT ✅</b>\n\n"
        for i, item in enumerate(contents, 1): 
            t += f"{i}. {'📝' if item['type']=='text' else '📁'} {item.get('content',item.get('filename',''))[:30]}\n"
        t += "\nNumber:"
        user_states[uid] = "edit_select"
        send_html(call.message.chat.id, t)
    elif cmd == "delete_menu":
        if not contents: 
            send(call.message.chat.id, "⚠️ No content!")
            return
        t = "🗑️ <b>SELECT</b>\n\n"
        for i, item in enumerate(contents, 1): 
            t += f"{i}. {'📝' if item['type']=='text' else '📁'} {item.get('content',item.get('filename',''))[:30]}\n"
        t += "\nNumber (0=cancel):"
        user_states[uid] = "delete_select"
        send_html(call.message.chat.id, t)
    elif cmd == "preview":
        if not contents: 
            send(call.message.chat.id, "👁️ <b>PREVIEW</b>\n\n")
            return
        t = "👁️ <b>PREVIEW</b>\n\n"
        for i, item in enumerate(contents, 1): 
            t += f"{i}. {'📝' if item['type']=='text' else '📁'} {item.get('content',item.get('filename',''))[:50]}\n"
        send_html(call.message.chat.id, t)
    elif cmd == "clear": 
        data["welcome_contents"] = []
        data["pinned_content"] = None
        save_data(data)
        send(call.message.chat.id, "✅ Cleared!")
    elif cmd == "learn_emoji":
        user_states[uid] = "learn_emoji"
        send_html(call.message.chat.id, "🧠 <b>LEARN EMOJI</b>\n\nPremium emoji wala message bhejo (text ya caption). Bot unki ID yaad rakh lega.\nPlain emoji likhne par wahi premium ban jayega.\n\n/cancel")
    elif cmd == "clear_emoji":
        data["premium_emoji_map"] = {}
        save_data(data)
        send(call.message.chat.id, "✅ Saare learned emojis clear ho gaye!")

# 📥 FILE UPLOAD (BYPASSING 20MB LIMIT USING FILE_ID)
@bot.message_handler(content_types=['video', 'photo', 'document', 'voice', 'audio'], func=lambda m: is_admin(m.from_user.id) and user_states.get(m.from_user.id) == "adding_file")
def handle_file_upload(message: types.Message):
    uid = message.from_user.id
    saved = False
    new_item = {"type": "", "content": "", "buttons": []}
    admin_caption = message.caption
    
    try:
        if message.video:
            cap = admin_caption if admin_caption else DEFAULT_CAPTIONS["video"]
            clean_cap, cap_entities = capture_caption(message, cap)
            new_item = {"type": "video", "content": message.video.file_id, "is_file_id": True, "caption": clean_cap, "caption_entities": cap_entities, "buttons": []}
            saved = True
        elif message.photo:
            cap = admin_caption if admin_caption else DEFAULT_CAPTIONS["photo"]
            clean_cap, cap_entities = capture_caption(message, cap)
            new_item = {"type": "photo", "content": message.photo[-1].file_id, "is_file_id": True, "caption": clean_cap, "caption_entities": cap_entities, "buttons": []}
            saved = True
        elif message.document:
            cap = admin_caption if admin_caption else DEFAULT_CAPTIONS["document"]
            clean_cap, cap_entities = capture_caption(message, cap)
            new_item = {"type": "document", "content": message.document.file_id, "is_file_id": True, "filename": message.document.file_name or "file", "caption": clean_cap, "caption_entities": cap_entities, "buttons": []}
            saved = True
        elif message.voice:
            cap = admin_caption if admin_caption else DEFAULT_CAPTIONS["voice"]
            clean_cap, cap_entities = capture_caption(message, cap)
            new_item = {"type": "voice", "content": message.voice.file_id, "is_file_id": True, "caption": clean_cap, "caption_entities": cap_entities, "buttons": []}
            saved = True
        elif message.audio:
            cap = admin_caption if admin_caption else DEFAULT_CAPTIONS["audio"]
            clean_cap, cap_entities = capture_caption(message, cap)
            new_item = {"type": "audio", "content": message.audio.file_id, "is_file_id": True, "caption": clean_cap, "caption_entities": cap_entities, "buttons": []}
            saved = True
    except Exception as e: 
        logger.error(f"File: {e}")
        
    if saved: 
        data["welcome_contents"].append(new_item)
        save_data(data)
        user_states.pop(uid, None)
        send(message.chat.id, "✅ File saved instantly via file_id (No size limit)! /welcome")
    else: 
        user_states.pop(uid, None)
        send(message.chat.id, "❌ Failed!")

# 🧠 LEARN EMOJI
def learn_emojis_from(text, entities):
    learned = new = 0
    raw = (text or "").encode("utf-16-le")
    emap = data.setdefault("premium_emoji_map", {})
    for ent in entities or []:
        if ent.type != "custom_emoji" or not ent.custom_emoji_id:
            continue
        glyph = raw[ent.offset * 2:(ent.offset + ent.length) * 2].decode("utf-16-le", errors="ignore")
        key = _norm_emoji(glyph)
        if not key:
            continue
        ids = emap.setdefault(key, [])
        cid = str(ent.custom_emoji_id)
        if cid not in ids:
            ids.append(cid)
            new += 1
        learned += 1
    return learned, new


@bot.message_handler(content_types=['text', 'photo', 'video', 'document', 'voice', 'audio', 'sticker', 'animation'],
                     func=lambda m: is_admin(m.from_user.id) and user_states.get(m.from_user.id) == "learn_emoji")
def handle_learn_emoji(message: types.Message):
    uid = message.from_user.id
    if message.text and message.text.strip() == "/cancel":
        user_states.pop(uid, None)
        send(message.chat.id, "❌ Cancelled\n/start")
        return
    text = message.text if message.text else (message.caption or "")
    ents = message.entities if message.text else message.caption_entities
    learned, new = learn_emojis_from(text, ents)
    if learned:
        save_data(data)
        send(message.chat.id, f"✅ {learned} emoji mile ({new} naye). Total learned: {len(data['premium_emoji_map'])}\n\nAur bhejo ya /cancel")
    else:
        send(message.chat.id, "❌ Koi premium emoji nahi mila. Premium emoji wala message bhejo.\n\n/cancel")


# 🔄 STATES HANDLER
@bot.message_handler(func=lambda m: is_admin(m.from_user.id) and user_states.get(m.from_user.id) in ["adding_text", "adding_button", "edit_select", "delete_select", "pin_select"])
def handle_states(message: types.Message):
    uid = message.from_user.id
    state = user_states.get(uid, "")
    if message.text == '/cancel': 
        user_states.pop(uid, None)
        send(message.chat.id, "❌ Cancelled\n/welcome")
        return
    
    if state == "pin_select":
        try:
            idx = int(message.text.strip()) - 1
            contents = data.get("welcome_contents", [])
            if idx == -1: 
                data["pinned_content"] = None
                save_data(data)
                send(message.chat.id, "✅ Pin removed!")
            elif 0 <= idx < len(contents):
                data["pinned_content"] = idx
                save_data(data)
                prev = contents[idx].get("content", contents[idx].get("filename", ""))[:30]
                send(message.chat.id, f"📌 <b>PINNED!</b>\n\n#{idx+1}: {prev}...")
            else: 
                send(message.chat.id, "❌ Invalid!")
        except: 
            send(message.chat.id, "❌ Number!")
        user_states.pop(uid, None)
    elif state == "adding_text":
        data["welcome_contents"].append({"type": "text", "content": message.text, "entities": entities_to_dicts(message.entities), "buttons": []})
        save_data(data)
        user_states.pop(uid, None)
        send(message.chat.id, "✅ Text added! /welcome")
    elif state == "adding_button":
        lines = message.text.strip().split('\n')
        try: 
            content_idx = int(lines[0].strip()) - 1
        except: 
            send(message.chat.id, "❌ Pehli line: Content Number!\n\n/cancel")
            return
        contents = data.get("welcome_contents", [])
        if content_idx < 0 or content_idx >= len(contents): 
            send(message.chat.id, "❌ Invalid Content Number!\n\n/cancel")
            return
        added = 0
        for li, line in enumerate(lines[1:], 1):
            if '|' in line:
                parts = line.split('|', 1)
                rest = parts[1].strip()
                btn_text = parts[0].strip()
                btn_row = 0
                if '/row:' in rest:
                    up = rest.split('/row:')
                    rest = up[0].strip()
                    try: 
                        btn_row = int(up[1].strip())
                    except: 
                        pass
                if '/style:' in rest:
                    up = rest.split('/style:')
                    btn_url = up[0].strip()
                    c = up[1].strip().lower() if len(up) > 1 else "blue"
                else: 
                    btn_url = rest
                    c = "blue"
                btn_color = COLOR_MAP.get(c, "primary")
                if "buttons" not in contents[content_idx]: 
                    contents[content_idx]["buttons"] = []
                clean_btn_text, icon_emoji_id = button_label_and_icon(message, li, parts[0])
                contents[content_idx]["buttons"].append({
                    "text": clean_btn_text,
                    "url": btn_url,
                    "color": btn_color,
                    "icon_emoji_id": icon_emoji_id,
                    "row": btn_row
                })
                added += 1
        if added > 0: 
            save_data(data)
            send(message.chat.id, f"✅ {added} buttons added to Content {content_idx+1}!\n/welcome")
        else: 
            send(message.chat.id, "❌ Koi button add nahi hua!\n\n/cancel")
        user_states.pop(uid, None)
    elif state == "edit_select":
        contents = data.get("welcome_contents", [])
        try:
            idx = int(message.text.strip()) - 1
            if 0 <= idx < len(contents): 
                user_states[uid] = f"edit_save_{idx}"
                send(message.chat.id, f"✏️ Edit #{idx+1}:\n/cancel")
            else: 
                user_states.pop(uid, None)
                send(message.chat.id, "❌ Invalid!")
        except: 
            user_states.pop(uid, None)
    elif state.startswith("edit_save_"):
        idx = int(state.split("_")[-1])
        contents = data.get("welcome_contents", [])
        if 0 <= idx < len(contents) and message.text:
            old = contents[idx]
            if not old.get("is_file_id", False) and old["type"] != "text" and os.path.exists(old.get("content", "")): 
                try:
                    os.remove(old["content"])
                except:
                    pass
            contents[idx] = {"type": "text", "content": message.text, "buttons": old.get("buttons", [])}
            save_data(data)
        user_states.pop(uid, None)
        send(message.chat.id, "✅ Updated! /welcome")
    elif state == "delete_select":
        contents = data.get("welcome_contents", [])
        try:
            idx = int(message.text.strip()) - 1
            if idx == -1: 
                send(message.chat.id, "❌ Cancelled")
            elif 0 <= idx < len(contents):
                if data.get("pinned_content") == idx: 
                    data["pinned_content"] = None
                elif data.get("pinned_content") is not None and data["pinned_content"] > idx: 
                    data["pinned_content"] -= 1
                deleted = contents.pop(idx)
                if not deleted.get("is_file_id", False) and deleted["type"] != "text" and os.path.exists(deleted.get("content", "")): 
                    try:
                        os.remove(deleted["content"])
                    except:
                        pass
                save_data(data)
                send(message.chat.id, "✅ Deleted! /welcome")
        except: 
            pass
        user_states.pop(uid, None)

# 📨 USER → ADMIN FORWARDER
@bot.message_handler(content_types=['text', 'photo', 'video', 'document', 'voice', 'audio', 'sticker', 'animation'], func=lambda m: not is_admin(m.from_user.id))
def user_to_admin(message: types.Message):
    user = message.from_user
    if user.id not in data["users"]: 
        data["users"].append(user.id)
        save_data(data)
    for aid in ADMIN_IDS:
        try: 
            bot.forward_message(aid, message.chat.id, message.message_id)
        except: 
            pass
    try: 
        send_premium(message.chat.id, "✅ Message sent to admin!")
    except: 
        pass

# 📢 ADMIN BROADCAST
@bot.message_handler(content_types=['text', 'photo', 'video', 'document', 'voice', 'audio', 'sticker', 'animation'], func=lambda m: is_admin(m.from_user.id) and not (m.text and m.text.startswith('/')))
def admin_broadcast(message: types.Message):
    users = data.get("users", [])
    if not users: 
        send(message.chat.id, "⚠️ No users!")
        return
    sent = 0
    failed = 0
    blocked_users = []
    is_forwarded = message.forward_from or message.forward_from_chat
    text_ents = entities_to_dicts(message.entities)
    cap_ents = entities_to_dicts(message.caption_entities)
    
    for uid in users:
        try:
            if is_forwarded:
                bot.forward_message(uid, message.chat.id, message.message_id)
            else:
                if message.text:
                    send_premium(uid, message.text, text_ents)
                elif message.photo:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_photo, uid, message.photo[-1].file_id, cap, cap_ents)
                elif message.video:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_video, uid, message.video.file_id, cap, cap_ents, supports_streaming=True)
                elif message.document:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_document, uid, message.document.file_id, cap, cap_ents)
                elif message.voice:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_voice, uid, message.voice.file_id, cap, cap_ents)
                elif message.audio:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_audio, uid, message.audio.file_id, cap, cap_ents)
                elif message.sticker:
                    bot.send_sticker(uid, message.sticker.file_id)
                elif message.animation:
                    cap = message.caption or ""
                    send_media_with_caption(bot.send_animation, uid, message.animation.file_id, cap, cap_ents)
            sent += 1
        except Exception as e:
            error_msg = str(e)
            if "Forbidden" in error_msg or "blocked" in error_msg.lower(): 
                blocked_users.append(uid)
            else: 
                logger.error(f"BC {uid}: {e}")
            failed += 1
    
    if blocked_users:
        for buid in blocked_users:
            if buid in data["users"]: 
                data["users"].remove(buid)
        save_data(data)
    
    report = f"✅ Sent: {sent}"
    if failed > 0: 
        report += f"\n❌ Failed: {failed}"
    if blocked_users: 
        report += f"\n🚫 Blocked (removed): {len(blocked_users)}"
    send_html(message.chat.id, report)

# 🌐 RENDER WEB SERVER
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is active on Render!"

def run_web():
    port = int(os.environ.get("PORT", 8000))
    app.run('0.0.0.0', port=port)

# 🚀 MAIN ENTRYPOINT
def main():
    logger.info("🤖 ALL-IN-ONE BOT STARTING...")
    
    threading.Thread(target=run_web, daemon=True).start()
    
    logger.info(f"💾 Data Path: {DATA_FILE}")
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, 'r') as f: 
                json.load(f)
        except:
            logger.warning("⚠️ Corrupt data.json deleted")
            os.remove(DATA_FILE)
            global data
            data = DEFAULT_DATA.copy()
            save_data(data)
            
    bot_info = bot.get_me()
    logger.info(f"✅ @{bot_info.username}")
    logger.info(f"💎 Learned Premium Emojis: {len(data.get('premium_emoji_map', {}))}")
    logger.info(f"📥 Join Accept: {'ON' if data.get('join_enabled', True) else 'OFF'}")
    logger.info(f"🎯 ALL FEATURES ACTIVE!")
    bot.infinity_polling(timeout=10, long_polling_timeout=5)

if __name__ == "__main__":
    main()
