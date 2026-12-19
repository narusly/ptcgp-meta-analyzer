"""Réveille l'app en ligne si Streamlit Community Cloud l'a endormie (page « Zzzz » après 12 h sans
visite), puis attend que le classement s'affiche : une visite d'un vrai navigateur compte comme du
trafic. Lancé toutes les 3 h par .github/workflows/reveil.yml.

    pip install playwright && python -m playwright install chromium
    python scripts/reveil.py [URL]

REVEIL_NAVIGATEUR=chrome utilise le Chrome installé au lieu du Chromium de Playwright.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

from playwright.sync_api import TimeoutError as Timeout
from playwright.sync_api import sync_playwright

URL = "https://ptcgp-meta-analyzer.streamlit.app"
WAKE = "Yes, get this app back up!"  # bouton de la page de veille
READY = "Victoire attendue"  # chiffre affiché une fois le classement calculé
APP_FRAME = "iframe[src*='/~/+/']"  # l'app tourne dans ce cadre (un autre sert à la page d'état de Streamlit)
SLEEPING = 12  # statut de /api/v2/app/status quand l'app dort


def status(url: str) -> int | None:
    try:
        with urllib.request.urlopen(f"{url}/api/v2/app/status", timeout=30) as response:
            return json.load(response).get("status")
    except Exception:
        return None


def main(url: str = URL) -> int:
    print(f"Statut avant : {status(url)} ({SLEEPING} = endormie)")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.environ.get("REVEIL_NAVIGATEUR") or None)
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        page.goto(url, wait_until="domcontentloaded", timeout=120_000)
        wake = page.get_by_role("button", name=WAKE)
        try:
            wake.wait_for(timeout=20_000)
        except Timeout:
            print("L'app était éveillée")
        else:
            print("L'app dormait : réveil demandé")
            wake.click()
        try:  # réveil (1 à 2 min), téléchargement des tables puis calcul du classement
            page.frame_locator(APP_FRAME).get_by_text(READY, exact=True).first.wait_for(timeout=900_000)
        except Timeout:
            page.screenshot(path="reveil.png", full_page=True)
            print("Le classement ne s'est pas affiché en 15 minutes (capture : reveil.png)")
            return 1
        print("Classement affiché")
        page.wait_for_timeout(10_000)  # reste un peu connecté, comme un vrai visiteur
        browser.close()
    print(f"Statut après : {status(url)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
