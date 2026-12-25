# Tetrarch -- A/B campaign log

Every measured result, kept so a rejected idea is never quietly re-enabled and
a confirmed one can be traced to the tree that produced it.

Report format is fixed: Elo with its error margin, games, the distribution, and
the instrument. Never a bare Elo. The distribution is score sums over the
four-game seat rotation -- **not** a pentanomial, which would assume two games
per opening.

Teams and FFA runs are reported the same way and **cannot be pooled**. Teams
pairs 2v2 and scores in half-points, so a rotation sums to one of NINE values
(0, 0.5, 1 … 4). FFA puts engine A on one seat against three of B and scores
its share of three pairwise contests, so it lands on thirds and sums to one of
THIRTEEN. Different pairing, different scale, different distribution.

Reference machine for these runs: 111-core Linux box, `--hash 256`.

**How to read the margin.** The `+/-` `match.py` prints is `Z95 = 1.96`
standard errors -- a 95% interval, **not** one sigma. A sigma count is
therefore `1.96 * Elo / margin`. Most sigma figures written in this file were
computed as `Elo / margin` and are exactly 1.96x too small; they are labelled
below where they appear rather than rewritten, because the verdict each
supports is unchanged. The direction of the error matters: for a confirm it is
merely conservative, but for a **null** it flatters the harness, and the one
place that changed a reading is corrected in the table above.

---

## Harness validity

A fixed-nodes campaign is only worth running if a null self-test -- the same
engine on both sides -- comes back inside noise. The first two bugs below were
found by exactly that; the third was found by reading the pairing, and is why
the certifying row was re-run.

| when | null result | verdict |
|---|---|---|
| before the rotation fix | **+36.26 ± 18.37** (2,000 games) | **BIASED** -- engine A received the original R+Y armies in all four rotations |
| after the rotation fix | −13.21 ± 14.63 (2,000 games) | **1.77σ, p ≈ 0.08 -- marginal, not a clean pass**, and A and B had collapsed to one subprocess |
| after the cache-key fix | −2.64 ± 6.24 (10,000 games) | passed, but **superseded** -- taken through the orientation-aliased pairing (Bug 3) |
| after the orientation fix | **−0.31 ± 6.58** (10,000 games) | **PASSES** at 0.09σ -- harness certified at this precision |

**Bug 1 -- the rotation cancelled nothing.** `rotate(b, k)` shifts every seat's
colour by +k, so rotated-frame team `t` holds the armies originally in team
`t ^ (k & 1)`. Assigning `a_team = rotation & 1` turned the board *and* the
team assignment together, handing engine A the first-moving team every game.
Fixed by choosing the original team first and deriving the seat index from it.

**Bug 2 -- the null test ran one process.** `get_engine` keyed its cache on
configuration only, so a null self-test (identical command, net and options)
returned the same subprocess for both sides: all four seats shared one
transposition table. Every real A/B differs in a net or an option and so got
two processes -- meaning the null was validating a setup no A/B ever used.
Fixed by keying on the side as well.

**Bug 3 -- the rotation left board orientation uncancelled** (`f294319`).
`rotate(b, k)` moves the turn with the board, so army and tempo cancel over the
four games but orientation did not: A held original team 0 at 0°/90° and team
1 at 180°/270°, so a rotation summed to `2 + [g(0)-g(180)] + [g(90)-g(270)]`,
the engine's own orientation asymmetry. Fixed by xoring the opening's parity
into the team choice. The re-run:

```
Instrument  fixed nodes 20,000, hand eval both sides, classic Teams
Elo         -0.31 +/- 6.58   (2,500 complete rotations)
Games       10,000   score 4,995.50
Dist        140, 13, 572, 47, 960, 40, 578, 15, 135
Plies       77.78 mean, 51 median; checkmate 98.73%, adjudicated 1.12%
Machine     Apple M5 Pro, 18 cores (6+12), 16 workers, tree b825b97
```

Symmetric bucket for bucket (140/135, 572/578, 13/15, 47/40). This does **not**
size the bias the fix removed: the old −2.64 ± 6.24 was inside noise too, and
0.09σ against 0.83σ is not a measurement of the difference. It certifies the
fixed harness, which is what the row is for. It was also taken on the Mac, not
the 111-core reference box -- fixed nodes is contention-immune, so it should
travel, but that is the instrument's design claim rather than a second
measurement.

**Still owed:** the Teams fixed-time null (−0.00 ± 14.24, 25 Aug) was taken
through the same aliased pairing and has not been re-run.

---

## Results

### v12 against v11 -- CONFIRMED in both modes at fixed time

One match per mode, run in the night of 24.12.2026 on an EPYC 7R32 with 48 workers. A is
tree 99161ca with the options that v12 turns on: History and HistoryMalus in Teams,
FFATempo in FFA. B is the v11 tag, built in its own clone. Both sides play the same nets.

```
Instrument  Teams: movetime 200, classic, net-v5, hash 16, seed 135    FFA: movetime 100, book-ffa20k, net-ffa3, hash 16, seed 134
Elo         Teams +186.61 +/- 7.31 (2500 complete rotations)
            FFA   +21.48 +/- 5.35 at least, +60.19 +/- 5.36 at most (see below)
Games       Teams 10,000   score 7,454.00 (74.5%)
            FFA   10,000   549 of them without a score
Dist        Teams 3, 0, 70, 1, 621, 12, 1055, 13, 725
            FFA   3, 10, 46, 103, 192, 240, 343, 298, 303, 212, 156, 71, 22 (1999 complete rotations)
```

**The FFA number is a range because v11 made an illegal move in 549 games.** v11 takes a
mated player out when that player's turn comes, the corrected rules do it at once. After
such a mate v11 can have another player to move than the board has. `match.py` gives a game
no score when one of the three B seats fails, and leaves its rotation out. That happens
only in games where a player is already out, so the 1,999 rotations that are left are not a
fair sample, and their +43.08 +/- 5.85 is not the result. All 10,000 games counted:

| the 549 games counted as | v12 against v11 |
|---|---|
| a loss for v12 | **+21.48 +/- 5.35** |
| the mean of the scored games | +43.10 +/- 5.10 |
| a win for v12 | +60.19 +/- 5.36 |

A replay of all games under both rule sets confirms the cause. The current rules accept
every recorded move. v11 also stops reading a game at a move it rejects and plays on from
the older position, but that touched only 5 of the 9,451 scored games.

**Without FFATempo it stays open** whether the corrected rules alone gain anything. The
same match with FFATempo off (seed 124, cut at 01:47 CET after 9,506 games, 444 of them
without a score) gives -2.50 +/- 5.31 to +30.08 +/- 5.28.

### Tried for v12 and not used

From the same night and the same machine, against the tree of that time, all at fixed time
(Teams movetime 200, FFA movetime 100):

| change | mode | games | Elo | verdict |
|---|---|---|---|---|
| FFAQuiesce | FFA | 10,000 | -60.97 +/- 5.36 | REJECTED |
| net-ffa4 over net-ffa3 | FFA | 10,000 | +2.02 +/- 5.00 | NULL, net-ffa3 stays |
| RFPMargin 100 instead of 150 | Teams | 10,000 | -1.91 +/- 6.22 | NULL |
| RFPMargin 100, HistoryMalus on both sides | Teams | 8,975 | -21.57 +/- 6.61 | REJECTED |
| Threads=2 | Teams | 4,000 | -15.12 +/- 9.41 | loses, default stays 1 |
| Threads=2 | FFA | 4,000 | -14.72 +/- 7.99 | loses, default stays 1 |

net-ffa4 was trained on 299,928 games that net-ffa3 played against itself. Held-out loss
was best after epoch 1 of 4 (0.00897). At 20,000 nodes it screened at +23.66 +/- 11.13 over
2,000 games, and at fixed time nothing of that is left.

The match with HistoryMalus on both sides was cut at 01:48 CET, short of 10,000 games.

### Speed code and 15 bug fixes against the v11 candidate -- no loss found, SHIPPED

One match per mode of the bug fixes up to 0182248 plus the five speed changes below,
against tree a202a64. Both were stopped at a fixed clock time, not at a game count. The
stop times and the rule were set while the FFA match was running, after an interim
reading of +21.69 +/- 21.76 over 607 games. The rule: ship if the point value is -5 or
better and the interval reaches above 0.

```
Instrument  Teams: movetime 200, classic, net-v5, seed 18    FFA: movetime 100, book-ffa20k, net-ffa3, seed 17
            hash 16, 48 workers, EPYC 7R32, 22.12.2026
Elo         Teams +16.75 +/- 7.65 (1671 complete rotations)  FFA -2.26 +/- 7.29 (1167 complete rotations)
Games       Teams 6,719   score 3,516.00 (52.3%)
            FFA   4,725   score 2,346.33 (49.7%)
Dist        Teams 52, 5, 345, 26, 715, 15, 402, 2, 109
            FFA   4, 23, 40, 82, 164, 170, 219, 170, 152, 80, 44, 16, 3
Placed      FFA 1,158 / 1,184 / 1,204 / 1,179 (1st/2nd/3rd/4th)
Points      FFA A 44.1, B 44.5 mean per seat
```

FFA is not a gain, and a small loss cannot be excluded. The match measures the fixes and
the speed together, not each part, and x86 gets less of the speed than Apple silicon.
12 FFA games ended on an illegal move by the old engine, from the en-passant offer of an
eliminated seat that the fixes end. They have no score and their openings are left out.

### Five speed changes, same tree -- SHIPPED, bit-exact

| commit | change |
|---|---|
| c4c3f63 | NEON: accumulator flush in one pass, L2/L3 by column, as x86 already did |
| e98d899 | quiescence generates only captures; only moves that can score are scored |
| 5badc58 | ray walks stop on an off-board marker, one load per step instead of two |
| a7e2fe0 | a king step is tested before it is made |
| edb58a8 | 16,384-entry evaluation cache, Teams only |

CPU time for 60 positions per mode at 20,000 nodes, one process, builds alternating,
median of the paired ratios with the quartiles in brackets:

| machine | build | Teams | FFA |
|---|---|---|---|
| M5 Pro | copy of the old build | +0.0% [-5.6, +5.5] | -3.3% [-8.6, +11.4] |
| M5 Pro | c4c3f63 alone | +26.2% [+15.9, +50.6] | +25.7% [+15.4, +44.2] |
| M5 Pro | **all five** | **+56.2% [+45.9, +67.0]** | **+41.4% [+36.3, +51.5]** |
| EPYC 7R32 | c4c3f63 alone | +0.2% [+0.2, +0.4] | -0.4% [-0.7, -0.3] |
| EPYC 7R32 | **all five** | **+12.1% [+11.9, +12.2]** | **+7.0% [+6.8, +7.0]** |

The M5 Pro was busy with other work (load 14 to 22, 16 rounds), so its numbers are
rough. The EPYC was idle (9 rounds, one pinned core) and ran the five changes on a202a64,
before the bug fixes.

Nodes, score, best move and depth are the same with and without the five changes on 3,200
positions, 3,000 at 20,000 nodes and 200 at 300,000. The M5 Pro and the EPYC also agree
with each other. Bench 147,111, perft 5 93,846,865.

### v11 candidate against v10 in FFA -- CONFIRMED +166.33 +/- 5.82 at fixed time

Everything FFA has gained since v10, in one match: FFAPointsGoal and FFARepPoints,
net-ffa3 in place of net-ffa1, and the ffa_rank_cp refit. Engine B is the v10 tag, built
in its own clone, and each side plays its own `nets/bundle.txt`.

```
Instrument  movetime 100, hash 16, book-ffa20k, seed 16, 48 workers, EPYC 7R32, 21.12.2026, tree 2ae14f5
Elo         +166.33 +/- 5.82   (2500 complete rotations)
Games       10,000   score 7,226.17 (72.3%)
Dist        0, 0, 6, 17, 53, 101, 203, 308, 442, 430, 426, 310, 204
Placed      5,354 / 2,015 / 1,581 / 1,050 (1st/2nd/3rd/4th)
Points      A 51.9, B 37.0 mean per seat
Ended       claim 54.02%, last seat 26.73%, threefold 17.82%, adjudicated 1.43%
Time        57m18s, 2.91 games/s
```

| setup | games | score |
|---|---|---|
| classic | 1,980 | 72.2% |
| modern | 2,084 | 73.3% |
| by | 2,028 | 71.2% |
| byg | 1,940 | 72.0% |
| rg | 1,968 | 72.5% |

The match is scored on points, with the threefold and 21-point claim endings that were
added after v10. v10 does not know those rules, so part of the gain is v11 playing for
the right goal. Teams was not part of this match.

### ffa_rank_cp refit to net-ffa3 -- KEPT-ON-NULL, +1.56 +/- 2.13 at 20,000 nodes

The fit from the net-ffa2 entry below, run again with net-ffa3:

| Half-wins | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| net-ffa2 table | -950 | -630 | -425 | -230 | 750 |
| net-ffa3, v10 games (38,236 positions) | -- | -590 | -315 | -54 | 669 |
| net-ffa3, its confirm games (34,300 positions) | -- | -533 | -325 | -66 | 515 |
| **net-ffa3 table** | **-880** | **-560** | **-320** | **-60** | **590** |

Half-wins 2-5 are the mean of the two samples, rounded. Half-win 1 is out of range
again and keeps the old gap below half-win 2. The A/B ran the old table as engine B,
both on net-ffa3:

```
Instrument  fixed nodes 20,000, book-ffa20k, seed 15, 96 workers, EPYC 7R32, 21.12.2026
Elo         +1.56 +/- 2.13   (500 complete rotations)
Games       2,000   score 1,004.50 (50.2%)
Dist        0, 0, 0, 1, 2, 18, 446, 27, 6, 0, 0, 0, 0
Placed      499 / 516 / 486 / 499 (1st/2nd/3rd/4th)
Points      A 42.6, B 42.3 mean per seat
```

446 of 500 rotations split exactly even. The table is kept because it matches the
bundled net. It has no fixed-time run of its own.

### FFA generation 3 -- net-ffa3, CONFIRMED +45.25 +/- 5.10 at fixed time

The generation 2 recipe again, with net-ffa2 as teacher and three times the games.

| | |
|---|---|
| Games | 300,000 asked, 299,943 played (57 dead openings), `--mode ffa --nodes 7500 --setup all --seed 2013` |
| Teacher | net-ffa2, with FFAPointsGoal and FFARepPoints on |
| Endings | claim 57.99%, last seat standing 28.57%, threefold 8.17%, ply cap 5.27%, one fifty-move draw |
| Positions | 56,460,083; 55,325,280 after the held-out split |
| Training | 4 epochs, lambda 0.7, batch 1024; best held-out loss at **epoch 1** (0.00893, then 0.00895, 0.00895, 0.00899) |
| Net | `nets/net-ffa3.nnue` (md5 22fd3ba971254fbe0ef62a5ecde85e79) |
| Time | self-play 1h09m at 72.4 games/s, training 1h38m, both on an AMD EPYC 7R32 with 96 threads |

Screen against net-ffa2, same tree and defaults on both sides:

```
Instrument  fixed nodes 20,000, book-ffa20k, seed 13, 96 workers, EPYC 7R32, 21.12.2026, tree 82a9f1d
Elo         +53.04 +/- 10.97   (500 complete rotations)
Games       2,000   score 1,151.50 (57.6%)
Dist        0, 3, 8, 16, 33, 59, 103, 77, 89, 57, 29, 20, 6
Placed      678 / 498 / 423 / 401 (1st/2nd/3rd/4th)
Points      A 45.4, B 39.7 mean per seat
```

Confirm at fixed time, same pairing:

```
Instrument  movetime 100, hash 16, book-ffa20k, seed 14, 48 workers, EPYC 7R32, 21.12.2026, tree 82a9f1d
Elo         +45.25 +/- 5.10   (2500 complete rotations)
Games       10,000   score 5,647.50 (56.5%)
Dist        2, 19, 48, 116, 226, 280, 445, 386, 418, 277, 184, 75, 24
Placed      3,149 / 2,580 / 2,326 / 1,945 (1st/2nd/3rd/4th)
Points      A 46.6, B 42.4 mean per seat
Ended       claim 57.07%, last seat 31.49%, threefold 5.96%, adjudicated 5.48%
Time        1h09m11s, 2.41 games/s
```

No crashes or illegal moves in the logs. Both sides used the ffa_rank_cp table fitted to
net-ffa2, which was refitted afterwards (entry above). `nets/bundle.txt` loads net-ffa3 for FFA
since the commit after this one. The run is `scripts/ffa3-box.sh`.

### ffa_rank_cp refit to net-ffa2 -- KEPT-ON-NULL, +0.12 +/- 4.34 at fixed time

`ffa_rank_cp` turns a final points standing into centipawns for FFAPointsGoal
and FFARepPoints. It was fitted to net-ffa1. The same fit with net-ffa2 (the
evaluation at which a seat went on to finish with a given points share) puts
every standing about 210 cp higher:

| Half-wins | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| net-ffa1 table | -1200 | -870 | -650 | -480 | 1000 |
| net-ffa1 refit, v10 games | -- | -865 | -651 | -491 | 1303 |
| net-ffa2, v10 games (38,236 positions) | -- | -661 | -430 | -220 | 806 |
| net-ffa2, its confirm games (31,004 positions) | -- | -597 | -421 | -245 | 673 |
| **net-ffa2 table** | **-950** | **-630** | **-425** | **-230** | **750** |

The method gives back net-ffa1's table, so it is the same fit. Half-win 1 is out
of range in every sample and keeps net-ffa1's gap below half-win 2. Half-wins 2-5
are the mean of the two net-ffa2 rows, rounded; half-win 5 (mean 740) is rounded
up to 750. Both ends stay at +/-2500. The A/B ran the
old table as engine B from a frozen copy of the tree, both on net-ffa2:

```
Instrument  fixed nodes 20,000, book-ffa20k, seed 11, 18 workers, M5 Pro, 21.12.2026, tree 3b1ccbe
Elo         +3.59 +/- 2.45   (500 complete rotations)
Games       2,000   score 1,010.33 (50.5%)
Dist        0, 0, 0, 0, 3, 24, 419, 45, 9, 0, 0, 0, 0
Placed      502 / 526 / 475 / 497 (1st/2nd/3rd/4th)
Points      A 41.7, B 41.3 mean per seat
```

419 of 500 rotations split exactly even: the table only matters where the search
reaches a finished game or a repetition. Committed on the screen because the old
table is known to be wrong for net-ffa2.

Fixed time, same pairing (old table as engine B from a frozen copy of 3b1ccbe):

```
Instrument  movetime 100, hash 16, book-ffa20k, seed 12, 9 workers, M5 Pro, 21.12.2026, tree 377e9d2
Elo         +0.12 +/- 4.34   (2500 complete rotations)
Games       10,000   score 5,001.67 (50.0%)
Dist        6, 17, 58, 164, 296, 423, 586, 400, 316, 146, 68, 15, 5
Placed      2,441 / 2,655 / 2,377 / 2,527 (1st/2nd/3rd/4th)
Points      A 43.9, B 43.9 mean per seat
Ended       claim 54.78%, last seat 36.34%, threefold 3.53%, adjudicated 5.35%
Time        6h15m06s, 0.44 g/s
```

No measurable effect at fixed time; the screen's +3.59 did not hold. The new
table stays because it matches the net that is bundled, and the run rules out
harm larger than about 4 Elo.

### FFA generation 2 -- net-ffa2, CONFIRMED +106.78 +/- 5.32 at fixed time

The first FFA net trained on games scored on points. net-ffa1 learned from games where
the last seat standing won, played by the hand evaluation.

| | |
|---|---|
| Games | 100,000 asked, 99,979 played (21 dead openings), `--mode ffa --nodes 7500 --setup all --seed 2012` |
| Teacher | net-ffa1, with FFAPointsGoal and FFARepPoints on |
| Endings | claim 55.8%, last seat standing 28.6%, threefold 8.8%, ply cap 6.8% |
| Positions | 17,884,810; 17,533,206 after the held-out split |
| Training | 4 epochs, lambda 0.7, batch 1024; best held-out loss at **epoch 1** (0.00991, then 0.01010, 0.01009, 0.01031) |
| Net | `nets/net-ffa2.nnue` (md5 bc5509f6440bc60fac0b06212dca8f93) |
| Time | self-play 2h03m at 13.5 games/s, training 8m58s, both on the M5 Pro |

Screen against net-ffa1, both with the default toggles:

```
Instrument  fixed nodes 20,000, book-ffa20k, seed 7, 18 workers, M5 Pro, 21.12.2026
Elo         +125.58 +/- 11.66   (500 complete rotations)
Games       2,000   score 1,346.50 (67.3%)
Dist        0, 1, 7, 4, 12, 22, 54, 70, 116, 89, 74, 33, 18
Placed      922 / 447 / 377 / 254 (1st/2nd/3rd/4th)
Points      A 50.4, B 36.1 mean per seat
```

Confirm at fixed time, same pairing:

```
Instrument  movetime 100, hash 16, book-ffa20k, seed 8, 9 workers, M5 Pro, 21.12.2026, tree 209ce88
Elo         +106.78 +/- 5.32   (2500 complete rotations)
Games       10,000   score 6,490.00 (64.9%)
Dist        3, 1, 17, 47, 119, 163, 332, 386, 473, 402, 297, 184, 76
Placed      4,193 / 2,443 / 2,002 / 1,362 (1st/2nd/3rd/4th)
Points      A 50.6, B 38.9 mean per seat
Ended       claim 54.60%, last seat 35.02%, threefold 5.33%, adjudicated 5.05%
Time        5h35m57s, 0.50 games/s
```

No crashes or illegal moves in the log. ffa_rank_cp was still fitted to net-ffa1 (refit in the entry above); if
net-ffa2's scale differs, the points toggles read it slightly wrong, which can only cost
net-ffa2. `nets/bundle.txt` loads net-ffa2 for FFA since the commit after this one. The
games cover all five setups (1,932 to 2,064 each).

### FFAPointsGoal and FFARepPoints -- CONFIRMED together, default on

FFA is won on points, and the search did not know it. `setoption name
FFAPointsGoal` scores a finished game by where its points put the root seat, and sees
the win a seat can claim at 21 points ahead with two seats left. `setoption name
FFARepPoints` scores a repetition by the points standing after the +10 to each live
seat. Without it a repetition is worth the static evaluation, so a seat that is behind
on points can shuffle into a draw that loses it the game. It needs a net, because the
values are read off net-ffa1's scale.

Instrument: fixed nodes on an M5 Pro (18 workers, macOS), the 20,000-position book,
net-ffa1 on both sides, scored on points, 2,000 games each, 20.12.2026.

| against the default | nodes | seed | Elo | 1st/2nd/3rd/4th | Dist |
|---|---|---|---|---|---|
| FFARepPoints | 5,000 | 1 | +5.56 +/- 2.47 | 549/454/496/501 | 0, 0, 0, 0, 1, 27, 405, 59, 8, 0, 0, 0, 0 |
| FFAPointsGoal | 5,000 | 1 | +5.91 +/- 2.89 | 552/448/496/504 | 0, 0, 0, 0, 2, 41, 375, 70, 11, 1, 0, 0, 0 |
| both | 5,000 | 1 | +14.89 +/- 3.65 | 610/407/483/500 | 0, 0, 0, 0, 0, 45, 319, 107, 26, 2, 1, 0, 0 |
| **both** | 20,000 | 2 | **+14.72 +/- 4.24** | 608/419/466/507 | 0, 0, 0, 1, 7, 47, 302, 107, 30, 5, 0, 1, 0 |

**Together: CONFIRMED at fixed nodes.** The last row is on a new seed.

**Together: CONFIRMED at fixed time**, on a third seed, so both are on by default:

```
Against       the default (both off), same tree 18cf288, net-ffa1 both sides
Instrument    movetime 100, hash 16, 9 workers, book-ffa20k, seed 3
Elo           +16.54 +/- 7.05   (1,000 complete rotations)
Games         4,000   score 2,095.17 (52.4%)
Dist          1, 7, 22, 49, 107, 130, 233, 202, 120, 79, 34, 10, 6
Placed        1,225 / 824 / 963 / 988 (1st/2nd/3rd/4th)
Points        A 40.9, B 40.8 mean per seat
Ended         claim 50.17%, last seat standing 30.25%, threefold 17.75%, ply cap 1.82%
Machine       Apple M5 Pro, 18 cores, macOS, 20.12.2026
```

Engine A takes more first places and fewer second places, for the same number of points.
Neither toggle was run alone at fixed time.

The values for second and third place are on net-ffa1's scale, and FFAPointsGoal uses
them without a net too. With the hand evaluation on both sides, 5,000 nodes, seed 5 and
1,000 games, the two defaults gave +5.10 +/- 4.82 (Dist 0, 0, 0, 1, 5, 18, 180, 39, 7,
0, 0, 0, 0), so it stays on there.

The four fixed-node matches ran before two fixes to FFAPointsGoal that came out of review: a
capture that both mates and makes the claim paid the +20 to the wrong seat, and the
table mixed entries from searches with and without claims. Both cases are rare, and the
first differed in 2 of 221 positions built to provoke it. The fixed-time match ran on
the fixed build.

### FFA results up to v10: wrong winner rule, and from v9 on the wrong openings

Found on 20.12.2026. Three faults, and every FFA number below this entry has at
least one of them.

**The winner.** FFA is won on points (RULES.md 7). `game.ffa_score` ranked a seat
that was still alive above every eliminated one. In the v10 confirm the last seat
standing did not have the most points in 1,761 of the 6,771 games that were played to
the end.

**The openings.** `match.py --book` set the book in the main process only. Python 3.14
on Linux starts pool workers with forkserver, so they never saw it and played eight
random plies of `classic`. Sixty games sampled from each log were replayed from both
starts. In all eight v9 logs and all five v10 logs, 0 of 60 fit the book and 60 of 60
fit the random openings. The v8 logs fit the book 60 of 60. So the v9 and v10 FFA
results are for classic only, and nothing is known about the other four setups.

**The endings.** Nothing ended a threefold repetition or let a seat claim a win with a
21-point lead (RULES.md 7, 10.2). In the v10 confirm 3,229 of 10,000 games stopped on
the fifty-move rule or the ply cap. This one cannot be repaired from the logs, because
the games would have ended earlier.

The same games, scored again on points:

| match | as published | on points | 1st/2nd/3rd/4th on points |
|---|---|---|---|
| v8 net-ffa1 vs hand eval, movetime 100 | +106.05 +/- 5.55 | +101.67 +/- 5.58 | 4274/2388/1665/1673 |
| v9 FFALMP, 20,000 nodes | +121.23 +/- 5.36 | +120.84 +/- 5.28 | 4234/2740/1824/1202 |
| v9 FFALMR, 20,000 nodes | +46.67 +/- 4.99 | +47.73 +/- 5.03 | 3134/2625/2400/1841 |
| v9 FFAKillers, 20,000 nodes | +9.16 +/- 4.98 | +10.50 +/- 5.03 | 2698/2467/2429/2406 |
| v9 FFALMP, movetime 100 | +104.33 +/- 7.58 | +117.00 +/- 7.71 | 1543/1232/853/372 |
| v9 FFALMR, movetime 100 | +14.28 +/- 7.83 | +13.44 +/- 7.80 | 1060/1019/1012/909 |
| v9 FFAKillers, movetime 100 | +3.08 +/- 4.91 | +6.95 +/- 4.94 | 2607/2508/2452/2433 |
| v9 vs v8, movetime 100 | +168.75 +/- 5.47 | +167.98 +/- 5.35 | 4883/2719/1643/755 |
| v9 null, movetime 100 | -3.62 +/- 7.61 | -2.78 +/- 7.47 | 989/988/1012/1011 |
| v10 FFATimeFraction 15 vs 6 | +25.99 +/- 8.61 | +17.56 +/- 8.34 | 1157/964/911/968 |
| v10 FFATimeFraction 30 vs 6 | +53.40 +/- 8.31 | +41.42 +/- 8.06 | 1248/1050/857/845 |
| v10 FFATimeFraction 60 vs 6 | +64.22 +/- 8.39 | +50.56 +/- 8.14 | 1343/1004/838/815 |
| v10 FFA PartialDepth | -1.62 +/- 7.92 | -4.23 +/- 7.85 | 983/994/992/1031 |
| v10 vs v9, movetime 100 | +56.33 +/- 5.36 | **+42.47 +/- 5.11** | 3175/2536/2222/2067 |

No toggle changes its default. FFAKillers at movetime 100 is the one to look at again:
on points its interval no longer contains zero.

net-ffa1 was trained on labels with the survival rule in them, so the shipped FFA net
learned the wrong goal. That needs new games and a new net. FFA matches from here on
use the corrected rules and cannot be pooled with anything in the table. Teams games
now end on a threefold repetition too. Fewer than 1% of Teams games used to stop on the
fifty-move rule or the ply cap.

### Time use -- TimeFraction 90 + PartialDepth (Teams) and FFATimeFraction 60 CONFIRMED, default on

v9 left part of each move's time unused. A new depth only started while less than
45% (Teams) or 6% (FFA) of the move's budget was spent, and a depth the clock
cut off was thrown away. At movetime 200, v9 spent 147 ms a move in Teams and
29 ms in FFA (M5 Pro). With the v10 defaults it spends 203 ms and 139 ms.

Three setoptions, built default off and screened one at a time. In v10
PartialDepth became Teams only, and FFA got its own `FFAPartialDepth`:

- `TimeFraction` / `FFATimeFraction`: the fraction, in percent.
- `PartialDepth`: the root searches the last completed depth's best move
  first (a root hint in the C core), so when the clock cuts a depth off, every
  root move that finished is either that move or beat it one ply deeper. The
  best finished move is played instead of the previous depth's. Off, the root
  ordering and every node count are unchanged.

Instrument, the v9 confirm's: FIXED TIME, hash 16, `--workers 48` (nproc / 2)
on a 2x EPYC 7443 (Zen 3, AVX2, Ubuntu 26.04), `nets/bundle.txt` both sides.
Teams classic at movetime 200, FFA at movetime 100. FFA was meant to run on the
20,000-position book and ran on random classic openings instead (see the first entry).
Screens 4,000 games at seed 1; each mode's best was then confirmed against the
v9 defaults over 10,000 games at seed 2, so the confirm is not a replay of the
screen that picked it. `scripts/time-campaign.sh`, 17.12.2026, 3 h 33 min.

| | Elo | games | Dist |
|---|---|---|---|
| Teams TimeFraction 65 vs 45 | +13.64 +/- 9.84 | 4,000 | 29, 3, 217, 14, 431, 16, 221, 4, 65 |
| Teams TimeFraction 90 vs 45 | +20.26 +/- 9.82 | 4,000 | 40, 3, 178, 11, 431, 17, 261, 6, 53 |
| Teams PartialDepth, both at 90 | +46.93 +/- 10.10 | 4,000 | 17, 2, 178, 13, 383, 15, 299, 5, 88 |
| **Teams 90 + PartialDepth vs v9** | **+67.65 +/- 6.40** | 10,000 | 45, 9, 300, 27, 998, 32, 804, 23, 262 |
| FFA FFATimeFraction 15 vs 6 | +25.99 +/- 8.61 | 4,000 | 4, 17, 28, 61, 120, 112, 165, 148, 145, 92, 67, 31, 10 |
| FFA FFATimeFraction 30 vs 6 | +53.40 +/- 8.31 | 4,000 | 1, 4, 17, 33, 101, 116, 172, 164, 135, 117, 77, 43, 20 |
| FFA FFATimeFraction 60 vs 6 | +64.22 +/- 8.39 | 4,000 | 0, 9, 16, 40, 64, 102, 169, 156, 166, 132, 83, 44, 19 |
| FFA PartialDepth, both at 60 | -1.62 +/- 7.92 | 4,000 | 4, 13, 45, 79, 122, 150, 184, 145, 135, 62, 47, 12, 2 |
| **FFA 60 vs v9** | **+56.33 +/- 5.36** | 10,000 | 3, 19, 53, 106, 202, 258, 401, 409, 404, 294, 195, 108, 48 |

FFA placings, 1st/2nd/3rd/4th: 3619/2219/2108/2054 in the confirm; 994/996/
1001/1009 for PartialDepth, against 1,000 each if level.

**Teams: CONFIRMED, default on.** A higher fraction starts more depths that the
clock then cuts off, and PartialDepth plays the best move from those depths
instead of discarding them. **FFA fraction 60: CONFIRMED, default on.**
**FFA PartialDepth: NULL, default off**, as `FFAPartialDepth`. A likely reason,
not measured: one FFA ply costs ~17x the last, so a cut-off FFA depth has
rarely finished more than the hinted move.

Each screen's winner was picked as the best of several, so its number is biased
upward. Quote the confirms. The nulls are the v9 fixed-time nulls on the same harness (Teams
-3.56 +/- 9.91, FFA -3.62 +/- 7.61). FFA was not shown to level off at 60, the
highest fraction screened: 30 to 60 (+53.40 to +64.22) is inside the margins,
while first places rose 1,254, 1,419, 1,482. 80 and 100 are worth a screen. Every FFA toggle measured
before this ran on the old 6% clock (see the FFA killers entry) and may be
worth something different now.

**Known limit: these are MOVETIME results.** Under a real clock the budget is
`clock / 25 + 0.75 inc`, and spending more of it per move also spends more of
the game's time early. That needs a clock instrument in `match.py` and has not
been measured. Teams was measured on classic only, as v9 was.

### NNUE forward pass column-blocked on x86, plus VNNI -- two SHIPPED, bit-exact

Two commits in `nnue_eval_for`, x86 only; NEON and `-DNN_SCALAR` kept the row
loop (NEON until c4c3f63, "Five speed changes" above). Signature 597,933, every per-position count and perft 5 (93,846,865)
unchanged, full selftest green. A separate check compares C `tt_eval` with
Python `Net.evaluate` on 300 random Teams+FFA positions over all 19 shipped
nets, plus three synthetic full-range nets with all-(-128) and all-127 rows to
hit the maddubs extremes, in all four perspectives. It ran on the native
(AVX-512 VNNI), alderlake (AVX-VNNI only), x86-64-v3 (AVX2), x86-64-v2
(scalar fallback) and `-DNN_SCALAR` builds: 9,300 evals each, 0 mismatches.

**Column-blocked L2/L3 (AVX2).** The row loop paid a full 8-to-1 horizontal
reduction and a scalar crelu for each of the 64 outputs. With the weights
re-laid at load time so that block c is input bytes 4c..4c+3 of every row,
each step broadcasts four inputs and each int32 lane accumulates one output:
no reduction anywhere, and crelu is srai + two saturating packs + max(0) + one
permute over the 32 outputs at once. The signed extras go through madd_epi16
as int16 pairs. Nothing is cached; the extras-cache rejection above stands.

**VNNI.** Where the compiler has it, vpdpbusd replaces maddubs + madd + add
and has no int16 saturation constraint. With AVX-512 BW, zmm halves the
instruction count. vpdpbusd carries its ~5-cycle latency from one block to
the next, so the sums run in 4 (zmm) or 2 (ymm) independent chains. The
extras ride the same stream, offset by +128 to make them unsigned, with the
offset taken back out of the bias at load.

Sapphire Rapids Xeon, 4 vCPUs shared, load 18-32. `tt_bench_eval` ns/call
over the bench positions, best of 3 x 25 interleaved; the stage columns are
`tt_bench_nnue_stage` cumulative prefixes, read as differences. HEAD's L2
column absorbs ~8 ns of L1 crelu, which its truncated prefix lets the compiler
drop because nothing reads it:

```
build                          eval  L2 main  L2 extras  L3+out
HEAD, -march=native           298.7    177.2       26.6    95.0
column AVX2 (native build)    144.0     98.5        4.4    24.0
+ VNNI zmm (native build)      59.8     33.0        1.2    13.3
+ VNNI ymm (-march=alderlake)  86.2     55.4        1.1    15.0
```

CPU s per bench round, rotated order, best of 8, each run with a null:
HEAD -> both commits native **+30.19%** (null +2.20%); HEAD -> the AVX2 code
built x86-64-v3 **+19.25%** (same run). Commit 1 -> commit 2 native
+10.59%, but that run's null was -6.83%, so it does not resolve the VNNI step
alone. The first run implies about +9% (1.3019 / 1.1925), consistent with it
but not proof. AVX-VNNI ymm (alderlake build) against commit 1 native was
+0.17% in the second run: no full-bench effect seen, although the microbench
gain is clear. callgrind (x86-64-v3, so AVX2 only): nnue_eval_for 1,153.8M ->
675.2M Ir (-41.5%), libtetrarch -14.0%.

**Rejected inside this item:** chain counts other than the shipped ones
(zmm 2 / 8 chains 91.6 / 71.2 ns against 69.4 at 4; AVX-VNNI ymm 1 / 4 chains
132.4 / 106.8 against 91.3 at 2, where 4 spills on 16 registers). Skipping
all-zero 4-byte input blocks was not built: only 7% (net-v5) to 22%
(net-ffa1) of L2's input blocks are zero, against a mask-and-compress
overhead and a data-dependent trip count. The row-wise multi-row variant
(4-8 rows per pass with one combined hadd tree) was not built either:
the column form needs no reduction at all, so it dominates it.

Not measured: Apple NEON, which these two commits did not touch. The Teams/FFA split was not
measured separately here, and the AB box is NEON, so none of this moves its
numbers.

### Reverse futility and null-move pruning in Teams -- both CONFIRMED, default on

`setoption name RFP` (`RFPMaxDepth` 3, `RFPMargin` 150 per ply) and
`setoption name NullMove` (`NullMoveMinDepth` 3, `NullMoveR` 2, +1 from depth
7), Teams only, both default **on** (below). They share one static evaluation, read
only when one of them is on. A pass expires the passer's en-passant offer,
zeroes `halfmove` so no repetition is scored through it, never follows another
pass, is refused in check and to a seat down to king and pawns, and never
returns a mate score.

Cheap readings, no games: 300 Teams positions (book + 0-49 plies of default
self-play), the net bundle, 16 MB, table cleared per position. "Regret" is the
20,000-node move's value against a 400,000-node default search's move, each
valued by a 150,000-node search of the child; paired against base, negative
is better.

| | mean depth @ 20k | ID nodes to d6 | regret vs base (cp) |
|---|---:|---:|---:|
| base | 4.72 | 7,747,172 | -- |
| RFP margin 150, d <= 3 | **5.45** | 3,651,572 (47%) | -10.7 +/- 21.2 |
| RFP margin 100 | 5.68 | 2,789,879 (36%) | -25.3 +/- 22.6 |
| RFP margin 250 | 5.18 | 4,795,346 (62%) | +1.2 +/- 18.2 |
| RFP d <= 2 | 5.41 | 3,822,605 (49%) | -9.2 +/- 21.3 |
| NullMove R2, d >= 3 | 4.95 | 5,400,719 (70%) | -3.2 +/- 14.4 |
| NullMove R3 | 5.01 | 5,278,763 (68%) | +6.2 +/- 15.6 |
| NullMove d >= 4 | 4.87 | 6,073,035 (78%) | +3.3 +/- 10.3 |
| RFP + NullMove | 5.63 | 3,002,185 (39%) | -13.8 +/- 21.5 |

(+/- is one standard error here, not the 95% interval match.py prints.) The
regret instrument cannot resolve anything below ~20 cp; the depth column is the
firm reading.

**Pre-screens, not screens** -- fixed nodes 20,000, classic, random openings,
net bundle both sides, 2 workers on a shared 4-core box:

```
RFP       +110.41 +/- 38.06   400 games, Dist 4, 0, 7, 3, 25, 6, 33, 4, 18
NullMove   +32.23 +/- 35.25   400 games, Dist 5, 3, 14, 2, 36, 4, 25, 2, 9
```

Why to distrust the RFP number before the confirm: it is FIXED NODES, and RFP
spends an evaluation at every shallow interior node it tests -- time that a
node count does not see. Fixed time is the instrument that decides it, and 100
should be a second margin arm.

Null move is the one to expect little from, and the 4PC reason is structural:
a pass hands ONE opponent a tempo and then the passer's partner moves, so the
threat it tests is a quarter of a round, and at median depth 4-5 a reduction of
R=2 leaves a null search of one or two plies -- one opponent move and a
quiescence. It is in because its cost to keep dormant is one branch.

**Fixed-nodes A/B, 5 Nov.** Teams / classic, go nodes 20,000, net-v5 both
sides, 10,000 games each, `--workers 0` on a 2x EPYC 7443 (Zen 3, AVX2).
NullMove is measured on top of RFP, since RFP confirmed first:

| | Elo | Dist |
|---|---|---|
| RFP vs default | **+133.95 +/- 7.00** | 14, 6, 172, 50, 664, 85, 953, 72, 484 |
| RFP + NullMove vs RFP | **+20.28 +/- 6.54** | 97, 17, 499, 73, 902, 98, 613, 35, 166 |

Both CONFIRMED at this instrument.

**Fixed-time A/B for RFP**: movetime 200, net-v5 both sides, 4,000 games,
`--workers 48` (nproc / 2) on the same box:
**+155.54 +/- 11.10**, Dist 4, 0, 51, 8, 258, 11, 433, 11, 224.
**RFP: CONFIRMED at both instruments, default on.** The caution above was
wrong in direction: the clock gained more than the node count did, so the
extra evaluation is repaid by the subtrees it never enters. Margin 100 was
tried later and is no gain ("Tried for v12 and not used").

**Fixed-time A/B for NullMove on top of RFP**, same instrument:
**+27.33 +/- 10.09**, Dist 33, 1, 193, 13, 398, 18, 271, 4, 69.
**NullMove: CONFIRMED at both instruments, default on.** The structural
argument below expected little; the games disagree. Null move beat the structural argument against it here; whether it does on
the clock is the open question.

### Measured and not built: what the other textbook items read here

Same positions and instruments as above; none committed.

| item | reading | verdict |
|---|---|---|
| aspiration windows | root score moves a median **86 cp** between consecutive ID iterations, >50 cp 64% of the time, >100 cp 45% (420 transitions into depths 4-6) | a +/-50 window fails two times in three; re-search cost is PVS's problem again. Not built |
| check extension (+1 ply in check) | depth @20k 4.72 -> 4.54, ID nodes +32%, regret **+31.7 +/- 16.9** cp worse | checks come from three seats; extending them is the opposite of what buys depth here |
| internal iterative reduction (depth >= 4, no table move) | ID nodes 95%, depth 4.72 -> 4.73, regret +17.3 +/- 12.2 worse | dropped; recorded at the site |
| depth-preferred table replacement | at a 1 MB table, ID nodes 96%, depth 4.71 -> 4.72 | at 16 MB a 20k-node search does not fill the table; only a long fixed-time game could show it |

### FFA killers, LMR and LMP in the paranoid search -- FFALMP and FFALMR CONFIRMED, default on

`setoption name FFAKillers`, `FFALMR`, `FFALMP`; FFALMP and FFALMR default
**on** (below), FFAKillers default **off**. The
paranoid loop had none of the Teams search's shallow pruning, and a ply there
costs a median 17x the last against Teams' 3.5x -- the regime where LMR and LMP
each bought Teams about a ply. They reuse the Teams tables and parameters
(`LMRMinDepth`/`LMRMinMove`, `LMPMaxDepth`/`LMPBase`); killers reuse the
per-ply slots, which in a paranoid tree are per seat while all four live.

Cheap readings, no games: 200 FFA positions (book + 0-79 plies of default
self-play), net-ffa1, 16 MB, table cleared per position.

| | mean depth @ 20k nodes | ID nodes to depth 4 | agrees with 400k-node base |
|---|---:|---:|---:|
| base | 3.11 | 11,883,965 | 45.0% |
| FFAKillers | 3.12 | 10,970,400 (92%) | 44.5% |
| FFALMR | 3.76 | 1,949,528 (16%) | 44.0% |
| FFALMP | 4.16 | 633,815 (5%) | 49.5% |
| LMR + LMP | **4.97** | 237,384 (2%) | 46.5% |
| all three | 5.06 | 222,059 (2%) | 50.0% |

**At the fixed-nodes instrument the FFA search does not finish one round**
(3.11 plies): the root seat never sees its own next move. LMR + LMP moves that
to five plies. Agreement with a deep search does not separate the rows -- an
oracle running the prunings itself puts every row at 32.5-35.0% -- so it is
reported, not leaned on.

**A pre-screen, not a screen**: LMR + LMP vs default, fixed nodes 20,000, FFA
book, both sides net-ffa1, 2 workers on a shared 4-core box, stopped at its
time limit:

```
Elo   | +205.78 +/- 47.12   (37 complete rotations)
Dist  | 0, 0, 0, 0, 0, 2, 1, 3, 6, 8, 8, 5, 4
A pl. | 86/32/19/11  (1st/2nd/3rd/4th)
Games | 148, 259.66 plies mean
```

148 games is a direction, not a number. Why to be suspicious of its size: at
20,000 nodes the default is under a round deep, so this instrument is close to
the worst case for the baseline; at movetime 100 the default reaches about 4.0
and the gap should shrink. The pruning at an opponent's node is OPTIMISTIC
for the root (it assumes that seat misses a late quiet move), which paranoid's
pessimism may or may not absorb -- the games are what says. Killers alone are
an ordering change (selftest checks the value is exact against the paranoid
oracle) worth 8% of nodes here and 41% on the bench's FFA position with
net-v5; screen them separately or not at all.

**Fixed-nodes A/B, 5 Nov.** One toggle at a time, each on top of the ones
already confirmed: FFA (random classic openings, not the book: see the first
entry), go nodes 20,000, net-ffa1 both sides, 10,000 games
each, `--workers 0` on a 2x EPYC 7443 (Zen 3, AVX2).

| | Elo | 1st/2nd/3rd/4th (A) |
|---|---|---|
| FFALMP vs default | **+121.23 +/- 5.36** | 4450 / 2408 / 1862 / 1280 |
| + FFALMR vs FFALMP | **+46.67 +/- 4.99** | 3131 / 2595 / 2424 / 1850 |
| + FFAKillers vs both | **+9.16 +/- 4.98** | 2647 / 2507 / 2439 / 2407 |

Dist, FFALMP: 0, 3, 8, 44, 98, 146, 289, 383, 448, 446, 344, 198, 93;
FFALMR: 0, 6, 59, 114, 205, 295, 443, 392, 419, 296, 183, 70, 18;
FFAKillers: 5, 28, 91, 170, 299, 356, 455, 409, 337, 182, 107, 52, 9.

All three CONFIRMED at this instrument, and the pre-screen's direction holds:
LMP alone carries most of it. As predicted above, 20,000 nodes is close to the
baseline's worst case, so these magnitudes are upper bounds for the clock.

**Fixed-time A/B, 5 Nov**, the confirm instrument: movetime 100, same book and
nets, `--workers 48` (nproc / 2) on the same box, the same stacking rule.

| | Elo | 1st/2nd/3rd/4th (A) | games |
|---|---|---|---|
| FFALMP vs default | **+104.33 +/- 7.58** | 1437 / 1283 / 873 / 407 | 4,000 |
| + FFALMR vs FFALMP | **+14.28 +/- 7.83** | 1096 / 972 / 1016 / 916 | 4,000 |
| + FFAKillers vs both | +3.08 +/- 4.91 | 2518 / 2553 / 2477 / 2452 | 10,000 |

Dist, FFALMP: 0, 0, 3, 19, 38, 64, 137, 164, 204, 175, 131, 55, 10;
FFALMR: 6, 10, 24, 65, 113, 139, 199, 154, 136, 85, 48, 17, 4;
FFAKillers: 11, 33, 82, 191, 306, 354, 472, 391, 343, 179, 99, 30, 9.

**FFALMP: CONFIRMED at both instruments, default on.** The clock kept 86% of
the node-count gain. **FFALMR: CONFIRMED at both, default on**, but the clock kept under a
third of it (+46.67 -> +14.28): with LMP already on, the reductions buy less.
**FFAKillers: CONFIRMED at fixed nodes, NULL at fixed time, default off.**
Reordering saves nodes, and the clock does not see the saving.

These ran on the FFA clock as it stood, which used a small part of movetime
(FFA_NEXT_DEPTH_FRACTION 0.06). v10 raised it to 0.60 ("Time use" above), which
changes what every FFA toggle is worth; re-measure.

### Bit-exact speedups, 26 Sep -- three shipped, one CLOSED PRE-A/B

Four items from the audit's speed section, each bit-exact: every bench
position's node count unchanged (49806 / 189492 / 111487 / 190997 / 56151,
signature 597,933), perft 5 over the bench positions unchanged at 93,846,865,
selftest green. No A/B is needed for correctness; the Elo is the audit's
exchange-rate estimate, not a measurement.

Instrument: CPU seconds per bench round, not wall clock. The bench does a fixed
node count, so preemption inflates wall time but not CPU time; interpreter
start-up cancels as the slope between 3 and 18 rounds; minimum over 5 reps;
**variant order rotated every rep**. Each run carries a null, a byte-identical
copy of the baseline built separately. Apple M-series, 18 cores (6+12), load ~7.

| item | Teams | FFA | mixed | verdict |
|---|---:|---:|---:|---|
| null (baseline copy) | +0.10% | +1.42% | +0.62% | |
| FFA accumulator carry across elimination | -- | +2.43% | +0.37% | SHIPPED, within noise here |
| per-seat occupancy bitboard in tt_gen_pseudo | **+14.27%** | +1.66% | **+10.75%** | SHIPPED |
| NNUE L2 stride split | +2.25% | **+6.80%** | +2.92% | SHIPPED |
| all three together | **+17.92%** | **+9.36%** | **+19.38%** | |
| NNUE extras cache | -- | -1.7 to -4.4% | ~0 to -3% | **CLOSED PRE-A/B** |

The extras-cache figure is the building subagent's, on two rotated runs with
nulls of +0.06% and -4.16%; a build of all three shipped items plus the cache
was 2% slower than the three alone on the same interleaved run. It is slower
because the tail it removes was free (see the correction below) and the cache
adds a tag check plus a dependent load on the accumulation's critical path, and
in FFA `points[]` moves on every capture so the tag misses constantly. That is
an Apple NEON result: on a core where the scalar tail does not issue under the
dot, the cache could pay. Re-measure before generalising it.

**Why the order rotation is in the instrument.** The first harness ran the
variants in a fixed order each rep. The first process of a rep pays cold caches
and the frequency ramp, so a byte-identical copy of the baseline, run second,
measured **+9.44%** purely for its slot. Every number taken that way is biased
toward whichever variant is not first, and the prior prototype figures for
these items were taken under that class of error at load 16. With rotation the
nulls fall to the table's +0.1 to +1.4%.

The occupancy bitboard is node-identical by construction: words are walked low
to high and ctz takes the low bit first, so squares come out in the old scan's
ascending order and the move list is identical element for element. It does not
need pick_move's tie-break fixed to hold.

### Where nnue_eval_for actually spends its time

The audit called this the highest-value unmeasured thing: 42.6% of the bench
and 74.3% of an FFA search, three items touching it, and no breakdown. Here is
one. `tt_bench_nnue_stage` runs the function truncated at each stage as a
CUMULATIVE PREFIX, so a stage's own cost is the difference between two runs and
every stage is priced with the cache state the real function gives it. The
full prefix agrees with `tt_bench_eval` to 0.5% (102.1 against 101.5 ns), which
is what says the copy is measuring the same thing.

200,000 calls, best of 5, interleaved. Teams and FFA are within 0.2 ns of each
other at every stage -- the evaluation does not know which mode it is in.

```
stage                      ns/call    share
accumulator + flush            0.5     0.5%
crelu over L1 (256)            0.5     0.4%
nn_extras (7)                  0.3     0.2%
L2: 32 rows x 256-dot         82.7    78.6%
L3: 32 rows x 32-dot          18.3    17.4%
output + shift                 3.0     2.8%
TOTAL                        105.1   100.0%
```

**L2 is 78.6% and L3 is 17.4%. Everything else together is 1.1%.** Splitting L2
further: the 256-wide dot is 73.1 ns (71.3% of the whole evaluation) and the
seven-value scalar tail is 7.2 ns (7.0%).

Three things follow, and they change the priority of filed items:

**CORRECTED (26 Sep): the extras tail's 7.0% did not convert.** This paragraph
originally read the tail as ~3.0% of a Teams search and recommended caching it
first. Caching it was then built and measured (below) and came out 1.7 to 4.4%
SLOWER in FFA. The stage table measures a truncated function, so it counts a
stage's issue slots, not its place on the critical path: in the real loop the
seven scalar multiply-adds are independent of the 256-wide dot and issue
underneath it for free. Read every share in the table above as an upper bound
on what removing that stage can buy, not as the saving.

**Widening L1 to 512 is not "the 2 MB weight table gets bigger".** It doubles
the input to L2, which is 78.6% of the evaluation and the only stage that
scales with L1. The accumulator, crelu and extras that people picture when they
think about L1 are jointly 1.1%. Price that item against 78.6%, not against
the file size.

**The accumulator costs nothing HERE, and that is not the same as costing
nothing.** These calls repeat on one position, so `nn_acc_key == b->key`, no
refresh fires and the pending queue is empty. The incremental upkeep is paid by
nn_toggle inside tt_make, which this does not measure and which the lazy
accumulator work (+63.37 +/- 4.68) was about. Read 0.5 ns as "the evaluation
does not re-derive the accumulator", not as "accumulators are free".


### Epoch counts: FFA overfits early, Teams is unknown

Held-out loss only, no games. Both come from the generation-9 and FFA
generation-1 caches on one GPU session, and neither needs an A/B to be read.

**FFA overfits almost immediately.** Best epoch by held-out loss, 8-epoch runs:

```
f05   lambda 0.5    epoch 1        f10   lambda 1.0    epoch 4
f07   lambda 0.7    epoch 2        fs1   lambda 0.7    epoch 1   (seed 1)
f085  lambda 0.85   epoch 4        fs2   lambda 0.7    epoch 2   (seed 2)
```

net-ffa1, which ships, picked epoch 2 of 8. Every run agrees within a couple of
epochs and held-out loss climbs monotonically after.

**Forty epochs bought nothing.** f40s1 is lambda 0.7 at seed 1 run to 40
epochs; it selected **epoch 1 of 40**, and `nets/net-f40s1.nnue` is
byte-identical to `nets/net-fs1.nnue` -- md5 611e13f06b41918fd802f4311aac599b
for both, and for `nets/ffa_f40s1/net-epoch01.nnue`. Thirty-nine epochs of GPU
time produced a file that already existed. The 8-vs-40 comparison is not close
in FFA; it is void, because there is nothing to compare.

**CORRECTED (22.12.2026): the Teams epoch count is not known.** This paragraph
said that 8 epochs is too few for Teams, because all three Teams runs picked
epoch 8 of 8. That came from copies in the data. `gen_data.py --book` started
the book again when the games ran past its end, and a book game has nothing
random in it, so `games_v9.jsonl` holds 250,000 lines and **150,000 distinct
games**. 3,893 of the 5,000 held-out games (78%) were in the training part too.

On the held-out games without a copy, scored on the rows of the side to move,
the best epochs of the three lambda runs are 1, 6 and 6, and the curves are
nearly flat. That supports neither more epochs nor fewer. It needs a training
run without the copies. `train.py` now leaves copies out, and `gen_data.py`
refuses a book run that is longer than its book. The FFA data has no copies.

**Held-out loss does not compare ACROSS lambda.** Different blends are
different targets, so f085's 0.00570 and f07's 0.00812 are not on one scale.
Only the epoch each run chose transfers.

### VOID: the first screen attempt died on a process limit

The three Teams nets were screened on the GPU box and every game was lost:
4,999 of 5,000 records carry `engine start: BlockingIOError(11, Resource
temporarily unavailable)` or `engine died`. That is fork() refusing. A worker
holds one Python process plus one engine per side, each engine being
`sh -c python3`, so five processes in Teams and nine in FFA; ninety-six workers
wanted 480 and the container's pid limit said no.

Logs kept as `runs/ab/VOID_*_pidlimit.jsonl` and `runs/logs/VOID_SWEEP.txt`.
match.py now caps `--workers 0` against RLIMIT_NPROC and says so on stderr
rather than losing an hour of games to a limit nobody checked.


### Net v9 retrained with the split and E-01 fixes -- REJECTED

| | fixed nodes 20,000 | fixed time 200ms |
|---|---|---|
| Elo vs net-v5 | **-14.46 +/- 6.33** | **-31.77 +/- 6.40** |
| Games | 10,000 | 10,000 |
| Dist | 142, 29, 579, 109, 938, 110, 475, 26, 92 | 171, 26, 682, 79, 960, 52, 434, 11, 85 |

**CORRECTED (22.12.2026):** the file has 250,000 lines but 150,000 distinct
games, and 125,000 of those are generation 7's (see the epoch counts above). The
match results stand for the nets that were played. A Teams net from 250,000
different games has not been trained yet.

The same 250,000 games the original net v9 was trained on, retrained with the
two bugs that were live through all five failed generations now fixed: the
validation split leaked across games, so the epoch table chose on a number that
did not mean what it said, and E-01 had the extras arriving at the wrong scale.

**The fixes were not the cause.** The original v9 measured -71.36; this reads
-31.77 at fixed time. That is a large move and the fixes are worth having, but
generation 9 data still does not produce a net that beats net-v5, so whatever
stopped the loop compounding after v5 is something else.

**This is not a clean test, and the gap should not be quoted as the value of
the fixes.** The retrain ran 2 epochs where the original ran 8 -- the box died
during epoch 3 and 39 minutes an epoch made restarting a bad trade. Validation
was still improving from epoch 1 to 2 when it stopped, so the net is
undertrained rather than converged. A fair comparison needs the same 8 epochs
and is waiting on a GPU box.

What this does close: five generations were blamed on two bugs, and the bugs
are not enough. The next hypothesis has to be about the data or the recipe --
self-play from a strong teacher losing diversity, the lambda blend, or the
capacity of a 3840-256-32-32-1 net on this distribution -- not about the
trainer being broken.


### Net v0 -- REJECTED

| | |
|---|---|
| Mode / Setup | Teams / classic |
| Instrument | fixed nodes 20,000 |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **−40.13 ± 7.01** |
| Dist | 253, 11, 731, 48, 857, 30, 449, 7, 114 |

Measured against the throwaway hand eval, one `setoption` apart on an identical
binary. Rerun after the rotation fix; an earlier run against the biased harness
read −14.74 ± 8.25 and is void.

**Not promoted.** Net v0 was bootstrapped off the hand eval, so it was trained
to imitate a teacher it then has to beat -- and on that teacher's own metric it
scored 0.885 correlation against the hand eval's 0.947. Losing to the teacher
is a normal first-generation outcome, not a defect. The route forward is a
second generation (regenerate data with a net playing, retrain), not a tweak.

The net stays in `nets/` so the result is reproducible.

### Net v1 -- NOT promoted, but the pipeline works

| | |
|---|---|
| Mode / Setup | Teams / classic |
| Instrument | fixed nodes 20,000 |
| Games | 2,000 (500 openings × 4) -- screen only |
| Elo | **−2.26 ± 15.58** |
| Dist | 42, 2, 102, 3, 196, 7, 115, 1, 32 |

| | net v0 | net v1 |
|---|---|---|
| Elo vs hand eval | −40.13 ± 7.01 | **−2.26 ± 15.58** |
| teacher | v0 engine | v5 engine |
| budget | 5,000 nodes | 20,000 nodes |
| teacher mean depth | ~3.7 | 5.09 |
| teacher quiescence | stood pat through checks | sees evasions and mates |
| positions | 3.9 M | 9.19 M |

**Roughly +38 Elo of net quality**, and the net now evaluates about as well as
the hand eval per node. Not promoted: at the time it was also **2.84× slower**
per node, which loses at any real time control regardless of the fixed-nodes
result.

No 10,000-game confirm was run. Every decision is the same whether the true
value is +13 or −18 -- do not promote, fix the speed -- so the games were spent
on the accumulator instead.

Training stopped improving at **epoch 5** (val 0.02690) while train loss kept
falling to 0.02323 by epoch 8. That is overfitting, not the underfitting v0
showed, so more epochs is the wrong lever and more data is the right one.

**Why parity was the expected ceiling, not a disappointment.** Both v0 and v1
were labelled by the *hand eval* playing, because `gen_data.py` had no way to
load a net until now. A student trained on a teacher's own search scores
converges on that teacher. Generation 2 is the first run where a net plays,
and it is the first real test of whether the loop compounds.

### Net v2 -- VOID, and so is the analysis that went with it

Rejected at -224.46 +/- 18.74 against the hand eval and -226.78 +/- 18.20
against net v1, and a long post-mortem here concluded that self-labelling was
"degenerative" and named two mechanisms for it.

**All of it is void.** The data was generated by an engine whose NNUE
accumulator was corrupted from the second move of every game (see the
accumulator entry below), so net v2 learned from labels a broken evaluator
produced. Net v4 repeats the method exactly, same lambda, same node budget, on
an engine that is not corrupting itself, and comes back **+93.95** instead of
-225.

The target-collapse statistics quoted at the time were real properties of the
files; the files were rubbish. The conclusion drawn from them was wrong in
every particular, and is kept here only because a campaign record that deletes
its mistakes is not a record.

`nets/net-v2.nnue` stays so the finding is checkable: its evaluations have
stdev 177 where every sound net sits near 380.

### Net v4 -- CONFIRMED, and the engine now plays with it

| | fixed time (movetime 200) | fixed nodes (20,000) |
|---|---|---|
| vs hand eval | **+76.79 +/- 6.87** | **+135.19 +/- 7.36** |
| games | 10,000 | 10,000 |
| screen was | +81.18 +/- 16.22 | +140.01 +/- 16.97 |

Both confirms landed inside their screens. Fixed TIME is the one that decides
what ships, and it is the smaller number for the obvious reason: the net costs
1.37x per node, so about 58 Elo of the fixed-node advantage is spent buying
back the depth it loses. It keeps well over half.

**The instrument was certified first.** Every fixed-time result in this file
rests on an instrument that had never had a null run on it. It has now:
**-10.77 +/- 13.96** over 2,000 games, 1.5 sigma, inside noise. (That figure is
already the corrected reading -- `1.96 * 10.77 / 13.96` -- unlike most sigma
counts in this file. Do not "fix" it.) Weaker than the
fixed-nodes null (-2.64 +/- 6.24) because it is a fifth of the games -- fixed
time costs 5.6x the wall clock per game. Worth noting the sign: the null
disadvantages engine A slightly, and every fixed-time result here is positive
FOR engine A, so if that bias is real it understates the gains rather than
inventing them.

Released as **v6**, the first release to change the evaluation rather than the
search, and the first since v0 where a fresh clone plays differently.

### Net v4 vs net v1 -- the loop compounds at both instruments

| | Elo | games |
|---|---|---|
| fixed nodes | +93.95 +/- 14.81 | 2,000 |
| fixed time | **+90.22 +/- 15.13** | 2,000 |

The generational gain is not a fixed-nodes artefact: it survives a clock
almost undiminished. That is what justifies spending server hours on
generation 5 with net v4 teaching.

### Lambda -- CLOSED at 0.7, and now closed from both sides

The original closure tested only arms BELOW 0.7 and called it settled. That was
not a closure, it was a default nobody had probed upward: every measurement
pointed the same way, which is exactly the shape that hides an optimum further
along. An 0.85 arm was later run on generation 6's data and lost -40.52 +/-
4.66 against v5, where the same data at 0.7 lost -30.29 +/- 4.65. Worse on
both sides, so 0.7 stands, now on evidence rather than on the absence of it.

The reasoning that motivated the 0.85 arm was wrong and worth writing down:
generation 6's labels come from an 18,000-node search rather than 7,500, so
the evaluation half of the target should be more trustworthy and deserve more
weight. It does not, or that is not what limits the blend.

One trap in reading those runs: losses at different lambda are not comparable.
0.85 reached a held-out loss of 0.01857 against 0.7's 0.02621 and played 10
Elo worse. Lambda changes the target itself, and sigmoid(eval) is easier to fit
than a game result, so a higher lambda buys a lower number mechanically.

Three arms trained from one cache, played head to head against 0.7:

| arm | Elo vs lambda 0.7 | games |
|---|---|---|
| lambda 0.30 | **-94.51 +/- 15.08** | 2,000 |
| lambda 0.15 | **-124.60 +/- 15.58** | 2,000 |

Monotone: the more weight on the game result, the worse. It tracks the
evaluation spread exactly -- stdev 390 at 0.7, 287 at 0.3, 227 at 0.15 -- and
the reason is that a game result is a 0/1 signal carrying no magnitude, so
leaning on it teaches a win-probability shape with less centipawn range.

This is the opposite of what the VOID net v2 post-mortem predicted, which is
the third of its conclusions to be overturned by a measurement. Lambda stays
0.7 and needs no further arms.

### VOID: the mobility rejection measured a margin, not a term

The rejection below stands as a record of what was run, but it did not measure
mobility. With LazyEval on -- the default since v3 -- every stand-pat the search
sees goes through `tt_eval_bounded`, whose full path returned
`material + hand_danger(b)`. `hand_mobility` was only ever added by `hand_eval`,
reachable solely from the MAX_DEPTH cap. So turning Mobility on changed exactly
one thing in the searched tree: `lazy_margin` widened from 384 to 1,344, making
the confirmed +42.88 lazy bail fire less often, while the term contributed
nothing.

Both arms of that campaign therefore measured a widened lazy margin. The term
now runs (`tt_eval_bounded` adds it when the toggle is on, verified: the tree
is byte-identical with Mobility off and moves with it on), so mobility has
never actually been screened and would need a fresh campaign to reject.

### Mobility in the hand eval -- REJECTED at both instruments (VOID, see above)

| | Elo | games |
|---|---|---|
| fixed nodes | -10.60 +/- 14.62 | 2,000 |
| fixed time | **-42.42 +/- 14.35** | 2,000 |

Split across both instruments on purpose, and the split is what makes the
verdict clean. At fixed nodes it is inside noise: **the term does not improve
the evaluation at all**, before any question of cost. At fixed time it loses
clearly, which is the cost arriving on top -- its own, plus the lazy-eval
margin widening from 384 to 1344.

So this is not "a good term that is too expensive", and tightening the bound
would not rescue it. The chess.com console dump that motivated it carries
mobility as its largest positional term; ours reproduces none of that value,
which says the useful thing is in HOW they compute it, not in the fact of
counting reachable squares.

Left in, default off, with this result attached.

### Net v4 -- the loop compounds

First generation trained on data a *net* produced, from an engine that was not
corrupting its own accumulator. 149,986 games played by net v1 at 20,000 nodes,
12.31 M positions, lambda 0.7, best held-out loss at epoch 6 of 24.

| opponent | Elo | games |
|---|---|---|
| net v1, its own teacher | **+93.95 +/- 14.81** | 2,000 |
| hand eval | **+140.01 +/- 16.97** | 2,000 |

About 6.3 and 8.3 sigma as written -- `Elo / margin`, so 12.4 and 16.2 read
correctly -- against a null of -2.64 +/- 6.24.

**Phase 4's gate is met.** A net beats the evaluation it was written to
replace, after v0 at -40.13 and v1 at -2.26. More than that, generation N+1
beat generation N, which is the mechanism the whole NNUE phase rested on and
which had never once been demonstrated.

Both numbers are FIXED NODES. The net is 1.37x slower per node, so a
fixed-time result is what decides whether it ships, and these are screens at
+/-15 to +/-17 rather than confirms.

Transitivity does not close: v1 was -2.26 against the hand eval and v4 is
+93.95 against v1, predicting about +92, but v4 measured +140 against the hand
eval. Elo is not transitive across different opponents, so "+140" is
specifically versus the hand eval and not a rating.

Three lambda arms were trained from the same cache. Their evaluations are
progressively flatter as lambda falls -- stdev 390 at 0.7, 287 at 0.3, 227 at
0.15 -- which is the opposite of what the void v2 analysis predicted, since the
game result is a 0/1 signal carrying no magnitude. Only 0.7 has been played;
the others are unmeasured.

### Mobility in the hand eval -- built, NOT screened

`setoption`-free constant in `eval_hand.py`, C toggle default **off**.

The reference implementation's own evaluation, read out of its browser
console, carries mobility
as its largest positional term, larger than king safety. This had none:
material and a king-danger count were the whole eval. Counted per piece and
capped, pawns and kings excluded.

The cap is not an optimisation. It is what gives the term a provable maximum,
and lazy evaluation is sound only while the margin it bails on bounds
everything the cheap half omits. Turning mobility on widens that margin from
384 to 1344, so it bails far less often: **mobility has to pay for weakening a
confirmed +42.88 feature as well as for its own cost.**

The bound is loose. Observed swing over 30 midgames is +/-75 against a provable
maximum of 960, so tightening it is the obvious follow-up if a fixed-time
result comes out close.

Not yet played a game.

### Incremental NNUE accumulator -- infrastructure, no version number

Not an A/B: with no net loaded not a line of it runs, so the default build is
untouched and every pin is unchanged.

| | NNUE nps | vs hand eval |
|---|---:|---|
| full refresh per eval | 448,411 | 2.84× slower |
| incremental | 918,768 | **1.37× slower** |

A 2.07× speedup of the evaluation path. The 2.84× tax was unconditional, so
before this no net could ship on a fixed-time control however well it
evaluated.

Gated by `tt_nnue_acc_matches` against a rebuild -- perft and node pins cannot
see a wrong accumulator, because it changes evaluations rather than the shape
of the tree.

### Killers -- CONFIRMED, default on

| | |
|---|---|
| Mode / Setup | Teams / classic |
| Instrument | fixed nodes 20,000 |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **+50.42 ± 6.41** |
| Dist | 57, 8, 388, 31, 969, 47, 763, 21, 216 |
| Null on the same harness | −2.64 ± 6.24 |

Two killer moves per ply, `setoption name Killers`, default **on**. About 8σ; screened at
+40.66 ± 14.50 over 2,000 games first, and the confirm came in higher rather
than regressing to zero.

The search previously had no quiet-move ordering at all -- TT move, MVV-LVA
captures, then generation order -- so this closed the largest single ordering
gap. Fixed-depth node counts fell to 28.0% of the unordered tree over five
setups to depth 5, and `SEARCH_PINS` in `selftest.py` was re-measured with it
on.

The toggle stays so it can be switched off for a future A/B.

### History heuristic with a malus -- CONFIRMED +176.50 +/- 7.22 at fixed time, default on

`History` and `HistoryMalus`, Teams only, both default **on** since 25.12.2026. How it
works and the screens are at the end of this entry. The confirm, both options on against
both off, same tree otherwise:

```
Instrument  Teams, movetime 200, classic, net-v5, hash 16, 48 workers, EPYC 7R32, seed 121
Elo         +176.50 +/- 7.22 (2500 complete rotations)
Games       10,000   score 7,342.00 (73.4%)
Dist        3, 0, 83, 8, 653, 18, 1035, 18, 682
```

Fixed time gives more than the +118.72 of the screen, although the options cost speed. So
the log was checked: 9,996 of the 10,000 games differ, no score contradicts how its game
ended, both teams gain about the same (0.69 to 0.79 for each team and rotation), and so do
both halves of the match (0.740 and 0.729). It does not come from more thinking time: over
27 positions at movetime 200 on an M5 Pro a move took 151 ms with the options and 172 ms
without, and the mean depth was 9.93 against 10.44. The better choice among quiets is worth
more than that half ply.

The bench goes from 147,184 to 127,502 nodes. With history on, killers no longer shrink
the start position at depth 6 (12,985 nodes with them, 12,096 without). Whether they still
gain Elo beside history has not been measured.

**The first look, before the malus.** `setoption name History`, at that time default
**off**. Correct and verified (off is
byte-identical to the pinned tree, the toggle reaches the search, the dormant
code costs −0.1% NPS, inside noise). It has not been A/B'd, deliberately.

Node reduction at fixed depth, classic + modern:

| depth | off | on | |
|---:|---:|---:|---|
| 5 | 143,774 | 137,715 | 95.8% |
| 6 | 513,485 | 515,979 | 100.5% |
| 7 | 2,704,547 | 2,271,372 | 84.0% |
| 8 | 19,447,589 | 16,318,517 | 83.9% |

History only starts paying at depth 7. But at the campaign instrument of
**20,000 nodes the search reaches median depth 4** (range 3-5) -- one full round
of four seats. In that regime the feature does nothing, so a screen there would
measure noise and return a confident null about a feature that was never
engaged.

Depth against budget, classic, 16 positions:

| nodes | median depth | s/move |
|---:|---:|---:|
| 20,000 | 4 | 0.02 |
| 100,000 | 5 | 0.07 |
| 300,000 | 5 | 0.22 |
| 1,000,000 | 6 | 0.71 |

Reaching depth 7 needs roughly a million nodes a move, which is ~35× the
current cost per game. Worth spending once there is a reason to believe the
engine plays there; not worth spending to confirm a null.

Left dormant with this note attached, per the doctrine on closing a
structurally dead gate before spending A/B time.

**Reopened 22.12.2026, with a malus.** `setoption name HistoryMalus` (needs
History on): a cutoff also counts against every quiet that was
tried before it, so scores go below zero and late move pruning keeps better
quiets. The gate above was measured before late move pruning, null move and
reverse futility; today a 20,000-node search is deep enough for the table to
fill. Screens of a prototype, Teams, 20,000 nodes, 2,000 games each, against
the same tree with both options off:

| | setup, net | Elo |
|---|---|---:|
| History + HistoryMalus | classic, net-v5 | +118.72 ± 15.56 |
| History + HistoryMalus | modern, net-v7 | +110.41 ± 14.79 |
| History alone | classic, net-v5 | +36.79 ± 15.29 |

The first version gave the same tree as the prototype (60 positions, depths 1
to 7). The one in the tree scores the quiets when the first of them is reached,
not at entry, so it orders by what the moves before them have just taught the
table: 12.9% fewer nodes to depth 8 over the four Teams bench positions with
net-v5, and two nodes in three never score a quiet at all. A check of that version
at 20,000 nodes, classic, 500 games: +112.14 ± 30.72. It still costs 11% NPS (M5 Pro, machine not
idle), which the fixed-time match above includes.

### Principal variation search -- built, NOT screened: negative at this depth

`setoption name PVS`, default **off**. Correct (returns the same score as plain
alpha-beta, pinned in selftest) and off is byte-identical to the pinned tree.

Node counts at fixed depth, classic + modern:

| depth | off | on | |
|---:|---:|---:|---|
| 4 | 19,318 | 22,977 | **118.9%** |
| 5 | 143,774 | 165,817 | **115.3%** |
| 6 | 513,485 | 540,697 | 105.3% |
| 7 | 2,704,547 | 2,546,724 | 94.2% |

It makes the tree **bigger** at the depths this engine actually searches. That
is not a defect: PVS pays for a re-search whenever a later move beats alpha, so
it only wins when the ordering is good enough that the first move usually is
best. At a branching factor near 60 with only two killers ordering the quiets,
the re-searches cost more than the null windows save.

Not screened. It would lose, and losing would tell us about the ordering rather
than about PVS. Revisit after the ordering improves or the search reaches
depth 7.

### The pattern in these two

Written before the malus and before the search got deeper; history has gained since. History
and PVS are both dead for the same reason: **the search reaches median
depth 4 at 20,000 nodes** -- one round of four seats. Both are refinements that
assume depth and good ordering.

What limits depth here is the branching factor (~60 legal moves a seat) and the
cost of a node, of which the throwaway eval is 77% -- its king-danger term alone
is 54% of all search time. So the work that buys depth is pruning that engages
at shallow depth (LMP, LMR) and a cheaper eval, not window or ordering
refinements.

### Late move reductions -- CONFIRMED, default on

`setoption name LMR`, default **on**, with `LMRMinDepth` (3) and `LMRMinMove`
(3). Reduction table is `0.75 + log(depth)·log(move)/2.25`.

Node counts at fixed depth, classic + modern:

| depth | off | on | |
|---:|---:|---:|---|
| 4 | 19,318 | 13,451 | 69.6% |
| 5 | 143,774 | 31,359 | **21.8%** |
| 6 | 513,485 | 154,319 | 30.1% |
| 7 | 2,704,547 | 397,384 | **14.7%** |

Unlike history and PVS this engages at depth 4, because it attacks the
branching factor rather than assuming the ordering is already good.

The number that decides whether it is worth screening is not the node count but
whether it converts into depth at a fixed budget. Over 40 positions at 20,000
nodes:

| | median depth | mean depth | distribution |
|---|---:|---:|---|
| off | 4 | 3.73 | 2:1, 3:11, 4:26, 5:2 |
| on | 4 | **4.25** | 2:1, 3:8, 4:15, 5:13, 6:2, 7:1 |

Half a ply of mean depth, and the tail reaches 6-7 where it previously never
passed 5. **LMR is not exact** -- it can miss a line the full search would find --
so the reduction is not automatically Elo, and this one genuinely needs the
games.

| | |
|---|---|
| Instrument | fixed nodes 20,000 |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **+35.07 ± 6.51** |
| Dist | 88, 12, 415, 39, 1002, 45, 681, 16, 202 |

Screened +24.53 ± 14.19 over 2,000 first, confirmed at ~5.4σ. `SEARCH_PINS`
re-measured with it on.

The minimax oracle in `selftest.py` turns LMR off for its comparison: the
reductions are inexact, so the oracle would otherwise be checking alpha-beta
against a search that is deliberately allowed to differ.

### Lazy evaluation -- CONFIRMED, default on

`setoption name LazyEval`, default **on**. Computes material first and skips
the king-danger term when material alone settles the bound by more than
`4 × 8 × king_danger = 384`, which is the most the danger term can move it.

**Not exact.** Every cutoff decision is identical -- the margin guarantees that
-- but a bail returns the material term rather than the true eval, and fail-soft
propagates that value. Measured node-identical anyway over 80 positions (20
start positions across five setups at depths 4-7, plus 60 random midgame
positions at depth 5), which suggests the difference is always absorbed by the
cutoff cascade that follows. Empirical, not a theorem; `selftest` watches it.

| | search nps at depth 7, classic |
|---|---:|
| off | 1,418,577 |
| on | **1,620,220** (+14.2%) |

**This one must be screened on fixed time, not fixed nodes.** It changes speed
and not the tree, so a fixed-nodes campaign would report exactly zero -- the
instrument would under-credit the entire gain.

And a fixed-time run needs **far fewer workers than cores**. Two engine
subprocesses per worker means 111 workers on a 111-core box gives each engine
about half a core, and the timing becomes noise. Around 40 workers keeps every
engine on its own core.

| | |
|---|---|
| Instrument | **fixed time**, `movetime 200`, 100 workers |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **+42.88 ± 6.50** |
| Dist | 61, 13, 428, 44, 953, 46, 719, 17, 219 |

About 6.6σ. Screened +64.66 ± 15.12 over 2,000 games first, and the confirm came
in **lower** -- as expected, because the confirm ran against the new LMR-on
baseline, and LMR had already bought some of the depth lazy eval was buying.
Confirming against the current default rather than the one a feature was
screened on is the point; the number moving down is not a regression.

`SEARCH_PINS` needed no change: the tree is unmoved, only the clock.

Still larger than +14% NPS would normally buy, and the likely reason is depth
granularity -- at a median of 4-5 plies, 14% more nodes is often the difference
between finishing an iteration and not.

### Late move pruning -- CONFIRMED, default on

`setoption name LMP`, default **on**, with `LMPMaxDepth` (3) and `LMPBase` (4).
Drops quiet moves outright once `LMPBase + depth²` of them have been tried
without a cutoff, at shallow depth, not in check.

Nodes at fixed depth, classic + modern:

| depth | off | on | |
|---:|---:|---:|---|
| 4 | 13,451 | 5,744 | **42.7%** |
| 5 | 31,359 | 12,178 | **38.8%** |
| 6 | 154,319 | 71,296 | 46.2% |
| 7 | 397,384 | 224,196 | 56.4% |

Depth at 20,000 nodes over 40 positions:

| | median | mean | distribution |
|---|---:|---:|---|
| off | 4 | 4.25 | 2:1, 3:8, 4:15, 5:13, 6:2, 7:1 |
| on | **5** | **5.25** | 4:5, 5:21, 6:13, 7:1 |

A full extra ply, and the shallow tail (depth 2-3) disappears entirely. Larger
than LMR's gain (3.73 → 4.25) on the same measurement.

**It is a hard prune**, so it can miss things. Over 84 comparable positions it
missed a mate the full search finds 3 times, and **invented one 0 times** -- the
`legal >= 1` guard is what prevents a node pruning every move and then claiming
checkmate.

**Corrected 22.12.2026: that guard was not enough, and LMP did invent mates.** If
every move tried so far loses to a mate, the quiet move that parries it can be in
the pruned tail, and the node returns the mate anyway. Iterative deepening stops on
a mate score, so more nodes did not repair it. Positions from real games, each mate
score checked again with all pruning off:

| Mode, nodes | Guard | Positions | Mate scores | False |
|---|---|---:|---:|---:|
| Teams, 20,000 | old | 6,000 | 468 | **33** |
| Teams, 200,000 | old | 1,500 | 136 | **11** |
| FFA, 20,000 | old | 4,000 | 96 | **2** |
| Teams, 20,000 | new | 6,000 | 430 | 0 |
| Teams, 200,000 | new | 1,500 | 126 | 0 |

LMP now also waits for a move that does not lose to a mate, in both modes. The bench
goes from 146,019 to 147,111. A screen against the old guard (Teams, classic, 20,000
nodes, net-v5, 2,000 games, seed 41) gave +6.78 ± 14.85, which rules out a disaster
and nothing else. There is no fixed-time run yet.

| | |
|---|---|
| Instrument | fixed nodes 20,000 |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **+36.09 ± 6.69** |
| Dist | 96, 6, 437, 36, 968, 33, 683, 16, 225 |

Screened +36.62 ± 15.43 over 2,000 first -- the confirm landed almost exactly on
the screen. Released as **v4**.

### Legality fast path from pins -- +3.9% NPS, no A/B needed

Every move used to be made and then checked with a full attack scan on the
king. Pins are now computed once per node from a between/through table, and a
move that cannot expose its own king skips the scan entirely.

The predicate is one-sided: it answers "certainly legal" or "do not know",
never "illegal", so anything it declines falls through to the scan that was
always there. A pin it misses costs speed; only a pin it claims is absent when
present would be a bug.

| build | nps | |
|---|---:|---|
| scan every move | 1,732,406 | 1.000x |
| pins, scan only when unsure | 1,799,525 | **1.039x** |

Small, and worth saying why: computing the pins costs something at every node,
and it buys back only the scans on moves that were going to be legal anyway.
`tt_is_attacked` was 8.2% of a profile, so 3.9% is most of what was available.
This is not the shape of change that pays like the accumulator did.

**The 8.2% is stale and was read off a broken parse.** Re-measured on the
repaired `--sample` (Apple M5 Pro, arm64), `tt_is_attacked` is **6.0% of Teams
self time and 0.6% of FFA**, and its largest caller is the in-check test at the
top of quiescence rather than the legality scan. The conclusion above survives
-- 3.9% of a 6.0% budget is still most of what was there -- but anything sized
against the 8.2% needs re-pricing.

Verified: perft is exact over all five setups and gates `tt_gen_legal`
directly; 120 full searches compared against a `-DNO_PIN_FASTPATH` build with
identical nodes, scores, best moves and evaluations; and the two answers are
compared on every move of 2,686 positions in selftest.py.

**One mutation of five could not be falsified by sampling.** Removing the
en-passant exclusion produced zero disagreements over 89,819 random positions,
834 of which had an en passant available. The case is real all the same: en
passant empties a square that is not the destination, so king, capturer, victim
and an enemy slider sharing a line means the capture opens it, and the pin scan
stops at our own pawn and never learns the square behind it is about to empty
too. Sampling could not reach it, so the position is constructed and pinned in
selftest.py instead. A test that cannot fail is not evidence, and the honest
response to one is to build the case by hand rather than to record a pass.

### Lazy accumulator perspectives -- +59.8% NPS, and +63.37 Elo for it

**Fixed time, movetime 200, classic, both sides net v5, 19,999 games:
+63.37 +/- 4.68.**

That is the number that says what speed is worth here. Net v5, a whole
generation of self-play, was +7.78 on the same instrument; this one change is
eight times it. The exchange rate is roughly +63 Elo for 1.45x on the machine
it was measured on, so a doubling is worth somewhere near +115 -- higher than
the +50 to +70 a two-player engine would expect, which is worth remembering
before dismissing a 10% speedup as not worth the week.

Measured against the v7 tree, which already had the int8 propagation, so the
int8 and pin gains are NOT in this figure.

The A/B was needed only because fixed time is where speed shows up. At fixed
nodes it would be exactly zero by construction, both sides playing identical
moves; that is a null self-test, not a measurement. The evaluation returns the
same integer either way, so the search takes the same path. Verified rather than asserted -- 120 full
searches over all five setups compared between the two builds, identical nodes,
scores, best moves and evaluations, plus the 14,662-pair accumulator
differential and the deep unwind that selftest.py already ran.

The engine maintained all four perspective accumulators on every make and
unmake. An evaluation reads exactly one of them, `nn_acc[b->turn]`, so three
quarters of that work was paid at nodes that never looked at it.

Toggles are now queued per perspective and applied when that perspective is
read. The queue cancels: pushing the exact inverse of the entry on top pops it
instead, so descending into a subtree and unwinding out again costs no row
arithmetic at all for a perspective nobody evaluated. Cancelling **only** an
exact inverse is what makes it safe -- such a pair is arithmetically a no-op
whatever order it arrived in, so a queue that fails to cancel is slower and
never wrong. That matters because make and unmake are not exact reverses for
castling, where the rook pair arrives in the same order both ways.

M2 Pro, depth 7, builds alternated in one session:

| build | nps | |
|---|---:|---|
| eager, all four perspectives | 1,157,392 | 1.000x |
| lazy, queued per perspective | 1,849,366 | **1.598x** |

**This was found by a sampling profile, and the micro-benchmark had it exactly
backwards.** `bench.py --profile` reported the evaluation at 26.7% of a node
and the accumulator at about 8%, described here as "cheap, not a hidden tax".
Sampling the running search said 3.1% and 23.3%. The micro-benchmark times a
component by running it on one position hundreds of thousands of times, which
kept the same few 512-byte rows of a 2 MB table resident; a real search scatters
across it. Component timings taken in isolation do not merely have wide error
bars, they can invert the ranking. Profile the real thing.

**Correction: the sampling figures in that paragraph came from a defective
parse.** `bench.py --sample` matched the call-graph table and printed the sum
of an arbitrary subset of its frames as self time -- 1,112 samples of 6,534 on
the run that found it -- so the 3.1% and 23.3% quoted above are not self time
and cannot be checked now. **The result itself stands**: +63.37 +/- 4.68 over
19,999 games and +59.8% NPS were measured by games and by nps, not by the
profiler, and the change was right. What does not stand is the attribution.
The rule survives in a narrower form -- a component timed in isolation keeps
its tables warm and a real search does not, so the two instruments answer
different questions -- but "sampling said otherwise" was not evidence here,
because the sampler was not reporting what it claimed. On the repaired parse
the mixed bench reads `nnue_eval_for` 42.6%, `tt_gen_pseudo` 21.1%, `qsearch`
3.2%; the old tool reported those as 4.8%, 5.6% and 25.6%.

A first attempt to fix it by vectorising the accumulator's widening add was
**4% slower** and was dropped: the compiler already auto-vectorises that loop,
and the cost was never arithmetic. It was memory traffic, and the fix had to be
doing less of it rather than doing it faster.

### N-01, stopping the quiescence loop early -- +10.48 +/- 4.57 at fixed time

Quiescence searches captures only when not in check, but the loop ran to the
end of the generated list, and `pick_move` is a selection scan -- so every
iteration past the last capture cost O(n-i) comparisons to reach a `continue`.
Counting the captures first lets it stop there.

Node-identical, and checked as such on both architectures rather than argued:
85 rows compared between builds on the M2 (five setups at depths 1-7 plus 50
random midgames at depth 6) with nodes, score and best move equal on every one,
and the campaign box independently reporting 625,609 nodes from both builds.

| | |
|---|---|
| NPS, M2 Pro | 1,767,972 -> 1,896,929 (**1.073x**) |
| NPS, campaign box | 669,190 -> 698,367 (**1.044x**) |
| Elo, fixed time, movetime 200, 20,000 games | **+10.48 +/- 4.57** |

**The exchange rate, now measured twice.** 1.044x buying +10.48 implies about
+169 Elo per doubling of search speed; the lazy accumulator's 1.45x buying
+63.37 implied about +115. Both far above the +50 to +70 a two-player engine
expects, which is what a harder branching factor should do -- an extra ply is
worth more here. Treat the rate as somewhere in 115-170 rather than either
number alone, and note that a 4% speedup is worth 10 Elo, which is more than
generation 5 bought for hours of many-core time.

A speedup that cannot change a move still earns its A/B, because the question
was never whether it is correct -- it is what speed is worth.

### SEE pruning in quiescence -- CONFIRMED at both instruments, default on

`setoption name SEEPrune`, default **on**. A capture that loses material once
the exchange settles is skipped rather than given a subtree. Promotions are
exempt: SEE prices the pieces traded and not the piece gained, so it under-rates
them.

| | Elo | games |
|---|---|---|
| fixed nodes, 20,000 | **+16.32 +/- 4.58** | 20,000 |
| fixed time, movetime 200 | **+23.09 +/- 4.56** | 20,000 |

Same net both sides, so the toggle is the only difference.

**Winning by more on the clock is the result worth reading twice.** A feature
that costs time usually shows a smaller number at fixed time than at fixed
nodes -- net v4 lost about 58 Elo that way. This one gains. Pruning a losing
capture removes a whole subtree, so the search is cheaper as well as better
shaped, and SEE's own per-capture cost is more than repaid. The pinned trees
in selftest.py are three to four times smaller from depth 4 on.

Worth setting against the generational loop: net v5, a whole generation of
self-play, is +10.50 at fixed nodes. This toggle is +16.32.

### v9 against v8 -- CONFIRMED, and both fixed-time nulls pass

The release confirm, against v8 (597,903). Same nets and bundle on both sides,
FIXED TIME, hash 16, `--workers 48` (nproc / 2) on a 2x EPYC 7443 (Zen 3,
AVX2, Ubuntu 26.04), 5 Nov.

| | Elo | games | Dist |
|---|---|---|---|
| Teams classic, movetime 200, net-v5 | **+300.58 +/- 9.39** | 10,000 | 0, 0, 13, 3, 276, 17, 865, 33, 1293 |
| FFA, random classic openings (not the book, see the first entry), movetime 100, net-ffa1 | **+168.75 +/- 5.47** | 10,000 | 0, 0, 2, 10, 35, 86, 215, 306, 442, 478, 457, 304, 165 |
| Teams null, same harness | -3.56 +/- 9.91 | 4,000 | 53, 5, 211, 19, 440, 16, 204, 5, 47 |
| FFA null, same harness | -3.62 +/- 7.61 | 4,000 | 0, 14, 28, 86, 128, 174, 200, 141, 110, 63, 33, 18, 5 |

FFA placed 5011 / 2531 / 1665 / 793 against v8. The nulls are the fixed-time
certifications this file had owed since the orientation fix (Teams) and since
v8 (FFA). Gains are not additive: the Teams total is more than the toggle rows
summed because the +70% x86 speedup only shows on the clock.

### SEE king recapture (6ed2e5d) -- CONFIRMED at both instruments

The swap-off priced a recapturing king at 0 and let the other side take it for
free; it now stops at a king recapture onto a square the next side still
attacks. Not a toggle: a correction to what SEEPrune prunes on. A/B against its
parent c75fa4d, Teams / classic, go nodes 20,000, 10,000 games each:

| | Elo | Dist |
|---|---|---|
| net-v5 both sides | **+17.70 +/- 6.41** | 83, 17, 526, 81, 903, 84, 624, 35, 147 |
| hand eval both sides | **+14.81 +/- 6.63** | 122, 13, 515, 50, 930, 36, 663, 13, 158 |
| movetime 200, net-v5, 4,000 games | **+12.77 +/- 10.26** | 45, 1, 211, 12, 408, 20, 232, 4, 67 |

Measured on a 2x EPYC 7443 (Zen 3, AVX2, Ubuntu 26.04), `--workers 0`.
The 240-game smoke in the commit (+29.02 +/- 47.98) only ruled out a disaster;
these are the numbers. The fixed-time row ran at `--workers 48` (nproc / 2) on
the same box and agrees with fixed nodes within its margin.

### SEE in move ordering -- NOT screened, and probably will not be

`setoption name SEEOrder`, default **off**. Ordering captures by their settled
value instead of MVV-LVA searched **0.7% more nodes** in the first look, which
was enough to stop before spending an A/B on it. MVV-LVA leads with the most
valuable victim, which is a good cutoff bias even when the capture turns out to
be unsound; sorting by what the exchange actually yields throws that away.

The version worth trying is neither: keep MVV-LVA and use SEE only to sort
losing captures behind the quiets. That is a third thing this toggle does not
do.

### Where net v7's difference actually lives

The whole-book -0.82 is an average over five setups and hides the result. Split
by setup, from the same 20,000 games:

| setup | v7 vs v5 | |
|---|---|---|
| classic | **-23.68 +/- 10.21** | v5, and clears its interval |
| **modern** | **+22.15 +/- 10.81** | **v7, and clears its interval** |
| by | -3.17 +/- 10.63 | level |
| byg | +5.76 +/- 10.72 | level |
| rg | -2.56 +/- 10.71 | level |

Two setups separate, three do not. The earlier guess that v7 gained about +5
evenly across the four non-classic setups was arithmetic, not measurement, and
it was wrong: the gain is +22 on one setup and nothing on three.

**The setup v7 wins is `modern`, which is what chess.com runs.** It has been the
live default since 2022 (§3.5). So on the only variant most games are actually
played in, the net this file rejected twice is 22 Elo ahead of the one the
engine ships with, and the net the engine ships with is ahead only on `classic`,
which is the default here by an old decision and is played by nearly nobody.

That is a question about the goal rather than the measurement. If Tetrarch is
meant to play the game people play, v7 is already the better net and has been
since it was trained. If the target is the number this file has always quoted,
v5 stays. The two answers point in opposite directions and no further A/B
resolves it, because they disagree about what to measure rather than about what
the measurement says.

A per-setup bundle is the third answer and the data supports it: v5 on classic,
v7 on modern, either elsewhere. That is worth about 24 Elo on classic against
shipping v7 alone and about 22 on modern against shipping v5 alone, and
uci.py already knows the setup before it needs an evaluation.

Before building that, the cheaper experiment is more data. v7 saw 25,000 games
per setup against v5's 125,000 on classic. A 250,000-game generation across the
five gives each 50,000 and may beat v5 everywhere at once, which is a better
outcome than shipping two nets and a selector. Generation takes 29 minutes.

### Net v8 -- REJECTED, and it settles the teacher question

Generation 8: identical to generation 7 except the teacher, net **v4** instead
of v5. Same book, same 7,500 nodes, same lambda, 9,037,175 positions against
generation 7's 9,069,344.

| | vs net v5, 20,000 games |
|---|---|
| classic only | **-60.05 +/- 4.66** |
| across the book's five setups | **-32.30 +/- 4.72** |

Two things come out of it.

**v4 is much the worse teacher.** On the matched instrument v7 is -0.82 and v8
is -32.30. A 10.5 Elo gap between the two teachers produced a 31 Elo gap
between their students. Teaching from v5 stands; there is nothing to recover by
reaching back.

**The instrument correction reproduces.** v7 moved +25.04 going from classic to
the book, v8 moved +27.75. Two independent nets, near-identical shift, which is
what a real measurement artefact looks like rather than a lucky single result.

### RETRACTION: the node budget was not cleared

The generation 7 entry claimed the 18,000-node labels were exonerated, because
generation 7 at 7,500 nodes had landed near generation 6's -30.29. That rested
on generation 7 scoring -25.86, which was the mis-measured number.

On its own distribution generation 7 is **-0.82**. So generations 6 and 7 are
about 30 Elo apart, not level, and the two things separating them are the node
budget and the openings. The 18,000-node labels are a live suspect again.

A clean test exists and is cheap now that generation takes 29 minutes: the same
book at 18,000 nodes, teacher v5, screened on the book. One variable against
generation 7.

### The instrument has to match the training distribution

Net v7 measured **-25.86 +/- 4.57** on classic and **-0.82 +/- 4.67** across the
book's five setups. Same two nets, same node budget, same 20,000 games. Only the
positions they were asked to play changed, and the answer moved 25 Elo.

That is the whole gap between "rejected" and "level", and it was created here,
not discovered: v7 was the first net trained across all five setups, and it was
screened on classic alone because classic was what every earlier number used.
Holding the instrument fixed for comparability is right until the training
distribution moves, at which point the fixed instrument is measuring a fifth of
what the net learned.

The arithmetic locates the difference. Classic is a fifth of the book, so for
v5 to be +25.86 on classic and +0.82 over the whole book, v7 must be roughly
**+5 on each of the other four setups**. It traded 26 Elo of classic depth for
about 5 apiece across four setups it had never seen. Across the whole game,
a wash.

**No net before v7 has ever been measured on anything but classic.** v0 through
v6 were all trained on classic alone and screened on classic alone, so nothing
in this file before this entry says how any of them play `modern` -- which is
chess.com's live default and has been since 2022.

### Net v7 -- REJECTED on classic, LEVEL across the five setups

Generation 7: 125,000 games at 7,500 nodes with net v5 teaching, openings drawn
from a 150,000-position balanced book instead of a random walk. 10 epochs at
lambda 0.7, epoch 5 selected. 99.9% of the games are distinct.

**Fixed nodes, 20,000 games each: -25.86 +/- 4.57 on classic, -0.82 +/- 4.67
across the book's five setups.**

The first number was reported here as a rejection and that was wrong -- see the
entry above. v7 is not weaker than v5, it is spread differently: a fifth of its
training data is classic, against v5's whole.

It was also built as a diagnostic, and it worked as one. Generation 6 changed the
teacher and the node budget together and could not be attributed. This one went
back to 7,500 nodes and changed only the openings, and landed within noise of
generation 6:

| generation | teacher | nodes | openings | result |
|---|---|---:|---|---|
| v4 | v1 | 5,000 | random | **+135.19** |
| v5 | v4 | 7,500 | random | **+10.50** |
| v6 | v5 | 18,000 | random | **-30.29** |
| v7 | v5 | 7,500 | book | **-25.86** |

So the 18,000-node labels were not the cause, and the balanced book did not
rescue it. What v6 and v7 share, and v5 does not, is **net v5 as the teacher**.
Two generations reached the same result by different routes -- different node
budgets, different openings, one with SEEPrune on and one without -- which
points at the one thing held constant.

The book is not indicted by this. It fixed a real problem (openings that were
decided before either engine moved) and cost nothing: 9,069,344 positions
against generation 5's 8,737,466 from the same game count. It simply is not
what was wrong.

The cheap next test is to teach from **net v4** rather than v5. If that also
loses, something in the pipeline changed between generation 5 and 6 and the
teacher is innocent; if it wins, v5 is a bad teacher despite being the stronger
net, and the loop can continue from v4. Generation now takes 29 minutes rather
than hours, so this costs about 90 minutes end to end.

Worth stating plainly either way: three consecutive generations have lost, and
one afternoon of search work is +63.37 and +23.09. Self-play in this shape has
stopped paying, and the honest reading is that the loop was already exhausted
at v4 -- v5's +10.50 being the last flicker rather than a continuation.

### Net v6 -- REJECTED, and the loop has reversed

Generation 6: 125,000 self-play games at **18,000** nodes with net v5
teaching, 8 epochs at lambda 0.7, epoch 6 selected on held-out loss.

**Fixed nodes, 20,000, classic, 20,000 games: -30.29 +/- 4.65.**

Six times the error bar the wrong way. Net v5 stays the engine's evaluation.

Retrained from the same cache at lambda 0.85 to test whether the blend rather
than the data was at fault: **-40.52 +/- 4.66**, worse still. Two blends, both
losing, so this is the data and not a training hyperparameter. Those 125,000
games do not produce a better net at any setting tried.

The point of this generation was to raise label quality rather than teacher
strength: every previous one used 5,000 to 7,500 nodes per move, and this
one used 18,000, affordable only because the engine got 2.4x faster the same
day. Deeper labels made the net worse.

**It also reached a lower held-out loss than v5 did and played 30 Elo worse.**
The two losses are not strictly comparable, being measured on different
validation splits, but the direction is the point: the metric the trainer
optimises moved one way and playing strength moved the other. Every run prints
"Held-out loss is NOT Elo" and this is the first time that line has been
load-bearing.

What this does not tell us is which change did it. This generation moved the
teacher (v4 to v5) and the node budget (7,500 to 18,000) together, exactly the
confound flagged when generation 5 did the same thing. Generation 5 got away
with it by winning. This one did not, and the cost of that shortcut is that a
rejection carries no diagnosis.

The trend across the whole phase, all at fixed nodes:

| generation | teacher | nodes | result |
|---|---|---:|---|
| v4 | v1 | 5,000 | **+135.19** vs hand eval |
| v5 | v4 | 7,500 | **+10.50** vs v4 |
| v6 | v5 | 18,000 | **-30.29** vs v5 |

Set against +63.37 for one afternoon of profiling, self-play of this shape has
stopped paying and is now costing. A seventh generation in the same shape is
not obviously worth the machine time.

### Net v5 -- CONFIRMED at both instruments, and the engine now plays with it

Generation 5: 125,000 self-play games at 7,500 nodes with net v4 teaching,
trained 8 epochs at lambda 0.7. Epoch 5 won on held-out loss; epochs 6 to 8
did not improve on it, so the schedule was longer than the data needed.

| | fixed time (movetime 200) | fixed nodes (20,000) |
|---|---|---|
| v5 vs v4 | **+7.78 +/- 4.61** | **+10.50 +/- 4.59** |

20,000 games each. Both clear zero and the two agree, which is what promotion
requires: fixed time is the deciding instrument (see below), and a net winning
only at fixed nodes has not earned the default.

The loop compounds a third time. It also compounds much less: v4 beat the hand
eval by +135.19 at fixed nodes, and v5 beats v4 by +10.50 at the same
instrument. Another generation of the same shape looks like a thin return on
several hours of many-core time, and the honest read is that this approach is
near its ceiling rather than that one more turn of the crank will pay.

**A partial run of this A/B read -2.87 +/- 14.42 over 2,017 games and was
called a null result.** It was not: the full 20,000 games put the answer at
+10.50, comfortably inside that earlier interval. An interval spanning -18 to
+13 says the measurement cannot see the effect, which is not the same as the
effect being absent. Stopping an A/B early and reporting the point estimate is
how a real gain gets discarded.

### NNUE propagation in int8 SIMD -- +23.5% NPS, no A/B needed

Not an Elo measurement, and deliberately so. The evaluation returns the same
integer it always did, so the search takes the same path, visits the same nodes
and picks the same moves. `SEARCH_PINS` in selftest.py pins those node counts
and is unmoved. A change that cannot alter a decision does not need 2000 games
to authorise it; it needs a proof that it alters nothing, and a stopwatch.

The proof: `nn_crelu` clamps activations to [0,127] and the extras to
[-127,127], so every input to layers 2-4 already fits in int8. The products are
exact in int32 -- the widest partial sum is 263 x 127 x 127, three orders below
overflow -- and integer addition is associative, so the order the SIMD lanes
accumulate in cannot change the total. Bit-identical by construction rather
than by measurement, though it was measured too: 400 positions across all five
setups, zero mismatches, against both the vector build and `-DNN_SCALAR`.

The stopwatch, M2 Pro, depth 7, three builds alternated in one session so that
background load fell on all of them equally:

| build | nps | |
|---|---:|---|
| original, int32 arrays | 796,941 | 1.000x |
| int8 arrays, scalar dot | 884,978 | 1.110x |
| int8 arrays, SDOT | 984,357 | **1.235x** |

Worth reading that middle row before reaching for intrinsics elsewhere. Half
the gain is just narrowing the arrays from int32 to int8, which lets the
compiler vectorise the ordinary loop by itself. The hand-written SDOT adds
1.113x on top of that, not the whole 1.235x.

Per call the evaluation went from 547.6 ns to 157.4 ns, a 3.5x speedup, which
moves it from the largest identified component of a node to one of the
smallest. What that leaves behind is movegen and whatever is in the residual;
see the caveat in bench.py before trusting the residual's size.

**Measure builds by alternating them.** The first attempt compared a fresh
build against a number taken twenty minutes earlier and made this look like
+20%; the machine's load average had gone from 3.81 to 8.24 in between.
`TETRARCH_LIB` exists so that comparison can be interleaved instead.

### Repetition detection -- built, NOT a measured gain, default on

`setoption name Repetitions`, default **on**. A position the search is walking
into that has already occurred scores 0 instead of being evaluated as if it
were new.

Before this the search had no notion of a repetition at all. A side that was
winning could shuffle and read every repeat as a fresh position, and a side
that was losing could not steer into the draw the rule pays out on (§10.2).

Two things bound the scan. The last irreversible move, which `halfmove` counts:
nothing before a capture or a pawn advance can be repeated after it. And the
seat cycle: the side to move is part of the key, so only a position four plies
back can match, which the scan strides over. A dead seat shortens that cycle,
so with any seat dead the stride drops to one ply.

It scores the FIRST repeat rather than the third. Threefold is what the rule
pays out on, but a side that can repeat once can nearly always repeat again,
and learning the same thing the honest way costs two more plies of shuffling.

**Fixed nodes, 20k, classic, 2000 games, hand eval: -13.38 +/- 14.42.**
A later fixed-time screen, also on the hand eval, gave -8.37 +/- 26.68 over
552 games.

Both were run without `--net`, which match.py reads as `Net=none` rather than
as "use the engine's default" -- so these measured the search with the hand
evaluation, not with the net the engine plays. That is sound for this feature,
which is search-level and cannot care which evaluation is behind it, but the
instrument should be stated rather than assumed.

That interval spans zero, so this is not a measured improvement -- and the
point estimate being negative is not evidence of harm either. The reason is
visible in the same run: 98.45% of those games ended in checkmate, 1.45% were
adjudicated, and **not one reached the fifty-move rule**. Repetitions barely
arise at 20k nodes from random openings, so the instrument has almost nothing
to measure. It is kept on because scoring a draw as a draw is a rules gap
rather than a tuning choice, not because the harness endorsed it.

A fixed-time run is the one that would catch the scan's cost; it is not done.

### Quiescence check evasions -- CONFIRMED, default on

`setoption name QSEvasions`, default **on**. When the side to move is in check
quiescence searches every legal move instead of captures only, does not stand
pat, and reports mate when there are none.

Standing pat means "I could just do nothing here", which is precisely what a
side in check may not do. Without this, quiescence scores lost positions as
quiet and **cannot see a mate at all**.

What it fixes, over 65 random positions with a seat in check, searched to
depth 2: **10 mates (15%) are visible only with evasions on.**

What it costs:

| depth | off | on | |
|---:|---:|---:|---|
| 4 | 13,451 | 13,678 | 101.7% |
| 5 | 31,359 | 32,214 | 102.7% |
| 6 | 154,319 | 188,136 | 121.9% |
| 7 | 397,384 | 502,636 | 126.5% |

Mean depth at 20,000 nodes falls 4.25 → 4.08.

So it is a genuine correctness fix that costs about a sixth of a ply.

**Screened +104.68 ± 15.67** over 2,000 games (Dist: 7, 2, 45, 7, 167, 6, 176,
2, 88). About 6.7σ, and the largest single result measured on this engine.

I predicted this might be *negative* -- it costs depth and wins nothing on node
count. That was reasoning from two-player chess, and it was wrong for a reason
specific to this game: **in 4PC you can be checked by three opponents rather
than one**, so checks are far more frequent, and a quiescence that mis-handles
check is proportionally more broken. Standard chess intuition understates this
feature here.

| | |
|---|---|
| Instrument | fixed nodes 20,000 |
| Games | 10,000 (2,500 openings × 4) |
| Elo | **+106.78 ± 6.88** |
| Dist | 28, 6, 224, 30, 832, 40, 895, 22, 423 |

About 15.5σ, and the confirm came in **above** the screen. The largest single
gain in the engine, on the one feature predicted to lose. Released as **v5**.

The general lesson is worth keeping: **chess intuition about the relative value
of a feature does not transfer to a four-seat game.** History (until it got a malus) and
PVS both underperformed their chess reputations here; check evasions massively
overperformed. All three were misjudged in the same direction -- by assuming
chess proportions.

---

### FFA repetition detection -- KEPT ON NULL

| | |
|---|---|
| Instrument | fixed time, movetime 100 |
| Elo | **+0.96 +/- 3.78** |
| Games | 10,000 (2,500 complete rotations) |
| Dist | 2, 14, 43, 106, 222, 481, 767, 437, 262, 110, 37, 16, 3 |
| Placement | 2550/2463/2461/2526 |
| Per setup | by +7.90, modern +3.04, byg -1.00, classic -1.88, rg -3.33, all +/- ~8 |

`--opt-b Repetitions=false`, both sides the hand eval. Worth nothing at 0.25
sigma as written, 0.50 read correctly, and no setup moves. Kept on anyway, and
for the reason the Teams version
was: without it the search cannot score a draw it is walking into, which is a
rules gap rather than a tuning choice. The toggle exists so the claim could be
measured like any other, and now it has been.

Note what this is NOT: a null. The toggle changes the tree -- 110,732 nodes
against 150,203 on a constructed eight-ply cycle -- so the two engines really
do differ. What it does show is that the FFA fixed-time harness carries no seat
bias at this scale: A placed 2550/2463/2461/2526 against 2,500 expected.

### Teams null self-test at fixed time, after the movetime fix -- PASSES

Taken before the orientation fix (`f294319`, Bug 3 under Harness validity), so
through the aliased pairing. It read zero anyway, but a re-run is owed before
it certifies the current harness.

| | |
|---|---|
| Instrument | fixed time, movetime 200, classic, Teams |
| Elo | **-0.00 +/- 14.24** |
| Games | 2,000 (500 complete rotations), score 1000.00 |
| Dist | 23, 3, 116, 6, 205, 9, 109, 4, 25 |

Run because enforcing movetime mid-depth changed Teams play at fixed time --
Teams now spends about 0.87x of its budget where it spent all of it. Every
Teams fixed-time number in this file was taken before that, so the instrument
had to be re-certified rather than assumed intact. It is.

### FFA transposition table -- CONFIRMED, default on

| | |
|---|---|
| Instrument | fixed nodes 20,000 |
| Elo | **+15.90 +/- 7.28** |
| Games | 2,500 (625 complete rotations) |
| Dist | 1, 1, 4, 21, 50, 85, 211, 133, 70, 28, 14, 7, 0 |
| Placement | 718/599/573/610 |

`--opt-b FFATT=false` against the default, both sides the hand eval. The
paranoid search had no table at all until this; the Teams search has always had
one unconditionally, and the toggle exists so this could be measured rather
than because off is a configuration anyone should use.

Worth 1.95x on what the engine actually does -- iterative deepening to depth 7
falls from 47,367,089 nodes to 24,268,215 -- and 2.2 sigma as written (4.3 read
correctly) of Elo at fixed
nodes. Both numbers matter: the node reduction is why an FFA A/B is affordable
at all, and the Elo is why it stays on.

**This was measured over a table that could answer across points standings.**
The key was `b->key ^ zob_turn[root]`, and the FFA evaluation reads the points
-- `nn_extras` feeds three points differences to the net -- so two positions
alike on the squares but apart on points shared a slot and the search returned
a score computed at the other standing. Demonstrated at depth 3 from the
classic start: a table warmed at 0/0/0/0 answers a 90/0/0/0 position with 218
where a cleared table returns 202. The standing now goes into `paranoid_key`.
The +15.90 above **stands as a lower bound** -- it was won by games, over a
handicap that has since been removed -- but its ceiling is unmeasured, and a
re-run against `FFATT=false` is owed before the number is quoted as final.
Teams is untouched: the term is inside the paranoid key, so all four Teams
bench positions and every `SEARCH_PINS` entry are unmoved; only the FFA bench
position changes, 190,967 -> 190,997, which is the poisoning going away.

### DEVIATION: the FFA confirm runs at movetime 100, not 200

Declared before the run, not after it.

The generation-1 numbers below were taken at movetime 200. The confirm --
10,000 games, ~2,000 per setup -- runs at **movetime 100** and therefore
cannot be pooled with them. It stands alone.

The reason is cost. 10,000 FFA games at movetime 200 is 4.5 hours on the box
that produced these numbers, because an FFA game is ~208 plies and that box
spends its whole budget per ply. Halving the clock roughly halves that.

What makes the trade cheap is the same thing that makes FFA expensive: a ply
costs about 17x the one before it, so the search depth is quantised and a
shorter clock buys almost nothing back. Measured on the reference Mac at
movetime 200 / 100 / 50 / 25, mean depth reached was 4.15 / 4.00 / 4.00 / 3.80.
Halving the clock costs 0.15 of a ply. In Teams, where a ply is 3.5x, the same
cut would cost real depth and this deviation would not be available.

That table is from a machine where the engine spends only 51ms of a 200ms
budget. The generation box spends all of it, so the curve is shifted there and
movetime 200 may genuinely reach deeper than 100 does. The deviation is
recorded rather than assumed harmless.

### FFA quiescence -- REJECTED at fixed time, -60.97 +/- 5.36, default off

```
Instrument  FFA, movetime 100, book-ffa20k, net-ffa3, hash 16, 48 workers, EPYC 7R32, seed 122
Elo         -60.97 +/- 5.36 (2500 complete rotations)
Games       10,000   score 4,131.50 (41.3%)
Dist        41, 94, 247, 342, 385, 386, 362, 275, 204, 102, 40, 20, 2
```

It gained at 20,000 nodes and loses at fixed time. The extra nodes per depth are part of
that. Whether they explain all of it has not been looked into.

`FFAQuiesce`: at depth 0 the FFA search goes on with captures for up to six plies.
Without it a leaf is the evaluation, also in the middle of an exchange, so
a capture by the root seat on the last ply looks won. An opponent takes only
from the root, or passes to the next one. The rules are at `ffa_quiesce` in
`src/c/tetrarch.c`.

All against the same tree with it off, 20,000 nodes, net-ffa3, the FFA book:

| version | games | Elo |
|---|---|---|
| prototype, rules before 22.12.2026, net-ffa2 | about 2,000 | +63.59 ± 11.10 |
| prototype, rules before 22.12.2026, net-ffa3 | about 2,000 | +64.88 ± 11.44 |
| **a seat in check stands pat and takes like any other** | 500 | +19.71 ± 23.34 |
| the same, new openings | 1,000 | **+30.30 ± 15.45** |
| a seat in check searches all its moves | 500 | +8.34 ± 21.88 |
| only the root does | 500 | +26.92 ± 22.81 |
| the same, new openings | 1,000 | +31.94 ± 14.55 |
| a seat in check is evaluated at once | 500 | −37.20 ± 20.79 |

The bold version is in the tree. It gains about half of what the prototype did under
the old rules; why was not measured. It costs depth: 320 book positions to depth 6
take 24 to 29% more nodes with it (the median position 36 to 46%), at about the same
speed. So the gain at fixed nodes did not have to be one at fixed time, and it was not.

### FFA leaves and whose turn it is -- CONFIRMED +22.57 +/- 4.99 at fixed time, default on

```
Instrument  FFA, movetime 100, book-ffa20k, net-ffa3, hash 16, 48 workers, EPYC 7R32, seed 130
Elo         +22.57 +/- 4.99 (2500 complete rotations)
Games       10,000   score 5,324.33 (53.2%)
Dist        8, 19, 72, 151, 248, 351, 469, 368, 388, 225, 144, 44, 13
Placed      2,757 / 2,644 / 2,424 / 2,175 (1st/2nd/3rd/4th)
Points      A 46.0, B 43.5 mean per seat
```

`FFATempo` adds a fixed correction to an FFA leaf. The net cannot see whose turn it
is, so a leaf looks better the more opponents still move before the root. Mean change
from the value of a leaf to a search from there to the root's next turn, in
centipawns:

| live seats | opponents still to move | net-ffa2 | net-ffa3 | net-ffa3 with `FFAQuiesce` |
|---|---|---|---|---|
| 4 | 3 | −126 | −180 | −47 |
| 4 | 2 | −88 | −125 | −24 |
| 4 | 1 | −49 | −70 | −8 |
| 3 | 2 | | −51 | −8 |
| 3 | 1 | | −24 | −2 |
| 2 | 1 | | −26 | −4 |

Quiescence removes most of it, so the two options repair much of the same fault and
their gains will not add up. The option holds one table for each case, about 0.6 of
the drop. A prototype fitted to net-ffa2 (80, 50 and 30 for 3, 2 and 1 seats, dead
ones counted) screened at +34.10 ± 11.42 over 2,000 games at 20,000 nodes, under the
rules before 22.12.2026. The confirm above is of the table for `FFAQuiesce` off; the
other one has not played a match. Another net needs another table, and until it has one a
match between two FFA nets plays both with the values of net-ffa3.

### Threads -- two threads LOSE at fixed time, default 1

```
Instrument  Threads=2 against 1, hash 16, 24 workers, EPYC 7R32 (96 hardware threads)
            Teams: movetime 200, classic, net-v5, seed 128    FFA: movetime 100, book-ffa20k, net-ffa3, seed 129
Elo         Teams -15.12 +/- 9.41 (1000 complete rotations)   FFA -14.72 +/- 7.99 (1000 complete rotations)
Games       Teams 4,000   score 1,913.00 (47.8%)
            FFA   4,000   score 1,915.33 (47.9%)
Dist        Teams 50, 2, 242, 21, 438, 8, 212, 3, 24
            FFA   3, 22, 60, 75, 140, 145, 194, 138, 111, 65, 34, 11, 2
```

A second thread should help or do nothing, so something is wrong and the cause is not
known. It is not less time: on an M5 Pro two threads used slightly more of it (191.9 ms
against 187.4 ms of 200 in Teams, 98.7 against 92.9 of 100 in FFA). Only two threads were
measured. Until this is explained, 1 is the setting to play with.

On the M5 Pro two threads win. Three short Teams matches, Threads=2 against 1, classic,
net-v5, hash 16, 25.12.2026, each stopped by the clock:

| tree | limit | workers | games | Elo |
|---|---|---:|---:|---|
| 11f44c7 (v12 defaults) | 100,000 nodes of the first thread | 8 | 603 | +85.62 +/- 27.59 |
| 11f44c7 (v12 defaults) | movetime 25 | 5 | 388 | +136.97 +/- 35.57 |
| 99161ca, the tree of the EPYC matches | movetime 25 | 5 | 364 | +76.35 +/- 30.09 |

So the search with a shared table is sound, and the loss belongs to the EPYC box: Linux,
the CPU, or the cores the system gave the two threads. The movetime differs too, 25 ms here
and 200 there. The logs of the EPYC matches show no crash and no illegal move.
`scripts/threads_probe.py` measures the first thread with the second one on the same core,
on the same L3 cache and on another one. It has not run on Linux yet.

`Threads` runs the same search several times at once on one hash table (Lazy SMP).
The first thread plays: its score, its move and its limits are the only ones that
count, and `go nodes` counts its nodes. The others search the same position,
every second one a depth ahead, and what they store saves the first one work.

Each extra thread runs its own copy of the C library file, because the search
keeps its state in statics. So one thread pays almost nothing for the option:
0.1% more instructions over five positions to depth 8, and the same tree. A
stored entry is three words, with the key xored over the other two, so an entry
that two threads wrote at once reads as a miss.

The first thread's node estimate for the clock does not fit here, because the table
answers its first depths. So a thread that waits for the deadline ends the search.

Two limits, on purpose. MultiPV above 1 uses one thread. And a match with
Threads=2 needs two cores for that engine, so run it with a quarter of the
machine's threads as workers, not half.

### FFA generation 1 -- CONFIRMED, +106.05 +/- 5.55

The first FFA self-play dataset and the first net trained on it. Recorded now
because the runs have ended; the Elo has not been measured yet and this entry
is not a result.

| | |
|---|---|
| Games | 50,000, `--mode ffa --nodes 7500` |
| Teacher | the throwaway hand eval -- no FFA net existed to label with |
| Positions | 13,222,513 (264 a game) |
| Training | 8 epochs, otherwise the defaults (lambda 0.7, batch 1024, val 0.02) |
| Net | `nets/ffa1/net-best.nnue` |

**FFA gets a quarter of the rows per position that Teams does.** The four-view
augmentation rests on a Teams score negating to the other team; a paranoid
score is in the MOVER's terms and converts to no other seat, so only the seat
that moved carries a label. Raw throughput is the same -- 164 positions per
core-second against Teams' 162, measured on 16 games at 7,500 nodes on an M2
Pro -- and the whole difference lands at cache time.

**Validation bottomed at epoch 2 and got worse for six consecutive epochs.**
`net-best.nnue` is byte-identical to `net-epoch02.nnue`, confirmed by md5, so
epochs 3 through 8 each moved away from it. 13.2M unaugmented rows is about a
third of what a Teams generation feeds the same net, and it overfits by epoch
3. **The next FFA generation should use `--epochs 3`**; 8 was six too many.

The per-epoch validation table was lost with the SSH session that owned the
run. The checkpoint md5s are the surviving evidence, and they are enough to
say which epoch won but not by how much.

**CONFIRM. net-ffa1 against the hand eval, movetime 100, 10,000 games** on the
committed 20,000-position FFA book, with movetime enforced mid-depth:

```
Elo   | +106.05 +/- 5.55   (2,500 complete rotations)
Dist  | 0, 3, 21, 68, 121, 176, 334, 360, 421, 400, 304, 210, 82
A pl. | 4349/2392/1607/1652  (1st/2nd/3rd/4th; 2,500 each if level)
Pts   | A 53.6 mean, B 39.5 per seat
Games | 255.3 plies mean, 66.9% last-seat-standing
Time  | 10m57s at 15.21 games/s on 96 cores
```

Per setup, ~2,000 games each:

```
classic  +129.09 +/- 12.35
rg       +109.04 +/- 12.90
by       +102.73 +/- 12.45
byg       +95.39 +/- 12.46
modern    +94.33 +/- 11.84
```

Strongest where it trained and 8-10 sigma as written everywhere -- 16-20 read
correctly -- with 35 Elo between best
and worst. One net covers all five FFA setups; the Teams split that produced
the two-net bundle does not repeat here.

The run took 11 minutes where the same 10,000 games had been projected at four
hours. That is the mid-depth movetime fix, not the hardware: 15.21 games/s
against 0.7.

**Earlier, at fixed nodes 20,000 over 2,500 games: +67.35 +/- 10.38.** Two
different instruments, both confirms, and the fixed-time number is the larger
one -- the reverse of net v4 in Teams. Offered without an explanation: when the
clock genuinely binds, both engines are cut off mid-depth, and a hypothesis
that the net's evaluation is worth more per node under that cut is a hypothesis
and not a measurement.

**Superseded detail below.** Against it, on a 96-core box with a
book of 20,000 FFA positions:

```
              fixed nodes 20,000        fixed time 200ms
Elo         | +67.35 +/- 10.38        | +18.30 +/- 14.88
Games       | 2,500                   | 1,571
A placed    | 899/640/490/471         | 486/339/340/406
Points      | A 50.3, B 40.5          | A 39.7, B 39.1
Plies       | 250.8 mean              | 208.2 mean
Decisive    | 67.9%                   | 88.9%
```

Fixed nodes is a clear confirm at 6.5 sigma as written, 12.7 read correctly.

**The fixed-time column is VOID.** It was taken before movetime was enforced
mid-depth: the budget was checked only between iterative-deepening iterations,
and on the generation box a single FFA iteration cost about 660ms, so every
move ran to the same depth whatever the clock said. movetime 200 and movetime
100 produced identical searches there -- halving the clock changed wall time by
13%. A fixed-time instrument that always reaches the same depth is a fixed
DEPTH instrument wearing the wrong label, and +18.30 is not a fixed-time
number. Neither is the -26.60 above it.

Two readings taken through it, for the record and not to be quoted: +18.30
+/- 14.88 at movetime 200 over 1,571 games, and +75.71 +/- 17.21 at movetime
100 over 1,066. They differ by 2.5 sigma on the same engines and the same book,
which is itself the evidence that the instrument was not measuring a clock
(2.5 sigma as written; 4.9 read correctly, so the disagreement is sharper than
it looks). Net v4 in Teams showed the same shape (+135.19 fixed
nodes against +76.79 fixed time) and cleared both. This one clears one.

**The fixed-time number moved 45 Elo when the time management was fixed, and
that is the more useful finding.** An earlier run of the same match read
**-26.60 +/- 17.44** over 1,099 games. That log has been discarded -- it is a
measurement taken through a broken instrument, and keeping it invites someone
to quote it. The number is recorded here only to size the effect of the fix. Nothing about either engine changed --
only FFA_NEXT_DEPTH_FRACTION, from the Teams value of 0.45 to 0.06. At 0.45 the
FFA search started plies costing 17x the time it had left, and the CHEAPER
engine overshot further because it reached more depths before the check. The
hand eval was quietly taking about 50% more thinking time per move than the
net. A fixed-time instrument that is not actually fixed measures the wrong
engine, and it read the sign backwards.

**Earlier partial screen, terminated at 229 games on throughput.** Fixed nodes
20,000, against the hand eval:

```
Elo   | +34.45 +/- 42.18   (43 complete rotations)
Dist  | 0, 0, 1, 2, 8, 7, 2, 6, 7, 5, 2, 3, 0
A pl. | 67/62/50/50  (1st/2nd/3rd/4th)
Pts   | A 46.2 mean, B 40.9 per seat
Games | 227.95 plies mean, 66.8% last-seat-standing
```

Inside noise at 0.8 sigma as written, 1.6 read correctly -- so **not a result**,
but it is not a kill either,
and that is the thing worth knowing. The same screen run on net-v5, a Teams net
handed to FFA, read -124.50 +/- 49.31. This one leans positive on every
secondary reading: more firsts than the 57 a level engine expects, and 5.3
points a seat more than the hand eval. The net is not broken; it needs a real
sample.

The run was terminated because the harness, not the engine, is the bottleneck:
`uci.py` rebuilt the position from move one on every `position ... moves`, so a
300-ply FFA game costs O(n^2) in the Python movegen. Measured per engine move:
0.026s at ply 0, 0.160s at ply 100, 0.386s at ply 300. That is ~60 core-seconds
a game of pure replay against ~3 of actual search, and it is why 229 games took
an hour on a large box. Fixing that comes before the real screen.

Fixed nodes first as a kill filter -- an order-of-magnitude cheaper here, because FFA games
run ~300 plies and fixed time pays for every one of them -- and fixed time to
decide, since a net costs more per node than the hand eval and fixed nodes
hands it an advantage it will not have in a real game.

## A property of the harness worth knowing

Two identical `match.py` invocations return **byte-identical results** -- same
score, same distribution. Openings are seeded from `--seed` (default 1) and the
engines are deterministic at fixed nodes, so the same command replays the same
games.

That is good for reproducing a verdict and useless for adding confidence.
**Re-running is not an independent sample; change `--seed`.**
