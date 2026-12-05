import test from 'node:test';
import assert from 'node:assert/strict';
import { buildWorldSocketUrl } from '../src/worldSocket.js';

test('uses ws for local HTTP development', () => {
    assert.equal(
        buildWorldSocketUrl({ protocol: 'http:', host: 'localhost:5173' }, 42),
        'ws://localhost:5173/api/ws/42',
    );
});

test('uses wss for HTTPS deployments', () => {
    assert.equal(
        buildWorldSocketUrl({ protocol: 'https:', host: 'game.example.com' }, 7),
        'wss://game.example.com/api/ws/7',
    );
});

test('encodes the session token without exposing it in the path', () => {
    assert.equal(
        buildWorldSocketUrl(
            { protocol: 'https:', host: 'game.example.com' },
            7,
            'token with&reserved=chars',
        ),
        'wss://game.example.com/api/ws/7?token=token%20with%26reserved%3Dchars',
    );
});

test('omits authentication query when no token is present', () => {
    assert.equal(
        buildWorldSocketUrl({ protocol: 'http:', host: 'localhost:8420' }, 3, ''),
        'ws://localhost:8420/api/ws/3',
    );
});
