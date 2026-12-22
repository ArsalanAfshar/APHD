import type { Env, QueueMessage } from './types';
import { decryptToken, encryptToken, newAccessToken, sha256Hex, constantTimeEqual } from './security';
import { sendPhoto, sendText, TelegramError, telegramCall } from './telegram';

interface TgUser { id: number; username?: string; first_name?: string; last_name?: string }
interface TgChat { id: number }
interface TgMessage { message_id?: number; from?: TgUser; chat: TgChat; text?: string }
interface TgCallbackQuery { id: string; from: TgUser; data?: string; message?: TgMessage }
interface TgUpdate { update_id: number; message?: TgMessage; callback_query?: TgCallbackQuery }
interface QueueMsg<T> { body: T; ack(): void; retry(options?: { delaySeconds?: number }): void }
interface QueueBatch<T> { queue: string; messages: QueueMsg<T>[] }
interface ScheduledController { scheduledTime: number; cron: string }

const JSON_HEADERS = { 'content-type': 'application/json; charset=utf-8' };
const MAX_TOKEN_LENGTH = 64;
const MAX_MEDIA_BYTES_HARD_LIMIT = 400 * 1024 * 1024;
const MAX_SOURCE_MEDIA_BYTES_HARD_LIMIT = 1024 * 1024 * 1024;
const CHANNEL_IDENTIFIER = '@Porn_Archive_18';
const SETTING_KEYS = new Set([
  'system_enabled', 'manual_approval', 'publishing_paused', 'preview_enabled', 'private_delivery_enabled',
  'deletion_seconds', 'token_ttl_seconds', 'max_requests_per_hour', 'reusable_tokens',
  'allow_repeat_media', 'max_media_bytes', 'publish_times', 'publication_mode',
]);

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: JSON_HEADERS });
}
function nowSql(): string { return new Date().toISOString().replace('T', ' ').replace('Z', '').slice(0, 19); }
async function setting<T>(env: Env, key: string, fallback: T): Promise<T> {
  const row = await env.DB.prepare('SELECT value_json FROM system_settings WHERE key = ?').bind(key).first<{ value_json: string }>();
  if (!row) return fallback;
  try { return JSON.parse(row.value_json) as T; } catch { return fallback; }
}
function formatVideoDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return 'نامشخص';
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`;
}

function truncateUtf16(value: string, maxUnits: number): string {
  let output = '';
  for (const character of value) {
    if (output.length + character.length > maxUnits) break;
    output += character;
  }
  return output.trim();
}

function buildPublicationCaption(title: string, durationSeconds: number | null, categoryName: string | null): string {
  const duration = formatVideoDuration(durationSeconds);
  const category = truncateUtf16(categoryName?.trim() || 'عمومی', 120);
  const details = `⏱ مدت: ${duration}\n\n📂 دسته‌بندی: ${category}\n\n${CHANNEL_IDENTIFIER}`;
  const titleLimit = Math.max(1, 1024 - details.length - 2);
  return `${truncateUtf16(title.trim() || 'بدون عنوان', titleLimit)}\n\n${details}`;
}

async function publicationCaptionForMedia(env: Env, mediaId: number): Promise<string> {
  const media = await env.DB.prepare(`SELECT m.title, m.duration_seconds, c.name AS category_name
    FROM media m LEFT JOIN categories c ON c.id=m.category_id WHERE m.id=?`).bind(mediaId)
    .first<{ title: string; duration_seconds: number | null; category_name: string | null }>();
  return media ? buildPublicationCaption(media.title, media.duration_seconds, media.category_name) : CHANNEL_IDENTIFIER;
}

async function ensureDownloadToken(env: Env, mediaId: number): Promise<string> {
  const current = await env.DB.prepare(`SELECT token_ciphertext FROM access_tokens
    WHERE media_id=? AND revoked_at IS NULL
      AND (expires_at IS NULL OR expires_at>CURRENT_TIMESTAMP)
      AND (reusable=1 OR use_count=0)
    ORDER BY id DESC LIMIT 1`).bind(mediaId).first<{ token_ciphertext: string }>();
  if (current) return decryptToken(current.token_ciphertext, env);

  const token = newAccessToken();
  const tokenHash = await sha256Hex(token);
  const ciphertext = await encryptToken(token, env);
  const ttl = await setting<number>(env, 'token_ttl_seconds', 2592000);
  const safeTtl = Number.isSafeInteger(ttl) ? Math.max(60, Math.min(ttl, 31536000)) : 2592000;
  const reusable = await setting(env, 'reusable_tokens', false);
  const expiresAt = new Date(Date.now() + safeTtl * 1000).toISOString().replace('T', ' ').replace('Z', '').slice(0, 19);
  await env.DB.prepare(`INSERT INTO access_tokens (media_id, token_hash, token_ciphertext, expires_at, reusable)
    VALUES (?, ?, ?, ?, ?)`).bind(mediaId, tokenHash, ciphertext, expiresAt, reusable ? 1 : 0).run();
  return token;
}

async function mediaByteCap(env: Env): Promise<number> {
  const configured = await setting<number>(env, 'max_media_bytes', MAX_MEDIA_BYTES_HARD_LIMIT);
  return Number.isSafeInteger(configured) && configured > 0
    ? Math.min(configured, MAX_MEDIA_BYTES_HARD_LIMIT)
    : MAX_MEDIA_BYTES_HARD_LIMIT;
}
function tehranWallTimeToUtc(year: number, month: number, day: number, hour: number, minute: number): Date {
  const target = Date.UTC(year, month - 1, day, hour, minute);
  const guess = new Date(target);
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tehran', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(guess);
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  const displayed = Date.UTC(Number(values.year), Number(values.month) - 1, Number(values.day), Number(values.hour), Number(values.minute));
  return new Date(target - (displayed - guess.getTime()) + (guess.getSeconds() * 1000));
}

async function reservePublicationSlot(env: Env, mediaId: number, caption: string) {
  const existing = await env.DB.prepare('SELECT id, scheduled_at FROM publications WHERE media_id=? AND status IN (\'pending\', \'failed\') ORDER BY id DESC LIMIT 1').bind(mediaId).first<{ id: number; scheduled_at: string | null }>();
  if (!existing) return;
  if (existing.scheduled_at) return;
  const configured = await setting<string[]>(env, 'publish_times', ['12:00', '15:00', '18:00', '21:00', '00:00']);
  const times = configured.filter((value) => /^([01]\d|2[0-3]):[0-5]\d$/.test(value)).slice(0, 5);
  if (!times.length) throw new Error('publish_times setting has no valid Tehran slots');
  const occupied = await env.DB.prepare("SELECT scheduled_at FROM publications WHERE scheduled_at IS NOT NULL AND status='pending'").all<{ scheduled_at: string }>();
  const taken = new Set((occupied.results ?? []).map((row) => row.scheduled_at));
  const localDate = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tehran', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date());
  const d = Object.fromEntries(localDate.map((part) => [part.type, part.value]));
  const start = Date.UTC(Number(d.year), Number(d.month) - 1, Number(d.day));
  const candidates: Date[] = [];
  for (let offset = 0; offset < 14; offset++) {
    const day = new Date(start + offset * 86400000);
    for (const time of times) {
      const [hour, minute] = time.split(':').map(Number);
      const slot = tehranWallTimeToUtc(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate(), hour, minute);
      if (slot.getTime() > Date.now()) candidates.push(slot);
    }
  }
  candidates.sort((a, b) => a.getTime() - b.getTime());
  for (const slot of candidates) {
    const sqlTime = slot.toISOString().replace('T', ' ').slice(0, 19);
    if (taken.has(sqlTime)) continue;
    try {
      const result = await env.DB.prepare('UPDATE publications SET scheduled_at=?, caption=? WHERE id=? AND scheduled_at IS NULL')
        .bind(sqlTime, caption, existing.id).run();
      if ((result.meta.changes ?? 0) === 1) return;
    } catch { /* another concurrent reservation took this slot */ }
  }
  throw new Error('no free publication slot found in the next 14 days');
}

async function publicationMode(env: Env): Promise<'immediate' | 'scheduled'> {
  return await setting<string>(env, 'publication_mode', 'immediate') === 'scheduled' ? 'scheduled' : 'immediate';
}
async function preparePublicationTiming(env: Env, mediaId: number, caption: string): Promise<void> {
  if (await publicationMode(env) === 'scheduled') await reservePublicationSlot(env, mediaId, caption);
}

async function audit(env: Env, event: string, actor: number | null, subjectType?: string, subjectId?: string, details: Record<string, unknown> = {}) {
  await env.DB.prepare('INSERT INTO audit_logs (actor_telegram_user_id, event_type, subject_type, subject_id, details_json) VALUES (?, ?, ?, ?, ?)')
    .bind(actor, event, subjectType ?? null, subjectId ?? null, JSON.stringify(details)).run();
}
async function respondTelegram(env: Env, chatId: number, text: string) {
  try { await sendText(env, chatId, text); } catch (error) { console.error('telegram_reply_failed', error instanceof Error ? error.message : 'unknown'); }
}

interface SponsorChannel {
  id: number; telegram_chat_id: string; title: string; join_url: string;
  target_members: number | null; expires_at: string | null;
}

async function closeCompletedSponsors(env: Env) {
  await env.DB.batch([
    env.DB.prepare("UPDATE sponsored_channels SET status='completed', end_reason='time_elapsed', ended_at=CURRENT_TIMESTAMP WHERE status='active' AND expires_at IS NOT NULL AND expires_at<=CURRENT_TIMESTAMP"),
    env.DB.prepare(`UPDATE sponsored_channels SET status='completed', end_reason='member_target', ended_at=CURRENT_TIMESTAMP
      WHERE status='active' AND target_members IS NOT NULL AND
        (SELECT COUNT(*) FROM sponsored_channel_members sm WHERE sm.sponsored_channel_id=sponsored_channels.id)>=target_members`),
  ]);
}

async function activeSponsorChannels(env: Env): Promise<SponsorChannel[]> {
  await closeCompletedSponsors(env);
  const rows = await env.DB.prepare(`SELECT id, telegram_chat_id, title, join_url, target_members, expires_at
    FROM sponsored_channels WHERE status='active' ORDER BY id`).all<SponsorChannel>();
  return rows.results ?? [];
}

async function missingMemberships(env: Env, userId: number): Promise<SponsorChannel[]> {
  const missing: SponsorChannel[] = [];
  for (const channel of await activeSponsorChannels(env)) {
    try {
      const member = await telegramCall<{ status?: string; is_member?: boolean }>(env, 'getChatMember', { chat_id: channel.telegram_chat_id, user_id: userId });
      if (!['creator', 'administrator', 'member'].includes(member.status ?? '') && !(member.status === 'restricted' && member.is_member)) missing.push(channel);
    } catch { missing.push(channel); }
  }
  return missing;
}

async function recordSponsorVerifications(env: Env, userId: number) {
  for (const channel of await activeSponsorChannels(env)) {
    await env.DB.prepare('INSERT OR IGNORE INTO sponsored_channel_members (sponsored_channel_id, telegram_user_id) VALUES (?, ?)')
      .bind(channel.id, userId).run();
  }
  await closeCompletedSponsors(env);
}
function parseCommand(text: string): { command: string; args: string[] } {
  const parts = text.trim().split(/\s+/);
  return { command: (parts.shift() ?? '').split('@')[0].toLowerCase(), args: parts };
}
function parseBoolean(value: string): boolean | null {
  if (['true', '1', 'on', 'yes'].includes(value.toLowerCase())) return true;
  if (['false', '0', 'off', 'no'].includes(value.toLowerCase())) return false;
  return null;
}

function adminBackKeyboard() {
  return { inline_keyboard: [[{ text: '↩️ بازگشت به پنل', callback_data: 'adm:home' }]] };
}

function adminHomeKeyboard() {
  return { inline_keyboard: [
    [{ text: '📊 وضعیت سامانه', callback_data: 'adm:status' }, { text: '⏳ تأیید رسانه‌ها', callback_data: 'adm:pending' }],
    [{ text: '🚀 انتشار همهٔ آماده‌ها', callback_data: 'adm:batch_publish' }],
    [{ text: '📣 کانال‌های اسپانسری', callback_data: 'adm:sponsors' }],
    [{ text: '🕒 زمان‌بندی انتشار', callback_data: 'adm:schedule' }, { text: '⚙️ تنظیمات', callback_data: 'adm:settings' }],
    [{ text: '📨 راهنمای پیام همگانی', callback_data: 'adm:broadcast' }],
    [{ text: '⏸ توقف انتشار', callback_data: 'adm:pause' }, { text: '▶️ ادامه انتشار', callback_data: 'adm:resume' }],
  ] };
}

async function showAdminHome(env: Env, chatId: number) {
  await sendText(env, chatId, '<b>پنل مدیریت</b>\nیک بخش را انتخاب کنید:', { parse_mode: 'HTML', reply_markup: adminHomeKeyboard() });
}

function htmlEscape(value: string): string {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\"/g, '&quot;');
}

async function showPendingApprovals(env: Env, chatId: number) {
  const pending = await env.DB.prepare(`SELECT id, title FROM media WHERE status='approved' ORDER BY created_at LIMIT 10`).all<{ id: number; title: string }>();
  const items = pending.results ?? [];
  const lines = items.length ? items.map((item) => `• <b>${item.id}</b> — ${htmlEscape(item.title.slice(0, 90))}`).join('\n') : 'رسانه‌ای در انتظار تأیید نیست.';
  const rows: Array<Array<Record<string, string>>> = items.map((item) => [
    { text: `✅ تأیید ${item.id}`, callback_data: `adm:approve:${item.id}` },
    { text: `❌ رد ${item.id}`, callback_data: `adm:reject:${item.id}` },
  ]);
  rows.push([{ text: '↩️ بازگشت به پنل', callback_data: 'adm:home' }]);
  await sendText(env, chatId, `<b>رسانه‌های منتظر تأیید</b>\n${lines}`, { parse_mode: 'HTML', reply_markup: { inline_keyboard: rows } });
}

async function readyPublicationCount(env: Env): Promise<number> {
  const row = await env.DB.prepare(`SELECT COUNT(*) AS count FROM media m
    WHERE m.status='ready' AND EXISTS (SELECT 1 FROM publications p WHERE p.media_id=m.id AND p.status='pending')`)
    .first<{ count: number }>();
  return row?.count ?? 0;
}

async function showBulkPublicationConfirmation(env: Env, chatId: number) {
  const active = await env.DB.prepare("SELECT id, total_count, published_count, failed_count FROM publication_batches WHERE status IN ('preparing','running') ORDER BY id DESC LIMIT 1")
    .first<{ id: number; total_count: number; published_count: number; failed_count: number }>();
  if (active) {
    await sendText(env, chatId, `انتشار گروهی شماره ${active.id} در حال اجراست: ${active.published_count + active.failed_count}/${active.total_count} تمام شده؛ موفق ${active.published_count}، ناموفق ${active.failed_count}.`);
    return;
  }
  const count = await readyPublicationCount(env);
  if (!count) {
    await sendText(env, chatId, 'ویدیوی آمادهٔ انتشار در صف نیست.', { reply_markup: adminBackKeyboard() });
    return;
  }
  await sendText(env, chatId, `تعداد ${count} ویدیوی آماده در صف است. همه را به‌ترتیب و بدون زمان‌بندی منتشر کنم؟ موارد ناموفق ثبت می‌شوند و انتشار بقیه ادامه پیدا می‌کند.`, {
    reply_markup: { inline_keyboard: [
      [{ text: `✅ تأیید انتشار ${count} ویدیو`, callback_data: 'adm:batch_publish:confirm' }],
      [{ text: 'انصراف', callback_data: 'adm:batch_publish:cancel' }],
    ] },
  });
}

async function startBulkPublicationBatch(env: Env, adminId: number, chatId: number) {
  const active = await env.DB.prepare("SELECT id, total_count, published_count, failed_count FROM publication_batches WHERE status IN ('preparing','running') ORDER BY id DESC LIMIT 1")
    .first<{ id: number; total_count: number; published_count: number; failed_count: number }>();
  if (active) {
    await sendText(env, chatId, `انتشار گروهی شماره ${active.id} از قبل در حال اجراست: ${active.published_count + active.failed_count}/${active.total_count}.`);
    return;
  }
  const inserted = await env.DB.prepare("INSERT INTO publication_batches (status, created_by) VALUES ('preparing', ?)").bind(adminId).run();
  const batchId = Number(inserted.meta.last_row_id);
  if (!Number.isSafeInteger(batchId) || batchId <= 0) throw new Error('could not create publication batch');
  try {
    await env.DB.prepare(`INSERT OR IGNORE INTO publication_batch_items (batch_id, media_id, status)
      SELECT ?, m.id, 'queued' FROM media m
      WHERE m.status='ready' AND EXISTS (SELECT 1 FROM publications p WHERE p.media_id=m.id AND p.status='pending')`)
      .bind(batchId).run();
    const itemCount = await env.DB.prepare('SELECT COUNT(*) AS count FROM publication_batch_items WHERE batch_id=?')
      .bind(batchId).first<{ count: number }>();
    const total = itemCount?.count ?? 0;
    if (!total) {
      await env.DB.prepare("UPDATE publication_batches SET status='completed', completed_at=CURRENT_TIMESTAMP WHERE id=?").bind(batchId).run();
      await sendText(env, chatId, 'صف آمادهٔ انتشار خالی شد؛ چیزی برای شروع باقی نمانده است.');
      return;
    }
    await env.DB.batch([
      env.DB.prepare('UPDATE publication_batches SET total_count=? WHERE id=?').bind(total, batchId),
      env.DB.prepare(`UPDATE publications SET scheduled_at=NULL WHERE status='pending' AND media_id IN
        (SELECT media_id FROM publication_batch_items WHERE batch_id=?)`).bind(batchId),
    ]);
    const progress = await telegramCall<{ message_id: number }>(env, 'sendMessage', {
      chat_id: chatId, text: `انتشار گروهی شروع شد: 0/${total}؛ ویدیوها یکی‌یکی منتشر می‌شوند.`, disable_web_page_preview: true,
    });
    await env.DB.prepare("UPDATE publication_batches SET status='running', progress_chat_id=?, progress_message_id=? WHERE id=? AND status='preparing'")
      .bind(chatId, progress.message_id, batchId).run();
    try { await env.DELIVERY_QUEUE.send({ type: 'publication_batch', batch_id: batchId }); }
    catch { console.error('publication_batch_enqueue_failed', batchId); }
    await audit(env, 'publication_batch_started', adminId, 'publication_batch', String(batchId), { total });
  } catch (error) {
    await env.DB.prepare("UPDATE publication_batches SET status='failed', completed_at=CURRENT_TIMESTAMP WHERE id=? AND status='preparing'").bind(batchId).run();
    throw error;
  }
}

async function showSponsorChannels(env: Env, chatId: number) {
  await closeCompletedSponsors(env);
  const rows = await env.DB.prepare(`SELECT c.id, c.title, c.join_url, c.target_members, c.expires_at,
      (SELECT COUNT(*) FROM sponsored_channel_members m WHERE m.sponsored_channel_id=c.id) AS verified_members
    FROM sponsored_channels c WHERE c.status='active' ORDER BY c.id`).all<{
      id: number; title: string; join_url: string; target_members: number | null; expires_at: string | null; verified_members: number;
    }>();
  const active = rows.results ?? [];
  const text = active.length ? active.map((channel) => {
    const goal = channel.target_members !== null
      ? `عضو تأییدشده: <b>${channel.verified_members} / ${channel.target_members}</b>`
      : `پایان: <b>${new Intl.DateTimeFormat('fa-IR', { timeZone: 'Asia/Tehran', dateStyle: 'short', timeStyle: 'short' }).format(new Date(`${channel.expires_at?.replace(' ', 'T')}Z`))} تهران</b>`;
    return `• <b>#${channel.id} ${htmlEscape(channel.title)}</b>\n  ${goal}`;
  }).join('\n') : 'در حال حاضر کمپین فعالی ندارید.';
  const keyboard: Array<Array<Record<string, string>>> = active.map((channel) => [{ text: `🗑 حذف ${channel.title.slice(0, 24)}`, callback_data: `sp:rm:${channel.id}` }]);
  keyboard.push([{ text: '➕ افزودن کانال اسپانسری', callback_data: 'sp:add' }]);
  keyboard.push([{ text: '↩️ بازگشت به پنل', callback_data: 'adm:home' }]);
  await sendText(env, chatId, `<b>مدیریت کانال‌های اسپانسری</b>\n${text}`, { parse_mode: 'HTML', reply_markup: { inline_keyboard: keyboard } });
}

async function beginSponsorWizard(env: Env, userId: number, chatId: number) {
  await env.DB.prepare(`INSERT INTO sponsor_wizards (telegram_user_id, step) VALUES (?, 'channel')
    ON CONFLICT(telegram_user_id) DO UPDATE SET step='channel', telegram_chat_id=NULL, title=NULL, join_url=NULL, mode=NULL, updated_at=CURRENT_TIMESTAMP`).bind(userId).run();
  await sendText(env, chatId, 'افزودن کانال اسپانسری: شناسه یا نام عمومی کانال را بفرستید (مثال: @mychannel یا -1001234567890). برای بررسی عضویت، ربات باید در کانال مدیر باشد. /cancel برای لغو.');
}

async function handleSponsorWizardText(env: Env, user: TgUser, chatId: number, text: string): Promise<boolean> {
  const wizard = await env.DB.prepare('SELECT step, telegram_chat_id, title, join_url, mode FROM sponsor_wizards WHERE telegram_user_id=?')
    .bind(user.id).first<{ step: string; telegram_chat_id: string | null; title: string | null; join_url: string | null; mode: string | null }>();
  if (!wizard) return false;
  const value = text.trim();
  if (value.toLowerCase() === '/cancel') {
    await env.DB.prepare('DELETE FROM sponsor_wizards WHERE telegram_user_id=?').bind(user.id).run();
    await respondTelegram(env, chatId, 'افزودن اسپانسر لغو شد.');
    return true;
  }
  if (wizard.step === 'channel') {
    if (!/^(@?[A-Za-z0-9_]{5,}|-100\d{5,})$/.test(value)) {
      await respondTelegram(env, chatId, 'شناسه معتبر نیست؛ @username یا شناسه عددی -100… بفرستید.');
      return true;
    }
    try {
      const channel = await telegramCall<{ id: number; title?: string; username?: string; type?: string }>(env, 'getChat', { chat_id: value });
      if (channel.type && channel.type !== 'channel') {
        await respondTelegram(env, chatId, 'این شناسه به کانال تلگرامی اشاره نمی‌کند؛ یک channel عمومی یا خصوصی بفرستید.');
        return true;
      }
      const bot = await telegramCall<{ id: number }>(env, 'getMe', {});
      const botMembership = await telegramCall<{ status?: string }>(env, 'getChatMember', { chat_id: channel.id, user_id: bot.id });
      if (!['administrator', 'creator'].includes(botMembership.status ?? '')) {
        await respondTelegram(env, chatId, 'ربات هنوز مدیر این کانال نیست؛ ابتدا دسترسی مدیر بدهید و شناسه را دوباره بفرستید.');
        return true;
      }
      await env.DB.prepare(`UPDATE sponsor_wizards SET step='join_url', telegram_chat_id=?, title=?, updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?`)
        .bind(String(channel.id), channel.title ?? channel.username ?? value, user.id).run();
      await respondTelegram(env, chatId, 'لینک عضویت کانال را بفرستید (عمومی یا دعوت خصوصی؛ نمونه https://t.me/+…).');
    } catch {
      await respondTelegram(env, chatId, 'کانال پیدا نشد یا ربات دسترسی بررسی ندارد. شناسه را بررسی کنید و مطمئن شوید ربات مدیر کانال است.');
    }
    return true;
  }
  if (wizard.step === 'join_url') {
    let parsed: URL;
    try { parsed = new URL(value); } catch { await respondTelegram(env, chatId, 'لینک معتبر t.me را بفرستید.'); return true; }
    if (parsed.protocol !== 'https:' || !['t.me', 'www.t.me', 'telegram.me'].includes(parsed.hostname) || parsed.pathname === '/') {
      await respondTelegram(env, chatId, 'لینک باید از نوع https://t.me/... باشد.');
      return true;
    }
    await env.DB.prepare(`UPDATE sponsor_wizards SET step='mode', join_url=?, updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?`).bind(parsed.href, user.id).run();
    await sendText(env, chatId, 'شرط پایان اسپانسر را انتخاب کنید:', { reply_markup: { inline_keyboard: [[
      { text: 'پس از مدت مشخص', callback_data: 'sp:mode:hours' },
      { text: 'پس از جذب تعداد عضو', callback_data: 'sp:mode:members' },
    ]] } });
    return true;
  }
  if (wizard.step === 'mode') {
    const mode = ['hours', 'ساعت', 'زمان'].includes(value.toLowerCase()) ? 'hours' : (['members', 'member', 'عضو', 'اعضا'].includes(value.toLowerCase()) ? 'members' : null);
    if (!mode) { await respondTelegram(env, chatId, 'از دکمه‌ها انتخاب کنید: مدت‌زمان یا تعداد عضو.'); return true; }
    await env.DB.prepare('UPDATE sponsor_wizards SET step=\'value\', mode=?, updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=?').bind(mode, user.id).run();
    await respondTelegram(env, chatId, mode === 'hours' ? 'چند ساعت فعال بماند؟ یک عدد بین 1 تا 8760 بفرستید.' : 'پس از تأیید عضویت چند عضو غیرفعال شود؟ عددی بین 1 تا 1000000 بفرستید.');
    return true;
  }
  if (wizard.step === 'value') {
    const amount = Number(value);
    const valid = Number.isSafeInteger(amount) && (wizard.mode === 'hours' ? amount >= 1 && amount <= 8760 : amount >= 1 && amount <= 1000000);
    if (!valid || !wizard.telegram_chat_id || !wizard.join_url) {
      await respondTelegram(env, chatId, wizard.mode === 'hours' ? 'عدد ساعت باید بین 1 تا 8760 باشد.' : 'عدد عضو باید بین 1 تا 1000000 باشد.');
      return true;
    }
    const activeCount = await env.DB.prepare("SELECT COUNT(*) AS n FROM sponsored_channels WHERE status='active'").first<{ n: number }>();
    if ((activeCount?.n ?? 0) >= 20) { await respondTelegram(env, chatId, 'حداکثر ۲۰ کمپین عضویت اجباری هم‌زمان فعال می‌شود.'); return true; }
    const duplicate = await env.DB.prepare("SELECT id FROM sponsored_channels WHERE telegram_chat_id=? AND status='active'").bind(wizard.telegram_chat_id).first();
    if (duplicate) { await respondTelegram(env, chatId, 'این کانال از قبل فعال است؛ ابتدا کمپین فعلی را حذف کنید.'); return true; }
    const expiresAt = wizard.mode === 'hours' ? new Date(Date.now() + amount * 3600000).toISOString().replace('T', ' ').slice(0, 19) : null;
    const inserted = await env.DB.prepare(`INSERT INTO sponsored_channels
      (telegram_chat_id, title, join_url, target_members, expires_at, created_by)
      VALUES (?, ?, ?, ?, ?, ?)`).bind(wizard.telegram_chat_id, wizard.title ?? 'Sponsored channel', wizard.join_url,
      wizard.mode === 'members' ? amount : null, expiresAt, user.id).run();
    const campaignId = Number(inserted.meta.last_row_id);
    await env.DB.prepare('DELETE FROM sponsor_wizards WHERE telegram_user_id=?').bind(user.id).run();
    await audit(env, 'sponsor_channel_added', user.id, 'sponsored_channel', String(campaignId), { mode: wizard.mode, amount });
    await respondTelegram(env, chatId, wizard.mode === 'hours'
      ? `کانال «${wizard.title}» فعال شد و پس از ${amount} ساعت خودکار از عضویت اجباری خارج می‌شود.`
      : `کانال «${wizard.title}» فعال شد و پس از ${amount} عضو تأییدشده از عضویت اجباری خارج می‌شود.`);
    await showSponsorChannels(env, chatId);
    return true;
  }
  return false;
}

async function handleAdmin(env: Env, user: TgUser, chatId: number, text: string) {
  if (String(user.id) !== env.TELEGRAM_ADMIN_ID) {
    await respondTelegram(env, chatId, 'دسترسی مدیریتی ندارید.');
    await audit(env, 'admin_denied', user.id, 'telegram_user', String(user.id));
    return;
  }
  await env.DB.prepare('INSERT OR IGNORE INTO admins (telegram_user_id) VALUES (?)').bind(user.id).run();
  const { command, args } = parseCommand(text);
  if (!text.trim().startsWith('/') || command === '/cancel') {
    if (await handleSponsorWizardText(env, user, chatId, text)) return;
  }
  if (command === '/admin' || command === '/start') {
    await showAdminHome(env, chatId);
    return;
  }
  if (command === '/pause' || command === '/resume') {
    const paused = command === '/pause';
    await env.DB.prepare("INSERT INTO system_settings (key, value_json, updated_by) VALUES ('publishing_paused', ?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP")
      .bind(JSON.stringify(paused), user.id).run();
    await audit(env, paused ? 'publishing_paused' : 'publishing_resumed', user.id);
    await sendText(env, chatId, paused ? 'انتشار متوقف شد.' : 'انتشار ادامه یافت.', { reply_markup: adminBackKeyboard() });
    return;
  }
  if (command === '/sponsors') {
    await showSponsorChannels(env, chatId);
    return;
  }
  if (command === '/sponsor_add') {
    await beginSponsorWizard(env, user.id, chatId);
    return;
  }
  if (command === '/sponsor_remove') {
    const sponsorId = Number(args[0]);
    if (!Number.isSafeInteger(sponsorId) || sponsorId <= 0) { await respondTelegram(env, chatId, 'استفاده: /sponsor_remove ID'); return; }
    const result = await env.DB.prepare("UPDATE sponsored_channels SET status='removed', end_reason='admin_removed', ended_at=CURRENT_TIMESTAMP WHERE id=? AND status='active'").bind(sponsorId).run();
    await audit(env, 'sponsor_channel_removed', user.id, 'sponsored_channel', String(sponsorId));
    await respondTelegram(env, chatId, (result.meta.changes ?? 0) ? 'کانال از عضویت اجباری خارج شد.' : 'کانال فعال پیدا نشد.');
    await showSponsorChannels(env, chatId);
    return;
  }
  if (command === '/pending') {
    await showPendingApprovals(env, chatId);
    return;
  }
  if (command === '/schedule_help') {
    await sendText(env, chatId, '<b>زمان‌بندی انتشار</b>\nبرای تنظیم حداکثر پنج زمان در روز به وقت تهران، این نمونه را بفرستید:\n<code>/set publish_times 12:00,15:00,18:00,21:00,00:00</code>\nبا <code>/set publication_mode scheduled</code> زمان‌بندی فعال و با <code>immediate</code> انتشار فوری می‌شود.', { parse_mode: 'HTML', reply_markup: adminBackKeyboard() });
    return;
  }
  if (command === '/settings_help') {
    await sendText(env, chatId, '<b>راهنمای تنظیمات</b>\nتنظیمات پشتیبانی‌شده با <code>/set key value</code> تغییر می‌کنند.\nزمان انتشار: <code>/set publication_mode immediate|scheduled</code> و زمان‌ها با <code>publish_times</code>\nمدت حذف پیام: <code>deletion_seconds</code>\nحد درخواست: <code>max_requests_per_hour</code>\nبرای دیدن فهرست کامل: /set', { parse_mode: 'HTML', reply_markup: adminBackKeyboard() });
    return;
  }
  if (command === '/broadcast_help') {
    await sendText(env, chatId, '<b>پیام همگانی</b>\nبرای ارسال پیام به کاربران ثبت‌شده:\n<code>/broadcast متن پیام</code>\nقبل از ارسال، متن را بررسی کنید؛ این فرمان برای همهٔ کاربران واجد شرایط صف می‌سازد.', { parse_mode: 'HTML', reply_markup: adminBackKeyboard() });
    return;
  }
  if (command === '/caption_sync') {
    await env.DB.prepare("UPDATE publications SET caption=NULL, caption_sync_attempts=0 WHERE status='published' AND telegram_message_id IS NOT NULL").run();
    await env.DB.prepare(`INSERT INTO system_settings (key, value_json, updated_by) VALUES ('caption_sync_pending', 'true', ?)
      ON CONFLICT(key) DO UPDATE SET value_json='true', updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP`).bind(user.id).run();
    const result = await synchronizePublishedCaptions(env, 20);
    await respondTelegram(env, chatId, `قالب کپشن و دکمهٔ دانلود برای ${result.updated} پست اصلاح شد؛ باقی‌مانده: ${result.remaining}. ادامه در اجرای زمان‌بندی‌شده انجام می‌شود.`);
    return;
  }
  if (command === '/status') {
    const counts = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM media GROUP BY status").all<{ status: string; count: number }>();
    const deliveries = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM delivery_requests GROUP BY status").all<{ status: string; count: number }>();
    const deletions = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM deletion_tasks GROUP BY status").all<{ status: string; count: number }>();
    const candidates = await env.DB.prepare("SELECT COALESCE(outcome, status) AS status, COUNT(*) AS count FROM discovery_url_candidates GROUP BY COALESCE(outcome, status)").all<{ status: string; count: number }>();
    const inventory = await env.DB.prepare(`SELECT
      (SELECT COUNT(*) FROM media WHERE status IN ('ready','approved')) AS ready,
      (SELECT COUNT(*) FROM media WHERE status='published') AS archived,
      (SELECT COUNT(*) FROM publications WHERE status='pending' AND scheduled_at IS NOT NULL) AS scheduled`).first<{ ready: number; archived: number; scheduled: number }>();
    const format = (items: { results?: { status: string; count: number }[] }) => (items.results ?? []).map((x) => `• <code>${x.status}</code>: <b>${x.count}</b>`).join('\n') || '• —';
    await sendText(env, chatId, `<b>گزارش سامانه</b>\n\n<b>رسانه‌ها</b>\n${format(counts)}\n\n<b>تحویل‌ها</b>\n${format(deliveries)}\n\n<b>حذف‌ها</b>\n${format(deletions)}\n\n<b>URLها</b>\n${format(candidates)}\n\n<b>موجودی</b>\n• آماده: <b>${inventory?.ready ?? 0}</b>\n• آرشیو: <b>${inventory?.archived ?? 0}</b>\n• زمان‌بندی‌شده: <b>${inventory?.scheduled ?? 0}</b>`, { parse_mode: 'HTML', reply_markup: adminBackKeyboard() });
    return;
  }
  if (command === '/set') {
    const [key, raw] = args;
    if (!key || raw === undefined || !SETTING_KEYS.has(key)) {
      await respondTelegram(env, chatId, 'کلید/مقدار نامعتبر است. کلیدهای مجاز: deletion_seconds, token_ttl_seconds, max_requests_per_hour, max_media_bytes, reusable_tokens, allow_repeat_media, preview_enabled, private_delivery_enabled, system_enabled, publish_times, publication_mode');
      return;
    }
    let value: unknown;
    if (key === 'publication_mode') {
      if (raw !== 'immediate' && raw !== 'scheduled') {
        await respondTelegram(env, chatId, 'publication_mode باید immediate یا scheduled باشد.');
        return;
      }
      value = raw;
    } else if (key === 'publish_times') {
      const slots = raw.split(',').map((slot) => slot.trim());
      if (slots.length < 1 || slots.length > 5 || slots.some((slot) => !/^([01]\d|2[0-3]):[0-5]\d$/.test(slot)) || new Set(slots).size !== slots.length) {
        await respondTelegram(env, chatId, 'زمان‌ها را با قالب HH:MM و جداشده با ویرگول وارد کنید؛ نمونه: 12:00,15:00,18:00,21:00,00:00');
        return;
      }
      value = slots;
    } else {
    const boolValue = parseBoolean(raw);
    if (['system_enabled', 'manual_approval', 'preview_enabled', 'private_delivery_enabled', 'reusable_tokens', 'allow_repeat_media'].includes(key)) {
      if (boolValue === null) { await respondTelegram(env, chatId, 'برای این تنظیم true یا false وارد کنید.'); return; }
      value = boolValue;
    } else {
      const number = Number(raw);
      const limits: Record<string, [number, number]> = {
        deletion_seconds: [5, 172800], token_ttl_seconds: [60, 31536000],
        max_requests_per_hour: [1, 100], max_media_bytes: [1048576, MAX_MEDIA_BYTES_HARD_LIMIT],
      };
      const [minimum, maximum] = limits[key] ?? [0, 0];
      if (!Number.isSafeInteger(number) || number < minimum || number > maximum) {
        await respondTelegram(env, chatId, `مقدار باید عدد صحیح بین ${minimum} و ${maximum} باشد.`);
        return;
      }
      value = number;
    }
    }
    await env.DB.prepare('INSERT INTO system_settings (key, value_json, updated_by) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP')
      .bind(key, JSON.stringify(value), user.id).run();
    if (key === 'publication_mode' && value === 'immediate') {
      await env.DB.prepare("UPDATE publications SET scheduled_at=NULL WHERE status='pending'").run();
    }
    await audit(env, 'setting_changed', user.id, 'setting', key, { value });
    await respondTelegram(env, chatId, `تنظیم ${key} به‌روزرسانی شد.`);
    return;
  }
  if (command === '/authorize') {
    const creatorId = args.shift();
    const basis = args.join(' ').trim();
    if (!creatorId || !basis || creatorId.length > 128 || basis.length < 12) {
      await respondTelegram(env, chatId, 'استفاده: /authorize * توضیح مجوز فراگیر، یا /authorize CREATOR_ID توضیح مجوز همان منبع (حداقل ۱۲ نویسه)');
      return;
    }
    await env.DB.prepare("INSERT INTO sources (adapter_key, creator_id, display_name, authorization_basis, redistribution_confirmed, enabled) VALUES ('pornhub', ?, ?, ?, 1, 1) ON CONFLICT(adapter_key, creator_id) DO UPDATE SET authorization_basis=excluded.authorization_basis, redistribution_confirmed=1, enabled=1")
      .bind(creatorId, creatorId, basis).run();
    await audit(env, 'source_authorized', user.id, 'source', creatorId, { basis });
    await respondTelegram(env, chatId, creatorId === '*'
      ? 'دامنهٔ کلی برای همهٔ Creator IDهای کشف‌شده ثبت شد. این اظهار مدیر است، نه راستی‌آزمایی حقوق؛ فقط با مجوز فراگیر واقعی استفاده کنید و محدودیت دسترسی را دور نزنید.'
      : `منبع ${creatorId} ثبت شد. مستند مجوز را جداگانه نگه دارید؛ ثبت در ربات اثبات حقوق نیست.`);
    return;
  }
  if (command === '/approve' || command === '/reject') {
    const mediaId = Number(args[0]);
    if (!Number.isSafeInteger(mediaId) || mediaId <= 0) { await respondTelegram(env, chatId, `استفاده: ${command} media_id`); return; }
    if (command === '/reject') {
      const result = await env.DB.prepare("UPDATE media SET status='rejected', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='approved'").bind(mediaId).run();
      await audit(env, 'media_rejected', user.id, 'media', String(mediaId));
      await respondTelegram(env, chatId, (result.meta.changes ?? 0) ? `رسانه ${mediaId} رد شد.` : 'رسانه در وضعیت قابل رد نیست.');
      return;
    }
    const result = await env.DB.prepare("UPDATE media SET status='ready', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='approved'").bind(mediaId).run();
    if ((result.meta.changes ?? 0) !== 1) { await respondTelegram(env, chatId, 'رسانه در وضعیت تأییدشدنی نیست.'); return; }
    await env.DB.prepare("INSERT OR IGNORE INTO jobs (kind, idempotency_key, media_id, status, payload_json) VALUES ('publish', ?, ?, 'queued', '{}')").bind(`publish:${mediaId}`, mediaId).run();
    const details = await env.DB.prepare(`SELECT m.title, m.duration_seconds, c.name AS category_name
      FROM media m LEFT JOIN categories c ON c.id=m.category_id WHERE m.id=?`).bind(mediaId)
      .first<{ title: string; duration_seconds: number | null; category_name: string | null }>();
    if (!details) throw new Error('approved media details missing');
    const caption = buildPublicationCaption(details.title, details.duration_seconds, details.category_name);
    await env.DB.prepare("INSERT OR IGNORE INTO publications (media_id, channel_id, status, caption) VALUES (?, ?, 'pending', ?)").bind(mediaId, Number(env.PUBLIC_CHANNEL_ID), caption).run();
    await preparePublicationTiming(env, mediaId, caption);
    await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: mediaId });
    const scheduled = await env.DB.prepare('SELECT scheduled_at FROM publications WHERE media_id=? AND status=\'pending\' ORDER BY id DESC LIMIT 1').bind(mediaId).first<{ scheduled_at: string | null }>();
    const slotLabel = scheduled?.scheduled_at ? new Intl.DateTimeFormat('fa-IR', { timeZone: 'Asia/Tehran', dateStyle: 'short', timeStyle: 'short' }).format(new Date(scheduled.scheduled_at.replace(' ', 'T') + 'Z')) : 'نامشخص';
    await audit(env, 'media_approved', user.id, 'media', String(mediaId), { scheduled_at: scheduled?.scheduled_at });
    await respondTelegram(env, chatId, scheduled?.scheduled_at
      ? `رسانه ${mediaId} تأیید شد؛ انتشار برای ${slotLabel} تهران زمان‌بندی شد.`
      : `رسانه ${mediaId} تأیید شد و در صف انتشار فوری قرار گرفت.`);
    return;
  }
  if (command === '/broadcast') {
    const messageText = args.join(' ').trim();
    if (!messageText || messageText.length > 4000) { await respondTelegram(env, chatId, 'استفاده: /broadcast متن پیام (حداکثر ۴۰۰۰ نویسه)'); return; }
    const created = await env.DB.prepare("INSERT INTO broadcast_jobs (message_text, created_by) VALUES (?, ?)").bind(messageText, user.id).run();
    const broadcastId = Number(created.meta.last_row_id);
    await env.DB.prepare('INSERT OR IGNORE INTO broadcast_recipients (broadcast_id, telegram_user_id) SELECT ?, telegram_user_id FROM users WHERE blocked=0').bind(broadcastId).run();
    const counts = await env.DB.prepare('SELECT COUNT(*) AS total FROM broadcast_recipients WHERE broadcast_id=?').bind(broadcastId).first<{ total: number }>();
    await env.DB.prepare("UPDATE broadcast_jobs SET total_recipients=? WHERE id=?").bind(counts?.total ?? 0, broadcastId).run();
    await audit(env, 'broadcast_created', user.id, 'broadcast', String(broadcastId), { recipients: counts?.total ?? 0 });
    await respondTelegram(env, chatId, `پخش پیام شماره ${broadcastId} برای ${counts?.total ?? 0} کاربر صف شد.`);
    return;
  }
  if (command === '/retry_job') {
    const jobId = Number(args[0]);
    if (!Number.isSafeInteger(jobId) || jobId <= 0) { await respondTelegram(env, chatId, 'استفاده: /retry_job job_id'); return; }
    const result = await env.DB.prepare("UPDATE jobs SET status='queued', attempts=0, available_at=CURRENT_TIMESTAMP, lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND kind='process' AND status IN ('dead','failed')").bind(jobId).run();
    await audit(env, 'processor_job_manual_retry', user.id, 'job', String(jobId));
    await respondTelegram(env, chatId, (result.meta.changes ?? 0) ? 'کار برای اجرای بازیابی بعدی صف شد.' : 'این job در وضعیت قابل تلاش مجدد نیست.');
    return;
  }
  if (command === '/disable_creator') {
    const creatorId = args[0];
    if (!creatorId) { await respondTelegram(env, chatId, 'استفاده: /disable_creator شناسه_سازنده'); return; }
    await env.DB.prepare("UPDATE sources SET enabled=0 WHERE adapter_key='pornhub' AND creator_id=?").bind(creatorId).run();
    await audit(env, 'source_disabled', user.id, 'source', creatorId);
    await respondTelegram(env, chatId, `منبع ${creatorId} غیرفعال شد.`);
    return;
  }
  await respondTelegram(env, chatId, 'دستور شناخته نشد. /admin را بفرستید.');
}

async function handleStart(env: Env, update: TgUpdate, message: TgMessage) {
  const user = message.from;
  if (!user) return;
  const text = message.text ?? '';
  const { command, args } = parseCommand(text);
  if (String(user.id) === env.TELEGRAM_ADMIN_ID && (!text.trim().startsWith('/') || command === '/cancel' || command === '/admin' || command === '/pause' || command === '/resume' || command === '/status' || command === '/set' || command === '/caption_sync' || command === '/authorize' || command === '/disable_creator' || command === '/approve' || command === '/reject' || command === '/retry_job' || command === '/broadcast' || command === '/sponsors' || command === '/sponsor_add' || command === '/sponsor_remove' || command === '/pending' || command === '/schedule_help' || command === '/settings_help' || command === '/broadcast_help')) {
    await handleAdmin(env, user, message.chat.id, text);
    return;
  }
  const seen = await env.DB.prepare('INSERT OR IGNORE INTO processed_updates (telegram_update_id) VALUES (?)').bind(update.update_id).run();
  if ((seen.meta.changes ?? 0) === 0) return;
  await env.DB.prepare('INSERT INTO users (telegram_user_id, username, first_name, last_name, last_seen_at) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(telegram_user_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name, last_name=excluded.last_name, last_seen_at=CURRENT_TIMESTAMP')
    .bind(user.id, user.username ?? null, user.first_name ?? null, user.last_name ?? null).run();
  if (command !== '/start' || args.length === 0) {
    await respondTelegram(env, message.chat.id, 'سلام! برای دریافت رسانه، لینک اختصاصی کانال را باز کنید.');
    return;
  }
  const systemEnabled = await setting(env, 'system_enabled', true);
  const deliveryEnabled = await setting(env, 'private_delivery_enabled', true);
  if (!systemEnabled || !deliveryEnabled) { await respondTelegram(env, message.chat.id, 'تحویل خصوصی موقتاً غیرفعال است.'); return; }
  const token = args[0];
  if (token.length > MAX_TOKEN_LENGTH || !/^[A-Za-z0-9_-]{16,64}$/.test(token)) {
    await respondTelegram(env, message.chat.id, 'لینک نامعتبر یا منقضی‌شده است.');
    await audit(env, 'invalid_token', user.id, 'token');
    return;
  }
  const tokenHash = await sha256Hex(token);
  const record = await env.DB.prepare(`SELECT t.id AS token_id, t.media_id, t.expires_at, t.reusable, t.max_uses, t.use_count,
      m.status AS media_status, m.telegram_storage_chat_id, m.telegram_storage_message_id, m.title, m.byte_size
    FROM access_tokens t JOIN media m ON m.id=t.media_id
    WHERE t.token_hash=? AND t.revoked_at IS NULL`).bind(tokenHash).first<{
      token_id: number; media_id: number; expires_at: string | null; reusable: number; max_uses: number | null; use_count: number;
      media_status: string; telegram_storage_chat_id: number | null; telegram_storage_message_id: number | null; title: string; byte_size: number | null;
    }>();
  const isExpired = record?.expires_at ? Date.parse(record.expires_at.replace(' ', 'T') + (record.expires_at.includes('Z') ? '' : 'Z')) <= Date.now() : false;
  if (!record || isExpired || record.media_status !== 'published' || !record.telegram_storage_chat_id || !record.telegram_storage_message_id) {
    await respondTelegram(env, message.chat.id, 'لینک نامعتبر، منقضی یا در دسترس نیست.');
    await audit(env, 'token_denied', user.id, 'token');
    return;
  }
  const missing = await missingMemberships(env, user.id);
  if (missing.length) {
    const pending = await env.DB.prepare(`INSERT INTO pending_membership_checks (telegram_user_id, access_token_id, expires_at)
      VALUES (?, ?, datetime('now', '+30 minutes'))`).bind(user.id, record.token_id).run();
    const pendingId = Number(pending.meta.last_row_id);
    const rows: Array<Array<Record<string, string>>> = missing.map((channel) => [{ text: `عضویت در ${channel.title.slice(0, 30)}`, url: channel.join_url }]);
    rows.push([{ text: 'بررسی عضویت', callback_data: `check:${pendingId}` }]);
    try { await sendText(env, message.chat.id, 'برای دریافت ویدیو، ابتدا در همهٔ کانال‌های زیر عضو شوید؛ سپس «بررسی عضویت» را بزنید.', { reply_markup: { inline_keyboard: rows } }); }
    catch { await respondTelegram(env, message.chat.id, 'ابتدا در کانال‌های اجباری عضو شوید و سپس دوباره لینک ویدیو را باز کنید.'); }
    return;
  }
  await recordSponsorVerifications(env, user.id);
  const perHour = await setting(env, 'max_requests_per_hour', 5);
  const recent = await env.DB.prepare("SELECT COUNT(*) AS n FROM delivery_requests WHERE user_telegram_id=? AND requested_at >= datetime('now', '-1 hour') AND status NOT IN ('denied')")
    .bind(user.id).first<{ n: number }>();
  if ((recent?.n ?? 0) >= perHour) { await respondTelegram(env, message.chat.id, 'به سقف درخواست‌های این ساعت رسیده‌اید.'); return; }
  const allowRepeat = await setting(env, 'allow_repeat_media', false);
  if (!allowRepeat) {
    const prior = await env.DB.prepare("SELECT 1 AS found FROM delivery_requests WHERE user_telegram_id=? AND media_id=? AND status IN ('pending','sending','sent','uncertain') LIMIT 1")
      .bind(user.id, record.media_id).first();
    if (prior) { await respondTelegram(env, message.chat.id, 'این رسانه قبلاً برای شما ارسال شده است.'); return; }
  }
  const tokenUse = await env.DB.prepare(`UPDATE access_tokens SET use_count=use_count+1
    WHERE id=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
      AND (reusable=1 OR use_count=0) AND (max_uses IS NULL OR use_count < max_uses)`)
    .bind(record.token_id).run();
  if ((tokenUse.meta.changes ?? 0) !== 1) { await respondTelegram(env, message.chat.id, 'این لینک قبلاً استفاده شده یا دیگر معتبر نیست.'); return; }
  const key = `tg-update:${update.update_id}`;
  const inserted = await env.DB.prepare(`INSERT OR IGNORE INTO delivery_requests (idempotency_key, telegram_update_id, user_telegram_id, media_id, access_token_id, status)
    VALUES (?, ?, ?, ?, ?, 'pending')`).bind(key, update.update_id, user.id, record.media_id, record.token_id).run();
  if ((inserted.meta.changes ?? 0) === 0) return;
  const delivery = await env.DB.prepare('SELECT id FROM delivery_requests WHERE idempotency_key=?').bind(key).first<{ id: number }>();
  if (!delivery) throw new Error('delivery request insert was not readable');
  await env.DELIVERY_QUEUE.send({ type: 'deliver', delivery_id: delivery.id });
  await respondTelegram(env, message.chat.id, `درخواست «${record.title.slice(0, 100)}» ثبت شد؛ فایل خصوصی برایتان ارسال می‌شود.`);
  await audit(env, 'delivery_requested', user.id, 'media', String(record.media_id));
}

async function queueRetryDelivery(env: Env, userId: number, priorId: number, uniqueKey: string): Promise<{ ok: boolean; message: string }> {
  const prior = await env.DB.prepare("SELECT id, access_token_id, media_id FROM delivery_requests WHERE id=? AND user_telegram_id=? AND status='sent'")
    .bind(priorId, userId).first<{ id: number; access_token_id: number; media_id: number }>();
  if (!prior) return { ok: false, message: 'امکان ارسال مجدد این درخواست وجود ندارد.' };
  const perHour = await setting(env, 'max_requests_per_hour', 5);
  const recent = await env.DB.prepare("SELECT COUNT(*) AS n FROM delivery_requests WHERE user_telegram_id=? AND requested_at >= datetime('now', '-1 hour') AND status NOT IN ('denied')")
    .bind(userId).first<{ n: number }>();
  if ((recent?.n ?? 0) >= perHour) return { ok: false, message: 'به سقف درخواست‌های این ساعت رسیده‌اید.' };
  const inserted = await env.DB.prepare(`INSERT OR IGNORE INTO delivery_requests (idempotency_key, user_telegram_id, media_id, access_token_id, status)
    VALUES (?, ?, ?, ?, 'pending')`).bind(uniqueKey, userId, prior.media_id, prior.access_token_id).run();
  if ((inserted.meta.changes ?? 0) === 1) {
    const request = await env.DB.prepare('SELECT id FROM delivery_requests WHERE idempotency_key=?').bind(uniqueKey).first<{ id: number }>();
    if (request) await env.DELIVERY_QUEUE.send({ type: 'deliver', delivery_id: request.id });
  }
  return { ok: true, message: 'درخواست ارسال مجدد ثبت شد.' };
}

async function handleTelegramCallback(env: Env, callback: TgCallbackQuery) {
  const chatId = callback.message?.chat.id ?? callback.from.id;
  const data = callback.data ?? '';
  if (data.startsWith('adm:')) {
    if (String(callback.from.id) !== env.TELEGRAM_ADMIN_ID) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'دسترسی مدیریتی ندارید.', show_alert: true });
      return;
    }
    const action = data.slice(4);
    if (action === 'home') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'پنل مدیریت' });
      await showAdminHome(env, chatId);
      return;
    }
    if (action === 'batch_publish') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id });
      await showBulkPublicationConfirmation(env, chatId);
      return;
    }
    if (action === 'batch_publish:cancel') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'لغو شد.' });
      if (callback.message?.message_id) {
        await telegramCall(env, 'editMessageReplyMarkup', { chat_id: chatId, message_id: callback.message.message_id, reply_markup: { inline_keyboard: [] } });
      }
      return;
    }
    if (action === 'batch_publish:confirm') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'انتشار گروهی در صف اجرا قرار گرفت.' });
      if (callback.message?.message_id) {
        try { await telegramCall(env, 'editMessageReplyMarkup', { chat_id: chatId, message_id: callback.message.message_id, reply_markup: { inline_keyboard: [] } }); }
        catch (error) { console.error('publication_batch_confirmation_keyboard_remove_failed', error instanceof Error ? error.message.slice(0, 120) : 'unknown'); }
      }
      try { await startBulkPublicationBatch(env, callback.from.id, chatId); }
      catch (error) {
        console.error('publication_batch_start_failed', error instanceof Error ? error.message : 'unknown');
        await sendText(env, chatId, 'شروع انتشار گروهی ناموفق شد؛ کمی بعد دوباره تلاش کنید.');
      }
      return;
    }
    if (action === 'pending') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id });
      await showPendingApprovals(env, chatId);
      return;
    }
    if (action === 'sponsors') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id });
      await showSponsorChannels(env, chatId);
      return;
    }
    const helpCommands: Record<string, string> = { schedule: '/schedule_help', settings: '/settings_help', broadcast: '/broadcast_help' };
    if (helpCommands[action]) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id });
      await handleAdmin(env, callback.from, chatId, helpCommands[action]);
      return;
    }
    const mediaAction = /^(approve|reject):(\d+)$/.exec(action);
    if (mediaAction) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: mediaAction[1] === 'approve' ? 'تأیید و زمان‌بندی می‌شود.' : 'رسانه رد می‌شود.' });
      await handleAdmin(env, callback.from, chatId, `/${mediaAction[1]} ${mediaAction[2]}`);
      return;
    }
    const commands: Record<string, string> = { status: '/status', pause: '/pause', resume: '/resume' };
    if (commands[action]) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id });
      await handleAdmin(env, callback.from, chatId, commands[action]);
      return;
    }
    await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'دکمه نامعتبر است.', show_alert: true });
    return;
  }
  if (data.startsWith('sp:')) {
    if (String(callback.from.id) !== env.TELEGRAM_ADMIN_ID) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'دسترسی مدیریتی ندارید.', show_alert: true });
      return;
    }
    if (data === 'sp:add') {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'شروع افزودن کانال' });
      await beginSponsorWizard(env, callback.from.id, chatId);
      return;
    }
    if (data.startsWith('sp:mode:')) {
      const mode = data.slice('sp:mode:'.length);
      if (mode !== 'hours' && mode !== 'members') {
        await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'گزینه نامعتبر است.', show_alert: true });
        return;
      }
      const changed = await env.DB.prepare("UPDATE sponsor_wizards SET step='value', mode=?, updated_at=CURRENT_TIMESTAMP WHERE telegram_user_id=? AND step='mode'").bind(mode, callback.from.id).run();
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: (changed.meta.changes ?? 0) ? 'انتخاب شد.' : 'فرایند افزودن منقضی شده است.', show_alert: (changed.meta.changes ?? 0) === 0 });
      if ((changed.meta.changes ?? 0) === 1) await respondTelegram(env, chatId, mode === 'hours' ? 'چند ساعت فعال بماند؟ عددی بین 1 تا 8760 بفرستید.' : 'پس از تأیید عضویت چند عضو حذف شود؟ عددی بین 1 تا 1000000 بفرستید.');
      return;
    }
    if (data.startsWith('sp:rm:')) {
      const id = Number(data.slice('sp:rm:'.length));
      if (!Number.isSafeInteger(id) || id <= 0) {
        await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'شناسه نامعتبر است.', show_alert: true });
        return;
      }
      const result = await env.DB.prepare("UPDATE sponsored_channels SET status='removed', end_reason='admin_removed', ended_at=CURRENT_TIMESTAMP WHERE id=? AND status='active'").bind(id).run();
      await audit(env, 'sponsor_channel_removed', callback.from.id, 'sponsored_channel', String(id));
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: (result.meta.changes ?? 0) ? 'کانال از فهرست عضویت اجباری حذف شد.' : 'این کانال دیگر فعال نیست.' });
      await showSponsorChannels(env, chatId);
      return;
    }
    await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'دکمه نامعتبر است.', show_alert: true });
    return;
  }
  if (data.startsWith('check:')) {
    const id = Number(data.slice(6));
    const pending = Number.isSafeInteger(id) && id > 0 ? await env.DB.prepare(`SELECT id, access_token_id, expires_at, action, delivery_request_id FROM pending_membership_checks
      WHERE id=? AND telegram_user_id=? AND consumed_at IS NULL`).bind(id, callback.from.id).first<{ id: number; access_token_id: number; expires_at: string; action: string; delivery_request_id: number | null }>() : null;
    if (!pending || pending.expires_at <= nowSql()) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'درخواست منقضی شده؛ لینک ویدیو را دوباره باز کنید.', show_alert: true });
      return;
    }
    const missing = await missingMemberships(env, callback.from.id);
    if (missing.length) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'عضویت همهٔ کانال‌ها هنوز تأیید نشده است.', show_alert: true });
      return;
    }
    await recordSponsorVerifications(env, callback.from.id);
    await env.DB.prepare('UPDATE pending_membership_checks SET consumed_at=CURRENT_TIMESTAMP WHERE id=? AND consumed_at IS NULL').bind(id).run();
    if (pending.action === 'retry' && pending.delivery_request_id) {
      const result = await queueRetryDelivery(env, callback.from.id, pending.delivery_request_id, `retry:${callback.id}`);
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: result.message, show_alert: !result.ok });
      return;
    }
    const token = await env.DB.prepare('SELECT token_ciphertext FROM access_tokens WHERE id=? AND revoked_at IS NULL').bind(pending.access_token_id).first<{ token_ciphertext: string }>();
    if (!token) {
      await respondTelegram(env, chatId, 'لینک نامعتبر یا منقضی‌شده است.');
      return;
    }
    const plaintext = await decryptToken(token.token_ciphertext, env);
    await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'عضویت تأیید شد.' });
    const syntheticUpdate = Number.MAX_SAFE_INTEGER - Math.floor(Math.random() * 1_000_000_000);
    await handleStart(env, { update_id: syntheticUpdate }, { from: callback.from, chat: { id: chatId }, text: `/start ${plaintext}` });
    return;
  }
  if (data.startsWith('retry:')) {
    const id = Number(data.slice(6));
    const prior = Number.isSafeInteger(id) && id > 0 ? await env.DB.prepare("SELECT id, user_telegram_id, media_id, access_token_id, status FROM delivery_requests WHERE id=? AND user_telegram_id=? AND status='sent'")
      .bind(id, callback.from.id).first<{ id: number; user_telegram_id: number; media_id: number; access_token_id: number; status: string }>() : null;
    if (!prior) {
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'امکان ارسال مجدد این درخواست وجود ندارد.', show_alert: true });
      return;
    }
    const missing = await missingMemberships(env, callback.from.id);
    if (missing.length) {
      const pending = await env.DB.prepare(`INSERT INTO pending_membership_checks
        (telegram_user_id, access_token_id, action, delivery_request_id, expires_at)
        VALUES (?, ?, 'retry', ?, datetime('now', '+30 minutes'))`).bind(callback.from.id, prior.access_token_id, prior.id).run();
      const pendingId = Number(pending.meta.last_row_id);
      const rows: Array<Array<Record<string, string>>> = missing.map((channel) => [{ text: `عضویت در ${channel.title.slice(0, 30)}`, url: channel.join_url }]);
      rows.push([{ text: 'بررسی عضویت', callback_data: `check:${pendingId}` }]);
      await sendText(env, chatId, 'برای ارسال مجدد، ابتدا در همهٔ کانال‌های اجباری عضو شوید و سپس بررسی عضویت را بزنید.', { reply_markup: { inline_keyboard: rows } });
      await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'لینک‌های عضویت برایتان ارسال شد.' });
      return;
    }
    await recordSponsorVerifications(env, callback.from.id);
    const result = await queueRetryDelivery(env, callback.from.id, prior.id, `retry:${callback.id}`);
    await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: result.message, show_alert: !result.ok });
    return;
  }
  await telegramCall(env, 'answerCallbackQuery', { callback_query_id: callback.id, text: 'دکمه نامعتبر است.', show_alert: true });
}

async function handleTelegramWebhook(request: Request, env: Env): Promise<Response> {
  const secret = request.headers.get('X-Telegram-Bot-Api-Secret-Token') ?? '';
  if (!env.TELEGRAM_WEBHOOK_SECRET || !constantTimeEqual(secret, env.TELEGRAM_WEBHOOK_SECRET)) return json({ error: 'unauthorized' }, 401);
  let update: TgUpdate;
  try { update = await request.json() as TgUpdate; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Number.isSafeInteger(update.update_id)) return json({ error: 'invalid_update' }, 400);
  if (update.callback_query) await handleTelegramCallback(env, update.callback_query);
  else if (update.message?.text) await handleStart(env, update, update.message);
  return json({ ok: true });
}

interface IngestRequest {
  creator_id: string; external_id: string; canonical_url: string; title: string; description?: string;
  published_at: string; view_count: number; duration_seconds?: number; quality?: string; thumbnail_url?: string; mime_type?: string;
  byte_size: number; sha256: string; score?: number; storage_transport: 'bot_api' | 'mtproto';
  telegram_storage_chat_id: number; telegram_storage_message_id: number; category?: string;
  metadata?: Record<string, unknown>;
  thumbnail_image_b64?: string;
}
function validPornhubUrl(raw: string): boolean {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' && (url.hostname === 'pornhub.com' || url.hostname.endsWith('.pornhub.com')) &&
      !url.username && !url.password && (url.port === '' || url.port === '443');
  } catch { return false; }
}
function validPornhubVideoUrl(raw: string): boolean {
  if (!validPornhubUrl(raw)) return false;
  const url = new URL(raw);
  return Boolean(url.searchParams.get('viewkey')?.trim()) || /^\/embed\/[A-Za-z0-9_-]+\/?$/.test(url.pathname);
}
function canonicalPornhubVideoUrl(raw: string): string {
  const url = new URL(raw);
  const viewKey = url.searchParams.get('viewkey')?.trim();
  const embedKey = /^\/embed\/([A-Za-z0-9_-]+)\/?$/.exec(url.pathname)?.[1];
  const videoKey = viewKey || embedKey;
  if (!videoKey) throw new Error('Pornhub URL has no stable video key');
  return `https://www.pornhub.com/view_video.php?viewkey=${encodeURIComponent(videoKey)}`;
}
function validPopularity(viewCount: unknown, publishedAt: unknown): boolean {
  if (!Number.isSafeInteger(viewCount) || Number(viewCount) < 50000 || typeof publishedAt !== 'string') return false;
  const match = /^(\d{4})-?(\d{2})-?(\d{2})/.exec(publishedAt);
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const publishedMs = Date.UTC(year, month - 1, day);
  const parsed = new Date(publishedMs);
  if (parsed.getUTCFullYear() !== year || parsed.getUTCMonth() !== month - 1 || parsed.getUTCDate() !== day) return false;
  const today = new Date();
  const todayMs = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  const ageDays = (todayMs - publishedMs) / 86400000;
  return ageDays >= 0 && ageDays <= 30;
}
function validThumbnailUrl(raw: string | undefined): boolean {
  if (!raw) return true;
  if (raw.startsWith('tgfile:')) return /^[A-Za-z0-9_-]{10,512}$/.test(raw.slice('tgfile:'.length));
  try {
    const url = new URL(raw);
    const host = url.hostname.toLowerCase();
    return url.protocol === 'https:' && !url.username && !url.password &&
      (host === 'pornhub.com' || host.endsWith('.pornhub.com') || host === 'phncdn.com' || host.endsWith('.phncdn.com'));
  } catch { return false; }
}
interface DiscoveryCandidateInput {
  creator_id?: string; external_id?: string; canonical_url?: string;
  view_count?: number; published_at?: string; estimated_size?: number | null;
}
const MAX_DISCOVERY_BATCH = 50;
const MAX_DISCOVERY_URL_BATCH = 200;
const MAX_DISCOVERY_ATTEMPTS = 5;
function processorAuthorized(request: Request, env: Env): boolean {
  const key = request.headers.get('X-Processor-Key') ?? '';
  return Boolean(env.PROCESSOR_API_KEY && constantTimeEqual(key, env.PROCESSOR_API_KEY));
}
function authorizedSourceQuery(env: Env, creatorId: string) {
  return env.DB.prepare("SELECT id FROM sources WHERE adapter_key='pornhub' AND creator_id IN (?, '*') AND enabled=1 AND redistribution_confirmed=1 ORDER BY CASE WHEN creator_id=? THEN 0 ELSE 1 END LIMIT 1")
    .bind(creatorId, creatorId);
}
async function handleDiscoverySubmit(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { items?: unknown[] };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Array.isArray(input.items) || input.items.length < 1 || input.items.length > MAX_DISCOVERY_BATCH) {
    return json({ error: 'invalid_batch_size', max_items: MAX_DISCOVERY_BATCH }, 400);
  }
  const items = input.items as DiscoveryCandidateInput[];
  for (const item of items) {
    if (!item || typeof item !== 'object' || !item.creator_id || item.creator_id.length > 128 ||
        !item.external_id || item.external_id.length > 200 || !item.canonical_url || item.canonical_url.length > 2048 ||
        !validPornhubUrl(item.canonical_url) || !validPopularity(item.view_count, item.published_at) ||
        (item.estimated_size != null && (!Number.isSafeInteger(item.estimated_size) || item.estimated_size <= 0))) {
      return json({ error: 'invalid_candidate' }, 400);
    }
  }
  let accepted = 0;
  let duplicates = 0;
  let denied = 0;
  let tooLarge = 0;
  for (const item of items) {
    if (item.estimated_size && item.estimated_size > MAX_SOURCE_MEDIA_BYTES_HARD_LIMIT) { tooLarge += 1; continue; }
    const source = await authorizedSourceQuery(env, item.creator_id!).first<{ id: number }>();
    if (!source) { denied += 1; continue; }
    const result = await env.DB.prepare(`INSERT OR IGNORE INTO discovery_candidates
      (creator_id, external_id, canonical_url, view_count, published_at, estimated_size)
      VALUES (?, ?, ?, ?, ?, ?)`)
      .bind(item.creator_id!, item.external_id!, item.canonical_url!, item.view_count!, item.published_at!, item.estimated_size ?? null).run();
    if ((result.meta.changes ?? 0) === 1) accepted += 1;
    else duplicates += 1;
  }
  return json({ ok: true, received: items.length, accepted, duplicates, denied, too_large: tooLarge });
}
async function discoveryQueueRetryAfter(env: Env, table: 'discovery_candidates' | 'discovery_url_candidates'): Promise<number> {
  const row = await env.DB.prepare(`SELECT MIN(CASE WHEN status='queued' THEN available_at ELSE lease_until END) AS next_at
    FROM ${table} WHERE status IN ('queued','leased') AND attempts < ?`)
    .bind(MAX_DISCOVERY_ATTEMPTS).first<{ next_at: string | null }>();
  if (!row?.next_at) return 0;
  const nextAt = Date.parse(row.next_at.replace(' ', 'T') + 'Z');
  return Number.isFinite(nextAt) ? Math.max(0, Math.ceil((nextAt - Date.now()) / 1000)) : 0;
}

async function handleDiscoveryClaim(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  await env.DB.prepare(`UPDATE discovery_candidates SET status='dead', lease_until=NULL,
      last_error=COALESCE(last_error, 'candidate lease expired after max attempts'), updated_at=CURRENT_TIMESTAMP
    WHERE status='leased' AND lease_until < CURRENT_TIMESTAMP AND attempts >= ?`).bind(MAX_DISCOVERY_ATTEMPTS).run();
  const candidate = await env.DB.prepare(`SELECT c.id, c.creator_id, c.external_id, c.canonical_url,
      c.view_count, c.published_at, c.estimated_size
    FROM discovery_candidates c
    WHERE c.attempts < ? AND ((c.status='queued' AND c.available_at<=CURRENT_TIMESTAMP)
      OR (c.status='leased' AND c.lease_until<CURRENT_TIMESTAMP))
      AND EXISTS (SELECT 1 FROM sources s WHERE s.adapter_key='pornhub'
        AND s.creator_id IN (c.creator_id, '*') AND s.enabled=1 AND s.redistribution_confirmed=1)
    ORDER BY c.created_at, c.id LIMIT 1`).bind(MAX_DISCOVERY_ATTEMPTS).first<{
      id: number; creator_id: string; external_id: string; canonical_url: string;
      view_count: number; published_at: string; estimated_size: number | null;
    }>();
  if (!candidate) return json({ ok: true, candidate: null, retry_after_seconds: await discoveryQueueRetryAfter(env, 'discovery_candidates') });
  const claimed = await env.DB.prepare(`UPDATE discovery_candidates SET status='leased', attempts=attempts+1,
      lease_until=datetime('now', '+6 hours'), updated_at=CURRENT_TIMESTAMP WHERE id=? AND
      ((status='queued' AND available_at<=CURRENT_TIMESTAMP) OR (status='leased' AND lease_until<CURRENT_TIMESTAMP))`)
    .bind(candidate.id).run();
  if ((claimed.meta.changes ?? 0) !== 1) return json({ ok: true, candidate: null, busy: true });
  return json({ ok: true, candidate });
}
async function handleDiscoveryResult(request: Request, env: Env, outcome: 'complete' | 'fail'): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { candidate_id?: number; error?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Number.isSafeInteger(input.candidate_id) || (input.candidate_id ?? 0) <= 0) return json({ error: 'invalid_candidate_id' }, 400);
  if (outcome === 'complete') {
    const result = await env.DB.prepare("UPDATE discovery_candidates SET status='done', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'")
      .bind(input.candidate_id).run();
    return json({ ok: true, completed: (result.meta.changes ?? 0) === 1 });
  }
  const error = String(input.error ?? 'processing failed').slice(0, 300);
  const result = await env.DB.prepare(`UPDATE discovery_candidates SET
      status=CASE WHEN attempts >= ? THEN 'dead' ELSE 'queued' END,
      available_at=datetime('now', '+300 seconds'), lease_until=NULL, last_error=?, updated_at=CURRENT_TIMESTAMP
    WHERE id=? AND status='leased'`).bind(MAX_DISCOVERY_ATTEMPTS, error, input.candidate_id).run();
  return json({ ok: true, updated: (result.meta.changes ?? 0) === 1 });
}

async function handleDiscoveryUrlSubmit(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { urls?: unknown[] };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Array.isArray(input.urls) || input.urls.length < 1 || input.urls.length > MAX_DISCOVERY_URL_BATCH) {
    return json({ error: 'invalid_batch_size', max_items: MAX_DISCOVERY_URL_BATCH }, 400);
  }
  if (input.urls.some((raw) => typeof raw !== 'string' || raw.length > 2048 || !validPornhubVideoUrl(raw))) {
    return json({ error: 'invalid_candidate_url' }, 400);
  }
  const batchInsert = await env.DB.prepare('INSERT INTO discovery_batches (requested_urls) VALUES (?)').bind(input.urls.length).run();
  const batchId = Number(batchInsert.meta.last_row_id);
  let accepted = 0;
  let duplicates = 0;
  for (const raw of input.urls as string[]) {
    const canonicalUrl = canonicalPornhubVideoUrl(raw);
    const result = await env.DB.prepare(`INSERT OR IGNORE INTO discovery_url_candidates (canonical_url, batch_id) VALUES (?, ?)`)
      .bind(canonicalUrl, batchId).run();
    if ((result.meta.changes ?? 0) === 1) accepted += 1;
    else duplicates += 1;
  }
  await env.DB.prepare("UPDATE discovery_batches SET accepted_urls=?, duplicate_urls=?, submitted=1, status='queued' WHERE id=?")
    .bind(accepted, duplicates, batchId).run();
  const inventory = await env.DB.prepare(`SELECT
      (SELECT COUNT(*) FROM media WHERE status IN ('ready','approved')) AS ready,
      (SELECT COUNT(*) FROM media WHERE status='published') AS archived,
      (SELECT COUNT(*) FROM publications WHERE status='pending' AND scheduled_at IS NOT NULL) AS scheduled`)
    .first<{ ready: number; archived: number; scheduled: number }>();
  try { await sendText(env, env.TELEGRAM_ADMIN_ID, `بستهٔ URL شماره ${batchId}: پذیرفته‌شده ${accepted}، تکراری ${duplicates}، در انتظار بررسی واجدشرایط‌بودن ${accepted}. موجودی آماده ${inventory?.ready ?? 0}، آرشیو ${inventory?.archived ?? 0}، زمان‌بندی‌شده ${inventory?.scheduled ?? 0}.`); }
  catch { console.error('discovery_batch_notice_failed'); }
  return json({ ok: true, batch_id: batchId, received: input.urls.length, accepted, duplicates });
}

async function handleDiscoveryUrlClaim(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  await env.DB.prepare(`UPDATE discovery_url_candidates SET status='dead', lease_until=NULL,
      last_error=COALESCE(last_error, 'candidate lease expired after max attempts'), updated_at=CURRENT_TIMESTAMP
    WHERE status='leased' AND lease_until < CURRENT_TIMESTAMP AND attempts >= ?`).bind(MAX_DISCOVERY_ATTEMPTS).run();
  const candidate = await env.DB.prepare(`SELECT id, canonical_url
    FROM discovery_url_candidates
    WHERE attempts < ? AND ((status='queued' AND available_at<=CURRENT_TIMESTAMP)
      OR (status='leased' AND lease_until<CURRENT_TIMESTAMP))
    ORDER BY created_at, id LIMIT 1`).bind(MAX_DISCOVERY_ATTEMPTS).first<{ id: number; canonical_url: string }>();
  if (!candidate) return json({ ok: true, candidate: null, retry_after_seconds: await discoveryQueueRetryAfter(env, 'discovery_url_candidates') });
  const claimed = await env.DB.prepare(`UPDATE discovery_url_candidates SET status='leased', attempts=attempts+1,
      lease_until=datetime('now', '+6 hours'), updated_at=CURRENT_TIMESTAMP WHERE id=? AND
      ((status='queued' AND available_at<=CURRENT_TIMESTAMP) OR (status='leased' AND lease_until<CURRENT_TIMESTAMP))`)
    .bind(candidate.id).run();
  if ((claimed.meta.changes ?? 0) !== 1) return json({ ok: true, candidate: null, busy: true });
  return json({ ok: true, candidate });
}

async function handleDiscoveryUrlResult(request: Request, env: Env, outcome: 'complete' | 'fail'): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { candidate_id?: number; error?: string; outcome?: string; reason?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Number.isSafeInteger(input.candidate_id) || (input.candidate_id ?? 0) <= 0) return json({ error: 'invalid_candidate_id' }, 400);
  if (outcome === 'complete') {
    const result = await env.DB.prepare("UPDATE discovery_url_candidates SET status='done', outcome=?, outcome_reason=?, lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'")
      .bind(['qualified', 'rejected', 'duplicate'].includes(input.outcome ?? '') ? input.outcome! : 'qualified', String(input.reason ?? '').slice(0, 250) || null, input.candidate_id).run();
    const batch = await env.DB.prepare('SELECT batch_id FROM discovery_url_candidates WHERE id=?').bind(input.candidate_id).first<{ batch_id: number | null }>();
    if (batch?.batch_id) {
      const finished = await env.DB.prepare("UPDATE discovery_batches SET status='complete', completed_at=CURRENT_TIMESTAMP WHERE id=? AND status!='complete' AND submitted=1 AND NOT EXISTS (SELECT 1 FROM discovery_url_candidates WHERE batch_id=? AND status NOT IN ('done','dead'))")
        .bind(batch.batch_id, batch.batch_id).run();
      if ((finished.meta.changes ?? 0) === 1) {
        const results = await env.DB.prepare(`SELECT outcome, COUNT(*) AS count FROM discovery_url_candidates WHERE batch_id=? GROUP BY outcome`).bind(batch.batch_id).all<{ outcome: string | null; count: number }>();
        const totals = new Map((results.results ?? []).map((row) => [row.outcome ?? 'pending', row.count]));
        const metric = await env.DB.prepare(`SELECT COUNT(*) AS scheduled FROM publications WHERE status='pending' AND scheduled_at IS NOT NULL`).first<{ scheduled: number }>();
        const message = `نتیجهٔ بستهٔ URL ${batch.batch_id}: واجدشرایط ${totals.get('qualified') ?? 0}، ردشده ${totals.get('rejected') ?? 0}، تکراری ${totals.get('duplicate') ?? 0}، در انتظار ${totals.get('pending') ?? 0}. زمان‌بندی‌شده ${metric?.scheduled ?? 0}.`;
        try { await sendText(env, env.TELEGRAM_ADMIN_ID, message); } catch { console.error('discovery_batch_result_notice_failed'); }
        await env.DB.prepare('UPDATE discovery_batches SET notification_sent=1 WHERE id=?').bind(batch.batch_id).run();
      }
    }
    return json({ ok: true, completed: (result.meta.changes ?? 0) === 1 });
  }
  const error = String(input.error ?? 'processing failed').slice(0, 300);
  const result = await env.DB.prepare(`UPDATE discovery_url_candidates SET
      status=CASE WHEN attempts >= ? THEN 'dead' ELSE 'queued' END,
      available_at=datetime('now', '+300 seconds'), lease_until=NULL, last_error=?, updated_at=CURRENT_TIMESTAMP
    WHERE id=? AND status='leased'`).bind(MAX_DISCOVERY_ATTEMPTS, error, input.candidate_id).run();
  return json({ ok: true, updated: (result.meta.changes ?? 0) === 1 });
}

async function handleSourceCheck(request: Request, env: Env): Promise<Response> {
  const key = request.headers.get('X-Processor-Key') ?? '';
  if (!env.PROCESSOR_API_KEY || !constantTimeEqual(key, env.PROCESSOR_API_KEY)) return json({ error: 'unauthorized' }, 401);
  let input: { creator_id?: string; external_id?: string; canonical_url?: string; sha256?: string; estimated_size?: number | null; view_count?: number; published_at?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!input.creator_id || !input.external_id || !input.canonical_url || !validPornhubUrl(input.canonical_url)) return json({ error: 'invalid_metadata' }, 400);
  if (!validPopularity(input.view_count, input.published_at)) return json({ error: 'popularity_or_recency_filter_failed' }, 422);
  const source = await env.DB.prepare("SELECT id FROM sources WHERE adapter_key='pornhub' AND creator_id IN (?, '*') AND enabled=1 AND redistribution_confirmed=1 ORDER BY CASE WHEN creator_id=? THEN 0 ELSE 1 END LIMIT 1")
    .bind(input.creator_id, input.creator_id).first<{ id: number }>();
  if (!source) return json({ error: 'source_not_authorized' }, 403);
  if (input.estimated_size != null && (!Number.isSafeInteger(input.estimated_size) || input.estimated_size <= 0)) return json({ error: 'invalid_size' }, 400);
  const cap = await mediaByteCap(env);
  if (input.estimated_size && input.estimated_size > cap) return json({ error: 'media_too_large', max_bytes: cap }, 413);
  if (input.sha256 && !/^[a-f0-9]{64}$/i.test(input.sha256)) return json({ error: 'invalid_sha256' }, 400);
  const existing = await env.DB.prepare(`SELECT id, status FROM media WHERE (source_id=? AND external_id=?)
      OR canonical_url=? OR (? IS NOT NULL AND sha256=?) LIMIT 1`).bind(source.id, input.external_id, input.canonical_url, input.sha256 ?? null, input.sha256?.toLowerCase() ?? null)
    .first<{ id: number; status: string }>();
  if (existing) {
    const key = `process:${await sha256Hex(`${input.creator_id}:${input.external_id}`)}`;
    await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND kind='process'").bind(key).run();
  }
  return json({ authorized: true, duplicate: Boolean(existing), media_id: existing?.id, status: existing?.status });
}

async function handleProcessorJob(request: Request, env: Env, action: 'claim' | 'complete' | 'fail'): Promise<Response> {
  const key = request.headers.get('X-Processor-Key') ?? '';
  if (!env.PROCESSOR_API_KEY || !constantTimeEqual(key, env.PROCESSOR_API_KEY)) return json({ error: 'unauthorized' }, 401);
  let input: { creator_id?: string; external_id?: string; canonical_url?: string; job_id?: number; error?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (action === 'claim') {
    if (!input.creator_id || !input.external_id || !input.canonical_url || !validPornhubUrl(input.canonical_url)) return json({ error: 'invalid_metadata' }, 400);
    const source = await env.DB.prepare("SELECT id FROM sources WHERE adapter_key='pornhub' AND creator_id IN (?, '*') AND enabled=1 AND redistribution_confirmed=1 ORDER BY CASE WHEN creator_id=? THEN 0 ELSE 1 END LIMIT 1")
      .bind(input.creator_id, input.creator_id).first<{ id: number }>();
    if (!source) return json({ error: 'source_not_authorized' }, 403);
    const item = await env.DB.prepare('SELECT id FROM media WHERE source_id=? AND external_id=?').bind(source.id, input.external_id).first<{ id: number }>();
    if (item) return json({ claimed: false, duplicate: true, media_id: item.id });
    const idempotency = `process:${await sha256Hex(`${input.creator_id}:${input.external_id}`)}`;
    await env.DB.prepare("INSERT OR IGNORE INTO jobs (kind, idempotency_key, status, payload_json) VALUES ('process', ?, 'queued', ?)")
      .bind(idempotency, JSON.stringify({ creator_id: input.creator_id, external_id: input.external_id })).run();
    const job = await env.DB.prepare('SELECT id, status, available_at FROM jobs WHERE idempotency_key=?').bind(idempotency)
      .first<{ id: number; status: string; available_at: string }>();
    if (!job) throw new Error('process job unavailable');
    if (job.status === 'dead' || job.status === 'succeeded') return json({ claimed: false, status: job.status, job_id: job.id });
    const claimed = await env.DB.prepare(`UPDATE jobs SET status='running', attempts=attempts+1, lease_until=datetime('now', '+6 hours'), updated_at=CURRENT_TIMESTAMP
      WHERE id=? AND ((status='queued' AND available_at<=CURRENT_TIMESTAMP) OR (status='running' AND lease_until<CURRENT_TIMESTAMP))`).bind(job.id).run();
    if ((claimed.meta.changes ?? 0) !== 1) return json({ claimed: false, status: job.status, available_at: job.available_at, job_id: job.id });
    return json({ claimed: true, job_id: job.id });
  }
  if (!Number.isSafeInteger(input.job_id) || (input.job_id ?? 0) <= 0) return json({ error: 'invalid_job_id' }, 400);
  if (action === 'complete') {
    const result = await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND kind='process' AND status='running'")
      .bind(input.job_id).run();
    return json({ ok: true, completed: (result.meta.changes ?? 0) === 1 });
  }
  const error = String(input.error ?? 'processing failed').slice(0, 300);
  const job = await env.DB.prepare("SELECT attempts, max_attempts FROM jobs WHERE id=? AND kind='process' AND status='running'")
    .bind(input.job_id).first<{ attempts: number; max_attempts: number }>();
  if (!job) return json({ ok: true, updated: false });
  const terminal = job.attempts >= job.max_attempts;
  const delay = Math.min(21600, 60 * 2 ** Math.min(job.attempts, 8));
  await env.DB.prepare("UPDATE jobs SET status=?, lease_until=NULL, available_at=datetime('now', ?), last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'")
    .bind(terminal ? 'dead' : 'queued', `+${delay} seconds`, error, input.job_id).run();
  await audit(env, terminal ? 'processor_job_dead' : 'processor_job_retry', null, 'job', String(input.job_id), { delay, error });
  if (terminal) {
    try { await sendText(env, env.TELEGRAM_ADMIN_ID, `یک job پس از ${job.max_attempts} تلاش متوقف شد. برای تلاش مجدد: /retry_job ${input.job_id}`); }
    catch { console.error('processor_job_dead_notification_failed'); }
  }
  return json({ ok: true, status: terminal ? 'dead' : 'queued', retry_after_seconds: terminal ? null : delay });
}

function decodeJpegBase64(raw: string): Uint8Array | null {
  if (!raw || raw.length > 700_000 || raw.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(raw)) return null;
  try {
    const binary = atob(raw);
    if (binary.length < 4 || binary.length > 512 * 1024 || binary.charCodeAt(0) !== 0xff || binary.charCodeAt(1) !== 0xd8 || binary.charCodeAt(2) !== 0xff) return null;
    return Uint8Array.from(binary, (character) => character.charCodeAt(0));
  } catch { return null; }
}

async function cacheThumbnailImage(env: Env, image: Uint8Array): Promise<string> {
  const jpegBuffer = new Uint8Array(image.byteLength);
  jpegBuffer.set(image);
  const sent = await sendPhoto(env, env.TELEGRAM_ADMIN_ID, new Blob([jpegBuffer.buffer as ArrayBuffer], { type: 'image/jpeg' }));
  const photo = sent.photo.at(-1);
  if (!photo?.file_id) throw new Error('Telegram did not return a thumbnail file_id');
  try { await telegramCall(env, 'deleteMessage', { chat_id: env.TELEGRAM_ADMIN_ID, message_id: sent.message_id }); }
  catch { console.error('temporary_thumbnail_message_cleanup_failed'); }
  return `tgfile:${photo.file_id}`;
}

async function handleIngest(request: Request, env: Env): Promise<Response> {
  const key = request.headers.get('X-Processor-Key') ?? '';
  if (!env.PROCESSOR_API_KEY || !constantTimeEqual(key, env.PROCESSOR_API_KEY)) return json({ error: 'unauthorized' }, 401);
  let input: IngestRequest;
  try { input = await request.json() as IngestRequest; } catch { return json({ error: 'invalid_json' }, 400); }
  const thumbnailBytes = input.thumbnail_image_b64 ? decodeJpegBase64(input.thumbnail_image_b64) : null;
  const thumbnailInputValid = input.thumbnail_url
    ? !input.thumbnail_image_b64 && validThumbnailUrl(input.thumbnail_url)
    : thumbnailBytes !== null;
  if (!input.creator_id || input.creator_id.length > 128 || !input.external_id || input.external_id.length > 200 ||
      !input.title || input.title.length > 500 || !validPornhubUrl(input.canonical_url) || input.canonical_url.length > 2048 ||
      !validPopularity(input.view_count, input.published_at) ||
      !Number.isSafeInteger(input.byte_size) || input.byte_size <= 0 || !/^[a-f0-9]{64}$/i.test(input.sha256) ||
      input.storage_transport !== 'mtproto' || !Number.isSafeInteger(input.telegram_storage_chat_id) ||
      !Number.isSafeInteger(input.telegram_storage_message_id) || input.telegram_storage_message_id <= 0 ||
      (input.score !== undefined && (!Number.isFinite(input.score) || input.score < 0 || input.score > 1)) ||
      JSON.stringify(input.metadata ?? {}).length > 16000 || !thumbnailInputValid) return json({ error: 'invalid_metadata' }, 400);
  if (input.telegram_storage_chat_id !== Number(env.STORAGE_CHANNEL_ID)) return json({ error: 'unexpected_storage_channel' }, 403);
  const allowedBytes = await mediaByteCap(env);
  if (input.byte_size > allowedBytes) return json({ error: 'media_too_large', max_bytes: allowedBytes }, 413);
  const source = await env.DB.prepare("SELECT id FROM sources WHERE adapter_key='pornhub' AND creator_id IN (?, '*') AND enabled=1 AND redistribution_confirmed=1 ORDER BY CASE WHEN creator_id=? THEN 0 ELSE 1 END LIMIT 1")
    .bind(input.creator_id, input.creator_id).first<{ id: number }>();
  if (!source) { await audit(env, 'ingest_source_denied', null, 'source', input.creator_id); return json({ error: 'source_not_authorized' }, 403); }
  const processingKey = `process:${await sha256Hex(`${input.creator_id}:${input.external_id}`)}`;
  const duplicate = await env.DB.prepare(`SELECT id, status FROM media WHERE (source_id=? AND external_id=?)
      OR canonical_url=? OR sha256=? LIMIT 1`)
    .bind(source.id, input.external_id, input.canonical_url, input.sha256.toLowerCase()).first<{ id: number; status: string }>();
  if (duplicate) {
    await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND kind='process'").bind(processingKey).run();
    return json({ ok: true, duplicate: true, media_id: duplicate.id, status: duplicate.status });
  }
  const thumbnailReference = input.thumbnail_url || (thumbnailBytes ? await cacheThumbnailImage(env, thumbnailBytes) : null);
  const categorySlug = input.category?.toLowerCase().replace(/[^a-z0-9-]/g, '').slice(0, 48) || 'general';
  await env.DB.prepare('INSERT OR IGNORE INTO categories (slug, name) VALUES (?, ?)').bind(categorySlug, categorySlug).run();
  const category = await env.DB.prepare('SELECT id FROM categories WHERE slug=? AND enabled=1').bind(categorySlug).first<{ id: number }>();
  if (!category) return json({ error: 'category_disabled' }, 403);
  const ttl = await setting(env, 'token_ttl_seconds', 2592000);
  const reusable = await setting(env, 'reusable_tokens', false);
  const rawToken = newAccessToken();
  const tokenHash = await sha256Hex(rawToken);
  const encryptedToken = await encryptToken(rawToken, env);
  const manualApproval = await setting(env, 'manual_approval', true);
  const initialStatus = manualApproval ? 'approved' : 'ready';
  const inserted = await env.DB.prepare(`INSERT INTO media
    (source_id, category_id, external_id, canonical_url, title, description, creator_id, published_at,
     duration_seconds, quality, thumbnail_url, mime_type, byte_size, sha256, score, metadata_json, storage_transport,
     telegram_storage_chat_id, telegram_storage_message_id, status)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
    .bind(source.id, category.id, input.external_id, input.canonical_url, input.title.slice(0, 500), input.description?.slice(0, 3000) ?? null,
      input.creator_id, input.published_at ?? null, input.duration_seconds ?? null, input.quality ?? null, thumbnailReference, input.mime_type ?? null,
      input.byte_size, input.sha256.toLowerCase(), Math.min(1, Math.max(0, Number(input.score ?? 0))), JSON.stringify(input.metadata ?? {}), input.storage_transport,
      input.telegram_storage_chat_id, input.telegram_storage_message_id, initialStatus).run();
  const mediaId = Number(inserted.meta.last_row_id);
  if (!Number.isSafeInteger(mediaId) || mediaId <= 0) throw new Error('media insert failed');
  const expires = new Date(Date.now() + ttl * 1000).toISOString().replace('T', ' ').replace('Z', '').slice(0, 19);
  await env.DB.prepare(`INSERT INTO access_tokens (media_id, token_hash, token_ciphertext, expires_at, reusable)
    VALUES (?, ?, ?, ?, ?)`).bind(mediaId, tokenHash, encryptedToken, expires, reusable ? 1 : 0).run();
  if (!manualApproval) {
    await env.DB.prepare("INSERT INTO jobs (kind, idempotency_key, media_id, status, payload_json) VALUES ('publish', ?, ?, 'queued', '{}')")
      .bind(`publish:${mediaId}`, mediaId).run();
    const caption = buildPublicationCaption(input.title, input.duration_seconds ?? null, categorySlug);
    await env.DB.prepare('INSERT INTO publications (media_id, channel_id, status, caption) VALUES (?, ?, ?, ?)')
      .bind(mediaId, Number(env.PUBLIC_CHANNEL_ID), 'pending', caption).run();
    await preparePublicationTiming(env, mediaId, caption);
    await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: mediaId });
  }
  await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND kind='process'").bind(processingKey).run();
  await audit(env, 'media_ingested', null, 'media', String(mediaId), { byte_size: input.byte_size, sha256: input.sha256.toLowerCase(), manual_approval: manualApproval });
  if (manualApproval) {
    try { await sendText(env, env.TELEGRAM_ADMIN_ID, `رسانه جدید در انتظار بررسی است؛ شناسه ${mediaId}: ${input.title.slice(0, 180)}\n/approve ${mediaId} یا /reject ${mediaId}`); } catch { /* persistent D1 state remains authoritative */ }
  }
  return json({ ok: true, media_id: mediaId, status: initialStatus }, 201);
}

async function handleThumbnailRepairList(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { limit?: number };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  const limit = Number.isSafeInteger(input.limit) ? Math.max(1, Math.min(input.limit!, 50)) : 20;
  const rows = await env.DB.prepare(`SELECT DISTINCT m.id AS media_id, m.telegram_storage_chat_id,
      m.telegram_storage_message_id, m.title, m.duration_seconds, m.thumbnail_url AS source_thumbnail_url
    FROM media m JOIN publications p ON p.media_id=m.id
    WHERE m.status='failed' AND p.status='failed'
      AND p.error_text LIKE '%failed to get HTTP URL content%'
      AND m.storage_transport='mtproto' AND m.telegram_storage_chat_id IS NOT NULL
      AND m.telegram_storage_message_id IS NOT NULL
    ORDER BY m.id LIMIT ?`).bind(limit).all<{
      media_id: number; telegram_storage_chat_id: number; telegram_storage_message_id: number;
      title: string; duration_seconds: number | null; source_thumbnail_url: string | null;
    }>();
  return json({ ok: true, items: rows.results ?? [] });
}

async function handleThumbnailRepairComplete(request: Request, env: Env): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { media_id?: number; thumbnail_image_b64?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  const mediaId = input.media_id;
  if (typeof mediaId !== 'number' || !Number.isSafeInteger(mediaId) || mediaId <= 0 || !input.thumbnail_image_b64) {
    return json({ error: 'invalid_thumbnail_repair' }, 400);
  }
  const thumbnail = decodeJpegBase64(input.thumbnail_image_b64);
  if (!thumbnail) return json({ error: 'invalid_thumbnail_image' }, 400);
  const eligible = await env.DB.prepare(`SELECT m.id FROM media m JOIN publications p ON p.media_id=m.id
    WHERE m.id=? AND m.status='failed' AND p.status='failed'
      AND p.error_text LIKE '%failed to get HTTP URL content%'
      AND m.storage_transport='mtproto' AND m.telegram_storage_chat_id IS NOT NULL
      AND m.telegram_storage_message_id IS NOT NULL LIMIT 1`).bind(mediaId).first<{ id: number }>();
  if (!eligible) return json({ error: 'media_not_eligible_for_thumbnail_repair' }, 409);

  let thumbnailReference: string;
  try { thumbnailReference = await cacheThumbnailImage(env, thumbnail); }
  catch (error) {
    console.error('thumbnail_repair_cache_failed', mediaId, error instanceof Error ? error.message.slice(0, 160) : 'unknown');
    return json({ error: 'thumbnail_cache_failed' }, 502);
  }
  await env.DB.batch([
    env.DB.prepare("UPDATE media SET thumbnail_url=?, status='ready', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='failed'")
      .bind(thumbnailReference, mediaId),
    env.DB.prepare(`UPDATE publications SET status='pending', scheduled_at=NULL, error_text=NULL
      WHERE media_id=? AND status='failed' AND error_text LIKE '%failed to get HTTP URL content%'`).bind(mediaId),
    env.DB.prepare("INSERT OR IGNORE INTO jobs (kind, idempotency_key, media_id, status, payload_json) VALUES ('publish', ?, ?, 'queued', '{}')")
      .bind(`publish:${mediaId}`, mediaId),
    env.DB.prepare("UPDATE jobs SET status='queued', attempts=0, available_at=CURRENT_TIMESTAMP, lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE kind='publish' AND media_id=?")
      .bind(mediaId),
  ]);
  try { await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: mediaId }); }
  catch { console.error('thumbnail_repair_publish_enqueue_failed', mediaId); }
  return json({ ok: true, media_id: mediaId, thumbnail_url: thumbnailReference, queued_for_publication: true });
}

async function publishMedia(env: Env, mediaId: number, forceImmediate = false): Promise<number | null> {
  const enabled = await setting(env, 'system_enabled', true);
  const paused = await setting(env, 'publishing_paused', false);
  const previewEnabled = await setting(env, 'preview_enabled', true);
  if (!enabled || paused || !previewEnabled) return 60;
  const job = await env.DB.prepare("SELECT available_at FROM jobs WHERE kind='publish' AND idempotency_key=?")
    .bind(`publish:${mediaId}`).first<{ available_at: string | null }>();
  if (job?.available_at) {
    const availableAt = Date.parse(job.available_at.replace(' ', 'T') + 'Z');
    if (availableAt > Date.now()) return Math.max(1, Math.ceil((availableAt - Date.now()) / 1000));
  }
  const publication = await env.DB.prepare('SELECT scheduled_at, caption FROM publications WHERE media_id=? AND status IN (\'pending\', \'failed\') ORDER BY id DESC LIMIT 1').bind(mediaId).first<{ scheduled_at: string | null; caption: string | null }>();
  if (!publication) return null;
  if (!publication.scheduled_at) {
    if (!forceImmediate && await publicationMode(env) === 'scheduled') {
      await reservePublicationSlot(env, mediaId, publication.caption ?? await publicationCaptionForMedia(env, mediaId));
      return 60;
    }
  } else {
    const scheduledAt = Date.parse(publication.scheduled_at.replace(' ', 'T') + 'Z');
    if (scheduledAt > Date.now()) return Math.max(1, Math.ceil((scheduledAt - Date.now()) / 1000));
  }
  const missingThumbnail = await env.DB.prepare('SELECT thumbnail_url FROM media WHERE id=?').bind(mediaId).first<{ thumbnail_url: string | null }>();
  if (!missingThumbnail?.thumbnail_url) {
    await env.DB.batch([
      env.DB.prepare("UPDATE media SET status='failed', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='ready'").bind(mediaId),
      env.DB.prepare("UPDATE publications SET status='failed', error_text='thumbnail missing' WHERE media_id=? AND status='pending'").bind(mediaId),
    ]);
    try { await sendText(env, env.TELEGRAM_ADMIN_ID, `انتشار متوقف شد: thumbnail برای رسانه ${mediaId} موجود نیست؛ مورد برای بررسی نیازمند اصلاح است.`); } catch { console.error('thumbnail_missing_notice_failed'); }
    return null;
  }
  const claimed = await env.DB.prepare("UPDATE media SET status='publishing', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='ready'").bind(mediaId).run();
  if ((claimed.meta.changes ?? 0) !== 1) return null;
  await env.DB.prepare("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=datetime('now', '+120 seconds'), updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND status IN ('queued', 'running')")
    .bind(`publish:${mediaId}`).run();
  const media = await env.DB.prepare(`SELECT m.title, m.duration_seconds, m.thumbnail_url, c.name AS category_name, p.id AS publication_id
    FROM media m LEFT JOIN categories c ON c.id=m.category_id JOIN publications p ON p.media_id=m.id
    WHERE m.id=? AND p.status IN ('pending','failed') ORDER BY p.id DESC LIMIT 1`).bind(mediaId).first<{
      title: string; duration_seconds: number | null; thumbnail_url: string | null; category_name: string | null; publication_id: number;
    }>();
  if (!media || !media.thumbnail_url) {
    await env.DB.batch([
      env.DB.prepare("UPDATE media SET status='failed' WHERE id=?").bind(mediaId),
      env.DB.prepare("UPDATE publications SET status='failed', error_text='thumbnail missing' WHERE media_id=? AND status='pending'").bind(mediaId),
    ]);
    return null;
  }
  const token = await ensureDownloadToken(env, mediaId);
  const caption = buildPublicationCaption(media.title, media.duration_seconds, media.category_name);
  const photoReference = media.thumbnail_url.startsWith('tgfile:')
    ? media.thumbnail_url.slice('tgfile:'.length)
    : media.thumbnail_url;
  try {
    const keyboard = { inline_keyboard: [[{ text: '⬇️ دانلود', url: `https://t.me/${env.TELEGRAM_BOT_USERNAME}?start=${token}` }]] };
    const sent = await telegramCall<{ message_id: number }>(env, 'sendPhoto', {
      chat_id: env.PUBLIC_CHANNEL_ID, photo: photoReference, caption, reply_markup: keyboard,
    });
    await env.DB.batch([
      env.DB.prepare("UPDATE media SET status='published', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'").bind(mediaId),
      env.DB.prepare("UPDATE publications SET status='published', telegram_message_id=?, caption=?, published_at=CURRENT_TIMESTAMP WHERE id=? AND status='pending'").bind(sent.message_id, caption, media.publication_id),
      env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=?").bind(`publish:${mediaId}`),
    ]);
    await audit(env, 'media_published', null, 'media', String(mediaId), { message_id: sent.message_id });
    return null;
  } catch (error) {
    const description = error instanceof Error ? error.message : 'unknown';
    if (error instanceof TelegramError && error.code === 400) {
      await env.DB.batch([
        env.DB.prepare("UPDATE media SET status='failed', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'").bind(mediaId),
        env.DB.prepare("UPDATE publications SET status='failed', error_text=? WHERE id=? AND status='pending'").bind(description.slice(0, 500), media.publication_id),
        env.DB.prepare("UPDATE jobs SET status='failed', lease_until=NULL, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=?").bind(description.slice(0, 500), `publish:${mediaId}`),
      ]);
      try { await sendText(env, env.TELEGRAM_ADMIN_ID, `پست رسانه ${mediaId} به‌دلیل خطای thumbnail/درخواست Telegram منتشر نشد؛ جزئیات در لاگ Worker ثبت شد.`); } catch { console.error('thumbnail_publish_notice_failed'); }
      return null;
    }
    if (error instanceof TelegramError && error.code === 429) {
      await env.DB.prepare("UPDATE media SET status='ready', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'").bind(mediaId).run();
      await env.DB.prepare("UPDATE jobs SET status='queued', lease_until=NULL, available_at=datetime('now', ?), last_error=? WHERE idempotency_key=?")
        .bind(`+${error.retryAfter ?? 30} seconds`, description, `publish:${mediaId}`).run();
      return error.retryAfter ?? 30;
    }
    await env.DB.batch([
      env.DB.prepare("UPDATE media SET status='publication_uncertain', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'").bind(mediaId),
      env.DB.prepare("UPDATE publications SET status='uncertain', error_text=? WHERE id=? AND status='pending'").bind(description.slice(0, 500), media.publication_id),
      env.DB.prepare("UPDATE jobs SET status='failed', lease_until=NULL, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=?").bind(description.slice(0, 500), `publish:${mediaId}`),
    ]);
    await audit(env, 'publication_uncertain', null, 'media', String(mediaId));
    return null;
  }
}

async function deliverMedia(env: Env, deliveryId: number): Promise<number | null> {
  const enabled = await setting(env, 'system_enabled', true);
  const deliveryEnabled = await setting(env, 'private_delivery_enabled', true);
  if (!enabled || !deliveryEnabled) return 60;
  const delivery = await env.DB.prepare("SELECT id, user_telegram_id, media_id, status, next_attempt_at FROM delivery_requests WHERE id=?").bind(deliveryId).first<{
    id: number; user_telegram_id: number; media_id: number; status: string; next_attempt_at: string;
  }>();
  if (!delivery || delivery.status !== 'pending') return null;
  if (delivery.next_attempt_at > nowSql()) return Math.max(1, Math.ceil((Date.parse(delivery.next_attempt_at.replace(' ', 'T') + 'Z') - Date.now()) / 1000));
  const claim = await env.DB.prepare("UPDATE delivery_requests SET status='sending', send_lease_until=datetime('now', '+90 seconds') WHERE id=? AND status='pending' AND next_attempt_at <= CURRENT_TIMESTAMP").bind(deliveryId).run();
  if ((claim.meta.changes ?? 0) !== 1) return null;
  const media = await env.DB.prepare("SELECT telegram_storage_chat_id, telegram_storage_message_id, status FROM media WHERE id=?")
    .bind(delivery.media_id).first<{ telegram_storage_chat_id: number | null; telegram_storage_message_id: number | null; status: string }>();
  if (!media || media.status !== 'published' || media.telegram_storage_chat_id === null || media.telegram_storage_message_id === null) {
    await env.DB.prepare("UPDATE delivery_requests SET status='failed', error_text='media storage reference unavailable', send_lease_until=NULL WHERE id=? AND status='sending'").bind(deliveryId).run();
    return null;
  }
  try {
    const sent = await telegramCall<{ message_id: number }>(env, 'copyMessage', {
      chat_id: delivery.user_telegram_id,
      from_chat_id: media.telegram_storage_chat_id,
      message_id: media.telegram_storage_message_id,
      reply_markup: { inline_keyboard: [[{ text: 'ارسال مجدد', callback_data: `retry:${deliveryId}` }]] },
    });
    const seconds = await setting(env, 'deletion_seconds', 20);
    const runAt = new Date(Date.now() + seconds * 1000).toISOString().replace('T', ' ').replace('Z', '').slice(0, 19);
    await env.DB.batch([
      env.DB.prepare("UPDATE delivery_requests SET status='sent', telegram_message_id=?, send_lease_until=NULL, completed_at=CURRENT_TIMESTAMP WHERE id=? AND status='sending'").bind(sent.message_id, deliveryId),
      env.DB.prepare(`INSERT OR IGNORE INTO deletion_tasks (delivery_request_id, idempotency_key, chat_id, message_id, run_at, next_attempt_at, status)
        VALUES (?, ?, ?, ?, ?, ?, 'scheduled')`).bind(deliveryId, `delete:${deliveryId}`, delivery.user_telegram_id, sent.message_id, runAt, runAt),
    ]);
    const task = await env.DB.prepare('SELECT id FROM deletion_tasks WHERE delivery_request_id=?').bind(deliveryId).first<{ id: number }>();
    if (task) {
      try { await env.DELETE_QUEUE.send({ type: 'delete', task_id: task.id }, { delaySeconds: Math.max(1, seconds) }); }
      catch { console.error('delete_enqueue_failed; scheduled sweep will recover'); }
    }
    try { await audit(env, 'delivery_sent', delivery.user_telegram_id, 'media', String(delivery.media_id), { message_id: sent.message_id }); }
    catch { console.error('delivery_audit_write_failed'); }
    try { await sendText(env, delivery.user_telegram_id, 'اگر فایل پس از ۲۰ ثانیه حذف شد، برای ارسال دوباره دکمه را بزنید.', { reply_markup: { inline_keyboard: [[{ text: 'ارسال مجدد', callback_data: `retry:${deliveryId}` }]] } }); }
    catch { console.error('delivery_retry_button_failed'); }
    return null;
  } catch (error) {
    const description = error instanceof Error ? error.message : 'unknown';
    if (error instanceof TelegramError && error.code === 429) {
      const delay = error.retryAfter ?? 30;
      await env.DB.prepare("UPDATE delivery_requests SET status='pending', send_lease_until=NULL, next_attempt_at=datetime('now', ?), error_text=? WHERE id=? AND status='sending'")
        .bind(`+${delay} seconds`, description.slice(0, 500), deliveryId).run();
      return delay;
    }
    const isExplicitClientError = error instanceof TelegramError && error.code !== undefined && error.code >= 400 && error.code < 500;
    await env.DB.prepare("UPDATE delivery_requests SET status=?, send_lease_until=NULL, error_text=? WHERE id=? AND status='sending'")
      .bind(isExplicitClientError ? 'failed' : 'uncertain', description.slice(0, 500), deliveryId).run();
    await audit(env, isExplicitClientError ? 'delivery_failed' : 'delivery_uncertain', delivery.user_telegram_id, 'media', String(delivery.media_id));
    return null;
  }
}

async function sendBroadcastRecipient(env: Env, recipientId: number): Promise<number | null> {
  const recipient = await env.DB.prepare(`SELECT r.id, r.broadcast_id, r.telegram_user_id, r.status, b.message_text
    FROM broadcast_recipients r JOIN broadcast_jobs b ON b.id=r.broadcast_id WHERE r.id=?`).bind(recipientId)
    .first<{ id: number; broadcast_id: number; telegram_user_id: number; status: string; message_text: string }>();
  if (!recipient || recipient.status !== 'queued') return null;
  const claim = await env.DB.prepare("UPDATE broadcast_recipients SET status='sending', attempts=attempts+1, lease_until=datetime('now', '+2 minutes'), updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='queued'").bind(recipientId).run();
  if ((claim.meta.changes ?? 0) !== 1) return null;
  try {
    await sendText(env, recipient.telegram_user_id, recipient.message_text);
    await env.DB.batch([
      env.DB.prepare("UPDATE broadcast_recipients SET status='sent', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='sending'").bind(recipientId),
      env.DB.prepare('UPDATE broadcast_jobs SET sent_count=sent_count+1 WHERE id=?').bind(recipient.broadcast_id),
    ]);
  } catch (error) {
    const description = error instanceof Error ? error.message : 'unknown';
    const blocked = error instanceof TelegramError && error.code === 403;
    await env.DB.batch([
      env.DB.prepare("UPDATE broadcast_recipients SET status='failed', lease_until=NULL, last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='sending'").bind(description.slice(0, 500), recipientId),
      env.DB.prepare('UPDATE broadcast_jobs SET failed_count=failed_count+1 WHERE id=?').bind(recipient.broadcast_id),
      ...(blocked ? [env.DB.prepare('UPDATE users SET blocked=1 WHERE telegram_user_id=?').bind(recipient.telegram_user_id)] : []),
    ]);
  }
  const pending = await env.DB.prepare("SELECT COUNT(*) AS n FROM broadcast_recipients WHERE broadcast_id=? AND status IN ('queued','sending')").bind(recipient.broadcast_id).first<{ n: number }>();
  if ((pending?.n ?? 0) === 0) await env.DB.prepare("UPDATE broadcast_jobs SET status='complete', completed_at=CURRENT_TIMESTAMP WHERE id=?").bind(recipient.broadcast_id).run();
  return null;
}

async function deleteMessage(env: Env, taskId: number): Promise<number | null> {
  const task = await env.DB.prepare('SELECT id, delivery_request_id, chat_id, message_id, status, attempts, max_attempts, next_attempt_at, lease_until FROM deletion_tasks WHERE id=?').bind(taskId).first<{
    id: number; delivery_request_id: number; chat_id: number; message_id: number; status: string; attempts: number; max_attempts: number; next_attempt_at: string; lease_until: string | null;
  }>();
  if (!task || task.status === 'deleted' || task.status === 'dead') return null;
  if (task.next_attempt_at > nowSql()) return Math.max(1, Math.ceil((Date.parse(task.next_attempt_at.replace(' ', 'T') + 'Z') - Date.now()) / 1000));
  const claim = await env.DB.prepare(`UPDATE deletion_tasks SET status='leased', lease_until=datetime('now', '+60 seconds'), attempts=attempts+1, updated_at=CURRENT_TIMESTAMP
    WHERE id=? AND (status='scheduled' OR (status='leased' AND lease_until < CURRENT_TIMESTAMP)) AND next_attempt_at <= CURRENT_TIMESTAMP`).bind(taskId).run();
  if ((claim.meta.changes ?? 0) !== 1) return null;
  try {
    await telegramCall(env, 'deleteMessage', { chat_id: task.chat_id, message_id: task.message_id });
    await env.DB.prepare("UPDATE deletion_tasks SET status='deleted', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'").bind(taskId).run();
    await audit(env, 'message_deleted', null, 'delivery', String(task.delivery_request_id ?? taskId));
    return null;
  } catch (error) {
    const description = error instanceof Error ? error.message : 'unknown';
    if (error instanceof TelegramError && /message to delete not found|message_id_invalid/i.test(description)) {
      await env.DB.prepare("UPDATE deletion_tasks SET status='deleted', lease_until=NULL, last_error='already absent', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'").bind(taskId).run();
      return null;
    }
    const delay = error instanceof TelegramError && error.code === 429 ? (error.retryAfter ?? 30) : Math.min(3600, 2 ** Math.min(task.attempts + 1, 10));
    const terminal = !(error instanceof TelegramError && (error.code === 429 || (error.code !== undefined && error.code >= 500))) && task.attempts + 1 >= task.max_attempts;
    await env.DB.prepare(`UPDATE deletion_tasks SET status=?, lease_until=NULL, next_attempt_at=datetime('now', ?), last_error=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'`)
      .bind(terminal ? 'dead' : 'scheduled', `+${delay} seconds`, description.slice(0, 500), taskId).run();
    await audit(env, terminal ? 'deletion_dead' : 'deletion_retry', null, 'deletion_task', String(taskId), { delay, error: description.slice(0, 120) });
    return terminal ? null : delay;
  }
}

async function updatePublicationBatchProgress(env: Env, batchId: number, final = false) {
  const batch = await env.DB.prepare(`SELECT total_count, published_count, failed_count, progress_chat_id, progress_message_id
    FROM publication_batches WHERE id=?`).bind(batchId).first<{
    total_count: number; published_count: number; failed_count: number; progress_chat_id: number | null; progress_message_id: number | null;
  }>();
  if (!batch?.progress_chat_id || !batch.progress_message_id) return;
  const done = batch.published_count + batch.failed_count;
  const text = `${final ? 'انتشار گروهی کامل شد' : 'انتشار گروهی در حال انجام'} (${batchId})\n` +
    `پیشرفت: ${done}/${batch.total_count}\n` +
    `موفق: ${batch.published_count} | ناموفق/نامطمئن: ${batch.failed_count} | باقی‌مانده: ${Math.max(0, batch.total_count - done)}`;
  try {
    await telegramCall(env, 'editMessageText', {
      chat_id: batch.progress_chat_id, message_id: batch.progress_message_id, text,
      disable_web_page_preview: true,
    });
  } catch (error) {
    console.error('publication_batch_progress_update_failed', batchId, error instanceof Error ? error.message.slice(0, 120) : 'unknown');
  }
}

async function processPublicationBatch(env: Env, batchId: number): Promise<number | null> {
  const defer = async (seconds: number) => {
    const safeDelay = Math.max(1, Math.min(seconds, 43200));
    await env.DB.prepare("UPDATE publication_batches SET lease_until=datetime('now', ?) WHERE id=? AND status='running'")
      .bind(`+${safeDelay} seconds`, batchId).run();
    return safeDelay;
  };
  const lock = await env.DB.prepare(`UPDATE publication_batches SET lease_until=datetime('now', '+120 seconds')
    WHERE id=? AND status='running' AND (lease_until IS NULL OR lease_until<CURRENT_TIMESTAMP)`).bind(batchId).run();
  if ((lock.meta.changes ?? 0) !== 1) {
    const state = await env.DB.prepare('SELECT status FROM publication_batches WHERE id=?').bind(batchId).first<{ status: string }>();
    return state?.status === 'running' ? 30 : null;
  }
  const batch = await env.DB.prepare("SELECT current_media_id FROM publication_batches WHERE id=? AND status='running'")
    .bind(batchId).first<{ current_media_id: number | null }>();
  if (!batch) return null;

  let mediaId = batch.current_media_id;
  if (mediaId === null) {
    const next = await env.DB.prepare(`SELECT media_id FROM publication_batch_items
      WHERE batch_id=? AND status='queued' ORDER BY media_id LIMIT 1`).bind(batchId).first<{ media_id: number }>();
    if (!next) {
      await env.DB.prepare("UPDATE publication_batches SET status='completed', lease_until=NULL, current_media_id=NULL, completed_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'").bind(batchId).run();
      await updatePublicationBatchProgress(env, batchId, true);
      const report = await env.DB.prepare('SELECT total_count, published_count, failed_count FROM publication_batches WHERE id=?')
        .bind(batchId).first<{ total_count: number; published_count: number; failed_count: number }>();
      if (report) {
        await audit(env, 'publication_batch_completed', null, 'publication_batch', String(batchId), report);
        try { await sendText(env, env.TELEGRAM_ADMIN_ID, `انتشار گروهی ${batchId} تمام شد: ${report.published_count}/${report.total_count} موفق، ${report.failed_count} ناموفق یا نامطمئن، باقی‌مانده 0.`); }
        catch { console.error('publication_batch_final_notice_failed', batchId); }
      }
      return null;
    }
    mediaId = next.media_id;
    await env.DB.batch([
      env.DB.prepare("UPDATE publication_batch_items SET status='running', updated_at=CURRENT_TIMESTAMP WHERE batch_id=? AND media_id=? AND status='queued'").bind(batchId, mediaId),
      env.DB.prepare("UPDATE publication_batches SET current_media_id=? WHERE id=? AND status='running'").bind(mediaId, batchId),
    ]);
  }

  const delay = await publishMedia(env, mediaId, true);
  if (delay !== null) return defer(delay);
  const media = await env.DB.prepare('SELECT status FROM media WHERE id=?').bind(mediaId).first<{ status: string }>();
  if (media?.status === 'publishing') return defer(30);
  const outcome = media?.status === 'published' ? 'published' : media?.status === 'publication_uncertain' ? 'uncertain' : 'failed';
  const error = outcome === 'published' ? null : await env.DB.prepare('SELECT error_text FROM publications WHERE media_id=? ORDER BY id DESC LIMIT 1')
    .bind(mediaId).first<{ error_text: string | null }>().then((row) => row?.error_text ?? `media status: ${media?.status ?? 'missing'}`);
  await env.DB.batch([
    env.DB.prepare("UPDATE publication_batch_items SET status=?, error_text=?, updated_at=CURRENT_TIMESTAMP WHERE batch_id=? AND media_id=? AND status='running'")
      .bind(outcome, error, batchId, mediaId),
    env.DB.prepare(`UPDATE publication_batches SET
      published_count=published_count+?, failed_count=failed_count+?, current_media_id=NULL, lease_until=NULL
      WHERE id=? AND current_media_id=? AND status='running'`)
      .bind(outcome === 'published' ? 1 : 0, outcome === 'published' ? 0 : 1, batchId, mediaId),
  ]);
  await updatePublicationBatchProgress(env, batchId);
  const remaining = await env.DB.prepare("SELECT COUNT(*) AS count FROM publication_batch_items WHERE batch_id=? AND status='queued'")
    .bind(batchId).first<{ count: number }>();
  if ((remaining?.count ?? 0) > 0) {
    await env.DELIVERY_QUEUE.send({ type: 'publication_batch', batch_id: batchId });
    return null;
  }
  await env.DB.prepare("UPDATE publication_batches SET status='completed', completed_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'").bind(batchId).run();
  await updatePublicationBatchProgress(env, batchId, true);
  const report = await env.DB.prepare('SELECT total_count, published_count, failed_count FROM publication_batches WHERE id=?')
    .bind(batchId).first<{ total_count: number; published_count: number; failed_count: number }>();
  if (report) {
    await audit(env, 'publication_batch_completed', null, 'publication_batch', String(batchId), report);
    try { await sendText(env, env.TELEGRAM_ADMIN_ID, `انتشار گروهی ${batchId} تمام شد: ${report.published_count}/${report.total_count} موفق، ${report.failed_count} ناموفق یا نامطمئن، باقی‌مانده 0.`); }
    catch { console.error('publication_batch_final_notice_failed', batchId); }
  }
  return null;
}

async function handleQueue(batch: QueueBatch<QueueMessage>, env: Env) {
  for (const message of batch.messages) {
    let delay: number | null = null;
    try {
      const body = message.body;
      if (body.type === 'publish') delay = await publishMedia(env, body.media_id);
      else if (body.type === 'publication_batch') delay = await processPublicationBatch(env, body.batch_id);
      else if (body.type === 'deliver') delay = await deliverMedia(env, body.delivery_id);
      else if (body.type === 'delete') delay = await deleteMessage(env, body.task_id);
      else if (body.type === 'broadcast') delay = await sendBroadcastRecipient(env, body.recipient_id);
      if (delay !== null) message.retry({ delaySeconds: Math.max(1, Math.min(delay, 43200)) });
      else message.ack();
    } catch (error) {
      console.error('queue_task_error', error instanceof Error ? error.message : 'unknown');
      message.retry({ delaySeconds: 30 });
    }
  }
}

async function synchronizePublishedCaptions(env: Env, limit = 20): Promise<{ updated: number; remaining: number }> {
  const rows = await env.DB.prepare(`SELECT p.id, p.media_id, p.channel_id, p.telegram_message_id,
      m.title, m.duration_seconds, c.name AS category_name
    FROM publications p JOIN media m ON m.id=p.media_id LEFT JOIN categories c ON c.id=m.category_id
    WHERE p.status='published' AND p.telegram_message_id IS NOT NULL AND p.caption IS NULL
      AND p.caption_sync_attempts < 5 ORDER BY p.id LIMIT ?`)
    .bind(limit).all<{
      id: number; media_id: number; channel_id: number; telegram_message_id: number;
      title: string; duration_seconds: number | null; category_name: string | null;
    }>();
  let updated = 0;
  for (const row of rows.results ?? []) {
    const caption = buildPublicationCaption(row.title, row.duration_seconds, row.category_name);
    try {
      const token = await ensureDownloadToken(env, row.media_id);
      await telegramCall(env, 'editMessageCaption', {
        chat_id: row.channel_id,
        message_id: row.telegram_message_id,
        caption,
        reply_markup: { inline_keyboard: [[{
          text: '⬇️ دانلود', url: `https://t.me/${env.TELEGRAM_BOT_USERNAME}?start=${token}`,
        }]] },
      });
      await env.DB.prepare('UPDATE publications SET caption=?, caption_sync_attempts=0 WHERE id=?')
        .bind(caption, row.id).run();
      updated += 1;
    } catch (error) {
      if (error instanceof TelegramError && /message is not modified/i.test(error.message)) {
        await env.DB.prepare('UPDATE publications SET caption=?, caption_sync_attempts=0 WHERE id=?')
          .bind(caption, row.id).run();
        updated += 1;
        continue;
      }
      await env.DB.prepare('UPDATE publications SET caption_sync_attempts=caption_sync_attempts+1 WHERE id=?').bind(row.id).run();
      console.error('published_caption_sync_failed', row.id, error instanceof Error ? error.message.slice(0, 160) : 'unknown');
    }
  }
  const remaining = await env.DB.prepare(`SELECT COUNT(*) AS count FROM publications
    WHERE status='published' AND telegram_message_id IS NOT NULL AND caption IS NULL AND caption_sync_attempts < 5`)
    .first<{ count: number }>();
  if ((remaining?.count ?? 0) === 0) {
    await env.DB.prepare(`INSERT INTO system_settings (key, value_json) VALUES ('caption_sync_pending', 'false')
      ON CONFLICT(key) DO UPDATE SET value_json='false', updated_at=CURRENT_TIMESTAMP`).run();
    const exhausted = await env.DB.prepare(`SELECT COUNT(*) AS count FROM publications
      WHERE status='published' AND telegram_message_id IS NOT NULL AND caption IS NULL AND caption_sync_attempts >= 5`)
      .first<{ count: number }>();
    if ((exhausted?.count ?? 0) > 0) {
      try { await sendText(env, env.TELEGRAM_ADMIN_ID, `اصلاح قالب کپشن و دکمهٔ دانلود ${exhausted?.count} پست پس از چند تلاش ناموفق ماند؛ /caption_sync برای تلاش دوباره.`); }
      catch { console.error('caption_sync_failure_notice_failed'); }
    }
  }
  return { updated, remaining: remaining?.count ?? 0 };
}

async function scheduled(_controller: ScheduledController, env: Env) {
  await closeCompletedSponsors(env);
  await env.DB.prepare("UPDATE publication_batches SET status='failed', completed_at=CURRENT_TIMESTAMP WHERE status='preparing' AND created_at < datetime('now', '-10 minutes')").run();
  if (await setting(env, 'caption_sync_pending', false)) await synchronizePublishedCaptions(env);
  // A send that outlived its lease has an ambiguous external outcome; never resend it automatically.
  const uncertain = await env.DB.prepare("UPDATE delivery_requests SET status='uncertain', send_lease_until=NULL, error_text='send lease expired; manual reconciliation required' WHERE status='sending' AND send_lease_until < CURRENT_TIMESTAMP").run();
  if ((uncertain.meta.changes ?? 0) > 0) await audit(env, 'delivery_lease_expired', null, 'delivery', undefined, { count: uncertain.meta.changes });
  await env.DB.prepare("UPDATE media SET status='publication_uncertain', updated_at=CURRENT_TIMESTAMP WHERE status='publishing' AND id IN (SELECT media_id FROM jobs WHERE kind='publish' AND status='running' AND lease_until < CURRENT_TIMESTAMP)").run();
  await env.DB.prepare("UPDATE jobs SET status='failed', lease_until=NULL, last_error='publish lease expired; manual reconciliation required' WHERE kind='publish' AND status='running' AND lease_until < CURRENT_TIMESTAMP").run();
  await env.DB.prepare("UPDATE deletion_tasks SET status='scheduled', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE status='leased' AND lease_until < CURRENT_TIMESTAMP").run();
  const due = await env.DB.prepare("SELECT id FROM deletion_tasks WHERE status='scheduled' AND next_attempt_at <= CURRENT_TIMESTAMP ORDER BY next_attempt_at LIMIT 100").all<{ id: number }>();
  for (const task of due.results ?? []) await env.DELETE_QUEUE.send({ type: 'delete', task_id: task.id });
  const pendingDeliveries = await env.DB.prepare("SELECT id FROM delivery_requests WHERE status='pending' AND next_attempt_at <= CURRENT_TIMESTAMP ORDER BY requested_at LIMIT 100").all<{ id: number }>();
  for (const item of pendingDeliveries.results ?? []) await env.DELIVERY_QUEUE.send({ type: 'deliver', delivery_id: item.id });
  const mode = await publicationMode(env);
  if (mode === 'scheduled') {
    const unscheduled = await env.DB.prepare(`SELECT p.media_id, m.title, m.duration_seconds, c.name AS category_name
      FROM publications p JOIN media m ON m.id=p.media_id LEFT JOIN categories c ON c.id=m.category_id
      WHERE p.status='pending' AND p.scheduled_at IS NULL AND m.status='ready'
        AND NOT EXISTS (SELECT 1 FROM publication_batch_items bi JOIN publication_batches b ON b.id=bi.batch_id
          WHERE bi.media_id=m.id AND b.status IN ('preparing','running'))
      ORDER BY p.id LIMIT 25`).all<{ media_id: number; title: string; duration_seconds: number | null; category_name: string | null }>();
    for (const item of unscheduled.results ?? []) {
      try { await reservePublicationSlot(env, item.media_id, buildPublicationCaption(item.title, item.duration_seconds, item.category_name)); }
      catch (error) { console.error('publication_slot_reservation_failed', item.media_id, error instanceof Error ? error.message : 'unknown'); }
    }
  }
  const readyMedia = await env.DB.prepare(`SELECT m.id FROM media m JOIN jobs j ON j.media_id=m.id JOIN publications p ON p.media_id=m.id
    WHERE m.status='ready' AND j.kind='publish' AND j.status='queued' AND j.available_at <= CURRENT_TIMESTAMP
      AND p.status='pending' AND (p.scheduled_at <= CURRENT_TIMESTAMP OR (p.scheduled_at IS NULL AND ?='immediate'))
      AND NOT EXISTS (SELECT 1 FROM publication_batch_items bi JOIN publication_batches b ON b.id=bi.batch_id
        WHERE bi.media_id=m.id AND b.status IN ('preparing','running'))
    ORDER BY p.scheduled_at LIMIT 100`).bind(mode).all<{ id: number }>();
  for (const item of readyMedia.results ?? []) await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: item.id });
  const activeBatches = await env.DB.prepare(`SELECT id FROM publication_batches
    WHERE status='running' AND (lease_until IS NULL OR lease_until<CURRENT_TIMESTAMP) ORDER BY id LIMIT 5`).all<{ id: number }>();
  for (const item of activeBatches.results ?? []) await env.DELIVERY_QUEUE.send({ type: 'publication_batch', batch_id: item.id });
  await env.DB.prepare("UPDATE broadcast_recipients SET status='queued', lease_until=NULL WHERE status='sending' AND lease_until < CURRENT_TIMESTAMP").run();
  await env.DB.prepare("UPDATE broadcast_jobs SET status='sending' WHERE status='queued'").run();
  const broadcastRecipients = await env.DB.prepare(`SELECT r.id FROM broadcast_recipients r JOIN broadcast_jobs b ON b.id=r.broadcast_id
    WHERE r.status='queued' AND b.status='sending' ORDER BY r.id LIMIT 100`).all<{ id: number }>();
  for (const recipient of broadcastRecipients.results ?? []) await env.DELIVERY_QUEUE.send({ type: 'broadcast', recipient_id: recipient.id });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (request.method === 'GET' && url.pathname === '/health') {
      try { await env.DB.prepare('SELECT 1').first(); return json({ ok: true, service: 'aphd-worker' }); }
      catch { return json({ ok: false, service: 'aphd-worker' }, 503); }
    }
    if (request.method === 'POST' && url.pathname === '/telegram/webhook') return handleTelegramWebhook(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/media/check') return handleSourceCheck(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/discovery/submit') return handleDiscoverySubmit(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/discovery/claim') return handleDiscoveryClaim(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/discovery/complete') return handleDiscoveryResult(request, env, 'complete');
    if (request.method === 'POST' && url.pathname === '/internal/discovery/fail') return handleDiscoveryResult(request, env, 'fail');
    if (request.method === 'POST' && url.pathname === '/internal/discovery/urls/submit') return handleDiscoveryUrlSubmit(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/discovery/urls/claim') return handleDiscoveryUrlClaim(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/discovery/urls/complete') return handleDiscoveryUrlResult(request, env, 'complete');
    if (request.method === 'POST' && url.pathname === '/internal/discovery/urls/fail') return handleDiscoveryUrlResult(request, env, 'fail');
    if (request.method === 'POST' && url.pathname === '/internal/jobs/claim') return handleProcessorJob(request, env, 'claim');
    if (request.method === 'POST' && url.pathname === '/internal/jobs/complete') return handleProcessorJob(request, env, 'complete');
    if (request.method === 'POST' && url.pathname === '/internal/jobs/fail') return handleProcessorJob(request, env, 'fail');
    if (request.method === 'POST' && url.pathname === '/internal/media/ingest') return handleIngest(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/media/thumbnail-repair/list') return handleThumbnailRepairList(request, env);
    if (request.method === 'POST' && url.pathname === '/internal/media/thumbnail-repair/complete') return handleThumbnailRepairComplete(request, env);
    return json({ error: 'not_found' }, 404);
  },
  async queue(batch: QueueBatch<QueueMessage>, env: Env) { await handleQueue(batch, env); },
  async scheduled(controller: ScheduledController, env: Env) { await scheduled(controller, env); },
};
