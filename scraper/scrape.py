#!/usr/bin/env python3
"""Raccoglie gli orari dei cinema di Bologna e scrive docs/data.json.

Fonti:
- Pop Up Cinema (Medica, Jolly, Arlecchino): popupcinema.18tickets.it
- Cinema Modernissimo (Cineteca): modernissimo.cinetecabologna.18tickets.it
- Odeon ed Europa (Circuito Cinema Bologna): circuitocinemabologna.it
"""
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROME = ZoneInfo("Europe/Rome")
GIORNI = 7  # oggi + 6 giorni
OUT = Path(__file__).resolve().parent.parent / "docs" / "data.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; cinema-bologna-personal/1.0)"}

# nome mostrato -> parole chiave cercate (minuscolo) nel nome della sala restituito dal sito
CINEMA_POPUP = {
    "Pop Up Medica 4K": "medica",
    "Pop Up Jolly 4K": "jolly",
    "Pop Up Arlecchino": "arlecchino",
}
CINEMA_CIRCUITO = {"Odeon": "odeon", "Europa": "europa"}


def get(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.text


def pulisci(s):
    return re.sub(r"\s+", " ", s or "").strip()


def parse_18tickets(html, filtro):
    """Struttura comune a Pop Up e Cineteca (piattaforma 18tickets).

    filtro: dict nome_mostrato -> parola chiave; None = tutte le sale così come sono.
    Restituisce lista di spettacoli.
    """
    soup = BeautifulSoup(html, "lxml")
    out = []
    for m in soup.select("div.movie--preview"):
        t = m.select_one("a.movie__title")
        if not t:
            continue
        titolo = pulisci(t.get_text())
        # il titolo ha due link (testo e immagine): prendiamo il primo con testo
        for a in m.select("a.movie__title"):
            if pulisci(a.get_text()):
                titolo = pulisci(a.get_text())
                break
        scheda = t.get("href")
        etichette = [pulisci(x.get_text()) for x in m.select(".film-label")]
        vos = "VOS" in etichette or "V.O." in titolo.upper() or "ORIGINAL VERSION" in titolo.upper()
        regia = ""
        for p in m.select("p.movie__option"):
            s = pulisci(p.get_text())
            if s.startswith("Regia:"):
                regia = s[len("Regia:"):].strip()
        for a in m.select("a[data-time]"):
            riga = a.find_parent(class_="row")
            luogo = riga.select_one(".time-select__place") if riga else None
            sala = pulisci(luogo.get_text()) if luogo else ""
            sala = re.sub(r"^\S+\s+\d{2}/\d{2}/\d{4}\s*", "", sala)
            nome = sala
            if filtro is not None:
                nome = next((n for n, k in filtro.items() if k in sala.lower()), None)
                if nome is None:
                    continue
            try:
                quando = datetime.fromtimestamp(int(a["data-time"]) / 1000, tz=timezone.utc).astimezone(ROME)
            except (KeyError, ValueError):
                continue
            out.append({
                "cinema": nome,
                "titolo": titolo,
                "regia": regia,
                "vos": vos,
                "scheda": scheda,
                "biglietti": a.get("href"),
                "inizio": quando.isoformat(timespec="minutes"),
            })
    return out


def parse_circuito(html, filtro):
    soup = BeautifulSoup(html, "lxml")
    out = []
    for art in soup.select("article.film-list--item"):
        titolo_el = art.select_one(".item-title")
        if not titolo_el:
            continue
        titolo = pulisci(titolo_el.get_text())
        link = titolo_el.find("a")
        scheda = link.get("href") if link else None
        sub = art.select_one(".item-subtitle")
        regia = pulisci(sub.get_text()) if sub else ""
        regia = re.sub(r"^di\s+", "", regia)
        vos = art.get("data-vos") == "true"
        blob = art.select_one(".item-projections")
        if not blob:
            continue
        try:
            proiezioni = json.loads(blob.get_text())
        except json.JSONDecodeError:
            continue
        for p in proiezioni:
            nome = next((n for n, k in filtro.items() if k in (p.get("cinema_name") or "").lower()), None)
            if nome is None:
                continue
            quando = datetime.fromisoformat(p["start"]).astimezone(ROME)
            out.append({
                "cinema": nome,
                "titolo": titolo,
                "regia": regia,
                "vos": vos,
                "scheda": scheda,
                "biglietti": p.get("projection_url"),
                "inizio": quando.isoformat(timespec="minutes"),
            })
    return out


def sintesi(testo, massimo=230):
    """Accorcia la trama: prime frasi intere fino a ~230 caratteri (nessuna riscrittura)."""
    testo = pulisci(testo)
    if len(testo) <= massimo:
        return testo
    frasi = re.split(r"(?<=[.!?…])\s+", testo)
    out = ""
    for f in frasi:
        if out and len(out) + 1 + len(f) > massimo:
            break
        out = f if not out else out + " " + f
    if len(out) > massimo + 40:  # prima frase lunghissima: taglia a fine parola
        out = out[: massimo].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return out


def parse_scheda(html):
    """Estrae genere, durata e trama da una scheda (18tickets o circuitocinemabologna.it)."""
    soup = BeautifulSoup(html, "lxml")
    genere = trama = ""
    # 18tickets: <p class="movie__option"><strong>Genere:</strong> ...</p> e <div id="plotPanel">
    for p in soup.select("p.movie__option"):
        s = pulisci(p.get_text())
        if s.startswith("Genere:"):
            genere = s[len("Genere:"):].strip()
            break
    pannello = soup.select_one("#plotPanel")
    if pannello:
        trama = pulisci(pannello.get_text())
    # circuitocinemabologna.it
    if not genere:
        g = soup.select_one(".info-box--item.genere .content")
        if g:
            genere = pulisci(g.get_text())
    if not trama:
        d = soup.select_one("p.item-desc")
        if d:
            trama = pulisci(d.get_text())
    m = re.search(r"Durata:\s*(\d{2,3})\s*min", soup.get_text(" "))
    return {"genere": genere, "durata": int(m.group(1)) if m else None, "trama": sintesi(trama)}


def arricchisci(spettacoli, vecchi):
    """Aggiunge genere/durata/trama a ogni spettacolo, leggendo ogni scheda una sola volta."""
    cache = {}
    for s in vecchi:  # riusa quanto già trovato nelle esecuzioni precedenti
        if s.get("scheda") and (s.get("genere") or s.get("trama")):
            cache[s["scheda"]] = {k: s.get(k) for k in ("genere", "durata", "trama")}
    for url in sorted({s["scheda"] for s in spettacoli if s.get("scheda")}):
        if url in cache:
            continue
        try:
            cache[url] = parse_scheda(get(url))
            time.sleep(0.5)
        except Exception as e:
            print(f"scheda non letta {url}: {e}", file=sys.stderr)
    for s in spettacoli:
        d = cache.get(s.get("scheda"), {})
        s["genere"] = d.get("genere") or ""
        s["durata"] = d.get("durata")
        s["trama"] = d.get("trama") or ""


FONTI = [
    ("Pop Up Cinema", "https://popupcinema.18tickets.it/", lambda h: parse_18tickets(h, CINEMA_POPUP)),
    ("Modernissimo", "https://modernissimo.cinetecabologna.18tickets.it/",
     lambda h: parse_18tickets(h, {"Modernissimo": "modernissimo"})),
    ("Circuito Cinema Bologna", "https://www.circuitocinemabologna.it/", lambda h: parse_circuito(h, CINEMA_CIRCUITO)),
]


def main():
    oggi = datetime.now(ROME).date()
    fine = oggi + timedelta(days=GIORNI - 1)
    spettacoli, errori = [], []
    for nome, url, parser in FONTI:
        try:
            trovati = parser(get(url))
            if not trovati:
                errori.append(f"{nome}: nessuno spettacolo trovato (il sito potrebbe essere cambiato)")
            spettacoli += trovati
        except Exception as e:  # una fonte rotta non deve bloccare le altre
            errori.append(f"{nome}: {e}")
            print(f"ERRORE {nome}: {e}", file=sys.stderr)

    spettacoli = [s for s in spettacoli if oggi <= datetime.fromisoformat(s["inizio"]).date() <= fine]
    spettacoli.sort(key=lambda s: (s["inizio"], s["cinema"], s["titolo"]))

    # se tutte le fonti falliscono, non sovrascrivere i dati precedenti
    if not spettacoli and OUT.exists():
        print("Nessun dato nuovo: mantengo il file precedente", file=sys.stderr)
        return 1

    vecchi = []
    if OUT.exists():
        try:
            vecchi = json.loads(OUT.read_text(encoding="utf-8")).get("spettacoli", [])
        except (json.JSONDecodeError, OSError):
            pass
    arricchisci(spettacoli, vecchi)

    dati = {
        "aggiornato": datetime.now(ROME).isoformat(timespec="minutes"),
        "da": oggi.isoformat(),
        "a": fine.isoformat(),
        "errori": errori,
        "spettacoli": spettacoli,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dati, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(spettacoli)} spettacoli salvati; errori: {errori or 'nessuno'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
