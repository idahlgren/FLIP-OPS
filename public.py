"""
public.py
=========

The public website for Dahlgren's Real Estate:

  /site/            home page
  /site/offer       "What's my house worth?" form (photos + details)
  /site/join        cash buyers list sign-up
  /site/thanks      confirmation page

These pages skip the Basic Auth that protects the rest of the app.

If the request comes in on one of PUBLIC_HOSTS (env var, comma separated,
e.g. "dahlgrensrealestate.com,www.dahlgrensrealestate.com"), the short
paths "/", "/offer", "/join" and "/thanks" serve these pages too, and every
internal page (the lead queue, buyers, imports) returns 404 on that host.
The internal tool stays on the Railway domain, behind Basic Auth.

Seller submissions are saved as new leads (source_list "Website", stage
"new") so they show up in the queue. Photos are saved next to the database
in an "uploads" folder (on Railway that is the /data volume).
Internal list with photos: /website-leads (behind Basic Auth).

If NOTIFY_EMAIL and RESEND_API_KEY (or SMTP) are set, Isaac gets an email for
each submission.
"""

from __future__ import annotations

import json
import os
import urllib.request
import uuid
from flask import (Blueprint, request, redirect, abort, render_template_string,
                   send_from_directory, url_for, jsonify, current_app)
from markupsafe import escape

import db as db_module

bp = Blueprint("public", __name__)

PUBLIC_PREFIXES = ("/site", "/static/site")
PUBLIC_SHORT_PATHS = {"/": "home", "/offer": "offer", "/join": "join",
                      "/thanks": "thanks", "/stuck": "stuck"}

PHONE = os.environ.get("SENDER_PHONE", "(901) 602-2144")
ADDRESS = os.environ.get("PUBLIC_ADDRESS", "Dahlgren's Real Estate LLC, c/o Registered Agents Inc, 116 Agnes Rd Ste 200, Knoxville, TN 37919")
EMAIL = os.environ.get("PUBLIC_EMAIL", "idahlgren@dahlgrensrealestate.com")
SHOW_ESTIMATE = os.environ.get("SHOW_ESTIMATE", "1") != "0"
MAX_PHOTOS = 8
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}

# Median estimated value per square foot by Memphis zip code, worked out from
# Isaac's PropStream exports (single family and duplexes, Dec 2026). These are
# as-is estimates for mostly distressed properties, so they run low. Rough on
# purpose: the page shows a range, never a firm offer.
PPSF = {"38104": 168, "38105": 96, "38106": 75, "38107": 93, "38108": 88,
        "38109": 91, "38111": 109, "38112": 114, "38114": 89, "38115": 108,
        "38116": 102, "38117": 174, "38118": 101, "38119": 136, "38120": 180,
        "38122": 108, "38125": 128, "38126": 63, "38127": 90, "38128": 100,
        "38133": 162, "38134": 121, "38135": 128, "38141": 120}

# Share of estimated value a cash offer typically lands in, by condition.
# Rough starting numbers; tune these as real deals come in.
CONDITION_RANGES = {
    "ready":    ("Move in ready", 0.75, 0.85),
    "light":    ("Needs light work (paint, carpet, small fixes)", 0.65, 0.78),
    "moderate": ("Needs moderate work (kitchen, bath, flooring)", 0.55, 0.70),
    "heavy":    ("Needs major work (roof, HVAC, foundation, water damage)", 0.45, 0.60),
    "gut":      ("Needs everything, or it isn't livable", 0.35, 0.50),
}


def _public_hosts() -> set[str]:
    raw = os.environ.get("PUBLIC_HOSTS", "")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _host() -> str:
    return (request.host or "").split(":")[0].lower()


def is_public_request() -> bool:
    """True for pages anyone may see without logging in."""
    if request.path.startswith(PUBLIC_PREFIXES):
        return True
    return _host() in _public_hosts()


def public_host_router():
    """On the public domain, serve the site and hide the internal tool."""
    if _host() not in _public_hosts():
        return None
    path = request.path.rstrip("/") or "/"
    if path in PUBLIC_SHORT_PATHS:
        return VIEWS[PUBLIC_SHORT_PATHS[path]]()
    if request.path.startswith(PUBLIC_PREFIXES) or request.path.startswith("/static/"):
        return None
    abort(404)


def _upload_dir() -> str:
    db_path = os.environ.get("DB_PATH", "wholesale.db")
    base = os.path.dirname(os.path.abspath(db_path))
    d = os.path.join(base, "uploads")
    os.makedirs(d, exist_ok=True)
    return d


def _link(name: str) -> str:
    """Short link on the public domain, /site/... everywhere else."""
    if _host() in _public_hosts():
        return {"home": "/", "offer": "/offer", "join": "/join",
                "thanks": "/thanks", "stuck": "/stuck", "wholesalers": "/wholesalers"}[name]
    return {"home": "/site/", "offer": "/site/offer", "join": "/site/join",
            "thanks": "/site/thanks", "stuck": "/site/stuck", "wholesalers": "/site/wholesalers"}[name]


def _has_photo_of_isaac() -> bool:
    return os.path.exists(os.path.join(os.path.dirname(__file__),
                                       "static", "site", "isaac.jpg"))


def estimate_range(zip_code: str, sqft: int, condition: str):
    ppsf = PPSF.get((zip_code or "").strip()[:5])
    cond = CONDITION_RANGES.get(condition)
    if not ppsf or not cond or not sqft or sqft < 300 or sqft > 8000:
        return None
    value = ppsf * sqft
    low = max(10000, round(value * cond[1] / 1000) * 1000)
    high = max(low + 5000, round(value * cond[2] / 1000) * 1000)
    return low, high


def _notify(subject: str, body: str):
    """Email Isaac about a website submission. Uses Resend (HTTPS) when
    RESEND_API_KEY is set, because Railway blocks SMTP below the Pro plan."""
    to = os.environ.get("NOTIFY_EMAIL", "").strip()
    if not to:
        print("lead alert skipped: NOTIFY_EMAIL not set", flush=True)
        return
    try:
        key = os.environ.get("RESEND_API_KEY", "").strip()
        if key:
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=json.dumps({
                    "from": os.environ.get("NOTIFY_FROM", "").strip()
                            or "Dahlgren's Real Estate <onboarding@resend.dev>",
                    "to": [to], "subject": " ".join(subject.split()), "text": body,
                }).encode(),
                headers={"Authorization": f"Bearer {key}",
                         "Content-Type": "application/json",
                         "User-Agent": "dahlgrens-website/1.0"},
            )
            with urllib.request.urlopen(req, timeout=10):
                print("lead alert sent", flush=True)
            return
        from email_sender import send_email, is_configured
        if not is_configured():
            print("lead alert skipped: no email service set up", flush=True)
            return
        send_email(to=to, subject=subject, body=body)
    except Exception as e:  # never break the seller's submission over an email problem
        print(f"lead alert failed: {type(e).__name__} {getattr(e, 'code', '')}", flush=True)


# ---------------------------------------------------------------------------
# Page shell
# ---------------------------------------------------------------------------

BASE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} | Dahlgren's Real Estate</title>
<meta name="description" content="Dahlgren's Real Estate connects Memphis homeowners with cash buyers. Sell as is, no repairs, no agent fees, and you pick the closing date.">
<style>
  :root{
    --cream:#f3eee6; --paper:#faf7f2; --walnut:#134925; --walnut-2:#1d5c33; --green:#134925; --green-2:#1f6339; --green-deep:#0d3a1c;
    --brass:#134925; --mustard:#b08a5a; --sage:#6f7f62; --ink:#1f2620; --muted:#6e655c; --line:#ddd5c9;
    --serif:Didot,"Bodoni 72","Bodoni MT","Playfair Display",Georgia,serif;
  }
  *{box-sizing:border-box}
  html{scroll-behavior:smooth}
  body{margin:0;background:var(--cream);color:var(--ink);
       font:16px/1.7 "Helvetica Neue",Helvetica,Arial,sans-serif;font-weight:300;-webkit-font-smoothing:antialiased}
  h1,h2,h3{font-family:var(--serif);color:var(--ink);line-height:1.05;margin:0 0 .5em;font-weight:400;letter-spacing:-.5px}
  h1{font-size:clamp(44px,7vw,96px)}
  h2{font-size:clamp(32px,4.4vw,56px)}
  h3{font-size:22px;letter-spacing:0}
  a{color:inherit}
  .wrap{max-width:1180px;margin:0 auto;padding:0 28px}
  header.top{position:absolute;top:0;left:0;right:0;z-index:5;color:#fff}
  header.top .wrap{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;height:84px}
  header.top .brand{text-align:center}
  header.top nav{display:flex;align-items:center}
  header.top nav.left a{margin:0 28px 0 0}
  nav a{white-space:nowrap}
  @media(max-width:1020px){header.top nav.left{display:none}}
  .announce{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  @media(max-width:760px){header.top .brand{font-size:14px;letter-spacing:2.5px;white-space:nowrap;text-align:left}
    header.top .brand small{display:none} header.top nav.right{display:none}
    header.top .wrap{grid-template-columns:1fr}
    .hero .wrap{padding-top:120px} nav a.cta{padding:10px 12px;font-size:10px;letter-spacing:2px}
    header.top .wrap{height:72px} .hero .wrap{padding-bottom:64px} .hero{min-height:92vh}}
  header.top nav.right{justify-content:flex-end}
  .announce{background:var(--green-deep);color:#e6dfd2;text-align:center;font:500 10px/1 "Helvetica Neue",Arial;letter-spacing:3px;
            text-transform:uppercase;padding:11px 16px;position:relative;z-index:6}
  body.home header.top{top:33px}
  .band{display:grid;grid-template-columns:1fr 1fr;min-height:620px}
  .band .img{background:linear-gradient(135deg,#1f6339,#0d3a1c);position:relative;overflow:hidden;background-size:cover;background-position:center}
  .band .img svg{position:absolute;inset:12%;width:76%;height:76%;opacity:.28}
  .band .txt{display:flex;flex-direction:column;justify-content:center;padding:90px 8vw}
  .band.flip .img{order:2}
  .band.noimg{grid-template-columns:1fr;min-height:0}
  .band.noimg .img{display:none}
  .band.noimg .txt{padding:96px max(8vw,calc((100% - 820px)/2))}
  @media(max-width:860px){.band{grid-template-columns:1fr}.band .img{min-height:320px}.band.flip .img{order:0}}
  .quote{text-align:center;max-width:860px;margin:0 auto;font:italic 400 clamp(28px,3.6vw,44px)/1.25 var(--serif)}
  .brand{font-family:var(--serif);font-size:20px;text-decoration:none;letter-spacing:4px;text-transform:uppercase;color:#fff}
  .brand small{display:block;font:500 10px/1 "Helvetica Neue",Arial,sans-serif;letter-spacing:4px;text-transform:uppercase;opacity:.6;margin-top:6px}
  nav a{margin-left:28px;text-decoration:none;font-size:11px;letter-spacing:3px;text-transform:uppercase;color:#fff;opacity:.85}
  nav a:hover{opacity:1}
  nav a.cta{border:1px solid #fff;padding:11px 18px;opacity:1}
  @media(max-width:760px){nav a:not(.cta){display:none}}
  body.light header.top{position:static;color:var(--ink);border-bottom:1px solid var(--line);background:var(--cream)}
  body.light .brand, body.light nav a{color:var(--ink)}
  body.light nav a.cta{border-color:var(--green);color:var(--green)}
  .btn{display:inline-block;background:var(--green);color:#f3eee6;text-decoration:none;padding:18px 30px;border:1px solid var(--green);
       font:500 11px/1 "Helvetica Neue",Arial,sans-serif;letter-spacing:3px;text-transform:uppercase;cursor:pointer;transition:all .25s}
  .btn:hover{background:transparent;color:var(--green)}
  .btn.ghost{background:transparent;color:var(--green)}
  .btn.ghost:hover{background:var(--green);color:#f3eee6}
  .btn.yellow,.btn.light{background:#f3eee6;color:var(--green);border-color:#f3eee6}
  .btn.yellow:hover,.btn.light:hover{background:transparent;color:#fff}
  .btn.outline-light{background:transparent;color:#fff;border-color:rgba(255,255,255,.7)}
  .btn.outline-light:hover{background:#f3eee6;color:var(--green)}
  .sticker,.eyebrow{display:inline-block;font:500 11px/1 "Helvetica Neue",Arial,sans-serif;letter-spacing:4px;text-transform:uppercase;color:var(--muted)}
  .hl{font-style:italic}
  .bleep{background:currentColor;border-radius:1px;padding:0 .05em;user-select:none}
  section{padding:120px 0}
  .dark{background:var(--green);color:#e9e5dc}
  .dark h2,.dark h3{color:#fff}
  .dark .muted,.dark .sticker{color:#b7c4b5}
  .card{background:var(--paper);border:1px solid var(--line);padding:36px}
  .grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:0;border-top:1px solid var(--line)}
  .grid3 .card{border:0;border-right:1px solid var(--line);background:transparent;padding:40px 32px 0 0}
  .grid3 .card:last-child{border-right:0}
  .grid3 .card + .card{padding-left:32px}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:72px;align-items:center}
  @media(max-width:860px){.grid3,.grid2{grid-template-columns:1fr;gap:36px}.grid3 .card{border-right:0;padding-left:0!important}}
  footer{background:var(--green-deep);color:#c3ccc0;padding:64px 0;font-size:13px;letter-spacing:.3px}
  footer a{color:#fff}
  .muted{color:var(--muted)}
  label{display:block;font:500 11px/1.4 "Helvetica Neue",Arial,sans-serif;letter-spacing:2.5px;text-transform:uppercase;margin:26px 0 10px;color:var(--ink)}
  input,select,textarea{width:100%;padding:12px 0;border:0;border-bottom:1px solid #bdbdb8;border-radius:0;
       background:transparent;font:300 17px "Helvetica Neue",Arial,sans-serif;color:var(--ink)}
  select{appearance:none;-webkit-appearance:none}
  input:focus,select:focus,textarea:focus{outline:0;border-bottom-color:var(--green)}
  .row2{display:grid;grid-template-columns:1fr 1fr;gap:28px}
  .row3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:28px}
  @media(max-width:600px){.row2,.row3{grid-template-columns:1fr;gap:0}}
  .hp{position:absolute;left:-9999px}
  .note{font-size:12px;color:var(--muted);letter-spacing:.2px}
  .chips{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}
  .chips label{margin:0;letter-spacing:1.5px}
  .chips input{display:none}
  .chips span{display:inline-block;padding:12px 16px;border:1px solid #bdbdb8;cursor:pointer;transition:all .2s}
  .chips input:checked + span{background:var(--green);color:#f3eee6;border-color:var(--green)}
  .hero{position:relative;min-height:100vh;display:flex;align-items:flex-end;color:#fff;
        background:radial-gradient(ellipse at 70% 30%,#1f6339 0%,#134925 45%,#0d3a1c 100%) #134925;overflow:hidden}
  .hero.photo{background:#134925 center/cover no-repeat}
  .hero.photo:before{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,0,0,.35),rgba(0,0,0,.75))}
  .hero .wrap{position:relative;padding-bottom:96px;width:100%}
  .hero h1{color:#fff}
  .hero .lede{max-width:520px;color:#dcd6c9;font-size:17px}
  .hero .lines{position:absolute;right:-60px;top:110px;width:min(640px,60vw);opacity:.22}
  @media(max-width:760px){.hero .lines{opacity:.12;right:-120px}}
  .scroll{position:absolute;right:28px;bottom:40px;font:500 10px/1 "Helvetica Neue",Arial;letter-spacing:4px;text-transform:uppercase;color:#b7c4b5;writing-mode:vertical-rl}
  .eyebrow,.sticker{color:#5b6f5a} .dark .eyebrow{color:#b7c4b5} .hero .sticker,.hero .eyebrow{color:#c9d3c6}
  .quote{color:var(--green)}
  .steps{display:flex;gap:22px;margin:0 0 6px;font:500 10px/1 "Helvetica Neue",Arial;letter-spacing:2.5px;text-transform:uppercase;color:#a9a79f}
  .steps span{white-space:nowrap;padding-bottom:6px}
  .steps .on{color:var(--green);border-bottom:1px solid var(--green);padding-bottom:6px}
  .textme{position:fixed;right:18px;bottom:18px;z-index:20;background:var(--green);color:#f3eee6;text-decoration:none;
          font:500 11px/1 "Helvetica Neue",Arial;letter-spacing:2.5px;text-transform:uppercase;padding:16px 20px;
          border:1px solid rgba(243,238,230,.35);box-shadow:0 8px 24px rgba(0,0,0,.18)}
  .textme:hover{background:var(--green-deep)}
  .trust{background:var(--paper);border-bottom:1px solid var(--line);padding:26px 0}
  .trust .wrap{display:flex;flex-wrap:wrap;justify-content:center;gap:12px 44px;font:500 10.5px/1.3 "Helvetica Neue",Arial;
               letter-spacing:2.5px;text-transform:uppercase;color:var(--green);text-align:center}
  .math{margin-top:30px;border-top:1px solid var(--line)}
  .mrow{display:flex;justify-content:space-between;align-items:baseline;gap:24px;padding:18px 0;border-bottom:1px solid var(--line)}
  .mrow span{color:var(--muted);max-width:560px}
  .mrow b{font:400 clamp(22px,2.6vw,30px)/1 var(--serif);white-space:nowrap;color:var(--ink)}
  .mrow.minus b{color:#7a6f63}
  .mrow.total{border-bottom:2px solid var(--green)}
  .mrow.total span{color:var(--ink);font-weight:500}
  .mrow.total b{color:var(--green);font-size:clamp(28px,3.4vw,40px)}
</style>
</head>
<body class="{{ body_class }}">
<div class="announce">Now matching Memphis homes with cash buyers &nbsp;·&nbsp; 38106 &nbsp;·&nbsp; 38109 &nbsp;·&nbsp; 38127 and beyond</div>
<header class="top"><div class="wrap">
  <nav class="left">
    <a href="{{ link('home') }}#how">How it works</a>
    <a href="{{ link('stuck') }}">Am I f<span class="bleep">uc</span>ked?</a>
    <a href="{{ link('home') }}#pricing">How I price</a>
  </nav>
  <a class="brand" href="{{ link('home') }}">Dahlgren's Real Estate<small>Memphis</small></a>
  <nav class="right">
    <a class="cta" href="{{ link('offer') }}">What's my house worth</a>
  </nav>
</div></header>
{{ body|safe }}
<a class="textme" href="sms:{{ phone_digits }}">Text Isaac</a>
<footer><div class="wrap">
  <div class="grid2" style="align-items:start">
    <div>
      <div style="font-family:var(--serif);font-size:20px;letter-spacing:4px;text-transform:uppercase;color:#fff">Dahlgren's Real Estate</div>
      <div>A Tennessee company connecting Memphis homeowners with cash buyers.</div>
    </div>
    <div>
      Call or text <a href="tel:{{ phone_digits }}">{{ phone }}</a><br>
      <a href="mailto:{{ email }}">{{ email }}</a><br>
      <span style="opacity:.8">{{ address }}</span><br><br>
      <a href="{{ link('join') }}">Cash buyers: join my list</a>
    </div>
  </div>
  <p class="note" style="color:#8a8a86;margin-top:36px;max-width:760px">We are real estate investors, not licensed agents or appraisers.
  Estimates on this site are rough ranges, not appraisals or offers. In most deals we sign a purchase contract with you,
  then assign it to a cash buyer and earn a fee for putting the deal together. We always tell you that in writing.</p>
</div></footer>
</body></html>"""


def _render(title: str, body: str, **ctx):
    inner = render_template_string(body, link=_link, phone=PHONE, email=EMAIL, address=ADDRESS, **ctx)
    digits = "".join(c for c in PHONE if c.isdigit())
    return render_template_string(BASE, title=title, body=inner, link=_link,
                                  body_class=ctx.get("body_class", "light"),
                                  phone=PHONE, email=EMAIL, address=ADDRESS, phone_digits="+1" + digits[-10:])


HOUSE_SVG = """<svg class="lines" viewBox="0 0 600 520" fill="none" stroke="#fff" stroke-width="1.2" aria-hidden="true">
  <path d="M40 250 L300 60 L560 250"/><path d="M80 222 L80 470 L520 470 L520 222"/>
  <path d="M410 140 L410 70 L450 70 L450 168"/>
  <rect x="255" y="330" width="90" height="140"/><circle cx="330" cy="400" r="3"/>
  <rect x="120" y="290" width="90" height="90"/><path d="M165 290 V380 M120 335 H210"/>
  <rect x="390" y="290" width="90" height="90"/><path d="M435 290 V380 M390 335 H480"/>
  <circle cx="300" cy="190" r="30"/><path d="M270 190 H330 M300 160 V220"/>
  <path d="M0 470 H600"/><path d="M255 470 L230 520 M345 470 L370 520"/>
</svg>"""


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

HOME = """
<section class="hero{% if hero_photo %} photo{% endif %}" {% if hero_photo %}style="background-image:url('/static/site/hero.jpg')"{% endif %}>
 {% if not hero_photo %}{{ house|safe }}{% endif %}
 <div class="wrap">
    <span class="sticker" style="color:#c9d3c6">Memphis &nbsp;·&nbsp; Private cash offers</span>
    <h1 style="margin-top:22px;max-width:900px">Is your house a headache?<br><span class="hl">Let's make it someone else's.</span></h1>
    <p class="lede">I work with a private network of Memphis cash buyers. Tell me about the house, see a rough cash range in
    one minute, and I'll put it in front of the right buyer. As is. No repairs, no agent fees.</p>
    <p style="margin-top:36px;display:flex;gap:14px;flex-wrap:wrap">
      <a class="btn light" href="{{ link('offer') }}">What's my house worth</a>
      <a class="btn outline-light" href="{{ link('stuck') }}">Am I f<span class="bleep">uc</span>ked?</a>
    </p>
    <p class="note" style="color:#c9d3c6;margin-top:22px">Free. Confidential. Rather talk? Call or text <a href="sms:{{ phone }}">{{ phone }}</a>.</p>
 </div>
 <div class="scroll">Scroll</div>
</section>

<div class="trust"><div class="wrap">
  <span>A network of active Memphis cash buyers</span><span>Sell as is</span><span>No agent fees</span><span>You pick the closing date</span><span>Local Memphis title company</span>
</div></div>

<section class="dark">
 <div class="wrap grid2">
  <div>
    <span class="sticker">Real talk</span>
    <h2 style="margin-top:16px;font-size:clamp(32px,4.4vw,50px)">In a sticky situation with a house?</h2>
    <p class="muted" style="font-size:19px">Back taxes. Tenants from hell. A roof that's basically a suggestion.
    An inherited house full of stuff. A foreclosure letter you've been ignoring. Tell me what's going on and I'll tell you
    your options, straight up, even if the answer isn't me.</p>
    <a class="btn light" href="{{ link('stuck') }}" style="margin-top:18px">Tell me how bad it is</a>
  </div>
  <div style="text-align:right;font:400 clamp(64px,10vw,140px)/.95 var(--serif);color:#fff;font-style:italic">
    Am I<br>f<span class="bleep">uc</span>ked?
    <div style="font:500 11px/1 'Helvetica Neue',Arial;letter-spacing:4px;text-transform:uppercase;color:#9a9a96;font-style:normal;margin-top:24px">Probably not. Let's find out.</div>
  </div>
 </div>
</section>

<section id="how" style="background:var(--paper)">
 <div class="wrap">
  <div class="eyebrow">How it works</div>
  <h2>Three simple steps</h2>
  <div class="grid3" style="margin-top:26px">
   <div class="card"><h3>1. Tell us about the house</h3><p class="muted">Address, size, condition, and a few photos if you have them. You'll see a rough cash range right away.</p></div>
   <div class="card"><h3>2. Get a real offer</h3><p class="muted">I look over the details, match the house with the right cash buyer, and call you within a day with a written offer. No pressure to say yes.</p></div>
   <div class="card"><h3>3. Close when you want</h3><p class="muted">Closing happens at a local Memphis title company. You pick the date, take what you want, and leave the rest.</p></div>
  </div>
 </div>
</section>

<div class="band{% if not band1 %} noimg{% endif %}">
  <div class="img" {% if band1 %}style="background-image:url('/static/site/band1.jpg')"{% endif %}>{% if not band1 %}{{ house|safe }}{% endif %}</div>
  <div class="txt" style="background:var(--paper)">
    <span class="eyebrow">Who I help</span>
    <h2 style="margin-top:16px">Every house<br><span class="hl">has a story.</span></h2>
    <p class="muted">Most people who reach out aren't in a rush to list with an agent. They just want the house handled.</p>
    <p class="muted" style="line-height:2.1;margin-top:6px">
      Inherited a house you don't want &nbsp;/&nbsp; Behind on taxes &nbsp;/&nbsp; Tired tenants, or none at all &nbsp;/&nbsp;
      Repairs you can't take on &nbsp;/&nbsp; Moving, divorce, a change in life &nbsp;/&nbsp; Too many Memphis rentals
    </p>
    <p style="margin-top:26px"><a class="btn ghost" href="{{ link('offer') }}">Start with a range</a></p>
  </div>
</div>

<div class="band flip">
  <div class="img" {% if has_photo %}style="background-image:url('/static/site/isaac.jpg');background-position:center 20%"{% endif %}>
    {% if not has_photo %}<div style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font:400 120px var(--serif);color:rgba(255,255,255,.18);letter-spacing:8px">ID</div>{% endif %}
  </div>
  <div class="txt" style="background:var(--cream)">
    <span class="eyebrow">The person behind it</span>
    <h2 style="margin-top:16px">Hi, I'm <span class="hl">Isaac.</span></h2>
    <p class="muted">That's me and my fiancée. I run Dahlgren's Real Estate, a small family business. You deal with me directly, not a call center.
    I find a good cash buyer for your house and make a fee on the deal, and I'll be straight with you about the numbers,
    even if a cash sale isn't your best move.</p>
  </div>
</div>

<div class="band{% if not band2 %} noimg{% endif %}">
  <div class="img" {% if band2 %}style="background-image:url('/static/site/band2.jpg')"{% endif %}>{% if not band2 %}{{ house|safe }}{% endif %}</div>
  <div class="txt" style="background:var(--paper)">
    <span class="eyebrow">Out of state owners</span>
    <h2 style="margin-top:16px">Own Memphis rentals<br><span class="hl">from far away?</span></h2>
    <p class="muted">Managing houses from another state gets old. I can line up a cash offer on one house or your whole
    Memphis portfolio, tenants in place, and I'm happy to meet in person if you're in Oregon or Washington.</p>
    <p style="margin-top:26px"><a class="btn ghost" href="{{ link('offer') }}">Get a range on your rental</a></p>
  </div>
</div>


<section id="pricing">
 <div class="wrap" style="max-width:900px">
  <div class="eyebrow">How I price your house</div>
  <h2>No mystery math. <span class="hl">Here's exactly how I get to a number.</span></h2>
  <p class="muted" style="font-size:18px;max-width:680px">Say the house up the street, all fixed up, just sold for $100,000.
  Yours has a leaky roof, paint peeling off the walls and carpet that needs to come up. Here's how that turns into a cash offer.</p>
  <div class="math">
   <div class="mrow"><span>What fixed up houses like yours sell for nearby</span><b>$100,000</b></div>
   <div class="mrow minus"><span>Room the cash buyer needs to make it worth their risk, holding costs and selling costs (usually around 30%)</span><b>&minus; $30,000</b></div>
   <div class="mrow minus"><span>What it costs them to fix it: roof, paint, flooring</span><b>&minus; $25,000</b></div>
   <div class="mrow minus"><span>My fee for finding the buyer and handling the deal. It changes from deal to deal depending on the house and how much work it takes, and you'll see the exact number in writing before you sign anything.</span><b>&minus; $7,500</b></div>
   <div class="mrow total"><span>About what you'd be offered, cash, as is</span><b>$37,500</b></div>
  </div>
  <p class="muted" style="margin-top:22px">That's an example, not your house. Every house is different. When I call you, I'll walk you
  through these same lines with your real numbers, including my fee, so you can see where every dollar goes. And if you'd
  net more by fixing it up or listing with an agent, I'll tell you that too.</p>
 </div>
</section>

<section style="background:var(--cream)">
 <div class="wrap">
  <p class="quote">"I'll tell you the truth about your house, even when the answer isn't me."</p>
  <p style="text-align:center;margin-top:22px"><span class="eyebrow">Isaac Dahlgren</span></p>
 </div>
</section>

<section id="faq">
 <div class="wrap" style="max-width:820px">
  <div class="eyebrow">Questions</div>
  <h2>Straight answers</h2>
  <div class="card" style="margin-top:20px">
   <h3>Is the range on this site an offer?</h3>
   <p class="muted">No. It's a rough starting point based on Memphis sales data and what you tell us. Your real offer comes after we talk and look at the house.</p>
   <h3>Do I have to fix anything or clean it out?</h3>
   <p class="muted">No. The buyers I work with take houses as is. Leave whatever you don't want.</p>
   <h3>Who pays closing costs?</h3>
   <p class="muted">In most deals the buyer covers the normal closing costs, and there are no agent commissions. Your written offer spells it out.</p>
   <h3>Who actually buys my house?</h3>
   <p class="muted">Usually one of the Memphis cash buyers I work with. I sign a contract with you, then assign it to that buyer and earn a fee for bringing the deal together. Your price and terms stay the same, and Tennessee law requires that I tell you this in writing. I always will.</p>
   <h3>How fast can we close?</h3>
   <p class="muted">Often in two to four weeks, depending on the title work. Slower is fine too if you need time.</p>
  </div>
 </div>
</section>

<section style="padding-top:0">
 <div class="wrap" style="text-align:center">
  <h2>Curious what your house would get? <span class="hl">One minute.</span></h2>
  <p class="muted">No obligation. Or just text me at {{ phone }}.</p>
  <a class="btn" href="{{ link('offer') }}">What's my house worth?</a>
 </div>
</section>
"""

OFFER = """
<section style="padding-top:48px">
 <div class="wrap" style="max-width:760px">
  <div class="eyebrow">Free and no obligation</div>
  <h1 style="font-size:clamp(30px,4.4vw,46px)">What's my house worth to a cash buyer?</h1>
  <p class="muted">Takes about a minute. Start with the basics, then add details if you want a sharper number.</p>
  {% if error %}<div class="card" style="border-color:#c9784a;color:#8a3d18;margin:18px 0">{{ error }}</div>{% endif %}
  <form id="offerForm" class="card" method="post" enctype="multipart/form-data" action="{{ link('offer') }}" style="margin-top:22px">
    <input class="hp" type="text" name="website" tabindex="-1" autocomplete="off">
    <input type="hidden" name="token" id="token" value="">
    <div class="steps"><span class="on" id="dot1">1 · The house</span><span id="dot2">2 · Details</span></div>
    <div id="step1">
      <label for="address">Property address</label>
      <input id="address" name="address" required placeholder="1234 Main St" autocomplete="street-address" value="{{ f.address }}">
      <div class="row2">
        <div><label for="zip">Zip code</label><input id="zip" name="zip" required inputmode="numeric" maxlength="5" autocomplete="postal-code" value="{{ f.zip }}"></div>
        <div><label for="name">Your name</label><input id="name" name="name" required autocomplete="name" value="{{ f.name }}"></div>
      </div>
      <label for="phone">Phone</label>
      <input id="phone" name="phone" type="tel" required autocomplete="tel" value="{{ f.phone }}">
      <p class="note" style="margin-top:16px">By sending this, you agree that Dahlgren's Real Estate may call or text you about your property. We never sell your information.</p>
      <button class="btn" type="button" id="next" style="width:100%;margin-top:8px;display:none">Next</button>
      <p class="note" id="err1" style="color:#8a3d18;display:none">Please fill in the address, zip code, your name and a phone number.</p>
    </div>
    <div id="step2">
      <p class="muted js-only" style="display:none;margin:0 0 4px">Got it, Isaac has your info. These details turn it into a real cash range. Skip anything you don't know.</p>
      <label for="sqft">Square feet (about)</label>
      <input id="sqft" name="sqft" inputmode="numeric" placeholder="1,100" value="{{ f.sqft }}">
      <label for="condition">Condition</label>
      <select id="condition" name="condition">
        <option value="">Pick the closest one</option>
        {% for key, c in conditions.items() %}<option value="{{ key }}" {% if f.condition == key %}selected{% endif %}>{{ c[0] }}</option>{% endfor %}
      </select>
      <div class="row3">
        <div><label for="beds">Bedrooms</label><input id="beds" name="beds" inputmode="numeric" value="{{ f.beds }}"></div>
        <div><label for="baths">Bathrooms</label><input id="baths" name="baths" inputmode="decimal" value="{{ f.baths }}"></div>
        <div><label for="city">City</label><input id="city" name="city" value="{{ f.city or 'Memphis' }}"></div>
      </div>
      <div class="row2">
        <div><label for="occupancy">Who lives there now?</label>
          <select id="occupancy" name="occupancy">
            {% for o in ['I live there','Tenants','Vacant','Family member'] %}<option {% if f.occupancy == o %}selected{% endif %}>{{ o }}</option>{% endfor %}
          </select></div>
        <div><label for="timeline">When would you want to sell?</label>
          <select id="timeline" name="timeline">
            {% for t in ['As soon as possible','Within 3 months','Within 6 months','Just curious'] %}<option {% if f.timeline == t %}selected{% endif %}>{{ t }}</option>{% endfor %}
          </select></div>
      </div>
      <label for="repairs">Anything that needs fixing?</label>
      <textarea id="repairs" name="repairs" rows="3" placeholder="Roof is about 20 years old, back bathroom leaks...">{{ f.repairs }}</textarea>
      <label for="photos">Photos (up to {{ max_photos }})</label>
      <input id="photos" name="photos" type="file" accept="image/*" multiple>
      <label for="email">Email</label>
      <input id="email" name="email" type="email" autocomplete="email" value="{{ f.email }}">
      <button class="btn" type="submit" style="width:100%;margin-top:26px">See my cash range</button>
      <p class="note js-only" style="display:none;text-align:center;margin-top:14px">In a hurry? You're already done. <a href="{{ link('thanks') }}">Skip this part</a> and Isaac will call you.</p>
    </div>
  </form>
 </div>
</section>
<script>
(function(){
  var form=document.getElementById('offerForm'), s1=document.getElementById('step1'), s2=document.getElementById('step2'),
      next=document.getElementById('next'), err=document.getElementById('err1');
  if(!window.fetch||!window.FormData) return;
  s2.style.display='none'; next.style.display='block';
  document.querySelectorAll('.js-only').forEach(function(e){e.style.display='block'});
  ['address','zip','name','phone'].forEach(function(id){form[id].addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();next.click();}})});
  next.addEventListener('click',function(){
    var ok=['address','zip','name','phone'].every(function(id){return form[id].value.trim()});
    if(!ok){err.style.display='block';return;}
    err.style.display='none'; next.disabled=true; next.textContent='One sec...';
    var fd=new FormData(); ['address','zip','name','phone','website'].forEach(function(k){fd.append(k,form[k].value)}); fd.append('step','1');
    fetch(form.action,{method:'POST',body:fd}).then(function(r){return r.json()}).then(function(j){
      if(j.token) form.token.value=j.token;
    }).catch(function(){}).then(function(){
      s1.style.display='none'; s2.style.display='block';
      document.getElementById('dot1').className=''; document.getElementById('dot2').className='on';
      window.scrollTo({top:form.offsetTop-20,behavior:'smooth'}); form.sqft.focus({preventScroll:true});
    });
  });
})();
</script>
"""

THANKS = """
<section style="padding-top:56px">
 <div class="wrap" style="max-width:760px;text-align:center">
  <div class="eyebrow">Got it, thank you</div>
  {% if rng %}
    <h1 style="font-size:clamp(30px,4.4vw,46px)">Your rough cash range</h1>
    <div class="card" style="margin:22px 0">
      <div style="font:400 clamp(40px,7vw,72px) var(--serif);color:var(--ink)">${{ "{:,}".format(rng[0]) }} to ${{ "{:,}".format(rng[1]) }}</div>
      <p class="muted" style="margin:8px 0 0">For {{ property_address }}, as is.</p>
    </div>
    <div class="card" style="text-align:left;margin:0 0 22px">
      <div class="eyebrow">How this number works</div>
      <p class="muted" style="margin:10px 0 0">Start with what fixed up houses near you sell for. Take off the room a cash buyer needs
      to make it worth their risk (usually around 30%), then the cost of the repairs, then my fee for finding the buyer and
      handling the deal (it varies by deal, and you'll see the exact amount in writing). What's left is your cash offer. When I call, I'll show you each of those lines with your real numbers.</p>
    </div>
    <p class="muted">This is a starting point from Memphis sales data and what you told us, not an offer or an appraisal.
    Photos and a quick walkthrough often move the number up. Isaac will call you within a day after matching your house with a cash buyer.</p>
  {% else %}
    <h1 style="font-size:clamp(30px,4.4vw,46px)">Thanks, we've got your info.</h1>
    <p class="muted">Isaac will look over the details and call you within a day.</p>
  {% endif %}
  <p style="margin-top:26px;display:flex;gap:12px;justify-content:center;flex-wrap:wrap"><a class="btn" href="sms:{{ phone }}">Text Isaac</a><a class="btn ghost" href="tel:{{ phone }}">Call {{ phone }}</a></p>
 </div>
</section>
"""

JOIN = """
<section style="padding-top:48px">
 <div class="wrap" style="max-width:760px">
  <div class="eyebrow">For investors</div>
  <h1 style="font-size:clamp(30px,4.4vw,46px)">Join our Memphis cash buyers list</h1>
  <p class="muted">Get off market Memphis deals before anyone else. Tell us what you buy and we'll only send what fits.</p>
  {% if done %}<div class="card" style="margin:18px 0"><h3>You're on the list.</h3><p class="muted" style="margin:0">We'll send deals that match your buy box.</p></div>{% endif %}
  <form class="card" method="post" action="{{ link('join') }}" style="margin-top:22px">
    <input class="hp" type="text" name="website" tabindex="-1" autocomplete="off">
    <div class="row2">
      <div><label for="name">Name</label><input id="name" name="name" required></div>
      <div><label for="company">Company (optional)</label><input id="company" name="company"></div>
    </div>
    <div class="row2">
      <div><label for="email">Email</label><input id="email" name="email" type="email" required></div>
      <div><label for="phone">Phone</label><input id="phone" name="phone" type="tel"></div>
    </div>
    <label for="zips">Zip codes you buy in</label>
    <input id="zips" name="zips" placeholder="38106, 38109, 38127">
    <div class="row2">
      <div><label for="max_price">Max purchase price</label><input id="max_price" name="max_price" inputmode="numeric" placeholder="120000"></div>
      <div><label for="rehab">Rehab you'll take on</label>
        <select id="rehab" name="rehab"><option>Light</option><option>Moderate</option><option selected>Heavy</option><option>Anything</option></select></div>
    </div>
    <label for="types">Property types</label>
    <input id="types" name="types" placeholder="Single family, duplexes">
    <button class="btn" type="submit" style="width:100%;margin-top:22px">Add me to the list</button>
  </form>
 </div>
</section>
"""


@bp.route("/site/")
@bp.route("/site")
def home():
    here = lambda n: os.path.exists(os.path.join(os.path.dirname(__file__), "static", "site", n))
    return _render("Sell your Memphis house as is", HOME, house="",
                   has_photo=_has_photo_of_isaac(), hero_photo=here("hero.jpg"),
                   band1=here("band1.jpg"), band2=here("band2.jpg"), body_class="home")


def _num(v, cast=int):
    try:
        return cast(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _signer():
    from itsdangerous import URLSafeSerializer
    return URLSafeSerializer(current_app.secret_key or "site", salt="offer-step")


def _lead_db():
    conn = db_module.connect(os.environ.get("DB_PATH", "wholesale.db"))
    db_module.init_schema(conn)
    return conn


@bp.route("/site/offer", methods=["GET", "POST"])
def offer():
    f = request.form if request.method == "POST" else {}
    form_vals = {k: (f.get(k) or "") for k in
                 ["address", "city", "zip", "beds", "baths", "sqft", "condition",
                  "occupancy", "repairs", "timeline", "name", "phone", "email"]}

    def show(error=None):
        return _render("What's my house worth?", OFFER, f=form_vals, error=error,
                       conditions=CONDITION_RANGES, max_photos=MAX_PHOTOS)

    if request.method == "GET":
        return show()
    if f.get("website"):          # honeypot: bots fill hidden fields
        return jsonify({}) if f.get("step") == "1" else redirect(_link("thanks"))

    zip_code = form_vals["zip"].strip()[:5]
    address_full = f"{form_vals['address']}, {form_vals['city'] or 'Memphis'}, TN {zip_code}"
    basics_ok = form_vals["address"] and zip_code and form_vals["name"] and form_vals["phone"]

    # Step 1: save the lead as soon as we have the basics, so nobody is lost
    # if they bail on the details.
    if f.get("step") == "1":
        if not basics_ok:
            return jsonify({"error": "missing"}), 400
        lead_id = db_module.insert_lead(_lead_db(), {
            "property_address": address_full, "zip_code": zip_code,
            "owner_name": form_vals["name"], "owner_phone": form_vals["phone"],
            "score": 95.0, "archetype": "inbound", "source_list": "Website",
            "notes": "WEBSITE SUBMISSION\n(Basics only so far. Details may follow.)",
        })
        _notify(f"New website lead: {form_vals['address']}",
                f"{form_vals['name']} {form_vals['phone']}\n{address_full}\n(Basics only, details may follow)")
        return jsonify({"token": _signer().dumps(lead_id)})

    if not basics_ok:
        return show("Please fill in the address, zip code, your name and a phone number.")

    sqft = _num(form_vals["sqft"])
    rng = estimate_range(zip_code, sqft or 0, form_vals["condition"]) if SHOW_ESTIMATE else None
    occupancy = form_vals["occupancy"]
    notes = "\n".join([
        "WEBSITE SUBMISSION",
        f"Condition: {CONDITION_RANGES.get(form_vals['condition'], ('not given',))[0]}",
        f"Occupancy: {occupancy}",
        f"Timeline: {form_vals['timeline']}",
        f"Repairs: {form_vals['repairs'] or 'n/a'}",
        f"Range shown: ${rng[0]:,} to ${rng[1]:,}" if rng else "Range shown: none",
    ])
    data = {
        "property_address": address_full, "zip_code": zip_code,
        "owner_name": form_vals["name"], "owner_phone": form_vals["phone"],
        "owner_email": form_vals["email"] or None,
        "square_feet": sqft, "bedrooms": _num(form_vals["beds"]),
        "bathrooms": _num(form_vals["baths"], float),
        "vacant": 1 if occupancy == "Vacant" else 0,
        "score": 95.0, "archetype": "inbound", "source_list": "Website",
        "notes": notes,
    }
    conn = _lead_db()
    lead_id = None
    if f.get("token"):
        try:
            lead_id = _signer().loads(f.get("token"))
        except Exception:
            lead_id = None
    if lead_id and db_module.get_lead(conn, lead_id):
        db_module.update_lead(conn, lead_id, data)
    else:
        lead_id = db_module.insert_lead(conn, data)

    saved = 0
    folder = os.path.join(_upload_dir(), lead_id)
    for file in request.files.getlist("photos")[:MAX_PHOTOS]:
        if not file or not file.filename:
            continue
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in PHOTO_EXTS:
            continue
        os.makedirs(folder, exist_ok=True)
        file.save(os.path.join(folder, f"{uuid.uuid4().hex[:10]}{ext}"))
        saved += 1

    _notify(f"Website lead details: {form_vals['address']}",
            f"{form_vals['name']} {form_vals['phone']} {form_vals['email']}\n"
            f"{address_full}\n{notes}\nPhotos: {saved}")

    return _render("Thank you", THANKS, rng=rng, property_address=form_vals["address"])


STUCK = """
<section style="padding-top:48px">
 <div class="wrap" style="max-width:760px">
  <span class="sticker">No judgment zone</span>
  <h1 style="margin-top:16px;font-size:clamp(36px,5.4vw,60px)">Am I f<span class="bleep">uc</span>ked?</h1>
  <p class="muted" style="font-size:19px">Probably not. Pick what's going on, tell me the story, and I'll call you back with
  real options. Sometimes that's a cash buyer through me. Sometimes it's "keep the house, here's who to call." Either way you'll know.</p>
  <form class="card" method="post" action="{{ link('stuck') }}" style="margin-top:22px">
    <input class="hp" type="text" name="website" tabindex="-1" autocomplete="off">
    <label>What's the situation? (pick all that fit)</label>
    <div class="chips">
      {% for s in situations %}<label><input type="checkbox" name="situation" value="{{ s }}"><span>{{ s }}</span></label>{% endfor %}
    </div>
    <label for="story">Give me the short version</label>
    <textarea id="story" name="story" rows="5" placeholder="Inherited my grandma's house in Frayser, it's full of stuff, the taxes are behind and I live in Texas..."></textarea>
    <label for="address">Property address (if you're comfortable)</label>
    <input id="address" name="address" placeholder="1234 Main St, Memphis">
    <div class="row2">
      <div><label for="name">Your name</label><input id="name" name="name" required></div>
      <div><label for="phone">Phone</label><input id="phone" name="phone" type="tel" required></div>
    </div>
    <p class="note" style="margin-top:16px">By sending this, you agree that Dahlgren's Real Estate may call or text you about it. We never sell your information.</p>
    <button class="btn" type="submit" style="width:100%;margin-top:8px">Hit me with the truth</button>
  </form>
 </div>
</section>
"""

SITUATIONS = ["Behind on taxes", "Foreclosure letter", "Inherited it", "Tenants from hell",
              "Falling apart", "Divorce", "Moving away", "Too many rentals", "Code violations", "Something else"]


@bp.route("/site/stuck", methods=["GET", "POST"])
def stuck():
    if request.method == "POST" and not request.form.get("website"):
        f = request.form
        sits = ", ".join(f.getlist("situation")) or "not picked"
        notes = f"STICKY SITUATION FORM\nSituation: {sits}\nStory: {f.get('story') or 'n/a'}"
        conn = db_module.connect(os.environ.get("DB_PATH", "wholesale.db"))
        db_module.init_schema(conn)
        db_module.insert_lead(conn, {
            "property_address": f.get("address") or "(no address given)",
            "owner_name": f.get("name"), "owner_phone": f.get("phone"),
            "pre_foreclosure": 1 if "Foreclosure letter" in sits else None,
            "probate": 1 if "Inherited it" in sits else None,
            "divorce": 1 if "Divorce" in sits else None,
            "score": 95.0, "archetype": "inbound", "source_list": "Website",
            "notes": notes,
        })
        _notify("New sticky situation lead", f"{f.get('name')} {f.get('phone')}\n{f.get('address')}\n{notes}")
        return _render("Thank you", THANKS, rng=None)
    return _render("Am I f*cked?", STUCK, situations=SITUATIONS)


@bp.route("/site/thanks")
def thanks():
    return _render("Thank you", THANKS, rng=None)


@bp.route("/site/join", methods=["GET", "POST"])
def join():
    if request.method == "POST" and not request.form.get("website"):
        f = request.form
        conn = db_module.connect(os.environ.get("DB_PATH", "wholesale.db"))
        db_module.init_schema(conn)
        db_module.insert_buyer(conn, {
            "name": f.get("company") or f.get("name") or "Website buyer",
            "primary_contact": f.get("name"),
            "phone": f.get("phone"),
            "email": f.get("email"),
            "preferred_channel": "email",
            "zip_codes": f.get("zips"),
            "property_types": f.get("types") or "SFR",
            "max_arv": _num(f.get("max_price"), float),
            "notes": f"Signed up on website. Rehab: {f.get('rehab')}",
        })
        _notify("New cash buyer sign up", f"{f.get('name')} {f.get('email')} {f.get('phone')}\nZips: {f.get('zips')}")
        return _render("Cash buyers list", JOIN, done=True)
    return _render("Cash buyers list", JOIN, done=False)


import deal_tool  # noqa: E402  (wholesaler deal analyzer + photo repair review)
VIEWS = {"home": home, "offer": offer, "join": join, "thanks": thanks, "stuck": stuck,
         "wholesalers": deal_tool.register(bp, _render, PPSF, _link, _upload_dir)}


# ---------------------------------------------------------------------------
# Internal (behind Basic Auth): website leads with photos
# ---------------------------------------------------------------------------

INTERNAL = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Website leads</title>
<style>body{font:15px/1.5 -apple-system,sans-serif;margin:24px;background:#f7f2e9;color:#2b211b}
.lead{background:#fff;border:1px solid #e6dccd;border-radius:12px;padding:16px;margin-bottom:16px}
.lead img{height:120px;border-radius:8px;margin:6px 6px 0 0}pre{white-space:pre-wrap;margin:8px 0}</style></head>
<body><p><a href="/">Back to queue</a> · <a href="/deal-analyzer">Deal analyzer</a></p><h1>Website leads</h1>
{% for l in leads %}<div class="lead"><b>{{ l.property_address }}</b><br>
{{ l.owner_name }} · {{ l.owner_phone }} {% if l.owner_email %}· {{ l.owner_email }}{% endif %}<br>
<small>{{ l.created_at[:16] }} · <a href="/leads/{{ l.id }}">open lead</a></small>
<pre>{{ l.notes }}</pre>
{% if l.photos %}<form method="post" action="/website-leads/{{ l.id }}/repairs" style="margin:6px 0"><button>Estimate repairs from photos</button></form>{% endif %}
{% for p in l.photos %}<a href="/website-photos/{{ l.id }}/{{ p }}"><img src="/website-photos/{{ l.id }}/{{ p }}"></a>{% endfor %}
</div>{% else %}<p>No website leads yet.</p>{% endfor %}</body></html>"""


@bp.route("/website-leads")
def website_leads():
    conn = db_module.connect(os.environ.get("DB_PATH", "wholesale.db"))
    db_module.init_schema(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM leads WHERE source_list = 'Website' ORDER BY created_at DESC LIMIT 200")]
    for r in rows:
        folder = os.path.join(_upload_dir(), r["id"])
        r["photos"] = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    return render_template_string(INTERNAL, leads=rows)


@bp.route("/website-photos/<lead_id>/<name>")
def website_photo(lead_id, name):
    if "/" in lead_id or ".." in lead_id:
        abort(404)
    return send_from_directory(os.path.join(_upload_dir(), lead_id), name)
