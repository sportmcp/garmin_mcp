import ast
import glob
import re

from mcp_fitness.i18n import parse_accept_language, pick_language
from mcp_fitness.locales_fr import FR

PKG = "src/mcp_fitness"
PATTERN = re.compile(r"""\b_\(\s*((?:(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*)+)\)""")
LITERAL = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""")


def test_accept_language_parsing():
    assert parse_accept_language("fr-CH, fr;q=0.9, en;q=0.8") == "fr"
    assert parse_accept_language("en-US,en;q=0.9,fr;q=0.8") == "en"
    assert parse_accept_language("de-DE,de;q=0.9") == "en"
    assert parse_accept_language("") == "en"
    assert parse_accept_language("de;q=0.9, fr;q=0.8") == "en"


def test_cookie_wins_over_header():
    assert pick_language("en", "fr") == "en"
    assert pick_language("fr", "en") == "fr"
    assert pick_language("xx", "fr") == "fr"


def test_every_msgid_has_french_translation():
    ids = set()
    for f in glob.glob(f"{PKG}/templates/*.html") + glob.glob(f"{PKG}/*.py"):
        if f.endswith(("locales_fr.py", "i18n.py")):
            continue
        for m in PATTERN.finditer(open(f, encoding="utf-8").read()):
            ids.add("".join(ast.literal_eval(x) for x in LITERAL.findall(m.group(1))))
    assert not [i for i in ids if i not in FR]


def test_default_is_english(client):
    r = client.get("/setup", headers={"accept-language": "de"})
    assert "Create the administrator" in r.text and 'lang="en"' in r.text


def test_browser_french_and_switch(client):
    r = client.get("/setup", headers={"accept-language": "fr-FR,fr;q=0.9"})
    assert "Créer l&#39;administrateur" in r.text and 'lang="fr"' in r.text
    r = client.get("/lang/en?next=/setup", headers={"accept-language": "fr"}, follow_redirects=False)
    assert r.status_code in (302, 303) and "mf_lang=en" in r.headers["set-cookie"]
