# Origin and platform icons (saved for later, not used yet)

Four SVGs the maintainer picked as the look for an origin badge and for platform marks. Nothing in the app loads them
yet, and they are not in the release zip. Each is a single `path` with `fill="currentColor"`, so the page's text
colour sets the colour (a badge keeps its text as the real signal; see "Badge colours" in [../plans.md](../plans.md)).

| File | Looks like | Source set | Size | Licence of the artwork |
| --- | --- | --- | --- | --- |
| `gog.svg` | GOG tile | Material Design Icons `mdi:gog` | 20 | Apache 2.0, but see below |
| `steam.svg` | Steam disc | Material Design Icons `mdi:steam` | 20 | Apache 2.0, but see below |
| `windows-xp.svg` | the old four-pane Windows logo | Simple Icons `simple-icons:windowsxp` | 16 | CC0, trademark remains |
| `apple.svg` | Apple logo (a Mac) | Simple Icons `simple-icons:apple` | 16 | CC0, trademark remains |

## Before using them

- **Licence is not trademark.** Pictogrammers says the brand icons in Material Design Icons are not covered by its
  Apache 2.0 licence, are deprecated and go in v8; they are moving to a separate brand library with the owners'
  permission. Simple Icons releases its artwork as CC0, but the logos stay the owners' trademarks. Fine for a private
  homelab; HOARD is meant to be public, so decide on purpose. Checked in:
  <https://pictogrammers.com/docs/library/mdi/guides/brand-icons/>, <https://pictogrammers.com/docs/general/license/>.
- **Windows** here is the old Windows XP logo. A current one is `simple-icons:windows11` (not saved; check it first).
- **No icon CDN.** The snippets came from a page that uses `<iconify-icon>`, which fetches icons from an outside server
  when the page loads. HOARD pages must not depend on one: serve the SVG files from `hoard/static/` (and add them to
  the "Build the zip" step of `release.yml`).
- **A text badge is the fallback** and always stays: an icon alone is no signal for a colour blind or screen reader user
  (give the SVG `role="img"` and an `aria-label`, or put the name next to it).
- Plan: the origins table (`plans.md`) gets an optional logo per origin; an origin without one shows only its text.
