# Update events and notifications

Code: `hoard/snapshot.py` (diff), `hoard/events.py`, `hoard/notify.py`. The events API is in [agent-api.md](agent-api.md).

## Events

| Type | When | Notified |
| --- | --- | --- |
| `new_item` | A new key | yes |
| `new_release` | A release whose (folder, origin, label) is new on a known item, so a changed rule is no news | yes |
| `missing` | An item just went missing | no (admin only) |

- A `new_item` event's `release` text says what the title came with: the labels of its main releases (three, then "N more"), or for a show with episode counts "2 seasons · 16 episodes".
- A source's first snapshot is a baseline, as is the first one bringing a category the source never had, and any re-read after a settings change.
- Shows are compared by episode counts per season instead of labels: "New season" (role `season`) or "New episodes" (role `episode`). Renamed folders and deleted episodes are no news.
- An event keeps its folder name as title when its item is purged. The Updates page and ntfy show `events.display_title`: the catalog's name where a library asks for it, else the folder name written as a person would (`Halo- Reach` -> `Halo: Reach`). The events API sends the stored folder name.
- Read events and `missing` events older than `HOARD_EVENTS_KEEP_DAYS` (365; 0 = forever) are deleted with each snapshot; unread news stays.

## Updates page

`/updates`: newest first, folded per day (newest open), a tag per event, 200 per page. Mark all as read (up to the newest shown) and Delete all are the admin's; only the admin sees unread marks and the bell count. When ntfy is set up, every signed-in visitor sees the server and topic (never the token) and a QR code (`notify.subscribe_link`, `ntfy://host/topic`; iOS: type it). On ntfy.sh the topic works like a password, so revisit this if a visitor is not trusted. The QR code has not been scanned with a real phone.

## ntfy

- On with `HOARD_NTFY_URL` and `HOARD_NTFY_TOPIC`. Unsent news goes as one message: title `HOARD: 2 new games, 1 update` (ASCII header), up to 15 lines, `Click` = `HOARD_URL/updates`, optional bearer `HOARD_NTFY_TOKEN`. `HOARD_NTFY_MINIMAL` sends counts only.
- `HOARD_NTFY_SKIP`: roles or tags left out of the phone message (default `extra`; `none` sends all). New titles always go.
- Failures retry after 10 minutes or the next snapshot; events older than a day are marked sent without sending.
- `python -m hoard.admin test-notify`.
- Delivery goes through a small notifier interface so email or webhooks can be added.

Both modes differ only in the server URL (comparison in `deploy/ntfy/README.md`):

- Public ntfy.sh (what the maintainer uses, with a long random topic of HOARD's own). Verified end to end.
- Private: compose profile `ntfy` (`binwiederhier/ntfy:v2.38.3`, `deny-all`, `127.0.0.1:7780`). Never run or verified. For instant iPhone push, ntfy's docs need `upstream-base-url: https://ntfy.sh`; it is set empty on purpose. Web Push needs trusted HTTPS.

Not built: choosing events per source (waits for the store agents), web push from the page.
