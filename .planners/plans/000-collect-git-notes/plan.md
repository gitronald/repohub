---
id: 0
slug: collect-git-notes
status: draft
branch: feature/collect-git-notes
created: 2026-12-07T11:00:17-08:00
concluded:
pr:
---

# Collect git notes from local clones, linked to their commits

## Plan

### Goal

`local scan` reads the `git notes` of each owned repo's clone and stores each
note with the SHA of the commit it annotates, so a note can be joined to its
row in `commits`. The notes travel in `repos.sql` like commits do.

Nothing collects notes today. Since 0.13.1 the scan leaves the commits under
`refs/notes/` out of `commits`, because they are git's bookkeeping, not repo
history. That stays. This plan stores the notes' text instead.

### How git holds notes

Checked against git on 2026-12-07, in a throwaway repo:

- Each notes namespace is a ref under `refs/notes/`. `git notes add` writes to
  `refs/notes/commits`; `git notes --ref=review add` writes to
  `refs/notes/review`. `git for-each-ref --format='%(refname)' refs/notes/`
  lists them.
- `git notes --ref=<ref> list` prints one line per note:
  `<note blob sha> <annotated object sha>`. The note's text is the blob's
  content (`git cat-file`). One object has at most one note per ref;
  `git notes append` rewrites that note's blob.
- The annotated object is usually a commit but can be any object: a note on a
  blob lists the same way. `git cat-file -t` tells them apart.
- Notes are mutable. `git notes edit`, `append`, and `remove` change or delete
  one, and the ref's own history records it.
- `refs/notes/*` is in neither the default fetch refspec nor the default push,
  so a note exists only in the clone it was written in until it is pushed and
  fetched by name. GitHub does not display notes.

### Decisions

1. **A new `notes` table**, not a column on `commits`. A commit can hold one
   note per ref, and a note changes while its commit does not.

   | Column | Type | Notes |
   | --- | --- | --- |
   | `repo_url` | TEXT | The repo's `url` in `repositories`. Never `NULL`. |
   | `ref` | TEXT | The notes ref, in full: `refs/notes/commits`. Never `NULL`. |
   | `commit_sha` | TEXT | The full SHA of the annotated commit: `commits.sha`. Never `NULL`. |
   | `content` | TEXT | The note's text. Never `NULL`. |

   Primary key `(repo_url, ref, commit_sha)`, an index on `repo_url`, and the
   same `FOREIGN KEY (repo_url) ... ON DELETE CASCADE` the other tables
   declare. No declared key to `commits`: foreign keys are not enforced on
   these connections, and the join is `notes.repo_url = commits.repo_url AND
   notes.commit_sha = commits.sha`.
2. **Notes on commits only.** A note whose object is a blob, a tree, or a tag
   is skipped: it has no row in `commits` to link to. A note on a commit the
   scan did not store (one no ref reaches any more) is kept, and joins to
   nothing until the commit is stored.
3. **Owned repos only**, the rule `commits` follows. A dump lands in git
   history, where a row cannot be removed later, so the text of notes in
   other people's repos stays out: the scan reads none for them, deletes any
   held, and the dump filters by `owned_repo_urls()`.
4. **The scan upserts and does not delete.** A note written or edited in a
   clone replaces the stored row for that `(repo_url, ref, commit_sha)`. A
   note removed from a clone stays in the catalog. Replacing a repo's rows on
   each scan, as `branches` does, would be wrong here: notes are not shared
   between clones by default, so a host that scans a clone without them would
   wipe the notes another host collected. The README's notes section says
   so in plain words: removing a note from a clone does not remove it from
   the catalog (settled, question 1).
5. **A load takes the union**, as it does for commits: whichever side is kept
   takes the other's notes it lacks, for owned repos in its catalog. Where
   both sides hold a note for the same key, the kept side's row stays.
   `--dump-only` takes the dump's notes alone.
6. **`repos.sql` gains the table.** `DUMP_TABLES` gets
   `"notes": "repo_url, ref, commit_sha"`, with the owned-repos row filter.
   This changes the dump format, so the release is a minor one (0.14.0), not
   a patch.
7. **No migration code.** `init_db` creates any table a database lacks, so an
   existing `repos.db` gains an empty `notes` table on its next command, and a
   load of an older dump builds one too.
8. **The CSV export gains one column, `notes_count`,** written last so the
   existing columns keep their positions. It is the number of notes the
   catalog holds for the repo, and it is empty for a repo whose notes have
   not been collected, as `languages` is empty until fetched: `0` means
   "collected, and there are none", empty means "not collected" (settled,
   question 2). How the export tells the two apart is open question 4.
9. **Text is stored as the other text is**: decoded as UTF-8 with
   replacements, NUL characters left out, and otherwise byte for byte, with no
   trimming of the trailing newline git adds.

### Compatibility between versions

Hosts that share one `repos.sql` must move to 0.14.0 together.

- A 0.13.x `load` of a dump that has `notes` works: the dump's own
  `CREATE TABLE` builds the table. That version's `dump` and `refresh` then
  write a dump without it, and the notes are gone from the shared file until
  a 0.14.0 host scans again. Only notes that host's own clones hold come
  back.
- A 0.14.0 `load` of a 0.13.x dump works, and keeps the local notes through
  the union.

The README's `load` section and the changelog say this.

### Changes by module

- `db.py`: the table and index in `SCHEMA`; `upsert_notes(conn, notes)` in one
  batch, cleaning NUL as `upsert_commits` does; `delete_unowned_notes`, or
  `delete_unowned_commits` widened to both tables.
- `scan.py`: `get_notes(repo_path) -> list[dict]`. List the refs, then for
  each ref read `git notes --ref=<ref> list`, and resolve types and contents
  with one `git cat-file --batch` for the whole repo, not one process per
  note. `scan_repo` calls it when `with_commits` is set and upserts in the
  same transaction as the commits. Its result and the progress line gain a
  notes count, and `scan_local`'s totals a `total_notes`.
- `dump.py`: the `DUMP_TABLES` and `ROW_FILTERS` entries; `_union_commits`
  generalised to take the table (commits and notes share the rule and differ
  in the table name); the load's outcome line gains "took {} notes from it"
  and "kept {} local notes".
- `cli.py`: `local scan` prints the notes total; `stats` prints the number of
  notes. No new command and no new option.
- `export.py`: the `notes_count` column of decision 8, counted in one grouped
  query, not one query per repo.
- `README.md`: a `notes` table section under Tables, which states that a
  note removed from a clone stays in the catalog; the `export` section, for
  the new column and what an empty value means; the Files entry for
  `repos.sql`, `local scan`, `load`, and a short paragraph on sharing notes
  between clones (`git push origin 'refs/notes/*'` and a fetch refspec),
  since that is what decides whether a second host sees them.
- `CHANGELOG.md`: an Added entry, and the dump format change and the new CSV
  column under Changed.

### Tests

Each against a git repo made in a temporary directory, as the scan tests are.

- A note on a commit is stored with that commit's SHA and joins to its
  `commits` row.
- A second ref (`refs/notes/review`) gives a second row for the same commit.
- An edited or appended note replaces the stored text; a removed note stays.
- A note on a blob is skipped.
- A note that is not UTF-8, written with `git hash-object`, is stored with
  replacements.
- A repo with no notes ref scans as before, with no error.
- An unowned repo's notes are not read, and held ones are deleted.
- The commits under `refs/notes/` still stay out of `commits`.
- The dump carries notes of owned repos only and round-trips them; the same
  data dumps to the same text.
- Load: the kept database takes the dump's notes; a rebuild keeps local
  notes; `--dump-only` keeps none; a dump without the table loads.
- A database made before this change gains the table on `init_db`.
- The CSV's `notes_count`: the count for a repo with notes, `0` for one
  collected with none, empty for one not collected, and last in the header.

### Order

1. `db.py`: schema, upsert, delete, with their tests.
2. `scan.py`: `get_notes`, then `scan_repo` and `scan_local`.
3. `dump.py`: dump, then the union on load.
4. `cli.py` output and the CSV column.
5. README and changelog.
6. Release 0.14.0, with every host that shares a dump upgraded before the
   next scheduled refresh on any of them.

### Out of scope

- Writing, editing, pushing, or fetching notes. repohub reads clones and
  changes none.
- The history of a note (who changed it and when), which lives in the notes
  ref's own commits.
- Reading notes from GitHub's API. Only clones are read.
- Notes of repos the account does not own.

### Risks

- **A large notes ref.** Some tools write a note per commit. The single
  `cat-file --batch` keeps the cost to one process per repo, and the upsert
  is one batch. Measure on a repo with a few thousand notes before release.
- **Private text in a public place.** Notes are local by default, so their
  authors may treat them as private. A dump kept in a shared repo publishes
  them. The README says so beside the table.

## Handoff

Draft, not started. No code has been written and no branch exists.

Questions, numbered once:

1. Should a note removed from a clone ever leave the catalog? **Settled
   2026-12-07: no.** The scan never deletes a note, and the README's notes
   section documents it (decision 4).
2. Should the CSV export carry anything about notes? **Settled 2026-12-07:
   yes, a count per repo, shown only where the collection has run**, like the
   other columns that need their own collection (decision 8).
3. Should notes of every ref be collected, or only `refs/notes/commits`?
   Open. `refs/notes/commits` is the one `git notes add` writes and `git log`
   shows. Any other ref exists only where a person or a tool passed `--ref`,
   as review and build tools do. Collecting every ref costs the `ref` column
   and may take in machine-written notes; collecting only the default drops
   the column and misses the rest. The plan collects every ref and records
   which: leaving a ref out later is a filter, while adding refs later
   changes the table's key.
4. How does the export know a repo's notes were collected? Open, raised by
   the answer to question 2. Two ways:
   - Treat a repo as collected when the catalog holds branch rows for it,
     which means a scan read a clone of it on some host. No schema change
     beyond the `notes` table. It is wrong for one case: a repo last scanned
     before this version shows `0` until the next scan.
   - Add a `notes_scanned_at` column to `repositories`, set by the scan.
     Exact, but it alters an existing table, so it needs the package's first
     migration, and it changes the `repositories` rows in `repos.sql`.

   The plan leans to the first, and decision 7 (no migration code) assumes it.

Not verified: how long `git notes list` and the batch read take on a repo
with thousands of notes.
