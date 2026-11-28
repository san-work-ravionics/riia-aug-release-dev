// ── F46 Phase 2 — Manoeuvre live view (Refresh from Zerodha) ────────────────
// Reads GET /api/v1/experience/fno/manoeuvre/live?underlying=&expiry_month=  (JWT, read-only)
// Response: available, reason, message, underlying, exp, expiry_date, dte, spot, spot_source,
//           spot_message, fetched_at, legs[], totals{pnl_now, pnl_at_expiry, booked_today,
//           open_legs, closed_legs}, notes[]   (schemas/fno_manoeuvre_live.py)
// Owns only the live strip (#man-live-strip) and the per-group breakdown (#man-live-groups).
// Never imports manoeuvre.js: manoeuvre.js owns groups/assignments and passes ready rows in.
// Every server string is escaped before it reaches innerHTML. Relative API path only.
import { api } from './api.js';
import { t } from '../shared/i18n.js';
import { fmtPnl, pnlClass } from './utils.js';

const LOGIN_REASONS = {
  not_configured: 'man.live_reason_not_configured',
  not_logged_in: 'man.live_reason_not_logged_in',
  token_expired: 'man.live_reason_token_expired',
};
const OTHER_REASONS = {
  no_contract: 'man.live_reason_no_contract',
  unsupported_underlying: 'man.live_reason_unsupported',
};
const SPOT_TAGS = { index: 'man.live_spot_index', future_proxy: 'man.live_spot_future_proxy' };

function _esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function _isNum(v) { return typeof v === 'number' && isFinite(v); }

function _pnl(v) {
  return _isNum(v) ? `<span class="${pnlClass(v)}">${_esc(fmtPnl(v))}</span>` : '—';
}

function _num(v) {
  return _isNum(v) ? _esc(v.toLocaleString('en-IN', { maximumFractionDigits: 2 })) : '—';
}

function _time(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return _esc(isNaN(d.getTime()) ? iso : d.toLocaleTimeString());
}

function _item(labelKey, valueHtml) {
  return `<span class="man-live-item"><span class="man-live-lbl">${_esc(t(labelKey))}</span>`
       + `<span class="man-live-val">${valueHtml}</span></span>`;
}

function _setHtml(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

export async function fetchManoeuvreLive(und, monthIdx1) {
  const q = `underlying=${encodeURIComponent(und)}&expiry_month=${encodeURIComponent(monthIdx1)}`;
  return api('/api/v1/experience/fno/manoeuvre/live?' + q);
}

// Live legs → rows shaped like /api/v1/portfolio/positions rows (+ live extras).
export function liveLegsToRows(data) {
  const legs = (data && Array.isArray(data.legs)) ? data.legs : [];
  return legs.map(l => ({
    ...l,
    avg: _isNum(l.avg) ? l.avg : 0,     // Kite always sends average_price; guard for the renderers
    pnl: _isNum(l.pnl) ? l.pnl : 0,     // null pnl is reported in data.notes by the server
    live: true,
    strike_val: l.strike,
  }));
}

// live: the response (or null); opts: { busy, stale, hiddenAssign }
export function renderLiveStrip(live, opts = {}) {
  if (opts.busy) {
    _setHtml('man-live-strip', `<span class="man-live-msg">${_esc(t('man.live_refreshing'))}</span>`);
    return;
  }
  if (!live) {
    _setHtml('man-live-strip', `<span class="man-live-msg">${_esc(t('man.live_hint'))}</span>`);
    return;
  }
  const stale = opts.stale ? ` <span class="man-live-stale">${_esc(t('man.live_stale'))}</span>` : '';
  if (!live.available) {
    let html;
    if (LOGIN_REASONS[live.reason]) {
      html = `<span class="man-live-msg">${_esc(t(LOGIN_REASONS[live.reason]))}</span>`;
      if (live.reason !== 'not_configured') {
        html += ` <button class="man-csv-btn" onclick="kiteLogin()">${_esc(t('man.kite_login_btn'))}</button>`;
      }
    } else if (OTHER_REASONS[live.reason]) {
      html = `<span class="man-live-msg">${_esc(t(OTHER_REASONS[live.reason]))}</span>`;
    } else {
      html = `<span class="man-live-msg">${_esc(live.message || t('man.live_error'))}</span>`;
    }
    _setHtml('man-live-strip', html + stale);
    return;
  }
  const tot = live.totals || {};
  const tagKey = SPOT_TAGS[live.spot_source] || 'man.live_spot_none';
  let spotHtml = `${_num(live.spot)}<span class="man-live-tag">${_esc(t(tagKey))}</span>`;
  if (live.spot_source !== 'index' && live.spot_message) {
    spotHtml += ` <span class="man-live-msg" title="${_esc(live.spot_message)}">ⓘ</span>`;
  }
  const expiry = live.expiry_date
    ? `${_esc(live.expiry_date)} · ${_esc(t('man.live_dte'))} ${_isNum(live.dte) ? _esc(live.dte) : '—'}`
    : '—';
  let html = [
    _item('man.live_spot', spotHtml),
    _item('man.live_refreshed', _time(live.fetched_at)),
    _item('man.live_expiry', expiry),
    _item('man.live_pnl_now', _pnl(tot.pnl_now)),          // A1: open legs only (= Σ Kite pnl)
    _item('man.live_pnl_exp', _pnl(tot.pnl_at_expiry)),
    _item('man.live_booked', _pnl(tot.booked_today)),       // shown apart, never added to P&L now
    _item('man.live_open_legs', _esc(_isNum(tot.open_legs) ? tot.open_legs : 0)),
  ].join('');
  if (!tot.open_legs) html += ` <span class="man-live-msg">${_esc(t('man.live_no_positions'))}</span>`;
  html += stale;
  const notes = Array.isArray(live.notes) ? live.notes.slice() : [];
  if (opts.hiddenAssign) notes.push(t('man.live_hidden_assign') + ' ' + opts.hiddenAssign);
  if (notes.length) {
    html += `<div class="man-live-notes" style="flex-basis:100%;">${notes.map(n => '· ' + _esc(n)).join('<br>')}</div>`;
  }
  _setHtml('man-live-strip', html);
}

// rows: [{id, name, icon, lots, pnlNow, pnlExp}] (Unassigned last; pnlExp null if any lot null)
export function renderLiveBreakdown(rows) {
  if (!Array.isArray(rows) || !rows.length) { _setHtml('man-live-groups', ''); return; }
  const body = rows.map(r => `<tr>
      <td>${_esc(r.icon || '')} ${_esc(r.name)}</td>
      <td>${_esc(r.lots)}</td>
      <td>${r.lots ? _pnl(r.pnlNow) : '—'}</td>
      <td>${r.lots ? _pnl(r.pnlExp) : '—'}</td>
    </tr>`).join('');
  _setHtml('man-live-groups', `<table>
      <thead><tr>
        <th>${_esc(t('man.live_groups_title'))}</th>
        <th>${_esc(t('man.live_lots'))}</th>
        <th>${_esc(t('man.live_pnl_now'))}</th>
        <th>${_esc(t('man.col_pnl_exp'))}</th>
      </tr></thead>
      <tbody>${body}</tbody>
    </table>`);
}
