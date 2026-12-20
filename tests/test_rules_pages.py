from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from helpers import EXAMPLE_RULES_FILE

from hoard import db, events, own_rules, rule_set
from hoard.admin import create_source
from hoard.main import create_app
from hoard.rule_set import load_template

P2P = "/srv/Games"
SCENE = "/srv/Games (Scene)"


def rel(label, folder=None, path=None, **kw):
    return {"label": label, "delivery": "files", "folder": folder,
            "location": {"type": "server_path", "path": path or f"/x/{label}"}, **kw}


def item(title, *releases, category="games"):
    return {"key": f"folder:{title}", "category": category, "title": title, "releases": list(releases)}


def change(env, **fields):
    preview = env["client"].post("/admin/rules/preview", data=fields)
    applied = env["client"].post("/admin/rules/apply", data=fields, follow_redirects=False)
    return preview, applied


@pytest.fixture
def env(tmp_path, request):
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    conn = db.connect(path)
    games = create_source(conn, "folder", "Games", root_path=P2P)
    scene = create_source(conn, "folder", "Games (Scene)", root_path=SCENE)
    # The layout the Admin page would have set: Scene release folders in the Scene place.
    with conn:
        conn.execute("UPDATE sources SET layout = 'release-folders' WHERE id = ?", (scene[0],))
    client = TestClient(app)
    # One person's own rules (origin folders, advice, @Xtra) instead of the neutral template, unless the test is
    # about the template itself.
    env = {"client": client, "conn": conn}
    if request.node.get_closest_marker("template") is None:
        preview, applied = change(env, action="import", text=EXAMPLE_RULES_FILE.read_text(encoding="utf-8"))
        assert applied.status_code == 303, preview.text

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
             rel("Alpha-GRP", origin="Scene"), rel("Alpha.Repack.v2-GRP", origin="Scene")),
        *[item(g, rel(f"{g}.Repack-GRP", origin="Scene")) for g in ("Bravo", "Charlie")])
    # One rule of the admin's own: @Tools holds tools.
    change(env, action="add", scope="at", match="name", pattern="Tools", role="extra", tag="tool")
    yield env
    conn.close()


def role_of(env, label):
    return env["conn"].execute("SELECT role, tag, origin, rule FROM releases WHERE label = ?", (label,)).fetchone()[:]


def rule_id(env, pattern):
    return env["conn"].execute("SELECT id FROM rules WHERE pattern = ?", (pattern,)).fetchone()[0]


def test_rules_page_counts_matches_and_lists_what_to_look_at(env):
    page = env["client"].get("/admin/rules").text
    # Each scope's list; the admin's own rule says so; a known @ name with its count; an unknown one with advice.
    assert "<code>Tools</code></td>" in page and "yours" in page
    assert "<code>GOG | P2P | SCS" in page and '<td class="num">4</td>' in page
    assert "@Zzz" in page and "add a rule for @Zzz" in page
    assert "Names in an extras folder no rule knows" in page and "Silkroad stuff" in page
    # Rules that ask to confirm, a conflict, and a word no rule knows (three games have Repack).
    assert 'To confirm <span class="sum">2</span>' in page and "Alpha.Addon-GRP" in page and "Alpha.Fix-GRP" in page
    assert 'Conflicts <span class="sum">1</span>' in page and "Alpha.Update.Crack-GRP" in page
    assert 'Words no rule knows <span class="sum">1</span>' in page and "<td>repack</td>" in page
    assert "pattern=repack#add" in page and 'href="/games/' in page
    # Nothing new in the template, every tag named.
    assert "The template offers" not in page and "<td>art</td>" in page
    # Every heading folds its section away: each sits in the summary of a <details class="fold">, closed until the
    # page script opens the ones left open (only the template's suggestions are always open).
    assert page.count('<details class="fold"><summary><h') == page.count("<h2") + page.count("<h3") + page.count("<h4")
    assert page.count("<details") == page.count("</details>")


def test_a_new_rule_is_previewed_then_applied_first_in_its_list(env):
    fields = {"action": "add", "scope": "release", "match": "name", "pattern": "*.Addon-*", "role": "extra",
              "tag": "Expansion"}
    preview, applied = change(env, **fields)
    assert preview.status_code == 200 and "Add a rule first in its list" in preview.text
    assert "1 release would move" in preview.text and "Alpha.Addon-GRP" in preview.text
    assert "<td>DLC</td>" in preview.text and "Extra: expansion" in preview.text
    assert applied.status_code == 303 and applied.headers["location"] == "/admin/rules?done=1#rules"
    role, tag, origin, rule = role_of(env, "Alpha.Addon-GRP")
    assert (role, tag, origin, rule) == ("extra", "expansion", "Scene", f"#{rule_id(env, '*.Addon-*')} name")
    assert "Applied: 1 release moved." in env["client"].get("/admin/rules?done=1").text
    # Put last, the same rule moves nothing: the template's word rule decides first.
    preview, _ = change(env, **fields | {"pattern": "*.Fix-*", "place": "last"})
    assert "No release would move" in preview.text


def test_a_preview_changes_nothing(env):
    before = env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    env["client"].post("/admin/rules/preview", data={"action": "delete", "id": str(rule_id(env, "update"))})
    assert role_of(env, "Alpha.Update.v2-GRP")[0] == "update"
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == before


def test_switching_a_rule_off_and_on(env):
    patches = rule_id(env, "Patch|Patches")
    preview, _ = change(env, action="off", id=str(patches))
    assert f"Switch off rule #{patches}" in preview.text
    # The release falls back to the game itself, and as such its @ folder is its origin.
    assert role_of(env, "p1") == ("main", None, "Patches", "no rule @Patches")
    assert "Switch on" in env["client"].get("/admin/rules").text
    change(env, action="on", id=str(patches))
    assert role_of(env, "p1") == ("extra", "patch", None, f"#{patches} @Patches")


def test_an_at_rule_restores_the_agent_s_origin_when_it_stops_being_the_game(env):
    assert role_of(env, "b")[:3] == ("main", None, "Zzz")
    change(env, action="add", scope="at", match="name", pattern="zz?|Zz?", role="update")
    assert role_of(env, "b")[:3] == ("update", None, None)


@pytest.mark.template
def test_rules_can_be_edited_moved_and_deleted(env):
    update, fix = rule_id(env, "update"), rule_id(env, "fix")
    # Fix before Update: Alpha.Fix stays a patch, and nothing reads as an update any more except by its own rule.
    change(env, action="move", id=str(fix), to="1")
    order = [r[0] for r in env["conn"].execute("SELECT pattern FROM rules WHERE scope = 'release' ORDER BY position")]
    assert order[:2] == ["fix", "update"]
    change(env, action="edit", id=str(update), scope="release", match="word", pattern="update|upd", role="dlc")
    assert role_of(env, "Alpha.Update.v2-GRP")[0] == "dlc"
    row = env["conn"].execute("SELECT pattern, template_key FROM rules WHERE id = ?", (update,)).fetchone()
    assert row[:] == ("update|upd", "release:word:update")  # an edited template rule stays tied to it
    change(env, action="delete", id=str(update))
    assert role_of(env, "Alpha.Update.v2-GRP")[:2] == ("main", None)
    assert role_of(env, "Alpha.Update.Crack-GRP")[:2] == ("extra", "crack")


@pytest.mark.parametrize("fields,reason", [
    ({"action": "add", "scope": "release", "pattern": "", "role": "extra"}, "pattern"),
    ({"action": "add", "scope": "release", "pattern": "x", "role": "extra", "tag": "two words"}, "tag"),
    ({"action": "off", "id": "999"}, "no longer exists"),
    ({"action": "take", "key": "nope"}, "no such rule"),
    ({"action": "import", "text": "[[rule]]\nscope = 1\n"}, "Rule 1"),
    ({"action": "explode"}, "Unknown change"),
])
def test_a_bad_change_is_refused_with_a_reason(env, fields, reason):
    before = env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    preview, applied = change(env, **fields)
    assert preview.status_code == applied.status_code == 400 and reason in preview.text
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == before


def test_export_import_reset_and_empty(env):
    exported = env["client"].get("/admin/rules/export")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    assert 'pattern = "Tools"' in exported.text and "[tags]" in exported.text
    # Empty: everything is the game itself, even @Xtra's entries (no rule makes it an extras folder); the import
    # brings it all back.
    change(env, action="empty")
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0
    assert role_of(env, "Alpha.Update.v2-GRP")[:2] == ("main", None) and role_of(env, "Dox")[:3] == ("main", None, "Xtra")
    preview, _ = change(env, action="import", text=exported.text)
    assert "Replace every rule with the" in preview.text and '<textarea name="text" hidden>' in preview.text
    assert role_of(env, "t")[:2] == ("extra", "tool") and role_of(env, "Dox")[:2] == ("extra", "doc")
    # Reset: the template's rules, without the admin's own.
    change(env, action="reset")
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == len(load_template().rules)
    assert role_of(env, "t")[:3] == ("main", None, "Tools")


@pytest.mark.template
def test_the_template_s_new_changed_and_gone_rules_are_offered(env):
    conn = env["conn"]
    with conn:
        # As if this HOARD's template were newer: a rule the admin never saw, one changed since, one dropped.
        conn.execute("DELETE FROM rules WHERE template_key = 'release:word:trainer'")
        conn.execute("DELETE FROM template_seen WHERE key = 'release:word:trainer'")
        conn.execute("UPDATE rules SET role = 'main' WHERE template_key = 'release:word:addon'")
        conn.execute("UPDATE template_seen SET content = 'older' WHERE key = 'release:word:addon'")
        conn.execute("UPDATE rules SET template_key = 'release:word:old' WHERE template_key = 'release:word:cover'")
        conn.execute("INSERT INTO template_seen (key, content) VALUES ('release:word:old', 'x')")
    app = env["client"].app
    app.state.rules = own_rules.read_rules(conn)
    own_rules.reclassify(conn, app.state.rules)
    assert role_of(env, "Alpha.Addon-GRP")[0] == "main"
    page = env["client"].get("/admin/rules").text
    assert "The template offers 3 changes" in page
    assert "New" in page and "Changed" in page and "No longer in the template" in page

    preview, _ = change(env, action="take", key="release:word:addon")
    assert "Take the template&#39;s rule" in preview.text and "Alpha.Addon-GRP" in preview.text
    assert role_of(env, "Alpha.Addon-GRP")[0] == "dlc"
    change(env, action="take", key="release:word:trainer")
    order = [r[0] for r in conn.execute("SELECT template_key FROM rules WHERE scope = 'release' ORDER BY position")]
    assert order.index("release:word:trainer") == order.index("release:word:addon") + 1
    env["client"].post("/admin/rules/ignore", data={"key": "release:word:old"})
    assert conn.execute("SELECT template_key FROM rules WHERE pattern = 'cover'").fetchone()[0] is None
    assert "The template offers" not in env["client"].get("/admin/rules").text


@pytest.mark.template
def test_all_suggestions_can_be_taken_at_once(env):
    conn = env["conn"]
    with conn:
        conn.execute("DELETE FROM rules WHERE template_key IN ('release:word:trainer', 'release:word:cheat')")
        conn.execute("DELETE FROM template_seen WHERE key IN ('release:word:trainer', 'release:word:cheat')")
    app = env["client"].app
    app.state.rules = own_rules.read_rules(conn)
    page = env["client"].get("/admin/rules").text
    assert "The template offers 2 changes" in page and "Take all 2" in page
    preview, applied = change(env, action="take", key="release:word:trainer|release:word:cheat")
    assert "Take all 2 of the template&#39;s suggestions" in preview.text and applied.status_code == 303
    assert "The template offers" not in env["client"].get("/admin/rules").text
    assert len(own_rules.read_rules(conn).rules) == len(load_template().rules) + 1  # the admin's @Tools rule


@pytest.mark.template
def test_a_database_from_the_first_template_is_offered_the_respelled_xtra_rules_as_changes(env):
    conn = env["conn"]
    with conn:
        # Version 1 wrote the @Xtra rules in lower case; their keys stay, so they are offered as changed rules.
        for rule in own_rules.read_rules(conn).rules:
            if rule.scope == "xtra":
                old = rule_set.content(replace(rule, pattern=rule.pattern.lower()))
                conn.execute("UPDATE rules SET pattern = ? WHERE id = ?", (rule.pattern.lower(), rule.id))
                conn.execute("UPDATE template_seen SET content = ? WHERE key = ?", (old, rule.template_key))
    offered = own_rules.suggestions(conn, own_rules.read_rules(conn))
    assert len(offered) == 14 and {s.kind for s in offered} == {"changed"}
    assert {s.key for s in offered} >= {"xtra:name:patch", "xtra:name:cover", "xtra:name:map"}


def test_tags_are_named_on_the_rules_page_and_shown_with_the_releases(env):
    r = env["client"].post("/admin/rules/tag", data={"tag": "tool", "label": "Handy tool"}, follow_redirects=False)
    assert r.status_code == 303 and events.TAG_NAMES["tool"] == "Handy tool"
    alpha = env["conn"].execute("SELECT id FROM items WHERE title = 'Alpha'").fetchone()[0]
    assert "Handy tool" in env["client"].get(f"/games/{alpha}").text
    env["client"].post("/admin/rules/tag", data={"tag": "server", "label": "Server files"})
    assert "Server files" in env["client"].get("/admin/rules").text
    assert env["client"].post("/admin/rules/tag", data={"tag": "Bad Tag", "label": "x"}).status_code == 400


def test_folder_check_page_judges_each_place_by_its_layout(env):
    page = env["client"].get("/admin/folders").text
    # Games (group-folders): an unknown @ name, an extra at the top, a role-named folder in @P2P, a folder without @
    # next to @ folders, a game folder with no @ folder, and the agent's notes.
    assert "Alpha/@Patches" in page and "move it to @Xtra/Patches" in page
    assert "Beta/@Zzz" in page
    assert "Alpha/@P2P/Crack" in page
    assert "Delta/Extra stuff" in page and "not inside a group folder" in page
    assert "Gamma" in page and "no group folder; it holds: Gamma.Setup" in page
    assert "Alpha/@Xtra/Silkroad stuff" in page
    assert "Empty Game" in page and "Alpha/readme.txt" in page
    # A name the admin's rule decided has no advice; the whole @GOG folder is not judged as an entry.
    assert "Alpha/@Tools" not in page
    assert "Beta/@GOG/Beta" not in page
    # Games (Scene) (release-folders): Scene releases are fine there; a word that asks to confirm is a hint.
    assert "alpha/Alpha.Addon-GRP" in page and "Alpha/Alpha.Update.v2-GRP" not in page
    # Across the libraries: alpha and Alpha.
    assert "Same game, different spelling" in page and "&#39;Alpha&#39; in Games" in page


def test_rules_pages_are_for_the_admin_only(env, visitor):
    for url in ("/admin/rules", "/admin/folders", "/admin/rules/export"):
        r = env["client"].get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
    before = env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    for url in ("/admin/rules/preview", "/admin/rules/apply", "/admin/rules/ignore", "/admin/rules/tag"):
        assert env["client"].post(url, data={"action": "empty", "tag": "x", "label": "y"}).status_code == 403
    assert env["conn"].execute("SELECT COUNT(*) FROM rules").fetchone()[0] == before


def test_a_rule_changed_to_the_game_itself_drops_its_tag(env):
    conn = env["conn"]
    (rule_id,) = conn.execute("SELECT id FROM rules WHERE pattern = 'cracked'").fetchone()
    page = env["client"].get(f"/admin/rules?edit={rule_id}").text
    # The tag is a drop-down of the named tags, with the rule's own selected.
    assert '<select name="tag" data-extra-only>' in page and '<option value="crack" selected>' in page
    fields = {"action": "edit", "id": str(rule_id), "scope": "release", "match": "word", "pattern": "cracked",
              "role": "main", "tag": "crack", "confirm": "1"}
    preview, applied = change(env, **fields)
    assert preview.status_code == 200 and applied.status_code == 303
    assert conn.execute("SELECT role, tag FROM rules WHERE id = ?", (rule_id,)).fetchone()[:] == ("main", None)


def test_the_group_marker_on_the_rules_page_comes_from_the_layouts(env):
    page = env["client"].get("/admin/rules").text
    assert "Group folder names <span" in page and "<code>@</code> in\ngroup-folders, release-folders" in page
    env["client"].post("/admin/layouts/apply", data={"old": "release-folders", "name": "release-folders",
                                                     "pattern_0": "{game}/+{group}/{release}", "mode_0": "expected"})
    page = env["client"].get("/admin/rules").text
    assert "<code>+</code> in\nrelease-folders; <code>@</code> in\ngroup-folders" in page


def test_top_bar_counts_folder_problems_and_forgets_the_count_after_a_change(env):
    from hoard.rules_web import folder_report

    client, conn = env["client"], env["conn"]
    report = folder_report(conn, client.app.state.rules)
    total = sum(p["problems"] for p in report["places"]) + sum(len(g["findings"]) for g in report["across"])
    assert total > 0
    bar = client.get("/admin/rules").text
    assert f'>Folders <span class="count">{total}</span>' in bar
    # A change request drops the kept count at once (the next page works it out again).
    assert client.app.state.folder_problems is not None
    client.post("/admin/rules/ignore", data={"key": "nothing"}, follow_redirects=False)
    assert client.app.state.folder_problems is None


def test_folder_check_links_a_game_folder_to_its_page(env):
    page = env["client"].get("/admin/folders").text
    item = env["conn"].execute("SELECT id FROM items WHERE title = 'Gamma'").fetchone()[0]
    assert f'<a href="/games/{item}" title="Open its page">Gamma' in page


def test_folder_check_links_a_note_to_its_game_but_not_an_empty_folder(env):
    page = env["client"].get("/admin/folders").text
    alpha = env["conn"].execute("SELECT id FROM items WHERE title = 'Alpha'").fetchone()[0]
    assert f'<a href="/games/{alpha}" title="Open its page">Alpha/readme.txt' in page
    assert ">Empty Game</a>" not in page and "Empty Game" in page
