import pytest

from agents.folder_agent import __main__ as cli
from agents.folder_agent.check import check_library, run_check
from agents.folder_agent.scanner import Library, scan_library
from modules.release_words import guess_kind, merge_words

# Real release names from the Scene library -> (kind, weak).
STRONG_CASES = {
    "ASTLIBRA.Revision.Update.v1.3.4-TENOKE": "update",
    "Another.Eden.Begins.Update.v1.1.3.incl.DLC-RUNE": "update",
    "BLACK.AND.WHITE.UPDATE.V1.3.CRACKED-DEViANCE": "update",
    "Rise_of_Nations_Update_v1.04_NoCD_Crack-VENGEANCE": "update",
    "Gestalt.Steam.and.Cinder.v1.0.6.Update-SKIDROW": "update",
    "Little.Goody.Two.Shoes.Update.v1.1.2.Hotfix-TENOKE": "update",
    "Roller_Coaster_Tycoon_2_NoCD_Patch-gimpsRus": "patch",
    "Svea.Rike.3.v1.0.2.Patch.SWEDISH-TFTDOX": "patch",
    "BLACK.AND.WHITE.2.KEYGEN-DEViANCE": "crack",
    "International.Cue.Club.v1.64.NoCD.CRACK-SKIDROW": "crack",
    "Fable.Anniversary.DLC.Unlocker-CODEX": "crack",
    "Tales.of.Arise.Beyond.the.Dawn.Expansion-TENOKE": "dlc",
    "Tales.of.Zestiria.DLC.Pack-PLAZA": "dlc",
    "Peggle.Nights.PLUS.7.TRAINER-BReWErS": "extra",
    "Rise_of_Nations_Cheats-FLTDOX": "extra",
    "Diablo_II_Covers-FLTDOX": "extra",
    "Diablo_II_Manual-SWEDiSH-RUSDOX": "doc",
}

WEAK_CASES = {
    "Cue.Club.v0.3.2.3.Cracked-PURNO": "crack",
    "Final_Fantasy_7_Win_XP_FIX-RARNeTDOX": "patch",
    "Phantasy.Star.Online.Music.Addon-FAS": "dlc",
    "Fable.The.Lost.Chapters.Strategy.Guide.PC.XBOX.(iGN.com).Retail.eBook-MAGBUSTERS": "doc",
}

# Releases of the game itself, or names that merely contain a tempting word.
GAME_CASES = [
    "Heroes.of.Steel.Tactics.RPG.Episodes.1.and.2.Incl.DLC.v2.1.13-TE",
    "SEGA.Genesis.Classics.Crack.Down.RIP-Unleashed",
    "PAC.MAN.MUSEUM.Plus.Bonus.NFOFIX-TiNYiSO",
    "RollerCoaster.Tycoon.SWEDiSH.READ.NFO-HHT",
    "10000000.v1.2.3-ALiAS",
    "Geod.Studio.3dSen.PC.v1.0.0.Linux.x64-BTCR",
]


@pytest.mark.parametrize("name,kind", STRONG_CASES.items())
def test_clear_words_decide_the_kind(name, kind):
    guess = guess_kind(name)
    assert (guess.kind, guess.weak) == (kind, False), name


@pytest.mark.parametrize("name,kind", WEAK_CASES.items())
def test_ambiguous_words_are_weak(name, kind):
    guess = guess_kind(name)
    assert (guess.kind, guess.weak) == (kind, True), name


@pytest.mark.parametrize("name", GAME_CASES)
def test_game_releases_read_as_nothing_special(name):
    assert guess_kind(name).kind is None, name


def test_a_game_title_does_not_count():
    assert guess_kind("Fix.It.Felix.v1.0-GRP").kind == "patch"
    assert guess_kind("Fix.It.Felix.v1.0-GRP", title="Fix-It Felix").kind is None


def test_dox_group_without_a_known_word_is_flagged():
    guess = guess_kind("Diablo_II_Savefile_Editor-FLTDOX")
    assert guess.kind is None and guess.dox
    assert not guess_kind("Some.Game.v1.0-SKIDROW").dox
    assert not guess_kind("Some.Game.v1.0-DOX").dox


def test_config_words_add_override_and_ignore():
    words = merge_words({"Savefile": "extra", "cracked": "ignore", "Trainer": "doc"})
    assert guess_kind("Diablo_II_Savefile_Editor-FLTDOX", words=words).kind == "extra"
    assert guess_kind("Peggle_Deluxe_v1.0_Cracked-TNT", words=words).kind is None
    assert guess_kind("Peggle.Plus.7.TRAINER-X", words=words).kind == "doc"
    with pytest.raises(ValueError, match="kind must be one of"):
        merge_words({"x": "nonsense"})


def make(root, rel):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def scene_tree(root):
    for rel in ("Game/Game.v1.0-GRP/a.bin", "Game/Game.Update.v1.2-GRP/b.bin",
                "Game/Game.Plus.5.Trainer-GRP/c.bin", "Game/Game.NoCD.Crack-GRP/d.bin",
                "Game/Game.Final.FIX-GRPDOX/e.bin", "Game/Mystery.Pack-ABCDOX/f.bin"):
        make(root, rel)


def test_scene_releases_get_roles_from_their_names(tmp_path, decide):
    scene_tree(tmp_path)
    (item,) = scan_library(Library("Games (Scene)", str(tmp_path), layout="children", origin="Scene"))
    roles = {label: d[:2] for label, d in decide(item).items()}
    assert roles == {"Game.v1.0-GRP": ("main", None), "Game.Update.v1.2-GRP": ("update", None),
                     "Game.Plus.5.Trainer-GRP": ("extra", None), "Game.NoCD.Crack-GRP": ("extra", "crack"),
                     "Game.Final.FIX-GRPDOX": ("extra", "patch"), "Mystery.Pack-ABCDOX": ("main", None)}


def test_scene_check_counts_kinds_and_asks_about_the_unsure_ones(tmp_path, capsys):
    scene_tree(tmp_path)
    lib = Library("Games (Scene)", str(tmp_path), layout="children")
    chk = check_library(lib)
    assert chk.release_kinds == {"main": 2, "update": 1, "extra": 1, "crack": 1, "patch": 1}
    hints = {f.path: f.message for f in chk.findings if f.rule == "name-hint"}
    assert set(hints) == {"Game/Game.Final.FIX-GRPDOX", "Game/Mystery.Pack-ABCDOX"}
    assert 'fix = "ignore"' in hints["Game/Game.Final.FIX-GRPDOX"] and "DOX" in hints["Game/Mystery.Pack-ABCDOX"]

    assert run_check([lib]) is True  # hints alone are not problems
    out = capsys.readouterr().out
    assert "Release names read as:" in out and "update" in out and "(the game itself)" in out


def test_origin_entries_use_the_same_words(tmp_path):
    make(tmp_path, "Sims/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio/u.exe")
    make(tmp_path, "Sims/@P2P/The.Sims.3.Create-a-World.Tool.iNTERNAL-Zio/t.exe")
    make(tmp_path, "Sims/@P2P/The.Sims.3.Store.Items.iNTERNAL-Zio/s.exe")
    chk = check_library(Library("Games", str(tmp_path)))
    hints = {f.path.rsplit("/", 1)[1]: f.message for f in chk.findings if f.rule == "name-hint"}
    assert "@Update/" in hints["The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio"]
    assert "@Xtra/" in hints["The.Sims.3.Create-a-World.Tool.iNTERNAL-Zio"]
    assert "The.Sims.3.Store.Items.iNTERNAL-Zio" not in hints


def test_load_config_applies_the_words_table(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'server_url = "http://x"\nsource_id = 1\n[words]\nSavefile = "extra"\n'
                   f'[[library]]\nname = "G"\npath = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    _, libraries = cli.load_config(str(cfg))
    assert libraries[0].words == {"savefile": "extra"}
    cfg.write_text(cfg.read_text(encoding="utf-8").replace('"extra"', '"nope"'), encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.load_config(str(cfg))
