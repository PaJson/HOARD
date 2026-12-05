import tomllib

import pytest

from hoard.rule_set import (
    TEMPLATE_PATH,
    dump,
    load_template,
    make_rule,
    parse,
    template_key,
    template_rules,
)


def test_the_template_has_a_version_unique_keys_and_valid_rules():
    template = load_template()
    assert template.version is not None and template.version >= 1
    keys = [r.template_key for r in template.rules]
    assert len(keys) == len(set(keys)) and all(keys)
    assert {r.scope for r in template.rules} == {"at", "xtra", "release"}
    assert template.tags["doc"] == "Document"
    assert [r.id for r in template_rules()] == list(range(1, len(keys) + 1))
    # The file itself says what version it is (raised with every change).
    assert tomllib.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))["version"] == template.version


def test_a_template_key_survives_a_new_alternative():
    a = make_rule({"scope": "release", "match": "word", "pattern": "Patch|patches", "role": "extra", "tag": "patch"})
    b = make_rule({"scope": "release", "match": "word", "pattern": "patch|patches|hotfix", "role": "extra"})
    assert template_key(a) == template_key(b) == "release:word:patch"
    assert template_key(make_rule({"scope": "at", "pattern": "GOG|P2P", "role": "main"})) == "at:name:GOG"


def test_export_and_import_give_the_same_rules():
    rules = (*template_rules()[:3],
             make_rule({"scope": "xtra", "pattern": 'say "hi" \\ there', "role": "extra", "tag": "odd-one",
                        "advice": "move it to @Xtra/{name} – ok", "enabled": False, "confirm": True}))
    text = dump(rules, {"odd-one": "Odd \"one\""})
    back = parse(text)
    assert [(r.scope, r.match, r.pattern, r.role, r.tag, r.confirm, r.advice, r.enabled, r.template_key)
            for r in back.rules] == [(r.scope, r.match, r.pattern, r.role, r.tag, r.confirm, r.advice, r.enabled,
                                      r.template_key) for r in rules]
    assert back.tags == {"odd-one": 'Odd "one"'} and back.version is None


@pytest.mark.parametrize("fields,reason", [
    ({"scope": "nowhere", "pattern": "x", "role": "main"}, "looks at"),
    ({"scope": "at", "match": "word", "pattern": "x", "role": "main"}, "single words"),
    ({"scope": "release", "match": "word", "pattern": "two.words", "role": "main"}, "letters and digits"),
    ({"scope": "release", "pattern": "| ", "role": "main"}, "pattern"),
    ({"scope": "release", "pattern": "x", "role": "boss"}, "become"),
    ({"scope": "release", "pattern": "x", "role": "dlc", "tag": "t"}, "only for an extra"),
    ({"scope": "release", "pattern": "x", "role": "extra", "tag": "Two Words"}, "short word"),
    ({"scope": "release", "pattern": "x\ty", "role": "main"}, "control character"),
    ({"scope": "release", "pattern": "x", "role": "main", "confirm": "yes"}, "true or false"),
])
def test_a_bad_rule_is_refused_with_a_reason(fields, reason):
    with pytest.raises(ValueError, match=reason):
        make_rule(fields)


def test_a_bad_file_says_which_rule_is_wrong():
    with pytest.raises(ValueError, match="Not a TOML file"):
        parse("[[rule]\n")
    with pytest.raises(ValueError, match="Rule 2: Pick what the matching"):
        parse('[[rule]]\nscope = "at"\npattern = "A"\nrole = "main"\n[[rule]]\nscope = "at"\npattern = "B"\n')
    with pytest.raises(ValueError, match="Tag 'Bad Tag'"):
        parse('[tags]\n"Bad Tag" = "x"\n')
