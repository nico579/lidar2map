"""Régressions du serveur web (--serve-gui, phase 1 : routes en lecture
seule) : sécurité (hote_autorise, calquée sur SecuriteWebTests dans
blink2video/test_serve_security_audit.py) et service réel des 3 routes +
fichiers statiques, comme test_phone_share.py le fait déjà pour
_PartageServeur.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock


os.environ["LIDAR2MAP_BOOTSTRAP"] = "none"
# Jamais les vrais dossiers d'état et de sorties de l'utilisateur (voir
# _dossiers.py) : run_tests.py en fournit un, sinon un dossier temporaire.
if not os.environ.get("LIDAR2MAP_HOME"):
    os.environ["LIDAR2MAP_HOME"] = tempfile.mkdtemp(prefix="lidar2map-tests-")
ROOT = Path(__file__).resolve().parent.parent

# spec_from_file_location n'ajoute pas le dossier du script à sys.path (même
# raison que le fixup en tête de lidar2map.py, ligne ~564) : chaque module
# testé est donc chargé explicitement par son chemin, pas par un `import`
# nu qui échouerait depuis Tests/. Enregistré dans sys.modules AVANT
# exec_module (comme le ferait un vrai import) : get_help() lit
# sys.modules[__name__].__doc__, absent sinon (KeyError, jamais atteint en
# usage réel où __name__ vaut toujours "__main__", déjà enregistré par
# Python lui-même).
_SPEC_L2M = importlib.util.spec_from_file_location("l2m_serve_web", ROOT / "lidar2map.py")
L2M = importlib.util.module_from_spec(_SPEC_L2M)
sys.modules[_SPEC_L2M.name] = L2M
_SPEC_L2M.loader.exec_module(L2M)

_SPEC_SW = importlib.util.spec_from_file_location("l2m_serve_web_module", ROOT / "_serve_web.py")
_serve_web = importlib.util.module_from_spec(_SPEC_SW)
_SPEC_SW.loader.exec_module(_serve_web)
from nico579_commons import demarrage, langue, serveweb  # noqa: E402


class HoteAutoriseTests(unittest.TestCase):
    """Mêmes cas que SecuriteWebTests (blink2video) : hote_autorise() est
    une copie directe de celle de blink2video/serve.py, même construction
    d'instance sans socket réel (Handler.__new__, attributs posés à la
    main)."""

    def handler(self, client="127.0.0.1", host="127.0.0.1", trusted_host=""):
        handler = _serve_web.Handler.__new__(_serve_web.Handler)
        handler.client_address = (client, 12345)
        handler.headers = {"Host": host}
        handler.path = "/api/init"
        handler.trusted_host = trusted_host
        return handler

    def test_host_local_ne_suffit_pas_a_un_client_distant(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LIDAR2MAP_TRUSTED_LOOPBACK_PROXY", None)
            self.assertFalse(self.handler(client="192.0.2.4").hote_autorise())
            self.assertTrue(self.handler().hote_autorise())

    def test_host_invalide_refuse(self):
        self.assertFalse(self.handler(host="evil.example.com").hote_autorise())

    def test_origin_absente_ok_si_host_valide(self):
        self.assertTrue(self.handler().hote_autorise())

    def test_origin_valide_acceptee(self):
        handler = self.handler()
        handler.headers["Origin"] = "http://127.0.0.1"
        self.assertTrue(handler.hote_autorise())

    def test_origin_invalide_refusee(self):
        handler = self.handler()
        handler.headers["Origin"] = "http://attaquant.example"
        self.assertFalse(handler.hote_autorise())

    def test_origin_malformee_refusee_sans_lever(self):
        # urlparse lève ValueError sur certaines formes manifestement
        # invalides (IPv6 mal fermé) plutôt que de rendre un hostname vide :
        # même piège que celui audité et corrigé côté blink2video (voir
        # test_origin_malformee_refusee_sans_lever dans ce même dépôt).
        handler = self.handler()
        handler.headers["Origin"] = "http://[invalid"
        self.assertFalse(handler.hote_autorise())

    def test_hote_de_confiance_sans_opt_in_reste_refuse(self):
        handler = self.handler(client="100.101.194.5", host="100.101.194.5")
        self.assertFalse(handler.hote_autorise())

    def test_hote_de_confiance_accepte_un_client_distant_qui_le_designe(self):
        handler = self.handler(client="100.101.194.5", host="100.101.194.5",
                               trusted_host="100.101.194.5")
        self.assertTrue(handler.hote_autorise())

    def test_hote_de_confiance_n_elargit_pas_a_un_host_different(self):
        handler = self.handler(client="100.101.194.5", host="un-autre-host.example",
                               trusted_host="100.101.194.5")
        self.assertFalse(handler.hote_autorise())

    def test_proxy_local_exige_un_opt_in_et_un_host_loopback(self):
        with mock.patch.dict(os.environ, {"LIDAR2MAP_TRUSTED_LOOPBACK_PROXY": "1"}):
            self.assertTrue(self.handler(client="172.18.0.1").hote_autorise())
            self.assertFalse(
                self.handler(client="172.18.0.1", host="192.168.1.20").hote_autorise()
            )


class RoutesLectureSeuleTests(unittest.TestCase):
    """Serveur réellement démarré, routes interrogées en HTTP (comme
    test_phone_share.py le fait pour _PartageServeur) - branchées sur les
    vraies fonctions de lidar2map.py, pas des doublures."""

    def setUp(self):
        # clear-historique/set-lang appellent le vrai code, qui écrit sur
        # L2M._HISTORIQUE_PATH/_PREFS_PATH : sans isoler ces chemins, ce test
        # écrase le fichier réel de l'utilisateur à chaque exécution (vécu en
        # réel le 2026-09-18, historique de 50 entrées remplacé par [],
        # restauré depuis la sauvegarde pré-migration). Même pattern que
        # HistoryFixture dans _test_split_history.py.
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_ctx.name)
        self.old_historique_path = L2M._HISTORIQUE_PATH
        self.old_prefs_path = L2M._PREFS_PATH
        L2M._HISTORIQUE_PATH = self.tmp / "historique.json"
        L2M._PREFS_PATH = self.tmp / "preferences.json"

        self.api = L2M.Api()

        # Les routes de la case de demarrage sont celles du commun, avec l'entree de lidar2map.
        import _autostart
        routes_demarrage_get, routes_demarrage_post = demarrage.routes(_autostart.entree, lambda: "fr")
        # Le choix FR / EN est celui du commun, avec les preferences de lidar2map.
        routes_langue_get, routes_langue_post = langue.routes(
            lambda: L2M._lire_prefs().get("lang"), lambda code: L2M._ecrire_pref("lang", code))

        def _launch(cfg):
            erreur = L2M._valider_cfg_web(cfg or {})
            if erreur:
                return {"error": erreur}
            return self.api.launch(cfg or {})

        self.server = serveweb.demarrer(
            handler=_serve_web.Handler, bind="127.0.0.1", port=0, trusted_host="",
            gui_dir=ROOT / "gui",
            api_routes={
                **routes_demarrage_get,
                **routes_langue_get,
                "init": L2M._api_get_init_data,
                "historique": L2M._lire_historique,
                "usage": L2M._api_get_usage,
                "help": self.api.get_help,
                "projets": self.api.get_projets,
                "browse-dir": L2M._api_browse_dir,
                "poll-log": self.api.poll_log,
                "autocomplete-ville": self.api.autocomplete_ville,
            },
            post_routes={
                "launch": _launch,
                "stop": lambda payload: {"result": self.api.stop()},
                "clear-historique": lambda _payload: self.api.clear_historique(),
                **routes_langue_post,
                "set-trusted-host": lambda payload: self.api.set_trusted_host((payload or {}).get("host", "")),
                **routes_demarrage_post,
            },
            favicon=L2M._fichier_icone(ROOT / "gui"),
        )
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        L2M._HISTORIQUE_PATH = self.old_historique_path
        L2M._PREFS_PATH = self.old_prefs_path
        self.tmp_ctx.cleanup()

    def _get(self, path, headers=None):
        # /api/usage parcourt les vrais dossiers cache/production (os.walk) :
        # sur une machine avec un cache LiDAR déjà volumineux, ça peut
        # dépasser plusieurs secondes. 20s de marge, pas 5.
        req = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.status, response.read()

    def _post(self, path, payload=None):
        corps = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=corps, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, response.read()

    def test_page_index_reference_les_fichiers_statiques_externes(self):
        status, body = self._get("/")
        html = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn('<link rel="stylesheet" href="/style.css">', html)
        self.assertIn('<link rel="icon" href="/favicon.ico">', html)
        self.assertIn('<script src="/web_bridge.js"></script>', html)
        self.assertIn('<script src="/app.js"></script>', html)
        self.assertNotIn("__LIDAR2MAP_CSS__", html)
        self.assertNotIn("__LIDAR2MAP_JS__", html)
        # Servi tel quel (C1) : c'est le fichier lui-même qui porte les
        # balises, et app.js appelle window.api dès son chargement.
        self.assertEqual(body, (ROOT / "gui" / "index.html").read_bytes())
        self.assertLess(html.index('src="/web_bridge.js"'), html.index('src="/app.js"'))

    def test_pont_window_api_sans_reliquat_pywebview(self):
        # C1 (docs/preconisations_evolution.md) : pywebview est retiré depuis
        # la 1.49, le pont s'appelle window.api.
        pont = (ROOT / "gui" / "web_bridge.js").read_text(encoding="utf-8")
        app = (ROOT / "gui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("window.api = {", pont)
        self.assertNotIn("window.pywebview", pont + app)
        self.assertNotIn("pywebview.api", pont + app)
        self.assertNotIn("pywebviewready", app)

    def test_fichiers_statiques_servis_tels_quels(self):
        _, body = self._get("/app.js")
        self.assertEqual(body, (ROOT / "gui" / "app.js").read_bytes())
        _, body = self._get("/style.css")
        self.assertEqual(body, (ROOT / "gui" / "style.css").read_bytes())
        _, body = self._get("/web_bridge.js")
        self.assertEqual(body, (ROOT / "gui" / "web_bridge.js").read_bytes())

    def test_icone_de_l_onglet(self):
        # Comme blink2video : /favicon.ico, gardé une semaine par le navigateur.
        with urllib.request.urlopen(self.base + "/favicon.ico", timeout=10) as reponse:
            self.assertEqual(reponse.headers["Content-Type"], "image/x-icon")
            self.assertEqual(reponse.headers["Cache-Control"], "public, max-age=604800")
            self.assertEqual(reponse.read(),
                             (ROOT / "assets" / "lidar2map.ico").read_bytes())


    def test_api_init_renvoie_les_donnees_reelles(self):
        status, body = self._get("/api/init")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertGreater(len(data["couches"]), 0)
        self.assertIn("providers", data)
        self.assertIn("active_provider", data)

    def test_api_init_annonce_version_et_pid_pour_la_barre_du_haut(self):
        # Affichés comme dans blink2video et watch2notif.
        data = json.loads(self._get("/api/init")[1])
        self.assertEqual(data["version"], L2M.VERSION)
        self.assertEqual(data["pid"], os.getpid())
        page = (ROOT / "gui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="server-info"', page)
        script = (ROOT / "gui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('"header.pid":"PID serveur {pid}"', script)
        self.assertIn('"header.pid":"Server PID {pid}"', script)

    def test_api_historique_renvoie_une_liste(self):
        status, body = self._get("/api/historique")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body), list)

    def test_api_usage_renvoie_les_3_tiers_dans_l_ordre(self):
        status, body = self._get("/api/usage")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual([t["key"] for t in data["tiers"]],
                         ["cache", "production", "projets"])

    def test_api_usage_accepte_des_racines_custom_en_query_string(self):
        with tempfile.TemporaryDirectory() as td:
            status, body = self._get(f"/api/usage?cache_dir={td}")
            data = json.loads(body)
            cache_tier = next(t for t in data["tiers"] if t["key"] == "cache")
            self.assertEqual(Path(cache_tier["path"]), Path(td))

    def test_route_inconnue_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/nope")
        self.assertEqual(ctx.exception.code, 404)

    def test_host_non_autorise_refuse_avec_403(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/", headers={"Host": "evil.example.com"})
        self.assertEqual(ctx.exception.code, 403)

    def test_origin_non_autorisee_refuse_avec_403(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/init", headers={"Origin": "http://attaquant.example"})
        self.assertEqual(ctx.exception.code, 403)

    def test_api_help_renvoie_le_docstring_module(self):
        status, body = self._get("/api/help")
        self.assertEqual(status, 200)
        self.assertIn("lidar2map", json.loads(body))

    def test_api_projets_renvoie_une_liste(self):
        status, body = self._get("/api/projets")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body), list)

    def test_api_poll_log_rend_la_suite_du_journal(self):
        self.api._journal.commencer("un")
        for ligne in "abc":
            self.api._journal.put({"line": ligne})
        for requete, attendu in (("?run=un&lus=2", "c"), ("?run=un&lus=3", ""),
                                 ("", "abc"), ("?run=autre&lus=2", "abc"),
                                 ("?run=un&lus=-1", "abc"), ("?run=un&lus=x", "abc")):
            with self.subTest(requete=requete):
                _, corps = self._get("/api/poll-log" + requete)
                self.assertEqual("".join(e["line"] for e in json.loads(corps)["items"]), attendu)

    def test_api_browse_dir_liste_de_vrais_sous_dossiers(self):
        status, body = self._get(f"/api/browse-dir?path={ROOT}")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(Path(data["path"]), ROOT.resolve())
        self.assertIn("gui", data["dirs"])
        # Nom réel du dossier de tests : « Tests » dans le dossier de travail,
        # « tests » dans le dépôt (deploy.py) ; en dur, la CI Linux/macOS
        # échouait depuis la v1.50.0.
        self.assertIn(Path(__file__).resolve().parent.name, data["dirs"])

    def test_api_launch_refuse_un_chemin_vers_un_dossier_systeme(self):
        cible = "C:\\Windows" if os.name == "nt" else "/etc"
        status, body = self._post("/api/launch", {"dossier": cible})
        data = json.loads(body)
        self.assertEqual(status, 200)  # erreur métier, pas HTTP
        self.assertIn("error", data)
        self.assertIsNone(self.api._process)  # rien n'a été lancé

    def test_la_langue_du_commun_est_gardee_dans_les_preferences(self):
        status, body = self._post("/api/langue", {"code": "en"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(json.loads(self._get("/api/langue")[1])["code"], "en")
        self.assertEqual(L2M._lire_prefs().get("lang"), "en")         # ce que lit _langue_console
        status, body = self._post("/api/langue", {"code": "de"})
        self.assertFalse(json.loads(body)["ok"])

    def test_clear_historique_repond_ok(self):
        status, body = self._post("/api/clear-historique")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_api_set_trusted_host_persiste_et_applique_a_chaud(self):
        # « à chaud » : Handler.trusted_host est un attribut de classe, la
        # nouvelle valeur doit s'appliquer sans redémarrer le serveur créé
        # dans setUp (contrairement à blink2video, qui doit relancer son
        # process serve.py pour un changement équivalent).
        #
        # L2M.Api.set_trusted_host() fait `import _serve_web` (nom canonique,
        # comme en usage réel où _serve_web.py n'est chargé qu'une fois) - ce
        # n'est PAS le module `_serve_web` importé en tête de ce fichier de
        # test sous l'alias l2m_serve_web_module (pour ne pas polluer le
        # sys.modules canonique). Un troisième chargement, sous le nom
        # canonique cette fois, apparaît donc dans sys.modules dès le premier
        # appel : c'est LUI qu'il faut interroger pour vérifier ce que le
        # code de production modifie réellement, pas l'alias de ce fichier.
        status, body = self._post("/api/set-trusted-host", {"host": "100.64.1.2"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(L2M._lire_prefs().get("trusted_host"), "100.64.1.2")
        self.assertEqual(sys.modules["_serve_web"].Handler.trusted_host, "100.64.1.2")
        self.assertEqual(L2M._api_get_init_data()["trusted_host"], "100.64.1.2")

    def test_api_set_trusted_host_espaces_sont_retires(self):
        status, body = self._post("/api/set-trusted-host", {"host": "  100.64.1.2  "})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(L2M._lire_prefs().get("trusted_host"), "100.64.1.2")

    def test_api_set_trusted_host_type_invalide_est_refuse(self):
        status, body = self._post("/api/set-trusted-host", {"host": 12345})
        self.assertEqual(status, 200)  # erreur métier, pas HTTP
        data = json.loads(body)
        self.assertFalse(data["ok"])
        self.assertIn("error", data)

    # La case « Démarrer automatiquement avec le système » est celle du commun
    # (nico579_commons.demarrage.routes, testée chez lui) : ici, seulement qu'elle est
    # branchée sur l'entrée de lidar2map. est_actif/activer/desactiver sont simulés : jamais
    # le vrai dossier Démarrage pendant ce test (test_autostart.py joue le vrai mécanisme,
    # avec un chemin isolé).
    def test_la_case_de_demarrage_active_l_entree_de_lidar2map(self):
        import _autostart
        with mock.patch.object(demarrage, "activer", return_value=[]) as m_activer, \
             mock.patch.object(demarrage, "est_actif", return_value=True):
            status, body = self._post("/api/autostart", {"actif": True})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertTrue(data["actif"])
        m_activer.assert_called_once()
        self.assertEqual(m_activer.call_args[0][0].nom, _autostart.entree().nom)

    def test_la_case_de_demarrage_desactive(self):
        with mock.patch.object(demarrage, "desactiver") as m_desactiver, \
             mock.patch.object(demarrage, "est_actif", return_value=False):
            status, body = self._post("/api/autostart", {"actif": False})
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertFalse(data["actif"])
        m_desactiver.assert_called_once()

    def test_un_refus_du_systeme_est_remonte_proprement(self):
        with mock.patch.object(demarrage, "activer", side_effect=RuntimeError("OS non supporte")), \
             mock.patch.object(demarrage, "est_actif", return_value=False):
            status, body = self._post("/api/autostart", {"actif": True})
        self.assertEqual(status, 200)  # erreur métier, pas HTTP
        data = json.loads(body)
        self.assertFalse(data["ok"])
        self.assertIn("error", data)

    def test_la_page_ne_porte_plus_sa_propre_case_de_demarrage(self):
        # Une seule case : celle du panneau Réglages commun.
        gui = ROOT / "gui"
        for nom in ("index.html", "app.js", "web_bridge.js"):
            texte = (gui / nom).read_text(encoding="utf-8")
            self.assertNotIn("remote-autostart", texte, nom)
            self.assertNotIn("set_autostart", texte, nom)
            self.assertNotIn("set_lang", texte, nom)
            self.assertNotIn("data-lang-btn", texte, nom)
        source = (ROOT / "lidar2map.py").read_text(encoding="utf-8")
        self.assertIn("demarrage.routes(_autostart.entree", source)

    def test_api_stop_sans_run_actif_ne_plante_pas(self):
        status, body = self._post("/api/stop")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"result": None})

    def test_post_route_inconnue_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/nope")
        self.assertEqual(ctx.exception.code, 404)

    def test_refus_d_un_post_avec_corps_ne_perd_jamais_la_reponse(self):
        # Répondre avant d'avoir lu le corps fermait la connexion sur des
        # octets non lus : RST sous Windows, réponse perdue (WinError 10053)
        # pour environ 5 % des requêtes, mesuré le 2026-09-26. Cinquante
        # envois avec un corps conséquent rendent la course presque certaine.
        for _ in range(50):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post("/api/nope", {"donnees": "x" * 20000})
            self.assertEqual(ctx.exception.code, 404)

    def test_post_host_non_autorise_refuse_avec_403(self):
        corps = json.dumps({}).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/api/langue", data=corps, method="POST",
            headers={"Content-Type": "application/json", "Host": "evil.example.com"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 403)


class IconesTests(unittest.TestCase):
    """Rangées comme celles de blink2video, watch2notif et gpxsolar :
    assets/<app>.png de 1254 px pour l'exécutable, assets/<app>.ico aux neuf
    tailles de celui de blink2video pour la zone de notification et
    l'onglet."""

    def test_png_et_ico_sous_assets(self):
        png = (ROOT / "assets" / "lidar2map.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(png[16:24], (1254).to_bytes(4, "big") * 2)
        ico = (ROOT / "assets" / "lidar2map.ico").read_bytes()
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")
        self.assertEqual(int.from_bytes(ico[4:6], "little"), 9)
        self.assertEqual(L2M._fichier_icone(ROOT / "gui"),
                         ROOT / "assets" / "lidar2map.ico")

    def test_remote_gui_trouve_l_icone_depuis_les_sources(self):
        # --remote-gui copie l'icône vers la machine distante et s'arrête
        # net s'il ne la trouve pas (bug vécu le 2026-08-04).
        spec = importlib.util.spec_from_file_location(
            "rlidar2map_GUI_icone", ROOT / "tools" / "rlidar2map_GUI.py")
        outil = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(outil)
        icone = outil.bundled_resource(f"assets/{outil.ICON_FILE_NAME}")
        self.assertEqual(icone, ROOT / "assets" / "lidar2map.png")
        self.assertTrue(icone.is_file())


class ServeurRobustesseTests(unittest.TestCase):
    """Entrées anormales et routes qui lèvent : le serveur répond toujours
    (JSON d'erreur), sans couper la connexion ni bloquer un fil."""

    def setUp(self):
        def _leve(*_args):
            raise ValueError("panne simulée")

        self.server = serveweb.demarrer(
            handler=_serve_web.Handler, bind="127.0.0.1", port=0, trusted_host="", gui_dir=ROOT / "gui",
            api_routes={"leve": _leve, "usage": _leve},
            post_routes={"leve": _leve, "echo": lambda payload: payload},
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _erreur(self, req):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        return ctx.exception.code, ctx.exception.read()

    def test_route_get_qui_leve_repond_500_json(self):
        for route in ("/api/leve", "/api/usage"):
            code, corps = self._erreur(urllib.request.Request(self.base + route))
            self.assertEqual(code, 500)
            self.assertIn("panne simulée", json.loads(corps)["error"])

    def test_route_post_qui_leve_repond_500_json(self):
        req = urllib.request.Request(self.base + "/api/leve", data=b"{}",
                                     method="POST")
        code, corps = self._erreur(req)
        self.assertEqual(code, 500)
        self.assertIn("ValueError", json.loads(corps)["error"])

    def test_corps_non_utf8_repond_400(self):
        req = urllib.request.Request(self.base + "/api/echo", data=b"\xff\xfe\x00{",
                                     method="POST")
        code, _ = self._erreur(req)
        self.assertEqual(code, 400)

    def test_content_length_negatif_repond_400_sans_bloquer(self):
        import socket
        port = self.server.server_address[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"POST /api/echo HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                      b"Content-Length: -1\r\n\r\n")
            reponse = s.recv(200)
        self.assertTrue(reponse.startswith(b"HTTP/1.1 400"), reponse)


class ApiEtatRunTests(unittest.TestCase):
    """État du run côté Api, sans subprocess réel."""

    def test_poll_log_ne_signale_pas_la_fin_avant_les_dernieres_lignes(self):
        # Simule le thread lecteur qui publie sa dernière ligne puis
        # _done=True PILE entre la lecture du journal et celle de _done.
        api = L2M.Api()
        api._hist_saved = True

        class _JournalQuiFinit(L2M.JournalDuTraitement):
            fini = False

            def suite(self, run="", lus=0):
                reponse = super().suite(run, lus)
                if not self.fini:
                    self.fini = True
                    self.put({"line": "✓ Terminé (code 0)\n", "tag": "ok"})
                    api._retcode = 0
                    api._done = True
                return reponse

        api._journal = _JournalQuiFinit()
        lignes, run, lus = [], "", 0
        for _ in range(3):
            r = api.poll_log(run, lus)
            run, lus = r["run"], r["lus"]
            lignes += [it.get("line") for it in r["items"]]
            if r["done"]:
                break
        self.assertTrue(r["done"])
        self.assertIn("✓ Terminé (code 0)\n", lignes)

    def test_launch_relache_le_verrou_si_la_construction_de_commande_leve(self):
        api = L2M.Api()
        with mock.patch.object(api, "_build_cmd", side_effect=TypeError("cfg")):
            with self.assertRaises(TypeError):
                api.launch({"type": "lidar"})
        self.assertFalse(api._launching)
        # Le lancement suivant n'est plus rejeté comme « déjà en cours ».
        with mock.patch.object(api, "_build_cmd", side_effect=TypeError("cfg")):
            with self.assertRaises(TypeError):
                api.launch({"type": "lidar"})

    def test_commande_relance_figee_vise_l_exe_et_pas_le_script(self):
        # Figé, _loader.py remplace argv[0] par _internal/lidar2map.py :
        # relancer argv tel quel exécutait un fichier texte. La relance
        # passe désormais par nico579_commons.relance, qui garde cette règle.
        from nico579_commons import relance
        argv = ["/app/_internal/lidar2map.py", "--serve-gui", "--port", "8766"]
        self.assertEqual(
            relance.commande(fige=True, executable="/app/lidar2map", argv=argv),
            ["/app/lidar2map", "--serve-gui", "--port", "8766"])
        self.assertEqual(
            relance.commande(fige=False, executable="/usr/bin/python3",
                             argv=["lidar2map.py", "--serve-gui"]),
            ["/usr/bin/python3", "lidar2map.py", "--serve-gui"])


class JournalDuTraitementTests(unittest.TestCase):
    """Le journal gardé par le serveur : chaque page le lit à son rythme."""

    def setUp(self):
        self.journal = L2M.JournalDuTraitement()
        self.journal.commencer("un")

    def _lus(self, run="", lus=0):
        return [e.get("line", e.get("pct")) for e in self.journal.suite(run, lus)["items"]]

    def test_une_page_recoit_la_suite_et_une_page_rechargee_recoit_tout(self):
        for ligne in "abc":
            self.journal.put({"line": ligne})
        lus = self.journal.suite()["lus"]
        self.journal.put({"line": "d"})
        self.assertEqual(self._lus("un", lus), ["d"])
        self.assertEqual(self._lus(), ["a", "b", "c", "d"])

    def test_un_nouveau_traitement_se_lit_depuis_son_debut(self):
        self.journal.put({"line": "a"})
        self.journal.commencer("deux")
        self.journal.put({"line": "z"})
        self.assertEqual(self._lus("un", 1), ["z"])

    def test_une_progression_remplace_la_precedente(self):
        self.journal.put({"line": "début"})
        for pct in range(100):
            self.journal.put({"pct": pct, "label": f"{pct}%"})
        self.assertEqual(self._lus("un", 40), [99])   # une page restée à 38 %
        self.journal.put({"line": "fin"})
        self.assertEqual(self._lus(), ["début", 99, "fin"])

    def test_le_journal_garde_autant_que_le_panneau_de_la_page(self):
        taille = L2M.JournalDuTraitement.TAILLE
        for numero in range(taille + 10):
            self.journal.put({"line": numero})
        self.assertEqual(self._lus(), list(range(10, taille + 10)))
        self.assertEqual(self._lus("un", taille + 8), [taille + 8, taille + 9])
        script = (ROOT / "gui" / "app.js").read_text(encoding="utf-8")
        self.assertIn(f"c.children.length > {taille}", script)


class SuiviParPlusieursPagesTests(unittest.TestCase):
    """Un vrai processus enfant, suivi par une page et retrouvé par une autre."""

    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.historique = Path(dossier.name) / "historique.json"
        isole = mock.patch.object(L2M, "_HISTORIQUE_PATH", self.historique)
        isole.start()
        self.addCleanup(isole.stop)
        self.api = L2M.Api()

    def _lancer(self, programme, **cfg):
        with mock.patch.object(self.api, "_build_cmd",
                               return_value=[sys.executable, "-c", programme]):
            reponse = self.api.launch({"type": "lidar", "nom": "essai", **cfg})
        self.addCleanup(self.api._process.stdout.close)
        return reponse

    def test_une_page_ouverte_apres_la_fin_retrouve_le_journal(self):
        run = self._lancer("print('bonjour')", lidar_apikey="secret")["run"]
        self.api._reader_t.join(30)
        premiere, seconde = self.api.poll_log(run, 0), self.api.poll_log()
        for page in (premiere, seconde):
            self.assertEqual((page["run"], page["done"], page["running"], page["code"]),
                             (run, True, False, 0))
            texte = "".join(e.get("line", "") for e in page["items"])
            self.assertIn("bonjour", texte)
            self.assertEqual(texte.count("History saved"), 1)
        # Le dossier de sortie ne s'ouvre qu'une fois, même avec deux onglets.
        self.assertTrue(premiere["result_dir"])
        self.assertIsNone(seconde["result_dir"])
        # Les réglages ne vont qu'à la page qui ignore ce traitement, sans la clé.
        self.assertNotIn("cfg", premiere)
        self.assertEqual(seconde["cfg"], {"type": "lidar", "nom": "essai"})
        self.assertEqual(len(json.loads(self.historique.read_text(encoding="utf-8"))), 1)

    def test_un_traitement_en_cours_et_son_arret_se_disent_a_toute_page(self):
        rien = self.api.poll_log()
        self.assertEqual((rien["run"], rien["running"], rien["items"]), ("", False, []))
        self._lancer("import time; time.sleep(30)")
        etat = self.api.poll_log()
        self.assertEqual((etat["running"], etat["stopping"]), (True, False))
        self.api.stop()
        self.assertTrue(self.api.poll_log()["stopping"])
        self.api._reader_t.join(30)
        etat = self.api.poll_log()
        self.assertEqual((etat["running"], etat["stopping"], etat["done"]), (False, True, True))


class UsageEtPartageTests(unittest.TestCase):
    def test_usage_total_egal_fichiers_racine_plus_sous_dossiers(self):
        with tempfile.TemporaryDirectory() as td:
            racine = Path(td)
            (racine / "a" / "b").mkdir(parents=True)
            (racine / "a" / "b" / "x.tif").write_bytes(b"1" * 300)
            (racine / "a" / "y.tif").write_bytes(b"2" * 20)
            (racine / "c").mkdir()
            (racine / "c" / "z.tif").write_bytes(b"3" * 5)
            (racine / "racine.txt").write_bytes(b"4" * 7)
            tiers = L2M._api_get_usage({"cache_dir": td})["tiers"]
            cache = next(t for t in tiers if t["key"] == "cache")
            self.assertEqual({c["label"]: c["bytes"] for c in cache["children"]},
                             {"a": 320, "c": 5})
            self.assertEqual(cache["bytes"], 332)

    def test_partage_nom_hors_latin1_et_fichier_disparu(self):
        with tempfile.TemporaryDirectory() as td:
            livrable = Path(td) / "cœur_山.mbtiles"
            livrable.write_bytes(b"sqlite-data")
            disparu = Path(td) / "disparu.mbtiles"
            disparu.write_bytes(b"x")
            serveur = L2M._PartageServeur()
            try:
                serveur.demarrer([livrable, disparu])
                disparu.unlink()
                base = f"http://127.0.0.1:{serveur._httpd.server_address[1]}/"
                with urllib.request.urlopen(base, timeout=5) as rep:
                    index = rep.read().decode("utf-8")
                self.assertNotIn("disparu.mbtiles", index)
                url = base + urllib.parse.quote(livrable.name)
                with urllib.request.urlopen(url, timeout=5) as rep:
                    self.assertEqual(rep.read(), b"sqlite-data")
                    dispo = rep.headers["Content-Disposition"]
                self.assertIn("filename*=UTF-8''" + urllib.parse.quote(livrable.name, safe=""),
                              dispo)
            finally:
                serveur.arreter()


class ValidationCfgWebTests(unittest.TestCase):
    """_valider_cfg_web : les chemins de cfg deviennent une entrée non fiable
    une fois launch()/start_share() exposées en HTTP (section 7 de l'analyse
    de migration) - garde-fou minimal, pas un système de permissions."""

    def test_cfg_vide_ou_sans_chemin_est_acceptee(self):
        self.assertEqual(L2M._valider_cfg_web({}), "")
        self.assertEqual(L2M._valider_cfg_web({"nom": "test"}), "")

    def test_chemin_normal_est_accepte(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(L2M._valider_cfg_web({"dossier": td}), "")

    def test_racine_d_un_disque_est_refusee(self):
        cible = "C:\\" if os.name == "nt" else "/"
        self.assertNotEqual(L2M._valider_cfg_web({"dossier": cible}), "")

    def test_dossier_systeme_connu_est_refuse(self):
        cible = "C:\\Windows" if os.name == "nt" else "/etc"
        self.assertNotEqual(L2M._valider_cfg_web({"cache_dir": cible}), "")

    def test_cfg_non_dict_est_refusee(self):
        self.assertNotEqual(L2M._valider_cfg_web(None), "")
        self.assertNotEqual(L2M._valider_cfg_web("chemin"), "")


class OpenFolderTests(unittest.TestCase):
    """S2 (docs/preconisations_evolution.md) : open_folder n'affiche que des
    dossiers existants. Avant, un fichier était ouvert avec son application
    associée, et un exécutable se lançait."""

    def setUp(self):
        tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_ctx.cleanup)
        self.tmp = Path(tmp_ctx.name)
        patcher = mock.patch.object(L2M.subprocess, "Popen")
        self.popen = patcher.start()
        self.addCleanup(patcher.stop)
        self.api = L2M.Api()

    def test_dossier_existant_ouvert(self):
        self.assertEqual(self.api.open_folder(str(self.tmp)), {"ok": True})
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args[0][0][1], str(self.tmp.resolve()))

    def test_fichier_refuse_sans_lancer_de_programme(self):
        fichier = self.tmp / "outil.exe"
        fichier.write_bytes(b"MZ")
        resultat = self.api.open_folder(str(fichier))
        self.assertFalse(resultat["ok"])
        self.assertIn(str(fichier), resultat["error"])
        self.popen.assert_not_called()

    def test_chemin_inexistant_vide_ou_non_texte_refuse(self):
        for chemin in (str(self.tmp / "absent"), "", "   ", None, 123, ["x"]):
            with self.subTest(chemin=chemin):
                self.assertFalse(self.api.open_folder(chemin)["ok"])
        self.popen.assert_not_called()

    def test_chemin_reseau_refuse_avant_tout_acces_disque(self):
        # Path remplacé : le moindre is_dir()/resolve() lèverait. Sous
        # Windows, il contacterait l'hôte en SMB avec l'identité de
        # l'utilisateur.
        with mock.patch.object(L2M.sys, "platform", "win32"), \
                mock.patch.object(L2M, "Path", side_effect=AssertionError("accès disque")):
            for chemin in (r"\\hote\partage\x.exe", "//hote/partage",
                           r"\\?\UNC\hote\partage", "/\\hote\\partage"):
                with self.subTest(chemin=chemin):
                    resultat = self.api.open_folder(chemin)
                    self.assertFalse(resultat["ok"])
                    self.assertIn("réseau", resultat["error"])
        self.popen.assert_not_called()

    def test_application_macos_refusee(self):
        (self.tmp / "Calculette.app").mkdir()
        with mock.patch.object(L2M.sys, "platform", "darwin"):
            self.assertFalse(self.api.open_folder(str(self.tmp / "Calculette.app"))["ok"])
        self.popen.assert_not_called()

    def test_echec_du_lancement_remonte(self):
        self.popen.side_effect = FileNotFoundError("xdg-open absent")
        resultat = self.api.open_folder(str(self.tmp))
        self.assertFalse(resultat["ok"])
        self.assertIn("xdg-open absent", resultat["error"])


class BrowseDirTests(unittest.TestCase):
    """_api_browse_dir : navigateur de dossiers côté serveur, remplace le
    sélecteur natif pywebview (retiré)."""

    def test_liste_dossiers_et_ignore_les_fichiers_sans_filtre_extension(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sous_dossier").mkdir()
            (root / "notes.txt").write_text("x", encoding="utf-8")
            data = L2M._api_browse_dir(str(root))
            self.assertEqual(data["dirs"], ["sous_dossier"])
            self.assertEqual(data["files"], [])

    def test_filtre_extension_montre_uniquement_les_fichiers_correspondants(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "carte.mbtiles").write_text("x", encoding="utf-8")
            (root / "notes.txt").write_text("x", encoding="utf-8")
            data = L2M._api_browse_dir(str(root), exts=[".mbtiles"], mode="file")
            self.assertEqual(data["files"], ["carte.mbtiles"])

    def test_mode_file_sans_extension_montre_tous_les_fichiers(self):
        # Regression du 2026-09-18 : decouvert en testant vraiment la page
        # (le sous-dossier fusion_raster/ contenait un vrai .mbtiles de
        # 300 Mo, affiche comme "(dossier vide)"). pickFile('f-source-decoupe',
        # false, []) et pickFile('f-remote-identity', false, []) passent tous
        # les deux exts=[] volontairement (une identite SSH n'a pas
        # d'extension fixe) : sans le param mode, le serveur ne pouvait pas
        # distinguer ce cas de pick_dir et cachait les fichiers dans les deux
        # cas.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "id_ed25519").write_text("x", encoding="utf-8")
            data = L2M._api_browse_dir(str(root), mode="file")
            self.assertEqual(data["files"], ["id_ed25519"])

    def test_mode_dir_ignore_les_fichiers_meme_avec_extension_fournie(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "carte.mbtiles").write_text("x", encoding="utf-8")
            data = L2M._api_browse_dir(str(root), exts=[".mbtiles"], mode="dir")
            self.assertEqual(data["files"], [])

    def test_chemin_invalide_replie_sur_le_dossier_de_travail(self):
        data = L2M._api_browse_dir("Z:\\ce\\chemin\\n_existe\\pas\\du\\tout")
        self.assertTrue(Path(data["path"]).is_dir())

    def test_la_racine_du_disque_mene_aux_lecteurs_sous_windows(self):
        for windows, parent in ((True, L2M.LECTEURS), (False, None)):
            with self.subTest(windows=windows), mock.patch.object(L2M, "WINDOWS", windows):
                self.assertEqual(L2M._api_browse_dir(ROOT.anchor)["parent"], parent)

    @unittest.skipUnless(os.name == "nt", "lecteurs de Windows")
    def test_la_liste_des_lecteurs(self):
        data = L2M._api_browse_dir(L2M.LECTEURS)
        self.assertEqual((data["path"], data["parent"], data["files"]), ("", None, []))
        self.assertIn(ROOT.anchor, data["dirs"])


class InstanceExistanteTests(unittest.TestCase):
    """La reconnaissance d'une instance (route /api/init, champ « app ») est celle de
    nico579_commons.serveweb, éprouvée là. Ici, seulement que la vraie route
    /api/init de lidar2map répond bien « lidar2map »."""

    def _demarrer_lidar2map(self):
        server = serveweb.demarrer(
            handler=_serve_web.Handler, bind="127.0.0.1", port=0, trusted_host="", gui_dir=ROOT / "gui",
            api_routes={"init": L2M._api_get_init_data}, post_routes={},
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_detecte_une_vraie_instance_lidar2map(self):
        port = self._demarrer_lidar2map()
        self.assertTrue(serveweb.instance_existante("lidar2map", "127.0.0.1", port))


class MainServeGuiRejoindreTests(unittest.TestCase):
    """main_serve_gui() : le chemin le plus sensible du prompt interactif -
    répondre « rejoindre » (Entrée seule, ou Y) ne doit surtout pas démarrer
    un second serveur, sinon les deux écriraient dans le même historique/
    cache en croyant chacun être seul. Le prompt lui-même (builtins.input)
    et sys.stdin.isatty sont mockés : aucun vrai terminal n'est nécessaire
    pour exercer cette branche en CI."""

    def setUp(self):
        self.server = serveweb.demarrer(
            handler=_serve_web.Handler, bind="127.0.0.1", port=0, trusted_host="", gui_dir=ROOT / "gui",
            api_routes={"init": L2M._api_get_init_data}, post_routes={},
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def test_reponse_par_defaut_rejoint_et_ne_demarre_pas_un_second_serveur(self):
        import webbrowser
        # --no-tray : sans lui, la branche "n" (nouveau serveur) atteindrait
        # _construire_tray_icon()/icon.run() et bloquerait indéfiniment sur
        # une vraie icône système en attente d'un clic qui ne viendra jamais
        # (vécu en réel le 2026-09-20 : un run de test resté accroché,
        # process tué à la main). time.sleep reste mocké ci-dessous pour la
        # branche --no-tray, qu'il redevient pertinent de traverser.
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port), "--no-tray"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=True), \
             mock.patch("builtins.input", return_value="") as m_input, \
             mock.patch.object(webbrowser, "open") as m_open:
            L2M.main_serve_gui()  # doit retourner, pas boucler ni sys.exit

        m_input.assert_called_once()
        m_open.assert_called_once_with(f"http://127.0.0.1:{self.port}/")
        # Le port de l'instance existante répond toujours SEUL : si
        # main_serve_gui avait quand même démarré un second serveur dessus,
        # la construction du Server aurait levé OSError plus haut (déjà
        # couvert par _premier_port_libre) - ici on vérifie l'absence
        # d'ouverture sur un port voisin, signe qu'aucun second serveur n'a
        # été tenté.
        for voisin in range(self.port + 1, self.port + L2M.PORT_RANGE_SIZE):
            self.assertFalse(serveweb.instance_existante("lidar2map", "127.0.0.1", voisin))

    def test_reponse_n_ne_rejoint_pas(self):
        # --no-browser volontairement ABSENT : c'est justement la branche
        # interactive (rejoindre/nouveau) qu'on veut exercer, elle est
        # sautée quand --no-browser est présent. threading.Timer est mocké
        # (pas juste webbrowser.open) pour qu'aucun thread différé ne puisse
        # ouvrir un vrai navigateur après la fin du test, une fois le
        # correctif with-block levé.
        # --no-tray : sans lui, la branche "n" (nouveau serveur) atteindrait
        # _construire_tray_icon()/icon.run() et bloquerait indéfiniment sur
        # une vraie icône système en attente d'un clic qui ne viendra jamais
        # (vécu en réel le 2026-09-20 : un run de test resté accroché,
        # process tué à la main). time.sleep reste mocké ci-dessous pour la
        # branche --no-tray, qu'il redevient pertinent de traverser.
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port), "--no-tray"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=True), \
             mock.patch("builtins.input", return_value="n"), \
             mock.patch.object(L2M.threading, "Timer") as m_timer, \
             _ctrl_c_apres_demarrage(), \
             self.assertRaises(SystemExit):
            L2M.main_serve_gui()

        # « N » : le Timer d'ouverture cible le NOUVEAU port (port+1), pas
        # l'instance existante - la branche « rejoindre » n'a pas été
        # prise. Le serveur créé pour ce port est refermé par le handler
        # KeyboardInterrupt lui-même (comportement normal d'un Ctrl+C) avant
        # que ce test ne reprenne la main, donc rien à vérifier après coup
        # sur ce port.
        m_timer.assert_called_once()
        url_programmee = m_timer.call_args.args[2][0]
        self.assertEqual(url_programmee, f"http://127.0.0.1:{self.port + 1}/")

    def _aucun_serveur_voisin(self):
        for voisin in range(self.port + 1, self.port + L2M.PORT_RANGE_SIZE):
            self.assertFalse(serveweb.instance_existante("lidar2map", "127.0.0.1", voisin))

    def test_sans_terminal_la_question_passe_par_la_page(self):
        # Double-clic Windows (console masquée), app macOS, raccourci Linux :
        # l'instance existante s'ouvre avec la question dans la page ; avant,
        # un second serveur démarrait en silence sur le port suivant.
        import webbrowser
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port), "--no-tray"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=False), \
             mock.patch("builtins.input") as m_input, \
             mock.patch.object(webbrowser, "open") as m_open:
            L2M.main_serve_gui()
        m_input.assert_not_called()
        # La question est posée dans la page (?deja-ouverte=1).
        m_open.assert_called_once_with(f"http://127.0.0.1:{self.port}/?deja-ouverte=1")
        self._aucun_serveur_voisin()

    def test_sans_navigateur_ne_lance_rien_si_une_instance_tourne(self):
        # Démarrage automatique (--no-browser) alors qu'un serveur tourne déjà :
        # ni second serveur, ni navigateur.
        import webbrowser
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port),
                "--no-browser", "--no-tray"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=True), \
             mock.patch("builtins.input") as m_input, \
             mock.patch.object(webbrowser, "open") as m_open:
            L2M.main_serve_gui()
        m_input.assert_not_called()
        m_open.assert_not_called()
        self._aucun_serveur_voisin()

    def test_new_instance_demarre_sans_question_sur_le_port_suivant(self):
        import contextlib
        import io
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port),
                "--new-instance", "--no-browser", "--no-tray"]
        sortie = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=True), \
             mock.patch("builtins.input") as m_input, \
             _ctrl_c_apres_demarrage(), \
             contextlib.redirect_stdout(sortie), \
             self.assertRaises(SystemExit):
            L2M.main_serve_gui()
        m_input.assert_not_called()
        self.assertIn(f"http://127.0.0.1:{self.port + 1}/", sortie.getvalue())

    def test_question_posee_en_francais_si_la_langue_enregistree_est_fr(self):
        import webbrowser
        argv = ["lidar2map.py", "--serve-gui", "--port", str(self.port), "--no-tray"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_lire_prefs", return_value={"lang": "fr"}), \
             mock.patch.object(L2M, "_terminal_interactif", return_value=True), \
             mock.patch("builtins.input", return_value="") as m_input, \
             mock.patch.object(webbrowser, "open") as m_open:
            L2M.main_serve_gui()
        self.assertIn("[O] La rejoindre", m_input.call_args.args[0])
        m_open.assert_called_once_with(f"http://127.0.0.1:{self.port}/")


class TerminalInteractifTests(unittest.TestCase):
    """Question dans le terminal seulement s'il est vu : sous Windows, l'exe
    garde une console masquée (hide_console) même lancé par double-clic."""

    class _Entree:
        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def test_sans_tty_jamais_interactif(self):
        self.assertFalse(L2M._terminal_interactif(
            stdin=self._Entree(False), plateforme="linux"))
        self.assertFalse(L2M._terminal_interactif(
            stdin=object(), plateforme="linux"))  # sans isatty()

    def test_tty_hors_windows_interactif(self):
        self.assertTrue(L2M._terminal_interactif(
            stdin=self._Entree(True), plateforme="darwin"))

    def test_windows_selon_la_visibilite_de_la_console(self):
        self.assertFalse(L2M._terminal_interactif(
            stdin=self._Entree(True), plateforme="win32",
            console_visible=lambda: False))
        self.assertTrue(L2M._terminal_interactif(
            stdin=self._Entree(True), plateforme="win32",
            console_visible=lambda: True))

    def test_page_pose_la_question_et_nettoie_l_adresse(self):
        html = (ROOT / "gui" / "index.html").read_text(encoding="utf-8")
        app = (ROOT / "gui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="instance-modal"', html)
        self.assertIn('nouvelleInstance(true)', html)
        corps = app[app.index("function verifierInstanceDejaOuverte()"):]
        corps = corps[:corps.index("\nfunction ")]
        self.assertIn("has('deja-ouverte')", corps)
        self.assertIn("history.replaceState", corps)
        self.assertIn("verifierInstanceDejaOuverte();", app)


class MenuCommunTests(unittest.TestCase):
    """Actions données au menu de l'icône, le même dans les quatre
    applications (nico579_commons.tray), appelées directement : ni icône,
    ni vraie relance, ni vrai raccourci sur le Bureau, ni réseau."""

    URL = "http://127.0.0.1:8766/"
    PAGE = "https://github.com/nico579/lidar2map/releases/tag/v1.56.0"

    def setUp(self):
        self.journal = []
        self.verificateur = mock.Mock()
        self.verificateur.disponible.return_value = None
        self.verificateur.page_des_releases = (
            "https://github.com/nico579/lidar2map/releases/latest")
        with mock.patch.object(L2M, "_langue_console", return_value="fr"):
            self.actions = L2M._actions_tray(
                self.URL, ROOT / "gui", lambda: self.journal.append("arrete"),
                self.verificateur)

    def test_menu_commun(self):
        import types
        from nico579_commons import tray as apptray
        faux = types.SimpleNamespace(
            MenuItem=lambda texte, action, default=False, checked=None: texte)
        self.assertEqual(apptray.entrees(self.actions, faux, lambda action: None),
                         ["Ouvrir", "Redémarrer", "Arrêter",
                          "Créer un raccourci sur le Bureau"])
        self.verificateur.disponible.return_value = {"version": "1.56.0",
                                                     "page": self.PAGE}
        self.assertEqual(apptray.entrees(self.actions, faux, lambda action: None)[1],
                         "Mettre à jour vers 1.56.0")

    def test_redemarrer_arrete_puis_relance_avec_les_memes_arguments(self):
        from nico579_commons import relance

        def relancer(commande, **options):
            self.journal.append(("relance", commande, options))
            return "processus"

        with mock.patch.object(relance, "relancer", side_effect=relancer), \
                mock.patch.object(sys, "argv",
                                  ["lidar2map.py", "--serve-gui", "--port", "8766"]):
            self.actions.redemarrer()
        self.assertEqual(self.journal[0], "arrete")
        _, commande, options = self.journal[1]
        self.assertEqual(commande[-3:], ["--serve-gui", "--port", "8766"])
        self.assertEqual(options["nom"], "lidar2map")

    def test_mettre_a_jour_ouvre_la_page_de_la_release(self):
        import webbrowser
        self.assertFalse(self.actions.mettre_a_jour_referme)
        self.assertIsNone(self.actions.version_disponible())
        self.verificateur.disponible.return_value = {"version": "1.56.0",
                                                     "page": self.PAGE}
        self.assertEqual(self.actions.version_disponible(), "1.56.0")
        with mock.patch.object(webbrowser, "open") as ouvrir:
            self.actions.mettre_a_jour()
        ouvrir.assert_called_once_with(self.PAGE)

    def test_raccourci_ouvre_le_navigateur(self):
        from nico579_commons import raccourci
        with mock.patch.object(raccourci, "creer", return_value=0) as creer:
            self.assertEqual(self.actions.creer_raccourci(), 0)
        args, kwargs = creer.call_args
        self.assertEqual(args[0], "lidar2map")
        self.assertIn("--serve-gui", args[1])
        self.assertNotIn("--no-browser", args[1])
        self.assertTrue(kwargs["reduit"])
        self.assertTrue(Path(kwargs["icone"]).is_file())


def _ctrl_c_apres_demarrage():
    """Ctrl+C simulé une fois le serveur démarré : sans icône, main_serve_gui
    attend son arrêt (Ctrl+C, ou fin demandée par une mise à jour installée)
    par tranches d'une heure sur un Event."""
    vrai_wait = L2M.threading.Event.wait

    def attente(evenement, timeout=None):
        if timeout == 3600:
            raise KeyboardInterrupt
        return vrai_wait(evenement, timeout)

    return mock.patch.object(L2M.threading.Event, "wait", attente)


class IconeIndisponibleTests(unittest.TestCase):
    def test_serveur_continue_sans_icone_si_pystray_echoue(self):
        # Linux sans affichage : pystray lève dès l'import. Avant, le serveur
        # déjà démarré s'arrêtait sur cette exception.
        import contextlib
        import io
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        argv = ["lidar2map.py", "--serve-gui", "--port", str(port), "--no-browser"]
        sortie = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(L2M, "_construire_tray_icon",
                               side_effect=RuntimeError("Bad display name")), \
             _ctrl_c_apres_demarrage(), \
             contextlib.redirect_stdout(sortie), \
             self.assertRaises(SystemExit) as fin:
            L2M.main_serve_gui()
        self.assertEqual(fin.exception.code, 0)
        self.assertIn("System tray icon unavailable (RuntimeError: Bad display name)",
                      sortie.getvalue())
        self.assertIn("Ctrl+C to stop.", sortie.getvalue())

    def test_intitule_du_demarrage_automatique_sans_windows(self):
        for fichier in ("index.html", "app.js"):
            texte = (ROOT / "gui" / fichier).read_text(encoding="utf-8")
            self.assertNotIn("Démarrer avec Windows", texte, fichier)
            self.assertNotIn("Start with Windows", texte, fichier)
            self.assertNotIn("--bind au lancement", texte, fichier)


class NouvelleInstanceTests(unittest.TestCase):
    """Bouton « Nouvelle instance » : second serveur détaché, port libre,
    attente de sa réponse (Popen et sonde remplacés : pas de vrai process)."""

    def _processus(self, code=None):
        processus = mock.Mock()
        processus.poll.return_value = code
        processus.returncode = code
        return processus

    def test_port_libre_suivant_commande_et_attente_de_la_reponse(self):
        import socket
        import subprocess
        occupant = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupant.bind(("127.0.0.1", 0))
        occupant.listen(1)
        self.addCleanup(occupant.close)
        depart = occupant.getsockname()[1]
        popen = mock.Mock(return_value=self._processus())
        sondes = []

        def sonde(hote, port):
            sondes.append((hote, port))
            return len(sondes) >= 3

        r = L2M._demarrer_nouvelle_instance(
            bind="127.0.0.1", port_depart=depart, popen=popen,
            instance_existante=sonde, attendre=lambda _s: None)
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["port"], depart)
        self.assertEqual(popen.call_args.args[0][-7:], [
            "--serve-gui", "--new-instance", "--port", str(r["port"]),
            "--bind", "127.0.0.1", "--no-browser"])
        options = popen.call_args.kwargs
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        if sys.platform == "win32":
            self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        else:
            self.assertTrue(options["start_new_session"])
        self.assertEqual(sondes[-1], ("127.0.0.1", r["port"]))

    def test_sous_le_service_systemd_instance_dans_une_unite_a_part(self):
        # Sous le service du démarrage automatique, la seconde instance
        # mourait avec la première : elle part dans une unité à part. Vraie
        # fonction de la bibliothèque, dans un faux environnement systemd
        # (service détecté, systemd-run qui répond).
        import types
        from nico579_commons import relance
        vraie = relance.hors_du_service

        def sous_le_service(commande, **options):
            return vraie(commande, unite="lidar2map.service", plateforme="linux",
                         lancer=lambda c, **k: types.SimpleNamespace(returncode=0),
                         **options)

        popen = mock.Mock(return_value=self._processus())
        with mock.patch.object(relance, "hors_du_service", side_effect=sous_le_service):
            r = L2M._demarrer_nouvelle_instance(
                bind="127.0.0.1", port_depart=0, popen=popen,
                instance_existante=lambda _h, _p: True, attendre=lambda _s: None)
        self.assertTrue(r["ok"], r)
        commande = popen.call_args.args[0]
        self.assertEqual(commande[:len(relance.PORTEE_SYSTEMD)], relance.PORTEE_SYSTEMD)
        self.assertIn("--new-instance", commande)

    def test_instance_arretee_au_demarrage_signalee(self):
        r = L2M._demarrer_nouvelle_instance(
            bind="127.0.0.1", port_depart=0,
            popen=mock.Mock(return_value=self._processus(code=2)),
            instance_existante=lambda _h, _p: False, attendre=lambda _s: None)
        self.assertFalse(r["ok"])
        self.assertIn("code 2", r["error"])

    def test_aucun_port_libre(self):
        popen = mock.Mock()
        with mock.patch.object(L2M.serveweb, "port_libre", return_value=False):
            r = L2M._demarrer_nouvelle_instance(
                bind="127.0.0.1", port_depart=20000, popen=popen)
        self.assertFalse(r["ok"])
        popen.assert_not_called()

    def test_refuse_sans_icone(self):
        popen = mock.Mock()
        r = L2M._demarrer_nouvelle_instance(
            bind="127.0.0.1", port_depart=20000, sans_icone=True, popen=popen)
        self.assertFalse(r["ok"])
        self.assertIn("--new-instance", r["error"])
        popen.assert_not_called()

    def test_hote_d_url_selon_l_adresse_d_ecoute(self):
        # Boucle locale et adresses joker : 127.0.0.1 (servi) ; sinon
        # l'adresse --bind elle-même, entre crochets en IPv6. Avant, la page
        # visait toujours 127.0.0.1, où un --bind <adresse VPN> n'écoute pas.
        for bind in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::", ""):
            self.assertEqual(L2M._hote_url(bind), "127.0.0.1", bind)
        self.assertEqual(L2M._hote_url("100.64.0.7"), "100.64.0.7")
        self.assertEqual(L2M._hote_url("fd7a:115c::1"), "[fd7a:115c::1]")
        self.assertTrue(L2M._bind_boucle_locale("127.0.0.1"))
        self.assertFalse(L2M._bind_boucle_locale("0.0.0.0"))

    def test_bouton_ouvre_l_onglet_pendant_le_clic_puis_vise_le_port(self):
        # L'onglet doit s'ouvrir avant l'appel réseau (geste utilisateur),
        # sinon l'anti-popup du navigateur le bloque après l'attente.
        html = (ROOT / "gui" / "index.html").read_text(encoding="utf-8")
        pont = (ROOT / "gui" / "web_bridge.js").read_text(encoding="utf-8")
        app = (ROOT / "gui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('onclick="nouvelleInstance()"', html)
        self.assertIn("new_instance: () => _post('/api/new-instance')", pont)
        corps = app[app.index("function nouvelleInstance(dansCetOnglet)"):]
        corps = corps[:corps.index("\nfunction ")]
        # Chemin bouton : onglet ouvert AVANT l'appel réseau.
        chemin_bouton = corps[corps.index("const onglet = window.open('', '_blank');"):]
        self.assertIn("api.new_instance()", chemin_bouton)
        self.assertIn("location.hostname + ':' + r.port", chemin_bouton)
        # Chemin question à la relance : cet onglet part vers le nouveau port.
        chemin_relance = corps[corps.index("if (dansCetOnglet)"):
                               corps.index("const onglet = window.open")]
        self.assertIn("location.href = location.protocol", chemin_relance)


if __name__ == "__main__":
    unittest.main()
