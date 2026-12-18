"""Priority 3 Starfield typed schemas, door/light helpers, VMAD fragments, record builders, and orbital helpers."""
import struct

import pytest

from pyfield import FormKey, Plugin, PyFieldError, Subrecord
from pyfield.core.loadorder import LoadOrder
from pyfield.games import vmad
from pyfield.games.starfield import records
from pyfield.games.starfield.builders import (
    InfoSpec, MenuItem, back_menu_item, build_gameplay_option, build_gameplay_option_group,
    build_holding_cell_terminal, build_message, build_quest, build_terminal_menu, build_topic,
    location_alias_fields, quest_objective_fields, ref_alias_fields,
)
from pyfield.games.starfield.conditions import Condition, FN_GET_GLOBAL_VALUE
from pyfield.games.starfield.doors import audit_door_links, link_door, link_door_pair
from pyfield.games.starfield.lights import (LIGHT_FLAG_DYNAMIC, LIGHT_FLAG_USE_TEMPERATURE,
                                            configure_light, inspect_light)
from pyfield.games.starfield.orbital import (build_orbital_planet_data, build_orbital_space_cell,
                                             next_free_body_id, scan_orbital_bodies)
from pyfield.testing import fixtures as fx

sub, z, record, group = fx.sub, fx.z, fx.record, fx.group
M = 'Master.esm'


def _dat2(radius=5.0, rgb=(255, 255, 255), flags=1, temp_raw=5200, power=10000, fov=90.0, fade=4.0):
    data = struct.pack(
        '<ifBBBBI6fIfIIB7x3f',
        -1, radius, rgb[0], rgb[1], rgb[2], 0, flags, 1.0, fov, 0.1,
        0.0, 0.0, 0.0, 0, 0.0, temp_raw, power, 0, -4.0, 14.0, fade,
    )
    assert len(data) == 76
    return data


@pytest.fixture
def master_dir(tmp_path):
    kw = record('KYWD', 0x800, sub('EDID', z('BaseKW')) + sub('CNAM', bytes(4)) +
                sub('TNAM', bytes(4)) + sub('FNAM', bytes(4)))
    door_base = record('DOOR', 0x801, sub('EDID', z('BaseDoor')))
    ligh_ok = record('LIGH', 0x802, sub('EDID', z('OmniLight')) + sub('OBND', bytes(24)) +
                     sub('ODTY', bytes(4)) + sub('DAT2', _dat2(5.0, (255, 255, 255), LIGHT_FLAG_DYNAMIC, 0x41200000)))
    ligh_pbr = record('LIGH', 0x803, sub('EDID', z('WarmLight')) + sub('OBND', bytes(24)) +
                      sub('ODTY', bytes(4)) +
                      sub('DAT2', _dat2(8.0, (255, 220, 180), LIGHT_FLAG_DYNAMIC | LIGHT_FLAG_USE_TEMPERATURE, 3200)))
    term_base = record('TERM', 0x804, sub('EDID', z('HiddenTerm')) + sub('OBND', bytes(24)) +
                       sub('ODTY', bytes(4)))
    cell_tpl = record('CELL', 0x805, sub('EDID', z('HoldTemplate')) + sub('DATA', struct.pack('<I', 1)) +
                      sub('LTMP', bytes(4)), flags=0x4)
    loc_base = record('LCTN', 0x806, sub('EDID', z('BaseLoc')))
    pndt_tpl = record('PNDT', 0x807,
                      sub('EDID', z('OrbitTpl')) + sub('FULL', z('Old')) + sub('ANAM', z('OldOrb')) +
                      sub('DNAM', struct.pack('<I', 4) + b'Old\0\x01') +
                      sub('GNAM', struct.pack('<III', 84147, 6, 23)) +
                      sub('ENAM', bytes(48)))
    pndt_other = record('PNDT', 0x808, sub('EDID', z('OrbitOther')) +
                        sub('GNAM', struct.pack('<III', 84147, 6, 27)))
    body = (group(b'KYWD', 0, kw) + group(b'DOOR', 0, door_base) + group(b'LIGH', 0, ligh_ok + ligh_pbr) +
            group(b'TERM', 0, term_base) +
            group(b'CELL', 0, group(5, 2, group(0, 3, cell_tpl))) +
            group(b'LCTN', 0, loc_base) + group(b'PNDT', 0, pndt_tpl + pndt_other))
    tes4 = sub('HEDR', struct.pack('<fII', 0.96, 18, 0x809))
    (tmp_path / M).write_bytes(record('TES4', 0, tes4, 0x1) + body)
    return tmp_path


def test_new_typed_record_classes_registered():
    for sig in ('LIGH', 'MESG', 'AVIF', 'TMLM', 'TERM', 'GPOF', 'GPOG', 'REFR', 'COBJ'):
        assert hasattr(records, sig)
    assert records.ActorValue is records.AVIF
    assert records.Light is records.LIGH


def test_doors_link_pair_and_audit(master_dir):
    with LoadOrder.open(master_dir, [M], 'starfield') as lo:
        p = Plugin.create('Doors.esm', 'starfield', [M], flags=0x1)
        p.set_master_kinds({M: 'full'})
        with p.transaction() as tx:
            cell = tx.new_record('CELL', 'Door_Cell', local_id=0x900)
            cell.cell_flags = 1
            a = tx.new_child_record(cell, 'REFR', 'Door_A', flags=0x400, kind=6, subkind=8, local_id=0x901)
            b = tx.new_child_record(cell, 'REFR', 'Door_B', flags=0x400, kind=6, subkind=8, local_id=0x902)
            c = tx.new_child_record(cell, 'REFR', 'Door_C', flags=0x400, kind=6, subkind=8, local_id=0x903)
            posrot = a.schema.member('placement').codec.make(
                position={'x': 0.0, 'y': 0.0, 'z': 0.0}, rotation={'x': 0.0, 'y': 0.0, 'z': 0.0})
            for d in (a, b, c):
                d.base = FormKey(M, 0x801)
                d.placement = posrot
            link_door_pair(p, a, (1.0, 2.0, 0.0), b, (10.0, 20.0, 3.5), rot_b=(0.0, 0.0, 1.5))
            assert a.teleport.destination == b.form_key and b.teleport.destination == a.form_key
            assert len(a.node.get('XTEL').data) == 36
            assert audit_door_links(p) == []
            # Self-link is refused
            with pytest.raises(PyFieldError, match='itself'):
                link_door(p, a, a, (0, 0, 0))
            # One-way link and off-floor landing are caught by audit
            link_door(p, c, a, (100.0, 100.0, -50.0))
            issues = audit_door_links(p, floor_check=lambda _cell, xyz: xyz[2] >= 0.0)
            codes = {i.code for i in issues}
            assert 'door.one_way' in codes and 'door.landing_off_floor' in codes
            report = tx.commit(master_dir / 'Doors.esm', load_order=LoadOrder(lo.plugins + [p]))
        assert report.ok


def test_lights_inspect_and_configure(master_dir):
    with LoadOrder.open(master_dir, [M], 'starfield') as lo:
        omni = lo.resolve(FormKey(M, 0x802))
        warm = lo.resolve(FormKey(M, 0x803))
        s_omni = inspect_light(omni)
        assert s_omni.radius == 5.0 and s_omni.power == 10000 and not s_omni.temperature_active
        assert any('inactive' in d for d in s_omni.diagnostics)
        s_warm = inspect_light(warm)
        assert s_warm.temperature_active and s_warm.diagnostics == []

        p = Plugin.create('Lights.esm', 'starfield', [M], flags=0x1)
        p.set_master_kinds({M: 'full'})
        with p.transaction() as tx:
            l = tx.clone_record(omni, 'Custom_Light', local_id=0x910)
            configure_light(l, radius=7.5, color=(244, 248, 255), power=15000)
            cell = tx.new_record('CELL', 'L_Cell', local_id=0x911)
            cell.cell_flags = 1
            ref = tx.new_child_record(cell, 'REFR', kind=6, subkind=8, flags=0x400, local_id=0x912)
            ref.base = l.form_key
            ref.placement = ref.schema.member('placement').codec.make(
                position={'x': 0.0, 'y': 0.0, 'z': 2.5}, rotation={'x': 0.0, 'y': 0.0, 'z': 0.0})
            ref.light_data = ref.schema.member('light_data').codec.make(
                fov_offset=15.0, fade_offset=0.5, end_distance_cap=0.0, shadow_depth_bias=0.0,
                unknown1=0.0, unknown2=0.0, tail=bytes(8))
            eff = inspect_light(ref, LoadOrder(lo.plugins + [p]))
            assert eff.radius == 7.5 and eff.color == (244, 248, 255) and eff.power == 15000
            assert eff.has_ref_override and eff.fov == 105.0 and eff.fade == 4.5
            report = tx.commit(master_dir / 'Lights.esm', load_order=LoadOrder(lo.plugins + [p]))
        assert report.ok


def test_vmad_fragment_builders_roundtrip():
    pv = vmad.perk_fragment_vmad('MyPerkScript', [(0, 'Fragment_Entry_00'), (1, 'Fragment_Entry_01')])
    pv2 = vmad.Vmad.decode(pv.encode(), 'PERK')
    assert pv2.fragments.header == (3,) and len(pv2.fragments.fragments) == 2
    assert pv2.fragments.fragments[1].header == (1, 0, 1) and pv2.fragments.fragments[1].name == 'Fragment_Entry_01'

    iv = vmad.info_fragment_vmad('MyInfoFrag', end='Fragment_End')
    iv2 = vmad.Vmad.decode(iv.encode(), 'INFO')
    assert iv2.fragments.header == (3, 2) and iv2.fragments.fragments[0].name == 'Fragment_End'

    tv = vmad.terminal_fragment_vmad('MyTermFrag', [(0, 'Fragment_TerminalMenu_00')])
    tv2 = vmad.Vmad.decode(tv.encode(), 'TMLM')
    assert tv2.fragments.header == (3,) and tv2.fragments.fragments[0].header == (0, 0, 1)

    qv = vmad.quest_fragment_vmad('MyQuestFrag', stages=[(10, 0, 'Fragment_Stage_0010_Item_00')])
    qv2 = vmad.Vmad.decode(qv.encode(), 'QUST')
    assert qv2.fragments.header == (3, 1) and qv2.fragments.fragments[0].header == (10, 0, 0, 1)


def test_builders_quest_topic_terminal_gpof_and_holding_cell(master_dir):
    with LoadOrder.open(master_dir, [M], 'starfield') as lo:
        p = Plugin.create('Built.esm', 'starfield', [M], flags=0x1)
        p.set_master_kinds({M: 'full'})
        with p.transaction() as tx:
            g = tx.new_record('GLOB', 'B_Flag', local_id=0x800, value=1.0)
            q = build_quest(
                tx, 'B_Quest', 'Built Quest', local_id=0x801,
                vmad=vmad.script_vmad('B_QuestScript'),
                objectives=[quest_objective_fields(10, 'Talk to target', targets=[0])],
                aliases=[
                    ref_alias_fields(p, 0, 'Target', flags=0x02),
                    location_alias_fields(p, 1, 'TargetLoc', from_ref_alias=0, keyword=FormKey(M, 0x800)),
                ],
            )
            dial, infos = build_topic(tx, 'B_Topic', q, [
                InfoSpec('B_Info0', 'Hello there.', local_id=0x803,
                         conditions=[Condition(FN_GET_GLOBAL_VALUE, param1=g.form_id, value=1.0)],
                         vmad=vmad.info_fragment_vmad('B_InfoFrag', end='Fragment_End'),
                         response_seconds=2.5),
            ], local_id=0x802)
            assert p.top_group('INFO') is None and infos[0].node.parent.kind == 7
            assert struct.unpack('<I', dial.node.get('TIFL').data)[0] == infos[0].form_id

            done = build_terminal_menu(tx, 'B_DoneMenu', 'DONE', 'Done.', [back_menu_item()],
                                       local_id=0x804, style='kiosk')
            main_m = build_terminal_menu(tx, 'B_MainMenu', 'MAIN', 'Pick one.', [
                MenuItem('Option 1', 1, submenu=done),
            ], local_id=0x805, vmad=vmad.script_vmad('B_TermScript'), style='kiosk')
            assert main_m.item_count == 1 and done.button_style == 2

            msg = build_message(tx, 'B_Msg', 'Notice', 'Body text', ['OK', 'Cancel'], local_id=0x806)
            assert msg.buttons == ['OK', 'Cancel']

            opt = build_gameplay_option(tx, 'B_Opt', 'My Option', 'Desc', [('Off', ''), ('On', '')], local_id=0x807)
            grp = build_gameplay_option_group(tx, 'B_Grp', 'My Mod', [opt], is_root=True, local_id=0x808)
            assert opt.option_type == 1 and grp.is_root == 1

            term = tx.clone_record(lo.resolve(FormKey(M, 0x804)), 'B_Term', local_id=0x809)
            term.menu = main_m.form_key
            cell, tref = build_holding_cell_terminal(
                tx, lo, 'B_HoldingCell', term, ref_editor_id='B_HeldRef',
                template_cell=FormKey(M, 0x805), cell_local_id=0x80A, ref_local_id=0x80B)
            assert tref.base == term.form_key and tref.node.parent.kind == 8 and (tref.node.flags & 0x400)
            assert not (cell.node.flags & 0x4)

            report = tx.commit(master_dir / 'Built.esm', load_order=LoadOrder(lo.plugins + [p]))
        assert report.ok, report.summary()


def test_orbital_body_scan_space_cell_and_pndt(master_dir):
    with LoadOrder.open(master_dir, [M], 'starfield') as lo:
        bodies = scan_orbital_bodies(lo, 84147)
        assert sorted(b['body_id'] for b in bodies) == [23, 27]
        assert next_free_body_id(lo, 84147) == 28

        p = Plugin.create('Station.esm', 'starfield', [M], flags=0x1)
        p.set_master_kinds({M: 'full'})
        with p.transaction() as tx:
            loc = tx.clone_record(lo.resolve(FormKey(M, 0x806)), 'WS_Loc', local_id=0x820)
            scell = build_orbital_space_cell(tx, lo, 'WS_SpaceCell', FormKey(M, 0x805), loc, local_id=0x821)
            assert scell.node.flags & 0x4
            assert scell.location == loc.form_key
            pndt = build_orbital_planet_data(
                tx, lo, FormKey(M, 0x807), 'WS_PNDT', 'White Star', 'WS_Orbital',
                'WS_SpaceCell', star_id=84147, parent_body_id=23, orbital_radius=9500.0, local_id=0x822)
            gnam = struct.unpack('<III', next(f.data for f in pndt.node.fields if f.signature == 'GNAM'))
            assert gnam == (84147, 23, 28)
            dnam = pndt.node.get('DNAM').data
            assert dnam == struct.pack('<I', 13) + b'WS_SpaceCell\0\x01'
            enam = pndt.node.get('ENAM').data
            assert [struct.unpack_from('<d', enam, o)[0] for o in (0, 8, 40)] == [9500.0, 9500.0, 9500.0]
            report = tx.commit(master_dir / 'Station.esm', load_order=LoadOrder(lo.plugins + [p]))
        assert report.ok, report.summary()


def test_ctda_xedit_params_and_alias_override():
    from pyfield.games.starfield import conditions
    # Loaded from xedit_sf1_inventory.json (225 param1 / 22 param2 in dev-4.1.6)
    assert len(conditions.FORMID_PARAM1) >= 200
    assert len(conditions.FORMID_PARAM2) >= 20
    # GetDistance (1, ptReference) has param1 FormID unless FLAG_USE_ALIASES or FLAG_USE_PACKDATA is set
    c_ref = conditions.Condition(function=1, param1=0x00012345).encode()
    assert conditions.ctda_formid_offsets(c_ref) == {12}
    c_alias = conditions.Condition(function=1, param1=3, flags=conditions.FLAG_USE_ALIASES).encode()
    assert conditions.ctda_formid_offsets(c_alias) == set()
    c_pack = conditions.Condition(function=1, param1=2, flags=conditions.FLAG_USE_PACKDATA).encode()
    assert conditions.ctda_formid_offsets(c_pack) == set()
    # GetIsCurrentPackage (161) keeps param1 as Package FormID when Run On == Quest Alias + FLAG_USE_ALIASES
    c_pkg = conditions.Condition(
        function=161, param1=0x00054321, flags=conditions.FLAG_USE_ALIASES,
        run_on=conditions.RUN_ON_QUEST_ALIAS,
    ).encode()
    assert conditions.ctda_formid_offsets(c_pkg) == {12}
    # SpellHasKeyword (596) has param2 FormID (Keyword)
    c_kw = conditions.Condition(function=596, param2=0x00001234).encode()
    assert conditions.ctda_formid_offsets(c_kw) == {16}
