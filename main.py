import json, urllib.request, os, re, sqlite3, logging, secrets, string, asyncio, html
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import (Update, InlineKeyboardButton, InlineKeyboardMarkup,
                      ReplyKeyboardRemove, LabeledPrice)
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler, MessageHandler,
                          PreCheckoutQueryHandler, ContextTypes, filters)
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')
DB_PATH = os.getenv('DB_PATH', str(BASE_DIR / 'astrshop.sqlite3'))
BOT_TOKEN = os.getenv('BOT_TOKEN', '').strip()
_admin = os.getenv('ADMIN_ID', '').strip()
ADMIN_ID = int(_admin) if _admin.isdigit() else None
ADMIN_USERNAME = os.getenv('ADMIN_USERNAME', '').lstrip('@').lower()
SUPPORT_USERNAME = os.getenv('SUPPORT_USERNAME', '').lstrip('@')

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
logging.getLogger('httpx').setLevel(logging.WARNING)  # توکن در لاگ چاپ نشود
log = logging.getLogger('astrshopbot')

STATES = {}
PAGE = 4
STOP_FILE = BASE_DIR / 'stop.txt'  # ساختن این فایل، فقط همین ربات را خاموش می‌کند
OPEN = ('awaiting_payment', 'awaiting_receipt')

DEFAULTS = {
    'star_price': '4216',        # قیمت فروش هر استارز به مشتری (تومان)
    'star_buy_price': '0',       # قیمت خرید استارز از مشتری؛ صفر = غیرفعال
    'fee_percent': '0',
    'order_minutes': os.getenv('ORDER_MINUTES', '15'),
    'gram_price': os.getenv('GRAM_PRICE_TOMAN', '214'),
    'gram_enabled': '0',
    'shop_open': '1',
    'report_channel': '',
    'usd_rate': '0',             # نرخ تتر (تومان)؛ صفر = قیمت‌گذاری دستی
    'profit_percent': '8',
    'auto_rate': '1',            # دریافت خودکار نرخ تتر از والکس
    'last_auto_rate': '0',
    'rate_time': '',
    'payment_card': os.getenv('PAYMENT_CARD', '').strip(),
    'payment_name': os.getenv('PAYMENT_NAME', '').strip(),
}

SEED_GIFTS = [('💝 قلب', 15), ('🧸 خرس', 15), ('🎁 جعبه کادو', 25), ('🌹 گل رز', 25),
              ('🎂 کیک تولد', 50), ('💐 دسته گل', 50), ('🚀 موشک', 50), ('🍾 شامپاین', 50),
              ('🏆 جام', 100), ('💍 حلقه الماس', 100), ('💎 الماس', 100)]

STATUS = {'awaiting_payment': '💳 در انتظار پرداخت', 'awaiting_receipt': '📤 منتظر ارسال رسید',
          'review': '🔍 در حال بررسی رسید', 'approved': '✅ پرداخت تأیید شد',
          'processing': '⏳ در حال انجام', 'completed': '✅ تحویل شد', 'rejected': '❌ رسید رد شد',
          'expired': '⌛ منقضی شد', 'cancelled': '❌ لغو شد'}
CATS = {'all': 'همه محصولات', 'stars': '⭐️ استارز', 'gifts': '🎁 گیفت‌ها', 'gram': '💎 گرام'}


# ───────────────────────── دیتابیس ─────────────────────────
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def q1(sql, *a):
    with db() as c:
        return c.execute(sql, a).fetchone()


def qa(sql, *a):
    with db() as c:
        return c.execute(sql, a).fetchall()


def run(sql, *a):
    with db() as c:
        return c.execute(sql, a).rowcount


def init_db():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT, joined_at TEXT);
        CREATE TABLE IF NOT EXISTS gifts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, category TEXT NOT NULL, price INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS coupons (code TEXT PRIMARY KEY, percent INTEGER NOT NULL, category TEXT NOT NULL, max_uses INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS orders (
          id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL,
          username TEXT, product_type TEXT NOT NULL, product_name TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1,
          recipient TEXT, wallet TEXT, subtotal INTEGER NOT NULL, discount INTEGER NOT NULL DEFAULT 0,
          total INTEGER NOT NULL, coupon_code TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
          expires_at TEXT NOT NULL, receipt_file_id TEXT, timer_chat_id INTEGER, timer_message_id INTEGER,
          admin_note TEXT);
        CREATE TABLE IF NOT EXISTS withdrawals (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, amount INTEGER NOT NULL, card TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS star_sales (charge_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, stars INTEGER NOT NULL, toman INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
        ''')
        # به‌روزرسانی دیتابیس قبلی بدون پاک شدن اطلاعات
        for table, col, spec in [('users', 'balance', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('users', 'blocked', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('gifts', 'stars', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('gifts', 'deleted', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('orders', 'fee', 'INTEGER NOT NULL DEFAULT 0')]:
            if col not in [r['name'] for r in c.execute(f'PRAGMA table_info({table})')]:
                c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {spec}')
        for k, v in DEFAULTS.items():
            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (k, v))
        if not c.execute("SELECT 1 FROM settings WHERE key='seeded_gifts'").fetchone():
            for name, stars in SEED_GIFTS:
                if not c.execute('SELECT 1 FROM gifts WHERE name=?', (name,)).fetchone():
                    c.execute("INSERT INTO gifts(name,category,price,stars) VALUES(?,'normal',0,?)", (name, stars))
            c.execute("INSERT INTO settings VALUES('seeded_gifts','1')")


def setting(key):
    r = q1('SELECT value FROM settings WHERE key=?', key)
    return r['value'] if r else DEFAULTS.get(key, '')


def num_setting(key):
    value = int(setting(key) or 0)
    if key in ('star_price', 'star_buy_price'):
        rate = int(setting('usd_rate') or 0)
        profit = int(setting('profit_percent') or 0)
        if rate and key == 'star_price':       # ۰٫۰۱۵ دلار + سود
            return round(rate * 15 * (100 + profit) / 100000)
        if rate and value:                     # ۰٫۰۱۳ دلار - سود (صفر یعنی غیرفعال)
            return round(rate * 13 * (100 - profit) / 100000)
    return value


def set_setting(key, value):
    run('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', key, str(value))


# ───────────────────────── ابزارها ─────────────────────────
FA = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
EN = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')


def fa(x):
    return str(x).translate(FA)


def money(n):
    return fa(f'{int(n):,}') + ' تومان'


def esc(s):
    return html.escape(str(s or ''))


def now():
    return datetime.now(timezone.utc)


def parse_dt(s):
    return datetime.fromisoformat(s)


def remaining(o):
    return max(0, int((parse_dt(o['expires_at']) - now()).total_seconds()))


def clock(sec):
    return fa(f'{sec // 60:02d}:{sec % 60:02d}')


def is_admin(user):
    if not user:
        return False
    if ADMIN_ID is not None:
        return user.id == ADMIN_ID
    return bool(user.username and user.username.lower() == ADMIN_USERNAME)


def make_code():
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))


def btn(text, data=None, style=None, url=None, copy=None):
    """دکمه شیشه‌ای رنگی. style: primary=آبی, success=سبز, danger=قرمز, None=خاکستری"""
    extra = {}
    if style:
        extra['style'] = style
    if copy:
        extra['copy_text'] = {'text': copy}
        return InlineKeyboardButton(text, api_kwargs=extra)
    if url:
        return InlineKeyboardButton(text, url=url, api_kwargs=extra)
    return InlineKeyboardButton(text, callback_data=data, api_kwargs=extra)


def G(t, d): return btn(t, d, 'success')
def B(t, d): return btn(t, d, 'primary')
def R(t, d): return btn(t, d, 'danger')
def N(t, d): return btn(t, d)


def kb(*rows):
    """ردیف‌ها مثل طرح از راست به چپ نوشته می‌شوند."""
    return InlineKeyboardMarkup([list(reversed(r)) for r in rows if r])


def back(data='home'):
    return [N('🔙 بازگشت', data)]


def support_btn():
    if not SUPPORT_USERNAME:
        return btn('🎧 پشتیبانی', 'support', 'danger')
    return btn('🎧 پشتیبانی', style='danger', url=f'https://t.me/{SUPPORT_USERNAME}')


async def show(update, text, markup=None):
    """اگر از دکمه آمده، همان پیام ویرایش می‌شود تا چت شلوغ نشود."""
    q = update.callback_query
    if q and q.message and getattr(q.message, 'text', None):
        try:
            return await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except BadRequest as e:
            if 'not modified' in str(e).lower():
                return q.message
    return await update.effective_chat.send_message(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def send(context, chat_id, text, markup=None):
    try:
        return await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as e:
        log.warning('send to %s failed: %s', chat_id, e)


async def notify_admin(context, text, markup=None):
    if ADMIN_ID:
        return await send(context, ADMIN_ID, text, markup)
    log.warning('ADMIN_ID تنظیم نشده؛ اعلان مدیر ارسال نشد.')


def ensure_user(u):
    run('INSERT INTO users(user_id,username,first_name,joined_at) VALUES(?,?,?,?) '
        'ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name',
        u.id, u.username or '', u.first_name or '', now().isoformat())
    return q1('SELECT * FROM users WHERE user_id=?', u.id)


def get_order(code):
    return q1('SELECT * FROM orders WHERE code=?', code)


def move(code, new, old):
    """تغییر وضعیت فقط اگر هنوز در وضعیت مجاز باشد (جلوگیری از تأیید دوباره)."""
    marks = ','.join('?' * len(old))
    return run(f'UPDATE orders SET status=? WHERE code=? AND status IN ({marks})', new, code, *old) == 1


def release_coupon(o):
    if o['coupon_code']:
        run('UPDATE coupons SET used=MAX(0,used-1) WHERE code=?', o['coupon_code'])


def add_balance(user_id, amount):
    return run('UPDATE users SET balance=balance+? WHERE user_id=? AND balance+?>=0', amount, user_id, amount) == 1


def order_text(o):
    lines = [f"📦 محصول: {esc(o['product_name'])}"]
    if o['recipient']:
        lines.append(f"👤 گیرنده: {esc(o['recipient'])}")
    if o['wallet']:
        lines.append(f"👛 آدرس ولت: <code>{esc(o['wallet'])}</code>")
    if o['discount']:
        lines.append(f"🏷 تخفیف: {money(o['discount'])}")
    if o['fee']:
        lines.append(f"🧮 کارمزد: {money(o['fee'])}")
    lines += [f"💵 مبلغ: <b>{money(o['total'])}</b>", f"🔖 کد سفارش: <code>{o['code']}</code>",
              f"📌 وضعیت: {STATUS.get(o['status'], o['status'])}"]
    return '\n'.join(lines)


# ───────────────────────── گزارش کانال ─────────────────────────
def jalali(d):
    """تبدیل تاریخ میلادی به شمسی."""
    days_before = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = d.year + 1 if d.month > 2 else d.year
    days = 355666 + 365 * d.year + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + d.day + days_before[d.month - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    jm, jd = (1 + days // 31, 1 + days % 31) if days < 186 else (7 + (days - 186) // 30, 1 + (days - 186) % 30)
    return f'{jy}/{jm:02d}/{jd:02d}'


async def post_report(context, o):
    channel = setting('report_channel')
    if not channel or o['product_type'] == 'topup':
        return
    uid = str(o['user_id'])
    t = now().astimezone(timezone(timedelta(hours=3, minutes=30)))  # ساعت تهران
    text = ('<b>🎉 خرید موفق جدید</b>  #خرید\n'
            '➖➖➖➖➖➖➖➖\n'
            f'<blockquote>👤 خریدار: <code>{uid[:2]}••••{uid[-2:]}</code>\n'
            f"🛍 سفارش: <b>{esc(o['product_name'])}</b>\n"
            f"💵 مبلغ: <b>{money(o['total'])}</b></blockquote>\n"
            '✅ تحویل داده شد\n'
            f"📅 {fa(jalali(t))}  ⏰ {fa(t.strftime('%H:%M'))}\n\n"
            '💙 ممنون از اعتمادت')
    markup = kb([btn('🛒 برای خرید اقدام کن', style='primary', url=f'https://t.me/{context.bot.username}')])
    if not await send(context, channel, text, markup):
        await notify_admin(context, '⚠️ گزارش در کانال ارسال نشد. مطمئن شو ربات ادمین کاناله.')


# ───────────────────────── منوی اصلی ─────────────────────────
async def home(update, context):
    u = update.effective_user
    row = ensure_user(u)
    STATES.pop(u.id, None)
    rows = [[G('⭐️ خرید استارز', 'stars')],
            [B('💰 فروش استارز', 'sell'), B('🎁 گیفت‌ها', 'gifts')],
            [G('👛 کیف پول', 'wallet'), B('📦 سفارش‌های من', 'orders:all:0')]]
    if setting('gram_enabled') == '1':
        rows.append([B('💎 خرید گرام', 'gram')])
    rows.append([R('🎧 پشتیبانی', 'support')])
    if is_admin(u):
        rows.append([N('🛠 پنل مدیریت', 'adm:home')])
    closed = '' if setting('shop_open') == '1' else '\n\n⏸ فروشگاه موقتاً بسته است.'
    await show(update, '<b>👋 سلام، خوش اومدی</b>\n\nخرید و فروش استارز و گیفت، سریع و امن.\n'
                       f"👛 موجودی کیف پول: <b>{money(row['balance'])}</b>{closed}", kb(*rows))


async def start(update, context):
    # حذف کیبورد قدیمی پایین صفحه
    try:
        m = await update.message.reply_text('⏳', reply_markup=ReplyKeyboardRemove())
        await m.delete()
    except Exception:
        pass
    await home(update, context)


async def myid(update, context):
    await update.message.reply_text(f'🆔 <code>{update.effective_user.id}</code>', parse_mode=ParseMode.HTML)


async def cancel_cmd(update, context):
    await home(update, context)


async def paysupport(update, context):
    await update.message.reply_text(f'🎧 برای مشکل پرداخت به @{SUPPORT_USERNAME} پیام بده.' if SUPPORT_USERNAME else '🎧 از دکمه پشتیبانی در /menu پیام بده.')


async def panel_cmd(update, context):
    if is_admin(update.effective_user):
        await admin_home(update, context)


# ───────────────────────── خرید ─────────────────────────
async def stars_menu(update, context):
    price = num_setting('star_price')
    packs = [[G(f'⭐️ {fa(n)} استارز · {money(n * price)}', f'buy:{n}')] for n in (50, 100, 500, 1000)]
    await show(update, '<b>⭐️ چند استارز می‌خوای؟</b>\n\nیکی از بسته‌ها رو انتخاب کن یا تعداد دلخواه بفرست.',
               kb(*packs, [B('✏️ تعداد دلخواه', 'buy:custom')], back()))


async def gifts_menu(update, context):
    await show(update, '<b>🎀 کدوم دسته؟</b>\n\nنوع گیفتی که می‌خوای رو انتخاب کن.',
               kb([B('🎁 گیفت‌های عادی', 'cat:normal')], [G('🎉 گیفت‌های مناسبتی', 'cat:special')], back()))


def gift_toman(g):
    return g['stars'] * num_setting('star_price') if g['stars'] else g['price']


async def gift_list(update, context, cat):
    rows = qa('SELECT * FROM gifts WHERE active=1 AND deleted=0 AND category=? ORDER BY id', cat)
    if not rows:
        return await show(update, '🙈 فعلاً گیفتی توی این دسته نیست. زود برمی‌گردیم!', kb([support_btn()], back('gifts')))
    items = [B(f"{g['name']} · {fa(g['stars']) + '⭐' if g['stars'] else money(g['price'])}", f"gift:{g['id']}") for g in rows]
    items.append(N('🔙 بازگشت', 'gifts'))
    await show(update, '<b>🛍 گیفت رو انتخاب کن</b>\n\nقیمت‌ها به استارزه؛ مبلغ تومانی توی فاکتور نشون داده می‌شه.',
               kb(*[items[i:i + 2] for i in range(0, len(items), 2)]))


def new_draft(uid, user, ptype, name, qty, subtotal, **extra):
    recipient = ('@' + user.username) if user.username else str(user.id)
    st = {'at': now(), 'step': 'confirm', 'code': make_code(), 'ptype': ptype, 'name': name, 'qty': qty,
          'subtotal': subtotal, 'recipient': recipient if ptype != 'gram' else '', 'wallet': '',
          'coupon': '', **extra}
    STATES[uid] = st
    return st


def price_draft(st):
    discount = 0
    if st['coupon']:
        cp = valid_coupon(st['coupon'], st['ptype'])
        if cp:
            discount = round(st['subtotal'] * cp['percent'] / 100)
        else:
            st['coupon'] = ''
    base = st['subtotal'] - discount
    fee = round(base * num_setting('fee_percent') / 100)
    st.update(discount=discount, fee=fee, total=base + fee)
    return st


def valid_coupon(code, ptype):
    cp = q1('SELECT * FROM coupons WHERE code=? AND active=1', code)
    cat = {'gift': 'gifts'}.get(ptype, ptype)
    if cp and cp['category'] in (cat, 'all') and (not cp['max_uses'] or cp['used'] < cp['max_uses']):
        return cp
    return None


async def confirm_screen(update, context):
    uid = update.effective_user.id
    st = STATES[uid]
    price_draft(st)
    st['step'] = 'confirm'
    lines = ['<b>🧾 فاکتور سفارش</b>', '', f"📦 محصول: {esc(st['name'])}"]
    lines.append(f"👤 گیرنده: {esc(st['recipient'])}" if st['ptype'] != 'gram' else f"👛 ولت: <code>{esc(st['wallet'])}</code>")
    if st['discount']:
        lines.append(f"🏷 تخفیف: {money(st['discount'])} ({st['coupon']})")
    lines += [f"💵 مبلغ: <b>{money(st['total'])}</b>", f"🧮 کارمزد: {money(st['fee'])}", f"🔖 شماره سفارش: <code>{st['code']}</code>"]
    rows = [[G('💳 پرداخت و ثبت سفارش', 'pay:card')]]
    bal = q1('SELECT balance FROM users WHERE user_id=?', uid)['balance']
    if bal >= st['total']:
        rows.append([G(f'👛 پرداخت از کیف پول ({money(bal)})', 'pay:wallet')])
    rows.append([B('👤 تغییر گیرنده' if st['ptype'] != 'gram' else '👛 تغییر ولت', 'chg'), B('🏷 کد تخفیف', 'coupon')])
    rows += [[R('✖️ لغو', 'draftcancel')], back()]
    await show(update, '\n'.join(lines), kb(*rows))


def pay_keyboard(o):
    card = setting('payment_card')
    rows = []
    if card:
        rows.append([btn('💵 کپی مبلغ', style='primary', copy=str(o['total'])),
                     btn('💳 کپی کارت', style='success', copy=card)])
        rows.append([G('📤 ارسال رسید پرداخت', f"receipt:{o['code']}")])
    rows += [[R(f'⏳ مهلت پرداخت: {clock(remaining(o))}', f"timer:{o['code']}")],
             [R('❌ لغو خرید', f"cancel:{o['code']}")], [support_btn()], back()]
    return kb(*rows)


def pay_text(o):
    card = setting('payment_card')
    title = 'شارژ کیف پول' if o['product_type'] == 'topup' else 'کارت به کارت'
    if not card:
        return f"<b>💳 {title}</b>\n\n⚠️ شماره کارت هنوز ثبت نشده؛ فعلاً واریز نکن و به پشتیبانی پیام بده.\n\n{order_text(o)}"
    return (f"<b>💳 {title}</b>\n\n💵 مبلغ:\n<b>{money(o['total'])}</b>\n💳 شماره کارت:\n<code>{card}</code>\n"
            f"👤 به نام: {esc(setting('payment_name'))}\n🔖 کد سفارش: <code>{o['code']}</code>\n\n"
            f"⏱ تا {fa(num_setting('order_minutes'))} دقیقه فرصت داری. بعد از واریز، عکس رسید رو همین‌جا بفرست.")


def schedule_timer(app, code, first=10):
    for j in app.job_queue.get_jobs_by_name(f'timer_{code}'):
        j.schedule_removal()
    app.job_queue.run_repeating(timer_job, interval=10, first=first, data=code, name=f'timer_{code}')


def detach_timer(context, message):
    """وقتی کاربر از صفحه پرداخت خارج می‌شود، تایمر دیگر دکمه‌های آن پیام را بازنویسی نکند."""
    for o in qa("SELECT * FROM orders WHERE timer_chat_id=? AND timer_message_id=? AND status IN ('awaiting_payment','awaiting_receipt')",
                message.chat_id, message.message_id):
        run('UPDATE orders SET timer_message_id=NULL WHERE code=?', o['code'])
        stop_timer(context, o['code'])
        context.job_queue.run_once(timer_job, remaining(o) + 1, data=o['code'], name=f"timer_{o['code']}")


async def open_payment(update, context, o):
    msg = await show(update, pay_text(o), pay_keyboard(o))
    run('UPDATE orders SET timer_chat_id=?,timer_message_id=? WHERE code=?', msg.chat_id, msg.message_id, o['code'])
    schedule_timer(context.application, o['code'])


def insert_order(user, st, status):
    created = now()
    expires = created + timedelta(minutes=num_setting('order_minutes'))
    with db() as c:
        c.execute('''INSERT INTO orders(code,user_id,username,product_type,product_name,quantity,recipient,wallet,
                     subtotal,discount,fee,total,coupon_code,status,created_at,expires_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                  (st['code'], user.id, user.username or '', st['ptype'], st['name'], st['qty'], st['recipient'],
                   st['wallet'], st['subtotal'], st['discount'], st['fee'], st['total'], st['coupon'], status,
                   created.isoformat(), expires.isoformat()))
        if st['coupon']:
            c.execute('UPDATE coupons SET used=used+1 WHERE code=?', (st['coupon'],))


async def pay(update, context, method):
    u = update.effective_user
    st = STATES.get(u.id)
    if not st or st.get('step') != 'confirm':
        return await show(update, '⌛ این فاکتور دیگه معتبر نیست؛ دوباره انتخاب کن.', kb(back()))
    if now() - st['at'] > timedelta(minutes=num_setting('order_minutes')):
        STATES.pop(u.id, None)
        return await show(update, '⌛ قیمت‌ها ممکنه عوض شده باشه؛ دوباره انتخاب کن.', kb(back()))
    old_total = st.get('total')
    price_draft(st)
    if st['total'] != old_total:
        return await confirm_screen(update, context)
    if method == 'wallet':
        if not add_balance(u.id, -st['total']):
            return await show(update, '👛 موجودی کیف پول کافی نیست.', kb([G('➕ شارژ کیف پول', 'topup')], back()))
        insert_order(u, st, 'approved')
        o = get_order(st['code'])
        STATES.pop(u.id, None)
        await show(update, f"<b>پرداختت تأیید شد 🎉</b>\n\nمرسی از خریدت! به‌محض ارسال خبرت می‌کنیم 💙\n\n{order_text(o)}",
                   kb([B('📦 سفارش‌های من', 'orders:all:0')], [N('🏠 بازگشت به منو', 'home')]))
        return await notify_admin(context, f"<b>🛎 سفارش جدید (کیف پول)</b>\n{user_line(o)}\n\n{order_text(o)}", admin_order_kb(o))
    insert_order(u, st, 'awaiting_payment')
    STATES.pop(u.id, None)
    await open_payment(update, context, get_order(st['code']))


async def expire(context, o):
    if not move(o['code'], 'expired', OPEN):
        return
    release_coupon(o)
    markup = kb([G('🔄 سفارش دوباره', f"reorder:{o['code']}")], [support_btn()], back())
    text = (f"<b>⌛ سفارش باطل شد</b>\n\nمهلت پرداخت تموم شد. لطفاً دیگه به این فاکتور واریز نکن.\n"
            f"اگه قبلاً واریز کردی، به پشتیبانی پیام بده.\n🔖 <code>{o['code']}</code>")
    try:
        await context.bot.edit_message_reply_markup(o['timer_chat_id'], o['timer_message_id'], reply_markup=None)
    except Exception:
        pass
    await send(context, o['user_id'], text, markup)


async def timer_job(context: ContextTypes.DEFAULT_TYPE):
    o = get_order(context.job.data)
    if not o or o['status'] not in OPEN:
        return context.job.schedule_removal()
    if remaining(o) <= 0:
        context.job.schedule_removal()
        return await expire(context, o)
    if not o['timer_message_id']:
        context.job.schedule_removal()
        context.job_queue.run_once(timer_job, remaining(o) + 1, data=o['code'], name=f"timer_{o['code']}")
        return
    try:
        await context.bot.edit_message_reply_markup(o['timer_chat_id'], o['timer_message_id'], reply_markup=pay_keyboard(o))
    except RetryAfter:
        pass
    except Exception as e:
        log.debug('timer: %s', e)
        # کاربر از صفحه پرداخت خارج شده؛ فقط منتظر پایان مهلت می‌مانیم
        context.job.schedule_removal()
        context.job_queue.run_once(timer_job, remaining(o) + 1, data=o['code'], name=f"timer_{o['code']}")


def stop_timer(context, code):
    for j in context.job_queue.get_jobs_by_name(f'timer_{code}'):
        j.schedule_removal()


# ───────────────────────── سفارش‌های من ─────────────────────────
async def my_orders(update, context, flt='all', page=0):
    uid = update.effective_user.id
    cond = {'all': '', 'active': "AND status IN ('awaiting_payment','awaiting_receipt','review','approved','processing')",
            'done': "AND status='completed'"}.get(flt, '')
    total = q1(f'SELECT COUNT(*) n FROM orders WHERE user_id=? {cond}', uid)['n']
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    rows = qa(f'SELECT * FROM orders WHERE user_id=? {cond} ORDER BY id DESC LIMIT ? OFFSET ?', uid, PAGE, page * PAGE)
    text = '<b>📦 سفارش‌های من</b>\n\n'
    text += '\n\n'.join(f"<b>{esc(o['product_name'])}</b> — {STATUS.get(o['status'])}\n"
                        f"کد: <code>{o['code']}</code> · 📅 {fa(o['created_at'][:10])}\n💵 {money(o['total'])}" for o in rows) or '🗒 چیزی اینجا نیست.'
    buttons = [[G(f"💳 ادامه پرداخت {o['code']}", f"resume:{o['code']}")] for o in rows if o['status'] in OPEN]
    buttons += [[B('📋 همه', 'orders:all:0'), N('⏳ در حال انجام', 'orders:active:0'), G('✅ تحویل‌شده', 'orders:done:0')],
                [N('⬅️ قبلی', f'orders:{flt}:{page - 1}'), N(f'📄 صفحه {fa(page + 1)} از {fa(pages)}', 'noop'), N('➡️ بعدی', f'orders:{flt}:{page + 1}')],
                [B('🔎 پیگیری با کد', 'track')], back()]
    await show(update, text, kb(*buttons))


async def order_view(update, context, o):
    rows = []
    if o['status'] in OPEN:
        rows += [[G('💳 ادامه پرداخت', f"resume:{o['code']}")], [R('❌ لغو خرید', f"cancel:{o['code']}")]]
    elif o['status'] in ('review', 'approved', 'processing'):
        rows.append([B('🔍 وضعیت سفارش', f"status:{o['code']}")])
    rows += [[B('📦 سفارش‌های من', 'orders:all:0')], back()]
    await show(update, order_text(o), kb(*rows))


# ───────────────────────── کیف پول و فروش استارز ─────────────────────────
async def wallet_menu(update, context):
    bal = ensure_user(update.effective_user)['balance']
    await show(update, f'<b>👛 کیف پول</b>\n\nموجودی: <b>{money(bal)}</b>',
               kb([G('➕ شارژ', 'topup'), B('💸 برداشت', 'withdraw')], back()))


async def sell_menu(update, context):
    price = num_setting('star_buy_price')
    if price <= 0:
        return await show(update, '💰 فروش استارز فعلاً غیرفعاله.', kb([support_btn()], back()))
    packs = [[B(f'⭐️ {fa(n)} استارز ← {money(n * price)}', f'sellq:{n}')] for n in (50, 100, 500, 1000)]
    await show(update, f'<b>💰 فروش استارز</b>\n\nهر استارز: {money(price)}\nمبلغ بعد از پرداخت استارز، به کیف پولت اضافه می‌شه.',
               kb(*packs, [B('✏️ تعداد دلخواه', 'sellq:custom')], back()))


async def sell_invoice(update, context, stars):
    price = num_setting('star_buy_price')
    if price <= 0 or setting('shop_open') != '1':
        return await show(update, '⏸ فروش استارز فعلاً غیرفعاله.', kb(back()))
    await context.bot.send_invoice(update.effective_chat.id, title=f'⭐️ فروش {fa(stars)} استارز',
                                   description=f'با پرداخت، {money(stars * price)} به کیف پولت اضافه می‌شه.',
                                   payload=f'sell:{stars}:{price}', provider_token='', currency='XTR',
                                   prices=[LabeledPrice('استارز', stars)])


async def precheckout(update, context):
    q = update.pre_checkout_query
    ok = False
    try:
        kind, stars, price = q.invoice_payload.split(':')
        user = q1('SELECT blocked FROM users WHERE user_id=?', q.from_user.id)
        ok = (kind == 'sell' and q.currency == 'XTR' and int(stars) == q.total_amount
              and int(price) == num_setting('star_buy_price') and setting('shop_open') == '1'
              and user and not user['blocked'])
    except ValueError:
        pass
    await q.answer(ok=bool(ok), error_message=None if ok else 'این فاکتور دیگه معتبر نیست؛ دوباره بساز.')


async def paid(update, context):
    p = update.message.successful_payment
    u = update.effective_user
    ensure_user(u)
    _, stars, price = p.invoice_payload.split(':')
    amount = int(stars) * int(price)
    with db() as c:
        new = c.execute('INSERT OR IGNORE INTO star_sales VALUES(?,?,?,?,?)',
                        (p.telegram_payment_charge_id, u.id, int(stars), amount, now().isoformat())).rowcount
        if new:
            c.execute('UPDATE users SET balance=balance+? WHERE user_id=?', (amount, u.id))
    if not new:
        return
    await update.message.reply_text(f'✅ دریافت شد! {money(amount)} به کیف پولت اضافه شد 🎉',
                                    reply_markup=kb([G('👛 کیف پول', 'wallet')], back()))
    await notify_admin(context, f'⭐️ فروش استارز توسط <code>{u.id}</code>\n{fa(stars)} استارز = {money(amount)}\n'
                                f'🧾 <code>{esc(p.telegram_payment_charge_id)}</code>')


# ───────────────────────── مدیریت ─────────────────────────
def user_line(o):
    name = '@' + o['username'] if o['username'] else 'بدون یوزرنیم'
    return f'👤 کاربر: {esc(name)} | <a href="tg://user?id={o["user_id"]}">{o["user_id"]}</a>'


def admin_order_kb(o):
    code = o['code']
    rows = []
    if o['status'] == 'review':
        rows.append([G('✅ تأیید', f'a:ok:{code}'), R('❌ رد', f'a:no:{code}')])
    if o['status'] in ('approved', 'processing'):
        rows.append([B('⏳ در حال انجام', f'a:proc:{code}'), G('🚀 ارسال شد', f'a:done:{code}')])
        rows.append([R('↩️ لغو و برگشت به کیف پول', f'a:refund:{code}')])
    if o['status'] in OPEN:
        rows.append([R('✖️ لغو سفارش', f'a:kill:{code}')])
    rows.append([N('💬 پیام به کاربر', f"reply:{o['user_id']}"), N('🛠 پنل', 'adm:home')])
    return kb(*rows)


async def admin_home(update, context):
    STATES.pop(update.effective_user.id, None)
    n = lambda sql: q1(sql)['n']
    review = n("SELECT COUNT(*) n FROM orders WHERE status='review'")
    ready = n("SELECT COUNT(*) n FROM orders WHERE status IN ('approved','processing')")
    wd = n("SELECT COUNT(*) n FROM withdrawals WHERE status='pending'")
    is_open = setting('shop_open') == '1'
    # هر ردیف یک رنگ: سبز و آبی یکی‌درمیان؛ قرمز فقط برای بستن فروشگاه، خاکستری فقط برای برگشت
    shop_btn = R('⏸ بستن فروشگاه', 'adm:toggle:shop_open') if is_open else G('▶️ باز کردن فروشگاه', 'adm:toggle:shop_open')
    auto = setting('auto_rate') == '1'
    stamp = setting('rate_time')
    rate_info = ''
    if auto:
        rate_info = '\nنرخ خودکار: ' + (f"🟢 آخرین دریافت {fa(parse_dt(stamp).astimezone(timezone(timedelta(hours=3, minutes=30))).strftime('%H:%M'))}" if stamp else '⏳ هنوز دریافت نشده')
    await show(update, f"<b>🛠 پنل مدیریت AstrShop</b>\n\nفروشگاه: {'🟢 باز' if is_open else '🔴 بسته'}{rate_info}",
               kb([G(f'📥 رسیدها ({fa(review)})', 'adm:list:review'), G(f'🚚 آماده ارسال ({fa(ready)})', 'adm:list:ready')],
                  [B(f'💸 برداشت‌ها ({fa(wd)})', 'adm:wd'), B('📊 آمار فروش', 'adm:stats')],
                  [G(f"⭐️ قیمت فروش: {fa(num_setting('star_price'))}", 'adm:ask:set:star_price'),
                   G(f"💰 قیمت خرید: {fa(num_setting('star_buy_price'))}", 'adm:ask:set:star_buy_price')],
                  [B(f"💵 نرخ تتر: {fa(num_setting('usd_rate')) if num_setting('usd_rate') else 'دستی'}", 'adm:ask:set:usd_rate'),
                   B(f"📈 سود: {fa(num_setting('profit_percent'))}٪", 'adm:ask:set:profit_percent')],
                  [B('🔄 نرخ خودکار: روشن' if auto else '✋ نرخ خودکار: خاموش', 'adm:toggle:auto_rate')],
                  [B('🔎 جستجوی سفارش', 'adm:ask:search'), B('👥 مدیریت کاربر', 'adm:ask:user')],
                  [G('➕ افزودن گیفت', 'adm:ask:gift_name'), G('🎁 مدیریت گیفت‌ها', 'adm:gifts')],
                  [B('🏷 ساخت کد تخفیف', 'adm:ask:coupon_code'), B('📋 کدهای تخفیف', 'adm:coupons')],
                  [G('⚙️ تنظیمات', 'adm:settings'), G('📣 پیام همگانی', 'adm:ask:broadcast')],
                  [B('💾 بکاپ', 'adm:backup')],
                  [shop_btn],
                  [N('🏠 منوی اصلی', 'home')]))


SETTING_FIELDS = {'usd_rate': '💵 نرخ تتر', 'profit_percent': '📈 درصد سود', 'star_price': '⭐️ قیمت فروش استارز', 'star_buy_price': '💰 قیمت خرید استارز',
                  'fee_percent': '🧮 درصد کارمزد', 'order_minutes': '⏱ مهلت پرداخت (دقیقه)', 'gram_price': '💎 قیمت گرام'}


async def admin_settings(update, context):
    lines = ['<b>⚙️ تنظیمات</b>', ''] + [f'{label}: {fa(f"{num_setting(k):,}")}' for k, label in SETTING_FIELDS.items()]
    lines.append(f"💳 کارت: <code>{setting('payment_card') or '—'}</code> {esc(setting('payment_name'))}")
    gram = setting('gram_enabled') == '1'
    rows = [[B(label, f'adm:ask:set:{k}')] for k, label in SETTING_FIELDS.items()]
    lines.append(f"📣 کانال گزارش: {esc(setting('report_channel')) or '—'}")
    rows += [[G('💳 اطلاعات کارت', 'adm:ask:card')], [B('📣 کانال گزارش خرید', 'adm:ask:channel')],
             [R('💎 خاموش کردن گرام', 'adm:toggle:gram_enabled') if gram else G('💎 روشن کردن گرام', 'adm:toggle:gram_enabled')],
             back('adm:home')]
    await show(update, '\n'.join(lines), kb(*rows))


HOME_FIELDS = ('star_price', 'star_buy_price', 'usd_rate', 'profit_percent')

PROMPTS = {'channel': '📣 اول ربات رو ادمین کانال کن، بعد آیدی کانال رو بفرست (مثل @mychannel).\nبرای خاموش کردن بنویس: حذف',
           'search': '🔎 کد سفارش یا آیدی عددی کاربر:', 'user': '👥 آیدی عددی یا @username کاربر:',
           'gift_name': '🎁 اسم گیفت (با ایموجی):', 'coupon_code': '🏷 کد تخفیف (۳ تا ۲۴ حرف/عدد انگلیسی):',
           'broadcast': '📣 پیام (متن یا عکس) رو بفرست:', 'card': '💳 شماره کارت ۱۶ رقمی (برای حذف بنویس: حذف):'}


async def admin_callback(update, context, parts):
    uid = update.effective_user.id
    action = parts[0]
    if action == 'home':
        await admin_home(update, context)
    elif action == 'list':
        cond = "status='review'" if parts[1] == 'review' else "status IN ('approved','processing')"
        rows = qa(f'SELECT * FROM orders WHERE {cond} ORDER BY id LIMIT 20')
        if not rows:
            return await show(update, '✨ همه‌چی انجام شده!', kb(back('adm:home')))
        await show(update, 'کدوم سفارش؟', kb(*[[B(f"{o['product_name']} · {o['code']}", f"adm:order:{o['code']}")] for o in rows], back('adm:home')))
    elif action == 'order':
        o = get_order(parts[1])
        if not o:
            return
        if o['status'] == 'review' and o['receipt_file_id']:
            await send_receipt(context, o)
        else:
            await show(update, f'{user_line(o)}\n\n{order_text(o)}', admin_order_kb(o))
    elif action == 'stats':
        def total(since=''):
            return q1("SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM orders WHERE status='completed' "
                      "AND product_type!='topup' AND created_at>=?", since)
        t, d, w = total(), total((now() - timedelta(days=1)).isoformat()), total((now() - timedelta(days=7)).isoformat())
        u = q1('SELECT COUNT(*) n, COALESCE(SUM(balance),0) s FROM users')
        sales = q1('SELECT COALESCE(SUM(stars),0) s FROM star_sales')['s']
        await show(update, f"<b>📊 آمار فروش</b>\n\n👥 کاربران: {fa(u['n'])}\n👛 موجودی کیف پول‌ها: {money(u['s'])}\n\n"
                           f"🕐 ۲۴ ساعت: {fa(d['n'])} سفارش · {money(d['s'])}\n📅 ۷ روز: {fa(w['n'])} سفارش · {money(w['s'])}\n"
                           f"🏆 کل: {fa(t['n'])} سفارش · {money(t['s'])}\n⭐️ استارز خریده‌شده از کاربران: {fa(sales)}", kb(back('adm:home')))
    elif action == 'settings':
        await admin_settings(update, context)
    elif action == 'toggle':
        key = parts[1]
        if key in ('shop_open', 'gram_enabled'):
            set_setting(key, '0' if setting(key) == '1' else '1')
        if key == 'auto_rate':
            on = setting(key) != '1'
            set_setting(key, '1' if on else '0')
            if on:
                set_setting('last_auto_rate', 0)
                set_setting('rate_time', '')
                await refresh_rate(context)
        await (admin_home if key in ('shop_open', 'auto_rate') else admin_settings)(update, context)
    elif action == 'ask':
        step = parts[1]
        if step == 'set':
            STATES[uid] = {'step': 'set', 'key': parts[2]}
            hint = {'star_price': '\n(قیمتی که مشتری برای هر استارز به تو می‌ده، تومان)',
                    'star_buy_price': '\n(قیمتی که تو برای هر استارز به کاربر می‌دی، تومان؛ صفر = غیرفعال)',
                    'usd_rate': '\n(قیمت امروز تتر به تومان؛ با وارد کردنش قیمت استارز خودکار حساب می‌شه. صفر = دستی)'}.get(parts[2], '')
            if num_setting('usd_rate') and parts[2] == 'star_price':
                hint += '\n⚠️ با وارد کردن قیمت دستی، محاسبه خودکار خاموش می‌شه.'
            if num_setting('usd_rate') and parts[2] == 'star_buy_price':
                hint += '\n(محاسبه خودکار روشنه: صفر = غیرفعال، هر عدد دیگه = فعال با قیمت خودکار)'
            cancel_to = 'adm:home' if parts[2] in HOME_FIELDS else 'adm:settings'
            return await show(update, f'{SETTING_FIELDS[parts[2]]}{hint}\nعدد جدید رو بفرست:', kb([R('✖️ لغو', cancel_to)]))
        STATES[uid] = {'step': step}
        await show(update, PROMPTS[step], kb([R('✖️ لغو', 'adm:home')]))
    elif action == 'gifts':
        rows = qa('SELECT * FROM gifts WHERE deleted=0 ORDER BY id')
        await show(update, '🎁 گیفت رو انتخاب کن:', kb(*[[(B if g['active'] else N)(f"{'🟢' if g['active'] else '⚪️'} {g['name']}", f"adm:gift:{g['id']}")] for g in rows], back('adm:home')))
    elif action in ('gift', 'gtoggle', 'gdel'):
        gid = int(parts[1])
        if action == 'gtoggle':
            run('UPDATE gifts SET active=1-active WHERE id=?', gid)
        if action == 'gdel':
            run('UPDATE gifts SET deleted=1, active=0 WHERE id=?', gid)
            return await admin_callback(update, context, ['gifts'])
        g = q1('SELECT * FROM gifts WHERE id=?', gid)
        await show(update, f"<b>{esc(g['name'])}</b>\n⭐️ {fa(g['stars']) if g['stars'] else '—'}\n💵 {money(gift_toman(g))}\nوضعیت: {'🟢 فعال' if g['active'] else '⚪️ غیرفعال'}",
                   kb([R('⛔ غیرفعال', f'adm:gtoggle:{gid}') if g['active'] else G('✅ فعال', f'adm:gtoggle:{gid}'), B('✏️ قیمت (استارز)', f'adm:ask_gift:{gid}')],
                      [R('🗑 حذف', f'adm:gdel:{gid}')], back('adm:gifts')))
    elif action == 'ask_gift':
        STATES[uid] = {'step': 'gift_edit', 'id': int(parts[1])}
        await show(update, '⭐️ قیمت جدید به استارز:', kb([R('✖️ لغو', 'adm:gifts')]))
    elif action in ('coupons', 'ctoggle'):
        if action == 'ctoggle':
            run('UPDATE coupons SET active=1-active WHERE code=?', parts[1])
        rows = qa('SELECT * FROM coupons ORDER BY created_at DESC LIMIT 20')
        text = '<b>📋 کدهای تخفیف</b>\n(برای روشن/خاموش کردن بزن)\n\n' + ('\n'.join(
            f"<code>{x['code']}</code> · {fa(x['percent'])}٪ · {CATS.get(x['category'])} · {fa(x['used'])}/{fa(x['max_uses']) if x['max_uses'] else '∞'}" for x in rows) or 'هنوز کدی نیست.')
        await show(update, text, kb(*[[(G if x['active'] else R)(f"{'🟢' if x['active'] else '🔴'} {x['code']}", f"adm:ctoggle:{x['code']}")] for x in rows], back('adm:home')))
    elif action == 'ccat':
        st = STATES.get(uid, {})
        if st.get('step') != 'coupon_category':
            return
        run('INSERT INTO coupons(code,percent,category,max_uses,created_at) VALUES(?,?,?,?,?)', st['code'], st['percent'], parts[1], st['max'], now().isoformat())
        STATES.pop(uid)
        await show(update, f"✅ کد <code>{st['code']}</code> ساخته شد.", kb(back('adm:home')))
    elif action == 'gcat':
        st = STATES.get(uid, {})
        if st.get('step') != 'gift_category':
            return
        run('INSERT INTO gifts(name,category,price,stars) VALUES(?,?,0,?)', st['name'], parts[1], st['stars'])
        STATES.pop(uid)
        await show(update, f"✅ گیفت «{esc(st['name'])}» اضافه شد.", kb([G('➕ یکی دیگه', 'adm:ask:gift_name')], back('adm:home')))
    elif action == 'wd':
        rows = qa("SELECT * FROM withdrawals WHERE status='pending' ORDER BY id LIMIT 10")
        if not rows:
            return await show(update, '✨ درخواست برداشتی نداریم.', kb(back('adm:home')))
        w = rows[0]
        await show(update, f"<b>💸 درخواست برداشت</b> ({fa(len(rows))})\n\n👤 <code>{w['user_id']}</code>\n💵 {money(w['amount'])}\n💳 <code>{w['card']}</code>",
                   kb([G('✅ واریز کردم', f"adm:wdok:{w['id']}"), R('❌ رد و برگشت وجه', f"adm:wdno:{w['id']}")], back('adm:home')))
    elif action in ('wdok', 'wdno'):
        w = q1('SELECT * FROM withdrawals WHERE id=?', int(parts[1]))
        new = 'paid' if action == 'wdok' else 'rejected'
        if w and run("UPDATE withdrawals SET status=? WHERE id=? AND status='pending'", new, w['id']):
            if new == 'rejected':
                add_balance(w['user_id'], w['amount'])
            await send(context, w['user_id'], f"{'✅ برداشتت واریز شد' if new == 'paid' else '❌ برداشت رد شد و مبلغ به کیف پول برگشت'}: {money(w['amount'])}")
        await admin_callback(update, context, ['wd'])
    elif action == 'block':
        target = int(parts[1])
        run('UPDATE users SET blocked=1-blocked WHERE user_id=?', target)
        await user_card(update, context, target)
    elif action == 'bal':
        STATES[uid] = {'step': 'balance', 'target': int(parts[1])}
        await show(update, '👛 مبلغ تغییر موجودی رو بفرست (برای کم کردن با منفی، مثل -50000):', kb([R('✖️ لغو', 'adm:home')]))
    elif action == 'backup':
        tmp = BASE_DIR / 'backup.sqlite3'
        src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(tmp)
        src.backup(dst)
        src.close()
        dst.close()
        with open(tmp, 'rb') as f:
            await context.bot.send_document(uid, f, filename=f"backup-{now():%Y%m%d-%H%M}.sqlite3", caption='💾 بکاپ دیتابیس')
        tmp.unlink()
    elif action == 'bsend':
        st = STATES.pop(uid, {})
        if st.get('step') != 'broadcast_ok':
            return
        await show(update, '📣 ارسال شروع شد...')
        context.application.create_task(broadcast(context, uid, st['chat'], st['msg']))


async def broadcast(context, admin_id, chat_id, message_id):
    ok = fail = 0
    for r in qa('SELECT user_id FROM users WHERE blocked=0'):
        try:
            await context.bot.copy_message(r['user_id'], chat_id, message_id)
            ok += 1
        except RetryAfter as e:
            wait = e.retry_after
            await asyncio.sleep((wait.total_seconds() if hasattr(wait, 'total_seconds') else wait) + 1)
            fail += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await send(context, admin_id, f'📣 تموم شد.\n✅ موفق: {fa(ok)}\n❌ ناموفق: {fa(fail)}')


async def user_card(update, context, target):
    u = q1('SELECT * FROM users WHERE user_id=?', target)
    if not u:
        return await show(update, '🤷 کاربر پیدا نشد.', kb(back('adm:home')))
    n = q1('SELECT COUNT(*) n FROM orders WHERE user_id=?', target)['n']
    await show(update, f"<b>👤 {esc(u['first_name'])}</b> {('@' + esc(u['username'])) if u['username'] else ''}\n🆔 <code>{target}</code>\n"
                       f"👛 {money(u['balance'])}\n📦 {fa(n)} سفارش\n{'⛔ مسدود' if u['blocked'] else '🟢 فعال'}",
               kb([G('👛 تغییر موجودی', f'adm:bal:{target}'), N('💬 پیام', f'reply:{target}')],
                  [G('✅ رفع مسدودی', f'adm:block:{target}') if u['blocked'] else R('⛔ مسدود کردن', f'adm:block:{target}')], back('adm:home')))


async def send_receipt(context, o):
    if not ADMIN_ID:
        return
    what = 'شارژ کیف پول' if o['product_type'] == 'topup' else 'رسید جدید'
    await context.bot.send_photo(ADMIN_ID, o['receipt_file_id'], parse_mode=ParseMode.HTML,
                                 caption=f"<b>🧾 {what}</b>\n{user_line(o)}\n\n{order_text(o)}\n\n⚠️ اول واریزی رو تو حساب بانکی چک کن.",
                                 reply_markup=admin_order_kb(o))


async def admin_action(update, context, action, code):
    q = update.callback_query
    o = get_order(code)
    if not o:
        return
    ok, msg, markup = False, '', kb([B('📦 سفارش‌های من', 'orders:all:0')], [N('🏠 بازگشت به منو', 'home')])
    if action == 'ok':
        if o['product_type'] == 'topup':
            ok = move(code, 'completed', ('review',))
            if ok:
                add_balance(o['user_id'], o['subtotal'])
                msg = f"<b>✅ کیف پولت شارژ شد</b>\n💵 {money(o['subtotal'])}"
        else:
            ok = move(code, 'approved', ('review',))
            msg = f"<b>پرداختت تأیید شد 🎉</b>\n\nمرسی از خریدت! سفارشت در حال تکمیله و به‌محض ارسال خبرت می‌کنیم 💙\n🔖 <code>{code}</code>"
    elif action == 'no':
        ok = move(code, 'rejected', ('review',))
        msg = f"<b>❌ رسید تأیید نشد</b>\nاگه اشتباهی شده به پشتیبانی پیام بده.\n🔖 <code>{code}</code>"
        markup = kb([support_btn()], back())
    elif action == 'proc':
        ok = move(code, 'processing', ('approved',))
        msg = f"<b>⏳ سفارشت در حال انجامه</b>\n🔖 <code>{code}</code>"
    elif action == 'done':
        ok = move(code, 'completed', ('approved', 'processing'))
        target = f" برای {esc(o['recipient'])}" if o['recipient'] else ''
        msg = f"<b>سفارش تکمیل شد ✨</b>\n\n{esc(o['product_name'])}{target} ارسال شد. نوش جونت ⭐️"
    elif action == 'refund':
        ok = move(code, 'cancelled', ('approved', 'processing'))
        if ok:
            add_balance(o['user_id'], o['total'])
            msg = f"<b>↩️ سفارش لغو شد</b>\n{money(o['total'])} به کیف پولت برگشت.\n🔖 <code>{code}</code>"
    elif action == 'kill':
        ok = move(code, 'cancelled', OPEN)
        msg = f"<b>❌ سفارش توسط پشتیبانی لغو شد</b>\n🔖 <code>{code}</code>"
    if not ok:
        return await q.message.reply_text('⚠️ وضعیت این سفارش قبلاً تغییر کرده.')
    if action in ('no', 'refund', 'kill'):
        release_coupon(o)
    stop_timer(context, code)
    await send(context, o['user_id'], msg, markup)
    if action == 'done':
        await post_report(context, o)
    o = get_order(code)
    try:
        await q.edit_message_reply_markup(reply_markup=admin_order_kb(o))
    except BadRequest:
        pass
    await q.message.reply_text(f"{code}: {STATUS[o['status']]}")


# ───────────────────────── دکمه‌ها ─────────────────────────
async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    u = q.from_user
    data = q.data or ''
    cmd, _, arg = data.partition(':')
    row = ensure_user(u)
    if row['blocked'] and not is_admin(u):
        return await q.answer('⛔ دسترسی شما مسدود شده.', show_alert=True)

    # دکمه‌هایی که فقط پیام بالای صفحه نشان می‌دهند
    if cmd == 'noop':
        return await q.answer()
    if cmd == 'timer':
        o = get_order(arg)
        if o and o['user_id'] == u.id:
            return await q.answer(f'⏳ زمان باقی‌مانده: {clock(remaining(o))}', show_alert=True)
        return await q.answer()
    if setting('shop_open') != '1' and not is_admin(u) and cmd in ('stars', 'buy', 'gifts', 'cat', 'gift', 'gram', 'gramq', 'pay', 'topup', 'sellq', 'reorder'):
        return await q.answer('⏸ فروشگاه موقتاً بسته است.', show_alert=True)
    await q.answer()
    if q.message and cmd != 'receipt':
        detach_timer(context, q.message)

    if cmd in ('adm', 'a', 'reply'):
        if not is_admin(u):
            return
        if cmd == 'adm':
            return await admin_callback(update, context, arg.split(':'))
        if cmd == 'a':
            return await admin_action(update, context, *arg.split(':'))
        STATES[u.id] = {'step': 'reply', 'target': int(arg)}
        return await q.message.reply_text('✍️ پاسخت رو بنویس:', reply_markup=kb([R('✖️ لغو', 'adm:home')]))

    st = STATES.get(u.id, {})
    if cmd == 'home':
        await home(update, context)
    elif cmd == 'stars':
        STATES.pop(u.id, None)
        await stars_menu(update, context)
    elif cmd == 'buy':
        if arg == 'custom':
            STATES[u.id] = {'step': 'stars_qty'}
            return await show(update, '✏️ چند استارز می‌خوای؟ (حداقل ۵۰)', kb([R('✖️ لغو', 'stars')]))
        n = int(arg)
        new_draft(u.id, u, 'stars', f'⭐️ {fa(n)} استارز', n, n * num_setting('star_price'))
        await confirm_screen(update, context)
    elif cmd == 'gifts':
        await gifts_menu(update, context)
    elif cmd == 'cat':
        await gift_list(update, context, arg)
    elif cmd == 'gift':
        g = q1('SELECT * FROM gifts WHERE id=? AND active=1 AND deleted=0', int(arg))
        if not g:
            return await show(update, '🙈 این گیفت الان موجود نیست.', kb(back('gifts')))
        new_draft(u.id, u, 'gift', g['name'], 1, gift_toman(g))
        await confirm_screen(update, context)
    elif cmd == 'gram' and setting('gram_enabled') == '1':
        await show(update, f"<b>💎 چند گرام؟</b>\nهر گرام: {money(num_setting('gram_price'))}",
                   kb([G('💎 ۱۰۰', 'gramq:100'), G('💎 ۵۰۰', 'gramq:500')], [G('💎 ۱۰۰۰', 'gramq:1000')], [B('✏️ مقدار دلخواه', 'gramq:custom')], back()))
    elif cmd == 'gramq' and setting('gram_enabled') == '1':
        if arg == 'custom':
            STATES[u.id] = {'step': 'gram_qty'}
            return await show(update, '✏️ چند گرام؟', kb([R('✖️ لغو', 'home')]))
        await ask_gram_wallet(update, context, int(arg))
    elif cmd == 'chg' and 'ptype' in st:
        st['step'] = 'wallet' if st['ptype'] == 'gram' else 'recipient'
        rows = [] if st['ptype'] == 'gram' else [[B('🙋 برای خودم', 'self')]]
        await show(update, '👛 آدرس ولت رو بفرست:' if st['ptype'] == 'gram' else '👤 آیدی گیرنده رو بفرست (مثلاً @username):',
                   kb(*rows, [N('🔙 بازگشت', 'draft')]))
    elif cmd == 'self' and 'ptype' in st:
        st['recipient'] = '@' + u.username if u.username else str(u.id)
        await confirm_screen(update, context)
    elif cmd == 'coupon' and 'ptype' in st:
        st['step'] = 'coupon'
        await show(update, '🏷 کد تخفیفت رو بفرست:', kb([N('🔙 بازگشت', 'draft')]))
    elif cmd == 'draft' and 'ptype' in st:
        await confirm_screen(update, context)
    elif cmd == 'draftcancel':
        STATES.pop(u.id, None)
        await show(update, '✖️ خرید لغو شد.', kb([N('🏠 بازگشت به منو', 'home')]))
    elif cmd == 'pay':
        await pay(update, context, arg)
    elif cmd in ('receipt', 'cancel', 'cancelyes', 'resume', 'status', 'reorder'):
        o = get_order(arg)
        if not o or o['user_id'] != u.id:
            return
        if o['status'] in OPEN and remaining(o) <= 0:
            return await expire(context, o)
        if cmd == 'reorder':
            if o['product_type'] == 'gram':
                return await ask_gram_wallet(update, context, o['quantity'])
            if o['product_type'] == 'stars':
                new_draft(u.id, u, 'stars', o['product_name'], o['quantity'], o['quantity'] * num_setting('star_price'), recipient=o['recipient'])
            elif o['product_type'] == 'gift':
                g = q1('SELECT * FROM gifts WHERE name=? AND active=1 AND deleted=0', o['product_name'])
                if not g:
                    return await gifts_menu(update, context)
                new_draft(u.id, u, 'gift', g['name'], 1, gift_toman(g), recipient=o['recipient'])
            else:
                return await wallet_menu(update, context)
            return await confirm_screen(update, context)
        if cmd == 'status':
            if o['status'] == 'review':
                await show(update, f"⏳ هنوز تأیید نشده. پشتیبانی داره بررسیش می‌کنه، یه کم صبر کن.\n\n{order_text(o)}",
                           kb([B('🔍 وضعیت سفارش', f'status:{arg}')], back()))
                last = context.user_data.get('ping_' + arg)
                if not last or now() - last > timedelta(minutes=5):
                    context.user_data['ping_' + arg] = now()
                    await notify_admin(context, f"🔔 کاربر پیگیر سفارشه\n{user_line(o)}\n\n{order_text(o)}", admin_order_kb(o))
                return
            return await order_view(update, context, o)
        if o['status'] not in OPEN:
            return await order_view(update, context, o)
        if cmd == 'resume':
            await open_payment(update, context, o)
        elif cmd == 'receipt':
            STATES[u.id] = {'step': 'receipt', 'code': arg}
            run("UPDATE orders SET status='awaiting_receipt' WHERE code=?", arg)
            await q.message.reply_text(f'📤 عکس رسید سفارش <code>{arg}</code> رو همین‌جا بفرست.', parse_mode=ParseMode.HTML,
                                       reply_markup=kb([R('❌ لغو خرید', f'cancel:{arg}')], [N('🔙 بازگشت', f'resume:{arg}')]))
        elif cmd == 'cancel':
            await show(update, f'🤔 سفارش <code>{arg}</code> لغو بشه؟\n⚠️ اگه واریز کردی لغو نکن؛ رسیدت رو بفرست.',
                       kb([R('✅ بله، لغو کن', f'cancelyes:{arg}')], [G('🔙 نه، ادامه پرداخت', f'resume:{arg}')]))
        elif cmd == 'cancelyes' and move(arg, 'cancelled', OPEN):
            release_coupon(o)
            stop_timer(context, arg)
            STATES.pop(u.id, None)
            await show(update, f'✖️ سفارش <code>{arg}</code> لغو شد.', kb([G('🔄 سفارش دوباره', f'reorder:{arg}')], [N('🏠 بازگشت به منو', 'home')]))
    elif cmd == 'orders':
        STATES.pop(u.id, None)
        flt, page = arg.split(':')
        await my_orders(update, context, flt, int(page))
    elif cmd == 'track':
        STATES[u.id] = {'step': 'track'}
        await show(update, '🔎 کد سفارش رو بفرست:', kb(back('orders:all:0')))
    elif cmd == 'wallet':
        STATES.pop(u.id, None)
        await wallet_menu(update, context)
    elif cmd == 'topup':
        STATES[u.id] = {'step': 'topup'}
        await show(update, '➕ چه مبلغی (تومان) شارژ کنیم؟ (حداقل ۱۰٬۰۰۰)', kb(back('wallet')))
    elif cmd == 'withdraw':
        if row['balance'] <= 0:
            return await show(update, '👛 موجودیت صفره.', kb([G('➕ شارژ', 'topup')], back('wallet')))
        STATES[u.id] = {'step': 'wd_amount'}
        await show(update, f"💸 چقدر برداشت می‌کنی؟\nموجودی: {money(row['balance'])}", kb(back('wallet')))
    elif cmd == 'sell':
        STATES.pop(u.id, None)
        await sell_menu(update, context)
    elif cmd == 'sellq':
        if arg == 'custom':
            STATES[u.id] = {'step': 'sell_qty'}
            return await show(update, '✏️ چند استارز می‌فروشی؟ (۵۰ تا ۱۰٬۰۰۰)', kb(back('sell')))
        await sell_invoice(update, context, int(arg))
    elif cmd == 'support':
        STATES[u.id] = {'step': 'support'}
        await show(update, '🎧 پیامت رو بنویس (متن یا عکس)، می‌رسه به پشتیبانی.', kb([support_btn()], back()))
    else:
        await home(update, context)


async def ask_gram_wallet(update, context, qty):
    st = new_draft(update.effective_user.id, update.effective_user, 'gram', f'💎 {fa(qty)} گرام', qty, qty * num_setting('gram_price'))
    st['step'] = 'wallet'
    await show(update, '👛 آدرس ولت مقصد رو بفرست:', kb([R('✖️ لغو', 'draftcancel')]))


# ───────────────────────── پیام‌ها ─────────────────────────
async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, u = update.message, update.effective_user
    if not msg:
        return
    row = ensure_user(u)
    if row['blocked'] and not is_admin(u):
        return
    text = (msg.text or '').strip().translate(EN)
    number = text.replace(',', '').replace('٬', '')
    st = STATES.get(u.id)
    reply = lambda t, m=None: msg.reply_text(t, parse_mode=ParseMode.HTML, reply_markup=m)

    # رسید بعد از ری‌استارت ربات هم دریافت شود
    if not st and msg.photo:
        waiting = qa("SELECT code FROM orders WHERE user_id=? AND status='awaiting_receipt'", u.id)
        if len(waiting) == 1:
            st = STATES[u.id] = {'step': 'receipt', 'code': waiting[0]['code']}
    if not st:
        return await home(update, context)
    step = st['step']

    if step in ('stars_qty', 'gram_qty', 'sell_qty', 'topup', 'wd_amount'):
        if not number.isdecimal():
            return await reply('🔢 لطفاً فقط عدد بفرست.')
        n = int(number)
        if step == 'stars_qty':
            if not 50 <= n <= 1000000:
                return await reply('⭐️ تعداد باید بین ۵۰ تا ۱٬۰۰۰٬۰۰۰ باشه.')
            new_draft(u.id, u, 'stars', f'⭐️ {fa(n)} استارز', n, n * num_setting('star_price'))
            return await confirm_screen(update, context)
        if step == 'gram_qty':
            if not 1 <= n <= 1000000:
                return await reply('💎 تعداد معتبر نیست.')
            return await ask_gram_wallet(update, context, n)
        if step == 'sell_qty':
            if not 50 <= n <= 10000:
                return await reply('⭐️ بین ۵۰ تا ۱۰٬۰۰۰ بفرست.')
            STATES.pop(u.id)
            return await sell_invoice(update, context, n)
        if step == 'topup':
            if not 10000 <= n <= 100000000:
                return await reply('💵 مبلغ بین ۱۰٬۰۰۰ تا ۱۰۰٬۰۰۰٬۰۰۰ تومان.')
            new = {'code': make_code(), 'ptype': 'topup', 'name': '👛 شارژ کیف پول', 'qty': 1, 'recipient': '', 'wallet': '',
                   'subtotal': n, 'discount': 0, 'fee': 0, 'total': n, 'coupon': ''}
            insert_order(u, new, 'awaiting_payment')
            STATES.pop(u.id)
            return await open_payment(update, context, get_order(new['code']))
        if not 0 < n <= row['balance']:
            return await reply(f"👛 حداکثر {money(row['balance'])}")
        st.update(step='wd_card', amount=n)
        return await reply('💳 شماره کارت ۱۶ رقمی خودت:')
    if step == 'wd_card':
        card = re.sub(r'[\s-]', '', text)
        if not re.fullmatch(r'[0-9]{16}', card):
            return await reply('💳 شماره کارت باید ۱۶ رقم باشه.')
        STATES.pop(u.id)
        if not add_balance(u.id, -st['amount']):
            return await reply('👛 موجودی کافی نیست.')
        run("INSERT INTO withdrawals(user_id,amount,card,status,created_at) VALUES(?,?,?,'pending',?)", u.id, st['amount'], card, now().isoformat())
        await reply(f"✅ درخواست برداشت {money(st['amount'])} ثبت شد.", kb(back('wallet')))
        return await notify_admin(context, f"💸 درخواست برداشت جدید: {money(st['amount'])}", kb([B('مشاهده', 'adm:wd')]))
    if step == 'recipient':
        if not re.fullmatch(r'@?[A-Za-z0-9_]{4,32}', text):
            return await reply('👤 آیدی معتبر بفرست، مثل @username')
        st['recipient'] = text if text.startswith('@') or text.isdigit() else '@' + text
        return await confirm_screen(update, context)
    if step == 'wallet':
        if not re.fullmatch(r'[A-Za-z0-9_\-:]{12,160}', text):
            return await reply('👛 آدرس ولت معتبر نیست.')
        st['wallet'] = text
        return await confirm_screen(update, context)
    if step == 'coupon':
        if not valid_coupon(text.upper(), st['ptype']):
            return await reply('❌ کد معتبر نیست یا برای این محصول کار نمی‌کنه.', kb([N('🔙 بازگشت', 'draft')]))
        st['coupon'] = text.upper()
        return await confirm_screen(update, context)
    if step == 'confirm':
        return await confirm_screen(update, context)
    if step == 'track':
        o = q1('SELECT * FROM orders WHERE code=? AND user_id=?', text.upper(), u.id)
        if not o:
            return await reply('🤷 سفارشی با این کد نداری.', kb(back('orders:all:0')))
        STATES.pop(u.id)
        return await order_view(update, context, o)
    if step == 'receipt':
        if not msg.photo:
            return await reply('🖼 لطفاً رسید رو به‌صورت عکس بفرست.', kb([R('❌ لغو خرید', f"cancel:{st['code']}")]))
        o = get_order(st['code'])
        STATES.pop(u.id)
        if not o or o['user_id'] != u.id:
            return
        if o['status'] in OPEN and remaining(o) <= 0:
            return await expire(context, o)
        if not move(o['code'], 'review', OPEN):
            return await reply('⚠️ این سفارش دیگه رسید قبول نمی‌کنه.', kb([support_btn()], back()))
        run('UPDATE orders SET receipt_file_id=? WHERE code=?', msg.photo[-1].file_id, o['code'])
        stop_timer(context, o['code'])
        try:
            await context.bot.edit_message_reply_markup(o['timer_chat_id'], o['timer_message_id'], reply_markup=None)
        except Exception:
            pass
        await reply(f"<b>رسیدت رسید ✅</b>\n\nبرای پشتیبانی ارسال شد. اگه تأیید بشه همین‌جا بهت خبر می‌دیم.\n🔖 کد سفارش: <code>{o['code']}</code>",
                    kb([B('🔍 وضعیت سفارش', f"status:{o['code']}")], back()))
        return await send_receipt(context, get_order(o['code']))
    if step == 'support':
        STATES.pop(u.id)
        head = f"<b>🎧 پیام پشتیبانی</b>\n👤 @{esc(u.username or '—')} | <code>{u.id}</code>"
        markup = kb([B('💬 پاسخ', f'reply:{u.id}')])
        if not ADMIN_ID:
            return await reply(f'به @{SUPPORT_USERNAME} پیام بده.')
        await notify_admin(context, head, markup)
        await context.bot.copy_message(ADMIN_ID, msg.chat_id, msg.message_id)
        return await reply('✅ پیامت رسید؛ زود جواب می‌دیم.', kb(back()))

    if not is_admin(u):
        return
    cancel = kb([R('✖️ لغو', 'adm:home')])
    if step == 'reply':
        STATES.pop(u.id)
        try:
            await context.bot.send_message(st['target'], '💬 پاسخ پشتیبانی:')
            await context.bot.copy_message(st['target'], msg.chat_id, msg.message_id)
        except Exception:
            return await reply('❌ ارسال نشد (شاید ربات رو بلاک کرده).')
        return await reply('✅ ارسال شد.', kb(back('adm:home')))
    if step in ('broadcast', 'broadcast_ok'):
        st.update(step='broadcast_ok', chat=msg.chat_id, msg=msg.message_id)
        return await reply('📣 همین پیام برای همه ارسال بشه؟', kb([G('✅ ارسال', 'adm:bsend'), R('✖️ لغو', 'adm:home')]))
    if step == 'search':
        STATES.pop(u.id)
        rows = qa('SELECT * FROM orders WHERE code=? OR user_id=? ORDER BY id DESC LIMIT 10', text.upper(), int(text) if text.isdecimal() and len(text) < 18 else -1)
        if not rows:
            return await reply('🤷 پیدا نشد.', kb(back('adm:home')))
        return await reply('نتیجه:', kb(*[[B(f"{o['product_name']} · {o['code']}", f"adm:order:{o['code']}")] for o in rows], back('adm:home')))
    if step == 'user':
        r = q1('SELECT user_id FROM users WHERE user_id=? OR LOWER(username)=?',
               int(text) if text.isdecimal() and len(text) < 18 else -1, text.lstrip('@').lower() or '-')
        STATES.pop(u.id)
        return await user_card(update, context, r['user_id'] if r else -1)
    if step == 'balance':
        if not re.fullmatch(r'-?[0-9]{1,10}', number):
            return await reply('🔢 عدد معتبر بفرست.', cancel)
        if not add_balance(st['target'], int(number)):
            return await reply('⚠️ موجودی منفی می‌شه.', cancel)
        STATES.pop(u.id)
        await send(context, st['target'], f"👛 موجودی کیف پولت {money(abs(int(number)))} {'زیاد' if int(number) >= 0 else 'کم'} شد.")
        return await user_card(update, context, st['target'])
    if step == 'gift_name':
        if not 2 <= len(msg.text or '') <= 40:
            return await reply('اسم باید ۲ تا ۴۰ حرف باشه.', cancel)
        st.update(step='gift_stars', name=msg.text.strip())
        return await reply('⭐️ قیمت به استارز:', cancel)
    if step in ('gift_stars', 'gift_edit'):
        if not number.isdecimal() or not 1 <= int(number) <= 1000000:
            return await reply('🔢 عدد معتبر بفرست.', cancel)
        if step == 'gift_edit':
            run('UPDATE gifts SET stars=? WHERE id=?', int(number), st['id'])
            STATES.pop(u.id)
            return await reply('✅ ذخیره شد.', kb(back('adm:gifts')))
        st.update(step='gift_category', stars=int(number))
        return await reply('دسته رو انتخاب کن:', kb([B('🎁 عادی', 'adm:gcat:normal'), G('🎉 مناسبتی', 'adm:gcat:special')]))
    if step == 'coupon_code':
        code = text.upper()
        if not re.fullmatch(r'[A-Z0-9_-]{3,24}', code) or q1('SELECT 1 FROM coupons WHERE code=?', code):
            return await reply('❌ کد نامعتبر یا تکراریه.', cancel)
        st.update(step='coupon_percent', code=code)
        return await reply('چند درصد؟ (۱ تا ۹۰)', cancel)
    if step == 'coupon_percent':
        if not number.isdecimal() or not 1 <= int(number) <= 90:
            return await reply('بین ۱ تا ۹۰.', cancel)
        st.update(step='coupon_max', percent=int(number))
        return await reply('حداکثر دفعات استفاده؟ (۰ = نامحدود)', cancel)
    if step == 'coupon_max':
        if not number.isdecimal():
            return await reply('🔢 عدد بفرست.', cancel)
        st.update(step='coupon_category', max=int(number))
        return await reply('برای کدوم محصول؟', kb(*[[B(v, f'adm:ccat:{k}')] for k, v in CATS.items()]))
    if step == 'set':
        key = st['key']
        limits = {'usd_rate': (0, 10**7), 'profit_percent': (0, 50), 'fee_percent': (0, 50), 'order_minutes': (1, 1440), 'star_buy_price': (0, 10**7)}
        lo, hi = limits.get(key, (1, 10**7))
        if not number.isdecimal() or not lo <= int(number) <= hi:
            return await reply(f'عدد بین {fa(lo)} و {fa(hi)} بفرست.', cancel)
        set_setting(key, int(number))
        if key == 'star_price':
            set_setting('usd_rate', 0)
        if key in ('star_price', 'usd_rate'):
            set_setting('auto_rate', '0')
        STATES.pop(u.id)
        return await (admin_home if key in HOME_FIELDS else admin_settings)(update, context)
    if step == 'channel':
        if text == 'حذف':
            set_setting('report_channel', '')
            STATES.pop(u.id)
            return await admin_settings(update, context)
        if not re.fullmatch(r'@[A-Za-z][A-Za-z0-9_]{3,31}|-100[0-9]{5,20}', text):
            return await reply('📣 آیدی کانال رو مثل @mychannel بفرست.', cancel)
        if not await send(context, text, '✅ گزارش خریدهای AstrShop از این به بعد اینجا ارسال می‌شه.'):
            return await reply('❌ نتونستم پیام بفرستم. ربات باید ادمین کانال با اجازه ارسال پیام باشه.', cancel)
        set_setting('report_channel', text)
        STATES.pop(u.id)
        return await admin_settings(update, context)
    if step == 'card':
        if text == 'حذف':
            set_setting('payment_card', '')
            set_setting('payment_name', '')
            STATES.pop(u.id)
            return await admin_settings(update, context)
        card = re.sub(r'[\s-]', '', text)
        if not re.fullmatch(r'[0-9]{16}', card):
            return await reply('💳 ۱۶ رقم بفرست.', cancel)
        st.update(step='card_name', card=card)
        return await reply('👤 نام صاحب کارت:', cancel)
    if step == 'card_name':
        set_setting('payment_card', st['card'])
        set_setting('payment_name', (msg.text or '').strip())
        STATES.pop(u.id)
        return await admin_settings(update, context)


async def on_error(update, context):
    log.error('handler error', exc_info=context.error)


RATE_URL = 'https://api.wallex.ir/v1/markets'


def fetch_usdt_toman():
    req = urllib.request.Request(RATE_URL, headers={'User-Agent': 'AstrShopBot'})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    rate = round(float(data['result']['symbols']['USDTTMN']['stats']['lastPrice']))
    if not 10000 <= rate <= 10**7:
        raise ValueError(f'نرخ نامعتبر: {rate}')
    return rate


async def refresh_rate(context):
    """هر ۵ دقیقه نرخ تتر را می‌گیرد؛ در صورت خطا آخرین نرخ می‌ماند."""
    if setting('auto_rate') != '1':
        return
    try:
        rate = await asyncio.to_thread(fetch_usdt_toman)
        if setting('auto_rate') != '1':
            return
        last = int(setting('last_auto_rate') or 0)
        if last and abs(rate - last) > last * 0.15:
            raise ValueError(f'جهش غیرعادی نرخ از {last} به {rate}. اگر درست است، نرخ خودکار را خاموش و دوباره روشن کن.')
        set_setting('usd_rate', rate)
        set_setting('last_auto_rate', rate)
        set_setting('rate_time', now().isoformat())
        context.bot_data.pop('rate_fails', None)
    except Exception as e:
        log.warning('rate: %s', e)
        fails = context.bot_data.get('rate_fails', 0) + 1
        context.bot_data['rate_fails'] = fails
        if fails == 3:  # حدود ۱۵ دقیقه خطای پشت‌سرهم؛ فقط یک بار خبر بده
            await notify_admin(context, f'⚠️ نرخ تتر به‌روز نمی‌شود و آخرین قیمت استفاده می‌شود.\n{esc(e)}')


async def watch_stop_file(context):
    if STOP_FILE.exists():
        log.info('stop.txt پیدا شد؛ ربات خاموش می‌شود.')
        context.application.stop_running()


async def post_init(app: Application):
    app.job_queue.run_repeating(watch_stop_file, interval=5, first=5)
    app.job_queue.run_repeating(refresh_rate, interval=300, first=1)
    for r in qa("SELECT code FROM orders WHERE status IN ('awaiting_payment','awaiting_receipt')"):
        schedule_timer(app, r['code'], first=2)


def build_app(token):
    app = Application.builder().token(token).post_init(post_init).build()
    private = filters.ChatType.PRIVATE
    for name, fn in [('start', start), ('menu', home), ('id', myid), ('cancel', cancel_cmd),
                     ('panel', panel_cmd), ('paysupport', paysupport)]:
        app.add_handler(CommandHandler(name, fn, filters=private))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, paid))
    app.add_handler(MessageHandler(private & (filters.TEXT | filters.PHOTO) & ~filters.COMMAND, message_handler))
    app.add_error_handler(on_error)
    return app


def main():
    if not BOT_TOKEN:
        raise SystemExit('BOT_TOKEN خالی است؛ آن را در فایل .env قرار بده.')
    if STOP_FILE.exists():
        raise SystemExit('ربات خاموش است؛ برای روشن کردن، فایل stop.txt را پاک کن.')
    init_db()
    log.info('AstrShop polling started')
    build_app(BOT_TOKEN).run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()
