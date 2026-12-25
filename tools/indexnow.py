#!/usr/bin/env python3
"""Meldt alle URL's uit sitemap.xml bij IndexNow (Bing, DuckDuckGo, Ecosia, Yandex). Gratis, geen account."""
import json, re, sys, urllib.request, os
KEY = "9a7bd066b1ef421bb698f3e20a840a06"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
urls = re.findall(r"<loc>([^<]+)</loc>", open(os.path.join(ROOT, "sitemap.xml")).read())
# AI1 (14 nov 2026): gesnoeide gidsen staan niet in sitemap.xml (Google) maar mogen wel bij Bing blijven: hier wel melden.
import glob
for f in sorted(glob.glob(os.path.join(ROOT, "data", "beste-*.json"))):
    try:
        _g = json.load(open(f))
        if _g.get("noindex") or _g.get("google_wacht"):   # AI2: google_wacht ook bij Bing melden
            u = "https://watkoopik.nl/beste/%s.html" % os.path.basename(f)[:-5]
            if u not in urls: urls.append(u)
    except Exception: pass
# N51 (24 nov 2026): tv-deals is googlebot-noindex en staat niet in de sitemap, wel bij Bing melden
if "https://watkoopik.nl/aanbiedingen/tv-deals.html" not in urls: urls.append("https://watkoopik.nl/aanbiedingen/tv-deals.html")
# E69 (25 dec 2026): gidsen die alleen voor Google verborgen zijn (_src/kernset.json) staan in sitemap-bing.xml, ook die melden
_b = os.path.join(ROOT, "sitemap-bing.xml")
if os.path.exists(_b): urls += [u for u in re.findall(r"<loc>([^<]+)</loc>", open(_b).read()) if u not in urls]
body = json.dumps({"host": "watkoopik.nl", "key": KEY, "keyLocation": "https://watkoopik.nl/%s.txt" % KEY, "urlList": urls}).encode()
req = urllib.request.Request("https://api.indexnow.org/indexnow", data=body, headers={"Content-Type": "application/json; charset=utf-8"})
try:
    r = urllib.request.urlopen(req, timeout=20)
    print("IndexNow: %d URL's gemeld, status %d" % (len(urls), r.status))
except Exception as ex:
    print("IndexNow mislukt (niet erg, volgende deploy opnieuw):", ex)
