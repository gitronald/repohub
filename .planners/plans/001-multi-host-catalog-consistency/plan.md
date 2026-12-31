---
id: 1
slug: multi-host-catalog-consistency
status: draft
branch:
created: 2026-12-07T11:17:08-08:00
concluded:
pr:
---

# Keep the catalog consistent across hosts and processes

## Plan

### Goal

Three ways the catalog can end up wrong, or different from host to host, when
more than one host or process works on it. Each was traced in a review of
0.13.0 and none was reproduced. The first step is to look into each more
deeply; what to change, and whether to change anything, follows from that.

### The three items

1. **One single-repo update makes the local database beat a newer dump, for
   every repo.** `load_dump` (`repohub/dump.py`) compares the newest
   `fetched_at` in the local database with the newest in the dump, and keeps
   the whole local database when it is later. `update --repo X` stamps one
   row with the current time, so after it the local database "holds a later
   fetch" than a dump another host wrote an hour before, although every other
   row in that dump is newer than the local one. The kept side takes the
   other's commits, languages, and branches, but not its repository rows.
2. **The dump is read without a read transaction.** `_dump_lines` runs one
   `SELECT` per table on a connection in autocommit. A process that commits
   between two of those reads (a fetch or a scan running at the same time)
   can leave the dump holding tables from two different moments: a commit row
   for a repo the `repositories` read no longer listed, or the reverse.
3. **Two hosts can label the same commit with different branches.**
   `commits.branch` is a local branch that holds the commit in the clone that
   was scanned. Clones on two hosts have different local branches, so the
   same SHA gets two labels, and which one a dump carries depends on which
   host wrote it last and which side a load kept. The dump can then change
   with no change in the repo.

### Order

1. **Investigate**, before any code. For each item:
   - reproduce it with a script or a failing test, or show it cannot happen;
   - say what a user would see, and how likely it is in ordinary use (one
     host; two hosts sharing a dump through version control; a scheduled
     refresh beside a command run by hand);
   - list the ways to fix it with what each costs, and whether any needs a
     change to the database layout or the dump format;
   - recommend one, or recommend leaving it and documenting the behavior.

   The findings go in a sidecar file in this plan's directory, and the
   decisions they lead to are written into this plan before step 2.
2. Fix what step 1 recommends, one item per commit, each with a test that
   fails first.
3. README and changelog for whatever changed in behavior.

### What is known going in

- Item 1 has no fix that only compares two timestamps. A row-by-row merge
  (keep whichever side fetched each repo later) is the natural shape, and it
  changes what `load` reports. Removals need thought: a repo absent from one
  side may be deleted or merely not yet listed there.
- Item 2 may be as small as wrapping the reads in one transaction. The
  investigation should confirm that a deferred transaction gives one snapshot
  across the tables in the journal mode these databases use, and that it does
  not block a writer for the length of a large dump.
- Item 3 may not have a fix inside the current layout. The choices include
  labelling only with the default branch, labelling by the remote's branches
  instead of local ones, or documenting that the label describes one clone.

### Out of scope

- Clone discovery and linked worktrees: plan 002.
- Collecting `git notes`: plan 000.
- A lock that stops two commands running at once.

## Handoff

Draft, not started. The investigation in step 1 is the whole of the next
piece of work, and nothing is decided until it is done.
