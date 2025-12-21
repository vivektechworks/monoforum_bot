import sqlite3
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import MessageOriginType
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters, ConversationHandler,
)
import os
from telegram.error import Forbidden, BadRequest
from telegram.helpers import escape_markdown

# TOKEN = os.getenv("TOKEN")
TOKEN=os.getenv("TOKEN")
WEBHOOK_URL=os.getenv("WEBHOOK_URL")
PORT = int(os.getenv("PORT", 10000))
BOT_USERNAME = "monoforum_bot"
WAITING_REPLY = 1
if not TOKEN:
    raise RuntimeError("TOKEN environment variable not set")
if not WEBHOOK_URL:
    raise RuntimeError("WEBHOOK_URL environment variable not set")

# ===================== DATABASE =====================

db = sqlite3.connect("bot.db", check_same_thread=False)
cur = db.cursor()

cur.executescript("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    current_channel TEXT,
    current_log TEXT
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    logging INTEGER DEFAULT 0,
    log_channel_id TEXT
);

CREATE TABLE IF NOT EXISTS channel_admins (
    channel_id TEXT,
    user_id INTEGER,
    PRIMARY KEY (channel_id, user_id)
);

CREATE TABLE IF NOT EXISTS triggers (
    channel_id TEXT,
    trigger TEXT,
    reply_type TEXT,
    reply TEXT,
    position INTEGER,
    PRIMARY KEY (channel_id, trigger, position)
);
""")

db.commit()


# ===================== HELPERS =====================

def ensure_user(user_id: int):
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id) VALUES (?)",
        (user_id,)
    )
    db.commit()


def get_current_channel(user_id: int):
    cur.execute(
        "SELECT current_channel FROM users WHERE user_id = ?",
        (user_id,)
    )
    row = cur.fetchone()
    return row[0] if row and row[0] else None


def get_current_log(user_id: int):
    cur.execute(
        "SELECT current_log FROM users WHERE user_id = ?",
        (user_id,)
    )
    row = cur.fetchone()
    return row[0] if row and row[0] else None


def get_logging_config(channel_id: str):
    cur.execute(
        "SELECT logging, log_channel_id FROM channels WHERE channel_id = ?",
        (channel_id,)
    )
    row = cur.fetchone()
    if not row:
        return False, None

    return bool(row[0]), row[1]


def get_admin_channels(user_id: int):
    cur.execute(
        "SELECT channel_id FROM channel_admins WHERE user_id = ?",
        (user_id,)
    )
    return [row[0] for row in cur.fetchall()]


def ensure_channel(channel_id: str):
    cur.execute(
        "INSERT OR IGNORE INTO channels (channel_id) VALUES (?)",
        (channel_id,)
    )
    db.commit()


async def get_channel_title(bot, channel_id: str):
    try:
        chat = await bot.get_chat(int(channel_id))
        return chat.title or channel_id
    except Exception:
        return None


async def check_admin(bot, channel_id: str, user_id: int, permission: str) -> bool:
    try:
        member = await bot.get_chat_member(int(channel_id), user_id)
        if member.status == "creator":
            return True
        return getattr(member, permission, False)
    except Forbidden:
        # Bot is not admin or not in channel
        return False
    except BadRequest:
        # Invalid channel_id or user_id
        return False


async def log_message(msg, context, type):
    parent_id = await resolve_parent_channel_id(context.bot, msg)
    enabled, log_channel_id = get_logging_config(parent_id)
    if not enabled or not log_channel_id:
        return
    time_str = msg.date.strftime("%Y-%m-%d %H:%M:%S UTC")
    sender = msg.from_user.id
    msg_link = f'''https://t.me/c/{abs(msg.chat.id) - 1000000000000}/{msg.message_id}'''
    if (sender == 136817688):
        sender = "Channel"

    await context.bot.send_message(
        chat_id=int(log_channel_id),
        text=(
            f"📝 *{type}*\n\n"
            f"🔗 [Open Message]({msg_link})\n"
            f"🕒 Time: `{time_str}`\n"
            f"Sender :`{sender}`\n"
            f"Message:\n{msg.text}"
        ),
        parse_mode="Markdown"
    )


# ===================== COMMANDS =====================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    ensure_user(user_id)
    text = (
        "👋 *Welcome!*\n\n"
        "Select one of the following channels where you are an admin.\n\n"
        "➕ If your channel is *not listed*:\n"
        "• Add this bot as *Admin* in your channel\n"
        "• Then *forward any message* from that channel here\n"
    )

    keyboard = [[
        InlineKeyboardButton(
            "➕ Add bot as admin in channel",
            url=f"https://t.me/{BOT_USERNAME}?startchannel=true"
        )
    ]]

    channel_ids = get_admin_channels(user_id)

    for channel_id in channel_ids:
        title = await get_channel_title(context.bot, channel_id)
        if title:
            keyboard.append([
                InlineKeyboardButton(
                    f"📢 {title}",
                    callback_data=f"use:{channel_id}"
                )
            ])

    await update.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )


async def enable_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.message.chat.id
    cid = get_current_channel(uid)
    lid = get_current_log(uid)
    if not cid:
        await update.message.reply_text("❌ Select a channel first using /start")
        return
    if not lid:
        await update.message.reply_text("❌ Select a channel first using /logging")
        return
    cur.execute(
        "REPLACE INTO channels VALUES(?,?,?)",
        (cid, 1, lid)
    )
    db.commit()

    await update.message.reply_text("✅ Logging enabled.")


async def disable_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = get_current_channel(update.effective_user.id)
    if not cid:
        await update.message.reply_text("❌ Select a channel first using /start")
        return

    cur.execute(
        "UPDATE channels SET logging = 0 WHERE channel_id = ?",
        (cid,)
    )
    db.commit()

    await update.message.reply_text("❌ Logging disabled.")


async def add_trigger(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = get_current_channel(update.effective_user.id)
    if not cid:
        await update.message.reply_text("❌ Select a channel first.")
        return

    text = update.message.text.replace("/addtrigger", "", 1).strip()
    if "::" not in text:
        await update.message.reply_text("Usage: /addtrigger trigger :: reply")
        return

    trigger, reply = map(str.strip, text.split("::", 1))

    cur.execute(
        "DELETE FROM triggers WHERE channel_id=? AND trigger=?",
        (cid, trigger)
    )
    cur.execute(
        "INSERT INTO triggers VALUES (?, ?,,?, ?, ?)",
        (cid, trigger,"text", reply, 0)
    )
    db.commit()

    await update.message.reply_text("✅ Trigger added.")

async def list_triggers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    channel_id = get_current_channel(user_id)

    if not channel_id:
        await update.message.reply_text(
            "❌ No channel selected.\nUse /start and select a channel first."
        )
        return

    # Fetch triggers
    cur.execute(
        """
        SELECT trigger, reply, position
        FROM triggers
        WHERE channel_id = ?
        ORDER BY trigger, position
        """,
        (channel_id,)
    )

    rows = cur.fetchall()
    if not rows:
        await update.message.reply_text("ℹ️ No triggers set for this channel.")
        return

    # Group replies by trigger
    trigger_map = {}
    for trigger, reply, position in rows:
        trigger_map.setdefault(trigger, []).append(reply)

    # Build response
    text = "📋 *Triggers for selected channel*\n\n"

    for trigger, replies in trigger_map.items():
        text += f"• *{trigger}*\n"
        for i, r in enumerate(replies, 1):
            text += f"   {i}. {r}\n"
        text += "\n"
    safe_text = escape_markdown(text, version=2)
    await update.message.reply_text(
        safe_text,
        parse_mode="Markdown"
    )


async def delete_trigger(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = get_current_channel(update.effective_user.id)
    if not cid or not context.args:
        await update.message.reply_text("Usage: /deltrigger trigger")
        return

    trigger = context.args[0]

    cur.execute(
        "DELETE FROM triggers WHERE channel_id=? AND trigger=?",
        (cid, trigger)
    )
    db.commit()

    await update.message.reply_text("🗑 Trigger deleted.")


async def logging(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    ensure_user(user_id)
    text = (
        "👋 *For logging select separate channel!*\n\n"
        "Select one of the following channels where you are an admin.\n\n"
        "➕ If your channel is *not listed*:\n"
        "• Add this bot as *Admin* in your channel\n"
        "• Then *forward any message* from that channel here\n"
    )

    keyboard = [[
        InlineKeyboardButton(
            "➕ Add bot as admin in channel",
            url=f"https://t.me/{BOT_USERNAME}?startchannel=true"
        )
    ]]

    channel_ids = get_admin_channels(user_id)

    for channel_id in channel_ids:
        title = await get_channel_title(context.bot, channel_id)
        if title:
            keyboard.append([
                InlineKeyboardButton(
                    f"📢 {title}",
                    callback_data=f"log:{channel_id}"
                )
            ])

    await update.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )


# ===================== MESSAGE HANDLERS =====================

async def handle_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return

    origin = msg.forward_origin
    if not origin:
        return

    # ✅ Check if forwarded FROM CHANNEL
    if origin.type != MessageOriginType.CHANNEL:
        return

    channel_chat = origin.chat
    channel_id = channel_chat.id
    channel_title = channel_chat.title
    # ---- Your logic here ----
    ensure_channel(str(channel_id))
    is_admin = await check_admin(context.bot, channel_id, update.effective_user.id, "can_post_messages")
    if not is_admin:
        await msg.reply_text("You aren't admin or bot is not admin")
        return

    cur.execute(
        "INSERT OR IGNORE INTO channel_admins (channel_id, user_id) VALUES (?, ?)",
        (str(channel_id), update.effective_user.id)
    )
    db.commit()

    await msg.reply_text(
        "✅ Channel detected\n\n"
        "Channel:\n"
        f"```\n{channel_title}:{channel_id}\n```",
        parse_mode="Markdown"
    )


async def handle_monoforum(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        print("msg not defined")
        return
    chat = msg.chat
    if not chat.is_direct_messages:
        return
    topic = msg.direct_messages_topic
    parent_id = await resolve_parent_channel_id(context.bot, msg)
    trigger = msg.text
    topic_id = topic.topic_id
    dm_chat_id = chat.id
    await log_message(msg, context, "New DM")
    cur.execute(
        """
        SELECT reply_type, reply
        FROM triggers
        WHERE channel_id=? AND trigger=?
        ORDER BY position
        """,
        (parent_id, trigger)
    )
    rows = cur.fetchall()

    for reply_type, content in rows:
        await send_trigger_reply(
            context.bot,
            msg.message_id,
            dm_chat_id,
            topic_id,
            reply_type,
            content
        )

async def resolve_parent_channel_id(bot, msg):
    # 1. Channel speaks
    if msg.sender_chat and msg.sender_chat.type == "channel":
        return str(msg.sender_chat.id)

    # 2. User replies to channel
    if msg.reply_to_message and msg.reply_to_message.sender_chat:
        return str(msg.reply_to_message.sender_chat.id)

    # 3. Monoforum → channel (authoritative)
    if getattr(msg.chat, "is_direct_messages", False):
        try:
            full_chat = await bot.get_chat(msg.chat.id)
            if full_chat.parent_chat.id:
                return str(full_chat.parent_chat.id)
        except Exception:
            pass

    return None


async def handle_edited_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await log_message(update.edited_message, context, "Edited Message")


# ===================== CALLBACK =====================

async def handle_use_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    channel_id = query.data.split(":", 1)[1]
    ensure_user(query.from_user.id)

    cur.execute(
        "UPDATE users SET current_channel=? WHERE user_id=?",
        (channel_id, query.from_user.id)
    )
    db.commit()

    await query.edit_message_text(
        f"✅ Channel selected:\n\n```\n{channel_id}\n```",
        parse_mode="Markdown"
    )
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Restrict help to private chat (recommended)
    if update.message.chat.type != "private":
        await update.message.reply_text(
            "❌ Use /help in bot private chat."
        )
        return

    text = (
        "🤖 *Bot Help*\n\n"
        "This bot helps you manage *Channel Direct Messages (Monoforum)*.\n\n"
        "*Setup*\n"
        "• Add the bot as *admin* in your channel\n"
        "• Use /start and select your channel\n"
        "• Or forward any message from your channel to get the channel ID\n\n"

        "*Commands*\n\n"

        "🔹 */start*\n"
        "Start setup and select a channel you manage.\n\n"
        "🔹 */logging*\n"
        "Select Another channel for logging(optional).\n"
        "🔹 */enablelog*\n"
        "Enable logging for the selected channel.\n"
        "Logs all incoming DM messages.\n\n"

        "🔹 */disablelog*\n"
        "Disable logging for the selected channel.\n\n"

        "🔹 */addtrigger trigger :: reply*\n"
        "Create or replace an auto-reply trigger.\n"
        "Example:\n"
        "`/addtrigger price :: Price is 1200`\n\n"

        "🔹 */appendtrigger trigger :: reply*\n"
        "Add an additional reply to an existing trigger.\n"
        "Replies will be sent one by one.\n\n"

        "🔹 */deltrigger trigger*\n"
        "Delete a trigger and all its replies.\n\n"

        "🔹 */triggers*\n"
        "List all triggers for the selected channel.\n\n"

        "*Notes*\n"
        "• All admin commands work only in *bot private chat*\n"
        "• Auto-replies work in *channel DMs (monoforum)*\n"
        "• Users should reply to a channel message for best context\n\n"

        "Need help? Just run /start again."
    )

    await update.message.reply_text(
        text,
        parse_mode="Markdown"
    )


async def handle_log_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    channel_id = query.data.split(":", 1)[1]
    ensure_user(query.from_user.id)

    cur.execute(
        "UPDATE users SET current_log=? WHERE user_id=?",
        (channel_id, query.from_user.id)
    )
    db.commit()
    await query.edit_message_text(
        f"✅ Channel selected:\n\n```\n{channel_id}\n```",
        parse_mode="Markdown"
    )
async def addtrigger_capture(update: Update, context: ContextTypes.DEFAULT_TYPE):
    trigger = context.user_data.get("trigger")
    if not trigger:
        return ConversationHandler.END

    user_id = update.effective_user.id
    channel_id = get_current_channel(user_id)
    if not channel_id:
        await update.message.reply_text("❌ No channel selected.")
        context.user_data.clear()
        return ConversationHandler.END

    msg = update.message

    # Detect content type
    if msg.text:
        reply_type = "text"
        content = msg.text

    elif msg.photo:
        reply_type = "photo"
        content = msg.photo[-1].file_id

    elif msg.video:
        reply_type = "video"
        content = msg.video.file_id

    elif msg.document:
        reply_type = "document"
        content = msg.document.file_id

    elif msg.sticker:
        reply_type = "sticker"
        content = msg.sticker.file_id

    elif msg.voice:
        reply_type = "voice"
        content = msg.voice.file_id

    elif msg.audio:
        reply_type = "audio"
        content = msg.audio.file_id

    else:
        await msg.reply_text("❌ Unsupported message type.")
        return WAITING_REPLY

    cur.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM triggers WHERE channel_id=? AND trigger=?",
        (channel_id, trigger)
    )
    pos = cur.fetchone()[0]

    # 🔥 Insert first reply
    cur.execute(
        """
        INSERT INTO triggers (channel_id, trigger, reply_type, reply, position)
        VALUES (?, ?, ?, ?, ?)
        """,
        (channel_id, trigger, reply_type, content,pos)
    )
    db.commit()

    context.user_data.clear()

    await msg.reply_text(
        f"✅ Trigger *{trigger}* saved successfully!",
        parse_mode="Markdown"
    )

    return ConversationHandler.END

async def addtrigger_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = get_current_channel(update.effective_user.id)
    if not cid:
        await update.message.reply_text("❌ Select a channel first.")
        return
    if not context.args:
        await update.message.reply_text(
            "Usage:\n/appendtrigger <trigger>\n\nExample:\n/appendtrigger hello"
        )
        return ConversationHandler.END

    trigger = context.args[0]
    context.user_data["trigger"] = trigger
    await update.message.reply_text(
        f"✅ Trigger *{trigger}* created.\n\n"
        "Now send the reply message.\n"
        "It can be *text, image, video, file, sticker, voice*, etc.",
        parse_mode="Markdown"
    )

    return WAITING_REPLY

async def send_trigger_reply(bot,msg_id, chat_id, topic_id, reply_type, content):
    if reply_type == "text":
        await bot.send_message(
            chat_id=chat_id,
            text=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id

        )

    elif reply_type == "photo":
        await bot.send_photo(
            chat_id=chat_id,
            photo=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id
        )

    elif reply_type == "video":
        await bot.send_video(
            chat_id=chat_id,
            video=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id
        )

    elif reply_type == "document":
        await bot.send_document(
            chat_id=chat_id,
            document=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id
        )

    elif reply_type == "sticker":
        await bot.send_sticker(
            chat_id=chat_id,
            sticker=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id
        )

    elif reply_type == "voice":
        await bot.send_voice(
            chat_id=chat_id,
            voice=content,
            direct_messages_topic_id=topic_id,
            reply_to_message_id=msg_id
        )

# ===================== MAIN =====================

def main():
    app = ApplicationBuilder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start,filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("help", help_command,filters=filters.ChatType.PRIVATE))
    app.add_handler(
        ConversationHandler(
            entry_points=[CommandHandler("appendtrigger", addtrigger_start,filters=filters.ChatType.PRIVATE)],
            states={
                WAITING_REPLY: [
                    MessageHandler(filters.ALL & ~filters.COMMAND & filters.ChatType.PRIVATE, addtrigger_capture)
                ],
            },
            fallbacks=[],
        )
    )
    app.add_handler(CommandHandler("enablelog", enable_log, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("disablelog", disable_log, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("addtrigger", add_trigger, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("deltrigger", delete_trigger, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("triggers", list_triggers, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("logging", logging, filters=filters.ChatType.PRIVATE))

    app.add_handler(MessageHandler(filters.FORWARDED & filters.ChatType.PRIVATE, handle_forward))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.UpdateType.EDITED_MESSAGE, handle_monoforum))
    app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE, handle_edited_message))
    app.add_handler(CallbackQueryHandler(handle_use_channel, pattern="^use:"))
    app.add_handler(CallbackQueryHandler(handle_log_channel, pattern="^log:"))
    print("Bot running...")
    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        webhook_url=WEBHOOK_URL,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
