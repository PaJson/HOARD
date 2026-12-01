"""How titles are compared, shared by the server and the folder agent so both agree on what is the same game."""


def group_key(title: str) -> str:
    """Return what makes two titles the same game: the title without case and without extra spaces."""
    return " ".join(title.split()).casefold()
