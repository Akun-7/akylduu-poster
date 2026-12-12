# -*- coding: utf-8 -*-
r"""
Акылдуу Акча — Facebook Page auto-poster (Python).

Posts to the "Акылдуу Акча" Facebook PAGE (not a personal profile — Meta only
allows API posting to Pages). Two rotating post types, both in clean Kyrgyz:

  news  — a short finance / crypto / investment update (Tavily -> OpenAI)
  quote — a famous money quote from a well-known figure (Buffett, Musk, Gates…)

Secrets:
  - OPENAI_API_KEY, TAVILY_API_KEY  — read from telegram-news-bot/.env (shared store)
  - FB_PAGE_ID, FB_PAGE_TOKEN       — read from fb-akylduu/.env (this folder)

Without FB_PAGE_TOKEN it runs in DRY-RUN: it still builds the post and prints/logs
it, but does not publish — so you can see exactly what it would post before the
Facebook token is wired up.

    python akylduu_poster.py            # auto: news in the morning, quote in the evening
    python akylduu_poster.py news       # force a news post
    python akylduu_poster.py quote      # force a quote post

NOTE on photos: attaching real celebrity photos is a copyright question. v1 posts
text. Phase 2 can add Wikimedia-CC images (with attribution) or branded quote cards.
"""
import json
import os
import sys
import re
import time
import random
import shutil
import ssl
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

from content_bank import STORIES, LESSONS  # verified, hand-written posts (seeds + fallback)

# Use an up-to-date CA bundle (certifi) when available — this machine's system CA store
# is stale and rejects some valid certs (e.g. make.com) with "certificate has expired".
try:
    import certifi
    _SSL = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL = None

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SHARED_ENV = os.path.join(REPO, "telegram-news-bot", ".env")  # OpenAI + Tavily
LOCAL_ENV = os.path.join(HERE, ".env")                        # FB page creds
LOG_DIR = os.path.join(HERE, "logs")
QUEUE_DIR = os.path.join(HERE, "queue")    # agent-written, ready-to-post stories (oldest first)
POSTED_DIR = os.path.join(HERE, "posted")  # archive of published queue items
STATE_FILE = os.path.join(HERE, ".used.json")  # remembers recently-posted quotes/lessons so they rotate


def _pick_fresh(items, kind, keyfn):
    """Pick a random item that was NOT among the recently-posted ones for this kind, so
    quotes/lessons cycle through the whole list before any repeat. Falls back to a plain
    random choice if the state file can't be read or written."""
    try:
        state = json.load(open(STATE_FILE, encoding="utf-8")) if os.path.exists(STATE_FILE) else {}
    except Exception:
        state = {}
    used = state.get(kind, [])
    fresh = [it for it in items if keyfn(it) not in used]
    if not fresh:                      # whole list used up — start a fresh cycle
        used, fresh = [], list(items)
    pick = random.choice(fresh)
    used.append(keyfn(pick))
    state[kind] = used[-(max(1, len(items) - 1)):]  # keep ≥1 item free for next time
    try:
        json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return pick

OPENAI_MODEL = "gpt-4.1-mini"
GRAPH = "https://graph.facebook.com/v21.0"
TAVILY_QUERY = "bitcoin crypto finance investment markets money news today"
BINANCE_HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]

# ── Famous money quotes, in clean Kyrgyz (aphorisms, attributed). ──────────────
QUOTES = [
    ("Эгер уктап жатканыңда акча тапкан жолду таппасаң, өлгөнчө иштейсиң.", "Уоррен Баффет"),
    ("Баа — төлөгөнүң, баалуулук — алганың.", "Уоррен Баффет"),
    ("Башкалар ачкөз болгондо корк, башкалар корккондо ачкөз бол.", "Уоррен Баффет"),
    ("Тобокелдик — эмне кылып жатканыңды билбегендиктен келип чыгат.", "Уоррен Баффет"),
    ("Кедей туулганың сенин күнөөң эмес, бирок кедей өлгөнүң — сенин күнөөң.", "Билл Гейтс"),
    ("Эң нааразы кардарың — сенин эң мыкты сабагың.", "Билл Гейтс"),
    ("Бир нерсе жетишерлик маанилүү болсо, ыктымалдуулук сага каршы болсо да, аны жаса.", "Илон Маск"),
    ("Мен ийгиликти эмес, маселелерди чечүүнү көздөйм — акча анан өзү келет.", "Илон Маск"),
    ("Инвестицияланган билим эң жогорку пайданы берет.", "Бенжамин Франклин"),
    ("Бир тыйынды үнөмдөө — бир тыйынды табуу менен барабар.", "Бенжамин Франклин"),
    ("Байлар акча үчүн иштешпейт — акчаны өздөрү үчүн иштетишет.", "Роберт Кийосаки"),
    ("Мен ар бир тыйынга маани берем — ошондон башталат байлык.", "Жон Рокфеллер"),
    ("Акчаңды кайда жумшаганыңды көрсөт — мен сага баалуулугуңду айтып берем.", "Элдик акыл"),
]


# ── logging ───────────────────────────────────────────────────────────────────
def log(msg):
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "akylduu.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_env(path):
    if not os.path.isfile(path):
        return
    for raw in open(path, encoding="utf-8"):
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


# ── HTTP with retry ─────────────────────────────────────────────────────────────
def post_json(url, payload, headers, timeout=120, retries=3):
    data = json.dumps(payload).encode("utf-8")
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/json")
            for k, v in headers.items():
                req.add_header(k, v)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                log(f"  transient HTTP {e.code} ({attempt}/{retries}) — retry")
                time.sleep(2 * attempt)
                continue
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt < retries:
                log(f"  net error {type(e).__name__} ({attempt}/{retries}) — retry")
                time.sleep(2 * attempt)
                continue
            raise


def post_form(url, fields, timeout=60, retries=3):
    """application/x-www-form-urlencoded POST (Facebook Graph API)."""
    import urllib.parse
    data = urllib.parse.urlencode(fields).encode("utf-8")
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8")[:300]
            except Exception:
                pass
            raise RuntimeError(f"Facebook HTTP {e.code}: {body}")
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt < retries:
                log(f"  FB net error {type(e).__name__} ({attempt}/{retries}) — retry")
                time.sleep(2 * attempt)
                continue
            raise


# Instagram cards are rendered LOCALLY with Pillow on a stable Python (3.14, which has a
# Pillow wheel — the ambient 3.15 beta does not), then hosted on catbox.moe so IG gets a URL.
PY314 = r"C:\Users\user\AppData\Local\Python\pythoncore-3.14-64\python.exe"
RENDERER = os.path.join(HERE, "render_card.py")
CARDS_DIR = os.path.join(HERE, "cards")


def _card_fields(message, mode):
    """Pull the headline (+ author for quotes) out of a post, stripped of leading emoji/quotes."""
    paras = [p.strip() for p in message.split("\n\n") if p.strip()]
    head = paras[0] if paras else message
    text = re.sub(r"^[\W_]+", "", head).replace("«", "").replace("»", "").strip()
    author = ""
    if mode == "quote":
        for p in paras:
            if p.lstrip().startswith("—"):
                author = p.lstrip("—  ").strip()
                break
    return text, author, mode


def _render_card(text, author, kind):
    """Render the branded card locally via Pillow (stable Python) → JPEG path."""
    os.makedirs(CARDS_DIR, exist_ok=True)
    inp = os.path.join(CARDS_DIR, "card_in.json")
    outp = os.path.join(CARDS_DIR, "card.jpg")
    with open(inp, "w", encoding="utf-8") as f:
        json.dump({"text": text, "author": author, "kind": kind}, f, ensure_ascii=False)
    if os.path.exists(PY314):
        args = [PY314, RENDERER, inp, outp]          # local Windows: Pillow lives on 3.14
    elif shutil.which("py"):
        args = ["py", "-3.14", RENDERER, inp, outp]
    else:
        args = [sys.executable, RENDERER, inp, outp]  # cloud: same Python (Pillow pip-installed)
    subprocess.run(args, check=True, timeout=60, capture_output=True)
    return outp


def _multipart(url, path, filefield, extra=None, headers=None, filename="card.jpg"):
    """Minimal multipart/form-data image POST. Returns the raw response text."""
    boundary = "----akylduu" + str(int(time.time() * 1000))
    with open(path, "rb") as f:
        img = f.read()
    chunks = []
    for k, v in (extra or {}).items():
        chunks.append((f"--{boundary}\r\nContent-Disposition: form-data; "
                       f'name="{k}"\r\n\r\n{v}\r\n').encode("utf-8"))
    chunks.append((f"--{boundary}\r\n"
                   f'Content-Disposition: form-data; name="{filefield}"; filename="{filename}"\r\n'
                   "Content-Type: image/jpeg\r\n\r\n").encode("utf-8"))
    body = b"".join(chunks) + img + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("User-Agent", "akylduu-poster/1.0")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=60, context=_SSL) as r:
        return r.read().decode("utf-8", "replace").strip()


def _up_github_raw(path):
    """Host the card on GitHub itself: commit it to this (public) repo and serve it via
    raw.githubusercontent.com — which returns image/jpeg by extension, so Instagram
    accepts it. Free, no third-party host, no signup. Works only in CI, where the repo
    is checked out with push credentials (GITHUB_REPOSITORY set)."""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    branch = (os.environ.get("GITHUB_REF_NAME") or "master").strip()
    if not repo or not shutil.which("git"):
        return ""
    ts = int(time.time())
    rel = f"cards/card-{ts}.jpg"
    dst = os.path.join(HERE, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(path, dst)
    try:
        subprocess.run(["git", "add", "-f", rel], cwd=HERE, check=True, capture_output=True)
        subprocess.run(["git", "-c", "user.name=akylduu-bot",
                        "-c", "user.email=akylduu-bot@users.noreply.github.com",
                        "commit", "-m", f"card {ts} [skip ci]"], cwd=HERE, check=True, capture_output=True)
        subprocess.run(["git", "push", "origin", f"HEAD:{branch}"], cwd=HERE,
                       check=True, capture_output=True, timeout=90)
    except Exception as e:
        err = getattr(e, "stderr", b"") or b""
        log(f"  github push failed: {type(e).__name__}: {err.decode('utf-8','replace')[:100]}")
        return ""
    url = f"https://raw.githubusercontent.com/{repo}/{branch}/{rel}"
    for _ in range(12):           # wait for raw CDN to serve the freshly pushed file
        if _serves_image(url):
            return url
        time.sleep(3)
    return url  # push succeeded; the outer guard re-checks before it's used


def _up_imgbb(path):
    key = os.environ.get("IMGBB_API_KEY", "").strip()
    if not key:
        return ""
    import base64
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    data = urllib.parse.urlencode({"key": key, "image": b64}).encode("utf-8")
    req = urllib.request.Request("https://api.imgbb.com/1/upload", data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=60, context=_SSL) as r:
        return (json.loads(r.read().decode("utf-8")).get("data") or {}).get("url", "")


def _up_0x0(path):
    return _multipart("https://0x0.st", path, "file")


def _up_x0at(path):
    return _multipart("https://x0.at", path, "file")


def _up_envssh(path):
    return _multipart("https://envs.sh", path, "file")


def _up_uguu(path):
    resp = _multipart("https://uguu.se/upload.php", path, "files[]")
    files = (json.loads(resp).get("files") or [])
    return files[0].get("url", "") if files else ""


def _up_catbox(path):
    return _multipart("https://catbox.moe/user/api.php", path, "fileToUpload",
                      extra={"reqtype": "fileupload"})


def _serves_image(url):
    """True only if the URL actually returns image bytes (not an HTML landing page).
    Instagram rejects non-image URLs, which would fail the IG module and could auto-
    deactivate the Make scenario — so we never hand such a URL to Make."""
    try:
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", "akylduu-poster/1.0")
        with urllib.request.urlopen(req, timeout=30, context=_SSL) as r:
            return (r.headers.get("Content-Type") or "").lower().startswith("image/")
    except Exception:
        return False


def _upload_image(path):
    """Host the card on the first service that returns a real IMAGE URL → public URL.
    catbox blocks datacenter IPs (HTTP 412), so the cloud relies on imgbb / 0x0.st /
    uguu; catbox still works from the owner's PC. imgbb (if IMGBB_API_KEY is set) is
    preferred — a clean, permanent URL. Each candidate is verified to actually serve
    image bytes before it's accepted, so a host that returns an HTML page is skipped."""
    for name, fn in [("github", _up_github_raw), ("imgbb", _up_imgbb),
                     ("x0.at", _up_x0at), ("envs.sh", _up_envssh), ("0x0.st", _up_0x0),
                     ("uguu", _up_uguu), ("catbox", _up_catbox)]:
        try:
            url = (fn(path) or "").strip()
        except Exception as e:
            log(f"  upload via {name} failed: {type(e).__name__}: {str(e)[:80]}")
            continue
        if not url.startswith("http"):
            continue
        if not _serves_image(url):
            log(f"  {name} returned a non-image URL — skipping ({url[:60]})")
            continue
        log(f"card hosted via {name}: {url}")
        return url
    return ""


def card_image_url(message, mode):
    """Render a branded Pillow card for the post and return a public image URL (for Instagram)."""
    try:
        text, author, kind = _card_fields(message, mode)
        path = _render_card(text, author, kind)
        url = _upload_image(path)
        log(f"card image: {url or 'FAILED'}")
        return url
    except Exception as e:
        log(f"card image failed: {type(e).__name__}: {e}")
        return ""


def for_threads(text, limit=490):
    """Threads caps posts at 500 chars — trim at a clean boundary and add an ellipsis."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("\n\n", "\n", ". ", " "):
        i = cut.rfind(sep)
        if i > limit * 0.6:
            return cut[:i].rstrip() + " …"
    return cut.rstrip() + " …"


def post_to_threads(text):
    """Publish a text post to Threads via the Threads API (create container → publish).
    Needs THREADS_TOKEN + THREADS_USER_ID in fb-akylduu/.env. Independent of Make."""
    token = os.environ.get("THREADS_TOKEN", "").strip()
    user_id = os.environ.get("THREADS_USER_ID", "").strip()
    if not (token and user_id):
        log("Threads: THREADS_TOKEN/THREADS_USER_ID not set — skipping")
        return False
    base = "https://graph.threads.net/v1.0/" + user_id
    try:
        created = post_form(base + "/threads",
                            {"media_type": "TEXT", "text": text[:490], "access_token": token})
        cid = created.get("id")
        if not cid:
            log(f"Threads: no creation id ({created})")
            return False
        time.sleep(3)  # Meta recommends a short wait before publishing
        pub = post_form(base + "/threads_publish", {"creation_id": cid, "access_token": token})
        ok = bool(pub.get("id"))
        log(f"Threads: published id={pub.get('id')}" if ok else f"Threads publish failed ({pub})")
        return ok
    except Exception as e:
        log(f"Threads error: {type(e).__name__}: {e}")
        return False


def send_to_make(url, payload, retries=3):
    """POST the post JSON to a Make.com webhook (which fans it out to FB/IG/Threads)."""
    data = json.dumps(payload).encode("utf-8")
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=30, context=_SSL) as r:
                r.read()  # Make returns plain text "Accepted" — body not needed
            return True
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt < retries:
                log(f"  Make net error {type(e).__name__} ({attempt}/{retries}) — retry")
                time.sleep(2 * attempt)
                continue
            log(f"Make webhook failed: {e}")
            return False


# ── content builders ─────────────────────────────────────────────────────────
def tavily_search(api_key):
    out = post_json("https://api.tavily.com/search",
                    {"query": TAVILY_QUERY, "search_depth": "advanced", "max_results": 8,
                     "include_raw_content": True},
                    {"Authorization": f"Bearer {api_key}"})
    return out.get("results", [])


def live_market():
    """Verified, real-time prices from Binance (so the post never invents a price)."""
    rows = []
    for sym, label in [("BTCUSDT", "Bitcoin (BTC)"), ("ETHUSDT", "Ethereum (ETH)")]:
        for host in BINANCE_HOSTS:
            try:
                with urllib.request.urlopen(f"{host}/api/v3/ticker/24hr?symbol={sym}", timeout=20) as r:
                    d = json.loads(r.read().decode("utf-8"))
                rows.append((label, float(d["lastPrice"]), float(d["priceChangePercent"])))
                break
            except Exception:
                continue
    return rows


NEWS_PROMPT = """Сен "Акылдуу Акча" аттуу каржы-билим берүү Facebook баракчасынын редактору болосуң.
Төмөндөгү ТАКТАЛГАН БААЛАР жана жаңылыктардын негизинде ТАЗА КЫРГЫЗЧА бир Facebook посту жаз.

⚠️ ТАКТЫК — ЭҢ МААНИЛҮҮ ЭРЕЖЕ:
- Баа/пайыз/сан жазганда ТЕК ГАНА "ТАКТАЛГАН БААЛАР" блогундагы сандарды колдон. Башка эч бир
  конкреттүү бааны, пайызды, сумманы ЖАЗБА (ойдон чыгарба, жаңылыктардагы эски сандарды көчүрбө).
- Постту Bitcoin'дин ТАКТАЛГАН азыркы баасы менен башта.
- Жаңылыктарды сапаттык түрдө сүрөттө (эмне болуп жатат), так сан керек болсо "маалымат боюнча" деп
  белгиле же такыр жазба. Божомолдонгон сандан качуу.

Башка талаптар:
- Таза кыргыз тамгалары (ү, ө, ң, и, й). Орусча/англисче сөздөрдү аз колдон.
- Кыска, кызыктуу: тартуучу баш сөз + 3-4 пункт (эмодзи менен) + 1 ой жүгүрткөн суроо.
- Атайын аталыштарды (Bitcoin, Nvidia, Fed, BTC, ETH) түп нускада калтыр.
- Акырында хэштег: #АкылдууАкча #Каржы #Крипто #Инвестиция
- Инвестиция кеңешин БЕРБЕ ("сатып ал/сат" деп айтпа) — факт жана түшүндүрмө гана.
- ~700 белгиден ашпасын.

ТАКТАЛГАН БААЛАР (реалдуу, Binance, {now}):
{market}

Жаңылыктар (темалар үчүн; сандарына ишенбе):
{data}"""


def gen_news():
    tav = os.environ.get("TAVILY_API_KEY", "").strip()
    oai = os.environ.get("OPENAI_API_KEY", "").strip()
    if not (tav and oai):
        return None, "TAVILY_API_KEY/OPENAI_API_KEY not set (telegram-news-bot/.env)"
    log("news: fetching live prices (Binance)...")
    market = live_market()
    if not market:
        return None, "could not fetch live market data from Binance"
    mkt_lines = "\n".join(
        f"- {label}: ${price:,.0f} (24 саатта {chg:+.1f}%)" for label, price, chg in market)
    log("news: " + " · ".join(f"{l.split()[0]} ${p:,.0f}" for l, p, _ in market))
    log("news: Tavily searching...")
    results = tavily_search(tav)
    log(f"news: {len(results)} results")
    data = "\n\n".join(f"{r.get('title','')}: {r.get('content','')}" for r in results)
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    prompt = NEWS_PROMPT.format(now=now, market=mkt_lines, data=data[:6000])
    log("news: OpenAI writing...")
    out = post_json("https://api.openai.com/v1/chat/completions",
                    {"model": OPENAI_MODEL, "messages": [{"role": "user", "content": prompt}]},
                    {"Authorization": f"Bearer {oai}"})
    return out["choices"][0]["message"]["content"].strip(), None


# ── Kyrgyzstan-localized posts (som, Bishkek/Osh, local life) ────────────────────
KG_TOPICS = [
    "«10 000 сом менен эмне кылса болот?» — акылдуу бюджеттөө",
    "Бишкекте жашап айлыктан акча чогултуунун жолдору",
    "Кредит жана рассрочка тузагынан качуу",
    "Банк депозити жана өзгөчө кырдаал фонду (3–6 айлык чыгым)",
    "Айлыкты 50/30/20 эрежеси менен бөлүштүрүү",
    "«Биринчи өзүңө төлө» — айлык келгенде алгач топто",
    "Студентке/жашка акча башкаруу (стипендия менен)",
    "Кошумча киреше идеялары (Бишкек/Ош шартында)",
    "Көмүскө «кичине» чыгымдарды табуу (кофе, такси, жазылуулар)",
    "Үй-бүлөлүк бюджетти чогуу жүргүзүү",
    "Тойго/чоң максатка акча чогултуу планы",
    "Накталай эмес төлөмдөрдө акчаны көзөмөлдөө",
]

KG_PROMPT = """Сен "Акылдуу Акча" аттуу КЫРГЫЗ каржы-билим берүү баракчасынын редакторусуң.
КЫРГЫЗСТАНДЫН жергиликтүү турмушуна ЫЛАЙЫКТАШТЫРЫЛГАН бир кыска пост жаз.

Бүгүнкү тема: {topic}

ЭРЕЖЕЛЕР:
- Жергиликтүү: СОМ менен мисалдар, Бишкек/Ош/Кыргызстан турмушу.
- ⚠️ ТАКТЫК: конкреттүү АЗЫРКЫ баа/айлык/пайыз/статистиканы ФАКТ катары ЖАЗБА (алар өзгөрөт).
  Керек болсо "мисалы", "болжол менен" деп ТЕГЕРЕК, иллюстрациялык сан колдон.
- Таза кыргызча (ү ө ң и й), орусча/англисче сөздөрдү аз колдон.
- Инвестиция/каржы кеңешин БЕРБЕ ("мынаны сатып ал/сал" дебе) — жалпы билим, практикалык кадам гана.
- Формат: тартуучу баш сөз (1 сап) + 3-4 практикалык пункт (эмодзи менен) + 1 ой жүгүрткөн суроо.
- Акырында так ушул хэштег: #АкылдууАкча #Каржы #Кыргызстан #Сом
- ~600 белгиден ашпасын. Башка эч нерсе кошпо (түшүндүрмө, тырмакча жок)."""

# Hand-written fallbacks used when OpenAI is unavailable (so the daily KG slot never misses).
KG_FALLBACK = [
    ("💰 10 000 сом менен эмне кылса болот?\n\n"
     "1️⃣ Алгач ~2 000 сомду четке ал — өзгөчө кырдаал фонду.\n"
     "2️⃣ Негизги чыгымды пландан: тамак, жол, байланыш.\n"
     "3️⃣ «Кичине» чыгымдарды эсепте — кофе, такси тез эле миңдерге айланат.\n"
     "4️⃣ Калганын жоготпой, кийинки айга көчүр.\n\n"
     "💡 Көп акча эмес, аны башкаруу маанилүү.\n\n"
     "Сенде 10 000 сом болсо, биринчи эмнеге жумшайсың? 🤔\n\n"
     "#АкылдууАкча #Каржы #Кыргызстан #Сом"),
    ("🏙 Бишкекте жашап акча кантип чогултса болот?\n\n"
     "1️⃣ Айлык келери менен бир бөлүгүн (мисалы 10%) өзүнчө кой.\n"
     "2️⃣ Үйдө тамак жаса — сырттан жегенге караганда айына көп үнөмдөйт.\n"
     "3️⃣ Маршрутка/такси чыгымын жумалап эсепте.\n"
     "4️⃣ Жазылууларды (стриминг ж.б.) карап чык — колдонбогонун өчүр.\n\n"
     "Чогултуу — көп тапкандан эмес, аз коротуудан башталат. 💡\n\n"
     "Сенин эң чоң ай сайынкы чыгымың кайсы? 🤔\n\n"
     "#АкылдууАкча #Каржы #Кыргызстан #Сом"),
    ("⚠️ Кредит жана рассрочкадан мурда ойлон\n\n"
     "1️⃣ «Каалоо» үчүн кредит алба — тек гана зарыл нерсеге.\n"
     "2️⃣ Ай сайынкы төлөм айлыгыңдын 30%дан ашпасын.\n"
     "3️⃣ Рассрочканын «0%» деп жарнамаланганы да жашыруун төлөмдүү болушу мүмкүн — шартын оку.\n"
     "4️⃣ Мүмкүн болсо чогултуп, накталай ал — тынч уктайсың.\n\n"
     "Карыз — куралы, кул эмес. 💡\n\n"
     "Акыркы жолу эмнеге рассрочка алдың? 🤔\n\n"
     "#АкылдууАкча #Каржы #Кыргызстан #Сом"),
    ("💡 «Биринчи өзүңө төлө» эрежеси\n\n"
     "1️⃣ Айлык келгенде алгач өзүңө — топтомго бир бөлүгүн бөл.\n"
     "2️⃣ Калганы менен жаша, тескерисинче эмес.\n"
     "3️⃣ Мисалы ар айдан 500–1000 сом да жылдын аягында сезилет.\n"
     "4️⃣ Автоматтык кылсаң — унутпайсың, азгырылбайсың.\n\n"
     "Байлык — калганды топтоодон эмес, адегенде топтоодон башталат. 🌱\n\n"
     "Ай сайын өзүңө канча төлөй аласың? 🤔\n\n"
     "#АкылдууАкча #Каржы #Кыргызстан #Сом"),
    ("🎯 Чоң максатка акча чогултуу планы\n\n"
     "1️⃣ Максатты так жаз: канча сом, качанга чейин.\n"
     "2️⃣ Аны айларга бөл — ар айда канча керек экенин бил.\n"
     "3️⃣ Өзүнчө «конверт» же өзүнчө эсеп ач, аралаштырба.\n"
     "4️⃣ Ар жетишкендикти белгиле — мотивация өсөт.\n\n"
     "Максатсыз акча ээрип кетет, пландуу акча — топтолот. 💪\n\n"
     "Азыр кандай максатка чогултуп жатасың? 🤔\n\n"
     "#АкылдууАкча #Каржы #Кыргызстан #Сом"),
]


def gen_kg():
    """A Kyrgyzstan-localized finance post (som, Bishkek/Osh). OpenAI for variety; a
    curated fallback so the daily slot never misses. News-style data is never invented."""
    oai = os.environ.get("OPENAI_API_KEY", "").strip()
    if oai:
        try:
            topic = random.choice(KG_TOPICS)
            log(f"kg: topic = {topic[:45]}")
            out = post_json("https://api.openai.com/v1/chat/completions",
                            {"model": OPENAI_MODEL,
                             "messages": [{"role": "user", "content": KG_PROMPT.format(topic=topic)}]},
                            {"Authorization": f"Bearer {oai}"})
            text = out["choices"][0]["message"]["content"].strip()
            if text:
                return text, None
        except Exception as e:
            log(f"kg: OpenAI failed ({type(e).__name__}) — using curated fallback")
    return _pick_fresh(KG_FALLBACK, "kg", lambda s: s), None


def gen_quote():
    quote, author = _pick_fresh(QUOTES, "quote", lambda q: q[0])
    text = (f"💬 «{quote}»\n\n— {author}\n\n"
            f"Акчага болгон туура көз караш — байлыктын биринчи кадамы. 💡\n\n"
            f"#АкылдууАкча #Цитата #Каржы #Акыл")
    return text, None


_queue_file = None  # set by gen_story when a queued (agent-written) item is used


def gen_story():
    """Prefer an agent-written story from the queue; fall back to a verified curated one."""
    global _queue_file
    _queue_file = None
    try:
        items = sorted(f for f in os.listdir(QUEUE_DIR) if f.endswith(".txt")) if os.path.isdir(QUEUE_DIR) else []
    except Exception:
        items = []
    if items:
        path = os.path.join(QUEUE_DIR, items[0])
        try:
            text = open(path, encoding="utf-8").read().strip()
            if text:
                _queue_file = path
                log(f"story: from queue ({items[0]})")
                return text, None
        except Exception as e:
            log(f"story: queue read failed ({e})")
    log("story: queue empty — using a curated (verified) story")
    return _pick_fresh(STORIES, "story", lambda s: s), None


def gen_lesson():
    return _pick_fresh(LESSONS, "lesson", lambda s: s), None


def archive_queue_file():
    """Move the consumed queue item into posted/ AFTER a successful publish."""
    global _queue_file
    if not _queue_file:
        return
    try:
        os.makedirs(POSTED_DIR, exist_ok=True)
        os.replace(_queue_file, os.path.join(POSTED_DIR, os.path.basename(_queue_file)))
        log(f"story: archived {os.path.basename(_queue_file)} -> posted/")
    except Exception as e:
        log(f"story: archive failed ({e})")
    _queue_file = None


# ── Facebook posting ─────────────────────────────────────────────────────────
def fb_post_text(page_id, token, message):
    return post_form(f"{GRAPH}/{page_id}/feed", {"message": message, "access_token": token})


def fb_post_photo(page_id, token, image_url, caption):
    return post_form(f"{GRAPH}/{page_id}/photos",
                     {"url": image_url, "caption": caption, "access_token": token})


# ── main ───────────────────────────────────────────────────────────────────────
def wait_for_network(timeout_sec=300, interval=10):
    """Block until the internet is reachable (DNS + TCP), or give up after timeout.
    A scheduled run can fire before Wi-Fi/DNS is up; without this it dies instantly
    with getaddrinfo/ENOTFOUND (and the card upload to catbox times out). Returns
    True once online, False if it timed out."""
    import socket
    probes = [("hook.us2.make.com", 443), ("catbox.moe", 443),
              ("1.1.1.1", 443), ("8.8.8.8", 53)]
    deadline = time.time() + timeout_sec
    waited = False
    while time.time() < deadline:
        for host, port in probes:
            try:
                with socket.create_connection((host, port), timeout=3):
                    if waited:
                        log("network: online — proceeding")
                    return True
            except OSError:
                continue
        waited = True
        log("network: not ready yet — waiting 10s...")
        time.sleep(interval)
    log("network: still offline after wait — giving up this run")
    return False


def main():
    load_env(SHARED_ENV)
    load_env(LOCAL_ENV)
    webhook = os.environ.get("MAKE_WEBHOOK_URL", "").strip()
    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    token = os.environ.get("FB_PAGE_TOKEN", "").strip()

    mode = sys.argv[1] if len(sys.argv) > 1 else random.choice(["story", "quote", "lesson"])
    # News mode is retired (owner wants no Bitcoin/crypto content). The schedule still
    # sends "news" for two slots, so remap it to an educational post instead.
    if mode == "news":
        mode = random.choice(["story", "quote", "lesson"])
    builders = {"news": gen_news, "story": gen_story, "quote": gen_quote,
                "lesson": gen_lesson, "kg": gen_kg}
    build_fn = builders.get(mode, gen_quote)
    log(f"=== Акылдуу Акча poster: start (mode={mode}) ===")
    if not wait_for_network():
        sys.exit(1)
    try:
        message, err = build_fn()
        if err:
            log(f"content error: {err}")
            sys.exit(1)

        log("---- POST PREVIEW ----\n" + message + "\n----------------------")

        if webhook:
            # News goes to Facebook only (a text digest). Sending no image keeps it off
            # Instagram via Make's "has image" filter. Quote/story/lesson still get a card.
            image_url = "" if mode == "news" else card_image_url(message, mode)
            tt = for_threads(message)
            ok = send_to_make(webhook, {"type": mode, "text": message,
                                        "threads_text": tt, "image_url": image_url})
            log(f"Make webhook: sent ok={ok}")
            if ok:
                archive_queue_file()
            post_to_threads(tt)  # Threads via its own API (Make has no Threads module)
        elif page_id and token:
            resp = fb_post_text(page_id, token, message)
            log(f"Facebook: posted id={resp.get('id')}")
            archive_queue_file()
        else:
            log("DRY-RUN: no MAKE_WEBHOOK_URL and no FB token — not published. "
                "(Add MAKE_WEBHOOK_URL to fb-akylduu/.env to publish via Make.)")
        log("=== done ===")
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
