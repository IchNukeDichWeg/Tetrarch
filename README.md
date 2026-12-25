# Tetrarch

A four-player chess engine built to play the strongest 4PC it can -- 14x14,
four seats, Teams and FFA.

[![release](https://img.shields.io/github/v/release/IchNukeDichWeg/Tetrarch?label=release)](https://github.com/IchNukeDichWeg/Tetrarch/releases)
[![license](https://img.shields.io/github/license/IchNukeDichWeg/Tetrarch)](LICENSE)

Python owns the root -- iterative deepening, time management, protocol, tooling.
A C shared library owns the per-node loop -- board, movegen, ordering, transposition
table, pruning, quiescence, NNUE inference. A pure-Python reference engine is the
source of truth, and `selftest.py` asserts the C core agrees with it bit for bit.

## Quick start

```bash
git clone https://github.com/IchNukeDichWeg/Tetrarch.git
cd Tetrarch
./setup.sh
```

That is the whole of a fresh-machine setup: it installs what is missing (numpy,
flask, on Linux also a compiler), builds the C core, and then runs the full test ladder --
a setup that reports success and leaves a broken build costs a whole campaign to discover.
On macOS the compiler comes from `xcode-select --install`.
numpy is required. flask is only the GUI's: if it will not install, setup warns,
the engine and the ladder carry on without it, and the GUI checks are skipped.

No virtualenv. Everything is a plain `python3 something.py`.

```bash
python3 uci.py                 # the engine, speaking the protocol
python3 selftest.py            # the full ladder, about 3 minutes on an M5 Pro
python3 gui/app.py             # viewer + play, http://127.0.0.1:7442
```

Two pages. `/` replays a PGN4 you paste -- `gui/viewer.html` also opens straight
off disk with no server at all. `/play` is an interactive board: set each of the
four seats to Human or Engine and play, in Teams or free-for-all -- the engine
plays both, FFA since v8. Both pages pick the net the way the engine does, by
mode and setup (`nets/bundle.txt`).

The options that matter for playing and analysis, all set with `setoption`:

| option | default | |
|---|---|---|
| `Mode` | `teams` | `teams` or `ffa` |
| `Setup` | `classic` | `classic`, `modern`, `by`, `byg` or `rg` |
| `Hash` | 64 | in MB, up to 65536 |
| `Threads` | 1 | leave it at 1: two threads lost about 15 Elo in both modes |
| `Net` | `nets/bundle.txt` | a net file, a bundle, or `none` for the hand evaluation |
| `MultiPV` | 1 | the best lines instead of one |

The rest are search switches for measuring. [`docs/PROTOCOL.md`](docs/PROTOCOL.md) has
the protocol.

## Strength

![Elo, search depth and speed of each release](docs/progress.svg)

The numbers behind the graph, and how to read them: [`docs/PROGRESS.md`](docs/PROGRESS.md).

Every release below has at least one gain confirmed over 10,000 games or more, with a
full four-game seat rotation. Some rows come from shorter matches: 2,500 games for the
FFA transposition table, 4,000 for the v9 results at fixed time and 6,719 for v11 in
Teams. The harness was tested with the same engine on both sides. The fixed-nodes
harness is certified at −0.31 ± 6.58 after an orientation fix; the fixed-time
harness at −3.56 ± 9.91 in Teams and −3.62 ± 7.61 in FFA
([`docs/AB.md`](docs/AB.md), Harness validity).

**v12 against v11**, fixed time, 10,000 games in each mode: **Teams +186.61 ± 7.31**
(movetime 200, `classic`) and **FFA at least +21.48 ± 5.35** (movetime 100). In 549 of the
FFA games v11 made an illegal move, because it does not know the corrected rules, and those
games have no score. The value counts them all as losses for v12; counted as wins it is
+60.19 ± 5.36.

The v11 row in FFA was measured before v11's bug fixes and speed changes. Those cost or
gained nothing that the match could show: −2.26 ± 7.29 over 4,725 games. Rows below that list two instruments give fixed nodes /
fixed time.

The FFA rows up to v10 were scored with the last seat standing as the winner, but FFA is won on
points. Scored on points, the same games give +42.47 ± 5.11 for v10. The v9 and v10 FFA
games were also all played from `classic`. The other FFA rows up to v10 are listed
both ways in [`docs/AB.md`](docs/AB.md), "FFA results up to v10", except the v8
transposition table.

| release | feature | Elo | instrument |
|---|---|---|---|
| [v12](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v12) | Teams: history ordering with a malus | **+176.50 ± 7.22** | fixed time |
| [v12](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v12) | FFA: correction for whose turn it is | **+22.57 ± 4.99** | fixed time |
| [v11](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v11) | FFA: search for points + net-ffa3 | **+166.33 ± 5.82** | fixed time |
| [v11](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v11) | Teams: 15 bug fixes + faster core | **+16.75 ± 7.65** | fixed time |
| [v10](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v10) | Teams: depth start at 90% + PartialDepth | **+67.65 ± 6.40** | fixed time |
| [v10](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v10) | FFA: depth start at 60% | **+56.33 ± 5.36** | fixed time |
| [v9](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v9) | reverse futility pruning | **+133.95 ± 7.00** / **+155.54 ± 11.10** | both |
| [v9](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v9) | FFA late move pruning | **+121.23 ± 5.36** / **+104.33 ± 7.58** | both |
| [v9](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v9) | FFA late move reductions | **+46.67 ± 4.99** / **+14.28 ± 7.83** | both |
| [v9](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v9) | null-move pruning | **+20.28 ± 6.54** / **+27.33 ± 10.09** | both |
| [v9](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v9) | SEE king-recapture fix | **+17.70 ± 6.41** / **+12.77 ± 10.26** | both |
| [v8](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v8) | FFA: paranoid search + net-ffa1 | **+106.05 ± 5.55** | fixed time |
| [v8](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v8) | FFA transposition table | **+15.90 ± 7.28** | fixed nodes |
| [v8](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v8) | Teams: no losing captures in quiescence | **+16.32 ± 4.58** / **+23.09 ± 4.56** | both |
| [v8](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v8) | Teams: faster quiescence | **+10.48 ± 4.57** | fixed time |
| [v7](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v7) | lazy accumulator perspectives | **+63.37 ± 4.68** | fixed time |
| [v7](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v7) | NNUE net v5 | **+7.78 ± 4.61** | fixed time |
| [v6](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v6) | NNUE evaluation (net v4) | **+76.79 ± 6.87** | fixed time |
| [v5](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v5) | quiescence check evasions | **+106.78 ± 6.88** | fixed nodes |
| [v4](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v4) | late move pruning | +36.09 ± 6.69 | fixed nodes |
| [v3](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v3) | lazy evaluation | +42.88 ± 6.50 | fixed time |
| [v2](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v2) | late move reductions | +35.07 ± 6.51 | fixed nodes |
| [v1](https://github.com/IchNukeDichWeg/Tetrarch/releases/tag/v1) | killer moves | +50.42 ± 6.41 | fixed nodes |

Since v0 the search tree at classic depth 5 has gone from 228,628 nodes to 3,324, with the
hand evaluation. In Teams the mean depth at a 20,000-node budget went from 3.73 to 5.25 before v9. v9 also made the
core +70% faster on x86 (2x EPYC 7443) and +18% on Apple (M5 Pro), node for node
identical. v11 adds +12% in Teams and +7% in FFA on x86 (EPYC 7R32), and about +56% and
+41% on the M5 Pro, again node for node identical.

Chess intuition about a feature's value does not carry over to four seats: the check
evasions of v5 were predicted to lose and gained 106.78. Rejected ideas are in
[`docs/AB.md`](docs/AB.md) too.

## The game

4PC has five starting setups -- `classic`, `modern`, `by`, `byg`, `rg` --
differing only in each seat's king/queen placement. All five are supported.
**Tetrarch defaults to `classic`**, where the theory and the strong opposition are;
`modern` has been the live default since 2022.

[`docs/RULES.md`](docs/RULES.md) is the normative rules reference. Every rule carries
its source; anything unconfirmed is an explicit `ASSUMPTION:` with the cheapest
experiment that would settle it. Read it before touching engine code -- four-player
en passant, per-seat castling and dead-seat scoring are all places where the obvious
guess is wrong.

Move generation is verified two ways: two independently written generators agreeing
over 10,000,000 random positions, and perft exact against
[Athena](https://github.com/arianahejazyan/Athena) to depth 7 (1,735,784,286 nodes).

## Documentation

| | |
|---|---|
| [`docs/RULES.md`](docs/RULES.md) | the normative rules, with sources and assumptions |
| [`docs/AB.md`](docs/AB.md) | every measured result, rejection and harness bug |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Elo, depth and speed of every release |
| [`docs/PERFT.md`](docs/PERFT.md) | pinned node counts and the reference machine |
| [`docs/PROTOCOL.md`](docs/PROTOCOL.md) | how the protocol diverges from UCI, and why |
| [`docs/RELEASING.md`](docs/RELEASING.md) | what earns a version number |
| [`CHANGELOG.md`](CHANGELOG.md) | one entry per confirmed gain |

## Development

```bash
make            # build the C core
make test       # the selftest ladder
make quick      # build + the movegen/C-core sections only: the inner loop, not the gate
make bench      # the bench signature
make dist       # source tarball
```

`selftest.py` runs before every commit, including pure-Python ones. It pins perft,
cross-checks both move generators, asserts the C core and the Python reference agree
on eval and Zobrist keys bit for bit, and checks that every search toggle sits at
the default its A/B gave it -- a toggle that silently flipped would make every
later A/B a comparison against something nobody measured.

Measuring a change:

```bash
python3 match.py 500 --log screen.jsonl --opt-a SEEOrder=true --nodes 20000 --workers 0 \
    --net-a nets/bundle.txt --net-b nets/bundle.txt
```

Without the two nets both sides play with the hand evaluation.

The positional argument is **opening positions, not games** -- each is played four
times as a full seat rotation, because seat identity is worth more Elo than most
engine changes. Results are reported as Elo with its error margin plus the distribution
of the rotation scores, nine buckets in Teams and thirteen in FFA.

## Layout

```
uci.py              the protocol            match.py     engine-vs-engine, seat rotation
selftest.py         the test ladder         bench.py     node/nps benchmark
gen_data.py         self-play positions     train.py     NNUE trainer
book.py             opening books

tetrarch/           board, movegen x2, search root, eval, NNUE, PGN4, C binding
src/c/tetrarch.c    board, movegen, perft, eval, transposition table, search
nets/               quantised nets the engine loads
books/              the FFA opening book
scripts/            campaigns on rented machines, the progress graph, a thread probe
gui/                viewer.html (standalone), play.html, app.py (the engine behind both)
docs/               rules, results, perft, protocol, releasing
```

## Status

The engine plays Teams and free-for-all in all five setups. The story of each release is
in [`CHANGELOG.md`](CHANGELOG.md).

**Teams** is an alpha-beta search with net v5 on `classic` and net v7 on the other four
setups (`nets/bundle.txt`).

**FFA** is searched paranoid: every node is scored for the seat that has to find a move,
because FFA is not zero-sum between any two seats. FFA is won on points, and since v11
the search plays for them. One net, net-ffa3, covers all five setups. It was trained on
299,943 self-play games, under the rules before v12.

v12 corrected the rules in several places. v11 and older may play an illegal move in FFA
after a player is mated.

**Known limits.** Two threads play weaker than one, and the cause is not known yet. The use of the clock is measured at a fixed time per move only. Under a
real clock the engine spends more of the game's time early, and that is not measured yet;
`match.py --tc BASE+INC` can do it. Not yet built: full bitboards.

## License and credit

MIT -- see [LICENSE](LICENSE).

No third-party code is vendored or copied into this repository. Everything here
was written for it. What the projects below contributed was knowledge: what the
rules of 4PC actually are, how the position format is spelled, and node counts
to check a move generator against. Rules of a game and perft counts are facts
rather than authorship, so nothing here is a derivative work -- but they saved
a great deal of time and are worth reading, so they are named wherever they were
used rather than only here.

- [`arianahejazyan/Athena`](https://github.com/arianahejazyan/Athena) (MIT) --
  C++ 4PC engine. Its `tests/data/perft.txt` is the external cross-check for
  the `modern` move generator ([`docs/PERFT.md`](docs/PERFT.md)), and its
  `Setup` option and `position <setup>` form are the protocol conventions this
  engine matches ([`docs/PROTOCOL.md`](docs/PROTOCOL.md)). Castling geometry,
  en passant and promotion behaviour were read from it and cited throughout
  [`docs/RULES.md`](docs/RULES.md) as `[athena]`.
- [`obryanlouis/4pchess`](https://github.com/obryanlouis/4pchess) -- C++ 4PC
  engine, Teams only. Cited as `[4pc]` where it settles a rule question.
- [`TheThirdOne/fen4`](https://github.com/TheThirdOne/fen4) -- Rust parser and
  writer for the FEN4 position format, and normative for it here. Cited as
  `[fen4]`.

The full source list, including chess.com's own documentation and the live
lobby, is the table at the top of [`docs/RULES.md`](docs/RULES.md); every rule
in that file names where it came from and flags where it is an assumption
instead.

`numpy` and `flask` (the GUI's only) are runtime dependencies, installed rather
than vendored, and are not redistributed here.
