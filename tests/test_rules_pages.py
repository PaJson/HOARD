import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.classify import Rules, load_rules
from hoard.main import create_app
from modules.folder_names import merge_kinds
from modules.release_words import guess_kind, word_hits

P2P = "/srv/Games"
SCENE = "/srv/Games (Scene)"


def rel(label, folder=None, path=None, **kw):
    return {"label": label, "delivery": "files", "folder": folder,
            "location": {"type": "server_path", "path": path or f"/x/{label}"}, **kw}


def item(title, *releases, category="games"):
    return {"key": f"folder:{title}", "category": category, "title": title, "releases": list(releases)}


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    rules = Rules(merge_kinds({"Tools": "extra"}), {"fix": "ignore"}, {"Tools": "extra"},
                  {P2P: "at-folders", SCENE: "children"})
    app = create_app(path, rules)
    conn = db.connect(path)
    games = create_source(conn, "folder", "Games", root_path=P2P)
    scene = create_source(conn, "folder", "Games (Scene)", root_path=SCENE)
    client = TestClient(app)

    def put(source, *items, notes=()):
        sid, token = source
        r = client.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {token}"},
                       json={"generated_at": "2026-12-05T18:00:00Z", "items": list(items), "notes": list(notes)})
        assert r.status_code == 200, r.text

    put(games,
        item("Alpha", rel("Alpha v1", "P2P"), rel("Crack", "P2P"), rel("Dox", "Xtra"), rel("Silkroad stuff", "Xtra"),
             rel("p1", "Patches"), rel("t", "Tools")),
        item("Beta", rel("Beta", "GOG", path="/srv/Games/Beta/@GOG"), rel("b", "Zzz")),
        item("Gamma", rel("Gamma.Setup")),
        item("Delta", rel("Delta v2", "P2P"), rel("Extra stuff")),
        notes=[{"path": "Empty Game", "kind": "empty"}, {"path": "Alpha/readme.txt", "kind": "loose-file"}])
    put(scene,
        item("alpha", rel("Alpha.Update.v2-GRP"), rel("Alpha.Addon-GRP"), rel("Alpha.Update.Crack-GRP"),
             rel("Alpha.Fix-GRP"), rel("Alpha-GRP")))
    yield {"client": client, "conn": conn}
    conn.close()


def test_word_hits_lists_every_kind_and_guess_kind_takes_the_first():
    assert word_hits("Game.Update.Crack-GRP") == {"update": ("update", True), "crack": ("crack", True)}
    assert guess_kind("Game.Update.Crack-GRP").kind == "update"
    assert word_hits("Game.Crack.Down.RIP-GRP") == {}
    assert guess_kind("Game-SKIDROW").kind is None


def test_load_rules_reads_the_layouts_and_own_folders(tmp_path):
    cfg = tmp_path / "a.toml"
    cfg.write_text('[folders]\nTools = "extra"\n\n[[library]]\nname = "S"\npath = "/s"\nlayout = "children"\n\n'
                   '[[library]]\nname = "G"\npath = "/g"\n', encoding="utf-8")
    rules = load_rules(str(cfg))
    assert rules.layouts == {"/s": "children", "/g": "at-folders"}
    assert rules.folders == {"Tools": "extra"} and rules.kinds["Tools"] == "extra"


def test_rules_page_counts_matches_and_lists_what_nothing_matched(env):
    page = env["client"].get("/admin/rules").text
    # A known @ name with its count and an example game, your config's own entry, an unknown name with advice.
    assert "<td>@P2P</td><td>Game</td>" in page and '<td class="num">3</td>' in page
    assert "<td>@Tools</td><td>Extra: tool</td>" in page and "your config" in page
    assert "<td>@Patches</td><td>Extra: patch</td>" in page
    assert "@Zzz" in page and "under [folders]" in page
    # @Xtra: Dox gives a tag, Silkroad stuff does not.
    assert "Names in @Xtra that give no tag" in page and "Silkroad stuff" in page
    # Words: addon is weak and listed to confirm, fix is switched off in the config, a conflict is listed.
    assert "Weak guesses <span class=\"sum\">1</span>" in page and "Alpha.Addon-GRP" in page
    assert "<td>fix</td><td>switched off</td>" in page
    assert "Conflicts <span class=\"sum\">1</span>" in page and "Alpha.Update.Crack-GRP" in page
    assert 'href="/games/' in page


def test_folder_check_page_judges_each_place_by_its_layout(env):
    page = env["client"].get("/admin/folders").text
    # Games (at-folders): an unknown @ name, an extra at the top, a role-named folder in @P2P, a folder without @
    # next to @ folders, a game folder with no @ folder, and the agent's notes.
    assert "Alpha/@Patches" in page and "move it to @Xtra/Patches" in page
    assert "Beta/@Zzz" in page
    assert "Alpha/@P2P/Crack" in page
    assert "Delta/Extra stuff" in page and "not inside an @ folder" in page
    assert "Gamma" in page and "no @ folder; it holds: Gamma.Setup" in page
    assert "Alpha/@Xtra/Silkroad stuff" in page
    assert "Empty Game" in page and "Alpha/readme.txt" in page
    # The whole @GOG folder is one release: its name is not judged as an entry.
    assert "Beta/@GOG/Beta" not in page
    # Games (Scene) (children): Scene releases are fine there; the weak word is a hint.
    assert "alpha/Alpha.Addon-GRP" in page and "Alpha/Alpha.Update.v2-GRP" not in page
    # Across the libraries: alpha and Alpha.
    assert "Same game, different spelling" in page and "&#39;Alpha&#39; in Games" in page


def test_rules_pages_are_for_the_admin_only(env, visitor):
    for url in ("/admin/rules", "/admin/folders"):
        r = env["client"].get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert 'href="/admin/rules"' not in env["client"].get("/").text
