"""Point d'entree de l'executable Windows.

PyInstaller lance un fichier isole, sans paquet parent : ``marastat/__main__.py``
et son import relatif n'y fonctionneraient pas.
"""

from marastat.cli import main

raise SystemExit(main())
