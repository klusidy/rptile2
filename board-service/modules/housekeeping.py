"""Housekeeping convenience API - a first example of a module that only
had generic raw register access before this file existed. GET /info
parses the raw DNA/git-hash/version registers into one human-readable
object instead of making the GUI reassemble multi-register values itself.
"Level 3" on top of generated/housekeeping.py's typed `regs`."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

import persistence
from generated.housekeeping import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/housekeeping", tags=["housekeeping"])


@router.get("/info")
@gui_action("Refresh Info", doc="Read board identity: device DNA, git build hash, module version.")
def get_housekeeping_info():
    """DNA is reassembled from dna_lo (bits [31:0]) + dna_hi's own dna_hi
    field (bits [56:32]) into one 57-bit hex value, gated on dna_hi's
    dna_done flag (the DNA shift-out sequence takes ~466 cycles after
    reset - reads before it completes would otherwise silently return a
    partial value). Git hash reassembled from git_hash_0..4 in index
    order - GITH is declared [0:159] (ascending) in the RTL, so
    git_hash_0 is genuinely the first 8 hex characters and git_hash_4 the
    last 8, human-natural reading order already, no reversal needed."""
    dna_done = regs.dna_done
    dna = format((regs.dna_hi << 32) | (regs.dna_lo & 0xFFFFFFFF), "015x") if dna_done else None
    git_hash = "".join(format(getattr(regs, f"git_hash_{i}"), "08x") for i in range(5))

    return {
        "dna": dna,
        "dna_done": dna_done,
        "efuse": regs.efuse,
        "git_hash": git_hash,
        "version": {"major": regs.major, "minor": regs.minor, "patch": regs.patch},
    }


# A free-text label for THIS board (which bench, experiment or colleague it belongs to), so several Red Pitayas used
# from one PC can be told apart - the GUI also puts it into the browser tab title. Kept with the other persisted
# blobs (survives restarts and reboots) and tied to the board, not to a build: loading another build keeps it.
PERSIST_KEY_NOTE = "board.note"
NOTE_MAX_CHARS = 120


class BoardNote(BaseModel):
    note: str | None = Field(default=None, max_length=NOTE_MAX_CHARS)


@router.post("/note")
@gui_property({"note": "Free text kept on the board, e.g. which bench or experiment this Red Pitaya belongs to "
                       "(shown in the browser tab title, so several boards can be told apart)."})
def set_board_note(body: BoardNote):
    if body.note is not None:
        persistence.set_blob(PERSIST_KEY_NOTE, body.note.strip() or None)   # an empty note clears it
    return {"note": persistence.get_blob(PERSIST_KEY_NOTE, "")}


@router.get("/note")
def get_board_note():
    return {"note": persistence.get_blob(PERSIST_KEY_NOTE, "")}
