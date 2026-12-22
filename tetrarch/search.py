"""Root search: iterative deepening and time management.

The architecture split (project brief, constraint 1): Python owns the root, the
C core owns the per-node loop. So this file decides *how deep* and *for how
long*, and `core.search` does the actual alpha-beta.

Also holds `reference_score`, a deliberately unpruned Python negamax used only
by `selftest.py`. Alpha-beta with a transposition table must return exactly the
same root score as plain minimax over the same tree -- that is the correctness
theorem for the whole search, and it is the only thing that would catch a TT
that silently returns wrong values. Pinned node counts would not: a wrong score
still produces a node count.

Two searches, one root. In Teams the seat rotation alternates team every ply
(team = seat & 1, turn advances by one), so this is genuine two-player
zero-sum and plain negamax applies (§2). FFA is not zero-sum between any two
seats, so the C core searches it paranoid instead: every node scored in the
ROOT seat's terms, maximising at its own nodes and minimising at the other
three (Korf 1991). The score of an FFA search is therefore already from the
root's point of view and must not be negated by the caller.

Section references (§n) are to docs/RULES.md.
"""

import time

from .board import (
    KING, MODE_TEAMS, PC_COLOR, PC_TYPE, ZOB_TURN, move_str,
)
from . import core
from . import game
from . import movegen as gen
from .eval_hand import evaluate

MATE_SCORE = 30000
INF = 32000
#: Start another depth only while less than this fraction of the move's
#: budget is spent. A depth that cannot finish is capped by nodes from the
#: measured rate (below), so a late start overruns only by that estimate's
#: error: 203 ms a Teams move at movetime 200 on an M5 Pro.
#:
#: CONFIRMED at fixed time (docs/AB.md "Time use", v10). Teams 0.90 with
#: PartialDepth: +67.65 +/- 6.40 over v9's 0.45, classic, movetime 200,
#: 10,000 games. FFA 0.60: +42.47 +/- 5.11 over v9's 0.06, classic, movetime
#: 100, 10,000 games (published as +56.33, before FFA was scored on points).
#: Screens at 4,000 games: Teams 0.65 +13.64, 0.90 +20.26; FFA on points
#: 0.15 +17.56, 0.30 +41.42, 0.60 +50.56. FFA was not shown to level off: 0.30
#: to 0.60 is inside the margins, but 0.60 was the highest screened. v9 spent
#: 147 ms of a 200 ms Teams move and 29 ms of a 200 ms FFA move (M-series Mac).
#:
#: These are MOVETIME results. Under a real clock the same values also spend
#: more of the game's time early; that is not measured.
#:
#: `setoption TimeFraction` / `FFATimeFraction`, in percent.
NEXT_DEPTH_FRACTION = 0.90
FFA_NEXT_DEPTH_FRACTION = 0.60
#: When a depth is cut off by the clock, play its best move instead of
#: throwing the depth away. Only sound because the root then searches the
#: last completed best move first (core root hint): any move that finished
#: either is that move or beat it one ply deeper.
#:
#: Teams: `setoption PartialDepth`, default ON. +46.93 +/- 10.10 over 4,000
#: games with both sides at TimeFraction 90, and part of the Teams confirm.
#: FFA: `setoption FFAPartialDepth`, default OFF. NULL, -4.23 +/- 7.85 on
#: points over 4,000 games with both sides at FFATimeFraction 60; first places
#: 983 of 4,000 against 1,000 if level. Off, the FFA root ordering and every node
#: count are exactly as before.
PARTIAL_DEPTH = True
FFA_PARTIAL_DEPTH = False


def _partial_depth(board):
    return PARTIAL_DEPTH if board.mode == MODE_TEAMS else FFA_PARTIAL_DEPTH


def _next_depth_fraction(board):
    return (NEXT_DEPTH_FRACTION if board.mode == MODE_TEAMS
            else FFA_NEXT_DEPTH_FRACTION)


class Limits:
    """What bounds this search. Exactly one instrument, never a mixture."""

    def __init__(self, depth=None, nodes=None, movetime=None, clock=None,
                 inc=None, max_depth=48):
        self.depth = depth
        self.nodes = nodes
        self.movetime = movetime          # milliseconds for this move
        self.clock = clock                # milliseconds left for this seat
        self.inc = inc or 0
        self.max_depth = max_depth

    def budget_ms(self):
        """Milliseconds to spend on this move, or None for no clock bound."""
        if self.movetime is not None:
            return self.movetime
        if self.clock is not None:
            # Deliberately simple: a fixed fraction plus the increment. Time
            # management is a tuning target for Phase 7, not something to
            # invent now and then be unable to A/B against.
            # Never more than half of what is left: the increment is only
            # added after the move, so with 0.5 s left and 2 s per move the
            # plain formula asked for 1.5 s and lost on time.
            return max(1, min(int(self.clock / 25.0) + int(self.inc * 0.75),
                              int(self.clock * 0.5)))
        return None


class Result:
    def __init__(self):
        self.best = 0
        self.score = 0
        self.depth = 0
        self.nodes = 0
        #: Nodes of the other threads, for the info line only. `nodes` is the
        #: first thread's and every limit counts that.
        self.helped = 0
        self.elapsed = 0.0
        #: Filled by search_multi only. The normal path leaves it empty and
        #: the caller walks the table itself, because there the root's own
        #: search stored every node below it.
        self.pv = []

    @property
    def nps(self):
        return (int((self.nodes + self.helped) / self.elapsed)
                if self.elapsed > 0 else 0)


def search(board, limits, info=None, repetitions=()):
    """Iterative deepening. Returns a `Result`.

    `info` is called with the Result after each completed depth, for the
    protocol's `info` lines. `repetitions` is the keys of the positions the
    game already passed through, so the search can see a repetition it is
    walking into (§10.2); the root's own key is not among them.
    """
    # FFA is searched too, by a paranoid formulation in the C core rather than
    # by negamax -- the score does not negate ply to ply there, so the two
    # cannot share a node loop (§2). The all-alive rule is a Teams invariant
    # only: Teams ends the moment a seat is mated, while FFA continues with
    # three and the alive mask is part of the position (§7).
    if board.mode == MODE_TEAMS and not all(board.alive):
        raise ValueError("Teams ends when a seat is mated, so no seat is dead "
                         "during search (§7)")

    started = time.perf_counter()
    budget = limits.budget_ms()
    out = Result()

    # Board and history converted for C once per move, not once per depth.
    root = core.Root(board, repetitions)

    # Only "is there a move" is needed up front. The full Python legal list
    # was built here on every move for the sake of one fallback -- the move to
    # play if no depth completes -- and at ~0.3 ms it was the largest Python
    # cost inside the movetime budget, ten times one depth's C call overhead.
    # The fallback is still movegen.gen_legal(...)[0], the same move as before
    # (the C list is the same SET but not the same order, so it cannot stand
    # in there), built only on the rare path that reads it: `go nodes 1`, or
    # any node budget smaller than depth 1.
    if not root.has_legal():
        return out

    # `or` read a depth of 0 as "no limit" and searched to 48. 0 is a
    # caller error, not a synonym for unlimited; the CLI rejects it.
    max_depth = limits.depth if limits.depth is not None \
        else limits.max_depth
    deadline = None if budget is None or limits.nodes \
        else started + budget / 1000.0
    with core.Helpers(root, limits.max_depth, deadline) as helpers:
        _deepen(board, root, limits, max_depth, budget, started, out, info,
                helpers)
    if not out.best:                    # no depth completed
        out.best = gen.gen_legal(board)[0]
    return out


def _deepen(board, root, limits, max_depth, budget, started, out, info,
            helpers):
    """The depths of search(), one after the other, into `out`."""
    for depth in range(1, max_depth + 1):
        remaining_nodes = 0
        if limits.nodes:
            remaining_nodes = limits.nodes - out.nodes
            if remaining_nodes <= 0:
                break
        elif budget is not None and out.nodes and out.elapsed > 0:
            # Cap the next iteration by NODES so it cannot overrun the clock.
            # The budget is only checked between depths, and one FFA ply costs
            # ~17x the last, so a single iteration can blow a 200ms budget by
            # an order of magnitude. On a machine fast enough to finish the ply
            # anyway this never binds; on a slower one it is the difference
            # between movetime meaning what it says and the search quietly
            # running to a fixed DEPTH while the clock is ignored. Measured on
            # a 96-core box: every move took ~660ms whether it was told 100ms
            # or 200ms, because depth 4 cost that much and nothing stopped it.
            left_ms = budget - out.elapsed * 1000.0
            if left_ms <= 0:
                break
            if helpers.deadline is None:
                remaining_nodes = max(1, int(out.nodes / out.elapsed
                                             * (left_ms / 1000.0)))

        hint = out.best if _partial_depth(board) and out.depth else 0
        r = root.search(depth, remaining_nodes, hint)
        out.nodes += r.nodes
        out.elapsed = time.perf_counter() - started
        out.helped = helpers.nodes()

        if r.aborted:
            # The node budget ran out mid-depth; that depth's score is
            # meaningless, so keep the last completed one. Its best move is
            # not, once the hint was searched first and finished: then every
            # finished root move is the hint or beat it at this depth. Only
            # on a time budget -- `go nodes` keeps its exact old meaning.
            # Score, depth and the last info line stay the completed depth's:
            # the move played can be one that beat that score one ply deeper.
            if hint and budget is not None and not limits.nodes \
                    and r.completed >= 1 and r.best:
                out.best = r.best
            break

        out.best = r.best or out.best or gen.gen_legal(board)[0]
        out.score = r.score
        out.depth = depth
        if info:
            info(out)

        if abs(out.score) >= MATE_SCORE - 100:
            break
        if budget is not None:
            elapsed_ms = out.elapsed * 1000.0
            if elapsed_ms >= budget * _next_depth_fraction(board):
                break
        if limits.nodes and out.nodes >= limits.nodes:
            break


def search_multi(board, limits, lines=1, info=None, repetitions=()):
    """The best `lines` root moves, each with its own exact score.

    With `lines == 1` this defers to `search()` exactly, so the engine's own
    play is untouched by the feature existing -- every A/B in docs/AB.md was
    measured on that path and none of them is invalidated here.

    Above 1 it is an ANALYSIS mode and costs accordingly. Alpha-beta at the
    root only produces an exact score for the best move; the rest come back as
    bounds, which is useless for ranking. So each root move is searched with a
    full window instead, and the root loses its cutoffs. Expect several times
    the nodes of a normal search to the same depth. That is the price of the
    other lines being real numbers rather than upper bounds.

    Returns a list of `Result`, best first.
    """
    if board.mode == MODE_TEAMS and not all(board.alive):
        raise ValueError("Teams ends when a seat is mated, so no seat is dead "
                         "during search (§7)")

    legal = gen.gen_legal(board)
    if not legal:
        return []
    if lines <= 1:
        # `info` here follows THIS function's contract, a LIST of results per
        # depth, and search() hands its callback a bare Result.
        single = (lambda r: info([r])) if info else None
        best = search(board, limits, single, repetitions)
        return [best] if best.best else []

    lines = min(lines, len(legal))
    started = time.perf_counter()
    budget = limits.budget_ms()
    # `or` read a depth of 0 as "no limit" and searched to 48. 0 is a
    # caller error, not a synonym for unlimited; the CLI rejects it.
    max_depth = limits.depth if limits.depth is not None \
        else limits.max_depth
    nodes = 0
    out = []
    # Each line is searched from the child, so the root itself joins the played
    # history -- otherwise a line that walks straight back into the current
    # position would not be seen as the repetition it is.
    history = list(repetitions) + [game.position_key(board)]
    # Searched best-first at each new depth, which is worth a lot even without
    # root cutoffs: the transposition table is warm for the good moves.
    order = list(legal)
    # In Teams a line is the search of the position after the move, negated. In
    # FFA that position belongs to the next seat, and the negative of its
    # paranoid value is not this seat's value at all, so the C root searches the
    # one move itself. It knows a taken king and a mate's distance, too.
    root = core.Root(board, repetitions) if board.mode != MODE_TEAMS else None

    for depth in range(2 if root is None else 1, max_depth + 1):
        scored, aborted = [], False
        for move in order:
            remaining = 0
            if limits.nodes:
                remaining = limits.nodes - nodes
                if remaining <= 0:
                    aborted = True
                    break
            if root is not None:
                one = root.search_only(move, depth, remaining)
                nodes += one.nodes
                if one.aborted:
                    aborted = True
                    break
                scored.append((one.score, move, 0))
                if budget is not None and \
                        (time.perf_counter() - started) * 1000.0 >= budget:
                    aborted = True
                    break
                continue
            if _takes_king(board, move):         # wins at once (§7.1)
                scored.append((MATE_SCORE - 1, move, 0))
                continue
            undo = board.make(move)
            child = core.search(board, depth - 1, remaining, history)
            board.unmake(move, undo)
            nodes += child.nodes
            if child.aborted:
                aborted = True
                break
            # The child was its own root, so its mate distance lacks `move`.
            score = -child.score
            if abs(score) >= MATE_SCORE - 100:
                score -= 1 if score > 0 else -1
            scored.append((score, move, child.best))
            if budget is not None and \
                    (time.perf_counter() - started) * 1000.0 >= budget:
                aborted = True
                break

        if aborted or len(scored) != len(order):
            break                       # a partial depth cannot be ranked

        scored.sort(key=lambda triple: -triple[0])
        order = [move for _, move, _ in scored]

        out = []
        for score, move, child_best in scored[:lines]:
            item = Result()
            item.best, item.score, item.depth = move, score, depth
            item.nodes, item.elapsed = nodes, time.perf_counter() - started
            # Each child was searched as its own root, and tt_search does not
            # store a root -- so the table has nothing for the position right
            # after `move`. Seed the walk with the child's own best move and
            # the table supplies the rest.
            if root is not None:
                item.pv = core.pv(board, move)
            else:
                undo = board.make(move)
                item.pv = [move] + (core.pv(board, child_best) if child_best
                                    else [])
                board.unmake(move, undo)
            out.append(item)
        if info:
            info(out)

        if abs(out[0].score) >= MATE_SCORE - 100:
            break
        if budget is not None and \
                out[0].elapsed * 1000.0 >= budget * _next_depth_fraction(board):
            break
        if limits.nodes and nodes >= limits.nodes:
            break

    if not out:                          # never finished depth 2
        # Reached whenever depth 2 does not complete, and ALWAYS at `go depth 1`
        # with MultiPV > 1, where the loop above starts at 2 and never runs.
        # It has to carry what the caller gave: without `repetitions` this is
        # the one root in the tree that cannot see a draw it is walking into,
        # and without a budget adjustment a `go nodes N` that already spent
        # most of N in the loop starts a fresh N-node search.
        spent = Limits(depth=limits.depth, nodes=limits.nodes,
                       movetime=limits.movetime, clock=limits.clock,
                       inc=limits.inc)
        if limits.nodes:
            spent.nodes = max(1, limits.nodes - nodes)
        # The two callbacks are not the same shape: search_multi's `info` takes
        # the ranked list, search's takes one Result. Wrapping keeps the
        # fallback's output in the MultiPV form the caller is expecting.
        one = (lambda r: info([r])) if info else None
        best = search(board, spent, one, repetitions)
        out = [best] if best.best else []
    return out


# --- reference, used only by selftest ---------------------------------------

def _takes_king(board, move):
    """Does this Teams move take a king, which wins at once (§7.1)?"""
    target = board.sq[(move >> 8) & 255]
    return bool(target) and PC_TYPE[target] == KING \
        and PC_COLOR[target] < 4 and board.alive[PC_COLOR[target]]


def _quiesce(board, alpha, beta, ply=0):
    """Unpruned quiescence: stand pat, then every capture.

    In check it searches every legal move instead of standing pat, and reports
    mate when there are none -- mirroring QSEvasions, which is CONFIRMED into
    the C default (+106.78 +/- 6.88, docs/AB.md). The oracle has to model the
    default, or the theorem it proves is about a search nobody runs.
    """
    in_chk = gen.in_check(board, board.turn)
    if in_chk:
        stand = -INF                    # a check cannot be declined
    else:
        stand = evaluate(board)
        if stand >= beta:
            return stand
        if stand > alpha:
            alpha = stand
    legal = 0
    for m in gen.gen_legal(board):
        to = (m >> 8) & 255
        if not in_chk and not board.sq[to] and ((m >> 16) & 15) != 2:
            continue                                        # not a capture
        legal += 1
        if _takes_king(board, m):
            return MATE_SCORE - (ply + 1)
        undo = board.make(m)
        score = -_quiesce(board, -beta, -alpha, ply + 1)
        board.unmake(m, undo)
        if score >= beta:
            return score
        if score > alpha:
            alpha = score
    if in_chk and legal == 0:
        return -(MATE_SCORE - ply)
    return alpha


def reference_score(board, depth, ply=0):
    """Plain negamax with a full window: no pruning, no ordering, no TT.

    The value the C search must return. Slow by construction -- this is a
    correctness oracle, not an engine.
    """
    if depth <= 0:
        return _quiesce(board, -INF, INF, ply)
    legal = gen.gen_legal(board)
    if not legal:
        return -(MATE_SCORE - ply) if gen.in_check(board, board.turn) else 0
    best = -INF
    for m in legal:
        if _takes_king(board, m):
            return MATE_SCORE - (ply + 1)
        undo = board.make(m)
        score = -reference_score(board, depth - 1, ply + 1)
        board.unmake(m, undo)
        if score > best:
            best = score
    return best


#: ffa_rank_cp in src/c/tetrarch.c, where it is explained.
FFA_RANK_CP = (-2500, -880, -560, -320, -60, 590, 2500)


def _ffa_final(board, root, ply):
    """The value of a finished FFA game to `root`, by points."""
    half_wins = round(game.ffa_score(board, root) * 6)
    if half_wins == 6:
        return MATE_SCORE - ply
    if half_wins == 0:
        return -(MATE_SCORE - ply)
    return FFA_RANK_CP[half_wins]


#: FFA_QS_PLIES in src/c/tetrarch.c, beside ffa_quiesce, which says the rules.
FFA_QS_PLIES = 6


#: ffa_tempo_cp in src/c/tetrarch.c, which says where it comes from: by FFAQuiesce,
#: live seats, and opponents who still move before the root.
FFA_TEMPO_CP = (((), (), (0, -15), (0, -15, -30), (0, -45, -70, -115)),
                ((), (), (0, 0), (0, 0, -5), (0, -5, -15, -30)))


def _ffa_leaf_eval(board, root):
    """The evaluation of an FFA leaf for the root seat, with FFATempo's
    correction when that is on and a net is loaded."""
    value = _eval_for(board, root)
    if core.ffa_tempo_enabled() and core.net_loaded():
        waiting = sum(board.alive[(board.turn + i) % 4]
                      for i in range((root - board.turn) % 4))
        value += FFA_TEMPO_CP[core.ffa_quiesce_enabled()][sum(board.alive)][waiting]
    return value


def _ffa_quiesce(board, root, depth, ply, claimable):
    """FFA quiescence, unpruned, in check or not."""
    me = board.turn
    values = [_ffa_leaf_eval(board, root)]
    for m in gen.gen_legal(board):
        victim = board.sq[(m >> 8) & 255]
        owner = PC_COLOR[victim] if victim else 4
        if owner > 3 or not board.alive[owner] or root not in (me, owner):
            continue
        u = board.make(m)
        if not core.ffa_mate_at_once_enabled():
            board.fallen = -1
        values.append(reference_paranoid(board, root, depth - 1, ply + 1,
                                         claimable))
        board.unmake(m, u)
    if me == root:
        return max(values)
    after = next((me + i) % 4 for i in (1, 2, 3, 4) if board.alive[(me + i) % 4])
    if after != root:
        passed = board.copy()
        passed.turn, passed.ep[me], passed.fallen = after, None, -1
        passed.recompute_key()
        values.append(reference_paranoid(passed, root, depth, ply + 1,
                                         claimable))
    return min(values)


def reference_paranoid(board, root, depth, ply=0, claimable=None):
    """The value the C FFA search must return: paranoid minimax, unpruned.

    Held in ROOT's terms the whole way down, so it maximises at root's nodes
    and minimises at the other three (Korf 1991). Quiescence below depth 0 only
    with FFAQuiesce on, matching the C side. Elimination is not a terminal and
    spends no depth: a mated seat leaves at once and a stalemated one on its
    turn, and each one shrinks the alive mask, so it cannot recur more than
    three times (RULES.md 7). With
    FFAMateAtOnce off a mated seat also waits for its turn.

    With FFAPointsGoal on the end of a game is scored through tetrarch.game,
    the code the match runner uses, so the C terminals are checked against the
    rule and not against a second copy of themselves.
    """
    if claimable is None:                       # the root; see the C flag
        claimable = game.claimant(board) is not None
    elif core.ffa_points_goal_enabled():
        if sum(board.alive) <= 1:
            return _ffa_final(board, root, ply)
        if not claimable and game.claimant(board) is not None:
            over = board.copy()
            # A seat with no move is settled before anybody claims.
            if game.resolve(over):
                return _ffa_final(over, root, ply + 1)
            game.claim(over)
            return _ffa_final(over, root, ply)
        if not board.alive[root]:
            return -(MATE_SCORE - ply)
    if not board.alive[root]:
        return -(MATE_SCORE - ply)
    if sum(board.alive) <= 1:
        return MATE_SCORE - ply
    if core.ffa_mate_at_once_enabled():
        out = game.next_out(board)
        if out is not None and out[1] == "checkmate":
            undo = board.eliminate(out[0])
            score = reference_paranoid(board, root, depth, ply + 1, claimable)
            board.uneliminate(undo)
            return score
    if depth <= 0:
        if not core.ffa_quiesce_enabled() or depth <= -FFA_QS_PLIES:
            return _ffa_leaf_eval(board, root)
        return _ffa_quiesce(board, root, depth, ply, claimable)

    legal = gen.gen_legal(board)
    if not legal:
        undo = board.eliminate(board.turn)
        score = reference_paranoid(board, root, depth, ply + 1, claimable)
        board.uneliminate(undo)
        return score

    maximising = board.turn == root
    best = -INF if maximising else INF
    for m in legal:
        u = board.make(m)
        if not core.ffa_mate_at_once_enabled():
            board.fallen = -1               # part of that rule; unmake resets
        score = reference_paranoid(board, root, depth - 1, ply + 1,
                                   claimable)
        board.unmake(m, u)
        if (score > best) == maximising and score != best:
            best = score
    return best


def _eval_for(board, persp):
    """The C evaluation from an arbitrary seat. The core exposes it only for
    the seat to move, and it is perspective-relative, so ask it about a copy
    whose turn is the seat wanted."""
    from . import core
    if board.turn == persp:
        return core.evaluate(board)
    c = board.copy()
    c.turn = persp
    # The turn is the only Zobrist term that changed, so xor it across rather
    # than rescanning 256 squares. `recompute_key` starts from ZOB_TURN[turn]
    # and xors everything else, so this is the identical key by construction.
    c.key = board.key ^ ZOB_TURN[board.turn] ^ ZOB_TURN[persp]
    return core.evaluate(c)


def pv_string(result):
    return move_str(result.best) if result.best else "0000"
