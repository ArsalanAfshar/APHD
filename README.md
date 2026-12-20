# APHD — سامانهٔ انتشار رسانهٔ مجاز Pornhub در تلگرام

این README فارسی، راهنمای اصلی راه‌اندازی و تست است. سیستم برای یک منبع (Pornhub) طراحی شده است: GitHub Actions در زمان‌بندی روزانه نامزدها را با yt-dlp کشف و manifest کوچک را به Worker می‌فرستد؛ jobهای Actions از صف D1 دانلود و با MTProto آپلود می‌کنند. در صورت تنظیم secret کوکی، فایل موقت فقط هنگام اجرای job ساخته و پاک می‌شود. اجرای روزمره به روشن‌بودن رایانهٔ Windows نیاز ندارد؛ Cloudflare برای webhook، D1 و صف‌هاست.

## پایداری و بازیابی

- وضعیت jobها در D1 ذخیره می‌شود و workflow بازیابی هر ساعت jobهای باقی‌مانده را بررسی می‌کند.
- GitHub Actions هر اجرا را پیش از سقف زمانی تقریبی ۶ ساعت، در ۳۵۰ دقیقه متوقف می‌کند. اجرای بعدی از وضعیت D1 ادامه می‌دهد؛ رسانه‌های تکمیل‌شده دوباره پردازش یا منتشر نمی‌شوند.
- runner موقت است؛ اگر وسط دانلود متوقف شود، فایل نیمه‌کاره از دست می‌رود و همان فایل دوباره دانلود می‌شود. Secrets و تنظیمات دوباره لازم نیست.
- زمان‌بندی خودکار GitHub فقط پس از قرارگرفتن workflowها روی شاخهٔ پیش‌فرض فعال می‌شود. روی شاخهٔ تست، می‌توان workflowها را دستی اجرا کرد.

## وضعیت و محدودیت مهم

تست‌های محلی آماده‌اند، اما تست زندهٔ Telegram هنوز انجام نشده است. فایل‌های بالای ۵۰ مگابایت در سقف کلی حجم مجازند؛ workflow جداگانهٔ `Telegram large-file smoke test` یک آزمون سریع و دستی برای سنجش مسیر ۵۱MB فراهم می‌کند. هیچ سرویس پولی خودکار فعال نمی‌شود.

# راهنمای راه‌اندازی فارسی

## ۰) نکات پیش از راه‌اندازی

- workflow روزانهٔ GitHub Actions تا ۵۰ نامزد فیلترشده را کشف و به صف D1 می‌فرستد؛ workflow ساعتی از صف پردازش می‌کند. پس از تنظیم اولیه، اجرای روزمره به رایانهٔ Windows کاربر نیاز ندارد.
- در صورت انتخاب، می‌توان محتوای cookie jar متعلق به خود کاربر را یک‌بار به‌صورت GitHub Environment Secret با نام `PORNHUB_COOKIES` ثبت کرد. workflow آن را فقط در فایل موقت runner می‌نویسد و پس از اجرا پاک می‌کند؛ cookie را در چت، فایل مخزن یا log قرار ندهید. cookie فقط دسترسی حساب را می‌دهد و مجوز بازنشر ایجاد نمی‌کند.
- فقط Creatorهایی را وارد allowlist کنید که مجوز بازنشر مستندشان را دارید و سن قانونی/رضایت را تأیید کرده‌اید. Cookie، 410 را تضمیناً رفع نمی‌کند؛ اگر سایت همچنان درخواست را رد کرد، توقف کنید و محدودیت را دور نزنید.
- در حالت پیش‌فرض هر رسانه نیازمند تأیید دستی ادمین است (`/approve ID`). فایل‌های بالای ۵۰ مگابایت تا سقف کلی فایل وارد مسیر عادی می‌شوند؛ تست سریع جداگانه برای سنجش مسیر Telegram وجود دارد.
- مسیر پردازش، فایل را فقط با MTProto حساب شخصیِ دارای مجوز به کانال خصوصی آرشیو آپلود می‌کند؛ انتخاب `auto` یا Bot API در Processor رد می‌شود و Secret توکن ربات اصلاً به workflow پردازش داده نمی‌شود. ارسال خصوصی به کاربر با Bot API `copyMessage` انجام می‌شود. فایل >۵۰MB قفل جداگانه ندارد؛ بااین‌حال رفتار واقعی Telegram برای انتقال بزرگ باید با تست زنده سنجیده شود و تضمین نشده است.
- سقف runner استاندارد فعلاً ۱ GiB و شرط فضای آزاد `3 × اندازه فایل + 3 GiB` است. عدد آزاد واقعی را خود workflow با `df` می‌سنجد.
- پیام‌های دریافت‌شده حذف می‌شوند، اما هدف ۲۰ ثانیه best-effort است؛ حذف از دستگاه کاربر یا کانال آرشیو را تضمین نمی‌کند.
- هیچ سرویس پولی را فعال نکنید. اگر Cloudflare/GitHub درخواست ارتقای پولی کرد، متوقف شوید و سهمیه‌ها را بررسی کنید.

## ۱) ساخت ربات و کانال‌های تلگرام

1. با `@BotFather` یک bot بسازید و **توکن را فقط به‌عنوان Secret** نگه دارید.
2. یک کانال عمومی برای پیش‌نمایش بسازید. Bot را administrator کنید و اجازهٔ انتشار پیام بدهید.
3. یک کانال خصوصی برای نگهداری فایل بسازید. حساب MTProto آپلودکننده را administrator کنید و اجازهٔ پست بدهید. Bot را هم administrator کنید تا بتواند پیام ذخیره‌شده را در `copyMessage` بخواند.
4. از BotFather نام کاربری bot را بردارید، بدون `@`.
5. شناسهٔ عددی ادمین سیستم را بردارید (نه username).
6. پیش از POC، از حساب گیرنده یک بار به bot پیام `/start` بدهید؛ bot نمی‌تواند گفت‌وگوی خصوصیِ شروع‌نشده را آغاز کند.
7. تنظیم محافظت محتوا/«Restrict saving content» کانال آرشیو را خاموش نگه دارید؛ بات نباید محدودیت کانال را دور بزند.

## ۲) آماده‌سازی MTProto

1. از پورتال رسمی `my.telegram.org`، برای یک Telegram application مقدار `api_id` و `api_hash` بگیرید.
2. روی دستگاه مورداعتماد خودتان، نه در Actions، محیط Python 3.12 بسازید و Telethon را نصب کنید:

   ```bash
   python -m venv .venv
   . .venv/bin/activate
   pip install 'Telethon>=1.42.0'
   ```

3. `TELEGRAM_API_ID` و `TELEGRAM_API_HASH` را موقتاً در محیط محلی بگذارید و اجرا کنید:

   ```bash
   python processor/create_mtproto_session.py
   ```

4. شماره، کد ورود و در صورت نیاز رمز دومرحله‌ای را فقط در ترمینال محلی وارد کنید. رشتهٔ Session خروجی، **اعتبارنامهٔ کامل حساب** است: آن را در چت، issue، log یا Git نگذاشته و به هیچ‌کس نفرستید.
5. برای POC، یک نشست MTProto جداگانه برای حساب گیرنده هم ایجاد کنید؛ آن را با Secret `TELEGRAM_TEST_RECEIVER_SESSION` ثبت کنید.
6. بهتر است حساب آپلودکننده اختصاصی باشد و فقط به کانال خصوصی ذخیره‌سازی دسترسی داشته باشد. هرگز نشست شخصی اصلی را در مخزن عمومی نگه ندارید.

## ۳) Cloudflare Worker، D1 و Queues

از ریشهٔ مخزن:

```bash
cd backend/worker
npm install
npx wrangler login
npx wrangler d1 create aphd-media
```

شناسهٔ D1 را در `backend/worker/wrangler.toml` به‌جای `REPLACE_WITH_CLOUDFLARE_D1_DATABASE_ID` قرار دهید. در همان فایل مقدار `TELEGRAM_BOT_USERNAME`، `PUBLIC_CHANNEL_ID` و `STORAGE_CHANNEL_ID` را تنظیم کنید. شناسهٔ کانال‌ها باید عددی (برای کانال معمولاً با `-100` شروع می‌شود) باشد.

صف‌ها و DLQها را بسازید:

```bash
npx wrangler queues create aphd-delivery
npx wrangler queues create aphd-delete
npx wrangler queues create aphd-delivery-dlq
npx wrangler queues create aphd-delete-dlq
```

سپس migration را روی D1 اجرا کنید:

```bash
npx wrangler d1 migrations apply aphd-media --remote
```

مقادیر حساس را به‌صورت Cloudflare Secrets ثبت کنید (از مقدار نمونه استفاده نکنید):

```bash
npx wrangler secret put TELEGRAM_BOT_TOKEN
npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
npx wrangler secret put TELEGRAM_ADMIN_ID
npx wrangler secret put PROCESSOR_API_KEY
npx wrangler secret put TOKEN_ENCRYPTION_KEY
```

مقادیر تصادفی را محلی بسازید; آن‌ها را داخل مخزن ننویسید:

```bash
openssl rand -hex 32   # برای TELEGRAM_WEBHOOK_SECRET و PROCESSOR_API_KEY، جداگانه
openssl rand -hex 32   # TOKEN_ENCRYPTION_KEY: دقیقاً ۶۴ رقم hex
```

در Cloudflare برای Worker هم Variables تنظیم کنید: `TELEGRAM_BOT_USERNAME`، `PUBLIC_CHANNEL_ID`، `STORAGE_CHANNEL_ID`. مقدارهای Variables در `wrangler.toml` placeholder هستند؛ پیش از deploy حتماً عوضشان کنید.

Deploy و سلامت:

```bash
npx wrangler deploy
curl https://<worker-name>.<account>.workers.dev/health
```

در صورت درخواست plan پولی برای Queue یا هر binding، این راهنما را متوقف کنید؛ ارتقای خودکار نکنید.

## ۴) تنظیم Webhook تلگرام

پس از deploy، URL Worker را روی BotFather/Telegram تنظیم کنید. در ترمینال امن، متغیرهای `TELEGRAM_BOT_TOKEN` و `TELEGRAM_WEBHOOK_SECRET` را export کنید و اجرا کنید:

```bash
curl --fail --silent --show-error \
  --data-urlencode "url=https://<worker-name>.<account>.workers.dev/telegram/webhook" \
  --data-urlencode "secret_token=$TELEGRAM_WEBHOOK_SECRET" \
  "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook"
```

Secret webhook header توسط Worker بررسی می‌شود. توکن را در URL ذخیره‌شده در مستندات عمومی یا log قرار ندهید.

## ۵) GitHub Actions و Secrets

در GitHub، یک Environment به نام `telegram-processing` بسازید. دسترسی به آن را به افراد قابل اعتماد محدود کنید و Secretها را در سطح همین Environment ثبت کنید. مخزن خصوصی توصیه می‌شود؛ پردازش صف با `workflow_dispatch` دستی یا workflow بازیابی ساعتی انجام می‌شود؛ هیچ‌کدام روی `pull_request` اجرا نمی‌شوند. زمان هر job روی ۳۵۰ دقیقه تنظیم شده تا قبل از سقف تقریبی ۶ساعته تمام شود.

**بازیابی پس از توقف Actions:** وضعیت کارها در D1 می‌ماند، نه روی runner. هر رسانهٔ تکمیل‌شده با شناسهٔ منبع و SHA-256 دوباره آپلود/منتشر نمی‌شود. اگر runner وسط یک فایل متوقف شود، فایل موقت همان runner از بین می‌رود و در اجرای بعدی از منبع دوباره دانلود می‌شود؛ اما لازم نیست Secrets یا تنظیمات را دوباره وارد کنید. lease کار بعد از ۶ ساعت منقضی می‌شود و اجرای ساعتی بعدی آن را دوباره claim می‌کند. workflow زمان‌بندی‌شدهٔ GitHub فقط بعد از قرارگرفتن workflowها روی شاخهٔ پیش‌فرض مخزن اجرا می‌شود؛ روی شاخهٔ فعلی می‌توانید از `workflow_dispatch` برای تست دستی استفاده کنید.

**Environment secrets:**

| نام | مقدار |
|---|---|
| `PROCESSOR_API_KEY` | همان مقدار Secret سمت Worker |
| `TELEGRAM_BOT_TOKEN` | توکن BotFather؛ برای Worker و workflow تست سریع، نه workflow پردازش محتوا |
| `TELEGRAM_API_ID` | API ID عددی MTProto |
| `TELEGRAM_API_HASH` | API hash MTProto |
| `TELEGRAM_MT_SESSION` | نشست حساب آپلودکننده |
| `TELEGRAM_TEST_RECEIVER_SESSION` | فقط برای اجرای POC؛ نشست جداگانهٔ گیرنده |
| `PORNHUB_COOKIES` | اختیاری؛ cookie jar با قالب Netscape برای حساب خودتان؛ به‌صورت Environment Secret، منقضی‌شدنش ممکن است نیازمند تعویض باشد |

**Environment variables:**

| نام | مقدار نمونه/کاربرد |
|---|---|
| `WORKER_BASE_URL` | `https://<worker>.<account>.workers.dev` |
| `STORAGE_CHANNEL_ID` | شناسهٔ عددی کانال خصوصی |
| `TELEGRAM_TEST_RECIPIENT_ID` | شناسهٔ عددی گیرندهٔ آزمایشی؛ گیرنده باید قبلاً ربات را `/start` کرده باشد |
| `DISCOVERY_BATCH_SIZE` | تعداد نامزدهای ارسالی در هر اجرای کشف؛ پیش‌فرض/حداکثر ۵۰ |
| `PORN_DISCOVERY_URLS` | اختیاری؛ صفحات HTTPS عمومی برای کشف؛ خالی = صفحات پیش‌فرض |
| `MIN_VIEWS` / `MAX_VIDEO_AGE_DAYS` | حداقل ۵۰٬۰۰۰ بازدید و حداکثر ۳۰ روز؛ قابل شل‌کردن نیست |
| `MAX_DISCOVERY_SCAN` | سقف نامزدهای بررسی؛ پیش‌فرض/حداکثر ۲۵۰ |
| `PH_AUTHORIZED_CREATOR_IDS` | Creator IDهای مجاز جداشده با کاما؛ `*` فقط برای دامنهٔ مجوز واقعاً فراگیر |
| `MAX_MEDIA_BYTES` | `1073741824` برای سقف اولیهٔ ۱ GiB |
| `MEDIA_CATEGORY` | مثلاً `general` |

مدیر سیستم باید برای هر Creator ID مجاز، از گفت‌وگوی خصوصی Bot دستور زیر را بفرستد و توضیح/شناسهٔ مدرک مجوز را ثبت کند. برای مجوز واقعاً فراگیر می‌توان `*` را به‌کار برد؛ این فقط اظهار مدیر است، نه راستی‌آزمایی مستقل:

```text
/authorize CREATOR_ID شرح_مدرک_مجوز_بازنشر
```

`PH_AUTHORIZED_CREATOR_IDS` و رکورد `/authorize` باید منطبق باشند؛ `*` فقط برای مجوز واقعاً فراگیر است و این اظهار مدیر راستی‌آزمایی حقوق نیست. نامزدها دست‌کم ۵۰٬۰۰۰ بازدید، حداکثر ۳۰ روز سن و فرمت عمومی 360p تا 720p دارند. workflow روزانهٔ `Discover authorized Pornhub candidates` حداکثر ۵۰ نامزد را کشف و به Worker می‌فرستد؛ workflow بازیابی هر ساعت حداکثر ۱۰ مورد را از صف پردازش می‌کند. هر ۵۰ مورد ممکن است طی چند اجرای ساعتی پردازش شوند. زمان‌بندی GitHub فقط پس از قرارگرفتن workflowها روی شاخهٔ پیش‌فرض فعال می‌شود.

## ۶) تست سریع فایل بالای ۵۰MB

برای سنجش سریع مسیر Telegram، workflow دستی **Telegram large-file smoke test** یک فایل مصنوعی ۵۱٬۰۰۰٬۰۰۱ بایتی می‌سازد، با MTProto در کانال آرشیو می‌گذارد و با Bot API `copyMessage` به گیرندهٔ آزمایشی می‌فرستد. دانلود دوباره و checksum انجام نمی‌شود تا تست سریع‌تر باشد؛ سقف اجرا ۲۰ دقیقه است.

در Environment `telegram-processing` این موارد لازم‌اند:
- Secrets: `TELEGRAM_API_ID`، `TELEGRAM_API_HASH`، `TELEGRAM_MT_SESSION`، `TELEGRAM_BOT_TOKEN`.
- Variables: `STORAGE_CHANNEL_ID`، `TELEGRAM_TEST_RECIPIENT_ID`.
- ربات و حساب آپلودکننده به کانال آرشیو دسترسی داشته باشند؛ گیرندهٔ خصوصی قبلاً به ربات `/start` داده باشد.

در GitHub بروید به **Actions → Telegram large-file smoke test → Run workflow**. نتیجهٔ موفق یعنی MTProto این فایل را در کانال گذاشته و Bot API درخواست کپی رسانه را پذیرفته است؛ این آزمون checksum، همهٔ اندازه‌ها تا ۱ GiB یا تضمین عمومی Telegram را ثابت نمی‌کند. در پایان فایل‌های تست پاک می‌شوند، تا جایی که Telegram اجازه دهد. این تست باید بعد از ادغام workflow در شاخهٔ پیش‌فرض در فهرست Actions ظاهر شود.

برای تست کامل‌تر و کندتر با دانلود گیرنده و checksum، اسکریپت محلی موجود است. فایل مصنوعی >۵۰٬۰۰۰٬۰۰۰ بایت بسازید و Secret جداگانهٔ `TELEGRAM_TEST_RECEIVER_SESSION` را هم آماده کنید:

```bash
dd if=/dev/urandom of=/tmp/aphd-poc-55m.bin bs=1M count=55 status=progress
python processor/large_file_poc.py /tmp/aphd-poc-55m.bin
```

POCها اختیاری‌اند و قفل ۵۰MB نیست. سقف فایل همچنان `MAX_MEDIA_BYTES` است (حداکثر ۱ GiB روی runner استاندارد) و فضای آزاد واقعی می‌تواند سقف عملی را پایین بیاورد. تست زندهٔ این پروژه هنوز انجام نشده است.

## ۷) تست‌ها و اجرای محلی Worker

```bash
python -m pip install -r processor/requirements.txt
python -m pytest -q
cd backend/worker
npm install
npm test
npm run typecheck
npx wrangler dev
```

پیش از انتشار واقعی، در محیط تست Telegram وب‌هوک، Bot API مجاز و MTProto را جداگانه آزمایش کنید. unit tests و SQLite schema tests، تست زندهٔ Telegram/Cloudflare نیستند.

## ۸) دستورات ادمین و عیب‌یابی

- `/admin` — فهرست دستورات.
- `/status` — شمارش رسانه، تحویل و taskهای حذف.
- `/pause` و `/resume` — توقف/ادامهٔ انتشار.
- `/approve ID` و `/reject ID` — تأیید دستی یا رد رسانه.
- `/set deletion_seconds 20` — زمان هدف حذف (۵ ثانیه تا ۴۸ ساعت).
- `/set token_ttl_seconds 2592000`، `/set max_requests_per_hour 5`.
- `/set manual_approval false` — غیرفعال‌کردن تأیید دستی؛ فقط با پذیرش ریسک حقوقی/عملیاتی.
- `/set max_media_bytes 1073741824` — Worker سقف را نیز کنترل می‌کند.
- `/disable_creator CREATOR_ID` — غیرفعال‌کردن Creator.
- `/retry_job ID` — تلاش دوباره برای job پردازشی که پس از چند خطا متوقف شده است.

**خطاهای رایج:**

- `source_not_authorized`: Creator ID در D1 با `/authorize` ثبت نشده یا غیرفعال است.
- آداپتر `Pornhub` را تشخیص نمی‌دهد/Creator ID ندارد: صفحه یا extractor تغییر کرده؛ مورد را رد کنید، به‌جای کوکی یا دورزدن، بررسی و اصلاح قانونی/فنی انجام شود.
- `copyMessage` خطا می‌دهد: بررسی کنید Bot در کانال خصوصی administrator باشد، پیام آرشیو وجود داشته باشد و محتوای محافظت‌شده نباشد.
- MTProto `not authorized`: نشست باید محلی تولید و به‌عنوان Secret درست ثبت شود؛ هیچ OTP/2FA را در Actions وارد نکنید.
- `Insufficient runner disk`: `MAX_MEDIA_BYTES` را پایین بیاورید؛ runner بزرگ‌تر یا VPS تهیه نکنید مگر جداگانه و با تأیید هزینه.
- حذف دیر شد: ۲۰ ثانیه تضمین نیست. D1 وضعیت task را بررسی کنید؛ خطاهای 429 طبق `retry_after` دوباره زمان‌بندی می‌شوند. `dead` نیازمند بررسی ادمین است.
- انتشار `uncertain`: Bot API ممکن است پیام را پذیرفته باشد اما Worker پاسخ را در D1 ثبت نکرده باشد؛ برای جلوگیری از انتشار تکراری، خودکار دوباره منتشر نمی‌شود. کانال را دستی بررسی کنید.

## متغیرها و اسرار

| نام | محل | توضیح |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Worker Secret و Environment Secret تست سریع | فقط Bot API؛ در workflow پردازش دوره‌ای استفاده نمی‌شود |
| `TELEGRAM_WEBHOOK_SECRET` | Worker Secret | مقدار `secret_token` برای Webhook |
| `TELEGRAM_ADMIN_ID` | Worker Secret | شناسهٔ عددی ادمین مجاز |
| `PROCESSOR_API_KEY` | Worker Secret و GitHub Environment Secret | احراز endpoint داخلی پردازش |
| `TOKEN_ENCRYPTION_KEY` | Worker Secret | ۳۲ بایت کلید AES-GCM به hex؛ token خام در D1 ذخیره نمی‌شود |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | فقط GitHub Environment Secret | برنامهٔ MTProto |
| `TELEGRAM_MT_SESSION` | فقط GitHub Environment Secret | نشست حساب آپلودکننده |
| `TELEGRAM_TEST_RECEIVER_SESSION` | فقط POC Environment Secret | نشست گیرنده برای بررسی MTProto/SHA-256 |
| `PUBLIC_CHANNEL_ID` | Worker Variable | کانال عمومی پیش‌نمایش |
| `STORAGE_CHANNEL_ID` | Worker Variable و GitHub Environment Variable | کانال خصوصی آرشیو |
| `TELEGRAM_TEST_RECIPIENT_ID` | GitHub Environment Variable | شناسهٔ عددی گیرندهٔ تست سریع >۵۰MB |
| `TELEGRAM_BOT_USERNAME` | Worker Variable | نام bot بدون `@` |
| `WORKER_BASE_URL` | GitHub Environment Variable | URL Worker |
| `PH_AUTHORIZED_CREATOR_IDS` | GitHub Environment Variable | allowlist Creator IDها؛ `*` فقط با مجوز کلی واقعی |
| `MAX_MEDIA_BYTES` | GitHub Environment Variable | حداکثر حجم پردازش؛ پیش‌فرض 1 GiB |
| `MEDIA_CATEGORY` | GitHub Environment Variable | دستهٔ ثبت‌شده برای ورودی‌ها |
| `MAX_ITEMS_PER_RUN` | GitHub Environment Variable | سقف پردازش هر اجرای Actions؛ پیش‌فرض ۱۰، حداکثر ۵۰ |


## کشف خودکار GitHub بدون اجرای روزانه روی کامپیوتر

1. در GitHub، به **Settings → Environments → `telegram-processing` → Add secret** برو و secret با نام دقیق `PORNHUB_COOKIES` بساز. مقدار باید cookie jar حساب خودت با قالب Netscape باشد؛ مقدار cookie را در چت یا مخزن قرار نده.
2. این secret اختیاری است: اگر ثبت شود، GitHub Actions آن را برای کشف و دانلود به yt-dlp می‌دهد؛ فایل فقط در پوشهٔ موقت runner ساخته و پس از job پاک می‌شود. اگر session منقضی شود باید secret را به‌روزرسانی کنی. بدون cookie هم workflow اجرا می‌شود، ولی ممکن است سایت 410 بدهد.
3. بعد از قرارگرفتن workflowها روی شاخهٔ پیش‌فرض مخزن، **Discover authorized Pornhub candidates** روزانه حداکثر ۵۰ نامزد را به صف D1 می‌فرستد و workflow بازیابی هر ساعت حداکثر ۱۰ مورد را پردازش می‌کند. نیازی نیست رایانهٔ شخصی روشن باشد.
4. برای تست اولیه، در **Actions → Discover authorized Pornhub candidates → Run workflow** یک اجرا انجام بده. موفقیت discovery تضمین‌شده نیست؛ cookie هم ممکن است خطای 410 را رفع نکند.
5. اسکریپت‌های `scripts\discover-only.cmd` و `scripts\discover-submit.cmd` فقط برای اجرای اختیاری محلی‌اند؛ برای زمان‌بندی GitHub لازم نیستند.

## وضعیت اعتبارسنجی

اعتبارسنجی این نسخه: ۳۷ تست Python و ۱۴ تست Worker محلی موفق شدند؛ TypeScript typecheck و اجرای ترتیبی migrationهای `0001` و `0002` روی SQLite محلی هم موفق بود. این‌ها تست زندهٔ Pornhub، deploy واقعی D1/Worker، یا انتقال/انتشار Telegram را تأیید نمی‌کنند. تست سریع و تست کامل محلی Telegram همچنان نیازمند اجرای زنده‌اند؛ مجازبودن اندازهٔ >۵۰MB به معنی تضمین پذیرش Telegram نیست.
