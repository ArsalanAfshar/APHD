import { describe, expect, it } from 'vitest';
import worker from '../src/index';
import type { Env } from '../src/types';

const env = { TELEGRAM_WEBHOOK_SECRET: 'expected', PROCESSOR_API_KEY: 'processor-secret' } as Env;

describe('HTTP security boundaries', () => {
  it('rejects Telegram webhooks with a missing/wrong secret', async () => {
    const response = await worker.fetch(new Request('https://worker.test/telegram/webhook', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ update_id: 1 }),
    }), env);
    expect(response.status).toBe(401);
  });
  it('rejects malformed update ids before any database access', async () => {
    const response = await worker.fetch(new Request('https://worker.test/telegram/webhook', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Telegram-Bot-Api-Secret-Token': 'expected' },
      body: JSON.stringify({ update_id: 'not-a-number' }),
    }), env);
    expect(response.status).toBe(400);
  });
  it('protects processor endpoints with a separate secret', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/media/ingest', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
    }), env);
    expect(response.status).toBe(401);
  });
  it('protects discovery submission and claim endpoints with the processor secret', async () => {
    for (const path of ['/internal/discovery/submit', '/internal/discovery/claim', '/internal/discovery/complete', '/internal/discovery/fail',
      '/internal/discovery/urls/submit', '/internal/discovery/urls/claim', '/internal/discovery/urls/complete', '/internal/discovery/urls/fail']) {
      const response = await worker.fetch(new Request(`https://worker.test${path}`, {
        method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
      }), env);
      expect(response.status).toBe(401);
    }
  });
  it('rejects discovery batches over the hard 50-candidate limit before database access', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/discovery/submit', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ items: Array.from({ length: 51 }, () => ({})) }),
    }), env);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: 'invalid_batch_size', max_items: 50 });
  });
  it('bounds URL-only discovery batches at 200 before database access', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/discovery/urls/submit', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ urls: Array.from({ length: 201 }, () => 'https://www.pornhub.com/view_video.php?viewkey=v1') }),
    }), env);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: 'invalid_batch_size', max_items: 200 });
  });
  it('queues valid URL-only candidates without requiring local metadata', async () => {
    const statements: { sql: string; values: unknown[] }[] = [];
    const mockDb = {
      prepare(sql: string) {
        return {
          bind(...values: unknown[]) {
            return {
              async run() {
                statements.push({ sql, values });
                return { meta: { changes: 1, last_row_id: 7 } };
              },
              async first() { return { ready: 0, archived: 0, scheduled: 0 }; },
              async all() { return { results: [] }; },
            };
          },
          async first() { return { ready: 0, archived: 0, scheduled: 0 }; },
        };
      },
    } as unknown as Env['DB'];
    const response = await worker.fetch(new Request('https://worker.test/internal/discovery/urls/submit', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ urls: ['https://www.pornhub.com/view_video.php?viewkey=video1'] }),
    }), { ...env, DB: mockDb });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, batch_id: 7, received: 1, accepted: 1, duplicates: 0 });
    expect(statements.some((statement) => statement.sql.includes('discovery_url_candidates'))).toBe(true);
    expect(statements[1].values).toEqual(['https://www.pornhub.com/view_video.php?viewkey=video1', 7]);
  });
  it('rejects URL-only candidates outside the Pornhub HTTPS allowlist before database access', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/discovery/urls/submit', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ urls: ['https://example.com/video'] }),
    }), env);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: 'invalid_candidate_url' });
  });
  it('rejects processor metadata outside the recent/popular discovery policy before database access', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/media/check', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ creator_id: 'creator', external_id: 'video',
        canonical_url: 'https://www.pornhub.com/view_video.php?viewkey=video', view_count: 49999, published_at: '20261219' }),
    }), env);
    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ error: 'popularity_or_recency_filter_failed' });
  });
  it('treats a null estimated size as unknown rather than invalid', async () => {
    const mockDb = {
      prepare(sql: string) {
        return {
          bind() {
            return {
              async first() {
                if (sql.includes('FROM sources')) return { id: 1 };
                return null;
              },
              async run() { return { meta: { changes: 0 } }; },
            };
          },
        };
      },
    } as unknown as Env['DB'];
    const today = new Date().toISOString().slice(0, 10);
    const response = await worker.fetch(new Request('https://worker.test/internal/media/check', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({ creator_id: 'creator', external_id: 'video',
        canonical_url: 'https://www.pornhub.com/view_video.php?viewkey=video',
        view_count: 60000, published_at: today, estimated_size: null }),
    }), { ...env, DB: mockDb });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ authorized: true, duplicate: false });
  });
  it('rejects Bot API-backed archive records; storage uploads must use MTProto', async () => {
    const response = await worker.fetch(new Request('https://worker.test/internal/media/ingest', {
      method: 'POST', headers: { 'content-type': 'application/json', 'X-Processor-Key': 'processor-secret' },
      body: JSON.stringify({
        creator_id: 'creator', external_id: 'video', canonical_url: 'https://www.pornhub.com/view_video.php?viewkey=video',
        title: 'fixture', byte_size: 1234, sha256: 'a'.repeat(64), storage_transport: 'bot_api',
        telegram_storage_chat_id: -100123, telegram_storage_message_id: 1,
      }),
    }), env);
    expect(response.status).toBe(400);
    expect(await response.json()).toEqual({ error: 'invalid_metadata' });
  });
  it('returns 404 for unknown routes', async () => {
    const response = await worker.fetch(new Request('https://worker.test/nope'), env);
    expect(response.status).toBe(404);
  });
});
