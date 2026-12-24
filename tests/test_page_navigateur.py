# -*- coding: utf-8 -*-
"""La page de lidar2map dans un vrai navigateur.

test_serve_web.py vérifie le serveur et le texte de la page, sans jamais
exécuter son JavaScript. Ici, lidar2map est lancé depuis les sources comme par
un utilisateur (sans navigateur ni icône, dossier d'état jetable, sans
amorçage), et Playwright (bibliothèque de Microsoft qui pilote un vrai
Chromium) charge sa page : aucune erreur JavaScript ni réponse en échec,
bascule FR / EN, panneau Réglages commun (version, case de démarrage
automatique), aide, historique, parcours des fichiers par le serveur, et page
rechargée pendant un vrai traitement.

Sans Playwright, le test est sauté ; la CI l'installe (job « navigateur »).
Jumeau de test_page_navigateur.py de gpxsolar.

    python -m pip install playwright
    python -m playwright install chromium
    python tests/test_page_navigateur.py
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from nico579_commons import serveweb

try:
    from playwright.sync_api import Error as ErreurPlaywright, expect, sync_playwright
except ImportError:
    sync_playwright = None

RACINE = Path(__file__).resolve().parent.parent
VERSION = re.search(r'^VERSION\s*=\s*"([^"]+)"', (RACINE / "lidar2map.py").read_text(encoding="utf-8"),
                    re.MULTILINE).group(1)


def port_libre():
    with socket.socket() as sonde:
        sonde.bind(("127.0.0.1", 0))
        return sonde.getsockname()[1]


@unittest.skipIf(sync_playwright is None, "Playwright absent")
class PageLidar2map(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dossier = tempfile.TemporaryDirectory()
        cls.journal = open(Path(cls.dossier.name) / "serveur.log", "wb")
        depart = port_libre()
        # Un réseau qui accepte les connexions sans jamais répondre : un
        # traitement qui télécharge reste en cours aussi longtemps qu'il le faut.
        cls.reseau = socket.create_server(("127.0.0.1", 0))
        proxy = "http://127.0.0.1:%d" % cls.reseau.getsockname()[1]
        environnement = dict(os.environ, LIDAR2MAP_HOME=cls.dossier.name, LIDAR2MAP_BOOTSTRAP="none",
                             HTTPS_PROXY=proxy, HTTP_PROXY=proxy, NO_PROXY="127.0.0.1,localhost")
        cls.processus = subprocess.Popen(
            [sys.executable, str(RACINE / "lidar2map.py"), "--serve-gui", "--port", str(depart),
             "--no-browser", "--no-tray"],
            cwd=cls.dossier.name, env=environnement, stdout=cls.journal, stderr=subprocess.STDOUT)
        cls.adresse = None
        limite = time.monotonic() + 120
        while cls.adresse is None and time.monotonic() < limite:
            if cls.processus.poll() is not None:
                break
            for port in range(depart, depart + 10):
                if serveweb.instance_existante("lidar2map", "127.0.0.1", port, timeout=.3):
                    cls.adresse = f"http://127.0.0.1:{port}/"
                    break
            time.sleep(.2)
        if cls.adresse is None:
            cls.arreter()
            raise AssertionError("lidar2map n'a pas démarré : "
                                 + (Path(cls.dossier.name) / "serveur.log").read_text(errors="replace")[-2000:])
        cls.playwright = sync_playwright().start()
        try:
            cls.navigateur = cls.playwright.chromium.launch(headless=True)
        except ErreurPlaywright as erreur:
            cls.playwright.stop()
            cls.arreter()
            raise unittest.SkipTest(f"Chromium absent : {erreur}")

    @classmethod
    def arreter(cls):
        # Sans icône, lidar2map ne s'arrête que par Ctrl+C : le test le termine.
        if cls.processus.poll() is None:
            cls.processus.terminate()
            try:
                cls.processus.wait(15)
            except subprocess.TimeoutExpired:
                cls.processus.kill()
                cls.processus.wait()
        cls.reseau.close()
        cls.journal.close()
        cls.dossier.cleanup()

    @classmethod
    def tearDownClass(cls):
        cls.navigateur.close()
        cls.playwright.stop()
        cls.arreter()

    def setUp(self):
        # Sans l'historique du test précédent, rien ne remplit le formulaire.
        (Path(self.dossier.name) / "historique.json").unlink(missing_ok=True)
        self.contexte = self.navigateur.new_context(locale="fr-FR", viewport={"width": 1280, "height": 800})
        self.page = self.contexte.new_page()
        self.erreurs, self.alertes = [], []
        self.contexte.on("dialog", self.noter_alerte)
        self.page.on("pageerror", lambda erreur: self.erreurs.append(str(erreur)))
        self.page.on("console", lambda message: self.erreurs.append(message.text)
                     if message.type == "error" else None)
        self.page.on("response", lambda r: self.erreurs.append(f"HTTP {r.status} {r.url}")
                     if r.status >= 400 else None)
        # L'historique est demandé en dernier : la page est alors remplie.
        with self.page.expect_response("**/api/historique"):
            self.page.goto(self.adresse)
        expect(self.page.locator("#btn-run")).to_be_visible()

    def noter_alerte(self, alerte):
        self.alertes.append(alerte.message)
        alerte.dismiss()

    def tearDown(self):
        self.contexte.close()
        self.assertEqual((self.erreurs, self.alertes), ([], []))

    def test_la_page_se_charge_et_change_de_langue(self):
        expect(self.page.locator("#btn-run")).to_have_text("▶ Lancer")
        self.page.get_by_role("button", name="EN", exact=True).click()
        expect(self.page.locator("html")).to_have_attribute("lang", "en")
        expect(self.page.locator("#btn-run")).to_have_text("▶ Run")
        expect(self.page.locator("#nico579-reglages-bouton")).to_have_text("⚙ Settings…")
        self.page.get_by_role("button", name="FR", exact=True).click()
        expect(self.page.locator("#btn-run")).to_have_text("▶ Lancer")
        expect(self.page.locator("#nico579-maj")).to_be_hidden()

    def test_le_panneau_reglages_commun(self):
        self.page.locator("#nico579-reglages-bouton").click()
        panneau = self.page.get_by_role("dialog", name="Réglages")
        expect(panneau).to_contain_text(f"Version {VERSION}")
        # La case « Démarrer automatiquement avec le système » : affichée, jamais
        # cochée ici, puisqu'elle écrit dans le système.
        expect(panneau.get_by_role("checkbox")).to_be_visible()
        self.page.keyboard.press("Escape")
        expect(panneau).to_be_hidden()

    def test_aide_et_historique(self):
        self.page.locator("#btn-help").click()
        aide = self.page.locator("#help-modal")
        expect(aide).to_be_visible()
        aide.get_by_role("button", name="Fermer").click()
        expect(aide).to_be_hidden()
        self.page.locator("#btn-hist").click()
        expect(self.page.locator("#panneau-hist")).to_be_visible()
        self.page.locator("#btn-hist").click()
        expect(self.page.locator("#panneau-hist")).to_be_hidden()

    def test_le_serveur_parcourt_les_dossiers(self):
        self.page.locator("#f-dossier + button").click()
        parcours = self.page.locator("#browse-modal")
        expect(parcours).to_be_visible()
        expect(self.page.locator("#browse-path")).not_to_be_empty()
        expect(self.page.locator("#browse-list > *").first).to_be_visible()
        parcours.get_by_role("button", name="Fermer").click()
        expect(parcours).to_be_hidden()

    def test_le_parcours_remonte_jusqu_aux_lecteurs(self):
        # Les réponses d'un serveur Windows, quel que soit le système du test.
        dossiers = {
            "": {"path": "C:\\", "parent": "lecteurs:", "dirs": ["Users"], "files": []},
            "lecteurs:": {"path": "", "parent": None, "dirs": ["C:\\", "D:\\"], "files": []},
            "D:\\": {"path": "D:\\", "parent": "lecteurs:", "dirs": ["cartes"], "files": []},
            "D:\\cartes": {"path": "D:\\cartes", "parent": "D:\\", "dirs": [], "files": []}}
        dossiers["C:\\"] = dossiers[""]
        self.page.route("**/api/browse-dir?*", lambda route: route.fulfill(
            json=dossiers[parse_qs(urlparse(route.request.url).query).get("path", [""])[0]]))
        chemin, choisir = self.page.locator("#browse-path"), self.page.locator("#browse-confirm")
        self.page.locator("#f-dossier + button").click()
        expect(chemin).to_have_text("C:\\")
        self.page.locator("#browse-up").click()
        expect(chemin).to_have_text("Lecteurs")
        expect(self.page.locator("#browse-up")).to_be_disabled()
        expect(choisir).to_be_disabled()   # la liste n'est pas un dossier
        self.page.locator("#browse-list > *", has_text="D:").click()
        expect(chemin).to_have_text("D:\\")
        self.page.locator("#browse-list > *", has_text="cartes").click()
        expect(chemin).to_have_text("D:\\cartes")
        choisir.click()
        expect(self.page.locator("#f-dossier")).to_have_value("D:\\cartes")

    def test_l_historique_masque_ne_remplace_pas_une_cle(self):
        champs = self.page.locator("#f-apikey"), self.page.locator("#f-lidar-apikey")
        masque = {"type": "scan", "nom": "essai", "apikey": "***", "lidar_apikey": "***"}
        # Rappelé pendant que la page est ouverte (fin d'un traitement, historique).
        self.page.evaluate("""cfg => {
            document.getElementById('f-apikey').value = 'cle-ign';
            document.getElementById('f-lidar-apikey').value = 'cle-lidar';
            loadConfig(cfg); }""", masque)
        expect(self.page.locator("#f-nom")).to_have_value("essai")
        for champ, cle in zip(champs, ("cle-ign", "cle-lidar")):
            expect(champ).to_have_value(cle)
        # Rappelé à l'ouverture de la page.
        (Path(self.dossier.name) / "historique.json").write_text(json.dumps(
            [{"id": "1", "statut": "ok", "type": "scan", "nom": "essai", "params": masque}]), encoding="utf-8")
        self.page.reload()
        expect(self.page.locator("#f-nom")).to_have_value("essai")
        for champ in champs:
            expect(champ).not_to_have_value("***")

    def attendre_en_cours(self, page):
        expect(page.locator("#btn-stop")).to_be_enabled()
        expect(page.locator("#btn-run")).to_be_disabled()
        expect(page.locator("#f-nom")).to_be_disabled()
        # Une ligne écrite par le traitement lui-même, une seule fois.
        expect(page.locator("#log-content span", has_text="(in progress)")).to_have_count(1, timeout=30_000)

    def test_une_page_rechargee_reprend_le_traitement(self):
        self.page.locator("label[for=t-scan]").click()
        self.page.locator("#f-mode").select_option("gps")
        self.page.locator("#f-gps").fill("44.05,5.05")
        self.page.locator("#f-largeur-gps").fill("2")
        self.page.locator("#f-nom").fill("essai")
        self.page.locator("#btn-run").click()
        self.attendre_en_cours(self.page)
        reglages = self.page.evaluate("getConfig()")
        self.page.reload()
        self.attendre_en_cours(self.page)
        self.assertEqual(self.page.evaluate("getConfig()"), reglages)
        # Un second onglet voit la même chose, sans rien prendre au premier.
        second = self.contexte.new_page()
        second.goto(self.adresse)
        self.attendre_en_cours(second)
        # L'arrêt est gracieux, donc long : une page rechargée pendant ce
        # temps, ou un autre onglet, n'y voient pas un échec (aucune alerte).
        self.page.locator("#btn-stop").click()
        expect(self.page.locator("#log-status")).to_have_text("⚠ Arrêté")
        self.page.reload()
        for page in (self.page, second):
            expect(page.locator("#log-status")).to_have_text("⚠ Arrêté")
            expect(page.locator("#btn-run")).to_be_enabled(timeout=30_000)
            expect(page.locator("#log-status")).to_have_text("⚠ Arrêté")
        # Rouverte après la fin, la page en montre encore le journal.
        self.page.reload()
        expect(self.page.locator("#log-content")).to_contain_text("Terminé (code")
        expect(self.page.locator("#btn-run")).to_be_enabled()


if __name__ == "__main__":
    unittest.main()
