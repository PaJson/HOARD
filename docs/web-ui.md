# Web UI, sign-in, downloads

Server-rendered Jinja with a little htmx and `hoard/static/app.js`; no build step. Code: `hoard/web.py`, `hoard/categories.py`, `hoard/templates/`. Static files are linked with a content hash.

## Sign-in

Code: `hoard/admin_auth.py`.

- Nothing is served without signing in (`require_member`, app-wide). Open: `/` (logo, tagline and Sign in only), `/login`, `/logout`, `/health`, `/favicon.ico`, `/static`, `/api/` (bearer tokens). `/docs`, `/redoc`, `/openapi.json` are off.
- Two roles in the cookie `hoard_session` (30 days, HMAC keyed by the password): `admin` (`HOARD_ADMIN_PASSWORD`) and `user` (`HOARD_USER_PASSWORDS`: JSON object name -> password, JSON list, or comma-separated; one per computer). Removing a password signs out that computer only.
- Users browse, download and read Updates. Only the admin sees Review, Admin, folder paths, match state lines, unread marks, and can mark read or change anything.
- A page redirects to `/login?next=`; a POST or htmx request gets 403. A user opening an admin page gets the admin-password form.
- Admin routes use `dependencies=ADMIN`. Tests sign in as admin by default; the `visitor` fixture uses the real check.

## Pages

- Top bar: logo, name, version and tagline; `Start`, and on category pages `Start › Games` (category drop-down). No category menu. Bell, admin panel (Admin, Review, Folders, Downloads; Review, Folders and Downloads show a count: lookups waiting, folder problems, downloads started since the badge was cleared; the Folders count is kept for a minute and dropped at once by any change request), Sign out.
- `/`: one card per category with something in it (Games always) with counts, and a search over all categories (`/?q=`, `web.search_all`, 12 hits each).
- `/games`, `/movies`, `/tv-shows` (key `tv`, pages say "TV Shows"), shared templates: source tabs ("All" first; libraries in their set order), search field applying as you type, Origin / Has / Genre / Sort drop-downs (always present, greyed when empty), Grid/List switch (client side, cookie `hoard_layout`), poster badge switch (cookie `hoard_badges`, off by default, class `no-badges` on `<body>`), counts. Tabs, filters and sort swap only `#browse` with htmx. A-Z column in title order (Å, Ä, Ö after Z; `web.title_order`). Scroll position remembered per address. Below 700 px an ordinary page.
- Count column per category (`Category.count_noun`): releases / versions (and editions) / seasons and episodes. `sort=count`.
- Posters: at most three origin badges (then `+N`) lower right, role labels DLC / UPD / EXTRA lower left.
- Item page: title above the poster; facts beside it (year, genres, developer, publisher; then catalog title, folder name, links, Change; then library and origins); scrolling description; Added / Updated under the poster; Previous / Next and arrow keys following the list you came from; "← Games" goes back in history. Sections (games: Game · DLC · Updates · Extras; Extras sorted by tag) start collapsed; folder rows load one level at a time. Sub-heading per origin when a section has more than one.
- `/updates`: see [updates.md](updates.md).
- `/admin`: libraries table grouped by category, add/edit places with folder picker, rescan, Catalogs, clients, event counts, ntfy settings and test button. Links to `/admin/layouts`, `/admin/rules`, `/admin/folders`. Tokens are made on the command line.
- Folding sections remember their state per page in `localStorage`.

## Dates

A release's date is `created_at`, then `modified_at`, then the item's `first_seen`. "Added" = oldest main release; "Updated" = newest release of any kind. A copied folder gets a new creation date, which is intended.

## Downloads

Code: `hoard/files.py` (`resolve_inside` is the path safety), `hoard/zipstream.py`, `hoard/download_log.py`, `hoard/transfers.py`. Everything is generated while sent, never staged.

- Files: `/dl/{release}/{path}` with HTTP range support (resumable).
- Zips: `/dl/{release}/{folder}` and `/zip/{item}/{role}` (one top folder per release): uncompressed streaming zip with exact Content-Length, 512 KB chunks with CRC32, data descriptors, ZIP64 only when needed. No ranges: a dropped zip starts over. Symlinks skipped; a file that shrinks aborts; empty folders are not stored.
- Verified with a 10.4 GiB zip through nginx. ZIP64 only tested structurally.
- aria2c / wget copy buttons were removed to keep pages plain (`git log -S aria2c`).
- Download log: `/admin/downloads`, written when a download starts, with time, address (last `X-Forwarded-For`, so only right behind the proxy), password name, what and size. Kept `HOARD_DOWNLOADS_KEEP_DAYS` (365; 0 = forever). Delete all for the admin (running ones stay). Clear badge resets the count in the top bar and keeps the log (`settings.downloads_cleared`, the newest cleared id).

- Progress: `hoard/transfers.py` wraps the response and counts bytes as they go out. Running downloads are in memory only; the In progress section (bar, percent, speed over the last 5 s, time left) polls every 2 s and reloads the page when one ends. The row gets `finished_at`, `sent_bytes`, `seconds` at the end: Done, or Stopped at N%. A resume or parallel part (same address, password and computer, within a day) goes on in its row. After a server restart: "End not recorded", and a resume is not followed.
- "Sent" means handed to the connection, so it can run a few MB ahead of the client (network and proxy buffers).

## Branding

`assets/` holds the source pictures (transparent logos, `Background.jpg` unused, IGDB logo). `hoard/static/` has `favicon.ico`, `logo.png`, `apple-touch-icon.png` (dark square on purpose).

## Not verified with a real browser or pointer

Letter column hover, Back/scroll restore, the place form's hints following the Layout drop-down, the review card swap, a real phone.
