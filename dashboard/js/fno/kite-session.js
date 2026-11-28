// ── F46 Phase 1 — Zerodha (Kite) daily login chip on the Manoeuvre page ──────
// Reads  GET  /api/v1/experience/fno/kite-status  (status, expires_at, redirect_url_ok)
// Starts POST /api/v1/kite/login                  (available, reason, message, login_url)
// The Kite callback redirects back to fno.html?page=manoeuvre&kite_login=<code>;
// kiteHandleLoginReturn() opens the Manoeuvre page, shows the outcome and strips the query.
// No token material ever reaches this module. Relative API paths only (api() adds the base).
import { api } from './api.js';
import { t } from '../shared/i18n.js';

const RETURN_CODES = ['ok', 'cancelled', 'invalid_state', 'not_configured', 'failed'];
const STATUS_KEYS = {
  logged_in: 'man.kite_logged_in',
  not_logged_in: 'man.kite_not_logged_in',
  token_expired: 'man.kite_expired',
  not_configured: 'man.kite_not_configured',
};
const STATUS_TONE = { logged_in: 'ok', not_logged_in: 'warn', token_expired: 'warn', not_configured: 'off' };

// Outcome of the most recent login round-trip, shown in the chip note until the next status load.
let _returnNote = '';

function _txt(id, s) {
  const el = document.getElementById(id);
  if (el) el.textContent = s == null ? '' : String(s);
}

function _setTone(tone) {
  const chip = document.getElementById('man-kite-chip');
  if (!chip) return;
  chip.classList.remove('ok', 'warn', 'off');
  chip.classList.add(tone);
}

function _showLoginBtn(show) {
  const btn = document.getElementById('man-kite-login-btn');
  if (btn) btn.style.display = show ? '' : 'none';
}

function _fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
}

export async function loadKiteStatus() {
  try {
    const data = await api('/api/v1/experience/fno/kite-status');
    const status = data && STATUS_KEYS[data.status] ? data.status : null;
    _txt('man-kite-chip-text', t('man.kite_label') + ': ' + t(status ? STATUS_KEYS[status] : 'man.kite_unknown'));
    _setTone(status ? STATUS_TONE[status] : 'off');
    _showLoginBtn(status !== 'logged_in');
    const chip = document.getElementById('man-kite-chip');
    if (chip) chip.title = data && data.expires_at ? _fmtTime(data.expires_at) : ((data && data.message) || '');
    let note = _returnNote;
    if (data && data.redirect_url_ok === false) {
      note = (note ? note + ' · ' : '') + t('man.kite_redirect_mismatch');
    }
    _txt('man-kite-chip-note', note);
  } catch (e) {
    _txt('man-kite-chip-text', t('man.kite_label') + ': —');
    _setTone('off');
    _showLoginBtn(true);
    _txt('man-kite-chip-note', _returnNote);
  }
}

export async function kiteLogin() {
  try {
    const data = await api('/api/v1/kite/login', 'POST');
    if (data && data.available && data.login_url) {
      window.location.assign(data.login_url);   // same tab; Kite redirects back to the callback
      return;
    }
    _txt('man-kite-chip-note', t('man.kite_return_not_configured'));
  } catch (e) {
    _txt('man-kite-chip-note', t('man.kite_return_failed'));
  }
}

export function kiteHandleLoginReturn() {
  try {
    const params = new URLSearchParams(window.location.search);
    const code = params.get('kite_login');
    if (params.get('page') !== 'manoeuvre' || !RETURN_CODES.includes(code)) return;
    const nav = document.querySelector('.nav-item[data-page="manoeuvre"]');
    if (nav) nav.click();                       // nav click also runs _sectionLoaders['manoeuvre']
    _returnNote = t('man.kite_return_' + code);
    _txt('man-kite-chip-note', _returnNote);
    history.replaceState(null, '', window.location.pathname);
  } catch (e) {
    // Never block page boot on the return handler.
  }
}
