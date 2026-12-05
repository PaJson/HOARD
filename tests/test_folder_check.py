import pytest

from agents.folder_agent import __main__ as cli
from agents.folder_agent.check import check_library, run_check, squash
from agents.folder_agent.scanner import Library, ScanError, scan_library
from hoard.classify import Rules
from modules.folder_names import merge_kinds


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


def findings(chk, rule):
    return {f.path: f.message for f in chk.findings if f.rule == rule}


def test_role_named_folders_inside_an_origin_are_reported_with_where_to_move_them(tmp_path):
    sims_tree(tmp_path)
    chk = check_library(Library("Games", str(tmp_path)))

    moved = findings(chk, "role-in-origin")
    base = "The Sims 3/@P2P/"
    assert set(moved) == {base + n for n in ("Crack", "Keygens", "Updates", "DLC", "Dox")}
    assert "@Crack/" in moved[base + "Keygens"] and "@Update/" in moved[base + "Updates"]
    assert "@Dox/" in moved[base + "Dox"] and "@DLC/" in moved[base + "DLC"]
    assert not any(f.hint is False and f.rule == "unknown-folder" for f in chk.findings)


def test_release_style_names_get_a_hint_only(tmp_path):
    sims_tree(tmp_path)
    chk = check_library(Library("Games", str(tmp_path)))

    hints = {f.path: f for f in chk.findings if f.rule == "name-hint"}
    update = hints["The Sims 3/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio"]
    assert update.hint and "@Update/" in update.message
    assert "@Xtra/" in hints["The Sims 3/@P2P/The.Sims.3.Create-a-World.Tool.iNTERNAL-Zio"].message
    assert not any("Sims3-Base-Game" in p for p in hints)


def test_unknown_at_names_get_a_suggestion(tmp_path):
    for rel in ("A/@Updatez/u.exe", "B/@p2p/g.exe", "C/@Docs/d.txt", "D/@Zzz/z.bin", "E/@P2P/g.exe"):
        make(tmp_path, rel)
    chk = check_library(Library("Games", str(tmp_path)))

    unknown = findings(chk, "unknown-folder")
    assert set(unknown) == {"A/@Updatez", "B/@p2p", "C/@Docs", "D/@Zzz"}
    assert "did you mean @Update?" in unknown["A/@Updatez"]
    assert "case-sensitive" in unknown["B/@p2p"]
    assert 'Docs = "doc"' in unknown["C/@Docs"]
    assert "[folders]" in unknown["D/@Zzz"]
    assert sorted(chk.names) == ["Docs", "P2P", "Updatez", "Zzz", "p2p"]


def test_old_and_plural_spellings_work_but_are_reported(tmp_path, decide):
    for rel in ("F/@Patches/p.exe", "F/@MODs/m.zip", "F/@Installers/i.exe", "F/@Requirements/r.exe",
                "F/@Updates/u.exe", "F/@P2P/Game-GRP/g.exe", "G/@Patch/p.exe", "G/@MOD/m.zip"):
        make(tmp_path, rel)
    lib = Library("Games", str(tmp_path))
    chk = check_library(lib)

    naming = findings(chk, "non-standard-name")
    assert set(naming) == {"F/@Patches", "F/@MODs", "F/@Installers", "F/@Requirements", "F/@Updates"}
    assert naming["F/@Patches"] == "rename it to @Patch" and naming["F/@MODs"] == "rename it to @MOD"
    assert findings(chk, "unknown-folder") == {}

    # The old spellings are still read as what they mean, so nothing turns into "the game itself".
    roles = {r["folder"]: decided[:2] for item in scan_library(lib) for r in item["releases"]
             for decided in [decide({**item, "releases": [r]})[r["label"]]]}
    assert roles == {"Patches": ("extra", "patch"), "MODs": ("extra", None), "Installers": ("extra", "installer"),
                     "Requirements": ("extra", "requirement"), "Updates": ("update", None), "P2P": ("main", None),
                     "Patch": ("extra", "patch"), "MOD": ("extra", None)}


def test_new_kinds_installer_and_requirement(tmp_path, decide):
    make(tmp_path, "Game/@Installer/setup.exe")
    make(tmp_path, "Game/@Requirement/vcredist.exe")
    make(tmp_path, "Game/@P2P/Game-GRP/g.exe")
    make(tmp_path, "Other/@P2P/Requirements/r.exe")
    chk = check_library(Library("Games", str(tmp_path)))
    assert chk.findings and {f.rule for f in chk.findings} == {"role-in-origin"}
    assert "@Requirement/" in findings(chk, "role-in-origin")["Other/@P2P/Requirements"]
    game = next(i for i in scan_library(Library("Games", str(tmp_path))) if i["title"] == "Game")
    got = decide(game)
    assert got["setup.exe"][:2] == ("extra", "installer") and got["vcredist.exe"][:2] == ("extra", "requirement")


def test_structure_problems(tmp_path):
    make(tmp_path, "NoAt/setup.exe")
    make(tmp_path, "Mixed/@P2P/g.exe")
    make(tmp_path, "Mixed/Crack/c.exe")
    make(tmp_path, "Mixed/desktop.ini")
    make(tmp_path, "Mixed/Link.url")
    (tmp_path / "EmptyGame").mkdir()
    (tmp_path / "EmptyAt" / "@P2P").mkdir(parents=True)
    make(tmp_path, "stray.zip")
    chk = check_library(Library("Games", str(tmp_path)))

    assert set(findings(chk, "no-at-folder")) == {"NoAt"}
    outside = findings(chk, "outside-at-folder")
    assert set(outside) == {"Mixed/Crack"} and "@Crack/" in outside["Mixed/Crack"]
    assert set(findings(chk, "empty")) == {"EmptyGame", "EmptyAt/@P2P"}
    assert set(findings(chk, "loose-file")) == {"stray.zip"}


def test_bundled_gog_folder_is_not_searched(tmp_path):
    make(tmp_path, "G/@GOG/setup_g_1.0_(1).exe")
    make(tmp_path, "G/@GOG/setup_g_1.0_(1)-1.bin")
    chk = check_library(Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"]))
    assert chk.findings == []


def test_scene_layout_checks_empty_and_loose(tmp_path):
    make(tmp_path, "Game/Game.v1-GRP/a.bin")
    make(tmp_path, "Game/notes.nfo")
    (tmp_path / "Hollow").mkdir()
    chk = check_library(Library("Scene", str(tmp_path), layout="children"))
    assert set(findings(chk, "empty")) == {"Hollow"}
    assert set(findings(chk, "loose-file")) == {"Game/notes.nfo"}


def test_unreadable_library_raises(tmp_path):
    with pytest.raises(ScanError):
        check_library(Library("Gone", str(tmp_path / "missing")))


def test_run_check_prints_names_and_findings_and_reports_the_result(tmp_path, capsys):
    sims_tree(tmp_path)
    assert run_check([Library("Games", str(tmp_path))]) is False
    out = capsys.readouterr().out
    assert "@P2P" in out and "origin" in out and "Folder inside an origin folder" in out
    assert "hints only" not in out and "hint" in out

    clean = tmp_path / "clean"
    make(clean, "Game/@P2P/Game-GRP/g.exe")
    assert run_check([Library("Clean", str(clean))]) is True
    assert "all good" in capsys.readouterr().out
    # A missing library fails the check instead of crashing.
    assert run_check([Library("Gone", str(tmp_path / "missing"))]) is False


def test_hints_alone_do_not_fail_the_check(tmp_path):
    make(tmp_path, "Game/@P2P/Game.Update.v2-GRP/u.exe")
    assert run_check([Library("Games", str(tmp_path))]) is True


def test_crack_and_doc_roles_and_configured_names(tmp_path, decide):
    make(tmp_path, "Game/@P2P/Game-GRP/g.exe")
    make(tmp_path, "Game/@Crack/c.exe")
    make(tmp_path, "Game/@Dox/readme.txt")
    make(tmp_path, "Game/@Zzz/z.bin")
    (game,) = scan_library(Library("Games", str(tmp_path)))
    roles = decide(game)
    assert roles["c.exe"][:2] == ("extra", "crack") and roles["readme.txt"][:2] == ("extra", "doc")
    # A name nobody has classified is the game itself until the config says otherwise.
    assert roles["z.bin"] == ("main", None, "Zzz")

    kinds = merge_kinds({"Zzz": "doc"})
    assert decide(game, Rules(kinds=kinds))["z.bin"] == ("extra", "doc", None)
    assert findings(check_library(Library("Games", str(tmp_path), kinds=kinds)), "unknown-folder") == {}


def test_bad_kind_in_the_config_is_rejected():
    with pytest.raises(ValueError, match="kind must be one of"):
        merge_kinds({"Dox": "documents"})


def test_load_config_applies_the_folders_table(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'server_url = "http://x"\nsource_id = 1\n[folders]\nDox = "doc"\n'
                   f'[[library]]\nname = "G"\npath = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    _, libraries = cli.load_config(str(cfg))
    assert libraries[0].kinds["Dox"] == "doc" and libraries[0].kinds["P2P"] == "origin"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace('"doc"', '"nope"'), encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.load_config(str(cfg))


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
