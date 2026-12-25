#!/usr/bin/env python3
"""Kern voor Google (E69, 25 dec 2026): een kleine schone set gidsen die Google mag zien, de rest alleen voor Bing en ChatGPT.

Alles staat in _src/kernset.json; build.py leest dat bestand. Er wordt niets verwijderd en geen enkel databestand gewijzigd.
  kern       gidsen die altijd zichtbaar blijven voor Google
  verborgen  gidsen die alleen voor Google noindex krijgen (meta googlebot). Harde regel: nooit een gids met een bestelling, een
             bezoeker van een zoekmachine of een bezoek in de 28 dagen voor de keuze
  canonical  dubbele gids zonder bezoek -> zustergids

Gebruik (daarna altijd bouwen en live zetten):
  python3 tools/kernset.py            stand van zaken
  python3 tools/kernset.py --aan      schakelaar aan
  python3 tools/kernset.py --uit      alles terug zoals het was (ook canonical en sitemap-bing.xml)
  python3 tools/kernset.py --meet     bezoek van de laatste 14 dagen: verborgen gidsen tegenover de rest
  python3 tools/kernset.py --vrij     haalt verborgen gidsen die in 28 dagen weer bezoek of kliks kregen uit de lijst (verbergt nooit extra)"""
import glob, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, HERE)
F = os.path.join(ROOT, "_src", "kernset.json")
K = json.load(open(F, encoding="utf-8"))
def bewaar(): json.dump(K, open(F, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
def cijfers(dagen):
    import snoei
    snoei.DAGEN = dagen
    return snoei.cijfers()   # bezoekers, bol-kliks, weergaven via ChatGPT per gids
def stand():
    al = 0; vrij = 0
    for f in glob.glob(os.path.join(ROOT, "data", "*.json")):
        g = json.load(open(f, encoding="utf-8")); al += 1
        vrij += not (g.get("noindex") or g.get("google_wacht") or (K["aan"] and g["slug"] in K["verborgen"]))
    print("schakelaar %s | %d gidsen, Google mag er %d zien | kern %d, verborgen %d" % ("AAN" if K["aan"] else "UIT", al, vrij, len(K["kern"]), len(K["verborgen"])))
if __name__ == "__main__":
    a = sys.argv[1:]
    if "--aan" in a or "--uit" in a: K["aan"] = "--aan" in a; bewaar()
    if "--meet" in a:
        bez, kl, ai = cijfers(14); v = set(K["verborgen"])
        for naam, d in (("bezoekers", bez), ("bol-kliks", kl), ("weergaven via ChatGPT", ai)):
            print("%-22s verborgen %5d | rest %5d" % (naam, sum(n for s, n in d.items() if s in v), sum(n for s, n in d.items() if s not in v)))
    if "--vrij" in a:
        bez, kl, ai = cijfers(28); los = [s for s in K["verborgen"] if bez.get(s) or kl.get(s) or ai.get(s)]
        K["verborgen"] = [s for s in K["verborgen"] if s not in los]; K.setdefault("weer_vrijgegeven", []).extend(los); bewaar(); print("weer zichtbaar voor Google:", los or "geen")
    stand()
