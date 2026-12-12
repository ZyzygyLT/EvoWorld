import React, { useEffect, useRef, useState } from 'react';
import WorldMap from './components/WorldMap.jsx';
import Sidebar from './components/Sidebar.jsx';
import ChroniclePanel from './components/ChroniclePanel.jsx';
import StartScreen from './components/StartScreen.jsx';
import Timeline from './components/Timeline.jsx';
import WorldBar from './components/WorldBar.jsx';
import { DEFAULT_LANG, t } from './i18n.js';
import { ensureIdentity, getIdentity } from './identity.js';
import { buildWorldSocketUrl } from './worldSocket.js';

/**
 * worldsim web client.
 * Start screen (lobby) -> create or open a world -> live WS stream.
 * ?world=N deep-links straight into a world (shareable room link).
 */
export default function App() {
    const [worlds, setWorlds] = useState([]);
    const [state, setState] = useState(null);   // full snapshot
    const [tick, setTick] = useState(null);      // live WS payload
    const [meta, setMeta] = useState(null);      // /api/meta (govs, races)
    const [paused, setPaused] = useState(true);  // start paused!
    const [speed, setSpeed] = useState(1);
    const [busy, setBusy] = useState(false);
    const [selected, setSelected] = useState(null);
    const [selectedStats, setSelectedStats] = useState(null);  // survives ticks
    const [mapMode, setMapMode] = useState('biome');
    const [worldId, setWorldId] = useState(null);
    const [worldMode, setWorldMode] = useState('single');
    const [claims, setClaims] = useState([]);
    const [standings, setStandings] = useState([]);
    const [toasts, setToasts] = useState([]);
    const [followId, setFollowId] = useState(null);  // kingdom id the camera tracks
    const [warFocus, setWarFocus] = useState(null);
    const [history, setHistory] = useState([]); // snapshots per year for timeline scrub
    const [scrubIndex, setScrubIndex] = useState(null); // null = live
    const [mapFixed, setMapFixed] = useState(true); // 🔒 fijo por defecto a pedido
    const worldPopRef = useRef([]);  // [{month, pop}] world-population sparkline
    const [lang, setLang] = useState(() => localStorage.getItem('worldsim_lang') || DEFAULT_LANG);
    const [user, setUser] = useState(null);  // {username, user_id} when logged in
    const [showLogin, setShowLogin] = useState(false);
    const [showTutorial, setShowTutorial] = useState(
        () => !localStorage.getItem('worldsim_tutorial_done'));
    const [createError, setCreateError] = useState(null);
    const [wsStatus, setWsStatus] = useState('disconnected'); // connected|disconnected|reconnecting
    const [wsRetryAvailable, setWsRetryAvailable] = useState(false);
    const wsRef = useRef(null);
    const openRequestRef = useRef(0);
    const reconnectTimerRef = useRef(null);
    const galleryRequestRef = useRef(0);
    const mapCanvasRef = useRef(null);
    // Galería pública: estado de paginación, búsqueda, filtro y carga
    const [galleryMode, setGalleryMode] = useState('public'); // 'public' | 'mine'
    const [galleryCursor, setGalleryCursor] = useState(null);
    const [gallerySearch, setGallerySearch] = useState('');
    const [galleryModeFilter, setGalleryModeFilter] = useState(null);
    const [galleryLoading, setGalleryLoading] = useState(false);
    const [galleryError, setGalleryError] = useState(null);
    const [worldOpenError, setWorldOpenError] = useState(null);
    const [failedWorldId, setFailedWorldId] = useState(null);
    const [hasNextPage, setHasNextPage] = useState(false);
    const addToast = React.useCallback((text) => {
        setToasts(t => [...t.slice(-3), { id: Date.now() + Math.random(), text }]);
    }, []);

    // toasts fade after 6 seconds
    useEffect(() => {
        if (!toasts.length) return;
        const t = setTimeout(() => setToasts(ts => ts.slice(1)), 6000);
        return () => clearTimeout(t);
    }, [toasts]);

    // live rich stats for the selected kingdom (private per-socket channel)
    const stats = selectedStats;
    const govDesc = stats
        ? meta?.governments?.find(g => g.name === stats.government)?.description
        : null;

    const setLangAndSave = (l) => {
        setLang(l);
        localStorage.setItem('worldsim_lang', l);
    };

    const authHeaders = () => {
        const tok = localStorage.getItem('worldsim_token');
        return tok ? { 'Authorization': `Bearer ${tok}` } : {};
    };

    const expireSession = () => {
        localStorage.removeItem('worldsim_token');
        setUser(null);
        setShowLogin(true);
    };

    const refreshList = (overrides = {}) => {
        const requestId = ++galleryRequestRef.current;
        const mode = overrides.mode ?? galleryMode;
        const search = overrides.search ?? gallerySearch;
        const modeFilter = overrides.modeFilter ?? galleryModeFilter;
        const cursor = overrides.cursor ?? null;

        setGalleryLoading(true);
        setGalleryError(null);
        const q = new URLSearchParams();
        if (mode === 'mine') {
            if (!user) {
                setGalleryLoading(false);
                setWorlds([]);
                setGalleryCursor(null);
                setHasNextPage(false);
                return;
            }
            q.set('mine', '1');
        }
        q.set('limit', '20');
        if (search) q.set('search', search);
        if (modeFilter) q.set('mode', modeFilter);
        if (cursor) q.set('cursor', cursor);
        fetch('/api/worlds?' + q.toString(), { headers: authHeaders() })
            .then(r => {
                if (!r.ok) {
                    const error = new Error('Failed to load worlds');
                    error.status = r.status;
                    throw error;
                }
                return r.json();
            })
            .then(page => {
                if (requestId !== galleryRequestRef.current || !page) return;
                setWorlds(Array.isArray(page.worlds) ? page.worlds : []);
                setGalleryCursor(page.next_cursor ?? null);
                setHasNextPage(Boolean(page.next_cursor));
            })
            .catch(e => {
                if (requestId !== galleryRequestRef.current) return;
                if (e.status === 401) {
                    setWorlds([]);
                    setGalleryCursor(null);
                    setHasNextPage(false);
                    expireSession();
                    return;
                }
                setGalleryError(t(lang, 'errorLoadingWorlds'));
                setWorlds([]);
                setGalleryCursor(null);
                setHasNextPage(false);
            })
            .finally(() => {
                if (requestId === galleryRequestRef.current) setGalleryLoading(false);
            });
    };

    const loadNextPage = () => {
        if (!hasNextPage || !galleryCursor || galleryLoading) return;
        const requestId = ++galleryRequestRef.current;
        const cursor = galleryCursor;
        setGalleryLoading(true);
        const q = new URLSearchParams();
        if (galleryMode === 'mine') q.set('mine', '1');
        q.set('limit', '20');
        if (gallerySearch) q.set('search', gallerySearch);
        if (galleryModeFilter) q.set('mode', galleryModeFilter);
        q.set('cursor', cursor);
        fetch('/api/worlds?' + q.toString(), { headers: authHeaders() })
            .then(r => {
                if (!r.ok) {
                    const error = new Error('Failed to load more worlds');
                    error.status = r.status;
                    throw error;
                }
                return r.json();
            })
            .then(page => {
                if (requestId !== galleryRequestRef.current || !page) return;
                setWorlds(prev => [...prev, ...(Array.isArray(page.worlds) ? page.worlds : [])]);
                setGalleryCursor(page.next_cursor ?? null);
                setHasNextPage(Boolean(page.next_cursor));
            })
            .catch(e => {
                if (requestId !== galleryRequestRef.current) return;
                if (e.status === 401) {
                    setWorlds([]);
                    setGalleryCursor(null);
                    setHasNextPage(false);
                    expireSession();
                    return;
                }
                setGalleryError(t(lang, 'errorLoadingWorlds'));
            })
            .finally(() => {
                if (requestId === galleryRequestRef.current) setGalleryLoading(false);
            });
    };

    const resetPagination = () => {
        setGalleryCursor(null);
        setHasNextPage(false);
        refreshList({ cursor: null });
    };
    useEffect(() => {
        refreshList();
        fetch('/api/meta').then(r => r.json()).then(setMeta);
        ensureIdentity();
        // restore login session if a token is stored
        const tok = localStorage.getItem('worldsim_token');
        if (tok) {
            fetch('/api/auth/me', { headers: { 'Authorization': `Bearer ${tok}` } })
                .then(r => r.ok ? r.json() : null)
                .then(me => {
                    if (me) setUser({ username: me.username, user_id: me.user_id });
                    else localStorage.removeItem('worldsim_token');
                })
                .catch(() => {});
        }
        // deep link: ?world=N opens that world straight away — no auto-open otherwise (lobby first)
        const q = new URLSearchParams(location.search).get('world');
        if (q) openStream(parseInt(q, 10));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => () => {
        openRequestRef.current += 1;
        if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
        const activeSocket = wsRef.current;
        wsRef.current = null;
        if (activeSocket) activeSocket.close();
    }, []);

    // league claims polling (crowns on the map + dynasty tab need it)
    useEffect(() => {
        if (!worldId) return;
        const load = () => {
            fetch(`/api/worlds/${worldId}/claims`, { headers: authHeaders() }).then(r => r.json()).then(setClaims).catch(() => {});
            fetch(`/api/worlds/${worldId}/standings`, { headers: authHeaders() }).then(r => r.json()).then(setStandings).catch(() => {});
        };
        load();
        const iv = setInterval(load, 4000);
        return () => clearInterval(iv);
    }, [worldId]);

    const openStream = (id, modeHint) => {
        const requestId = ++openRequestRef.current;
        if (reconnectTimerRef.current) {
            clearTimeout(reconnectTimerRef.current);
            reconnectTimerRef.current = null;
        }
        const previousSocket = wsRef.current;
        wsRef.current = null;
        if (previousSocket) previousSocket.close();

        worldPopRef.current = [];
        setWsStatus('reconnecting');
        setWsRetryAvailable(false);
        setWorldOpenError(null);
        setFailedWorldId(null);
        setGalleryError(null);
        setState(null);
        setTick(null);
        setHistory([]);
        setScrubIndex(null);

        const loadWorld = async () => {
            const [worldResponse, listResponse] = await Promise.all([
                fetch(`/api/worlds/${id}`, { headers: authHeaders() }),
                fetch('/api/worlds', { headers: authHeaders() }).catch(() => null),
            ]);
            if (!worldResponse.ok) {
                const detail = await worldResponse.json().catch(() => ({}));
                const error = new Error(typeof detail.detail === 'string'
                    ? detail.detail
                    : `Unable to open world (HTTP ${worldResponse.status})`);
                error.status = worldResponse.status;
                throw error;
            }
            const snapshot = await worldResponse.json();
            let page = null;
            if (listResponse?.ok) page = await listResponse.json().catch(() => null);
            if (requestId !== openRequestRef.current) return;

            if (Array.isArray(page?.worlds)) setWorlds(page.worlds);
            const entry = page?.worlds?.find(w => w.id === id);
            setWorldMode(modeHint || entry?.mode || 'single');
            setWorldOpenError(null);
            setFailedWorldId(null);
            setState(snapshot);
            setTick(null);
            setWorldId(id);
            setPaused(true);
            setSpeed(1);
            setSelected(null);
            setSelectedStats(null);
            setClaims([]);
            setStandings([]);
            window.history.replaceState(null, '', `?world=${id}`);

            let reconnectAttempts = 0;
            const connect = () => {
                if (requestId !== openRequestRef.current) return;
                const wsTok = localStorage.getItem('worldsim_token');
                const ws = new WebSocket(buildWorldSocketUrl(location, id, wsTok));
                wsRef.current = ws;

                ws.onopen = () => {
                    if (requestId !== openRequestRef.current || wsRef.current !== ws) {
                        ws.close();
                        return;
                    }
                    reconnectAttempts = 0;
                    setWsRetryAvailable(false);
                    setWsStatus('connected');
                    ws.send(JSON.stringify({ speed: 1, pause: true }));
                };
                ws.onmessage = (m) => {
                    if (requestId !== openRequestRef.current || wsRef.current !== ws) return;
                    let data;
                    try {
                        data = JSON.parse(m.data);
                    } catch {
                        addToast(`⚠ ${t(lang, 'invalidWorldUpdate')}`);
                        return;
                    }
                    if (data.type === 'system') {
                        addToast(data.text);
                    } else if (data.type === 'stats') {
                        setSelectedStats(data.stats);
                    } else if (data.type === 'tick') {
                        setTick(data);
                        const total = (data.kingdoms ?? []).reduce(
                            (a, k) => a + (k.population || 0), 0);
                        const hist = worldPopRef.current;
                        const last = hist[hist.length - 1];
                        if (!last || last.month !== data.month) {
                            hist.push({ month: data.month, pop: Math.round(total) });
                            if (hist.length > 500) hist.splice(0, hist.length - 500);
                        }
                        if (data.month % 12 === 0) {
                            setHistory(h => {
                                if (h.length && h[h.length - 1].month === data.month) return h;
                                const next = [...h, data];
                                return next.length > 200 ? next.slice(-200) : next;
                            });
                        }
                    }
                };
                ws.onclose = (event) => {
                    if (requestId !== openRequestRef.current || wsRef.current !== ws) return;
                    wsRef.current = null;
                    setWsStatus('disconnected');
                    if (event.code === 4401) {
                        setWsRetryAvailable(false);
                        expireSession();
                        return;
                    }
                    if (reconnectAttempts < 5) {
                        reconnectAttempts += 1;
                        setWsStatus('reconnecting');
                        reconnectTimerRef.current = setTimeout(() => {
                            reconnectTimerRef.current = null;
                            connect();
                        }, 1000 * Math.pow(2, reconnectAttempts - 1));
                    } else {
                        setWsRetryAvailable(true);
                    }
                };
                ws.onerror = () => {
                    if (requestId === openRequestRef.current && wsRef.current === ws) {
                        setWsStatus('disconnected');
                        // Some browser/network failures emit error without a
                        // timely close event. Close explicitly so onclose can
                        // drive the bounded reconnect sequence.
                        ws.close();
                    }
                };
            };
            connect();
        };

        loadWorld().catch(err => {
            if (requestId !== openRequestRef.current) return;
            setWorldId(null);
            setState(null);
            setTick(null);
            setFailedWorldId(id);
            if (err.status === 401) expireSession();
            setWorldOpenError(t(lang, 'errorOpeningWorld'));
            window.history.replaceState(null, '', location.pathname);
        });
    };

    // keep the server informed about speed/pause/selection changes
    useEffect(() => {
        if (wsRef.current && wsRef.current.readyState === 1) {
            wsRef.current.send(JSON.stringify({
                speed,
                pause: paused,
                selected: selected?.id ?? null,
            }));
        }
    }, [speed, paused, selected]);

    const createWorld = (params) => {
        setBusy(true);
        setCreateError(null);
        fetch('/api/worlds', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...authHeaders() },
            body: JSON.stringify(params),
        })
            .then(async r => {
                const d = await r.json().catch(() => ({}));
                if (!r.ok) {
                    const error = new Error(d.detail || `HTTP ${r.status}`);
                    error.status = r.status;
                    throw error;
                }
                return d;
            })
            .then(d => {
                setBusy(false);
                setState(d.state);
                setWorldId(d.id);
                setWorldMode(params.mode || 'single');
                openStream(d.id, params.mode);
                refreshList();
            })
            .catch(err => {
                setBusy(false);
                if (err.status === 401) {
                    expireSession();
                    return;
                }
                setCreateError(t(lang, 'errorCreatingWorld'));
                addToast(`⚠ ${t(lang, 'errorCreatingWorld')}`);
            });
    };

    const doLogin = async (username, password, register) => {
        const ep = register ? '/api/auth/register' : '/api/auth/login';
        const r = await fetch(ep, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) return d.detail || 'error';
        localStorage.setItem('worldsim_token', d.token);
        setUser({ username: d.username, user_id: d.user_id });
        refreshList();
        return null;
    };

    const doLogout = async () => {
        const tok = localStorage.getItem('worldsim_token');
        if (tok) {
            await fetch('/api/auth/logout', {
                method: 'POST',
                headers: { 'Authorization': `Bearer ${tok}` },
            }).catch(() => {});
            localStorage.removeItem('worldsim_token');
        }
        setUser(null);
        refreshList();
    };

    const exportPng = () => {
        const canvas = mapCanvasRef.current;
        if (!canvas) return;
        const a = document.createElement('a');
        a.href = canvas.toDataURL('image/png');
        a.download = `worldsim-${worldId}-y${Math.floor((tick?.month ?? 0) / 12)}.png`;
        a.click();
    };

    const dismissTutorial = () => {
        localStorage.setItem('worldsim_tutorial_done', '1');
        setShowTutorial(false);
    };

    // champion of a finished league season (for the banner)
    const openWorld = worlds.find(w => w.id === worldId);
    const champion = openWorld?.season_over && standings.length ? standings[0] : null;
    const championKingdom = champion && tick
        ? tick.kingdoms?.find(k => k.id === champion.kingdom_id)?.name ?? ''
        : '';

    const backToMenu = () => {
        openRequestRef.current += 1;
        if (reconnectTimerRef.current) {
            clearTimeout(reconnectTimerRef.current);
            reconnectTimerRef.current = null;
        }
        const activeSocket = wsRef.current;
        wsRef.current = null;
        if (activeSocket) activeSocket.close();
        worldPopRef.current = [];
        setWsStatus('disconnected');
        setState(null);
        setTick(null);
        setWorldId(null);
        setSelected(null);
        setSelectedStats(null);
        setClaims([]);
        setStandings([]);
        window.history.replaceState(null, '', location.pathname);
        refreshList({ cursor: null });
    };

    const copyInvite = () => {
        const url = `${location.origin}${location.pathname}?world=${worldId}`;
        navigator.clipboard?.writeText(url).catch(() => {});
        addToast(`🔗 ${t(lang, 'inviteCopied').replace('{url}', url)}`);
    };

    const doClaim = async (kingdomId) => {
        const { token } = getIdentity();
        let userName = getIdentity().name;
        if (!userName) {
            // no prompt(): auto-generate an oracle name, editable later in room tab
            userName = 'Oracle-' + Math.floor(Math.random() * 9000 + 1000);
            const { setIdentityName } = await import('./identity.js');
            setIdentityName(userName);
            addToast(t(lang, 'claimingAs').replace('{name}', userName));
        }
        const tok = token || await ensureIdentity();
        const r = await fetch(`/api/worlds/${worldId}/claims`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...authHeaders() },
            body: JSON.stringify({
                kingdom_id: kingdomId,
                user_token: tok,
                user_name: userName,
            }),
        });
        if (r.ok) {
            fetch(`/api/worlds/${worldId}/claims`, { headers: authHeaders() }).then(r => r.json()).then(setClaims).catch(() => {});
        } else {
            const err = await r.json().catch(() => ({}));
            addToast(`⚠ ${t(lang, 'claimFailed').replace('{detail}', err.detail || r.status)}`);
        }
    };

    // lobby: no world open yet
    if (!worldId) {
        return (
            <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
                <header style={header}>
                    <strong style={{ color: '#58a6ff' }}>worldsim</strong>
                    <span style={{ color: '#8b949e', fontSize: 12 }}>
                        {t(lang, 'appSubtitle')}
                    </span>
                    <span style={{ flex: 1 }} />
                    <LangToggle lang={lang} onChange={setLangAndSave} />
                    <AuthButton user={user} onLogin={() => setShowLogin(true)} onLogout={doLogout} t={(k) => t(lang, k)} />
                </header>
                <StartScreen
                    worlds={worlds}
                    meta={meta}
                    busy={busy}
                    onCreate={(params) => {
                        if (!user) {
                            setShowLogin(true);
                            return;
                        }
                        createWorld(params);
                    }}
                    onOpen={openStream}
                    lang={lang}
                    user={user}
                    galleryMode={galleryMode}
                    gallerySearch={gallerySearch}
                    galleryModeFilter={galleryModeFilter}
                    galleryLoading={galleryLoading}
                    galleryError={galleryError}
                    worldOpenError={worldOpenError}
                    onRetryOpen={() => { if (failedWorldId !== null) openStream(failedWorldId); }}
                    hasNextPage={hasNextPage}
                    onToggleMine={() => {
                        if (!user) {
                            setShowLogin(true);
                            return;
                        }
                        const next = galleryMode === 'public' ? 'mine' : 'public';
                        setGalleryMode(next);
                        setGalleryCursor(null);
                        setHasNextPage(false);
                        setGalleryError(null);
                        refreshList({ mode: next, cursor: null });
                    }}
                    onSearchChange={(v) => {
                        setGallerySearch(v);
                        setGalleryCursor(null);
                        setHasNextPage(false);
                        refreshList({ search: v, cursor: null });
                    }}
                    onModeFilterChange={(v) => {
                        setGalleryModeFilter(v);
                        setGalleryCursor(null);
                        setHasNextPage(false);
                        refreshList({ modeFilter: v, cursor: null });
                    }}
                    onLoadMore={loadNextPage}
                    onRetry={() => (galleryCursor && worlds.length > 0 ? loadNextPage() : resetPagination())}
                    createError={createError}
                />
                {showLogin && (
                    <AuthModal
                        onClose={() => setShowLogin(false)}
                        onAuth={(u) => { setUser(u); setShowLogin(false); refreshList(); }}
                        t={(k) => t(lang, k)}
                    />
                )}
            </div>
        );
    }

    const displayTick = scrubIndex !== null ? (history[scrubIndex] || tick) : tick;

    return (
        <div className="world-app-shell" style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
            <style>{`
                @media (max-width: 700px) {
                    .world-app-shell { height: auto !important; min-height: 100vh; overflow-x: hidden; }
                    .world-app-header { flex-wrap: wrap; min-height: 40px; }
                    .world-app-layout { flex-direction: column !important; flex: initial !important; }
                    .world-app-main { height: 55vh; min-height: 280px; flex: none !important; }
                    .world-app-sidebar { width: 100%; min-width: 0; max-height: 42vh; overflow-y: auto; flex: 0 0 auto !important; border-left: 0 !important; border-top: 1px solid #21262d; box-sizing: border-box; }
                    .world-app-sidebar > aside { width: 100% !important; min-width: 0 !important; max-height: none; box-sizing: border-box; }
                    .world-app-timeline { flex-wrap: wrap; }
                }
            `}</style>
            <header className="world-app-header" style={{ ...header, padding: '4px 10px', gap: 8 }}>
                <strong style={{ color: '#58a6ff', fontSize: 15 }}>worldsim</strong>
                <button style={{ ...btn, fontSize: 11, padding: '2px 8px' }} onClick={backToMenu}>{`‹ ${t(lang, 'backToWorlds')}`}</button>
                {worldMode === 'league' && (
                    <button style={{ ...btn, fontSize: 11, padding: '2px 8px' }} onClick={copyInvite}
                            title={t(lang, 'copyInvite')}>{t(lang, 'invite')}</button>
                )}
                <span style={{ color: '#8b949e', fontSize: 11, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {worldMode === 'league' ? t(lang, 'leagueShort') : '👁'} · {t(lang, mapFixed ? 'mapFixed' : 'mapFree')} · {t(lang, 'mapControlsHint')}
                </span>
                <span style={{ flex: 1 }} />
                <span title={t(lang, wsStatus === 'connected' ? 'wsConnected' : wsStatus === 'reconnecting' ? 'wsReconnecting' : 'wsDisconnected')} style={{
                    width: 8, height: 8, borderRadius: '50%', display: 'inline-block',
                    background: wsStatus === 'connected' ? '#3fb950' : wsStatus === 'reconnecting' ? '#d29922' : '#f85149',
                    flexShrink: 0,
                }} />
                <span role="status" aria-live="polite" style={{ color: '#8b949e', fontSize: 10, whiteSpace: 'nowrap' }}>
                    {t(lang, wsStatus === 'connected' ? 'wsConnected' : wsStatus === 'reconnecting' ? 'wsReconnecting' : 'wsDisconnected')}
                </span>
                {wsRetryAvailable && (
                    <button style={{ ...btn, fontSize: 10, padding: '2px 6px' }}
                        onClick={() => openStream(worldId, worldMode)}>
                        {t(lang, 'wsRetry')}
                    </button>
                )}
                <button style={{ ...btn, fontSize: 11, padding: '2px 8px' }} onClick={exportPng} title={t(lang, 'exportPng')}>📷</button>
                <LangToggle lang={lang} onChange={setLangAndSave} />
                <AuthButton user={user} onLogin={() => setShowLogin(true)} onLogout={doLogout} t={(k) => t(lang, k)} />
            </header>
            {champion && (
                <div style={championBanner}>
                    🏆 {champion.user} {t(lang, 'championBanner')} {champion.points} {t(lang, 'points')}{championKingdom ? ` — ${championKingdom}` : ''}
                </div>
            )}
            {showTutorial && (
                <TutorialOverlay
                    onClose={dismissTutorial}
                    lang={lang}
                />
            )}
            <div className="world-app-layout" data-testid="world-layout" style={{ display: 'flex', flex: 1, minHeight: 0 }}>
                {/* left column: map (big) + chronicle below */}
                <div className="world-app-main" data-testid="world-main" style={{ flex: 1, display: 'flex', flexDirection: 'column', minHeight: 0, minWidth: 0 }}>
                    <div style={{ flex: 1, minHeight: 0, position: 'relative', display: 'flex' }}>
                        <WorldMap
                            state={state}
                            tick={displayTick || tick}
                            mapMode={mapMode}
                            onMapMode={setMapMode}
                            onSiteClick={(k) => { setSelected(k); setSelectedStats(null); }}
                            onBackgroundClick={() => { setSelected(null); setSelectedStats(null); }}
                            stats={stats}
                            govDesc={govDesc}
                            onClearSelection={() => { setSelected(null); setSelectedStats(null); }}
                            claims={claims}
                            worldMode={worldMode}
                            onClaim={doClaim}
                            lang={lang}
                            canvasRef={mapCanvasRef}
                            followId={followId}
                            onFollowClear={() => setFollowId(null)}
                            warFocus={warFocus}
                            fixed={mapFixed}
                            onToggleFixed={() => setMapFixed(v => !v)}
                        />
                        {/* system toasts */}
                        <div style={{ position: 'absolute', top: 40, right: 12, zIndex: 20, display: 'flex', flexDirection: 'column', gap: 4, maxWidth: 340 }}>
                            {toasts.map(toast => (
                                <div key={toast.id} onClick={() => setToasts(ts => ts.filter(x => x.id !== toast.id))} style={{
                                    background: 'rgba(22,27,34,0.95)',
                                    border: '1px solid #f0c674',
                                    borderRadius: 6,
                                    padding: '6px 10px',
                                    fontSize: 12,
                                    color: '#f0c674',
                                    whiteSpace: 'pre-wrap',
                                    cursor: 'pointer',
                                }} title={t(lang, 'dismissNotification')}>{toast.text}</div>
                            ))}
                        </div>
                    </div>
                    <ChroniclePanel events={(displayTick || tick)?.events} lang={lang} tick={displayTick || tick} />
                </div>
                <div className="world-app-sidebar" data-testid="world-sidebar" style={{ display: 'flex', minWidth: 0 }}><Sidebar
                    tick={displayTick || tick}
                    meta={meta}
                    paused={paused}
                    speed={speed}
                    onPause={() => setPaused(p => !p)}
                    onSpeed={s => setSpeed(s)}
                    selected={selected}
                    onSelect={setSelected}
                    worldId={worldId}
                    worldMode={worldMode}
                    claims={claims}
                    standings={standings}
                    onClaim={doClaim}
                    lang={lang}
                    followId={followId}
                    onFollow={setFollowId}
                    onWarClick={setWarFocus}
                /></div>
            </div>
            <div className="world-app-timeline"><Timeline history={history} currentMonth={tick?.month ?? 0} scrubIndex={scrubIndex} onScrub={setScrubIndex} lang={lang} /></div>
            <WorldBar tick={displayTick || tick} lang={lang} historyRef={worldPopRef} />
            {showLogin && (
                <AuthModal
                    onClose={() => setShowLogin(false)}
                    onAuth={(u) => { setUser(u); setShowLogin(false); refreshList(); }}
                    t={(k) => t(lang, k)}
                />
            )}
        </div>
    );
}

const header = {
    display: 'flex',
    alignItems: 'center',
    gap: 10,
    padding: '6px 12px',
    background: '#161b22',
    borderBottom: '1px solid #21262d',
};

const btn = {
    background: '#21262d',
    border: '1px solid #30363d',
    color: '#c9d1d9',
    borderRadius: 4,
    padding: '3px 10px',
    cursor: 'pointer',
    fontSize: 13,
};

function LangToggle({ lang, onChange }) {
    return (
        <button
            style={{ ...btn, fontSize: 12 }}
            onClick={() => onChange(lang === 'es' ? 'en' : 'es')}
            title="idioma / language"
        >
            {lang === 'es' ? 'ES ✓' : 'EN ✓'}
        </button>
    );
}

function AuthButton({ user, onLogin, onLogout, t }) {
    if (user) {
        return (
            <span style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 12 }}>
                <span style={{ color: '#d2a8ff' }}>🧙 {user.username}</span>
                <button style={{ ...btn, fontSize: 11 }} onClick={onLogout}>{t('logout')}</button>
            </span>
        );
    }
    return (
        <button style={{ ...btn, fontSize: 12 }} onClick={onLogin}>🧙 {t('login')}</button>
    );
}

function AuthModal({ onClose, onAuth, t }) {
    const [mode, setMode] = React.useState('login');
    const [username, setUsername] = React.useState('');
    const [password, setPassword] = React.useState('');
    const [error, setError] = React.useState(null);
    const [busy, setBusy] = React.useState(false);

    const submit = async (e) => {
        e.preventDefault();
        setBusy(true);
        setError(null);
        try {
            const ep = mode === 'register' ? '/api/auth/register' : '/api/auth/login';
            const r = await fetch(ep, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username: username.trim(), password }),
            });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) {
                const authErrors = {
                    'username must be 3-24 characters': 'authUsernameLength',
                    'password must be at least 4 characters': 'authPasswordLength',
                    'username is taken': 'authUsernameTaken',
                    'invalid username or password': 'authInvalidCredentials',
                };
                setError(typeof d.detail === 'string' && authErrors[d.detail]
                    ? t(authErrors[d.detail])
                    : t('authGenericError'));
            } else {
                localStorage.setItem('worldsim_token', d.token);
                onAuth({ username: d.username, user_id: d.user_id });
                onClose();
            }
        } catch {
            setError(t('authNetworkError'));
        } finally {
            setBusy(false);
        }
    };

    return (
        <div style={modalBg} onClick={onClose}>
            <form style={modalBox} onClick={e => e.stopPropagation()} onSubmit={submit}>
                <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
                    {['login', 'register'].map(m => (
                        <button key={m} type="button"
                            style={{ ...btn, background: mode === m ? '#2f81f7' : btn.background }}
                            onClick={() => setMode(m)}>
                            {m === 'login' ? t('login') : t('register')}
                        </button>
                    ))}
                    <span style={{ flex: 1 }} />
                    <button type="button" style={btn} onClick={onClose}>✕</button>
                </div>
                <input style={modalInput} placeholder={t('username')} value={username}
                    maxLength={24} onChange={e => setUsername(e.target.value)} />
                <input style={modalInput} type="password" placeholder={t('password')}
                    value={password} onChange={e => setPassword(e.target.value)} />
                {error && <div style={{ color: '#f85149', fontSize: 12 }}>{error}</div>}
                <button style={{ ...btn, marginTop: 8 }} disabled={busy}>
                    {mode === 'login' ? t('login') : t('register')}
                </button>
            </form>
        </div>
    );
}

function TutorialOverlay({ onClose, lang }) {
    const steps = lang === 'es' ? [
        '① Crea un mundo o abre uno guardado. Los mundos nuevos empiezan pausados.',
        '② Usa ▶, pausa y las velocidades para controlar el paso del tiempo. La simulación decide por sí sola.',
        '③ Cambia las capas del mapa para distinguir biomas, fronteras, política y batallas. Pulsa F para encuadrar el mapa.',
        '④ Selecciona un reino o asentamiento para consultar población, territorio, tecnología, gobierno e historia. La crónica y la línea temporal permiten seguir los acontecimientos.',
        '⑤ En la Liga de Dinastías, reclama un reino desde su panel y consulta tu posición en la clasificación. Reclamarlo representa tu participación; no significa gobernarlo directamente.',
    ] : [
        '① Create a world or open a saved one. New worlds start paused.',
        '② Use ▶, pause and the speed controls to manage time. The simulation makes its own decisions.',
        '③ Switch map layers to distinguish biomes, borders, politics and battles. Press F to fit the map.',
        '④ Select a realm or settlement to inspect population, territory, technology, government and history. Use the chronicle and timeline to follow events.',
        '⑤ In League, claim a realm from its panel and follow your position in the standings. A claim records your participation; it does not let you govern the realm directly.',
    ];
    const title = lang === 'es' ? 'Cómo jugar' : 'How to play';
    return (
        <div style={modalBg} onClick={onClose}>
            <div
                style={{ ...modalBox, width: 'min(440px, calc(100vw - 32px))' }}
                role="dialog"
                aria-modal="true"
                aria-labelledby="tutorial-title"
                onClick={e => e.stopPropagation()}
            >
                <div id="tutorial-title" style={{ fontSize: 14, marginBottom: 8, color: '#58a6ff' }}>
                    {title}
                </div>
                {steps.map((s, i) => (
                    <div key={i} style={{ fontSize: 12, lineHeight: 1.5, marginBottom: 6 }}>{s}</div>
                ))}
                <button style={{ ...btn, marginTop: 6 }} onClick={onClose}>
                    {lang === 'es' ? 'Entendido' : 'Got it'}
                </button>
            </div>
        </div>
    );
}

const modalBg = {
    position: 'fixed', inset: 0, zIndex: 100,
    background: 'rgba(0,0,0,0.6)',
    display: 'flex', alignItems: 'center', justifyContent: 'center',
};

const modalBox = {
    background: '#161b22',
    border: '1px solid #30363d',
    borderRadius: 8,
    padding: 16,
    width: 300,
    display: 'flex',
    flexDirection: 'column',
    gap: 8,
};

const modalInput = {
    background: '#0d1117',
    border: '1px solid #30363d',
    color: '#e6edf3',
    borderRadius: 4,
    padding: '6px 8px',
    fontSize: 13,
    outline: 'none',
};

const championBanner = {
    background: 'linear-gradient(90deg, #3d2b00, #1c1600)',
    borderBottom: '1px solid #f0c674',
    color: '#f0c674',
    fontSize: 13,
    padding: '6px 12px',
    textAlign: 'center',
};
