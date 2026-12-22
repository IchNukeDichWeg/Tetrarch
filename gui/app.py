#!/usr/bin/env python3
"""gui/app.py -- replay a PGN4, or play against the engine.

    python3 gui/app.py            # http://127.0.0.1:7442
    python3 gui/app.py --port 8080 --host 0.0.0.0

gui/viewer.html works on its own -- open it from disk, no server needed. This
adds the one thing a static file cannot do: run the engine. The page detects
that and shows its Evaluate panel only when served.

Default port is 7442, not 5000: macOS binds 5000 to ControlCenter (AirPlay).
$PORT is honoured as the default so harnesses that assign a port work; that is
deployment configuration, not a feature gate -- there are no hidden switches
here.

One Flask app, one page, one canvas. No framework, no build step, no npm.

The page replays PGN4 itself, in the browser. That is a second implementation
of "apply this move", so tests/js_replay_check.js compares it frame-for-frame
against tetrarch/pgn4.py and selftest.py runs that whenever node is present.
It generates no moves and tests no legality; /api/parse remains here for
callers that want the engine's own replay, including its legality errors.

The C core keeps global state (the transposition table, the search buffers) and
is not thread-safe, so evaluation requests are serialised behind a lock.
"""

import argparse
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, jsonify, request, send_from_directory  # noqa: E402

from tetrarch.board import (Board, MODE_FFA, MODE_TEAMS, SETUPS,  # noqa: E402
                            DEFAULT_SETUP, SEAT_NAMES, TYPE_CHARS,
                            PC_COLOR, PC_TYPE, VALID, DEAD_UNKNOWN,
                            move_str, sq_of, start_board)
from tetrarch import pgn4                                        # noqa: E402
from tetrarch import core                                        # noqa: E402
from tetrarch import movegen as gen                              # noqa: E402
from tetrarch import game                                        # noqa: E402
from tetrarch.search import Limits, search, search_multi         # noqa: E402

app = Flask(__name__)
ENGINE_LOCK = threading.Lock()

HERE = os.path.dirname(os.path.abspath(__file__))
NETS_DIR = os.path.join(os.path.dirname(HERE), "nets")
#: Teams fallback when nets/bundle.txt cannot answer. Pass "none" for the hand
#: eval.
DEFAULT_NET = "net-v5.nnue"

#: The same manifest uci.py dispatches on, so the browser plays what the engine
#: plays. It was hardcoded to DEFAULT_NET for both modes, which meant an FFA
#: game in the GUI was evaluated by a TEAMS net -- exactly what the bundle
#: exists to prevent, and what uci.py refuses to do. net-v5 screened at
#: -124.50 +/- 49.31 in FFA against the hand eval it would have replaced.
BUNDLE = {}
try:
    import uci as _uci                                          # noqa: E402
    BUNDLE = _uci.load_bundle(os.path.join(NETS_DIR, "bundle.txt"))
except Exception:                                               # noqa: BLE001
    pass


class BadInput(ValueError):
    """A request the client got wrong. Answered 400 with the reason.

    Every field below arrives from a browser or a script, and each endpoint
    used to read them with a bare int() or .strip(): a movetime of "abc", a
    null depth from an empty input box, a JSON body that is a list -- each was
    a 500 and a traceback in the server log for what is a client mistake.
    """


@app.errorhandler(BadInput)
def _bad_input(exc):
    return jsonify({"error": str(exc)}), 400


def _payload():
    """The JSON body as a dict; a missing or unreadable body is {}."""
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise BadInput("expected a JSON object, got %s" % type(data).__name__)
    return data


def _int(payload, name, default, lo, hi):
    """An integer field clamped to [lo, hi]. null means the default: it is
    what JSON.stringify makes of parseInt("") -- NaN -- from an empty box."""
    raw = payload.get(name)
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise BadInput("%s must be a number, got %r" % (name, raw))
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise BadInput("%s must be a number, got %r" % (name, raw)) from None
    return max(lo, min(value, hi))


def _str(payload, name, default=""):
    raw = payload.get(name, default)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise BadInput("%s must be a string, got %r" % (name, raw))
    return raw


def _bundled_net(mode, setup):
    """Basename the bundle picks, or None for the hand eval.

    FFA with no bundle line gets the hand eval rather than DEFAULT_NET, for the
    reason uci.py does the same: the default is a Teams net, and handing it to
    FFA is the mistake, not the fallback.
    """
    picked = BUNDLE.get((mode, setup))
    if picked:
        return os.path.basename(picked)
    return DEFAULT_NET if mode == MODE_TEAMS else None


@app.route("/")
def index():
    """Serve the same file that works standalone.

    gui/viewer.html opens straight off disk with no server. Served here it is
    byte-identical and simply notices that an /api/eval endpoint answers, so
    there is one page to keep correct rather than two.
    """
    return send_from_directory(HERE, "viewer.html")


@app.route("/play")
def play_page():
    """The interactive board. Needs the server -- it is the engine that plays,
    and the rules live in Python. viewer.html stays standalone and untouched."""
    return send_from_directory(HERE, "play.html")


# --- interactive play ------------------------------------------------------
#
# The client holds a FEN4, and the keys of the earlier positions, which it only
# hands back. Every reply carries the whole
# render state, so the page never applies a rule of its own: no move
# generation, no legality, no promotion logic, no elimination. viewer.html
# replays PGN4 in JavaScript and needs a differential gate for exactly that
# reason (tests/js_replay_check.js); this page cannot drift because it never
# decides anything.

def _render_state(board, history=()):
    """Settle the position and describe it. `history` is the game.position_key
    of every earlier position, which is what ends a threefold repetition."""
    history = list(history)
    ended = game.resolve(board, history)
    # What the client gets and hands back is the FEN4, which cannot say that a
    # queen was promoted (RULES.md 11.2). Render that same reading, or the
    # position never has the key it had last time and no repetition is found.
    board = Board.from_fen4(board.to_fen4(), board.mode)
    grid = []
    for rank in range(14):
        row = []
        for file in range(14):
            sq = sq_of(file, rank)
            piece = board.sq[sq] if VALID[sq] else 0
            if not piece:
                row.append(None)
                continue
            colour = PC_COLOR[piece]
            row.append({
                "c": "d" if colour == DEAD_UNKNOWN
                     else SEAT_NAMES[colour].lower(),
                "t": TYPE_CHARS[PC_TYPE[piece]],
                "dead": colour == DEAD_UNKNOWN,
            })
        grid.append(row)

    # In FFA a stuck seat is eliminated and the rest play on (§7), so the
    # state handed to the browser is the one AFTER those eliminations -- an
    # earlier version reported checkmate and stopped, which deadlocked every
    # FFA game at the first mate.
    legal = [move_str(m) for m in gen.gen_legal(board)]
    in_check = gen.in_check(board, board.turn)
    finished = None if ended else game.finish(board, history)
    if ended:
        legal = []          # after a king is taken the next seat still has some
    if finished:
        # A repetition, the fifty-move rule or a claimed win. The seat to move
        # still has moves, so the status has to say it is over.
        status, legal = "over", []
        ended = {"text": game.ending_text(board, finished)}
    elif ended is None:
        status = "check" if in_check else "playing"
    elif board.mode == MODE_TEAMS:
        status = ended["over"]                      # checkmate | stalemate
    else:
        # The FFA end is neither: the points decide it, and the seat to move
        # can still have legal moves. A status the client cannot match would
        # leave it ticking forever, so this is a value and not a sentence.
        status = "over"
    return {
        "fen4": board.to_fen4().replace("\n", ""),
        "grid": grid,
        "turn": SEAT_NAMES[board.turn],
        "alive": [bool(a) for a in board.alive],
        "points": [int(p) for p in board.points],
        "legal": legal,
        # The client hands these back with the next move. Hex, because a
        # 128-bit key does not fit a JavaScript number. No position older than
        # the last live capture, pawn move or elimination can repeat, so the
        # rest is dropped.
        "keys": ["%x" % k for k in
                 (history[-board.halfmove:] if board.halfmove else [])],
        "status": status,
        "result": ended["text"] if ended else None,
    }


#: The fifty-move rule ends a game before it can hold more keys than this.
MAX_KEYS = 4 * game.FIFTY_MOVES


def _keys_from(payload):
    """The earlier positions of the game, as _render_state sent them. The
    server keeps no game, so without these it can neither end a threefold
    repetition nor let the engine see one coming (§10.2)."""
    keys = payload.get("keys") or []
    if not isinstance(keys, list) or len(keys) > MAX_KEYS:
        raise BadInput("keys must be a list of at most %d position keys"
                       % MAX_KEYS)
    try:
        return [int(k, 16) & (2 ** 128 - 1) for k in keys]
    except (TypeError, ValueError):
        raise BadInput("keys must be hexadecimal strings") from None


def _board_from(payload):
    mode = MODE_FFA if payload.get("mode") == "ffa" else MODE_TEAMS
    return Board.from_fen4(_str(payload, "fen4"), mode), mode


@app.route("/api/play/new", methods=["POST"])
def api_play_new():
    payload = _payload()
    setup = _str(payload, "setup", DEFAULT_SETUP)
    if setup not in SETUPS:
        return jsonify({"error": "unknown setup %r" % setup}), 400
    mode = MODE_FFA if payload.get("mode") == "ffa" else MODE_TEAMS
    return jsonify(_render_state(start_board(setup, mode)))


@app.route("/api/play/move", methods=["POST"])
def api_play_move():
    payload = _payload()
    try:
        board, _ = _board_from(payload)
    except BadInput:
        raise
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    token = _str(payload, "move")
    history = _keys_from(payload) + [game.position_key(board)]
    # _render_state settles it: a draw comes before a stalemate, and only the
    # history says that it is one.
    if game.play_token(board, token, settle=False) is None:
        return jsonify({"error": "illegal move %r" % token}), 400
    return jsonify(_render_state(board, history))


@app.route("/api/play/engine", methods=["POST"])
def api_play_engine():
    """Search, play the move, return the new state.

    One endpoint rather than eval-then-move: two calls would let the position
    change between them, and the client would have to know how to apply a move
    to do anything with the answer.

    With "apply": false the move is searched and reported but not played --
    that is the hint button, and it is the same code path so a hint can never
    disagree with what the engine would actually do.
    """
    payload = _payload()
    try:
        board, mode = _board_from(payload)
    except BadInput:
        raise
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": str(exc)}), 400

    # _render_state resolves eliminations, so an FFA game that has just lost a
    # seat comes back playable rather than stuck.
    history = _keys_from(payload)
    if game.resolve(board.copy(), history):
        return jsonify(_render_state(board, history))
    game.resolve(board)
    movetime = _int(payload, "movetime", 1000, 50, 30000)
    want_net = (_str(payload, "net") or "auto").strip()
    if want_net == "auto":
        want_net = _bundled_net(mode, _str(payload, "setup",
                                           DEFAULT_SETUP)) or ""
    elif want_net == "none":
        want_net = ""                   # as /api/eval spells the hand eval
    with ENGINE_LOCK:
        note = _select_net(want_net)
        core.clear_hash()
        # A Teams position carrying a dead seat is bad input, not a server
        # fault: search refuses it (§7) and this used to be the only shape in
        # the whole API that came back 500 instead of 400.
        try:
            result = search(board, Limits(movetime=movetime), None, history)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if not result.best:
        return jsonify({"error": "no move found"}), 500
    played = move_str(result.best)
    if payload.get("apply", True):
        for m in gen.gen_legal(board):
            if move_str(m) == played:
                history = history + [game.position_key(board)]
                board.make(m)
                break
    state = _render_state(board, history)
    state.update({"move": played, "score": result.score, "depth": result.depth,
                  "nodes": result.nodes, "nps": result.nps, "note": note})
    return jsonify(state)


#: Which net the engine is currently playing with; None means the hand eval.
_LOADED_NET = None


def _select_net(name):
    """Load a net from nets/ by bare filename, or the hand eval for "".

    Only a basename that already exists in nets/ is accepted -- the value comes
    from the browser, so it never reaches the filesystem as a path.
    """
    global _LOADED_NET
    note = None
    if name and (os.path.basename(name) != name
                 or not name.endswith(".nnue")
                 or not os.path.exists(os.path.join(NETS_DIR, name))):
        # And then actually use it. This returned the note and left whatever
        # net the previous request loaded in place, so a reply could say "hand
        # eval" while net-v7 played.
        note = "unknown net %r; using the hand eval" % name
        name = ""
    name = name or None
    if name != _LOADED_NET:
        if name is None:
            core.unload_net()
        else:
            from tetrarch import nnue
            core.load_net(nnue.Net.load(os.path.join(NETS_DIR, name)))
        _LOADED_NET = name
    return note


@app.route("/api/play/pgn", methods=["POST"])
def api_play_pgn():
    """The game so far as PGN4, replayed from the start and the move list.

    pgn4.write already exists and is gated against pgn4.parse, so this replays
    rather than formatting anything itself -- a second move formatter is the
    thing that drifts.

    Tags follow the standard 4PC export, including the named StartFen4, so
    the result loads in other 4PC viewers and not only in ours.
    """
    payload = _payload()
    setup = _str(payload, "setup", DEFAULT_SETUP)
    if setup not in SETUPS:
        return jsonify({"error": "unknown setup %r" % setup}), 400
    mode = MODE_FFA if payload.get("mode") == "ffa" else MODE_TEAMS
    board = start_board(setup, mode)
    tokens = payload.get("moves") or []
    if not (isinstance(tokens, list)
            and all(isinstance(t, str) for t in tokens)):
        raise BadInput("moves must be a list of move strings")
    moves = []
    for token in tokens:
        # game.play_token, not a local copy: this loop had no resolve between
        # moves, so from the first elimination onward every token was matched
        # against the wrong seat's move list and the endpoint returned 400 for
        # a game the client legitimately played -- meaning NO FFA game that
        # finished could be exported, since the mode ends by eliminating three
        # seats. pgn4.write three lines below applies the cascade, so the two
        # halves of this one function disagreed about the rules.
        found = game.play_token(board, token)
        if found is None:
            return jsonify({"error": "illegal move %r at ply %d"
                            % (token, len(moves))}), 400
        moves.append(found)
    # Only CurrentMove: pgn4.write supplies Variant, RuleVariants and the
    # named StartFen4 itself, and it knows the FFA rule list differs.
    text = pgn4.write(start_board(setup, mode), moves,
                      tags={"CurrentMove": str(len(moves))})
    return jsonify({"pgn4": text})


#: What each net measured against the one before it. Kept here rather than in
#: the page so there is one place where a result is written down, and it is the
#: same place the file lives. Every figure traces to docs/AB.md.
#:
#: Only v0 and v1 were measured against the hand eval directly, so v1-vs-v0 is
#: a difference of two results rather than a head-to-head, and says so. v2 was
#: measured under the accumulator bug and is void -- reporting -226 next to two
#: honest numbers would be worse than reporting nothing.
NET_ELO = [
    {"file": "net-v0.nnue", "label": "v0", "vs": "hand eval",
     "elo": -40.13, "err": 7.01},
    {"file": "net-v1.nnue", "label": "v1", "vs": "v0",
     "elo": 37.87, "err": None,
     "note": "difference of two results against the hand eval, "
             "not a head-to-head A/B"},
    {"file": "net-v2.nnue", "label": "v2", "vs": "v1", "elo": None,
     "note": "measured under the accumulator bug -- the number does not stand"},
    {"file": "net-v4.nnue", "label": "v4", "vs": "v1",
     "elo": 90.22, "err": 15.13,
     "note": "Shipped in v6. Against the hand eval +76.79 \u00b1 6.87 on a "
             "clock and +135.19 \u00b1 7.36 at fixed nodes, 10,000 games "
             "each. The figure shown is against its own teacher, net v1, at "
             "fixed time -- generation N+1 beating generation N is what the "
             "whole NNUE phase rested on. There is no v3: that generation's "
             "data was discarded."},
    {"file": "net-v5.nnue", "label": "v5", "vs": "v4",
     "elo": 7.78, "err": 4.61,
     "note": "Shipped in v7: the engine's evaluation. Against net v4, "
             "+7.78 \u00b1 4.61 at fixed time and +10.50 \u00b1 4.59 at "
             "fixed nodes, 20,000 games each. A third compounding "
             "generation, and a much smaller step than the ones before it."},
]


@app.route("/api/version")
def api_version():
    """So a page can say which engine it is talking to rather than assume."""
    import uci
    return jsonify({"version": uci.VERSION, "name": uci.NAME})


@app.route("/api/play/nets")
def api_play_nets():
    """Nets on disk, each with what it measured against the previous one.

    The default is `auto`, which follows nets/bundle.txt for whichever mode the
    board is in -- the same dispatch uci.py uses. Naming a net here instead
    meant the page sent net-v5 on every request, so an FFA game in the browser
    was evaluated by a TEAMS net; net-v5 screened at -124.50 +/- 49.31 in FFA.

    v0 and v1 lost; v2 is void, having been trained on data a broken engine
    produced; v9r is a rejection kept so it stays checkable.
    """
    try:
        found = set(n for n in os.listdir(NETS_DIR) if n.endswith(".nnue"))
    except OSError:
        found = set()
    auto = [{"file": "auto", "label": "bundled (follows the mode)",
             "note": "nets/bundle.txt: net-v5 or net-v7 in Teams by setup, "
                     "net-ffa3 in FFA. The same choice the engine makes.",
             "default": True}]
    known = {e["file"]: e for e in NET_ELO}
    order = {e["file"]: i for i, e in enumerate(NET_ELO)}
    nets = []
    for name in sorted(found, key=lambda n: (order.get(n, 999), n)):
        entry = dict(known.get(name, {"file": name,
                                      "label": name[:-5], "vs": None,
                                      "elo": None, "err": None,
                                      "note": "not measured"}))
        entry["file"] = name
        nets.append(entry)
    return jsonify({"nets": auto + nets})


@app.route("/api/parse", methods=["POST"])
def api_parse():
    text = _str(_payload(), "pgn4")
    if not text.strip():
        return jsonify({"error": "nothing to parse"}), 400
    try:
        game = pgn4.parse(text)
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": "could not read the PGN4: %s" % exc}), 400

    try:
        frames, terminations = pgn4.replay(game)
        error = None
    except pgn4.Pgn4Error as exc:
        # Replay as far as it got, so a game that breaks at move 40 still shows
        # the first 39. Silently truncating would be worse than saying so.
        #
        # The ply comes from the replayer that actually failed. It used to
        # come from a second walk of the game in here, which applied a
        # DIFFERENT elimination rule (alive[turn] = False rather than
        # eliminate, and no recompute_key) and read a bare "#" as a move,
        # because "#".rstrip("+#") is "" -- so the viewer was truncated at the
        # checkmate instead of at the real error.
        frames, terminations = pgn4.replay(game, limit=exc.ply)
        error = str(exc)
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": "replay failed: %s" % exc}), 400

    return jsonify({
        "tags": game.tags,
        "mode": "teams" if game.mode == MODE_TEAMS else "ffa",
        "setup": game.setup,
        "frames": frames,
        "terminations": terminations,
        "tokens": game.tokens,
        "error": error,
    })


@app.route("/api/eval", methods=["POST"])
def api_eval():
    payload = _payload()
    fen4 = _str(payload, "fen4")
    depth = _int(payload, "depth", 6, 1, 12)
    mode = MODE_FFA if payload.get("mode") == "ffa" else MODE_TEAMS
    try:
        board = Board.from_fen4(fen4, mode)
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": str(exc)}), 400

    ended = game.resolve(board)
    if ended:
        return jsonify({"terminal": ended["text"]})
    # Above one line the root gives up its cutoffs so every line has a real
    # score rather than a bound; that costs several times the nodes, which is
    # why it is asked for rather than always on.
    lines = _int(payload, "lines", 1, 1, 8)
    want = (_str(payload, "net") or "auto").strip()
    if want == "auto":
        want = _bundled_net(mode, _str(payload, "setup",
                                       DEFAULT_SETUP)) or "none"
    with ENGINE_LOCK:
        # Selected inside the lock: the loaded net is global state, so without
        # this the viewer would analyse with whatever the play page left behind.
        note = _select_net("" if want in (None, "none") else want)
        core.clear_hash()
        # Same shape as /api/play/engine: a refused position is a 400.
        try:
            results = search_multi(board, Limits(depth=depth), lines)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if not results:
        return jsonify({"error": "no move found"}), 500
    top = results[0]
    return jsonify({
        "score": top.score,
        "depth": top.depth,
        "nodes": top.nodes,
        "nps": top.nps,
        "best": move_str(top.best) if top.best else None,
        "lines": [{"move": move_str(r.best), "score": r.score,
                   "depth": r.depth, "nodes": r.nodes,
                   "pv": [move_str(m) for m in
                          (r.pv or core.pv(board, r.best))]}
                  for r in results],
        "net": _LOADED_NET or "hand eval",
        "note": note,
    })


@app.route("/api/legal", methods=["POST"])
def api_legal():
    """Legal moves for the position, so the board can highlight them."""
    payload = _payload()
    mode = MODE_FFA if payload.get("mode") == "ffa" else MODE_TEAMS
    try:
        board = Board.from_fen4(_str(payload, "fen4"), mode)
    except Exception as exc:                                    # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    return jsonify({"moves": [move_str(m) for m in gen.gen_legal(board)]})


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 7442)))
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    print("Tetrarch viewer on http://%s:%d" % (args.host, args.port))
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)


if __name__ == "__main__":
    main()
