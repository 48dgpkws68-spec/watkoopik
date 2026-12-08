# Prijsalarm watkoopik.nl

Gebouwd 8 dec 2026. Staat volledig UIT tot Nick een Brevo-SMTP-sleutel heeft gemaakt.

Een bezoeker laat bij een product in een gids zijn e-mailadres achter. Na bevestiging (dubbele opt-in) krijgt hij een mail zodra de bol-prijs van dat product echt daalt. De mail linkt naar de watkoopik-gids (niet direct naar bol), zodat de klik via onze eigen bol-knop loopt.

## Twee schakelaars

| Waar | Schakelaar | Nu |
|---|---|---|
| Site (build.py) | `PRIJSALARM_AAN = False` | uit: geen formulier, privacytekst ongewijzigd, uitvoer byte-gelijk aan voorheen |
| Server (/etc/prijsalarm.env) | `AAN=0` en lege `SMTP_PASS` | uit: dienst draait, `/pa/aanmelden` geeft 503, controle verstuurt niets |

Allebei aan = live. Zet altijd eerst de server aan, dan pas de site.

## Hoe het werkt

**Site.** Met `PRIJSALARM_AAN = True` krijgt elke productkaart in elke gids (onder de koopknop) een klein formulier "Prijsalarm: mail mij als deze prijs daalt": e-mailveld, knop, honeypot-veld `website`, privacyzin met link naar `privacy.html#prijsalarm`. Een klein inline script post via `fetch` (form-urlencoded, dus geen CORS-preflight) naar `https://formulier.1v1battles.com/pa/aanmelden` en toont het antwoord onder het formulier. Bij succes gaat het Umami-event `prijsalarm-aanmelding` (met gids en product). Zonder JavaScript werkt het formulier ook (gewone POST, de server toont dan een pagina). De privacypagina krijgt dan een alinea "Prijsalarm" (alleen als de schakelaar aan staat).

**Server** (Hetzner VPS 142.132.180.84):

| Onderdeel | Waar |
|---|---|
| Code | `/opt/prijsalarm/app.py` (bron op de Mac: `tools/prijsalarm/app.py`, alleen Python-standaardbibliotheek) |
| Webdienst | `prijsalarm.service`, 127.0.0.1:**8955**, eigen systeemgebruiker `prijsalarm` |
| Caddy | blok `formulier.1v1battles.com`: `handle /pa/* { reverse_proxy 127.0.0.1:8955 }` (backup `/etc/caddy/Caddyfile.bak-20261208-prijsalarm`) |
| Dagelijkse controle | `prijsalarm-controle.timer` elke dag 08:30 Nederlandse tijd (+ max 2 min), draait `app.py controle` |
| Data | `/var/lib/prijsalarm/prijsalarm.sqlite` (map 700) |
| Logboek | `/var/log/prijsalarm/prijsalarm.log` + `journalctl -u prijsalarm -u prijsalarm-controle` (adressen verkort, bijv. `ni***@gmail.com`) |
| Instellingen | `/etc/prijsalarm.env` (root, 600): AAN, DRY_RUN, SMTP_HOST=smtp-relay.brevo.com, SMTP_PORT=587, SMTP_USER, SMTP_PASS, FROM=prijsalarm@watkoopik.nl, REPLY_TO=nick@4neon.nl, PA_PORT=8955, MAX_PER_DAG=280 |
| Unitbestanden | kopie in `tools/prijsalarm/` |

Adressen:

- `POST /pa/aanmelden` (email, ean, slug, naam, prijs, website=honeypot). Alleen vanaf https://watkoopik.nl (Origin/Referer, CORS alleen voor watkoopik.nl). Max 6 per IP per 10 min en 30 per dag, max 3 bevestigingsmails per adres per dag, max 25 alarmen per adres. Product en startprijs komen altijd uit onze eigen data, niet uit het formulier. Al een actief alarm voor hetzelfde product: zelfde antwoord, geen mail (verraadt niet of een adres bekend is).
- `GET /pa/bevestig?t=...` toont een knop, de POST zet het alarm aan. Bewust een knop: virusscanners in mailboxen openen links vanzelf en zouden anders alarmen bevestigen of afmelden.
- `GET /pa/afmelden?t=...` toont een knop (met vinkje "ook al mijn andere alarmen stoppen"), de POST wist de gegevens. Elke prijsmail heeft ook `List-Unsubscribe` + `List-Unsubscribe-Post` (one-click afmelden in Gmail/Outlook).
- `GET /pa/ok` geeft `{"ok": true, "aan": false/true}`.

Regels van de dagelijkse controle:

- Prijsbron: `https://raw.githubusercontent.com/48dgpkws68-spec/watkoopik/main/data/<slug>.json`, product op EAN.
- Huidige prijs = de laatste `ph`-meting van bol_sync, alleen als die van de laatste 2 dagen is en bij de laatste sync hoort. Anders (geen aanbod, oude meting, EAN gewisseld): nooit mailen.
- Mail alleen als de prijs minstens 5% EN minstens 5 euro lager is dan de referentie. Referentie = prijs bij aanmelding, na elke mail de gemailde prijs. Stijgt de prijs, dan blijft de referentie staan (dus nooit mail bij terugzakken naar een oude prijs).
- Hooguit 1 prijsmail per alarm per 7 dagen.
- Onbevestigde aanmeldingen worden na 7 dagen gewist.
- Dagteller voor Brevo (gratis = 300 per dag): boven 280 mails per dag (bevestigingen + prijsmails samen) stopt het versturen. Wat niet weg kon, gaat de volgende dag mee.

Handig op de server:

```
journalctl -u prijsalarm-controle -n 20            # laatste controles
tail -n 50 /var/log/prijsalarm/prijsalarm.log
systemd-run --quiet --wait --pipe -p User=prijsalarm -p EnvironmentFile=/etc/prijsalarm.env \
  -p StateDirectory=prijsalarm -p LogsDirectory=prijsalarm /usr/bin/python3 /opt/prijsalarm/app.py stand
```

Testmodus: `DRY_RUN=1` (met `AAN=1`) verstuurt niets maar schrijft elke mail in `/var/log/prijsalarm/dryrun-mails.log`. Zo is het op 8 dec 2026 end-to-end getest (aanmelden, honeypot, verkeerde herkomst, fout adres, rate limit, bevestigen, geen daling, 4 euro daling (te weinig), 10% daling (mail), tweede daling binnen 7 dagen (geen mail), ontbrekende prijs (geen mail), na 7 dagen (mail), daglimiet, onbevestigd na 7 dagen gewist, one-click afmelden, alles afmelden). Daarna testgegevens gewist en AAN=0 terug. Testlog: `/var/log/prijsalarm/dryrun-mails.test-20261208.log`.

## Aanzetten (stappen)

1. **Brevo-account** (Nick): brevo.com, gratis plan (300 mails per dag). Bedrijfsgegevens 4NEON.
2. **Domein watkoopik.nl verifiëren in Brevo** (zie DNS hieronder). Pas als Brevo "Authenticated" toont verder gaan, anders belanden de mails in spam: watkoopik.nl heeft al een DMARC-record met `p=quarantine`.
3. **Afzender toevoegen**: Brevo > Senders, Domains & Dedicated IPs > Senders > Add sender: naam `watkoopik prijsalarm`, adres `prijsalarm@watkoopik.nl`. Met een geverifieerd domein hoeft het adres zelf niet bevestigd te worden. Vraagt Brevo toch om een code: watkoopik.nl heeft geen mailbox (geen MX), dan eerst doorsturen regelen of tijdelijk `FROM` aanpassen.
4. **SMTP-sleutel maken**: Brevo > rechtsboven je naam > SMTP & API > tab SMTP > Generate a new SMTP key (naam `watkoopik-prijsalarm`). Noteer de SMTP-login (iets als `9a1b2c001@smtp-brevo.com`) en kopieer de sleutel.
5. **Sleutel op de server zetten** (Nick, in Terminal, de sleutel komt niet in de chat):
   ```
   cd "/Users/nickvanstraaten/Desktop/4neon /fable5/watkoopik"
   ./tools/prijsalarm_sleutel.sh
   ```
   Vraagt login en sleutel (onzichtbaar), schrijft ze in `/etc/prijsalarm.env` (chmod 600), herstart de dienst, vraagt of AAN=1 mag en stuurt desgewenst een proefmail naar je eigen adres. Komt de proefmail goed binnen (niet in spam), antwoord dan bij een tweede run "j" of zet op de server `AAN=1` in `/etc/prijsalarm.env` en `systemctl restart prijsalarm`.
6. **Controle**: `curl -s https://formulier.1v1battles.com/pa/ok` moet `"aan": true` geven.
7. **Site aan**: in `build.py` `PRIJSALARM_AAN = True`, dan `./deploy.sh "Prijsalarm aan"`. Daarna op een gids zelf een alarm aanzetten met je eigen adres, bevestigen en weer afmelden.

Uitzetten: `PRIJSALARM_AAN = False` + deploy, en/of `AAN=0` in `/etc/prijsalarm.env` + `systemctl restart prijsalarm`.

## DNS voor watkoopik.nl (Brevo-domeinverificatie)

De DNS van watkoopik.nl staat bij **GoDaddy** (nameservers ns09/ns10.domaincontrol.com). Nu: geen MX, geen SPF, wel `_dmarc` TXT `v=DMARC1; p=quarantine; ...` (standaard van GoDaddy).

Brevo geeft de exacte waarden pas na het aanmaken: Brevo > Senders, Domains & Dedicated IPs > Domains > Add a domain > `watkoopik.nl` > kies "Authenticate the domain yourself". Brevo toont dan meestal deze records (de waarden zijn per account anders, dus altijd overnemen uit Brevo):

| Type | Naam (host bij GoDaddy) | Waarde (voorbeeld) | Doel |
|---|---|---|---|
| TXT | `@` | `brevo-code:0123abcd...` | bewijst dat het domein van jou is |
| CNAME | `brevo1._domainkey` | `b1.watkoopik-nl.dkim.brevo.com` | DKIM-handtekening 1 |
| CNAME | `brevo2._domainkey` | `b2.watkoopik-nl.dkim.brevo.com` | DKIM-handtekening 2 |
| TXT | `_dmarc` | bestaat al, laten staan | DMARC (Brevo eist alleen dat er een is) |

Toont Brevo (oudere werkwijze) een SPF-record (`v=spf1 include:spf.brevo.com ~all`) of een DKIM-TXT (`mail._domainkey`), neem die dan zo over. Er is nog geen SPF-record op watkoopik.nl, dus dat wordt een nieuw TXT-record op `@`.

Invoeren: GoDaddy > Mijn producten > watkoopik.nl > DNS > Nieuw record toevoegen, per regel type, naam en waarde plakken (bij GoDaddy zonder `.watkoopik.nl` achter de naam), TTL standaard. Daarna in Brevo op "Authenticate this email domain" klikken. Meestal binnen een uur groen, soms tot 24 uur. Controleren kan met:

```
dig +short TXT watkoopik.nl @1.1.1.1
dig +short CNAME brevo1._domainkey.watkoopik.nl @1.1.1.1
```

Let op: deze records raken de site (GitHub Pages, A/CNAME-records) niet.

## Bestanden

- `build.py`: `PRIJSALARM_AAN`, `PA_POST`, `PA_CSS`, `PA_JS`, `pa_html()` (bij de Coolblue-schakelaar), productkaart in de gidsloop, `extra` van de gidspagina, privacy.html-alinea.
- `tools/prijsalarm/app.py` + `prijsalarm.service`, `prijsalarm-controle.service`, `prijsalarm-controle.timer`, `prijsalarm.env.voorbeeld` (kopie van wat op de server staat; na een wijziging: `scp -i ~/.ssh/battles_hetzner tools/prijsalarm/app.py root@142.132.180.84:/opt/prijsalarm/app.py` en `systemctl restart prijsalarm`).
- `tools/prijsalarm_sleutel.sh`: zet de Brevo-gegevens op de server.

Let op: deze repo is openbaar en GitHub Pages serveert ook deze bestanden. Er staan geen sleutels in; zet ze er ook nooit in.
