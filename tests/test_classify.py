import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.classify import Rule, Rules, classify, load_layouts, release_words
from hoard.main import create_app
from hoard.rule_set import template_rules
from hoard.schemas import ReleaseIn

TEMPLATE = Rules(template_rules())


def decide(rules=None, title="Game", **release):
    return classify(ReleaseIn(label=release.pop("label", "x"), delivery="files", **release), title, rules or TEMPLATE)


def test_an_at_folder_of_the_game_itself_is_its_origin():
    role, tag, origin, by, rule, rule_id = decide(folder="GitHub")
    assert (role, tag, origin, by) == ("main", None, "GitHub", "rule")
    assert rule_id is not None and rule == f"#{rule_id} @GitHub"
    assert TEMPLATE.by_id[rule_id].pattern.startswith("GOG|")
    # A folder no rule knows is the game itself too, so nothing disappears; the rule text says so.
    assert decide(folder="Zzz") == ("main", None, "Zzz", "rule", "no rule @Zzz", None)
    # @ names: case matters.
    assert decide(folder="gog")[4] == "no rule @gog"


def test_role_folders_give_a_role_and_extras_a_tag():
    assert decide(folder="Update")[:3] == ("update", None, None)
    assert decide(folder="DLC")[:3] == ("dlc", None, None)
    assert decide(folder="Patches")[:3] == ("extra", "patch", None)  # an old spelling still reads right
    assert decide(folder="MODs")[:3] == ("extra", "mod", None)
    # Outside the game's own folders the library's origin stays (a GOG library's @Update).
    assert decide(folder="Update", origin="GOG")[:3] == ("update", None, "GOG")


def test_an_xtra_entry_s_name_gives_its_tag():
    assert decide(folder="Xtra", label="Dox")[:4] == ("extra", "doc", None, "rule")
    assert str(decide(folder="Xtra", label="Dox")[4]).endswith(" @Xtra/Dox")
    assert decide(folder="Xtra", label="community  MAPS")[:2] == ("extra", "maps")  # any case, any spaces
    assert decide(folder="Xtras", label="Hacks")[:2] == ("extra", "cheat")  # the old spelling of @Xtra too
    # A name no rule knows is an extra without a tag.
    assert decide(folder="Xtra", label="Silkroad packs.pdf") == (
        "extra", None, None, "rule", "no rule @Xtra/Silkroad packs.pdf", None)


# Real release names from the Scene library -> (role, tag) and whether the deciding rule asks to confirm.
SCENE = {
    "ASTLIBRA.Revision.Update.v1.3.4-TENOKE": ("update", None, False),
    "Another.Eden.Begins.Update.v1.1.3.incl.DLC-RUNE": ("update", None, False),
    "BLACK.AND.WHITE.UPDATE.V1.3.CRACKED-DEViANCE": ("update", None, False),
    "Rise_of_Nations_Update_v1.04_NoCD_Crack-VENGEANCE": ("update", None, False),
    "Little.Goody.Two.Shoes.Update.v1.1.2.Hotfix-TENOKE": ("update", None, False),
    # A NoCD patch is a crack (the order of the list), a patch that is also cracked a patch.
    "Roller_Coaster_Tycoon_2_NoCD_Patch-gimpsRus": ("extra", "crack", False),
    "Game.Patch.9.CRACKED-GRP": ("extra", "patch", False),
    "Svea.Rike.3.v1.0.2.Patch.SWEDISH-TFTDOX": ("extra", "patch", False),
    "BLACK.AND.WHITE.2.KEYGEN-DEViANCE": ("extra", "crack", False),
    "Fable.Anniversary.DLC.Unlocker-CODEX": ("extra", "crack", False),
    "Tales.of.Arise.Beyond.the.Dawn.Expansion-TENOKE": ("dlc", None, False),
    "Tales.of.Zestiria.DLC.Pack-PLAZA": ("dlc", None, False),
    "Peggle.Nights.PLUS.7.TRAINER-BReWErS": ("extra", "trainer", False),
    "Rise_of_Nations_Cheats-FLTDOX": ("extra", "cheat", False),
    "Diablo_II_Covers-FLTDOX": ("extra", "art", False),
    "Diablo_II_Manual-SWEDiSH-RUSDOX": ("extra", "doc", False),
    "Cue.Club.v0.3.2.3.Cracked-PURNO": ("extra", "crack", True),
    "Final_Fantasy_7_Win_XP_FIX-RARNeTDOX": ("extra", "patch", True),
    "Phantasy.Star.Online.Music.Addon-FAS": ("dlc", None, True),
    "Fable.The.Lost.Chapters.Strategy.Guide.PC.XBOX.(iGN.com).Retail.eBook-MAGBUSTERS": ("extra", "doc", True),
    # The game itself, or names that merely hold a tempting word.
    "Heroes.of.Steel.Tactics.RPG.Episodes.1.and.2.Incl.DLC.v2.1.13-TE": ("main", None, False),
    "SEGA.Genesis.Classics.Crack.Down.RIP-Unleashed": ("main", None, False),
    "PAC.MAN.MUSEUM.Plus.Bonus.NFOFIX-TiNYiSO": ("main", None, False),
    "10000000.v1.2.3-ALiAS": ("main", None, False),
    "Geod.Studio.3dSen.PC.v1.0.0.Linux.x64-BTCR": ("main", None, False),
}


@pytest.mark.parametrize("name,expected", SCENE.items())
def test_scene_release_names_are_read_for_words(name, expected):
    role, tag, _origin, _by, _rule, rule_id = decide(label=name)
    confirm = rule_id is not None and TEMPLATE.by_id[rule_id].confirm
    assert (role, tag, confirm) == expected, name


def test_the_rule_text_names_the_word_and_the_title_does_not_count():
    assert decide(label="Game.Update.v1.2-GRP", origin="Scene")[2:5] == (
        "Scene", "rule", f"#{decide(label='Game.Update.v1.2-GRP')[5]} word update")
    assert decide(label="Game.v1.0-GRP")[4] == "no rule"
    assert decide(label="Fix.It.Felix-GRP")[0] == "extra"
    assert decide(label="Fix.It.Felix-GRP", title="Fix-It Felix")[0] == "main"
    assert release_words("Game.Incl.DLC.v1-GRP", "") == ["game", "v1"]


def test_the_agent_s_own_role_wins():
    assert decide(folder="Update", role="extra", tag="trainer") == ("extra", "trainer", None, "agent", None, None)


def test_the_first_enabled_rule_that_matches_decides():
    rules = Rules((Rule(1, "release", "*.dlc.unlocker-*", "extra", "crack"),
                   Rule(2, "release", "unlocker", "dlc", match="word"),
                   Rule(3, "at", "Zzz|Tools", "update"),
                   Rule(4, "at", "Tools", "main"),
                   Rule(5, "xtra", "Silkroad*", "extra", "server"),
                   Rule(6, "release", "trainer", "dlc", "ignored", match="word"),
                   Rule(7, "release", "update", "update", match="word", enabled=False),
                   Rule(8, "at", "Bonus", "extra", entries=True)))
    assert decide(rules, label="SimCity.DLC.Unlocker-RazorDOX")[:2] == ("extra", "crack")
    assert decide(rules, label="Game.Unlocker-GRP") == ("dlc", None, None, "rule", "#2 word unlocker", 2)
    assert decide(rules, folder="Tools")[:3] == ("update", None, None)
    # The extras folder is whatever @ folder a rule marks with entries; no folder name is fixed in the code.
    assert decide(rules, folder="Bonus", label="Silkroad packs.pdf")[:2] == ("extra", "server")
    assert decide(rules, folder="Bonus", label="Zork") == ("extra", None, None, "rule", "no rule @Bonus/Zork", None)
    assert decide(rules, folder="Xtra", label="Silkroad packs.pdf")[:2] == ("main", None)
    # Only an extra carries a tag; a switched-off rule counts for nothing; scopes are apart.
    assert decide(rules, label="Game.Trainer-GRP")[:2] == ("dlc", None)
    assert decide(rules, label="Game.Update-GRP")[0] == "main"
    assert decide(rules, label="Zzz")[0] == "main"
    assert [h.rule.id for h in rules.hits("at", "Tools")] == [3, 4]


def test_an_at_rule_that_makes_the_game_itself_gives_the_origin():
    rules = Rules((Rule(1, "at", "Tools", "main"),))
    assert decide(rules, folder="Tools", origin="P2P")[:3] == ("main", None, "Tools")


def test_layouts_come_from_the_config_and_the_old_tables_are_refused(tmp_path):
    assert load_layouts(None) == load_layouts(str(tmp_path / "nope.toml")) == {}
    cfg = tmp_path / "a.toml"
    cfg.write_text('[folders]\n\n[[library]]\nname = "S"\npath = "/s"\nlayout = "children"\n\n'
                   '[[library]]\nname = "G"\npath = "/g"\n', encoding="utf-8")
    assert load_layouts(str(cfg)) == {"/s": "children", "/g": "at-folders"}
    cfg.write_text('[words]\nfix = "ignore"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Rules page"):
        load_layouts(str(cfg))


def test_a_new_database_starts_from_the_template_and_keeps_the_admin_s_list(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    create_app(path)
    conn = db.connect(path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
        assert count == len(template_rules())
        assert conn.execute("SELECT label FROM tags WHERE tag = 'art'").fetchone()[0] == "Artwork"
        # The admin's changes survive a restart: the template is copied once.
        with conn:
            conn.execute("DELETE FROM rules WHERE scope = 'release'")
            conn.execute("UPDATE rules SET pattern = 'Zzz', role = 'update', entries = 0 WHERE position = 1")
            conn.execute("UPDATE tags SET label = 'Art' WHERE tag = 'art'")
        client = TestClient(create_app(path))
        assert conn.execute("SELECT COUNT(*) FROM rules WHERE scope = 'release'").fetchone()[0] == 0
        assert conn.execute("SELECT label FROM tags WHERE tag = 'art'").fetchone()[0] == "Art"
        sid, token = create_source(conn, "folder", "Local")
        body = {"generated_at": "2026-12-05T00:00:00Z", "items": [
            {"key": "g", "category": "games", "title": "G", "releases": [
                {"label": "z.exe", "delivery": "files", "folder": "Zzz", "origin": "P2P"}]}]}
        r = client.put(f"/api/v1/sources/{sid}/snapshot", json=body, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        row = conn.execute("SELECT role, rule, rule_id, origin, sent_origin FROM releases").fetchone()
        first = conn.execute("SELECT id FROM rules WHERE position = 1").fetchone()[0]
        assert row[:] == ("update", f"#{first} @Zzz", first, "P2P", "P2P")
    finally:
        conn.close()
