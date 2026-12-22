#!/usr/bin/env python3
"""match.py -- headless engine-vs-engine matches with a full seat rotation.

    python3 match.py 250 --log run.jsonl --nodes 20000
    python3 match.py 250 --log run.jsonl --engine-b random --workers 0
    python3 match.py 250 --log run.jsonl --tc 10+0.1 --workers $(($(nproc)/2))

The positional argument is the number of **opening positions**, not games.
Total games = positions x 4, because a paired game here is a full seat
rotation, not two games.

THE ROTATION
    Seat identity is worth more Elo than most engine changes, so a result that
    has not cancelled it is not a result. Each opening is played four times:

        rotation 0  board as generated   A gets the ORIGINAL R+Y armies
        rotation 1  board turned 90 deg   A gets the ORIGINAL R+Y armies
        rotation 2  board turned 180 deg  A gets the ORIGINAL B+G armies
        rotation 3  board turned 270 deg  A gets the ORIGINAL B+G armies

    on an even-numbered opening, and the other way round on an odd one. What
    matters is which ORIGINAL armies an engine receives, not which seat index
    it is handed. Rotating the board shifts every seat's colour, so rotating
    the team assignment along with it cancels nothing -- see play_game. A also
    moves first in exactly two of the four.

    The opening's parity is the second half of the cancellation. Holding the
    table above fixed would cancel the army and the tempo but leave the board's
    ORIENTATION aliased with the team assignment, and the engine is not
    orientation-invariant, so a term worth about -2.6 Elo against A survived --
    which is what the Teams null self-test was measuring. Alternating on the
    opening gives A each original team at each orientation equally often over
    any even opening count. Costs nothing and needs no extra games.

    Score sum per opening runs 0..4 in half-point steps, which is the
    nine-bucket distribution reported below -- NOT a pentanomial, which would
    assume two games per opening.

THE ROTATION IN FFA (--mode ffa)
    Free-for-all has no teams, so the pairing is one against the field:
    engine A takes one seat, engine B the other three, and the four rotations
    move A around the four seats. The board is NOT turned -- moving A between
    the seats of one fixed position IS the cancellation, and it leaves the
    four games of an opening sharing an identical start.

    A 2v2 pairing was rejected: adjacent and opposite seat pairs are
    different games, so cancelling that needs six arrangements where 1v3
    needs the four already there.

    A game scores A's share of its three pairwise contests, on points alone
    with ties split (RULES.md 7), so it lands on thirds, expects 0.5 between
    equal engines, and sums to one of THIRTEEN values over a rotation. Teams
    and FFA runs therefore cannot be pooled: different pairing, different
    scale, different distribution.

    The null is exact rather than statistical. Two identical deterministic
    engines produce four move-identical games, in which A is simply each of
    the four seats in turn, so the rotation sums to 2.0 every time with zero
    variance. Seat identity is cancelled by construction, not on average.

    FFA games are LONG: the smoke runs average ~320 plies against a 400-ply
    cap, so a fifth of games are adjudicated on the standing rather than
    played out. That is defensible -- FFA has a meaningful standing at any
    moment, unlike Teams -- but it is the instrument, and it should be stated
    with any result rather than discovered afterwards.

THREE IMPLEMENTATION NOTES, each of which cost real money to learn elsewhere
    * Workers are fed from a generator through Pool.imap_unordered, whose task
      handler is a thread. A plain multiprocessing.Queue silently deadlocks on
      macOS past 32767 items, and a run bigger than that hangs with no error.
    * Each engine command gets its own subprocess. Two engine versions must
      never share a process: dlopen returns the stale same-name image and you
      get a silent fallback to the wrong engine.
    * The progress bar is NOT gated on isatty(). It is written to stderr
      unconditionally, so piping through `tee` keeps it. Use --quiet to silence.

Ctrl-C prints the running summary and the distribution. The per-game log is
written as it goes, so a hard kill is still recoverable from --log.
"""

import argparse
import json
import math
import multiprocessing
import os
import queue
import random
import shlex
import signal
import subprocess
import sys
import threading
import time

from tetrarch.board import (
    Board, start_board, rotate, SETUPS, DEFAULT_SETUP, MODE_TEAMS, MODE_FFA,
    move_str, SEAT_NAMES,
)
from tetrarch import core
from tetrarch import movegen as gen
from tetrarch import game
from tetrarch.game import ffa_score
from tetrarch import pgn4

#: Games to average the live rate over. The pool returns short games first and
#: long ones last, so a rate computed since the start falls throughout every
#: run -- it reads as the machine slowing down when nothing has changed, and
#: that has cost real time to suspicion twice. A trailing window says what is
#: happening now, and the elapsed clock beside it says how long it has been.
RATE_WINDOW = 100


def _clock(secs):
    secs = int(max(secs, 0))
    return "%dm%02ds" % (secs // 60, secs % 60) if secs < 3600 \
        else "%dh%02dm" % (secs // 3600, (secs % 3600) // 60)


def _live_rate(stamps, done, elapsed):
    """Completions per second over the last RATE_WINDOW, or since the start
    while there are too few to say anything."""
    window = stamps[-RATE_WINDOW:]
    if len(window) > 1:
        span = window[-1] - window[0]
        if span > 1e-9:
            return (len(window) - 1) / span
    return done / max(elapsed, 1e-9)


ROTATIONS = 4
#: Adjudicate a draw rather than play forever. 50-move already covers most of
#: it; this is the backstop.
MAX_PLIES = 400
RANDOM_ENGINE = "random"
#: Every "+/-" this file prints is Z95 standard errors -- a 95% interval, not
#: one sigma. So a sigma count is `Z95 * Elo / margin`, and dividing Elo by the
#: margin understates it by exactly this factor. That slip put "0.9 sigma" next
#: to the null that certified the fixed-nodes harness; it was 1.77.
Z95 = 1.96


# --- engine driver ----------------------------------------------------------

#: Info strings that mean the engine is not the one that was asked for.
COMPLAINTS = ("could not", "unknown option", "error handling",
              "missing net", "no net bundled", "unknown setup",
              "unknown mode", "not understood")


def check_options(command, lines, opts):
    """Refuse an option the engine does not list, or a number outside the
    range it declares. An engine ignores the first and clamps the second, and
    either way the run measures something else than its banner says."""
    ranges = {}
    for line in lines:
        words = line.split()
        if words[:2] != ["option", "name"] or "type" not in words:
            continue
        at = words.index("type")
        spec = words[at:]
        ranges[" ".join(words[2:at]).lower()] = (
            (int(spec[spec.index("min") + 1]), int(spec[spec.index("max") + 1]))
            if "min" in spec and "max" in spec else None)
    for name, value in opts:
        if name.lower() not in ranges:
            raise RuntimeError("engine %r has no option %r" % (command, name))
        limits = ranges[name.lower()]
        if limits is None:
            continue
        try:
            inside = limits[0] <= int(value) <= limits[1]
        except ValueError:
            inside = False
        if not inside:
            raise RuntimeError("engine %r: %s=%s is not a number from %d to %d"
                               % ((command, name, value) + limits))


#: Seconds an engine may take to start or to answer `isready`. Generous: a
#: hundred workers starting at once load their nets at the same time.
READY_TIMEOUT = 120.0
#: Seconds on top of what a move was given before a silent engine counts as
#: failed. An engine that is only slow has flagged or overrun long before.
MOVE_GRACE = 60.0


def move_timeout(go):
    """Seconds to wait for a bestmove. Fixed nodes and fixed depth have no
    clock, so they get a ceiling no real search of ours comes near."""
    words = go.split()
    if words[1] == "movetime":
        return int(words[2]) / 1000.0 + MOVE_GRACE
    if words[1] == "nodes":
        return max(600.0, int(words[2]) / 10000.0)
    if words[1] == "depth":
        return 3600.0
    clocks = [int(b) for a, b in zip(words[1::2], words[2::2])
              if a.endswith("time")]
    return max(clocks) / 1000.0 + MOVE_GRACE


class UciEngine:
    """One engine subprocess speaking the protocol in docs/PROTOCOL.md."""

    def __init__(self, command, setup, mode, hash_mb=16, net=None, opts=()):
        self.command = command
        # In a session of its own, so that _kill reaches everything the command
        # started and not only the shell. Ctrl-C no longer goes to the engine;
        # it ends when its worker does and its stdin closes.
        self.proc = subprocess.Popen(
            command, shell=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1,
            start_new_session=True)
        # A pipe read cannot time out, so a thread reads and the match waits on
        # the queue. An engine that was alive but silent used to block its
        # worker for good, on a clock too: the clock is charged on the answer.
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        #: Lines read since the last command that is checked for complaints.
        self.seen = []
        try:
            self._handshake(setup, mode, hash_mb, net, opts)
        except Exception:
            self.close()
            raise

    def _handshake(self, setup, mode, hash_mb, net, opts):
        self._send("uci")
        self._wait_for("uciok")
        # --hash goes through the same test, for engines that declare it.
        size = (("Hash", hash_mb),) if any(
            s.lower().startswith("option name hash ") for s in self.seen) else ()
        check_options(self.command, self.seen, tuple(opts) + size)
        self._send("setoption name Setup value %s" % setup)
        self._send("setoption name Mode value %s" % ("teams" if mode else "ffa"))
        self._send("setoption name Hash value %d" % hash_mb)
        # What the engine says about its own default nets up to here does not
        # matter; what it says about the net and the options we send does.
        self._send("isready")
        self._wait_for("readyok")
        # No net means the throwaway hand eval. One binary, two evals, so the
        # NNUE-vs-hand A/B differs by exactly this line.
        self._send("setoption name Net value %s" % (net if net else "none"))
        self.optional = ("setup",) if net else ("setup", "net")
        # Arbitrary per-side options, so a new search toggle is A/B-able
        # without editing this file again.
        for name, value in opts:
            self._send("setoption name %s value %s" % (name, value))
        self._ready()

    def _kill(self):
        """Kill the engine with its children. `cd x && python3 uci.py` and the
        bridges run the real engine as a child, and one that hangs in a search
        would keep a core busy for the rest of the match."""
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (AttributeError, OSError):       # Windows, or already gone
            self.proc.kill()

    def _last_words(self):
        said = [s for s in self.seen if any(w in s for w in COMPLAINTS)]
        return " (%s)" % said[-1] if said else ""

    def _ready(self):
        """Wait for `readyok`, and refuse an engine that complained.

        A wrong net path leaves the engine's own net playing, and it only says
        so in an info string. Every game would then measure another engine
        than the one in the banner.
        """
        self.seen = []
        self._send("isready")
        self._wait_for("readyok")
        for line in self.seen:
            # Every engine gets Setup, and `Net none` when no net was named.
            # One without these options plays the position it is sent all the
            # same.
            if "unknown option" in line and \
                    line.lower().split()[-1] in self.optional:
                continue
            if line.startswith("info string") and \
                    any(word in line for word in COMPLAINTS):
                raise RuntimeError("engine %r: %s" % (self.command, line))

    def _send(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        except ValueError:                  # the pipe was closed under us
            pass
        self.lines.put("")

    def _wait_for(self, token, timeout=None):
        timeout = READY_TIMEOUT if timeout is None else timeout
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            try:
                # Tested before the queue: an engine that never stops talking
                # is as stuck as a silent one.
                if left <= 0:
                    raise queue.Empty
                line = self.lines.get(timeout=left)
            except queue.Empty:
                self._kill()
                raise RuntimeError("engine %r did not answer within %.0f s"
                                   % (self.command, timeout)) from None
            if not line:
                self.lines.put("")          # and stays dead for the next call
                raise RuntimeError("engine %r died%s" % (
                    self.command, self._last_words()))
            line = line.strip()
            self.seen.append(line)
            if line.startswith(token):
                return line

    def newgame(self, setup):
        # The setup of this game, not of the run: a book mixes all five, and a
        # bundle picks the net by it.
        self._send("setoption name Setup value %s" % setup)
        self._send("ucinewgame")
        self._ready()

    def bestmove(self, start_fen4, moves, go):
        position = "position fen4 %s" % start_fen4
        if moves:
            position += " moves " + " ".join(moves)
        self.seen = []
        self._send(position)
        self._send(go)
        line = self._wait_for("bestmove", move_timeout(go))
        parts = line.split()
        return parts[1] if len(parts) > 1 else None

    def close(self):
        try:
            if self.proc.poll() is None:
                self._send("quit")
                self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            self._kill()
        # A dead engine's pipe still holds unflushed text; closing it here
        # keeps the BrokenPipeError out of interpreter shutdown.
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass


_ENGINE_CACHE = {}


def get_engine(side, command, setup, mode, hash_mb=16, net=None, opts=()):
    """One subprocess per side per worker, reused across games.

    Keyed on `side` as well as configuration. Without it a null self-test --
    identical command, net and options on both sides -- collapses into a single
    process, so all four seats share one transposition table and the run
    validates a setup no real A/B ever uses. Every A/B that differs in a net or
    an option got two processes and was measuring something else.
    """
    if command == RANDOM_ENGINE:
        return RANDOM_ENGINE
    # Not keyed on the setup: newgame sends it, and a process per setup would
    # give each worker five per side.
    key = (side, command, mode, hash_mb, net, opts)
    engine = _ENGINE_CACHE.get(key)
    # A process that died in an earlier game is replaced, not reused. It used
    # to stay cached, so one crash turned every later game in that worker into
    # "engine start: BrokenPipeError" -- measured, 11 of 12 games of a run lost
    # to a single crash in game 2, every rotation after it incomplete and
    # dropped from the Elo. The crash itself is still scored where it happened.
    #
    # poll() alone is not enough: the pipe reads EOF a moment before the
    # process has finished exiting, so a crash in the last game can still look
    # alive here. A newgame that fails gets one fresh process before the game
    # is given up as an engine-start error.
    if engine is not None:
        if engine.proc.poll() is None:
            try:
                engine.newgame(setup)
                return engine
            except (OSError, RuntimeError, ValueError):
                pass
        engine.close()
    engine = UciEngine(command, setup, mode, hash_mb, net, opts)
    _ENGINE_CACHE[key] = engine
    engine.newgame(setup)
    return engine


# --- openings ---------------------------------------------------------------

#: Set once in main, and handed to every pool worker by _worker_init. It used to
#: rely on fork() copying it. macOS spawns workers and so does Linux from
#: Python 3.14 (forkserver), and there every worker saw None and silently
#: played `--opening-plies` random plies of `--setup` instead of the book.
#: All five v10 FFA matches were played that way (docs/AB.md, "The book never
#: reached the workers").
BOOK = None


def _worker_init(book):
    global BOOK
    BOOK = book
    _ignore_sigint()


def per_setup(games, book):
    """Split a book run into one result per setup.

    A book spanning the five setups makes the headline Elo an average over
    them, which hides the thing worth knowing: a net trained on one setup and
    a net trained on all five do not differ evenly. The mapping back is exact
    -- match.py records each game's opening seed and the book records each
    position's setup -- so this needs no extra games, only the log.
    """
    # Grouped by OPENING, not by game, and then summed over the rotation --
    # exactly what summarise() does for the headline. The four seat-rotation
    # games of one opening share a start position and cancel seat identity, so
    # they are strongly correlated; treating them as four independent samples
    # understates the interval by up to a factor of two. Incomplete rotations
    # are dropped for the same reason the headline drops them: a partial
    # rotation is seat bias, not a result.
    buckets = {}
    for g in games:
        if g.get("score") is None:
            continue
        setup = book[g["opening"] % len(book)][0]
        buckets.setdefault(setup, {}).setdefault(g["opening"], []).append(
            g["score"])

    out = ["", "  setup     openings    rate       Elo"]
    for setup in SETUPS:
        by_opening = buckets.get(setup)
        if not by_opening:
            continue
        sums = [sum(v) for v in by_opening.values() if len(v) == ROTATIONS]
        if not sums:
            continue
        rate = sum(sums) / (ROTATIONS * len(sums))
        mean = sum(sums) / len(sums)
        var = sum((s - mean) ** 2 for s in sums) / max(len(sums) - 1, 1)
        err = Z95 * math.sqrt(var / len(sums)) / ROTATIONS
        out.append("  %-9s %6d   %.4f   %+7.2f +/- %.2f"
                   % (setup, len(sums), rate, elo(rate),
                      (elo(min(rate + err, 0.9999))
                       - elo(max(rate - err, 0.0001))) / 2
                      if len(sums) > 1 else float("inf")))
    return "\n".join(out)


def make_opening(setup, mode, plies, seed):
    """A start position reached by `plies` random legal moves. Deterministic."""
    rng = random.Random(seed)
    b = start_board(setup, mode)
    for _ in range(plies):
        legal = gen.gen_legal(b)
        if not legal:
            return None
        b.make(rng.choice(legal))
    # A seat can lose its king on the way (§7.1), and then it is no opening.
    if not all(b.alive) or not gen.has_legal(b):
        return None
    return b


# --- the clock instrument --------------------------------------------------

#: `--tc` travels to the workers inside the go string, so the job tuple and
#: every log written before it existed keep their shape. A go string that
#: starts with this is a clock, anything else is sent as it is.
CLOCK_PREFIX = "clock "


class Clocks:
    """One clock per seat, as chess.com runs four-player games.

    Each move is charged the WALL time of the whole `position` + `go` round
    trip as match.py sees it, then the increment is added. That includes the
    engine's position replay and the pipe, which a real server charges too.
    A seat whose clock reaches zero has flagged; the game loop decides what a
    flag costs. Not modelled: chess.com's lag compensation, and any delay
    rather than increment.
    """

    def __init__(self, base_ms, inc_ms):
        self.left = [float(base_ms)] * 4
        self.inc = int(inc_ms)

    @classmethod
    def from_go(cls, go_string):
        if not go_string.startswith(CLOCK_PREFIX):
            return None
        base, inc = go_string[len(CLOCK_PREFIX):].split()
        return cls(int(base), int(inc))

    def go(self):
        """rtime/btime/ytime/gtime and the four incs (PROTOCOL.md)."""
        return "go " + " ".join(
            ["%stime %d" % (c.lower(), max(1, int(t)))
             for c, t in zip(SEAT_NAMES, self.left)]
            + ["%sinc %d" % (c.lower(), self.inc) for c in SEAT_NAMES])

    def spend(self, seat, seconds):
        """Charge a move. False if the seat flagged on it."""
        self.left[seat] -= seconds * 1000.0
        if self.left[seat] <= 0:
            return False
        self.left[seat] += self.inc
        return True


def parse_tc(text):
    """`BASE+INC` in seconds, e.g. `10+0.1`, to (base_ms, inc_ms)."""
    base, _, inc = text.partition("+")
    try:
        base_ms = int(round(float(base) * 1000))
        inc_ms = int(round(float(inc or 0) * 1000))
    except OverflowError:                   # inf and 1e400 are not clocks
        raise ValueError(text)
    if base_ms < 1 or inc_ms < 0:
        raise ValueError(text)
    return base_ms, inc_ms


# --- one game ---------------------------------------------------------------

def ffa_seats(rotation):
    """(A's seat, B's three seats) for one rotation.

    A takes each seat once over the four. That IS the seat cancellation in
    FFA: the board is not turned, unlike Teams, so the four games of an
    opening share a literally identical start position.
    """
    return rotation, [s for s in range(4) if s != rotation]


def play_game_ffa(job):
    """One FFA game: engine A on one seat, engine B on the other three.

    A one-against-the-field test, not two-against-two. Which two seats an
    engine holds changes the game -- adjacent and opposite are different
    positions -- so a 2v2 pairing needs six arrangements to cancel, while
    1v3 cancels in the four the rotation already provides.

    The board is NOT rotated here, unlike Teams. Moving A between the four
    seats of one fixed position IS the seat-identity cancellation, and it
    leaves the four games of an opening sharing a literally identical start.

    Engine B gets three subprocesses rather than one. Three seats sharing a
    transposition table see each other's search results inside the same game
    tree, which is extra effective hash that A's single seat does not get --
    a real bias toward B, and cheaper to avoid than to measure.
    """
    (index, opening_seed, rotation, setup, mode, plies, cmd_a, cmd_b,
     go_string, seed, want_pgn4, net_a, net_b, hash_mb, opts_a, opts_b) = job

    if BOOK is not None:
        setup, fen4 = BOOK[opening_seed % len(BOOK)]
        board = Board.from_fen4(fen4, mode)
    else:
        board = make_opening(setup, mode, plies, opening_seed)
    if board is None:
        return None
    start_fen4 = board.to_fen4().replace("\n", "")

    a_seat, b_seats = ffa_seats(rotation)
    engines = {}
    try:
        engines[a_seat] = get_engine("A", cmd_a, setup, mode, hash_mb,
                                     net_a, opts_a)
        for n, seat in enumerate(b_seats):
            engines[seat] = get_engine("B%d" % n, cmd_b, setup, mode, hash_mb,
                                       net_b, opts_b)
    except Exception as exc:                                   # noqa: BLE001
        return {"index": index, "error": "engine start: %r" % (exc,)}

    rng = random.Random(seed)
    moves, played, keys = [], [], []      # keys: for the threefold rule
    score = None
    reason = ""
    clocks = Clocks.from_go(go_string)
    flag = None

    for _ply in range(MAX_PLIES):
        ended = game.resolve(board, keys)
        if ended:
            # A stable one-word key, because the summary's reason histogram
            # splits on the first word. The readable version is derivable
            # from the points and alive fields the record already carries.
            reason = ended["over"].replace(" ", "-")
            score = ffa_score(board, a_seat)
            break
        drawn = game.finish(board, keys)
        if drawn:
            # A real ending under the rules, so finish() has paid for it
            # before the standing is read. The ply cap below is an
            # adjudication and does not pay: nothing in the rules ended that
            # game.
            reason = drawn
            score = ffa_score(board, a_seat)
            break

        legal = gen.gen_legal(board)
        engine = engines[board.turn]
        if engine is RANDOM_ENGINE:
            chosen = rng.choice(legal)
        else:
            started = time.perf_counter()
            try:
                token = engine.bestmove(start_fen4, moves,
                                        clocks.go() if clocks else go_string)
            except Exception as exc:                           # noqa: BLE001
                token, exc_text = None, "engine failure: %r" % (exc,)
            else:
                exc_text = None
            if clocks and exc_text is None and \
                    not clocks.spend(board.turn, time.perf_counter() - started):
                # A flag is a timeout, which chess.com turns into a dead king
                # walking (RULES.md 9.2) -- not implemented, so the game ends
                # here. Scored like any other fault: A's flag costs A the
                # game, a B seat's flag is not scored. Both are counted in the
                # summary, so a config that flags cannot hide.
                # Known lean: A's flags count and B's are dropped, so a
                # time-hungry A is charged for flags a time-hungry B is not.
                # Read the forfeit line beside the Elo.
                flag = "A" if board.turn == a_seat else "B"
                reason = "time forfeit %s" % SEAT_NAMES[board.turn]
                score = 0.0 if flag == "A" else None
                break
            match = [m for m in legal if move_str(m) == token]
            if not match:
                fault = exc_text or ("illegal move %s by %s"
                                     % (token, SEAT_NAMES[board.turn]))
                if board.turn == a_seat:
                    # A's own fault costs A the game. A B seat failing is NOT
                    # scored: crediting A because one of three opponents
                    # crashed manufactures Elo out of a bug.
                    score, reason = 0.0, fault
                else:
                    score, reason = None, fault
                break
            chosen = match[0]
        moves.append(move_str(chosen))
        played.append(chosen)
        keys.append(game.position_key(board))
        board.make(chosen)
    else:
        reason = "adjudicated at %d plies" % MAX_PLIES
        score = ffa_score(board, a_seat)

    order = game.placement(board)
    record = {"index": index, "opening": opening_seed, "rotation": rotation,
              "setup": setup,
              "mode": "ffa", "score": score, "reason": reason,
              "plies": len(moves), "a_seat": a_seat,
              # A flagged is scored as losing all three contests, so it is
              # placed last too, whatever the board's standing said.
              "a_place": 4 if flag == "A" else order.index(a_seat) + 1,
              "points": [int(p) for p in board.points],
              "alive": [bool(a) for a in board.alive],
              "moves": " ".join(moves)}
    if flag:
        record["flag"] = flag
    if want_pgn4:
        names = [cmd_a if s == a_seat else cmd_b for s in range(4)]
        record["pgn4"] = pgn4.write(
            Board.from_fen4(start_fen4, mode), played, {
                "Event": "Tetrarch match (FFA)",
                "Round": "%d.%d" % (opening_seed, rotation),
                "Red": names[0], "Blue": names[1],
                "Yellow": names[2], "Green": names[3],
                "Result": "*",
                "Termination": reason,
            })
    return record


def play_game(job):
    """Play one game. Returns a dict; never raises past a forfeit."""
    (index, opening_seed, rotation, setup, mode, plies, cmd_a, cmd_b,
     go_string, seed, want_pgn4, net_a, net_b, hash_mb, opts_a, opts_b) = job

    if BOOK is not None:
        setup, fen4 = BOOK[opening_seed % len(BOOK)]
        base = Board.from_fen4(fen4, mode)
    else:
        base = make_opening(setup, mode, plies, opening_seed)
    if base is None:
        return None
    board = rotate(base, rotation)
    start_fen4 = board.to_fen4().replace("\n", "")

    # Which ORIGINAL armies engine A gets -- not which seats.
    #
    # rotate(b, k) shifts every seat's colour by +k, so rotated-frame team t
    # holds the armies that were originally team `t ^ (k & 1)`. Setting
    # a_team = k & 1 therefore hands A the original team 0 in ALL FOUR
    # rotations and cancels nothing: it turns the board and the team
    # assignment together. That measured as +36 Elo in a null self-test.
    #
    # Pick the original team first, then work back to the rotated seat index.
    #
    # The opening's parity is in there because the four rotations cancel the
    # army and the tempo but NOT the board's orientation. Fixing which original
    # team A holds at each rotation aliases the two: A held original team 0 at
    # 0 and 90 degrees and team 1 at 180 and 270, so the expected rotation sum
    # was 2 + [g(0)-g(180)] + [g(90)-g(270)] rather than 2. That bracket is the
    # engine's own orientation asymmetry -- square indexing, hashing, ordering
    # and the net's features are all indexed by square, and the engine differs
    # at 0 against 180 in 100% of games and in the RESULT in 45-49% -- and it
    # is what the Teams null self-test was reading: -2.26 +/- 14.35 at seed 11
    # and -7.99 +/- 8.56 at seed 23, always against A, against the recorded
    # -2.64 +/- 6.24. Flipping the pairing on odd openings gives A each team at
    # each orientation equally often over any even opening count, which drives
    # the term to zero for free. No toggle: a biased harness is not a
    # configuration, so there is nothing to A/B against.
    original_team = ((rotation >> 1) & 1) ^ (opening_seed & 1)
    a_team = original_team ^ (rotation & 1)
    engines = {}
    try:
        engines[a_team] = get_engine("A", cmd_a, setup, mode, hash_mb,
                                     net_a, opts_a)
        engines[1 - a_team] = get_engine("B", cmd_b, setup, mode, hash_mb,
                                         net_b, opts_b)
    except Exception as exc:                                   # noqa: BLE001
        return {"index": index, "error": "engine start: %r" % (exc,)}

    rng = random.Random(seed)
    moves = []
    played = []
    keys = []                             # for the threefold rule
    result = None
    reason = ""
    clocks = Clocks.from_go(go_string)
    flag = None

    for ply in range(MAX_PLIES):
        ended = game.resolve(board, keys)
        if ended:
            # Checkmating one opponent wins for the whole team (§7), and so
            # does taking a king (§7.1).
            result = (0.5 if ended["over"] == "stalemate"
                      else 0.0 if (ended["seat"] & 1) == a_team else 1.0)
            # The first word is the reason histogram's key.
            reason = "%s %s" % (ended["over"].replace(" ", "-"),
                                SEAT_NAMES[ended["seat"]])
            break
        legal = gen.gen_legal(board)
        drawn = game.finish(board, keys)
        if drawn:
            result, reason = 0.5, drawn
            break

        engine = engines[board.turn & 1]
        if engine is RANDOM_ENGINE:
            chosen = rng.choice(legal)
        else:
            started = time.perf_counter()
            try:
                token = engine.bestmove(start_fen4, moves,
                                        clocks.go() if clocks else go_string)
            except Exception as exc:                           # noqa: BLE001
                result = 0.0 if (board.turn & 1) == a_team else 1.0
                reason = "engine failure: %r" % (exc,)
                break
            if clocks and \
                    not clocks.spend(board.turn, time.perf_counter() - started):
                # One seat's flag loses for its team, as on chess.com.
                flag = "A" if (board.turn & 1) == a_team else "B"
                result = 0.0 if flag == "A" else 1.0
                reason = "time forfeit %s" % SEAT_NAMES[board.turn]
                break
            match = [m for m in legal if move_str(m) == token]
            if not match:
                result = 0.0 if (board.turn & 1) == a_team else 1.0
                reason = "illegal move %s by %s" % (token, SEAT_NAMES[board.turn])
                break
            chosen = match[0]
        moves.append(move_str(chosen))
        played.append(chosen)
        keys.append(game.position_key(board))
        board.make(chosen)
    else:
        result, reason = 0.5, "adjudicated at %d plies" % MAX_PLIES

    record = {"index": index, "opening": opening_seed, "rotation": rotation,
              "setup": setup,
              "score": result, "reason": reason, "plies": len(moves),
              "a_team": a_team, "moves": " ".join(moves)}
    if flag:
        record["flag"] = flag
    if want_pgn4:
        record["pgn4"] = pgn4.write(rotate(base, rotation), played, {
            "Event": "Tetrarch match",
            "Round": "%d.%d" % (opening_seed, rotation),
            "Red": cmd_a if a_team == 0 else cmd_b,
            "Blue": cmd_b if a_team == 0 else cmd_a,
            "Yellow": cmd_a if a_team == 0 else cmd_b,
            "Green": cmd_b if a_team == 0 else cmd_a,
            "Result": {1.0: "1-0", 0.0: "0-1", 0.5: "1/2-1/2"}.get(result, "*"),
            "Termination": reason,
        })
    return record


# --- statistics -------------------------------------------------------------

def elo(score_rate):
    if score_rate <= 0.0:
        return -800.0
    if score_rate >= 1.0:
        return 800.0
    return -400.0 * math.log10(1.0 / score_rate - 1.0)


def summarise(by_opening, games, elapsed):
    """Report as the doctrine requires: Elo with its margin, games, and the
    distribution over the rotation. Never a bare Elo, never a pentanomial.

    Teams scores in half-points, so a four-game rotation sums to one of nine
    values. FFA scores in thirds -- A's share of three pairwise contests -- so
    it sums to one of thirteen. The two distributions are not comparable and
    the runs cannot be pooled; the mode is read off the log rather than passed
    in, so --summarise on an old file still reports it correctly.

    The printed "+/-" is Z95 = 1.96 standard errors, a 95% interval. Read a
    sigma count as `1.96 * Elo / margin`; `Elo / margin` is the same number
    1.96x too small, which is conservative for a confirm and wrong in the
    dangerous direction for a null.
    """
    ffa = any(g.get("mode") == "ffa" for g in games)
    step = 3 if ffa else 2
    decisive_keys = (("last-seat-standing", "claim") if ffa
                     else ("checkmate", "king-taken", "resign"))
    complete = [v for v in by_opening.values() if len(v) == ROTATIONS]
    partial = len(by_opening) - len(complete)
    total = sum(g["score"] for g in games if g.get("score") is not None)
    played = sum(1 for g in games if g.get("score") is not None)

    lines = []
    lines.append("games %d  score %.2f/%d  rate %.4f"
                 % (played, total, played, total / played if played else 0.0))

    if complete:
        sums = [sum(v) for v in complete]
        rate = sum(sums) / (ROTATIONS * len(sums))
        mean = sum(sums) / len(sums)
        var = sum((s - mean) ** 2 for s in sums) / max(1, len(sums) - 1)
        se_rate = math.sqrt(var / len(sums)) / ROTATIONS
        e = elo(rate)
        # One rotation has no spread to estimate a margin from.
        if 0.0 < rate < 1.0 and len(sums) > 1:
            margin = Z95 * se_rate * 400.0 / (math.log(10) * rate * (1 - rate))
        else:
            margin = float("inf")
        lines.append("Elo %+.2f +/- %.2f   (%d complete rotations)"
                     % (e, margin, len(complete)))
        buckets = [0] * (ROTATIONS * step + 1)
        for s in sums:
            buckets[int(round(s * step))] += 1
        lines.append("Dist: %s" % ", ".join(str(b) for b in buckets))
        lines.append("      (score sums 0, %s, %s ... 4 over the 4-game "
                     "rotation)" % (("1/3", "2/3") if ffa else ("0.5", "1")))
    if partial:
        lines.append("%d openings have an INCOMPLETE rotation and are excluded "
                     "from the Elo -- an incomplete rotation is seat bias, not "
                     "a result." % partial)

    # What the games looked like, not just how they scored. A short mean game
    # or a collapsed decisive rate says the instrument moved, and that is worth
    # seeing next to the Elo rather than only in the raw log.
    plies = [g["plies"] for g in games if g.get("plies")]
    if plies:
        reasons = {}
        for g in games:
            # An empty reason must not crash the summary: a leg that loses its
            # one reported line to a formatting slip has to be run again.
            words = (g.get("reason") or "unknown").split()
            key = words[0] if words else "unknown"
            reasons[key] = reasons.get(key, 0) + 1
        decisive = sum(v for k, v in reasons.items() if k in decisive_keys)
        lines.append("Games %.2f plies mean, %.2f median, %d..%d"
                     % (sum(plies) / len(plies), sorted(plies)[len(plies) // 2],
                        min(plies), max(plies)))
        lines.append("Ended %s"
                     % ", ".join("%s %d (%.2f%%)"
                                 % (k, v, 100.0 * v / len(games))
                                 for k, v in sorted(reasons.items(),
                                                    key=lambda kv: -kv[1])))
        lines.append("Decisive %.2f%%" % (100.0 * decisive / len(games)))
        flags = [g.get("flag") for g in games if g.get("flag")]
        if flags:
            # Per side, because the reason histogram above cannot say whose.
            # In FFA a B flag is unscored, so it is only visible here.
            lines.append("Time forfeits A %d, B %d"
                         % (flags.count("A"), flags.count("B")))

    if ffa:
        # The score is a placement share, so where A actually finished is the
        # thing it compresses. Points are what it is ranked on (§7); the means
        # beside it say by how much.
        places = [0] * 4
        a_pts, b_pts, counted = 0, 0, 0
        for g in games:
            # Scored games only, matching the Elo. A game voided because a B
            # seat crashed still carries a standing, and counting it here
            # while excluding it there would make the two disagree.
            if g.get("score") is None:
                continue
            if g.get("a_place"):
                places[g["a_place"] - 1] += 1
            pts = g.get("points")
            if pts and g.get("a_seat") is not None:
                a_pts += pts[g["a_seat"]]
                b_pts += sum(pts) - pts[g["a_seat"]]
                counted += 1
        if counted:
            lines.append("A placed %s  (1st/2nd/3rd/4th; 25%% each if level)"
                         % "/".join(str(p) for p in places))
            lines.append("Points A %.1f mean, B %.1f mean per seat"
                         % (a_pts / counted, b_pts / (3.0 * counted)))

    if elapsed > 0:
        hrs, rem = divmod(int(elapsed), 3600)
        mins, secs = divmod(rem, 60)
        lines.append("Time %.2fs (%dh%02dm%02ds)  %.2f games/min  %.2f games/s"
                     % (elapsed, hrs, mins, secs,
                        played * 60.0 / elapsed, played / elapsed))
    return "\n".join(lines)


# --- main -------------------------------------------------------------------

def _cap_to_process_limit(nproc, mode):
    """Lower `nproc` until the run fits inside RLIMIT_NPROC.

    A worker holds one Python process plus one engine per side, and each engine
    is `sh -c python3`, so two processes. Teams is 2 sides, FFA is 4 -- 5 and 9
    processes per worker. On a 96-core box that is 480 or 864, and a container
    with a modest pids limit refuses somewhere in the middle.

    That is not hypothetical: an entire 3-net Teams sweep came back with 4,999
    of 5,000 games reading `engine start: BlockingIOError(11, Resource
    temporarily unavailable)`, which is fork() giving up. The games were lost,
    the box time was paid for, and nothing said why until the log was read.

    Capped at half the soft limit: the rest of the machine needs to fork too,
    and a run that dies at game 4,000 is worth less than one that ran narrower.
    """
    try:
        import resource
        soft, _hard = resource.getrlimit(resource.RLIMIT_NPROC)
    except (ImportError, ValueError, OSError):
        return nproc
    if soft in (resource.RLIM_INFINITY, -1):
        return nproc
    per_worker = 1 + 2 * (4 if mode == "ffa" else 2)
    room = max(1, int(soft * 0.5) // per_worker)
    if nproc <= room:
        return nproc
    print("workers %d -> %d: RLIMIT_NPROC is %d and each worker needs %d "
          "processes. Raise it with `ulimit -u` for the full width."
          % (nproc, room, soft, per_worker), file=sys.stderr)
    return room


def jobs(count, args):
    """A generator, so Pool's thread-backed task handler feeds the workers
    lazily. A plain Queue deadlocks past 32767 items on macOS."""
    index = 0
    for i in range(count):
        for rotation in range(ROTATIONS):
            yield (index, args.seed * 7919 + i, rotation, args.setup,
                   MODE_FFA if args.mode == "ffa" else MODE_TEAMS,
                   args.opening_plies, args.engine_a,
                   args.engine_b, args.go_string, args.seed * 104729 + index,
                   bool(args.pgn4), args.net_a, args.net_b, args.hash,
                   args.opts_a, args.opts_b)
            index += 1


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="The progress bar is written to stderr unconditionally and is "
               "not gated on isatty(), so piping through tee keeps it. "
               "Use --quiet to silence it.")
    ap.add_argument("positions", type=int, nargs="?",
                    help="number of OPENING POSITIONS; games = positions x 4")
    ap.add_argument("--log", metavar="PATH",
                    help="per-game JSONL log; required, no default, so a smoke "
                         "test can never overwrite a real run")
    # Beside this file, not in the current directory. Relative, so that no log
    # carries an absolute path.
    here = "python3 %s" % shlex.quote(os.path.relpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "uci.py")))
    ap.add_argument("--engine-a", default=here)
    ap.add_argument("--engine-b", default=here,
                    help="engine command, or the literal word 'random'")
    ap.add_argument("--nodes", type=int)
    ap.add_argument("--summarise", metavar="LOG",
                    help="re-report a finished --log and exit; the summary is "
                         "printed, not stored, and an overnight run scrolls "
                         "away")
    ap.add_argument("--movetime", type=int, metavar="MS")
    ap.add_argument("--tc", metavar="BASE+INC",
                    help="a real clock per seat, in seconds, e.g. 10+0.1. "
                         "Each move is charged its wall time and a seat that "
                         "runs out loses on time. Timed like --movetime: "
                         "run it at nproc / 2 workers")
    ap.add_argument("--depth", type=int)
    ap.add_argument("--setup", default=DEFAULT_SETUP, choices=SETUPS)
    ap.add_argument("--mode", default="teams", choices=("teams", "ffa"),
                    help="teams pairs 2v2 and rotates the board; ffa puts "
                         "engine A on one seat against three of B and rotates "
                         "which seat that is. The two score differently and "
                         "cannot be pooled")
    ap.add_argument("--opening-plies", type=int, default=8)
    ap.add_argument("--book", metavar="PATH",
                    help="opening positions from book.py rather than random "
                         "plies. Both engines get the same position and the "
                         "same rotation, so this only removes openings that "
                         "were decided before either side moved.")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=1,
                    help="0 means every core")
    ap.add_argument("--opt-a", action="append", default=[], metavar="NAME=VALUE",
                    help="extra setoption for engine A; repeatable")
    ap.add_argument("--opt-b", action="append", default=[], metavar="NAME=VALUE",
                    help="extra setoption for engine B; repeatable")
    ap.add_argument("--net-a", metavar="PATH",
                    help="net for engine A; omitted means the hand eval")
    ap.add_argument("--net-b", metavar="PATH",
                    help="net for engine B; omitted means the hand eval")
    ap.add_argument("--hash", type=int, default=16, metavar="MB",
                    help="per-engine hash (default 16). Two subprocesses per "
                         "worker, so 111 workers at 16 MB is ~3.5 GB of table")
    ap.add_argument("--pgn4", metavar="PATH",
                    help="also write every game as PGN4, for the viewer")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if args.summarise:
        # Everything summarise() needs is in the log: it groups by opening and
        # sums the rotation, and both fields are written per game.
        games, by_opening, headers, repeats = [], {}, [], 0
        seen_games = set()
        with open(args.summarise) as fh:
            for line in fh:
                try:
                    g = json.loads(line)
                except ValueError:
                    continue        # a run killed mid-write leaves one short
                if g.get("header"):
                    headers.append(g)
                    continue
                # The same seed twice gives the same openings again. Counted, the
                # second copy made every rotation eight games long, and the
                # whole log was dropped as incomplete. A game without a score
                # does not count as played: the second run may have it.
                if "opening" in g and g.get("score") is not None:
                    if (g["opening"], g["rotation"]) in seen_games:
                        repeats += 1
                        continue
                    seen_games.add((g["opening"], g["rotation"]))
                games.append(g)
                if g.get("score") is not None:
                    by_opening.setdefault(g["opening"], []).append(g["score"])

        # Different instruments cannot be pooled, and concatenating two
        # tranches is the obvious thing to do with two log files. Without this
        # the tool answered a mixed file with one confident Elo -- and a
        # Teams+FFA mixture was reported entirely on the thirteen-bucket FFA
        # scale, because the mode was inferred from the absence of a marker.
        # The engines are the other half: two tranches with different nets,
        # options or hash are two experiments, and their pooled Elo measures
        # neither. A field an older header lacks cannot be compared. A net is
        # compared by its content where the header has it, else by its name:
        # the same net has another path on another machine. With a book,
        # --setup and --opening-plies have no effect.
        for h in headers:
            if h.get("book_sha256"):
                h.pop("setup", None)
                h.pop("opening_plies", None)
        whole = all(h.get(side + "_sha256") for h in headers
                    for side in ("net_a", "net_b")
                    if h.get(side) not in (None, "none"))
        for side in ("net_a", "net_b"):
            paths = {h[side] for h in headers if h.get(side)}
            if len(paths) > 1 and not whole:
                print("warning: %s names %s by different paths and not all "
                      "have a sha256, so only the file names are compared: %s"
                      % (args.summarise, side, ", ".join(sorted(paths))),
                      file=sys.stderr)
            for h in headers:
                if h.get(side):
                    h[side] = os.path.basename(h[side]) + (
                        " " + str(h[side + "_sha256"])[:12] if whole else "")
        for field, what in (("go", "instrument"), ("mode", "mode"),
                            ("book_sha256", "book"), ("setup", "setup"),
                            ("opening_plies", "opening plies"),
                            ("hash", "hash"),
                            ("engine_a", "engine A"), ("engine_b", "engine B"),
                            ("net_a", "net A"), ("net_b", "net B"),
                            ("opt_a", "options A"), ("opt_b", "options B")):
            seen = {", ".join(sorted(h[field])) if isinstance(h[field], list)
                    else h[field] for h in headers if field in h}
            if len(seen) > 1:
                raise SystemExit(
                    "%s pools two values of %s: %s.\nDifferent instruments "
                    "cannot be pooled -- summarise each tranche separately."
                    % (args.summarise, what,
                       ", ".join(repr(v) for v in sorted(seen, key=str))))
        for field, what in (("workers", "worker counts"),
                            ("tetrarch_git", "commits")):
            seen = {h[field] for h in headers if h.get(field)}
            if len(seen) > 1:
                print("warning: %s pools tranches with different %s: %s"
                      % (args.summarise, what,
                         ", ".join(str(v) for v in sorted(seen))),
                      file=sys.stderr)
        if repeats:
            print("warning: %d games repeat an opening and rotation that is "
                  "already in %s (the same seed twice?) and are left out"
                  % (repeats, args.summarise), file=sys.stderr)
        if not headers:
            print("warning: %s has no header line, so its instrument is "
                  "unknown and a mixed file cannot be detected. Written "
                  "before match.py recorded one." % args.summarise,
                  file=sys.stderr)
        elif headers[0].get("mode") == "ffa":
            games = [dict(g, mode="ffa") for g in games]
        print(summarise(by_opening, games, 0.0))
        if args.book:
            import book as book_mod
            print(per_setup(games, book_mod.load(args.book)))
        return 0
    # Required for a real run, checked here so --summarise needs neither.
    if args.positions is None or not args.log:
        ap.error("positions and --log are required")

    # The VALUE is validated, not just its presence, and the dispatch reads
    # the same list the check did. The old form tested `is not None` here and
    # truthiness below, so 0 passed validation and then fell through every
    # arm: `--nodes 0` died in "go depth %d" % None, and `--depth 0` reached
    # Limits(depth=0), which `limits.depth or limits.max_depth` reads as "no
    # limit" -- an overnight run silently searching to depth 48 per move.
    instruments = [(name, value) for name, value in
                   (("nodes", args.nodes), ("movetime", args.movetime),
                    ("depth", args.depth), ("tc", args.tc))
                   if value is not None]
    if len(instruments) != 1:
        ap.error("choose exactly one instrument: --nodes, --movetime, "
                 "--depth or --tc. Mixing them inside one campaign "
                 "invalidates it.")
    (instrument, value), = instruments
    if instrument == "tc":
        try:
            base_ms, inc_ms = parse_tc(value)
        except ValueError:
            ap.error("--tc %s: expected BASE+INC in seconds, e.g. 10+0.1, "
                     "with a base above 0" % value)
        args.go_string = "%s%d %d" % (CLOCK_PREFIX, base_ms, inc_ms)
    elif value < 1:
        ap.error("--%s %d: 0 is not 'unlimited'. Every instrument needs a "
                 "value of at least 1." % (instrument, value))
    if instrument != "tc":
        args.go_string = "go %s %d" % (instrument, value)

    for path in (args.log, args.pgn4):
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    def parse_opts(raw):
        out = []
        for item in raw:
            if "=" not in item:
                ap.error("--opt expects NAME=VALUE, got %r" % item)
            name, value = item.split("=", 1)
            if not name.strip() or not value.strip():
                ap.error("--opt expects NAME=VALUE, got %r" % item)
            out.append((name.strip(), value.strip()))
        return tuple(out)

    args.opts_a = parse_opts(args.opt_a)
    args.opts_b = parse_opts(args.opt_b)

    # Never overwrite a previous run, and never refuse to start over a name
    # collision either -- just take the next free one and say so.
    args.log = _free_path(args.log)
    if args.pgn4:
        args.pgn4 = _free_path(args.pgn4)

    nproc = (os.cpu_count() or 1) if args.workers == 0 else max(1, args.workers)
    nproc = _cap_to_process_limit(nproc, args.mode)
    total = args.positions * ROTATIONS
    global BOOK
    if args.book:
        import book as book_mod
        # A book screens openings for its own mode -- balance means something
        # different in each -- so using the wrong one silently measures the
        # wrong thing rather than failing.
        book_mode = book_mod.mode_of(args.book)
        if book_mode != args.mode:
            print("%s is a %s book; this is a %s run"
                  % (args.book, book_mode, args.mode), file=sys.stderr)
            return 1
        BOOK = book_mod.load(args.book)

    print("setup %s %s | %s | %d openings x %d = %d games | %d workers"
          % (("book:%s (%d)" % (os.path.basename(args.book), len(BOOK)))
             if BOOK else args.setup, args.mode,
             args.go_string, args.positions, ROTATIONS, total, nproc))
    def describe(cmd, net, opts):
        bits = ["net=%s" % (net or "none (hand eval)")]
        bits += ["%s=%s" % kv for kv in opts]
        return "%s  %s" % (cmd, "  ".join(bits))

    print("  A: %s" % describe(args.engine_a, args.net_a, args.opts_a))
    print("  B: %s" % describe(args.engine_b, args.net_b, args.opts_b))

    # Both engines have to start, and to accept the net and the options, before
    # anything is played or written.
    for label, cmd, net, opts in (("A", args.engine_a, args.net_a, args.opts_a),
                                  ("B", args.engine_b, args.net_b, args.opts_b)):
        if cmd == RANDOM_ENGINE:
            continue
        try:
            UciEngine(cmd, args.setup,
                      MODE_FFA if args.mode == "ffa" else MODE_TEAMS,
                      args.hash, net, opts).close()
        except (OSError, RuntimeError, ValueError) as exc:
            print("engine %s cannot play this match: %s" % (label, exc),
                  file=sys.stderr)
            return 1

    games = []
    by_opening = {}
    stamps = []
    started = time.time()
    log = open(args.log, "w")
    pgn_out = open(args.pgn4, "w") if args.pgn4 else None

    # First line of every log: what instrument this was. Until this existed a
    # log recorded no go-string, no nets and no mode, so --summarise could not
    # tell a fixed-nodes run from a fixed-time one -- and concatenating two
    # tranches of a campaign, the obvious thing to do with two files, produced
    # one confident Elo across two instruments. Doctrine's hardest line is that
    # instruments cannot be pooled; this is the only place it can be enforced.
    #
    # `workers` is the capped value, not what was asked for: density is part of
    # a timed instrument, so the number that matters is the one the run had.
    log.write(json.dumps({
        "header": 1,
        "mode": args.mode,
        "go": args.go_string,
        "setup": args.setup,
        "book": args.book,
        "book_sha256": _book_digest(args.book),
        "seed": args.seed,
        "positions": args.positions,
        "opening_plies": args.opening_plies,
        "engine_a": args.engine_a,
        "engine_b": args.engine_b,
        "net_a": args.net_a,
        "net_b": args.net_b,
        "net_a_sha256": _book_digest(args.net_a),
        "net_b_sha256": _book_digest(args.net_b),
        "opt_a": list(args.opt_a),
        "opt_b": list(args.opt_b),
        "hash": args.hash,
        "workers": nproc,
        "tetrarch_git": _git_head(),
        # Which C source this tree's library was built from. The commit above
        # does not say it: the tree can hold uncommitted changes. An engine
        # that runs from another tree has its own library, not named here.
        "tetrarch_src": _library_id(),
    }) + "\n")
    log.flush()

    # Named `record`, not `game`: this module imports tetrarch.game, and a
    # loop variable shadowing it is the kind of bug that only shows up in the
    # one branch that reaches for the module.
    def absorb(record):
        if record is None:
            return
        games.append(record)
        stamps.append(time.time())
        if pgn_out and record.get("pgn4"):
            pgn_out.write(record.pop("pgn4") + "\n")
            pgn_out.flush()
        log.write(json.dumps(record) + "\n")
        log.flush()
        if record.get("score") is not None:
            by_opening.setdefault(record["opening"], []).append(record["score"])

    def progress():
        if args.quiet:
            return
        done = len(games)
        secs = time.time() - started
        rate = _live_rate(stamps, done, secs)
        eta = (total - done) / max(rate, 1e-9)
        width = 24
        filled = int(width * done / max(total, 1))
        sys.stderr.write("\r[%s%s] %d/%d  %.1f g/s  up %s  eta %s  "
                         % ("#" * filled, "." * (width - filled), done, total,
                            rate, _clock(secs), _clock(eta)))
        sys.stderr.flush()

    play = play_game_ffa if args.mode == "ffa" else play_game
    try:
        if nproc == 1:
            for job in jobs(args.positions, args):
                absorb(play(job))
                progress()
        else:
            with multiprocessing.Pool(nproc, initializer=_worker_init,
                                      initargs=(BOOK,)) as pool:
                for record in pool.imap_unordered(play,
                                                  jobs(args.positions, args),
                                                  chunksize=1):
                    absorb(record)
                    progress()
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted -- summary of what completed:\n")
    finally:
        if not args.quiet:
            sys.stderr.write("\n")
        log.close()
        if pgn_out:
            pgn_out.close()
        for engine in _ENGINE_CACHE.values():
            if engine is not RANDOM_ENGINE:
                engine.close()

    print(summarise(by_opening, games, time.time() - started))
    errors = [g for g in games if g.get("error") or "illegal" in g.get("reason", "")
              or "failure" in g.get("reason", "")]
    if errors:
        print("%d games ended on an engine error or illegal move:" % len(errors))
        for g in errors[:5]:
            print("  %s" % (g.get("error") or g.get("reason")))
    print("log: %s" % args.log)
    if args.pgn4:
        print("pgn4: %s" % args.pgn4)
    # A run without a result is a failure to whatever comes after `&&`.
    return 0 if any(g.get("score") is not None for g in games) else 1


def _book_digest(path):
    """sha256 of the opening book, so two logs can be shown to share one.

    The book IS part of the instrument: the same engines over different
    openings are not the same measurement.
    """
    if not path:
        return None
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _git_head():
    """The commit under test, or None outside a checkout."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"],
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _library_id():
    """The source hash of the C library that engines of this tree load."""
    try:
        return core.library_id() or None
    except (core.CoreUnavailable, OSError):
        return None         # both engines can be somebody else's


def _free_path(path):
    """`run.jsonl` -> `run.jsonl` if free, else `run-2.jsonl`, `run-3.jsonl`...

    A campaign log is the only record of a run, so overwriting one silently is
    unacceptable; so is refusing to start because a name was reused.
    """
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists("%s-%d%s" % (stem, n, ext)):
        n += 1
    chosen = "%s-%d%s" % (stem, n, ext)
    print("%s exists; writing %s" % (path, chosen))
    return chosen


def _ignore_sigint():
    """Workers ignore Ctrl-C so the parent can print its summary instead of
    every child dumping a traceback."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


if __name__ == "__main__":
    sys.exit(main())
