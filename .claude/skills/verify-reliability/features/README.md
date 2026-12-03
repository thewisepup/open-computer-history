# Reliability verification map

The scripted M4 reliability scenarios, one file per scenario, each in
verify-computer-history's
[feature entry contract](../../verify-computer-history/features/README.md#feature-entry-contract).
Its baseline preconditions, driving conventions and proof rules apply here
too; the steps they share link to its
[ingest](../../verify-computer-history/features/ingest.md) and
[status](../../verify-computer-history/features/status.md) files.

## Features

- [Backend down](./backend-down.md): the backend stopped for minutes while
  ActivityWatch and the spool keep filling; the next `ingest` catches up and
  `status` shows no gap.
- [Sleep and capture holes](./sleep-gap.md): `slept` and `woke` records
  explain a stretch; a hole without them is unobserved, never idle.
- [Watch killed mid-cycle](./watch-sigkill.md): SIGKILL with spool files
  stored but not removed; the restart stores nothing twice.
- [ActivityWatch unreachable](./aw-unreachable.md): the failure streak
  alerts once at five cycles, then clears when ActivityWatch answers.
- [Clock jump across spool files](./clock-jump.md): records an hour ahead,
  then back; every record stored once and progress never in the future.
