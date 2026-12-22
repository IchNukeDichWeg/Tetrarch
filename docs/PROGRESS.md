# Progress

![Elo, search depth and speed of each release](progress.svg)

<!-- table -->
| release | date | mode | gain | total | depth | nodes/s | what |
|---|---|---|---|---|---|---|---|
| v11 | 22.12.2026 | Teams | +16.75 ± 7.65 | 838 ± 23 | 11.15 | 4,638,918 | bug fixes and faster core |
| v11 | 22.12.2026 | FFA | +166.33 ± 5.82 | 478 ± 11 | 8.25 | 5,153,996 | plays for points, net-ffa3 |
| v10 | 17.12.2026 | Teams | +67.65 ± 6.40 | 821 ± 22 | 10.72 | 3,244,055 | better use of the thinking time |
| v10 | 17.12.2026 | FFA | +42.47 ± 5.11 | 312 ± 9 | 8.25 | 3,270,960 | better use of the thinking time |
| v9 | 05.11.2026 | Teams | +300.58 ± 9.39 | 753 ± 21 | 10.10 | 3,069,716 | reverse futility, null move, SEE fix, faster core |
| v9 | 05.11.2026 | FFA | +167.98 ± 5.35 | 270 ± 8 | 8.25 | 3,229,714 | late move pruning and reductions, faster core |
| v8 | 25.08.2026 | Teams | +33.57 ± 6.46 | 453 ± 19 | 7.83 | 2,325,460 | no losing captures in quiescence (+23.09), faster quiescence (+10.48) |
| v8 | 25.08.2026 | FFA | +101.67 ± 5.58 | 102 ± 6 | 4.85 | 2,794,815 | FFA search and net-ffa1, against the hand evaluation |
| v7 | 02.08.2026 | Teams | +71.15 ± 6.57 | 419 ± 18 | 7.55 | 2,280,252 | faster net updates (+63.37) and net v5 (+7.78) |
| v6 | 02.08.2026 | Teams | +76.79 ± 6.87 | 348 ± 16 | 6.75 | 1,001,241 | first neural net (net v4) |
| v5 | 31.07.2026 | Teams | +106.78 ± 6.88 | 271 ± 15 | 7.58 | 1,625,683 | quiescence check evasions |
| v4 | 31.07.2026 | Teams | +36.09 ± 6.69 | 164 ± 13 | 7.78 | 1,788,938 | late move pruning |
| v3 | 31.07.2026 | Teams | +42.88 ± 6.50 | 128 ± 11 | 7.17 | 2,106,420 | lazy evaluation |
| v2 | 31.07.2026 | Teams | +35.07 ± 6.51 | 85 ± 9 | 6.83 | 1,413,944 | late move reductions |
| v1 | 31.07.2026 | Teams | +50.42 ± 6.41 | 50 ± 6 | 5.22 | 1,497,144 | killer moves |
<!-- end -->

## How to read it

**Elo.** The total is the sum of the gains that were confirmed for a release. Most are a
match against the release before. The others are matches of one feature or one net, on and
off: v7 and v8 in Teams are two such matches each. Gains do not simply add up, so the total
says how much was gained on the way and not what v11 would score against v1. No such match
has been played.

Teams and FFA are separate scales. Teams starts at 0 with the engine before v1, FFA with
the hand evaluation that v8 replaced. Some points need a note:

- v8 to v10, FFA: scored on points ([`AB.md`](AB.md), "FFA results up to v10"). The v9 and
  v10 matches were played from `classic` only.
- v11, FFA: measured before its bug fixes and speed changes, which came to -2.26 ± 7.29 and
  are left out. v10 also did not know all the rules that v11 plays by.
- v11, Teams: against v11 without its bug fixes and speed changes.
- v7, Teams: some speed changes had no match of their own and are not in the total.

**Depth.** The deepest iteration that is complete after 200 ms, as a mean over 40
positions. From v2 on the search cuts moves short or skips them, so a ply of a later
release looks at fewer moves than a ply of an early one.

**Speed.** Nodes per second in the same searches, one process at a time. It belongs to the
machine named in the graph, and x86 took other steps: v9 made the same search 70% faster
there, v11 12% in Teams. The machine was not idle on 22.12.2026. The releases take turns
position by position, so that hits all of them alike, but a run over 20 positions
differed by up to 15% in speed and 0.3 in depth.

## A new release

1. Add the release to `progress.json`: tag, date, and the Elo of its confirm match.
2. Run `python3 scripts/progress.py --measure` on a quiet machine. It measures every
   release again, because numbers from different runs do not compare, and takes 5.5 minutes
   for eleven of them.
3. Commit `progress.json`, `progress.svg` and this file.
