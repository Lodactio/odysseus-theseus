# Calendar and Contacts: what to take from mature open-source projects

- **Date:** 2026-12-19
- **Sources** (shallow clones under `/tmp/oss/calendar/`, read only, nothing built or run):
  - `recurring-ical-events`: https://github.com/niccokunzmann/python-recurring-ical-events (now under the PyCalendar org), commit `122bb847344698afd961c89462f936e0d0b0853e`. LGPL-3.0-or-later. **Code portable: yes.** Best used as a PyPI dependency.
  - `icalendar`: https://github.com/collective/icalendar (moved to https://github.com/PyCalendar/icalendar), commit `6764f519c2f5b49057d867639de7031e01e106e1`, release line 7.x. BSD-2-Clause. **Code portable: yes.** Already a Theseus dependency, unpinned.
  - `caldav` (python-caldav): https://github.com/python-caldav/caldav, commit `3f75271670cebe1358edddb1f04124f16c45c8eb`, release line 3.7. Dual GPL-3.0-or-later or Apache-2.0. **Code portable: yes.** Already a Theseus dependency, unpinned.
  - `vdirsyncer`: https://github.com/pimutils/vdirsyncer, commit `f8328610e458fbcdb92e20c14412911afc1d974c`. BSD-3-Clause. **Code portable: yes.** We take the sync algorithm, not the package.
  - `khard`: https://github.com/lucc/khard, commit `b33349c62d267f06eca07bb7bd03d07006b44ed9`. GPL-3.0. **Code portable: yes** (GPL-3 into AGPL-3). We take the vCard editing pattern.
  - Nextcloud `calendar-js`: https://github.com/nextcloud/calendar-js, commit `e217638d3b13a5e668b476cceb00510ecbf2afed`. AGPL-3.0. **Code portable: yes.** We take the recurrence-exception semantics, not the library.
  - Thunderbird calendar (from `releases-comm-central`): https://github.com/mozilla/releases-comm-central, sparse checkout of `calendar/base/modules/utils`, commit `335a3ed01f2608632292d7da08aa10c3a2eeba7a`. MPL-2.0. **Code portable: yes**, file-level, keeping the MPL header. In practice we take only the iTIP ideas, because the code is XPCOM-bound.
  - Looked at but not cloned: `vobject` (Apache-2.0, 0.9.9 released 2025, in maintenance mode), Schedule-X (MIT core, paid drag-and-drop plugin), FullCalendar (MIT standard, commercial premium), Radicale (GPL-3), Cal.com (AGPL core plus a commercial `ee` tree).
- **Theseus base commit:** `ed0bce8`.
- **Status:** research only. Each proposal needs an entry in `docs/theseus/decisions/` before implementation.

---

## Summary

The calendar stack already uses the right libraries (`icalendar`, `caldav`, `dateutil`). The problem is what sits on top of them. Calendar data is flattened into a few columns of one SQL row, keyed by UID alone. Everything RFC 5545 carries beyond those columns is discarded on pull, and it is then **overwritten on the server** when the event is pushed back. That includes overrides (`RECURRENCE-ID`), `EXDATE`, `VALARM`, attendees, organizer, categories and `X-` properties.

Recurrence editing is series-only. Dragging, resizing or editing one occurrence in the UI rewrites the whole series (details in finding C3). Contacts have the same flattening problem with vCards: a CardDAV edit rebuilds the card from five fields and PUTs it over the original.

The fix is the same in both areas, and every mature client below does it:

1. **Keep the raw object** (the iCalendar resource or the vCard) as the source of truth for synced items.
2. **Edit it in place**, touching only the properties the user changed.
3. **Expand recurrences with a library that understands overrides** (`recurring-ical-events`).
4. **Write back with `If-Match` against the ETag stored at sync time**, so a concurrent phone edit becomes a conflict instead of a silent loss (vdirsyncer's model).

---

## Where Theseus stands today

| Sub-feature | Today's implementation | Verdict |
|---|---|---|
| Event data model | `CalendarEvent` (`core/database.py:2662-2700`). `uid` is the **global primary key** (`:2666`). Flat columns: summary, description, location, dtstart, dtend, rrule and a JSON list of exdates. No `RECURRENCE-ID`, `SEQUENCE`, `DTSTAMP`, `ATTENDEE`, `ORGANIZER`, `VALARM` or raw ICS. | **Weak.** A UID shared by two calendars (yours and a shared one, or two users on one server) cannot be stored twice. `_find_existing_event` (`src/caldav_sync.py:168-185`) admits the collision "fails the PK insert", which rolls back that calendar's whole sync. |
| CalDAV pull | `_sync_blocking` (`src/caldav_sync.py:393-617`) runs `date_search` over a fixed window of -90/+365 days (`:41-42`, `:486`), then copies a few fields per `VEVENT`. | **Buggy.** (1) An object holding a master plus `RECURRENCE-ID` overrides has every `VEVENT` written into the *same* row (`:499-588`). The last one wins, so an override with no `RRULE` clears the series rule. (2) `EXDATE` and `VALARM` are never read. (3) A missing UID gets a new `uuid4` on every sync (`:502`). (4) `date_search` is deprecated and slated for removal in caldav 4.0 (`caldav/collection.py:1806-1808` in the clone), while `requirements.txt:51` leaves `caldav` unpinned. (5) There is no ctag or sync-token, so every sync downloads the whole window. |
| CalDAV write-back | `push_event` (`src/caldav_writeback.py:119-194`) rebuilds a one-`VEVENT` calendar from the row (`build_event_ical`, `:32-85`), sets `existing.data = ical` and calls `save()` (`:176-177`). | **Data loss.** The rebuilt object overwrites attendees, alarms, overrides, categories, `TRANSP`/`CLASS` and `X-` properties on the server. The stored `remote_etag` is never used as a precondition. `event_by_uid` re-fetches the object just before the write (`:159`), so a phone edit made since the last pull is silently overwritten. A timed event is written as UTC (`:60-63`) even when `tzid` is known, so a recurring event written back loses its zone and shifts by an hour across DST for every other client. |
| Recurrence expansion | `_expand_rrule` (`routes/calendar_routes.py:888-1012`) uses `dateutil.rrulestr`. It expands in the source zone only when `is_utc` and `tzid` are both set (`:875-885`). Exdates are matched by minute-string keys (`:981-987`). The cap is 1000 (`:850`). | **Fragile.** No `RDATE`, no overrides, and no `THISANDFUTURE`. The `UNTIL=...Z` regex hack (`:913-925`) exists because naive UTC storage fights `dateutil`. |
| Editing one occurrence | The frontend sends the compound uid `base::date` (`static/js/calendar.js:289-319`). The server resolves it to the base row and overwrites the series' `dtstart`/`dtend` (`routes/calendar_routes.py:1546-1607`). | **Real bug** (finding C3). A drag in week view (`calendar.js:1842`) or month view (`:2994`), or a form edit (`:3798`), on one occurrence moves the series anchor. A resize (`:1900`) gives the series a duration that runs from the original start to the occurrence's end, which can be weeks. Only *delete* has an occurrence scope (`calendar_routes.py:1609-1636`). |
| Timezones | The UI sends a fixed offset (`calendar.js:3764`, `_tzOffset`). `create_event` stores UTC with `is_utc=True` and **no `tzid`** (`routes/calendar_routes.py:1499-1510`). Agent and email-invite paths also send ISO offsets without a TZID (`routes/email/email_pollers.py:166-171`). | **Bug.** A weekly event created at 09:00 local is expanded in UTC, so it shows at 08:00 or 10:00 after a DST change. Only imported and synced events keep their zone. |
| ICS import | `import_ics` (`routes/calendar_routes.py:1706-1859`). Gives each `VEVENT` a fresh uuid (`:1750`) and dedupes by summary plus dtstart (`:1766-1774`). | **Weak.** Override `VEVENT`s are imported as extra standalone events *and* the master still expands over them, so overrides appear twice. `EXDATE` and `VALARM` are dropped. Re-importing an edited event duplicates it. |
| ICS export | Hand-written `lines.append` (`routes/calendar_routes.py:1861-1917`). | **Non-conformant.** There is no `DTSTAMP` (required by RFC 5545), no line folding at 75 octets, no `EXDATE`, no `TZID`/`VTIMEZONE` and no `VALARM`, even though `icalendar` is already imported in the same file. |
| Email invitations (iMIP) | `apply_invitation` (`src/email_calendar_import.py:50-194`). Identity is a hash of owner, **From-header sender**, UID and recurrence-id. Ordering uses SEQUENCE then DTSTAMP, and a cancellation wins ties. The event is created with a derived uuid5 UID (`:168-170`). | **Careful but incomplete.** Ordering and tombstones are good. Gaps: no REPLY (accept, decline, tentative) is ever sent; an update sent from a different address than the original creates a second event, because the organizer and `SENT-BY` are not used; the uuid5 UID means a CalDAV server that also auto-adds the invite holds two copies; `THISANDFUTURE` is rejected (`:76-77`). |
| Reminders | Stored as Note todos matched to events by title plus due time (spec `calendar-tasks-notes.md:327`, `:339`). `VALARM` is ignored on pull, import and export. | **By design, but lossy.** Phone alarms never reach Theseus, and Theseus alarms never reach the phone. |
| Contacts storage | A JSON file, `data/contacts.json` (`routes/contacts/contacts_routes.py:126-148`), or one **instance-global** CardDAV account taken from settings or env (`:54-66`). All routes are `require_admin` (`:919`, `:925`). | **Weak.** No per-user address books (calendar has per-user multi-account, contacts does not). Non-admin users get no compose autocomplete at all. |
| vCard parsing | Hand-written line parser (`routes/contacts/contacts_routes.py:175-225`). | **Fragile.** It matches property names case-sensitively, keeps only the last `ADR`, ignores vCard 2.1 `QUOTED-PRINTABLE`/`CHARSET`, keeps the `tel:` prefix of `TEL;VALUE=uri`, and drops `ORG`, `NOTE`, `BDAY`, `PHOTO` and the `TYPE` labels. |
| CardDAV write | `_update_contact` rebuilds the card from name, emails, phones and address, then PUTs it (`:802-858`). There is no `If-Match`. The REPORT path fetches each card's etag and throws it away (`:362-420`). | **Data loss.** Editing a phone contact's email in Theseus wipes its photo, organisation, birthday, notes, other addresses and type labels on the server. Import PUTs with no `If-None-Match` (`:657-667`), so an import overwrites any existing card with the same UID. |
| Dedupe and merge | Import skips a contact when one of its emails already exists (local only, `:603-622`). There is no merge. | **Missing.** |
| Autocomplete | `/api/contacts/search` does a substring match over the cached list and returns the first 10 in list order (`:924-940`). The frontend lives in `static/js/document/ui/email/recipients.js:18-60`. | **Basic.** No ranking (prefix vs substring, how often or how recently emailed), no diacritic folding, no collected-address source, and admin-only. |

---

## Reference projects

**recurring-ical-events (LGPL-3.0+, PyPI).** This is the standard Python answer to "give me the occurrences of this VCALENDAR between A and B". It groups components by UID and treats `RECURRENCE-ID` components as modifications of the master (`recurring_ical_events/series/rrule.py:320-352`). It handles `RANGE=THISANDFUTURE` (`:339-340`, `:376-397`), `EXDATE` and `RDATE`, including period `RDATE`s (`:88-146`), and SEQUENCE-based suppression of stale overrides (`:469-499`). It mixes floating, dated and zoned values (`make_all_dates_comparable`, `:225-251`), normalises `X-WR-TIMEZONE` through `x_wr_timezone` (`__init__.py:22`, `:91`), and computes `VALARM` occurrences (`series/alarm.py`). It also offers pagination (`pages.py`), which is what an API with a result cap needs. It replaces `_expand_rrule` and fixes the override and exdate problems at the same time. LGPL used as an unmodified dependency is fine under AGPL.

**icalendar 7.x (BSD-2).** Already installed, and much richer than the way Theseus uses it. It has typed accessors (`Event.start`, `.end` and `.duration` in `cal/event.py:331-397`) and alarm computation (`alarms.py:189`, the RFC 9074 `Alarms` class). It can add missing `VTIMEZONE`s on export (`cal/calendar.py:261-330`, `add_missing_timezones`). It maps Windows zone names to Olson (`timezone/windows_to_olson.py`, generated from CLDR) and can resolve a custom `VTIMEZONE` to an equivalent IANA id (`timezone/equivalent_timezone_ids.py`, `cal/timezone.py:167`). Serialising through it gives correct folding and escaping for free.

**python-caldav 3.x (GPL-3+ or Apache-2.0).** Already installed. The current API is `search()`, `get_event_by_uid()` and `get_objects_by_sync_token()`. The last runs an RFC 6578 sync-collection and falls back to a full listing when the server has no sync-token support (`caldav/collection.py:2852-2880`). `save()` now sends `If-Match` from a cached ETag and raises `ETagMismatchError` on 412 (`calendarobjectresource.py:1823-1870`). Its `precondition="etag"` mode is documented as the right choice for sync clients. Its `increase_seqno` default bumps `SEQUENCE` on every save, which a sync client must turn off for non-organizer edits. It also has RFC 6764 discovery for both CalDAV and CardDAV (`caldav/discovery.py`), including a same-domain check on well-known redirects (`:316`).

**vdirsyncer (BSD-3).** The reference for two-way sync between a local store and a DAV collection. It keeps a status table per item with `href`, `etag` and a **content hash** for each side (`vdirsyncer/sync/status.py:134-170`). A 3-way decision table (`vdirsyncer/sync/__init__.py:303-345`) turns "changed here / changed there / deleted" into Upload, Update, Delete or ResolveConflict. An item counts as changed only when the ETag changed *and* the normalised hash changed (`:78-89`). The hash ignores volatile properties such as `PRODID` and `X-WR-CALNAME` and strips `VTIMEZONE`s (`vdirsyncer/vobject.py:10-30`, `:108-134`). Conflicts are either an error or a policy ("a wins", "b wins", or a callable, `:138-145`, `:262-301`). Writes use `If-None-Match: *` for a create and `If-Match: <etag>` for an update or delete (`storage/dav.py:558-609`). `repair.py:45-70` is a small, clear UID-repair routine: missing UID, duplicate UID, unsafe UID.

**khard (GPL-3).** A CLI address book. It matters here because of `VCardWrapper` (`khard/contacts.py:76-230`). It wraps a parsed `vobject` vCard and edits it **in place**: it deletes and re-adds only the properties being changed (`_delete_vcard_object`, `:172`) and keeps everything else, including `TYPE` labels and Apple `X-ABLabel` groups (`:225-400`). Merge is a two-pane edit of source and target followed by a write and an optional delete of the source (`khard/khard.py:86-127`). This is the pattern Theseus's CardDAV edit is missing.

**Nextcloud calendar-js (AGPL-3).** This is the event model behind Nextcloud Calendar, and the best reference for **what "edit this occurrence" and "edit this and future" should do to the data**. `createRecurrenceException(thisAndAllFuture)` (`src/components/root/abstractRecurringComponent.js:514-604`) handles both. For one occurrence, it adds a `RECURRENCE-ID` component and strips its `RRULE`, `RDATE` and `EXDATE`. For "this and future", it deliberately avoids `RANGE=THISANDFUTURE` because servers and clients support it poorly (the comment at `:522-537`). Instead it sets `UNTIL` on the old series to the occurrence time minus one second and forks a new UID, linked with `RELATED-TO;RELTYPE=SIBLING`. `removeThisOccurrence` (`:618+`) is the delete counterpart. `src/parsers/repairsteps/icalendar/` lists real-world ICS defects worth handling on import: missing UID, missing `VALUE=DATE`, multiple `VCALENDAR` blocks, empty `TRIGGER`, invalid `CREATED`, and Unicode non-characters.

**Thunderbird calendar (MPL-2.0).** The reference for iMIP over email. `calItipUtils.sys.mjs` compares revisions by SEQUENCE and then DTSTAMP (`:119-170`); Theseus already does this. It matches a reply or update to attendees **by the attendee address or its `SENT-BY`** (`getAttendeesBySender`, `:1535-1555`), not only by the From header. When an update arrives, it keeps the user's own data on the existing item: alarms, categories and the chosen identity (`updateItem`/`updateUserData`, `:1620-1660`). It stores the received SEQUENCE and DTSTAMP separately (`X-MOZ-RECEIVED-SEQUENCE`, `:52-100`), so local edits do not confuse ordering. It also sends REPLY, DECLINECOUNTER and similar messages (`sendMessage`, `:1712`).

---

## Pattern map

### C1. Synced objects are flattened, then overwritten on write-back

*Theseus:* `src/caldav_sync.py:499-588` keeps nine fields. `src/caldav_writeback.py:32-85` and `:174-177` rebuild the object and PUT it over the original.

*Reference:* vdirsyncer stores and syncs whole items, and its `Item` is the raw text with a hash (`vdirsyncer/vobject.py:108-134`). khard edits the parsed component in place (`khard/contacts.py:172`). calendar-js mutates the parsed component tree and serialises the whole root.

*Recommendation (copy the idea; libraries already present):* Add `ical_raw` (Text) to `CalendarEvent`, or better, a separate `calendar_objects` table keyed by `(calendar_id, href)` holding `raw`, `etag` and `hash`. Rows in `calendar_events` then become a *derived index* for listing and search. Write-back does five things:

1. Parse the stored raw object with `icalendar`.
2. Locate the master, or the override for the edited `RECURRENCE-ID`.
3. Set only the changed properties (`SUMMARY`, `DTSTART` with its `TZID`, and so on).
4. Bump `SEQUENCE` and `DTSTAMP` only when the user is the organizer (or there is no organizer).
5. PUT with `If-Match: <stored etag>`.

Locally created events get a raw object generated by `icalendar` on first save, so there is one code path. This single change closes the attendee, alarm, override and categories loss, and the UTC-only write.

### C2. The UID is the global primary key

*Theseus:* `core/database.py:2666`. Workarounds are scattered: `_stable_cal_id` (`src/caldav_sync.py:145`), the fresh uuid on import (`routes/calendar_routes.py:1744-1750`), and the uuid5 UID for invites (`src/email_calendar_import.py:168-170`).

*Reference:* vdirsyncer identifies an item by `ident` (its UID) *within one status table per collection pair* (`status.py:134-144`, with unique indexes on href per side). In CalDAV a UID is unique only per calendar collection (RFC 4791 §4.1).

*Recommendation (idea):* Use a surrogate primary key (`id`) with a unique `(calendar_id, uid, recurrence_id)`. Keep the real UID from the source. The email-invitation identity hash then stops needing to invent UIDs, and the CalDAV server sees the organizer's UID, so it can de-duplicate against its own scheduling inbox. This needs a migration, because the compound `uid::date` occurrence ids in URLs must keep resolving.

### C3. Occurrence edits rewrite the series (live bug)

*Theseus:* the PUT path at `routes/calendar_routes.py:1546-1607` resolves `base::date` to the base row and assigns the new `dtstart`/`dtend` to the series. The callers are `static/js/calendar.js:1842`, `:1900`, `:2994` and `:3798`.

*Reference:* calendar-js `createRecurrenceException` (`abstractRecurringComponent.js:514-604`) and `forkItem(recurrenceId, startDiff)` (`src/recurrence/recurrenceManager.js:871-887`).

*Recommendation (port the semantics; the code is AGPL and portable, but it is JS over ical.js, so re-implement it in Python):* Add a `scope` parameter to `PUT /events/{uid}`: `occurrence | following | series`. For moves of a recurring occurrence, the default must be `occurrence`, not `series`.

- **`occurrence`** writes an override `VEVENT` with `RECURRENCE-ID` equal to the original occurrence start. In the derived index it becomes an override row.
- **`following`** sets `UNTIL` on the old series to `RECURRENCE-ID - 1s` and creates a new series with a new UID and a `RELATED-TO;RELTYPE=SIBLING` link, as calendar-js does at `:539-578`.
- **`series`** applies the *delta* to the series. It does not apply the occurrence's absolute times: a move of +1 day moves `DTSTART` +1 day.

The frontend already has a "This event only / All events" chooser for delete (`calendar.js:539-578`). Reusing it for move, resize and edit is a behaviour change to an existing dialog rather than a layout change, but **flag it for owner sign-off**.

### C4. Expansion ignores overrides, RDATE and EXDATE from sources

*Theseus:* `_expand_rrule` (`routes/calendar_routes.py:888-1012`), the exdate JSON (`:853-872`), and the `UNTIL` regex hack (`:913-925`).

*Reference:* `recurring_ical_events.of(cal).between(start, end)` (`query.py:237`), with modifications handled at `series/rrule.py:320-499`.

*Recommendation (adopt the library):* Add `recurring-ical-events` to `requirements.txt`. For each recurring object in the window, build the VCALENDAR from its stored raw object (C1) and expand it with the library. Each occurrence's `RECURRENCE-ID` becomes the stable occurrence key, replacing the minute-string keys. Keep the current cap, but read it from settings, and use the library's pagination (`pages.py`) to mark truncation. Cache parsed objects per `(object id, etag)`, because parsing on every `/events` call is the main performance risk. Without C1, an interim version can synthesise the VCALENDAR from the row plus override rows.

### C5. Timezone is lost for UI-, agent- and invite-created events (live bug)

*Theseus:* `calendar.js:3764` sends only an offset. `create_event` never sets `tzid` (`routes/calendar_routes.py:1499-1510`). The invite path sends `isoformat()` with an offset (`email_pollers.py:166-171`). `_source_zone` (`:875-885`) then expands in UTC.

*Reference:* RFC 5545 stores wall time plus `TZID`. recurring-ical-events expands in the event's own zone (`series/rrule.py:225-290`). icalendar resolves Windows and custom zones (`windows_to_olson.py`, `equivalent_timezone_ids.py`).

*Recommendation (idea, small):* Send `tzid: Intl.DateTimeFormat().resolvedOptions().timeZone` (already computed at `calendar.js:2521`) with create and update requests, and store it. In the invite path, pass `_source_tzid(start_value)`. Longer term (with C1), keep `DTSTART;TZID=` in the raw object and treat the UTC columns purely as an index. This fixes the DST drift of recurring events with no schema change.

### C6. Pull is a full window re-download with no change detection

*Theseus:* `date_search` over -90/+365 days on every sync (`src/caldav_sync.py:41-42`, `:486`). The window prune is guarded against parse failures (`:594-613`).

*Reference:* `Calendar.get_objects_by_sync_token()` (`caldav/collection.py:2852-2880`), with a transparent fallback. vdirsyncer's `prepare_new_status` lists `(href, etag)` and fetches only changed hrefs with multiget (`sync/__init__.py:45-76`, `storage/dav.py:657+`, `:770-777`).

*Recommendation (adopt the library API, copy the vdirsyncer idea):* Store `sync_token` (and the ctag as a fallback) on `CalendarCal`. With a token, `get_objects_by_sync_token(token, load_objects=True)` returns only changes and deletions, so the time-window prune and its false-delete guards become unnecessary. Without one, do an etag listing plus multiget of the changed hrefs. Pin `caldav>=3.5,<4` now and move off `date_search`/`event_by_uid` (both deprecated; `collection.py:1806-1808`, `:2606`). The lookback and lookahead windows should become settings (see Rule note).

### C7. Conflicts are resolved by "local pending always wins"

*Theseus:* a pending row skips remote changes (`src/caldav_sync.py:543-545`), and write-back overwrites using a freshly fetched etag (`caldav_writeback.py:157-177`).

*Reference:* vdirsyncer's 3-way table (`sync/__init__.py:303-345`), conflict policies (`:138-145`), the hash that ignores volatile properties (`vobject.py:10-30`), and `If-Match` writes (`storage/dav.py:558-609`). python-caldav's `save(precondition="etag", increase_seqno=False)` (`calendarobjectresource.py:1823-1870`).

*Recommendation (port the idea; the vdirsyncer code is BSD and could be copied, but its storage abstraction is heavier than we need):* On push, send `If-Match: remote_etag` from the last pull. On a 412, fetch the server copy and compare normalised hashes. If only one side changed, take that side. If both changed, apply a per-account policy: `remote wins` (safe default), `local wins`, or `keep both` (the remote copy stays, and the local edit is re-created under a new UID and flagged). Record conflicts where the UI can show them, instead of leaving them only in logs (spec `calendar-tasks-notes.md:300` already notes that write-back failures are "mostly visible through logs").

### C8. ICS import and export are hand-rolled

*Theseus:* `routes/calendar_routes.py:1706-1917`.

*Reference:* icalendar serialisation plus `add_missing_timezones` (`cal/calendar.py:311`). The calendar-js repair steps (`src/parsers/repairsteps/icalendar/*`). vdirsyncer `repair_item` (`repair.py:45-70`).

*Recommendation (adopt the library, copy the repair ideas):* Build the export with `icalendar.Calendar` and `Event`. Include `DTSTAMP`, `SEQUENCE`, `TZID` with `VTIMEZONE`, `EXDATE`, `VALARM` (from the reminder note's minutes) and `CATEGORIES` (from `event_type`). On import, group components by UID. Store the master and its overrides together, which requires C2 or C4. Dedupe by `(calendar, UID, RECURRENCE-ID)`, and update the stored event when the imported `SEQUENCE`/`DTSTAMP` is newer, instead of matching on summary plus dtstart. Apply the repair steps before parsing.

### C9. iMIP: no replies, sender-only matching

*Theseus:* `src/email_calendar_import.py:50-194`. Unsupported methods are ignored (`:95-97`).

*Reference:* Thunderbird `getAttendeesBySender` (`calItipUtils.sys.mjs:1535-1555`), `updateUserData` (`:1627-1652`), sequence and stamp comparison (`:52-170`). python-caldav `accept_invite`/`decline_invite` (`calendarobjectresource.py:859-900`) cover the server-side RFC 6638 path for accounts whose server does scheduling.

*Recommendation (idea; the MPL code is not worth porting because it is XPCOM):*

1. Accept an update when the sender matches the stored `ORGANIZER` or its `SENT-BY`, as well as the From header. Keep the security property that an untrusted UID cannot address an arbitrary event, by scoping lookups to the owner and to invitations already received.
2. Add RSVP. Build a `METHOD:REPLY` VCALENDAR with only the user's `ATTENDEE;PARTSTAT=...`, the same UID, `RECURRENCE-ID` and `SEQUENCE`, and send it through the existing SMTP path to the `ORGANIZER`. This needs UI: Accept, Tentative and Decline buttons on the email reader and the event. **Needs owner sign-off.**
3. Process incoming `REPLY` to update attendee `PARTSTAT` on events the user organises.
4. When an update arrives, keep the user's reminder and colour (Thunderbird's `updateUserData`).
5. Handle `THISANDFUTURE` with the C3 fork, instead of raising.

### C10. VALARM is invisible

*Theseus:* reminders are Note todos matched by title (spec `calendar-tasks-notes.md:327`, `:339`).

*Reference:* icalendar `Alarms` (`alarms.py:189`). recurring-ical-events alarm series (`series/alarm.py`).

*Recommendation (idea):* Keep Notes as the delivery mechanism, as the spec's policy requires. On pull and import, read the first `DISPLAY`/`AUDIO` `VALARM` with a relative trigger into `reminder_minutes`. On push and export, write one `VALARM` with `TRIGGER:-PT{n}M`. Link the reminder Note to the event by event id instead of by title (spec `:339` already calls title matching "compatibility-sensitive"). With C1 in place, alarms the user did not touch round-trip untouched.

### K1. CardDAV edits destroy unknown vCard data (live bug)

*Theseus:* `_build_vcard` (`routes/contacts/contacts_routes.py:243-288`) is used by `_update_contact` (`:833-858`). The etag is discarded at `:401-412`.

*Reference:* khard `VCardWrapper` in-place editing (`khard/contacts.py:76-230`). vdirsyncer `If-Match` (`storage/dav.py:558-609`).

*Recommendation (adopt a library, copy the khard pattern):* Keep `raw` and `etag` per card, as in C1. On edit, parse the stored raw card, replace only `FN`/`N`, the `EMAIL` set, the `TEL` set and the first `ADR` (keeping each existing property's `TYPE`/`PREF` parameters where its value is unchanged), serialise, and PUT with `If-Match`. Create with `If-None-Match: *`; import must use it too, so it never overwrites by UID.

Library choice: **`vobject`** (Apache-2.0) is what khard and Radicale use, but it is in maintenance mode (0.9.9, 2025). The alternative is to write vCard handling on top of `icalendar`'s content-line parser, because the vCard 3 and 4 syntax is the same content-line format; icalendar's parser files mention vCard, but full vCard support was not confirmed. **Recommend `vobject` for now**, isolated behind one module so it can be swapped.

### K2. Contacts are instance-global and admin-only

*Theseus:* `_get_carddav_config` (`contacts_routes.py:54-66`), JSON storage (`:126-148`) and `require_admin` on every route (`:919-1100`).

*Reference:* calendar already does per-user multi-account (`src/caldav_sync.py:712-800`). python-caldav RFC 6764 discovery covers `carddav` too (`caldav/discovery.py:180-345`).

*Recommendation (idea):* Model contacts like calendars: a `contact_books` table (owner, source local or carddav, account_id, sync_token) and a `contacts` table (book_id, uid, raw vCard, etag, plus derived name, emails, phones and a search key). Reuse the per-user account prefs pattern and the `validate_caldav_url` hardening. Migrate `data/contacts.json` once. Sync the same way as C6 and C7. CardDAV supports sync-collection too, and vdirsyncer handles both with one algorithm.

### K3. Autocomplete is unranked and admin-only

*Theseus:* `contacts_routes.py:924-940` and `recipients.js:18-60`.

*Reference:* Thunderbird ranks suggestions by a per-card popularity counter and keeps a "Collected Addresses" book filled from sent mail. This is from product knowledge; the mailnews sources were not cloned for this review.

*Recommendation (idea):* Make `/api/contacts/search` owner-scoped and available to every authenticated user. Rank in this order: exact email, then a prefix of any word in the name or of the email local part, then a substring. Break ties by how often and how recently the user sent to the address. Record recipients on send in a small `contact_usage(owner, email, count, last_used)` table. Normalise with `unicodedata` NFKD and casefold. Return contacts and collected addresses together, with the collected ones marked. The result limit should be a request parameter with a default, not a fixed 10.

### K4. No dedupe or merge

*Reference:* khard's merge is interactive, editing both cards side by side (`khard/khard.py:86-127`). vdirsyncer's `repair_item` handles duplicate UIDs (`repair.py:45-70`).

*Recommendation (idea):* Find duplicates by a normalised email match or by a normalised phone (E.164 via `phonenumbers`, Apache-2.0, if it is adopted). Fall back to a normalised name match, shown only as a suggestion. Merge takes the union of emails, phones and addresses and keeps the target's other properties, as in K1. On CardDAV, delete the source card with `If-Match`. **The UI needs owner sign-off.**

---

## Ranked recommendations

1. **Send and store `tzid` for UI-, agent- and invite-created events (C5).**
   Effort S. Risk low: the expansion path already honours `tzid` when `is_utc` is set.
   License: idea only.
   Touches `static/js/calendar.js` (create and update payloads), `routes/calendar_routes.py` (`EventCreate`/`EventUpdate` and `create_event`), `routes/email/email_pollers.py:166-171`, and `src/tool_implementations.py` (`do_manage_calendar`).
   Fixes DST drift of every recurring event Theseus creates.

2. **Stop occurrence edits from rewriting the series (C3, minimum version).**
   Effort S for an interim guard, M for real overrides. Risk medium.
   License: idea, from calendar-js (AGPL, so porting is allowed).
   Interim guard: when the uid is compound and the payload changes times, apply the *delta* to the series instead of absolute times, and require an explicit `scope=series`. Then add `scope=occurrence`, storing an override row.
   Touches `routes/calendar_routes.py:1546-1607`, `static/js/calendar.js:289-319`, `:1842`, `:1900`, `:2994`, `:3798`. The chooser dialog **needs owner sign-off**.

3. **Make write-back non-destructive and conditional (C1 and C7).**
   Effort M. Risk medium: it needs a schema addition and careful tests against Radicale and Nextcloud fixtures.
   License: libraries already present; the idea comes from vdirsyncer (BSD) and khard (GPL-3).
   Store the raw object and the etag at pull. Patch it in place on push, with `If-Match`, and use `save(precondition="etag", increase_seqno=False)` for non-organizer edits. Handle 412 with a conflict policy.
   Touches `core/database.py`, `src/caldav_sync.py`, `src/caldav_writeback.py`, and `routes/calendar_routes.py` (import/export/update).

4. **CardDAV edit in place with `If-Match`, and `If-None-Match` on import (K1).**
   Effort S–M. Risk low.
   License: `vobject` (Apache-2.0) as a dependency; the khard pattern as an idea.
   Touches `routes/contacts/contacts_routes.py:151-288`, `:362-420`, `:595-680` and `:802-858`. Fixes the loss of photos and organisations on edit.

5. **Adopt `recurring-ical-events` for expansion, and group overrides on pull and import (C4, C8 import half).**
   Effort M. Risk medium (performance; cache by etag).
   License: LGPL-3.0+ dependency.
   Touches `routes/calendar_routes.py:850-1012`, `:1706-1859`, `src/caldav_sync.py:499-588`, and the `CalendarEvent` override rows. Fixes overrides being lost on sync and duplicated on import, and `EXDATE` being dropped.

6. **Pin `caldav` and move to `search` / `get_event_by_uid` / `get_objects_by_sync_token` (C6).**
   Effort S for the pin and renames, M for sync-token incremental sync. Risk low.
   License: dependency.
   Touches `requirements.txt:43-51`, `src/caldav_sync.py:474-490`, `src/caldav_writeback.py:144`, `:159`, and `CalendarCal`. Prevents breakage on caldav 4.0 and cuts sync traffic.

7. **Rebuild ICS export on `icalendar` (C8 export half).**
   Effort S. Risk low.
   License: BSD dependency already present.
   Touches `routes/calendar_routes.py:1861-1917`. Gains `DTSTAMP`, folding, `TZID`/`VTIMEZONE`, `EXDATE` and `VALARM`.

8. **Owner-scoped, ranked autocomplete with collected recipients (K3).**
   Effort M. Risk low; it does touch the auth gate, so the security review must confirm owner scoping.
   License: idea.
   Touches `routes/contacts/contacts_routes.py:924-940`, the send path in `routes/email/`, a new small table in `core/database.py`, and `static/js/document/ui/email/recipients.js` (behaviour only, no layout).

9. **Surrogate primary key for events, keeping the source UID (C2).**
   Effort M–L (migration). Risk high.
   License: idea.
   Unblocks shared calendars across users, real UIDs for invites, and clean override rows. Touches `core/database.py`, every `CalendarEvent.uid` lookup in `routes/calendar_routes.py`, `src/caldav_*.py`, `src/email_calendar_import.py`, and the agent tools. Schedule it together with #3 so the migration happens once.

10. **Two-way VALARM mapping onto the Note reminder (C10).**
    Effort S–M. Risk low.
    License: idea, using icalendar `Alarms`.
    Touches `routes/calendar_routes.py` (reminder helpers, import/export), `src/caldav_sync.py` and `src/caldav_writeback.py`. Also replace title matching with an event-id link.

11. **Per-user contact books with CardDAV sync (K2), then dedupe and merge (K4).**
    Effort L. Risk medium.
    License: idea (vdirsyncer and khard).
    Touches `routes/contacts/*`, `core/database.py`, `scripts/odysseus-contacts`, the settings integration forms (`static/js/settings/integrations/forms/carddav.js`), and the agent contact tools. The merge UI **needs owner sign-off**.

12. **iMIP REPLY (RSVP), REPLY processing and organizer/`SENT-BY` matching (C9).**
    Effort M–L. Risk medium: sending mail on the user's behalf needs explicit user action and must never be automatic.
    License: idea (Thunderbird, MPL).
    Touches `src/email_calendar_import.py`, `routes/email/email_pollers.py`, and the email reader UI (**needs owner sign-off**).

**Rule note (no hardcoded limits).** Several existing constants should become settings when touched:

- the sync window (`src/caldav_sync.py:41-42`);
- the RRULE expansion cap (`routes/calendar_routes.py:850`);
- the contacts cache TTL, failure backoff and CardDAV timeouts (`routes/contacts/contacts_routes.py:291-293`);
- the autocomplete result limit (`:940`).

None of these is model- or hardware-dependent in the LLM sense, but timeouts against remote servers fall under the project's spirit. Recommendations 3, 6 and 8 should expose them through settings rather than introduce new literals. `_EVENT_PARSE_MAX_TOKENS = 512` (`routes/calendar_routes.py:31`) is a model token cap and **does** violate the rule. It is outside this research's scope, but it is flagged here.

---

## Not worth taking

- **Radicale (GPL-3) as an embedded server.** Theseus is a client of the user's existing calendar server. Bundling a DAV server adds an attack surface and a second store for little gain. Its storage code is still a good reference if Theseus ever exposes its own local calendars over CalDAV, but that is not on the roadmap.
- **vdirsyncer as a dependency.** It is a CLI built around filesystem "vdir" storages and its own config. Running it as a library would mean adopting its storage abstraction. The algorithm (status table, 3-way decision, normalised hash) is small enough to re-implement on SQLAlchemy.
- **Nextcloud calendar-js or ical.js in the browser.** Theseus expands recurrences on the server, and the frontend works on occurrence dicts. Shipping a full iCalendar model to the browser would duplicate the server logic and conflict with the "server owns recurrence" spec. Take the semantics (C3), not the library.
- **FullCalendar or Schedule-X to replace `static/js/calendar.js`.** FullCalendar standard is MIT, and Schedule-X's core is MIT but drag-and-drop is a paid plugin that also cannot drag BYDAY recurrences. Either would be a frontend redesign, which AGENTS.md reserves for the owner. The 4,500-line file is a maintenance problem, but the bugs above are in its *data contract* (fixed offsets, series-wide PUTs), not its rendering. Revisit only with owner sign-off.
- **Thunderbird code ports.** MPL-2.0 is portable, but the iTIP code is bound to XPCOM interfaces (`calIItemBase`, `nsIMsgCompFields`). Its rules are what we take.
- **Cal.com.** Its core is AGPL, but its scheduling and booking-link features are outside the scope of a personal calendar. Its `ee` directory is under a commercial licence and must not be copied. Nothing in it addresses Theseus's sync, recurrence or vCard weaknesses.
- **RFC 6638 server-side scheduling (python-caldav `accept_invite`) as the only RSVP path.** Many users get invitations by email from organisations whose servers are not theirs. Email iMIP REPLY (C9) works everywhere. The CalDAV scheduling path can be an extra for accounts whose server advertises `calendar-auto-schedule`.
- **`RANGE=THISANDFUTURE` on write.** calendar-js documents poor interoperability (`abstractRecurringComponent.js:522-537`). Split the series with `UNTIL` plus a new UID instead. Keep *reading* `THISANDFUTURE` through recurring-ical-events.
- **Keeping the hand-written vCard parser and "hardening" it further.** Every fix so far (unfolding, group prefixes, escaping) re-implements part of RFC 6350. Each missing piece (2.1 quoted-printable, parameter quoting, case-insensitive names) is another bug report. A real parser plus raw-object storage removes the class of problem.
