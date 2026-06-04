"""
SPIKE (throwaway): validate whether a real Windows Chrome (via Patchright) on the
home residential IP can submit one lead to the live Landingi form and have it land
in the funnel — and reveal what anti-bot / CAPTCHA actually fires at submit time.

Run with WINDOWS python (native Chrome):  python.exe run.py
Artifacts -> ./out/ (report.json + screenshots). Not production code.
"""
import os, sys, json, datetime
from patchright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out"); os.makedirs(OUT, exist_ok=True)
USERDATA = os.path.join(HERE, "userdata")

URL = "https://www.baharehvajed.ca/"
FIRST_NAME = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TEST_NAME", "Claude CaptchaTest")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("TEST_EMAIL", "srastgou+captchatest1@appficiencyinc.com")

CAPTCHA_HINTS = ["recaptcha", "gstatic.com/recaptcha", "google.com/recaptcha", "hcaptcha",
                 "turnstile", "challenges.cloudflare", "arkose", "funcaptcha", "datadome",
                 "perimeterx", "px-cdn", "/captcha"]

events, captcha_hits, submit_responses = [], [], []

def log(msg):
    line = f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True); events.append(line)

def on_request(req):
    u = req.url.lower()
    if any(h in u for h in CAPTCHA_HINTS):
        captcha_hits.append({"kind": "request", "method": req.method, "url": req.url})
        log(f"CAPTCHA-RELATED request: {req.method} {req.url}")

def on_response(resp):
    u = resp.url.lower()
    if "/submit/" in u:
        try: body = resp.text()[:2000]
        except Exception as e: body = f"<no body: {e}>"
        submit_responses.append({"status": resp.status, "url": resp.url, "body": body})
        log(f"SUBMIT response: {resp.status} {resp.url}")
    if any(h in u for h in CAPTCHA_HINTS):
        captcha_hits.append({"kind": "response", "status": resp.status, "url": resp.url})

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        USERDATA, channel="chrome", headless=False, no_viewport=True,
        args=["--start-maximized"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.on("request", on_request); page.on("response", on_response)

    log(f"navigating to {URL}")
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)

    try:
        present = page.evaluate("""() => ({
            grecaptcha: !!(window.grecaptcha || document.querySelector('script[src*=recaptcha], .g-recaptcha, iframe[src*=recaptcha]')),
            turnstile: !!(window.turnstile || document.querySelector('script[src*=turnstile], [class*=cf-turnstile]')),
            hcaptcha: !!(window.hcaptcha || document.querySelector('script[src*=hcaptcha], iframe[src*=hcaptcha]')),
        })""")
        log(f"DOM captcha presence at load: {present}")
    except Exception as e:
        log(f"captcha presence check error: {e}")

    page.screenshot(path=os.path.join(OUT, "01_loaded.png"))

    try:
        fn = page.locator('input[name="first_name"]').first
        fn.click(); fn.type(FIRST_NAME, delay=130); log(f"filled first_name='{FIRST_NAME}'")
    except Exception as e: log(f"first_name fill error: {e}")
    page.wait_for_timeout(900)
    try:
        em = page.locator('input[name="email"]').first
        em.click(); em.type(EMAIL, delay=115); log(f"filled email='{EMAIL}'")
    except Exception as e: log(f"email fill error: {e}")
    page.wait_for_timeout(700)
    try:
        page.locator('input[name="field[31]"]').first.check(force=True); log("checked consent (force)")
    except Exception as e:
        log(f"consent check error: {e}; trying label click")
        try:
            page.locator('label[for="kbbp8JSELidNiKzTUD0l1uQM7kP3iRAr"]').click(); log("clicked consent label")
        except Exception as e2: log(f"consent label click error: {e2}")
    try:
        hp = page.locator('input[name="_name_"]').first.input_value()
        log(f"honeypot _name_ value (must be empty): '{hp}'")
    except Exception as e: log(f"honeypot read error: {e}")

    page.screenshot(path=os.path.join(OUT, "02_filled.png"))
    page.wait_for_timeout(1100)

    pre_url = page.url
    try:
        with page.expect_response(lambda r: "/submit/" in r.url, timeout=20000):
            page.locator('form button[type="submit"]').first.click(); log("clicked submit")
    except Exception as e:
        log(f"submit / expect_response error: {e}")

    page.wait_for_timeout(6000)
    post_url = page.url
    log(f"url before={pre_url}  after={post_url}")
    try:
        txt = page.evaluate("() => document.body.innerText").strip()
        lines = [l.strip() for l in txt.splitlines() if l.strip()][:40]
        log("post-submit visible text: " + " | ".join(lines)[:900])
    except Exception as e: log(f"body text error: {e}")
    try:
        cap_frames = [f.url for f in page.frames if any(h in f.url.lower() for h in CAPTCHA_HINTS)]
        log(f"captcha iframes after submit: {cap_frames}")
    except Exception as e: log(f"frame check error: {e}")

    page.screenshot(path=os.path.join(OUT, "03_after.png"))

    json.dump({"url": URL, "email": EMAIL, "first_name": FIRST_NAME,
               "pre_url": pre_url, "post_url": post_url, "captcha_hits": captcha_hits,
               "submit_responses": submit_responses, "events": events},
              open(os.path.join(OUT, "report.json"), "w", encoding="utf-8"), indent=2)
    log(f"=== DONE. captcha_hits={len(captcha_hits)}  submit_responses={len(submit_responses)} ===")
    page.wait_for_timeout(2500)
    ctx.close()
