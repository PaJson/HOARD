import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app
from modules.release_words import guess_kind, word_hits

P2P = "/srv/Games"
SCENE = "/srv/Games (Scene)"


def rel(label, folder=None, path=None, **kw):
    return {"label": label, "delivery": "files", "folder": folder,
            "location": {"type": "server_path", "path": path or f"/x/{label}"}, **kw}


def item(title, *releases, category="games"):
    return {"key": f"folder:{title}", "category": category, "title": title, "releases": list(releases)}


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "folder-agent.toml"
    cfg.write_text(f'[[library]]\nname = "Games"\npath = "{P2P}"\n\n'
                   f'[[library]]\nname = "Games (Scene)"\npath = "{SCENE}"\nlayout = "children"\n', encoding="utf-8")
    monkeypatch.setenv("HOARD_RULES_CONFIG", str(cfg))
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    with conn:
        # One rule of the admin's own, stored before the server starts: @Tools holds tools.
        conn.execute("INSERT INTO rules (position, scope, pattern, role, tag, created_at)"
                     " VALUES (1, 'at', 'Tools', 'extra', 'tool', 'x')")
    app = create_app(path)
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
        item("alpha", rel("Alpha.Update.v2-GRP", origin="Scene"), rel("Alpha.Addon-GRP", origin="Scene"),
             rel("Alpha.Update.Crack-GRP", origin="Scene"), rel("Alpha.Fix-GRP", origin="Scene"),
             rel("Alpha-GRP", origin="Scene")))
    yield {"client": client, "conn": conn}
    conn.close()


def role_of(env, label):
    return env["conn"].execute("SELECT role, tag, origin, rule FROM releases WHERE label = ?", (label,)).fetchone()[:]


def change(env, **fields):
    preview = env["client"].post("/admin/rules/preview", data=fields)
    applied = env["client"].post("/admin/rules/apply", data=fields, follow_redirects=False)
    return preview, applied


def test_word_hits_lists_every_kind_and_guess_kind_takes_the_first():
    assert word_hits("Game.Update.Crack-GRP") == {"update": ("update", True), "crack": ("crack", True)}
    assert guess_kind("Game.Update.Crack-GRP").kind == "update"
    assert word_hits("Game.Crack.Down.RIP-GRP") == {}
    assert guess_kind("Game-SKIDROW").kind is None


def test_rules_page_counts_matches_and_lists_what_nothing_matched(env):
    page = env["client"].get("/admin/rules").text
    # The admin's own rule with its match; a known @ name with its count; an unknown name with advice.
    assert "<code>Tools</code></td><td>Extra: tool</td>" in page and "Alpha" in page
    assert "<td>@P2P</td><td>Game</td>" in page and '<td class="num">3</td>' in page
    assert "<td>@Patches</td><td>Extra: patch</td>" in page
    assert "@Zzz" in page and "Rules page" in page
    # @Xtra: Dox gives a tag, Silkroad stuff does not.
    assert "Names in @Xtra that give no tag" in page and "Silkroad stuff" in page
    # Words: addon is weak and listed to confirm, a conflict is listed; every built-in rule has a switch.
    assert 'Weak guesses <span class="sum">2</span>' in page and "Alpha.Addon-GRP" in page
    assert 'Conflicts <span class="sum">1</span>' in page and "Alpha.Update.Crack-GRP" in page
    assert 'value="word:fix"' in page and 'value="at:Patches"' in page and 'value="at:Xtra"' not in page
    assert 'href="/games/' in page


def test_adding_a_rule_is_previewed_then_applied_at_once(env):
    fields = {"action": "add", "scope": "release", "pattern": "*.Addon-*", "role": "extra", "tag": "Expansion"}
    preview, applied = change(env, **fields)
    assert preview.status_code == 200
    assert "1 release would move" in preview.text and "Alpha.Addon-GRP" in preview.text
    assert "<td>DLC</td>" in preview.text and "Extra: expansion" in preview.text
    # Nothing changed until Apply; Apply stores it, reclassifies and says how many moved.
    assert applied.status_code == 303 and applied.headers["location"] == "/admin/rules?done=1#yours"
    role, tag, origin, rule = role_of(env, "Alpha.Addon-GRP")
    assert (role, tag, origin) == ("extra", "expansion", "Scene") and rule.startswith("yours #2:")
    assert "Applied: 1 release moved." in env["client"].get("/admin/rules?done=1").text
    # The new rule also decides the next snapshot (the app's rules were replaced).
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 2


def test_a_preview_changes_nothing(env):
    env["client"].post("/admin/rules/preview", data={"action": "off", "key": "word:update"})
    assert role_of(env, "Alpha.Update.v2-GRP")[0] == "update"
    assert env["conn"].execute("SELECT COUNT(*) FROM rules_off").fetchone()[0] == 0


def test_switching_a_default_off_and_on(env):
    preview, _ = change(env, action="off", key="at:Patches")
    assert "Switch off the built-in rule for the @ name @Patches." in preview.text
    # The release falls back to the game itself, and as such its @ folder is its origin.
    assert role_of(env, "p1") == ("main", None, "Patches", "@Patches (unknown)")
    page = env["client"].get("/admin/rules").text
    assert "Switch on" in page and "@Patches" in page
    change(env, action="on", key="at:Patches")
    assert role_of(env, "p1") == ("extra", "patch", None, "@Patches")


def test_an_own_at_rule_restores_the_agent_s_origin_when_it_stops_being_the_game(env):
    # @Zzz is unknown: the game itself, origin Zzz. A rule makes it an update, which keeps the agent's origin.
    assert role_of(env, "b")[:3] == ("main", None, "Zzz")
    change(env, action="add", scope="at", pattern="zz?", role="update", tag="")
    assert role_of(env, "b")[:3] == ("update", None, None)


def test_rules_can_be_moved_and_deleted(env):
    change(env, action="add", scope="release", pattern="*Unlocker*", role="dlc", tag="")
    change(env, action="add", scope="release", pattern="*", role="extra", tag="")
    order = [r[0] for r in env["conn"].execute("SELECT pattern FROM rules ORDER BY position")]
    assert order == ["Tools", "*Unlocker*", "*"]
    star = env["conn"].execute("SELECT id FROM rules WHERE pattern = '*'").fetchone()[0]
    change(env, action="up", id=str(star))
    order = [r[0] for r in env["conn"].execute("SELECT pattern FROM rules ORDER BY position")]
    assert order == ["Tools", "*", "*Unlocker*"]
    assert role_of(env, "Alpha-GRP")[0] == "extra"
    change(env, action="delete", id=str(star))
    assert role_of(env, "Alpha-GRP")[:2] == ("main", None)


def test_a_bad_change_is_refused_with_a_reason(env):
    for fields, reason in [({"action": "add", "scope": "release", "pattern": "", "role": "extra"}, "pattern"),
                           ({"action": "add", "scope": "release", "pattern": "x", "role": "dlc", "tag": "t"}, "tag"),
                           ({"action": "off", "key": "word:nonsense"}, "no such built-in rule"),
                           ({"action": "delete", "id": "99"}, "no longer exists")]:
        preview, applied = change(env, **fields)
        assert preview.status_code == applied.status_code == 400 and reason in preview.text
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 1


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
    # A name the admin's own rule decided is their choice; the whole @GOG folder is not judged as an entry.
    assert "Alpha/@Tools" not in page
    assert "Beta/@GOG/Beta" not in page
    # Games (Scene) (children): Scene releases are fine there; the weak word is a hint.
    assert "alpha/Alpha.Addon-GRP" in page and "Alpha/Alpha.Update.v2-GRP" not in page
    # Across the libraries: alpha and Alpha.
    assert "Same game, different spelling" in page and "&#39;Alpha&#39; in Games" in page


def test_rules_pages_are_for_the_admin_only(env, visitor):
    for url in ("/admin/rules", "/admin/folders"):
        r = env["client"].get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
    for url in ("/admin/rules/preview", "/admin/rules/apply"):
        assert env["client"].post(url, data={"action": "off", "key": "word:fix"}).status_code == 403
    assert env["conn"].execute("SELECT COUNT(*) FROM rules_off").fetchone()[0] == 0
