---
name: publish-to-gramps
description: Bring a metrikon tree, scans, books or places into Gramps Web without losing anything people wrote there. Use when asked to export, publish, update, re-import or restore the family tree, when a reload stops because of manual edits, when setting up the nightly update, or before any script that writes into a live Gramps Web database.
---

# Publish to Gramps Web

Goal: the site shows the new tree, everything people wrote there is still there, and the state before can
be brought back.

A full reload **deletes the whole tree** and imports the GEDCOM file. So it is a small operation on a big
risk: backup, comparison, a quiet hour, a check afterwards.

## Order of work

1. **Is it due?** `metrikon run` has finished, no important cards are open.
2. **Build.** `metrikon gedcom`, then `metrikon gramps-extras` (research tasks and posts; an old file
   would publish old tasks).
3. **Compare before you touch the site.** Write the new tree next to the one published last and compare:

   ```bash
   metrikon gedcom --out data/export/new.ged
   for f in archive new; do for t in INDI FAM SOUR; do
     echo "$f $t $(grep -c "^0 @.*@ $t" data/export/$f.ged)"; done; done
   ```

   Fewer people or families than before needs an explanation you can name (a merge people decided).
   Look up three to five people the family knows. Is the first `INDI` the home person?
4. **Back up, and look at the backup.** `deploy/gramps-web/backup_gramps.sh`. It must contain a `tree.db`
   that is not empty and today's date. "no changes" is fine: the last copy is still exact.
5. **Did people edit the site?** The reload checks this itself and stops with exit code 2 before it deletes
   anything. Then go to the next section. Never begin with `--force`.
6. **Reload**, in a quiet hour, detached from your connection:

   ```bash
   nohup deploy/gramps-web/reimport.sh > reimport.log 2>&1 & tail -f reimport.log
   ```

   If the connection drops between "deleting the old tree" and "importing GEDCOM", the site would be left
   empty. That is why it must not hang on your terminal. During the reload the site answers slowly.
7. **Put back what the GEDCOM file does not carry:** the plots of land, with
   `deploy/gramps-web/add_land.sh` (first with `--dry-run`). Tasks, posts and books come back by
   themselves from step 2. Then verify (below).

Only tasks and posts changed? `reimport.sh --extras-only` replaces metrikon's own and leaves the tree alone.
Books only? `metrikon person-books --publish` adds single books. Plots only? `add_land.sh`.

## Edits made in Gramps Web

People's edits win. Exit code 2 means: somebody changed the tree in the site since the last reload, and a
reload would delete it. The list is saved as `/app/media/metrikon-manual-edits.json` in the container.

1. Read the list. Show the owner what was changed, by whom, in plain words.
2. Carry each edit into the archive, where it survives: a person or a link → `metrikon known`; a wrong
   reading → the line or the card in the review site; wrong identity → its card.
3. Rebuild the GEDCOM file and check that the edit is in it.
4. Only then `--force`, and only after the owner has said yes to exactly this list.

Notes, photographs or events added by hand have no place in the archive yet. Then there are two ways, and
the owner chooses: stop full reloads and treat Gramps as the master from now on, or keep those edits as a
Gramps XML export (`deploy/gramps-web/export_xml.py`) and bring them in again after each reload.

## Writing into the live database with your own script

Sometimes a full reload is not wanted and a small script adds places, notes or events.

`deploy/gramps-web/add_land.sh` with `add_land.py` is the worked example.

- **Rehearse on a copy** of the tree made minutes ago, with the same script and the same data. Write on the
  real tree only if the copy came out right.
- Find objects by their stable Gramps ID and compare the *old* value before writing. If it is not what you
  expected, somebody edited it: skip it and report it.
- Mark what you add with a tag. Start the transaction name with `metrikon:` *only* if the script can write the
  same again after a reload: such transactions do not stop a reload, and the reload deletes what they wrote.
  Anything else gets another name, so that the reload stops and asks.
- Running it twice must change nothing the second time.
- New records about people are private unless the owner decided otherwise.
- Use Gramps' own functions, not SQL: the search index and the undo log must know about the change.

## Long steps

The semantic index for the chat takes more than half an hour on a small single-board computer. Say so
beforehand. `reimport.sh --no-index` leaves the indexes for later; search then shows old results until the
next full run. A script the owner starts says at the beginning what it does and how long it takes, prints a
line at least every ten seconds with *done of total*, and ends with the result and the path of the backup.

## Before you say "done"

- The numbers of people, families, events and sources in the log equal those of the GEDCOM file.
- In a browser, signed in: the home person, three known people, one scan, one source with its line, one place.
- As a guest or a simple member: books, tasks and living people are not visible
  ([share-safely](../share-safely/SKILL.md)).
- The owner knows where the backup is and how to return: stop the containers, put `tree.db` and `undo.db`
  back in the place of `sqlite.db` and `undo.db`, start.

Nightly updates: `deploy/hub/nightly.sh` does identity, GEDCOM, reload and backup, and stops at manual edits
too. Read its log once a week. More: [Deployment](../../docs/DEPLOY.md).
