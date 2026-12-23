import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aide import connexion

from marastat.cli import (
    afficher_progression,
    exporter_csv,
    main,
    message_fin,
    nettoyer,
    neutraliser_formule,
    publier,
)
from marastat.etl import SCHEMA

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "outils"))

LIVRABLES = ("rapport.html", "ventes.csv", "ventes.sqlite")


def test_barre_de_progression_affiche_compteur_et_pourcentage(capsys) -> None:
    afficher_progression(5, 10)
    afficher_progression(10, 10)
    sortie = capsys.readouterr().out
    assert "50 %" in sortie
    assert "100 %" in sortie
    assert "(10/10 PDF)" in sortie


def test_notification_resume_le_traitement() -> None:
    contexte = SimpleNamespace(factures_integrees=197, lignes=3076)
    message = message_fin(contexte)
    assert "197 factures intégrées" in message
    assert "3076 lignes analysées" in message
    assert "Cliquez sur OK" in message


def test_notification_sans_ouverture_indique_le_dossier() -> None:
    contexte = SimpleNamespace(factures_integrees=1, lignes=2)
    assert "dossier Rapport" in message_fin(contexte, ouverture_prevue=False)


def test_libelle_commencant_par_un_signe_n_est_pas_execute_par_le_tableur() -> None:
    # Le libellé vient d'un PDF tiers : il ne doit jamais devenir une formule.
    assert neutraliser_formule("=1+1") == "'=1+1"
    assert neutraliser_formule("+SUM(A1)") == "'+SUM(A1)"
    assert neutraliser_formule("@import") == "'@import"
    assert neutraliser_formule("-Carotte botte") == "'-Carotte botte"


def test_neutralisation_ne_touche_ni_les_nombres_ni_le_texte_ordinaire() -> None:
    assert neutraliser_formule(-12.5) == -12.5
    assert neutraliser_formule(2024) == 2024
    assert neutraliser_formule(None) is None
    assert neutraliser_formule("Tomate grappe") == "Tomate grappe"


def test_export_csv_neutralise_les_formules(tmp_path) -> None:
    base = tmp_path / "ventes.sqlite"
    with connexion(base) as cx:
        cx.executescript(SCHEMA)
        cx.execute(
            "INSERT INTO factures VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("F-1", "f.pdf", "2026-01-31", 2026, 1, "1", "Client", 10, 10, 1),
        )
        cx.execute(
            "INSERT INTO lignes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "F-1", "2026-01-31", 2026, 1, "1", "Client", "",
             "=cmd|'/c calc'!A1", "Tomate", "Tomate", "regle", "kg",
             "facture", 1, 10, 10, None),
        )
    destination = tmp_path / "ventes.csv"
    exporter_csv(base, destination)
    contenu = destination.read_text(encoding="utf-8-sig")
    assert "'=cmd" in contenu
    assert ";=cmd" not in contenu


def test_publication_ne_remplace_rien_tant_que_tout_n_est_pas_produit(
    tmp_path,
) -> None:
    ancien_rapport = tmp_path / "rapport.html"
    ancienne_base = tmp_path / "ventes.sqlite"
    ancien_rapport.write_text("ancien", encoding="utf-8")
    ancienne_base.write_text("ancienne", encoding="utf-8")

    nouveau_rapport = tmp_path / ".rapport.html.tmp"
    nouvelle_base = tmp_path / ".ventes.sqlite.tmp"
    nouveau_rapport.write_text("nouveau", encoding="utf-8")
    nouvelle_base.write_text("nouvelle", encoding="utf-8")

    # Tant que publier() n'a pas ete appele, les anciens fichiers sont intacts.
    assert ancien_rapport.read_text(encoding="utf-8") == "ancien"
    assert ancienne_base.read_text(encoding="utf-8") == "ancienne"

    publier([(nouveau_rapport, ancien_rapport), (nouvelle_base, ancienne_base)])

    assert ancien_rapport.read_text(encoding="utf-8") == "nouveau"
    assert ancienne_base.read_text(encoding="utf-8") == "nouvelle"
    assert not nouveau_rapport.exists() and not nouvelle_base.exists()


def test_nettoyer_supprime_les_temporaires_sans_echouer_sur_un_absent(
    tmp_path,
) -> None:
    present = tmp_path / ".ventes.sqlite.tmp"
    present.write_text("x", encoding="utf-8")
    nettoyer([present, tmp_path / ".jamais-cree.tmp"])
    assert not present.exists()


def _suivre_les_connexions(monkeypatch) -> list:
    """Retient toutes les connexions sqlite ouvertes pendant le test."""
    ouvertes = []
    vrai_connect = sqlite3.connect

    def connect_suivi(*args, **kwargs):
        cx = vrai_connect(*args, **kwargs)
        ouvertes.append(cx)
        return cx

    monkeypatch.setattr(sqlite3, "connect", connect_suivi)
    return ouvertes


def _est_fermee(cx) -> bool:
    try:
        cx.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def _base_minimale(chemin) -> None:
    with connexion(chemin) as cx:
        cx.executescript(SCHEMA)
        cx.execute(
            "INSERT INTO factures VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("F-1", "f.pdf", "2026-01-31", 2026, 1, "1", "Client", 10, 10, 1),
        )
        cx.execute(
            "INSERT INTO lignes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "F-1", "2026-01-31", 2026, 1, "1", "Client", "", "Tomate",
             "Tomate", "Tomate", "regle", "kg", "facture", 1, 10, 10, None),
        )


def test_l_export_ne_laisse_aucune_connexion_ouverte(tmp_path, monkeypatch) -> None:
    """Un sqlite3.Connection utilisé comme gestionnaire de contexte valide la
    transaction mais ne ferme pas la connexion. Le fichier restait donc ouvert,
    et Windows refuse de renommer un fichier ouvert : la publication de la base
    échouait là-bas alors que tout passait sous Linux.
    """
    base = tmp_path / "ventes.sqlite"
    _base_minimale(base)
    ouvertes = _suivre_les_connexions(monkeypatch)

    exporter_csv(base, tmp_path / "ventes.csv", publier=False)

    assert ouvertes, "le suivi n'a capté aucune connexion : test inopérant"
    assert all(_est_fermee(cx) for cx in ouvertes)


def test_la_base_temporaire_est_renommable_apres_export(tmp_path) -> None:
    """Le scénario exact de la publication : lire la base temporaire, puis la
    mettre en place. Sous Windows, cela échoue si une connexion traîne.
    """
    base_temporaire = tmp_path / ".ventes.sqlite.tmp"
    _base_minimale(base_temporaire)
    export_temporaire = exporter_csv(
        base_temporaire, tmp_path / "ventes.csv", publier=False
    )
    publier([
        (export_temporaire, tmp_path / "ventes.csv"),
        (base_temporaire, tmp_path / "ventes.sqlite"),
    ])
    assert (tmp_path / "ventes.sqlite").is_file()
    assert not base_temporaire.exists()


def _campagne_precedente(sortie) -> dict[str, str]:
    """Trois livrables deja publies, reconnaissables a leur contenu."""
    sortie.mkdir(parents=True, exist_ok=True)
    contenus = {nom: f"ancien {nom}" for nom in LIVRABLES}
    for nom, contenu in contenus.items():
        (sortie / nom).write_text(contenu, encoding="utf-8")
    return contenus


def _contenus(sortie) -> dict[str, str]:
    return {nom: (sortie / nom).read_text(encoding="utf-8") for nom in LIVRABLES}


def _lancer(factures, sortie) -> int:
    return main([
        "--factures", str(factures), "--sortie", str(sortie),
        "--sans-ouverture", "--sans-notification",
    ])


def _verrouiller(monkeypatch, nom: str) -> None:
    """Imite Windows : un fichier ouvert dans Excel refuse d'etre renomme."""
    vrai_replace = Path.replace

    def replace(self, cible):
        if nom in (self.name, Path(cible).name):
            raise PermissionError(13, "Accès refusé", str(self), None, str(cible))
        return vrai_replace(self, cible)

    monkeypatch.setattr(Path, "replace", replace)


def test_un_dossier_sans_facture_ne_remplace_pas_le_rapport_precedent(
    tmp_path, capsys
) -> None:
    factures = tmp_path / "Factures"
    factures.mkdir()
    sortie = tmp_path / "Rapport"
    avant = _campagne_precedente(sortie)

    assert _lancer(factures, sortie) == 1

    assert _contenus(sortie) == avant
    assert not list(sortie.glob(".*"))
    assert "Aucune facture" in capsys.readouterr().out


@pytest.mark.parametrize("verrouille", ["rapport.html", "ventes.csv", "ventes.sqlite"])
def test_un_livrable_verrouille_laisse_les_trois_anciens_en_place(
    tmp_path, monkeypatch, verrouille
) -> None:
    avant = _campagne_precedente(tmp_path)
    couples = []
    for nom in LIVRABLES:
        temporaire = tmp_path / f".{nom}.tmp"
        temporaire.write_text("nouveau", encoding="utf-8")
        couples.append((temporaire, tmp_path / nom))
    _verrouiller(monkeypatch, verrouille)

    with pytest.raises(PermissionError):
        publier(couples)

    assert _contenus(tmp_path) == avant


def test_une_premiere_publication_interrompue_ne_laisse_rien_a_moitie(
    tmp_path, monkeypatch
) -> None:
    couples = []
    for nom in LIVRABLES:
        temporaire = tmp_path / f".{nom}.tmp"
        temporaire.write_text("nouveau", encoding="utf-8")
        couples.append((temporaire, tmp_path / nom))
    _verrouiller(monkeypatch, LIVRABLES[-1])

    with pytest.raises(PermissionError):
        publier(couples)

    assert not [nom for nom in LIVRABLES if (tmp_path / nom).exists()]


@pytest.mark.parametrize("verrouille", ["ventes.csv", "arbitrage.csv"])
def test_un_fichier_ouvert_dans_excel_est_nomme_sans_trace_python(
    tmp_path, monkeypatch, capsys, verrouille
) -> None:
    from generer_demo import main as generer

    factures = tmp_path / "Factures"
    generer(["--sortie", str(factures)])
    for pdf in sorted(factures.rglob("*.pdf"))[3:]:
        pdf.unlink()
    sortie = tmp_path / "Rapport"
    avant = _campagne_precedente(sortie)
    _verrouiller(monkeypatch, verrouille)

    assert _lancer(factures, sortie) == 1

    sortie_console = capsys.readouterr().out
    assert f"Fermez {verrouille}" in sortie_console
    assert _contenus(sortie) == avant
    assert not list(sortie.glob(".*"))


def test_un_ancien_fichier_non_restaure_n_empeche_pas_les_autres_et_est_signale(
    tmp_path, monkeypatch, capsys
) -> None:
    """Un antivirus ou un autre programme peut saisir le nom entre deux gestes."""
    from generer_demo import main as generer

    factures = tmp_path / "Factures"
    generer(["--sortie", str(factures)])
    for pdf in sorted(factures.rglob("*.pdf"))[3:]:
        pdf.unlink()
    sortie = tmp_path / "Rapport"
    avant = _campagne_precedente(sortie)
    vrai_replace = Path.replace

    def replace(self, cible):
        if Path(cible).name == "ventes.csv":
            raise PermissionError(13, "Accès refusé", str(self), None, str(cible))
        return vrai_replace(self, cible)

    monkeypatch.setattr(Path, "replace", replace)

    assert _lancer(factures, sortie) == 1

    for nom in ("rapport.html", "ventes.sqlite"):
        assert (sortie / nom).read_text(encoding="utf-8") == avant[nom]
    ancien = sortie / ".ventes.csv.ancien"
    assert ancien.read_text(encoding="utf-8") == avant["ventes.csv"]
    console = capsys.readouterr().out
    assert ancien.name in console
    assert "n'a pas ete modifie" not in console
