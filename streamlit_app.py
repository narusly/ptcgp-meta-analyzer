"""Point d'entrée de Streamlit Community Cloud ; l'interface est dans src/ptcgp/app.py.

Streamlit relit ce fichier à chaque visite, mais garde en mémoire les modules déjà importés : après un
push, l'app en ligne continuerait avec l'ancien code jusqu'à un « Reboot app ». On compare donc le code
sur le disque à celui qui est chargé, et on le recharge (caches compris) s'il a changé.

En local, préférer ``python -m ptcgp app``.
"""

import importlib
import sys
from pathlib import Path

import streamlit as st

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

files = sorted((SRC / "ptcgp").glob("*.py"))
code = tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files)
loaded = sys.modules.get("ptcgp")
if loaded is not None and getattr(loaded, "loaded_code", None) != code:
    for name in [m for m in sys.modules if m == "ptcgp" or m.startswith("ptcgp.")]:
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    st.cache_data.clear()
    st.cache_resource.clear()

import ptcgp  # noqa: E402
from ptcgp.app import main  # noqa: E402

ptcgp.loaded_code = code
main()
