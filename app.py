"""
app.py
======

Flask web app shell.  Wraps the modules (db, scoring, buyer_matching,
templates, propstream_import, email_sender, auth) in a browsable UI.

Routes
------
  GET  /                  queue / home
  GET  /leads/<id>        lead detail
  POST /leads/<id>/stage  advance stage
  POST /leads/<id>/msg    log + optionally send message
  GET  /buyers            buyer list
  POST /buyers            add a buyer
  POST /import            upload PropStream CSV
"""

from __future__ import annotations

import csv
import datetime
import io
import os
import tempfile
from flask import (Flask, request, redirect, url_for,
                   render_template_string, flash, abort)

import db as db_module
from propstream_import import import_file
from buyer_matching import match, count_matches
from templates import compose
from scoring import score_lead
from auth import require_auth_globally
from email_sender import send_email, is_configured as email_configured
from ai import (score_lead_ai, analyze_lead, suggest_actions,
                personalize_draft, detect_archetype_ai)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-in-prod")
app.before_request(require_auth_globally)

# Public website: /site pages, plus the short paths on PUBLIC_HOSTS
from public import bp as public_bp, public_host_router
app.register_blueprint(public_bp)
app.before_request(public_host_router)
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024  # room for seller photos

def _load_local_settings():
    """Read KEY=VALUE lines from local_settings.env (never pushed to GitHub)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_settings.env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_local_settings()

DB_PATH = os.environ.get("DB_PATH", "wholesale.db")
SENDER_NAME = os.environ.get("SENDER_NAME", "Isaac")
SENDER_PHONE = os.environ.get("SENDER_PHONE", "(901) 602-2144")
BUSINESS_NAME = os.environ.get("BUSINESS_NAME", "Dahlgren's Real Estate LLC")
BUSINESS_ADDRESS = os.environ.get("BUSINESS_ADDRESS",
                                   "")


def get_db():
    conn = db_module.connect(DB_PATH)
    db_module.init_schema(conn)
    return conn


def _tier_letter(score: float) -> str:
    if score >= 85: return "A"
    if score >= 70: return "B"
    if score >= 55: return "C"
    if score >= 40: return "D"
    return "skip"


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

QUEUE_TPL = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Queue — Dahlgren's Real Estate</title>
<style>
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.55;
    color: #c7ccd5;
    background: #16191f;
    max-width: 960px;
    margin: 0 auto;
    padding: 2.25rem 1.5rem 4rem;
    letter-spacing: -0.003em;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }
  a { color: #4da3ff; text-decoration: none; }
  a:hover { color: #66b0ff; text-decoration: underline; }

  h1, h2, h3 { font-weight: 500; margin: 0; color: #e8eaed; }
  h1 { font-size: 24px; letter-spacing: -0.015em; }
  h2 {
    font-size: 11px;
    color: #8892a0;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    font-weight: 500;
    margin-bottom: 0.85rem;
  }

  .site-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 2rem;
    padding-bottom: 1.15rem;
    border-bottom: 1px solid #262d38;
  }
  .site-logo { color: #e8eaed; font-size: 22px; font-weight: 600; text-decoration: none; letter-spacing: 0.2px; }
  nav {
    display: flex;
    gap: 1.75rem;
    font-size: 14px;
  }
  nav a { color: #8892a0; text-decoration: none; }
  nav a:hover { color: #c7ccd5; text-decoration: none; }
  nav a.current { color: #e8eaed; font-weight: 500; }

  .header-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    margin-bottom: 1.75rem;
  }
  .header-row .meta {
    font-size: 13px;
    color: #5f6977;
    font-variant-numeric: tabular-nums;
  }

  .summary {
    display: flex;
    gap: 0.6rem;
    margin-bottom: 2rem;
    flex-wrap: wrap;
  }
  .summary .card {
    padding: 0.85rem 1.1rem;
    background: #1e242d;
    border: 1px solid #262d38;
    border-radius: 8px;
    flex: 1 1 115px;
    min-width: 115px;
  }
  .summary a.card { text-decoration: none; color: inherit; display: block; cursor: pointer; }
  .summary a.card:hover { border-color: #3b4656; }
  .summary a.card.active { border-color: #4f8cff; background: #232b36; }
  .summary .label {
    font-size: 10px;
    color: #8892a0;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    font-weight: 500;
  }
  .summary .val {
    font-size: 24px;
    font-weight: 500;
    margin-top: 4px;
    color: #e8eaed;
    font-variant-numeric: tabular-nums;
    letter-spacing: -0.02em;
  }

  .table-wrap {
    border: 1px solid #262d38;
    border-radius: 8px;
    overflow: hidden;
    background: #1a1f27;
  }
  table { width: 100%; border-collapse: collapse; }
  thead th {
    text-align: left;
    font-size: 10px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #8892a0;
    padding: 0.75rem 1rem;
    background: #1e242d;
    border-bottom: 1px solid #262d38;
  }
  tbody td {
    padding: 0.95rem 1rem;
    border-bottom: 1px solid #22282f;
    font-size: 14px;
    vertical-align: baseline;
  }
  tbody tr:last-child td { border-bottom: none; }
  tbody tr:hover td { background: #20262f; }

  .score {
    display: inline-block;
    min-width: 38px;
    padding: 3px 8px;
    border-radius: 5px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    font-size: 13px;
    text-align: center;
  }
  .score.a {
    background: rgba(74, 222, 128, 0.12);
    color: #4ade80;
    border: 1px solid rgba(74, 222, 128, 0.2);
  }
  .score.b {
    background: rgba(163, 230, 53, 0.1);
    color: #a3e635;
    border: 1px solid rgba(163, 230, 53, 0.18);
  }
  .score.c {
    background: rgba(250, 204, 21, 0.1);
    color: #facc15;
    border: 1px solid rgba(250, 204, 21, 0.2);
  }
  .score.d {
    background: rgba(251, 146, 60, 0.1);
    color: #fb923c;
    border: 1px solid rgba(251, 146, 60, 0.2);
  }

  .property-link { color: #c7ccd5; font-weight: 400; }
  .property-link:hover { color: #e8eaed; text-decoration: none; }
  .owner { color: #8892a0; font-size: 13px; }

  .pill {
    display: inline-block;
    font-size: 11px;
    padding: 2px 9px;
    border-radius: 999px;
    background: rgba(140, 146, 160, 0.12);
    color: #8892a0;
    font-weight: 500;
    letter-spacing: 0.01em;
  }
  .pill.new {
    background: rgba(77, 163, 255, 0.12);
    color: #4da3ff;
  }
  .pill.contacted {
    background: rgba(74, 222, 128, 0.12);
    color: #4ade80;
  }
  .pill.attempted {
    background: rgba(250, 204, 21, 0.12);
    color: #facc15;
  }

  .archetype {
    font-size: 12px;
    color: #8892a0;
    font-variant: small-caps;
    letter-spacing: 0.03em;
  }

  .section-divider {
    margin-top: 3rem;
    padding-top: 2rem;
    border-top: 1px solid #262d38;
  }

  form.import-form {
    display: flex;
    gap: 1rem;
    align-items: center;
    flex-wrap: wrap;
    padding: 1.5rem;
    background: #1e242d;
    border: 1px solid #262d38;
    border-radius: 8px;
  }

  input[type=file] {
    font-size: 13px;
    color: #c7ccd5;
  }
  input[type=file]::-webkit-file-upload-button {
    background: #262d38;
    color: #e8eaed;
    border: 1px solid #3a4252;
    border-radius: 5px;
    padding: 6px 12px;
    margin-right: 10px;
    font-family: inherit;
    font-size: 13px;
    cursor: pointer;
  }
  input[type=file]::-webkit-file-upload-button:hover {
    background: #2d3540;
  }

  button {
    font-family: inherit;
    font-size: 13px;
    padding: 0.55rem 1rem;
    border: 1px solid #3a4252;
    background: #262d38;
    color: #e8eaed;
    border-radius: 6px;
    cursor: pointer;
    line-height: 1.2;
    transition: background 0.15s;
  }
  button:hover { background: #2d3540; }
  button.primary {
    background: #4da3ff;
    border-color: #4da3ff;
    color: #0a0d12;
    font-weight: 500;
  }
  button.primary:hover { background: #66b0ff; border-color: #66b0ff; }

  .hint { font-size: 12px; color: #5f6977; }

  .flash {
    background: rgba(77, 163, 255, 0.08);
    border: 1px solid rgba(77, 163, 255, 0.2);
    color: #c7ccd5;
    padding: 0.7rem 1rem;
    border-radius: 6px;
    margin-bottom: 1.25rem;
    font-size: 13px;
  }

  @media (max-width: 640px) {
    body { padding: 1.5rem 1rem 3rem; }
    .summary .card { flex-basis: calc(50% - 0.3rem); }
    thead { display: none; }
    tbody tr { display: block; padding: 0.9rem 1rem; border-bottom: 1px solid #22282f; }
    tbody td { display: inline-block; border: none; padding: 2px 8px 2px 0; }
    tbody td:first-child { display: block; margin-bottom: 4px; }
  }
</style>
</head>
<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}" class="current">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

{% with messages = get_flashed_messages() %}
  {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
{% endwith %}

<div class="header-row">
  <h1>Queue</h1>
  <div class="meta">{{ leads | length }} active</div>
  <a href="{{ url_for('new_lead') }}" style="margin-left:auto;font-size:13px">+ Add lead</a>
</div>

{% if due %}
<div class="section-divider" style="margin-top:0">
  <h2>Follow-ups due ({{ due | length }})</h2>
  <table>
    <tbody>
    {% for d in due %}
      <tr>
        <td style="width:110px">{% if d.next_action_date < today %}<span class="pill attempted">overdue</span> {% endif %}{{ d.next_action_date }}</td>
        <td><a class="property-link" href="{{ url_for('lead_detail', lead_id=d.id) }}">{{ d.property_address }}</a></td>
        <td>{{ d.next_action or "follow up" }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
</div>
{% endif %}

<div class="summary">
  {% if counts %}
    <a class="card {% if not stage_filter %}active{% endif %}" href="{{ url_for('queue') }}">
      <div class="label">all</div>
      <div class="val">{{ counts.values() | sum }}</div>
    </a>
  {% endif %}
  {% for stage, count in counts.items() %}
    <a class="card {% if stage == stage_filter %}active{% endif %}" href="{{ url_for('queue', stage=stage) }}">
      <div class="label">{{ stage }}</div>
      <div class="val">{{ count }}</div>
    </a>
  {% endfor %}
  {% if not counts %}
    <div class="card">
      <div class="label">No leads yet</div>
      <div class="val">0</div>
    </div>
  {% endif %}
</div>

<p>
  {% if view == 'reached' %}<a href="{{ url_for('queue') }}">All leads</a> · <strong>Reached out</strong>
  {% else %}<strong>All leads</strong> · <a href="{{ url_for('queue', view='reached') }}">Reached out</a>{% endif %}
</p>

<div class="table-wrap">
  <table>
    <thead>
      <tr>
        <th style="width: 70px;">Score</th>
        <th>Property</th>
        <th style="width: 180px;">Owner</th>
        <th style="width: 110px;">Stage</th>
        <th style="width: 130px;">Reached out</th>
      </tr>
    </thead>
    <tbody>
      {% for lead in leads %}
        <tr>
          <td><span class="score {{ lead.tier.lower() }}">{{ lead.score | round(0) | int }}</span></td>
          <td><a class="property-link" href="{{ url_for('lead_detail', lead_id=lead.id) }}">{{ lead.property_address }}</a></td>
          <td class="owner">{{ lead.owner_name or '—' }}</td>
          <td><span class="pill {{ lead.stage }}">{{ lead.stage }}</span></td>
          <td>{% if lead.reached %}<span class="pill attempted">{{ lead.reached }}</span>{% else %}—{% endif %}</td>
        </tr>
      {% endfor %}
      {% if not leads %}
        <tr><td colspan="5" style="color: #5f6977; padding: 2.5rem; text-align: center;">
          No leads yet. Import a PropStream CSV below.
        </td></tr>
      {% endif %}
    </tbody>
  </table>
</div>

<div class="section-divider">
  <h2>Mark letters as mailed</h2>
  <form class="import-form" action="{{ url_for('mailed') }}" method="post" enctype="multipart/form-data">
    <input type="file" name="csv" accept=".csv" required />
    <input type="date" name="date" required />
    <button class="primary" type="submit">Mark mailed</button>
    <span class="hint">Upload the list you mailed (needs an Address column) and pick the day you sent it.</span>
  </form>
</div>

<div class="section-divider" id="import-section">
  <h2>Import PropStream CSV</h2>
  <form class="import-form" action="{{ url_for('import_csv') }}" method="post" enctype="multipart/form-data">
    <input type="file" name="csv" accept=".csv" required />
    <button class="primary" type="submit">Import</button>
    <span class="hint">Leads below 70% are auto-rejected. Buyer matches enrich the score on import.</span>
  </form>
</div>

</body>
</html>
"""


@app.route("/")
def queue():
    conn = get_db()
    view = request.args.get("view", "")
    stage_filter = request.args.get("stage", "")
    if stage_filter not in db_module.LEAD_STAGES:
        stage_filter = ""
    rows = (db_module.reached_leads(conn) if view == "reached"
            else db_module.list_leads(conn, stage=stage_filter or None, limit=200))
    reached = db_module.last_outreach(conn)
    verbs = {"mail": "Mailed", "email": "Emailed", "sms": "Texted", "call": "Called"}
    for r in rows:
        r["tier"] = _tier_letter(r.get("score") or 0)
        if r["id"] in reached:
            channel, day = reached[r["id"]]
            d = datetime.date.fromisoformat(day)
            r["reached"] = f"{verbs[channel]} {d:%b} {d.day}"
    counts = db_module.queue_counts(conn)
    today = datetime.date.today().isoformat()
    due = db_module.due_followups(conn, today)
    return render_template_string(QUEUE_TPL, leads=rows, counts=counts, view=view,
                                  due=due, today=today, stage_filter=stage_filter)


# ---------------------------------------------------------------------------
# Lead detail
# ---------------------------------------------------------------------------

LEAD_TPL = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{{ lead.property_address }} — Dahlgren's Real Estate</title>
<style>
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.55;
    color: #c7ccd5;
    background: #16191f;
    max-width: 960px;
    margin: 0 auto;
    padding: 2.25rem 1.5rem 4rem;
    letter-spacing: -0.003em;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }
  a { color: #4da3ff; text-decoration: none; }
  a:hover { color: #66b0ff; text-decoration: underline; }

  h1, h2, h3 { font-weight: 500; margin: 0; color: #e8eaed; }
  h1 { font-size: 22px; letter-spacing: -0.015em; }
  h2 {
    font-size: 11px;
    color: #8892a0;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    font-weight: 500;
    margin-bottom: 0.95rem;
  }

  .site-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 2rem;
    padding-bottom: 1.15rem;
    border-bottom: 1px solid #262d38;
  }
  .site-logo { color: #e8eaed; font-size: 22px; font-weight: 600; text-decoration: none; letter-spacing: 0.2px; }
  nav {
    display: flex;
    gap: 1.75rem;
    font-size: 14px;
  }
  nav a { color: #8892a0; text-decoration: none; }
  nav a:hover { color: #c7ccd5; text-decoration: none; }

  .back {
    color: #5f6977;
    font-size: 13px;
    display: inline-block;
    margin-bottom: 1.5rem;
    text-decoration: none;
  }
  .back:hover { color: #c7ccd5; text-decoration: none; }

  .header { margin-bottom: 1.5rem; }
  .header-meta {
    color: #8892a0;
    font-size: 13px;
    margin-top: 7px;
    display: flex;
    align-items: center;
    gap: 0.65rem;
    flex-wrap: wrap;
  }
  .header-meta .dot { color: #404855; }

  .score-header {
    display: inline-block;
    padding: 2px 10px;
    border-radius: 5px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
  }
  .score-header.a {
    background: rgba(74, 222, 128, 0.12);
    color: #4ade80;
    border: 1px solid rgba(74, 222, 128, 0.2);
  }
  .score-header.b {
    background: rgba(163, 230, 53, 0.1);
    color: #a3e635;
    border: 1px solid rgba(163, 230, 53, 0.18);
  }
  .score-header.c {
    background: rgba(250, 204, 21, 0.1);
    color: #facc15;
    border: 1px solid rgba(250, 204, 21, 0.2);
  }
  .score-header.d {
    background: rgba(251, 146, 60, 0.1);
    color: #fb923c;
    border: 1px solid rgba(251, 146, 60, 0.2);
  }

  .pill {
    display: inline-block;
    font-size: 11px;
    padding: 2px 9px;
    border-radius: 999px;
    background: rgba(140, 146, 160, 0.12);
    color: #8892a0;
    font-weight: 500;
    letter-spacing: 0.01em;
  }
  .pill.new { background: rgba(77, 163, 255, 0.12); color: #4da3ff; }
  .pill.contacted { background: rgba(74, 222, 128, 0.12); color: #4ade80; }
  .pill.attempted { background: rgba(250, 204, 21, 0.12); color: #facc15; }

  .opted-out {
    color: #f87171;
    font-weight: 500;
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }

  .panel {
    border: 1px solid #262d38;
    border-radius: 8px;
    padding: 1.35rem 1.5rem;
    margin-bottom: 1.25rem;
    background: #1a1f27;
  }

  .flash {
    background: rgba(77, 163, 255, 0.08);
    border: 1px solid rgba(77, 163, 255, 0.2);
    color: #c7ccd5;
    padding: 0.7rem 1rem;
    border-radius: 6px;
    margin-bottom: 1.25rem;
    font-size: 13px;
  }

  /* Score factors */
  .factor {
    display: flex;
    align-items: center;
    font-size: 13px;
    margin: 11px 0;
  }
  .factor .name {
    width: 110px;
    color: #8892a0;
  }
  .factor .bar {
    flex: 1;
    height: 6px;
    background: #262d38;
    border-radius: 3px;
    overflow: hidden;
    margin: 0 14px;
  }
  .factor .fill {
    height: 100%;
    background: #4ade80;
    border-radius: 3px;
    transition: width 0.3s;
  }
  .factor .pct {
    width: 42px;
    text-align: right;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    color: #e8eaed;
  }
  .factor .weight {
    width: 52px;
    text-align: right;
    color: #5f6977;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }

  /* Details KV table */
  table.kv { width: 100%; font-size: 13px; }
  table.kv td {
    padding: 5px 0;
    vertical-align: top;
  }
  table.kv td:first-child {
    color: #8892a0;
    width: 150px;
    padding-right: 1rem;
  }
  table.kv td:last-child { color: #c7ccd5; }
  .free-clear {
    display: inline-block;
    background: rgba(74, 222, 128, 0.12);
    color: #4ade80;
    font-size: 10px;
    padding: 2px 8px;
    border-radius: 999px;
    margin-left: 8px;
    font-weight: 500;
    letter-spacing: 0.03em;
    text-transform: uppercase;
  }

  /* Buyer matches */
  .buyer-row {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    padding: 12px 0;
    border-bottom: 1px solid #22282f;
    font-size: 13px;
    gap: 1rem;
  }
  .buyer-row:last-child { border-bottom: none; padding-bottom: 0; }
  .buyer-row b { color: #e8eaed; font-weight: 500; }
  .buyer-row .meta-row {
    font-size: 11px;
    color: #5f6977;
    margin-top: 3px;
  }
  .buyer-row .stats {
    color: #8892a0;
    font-size: 12px;
    white-space: nowrap;
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .rank {
    font-variant-numeric: tabular-nums;
    font-weight: 500;
    color: #4da3ff;
  }

  /* Conversation */
  .msg {
    padding: 11px 15px;
    border-radius: 8px;
    margin: 10px 0;
    font-size: 13px;
    line-height: 1.55;
    border: 1px solid #262d38;
  }
  .msg.outbound { background: #1e242d; }
  .msg.inbound {
    background: #1a2330;
    border-color: rgba(77, 163, 255, 0.2);
    margin-left: 2rem;
  }
  .msg .meta-row {
    font-size: 11px;
    color: #5f6977;
    margin-bottom: 5px;
    font-variant-numeric: tabular-nums;
  }
  .msg .subject {
    font-weight: 500;
    margin-bottom: 4px;
    color: #e8eaed;
  }
  .msg .body {
    white-space: pre-wrap;
    color: #c7ccd5;
  }

  /* Compose */
  label {
    font-size: 11px;
    color: #8892a0;
    display: block;
    margin-bottom: 5px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    font-weight: 500;
  }
  input[type=text], input[type=number], select, textarea {
    font-family: inherit;
    font-size: 14px;
    padding: 9px 11px;
    border: 1px solid #2d3540;
    background: #16191f;
    color: #e8eaed;
    border-radius: 6px;
    width: 100%;
    line-height: 1.4;
    transition: border-color 0.15s;
  }
  input:focus, select:focus, textarea:focus {
    outline: none;
    border-color: #4da3ff;
    box-shadow: 0 0 0 3px rgba(77, 163, 255, 0.1);
  }
  textarea {
    min-height: 180px;
    font-size: 13px;
    line-height: 1.65;
    font-family: ui-monospace, "SF Mono", Consolas, monospace;
  }

  .template-note {
    font-size: 12px;
    color: #8892a0;
    margin-bottom: 12px;
    padding: 8px 12px;
    background: rgba(77, 163, 255, 0.06);
    border: 1px solid rgba(77, 163, 255, 0.15);
    border-radius: 6px;
  }
  .template-note b { color: #e8eaed; font-weight: 500; }

  .form-actions {
    margin-top: 14px;
    display: flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
  }
  .form-actions select { width: auto; }
  .form-actions .send-check {
    font-size: 13px;
    color: #c7ccd5;
    display: flex;
    align-items: center;
    gap: 6px;
    text-transform: none;
    letter-spacing: 0;
    font-weight: 400;
    margin: 0;
  }
  .form-actions input[type=checkbox] {
    accent-color: #4da3ff;
    width: 14px;
    height: 14px;
  }

  button {
    font-family: inherit;
    font-size: 13px;
    padding: 0.6rem 1.1rem;
    border: 1px solid #3a4252;
    background: #262d38;
    color: #e8eaed;
    border-radius: 6px;
    cursor: pointer;
    line-height: 1.2;
    transition: all 0.15s;
  }
  button:hover { background: #2d3540; border-color: #404855; }
  button.primary {
    background: #4da3ff;
    border-color: #4da3ff;
    color: #0a0d12;
    font-weight: 500;
  }
  button.primary:hover {
    background: #66b0ff;
    border-color: #66b0ff;
  }

  .warn-banner {
    background: rgba(248, 113, 113, 0.08);
    border: 1px solid rgba(248, 113, 113, 0.25);
    color: #f87171;
    padding: 0.7rem 0.95rem;
    border-radius: 6px;
    font-size: 13px;
  }

  .stage-form { display: flex; gap: 10px; align-items: center; }
  .stage-form select { width: 220px; }

  .empty { color: #5f6977; padding: 1rem 0; font-size: 13px; }

  /* AI sections */
  .ai-badge {
    display: inline-block;
    font-size: 9px;
    padding: 2px 6px;
    border-radius: 4px;
    background: rgba(77, 163, 255, 0.12);
    color: #4da3ff;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-left: 8px;
    vertical-align: middle;
  }
  .ai-panel {
    border-color: rgba(77, 163, 255, 0.25);
    background: #1a1f27;
  }
  .ai-analysis {
    font-size: 13px;
    line-height: 1.65;
    color: #c7ccd5;
  }
  .ai-reasoning {
    font-size: 12px;
    color: #8892a0;
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px solid #22282f;
    line-height: 1.55;
  }
  .ai-flags {
    margin-top: 8px;
    font-size: 12px;
  }
  .ai-flags span {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 4px;
    background: rgba(250, 204, 21, 0.1);
    color: #facc15;
    border: 1px solid rgba(250, 204, 21, 0.2);
    margin: 2px 4px 2px 0;
  }
  .ai-score-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 10px 0;
    border-top: 1px solid #22282f;
    margin-top: 12px;
    font-size: 13px;
  }
  .ai-score-val {
    font-size: 18px;
    font-weight: 500;
    color: #4da3ff;
    font-variant-numeric: tabular-nums;
  }
  .ai-actions-list {
    list-style: none;
    padding: 0;
    margin: 0;
  }
  .ai-actions-list li {
    padding: 8px 0;
    border-bottom: 1px solid #22282f;
    font-size: 13px;
    color: #c7ccd5;
  }
  .ai-actions-list li:last-child { border-bottom: none; }
  .ai-actions-list li::before {
    content: "→";
    color: #4da3ff;
    margin-right: 8px;
    font-weight: 500;
  }
  .ai-draft-toggle {
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid #22282f;
  }
  .ai-draft-toggle summary {
    font-size: 12px;
    color: #4da3ff;
    cursor: pointer;
    font-weight: 500;
  }
  .ai-draft-preview {
    margin-top: 10px;
    padding: 12px;
    background: #16191f;
    border: 1px solid #2d3540;
    border-radius: 6px;
    font-size: 13px;
    white-space: pre-wrap;
    color: #c7ccd5;
    line-height: 1.6;
  }

  @media (max-width: 640px) {
    body { padding: 1.5rem 1rem 3rem; }
    .buyer-row { flex-direction: column; gap: 0.5rem; }
    .buyer-row .stats { text-align: left; }
    table.kv td:first-child { width: 120px; }
    .msg.inbound { margin-left: 0; }
    .factor .weight { display: none; }
  }

  .panel input[type=text], .panel input:not([type]), .panel input[type=date],
  .panel select, .panel textarea {
    width: 100%; min-width: 160px; font: inherit; font-size: 14px;
    padding: 0.5rem 0.7rem; background: #161b22; color: #e8eaed;
    border: 1px solid #3a4252; border-radius: 6px;
  }
  .panel input:focus, .panel select:focus, .panel textarea:focus {
    outline: none; border-color: #4da3ff;
  }
  .panel table.kv td:first-child { white-space: nowrap; }
</style>
</head>
<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

<a class="back" href="{{ url_for('queue') }}">← queue</a>

<div class="header">
  <h1>{{ lead.property_address }}</h1>
  <div class="header-meta">
    Score <span class="score-header {{ lead.tier.lower() }}">{{ lead.score | round(0) | int }}%</span>
    {% if lead.archetype %}<span class="dot">·</span> {{ lead.archetype }}{% endif %}
    <span class="dot">·</span> stage <span class="pill {{ lead.stage }}">{{ lead.stage }}</span>
    {% if lead.opted_out %}<span class="dot">·</span> <span class="opted-out">OPTED OUT</span>{% endif %}
  </div>
</div>

{% with messages = get_flashed_messages() %}
  {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
{% endwith %}

<div class="panel">
  <h2>Score breakdown</h2>
  {% for name, f in factors.items() %}
    <div class="factor">
      <div class="name">{{ name }}</div>
      <div class="bar"><div class="fill" style="width: {{ f.score }}%"></div></div>
      <div class="pct">{{ f.score | round(0) | int }}</div>
      <div class="weight">{{ (f.weight * 100) | round(0) | int }}%</div>
    </div>
  {% endfor %}
  {% if ai_score %}
    <div class="ai-score-row">
      <div>
        <span style="color: #8892a0;">AI-adjusted score</span>
        <span class="ai-badge">Claude</span>
      </div>
      <div class="ai-score-val">{{ ai_score.adjusted_total | round(0) | int }}%</div>
    </div>
    {% if ai_score.reasoning %}
      <div class="ai-reasoning">{{ ai_score.reasoning }}</div>
    {% endif %}
    {% if ai_score.flags %}
      <div class="ai-flags">
        {% for flag in ai_score.flags %}<span>{{ flag }}</span>{% endfor %}
      </div>
    {% endif %}
  {% endif %}
</div>

<div class="panel">
  <h2>Details</h2>
  <table class="kv">
    <tr><td>Owner</td><td>{{ lead.owner_name or '—' }}{% if lead.owner_name_2 %} + {{ lead.owner_name_2 }}{% endif %}</td></tr>
    <tr><td>Phone</td><td>{{ lead.owner_phone or '—' }}</td></tr>
    <tr><td>Email</td><td>{{ lead.owner_email or '—' }}</td></tr>
    <tr><td>Mailing</td><td>{{ lead.owner_mailing or '—' }}</td></tr>
    <tr><td>ARV / repair</td><td>${{ '{:,.0f}'.format(lead.estimated_arv or 0) }} / ${{ '{:,.0f}'.format(lead.estimated_repair or 0) }}</td></tr>
    <tr><td>Seller asking</td><td>{% if lead.seller_asking %}${{ '{:,.0f}'.format(lead.seller_asking) }}{% else %}—{% endif %}</td></tr>
    <tr><td>Our offer</td><td>{% if lead.our_offer %}${{ '{:,.0f}'.format(lead.our_offer) }}{% else %}—{% endif %}</td></tr>
    <tr><td>Next action</td><td>{% if lead.next_action_date %}{{ lead.next_action_date }}{% if lead.next_action %} · {{ lead.next_action }}{% endif %}{% else %}—{% endif %}</td></tr>
    <tr><td>Inspection ends</td><td>{{ lead.inspection_deadline or '—' }}</td></tr>
    <tr><td>Closing</td><td>{{ lead.closing_date or '—' }}</td></tr>
    {% if lead.estimated_arv %}<tr><td>70% max price</td><td>${{ '{:,.0f}'.format(0.7 * lead.estimated_arv - (lead.estimated_repair or 0)) }} <span style="color:#5f6977">(before your fee)</span></td></tr>{% endif %}
    <tr><td>Mortgage</td><td>${{ '{:,.0f}'.format(lead.mortgage_balance or 0) }}{% if lead.free_and_clear %} <span class="free-clear">free &amp; clear</span>{% endif %}</td></tr>
    <tr><td>Beds / baths</td><td>{{ lead.bedrooms or '?' }} / {{ lead.bathrooms or '?' }}</td></tr>
    <tr><td>Sqft / year</td><td>{{ lead.square_feet or '?' }} / {{ lead.year_built or '?' }}</td></tr>
    <tr><td>Years owned</td><td>{{ lead.years_owned or '?' }}</td></tr>
    <tr><td>Source list</td><td>{{ lead.source_list or '—' }}</td></tr>
  </table>
</div>

<div class="panel">
  <h2>Edit numbers</h2>
  <form method="post" action="{{ url_for('lead_edit', lead_id=lead.id) }}">
    <table class="kv">
      <tr><td>ARV</td><td><input name="estimated_arv" inputmode="decimal" value="{{ '%.0f' % lead.estimated_arv if lead.estimated_arv else '' }}" placeholder="105000" /></td></tr>
      <tr><td>Repairs</td><td><input name="estimated_repair" inputmode="decimal" value="{{ '%.0f' % lead.estimated_repair if lead.estimated_repair else '' }}" placeholder="37200" /></td></tr>
      <tr><td>Seller asking</td><td><input name="seller_asking" inputmode="decimal" value="{{ '%.0f' % lead.seller_asking if lead.seller_asking else '' }}" /></td></tr>
      <tr><td>Our offer</td><td><input name="our_offer" inputmode="decimal" value="{{ '%.0f' % lead.our_offer if lead.our_offer else '' }}" /></td></tr>
      <tr><td>Next action</td><td><input name="next_action" value="{{ lead.next_action or '' }}" placeholder="call Stanley" /></td></tr>
      <tr><td>Next action date</td><td><input type="date" name="next_action_date" value="{{ lead.next_action_date or '' }}" /></td></tr>
      <tr><td>Inspection ends</td><td><input type="date" name="inspection_deadline" value="{{ lead.inspection_deadline or '' }}" /></td></tr>
      <tr><td>Closing date</td><td><input type="date" name="closing_date" value="{{ lead.closing_date or '' }}" /></td></tr>
      <tr><td>Notes</td><td><textarea name="notes" rows="3" style="width:100%">{{ lead.notes or '' }}</textarea></td></tr>
    </table>
    <button type="submit" class="primary" style="margin-top:10px">Save</button>
  </form>
</div>

<div class="panel">
  <h2>Buyer offers</h2>
  {% if offers %}
  <table class="kv">
    {% for o in offers %}
    <tr>
      <td>{{ o.buyer_name }}</td>
      <td>{% if o.offered_price %}${{ '{:,.0f}'.format(o.offered_price) }}{% if lead.our_offer %} <span style="color:#5f6977">(fee ${{ '{:,.0f}'.format(o.offered_price - lead.our_offer) }})</span>{% endif %}{% else %}no price yet{% endif %}</td>
      <td>
        <form method="post" action="{{ url_for('offer_status', offer_id=o.id) }}" style="display:flex;gap:6px">
          <input type="hidden" name="lead_id" value="{{ lead.id }}" />
          <select name="status" onchange="this.form.submit()">
            {% for s in offer_statuses %}<option value="{{ s }}" {% if s == o.status %}selected{% endif %}>{{ s }}</option>{% endfor %}
          </select>
        </form>
      </td>
    </tr>
    {% endfor %}
  </table>
  {% else %}<p class="hint">No buyer offers logged yet.</p>{% endif %}
  <form method="post" action="{{ url_for('add_offer', lead_id=lead.id) }}" style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap">
    <select name="buyer_id" required>
      <option value="">buyer...</option>
      {% for b in all_buyers %}<option value="{{ b.id }}">{{ b.name }}</option>{% endfor %}
    </select>
    <input name="offered_price" inputmode="decimal" placeholder="price" style="width:110px" />
    <select name="status">{% for s in offer_statuses %}<option value="{{ s }}">{{ s }}</option>{% endfor %}</select>
    <button type="submit" class="primary">Log offer</button>
  </form>
</div>

{% if ai_analysis or ai_actions %}
<div class="panel ai-panel">
  <h2>AI Analysis <span class="ai-badge">Claude</span></h2>
  {% if ai_analysis %}
    <div class="ai-analysis">{{ ai_analysis }}</div>
  {% endif %}
  {% if ai_actions %}
    <h2 style="margin-top: 1.25rem;">Next actions</h2>
    <ul class="ai-actions-list">
      {% for action in ai_actions %}
        <li>{{ action }}</li>
      {% endfor %}
    </ul>
  {% endif %}
</div>
{% endif %}

<div class="panel">
  <h2>Top buyer matches</h2>
  {% for b, rank, reasons in buyer_matches[:5] %}
    <div class="buyer-row">
      <div>
        <b>{{ b.name }}</b> — rank <span class="rank">{{ rank | round(0) | int }}</span>
        <div class="meta-row">{{ reasons | join(' · ') }}</div>
      </div>
      <div class="stats">
        {{ b.deals_closed or 0 }} closed{% if b.avg_actual_discount %} · avg {{ (b.avg_actual_discount * 100) | round(0) | int }}% of ARV{% endif %}
      </div>
    </div>
  {% endfor %}
  {% if not buyer_matches %}
    <div class="empty">No buyers match this lead's buy-box yet.</div>
  {% endif %}
</div>

<div class="panel">
  <h2>Conversation</h2>
  {% for m in messages %}
    <div class="msg {{ m.direction }}">
      <div class="meta-row">{{ m.created_at[:16] }} · {{ '→' if m.direction == 'outbound' else '←' }} {{ m.channel }}{% if m.template_id %} · {{ m.template_id }}{% endif %}</div>
      {% if m.subject %}<div class="subject">{{ m.subject }}</div>{% endif %}
      <div class="body">{{ m.body }}</div>
    </div>
  {% endfor %}
  {% if not messages %}
    <div class="empty">No messages yet.</div>
  {% endif %}
</div>

<div class="panel">
  <h2>Compose outreach</h2>
  {% if lead.opted_out %}
    <div class="warn-banner">This lead opted out. Outbound is blocked.</div>
  {% else %}
    <form method="post" action="{{ url_for('lead_log_message', lead_id=lead.id) }}">
      <div class="template-note">
        Template: <b>{{ draft.template_id }}</b>
        {% if draft.subject %} · subject: <b>{{ draft.subject }}</b>{% endif %}
      </div>
      <input type="hidden" name="template_id" value="{{ draft.template_id }}" />
      {% if draft.subject %}
        <label>Subject</label>
        <input type="text" name="subject" value="{{ draft.subject }}" style="margin-bottom: 10px;" />
      {% endif %}
      <label>Body</label>
      <textarea name="body">{{ draft.body }}</textarea>
      <div class="form-actions">
        <select name="channel">
          <option value="email" {% if lead.owner_email %}selected{% endif %}>Email</option>
          <option value="mail">Mail (mark as sent)</option>
          <option value="call">Call (log as contact)</option>
        </select>
        {% if lead.owner_email and email_available %}
          <label class="send-check">
            <input type="checkbox" name="send_email" value="1" checked />
            Send email now
          </label>
        {% elif not email_available %}
          <span style="font-size: 12px; color: #5f6977;">(Gmail SMTP not configured — log only)</span>
        {% endif %}
        <button class="primary" type="submit">Log outbound</button>
      </div>
      {% if ai_draft %}
        <div class="ai-draft-toggle">
          <details>
            <summary>View AI-personalized version <span class="ai-badge">Claude</span></summary>
            {% if ai_draft.subject %}
              <div style="font-size: 12px; color: #8892a0; margin-top: 10px;">Subject: <b style="color: #e8eaed;">{{ ai_draft.subject }}</b></div>
            {% endif %}
            <div class="ai-draft-preview">{{ ai_draft.body }}</div>
            <div style="font-size: 11px; color: #5f6977; margin-top: 6px;">Copy into the editor above to use this version.</div>
          </details>
        </div>
      {% endif %}
    </form>
  {% endif %}
</div>

<div class="panel">
  <h2>Advance stage</h2>
  <form class="stage-form" method="post" action="{{ url_for('lead_set_stage', lead_id=lead.id) }}">
    <select name="stage">
      {% for s in stages %}
        <option value="{{ s }}" {% if s == lead.stage %}selected{% endif %}>{{ s }}</option>
      {% endfor %}
    </select>
    <button type="submit">Update</button>
  </form>
</div>

</body>
</html>
"""


@app.route("/leads/<lead_id>")
def lead_detail(lead_id):
    conn = get_db()
    lead = db_module.get_lead(conn, lead_id)
    if not lead:
        abort(404)

    lead["tier"] = _tier_letter(lead.get("score") or 0)

    buyers = db_module.list_buyers(conn, zip_code=lead["zip_code"])
    matches = match(lead, buyers)
    messages = db_module.get_messages(conn, lead_id)
    n_buyers = len(matches)
    s = score_lead(lead, matching_buyers=n_buyers)

    draft = compose(
        lead, archetype=lead.get("archetype") or "general",
        channel="email",
        sender_name=SENDER_NAME, sender_phone=SENDER_PHONE,
        business_name=BUSINESS_NAME, business_address=BUSINESS_ADDRESS,
    )

    # AI features
    ai_score = score_lead_ai(lead, s, matching_buyers=n_buyers)
    ai_analysis = analyze_lead(lead, messages, buyer_matches=n_buyers)
    ai_actions = suggest_actions(lead, messages)
    ai_draft = personalize_draft(lead, draft["body"], draft.get("subject"))

    return render_template_string(
        LEAD_TPL, lead=lead, factors=s["factors"], buyer_matches=matches,
        messages=messages, draft=draft,
        stages=db_module.LEAD_STAGES,
        offers=db_module.get_offers_for_lead(conn, lead_id),
        all_buyers=db_module.list_buyers(conn),
        offer_statuses=db_module.OFFER_STATUSES,
        email_available=email_configured(),
        ai_score=ai_score, ai_analysis=ai_analysis,
        ai_actions=ai_actions, ai_draft=ai_draft,
    )


@app.route("/leads/<lead_id>/msg", methods=["POST"])
def lead_log_message(lead_id):
    conn = get_db()
    lead = db_module.get_lead(conn, lead_id)
    if not lead:
        abort(404)
    if lead["opted_out"]:
        flash("lead has opted out — outbound blocked")
        return redirect(url_for("lead_detail", lead_id=lead_id))

    channel = request.form.get("channel", "email")
    body = request.form.get("body", "")
    subject = request.form.get("subject") or None
    template_id = request.form.get("template_id") or None
    send_flag = request.form.get("send_email") == "1"

    # Attempt actual send if requested and configured
    send_note = ""
    if channel == "email" and send_flag and lead.get("owner_email"):
        result = send_email(to=lead["owner_email"], subject=subject or "(no subject)",
                            body=body)
        if result.sent:
            send_note = f" · email sent to {lead['owner_email']}"
        else:
            send_note = f" · SMTP failed: {result.error}"

    db_module.log_message(
        conn, lead_id=lead_id, direction="outbound", channel=channel,
        body=body, subject=subject, template_id=template_id,
    )
    flash(f"logged outbound {channel}{send_note}")
    return redirect(url_for("lead_detail", lead_id=lead_id))


def _money(v):
    """'$105,000' -> 105000.0; blank -> None."""
    v = (v or "").replace("$", "").replace(",", "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return "bad"


@app.route("/leads/<lead_id>/edit", methods=["POST"])
def lead_edit(lead_id):
    conn = get_db()
    if not db_module.get_lead(conn, lead_id):
        abort(404)
    updates = {}
    for field in ("estimated_arv", "estimated_repair", "seller_asking", "our_offer"):
        val = _money(request.form.get(field))
        if val == "bad":
            flash(f"{field.replace('_', ' ')} must be a number, nothing saved")
            return redirect(url_for("lead_detail", lead_id=lead_id))
        updates[field] = val
    for field in ("next_action_date", "inspection_deadline", "closing_date"):
        raw = (request.form.get(field) or "").strip()
        if raw:
            try:
                datetime.date.fromisoformat(raw)
            except ValueError:
                flash(f"{field.replace('_', ' ')} is not a valid date, nothing saved")
                return redirect(url_for("lead_detail", lead_id=lead_id))
        updates[field] = raw or None
    updates["next_action"] = (request.form.get("next_action") or "").strip() or None
    updates["notes"] = (request.form.get("notes") or "").strip() or None
    db_module.update_lead(conn, lead_id, updates)
    flash("saved")
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.route("/leads/<lead_id>/offers", methods=["POST"])
def add_offer(lead_id):
    conn = get_db()
    if not db_module.get_lead(conn, lead_id):
        abort(404)
    buyer_id = request.form.get("buyer_id")
    status = request.form.get("status") or "sent"
    price = _money(request.form.get("offered_price"))
    if not buyer_id or price == "bad" or status not in db_module.OFFER_STATUSES:
        flash("offer not saved: pick a buyer and use a number for the price")
        return redirect(url_for("lead_detail", lead_id=lead_id))
    db_module.create_offer(conn, lead_id=lead_id, buyer_id=buyer_id,
                           offered_price=price, status=status)
    flash("offer logged")
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.route("/offers/<offer_id>/status", methods=["POST"])
def offer_status(offer_id):
    conn = get_db()
    status = request.form.get("status")
    if status not in db_module.OFFER_STATUSES:
        abort(400)
    db_module.set_offer_status(conn, offer_id, status)
    return redirect(url_for("lead_detail", lead_id=request.form.get("lead_id", "")))


_DEALS_BODY = """<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}" class="current">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

<div class="header-row"><h1>Deals</h1><div class="meta">under contract or assigned</div></div>

{% if deals %}
<table>
  <thead><tr><th>Property</th><th>Stage</th><th>Contract</th><th>Best buyer offer</th><th>Projected fee</th><th>Inspection</th><th>Closing</th></tr></thead>
  <tbody>
  {% for d in deals %}
    <tr>
      <td><a href="{{ url_for('lead_detail', lead_id=d.id) }}">{{ d.property_address }}</a></td>
      <td>{{ d.stage }}</td>
      <td>{% if d.our_offer %}${{ '{:,.0f}'.format(d.our_offer) }}{% else %}—{% endif %}</td>
      <td>{% if d.best_offer %}${{ '{:,.0f}'.format(d.best_offer) }}{% else %}—{% endif %}</td>
      <td>{% if d.fee is not none %}${{ '{:,.0f}'.format(d.fee) }}{% else %}—{% endif %}</td>
      <td>{{ d.inspection_label }}</td>
      <td>{{ d.closing_label }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% else %}
<p class="hint">No deals yet. Move a lead to the under_contract stage and it shows up here.</p>
{% endif %}

</body>
</html>
"""



def _days_label(iso):
    if not iso:
        return "—"
    try:
        days = (datetime.date.fromisoformat(iso) - datetime.date.today()).days
    except ValueError:
        return iso
    if days < 0:
        return f"{iso} ({-days}d past)"
    if days == 0:
        return f"{iso} (today)"
    return f"{iso} ({days}d left)"


@app.route("/deals")
def deals_page():
    conn = get_db()
    deals = db_module.list_deals(conn)
    for d in deals:
        d["fee"] = (d["best_offer"] - d["our_offer"]
                    if d.get("best_offer") and d.get("our_offer") else None)
        d["inspection_label"] = _days_label(d.get("inspection_deadline"))
        d["closing_label"] = _days_label(d.get("closing_date"))
    return render_template_string(BUYERS_TPL.split("<body>")[0] + _DEALS_BODY, deals=deals)


_NEWLEAD_BODY = """<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}" class="current">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

{% with messages = get_flashed_messages() %}
  {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
{% endwith %}

<div class="header-row"><h1>Add lead</h1></div>

<form method="post" action="{{ url_for('new_lead') }}" style="max-width:520px;display:grid;gap:10px">
  <input name="property_address" placeholder="Property address (606 Leavert Ave, Memphis, TN 38127)" required />
  <input name="zip_code" placeholder="Zip" />
  <input name="parcel_id" placeholder="Parcel ID" />
  <input name="owner_name" placeholder="Owner name" />
  <input name="owner_phone" placeholder="Owner phone" />
  <input name="owner_email" placeholder="Owner email" />
  <input name="estimated_arv" inputmode="decimal" placeholder="ARV" />
  <input name="estimated_repair" inputmode="decimal" placeholder="Repairs" />
  <input name="seller_asking" inputmode="decimal" placeholder="Seller asking" />
  <input name="our_offer" inputmode="decimal" placeholder="Our offer / contract price" />
  <select name="stage">{% for s in stages %}<option value="{{ s }}">{{ s }}</option>{% endfor %}</select>
  <textarea name="notes" rows="3" placeholder="Notes"></textarea>
  <div><button type="submit" class="primary">Add lead</button></div>
</form>

</body>
</html>
"""



@app.route("/leads/new", methods=["GET", "POST"])
def new_lead():
    conn = get_db()
    if request.method == "POST":
        f = request.form
        address = (f.get("property_address") or "").strip()
        if not address:
            flash("address is required")
            return redirect(url_for("new_lead"))
        data = {"property_address": address, "source_list": "manual"}
        for k in ("zip_code", "parcel_id", "owner_name", "owner_phone",
                  "owner_email", "notes"):
            data[k] = (f.get(k) or "").strip() or None
        for k in ("estimated_arv", "estimated_repair", "seller_asking", "our_offer"):
            v = _money(f.get(k))
            if v == "bad":
                flash(f"{k.replace('_', ' ')} must be a number, nothing saved")
                return redirect(url_for("new_lead"))
            data[k] = v
        stage = f.get("stage")
        data["stage"] = stage if stage in db_module.LEAD_STAGES else "new"
        s = score_lead(data, matching_buyers=0)
        data["score"] = s["total"]
        data["score_confidence"] = s["confidence"]
        lead_id = db_module.insert_lead(conn, data)
        flash("lead added")
        return redirect(url_for("lead_detail", lead_id=lead_id))
    return render_template_string(BUYERS_TPL.split("<body>")[0] + _NEWLEAD_BODY, stages=db_module.LEAD_STAGES)


@app.route("/leads/<lead_id>/stage", methods=["POST"])
def lead_set_stage(lead_id):
    conn = get_db()
    stage = request.form.get("stage")
    if stage not in db_module.LEAD_STAGES:
        abort(400)
    db_module.set_stage(conn, lead_id, stage)
    flash(f"stage → {stage}")
    return redirect(url_for("lead_detail", lead_id=lead_id))


# ---------------------------------------------------------------------------
# Buyers
# ---------------------------------------------------------------------------

BUYERS_TPL = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Buyers — Dahlgren's Real Estate</title>
<style>
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.55;
    color: #c7ccd5;
    background: #16191f;
    max-width: 960px;
    margin: 0 auto;
    padding: 2.25rem 1.5rem 4rem;
    letter-spacing: -0.003em;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }
  a { color: #4da3ff; text-decoration: none; }
  a:hover { color: #66b0ff; text-decoration: underline; }

  h1, h2, h3 { font-weight: 500; margin: 0; color: #e8eaed; }
  h1 { font-size: 24px; letter-spacing: -0.015em; }
  h2 {
    font-size: 11px;
    color: #8892a0;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    font-weight: 500;
    margin-bottom: 0.95rem;
  }

  .site-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 2rem;
    padding-bottom: 1.15rem;
    border-bottom: 1px solid #262d38;
  }
  .site-logo { color: #e8eaed; font-size: 22px; font-weight: 600; text-decoration: none; letter-spacing: 0.2px; }
  nav {
    display: flex;
    gap: 1.75rem;
    font-size: 14px;
  }
  nav a { color: #8892a0; text-decoration: none; }
  nav a:hover { color: #c7ccd5; text-decoration: none; }
  nav a.current { color: #e8eaed; font-weight: 500; }

  .flash {
    background: rgba(77, 163, 255, 0.08);
    border: 1px solid rgba(77, 163, 255, 0.2);
    color: #c7ccd5;
    padding: 0.7rem 1rem;
    border-radius: 6px;
    margin-bottom: 1.25rem;
    font-size: 13px;
  }

  .header-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    margin-bottom: 1.75rem;
  }
  .header-row .meta {
    font-size: 13px;
    color: #5f6977;
    font-variant-numeric: tabular-nums;
  }

  .table-wrap {
    border: 1px solid #262d38;
    border-radius: 8px;
    overflow: hidden;
    background: #1a1f27;
  }
  table { width: 100%; border-collapse: collapse; }
  thead th {
    text-align: left;
    font-size: 10px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: #8892a0;
    padding: 0.75rem 1rem;
    background: #1e242d;
    border-bottom: 1px solid #262d38;
  }
  tbody td {
    padding: 0.95rem 1rem;
    border-bottom: 1px solid #22282f;
    font-size: 14px;
    vertical-align: baseline;
    color: #c7ccd5;
  }
  tbody tr:last-child td { border-bottom: none; }
  tbody tr:hover td { background: #20262f; }
  tbody td b { color: #e8eaed; font-weight: 500; }
  tbody td .sub {
    font-size: 12px;
    color: #5f6977;
    margin-top: 3px;
  }
  .check { color: #4ade80; font-weight: 500; }
  .dash { color: #404855; }
  .tnum { font-variant-numeric: tabular-nums; }

  .panel {
    border: 1px solid #262d38;
    border-radius: 8px;
    padding: 1.35rem 1.5rem;
    margin-top: 2.5rem;
    background: #1a1f27;
  }

  label {
    font-size: 11px;
    color: #8892a0;
    display: block;
    margin-bottom: 5px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    font-weight: 500;
  }
  input, select {
    font-family: inherit;
    font-size: 14px;
    padding: 8px 11px;
    border: 1px solid #2d3540;
    background: #16191f;
    color: #e8eaed;
    border-radius: 6px;
    width: 100%;
    line-height: 1.3;
    transition: border-color 0.15s;
  }
  input:focus, select:focus {
    outline: none;
    border-color: #4da3ff;
    box-shadow: 0 0 0 3px rgba(77, 163, 255, 0.1);
  }
  input::placeholder { color: #5f6977; }
  .row {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 14px;
    margin-bottom: 14px;
  }

  button {
    font-family: inherit;
    font-size: 13px;
    padding: 0.6rem 1.1rem;
    border: 1px solid #3a4252;
    background: #262d38;
    color: #e8eaed;
    border-radius: 6px;
    cursor: pointer;
    line-height: 1.2;
    transition: all 0.15s;
  }
  button:hover { background: #2d3540; border-color: #404855; }
  button.primary {
    background: #4da3ff;
    border-color: #4da3ff;
    color: #0a0d12;
    font-weight: 500;
  }
  button.primary:hover { background: #66b0ff; border-color: #66b0ff; }

  .hint { font-size: 12px; color: #5f6977; }

  @media (max-width: 640px) {
    body { padding: 1.5rem 1rem 3rem; }
    .row { grid-template-columns: 1fr; }
    thead { display: none; }
    tbody tr { display: block; padding: 0.9rem 1rem; border-bottom: 1px solid #22282f; }
    tbody td { display: block; border: none; padding: 2px 0; }
  }
</style>
</head>
<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}">Queue</a>
    <a href="{{ url_for('buyers_page') }}" class="current">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

{% with messages = get_flashed_messages() %}
  {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
{% endwith %}

<div class="header-row">
  <h1>Buyers</h1>
  <div class="meta">{{ buyers | length }} total</div>
</div>

<div class="table-wrap">
  <table>
    <thead>
      <tr>
        <th>Name</th>
        <th>Zips</th>
        <th>ARV range</th>
        <th class="tnum" style="width: 70px;">Closed</th>
        <th style="width: 60px;">POF</th>
      </tr>
    </thead>
    <tbody>
      {% for b in buyers %}
        <tr>
          <td>
            <b>{{ b.name }}</b>
            {% if b.primary_contact %}<div class="sub">{{ b.primary_contact }}{% if b.preferred_channel %} · {{ b.preferred_channel }}{% endif %}</div>{% endif %}
          </td>
          <td>{{ b.zip_codes or '—' }}</td>
          <td class="tnum">${{ '{:,.0f}'.format(b.min_arv or 0) }}–${{ '{:,.0f}'.format(b.max_arv or 0) }}</td>
          <td class="tnum">{{ b.deals_closed or 0 }}</td>
          <td>{% if b.pof_on_file %}<span class="check">✓</span>{% else %}<span class="dash">—</span>{% endif %}</td>
        </tr>
      {% endfor %}
      {% if not buyers %}
        <tr><td colspan="5" style="color: #5f6977; padding: 2.5rem; text-align: center;">
          No buyers yet. Add one below.
        </td></tr>
      {% endif %}
    </tbody>
  </table>
</div>

<div class="panel">
  <h2>Add buyer</h2>
  <form method="post" action="{{ url_for('buyers_page') }}">
    <div class="row">
      <div><label>Name</label><input name="name" required placeholder="Rental Fund LLC" /></div>
      <div><label>Entity type</label><input name="entity_type" value="LLC" /></div>
      <div><label>Primary contact</label><input name="primary_contact" placeholder="Jacob Patel" /></div>
    </div>
    <div class="row">
      <div><label>Email</label><input name="email" type="email" placeholder="jacob@midsouth.com" /></div>
      <div><label>Phone</label><input name="phone" placeholder="(901) 555-1234" /></div>
      <div><label>Preferred channel</label>
        <select name="preferred_channel">
          <option value="email">email</option><option value="call">call</option>
        </select>
      </div>
    </div>
    <div class="row">
      <div><label>Zip codes (comma-separated)</label><input name="zip_codes" placeholder="38127, 38109, 38118" /></div>
      <div><label>ARV min</label><input name="min_arv" type="number" placeholder="55000" /></div>
      <div><label>ARV max</label><input name="max_arv" type="number" placeholder="140000" /></div>
    </div>
    <div class="row">
      <div><label>Max repair % of ARV</label><input name="max_repair_pct" type="number" step="0.05" placeholder="0.30" /></div>
      <div><label>Min beds</label><input name="min_beds" type="number" placeholder="2" /></div>
      <div><label>POF amount</label><input name="pof_amount" type="number" placeholder="400000" /></div>
    </div>
    <button class="primary" type="submit">Add buyer</button>
    <span class="hint" style="margin-left: 1rem;">Fields left blank won't restrict matches.</span>
  </form>
</div>

</body>
</html>
"""


@app.route("/buyers", methods=["GET", "POST"])
def buyers_page():
    conn = get_db()
    if request.method == "POST":
        form = request.form
        data = {
            "name": form["name"],
            "entity_type": form.get("entity_type") or "LLC",
            "primary_contact": form.get("primary_contact") or None,
            "email": form.get("email") or None,
            "phone": form.get("phone") or None,
            "preferred_channel": form.get("preferred_channel") or "email",
            "zip_codes": form.get("zip_codes") or None,
            "min_arv": float(form["min_arv"]) if form.get("min_arv") else None,
            "max_arv": float(form["max_arv"]) if form.get("max_arv") else None,
            "max_repair_pct": (float(form["max_repair_pct"])
                               if form.get("max_repair_pct") else None),
            "min_beds": int(form["min_beds"]) if form.get("min_beds") else None,
            "pof_amount": (float(form["pof_amount"])
                           if form.get("pof_amount") else None),
            "pof_on_file": 1 if form.get("pof_amount") else 0,
        }
        db_module.insert_buyer(conn, data)
        flash(f"added {data['name']}")
        return redirect(url_for("buyers_page"))

    buyers = db_module.list_buyers(conn)
    return render_template_string(BUYERS_TPL, buyers=buyers)


# ---------------------------------------------------------------------------
# Search (addresses and names)
# ---------------------------------------------------------------------------

_SEARCH_BODY = """<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}" class="current">Search</a>
    <a href="{{ url_for('outreach_page') }}">Outreach</a>
  </nav>
</div>

<div class="header-row"><h1>Search</h1></div>

<form method="get" action="{{ url_for('search_page') }}" style="margin-bottom:1.5rem">
  <input type="text" name="q" value="{{ q }}" placeholder="Address, name, phone, or parcel" autofocus style="width:100%;max-width:520px;padding:0.6rem 0.8rem;font-size:14px;background:#161b22;color:#e8eaed;border:1px solid #3a4252;border-radius:6px" />
  <button type="submit" class="primary" style="margin-left:6px">Search</button>
</form>

{% if q %}
  <h2 style="font-size:15px">Leads ({{ leads | length }})</h2>
  {% if leads %}
  <table>
    <thead><tr><th>Address</th><th>Owner</th><th>Phone</th><th>Stage</th></tr></thead>
    <tbody>
    {% for l in leads %}
      <tr>
        <td><a href="{{ url_for('lead_detail', lead_id=l.id) }}">{{ l.property_address }}</a></td>
        <td>{{ l.owner_name or "" }}{% if l.owner_name_2 %} / {{ l.owner_name_2 }}{% endif %}</td>
        <td>{{ l.owner_phone or "" }}</td>
        <td>{{ l.stage or "" }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}<p class="hint">No leads match.</p>{% endif %}

  <h2 style="font-size:15px;margin-top:2rem">Buyers ({{ buyers | length }})</h2>
  {% if buyers %}
  <table>
    <thead><tr><th>Name</th><th>Contact</th><th>Phone</th><th>Email</th></tr></thead>
    <tbody>
    {% for b in buyers %}
      <tr>
        <td>{{ b.name }}</td><td>{{ b.primary_contact or "" }}</td>
        <td>{{ b.phone or "" }}</td><td>{{ b.email or "" }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  {% else %}<p class="hint">No buyers match.</p>{% endif %}
{% endif %}

</body>
</html>
"""

SEARCH_TPL = BUYERS_TPL.split("<body>")[0] + _SEARCH_BODY


@app.route("/search")
def search_page():
    q = (request.args.get("q") or "").strip()
    leads, buyers = [], []
    if q:
        conn = get_db()
        leads = db_module.search_leads(conn, q)
        buyers = db_module.search_buyers(conn, q)
    return render_template_string(SEARCH_TPL, q=q, leads=leads, buyers=buyers)


# ---------------------------------------------------------------------------
# CSV import
# ---------------------------------------------------------------------------

@app.route("/mailed", methods=["POST"])
def mailed():
    conn = get_db()
    f = request.files.get("csv")
    try:
        date = datetime.date.fromisoformat(request.form.get("date", "")).isoformat()
        rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
    except (ValueError, AttributeError):
        flash("Pick a CSV file and a date.")
        return redirect(url_for("queue"))
    marked, missing = db_module.mark_mailed(conn, rows, date)
    note = f"Marked {marked} addresses as mailed."
    if missing:
        note += f" Not found: {', '.join(missing[:10])}" + (f" and {len(missing) - 10} more" if len(missing) > 10 else "")
    flash(note)
    return redirect(url_for("queue", view="reached"))


@app.route("/import", methods=["POST"])
def import_csv():
    conn = get_db()
    f = request.files.get("csv")
    if not f:
        flash("no file")
        return redirect(url_for("queue"))

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(f.filename)[1] or ".csv")
    f.save(tmp.name)
    tmp.close()

    def enrich(lead_dict):
        buyers = db_module.list_buyers(conn, zip_code=lead_dict.get("zip_code"))
        return count_matches(lead_dict, buyers)

    # Temporarily 45 during initial testing — raise to 70 after enrichment screen is built
    result = import_file(conn, tmp.name, score_threshold=45.0,
                         matching_buyers_fn=enrich)
    os.unlink(tmp.name)
    flash(f"imported {result.imported}, rejected {result.rejected} of {result.total}")
    return redirect(url_for("queue"))



# ---------------------------------------------------------------------------
# Skip trace import + email outreach
# ---------------------------------------------------------------------------

import re as _re
import time as _time

_EMAIL_RE = _re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_BATCH = 25


def _first_col(row, names):
    """Return first non-empty value among columns whose header contains any name."""
    for key, val in row.items():
        k = (key or "").lower()
        if any(n in k for n in names) and (val or "").strip():
            yield val.strip()


def _clean_phone(v):
    d = "".join(c for c in v if c.isdigit())
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else ""


def _outreach_candidates(conn):
    rows = conn.execute(
        "SELECT * FROM leads WHERE owner_email IS NOT NULL AND owner_email != ''"
        " AND opted_out = 0 AND stage IN ('new', 'attempted')"
        " AND lower(COALESCE(owner_name, '')) NOT LIKE '%stanley ware%'"
        " AND id NOT IN (SELECT lead_id FROM messages WHERE channel = 'email'"
        " AND direction = 'outbound') ORDER BY score DESC NULLS LAST").fetchall()
    # One email per person: skip an address we already emailed on another house,
    # and keep only the best scoring house per address within the queue.
    emailed = {r[0] for r in conn.execute(
        "SELECT lower(l.owner_email) FROM leads l JOIN messages m ON m.lead_id = l.id"
        " WHERE m.channel = 'email' AND m.direction = 'outbound'"
        " AND l.owner_email IS NOT NULL")}
    out, seen = [], set()
    for r in rows:
        key = (r["owner_email"] or "").strip().lower()
        if key in emailed or key in seen:
            continue
        seen.add(key)
        out.append(dict(r))
    return out


@app.route("/skiptrace", methods=["POST"])
def skiptrace_import():
    conn = get_db()
    f = request.files.get("csv")
    try:
        rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
    except (AttributeError, UnicodeDecodeError):
        flash("Pick a skip trace CSV file.")
        return redirect(url_for("outreach_page"))
    index = {}
    for r in conn.execute("SELECT id, property_address, zip_code, owner_email, owner_phone FROM leads"):
        index.setdefault(db_module._street_key(r["property_address"]), []).append(r)
    updated, emails, phones, missing = 0, 0, 0, []
    for row in rows:
        address = next(_first_col(row, ["property address", "address"]), "")
        if not address:
            continue
        zip_code = next(_first_col(row, ["property zip", "zip"]), "")[:5]
        matches = [r for r in index.get(db_module._street_key(address), [])
                   if not zip_code or not r["zip_code"] or r["zip_code"][:5] == zip_code]
        if not matches:
            missing.append(address)
            continue
        good_emails = [e for e in _first_col(row, ["email"]) if _EMAIL_RE.match(e)]
        good_phones = [p for p in (_clean_phone(v) for v in _first_col(row, ["phone", "mobile", "cell"])) if p]
        for r in matches:
            sets, vals = [], []
            if good_emails and not r["owner_email"]:
                sets.append("owner_email = ?"); vals.append(good_emails[0]); emails += 1
            if good_phones and not r["owner_phone"]:
                sets.append("owner_phone = ?"); vals.append(good_phones[0]); phones += 1
            if sets:
                conn.execute(f"UPDATE leads SET {', '.join(sets)} WHERE id = ?", vals + [r["id"]])
                updated += 1
    conn.commit()
    note = f"Skip trace: updated {updated} leads ({emails} emails, {phones} phones)."
    if missing:
        note += f" Not found: {len(missing)} addresses."
    flash(note)
    return redirect(url_for("outreach_page"))


@app.route("/outreach")
def outreach_page():
    conn = get_db()
    cands = _outreach_candidates(conn)
    for c in cands:
        d = compose(c, archetype=c.get("archetype") or "general", channel="email",
                    sender_name=SENDER_NAME, sender_phone=SENDER_PHONE,
                    business_name=BUSINESS_NAME, business_address=BUSINESS_ADDRESS)
        c["subject"], c["body"] = d["subject"], d["body"]
    return render_template_string(
        BUYERS_TPL.split("<body>")[0] + _OUTREACH_BODY, cands=cands,
        smtp_ok=email_configured(), address_ok=bool(BUSINESS_ADDRESS.strip()),
        max_batch=MAX_BATCH)


@app.route("/outreach/send", methods=["POST"])
def outreach_send():
    conn = get_db()
    if not email_configured():
        flash("Gmail is not set up yet (SMTP_USER and SMTP_PASS).")
        return redirect(url_for("outreach_page"))
    if not BUSINESS_ADDRESS.strip():
        flash("Set BUSINESS_ADDRESS first. Email rules require a real mailing address in every email.")
        return redirect(url_for("outreach_page"))
    ids = request.form.getlist("lead_id")[:MAX_BATCH]
    allowed = {c["id"] for c in _outreach_candidates(conn)}
    sent, failed = 0, []
    for lead_id in ids:
        if lead_id not in allowed:
            continue
        lead = db_module.get_lead(conn, lead_id)
        d = compose(lead, archetype=lead.get("archetype") or "general", channel="email",
                    sender_name=SENDER_NAME, sender_phone=SENDER_PHONE,
                    business_name=BUSINESS_NAME, business_address=BUSINESS_ADDRESS)
        res = send_email(to=lead["owner_email"], subject=d["subject"] or "Your house", body=d["body"])
        if res.sent:
            db_module.log_message(conn, lead_id=lead_id, direction="outbound", channel="email",
                                  body=d["body"], subject=d["subject"], template_id=d["template_id"])
            sent += 1
            _time.sleep(3)
        else:
            failed.append(res.error)
            if "auth" in (res.error or "").lower():
                break
    note = f"Sent {sent} emails."
    if failed:
        note += f" {len(failed)} failed: {failed[0]}"
    flash(note)
    return redirect(url_for("outreach_page"))


_OUTREACH_BODY = """<body>

<div class="site-header">
  <a class="site-logo" href="{{ url_for('queue') }}">Dahlgren's Real Estate</a>
  <nav>
    <a href="{{ url_for('queue') }}">Queue</a>
    <a href="{{ url_for('buyers_page') }}">Buyers</a>
    <a href="{{ url_for('deals_page') }}">Deals</a>
    <a href="{{ url_for('search_page') }}">Search</a>
    <a href="{{ url_for('outreach_page') }}" class="current">Outreach</a>
  </nav>
</div>

{% with messages = get_flashed_messages() %}
  {% for m in messages %}<div class="flash">{{ m }}</div>{% endfor %}
{% endwith %}

<div class="section-divider">
  <h2>1. Import skip trace results</h2>
  <form class="import-form" action="{{ url_for('skiptrace_import') }}" method="post" enctype="multipart/form-data">
    <input type="file" name="csv" accept=".csv" required />
    <button class="primary" type="submit">Import</button>
    <span class="hint">CSV with a property address column and email and phone columns. Matches your leads by address.</span>
  </form>
</div>

<div class="section-divider">
  <h2>2. Review and send ({{ cands|length }} ready)</h2>
  {% if not smtp_ok %}<p class="hint">Gmail is not set up yet, so sending is off. Preview only.</p>{% endif %}
  {% if not address_ok %}<p class="hint">BUSINESS_ADDRESS is empty. Sending is off until you set it.</p>{% endif %}
  <p class="hint">Only leads with an email, not opted out, never emailed. Max {{ max_batch }} per batch. Nothing sends until you press the button.</p>
  <form method="post" action="{{ url_for('outreach_send') }}">
    {% for c in cands %}
      <details style="margin: 0.5rem 0; padding: 0.6rem 0.9rem; background: #1e242d; border: 1px solid #262d38; border-radius: 8px;">
        <summary>
          <input type="checkbox" name="lead_id" value="{{ c.id }}" {% if loop.index <= 10 %}checked{% endif %} />
          {{ c.owner_name or '(no name)' }} · {{ c.property_address }} · {{ c.owner_email }}
        </summary>
        <pre style="white-space: pre-wrap; margin-top: 0.6rem;"><strong>{{ c.subject }}</strong>

{{ c.body }}</pre>
      </details>
    {% endfor %}
    {% if not cands %}<p class="hint">No leads with emails yet. Import a skip trace file above.</p>{% endif %}
    {% if cands and smtp_ok and address_ok %}
      <button class="primary" type="submit" onclick="return confirm('Send the checked emails now?')">Send checked emails</button>
    {% endif %}
  </form>
</div>

</body>
</html>
"""

# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    # LOCAL_RELOAD=1 (set by start_app.command) restarts the app by itself when a file changes
    app.run(host="0.0.0.0", port=port, debug=False,
            use_reloader=os.environ.get("LOCAL_RELOAD") == "1")
