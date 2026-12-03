// ── F46 Phase 2 — Manoeuvre live data (Refresh from Zerodha) ────────────────
// GET /api/v1/experience/fno/manoeuvre/live-all?months=12,1,2  (JWT, read-only)
// One Kite read for every Manoeuvre tile: { fetched_at, views: [ManoeuvreLiveResponse…] }.
// Each view: available, reason, message, underlying, exp, legs[] (schemas/fno_manoeuvre_live.py).
// Data only — no rendering. manoeuvre.js shows the legs in the existing tiles, group cards
// and pool. Never imports manoeuvre.js. Relative API path only.
import { api } from './api.js';

function _isNum(v) { return typeof v === 'number' && isFinite(v); }

export async function fetchManoeuvreLiveAll(monthIdxs) {
  const months = (monthIdxs || []).filter(m => m >= 1 && m <= 12).join(',');
  return api('/api/v1/experience/fno/manoeuvre/live-all?months=' + encodeURIComponent(months));
}

// Live legs → rows shaped like /api/v1/portfolio/positions rows (+ live extras).
export function liveLegsToRows(view) {
  const legs = (view && Array.isArray(view.legs)) ? view.legs : [];
  return legs.map(l => ({
    ...l,
    avg: _isNum(l.avg) ? l.avg : 0,     // Kite always sends average_price; guard for the renderers
    pnl: _isNum(l.pnl) ? l.pnl : null,  // C2: Kite sent no P&L; manoeuvre.js shows '—', never 0
    live: true,
    strike_val: l.strike,
  }));
}
