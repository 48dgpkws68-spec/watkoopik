#!/usr/bin/env python3
"""Prijsalarm voor watkoopik.nl (8 dec 2026).

Bezoeker laat bij een product een e-mailadres achter, bevestigt via een mail (dubbele opt-in)
en krijgt daarna een mail zodra de bol-prijs van dat product echt daalt.

  python3 app.py            webdienst op 127.0.0.1:PA_PORT (achter Caddy: formulier.1v1battles.com/pa/*)
  python3 app.py controle   dagelijkse prijscontrole (systemd-timer prijsalarm-controle.timer)
  python3 app.py stand      korte telling voor de beheerder
  python3 app.py testmail <adres>   een proefmail via Brevo (ook met AAN=0)

Alleen standaardbibliotheek. Schakelaar: AAN=1 en een SMTP_PASS (of DRY_RUN=1 voor tests).
Staat hij uit, dan antwoordt /pa/aanmelden met 503 en verstuurt de controle niets.
DRY_RUN=1: mails gaan niet de deur uit maar naar LOG_DIR/dryrun-mails.log.
Broncode op de Mac: watkoopik/tools/prijsalarm/ (zie PRIJSALARM.md). Server: /opt/prijsalarm.
"""
import datetime, hashlib, html, json, os, re, secrets, smtplib, sqlite3, ssl, sys, threading, time
import urllib.parse, urllib.request, zoneinfo
from email.message import EmailMessage
from email import policy as email_policy
from email.utils import formataddr, formatdate, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

env = os.environ.get
DATA = (env("STATE_DIRECTORY") or "/var/lib/prijsalarm").split(":")[0]
LOGDIR = (env("LOGS_DIRECTORY") or "/var/log/prijsalarm").split(":")[0]
DB = os.path.join(DATA, "prijsalarm.sqlite")
PORT = int(env("PA_PORT", "8955"))
AAN = env("AAN", "0").strip() == "1"
DRY_RUN = env("DRY_RUN", "0").strip() == "1"
SMTP_HOST = env("SMTP_HOST", "smtp-relay.brevo.com")
SMTP_PORT = int(env("SMTP_PORT", "587"))
SMTP_USER = env("SMTP_USER", "")
SMTP_PASS = env("SMTP_PASS", "")
FROM = env("FROM", "prijsalarm@watkoopik.nl")
REPLY_TO = env("REPLY_TO", "nick@4neon.nl")
BASE = env("PA_BASE", "https://formulier.1v1battles.com").rstrip("/")
SITE = "https://watkoopik.nl"
ORIGINS = {"https://watkoopik.nl", "https://www.watkoopik.nl"}
RAW = env("PA_RAW", "https://raw.githubusercontent.com/48dgpkws68-spec/watkoopik/main/data/%s.json")
MAX_PER_DAG = int(env("MAX_PER_DAG", "280"))   # Brevo gratis = 300 per dag, marge houden
DALING_PCT, DALING_EUR = 0.05, 5.0              # minstens 5% EN minstens 5 euro lager
RUST_DAGEN = 7                                  # max 1 prijsmail per alarm per 7 dagen
WACHT_DAGEN = 7                                 # onbevestigd na 7 dagen gewist
MAX_PER_ADRES = 25                              # actieve alarmen per e-mailadres
TZ = zoneinfo.ZoneInfo("Europe/Amsterdam")
lock = threading.RLock()
hits = {}

ACTIEF = AAN and (bool(SMTP_PASS) or DRY_RUN)
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,140}$")
EAN_RE = re.compile(r"^\d{8,14}$")


def nu():
    return datetime.datetime.now(TZ)


def log(regel):
    r = "%s %s" % (nu().strftime("%Y-%m-%d %H:%M:%S"), regel)
    print(regel, flush=True)
    try:
        with lock, open(os.path.join(LOGDIR, "prijsalarm.log"), "a", encoding="utf-8") as f:
            f.write(r + "\n")
    except OSError:
        pass


def verkort(email):  # nooit volledige adressen in het log
    naam, _, dom = email.partition("@")
    return naam[:2] + "***@" + dom


def eur(v):
    s = ("%.2f" % v).replace(".", ",")
    return "€ " + (s[:-3] if s.endswith(",00") else s)


# ---------- opslag ----------
def db():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db():
    os.makedirs(DATA, exist_ok=True)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS alarm (
          id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, email TEXT NOT NULL, ean TEXT NOT NULL, slug TEXT NOT NULL,
          naam TEXT NOT NULL, prijs_start REAL NOT NULL, prijs_ref REAL NOT NULL, status TEXT NOT NULL DEFAULT 'wacht',
          aangemaakt TEXT NOT NULL, bevestigd TEXT, laatste_mail TEXT, meldingen INTEGER NOT NULL DEFAULT 0,
          bevestigmails INTEGER NOT NULL DEFAULT 0, laatste_bevestigmail TEXT);
        CREATE INDEX IF NOT EXISTS alarm_email ON alarm(email);
        CREATE TABLE IF NOT EXISTS teller (dag TEXT PRIMARY KEY, n INTEGER NOT NULL);
        """)


def plek_vrij():
    """Dagteller voor Brevo: True en +1 als er vandaag nog ruimte is (max MAX_PER_DAG)."""
    dag = nu().date().isoformat()
    with lock, db() as c:
        c.execute("INSERT OR IGNORE INTO teller(dag, n) VALUES(?, 0)", (dag,))
        cur = c.execute("UPDATE teller SET n = n + 1 WHERE dag = ? AND n < ?", (dag, MAX_PER_DAG))
        return cur.rowcount == 1


# ---------- prijsdata uit de publieke repo ----------
_cache = {}


def gids(slug):
    t = time.time()
    if slug in _cache and t - _cache[slug][0] < 1800:
        return _cache[slug][1]
    req = urllib.request.Request(RAW % slug, headers={"User-Agent": "watkoopik-prijsalarm"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8"))
    _cache[slug] = (t, d)
    return d


def huidige_prijs(p):
    """De laatst door bol_sync gemeten bol-prijs, of None als die ontbreekt of te oud is (dan nooit mailen)."""
    ph = p.get("ph") or {}
    if not ph:
        return None
    laatste = max(ph)
    grens = (nu().date() - datetime.timedelta(days=2)).isoformat()
    if laatste < grens or laatste != p.get("synced"):  # synced zonder ph-regel van die dag = geen aanbod gemeten
        return None
    if p.get("ph_ean") and str(p["ph_ean"]) != str(p.get("ean")):
        return None
    v = ph[laatste]
    return float(v) if isinstance(v, (int, float)) and v > 0 else None


def zoek_product(slug, ean):
    d = gids(slug)
    for i, p in enumerate(d.get("products", [])):
        if str(p.get("ean") or "") == ean:
            return d, dict(p, rank=p.get("rank") or i + 1)
    return d, None


# ---------- mail ----------
def knop(url, tekst):
    return ("<a href='%s' style='display:inline-block;background:#0f5c4c;color:#ffffff;text-decoration:none;font-weight:bold;"
            "padding:13px 22px;border-radius:12px'>%s</a>" % (html.escape(url, True), html.escape(tekst)))


def omhulsel(inhoud, voet):
    return ("<div style='background:#fafaf7;padding:24px 12px'><div style='max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e9e6df;"
            "border-radius:16px;padding:26px 24px;font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.55;color:#10221d'>"
            "<div style='font-weight:bold;font-size:18px;margin-bottom:14px'>watkoopik<span style='color:#0f5c4c'>.nl</span></div>%s</div>"
            "<p style='max-width:520px;margin:14px auto 0;font-family:Arial,Helvetica,sans-serif;font-size:12px;line-height:1.5;color:#80908a'>%s</p></div>") % (inhoud, voet)


def verstuur(aan, onderwerp, tekst, html_body, afmeld=None, test=False):
    """True als de mail weg is (of in DRY_RUN in het logbestand staat). Telt mee voor de dagteller.
    test=True (alleen 'app.py testmail'): ook met AAN=0, zolang SMTP_PASS gezet is."""
    if not (ACTIEF or (test and SMTP_PASS)):
        log("mail NIET verstuurd (schakelaar uit) naar %s" % verkort(aan))
        return False
    if not plek_vrij():
        log("mail NIET verstuurd: daglimiet %d bereikt (%s)" % (MAX_PER_DAG, verkort(aan)))
        return False
    msg = EmailMessage(policy=email_policy.default.clone(max_line_length=300))  # lange List-Unsubscribe-URL niet coderen
    msg["Subject"] = onderwerp
    msg["From"] = formataddr(("watkoopik prijsalarm", FROM))
    msg["To"] = aan
    msg["Reply-To"] = REPLY_TO
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=FROM.split("@")[-1])
    msg["Auto-Submitted"] = "auto-generated"
    if afmeld:
        msg["List-Unsubscribe"] = "<%s>" % afmeld
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(tekst)
    msg.add_alternative(html_body, subtype="html")
    if DRY_RUN:
        with lock, open(os.path.join(LOGDIR, "dryrun-mails.log"), "a", encoding="utf-8") as f:
            f.write("===== %s DRY_RUN =====\n%s\n" % (nu().strftime("%Y-%m-%d %H:%M:%S"), msg.as_string()))
        log("mail DRY_RUN naar %s: %s" % (verkort(aan), onderwerp))
        return True
    for poging in (1, 2, 3):
        try:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(SMTP_USER, SMTP_PASS)
                s.send_message(msg)
            log("mail OK naar %s: %s" % (verkort(aan), onderwerp))
            return True
        except smtplib.SMTPResponseException as e:
            log("mail GEWEIGERD %s %s" % (e.smtp_code, str(e.smtp_error)[:160]))
            if 500 <= e.smtp_code < 600:
                return False
        except Exception as e:
            log("mail FOUT %s (poging %d)" % (type(e).__name__, poging))
        time.sleep(20 * poging)
    return False


def gids_url(slug, rank=None, bron="prijsalarm"):
    return "%s/beste/%s.html?utm_source=%s&utm_medium=email%s" % (SITE, slug, bron, ("#p%d" % rank) if rank else "")


def mail_bevestig(a):
    link = "%s/pa/bevestig?t=%s" % (BASE, a["token"])
    naam = a["naam"]
    tekst = ("Bevestig je prijsalarm\n\nJe hebt op watkoopik.nl een prijsalarm aangevraagd voor: %s (nu %s bij bol).\n\n"
             "Klik op deze link om het aan te zetten:\n%s\n\nHeb je dit niet zelf aangevraagd? Dan hoef je niets te doen. "
             "Zonder bevestiging wissen we dit e-mailadres binnen %d dagen.\n\nwatkoopik.nl" % (naam, eur(a["prijs_start"]), link, WACHT_DAGEN))
    inhoud = ("<h1 style='font-size:21px;margin:0 0 10px'>Bevestig je prijsalarm</h1>"
              "<p>Je hebt een prijsalarm aangevraagd voor <b>%s</b>. Nu kost hij <b>%s</b> bij bol.</p>"
              "<p>Zodra de prijs echt daalt, krijg je van ons een mail.</p><p style='margin:22px 0'>%s</p>"
              "<p style='color:#4d5f59;font-size:13px'>Heb je dit niet zelf aangevraagd? Dan hoef je niets te doen. "
              "Zonder bevestiging wissen we dit e-mailadres binnen %d dagen.</p>") % (html.escape(naam), eur(a["prijs_start"]), knop(link, "Ja, zet mijn prijsalarm aan"), WACHT_DAGEN)
    voet = "Je krijgt deze mail omdat iemand dit adres invulde bij een prijsalarm op watkoopik.nl."
    return verstuur(a["email"], "Bevestig je prijsalarm voor %s" % naam, tekst, omhulsel(inhoud, voet))


def mail_daling(a, nieuw, rank):
    afmeld = "%s/pa/afmelden?t=%s" % (BASE, a["token"])
    url = gids_url(a["slug"], rank)
    oud, naam = a["prijs_ref"], a["naam"]
    scheel = oud - nieuw
    tekst = ("Prijsdaling bij bol: %s\n\nWas %s, nu %s. Dat is %s (%d%%) minder.\n\nBekijk het product in onze vergelijking:\n%s\n\n"
             "Prijzen veranderen snel: de prijs bij bol is leidend.\n\n"
             "Je krijgt deze mail omdat je op watkoopik.nl een prijsalarm hebt aangezet voor dit product.\nAfmelden (wist je gegevens): %s\n" % (
                 naam, eur(oud), eur(nieuw), eur(scheel), round(scheel / oud * 100), url, afmeld))
    inhoud = ("<p style='margin:0 0 6px;color:#0f5c4c;font-weight:bold'>Prijsalarm</p><h1 style='font-size:21px;margin:0 0 12px'>%s is goedkoper bij bol</h1>"
              "<p style='font-size:17px'><span style='color:#80908a;text-decoration:line-through'>%s</span> &nbsp;<b style='font-size:22px'>%s</b></p>"
              "<p>Dat is <b>%s (%d%%)</b> minder dan toen je het alarm aanzette of dan bij onze vorige mail.</p>"
              "<p style='margin:22px 0'>%s</p><p style='color:#4d5f59;font-size:13px'>We meten de prijs elke dag bij bol. Prijzen veranderen snel: de prijs bij bol is leidend.</p>") % (
                  html.escape(naam), eur(oud), eur(nieuw), eur(scheel), round(scheel / oud * 100), knop(url, "Bekijk in onze vergelijking"))
    voet = ("Je krijgt deze mail omdat je op watkoopik.nl een prijsalarm hebt aangezet voor dit product. "
            "<a href='%s' style='color:#80908a'>Afmelden</a> wist je gegevens meteen.") % html.escape(afmeld, True)
    return verstuur(a["email"], "Prijsdaling: %s nu %s" % (naam, eur(nieuw)), tekst, omhulsel(inhoud, voet), afmeld)


# ---------- webdienst ----------
def pagina_html(titel, tekst, knop_html=""):
    return ("<!doctype html><html lang='nl'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta name='robots' content='noindex,nofollow'><title>%s | watkoopik</title>"
            "<body style='margin:0;background:#fafaf7;color:#10221d;font-family:Arial,Helvetica,sans-serif'>"
            "<div style='max-width:520px;margin:12vh auto;padding:0 20px;text-align:center'>"
            "<p style='font-weight:bold;font-size:18px'>watkoopik<span style='color:#0f5c4c'>.nl</span></p>"
            "<h1 style='font-size:24px'>%s</h1><p style='color:#4d5f59;line-height:1.55'>%s</p>%s"
            "<p style='margin-top:28px'><a href='%s' style='color:#0f5c4c'>Naar watkoopik.nl</a></p></div></body></html>") % (titel, titel, tekst, knop_html, SITE)


def formknop(actie, token, tekst, extra=""):
    return ("<form method='post' action='%s' style='margin:18px 0'><input type='hidden' name='t' value='%s'>%s"
            "<button type='submit' style='font:inherit;font-weight:bold;background:#0f5c4c;color:#fff;border:0;border-radius:12px;padding:13px 22px;cursor:pointer'>%s</button></form>") % (
                actie, html.escape(token, True), extra, html.escape(tekst))


class Handler(BaseHTTPRequestHandler):
    server_version = "prijsalarm"
    sys_version = ""

    def log_message(self, *a):
        pass

    def cors(self):
        o = self.headers.get("Origin", "")
        return {"Access-Control-Allow-Origin": o, "Vary": "Origin"} if o in ORIGINS else {"Vary": "Origin"}

    def stuur(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def antwoord(self, code, bericht, titel=None):
        """JSON voor fetch (Accept: application/json), anders een gewone pagina (formulier zonder JavaScript)."""
        if "application/json" in (self.headers.get("Accept") or ""):
            return self.stuur(code, json.dumps({"ok": code == 200, "bericht": bericht}, ensure_ascii=False), "application/json; charset=utf-8", self.cors())
        return self.stuur(code, pagina_html(titel or ("Bijna klaar" if code == 200 else "Dat lukte niet"), html.escape(bericht)), extra=self.cors())

    def ip(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def te_vaak(self, sleutel, max_n, venster):
        t = time.time()
        with lock:
            recent = [x for x in hits.get(sleutel, []) if t - x < venster]
            recent.append(t)
            hits[sleutel] = recent
            if len(hits) > 20000:
                hits.clear()
        return len(recent) > max_n

    def lees_form(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = 0
        if n <= 0 or n > 4000:
            return None
        ruw = self.rfile.read(n).decode("utf-8", "replace")
        if (self.headers.get("Content-Type") or "").startswith("application/json"):
            try:
                d = json.loads(ruw)
                return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else None
            except ValueError:
                return None
        return {k: v[0] for k, v in urllib.parse.parse_qs(ruw, keep_blank_values=True).items()}

    def do_OPTIONS(self):
        h = self.cors()
        if "Access-Control-Allow-Origin" in h:
            h.update({"Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type, Accept", "Access-Control-Max-Age": "86400"})
        self.send_response(204)
        for k, v in h.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        t = (q.get("t", [""])[0] or "")[:80]
        if u.path == "/pa/ok":
            return self.stuur(200, json.dumps({"ok": True, "aan": ACTIEF}), "application/json")
        # GET toont alleen een knop: virusscanners in mailboxen openen links vanzelf, een POST doen ze niet
        if u.path == "/pa/bevestig":
            a = self.alarm(t)
            if not a:
                return self.stuur(404, pagina_html("Link verlopen", "Deze link werkt niet meer. Zet het prijsalarm opnieuw aan op watkoopik.nl."))
            if a["status"] == "actief":
                return self.stuur(200, pagina_html("Je prijsalarm staat al aan", "Voor %s. We mailen je zodra de prijs echt daalt." % html.escape(a["naam"])))
            return self.stuur(200, pagina_html("Prijsalarm bevestigen", "Voor <b>%s</b>, nu %s bij bol." % (html.escape(a["naam"]), eur(a["prijs_start"])), formknop("/pa/bevestig", t, "Ja, zet mijn prijsalarm aan")))
        if u.path == "/pa/afmelden":
            a = self.alarm(t)
            if not a:
                return self.stuur(200, pagina_html("Je bent afgemeld", "Dit prijsalarm bestaat niet meer. Je gegevens zijn gewist."))
            extra = "<label style='display:block;margin:6px 0 14px;color:#4d5f59;font-size:14px'><input type='checkbox' name='alles' value='1'> Ook al mijn andere prijsalarmen stoppen</label>"
            return self.stuur(200, pagina_html("Prijsalarm stoppen", "Voor <b>%s</b>. Afmelden wist je e-mailadres bij dit alarm meteen." % html.escape(a["naam"]), formknop("/pa/afmelden", t, "Afmelden", extra)))
        if u.path in ("/pa", "/pa/"):
            return self.stuur(302, "", extra={"Location": SITE})
        self.stuur(404, pagina_html("Niet gevonden", "Deze pagina bestaat niet."))

    def alarm(self, t):
        if not t or not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", t):
            return None
        with db() as c:
            return c.execute("SELECT * FROM alarm WHERE token = ?", (t,)).fetchone()

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/pa/aanmelden":
            return self.aanmelden()
        if u.path in ("/pa/bevestig", "/pa/afmelden"):
            q = urllib.parse.parse_qs(u.query)
            form = self.lees_form() or {}
            t = (form.get("t") or q.get("t", [""])[0] or "")[:80]   # One-Click (RFC 8058) post naar ?t=... met body List-Unsubscribe=One-Click
            a = self.alarm(t)
            if u.path == "/pa/bevestig":
                if not a:
                    return self.stuur(404, pagina_html("Link verlopen", "Deze link werkt niet meer. Zet het prijsalarm opnieuw aan op watkoopik.nl."))
                with lock, db() as c:
                    c.execute("UPDATE alarm SET status = 'actief', bevestigd = COALESCE(bevestigd, ?) WHERE id = ?", (nu().isoformat(timespec="seconds"), a["id"]))
                log("bevestigd #%d %s %s" % (a["id"], a["slug"], verkort(a["email"])))
                return self.stuur(200, pagina_html("Je prijsalarm staat aan", "We houden de bol-prijs van <b>%s</b> elke dag in de gaten en mailen je zodra hij echt daalt. Elke mail heeft een afmeldlink." % html.escape(a["naam"]),
                                                   "<p><a href='%s' style='color:#0f5c4c'>Terug naar de vergelijking</a></p>" % html.escape(gids_url(a["slug"], bron="prijsalarm-bevestigd"), True)))
            if a:
                with lock, db() as c:
                    if form.get("alles") == "1":
                        n = c.execute("DELETE FROM alarm WHERE email = ?", (a["email"],)).rowcount
                    else:
                        n = c.execute("DELETE FROM alarm WHERE id = ?", (a["id"],)).rowcount
                log("afgemeld #%d (%d alarm%s gewist)" % (a["id"], n, "" if n == 1 else "en"))
            return self.stuur(200, pagina_html("Je bent afgemeld", "Je krijgt geen prijsmails meer voor dit alarm. Je gegevens zijn gewist."))
        self.stuur(404, pagina_html("Niet gevonden", "Deze pagina bestaat niet."))

    def aanmelden(self):
        if not ACTIEF:
            return self.antwoord(503, "Het prijsalarm is nog niet beschikbaar.")
        o = self.headers.get("Origin") or self.headers.get("Referer") or ""
        try:
            herkomst = "%s://%s" % (urllib.parse.urlparse(o).scheme, urllib.parse.urlparse(o).hostname)
        except ValueError:
            herkomst = ""
        if herkomst not in ORIGINS:
            return self.antwoord(403, "Dit formulier werkt alleen vanaf watkoopik.nl.")
        ip = self.ip()
        if self.te_vaak("ip:" + ip, 6, 600) or self.te_vaak("ipdag:" + ip, 30, 86400):
            return self.antwoord(429, "Je hebt net al een paar alarmen aangezet. Probeer het over tien minuten opnieuw.")
        f = self.lees_form()
        if f is None:
            return self.antwoord(400, "Er ging iets mis met het formulier. Probeer het opnieuw.")
        if (f.get("website") or "").strip():
            log("honeypot gevuld, genegeerd")
            return self.antwoord(200, "Check je mail om je prijsalarm te bevestigen. Niets gezien? Kijk ook bij je ongewenste mail.")
        email = (f.get("email") or "").strip().lower()
        ean = re.sub(r"\D", "", f.get("ean") or "")
        slug = (f.get("slug") or "").strip()
        naam = re.sub(r"\s+", " ", (f.get("naam") or "")).strip()[:160]
        try:
            prijs_klant = float((f.get("prijs") or "0").replace(",", "."))
        except ValueError:
            prijs_klant = 0.0
        if len(email) > 254 or not EMAIL_RE.match(email) or ".." in email:
            return self.antwoord(400, "Dat e-mailadres klopt niet. Kijk het even na.")
        if not EAN_RE.match(ean) or not SLUG_RE.match(slug):
            return self.antwoord(400, "Dit product kennen we niet. Ververs de pagina en probeer het opnieuw.")
        if self.te_vaak("mail:" + email, 3, 86400):
            return self.antwoord(429, "Voor dit e-mailadres zijn vandaag al genoeg bevestigingsmails verstuurd. Probeer het morgen opnieuw.")
        # product en prijs altijd uit onze eigen data, niet uit het formulier
        try:
            d, p = zoek_product(slug, ean)
        except Exception as e:
            log("gidsdata %s niet op te halen: %s" % (slug, type(e).__name__))
            return self.antwoord(503, "Het prijsalarm is even niet bereikbaar. Probeer het later opnieuw.")
        if not p:
            return self.antwoord(400, "Dit product staat niet meer in de vergelijking. Ververs de pagina.")
        prijs = huidige_prijs(p) or (float(p["price"]) if isinstance(p.get("price"), (int, float)) and p["price"] > 0 else None)
        if not prijs:
            return self.antwoord(400, "Voor dit product hebben we nu geen bol-prijs. Probeer het later opnieuw.")
        naam = ("%s %s" % (p.get("brand", ""), p.get("name", ""))).strip()[:160] or naam or "dit product"
        with lock, db() as c:
            bestaand = c.execute("SELECT * FROM alarm WHERE email = ? AND ean = ? AND slug = ?", (email, ean, slug)).fetchone()
            if bestaand and bestaand["status"] == "actief":
                a = None   # staat al aan: niets doen, zelfde antwoord (verraadt niet of een adres al bekend is)
            elif bestaand:
                c.execute("UPDATE alarm SET prijs_start = ?, prijs_ref = ?, naam = ? WHERE id = ?", (prijs, prijs, naam, bestaand["id"]))
                a = dict(bestaand, prijs_start=prijs, prijs_ref=prijs, naam=naam)
            else:
                n_act = c.execute("SELECT COUNT(*) FROM alarm WHERE email = ?", (email,)).fetchone()[0]
                if n_act >= MAX_PER_ADRES:
                    a = None
                    log("max %d alarmen voor %s" % (MAX_PER_ADRES, verkort(email)))
                else:
                    tok = secrets.token_urlsafe(24)
                    c.execute("INSERT INTO alarm(token, email, ean, slug, naam, prijs_start, prijs_ref, aangemaakt) VALUES(?,?,?,?,?,?,?,?)",
                              (tok, email, ean, slug, naam, prijs, prijs, nu().isoformat(timespec="seconds")))
                    a = dict(c.execute("SELECT * FROM alarm WHERE token = ?", (tok,)).fetchone())
        if a:
            log("aanmelding #%d %s %s %s (klant zag %s)" % (a["id"], slug, ean, eur(prijs), eur(prijs_klant) if prijs_klant else "?"))
            ok = mail_bevestig(a)
            if ok:
                with lock, db() as c:
                    c.execute("UPDATE alarm SET bevestigmails = bevestigmails + 1, laatste_bevestigmail = ? WHERE id = ?", (nu().isoformat(timespec="seconds"), a["id"]))
            else:
                return self.antwoord(503, "We konden nu geen bevestigingsmail sturen. Probeer het later opnieuw.")
        return self.antwoord(200, "Check je mail om je prijsalarm te bevestigen. Niets gezien? Kijk ook bij je ongewenste mail.")


# ---------- dagelijkse controle ----------
def controle():
    init_db()
    if not ACTIEF:
        log("controle: schakelaar uit (AAN=%s, SMTP_PASS %s, DRY_RUN=%s), niets gedaan" % ("1" if AAN else "0", "gezet" if SMTP_PASS else "leeg", "1" if DRY_RUN else "0"))
        return
    grens = (nu() - datetime.timedelta(days=WACHT_DAGEN)).isoformat(timespec="seconds")
    with lock, db() as c:
        weg = c.execute("DELETE FROM alarm WHERE status = 'wacht' AND aangemaakt < ?", (grens,)).rowcount
        rijen = [dict(r) for r in c.execute("SELECT * FROM alarm WHERE status = 'actief' ORDER BY slug, id")]
    if weg:
        log("controle: %d onbevestigde aanmelding(en) ouder dan %d dagen gewist" % (weg, WACHT_DAGEN))
    stats = {"alarmen": len(rijen), "gemaild": 0, "geen_prijs": 0, "rust": 0, "geen_daling": 0, "weg_uit_gids": 0, "fout": 0, "limiet": 0}
    rust_grens = nu() - datetime.timedelta(days=RUST_DAGEN)
    for a in rijen:
        try:
            d, p = zoek_product(a["slug"], a["ean"])
        except Exception as e:
            stats["fout"] += 1
            log("controle: %s niet op te halen (%s)" % (a["slug"], type(e).__name__))
            continue
        if not p:
            stats["weg_uit_gids"] += 1
            continue
        nieuw = huidige_prijs(p)
        if not nieuw:
            stats["geen_prijs"] += 1
            continue
        ref = a["prijs_ref"]
        if not (nieuw <= ref * (1 - DALING_PCT) + 1e-9 and ref - nieuw >= DALING_EUR - 1e-9):
            stats["geen_daling"] += 1
            continue
        if a["laatste_mail"] and datetime.datetime.fromisoformat(a["laatste_mail"]) > rust_grens:
            stats["rust"] += 1
            continue
        if mail_daling(a, nieuw, p.get("rank")):
            stats["gemaild"] += 1
            with lock, db() as c:
                c.execute("UPDATE alarm SET prijs_ref = ?, laatste_mail = ?, meldingen = meldingen + 1 WHERE id = ?", (nieuw, nu().isoformat(timespec="seconds"), a["id"]))
            log("controle: #%d %s %s -> %s gemaild" % (a["id"], a["slug"], eur(ref), eur(nieuw)))
        else:
            stats["limiet"] += 1
    log("controle klaar: " + ", ".join("%s %d" % kv for kv in stats.items()))


def testmail(adres):
    """Eén proefmail via Brevo, ook met AAN=0. Gebruikt door tools/prijsalarm_sleutel.sh."""
    if not EMAIL_RE.match(adres or ""):
        print("Geen geldig e-mailadres."); return
    inhoud = "<h1 style='font-size:21px;margin:0 0 10px'>Proefmail prijsalarm</h1><p>Deze mail komt via Brevo. Staat hij niet in je spam, dan werkt de verzending.</p>"
    ok = verstuur(adres, "Proefmail watkoopik prijsalarm", "Proefmail prijsalarm: deze mail komt via Brevo.", omhulsel(inhoud, "Proefmail van de beheerder."), test=True)
    print("Proefmail verstuurd." if ok else "Proefmail NIET verstuurd, kijk in /var/log/prijsalarm/prijsalarm.log")


def stand():
    init_db()
    with db() as c:
        r = c.execute("SELECT status, COUNT(*) n, SUM(meldingen) m FROM alarm GROUP BY status").fetchall()
        t = c.execute("SELECT * FROM teller ORDER BY dag DESC LIMIT 7").fetchall()
    print("schakelaar:", "AAN" if ACTIEF else "UIT", "(DRY_RUN)" if DRY_RUN else "")
    for x in r:
        print("  %-7s %d alarmen, %d prijsmails" % (x["status"], x["n"], x["m"] or 0))
    for x in t:
        print("  mails %s: %d" % (x["dag"], x["n"]))


if __name__ == "__main__":
    os.makedirs(LOGDIR, exist_ok=True)
    init_db()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "web"
    if cmd == "controle":
        controle()
    elif cmd == "stand":
        stand()
    elif cmd == "testmail":
        testmail(sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        log("prijsalarm start op 127.0.0.1:%d, schakelaar %s%s" % (PORT, "AAN" if ACTIEF else "UIT", " (DRY_RUN)" if DRY_RUN else ""))
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
