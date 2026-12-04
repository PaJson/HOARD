# Phone notifications with ntfy

After a scan with news (new games, updates, DLC), HOARD sends one message to an [ntfy](https://ntfy.sh) topic; the ntfy app on the phone shows it. The bell on the page works without any of this.

Two ways, which differ only in the server address:

- **Private** (recommended): the ntfy server bundled in `compose.yaml`, with logins. The phone must reach it: on the LAN, or through Tailscale when away.
- **Public**: the hosted `https://ntfy.sh`. Nothing to run, but anyone who knows the topic name can read it: make it long and random, and consider `HOARD_NTFY_MINIMAL=1` (counts only, never titles).

Not yet tried on the real server: the steps below follow ntfy's documentation (`docs.ntfy.sh`, read 2026-12-03, ntfy v2.38.3).

## Private: the bundled ntfy server

On the server, in HOARD's folder:

1. A folder for ntfy's users, tokens and message cache, owned by the user the containers run as (`HOARD_UID`, `HOARD_GID`):

   ```
   install -d -o 1000 -g 1000 ntfy-data
   ```

2. In `.env`, the address the phone will use (through nginx, step 6), and the profile so that `docker compose up -d` (and `update.sh`) start ntfy too:

   ```
   HOARD_NTFY_BASE_URL=https://optiplex.example.ts.net:8184
   COMPOSE_PROFILES=ntfy
   ```

3. Start it: `docker compose up -d`. It listens on `127.0.0.1:7780` (`HOARD_NTFY_PORT`). Nobody may read or write a topic without a login (`deny-all`).

4. Two users: one HOARD publishes with, one the phone reads with (each command asks for a password):

   ```
   docker compose exec ntfy ntfy user add hoard
   docker compose exec ntfy ntfy access hoard hoard write-only
   docker compose exec ntfy ntfy token add hoard          # prints tk_...
   docker compose exec ntfy ntfy user add phone
   docker compose exec ntfy ntfy access phone hoard read-only
   ```

   The second `hoard` in `ntfy access` is the topic name.

5. In `.env`, then `docker compose up -d` again (HOARD reads its settings at start):

   ```
   HOARD_NTFY_URL=http://ntfy:8080
   HOARD_NTFY_TOPIC=hoard
   HOARD_NTFY_TOKEN=tk_...
   ```

   Test: `docker compose exec hoard python -m hoard.admin test-notify`.

6. nginx: a server block on its own port with HTTPS and the same LAN and Tailscale allow-list as HOARD's, passing everything to `http://127.0.0.1:7780`. The app keeps a long-lived connection open, so allow WebSocket upgrades and long read timeouts:

   ```
   proxy_http_version 1.1;
   proxy_set_header Host $host;
   proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
   proxy_set_header Upgrade $http_upgrade;
   proxy_set_header Connection "upgrade";
   proxy_buffering off;
   proxy_read_timeout 3h;
   ```

7. On the phone: install the ntfy app, add the server (`HOARD_NTFY_BASE_URL`), sign in as `phone` and subscribe to `hoard`.

### iPhone

An iPhone does not wake for a self-hosted server alone: messages arrive, but can be delayed by hours. ntfy can ask ntfy.sh to wake the phone through Apple. That is off here. To turn it on, set `HOARD_NTFY_UPSTREAM=https://ntfy.sh` in `.env` and restart ntfy. Per message, ntfy.sh then gets only the message id and a SHA-256 hash of the topic address, never the text (the phone then fetches the message from your server, so it must still reach it). It does tell ntfy.sh that something happened on that topic, and when. Android needs none of this.

## Public: ntfy.sh

In `.env`:

```
HOARD_NTFY_URL=https://ntfy.sh
HOARD_NTFY_TOPIC=hoard-<long random part>
HOARD_NTFY_MINIMAL=1
```

Make the topic with `python -c "import secrets; print('hoard-' + secrets.token_urlsafe(24))"`, restart HOARD (`docker compose up -d`), test with `test-notify` as above, then subscribe to the topic in the ntfy app.

## An ntfy server you already use

If an ntfy server already sends you other messages (for example Uptime Kuma's server alerts), HOARD can use the same server: one server carries any number of topics. Give HOARD a topic of its own, though:

- The ntfy app sets sound, priority and muting per topic, so server alerts can stay loud while game news stays quiet.
- A token can be limited to one topic, so HOARD cannot write into the alerts and the other tool cannot write into HOARD's topic.
- The other tool's setup does not change.

What to do depends on the server:

- **ntfy.sh**: as in "Public" above, with its own long random topic. Messages carry game titles and version names (Scene release names too); anyone who learns the topic can read them, so `HOARD_NTFY_MINIMAL=1` is worth it.
- **Your own server with logins**: the other tool's token may only reach its own topic, so give HOARD its own user, write access to its topic and a token, as in step 4 of "Private" (prefix the commands with `docker exec -it <ntfy container>` if ntfy runs elsewhere), then set `HOARD_NTFY_URL` to the server's address (without the topic), `HOARD_NTFY_TOPIC` and `HOARD_NTFY_TOKEN`.

In both cases set `HOARD_URL` to HOARD's address as the phone reaches it. A tap on a message opens the Updates page only while the phone is on the LAN or Tailscale; the message itself arrives anywhere.

### Own server or ntfy.sh

| | ntfy.sh | Own server |
| --- | --- | --- |
| Running it | nothing to run | a container, nginx block, users and tokens |
| Who can read | anyone who learns the topic (minimal mode hides titles) | only users with a login |
| Phone away from home | works anywhere | needs Tailscale, or a public address |
| iPhone | instant | delayed by up to hours unless the ntfy.sh relay (`HOARD_NTFY_UPSTREAM`) is on |
| Outside party | ntfy.sh sees every message | none, or ntfy.sh sees only that something happened (relay on) |

Switching later only means changing `.env` and resubscribing in the app; HOARD does not care which it is.

## Settings

| Setting | Meaning |
| --- | --- |
| `HOARD_NTFY_URL` | ntfy server HOARD publishes to; notifications are off when empty |
| `HOARD_NTFY_TOPIC` | the topic |
| `HOARD_NTFY_TOKEN` | access token (`tk_...`) of a user who may write the topic; empty for an open topic |
| `HOARD_NTFY_MINIMAL` | `1`: counts only ("2 new games, 1 update"), never titles |
| `HOARD_NTFY_SKIP` | kinds of new versions not sent, comma-separated: `main`, `update`, `patch`, `dlc`, `crack`, `extra`, `doc`, `requirement`, `installer`, `season`, `episode`. New games, movies and shows are always sent. Unset or empty: `patch,crack,extra,doc,requirement,installer`; `none` sends everything. The bell and the Updates page show every kind either way |
| `HOARD_URL` | HOARD's address as the phone reaches it; a tap on a message opens the Updates page |
| `HOARD_NTFY_BASE_URL`, `HOARD_NTFY_PORT`, `HOARD_NTFY_BIND`, `HOARD_NTFY_DATA`, `HOARD_NTFY_UPSTREAM` | the bundled ntfy server, see above |

What is sent: after each scan with news, one message: a title with the counts and up to 15 lines like `Update: Dead Cells (Dead.Cells.Update.v35-RUNE)`. Missing games and the kinds in `HOARD_NTFY_SKIP` are never sent. When notifications are first turned on, only news from the last day is sent, not the whole history. If ntfy cannot be reached, HOARD tries again after 10 minutes and after the next scan; nothing is lost.
