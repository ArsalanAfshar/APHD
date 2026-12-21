export interface Env {
  DB: D1Database;
  DELIVERY_QUEUE: Queue<QueueMessage>;
  DELETE_QUEUE: Queue<QueueMessage>;
  TELEGRAM_BOT_TOKEN: string;
  TELEGRAM_BOT_USERNAME: string;
  TELEGRAM_WEBHOOK_SECRET: string;
  TELEGRAM_ADMIN_ID: string;
  PUBLIC_CHANNEL_ID: string;
  STORAGE_CHANNEL_ID: string;
  PROCESSOR_API_KEY: string;
  TOKEN_ENCRYPTION_KEY: string;
  WEBHOOK_URL?: string;
}

export type QueueMessage =
  | { type: 'publish'; media_id: number }
  | { type: 'publication_batch'; batch_id: number }
  | { type: 'deliver'; delivery_id: number }
  | { type: 'delete'; task_id: number }
  | { type: 'broadcast'; recipient_id: number };

export interface TelegramResponse<T = Record<string, unknown>> {
  ok: boolean;
  result?: T;
  description?: string;
  error_code?: number;
  parameters?: { retry_after?: number };
}

export interface TelegramMessage {
  message_id: number;
  chat: { id: number };
  text?: string;
  caption?: string;
  document?: { file_id: string; file_size?: number };
  video?: { file_id: string; file_size?: number; duration?: number };
  audio?: { file_id: string; file_size?: number; duration?: number };
}
