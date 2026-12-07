---
id: 2
slug: scan-linked-worktrees
status: draft
branch:
created: 2026-12-07T11:17:08-08:00
concluded:
pr:
---

# Decide how clone discovery treats linked worktrees

## Plan

### Goal

Decide what the `local` commands should do with a directory that is a linked
worktree, and do it. The first step is to look into it more deeply: a review
of 0.13.0 noted that clone discovery skips them, and did not establish what
that costs.

### What is known

`find_local_repos` (`repohub/scan.py`) looks one level deep in the repos
directory and takes a directory as a repo when it holds a `.git` *directory*.
A linked worktree (`git worktree add`) holds a `.git` *file* that points into
the main clone, so it is passed over. So is a submodule checkout, for the
same reason.

What follows from that has not been checked:

- `local scan` reads commits and branches. A worktree shares its main
  clone's object store and refs, so if the main clone is also in the repos
  directory, the scan may already see everything the worktree holds.
- `local status` reports uncommitted changes and unpushed commits. Those are
  per working tree: a dirty linked worktree is not reported today, and that
  may be the real gap.
- A worktree placed inside its main clone (a subdirectory of it) is more than
  one level deep and would not be found whatever the `.git` test says.

### Order

1. **Investigate**, before any code. Establish, with throwaway repos:
   - what `local scan` misses, if anything, when the main clone is in the
     repos directory and when it is not;
   - what `local status` misses: uncommitted changes, unpushed commits, and
     a worktree's branch with no upstream;
   - how git reports a worktree's own state from the main clone
     (`git worktree list --porcelain`), and whether status can be read per
     worktree from there without finding the worktree directory first;
   - what would be counted twice if both a clone and its worktree were
     scanned, since both resolve to one `origin` URL and one set of branches;
   - whether a submodule checkout should be treated the same way or left out.

   The findings go in a sidecar file in this plan's directory, with a
   recommendation: change discovery, change only `local status`, or leave it
   and document it. The decisions are written into this plan before step 2.
2. Make the change step 1 recommends, with tests that fail first.
3. README (`local scan`, `local status`) and changelog.

### Out of scope

- Searching more than one level deep for clones in general.
- The cross-host consistency items: plan 001.

## Handoff

Draft, not started. The investigation in step 1 is the next piece of work.
