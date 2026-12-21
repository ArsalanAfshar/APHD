import { afterEach, describe, expect, it, vi } from 'vitest';
import { TelegramError, sendPhoto, telegramCall } from '../src/telegram';
import type { Env } from '../src/types';

const env = { TELEGRAM_BOT_TOKEN: 'test-token' } as Env;
afterEach(() => vi.unstubAllGlobals());

describe('Telegram transport error handling', () => {
  it('returns result for successful Bot API calls', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, result: { message_id: 12 } }), { status: 200 })));
    await expect(telegramCall(env, 'sendMessage', { chat_id: 1, text: 'test' })).resolves.toEqual({ message_id: 12 });
  });
  it('uploads a thumbnail photo as multipart data and returns Telegram metadata', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true, result: { message_id: 44, photo: [{ file_id: 'file-id' }] },
    }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    const result = await sendPhoto(env, 123, new Blob([new Uint8Array([0xff, 0xd8, 0xff])], { type: 'image/jpeg' }));
    expect(result.message_id).toBe(44);
    expect(fetchMock.mock.calls[0][1].body).toBeInstanceOf(FormData);
  });

  it('preserves retry_after from HTTP 429', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error_code: 429, description: 'Too Many Requests', parameters: { retry_after: 17 } }), { status: 429 })));
    await expect(telegramCall(env, 'deleteMessage', { chat_id: 1, message_id: 2 })).rejects.toMatchObject({ code: 429, retryAfter: 17 });
  });
});
