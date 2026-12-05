"""Guess what a release-style folder name is (update, patch, crack, ...) from the words in it.

Scene names look like Game.Name.Update.v1.2-GROUP. The guess is only as good as the words, so a
match on a clear word is "strong" and a match on an ambiguous one is "weak" (the folder check asks
you to confirm those). Nothing here touches the disk.
"""
import re
from dataclasses import dataclass

# word -> kind. Strong words are clear on their own.
STRONG_WORDS = {
    "update": "update", "patch": "patch", "patches": "patch", "hotfix": "patch",
    "crack": "crack", "cracks": "crack", "nocd": "crack", "keygen": "crack", "keygens": "crack",
    "unlocker": "crack", "dlc": "dlc", "dlcs": "dlc", "expansion": "dlc",
    "trainer": "extra", "trainers": "extra", "cheat": "extra", "cheats": "extra", "covers": "extra",
    "ost": "extra", "soundtrack": "extra", "artbook": "extra", "wallpapers": "extra",
    "manual": "doc", "manuals": "doc",
}

# Ambiguous words: they often appear in game titles or in releases of the game itself.
WEAK_WORDS = {
    "fix": "patch", "cracked": "crack", "addon": "dlc", "addons": "dlc", "cover": "extra",
    "tool": "extra", "tools": "extra", "guide": "doc", "walkthrough": "doc",
}

# When several kinds match, the first one in this list wins (an update that is also cracked is an update).
PRIORITY = ["update", "patch", "crack", "dlc", "extra", "doc", "requirement", "installer"]

# What a config [words] entry may say; "ignore" switches a word off.
WORD_KINDS = (*PRIORITY, "ignore")

# "Incl.DLC" means the game comes with its DLC, so those words say nothing about the folder's kind.
INCLUDING = re.compile(r"incl(?:uding|uded)?[._ \-]+(?:all[._ \-]+)?dlcs?", re.IGNORECASE)
GROUP = re.compile(r"-([A-Za-z0-9]+)$")


def merge_words(configured: dict[str, str]) -> dict[str, str]:
    """Return the config's [words] table with lower-case keys; ValueError on a kind that does not exist."""
    for word, kind in configured.items():
        if kind not in WORD_KINDS:
            raise ValueError(f"[words] {word} = \"{kind}\": the kind must be one of {', '.join(WORD_KINDS)}")
    return {word.lower(): kind for word, kind in configured.items()}


@dataclass
class Guess:
    """What a name looks like: a kind (or None), the word that decided it, and how sure that is."""
    kind: str | None
    word: str = ""
    weak: bool = False
    dox: bool = False


def tokens_of(text: str) -> list[str]:
    """Split a name into lower-case words at dots, underscores, spaces and hyphens."""
    return [t.lower() for t in re.split(r"[^A-Za-z0-9]+", text) if t]


def without_title(words: list[str], title: str) -> list[str]:
    """Remove the game's own title words (one contiguous run) so a title like 'Fix-It Felix' counts for nothing."""
    needle = tokens_of(title)
    for start in range(len(words) - len(needle) + 1):
        if needle and words[start:start + len(needle)] == needle:
            return words[:start] + words[start + len(needle):]
    return words


def _split(name: str) -> tuple[str, str]:
    """Split a release name into its body and the group after the last hyphen (Game.Update-GRP: GRP)."""
    found = GROUP.search(name)
    return (name[:found.start()], found.group(1)) if found else (name, "")


def guess_kind(name: str, title: str = "", words: dict[str, str] | None = None) -> Guess:
    """Guess the kind of a release folder name; kind None means it looks like the game itself.

    `title` is the game's folder name, whose words are ignored. `words` (the config's [words]
    table) adds or overrides single words; "ignore" switches one off.
    """
    group = _split(name)[1]
    dox = group.upper().endswith("DOX") and len(group) > 3
    hits = word_hits(name, title, words)
    for kind in PRIORITY:
        if kind in hits:
            word, strong = hits[kind]
            return Guess(kind, word, weak=not strong, dox=dox)
    return Guess(None, dox=dox)


def word_hits(name: str, title: str = "", words: dict[str, str] | None = None) -> dict[str, tuple[str, bool]]:
    """Return every kind whose words a release name holds: kind -> (the word, whether it is strong).

    More than one kind is a conflict that PRIORITY settles (guess_kind); the Rules page lists them.
    """
    body = _split(name)[0]
    table = {**{w: (k, False) for w, k in WEAK_WORDS.items()}, **{w: (k, True) for w, k in STRONG_WORDS.items()}}
    for word, kind in (words or {}).items():
        table[word.lower()] = (kind, True)

    tokens = without_title(tokens_of(INCLUDING.sub(" ", body)), title)
    hits: dict[str, tuple[str, bool]] = {}
    for token in tokens:
        kind, strong = table.get(token, ("ignore", True))
        if kind != "ignore" and (kind not in hits or strong and not hits[kind][1]):
            hits[kind] = (token, strong)
    # A rip is the game itself unless it is an update ("SEGA.Genesis.Classics.Crack.Down.RIP").
    if "rip" in tokens and "update" not in hits:
        return {}
    return hits
