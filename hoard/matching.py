"""Decide which catalog entry a folder is: turn folder names into search terms, score candidates, accept or ask.

Only a sure match is accepted on its own; everything else goes to the review list, where one click settles it.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

# Words that name an edition rather than a different game, and any one word before "Edition" ("Cosmic Edition").
# Dropping them is the second-best match.
EDITION_WORDS = re.compile(
    r"\b(remaster(ed)?|enhanced|definitive|ultimate|complete|deluxe|gold|special|anniversary|director'?s cut"
    r"|game of the year|goty|hd|collection|classic|redux|(\w+ )?edition)\b")
# A note in brackets: "(2D pixel remaster)", "[MicroProse, Tommo]". It often says which version this is.
NOTE = re.compile(r"\s*[\[(][^\])]*[\])]")

# How sure a candidate is; only EXACT and EDITION can be accepted without a person.
EXACT = 1.0
EDITION = 0.9


def readable_title(folder_title: str) -> str:
    """Return a folder name written the way a person would: "Halo- Reach" -> "Halo: Reach".

    Only the ':' rule is undone; '_' stays because Windows stands in it for several characters.
    """
    return re.sub(r"(?<=\w)- ", ": ", folder_title)


def search_term(folder_title: str) -> str:
    """Return what to search for: the folder name with the naming rules undone and notes in brackets left out.

    Folder names have ':' written as '-' right after a word ("Halo- Reach") and characters Windows forbids as '_'.
    """
    term = NOTE.sub("", folder_title)
    term = readable_title(term)
    # IGDB's query language quotes the term with double quotes, so they cannot appear inside it.
    term = term.replace("_", " ").replace('"', " ")
    return " ".join(term.split()) or " ".join(folder_title.split())


def without_editions(term: str) -> str:
    """Return a search term without its edition words ("Grandia II Anniversary Edition" -> "Grandia II").

    IGDB's search often finds nothing for a name with edition words that its entry does not have.
    """
    plain = re.sub(EDITION_WORDS.pattern, " ", term, flags=re.IGNORECASE)
    return " ".join(plain.split()).strip(" :-+&,")


def notes_text(folder_title: str) -> str:
    """Return the notes in brackets of a folder name, as written: '(3D Remake)'."""
    return " ".join(n.strip() for n in NOTE.findall(folder_title))


def has_note(folder_title: str) -> bool:
    """Tell whether the folder name carries a note in brackets, which a plain name match would ignore."""
    return bool(NOTE.search(folder_title))


def normalize(title: str, drop_editions: bool = False) -> str:
    """Return a title for comparing: no accents, case, punctuation or extra spaces; '&' is 'and'."""
    text = unicodedata.normalize("NFKD", title)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold().replace("&", " and ")
    if drop_editions:
        text = EDITION_WORDS.sub(" ", text)
    # Apostrophes join their word ("baldur's" -> "baldurs"); other punctuation separates words.
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^\w]+", " ", text).replace("_", " ")
    return " ".join(text.split())


def score(folder_title: str, names: list[str]) -> float:
    """Return how well one of a candidate's names matches the folder title: EXACT, EDITION or below 0.85."""
    wanted = normalize(search_term(folder_title))
    plain = normalize(search_term(folder_title), drop_editions=True)
    best = 0.0
    for name in names:
        if normalize(name) == wanted:
            return EXACT
        if plain and normalize(name, drop_editions=True) == plain:
            best = max(best, EDITION)
        else:
            best = max(best, 0.85 * _ratio(wanted, normalize(name)))
    return best


def _ratio(a: str, b: str) -> float:
    """Return how alike two normalized titles are, from 0 to 1 (difflib's ratio on their words)."""
    return SequenceMatcher(None, a.split(), b.split()).ratio()


@dataclass
class Decision:
    """The outcome for one work: matched (with the chosen candidate), review or not_found, and the ranked list.

    reason says in a sentence why a person must decide; the review page shows it.
    """
    status: str
    chosen: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""


def decide(folder_title: str, candidates: list[dict[str, Any]]) -> Decision:
    """Rank the candidates (each with 'name' and 'alt_names') and accept one only when it is clearly the game.

    Accepted: exactly one candidate at the best of EXACT or EDITION, or one main game among several there;
    EDITION only when the folder name has edition words itself, never a game IGDB lists only for consoles.
    Never accepted alone: a folder name with a note in brackets, or the shared front of several games' names.
    """
    if not candidates:
        return Decision("not_found", reason="IGDB has nothing under this name.")
    # Among equal scores, a candidate whose type the note names ("(3D Remake)" and a Remake) comes first.
    notes = " ".join(NOTE.findall(folder_title)).casefold()
    ranked = sorted(({**c, "score": round(score(folder_title, [c["name"], *c.get("alt_names", [])]), 3)}
                     for c in candidates),
                    key=lambda c: (-c["score"], not (c.get("type") and c["type"].casefold() in notes)))
    top = ranked[0]["score"]
    # Without edition words of its own the folder may be the original: "Warcraft I" is not "Warcraft I: Remastered".
    plain_folder = not EDITION_WORDS.search(normalize(search_term(folder_title)))
    if has_note(folder_title):
        return Decision("review", candidates=ranked, reason=f"The folder name has a note, {notes_text(folder_title)},"
                        " which may mean a remake or a fan version.")
    if top < EDITION:
        return Decision("review", candidates=ranked, reason="No game on IGDB has exactly this name.")
    if top == EDITION and plain_folder:
        return Decision("review", candidates=ranked, reason="Only an edition has this name, and the folder name has"
                        " no edition words: it may be the original.")
    # The folders hold computer games: a console-only namesake (a Game Boy "Heroes of Might and Magic") is no match.
    best = [c for c in ranked if c["score"] == top and c.get("computer") is not False]
    if len(best) > 1:
        # A Flash or jam version ties with the full game ("Toodee and Topdee", 2018 and 2021): the full game wins.
        best = [c for c in best if not c.get("browser_only")] or best
    if len(best) > 1:
        main = [c for c in best if c.get("main_game")]
        best = main if len(main) == 1 else best
    if not best:
        return Decision("review", candidates=ranked, reason="Only console versions have this name.")
    if len(best) > 1:
        return Decision("review", candidates=ranked, reason=f"{len(best)} games have this name.")
    if _shared_front(folder_title, best[0], ranked):
        return Decision("review", candidates=ranked, reason="Only another name of this game matches, and other"
                        " games' names start with the folder name too.")
    return Decision("matched", chosen=best[0], candidates=ranked)


def _shared_front(folder_title: str, chosen: dict[str, Any], ranked: list[dict[str, Any]]) -> bool:
    """Tell whether the folder name may be the shared front of several games' names, so the match is unsure.

    "Indiana Jones and the Last Crusade" is an alternative name of The Action Game only, while The Graphic
    Adventure, a computer game too, starts with it: the folder could be either.
    """
    if score(folder_title, [chosen["name"]]) == chosen["score"]:
        return False
    # Editions, bundles and expansions of the folder's game ("StarCraft II: Trilogy") are no rivals.
    front = normalize(search_term(folder_title)) + " "
    return any(c is not chosen and c["score"] < EDITION and c.get("computer") is not False
               and (c.get("main_game") or (not chosen.get("main_game") and c.get("type") == chosen.get("type")))
               and normalize(c["name"]).startswith(front) for c in ranked)
