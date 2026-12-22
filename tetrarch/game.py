"""What happens when a seat has no legal moves.

The two modes disagree completely, and every game loop -- the GUI, the match
runner, data generation -- has to make the same call. It lives here once rather
than three times, because the failure mode of a second copy is a game that ends
differently depending on which program is playing it.

Teams ends at the first stuck seat: checkmating one opponent wins for the whole
team, and stalemate is a draw (§7). So does taking a king, which is legal when
its owner has not moved yet (§7.1). FFA does not end -- a mated seat is
eliminated at once and a stalemated one on its turn, its pieces stay on the
board as obstacles worth nothing (§9.1), and the rest play on until one seat is
left. The FFA winner is then the seat with the most POINTS, dead or alive, and
not the seat still standing (§7).

Section references (§n) are to docs/RULES.md.
"""

from .board import (
    ELIM_POINTS, KING, MODE_TEAMS, PC_COLOR, PC_TYPE, SEAT_NAMES, ZOB_EP,
    move_str,
)
from . import movegen as gen

#: What a draw pays each seat still in the game, by how many there are (§8.2):
#: 20 * (n - 1) / n, rounded up. The same for threefold repetition and fifty
#: moves. Teams draws pay nothing. The C core has a copy, ffa_draw_pay.
DRAW_POINTS = {4: 15, 3: 14, 2: 10}

#: The fifty-move count runs for each seat still in the game (§10.1), so the
#: limit is 200, 150 or 100 plies.
FIFTY_MOVES = 50

#: With two seats left, one that is this many points ahead of the other may
#: claim the win (§7): it resigns, the other seat gets ELIM_POINTS, and one
#: point is still left over.
CLAIM_LEAD = ELIM_POINTS + 1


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
    return "%s tie on %d points" % (", ".join(names), top)


def king_taken(board):
    """The Teams seat whose king was taken, which has lost (§7.1), or None.

    Board.make takes such a seat out, and in a Teams game nothing else does.
    """
    if board.mode == MODE_TEAMS:
        for seat in range(4):
            if not board.alive[seat] and board.kings[seat] < 0 and not any(
                    p and PC_TYPE[p] == KING and PC_COLOR[p] == seat
                    for p in board.sq):
                return seat
    return None


def next_out(board):
    """The next seat to leave an FFA game as it stands: (seat, why), or None.

    A checkmated seat leaves at once, on whoever's turn. A stalemated one leaves
    when its turn comes, because until then another seat's move can free it (§7).

    Mates go in turn order from the seat to move, and the caller asks again
    after each removal: a seat that leaves takes its attacks with it, so the
    next mate may be gone. The seat that just moved is not asked, since its move
    cannot have left it in check.

    Never names the last seat standing: with one seat left the game is already
    over, whether or not that seat has a move.
    """
    if board.mode == MODE_TEAMS or sum(board.alive) <= 1:
        return None
    turn = board.turn
    # A king was just taken, and this seat comes before its owner: the owner's
    # pieces still give check and cover squares in this one test (§7.1).
    if board.fallen >= 0 and board.with_fallen(
            lambda: gen.in_check(board, turn) and not gen.has_legal(board)):
        return turn, "checkmate"
    mover = next((turn + back) % 4 for back in (3, 2, 1, 0)
                 if board.alive[(turn + back) % 4])
    for step in range(4):
        seat = (turn + step) % 4
        if step and seat == mover:
            break
        if board.alive[seat] and gen.in_check(board, seat) \
                and not _can_move(board, seat):
            return seat, "checkmate"
    return None if gen.has_legal(board) else (turn, "stalemate")


def _can_move(board, seat):
    """Would `seat` have a legal move if it were its turn now?"""
    turn = board.turn
    board.turn = seat
    try:
        return gen.has_legal(board)
    finally:
        board.turn = turn


def eliminate_stuck(board):
    """Take out the seat next_out names. Returns (seat, why), or None.

    pgn4 replays files through it; resolve() asks next_out itself.
    """
    out = next_out(board)
    if out is not None:
        board.eliminate(out[0])
    return out


def resolve(board, history=None):
    """Play out every forced elimination and report whether the game is over.

    Mutates `board`: in FFA the eliminations are part of the position. Returns
    None while play continues, else a dict with `over` (a short reason),
    `seat`, and `text`. In FFA `seat` is the winner on points, or None when the
    top score is shared; in Teams it is the seat that is stuck or lost its king.

    `history` is what finish() takes. A draw comes after the mates of a move
    and before a stalemate (§10), so whoever runs a game has to give it: then a
    drawn FFA game is over here, paid for, and the stalemated seat stays in.
    Without it no draw is tested, which is right for a move list that is known
    to go on.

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

        if board.mode == MODE_TEAMS:
            seat = king_taken(board)
            if seat is not None:
                return {"over": "king taken", "seat": seat,
                        "text": "king taken: %s" % SEAT_NAMES[seat]}
            if gen.has_legal(board):
                return None
            over = "checkmate" if gen.in_check(board, board.turn) \
                else "stalemate"
            return {"over": over, "seat": board.turn,
                    "text": "%s %s" % (over, SEAT_NAMES[board.turn])}

        out = next_out(board)
        if out is None:
            return None
        if out[1] == "stalemate" and history is not None:
            drawn = drawn_by(board, history)
            if drawn:
                award_draw(board)
                return {"over": drawn, "seat": leader(board),
                        "text": ending_text(board, drawn)}
        board.eliminate(out[0])


def claimant(board):
    """The seat that can end an FFA game by claiming the win (§7), or None.

    The rule lets a seat CLAIM_LEAD ahead of the only other live seat stop. It
    is a choice, so this names the seat only when stopping wins outright: it
    has to stay ahead of the two eliminated seats as well. A seat that leads
    its opponent and trails a dead one still has points to play for.
    """
    if board.mode == MODE_TEAMS or sum(board.alive) != 2:
        return None
    seat = leader(board)
    if seat is None or not board.alive[seat]:
        return None
    other = next(s for s in range(4) if board.alive[s] and s != seat)
    if board.points[seat] - board.points[other] < CLAIM_LEAD:
        return None
    return seat


def position_key(board):
    """What has to be equal for a position to repeat (§10.2), as one number.

    The low 64 bits identify the board as board.key does, less an en-passant
    offer of the seat to move: its turn is here, so nobody can take it any more.
    In FFA the points sit above them. Points can rise while the board repeats,
    because a move that checks two kings pays each time.

    A list of these is also what the search takes as repetitions. It reads the
    low 64 bits only.
    """
    key = board.key
    offer = board.ep[board.turn]
    if offer is not None:
        key ^= ZOB_EP[board.turn][offer[0]]
    if board.mode != MODE_TEAMS:
        for seat in range(4):
            key |= (board.points[seat] & 0xFFFF) << (64 + 16 * seat)
    return key


def _fifty_limit(board):
    """The fifty-move limit in plies. Teams never plays on without a seat, so
    there it is always the one for four."""
    seats = 4 if board.mode == MODE_TEAMS else sum(board.alive)
    return FIFTY_MOVES * seats


def finish(board, history):
    """The endings that are not a seat running out of moves. Returns None while
    play goes on, else a one-word reason, with the points the rule pays already
    on the board.

    `history` is the position_key of every earlier position of the game, oldest
    first and without the current one -- the list the search takes as
    repetitions.
    Call it after resolve() says the game is still on: checkmate outranks the
    fifty-move count.

    A repeat counts positions, not visits in a row.

    The draws come before the claim: they end the game with the move, and a
    claim is a choice somebody makes after it.
    """
    drawn = drawn_by(board, history)
    if drawn:
        award_draw(board)
        return drawn
    return None if claim(board) is None else "claim"


def drawn_by(board, history):
    """The draw this position is, "fifty-move" or "threefold", or None. Pays
    nothing. `history` as for finish()."""
    if board.halfmove >= _fifty_limit(board):
        return "fifty-move"
    if history.count(position_key(board)) >= 2:
        return "threefold"
    return None


def claim(board):
    """End the game by claiming the win, if a seat can. Returns that seat.

    The claimant resigns, and the other live seat is paid for it.
    """
    seat = claimant(board)
    if seat is not None:
        board.points = list(board.points)
        for other in range(4):
            if board.alive[other] and other != seat:
                board.points[other] += ELIM_POINTS
    return seat


#: What finish() returns, for a person to read.
ENDINGS = {"claim": "win claimed, %d points ahead or more" % CLAIM_LEAD,
           "fifty-move": "fifty-move rule",
           "threefold": "threefold repetition"}


def ending_text(board, reason):
    """One line for a game finish() ended."""
    if board.mode == MODE_TEAMS:
        return "Draw: " + ENDINGS[reason]
    return "%s (%s)" % (result_text(board), ENDINGS[reason])


def play_token(board, token, settle=True):
    """Apply a from-to move token and settle the position. Returns the move.

    With settle=False the caller resolves, because it has the history.

    Returns None and leaves the board untouched when no legal move matches, or
    when a king was taken in Teams and the game is over (§7.1).

    A move list does not encode eliminations, so a receiver replaying one has
    to apply the same rule the sender did: in FFA a seat with no legal moves
    leaves the game and the turn passes over it (§7). Without the resolve,
    every token from the first elimination onward is matched against the
    wrong seat's move list -- which is why this lives here and not in each
    caller. It was copied three times and one copy left the resolve out, so
    no FFA game that finished could be exported from the GUI.
    """
    m = None if king_taken(board) is not None else gen.find_legal(board, token)
    if m is None:
        return None
    board.make(m)
    if settle:
        resolve(board)
    return m


def award_draw(board):
    """DRAW_POINTS to every seat still in the game (§8.2). FFA only; Teams draws
    pay nothing. finish() decides what counts as one."""
    if board.mode == MODE_TEAMS:
        return
    board.points = list(board.points)
    paid = DRAW_POINTS.get(sum(board.alive), 0)
    for seat in range(4):
        if board.alive[seat]:
            board.points[seat] += paid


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
