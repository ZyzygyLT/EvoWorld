/**
 * Build the browser WebSocket URL for a world.
 * HTTPS pages must use WSS or browsers will block the mixed-content connection.
 */
export function buildWorldSocketUrl(locationLike, worldId, token = null) {
    const protocol = locationLike.protocol === 'https:' ? 'wss:' : 'ws:';
    const auth = token ? `?token=${encodeURIComponent(token)}` : '';
    return `${protocol}//${locationLike.host}/api/ws/${worldId}${auth}`;
}
