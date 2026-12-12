import React from 'react';

import { t } from '../i18n.js';

export default function Timeline({ history, currentMonth, scrubIndex, onScrub, lang = 'es' }) {
    if (!history.length) return null;
    const maxIdx = history.length - 1;
    const isLive = scrubIndex === null;
    const idx = isLive ? maxIdx : scrubIndex;
    const tick = history[idx];
    return (
        <div style={wrap}>
            <input type="range" min={0} max={maxIdx} value={idx}
                onChange={e => onScrub(parseInt(e.target.value,10))}
                style={{ flex: 1 }} />
            <span style={{ fontSize: 11, color: '#8b949e', minWidth: 80, textAlign: 'right' }}>
                {tick ? `${t(lang, 'year')} ${Math.floor(tick.month/12)}` : ''} {isLive ? `• ${t(lang, 'live')}` : `◀ ${t(lang, 'replay')}`}
            </span>
            <button onClick={() => onScrub(null)} style={btn} disabled={isLive}>{t(lang, 'live')}</button>
            <div style={{ display: 'flex', gap: 2, marginLeft: 8 }}>
                {(() => {
                    const n = history.length;
                    const dots = 24;
                    const step = Math.max(1, Math.floor(n / dots));
                    const sampled = history.filter((_,i)=> i % step === 0).slice(-dots);
                    return sampled.map((h,i)=> (
                        <div key={i} title={`${t(lang, 'year')} ${Math.floor(h.month/12)} — ${h.kingdoms.length} ${t(lang, 'kingdoms').toLowerCase()}`}
                            style={{ width: 8, height: 18, background: `hsl(${120 + h.kingdoms.length*8},60%,40%)`, borderRadius: 2, opacity: 0.85, border: i===sampled.length-1 ? '1px solid #58a6ff' : 'none' }} />
                    ));
                })()}
            </div>
        </div>
    );
}
const wrap = { display: 'flex', alignItems: 'center', gap: 8, padding: '4px 12px', background: '#0d1117', borderTop: '1px solid #21262d' };
const btn = { background: '#21262d', border: '1px solid #30363d', color: '#c9d1d9', borderRadius: 4, padding: '2px 8px', cursor: 'pointer', fontSize: 11 };
