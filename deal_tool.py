"""
deal_tool.py
============

Deal analyzer for wholesalers, plus an AI repair estimate from photos.

  /site/wholesalers   public page "For wholesalers: get ready for your call"
                      (short path /wholesalers on the public domain)
  /deal-analyzer      same tool behind login, photo AI always on
  /website-leads/<id>/repairs   run the photo AI on a seller's uploaded photos

Numbers are rough on purpose. ARV comes from Memphis zip medians unless the
user types in their own comps number. Repairs come from photos (if the AI is
set up) or from a per square foot range by condition.

Env:
  ANTHROPIC_API_KEY   needed for photo review
  DEAL_AI_PUBLIC=1    let the public page use photo review too (costs money
                      per use, so it's off by default)
  DEAL_AI_MODEL       vision model, default claude-sonnet-5-5
"""

from __future__ import annotations

import base64
import io
import json
import os
import re

from flask import request, render_template_string, redirect, abort

import db as db_module

# Rough rehab cost per square foot for Memphis rentals, by condition.
REHAB_PPSF = {
    "ready":    ("Move in ready", 3, 8),
    "light":    ("Light: paint, carpet, small fixes", 12, 22),
    "moderate": ("Moderate: kitchen, bath, flooring", 25, 40),
    "heavy":    ("Heavy: roof, HVAC, foundation, water damage", 45, 65),
    "gut":      ("Full gut", 70, 95),
}

# The zip medians are as-is values on mostly distressed houses, so a fixed up
# house sells for more. This bumps them toward an after repair value.
ARV_BUMP = (1.35, 1.65)

MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MAX_AI_PHOTOS = 8
MAX_BYTES = 4_500_000


def _num(v, cast=float):
    try:
        return cast(str(v).replace(",", "").replace("$", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _round(x, to=500):
    return int(round(x / to) * to)


# ---------------------------------------------------------------------------
# Photo review
# ---------------------------------------------------------------------------

def _shrink(data: bytes, ext: str):
    """Make big photos small enough to send. Needs Pillow; skips if missing."""
    if len(data) <= MAX_BYTES:
        return data, MEDIA[ext]
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((1600, 1600))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return None, None


PROMPT = """You are helping a real estate wholesaler in Memphis, TN estimate repairs from photos
of a house. {context}

Look at every photo. List the repairs a typical Memphis rental rehab would need, based only on
what you can actually see. Use rough Memphis contractor pricing for investor grade work
(builder grade finishes, not luxury).

Reply with JSON only, in this shape:
{{"items":[{{"area":"Kitchen","issue":"Dated cabinets and counters, missing range","low":4000,"high":7000}}],
 "condition":"one of: ready, light, moderate, heavy, gut",
 "cant_see":["things that matter but photos can't show, like roof, foundation, sewer line, electrical panel"],
 "summary":"two plain sentences a seller could understand"}}"""


def review_photos(files: list[tuple[str, bytes]], context: str = "") -> dict:
    """files: list of (filename, bytes). Returns {items, condition, cant_see, summary} or {error}."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return {"error": "Photo review isn't set up yet (no ANTHROPIC_API_KEY)."}
    blocks, skipped = [], 0
    for name, data in files[:MAX_AI_PHOTOS]:
        ext = os.path.splitext(name)[1].lower()
        if ext not in MEDIA:
            skipped += 1
            continue
        data, media = _shrink(data, ext)
        if not data:
            skipped += 1
            continue
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media,
                                                   "data": base64.b64encode(data).decode()}})
    if not blocks:
        return {"error": "No photos I could read. Use JPG, PNG or WEBP (iPhone HEIC photos need to be exported as JPG)."}
    blocks.append({"type": "text", "text": PROMPT.format(context=context)})
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=key)
        msg = client.messages.create(
            model=os.environ.get("DEAL_AI_MODEL", "claude-sonnet-5-5"),
            max_tokens=1500,
            messages=[{"role": "user", "content": blocks}],
        )
        text = "".join(getattr(b, "text", "") for b in msg.content)
        m = re.search(r"\{.*\}", text, re.S)
        out = json.loads(m.group(0))
        items = []
        for it in out.get("items", []):
            lo, hi = _num(it.get("low")), _num(it.get("high"))
            if lo is None or hi is None:
                continue
            items.append({"area": str(it.get("area", ""))[:40], "issue": str(it.get("issue", ""))[:200],
                          "low": int(lo), "high": int(max(hi, lo))})
        out["items"] = items
        out["low"] = sum(i["low"] for i in items)
        out["high"] = sum(i["high"] for i in items)
        out["skipped"] = skipped
        out["used"] = len(blocks) - 1
        return out
    except Exception as e:  # never break the page over the AI
        return {"error": f"Photo review didn't work this time ({type(e).__name__}). The condition estimate is used instead."}


# ---------------------------------------------------------------------------
# The math
# ---------------------------------------------------------------------------

def analyze(form, photo_review: dict | None, ppsf_table: dict) -> dict:
    zip_code = (form.get("zip") or "").strip()[:5]
    sqft = _num(form.get("sqft"), int) or 0
    condition = form.get("condition") or "moderate"
    pct = (_num(form.get("pct")) or 70) / 100
    fee = _num(form.get("fee")) or 10000
    own_arv = _num(form.get("arv"))
    own_repairs = _num(form.get("repairs_override"))

    notes = []
    # ARV
    if own_arv:
        arv_lo = arv_hi = own_arv
        arv_src = "your comps"
    elif zip_code in ppsf_table and sqft:
        base = ppsf_table[zip_code] * sqft
        arv_lo, arv_hi = _round(base * ARV_BUMP[0], 1000), _round(base * ARV_BUMP[1], 1000)
        arv_src = f"{zip_code} median ${ppsf_table[zip_code]}/sqft, bumped for a fixed up house"
        notes.append("ARV is a rough zip code estimate. Pull 3 sold comps within half a mile from the last 6 months and type that number in for a real answer.")
    else:
        return {"error": "Give me a Memphis zip code I have data for and the square feet, or type in your own ARV."}

    # Repairs
    if own_repairs:
        rep_lo = rep_hi = own_repairs
        rep_src = "your number"
    elif photo_review and not photo_review.get("error") and photo_review.get("items"):
        rep_lo, rep_hi = photo_review["low"], photo_review["high"]
        rep_src = f"photo review of {photo_review.get('used')} photos"
        notes.append("Photo estimates can't see the roof, foundation, sewer line or electrical. Add a cushion until you walk it.")
    elif sqft:
        c = REHAB_PPSF.get(condition, REHAB_PPSF["moderate"])
        rep_lo, rep_hi = _round(c[1] * sqft), _round(c[2] * sqft)
        rep_src = f"{c[0].split(':')[0]} rehab at ${c[1]} to ${c[2]}/sqft"
    else:
        rep_lo = rep_hi = 0
        rep_src = "none given"

    # Buyer's max = ARV x pct - repairs. Your max to the seller = that minus your fee.
    buyer_max_lo = arv_lo * pct - rep_hi       # conservative: low ARV, high repairs
    buyer_max_hi = arv_hi * pct - rep_lo
    seller_max_lo = _round(buyer_max_lo - fee, 1000)
    seller_max_hi = _round(buyer_max_hi - fee, 1000)
    opening = _round(seller_max_lo * 0.88, 1000)

    if seller_max_hi <= 0:
        notes.append("The numbers don't work at this price. Either the repairs are too big for the ARV, or this one isn't a wholesale deal.")

    return {
        "address": form.get("address") or "", "zip": zip_code, "sqft": sqft,
        "arv": (int(arv_lo), int(arv_hi)), "arv_src": arv_src,
        "repairs": (int(rep_lo), int(rep_hi)), "rep_src": rep_src,
        "pct": int(pct * 100), "fee": int(fee),
        "buyer_max": (_round(buyer_max_lo, 1000), _round(buyer_max_hi, 1000)),
        "seller_max": (seller_max_lo, seller_max_hi),
        "opening": max(opening, 0),
        "notes": notes,
        "occupancy": form.get("occupancy") or "",
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

PAGE = """
<section style="padding-top:48px">
 <div class="wrap" style="max-width:860px">
  <div class="eyebrow">For wholesalers</div>
  <h1 style="font-size:clamp(32px,5vw,56px)">Get ready for your call.</h1>
  <p class="muted" style="font-size:18px">Put in the house, get a rough ARV, a repair budget, your max offer and a call sheet
  in under a minute. Built for Memphis. {% if ai_on %}Drop in interior photos and it'll read them for repairs.{% endif %}</p>

  {% if r and r.error %}<div class="card" style="border-color:#c9784a;color:#8a3d18;margin:18px 0">{{ r.error }}</div>{% endif %}

  {% if r and not r.error %}
  <div class="card" id="results" style="margin:26px 0">
    <div class="eyebrow">{{ r.address or 'Your deal' }}{% if r.zip %} · {{ r.zip }}{% endif %}</div>
    <div class="row3" style="margin-top:18px">
      <div><div class="note">ARV</div><div class="big">${{ "{:,}".format(r.arv[0]) }}{% if r.arv[1] != r.arv[0] %}<span> to ${{ "{:,}".format(r.arv[1]) }}</span>{% endif %}</div><div class="note">{{ r.arv_src }}</div></div>
      <div><div class="note">Repairs</div><div class="big">${{ "{:,}".format(r.repairs[0]) }}{% if r.repairs[1] != r.repairs[0] %}<span> to ${{ "{:,}".format(r.repairs[1]) }}</span>{% endif %}</div><div class="note">{{ r.rep_src }}</div></div>
      <div><div class="note">Cash buyer pays up to</div><div class="big">${{ "{:,}".format(r.buyer_max[0]) }}<span> to ${{ "{:,}".format(r.buyer_max[1]) }}</span></div><div class="note">{{ r.pct }}% of ARV minus repairs</div></div>
    </div>
    <div style="border-top:1px solid var(--line);margin-top:26px;padding-top:22px" class="row2">
      <div><div class="note">Your max offer to the seller</div>
        <div class="big" style="color:var(--green)">${{ "{:,}".format(r.seller_max[0]) }}<span> to ${{ "{:,}".format(r.seller_max[1]) }}</span></div>
        <div class="note">After your ${{ "{:,}".format(r.fee) }} fee. Stay near the low end until you've walked it.</div></div>
      <div><div class="note">Opening number</div>
        <div class="big">${{ "{:,}".format(r.opening) }}</div>
        <div class="note">Leaves you room to come up and still close.</div></div>
    </div>
    {% if pr and pr.items %}
    <div style="border-top:1px solid var(--line);margin-top:26px;padding-top:22px">
      <div class="eyebrow">What the photos show</div>
      <p class="muted">{{ pr.summary }}</p>
      <table class="tbl">{% for i in pr["items"] %}<tr><td><b>{{ i.area }}</b><br><span class="note">{{ i.issue }}</span></td>
        <td style="text-align:right;white-space:nowrap">${{ "{:,}".format(i.low) }} to ${{ "{:,}".format(i.high) }}</td></tr>{% endfor %}</table>
      {% if pr.cant_see %}<p class="note">Photos can't show: {{ pr.cant_see|join(', ') }}.</p>{% endif %}
    </div>
    {% elif pr and pr.error %}<p class="note" style="margin-top:18px">{{ pr.error }}</p>{% endif %}
    {% for n in r.notes %}<p class="note" style="margin-top:10px">{{ n }}</p>{% endfor %}

    <div style="border-top:1px solid var(--line);margin-top:26px;padding-top:22px">
      <div class="eyebrow">Your call sheet</div>
      <ol class="callsheet">
        <li><b>Open easy.</b> "Hey, this is ___ , I'm calling about the house on {{ r.address or 'your street' }}. Is now an okay time?"</li>
        <li><b>Why sell, why now?</b> "What's got you thinking about selling?" Then stop talking. The reason is the deal.</li>
        <li><b>Timeline.</b> "If everything lined up, when would you want to be done with it?"</li>
        <li><b>Condition.</b> Roof age, HVAC age, any water, any foundation cracks, anything that doesn't work.{% if pr and pr.cant_see %} Ask about: {{ pr.cant_see|join(', ') }}.{% endif %}</li>
        <li><b>Who's in it.</b> {% if r.occupancy %}They said: {{ r.occupancy }}. {% endif %}Tenants? Leases? Rent paid up? Stuff left behind?</li>
        <li><b>What's owed.</b> "Is there a mortgage, back taxes or any liens on it?" Owed more than ${{ "{:,}".format(r.seller_max[1]) }} means it probably won't work.</li>
        <li><b>Their number.</b> "If you had a number in mind, what would it be?" Let them go first.</li>
        <li><b>Your number.</b> Start around ${{ "{:,}".format(r.opening) }}. Don't go past ${{ "{:,}".format(r.seller_max[0]) }} without seeing it.</li>
        <li><b>Be straight about how it works.</b> In Tennessee, if you plan to assign the contract you have to tell the seller in writing. Say it on the call too.</li>
        <li><b>Next step.</b> Book the walkthrough before you hang up.</li>
      </ol>
    </div>
    <p class="note">Rough numbers for planning, not an appraisal. Always check comps and walk the house before you sign anything.</p>
  </div>
  {% endif %}

  <form class="card" method="post" enctype="multipart/form-data" style="margin-top:22px">
    <input class="hp" type="text" name="website" tabindex="-1" autocomplete="off">
    <label for="address">Property address</label>
    <input id="address" name="address" placeholder="1234 Main St" value="{{ f.address }}">
    <div class="row3">
      <div><label for="zip">Zip code</label><input id="zip" name="zip" inputmode="numeric" maxlength="5" required value="{{ f.zip }}"></div>
      <div><label for="sqft">Square feet</label><input id="sqft" name="sqft" inputmode="numeric" value="{{ f.sqft }}"></div>
      <div><label for="occupancy">Occupied?</label>
        <select id="occupancy" name="occupancy">{% for o in ['Vacant','Owner lives there','Tenants','Not sure'] %}<option {% if f.occupancy == o %}selected{% endif %}>{{ o }}</option>{% endfor %}</select></div>
    </div>
    <label for="condition">Condition</label>
    <select id="condition" name="condition">{% for k, c in rehab.items() %}<option value="{{ k }}" {% if (f.condition or 'moderate') == k %}selected{% endif %}>{{ c[0] }}</option>{% endfor %}</select>
    {% if ai_on %}
    <label for="photos">Interior photos (optional, up to 8, JPG or PNG)</label>
    <input id="photos" name="photos" type="file" accept="image/jpeg,image/png,image/webp" multiple>
    {% endif %}
    <details style="margin-top:22px"><summary class="note" style="cursor:pointer">Your own numbers (optional)</summary>
      <div class="row2">
        <div><label for="arv">ARV from your comps</label><input id="arv" name="arv" inputmode="numeric" placeholder="135,000" value="{{ f.arv }}"></div>
        <div><label for="repairs_override">Your repair number</label><input id="repairs_override" name="repairs_override" inputmode="numeric" value="{{ f.repairs_override }}"></div>
      </div>
      <div class="row2">
        <div><label for="pct">Buyer % of ARV</label><input id="pct" name="pct" inputmode="numeric" value="{{ f.pct or 70 }}"></div>
        <div><label for="fee">Your assignment fee</label><input id="fee" name="fee" inputmode="numeric" value="{{ f.fee or '10,000' }}"></div>
      </div>
    </details>
    <button class="btn" type="submit" style="width:100%;margin-top:26px">Run the numbers</button>
  </form>

  <div class="card" style="margin-top:26px;text-align:center">
    <div class="eyebrow">Got a Memphis deal?</div>
    <p class="muted" style="margin:10px 0 18px">I'll JV with you or send it to my buyers list. Text me the address.</p>
    <a class="btn ghost" href="sms:{{ phone }}">Text Isaac</a> <a class="btn ghost" href="{{ link('join') }}">Join the buyers list</a>
  </div>
 </div>
</section>
<style>
 .big{font:400 clamp(26px,3.4vw,38px)/1.1 var(--serif);margin:6px 0}
 .big span{font-size:.6em;color:var(--muted)}
 #results .row3>div,#results .row2>div{margin-bottom:18px}
 .tbl{width:100%;border-collapse:collapse;margin-top:10px}.tbl td{border-top:1px solid var(--line);padding:10px 0;vertical-align:top}
 .callsheet{padding-left:20px}.callsheet li{margin:0 0 10px}
 details summary{letter-spacing:2px;text-transform:uppercase}
</style>
<script>if(document.getElementById('results'))document.getElementById('results').scrollIntoView({behavior:'smooth'});</script>
"""


def register(bp, render, ppsf_table, link_fn, upload_dir_fn):
    """Attach routes to the public blueprint. render = public._render."""

    def run(ai_allowed: bool):
        f = request.form if request.method == "POST" else {}
        fv = {k: f.get(k, "") for k in ["address", "zip", "sqft", "occupancy", "condition",
                                         "arv", "repairs_override", "pct", "fee"]}
        ai_on = ai_allowed and bool(os.environ.get("ANTHROPIC_API_KEY"))
        r = pr = None
        if request.method == "POST" and not f.get("website"):
            if ai_on:
                files = [(x.filename, x.read()) for x in request.files.getlist("photos") if x and x.filename]
                if files:
                    pr = review_photos(files, f"Address: {fv['address']} {fv['zip']}. About {fv['sqft'] or '?'} sqft.")
            r = analyze(f, pr, ppsf_table)
        return render("For wholesalers: get ready for your call", PAGE, r=r, pr=pr, f=fv,
                      rehab=REHAB_PPSF, ai_on=ai_on)

    @bp.route("/site/wholesalers", methods=["GET", "POST"])
    def wholesalers():
        return run(os.environ.get("DEAL_AI_PUBLIC") == "1")

    @bp.route("/deal-analyzer", methods=["GET", "POST"])
    def deal_analyzer():          # behind login, so photo review is always allowed
        return run(True)

    @bp.route("/website-leads/<lead_id>/repairs", methods=["POST"])
    def lead_repairs(lead_id):    # behind login
        if "/" in lead_id or ".." in lead_id:
            abort(404)
        folder = os.path.join(upload_dir_fn(), lead_id)
        files = []
        if os.path.isdir(folder):
            for n in sorted(os.listdir(folder)):
                with open(os.path.join(folder, n), "rb") as fh:
                    files.append((n, fh.read()))
        conn = db_module.connect(os.environ.get("DB_PATH", "wholesale.db"))
        db_module.init_schema(conn)
        lead = db_module.get_lead(conn, lead_id)
        if not lead:
            abort(404)
        pr = review_photos(files, f"Address: {lead.get('property_address')}. About {lead.get('square_feet') or '?'} sqft. Seller notes: {lead.get('notes') or ''}")
        if pr.get("error"):
            add = f"\n\nPHOTO REPAIR REVIEW: {pr['error']}"
        else:
            lines = [f"- {i['area']}: {i['issue']} (${i['low']:,} to ${i['high']:,})" for i in pr["items"]]
            add = ("\n\nPHOTO REPAIR REVIEW (rough)\n" + "\n".join(lines) +
                   f"\nTotal: ${pr['low']:,} to ${pr['high']:,}. Looks like: {pr.get('condition', '?')}"
                   f"\nCan't see: {', '.join(pr.get('cant_see') or [])}\n{pr.get('summary', '')}")
        db_module.update_lead(conn, lead_id, {"notes": (lead.get("notes") or "") + add})
        return redirect("/website-leads")

    return wholesalers
