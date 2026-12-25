#!/usr/bin/env python3
"""selftest.py -- the ladder. Runs before every commit, including pure-Python ones.

    python3 selftest.py                  # the pre-commit run, a few seconds
    python3 selftest.py --crosscheck N   # N random positions through both movegens
    python3 selftest.py --perft-deep     # perft 5 for all five setups (minutes)

Section references (§n) are to docs/RULES.md.

Two things this file is deliberately built around:

* **Perft only tests the generator perft calls.** Every check below that matters
  is run through *both* movegens, and the cross-check compares their output
  move-for-move. When the search grows its own generator in Phase 3 it gets its
  own differential gate here too -- otherwise perft, the bench signature and the
  node pins are all blind to it breaking.
* **Node pins are machine-specific.** Perft is exact integer arithmetic and is
  not, so these numbers are pinned unconditionally. The float-sensitive pins
  arrive with the search; those get a named machine in docs/PERFT.md.
"""

import argparse
import atexit
import contextlib
import io
import json
import os
import random
import sys
import tempfile
import threading
import time

from tetrarch.board import (
    Board, start_board, CAPTURE_POINTS, ELIM_POINTS, make_move, rotate, SETUPS, SETUP_SWAPS, MODE_FFA, MODE_TEAMS,
    MODE_NAMES,
    VALID, COMPACT, SQUARES, NPLAYABLE, NSQ, KNIGHT_DELTAS, QUEEN_DIRS,
    PAWN_PUSH, PAWN_TAKES, PROMO_COORD, pawn_coord, CASTLE_GEO, ROOK_HOME,
    RED, BLUE, YELLOW, GREEN, DEAD_UNKNOWN, SEAT_NAMES,
    PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING, PQUEEN,
    make_piece, PC_COLOR, PC_TYPE, sq_of, sq_from_name, name_of, file_of,
    rank_of, move_str, mv_flag, mv_to, mv_from, mv_promo,
    F_EP, F_DOUBLE, F_CASTLE_SHORT, F_CASTLE_LONG,
)
from tetrarch import movegen as fast
from tetrarch import movegen_slow as slow
from tetrarch import core
from tetrarch import eval_hand
from tetrarch.board import SQUARES as SQUARES_ALL
from tetrarch import search
from tetrarch import game
from tetrarch import pgn4

# Not core.available(): a library that is missing and one that is stale need
# different answers, and the reason says which it is.
try:
    core.load()
    HAVE_C, CORE_ERROR = True, ""
except (core.CoreUnavailable, OSError) as _exc:
    HAVE_C, CORE_ERROR = False, str(_exc)

# A directory of this run's own, not the shared temp dir. Every scratch file
# below has a fixed name, and two selftests running at once (two checkouts on
# one machine) used to write, read and delete each other's copies: one run
# died with FileNotFoundError on tetrarch_bundle_test.txt that the other had
# just removed. Pool workers inherit the path through fork, so they write into
# it too; only the process that made it removes it, so a worker exiting cannot
# pull it out from under the rest of the run.
SCRATCH = tempfile.mkdtemp(prefix="tetrarch-selftest-")
_SCRATCH_OWNER = os.getpid()


def _remove_scratch():
    if os.getpid() == _SCRATCH_OWNER:
        import shutil
        shutil.rmtree(SCRATCH, ignore_errors=True)


atexit.register(_remove_scratch)

FAILURES = []
CHECKS = [0]
SECTION = [0, 0.0]


def check(name, ok, detail=""):
    CHECKS[0] += 1
    if not ok:
        FAILURES.append(name)
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", name,
                          ("  (%s)" % detail) if detail else ""))
    return ok


def check_all(name, results, detail=""):
    """One line for a group of sub-assertions.

    `results` is a list of (label, ok). A wall of near-identical PASS lines
    hides a failure rather than revealing it, so a loop reports once and names
    only what broke.
    """
    bad = [label for label, ok in results if not ok]
    CHECKS[0] += max(len(results) - 1, 0)
    extra = "%d checks" % len(results)
    if detail:
        extra += ", " + detail
    if bad:
        extra += "; failed: " + ", ".join(bad[:4])
        if len(bad) > 4:
            extra += " and %d more" % (len(bad) - 4)
    return check(name, not bad, extra)


def section(title):
    now = time.time()
    if SECTION[0] and now - SECTION[1] >= 0.05:
        print("        %.2fs" % (now - SECTION[1]))
    SECTION[0] += 1
    SECTION[1] = now
    print("\n--- %d. %s ---" % (SECTION[0], title))


def end_sections():
    if SECTION[0] and time.time() - SECTION[1] >= 0.05:
        print("        %.2fs" % (time.time() - SECTION[1]))
    SECTION[0] = 0


def pool_map(fn, items, workers):
    """Map over a process pool, or inline when there is nothing to gain."""
    if workers <= 1 or len(items) < 2:
        return [fn(item) for item in items]
    import multiprocessing
    # chunksize=1: the cost per item varies by orders of magnitude (an unpruned
    # minimax over a sparse position can be 100x another), so any chunking
    # hands one worker the whole tail and the pool finishes no sooner than it.
    with multiprocessing.Pool(min(workers, len(items))) as pool:
        return pool.map(fn, items, chunksize=1)


# --- position construction helpers ------------------------------------------

def position(pieces, turn=RED, mode=MODE_TEAMS, alive=(1, 1, 1, 1),
             ep=None, ck=(0, 0, 0, 0), cq=(0, 0, 0, 0)):
    """Build a board from ``{"e4": (RED, PAWN), ...}``.

    Hand-written FEN4 for test positions is its own bug source; this builds
    them from squares and then round-trips through FEN4 as part of the test.
    """
    b = Board(mode)
    for square, (color, ptype) in pieces.items():
        sq = sq_from_name(square)
        assert VALID[sq], "test position uses unplayable square %s" % square
        b.sq[sq] = make_piece(color, ptype)
    b.turn = turn
    b.alive = [bool(a) for a in alive]
    b.ck = [bool(c) for c in ck]
    b.cq = [bool(c) for c in cq]
    if ep:
        for color, (target, victim) in ep.items():
            b.ep[color] = (sq_from_name(target), sq_from_name(victim))
    b.find_kings()
    b.recompute_key()
    return b


def both_legal(b):
    """Legal moves from both generators, asserting they agree. Returns the set."""
    a = sorted(fast.gen_legal(b))
    c = sorted(slow.gen_legal(b))
    if a != c:
        only_fast = [move_str(m) for m in a if m not in c]
        only_slow = [move_str(m) for m in c if m not in a]
        raise AssertionError("generators disagree: fast-only=%s slow-only=%s\n%s"
                             % (only_fast, only_slow, b.to_fen4()))
    return a


def moves_to(b, square):
    """Move strings landing on `square`, from the agreed generator output."""
    target = sq_from_name(square)
    return sorted(move_str(m) for m in both_legal(b) if mv_to(m) == target)


# --- 1. geometry ------------------------------------------------------------

def test_geometry():
    section("geometry (§1)")
    check("160 playable squares", sum(VALID) == NPLAYABLE, str(sum(VALID)))
    compact = [COMPACT[sq] for sq in SQUARES]
    check("COMPACT is a bijection onto 0..159",
          sorted(compact) == list(range(NPLAYABLE)))
    check("COMPACT marks unplayable squares",
          all(COMPACT[sq] == 255 for sq in range(NSQ) if not VALID[sq]))

    corners = ["a1", "c3", "a14", "c12", "n1", "l3", "n14", "l12"]
    check("corners are unplayable",
          all(not VALID[sq_from_name(s)] for s in corners))
    check("corner-adjacent squares are playable",
          all(VALID[sq_from_name(s)] for s in ("d1", "a4", "d14", "n11")))

    # The padding property the whole mailbox scheme rests on: no delta from a
    # real square may wrap onto the far side of another rank.
    wrapped = []
    for sq in SQUARES:
        f, r = file_of(sq), rank_of(sq)
        for d in KNIGHT_DELTAS + QUEEN_DIRS:
            t = (sq + d) & 255
            if not VALID[t]:
                continue
            df, dr = file_of(t) - f, rank_of(t) - r
            if (df, dr) != (file_of((sq + d) % 256) - f, rank_of(sq + d) - r):
                wrapped.append((name_of(sq), d))
            if abs(df) > 2 or abs(dr) > 2:
                wrapped.append((name_of(sq), d))
    check("no delta wraps between ranks", not wrapped, str(wrapped[:4]))


# --- 2. starting positions --------------------------------------------------

#: The §3.3 table, transcribed from the live lobby.
EXPECTED_KINGS = {
    "classic": ("h1", "a8", "g14", "n7"),
    "modern": ("h1", "a7", "g14", "n8"),
    "by": ("h1", "a7", "h14", "n7"),
    "byg": ("h1", "a7", "h14", "n8"),
    "rg": ("g1", "a8", "g14", "n8"),
}
EXPECTED_QUEENS = {
    "classic": ("g1", "a7", "h14", "n8"),
    "modern": ("g1", "a8", "h14", "n7"),
    "by": ("g1", "a8", "g14", "n8"),
    "byg": ("g1", "a8", "g14", "n7"),
    "rg": ("h1", "a7", "h14", "n7"),
}


def test_setups():
    section("starting positions (§3)")
    check("five setups", set(SETUPS) == set(EXPECTED_KINGS), str(SETUPS))
    kings, queens, counts, opens = [], [], [], []
    for setup in SETUPS:
        b = start_board(setup)
        kings.append((setup, tuple(name_of(k) for k in b.kings)
                      == EXPECTED_KINGS[setup]))
        found = []
        for c in range(4):
            hit = [name_of(sq) for sq in SQUARES
                   if b.sq[sq] == make_piece(c, QUEEN)]
            found.append(hit[0] if len(hit) == 1 else str(hit))
        queens.append((setup, tuple(found) == EXPECTED_QUEENS[setup]))
        counts.append((setup, sum(1 for sq in SQUARES if b.sq[sq]) == 64))
        opens.append((setup, len(both_legal(b)) == 20))
    check_all("king squares match the live lobby", kings)
    check_all("queen squares match the live lobby", queens)
    check_all("64 pieces on 160 squares", counts)
    check_all("every setup opens with 20 moves", opens)

    # modern is the only 90-degree rotationally symmetric one (§3.3).
    mod = start_board("modern")
    rot_ok = True
    for sq in SQUARES:
        p = mod.sq[sq]
        if not p:
            continue
        f, r = file_of(sq), rank_of(sq)
        q = mod.sq[sq_of(r, 13 - f)]
        if not q or PC_TYPE[q] != PC_TYPE[p] or \
                PC_COLOR[q] != (PC_COLOR[p] + 1) % 4:
            rot_ok = False
            break
    check("modern is 90-degree rotationally symmetric", rot_ok)
    classic = start_board("classic")
    check("classic is not 90-degree symmetric",
          any(classic.sq[sq_of(rank_of(sq), 13 - file_of(sq))] !=
              make_piece((PC_COLOR[classic.sq[sq]] + 1) % 4,
                         PC_TYPE[classic.sq[sq]])
              for sq in SQUARES if classic.sq[sq]))


# --- 3. FEN4 (§11) ----------------------------------------------------------

CLASSIC_FEN4 = (
    "R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-\n"
    "3,yR,yN,yB,yK,yQ,yB,yN,yR,3/\n"
    "3,yP,yP,yP,yP,yP,yP,yP,yP,3/\n"
    "14/\n"
    "bR,bP,10,gP,gR/\n"
    "bN,bP,10,gP,gN/\n"
    "bB,bP,10,gP,gB/\n"
    "bK,bP,10,gP,gQ/\n"
    "bQ,bP,10,gP,gK/\n"
    "bB,bP,10,gP,gB/\n"
    "bN,bP,10,gP,gN/\n"
    "bR,bP,10,gP,gR/\n"
    "14/\n"
    "3,rP,rP,rP,rP,rP,rP,rP,rP,3/\n"
    "3,rR,rN,rB,rQ,rK,rB,rN,rR,3"
)

#: Athena and 4pchess spell the removed corners as lowercase 'x' (§11.3).
ATHENA_MODERN_FEN4 = (
    "R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-"
    "x,x,x,yR,yN,yB,yK,yQ,yB,yN,yR,x,x,x/"
    "x,x,x,yP,yP,yP,yP,yP,yP,yP,yP,x,x,x/"
    "x,x,x,8,x,x,x/"
    "bR,bP,10,gP,gR/bN,bP,10,gP,gN/bB,bP,10,gP,gB/bQ,bP,10,gP,gK/"
    "bK,bP,10,gP,gQ/bB,bP,10,gP,gB/bN,bP,10,gP,gN/bR,bP,10,gP,gR/"
    "x,x,x,8,x,x,x/"
    "x,x,x,rP,rP,rP,rP,rP,rP,rP,rP,x,x,x/"
    "x,x,x,rR,rN,rB,rQ,rK,rB,rN,rR,x,x,x"
)


def test_fen4():
    section("FEN4 (§11)")
    b = start_board("classic")
    check("classic writes fen4's canonical default", b.to_fen4() == CLASSIC_FEN4)

    trips = []
    for setup in SETUPS:
        for mode in (MODE_FFA, MODE_TEAMS):
            src = start_board(setup, mode)
            rt = Board.from_fen4(src.to_fen4(), mode)
            label = "%s/%s" % (setup, MODE_NAMES[mode])
            trips.append((label, rt == src and rt.key == src.key
                          and rt.to_fen4() == src.to_fen4()))
    check_all("FEN4 round trips for every setup and mode", trips)

    # Athena's lowercase-x dialect reads in and normalises out (§11.3 quirk 2).
    ath = Board.from_fen4(ATHENA_MODERN_FEN4)
    check("reads Athena's lowercase-x corners", ath == start_board("modern"))
    check("writes canonical empty runs, not x", "x" not in ath.to_fen4())

    # Dead pieces, both spellings (§9.1).
    dead = Board.from_fen4(
        "B-1,0,0,0-0,0,0,0-0,0,0,0-7,0,0,0-3-"
        "3,yR,yN,yB,yK,yQ,yB,yN,yR,3/14/14/14/14/14/"
        "bK,4,drP,dP,7/14/14/14/14/3,rK,10/14/14")
    check("dead seat parsed", dead.alive == [False, True, True, True])
    check("dead piece with origin keeps its seat",
          dead.sq[sq_from_name("f8")] == make_piece(RED, PAWN))
    check("dead piece without origin gets the unknown seat",
          PC_COLOR[dead.sq[sq_from_name("g8")]] == DEAD_UNKNOWN)
    check("points survive", dead.points == [7, 0, 0, 0])
    check("halfmove survives", dead.halfmove == 3)
    out = dead.to_fen4()
    check("dead pieces round trip", Board.from_fen4(out) == dead)
    check("dead-with-origin re-emits as drP", ",drP," in out, out.split("\n")[7])
    check("dead-without-origin re-emits as dP", ",dP," in out, out.split("\n")[7])

    # en-passant and pawnsBaseRank in the extra block (§11.4)
    fen = ("R-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-"
           "{'enPassant':('i3:i4','c6:d6','f12:f11','l9:k9'),'pawnsBaseRank':8}-"
           "3,8,3/3,8,3/14/14/14/14/14/14/14/14/14/14/3,8,3/3,8,3")
    e = Board.from_fen4(fen)
    check("enPassant parses per seat",
          [(name_of(t), name_of(v)) for t, v in e.ep] ==
          [("i3", "i4"), ("c6", "d6"), ("f12", "f11"), ("l9", "k9")])
    check("pawnsBaseRank parses", e.pawn_base_rank == 8)
    check("extra block round trips", Board.from_fen4(e.to_fen4()) == e)
    check("extra block is omitted when default",
          "{" not in start_board("classic").to_fen4())

    for bad, why in [
        ("R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-14/14/14", "too few ranks"),
        ("R-0,0,0,0-1,1,1,1-0,0,0,0-0-" + "14/" * 13 + "14", "too few fields"),
        ("R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-{'nope':1}-" + "14/" * 13 + "14",
         "unknown tag"),
        ("R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-" + "13/" * 13 + "14",
         "short rank"),
        ("R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-rK,13/" + "14/" * 12 + "14",
         "piece on a corner"),
    ]:
        try:
            Board.from_fen4(bad)
            check("rejects %s" % why, False)
        except ValueError:
            check("rejects %s" % why, True)


# --- 4. make / unmake and Zobrist -------------------------------------------

def test_make_unmake():
    section("make/unmake and Zobrist (§10.2)")
    rng = random.Random(11)
    bad_restore = bad_key = 0
    for setup in SETUPS:
        for mode in (MODE_FFA, MODE_TEAMS):
            b = start_board(setup, mode)
            for _ in range(120):
                moves = fast.gen_legal(b)
                if not moves:
                    break
                for m in moves:
                    before = b.copy()
                    key_before = b.key
                    undo = b.make(m)
                    if b.key != b.copy().recompute_key():
                        bad_key += 1
                    b.unmake(m, undo)
                    if b != before or b.key != key_before:
                        bad_restore += 1
                b.make(rng.choice(moves))
    check("unmake restores the position exactly", bad_restore == 0,
          "%d failures" % bad_restore)
    check("incremental Zobrist matches a full recompute", bad_key == 0,
          "%d failures" % bad_key)

    # The alive mask is part of the key (§10.2): two positions identical but
    # for a dead seat must not collide.
    live = position({"h1": (RED, KING), "a8": (BLUE, KING),
                     "g14": (YELLOW, KING), "n7": (GREEN, KING)})
    gone = position({"h1": (RED, KING), "a8": (BLUE, KING),
                     "g14": (YELLOW, KING), "n7": (GREEN, KING)},
                    alive=(1, 1, 1, 0))
    check("alive mask changes the Zobrist key", live.key != gone.key)


# --- 5. the hard rules ------------------------------------------------------

def test_pawn_directions():
    section("pawn direction and promotion (§4.1, §4.2)")
    base = {"h1": (RED, KING), "a8": (BLUE, KING),
            "g14": (YELLOW, KING), "n7": (GREEN, KING)}
    expect = {RED: ("f3", "f4"), BLUE: ("c6", "d6"),
              YELLOW: ("f12", "f11"), GREEN: ("l9", "k9")}
    starts = {RED: "f2", BLUE: "b6", YELLOW: "f13", GREEN: "m9"}
    for color, home in starts.items():
        b = position(dict(base, **{home: (color, PAWN)}), turn=color)
        got = sorted(move_str(m) for m in both_legal(b)
                     if mv_from(m) == sq_from_name(home))
        one, two = expect[color]
        check("%s pawn pushes one and two" % "RBYG"[color],
              got == sorted([home + one, home + two]), str(got))
        doubles = [m for m in both_legal(b) if mv_flag(m) == F_DOUBLE]
        check("%s double push is flagged" % "RBYG"[color], len(doubles) == 1)

    # Promotion happens on the seat's own 8th/11th rank, never at a board edge.
    for mode, coord_name in ((MODE_FFA, "8th"), (MODE_TEAMS, "11th")):
        for color, square, dest in ((RED, "f7", "f8"), (BLUE, "g6", "h6"),
                                    (YELLOW, "f8", "f7"), (GREEN, "h9", "g9")):
            if mode == MODE_TEAMS:
                square, dest = {
                    RED: ("f10", "f11"), BLUE: ("j6", "k6"),
                    YELLOW: ("f5", "f4"), GREEN: ("e9", "d9")}[color]
            b = position(dict(base, **{square: (color, PAWN)}),
                         turn=color, mode=mode)
            promos = [m for m in both_legal(b) if mv_promo(m)]
            want = 1 if mode == MODE_FFA else 4
            check("%s promotes on its %s rank (%s)" % ("RBYG"[color], coord_name,
                                                       MODE_NAMES[mode]),
                  len(promos) == want and all(name_of(mv_to(m)) == dest
                                              for m in promos),
                  "%d promo moves to %s" % (len(promos),
                                            {name_of(mv_to(m)) for m in promos}))
            if mode == MODE_FFA:
                check("FFA promotes to a 1-point queen only (§8.1)",
                      all(mv_promo(m) == PQUEEN for m in promos))
            else:
                check("Teams allows underpromotion",
                      {mv_promo(m) for m in promos} ==
                      {QUEEN, ROOK, BISHOP, KNIGHT})

    # A pawn on rank 8 that is NOT the promoting seat just moves normally.
    b = position(dict(base, **{"f8": (RED, PAWN)}), turn=RED, mode=MODE_TEAMS)
    check("rank 8 is not a promotion rank in Teams",
          not any(mv_promo(m) for m in both_legal(b)))


def test_en_passant():
    section("en passant (§5)")
    base = {"h1": (RED, KING), "a8": (BLUE, KING),
            "g14": (YELLOW, KING), "n7": (GREEN, KING)}

    # Lifetime: Blue double-pushes b6-d6, then Yellow and Green move, and Red
    # can still capture on c6 three plies later (§5.1).
    b = position(dict(base, **{"b6": (BLUE, PAWN), "d5": (RED, PAWN)}),
                 turn=BLUE)
    b.make(next(m for m in both_legal(b) if move_str(m) == "b6d6"))
    check("double push records the skipped square",
          b.ep[BLUE] == (sq_from_name("c6"), sq_from_name("d6")),
          str(b.ep[BLUE]))
    for ply, seat in enumerate(("Y", "G")):
        check("offer alive after %d intervening ply" % (ply + 1),
              b.ep[BLUE] is not None)
        b.make(both_legal(b)[0])
    check("Red to move three plies later", b.turn == RED)
    eps = [m for m in both_legal(b) if mv_flag(m) == F_EP]
    check("Red can still capture en passant on c6",
          [move_str(m) for m in eps] == ["d5c6"], str([move_str(m) for m in eps]))
    undo = b.make(eps[0])
    check("the captured pawn is removed from d6, not c6",
          b.sq[sq_from_name("d6")] == 0
          and b.sq[sq_from_name("c6")] == make_piece(RED, PAWN))
    b.unmake(eps[0], undo)

    # The offer dies when its owner moves again (§5.1).
    b2 = position(dict(base, **{"b6": (BLUE, PAWN), "d5": (RED, PAWN),
                                "a4": (BLUE, PAWN)}), turn=BLUE)
    b2.make(next(m for m in fast.gen_legal(b2) if move_str(m) == "b6d6"))
    for _ in range(3):
        b2.make(fast.gen_legal(b2)[0])          # Y, G, R all move
    check("Blue to move again", b2.turn == BLUE)
    b2.make(fast.gen_legal(b2)[0])
    check("Blue's own move clears its offer", b2.ep[BLUE] is None)

    # Head-on en passant is unreachable, so it must never be generated (§5.3).
    for mode in (MODE_FFA, MODE_TEAMS):
        head_on = position(dict(base, **{"f13": (YELLOW, PAWN),
                                         "e11": (RED, PAWN),
                                         "g11": (RED, PAWN)}),
                           turn=YELLOW, mode=mode)
        head_on.make(next(m for m in fast.gen_legal(head_on)
                          if move_str(m) == "f13f11"))
        check("no head-on en passant (%s)" % MODE_NAMES[mode],
              not any(mv_flag(m) == F_EP for m in both_legal(head_on)))

    # Both flanking pawns may capture -- Athena removes the wrong pawn for one
    # of them and 4pchess omits it entirely (§5.4).
    two_flank = position(dict(base, **{"b6": (BLUE, PAWN), "b5": (RED, PAWN),
                                       "d5": (RED, PAWN)}), turn=BLUE)
    two_flank.make(next(m for m in fast.gen_legal(two_flank)
                        if move_str(m) == "b6d6"))
    for _ in range(2):
        two_flank.make(fast.gen_legal(two_flank)[0])
    eps = sorted(move_str(m) for m in both_legal(two_flank) if mv_flag(m) == F_EP)
    check("both flanking pawns can capture en passant",
          eps == ["b5c6", "d5c6"], str(eps))

    # The skipped square may be occupied by a third player, and then one move
    # captures two pieces (§5.5). FFA, because in Teams the Yellow rook below
    # is Red's partner and the square would not be capturable at all.
    both = position(dict(base, **{"b6": (BLUE, PAWN), "d5": (RED, PAWN),
                                  "c9": (YELLOW, ROOK)}), turn=BLUE,
                    mode=MODE_FFA)
    both.make(next(m for m in fast.gen_legal(both) if move_str(m) == "b6d6"))
    both.make(next(m for m in fast.gen_legal(both) if move_str(m) == "c9c6"))
    both.make(fast.gen_legal(both)[0])          # Green
    landing = moves_to(both, "c6")
    check("one move onto an occupied skipped square", landing == ["d5c6"],
          str(landing))
    m = next(m for m in both_legal(both) if move_str(m) == "d5c6")
    check("and it is the en-passant move", mv_flag(m) == F_EP)
    both.make(m)
    check("both the rook and the pawn are captured",
          both.sq[sq_from_name("d6")] == 0
          and both.sq[sq_from_name("c6")] == make_piece(RED, PAWN))

    # An en-passant capture can also promote: Blue's skipped square c8 sits on
    # Red's FFA promotion rank (§4.2, §5.2).
    promo = position(dict(base, **{"b7": (RED, PAWN), "d8": (BLUE, PAWN)}),
                     turn=RED, mode=MODE_FFA,
                     ep={BLUE: ("c8", "d8")})
    ep_moves = [m for m in both_legal(promo) if mv_flag(m) == F_EP]
    check("en passant can promote at the same time",
          len(ep_moves) == 1 and mv_promo(ep_moves[0]) == PQUEEN,
          str([(move_str(m), mv_promo(m)) for m in ep_moves]))


def _ep_phantom_board(victim_colour):
    """Blue offers en passant on c6 with the pawn on d6; Red, an enemy of
    Blue, is the one trying to take it."""
    target, victim = sq_from_name("c6"), sq_from_name("d6")
    b = Board()
    b.mode = MODE_TEAMS
    for c in range(4):
        b.alive[c] = True
    for name, (col, typ) in {"h1": (RED, KING), "a8": (BLUE, KING),
                             "g14": (YELLOW, KING), "n7": (GREEN, KING)}.items():
        sq = sq_from_name(name)
        b.sq[sq] = make_piece(col, typ)
        b.kings[col] = sq
    b.sq[victim] = make_piece(victim_colour, PAWN)
    b.ep[BLUE] = (target, victim)
    b.sq[(target - PAWN_TAKES[RED][1]) & 255] = make_piece(RED, PAWN)
    b.turn = RED
    b.recompute_key()
    return b


EP_DEAD_OWNER = (
    "R-0,1,0,0-0,0,0,1-0,0,0,1-32,14,12,6-5-{'enPassant':('','c4:d4','','')}-"
    "4,yR,yB,yK,1,yB,5/3,yP,2,yP,3,yR,3/4,yP,4,yP,yP,3/"
    "dbR,1,dbP,yN,2,yN,yP,1,yP,2,gP,gR/dbN,1,dbK,dbP,1,yP,5,gP,2/"
    "5,dbP,5,gP,1,gB/3,dbP,3,gQ,3,gP,1,gK/1,dbP,dbP,9,gP,1/dbB,10,gP,2/"
    "1,dbP,3,rQ,3,rN,gP,3/dbR,2,dbP,1,rP,1,rP,2,rP,1,gP,gR/"
    "3,rP,5,rP,4/3,rR,rP,1,rP,7/4,rN,rB,1,rK,2,gB,3")


def test_ep_phantom_victim():
    section("en passant: the victim must be the offer's own pawn (5)")
    # An offer dies only when its owner moves again or when it is taken, so a
    # normal capture of the double-pushed pawn leaves the offer standing with
    # somebody else's pawn on that square. Validating only "an enemy pawn is
    # there" then offers an en passant onto a pawn that never double pushed and
    # that the capturing pawn does not attack -- a plainly illegal move, and
    # one all three generators produced.
    def eps(board):
        out = {}
        for name, gen in (("fast", fast), ("slow", slow)):
            out[name] = sorted(move_str(m) for m in gen.gen_pseudo(board)
                               if mv_flag(m) == F_EP)
        if HAVE_C:
            out["C"] = sorted(move_str(m) for m in core.gen_pseudo(board)
                              if mv_flag(m) == F_EP)
        return out

    genuine = eps(_ep_phantom_board(BLUE))
    check_all("a real offer is still accepted",
              [(k, v == ["d5c6"]) for k, v in genuine.items()])
    for impostor, label in ((GREEN, "an enemy pawn that never pushed"),
                            (YELLOW, "a teammate's pawn on the square")):
        got = eps(_ep_phantom_board(impostor))
        check_all("refused: %s" % label,
                  [(k, v == []) for k, v in got.items()])

    # A seat that is out never moves again, so its offer has to end where it
    # would have moved. Blue double-pushed to d4 and is out; Red is to move and
    # may still take, and once Red has moved the turn passes over Blue.
    dead = Board.from_fen4(EP_DEAD_OWNER, MODE_FFA)
    check("the dead-owner position still records Blue's offer",
          not dead.alive[BLUE] and dead.ep[BLUE] is not None)
    check_all("the offer of a seat that is out stands until its turn",
              [(k, v == ["d3c4"]) for k, v in eps(dead).items()])
    move = next(m for m in fast.gen_legal(dead) if move_str(m) != "d3c4")
    after = dead.copy()
    undo = after.make(move)
    left = after.copy()
    left.recompute_key()
    check("and ends when the turn passes over that seat",
          after.turn == YELLOW and after.ep[BLUE] is None
          and after.key == left.key)
    if HAVE_C:
        cb = core.CBoard(dead)
        cb.make(move)
        check("in C as well, with the same key",
              cb.b.ep_target[BLUE] == -1 and cb.b.key == after.key)
        cb.unmake(move)
        check("and unmake brings it back", cb.b.key == dead.key
              and cb.b.ep_target[BLUE] == dead.ep[BLUE][0])
    after.unmake(move, undo)
    check("Python unmake brings it back", after == dead)

    # Mated between two turns, the owner leaves its offer open.
    b = _mate_board({"m4": (RED, ROOK), "e6": (RED, ROOK), "n5": (BLUE, ROOK)},
                    {GREEN: ("l10", "k10")}, {"k10": (GREEN, PAWN)})
    b.eliminate(GREEN)
    check("a seat taken out of turn keeps its offer",
          b.turn == RED and b.ep[GREEN] is not None)
    b.eliminate(RED)
    check("one taken out on its turn does not hand it on",
          b.turn == BLUE and b.ep[RED] is None and b.ep[GREEN] is not None)


def test_multi_check():
    section("check from several players at once (§7)")
    b = position({"h4": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING), "h10": (BLUE, ROOK),
                  "d4": (YELLOW, ROOK), "k7": (GREEN, BISHOP)},
                 turn=RED, mode=MODE_FFA)
    attackers = sum(1 for c in (BLUE, YELLOW, GREEN)
                    if any(slow.attacks_square(b, file_of(sq), rank_of(sq),
                                               file_of(b.kings[RED]),
                                               rank_of(b.kings[RED]))
                           for sq in SQUARES
                           if b.sq[sq] and PC_COLOR[b.sq[sq]] == c))
    check("king is attacked by three different seats", attackers == 3,
          str(attackers))
    check("both generators see the check",
          fast.in_check(b, RED) and slow.in_check(b, RED))
    legal = both_legal(b)
    check("every legal reply escapes check", legal and all(
        _leaves_safe(b, m, RED) for m in legal), "%d moves" % len(legal))

    # In Teams the same three attackers include a partner, who cannot check.
    t = position({"h4": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING), "d4": (YELLOW, ROOK)},
                 turn=RED, mode=MODE_TEAMS)
    check("a partner's rook does not give check",
          not fast.in_check(t, RED) and not slow.in_check(t, RED))
    check("and in FFA the same rook does", fast.in_check(
        position({"h4": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING), "d4": (YELLOW, ROOK)},
                 turn=RED, mode=MODE_FFA), RED))


def _leaves_safe(b, m, color):
    undo = b.make(m)
    ok = not fast.in_check(b, color)
    b.unmake(m, undo)
    return ok


def test_dead_seats():
    section("dead seats (§9)")
    b = position({"h1": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING), "f4": (BLUE, ROOK), "f8": (RED, ROOK)},
                 turn=RED, mode=MODE_FFA, alive=(1, 0, 1, 1))
    check("a dead seat's rook is capturable",
          "f8f4" in [move_str(m) for m in both_legal(b)])
    check("a dead seat's rook gives no check",
          not fast.in_check(b, RED) and not slow.in_check(b, RED))
    check("capturing it is legal for both generators",
          len(both_legal(b)) > 0)

    # It still blocks: Yellow's rook cannot see through it to Red's king.
    blocked = position({"f1": (RED, KING), "a8": (BLUE, KING),
                        "g14": (YELLOW, KING), "n7": (GREEN, KING),
                        "f4": (BLUE, ROOK), "f8": (YELLOW, ROOK)},
                       turn=RED, mode=MODE_FFA, alive=(1, 0, 1, 1))
    check("a dead piece still blocks a slider",
          not fast.in_check(blocked, RED) and not slow.in_check(blocked, RED))
    blocked.sq[sq_from_name("f4")] = 0
    blocked.recompute_key()
    check("and removing it exposes the check",
          fast.in_check(blocked, RED) and slow.in_check(blocked, RED))

    # Turn order skips the dead (§9).
    b.turn = RED
    check("turn order skips a dead seat", b.next_turn() == YELLOW)


def test_castling():
    section("castling (§6)")
    geometry = []
    for setup in SETUPS:
        b = start_board(setup)
        for color in range(4):
            geo = CASTLE_GEO[(color, b.kings[color])]
            for side, name in ((0, "short"), (1, "long")):
                rook_from, king_to, rook_to, between, safe = geo[side]
                geometry.append(
                    ("%s %s %s" % (setup, "RBYG"[color], name),
                     len(between) == (2 if side == 0 else 3)
                     and b.sq[rook_from] == make_piece(color, ROOK)
                     and abs(king_to - b.kings[color]) in (2, 32)))
    check_all("castling geometry is derived correctly", geometry)

    # A full castle, both sides, for every seat in every setup.
    plays = []
    for setup in SETUPS:
        for color in range(4):
            for side, flag in (("short", F_CASTLE_SHORT), ("long", F_CASTLE_LONG)):
                b = start_board(setup)
                geo = CASTLE_GEO[(color, b.kings[color])]
                rook_from, king_to, rook_to, between, _safe = \
                    geo[0 if side == "short" else 1]
                for sq in between:
                    b.sq[sq] = 0
                b.turn = color
                b.find_kings()
                b.recompute_key()
                got = [m for m in both_legal(b) if mv_flag(m) == flag]
                label = "%s %s %s" % (setup, "RBYG"[color], side)
                if len(got) != 1:
                    plays.append((label, False))
                    continue
                king_from = b.kings[color]
                b.make(got[0])
                plays.append((label,
                              b.sq[king_to] == make_piece(color, KING)
                              and b.sq[rook_to] == make_piece(color, ROOK)
                              and b.sq[king_from] == 0
                              and b.sq[rook_from] == 0))

    check_all("every seat can castle both ways in every setup", plays)

    # Rights are lost when the rook moves, and the right lost is the right one.
    b = start_board("classic")
    b.sq[sq_from_name("j1")] = 0
    b.recompute_key()
    b.make(next(m for m in fast.gen_legal(b) if move_str(m) == "k1j1"))
    check("moving the short rook clears only the short right",
          b.ck[RED] is False and b.cq[RED] is True)

    # Cannot castle out of, through or into check (§6.1).
    for blocker, why in (("j5", "into"), ("i5", "through"), ("h5", "out of")):
        b = start_board("classic")
        for sq in ("i1", "j1"):
            b.sq[sq_from_name(sq)] = 0
        # Clear the pawn in front of the attacker, or the rook never sees rank 1.
        b.sq[sq_from_name(blocker[0] + "2")] = 0
        b.sq[sq_from_name(blocker)] = make_piece(BLUE, ROOK)
        b.find_kings()
        b.recompute_key()
        castles = [m for m in both_legal(b) if mv_flag(m) == F_CASTLE_SHORT]
        check("cannot castle %s check" % why, not castles,
              str([move_str(m) for m in castles]))
    # ...but the same rook one file further away leaves castling legal.
    b = start_board("classic")
    for sq in ("i1", "j1"):
        b.sq[sq_from_name(sq)] = 0
    b.sq[sq_from_name("k2")] = 0
    b.sq[sq_from_name("k5")] = make_piece(BLUE, ROOK)
    b.find_kings()
    b.recompute_key()
    check("a rook on an unrelated file does not stop castling",
          any(mv_flag(m) == F_CASTLE_SHORT for m in both_legal(b)))


# --- 6. perft ---------------------------------------------------------------

#: Exact integer node counts. Not machine-dependent, so pinned unconditionally.
#: `modern` is cross-checked against Athena's tests/data/perft.txt (§12).
#: Setups differ from depth 2 onward: king/queen placement changes what the
#: queen sees past the cut corners, and can create pins that do not exist in
#: another setup. `classic` and `rg` share Blue's placement yet differ by 4 at
#: depth 2, because rg's Red queen on h1 pins Blue's b7 pawn against its king
#: on a8 once g2 clears -- two lost replies after each of Red's two g2 moves.
#: See docs/PERFT.md.
PERFT_PINS = {
    "classic": [1, 20, 399, 7960, 158402, 3730168],
    "modern": [1, 20, 395, 7800, 152050, 3452310],
    "by": [1, 20, 395, 7880, 155226, 3593432],
    "byg": [1, 20, 395, 7880, 155210, 3525566],
    "rg": [1, 20, 395, 7880, 155226, 3587766],
}
ATHENA_MODERN = [1, 20, 395, 7800, 152050, 3452310, 77430383, 1735784286]


def _perft_job(job):
    setup, mode, depth, which = job
    b = start_board(setup, mode)
    return (job, (slow if which == "slow" else fast).perft(b, depth))


def test_perft(depth=4, workers=1):
    section("perft to depth %d (§12)" % depth)
    jobs = []
    for setup in SETUPS:
        pins = PERFT_PINS[setup]
        # Depth 3 is enqueued whatever --perft says: the FFA-vs-Teams and
        # slow-vs-fast checks below both read the depth-3 fast Teams count, so
        # leaving it out of the job list turned `--perft 1` and `--perft 2`
        # into a KeyError instead of a shorter run.
        depths = sorted({3} | set(range(1, min(depth, len(pins) - 1) + 1)))
        for d in depths:
            jobs.append((setup, MODE_TEAMS, d, "fast"))
        jobs.append((setup, MODE_FFA, 3, "fast"))
        jobs.append((setup, MODE_TEAMS, 3, "slow"))
    got = dict(pool_map(_perft_job, jobs, workers))

    check_all("pinned perft node counts",
              [("%s d%d" % (setup, d),
                got[(setup, MODE_TEAMS, d, "fast")] == PERFT_PINS[setup][d])
               for setup in SETUPS
               for d in range(1, min(depth, len(PERFT_PINS[setup]) - 1) + 1)])
    check("modern matches Athena to the pinned depth",
          PERFT_PINS["modern"][:depth + 1] == ATHENA_MODERN[:depth + 1])

    # FFA and Teams give identical counts this shallow: promotion needs a pawn
    # to travel six of its own moves (21+ plies), and no cross-team capture is
    # reachable either, so the two modes' rule differences cannot bite (§12).
    check_all("FFA and Teams agree at depth 3",
              [(setup, got[(setup, MODE_FFA, 3, "fast")]
                       == got[(setup, MODE_TEAMS, 3, "fast")])
               for setup in SETUPS])

    # Both generators must agree on the tree, not just the leaf count.
    check_all("both generators agree on the perft(3) tree",
              [(setup, got[(setup, MODE_TEAMS, 3, "slow")]
                       == got[(setup, MODE_TEAMS, 3, "fast")])
               for setup in SETUPS])


def test_c_core(deep=False):
    section("C core agreement (Phase 2 gate)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    import ctypes
    lib = core.load()
    check("TtParams layout agrees",
          lib.tt_params_size() == ctypes.sizeof(core.TtParams))
    check("TtBoard layout agrees",
          lib.tt_board_size() == ctypes.sizeof(core.TtBoard))

    # Node-for-node: identical counts at every depth, every setup, both modes.
    grid = []
    for setup in SETUPS:
        pins = PERFT_PINS[setup]
        for mode in (MODE_TEAMS, MODE_FFA):
            for d in range(1, len(pins)):
                grid.append(("%s/%s d%d" % (setup, MODE_NAMES[mode], d),
                             core.perft(start_board(setup, mode), d) == pins[d]))
    check_all("C matches the Python reference node-for-node", grid)

    check("C matches Athena at depth 5 on modern",
          core.perft(start_board("modern"), 5) == ATHENA_MODERN[5])
    if deep:
        for d in (6, 7):
            got = core.perft(start_board("modern"), d)
            check("C matches Athena at depth %d on modern" % d,
                  got == ATHENA_MODERN[d],
                  "%d != %d" % (got, ATHENA_MODERN[d]))

    # Perft cannot see a bad incremental key or a bad unmake -- it counts the
    # right number of nodes either way. This walks the tree checking both.
    check_all("C incremental key and unmake integrity",
              [("%s/%s" % (setup, MODE_NAMES[mode]),
                core.key_check(start_board(setup, mode), 3) == 0)
               for setup in SETUPS for mode in (MODE_TEAMS, MODE_FFA)])

    # The Zobrist tables really crossed the boundary intact.
    rng = random.Random(7)
    key_bad = attack_bad = move_bad = 0
    for _ in range(150):
        b = random_position(rng)
        if core.recompute_key(b) != b.recompute_key():
            key_bad += 1
        if sorted(core.gen_legal(b)) != sorted(fast.gen_legal(b)):
            move_bad += 1
        for sq in random.Random(_).sample(list(SQUARES), 12):
            if core.is_attacked(b, sq, b.turn) != fast.is_attacked(b, sq, b.turn):
                attack_bad += 1
    check("C and Python Zobrist keys agree bit-for-bit", key_bad == 0,
          "%d differ" % key_bad)
    check("C and Python agree on is_attacked", attack_bad == 0,
          "%d differ" % attack_bad)
    check("C and Python agree on legal moves", move_bad == 0,
          "%d positions differ" % move_bad)

    # A grey piece (DEAD_UNKNOWN, colour 4) indexed the per-seat occupancy
    # bitboard one row past its end: the rebuild set a bit there and a capture
    # cleared one. On this build that row is the `initialised` flag, so grey
    # pieces on d1 and e1 -- squares 3 and 4 -- OR'd bits 3 and 4 into it
    # (tt_ready() read 2097177 here, earlier random positions adding bit 21).
    # Exactly 1 is asserted, not truthy: the OR leaves it truthy, which is why
    # nothing noticed. The capture is driven through make/unmake with the bitboard
    # live, which is the path the search takes.
    b = position({"h1": (RED, KING), "a7": (BLUE, KING), "g14": (YELLOW, KING),
                  "n8": (GREEN, KING), "d4": (RED, ROOK),
                  "d1": (DEAD_UNKNOWN, PAWN), "e1": (DEAD_UNKNOWN, KNIGHT)},
                  mode=MODE_FFA)
    cb = core.CBoard(b)
    ready = [lib.tt_ready()]
    take = [m for m in cb.legal() if mv_to(m) == sq_from_name("d1")]
    ready.append(lib.tt_ready())
    for m in take:
        cb.make(m)
        cb.legal()
        cb.unmake(m)
    ready.append(lib.tt_ready())
    check("a grey piece does not write past the occupancy bitboard",
          len(take) == 1 and ready == [1, 1, 1],
          "tt_ready() read %s, %d captures of d1" % (ready, len(take)))


def test_rotation():
    section("board rotation (match.py seat rotation)")
    ident, invariant, shape = [], [], []
    for setup in SETUPS:
        b = start_board(setup)
        ident.append((setup, rotate(b, 4) == b))
        counts = [fast.perft(rotate(b, k), 3) for k in range(4)]
        invariant.append((setup, len(set(counts)) == 1))
        for k in range(1, 4):
            r = rotate(b, k)
            shape.append(("%s r%d" % (setup, k),
                          sum(1 for sq in SQUARES if r.sq[sq]) == 64
                          and r.turn == (b.turn + k) & 3))
    check_all("four quarter turns is the identity", ident)
    check_all("perft is invariant under rotation", invariant)
    check_all("rotation preserves piece count and shifts the turn", shape)
    # modern is the 90-degree symmetric setup, so rotating it changes nothing.
    check("modern is its own quarter turn",
          rotate(start_board("modern"), 1).sq == start_board("modern").sq)
    check("classic is not", rotate(start_board("classic"), 1).sq
          != start_board("classic").sq)


def test_eval():
    section("throwaway eval (deleted at Phase 4)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    # Both toggle states: the shipped default AND the one being measured. A
    # comparison that only covers the state nobody is running is no gate.
    rows = []
    for on in (False, True):
        eval_hand.USE_MOBILITY = on
        core.set_mobility(on)
        rng = random.Random(19)
        bad = 0
        for _ in range(250):
            b = random_position(rng)
            if eval_hand.evaluate(b) != core.evaluate(b):
                bad += 1
        rows.append(("mobility %s" % ("on" if on else "off"), bad == 0))
    eval_hand.USE_MOBILITY = False
    core.set_mobility(False)
    check_all("Python and C eval agree bit for bit", rows)
    check("mobility defaults off, in both", not core.mobility_enabled()
          and not eval_hand.USE_MOBILITY)

    # The term has to be bounded, or the lazy-eval margin built on it is a
    # guess and the cutoff guarantee goes with it.
    rng = random.Random(23)
    worst = 0
    for _ in range(120):
        b = random_position(rng)
        for sq in SQUARES_ALL:
            piece = b.sq[sq]
            if piece:
                worst = max(worst, eval_hand.piece_mobility(b, sq, piece))
    check("no piece ever exceeds the mobility cap",
          worst <= eval_hand.MOBILITY_CAP,
          "worst seen %d, cap %d" % (worst, eval_hand.MOBILITY_CAP))
    check("eval is integer only",
          isinstance(eval_hand.evaluate(start_board("classic")), int))

    # Symmetric position, symmetric score.
    check("the start position evaluates to 0 for every setup",
          all(eval_hand.evaluate(start_board(s)) == 0 for s in SETUPS))

    # A queen and a promoted queen on the SAME square attack identically, so
    # the king-danger term cancels exactly and the difference is pure material.
    # (Comparing against an empty square would not: adding a queen anywhere
    # also changes how many squares near the enemy kings are attacked.)
    kings = {"h1": (RED, KING), "a8": (BLUE, KING),
             "g14": (YELLOW, KING), "n7": (GREEN, KING)}
    real = position(dict(kings, **{"h7": (RED, QUEEN)}))
    promoted = position(dict(kings, **{"h7": (RED, PQUEEN)}))
    check("a promoted queen is worth 1 point, not 9 (§8.1)",
          eval_hand.evaluate(real) - eval_hand.evaluate(promoted)
          == eval_hand.PIECE_VALUE[QUEEN] - eval_hand.PIECE_VALUE[PQUEEN],
          "%d vs %d" % (eval_hand.evaluate(real), eval_hand.evaluate(promoted)))
    check("bishop and rook are both worth 5 (§8.1)",
          eval_hand.PIECE_VALUE[BISHOP] == eval_hand.PIECE_VALUE[ROOK] == 500)

    # In TEAMS the score is from the side to move's team and the team flips
    # every ply, so advancing the turn by one seat must negate it exactly.
    # That property is what lets the search be plain negamax, so it is pinned.
    #
    # It does NOT hold in FFA, and must not: there a seat is its own team, so
    # the score reads "me against the other three" and the next seat's score is
    # a different quantity, not the negative of this one. That is precisely why
    # FFA cannot use negamax and needs a paranoid search. The check below used
    # to run on both modes and passed only because the evaluation asked for
    # seat parity in FFA too, which was wrong and invisible.
    rng = random.Random(23)
    asym = ffa_seen = ffa_asym = 0
    teams_seen = 0
    for _ in range(200):
        b = random_position(rng)
        flipped = b.copy()
        flipped.turn = (b.turn + 1) & 3
        flipped.recompute_key()
        negates = eval_hand.evaluate(b) == -eval_hand.evaluate(flipped)
        if b.mode == MODE_TEAMS:
            teams_seen += 1
            if not negates:
                asym += 1
        else:
            ffa_seen += 1
            if not negates:
                ffa_asym += 1
    check("FFA scores each seat against the other three, so it does not negate",
          ffa_asym > 0, "%d of %d FFA positions" % (ffa_asym, ffa_seen))
    check("the sample covered both modes", teams_seen > 0 and ffa_seen > 0)
    check("eval negates when the turn advances one seat, in Teams", asym == 0,
          "%d positions" % asym)


#: Search node counts at fixed depth with a 16 MB table, cleared before each.
#: The eval and the search are integer-only, so unlike a float eval these do
#: not drift across microarchitectures -- but they DO move whenever ordering,
#: pruning or the table changes, which is the point of pinning them.
#: Re-pinned whenever a feature is confirmed into the default (docs/AB.md).
#: Killers, LMR, LMP, then quiescence evasions. A confirmed feature changes
#: the tree, so the pins move
#: with it -- the point is to re-measure, never to relax them.
#: Re-pinned when SEEPrune became the default. Depths 1-3 are unmoved, since
#: quiescence barely runs that shallow; from depth 4 the tree is three to four
#: times smaller, which is the feature working and is worth 16.32 Elo at fixed
#: nodes (docs/AB.md). A change here is either a deliberate default flip or a
#: bug, and never a wash.
#: Re-pinned when RFP became the default: classic d4 971 -> 927, rg d4
#: 1088 -> 1044. RFP needs depth > 1 below a node to act, so d1-d3 and the
#: d5 trees (where the table absorbs it) do not move.
#: Re-pinned when NullMove became the default: every d4 and d5 moves (a pass
#: needs depth >= 3), d1-d3 do not.
#: Re-pinned when History and HistoryMalus became the default: d5 moves in every
#: setup, d4 in three and d3 in rg.
SEARCH_PINS = {
    "classic": [40, 84, 311, 346, 3324],
    "modern": [40, 86, 322, 496, 1826],
    "by": [40, 86, 322, 520, 2720],
    "byg": [40, 86, 322, 545, 1876],
    "rg": [40, 80, 324, 402, 3499],
}


#: Positions compared against the unpruned oracle. The cost per position spans
#: two orders of magnitude -- an unpruned quiescence over an open board with
#: queens is enormous -- so this is deliberately modest; the check is a
#: theorem, and 90 comparisons establish it as well as 400 would.
#: Raised from 30 when SEEPrune showed the gate could be blind. A toggle
#: wrongly left out of INEXACT_TOGGLES disagrees with the oracle on about 2% of
#: comparisons (measured: 7 of 360), so 77 comparisons caught it four times in
#: five and 30 positions was a coin-flip away from silence. This costs a few
#: seconds and buys a gate that actually fires.
MINIMAX_POSITIONS = 90

#: Sparse FFA positions compared against the paranoid oracle. Cheaper than the
#: Teams comparison -- the FFA search has no quiescence by default, so neither
#: does the oracle -- and the boards are thinner, so this can afford to be larger.
FFA_POSITIONS = 120


#: Every toggle that makes the search return something other than the exact
#: minimax value. The oracle compares against unpruned minimax, so all of them
#: have to be off for the comparison to mean anything -- and the list has to be
#: declared in one place, because the failure mode when a new one is added is
#: silent. SEEPrune was default-on for a day before anyone checked, and the
#: comparison it invalidated kept passing: 7 of 360 positions disagree with the
#: oracle when it is on, and selftest sampled around them by skipping depth 3
#: on the busier positions.
INEXACT_TOGGLES = (
    ("lmr", core.set_lmr, core.lmr_enabled),
    ("lmp", core.set_lmp, core.lmp_enabled),
    ("see prune", core.set_see_prune, core.see_prune_enabled),
    # Default off, so switching them off here is a no-op today. Listed so the
    # oracle stays meaningful the day either is promoted.
    ("null move", core.set_null_move, core.null_move_enabled),
    ("rfp", core.set_rfp, core.rfp_enabled),
)

#: The same list for the paranoid oracle. FFAKillers is not on it: it only
#: reorders, and test_search_toggles checks it against the oracle.
FFA_INEXACT_TOGGLES = (
    ("ffa lmr", core.set_ffa_lmr, core.ffa_lmr_enabled),
    ("ffa lmp", core.set_ffa_lmp, core.ffa_lmp_enabled),
)


@contextlib.contextmanager
def ffa_exact():
    """FFA_INEXACT_TOGGLES off for the block, then back as they were. Any
    check of the FFA search against reference_paranoid needs it now that
    FFALMP and FFALMR are default on."""
    restore = [(setter, getter()) for _n, setter, getter in FFA_INEXACT_TOGGLES]
    for _n, setter, _g in FFA_INEXACT_TOGGLES:
        setter(False)
    try:
        yield
    finally:
        for setter, value in restore:
            setter(value)


def _minimax_job(index):
    """One seeded sparse position, compared at depths 1-3. Seeded by index so
    a worker can rebuild it without shipping a Board across the pipe."""
    restore = [(setter, getter()) for _n, setter, getter in INEXACT_TOGGLES]
    for _n, setter, _g in INEXACT_TOGGLES:
        setter(False)
    # Half the sample with history ordering and its malus. They only order, so
    # the value must not move.
    core.set_history(index % 2 == 1)
    core.set_history_malus(index % 2 == 1)
    rng = random.Random(3000 + index)
    b = _sparse_teams(rng)
    legal = fast.gen_legal(b)
    # The oracle is unpruned, including its quiescence, so cost spans two
    # orders of magnitude with the branching factor. Depth 3 only on the
    # quieter positions keeps the tail from dominating the whole run.
    depths = () if not legal else (1, 2, 3) if len(legal) <= 24 else (1, 2)
    tested = bad = 0
    for depth in depths:
        core.clear_hash()
        if core.search(b, depth).score != search.reference_score(b.copy(), depth):
            bad += 1
        tested += 1
    core.set_history(True)
    core.set_history_malus(True)
    for setter, was in restore:
        setter(was)
    return (tested, bad)


def test_search(workers=1):
    section("search (Phase 3 gate)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return

    # Killers are CONFIRMED into the default (+50.42 +/- 6.41, docs/AB.md).
    # The pins below are measured with them on; a toggle that silently flipped
    # would make every later A/B a comparison against something nobody
    # measured, so the default itself is pinned.
    check("killers default on (confirmed)", core.killers_enabled())
    check("history default on (confirmed)", core.history_enabled())
    check("history malus default on (confirmed)", core.history_malus_enabled())
    check("pvs default off (dormant)", not core.pvs_enabled())
    check("lmr default on (confirmed)", core.lmr_enabled())
    check("lazy eval default on (confirmed)", core.lazy_eval_enabled())
    check("lmp default on (confirmed)", core.lmp_enabled())
    check("qsearch evasions default on (confirmed)",
          core.qs_evasions_enabled())
    check("repetition detection default on", core.rep_detect_enabled())
    check("SEE ordering default off (dormant)", not core.see_order_enabled())
    check("SEE pruning default on (confirmed)", core.see_prune_enabled())

    # A dormant toggle that does nothing when switched on is worse than no
    # toggle: the A/B would measure two identical engines and report a null.
    moved = []
    for name, setter, default in (("SEEOrder", core.set_see_order, False),
                                  ("SEEPrune", core.set_see_prune, True)):
        setter(default)
        core.clear_hash()
        before = core.search(start_board("classic"), 6).nodes
        setter(not default)
        core.clear_hash()
        after = core.search(start_board("classic"), 6).nodes
        setter(default)
        moved.append((name, before != after))
    check_all("each SEE toggle changes the search when enabled", moved)

    # The legality fast path decides most moves are legal without making them,
    # from the pins computed once per node. It is one-sided by construction --
    # it answers "certainly legal" or "do not know" -- so the only way it can
    # be wrong is by calling a move legal that the full attack scan rejects.
    # perft gates gen_legal exactly, but the search has its own three copies of
    # the filter, so the two answers are compared directly on every move of
    # every position rather than sampled.
    rng = random.Random(5150)
    bad = seen = in_check = 0
    for _ in range(120):
        b = start_board(rng.choice(SETUPS))
        for _ in range(rng.randrange(0, 45)):
            moves = list(fast.gen_legal(b))
            if not moves:
                break
            b.make(rng.choice(moves))
            bad += core.legality_disagreements(b)
            seen += 1
            if fast.in_check(b, b.turn):
                in_check += 1
    check("legality fast path never contradicts the scan", bad == 0,
          "%d positions, %d of them in check" % (seen, in_check))
    check("and the sample reached positions in check", in_check > 0)

    # Random play does not reach the one case the fast path has to decline.
    # 89,819 sampled positions produced 834 with an en passant available and
    # not one where taking it exposed the king, so the exclusion of F_EP was
    # unfalsifiable by sampling and is pinned by construction instead.
    #
    # King, our capturing pawn, the victim pawn and an enemy rook share the
    # d-file. En passant empties BOTH pawn squares, and the pin scan cannot
    # see it: the scan stops at our own pawn on d6 and never learns that d7
    # is about to empty as well.
    ep_case = ("R-0,0,1,1-0,0,0,0-0,0,0,0-0,0,0,0-0-"
               "{'enPassant':('','c7:d7','','')}-"
               "3,dyR,dyN,dyB,dyK,dyQ,dyB,dyN,dyR,3/"
               "3,dyP,dyP,dyP,dyP,dyP,dyP,dyP,dyP,3/14/"
               "bR,bP,1,bR,8,dgP,dgR/bN,bP,10,dgP,dgN/bB,bP,10,dgP,dgB/"
               "bK,bP,10,dgP,dgQ/bQ,bP,1,bP,8,dgP,dgK/bB,bP,1,rP,8,dgP,dgB/"
               "bN,bP,10,dgP,dgN/bR,bP,1,rK,8,dgP,dgR/14/"
               "3,rP,rP,rP,rP,rP,rP,rP,rP,3/3,rR,rN,rB,rQ,rK,rB,rN,rR,3")
    epb = Board.from_fen4(ep_case, MODE_TEAMS)
    ep_moves = [move_str(m) for m in fast.gen_pseudo(epb)
                if mv_flag(m) == F_EP]
    check("the en passant case still offers the capture", ep_moves == ["d6c7"],
          str(ep_moves))
    check("and taking it is illegal, by discovered check",
          "d6c7" not in [move_str(m) for m in fast.gen_legal(epb)])
    check("the fast path declines it rather than allowing it",
          core.legality_disagreements(epb) == 0)

    # The in-check half of the fast path calls a move certainly ILLEGAL when
    # it neither moves the king nor lands on the checker or the line between.
    # En passant is the one move that removes a piece from a square other than
    # its destination, so it can capture a checking pawn without landing on
    # it. Found by sampling once in 11,316 positions -- too rare to trust the
    # random walk above to keep finding it, so pinned here. Blue's d11 pawn
    # has just double-pushed and checks Yellow's king on e12; Yellow's d12
    # pawn answers it by taking en passant on c11.
    ep_evasion = ("Y-0,0,0,0-0,0,0,0-0,0,0,0-3,12,1,15-0-"
                  "{'enPassant':('','c11:d11','','')}-"
                  "3,yR,yN,yB,3,yN,yR,3/9,yP,4/3,yP,yK,yP,8/"
                  "bR,2,bP,yP,5,yP,1,gP,gR/bN,1,bP,1,yB,5,gK,2,gN/"
                  "bB,bP,bK,2,bB,4,gP,3/3,bP,10/1,bN,bQ,gQ,8,gP,1/"
                  "1,bP,8,gP,2,gB/9,rN,rP,1,gP,gN/bR,bP,1,bP,gB,7,gP,gR/"
                  "6,rP,7/5,rP,1,rP,rP,rP,4/3,rR,rN,1,rK,1,rB,1,rR,3")
    evb = Board.from_fen4(ep_evasion, MODE_FFA)
    check("the en passant evasion position is in check",
          fast.in_check(evb, evb.turn))
    check("and taking en passant answers it",
          "d12c11" in [move_str(m) for m in fast.gen_legal(evb)]
          and "d12c11" in [move_str(m) for m in core.gen_legal(evb)])
    check("the fast path does not call it illegal",
          core.legality_disagreements(evb) == 0)

    core.set_hash(16)
    pins = []
    for setup in SETUPS:
        for i, expect in enumerate(SEARCH_PINS[setup]):
            core.clear_hash()
            pins.append(("%s d%d" % (setup, i + 1),
                         core.search(start_board(setup), i + 1).nodes == expect))
    check_all("pinned search node counts", pins)

    # The correctness theorem for the whole search: alpha-beta with a
    # transposition table must return exactly the plain minimax value. Pinned
    # node counts cannot see a wrong score -- a wrong score still has a count.
    # The oracle is plain minimax, so the inexact reductions have to be off for
    # the comparison to mean anything.
    results = pool_map(_minimax_job, list(range(MINIMAX_POSITIONS)), workers)
    tested = sum(n for n, _ in results)
    bad = sum(b for _, b in results)
    check("alpha-beta equals unpruned minimax", bad == 0,
          "%d comparisons, %d mismatches" % (tested, bad))

    # Mate is found and scored from the mating team's point of view.
    mate = position({"a5": (RED, KING), "n9": (YELLOW, KING),
                     "b7": (BLUE, KING), "m7": (GREEN, KING),
                     "d7": (RED, QUEEN), "d8": (RED, ROOK)}, turn=RED)
    core.clear_hash()
    r = core.search(mate, 3)
    check("a forced mate scores as a mate", r.score > 29000 - 100
          or r.score < -(29000 - 100), "score %d" % r.score)

    # The toggle must still reach the search, so it can be turned off for a
    # future A/B. A toggle wired to nothing passes every other check here.
    # Depth 6, not 5: with NullMove default on, the depth-5 start tree is a
    # few thousand nodes and killers happen to grow it (3,227 vs 2,736),
    # while at depth 6 they cut it to 13% and over the bench to 26%. One
    # shallow tree is noise; the deeper one measures the ordering. With history
    # off, because history orders the same quiets and hides most of it (12,985
    # nodes with killers, 12,096 without).
    core.set_history(False)
    core.clear_hash()
    on = core.search(start_board("classic"), 6).nodes
    core.set_killers(False)
    core.clear_hash()
    off = core.search(start_board("classic"), 6).nodes
    core.set_killers(True)
    check("the killers toggle still reaches the search", on != off,
          "%d on, %d off" % (on, off))
    check("killers shrink the tree", on < off,
          "%.1f%% of the unordered tree" % (100.0 * on / off))

    # History must also reach the search, and the malus must do nothing without
    # it. History is still off here.
    core.set_history_malus(False)
    core.clear_hash()
    base = core.search(start_board("classic"), 7).nodes
    core.set_history(True)
    core.clear_hash()
    with_hist = core.search(start_board("classic"), 7).nodes
    core.set_history_malus(True)
    core.clear_hash()
    with_malus = core.search(start_board("classic"), 7).nodes
    core.set_history(False)
    core.clear_hash()
    malus_alone = core.search(start_board("classic"), 7).nodes
    core.set_history(True)
    core.clear_hash()
    check("the malus changes the order history gives, and nothing alone",
          with_malus == 51491 and with_malus not in (with_hist, base)
          and malus_alone == base,
          "%d history, %d with malus, %d malus alone, %d off"
          % (with_hist, with_malus, malus_alone, base))
    check("the history toggle reaches the search", with_hist != base,
          "%d on, %d off at depth 7" % (with_hist, base))
    check("history back on restores the pinned tree",
          core.search(start_board("classic"), 5).nodes == SEARCH_PINS["classic"][4])

    # A new table starts without the history of the old one, as set_hash says.
    core.search(start_board("classic"), 6)
    core.set_hash(16)
    check("a new hash size clears the history too",
          core.search(start_board("classic"), 5).nodes == SEARCH_PINS["classic"][4])

    # PVS must return the SAME score as plain alpha-beta -- it is a node
    # reduction, not a different search. If it ever disagrees, the window
    # handling is wrong and the null-window re-search condition is the suspect.
    core.set_pvs(True)
    same = True
    for setup in SETUPS:
        core.clear_hash()
        a = core.search(start_board(setup), 5).score
        core.set_pvs(False)
        core.clear_hash()
        b_ = core.search(start_board(setup), 5).score
        core.set_pvs(True)
        if a != b_:
            same = False
    core.set_pvs(False)
    check("pvs returns the same score as plain alpha-beta", same)

    # LMR is NOT exact, so it gets no score-equality check -- only that it
    # reaches the search, shrinks the tree, and leaves the pins alone when off.
    core.clear_hash()
    reduced = core.search(start_board("classic"), 6).nodes
    core.set_lmr(False)
    core.clear_hash()
    full = core.search(start_board("classic"), 6).nodes
    core.set_lmr(True)
    check("the lmr toggle still reaches the search", reduced != full,
          "%d on, %d off at depth 6" % (reduced, full))
    check("lmr shrinks the tree", reduced < full,
          "%.1f%% of the unreduced tree" % (100.0 * reduced / full))

    # Lazy eval is a speed change, so the thing to pin is that it does NOT
    # move the tree. It is not exact by construction -- a bail returns the
    # material term rather than the true eval -- so this is an empirical
    # property worth watching rather than a guarantee.
    moved = []
    for setup in SETUPS:
        core.set_lazy_eval(False)
        core.clear_hash()
        plain = core.search(start_board(setup), 5).nodes
        core.set_lazy_eval(True)
        core.clear_hash()
        lazy = core.search(start_board(setup), 5).nodes
        moved.append((setup, plain == lazy))
    check_all("lazy eval leaves the tree unchanged", moved)

    # LMP drops moves outright. It may MISS a mate -- that is the trade -- but
    # it must never INVENT one, which is what would happen if a node pruned
    # every move and then reported no legal moves.
    rng = random.Random(88)
    invented = compared = 0
    for _ in range(120):
        b = random_position(rng)
        if b.mode != MODE_TEAMS or not all(b.alive) or not fast.gen_legal(b):
            continue
        compared += 1
        core.set_lmp(False)
        core.clear_hash()
        plain = core.search(b, 4).score
        core.set_lmp(True)
        core.clear_hash()
        pruned = core.search(b, 4).score
        if abs(pruned) >= 29900 and abs(plain) < 29900:
            invented += 1
    core.set_lmp(True)          # restore the confirmed default
    check("lmp never invents a mate", invented == 0,
          "%d of %d positions" % (invented, compared))
    core.clear_hash()
    check("toggling lmp returns to the pinned tree",
          core.search(start_board("classic"), 5).nodes == SEARCH_PINS["classic"][4])

    # Quiescence cannot stand pat while in check: it scores lost positions as
    # quiet and cannot see a mate at all. Asserted as a property over in-check
    # positions rather than one hand-built fixture -- a fixture that stops
    # being mate tests nothing and says nothing about why.
    rng = random.Random(5)
    only_with = examined = 0
    for _ in range(4000):
        if examined >= 120:
            break
        b = random_position(rng)
        if b.mode != MODE_TEAMS or not all(b.alive) or not fast.gen_legal(b):
            continue
        # The side to move has to answer a check, and there is no king to take:
        # that wins at once with or without evasions (RULES.md 7.1).
        if not fast.in_check(b, b.turn) or _king_takes(b):
            continue
        examined += 1
        core.set_qs_evasions(False)
        core.clear_hash()
        without = core.search(b, 2).score
        core.set_qs_evasions(True)
        core.clear_hash()
        with_ev = core.search(b, 2).score
        if abs(with_ev) >= 29900 and abs(without) < 29900:
            only_with += 1
    core.set_qs_evasions(True)           # restore the default
    check("quiescence sees mates only with evasions on", only_with > 0,
          "%d of %d in-check positions" % (only_with, examined))
    core.clear_hash()
    check("qsearch evasions on matches the pinned tree",
          core.search(start_board("classic"), 5).nodes == SEARCH_PINS["classic"][4])

    core.set_hash(core.DEFAULT_TT_MB)


def _sparse_teams(rng):
    """A few pieces per seat: dense positions make the unpruned reference
    intractable, and it is the reference that has to stay simple."""
    b = Board(MODE_TEAMS)
    free = list(SQUARES)
    rng.shuffle(free)
    for color in range(4):
        b.sq[free.pop()] = make_piece(color, KING)
        for _ in range(rng.randrange(0, 3)):
            ptype = rng.choice((PAWN, KNIGHT, BISHOP, ROOK, QUEEN))
            if ptype == PAWN:
                candidates = [sq for sq in free
                              if 0 < pawn_coord(color, sq) < PROMO_COORD[MODE_TEAMS]]
                if not candidates:
                    continue
                sq = rng.choice(candidates)
                free.remove(sq)
            else:
                sq = free.pop()
            b.sq[sq] = make_piece(color, ptype)
    b.turn = rng.randrange(4)
    b.find_kings()
    b.recompute_key()
    return b


def test_ffa_points():
    section("FFA capture points (8.1, 9.1)")

    # The table is duplicated in C, and a table that drifts is silent: the
    # engine would score one game and the match runner another.
    if HAVE_C:
        check("C and Python agree on the capture table",
              core.ffa_capture_table() == list(CAPTURE_POINTS),
              "%r vs %r" % (core.ffa_capture_table(), list(CAPTURE_POINTS)))

    # Every published row, taken by a live seat.
    for ptype, want, name in ((PAWN, 1, "pawn"), (KNIGHT, 3, "knight"),
                              (BISHOP, 5, "bishop"), (ROOK, 5, "rook"),
                              (QUEEN, 9, "queen"), (PQUEEN, 1, "1-point queen")):
        b = Board(MODE_FFA)
        b.sq[sq_from_name("a4")] = make_piece(RED, ROOK)
        b.sq[sq_from_name("a8")] = make_piece(BLUE, ptype)
        b.sq[sq_from_name("g1")] = make_piece(RED, KING)
        b.sq[sq_from_name("g14")] = make_piece(YELLOW, KING)
        b.sq[sq_from_name("n7")] = make_piece(GREEN, KING)
        b.sq[sq_from_name("a1")] = make_piece(BLUE, KING)
        b.turn = RED
        b.find_kings()
        b.recompute_key()
        m = make_move(sq_from_name("a4"), sq_from_name("a8"))
        u = b.make(m)
        got = b.points[RED]
        b.unmake(m, u)
        check("capturing a %s scores %+d" % (name, want),
              got == want and b.points[RED] == 0,
              "scored %d, restored to %d" % (got, b.points[RED]))

    # Teams has no points at all, and a dead seat's pieces are worth nothing.
    for mode, seat_alive, label, want in (
            (MODE_TEAMS, True, "Teams awards no points", 0),
            (MODE_FFA, False, "a dead seat's queen is worth nothing (9.1)", 0)):
        b = Board(mode)
        b.sq[sq_from_name("a4")] = make_piece(RED, ROOK)
        b.sq[sq_from_name("a8")] = make_piece(BLUE, QUEEN)
        b.sq[sq_from_name("g1")] = make_piece(RED, KING)
        b.sq[sq_from_name("a1")] = make_piece(BLUE, KING)
        b.sq[sq_from_name("g14")] = make_piece(YELLOW, KING)
        b.sq[sq_from_name("n7")] = make_piece(GREEN, KING)
        b.alive[BLUE] = seat_alive
        b.turn = RED
        b.find_kings()
        b.recompute_key()
        b.make(make_move(sq_from_name("a4"), sq_from_name("a8")))
        check(label, b.points[RED] == want, "scored %d" % b.points[RED])

    if not HAVE_C:
        return

    # Python and C drive the same games. Points are excluded from the Zobrist
    # key (10.2), so nothing else in the engine would ever notice them
    # diverging -- this is the only thing that would.
    rng = random.Random(11)
    disagreed = dirty = ep_scored = games = 0
    for _game in range(40):
        b = start_board(rng.choice(SETUPS), MODE_FFA)
        cb = core.CBoard(b)
        played = []
        for _ply in range(60):
            legal = fast.gen_legal(b)
            if not legal:
                break
            m = rng.choice(legal)
            before = list(b.points)
            undo = b.make(m)
            cb.make(m)
            played.append((m, undo))
            if mv_flag(m) == F_EP and b.points != before:
                ep_scored += 1
            if list(b.points) != [cb.b.points[i] for i in range(4)]:
                disagreed += 1
                break
        else:
            # Unwind the whole game: every award has to come back off, on both
            # sides. A leak here is invisible in normal play and fatal in
            # search, where the same node is unwound millions of times.
            for m, undo in reversed(played):
                b.unmake(m, undo)
                cb.unmake(m)
            if list(b.points) != [0, 0, 0, 0] \
                    or [cb.b.points[i] for i in range(4)] != [0, 0, 0, 0]:
                dirty += 1
            games += 1
    check("Python and C award identical points over %d random FFA games"
          % games, disagreed == 0, "%d games diverged" % disagreed)
    check("unwinding a game returns every seat to zero", dirty == 0,
          "%d games left points behind" % dirty)
    # Random play almost never reaches one in 60 plies, so the ep award is
    # built rather than sampled. The victim sits on the pushing pawn's square,
    # not the square captured to (§5.2), so an implementation that scores
    # `captured` alone silently awards nothing here.
    b = Board(MODE_FFA)
    for seat, name in ((RED, "g1"), (BLUE, "a1"), (YELLOW, "g14"), (GREEN, "n7")):
        b.sq[sq_from_name(name)] = make_piece(seat, KING)
    b.sq[sq_from_name("b7")] = make_piece(BLUE, PAWN)
    b.sq[sq_from_name("b6")] = make_piece(RED, PAWN)
    b.turn = BLUE
    b.find_kings()
    b.recompute_key()
    b.make(make_move(sq_from_name("b7"), sq_from_name("d7"), F_DOUBLE))
    # Blue's offer outlives Yellow's and Green's turns (§5.1), so Red really
    # does get to take it -- skipping straight to Red's turn is the position
    # two quiet plies later, not an illegal shortcut.
    b.turn = RED
    b.recompute_key()
    ep = [m for m in fast.gen_legal(b) if mv_flag(m) == F_EP]
    if not ep:
        check("an en-passant capture scores +1", False, "no ep move generated")
    else:
        u = b.make(ep[0])
        scored = b.points[RED]
        b.unmake(ep[0], u)
        check("an en-passant capture scores +1",
              scored == 1 and b.points[RED] == 0,
              "scored %d, restored to %d" % (scored, b.points[RED]))


#: Seeds into _sparse_ffa that land on a mated and a stalemated seat. Found by
#: sweep rather than built by hand -- a mate on a 14x14 board is fiddly to
#: construct and easy to construct wrongly. Both are asserted to still BE a
#: mate and a stalemate below, so a change to _sparse_ffa fails loudly here
#: rather than silently testing the wrong thing.
FFA_MATE_SEED, FFA_STALEMATE_SEED = 589, 5217


def _fork_board(frm, ptype, kings, mode=MODE_FFA):
    b = Board(mode)
    for seat, name in kings.items():
        b.sq[sq_from_name(name)] = make_piece(seat, KING)
    b.sq[sq_from_name(frm)] = make_piece(RED, ptype)
    b.turn = RED
    b.find_kings()
    b.recompute_key()
    return b


def test_ffa_multicheck():
    section("FFA multi-check bonuses (8.3)")

    # A rook stepping to g7 attacks along rank 7 and file g at once.
    TWO = {RED: "a1", BLUE: "b7", YELLOW: "g13", GREEN: "n2"}
    THREE = {RED: "a1", BLUE: "b7", YELLOW: "g13", GREEN: "n7"}
    ONE = {RED: "a1", BLUE: "b7", YELLOW: "m13", GREEN: "n2"}
    cases = [
        ("a rook checking two kings pays +1", ROOK, TWO, MODE_FFA, 1),
        ("a queen checking two kings pays +1", QUEEN, TWO, MODE_FFA, 1),
        ("a 1-point queen checking two kings pays +1", PQUEEN, TWO, MODE_FFA,
         1),
        ("a rook checking three kings pays +5", ROOK, THREE, MODE_FFA, 5),
        ("a queen checking three kings pays +5", QUEEN, THREE, MODE_FFA, 5),
        ("a single check pays nothing", ROOK, ONE, MODE_FFA, 0),
        ("Teams pays no multi-check bonus", ROOK, THREE, MODE_TEAMS, 0),
    ]
    for label, ptype, kings, mode, want in cases:
        b = _fork_board("g8", ptype, kings, mode)
        m = make_move(sq_from_name("g8"), sq_from_name("g7"))
        py = b.copy()
        u = py.make(m)
        got = py.points[RED]
        py.unmake(m, u)
        if HAVE_C:
            cb = core.CBoard(b)
            cb.make(m)
            c_got = cb.b.points[RED]
            cb.unmake(m)
        else:
            c_got = got
        check(label, got == c_got == want and py.points[RED] == 0,
              "python %d, C %d, restored %d" % (got, c_got, py.points[RED]))

    # A dead seat's king stays on the board (9.1), so without an alive test a
    # seat would be paid for "checking" a king that has left the game.
    b = _fork_board("g8", ROOK, THREE)
    b.alive[GREEN] = False
    b.recompute_key()
    py = b.copy()
    py.make(make_move(sq_from_name("g8"), sq_from_name("g7")))
    check("a dead seat's king is not counted", py.points[RED] == 1,
          "%d" % py.points[RED])

    def paid(men, *tokens, turn=RED, alive=(1, 1, 1, 1), ck=(0, 0, 0, 0)):
        """What the last move pays its mover, in Python and in C."""
        b = position(men, turn=turn, mode=MODE_FFA, alive=alive, ck=ck)
        for token in tokens[:-1]:
            b.make(fast.find_legal(b, token))
        m = fast.find_legal(b, tokens[-1])
        mover, had = b.turn, b.points[b.turn]
        got = []
        if HAVE_C:
            cb = core.CBoard(b)
            cb.make(m)
            got.append(cb.b.points[mover] - had)
        b.make(m)
        got.append(b.points[mover] - had)
        return got[0] if len(set(got)) == 1 else got

    # The knight goes from g7 to h9 and checks Yellow on g11. What else counts
    # is what its old square does to the lines behind it.
    men = {"h1": (RED, KING), "a7": (BLUE, KING), "g11": (YELLOW, KING),
           "n9": (GREEN, KING), "g7": (RED, KNIGHT)}
    rows = [
        ("a line opened for the own rook counts",
         paid(dict(men, k7=(RED, ROOK)), "g7h9"), 1),
        ("a line opened for another seat's rook counts",
         paid(dict(men, k7=(GREEN, ROOK)), "g7h9"), 1),
        ("not for a rook of a seat that is out",
         paid(dict(men, k7=(GREEN, ROOK)), "g7h9", alive=(1, 1, 1, 0)), 0),
        ("not for a rook of the king's own seat",
         paid(dict(men, k7=(BLUE, ROOK)), "g7h9"), 0),
        ("not for a bishop on a rook's line",
         paid(dict(men, k7=(RED, BISHOP)), "g7h9"), 0),
        ("not with another piece in the way",
         paid(dict(men, k7=(RED, ROOK), c7=(RED, PAWN)), "g7h9"), 0),
        ("an older check that stays does not count",
         paid(dict(men, a4=(RED, ROOK)), "g7h9"), 0),
        ("an older check by the moved piece does",
         paid({"h1": (RED, KING), "a7": (BLUE, KING), "f11": (YELLOW, KING),
               "n9": (GREEN, KING), "g7": (RED, QUEEN)}, "g7f7"), 1),
        ("two lines and the knight are three kings",
         paid({"h1": (RED, KING), "a7": (BLUE, KING), "g11": (YELLOW, KING),
               "g4": (GREEN, KING), "g7": (RED, KNIGHT), "k7": (RED, ROOK),
               "g9": (RED, ROOK)}, "g7h9"), 5),
        # The rook takes Blue's king on b7 and checks Green on b11. That opens
        # the g file from Blue's rook on g4 to Yellow on g11.
        ("a rook of the seat whose king is taken still counts",
         paid({"h1": (RED, KING), "b7": (BLUE, KING), "g11": (YELLOW, KING),
               "b11": (GREEN, KING), "g7": (RED, ROOK), "g4": (BLUE, ROOK)},
              "g7b7"), 21),
        # Rook k1 lands on i1: file i, and rank 1 over the king's old square.
        ("a castling rook counts",
         paid({"h1": (RED, KING), "k1": (RED, ROOK), "e1": (BLUE, KING),
               "i13": (YELLOW, KING), "n9": (GREEN, KING)}, "h1j1",
              ck=(1, 0, 0, 0)), 1),
        # d4xc5 also takes the pawn off d5: the d file and c4-g8 are open.
        ("en passant opens a line through the pawn it takes",
         paid({"h1": (RED, KING), "a11": (BLUE, KING), "d13": (YELLOW, KING),
               "g8": (GREEN, KING), "b5": (BLUE, PAWN), "d4": (RED, PAWN),
               "d2": (RED, ROOK), "c4": (RED, BISHOP), "k13": (YELLOW, PAWN),
               "m4": (GREEN, PAWN)}, "b5d5", "k13k12", "m4l4", "d4c5",
              turn=BLUE), 2),
    ]
    check_all("the kings that count for the bonus",
              [("%s: %r, want %r" % row, row[1] == row[2]) for row in rows])

    # attacks_from is new geometry, so it is tied to the scan the rest of the
    # engine already trusts: a square is attacked exactly when some hostile
    # piece attacks it.
    rng = random.Random(2)
    bad = pairs = 0
    for i in range(30):
        b = _sparse_ffa(random.Random(20000 + i))
        for _ in range(8):
            sq = rng.choice(SQUARES)
            for me in range(4):
                want = fast.is_attacked(b, sq, me)
                got = any(b.sq[s] and fast._hostile(b, b.sq[s], me)
                          and fast.attacks_from(b, s, sq) for s in SQUARES)
                pairs += 1
                bad += want != got
    check("attacks_from agrees with is_attacked over %d square/seat pairs"
          % pairs, bad == 0, "%d disagreements" % bad)

    if not HAVE_C:
        return

    # Both implementations against the rule written out: list who attacks which
    # king before and after the move. A king counts when the moved piece is on
    # the list, or a piece that was not there before.
    def attackers(b, me):
        return {(k, q) for k in range(4) if k != me and b.alive[k]
                for q in SQUARES if b.sq[q] and fast._hostile(b, b.sq[q], k)
                and fast.attacks_from(b, q, b.kings[k])}

    rng = random.Random(83)
    bad, moves, opened, seen = [], 0, 0, [0] * 4
    while seen[2] < 150 or seen[3] < 5 or opened < 60:
        b = Board(MODE_FFA)
        free = rng.sample(SQUARES, 20)
        for color in range(4):
            b.sq[free.pop()] = make_piece(color, KING)
            for _ in range(rng.randrange(1, 4)):
                b.sq[free.pop()] = make_piece(color, rng.choice(
                    (KNIGHT, BISHOP, ROOK, QUEEN, PQUEEN)))
        b.turn = me = rng.randrange(4)
        b.find_kings()
        if rng.random() < 0.2:
            b.alive[(me + 1) % 4] = False
        b.recompute_key()
        before = attackers(b, me)
        for m in fast.gen_legal(b):
            taken = b.sq[mv_to(m)]
            worth = CAPTURE_POINTS[PC_TYPE[taken]] \
                if taken and b.alive[PC_COLOR[taken]] else 0
            cb = core.CBoard(b)
            cb.make(m)
            u = b.make(m)
            alive, b.alive = b.alive, u[5]
            after = attackers(b, me)            # a seat this move took counts
            b.alive = alive
            after = {(k, q) for k, q in after if b.alive[k]}
            direct = {k for k, q in after if q == mv_to(m)}
            kings = direct | {k for k, _q in after - before}
            want = [0] * 4
            want[me] = worth + (0, 0, 1, 5)[len(kings)]
            if not list(b.points) == want == [cb.b.points[k]
                                              for k in range(4)]:
                bad.append((b.to_fen4(), move_str(m)))
            moves += 1
            seen[len(kings)] += 1
            opened += len(kings) > 1 and len(direct) < len(kings)
            b.unmake(m, u)
            cb.unmake(m)
            if any(b.points) or any(cb.b.points):
                bad.append("unmake")
    check("Python and C pay what the rule says over %d moves" % moves,
          not bad, "%d wrong, %d moves checked two kings, %d three, %d of them "
          "by an opened line; %r" % (len(bad), seen[2], seen[3], opened,
                                     bad[:1]))


def test_ep_shared_square():
    section("en passant: two offers on one square take the right pawn (5.2)")
    # Only a FEN4 with a pawnsBaseRank above 2 gets here: Red f5f7 and Blue
    # e6g6 both skip f6. make() took the first entry that matched, which was
    # Red's own pawn when Red was the one capturing.
    b = position({"h1": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING), "f5": (RED, PAWN), "e5": (RED, PAWN),
                  "e6": (BLUE, PAWN)}, RED, MODE_TEAMS)
    b.pawn_base_rank = 5
    for token in ("f5f7", "e6g6", "g14g13", "n7m7"):
        b.make(fast.find_legal(b, token))
    move = fast.find_legal(b, "e5f6")
    check("both offers sit on f6", b.ep[RED] is not None
          and b.ep[BLUE] is not None and b.ep[RED][0] == b.ep[BLUE][0])
    red, blue = sq_from_name("f7"), sq_from_name("g6")
    py = b.copy()
    undo = py.make(move)
    check("Python removes Blue's pawn", py.sq[red] and not py.sq[blue])
    py.unmake(move, undo)
    check("and puts it back", py == b)
    if HAVE_C:
        cb = core.CBoard(b)
        cb.make(move)
        check("C removes Blue's pawn", cb.b.sq[red] and not cb.b.sq[blue])


def test_ffa_multipv_info():
    section("FFA MultiPV: real lines")
    if not HAVE_C:
        return
    from tetrarch.search import search_multi, Limits
    b = start_board(mode=MODE_FFA)
    # The info callback receives a LIST per depth, with one line as with five.
    got = []
    for lines in (1, 5):
        core.clear_hash()
        rs = search_multi(b, Limits(depth=3), lines, got.append)
        check("%d asked, %d come back, best first" % (lines, lines),
              len(rs) == lines == len({r.best for r in rs})
              and [r.score for r in rs]
              == sorted((r.score for r in rs), reverse=True),
              repr([(move_str(r.best), r.score) for r in rs]))
    check("and every info callback got a list",
          [len(x) for x in got] == [1] * 3 + [5] * 3,
          repr([len(x) for x in got]))

    # Each line is this seat's own score: the reference's, of the board after
    # the move, held in this seat's terms. Mates, dead seats and points included.
    wrong, tested, takes, ahead = [], 0, 0, 0
    with ffa_exact():
        for index in range(60):
            b = (_king_shot_board if index % 2 else _sparse_ffa)(
                random.Random(95000 + index), *([MODE_FFA] if index % 2 else []))
            if game.next_out(b) or not fast.has_legal(b):
                continue
            count = len(fast.gen_legal(b))
            core.clear_hash()
            one = search.search(b, Limits(depth=2))
            core.clear_hash()
            rs = search_multi(b, Limits(depth=2), 64)
            if rs[0].score != one.score:
                wrong.append("first line %d, one line %d" % (rs[0].score,
                                                             one.score))
            if len(rs) != min(64, count) and abs(rs[0].score) < 90000:
                wrong.append("%d lines of %d" % (len(rs), count))
            claimable = game.claimant(b) is not None
            for r in rs:
                after = b.copy()
                after.make(r.best)
                if not core.ffa_mate_at_once_enabled():
                    after.fallen = -1
                want = search.reference_paranoid(after, b.turn, r.depth - 1, 1,
                                                 claimable)
                tested += 1
                takes += PC_TYPE[b.sq[mv_to(r.best)]] == KING \
                    if b.sq[mv_to(r.best)] else 0
                if r.score != want:
                    wrong.append("%s %d, want %d: %s" % (
                        move_str(r.best), r.score, want, b.to_fen4()))
                walk = b.copy()
                for m in r.pv:
                    if m not in fast.gen_legal(walk):
                        wrong.append("pv %s" % move_str(m))
                        break
                    walk.make(m)
                ahead += len(r.pv) > 1
                if r.pv[:1] != [r.best]:
                    wrong.append("pv starts elsewhere")
    check("each of %d lines has the exact score of its move" % tested,
          not wrong and tested > 500 and takes > 10 and ahead > 50,
          "%d kings taken, %d longer variations, %d wrong %r"
          % (takes, ahead, len(wrong), wrong[:2]))
    b = start_board(mode=MODE_FFA)
    if HAVE_C:
        # The table is keyed per root in FFA; the walk used the Teams key and
        # never got past the first move.
        core.clear_hash()
        line = core.pv(b, core.search(b, 4).best)
        walk, legal = b.copy(), True
        for move in line:
            legal = legal and move in fast.gen_legal(walk)
            walk.make(move)
        check("the FFA variation is longer than one move, and playable",
              len(line) > 1 and legal, " ".join(move_str(m) for m in line))


#: Teams, Blue to move and mating in 2.
MULTIPV_MATE = (
    "B-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-1-3,yR,1,yB,yK,yQ,1,yN,yR,3/"
    "4,yP,yP,yP,yP,yP,1,yP,3/14/bR,bP,1,yP,5,yP,2,gP,gR/1,bP,2,yN,7,gP,gN/"
    "2,bN,bP,8,gP,gB/bK,bB,bP,6,rQ,2,gP,1/bQ,bP,1,yB,7,gP,1,gK/2,bP,9,gP,gB/"
    "bN,bB,bP,6,rP,2,gP,gN/bR,bP,8,rP,1,gP,gR/7,rP,6/3,rP,rP,gQ,rP,1,rP,5/"
    "3,rR,rN,rB,1,rK,rB,rN,rR,3")

#: Teams, Green to move and mating at once.
MATE_IN_ONE = (
    "G-0,0,0,0-0,0,0,0-1,1,0,0-0,0,0,0-1-7,yK,yR,5/3,yP,1,yR,yP,yN,1,yP,yP,3/"
    "5,yP,2,yP,5/3,bP,yP,yN,6,gP,gR/bN,yB,10,gP,1/1,bP,6,rQ,1,gP,gN,2/"
    "bK,2,bP,6,gP,2,gK/3,bP,1,rN,8/bB,bP,8,gB,gB,gP,1/1,bP,bR,7,gP,2,gN/"
    "bR,1,bP,bN,6,rP,1,gP,gR/4,bB,rP,3,rR,4/3,rP,rP,1,rP,1,rP,5/"
    "3,rR,1,rB,1,rK,bQ,rN,4")


def test_multipv_mate():
    section("Teams MultiPV counts a mate from the root")
    # Each line is searched from the position after its first move, so a mate
    # came out one move short, and a mate in 1 as "mate 0".
    if not HAVE_C:
        return
    from tetrarch.search import search, search_multi, Limits, MATE_SCORE
    b = Board.from_fen4(MULTIPV_MATE, MODE_TEAMS)
    core.clear_hash()
    one = search(b, Limits(depth=4))
    core.clear_hash()
    many = search_multi(b, Limits(depth=4), 3)
    check("one line and three lines report the same mate",
          one.score == many[0].score == MATE_SCORE - 3,
          "%d and %d" % (one.score, many[0].score))
    core.clear_hash()
    many = search_multi(Board.from_fen4(MATE_IN_ONE, MODE_TEAMS),
                        Limits(depth=2), 3)
    check("a mate in 1 is one ply away, not none",
          many[0].score == MATE_SCORE - 1, str(many[0].score))


def _mate_board(extra, ep=None, more=None):
    """Red to move in FFA with the four kings far apart; `extra` completes it."""
    pieces = {"h1": (RED, KING), "d2": (RED, PAWN), "a8": (BLUE, KING),
              "g14": (YELLOW, KING), "k13": (YELLOW, PAWN), "n8": (GREEN, KING)}
    pieces.update(extra)
    pieces.update(more or {})
    return position(pieces, turn=RED, mode=MODE_FFA, ep=ep)


def _after(b, *tokens):
    """A copy of `b` after these moves, settled the way a game runner does it."""
    b = b.copy()
    for token in tokens:
        m = fast.find_legal(b, token)
        assert m is not None, "%s is not legal in %s" % (token, b.to_fen4())
        b.make(m)
        game.resolve(b)
    return b


def test_ffa_mate_at_once():
    section("FFA: a mated seat leaves at once (7, 8.2)")
    dead = lambda b: [s for s in range(4) if not b.alive[s]]    # noqa: E731

    # Red takes away Green's last squares; Blue and Yellow move before Green.
    mate = _mate_board({"m4": (RED, ROOK), "e6": (RED, ROOK)})
    b = _after(mate, "e6n6")
    check("a mate is settled before the mated seat's turn",
          dead(b) == [GREEN] and b.turn == BLUE)
    check("and pays the seat that gave it, not the last one to move before it",
          list(b.points) == [ELIM_POINTS, 0, 0, 0], "%r" % (list(b.points),))

    # The same with a rook that can step in at n7: Green is in check on Blue's
    # turn and stays.
    held = _mate_board({"m4": (RED, ROOK), "e6": (RED, ROOK),
                        "l7": (GREEN, ROOK)})
    b = _after(held, "e6n6")
    check("a check that can be answered takes nobody out", dead(b) == [])

    # Stalemate is not settled until the turn comes: another move can free it.
    stale = _mate_board({"d7": (RED, ROOK), "e9": (RED, ROOK),
                         "l4": (RED, ROOK), "b4": (BLUE, PAWN)})
    b = _after(stale, "l4m4", "b4c4")
    check("a seat without a move that is not in check stays in", dead(b) == [])
    b = _after(b, "k13k12")
    check("until its own turn, and then it is paid itself",
          dead(b) == [GREEN] and list(b.points) == [0, 0, 0, ELIM_POINTS],
          "%r out, %r" % (dead(b), list(b.points)))

    # Two at once. Seats are taken in turn order, and one that leaves takes its
    # attacks with it.
    one = _mate_board({"b5": (RED, ROOK), "e6": (RED, ROOK), "n5": (RED, ROOK),
                       "m4": (BLUE, ROOK)})
    b = _after(one, "e6a6")
    check("a mate that rests on a seat taken out first is no mate",
          dead(b) == [BLUE] and list(b.points) == [ELIM_POINTS, 0, 0, 0],
          "%r out, %r" % (dead(b), list(b.points)))
    both = _mate_board({"a5": (RED, ROOK), "e6": (RED, ROOK),
                        "m4": (RED, ROOK), "b5": (GREEN, ROOK)})
    b = _after(both, "e6n6")
    check("and two mates by one move pay twice",
          dead(b) == [BLUE, GREEN]
          and list(b.points) == [2 * ELIM_POINTS, 0, 0, 0],
          "%r out, %r" % (dead(b), list(b.points)))

    # Out of turn: only the mask, the points and the key move, and all go back.
    b = _mate_board({"m4": (RED, ROOK), "n6": (RED, ROOK)},
                    ep={GREEN: ("l10", "k10")}, more={"k10": (GREEN, PAWN)})
    b.turn = BLUE
    b.recompute_key()
    was = b.copy()
    undo = b.eliminate(GREEN)
    fresh = b.copy()
    fresh.recompute_key()
    check("an elimination out of turn keeps the turn and the key right",
          b.turn == BLUE and b.key == fresh.key and b.points[RED] == ELIM_POINTS)
    b.uneliminate(undo)
    check("and it undoes exactly", b == was and b.key == was.key
          and list(b.points) == list(was.points))

    if not HAVE_C:
        return
    # The search carries the set of checked seats from ply to ply and looks only
    # at the squares a move touched. Against a scan of every king.
    def seats_differ(b):
        """(C answers that differ, seats out), over every seat the rule takes."""
        b, wrong, gone = b.copy(), 0, 0
        while sum(b.alive) > 1:
            out = game.next_out(b)
            seat = out[0] if out and out[1] == "checkmate" else -1
            wrong += core.ffa_next_mated(b) != seat
            if seat < 0:
                break
            b.eliminate(seat)
            gone += 1
        return wrong, gone

    bad = checked = other = faults = out_n = 0
    for index in range(60):
        rng = random.Random(71000 + index)
        b = _mating_ffa(rng) if index % 2 else start_board(
            SETUPS[index // 2 % len(SETUPS)], MODE_FFA)
        for _ in range(12 if index % 2 else 90):
            if game.resolve(b):
                break
            bad += core.ffa_check_disagreements(b)
            checked += sum(fast.in_check(b, s) for s in range(4) if b.alive[s])
            faults += core.ffa_elimination_faults(b)
            b.make(_mating_move(b, rng) if index % 2
                   else rng.choice(fast.gen_legal(b)))
            wrong, gone = seats_differ(b)
            other += wrong
            out_n += gone
    b = Board.from_fen4(EP_DEAD_OWNER, MODE_FFA)
    bad += core.ffa_check_disagreements(b, 2)
    faults += core.ffa_elimination_faults(b)
    offer = b.copy()                    # Red's own offer, Red to move
    offer.ep = [offer.ep[BLUE], None, None, None]
    offer.recompute_key()
    faults += core.ffa_elimination_faults(offer)
    # A castling rook gives the check: two squares the move does not name.
    b = position({"h1": (RED, KING), "k1": (RED, ROOK), "i14": (YELLOW, KING),
                  "a8": (BLUE, KING), "n8": (GREEN, KING)}, turn=RED,
                 mode=MODE_FFA, ck=(1, 0, 0, 0))
    castle = b.copy()
    castle.make(next(m for m in fast.gen_legal(b)
                     if mv_flag(m) == F_CASTLE_SHORT))
    bad += core.ffa_check_disagreements(b)
    check("the carried checks match a scan of every king", bad == 0
          and checked > 50 and fast.in_check(castle, YELLOW),
          "%d wrong, %d checks met" % (bad, checked))
    # `later` is `one` with Blue and Yellow exchanged, so that the seat to move
    # is not mated and the order of the other two decides: Green first would
    # take both out.
    later = one.copy()
    for sq in SQUARES:
        if later.sq[sq] and PC_COLOR[later.sq[sq]] in (BLUE, YELLOW):
            later.sq[sq] = make_piece(BLUE + YELLOW - PC_COLOR[later.sq[sq]],
                                      PC_TYPE[later.sq[sq]])
    later.find_kings()
    later.recompute_key()
    gone = []
    for start, token in ((one, "e6a6"), (both, "e6n6"), (later, "e6a6")):
        b = start.copy()
        b.make(fast.find_legal(b, token))
        wrong, n = seats_differ(b)
        other += wrong
        gone.append(n)
    check("C takes out the seats the rule names, in its order",
          other == 0 and out_n > 20 and gone == [1, 2, 1],
          "%d differ, %d seats out" % (other, out_n))
    check("an elimination in C keeps key and offers, and undoes exactly",
          faults == 0, "%d faults" % faults)

    # The search has to see the same thing. In `wins` Yellow is out and Red has
    # 5 points, so the mate leaves two seats and a lead Red can claim: depth 1
    # sees the win, and with the toggle off it cannot. (`both` is left out, its
    # start position already holds a mate, which a host settles first.)
    wins = mate.copy()
    wins.alive[YELLOW] = False
    wins.points = [5, 0, 0, 0]
    wins.recompute_key()
    check("FFAMateAtOnce default on", core.ffa_mate_at_once_enabled())
    core.unload_net()
    seen = {}
    for name, board in (("mate", mate), ("held", held), ("stale", stale),
                        ("one", one), ("wins", wins)):
        for on in (True, False):
            core.set_ffa_mate_at_once(on)
            try:
                with ffa_exact():
                    for depth in (1, 2):
                        core.clear_hash()
                        got = core.search(board, depth).score
                        want = search.reference_paranoid(board.copy(), RED,
                                                         depth)
                        seen[name, on, depth] = (got, want)
            finally:
                core.set_ffa_mate_at_once(True)
    core.clear_hash()
    wrong = ["%s on=%s d%d: %d, oracle %d" % (k + v)
             for k, v in seen.items() if v[0] != v[1]]
    check("the search matches the oracle on these positions, on and off",
          not wrong, "; ".join(wrong[:3]))
    check("and sees the mate a ply earlier than with the toggle off",
          seen["wins", True, 1][0] == search.MATE_SCORE - 2
          and seen["wins", False, 1][0] < 20000,
          "%r, off %r" % (seen["wins", True, 1], seen["wins", False, 1]))


def _king_takes(b):
    """The pseudo-legal moves that take the king of a seat still in the game."""
    out = []
    for m in fast.gen_pseudo(b):
        p = b.sq[mv_to(m)]
        if p and PC_TYPE[p] == KING and PC_COLOR[p] < 4 and b.alive[PC_COLOR[p]]:
            out.append(m)
    return out


def _king_shot_board(rng, mode):
    """A sparse board where the seat to move can take a king. The four kings
    stand close together, so its own king is often attacked as well."""
    near = [q for q in SQUARES if 3 <= file_of(q) <= 9 and 3 <= rank_of(q) <= 9]
    while True:
        b = Board(mode)
        kings = rng.sample(near, 4)
        free = [q for q in SQUARES if q not in kings]
        rng.shuffle(free)
        for color in range(4):
            b.sq[kings[color]] = make_piece(color, KING)
            for _ in range(rng.choice((1, 1, 2))):
                b.sq[free.pop()] = make_piece(
                    color, rng.choice((KNIGHT, BISHOP, ROOK, QUEEN)))
        b.turn = rng.randrange(4)
        b.find_kings()
        b.recompute_key()
        if _king_takes(b):
            return b


# A king is taken. In the first the seat to move is mated only while the pieces
# of the seat that lost it still attack. In the second that is true of a later
# seat only, which is not asked, so it stays.
FALLEN_MATES = (
    ("Y-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-1-14/4,rB,9/14/13,bN/8,gB,5/"
     "3,yK,1,yQ,2,gK,5/14/8,bK,5/14/14/4,yQ,4,rK,4/14/14/14", "e4j4",
     [False, True, True, False], [0, 0, 40, 0]),
    ("G-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-4,rR,9/7,bB,6/14/"
     "rR,4,yN,2,yK,2,gR,2/3,bN,bK,4,rK,1,gR,2/7,rR,6/6,bB,7/14/14/"
     "2,rB,1,gN,3,gB,5/13,yB/4,gK,rN,8/14/14", "l10j10",
     [False, True, True, True], [0, 0, 0, 20]),
)


#: The search has to know it below the root as well: (board, depth). In the first
#: the mate decides a depth 2 score, in the second the taken king is the root's.
FALLEN_SEARCHES = (
    ("R-0,0,0,0-0,0,0,0-0,0,0,0-39,27,49,49-0-14/8,gQ,1,bQ,3/14/8,gQ,5/"
     "7,yK,6/14/3,rK,3,gK,bK,5/14/14/9,yQ,1,bQ,2/8,rN,1,yQ,3/14/14/14", 2),
    ("R-0,0,0,0-0,0,0,0-0,0,0,0-30,0,0,0-0-14/4,rB,9/14/4,yP,8,bN/8,gB,5/"
     "3,yK,1,yQ,2,gK,5/14/8,bK,5/14/8,rP,1,rP,3/4,yQ,3,bP,rK,rP,3/"
     "3,yR,5,yN,rP,3/14/14", 3),
)


def _fallen_boards(count=15, asked=True):
    """(board, move) where only the pieces of the seat whose king the move takes
    make it mate for the next seat. asked=False: where they would, but the seat
    that lost its king was the next one, so nobody is asked."""
    out, index = [], 0
    while len(out) < count:
        b = _king_shot_board(random.Random(90000 + index), MODE_FFA)
        index += 1
        if game.next_out(b):
            continue                        # a host settles that first
        legal = fast.gen_legal(b)
        for m in _king_takes(b):
            if m not in legal:
                continue
            after = b.copy()
            after.make(m)
            if (after.fallen >= 0) != asked:
                continue
            after.fallen = PC_COLOR[b.sq[mv_to(m)]]
            here = game.next_out(after)
            after.fallen = -1
            if here != game.next_out(after):
                out.append((b, m))
    return out


def test_fallen_mate():
    section("the next seat is mated while a taken king's pieces attack (7.1)")
    for fen4, token, alive, points in FALLEN_MATES:
        b = Board.from_fen4(fen4, MODE_FFA)
        b.make(fast.find_legal(b, token))
        game.resolve(b)
        check("%s leaves %d seats" % (token, sum(alive)),
              b.alive == alive and b.points == points,
              "%r %r" % (b.alive, b.points))

    # The rule written out, on boards of its own: the first live seat after the
    # mover, counting the one that loses its king, and both generators.
    wrong, takes, mates, first = [], 0, 0, 0
    for index in range(1800):
        b = _king_shot_board(random.Random(91000 + index), MODE_FFA)
        legal = fast.gen_legal(b)
        me = b.turn
        for m in _king_takes(b):
            if m not in legal:
                continue
            takes += 1
            was, victim = b.copy(), PC_COLOR[b.sq[mv_to(m)]]
            nxt = next((me + i) % 4 for i in (1, 2, 3)
                       if b.alive[(me + i) % 4])
            undo = b.make(m)
            ask = b.copy()
            ask.fallen = -1
            plain = game.next_out(ask)
            ask.alive[victim] = True
            mated = nxt != victim and fast.in_check(ask, nxt) \
                and not both_legal(ask)
            first += nxt == victim
            mates += mated and plain != (nxt, "checkmate")
            out = game.next_out(b)
            if out != ((nxt, "checkmate") if mated else plain):
                wrong.append("%s %s" % (was.to_fen4(), move_str(m)))
            if out:
                had, fallen = list(b.points), b.fallen
                eu = b.eliminate(out[0])
                paid = [p - q for p, q in zip(b.points, had)]
                if mated and paid != [20 * (c == me) for c in range(4)]:
                    wrong.append("paid %r" % paid)
                if b.fallen != -1:
                    wrong.append("asked twice")
                b.uneliminate(eu)
                if b.fallen != fallen or b.points != had:
                    wrong.append("uneliminate")
                turned = rotate(b, 1)
                if game.next_out(turned) != ((out[0] + 1) % 4, out[1]):
                    wrong.append("rotate")
            b.unmake(m, undo)
            if b != was or b.fallen != was.fallen or b.key != was.key:
                wrong.append("unmake")
    check("over %d captures only that seat is asked that way" % takes,
          not wrong and mates >= 5 and first > 50,
          "%d mates, %d times the owner was next; %d wrong %r"
          % (mates, first, len(wrong), wrong[:1]))

    if not HAVE_C:
        return
    core.unload_net()
    exact = [(setter, getter()) for _n, setter, getter in INEXACT_TOGGLES]
    for setter, _was in exact:
        setter(False)
    bad, inside = [], 0
    found = _fallen_boards(25) + _fallen_boards(10, asked=False)
    try:
        with ffa_exact():
            for b, m in found:
                core.clear_hash()
                if core.search(b, 1).score != search.reference_paranoid(
                        b.copy(), b.turn, 1):
                    bad.append(b.to_fen4())
                # One ply deeper, met inside the tree.
                prior = b.copy()
                prior.turn = (b.turn + 3) % 4
                prior.recompute_key()
                if game.next_out(prior) or not fast.has_legal(prior):
                    continue
                inside += 1
                core.clear_hash()
                if core.search(prior, 2).score != search.reference_paranoid(
                        prior.copy(), prior.turn, 2):
                    bad.append("%s one earlier" % b.to_fen4())
            for fen4, depth in FALLEN_SEARCHES:
                b = Board.from_fen4(fen4, MODE_FFA)
                core.clear_hash()
                got = core.search(b, depth).score
                want = search.reference_paranoid(b.copy(), b.turn, depth)
                if got != want:
                    bad.append("%d, want %d: %s" % (got, want, fen4))
    finally:
        for setter, was in exact:
            setter(was)
    check("the search agrees over %d boards with such a mate" % len(found),
          not bad, "%d searched from one move earlier too, %d wrong; %r"
          % (inside, len(bad), bad[:1]))


def test_king_capture():
    section("taking a live king (7.1)")
    kings = {"h1": (RED, KING), "a7": (BLUE, KING), "g14": (YELLOW, KING),
             "n8": (GREEN, KING), "d2": (RED, PAWN), "f7": (RED, ROOK)}
    close = {"g7": (RED, KING), "g8": (BLUE, KING), "n5": (YELLOW, KING),
             "k1": (GREEN, KING), "d2": (RED, PAWN)}
    # name, pieces, move, is it legal in FFA. In Teams all of them are.
    cases = (
        ("own king safe", {**kings}, "f7a7", True),
        ("own king checked by the seat that leaves",
         {**kings, "h9": (BLUE, ROOK)}, "f7a7", True),
        ("own king checked by another seat",
         {**kings, "h9": (GREEN, ROOK)}, "f7a7", False),
        ("own king checked by both",
         {**kings, "h9": (GREEN, ROOK), "e1": (BLUE, ROOK)}, "f7a7", False),
        ("king takes king", {**close}, "g7g8", True),
        ("king takes a king its own side guards",
         {**close, "a8": (BLUE, ROOK)}, "g7g8", True),
        ("king takes a king another seat guards",
         {**close, "a8": (GREEN, ROOK)}, "g7g8", False),
        ("king takes a king a third seat checks",
         {**close, "a8": (YELLOW, ROOK)}, "g7g8", False),
        ("king takes king out of another seat's check",
         {**close, "a7": (GREEN, ROOK)}, "g7g8", True),
        ("king takes king and stays on the line of a check",
         {**close, "g1": (GREEN, ROOK)}, "g7g8", False),
    )
    wrong = []
    for name, pieces, token, ffa in cases:
        for mode, legal in ((MODE_TEAMS, True), (MODE_FFA, ffa)):
            b = position(pieces, turn=RED, mode=mode)
            got = {token in [move_str(m) for m in both_legal(b)],
                   fast.find_legal(b, token) is not None}
            if HAVE_C:
                got.add(token in [move_str(m) for m in core.gen_legal(b)])
            if got != {legal}:
                wrong.append("%s, %s: %r" % (name, MODE_NAMES[mode], got))
    check("a king may be taken when the rule says so, in all generators",
          not wrong, "; ".join(wrong[:3]))

    b = position({**kings, "h9": (BLUE, ROOK)}, turn=RED, mode=MODE_TEAMS)
    before = b.copy()
    m = fast.find_legal(b, "f7a7")
    undo = b.make(m)
    ended = game.resolve(b)
    check("in Teams it ends the game, and the seat's team has lost",
          ended is not None and ended["over"] == "king taken"
          and ended["seat"] == BLUE, "%r" % (ended,))
    b.unmake(m, undo)
    check("and unmake brings the seat back", b == before and b.alive[BLUE]
          and b.kings == before.kings and b.key == before.key)

    b = position({**kings, "h9": (BLUE, ROOK)}, turn=RED, mode=MODE_FFA,
                 ep={BLUE: ("c5", "d5")})
    b.sq[sq_from_name("d5")] = make_piece(BLUE, PAWN)
    b.recompute_key()
    b.make(fast.find_legal(b, "f7a7"))
    check("in FFA the seat leaves, for the 20 points of its king and no more",
          game.resolve(b) is None and b.points == [20, 0, 0, 0]
          and b.alive == [True, False, True, True] and b.turn == YELLOW)
    walked = b.key
    b.recompute_key()
    check("its en-passant offer ends when the turn passes it",
          b.ep[BLUE] is None and b.key == walked)

    if not HAVE_C:
        return
    import io
    import uci
    engine, out = uci.Engine(), io.StringIO()
    start = position(kings, turn=RED).to_fen4().replace("\n", "")
    with contextlib.redirect_stdout(out):
        engine.cmd_position(("fen4 %s moves f7a7" % start).split())
        engine.cmd_go(["depth", "2"])
    check("a go after it answers 0000", "bestmove 0000" in out.getvalue()
          and "failed" not in out.getvalue(), out.getvalue()[-120:])

    # An old FFA game goes on with a move of the seat that is out now. Its score
    # is that seat's, so the position must not become a training row.
    try:
        import json
        import train
    except ImportError:
        check("training rows end with the moves that load", True,
              "skipped: no numpy")
    else:
        old = {"mode": "ffa", "result": [1.0, 0.0, 0.5, 0.5],
               "fen4": position(kings, turn=RED, mode=MODE_FFA).to_fen4()
               .replace("\n", ""),
               "moves": "f7a7 a7a8 g14g13", "scores": [10, 20, 30]}
        rows = train._cache_chunk(([json.dumps(old)], False))
        check("training rows end with the moves that load",
              list(rows[2]) == [10.0] and rows[-1] == 1,
              "%r, %r cut" % (list(rows[2]), rows[-1]))

    core.unload_net()
    bad = {"legal": 0, "claims": 0, "keys": 0, "checks": 0, "search": 0}
    takes = refused = attacked = later = 0
    exact = [(setter, getter()) for _n, setter, getter in INEXACT_TOGGLES]
    for setter, _was in exact:
        setter(False)
    try:
        with ffa_exact():
            for index in range(240):
                rng = random.Random(83000 + index)
                mode = MODE_FFA if index % 2 else MODE_TEAMS
                b = _king_shot_board(rng, mode)
                legal = both_legal(b)
                bad["legal"] += sorted(core.gen_legal(b)) != legal
                bad["claims"] += core.legality_disagreements(b)
                bad["keys"] += core.key_check(b, 2)
                here = _king_takes(b)
                takes += len(here)
                refused += sum(m not in legal for m in here)
                attacked += fast.in_check(b, b.turn)
                if mode == MODE_FFA:
                    bad["checks"] += core.ffa_check_disagreements(b)
                    if game.resolve(b.copy()) or game.next_out(b):
                        continue            # a host settles those first
                # And the seat before it to move, with no king to take itself:
                # then depth 1 meets the capture in quiescence, depth 2 in the
                # main search.
                prior = b.copy()
                prior.turn = (b.turn + 3) % 4
                prior.recompute_key()
                roots = [b]
                if (not _king_takes(prior) and fast.has_legal(prior)
                        and not (mode == MODE_FFA and game.next_out(prior))):
                    roots.append(prior)
                    later += 1
                for root in roots:
                    for depth in (1, 2) if index % 4 < 2 else (1,):
                        core.clear_hash()
                        got = core.search(root, depth).score
                        want = (search.reference_paranoid(root.copy(),
                                                          root.turn, depth)
                                if mode == MODE_FFA
                                else search.reference_score(root.copy(), depth))
                        bad["search"] += got != want
    finally:
        for setter, was in exact:
            setter(was)
        core.clear_hash()
    check("C agrees with Python where a king can be taken",
          not any(bad.values()), "%r" % bad)
    check("and the boards hold every case", takes > 300 and refused > 20
          and attacked > 60 and later > 40,
          "%d captures, %d refused, %d of 240 in check, %d a ply later"
          % (takes, refused, attacked, later))

    # The king is not on offer now, but it is a ply later: the search has to
    # see that from the other side as well, at the full list and in quiescence.
    b = position({"h1": (RED, KING), "a7": (BLUE, KING), "g14": (YELLOW, KING),
                  "n8": (GREEN, KING), "d2": (RED, PAWN), "f7": (RED, ROOK),
                  "b7": (GREEN, KNIGHT), "k13": (YELLOW, PAWN)}, turn=RED)
    line = search.search(b, search.Limits(depth=3))
    both = search.search_multi(b, search.Limits(depth=2), 2)
    shot = position(kings, turn=RED)
    best = search.search(shot, search.Limits(depth=2))
    multi = search.search_multi(shot, search.Limits(depth=2), 2)
    check("a king on offer is a win in one, on one line and on two",
          move_str(best.best) == "f7a7" and best.score == search.MATE_SCORE - 1
          and move_str(multi[0].best) == "f7a7"
          and multi[0].score == search.MATE_SCORE - 1
          and len(multi[0].pv) == 1,
          "%s %d" % (move_str(best.best), best.score))
    check("and one that is shielded is not", line.score < 20000
          and both[0].score < 20000, "%d, %d" % (line.score, both[0].score))


def test_ffa_elimination():
    section("FFA elimination (7, 8.2)")

    if HAVE_C:
        check("C and Python agree on the elimination award",
              core.ffa_elim_points() == ELIM_POINTS,
              "%r vs %r" % (core.ffa_elim_points(), ELIM_POINTS))

    mate = _sparse_ffa(random.Random(FFA_MATE_SEED))
    stale = _sparse_ffa(random.Random(FFA_STALEMATE_SEED))
    check("the mate seed is still a checkmate",
          not fast.gen_legal(mate) and fast.in_check(mate, mate.turn))
    check("the stalemate seed is still a stalemate",
          not fast.gen_legal(stale) and not fast.in_check(stale, stale.turn))

    # 8.2: the seat whose move gave the mate is paid, and mates are settled
    # after every move, so that is the nearest live seat walking backwards.
    seat = mate.turn
    expected = next((seat + back) % 4 for back in (3, 2, 1)
                    if mate.alive[(seat + back) % 4])
    before = list(mate.points)
    mate.eliminate(seat)
    won = [mate.points[s] - before[s] for s in range(4)]
    check("checkmate pays the last mover +%d" % ELIM_POINTS,
          won == [ELIM_POINTS if s == expected else 0 for s in range(4)],
          "awards %r, expected seat %s" % (won, SEAT_NAMES[expected]))

    seat = stale.turn
    before = list(stale.points)
    stale.eliminate(seat)
    won = [stale.points[s] - before[s] for s in range(4)]
    check("being stalemated pays the stalemated seat +%d" % ELIM_POINTS,
          won == [ELIM_POINTS if s == seat else 0 for s in range(4)],
          "awards %r" % (won,))

    # Elimination has to be exactly invertible or the search cannot use it.
    b = _sparse_ffa(random.Random(FFA_MATE_SEED))
    snapshot = (list(b.alive), list(b.points), b.turn, b.key)
    undo = b.eliminate(b.turn)
    changed = (list(b.alive), list(b.points), b.turn, b.key) != snapshot
    b.uneliminate(undo)
    check("eliminate/uneliminate round-trips alive, points, turn and key",
          changed and (list(b.alive), list(b.points), b.turn, b.key) == snapshot)

    # Teams must NOT eliminate: it ends at the first stuck seat (7).
    teams_mate = _sparse_ffa(random.Random(FFA_MATE_SEED))
    teams_mate.mode = MODE_TEAMS
    teams_mate.recompute_key()
    ended = game.resolve(teams_mate)
    check("Teams ends at the first stuck seat rather than eliminating",
          ended is not None and ended["over"] in ("checkmate", "stalemate")
          and all(teams_mate.alive),
          "%r, alive %r" % (ended, teams_mate.alive))
    check("Teams elimination pays no points", teams_mate.points == [0, 0, 0, 0])

    # FFA plays on. resolve returns None because a live seat can still move.
    ffa_mate = _sparse_ffa(random.Random(FFA_MATE_SEED))
    dead_seat = ffa_mate.turn
    ended = game.resolve(ffa_mate)
    check("FFA eliminates the stuck seat and plays on",
          ended is None and not ffa_mate.alive[dead_seat]
          and sum(ffa_mate.alive) == 3 and bool(fast.gen_legal(ffa_mate)),
          "%r, alive %r" % (ended, ffa_mate.alive))

    # Three seats down ends it, and the points decide who won (7). The last
    # seat standing is not the winner by being there.
    b = start_board("classic", MODE_FFA)
    b.alive[BLUE] = b.alive[GREEN] = False
    b.points = [0, 99, 5, 99]
    b.turn = RED
    b.recompute_key()
    ended = game.resolve(b)
    check("the game continues while two seats are alive", ended is None)
    b.alive[YELLOW] = False
    b.recompute_key()
    b.turn = RED
    check("points decide the placement, not survival",
          game.placement(b) == [BLUE, GREEN, YELLOW, RED],
          "placement %r" % [SEAT_NAMES[s] for s in game.placement(b)])
    ended = game.resolve(b)
    check("a shared top score names no single winner",
          ended["seat"] is None and ended["text"]
          == "%s, %s tie on 99 points" % (SEAT_NAMES[BLUE],
                                             SEAT_NAMES[GREEN]),
          "%r" % (ended,))
    b.points = [0, 99, 5, 98]
    ended = game.resolve(b)
    check("an eliminated seat with the most points wins",
          ended["seat"] == BLUE and not b.alive[BLUE]
          and ended["text"] == "%s wins on 99 points" % SEAT_NAMES[BLUE],
          "%r" % (ended,))

    # A lone survivor with no move ends the game rather than being eliminated
    # into an empty board. Any FEN4 can hand this position over, and asking
    # about legal moves first raised StopIteration on it.
    b = Board(MODE_FFA)
    b.sq[sq_from_name("a1")] = make_piece(RED, KING)
    b.sq[sq_from_name("c2")] = make_piece(BLUE, QUEEN)
    b.sq[sq_from_name("d1")] = make_piece(BLUE, QUEEN)
    b.alive = [True, False, False, False]
    b.turn = RED
    b.find_kings()
    b.recompute_key()
    check("the position really does leave the survivor stuck",
          not fast.gen_legal(b))
    ended = game.resolve(b)
    check("a lone survivor with no move ends the game, not a crash",
          ended is not None and ended["over"] == "last seat standing"
          and b.alive[RED],
          "%r" % (ended,))
    b.alive = [False] * 4
    b.recompute_key()
    ended = game.resolve(b)
    check("an empty alive mask reports no winner rather than raising",
          ended is not None and ended["seat"] is None, "%r" % (ended,))

    # A draw pays every live seat by how many are left (8.2); Teams draws pay
    # nothing.
    paid = []
    for out in ((), (GREEN,), (GREEN, BLUE)):
        b = start_board("classic", MODE_FFA)
        for seat in out:
            b.alive[seat] = False
        game.award_draw(b)
        paid.append(list(b.points))
    check("a draw pays each live seat 15, 14 or 10",
          paid == [[15] * 4, [14, 14, 14, 0], [10, 0, 10, 0]], repr(paid))
    if HAVE_C:
        check("the C core pays the same for a draw",
              [core.ffa_draw_points(n) for n in range(5)]
              == [game.DRAW_POINTS.get(n, 0) for n in range(5)])
    b = start_board("classic")
    game.award_draw(b)
    check("a Teams draw pays nothing", list(b.points) == [0, 0, 0, 0])

    # The whole point of the loop: a game that actually ends. Random play
    # almost never mates -- most seeds run past 2,500 plies without a finish --
    # so the seed is chosen rather than arbitrary. It finishes at ply 658.
    rng = random.Random(11)
    b = start_board("classic", MODE_FFA)
    ended, plies = None, 0
    for plies in range(1500):
        ended = game.resolve(b)
        if ended:
            break
        b.make(rng.choice(fast.gen_legal(b)))
    check("a random FFA game plays through to one seat standing",
          ended is not None and ended["over"] == "last seat standing"
          and sum(b.alive) == 1 and sum(b.points) > 0,
          "%r after %d plies" % (ended, plies))



def test_last_stalemate():
    section("a stalemate with two seats left pays both (8.2)")
    # Red's king on h1 is not in check and has no move: the rooks hold the g
    # file, the i file and rank 2.
    men = {"h1": (RED, KING), "n8": (GREEN, KING), "g5": (GREEN, ROOK),
           "i9": (GREEN, ROOK), "k2": (GREEN, ROOK), "a7": (BLUE, KING),
           "g14": (YELLOW, KING)}

    def placed(men, turn, out, points=(0, 0, 0, 0)):
        b = position(men, turn=turn, mode=MODE_FFA)
        for seat in out:
            b.alive[seat] = False
        b.points = list(points)
        b.recompute_key()
        return b

    for out, want in (((BLUE, YELLOW), [10, 0, 0, 10]),
                      ((BLUE,), [20, 0, 0, 0])):
        b = placed(men, RED, out)
        stuck = game.next_out(b)
        undo = b.eliminate(RED)
        paid = list(b.points)
        over = game.resolve(b.copy())
        b.uneliminate(undo)
        check("%d seats left pay %r" % (4 - len(out), want),
              stuck == (RED, "stalemate") and paid == want
              and b.points == [0, 0, 0, 0]
              and (over is not None) == (len(out) == 2),
              "%r, %r" % (stuck, paid))

    # A draw on the same ply comes first, and then the stalemated seat stays in.
    # A mate comes before both.
    rows = []
    for out, limit, pay in (((), 200, 15), ((BLUE,), 150, 14),
                            ((BLUE, YELLOW), 100, 10)):
        left = [s for s in range(4) if s not in out]
        for count in (limit, limit - 1):
            b = placed(men, RED, out)
            b.halfmove = count
            over = game.resolve(b, [])
            if count == limit:
                good = (over and over["over"] == "fifty-move"
                        and b.alive[RED] and b.points ==
                        [pay if s in left else 0 for s in range(4)])
            else:
                good = (not b.alive[RED] and b.halfmove == 0
                        and b.points[RED] == (20 if len(left) > 2 else 10))
            rows.append(("%d seats, count %d" % (len(left), count),
                         bool(good)))
    b = placed(men, RED, ())
    over = game.resolve(b, [game.position_key(b)] * 2)
    rows.append(("third occurrence", over and over["over"] == "threefold"
                 and b.points == [15] * 4))
    mate = dict(men, h6=(GREEN, ROOK))
    b = placed(mate, RED, ())
    b.halfmove = 200
    rows.append(("mate at 200", game.resolve(b, []) is None
                 and not b.alive[RED] and b.points[GREEN] == 20
                 and b.halfmove == 0))
    check_all("mates, then draws, then a stalemate", rows)

    # The same through the two programs that settle a game on their own.
    before = {k: v for k, v in men.items() if k != "k2"}
    before.update(k3=(GREEN, ROOK), j3=(BLUE, PAWN))
    written = []
    for count in (199, 198):
        b = placed(before, GREEN, ())
        b.halfmove = count
        written.append(pgn4.write(b, [fast.find_legal(b, "k3k2")]).split()[-1])
    check("a drawn game is written without a stalemate at its end",
          written[0] != "S" and written[1] == "S", repr(written))
    try:
        import flask  # noqa: F401
    except ImportError:
        flask = None
    if flask:
        root = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, os.path.join(root, "gui"))
        try:
            import app as gui_app
        finally:
            sys.path.pop(0)
        got = []
        for count in (199, 198):
            b = placed(before, GREEN, ())
            b.halfmove = count
            st = gui_app.app.test_client().post("/api/play/move", json={
                "mode": "ffa", "move": "k3k2",
                "fen4": b.to_fen4().replace("\n", "")}).get_json()
            got.append((st["status"], st["points"], st["alive"][RED]))
        for count in (200, 199):                # and when the engine is asked
            b = placed(men, RED, ())
            b.halfmove = count
            st = gui_app.app.test_client().post("/api/play/engine", json={
                "mode": "ffa", "movetime": 50, "apply": False,
                "fen4": b.to_fen4().replace("\n", "")}).get_json()
            row = (st.get("status"), st["alive"][RED] if "alive" in st else None)
            check("the engine button at count %d" % count,
                  (row == ("over", True)) == (count == 200), repr(row))
        check("the play page too",
              got[0] == ("over", [15] * 4, True)
              and got[1] == ("playing", [20, 0, 0, 0], False), repr(got))
    # And a match game that starts one ply before.
    import match

    class Fixed:
        def bestmove(self, _fen4, _moves, _go):
            return "k3k2"

    real, book, cap = match.get_engine, match.BOOK, match.MAX_PLIES
    match.get_engine = lambda *_a, **_k: Fixed()
    match.MAX_PLIES = 2
    ends = []
    try:
        for count in (199, 198):
            b = placed(before, GREEN, ())
            b.halfmove = count
            match.BOOK = [("classic", b.to_fen4().replace("\n", ""))]
            rec = match.play_game_ffa(
                (0, 0, 0, "classic", MODE_FFA, 0, "x", "x", "nodes 1", 0,
                 False, None, None, 1, {}, {}))
            ends.append((rec["reason"], rec["plies"], rec["alive"][RED]))
    finally:
        match.get_engine, match.BOOK, match.MAX_PLIES = real, book, cap
    check("and match.py", ends[0] == ("fifty-move", 1, True)
          and ends[1][0] != "fifty-move" and not ends[1][2], repr(ends))
    if not HAVE_C:
        return
    # One move earlier. k3k2 is the only move that ends the game (the grey pawn
    # keeps the rook from h3), and 5 points ahead it wins 15 to 10. With the
    # whole 20 for Red it would lose 5 to 20.
    del men["k2"]
    men.update(k3=(GREEN, ROOK), j3=(BLUE, PAWN))
    b = placed(men, GREEN, (BLUE, YELLOW), (0, 0, 0, 5))
    core.unload_net()
    core.clear_hash()
    r = core.search(b, 2)      # a stalemate is seen on its own turn
    check("the C search counts the shared points",
          move_str(r.best) == "k3k2" and r.score > search.MATE_SCORE - 9
          and r.score == search.reference_paranoid(b.copy(), GREEN, 2),
          "%s %d" % (move_str(r.best), r.score))


def _walked(engine, moves):
    b = start_board(engine.setup, engine.mode)
    for token in moves.split():
        game.play_token(b, token)
    return b


def test_game_endings():
    section("endings other than mate: claim, fifty-move, threefold (7, 10)")

    def shuffled(mode, rounds):
        """Knights out and back, `rounds` times: (board, earlier keys). Every
        round returns to the start position, eight plies later."""
        b = start_board("classic", mode)
        keys = []
        for _ in range(rounds):
            out = []
            for step in range(8):
                legal = fast.gen_legal(b)
                if step < 4:
                    m = next(x for x in legal
                             if PC_TYPE[b.sq[mv_from(x)]] == KNIGHT)
                    out.append(m)
                else:
                    back = out[step - 4]
                    m = next(x for x in legal if mv_from(x) == mv_to(back)
                             and mv_to(x) == mv_from(back))
                keys.append(game.position_key(b))
                b.make(m)
        return b, keys

    for mode, paid in ((MODE_TEAMS, 0), (MODE_FFA, game.DRAW_POINTS[4])):
        b, keys = shuffled(mode, 1)
        once = game.finish(b, keys)
        b, keys = shuffled(mode, 2)
        check("%s: the third occurrence is a draw and the second is not"
              % ("FFA" if mode == MODE_FFA else "Teams"),
              once is None and game.finish(b, keys) == "threefold"
              and list(b.points) == [paid] * 4,
              "second %r, points %r" % (once, list(b.points)))

    # The points are part of an FFA position: the same board with other points
    # is not a repeat. A seat's own offer has run out when its turn comes.
    b, keys = shuffled(MODE_FFA, 2)
    b.points[RED] += 1
    other = game.finish(b, keys)
    check("the same board with other points is not a repeat", other is None,
          repr(other))
    b = start_board("classic", MODE_FFA)
    game.play_token(b, "h2h4")
    offered, live_key = game.position_key(b) & (1 << 64) - 1, b.key
    for token in ("b7c7", "g13g12", "m8l8"):
        game.play_token(b, token)
    stale = b.copy()
    stale.ep = [None] * 4
    stale.recompute_key()
    check("an offer counts until its owner is to move",
          b.ep[RED] is not None and b.key != stale.key
          and game.position_key(b) == game.position_key(stale)
          and offered == live_key,
          "%r" % (b.ep,))
    if HAVE_C:
        import io
        import uci
        engine = uci.Engine()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.cmd_position("startpos moves h2h4 b7c7 g13g12 m8l8 e2e3"
                                .split())
        check("the engine keeps the same keys as the game",
              engine.history[4] == game.position_key(
                  _walked(engine, "h2h4 b7c7 g13g12 m8l8"))
              and len(engine.history) == 5, "%d keys" % len(engine.history))
        b, keys = shuffled(MODE_FFA, 1)
        b.points = [3, 0, 7, 1]
        keys = [k | game.position_key(b) >> 64 << 64 for k in keys]
        core.unload_net()
        found = []
        for past in ([], keys, [k & (1 << 64) - 1 for k in keys]):
            core.clear_hash()
            r = core.search(b, 3, repetitions=past)
            found.append((r.best, r.score, r.nodes))
        check("the search reads a key with points as the board's key",
              found[1] == found[2] and found[0] != found[1], repr(found))

    # The limit is fifty moves for each seat still in the game.
    rows = []
    for mode, out, limit in ((MODE_TEAMS, (), 200),
                             (MODE_TEAMS, (GREEN,), 200), (MODE_FFA, (), 200),
                             (MODE_FFA, (GREEN,), 150),
                             (MODE_FFA, (BLUE, GREEN), 100)):
        b = start_board("classic", mode)
        for seat in out:
            b.alive[seat] = False
        b.recompute_key()
        b.halfmove = limit - 1
        early = game.finish(b, [])
        b.halfmove = limit
        rows.append(("%s, %d seats" % (MODE_NAMES[mode], 4 - len(out)),
                     early is None and game.finish(b, []) == "fifty-move"))
    check_all("the fifty-move limit is 200, 150 or 100 plies", rows)

    # What starts the count again: a pawn move, a live piece taken, a seat that
    # leaves. Taking a piece of a seat that is out does not.
    kings = {"h1": (RED, KING), "a7": (BLUE, KING), "g14": (YELLOW, KING),
             "n8": (GREEN, KING), "d4": (RED, ROOK), "d9": (GREEN, KNIGHT),
             "k3": (RED, PAWN)}
    got = {}
    for name, out, token in (("quiet", (), "d4d5"), ("pawn", (), "k3k4"),
                             ("live piece", (), "d4d9"),
                             ("dead piece", (GREEN,), "d4d9"),
                             ("king", (), "d4d7")):
        men = dict(kings)
        if name == "king":
            men["d7"] = men.pop("a7")
        b = position(men, turn=RED, mode=MODE_FFA)
        for seat in out:
            b.alive[seat] = False
        b.recompute_key()
        b.halfmove = 30
        b.make(fast.find_legal(b, token))
        got[name] = b.halfmove
    b = position(kings, turn=RED, mode=MODE_FFA)
    b.halfmove = 30
    undo = b.eliminate(BLUE)
    got["seat out"] = b.halfmove
    b.uneliminate(undo)
    got["seat back"] = b.halfmove
    check("the count starts again where it should",
          got == {"quiet": 31, "pawn": 0, "live piece": 0, "dead piece": 31,
                  "king": 0, "seat out": 0, "seat back": 30}, repr(got))
    if HAVE_C:
        bad = moves = dead = 0
        for i in range(60):
            b = _sparse_ffa(random.Random(41000 + i))
            b.alive[i % 4] = i % 3 == 0
            if not b.alive[b.turn]:
                b.turn = b.next_turn()
            b.recompute_key()
            b.halfmove = 17
            for m in fast.gen_legal(b):
                taken = b.sq[mv_to(m)]
                dead += bool(taken) and not b.alive[PC_COLOR[taken]]
                cb = core.CBoard(b)
                cb.make(m)
                undo = b.make(m)
                bad += cb.b.halfmove != b.halfmove
                b.unmake(m, undo)
                cb.unmake(m)
                bad += cb.b.halfmove != 17 or b.halfmove != 17
                moves += 1
        check("C and Python count alike", bad == 0 and dead > 0,
              "%d of %d moves differ, %d took a dead piece"
              % (bad, moves, dead))

    # 21 points ahead with two seats left. Each row: alive, points, the seat
    # that claims or None.
    cases = [
        ("21 ahead of the last opponent", [1, 1, 0, 0], [41, 20, 5, 5], RED),
        ("20 ahead is not enough", [1, 1, 0, 0], [40, 20, 5, 5], None),
        ("three seats left", [1, 1, 1, 0], [80, 20, 5, 5], None),
        ("behind a seat that is out", [1, 1, 0, 0], [41, 20, 50, 5], None),
        ("level with a seat that is out", [1, 1, 0, 0], [41, 20, 41, 5], None),
        ("the leader is out", [0, 1, 0, 1], [90, 41, 5, 20], None),
    ]
    rows = []
    for name, alive, points, want in cases:
        b = start_board("classic", MODE_FFA)
        b.alive = [bool(a) for a in alive]
        b.points = list(points)
        b.recompute_key()
        got = game.claimant(b)
        ended = game.finish(b, [])
        paid = list(points)
        if want is not None:
            paid[BLUE] += ELIM_POINTS
        rows.append((name, got == want and list(b.points) == paid
                     and ended == ("claim" if want is not None else None)
                     and (want is None or game.leader(b) == want)))
    check_all("a win is claimed exactly when claiming wins", rows)
    b = start_board("classic")
    b.points = [99, 0, 0, 0]
    check("Teams has no claim", game.claimant(b) is None)

    # The runners, not only the function. Two engines that can only shuffle
    # do not exist, so the match loop is driven with a scripted one.
    import match

    class Shuffler:
        def bestmove(self, fen4, moves, _go):
            n = len(moves)
            b = start_board("classic", MODE_TEAMS)
            script, out = [], []
            for step in range(8):
                legal = fast.gen_legal(b)
                if step < 4:
                    m = next(x for x in legal
                             if PC_TYPE[b.sq[mv_from(x)]] == KNIGHT)
                    out.append(m)
                else:
                    back = out[step - 4]
                    m = next(x for x in legal if mv_from(x) == mv_to(back)
                             and mv_to(x) == mv_from(back))
                script.append(move_str(m))
                b.make(m)
            return script[n % 8]

    real = match.get_engine
    match.get_engine = lambda *_a, **_k: Shuffler()
    try:
        for mode, play in ((MODE_TEAMS, match.play_game),
                           (MODE_FFA, match.play_game_ffa)):
            rec = play((0, 0, 0, "classic", mode, 0, "x", "x", "nodes 1", 0,
                        False, None, None, 1, {}, {}))
            check("match.py ends a %s shuffle on the third occurrence"
                  % ("FFA" if mode == MODE_FFA else "Teams"),
                  rec["reason"] == "threefold" and rec["plies"] == 16
                  and rec["score"] == 0.5, "%r" % (
                      {k: rec.get(k) for k in ("reason", "plies", "score",
                                               "error")},))
    finally:
        match.get_engine = real


def _points_goal_job(index):
    """One sparse FFA endgame against the oracle with FFAPointsGoal off and on:
    two or three seats left and points close enough that claims and upsets
    happen."""
    rng = random.Random(51000 + index)
    b = _sparse_ffa(rng)
    out = rng.sample([s for s in range(4) if s != b.turn], rng.choice((1, 2, 2)))
    for s in out:
        b.alive[s] = False
    # A lead just under the claim, so that one capture makes it.
    b.points = [rng.randrange(0, 20) for _ in range(4)]
    b.points[b.turn if index % 3 else rng.randrange(4)] += 18
    b.recompute_key()
    if not fast.gen_legal(b):
        return (0, 0, 0, 0)
    tested = bad = moved = mates = 0
    with ffa_exact():
        for depth in (1, 2, 3) if index % 4 == 0 else (1, 2):
            core.set_ffa_points_goal(False)
            try:
                core.clear_hash()
                plain = core.search(b, depth).score
                bad += plain != search.reference_paranoid(b.copy(), b.turn,
                                                          depth)
            finally:
                core.set_ffa_points_goal(True)
            core.clear_hash()
            got = core.search(b, depth).score
            want = search.reference_paranoid(b.copy(), b.turn, depth)
            tested += 2
            bad += got != want
            moved += got != plain
            mates += abs(got) > 29000
    return (tested, bad, moved, mates)


def test_ffa_points_toggles(workers):
    section("FFAPointsGoal and FFARepPoints (7, 10.2)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    check("both default on", core.ffa_points_goal_enabled()
          and core.ffa_rep_points_enabled())
    rows = pool_map(_points_goal_job, list(range(3 * FFA_POSITIONS)),
                    workers)
    tested, bad, moved, mates = (sum(r[k] for r in rows) for k in range(4))
    check("FFAPointsGoal matches the oracle over %d comparisons" % tested,
          tested > 400 and bad == 0, "%d disagreements" % bad)
    check("and it changes scores, decided games among them",
          moved > 20 and mates > 20, "%d moved, %d decided" % (moved, mates))

    # A host that never claims hands over a position that is already won. Each
    # move must still get its own score, or the engine plays any of them.
    b = Board(MODE_FFA)
    for name, seat, kind in (("h1", RED, KING), ("d4", RED, QUEEN),
                             ("a8", BLUE, KING), ("n7", GREEN, KING),
                             ("g14", YELLOW, KING)):
        b.sq[sq_from_name(name)] = make_piece(seat, kind)
    b.alive = [True, True, False, False]
    b.points = [60, 5, 5, 5]
    b.turn = RED
    b.find_kings()
    b.recompute_key()
    core.clear_hash()
    score = core.search(b, 2).score
    check("a claimable root is still searched", abs(score) < 29000,
          "%+d" % score)

    # One capture that mates and makes the claim. Every Red move allows
    # Qxe2#: Blue goes from 40 to 41 for the pawn and Red is stuck. The +20 is
    # Blue's for the mate. Scoring the claim first paid it to Red, which lifted
    # Red from last to second.
    b = Board(MODE_FFA)
    for name, seat, kind in (("d1", RED, KING), ("e2", RED, PAWN),
                             ("e3", YELLOW, PAWN), ("h5", BLUE, QUEEN),
                             ("f4", BLUE, KNIGHT), ("a8", BLUE, KING),
                             ("g14", YELLOW, KING), ("n7", GREEN, KING)):
        b.sq[sq_from_name(name)] = make_piece(seat, kind)
    b.alive = [True, True, False, False]
    b.points = [20, 40, 30, 25]
    b.turn = RED
    b.find_kings()
    b.recompute_key()
    with ffa_exact():
        core.clear_hash()
        score = core.search(b, 2).score
        want = search.reference_paranoid(b.copy(), RED, 2)
    check("a mate is settled before the claim it makes possible",
          score == want == -(search.MATE_SCORE - 3),
          "%+d, oracle %+d" % (score, want))

    # A repetition by the standing: the same cycle, three standings. Red is
    # the root, every seat is alive, so the +15 moves nobody. FFATempo is off,
    # because with FFARepPoints off a repetition is the plain evaluation and the
    # other moves would carry the correction.
    from tetrarch import nnue
    core.load_net(nnue.Net.load(_probe_net()))
    core.set_ffa_tempo(False)
    try:
        b = start_board("classic", MODE_FFA)
        keys, out = [], []
        for step in range(7):
            legal = fast.gen_legal(b)
            if step < 4:
                m = next(x for x in legal
                         if PC_TYPE[b.sq[mv_from(x)]] == KNIGHT)
                out.append(m)
            else:
                back = out[step - 4]
                m = next(x for x in legal if mv_from(x) == mv_to(back)
                         and mv_to(x) == mv_from(back))
            keys.append(b.key)
            b.make(m)
        home = out[3]                   # Green's knight move back repeats
        back = next(x for x in fast.gen_legal(b) if mv_from(x) == mv_to(home)
                    and mv_to(x) == mv_from(home))
        got = []
        for points in ([0, 0, 0, 9], [9, 9, 9, 0], [5, 5, 5, 5]):
            b.points = list(points)
            child = b.copy()
            child.make(back)
            assert child.key == keys[0]
            row = []
            for on in (False, True):
                core.set_ffa_rep_points(on)
                core.clear_hash()
                row.append(core.search(b, 1, repetitions=keys).score)
            got.append(row)

        # With a seat out the payment decides. Yellow is out on 18 or 19 and
        # Green has 5: the 14 for three seats lift Green over 18, not over 19.
        paid = []
        for dead in (18, 19):
            b = start_board("classic", MODE_FFA)
            b.alive[YELLOW] = False
            b.points = [0, 0, dead, 5]
            b.recompute_key()
            keys, out = [], []
            for step in range(5):
                legal = fast.gen_legal(b)
                if step < 3:
                    m = next(x for x in legal
                             if PC_TYPE[b.sq[mv_from(x)]] == KNIGHT)
                    out.append(m)
                else:
                    back = out[step - 3]
                    m = next(x for x in legal if mv_from(x) == mv_to(back)
                             and mv_to(x) == mv_from(back))
                keys.append(b.key)
                b.make(m)
            core.clear_hash()
            paid.append(core.search(b, 1, repetitions=keys).score)
    finally:
        core.set_ffa_tempo(True)
        core.unload_net()
    check("the search pays three seats 14 for a repetition",
          paid[0] == 2500 > paid[1], "%r" % (paid,))
    # Depth 1 takes the best of Green's moves, so a repetition worth +2500
    # must be taken and one worth -2500 must not be.
    check("a leader takes the repetition and a trailer does not",
          got[0][1] == 2500 and got[1][1] == got[1][0]
          and got[1][1] > -2500, "%r" % (got,))


#: bench.py's per-position node counts with the default net and the default
#: toggles -- the signature every bit-exact commit quotes (127,474). Pinned
#: here so a dormant toggle that leaks into the default path fails the gate
#: rather than a reviewer's arithmetic. Was 597,933 (49806 / 189492 / 111487)
#: until SEE stopped letting a recapturing king be taken for free, then
#: 601,860 until FFALMP went default on (classic-24ply-ffa 190997 -> 14060),
#: then 424,923 until FFALMR did (14060 -> 3699), then 414,562 until RFP did
#: (every Teams position), then 178,350 until NullMove did, then 146,019
#: until LMP stopped pruning at nodes where every move so far loses to a mate
#: (modern-16ply 44674 -> 45766), then 147,111 until the FFA search took
#: mated seats out at once (classic-24ply-ffa 3699 -> 3772), then 147,184
#: until History and HistoryMalus did (every Teams position), then 127,502
#: until FFATempo did (classic-24ply-ffa 3772 -> 3744).
BENCH_PINS = [19501, 32593, 58496, 3744, 13140]

#: The pruning toggles built after the bench was pinned, each with the default
#: its A/B gave it. (name, setter, getter, which bench positions it must move:
#: "teams" or "ffa", default). None is exact except FFAKillers, which is
#: ordering only, and FFAMateAtOnce, which changes what the exact value is. Both
#: are checked against the oracle.
SEARCH_TOGGLES = (
    # CONFIRMED at fixed nodes and movetime 200 (docs/AB.md).
    ("NullMove", core.set_null_move, core.null_move_enabled, "teams", True),
    ("RFP", core.set_rfp, core.rfp_enabled, "teams", True),
    ("FFAKillers", core.set_ffa_killers, core.ffa_killers_enabled, "ffa", False),
    # CONFIRMED at fixed nodes and movetime 100 (docs/AB.md).
    ("FFALMR", core.set_ffa_lmr, core.ffa_lmr_enabled, "ffa", True),
    ("FFALMP", core.set_ffa_lmp, core.ffa_lmp_enabled, "ffa", True),
    # The rule itself (RULES.md 7); off is the search from before it. No A/B yet.
    ("FFAMateAtOnce", core.set_ffa_mate_at_once, core.ffa_mate_at_once_enabled,
     "ffa", True),
    ("FFAQuiesce", core.set_ffa_quiesce, core.ffa_quiesce_enabled, "ffa", False),
    # CONFIRMED at movetime 100 (docs/AB.md).
    ("FFATempo", core.set_ffa_tempo, core.ffa_tempo_enabled, "ffa", True),
)


#: Teams positions where LMP used to return a mate that is not on the board
#: (net-v5, the depth where it showed): the parrying quiet sat in the pruned
#: tail. Both came from real games.
LMP_FALSE_MATES = (
    (4, "Y-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-6,yR,1,yK,yN,4/5,yP,2,yP,5/"
        "3,bP,10/10,yR,1,gP,1/1,bK,7,yP,4/9,gP,4/4,bP,7,gP,gR/10,gP,2,gK/"
        "10,rB,3/11,gN,gP,1/3,gR,10/4,rP,2,rP,6/5,rP,rP,2,rP,4/"
        "4,rR,1,rK,3,rR,3"),
    (3, "B-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-1-3,yR,yN,yB,yK,2,yN,yR,3/"
        "8,yP,1,yP,3/6,yP,yP,6/bR,1,bP,yP,yP,7,gP,1/3,bP,7,gP,2/bB,bP,10,gP,1/"
        "yQ,bK,1,bP,9,gR/1,yB,bP,bN,6,gP,2,gK/1,rR,9,gB,gP,1/2,bP,8,gP,gP,gR/"
        "6,rP,1,gN,rP,gN,3/14/3,rP,2,rK,rP,rP,1,rP,3/8,rB,5"),
)


#: The same in FFA: with net-ffa2 the root won by force at depths 3 and 4 of a
#: position it does not win. The sign for a seat that is not the root has no
#: such position; none was found.
FFA_LMP_FALSE_MATE = (
    "B-1,0,1,0-0,0,0,0-0,0,0,0-26,73,6,56-0-3,dyR,1,dyK,3,dyN,dyR,3/3,gB,10/14/"
    "8,gN,5/9,gP,4/bK,5,bN,7/14/2,bP,6,gP,1,gN,2/1,dyQ,5,bR,6/14/14/14/"
    "3,drP,4,gK,5/4,drK,9")


def test_search_toggles():
    section("search toggles (each at the default its A/B gave it)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    import bench
    import uci
    from tetrarch import nnue

    for name, _s, getter, _m, default in SEARCH_TOGGLES:
        check("%s default %s" % (name, "on" if default else "off"),
              getter() == default)

    def bench_counts():
        out = []
        for label, mode, fen in bench.POSITIONS:
            b = Board.from_fen4(fen, mode)
            core.clear_hash()
            out.append(core.search(b, 7 + bench.DEPTH_DELTA.get(label, 0)).nodes)
        return out

    core.load_net(nnue.Net.load(uci.DEFAULT_NET))
    try:
        base = bench_counts()
        check("the bench signature is the pinned one at the defaults",
              base == BENCH_PINS, "%s (%d)" % (base, sum(base)))
        modes = [mode for _l, mode, _f in bench.POSITIONS]
        for name, setter, _g, where, default in SEARCH_TOGGLES:
            setter(not default)
            on = bench_counts()
            setter(default)
            back = bench_counts()
            want = MODE_FFA if where == "ffa" else MODE_TEAMS
            moved_own = any(a != b_ for a, b_, m in zip(on, base, modes)
                            if m == want)
            moved_other = any(a != b_ for a, b_, m in zip(on, base, modes)
                              if m != want)
            # A toggle wired to nothing passes every other check and turns
            # its A/B into a null self-test.
            check("%s reaches the %s search" % (name, where), moved_own,
                  "%d -> %d nodes" % (sum(base), sum(on)))
            check("%s leaves the other mode's tree alone" % name,
                  not moved_other)
            check("%s back at its default restores the signature" % name,
                  back == BENCH_PINS, str(back))
        false = []
        for depth, fen in LMP_FALSE_MATES:
            b = Board.from_fen4(fen, MODE_TEAMS)
            core.clear_hash()
            score = core.search(b, depth).score
            if abs(score) >= 29900:
                false.append((depth, score))
        core.load_net(nnue.Net.load(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "nets",
            "net-ffa2.nnue")))
        b = Board.from_fen4(FFA_LMP_FALSE_MATE, MODE_FFA)
        for depth in (3, 4):
            core.clear_hash()
            score = core.search(b, depth).score
            if abs(score) >= 29900:
                false.append(("ffa", depth, score))
        check("LMP does not return a mate that a pruned move avoids",
              not false, str(false))
    finally:
        core.unload_net()

    # The Teams prunings return early on a bound; they must never INVENT a
    # mate. A pass proves a bound, not a mate -- the line behind it is not
    # playable -- so a mate score out of the null search is clamped to beta.
    rng = random.Random(4471)
    invented = {"NullMove": 0, "RFP": 0}
    setters = {"NullMove": core.set_null_move, "RFP": core.set_rfp}
    compared = 0
    for _ in range(300):
        b = random_position(rng)
        if b.mode != MODE_TEAMS or not all(b.alive) or not fast.gen_legal(b):
            continue
        compared += 1
        was = {name: on() for name, on in (("NullMove", core.null_move_enabled),
                                           ("RFP", core.rfp_enabled))}
        for setter in setters.values():
            setter(False)
        core.clear_hash()
        plain = core.search(b, 5).score
        # Each toggle is judged on its own score. Until 22.12.2026 only the
        # last one's was read, so NullMove was never checked here.
        for name, setter in setters.items():
            setter(True)
            core.clear_hash()
            got = core.search(b, 5).score
            setter(False)
            if abs(got) >= 29900 and abs(plain) < 29900:
                invented[name] += 1
        for name, setter in setters.items():
            setter(was[name])
    for name, n in invented.items():
        check("%s never invents a mate" % name, n == 0,
              "%d of %d positions" % (n, compared))

    # FFA LMP drops moves; with the legal >= 1 guard a seat that has a move
    # is never eliminated by the pruning, so neither a win nor a loss appears
    # that the unpruned search does not see.
    rng = random.Random(4472)
    invented = compared = 0
    for _ in range(200):
        b = random_position(rng)
        if b.mode != MODE_FFA or not fast.gen_legal(b) or sum(b.alive) < 2:
            continue
        compared += 1
        was = (core.ffa_lmp_enabled(), core.ffa_lmr_enabled())
        core.set_ffa_lmp(False)
        core.set_ffa_lmr(False)
        core.clear_hash()
        plain = core.search(b, 4).score
        core.set_ffa_lmp(True)
        core.set_ffa_lmr(True)
        core.clear_hash()
        got = core.search(b, 4).score
        core.set_ffa_lmp(was[0])
        core.set_ffa_lmr(was[1])
        if abs(got) >= 29900 and abs(plain) < 29900:
            invented += 1
    check("FFA LMP and LMR never invent a win or an elimination",
          invented == 0, "%d of %d positions" % (invented, compared))
    check("and the FFA sample was not empty", compared > 10, str(compared))

    # Killers only reorder, so the paranoid value must not move at all.
    core.set_ffa_killers(True)
    bad = tested = 0
    try:
        with ffa_exact():
            for index in range(40):
                rng = random.Random(9000 + index)
                b = _sparse_ffa(rng)
                if not fast.gen_legal(b):
                    continue
                for depth in (1, 2, 3):
                    core.clear_hash()
                    got = core.search(b, depth).score
                    if got != search.reference_paranoid(b.copy(), b.turn,
                                                        depth):
                        bad += 1
                    tested += 1
    finally:
        core.set_ffa_killers(False)
    check("FFA killers leave the paranoid value exact", bad == 0,
          "%d of %d comparisons" % (bad, tested))


def _sparse_ffa(rng):
    """Like _sparse_teams but FFA, and thin enough that seats really do run
    out of moves -- the elimination branch is the whole point of the FFA
    search and a crowded board never reaches it."""
    b = Board(MODE_FFA)
    free = list(SQUARES)
    rng.shuffle(free)
    for color in range(4):
        b.sq[free.pop()] = make_piece(color, KING)
        for _ in range(rng.randrange(0, 2)):
            ptype = rng.choice((KNIGHT, BISHOP, ROOK, QUEEN))
            b.sq[free.pop()] = make_piece(color, ptype)
    b.turn = rng.randrange(4)
    b.find_kings()
    b.recompute_key()
    return b


def _mating_ffa(rng):
    """FFA with every king on an edge and two or three heavy pieces a seat, so
    that many moves mate somebody. No seat is mated yet and the mover can move."""
    edge = [q for q in SQUARES if 0 in (file_of(q), rank_of(q))
            or 13 in (file_of(q), rank_of(q))]
    while True:
        b = Board(MODE_FFA)
        kings = rng.sample(edge, 4)
        free = [q for q in SQUARES if q not in kings]
        rng.shuffle(free)
        for color in range(4):
            b.sq[kings[color]] = make_piece(color, KING)
            for _ in range(rng.choice((2, 3))):
                b.sq[free.pop()] = make_piece(color, rng.choice((ROOK, QUEEN)))
            for _ in range(2):
                b.sq[free.pop()] = make_piece(color, PAWN)
        b.turn = rng.randrange(4)
        b.find_kings()
        b.recompute_key()
        if not any(fast.in_check(b, s) for s in range(4)) and fast.has_legal(b):
            return b


def _mating_move(b, rng):
    """A legal move that mates a seat, out of turn if there is one, else any."""
    legal = fast.gen_legal(b)
    rng.shuffle(legal)
    second = None
    for m in legal:
        u = b.make(m)
        out = game.next_out(b)
        early = out is not None and out[1] == "checkmate" and out[0] != b.turn
        if out is not None and out[1] == "checkmate" and second is None:
            second = m
        b.unmake(m, u)
        if early:
            return m
    return legal[0] if second is None else second


def _probe_net():
    """Any shipped net; the comparison does not care which, only that the
    quantised path is the one being evaluated."""
    here = os.path.dirname(os.path.abspath(__file__))
    names = sorted(n for n in os.listdir(os.path.join(here, "nets"))
                   if n.endswith(".nnue"))
    return os.path.join(here, "nets", names[-1])


class _TooBig(Exception):
    pass


def _bounded_reference(b, depth, most, root=None, ply=0):
    """reference_paranoid, or None once it has asked for `most` evaluations.
    With FFAQuiesce it follows every capture, and on some boards that does not
    end in any useful time."""
    real, asked = search._eval_for, [0]

    def counted(board, persp):
        asked[0] += 1
        if asked[0] > most:
            raise _TooBig()
        return real(board, persp)

    search._eval_for = counted
    try:
        return search.reference_paranoid(b, b.turn if root is None else root,
                                         depth, ply,
                                         game.claimant(b) is not None)
    except _TooBig:
        return None
    finally:
        search._eval_for = real


def _paranoid_job(index):
    """One seeded sparse FFA position against the unpruned paranoid oracle.

    The FFA path shares none of the Teams heuristics -- no killers, no LMR,
    no LMP, no SEE pruning, no quiescence except through its own FFA*
    toggles; the inexact ones (FFALMP, FFALMR: default on) are off here,
    like INEXACT_TOGGLES for the Teams oracle, so a promoted one cannot
    blind this comparison.

    Half the sample runs with a net loaded. That half is the only thing that
    exercises the incremental accumulator being READ from a perspective that
    is not the seat to move, which is new in FFA and cannot happen in Teams:
    the oracle evaluates fresh copies, so a stale accumulator shows up here as
    a disagreement and nowhere else.
    """
    from tetrarch import nnue
    if index % 2:
        core.load_net(nnue.Net.load(_probe_net()))
    else:
        core.unload_net()
    rng = random.Random(9000 + index)
    # Every fifth board is full of mates; depth 3 costs the oracle too much
    # there, and a mate shows at depth 1.
    heavy = index % 5 == 0
    b = _mating_ffa(rng) if heavy else _sparse_ffa(rng)
    if not fast.gen_legal(b):
        return (0, 0, 0, 0, 0)
    restore = [(setter, getter()) for _n, setter, getter in FFA_INEXACT_TOGGLES]
    for _n, setter, _g in FFA_INEXACT_TOGGLES:
        setter(False)
    tested = bad = elim = acc_bad = 0
    # A quarter runs on the old mate rule, so both sides of the toggle are held.
    core.set_ffa_mate_at_once(index % 8 < 6)
    core.set_ffa_quiesce(index % 3 == 0)
    core.set_ffa_tempo(index % 4 == 1)      # with a net, or it does nothing
    for depth in (1, 2) if heavy else (1, 2, 3):
        core.clear_hash()
        got = core.search(b, depth).score
        # The FFA search queues accumulator deltas for the root seat alone,
        # so the other three must come out of it still describing the root
        # board. The oracle cannot see them -- it only reads the root seat's
        # -- and the next search from another seat would. Checked before the
        # oracle runs, because the oracle's own evaluations move it. Twice:
        # the first search enters on a stale accumulator and refreshes at the
        # root, the second enters on the one the first handed back.
        if index % 2:
            for _again in range(2):
                if _again:
                    core.search(b, depth)
                if core.nnue_acc_matches(b) is not True:
                    acc_bad += 1
        want = _bounded_reference(b.copy(), depth,
                                  400 if index % 3 == 0 else 10 ** 9)
        if want is None:
            break
        if got != want:
            bad += 1
        tested += 1
    core.set_ffa_mate_at_once(True)
    core.set_ffa_quiesce(False)
    core.set_ffa_tempo(True)
    for setter, was in restore:
        setter(was)
    # Did any line in this position actually eliminate somebody? Counted so
    # the section can prove it exercised the branch rather than assume it.
    elim = 1 if _has_elimination(b.copy(), 2) else 0
    early = 1 if _has_early_mate(b.copy(), 1 if heavy else 2) else 0
    return (tested, bad, elim, acc_bad, early)


def _has_early_mate(b, depth):
    """Does a line of `depth` plies mate a seat that is not next to move?"""
    out = game.next_out(b)
    if out is not None and out[0] != b.turn:
        return True
    if depth <= 0 or out is not None:
        return False
    for m in fast.gen_legal(b):
        u = b.make(m)
        hit = _has_early_mate(b, depth - 1)
        b.unmake(m, u)
        if hit:
            return True
    return False


def _has_elimination(b, depth):
    if depth <= 0:
        return False
    legal = fast.gen_legal(b)
    if not legal:
        return True
    for m in legal:
        u = b.make(m)
        hit = _has_elimination(b, depth - 1)
        b.unmake(m, u)
        if hit:
            return True
    return False


def _en_passant_board(rng):
    """Red has just moved a pawn two squares and that checks Yellow, who may
    take it en passant. Red is to move, so a pass of Red ends that chance."""
    while True:
        b = Board(MODE_FFA)
        start = rng.choice([q for q in SQUARES
                            if rank_of(q) == 1 and 3 <= file_of(q) <= 10])
        landed = start + 32
        king, pawn = landed + 16 + rng.choice((-1, 1)), landed + rng.choice((-1, 1))
        b.sq[start] = make_piece(RED, PAWN)
        b.sq[king], b.sq[pawn] = make_piece(YELLOW, KING), make_piece(YELLOW, PAWN)
        free = [q for q in SQUARES if not b.sq[q] and q not in (start + 16, landed)]
        rng.shuffle(free)
        for c in (RED, BLUE, GREEN):
            b.sq[free.pop()] = make_piece(c, KING)
            for _ in range(rng.randrange(1, 4)):
                b.sq[free.pop()] = make_piece(c, rng.choice((QUEEN, ROOK)))
        b.turn = RED
        b.find_kings()
        b.recompute_key()
        if any(fast.in_check(b, c) for c in (RED, BLUE, GREEN)):
            continue
        for m in fast.gen_legal(b):
            if m & 255 == start and mv_to(m) == landed:
                b.make(m)
                b.fallen = -1
                b.turn = RED
                b.recompute_key()
                return b


def _leaf_job(index):
    """Depth 0 of the FFA search with FFAQuiesce on: many small comparisons, on
    boards with exchanges, kings that can be taken, dead seats and en passant.
    Returns (compared, wrong, moved by quiescence, a king was there to take, a
    pass that mates)."""
    from tetrarch import nnue
    if index % 2:
        core.load_net(nnue.Net.load(_probe_net()))
    else:
        core.unload_net()
    rng = random.Random(41000 + index)
    restore = [(setter, getter()) for _n, setter, getter in FFA_INEXACT_TOGGLES]
    for _n, setter, _g in FFA_INEXACT_TOGGLES:
        setter(False)
    core.set_ffa_mate_at_once(index % 8 < 6)
    core.set_ffa_quiesce(True)
    core.set_ffa_tempo(index % 4 > 1)       # with a net and without
    compared = moved = kings = passes = 0
    wrong = []
    try:
        for number in range(60):
            kind = number % 4
            b = (_sparse_ffa(rng) if kind == 0 else
                 _mating_ffa(rng) if kind == 1 else
                 _king_shot_board(rng, MODE_FFA) if kind == 2 else
                 _en_passant_board(rng))
            before = (b.turn + 3) % 4
            if b.alive[before] and b.kings[before] >= 0 \
                    and fast.in_check(b, before):
                continue                    # it cannot just have moved
            for root in range(4):
                if not b.alive[root]:
                    continue
                want = _bounded_reference(b.copy(), 0, 300, root, 1)
                if want is None:
                    continue
                got = core.ffa_leaf(b, root)
                compared += 1
                moved += want != search._ffa_leaf_eval(b, root)
                kings += kind == 2 and root == b.turn
                if b.ep[b.turn] and game.next_out(b) is None:
                    after = b.copy()
                    after.turn, after.ep[b.turn] = (b.turn + 1) % 4, None
                    after.recompute_key()
                    passes += game.next_out(after) is not None
                if got != want:
                    wrong.append("%d, want %d, root %d: %s"
                                 % (got, want, root, b.to_fen4()))
    finally:
        core.set_ffa_quiesce(False)
        core.set_ffa_tempo(True)
        core.set_ffa_mate_at_once(True)
        for setter, was in restore:
            setter(was)
    return compared, wrong, moved, kings, passes


def test_ffa_quiesce(workers=1):
    section("FFA quiescence against the reference")
    if not HAVE_C:
        return
    results = pool_map(_leaf_job, list(range(48)), workers)
    core.unload_net()
    compared, moved, kings, passes = (sum(r[i] for r in results)
                                      for i in (0, 2, 3, 4))
    wrong = [w for r in results for w in r[1]]
    check("depth 0 with captures below it agrees with the reference",
          not wrong and compared > 3000 and moved > 800 and kings > 200
          and passes > 10,
          "%d compared, %d not the evaluation, %d with a king to take, %d where "
          "a pass mates; %d wrong %r"
          % (compared, moved, kings, passes, len(wrong), wrong[:1]))

    # FFATempo's values written out: the comparison above cannot see a mistake that
    # both sides make. By live seats and opponents who still move before the root.
    from tetrarch import nnue
    want = {(2, 0): 0, (2, 1): -15, (3, 0): 0, (3, 1): -15, (3, 2): -30,
            (4, 0): 0, (4, 1): -45, (4, 2): -70, (4, 3): -115}
    seen, wrong, rng = {}, [], random.Random(7)
    core.load_net(nnue.Net.load(_probe_net()))
    try:
        for number in range(300):
            b = _sparse_ffa(rng)
            for seat in rng.sample(range(4), number % 3):
                if seat != b.turn:
                    b.eliminate(seat)
            if game.next_out(b) is not None:
                continue                        # that seat leaves at once
            for root in range(4):
                if not b.alive[root]:
                    continue
                core.set_ffa_tempo(False)
                off = core.ffa_leaf(b, root)
                if off != search._eval_for(b, root):
                    continue                    # a mate or a claim, not a leaf
                core.set_ffa_tempo(True)
                on = core.ffa_leaf(b, root)
                core.set_ffa_tempo(False)
                waiting, seat = 0, b.turn
                while seat != root:
                    waiting += b.alive[seat]
                    seat = (seat + 1) % 4
                key = (sum(b.alive), waiting)
                seen[key] = seen.get(key, 0) + 1
                if on - off != want[key]:
                    wrong.append((key, on - off))
    finally:
        core.set_ffa_tempo(True)
        core.unload_net()
    check("FFATempo adds its value for the live seats and who still moves",
          not wrong and set(seen) == set(want),
          "%s, %d wrong %r" % (sorted(seen.items()), len(wrong), wrong[:2]))

    # The root takes a king below depth 0 and that mates the next seat. Rare
    # enough that the boards above have none.
    wrong, asked = [], 0
    core.set_ffa_quiesce(True)
    try:
        with ffa_exact():
            for b, _m in _fallen_boards(40):
                before = (b.turn + 3) % 4
                if b.alive[before] and fast.in_check(b, before):
                    continue                # it cannot just have moved
                want = _bounded_reference(b.copy(), 0, 2000, b.turn, 1)
                if want is None:
                    continue
                asked += 1
                got = core.ffa_leaf(b, b.turn)
                if got != want:
                    wrong.append("%d, want %d: %s" % (got, want, b.to_fen4()))
    finally:
        core.set_ffa_quiesce(False)
    check("and where the king it takes mates the next seat",
          not wrong and asked >= 4, "%d boards, %d wrong %r"
          % (asked, len(wrong), wrong[:1]))


def test_ffa_search(workers=1):
    section("FFA paranoid search (7)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return

    # The oracle reproduces the leaf eval through the C core, so both sides
    # have to agree on which eval that is.
    core.unload_net()

    # The move actually has to be playable. A paranoid search that returns a
    # pseudo-legal move loses the game on the server, not in a test.
    for setup in SETUPS:
        b = start_board(setup)
        b.mode = MODE_FFA
        b.recompute_key()
        legal = set(fast.gen_legal(b))
        ok = True
        for depth in (1, 2, 3, 4):
            core.clear_hash()
            if core.search(b, depth).best not in legal:
                ok = False
        check("%s: FFA best move is legal at depths 1-4" % setup, ok)

    # Teams is negamax and FFA is paranoid; the two share the node loop only
    # by accident if this ever agrees.
    b = start_board("classic")
    core.clear_hash()
    teams = core.search(b, 4).score
    b2 = b.copy()
    b2.mode = MODE_FFA
    b2.recompute_key()
    core.clear_hash()
    ffa = core.search(b2, 4).score
    check("FFA start scores worse than Teams (three opponents, not one)",
          ffa < teams, "teams %+d, ffa %+d" % (teams, ffa))

    # One seat left alive ends the game, and the points say who won it: last
    # on points is a loss, ahead on points a win (RULES.md 7).
    b = start_board("classic")
    b.mode = MODE_FFA
    for seat in (BLUE, YELLOW, GREEN):
        b.alive[seat] = False
    b.turn = RED
    b.recompute_key()
    got = []
    for points in ([30, 20, 20, 20], [10, 20, 20, 20]):
        b.points = points
        core.clear_hash()
        got.append(core.search(b, 3).score)
    check("the last seat alive wins or loses by its points",
          got[0] > 20000 and got[1] < -20000, "%r" % (got,))

    # A dead seat is a legal FFA position, and search.py must not reject it.
    b = start_board("classic")
    b.mode = MODE_FFA
    b.alive[YELLOW] = False
    b.turn = RED
    b.recompute_key()
    try:
        r = search.search(b, search.Limits(depth=2))
        check("search.py accepts an FFA position with a dead seat",
              r.best in set(fast.gen_legal(b)))
    except ValueError as exc:
        check("search.py accepts an FFA position with a dead seat", False,
              str(exc))

    # Teams keeps its invariant: it ends the moment a seat is mated, so a dead
    # seat there is a corrupt position and has to be refused, not searched.
    b = start_board("classic")
    b.alive[YELLOW] = False
    b.recompute_key()
    try:
        search.search(b, search.Limits(depth=1))
        check("search.py still refuses a dead seat in Teams", False)
    except ValueError:
        check("search.py still refuses a dead seat in Teams", True)

    results = pool_map(_paranoid_job, list(range(FFA_POSITIONS)), workers)
    core.unload_net()
    tested = sum(r[0] for r in results)
    bad = sum(r[1] for r in results)
    elim = sum(r[2] for r in results)
    check("paranoid matches the unpruned oracle over %d comparisons" % tested,
          bad == 0, "%d disagreements" % bad)
    check("the sample reaches the elimination branch", elim > 0,
          "%d of %d positions had a seat run out of moves"
          % (elim, FFA_POSITIONS))
    early = sum(r[4] for r in results)
    check("and mates out of turn", early >= 5,
          "%d of %d positions" % (early, FFA_POSITIONS))
    check("all four accumulators survive an FFA search with a net",
          sum(r[3] for r in results) == 0,
          "%d searches left a seat's accumulator stale"
          % sum(r[3] for r in results))

    # The FFA table must not hand back a score computed at another points
    # standing. The evaluation reads the standing -- nnue.extra_inputs feeds
    # three points differences -- so two boards alike on the squares but apart
    # on points are different questions. They shared a slot until the standing
    # went into the paranoid key, and a warm table answered the second from
    # the first.
    from tetrarch import nnue
    import uci
    core.load_net(nnue.Net.load(uci.DEFAULT_NET))
    try:
        b = start_board("classic")
        b.mode = MODE_FFA
        b.points = [0, 0, 0, 0]
        b.recompute_key()
        rich = b.copy()
        rich.points = [90, 0, 0, 0]
        rich.recompute_key()
        check("points move the FFA evaluation at all",
              core.evaluate(b) != core.evaluate(rich),
              "%d vs %d" % (core.evaluate(b), core.evaluate(rich)))
        check("and leave the repetition key alone",
              b.key == rich.key, "points must stay out of key itself")

        depth = 3
        core.clear_hash()
        alone = core.search(rich, depth).score
        core.clear_hash()
        core.search(b, depth)                   # fill the table at 0,0,0,0
        warm = core.search(rich, depth).score   # same squares, other standing
        check("a warm FFA table does not answer across a points standing",
              warm == alone, "%d warm vs %d from a cleared table" % (warm, alone))
    finally:
        core.unload_net()

    # Nor across roots. The paranoid key mixed the root in as zob_turn[root],
    # which cancels the zob_turn[turn] already in b->key whenever the root is
    # to move, so Red's root-to-move nodes and Blue's shared keys. Searching a
    # placement for Red and then the same squares with Blue to move gave Blue
    # Red's scores at ply 4 (modern depth 5: -8488 warm, -8500 cold). The
    # table always replaces, so with no cross-root hit the warm search is the
    # cold one exactly: score, move AND nodes.
    red = start_board("modern", MODE_FFA)
    blue = red.copy()
    blue.turn = BLUE
    blue.recompute_key()
    core.clear_hash()
    cold = core.search(blue, 5)
    core.clear_hash()
    core.search(red, 5)
    warm = core.search(blue, 5)
    check("a warm FFA table does not answer for another root",
          (warm.score, warm.best, warm.nodes)
          == (cold.score, cold.best, cold.nodes),
          "warm %d/%d nodes, cold %d/%d" % (warm.score, warm.nodes,
                                            cold.score, cold.nodes))


def test_net_bundle():
    section("per-setup net bundle")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    import uci as uci_mod

    # The shipped manifest has to name only real setups, and every net it
    # names has to exist -- a typo here silently sends a setup to the fallback
    # net, which is exactly the mistake the bundle exists to prevent.
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "nets", "bundle.txt")
    check("nets/bundle.txt is present", os.path.exists(path))
    if not os.path.exists(path):
        return
    named, missing = {}, []
    with open(path) as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            # Two fields is the pre-FFA form and means Teams.
            mode, setup, name = (("teams",) + tuple(fields)) if len(fields) == 2 \
                else tuple(fields)
            named[(mode, setup)] = name
            full = os.path.join(os.path.dirname(path), name)
            if not os.path.exists(full):
                missing.append(name)
    check("it covers every Teams setup",
          {s for m, s in named if m == "teams"} == set(SETUPS),
          str(sorted(named)))
    # FFA is bundled too now. Without this a removed line sends FFA silently
    # back to the hand eval, which is the state net-ffa1 measured +67.35
    # against -- exactly the regression the manifest exists to catch.
    check("it covers every FFA setup",
          {s for m, s in named if m == "ffa"} == set(SETUPS),
          str(sorted(s for m, s in named if m == "ffa")))
    check("it names only known modes",
          all(m in MODE_NAMES for m, _s in named), str(sorted(named)))
    check("every net it names is on disk", not missing,
          "missing: %s" % sorted(set(missing)) if missing else "")

    # And the dispatch itself: selecting a setup must select its net, and a
    # setup the bundle does not name must fall back rather than fail.
    scratch = os.path.join(SCRATCH, "tetrarch_bundle_test.txt")
    nets_dir = os.path.dirname(path)
    # Absolute, because load_bundle resolves a relative name against the
    # manifest's own directory and this manifest lives in the temp dir.
    with open(scratch, "w") as handle:
        handle.write("classic %s\nteams modern %s\nffa classic %s\n"
                     % (os.path.join(nets_dir, "net-v5.nnue"),
                        os.path.join(nets_dir, "net-v4.nnue"),
                        os.path.join(nets_dir, "net-v7.nnue")))
    engine = uci_mod.Engine()
    engine.bundle = uci_mod.load_bundle(scratch)
    engine.net = None
    picked = {}
    for setup in ("classic", "modern", "rg"):
        engine.setup = setup
        engine._use_net_for_setup()
        picked[setup] = os.path.basename(engine.net or "none")

    # The mode is half the key. Teams and FFA are different games -- the eval
    # sees a points race in one and never in the other -- so the same setup
    # has to be able to name a different net in each.
    engine.setup = "classic"
    engine.mode = MODE_FFA
    engine._use_net_for_setup()
    check("the net follows the MODE as well as the setup",
          os.path.basename(engine.net or "none") == "net-v7.nnue",
          os.path.basename(engine.net or "none"))

    # And with no FFA line at all, the hand eval -- NOT the default net, which
    # is a Teams net and would be the exact mistake the bundle exists to stop.
    engine.setup = "modern"
    engine._use_net_for_setup()
    check("an unbundled FFA setup plays the hand eval, not a Teams net",
          engine.net is None and not core.net_loaded(),
          "net %r, loaded %r" % (engine.net, core.net_loaded()))

    # An explicit Net outranks the bundle. match.py names a net per side and
    # prints it in the banner; a Setup or Mode that silently swapped it would
    # make every A/B report the wrong engine -- which has happened once here
    # already, from the other direction.
    engine.mode = MODE_TEAMS
    engine.cmd_setoption(["name", "Net", "value",
                          os.path.join(nets_dir, "net-v5.nnue")])
    engine.bundle = uci_mod.load_bundle(scratch)
    engine.setup = "modern"
    engine._use_net_for_setup()
    check("an explicit Net survives a later Setup",
          os.path.basename(engine.net or "none") == "net-v5.nnue",
          os.path.basename(engine.net or "none"))
    engine.mode = MODE_FFA
    engine._use_net_for_setup()
    check("an explicit Net survives a later Mode",
          os.path.basename(engine.net or "none") == "net-v5.nnue",
          os.path.basename(engine.net or "none"))
    engine.net_explicit = False
    engine.net = None
    engine.mode = MODE_TEAMS

    # Switching back must restore the Teams net rather than leave FFA's
    # decision in place for the rest of the session.
    engine.mode = MODE_TEAMS
    engine._use_net_for_setup()
    check("switching back to Teams reloads its net",
          os.path.basename(engine.net or "none") == "net-v4.nnue",
          os.path.basename(engine.net or "none"))
    os.remove(scratch)
    check("the net follows the setup",
          picked["classic"] == "net-v5.nnue"
          and picked["modern"] == "net-v4.nnue", str(picked))
    check("a setup the bundle omits falls back",
          picked["rg"] == os.path.basename(uci_mod.DEFAULT_NET), picked["rg"])

    # A failed load must not change what plays. It used to drop the bundle, so
    # the next switch to FFA found no net and played the hand eval.
    engine = uci_mod.Engine()
    engine.cmd_setoption(["name", "Net", "value", "nope.nnue"])
    engine.cmd_setoption(["name", "Mode", "value", "ffa"])
    check("a wrong net path leaves the bundle in place",
          os.path.basename(engine.net or "none")
          == os.path.basename(uci_mod.load_bundle(
              uci_mod.DEFAULT_BUNDLE)[(MODE_FFA, "classic")])
          and core.net_loaded(), str(engine.net))
    # And a bundle without a line for the current pair used to leave the
    # previous net playing.
    engine = uci_mod.Engine()
    engine.cmd_setoption(["name", "Mode", "value", "ffa"])
    before = core.net_loaded()
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "teams.txt"), "w") as fh:
            fh.write("classic %s\n" % os.path.join(nets_dir, "net-v5.nnue"))
        engine.cmd_setoption(["name", "Net", "value",
                              os.path.join(d, "teams.txt")])
    check("a bundle that does not name the setup unloads the old net",
          before and engine.net is None and not core.net_loaded(),
          str(engine.net))
    core.unload_net()


def test_net_versions():
    section("net format versions")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    from tetrarch import nnue as N

    check("the trainer writes version %d" % N.VERSION,
          N.VERSION == 2 and 1 in N.SUPPORTED_VERSIONS)

    # Every net in docs/AB.md is version 1 and must keep evaluating as it did:
    # its Elo was measured with the old extras handling, and relabelling it
    # would silently change the number those results refer to.
    olds = []
    for name in ("net-v0", "net-v1", "net-v2", "net-v4", "net-v5"):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "nets", name + ".nnue")
        if os.path.exists(path):
            olds.append((name, N.Net.load(path).version == 1))
    check_all("the shipped nets load as version 1", olds)

    # The two mirrors have to agree on a version 2 net as well, since the whole
    # defect was Python and C agreeing with each other while both disagreed
    # with the trainer.
    net = N.Net.load(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "nets", "net-v5.nnue"))
    v2 = N.Net(net.w1, net.b1, net.w2, net.b2, net.w3, net.b3, net.w4, net.b4,
               version=2)
    rng = random.Random(31)
    for label, candidate in (("version 1", net), ("version 2", v2)):
        core.load_net(candidate)
        bad = 0
        for _ in range(40):
            b = start_board(rng.choice(SETUPS))
            for _ in range(rng.randrange(0, 20)):
                moves = fast.gen_legal(b)
                if not moves:
                    break
                b.make(rng.choice(moves))
            if candidate.evaluate(b) != core.evaluate(b):
                bad += 1
        check("Python and C agree on a %s net" % label, bad == 0,
              "%d mismatches" % bad)

    # And the two versions must actually differ, or the fix does nothing.
    core.load_net(net)
    b = start_board("classic")
    one = core.evaluate(b)
    core.load_net(v2)
    two = core.evaluate(b)
    check("version 2 changes the evaluation", one != two,
          "%d vs %d" % (one, two))
    core.unload_net()


def test_repetition():
    section("repetition (10.2)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return

    # The search cannot be caught repeating by simply searching deeper: all
    # four seats have to move and return for a position to recur, so the
    # shallowest real repetition is eight plies down and costs more than this
    # file should spend. Instead the played-game history is the lever -- a key
    # injected there is indistinguishable, inside the search, from a position
    # that genuinely occurred, and it bites at ply 1.
    #
    # Where it is injected matters. The side to move is part of the key, so a
    # position can only recur a whole seat cycle back; the scan knows that and
    # strides four plies at a time. A key planted anywhere else is one the
    # search is right to ignore, so PAD puts it exactly four plies above the
    # node that must see it.
    core.set_hash(16)
    rng = random.Random(7)
    cases = []
    for _ in range(40):
        b = start_board("classic")
        for _ in range(rng.randrange(4, 20)):
            moves = list(fast.gen_legal(b))
            if not moves:
                break
            b.make(rng.choice(moves))
        if not list(fast.gen_legal(b)):
            continue
        b.halfmove = 40                      # a long reversible stretch
        core.clear_hash()
        plain = core.search(b, 4)
        if not plain.best:
            continue
        # A pawn move or a capture zeroes the clock, so no earlier position can
        # be reached across it. Only a quiet best move tests anything.
        if PC_TYPE[b.sq[mv_from(plain.best)]] == PAWN or b.sq[mv_to(plain.best)]:
            continue
        u = b.make(plain.best)
        child = b.key
        b.unmake(plain.best, u)
        # rep_root = len(history); the root sits at index len(history) and the
        # child at len(history) + 1, so a stride of four lands on index 1.
        history = [0, child, 0, 0]
        cases.append((b, plain, child, history))
        if len(cases) == 5:
            break

    check("found positions whose best move is quiet", len(cases) == 5,
          "got %d" % len(cases))

    drawn, unrelated, bounded, offcycle = [], [], [], []
    for b, plain, child, history in cases:
        name = move_str(plain.best)
        plainly = (plain.best, plain.score)

        core.clear_hash()
        seen = core.search(b, 4, repetitions=history)
        drawn.append((name, seen.best != plain.best or seen.score == 0))

        # A key on no path at all must leave the search untouched, or the check
        # above would pass for a search merely disturbed by any history.
        core.clear_hash()
        other = core.search(b, 4, repetitions=[0, child ^ 0x9E3779B97F4A7C15,
                                               0, 0])
        unrelated.append((name, (other.best, other.score) == plainly))

        # The real key one ply off the seat cycle is a position with a
        # different side to move, so it cannot be the same position.
        core.clear_hash()
        skew = core.search(b, 4, repetitions=[0, 0, child, 0])
        offcycle.append((name, (skew.best, skew.score) == plainly))

        # The same real key, now out of the clock's reach, must also do
        # nothing: that bound is what stops a repetition being seen across a
        # capture or a pawn move.
        b.halfmove = 0
        core.clear_hash()
        cut = core.search(b, 4, repetitions=history)
        b.halfmove = 40
        bounded.append((name, (cut.best, cut.score) == plainly))

    check_all("a repeated position scores the draw", drawn)
    check_all("a key on no path changes nothing", unrelated)
    check_all("a key off the seat cycle changes nothing", offcycle)
    check_all("the halfmove clock bounds the scan", bounded)

    # --- the FFA transposition table ---------------------------------------
    #
    # A table that returns wrong values still produces plausible node counts,
    # so the assertion is the oracle, not the count. What makes it need its own
    # checks is the KEY: a paranoid score is in the root seat's terms, so the
    # same board searched for a different root is a different question, and the
    # table is shared with Teams entries besides. The hash is deliberately NOT
    # cleared between these -- a stale entry answering is the failure mode.
    check("the FFA table is default on", core.ffa_tt_enabled())
    core.clear_hash()
    bad = tested = 0
    with ffa_exact():
        for i in range(24):
            pos = _sparse_ffa(random.Random(9000 + i))
            for seat in range(4):
                view = pos.copy()
                view.turn = seat
                view.recompute_key()
                if not fast.gen_legal(view):
                    continue
                for depth in (2, 3):
                    got = core.search(view, depth).score
                    want = search.reference_paranoid(view.copy(), seat, depth)
                    tested += 1
                    bad += got != want
            # A Teams search into the same table, so the two are proved not
            # to answer each other.
            core.search(start_board("classic"), 4)
    check("the table survives every root and both modes over %d searches"
          % tested, bad == 0, "%d disagreements" % bad)

    # And the toggle has to do something, or an A/B of it measures nothing.
    b = start_board("classic", MODE_FFA)
    core.clear_hash()
    on = core.search(b, 6).nodes
    core.set_ffa_tt(False)
    core.clear_hash()
    off = core.search(b, 6).nodes
    core.set_ffa_tt(True)
    check("the FFA table toggle changes the tree", on < off,
          "on %d nodes, off %d" % (on, off))

    # --- FFA (the paranoid search) -----------------------------------------
    #
    # Built rather than injected: a real eight-ply cycle exists here and is
    # cheap to reach, and it proves the whole chain -- the root writing its own
    # key, the scan striding the seat cycle, and the value returned.
    b = pgn4.start_board("classic", MODE_FFA)
    keys, out = [], []
    for _ in range(4):                   # one knight move per seat, out ...
        m = next(x for x in fast.gen_legal(b)
                 if PC_TYPE[b.sq[mv_from(x)]] == KNIGHT)
        keys.append(b.key)
        out.append(m)
        b.make(m)
    for m in out:                        # ... and each straight back
        rev = next((x for x in fast.gen_legal(b)
                    if mv_from(x) == mv_to(m) and mv_to(x) == mv_from(m)), None)
        if rev is None:
            break
        keys.append(b.key)
        b.make(rev)
    check("the FFA cycle returns to the start position",
          b.key == pgn4.start_board("classic", MODE_FFA).key
          and b.halfmove == 8, "halfmove %d" % b.halfmove)

    core.clear_hash()
    seen = core.search(b, 4, repetitions=keys)
    core.clear_hash()
    blind = core.search(b, 4, repetitions=())
    check("FFA repetition cuts the lines that walk back into it",
          seen.nodes < blind.nodes // 2,
          "%d nodes with history, %d without" % (seen.nodes, blind.nodes))

    # The value must NOT be zero. A paranoid score is one seat against three
    # and sits near -8600 here, so a Teams-style draw of 0 would read as an
    # enormous win and the engine would chase repetitions.
    check("an FFA repetition is not scored as a Teams draw",
          seen.score < -1000, "%+d" % seen.score)
    check("it is scored as the standing", abs(seen.score - blind.score) < 400,
          "with %+d, without %+d" % (seen.score, blind.score))

    # And with the detection off, the history must stop mattering -- otherwise
    # the toggle is not the thing being measured.
    was = core.rep_detect_enabled()
    core.set_rep_detect(False)
    core.clear_hash()
    off = core.search(b, 4, repetitions=keys)
    core.set_rep_detect(was)
    check("the FFA toggle really turns it off", off.nodes == blind.nodes,
          "%d vs %d" % (off.nodes, blind.nodes))


def test_see():
    section("static exchange evaluation")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return

    def pos(extra, turn=RED):
        b = Board()
        b.mode = MODE_TEAMS
        for c in range(4):
            b.alive[c] = True
        kings = {"h1": (RED, KING), "a8": (BLUE, KING),
                 "g14": (YELLOW, KING), "n7": (GREEN, KING)}
        for name, (col, typ) in dict(kings, **extra).items():
            sq = sq_from_name(name)
            b.sq[sq] = make_piece(col, typ)
            if typ == KING:
                b.kings[col] = sq
        b.turn = turn
        b.recompute_key()
        return b

    def see(b, token):
        move = [m for m in fast.gen_pseudo(b) if move_str(m) == token]
        return core.see(b, move[0]) if move else None

    # Hand-computed, because the point of SEE is a specific number and a
    # property test would pass on an implementation that always said zero.
    cases = [
        ("an undefended pawn is worth a pawn",
         {"g5": (RED, ROOK), "g9": (BLUE, PAWN)}, "g5g9", 100),
        ("rook takes pawn defended by a pawn",
         {"g5": (RED, ROOK), "g9": (BLUE, PAWN), "f10": (BLUE, PAWN)},
         "g5g9", -400),
        # The case the usual early-exit gets wrong: it answers -400 because it
        # stops before seeing that the second rook recaptures.
        ("...with a second rook behind it, the exchange runs out",
         {"g5": (RED, ROOK), "g9": (BLUE, PAWN), "f10": (BLUE, PAWN),
          "g2": (RED, ROOK)}, "g5g9", -300),
        ("queen for queen with a recapture is level",
         {"g5": (RED, QUEEN), "g9": (BLUE, QUEEN), "f10": (BLUE, PAWN)},
         "g5g9", 0),
        ("pawn takes knight",
         {"f8": (RED, PAWN), "g9": (BLUE, KNIGHT)}, "f8g9", 300),
    ]
    results = []
    for name, extra, token, want in cases:
        got = see(pos(extra), token)
        results.append((name, got == want))
    check_all("hand-computed exchanges", results)

    # A teammate defends too: Teams is what makes the two-player swap-off valid
    # at all, so a defender of the other seat on our team has to count.
    mate = pos({"g5": (RED, ROOK), "g9": (BLUE, PAWN), "f10": (BLUE, PAWN),
                "g12": (YELLOW, ROOK)})
    check("a teammate's defender counts", see(mate, "g5g9") == -300,
          str(see(mate, "g5g9")))

    # The king prices at 0 in the piece table, so the swap-off let the other
    # side take a recapturing king for nothing: rook takes a pawn only Blue's
    # king defends, a second rook behind, read -400 and SEEPrune dropped a
    # capture that wins a pawn. The king may not recapture onto a square that
    # is still attacked; with no rook behind it may, and the -400 stands.
    guarded = pos({"b9": (BLUE, PAWN), "e9": (RED, ROOK), "g9": (RED, ROOK)})
    alone = pos({"b9": (BLUE, PAWN), "e9": (RED, ROOK)})
    check("a king cannot recapture onto a square still attacked",
          (see(guarded, "e9b9"), see(alone, "e9b9")) == (100, -400),
          "guarded %s, alone %s" % (see(guarded, "e9b9"), see(alone, "e9b9")))

    # An en-passant capture onto an occupied skipped square takes BOTH the
    # occupant and the passing pawn (§5.5), and tt_make removes both. Pricing
    # only the pawn under-rates it by a whole piece, and SEEPrune -- default on,
    # pruning on the sign -- would discard a capture that wins material.
    ep = pos({"d6": (BLUE, PAWN), "c6": (GREEN, KNIGHT),
              "d5": (RED, PAWN)})
    ep.ep[BLUE] = (sq_from_name("c6"), sq_from_name("d6"))
    ep.recompute_key()
    moves = [m for m in fast.gen_pseudo(ep) if mv_flag(m) == F_EP]
    check("the double capture is generated at all", len(moves) == 1)
    if moves:
        check("SEE prices both pieces, not just the pawn",
              core.see(ep, moves[0]) == eval_hand.PIECE_VALUE[PAWN]
                                        + eval_hand.PIECE_VALUE[KNIGHT],
              str(core.see(ep, moves[0])))

    # Which of two equal recapturers goes first decides which x-ray opens
    # behind it, so the pick order is part of the answer: the first in
    # knights, pawns, rays in queen_dirs order, kings last, with a strict
    # `value <`. Found by sampling (13 in 534,683 SEE calls change when the
    # ray pick takes the last equal instead of the first; this is one of
    # them), and pinned because a rewrite that keeps the attackers but not
    # their order passes every hand case above.
    tie = Board.from_fen4(
        "R-0,0,0,0-1,1,0,1-1,1,0,1-0,0,0,0-1-"
        "3,yR,1,yB,yQ,1,yB,1,yR,3/3,yP,1,yP,yP,1,yK,1,yP,3/7,yP,yN,5/"
        "bR,2,bN,8,gP,gR/3,yP,6,rQ,3/yN,bP,10,gP,1/1,bN,1,bP,7,gP,gN,gQ/"
        "bK,2,bP,8,gP,gK/bB,bP,11,gB/1,bP,9,gP,1,gN/bR,2,bP,2,rP,rP,5,gR/"
        "4,rP,4,rP,gP,3/3,rP,1,rP,bQ,1,rP,1,rP,3/3,rR,1,rB,1,rK,rB,1,rR,3",
        MODE_TEAMS)
    check("equal recapturers are taken in scan order",
          see(tie, "k10m8") == -600, str(see(tie, "k10m8")))

    # FFA has no alternating swap-off, and returning a plausible number there
    # would be worse than refusing.
    ffa = pos({"g5": (RED, ROOK), "g9": (BLUE, PAWN)})
    ffa.mode = MODE_FFA
    ffa.recompute_key()
    check("FFA returns 0 rather than a number nobody should trust",
          core.see(ffa, [m for m in fast.gen_pseudo(ffa)
                         if move_str(m) == "g5g9"][0]) == 0)


def test_book():
    section("opening book (book.py)")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    import book as book_mod

    # Built rather than mocked: the point of a book is that every position in
    # it is playable and level, and only actually running the filter shows
    # whether it is. Small and shallow so it stays a second, not a minute.
    core.set_hash(16)
    band, depth = 60, 4
    jobs = [(i, 4242 + i, book_mod.setup_for(i, "all"), 8, depth, band,
             MODE_TEAMS) for i in range(160)]
    found = [c for c in (book_mod.candidate(j) for j in jobs) if c]
    check("the filter keeps something", len(found) >= 10,
          "%d of %d walks" % (len(found), len(jobs)))

    over = [s for _st, _f, _k, s in found if abs(s) > band]
    check("every position is inside the band", not over,
          "worst %d" % (max(map(abs, over)) if over else 0))

    # Walks may legitimately transpose, so distinctness is not the assertion.
    # What has to hold is that the key identifies the position: two walks that
    # reach the same board must share a key, or the dedup in main() keeps both
    # and the book quietly over-weights whatever is easy to reach.
    by_key = {}
    collide = differ = 0
    for _st, fen4, key, _s in found:
        if key in by_key:
            if by_key[key] == fen4:
                collide += 1
            else:
                differ += 1
        by_key[key] = fen4
    check("equal positions share a key, unequal ones do not", differ == 0,
          "%d walks, %d distinct, %d exact repeats" % (len(found), len(by_key), collide))

    # Round-robin has to stay even, because a book that drifts towards one
    # setup silently retrains the net on the setup it already knew.
    spread = {}
    for i in range(500):
        s = book_mod.setup_for(i, "all")
        spread[s] = spread.get(s, 0) + 1
    check("`all` spreads evenly over the setups",
          len(spread) == len(SETUPS) and max(spread.values()) - min(spread.values()) <= 1,
          str(spread))
    check("a single setup is left alone",
          {book_mod.setup_for(i, "rg") for i in range(20)} == {"rg"})

    # FFA filters something else entirely. A paranoid score sits near -8600 at
    # the start, so a Teams band would reject every position ever generated;
    # what is bounded is the SPREAD between the four seats, each searched as
    # though it were to move.
    ffa_band = 250
    jobs = [(i, 777 + i, "classic", 8, 3, ffa_band, MODE_FFA)
            for i in range(20)]
    ffa_found = [c for c in (book_mod.candidate(j) for j in jobs) if c]
    check("the FFA filter keeps something", len(ffa_found) >= 3,
          "%d of %d walks" % (len(ffa_found), len(jobs)))
    check("every FFA position is inside the spread band",
          all(0 <= s <= ffa_band for _st, _f, _k, s in ffa_found),
          "%r" % [s for _st, _f, _k, s in ffa_found])
    check("an FFA book position has every seat still in the game",
          all(all(Board.from_fen4(f, MODE_FFA).alive)
              for _st, f, _k, _s in ffa_found))

    # A Teams band applied to FFA would keep nothing, which is the failure the
    # per-mode default exists to prevent -- and the reason the two bands are
    # not one number.
    jobs = [(i, 777 + i, "classic", 8, 3, band, MODE_FFA) for i in range(8)]
    strict = [c for c in (book_mod.candidate(j) for j in jobs) if c]
    check("the per-mode band default is not cosmetic",
          book_mod.DEFAULT_BAND["ffa"] != book_mod.DEFAULT_BAND["teams"]
          and len(strict) < len(ffa_found),
          "%d kept at the Teams band" % len(strict))

    # The mode is written into the book and read back, so a book cannot be
    # fed to the wrong kind of run. Absent, it means Teams: books built before
    # FFA existed still mean what they meant.
    scratch = os.path.join(SCRATCH, "tetrarch_book_mode.txt")
    for written, expect in (("# mode ffa\n", "ffa"),
                            ("# mode teams\n", "teams"),
                            ("", "teams"),
                            ("# 8 plies, depth 6\n", "teams")):
        with open(scratch, "w") as fh:
            fh.write(written + "classic R-0,0,0,0-1,1,1,1-1,1,1,1-0,0,0,0-0-x\n")
        check("a book header of %r reads as %s"
              % (written.strip() or "nothing", expect),
              book_mod.mode_of(scratch) == expect, book_mod.mode_of(scratch))
    os.remove(scratch)

    # And the file round-trips, since both consumers read it back.
    path = os.path.join(SCRATCH, "tetrarch_book_selftest.txt")
    with open(path, "w") as handle:
        handle.write("# a comment\n\n")
        for st, fen4, _k, _s in found[:5]:
            handle.write("%s %s\n" % (st, fen4))
    rows = book_mod.load(path)
    check("the book file round-trips", len(rows) == 5
          and all(len(r) == 2 for r in rows))
    os.remove(path)


def test_split_generator():
    section("captures-only generation agrees with the full list")
    if not HAVE_C:
        return
    import ctypes
    lib = core.load()
    rng, bad, seen, special = random.Random(5), 0, 0, 0
    for _ in range(2000):
        b = random_position(rng)
        cb = core.to_c(b)
        bad += lib.tt_gen_split_disagreements(ctypes.byref(cb))
        moves = core.gen_pseudo(b)
        seen += len(moves)
        # flag 2 is en passant, bits 20-22 the promotion piece
        special += sum(1 for m in moves
                       if ((m >> 16) & 15) == 2 or (m >> 20) & 7)
    check("the split generator gives the same moves at the same places",
          bad == 0 and special > 0,
          "%d disagreements over %d moves, %d en passant or promotion"
          % (bad, seen, special))


def test_off_board_marker():
    section("a board without its off-board marker stops the engine")
    if not HAVE_C:
        return
    import subprocess
    # In a subprocess: the guard calls abort().
    code = ("import ctypes, sys\n"
            "from tetrarch import core\n"
            "from tetrarch.board import start_board\n"
            "cb = core.to_c(start_board())\n"
            "if sys.argv[1] == 'broken': cb.sq[0] = 0\n"
            "print(core.load().tt_perft(ctypes.byref(cb), 2))\n")
    root = os.path.dirname(os.path.abspath(__file__))
    ok, broken = (subprocess.run([sys.executable, "-c", code, arg], cwd=root,
                                 capture_output=True, text=True)
                  for arg in ("intact", "broken"))
    check("core.to_c writes the marker",
          ok.returncode == 0 and ok.stdout.strip() == "399",
          "exit %s, perft 2 = %s" % (ok.returncode, ok.stdout.strip()))
    check("a missing marker aborts and says why",
          broken.returncode != 0 and "off-board marker" in broken.stderr,
          "exit %s: %s" % (broken.returncode, broken.stderr.strip()[-90:]))
    # A malformed FEN can name an off-board en-passant target or victim. Offer
    # each one where a pawn of the side to move would take it.
    rng, bad, tried = random.Random(9), 0, [0, 0]
    off = [s for s in range(NSQ) if not VALID[s]]
    for _ in range(3000):
        b = random_position(rng)
        pawns = [s for s in SQUARES
                 if b.sq[s] and PC_TYPE[b.sq[s]] == PAWN]
        near = [s + d for s in pawns if PC_COLOR[b.sq[s]] == b.turn
                for d in (-17, -15, 15, 17) if 0 <= s + d < NSQ]
        theirs = [s for s in pawns if PC_COLOR[b.sq[s]] != b.turn
                  and PC_COLOR[b.sq[s]] < 4]
        for kind, targets in enumerate(([t for t in near if not VALID[t]],
                                        [t for t in near if VALID[t]])):
            if not targets or (kind == 0 and not theirs):
                continue
            b.ep = [None] * 4
            if kind == 0:
                victim = rng.choice(theirs)
                b.ep[PC_COLOR[b.sq[victim]]] = (rng.choice(targets), victim)
            else:
                b.ep = [(rng.choice(targets), rng.choice(off))] * 4
            tried[kind] += 1
            bad += sorted(core.gen_pseudo(b)) != sorted(fast.gen_pseudo(b))
    check("off-board en-passant squares are ignored, as in Python",
          bad == 0 and min(tried) > 100,
          "%d boards differ, %d with the target off the board and %d with "
          "the victim" % (bad, tried[0], tried[1]))


def test_eval_cache_net_change():
    section("the evaluation cache does not survive a net change")
    if not HAVE_C:
        return
    from tetrarch import nnue
    from tetrarch.search import search as run_search, Limits
    root = os.path.dirname(os.path.abspath(__file__))
    a, b = (nnue.Net.load(os.path.join(root, "nets", n))
            for n in ("net-v5.nnue", "net-v7.nnue"))

    def play(net):
        core.load_net(net)
        core.clear_hash()
        r = run_search(start_board(), Limits(nodes=20000))
        return r.nodes, r.score, r.best

    try:
        alone = play(b)
        other = play(a)
        after = play(b)
    finally:
        core.unload_net()
    check("a net searches the same after another net was loaded",
          after == alone and other != alone, "%s, then %s" % (alone, after))


def test_nnue():
    section("NNUE features and net format (Phase 4)")
    from tetrarch import nnue
    import numpy as np

    check("3840 features", nnue.NFEATURES == 3840, str(nnue.NFEATURES))
    indices = set()
    for persp in range(4):
        for color in range(4):
            for ptype in range(7):
                for sq in SQUARES:
                    f = nnue.feature_index(ptype, color, sq, persp)
                    if not 0 <= f < nnue.NFEATURES:
                        check("feature index in range", False, str(f))
                        return
                    indices.add(f)
    check("every feature index is reachable", len(indices) == nnue.NFEATURES,
          str(len(indices)))

    # A promoted queen indexes as a queen: same movement, and its 1-point value
    # is a points matter that reaches the net through the extra inputs (§8.1).
    check("a promoted queen indexes as a queen",
          nnue.feature_index(PQUEEN, RED, sq_from_name("h7"), 0)
          == nnue.feature_index(QUEEN, RED, sq_from_name("h7"), 0))

    # The whole point of one weight set for four seats: rotating the board by k
    # and looking from perspective k must give the identical feature set. This
    # is also where the 4x training augmentation comes from.
    rot = []
    for setup in SETUPS:
        b = start_board(setup)
        sets = [sorted(nnue.active_features(rotate(b, k), k)) for k in range(4)]
        rot.append((setup, all(s == sets[0] for s in sets) and len(sets[0]) == 64))
    check_all("one weight set serves all four seats", rot)

    rng = random.Random(31)
    bad = 0
    for _ in range(80):
        b = random_position(rng)
        sets = [sorted(nnue.active_features(rotate(b, k), k)) for k in range(4)]
        if any(s != sets[0] for s in sets):
            bad += 1
    check("rotation invariance holds on random positions", bad == 0,
          "%d positions" % bad)

    # Extra inputs: alive mask and points differentials, rotated to perspective.
    b = position({"h1": (RED, KING), "a8": (BLUE, KING), "g14": (YELLOW, KING),
                  "n7": (GREEN, KING)}, alive=(1, 1, 0, 1))
    b.points = [10, 4, 0, 1]
    check("extras carry the alive mask rotated",
          nnue.extra_inputs(b, 0)[:4] == [1, 1, 0, 1])
    check("extras rotate with the perspective",
          nnue.extra_inputs(b, 1)[:4] == [1, 0, 1, 1])
    check("extras carry points differentials",
          nnue.extra_inputs(b, 0)[4:] == [10 - 4, 10 - 0, 10 - 1])

    if HAVE_C:
        # The whole point of the C inference: it must agree with the reference
        # forward pass exactly, not approximately. Integer arithmetic
        # throughout, so "close" would mean a real bug.
        probe = nnue.Net.random(seed=4)
        core.load_net(probe)
        check("loading a net switches the C eval", core.net_loaded())
        rng = random.Random(41)
        bad = 0
        for _ in range(250):
            b = random_position(rng)
            if probe.evaluate(b) != core.evaluate(b):
                bad += 1
        check("C and Python NNUE eval agree bit for bit", bad == 0,
              "%d of 250 differ" % bad)

        # Swapping the eval must invalidate the table. Every stored score came
        # from the other evaluation function, and a stale probe would serve it
        # straight back -- which is silent, and would corrupt an A/B.
        core.set_hash(1)
        core.clear_hash()
        start = start_board("classic")
        core.search(start, 5)
        core.unload_net()
        hand_nodes = core.search(start, 5).nodes
        core.load_net(probe)
        core.unload_net()
        again = core.search(start, 5).nodes
        check("loading a net clears the transposition table",
              hand_nodes == again and hand_nodes > 1000,
              "%d then %d" % (hand_nodes, again))
        core.set_hash(core.DEFAULT_TT_MB)

        core.unload_net()
        check("unloading restores the hand eval",
              not core.net_loaded()
              and core.evaluate(start) == eval_hand.evaluate(start))

    net = nnue.Net.random(seed=1)
    path = os.path.join(SCRATCH, "selftest-net.nnue")
    net.save(path)
    back = nnue.Net.load(path)
    check("net round trips through the file format",
          all(np.array_equal(getattr(net, a), getattr(back, a))
              for a in ("w1", "b1", "w2", "b2", "w3", "b3", "w4", "b4")))
    check("net evaluation is an int",
          isinstance(net.evaluate(start_board("classic")), int))
    # Same position, four perspectives, one weight set: identical score.
    start = start_board("modern")
    scores = [net.evaluate(rotate(start, k), k) for k in range(4)]
    check("one weight set gives one score from all four seats",
          len(set(scores)) == 1, str(scores))

    # --- the incremental accumulator ------------------------------------
    #
    # The search maintains all four accumulators across make/unmake instead of
    # rebuilding them per evaluation. Neither perft nor the pinned node counts
    # can see a wrong accumulator: it changes evaluations, not the shape of
    # the tree. So it gets its own differential gate against a rebuild.
    #
    # The moves are driven through the C core, not the Python board, because
    # the incremental path only exists in C -- replaying in Python would test
    # the rebuild and report success.
    if HAVE_C:
        core.load_net(net)
        rng = random.Random(21)
        pairs = deep = 0
        bad_pair = bad_deep = 0
        for g in range(12):
            b = start_board(SETUPS[g % len(SETUPS)])
            cb = core.CBoard(b)
            cb.eval()                       # establishes the accumulator
            played = []
            for _ply in range(40):
                legal = cb.legal()
                if not legal:
                    break
                # Every legal move made and immediately unmade: this is what
                # catches a move type whose delta is wrong (castling moves two
                # pieces, en passant removes one that is not on the target).
                for m in legal:
                    cb.make(m)
                    if cb.acc_matches() is not True:
                        bad_pair += 1
                    cb.unmake(m)
                    if cb.acc_matches() is not True:
                        bad_pair += 1
                    pairs += 1
                m = rng.choice(legal)
                cb.make(m)
                played.append(m)
            # And a deep unwind, which is what catches an asymmetry that only
            # shows up once the stack is more than one move deep.
            for m in reversed(played):
                cb.unmake(m)
                if cb.acc_matches() is not True:
                    bad_deep += 1
                deep += 1
        check("incremental accumulator matches a rebuild, make/unmake",
              bad_pair == 0, "%d pairs" % pairs)
        check("and through a deep unwind", bad_deep == 0, "%d moves" % deep)
        core.unload_net()
    os.remove(path)


#: The example from the Wikibooks notation page -- real game output, and
#: the era when `classic` was the default. `Qa7-b8` and `Qn8-m8` only resolve
#: on classic, which is an independent check of §3.
WIKIBOOK_PGN4 = """[Variant "Teams"]
[Result "0-1"]
[Site "4-player-chess"]

1. d2-d4 .. b8-c8 .. k13-k11 .. m8-l8
2. d4-d5 .. b4-d4 .. k11-k10 .. Qn8-m8
3. e2-e4 .. Qa7-b8 .. g13-g12 .. Nn5-l6
"""


def test_resume():
    section("gen_data resume (dataset integrity)")
    import gen_data

    path = os.path.join(SCRATCH, "selftest-resume.jsonl")
    # Five games written, but indices up to 12 were attempted: dead openings
    # write no line, and interrupting a worker pool leaves dispatched games
    # unwritten. Counting lines would restart at 5 and regenerate 5..12.
    with open(path, "w") as fh:
        for i in (0, 1, 4, 9, 12):
            fh.write(json.dumps({"i": i, "moves": "a", "scores": [1],
                                 "result": 1.0}) + "\n")
    nxt, lines = gen_data.resume_index(path)
    check("resume starts past the highest index, not the line count",
          nxt == 13, "next=%d lines=%d" % (nxt, lines))
    check("and reports the games actually present", lines == 5, str(lines))

    with open(path, "a") as fh:
        fh.write('{"i": 13, "mov')            # interrupted mid-write
    nxt, lines = gen_data.resume_index(path)
    check("a truncated final line is not counted as a game",
          (nxt, lines) == (13, 5), "next=%d lines=%d" % (nxt, lines))

    # ...and must not swallow the next one. Appending straight after the
    # fragment glued the first resumed game onto it, so that game was written,
    # reported, and unreadable -- and the next resume skipped past its index.
    # Through main, at a game count already reached, so nothing is played.
    import subprocess
    root = os.path.dirname(os.path.abspath(__file__))
    subprocess.run([sys.executable, os.path.join(root, "gen_data.py"), "13",
                    "--out", path, "--resume"], cwd=root,
                   capture_output=True, timeout=120)
    with open(path, "a") as fh:
        fh.write(json.dumps({"i": 13, "moves": "a", "scores": [1],
                             "result": 1.0}) + "\n")
    nxt, lines = gen_data.resume_index(path)
    check("a game appended after a truncated line is still readable",
          (nxt, lines) == (14, 6), "next=%d lines=%d" % (nxt, lines))
    # A record that is whole but lost its newline is a game, not a fragment.
    with open(path, "a") as fh:
        fh.write(json.dumps({"i": 14, "moves": "a", "scores": [1],
                             "result": 1.0}))
    gen_data.seal_tail(path)
    with open(path, "a") as fh:
        fh.write(json.dumps({"i": 15, "moves": "a", "scores": [1],
                             "result": 1.0}) + "\n")
    nxt, lines = gen_data.resume_index(path)
    check("and a whole record missing only its newline is kept",
          (nxt, lines) == (16, 8), "next=%d lines=%d" % (nxt, lines))
    os.remove(path)


def test_pgn4_named_start():
    section("PGN4 named starts (import compatibility)")
    # A NAME goes into StartFen4, not a position, and handing that
    # to the FEN4 reader raised -- Tetrarch rejected genuine exported games.
    # The table below is read off its own exports for all five setups in both
    # modes; the code names the POSITION, so it does not vary with the mode.
    codes = {"4PCo": "classic", "4PCb": "by", "4PCn": "byg", "4PCrg": "rg"}
    rows = []
    for code, setup in codes.items():
        text = ('[StartFen4 "%s"]\n[Variant "Teams"]\n'
                '[RuleVariants "EnPassant"]\n[CurrentMove "0"]\n'
                '[TimeControl "2 | 10"]\n\n1. d2-d4\n' % code)
        try:
            got = pgn4.parse(text).start
            rows.append((code, got == start_board(setup)))
        except Exception as exc:                                # noqa: BLE001
            rows.append(("%s (%s)" % (code, exc), False))
    check_all("the standard start codes resolve", rows)

    # modern is the one setup it writes no tag for, being the live default.
    modern = ('[Variant "Teams"]\n[RuleVariants "EnPassant"]\n'
              '[CurrentMove "0"]\n\n1. d2-d4\n')
    check("no StartFen4 plus RuleVariants means modern",
          pgn4.parse(modern).start == start_board("modern"))
    # ...but a pre-2022 file has neither, and those were classic. The Wikibook
    # game below depends on it, which is why this is not simply "modern".
    old = '[Variant "Teams"]\n\n1. d2-d4\n'
    check("and a bare header still means classic",
          pgn4.parse(old).start == start_board("classic"))

    # An explicit position must beat any name lookup.
    fen = start_board("modern").to_fen4().replace("\n", "")
    check("an explicit FEN4 still takes precedence",
          pgn4.parse('[Variant "Teams"]\n[StartFen4 "%s"]\n\n1. d2-d4\n'
                     % fen).start.to_fen4()
          == start_board("modern").to_fen4())

    # And what we write matches a real export, so it loads elsewhere: every
    # setup and mode has to survive a round trip through our own reader.
    trips = []
    for mode in (MODE_TEAMS, MODE_FFA):
        for setup in SETUPS:
            board = start_board(setup, mode)
            back = pgn4.parse(pgn4.write(board, []))
            trips.append(("%s/%s" % (setup, "teams" if mode else "ffa"),
                          back.start == board))
    check_all("every setup round trips as a named start", trips)
    check("classic is written the standard way",
          '[StartFen4 "4PCo"]' in pgn4.write(start_board("classic"), []))
    check("modern is written with no StartFen4 at all",
          "StartFen4" not in pgn4.write(start_board("modern"), []))


def test_match_rotation():
    section("match.py seat rotation (A/B validity)")
    import match

    # The seat rotation only cancels bias if engine A ends up with each
    # ORIGINAL team twice. Rotating the board and the team assignment together
    # cancels nothing -- that shipped, and measured +36 Elo in a null self-test
    # with the same engine on both sides.
    def a_team_for(opening_seed, rotation):
        original_team = ((rotation >> 1) & 1) ^ (opening_seed & 1)
        return original_team ^ (rotation & 1)

    seen = {0: 0, 1: 0}
    for rotation in range(match.ROTATIONS):
        a_team = a_team_for(0, rotation)
        seats = [s for s in range(4) if (s & 1) == a_team]
        armies = sorted(((s - rotation) & 3) for s in seats)
        check("rotation %d gives A a whole team" % rotation,
              (armies[0] & 1) == (armies[1] & 1),
              "armies %s" % [SEAT_NAMES[c] for c in armies])
        seen[armies[0] & 1] += 1
    check("A plays each original team exactly twice",
          seen[0] == seen[1] == match.ROTATIONS // 2,
          "team0 %d, team1 %d" % (seen[0], seen[1]))

    # The four rotations cancel the army and the tempo, but ORIENTATION has to
    # cancel too, and it only does across a pair of openings: fixing which team
    # A holds at each rotation leaves [g(0)-g(180)] + [g(90)-g(270)] standing,
    # which is what the Teams null was reading at about -2.6 Elo against A.
    # Over any even opening count A must hold each original team at each
    # orientation equally often.
    grid = {}
    for opening_seed in range(2):
        for rotation in range(match.ROTATIONS):
            a_team = a_team_for(opening_seed, rotation)
            armies = sorted(((s - rotation) & 3)
                            for s in range(4) if (s & 1) == a_team)
            grid[(rotation, armies[0] & 1)] = grid.get((rotation, armies[0] & 1), 0) + 1
    check("orientation and team assignment are not aliased",
          len(grid) == 2 * match.ROTATIONS and set(grid.values()) == {1},
          "%d (orientation, original team) cells, counts %s"
          % (len(grid), sorted(set(grid.values()))))
    for rotation in range(match.ROTATIONS):
        check("orientation %d gives A each original team once over two openings"
              % (90 * rotation),
              grid.get((rotation, 0)) == grid.get((rotation, 1)) == 1)

    # And the four rotations must be four distinct games, or the sample is
    # half the size it claims.
    # A 180-degree rotation swaps R with Y and B with G. Both members of a
    # team are played by the same engine, but the turn order is R,B,Y,G, so
    # the army that moved first now moves third -- a different game, not a
    # relabelling.
    base = start_board("classic")
    fens = {rotate(base, k).to_fen4() for k in range(match.ROTATIONS)}
    check("even the symmetric start gives four distinct rotations",
          len(fens) == match.ROTATIONS, "%d distinct" % len(fens))
    played = base.copy()
    rng = random.Random(9)
    for _ in range(8):
        played.make(rng.choice(fast.gen_legal(played)))
    fens = {rotate(played, k).to_fen4() for k in range(match.ROTATIONS)}
    check("a real opening gives four distinct rotations",
          len(fens) == match.ROTATIONS, "%d distinct" % len(fens))


def test_uci_ffa_replay():
    section("uci.py FFA position replay")
    import uci

    # The move list does not encode eliminations, so the receiver has to apply
    # the same rule the sender did. Without it the engine's turn diverges from
    # the caller's at the first mate and every later search answers for the
    # wrong seat -- which showed up as `bestmove 0000` in 20 of 24 games of the
    # first FFA match run, not as an error.
    b = _sparse_ffa(random.Random(FFA_MATE_SEED))
    engine = uci.Engine()
    engine.mode = MODE_FFA
    engine.cmd_position(["fen4", b.to_fen4().replace("\n", "")])
    check("a position that arrives already mated is resolved on load",
          not all(engine.board.alive) and bool(fast.gen_legal(engine.board)),
          "alive %r" % (engine.board.alive,))

    # A replayed game has to land on the same turn and alive mask as the
    # sender's board. Seed 11 loses a seat at ply 434.
    ref = start_board("classic", MODE_FFA)
    rng = random.Random(11)
    tokens = []
    while all(ref.alive) and len(tokens) < 600:
        m = rng.choice(fast.gen_legal(ref))
        tokens.append(move_str(m))
        ref.make(m)
        game.resolve(ref)
    check("the sample really did lose a seat", not all(ref.alive),
          "%d plies" % len(tokens))

    engine = uci.Engine()
    engine.mode = MODE_FFA
    engine.cmd_position(["startpos", "classic", "moves"] + tokens)
    check("a replayed FFA game agrees on turn and alive mask",
          (engine.board.turn, list(engine.board.alive))
          == (ref.turn, list(ref.alive)),
          "engine (%r, %r) vs (%r, %r)"
          % (engine.board.turn, engine.board.alive, ref.turn, ref.alive))

    # Teams must not resolve anything: a dead seat there is a corrupt
    # position, not a state to play on from.
    engine = uci.Engine()
    engine.cmd_position(["startpos", "classic"])
    check("Teams still loads with every seat alive", all(engine.board.alive))


def test_ffa_data():
    section("FFA data generation and training")
    if not HAVE_C:
        check("C core is built", False, CORE_ERROR)
        return
    import gen_data
    import train as train_mod

    # Two short games rather than one: the record shape has to hold for a game
    # that finishes and one that is adjudicated, and 400 plies of FFA is slow.
    old_max = gen_data.MAX_PLIES
    gen_data.MAX_PLIES = 40
    try:
        records = [gen_data.play_one(
            (i, 500 + i, "classic", 4, 800, 8, None, MODE_FFA))
            for i in range(2)]
    finally:
        gen_data.MAX_PLIES = old_max
    records = [r for r in records if r]
    check("FFA self-play produces records", len(records) == 2,
          "%d of 2" % len(records))
    if not records:
        return

    for r in records:
        check("the record is labelled ffa", r.get("mode") == "ffa", repr(r.get("mode")))
        check("the result is a per-seat vector summing to 2",
              isinstance(r["result"], list) and len(r["result"]) == 4
              and abs(sum(r["result"]) - 2.0) < 1e-9, "%r" % (r["result"],))
        check("one score per move", len(r["scores"]) == len(r["moves"].split()),
              "%d scores, %d moves" % (len(r["scores"]), len(r["moves"].split())))

    # The trainer replays these games to build features. If it does not resolve
    # eliminations the replay drifts off the recorded game at the first mate --
    # the same bug uci.py had -- and every later position is mislabelled
    # silently rather than producing a visible bad move.
    scratch = os.path.join(SCRATCH, "tetrarch_ffa_data_test.jsonl")
    cache = os.path.join(SCRATCH, "tetrarch_ffa_cache_test.npz")
    with open(scratch, "w") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
    train_mod.build_cache(scratch, cache, quiet=True, workers=1)
    import numpy as np
    data = np.load(cache)
    check("the cache holds one position per recorded move",
          len(data["cp"]) == sum(len(r["scores"]) for r in records),
          "%d cached, %d recorded"
          % (len(data["cp"]), sum(len(r["scores"]) for r in records)))
    check("every cached result is one of the four thirds",
          set(np.round(data["result"] * 3).astype(int).tolist()) <= {0, 1, 2, 3},
          "%r" % sorted(set(data["result"].tolist())))

    # FFA cannot be augmented: a paranoid score is in the MOVER's terms and
    # does not convert to any other seat, so asking for it must be ignored
    # rather than quietly producing three mislabelled copies of every row.
    train_mod.build_cache(scratch, cache, quiet=True, workers=1, augment=True)
    augmented = np.load(cache)
    check("augment is ignored for FFA",
          len(augmented["cp"]) == len(data["cp"]),
          "%d vs %d" % (len(augmented["cp"]), len(data["cp"])))

    # A mixed file is refused. The two modes label differently, so a cache
    # built from both is not merely worse -- it is meaningless, and nothing
    # downstream would say so.
    with open(scratch, "w") as fh:
        fh.write(json.dumps(records[0]) + "\n")
        teams = dict(records[0])
        teams.pop("mode")
        teams["result"] = 0.5
        fh.write(json.dumps(teams) + "\n")
    try:
        train_mod.build_cache(scratch, cache, quiet=True, workers=1)
        check("a file mixing the two modes is refused", False)
    except ValueError as exc:
        check("a file mixing the two modes is refused", "mixes" in str(exc),
              str(exc))

    # A game that is there twice counts once: the split holds out whole games,
    # and a copy put 78% of generation 9's held-out games into training too.
    with open(scratch, "w") as fh:
        for r in (records[0], records[1], records[0]):
            fh.write(json.dumps(r) + "\n")
    built = train_mod.build_cache(scratch, cache, quiet=True, workers=1)
    check("a repeated game is cached once",
          len(set(built["game"].tolist())) == 2
          and len(built["cp"]) == sum(len(r["scores"]) for r in records[:2]),
          "%d games" % len(set(built["game"].tolist())))

    # The copies came from a book run longer than its book.
    import subprocess
    root = os.path.dirname(os.path.abspath(__file__))
    book = os.path.join(SCRATCH, "tetrarch_short_book.txt")
    out = os.path.join(SCRATCH, "tetrarch_short_book.jsonl")
    with open(book, "w") as fh:
        fh.write("# mode teams\n")
        for setup in SETUPS[:3]:
            fh.write("%s %s\n" % (setup, start_board(setup, MODE_TEAMS)
                                  .to_fen4().replace("\n", "")))

    def book_run(*extra):
        if os.path.exists(out):
            os.remove(out)
        run = subprocess.run([sys.executable, "gen_data.py", "--book", book,
                              "--nodes", "20", "--quiet", "--out", out]
                             + list(extra), cwd=root, capture_output=True,
                             text=True, timeout=120)
        return run.returncode, (open(out).read().splitlines()
                                if os.path.exists(out) else [])

    refused, _ = book_run("6")
    code, tail = book_run("2", "--book-start", "1")
    want = [start_board(s, MODE_TEAMS).to_fen4().replace("\n", "")
            for s in SETUPS[1:3]]
    check("a book run longer than its book is refused",
          refused == 2 and code == 0
          and [json.loads(t)["fen4"].replace("\n", "") for t in tail] == want,
          "exit %d; then exit %d, %d games" % (refused, code, len(tail)))

    # An existing cache is loaded whatever --data says, and --resume appended
    # games of any setup: both trained on something the command did not name.
    with open(scratch, "w") as fh:
        for r in records[:2]:
            fh.write(json.dumps(r) + "\n")
    train_mod.build_cache(scratch, cache, quiet=True, workers=1)

    def loads(*given):
        try:
            train_mod.load_cache(cache, *given)
            return True
        except SystemExit:
            return False

    same = loads(scratch), loads()
    other = [("--games", not loads(scratch, 1)),
             ("--augment", not loads(None, None, True))]
    with open(scratch, "a") as fh:
        fh.write(json.dumps(records[0]) + "\n")
    other.append(("--data", not loads(scratch)))
    check("a cache is used again for the same data", same == (True, True),
          repr(same))
    check_all("and refused for other data or settings", other)

    # Built with a cap, it stays valid when games are added behind the cap.
    capped = os.path.join(SCRATCH, "tetrarch_capped_cache.npz")
    train_mod.build_cache(scratch, capped, limit=1, quiet=True, workers=1)
    with open(scratch, "a") as fh:
        fh.write(json.dumps(records[1]) + "\n")
    cache, whole = capped, cache
    check("a cache of the first N games is checked against those N",
          (loads(scratch, 1), loads(scratch)) == (True, False))
    with np.load(capped) as data:
        arrays = dict(data)
    source = json.loads(train_mod.cache_source(train_mod.read_games(scratch),
                                               False))
    arrays["source"] = json.dumps(dict(source, games=None))
    np.savez(capped, **arrays)
    check("a cache of v11, which says None for all games, still loads",
          (loads(scratch), loads(scratch, 1), loads(None, 1))
          == (True, False, False))
    cache = whole
    os.remove(capped)

    code, _ = book_run("1")
    resume = [subprocess.run([sys.executable, "gen_data.py", "1", "--resume",
                              "--out", out, "--quiet", "--nodes", nodes]
                             + which, cwd=root, capture_output=True,
                             text=True, timeout=120)
              for nodes, which in (("20", ["--book", book]),
                                   ("30", ["--book", book]), ("20", []))]
    check("gen_data --resume refuses other settings",
          [r.returncode for r in resume] == [0, 2, 2]
          and "nodes was 20, now 30" in resume[1].stderr,
          repr([r.returncode for r in resume]))
    for path in (book, out, out + ".settings.json"):
        os.remove(path)

    # A truncated final line -- what a hard-killed gen_data run leaves, and
    # what --resume exists for -- reached json.loads inside the cache worker
    # unguarded and took the whole build down. It is skipped and counted.
    with open(scratch, "w") as fh:
        fh.write(json.dumps(records[0]) + "\n")
        fh.write(json.dumps(records[0])[:-40])
    try:
        built = train_mod.build_cache(scratch, cache, quiet=True, workers=1)
        want = len(records[0]["scores"])
        ok, why = (len(built["cp"]) == want,
                   "%d rows, expected %d" % (len(built["cp"]), want))
    except ValueError as exc:
        ok, why = False, repr(exc)
    check("a truncated line is skipped, not fatal to the cache build", ok, why)

    # One game is always held out, so a one-game cache left nothing to train
    # on -- and still ran every epoch and saved the untrained init as
    # net-best.nnue. Refused before the first epoch instead.
    import subprocess
    root = os.path.dirname(os.path.abspath(__file__))
    with open(scratch, "w") as fh:
        fh.write(json.dumps(records[0]) + "\n")
    os.remove(cache)
    with tempfile.TemporaryDirectory() as out_dir:
        run = subprocess.run(
            [sys.executable, os.path.join(root, "train.py"), "--data",
             scratch, "--cache", cache, "--out", out_dir, "--epochs", "1",
             "--quiet"], cwd=root, capture_output=True, text=True,
            timeout=300)
        check("a cache with no training rows is refused, not trained",
              run.returncode != 0 and "nothing left to train" in run.stderr
              and not os.path.exists(os.path.join(out_dir, "net-best.nnue")),
              (run.stderr.strip().splitlines() or ["exit %d"
                                                   % run.returncode])[-1])
    for path in (scratch, cache):
        if os.path.exists(path):
            os.remove(path)


#: Random FFA games that lose their first seat by a stalemate, by a mate on that
#: seat's own turn, and by a mate out of turn: (seed, plies until then).
FFA_EXIT_GAMES = {"S": (19, 527), "#": (21, 211), "early": (7, 123)}


def _random_ffa_game(want, more=9):
    """(start, moves, final board) of one FFA_EXIT_GAMES game, `more` plies past
    the elimination."""
    seed, plies = FFA_EXIT_GAMES[want]
    rng = random.Random(seed)
    b = start_board("classic", MODE_FFA)
    moves = []
    for ply in range(1, plies + more + 1):
        moves.append(rng.choice(fast.gen_legal(b)))
        b.make(moves[-1])
        out = game.next_out(b)
        if ply == plies:
            kind = None if out is None else "S" if out[1] == "stalemate" \
                else "#" if out[0] == b.turn else "early"
            assert kind == want, "FFA_EXIT_GAMES[%r] now gives %r" % (want, out)
        game.resolve(b)
    return start_board("classic", MODE_FFA), moves, b


def test_pgn4_ffa_elimination():
    section("PGN4 across an FFA elimination")
    from tetrarch import pgn4

    # A game that loses a seat, written and read back. Without the rule on both
    # sides every token after it is resolved from the wrong turn.
    start = start_board("classic", MODE_FFA)
    for want in ("S", "#", "early"):
        start, played, b = _random_ffa_game(want)
        text = pgn4.write(start, played, {"Event": "selftest"})
        tokens = pgn4.parse(text).tokens
        check("%s: write emits a token for a stalemate only" % want,
              tokens.count("S") == (want == "S") and "#" not in tokens,
              text[-200:])
        frames, terms = pgn4.replay(pgn4.parse(text))
        check("%s: replay records the elimination" % want, len(terms) == 1
              and terms[0]["reason"] == ("stalemate" if want == "S"
                                         else "checkmate"), "%r" % (terms,))
        check("%s: the game round-trips exactly, points included" % want,
              frames[-1]["fen4"] == b.to_fen4().replace("\n", ""),
              "replayed %s\nplayed   %s"
              % (frames[-1]["fen4"], b.to_fen4().replace("\n", "")))

    # Files up to v11 carry the mate as a token on the mated seat's turn. It
    # names a seat that has already left, so it changes nothing.
    start, played, b = _random_ffa_game("#")
    old = _v11_pgn4(start, played)
    frames, terms = pgn4.replay(pgn4.parse(old))
    check("a file with the old mate token replays the same",
          "#" in pgn4.parse(old).tokens and len(terms) == 1
          and frames[-1]["fen4"] == b.to_fen4().replace("\n", ""),
          "%r" % (terms,))

    # A bare "#" is the checkmate terminator, and rstrip("+#") leaves nothing
    # of it. Both replayers read it as a move and refused the file.
    check("a bare # is read as a terminator, not a move",
          pgn4.resolve(start.copy(), "#") is None)


def test_uci_incremental_position():
    section("uci.py incremental position replay")
    import uci

    # A caller playing a game sends one more move each ply, so rebuilding from
    # move one is O(n^2) in the generator over a game -- 0.026s per engine move
    # at ply 0 against 0.386s at ply 300 before this, and ~4x end to end on an
    # FFA match. The cache may only ever make it FASTER, so the assertion is
    # that it is invisible: every field of the board, plus the repetition
    # history, must equal a rebuild from scratch at every ply.
    def snapshot(engine):
        b = engine.board
        return (b.key, b.turn, list(b.alive), list(b.points), b.halfmove,
                bytes(b.sq), list(engine.history))

    plies = bad = 0
    for mode in (MODE_TEAMS, MODE_FFA):
        rng = random.Random(700 + mode)
        board = start_board("classic", mode)
        start = board.to_fen4().replace("\n", "")
        incremental = uci.Engine()
        incremental.mode = mode
        tokens = []
        for _ply in range(120):
            legal = fast.gen_legal(board)
            if not legal:
                break
            move = rng.choice(legal)
            tokens.append(move_str(move))
            board.make(move)
            game.resolve(board)
            incremental.cmd_position(["fen4", start, "moves"] + tokens)
            scratch = uci.Engine()
            scratch.mode = mode
            scratch.cmd_position(["fen4", start, "moves"] + tokens)
            plies += 1
            if snapshot(incremental) != snapshot(scratch):
                bad += 1
                break
    check("incremental replay matches a full rebuild over %d plies" % plies,
          bad == 0, "%d mismatches" % bad)

    # The cache is only valid when the new command EXTENDS the old one. A
    # shorter or divergent list has to fall back, or the engine answers for a
    # position nobody asked about.
    engine = uci.Engine()
    board = start_board("classic")
    start = board.to_fen4().replace("\n", "")
    seq = []
    for _ in range(6):
        move = fast.gen_legal(board)[0]
        seq.append(move_str(move))
        board.make(move)
    engine.cmd_position(["fen4", start, "moves"] + seq)
    deep = snapshot(engine)
    engine.cmd_position(["fen4", start, "moves"] + seq[:3])
    truncated = snapshot(engine)
    fresh = uci.Engine()
    fresh.cmd_position(["fen4", start, "moves"] + seq[:3])
    check("a shorter move list falls back to a rebuild",
          truncated == snapshot(fresh))
    engine.cmd_position(["fen4", start, "moves"] + seq)
    check("re-extending returns to the same position",
          snapshot(engine) == deep)

    # A Mode or Setup change rebuilds the board, so the cache must not survive
    # it -- the same words mean a different position under each.
    engine = uci.Engine()
    engine.cmd_position(["startpos", "classic", "moves"] + seq[:2])
    engine.cmd_setoption(["name", "Mode", "value", "ffa"])
    check("a Mode change drops the cache", engine._replayed is None)
    engine.cmd_position(["startpos", "classic", "moves"] + seq[:2])
    engine.cmd_setoption(["name", "Setup", "value", "modern"])
    check("a Setup change drops the cache", engine._replayed is None)

    # An illegal move truncates the applied list, and the cache has to record
    # what was applied rather than what was asked for.
    engine = uci.Engine()
    engine.cmd_position(["fen4", start, "moves", seq[0], "z9z9"])
    check("an illegal move leaves only the legal prefix cached",
          engine._replayed is not None and engine._replayed[1] == [seq[0]],
          "%r" % (engine._replayed,))
    after_bad = snapshot(engine)
    fresh = uci.Engine()
    fresh.cmd_position(["fen4", start, "moves", seq[0]])
    check("and the position is the legal prefix", after_bad == snapshot(fresh))
    # The host stands somewhere else, so there is no move to answer with.
    refused = engine.no_position
    engine.cmd_position(["fen4", start, "moves"] + seq[:2])
    check("no move is answered for it, until a good position arrives",
          refused and not engine.no_position)


def test_match_book():
    section("match.py --book reaches the worker processes")
    import subprocess

    # End to end, through the pool, because that is where it broke: the book
    # lived in a module global and spawned workers never saw it. Random
    # engines, so it costs no search. Each logged game must replay from its
    # book position; `modern` after eight plies shares no line with the
    # random classic openings the bug fell back to.
    rng = random.Random(5)
    fens = []
    for _ in range(2):
        b = start_board("modern")
        for _ply in range(8):
            b.make(rng.choice(fast.gen_legal(b)))
        fens.append(b.to_fen4().replace("\n", ""))
    path = os.path.join(SCRATCH, "tetrarch-book-%d.txt" % os.getpid())
    log = path + ".jsonl"
    try:
        with open(path, "w") as fh:
            fh.write("# mode teams\n" + "".join("modern %s\n" % f for f in fens))
        here = os.path.dirname(os.path.abspath(__file__))
        proc = subprocess.run(
            [sys.executable, "match.py", "2", "--log", log, "--book", path,
             "--engine-a", "random", "--engine-b", "random", "--nodes", "1",
             "--workers", "2", "--quiet"],
            cwd=here, capture_output=True, text=True, timeout=300)
        games = [json.loads(line) for line in open(log)] \
            if os.path.exists(log) else []
        games = [g for g in games if not g.get("header")]
        good = 0
        for g in games:
            b = rotate(Board.from_fen4(fens[g["opening"] % 2], MODE_TEAMS),
                       g["rotation"])
            good += all(game.play_token(b, t) is not None
                        for t in g["moves"].split())
        check("every game starts from its book position",
              len(games) == 8 and good == 8,
              "%d of %d replay; %s" % (good, len(games), proc.stderr[-300:]))
    finally:
        for name in (path, log):
            if os.path.exists(name):
                os.remove(name)


def test_match_clock():
    section("match.py clock instrument (--tc)")
    import match
    import uci

    check("--tc parses seconds to milliseconds",
          match.parse_tc("10+0.1") == (10000, 100)
          and match.parse_tc("3") == (3000, 0))
    for bad in ("abc", "0+1", "5+-1"):
        try:
            match.parse_tc(bad)
            ok = False
        except ValueError:
            ok = True
        check("--tc %s is refused" % bad, ok)

    check("a movetime go string is not a clock",
          match.Clocks.from_go("go movetime 200") is None)
    c = match.Clocks.from_go(match.CLOCK_PREFIX + "1000 50")
    check("a seat that finishes in time gets its increment",
          c.spend(1, 0.4) and c.left[1] == 650 and c.left[0] == 1000)
    check("a seat that runs out has flagged", not c.spend(2, 1.0))

    # The go line must be read by uci.py as THIS seat's clock, or the engine
    # budgets from nothing and the instrument measures the wrong engine.
    engine = uci.Engine()
    c = match.Clocks(9000, 70)
    c.left[engine.board.turn] = 2500
    seen = {}
    real = uci.search
    def spy(board, limits, *args, **kwargs):
        seen["clock"], seen["inc"] = limits.clock, limits.inc
        return real(board, uci.Limits(depth=1), *args, **kwargs)
    uci.search = spy
    try:
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            engine.cmd_go(c.go().split()[1:])
    finally:
        uci.search = real
    check("uci.py reads the seat's own time and increment from it",
          seen.get("clock") == 2500 and seen.get("inc") == 70, repr(seen))

    # Whole games through both loops, with a stub engine that is slow on one
    # side only: the slow side must flag on its first move, and the result,
    # the flag label and the FFA scoring rule must all follow from WHO it was.
    class Stub:
        def __init__(self, slow):
            self.slow = slow
        def bestmove(self, start_fen4, moves, go):
            assert go.startswith("go rtime"), go
            if self.slow:
                time.sleep(0.05)
            b = Board.from_fen4(start_fen4, mode_now[0])
            for t in moves:
                game.play_token(b, t)
            return move_str(fast.gen_legal(b)[0])
    real_get = match.get_engine
    mode_now = [MODE_TEAMS]
    outcomes = {}
    try:
        for mode, play in ((MODE_TEAMS, match.play_game),
                           (MODE_FFA, match.play_game_ffa)):
            mode_now[0] = mode
            for slow in ("A", "B"):
                match.get_engine = (lambda side, *a, slow=slow, **k:
                                    Stub(side[0] == slow))
                job = (0, 0, 0, "classic", mode, 4, "stub-a", "stub-b",
                       match.CLOCK_PREFIX + "20 0", 1, False, None, None,
                       16, (), ())
                r = play(job)
                outcomes[(mode, slow)] = (r.get("flag"), r.get("score"),
                                          r.get("reason", "").split()[:2])
    finally:
        match.get_engine = real_get
    check("Teams: a slow A flags and loses",
          outcomes[(MODE_TEAMS, "A")][:2] == ("A", 0.0), repr(outcomes))
    check("Teams: a slow B flags and A wins",
          outcomes[(MODE_TEAMS, "B")][:2] == ("B", 1.0), repr(outcomes))
    check("FFA: a slow A flags and scores 0",
          outcomes[(MODE_FFA, "A")][:2] == ("A", 0.0), repr(outcomes))
    check("FFA: a slow B seat flags and the game is not scored",
          outcomes[(MODE_FFA, "B")][:2] == ("B", None), repr(outcomes))
    check("every flag is reported as a time forfeit",
          all(o[2] == ["time", "forfeit"] for o in outcomes.values()))


def test_match_ffa():
    section("match.py FFA pairing and scoring")
    import match

    # A takes every seat exactly once across the rotation. That IS the seat
    # cancellation in FFA -- the board is not turned, unlike Teams.
    assignments = [match.ffa_seats(r) for r in range(match.ROTATIONS)]
    check("A plays each seat exactly once over the rotation",
          sorted(a for a, _b in assignments) == [0, 1, 2, 3],
          "%r" % (assignments,))
    check("B fills the other three seats every time",
          all(sorted([a] + b) == [0, 1, 2, 3] and a not in b
              for a, b in assignments), "%r" % (assignments,))

    b = start_board("classic", MODE_FFA)

    # Points decide it (7). The survivor of three eliminations has no claim
    # beyond its points, and an eliminated seat can win.
    b.alive = [True, False, False, False]
    b.points = [0, 99, 50, 20]
    check("a survivor on no points scores 0",
          match.ffa_score(b, RED) == 0.0)
    check("an eliminated seat with the most points scores 1",
          match.ffa_score(b, BLUE) == 1.0)
    was = [match.ffa_score(b, s) for s in range(4)]
    b.alive = [True] * 4
    check("who is alive does not move the score",
          was == [match.ffa_score(b, s) for s in range(4)], "%r" % (was,))

    # Ties split rather than breaking on seat index: breaking them by index
    # would put the seat bias the rotation removes straight back in.
    b.alive = [True] * 4
    b.points = [7, 7, 7, 7]
    scores = [match.ffa_score(b, s) for s in range(4)]
    check("a four-way tie scores every seat 0.5", scores == [0.5] * 4,
          "%r" % (scores,))

    # The whole point of the scale: it is a share of three pairwise contests,
    # so it lands on thirds and sums to 2 over any complete standing. That is
    # what makes the null exact -- four identical engines produce four
    # move-identical games, and the rotation sum is 2.0 with zero variance.
    b.points = [40, 30, 20, 10]
    total = sum(match.ffa_score(b, s) for s in range(4))
    check("the four seats' scores sum to 2 over one standing",
          abs(total - 2.0) < 1e-9, "%r" % (total,))
    check("every score is a whole number of thirds",
          all(abs(match.ffa_score(b, s) * 3 - round(match.ffa_score(b, s) * 3))
              < 1e-9 for s in range(4)))

    # 0.5 has to be the expectation between equal engines, or elo() reports
    # nonsense and the whole summary machinery has to be rewritten.
    b.points = [25, 25, 25, 25]
    check("the expectation between equal seats is 0.5",
          match.ffa_score(b, GREEN) == 0.5)

    # Thirteen buckets, not nine: an FFA rotation sums in thirds. A summary
    # that used the Teams step would index past the end of the list.
    ffa_games = [{"mode": "ffa", "score": 1.0, "opening": 0, "plies": 10,
                  "reason": "last-seat-standing", "a_seat": 0, "a_place": 1,
                  "points": [40, 1, 2, 3]} for _ in range(match.ROTATIONS)]
    text = match.summarise({0: [1.0] * match.ROTATIONS}, ffa_games, 0.0)
    check("the FFA summary reports thirteen buckets",
          len(text.split("Dist: ")[1].split("\n")[0].split(",")) == 13, text)
    check("the FFA summary reports placement and points",
          "A placed" in text and "Points A" in text, text)

    teams_games = [{"score": 1.0, "opening": 0, "plies": 10,
                    "reason": "checkmate R"} for _ in range(match.ROTATIONS)]
    text = match.summarise({0: [1.0] * match.ROTATIONS}, teams_games, 0.0)
    check("a Teams summary still reports nine",
          len(text.split("Dist: ")[1].split("\n")[0].split(",")) == 9, text)
    check("a Teams summary reports no placement", "A placed" not in text)
    for game_record in teams_games[:2]:
        game_record["reason"] = "king-taken B"
    text = match.summarise({0: [1.0] * match.ROTATIONS}, teams_games, 0.0)
    line = next((x for x in text.split("\n") if "ecisive" in x), "")
    check("a king taken counts as a decisive game", "100" in line, line)

    # The printed margin is Z95 standard errors, and docs/AB.md reads sigma
    # counts off it. Recompute it here from the rotation sums independently of
    # match.py's own arithmetic, so a change to the multiplier -- 1.0, 2.0, or
    # a "fix" that drops it -- fails rather than silently rescaling every
    # verdict in the campaign log.
    import math as _m
    sums = [3.0, 2.5, 2.0, 2.5, 3.0, 1.5, 2.0, 2.5]
    by_opening = {i: [s / match.ROTATIONS] * match.ROTATIONS
                  for i, s in enumerate(sums)}
    games = [{"score": 0.5, "opening": i, "plies": 10, "reason": "checkmate R"}
             for i in range(len(sums)) for _ in range(match.ROTATIONS)]
    text = match.summarise(by_opening, games, 0.0)
    got = float(text.split("+/- ")[1].split()[0])

    rate = sum(sums) / (match.ROTATIONS * len(sums))
    mean = sum(sums) / len(sums)
    var = sum((s - mean) ** 2 for s in sums) / (len(sums) - 1)
    se = _m.sqrt(var / len(sums)) / match.ROTATIONS
    want = match.Z95 * se * 400.0 / (_m.log(10) * rate * (1 - rate))
    check("the printed margin is exactly Z95 standard errors",
          abs(got - want) < 0.005, "printed %.4f, Z95*se gives %.4f" % (got, want))
    check("Z95 is the 95% two-sided normal quantile, not one sigma",
          abs(match.Z95 - 1.96) < 1e-9, "%r" % (match.Z95,))


#: (PGN4, the ply where its replay has to stop).
UNREADABLE_PGN4 = tuple(('[Variant "Teams"]\n\n1. ' + text, ply) for text, ply in (
    ("d2-d4 .. b8-c19 .. k13-k11", 1), ("d2-d4 .. b8-q8 .. k13-k11", 1),
    ("d2-d4 ( b8-c8", 1), ("h7-h8=X", 0)))


def _foreign_pgn4():
    """(ours, as another site writes it) for one FFA game with a promotion:
    the promotion as =D, a side line and an annotation."""
    from tetrarch import pgn4
    for seed in range(200):
        rng = random.Random(8800 + seed)
        b = start_board("classic", MODE_FFA)
        moves = []
        for _ in range(140):
            if game.resolve(b):
                break
            m = rng.choice(fast.gen_legal(b))
            moves.append(m)
            b.make(m)
            if mv_promo(m):
                break
        if moves and mv_promo(moves[-1]):
            break
    ours = pgn4.write(start_board("classic", MODE_FFA), moves, {"Result": "*"})
    first = pgn4.parse(ours).tokens[0]
    foreign = ours.replace("=Q", "=D").replace(
        " " + first, " %s! (1. a7-b7 (a8-b8) .. h1-h2)" % first, 1)
    return ours, foreign


def _pawn_escapes():
    """(name, start, tokens) of FFA games whose last move checks Red out of turn
    with exactly one way out: a double pawn step, and an en-passant capture."""
    step = position({"d14": (BLUE, KING), "g14": (YELLOW, KING),
                     "k14": (GREEN, KING), "h4": (RED, KING),
                     "d2": (RED, PAWN), "j3": (BLUE, ROOK), "n5": (BLUE, ROOK),
                     "a7": (YELLOW, ROOK)}, turn=YELLOW, mode=MODE_FFA)
    take = position({"d14": (BLUE, KING), "k14": (YELLOW, KING),
                     "n4": (GREEN, KING), "g9": (RED, KING),
                     "d4": (RED, PAWN), "b5": (BLUE, PAWN),
                     "a5": (YELLOW, BISHOP), "f13": (BLUE, ROOK),
                     "h13": (BLUE, ROOK), "a8": (BLUE, ROOK),
                     "a10": (YELLOW, ROOK)}, turn=BLUE, mode=MODE_FFA)
    return (("a double step", step, ("a7a4",), "d2d4"),
            ("en passant", take, ("b5d5", "a5b4"), "d4c5"))


def _viewer_starts():
    """(name, start FEN4, tokens): starts the viewer has to read as board.py does.

    An offer of a seat that is out: Blue's pawn on d5 could be taken on c5, which
    would answer Yellow's check, but Red's own move passed over Blue and ended
    the offer. And a seat flagged out whose pieces carry no "d"."""
    ended = position({"d14": (BLUE, KING), "k14": (YELLOW, KING),
                      "n4": (GREEN, KING), "g9": (RED, KING),
                      "d4": (RED, PAWN), "k2": (RED, PAWN), "d5": (BLUE, PAWN),
                      "a5": (YELLOW, BISHOP), "f13": (GREEN, ROOK),
                      "h13": (GREEN, ROOK), "a8": (GREEN, ROOK),
                      "a10": (YELLOW, ROOK)}, turn=RED, mode=MODE_FFA,
                     alive=(1, 0, 1, 1), ep={BLUE: ("c5", "d5")})
    plain = _mate_board({"m4": (BLUE, ROOK), "e6": (RED, ROOK)})
    plain.alive[BLUE] = False
    plain.recompute_key()
    return (("an offer that has ended", ended.to_fen4(), ("k2k3", "a5b4"), RED),
            ("dead pieces without a d", plain.to_fen4().replace("db", "b"),
             ("e6n6",), None))


def _v11_pgn4(start, moves):
    """The game with a "#" token on each mated seat's turn, as v11 wrote it."""
    from tetrarch import pgn4
    lines = pgn4.write(start, moves, {"Result": "*"}).split("\n\n", 1)[0]
    b = start.copy()
    tokens, owed = [], []
    for m in moves:
        tokens.append(pgn4.move_token(b, m))
        mover = b.turn
        b.make(m)
        while True:
            out = game.eliminate_stuck(b)
            if out is None:
                break
            if out[1] == "stalemate":
                tokens.append("S")
            else:
                owed.append(out[0])
        for step in range(1, 4):
            seat = (mover + step) % 4
            if seat == b.turn:
                break
            if seat in owed:
                owed.remove(seat)
                tokens.append("#")
    return lines + "\n\n" + " .. ".join(tokens) + "\n"


def test_js_replay():
    section("standalone viewer replayer (gui/viewer.html)")
    import json
    import shutil
    import subprocess
    from tetrarch import pgn4

    node = shutil.which("node")
    if not node:
        check("node available for the JS differential", True,
              "skipped: node is not installed and is not a dependency")
        return

    # The viewer replays PGN4 in the browser with no server, so a second
    # implementation of "apply this move" exists. It generates no moves and
    # tests no legality, but castling, en passant, promotion and seat
    # elimination are real rules -- and a second implementation of a rule
    # drifts unless something compares them.
    rng = random.Random(21)
    # One FFA game among the Teams ones. Both replayers eliminate a seat on a
    # terminator token, and until this case existed neither side's elimination
    # path was ever compared against the other's -- both had the same bug, a
    # bare "#" stripping to nothing and being read as a move.
    plans = [(setup, MODE_TEAMS, 60) for setup in SETUPS]
    plans.append(("classic", MODE_FFA, 460))
    cases = []
    for setup, mode, plies in plans:
        b = start_board(setup, mode)
        moves = []
        for _ in range(plies):
            legal = fast.gen_legal(b)
            if not legal:
                break
            m = rng.choice(legal)
            moves.append(m)
            b.make(m)
            if mode == MODE_FFA:
                game.resolve(b)
        text = pgn4.write(start_board(setup, mode), moves, {"Result": "*"})
        frames, _ = pgn4.replay(pgn4.parse(text))

        def key(frame):
            fen = frame["fen4"]
            cut = fen.rfind("-")
            meta = fen[:cut].split("-")
            # Board, turn and alive only: the viewer tracks no castling rights
            # and no halfmove clock, and does not need them to replay.
            return "%s|%s|%s" % (meta[0], meta[1], fen[cut + 1:])

        cases.append({"setup": setup, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})

    # A modern start written with the code rather than with no tag. pgn4.py
    # always read "4PC" as modern; the viewer had no entry for it and replayed
    # the game from the classic start.
    modern = cases[list(SETUPS).index("modern")]
    tagged = '[StartFen4 "4PC"]\n' + modern["pgn4"]
    cases.append({"setup": "modern-4PC", "pgn4": tagged,
                  "py_setup": pgn4.parse(tagged).setup,
                  "frames": modern["frames"]})

    # Every way a seat leaves, and a mate the way files up to v11 mark it. The
    # viewer finds mates with its own small move test, so it needs many: boards
    # full of heavy pieces, played by looking for a mate.
    for want in ("S", "#", "early"):
        start, moves, _b = _random_ffa_game(want)
        for text in (pgn4.write(start, moves, {"Result": "*"}),
                     _v11_pgn4(start, moves)):
            frames, _ = pgn4.replay(pgn4.parse(text))
            cases.append({"setup": "leaves " + want, "pgn4": text,
                          "py_setup": pgn4.parse(text).setup,
                          "frames": [key(f) for f in frames]})
    for name, start, tokens, only in _pawn_escapes():
        b, moves = start.copy(), []
        for token in tokens:
            moves.append(fast.find_legal(b, token))
            b.make(moves[-1])
        red = b.copy()
        red.turn = RED
        red.recompute_key()
        check("Red's only way out is %s" % name, fast.in_check(b, RED)
              and b.turn != RED and game.next_out(b) is None
              and [move_str(m) for m in both_legal(red)] == [only],
              "%r" % [move_str(m) for m in both_legal(red)])
        text = pgn4.write(start, moves, {"Result": "*"})
        frames, _ = pgn4.replay(pgn4.parse(text))
        cases.append({"setup": name, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})
    for name, fen4, tokens, out in _viewer_starts():
        fen4 = fen4.replace("\n", "")
        start = Board.from_fen4(fen4, MODE_FFA)
        b, moves = start.copy(), []
        for token in tokens:
            moves.append(fast.find_legal(b, token))
            b.make(moves[-1])
        check("%s: %s" % (name, "nobody leaves" if out is None
                          else SEAT_NAMES[out] + " is mated"),
              game.next_out(b) == (None if out is None else (out, "checkmate")),
              "%r" % (game.next_out(b),))
        text = pgn4.write(start, moves, {"Result": "*", "StartFen4": fen4})
        frames, _ = pgn4.replay(pgn4.parse(text))
        cases.append({"setup": name, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})
    # An old file with "S" for a seat that is mated by today's rule: Blue's
    # bishop blocks the check before Green's turn, and Green still has no move.
    start = _mate_board({"m4": (RED, ROOK), "e6": (RED, ROOK),
                         "c9": (RED, ROOK), "k10": (BLUE, BISHOP)})
    b = start.copy()
    for token in ("e6n6", "k10n7", "g14f14"):
        b.make(fast.find_legal(b, token))
    check("the old S position is a stalemate on Green's turn", b.turn == GREEN
          and not fast.in_check(b, GREEN) and not fast.has_legal(b))
    text = pgn4.write(start, [])
    old = text.rstrip("\n") + "\n1. Re6-n6# .. Bk10-n7+ .. Kg14-f14 .. S\n2. Kh1-g1\n"
    frames, terms = pgn4.replay(pgn4.parse(old))
    check("an old S token for a seat that has left is skipped",
          [t["seat"] for t in terms] == ["G"] and frames[-1]["alive"]
          == [True, True, True, False], "%r" % (terms,))
    cases.append({"setup": "old S", "pgn4": old,
                  "py_setup": pgn4.parse(old).setup,
                  "frames": [key(f) for f in frames]})
    taken = 0
    for index in range(60):
        rng = random.Random(62000 + index)
        b = _king_shot_board(rng, MODE_FFA if index % 2 else MODE_TEAMS)
        start, moves = b.copy(), []
        for _ in range(10):
            if game.resolve(b):
                break
            legal = fast.gen_legal(b)
            here = [m for m in _king_takes(b) if m in legal]
            taken += bool(here)
            moves.append(rng.choice(here or legal))
            b.make(moves[-1])
        text = pgn4.write(start, moves, {"Result": "*"})
        frames, terms = pgn4.replay(pgn4.parse(text))
        cases.append({"setup": "king shot %d" % index, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})
    check("the replayed games take kings", taken > 40, "%d taken" % taken)
    shots = [(b, m) for b, m in _fallen_boards()]
    for fen4, token, _alive, _points in FALLEN_MATES:
        b = Board.from_fen4(fen4, MODE_FFA)
        shots.append((b, fast.find_legal(b, token)))
    for index, (b, m) in enumerate(shots):
        text = pgn4.write(b, [m], {"Result": "*"})
        frames, _ = pgn4.replay(pgn4.parse(text))
        cases.append({"setup": "fallen %d" % index, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})
    lost = early = 0
    for index in range(60):
        rng = random.Random(61000 + index)
        b = _mating_ffa(rng)
        start, moves = b.copy(), []
        for _ in range(8):
            if game.resolve(b):
                break
            m = _mating_move(b, rng)
            if mv_promo(m):                     # FEN4 frames cannot show it
                break
            moves.append(m)
            b.make(m)
            out = game.next_out(b)
            early += out is not None and out[0] != b.turn
        text = pgn4.write(start, moves, {"Result": "*"})
        frames, terms = pgn4.replay(pgn4.parse(text))
        lost += len(terms)
        cases.append({"setup": "mates %d" % index, "pgn4": text,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in frames]})
    check("the sample mates seats, many of them out of turn",
          lost >= 40 and early >= 20, "%d out, %d early" % (lost, early))

    # What another site writes and ours does not. The viewer has its own
    # reader, so it needs the same case.
    ours, foreign = _foreign_pgn4()
    frames, _ = pgn4.replay(pgn4.parse(ours))
    cases.append({"setup": "foreign", "pgn4": foreign,
                  "py_setup": pgn4.parse(ours).setup,
                  "frames": [key(f) for f in frames]})

    for text, ply in UNREADABLE_PGN4:
        shown, _ = pgn4.replay(pgn4.parse(text), limit=ply)
        cases.append({"setup": "unreadable", "pgn4": text, "breaks": True,
                      "py_setup": pgn4.parse(text).setup,
                      "frames": [key(f) for f in shown]})

    path = os.path.join(SCRATCH, "tetrarch-js-cases.json")
    with open(path, "w") as fh:
        json.dump(cases, fh)
    try:
        proc = subprocess.run([node, "tests/js_replay_check.js", path],
                              capture_output=True, text=True, timeout=120)
        report = json.loads(proc.stdout or "{}")
    except Exception as exc:                                 # noqa: BLE001
        check("the JS replayer matches the Python one", False, repr(exc))
        return
    finally:
        os.remove(path)

    check("the JS replayer matches the Python one",
          proc.returncode == 0 and not report.get("failures"),
          "%d frames compared%s" % (report.get("compared", 0),
                                    "; " + report["failures"][0]
                                    if report.get("failures") else ""))


def test_pgn4():
    section("PGN4 (§11.5)")
    from tetrarch import pgn4

    game = pgn4.parse(WIKIBOOK_PGN4)
    check("tags parse", game.tags.get("Result") == "0-1")
    check("Variant Teams maps to the Teams mode", game.mode == MODE_TEAMS)
    check("12 move tokens", len(game.tokens) == 12, str(len(game.tokens)))
    frames, terminations = pgn4.replay(game)
    check("real movetext replays", len(frames) == 13,
          str(len(frames)))
    check("and it only resolves on classic", game.setup == "classic")
    check("no terminations in an unfinished game", terminations == [])

    # Write then read: every move must survive as the same move.
    rng = random.Random(5)
    trips = []
    for setup in SETUPS:
        b = start_board(setup)
        moves = []
        for _ in range(30):
            legal = fast.gen_legal(b)
            if not legal:
                break
            m = rng.choice(legal)
            moves.append(m)
            b.make(m)
        text = pgn4.write(start_board(setup), moves, {"Result": "*"})
        back = pgn4.parse(text)
        replayed, _ = pgn4.replay(back)
        trips.append((setup, len(back.tokens) == len(moves)
                      and replayed[-1]["fen4"] == b.to_fen4().replace("\n", "")))

    check_all("PGN4 round trips on every setup", trips)

    # Side lines, `!` and =D are what other sites write. The first broke the
    # replay, and the last was dropped, so the replay failed one move later.
    ours, foreign = _foreign_pgn4()
    want = [f["fen4"] for f in pgn4.replay(pgn4.parse(ours))[0]]
    got = [f["fen4"] for f in pgn4.replay(pgn4.parse(foreign))[0]]
    check("a variation, an annotation and =D replay like our own file",
          "=D" in foreign and "(" in foreign and got == want,
          "%d and %d frames" % (len(got), len(want)))
    # With the ply, so a viewer can still show the moves before it.
    refused = []
    for text, ply in UNREADABLE_PGN4:
        try:
            pgn4.replay(pgn4.parse(text))
            refused.append((text, False))
        except pgn4.Pgn4Error as exc:
            refused.append((text, exc.ply == ply))
    check_all("an unreadable move is an error at its own ply", refused)
    check("and a word with a dash is a note", pgn4.parse(
        '[Variant "Teams"]\n\n1. d2-d4 f3-knight').tokens == ["d2-d4"])

    # Terminators are seat eliminations, not moves (§9).
    ended = pgn4.parse(WIKIBOOK_PGN4 + "4. R .. T\n")
    check("resign and timeout tokens are read", ended.tokens[-2:] == ["R", "T"])
    frames, terminations = pgn4.replay(ended)
    check("a terminator eliminates its seat",
          [t["reason"] for t in terminations] == ["resign", "timeout"],
          str(terminations))
    check("and the eliminated seats are marked dead",
          frames[-1]["alive"].count(False) == 2, str(frames[-1]["alive"]))

    # A move that is not legal names the ply it failed at rather than vanishing.
    try:
        pgn4.replay(pgn4.parse('[Variant "Teams"]\n\n1. d2-d9\n'))
        check("an illegal move is reported", False)
    except pgn4.Pgn4Error as exc:
        check("an illegal move is reported", "not legal" in str(exc))

    # Long algebraic always carries both squares, so a two-digit rank must not
    # be mis-split.
    b = start_board("classic")
    b.turn = 2
    b.recompute_key()
    token = pgn4.move_token(b, next(m for m in fast.gen_legal(b)
                                    if move_str(m) == "k13k11"))
    check("two-digit ranks survive tokenising", token == "k13-k11", token)


def perft_deep():
    section("deep perft -- all setups, both modes, to depth 5")
    print("  %-9s %-6s %12s %12s %8s" % ("setup", "mode", "depth 4", "depth 5",
                                         "secs"))
    rows = []
    for setup in SETUPS:
        for mode in (MODE_TEAMS, MODE_FFA):
            b = start_board(setup, mode)
            t = time.time()
            d4 = fast.perft(b.copy(), 4)
            d5 = fast.perft(b.copy(), 5)
            secs = time.time() - t
            print("  %-9s %-6s %12d %12d %8.1f"
                  % (setup, MODE_NAMES[mode], d4, d5, secs))
            rows.append((setup, MODE_NAMES[mode], d4, d5))
    check("modern/teams depth 5 matches Athena",
          ("modern", "teams", 152050, 3452310) in rows)
    return rows


# --- 7. movegen cross-check -------------------------------------------------

#: the two home central squares each seat's king can hold rights on
KING_HOMES = {}
for _color, _sq in CASTLE_GEO:
    KING_HOMES.setdefault(_color, []).append(_sq)
ROOKS_OF = {}
for _sq, _color in ROOK_HOME.items():
    ROOKS_OF.setdefault(_color, []).append(_sq)
del _color, _sq


def random_position(rng):
    """A random position, from one of two sources.

    Playouts reach castling and en passant that scattering never would;
    scattering reaches promotion ranks, dead seats and multi-check that a
    40-ply playout never would. Neither alone covers the rule surface, so the
    cross-check draws from both and asserts afterwards that it saw each.
    """
    mode = rng.choice((MODE_FFA, MODE_TEAMS))
    if rng.random() < 0.35:
        b = start_board(rng.choice(SETUPS), mode)
        for _ in range(rng.randrange(0, 45)):
            moves = fast.gen_legal(b)
            if not moves:
                break
            b.make(rng.choice(moves))
        return b

    b = Board(mode)
    alive = [rng.random() > 0.25 for _ in range(4)]
    if sum(alive) < 2:
        alive = [True] * 4
    b.alive = alive
    b.turn = rng.choice([c for c in range(4) if alive[c]])

    # Put some seats fully at home so castling rights can be real.
    at_home = {c for c in range(4) if rng.random() < 0.55}
    used = set()
    for color in at_home:
        king = rng.choice(KING_HOMES[color])
        b.sq[king] = make_piece(color, KING)
        used.add(king)
        for rook in ROOKS_OF[color]:
            if rng.random() < 0.75:
                b.sq[rook] = make_piece(color, ROOK)
                used.add(rook)

    free = [sq for sq in SQUARES if sq not in used]
    rng.shuffle(free)
    for color in range(4):
        if color not in at_home:
            b.sq[free.pop()] = make_piece(color, KING)
        for _ in range(rng.randrange(0, 8)):
            if not free:
                break
            ptype = rng.choice((PAWN, PAWN, KNIGHT, BISHOP, ROOK, QUEEN, PQUEEN))
            if ptype == PAWN:
                # A pawn cannot stand on its own back rank or past promotion.
                candidates = [sq for sq in free
                              if 0 < pawn_coord(color, sq) < PROMO_COORD[mode]]
                if not candidates:
                    continue
                sq = rng.choice(candidates)
                free.remove(sq)
            else:
                sq = free.pop()
            b.sq[sq] = make_piece(color, ptype)
    if rng.random() < 0.15 and free:
        b.sq[free.pop()] = make_piece(DEAD_UNKNOWN, rng.choice(
            (PAWN, KNIGHT, BISHOP, ROOK, QUEEN)))

    b.find_kings()
    for color in range(4):
        sides = CASTLE_GEO.get((color, b.kings[color]))
        if sides is None:
            continue
        for side, arr in ((0, b.ck), (1, b.cq)):
            if b.sq[sides[side][0]] == make_piece(color, ROOK):
                arr[color] = rng.random() < 0.75

    # An en-passant offer, planted along with a pawn placed to accept it --
    # random scatter essentially never produces the pair by itself.
    if rng.random() < 0.5:
        pusher = rng.randrange(4)
        push = PAWN_PUSH[pusher]
        landings = [sq for sq in free
                    if pawn_coord(pusher, sq) == b.pawn_base_rank + 1
                    and VALID[(sq - push) & 255]
                    and not b.sq[(sq - push) & 255]]
        if landings:
            landed = rng.choice(landings)
            target = (landed - push) & 255
            b.sq[landed] = make_piece(pusher, PAWN)
            b.ep[pusher] = (target, landed)
            takers = [c for c in range(4) if c != pusher and alive[c]]
            rng.shuffle(takers)
            for taker in takers:
                spots = [(target - d) & 255 for d in PAWN_TAKES[taker]]
                spots = [s for s in spots if VALID[s] and not b.sq[s]
                         and 0 < pawn_coord(taker, s) < PROMO_COORD[mode]]
                if spots:
                    b.sq[rng.choice(spots)] = make_piece(taker, PAWN)
                    b.turn = taker
                    break

    b.find_kings()
    b.recompute_key()
    return b


STAT_KINDS = ("ep", "promo", "castle", "check", "dead")


def crosscheck_chunk(args):
    """Run one independent slice of the cross-check. Top level, so it pickles.

    Chunks are seeded independently and share nothing, so there is no queue to
    deadlock and no ordering to preserve.
    """
    count, seed = args
    rng = random.Random(seed)
    disagreements = []
    stats = dict.fromkeys(STAT_KINDS, 0)
    empty = 0
    i = 0
    while i < count:
        b = random_position(rng)
        # Walk a short playout from each seed position too: playouts reach
        # castling and en-passant sequences that scattering rarely produces.
        for _ in range(rng.randrange(1, 5)):
            if i >= count:
                break
            i += 1
            try:
                a = sorted(fast.gen_legal(b))
                c = sorted(slow.gen_legal(b))
                d = sorted(core.gen_legal(b)) if HAVE_C else a
            except Exception as exc:                     # noqa: BLE001
                disagreements.append((b.to_fen4(), "exception: %r" % (exc,)))
                break
            if a != c or a != d:
                who = "slow" if a != c else "C"
                other = c if a != c else d
                only_a = [move_str(m) for m in a if m not in other]
                only_o = [move_str(m) for m in other if m not in a]
                disagreements.append(
                    (b.to_fen4(), "fast-only=%s %s-only=%s"
                     % (only_a, who, only_o)))
                if len(disagreements) > 4:
                    break
            if not a:
                empty += 1
                break
            for m in a:
                f = mv_flag(m)
                if f == F_EP:
                    stats["ep"] += 1
                elif f in (F_CASTLE_SHORT, F_CASTLE_LONG):
                    stats["castle"] += 1
                if mv_promo(m):
                    stats["promo"] += 1
            if fast.in_check(b, b.turn):
                stats["check"] += 1
            if not all(b.alive):
                stats["dead"] += 1
            b.make(rng.choice(a))
    return i, stats, disagreements, empty


def crosscheck(count, seed=0, workers=1, quiet=False):
    """Compare both generators over `count` random positions.

    `workers` 0 means every core. Splitting is by seed, so a run with W workers
    covers different positions than a run with one -- the seed and worker count
    together identify the sample, and both are printed.
    """
    import multiprocessing
    import os

    nproc = (os.cpu_count() or 1) if workers == 0 else max(1, workers)
    section("movegen cross-check over %d positions (%d proc, seed %d)"
            % (count, nproc, seed))

    if nproc == 1:
        chunks = [(count, seed)]
    else:
        size = max(500, count // (nproc * 8))
        chunks = []
        remaining = count
        while remaining > 0:
            take = min(size, remaining)
            chunks.append((take, seed * 1000003 + len(chunks)))
            remaining -= take

    stats = dict.fromkeys(STAT_KINDS, 0)
    disagreements = []
    done = empty = 0
    started = time.time()

    def absorb(result):
        nonlocal done, empty
        n, s, d, e = result
        done += n
        empty += e
        disagreements.extend(d)
        for k in STAT_KINDS:
            stats[k] += s[k]

    if nproc == 1:
        absorb(crosscheck_chunk(chunks[0]))
    else:
        with multiprocessing.Pool(nproc) as pool:
            noisy = not quiet and count >= 20000
            for result in pool.imap_unordered(crosscheck_chunk, chunks):
                absorb(result)
                if noisy:
                    rate = done / max(1e-9, time.time() - started)
                    left = (count - done) / max(rate, 1e-9)
                    print("    %d/%d  %.0f pos/s  eta %dm%02ds"
                          % (done, count, rate, left // 60, left % 60),
                          flush=True)

    secs = time.time() - started
    ok = check("generators agree over %d positions" % count, not disagreements,
               "%d disagreements" % len(disagreements))
    for fen, why in disagreements[:3]:
        print("    %s\n%s" % (why, fen))
    print("        %d positions in %.1fs (%.0f/s), %d terminal; %s"
          % (done, secs, done / max(secs, 1e-9), empty,
             ", ".join("%s=%d" % kv for kv in sorted(stats.items()))))
    for kind in STAT_KINDS:
        check("cross-check exercised %s" % kind, stats[kind] > 0)
    return ok


# --- main -------------------------------------------------------------------

def banner():
    import platform
    print("== Tetrarch selftest ==\n")
    bits = ["python %s" % platform.python_version(),
            "%s %s" % (platform.system(), platform.machine())]
    if HAVE_C:
        bits.append("C core loaded")
    else:
        bits.append("NO C CORE -- run ./setup.sh")
    print(" | ".join(bits))


def test_match_log_header():
    section("match.py log header (instrument pooling)")
    import subprocess

    root = os.path.dirname(os.path.abspath(__file__))

    def log(path, go, mode, scores):
        with open(path, "w") as fh:
            fh.write(json.dumps({"header": 1, "go": go, "mode": mode,
                                 "book_sha256": None}) + "\n")
            for i, s in enumerate(scores):
                rec = {"index": i, "opening": i // 4, "rotation": i % 4,
                       "score": s, "reason": "checkmate", "plies": 40}
                if mode == "ffa":
                    rec["mode"] = "ffa"
                fh.write(json.dumps(rec) + "\n")

    def summarise(path):
        return subprocess.run(
            [sys.executable, os.path.join(root, "match.py"),
             "--summarise", path],
            cwd=root, capture_output=True, text=True)

    with tempfile.TemporaryDirectory() as d:
        nodes = os.path.join(d, "nodes.jsonl")
        timed = os.path.join(d, "timed.jsonl")
        ffa = os.path.join(d, "ffa.jsonl")
        log(nodes, "go nodes 20000", "teams", [1.0, 0.0, 0.5, 0.5])
        log(timed, "go movetime 200", "teams", [1.0, 0.0, 0.5, 0.5])
        log(ffa, "go nodes 20000", "ffa", [0.5, 0.5, 0.5, 0.5])

        check("a single-instrument log summarises",
              summarise(nodes).returncode == 0)

        # Doctrine's hardest line -- different instruments cannot be pooled --
        # had no enforcement anywhere, and concatenating two tranches of one
        # campaign is the obvious thing to do with two files. The tool used to
        # answer the mixture with one confident Elo.
        for name, a, b, what in (("instrument", nodes, timed, "movetime"),
                                 ("mode", nodes, ffa, "ffa")):
            mixed = os.path.join(d, "mixed_%s.jsonl" % name)
            with open(mixed, "w") as fh:
                for src in (a, b):
                    fh.write(open(src).read())
            run = summarise(mixed)
            check("summarise refuses a log pooling two values of %s" % name,
                  run.returncode != 0 and what in run.stderr,
                  (run.stderr.strip().splitlines() or ["no message"])[0][:70])

        # Two nets are two experiments. One confident Elo over both measured
        # neither.
        def tranche(path, seed, **header):
            with open(path, "w") as fh:
                fh.write(json.dumps(dict(
                    {"header": 1, "go": "go nodes 20000", "mode": "teams",
                     "book_sha256": None, "hash": 16, "net_a": "a.nnue",
                     "opt_a": [], "workers": 9}, **header)) + "\n")
                for i, s in enumerate([1.0, 0.0, 0.5, 0.5] * 2):
                    fh.write(json.dumps(
                        {"index": i, "opening": seed + i // 4,
                         "rotation": i % 4, "score": s, "reason": "checkmate",
                         "plies": 40}) + "\n")
            return open(path).read()

        def pooled(*texts):
            path = os.path.join(d, "pooled.jsonl")
            with open(path, "w") as fh:
                fh.write("".join(texts))
            return summarise(path)

        part = os.path.join(d, "part.jsonl")
        one = tranche(part, 100)
        check_all("summarise refuses to pool two experiments",
                  [(key, pooled(one, tranche(part, 200, **{key: value}))
                    .returncode != 0)
                   for key, value in (("net_a", "b.nnue"), ("hash", 64),
                                      ("opt_a", ["LMR=false"]))])
        run = pooled(one, tranche(part, 200, workers=48))
        check("a second tranche on another box is pooled, with a warning",
              run.returncode == 0 and "4 complete rotations" in run.stdout
              and "worker counts" in run.stderr, run.stderr[-90:])
        run = pooled(one, one)
        check("the same seed twice counts once, and is named",
              "2 complete rotations" in run.stdout
              and "INCOMPLETE" not in run.stdout
              and "8 games repeat" in run.stderr, run.stderr[-90:])
        # A tranche that crashed and was run again: the games without a score
        # must not hide the good ones.
        lost = "".join(line.replace(": 1.0,", ": null,").replace(
            ": 0.5,", ": null,").replace(": 0.0,", ": null,")
            for line in one.splitlines(True))
        run = pooled(lost, one)
        check("a game without a score does not hide its second run",
              "2 complete rotations" in run.stdout, run.stdout[-200:])
        run = pooled(one, tranche(part, 200, net_a="/x/nets/a.nnue"))
        check("the same net under another path is pooled",
              run.returncode == 0 and "4 complete rotations" in run.stdout
              and "only the file names" in run.stderr, run.stderr[-90:])
        digest = [tranche(part, seed, net_a_sha256=sha, net_b_sha256=None)
                  for seed, sha in ((100, "1" * 64), (200, "2" * 64))]
        check("two nets under one name are not",
              pooled(*digest).returncode != 0)
        text = open(nodes).read()
        run = pooled(text)
        check("one rotation has no margin", "+/- inf" in run.stdout,
              run.stdout.splitlines()[1])

        # An old log has no header. It must still summarise -- there are real
        # ones in docs/AB.md's campaigns -- and must say that it cannot be
        # checked for a mixture.
        legacy = os.path.join(d, "legacy.jsonl")
        with open(legacy, "w") as fh:
            fh.writelines(open(nodes).readlines()[1:])
        run = summarise(legacy)
        check("a headerless log still summarises", run.returncode == 0)
        check("and says its instrument is unknown",
              "no header line" in run.stderr)

    # --- one engine crash must not take the rest of the run with it --------
    # A process that died stayed in the worker's engine cache, so every later
    # game in that worker came back "engine start: BrokenPipeError": one crash
    # in game 2 lost 11 of 12 games. The fixture plays the first legal move
    # and exits on its 5th `go`, so EVERY game it is in ends on its crash --
    # what must not happen is a game that never starts.
    import match
    with tempfile.TemporaryDirectory() as d:
        flaky = os.path.join(d, "flaky.py")
        with open(flaky, "w") as fh:
            fh.write(FLAKY_ENGINE)
        cmd = "%s %s %s" % (sys.executable, flaky, root)
        records = []
        try:
            for job in [(i, 3 + i // 4, i % 4, "classic", MODE_TEAMS, 4,
                         match.RANDOM_ENGINE, cmd, "go nodes 100", i, False,
                         None, None, 16, (), ()) for i in range(6)]:
                records.append(match.play_game(job))
        finally:
            for engine in match._ENGINE_CACHE.values():
                if engine is not match.RANDOM_ENGINE:
                    engine.close()
            match._ENGINE_CACHE.clear()
        starts = [r for r in records if r and r.get("error")]
        crashes = [r for r in records
                   if r and "engine failure" in (r.get("reason") or "")]
        check("an engine that died is replaced for the next game",
              not starts and len(crashes) == len(records),
              "%d engine-start errors, %d crashes scored, of %d games"
              % (len(starts), len(crashes), len(records)))


#: A protocol-speaking engine that plays its first legal move and exits on its
#: fifth `go`. argv[1] is the repo root.
FLAKY_ENGINE = '''
import sys
sys.path.insert(0, sys.argv[1])
from tetrarch.board import Board, MODE_TEAMS, MODE_FFA, move_str
from tetrarch import movegen as gen, game

mode, board, gos = MODE_TEAMS, None, 0
for line in sys.stdin:
    parts = line.split()
    if not parts:
        continue
    if parts[0] == "uci":
        print("uciok", flush=True)
    elif parts[0] == "isready":
        print("readyok", flush=True)
    elif parts[:4] == ["setoption", "name", "Mode", "value"]:
        mode = MODE_FFA if parts[4] == "ffa" else MODE_TEAMS
    elif parts[0] == "position":
        board = Board.from_fen4(parts[2], mode)
        if "moves" in parts:
            for token in parts[parts.index("moves") + 1:]:
                game.play_token(board, token)
    elif parts[0] == "go":
        gos += 1
        if gos == 5:
            sys.exit(1)
        print("bestmove %s" % move_str(gen.gen_legal(board)[0]), flush=True)
    elif parts[0] == "quit":
        break
'''


def test_match_strict():
    section("match.py plays what it was told to, or nothing")
    if not HAVE_C:
        return
    import contextlib
    import io
    import subprocess
    import match
    import uci as uci_mod

    # A typo used to be dropped without a word: the match ran, and its log
    # named an option or a net that was never active.
    root = os.path.dirname(os.path.abspath(__file__))
    cmd = "%s %s" % (sys.executable, os.path.join(root, "uci.py"))
    v5 = os.path.join(root, "nets", "net-v5.nnue")
    typo = os.path.join(SCRATCH, "tetrarch_typo_bundle.txt")
    with open(typo, "w") as fh:
        fh.write("classsic %s\n" % v5)
    refused = []
    for label, net, opts, size in (
            ("a misspelled option", v5, (("NulMove", "false"),), 1),
            ("a misspelled boolean", v5, (("NullMove", "ture"),), 1),
            ("a number out of range", v5, (("LMPBase", "100"),), 1),
            ("a net that is not there", v5 + "x", (), 1),
            ("a misspelled setup in a bundle", typo, (), 1),
            ("a hash out of range", v5, (), 70000)):
        try:
            match.UciEngine(cmd, "classic", MODE_TEAMS, size, net, opts).close()
            refused.append((label, False))
        except RuntimeError:
            refused.append((label, True))
    os.remove(typo)
    run = subprocess.run([sys.executable, "match.py", "1", "--depth", "1",
                          "--opt-a", "NullMove=", "--log",
                          os.path.join(SCRATCH, "tetrarch_empty.jsonl")],
                         cwd=root, capture_output=True, text=True, timeout=60)
    refused.append(("an option without a value", run.returncode == 2))
    check_all("refused before the first move", refused)
    # A silent engine blocked its worker for good: on a clock too, because the
    # clock is only charged once the answer is there.
    with tempfile.TemporaryDirectory() as d:
        mute = os.path.join(d, "mute.py")
        with open(mute, "w") as fh:
            fh.write("import os, sys, time\n"
                     "open(sys.argv[0] + '.pid', 'w').write(str(os.getpid()))\n"
                     "for line in sys.stdin:\n"
                     "    if line.strip() == 'uci': print('uciok', flush=True)\n"
                     "    if line.strip() == 'isready':"
                     " print('readyok', flush=True)\n"
                     "time.sleep(20)\n")        # hung: outlives its stdin
        engine = match.UciEngine("%s %s" % (sys.executable, mute), "classic",
                                 MODE_TEAMS)
        grace, match.MOVE_GRACE = match.MOVE_GRACE, 0.3
        try:
            engine.bestmove("x", [], "go movetime 100")
            silent = "answered"
        except RuntimeError as exc:
            silent = str(exc)
        finally:
            match.MOVE_GRACE = grace
            engine.close()
        check("a silent engine is given up", "did not answer" in silent, silent)

        # Behind a shell, as `cd x && ...` and the bridges start it: killing
        # only the shell left the engine running.
        engine = match.UciEngine("cd . && %s %s; true" % (sys.executable, mute),
                                 "classic", MODE_TEAMS)
        engine._kill()
        engine.close()
        pid, alive = int(open(mute + ".pid").read()), True
        for _ in range(20):                     # init needs a moment to reap it
            try:
                os.kill(pid, 0)
            except OSError:
                alive = False
                break
            time.sleep(0.05)
        check("and killed with what it started", not alive, "pid %d" % pid)

        # It starts once, for the test before the match, and never again: no
        # game gets a score, and that used to exit with 0.
        flag = os.path.join(d, "started")
        run = subprocess.run(
            [sys.executable, "match.py", "1", "--depth", "1", "--quiet",
             "--log", os.path.join(d, "none.jsonl"), "--engine-a",
             "test -e %s && exit 3; touch %s; exec %s uci.py"
             % (flag, flag, sys.executable)],
            cwd=root, capture_output=True, text=True, timeout=60)
        with open(os.path.join(d, "none.jsonl")) as fh:
            lost = [g for g in map(json.loads, fh)
                    if "engine start" in g.get("error", "")]
        check("a match without one scored game does not exit 0",
              run.returncode == 1 and len(lost) == 4,
              "exit %d, %d games lost" % (run.returncode, len(lost)))

        # An engine without the Setup option is still an engine.
        plain = os.path.join(d, "plain.py")
        with open(plain, "w") as fh:
            fh.write("import sys\nfor line in sys.stdin:\n"
                     "    w = line.split()\n"
                     "    if w[:1] == ['uci']: print('uciok', flush=True)\n"
                     "    if w[:1] == ['isready']: print('readyok', flush=True)\n"
                     "    if w[:1] == ['setoption']:"
                     " print('info string unknown option:', w[2], flush=True)\n")
        engine = match.UciEngine("%s %s" % (sys.executable, plain), "classic",
                                 MODE_TEAMS)
        try:
            engine.newgame("modern")
            plays = "accepted"
        except RuntimeError as exc:
            plays = str(exc)
        engine.close()
        check("an engine without a Setup or Net option is accepted",
              plays == "accepted", plays)
        try:
            match.UciEngine("%s %s" % (sys.executable, plain), "classic",
                            MODE_TEAMS, net=v5).close()
            plays = "accepted"
        except RuntimeError as exc:
            plays = str(exc)
        check("but not when a net was named for it",
              "unknown option: Net" in plays, plays)
    check("the wait follows the instrument",
          [round(match.move_timeout(go) - match.MOVE_GRACE, 3) for go in
           ("go movetime 200", "go rtime 5000 btime 9000 rinc 0 binc 0")]
          == [0.2, 9.0] and match.move_timeout("go nodes 20000") == 600.0)
    run = subprocess.run([sys.executable, "match.py", "1", "--depth", "1",
                          "--quiet", "--log",
                          os.path.join(SCRATCH, "tetrarch_dead.jsonl"),
                          "--engine-a", "exit 3"],
                         cwd=root, capture_output=True, text=True, timeout=60)
    check("and a match that cannot start does not exit 0",
          run.returncode == 1 and "cannot play" in run.stderr,
          "%d %s" % (run.returncode, run.stderr[-80:]))
    engine = match.UciEngine(cmd, "classic", MODE_TEAMS, 1, v5,
                             (("nullmove", "false"), ("LMPBase", "32")))
    move = engine.bestmove(start_board("classic").to_fen4().replace("\n", ""),
                           [], "go depth 1")
    engine.close()
    check("a valid configuration still plays", move not in (None, "0000"), move)

    # A book mixes the setups and a bundle picks the net by setup, so the
    # engine has to hear each game's own. It got the run's --setup, and played
    # modern openings with the net for classic.
    engine = match.UciEngine(cmd, "classic", MODE_TEAMS, 1,
                             os.path.join(root, "nets", "bundle.txt"))
    said = []
    for setup in ("modern", "classic"):
        engine.newgame(setup)
        said.append(" ".join(engine.seen))
    engine.close()
    named = uci_mod.load_bundle(uci_mod.DEFAULT_BUNDLE)
    check("a bundle plays each game with the net for its setup",
          all(os.path.basename(named[(MODE_TEAMS, s)]) in text
              for s, text in zip(("modern", "classic"), said)), repr(said))

    # The ranges `uci` prints are the ones setoption clamps to.
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        uci_mod.Engine().cmd_uci([])
    declared = {}
    for line in out.getvalue().splitlines():
        words = line.split()
        if " type spin " in line:
            declared[words[2].lower()] = (int(words[words.index("min") + 1]),
                                          int(words[words.index("max") + 1]))
    check("every spin option is clamped to the range it declares",
          declared == uci_mod.SPINS, str(set(declared) ^ set(uci_mod.SPINS)))
    core.unload_net()


def test_stale_library():
    section("a library that is not built from the source beside it is refused")
    if not HAVE_C:
        return
    import subprocess
    root = os.path.dirname(os.path.abspath(__file__))
    edited = os.path.join(SCRATCH, "edited.c")
    with open(core.SRC_PATH, "rb") as handle:
        source = handle.read()
    with open(edited, "wb") as handle:
        handle.write(source + b"\n")
    code = ("import sys\n"
            "from tetrarch import core\n"
            "core.SRC_PATH = sys.argv[1]\n"
            "core.load()\n"
            "print('loaded')\n")
    # TETRARCH_LIB names another build on purpose, so it is not checked. Here
    # it names the same file, to change nothing but the check.
    plain = {k: v for k, v in os.environ.items() if k != "TETRARCH_LIB"}
    built = os.path.join(root, "build", core._LIBNAME)
    got = {}
    for name, path, env in (
            ("own source", core.SRC_PATH, plain),
            ("edited source", edited, plain),
            ("no source", os.path.join(SCRATCH, "no-such.c"), plain),
            ("edited source, library named", edited,
             dict(plain, TETRARCH_LIB=built))):
        run = subprocess.run([sys.executable, "-c", code, path], cwd=root,
                             env=env, capture_output=True, text=True)
        got[name] = ("loaded" if run.returncode == 0
                     else "stale" if "is stale" in run.stderr else run.stderr)
    check("only an edited source is refused",
          got == {"own source": "loaded", "edited source": "stale",
                  "no source": "loaded",
                  "edited source, library named": "loaded"}, repr(got))

    class Older(core._Names):
        """A library from before the hash."""

        def __getattr__(self, name):
            if name == "tt_src_id":
                raise AttributeError(name)
            return super().__getattr__(name)

    core._declare(Older())
    check("a named build from before the hash is accepted, as one without it",
          core._id_of(Older()) == "")
    import re
    with open(core.__file__) as handle:
        used = set(re.findall(r"\.(tt_[a-z_0-9]+)", handle.read()))
    names = core.symbols()
    check("the Windows check asks for every function, the built names too",
          "tt_set_null_move" in names and "tt_search" in names
          and all(hasattr(core.load(), n) for n in names)
          and used <= set(names),
          "%d names, not declared: %s" % (len(names), used - set(names)))


def test_hash_size():
    section("Hash says what it could not do")
    if not HAVE_C:
        return
    import uci as uci_mod
    engine = uci_mod.Engine()
    was, limits = engine.hash_mb, uci_mod.SPINS["hash"]

    def told(value):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.cmd_setoption(["name", "Hash", "value", str(value)])
        return out.getvalue().strip()

    try:
        check("a size in range is taken without a word",
              told(4) == "" and engine.hash_mb == 4)
        low = told(0)
        check("a size out of range is cut, and says so",
              engine.hash_mb == 1 and "using 1" in low, low)
        # More than any machine has, past the clamp.
        uci_mod.SPINS["hash"] = (1, 2 ** 31 - 1)
        full = told(2 ** 31 - 1)
        check("memory that is not there leaves the table as it was",
              engine.hash_mb == 1 and "keeping 1 MB" in full
              and core.load().tt_size() > 0, full)
    finally:
        uci_mod.SPINS["hash"] = limits
        core.set_hash(was)


def test_threads():
    section("more than one thread")
    if not HAVE_C:
        return
    import ctypes
    import uci as uci_mod
    from tetrarch import nnue
    lib = core.load()
    check("one thread by default", core.threads() == 1)
    try:
        core.set_threads(3)
        first, second = core._copies
        # Everything turned from its default has to arrive in a copy, and a
        # switch set in a copy must not be the first library's.
        was = {n: getattr(lib, "tt_get_" + n)() for n in core._switches()}
        pairs = (ctypes.c_int * 8)()
        lib.tt_param_pairs(pairs, 0)
        stood = list(pairs)
        for n, v in was.items():
            getattr(lib, "tt_set_" + n)(1 - v)
        lib.tt_param_pairs((ctypes.c_int * 8)(*[v + 1 for v in stood]), 1)
        try:
            apart = all(getattr(first.lib, "tt_get_" + n)() == v
                        for n, v in was.items())
            first.sync()
            first.lib.tt_param_pairs(pairs, 0)
            came = [n for n, v in was.items()
                    if getattr(first.lib, "tt_get_" + n)() != 1 - v]
        finally:
            for n, v in was.items():
                getattr(lib, "tt_set_" + n)(v)
            lib.tt_param_pairs((ctypes.c_int * 8)(*stood), 1)
        check("a copy has switches of its own, and takes over all of them",
              apart and not came and len(was) >= 20
              and list(pairs) == [v + 1 for v in stood],
              "%d switches, not taken: %r" % (len(was), came))

        # A copy searching alone is the same search: net, table and switches.
        differ = []
        for mode, name in ((MODE_TEAMS, "net-v5.nnue"),
                           (MODE_FFA, "net-ffa3.nnue"), (MODE_TEAMS, None)):
            if name:
                core.load_net(nnue.Net.load(os.path.join(
                    os.path.dirname(uci_mod.DEFAULT_NET), name)))
            else:
                core.unload_net()
            root, seen = core.Root(start_board("modern", mode)), []
            for one in (lib, second.lib, lib):
                core.clear_hash()
                second.sync()
                one.tt_set_rep_history(root.reps, 0)
                one.tt_set_root_hint(0)
                out = core.TtResult()
                for depth in range(1, 6):
                    one.tt_search(ctypes.byref(root.cb), depth, 0,
                                  ctypes.byref(out))
                    seen.append((out.nodes, out.score, out.best))
            if not seen[:5] == seen[5:10] == seen[10:]:
                differ.append(name)
        check("a copy alone searches the first library's tree", not differ,
              repr(differ))

        # The first thread's score is a real one, the others did work, and
        # they are gone when the move comes back.
        b = start_board("classic")
        core.clear_hash()
        alive = threading.active_count()
        r = search.search(b, search.Limits(movetime=300))
        check("three threads play a legal move and all of them search",
              r.best in fast.gen_legal(b) and r.helped > 0
              and threading.active_count() == alive,
              "%d nodes, %d by the others" % (r.nodes, r.helped))

        # With nothing that prunes, and nobody deeper than the first thread, the
        # score is the one-thread score. Mates may end a depth sooner.
        saved = [(setter, getter()) for _n, setter, getter in INEXACT_TOGGLES]
        differ, compared, orders = [], 0, 0
        try:
            for setter, _was in saved:
                setter(False)
            for index in range(60):
                b = _sparse_teams(random.Random(97000 + index))
                if game.next_out(b) or not fast.has_legal(b):
                    continue
                got = []
                for count in (1, 3):
                    core.set_threads(count)
                    core.clear_hash()
                    got.append(search.search(b, search.Limits(depth=4,
                                                              max_depth=4)))
                one, many = got
                compared += 1
                orders += one.nodes != many.nodes
                if one.score != many.score and abs(one.score) < 90000:
                    differ.append((one.score, many.score, b.to_fen4()))
        finally:
            for setter, was_on in saved:
                setter(was_on)
        check("three threads find the score that one finds",
              not differ and compared > 20 and orders > 0,
              "%d boards, %d with other node counts, %r"
              % (compared, orders, differ[:1]))

        # The clock: the move uses its time, and no more than it.
        core.set_threads(3)
        spent, b = [], start_board("classic", MODE_FFA)
        for ms in (60, 120, 240):
            core.clear_hash()
            at = time.perf_counter()
            r = search.search(b, search.Limits(movetime=ms))
            spent.append(((time.perf_counter() - at) * 1000 / ms, r.depth))
        check("three threads stop at the deadline",
              all(share < 2 for share, _d in spent)
              and all(d >= 2 for _s, d in spent),
              ", ".join("%.2f of the time, depth %d" % x for x in spent))

        # A thread that cannot start leaves no other one running.
        real, calls = core._Copy.sync, []

        def failing(copy):
            calls.append(copy)
            if len(calls) == 2:
                raise core.CoreUnavailable("no memory")
            return real(copy)

        core._Copy.sync = failing
        try:
            search.search(b, search.Limits(movetime=200))
            raised = False
        except core.CoreUnavailable:
            raised = True
        finally:
            core._Copy.sync = real
        check("a failed start stops the threads that did start",
              raised and threading.active_count() == alive)

        # Two stores mixed in one entry must read as a miss, not as a score.
        core.set_threads(1)
        core.clear_hash()
        clean = core.search(b, 6)
        fresh = (clean.nodes, clean.score, clean.best)
        words = (ctypes.c_uint64 * (3 * lib.tt_size())).from_address(
            lib.tt_where())
        full = 0
        for i in range(0, len(words), 3):
            if words[i]:
                full += 1
                words[i + 1 + i % 2] ^= 1 << 20
        again = core.search(b, 6)
        check("an entry with words of two stores is a miss",
              (again.nodes, again.score, again.best) == fresh and full > 100,
              "%d entries, %d nodes against %d" % (full, again.nodes, fresh[0]))
    finally:
        core.set_threads(1)
        core.unload_net()


def test_option_wiring():
    section("each option drives its own switch")
    if not HAVE_C:
        return
    import contextlib
    import io
    import uci as uci_mod
    engine = uci_mod.Engine()

    def say(name, value):
        engine.cmd_setoption(["name", name, "value", str(value)])

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        engine.cmd_uci([])
    declared = {}
    for line in out.getvalue().splitlines():
        words = line.split()
        if words[:2] == ["option", "name"] and words[4] in ("check", "spin"):
            declared[words[2]] = (words[4], words[6])

    # What each option is meant to move, read back from where the search reads
    # it. This is the path of `match.py --opt-a`: a name that drives the wrong
    # switch is an A/B of something else.
    getters = {
        "Killers": core.killers_enabled, "History": core.history_enabled,
        "HistoryMalus": core.history_malus_enabled,
        "PVS": core.pvs_enabled, "LMR": core.lmr_enabled,
        "LMP": core.lmp_enabled, "LazyEval": core.lazy_eval_enabled,
        "QSEvasions": core.qs_evasions_enabled,
        "NullMove": core.null_move_enabled, "RFP": core.rfp_enabled,
        "FFAKillers": core.ffa_killers_enabled,
        "FFALMR": core.ffa_lmr_enabled, "FFALMP": core.ffa_lmp_enabled,
        "FFAPointsGoal": core.ffa_points_goal_enabled,
        "FFARepPoints": core.ffa_rep_points_enabled,
        "FFAMateAtOnce": core.ffa_mate_at_once_enabled,
        "FFAQuiesce": core.ffa_quiesce_enabled,
        "FFATempo": core.ffa_tempo_enabled,
        "FFATT": core.ffa_tt_enabled,
        "Repetitions": core.rep_detect_enabled,
        "SEEOrder": core.see_order_enabled,
        "SEEPrune": core.see_prune_enabled, "Mobility": core.mobility_enabled,
        "PartialDepth": lambda: search.PARTIAL_DEPTH,
        "FFAPartialDepth": lambda: search.FFA_PARTIAL_DEPTH,
        "TimeFraction": lambda: round(search.NEXT_DEPTH_FRACTION * 100),
        "FFATimeFraction": lambda: round(search.FFA_NEXT_DEPTH_FRACTION * 100),
        "MultiPV": lambda: engine.multipv, "Hash": lambda: engine.hash_mb,
        "Threads": core.threads}
    # The function of the C library that each of them has to call. Reading a
    # switch back is not enough: a setter and a getter that are wrong together
    # agree with each other.
    calls_c = {
        "Killers": "killers", "History": "history",
        "HistoryMalus": "history_malus", "PVS": "pvs",
        "LMR": "lmr", "LMP": "lmp", "LazyEval": "lazy_eval",
        "QSEvasions": "qs_evasions", "NullMove": "null_move", "RFP": "rfp",
        "FFAKillers": "ffa_killers", "FFALMR": "ffa_lmr",
        "FFALMP": "ffa_lmp", "FFAPointsGoal": "ffa_points_goal",
        "FFARepPoints": "ffa_rep_points",
        "FFAMateAtOnce": "ffa_mate_at_once", "FFAQuiesce": "ffa_quiesce",
        "FFATempo": "ffa_tempo",
        "FFATT": "ffa_tt",
        "Repetitions": "rep_detect", "SEEOrder": "see_order",
        "SEEPrune": "see_prune", "Mobility": "mobility"}
    # These travel in pairs and have no getters.
    pairs = {"tt_set_lmr_params": ("LMRMinDepth", "LMRMinMove"),
             "tt_set_lmp_params": ("LMPMaxDepth", "LMPBase"),
             "tt_set_null_params": ("NullMoveMinDepth", "NullMoveR"),
             "tt_set_rfp_params": ("RFPMaxDepth", "RFPMargin")}
    covered = set(getters) | {n for names in pairs.values() for n in names}
    check("every check and spin option is in this test",
          covered == set(declared), repr(covered ^ set(declared)))

    def state():
        return {name: get() for name, get in getters.items()}

    base = state()
    check("the defaults `uci` declares are the engine's",
          all(str(v).lower() == declared[n][1] for n, v in base.items()),
          repr([n for n, v in base.items()
                if str(v).lower() != declared[n][1]]))
    wrong = []
    try:
        for name in getters:
            new = (7 if declared[name][0] == "spin"
                   else "false" if base[name] else "true")
            say(name, new)
            now = state()
            if ({k for k in now if now[k] != base[k]} != {name}
                    or str(now[name]).lower() != str(new)):
                wrong.append((name, new, now[name]))
            say(name, declared[name][1])
        check("a value moves its own switch and no other",
              not wrong and state() == base, repr(wrong))

        # The library is swapped for one that only notes its calls.
        calls = []

        class Notes:
            def __getattr__(self, name):
                def call(*values):
                    if name.startswith(("tt_set_", "tt_alloc")):
                        calls.append((name, values))
                    return 1
                return call

        real, core._lib = core._lib, Notes()
        try:
            wrong = []
            for name in getters:
                want = [("tt_set_" + calls_c[name], (v,)) for v in (1, 0)] \
                    if name in calls_c else []
                del calls[:]
                if name in calls_c:
                    say(name, "true")
                    say(name, "false")
                elif name == "Hash":
                    say(name, 7)
                    want = [("tt_alloc", (7,))]
                else:
                    say(name, declared[name][1])
                if calls != want:
                    wrong.append((name, list(calls)))
            check("each option calls its own function of the C library",
                  not wrong, repr(wrong))
            wrong = []
            for setter, names in pairs.items():
                default = [int(declared[n][1]) for n in names]
                for i, name in enumerate(names):
                    want = list(default)
                    want[i] += 1
                    del calls[:]
                    say(name, want[i])
                    say(name, default[i])
                    if calls != [(setter, tuple(want)),
                                 (setter, tuple(default))]:
                        wrong.append((name, list(calls)))
            check("a search number lands in its own argument", not wrong,
                  repr(wrong))
        finally:
            core._lib = real

        # And from the setter into the tree: another value searches other
        # nodes, the default brings the old count back.
        core.unload_net()
        board = start_board("modern", MODE_TEAMS)
        for token in ("h2h3", "b7c7", "g13g12", "m8l8"):
            game.play_token(board, token)

        def nodes():
            core.clear_hash()
            return core.search(board, 5).nodes

        want, dead = nodes(), []
        for name, value in (("LMRMinDepth", 5), ("LMRMinMove", 12),
                            ("LMPMaxDepth", 1), ("LMPBase", 20),
                            ("NullMoveMinDepth", 5), ("NullMoveR", 1),
                            ("RFPMaxDepth", 1), ("RFPMargin", 700)):
            say(name, value)
            other = nodes()
            say(name, declared[name][1])
            if other == want or nodes() != want:
                dead.append((name, other))
        check("each search number reaches the tree and is restored", not dead,
              "%d nodes by default, %r" % (want, dead))
    finally:
        for name, (_kind, default) in declared.items():
            say(name, default)


def test_protocol_inputs():
    section("inputs the protocol must not act on")
    if not HAVE_C:
        return
    import contextlib
    import io
    import uci as uci_mod
    from tetrarch.search import Limits

    def say(engine, *lines):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for line in lines:
                words = line.split()
                try:
                    getattr(engine, "cmd_" + words[0])(words[1:])
                except ValueError:      # main() prints it and reads on
                    pass
        return out.getvalue().splitlines()

    engine = uci_mod.Engine()
    said = say(engine, "position startpos moves h2h3",
               "position fen4 garbage", "go depth 1")
    check("go after a rejected position answers 0000, not the old board",
          said[-1] == "bestmove 0000", said[-1])
    said = say(engine, "position startpos", "go depth 1")
    check("and the next valid position is searched again",
          said[-1] not in ("bestmove 0000", ""), said[-1])
    said = say(engine, "go nodes 0")
    check("go nodes 0 is not an unlimited search",
          said[-1].startswith("bestmove")
          and any("taken as 1" in line for line in said), str(said[-2:]))
    core.unload_net()

    # 1+10 on move 1 asked for 7,540 ms of a 1,000 ms clock.
    check("a move never asks for more than half the clock",
          Limits(clock=1000, inc=10000).budget_ms() == 500
          and Limits(clock=500, inc=2000).budget_ms() == 250)
    check("and an ordinary clock keeps its budget",
          Limits(clock=50000, inc=200).budget_ms() == 2150)


def test_bench_tooling():
    section("bench.py instruments")
    import subprocess

    # --profile was dead for every commit between the FFA search landing and
    # this check: `DEPTH_DELTA.get(label, 0)` went into a loop written
    # `for _, mode, fen in POSITIONS`, so it raised UnboundLocalError before
    # printing anything. Nothing ran it, so nothing noticed. The engine's
    # highest-value track is NPS, and it spent that whole time with one of its
    # two profilers throwing and the other one misparsing.
    root = os.path.dirname(os.path.abspath(__file__))
    run = subprocess.run([sys.executable, os.path.join(root, "bench.py"),
                          "--profile", "--depth", "3", "--iters", "200"],
                         cwd=root, capture_output=True, text=True)
    check("bench.py --profile runs", run.returncode == 0,
          (run.stderr.strip().splitlines() or ["no output"])[-1]
          if run.returncode else "exit 0")
    check("and reports a search line", "search:" in run.stdout,
          "%d bytes of output" % len(run.stdout))
    run = subprocess.run([sys.executable, os.path.join(root, "bench.py"),
                          "--rounds", "0"], cwd=root, capture_output=True,
                         text=True)
    check("bench.py --rounds 0 is refused, not an IndexError",
          run.returncode == 2 and "at least 1" in run.stderr,
          (run.stderr.strip().splitlines() or ["exit %d" % run.returncode])[-1])

    # The contract the loop variable carries: `profile` and `search_round`
    # must search the same tree. If `profile` loses the label it cannot apply
    # DEPTH_DELTA, so the FFA position runs three plies deeper and the totals
    # diverge -- which is what the two functions disagreeing would mean.
    import bench
    core.clear_hash()
    want, _, _ = bench.search_round(3)
    _, got, _, _ = bench.profile(3, 200)
    check("profile and search_round search the same tree",
          got == want, "%d nodes vs %d" % (got, want))
    check("DEPTH_DELTA only names real positions",
          set(bench.DEPTH_DELTA) <= {label for label, _, _ in bench.POSITIONS},
          "%s" % sorted(bench.DEPTH_DELTA))

    # --sample used to parse the CALL GRAPH and print it as self time. The
    # summary table is name-then-count, the call graph is count-then-name, so
    # the old pattern matched none of the former and an arbitrary subset of
    # the latter -- and inverted the ranking, reporting qsearch as the hot
    # function when it is 3%. The fixture carries both tables, with a planted
    # call-graph-only name that must NOT appear in the result.
    fixture = "\n".join([
        "Call graph:",
        "    5000 Thread_1",
        "      + 4000 qsearch  (in libtetrarch.so) + 12  [0x100]",
        "      + ! : 2500 callgraph_only  (in libtetrarch.so) + 4  [0x200]",
        "",
        "Sort by top of stack, same collapsed (when >= 5):",
        "        nnue_eval_for  (in libtetrarch.so)        2781",
        "        tt_gen_pseudo  (in libtetrarch.so)        1381",
        "        qsearch  (in libtetrarch.so)        206",
        "        __bzero  (in libsystem_platform.dylib)        36",
        "",
        "Binary Images:",
        "       0x100 -  0x200 libtetrarch.so",
    ])
    rows, lib_n, all_n = bench.parse_sample_selftime(fixture)
    check("the sampler reads the self-time table, not the call graph",
          rows == {"nnue_eval_for": 2781, "tt_gen_pseudo": 1381, "qsearch": 206},
          "%s" % sorted(rows))
    check("and never reports a call-graph-only frame",
          "callgraph_only" not in rows)
    check("and accounts for every sample it saw",
          (lib_n, all_n) == (4368, 4404), "%d in lib of %d" % (lib_n, all_n))
    check("and returns nothing rather than guessing without the table",
          bench.parse_sample_selftime("Call graph:\n  10 x (in libtetrarch.so)")
          == ({}, 0, 0))


#: A Teams FEN4 carrying a DEAD seat. `position fen4` accepts it (the dead
#: field is the second) and game.resolve passes it through untouched, because
#: the seat to move still has legal moves -- so it reaches search(), which
#: refuses it on the Teams all-alive invariant (§7). One command, and it used
#: to leave the host with no `bestmove` at all.
DEAD_SEAT_FEN4 = (
    "R-0,0,0,1-1,1,1,1-1,1,1,1-0,0,0,0-0-"
    "3,yR,yN,yB,yK,yQ,yB,yN,yR,3/3,yP,yP,yP,yP,yP,yP,yP,yP,3/14/"
    "bR,bP,10,gP,gR/bN,bP,10,gP,gN/bB,bP,10,gP,gB/bK,bP,10,gP,gQ/"
    "bQ,bP,10,gP,gK/bB,bP,10,gP,gB/bN,bP,10,gP,gN/bR,bP,10,gP,gR/14/"
    "3,rP,rP,rP,rP,rP,rP,rP,rP,3/3,rR,rN,rB,rQ,rK,rB,rN,rR,3")




#: Red knight on g7 in TEAMS. Its eight destinations are f9 h9 e8 i8 e6 i6 f5
#: h5; Yellow's rook (Red's PARTNER) sits on f9 and Blue's rook (an opponent)
#: on h9, so exactly seven are reachable. A knight and not a slider, because
#: the term caps at MOBILITY_CAP and an open rook reaches the cap before the
#: distinction can show.
MOBILITY_FEN4 = ("R-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-"
                 "10,yK,3/14/14/14/14/5,yR,1,bR,6/14/bK,5,rN,6,gK/14/14/14/"
                 "14/14/3,rK,10")




def test_protocol_contracts():
    """The contracts a host relies on and nothing asserted: `go` always
    answering, the two spellings of `position startpos` agreeing, 0 not
    meaning "unlimited", and the FFA evaluation counter not reading zero."""
    section("protocol and instrument contracts")
    import subprocess
    from tetrarch import pgn4

    root = os.path.dirname(os.path.abspath(__file__))

    def uci(lines):
        return subprocess.run([sys.executable, os.path.join(root, "uci.py")],
                              cwd=root, input="\n".join(lines) + "\nquit\n",
                              capture_output=True, text=True, timeout=120)

    # --- go always answers -------------------------------------------------
    out = uci(["position fen4 " + DEAD_SEAT_FEN4, "go depth 2"]).stdout
    check("go answers with a bestmove on a position the search refuses",
          "bestmove " in out, out.strip().splitlines()[-1:] or ["no output"])

    # --- stop and isready during a search ----------------------------------
    # `go` ran on the thread reading stdin, so `stop` was never read while a
    # search ran. `go infinite`, a bare `go` and a standard host's `go wtime`
    # (wtime names no seat) each searched to depth 48 with no way out, and an
    # `isready` sent meanwhile -- which UCI says must be answered at once --
    # waited just as long. A watchdog kills the engine, so a regression reads
    # as a failed check rather than a hung ladder.
    proc = subprocess.Popen([sys.executable, os.path.join(root, "uci.py")],
                            cwd=root, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, bufsize=1)
    watchdog = threading.Timer(60, proc.kill)
    watchdog.start()

    def send(*lines):
        for text in lines:
            proc.stdin.write(text + "\n")
        proc.stdin.flush()

    def read_until(prefix):
        seen = []
        for text in proc.stdout:
            seen.append(text.strip())
            if text.startswith(prefix):
                break
        return seen

    try:
        send("position startpos", "go infinite")
        read_until("info depth 1 ")
        send("isready")
        seen = read_until("readyok")
        check("isready during go infinite is answered before any bestmove",
              seen[-1:] == ["readyok"]
              and not any(l.startswith("bestmove") for l in seen),
              seen[-1:] or "no output")
        send("stop")
        seen = read_until("bestmove")
        check("stop ends go infinite with a bestmove",
              seen[-1:] and seen[-1].startswith("bestmove h"), seen[-1:])
        # Both lines can be read before the search starts, leaving the stop
        # queued behind a search that never ends.
        send("go infinite", "stop")
        seen = read_until("bestmove")
        check("and a stop sent right behind go is not lost",
              seen[-1:] and seen[-1].startswith("bestmove"), seen[-1:])
        send("go wtime 1000 btime 1000", "stop")
        seen = read_until("bestmove")
        check("as is one behind a go whose clocks bind no seat",
              seen[-1:] and seen[-1].startswith("bestmove"), seen[-1:])
        send("go infinite")
        proc.stdin.close()
        seen = read_until("bestmove")
        proc.wait(timeout=30)
        check("end of input stops a search and the engine exits",
              seen[-1:] and seen[-1].startswith("bestmove")
              and proc.returncode == 0,
              "%s, exit %r" % (seen[-1:], proc.returncode))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        check("the stop/isready exchange completes", False, repr(exc))
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()



    # --- the two spellings of one command ----------------------------------
    # `position startpos modern` used to build a modern board and keep the
    # PREVIOUS setup's net, so it played modern with net-v5 where `position
    # modern` played it with net-v7 -- +22.15 +/- 10.81 apart by bundle.txt.
    pair = {}
    for spelling in ("position startpos modern", "position modern"):
        lines = uci([spelling, "go depth 1"]).stdout.splitlines()
        # nps and time are wall-clock, so only the score and the pv are
        # compared -- those are what the net changes.
        pair[spelling] = ([l for l in lines if " -> " in l][-1:],
                          [l.split(" nodes ")[0] + l[l.index(" pv "):]
                           for l in lines if l.startswith("info depth")])
    check("position startpos <setup> loads the same net as position <setup>",
          pair["position startpos modern"][0]
          == pair["position modern"][0],
          "%s vs %s" % (pair["position startpos modern"][0],
                        pair["position modern"][0]))
    check("and returns the same score",
          pair["position startpos modern"][1]
          == pair["position modern"][1],
          "%s vs %s" % (pair["position startpos modern"][1],
                        pair["position modern"][1]))


    # --- 0 is not "unlimited" ----------------------------------------------
    # Limits(depth=0) read through `limits.depth or limits.max_depth` searched
    # to depth 48: an overnight run with no output, no error and no progress.
    # Asserted through the production path, not by re-typing the expression:
    # search() itself must not turn depth 0 into a 48-ply search. A timeout is
    # the bug, so it is caught and reported rather than killing the section.
    try:
        run = subprocess.run(
            [sys.executable, os.path.join(root, "uci.py")], cwd=root,
            input="position startpos\ngo depth 0\nquit\n",
            capture_output=True, text=True, timeout=30)
        ok, why = "bestmove " in run.stdout, run.stdout.strip()[-60:]
    except subprocess.TimeoutExpired:
        ok, why = False, "still searching after 30s"
    check("go depth 0 returns instead of searching to depth 48", ok, why)
    for flag in ("--nodes", "--depth", "--movetime"):
        with tempfile.TemporaryDirectory() as d:
            try:
                run = subprocess.run(
                    [sys.executable, os.path.join(root, "match.py"), "1",
                     "--log", os.path.join(d, "x.jsonl"), flag, "0"],
                    cwd=root, capture_output=True, text=True, timeout=30)
                ok = run.returncode != 0 and "0 is not" in run.stderr
                why = (run.stderr.strip().splitlines()[-1:]
                       or ["exit %d" % run.returncode])
            except subprocess.TimeoutExpired:
                # `--depth 0` is the shape that costs a box: it does not
                # crash, it runs, silently, to depth 48 a move.
                ok, why = False, ["still running after 30s"]
        check("match.py %s 0 is rejected, not dispatched" % flag, ok, why)


    # --- the FFA evaluation counter ----------------------------------------
    # The counter lived only in tt_eval_bounded, which the FFA leaf never
    # calls, so every FFA search reported 0 evaluations while evaluating at
    # nearly every node -- 32% of the frozen bench sample divided by zero.
    import bench
    ffa = [(label, mode, fen) for label, mode, fen in bench.POSITIONS
           if mode == MODE_FFA]
    check("the bench still carries an FFA position to count", bool(ffa))
    for label, mode, fen in ffa:
        b = Board.from_fen4(fen, mode)
        core.clear_hash()
        r = core.search(b, 4)
        evals = core.search_evals()
        check("%s reports a non-zero evaluation count" % label, evals > 0,
              "%d evals over %d nodes" % (evals, r.nodes))
        check("and it is a plausible rate for a search with no quiescence",
              r.nodes // 2 <= evals <= r.nodes,
              "%d evals over %d nodes" % (evals, r.nodes))


    # --- pgn4.write on a start that already holds a stuck seat -------------
    # The elimination cascade ran only INSIDE the move loop, so a start
    # carrying a stuck seat lost its leading terminator: StartFen4 said the
    # stuck seat was to move while the first token belonged to the seat that
    # actually moved, and replay refused the game.
    stuck_start = (
        "R-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-"
        "3,yR,yN,yB,yK,yQ,yB,yN,yR,3/3,yP,yP,yP,yP,yP,yP,yP,yP,3/14/"
        "bR,bP,10,gP,gR/bN,bP,10,gP,gN/bB,bP,10,gP,gB/bK,bP,10,gP,gQ/"
        "bQ,bP,10,gP,gK/bB,bP,10,gP,gB/bN,bP,10,gP,gN/bR,bP,10,gP,gR/"
        "14/14/14")
    start = Board.from_fen4(stuck_start, MODE_FFA)
    check("the fixture really does start with a stuck seat",
          not fast.gen_legal(start))
    played = start.copy()
    game.resolve(played)
    moves = []
    for _ in range(3):
        legal = fast.gen_legal(played)
        moves.append(legal[0])
        played.make(legal[0])
        game.resolve(played)
    text = pgn4.write(start, moves, {"Variant": "FFA"})
    check("pgn4.write emits the leading terminator for a stuck start",
          pgn4.parse(text).tokens[0] in pgn4.TERMINATORS,
          pgn4.parse(text).tokens[:2])
    try:
        frames, _ = pgn4.replay(pgn4.parse(text))
        ok, why = len(frames) == len(pgn4.parse(text).tokens) + 1, ""
    except pgn4.Pgn4Error as exc:
        ok, why = False, str(exc)
    check("and the game it wrote replays", ok, why)

    # A FOREIGN export omits the leading terminator -- chess.com does not
    # write one -- so replay has to apply §7 itself rather than refuse.
    foreign = "\n".join(
        l for l in text.splitlines()
        if not l.startswith("1. ")) + "\n1. " + " .. ".join(
            t for t in pgn4.parse(text).tokens if t not in pgn4.TERMINATORS)
    try:
        pgn4.replay(pgn4.parse(foreign))
        ok, why = True, ""
    except pgn4.Pgn4Error as exc:
        ok, why = False, str(exc)
    check("and an export with no leading terminator replays too", ok, why)

    # --- Pgn4Error carries the ply it broke at -----------------------------
    # The GUI used a second walk of the game to find it, which applied a
    # different elimination rule and read a bare "#" as a move.
    broken = text.rstrip("\n") + " .. a1-a2\n"
    tokens = pgn4.parse(broken).tokens
    try:
        pgn4.replay(pgn4.parse(broken))
        ply = None
    except pgn4.Pgn4Error as exc:
        ply = exc.ply
    check("Pgn4Error names the ply that actually failed",
          ply == len(tokens) - 1, "ply %r of %d tokens" % (ply, len(tokens)))
    try:
        kept = len(pgn4.replay(pgn4.parse(broken), limit=ply)[0])
        ok, why = kept == len(tokens), "%d frames" % kept
    except pgn4.Pgn4Error as exc:
        ok, why = False, str(exc)
    check("and replaying to that limit keeps everything before it", ok, why)


    # --- mobility screens a teammate's square ------------------------------
    # In Teams a partner's piece has a different pc_color and is NOT
    # capturable, so "a different colour" counted moving onto it and counted
    # the ray as stopping there with a square earned. C and Python shared the
    # bug, so the bit-for-bit comparison passed -- this asserts the VALUE.
    #
    # A KNIGHT, not a slider: the term caps at MOBILITY_CAP and an open rook
    # reaches the cap before the distinction can show. Red knight on g7; its
    # eight destinations are f9 h9 e8 i8 e6 i6 f5 h5. Yellow's rook (Red's
    # PARTNER in Teams) sits on f9 and Blue's rook (an opponent) on h9, so
    # exactly seven of the eight are reachable. The old rule counted eight.
    b = Board.from_fen4(MOBILITY_FEN4, MODE_TEAMS)
    sq = sq_of(6, 6)
    got = eval_hand.piece_mobility(b, sq, b.sq[sq])
    check("piece_mobility does not count a teammate's square", got == 7,
          "%d squares, expected 7 (the partner on f9 is not capturable)" % got)
    # In a SUBPROCESS: core.evaluate dispatches on whether a net is loaded,
    # and by this point in the run one is. A clean interpreter has the hand
    # eval, which is the copy the C side of this term lives in.
    eval_hand.USE_MOBILITY = True
    try:
        want = eval_hand.evaluate(b)
    finally:
        eval_hand.USE_MOBILITY = False
    run = subprocess.run(
        [sys.executable, "-c",
         "import selftest, tetrarch.core as core, tetrarch.eval_hand as eh;"
         "from tetrarch.board import Board, MODE_TEAMS;"
         "core.set_mobility(True);"
         "print(core.evaluate("
         "Board.from_fen4(selftest.MOBILITY_FEN4, MODE_TEAMS)))"],
        cwd=root, capture_output=True, text=True, timeout=120)
    got = run.stdout.strip()
    check("and C agrees with Python on the position it is measured on",
          got == str(want), "Python %d vs C %r" % (want, got or run.stderr[-120:]))


    # --- an en-passant flag with no live offer -----------------------------
    # tt_make wrote b->sq[-1] -- an out-of-bounds write landing on points[3]'s
    # high byte. Unreachable through the generator, reachable through the
    # exported ctypes surface this suite itself drives.
    # Points above 255 on purpose: sq[-1] is points[3]'s HIGH byte, so the
    # damage is invisible while every seat is under 256. The whole struct is
    # compared rather than a field, so the check does not depend on layout.
    from tetrarch.board import F_EP
    b = start_board("classic", MODE_FFA)
    b.points = [300, 301, 302, 303]
    bogus = make_move(sq_of(7, 1), sq_of(7, 2), F_EP, 0)
    cb = core.CBoard(b)
    before = bytes(cb.b)
    try:
        cb.make(bogus)
        cb.unmake(bogus)
        ok = bytes(cb.b) == before
        why = "points now %s" % ([cb.b.points[c] for c in range(4)],)
    except Exception as exc:                                 # noqa: BLE001
        ok, why = False, repr(exc)
    check("an en-passant flag with no offer leaves the board untouched",
          ok, why)


    # --- one copy of "apply this token" ------------------------------------
    # The rule is §7: a seat with no legal moves leaves the game and the turn
    # passes over it. It existed three times -- uci.Engine.play, the GUI's
    # /api/play/move and its /api/play/pgn -- and the last copy left the
    # resolve out, so from the first elimination every token was matched
    # against the wrong seat and NO finished FFA game could be exported.
    # Blue owns nothing here, so Blue is stuck the moment the turn reaches it.
    no_blue = ("R-0,0,0,0-0,0,0,0-0,0,0,0-0,0,0,0-0-"
               "3,yR,yN,yB,yK,yQ,yB,yN,yR,3/3,yP,yP,yP,yP,yP,yP,yP,yP,3/14/"
               "12,gP,gR/12,gP,gN/12,gP,gB/12,gP,gQ/12,gP,gK/12,gP,gB/"
               "12,gP,gN/12,gP,gR/14/3,rP,rP,rP,rP,rP,rP,rP,rP,3/"
               "3,rR,rN,rB,rQ,rK,rB,rN,rR,3")
    b = Board.from_fen4(no_blue, MODE_FFA)
    check("the fixture really does leave Blue with no move",
          b.turn == 0 and b.alive[1], SEAT_NAMES[b.turn])
    played = game.play_token(b, "h2h3")
    check("game.play_token settles the eliminations the token implies",
          played is not None and b.turn == 2 and not b.alive[1],
          "turn %s, alive %s" % (SEAT_NAMES[b.turn], list(b.alive)))
    # uci.Engine.play is the second caller: same rule, same function.
    eng = __import__("uci").Engine()
    eng.cmd_setoption("name Mode value ffa".split())
    eng.cmd_position(["fen4"] + no_blue.split())
    check("uci.Engine.play applies the same rule",
          eng.play("h2h3") and eng.board.turn == 2
          and not eng.board.alive[1],
          "turn %s, alive %s" % (SEAT_NAMES[eng.board.turn],
                                 list(eng.board.alive)))



    # --- the GUI answers bad input with 400, never 500 ---------------------
    # flask is gui/app.py's dependency and nothing else's, so a box without it
    # skips these as it skips the JS differential without node: setup.sh warns
    # rather than dies when flask will not install, and the ladder must not
    # then fail on a GUI the box cannot serve anyway. Installed but broken
    # still fails below.
    import importlib.util
    if importlib.util.find_spec("flask") is None:
        check("flask available for the GUI checks", True,
              "skipped: flask is not installed, and only the GUI needs it")
        return
    try:
        sys.path.insert(0, os.path.join(root, "gui"))
        import importlib
        gui_app = importlib.import_module("app")
        client = gui_app.app.test_client()
        codes = []
        for route, body in (
                ("/api/eval", {"mode": "teams", "depth": 2,
                               "fen4": DEAD_SEAT_FEN4}),
                ("/api/play/engine", {"mode": "teams", "movetime": 50,
                                      "fen4": DEAD_SEAT_FEN4})):
            codes.append((route, client.post(route, json=body).status_code))
        check_all("a Teams position with a dead seat is a 400, not a 500",
                  [("%s -> %d" % (r, c), c == 400) for r, c in codes])

        # The net that plays follows mode AND setup (nets/bundle.txt), and
        # both pages left the setup out of their engine requests, so every
        # game was played by classic's net: net-v5 on modern, where the bundle
        # records it at -22.15 +/- 10.81. Asserted on the pages' own request
        # bodies -- the server side was always right when it was told.
        import re
        for page, route in (("play.html", "/api/play/engine"),
                            ("viewer.html", "/api/eval")):
            html = open(os.path.join(root, "gui", page)).read()
            calls = [m for m in re.finditer(
                r'(?:post|fetch)\("%s"(.*?)\}\);' % re.escape(route), html,
                re.S)]
            bodies = [m.group(1) for m in calls
                      if "fen4" in m.group(1)]
            check("%s sends the setup with every %s request" % (page, route),
                  bodies and all(re.search(r"\bsetup\b", b) for b in bodies),
                  "%d requests" % len(bodies))

        # The king is taken and the game is over: the next seat still has moves
        # on the board, and the page offers whatever `legal` holds.
        shot = position({"h1": (RED, KING), "f7": (RED, ROOK),
                         "a7": (BLUE, KING), "g14": (YELLOW, KING),
                         "n8": (GREEN, KING)}, turn=RED)
        over = client.post("/api/play/move", json={
            "mode": "teams", "move": "f7a7",
            "fen4": shot.to_fen4().replace("\n", "")}).get_json()
        again = client.post("/api/play/move", json={
            "mode": "teams", "move": "g14g13", "fen4": over["fen4"]})
        check("no move is offered or taken after a king is taken",
              over["status"] == "king taken" and over["legal"] == []
              and again.status_code == 400,
              "%r, then %d" % (over.get("status"), again.status_code))

        start = start_board("modern", MODE_TEAMS).to_fen4().replace("\n", "")
        client.post("/api/play/engine", json={"fen4": start, "movetime": 50,
                                              "setup": "modern"})
        check("and given it, the engine plays the bundle's net for it",
              gui_app._LOADED_NET == "net-v7.nnue", gui_app._LOADED_NET)
        reply = client.post("/api/play/engine",
                            json={"fen4": start, "movetime": 50,
                                  "net": "no-such.nnue"}).get_json()
        loaded = gui_app._LOADED_NET
        # Malformed fields, not malformed positions: each was read with a
        # bare int() or .strip() and came back as a 500 and a traceback.
        # A null movetime is what JSON.stringify makes of parseInt("").
        shapes = []
        for route, body in (
                ("/api/play/engine", {"fen4": start, "movetime": "abc"}),
                ("/api/play/engine", {"fen4": start, "setup": ["modern"]}),
                ("/api/eval", {"fen4": start, "depth": "x"}),
                ("/api/eval", {"fen4": start, "lines": [1]}),
                ("/api/eval", [1, 2]),
                ("/api/play/move", {"fen4": 5, "move": "h2h3"}),
                ("/api/play/move", {"fen4": start, "move": 5}),
                ("/api/play/pgn", {"moves": None, "setup": "modern",
                                   "mode": "ffa", "x": 1}),
                ("/api/play/pgn", {"moves": [3]}),
                ("/api/play/new", {"setup": ["x"]}),
                ("/api/parse", {"pgn4": 5}),
                ("/api/legal", {"fen4": None})):
            code = client.post(route, json=body).status_code
            shapes.append(("%s %s -> %d" % (route, json.dumps(body)[:30], code),
                           code < 500))
        check_all("malformed request fields are a 4xx, never a 500", shapes)
        code = client.post("/api/play/engine",
                           json={"fen4": start, "movetime": None}).status_code
        check("and a null movetime means the default", code == 200, code)

        # The server keeps no game, so the page hands the history back. It
        # used to send the FEN4 alone: no repetition was ever seen, by the
        # game or by the engine, which shuffled without knowing it.
        st = client.post("/api/play/new", json={"setup": "classic",
                                                "mode": "ffa"}).get_json()
        sent, back = [], {}
        while st["status"] != "over" and len(sent) < 40:
            seat, n = st["turn"], len(sent) % 8
            knights = [m for m in st["legal"]
                       if st["grid"][int(re.match(r"[a-n](\d+)", m)[1]) - 1]
                       [ord(m[0]) - 97]["t"].upper() == "N"]
            mv = knights[0] if n < 4 else back[seat]
            src, dst = re.match(r"([a-n]\d+)([a-n]\d+)", mv).groups()
            back[seat] = dst + src
            sent.append(mv)
            st = client.post("/api/play/move", json={
                "fen4": st["fen4"], "keys": st["keys"], "mode": "ffa",
                "move": mv}).get_json()
        check("the play page ends a game on a threefold repetition",
              len(sent) == 16 and st["points"] == [15] * 4
              and not st["legal"] and "threefold" in st["result"],
              "%d plies, %r" % (len(sent), st.get("result")))
        # With a promoted queen on the board, which FEN4 writes as a queen.
        b = start_board("classic", MODE_FFA)
        b.sq[sq_from_name("g7")] = make_piece(RED, PQUEEN)
        b.recompute_key()
        made = gui_app._render_state(b, [])
        again = Board.from_fen4(made["fen4"], MODE_FFA).key
        moved = client.post("/api/play/move", json={
            "fen4": made["fen4"], "mode": "ffa",
            "move": made["legal"][0]}).get_json()
        seen = gui_app._render_state(b, [again, again])
        check("a promoted queen does not hide a repetition from the page",
              b.key != again and moved["keys"] in ([], ["%x" % again])
              and seen["status"] == "over", seen["status"])
        html = open(os.path.join(root, "gui", "play.html")).read()
        calls = re.findall(r'post\("/api/play/(?:move|engine)"(.*?)\}\);',
                           html, re.S)
        check("play.html sends the history with every move and search",
              len(calls) == 3 and all("keys: state.keys" in c for c in calls),
              "%d requests" % len(calls))
        bad_keys = [client.post("/api/play/move", json={
            "fen4": start, "move": "h2h3", "keys": k}).status_code
            for k in ("ab", [5], ["zz"], ["1"] * 201)]
        check("malformed history is a 400", bad_keys == [400] * 4,
              "%r" % (bad_keys,))

        check("an unknown net really is replaced by the hand eval it reports",
              loaded is None and "hand eval" in reply["note"],
              "loaded %r, note %r" % (loaded, reply.get("note")))
    except ImportError as exc:                               # noqa: BLE001
        check("flask available for the GUI checks", False, repr(exc))



def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--crosscheck", type=int, default=3000, metavar="N",
                    help="random positions through both movegens (default 3000)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=0, metavar="N",
                    help="worker processes (0, the default, means every core)")
    ap.add_argument("--perft", type=int, default=4, metavar="D",
                    help="perft depth for the pinned check (default 4)")
    ap.add_argument("--perft-deep", action="store_true",
                    help="perft 5 for every setup and mode; takes minutes")
    ap.add_argument("--only", metavar="SUBSTR",
                    help="comma-separated substrings; run only the test "
                         "functions whose name contains one (e.g. "
                         "--only c_core,perft). A FILTERED RUN IS NOT THE "
                         "GATE -- run the whole ladder before committing")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    started = time.time()
    workers = (os.cpu_count() or 1) if args.workers == 0 else max(1, args.workers)

    # The three slowest sections (repetition, search, uci replay) are ~75% of
    # the wall clock, and an edit to src/c/ needs none of them to hear that the
    # C core disagrees with the reference. --only is the inner loop; `make
    # test` stays the gate.
    only = [s for s in (args.only or "").split(",") if s]
    selected = []

    def run(fn, *a):
        if only and not any(s in fn.__name__ for s in only):
            return
        selected.append(fn.__name__)
        fn(*a)

    if only:
        args.crosscheck = 0

    banner()
    run(test_geometry)
    run(test_setups)
    run(test_fen4)
    run(test_make_unmake)
    run(test_pawn_directions)
    run(test_en_passant)
    run(test_ep_phantom_victim)
    run(test_ep_shared_square)
    run(test_multi_check)
    run(test_dead_seats)
    run(test_castling)
    run(test_perft, args.perft, workers)
    run(test_c_core, args.perft_deep)
    run(test_rotation)
    run(test_eval)
    run(test_search, workers)
    run(test_ffa_quiesce, workers)
    run(test_ffa_search, workers)
    run(test_search_toggles)
    run(test_ffa_points)
    run(test_ffa_multipv_info)
    run(test_multipv_mate)
    run(test_ffa_elimination)
    run(test_ffa_mate_at_once)
    run(test_king_capture)
    run(test_fallen_mate)
    run(test_last_stalemate)
    run(test_game_endings)
    run(test_ffa_points_toggles, args.workers)
    run(test_ffa_multicheck)
    run(test_net_bundle)
    run(test_net_versions)
    run(test_repetition)
    run(test_see)
    run(test_book)
    run(test_split_generator)
    run(test_off_board_marker)
    run(test_eval_cache_net_change)
    run(test_nnue)
    run(test_pgn4_named_start)
    run(test_resume)
    run(test_match_rotation)
    run(test_uci_ffa_replay)
    run(test_uci_incremental_position)
    run(test_pgn4_ffa_elimination)
    run(test_match_ffa)
    run(test_match_clock)
    run(test_match_book)
    run(test_ffa_data)
    run(test_pgn4)
    run(test_js_replay)
    run(test_match_log_header)
    run(test_protocol_contracts)
    run(test_match_strict)
    run(test_stale_library)
    run(test_hash_size)
    run(test_threads)
    run(test_option_wiring)
    run(test_protocol_inputs)
    run(test_bench_tooling)
    if args.crosscheck:
        crosscheck(args.crosscheck, args.seed, workers, args.quiet)
    if args.perft_deep:
        perft_deep()

    end_sections()
    elapsed = time.time() - started
    if FAILURES:
        print("\n== FAILED: %d of %d check(s): %s =="
              % (len(FAILURES), CHECKS[0], ", ".join(FAILURES[:6])
                 + (" and %d more" % (len(FAILURES) - 6) if len(FAILURES) > 6
                    else "")))
        return 1
    if only and not selected:
        # Otherwise a typo'd --only prints "ALL CHECKS PASSED (0 checks)",
        # which is the most dangerous green there is.
        print("\n== NOTHING RAN ==  --only %s matched no test function"
              % ",".join(only))
        return 2
    if only:
        print("\n== FILTERED RUN, NOT THE GATE ==  (%d checks, %.1fs, "
              "%d workers; %d of the ladder's sections: %s)"
              % (CHECKS[0], elapsed, workers, len(selected),
                 ", ".join(selected)))
        return 0
    print("\n== ALL CHECKS PASSED ==  (%d checks, %.1fs, %d workers)"
          % (CHECKS[0], elapsed, workers))
    return 0


if __name__ == "__main__":
    sys.exit(main())
