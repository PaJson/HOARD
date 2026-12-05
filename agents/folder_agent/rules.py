"""Print the rules the folder agent uses (--show-rules): the tables of modules/rule_tables.py as aligned text.

The server sorts releases with the same tables and shows them on its Rules page.
"""
from modules.release_words import PRIORITY
from modules.rule_tables import Rule, folder_rules, word_rules, xtra_rules

__all__ = ["folder_rules", "format_rules", "word_rules", "xtra_rules"]


def _table(header: str, rules: list[Rule]) -> list[str]:
    """Format rules as aligned columns under a header row."""
    width = max(len(header), *(len(name) for name, _, _ in rules))
    lines = [f"  {header:<{width}}  {'KIND' if header != 'NAME' else 'TAG':<12} NOTE"]
    lines += [f"  {name:<{width}}  {kind:<12} {note}".rstrip() for name, kind, note in rules]
    return lines


def format_rules() -> str:
    """Return the readable report of the built-in tables."""
    lines = [
        "The built-in rules. Your own rules, and built-in ones you switched off, are on the server's Rules page",
        "(/admin/rules); the server decides what each release is with both.",
        "",
        "@ folder names (any game library). Exact names: case matters.",
        "origin is the game itself; the server turns the other kinds into the release's role and tag.",
        *_table("@ NAME", folder_rules()),
        "  Any other @ name: the game itself (origin); --check lists it.",
        "  Extras go in @Xtra/<Name> (an extra's own @ name at the top still works; --check asks to move it).",
        "",
        "Names inside @Xtra: the name gives the extra's tag. Any case; singular and plural alike.",
        *_table("NAME", xtra_rules()),
        "  Any other name: an extra without a tag; --check lists it.",
        "",
        "Words in the names of folders without @ (Scene releases, layout children). Any case.",
        "A weak word often belongs to the game itself: --check lists what it decides, to confirm.",
        *_table("WORD", word_rules()),
        f"  When words of several kinds match, the first wins: {', '.join(PRIORITY)}.",
        "  The game's own title words are skipped, \"Incl.DLC\" says nothing about the release,",
        "  and a .RIP release is the game itself unless it is an update.",
        "  A release by a group ending in DOX with no known word is listed by --check as unsure.",
    ]
    return "\n".join(lines)
