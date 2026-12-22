"""Point d'entrée en ligne : un push doit prendre effet sans redémarrer l'app."""

import subprocess
import sys
from pathlib import Path

import pytest
from synthetic import make_data, with_format, write_processed

pytest.importorskip("streamlit")
ENTRY = Path(__file__).resolve().parents[1] / "streamlit_app.py"

# Dans un processus à part : recharger les modules ne doit pas toucher ceux des autres tests
SCRIPT = """
import sys
from streamlit.testing.v1 import AppTest
at = AppTest.from_file(sys.argv[1], default_timeout=120).run()
assert not at.exception, at.exception
first = sys.modules["ptcgp"]
at.run()
assert sys.modules["ptcgp"] is first  # code inchangé : rien n'est rechargé
first.loaded_code = "version d'avant le push"
at.run()
assert not at.exception, at.exception
assert sys.modules["ptcgp"] is not first and at.title[0].value == "Quel deck jouer en classé ?"
"""


def test_changed_code_is_reloaded_without_a_reboot(tmp_path, monkeypatch):
    monkeypatch.setenv("PTCGP_PROCESSED", str(write_processed(with_format(make_data()), tmp_path / "processed")))
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", SCRIPT, str(ENTRY)], capture_output=True, text=True, encoding="utf-8", timeout=200)
    assert done.returncode == 0, done.stderr[-2000:]
