import type { Env, TelegramResponse } from './types';

export class TelegramError extends Error {
  constructor(
    message: string,
    public readonly code?: number,
    public readonly retryAfter?: number,
  ) {
    super(message);
    this.name = 'TelegramError';
  }
}

export async function telegramCall<T>(env: Env, method: string, payload: Record<string, unknown>): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
    });
  } catch {
    // Do not surface fetch error strings: some runtimes include the URL, which contains the bot token.
    throw new TelegramError('Telegram network request failed; URL redacted');
  }
  let data: TelegramResponse<T>;
  try {
    data = (await response.json()) as TelegramResponse<T>;
  } catch {
    throw new TelegramError(`Telegram returned invalid JSON (${response.status})`, response.status);
  }
  if (!response.ok || !data.ok) {
    throw new TelegramError(
      data.description ?? `Telegram API error (${response.status})`,
      data.error_code ?? response.status,
      data.parameters?.retry_after,
    );
  }
  return data.result as T;
}

export async function sendPhoto(env: Env, chatId: number | string, photo: Blob) {
  const form = new FormData();
  form.set('chat_id', String(chatId));
  form.set('photo', photo, 'thumbnail.jpg');
  let response: Response;
  try {
    response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendPhoto`, { method: 'POST', body: form });
  } catch {
    throw new TelegramError('Telegram photo upload failed; request URL redacted');
  }
  let data: TelegramResponse<{ message_id: number; photo: Array<{ file_id: string }> }>;
  try { data = (await response.json()) as typeof data; }
  catch { throw new TelegramError(`Telegram returned invalid JSON (${response.status})`, response.status); }
  if (!response.ok || !data.ok) throw new TelegramError(data.description ?? `Telegram API error (${response.status})`, data.error_code ?? response.status, data.parameters?.retry_after);
  return data.result!;
}

export async function sendVideo(env: Env, chatId: number | string, video: Blob, caption?: string) {
  const form = new FormData();
  form.set('chat_id', String(chatId));
  form.set('video', video, 'video.mp4');
  form.set('supports_streaming', 'true');
  if (caption) form.set('caption', caption);
  let response: Response;
  try {
    response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendVideo`, { method: 'POST', body: form });
  } catch {
    throw new TelegramError('Telegram video upload failed; request URL redacted');
  }
  let data: TelegramResponse<unknown>;
  try { data = (await response.json()) as TelegramResponse<unknown>; }
  catch { throw new TelegramError(`Telegram returned invalid JSON (${response.status})`, response.status); }
  if (!response.ok || !data.ok) throw new TelegramError(data.description ?? `Telegram API error (${response.status})`, data.error_code ?? response.status, data.parameters?.retry_after);
  return data.result;
}

export async function sendText(env: Env, chatId: number | string, text: string, extra: Record<string, unknown> = {}) {
  return telegramCall(env, 'sendMessage', {
    chat_id: chatId,
    text,
    disable_web_page_preview: true,
    ...extra,
  });
}
