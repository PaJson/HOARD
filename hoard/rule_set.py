"""Read and write rule sets as TOML: the bundled template, an exported file and one to import.

The template (hoard/rules_template.toml) is what a new database starts from; it is never a live rule itself. An
exported rule set has the same shape, so it can be imported elsewhere. Every rule is checked here, whether it comes
from a file or from the Rules page's form.
"""
import json
import re
import tomllib
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any

from .classify import MATCHES, ROLES, SCOPES, Rule

TEMPLATE_PATH = Path(__file__).with_name("rules_template.toml")
# A tag is a short word, as on the Extras rows: patch, trainer, save-games.
TAG = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")
MAX_PATTERN = 200
MAX_TEXT = 200
MAX_RULES = 1000
# A word pattern holds no separators: a release name is split at them before its words are compared.
WORD_PATTERN = re.compile(r"[A-Za-z0-9*?\[\]!|]+")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class RuleSet:
    """Rules in order, the names of tags, and the template's version (None for an exported file)."""
    rules: tuple[Rule, ...]
    tags: dict[str, str]
    version: int | None = None


def _text(data: dict[str, Any], key: str) -> str:
    """Return a text field of a rule ('' when missing); anything else is an error."""
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")  # noqa: TRY004 - a bad file is a ValueError like any other
    if CONTROL.search(value):
        raise ValueError(f"{key} holds a control character")
    return value.strip()


def make_rule(data: dict[str, Any], rule_id: int = 0) -> Rule:
    """Build a rule from its fields (a form or a file), checked; ValueError says what is wrong."""
    scope, match, pattern = _text(data, "scope"), _text(data, "match") or "name", _text(data, "pattern")
    role, tag, advice = _text(data, "role"), _text(data, "tag").lower() or None, _text(data, "advice") or None
    if scope not in SCOPES:
        raise ValueError("Pick what the rule looks at.")
    if match not in MATCHES or match == "word" and scope != "release":
        raise ValueError("Only a rule for release names can look at single words.")
    if not pattern.strip("| ") or len(pattern) > MAX_PATTERN:
        raise ValueError(f"The pattern must hold 1 to {MAX_PATTERN} characters.")
    if match == "word" and not WORD_PATTERN.fullmatch(pattern.replace(" ", "")):
        raise ValueError("A word holds letters and digits only (and * ? [ ] |): a release name is split into words "
                         "at dots, hyphens, underscores and spaces.")
    if role not in ROLES:
        raise ValueError("Pick what the matching releases become.")
    if tag is not None and (role != "extra" or not TAG.fullmatch(tag)):
        raise ValueError("A tag is only for an extra: a short word of letters, digits and hyphens (trainer).")
    if advice is not None and len(advice) > MAX_TEXT:
        raise ValueError(f"The advice must be at most {MAX_TEXT} characters.")
    flags = {k: data.get(k, default) for k, default in (("confirm", False), ("enabled", True), ("entries", False))}
    if not all(isinstance(v, bool) for v in flags.values()):
        raise ValueError("confirm, enabled and entries must be true or false")
    if flags["entries"] and scope != "at":
        raise ValueError("only a rule for group folder names can read the folder's entries by name")
    key = _text(data, "key") or None
    return Rule(rule_id, scope, pattern, role, tag, match, flags["confirm"], advice, flags["enabled"], key,
                flags["entries"])


def template_key(rule: Rule) -> str:
    """Return the key that ties a template rule to its copy in the database: scope, match and first alternative.

    Adding an alternative to a template rule keeps its key, so the change is offered as a change, not a new rule.
    """
    first = rule.pattern.split("|")[0].strip()
    return f"{rule.scope}:{rule.match}:{first if rule.scope == 'at' else first.casefold()}"


def content(rule: Rule) -> str:
    """Return what a rule does as text, to tell whether a template rule changed (its switch left out)."""
    return json.dumps([rule.scope, rule.match, rule.pattern, rule.role, rule.outcome()[1], rule.confirm,
                       rule.advice, rule.entries])


def parse(text: str) -> RuleSet:
    """Read a rule set from TOML text; ValueError says what is wrong (with the rule's number)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Not a TOML file: {e}") from None
    raw_rules, raw_tags = data.get("rule", []), data.get("tags", {})
    if not isinstance(raw_rules, list) or not isinstance(raw_tags, dict):
        raise ValueError("A rule set holds [[rule]] blocks and one [tags] table.")  # noqa: TRY004 - as above
    if len(raw_rules) > MAX_RULES:
        raise ValueError(f"At most {MAX_RULES} rules.")
    rules = []
    for n, raw in enumerate(raw_rules, 1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("not a table")  # noqa: TRY004 - as above
            rules.append(make_rule(raw))
        except ValueError as e:
            raise ValueError(f"Rule {n}: {e}") from None
    tags = {}
    for tag, label in raw_tags.items():
        if not TAG.fullmatch(tag) or not isinstance(label, str) or not label.strip() or len(label) > MAX_TEXT \
                or CONTROL.search(label):
            raise ValueError(f"Tag {tag!r}: a tag is a short lower-case word, its name a line of text.")
        tags[tag] = label.strip()
    version = data.get("version")
    return RuleSet(tuple(rules), tags, version if isinstance(version, int) else None)


@cache
def load_template() -> RuleSet:
    """Return the bundled template, each rule tied to it by its key (read once)."""
    found = parse(TEMPLATE_PATH.read_text(encoding="utf-8"))
    rules = tuple(replace(r, template_key=r.template_key or template_key(r)) for r in found.rules)
    if len({r.template_key for r in rules}) != len(rules):
        raise ValueError(f"{TEMPLATE_PATH}: two rules share a key; give one a key of its own")
    return RuleSet(rules, found.tags, found.version or 0)


def template_rules() -> tuple[Rule, ...]:
    """Return the template's rules numbered 1, 2, 3... (the rules of an app or a test without a database)."""
    return tuple(replace(r, id=n) for n, r in enumerate(load_template().rules, 1))


def toml_string(value: str) -> str:
    """Write a TOML string (JSON's escapes are TOML's; control characters never get this far)."""
    return json.dumps(value, ensure_ascii=False)


def dump(rules: tuple[Rule, ...] | list[Rule], tags: dict[str, str]) -> str:
    """Write a rule set as TOML, in the template's shape: import it here or in another HOARD."""
    lines = ["# HOARD rule set: import it on the Rules page (/admin/rules). The first rule that matches decides.", ""]
    for r in rules:
        lines.append("[[rule]]")
        if r.template_key:
            lines.append(f"key = {toml_string(r.template_key)}")
        lines += [f"scope = {toml_string(r.scope)}"]
        if r.match != "name":
            lines.append(f"match = {toml_string(r.match)}")
        lines += [f"pattern = {toml_string(r.pattern)}", f"role = {toml_string(r.role)}"]
        if r.tag and r.role == "extra":
            lines.append(f"tag = {toml_string(r.tag)}")
        if r.confirm:
            lines.append("confirm = true")
        if r.entries:
            lines.append("entries = true")
        if r.advice:
            lines.append(f"advice = {toml_string(r.advice)}")
        if not r.enabled:
            lines.append("enabled = false")
        lines.append("")
    lines.append("[tags]")
    lines += [f"{tag} = {toml_string(label)}" for tag, label in sorted(tags.items())]
    return "\n".join(lines) + "\n"
