#!/bin/zsh
# Zet de Brevo-SMTP-gegevens voor het prijsalarm van watkoopik.nl op de VPS (8 dec 2026).
# Nick draait dit zelf in Terminal: de sleutel wordt niet getoond, komt niet in de chat, niet in git en niet in de shell-geschiedenis.
#   1. Brevo > rechtsboven je naam > SMTP & API > tab SMTP > "Generate a new SMTP key" (naam: watkoopik-prijsalarm)
#   2. Noteer de SMTP-login (iets als 9a1b2c001@smtp-brevo.com) en kopieer de sleutel (begint met xsmtpsib-)
#   3. ./tools/prijsalarm_sleutel.sh
# Het script schrijft SMTP_USER en SMTP_PASS in /etc/prijsalarm.env (chmod 600), herstart de dienst
# en stuurt desgewenst één proefmail. AAN=1 zet het alleen als je daar "j" op antwoordt. Zie PRIJSALARM.md.
set -e
VPS="root@142.132.180.84"
SSH=(ssh -i "$HOME/.ssh/battles_hetzner" -o BatchMode=yes "$VPS")

print -n "Brevo SMTP-login (bijv. 9a1b2c001@smtp-brevo.com): "; read -r LOGIN
print -n "Brevo SMTP-sleutel (wordt niet getoond): "; read -rs SLEUTEL; print
[[ -z "$LOGIN" || -z "$SLEUTEL" ]] && { print "Iets was leeg, niets opgeslagen."; exit 1; }
[[ "$LOGIN$SLEUTEL" == *[[:space:]\"\'\\]* ]] && { print "Login of sleutel bevat spaties of aanhalingstekens, controleer wat je plakte."; exit 1; }
print -n "Meteen aanzetten op de server (AAN=1)? Alleen doen als het Brevo-domein watkoopik.nl geverifieerd is [j/N]: "; read -r AANZETTEN
[[ "$AANZETTEN" == [jJ]* ]] && AAN=1 || AAN=0

# login en sleutel gaan via stdin (print is een zsh-builtin): niet zichtbaar in ps of in een logbestand
print -r -- "$LOGIN"$'\n'"$SLEUTEL"$'\n'"$AAN" | "${SSH[@]}" 'read -r PA_L; read -r PA_S; read -r PA_A; PA_L="$PA_L" PA_S="$PA_S" PA_A="$PA_A" python3 - <<"PY"
import os, tempfile
login, sleutel, aan = os.environ["PA_L"], os.environ["PA_S"], os.environ["PA_A"]
f = "/etc/prijsalarm.env"
regels = open(f).read().splitlines()
nieuw, gezien = [], set()
for r in regels:
    k = r.split("=", 1)[0]
    if k == "SMTP_USER": r = "SMTP_USER=" + login
    elif k == "SMTP_PASS": r = "SMTP_PASS=" + sleutel
    elif k == "AAN" and aan == "1": r = "AAN=1"
    elif k == "DRY_RUN": r = "DRY_RUN=0"
    gezien.add(k); nieuw.append(r)
for k, v in (("SMTP_USER", login), ("SMTP_PASS", sleutel)):
    if k not in gezien: nieuw.append(k + "=" + v)
fd, tmp = tempfile.mkstemp(dir="/etc", prefix=".prijsalarm.env.")
with os.fdopen(fd, "w") as h: h.write("\n".join(nieuw) + "\n")
os.chmod(tmp, 0o600); os.replace(tmp, f)
print("Opgeslagen in /etc/prijsalarm.env (chmod 600), AAN=" + ("1" if aan == "1" else "ongewijzigd"))
PY
systemctl restart prijsalarm && sleep 1 && systemctl is-active prijsalarm >/dev/null && echo "Dienst herstart." && curl -s http://127.0.0.1:8955/pa/ok && echo'
unset SLEUTEL

print -n "Proefmail sturen naar (leeg = overslaan): "; read -r ADRES
if [[ -n "$ADRES" ]]; then
  print -r -- "$ADRES" | "${SSH[@]}" 'read -r A; systemd-run --quiet --wait --pipe -p User=prijsalarm -p EnvironmentFile=/etc/prijsalarm.env -p StateDirectory=prijsalarm -p LogsDirectory=prijsalarm /usr/bin/python3 /opt/prijsalarm/app.py testmail "$A"'
fi
print "Klaar. Volgende stap staat in PRIJSALARM.md (PRIJSALARM_AAN = True in build.py en deployen)."
