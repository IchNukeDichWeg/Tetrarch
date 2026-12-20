"""What happens when the seat to move has no legal moves.

The two modes disagree completely, and every game loop -- the GUI, the match
runner, data generation -- has to make the same call. It lives here once rather
than three times, because the failure mode of a second copy is a game that ends
differently depending on which program is playing it.

Teams ends at the first stuck seat: checkmating one opponent wins for the whole
team, and stalemate is a draw (§7). FFA does not end -- the stuck seat is
eliminated, its pieces stay on the board as obstacles worth nothing (§9.1), and
the rest play on until one seat is left. The FFA winner is then the seat with
the most POINTS, dead or alive, and not the seat still standing (§7).

Section references (§n) are to docs/RULES.md.
"""

from .board import MODE_TEAMS, SEAT_NAMES, move_str
from . import movegen as gen

#: A draw pays every seat still in the game +10 (§8.2): threefold repetition,
#: insufficient material, or fifty moves. Teams draws pay nothing.
DRAW_POINTS = 10


def leader(board):
    """The seat with the most points, dead or alive, or None on a shared top."""
    top = max(board.points)
    return board.points.index(top) if board.points.count(top) == 1 else None


def result_text(board):
    """One line saying who won an FFA game that is over."""
    top = max(board.points)
    names = [SEAT_NAMES[s] for s in range(4) if board.points[s] == top]
    if len(names) == 1:
        return "%s wins on %d points" % (names[0], top)
    return "%s tie on %d points" % (" and ".join(names), top)


def eliminate_stuck(board):
    """FFA only: if the seat to move cannot move, take it out and say why.

    Returns "checkmate", "stalemate", or None when nothing happened. This is
    the single place §7's rule is applied -- resolve() loops on it, and
    pgn4.write consumes it to emit the terminator token a reader needs to
    follow the same path.

    Never eliminates the last seat standing: with one seat left the game is
    already over, whether or not that seat has a move.
    """
    if board.mode == MODE_TEAMS or sum(board.alive) <= 1:
        return None
    if gen.has_legal(board):
        return None
    checked = gen.in_check(board, board.turn)
    board.eliminate(board.turn)
    return "checkmate" if checked else "stalemate"


def resolve(board):
    """Play out every forced elimination and report whether the game is over.

    Mutates `board`: in FFA the eliminations are part of the position. Returns
    None while play continues, else a dict with `over` (a short reason),
    `seat`, and `text`. In FFA `seat` is the winner on points, or None when the
    top score is shared; in Teams it is the stuck seat.

    Terminates: each pass either returns, or removes a seat, and the alive mask
    only shrinks.
    """
    while True:
        # Asked BEFORE the legal-move test, not after eliminating. With one
        # seat left the game is over however that seat is placed -- and a
        # position holding a lone survivor with no moves reaches here from any
        # FEN4, so the old order raised StopIteration on a legal position.
        if board.mode != MODE_TEAMS and sum(board.alive) <= 1:
            return {"over": "last seat standing", "seat": leader(board),
                    "text": result_text(board)}

        if gen.has_legal(board):
            return None

        if board.mode == MODE_TEAMS:
            over = "checkmate" if gen.in_check(board, board.turn) \
                else "stalemate"
            return {"over": over, "seat": board.turn,
                    "text": "%s %s" % (over, SEAT_NAMES[board.turn])}

        eliminate_stuck(board)


def play_token(board, token):
    """Apply a from-to move token and settle the position. Returns the move.

    Returns None and leaves the board untouched when no legal move matches.

    A move list does not encode eliminations, so a receiver replaying one has
    to apply the same rule the sender did: in FFA a seat with no legal moves
    leaves the game and the turn passes over it (§7). Without the resolve,
    every token from the first elimination onward is matched against the
    wrong seat's move list -- which is why this lives here and not in each
    caller. It was copied three times and one copy left the resolve out, so
    no FFA game that finished could be exported from the GUI.
    """
    m = gen.find_legal(board, token)
    if m is None:
        return None
    board.make(m)
    resolve(board)
    return m


def award_draw(board):
    """+10 to every seat still in the game (§8.2). FFA only; Teams draws pay
    nothing, and the caller decides what counts as a draw -- repetition,
    fifty moves, insufficient material -- because each is detected elsewhere."""
    if board.mode == MODE_TEAMS:
        return
    board.points = list(board.points)
    for seat in range(4):
        if board.alive[seat]:
            board.points[seat] += DRAW_POINTS


def ffa_score(board, seat):
    """One seat's share of its three pairwise contests against the others.

    Points decide it and survival does not: the goal is to finish with more
    points than the others (§7). A seat that is out keeps its points and can
    still win. Until v10 this ranked a live seat above every dead one, which
    is not the rule; every FFA result and training label from before the change
    was scored that way and cannot be pooled with later ones (docs/AB.md).

    Ties split rather than being broken on seat index -- two seats on equal
    points are genuinely level, and breaking that tie by index would put seat
    bias back into the one number the rotation exists to remove.

    Ranges 0..1 with 0.5 the expectation between equal seats, and the four
    seats always sum to 2. That is what lets match.py feed it straight to
    elo(), and what makes it usable as a per-seat training target beside the
    Teams result on the same [0,1] scale.
    """
    mine = board.points[seat]
    won = 0.0
    for other in range(4):
        if other != seat:
            theirs = board.points[other]
            won += 1.0 if mine > theirs else (0.5 if mine == theirs else 0.0)
    return won / 3.0


def placement(board):
    """Final seat order, best first, by points (§7).

    Equal points fall back to the seat index -- an arbitrary but stable rule,
    so a match summary never depends on dict order.
    """
    return sorted(range(4), key=lambda s: (-board.points[s], s))
