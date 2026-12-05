import sys

import pytest

from agents.folder_agent.kinds import ALIASES, DEFAULT_KINDS
from agents.folder_agent.releases import STRONG_WORDS, WEAK_WORDS
from agents.folder_agent.rules import folder_rules, format_rules, word_rules


def by_name(rules):
    return {name: (kind, source) for name, kind, source in rules}


def test_every_built_in_folder_name_is_listed_as_a_default():
    rules = by_name(folder_rules({}))
    assert set(rules) == set(DEFAULT_KINDS) | set(ALIASES)
    assert rules["Patch"] == ("patch", "default")
    assert rules["Patches"] == ("patch", "default, old spelling of @Patch")


def test_config_folder_names_say_what_they_add_or_replace():
    rules = by_name(folder_rules({"Maps": "extra", "Patch": "extra", "Update": "update"}))
    assert rules["Maps"] == ("extra", "your config")
    assert rules["Patch"] == ("extra", "your config (default: patch)")
    assert rules["Update"] == ("update", "your config (same as the default)")
    assert rules["Patches"] == ("patch", "default, old spelling of @Patch")


def test_every_built_in_word_is_listed_and_weak_ones_say_so():
    rules = by_name(word_rules({}))
    assert set(rules) == set(STRONG_WORDS) | set(WEAK_WORDS)
    assert rules["nocd"] == ("crack", "default")
    assert rules["fix"] == ("patch", "default, weak")


def test_config_words_are_lower_case_and_may_switch_a_word_off():
    rules = by_name(word_rules({"Fix": "ignore", "savefile": "extra", "patch": "extra"}))
    assert rules["fix"] == ("ignore", "your config (default: patch, weak)")
    assert rules["savefile"] == ("extra", "your config")
    assert rules["patch"] == ("extra", "your config (default: patch)")
    assert "Fix" not in rules


def test_rules_are_grouped_by_kind_in_the_order_words_are_tried():
    kinds = [kind for _, kind, _ in word_rules({"fix": "ignore"})]
    order = ["update", "patch", "crack", "dlc", "extra", "doc", "ignore"]
    assert [k for k in dict.fromkeys(kinds)] == order
    names = [name for name, kind, _ in folder_rules({}) if kind == "origin"]
    assert names == sorted(names, key=str.casefold)


def test_format_rules_shows_both_tables_and_the_priority():
    text = format_rules({"Maps": "extra"}, {"fix": "ignore"})
    assert "@ NAME" in text and "WORD" in text
    assert "Maps" in text and "your config" in text
    assert "the first wins: update, patch, crack, dlc, extra, doc" in text


def test_show_rules_prints_and_reads_no_folders(tmp_path, monkeypatch, capsys):
    from agents.folder_agent import __main__ as agent

    config = tmp_path / "agent.toml"
    config.write_text('server_url = "http://x"\nsource_id = 1\n[words]\nnocd = "extra"\n'
                      '[[library]]\nname = "Games"\npath = "/does/not/exist"\n', encoding="utf-8")
    # main() reads a .env from the working folder: keep the repo's out of the test process.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["folder_agent", "--config", str(config), "--show-rules"])
    agent.main()
    out = capsys.readouterr().out
    assert "nocd" in out and "your config (default: crack)" in out


def test_show_rules_refuses_an_unknown_kind(tmp_path, monkeypatch):
    from agents.folder_agent import __main__ as agent

    config = tmp_path / "agent.toml"
    config.write_text('[folders]\nMaps = "map"\n[[library]]\nname = "Games"\npath = "/x"\n', encoding="utf-8")
    # main() reads a .env from the working folder: keep the repo's out of the test process.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["folder_agent", "--config", str(config), "--show-rules"])
    with pytest.raises(SystemExit, match="kind must be one of"):
        agent.main()
