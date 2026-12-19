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
  it('returns 404 for unknown routes', async () => {
    const response = await worker.fetch(new Request('https://worker.test/nope'), env);
    expect(response.status).toBe(404);
  });
});
