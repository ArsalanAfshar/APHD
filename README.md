# APHD — سامانهٔ انتشار رسانهٔ مجاز Pornhub در تلگرام

این README فارسی، راهنمای اصلی راه‌اندازی و تست است. سیستم برای یک منبع طراحی شده است: فایل یک‌کلیکی ویندوز، لینک‌های صفحات فهرست عمومی را با Chrome قابل‌مشاهده جمع می‌کند؛ تصاویر، thumbnailها و ویدیوها مسدود و مخفی‌اند و کاربر پیام تأیید سن را خودش در صفحه می‌زند. دو workflow دستی GitHub Actions وجود دارد: یکی URLهای موجود در صف D1 را پردازش می‌کند و دیگری فقط انتشارهای ناموفقِ thumbnail را تعمیر و دوباره صف‌بندی می‌کند. کشف محلی و پردازش صف دو مرحلهٔ جدا هستند.

## پایداری و بازیابی

- وضعیت URLها و jobها در D1 پایدار است؛ workflow پردازش صف را فقط هنگام اجرای دستی می‌خواند و workflow تعمیر، فقط هنگام اجرای دستی، خطاهای thumbnail را بازیابی می‌کند.
- GitHub Actions هر اجرا را در ۳۵۰ دقیقه متوقف می‌کند. اگر صف کامل نشود، اجرای دستی بعدی از وضعیت پایدار D1 ادامه می‌دهد؛ رسانه‌های تکمیل‌شده دوباره پردازش نمی‌شوند.
- runner موقت است؛ اگر وسط دانلود متوقف شود، فایل نیمه‌کاره پاک می‌شود و همان مورد در اجرای بعدی دوباره پردازش خواهد شد. Secrets و تنظیمات دوباره لازم نیست.
- workflow زمان‌بندی‌شده وجود ندارد؛ اجراها فقط با انتخاب دستی **Actions → Process queued Pornhub URLs** یا **Actions → Repair failed thumbnail publications** شروع می‌شوند.

## وضعیت و محدودیت مهم

تست‌های محلی آماده‌اند، اما تست زندهٔ Telegram هنوز انجام نشده است. فایل‌های بالای ۵۰ مگابایت در سقف کلی حجم مجازند. فقط دو workflow دستی برای پردازش صف و تعمیر thumbnailها وجود دارد؛ workflow زمان‌بندی یا diagnostic جداگانه‌ای اجرا نمی‌شود. هیچ سرویس پولی خودکار فعال نمی‌شود.

# راهنمای راه‌اندازی فارسی

## ۰) نکات پیش از راه‌اندازی

- روی Windows، `scripts\discover-submit.cmd` یک‌کلیکی Chrome را به‌صورت قابل‌مشاهده و بدون پروفایل/کوکی شخصی اجرا می‌کند؛ درخواست تصویر/ویدیو مسدود و عکس‌ها، thumbnailها و پس‌زمینه‌های تصویری با CSS مخفی می‌شوند. اگر صفحهٔ تأیید ۱۸+ آمد، کاربر آن را دستی در Chrome تأیید می‌کند. هیچ yt-dlp یا بررسی metadata روی رایانهٔ محلی انجام نمی‌شود.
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

پس از اجرای همهٔ migrationها و deploy، عضویت اجباری را از خود ربات مدیریت کنید: `/sponsors` فهرست و دکمهٔ حذف را نشان می‌دهد و `/sponsor_add` یک راهنمای مرحله‌ای برای انتخاب کانال، لینک عضویت و شرط پایان باز می‌کند. ربات باید در کانال مدیر باشد. شرط پایان را می‌توانید «پس از N ساعت» یا «پس از N عضو تأییدشده از طریق ربات» بگذارید؛ Cron هر دقیقه کمپین منقضی/تکمیل‌شده را از عضویت اجباری خارج می‌کند. شمار عضو یعنی کاربر یکتایی که عضویت او توسط ربات تأیید شده، نه تعداد کل اعضای کانال. حالت پیش‌فرض انتشار `immediate` و تأیید دستی خاموش است؛ برای انتشار زمان‌بندی‌شده از `/set publication_mode scheduled` و برای برگشت به انتشار فوری از `/set publication_mode immediate` استفاده کنید. در حالت زمان‌بندی، حداکثر پنج نوبت روزانه را با `/set publish_times 12:00,15:00,18:00,21:00,00:00` تعیین کنید. تأیید رسانه با `/approve ID` طبق حالت انتخاب‌شده صف انتشار فوری یا زمان‌بندی را فعال می‌کند. Migration `0004` لینک‌های رسانه‌های منتشرشده را برای چند بیننده قابل‌استفاده می‌کند و محدودیت درخواست هر کاربر همچنان برقرار است.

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

در GitHub، یک Environment به نام `telegram-processing` بسازید و Secretهای لازم را در همان Environment ثبت کنید. دو workflow دستی وجود دارد: `Process queued Pornhub URLs` برای صف URLهای D1 و `Repair failed thumbnail publications` برای اصلاح و صف‌بندی مجدد انتشارهای thumbnail ناموفق. URLها را ابتدا با Chrome محلی جمع‌آوری و ارسال کنید؛ workflow زمان‌بندی‌شده‌ای وجود ندارد. هر اجرا تا ۳۵۰ دقیقه ادامه دارد.

**بازیابی پس از توقف Actions:** وضعیت URLها و کارها در D1 می‌ماند، نه روی runner. هر رسانهٔ تکمیل‌شده دوباره پردازش نمی‌شود. اگر runner وسط دانلود متوقف شود، فایل موقت از بین می‌رود و مورد در اجرای دستی بعدی دوباره claim می‌شود؛ لازم نیست Secrets یا تنظیمات را دوباره وارد کنید. lease کار پس از ۶ ساعت منقضی می‌شود.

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
| `DISCOVERY_BATCH_SIZE` | محلی؛ اندازهٔ batch برای مسیر metadata discovery؛ پیش‌فرض ۵۰ و حداکثر ۲۰۰ |
| `PORN_DISCOVERY_URLS` | محلی؛ listingهای مسیر discovery قدیمی؛ اجرای Chrome از ranking Creatorها استفاده می‌کند |
| `PORN_CREATOR_RANKING_URLS` | محلی؛ leaderboardهای Creator؛ پیش‌فرض مرتب‌سازی بیشترین بازدید، صفحه‌های ۱ و ۲ |
| `DISCOVERY_MAX_CREATORS` | محلی؛ سقف Creatorهای رتبه‌بالا؛ پیش‌فرض ۴۰ |
| `DISCOVERY_URLS_PER_CREATOR` | محلی؛ سقف URL هر Creator در هر بسته؛ پیش‌فرض ۵ |
| `DISCOVERY_CREATOR_LOOKAHEAD` | محلی؛ تعداد ویدیوی تازه بررسی‌شده از هر صفحه برای پرکردن سهمیه؛ پیش‌فرض ۲۰ |
| `MIN_VIEWS` / `MAX_VIDEO_AGE_DAYS` | محلی؛ حداقل ۵۰٬۰۰۰ بازدید و حداکثر ۳۰ روز؛ قابل شل‌کردن نیست |
| `MAX_DISCOVERY_SCAN` | محلی؛ سقف URLهای خام Chrome برای ارسال به صف؛ پیش‌فرض/حداکثر ارسالی ۲۰۰ (Worker سقف ۲۰۰ دارد) |
| `PH_BROWSER_PROFILE_DIR` | محلی و اختیاری؛ مسیر پروفایل Chrome مخصوص APHD؛ پیش‌فرض زیر `%LOCALAPPDATA%` |
| `CHROME_AGE_WAIT_SECONDS` | محلی؛ انتظار برای تأیید دستی و ظاهرشدن لینک‌ها؛ پیش‌فرض ۱۸۰ ثانیه |
| `PH_AUTHORIZED_CREATOR_IDS` | محلی و GitHub؛ Creator IDهای مجاز جداشده با کاما؛ `*` فقط برای مجوز واقعاً فراگیر |
| `MAX_MEDIA_BYTES` | سقف خروجی نهایی؛ hard cap برابر ۴۰۰ MiB (`419430400`) |
| `MAX_SOURCE_MEDIA_BYTES` | سقف فایل خام موقت پیش از فشرده‌سازی؛ حداکثر ۱ GiB |
| `TELEGRAM_UPLOAD_PARTS_IN_FLIGHT` | تعداد قطعه‌های MTProto هم‌زمان در هر فایل؛ مقدار workflow فعلاً ۸ است (حداکثر ۸) |
| `MEDIA_CATEGORY` | مثلاً `general` |

مدیر سیستم باید برای هر Creator ID مجاز، از گفت‌وگوی خصوصی Bot دستور زیر را بفرستد و توضیح/شناسهٔ مدرک مجوز را ثبت کند. برای مجوز واقعاً فراگیر می‌توان `*` را به‌کار برد؛ این فقط اظهار مدیر است، نه راستی‌آزمایی مستقل:

```text
/authorize CREATOR_ID شرح_مدرک_مجوز_بازنشر
```

`PH_AUTHORIZED_CREATOR_IDS` و رکورد `/authorize` باید منطبق باشند؛ `*` فقط برای مجوز واقعاً فراگیر است و این اظهار مدیر راستی‌آزمایی حقوق نیست. نامزدها دست‌کم ۵۰٬۰۰۰ بازدید و حداکثر ۳۰ روز سن دارند. پردازش کیفیت‌های موجود را به‌ترتیب 720p، 480p و 360p با سقف پیش‌بینی‌شدهٔ حجم انتخاب می‌کند؛ اگر هیچ rendition زیر سقف نباشد، source تا سقف ۱ GiB دریافت و به MP4/H.264/AAC با ارتفاع حداکثر 360p و فایل نهایی حداکثر ۴۰۰ MiB تبدیل می‌شود. MP4 با `faststart` و ویژگی duration/dimensions صریح برای پخش حین دانلود در Telegram آماده می‌شود. thumbnail اصلی ابتدا دریافت و به فایل محلی قابل‌ارسال تبدیل می‌شود؛ فقط اگر در دسترس نباشد از فریم میانی ویدیو استفاده می‌شود. کشف URL با Chrome قابل‌مشاهده روی رایانهٔ کاربر انجام می‌شود؛ workflow پردازش صف URLهای قبلاً ثبت‌شده را تا خالی‌شدن یا پایان مهلت runner ادامه می‌دهد و workflow جداگانه فقط thumbnailهای ناموفق را تعمیر و دوباره صف‌بندی می‌کند. ورودی تعداد هدف فقط برای گزارش/تنظیم موازی‌سازی است و صف را زودتر قطع نمی‌کند؛ دو ویدیو هم‌زمان پردازش می‌شوند و هر FFmpeg به دو thread محدود است. انتشار پیش‌فرض فوری است؛ برای حداکثر پنج انتشار روزانه حالت `scheduled` و `publish_times` ربات را تنظیم کنید. کپشن پست‌ها شامل عنوان، مدت، دسته‌بندی و `@Porn_Archive_18` است و دکمهٔ دانلود زیر پست قرار می‌گیرد؛ پست‌های قبلی و صف انتشار نیز پس از migration با همین قالب همگام می‌شوند.

## ۶) تست محلی اختیاری فایل بالای ۵۰MB

برای آزمون انتقال بزرگ از POC محلی استفاده کن؛ این کار workflow جداگانه‌ای ندارد. فایل مصنوعی بزرگ‌تر از ۵۰٬۰۰۰٬۰۰۰ بایت بساز و Secret جداگانهٔ `TELEGRAM_TEST_RECEIVER_SESSION` را آماده کن:

```bash
dd if=/dev/urandom of=/tmp/aphd-poc-55m.bin bs=1M count=55 status=progress
python processor/large_file_poc.py /tmp/aphd-poc-55m.bin
```

POC اختیاری است و قفل ۵۰MB نیست. سقف فایل نهایی `MAX_MEDIA_BYTES` برابر ۴۰۰ MiB است؛ `MAX_SOURCE_MEDIA_BYTES` فقط سقف موقت دریافت source پیش از فشرده‌سازی است (حداکثر ۱ GiB). فضای آزاد runner همچنان بررسی می‌شود.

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
- `/set max_media_bytes 419430400` — سقف hard Worker برای فایل نهایی حداکثر ۴۰۰ MiB است؛ مقدار کمتر هم قابل تنظیم است.
- `/disable_creator CREATOR_ID` — غیرفعال‌کردن Creator.
- `/retry_job ID` — تلاش دوباره برای job پردازشی که پس از چند خطا متوقف شده است.

**خطاهای رایج:**

- `source_not_authorized`: Creator ID در D1 با `/authorize` ثبت نشده یا غیرفعال است.
- آداپتر `Pornhub` را تشخیص نمی‌دهد/Creator ID ندارد: صفحه یا extractor تغییر کرده؛ مورد را رد کنید، به‌جای کوکی یا دورزدن، بررسی و اصلاح قانونی/فنی انجام شود.
- `copyMessage` خطا می‌دهد: بررسی کنید Bot در کانال خصوصی administrator باشد، پیام آرشیو وجود داشته باشد و محتوای محافظت‌شده نباشد.
- MTProto `not authorized`: نشست باید محلی تولید و به‌عنوان Secret درست ثبت شود؛ هیچ OTP/2FA را در Actions وارد نکنید.
- `Insufficient runner disk`: اگر به فضای کمتری نیاز دارید، `MAX_SOURCE_MEDIA_BYTES` را پایین‌تر تنظیم کنید؛ runner بزرگ‌تر یا VPS تهیه نکنید مگر جداگانه و با تأیید هزینه.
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
| `MAX_MEDIA_BYTES` | GitHub Environment Variable | سقف فایل نهایی؛ hard cap برابر ۴۰۰ MiB |
| `MAX_SOURCE_MEDIA_BYTES` | GitHub Environment Variable | سقف source موقت برای transcode؛ پیش‌فرض/حداکثر ۱ GiB |
| `MEDIA_CATEGORY` | GitHub Environment Variable | دستهٔ ثبت‌شده برای ورودی‌ها |
| `MAX_ITEMS_PER_RUN` | GitHub Environment Variable | مقدار سازگاری برای target پیش‌فرض؛ ۱ تا ۲۰ |
| `target_count` | ورودی workflow پردازش صف | هدف گزارش پیشرفت؛ ۱ تا ۱۰۰؛ پایان واقعی با خالی‌شدن صف یا مهلت runner است |


## کشف محلی با Chrome و ارسال خودکار به صف

1. Chrome پایدار و Python 3.12 Launcher باید نصب باشند. فایل `.env.example` را به `.env` کپی کن و `WORKER_BASE_URL` و `PROCESSOR_API_KEY` را فقط در `.env` محلی خودت تنظیم کن؛ فایل حاوی کلید را منتشر یا ارسال نکن.
2. روی `scripts\discover-submit.cmd` دوبار کلیک کن. اجرای اول به‌طور خودکار `.venv` را می‌سازد و وابستگی‌های لازم برای Chrome را نصب می‌کند؛ دفعات بعد مستقیم اجرا می‌شود.
3. Chrome قابل‌مشاهده باز می‌شود تا اگر gate ۱۸+ آمد، آن را دستی در همان صفحه تأیید کنی. درخواست تصویر/ویدیو مسدود است و عکس، thumbnail، canvas و پس‌زمینه‌های تصویری با CSS مخفی می‌شوند؛ اگر لینک‌ها ظاهر نشدند، چیزی submit نمی‌شود.
4. برنامه ابتدا حداکثر ۴۰ Creator را از leaderboard بیشترین بازدید (`PORN_CREATOR_RANKING_URLS`) می‌گیرد، از صفحهٔ تازه‌ترین ویدیوهایشان به‌صورت نوبتی حداکثر ۵ URL از هر Creator انتخاب می‌کند و URLهای ثبت‌شده در اجرای قبلی را از پایگاه SQLite محلی کنار می‌گذارد. پیش‌فرض تا ۲۰۰ URL خام را به Worker می‌فرستد؛ metadata محلی بررسی نمی‌شود و فیلترهای واجدشرایط‌بودن بعداً در پردازشگر اعمال می‌شوند. فایل state در `%LOCALAPPDATA%\APHD\discovery-state.sqlite3` می‌ماند و با حذفش فهرست تکراری‌های محلی پاک می‌شود.

برای ارسال، در `.env` محلی `WORKER_BASE_URL` و `PROCESSOR_API_KEY` را تنظیم کن. اگر مسیر leaderboard تغییر کرده یا در Chrome قابل‌خواندن نبود، URLهای درست را در `PORN_CREATOR_RANKING_URLS` بگذار.

پس از ادغام تغییرات Worker، در پوشهٔ `backend/worker` migrationهای D1 را اعمال و Worker را deploy کن:

```cmd
npx wrangler d1 migrations apply aphd-media --remote
npx wrangler deploy
```

کوکی Chrome محلی به GitHub نمی‌رود؛ در صورت نیاز، GitHub Actions از Environment Secret جداگانهٔ `PORNHUB_COOKIES` استفاده می‌کند. این کار دسترسی به همهٔ URLها یا مجوز بازنشر را تضمین نمی‌کند.

## وضعیت اعتبارسنجی

آخرین اعتبارسنجی محلی: ۶۷ تست Python موفق شدند و `compileall` موفق بود. اجرای واقعی Chrome روی Windows و بررسی زندهٔ markup صفحهٔ رتبه‌بندی Pornhub در این محیط انجام نشده؛ ابتدا preview محلی را اجرا و ترکیب Creatorها/URLها را بررسی کن. این تست‌ها deploy واقعی D1/Worker، دسترسی زنده به Pornhub، یا انتقال/انتشار Telegram را تأیید نمی‌کنند.
