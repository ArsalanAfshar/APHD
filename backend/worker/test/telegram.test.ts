import { afterEach, describe, expect, it, vi } from 'vitest';
import { TelegramError, telegramCall } from '../src/telegram';
import type { Env } from '../src/types';

const env = { TELEGRAM_BOT_TOKEN: 'test-token' } as Env;
afterEach(() => vi.unstubAllGlobals());

describe('Telegram transport error handling', () => {
  it('returns result for successful Bot API calls', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, result: { message_id: 12 } }), { status: 200 })));
    await expect(telegramCall(env, 'sendMessage', { chat_id: 1, text: 'test' })).resolves.toEqual({ message_id: 12 });
  });
  it('preserves retry_after from HTTP 429', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error_code: 429, description: 'Too Many Requests', parameters: { retry_after: 17 } }), { status: 429 })));
    await expect(telegramCall(env, 'deleteMessage', { chat_id: 1, message_id: 2 })).rejects.toMatchObject({ code: 429, retryAfter: 17 });
  });
});
