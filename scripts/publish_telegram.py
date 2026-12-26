#!/usr/bin/env python3
"""انتشار تلگرام فرواردیار — روی GitHub Actions اجرا می‌شود (فقط کتابخانه‌ی استاندارد پایتون).

هر اجرا:
  ۱. پیام‌های تازه‌ی ربات را می‌خواند (getUpdates):
     - «‎/review@Forwardyarbot» در یک گروه ← همان گروه، گروه تأیید محتوا می‌شود
     - دکمه‌ی ✅ / ❌ زیر پیش‌نمایش ← تأیید یا رد پست
     - ریپلای متنی روی پیش‌نمایش ← درخواست اصلاح (رمزشده در state/feedback.jsonl برای Claude ثبت می‌شود)
  ۲. برای پست‌های تازه یا اصلاح‌شده‌ی content/posts پیش‌نمایش به گروه تأیید می‌فرستد
  ۳. پست‌های تأییدشده را سر ساعت publish_at در کانال منتشر می‌کند؛
     متن پست منتشرشده را فقط با config → telegram.edit_published (خواست کاربر) اصلاح می‌کند
  ۴. اینستاگرام:
     - mode = "manual": برای پست تأییدشده «بسته‌ی اینستاگرام» به گروه می‌فرستد
       (تصویرها به‌صورت فایل با کیفیت اصلی + کپشن آماده‌ی کپی + دکمه‌ی «گذاشتم») و دو ساعت پیش از زمانش یادآوری می‌کند
     - mode = "metricool": Claude پست تأییدشده را در Metricool زمان‌بندی می‌کند و در state/instagram.json می‌نویسد؛
       این‌جا فقط وضعیتش در پیام کنترل نشان داده می‌شود. اگر تا دو ساعت پیش از زمانش نسخه‌ی فعلی زمان‌بندی نشده بود،
       بسته‌ی دستی به‌عنوان پشتیبان فرستاده می‌شود
  این مخزن عمومی است: نام افراد، چت‌های خصوصی و متن بازخوردها به شکل خوانا در state و لاگ نوشته نمی‌شود.
  ۵. وضعیت را در state/telegram.json ذخیره می‌کند (workflow آن را commit می‌کند)
  ۶. بله و روبیکا (config → bale، rubika): پستی که در کانال تلگرام منتشر شد، همان موقع در کانال بله و روبیکا هم
     گذاشته می‌شود (متن ساده با لینک‌ها در خط جدا). بله: همان تصویر یا آلبوم یا ویدیو. روبیکا: mode = "text" فقط متن
     (سرور بارگذاری روبیکا از GitHub در دسترس نیست)، mode = "media" تصویرها و ویدیو. اگر پاسخ نرسید، دوباره فرستاده نمی‌شود.

متغیر محیطی: TELEGRAM_BOT_TOKEN، BALE_BOT_TOKEN و RUBIKA_BOT_TOKEN (از GitHub Secrets).
برای آزمون: TELEGRAM_API_BASE، BALE_API_BASE و RUBIKA_API_BASE.
"""
import base64
import datetime as dt
import glob
import hashlib
import html
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, 'config', 'publish.json')
STATE = os.path.join(ROOT, 'state', 'telegram.json')
FEEDBACK = os.path.join(ROOT, 'state', 'feedback.jsonl')
FEEDBACK_CERT = os.path.join(ROOT, 'config', 'feedback-cert.pem')  # کلید خصوصی‌اش در این مخزن نیست
BY_GROUP = 'گروه تأیید'  # به جای نام فرد
IG_STATE = os.path.join(ROOT, 'state', 'instagram.json')  # زمان‌بندی خودکار اینستاگرام؛ فقط Claude می‌نویسد
POSTS = os.path.join(ROOT, 'content', 'posts')
RUBIKA_HOST = os.path.join(ROOT, 'state', 'rubika-host.json')  # نتیجه‌ی رله‌ی هاست ایران؛ فقط host/rubika-relay.php می‌نویسد
TEHRAN = dt.timezone(dt.timedelta(hours=3, minutes=30))
PREVIEW_DAYS_AHEAD = 10      # پیش‌نمایش پست‌هایی که تا این چند روز آینده منتشر می‌شوند
EXPIRE_HOURS = 36            # پست تأییدنشده‌ای که این‌قدر از زمانش گذشته، دیگر منتشر نمی‌شود
IG_PACKAGES_PER_RUN = 3      # سقف بسته‌ی اینستاگرام در هر اجرا (محدودیت تعداد پیام تلگرام در گروه)
IG_REMIND_HOURS = 2          # یادآوری اینستاگرام این‌قدر پیش از زمان انتشار
IG_LATE_HOURS = 12           # بسته‌ی پستی که این‌قدر از زمان اینستاگرامش گذشته دیگر فرستاده نمی‌شود

TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
API = os.environ.get('TELEGRAM_API_BASE', 'https://api.telegram.org').rstrip('/')
DRY = os.environ.get('DRY_RUN') == '1'
BALE_TOKEN = os.environ.get('BALE_BOT_TOKEN', '').strip()
BALE_API = os.environ.get('BALE_API_BASE', 'https://tapi.bale.ai').rstrip('/')
RUBIKA_TOKEN = os.environ.get('RUBIKA_BOT_TOKEN', '').strip()
RUBIKA_API = os.environ.get('RUBIKA_API_BASE', 'https://botapi.rubika.ir/v3').rstrip('/')
EITAA_TOKEN = os.environ.get('EITAAYAR_TOKEN', '').strip()
EITAA_API = os.environ.get('EITAA_API_BASE', 'https://eitaayar.ir/api').rstrip('/')
BALE_LATE_HOURS = 48         # پستی که این‌قدر از انتشارش در تلگرام گذشته، دیگر به بله نمی‌رود
BALE_MAX_TRIES = 3           # خطای قطعی بله (پاسخ با ok=false) تا این چند اجرا دوباره امتحان می‌شود
BALE_RECHECK_MINUTES = 60    # بررسی ناموفق ربات و کانال بله حداکثر هر این‌قدر دقیقه دوباره


# ---------------------------------------------------------------- ابزارها
def log(*a):
    print(*a, flush=True)


def now():
    fake = os.environ.get('FAKE_NOW')  # فقط برای آزمون
    return dt.datetime.fromisoformat(fake).astimezone(dt.timezone.utc) if fake else dt.datetime.now(dt.timezone.utc)


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
FA_MONTHS = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور', 'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند']


def to_jalali(gy, gm, gd):
    """تبدیل میلادی به شمسی (الگوریتم استاندارد)."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + g_d_m[gm - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def fa_when(t):
    t = t.astimezone(TEHRAN)
    _, jm, jd = to_jalali(t.year, t.month, t.day)
    return f'{jd} {FA_MONTHS[jm - 1]} ساعت {t:%H:%M}'.translate(FA_DIGITS)


def parse_time(s):
    return dt.datetime.fromisoformat(s).astimezone(dt.timezone.utc)


# ---------------------------------------------------------------- Telegram API
class TgError(Exception):
    pass


class NotSent(TgError):
    """اتصال پیش از کامل رفتن درخواست قطع شد (URLError یعنی خطا در connect یا فرستادن بدنه، نه در گرفتن پاسخ)،
    پس چیزی منتشر نشده و اجرای بعدی می‌تواند دوباره بفرستد."""


MIME = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.mp4': 'video/mp4'}


def multipart(fields, files):
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out += [f'--{boundary}\r\n'.encode(), f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode(),
                (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)).encode('utf-8'), b'\r\n']
    for k, path in files.items():
        path, name = path if isinstance(path, tuple) else (path, os.path.basename(path))
        with open(path, 'rb') as f:
            data = f.read()
        out += [f'--{boundary}\r\n'.encode(),
                f'Content-Disposition: form-data; name="{k}"; filename="{name}"\r\n'.encode(),
                f'Content-Type: {MIME.get(os.path.splitext(name)[1].lower(), "application/octet-stream")}\r\n\r\n'.encode(),
                data, b'\r\n']
    out.append(f'--{boundary}--\r\n'.encode())
    return b''.join(out), f'multipart/form-data; boundary={boundary}'


def tg(method, params=None, files=None, quiet=False, once=False):
    """once: پس از خطای شبکه دوباره نفرست (پاسخ نرسیده یعنی شاید پیام رفته باشد)."""
    url = f'{API}/bot{TOKEN}/{method}'
    params = params or {}
    if files:
        body, ctype = multipart(params, files)
    else:
        body, ctype = json.dumps(params, ensure_ascii=False).encode('utf-8'), 'application/json'
    for attempt in range(4):
        req = urllib.request.Request(url, data=body, headers={'Content-Type': ctype})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            try:
                res = json.loads(e.read().decode('utf-8'))
            except Exception:
                res = {'ok': False, 'description': f'HTTP {e.code}'}
        except (OSError, ValueError, http.client.HTTPException) as e:  # URLError، timeout، قطع وسط پاسخ، پاسخ ناقص
            res = {'ok': False, 'description': f'network: {type(e).__name__}'}
            if once:
                break
            time.sleep(3 * (attempt + 1))
            continue
        if res.get('ok'):
            return res['result']
        retry = (res.get('parameters') or {}).get('retry_after')
        if retry and attempt < 3:
            time.sleep(min(int(retry), 30) + 1)
            continue
        break
    if quiet:  # خطا نادیده گرفته می‌شود ولی در لاگ Actions می‌ماند (بی‌توکن)
        log(f'{method} failed (ignored): {res.get("description", "unknown error")}')
        return None
    # توکن هرگز در پیام خطا نمی‌آید
    raise TgError(f'{method}: {res.get("description", "unknown error")}')


class BaleUnknown(Exception):
    """پاسخ بله نرسید؛ معلوم نیست پیام رفته یا نه، پس دوباره فرستاده نمی‌شود (پست تکراری در کانال)."""


def bale(method, params=None, files=None):
    """فراخوانی API ربات بله (سازگار با Bot API تلگرام: tapi.bale.ai/bot{token}/{method}). یک بار، بی تلاش دوباره."""
    url = f'{BALE_API}/bot{BALE_TOKEN}/{method}'
    params = params or {}
    if files:
        body, ctype = multipart(params, files)
    else:
        body, ctype = json.dumps(params, ensure_ascii=False).encode('utf-8'), 'application/json'
    req = urllib.request.Request(url, data=body, headers={'Content-Type': ctype})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            res = json.loads(e.read().decode('utf-8'))
        except Exception:
            res = {'ok': False, 'description': f'HTTP {e.code}'}
    except urllib.error.URLError as e:
        raise NotSent(f'{method}: network: {type(e.reason).__name__}')
    except (OSError, ValueError, http.client.HTTPException) as e:
        # توکن در نشانی است؛ فقط نوع خطا گزارش می‌شود
        raise BaleUnknown(f'{method}: network: {type(e).__name__}')
    if res.get('ok'):
        return res.get('result')
    raise TgError(f'{method}: {res.get("error_code", "")} {res.get("description", "unknown error")}'.replace(':  ', ': '))


def bale_text(text):
    """متن HTML تلگرام ← متن ساده برای بله: لینک‌ها «عنوان: نشانی» هر کدام در یک خط."""
    t = re.sub(r'</a>\s*\|\s*<a', '</a>\n<a', text)
    t = re.sub(r'<a\s+href="([^"]*)"[^>]*>(.*?)</a>',
               lambda m: f'{m.group(2)}: {m.group(1)}' if m.group(1) else m.group(2), t, flags=re.S)
    t = re.sub(r'<[^>]+>', '', t)
    return html.unescape(t).strip()


def plain_parts(parts):
    """بخش‌های store_parts با متن ساده (بله و روبیکا HTML ندارند) و دکمه‌ی بی رنگ."""
    if not parts:
        return None
    return {**{k: bale_text(parts[k]) for k in ('full', 'single', 'album', 'cta', 'links')},
            'buttons': [{'text': b['text'], 'url': b['url']} for b in parts['buttons']]}


def bale_media(chat, p, caption, kb=None):
    """تصویر، آلبوم یا ویدیو. خروجی: (شناسه‌ها، شکل ارسال، یادداشت نیمه‌کاره یا None، پیام اول)."""
    if p.get('_video'):
        params = {'chat_id': chat, 'caption': caption, 'supports_streaming': True, 'width': 1080, 'height': 1920, **(kb or {})}
        if p.get('_duration'):
            params['duration'] = p['_duration']
        name = p['id'].split('-', 3)[-1]
        m = bale('sendVideo', params, {'video': (p['_video'], f'forwardyar-{name}.mp4')})
        return [m['message_id']], 'video', None, m
    slides = p['_slides']
    if len(slides) == 1:
        m = bale('sendPhoto', {'chat_id': chat, 'caption': caption, **(kb or {})}, {'photo': slides[0]})
        return [m['message_id']], 'photo', None, m
    media, files = [], {}
    for i, s in enumerate(slides[:10]):
        item = {'type': 'photo', 'media': f'attach://f{i}'}
        if i == 0:
            item['caption'] = caption
        media.append(item)
        files[f'f{i}'] = s
    try:
        ms = bale('sendMediaGroup', {'chat_id': chat, 'media': media}, files)
        ms = ms if isinstance(ms, list) else [ms]
        return [m['message_id'] for m in ms], 'album', None, ms[0]
    except NotSent:
        raise
    except TgError as e:  # پاسخ قطعی خطا: آلبوم نرفته؛ تصویرها یکی‌یکی (متن زیر اولی)
        log(f'bale album failed ({e}); sending photos one by one')
    ids = []
    for i, s in enumerate(slides[:10]):
        try:
            m = bale('sendPhoto', {'chat_id': chat, **({'caption': caption} if i == 0 else {})}, {'photo': s})
        except (TgError, BaleUnknown) as e:
            if not ids:
                raise
            return ids, 'photos', f'تصویر {i + 1} از {len(slides)} نرفت: {str(e)[:120]}', None
        ids.append(m['message_id'])
    return ids, 'photos', None, None


def bale_send(chat, p, caption, parts=None):
    """پست را در کانال بله می‌گذارد. خروجی: (شناسه‌ها، شکل ارسال، یادداشت نیمه‌کاره یا None).

    با parts (plain_parts) لینک فروشگاه‌ها دکمه می‌شود: زیر خود تصویر یا ویدیو، و برای آلبوم در پیام جدا.
    شکل ارسال: «+buttons» = بله دکمه را در پاسخ برگرداند؛ «+both» = برنگرداند، پس لینک متنی هم گذاشته شد؛
    «+links» = دکمه را قطعی رد کرد و فقط لینک متنی رفت؛
    «+buttons-seen» = برنگرداند، ولی config → bale.buttons_seen روشن است، پس لینک متنی گذاشته نشد."""
    chat = str(chat)
    if not parts:
        return bale_media(chat, p, caption)[:3]
    kb = {'reply_markup': {'inline_keyboard': [parts['buttons']]}}
    if is_single(p):
        try:
            ids, how, note, m = bale_media(chat, p, parts['single'], kb)
        except NotSent:
            raise
        except TgError as e:  # پاسخ قطعی: چیزی نرفته
            log(f'bale buttons rejected ({e}); sending with text links')
            ids, how, note, _ = bale_media(chat, p, caption)
            return ids, how + '+links', note
        if m.get('reply_markup'):
            return ids, how + '+buttons', note
        if parts.get('seen'):  # کاربر دکمه را در کانال دیده؛ لینک متنی تکراری لازم نیست
            return ids, how + '+buttons-seen', note
        if parts['single'] != parts['full']:
            try:
                bale('editMessageCaption', {'chat_id': chat, 'message_id': ids[0], 'caption': parts['full'], **kb})
            except (TgError, BaleUnknown) as e:
                note = f'بله دکمه را تأیید نکرد و افزودن لینک متنی هم نشد: {str(e)[:120]}'
        return ids, how + '+both', note
    ids, how, note, _ = bale_media(chat, p, parts['album'])
    both = f'{parts["cta"]}\n{parts["links"]}'
    try:
        m = bale('sendMessage', {'chat_id': chat, 'text': parts['cta'], **kb})
        ids.append(m['message_id'])
        if m.get('reply_markup'):
            return ids, how + '+buttons', note
        how += '+both'
        bale('editMessageText', {'chat_id': chat, 'message_id': m['message_id'], 'text': both, **kb})
    except BaleUnknown as e:
        note = note or f'پیام دکمه‌ها نامشخص: {str(e)[:120]}'
    except TgError as e:
        log(f'bale buttons rejected ({e}); sending text links')
        try:
            ids.append(bale('sendMessage', {'chat_id': chat, 'text': both})['message_id'])
            how = how.split('+')[0] + '+links'
        except (TgError, BaleUnknown) as e2:
            note = note or f'لینک فروشگاه‌ها نرفت: {str(e2)[:120]}'
    return ids, how, note


def bale_check(state, channel):
    """ربات بله و کانال را می‌سنجد (getMe، getChat، getChatMember) و نتیجه را در state['bale_check'] می‌نویسد."""
    chk = state.get('bale_check') or {}
    if chk.get('channel') == channel:
        if chk.get('ok'):
            return True
        if chk.get('at') and parse_time(chk['at']) > now() - dt.timedelta(minutes=BALE_RECHECK_MINUTES):
            return False
    new = {'channel': channel, 'at': now().isoformat(), 'ok': False}
    try:
        me = bale('getMe') or {}
        new['bot'] = me.get('username')
        chat = bale('getChat', {'chat_id': channel}) or {}
        new['chat'] = {k: chat.get(k) for k in ('id', 'type', 'title', 'username') if chat.get(k) is not None}
        try:
            mem = bale('getChatMember', {'chat_id': channel, 'user_id': me.get('id')}) or {}
            new['member'] = mem.get('status')
            if mem.get('can_post_messages') is not None:
                new['can_post'] = mem.get('can_post_messages')
        except (TgError, BaleUnknown) as e:
            new['member_error'] = str(e)[:150]
        if new.get('member') in ('member', 'left', 'kicked', 'restricted') or new.get('can_post') is False:
            new['error'] = f'ربات در کانال مدیر با اجازه‌ی ارسال پست نیست (status={new.get("member")})'
        else:
            new['ok'] = True
    except (TgError, BaleUnknown) as e:
        new['error'] = str(e)[:200]
    state['bale_check'] = new
    log(f'bale check: {"ok" if new["ok"] else "FAILED"} bot=@{new.get("bot")} chat={new.get("chat")} '
        f'member={new.get("member")} {new.get("error") or new.get("member_error") or ""}')
    return new['ok']


def _post(url, body, ctype, timeout):
    req = urllib.request.Request(url, data=body, headers={'Content-Type': ctype})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode('utf-8'))
        except Exception:
            return {'status': f'HTTP {e.code}'}


def rubika(method, params=None):
    """API ربات روبیکا (botapi.rubika.ir/v3/{token}/{method}، POST با JSON، پاسخ {"status":"OK","data":…}).
    یک بار، بی تلاش دوباره؛ اگر پاسخ نرسید BaleUnknown (معلوم نیست پیام رفته یا نه)."""
    url = f'{RUBIKA_API}/{RUBIKA_TOKEN}/{method}'
    try:
        res = _post(url, json.dumps(params or {}, ensure_ascii=False).encode('utf-8'), 'application/json', 120)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise BaleUnknown(f'{method}: network: {type(e).__name__}')
    if str(res.get('status', '')).upper() == 'OK':
        return res.get('data') or {}
    det = res.get('status_det') or res.get('message') or ''
    raise TgError(f'{method}: {res.get("status", "unknown error")} {det}'.strip())


def rubika_upload(path, kind):
    """requestSendFile ← upload_url؛ بارگذاری فایل ← file_id. خطا یعنی هنوز چیزی در کانال نرفته (TgError)."""
    url = (rubika('requestSendFile', {'type': kind}) or {}).get('upload_url')
    if not url:
        raise TgError('requestSendFile: upload_url نیامد')
    body, ctype = multipart({}, {'file': path})
    try:
        res = _post(url, body, ctype, 120)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise TgError(f'upload: network: {type(e).__name__}')  # بارگذاری نشد؛ پیامی هم نرفته
    fid = (res.get('data') or {}).get('file_id') if str(res.get('status', '')).upper() == 'OK' else None
    if not fid:
        raise TgError(f'upload: {res.get("status", "unknown error")}')
    return fid


def rubika_check(state, channel):
    """ربات و کانال روبیکا (getMe، getChat با @نام) ← state['rubika_check']؛ chat_id کانال برای ارسال."""
    chk = state.get('rubika_check') or {}
    if chk.get('channel') == channel:
        if chk.get('ok'):
            return True
        if chk.get('at') and parse_time(chk['at']) > now() - dt.timedelta(minutes=BALE_RECHECK_MINUTES):
            return False
    new = {'channel': channel, 'at': now().isoformat(), 'ok': False}
    try:
        bot = (rubika('getMe') or {}).get('bot') or {}
        new['bot'] = bot.get('username')
        chat = (rubika('getChat', {'chat_id': channel}) or {}).get('chat') or {}
        new['chat'] = {k: chat.get(k) for k in ('chat_id', 'chat_type', 'title', 'username') if chat.get(k) is not None}
        if not chat.get('chat_id'):
            new['error'] = 'getChat: chat_id نیامد'
        else:
            new['ok'] = True
    except (TgError, BaleUnknown) as e:
        new['error'] = str(e)[:200]
    state['rubika_check'] = new
    log(f'rubika check: {"ok" if new["ok"] else "FAILED"} bot=@{new.get("bot")} chat={new.get("chat")} {new.get("error") or ""}')
    return new['ok']


def rubika_send(chat, p, caption, mode):
    """خروجی مثل bale_send. mode «text»: فقط متن (sendMessage). «media»: تصویرها یکی‌یکی یا ویدیو (sendFile)."""
    chat = str(chat)
    if mode != 'media':
        m = rubika('sendMessage', {'chat_id': chat, 'text': caption})
        return [m.get('message_id')], 'text', None
    files = [(p['_video'], 'Video')] if p.get('_video') else [(s, 'Image') for s in p['_slides'][:10]]
    ids = []
    for i, (path, kind) in enumerate(files):
        try:
            fid = rubika_upload(path, kind)
            m = rubika('sendFile', {'chat_id': chat, 'file_id': fid, **({'text': caption} if i == 0 else {})})
        except (TgError, BaleUnknown) as e:
            if not ids:
                raise
            return ids, kind.lower(), f'فایل {i + 1} از {len(files)} نرفت: {str(e)[:120]}'
        ids.append(m.get('message_id'))
    return ids, ('video' if p.get('_video') else 'photos'), None


def eitaa(method, params=None, files=None):
    """ایتایار (eitaayar.ir/api/{token}/{method})، سامانه‌ای جدا از خود ایتا که با حساب کاربری صاحب توکن می‌فرستد.
    آزموده 2026-12-20 از GitHub: getMe کار می‌کند، getChat ندارد، خطا با HTTP 200 و ok=false و متن فارسی در error.
    همیشه multipart؛ یک بار، بی تلاش دوباره."""
    body, ctype = multipart({k: str(v) for k, v in (params or {}).items()}, files or {})
    req = urllib.request.Request(f'{EITAA_API}/{EITAA_TOKEN}/{method}', data=body, headers={'Content-Type': ctype})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            res = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            res = json.loads(e.read().decode('utf-8'))
        except Exception:
            res = {'ok': False, 'description': f'HTTP {e.code}'}
    except urllib.error.URLError as e:
        raise NotSent(f'{method}: network: {type(e.reason).__name__}')
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise BaleUnknown(f'{method}: network: {type(e).__name__}')  # توکن در نشانی است؛ فقط نوع خطا
    if res.get('ok'):
        return res.get('result')
    err = html.unescape(re.sub(r'<[^>]+>', '', str(res.get('error') or ''))).replace('\xa0', ' ').strip()
    raise TgError(f'{method}: {res.get("error_code", "")} {res.get("description", "unknown error")}'.replace(':  ', ': ')
                  + (f' ({err[:120]})' if err else ''))


def eitaa_check(state, channel):
    """ایتایار getChat ندارد، پس فقط getMe (توکن درست است). کانال فقط با اولین ارسال سنجیده می‌شود."""
    chk = state.get('eitaa_check') or {}
    if chk.get('channel') == channel:
        if chk.get('ok'):
            return True
        if chk.get('at') and parse_time(chk['at']) > now() - dt.timedelta(minutes=BALE_RECHECK_MINUTES):
            return False
    new = {'channel': channel, 'at': now().isoformat(), 'ok': False}
    try:
        me = eitaa('getMe') or {}
        new['account'] = {'is_bot': me.get('is_bot')}  # نام، نام کاربری و شناسه در مخزن ثبت نمی‌شود
        new['ok'] = bool(me.get('id'))
        if not new['ok']:
            new['error'] = 'getMe: شناسه نیامد'
    except (TgError, BaleUnknown) as e:
        new['error'] = str(e)[:200]
    state['eitaa_check'] = new
    log(f'eitaa check: {"ok" if new["ok"] else "FAILED"} account={new.get("account")} {new.get("error") or ""}')
    return new['ok']


def album_of(p):
    """همه‌ی اسلایدها در یک تصویر (album.jpg از tools/album.py مخزن marketing) برای پیام‌رسان بی آلبوم؛
    None اگر نیست، یا اسلایدها پس از ساختنش عوض شده‌اند (اثر اسلایدها در توضیح JPEG است)."""
    s = p.get('_slides') or []
    if p.get('_video') or len(s) < 2:
        return None
    path = os.path.join(os.path.dirname(s[0]), 'album.jpg')
    if not os.path.exists(path):
        log(f'no album.jpg: {p["id"]}, slides go one by one')
        return None
    h = hashlib.sha256()
    for f in s:
        with open(f, 'rb') as fh:
            h.update(fh.read())
    with open(path, 'rb') as fh:
        if f'slides:{h.hexdigest()[:24]}'.encode() in fh.read(4096):
            return path
    log(f'::warning::album.jpg is stale: {p["id"]}, slides go one by one')
    return None


def eitaa_send(chat, p, caption, one=False):
    """خروجی مثل bale_send. ایتایار آلبوم ندارد: با one (config → eitaa.album = "one") همه‌ی اسلایدها در یک تصویر،
    وگرنه هر تصویر یک sendFile و متن زیر اولی؛ ریلز یک فایل ویدیو."""
    chat = str(chat)
    name = p['id'].split('-', 3)[-1]
    files = ([(p['_video'], f'forwardyar-{name}.mp4')] if p.get('_video') else
             [(s, f'forwardyar-{name}-{i + 1}.jpg') for i, s in enumerate(p['_slides'][:10])])
    album = album_of(p) if one else None
    if album:
        files = [(album, f'forwardyar-{name}.jpg')]
    ids = []
    for i, f in enumerate(files):
        try:
            m = eitaa('sendFile', {'chat_id': chat, **({'caption': caption} if i == 0 else {})}, {'file': f})
        except (TgError, BaleUnknown) as e:
            if not ids:
                raise
            return ids, 'photos', f'تصویر {i + 1} از {len(files)} نرفت: {str(e)[:120]}'
        ids.append((m or {}).get('message_id'))
    return ids, ('video' if p.get('_video') else 'album-one' if album else 'photo' if len(files) == 1 else 'photos'), None


# ---------------------------------------------------------------- محتوا
def load_posts():
    posts = []
    for path in sorted(glob.glob(os.path.join(POSTS, '*', 'post.json'))):
        d = os.path.dirname(path)
        p = load_json(path, None)
        if not p or 'telegram' not in p:
            continue
        slides = sorted(glob.glob(os.path.join(d, 'slide-*.jpg')), key=lambda s: int(s.rsplit('-', 1)[1].split('.')[0]))
        video = thumb = None
        if p.get('reel'):  # ریلز: reel.mp4 + reel-thumb.jpg + reel.json از tools/reel.js
            video, thumb = os.path.join(d, 'reel.mp4'), os.path.join(d, 'reel-thumb.jpg')
            if not (os.path.exists(video) and os.path.exists(thumb)):
                log(f'skip {p["id"]}: reel not rendered')
                continue
            p['_duration'] = int(round((load_json(os.path.join(d, 'reel.json'), {}) or {}).get('duration', 0)))
        elif not slides:
            log(f'skip {p["id"]}: no rendered slides')
            continue
        h = hashlib.sha256()
        h.update(json.dumps(p, sort_keys=True, ensure_ascii=False).encode())
        for s in slides + ([video, thumb] if video else []):
            with open(s, 'rb') as f:
                h.update(f.read())
        p['_dir'], p['_slides'], p['_hash'] = d, slides, h.hexdigest()[:16]
        # "reel": {"only": "instagram"}: کانال‌ها عکس (slide-1.jpg) می‌گیرند و ویدیو فقط مال اینستاگرام است
        split = bool(video) and p['reel'].get('only') == 'instagram'
        if split and not slides:
            log(f'skip {p["id"]}: no rendered slides')
            continue
        p['_ig_video'], p['_thumb'] = video, thumb
        p['_video'] = None if split else video
        p['_at'] = parse_time(p['telegram']['publish_at'])
        posts.append(p)
    return posts


def fill_links(text, links, preview=False):
    for k, v in links.items():
        if k.isupper():
            text = text.replace('{{' + k + '}}', v or ('#' if preview else ''))
    return text


APPROVAL_WORDS = {'تایید', 'تاییده', 'تایید شد', 'تاییدش', 'تایید میکنم', 'ok', 'okay', 'اوکی', 'اوکیه', 'باشه',
                  'خوبه', 'عالیه', 'منتشر کن', 'بفرست', '✅', '👍', '👌'}


def seal(text):
    """متن بازخورد با گواهی عمومی رمز می‌شود (openssl cms)؛ فقط با کلید خصوصی مخزن خصوصی خوانده می‌شود."""
    r = subprocess.run(['openssl', 'cms', '-encrypt', '-binary', '-aes256', '-outform', 'DER', FEEDBACK_CERT],
                       input=text.encode('utf-8'), capture_output=True, timeout=30, check=True)
    return base64.b64encode(r.stdout).decode()


def is_approval_text(text):
    """ریپلای کوتاهی که فقط «تایید» (یا مانندش) است. هر متن دیگری درخواست اصلاح است."""
    t = text.strip().lower().replace('أ', 'ا').replace('ئ', 'ی').replace('ي', 'ی').replace('ك', 'ک')
    t = t.replace('‌', ' ').replace('️', '')
    t = ' '.join(t.strip(' .!،,؛:)(').split())
    if t in APPROVAL_WORDS:
        return True
    # «این تایید»، «اینم تایید»، «تایید شد» …: فقط کلمه‌های پرکننده کنار «تایید»؛ هر کلمه‌ی دیگری (مثل «نه») یعنی اصلاح
    words = [w for w in t.replace('.', ' ').replace('،', ' ').split() if w not in APPROVAL_FILLERS]
    return words == ['تایید']


APPROVAL_FILLERS = {'این', 'اینم', 'اینو', 'اینا', 'اینم', 'هم', 'شد', 'میشه', 'است', 'هست', 'کن', 'کنید', 'میکنم',
                    'می', 'کنم', 'لطفا', 'ممنون', 'مرسی', '✅', '👍', '👌'}


def needs_links(p):
    return '{{' in p['telegram']['text']


# ---------------------------------------------------------------- دکمه‌های شیشه‌ای فروشگاه‌ها
A_TAG = r'<a\s+href="([^"]+)"[^>]*>([^<]+)</a>'
LINK_LINE = re.compile(rf'\s*{A_TAG}(?:\s*\|\s*{A_TAG})*\s*')
BUTTON_STYLES = {'BAZAAR': 'success', 'MYKET': 'primary'}  # رنگ دکمه در تلگرام تازه: سبز و آبی؛ نسخه‌ی قدیمی بی رنگ


def is_single(p):
    return bool(p.get('_video')) or len(p['_slides']) == 1


def store_parts(p, links, mode):
    """خط آخر متن اگر فقط لینک فروشگاه‌ها باشد، دکمه می‌شود (خواسته‌ی گروه تأیید 2026-12-23). خود post.json عوض نمی‌شود.

    mode (config → <telegram|bale|rubika>.buttons): «on» دکمه به جای لینک متنی، «both» هر دو، چیز دیگر: None (فقط متن).
    خروجی: full متن کامل با لینک؛ single کپشن تک‌تصویر یا ویدیو (دکمه زیر همان)؛ album کپشن آلبوم (دکمه‌ها در پیام
    جدا با متن cta، چون آلبوم دکمه نمی‌گیرد)؛ links همان خط لینک؛ buttons."""
    if mode not in ('on', 'both'):
        return None
    lines = p['telegram']['text'].rstrip().split('\n')
    if '{{' not in lines[-1] or not LINK_LINE.fullmatch(lines[-1]):
        return None
    buttons = []
    for href, title in re.findall(A_TAG, lines[-1]):
        url = fill_links(href, links)
        if not url.startswith('https://'):
            return None
        style = BUTTON_STYLES.get(href.strip('{}'))
        buttons.append({'text': html.unescape(title).strip(), 'url': url, **({'style': style} if style else {})})
    full = fill_links(p['telegram']['text'], links)
    body = fill_links('\n'.join(lines[:-1]), links).rstrip()
    head, _, last = body.rpartition('\n')
    cta = last.strip() if last.strip().endswith(':') else ''
    album = head.rstrip() if cta else body
    if mode == 'both':
        body = album = full
    return {'full': full, 'single': body, 'album': album, 'cta': cta or '⬇️ دانلود فرواردیار:',
            'links': fill_links(lines[-1], links).strip(), 'buttons': buttons}


def tg_markup(parts, style=True):
    return {'inline_keyboard': [[{k: v for k, v in b.items() if style or k != 'style'} for b in parts['buttons']]]}


def tg_with_buttons(parts, send):
    """send(reply_markup) با دکمه‌ی رنگی، و اگر تلگرام قطعی رد کرد بی رنگ. خروجی: (پیام یا None، پسوند شکل).
    خطای شبکه (نامعلوم) بالا می‌رود."""
    for style, tag in ((True, ''), (False, '-plain')):
        try:
            return send(tg_markup(parts, style)), tag
        except TgError as e:
            if ': network:' in str(e):
                raise
            log(f'buttons rejected{tag}: {e}')
    return None, ''


def send_post(chat_id, p, caption, parts=None):
    """یک پست (ویدیو، تک‌تصویر یا آلبوم) را می‌فرستد. خروجی: (شناسه‌ی پیام‌ها، شکل دکمه‌ها).

    شکل دکمه‌ها: inline زیر همان پیام، message پیام جدا پس از آلبوم (با -plain بی رنگ)، text لینک متنی چون دکمه نشد،
    None پست بی لینک یا دکمه‌ی خاموش."""
    chat = str(chat_id)
    if is_single(p):
        if p.get('_video'):
            method = 'sendVideo'
            base = {'chat_id': chat, 'parse_mode': 'HTML', 'supports_streaming': True,
                    'width': 1080, 'height': 1920, 'thumbnail': 'attach://thumb'}
            if p.get('_duration'):
                base['duration'] = p['_duration']
            name = p['id'].split('-', 3)[-1]
            files = {'video': (p['_video'], f'forwardyar-{name}.mp4'), 'thumb': p['_thumb']}
        else:
            method, base, files = 'sendPhoto', {'chat_id': chat, 'parse_mode': 'HTML'}, {'photo': p['_slides'][0]}
        m, how = None, None
        if parts:
            m, tag = tg_with_buttons(parts, lambda kb: tg(method, {**base, 'caption': parts['single'], 'reply_markup': kb}, files))
            how = 'inline' + tag if m else 'text'
        m = m or tg(method, {**base, 'caption': caption}, files)
        return [m['message_id']], how
    media, files = [], {}
    for i, s in enumerate(p['_slides'][:10]):
        item = {'type': 'photo', 'media': f'attach://f{i}'}
        if i == 0:
            item.update(caption=parts['album'] if parts else caption, parse_mode='HTML')
        media.append(item)
        files[f'f{i}'] = s
    ids = [m['message_id'] for m in tg('sendMediaGroup', {'chat_id': chat, 'media': media}, files)]
    if not parts:
        return ids, None
    # آلبوم رفته است: از این‌جا هیچ خطایی بالا نمی‌رود، وگرنه اجرای بعدی آلبوم را دوباره می‌فرستد
    try:
        m, tag = tg_with_buttons(parts, lambda kb: tg('sendMessage', {
            'chat_id': chat, 'text': parts['cta'], 'parse_mode': 'HTML', 'disable_notification': True, 'reply_markup': kb}, once=True))
    except TgError as e:
        log(f'buttons message failed: {e}')
        m = None
    if m:
        return ids + [m['message_id']], 'message' + tag
    if parts['album'] != parts['full']:
        tg('editMessageCaption', {'chat_id': chat, 'message_id': ids[0], 'caption': parts['full'], 'parse_mode': 'HTML'}, quiet=True)
    return ids, 'text'


def control_text(p, st):
    status = {
        'pending': '⏳ منتظر تأیید',
        'approved': f'✅ تأیید شد{(" توسط " + st["by"]) if st.get("by") else ""}',
        'rejected': f'❌ رد شد{(" توسط " + st["by"]) if st.get("by") else ""}',
        'changes': '📝 درخواست اصلاح ثبت شد؛ نسخه‌ی تازه می‌آید',
        'published': '📢 منتشر شد',
        'expired': '⌛️ زمانش گذشت و منتشر نشد',
    }.get(st['status'], st['status'])
    lines = [f'<b>{html.escape(p["id"])}</b>' + (' · 🎬 ریلز' if p.get('_video') else ' · 🖼 عکس کانال‌ها + 🎬 ریلز اینستاگرام' if p.get('_ig_video') else ''),
             f'ستون: {html.escape(p.get("pillar", "-"))}',
             f'انتشار تلگرام: {fa_when(p["_at"])}']
    if p.get('instagram'):
        lines.append(f'انتشار اینستاگرام: {fa_when(parse_time(p["instagram"]["publish_at"]))}')
    if st.get('version', 1) > 1:
        lines.append(f'نسخه‌ی {st["version"]}'.translate(FA_DIGITS))
    lines += ['', f'وضعیت: {status}']
    auto = st.get('ig_auto') or {}
    if auto and auto.get('version') == st.get('version', 1):
        label = {'scheduled': '🗓 در Metricool زمان‌بندی شد', 'published': '📸 منتشر شد',
                 'failed': '⚠️ انتشار خطا داد', 'deleted': '🗑 زمان‌بندی پاک شد'}.get(auto.get('status'), auto.get('status'))
        when = f' ({fa_when(parse_time(auto["scheduled_for"]))})' if auto.get('scheduled_for') else ''
        lines.append(f'اینستاگرام: {label}{when}')
        if auto.get('error'):
            lines.append(f'⚠️ {html.escape(str(auto["error"]))[:200]}')
    ig = st.get('ig') or {}
    auto_ok = auto.get('version') == st.get('version', 1) and auto.get('status') in ('scheduled', 'published')
    if ig.get('status') == 'sent' and auto_ok:
        # بسته‌ی دستی پیش از راه افتادن Metricool رفته بود؛ نباید دستی هم گذاشته شود
        lines.append('اینستاگرام: 📦 بسته‌ی دستی لازم نیست؛ دستی نگذارید، وگرنه دو بار منتشر می‌شود.')
    elif ig.get('status') == 'sent':
        lines.append('اینستاگرام: 📦 بسته فرستاده شد؛ منتظر گذاشتن در پیج')
    elif ig.get('status') == 'done':
        lines.append(f'اینستاگرام: 📸 گذاشته شد{(" توسط " + ig["by"]) if ig.get("by") else ""}')
    if st['status'] == 'pending':
        lines.append('برای اصلاح، روی همین پیام ریپلای کنید و بنویسید چه چیزی عوض شود.')
    if st['status'] in ('pending', 'changes', 'rejected', 'approved'):
        lines.append('⏱ ربات هر ۳۰ دقیقه بیدار می‌شود؛ دکمه و ریپلای در اجرای بعدی ثبت می‌شود و همین پیام به‌روز می‌شود.')
    if st.get('error'):
        lines.append(f'⚠️ {html.escape(st["error"])}')
    if st.get('edited_at'):
        lines.append(f'✏️ متن کانال اصلاح شد ({fa_when(parse_time(st["edited_at"]))})')
    if st.get('edit_error'):
        lines.append(f'⚠️ اصلاح متن کانال خطا داد: {html.escape(st["edit_error"])}')
    for key, label in (('bale', 'بله'), ('rubika', 'روبیکا'), ('eitaa', 'ایتا')):
        b = st.get(key)
        if not b:
            continue
        err = html.escape(str(b.get('note') or b.get('error') or ''))[:200]
        text_only = ' (فقط متن)' if b.get('mode') == 'text' else ''
        no_btn = {'unknown': '؛ پیام دکمه‌ها نامشخص', 'failed': '؛ دکمه‌ها نرفت'}.get(b.get('buttons'), '')
        lines.append(f'{label}: ' + {
            'published': f'📢 منتشر شد{text_only}{no_btn}',
            'partial': f'⚠️ نیمه‌کاره ({err})',
            'unknown': f'❓ نامشخص، پاسخ {label} نرسید؛ کانال {label} را ببینید (دوباره فرستاده نمی‌شود) ({err})',
            'error': f'⚠️ خطا، در اجرای بعدی دوباره ({err})',
            'failed': f'⚠️ پس از {b.get("tries") or BALE_MAX_TRIES} بار نرفت ({err})'.translate(FA_DIGITS),
            'late': '⌛️ دیر شد و فرستاده نشد',
            'queued': '⏳ در صف هاست ایران (هر ۱۰ دقیقه)',
        }.get(b.get('status'), str(b.get('status'))))
    return '\n'.join(lines)


def keyboard(p, st):
    if st['status'] in ('pending', 'changes', 'rejected'):
        return {'inline_keyboard': [[{'text': '✅ تأیید', 'callback_data': f'ok:{st.get("version", 1)}:{p["id"]}'[:64]},
                                     {'text': '❌ رد', 'callback_data': f'no:{st.get("version", 1)}:{p["id"]}'[:64]}]]}
    if st['status'] == 'approved':
        return {'inline_keyboard': [[{'text': '↩️ لغو تأیید', 'callback_data': f'undo:{st.get("version", 1)}:{p["id"]}'[:64]}]]}
    return {'inline_keyboard': []}


def control_sig(p, st):
    """امضای متن و دکمه‌های پیام کنترل؛ اگر عوض شود (مثلاً پس از تغییر کد)، پیام دوباره ویرایش می‌شود."""
    data = json.dumps([control_text(p, st), keyboard(p, st)], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()[:12]


def refresh_control(review, p, st):
    if not st.get('control_id'):
        return
    r = tg('editMessageText', {'chat_id': str(review), 'message_id': st['control_id'], 'text': control_text(p, st),
                               'parse_mode': 'HTML', 'reply_markup': keyboard(p, st)}, quiet=True)
    st['control_sig'] = control_sig(p, st)  # پس از خطا هم، تا هر اجرا دوباره تلاش نکند
    if r is not None:
        log(f'control updated: {p["id"]} (message {st["control_id"]})')


def ig_caption(p):
    ig = p['instagram']
    tags = ' '.join(ig.get('hashtags', []))
    return (ig['caption'].strip() + ('\n\n' + tags if tags else ''))[:2200]


def ig_done_keyboard(who):
    return {'inline_keyboard': [[{'text': f'📸 گذاشته شد — {who}'[:60], 'callback_data': 'noop'}]]}


def send_ig_package(review, p, st, note=None):
    """بسته‌ی اینستاگرام: تصویرها به‌صورت فایل (بی‌فشرده‌سازی تلگرام) + کپشن خالص برای کپی + دکمه‌ی «گذاشتم»."""
    ig_at = parse_time(p['instagram']['publish_at'])
    slides = p['_slides'][:10]
    name = p['id'].split('-', 3)[-1]
    head = '\n'.join([
        f'📦 بسته‌ی اینستاگرام: {p["id"]}',
        f'زمان: {fa_when(ig_at)}',
        *([note] if note else []),
        '',
        ('۱. این فایل را در گالری ذخیره کنید.' if len(slides) == 1 else
         f'۱. این {str(len(slides)).translate(FA_DIGITS)} فایل را به همین ترتیب در گالری ذخیره کنید.'),
        '۲. پیام بعدی کپشن است: نگه دارید و «کپی» را بزنید.',
        '۳. در اینستاگرام پست بسازید، کپشن را بچسبانید و در صفحه‌ی آخر با «زمان‌بندی» برای همین ساعت تنظیم کنید.',
        '۴. دکمه‌ی «گذاشتم» زیر کپشن را بزنید.',
    ])
    if p.get('_ig_video'):  # ریلز: خود فایل mp4 (بی‌فشرده‌سازی تلگرام)
        head = '\n'.join([f'📦 بسته‌ی اینستاگرام (ریلز): {p["id"]}', f'زمان: {fa_when(ig_at)}', *([note] if note else []), '',
                          '۱. این ویدیو را در گالری ذخیره کنید.',
                          '۲. پیام بعدی کپشن است: نگه دارید و «کپی» را بزنید.',
                          '۳. در اینستاگرام Reel بسازید، ویدیو را انتخاب کنید (آهنگش داخل خود ویدیوست)، کپشن را بچسبانید و برای همین ساعت زمان‌بندی کنید.',
                          '۴. دکمه‌ی «گذاشتم» زیر کپشن را بزنید.'])
        m = tg('sendDocument', {'chat_id': str(review), 'caption': head},
               {'document': (p['_ig_video'], f'forwardyar-{name}.mp4')})
        ids = [m['message_id']]
        slides = []
    files = {f'f{i}': (s, f'forwardyar-{name}-{i + 1}.jpg') for i, s in enumerate(slides)}
    if not slides:
        pass
    elif len(slides) == 1:
        m = tg('sendDocument', {'chat_id': str(review), 'caption': head}, {'document': files['f0']})
        ids = [m['message_id']]
    else:
        media = [{'type': 'document', 'media': f'attach://f{i}'} for i in range(len(slides))]
        media[-1]['caption'] = head
        ids = [m['message_id'] for m in tg('sendMediaGroup', {'chat_id': str(review), 'media': media}, files)]
    kb = {'inline_keyboard': [[{'text': '✅ گذاشتم یا زمان‌بندی کردم',
                                'callback_data': f'ig:{st.get("version", 1)}:{p["id"]}'[:64]}]]}
    m = tg('sendMessage', {'chat_id': str(review), 'text': ig_caption(p), 'reply_markup': kb})
    st['ig'] = {'status': 'sent', 'ids': ids, 'caption_id': m['message_id'], 'reminded': False,
                'sent_at': now().isoformat()}


def check_channel(state, review, channel):
    """یک بار (تا وقتی درست نشده): آیا ربات در کانال ادمین است و اجازه‌ی ارسال دارد؟ نتیجه به گروه تأیید گزارش می‌شود."""
    if not channel or state.get('channel_ok'):
        return
    me = tg('getMe', quiet=True)
    if not me:
        return
    m = tg('getChatMember', {'chat_id': channel, 'user_id': me['id']}, quiet=True) or {}
    ok = m.get('status') == 'creator' or (m.get('status') == 'administrator' and bool(m.get('can_post_messages')))
    changed = state.get('channel_ok') is not ok
    state['channel_ok'] = ok
    log(f'channel check {channel}: {m.get("status")} ok={ok}')
    if review and changed:
        text = (f'✅ ربات در کانال {channel} ادمین است و اجازه‌ی ارسال پیام دارد.' if ok else
                f'⚠️ ربات هنوز اجازه‌ی ارسال در کانال {channel} را ندارد. ربات را ادمین کانال کنید و «ارسال پیام» را روشن کنید.')
        tg('sendMessage', {'chat_id': str(review), 'text': text}, quiet=True)


def mirror(name, state, cfg, posts, review, links):
    """پستی که در کانال تلگرام منتشر شده، در کانال بله، روبیکا یا ایتا هم (config → bale / rubika / eitaa)."""
    mcfg = cfg.get(name) or {}
    channel = mcfg.get('channel')
    if not channel:
        return
    token, env, label = {'bale': (BALE_TOKEN, 'BALE_BOT_TOKEN', 'bale'),
                         'rubika': (RUBIKA_TOKEN, 'RUBIKA_BOT_TOKEN', 'rubika'),
                         'eitaa': (EITAA_TOKEN, 'EITAAYAR_TOKEN', 'eitaa')}[name]
    if not token:
        if mcfg.get('enabled'):
            log(f'::warning::{env} is not set: add it in GitHub → Settings → Secrets and variables → Actions')
        return
    if DRY:
        log(f'DRY: {label} skipped')
        return
    recheck = mcfg.get('recheck')  # برچسب تازه = بررسی دوباره‌ی ربات و کانال (مثلاً کانال با همان نشانی از نو ساخته شده)
    if recheck and state.get(f'{name}_recheck') != recheck:
        state.pop(f'{name}_check', None)
        state[f'{name}_recheck'] = recheck
    ok = {'bale': bale_check, 'rubika': rubika_check, 'eitaa': eitaa_check}[name](state, channel)
    save_json(STATE, state)
    if not ok or not mcfg.get('enabled') or not mcfg.get('since'):
        return
    since = parse_time(mcfg['since'])
    retry = mcfg.get('retry_failed')  # برچسب تازه = پست‌های failed (خطای قطعی، چیزی نرفته) ۳ بار دیگر؛ هر برچسب یک بار
    if retry and state.get(f'{name}_retry') != retry:
        for pid, st0 in state['posts'].items():
            b0 = st0.get(name) or {}
            if b0.get('status') == 'failed':
                if b0.get('via') == 'host':  # رله‌ی هاست: کار تازه با برچسب؛ نتیجه‌ی کهنه‌ی بی این برچسب خوانده نمی‌شود
                    st0.pop(name)
                    st0[f'{name}_retry'] = retry
                else:
                    st0[name] = {**b0, 'status': 'error', 'tries': 0}
                log(f'{label} retry_failed {retry}: {pid}')
        state[f'{name}_retry'] = retry
        save_json(STATE, state)
    chk = state[f'{name}_check'].get('chat') or {}
    if name == 'bale':
        chat = chk.get('id') or channel
        send = bale_send
    elif name == 'eitaa':
        one = mcfg.get('album') == 'one'
        chat, send = channel, lambda c, p, cap: eitaa_send(c, p, cap, one)  # بی getChat: همان شناسه‌ی config
    else:
        chat = chk.get('chat_id') or channel
        mode = mcfg.get('mode', 'text')
        if mode == 'host':
            return rubika_host(state, posts, review, links, since, chat, channel, mcfg)
        send = lambda c, p, cap: rubika_send(c, p, cap, mode)  # noqa: E731
    for p in sorted(posts, key=lambda q: q['_at']):
        st = state['posts'].get(p['id'])
        # resend: ارسال دوباره‌ی پست منتشرشده به خواست کاربر (مثلاً کانال از نو ساخته شده)؛ هر برچسب یک بار، بی مهلت ۴۸ ساعت
        again = str((mcfg.get('resend') or {}).get(p['id']) or '')
        if not st or st['status'] != 'published' or (p['_at'] < since and not again):
            continue
        b = st.get(name) or {}
        again = again if b.get('resend') != again or b.get('status') == 'error' else ''
        if again and b.get('resend') != again:
            b = {}
        if b.get('status') not in (None, 'error'):
            continue
        mark = {'resend': again} if again else {}
        if not again and parse_time(st.get('published_at') or p['_at'].isoformat()) < now() - dt.timedelta(hours=BALE_LATE_HOURS):
            st[name] = {'status': 'late', 'at': now().isoformat()}
            save_json(STATE, state)
            if review:
                refresh_control(review, p, st)
            continue
        try:
            text = bale_text(fill_links(p['telegram']['text'], links))
            # ایتایار دکمه ندارد (دیده نشده)؛ آن‌جا همان لینک متنی می‌ماند
            parts = plain_parts(store_parts(p, links, mcfg.get('buttons'))) if name == 'bale' else None
            if parts:
                parts['seen'] = bool(mcfg.get('buttons_seen'))
            ids, how, note = send(chat, p, text, parts) if parts else send(chat, p, text)
            st[name] = {'status': 'partial' if note else 'published', 'ids': ids, 'mode': how,
                        'at': now().isoformat(), **({'note': note} if note else {}), **mark}
            log(f'{label} published: {p["id"]} ({how}, messages {ids}){" PARTIAL: " + note if note else ""}')
        except BaleUnknown as e:
            st[name] = {'status': 'unknown', 'error': str(e)[:200], 'at': now().isoformat(), **mark}
            log(f'{label} unknown: {p["id"]}: {e}')
        except TgError as e:
            tries = b.get('tries', 0) + 1
            st[name] = {'status': 'failed' if tries >= BALE_MAX_TRIES else 'error', 'tries': tries,
                        'error': str(e)[:200], 'at': now().isoformat(), **mark}
            state.pop(f'{name}_check', None)  # شاید شناسه‌ی کانال عوض شده؛ اجرای بعدی دوباره getChat
            log(f'{label} failed ({tries}/{BALE_MAX_TRIES}): {p["id"]}: {e}')
        save_json(STATE, state)
        if review:
            refresh_control(review, p, st)


def rubika_host(state, posts, review, links, since, chat, channel, mcfg):
    """config → rubika.mode = "host": سرور بارگذاری روبیکا از GitHub در دسترس نیست (آزموده 2026-12-20)،
    پس این‌جا فقط «کار» گذاشته می‌شود (posts.<id>.rubika_job: متن ساده، فایل‌ها، مهلت) و
    host/rubika-relay.php روی هاست ایران می‌فرستد و نتیجه را در state/rubika-host.json می‌نویسد؛
    این‌جا همان نتیجه در posts.<id>.rubika و پیام کنترل گروه می‌آید. هیچ ارسالی از GitHub نیست."""
    host = (load_json(RUBIKA_HOST, {}) or {}).get('posts') or {}
    for p in sorted(posts, key=lambda q: q['_at']):
        st = state['posts'].get(p['id'])
        if not st or st['status'] != 'published' or p['_at'] < since:
            continue
        r = st.get('rubika') or {}
        new = None
        if not r:
            pub = parse_time(st.get('published_at') or p['_at'].isoformat())
            if pub < now() - dt.timedelta(hours=BALE_LATE_HOURS):
                new = {'status': 'late', 'at': now().isoformat()}
            else:
                files = ([{'path': os.path.relpath(p['_video'], ROOT), 'kind': 'Video'}] if p.get('_video') else
                         [{'path': os.path.relpath(f, ROOT), 'kind': 'Image'} for f in p['_slides']])
                cover = os.path.join(os.path.dirname(p['_video']), 'reel-cover.jpg') if p.get('_video') else ''
                if cover and mcfg.get('video') == 'cover' and os.path.exists(cover):
                    # روبیکا بارگذاری ویدیو را رد کرد (SERVER_ERROR در هر ۱۲ اجرا، 2026-12-25)؛ جلد با همان متن می‌رود
                    files = [{'path': os.path.relpath(cover, ROOT), 'kind': 'Image'}]
                album = album_of(p) if mcfg.get('album') == 'one' else None  # روبیکا آلبوم ندارد
                if album:
                    files = [{'path': os.path.relpath(album, ROOT), 'kind': 'Image'}]
                st['rubika_job'] = {'chat': chat, 'channel': channel, 'version': st.get('version', 1),
                                    'text': bale_text(fill_links(p['telegram']['text'], links)), 'files': files,
                                    'published_at': pub.isoformat(),
                                    'deadline': (pub + dt.timedelta(hours=BALE_LATE_HOURS)).isoformat()}
                parts = plain_parts(store_parts(p, links, mcfg.get('buttons')))
                if parts:  # رله‌ی قدیمی هاست این‌ها را نمی‌خواند و همان text با لینک را می‌فرستد
                    st['rubika_job'].update(caption=parts['single' if len(files) == 1 else 'album'], cta=parts['cta'],
                                            links=parts['links'], buttons=parts['buttons'])
                if st.get('rubika_retry'):
                    st['rubika_job']['retry'] = st['rubika_retry']
                new = {'status': 'queued', 'via': 'host', 'at': now().isoformat()}
                log(f'rubika queued for host: {p["id"]} ({len(files)} files)')
        elif r.get('via') == 'host':
            h = host.get(p['id'])
            if isinstance(h, dict) and h.get('status') not in (None, 'sending') and h.get('retry') == st.get('rubika_retry'):
                cand = {**{k: v for k, v in h.items() if k != 'inflight'}, 'via': 'host'}
                if cand != r:
                    new = cand
                    log(f'rubika (host) {p["id"]}: {h.get("status")}')
        if new is None:
            continue
        st['rubika'] = new
        if new['status'] in ('published', 'partial', 'unknown', 'failed', 'late'):
            st.pop('rubika_job', None)
        save_json(STATE, state)
        if review:
            refresh_control(review, p, st)


# ---------------------------------------------------------------- اجرای اصلی
def main():
    state = {}
    try:
        return run(state)
    finally:
        if state:
            save_json(STATE, state)


def run(state):
    if not TOKEN:
        log('::warning::TELEGRAM_BOT_TOKEN is not set: add it in GitHub → Settings → Secrets and variables → Actions')
        return 0
    cfg = load_json(CONFIG, {})
    tcfg = cfg.get('telegram', {})
    links = cfg.get('links', {})
    state.update(load_json(STATE, {'offset': 0, 'review_chat_id': None, 'chats': {}, 'posts': {}}))
    posts = load_posts()
    by_id = {p['id']: p for p in posts}
    review = tcfg.get('review_chat_id') or state.get('review_chat_id')
    approvers = set(tcfg.get('approvers') or [])

    # توکن ربات دیگر: پیام‌های آن ربات نباید خوانده (و مصرف) شود
    want = str(tcfg.get('bot') or '').lower()
    if want and str((tg('getMe') or {}).get('username') or '').lower() != want:
        log(f'::error::TELEGRAM_BOT_TOKEN belongs to another bot, expected @{want}; Telegram is skipped')
        for name in ('bale', 'rubika', 'eitaa'):
            mirror(name, state, cfg, posts, None, links)
        return 1

    # ۱) پیام‌ها و دکمه‌ها
    updates = tg('getUpdates', {'offset': state.get('offset', 0), 'timeout': 0,
                                'allowed_updates': ['message', 'callback_query', 'my_chat_member']})
    for u in updates:
        state['offset'] = u['update_id'] + 1
        msg = u.get('message')
        cq = u.get('callback_query')
        mcm = u.get('my_chat_member')
        chat = (msg or {}).get('chat') or ((cq or {}).get('message') or {}).get('chat') or (mcm or {}).get('chat')
        if chat and not review and chat['type'] in ('group', 'supergroup'):  # فقط برای راه‌اندازی اول
            state['chats'][str(chat['id'])] = {'title': chat.get('title') or chat.get('username') or '', 'type': chat['type']}

        if msg and msg.get('text', '').split('@')[0].strip() == '/review' and chat['type'] in ('group', 'supergroup'):
            if review:  # گروه یک بار ثبت می‌شود؛ وگرنه هر کسی با افزودن ربات به گروه خودش جایش را می‌گرفت
                log('/review ignored: review chat is already set')
                continue
            state['review_chat_id'] = review = chat['id']
            tg('sendMessage', {'chat_id': str(review), 'text': '✅ این گروه برای تأیید محتوای فرواردیار ثبت شد. پیش‌نمایش پست‌ها از این به بعد این‌جا می‌آید.'}, quiet=True)
            log('review chat set')
            continue

        if cq:
            who = cq['from'].get('first_name') or cq['from'].get('username') or str(cq['from']['id'])
            action, _, rest = (cq.get('data') or '').partition(':')
            if action == 'noop':
                tg('answerCallbackQuery', {'callback_query_id': cq['id']}, quiet=True)
                continue
            ver, _, pid = rest.partition(':')
            st = state['posts'].get(pid)
            if st and str(st.get('version', 1)) != ver:
                tg('answerCallbackQuery', {'callback_query_id': cq['id'],
                                           'text': 'این نسخه‌ی قدیمی است؛ نسخه‌ی تازه پایین‌تر در گروه است.'}, quiet=True)
                continue
            in_review = review and str(((cq.get('message') or {}).get('chat') or {}).get('id')) == str(review)
            allowed = in_review and (not approvers or cq['from']['id'] in approvers)
            answer = 'این دکمه دیگر معتبر نیست.'
            if allowed and st and pid in by_id:
                if action == 'ok' and st['status'] in ('pending', 'changes', 'rejected'):
                    st.update(status='approved', by=BY_GROUP, error=None)
                    answer = 'تأیید شد ✅'
                elif action == 'no' and st['status'] in ('pending', 'changes', 'approved'):
                    st.update(status='rejected', by=BY_GROUP)
                    answer = 'رد شد ❌'
                elif action == 'undo' and st['status'] == 'approved':
                    st.update(status='pending', by=None)
                    answer = 'تأیید لغو شد'
                elif action == 'ig' and (st.get('ig') or {}).get('status') == 'sent':
                    st['ig'].update(status='done', by=BY_GROUP, done_at=now().isoformat())
                    tg('editMessageReplyMarkup', {'chat_id': str(review), 'message_id': st['ig']['caption_id'],
                                                  'reply_markup': ig_done_keyboard(who)}, quiet=True)
                    answer = 'ثبت شد 📸'
                refresh_control(review, by_id[pid], st)
            elif not allowed:
                answer = 'اجازه‌ی تأیید ندارید.'
            tg('answerCallbackQuery', {'callback_query_id': cq['id'], 'text': answer}, quiet=True)
            continue

        if msg and review and str(chat['id']) == str(review) and msg.get('reply_to_message') and msg.get('text'):
            rid = msg['reply_to_message']['message_id']
            pid = next((k for k, s in state['posts'].items()
                        if rid == s.get('control_id') or rid in s.get('preview_ids', [])), None)
            if pid and is_approval_text(msg['text']):
                # ریپلای «تایید» یعنی همان دکمه‌ی ✅، نه درخواست اصلاح
                st = state['posts'][pid]
                if approvers and msg['from']['id'] not in approvers:
                    answer = 'اجازه‌ی تأیید ندارید.'
                elif pid not in by_id:
                    answer = 'این پست دیگر در مخزن نیست.'
                elif st['status'] in ('pending', 'changes', 'rejected'):
                    st.update(status='approved', by=BY_GROUP, error=None)
                    refresh_control(review, by_id[pid], st)
                    answer = '✅ تأیید شد.'
                elif st['status'] == 'approved':
                    answer = '✅ این پست از قبل تأیید شده است.'
                else:
                    answer = 'این پست دیگر قابل تأیید نیست.'
                tg('sendMessage', {'chat_id': str(review), 'reply_to_message_id': msg['message_id'],
                                   'text': f'{answer} ({pid})'}, quiet=True)
                log(f'approval reply: {pid} -> {st["status"]}')
                continue
            if pid:
                try:
                    enc = seal(msg['text'])
                except (OSError, subprocess.SubprocessError) as e:
                    log(f'feedback not saved: {type(e).__name__}')
                    tg('sendMessage', {'chat_id': str(review), 'reply_to_message_id': msg['message_id'],
                                       'text': '⚠️ ثبت نشد. لطفاً همین را در گفت‌وگو به Claude بگویید.'}, quiet=True)
                    continue
                with open(FEEDBACK, 'a', encoding='utf-8') as f:
                    f.write(json.dumps({'post': pid, 'at': now().isoformat(),
                                        'version': state['posts'][pid].get('version', 1), 'enc': enc}) + '\n')
                st = state['posts'][pid]
                if st['status'] in ('pending', 'approved', 'rejected'):
                    st['status'] = 'changes'
                    refresh_control(review, by_id.get(pid, {'id': pid, '_at': now(), 'pillar': ''}), st)
                tg('sendMessage', {'chat_id': str(review), 'reply_to_message_id': msg['message_id'],
                                   'text': '📝 ثبت شد. اصلاح در اجرای بعدی Claude انجام می‌شود و نسخه‌ی تازه این‌جا می‌آید.'}, quiet=True)

    # تأییدی که کاربر در گفت‌وگو به Claude داده: config → telegram.approve = {"<id>": نسخه}
    # فقط یک بار و فقط برای همان نسخه اعمال می‌شود؛ «لغو تأیید» بعدی در گروه را برنمی‌گرداند
    for pid, ver in (tcfg.get('approve') or {}).items():
        st = state['posts'].get(pid)
        if not st or pid not in by_id or str(st.get('version', 1)) != str(ver) or st.get('chat_approved') == ver:
            continue
        st['chat_approved'] = ver
        if st['status'] in ('pending', 'changes', 'rejected'):
            st.update(status='approved', by='کاربر (در گفت‌وگو با Claude)', error=None)
            if review:
                refresh_control(review, by_id[pid], st)
            log(f'approved from chat: {pid} v{ver}')

    if not review:
        log('review chat not set yet: send /review@<bot username> in the review group')
        # عیب‌یابی تا وقتی گروه ثبت نشده (بدون توکن)
        me = tg('getMe', quiet=True) or {}
        wh = tg('getWebhookInfo', quiet=True) or {}
        state['diag'] = {'at': now().isoformat(), 'bot': me.get('username'),
                         'can_read_all_group_messages': me.get('can_read_all_group_messages'),
                         'webhook_set': bool(wh.get('url')), 'pending_update_count': wh.get('pending_update_count'),
                         'webhook_last_error': wh.get('last_error_message'), 'updates_this_run': len(updates)}
    else:
        state.pop('diag', None)
    check_channel(state, review, tcfg.get('channel'))

    # ۲) پیش‌نمایش پست‌های تازه یا اصلاح‌شده
    horizon = now() + dt.timedelta(days=PREVIEW_DAYS_AHEAD)
    for p in posts:
        st = state['posts'].get(p['id'])
        if st and st['status'] in ('published', 'expired'):
            continue
        if p['_at'] > horizon or not review:
            continue
        if p['_at'] < now() - dt.timedelta(hours=EXPIRE_HOURS) and (not st or st['status'] != 'approved'):
            continue
        if st and st.get('hash') == p['_hash']:
            continue
        if st and st.get('control_id'):
            tg('editMessageReplyMarkup', {'chat_id': str(review), 'message_id': st['control_id'],
                                          'reply_markup': {'inline_keyboard': []}}, quiet=True)
        if st and (st.get('ig') or {}).get('status') == 'sent':
            tg('editMessageReplyMarkup', {'chat_id': str(review), 'message_id': st['ig']['caption_id'],
                                          'reply_markup': {'inline_keyboard': []}}, quiet=True)
        version = (st or {}).get('version', 0) + 1
        st = {'status': 'pending', 'hash': p['_hash'], 'version': version, 'preview_ids': [], 'control_id': None}
        try:
            cap = fill_links(p['telegram']['text'], links, preview=True)
            st['preview_ids'], _ = send_post(review, p, cap, store_parts(p, links, tcfg.get('buttons')))
            if p.get('_ig_video') and not p.get('_video'):  # ریلز اینستاگرام همان پست، زیر عکس کانال‌ها
                st['preview_ids'] += send_post(review, {**p, '_video': p['_ig_video']}, '🎬 ریلز اینستاگرام همین پست')[0]
            if p.get('instagram'):
                ig = p['instagram']['caption'] + '\n\n' + ' '.join(p['instagram'].get('hashtags', []))
                m = tg('sendMessage', {'chat_id': str(review), 'text': '📸 کپشن اینستاگرام:\n\n' + ig[:3900]})
                st['preview_ids'].append(m['message_id'])
            m = tg('sendMessage', {'chat_id': str(review), 'text': control_text(p, st), 'parse_mode': 'HTML',
                                   'reply_markup': keyboard(p, st)})
            st['control_id'] = m['message_id']
            st['control_sig'] = control_sig(p, st)
        except TgError as e:
            log(f'preview failed {p["id"]}: {e}')
            continue
        state['posts'][p['id']] = st
        save_json(STATE, state)
        log(f'preview sent: {p["id"]} v{version}')

    # ۳) انتشار
    auto = bool(tcfg.get('auto_approve'))
    channel = tcfg.get('channel')
    for p in posts:
        st = state['posts'].get(p['id'])
        if not st or st['status'] in ('published', 'expired', 'rejected'):
            continue
        if p['_at'] > now():
            continue
        if st['status'] != 'approved' and not (auto and st['status'] == 'pending'):
            if p['_at'] < now() - dt.timedelta(hours=EXPIRE_HOURS):
                st['status'] = 'expired'
                refresh_control(review, p, st)
            continue
        if not channel or not tcfg.get('enabled', False):
            continue
        if needs_links(p) and not links.get('verified'):
            msg = 'لینک فروشگاه‌ها هنوز تأیید نشده است (config/publish.json)'
            if st.get('error') != msg:
                st['error'] = msg
                refresh_control(review, p, st)
            continue
        if DRY:
            log(f'DRY: would publish {p["id"]}')
            continue
        try:
            ids, buttons = send_post(channel, p, fill_links(p['telegram']['text'], links),
                                     store_parts(p, links, tcfg.get('buttons')))
        except TgError as e:
            st['error'] = str(e)[:200]
            log(f'publish failed {p["id"]}: {e}')
            continue
        st.update(status='published', published_ids=ids, published_at=now().isoformat(), error=None)
        if buttons:
            st['buttons'] = buttons
        save_json(STATE, state)
        refresh_control(review, p, st)
        log(f'published: {p["id"]}')

    # ۳الف) بله و روبیکا: پستی که در کانال تلگرام منتشر شده، در این کانال‌ها هم (config → bale، rubika)
    mirror('bale', state, cfg, posts, review, links)
    mirror('rubika', state, cfg, posts, review, links)
    mirror('eitaa', state, cfg, posts, review, links)

    # ۳ب) اصلاح متن پستی که در کانال منتشر شده، فقط به خواست کاربر در گفت‌وگو با Claude:
    # config → telegram.edit_published = {"<id>": "<برچسب>"}. هر برچسب یک بار اعمال می‌شود و متن تلگرامِ
    # فعلی post.json جای کپشن پیام اول پست در کانال می‌نشیند. تصویرها عوض نمی‌شوند.
    for pid, label in (tcfg.get('edit_published') or {}).items():
        st, p, label = state['posts'].get(pid), by_id.get(pid), str(label)
        if not st or not p or st['status'] != 'published' or not st.get('published_ids') or st.get('edited') == label:
            continue
        if not channel or DRY:
            log(f'DRY: would edit {pid} ({label})' if DRY else 'edit skipped: no channel')
            continue
        try:
            params = {'chat_id': str(channel), 'message_id': st['published_ids'][0],
                      'caption': fill_links(p['telegram']['text'], links), 'parse_mode': 'HTML'}
            parts, how = store_parts(p, links, tcfg.get('buttons')), st.get('buttons') or ''
            if parts and how.startswith('inline'):  # بی reply_markup، ویرایش دکمه‌ها را برمی‌دارد
                params.update(caption=parts['single'], reply_markup=tg_markup(parts, not how.endswith('-plain')))
            elif parts and how.startswith('message'):
                params['caption'] = parts['album']
            tg('editMessageCaption', params)
        except TgError as e:
            if 'not modified' not in str(e):
                st['edit_error'] = str(e)[:200]
                save_json(STATE, state)
                refresh_control(review, p, st)
                log(f'edit failed {pid}: {e}')
                continue
        st.update(edited=label, edited_at=now().isoformat())
        st.pop('edit_error', None)
        save_json(STATE, state)
        refresh_control(review, p, st)
        log(f'channel caption edited: {pid} ({label}, message {st["published_ids"][0]})')

    # ۴) اینستاگرام: وضعیت زمان‌بندی خودکار (Metricool) یا بسته‌ی دستی + یادآوری
    mode = (cfg.get('instagram') or {}).get('mode')
    if mode in ('manual', 'metricool') and review:
        autos = (load_json(IG_STATE, {}) or {}).get('posts', {}) if mode == 'metricool' else {}
        sent = 0
        for p in sorted(posts, key=lambda q: q.get('instagram', {}).get('publish_at', '')):
            st = state['posts'].get(p['id'])
            if not p.get('instagram') or not st:
                continue
            auto = autos.get(p['id'])
            if (auto or None) != st.get('ig_auto'):
                st['ig_auto'] = auto
                if auto is None:
                    st.pop('ig_auto')
                refresh_control(review, p, st)
                save_json(STATE, state)
            if st['status'] not in ('approved', 'published'):
                continue
            ig_at = parse_time(p['instagram']['publish_at'])
            if auto and auto.get('version') == st.get('version', 1) and auto.get('status') in ('scheduled', 'published'):
                continue  # Claude زمان‌بندی کرده است
            if mode == 'metricool' and now() < ig_at - dt.timedelta(hours=IG_REMIND_HOURS):
                continue  # هنوز وقت هست؛ منتظر اجرای بعدی Claude
            note = None
            if mode == 'metricool':
                note = '⚠️ زمان‌بندی خودکار برای این نسخه انجام نشد؛ لطفاً دستی بگذارید.'
                if auto and auto.get('status') == 'scheduled':
                    note += '\nنسخه‌ی قدیمی‌تر در Metricool زمان‌بندی شده است؛ اول آن را در Metricool پاک کنید.'
            ig = st.get('ig')
            if not ig:
                if sent >= IG_PACKAGES_PER_RUN or ig_at < now() - dt.timedelta(hours=IG_LATE_HOURS):
                    continue
                try:
                    send_ig_package(review, p, st, note)
                except TgError as e:
                    log(f'ig package failed {p["id"]}: {e}')
                    continue
                sent += 1
                save_json(STATE, state)
                refresh_control(review, p, st)
                log(f'ig package sent: {p["id"]}')
            elif ig['status'] == 'sent' and not ig.get('reminded') and \
                    ig_at - dt.timedelta(hours=IG_REMIND_HOURS) <= now() < ig_at + dt.timedelta(hours=IG_LATE_HOURS):
                tg('sendMessage', {'chat_id': str(review), 'reply_to_message_id': ig['caption_id'],
                                   'text': f'⏰ {fa_when(ig_at)} نوبت این پست در اینستاگرام است. '
                                           'اگر گذاشته یا زمان‌بندی کرده‌اید، دکمه‌ی «گذاشتم» را بزنید.'}, quiet=True)
                ig['reminded'] = True
                save_json(STATE, state)
                log(f'ig reminder sent: {p["id"]}')

    # ۵) پیام کنترلی که متنش با آخرین ویرایش فرق دارد (مثلاً پس از تغییر کد ربات) به‌روز می‌شود
    if review:
        for p in posts:
            st = state['posts'].get(p['id'])
            if st and st.get('control_id') and st.get('control_sig') != control_sig(p, st):
                refresh_control(review, p, st)
                save_json(STATE, state)
    return 0


if __name__ == '__main__':
    sys.exit(main())
