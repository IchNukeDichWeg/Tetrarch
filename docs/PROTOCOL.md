# Tetrarch -- engine protocol

UCI is a two-player protocol. It has one clock per side, one `startpos`, and a
move format that assumes 64 squares. None of that survives contact with a
four-seat 14×14 game, so Tetrarch extends it -- minimally, and every divergence
is listed here.

Where `arianahejazyan/Athena` already made a choice, Tetrarch matches it: a
`Setup` option, and `position <setup>` / `position fen <FEN4>`.

Section references (§n) are to `RULES.md`.

## Divergences from UCI, in full

| # | UCI | Tetrarch | Why |
|---|-----|----------|-----|
| 1 | `position startpos` | `position startpos [setup]`, `position <setup>`, `position fen4 <FEN4>`, `position fen <FEN4>` | There are five start positions, not one (§3) |
| 2 | `wtime`/`btime`, `winc`/`binc` | `rtime`/`btime`/`ytime`/`gtime`, `rinc`/`binc`/`yinc`/`ginc` | Four clocks. Note `btime` means **Blue**, not black |
| 3 | moves are 4-5 chars over 64 squares | 4-6 chars over 196 (`a1`-`n14`), e.g. `h2h3`, `b7c8q` | 14×14 file and rank names |
| 4 | `score mate N` counts moves | counts the mating **team's** moves | The rotation gives each team two plies in four; a ply count would read double |
| 5 | `stop` interrupts the search | honoured at the next completed depth | `stop` is polled between the iterative-deepening depths of the first thread. `isready` during a search is answered at once |
| 6 | -- | `option name Setup` combo: `classic`, `modern`, `by`, `byg`, `rg` | Athena's shape, extended to all five (§3) |
| 7 | -- | `option name Mode` combo: `teams`, `ffa` | Two different games (§2) |
| 8 | -- | `bench`, `perft <depth>`, `print` / `d` | Debug commands; `bench` prints the commit signature |
| 9 | `uciok`/`readyok`/`bestmove` | unchanged | |

## Commands

### `position`

```
position startpos [setup] [moves <m1> <m2> ...]
position <setup>            [moves ...]        # Athena compatible
position fen4 <FEN4>        [moves ...]
position fen  <FEN4>        [moves ...]        # Athena compatible
```

`<setup>` is one of `classic` (the default), `modern`, `by`, `byg`, `rg`.

The FEN4 is a **single token** -- the format contains no spaces once newlines
are stripped, and canonical FEN4 newlines must be removed before sending.
Format details, including the field order and the quirks, are in §11.

### `go`

```
go depth <n>
go nodes <n>
go movetime <ms>
go rtime <ms> btime <ms> ytime <ms> gtime <ms> [rinc ...] [binc ...] ...
go infinite
```

Only the clock belonging to the seat to move is read; the other three are
accepted and ignored. **`btime` is Blue's clock, not black's** -- the collision
with standard UCI is unavoidable and is the reason this table exists.

A `go` with no bound that applies -- bare `go`, `go infinite`, or a standard
host's `go wtime ... btime ...` while Red, Yellow or Green is to move, since
`wtime` names no seat -- searches until `stop`. `stop` takes effect when the
depth in progress completes, so it can lag by one iteration; the bestmove is
the last completed depth's. Under `go infinite` the bestmove is withheld until
`stop` (or `quit`, or end of input) even if the search finishes first, as UCI
requires.

`go` always answers with a `bestmove`. After a `position` that could not be read,
or that has an illegal move in its list, it is `bestmove 0000`, at once and also
for `go infinite`, until a valid one arrives. A limit below 1 is taken as 1. On
a clock the engine never plans to use more than half of the time left.

Pick exactly one instrument. `match.py` refuses a mixture, because mixing
fixed-nodes and fixed-time inside one campaign invalidates it.

### `setoption`

```
setoption name Setup value classic|modern|by|byg|rg
setoption name Mode  value teams|ffa
setoption name Hash  value <mb>
setoption name Threads value <n>      # 1 by default; the threads share the hash
```

Changing `Setup` or `Mode` resets the board, and reloads the net
`nets/bundle.txt` names for the pair unless `Net` has been set explicitly.

`Net` takes a `.nnue` path, a bundle `.txt`, or `none` for the hand eval. Its
default is the bundle. A relative path is looked up from the current directory
first, then from the engine's own. If a file cannot be read, the engine says so
and keeps the net it had. The other options `uci` lists are search toggles and
parameters kept so each can be A/B'd with one `setoption`; their defaults are
what was measured, and `docs/AB.md` records why each is on or off.

A name the engine does not know is answered with `info string unknown option:
<name>`. A check option takes `true`/`false` (also `on`/`off`, `yes`/`no`,
`1`/`0`) and refuses anything else. A number outside the range `uci` declares is
clamped to it, with an info string that says so. `Hash` goes to 65536 (64 GB); if
the machine has less memory, the engine says so and keeps the size it had.
`match.py` stops before the first game on any of the three, and on a net that does
not load.

### `info` lines

```
info depth <d> score cp <n> nodes <n> nps <n> time <ms> pv <move>
info depth <d> score mate <n> ...
```

`score` is from the perspective of the side to move's **team**; in FFA (not
zero-sum) it is the ROOT seat's own paranoid value -- no negation relates one
seat's outlook to another's. In Teams the
seat rotation alternates team every ply, so this is a well-defined two-player
score (§2). `mate n` counts the mating team's own moves.

The `pv` is the whole variation, walked out of the transposition table by
`core.pv`. With `MultiPV > 1` each line carries a `multipv` rank, best first,
and every line has an exact score rather than a bound -- the root gives up its
cutoffs to make that true, which costs several times the nodes. Mate scores are
counted in TEAM moves, not plies, since a team moves once per two seats.

## Not implemented yet

* **MultiPV in FFA** -- the paranoid search prices ONE line whatever MultiPV
  asks for (ranking every root move for one fixed root needs a C entry that
  takes the root explicitly); the single line is streamed under the multi
  contract. FFA itself searches since v8.
* **`ponder`** -- `go ponder` is read as an ordinary `go`, and `stop` is
  depth-granular rather than immediate (divergence 5).
* **The 50-move rule inside the search** -- `match.py` adjudicates the 50-move
  draw at the game level (§10.1). Repetition IS in the search: `option name Repetitions`, default
  on, scores the first repeat of a position the game or the line has already
  been through as a draw, over the `position ... moves` history (§10.2).
* **1-point queens across a FEN4 boundary** -- FEN4 cannot represent them
  (§11.2), so a position sent as FEN4 loses the distinction. Send `position
  fen4 <start> moves ...` rather than the current position when it matters;
  `match.py` does.
