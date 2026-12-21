import { describe, expect, it } from 'vitest';
import worker from '../src/index';
import type { Env, QueueMessage } from '../src/types';

describe('sequential publication batch queue', () => {
  it('defers duplicate deliveries while another worker holds the batch lease', async () => {
    const statements: string[] = [];
    const db = {
      prepare(sql: string) {
        statements.push(sql);
        return {
          bind() {
            return {
              async run() { return { meta: { changes: 0 } }; },
              async first() { return { status: 'running' }; },
            };
          },
        };
      },
      batch: async () => [],
    } as unknown as Env['DB'];
    let retryDelay: number | undefined;
    let acknowledged = false;
    const message = {
      body: { type: 'publication_batch', batch_id: 8 } satisfies QueueMessage,
      ack() { acknowledged = true; },
      retry(options?: { delaySeconds?: number }) { retryDelay = options?.delaySeconds; },
    };

    await worker.queue({ queue: 'delivery', messages: [message] }, { DB: db } as Env);

    expect(statements[0]).toContain("lease_until=datetime('now', '+120 seconds')");
    expect(acknowledged).toBe(false);
    expect(retryDelay).toBe(30);
  });
});
