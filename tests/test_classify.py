import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.classify import OwnRule, Rules, classify, load_layouts
from hoard.main import create_app
from hoard.schemas import ReleaseIn


def decide(rules=None, title="Game", **release):
    return classify(ReleaseIn(label=release.pop("label", "x"), delivery="files", **release), title, rules or Rules())


def test_an_at_folder_of_the_game_itself_is_its_origin():
    assert decide(folder="GitHub") == ("main", None, "GitHub", "rule", "@GitHub")
    # A folder nobody classified is the game itself too, so nothing disappears; the rule says so.
    assert decide(folder="Zzz") == ("main", None, "Zzz", "rule", "@Zzz (unknown)")


def test_role_folders_give_a_role_and_extras_a_tag():
    assert decide(folder="Update")[:3] == ("update", None, None)
    assert decide(folder="DLC")[:3] == ("dlc", None, None)
    assert decide(folder="Patches")[:3] == ("extra", "patch", None)  # an old spelling still reads right
    assert decide(folder="MODs")[:3] == ("extra", "mod", None)  # an extra's own @ name gives its tag
    # Outside the game's own folders the library's origin stays (a GOG library's @Update).
    assert decide(folder="Update", origin="GOG")[:3] == ("update", None, "GOG")


def test_an_xtra_entry_s_name_gives_its_tag():
    assert decide(folder="Xtra", label="Dox") == ("extra", "doc", None, "rule", "@Xtra/Dox")
    assert decide(folder="Xtra", label="community  MAPS")[:2] == ("extra", "maps")  # any case, any spaces
    assert decide(folder="Xtras", label="Hacks")[:2] == ("extra", "cheat")  # the old spelling of @Xtra too
    # A name that says nothing is an extra without a tag; the rule says so, for the admin and the check.
    assert decide(folder="Xtra", label="Silkroad packs.pdf") == (
        "extra", None, None, "rule", "@Xtra/Silkroad packs.pdf (unknown)")


def test_release_names_are_read_for_words():
    assert decide(label="Game.Update.v1.2-GRP", origin="Scene") == ("update", None, "Scene", "rule", "word update")
    assert decide(label="Game.Final.Fix-GRP")[1:] == ("patch", None, "rule", "word fix (weak)")
    assert decide(label="Game.v1.0-GRP")[:2] == ("main", None)
    assert decide(label="Game.v1.0-GRP")[4] == "no word"
    # The game's own title words do not count.
    assert decide(label="Fix.It.Felix-GRP", title="Fix-It Felix")[0] == "main"


def test_the_agent_s_own_role_wins():
    assert decide(folder="Update", role="extra", tag="trainer") == ("extra", "trainer", None, "agent", None)


def test_own_rules_come_first_in_their_order():
    rules = Rules(own=(OwnRule(1, "release", "*.dlc.unlocker-*", "extra", "crack"),
                       OwnRule(2, "release", "*Unlocker*", "dlc", None),
                       OwnRule(3, "at", "Zzz", "update", None),
                       OwnRule(4, "at", "Tools", "main", None),
                       OwnRule(5, "xtra", "Silkroad*", "extra", "server"),
                       OwnRule(6, "release", "*Trainer*", "dlc", "ignored")))
    assert decide(rules, label="SimCity.DLC.Unlocker-RazorDOX")[:2] == ("extra", "crack")
    assert decide(rules, label="Game.Unlocker-GRP") == ("dlc", None, None, "rule", "yours #2: *Unlocker*")
    assert decide(rules, folder="Zzz")[:3] == ("update", None, None)
    # An @ name that becomes the game itself names its origin, as a built-in one does.
    assert decide(rules, folder="Tools", origin="P2P")[:3] == ("main", None, "Tools")
    assert decide(rules, folder="Xtra", label="Silkroad packs.pdf")[:2] == ("extra", "server")
    # Only an extra carries a tag; a rule's scope is kept apart (an @ name rule never reads release names).
    assert decide(rules, label="Game.Trainer-GRP")[:2] == ("dlc", None)
    assert decide(rules, label="Zzz")[0] == "main"
    # Everything else still follows the built-in rules.
    assert decide(rules, folder="Update")[0] == "update"


def test_built_in_rules_can_be_switched_off():
    rules = Rules(off=frozenset({"at:Patches", "xtra:hacks", "word:fix"}))
    assert decide(rules, folder="Patches") == ("main", None, "Patches", "rule", "@Patches (unknown)")
    assert decide(rules, folder="Xtra", label="Hacks")[:2] == ("extra", None)
    assert decide(rules, label="Game.Final.Fix-GRP")[0] == "main"
    assert decide(rules, folder="Patch")[:2] == ("extra", "patch")


def test_layouts_come_from_the_config_and_the_old_tables_are_refused(tmp_path):
    assert load_layouts(None) == load_layouts(str(tmp_path / "nope.toml")) == {}
    cfg = tmp_path / "a.toml"
    cfg.write_text('[folders]\n\n[[library]]\nname = "S"\npath = "/s"\nlayout = "children"\n\n'
                   '[[library]]\nname = "G"\npath = "/g"\n', encoding="utf-8")
    assert load_layouts(str(cfg)) == {"/s": "children", "/g": "at-folders"}
    cfg.write_text('[words]\nfix = "ignore"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Rules page"):
        load_layouts(str(cfg))


def test_the_server_starts_with_the_rules_in_its_database(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    try:
        with conn:
            conn.execute("INSERT INTO rules (position, scope, pattern, role, tag, created_at)"
                         " VALUES (1, 'at', 'Zzz', 'update', NULL, 'x')")
        client = TestClient(create_app(path))
        sid, token = create_source(conn, "folder", "Local")
        body = {"generated_at": "2026-12-05T00:00:00Z", "items": [
            {"key": "g", "category": "games", "title": "G", "releases": [
                {"label": "z.exe", "delivery": "files", "folder": "Zzz", "origin": "P2P"}]}]}
        r = client.put(f"/api/v1/sources/{sid}/snapshot", json=body, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        row = conn.execute("SELECT role, rule, origin, sent_origin FROM releases").fetchone()
        assert row[:] == ("update", "yours #1: Zzz", "P2P", "P2P")
    finally:
        conn.close()
