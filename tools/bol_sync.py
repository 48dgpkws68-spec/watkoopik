# -*- coding: utf-8 -*-
"""Haalt via de bol Marketing Catalog API per product de EAN, productpagina, foto, dagprijs en beoordeling op
en schrijft ze in data/*.json (velden: ean, url, image, price, rating, reviews, synced, levering, levering_check).
Sinds 11 dec 2026: levering = offer.deliveryDescription van bol ("" = geen aanbod), levering_check = datum van die meting (chip "Morgen in huis" in build.py).
Gebruik: python3 tools/bol_sync.py [--all] [slug ...]   (met slugs: alleen die gidsen; standaard alleen producten zonder ean of ouder dan 1 dag)
Credentials in tools/.bol_credentials (regel 1 client id, regel 2 client secret); staat in .gitignore."""
import os, re, sys, json, glob, time, base64, datetime, urllib.request, urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CRED = os.path.join(ROOT, "tools", ".bol_credentials")
API = "https://api.bol.com/marketing/catalog/v1"
TODAY = datetime.date.today().isoformat()
FORCE = "--all" in sys.argv
ALLEEN = {a for a in sys.argv[1:] if not a.startswith("--")}  # 21 dec 2026: slugs als argument = alleen die gidsen

def token():
    cid, sec = [l.strip() for l in open(CRED).read().splitlines()[:2]]
    req = urllib.request.Request("https://login.bol.com/token?grant_type=client_credentials", method="POST",
                                 headers={"Accept": "application/json", "Authorization": "Basic " + base64.b64encode(("%s:%s" % (cid, sec)).encode()).decode()})
    return json.load(urllib.request.urlopen(req))["access_token"]

_FRESH = {}  # bol-tokens verlopen na ~5 min: bij 401 automatisch vernieuwen

def get(tok, path, params):
    url = API + path + "?" + urllib.parse.urlencode(params, doseq=True)
    for attempt in range(4):
        req = urllib.request.Request(url, headers={"Accept": "application/json", "Accept-Language": "nl-NL", "Authorization": "Bearer " + _FRESH.get("tok", tok)})
        try:
            return json.load(urllib.request.urlopen(req, timeout=25))
        except urllib.error.HTTPError as e:
            if e.code == 401: _FRESH["tok"] = token(); continue
            if e.code == 429: time.sleep(2 + attempt * 3); continue
            if e.code == 404: return None
            raise
        except (urllib.error.URLError, OSError):
            # time-out of poorten op (Errno 49): even wachten en opnieuw
            time.sleep(5 + attempt * 10); continue
    return None

def search(tok, term):
    r = get(tok, "/products/search", {"search-term": term, "country-code": "NL", "page-size": 10, "include-image": "true", "include-offer": "true", "include-rating": "true"})
    return (r or {}).get("results") or (r or {}).get("products") or []

BAD = ("filter", "geschikt voor", "compatibel", "hoes", "accessoire", "onderdeel", "vervang", "set van", "stuks", "zak", "borstel", "houder", "kabel", "oplader", "adapter", "cover", "bescherm", "mondstuk", "opzet", "reserve", "navul", "cartridge", "sticker", "standaard", "stand ")

BAD = ("filter", "geschikt voor", "compatibel", "hoes", "accessoire", "onderdeel", "vervang", "set van", "stuks", "stofzak", "houder", "kabel", "oplader", "adapter", "cover", "bescherm", "mondstuk", "opzet", "reserve", "navul", "cartridge", "sticker")
VARIANTS = ("pro", "plus", "max", "ultra", "lite", "mini", "dual", "complete", "premium", "xxl", "kids", "submarine")

def norm(t): return re.sub(r"[^a-z0-9]", "", t.lower())

def strict_ok(p, title):
    """Streng: elk modelnummer (token met cijfer) uit onze naam moet in de bol-titel staan; zonder modelnummer minstens 80% van de woorden."""
    t = norm(title); name = p["name"].replace("/", " ")
    toks = [w for w in re.split(r"[\s,()]+", name) if w]
    models = [norm(w) for w in toks if re.search(r"\d", w) and len(norm(w)) >= 2 and not re.fullmatch(r"\d{2,3}x\d{2,3}|\d+(cm|mm|l|w|kg|inch|liter|watt)", norm(w))]
    tl = re.split(r" [-|\u2013\u2014] ", title)[0].lower(); nl = p["name"].lower()  # alleen het naamdeel vóór het eerste streepje
    if p["brand"].lower().split()[0] not in title.lower(): return False
    if any(b in tl for b in BAD if b not in nl): return False
    # losse versienummers in de bol-naam die niet in onze naam staan (bv. "Curv 2", "Series 11") wijzen op een ander model
    clean = lambda x: re.sub(r"/\d+|\d+[.,]\d+|-\d", " ", x)
    name_nums = set(re.findall(r"\b\d{1,2}\b", clean(nl)))
    for n in re.findall(r"\b\d{1,2}\b", clean(tl)):
        if n not in name_nums and not re.search(r"\b%s\s*(mm|cm|l|liter|kg|w|inch|stuks|delig|jaar|x)\b" % n, tl): return False
    for v in VARIANTS:
        if re.search(r"\b%s\b" % v, tl) and not re.search(r"\b%s\b" % v, nl): return False
    if models: return all(m in t for m in models)
    words = [norm(w) for w in toks if len(w) > 2]
    return words and sum(1 for w in words if w in t) / len(words) >= 0.8

def pick(results, p):
    for r in results:
        if strict_ok(p, r.get("title") or ""):
            price = float((r.get("offer") or {}).get("price") or 0)
            if price and p.get("price") and not (0.4 * p["price"] <= price <= 2.5 * p["price"]): continue
            return r
    return None

def record_price(p, new):
    """Prijsgeschiedenis (sinds 24 okt 2026) voor /aanbiedingen/: alleen echt gemeten bol-prijzen.
    prev_price = vorige gemeten prijs als die afwijkt, low_price = laagste bekende, ph = dagprijzen laatste 60 dagen."""
    measured = bool(p.get("synced"))  # oude prijs telt alleen als die eerder door deze sync gemeten is
    old = p.get("price")
    ean = str(p.get("ean") or "")
    if measured and p.get("ph_ean") and ean != p["ph_ean"]: measured = False  # EAN gewisseld terwijl synced bleef staan (12 nov 2026): ook dan opnieuw beginnen
    if not measured:  # vervangen product of andere variant (synced weggehaald): geschiedenis hoort bij de oude EAN, anders ontstaan nepdeals
        for k in ("ph", "prev_price", "prev_date", "low_price"): p.pop(k, None)
    ph = p.get("ph") or {}
    if measured and old and p.get("synced") not in ph: ph[p["synced"]] = old
    ph[TODAY] = new
    cut = (datetime.date.today() - datetime.timedelta(days=60)).isoformat()
    p["ph"] = {d: v for d, v in sorted(ph.items()) if d >= cut}
    if measured and old and abs(old - new) >= 0.01:
        p["prev_price"] = old; p["prev_date"] = p["synced"]
    p["low_price"] = min([new] + ([p["low_price"]] if p.get("low_price") else []) + list(p["ph"].values()))
    p["price"] = new
    if ean: p["ph_ean"] = ean  # bij welke EAN de geschiedenis hoort

def set_rating(p, rating):
    """bol geeft alleen het gemiddelde (1-5) zonder aantal. Echte score -> rating + reviews 'bol-score 4,6 van 5';
    geen score -> reviews leeg (geen geschatte aantallen tonen, groeimotor 17 nov 2026)."""
    try: v = float(rating.get("average") if isinstance(rating, dict) else rating)
    except (TypeError, ValueError): v = None
    if v and 1 <= v <= 5:
        p["rating"] = round(v, 1); p["reviews"] = "bol-score %s van 5" % ("%.1f" % v).replace(".", ",")
    else:
        p.pop("rating", None); p["reviews"] = ""

def main():
    tok = token(); t0 = time.time(); done = skipped = miss = 0
    for f in sorted(glob.glob(os.path.join(ROOT, "data", "*.json"))):
      if ALLEEN and os.path.basename(f)[:-5] not in ALLEEN: continue
      for _poging in range(3):  # 11 dec 2026: bestand tijdens de sync door een andere taak gewijzigd -> opnieuw inlezen, nooit overschrijven
        mt = os.path.getmtime(f)
        g = json.load(open(f, encoding="utf-8")); changed = False
        for p in g["products"]:
            if not FORCE and p.get("synced") == TODAY and p.get("levering_check") == TODAY: skipped += 1; continue
            if time.time() - t0 > 3000: tok = token(); t0 = time.time()
            r = None
            if p.get("ean"):
                r = get(tok, "/products/%s" % p["ean"], {"country-code": "NL", "include-image": "true", "include-offer": "true", "include-rating": "true"})
            if not r:
                r = pick(search(tok, p.get("search") or "%s %s" % (p["brand"], p["name"])), p)
            if not r: miss += 1; print("  geen match:", g["slug"], p["brand"], p["name"]); continue
            p["ean"] = r.get("ean", p.get("ean")); p["bol_title"] = r.get("title", p.get("bol_title"))
            if r.get("url"): p["url"] = r["url"]
            if r.get("image", {}).get("url"): p["image"] = r["image"]["url"]
            offer = r.get("offer") or {}
            if offer.get("price"): record_price(p, float(offer["price"]))
            # bezorgbelofte van bol (11 dec 2026), alleen echte tekst van bol; geen aanbod = leeg
            p["levering"] = (offer.get("deliveryDescription") or "").strip() if offer.get("price") else ""
            p["levering_check"] = TODAY
            set_rating(p, r.get("rating"))
            p["synced"] = TODAY; changed = True; done += 1
            time.sleep(0.25)
        if changed:
            if os.path.getmtime(f) != mt:
                print("  bestand gewijzigd tijdens sync, opnieuw:", os.path.basename(f)); continue
            json.dump(g, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        break
    print("bol_sync: %d bijgewerkt, %d overgeslagen, %d zonder match" % (done, skipped, miss))

if __name__ == "__main__":
    if not os.path.exists(CRED): sys.exit("geen credentials in " + CRED)
    main()
