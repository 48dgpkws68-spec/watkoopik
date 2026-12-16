# -*- coding: utf-8 -*-
"""Voorraadcheck voor elke deploy (12 dec 2026, Nick: "zorg dat elke klik goed uitkomt").
Vraagt via de bol Marketing Catalog API voor ELKE EAN in data/*.json op of bol hem nu verkoopt (offer met prijs).
Schrijft data/_candidates/_voorraad.json: {"gemeten": ISO-tijd, "eans": {ean: {"aanbod": bool, "prijs": float|None}}}.
build.py gebruikt dit in beschikbaar(): geen aanbod -> de knop gaat naar Coolblue of Amazon in plaats van bol (zie winkel()).
Mislukt de check (API plat, geen netwerk), dan blijft het vorige bestand staan en gaat de deploy gewoon door.
Gebruik: python3 tools/voorraad.py [--nu]   (zonder --nu overgeslagen als de vorige meting jonger is dan 2 uur)"""
import os, sys, glob, json, time, datetime, concurrent.futures as cf
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bol_sync as b

OUT = os.path.join(b.ROOT, "data", "_candidates", "_voorraad.json")

def main():
    if "--nu" not in sys.argv:  # vaker dan eens per 2 uur meten heeft weinig zin en kost elke deploy ~11 minuten
        try:
            oud = datetime.datetime.fromisoformat(json.load(open(OUT))["gemeten"])
            if datetime.datetime.now() - oud < datetime.timedelta(hours=2):
                print("voorraad: meting van %s is nog vers, overgeslagen (--nu om toch te meten)" % oud.strftime("%H:%M")); return
        except Exception: pass
    eans = set()
    for f in glob.glob(os.path.join(b.ROOT, "data", "*.json")):
        if os.path.basename(f).startswith("_"): continue
        try: g = json.load(open(f, encoding="utf-8"))
        except Exception: continue
        eans.update(str(p["ean"]) for p in g.get("products", []) if p.get("ean"))
    t0 = time.time()
    try: tok = b.token()
    except Exception as ex:
        print("voorraad: geen bol-token (%s), vorige meting blijft staan" % ex); return
    def een(ean):
        try:
            r = b.get(tok, "/products/%s" % ean, {"country-code": "NL", "include-offer": "true"})
        except Exception:
            return ean, None  # onbekend: niet meetellen
        if r is None: return ean, "leeg"  # 404 of vastgelopen op de snelheidslimiet (429): hieronder rustig opnieuw vragen
        o = (r or {}).get("offer") or {}
        return ean, {"aanbod": bool(o.get("price")), "prijs": o.get("price")}
    res, fout, leeg = {}, 0, []
    with cf.ThreadPoolExecutor(6) as ex:
        for ean, v in ex.map(een, sorted(eans)):
            if v is None: fout += 1
            elif v == "leeg": leeg.append(ean)
            else: res[ean] = v
    # 16 dec 2026: b.get geeft ook None na vier keer 429, dat telde als "geen aanbod" (leverbare producten leken uitverkocht).
    # Daarom elk leeg antwoord een voor een opnieuw; blijft het leeg, dan bestaat het product niet meer bij bol (404).
    for ean in leeg:
        time.sleep(0.4); v = een(ean)[1]
        if v == "leeg": time.sleep(3); v = een(ean)[1]
        if v is None: fout += 1
        else: res[ean] = {"aanbod": False, "prijs": None} if v == "leeg" else v
    if leeg: print("voorraad: %d lege antwoorden opnieuw gevraagd, %d daarvan toch leverbaar" % (len(leeg), sum(1 for e in leeg if (res.get(e) or {}).get("aanbod"))))
    if len(res) < 0.8 * len(eans):
        print("voorraad: maar %d van %d EAN's gemeten, vorige meting blijft staan" % (len(res), len(eans))); return
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"gemeten": datetime.datetime.now().isoformat(timespec="seconds"), "eans": res}, open(OUT, "w"), indent=0)
    weg = sum(1 for v in res.values() if not v["aanbod"])
    print("voorraad: %d EAN's in %.0f s, %d niet leverbaar bij bol, %d niet te meten" % (len(res), time.time() - t0, weg, fout))

if __name__ == "__main__":
    main()
