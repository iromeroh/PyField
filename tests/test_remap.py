"""Overrides across different master layouts (override.remap): FormIDs re-encoded through FormKeys."""
import struct

import pytest

from pyfield import FormKey, Plugin, UnsupportedOperation
from pyfield.core.loadorder import LoadOrder
from pyfield.remap import plan_remap
from pyfield.testing import fixtures as fx

from test_records_and_editing import master_bytes

sub, z, record, group = fx.sub, fx.z, fx.record, fx.group


def source_bytes(extra=b''):
    """Src.esp (master: Master.esm): own keyword 0x900 and a static keyed with both keywords."""
    kywd = record('KYWD', 0x01000900, sub('EDID', z('Src_Keyword_ord')) + sub('CNAM', bytes(4)) +
                  sub('TNAM', bytes(4)) + sub('FNAM', bytes(4)))
    stat = record('STAT', 0x01000901, sub('EDID', z('Src_Static')) + sub('OBND', bytes(24)) + sub('ODTY', bytes(4)) +
                  sub('KSIZ', struct.pack('<I', 2)) + sub('KWDA', struct.pack('<II', 0x00000800, 0x01000900)) +
                  sub('MODL', z('Meshes\\src\\box.nif')) + sub('FLLD', bytes(4)) + sub('DNAM', bytes(8)) + extra)
    tes4 = sub('HEDR', struct.pack('<fII', 0.96, 4, 0x01000902)) + sub('MAST', z('Master.esm'))
    return record('TES4', 0, tes4) + group(b'KYWD', 0, kywd) + group(b'STAT', 0, stat)


@pytest.fixture
def setup(tmp_path):
    def make(extra=b''):
        (tmp_path / 'Master.esm').write_bytes(master_bytes())
        (tmp_path / 'Src.esp').write_bytes(source_bytes(extra))
        return LoadOrder.open(tmp_path, ['Src.esp'], 'starfield')
    return make


def reversed_target():
    """Masters in the opposite order: raw indexes of both change meaning."""
    target = Plugin.create('Patch.esp', 'starfield', ['Src.esp', 'Master.esm'])
    target.set_master_kinds({'Src.esp': 'full', 'Master.esm': 'full'})
    return target


def test_known_positions_are_reencoded(setup):
    with setup() as lo:
        target = reversed_target()
        with target.transaction() as tx:
            stat = tx.override(lo.resolve(FormKey('Src.esp', 0x901)), load_order=lo)
            assert stat.node.form_id == 0x00000901                         # Src.esp is master #0 here
            assert struct.unpack('<II', stat.node.get('KWDA').data) == (0x01000800, 0x00000900)
            assert stat.node.get('MODL').data == b'Meshes\\src\\box.nif\0'
            assert any('remapped 2 FormID' in line for line in tx.log)


def test_master_added_when_missing(setup):
    with setup() as lo:
        target = Plugin.create('Patch.esp', 'starfield', ['Src.esp'])
        target.set_master_kinds({'Src.esp': 'full'})
        with target.transaction() as tx:
            stat = tx.override(lo.resolve(FormKey('Src.esp', 0x901)), load_order=lo)
            assert target.masters == ['Src.esp', 'Master.esm']
            assert [target.form_key(v) for v in struct.unpack('<II', stat.node.get('KWDA').data)] == \
                [FormKey('Master.esm', 0x800), FormKey('Src.esp', 0x900)]


def test_unknown_position_blocks_until_accepted(setup):
    extra = sub('XTST', struct.pack('<II', 0x01000900, 0x3F800000))      # a FormID and a float, unknown layout
    with setup(extra) as lo:
        with reversed_target().transaction() as tx:
            with pytest.raises(UnsupportedOperation) as err:
                tx.override(lo.resolve(FormKey('Src.esp', 0x901)), load_order=lo)
            assert err.value.capability == 'override.remap' and 'XTST+0' in str(err.value)
        target = reversed_target()
        with target.transaction() as tx:
            stat = tx.override(lo.resolve(FormKey('Src.esp', 0x901)), load_order=lo, accept_unverified={'XTST'})
            assert struct.unpack('<II', stat.node.get('XTST').data) == (0x00000900, 0x3F800000)


def test_text_is_not_mistaken_for_formids(setup):
    with setup() as lo:
        src = lo.plugin('Src.esp')
        plan = plan_remap(src, src.find(0x01000900), reversed_target())       # no load order: no existence check
        assert plan.blocking == [] and plan.values == []                       # "…_ord\0" in EDID is text


def test_container_records_still_need_compatible_layouts(setup):
    with setup() as lo:
        target = Plugin.create('Patch.esp', 'starfield', ['Src.esp', 'Master.esm'])
        target.set_master_kinds({'Src.esp': 'full', 'Master.esm': 'full'})
        with target.transaction() as tx:
            with pytest.raises(UnsupportedOperation, match='container'):
                tx.override(lo.plugin('Master.esm').typed(lo.plugin('Master.esm').find(0x803)), load_order=lo)


def test_starfield_remap_covers_tifl_alpc_pnam_and_ctda(tmp_path):
    from pyfield.games.starfield.conditions import (Condition, FN_GET_GLOBAL_VALUE, FN_HAS_KEYWORD,
                                                    RUN_ON_REFERENCE, ctda_formid_offsets)
    ctda_glob = Condition(FN_GET_GLOBAL_VALUE, param1=0x01000900, value=1.0).encode()
    ctda_ref = Condition(FN_HAS_KEYWORD, param1=0x00000800, global_id=0x01000900,
                         run_on=RUN_ON_REFERENCE, reference=0x01000901).encode()
    assert ctda_formid_offsets(ctda_glob) == {12}
    assert ctda_formid_offsets(ctda_ref) == {4, 12, 24}
    assert Condition.decode(ctda_ref) == Condition(FN_HAS_KEYWORD, param1=0x00000800, value=0.0,
                                                   flags=0x04, global_id=0x01000900,
                                                   run_on=RUN_ON_REFERENCE, reference=0x01000901)

    dial = record('DIAL', 0x01000910, sub('EDID', z('Src_Dial')) + sub('TIFL', struct.pack('<II', 0x01000900, 0x00000800)))
    qust = record('QUST', 0x01000911, sub('EDID', z('Src_Qust')) + sub('ALPC', struct.pack('<I', 0x01000900)))
    scen = record('SCEN', 0x01000912, sub('EDID', z('Src_Scen')) + sub('PNAM', struct.pack('<I', 0x01000911)) +
                  sub('PNAM', b'') + sub('CTDA', ctda_glob) + sub('CTDA', ctda_ref))
    tes4 = sub('HEDR', struct.pack('<fII', 0.96, 7, 0x01000913)) + sub('MAST', z('Master.esm'))
    src_bytes = (record('TES4', 0, tes4) + group(b'DIAL', 0, dial) + group(b'QUST', 0, qust) +
                 group(b'SCEN', 0, scen))
    (tmp_path / 'Master.esm').write_bytes(master_bytes())
    (tmp_path / 'Src.esp').write_bytes(src_bytes)
    with LoadOrder.open(tmp_path, ['Src.esp'], 'starfield') as lo:
        src = lo.plugin('Src.esp')
        target = reversed_target()
        for fid in (0x01000910, 0x01000911, 0x01000912):
            plan = plan_remap(src, src.find(fid), target)
            assert plan.blocking == [], (hex(fid), plan.blocking)
            remapped = plan.apply()
            if fid == 0x01000910:
                tifl = next(f.data for f in remapped if f.signature == 'TIFL')
                assert struct.unpack('<II', tifl) == (0x00000900, 0x01000800)
            elif fid == 0x01000911:
                alpc = next(f.data for f in remapped if f.signature == 'ALPC')
                assert struct.unpack('<I', alpc)[0] == 0x00000900
            else:
                pnams = [f.data for f in remapped if f.signature == 'PNAM']
                assert struct.unpack('<I', pnams[0])[0] == 0x00000911 and pnams[1] == b''
                ctdas = [Condition.decode(f.data) for f in remapped if f.signature == 'CTDA']
                assert ctdas[0].param1 == 0x00000900
                assert (ctdas[1].global_id, ctdas[1].param1, ctdas[1].reference) == (0x00000900, 0x01000800, 0x00000901)
