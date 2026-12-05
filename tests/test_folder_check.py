import pytest

from agents.folder_agent import __main__ as cli
from agents.folder_agent.scanner import Library, scan_library
from hoard.classify import Rule, Rules
from hoard.folder_check import folder_for, judge_entry, kind_of, squash
from hoard.rule_set import template_rules


def make(root, rel, size=10):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def sims_tree(root):
    """A game laid out like The Sims 3 on the real share: role folders inside @P2P."""
    for rel in ("The Sims 3/@P2P/The.Sims.3.Create-a-World.Tool.iNTERNAL-Zio/a.exe",
                "The Sims 3/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio/u.exe",
                "The Sims 3/@P2P/The.Sims.3.Store.Items.iNTERNAL-Zio/s.exe",
                "The Sims 3/@P2P/Crack/c.exe", "The Sims 3/@P2P/Keygens/k.exe",
                "The Sims 3/@P2P/Updates/u.exe", "The Sims 3/@P2P/DLC/d.exe",
                "The Sims 3/@P2P/Dox/readme.txt", "The Sims 3/@P2P/Sims3-Base-Game/g.exe",
                "The Sims 3/@Update/patch.exe"):
        make(root, rel)


def messages(found, rule):
    return {path: f.message for path, f in found.get(rule, {}).items()}


def test_role_named_folders_inside_an_origin_are_reported_with_where_to_move_them(tmp_path, folder_check):
    sims_tree(tmp_path / "lib")
    found = folder_check(Library("Games", str(tmp_path / "lib")))

    moved = messages(found, "role-in-origin")
    base = "The Sims 3/@P2P/"
    assert set(moved) == {base + n for n in ("Crack", "Keygens", "Updates", "DLC", "Dox")}
    assert "@Xtra/Crack/" in moved[base + "Keygens"] and "@Update/" in moved[base + "Updates"]
    assert "@Xtra/Dox/" in moved[base + "Dox"] and "@DLC/" in moved[base + "DLC"]
    assert "unknown-folder" not in found

    hints = found["name-hint"]
    update = hints["The Sims 3/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio"]
    assert update.hint and "@Update/" in update.message
    assert "@Xtra/Tools/" in hints["The Sims 3/@P2P/The.Sims.3.Create-a-World.Tool.iNTERNAL-Zio"].message
    assert not any("Sims3-Base-Game" in p or "Store.Items" in p for p in hints)


def test_unknown_at_names_get_a_suggestion(tmp_path, folder_check):
    for rel in ("A/@Updatez/u.exe", "B/@p2p/g.exe", "C/@Docs/d.txt", "D/@Zzz/z.bin", "E/@P2P/g.exe"):
        make(tmp_path / "lib", rel)
    unknown = messages(folder_check(Library("Games", str(tmp_path / "lib"))), "unknown-folder")

    assert set(unknown) == {"A/@Updatez", "B/@p2p", "C/@Docs", "D/@Zzz"}
    assert "did you mean @Update?" in unknown["A/@Updatez"]
    assert "case-sensitive" in unknown["B/@p2p"]
    assert "rename it to @Xtra/Dox" in unknown["C/@Docs"]
    assert "add a rule for @Zzz on the Rules page" in unknown["D/@Zzz"]


def test_old_spellings_and_extras_at_the_top_work_but_a_rule_advises_a_move(tmp_path, folder_check, decide):
    lib = Library("Games", str(tmp_path / "lib"))
    for rel in ("F/@Patches/p.exe", "F/@MODs/m.zip", "F/@Installers/i.exe", "F/@Requirements/r.exe",
                "F/@Updates/u.exe", "F/@P2P/Game-GRP/g.exe", "G/@Patch/p.exe", "G/@MOD/m.zip", "G/@Xtras/Dox/d.txt"):
        make(tmp_path / "lib", rel)
    advice = messages(folder_check(lib), "advice")

    assert advice == {"F/@Updates": "rename it to @Update", "F/@Patches": "move it to @Xtra/Patches",
                      "F/@MODs": "move it to @Xtra/MODs", "F/@Installers": "move it to @Xtra/Installers",
                      "F/@Requirements": "move it to @Xtra/Requirements", "G/@Patch": "move it to @Xtra/Patch",
                      "G/@MOD": "move it to @Xtra/MOD", "G/@Xtras": "rename it to @Xtra"}
    # The old spellings are still read as what they mean, so nothing turns into "the game itself".
    roles = {r["folder"]: decided[:2] for item in scan_library(lib) for r in item["releases"]
             for decided in [decide({**item, "releases": [r]})[r["label"]]]}
    assert roles == {"Patches": ("extra", "patch"), "MODs": ("extra", "mod"), "Installers": ("extra", "installer"),
                     "Requirements": ("extra", "requirement"), "Updates": ("update", None), "P2P": ("main", None),
                     "Patch": ("extra", "patch"), "MOD": ("extra", "mod"), "Xtras": ("extra", "doc")}


def test_structure_problems_and_the_agent_s_notes(tmp_path, folder_check):
    root = tmp_path / "lib"
    make(root, "NoAt/setup.exe")
    make(root, "NoAt2/Setup/setup.exe")
    make(root, "Mixed/@P2P/g.exe")
    make(root, "Mixed/Crack/c.exe")
    make(root, "Mixed/desktop.ini")
    make(root, "Mixed/Link.url")
    (root / "EmptyGame").mkdir()
    (root / "EmptyAt" / "@P2P").mkdir(parents=True)
    make(root, "stray.zip")
    found = folder_check(Library("Games", str(root)))

    assert set(found["no-at-folder"]) == {"NoAt2"}
    outside = messages(found, "outside-at-folder")
    assert set(outside) == {"Mixed/Crack"} and "@Xtra/Crack/" in outside["Mixed/Crack"]
    assert set(found["empty"]) == {"EmptyGame", "EmptyAt/@P2P"}
    assert set(found["loose-file"]) == {"stray.zip", "NoAt/setup.exe"}


def test_xtra_names_no_rule_knows_are_hinted(tmp_path, folder_check):
    root = tmp_path / "lib"
    for rel in ("A/@P2P/g.exe", "A/@Xtra/Dox/m.pdf", "A/@Xtra/Maps/m.png", "B/@P2P/g.exe", "B/@Xtra/Karma/k.exe",
                "B/@Xtra/Server packs.pdf", "B/@Xtra/Wiki.url"):
        make(root, rel)
    unknown = folder_check(Library("Games", str(root)))["unknown-xtra"]
    assert set(unknown) == {"B/@Xtra/Karma", "B/@Xtra/Server packs.pdf"}
    assert all(f.hint for f in unknown.values())


def test_scene_games_may_hold_xtra_and_unsure_names_are_hints(tmp_path, folder_check):
    root = tmp_path / "scene"
    for rel in ("Game/Game-CODEX/g.bin", "Game/Game.Update.v2-CODEX/u.bin", "Game/Game.Final.FIX-GRPDOX/f.bin",
                "Game/Mystery.Pack-ABCDOX/m.bin", "Game/@Xtra/Trainer/t.exe", "Other/@Patches/p.exe",
                "Odd/@Zzz/z.bin", "Game/notes.nfo"):
        make(root, rel)
    (root / "Hollow").mkdir()
    found = folder_check(Library("Scene", str(root), layout="children"))

    assert set(found) == {"advice", "unknown-folder", "name-hint", "empty", "loose-file"}
    assert set(found["advice"]) == {"Other/@Patches"} and set(found["unknown-folder"]) == {"Odd/@Zzz"}
    hints = messages(found, "name-hint")
    assert set(hints) == {"Game/Game.Final.FIX-GRPDOX", "Game/Mystery.Pack-ABCDOX"}
    assert "the word 'fix'" in hints["Game/Game.Final.FIX-GRPDOX"] and "DOX" in hints["Game/Mystery.Pack-ABCDOX"]
    assert set(found["empty"]) == {"Hollow"} and set(found["loose-file"]) == {"Game/notes.nfo"}


def test_a_bundled_gog_folder_is_not_searched_and_spellings_are_compared(tmp_path, folder_check):
    make(tmp_path / "gog", "Gee/@GOG/setup_g_1.0_(1).exe")
    make(tmp_path / "gog", "Gee/@GOG/setup_g_1.0_(1)-1.bin")
    make(tmp_path / "p2p", "GEE/@P2P/g.exe")
    found = folder_check(Library("Games (GOG)", str(tmp_path / "gog"), origin="GOG", bundle=["GOG"]),
                         Library("Games", str(tmp_path / "p2p")))
    assert set(found) == {"spelling"}
    assert "'GEE' in Games; 'Gee' in Games (GOG)" in next(iter(found["spelling"].values())).message


def test_where_a_misplaced_folder_belongs_comes_from_the_rules():
    rules = Rules(template_rules())
    assert kind_of("Key-Gens", rules) == ("extra", "crack") and kind_of("updates", rules) == ("update", None)
    assert kind_of("Xtras", rules) == ("extra", None) and kind_of("P2P", rules) is None
    assert kind_of("Zork", rules) is None
    # Spelled as the first alternative of the rule that gives the tag or role.
    assert folder_for("extra", "patch", rules) == "Xtra/Patches" and folder_for("extra", "ost", rules) == "Xtra/OST"
    assert folder_for("update", None, rules) == "Update" and folder_for("dlc", None, rules) == "DLC"
    assert folder_for("extra", None, rules) == "Xtra" and folder_for("extra", "odd", rules) == "Xtra/Odd"
    # A rule of the admin's own counts too, before the template's.
    own = Rules((Rule(999, "xtra", "Walkthroughs|walkthrough", "extra", "doc"), *template_rules()))
    found = judge_entry("G/@P2P/walkthrough", "walkthrough", "P2P", "G", own)
    assert found is not None and found.rule == "role-in-origin" and "@Xtra/Walkthroughs/ next to @P2P" in found.message
    assert folder_for("extra", "doc", rules) == "Xtra/Dox"


def test_squash():
    assert squash("Key-Gens") == "keygens" and squash("How To") == "howto"


TWO_DISKS = """
[[library]]
name = "Games (GOG)"
path = "/srv/Storage1/Games (GOG)"
[[library]]
name = "Games (GOG)"
path = "/srv/Storage2/Games (GOG)"
"""


def test_load_config_allows_a_library_in_two_places_but_not_a_path_twice(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text(TWO_DISKS)
    _, libraries = cli.load_config(str(cfg))
    assert [lib.name for lib in libraries] == ["Games (GOG)", "Games (GOG)"]
    cfg.write_text(TWO_DISKS.replace("Storage2", "Storage1"))
    with pytest.raises(SystemExit, match="appears more than once"):
        cli.load_config(str(cfg))
