from agents.folder_agent.scanner import Library, scan_library

# Scene release names are tested against the template in test_classify.py; here they come from a scanned tree.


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
                     "Game.Plus.5.Trainer-GRP": ("extra", "trainer"), "Game.NoCD.Crack-GRP": ("extra", "crack"),
                     "Game.Final.FIX-GRPDOX": ("extra", "patch"), "Mystery.Pack-ABCDOX": ("main", None)}


def test_origin_entries_are_read_with_the_same_words(tmp_path, folder_check):
    make(tmp_path, "Sims/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio/u.exe")
    make(tmp_path, "Sims/@P2P/The.Sims.3.Store.Items.iNTERNAL-Zio/s.exe")
    hints = folder_check(Library("Games", str(tmp_path)))["name-hint"]
    assert "@Update/" in hints["Sims/@P2P/The.Sims.3.Update.1.67.2.0240xx.iNTERNAL-Zio"].message
    assert "Sims/@P2P/The.Sims.3.Store.Items.iNTERNAL-Zio" not in hints
