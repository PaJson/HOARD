import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.classify import Rules, classify, load_rules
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


def test_rules_come_from_the_config_tables(tmp_path):
    cfg = tmp_path / "folder-agent.toml"
    cfg.write_text('[folders]\nMaps = "extra"\nZzz = "dlc"\n\n[words]\nfix = "ignore"\nsavefile = "extra"\n',
                   encoding="utf-8")
    rules = load_rules(str(cfg))
    assert decide(rules, folder="Zzz")[0] == "dlc"
    assert decide(rules, label="Game.Final.Fix-GRP")[0] == "main"
    assert decide(rules, label="Game.Savefile-GRP")[:2] == ("extra", None)
    # The defaults are still there.
    assert decide(rules, folder="Update")[0] == "update"


def test_a_missing_config_means_the_defaults_and_a_bad_one_is_refused(tmp_path):
    assert load_rules(None) == load_rules(str(tmp_path / "nope.toml")) == Rules()
    cfg = tmp_path / "bad.toml"
    cfg.write_text('[folders]\nMaps = "map"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="kind must be one of"):
        load_rules(str(cfg))


def test_the_server_reads_the_rules_named_in_the_environment(tmp_path, monkeypatch):
    cfg = tmp_path / "folder-agent.toml"
    cfg.write_text('[folders]\nZzz = "update"\n', encoding="utf-8")
    monkeypatch.setenv("HOARD_RULES_CONFIG", str(cfg))
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    try:
        sid, token = create_source(conn, "folder", "Local")
        body = {"generated_at": "2026-12-05T00:00:00Z", "items": [
            {"key": "g", "category": "games", "title": "G", "releases": [
                {"label": "z.exe", "delivery": "files", "folder": "Zzz"}]}]}
        r = client.put(f"/api/v1/sources/{sid}/snapshot", json=body, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert conn.execute("SELECT role, rule FROM releases").fetchone()[:] == ("update", "@Zzz")
    finally:
        conn.close()
