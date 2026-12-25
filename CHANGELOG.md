# Changelog

One entry per release. A release is one **confirmed Elo gain** -- measured over
10,000 games against a certified null, not a commit and not a dormant toggle.
See [`docs/RELEASING.md`](docs/RELEASING.md) for the rules and
[`docs/AB.md`](docs/AB.md) for the full campaign record including rejections.

Distribution shown is the nine-bucket seat rotation (score sums 0, 0.5, 1 … 4),
never a pentanomial -- one opening here is four games, not two.

## v12 -- better use of quiet moves

**v12 -- Teams +186.61 over v11, at fixed time.** The Teams search now remembers which
quiet moves worked and which ones failed, and tries them in that order. FFA evaluates a
position with a correction for whose turn it is and also beats v11, by at least +21.48.
The rules of both modes are corrected in several places.

```
Elo   | Teams +186.61 +/- 7.31 (95%)
      | FFA   +21.48 +/- 5.35 at least, +60.19 +/- 5.36 at most (95% each), see below
SPRT  | none -- fixed-budget confirm, not a sequential test
Conf  | FIXED TIME, hash 16, workers 48 (nproc / 2) on an EPYC 7R32
      | Teams: movetime 200, classic, net-v5    FFA: movetime 100, all five setups, book-ffa20k, net-ffa3
Games | Teams 10,000 (2,500 x 4)   score 7,454.00 (74.5%)
      | FFA   10,000 (2,500 x 4)   549 of them without a score
Dist  | Teams 3, 0, 70, 1, 621, 12, 1055, 13, 725 (nine)
      | FFA   3, 10, 46, 103, 192, 240, 343, 298, 303, 212, 156, 71, 22 (thirteen, 1,999 complete rotations)
Null  | Teams -3.56 +/- 9.91, FFA -3.62 +/- 7.61, the v9 fixed-time nulls
Base  | v11
Bench | 93,846,865 nodes perft, 127,474 search (was 147,111)
Pins  | depth 5 classic 3,324 (was 3,227), modern 1,826 (was 3,905), the others in selftest.py
```

**Why FFA has a range.** v11 made an illegal move in 549 of the 10,000 games, always after
a player had been mated or lost the king: v11 takes that player out later than the rules
say. Those games have no score. The low value counts all of them as losses for v12, the high
value as wins.

### What gained

Each against the same tree without it, 10,000 games at fixed time:

| change | mode | Elo |
|---|---|---|
| `History` + `HistoryMalus`: quiet moves ordered by past success and failure | Teams | **+176.50 +/- 7.22** |
| `FFATempo`: a correction for how many opponents move before you | FFA | **+22.57 +/- 4.99** |

### Rules

- FFA: a mated player leaves at once and the player who gave the mate gets the 20 points.
  Before, the player stayed until their own turn.
- Taking a king that is still in the game wins in Teams. In FFA its owner is out, and the
  next player is tested for mate once while the pieces of that owner still attack.
- FFA: a draw pays 15, 14 or 10 points to each player left, with four, three or two of
  them. The last stalemate pays both players 10.
- FFA: checking two kings with one move pays 1 point, three kings 5, whatever the piece.
- The 50-move draw counts 50 moves for each player still in the game. In FFA the points
  are part of a repeated position, and a draw comes before a stalemate.

A PGN4 file from v11 or older stops loading where a player moves who is out under these
rules.

### New

- `MultiPV` gives real lines in FFA.
- `Hash` goes up to 65,536 MB. A size above the machine's memory is refused.
- `Threads` runs several searches on one hash table. Leave it at 1, see below.
- [`docs/PROGRESS.md`](https://github.com/IchNukeDichWeg/Tetrarch/blob/main/docs/PROGRESS.md) shows Elo, depth and speed of every release.
- More wrong settings are refused by `match.py`, `gen_data.py` and `train.py`, and an
  edited C source no longer runs on the old library.

### Tried and not used

| change | mode | games | Elo |
|---|---|---|---|
| `FFAQuiesce`: follow captures at the end of a line | FFA | 10,000 | -60.97 +/- 5.36 |
| net-ffa4, trained on 299,928 new games | FFA | 10,000 | +2.02 +/- 5.00 |
| `RFPMargin` 100 instead of 150 | Teams | 10,000 | -1.91 +/- 6.22 |
| the same with `HistoryMalus` on both sides | Teams | 8,975 | -21.57 +/- 6.61 |
| `Threads` 2 instead of 1 | Teams | 4,000 | -15.12 +/- 9.41 |
| `Threads` 2 instead of 1 | FFA | 4,000 | -14.72 +/- 7.99 |

### Known limits

- Two threads are weaker than one, and the cause is not known yet.
- The Teams match was played on `classic` only. On `modern` there is only an early screen of
  `HistoryMalus`: +110.41 +/- 14.79 over 2,000 games at 20,000 nodes.
- Without `FFATempo` it is open whether FFA gained: -2.50 +/- 5.31 to +30.08 +/- 5.28 over
  9,506 games.
- The nets were trained under the old FFA rules. The values of `FFATempo` fit net-ffa3 only.
- Nothing here was measured on a real clock.

## v11 -- FFA plays for points

**v11 -- FFA +166.33 over v10, at fixed time.** FFA is won on points, and v10 did not
know that: its net had learned to outlast the others. v11 searches for points and plays
a net trained on games scored that way. Both modes also get 15 bug fixes and a faster
core, which were measured in a separate match after the +166.33.

```
Elo   | FFA +166.33 +/- 5.82 (95%), measured before the bug fixes and the speed changes
SPRT  | none -- fixed-budget confirm, not a sequential test
Conf  | FIXED TIME, movetime 100, hash 16, workers 48 (nproc / 2) on an EPYC 7R32
      | FFA, all five setups, book-ffa20k, each side with its own net bundle
Games | 10,000 (2,500 x 4)   score 7,226.17 (72.3%)
Dist  | 0, 0, 6, 17, 53, 101, 203, 308, 442, 430, 426, 310, 204 (thirteen)
Null  | FFA -3.62 +/- 7.61, the v9 fixed-time null, before the FFA scoring fix
Base  | v10
Bench | 93,846,865 nodes perft, 147,111 search (was 146,019)
Pins  | bench modern-16ply 45,766 (was 44,674), from the LMP fix
```

FFA placed first in 5,354 of 10,000 games, against 2,500 if level.

### What changed in FFA

| change | Elo | instrument |
|---|---|---|
| FFAPointsGoal + FFARepPoints: the search plays for points | +16.54 +/- 7.05 | movetime 100, 4,000 games |
| net-ffa2, trained on 99,979 games, over net-ffa1 | +106.78 +/- 5.32 | movetime 100 |
| net-ffa3, trained on 299,943 games, over net-ffa2 | +45.25 +/- 5.10 | movetime 100 |
| `ffa_rank_cp` (value of each final place) refitted to net-ffa2 | +0.12 +/- 4.34 | movetime 100, NULL, kept |
| `ffa_rank_cp` refitted to net-ffa3 | +1.56 +/- 2.13 | 20,000 nodes, NULL, kept |

- Threefold repetition and the claim at 21 points now end an FFA game.
- `match.py` scores FFA on points, and `--book` reaches the worker processes.
- `match.py --tc BASE+INC` plays games on a real clock.

### Bug fixes and speed

The fixes and the speed changes together, against the code that scored +166.33, on the
same machine:

| mode | Elo | games | movetime |
|---|---|---|---|
| Teams, `classic` | **+16.75 +/- 7.65** | 6,719 | 200 |
| FFA, all five setups | -2.26 +/- 7.29 | 4,725 | 100 |

FFA did not gain, and a small loss cannot be excluded. Both matches were stopped at a
fixed clock time, short of 10,000 games. The stop times and the rule for shipping were
set after an early look at the FFA match (+21.69 +/- 21.76 over 607 games). These numbers
cannot be added to the +166.33.

- Late move pruning could return a mate that is not on the board, because the move that
  avoids it was pruned. 33 of 468 mate scores were false in 6,000 Teams positions; now
  0 of 430.
- In FFA, the en-passant offer of an eliminated seat stayed open. The engine then played
  captures that the rules do not allow, in 4 of 3,245 recorded games.
- On a clock, a move is planned with at most half of the time left. A large increment
  could plan more than the clock had.
- A net that fails to load no longer leaves the wrong net playing, and `match.py` refuses
  a mistyped option or net.
- The other fixes are in the C core, `match.py`, `gen_data.py`, `train.py`, the PGN4
  readers and the play page.

The five speed changes do not change the search. Speed against the code without them,
60 positions per mode at 20,000 nodes:

| machine | Teams | FFA |
|---|---|---|
| Apple M5 Pro, busy with other work, so rough | +56% | +41% |
| EPYC 7R32 | +12.1% | +7.0% |

### Known limits

- v10 does not know the new endings and plays for the wrong goal, so part of the +166.33
  is v11 playing for the right one. 17.8% of those games ended by threefold.
- The FFA null was not run again after the scoring fix.
- Nothing here was measured on a real clock.
- A live king can still be captured when a third seat opens a line onto it
  ([`docs/RULES.md`](docs/RULES.md), open item 9). Which rule is right was not settled in v11;
  section 7.1 has the answer now.
- FFA still has no quiescence search, and the engine uses one thread.

## v10 -- the engine uses its time

**v10 -- Teams +67.65 and FFA +56.33 over v9, at fixed time.** v9 left part of
each move's time unused: a new depth only started while less than 45% (Teams)
or 6% (FFA) of the budget was spent, and a depth the clock cut off was thrown
away. Now Teams starts depths up to 90% and plays the best move of a cut-off
depth, and FFA starts them up to 60%.

**Correction, 20.12.2026.** The FFA numbers in this entry were scored by a wrong rule
and did not use the book. An FFA game is won on points, and the match runner put the
last seat standing first. Scored on points, the same 10,000 games give
**+42.47 +/- 5.11**, with 3,175 first places. The workers never received the opening
book, so all FFA games started from random `classic` openings and say nothing about the
other four setups. Teams is not affected. Details are in
[`docs/AB.md`](docs/AB.md), first entry under Results.

```
Elo   | Teams +67.65 +/- 6.40 (95%)   FFA +56.33 +/- 5.36 (95%)
SPRT  | none -- fixed-budget confirms, not sequential tests
Conf  | FIXED TIME, hash 16, workers 48 (nproc / 2) on a 2x EPYC 7443
      | Teams: classic, movetime 200, net-v5 both sides
      | FFA:   random classic openings (the book was not used), movetime 100,
      |        net-ffa1 both sides
Games | Teams 10,000 (2,500 x 4)   score 5,961.50 (59.6%)
      | FFA   10,000 (2,500 x 4)   score 5,803.67 (58.0%)
Dist  | Teams 45, 9, 300, 27, 998, 32, 804, 23, 262
      | FFA   3, 19, 53, 106, 202, 258, 401, 409, 404, 294, 195, 108, 48 (thirteen)
Null  | Teams -3.56 +/- 9.91, FFA -3.62 +/- 7.61, the v9 fixed-time nulls on
      | the same harness
Base  | v9, same nets and bundle on both sides
Bench | 93,846,865 nodes perft, 146,019 search (unchanged)
Pins  | unchanged
```

FFA placed first in 3,619 of 10,000 games, against 2,500 if level.

### What changed

Three setoptions, each screened at 4,000 games at seed 1; the best per mode
was confirmed at 10,000 games at seed 2. PartialDepth was then split into a
Teams option and `FFAPartialDepth`.

| toggle | screen | default |
|---|---|---|
| TimeFraction 65 (was 45) | +13.64 +/- 9.84 | |
| TimeFraction 90 | +20.26 +/- 9.82 | **90** |
| PartialDepth, Teams, both at 90 | +46.93 +/- 10.10 | **on** |
| FFATimeFraction 15 (was 6) | +25.99 +/- 8.61 | |
| FFATimeFraction 30 | +53.40 +/- 8.31 | |
| FFATimeFraction 60 | +64.22 +/- 8.39 | **60** |
| FFAPartialDepth, both at 60 | -1.62 +/- 7.92 | off, NULL |

- **PartialDepth** searches the last completed depth's best move first at the
  root, so every root move that finished before the cut-off is that move or
  beat it one ply deeper. In Teams it gained +46.93 on top of fraction 90,
  against +20.26 for fraction 90 over 45, in separate matches. In FFA it was
  NULL and stays off.
- At movetime 200 on an M5 Pro, a Teams move now takes 203 ms (was 147) and an
  FFA move 139 ms (was 29).

### Known limits

- These are movetime results. Under a real clock the engine now also spends
  more of the game's time early. That is not measured: `match.py` has no
  clock instrument yet.
- FFA was not shown to level off at 60, the highest value screened.
- Both modes were measured on classic only.
- Every FFA toggle measured before v10 ran on the old 6% clock.

## v9 -- the search prunes

**v9 -- Teams +300 and FFA +169 over v8, at fixed time.** Four pruning toggles
confirmed at both instruments and went default on: RFP and null move in Teams,
LMP and LMR in the paranoid FFA search. SEE stopped letting the other side take
a recapturing king for free. And the core got +70% faster on x86 and +18% on
Apple, bit-exact.

**Correction, 20.12.2026.** The FFA numbers in this entry were scored by a wrong rule
and did not use the book. An FFA game is won on points, and the match runner put the
last seat standing first. Scored on points, the same 10,000 games give
**+167.98 +/- 5.35**, with 4,883 first places. The workers never received the opening
book, so all FFA games started from random `classic` openings and say nothing about the
other four setups. Teams is not affected. Details are in
[`docs/AB.md`](docs/AB.md), first entry under Results.

```
Elo   | Teams +300.58 +/- 9.39 (95%)   FFA +168.75 +/- 5.47 (95%)
SPRT  | none -- fixed-budget confirms, not sequential tests
Conf  | FIXED TIME, hash 16, workers 48 (nproc / 2) on a 2x EPYC 7443
      | Teams: classic, movetime 200, net-v5 both sides
      | FFA:   random classic openings (the book was not used), movetime 100,
      |        net-ffa1 both sides
Games | Teams 10,000 (2,500 x 4)   score 8,494.50 (84.9%)
      | FFA   10,000 (2,500 x 4)   score 7,254.00 (72.5%)
Dist  | Teams 0, 0, 13, 3, 276, 17, 865, 33, 1293
      | FFA   0, 0, 2, 10, 35, 86, 215, 306, 442, 478, 457, 304, 165 (thirteen)
Null  | Teams -3.56 +/- 9.91 over 4,000 games, same harness
      | FFA   -3.62 +/- 7.61 over 4,000 games, same harness
Base  | v8 (597,903), same nets and bundle on both sides
Bench | 93,846,865 nodes perft, 146,019 search (was 597,903)
Pins  | re-measured on all five setups, d4 and d5 moved
```

FFA placed first in 5,011 of 10,000 games, against 2,500 if level.

### What changed

Every toggle was measured one at a time, each on top of the ones already
confirmed. Fixed nodes is 20,000 nodes over 10,000 games. Fixed time is
4,000 games (FFAKillers 10,000).

| toggle | fixed nodes | fixed time | default |
|---|---|---|---|
| FFALMP | +121.23 +/- 5.36 | +104.33 +/- 7.58 | **on** |
| FFALMR (on FFALMP) | +46.67 +/- 4.99 | +14.28 +/- 7.83 | **on** |
| FFAKillers (on both) | +9.16 +/- 4.98 | +3.08 +/- 4.91 | off, NULL |
| RFP | +133.95 +/- 7.00 | +155.54 +/- 11.10 | **on** |
| NullMove (on RFP) | +20.28 +/- 6.54 | +27.33 +/- 10.09 | **on** |
| SEE king fix | +17.70 +/- 6.41 | +12.77 +/- 10.26 | fix |

- **The FFA search finishes a round now.** At 20,000 nodes the old paranoid
  search reached 3.11 plies, under one round, so the root seat never saw its
  own next move. LMP and LMR take it to five.
- **RFP gained more on the clock than at fixed nodes.** The worry was that its
  extra evaluations are invisible to a node count. The subtrees it never
  enters repay them.
- **Bit-exact speedups:** 31 commits in the core that change no node count.
  Rotated CPU-time bench against a byte-identical null: **+70.12%** on a
  2x EPYC 7443 (AVX2, null +0.33%) and **+18.41%** on an Apple M5 Pro (NEON,
  null +0.42%). The column-blocked NNUE layers, VNNI and the fused flush are
  x86-only, which is most of the gap.
- **13 correctness fixes**: go infinite could not be stopped and isready
  waited for the search; one engine crash poisoned every later game in its
  worker; the GUI played every setup with classic's net; malformed GUI requests
  were 500s; gen_data --resume and train.py broke on a truncated line; a grey
  piece wrote one row past the occupancy bitboard; the FFA table answered one
  root's question with another root's score; and others in docs/AB.md.

### Rejected in this window

- **FFAKillers**: CONFIRMED at fixed nodes, NULL at fixed time. It saves
  nodes, and the clock does not see the saving. It stays off.

### Known limits

- The FFA clock still uses about a third of movetime
  (FFA_NEXT_DEPTH_FRACTION). Every FFA number above is on that clock; fixing it
  changes what each toggle is worth.
- FFA has no quiescence search.
- Both confirms are classic only.
- RFP margin 100 is untried as a second arm.

## v8 -- FFA

Free-for-all is playable. It was parsed, generated and perft-tested from the
start, but the search refused it: FFA is not zero-sum between any two seats, so
negamax does not apply. The C core now searches it paranoid -- every node scored
in the ROOT seat's terms, maximised at its own nodes and minimised at the other
three -- alongside the untouched Teams loop.

The engine plays FFA with **net-ffa1**, the first net trained on FFA self-play:
50,000 games at 7,500 nodes with the hand eval teaching, 13,222,513 positions,
epoch 2 of 8 selected on held-out loss.

```
Elo   | +106.05 +/- 5.55 (95%)
SPRT  | none -- a fixed-budget confirm, not a sequential test
Conf  | FIXED TIME movetime 100, hash 16, workers 96, book of 20,000 FFA
      | positions across all five setups, mode FFA
Games | 10,000 (2,500 openings x 4 rotations)   score 6,480.50 (64.8%)
Dist  | 0, 3, 21, 68, 121, 176, 334, 360, 421, 400, 304, 210, 82
      | THIRTEEN buckets -- an FFA rotation sums in thirds, not halves
Null  | NOT RUN at this instrument. Owed, and named here rather than implied.
Base  | the hand evaluation. There is no previous FFA version; v7 refused to
      | search the mode at all.
Bench | 93,846,865 nodes perft, 597,903 search
Pins  | unchanged on all five setups -- the Teams tree did not move
```

Per setup, ~2,000 games each: classic **+129.09 +/- 12.35**, rg **+109.04 +/-
12.90**, by **+102.73 +/- 12.45**, byg **+95.39 +/- 12.46**, modern **+94.33
+/- 11.84**. Strongest where it trained, 8-10 sigma everywhere, 35 Elo between
best and worst -- so one net serves all five and the two-net split the Teams
bundle needs does not repeat.

At fixed nodes 20,000 over 2,500 games it read **+67.35 +/- 10.38**. Two
instruments, both confirms, and the fixed-time number is the larger -- the
reverse of net v4 in Teams. No explanation is offered for that.

### What else changed

- **A transposition table for the paranoid search**, CONFIRMED at **+15.90 +/-
  7.28** over 2,500 games at fixed nodes. FFA had none; iterative deepening to
  depth 7 falls from 47.4M nodes to 24.3M with it.
- **movetime is enforced mid-depth.** The budget was checked only between
  iterative-deepening iterations, and one FFA ply costs ~17x the last, so a
  single iteration overran a 200ms budget by an order of magnitude on a slow
  machine. A fixed-time instrument that always reaches the same depth is a
  fixed-DEPTH instrument wearing the wrong label. The next iteration now gets a
  node cap of (observed nps x time remaining). Teams stays inside budget and
  its node counts are unchanged.
- **The FFA rules model**, all of RULES.md section 8: capture points, the +20
  for an elimination, and the multi-check bonuses. FFA is a points race and
  nothing was awarding points, so a game had no result at all.
- **Repetition detection, elimination and the game loop** in FFA, and `match.py`,
  `gen_data.py`, `book.py` and the net bundle all understand the mode.
- **uci.py replays only the new moves** of a `position` command. Rebuilding from
  move one is O(n^2) over a game -- invisible in Teams at ~100 plies, 3.9x on an
  FFA match at ~250.

### Rejected or void in this window

- **The FFA fixed-time readings before the movetime fix are VOID**: +18.30 +/-
  14.88 at movetime 200 and +75.71 +/- 17.21 at movetime 100, same engines and
  same book, 2.5 sigma apart. A clock that moves the answer 57 Elo when halved
  was not measuring a clock. Both are kept in docs/AB.md as the evidence.
- **net-v5 in FFA**, a Teams net handed to the mode, screened at **-124.50 +/-
  49.31**. FFA falls back to the hand eval rather than a Teams net, and says so.

### Known limits

- No null self-test at movetime 100 in FFA. The confirm is 19 sigma and a null
  will not move it, but it is owed.
- net-ffa1 trained on `classic` self-play alone. It generalises -- 35 Elo across
  the five -- but generation 2 should use `--setup all`.
- FFA training data gets no perspective augmentation: a paranoid score is in the
  mover's terms and does not convert to another seat, so a game yields a quarter
  the rows a Teams game does.
- Validation bottomed at epoch 2 and worsened for six consecutive epochs. The
  next FFA generation wants `--epochs 3`, not 8.
- Source release: `tetrarch-v8.tar.gz` is the committed tree at the tag,
  extracted and selftested before it was attached. No compiled binary --
  the C core is built per machine by `setup.sh`.

## v7 -- net v5

The engine plays with net v5. Generation 5: 125,000 self-play games at 7,500
nodes with net v4 teaching, 8 epochs at lambda 0.7, epoch 5 selected on
held-out loss.

Against net v4, 20,000 games at each instrument: **+7.78 +/- 4.61** at fixed
time and **+10.50 +/- 4.59** at fixed nodes. Both clear zero and agree.

A third compounding generation, and a much smaller step than the ones before
it -- net v4 had beaten the hand eval by +135.19 at fixed nodes. The returns
on repeating this loop unchanged look thin.

The engine also searches about 2.4x more nodes per second than v6 did, with
every move provably unchanged. Three changes, none of which can alter a
decision:

- Lazy accumulator perspectives, +59.8% NPS. Screened at fixed time over
  19,999 games: **+63.37 +/- 4.68**, eight times what net v5 was worth on the
  same instrument.
- The NNUE propagation as int8 SIMD, +23.5% NPS, bit-identical output.
- Pins computed once per node, so a move that cannot expose its own king skips
  the attack scan, +3.9% NPS.

And a rules gap closed: a repetition the search is walking into scores as the
draw it is.

## v6 -- NNUE evaluation

**+76.79 +/- 6.87** at fixed time and **+135.19 +/- 7.36** at fixed nodes,
10,000 games each. The first release to change the evaluation rather than the
search, and the first since v0 where a fresh clone plays differently.

Net v4 was trained on 12.31 M positions from 149,986 games that net v1 played.
Generation N+1 beating generation N is the mechanism the whole NNUE phase
rested on, and it had never once been demonstrated before this.

- The fixed-time instrument was certified with its own null first: -10.77 +/-
  13.96, inside noise. Every earlier fixed-time result rested on an instrument
  that had never been checked.
- Lambda closed at 0.7: the 0.30 and 0.15 arms lose by 94.51 and 124.60.
- Mobility in the hand eval rejected, at both instruments.
- `uci.py` loads `nets/net-v4.nnue` unless told otherwise; `Net=none` still
  selects the hand eval.

## v5 -- quiescence check evasions

**+106.78 ± 6.88** · 10,000 games · fixed nodes 20,000 · Dist 28, 6, 224, 30,
832, 40, 895, 22, 423

When the side to move is in check, quiescence searches every legal move instead
of standing pat, and reports mate when there are none. Previously quiescence
could not see a mate at all.

The largest single gain in the engine, on the one feature predicted to lose:
it costs nodes and wins nothing on node count. That prediction came from
two-player chess, where checks are rarer. A seat here can be checked by three
opponents.

- `search.py`'s reference quiescence mirrors it, so the minimax oracle still
  proves a theorem about the search that actually ships.
- `SEARCH_PINS` re-measured; classic depth 5 7,449 → 7,669.

## v4 -- late move pruning

**+36.09 ± 6.69** · 10,000 games · fixed nodes 20,000 · Dist 96, 6, 437, 36,
968, 33, 683, 16, 225

Drops the quiet tail outright once `4 + depth²` quiet moves have been tried
without a cutoff. Mean depth at the instrument 4.25 → 5.25, a full extra ply.

- `legal >= 1` guard: without it a node could prune every move and report a
  checkmate that is not there. 0 invented mates over 84 positions.
- `match.py` now suffixes a reused `--log` name instead of refusing to start.

## v3 -- lazy evaluation

**+42.88 ± 6.50** · 10,000 games · **fixed time** `movetime 200` · Dist 61, 13,
428, 44, 953, 46, 719, 17, 219

Skips the king-danger term when material alone settles the bound. That term was
54% of all search time. NPS 1,418,577 → 1,620,220 (+14.2%).

- Measured on fixed **time**: it changes speed and not the tree, so a
  fixed-nodes campaign would have reported exactly zero.

## v2 -- late move reductions

**+35.07 ± 6.51** · 10,000 games · fixed nodes 20,000 · Dist 88, 12, 415, 39,
1002, 45, 681, 16, 202

Quiet moves tried late are searched shallower with a null window, at full depth
only if one raises alpha. Mean depth 3.73 → 4.25.

- Rejected in the same window, kept dormant with their verdicts: **history
  heuristic** (dead at the depths this engine reaches) and **PVS** (actively
  negative -- 118.9% of baseline nodes at depth 4).

## v1 -- killer moves

**+50.42 ± 6.41** · 10,000 games · fixed nodes 20,000 · Dist 57, 8, 388, 31,
969, 47, 763, 21, 216

The search had no quiet-move ordering at all. Two killers per ply closed the
largest single ordering gap.

- First result on a harness whose null self-test passes. Two harness bugs had
  to be fixed first: a seat rotation that cancelled nothing (+36.26 Elo of
  phantom advantage) and a null test that collapsed both sides into one
  process.

## Before v1

Phases 0-3: the rules pinned against sources, a 14×14 board with two
independently written move generators agreeing over 10 M positions, perft exact
against Athena to depth 7, a C core, alpha-beta with a transposition table and
quiescence, PGN4, the viewer, and the match runner.

Net v0 was trained on 3.9 M self-play positions and **rejected** at
−40.13 ± 7.01. Phase 4's gate is still open.
