"""ctypes binding to the C core.

The C library declares no chess constants of its own. Everything it needs --
VALID, COMPACT, the Zobrist keys, the piece encoding, pawn geometry, promotion
ranks and castling squares -- is built here from `board.py` and pushed across
in one `tt_init` call. `board.py` stays the single definition; a duplicated
table is a divergence waiting for one side to be edited.

Struct layouts are asserted against the C `sizeof` at load time, so a mismatch
is a loud startup failure rather than silently misread memory.

The library is located relative to this file, never from a hardcoded path.
"""

import ctypes
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time

from . import board as B
from . import eval_hand

NSQ = B.NSQ
NPIECE = B.NPIECE
MAX_MOVES = 1024
DEFAULT_TT_MB = 64

_HERE = os.path.dirname(os.path.abspath(__file__))
#: TETRARCH_LIB points the binding at a different build. The reason it exists
#: is measurement: comparing two builds means alternating between them in one
#: session, because anything else compares them under different machine load.
#: Windows builds a DLL and carries no `lib` prefix; everywhere else keeps the .so
#: this has always loaded. Nothing else about the binding changes -- the C is
#: identical and MinGW exports all 58 symbols without any annotation.
_LIBNAME = "tetrarch.dll" if sys.platform == "win32" else "libtetrarch.so"
LIB_PATH = os.environ.get("TETRARCH_LIB") or os.path.join(
    os.path.dirname(_HERE), "build", _LIBNAME)


class TtParams(ctypes.Structure):
    _fields_ = [
        ("zob_piece", ctypes.c_uint64 * NSQ * NPIECE),
        ("zob_ep", ctypes.c_uint64 * NSQ * 4),
        ("zob_turn", ctypes.c_uint64 * 4),
        ("zob_ck", ctypes.c_uint64 * 4),
        ("zob_cq", ctypes.c_uint64 * 4),
        ("zob_alive", ctypes.c_uint64 * 4),
        ("zob_points", ctypes.c_uint64 * 4),
        ("valid", ctypes.c_uint8 * NSQ),
        ("compact", ctypes.c_uint8 * NSQ),
        ("pc_color", ctypes.c_uint8 * NPIECE),
        ("pc_type", ctypes.c_uint8 * NPIECE),
        ("pawn_coord", ctypes.c_uint8 * NSQ * 4),
        ("rook_home", ctypes.c_uint8 * NSQ),
        ("pawn_push", ctypes.c_int32 * 4),
        ("pawn_takes", ctypes.c_int32 * 2 * 4),
        ("knight_deltas", ctypes.c_int32 * 8),
        ("queen_dirs", ctypes.c_int32 * 8),
        ("diag", ctypes.c_int32 * 4),
        ("ortho", ctypes.c_int32 * 4),
        ("promo_coord", ctypes.c_int32 * 2),
        ("promo_choices", ctypes.c_int32 * 4 * 2),
        ("n_promo_choices", ctypes.c_int32 * 2),
        ("king_home", ctypes.c_int32 * 2 * 4),
        ("castle", ctypes.c_int32 * 10 * 2 * 2 * 4),
        ("piece_value", ctypes.c_int32 * B.NTYPE),
        ("king_danger", ctypes.c_int32),
        ("mobility", ctypes.c_int32),
        ("mobility_cap", ctypes.c_int32),
        ("rot_to_persp", ctypes.c_uint8 * NSQ * 4),
        ("feature_type", ctypes.c_int32 * B.NTYPE),
    ]


class TtNetView(ctypes.Structure):
    """Pointers to a net's arrays. The C side memcpys immediately, so the
    numpy arrays only have to outlive the call."""
    _fields_ = [
        ("version", ctypes.c_int32),
        ("w1", ctypes.POINTER(ctypes.c_int16)),
        ("b1", ctypes.POINTER(ctypes.c_int32)),
        ("w2", ctypes.POINTER(ctypes.c_int8)),
        ("b2", ctypes.POINTER(ctypes.c_int32)),
        ("w3", ctypes.POINTER(ctypes.c_int8)),
        ("b3", ctypes.POINTER(ctypes.c_int32)),
        ("w4", ctypes.POINTER(ctypes.c_int8)),
        ("b4", ctypes.POINTER(ctypes.c_int32)),
    ]


class TtResult(ctypes.Structure):
    _fields_ = [
        ("nodes", ctypes.c_uint64),
        ("score", ctypes.c_int32),
        ("best", ctypes.c_uint32),
        ("depth", ctypes.c_int32),
        ("aborted", ctypes.c_int32),
        ("completed", ctypes.c_int32),   # root moves finished before an abort
    ]


class TtBoard(ctypes.Structure):
    _fields_ = [
        ("key", ctypes.c_uint64),
        ("halfmove", ctypes.c_int32),
        ("ep_target", ctypes.c_int16 * 4),
        ("ep_victim", ctypes.c_int16 * 4),
        ("kings", ctypes.c_int16 * 4),
        ("points", ctypes.c_uint16 * 4),
        ("sq", ctypes.c_uint8 * NSQ),
        ("turn", ctypes.c_uint8),
        ("mode", ctypes.c_uint8),
        ("pawn_base_rank", ctypes.c_uint8),
        ("alive", ctypes.c_uint8 * 4),
        ("ck", ctypes.c_uint8 * 4),
        ("cq", ctypes.c_uint8 * 4),
    ]


class CoreUnavailable(RuntimeError):
    pass


_lib = None


def build_params():
    """Every parameter the C core runs on, derived from the Python reference."""
    p = TtParams()

    for piece in range(NPIECE):
        for sq in range(NSQ):
            p.zob_piece[piece][sq] = B.ZOB_PIECE[piece][sq]
    for c in range(4):
        for sq in range(NSQ):
            p.zob_ep[c][sq] = B.ZOB_EP[c][sq]
        p.zob_turn[c] = B.ZOB_TURN[c]
        p.zob_ck[c] = B.ZOB_CK[c]
        p.zob_cq[c] = B.ZOB_CQ[c]
        p.zob_alive[c] = B.ZOB_ALIVE[c]
        p.zob_points[c] = B.ZOB_POINTS[c]

    for sq in range(NSQ):
        p.valid[sq] = B.VALID[sq]
        p.compact[sq] = B.COMPACT[sq]
        p.rook_home[sq] = B.ROOK_HOME.get(sq, -1) + 1
        for c in range(4):
            p.pawn_coord[c][sq] = B.pawn_coord(c, sq) & 0xFF
    for i in range(NPIECE):
        p.pc_color[i] = B.PC_COLOR[i]
        p.pc_type[i] = B.PC_TYPE[i]

    for c in range(4):
        p.pawn_push[c] = B.PAWN_PUSH[c]
        for i in range(2):
            p.pawn_takes[c][i] = B.PAWN_TAKES[c][i]
    for i in range(8):
        p.knight_deltas[i] = B.KNIGHT_DELTAS[i]
        p.queen_dirs[i] = B.QUEEN_DIRS[i]
    for i in range(4):
        p.diag[i] = B.DIAG[i]
        p.ortho[i] = B.ORTHO[i]

    for mode in (B.MODE_FFA, B.MODE_TEAMS):
        p.promo_coord[mode] = B.PROMO_COORD[mode]
        choices = B.PROMO_CHOICES[mode]
        p.n_promo_choices[mode] = len(choices)
        for i, choice in enumerate(choices):
            p.promo_choices[mode][i] = choice

    # Castling geometry, in the order the C core indexes it: the seat's two
    # possible king homes, low square first, then short side then long.
    for c in range(4):
        homes = sorted(k for (cc, k) in B.CASTLE_GEO if cc == c)
        assert len(homes) == 2, homes
        for h, king_sq in enumerate(homes):
            p.king_home[c][h] = king_sq
            sides = B.CASTLE_GEO[(c, king_sq)]
            for side in (B.SHORT, B.LONG):
                rook_from, king_to, rook_to, between, safe = sides[side]
                assert len(between) <= 3 and len(safe) == 3
                g = p.castle[c][h][side]
                g[0] = rook_from
                g[1] = king_to
                g[2] = rook_to
                g[3] = len(between)
                for i, sq in enumerate(between):
                    g[4 + i] = sq
                for i, sq in enumerate(safe):
                    g[7 + i] = sq

    # throwaway: deleted at Phase 4 along with eval_hand.py
    for t in range(B.NTYPE):
        p.piece_value[t] = eval_hand.PIECE_VALUE[t]
    p.king_danger = eval_hand.KING_DANGER
    p.mobility = eval_hand.MOBILITY
    p.mobility_cap = eval_hand.MOBILITY_CAP

    # NNUE geometry, from the same definition the trainer uses.
    from . import nnue
    for persp in range(4):
        for sq in range(NSQ):
            p.rot_to_persp[persp][sq] = nnue.ROT_TO_PERSP[persp][sq]
    for t in range(B.NTYPE):
        p.feature_type[t] = nnue.FEATURE_TYPE[t]
    return p


def _declare(lib):
    """Give ctypes the types of every function the binding calls."""
    lib.tt_params_size.restype = ctypes.c_int
    lib.tt_board_size.restype = ctypes.c_int
    lib.tt_ready.restype = ctypes.c_int
    lib.tt_init.argtypes = [ctypes.POINTER(TtParams)]
    lib.tt_perft.restype = ctypes.c_uint64
    lib.tt_perft.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int]
    lib.tt_gen_legal.restype = ctypes.c_int
    lib.tt_gen_legal.argtypes = [ctypes.POINTER(TtBoard),
                                 ctypes.POINTER(ctypes.c_uint32)]
    lib.tt_gen_pseudo.restype = ctypes.c_int
    lib.tt_gen_pseudo.argtypes = [ctypes.POINTER(TtBoard),
                                  ctypes.POINTER(ctypes.c_uint32)]
    lib.tt_gen_split_disagreements.restype = ctypes.c_int
    lib.tt_gen_split_disagreements.argtypes = [ctypes.POINTER(TtBoard)]
    lib.tt_recompute_key.restype = ctypes.c_uint64
    lib.tt_recompute_key.argtypes = [ctypes.POINTER(TtBoard)]
    lib.tt_is_attacked.restype = ctypes.c_int
    lib.tt_is_attacked.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int,
                                   ctypes.c_int]
    lib.tt_key_check.restype = ctypes.c_uint64
    lib.tt_key_check.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int]
    lib.tt_eval.restype = ctypes.c_int32
    lib.tt_eval.argtypes = [ctypes.POINTER(TtBoard)]
    lib.tt_alloc.restype = ctypes.c_int
    lib.tt_alloc.argtypes = [ctypes.c_int]
    lib.tt_size.restype = ctypes.c_uint64
    lib.tt_where.restype = ctypes.c_void_p
    lib.tt_share.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    lib.tt_stop.argtypes = []
    lib.tt_result_size.restype = ctypes.c_int
    lib.tt_search.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int,
                              ctypes.c_uint64, ctypes.POINTER(TtResult)]
    lib.tt_search_only.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int,
                                   ctypes.c_uint64, ctypes.c_uint32,
                                   ctypes.POINTER(TtResult)]
    lib.tt_nnue_dims.argtypes = [ctypes.POINTER(ctypes.c_int32)]
    lib.tt_load_net.restype = ctypes.c_int
    lib.tt_load_net.argtypes = [ctypes.POINTER(TtNetView)]
    lib.tt_pv.restype = ctypes.c_int
    lib.tt_pv.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32), ctypes.c_int]
    lib.tt_set_mobility.argtypes = [ctypes.c_int]
    lib.tt_get_mobility.restype = ctypes.c_int
    lib.tt_net_loaded.restype = ctypes.c_int
    lib.tt_nnue_acc_matches.restype = ctypes.c_int
    lib.tt_nnue_acc_matches.argtypes = [ctypes.POINTER(TtBoard)]
    lib.tt_undo_size.restype = ctypes.c_int
    lib.tt_make.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_uint32,
                            ctypes.c_void_p]
    lib.tt_unmake.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_uint32,
                              ctypes.c_void_p]
    lib.tt_set_killers.argtypes = [ctypes.c_int]
    lib.tt_get_killers.restype = ctypes.c_int
    lib.tt_set_history.argtypes = [ctypes.c_int]
    lib.tt_get_history.restype = ctypes.c_int
    lib.tt_set_history_malus.argtypes = [ctypes.c_int]
    lib.tt_get_history_malus.restype = ctypes.c_int
    lib.tt_set_rep_history.argtypes = [ctypes.POINTER(ctypes.c_uint64),
                                       ctypes.c_int]
    lib.tt_clear.argtypes = []
    lib.tt_unload_net.argtypes = []
    lib.tt_set_rep_detect.argtypes = [ctypes.c_int]
    lib.tt_set_see_order.argtypes = [ctypes.c_int]
    lib.tt_get_see_order.restype = ctypes.c_int
    lib.tt_set_see_prune.argtypes = [ctypes.c_int]
    lib.tt_get_see_prune.restype = ctypes.c_int
    lib.tt_see.restype = ctypes.c_int32
    lib.tt_see.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_uint32]
    lib.tt_legality_disagreements.restype = ctypes.c_int
    lib.tt_legality_disagreements.argtypes = [ctypes.POINTER(TtBoard)]
    for name in ("tt_ffa_next_mated", "tt_ffa_elimination_faults"):
        getattr(lib, name).restype = ctypes.c_int
        getattr(lib, name).argtypes = [ctypes.POINTER(TtBoard)]
    lib.tt_ffa_leaf.restype = ctypes.c_int32
    lib.tt_ffa_leaf.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int]
    lib.tt_ffa_check_disagreements.restype = ctypes.c_int
    lib.tt_ffa_check_disagreements.argtypes = [ctypes.POINTER(TtBoard),
                                               ctypes.c_int]
    lib.tt_search_makes.restype = ctypes.c_uint64
    lib.tt_search_evals.restype = ctypes.c_uint64
    lib.tt_search_gens.restype = ctypes.c_uint64
    lib.tt_bench_eval.restype = ctypes.c_double
    lib.tt_bench_eval.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int]
    lib.tt_bench_nnue_stage.restype = ctypes.c_double
    lib.tt_bench_nnue_stage.argtypes = [ctypes.POINTER(TtBoard),
                                        ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int]
    lib.tt_bench_gen.restype = ctypes.c_double
    lib.tt_bench_gen.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int,
                                 ctypes.c_int]
    lib.tt_bench_makeunmake.restype = ctypes.c_double
    lib.tt_bench_makeunmake.argtypes = [ctypes.POINTER(TtBoard),
                                        ctypes.c_int]
    lib.tt_get_rep_detect.restype = ctypes.c_int
    lib.tt_set_pvs.argtypes = [ctypes.c_int]
    lib.tt_get_pvs.restype = ctypes.c_int
    lib.tt_set_lmr.argtypes = [ctypes.c_int]
    lib.tt_get_lmr.restype = ctypes.c_int
    lib.tt_param_pairs.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    lib.tt_set_lmr_params.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tt_set_lazy_eval.argtypes = [ctypes.c_int]
    lib.tt_get_lazy_eval.restype = ctypes.c_int
    lib.tt_set_lmp.argtypes = [ctypes.c_int]
    lib.tt_get_lmp.restype = ctypes.c_int
    lib.tt_set_lmp_params.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tt_set_qs_evasions.argtypes = [ctypes.c_int]
    lib.tt_set_root_hint.argtypes = [ctypes.c_uint32]
    for name in ("null_move", "rfp", "ffa_killers", "ffa_lmr", "ffa_lmp",
                 "ffa_points_goal", "ffa_rep_points",
                 "ffa_mate_at_once", "ffa_quiesce", "ffa_tempo"):
        getattr(lib, "tt_set_" + name).argtypes = [ctypes.c_int]
        getattr(lib, "tt_get_" + name).restype = ctypes.c_int
    lib.tt_set_null_params.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tt_set_rfp_params.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.tt_get_qs_evasions.restype = ctypes.c_int
    lib.tt_divide.restype = ctypes.c_int
    lib.tt_divide.argtypes = [ctypes.POINTER(TtBoard), ctypes.c_int,
                              ctypes.POINTER(ctypes.c_uint32),
                              ctypes.POINTER(ctypes.c_uint64)]
    for name in ("tt_ffa_capture_points", "tt_ffa_elim_points",
                 "tt_ffa_draw_points",
                 "tt_get_ffa_tt"):
        getattr(lib, name).restype = ctypes.c_int
    lib.tt_set_ffa_tt.argtypes = [ctypes.c_int]
    # A named build may be older than this function; load() refuses build/'s.
    if hasattr(lib, "tt_src_id"):
        lib.tt_src_id.restype = ctypes.c_char_p


#: The C source the library is built from. A tree without it is not checked.
SRC_PATH = os.path.join(os.path.dirname(_HERE), "src", "c", "tetrarch.c")


def source_id():
    """sha256 of the C source, as setup.sh writes it into the library."""
    try:
        with open(SRC_PATH, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return None


def library_id():
    """The source hash that the loaded library carries, "" when it has none: a
    build by hand, or one from before the hash."""
    return _id_of(load())


def _id_of(lib):
    return lib.tt_src_id().decode() if hasattr(lib, "tt_src_id") else ""


class _Names:
    """Stands in for the library and notes each name that is looked up."""

    def __init__(self):
        self.names = set()

    def __getattr__(self, name):
        self.names.add(name)
        return type("Symbol", (), {})()


def symbols():
    """Every function the binding needs, for win-crosscheck.sh. Taken from
    _declare itself, so a name built from a string cannot be missed."""
    seen = _Names()
    _declare(seen)
    return sorted(seen.names)


def load(path=None):
    """Load and initialise the C core. Idempotent; raises if unavailable.

    The library in build/ has to come from the source beside it. One that is
    named, by `path` or by TETRARCH_LIB, is meant to differ and is not checked.
    """
    global _lib
    if _lib is not None:
        return _lib
    lib_path = path or LIB_PATH
    if not os.path.exists(lib_path):
        raise CoreUnavailable(
            "%s not built -- run ./setup.sh" % os.path.basename(lib_path))
    lib = ctypes.CDLL(lib_path)

    # A .so built before the current Python is the likeliest failure here:
    # `git pull` updates the source but never rebuilds. Without this the
    # first missing symbol surfaces as a bare AttributeError, often from
    # inside a worker process, which reads like a code bug rather than a
    # stale build.
    try:
        _declare(lib)
        if path is None and not os.environ.get("TETRARCH_LIB"):
            built, source = _id_of(lib), source_id()
            if source is not None and built != source:
                raise CoreUnavailable(
                    "%s is stale: src/c/tetrarch.c is not the source it was "
                    "built from -- run ./setup.sh --no-test to rebuild"
                    % os.path.basename(lib_path))

        # Layout agreement. A silent mismatch here would misread every field.
        if lib.tt_params_size() != ctypes.sizeof(TtParams):
            raise CoreUnavailable("TtParams layout mismatch: C %d, Python %d"
                                  % (lib.tt_params_size(), ctypes.sizeof(TtParams)))
        if lib.tt_board_size() != ctypes.sizeof(TtBoard):
            raise CoreUnavailable("TtBoard layout mismatch: C %d, Python %d"
                                  % (lib.tt_board_size(), ctypes.sizeof(TtBoard)))
        if lib.tt_result_size() != ctypes.sizeof(TtResult):
            raise CoreUnavailable("TtResult layout mismatch: C %d, Python %d"
                                  % (lib.tt_result_size(), ctypes.sizeof(TtResult)))

        # NNUE geometry has to be a compile-time constant in C, so it is declared
        # in both places; a mismatch is a loud startup failure rather than a net
        # that reads its own weights wrong.
        from . import nnue
        dims = (ctypes.c_int32 * 8)()
        lib.tt_nnue_dims(dims)
        want = (nnue.NFEATURES, nnue.L1, nnue.NEXTRA, nnue.L2, nnue.L3,
                nnue.SHIFT1, nnue.SHIFT2, nnue.SHIFT_OUT)
        if tuple(dims) != want:
            raise CoreUnavailable("NNUE geometry mismatch: C %s, Python %s"
                                  % (tuple(dims), want))

        params = build_params()
        lib.tt_init(ctypes.byref(params))
        if not lib.tt_ready():
            raise CoreUnavailable("tt_init did not take")
        if not lib.tt_alloc(DEFAULT_TT_MB):
            raise CoreUnavailable("could not allocate the transposition table")
        _lib = lib
    except AttributeError as exc:
        raise CoreUnavailable(
            "%s is stale (%s) -- run ./setup.sh to rebuild"
            % (os.path.basename(lib_path), exc)) from None
    return lib


#: Counts what makes the copies of set_threads out of date: a new table, a
#: cleared one, another net.
_epoch = 0


def _changed():
    global _epoch
    _epoch += 1


def _memory_mb():
    """Physical memory, or 0 where Python cannot tell (Windows)."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") >> 20
    except (AttributeError, ValueError, OSError):
        return 0


def set_hash(mb):
    """Resize and clear the transposition table."""
    lib = load()
    # The system hands out more than it has and fails later, when the table is
    # written: then it is swap, or the process is killed.
    memory = _memory_mb()
    if memory and mb > memory:
        raise CoreUnavailable("could not allocate a %d MB transposition table: "
                              "this machine has %d MB of memory" % (mb, memory))
    _changed()
    if not lib.tt_alloc(int(mb)):
        raise CoreUnavailable("could not allocate a %d MB transposition table" % mb)
    return int(lib.tt_size())


def clear_hash():
    _changed()
    load().tt_clear()


#: The net that plays, for the copies of set_threads. None is the hand eval.
_net = None


def load_net(net):
    """Push a `nnue.Net` into the C core. From then on tt_eval is the net."""
    global _net
    lib = load()
    _push_net(lib, net)
    _net = net
    _changed()
    # Every stored score was produced by the previous evaluation function, so
    # the table is now poison: probes would serve NNUE scores to a hand-eval
    # search and the other way round. Costs nothing here and silently corrupts
    # any A/B that switches eval at runtime if forgotten.
    lib.tt_clear()
    return True


def _push_net(lib, net):
    import numpy as np
    arrays = [np.ascontiguousarray(net.w1, dtype=np.int16),
              np.ascontiguousarray(net.b1, dtype=np.int32),
              np.ascontiguousarray(net.w2, dtype=np.int8),
              np.ascontiguousarray(net.b2, dtype=np.int32),
              np.ascontiguousarray(net.w3, dtype=np.int8),
              np.ascontiguousarray(net.b3, dtype=np.int32),
              np.ascontiguousarray(net.w4, dtype=np.int8),
              np.ascontiguousarray(net.b4, dtype=np.int32)]
    types = [ctypes.c_int16, ctypes.c_int32, ctypes.c_int8, ctypes.c_int32,
             ctypes.c_int8, ctypes.c_int32, ctypes.c_int8, ctypes.c_int32]
    view = TtNetView(getattr(net, "version", 1),
                     *[a.ctypes.data_as(ctypes.POINTER(t))
                       for a, t in zip(arrays, types)])
    if not lib.tt_load_net(ctypes.byref(view)):
        raise CoreUnavailable("could not allocate the net")


def unload_net():
    """Back to the throwaway hand eval. Clears the table for the same reason
    load_net does."""
    global _net
    lib = load()
    _net = None
    _changed()
    lib.tt_unload_net()
    lib.tt_clear()


MAX_PV = 32


def pv(board, first, limit=MAX_PV):
    """The principal variation, walked out of the transposition table.

    `first` is the move the search returned; the root is not in the table on
    purpose (see tt_pv). Only meaningful straight after searching this
    position, and it can come back short -- a stale entry is dropped rather
    than printed, because a wrong variation is worse than a brief one.
    """
    buf = (ctypes.c_uint32 * MAX_PV)()
    n = load().tt_pv(ctypes.byref(to_c(board)), ctypes.c_uint32(first or 0),
                     buf, min(limit, MAX_PV))
    return [buf[i] for i in range(n)]


def set_mobility(on):
    """Mobility in the hand eval. Mirrors eval_hand.USE_MOBILITY, which
    selftest keeps in step so the two evals stay comparable."""
    load().tt_set_mobility(1 if on else 0)


def mobility_enabled():
    return bool(load().tt_get_mobility())


def net_loaded():
    return bool(load().tt_net_loaded())


class CBoard:
    """A TtBoard the C core mutates in place, so make/unmake run the same code
    path the search runs. Only selftest needs this -- the engine never drives
    the C board move by move from Python."""

    def __init__(self, board):
        self.lib = load()
        self.b = to_c(board)
        # One undo record per ply, exactly as the C search keeps on its stack.
        # A single shared buffer would be overwritten by every make, and
        # unwinding would then replay the last move's record repeatedly.
        self._undo = []

    def make(self, move):
        self._undo.append(
            ctypes.create_string_buffer(self.lib.tt_undo_size()))
        self.lib.tt_make(ctypes.byref(self.b), ctypes.c_uint32(move),
                         ctypes.cast(self._undo[-1], ctypes.c_void_p))

    def unmake(self, move):
        undo = self._undo.pop()
        self.lib.tt_unmake(ctypes.byref(self.b), ctypes.c_uint32(move),
                           ctypes.cast(undo, ctypes.c_void_p))

    def acc_matches(self):
        r = self.lib.tt_nnue_acc_matches(ctypes.byref(self.b))
        return None if r < 0 else bool(r)

    def legal(self):
        buf = (ctypes.c_uint32 * MAX_MOVES)()
        n = self.lib.tt_gen_legal(ctypes.byref(self.b), buf)
        return [buf[i] for i in range(n)]

    def eval(self):
        return self.lib.tt_eval(ctypes.byref(self.b))


def nnue_acc_matches(board):
    """Does the incrementally maintained accumulator equal a rebuild from the
    board? None when nothing is being maintained (no net, or no eval yet).

    The differential gate for the incremental update: perft and node pins
    cannot see a wrong accumulator, because it changes evaluations rather than
    the shape of the tree."""
    r = load().tt_nnue_acc_matches(ctypes.byref(to_c(board)))
    return None if r < 0 else bool(r)


def set_killers(on):
    """Killer-move ordering. CONFIRMED +50.42 +/- 6.41, default on (docs/AB.md)."""
    load().tt_set_killers(1 if on else 0)


def killers_enabled():
    return bool(load().tt_get_killers())


def set_rep_detect(on):
    """Repetition detection (§10.2). Default on: without it the search cannot
    score a draw it is walking into. The toggle exists to measure that."""
    load().tt_set_rep_detect(1 if on else 0)


def rep_detect_enabled():
    return bool(load().tt_get_rep_detect())


def set_history(on):
    """History-heuristic ordering for the quiet tail, Teams only. On by default
    together with set_history_malus (docs/AB.md)."""
    load().tt_set_history(1 if on else 0)


def history_enabled():
    return bool(load().tt_get_history())


def set_history_malus(on):
    """With set_history(True): a cutoff also counts against the quiet moves
    tried before it. Does nothing alone. On by default together with history:
    +176.50 +/- 7.22 at movetime 200 (docs/AB.md)."""
    load().tt_set_history_malus(1 if on else 0)


def history_malus_enabled():
    return bool(load().tt_get_history_malus())


def set_pvs(on):
    """Principal variation search. Off by default: it costs nodes rather than
    saving them at the depths this engine reaches (docs/AB.md)."""
    load().tt_set_pvs(1 if on else 0)


def pvs_enabled():
    return bool(load().tt_get_pvs())


def set_lmr(on):
    """Late move reductions. CONFIRMED +35.07 +/- 6.51, default on (docs/AB.md).

    Not exact: it can miss a line the full search would find, which is why it
    needed games rather than a node count.
    """
    load().tt_set_lmr(1 if on else 0)


def lmr_enabled():
    return bool(load().tt_get_lmr())


def set_lmr_params(min_depth, min_move):
    load().tt_set_lmr_params(int(min_depth), int(min_move))


def set_lazy_eval(on):
    """Skip the king-danger term when material already settles the bound.

    CONFIRMED +42.88 +/- 6.50 on fixed time, default on (docs/AB.md). Not
    exact -- a bail returns the material term rather than the true eval -- but
    it measured node-identical over 80 positions, which selftest watches.
    """
    load().tt_set_lazy_eval(1 if on else 0)


def lazy_eval_enabled():
    return bool(load().tt_get_lazy_eval())


def set_lmp(on):
    """Late move pruning. CONFIRMED +36.09 +/- 6.69, default on (docs/AB.md).

    A hard prune: it drops moves outright, so it can miss a mate the full
    search finds. It must not invent one, so a node prunes only once it has a
    legal move that does not lose to a mate.
    """
    load().tt_set_lmp(1 if on else 0)


def lmp_enabled():
    return bool(load().tt_get_lmp())


def set_lmp_params(max_depth, base):
    load().tt_set_lmp_params(int(max_depth), int(base))


def set_qs_evasions(on):
    """Search every legal move in quiescence when in check, instead of
    standing pat. CONFIRMED +106.78 +/- 6.88, default on (docs/AB.md)."""
    load().tt_set_qs_evasions(1 if on else 0)


def qs_evasions_enabled():
    return bool(load().tt_get_qs_evasions())


def set_null_move(on):
    """Null-move pruning in the Teams search. Default ON: +27.33 +/- 10.09 at
    movetime 200 on top of RFP (docs/AB.md).

    Not exact: it fails high on a pass, so it is wrong exactly where passing
    would beat every real move. Teams only; the paranoid FFA search ignores it.
    """
    load().tt_set_null_move(1 if on else 0)


def null_move_enabled():
    return bool(load().tt_get_null_move())


def set_null_params(min_depth, r):
    load().tt_set_null_params(int(min_depth), int(r))


def set_rfp(on):
    """Reverse futility pruning (static null move) in the Teams search.
    Default ON: +155.54 +/- 11.10 at movetime 200 (docs/AB.md). Not exact."""
    load().tt_set_rfp(1 if on else 0)


def rfp_enabled():
    return bool(load().tt_get_rfp())


def set_rfp_params(max_depth, margin):
    load().tt_set_rfp_params(int(max_depth), int(margin))


def set_ffa_killers(on):
    """Killer moves in the paranoid FFA search. Default OFF. Ordering only:
    the value is unchanged, the node count is not."""
    load().tt_set_ffa_killers(1 if on else 0)


def ffa_killers_enabled():
    return bool(load().tt_get_ffa_killers())


def set_ffa_lmr(on):
    """Late move reductions in the paranoid FFA search, sharing the Teams
    table and LMRMinDepth/LMRMinMove. Default ON: +14.28 +/- 7.83 at movetime
    100 on top of FFALMP (docs/AB.md). Not exact."""
    load().tt_set_ffa_lmr(1 if on else 0)


def ffa_lmr_enabled():
    return bool(load().tt_get_ffa_lmr())


def set_ffa_lmp(on):
    """Late move pruning in the paranoid FFA search, sharing LMPMaxDepth and
    LMPBase with Teams. Default ON: +104.33 +/- 7.58 at movetime 100 (docs/AB.md).
    Not exact; never eliminates a seat that has a legal move."""
    load().tt_set_ffa_lmp(1 if on else 0)


def ffa_lmp_enabled():
    return bool(load().tt_get_ffa_lmp())


def set_ffa_points_goal(on):
    """Score a finished FFA game by its points (RULES.md §7) instead of by who
    is still standing. Default ON: +16.54 +/- 7.05 at movetime 100 together
    with FFARepPoints (docs/AB.md)."""
    load().tt_set_ffa_points_goal(1 if on else 0)


def ffa_points_goal_enabled():
    return bool(load().tt_get_ffa_points_goal())


def set_ffa_rep_points(on):
    """Score an FFA repetition by the points standing instead of the static
    evaluation. Without a net it does nothing. Default ON, measured together
    with FFAPointsGoal (docs/AB.md)."""
    load().tt_set_ffa_rep_points(1 if on else 0)


def ffa_rep_points_enabled():
    return bool(load().tt_get_ffa_rep_points())


def set_ffa_mate_at_once(on):
    """Let the FFA search take a mated seat out as soon as it is mated, which
    is the rule (RULES.md §7), instead of on that seat's own turn. Default ON.
    Off is for measuring: the game follows the rule either way. PENDING, no A/B
    yet."""
    load().tt_set_ffa_mate_at_once(1 if on else 0)


def ffa_mate_at_once_enabled():
    return bool(load().tt_get_ffa_mate_at_once())


def set_ffa_quiesce(on):
    """Follow captures below depth 0 in the FFA search. An opponent takes from
    the root or passes. Default off, REJECTED at fixed time (docs/AB.md). The table
    keeps scores from before the change: clear it."""
    load().tt_set_ffa_quiesce(1 if on else 0)


def ffa_quiesce_enabled():
    return bool(load().tt_get_ffa_quiesce())


def set_ffa_tempo(on):
    """Correct an FFA leaf for whose turn it is, which the net cannot see. Does
    nothing without a net, and the values are fitted to net-ffa3. Default on:
    +22.57 +/- 4.99 at movetime 100 (docs/AB.md). The table keeps scores from before the change: clear it."""
    load().tt_set_ffa_tempo(1 if on else 0)


def ffa_tempo_enabled():
    return bool(load().tt_get_ffa_tempo())


def ffa_capture_table():
    """The C core's copy of RULES.md §8.1, so selftest can pin it against
    board.CAPTURE_POINTS rather than trust two hardcoded tables to agree."""
    lib = load()
    return [int(lib.tt_ffa_capture_points(t)) for t in range(B.NTYPE)]


def set_ffa_tt(on):
    """The transposition table inside the paranoid FFA search. Default on."""
    load().tt_set_ffa_tt(1 if on else 0)


def ffa_tt_enabled():
    return bool(load().tt_get_ffa_tt())


def ffa_draw_points(seats):
    """The C core's copy of game.DRAW_POINTS, 0 where nothing is paid."""
    return int(load().tt_ffa_draw_points(seats))


def ffa_elim_points():
    """The C core's copy of RULES.md §8.2, pinned against board.ELIM_POINTS."""
    return int(load().tt_ffa_elim_points())


def evaluate(b):
    """The C core's evaluation, for the bit-exactness assertion."""
    lib = load()
    cb = to_c(b)
    return int(lib.tt_eval(ctypes.byref(cb)))


def set_see_order(on):
    """Order captures by SEE rather than MVV-LVA. Default off."""
    load().tt_set_see_order(1 if on else 0)


def see_order_enabled():
    return bool(load().tt_get_see_order())


def set_see_prune(on):
    """Skip losing captures in quiescence. Default ON: CONFIRMED at +16.32
    +/- 4.58 fixed nodes and +23.09 +/- 4.56 fixed time (docs/AB.md)."""
    load().tt_set_see_prune(1 if on else 0)


def see_prune_enabled():
    return bool(load().tt_get_see_prune())


def see(b, move):
    """What a capture is worth after the exchange settles. Teams only;
    returns 0 in FFA, where recapture order does not alternate."""
    cb = to_c(b)
    return int(load().tt_see(ctypes.byref(cb), move))


def ffa_next_mated(b):
    """The seat the FFA search would take out for a mate, or -1. The rule is
    game.next_out."""
    cb = to_c(b)
    return int(load().tt_ffa_next_mated(ctypes.byref(cb)))


def ffa_elimination_faults(b):
    """Wrong keys, offers or boards from taking each live seat out and back."""
    cb = to_c(b)
    return int(load().tt_ffa_elimination_faults(ctypes.byref(cb)))


def ffa_check_disagreements(b, depth=1):
    """Moves after which the FFA search's carried set of checked seats differs
    from a scan of every king, over the legal tree to `depth`. 0 is correct."""
    cb = to_c(b)
    return int(load().tt_ffa_check_disagreements(ctypes.byref(cb), depth))


def legality_disagreements(b):
    """Moves the legality fast path calls certainly legal that the full
    attack scan rejects. Zero is the only acceptable answer."""
    cb = to_c(b)
    return int(load().tt_legality_disagreements(ctypes.byref(cb)))


def search_makes():
    """Makes performed by the last tt_search. Reset per search."""
    return int(load().tt_search_makes())


def ffa_leaf(b, root):
    """What an FFA search with this root scores `b` at depth 0, one ply below
    the root. For selftest."""
    lib = load()
    lib.tt_set_rep_history((ctypes.c_uint64 * 1)(), 0)
    return int(lib.tt_ffa_leaf(ctypes.byref(to_c(b)), root))


def search_evals():
    """Evaluations performed by the last tt_search. Reset per search.

    In TEAMS, far below one per node: interior nodes recurse instead of
    evaluating, so it is essentially the quiescence leaves. In FFA it is close
    to one per node -- the paranoid leaf evaluates directly, and FFAQuiesce is
    off by default -- and it used to report 0 there, because the counter sat in
    tt_eval_bounded, which that path never calls.
    """
    return int(load().tt_search_evals())


def search_gens():
    """Move generations by the last tt_search. Below one per node: a quiescence
    node standing pat above beta returns before generating, and so does an
    alpha-beta node taking a transposition cutoff."""
    return int(load().tt_search_gens())


def bench_nnue_stage(b, persp, stage, iters):
    """Seconds for `iters` runs of nnue_eval_for truncated at `stage`.

    Cumulative prefixes: a stage's own cost is the difference between two
    stages, which prices it with the cache state the real function gives it.
    Returns -1.0 with no net loaded.
    """
    lib = load()
    cb = to_c(b)
    return lib.tt_bench_nnue_stage(ctypes.byref(cb), int(persp),
                                   int(stage), int(iters))


def bench_component(b, what, iters):
    """Seconds for `iters` calls of one component, timed inside C.

    `what` is "eval", "gen", "legal" or "makeunmake". The board is converted
    once; a per-call conversion would cost more than any of them.
    """
    lib = load()
    cb = to_c(b)
    ref = ctypes.byref(cb)
    if what == "eval":
        return lib.tt_bench_eval(ref, iters)
    if what in ("gen", "legal"):
        return lib.tt_bench_gen(ref, iters, 1 if what == "legal" else 0)
    if what == "makeunmake":
        return lib.tt_bench_makeunmake(ref, iters)
    raise ValueError("unknown component %r" % what)


def set_repetitions(keys):
    """Hand the search the keys of positions already played (§10.2).

    The list is the game up to but not including the position about to be
    searched -- the root supplies its own key. It persists until replaced, so
    it has to be set per search, not per process.
    """
    lib = load()
    keys = [k & 0xFFFFFFFFFFFFFFFF for k in keys]
    buf = (ctypes.c_uint64 * max(len(keys), 1))(*keys)
    lib.tt_set_rep_history(buf, len(keys))


def search(b, depth, node_limit=0, repetitions=()):
    """One fixed-depth search. Returns a TtResult.

    Iterative deepening and time management stay in Python at the root; this
    is the per-node loop only.
    """
    return Root(b, repetitions).search(depth, node_limit)


class Root:
    """One position's C-side inputs, converted once and searched many times.

    Iterative deepening calls the C search once per depth on the same board
    with the same game history. Through `search` above, every one of those
    calls rebuilt the TtBoard and a fresh ctypes array of the history keys:
    ~17 us a depth (4.5 us `to_c`, ~12 us for a 150-key array), five to seven
    depths a move, all of it inside the movetime budget. Here both are built
    once per move.

    Exact by construction. tt_search makes and unmakes on the board it is
    handed and returns it byte-identical -- checked over 714 searches in both
    modes, node-capped aborts included, before this went in -- so a reused
    TtBoard is the same input as a fresh one. The history is still pushed
    before EVERY search, from the cached array (the call itself is under a
    microsecond): it is global state in C, and anything that searches another
    position between two depths -- an `info` callback, say -- would otherwise
    leave its own history behind for the next depth to read.

    The Python board must not change while a Root is in use; the copy is
    taken at construction.
    """

    def __init__(self, b, repetitions=()):
        self.lib = load()
        self.cb = to_c(b)
        self._ref = ctypes.byref(self.cb)
        # game.position_key holds the FFA points above bit 63.
        keys = [k & 0xFFFFFFFFFFFFFFFF for k in repetitions]
        self.n_reps = len(keys)
        self.reps = (ctypes.c_uint64 * max(self.n_reps, 1))(*keys)

    def has_legal(self):
        """Any legal move here? The C generator on the board already
        converted: ~10 us against ~130 us for movegen.has_legal with the
        caches cold from the previous move's search. Same answer -- selftest
        holds the C legal set equal to the Python one."""
        buf = (ctypes.c_uint32 * MAX_MOVES)()
        return self.lib.tt_gen_legal(self._ref, buf) > 0

    def search(self, depth, node_limit=0, hint=0):
        """`hint` is the root move to search first; 0 keeps the old
        ordering. Set on every call, so no search inherits another's."""
        self.lib.tt_set_rep_history(self.reps, self.n_reps)
        self.lib.tt_set_root_hint(hint)
        out = TtResult()
        self.lib.tt_search(self._ref, depth, node_limit, ctypes.byref(out))
        return out

    def search_only(self, move, depth, node_limit=0):
        """FFA: this seat's score of one legal move of its own. For MultiPV."""
        self.lib.tt_set_rep_history(self.reps, self.n_reps)
        self.lib.tt_set_root_hint(0)
        out = TtResult()
        self.lib.tt_search_only(self._ref, depth, node_limit, move,
                                ctypes.byref(out))
        return out


class _Copy:
    """A second copy of the C library in this process, for one more thread.

    The search keeps its state in statics, and two threads must not share them.
    The loader gives a file of its own statics of its own, so each thread gets
    a copy of the library file and only the hash table is common.
    """

    def __init__(self, number):
        # Another name as well as another file: a loader that has seen the name
        # may return the library it has.
        folder = tempfile.mkdtemp(prefix="tetrarch-")
        path = os.path.join(folder, "thread%d-%s" % (number, _LIBNAME))
        try:
            shutil.copy(load()._name, path)
            self.lib = ctypes.CDLL(path)
        finally:
            # Loaded, the file is not needed. Windows does not delete a loaded
            # library, so there the folder stays in the temp directory.
            shutil.rmtree(folder, ignore_errors=True)
        _declare(self.lib)
        if self.lib.tt_ready():
            raise CoreUnavailable("could not load a second copy of the library")
        self.lib.tt_init(ctypes.byref(build_params()))
        self.epoch = None

    def sync(self):
        """Take over table, net and every switch of the first library."""
        main = load()
        if self.epoch != _epoch:
            if _net is None:
                self.lib.tt_unload_net()
            else:
                _push_net(self.lib, _net)
            self.lib.tt_share(main.tt_where(), main.tt_size())
            self.epoch = _epoch
        for name in _switches():
            getattr(self.lib, "tt_set_" + name)(getattr(main, "tt_get_" + name)())
        pairs = (ctypes.c_int * 8)()
        main.tt_param_pairs(pairs, 0)
        self.lib.tt_param_pairs(pairs, 1)


_switch_names = None


def _switches():
    """Every switch with a setter and a getter, read off _declare, so that a new
    one reaches the other threads without a list to keep."""
    global _switch_names
    if _switch_names is None:
        names = symbols()
        _switch_names = [n[7:] for n in names if n.startswith("tt_set_")
                         and "tt_get_" + n[7:] in names]
    return _switch_names


#: The library copies made so far, and how many threads play. A copy stays once
#: it is there: the library cannot be unloaded safely, and it can be used again.
_copies = []
_threads = 1


def set_threads(count):
    """Search with `count` threads (Lazy SMP). Default 1: two lost at fixed time
    (docs/AB.md)."""
    global _threads
    while len(_copies) < count - 1:
        _copies.append(_Copy(len(_copies) + 1))
    _threads = count


def threads():
    return _threads


class Helpers:
    """The extra threads during one search, as a context manager.

    Each searches the same position on its own and fills the shared table; the
    first thread finds their work there. Nothing else comes back from them, so
    the move, the score and the limits are the first thread's alone. With one
    thread this does nothing.

    `deadline` is a time.perf_counter() value or None. With more than one thread
    it is kept here, by a thread that ends the first one's search. The estimate
    from nodes a second that one thread uses (search.py) is far too low when the
    table answers the first depths, and moves ended after 5 ms of 100.
    """

    def __init__(self, root, max_depth, deadline=None):
        self.root, self.max_depth = root, max_depth
        self.deadline = deadline if _threads > 1 else None
        self.stopped = threading.Event()
        self.done = [0] * (_threads - 1)
        self.running = []

    def __enter__(self):
        if _threads > 1:
            try:
                self._start()
            except BaseException:       # no __exit__ after a failed __enter__
                self.__exit__()
                raise
        return self

    def _start(self):
        if self.deadline is not None:
            self._go(None, self._keep_time)
        for i, copy in enumerate(_copies[:_threads - 1]):
            copy.sync()
            # Copied here and not in the thread: the first thread makes and
            # unmakes its moves on root.cb as soon as this returns.
            self._go(copy.lib, self._run, i, copy.lib,
                     TtBoard.from_buffer_copy(self.root.cb))

    def _go(self, lib, target, *args):
        t = threading.Thread(target=target, args=args, daemon=True)
        t.start()
        self.running.append((t, lib))

    def _keep_time(self):
        self.stopped.wait(max(0.0, self.deadline - time.perf_counter()))
        # Again and again, because the next depth sets its own limit.
        while not self.stopped.is_set():
            self.root.lib.tt_stop()
            self.stopped.wait(0.0005)

    def _run(self, i, lib, board):
        lib.tt_set_rep_history(self.root.reps, self.root.n_reps)
        hint, out = 0, TtResult()
        # Every other thread starts one deeper, so they are not all at the same
        # depth of the same tree.
        for depth in range(1 + (i + 1) % 2, self.max_depth + 1):
            if self.stopped.is_set():
                return
            lib.tt_set_root_hint(hint)
            lib.tt_search(ctypes.byref(board), depth, 0, ctypes.byref(out))
            self.done[i] += out.nodes
            if out.aborted:
                return
            hint = out.best

    def nodes(self):
        """Nodes of the depths the extra threads have finished."""
        return sum(self.done)

    def __exit__(self, *_exc):
        self.stopped.set()
        for t, lib in self.running:
            # tt_stop reaches a search that has begun. One that is just about to
            # begin sets its own limit first, so ask until the thread is gone.
            while t.is_alive():
                if lib is not None:
                    lib.tt_stop()
                t.join(0.0005)
        return False


def available():
    try:
        load()
        return True
    except (CoreUnavailable, OSError):
        return False


_OFF_BOARD = int.from_bytes(bytes(0 if v else NPIECE for v in B.VALID), 'little')


def to_c(b):
    """Convert a Python Board into the C representation."""
    cb = TtBoard()
    cb.key = b.key
    cb.halfmove = b.halfmove
    cb.turn = b.turn
    cb.mode = b.mode
    cb.pawn_base_rank = b.pawn_base_rank
    # One memmove, not 256 ctypes item assignments. `to_c` is 89% of every
    # Python->C crossing and this loop was 90% of `to_c`: measured 93.1 us
    # per call against 9.0 us (10.4x), best of 7 interleaved runs of 20,000
    # calls, M-series Mac. `b.sq` is a bytearray, which memmove will not take
    # as a source, so it is copied to bytes first -- still far cheaper.
    # Off-board squares carry a sentinel for C's ray walks; they are 0 in b.sq.
    ctypes.memmove(cb.sq, (int.from_bytes(b.sq, 'little') | _OFF_BOARD)
                   .to_bytes(NSQ, 'little'), NSQ)
    for c in range(4):
        cb.alive[c] = 1 if b.alive[c] else 0
        cb.ck[c] = 1 if b.ck[c] else 0
        cb.cq[c] = 1 if b.cq[c] else 0
        cb.kings[c] = b.kings[c]
        cb.points[c] = b.points[c]
        if b.ep[c] is None:
            cb.ep_target[c] = -1
            cb.ep_victim[c] = -1
        else:
            cb.ep_target[c] = b.ep[c][0]
            cb.ep_victim[c] = b.ep[c][1]
    return cb


def gen_legal(b):
    lib = load()
    cb = to_c(b)
    buf = (ctypes.c_uint32 * MAX_MOVES)()
    n = lib.tt_gen_legal(ctypes.byref(cb), buf)
    return [buf[i] for i in range(n)]


def gen_pseudo(b):
    lib = load()
    cb = to_c(b)
    buf = (ctypes.c_uint32 * MAX_MOVES)()
    n = lib.tt_gen_pseudo(ctypes.byref(cb), buf)
    return [buf[i] for i in range(n)]


def perft(b, depth):
    lib = load()
    cb = to_c(b)
    return int(lib.tt_perft(ctypes.byref(cb), depth))


def recompute_key(b):
    lib = load()
    cb = to_c(b)
    return int(lib.tt_recompute_key(ctypes.byref(cb)))


def is_attacked(b, sq, me):
    lib = load()
    cb = to_c(b)
    return bool(lib.tt_is_attacked(ctypes.byref(cb), sq, me))


def in_check(b, color):
    king = b.kings[color]
    if king < 0:
        return False
    return is_attacked(b, king, color)


def key_check(b, depth):
    """Mismatches between the incremental Zobrist key and a full recompute,
    plus unmake failures, over the whole legal tree to `depth`. 0 is correct."""
    lib = load()
    cb = to_c(b)
    return int(lib.tt_key_check(ctypes.byref(cb), depth))


def divide(b, depth):
    lib = load()
    cb = to_c(b)
    moves = (ctypes.c_uint32 * MAX_MOVES)()
    nodes = (ctypes.c_uint64 * MAX_MOVES)()
    n = lib.tt_divide(ctypes.byref(cb), depth, moves, nodes)
    return {B.move_str(moves[i]): int(nodes[i]) for i in range(n)}
