/**
 * F45 Phase C — Hedge Signal card for the FnO Manoeuvre section.
 *
 * Calls three endpoints and renders:
 *   1. 12-week P&L projection chart (portfolio_projected_pnl + monthly target reference line)
 *   2. Hedge suggestions table (instrument, action, strike_guidance, lot_quantity, rationale)
 *
 * DOM elements (all inside #sec-hedge-signal):
 *   cv-hedge-pnl              Chart.js canvas
 *   hedge-suggestion-table    Table of hedge suggestions
 *   hedge-signal-gap          Projected gap vs Journey target
 *   hedge-signal-plan-status  Plan saved status
 *   hedge-signal-status       Overall status / warning message
 */
import { api } from './api.js';
import { setEl } from '../shared/utils.js';
import { mkChart, C } from '../shared/charts.js';

// ── Helpers ──────────────────────────────────────────────────────────────────

function _fmt(v, d = 0) {
  if (v == null || v === '' || isNaN(Number(v))) return '—';
  return Number(v).toLocaleString('en-IN', { maximumFractionDigits: d });
}

function _fmtInr(v) {
  if (v == null) return '—';
  const n = Number(v);
  if (Math.abs(n) >= 1_00_000) return '₹' + (n / 1_00_000).toFixed(2) + 'L';
  return '₹' + _fmt(n, 0);
}

function _actionBadge(action) {
  const map = {
    BUY_PUT:  { cls: 'man-tag-put',  label: 'BUY PUT'  },
    BUY_CALL: { cls: 'man-tag-call', label: 'BUY CALL' },
    SELL_PUT: { cls: 'man-tag-put',  label: 'SELL PUT' },
    SELL_CALL:{ cls: 'man-tag-call', label: 'SELL CALL' },
    NONE:     { cls: 'man-tag-none', label: 'NONE'     },
  };
  const a = map[action] || { cls: '', label: action };
  return `<span class="man-tag ${a.cls}">${a.label}</span>`;
}

function _confidencePct(conf) {
  if (conf == null) return '';
  return `<span style="font-size:10px;color:var(--t3)">${Math.round(conf * 100)}%</span>`;
}

// ── Chart ─────────────────────────────────────────────────────────────────────

function _renderChart(weeks, portfolioPnl, monthlyTargetInr) {
  const labels = weeks.map(w => w.slice(5)); // MM-DD
  const targetLine = monthlyTargetInr != null
    ? Array(portfolioPnl.length).fill(monthlyTargetInr * 3)  // 3-month target
    : null;

  const datasets = [{
    label: 'Portfolio P&L (12-week)',
    data: portfolioPnl,
    borderColor: C.run,
    backgroundColor: C.run + '22',
    fill: true,
    tension: 0.3,
    pointRadius: 3,
  }];

  if (targetLine) {
    datasets.push({
      label: '3-Month Target',
      data: targetLine,
      borderColor: C.warn,
      borderDash: [6, 4],
      borderWidth: 1.5,
      pointRadius: 0,
      fill: false,
    });
  }

  mkChart('cv-hedge-pnl', {
    type: 'line',
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: 'top', labels: { usePointStyle: true, boxWidth: 24, font: { size: 11 } } },
      },
      scales: {
        x: { grid: { color: 'rgba(0,0,0,.035)' }, ticks: { font: { size: 10 } } },
        y: {
          grid: { color: 'rgba(0,0,0,.035)' },
          ticks: {
            callback: v => _fmtInr(v),
            font: { size: 10 },
          },
        },
      },
    },
  });
}

// ── Suggestions table ─────────────────────────────────────────────────────────

function _renderSuggestions(suggestions) {
  const el = document.getElementById('hedge-suggestion-table');
  if (!el) return;

  if (!suggestions || suggestions.length === 0) {
    el.innerHTML = '<p style="font-size:11px;color:var(--t3);padding:8px 0;">No hedge suggestions — portfolio is on track.</p>';
    return;
  }

  const rows = suggestions.map(s => `
    <tr>
      <td style="font-weight:600">${s.instrument}</td>
      <td>${_actionBadge(s.action)}</td>
      <td style="font-size:11px">${s.strike_guidance}</td>
      <td style="text-align:right">${s.lot_quantity > 0 ? s.lot_quantity : '—'}</td>
      <td style="font-size:10px;color:var(--t3);max-width:200px">${s.rationale}</td>
      <td style="text-align:right">${_confidencePct(s.confidence)}</td>
    </tr>`).join('');

  el.innerHTML = `
    <table class="man-tbl" style="width:100%;border-collapse:collapse;font-size:11px;">
      <thead>
        <tr>
          <th>Instrument</th><th>Action</th><th>Strike Guidance</th>
          <th style="text-align:right">Lots</th><th>Rationale</th>
          <th style="text-align:right">Conf</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;
}

// ── Main loader ───────────────────────────────────────────────────────────────

export async function loadHedgeSignal() {
  setEl('hedge-signal-status', '<span style="color:var(--t3)">Loading…</span>');

  // Three independent API calls, each with its own error boundary
  let pnlResp = null;
  let suggestResp = null;

  try {
    pnlResp = await api('/api/v1/experience/fno/hedge-pnl');
  } catch (e) {
    setEl('hedge-signal-status',
      '<span style="color:var(--danger)">P&L projection unavailable.</span>');
  }

  try {
    suggestResp = await api('/api/v1/experience/fno/hedge-suggestions');
  } catch (e) {
    // suggestions are optional — don't block the chart
  }

  // Render chart
  if (pnlResp && pnlResp.portfolio_projected_pnl && pnlResp.portfolio_projected_pnl.length > 0) {
    const monthlyTarget = suggestResp ? suggestResp.monthly_target_inr : null;
    _renderChart(pnlResp.weeks, pnlResp.portfolio_projected_pnl, monthlyTarget);
    setEl('hedge-signal-status', '');
  } else if (pnlResp && !pnlResp.has_positions) {
    setEl('hedge-signal-status',
      '<span style="color:var(--t3)">No Manoeuvre positions recorded — record P&L history first.</span>');
  } else if (!pnlResp) {
    // error already set above
  } else {
    setEl('hedge-signal-status',
      '<span style="color:var(--t3)">No projection data available.</span>');
  }

  // Render plan status
  if (suggestResp) {
    if (!suggestResp.plan_saved) {
      setEl('hedge-signal-plan-status',
        '<span style="color:var(--warn)">No Journey plan saved.</span>');
    } else if (suggestResp.plan_error) {
      setEl('hedge-signal-plan-status',
        `<span style="color:var(--warn)">${suggestResp.plan_error}</span>`);
    } else {
      const targetHtml = suggestResp.monthly_target_inr != null
        ? `Monthly target: <strong>${_fmtInr(suggestResp.monthly_target_inr)}</strong>`
        : '';
      setEl('hedge-signal-plan-status', targetHtml);
    }
  }

  // Render gap
  if (suggestResp && suggestResp.gap_inr != null) {
    const gapColor = suggestResp.gap_inr > 0 ? 'var(--danger)' : 'var(--build)';
    const gapLabel = suggestResp.gap_inr > 0 ? 'Shortfall' : 'Surplus';
    setEl('hedge-signal-gap',
      `<span style="color:${gapColor}">${gapLabel}: ${_fmtInr(Math.abs(suggestResp.gap_inr))}</span>`);
  } else {
    setEl('hedge-signal-gap', '');
  }

  // Render suggestions table
  _renderSuggestions(suggestResp ? suggestResp.suggestions : []);
}
