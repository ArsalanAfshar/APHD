import type { Env, QueueMessage } from './types';
import { decryptToken, encryptToken, newAccessToken, sha256Hex, constantTimeEqual } from './security';
import { sendText, TelegramError, telegramCall } from './telegram';

interface TgUser { id: number; username?: string; first_name?: string; last_name?: string }
interface TgChat { id: number }
interface TgMessage { from?: TgUser; chat: TgChat; text?: string }
interface TgUpdate { update_id: number; message?: TgMessage }
interface QueueMsg<T> { body: T; ack(): void; retry(options?: { delaySeconds?: number }): void }
interface QueueBatch<T> { queue: string; messages: QueueMsg<T>[] }
interface ScheduledController { scheduledTime: number; cron: string }

const JSON_HEADERS = { 'content-type': 'application/json; charset=utf-8' };
const MAX_TOKEN_LENGTH = 64;
const SETTING_KEYS = new Set([
  'system_enabled', 'manual_approval', 'publishing_paused', 'preview_enabled', 'private_delivery_enabled',
  'deletion_seconds', 'token_ttl_seconds', 'max_requests_per_hour', 'reusable_tokens',
  'allow_repeat_media', 'max_media_bytes',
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
async function audit(env: Env, event: string, actor: number | null, subjectType?: string, subjectId?: string, details: Record<string, unknown> = {}) {
  await env.DB.prepare('INSERT INTO audit_logs (actor_telegram_user_id, event_type, subject_type, subject_id, details_json) VALUES (?, ?, ?, ?, ?)')
    .bind(actor, event, subjectType ?? null, subjectId ?? null, JSON.stringify(details)).run();
}
async function respondTelegram(env: Env, chatId: number, text: string) {
  try { await sendText(env, chatId, text); } catch (error) { console.error('telegram_reply_failed', error instanceof Error ? error.message : 'unknown'); }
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

async function handleAdmin(env: Env, user: TgUser, chatId: number, text: string) {
  if (String(user.id) !== env.TELEGRAM_ADMIN_ID) {
    await respondTelegram(env, chatId, 'دسترسی مدیریتی ندارید.');
    await audit(env, 'admin_denied', user.id, 'telegram_user', String(user.id));
    return;
  }
  await env.DB.prepare('INSERT OR IGNORE INTO admins (telegram_user_id) VALUES (?)').bind(user.id).run();
  const { command, args } = parseCommand(text);
  if (command === '/admin' || command === '/start') {
    await respondTelegram(env, chatId, 'پنل مدیریت\n/status وضعیت\n/pause توقف انتشار\n/resume ادامه انتشار\n/approve ID تأیید انتشار\n/reject ID رد رسانه\n/set کلید مقدار\n/authorize CREATOR_ID مبنای_مجوز یا /authorize * برای مجوز فراگیر\n/retry_job ID تلاش دوبارهٔ job متوقف‌شده');
    return;
  }
  if (command === '/pause' || command === '/resume') {
    const paused = command === '/pause';
    await env.DB.prepare("INSERT INTO system_settings (key, value_json, updated_by) VALUES ('publishing_paused', ?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP")
      .bind(JSON.stringify(paused), user.id).run();
    await audit(env, paused ? 'publishing_paused' : 'publishing_resumed', user.id);
    await respondTelegram(env, chatId, paused ? 'انتشار متوقف شد.' : 'انتشار ادامه یافت.');
    return;
  }
  if (command === '/status') {
    const counts = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM media GROUP BY status").all<{ status: string; count: number }>();
    const deliveries = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM delivery_requests GROUP BY status").all<{ status: string; count: number }>();
    const deletions = await env.DB.prepare("SELECT status, COUNT(*) AS count FROM deletion_tasks GROUP BY status").all<{ status: string; count: number }>();
    const format = (items: { results?: { status: string; count: number }[] }) => (items.results ?? []).map((x) => `${x.status}: ${x.count}`).join(', ') || '—';
    await respondTelegram(env, chatId, `رسانه‌ها: ${format(counts)}\nتحویل‌ها: ${format(deliveries)}\nحذف‌ها: ${format(deletions)}`);
    return;
  }
  if (command === '/set') {
    const [key, raw] = args;
    if (!key || raw === undefined || !SETTING_KEYS.has(key)) {
      await respondTelegram(env, chatId, 'کلید/مقدار نامعتبر است. کلیدهای مجاز: deletion_seconds, token_ttl_seconds, max_requests_per_hour, max_media_bytes, reusable_tokens, allow_repeat_media, preview_enabled, private_delivery_enabled, system_enabled');
      return;
    }
    let value: unknown;
    const boolValue = parseBoolean(raw);
    if (['system_enabled', 'manual_approval', 'preview_enabled', 'private_delivery_enabled', 'reusable_tokens', 'allow_repeat_media'].includes(key)) {
      if (boolValue === null) { await respondTelegram(env, chatId, 'برای این تنظیم true یا false وارد کنید.'); return; }
      value = boolValue;
    } else {
      const number = Number(raw);
      const limits: Record<string, [number, number]> = {
        deletion_seconds: [5, 172800], token_ttl_seconds: [60, 31536000],
        max_requests_per_hour: [1, 100], max_media_bytes: [1048576, 1073741824],
      };
      const [minimum, maximum] = limits[key] ?? [0, 0];
      if (!Number.isSafeInteger(number) || number < minimum || number > maximum) {
        await respondTelegram(env, chatId, `مقدار باید عدد صحیح بین ${minimum} و ${maximum} باشد.`);
        return;
      }
      value = number;
    }
    await env.DB.prepare('INSERT INTO system_settings (key, value_json, updated_by) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP')
      .bind(key, JSON.stringify(value), user.id).run();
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
    await env.DB.prepare("INSERT OR IGNORE INTO publications (media_id, channel_id, status, caption) VALUES (?, ?, 'pending', (SELECT title FROM media WHERE id=?))").bind(mediaId, Number(env.PUBLIC_CHANNEL_ID), mediaId).run();
    await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: mediaId });
    await audit(env, 'media_approved', user.id, 'media', String(mediaId));
    await respondTelegram(env, chatId, `رسانه ${mediaId} برای انتشار صف شد.`);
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
  if (String(user.id) === env.TELEGRAM_ADMIN_ID && (command === '/admin' || command === '/pause' || command === '/resume' || command === '/status' || command === '/set' || command === '/authorize' || command === '/disable_creator' || command === '/approve' || command === '/reject' || command === '/retry_job')) {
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

async function handleTelegramWebhook(request: Request, env: Env): Promise<Response> {
  const secret = request.headers.get('X-Telegram-Bot-Api-Secret-Token') ?? '';
  if (!env.TELEGRAM_WEBHOOK_SECRET || !constantTimeEqual(secret, env.TELEGRAM_WEBHOOK_SECRET)) return json({ error: 'unauthorized' }, 401);
  let update: TgUpdate;
  try { update = await request.json() as TgUpdate; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Number.isSafeInteger(update.update_id)) return json({ error: 'invalid_update' }, 400);
  if (update.message?.text) await handleStart(env, update, update.message);
  return json({ ok: true });
}

interface IngestRequest {
  creator_id: string; external_id: string; canonical_url: string; title: string; description?: string;
  published_at: string; view_count: number; duration_seconds?: number; quality?: string; thumbnail_url?: string; mime_type?: string;
  byte_size: number; sha256: string; score?: number; storage_transport: 'bot_api' | 'mtproto';
  telegram_storage_chat_id: number; telegram_storage_message_id: number; category?: string;
  metadata?: Record<string, unknown>;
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
  return Boolean(url.searchParams.get('viewkey')?.trim()) || url.pathname.startsWith('/embed/') || url.pathname === '/video/show';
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
  const cap = await setting(env, 'max_media_bytes', 1073741824);
  let accepted = 0;
  let duplicates = 0;
  let denied = 0;
  let tooLarge = 0;
  for (const item of items) {
    if (item.estimated_size && item.estimated_size > cap) { tooLarge += 1; continue; }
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
  if (!candidate) return json({ ok: true, candidate: null });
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
  if (!Array.isArray(input.urls) || input.urls.length < 1 || input.urls.length > MAX_DISCOVERY_BATCH) {
    return json({ error: 'invalid_batch_size', max_items: MAX_DISCOVERY_BATCH }, 400);
  }
  if (input.urls.some((raw) => typeof raw !== 'string' || raw.length > 2048 || !validPornhubVideoUrl(raw))) {
    return json({ error: 'invalid_candidate_url' }, 400);
  }
  let accepted = 0;
  let duplicates = 0;
  for (const raw of input.urls as string[]) {
    const canonicalUrl = new URL(raw).href;
    const result = await env.DB.prepare(`INSERT OR IGNORE INTO discovery_url_candidates (canonical_url) VALUES (?)`)
      .bind(canonicalUrl).run();
    if ((result.meta.changes ?? 0) === 1) accepted += 1;
    else duplicates += 1;
  }
  return json({ ok: true, received: input.urls.length, accepted, duplicates });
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
  if (!candidate) return json({ ok: true, candidate: null });
  const claimed = await env.DB.prepare(`UPDATE discovery_url_candidates SET status='leased', attempts=attempts+1,
      lease_until=datetime('now', '+6 hours'), updated_at=CURRENT_TIMESTAMP WHERE id=? AND
      ((status='queued' AND available_at<=CURRENT_TIMESTAMP) OR (status='leased' AND lease_until<CURRENT_TIMESTAMP))`)
    .bind(candidate.id).run();
  if ((claimed.meta.changes ?? 0) !== 1) return json({ ok: true, candidate: null, busy: true });
  return json({ ok: true, candidate });
}

async function handleDiscoveryUrlResult(request: Request, env: Env, outcome: 'complete' | 'fail'): Promise<Response> {
  if (!processorAuthorized(request, env)) return json({ error: 'unauthorized' }, 401);
  let input: { candidate_id?: number; error?: string };
  try { input = await request.json() as typeof input; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!Number.isSafeInteger(input.candidate_id) || (input.candidate_id ?? 0) <= 0) return json({ error: 'invalid_candidate_id' }, 400);
  if (outcome === 'complete') {
    const result = await env.DB.prepare("UPDATE discovery_url_candidates SET status='done', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='leased'")
      .bind(input.candidate_id).run();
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
  const cap = await setting(env, 'max_media_bytes', 1073741824);
  if (input.estimated_size && input.estimated_size > cap) return json({ error: 'media_too_large', max_bytes: cap }, 413);
  if (input.sha256 && !/^[a-f0-9]{64}$/i.test(input.sha256)) return json({ error: 'invalid_sha256' }, 400);
  const existing = await env.DB.prepare(`SELECT id, status FROM media WHERE (source_id=? AND external_id=?)
      OR (? IS NOT NULL AND sha256=?) LIMIT 1`).bind(source.id, input.external_id, input.sha256 ?? null, input.sha256?.toLowerCase() ?? null)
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

async function handleIngest(request: Request, env: Env): Promise<Response> {
  const key = request.headers.get('X-Processor-Key') ?? '';
  if (!env.PROCESSOR_API_KEY || !constantTimeEqual(key, env.PROCESSOR_API_KEY)) return json({ error: 'unauthorized' }, 401);
  let input: IngestRequest;
  try { input = await request.json() as IngestRequest; } catch { return json({ error: 'invalid_json' }, 400); }
  if (!input.creator_id || input.creator_id.length > 128 || !input.external_id || input.external_id.length > 200 ||
      !input.title || input.title.length > 500 || !validPornhubUrl(input.canonical_url) || input.canonical_url.length > 2048 ||
      !validPopularity(input.view_count, input.published_at) ||
      !Number.isSafeInteger(input.byte_size) || input.byte_size <= 0 || !/^[a-f0-9]{64}$/i.test(input.sha256) ||
      input.storage_transport !== 'mtproto' || !Number.isSafeInteger(input.telegram_storage_chat_id) ||
      !Number.isSafeInteger(input.telegram_storage_message_id) || input.telegram_storage_message_id <= 0 ||
      (input.score !== undefined && (!Number.isFinite(input.score) || input.score < 0 || input.score > 1)) ||
      JSON.stringify(input.metadata ?? {}).length > 16000 || !validThumbnailUrl(input.thumbnail_url)) return json({ error: 'invalid_metadata' }, 400);
  if (input.telegram_storage_chat_id !== Number(env.STORAGE_CHANNEL_ID)) return json({ error: 'unexpected_storage_channel' }, 403);
  const allowedBytes = await setting(env, 'max_media_bytes', 1073741824);
  if (input.byte_size > allowedBytes) return json({ error: 'media_too_large', max_bytes: allowedBytes }, 413);
  const source = await env.DB.prepare("SELECT id FROM sources WHERE adapter_key='pornhub' AND creator_id IN (?, '*') AND enabled=1 AND redistribution_confirmed=1 ORDER BY CASE WHEN creator_id=? THEN 0 ELSE 1 END LIMIT 1")
    .bind(input.creator_id, input.creator_id).first<{ id: number }>();
  if (!source) { await audit(env, 'ingest_source_denied', null, 'source', input.creator_id); return json({ error: 'source_not_authorized' }, 403); }
  const processingKey = `process:${await sha256Hex(`${input.creator_id}:${input.external_id}`)}`;
  const duplicate = await env.DB.prepare('SELECT id, status FROM media WHERE source_id=? AND external_id=?')
    .bind(source.id, input.external_id).first<{ id: number; status: string }>();
  if (duplicate) {
    await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND kind='process'").bind(processingKey).run();
    return json({ ok: true, duplicate: true, media_id: duplicate.id, status: duplicate.status });
  }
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
      input.creator_id, input.published_at ?? null, input.duration_seconds ?? null, input.quality ?? null, input.thumbnail_url ?? null, input.mime_type ?? null,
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
    await env.DB.prepare('INSERT INTO publications (media_id, channel_id, status, caption) VALUES (?, ?, ?, ?)')
      .bind(mediaId, Number(env.PUBLIC_CHANNEL_ID), 'pending', input.title.slice(0, 1024)).run();
    await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: mediaId });
  }
  await env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND kind='process'").bind(processingKey).run();
  await audit(env, 'media_ingested', null, 'media', String(mediaId), { byte_size: input.byte_size, sha256: input.sha256.toLowerCase(), manual_approval: manualApproval });
  if (manualApproval) {
    try { await sendText(env, env.TELEGRAM_ADMIN_ID, `رسانه جدید در انتظار بررسی است؛ شناسه ${mediaId}: ${input.title.slice(0, 180)}\n/approve ${mediaId} یا /reject ${mediaId}`); } catch { /* persistent D1 state remains authoritative */ }
  }
  return json({ ok: true, media_id: mediaId, status: initialStatus }, 201);
}

async function publishMedia(env: Env, mediaId: number): Promise<number | null> {
  const enabled = await setting(env, 'system_enabled', true);
  const paused = await setting(env, 'publishing_paused', false);
  const previewEnabled = await setting(env, 'preview_enabled', true);
  if (!enabled || paused || !previewEnabled) return 60;
  const claimed = await env.DB.prepare("UPDATE media SET status='publishing', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='ready'").bind(mediaId).run();
  if ((claimed.meta.changes ?? 0) !== 1) return null;
  await env.DB.prepare("UPDATE jobs SET status='running', attempts=attempts+1, lease_until=datetime('now', '+120 seconds'), updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=? AND status IN ('queued', 'running')")
    .bind(`publish:${mediaId}`).run();
  const media = await env.DB.prepare(`SELECT m.title, m.category_id, m.duration_seconds, m.quality, m.thumbnail_url, t.token_ciphertext, p.id AS publication_id
    FROM media m JOIN access_tokens t ON t.media_id=m.id JOIN publications p ON p.media_id=m.id
    WHERE m.id=? ORDER BY t.id LIMIT 1`).bind(mediaId).first<{
      title: string; category_id: number | null; duration_seconds: number | null; quality: string | null; thumbnail_url: string | null; token_ciphertext: string; publication_id: number;
    }>();
  if (!media) { await env.DB.prepare("UPDATE media SET status='failed' WHERE id=?").bind(mediaId).run(); return null; }
  const token = await decryptToken(media.token_ciphertext, env);
  const category = media.category_id ? await env.DB.prepare('SELECT name FROM categories WHERE id=?').bind(media.category_id).first<{ name: string }>() : null;
  const duration = media.duration_seconds ? `${Math.floor(media.duration_seconds / 60)}:${String(media.duration_seconds % 60).padStart(2, '0')}` : 'نامشخص';
  const caption = `${media.title}\nدسته: ${category?.name ?? 'عمومی'}\nمدت: ${duration}\nکیفیت: ${media.quality ?? 'نامشخص'}\nدریافت خصوصی: از دکمه زیر`;
  try {
    const keyboard = { inline_keyboard: [[{ text: 'دریافت خصوصی', url: `https://t.me/${env.TELEGRAM_BOT_USERNAME}?start=${token}` }]] };
    let sent: { message_id: number };
    if (media.thumbnail_url) {
      try {
        sent = await telegramCall<{ message_id: number }>(env, 'sendPhoto', {
          chat_id: env.PUBLIC_CHANNEL_ID, photo: media.thumbnail_url, caption: caption.slice(0, 1024), reply_markup: keyboard,
        });
      } catch (thumbnailError) {
        if (thumbnailError instanceof TelegramError && thumbnailError.code === 429) throw thumbnailError;
        sent = await telegramCall<{ message_id: number }>(env, 'sendMessage', {
          chat_id: env.PUBLIC_CHANNEL_ID, text: caption.slice(0, 4000), reply_markup: keyboard,
        });
      }
    } else {
      sent = await telegramCall<{ message_id: number }>(env, 'sendMessage', {
        chat_id: env.PUBLIC_CHANNEL_ID, text: caption.slice(0, 4000), reply_markup: keyboard,
      });
    }
    await env.DB.batch([
      env.DB.prepare("UPDATE media SET status='published', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='publishing'").bind(mediaId),
      env.DB.prepare("UPDATE publications SET status='published', telegram_message_id=?, published_at=CURRENT_TIMESTAMP WHERE id=? AND status='pending'").bind(sent.message_id, media.publication_id),
      env.DB.prepare("UPDATE jobs SET status='succeeded', lease_until=NULL, updated_at=CURRENT_TIMESTAMP WHERE idempotency_key=?").bind(`publish:${mediaId}`),
    ]);
    await audit(env, 'media_published', null, 'media', String(mediaId), { message_id: sent.message_id });
    return null;
  } catch (error) {
    const description = error instanceof Error ? error.message : 'unknown';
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

async function handleQueue(batch: QueueBatch<QueueMessage>, env: Env) {
  for (const message of batch.messages) {
    let delay: number | null = null;
    try {
      const body = message.body;
      if (body.type === 'publish') delay = await publishMedia(env, body.media_id);
      else if (body.type === 'deliver') delay = await deliverMedia(env, body.delivery_id);
      else if (body.type === 'delete') delay = await deleteMessage(env, body.task_id);
      if (delay !== null) message.retry({ delaySeconds: Math.max(1, Math.min(delay, 43200)) });
      else message.ack();
    } catch (error) {
      console.error('queue_task_error', error instanceof Error ? error.message : 'unknown');
      message.retry({ delaySeconds: 30 });
    }
  }
}

async function scheduled(_controller: ScheduledController, env: Env) {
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
  const readyMedia = await env.DB.prepare("SELECT m.id FROM media m JOIN jobs j ON j.media_id=m.id WHERE m.status='ready' AND j.kind='publish' AND j.status='queued' AND j.available_at <= CURRENT_TIMESTAMP ORDER BY m.created_at LIMIT 100").all<{ id: number }>();
  for (const item of readyMedia.results ?? []) await env.DELIVERY_QUEUE.send({ type: 'publish', media_id: item.id });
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
    return json({ error: 'not_found' }, 404);
  },
  async queue(batch: QueueBatch<QueueMessage>, env: Env) { await handleQueue(batch, env); },
  async scheduled(controller: ScheduledController, env: Env) { await scheduled(controller, env); },
};
