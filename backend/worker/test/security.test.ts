import { describe, expect, it } from 'vitest';
import { constantTimeEqual, decryptToken, encryptToken, newAccessToken, sha256Hex } from '../src/security';
import type { Env } from '../src/types';

const env = { TOKEN_ENCRYPTION_KEY: 'a'.repeat(64) } as Env;

describe('security primitives', () => {
  it('creates URL-safe high-entropy tokens', () => {
    const token = newAccessToken();
    expect(token).toMatch(/^[A-Za-z0-9_-]{32}$/);
    expect(newAccessToken()).not.toBe(token);
  });
  it('hashes access tokens before lookup', async () => {
    expect(await sha256Hex('sample')).toBe('af2bdbe1aa9b6ec1e2ade1d694f41fc71a831d0268e9891562113d8a62add1bf');
  });
  it('encrypts recoverable preview tokens with AES-GCM', async () => {
    const cipher = await encryptToken('private-link-token', env);
    expect(cipher).not.toContain('private-link-token');
    expect(await decryptToken(cipher, env)).toBe('private-link-token');
  });
  it('compares secrets without early length mismatch return', () => {
    expect(constantTimeEqual('secret', 'secret')).toBe(true);
    expect(constantTimeEqual('secret', 'secreT')).toBe(false);
    expect(constantTimeEqual('short', 'longer')).toBe(false);
  });
});
