"""Build a Starfield Underwater Lair or Tropical Ocean Island Player Home from any PyFieldCapture
outpost or POI JSON (`<Plugin>.esm` + `<Plugin> - Main.ba2`).

Features (all powered by `pyfield.games.starfield.underwater`):
- Natural sculpted 10x10 (1 km x 1 km) volcanic reef seamount or tropical ocean island (`--island`),
  with `SFBK.FNAM` locked to `0.0 m` so the seabed stitches seamlessly into the ocean floor.
- Generic `PKIN` sealed-volume auto-discovery across the load order, emitting non-solid
  `EmptyTrigger (0x0000573F)` `XPRM` + `ENV_SealedEnvironment` volumes for SeaField dry interiors
  (zero invisible Havok walls, zero load screens, real ocean/bubbles outside glass domes).
- Automatic dry surface landing pad on stilts (or vanilla 80 m landing pad fallback for POIs).
- Optional `--vanilla-only` mode for zero-dependency (`Starfield.esm`-only) showcase distribution
  (automatically substitutes modded showers with vanilla `BathModShower01`).
- Player Home Decorator + automatic Room-by-Room Furnishings Toggle Terminal (`XESP` + `TMLM`).
- Interactive vanilla bathrooms (clickable water-spray/steam showers & faucets + usable toilets).
- Laterally extensible "Classified Ads" Mission Board (`LocTypePlayerHouse` filter, zero shared master
  across custom home mods) + GalBank closing dialogue with Landry Hollifeld + physical Data Slate Deed.

Examples:
    # Zero-dependency vanilla underwater showcase home with GalBank purchase & room terminal:
    python examples/build_underwater_lair.py --capture Outpost_Jemison.json \\
        --editor-id PorrimaAbyssalHome --name "Porrima Abyssal Retreat" \\
        --vanilla-only --galbank-price 125000

    # Instant-unlocked tropical ocean island estate:
    python examples/build_underwater_lair.py --capture Outpost_Jemison.json \\
        --editor-id PorrimaAtollVilla --name "Porrima Atoll Villa" \\
        --island --vanilla-only --galbank-price 0
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from pyfield import Plugin
from pyfield.assets.index import AssetIndex
from pyfield.assets.pack import find_archive2, pack
from pyfield.core.loadorder import LoadOrder
from pyfield.games.starfield.assets import RULES
from pyfield.games.starfield.underwater import (
    DEFAULT_LAT,
    DEFAULT_LON,
    DEFAULT_PLANET,
    DEFAULT_WATERLINE_10X10,
    SF,
    UnderwaterConfig,
    build_underwater_home,
)
from pyfield.games.tes4family import StringTables
from pyfield.scene.runtime import RuntimeCapture

DATA = os.environ.get('PYFIELD_STARFIELD_DATA', r'C:\Program Files (x86)\Steam\steamapps\common\Starfield\Data')


def main():
    ap = argparse.ArgumentParser(description='Build a Starfield Underwater Lair or Ocean Island Player Home.')
    ap.add_argument('--data', default=DATA, help='Path to Starfield Data folder')
    ap.add_argument('--capture', required=True, help='Path to PyFieldCapture outpost/POI JSON')
    ap.add_argument('--planet', default=DEFAULT_PLANET, help='Target ocean planet PNDT EditorID')
    ap.add_argument('--editor-id', default='PorrimaUnderwaterHome', help='Base EditorID prefix')
    ap.add_argument('--name', default='Porrima Underwater Home', help='In-game location & property name')
    ap.add_argument('--plugin', default=None, help='Output plugin filename (default: <editor-id>.esm, or .esp with --esp)')
    ap.add_argument('--esp', action='store_true',
                    help='Emit an editable .esp plugin (flags=0x0) ready to set as Active File in Creation Kit')
    ap.add_argument('--lat', type=float, default=None, help='Latitude in radians (defaults to planet ocean preset)')
    ap.add_argument('--lon', type=float, default=None, help='Longitude in radians (defaults to planet ocean preset)')
    ap.add_argument('--seamount-z', type=float, default=None, help='Seamount summit height (defaults to planet preset)')
    ap.add_argument('--deck-z', type=float, default=None, help='Submerged hab deck elevation (defaults to planet preset)')
    ap.add_argument('--pad-z', type=float, default=None, help='Raised dry landing pad elevation (defaults to planet preset)')
    ap.add_argument('--waterline-z', type=float, default=None, help='Calibrated 10x10 waterline Z (defaults to planet preset)')
    ap.add_argument('--island', action='store_true', help='Elevate into a tropical ocean island instead of underwater')
    ap.add_argument('--vanilla-only', action='store_true',
                    help='Drop non-Starfield.esm refs (except --keep-masters / --bundle-plugins / vanilla substitutes)')
    ap.add_argument('--keep-masters', nargs='*', default=[],
                    help='Mod ESMs to keep as master dependencies (e.g. Star_Radio.esm ScreenSFSE.esm)')
    ap.add_argument('--bundle-plugins', nargs='*', default=None,
                    help='Mod ESMs to standalone-bundle into the output ESM+BA2 (or "non_official")')
    ap.add_argument('--no-replace-kitchen', action='store_true',
                    help='Do not substitute BetaMax/FunctionalDecor kitchen & bath items with vanilla equivalents')
    ap.add_argument('--no-home', action='store_true', help='Do not add Player Home Decorator workshop')
    ap.add_argument('--no-rooms-terminal', action='store_true', help='Do not add room-by-room furnishing toggle terminal')
    ap.add_argument('--no-bathroom', action='store_true', help='Do not auto-wire interactive showers/sinks/toilets')
    ap.add_argument('--no-coffee', action='store_true', help='Do not auto-wire interactive Brew Coffee machines')
    ap.add_argument('--no-navmesh', action='store_true',
                    help='Skip automatic per-cell exterior NAVM generation (e.g. if generating navgrid in CK)')
    ap.add_argument('--galbank-price', type=int, default=125000,
                    help='Classified Ads / GalBank closing price in Credits (0 = unlocked immediately, no quest)')
    ap.add_argument('--no-city-boards', action='store_true',
                    help='Do not place Classified Ads Mission Boards in New Atlantis, Akila City, and Neon')
    ap.add_argument('--out', default=str(Path(__file__).resolve().parents[1] / 'build' / 'underwater_home'))
    a = ap.parse_args()

    plugin_name = a.plugin or f'{a.editor_id}.{"esp" if a.esp else "esm"}'
    plugin_flags = 0x0 if plugin_name.lower().endswith('.esp') else 0x1
    out = Path(a.out)
    locks = out / 'locks'
    locks.mkdir(parents=True, exist_ok=True)
    for f in [out / plugin_name, *locks.glob('*.json')]:
        f.unlink(missing_ok=True)

    capture = RuntimeCapture.load(a.capture)
    plugins_txt = Path(os.environ.get('LOCALAPPDATA', '')) / 'Starfield' / 'Plugins.txt'
    order = None
    try:
        if plugins_txt.exists():
            order = [
                l.strip().lstrip('*')
                for l in plugins_txt.read_text(encoding='utf-8', errors='replace').splitlines()
                if l.strip() and not l.startswith('#')
            ]
    except OSError:
        order = None

    names = capture.plugin_files(order)
    present = [f for f in names if (Path(a.data) / f).exists() and f.lower() != plugin_name.lower()]
    if SF not in present:
        present.insert(0, SF)
    missing = [f for f in names if not (Path(a.data) / f).exists()]

    bundle_arg = None
    if a.bundle_plugins:
        bundle_arg = 'non_official' if a.bundle_plugins == ['non_official'] else tuple(a.bundle_plugins)

    cfg = UnderwaterConfig(
        planet=a.planet,
        editor_id=a.editor_id,
        name=a.name,
        lat=a.lat,
        lon=a.lon,
        seamount_z=a.seamount_z,
        deck_z=a.deck_z,
        pad_z=a.pad_z,
        waterline_z=a.waterline_z,
        island=a.island,
        vanilla_only=a.vanilla_only,
        replace_kitchen_and_bath=not a.no_replace_kitchen,
        keep_masters=tuple(a.keep_masters),
        bundle_plugins=bundle_arg,
        home=not a.no_home,
        rooms_terminal=not a.no_rooms_terminal,
        bathroom=not a.no_bathroom,
        coffee=not a.no_coffee,
        navmesh=not a.no_navmesh,
        galbank_price=a.galbank_price,
        place_city_boards=not a.no_city_boards,
    )

    print(f'[1/4] Opening load order ({len(present)} plugins)...', flush=True)
    with LoadOrder.open(a.data, present) as lo:
        assets = AssetIndex(a.data, RULES, [], include_loose=False)
        kind_desc = 'tropical ocean island home' if cfg.island else 'underwater ocean home'
        plugin = Plugin.create(
            plugin_name, 'starfield', [SF], flags=plugin_flags, author='PyField',
            description=f'{cfg.name}: {kind_desc} built with PyField',
        )
        plugin.set_master_kinds({SF: 'full'})

        with plugin.transaction() as tx:
            tx.strings = StringTables(AssetIndex(a.data, RULES, [SF], include_loose=False))
            print('[2/4] Building terrain, sealed volumes, rooms, bathrooms & quest...', flush=True)
            built = build_underwater_home(tx, lo, capture, cfg, assets, locks)
            print('[3/4] Committing and validating ESM...', flush=True)
            val = tx.commit(out / plugin_name, load_order=LoadOrder(lo.plugins + [plugin]))

        report = built.report
        report['capture'] = str(a.capture)
        report['missing_plugins'] = missing
        report['plugin'] = str(out / plugin_name)
        report['masters'] = list(plugin.masters)
        report['validation'] = {
            'summary': val.summary(),
            'errors': [str(e) for e in val.errors[:20]],
            'warnings': [str(w) for w in val.warnings[:20]],
        }

        to_pack = built.assets_to_pack()
        print(f'[4/4] Packing BA2 ({len(to_pack)} entries)...', flush=True)
        try:
            archive2 = find_archive2(a.data)
            packed = pack(to_pack, plugin_name, out, archive2)
            report['archive'] = {'archives': packed.archives, 'entries': sorted(to_pack.keys())}
        except Exception as exc:
            report['archive'] = {'error': str(exc), 'entries': sorted(to_pack.keys())}

    report_path = out / f'{Path(plugin_name).stem}.report.json'
    report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(f'Plugin:     {out / plugin_name}')
    print(f'Masters:    {report["masters"]}')
    print(f'Validation: {val.summary()}')
    print(f'Mode:       {report["mode"]} (vanilla_only={cfg.vanilla_only})')
    print(f'Sealed:     {report["sealed_hab_volumes"]}')
    nm = report.get('navmesh', {})
    print(f'NavMesh:    {nm.get("navms_created", 0)} NAVMs, {nm.get("triangles", 0)} tris, {nm.get("internal_edges", 0)} internal edges, {nm.get("external_links", 0)} cell links')
    print(f'RoomsTerm:  {report["rooms_terminal"].get("rooms", 0)} rooms, {report["rooms_terminal"].get("linked_items", 0)} items')
    print(f'Bathrooms:  {report["bathrooms"]}')
    print(f'Coffee:     {report["coffee_machines"]}')
    if report.get('bundled'):
        print(f'Bundled:    {report["bundled"]}')
    print(f'Classified: enabled={report["classified_ads_quest"].get("enabled")} price={cfg.galbank_price}')
    archives = list(report['archive'].get('archives', {}).keys())
    print(f'Archive:    {archives[0] if archives else report["archive"].get("error", "not packed")} ({len(to_pack)} entries)')
    print(f'Report:     {report_path}')


if __name__ == '__main__':
    main()
