import sys

from agents.folder_agent.rules import folder_rules, format_rules, word_rules
from modules.folder_names import ALIASES, DEFAULT_KINDS
from modules.release_words import STRONG_WORDS, WEAK_WORDS


def by_name(rules):
    return {name: (kind, source) for name, kind, source in rules}


def test_every_built_in_folder_name_is_listed():
    rules = by_name(folder_rules())
    assert set(rules) == set(DEFAULT_KINDS) | set(ALIASES)
    assert rules["Patch"] == ("patch", "")
    assert rules["Patches"] == ("patch", "old spelling of @Patch")


def test_every_built_in_word_is_listed_and_weak_ones_say_so():
    rules = by_name(word_rules())
    assert set(rules) == set(STRONG_WORDS) | set(WEAK_WORDS)
    assert rules["nocd"] == ("crack", "")
    assert rules["fix"] == ("patch", "weak")


def test_rules_are_grouped_by_kind_in_the_order_words_are_tried():
    kinds = [kind for _, kind, _ in word_rules()]
    order = ["update", "patch", "crack", "dlc", "trainer", "cheat", "ost", "art", "tool", "doc"]
    assert [k for k in dict.fromkeys(kinds)] == order
    names = [name for name, kind, _ in folder_rules() if kind == "origin"]
    assert names == sorted(names, key=str.casefold)


def test_format_rules_shows_the_tables_and_the_priority():
    text = format_rules()
    assert "@ NAME" in text and "WORD" in text and "Rules page" in text
    assert "the first wins: update, patch, crack, dlc, trainer, cheat, ost, art, tool, extra, doc" in text


def test_show_rules_prints_and_reads_no_folders(tmp_path, monkeypatch, capsys):
    from agents.folder_agent import __main__ as agent

    config = tmp_path / "agent.toml"
    config.write_text('server_url = "http://x"\nsource_id = 1\n'
                      '[[library]]\nname = "Games"\npath = "/does/not/exist"\n', encoding="utf-8")
    # main() reads a .env from the working folder: keep the repo's out of the test process.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["folder_agent", "--config", str(config), "--show-rules"])
    agent.main()
    out = capsys.readouterr().out
    assert "nocd" in out and "old spelling of @Patch" in out
