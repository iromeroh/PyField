"""Starfield condition records (`CTDA`): FormID locator, decoder and encoder.

Starfield `CTDA` subrecords are 32 bytes (79,262 / 79,262 in Starfield.esm):

    offset  size  field
    0       1     type: bits 0..4 flags (0x01 OR, 0x02 use_aliases, 0x04 use_global,
                  0x08 use_packdata, 0x10 swap_subject_target); bits 5..7 operator
                  (0 ==, 1 !=, 2 >, 3 >=, 4 <, 5 <=)
    1       3     padding
    4       4     comparison value (f32, or GLOB FormID when type & 0x04)
    8       2     function index (u16)
    10      2     padding
    12      4     param1 (u32 / FormID depending on function)
    16      4     param2 (u32 / FormID depending on function)
    20      4     run_on (u32: 0 Subject, 1 Target, 2 Reference, 3 CombatTarget,
                  4 LinkedReference, 5 QuestAlias, 6 PackageData, 7 EventData, ...)
    24      4     reference (REFR/ACHR FormID when run_on == 2; else index/unused)
    28      4     param3 (i32, usually -1)

Function FormID parameter tables (`FORMID_PARAM1`, `FORMID_PARAM2`) are verified
empirically against all 79,262 `CTDA` subrecords in Starfield.esm.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import struct

CTDA_STRUCT = struct.Struct('<B3x4sH2xIIIIi')
assert CTDA_STRUCT.size == 32

# Type flags (low 5 bits of byte 0)
FLAG_OR = 0x01
FLAG_USE_ALIASES = 0x02
FLAG_USE_GLOBAL = 0x04
FLAG_USE_PACKDATA = 0x08
FLAG_SWAP_SUBJECT_TARGET = 0x10

# Comparison operators (high 3 bits of byte 0)
OP_EQ = 0x00
OP_NE = 0x20
OP_GT = 0x40
OP_GE = 0x60
OP_LT = 0x80
OP_LE = 0xA0

OPS = {'==': OP_EQ, '!=': OP_NE, '>': OP_GT, '>=': OP_GE, '<': OP_LT, '<=': OP_LE}
OP_NAMES = {v: k for k, v in OPS.items()}

# Run-on targets
RUN_ON_SUBJECT = 0
RUN_ON_TARGET = 1
RUN_ON_REFERENCE = 2
RUN_ON_COMBAT_TARGET = 3
RUN_ON_LINKED_REF = 4
RUN_ON_QUEST_ALIAS = 5
RUN_ON_PACKAGE_DATA = 6
RUN_ON_EVENT_DATA = 7

# Common Starfield condition function indices
FN_GET_VALUE = 14
FN_GET_ITEM_COUNT = 47
FN_GET_QUEST_RUNNING = 56
FN_GET_STAGE = 58
FN_GET_STAGE_DONE = 59
FN_GET_IN_CELL = 67
FN_GET_IS_RACE = 69
FN_GET_IS_SEX = 70
FN_GET_IN_FACTION = 71
FN_GET_IS_ID = 72
FN_GET_GLOBAL_VALUE = 74
FN_GET_RANDOM_PERCENT = 77
FN_GET_EQUIPPED = 182
FN_HAS_SPELL = 223
FN_IS_SCENE_PLAYING = 248
FN_GET_IN_CURRENT_LOC = 359
FN_LOCATION_HAS_KEYWORD = 362
FN_IS_IN_LIST = 372
FN_GET_IS_VOICE_TYPE = 426
FN_HAS_PERK = 448
FN_HAS_PERK_RANK = 507
FN_GET_QUEST_COMPLETED = 543
FN_IS_SCENE_ACTION_COMPLETE = 550
FN_HAS_KEYWORD = 560
FN_HAS_LOC_REF_TYPE = 561
FN_GET_VM_QUEST_VARIABLE = 629
FN_WORN_HAS_KEYWORD = 682
FN_IS_TRUE_FOR_CONDITION_FORM = 837
FN_IS_RESEARCH_COMPLETE = 874

# Fallback sets verified against Starfield.esm; augmented from xedit_sf1_inventory.json at import.
_FALLBACK_FORMID_PARAM1 = frozenset({
    14, 47, 56, 58, 59, 67, 69, 71, 72, 74, 84, 131, 142, 152, 161, 182, 214, 223, 248, 250, 264,
    359, 362, 372, 398, 426, 444, 448, 449, 459, 465, 507, 543, 550, 560, 561, 562, 563, 595, 625,
    629, 682, 693, 699, 707, 719, 722, 730, 736, 766, 837, 839, 854, 858, 859, 860, 861, 874, 899,
    907, 916, 919, 923, 935, 936,
})
_FALLBACK_FORMID_PARAM2 = frozenset({576, 601, 603, 604, 605, 610, 650})


def _load_ctda_params() -> tuple[frozenset[int], frozenset[int], frozenset[int], frozenset[int]]:
    inv_path = Path(__file__).with_name('data') / 'xedit_sf1_inventory.json'
    data: dict = {}
    if inv_path.exists():
        data = json.loads(inv_path.read_text(encoding='utf-8')).get('ctda_formid_params') or {}
    return (
        _FALLBACK_FORMID_PARAM1 | frozenset(data.get('param1', ())),
        _FALLBACK_FORMID_PARAM2 | frozenset(data.get('param2', ())),
        frozenset(data.get('alias_overridable_param1', ())),
        frozenset(data.get('alias_overridable_param2', ())),
    )


FORMID_PARAM1, FORMID_PARAM2, _ALIAS_PARAM1, _ALIAS_PARAM2 = _load_ctda_params()
_FN_GET_IS_CURRENT_PACKAGE = 161


def ctda_formid_offsets(data: bytes, record_signature: str = '') -> set[int]:
    """Known FormID byte offsets inside a 32-byte Starfield CTDA subrecord."""
    if len(data) < 32:
        return set()
    offsets = set()
    ctype = data[0]
    if ctype & FLAG_USE_GLOBAL:
        offsets.add(4)
    fn_id = struct.unpack_from('<H', data, 8)[0]
    run_on = struct.unpack_from('<I', data, 20)[0]
    use_alias = bool(ctype & FLAG_USE_ALIASES)
    use_packdata = bool(ctype & FLAG_USE_PACKDATA)
    if fn_id in FORMID_PARAM1:
        overridden = (
            fn_id in _ALIAS_PARAM1
            and (
                (use_alias and not (fn_id == _FN_GET_IS_CURRENT_PACKAGE and run_on == RUN_ON_QUEST_ALIAS))
                or (not use_alias and use_packdata)
            )
        )
        if not overridden:
            offsets.add(12)
    if fn_id in FORMID_PARAM2:
        overridden = fn_id in _ALIAS_PARAM2 and (use_alias or use_packdata)
        if not overridden:
            offsets.add(16)
    if run_on == RUN_ON_REFERENCE:
        offsets.add(24)
    return offsets


def _ctda_unknown_offsets(data: bytes, record_signature: str = '') -> set[int]:
    """Remaining aligned parameter slots of a 32-byte CTDA that might carry an uncatalogued FormID."""
    if len(data) < 32:
        return set(range(0, max(0, len(data) - 3)))
    fn_id = struct.unpack_from('<H', data, 8)[0]
    out = set()
    if fn_id not in FORMID_PARAM1:
        out.add(12)
    if fn_id not in FORMID_PARAM2:
        out.add(16)
    return out


ctda_formid_offsets.unknown_offsets = _ctda_unknown_offsets


@dataclass
class Condition:
    function: int
    param1: int = 0
    param2: int = 0
    value: float = 1.0
    op: str = '=='
    flags: int = 0
    global_id: int | None = None
    run_on: int = RUN_ON_SUBJECT
    reference: int = 0
    param3: int = -1

    def encode(self) -> bytes:
        op_bits = OPS[self.op] if isinstance(self.op, str) else self.op
        flags = self.flags & 0x1F
        if self.global_id is not None:
            flags |= FLAG_USE_GLOBAL
            comp = struct.pack('<I', self.global_id)
        else:
            comp = struct.pack('<f', float(self.value))
        return CTDA_STRUCT.pack(op_bits | flags, comp, self.function, self.param1, self.param2,
                                self.run_on, self.reference, self.param3)

    @classmethod
    def decode(cls, data: bytes) -> 'Condition':
        if len(data) < 32:
            raise ValueError(f'CTDA payload too short ({len(data)} < 32)')
        ctype, comp, fn_id, p1, p2, run_on, ref, p3 = CTDA_STRUCT.unpack_from(data, 0)
        op_bits = ctype & 0xE0
        flags = ctype & 0x1F
        op = OP_NAMES.get(op_bits, op_bits)
        if flags & FLAG_USE_GLOBAL:
            glob = struct.unpack('<I', comp)[0]
            val = 0.0
        else:
            glob = None
            val = struct.unpack('<f', comp)[0]
        return cls(fn_id, p1, p2, val, op, flags, glob, run_on, ref, p3)
