# APHD — سامانهٔ انتشار رسانهٔ مجاز Pornhub در تلگرام

این README فارسی، راهنمای اصلی راه‌اندازی و تست است. سیستم برای یک منبع (Pornhub) طراحی شده است: برنامهٔ محلی Windows، با Chrome قابل‌مشاهده و تأیید دستی سن در صورت نیاز، نامزدهای مجاز را کشف و manifest کوچک را به صف D1 می‌فرستد؛ GitHub Actions از صف دانلود و با MTProto آپلود می‌کند. کوکی Chrome برای کشف در رایانه می‌ماند؛ دانلود GitHub از Environment Secret جداگانه استفاده می‌کند. VPS لازم نیست، ولی برای اجرای زمان‌بندی‌شده، رایانه باید روشن و کاربر وارد Windows باشد.

## پایداری و بازیابی

- وضعیت jobها در D1 ذخیره می‌شود و workflow بازیابی هر ساعت jobهای باقی‌مانده را بررسی می‌کند.
- GitHub Actions هر اجرا را پیش از سقف زمانی تقریبی ۶ ساعت، در ۳۵۰ دقیقه متوقف می‌کند. اجرای بعدی از وضعیت D1 ادامه می‌دهد؛ رسانه‌های تکمیل‌شده دوباره پردازش یا منتشر نمی‌شوند.
- runner موقت است؛ اگر وسط دانلود متوقف شود، فایل نیمه‌کاره از دست می‌رود و همان فایل دوباره دانلود می‌شود. Secrets و تنظیمات دوباره لازم نیست.
- زمان‌بندی خودکار GitHub فقط پس از قرارگرفتن workflowها روی شاخهٔ پیش‌فرض فعال می‌شود. روی شاخهٔ تست، می‌توان workflowها را دستی اجرا کرد.

## وضعیت و محدودیت مهم

تست‌های محلی آماده‌اند، اما تست زندهٔ Telegram هنوز انجام نشده است. فایل‌های بالای ۵۰ مگابایت در سقف کلی حجم مجازند؛ workflow جداگانهٔ `Telegram large-file smoke test` یک آزمون سریع و دستی برای سنجش مسیر ۵۱MB فراهم می‌کند. هیچ سرویس پولی خودکار فعال نمی‌شود.

# راهنمای راه‌اندازی فارسی

## ۰) نکات پیش از راه‌اندازی

- روی Windows، Chrome محلی با پروفایل جداگانه فقط لینک‌های صفحه‌های عمومی را جمع می‌کند؛ اگر صفحهٔ تأیید سن آمد، کاربر آن را دستی تأیید می‌کند. هیچ yt-dlp یا بررسی metadata روی رایانهٔ محلی انجام نمی‌شود.
- لینک‌ها به صف URL در D1 فرستاده می‌شوند. GitHub Actions با yt-dlp اطلاعات ویدیو را می‌سنجد و فقط پس از عبور از allowlist، مجوز Worker و فیلترهای موجود، دانلود را انجام می‌دهد. نشست/کوکی Chrome محلی به Worker یا GitHub فرستاده نمی‌شود؛ Actions در صورت نیاز از secret جداگانهٔ `PORNHUB_COOKIES` استفاده می‌کند.
- فقط Creatorهایی را وارد allowlist کنید که مجوز بازنشر مستندشان را دارید و سن قانونی/رضایت را تأیید کرده‌اید. تأیید سن به‌تنهایی مجوز بازنشر نیست. اگر صفحهٔ محلی HTTP 410 یا محدودیت دیگری نشان داد، برنامه متوقف می‌شود و آن را دور نمی‌زند.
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

پس از اجرای migrationهای `0004` و `0005` و deploy، عضویت اجباری را از خود ربات مدیریت کنید: `/sponsors` فهرست و دکمهٔ حذف را نشان می‌دهد و `/sponsor_add` یک راهنمای مرحله‌ای برای انتخاب کانال، لینک عضویت و شرط پایان باز می‌کند. ربات باید در کانال مدیر باشد. شرط پایان را می‌توانید «پس از N ساعت» یا «پس از N عضو تأییدشده از طریق ربات» بگذارید؛ Cron هر دقیقه کمپین منقضی/تکمیل‌شده را از عضویت اجباری خارج می‌کند. شمار عضو یعنی کاربر یکتایی که عضویت او توسط ربات تأیید شده، نه تعداد کل اعضای کانال. برای انتشار هم `/set publish_times 12:00,15:00,18:00,21:00,00:00` را به‌کار ببرید؛ `/approve ID` فقط slot بعدی را رزرو می‌کند. `manual_approval` به‌صورت پیش‌فرض true باقی می‌ماند. Migration `0004` لینک‌های رسانه‌های منتشرشده را برای چند بیننده قابل‌استفاده می‌کند و محدودیت درخواست هر کاربر همچنان برقرار است.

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

در GitHub، یک Environment به نام `telegram-processing` بسازید و Secretهای لازم را در همان Environment ثبت کنید. workflow بازیابی ساعتی از صف D1 پردازش می‌کند؛ کشف URL در GitHub انجام نمی‌شود و از برنامهٔ محلی Chrome استفاده می‌کند. زمان هر job روی ۳۵۰ دقیقه تنظیم شده تا قبل از سقف تقریبی ۶ساعته تمام شود.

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
| `WORKER_BASE_URL` | `https://<worker>.<account>.workers.dev`؛ همین مقدار در `.env` محلی هم لازم است |
| `STORAGE_CHANNEL_ID` | شناسهٔ عددی کانال خصوصی |
| `TELEGRAM_TEST_RECIPIENT_ID` | شناسهٔ عددی گیرندهٔ آزمایشی؛ گیرنده باید قبلاً ربات را `/start` کرده باشد |
| `DISCOVERY_BATCH_SIZE` | محلی؛ نامزدهای ارسالی در هر اجرا؛ پیش‌فرض/حداکثر ۵۰ |
| `PORN_DISCOVERY_URLS` | محلی و اختیاری؛ listingهای HTTPS عمومی؛ خالی = صفحات پیش‌فرض |
| `MIN_VIEWS` / `MAX_VIDEO_AGE_DAYS` | محلی؛ حداقل ۵۰٬۰۰۰ بازدید و حداکثر ۳۰ روز؛ قابل شل‌کردن نیست |
| `MAX_DISCOVERY_SCAN` | محلی؛ سقف بررسی؛ پیش‌فرض/حداکثر ۲۵۰ |
| `PH_BROWSER_PROFILE_DIR` | محلی و اختیاری؛ مسیر پروفایل Chrome مخصوص APHD؛ پیش‌فرض زیر `%LOCALAPPDATA%` |
| `CHROME_AGE_WAIT_SECONDS` | محلی؛ انتظار برای تأیید دستی و ظاهرشدن لینک‌ها؛ پیش‌فرض ۱۸۰ ثانیه |
| `PH_AUTHORIZED_CREATOR_IDS` | محلی و GitHub؛ Creator IDهای مجاز جداشده با کاما؛ `*` فقط برای مجوز واقعاً فراگیر |
| `MAX_MEDIA_BYTES` | `1073741824` برای سقف اولیهٔ ۱ GiB |
| `MEDIA_CATEGORY` | مثلاً `general` |

مدیر سیستم باید برای هر Creator ID مجاز، از گفت‌وگوی خصوصی Bot دستور زیر را بفرستد و توضیح/شناسهٔ مدرک مجوز را ثبت کند. برای مجوز واقعاً فراگیر می‌توان `*` را به‌کار برد؛ این فقط اظهار مدیر است، نه راستی‌آزمایی مستقل:

```text
/authorize CREATOR_ID شرح_مدرک_مجوز_بازنشر
```

`PH_AUTHORIZED_CREATOR_IDS` و رکورد `/authorize` باید منطبق باشند؛ `*` فقط برای مجوز واقعاً فراگیر است و این اظهار مدیر راستی‌آزمایی حقوق نیست. نامزدها دست‌کم ۵۰٬۰۰۰ بازدید، حداکثر ۳۰ روز سن و فرمت عمومی 360p تا 720p دارند. برنامهٔ محلی Chrome پس از تأیید دستی سن، هر batch حداکثر ۲۰۰ URL را به Worker می‌فرستد؛ GitHub Actions حداکثر ۲۰ مورد را در هر اجرا آماده می‌کند. `manual_approval=true` یعنی هر رسانه باید با `/approve ID` تأیید شود؛ این فرمان نزدیک‌ترین slot آزاد انتشار تهران را رزرو می‌کند، نه انتشار فوری. زمان‌های پیش‌فرض ۱۲، ۱۵، ۱۸، ۲۱ و ۰۰ هستند و Worker هر دقیقه slotهای موعدرسیده را می‌فرستد. رایانه برای اجرای Task Scheduler باید روشن و کاربر وارد Windows باشد.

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


## کشف محلی با Chrome و ارسال خودکار به صف

1. در ریشهٔ پروژه روی Windows، محیط و وابستگی‌ها را یک‌بار آماده کن:
   ```cmd
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r processor\browser-requirements.txt
   if not exist .env copy .env.example .env
   ```
   Chrome پایدار باید نصب باشد. وابستگی Playwright فقط برای کنترل پنجرهٔ Chrome استفاده می‌شود؛ پروفایل مرورگر در `%LOCALAPPDATA%\APHD\DiscoveryChromeProfile` می‌ماند.
2. در `.env` محلی، `WORKER_BASE_URL` و `PROCESSOR_API_KEY` را تنظیم کن؛ برای پیدا کردن یا submit کردن URLها، allowlist محلی لازم نیست. مقدار `PROCESSOR_API_KEY` همان Secret سمت Worker است و فقط روی کامپیوتر خودت نگه داشته می‌شود. `PH_AUTHORIZED_CREATOR_IDS` و مجوز Creator در GitHub/Worker بررسی می‌شوند.
3. یک‌بار `scripts\discover-only.cmd` را اجرا کن. Chrome باز می‌شود؛ اگر تأیید سن خواست، خودت در همان پنجره تأیید کن. این فرمان فقط URLهای ویدیو را نشان می‌دهد؛ metadata یا دانلود محلی ندارد.
4. پس از دیدن URLها، `scripts\discover-submit.cmd` را اجرا کن. حداکثر ۲۰۰ URL در هر batch به صف D1 فرستاده می‌شود؛ کوکی Chrome یا فایل رسانه ارسال نمی‌شود. GitHub Actions هر ساعت URLها را می‌گیرد، با yt-dlp metadata و فیلترهای موجود را بررسی می‌کند و حداکثر ۲۰ مورد واجدشرایط را در هر اجرا آماده می‌کند.
5. برای اجرای روزانه، Task Scheduler را طوری تنظیم کن که `scripts\discover-submit.cmd` را در زمان ورود کاربر اجرا کند و گزینهٔ **Run only when user is logged on** فعال باشد. رایانه باید روشن و کاربر وارد Windows باشد تا Chrome قابل‌نمایش باشد؛ اگر تأیید سن دوباره ظاهر شود، آن را دستی بزن. اگر لینک‌ها ظاهر نشوند یا صفحه خطا بدهد، چیزی submit نمی‌شود.

پس از ادغام این تغییر، در پوشهٔ `backend/worker`، migration جدید را روی D1 اعمال و Worker را deploy کن:

```cmd
npx wrangler d1 migrations apply aphd-media --remote
npx wrangler deploy
```

`PH_AUTHORIZED_CREATOR_IDS` و تأیید مجوز Creator همچنان در سمت GitHub/Worker بررسی می‌شوند.

کوکی Chrome محلی به GitHub نمی‌رود؛ در صورت نیاز، GitHub Actions از Environment Secret جداگانهٔ `PORNHUB_COOKIES` استفاده می‌کند. این کار دسترسی به همهٔ URLها یا مجوز بازنشر را تضمین نمی‌کند.

## وضعیت اعتبارسنجی

آخرین اعتبارسنجی محلی این تغییر: ۳۷ تست Python و ۱۷ تست Worker موفق شدند؛ typecheck نیز موفق بود. اجرای واقعی Chrome روی Windows و کشف/ارسال زندهٔ URLها هنوز باید روی دستگاه کاربر آزمایش شود. این تست‌ها deploy واقعی D1/Worker، دسترسی زنده به Pornhub، یا انتقال/انتشار Telegram را تأیید نمی‌کنند.
