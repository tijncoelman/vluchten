"""Zoekt goedkope vluchten van AMS / Weeze / Munster naar Valencia / Alicante."""
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from itertools import product

# ---------- INSTELLINGEN: pas dit aan ----------
VANAF = ["AMS", "NRN,FMO"]  # apart, zo zie je Schiphol altijd (NRN=Weeze, FMO=Munster)
NAAR = "VLC,ALC"         # Valencia, Alicante
MAX_PRIJS = 90           # melding als de prijs hieronder of gelijk is (euro, p.p.)
RETOUR = True            # False = enkele reis
VERTREKDAG = 4           # 0=maandag ... 4=vrijdag ... 6=zondag
NACHTEN = 7              # hoe lang je blijft (alleen bij retour)
VANAF_WEKEN = 2          # eerste vertrek over zoveel weken
AANTAL_WEKEN = 7         # zoveel weken vooruit
VASTE_DATUMS = ["2027-04-23", "2027-04-30", "2027-05-07"]  # vrijdagen rond 1 mei
OM_DE_DAGEN = 3          # automatisch checken om de 3 dagen (gratis limiet SerpApi)
ALLEEN_DIRECT = True     # geen overstappen
# -----------------------------------------------

API_KEY = os.environ.get("SERPAPI_KEY", "")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
BESTAND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prijzen.csv")
KOLOMMEN = ["gecheckt", "heen", "terug", "prijs", "van", "naar", "maatschappij", "link", "opties"]


def datums():
    start = date.today() + timedelta(weeks=VANAF_WEKEN)
    start += timedelta(days=(VERTREKDAG - start.weekday()) % 7)
    vertrek = {start + timedelta(weeks=week) for week in range(AANTAL_WEKEN)}
    vertrek |= {date.fromisoformat(d) for d in VASTE_DATUMS}
    for heen in sorted(vertrek):
        if heen > date.today():
            yield heen, heen + timedelta(days=NACHTEN) if RETOUR else None


def zoek(van, heen, terug):
    params = {
        "engine": "google_flights",
        "departure_id": van,
        "arrival_id": NAAR,
        "outbound_date": heen.isoformat(),
        "type": "1" if terug else "2",
        "currency": "EUR",
        "hl": "nl",
        "gl": "nl",
        "api_key": API_KEY,
    }
    if terug:
        params["return_date"] = terug.isoformat()
    if ALLEEN_DIRECT:
        params["stops"] = "1"
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=60) as antwoord:
            return json.load(antwoord)
    except urllib.error.HTTPError as fout:
        return {"error": f"HTTP {fout.code}: {fout.read().decode(errors='replace')[:200]}"}
    except (urllib.error.URLError, TimeoutError, ValueError) as fout:
        return {"error": str(fout)}


def goedkoopste(data):
    vluchten = data.get("best_flights", []) + data.get("other_flights", [])
    vluchten = [v for v in vluchten if "price" in v]
    if not vluchten:
        return None
    beste = min(vluchten, key=lambda v: v["price"])
    naam = lambda v: " + ".join(sorted({d["airline"] for d in v["flights"]}))
    per_maatschappij = {}
    for v in sorted(vluchten, key=lambda v: v["price"]):
        if v.get("flights"):
            per_maatschappij.setdefault(naam(v), v["price"])
    delen = beste["flights"]
    return {
        "prijs": beste["price"],
        "van": delen[0]["departure_airport"]["id"],
        "naar": delen[-1]["arrival_airport"]["id"],
        "maatschappij": " + ".join(sorted({d["airline"] for d in delen})),
        "link": data.get("search_metadata", {}).get("google_flights_url", ""),
        "opties": json.dumps(list(per_maatschappij.items())[:5]),
    }


def vorige_laagste():
    """Laagste prijs die eerder is gezien, per datum en vertrekgroep."""
    laagste = {}
    if os.path.exists(BESTAND):
        with open(BESTAND, newline="", encoding="utf-8") as f:
            for rij in csv.DictReader(f):
                sleutel = (rij["heen"], rij["terug"], rij["van"] == "AMS")
                laagste[sleutel] = min(int(rij["prijs"]), laagste.get(sleutel, 10**9))
    return laagste


def werk_kolommen_bij():
    """Voegt nieuwe kolommen toe aan een prijzen.csv van een oudere versie."""
    if not os.path.exists(BESTAND):
        return
    with open(BESTAND, newline="", encoding="utf-8") as f:
        lezer = csv.DictReader(f)
        if lezer.fieldnames == KOLOMMEN:
            return
        rijen = list(lezer)
    with open(BESTAND, "w", newline="", encoding="utf-8") as f:
        schrijver = csv.DictWriter(f, fieldnames=KOLOMMEN, restval="")
        schrijver.writeheader()
        schrijver.writerows(rijen)


def bewaar(rij):
    nieuw = not os.path.exists(BESTAND)
    with open(BESTAND, "a", newline="", encoding="utf-8") as f:
        schrijver = csv.DictWriter(f, fieldnames=KOLOMMEN)
        if nieuw:
            schrijver.writeheader()
        schrijver.writerow(rij)


def meld(tekst, link):
    if not NTFY_TOPIC:
        return
    headers = {"Title": "Goedkope vlucht naar Spanje", "Tags": "airplane"}
    if link:
        headers["Click"] = link
    verzoek = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=tekst.encode(), headers=headers
    )
    try:
        urllib.request.urlopen(verzoek, timeout=30)
    except (urllib.error.URLError, TimeoutError) as fout:
        print("Melding mislukt:", fout)


def check():
    werk_kolommen_bij()
    eerder = vorige_laagste()
    gelukt = 0
    for (heen, terug), van in product(datums(), VANAF):
        terug_tekst = terug.isoformat() if terug else ""
        periode = f"{heen:%d-%m}" + (f" t/m {terug:%d-%m}" if terug else "")
        data = zoek(van, heen, terug)
        beste = goedkoopste(data)
        if not beste:
            print(f"{periode} vanaf {van}: niks gevonden. {data.get('error', '')}")
            continue
        gelukt += 1
        regel = (f"{periode}: EUR {beste['prijs']} {beste['van']}->{beste['naar']} "
                 f"({beste['maatschappij']})")
        print(regel)
        oud = eerder.get((heen.isoformat(), terug_tekst, van == "AMS"))
        # Alleen melden als het onder je max is EN goedkoper dan ooit, dus geen spam.
        if beste["prijs"] <= MAX_PRIJS and (oud is None or beste["prijs"] < oud):
            meld(regel, beste["link"])
        bewaar({"gecheckt": datetime.now().isoformat(timespec="minutes"),
                "heen": heen.isoformat(), "terug": terug_tekst, **beste})
    return gelukt


if __name__ == "__main__":
    if not API_KEY:
        sys.exit("Geen SERPAPI_KEY ingesteld. Zie LEESMIJ.md.")
    # GitHub start elke dag; alleen om de paar dagen echt zoeken. Zelf starten werkt altijd.
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and date.today().toordinal() % OM_DE_DAGEN:
        sys.exit(0)
    if "--altijd" in sys.argv:       # blijft draaien, checkt elke 24 uur
        while True:
            check()
            time.sleep(24 * 60 * 60)
    elif check() == 0:
        sys.exit("Geen enkele zoekopdracht gaf een resultaat.")
