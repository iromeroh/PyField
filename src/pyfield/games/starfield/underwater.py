"""Generic Starfield underwater-lair & ocean-island player-home pipeline (zero-dependency `Starfield.esm` ready).

Converts any PyFieldCapture outpost or POI JSON into a distributable fixed ocean location:
1. Natural sculpted volcanic reef seamount (`10x10`, 1 km x 1 km) or tropical ocean island (`island=True`),
   with `SFBK.FNAM` locked to `0.0 m` so Starfield preserves the ocean seabed datum seamlessly.
2. Generic `PKIN` sealed-volume auto-indexer across all loaded plugins (`PKIN.CNAM -> StorageCell`),
   emitting non-solid `EmptyTrigger (0x0000573F)` `XPRM` + `BFCB('BGSKeywordForm_Component')`
   (`ENV_SealedEnvironment` / `OutpostInteriorCollisionPrimitive`) volumes for SeaField dry interiors
   with zero invisible Havok walls (auto-expanding any `PKIN` that embeds solid `0x00000021` boxes).
3. Automatic landing-pad lift onto dry surface stilts (or vanilla 80 m landing pad fallback for POIs).
4. Player-home workshop + automatic room-by-room furniture grouping (`XESP`) + Home Furnishings
   Control Terminal (`TERM` + `TMLM` + `PFHomeFurnTerminal.pex`).
5. Interactive vanilla bathroom auto-wiring: animated water/steam toggleable showers & sinks
   (`PFWaterFixtureToggle.pex`) and usable sit-markers (`Ship_ToiletSit01_FURN`) on toilets.
6. Laterally extensible "Classified Ads" Mission Board (`LocTypePlayerHouse` filter, zero shared master
   across independent home mods) + GalBank closing dialogue with Landry Hollifeld + physical Data Slate
   Property Deed (`BOOK`) unlocking the map marker and player-home workshop upon purchase.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import statistics
import struct

from ...core.formids import FormKey
from ...core.loadorder import LoadOrder
from ...core.nodes import GroupNode, RecordNode
from ...core.subrecords import Subrecord
from ...scene import ExistingCell, Scene, SceneLock, SceneNode, Transform, compile_scene
from ...scene.compile import cell_children_group
from ..vmad import ARRAY, BOOL, INT, OBJECT, STRING, ObjectRef, Property, info_fragment_vmad, script_vmad
from .btd import BtdFile
from .builders import InfoSpec, MenuItem, back_menu_item, build_message, build_terminal_menu, build_topic
from .conditions import (
    FN_GET_IS_ID,
    FN_GET_ITEM_COUNT,
    FN_GET_STAGE,
    RUN_ON_REFERENCE,
    Condition,
)
from .navmesh import (
    FLT_MAX,
    NavObstacle,
    build_worldspace_navmeshes,
    make_quad_strip_triangles,
)
from .outpost import (
    EMPTY_TRIGGER,
    HOUSE_ACTIVATOR,
    KW_LINKED_PRIMITIVE,
    KW_WORKSHOP_ITEM,
    POWER_MARKER,
    BundleResult,
    HomeWorkshop,
    Rules,
    _prepare_bundled_refs,
    _resolve_bundle_plugins,
    plan_outpost,
)
from .overlay import (
    APOLLO_WORLD,
    SHIP_LANDING_LARGE_REF_TYPE,
    SHIP_LANDING_REF_TYPE,
    OverlayResult,
    OverlaySite,
    OverlayTemplate,
    add_location_special_ref,
    build_overlay,
    defining,
    origin_cell,
    pinned_worlds,
    place_map_marker,
    template_for_planet,
)
from .packin import expand_packin

SF = 'Starfield.esm'

# Terrain / ocean / sealed-volume vanilla Starfield.esm constants
PARADISO_BTD = 'terrain/settleparadisoworld.btd'
OCEAN_BIOME = FormKey(SF, 0x0007D724)              # OceanLife06 (Porrima II)
VOLII_OCEAN_BIOME = FormKey(SF, 0x00120C76)        # OceanLifeVoliiAlpha (Volii Alpha / Neon)
VOLII_SURFACE_LOC = FormKey(SF, 0x0001A97B)        # SVolii_PVoliiAlpha_Surface
XMARKER = FormKey(SF, 0x0000003B)                  # XMarker
ENABLE_MARKER = FormKey(SF, 0x00010D8D)            # EnableMarker (vanilla Starfield XESP parent base)
COLLISION_MARKER_RAW = 0x00000021                  # STAT CollisionMarker (solid Havok wall!)
EMPTY_TRIGGER_RAW = 0x0000573F                     # ACTI EmptyTrigger (zero physical collision)
KW_SEALED_ENV_RAW = 0x0023C7C7                     # ENV_SealedEnvironment
KW_OUTPOST_INT_COL_RAW = 0x001E4F40                # OutpostInteriorCollisionPrimitive
FORM_OUTPOST_HAB_ASPC_RAW = 0x00337EB5             # Ext_Int_Outpost_Hab
FORM_AIRLOCK_ASPC_RAW = 0x0013E3D5                 # Ext_Int_AirlockA
FORM_OUTPOST_HAB_AOPF_RAW = 0x0005BC28             # AudioOcclusionPrimitive_Occlude_000_Percent_OutpostHabs

# Landing pad & stair extension vanilla forms
VANILLA_PAD_TOP = FormKey(SF, 0x00021F90)          # OutpostPI_LandingPadTopFixed01
VANILLA_PAD_FOUND = FormKey(SF, 0x00024487)        # OutpostPI_LandingPadFoundation01
VANILLA_PAD_LM_80M = FormKey(SF, 0x002E3E49)       # ShipLandingMarkerVertical_80m_Large
VANILLA_SHIPBUILDER = FormKey(SF, 0x0002F8F5)      # OutpostShipbuilderActivator
VANILLA_SHIPBUILDER_VENDOR = FormKey(SF, 0x0002F8FD)   # OutpostShipbuilderVendor (NPC_)
VANILLA_SHIPBUILDER_MSG = FormKey(SF, 0x0002F8FE)      # OutpostShipbuilderMessage (MESG)
CAT_WALK_4WAY = FormKey(SF, 0x0003A1B8)            # CatIndWalkSm4WayA01 (2m x 2m open corner landing)
CAT_STAIR_LG = FormKey(SF, 0x0003A1D0)             # CatIndWalkSmStairA_Lg01 (4m run x 4m drop)
CAT_STAIR_LG_BOT = FormKey(SF, 0x0003A1D7)         # CatIndWalkSmStairA_LgBot01 (4m run x 4m drop, ground foot)
CAT_STAIR_MED_BOT = FormKey(SF, 0x0003A1CE)        # CatIndWalkSmStairA_MedBot01 (2m run x 2m drop, ground foot)

# Terminal, bathroom, kitchen, coffee & water FX vanilla forms
WALL_TERM_DONOR = FormKey(SF, 0x00002974)          # LC115DoorControlsTerminal (wall-mounted TerminalActivatorA01.nif)
KIOSK_TERM_DONOR = FormKey(SF, 0x001AE41B)         # DefaultBlankKioskTerminal (free-standing)
DESK_TERM_DONOR = FormKey(SF, 0x00255817)          # DefaultBlankComputer
TOILET_SIT_FURN = FormKey(SF, 0x000CC45B)          # Ship_ToiletSit01_FURN (invisible sit marker)
VANILLA_SHOWER_BASE = FormKey(SF, 0x001EE80E)      # BathModShower01
VANILLA_SHOWER_PANEL = FormKey(SF, 0x0018E4A0)     # ShowerTowerPanel01
VANILLA_WORKBENCH_FOOD = FormKey(SF, 0x002B6A65)   # WorkbenchFood (native Starfield Cooking Station FURN, WBDT=05!)
VANILLA_GALLEY_FURN = FormKey(SF, 0x000EFC6F)      # Invisible_GalleyWorkbench01
VANILLA_STOVE_01 = FormKey(SF, 0x00202D46)         # KitchenModACounterStove01
VANILLA_STOVE_02 = FormKey(SF, 0x00146CE7)         # KitchenModACounterStove02
VANILLA_KITCHEN_SINK = FormKey(SF, 0x00202D40)     # KitchenModACounterSinkStr01
VANILLA_COUNTER_01 = FormKey(SF, 0x00202D84)       # KitchenModACounterStr01
VANILLA_COUNTER_02 = FormKey(SF, 0x00202D61)       # KitchenModACounterStr02
VANILLA_WATERCOOLER = FormKey(SF, 0x00263444)      # Watercooler01
VANILLA_FRIDGE_STAT = FormKey(SF, 0x0002F477)      # Fridge01 (MODL = SetDressing\Fridge01.nif)
VANILLA_FRIDGE_DOOR_TOP = FormKey(SF, 0x0002F479)  # Fridge01DoorTop (interactive DOOR at (0,0,0)!)
VANILLA_FRIDGE_DOOR_BOT = FormKey(SF, 0x0002F47B)  # Fridge01DoorBot (interactive DOOR at (0,0,0)!)
VANILLA_CONT_DONOR = FormKey(SF, 0x0017964B)       # CaptainsLocker01 (clean empty CONT donor)
VANILLA_COFFEE_ALCH = FormKey(SF, 0x00249C50)      # Drink_NonAlc_ToGoCup_TerraBrew_TerraBrewClassic
VANILLA_DISTILLED_WATER_ALCH = FormKey(SF, 0x0029B053)  # Drink_NonAlc_DrinkPack_Crafted_DistilledWater
FX_WATER_SPRAY = FormKey(SF, 0x0039A1C2)           # FX_Waterfall_Sprays
FX_WATER_DRIP = FormKey(SF, 0x00097804)            # FXP_WaterDrip_01
FX_STEAM_VENT = FormKey(SF, 0x00097805)            # FXP_SteamVent_01

# Calibrated ocean planet presets (shallow sunlit waters: hab roofs ~2 m below ocean surface!)
OCEAN_PLANET_PRESETS: dict[str, dict] = {
    'porrimaiiplanetdata': {
        'lat': 0.1047, 'lon': 1.2566,
        'biome': OCEAN_BIOME, 'surface_loc': None,
        'waterline_z': 181.0, 'seamount_z': 170.5, 'deck_z': 174.5, 'pad_z': 184.5,
    },
    'voliialphaplanetdata': {
        'lat': 0.80, 'lon': -2.10,
        'biome': VOLII_OCEAN_BIOME, 'surface_loc': VOLII_SURFACE_LOC,
        'waterline_z': 185.5, 'seamount_z': 175.5, 'deck_z': 179.5, 'pad_z': 189.5,
    },
}

# Modded kitchen / bath editor-ID substring -> vanilla Starfield.esm equivalent FormKey (or 'FRIDGE_CONT' / 'GALLEY_FURN' / 'DROP')
MODDED_VANILLA_SUBSTITUTES: tuple[tuple[str, FormKey | str], ...] = (
    ('kitchenstove01', 'GALLEY_FURN'),
    ('kitchenstove03', VANILLA_STOVE_02),
    ('workbenchfoodstove', 'DROP'),   # covered directly by the clickable GALLEY_FURN stove!
    ('kitchen_sink01', VANILLA_KITCHEN_SINK),
    ('kitchenmodacounterstr01', VANILLA_COUNTER_01),
    ('kitchenmodacounterstr02', VANILLA_COUNTER_02),
    ('watercooler01', VANILLA_WATERCOOLER),
    ('shower01stall', VANILLA_SHOWER_BASE),
    ('pi_fridge_static', 'FRIDGE_CONT'),
    ('pi_freezerlgstatic', 'FRIDGE_CONT'),
    ('pi_freezersmstatic', 'FRIDGE_CONT'),
    # Sub-pieces of replaced multi-part fridges/freezers (already covered by the working Refrigerator CONT)
    ('fridgedoor', 'DROP'),
    ('fridge_door', 'DROP'),
    ('freezer_door', 'DROP'),
    ('storage_fridge', 'DROP'),
    ('storage_freezer', 'DROP'),
)

# Classified Ads Mission Board + GalBank Closing Quest + Player Home Location keywords
KW_LOC_PLAYER_HOUSE = FormKey(SF, 0x002EF272)      # LocTypePlayerHouse (editable Player Home + MB filter!)
KW_LOC_HOUSE = FormKey(SF, 0x00003955)             # LocTypeHouse
KW_LOC_SETTLEMENT = FormKey(SF, 0x00022611)        # LocTypeSettlement
QUEST_TYPE_MISSION = FormKey(SF, 0x001E2D30)       # QuestTypeMission
KW_MISSION_TYPE_BOUNTY = FormKey(SF, 0x001E2671)   # MissionBoardTypeBounty (UI header)
CREDITS_MISC = FormKey(SF, 0x0000000F)             # Credits01
PLAYER_REF_RAW = 0x00000014                        # PlayerRef
LANDRY_HOLLIFELD_NPC = FormKey(SF, 0x002AD368)     # RAD05_LandryHollifeld
LANDRY_HOLLIFELD_ACHR = FormKey(SF, 0x002AD366)    # Placed Landry Hollifeld in New Atlantis
DATA_SLATE_BOOK_DONOR = FormKey(SF, 0x0001836B)    # BE_KT04_DataSlate03b
MISSION_BOARD_ACTI_DONOR = FormKey(SF, 0x001E2672) # MissionBoardConsole

# Verified city placements neatly aligned beside SQ_ClearBountyTerminal (forming a clean 3-kiosk row
# away from the Viewport curved couch, Akila planter, and Neon bollards!)
CLASSIFIED_BOARD_SPOTS = (
    # (label, cell_key, (x, y, z), rz, is_exterior)
    ('NewAtlantisViewport', FormKey(SF, 0x000125A8), (-108.88, 0.56, 79.49), 5.55, True),
    ('AkilaCityPlaza', FormKey(SF, 0x0027F18A), (56.81, 30.59, 37.36), 0.79, True),
    ('NeonCore', FormKey(SF, 0x00071D5A), (11.70, 55.40, 350.00), 1.57, False),
)

# Default calibrated Porrima II ocean spot (6.0° N, 72.0° E, OceanLife06, 10x10 waterline ~181 m)
DEFAULT_PLANET = 'PorrimaIIPlanetData'
DEFAULT_LAT = 0.1047
DEFAULT_LON = 1.2566
DEFAULT_WATERLINE_10X10 = 181.0

WILD_EXCLUDE_PREFIXES = (
    'shrub', 'rock', 'boulder', 'cliff', 'stone', 'pebble', 'coralline', 'fst_inshrub',
    'fpiexotics', 'fpirocks', 'fpiboulder', 'fpiflora', 'fpitree', 'fpishrub', 'fpigrass',
    'tree', 'bush', 'grass', 'fern', 'moss',
    'ambextwind', 'markerresource', 'reoverlaymarker', 'outpostpowerwindturbine',
    'outpostwindturbine', 'outpostharvester', 'outpostgasextractor', 'driller', '000es_vehicle',
)

# Signatures & editor-ID fragments treated as structural (never hidden by room furnishing toggles)
STRUCTURAL_FRAGMENTS = (
    'outpost_opk', 'outpostpi_opk', 'eyehab', 'opishellhab', 'ophextpod', 'opsextpod', 'opiextpod',
    'opmextpod', 'ophintpod', 'opsintpod', 'opiintpod', 'opmintpod', 'opgextaddon', 'cover_exsm',
    'airlock', 'foundation', 'landingpad', 'shiplanding', 'shipbuilder', 'cargolink', 'catwalk',
    'wall', 'floor', 'roof', 'ceiling', 'door', 'hatch', 'window', 'glass', 'stair', 'ladder',
    'ramp', 'pillar', 'beam', 'concrete', 'collisionmarker', 'emptytrigger', 'ext_int_',
    'audioocclusion', 'posteffectvolume', 'packindummy', 'pivotdummy', 'lightpost', 'lightceiling',
    'lightfluorescent', 'lightutility', 'lgt_', 'lp_lights_', 'shower', 'toilet', 'sink', 'towelrack',
)

FURNISHING_SIGS = frozenset({'FURN', 'CONT', 'MISC', 'ALCH', 'BOOK', 'ARMO', 'WEAP', 'AMMO', 'MSTT', 'ACTI', 'STAT', 'PKIN', 'TERM', 'LIGH'})

SCRIPTS_DIR = Path(__file__).with_name('data') / 'scripts' / 'compiled'


def compiled_script_bytes(script_names: tuple[str, ...] | list[str]) -> dict[str, bytes]:
    """Read compiled `.pex` scripts bundled with PyField into a BA2-ready `{archive_path: bytes}` map."""
    out: dict[str, bytes] = {}
    for name in script_names:
        stem = name[:-4] if name.lower().endswith('.pex') else name
        p = SCRIPTS_DIR / f'{stem}.pex'
        if p.exists():
            out[f'scripts/{stem}.pex'] = p.read_bytes()
    return out


# -- terrain sculpting (seamount & ocean island) --------------------------------------------------

def sculpt_ocean_terrain(
    template_btd: BtdFile,
    *,
    summit_z: float = 165.0,
    plateau_r: float = 112.0,
    toe_r: float | None = None,
    island: bool = False,
    waterline_z: float = DEFAULT_WATERLINE_10X10,
) -> BtdFile:
    """Sculpt a natural volcanic reef seamount or tropical ocean island rising smoothly from Z=0
    at the block border up to `summit_z` centered at (0, 0).

    - Underwater mode (`island=False`): gentle ~23° volcanic shield slope with a mid-slope geological
      terrace, rocky flank ridges, and 3 dramatic carved submarine gorges.
    - Island mode (`island=True`): elevates the summit above `waterline_z` (`max(summit_z, waterline_z + 4.5)`),
      adds a gentle sandy beach shelf across the waterline, soft coastal hills ringing the build plateau,
      and natural cove indentations.
    - Outer block border is guaranteed `0.0 m` so Starfield stitches the block seamlessly to the ocean floor.
    """
    t = BtdFile.parse(template_btd.to_bytes())
    ox, oy = origin_cell(t.cells[0])
    hf = t.heightfield((ox, oy))
    half = t.cells[0] * 50.0
    if toe_r is None:
        toe_r = half - 32.0
    target_z = max(summit_z, waterline_z + 4.5) if island else summit_z

    def _ang_diff(a: float, b: float) -> float:
        return abs((a - b + math.pi) % (2.0 * math.pi) - math.pi)

    for k in range(len(hf.values)):
        ix = k % hf.width
        iy = k // hf.width
        x, y = hf.to_world(ix, iy)
        r = math.hypot(x, y)
        theta = math.atan2(y, x)

        lobe = (
            1.0
            + 0.09 * math.sin(3.0 * theta + 0.5)
            + 0.055 * math.cos(5.0 * theta - 1.2)
            + 0.03 * math.sin(7.0 * theta + 2.1)
        )
        r_in = plateau_r * (0.94 + 0.06 * lobe)
        r_out = min(half - 16.0, toe_r * lobe)

        if r <= r_in:
            u = 0.0
        elif r >= r_out:
            u = 1.0
        else:
            u = (r - r_in) / max(1.0, r_out - r_in)

        base_cone = 1.0 - u * u * u * (u * (u * 6.0 - 15.0) + 10.0)
        terrace = 0.025 * math.sin(4.0 * math.pi * u) * math.sin(math.pi * u)
        profile = max(0.0, min(1.0, base_cone + terrace))

        gorge_depth = 0.0
        if 0.05 < u < 0.95:
            flank_env = math.sin(math.pi * u)
            gorges = ((0.85, 0.22, 26.0), (-2.15, 0.18, 22.0), (-0.55, 0.14, 15.0))
            if island:
                # Gentler coastal coves instead of deep abyssal gorges right at the beach
                gorges = ((0.85, 0.24, 10.0), (-2.15, 0.20, 8.0), (-0.55, 0.16, 6.0))
            for g_ang, g_width, g_drop in gorges:
                meander = g_ang + 0.09 * math.sin(6.0 * u)
                da = _ang_diff(theta, meander)
                if da < g_width:
                    c = math.cos(0.5 * math.pi * da / g_width)
                    gorge_depth += g_drop * (c * c * c) * flank_env

        flank_ridge = (
            5.5 * math.sin(0.032 * x + 0.021 * y) * math.cos(0.025 * x - 0.038 * y)
            + 2.4 * math.sin(0.075 * x - 0.062 * y)
        ) * math.sin(math.pi * u)
        summit_ripple = 0.35 * math.sin(0.08 * x + 0.05 * y) * (1.0 - u)

        # Island scenic coastal hills just outside the flat outpost plateau
        island_hill = 0.0
        if island and 0.02 < u < 0.30:
            hill_env = math.sin(math.pi * (u - 0.02) / 0.28)
            hill_lobe = max(0.0, math.sin(2.0 * theta + 0.9) + 0.45 * math.cos(3.0 * theta - 0.6))
            island_hill = 6.5 * hill_env * hill_lobe

        edge_dist = min(half - abs(x), half - abs(y))
        if edge_dist <= 14.0:
            edge_fade = 0.0
        elif edge_dist >= 34.0:
            edge_fade = 1.0
        else:
            ef = (edge_dist - 14.0) / 20.0
            edge_fade = ef * ef * (3.0 - 2.0 * ef)

        z = max(0.0, (target_z * profile - gorge_depth + flank_ridge + summit_ripple + island_hill) * edge_fade)
        hf.values[k] = z

    t.apply_heightfield(hf)
    return t


def lock_sfbk_fnam_to_zero(block_node: RecordNode) -> None:
    """Lock `SFBK.FNAM` cell-alignment heights to `0.0 m` (matching the Z=0 block border) so
    Starfield keeps the overlay aligned to the ocean seabed datum."""
    enam = block_node.get('ENAM')
    fnam = block_node.get('FNAM')
    if enam is None or fnam is None:
        return
    low, high = struct.unpack('<ff', enam.data)
    q0 = max(0, min(65535, round((0.0 - low) / (high - low) * 65535)))
    count = len(fnam.data) // 2
    zero_fnam = struct.pack(f'<{count}H', *([q0] * count))
    fields = list(block_node.fields)
    for i, f in enumerate(fields):
        if f.signature == 'FNAM':
            fields[i] = Subrecord('FNAM', zero_fnam)
            break
    block_node.fields = fields


# -- generic PKIN sealed-volume auto-indexer (SeaField DryVolumes) --------------------------------

@dataclass
class VolumeTemplate:
    fields: list[Subrecord]
    local_transform: Transform
    half_extents: tuple[float, float, float]
    primitive_type: int
    is_sealed: bool
    source_edid: str


@dataclass
class HabRoom:
    index: int
    name: str
    center: tuple[float, float, float]
    half_extents: tuple[float, float, float]
    world_transform: Transform
    source_edid: str

    def contains(self, pos: tuple[float, float, float], pad_xy: float = 1.5, pad_z: float = 2.0) -> bool:
        """Transform `pos` into the room's local frame (inverse yaw/offset) and test against half extents."""
        dx = pos[0] - self.center[0]
        dy = pos[1] - self.center[1]
        dz = pos[2] - self.center[2]
        rz = self.world_transform.rotation[2]
        c, s = math.cos(rz), math.sin(rz)
        lx = dx * c - dy * s
        ly = dx * s + dy * c
        hx, hy, hz = self.half_extents
        return abs(lx) <= hx + pad_xy and abs(ly) <= hy + pad_xy and abs(dz) <= hz + pad_z


@dataclass
class SealedVolumeIndex:
    by_pkin: dict[FormKey, list[VolumeTemplate]] = field(default_factory=dict)
    by_child_stat: dict[FormKey, list[VolumeTemplate]] = field(default_factory=dict)
    pkin_has_solid_col: set[FormKey] = field(default_factory=set)

    def volumes_for(self, base_key: FormKey) -> list[VolumeTemplate]:
        return self.by_pkin.get(base_key) or self.by_child_stat.get(base_key) or []


def _edid_of(node: RecordNode) -> str:
    return next((f.data.rstrip(b'\0').decode('ascii', 'replace') for f in node.fields if f.signature == 'EDID'), '')


def _friendly_room_name(edid: str, idx: int) -> str:
    el = edid.lower()
    if 'eyehab' in el or 'dome' in el:
        return f'Glass Dome {idx}'
    if 'airlock' in el:
        return f'Airlock {idx}'
    if 'hex' in el:
        return f'Hex Hab {idx}'
    if 'rnd' in el or 'round' in el:
        return f'Round Hab {idx}'
    if 'hall' in el or 'walkway' in el:
        return f'Hallway {idx}'
    if 'hydro' in el or 'greenhouse' in el:
        return f'Greenhouse {idx}'
    if 'fourwall' in el or 'sq' in el:
        return f'Square Hab {idx}'
    return f'Hab Room {idx}'


def index_sealed_volumes(
    load_order: LoadOrder,
    *,
    plugins: set[str] | None = None,
) -> SealedVolumeIndex:
    """Auto-discover every `PKIN` carrying sealed hab `XPRM` volumes across loaded plugins.

    Maps each `PKIN` (via `PKIN.CNAM -> StorageCell`) AND any unique structural `STAT` child inside
    that storage cell to sanitized non-solid `EmptyTrigger (0x0000573F)` volume templates (`XCOL`
    stripped, `BGSKeywordForm_Component` + `ENV_SealedEnvironment` preserved).
    """
    idx = SealedVolumeIndex()
    stat_owners: dict[FormKey, list[tuple[FormKey, list[VolumeTemplate]]]] = {}
    hab_hint = ('hab', 'pod', 'airlock', 'dome', 'hall', 'eyehab', 'opk_', 'outpostpi_', 'greenhouse', 'hydro')
    resolve_cache: dict[FormKey, object] = {}

    def _resolve_cached(fk: FormKey):
        if fk not in resolve_cache:
            resolve_cache[fk] = defining(load_order, fk)
        return resolve_cache[fk]

    for src in load_order.plugins:
        if plugins is not None and src.name.lower() not in plugins:
            continue
        for pkin in src.records('PKIN'):
            pkin_edid = _edid_of(pkin)
            # Fast pre-filter: skip thousands of clutter/prop PKINs that can never be sealed habs
            if pkin_edid and not any(h in pkin_edid.lower() for h in hab_hint):
                continue
            cnam = pkin.get('CNAM')
            if not cnam or len(cnam.data) < 4:
                continue
            cell_raw = int.from_bytes(cnam.data[:4], 'little')
            cell_node = src.find(cell_raw)
            if cell_node is None or cell_node.signature != 'CELL' or cell_node.parent is None:
                continue
            pos = cell_node.parent.children.index(cell_node)
            grp = cell_node.parent.children[pos + 1] if pos + 1 < len(cell_node.parent.children) else None
            if not isinstance(grp, GroupNode):
                continue

            pkin_key = src.codec.decode(pkin.form_id)
            pkin_edid = _edid_of(pkin)
            vols: list[VolumeTemplate] = []
            non_xprm_children: list[tuple[FormKey, Transform]] = []
            has_solid_col = False

            for sub in grp.groups():
                for ch in sub.children:
                    if getattr(ch, 'signature', None) != 'REFR':
                        continue
                    nm = ch.get('NAME')
                    dt = ch.get('DATA')
                    if nm is None or len(nm.data) < 4 or dt is None or len(dt.data) < 24:
                        continue
                    base_raw = int.from_bytes(nm.data[:4], 'little')
                    xp = ch.get('XPRM')
                    if xp is None or len(xp.data) < 32:
                        cx, cy, cz, crx, cry, crz = struct.unpack_from('<6f', dt.data)
                        # Capture origin-centered centerpieces AND offset hallway/walkway pieces (up to 2.2 m)
                        if math.hypot(cx, cy) < 2.2 and abs(crz) < 0.05:
                            cxscl = ch.get('XSCL')
                            csc = struct.unpack_from('<f', cxscl.data)[0] if cxscl and len(cxscl.data) == 4 else 1.0
                            non_xprm_children.append((src.codec.decode(base_raw), Transform((cx, cy, cz), (crx, cry, crz), csc)))
                        continue

                    kwda = ch.get('KWDA')
                    has_sealed = False
                    if kwda is not None:
                        for off in range(0, len(kwda.data), 4):
                            kid = int.from_bytes(kwda.data[off:off + 4], 'little')
                            if kid in (KW_SEALED_ENV_RAW, KW_OUTPOST_INT_COL_RAW):
                                has_sealed = True
                                break
                    is_aspc = base_raw in (FORM_OUTPOST_HAB_ASPC_RAW, FORM_AIRLOCK_ASPC_RAW)
                    if not has_sealed and not is_aspc:
                        continue
                    if has_sealed and base_raw == COLLISION_MARKER_RAW:
                        has_solid_col = True

                    x, y, z, rx, ry, rz = struct.unpack_from('<6f', dt.data)
                    xscl = ch.get('XSCL')
                    sc = struct.unpack_from('<f', xscl.data)[0] if xscl and len(xscl.data) == 4 else 1.0
                    hx, hy, hz = struct.unpack_from('<3f', xp.data, 0)
                    ptype = struct.unpack_from('<I', xp.data, 28)[0]

                    # Sanitize: swap STAT CollisionMarker (0x21) -> ACTI EmptyTrigger (0x573F), strip XCOL/XLYR
                    kept: list[Subrecord] = []
                    for f in ch.fields:
                        if f.signature in ('DATA', 'EDID', 'XLYR', 'XCOL'):
                            continue
                        if has_sealed and f.signature == 'NAME':
                            kept.append(Subrecord('NAME', struct.pack('<I', EMPTY_TRIGGER_RAW)))
                        else:
                            kept.append(Subrecord(f.signature, bytes(f.data)))
                    vols.append(VolumeTemplate(
                        fields=kept,
                        local_transform=Transform((x, y, z), (rx, ry, rz), sc),
                        half_extents=(hx * sc, hy * sc, hz * sc),
                        primitive_type=ptype,
                        is_sealed=has_sealed,
                        source_edid=pkin_edid,
                    ))

            if vols:
                idx.by_pkin[pkin_key] = vols
                if has_solid_col:
                    idx.pkin_has_solid_col.add(pkin_key)
                # Only resolve non-XPRM centerpiece children for PKINs that actually have sealed volumes!
                # Prefer unique (count==1) centerpieces (MidRnd01, MidHex01, Mid01, GenAirlock_IntExSm01,
                # OpiExtPodSmWalkwayExSm01) over repeated perimeter wall panels. For offset hallway/walkway
                # children (e.g. OpiExtPodSmWalkwayExSm01 at (0, -1.5, 0)), rebase each volume relative to
                # the child's local transform so it aligns with 0.00 m exact accuracy!
                from collections import Counter
                counts = Counter(bk for bk, _ in non_xprm_children)
                first_tr: dict[FormKey, Transform] = {}
                for bk, ctr in non_xprm_children:
                    first_tr.setdefault(bk, ctr)
                resolved_children: list[tuple[FormKey, int, Transform]] = []
                for base_key, cnt in counts.items():
                    ctr = first_tr[base_key]
                    is_offset = math.hypot(ctr.position[0], ctr.position[1]) >= 0.25
                    if is_offset and cnt != 1:
                        continue
                    bv = _resolve_cached(base_key)
                    if bv is not None and bv.signature in ('STAT', 'PKIN'):
                        bed = (bv.editor_id or '').lower()
                        if any(skip in bed for skip in ('dummy', 'pivot', 'foundation', 'decal', 'light', 'lamp')):
                            continue
                        if is_offset and not any(k in bed for k in ('walkway', 'hallway', 'corridor')):
                            continue
                        if any(k in bed for k in ('hab', 'pod', 'airlock', 'dome', 'hall', 'walkway', 'midpart', 'midrnd', 'midhex', 'fourwall', 'extexsm', 'intexsm')):
                            resolved_children.append((base_key, cnt, ctr))
                uniques = [(bk, ctr) for bk, cnt, ctr in resolved_children if cnt == 1]
                chosen_children = uniques if uniques else [(bk, ctr) for bk, _, ctr in resolved_children]
                for base_key, ctr in chosen_children:
                    if math.hypot(ctr.position[0], ctr.position[1]) >= 1e-3 or abs(ctr.position[2]) >= 1e-3:
                        inv = ctr.inverse()
                        rebased = [
                            VolumeTemplate(
                                fields=v.fields,
                                local_transform=inv.compose(v.local_transform),
                                half_extents=v.half_extents,
                                primitive_type=v.primitive_type,
                                is_sealed=v.is_sealed,
                                source_edid=v.source_edid,
                            )
                            for v in vols
                        ]
                        stat_owners.setdefault(base_key, []).append((pkin_key, rebased))
                    else:
                        stat_owners.setdefault(base_key, []).append((pkin_key, vols))

    # Prefer PKIN owners from the same defining plugin as the child piece (so mod clones like
    # bmxoutpost.esm reusing Starfield.esm hab pieces never cancel out the canonical vanilla PKIN!).
    # Also allow shared core pieces (e.g. GenAirlock_IntExSm01 shared by GenAirlock01/02, or
    # FourWall01 shared by FourWall01/FourWall01_Crafting) when their primary sealed volumes agree!
    for sk, owners in stat_owners.items():
        same_plug = [o for o in owners if o[0].plugin == sk.plugin]
        candidates = same_plug if same_plug else owners
        if len(candidates) == 1:
            idx.by_child_stat[sk] = candidates[0][1]
        elif len(candidates) > 1:
            # Check whether all candidate PKINs have matching primary sealed volume dimensions (within 1.0 m)
            sealed_dims = []
            for pk, vlist in candidates:
                sv = [v for v in vlist if v.is_sealed]
                if sv:
                    best = max(sv, key=lambda v: v.half_extents[0] * v.half_extents[1] * v.half_extents[2])
                    sealed_dims.append((pk, vlist, best.half_extents))
            if sealed_dims:
                ref_h = sealed_dims[0][2]
                if all(
                    abs(h[0] - ref_h[0]) <= 1.2 and abs(h[1] - ref_h[1]) <= 1.2 and abs(h[2] - ref_h[2]) <= 1.2
                    for _, _, h in sealed_dims
                ):
                    # Pick the shortest canonical PKIN EditorID (e.g. OutpostPI_GenAirlock01 over 02/_Crafting)
                    chosen = min(sealed_dims, key=lambda item: len(item[1][0].source_edid))
                    idx.by_child_stat[sk] = chosen[1]

    return idx


def restore_sealed_hab_volumes(
    tx,
    overlay: OverlayResult,
    placed_refs: list[tuple[FormKey, str, Transform]],
    volume_index: SealedVolumeIndex,
) -> tuple[list[HabRoom], dict]:
    """Emit non-solid `EmptyTrigger (0x0000573F)` sealed volumes for every matched hab/airlock/dome.

    `placed_refs` is a list of `(base_form_key, editor_id, world_transform)`.
    Returns `(rooms, stats)`. Deduplicates volumes within `0.5 m` so a `PKIN` and its spawned child
    never double-emit the same volume.
    """
    plugin = tx.plugin
    emitted_pts: list[tuple[float, float, float, bool]] = []
    rooms: list[HabRoom] = []
    sealed_count = 0
    aspc_count = 0
    matched_habs = 0

    for base_key, edid, hab_tr in placed_refs:
        vols = volume_index.volumes_for(base_key)
        if not vols:
            continue
        matched_habs += 1
        for vt in vols:
            world_tr = hab_tr.compose(vt.local_transform)
            wx, wy, wz = world_tr.position
            # Deduplicate identical sealed/ASPC volume centers within 0.5 m
            if any(
                es == vt.is_sealed and math.hypot(wx - ex, wy - ey) < 0.5 and abs(wz - ez) < 0.5
                for ex, ey, ez, es in emitted_pts
            ):
                continue
            gx, gy = math.floor(wx / 100.0), math.floor(wy / 100.0)
            cell_key = overlay.cells.get((gx, gy))
            if cell_key is None:
                continue
            cell_node = plugin.get(cell_key)
            group = cell_children_group(plugin, cell_node, 9)
            ref_key = tx.allocator.allocate()
            fields = [Subrecord(f.signature, bytes(f.data)) for f in vt.fields]
            fields.append(Subrecord('DATA', struct.pack('<6f', *world_tr.position, *world_tr.rotation)))
            node = RecordNode.new(
                plugin.spec, 'REFR', plugin.codec.encode(ref_key), fields, 0x0,
                plugin.adapter.header_tail(),
            )
            group.append(node)
            emitted_pts.append((wx, wy, wz, vt.is_sealed))
            if vt.is_sealed:
                sealed_count += 1
            else:
                aspc_count += 1
            # Record major hab rooms (skip airlocks & narrow hallways/connectors so only real hab rooms appear!)
            hx, hy, hz = vt.half_extents
            src_low = (vt.source_edid or edid or '').lower()
            is_airlock = 'airlock' in src_low
            is_hall = any(k in src_low for k in ('hallway', 'walkway', 'connector', 'tunnel'))
            if (not is_airlock) and (not is_hall) and min(hx, hy) >= 2.2:
                merged = False
                for existing in rooms:
                    if math.hypot(wx - existing.center[0], wy - existing.center[1]) < 6.5 and abs(wz - existing.center[2]) < 3.0:
                        existing.half_extents = (
                            max(existing.half_extents[0], hx),
                            max(existing.half_extents[1], hy),
                            max(existing.half_extents[2], hz),
                        )
                        merged = True
                        break
                if not merged:
                    r_idx = len(rooms) + 1
                    rooms.append(HabRoom(
                        index=r_idx,
                        name=_friendly_room_name(vt.source_edid or edid, r_idx),
                        center=(wx, wy, wz),
                        half_extents=(hx, hy, hz),
                        world_transform=world_tr,
                        source_edid=vt.source_edid or edid,
                    ))

    return rooms, {
        'matched_hab_modules': matched_habs,
        'sealed_env_xprm_volumes': sealed_count,
        'aspc_xprm_volumes': aspc_count,
        'detected_rooms': len(rooms),
    }


# -- low-level record helpers ---------------------------------------------------------------------

def _add_persistent_ref(
    tx,
    cell_node: RecordNode,
    base_key: FormKey,
    pos: tuple[float, float, float],
    rot: tuple[float, float, float] = (0.0, 0.0, 0.0),
    *,
    scale: float = 1.0,
    flags: int = 0x400,
    extra: tuple[Subrecord, ...] | list[Subrecord] = (),
) -> FormKey:
    plugin = tx.plugin
    group = cell_children_group(plugin, cell_node, 8)
    key = tx.allocator.allocate()
    ordered: list[Subrecord] = []
    vmads = [f for f in extra if f.signature == 'VMAD']
    others = [f for f in extra if f.signature != 'VMAD']
    ordered.extend(vmads)
    ordered.append(Subrecord('NAME', plugin.codec.encode(base_key).to_bytes(4, 'little')))
    ordered.extend(others)
    if abs(scale - 1.0) > 1e-4:
        ordered.append(Subrecord('XSCL', struct.pack('<f', float(scale))))
    ordered.append(Subrecord('DATA', struct.pack('<6f', *pos, *rot)))
    node = RecordNode.new(plugin.spec, 'REFR', plugin.codec.encode(key), ordered, flags, plugin.adapter.header_tail())
    group.append(node)
    return key


def _attach_xesp(plugin, ref_key: FormKey, parent_key: FormKey, flags: int = 0) -> None:
    """Attach an `XESP` (Enable Parent) subrecord to an existing `REFR` before `DATA`."""
    node = plugin.get(ref_key)
    if node is None:
        return
    xesp = Subrecord('XESP', struct.pack('<II', plugin.codec.encode(parent_key), flags))
    fields = [f for f in node.fields if f.signature != 'XESP']
    data_idx = next((i for i, f in enumerate(fields) if f.signature == 'DATA'), len(fields))
    fields.insert(data_idx, xesp)
    node.fields = fields


def _attach_xlkr(plugin, ref_key: FormKey, keyword_key: FormKey, target_key: FormKey) -> None:
    """Attach an `XLKR` (Linked Reference) subrecord to an existing `REFR` before `DATA` (deduplicated)."""
    node = plugin.get(ref_key)
    if node is None:
        return
    payload = plugin.codec.encode(keyword_key).to_bytes(4, 'little') + plugin.codec.encode(target_key).to_bytes(4, 'little')
    if any(f.signature == 'XLKR' and bytes(f.data) == payload for f in node.fields):
        return
    fields = list(node.fields)
    data_idx = next((i for i, f in enumerate(fields) if f.signature == 'DATA'), len(fields))
    fields.insert(data_idx, Subrecord('XLKR', payload))
    node.fields = fields


def _add_location_keywords(plugin, lctn_node: RecordNode, keywords: tuple[FormKey, ...] | list[FormKey]) -> None:
    """Ensure `keywords` are present in an `LCTN` record's `KSIZ` / `KWDA` subrecords."""
    kw_raws: list[int] = []
    kwda = lctn_node.get('KWDA')
    if kwda is not None and len(kwda.data) >= 4:
        kw_raws = [int.from_bytes(kwda.data[i:i + 4], 'little') for i in range(0, len(kwda.data) - (len(kwda.data) % 4), 4)]
    for kw in keywords:
        raw = plugin.codec.encode(kw)
        if raw not in kw_raws:
            kw_raws.append(raw)
    ksiz_sub = Subrecord('KSIZ', struct.pack('<I', len(kw_raws)))
    kwda_sub = Subrecord('KWDA', b''.join(struct.pack('<I', k) for k in kw_raws))
    fields = [f for f in lctn_node.fields if f.signature not in ('KSIZ', 'KWDA')]
    insert_at = next((i for i, f in enumerate(fields) if f.signature in ('PNAM', 'NAM1', 'FNAM')), len(fields))
    fields.insert(insert_at, kwda_sub)
    fields.insert(insert_at, ksiz_sub)
    lctn_node.fields = fields


def _clone_record_fields(tx, donor_view, editor_id: str, *, overrides: dict[str, bytes] | None = None,
                         drop: set[str] | None = None) -> RecordNode:
    """Clone a vanilla record into `tx.plugin`, replacing EDID and optional subrecords cleanly."""
    rec = tx.new_record(donor_view.signature, editor_id)
    ov = overrides or {}
    dr = (drop or set()) | {'EDID'}
    fields = [rec.node.fields[0]]
    seen: set[str] = set()
    for f in donor_view.node.fields:
        if f.signature in dr:
            continue
        if f.signature in ov and f.signature not in seen:
            fields.append(Subrecord(f.signature, ov[f.signature]))
            seen.add(f.signature)
        else:
            fields.append(Subrecord(f.signature, bytes(f.data)))
    for sig, payload in ov.items():
        if sig not in seen:
            # Insert VMAD right after EDID if newly added
            if sig == 'VMAD':
                fields.insert(1, Subrecord(sig, payload))
            else:
                fields.append(Subrecord(sig, payload))
    rec.node.fields = fields
    return rec.node


def _ensure_bnam_main(plugin) -> None:
    hdr = plugin.header
    fields = list(hdr.fields)
    if not any(f.signature == 'BNAM' for f in fields):
        fields.append(Subrecord('BNAM', b'Main\0'))
        hdr.fields = fields


def _is_toggleable_furnishing(sig: str, editor_id: str) -> bool:
    if sig not in FURNISHING_SIGS:
        return False
    el = (editor_id or '').lower()
    if any(frag in el for frag in STRUCTURAL_FRAGMENTS):
        return False
    return True


# -- room-by-room furnishing toggle terminal ------------------------------------------------------

def wire_room_furnishing_terminal(
    tx,
    load_order: LoadOrder,
    overlay: OverlayResult,
    placed_refs: list[tuple[FormKey, str, str, Transform]],
    rooms: list[HabRoom],
    *,
    editor_prefix: str,
    home_name: str,
    terminal_pos: tuple[float, float, float],
    terminal_rot: tuple[float, float, float] = (0.0, 0.0, 0.0),
    workshop_activator: FormKey | None = None,
) -> dict:
    """Group interior furnishings by hab room (`XESP` -> persistent room `XMarker`) and place a
    wall-mounted `TERM` + `TMLM` (`PFHomeFurnTerminal.pex`) allowing the player to toggle any room ON/OFF.

    When `workshop_activator` is provided, each toggleable interior furnishing is also linked with
    `WorkshopItemKeyword` (`XLKR`) so lights/workbenches receive player-home power and individual items
    can be moved or deleted in Decorate mode (`F -> R`).

    `placed_refs` is `[(ref_key, base_sig, base_editor_id, world_transform), ...]`.
    """
    plugin = tx.plugin
    pcell = plugin.get(overlay.persistent_cell)

    room_items: dict[int, list[FormKey]] = {r.index: [] for r in rooms}
    for ref_key, sig, edid, tr in placed_refs:
        if not _is_toggleable_furnishing(sig, edid):
            continue
        # CRITICAL: Never attach an Enable Parent (XESP) to an Initially Disabled (0x800) ref!
        # Otherwise an enabled RoomMarker would override fl=0x800 and weld closed doorway/hallway caps!
        rnode = plugin.get(ref_key)
        if rnode is None or (rnode.flags & 0x800):
            continue
        # First prefer strict room containment; fall back to nearest room within 4.0 m of its outer wall
        # (so hallway/doorway decorations are included too!).
        best_r = None
        best_d = 1e9
        for r in rooms:
            if r.contains(tr.position):
                d = math.hypot(tr.position[0] - r.center[0], tr.position[1] - r.center[1])
                if d < best_d:
                    best_d = d
                    best_r = r
        if best_r is None:
            for r in rooms:
                if abs(tr.position[2] - r.center[2]) <= r.half_extents[2] + 2.0:
                    edge_dx = max(0.0, abs(tr.position[0] - r.center[0]) - r.half_extents[0])
                    edge_dy = max(0.0, abs(tr.position[1] - r.center[1]) - r.half_extents[1])
                    edist = math.hypot(edge_dx, edge_dy)
                    if edist <= 4.0 and edist < best_d:
                        best_d = edist
                        best_r = r
        if best_r is not None:
            room_items[best_r.index].append(ref_key)

    active_rooms = [r for r in rooms if room_items[r.index]]
    if not active_rooms:
        return {'enabled': False, 'rooms': 0, 'linked_items': 0}

    room_markers: list[FormKey] = []
    room_names: list[str] = []
    all_item_refs: list[FormKey] = []
    all_item_indices: list[int] = []
    menu_items: list[MenuItem] = []
    room_summary: list[dict] = []
    pcell_group = cell_children_group(plugin, pcell, 8)
    total_linked = 0

    pkin_expand_cache: dict[FormKey, list] = {}
    for idx, r in enumerate(active_rooms, start=1):
        items = room_items[r.index]
        # Persistent EnableMarker tracks ON/OFF state per room, while AllRoomItems holds direct
        # persistent ObjectReferences (promoted into pcell, ZERO XESP!) so DisableNoWait/EnableNoWait
        # immediately hides/restores every piece of furniture on BOTH new and existing saves!
        mkey = _add_persistent_ref(tx, pcell, ENABLE_MARKER, r.center, flags=0x400)
        room_markers.append(mkey)
        room_names.append(r.name)
        room_count = 0
        for rk in items:
            rnode = plugin.get(rk)
            if rnode is None:
                continue
            nm_sub = rnode.get('NAME')
            dt_sub = rnode.get('DATA')
            if nm_sub is None or dt_sub is None or len(dt_sub.data) < 24:
                continue
            bkey = plugin.codec.decode(int.from_bytes(nm_sub.data[:4], 'little'))
            bview = load_order.resolve(bkey)
            # If this furnishing is a multi-part PKIN (table/planter/console), expand it into its
            # individual meshes as persistent REFRs so every sub-mesh toggles cleanly on DisableNoWait!
            if bview is not None and bview.signature == 'PKIN':
                rx, ry, rz, rrx, rry, rrz = struct.unpack_from('<6f', dt_sub.data)
                xscl_s = rnode.get('XSCL')
                rsc = struct.unpack_from('<f', xscl_s.data)[0] if xscl_s and len(xscl_s.data) == 4 else 1.0
                pkin_tr = Transform((rx, ry, rz), (rrx, rry, rrz), rsc)
                if bkey not in pkin_expand_cache:
                    pkin_expand_cache[bkey] = expand_packin(load_order, bkey)
                expanded = pkin_expand_cache[bkey]
                if expanded:
                    if rnode.parent is not None and rnode in rnode.parent.children:
                        rnode.parent.children.remove(rnode)
                    for ex in expanded:
                        if ex.disabled:
                            continue
                        ev = load_order.resolve(ex.base)
                        if ev is None or not _is_toggleable_furnishing(ev.signature, ev.editor_id or ''):
                            continue
                        if ex.base.plugin not in {m.lower() for m in plugin.masters} and ex.base.plugin != plugin.name.lower():
                            continue
                        wtr = pkin_tr.compose(ex.transform)
                        ek = _add_persistent_ref(
                            tx, pcell, ex.base, wtr.position, wtr.rotation,
                            scale=wtr.scale, flags=0x400,
                        )
                        all_item_refs.append(ek)
                        all_item_indices.append(idx)
                        room_count += 1
                    continue
            # Promote the existing REFR directly into pcell (preserving its exact FormKey & subrecords!)
            if rnode.parent is not None and rnode.parent is not pcell_group and rnode in rnode.parent.children:
                rnode.parent.children.remove(rnode)
                rnode.flags = (rnode.flags | 0x400) & ~0x800
                rnode.fields = [f for f in rnode.fields if f.signature != 'XESP']
                pcell_group.append(rnode)
            else:
                rnode.flags = (rnode.flags | 0x400) & ~0x800
                rnode.fields = [f for f in rnode.fields if f.signature != 'XESP']
            all_item_refs.append(rk)
            all_item_indices.append(idx)
            room_count += 1

        total_linked += room_count
        room_summary.append({'room': r.name, 'items': room_count, 'marker': str(mkey)})

    # Papyrus caps arrays at 128 elements; emit <=100-item chunks (Chunk0..Chunk7 + Index0..Index7)
    tmlm_props = [
        Property('RoomMarkers', OBJECT + ARRAY, [ObjectRef(plugin.codec.encode(m)) for m in room_markers]),
        Property('RoomNames', STRING + ARRAY, room_names),
    ]
    chunk_size = 100
    for ci in range(8):
        lo_i = ci * chunk_size
        hi_i = lo_i + chunk_size
        if lo_i >= len(all_item_refs):
            break
        tmlm_props.append(Property(
            f'Chunk{ci}', OBJECT + ARRAY,
            [ObjectRef(plugin.codec.encode(k)) for k in all_item_refs[lo_i:hi_i]],
        ))
        tmlm_props.append(Property(f'Index{ci}', INT + ARRAY, all_item_indices[lo_i:hi_i]))

    tmlm_vmad = script_vmad('PFHomeFurnTerminal', tmlm_props)

    # Use the verified PyFieldCapture/ScreenSFSE TMLM pattern: kind=1, flags=0x0C + confirmation submenu
    # (`button_style=3` on main menu, `button_style=2` + `back_menu_item` on submenu) so
    # `OnTerminalMenuItemRun` fires reliably every time an item is selected!
    done_tmlm = build_terminal_menu(
        tx,
        f'{editor_prefix}_FurnDoneTMLM',
        f'{home_name} — Furnishings Updated',
        'Pre-installed room furnishings have been updated.\n\nPress Back to toggle another room.',
        [back_menu_item('Back to Furnishings Menu', item_id=0)],
        vmad=script_vmad('PFHomeFurnTerminal'),
        style='kiosk',
        button_style=2,
        header_text='HOME FURNISHINGS CONTROL',
    )
    for idx, rs in enumerate(room_summary, start=1):
        menu_items.append(MenuItem(
            label=f'Toggle {rs["room"]} ({rs["items"]} items)',
            item_id=idx,
            submenu=done_tmlm.form_key,
            short_text='',
            kind=1,
            flags=0x0C,
        ))
    menu_items.append(MenuItem(
        label='Restore All Room Furnishings',
        item_id=100,
        submenu=done_tmlm.form_key,
        short_text='',
        kind=1,
        flags=0x0C,
    ))
    menu_items.append(MenuItem(
        label='Clear All Room Furnishings (Empty Home)',
        item_id=101,
        submenu=done_tmlm.form_key,
        short_text='',
        kind=1,
        flags=0x0C,
    ))

    tmlm = build_terminal_menu(
        tx,
        f'{editor_prefix}_FurnTMLM',
        f'{home_name} — Furnishings',
        'Toggle pre-installed furniture and decor per room so you can customize any space freely.',
        menu_items,
        vmad=tmlm_vmad,
        style='kiosk',
        button_style=3,
        header_text='HOME FURNISHINGS CONTROL',
    )

    # Use sleek wall-mounted panel (TerminalActivatorA01.nif, 0.65 x 0.27 x 0.45 m at eye height)
    donor = defining(load_order, WALL_TERM_DONOR)
    if donor is None:
        donor = defining(load_order, DESK_TERM_DONOR)
    if donor is None:
        donor = defining(load_order, KIOSK_TERM_DONOR)
    term_node = _clone_record_fields(
        tx,
        donor,
        f'{editor_prefix}_FurnTERM',
        overrides={
            'FULL': f'{home_name} Furnishings Terminal\0'.encode('utf-8'),
            'DNAM': struct.pack('<I', plugin.codec.encode(tmlm.form_key)),
        },
        drop={'VMAD'},
    )
    term_key = plugin.codec.decode(term_node.form_id)
    term_ref = _add_persistent_ref(tx, pcell, term_key, terminal_pos, terminal_rot, flags=0x400)

    return {
        'enabled': True,
        'terminal_base': str(term_key),
        'terminal_ref': str(term_ref),
        'terminal_pos': [round(v, 2) for v in terminal_pos],
        'terminal_rot': [round(v, 3) for v in terminal_rot],
        'tmlm': str(tmlm.form_key),
        'rooms': len(active_rooms),
        'linked_items': total_linked,
        'room_details': room_summary,
    }


# -- interactive vanilla bathroom auto-wiring -----------------------------------------------------

def _make_mesh_activator(
    tx,
    load_order: LoadOrder,
    source_base: FormKey,
    editor_id: str,
    display_name: str,
) -> FormKey | None:
    """Create a directly crosshair-clickable `ACTI` carrying `source_base`'s exact 3D mesh (`MODL` + `OBND`)."""
    trigger_donor = defining(load_order, EMPTY_TRIGGER)
    src_view = defining(load_order, source_base)
    if trigger_donor is None or src_view is None:
        return None
    overrides: dict[str, bytes] = {'FULL': (display_name + '\0').encode('utf-8')}
    for sig in ('MODL', 'OBND', 'FLLD', 'XALG'):
        sub = src_view.node.get(sig)
        if sub is not None:
            overrides[sig] = bytes(sub.data)
    node = _clone_record_fields(tx, trigger_donor, editor_id, overrides=overrides, drop={'VMAD'})
    return tx.plugin.codec.decode(node.form_id)


def _swap_ref_to_scripted_acti(plugin, ref_key: FormKey, acti_key: FormKey, vmad_bytes: bytes) -> bool:
    """Replace an existing placed `REFR`'s base (`NAME`) with a mesh `ACTI` and attach its `VMAD`."""
    node = plugin.get(ref_key)
    if node is None:
        return False
    fields = [f for f in node.fields if f.signature not in ('NAME', 'VMAD')]
    # Insert VMAD right before NAME (or right after EDID if present)
    insert_at = 1 if fields and fields[0].signature == 'EDID' else 0
    fields.insert(insert_at, Subrecord('NAME', plugin.codec.encode(acti_key).to_bytes(4, 'little')))
    fields.insert(insert_at, Subrecord('VMAD', vmad_bytes))
    node.fields = fields
    return True


def wire_interactive_bathrooms(
    tx,
    load_order: LoadOrder,
    overlay: OverlayResult,
    placed_refs: list[tuple[FormKey, str, str, Transform]],
    *,
    editor_prefix: str,
) -> dict:
    """Auto-wire placed vanilla showers, sinks, and toilets:
    - Showers & Sinks: converts the placed fixture `REFR` itself into a directly crosshair-clickable
      3D-mesh `ACTI` (`PFWaterFixtureToggle.pex`) toggling animated water spray/drip + steam!
    - Toilets: places `Ship_ToiletSit01_FURN` rotated 180 deg and shifted forward onto the bowl seat
      (`local (0, -0.38, 0), rz=+pi`) so the sit animation aligns cleanly with `IH_BathModToilet01`.
    """
    plugin = tx.plugin
    pcell = plugin.get(overlay.persistent_cell)

    showers: list[tuple[FormKey, str, Transform]] = []
    sinks: list[tuple[FormKey, str, Transform]] = []
    toilets: list[Transform] = []

    for rk, _, edid, tr in placed_refs:
        el = (edid or '').lower()
        if any(k in el for k in ('bathmodshower', 'showertowerpanel', 'bathroom_showerhead', 'shower01stall')):
            if not any(math.hypot(tr.position[0] - s[2].position[0], tr.position[1] - s[2].position[1]) < 1.5 for s in showers):
                showers.append((rk, edid, tr))
        elif any(k in el for k in ('bathindsink', 'bathsink', 'bathmodsink', 'sink01kitchen', 'kitchenmodacountersink')):
            if not any(math.hypot(tr.position[0] - s[2].position[0], tr.position[1] - s[2].position[1]) < 1.0 for s in sinks):
                sinks.append((rk, edid, tr))
        elif any(k in el for k in ('bathmodtoilet', 'bathindtoilet', 'toilet01')) and 'paper' not in el:
            if not any(math.hypot(tr.position[0] - t.position[0], tr.position[1] - t.position[1]) < 0.8 for t in toilets):
                toilets.append(tr)

    acti_cache: dict[tuple[FormKey, str], FormKey | None] = {}

    def _acti_for(ref_key: FormKey, tag: str, label: str) -> FormKey | None:
        rnode = plugin.get(ref_key)
        if rnode is None or rnode.get('NAME') is None:
            return None
        bkey = plugin.codec.decode(int.from_bytes(rnode.get('NAME').data[:4], 'little'))
        ck = (bkey, tag)
        if ck not in acti_cache:
            acti_cache[ck] = _make_mesh_activator(
                tx, load_order, bkey, f'{editor_prefix}_{tag}_{len(acti_cache)}ACTI', label,
            )
        return acti_cache[ck]

    wired_showers = 0
    for rk, _, tr in showers:
        acti_key = _acti_for(rk, 'Shower', 'Shower')
        if acti_key is None:
            continue
        x, y, z = tr.position
        spray_ref = _add_persistent_ref(
            tx, pcell, FX_WATER_SPRAY, (x, y, z + 1.95), tr.rotation, scale=0.22, flags=0x400 | 0x800,
        )
        steam_ref = _add_persistent_ref(
            tx, pcell, FX_STEAM_VENT, (x, y, z + 0.35), tr.rotation, scale=0.35, flags=0x400 | 0x800,
        )
        vmad = script_vmad(
            'PFWaterFixtureToggle',
            [
                Property('WaterEffects', OBJECT | ARRAY, [
                    ObjectRef(plugin.codec.encode(spray_ref)),
                    ObjectRef(plugin.codec.encode(steam_ref)),
                ]),
                Property('StartOn', BOOL, 0),
            ],
        )
        if _swap_ref_to_scripted_acti(plugin, rk, acti_key, vmad.encode()):
            wired_showers += 1

    wired_sinks = 0
    for rk, _, tr in sinks:
        acti_key = _acti_for(rk, 'Sink', 'Sink')
        if acti_key is None:
            continue
        x, y, z = tr.position
        drip_ref = _add_persistent_ref(
            tx, pcell, FX_WATER_DRIP, (x, y, z + 0.92), tr.rotation, scale=0.55, flags=0x400 | 0x800,
        )
        vmad = script_vmad(
            'PFWaterFixtureToggle',
            [
                Property('WaterEffects', OBJECT + ARRAY, [ObjectRef(plugin.codec.encode(drip_ref))]),
                Property('StartOn', BOOL, 0),
                Property('DispenseItem', OBJECT, ObjectRef(plugin.codec.encode(VANILLA_DISTILLED_WATER_ALCH))),
            ],
        )
        if _swap_ref_to_scripted_acti(plugin, rk, acti_key, vmad.encode()):
            wired_sinks += 1

    wired_toilets = 0
    if defining(load_order, TOILET_SIT_FURN) is not None:
        # IH_BathModToilet01 bowl extends in local -Y (-0.715..0.0), while Ship_ToiletSit01_FURN
        # faces +Y; compose with local (0, -0.38, 0) + 180 deg yaw so seated pose sits cleanly on the bowl!
        seat_local = Transform((0.0, -0.38, 0.0), (0.0, 0.0, math.pi), 1.0)
        for tr in toilets:
            sit_tr = tr.compose(seat_local)
            _add_persistent_ref(tx, pcell, TOILET_SIT_FURN, sit_tr.position, sit_tr.rotation, flags=0x400)
            wired_toilets += 1

    return {
        'showers_wired': wired_showers,
        'sinks_wired': wired_sinks,
        'toilets_wired': wired_toilets,
    }


def wire_coffee_machines(
    tx,
    load_order: LoadOrder,
    overlay: OverlayResult,
    placed_refs: list[tuple[FormKey, str, str, Transform]],
    *,
    editor_prefix: str,
    coffee_item: FormKey = VANILLA_COFFEE_ALCH,
) -> dict:
    """Convert placed coffee / espresso machines directly into crosshair-clickable 3D-mesh `ACTI`s
    (`PFCoffeeDispenser.pex`) that puff brief steam and dispense a fresh coffee into the player's inventory."""
    plugin = tx.plugin
    pcell = plugin.get(overlay.persistent_cell)

    machines: list[tuple[FormKey, str, Transform]] = []
    for rk, _, edid, tr in placed_refs:
        el = (edid or '').lower()
        if any(k in el for k in ('coffeebrewingmachine', 'coffeemachine', 'coffeemaker', 'espresso')):
            machines.append((rk, edid, tr))

    if not machines:
        return {'machines_wired': 0}

    acti_cache: dict[FormKey, FormKey | None] = {}
    wired = 0
    for rk, _, tr in machines:
        rnode = plugin.get(rk)
        if rnode is None or rnode.get('NAME') is None:
            continue
        bkey = plugin.codec.decode(int.from_bytes(rnode.get('NAME').data[:4], 'little'))
        if bkey not in acti_cache:
            acti_cache[bkey] = _make_mesh_activator(
                tx, load_order, bkey, f'{editor_prefix}_CoffeeMaker{len(acti_cache)}ACTI', 'Brew Coffee',
            )
        brew_acti = acti_cache[bkey]
        if brew_acti is None:
            continue
        x, y, z = tr.position
        steam_ref = _add_persistent_ref(
            tx, pcell, FX_STEAM_VENT, (x, y, z + 0.35), tr.rotation, scale=0.18, flags=0x400 | 0x800,
        )
        vmad = script_vmad(
            'PFCoffeeDispenser',
            [
                Property('CoffeeItem', OBJECT, ObjectRef(plugin.codec.encode(coffee_item))),
                Property('SteamEffect', OBJECT, ObjectRef(plugin.codec.encode(steam_ref))),
            ],
        )
        if _swap_ref_to_scripted_acti(plugin, rk, brew_acti, vmad.encode()):
            wired += 1

    return {'machines_wired': wired, 'coffee_item': str(coffee_item)}


def _make_vanilla_fridge_container(tx, load_order: LoadOrder, editor_id: str) -> FormKey | None:
    """Create a working openable Refrigerator `CONT` using vanilla `Fridge01`'s mesh (`Starfield.esm` only)."""
    cont_donor = defining(load_order, VANILLA_CONT_DONOR)
    fridge_stat = defining(load_order, VANILLA_FRIDGE_STAT)
    if cont_donor is None or fridge_stat is None:
        return None
    overrides: dict[str, bytes] = {'FULL': b'Refrigerator\0'}
    for sig in ('MODL', 'OBND'):
        sub = fridge_stat.node.get(sig)
        if sub is not None:
            overrides[sig] = bytes(sub.data)
    node = _clone_record_fields(
        tx, cont_donor, editor_id,
        overrides=overrides,
        drop={'CNTO', 'COCT', 'VMAD'},
    )
    return tx.plugin.codec.decode(node.form_id)


def _make_vanilla_galley_workbench(tx, load_order: LoadOrder, editor_id: str) -> FormKey | None:
    """Create a visible, directly clickable Cooking Station `FURN` (`WBDT=05` from `WorkbenchFood`)
    carrying vanilla `KitchenModACounterStove01`'s sleek stove mesh so activating the stove opens Cooking."""
    furn_donor = defining(load_order, VANILLA_WORKBENCH_FOOD)
    if furn_donor is None:
        furn_donor = defining(load_order, VANILLA_GALLEY_FURN)
    stove_stat = defining(load_order, VANILLA_STOVE_01)
    if furn_donor is None or stove_stat is None:
        return None
    overrides: dict[str, bytes] = {'FULL': b'Cooking Station\0'}
    for sig in ('MODL', 'OBND'):
        sub = stove_stat.node.get(sig)
        if sub is not None:
            overrides[sig] = bytes(sub.data)
    node = _clone_record_fields(tx, furn_donor, editor_id, overrides=overrides, drop={'VMAD'})
    return tx.plugin.codec.decode(node.form_id)


def _make_shipbuilder_activator(
    tx,
    load_order: LoadOrder,
    editor_id: str,
    landing_marker: FormKey,
) -> FormKey | None:
    """Clone `OutpostShipbuilderActivator` wired to `PFShipbuilderActivator.pex` + `landing_marker`
    so the surface landing pad's Shipbuilder console opens the full Ship Builder / Hangar menu."""
    donor = defining(load_order, VANILLA_SHIPBUILDER)
    if donor is None:
        return None
    plugin = tx.plugin
    vmad = script_vmad(
        'PFShipbuilderActivator',
        [
            Property('LandingMarker', OBJECT, ObjectRef(plugin.codec.encode(landing_marker))),
            Property('OutpostShipbuilderVendor', OBJECT, ObjectRef(plugin.codec.encode(VANILLA_SHIPBUILDER_VENDOR))),
            Property('OutpostShipbuilderMessage', OBJECT, ObjectRef(plugin.codec.encode(VANILLA_SHIPBUILDER_MSG))),
        ],
    )
    node = _clone_record_fields(
        tx, donor, editor_id,
        overrides={'VMAD': vmad.encode(), 'FULL': b'Shipbuilder Terminal\0'},
    )
    return plugin.codec.decode(node.form_id)


def _resolve_planet_ocean_params(load_order: LoadOrder, planet_view) -> tuple[FormKey, FormKey | None]:
    """Return `(biome_key, surface_parent_location_key_or_None)` for any ocean planet."""
    preset = OCEAN_PLANET_PRESETS.get((planet_view.editor_id or '').lower())
    if preset is not None:
        return preset['biome'], preset['surface_loc']
    biome = OCEAN_BIOME
    surface_loc = None
    for _, _, wk in pinned_worlds(planet_view):
        wv = defining(load_order, wk)
        if wv is None:
            continue
        bnam = wv.node.get('BNAM')
        if bnam and len(bnam.data) == 4:
            bk = wv.plugin.codec.decode(int.from_bytes(bnam.data, 'little'))
            bv = defining(load_order, bk)
            if bv is not None and bv.signature == 'BIOM':
                biome = bk
        xlcn = wv.node.get('XLCN')
        if xlcn and len(xlcn.data) == 4:
            lk = wv.plugin.codec.decode(int.from_bytes(xlcn.data, 'little'))
            lv = defining(load_order, lk)
            if lv is not None and lv.node.get('PNAM') is not None:
                surface_loc = lv.plugin.codec.decode(int.from_bytes(lv.node.get('PNAM').data[:4], 'little'))
        if surface_loc is not None:
            break
    return biome, surface_loc


# -- laterally extensible Classified Ads Mission Board + GalBank Closing Quest + Deed -------------

def _forced_ref_alias_fields(plugin, index: int, name: str, ref_key: FormKey, flags: int = 0x06) -> list[Subrecord]:
    return [
        Subrecord('ALST', struct.pack('<I', index)),
        Subrecord('ALID', name.encode('utf-8') + b'\0'),
        Subrecord('FNAM', struct.pack('<I', flags)),
        Subrecord('ALFG', struct.pack('<I', 0)),
        Subrecord('ALFR', struct.pack('<I', plugin.codec.encode(ref_key))),
        Subrecord('VTCK', struct.pack('<I', 0)),
        Subrecord('ALED', b''),
    ]


def _unique_actor_alias_fields(plugin, index: int, name: str, npc_key: FormKey, flags: int = 0x00) -> list[Subrecord]:
    """Reference alias filled by Unique Actor (`ALUA`, matching vanilla RAD05 / LandryHollifeld)."""
    return [
        Subrecord('ALST', struct.pack('<I', index)),
        Subrecord('ALID', name.encode('utf-8') + b'\0'),
        Subrecord('FNAM', struct.pack('<I', flags)),
        Subrecord('ALFG', struct.pack('<I', 0)),
        Subrecord('ALUA', struct.pack('<I', plugin.codec.encode(npc_key))),
        Subrecord('VTCK', struct.pack('<I', 0)),
        Subrecord('ALED', b''),
    ]


def build_classified_home_quest(
    tx,
    load_order: LoadOrder,
    overlay: OverlayResult,
    *,
    editor_prefix: str,
    home_name: str,
    planet_name: str,
    lat_deg: float,
    lon_deg: float,
    price: int,
    map_marker: FormKey,
    workshop_activator: FormKey | None = None,
    island: bool = False,
    place_city_boards: bool = True,
) -> dict:
    """Create a zero-master-dependency Classified Ads Mission Board listing, GalBank closing dialogue
    with Landry Hollifeld, readable Data Slate Property Deed (`BOOK`), and self-deduplicating
    `"Classified Ads"` kiosks in New Atlantis, Akila City, and Neon Core.
    """
    plugin = tx.plugin
    kind_label = 'Tropical Ocean Island Estate' if island else 'Submerged Oceanfront Residence'
    price_str = f'{price:,}'

    # 1. Readable Data Slate Deed (BOOK cloned from BE_KT04_DataSlate03b)
    book_donor = defining(load_order, DATA_SLATE_BOOK_DONOR)
    deed_text = (
        f'GALBANK REAL ESTATE ESCROW — OFFICIAL DEED OF OWNERSHIP\n\n'
        f'Property: {home_name}\n'
        f'Classification: {kind_label}\n'
        f'World: {planet_name}\n'
        f'Coordinates: {lat_deg:.2f} deg N, {lon_deg:.2f} deg E\n'
        f'Purchase Price Paid: {price_str} Credits\n'
        f'Closing Officer: Landry Hollifeld, GalBank New Atlantis\n\n'
        f'All surface landing rights, structural hab permits, and interior customization '
        f'privileges are hereby transferred in full to the bearer. Landing beacon telemetry '
        f'has been unlocked on your ship navigation computer.'
    )
    deed_node = _clone_record_fields(
        tx,
        book_donor,
        f'{editor_prefix}_DeedBOOK',
        overrides={
            'FULL': f'Property Deed: {home_name}\0'.encode('utf-8'),
            'DESC': (deed_text + '\0').encode('utf-8'),
            'DATA': struct.pack('<If', 0, 0.0),
        },
    )
    deed_key = plugin.codec.decode(deed_node.form_id)

    # 2. GalBank closing prompt, confirmation & insufficient funds messages
    msg_closing = build_message(
        tx,
        f'{editor_prefix}_ClosingPromptMESG',
        title='GalBank Real Estate Closing',
        text=(
            f'Landry Hollifeld slides a GalBank escrow slate across the counter.\n\n'
            f'"Everything is in order for {home_name} on {planet_name}. '
            f'Ready to transfer {price_str} Credits and claim your deed?"'
        ),
        buttons=(f'Purchase Deed ({price_str} Credits)', 'Not right now'),
    )
    msg_no_funds = build_message(
        tx,
        f'{editor_prefix}_NoFundsMESG',
        title='GalBank Escrow',
        text=f'You need {price_str} Credits to purchase the deed for {home_name}.',
        buttons=('OK',),
    )
    msg_purchased = build_message(
        tx,
        f'{editor_prefix}_PurchasedMESG',
        title='Property Deed Transferred',
        text=f'Congratulations! You now own {home_name}. Landing coordinates have been added to your star map.',
        buttons=('OK',),
    )

    # 3. Mission Board QUST (Start Game Enabled + Mission Board flag 0x00080001, LocTypePlayerHouse filter)
    qrec = tx.new_record('QUST', f'{editor_prefix}_BuyQUST')
    q_raw = plugin.codec.encode(qrec.form_key)
    q_props = [
        Property('Price', INT, int(price)),
        Property('Credits', OBJECT, ObjectRef(plugin.codec.encode(CREDITS_MISC))),
        Property('DeedBook', OBJECT, ObjectRef(plugin.codec.encode(deed_key))),
        Property('HomeMapMarker', OBJECT, ObjectRef(plugin.codec.encode(map_marker))),
        Property('HomeLocation', OBJECT, ObjectRef(plugin.codec.encode(overlay.location.form_key))),
        Property('BrokerAlias', OBJECT, ObjectRef(q_raw, alias=0)),
        Property('HomeMarkerAlias', OBJECT, ObjectRef(q_raw, alias=1)),
        Property('ClosingPromptMsg', OBJECT, ObjectRef(plugin.codec.encode(msg_closing.form_key))),
        Property('InsufficientFundsMsg', OBJECT, ObjectRef(plugin.codec.encode(msg_no_funds.form_key))),
        Property('PurchasedMsg', OBJECT, ObjectRef(plugin.codec.encode(msg_purchased.form_key))),
    ]
    if workshop_activator is not None:
        q_props.append(Property('HomeWorkshopActivator', OBJECT, ObjectRef(plugin.codec.encode(workshop_activator))))
    q_vmad = script_vmad('PFClassifiedHomeQuest', q_props)

    # Exact vanilla Starfield Mission Board QUST subrecord order (verified from MB_Bounty01Far):
    # EDID, VMAD, FULL, DNAM, QTYP, NEXT, stages (INDX/QSDT/QSRD), objectives (QOBJ..QSTA),
    # aliases (ANAM + ALST..ALED), Mission Board UI (QMTY, QMSU, QMDT/QMDP), keywords (KSIZ/KWDA).
    q_fields: list[Subrecord] = [
        qrec.node.fields[0],
        Subrecord('VMAD', q_vmad.encode()),
        Subrecord('FULL', f'Classified Ad: {home_name}\0'.encode('utf-8')),
        # DNAM: quest_flags = 0x00080001 (StartGameEnabled | MissionBoard), priority = 50
        Subrecord('DNAM', struct.pack('<IB7x', 0x00080001, 50)),
        Subrecord('QTYP', struct.pack('<I', plugin.codec.encode(QUEST_TYPE_MISSION))),
        Subrecord('NEXT', b''),
        # Mission Board stages: 5 Ready (INDX flag 0x0040), 10 Accepted (INDX flag 0x0008), 20 Paid, 100 Done, 200 Fail
        Subrecord('INDX', struct.pack('<HH', 5, 0x0040)),
        Subrecord('QSDT', b'\x00'),
        Subrecord('QSRD', struct.pack('<I', 0)),
        Subrecord('QSRD', b''),
        Subrecord('INDX', struct.pack('<HH', 10, 0x0008)),
        Subrecord('QSDT', b'\x00'),
        Subrecord('QSRD', struct.pack('<I', 0)),
        Subrecord('QSRD', b''),
        Subrecord('INDX', struct.pack('<HH', 20, 0x0000)),
        Subrecord('QSDT', b'\x00'),
        Subrecord('QSRD', struct.pack('<I', 0)),
        Subrecord('QSRD', b''),
        Subrecord('INDX', struct.pack('<HH', 100, 0x0000)),
        Subrecord('QSDT', b'\x01'),
        Subrecord('QSRD', struct.pack('<I', 0)),
        Subrecord('QSRD', b''),
        Subrecord('INDX', struct.pack('<HH', 200, 0x0000)),
        Subrecord('QSDT', b'\x02'),
        Subrecord('QSRD', struct.pack('<I', 0)),
        Subrecord('QSRD', b''),
        # Objectives
        Subrecord('QOBJ', struct.pack('<H', 10)),
        Subrecord('FNAM', struct.pack('<I', 0)),
        Subrecord('NNAM', f'Speak to Landry Hollifeld at GalBank in New Atlantis to buy {home_name} ({price_str} Credits)\0'.encode('utf-8')),
        Subrecord('QSTA', struct.pack('<iII', 0, 0, 0)),
        Subrecord('QOBJ', struct.pack('<H', 20)),
        Subrecord('FNAM', struct.pack('<I', 0)),
        Subrecord('NNAM', f'Travel to {home_name}\0'.encode('utf-8')),
        Subrecord('QSTA', struct.pack('<iII', 1, 0, 0)),
        # Aliases: 0 = Landry Hollifeld (Broker), 1 = Home MapMarker
        Subrecord('ANAM', struct.pack('<I', 2)),
    ]
    q_fields.extend(_unique_actor_alias_fields(plugin, 0, 'Broker', LANDRY_HOLLIFELD_NPC, flags=0x00))
    # Alias 1 (HomeMarker): 0x0802 = Optional (0x02) | Allow Disabled (0x0800), matching vanilla LC171 Dream Home!
    q_fields.extend(_forced_ref_alias_fields(plugin, 1, 'HomeMarker', map_marker, flags=0x0802))
    # Mission Board UI card fields + filter keywords (MUST come after aliases!)
    q_fields.extend([
        Subrecord('QMTY', struct.pack('<I', plugin.codec.encode(KW_MISSION_TYPE_BOUNTY))),
        Subrecord('QMSU', (
            f'FOR SALE: {home_name} ({kind_label}) on {planet_name}. '
            f'Visit Landry Hollifeld at GalBank in New Atlantis to pay {price_str} Credits and claim the deed.\0'
        ).encode('utf-8')),
        Subrecord('QMDT', b'Property:\0'),
        Subrecord('QMDP', f'{home_name} ({planet_name})\0'.encode('utf-8')),
        Subrecord('QMDT', b'Asking Price:\0'),
        Subrecord('QMDP', f'{price_str} Credits\0'.encode('utf-8')),
        Subrecord('QMDT', b'Closing Agent:\0'),
        Subrecord('QMDP', b'Landry Hollifeld, GalBank (New Atlantis)\0'),
        Subrecord('KSIZ', struct.pack('<I', 2)),
        Subrecord('KWDA', struct.pack(
            '<II',
            plugin.codec.encode(KW_MISSION_TYPE_BOUNTY),
            plugin.codec.encode(KW_LOC_PLAYER_HOUSE),
        )),
    ])
    qrec.node.fields = q_fields

    # 4. GalBank Closing Greeting (Starfield HELO DIAL, priority 80 > vanilla 50, conditioned on Landry & Stage 10)
    # Paired with BrokerAlias.OnActivate in PFClassifiedHomeQuest so speaking to Landry ALWAYS pops ClosingPromptMsg!
    landry_raw = plugin.codec.encode(LANDRY_HOLLIFELD_NPC)
    base_conds = [
        Condition(FN_GET_IS_ID, param1=landry_raw, value=1.0, op='=='),
        Condition(FN_GET_STAGE, param1=q_raw, value=10.0, op='=='),
    ]
    buy_frag = info_fragment_vmad('PFClassifiedBuyFrag', end='Fragment_End')
    dial, infos = build_topic(
        tx,
        f'{editor_prefix}_BuyDIAL',
        qrec,
        [
            InfoSpec(
                editor_id=f'{editor_prefix}_BuyGreetingINFO',
                text=(
                    f"Ah, you're here about the {home_name} listing! "
                    f"GalBank holds the title in escrow—let's review the closing terms."
                ),
                conditions=base_conds,
                vmad=buy_frag,
                enam_flags=0x0000,
                response_seconds=4.5,
            ),
        ],
        priority=80.0,
        data=b'\x00\x07\x7d\x00',
        subtype=b'HELO',
    )

    # 5. Deduplicated "Classified Ads" Mission Board Kiosks in major cities
    board_refs: list[dict] = []
    board_acti_key = None
    if place_city_boards:
        mb_donor = defining(load_order, MISSION_BOARD_ACTI_DONOR)
        if mb_donor is not None:
            board_vmad = script_vmad(
                'PFClassifiedBoard',
                [
                    Property('FilterKeyword', OBJECT, ObjectRef(plugin.codec.encode(KW_LOC_PLAYER_HOUSE))),
                    Property('OwnHomeQuest', OBJECT, ObjectRef(plugin.codec.encode(qrec.form_key))),
                    Property('FactionID', INT, -1),
                ],
            )
            kw_raw = struct.pack('<I', plugin.codec.encode(KW_LOC_PLAYER_HOUSE))
            board_node = _clone_record_fields(
                tx,
                mb_donor,
                f'{editor_prefix}_ClassifiedBoardACTI',
                overrides={
                    'VMAD': board_vmad.encode(),
                    'FULL': b'Classified Ads\0',
                    'KSIZ': struct.pack('<I', 1),
                    'KWDA': kw_raw,
                },
            )
            board_acti_key = plugin.codec.decode(board_node.form_id)
            for spot_name, cell_key, pos, rz, _is_ext in CLASSIFIED_BOARD_SPOTS:
                cell_view = defining(load_order, cell_key)
                if cell_view is None:
                    continue
                cell_node = plugin.get(cell_key)
                if cell_node is None:
                    cell_node = tx.override(cell_view, load_order=load_order).node
                # Place as a normal temporary REFR in the target cell (same as vanilla MissionBoardConsoles;
                # zero persistent-cell conflicts with other city mods, and receives OnLoad/OnActivate cleanly!).
                tgroup = cell_children_group(plugin, cell_node, 9)
                rk = tx.allocator.allocate()
                rfields = [
                    Subrecord('NAME', plugin.codec.encode(board_acti_key).to_bytes(4, 'little')),
                    Subrecord('DATA', struct.pack('<6f', *pos, 0.0, 0.0, rz)),
                ]
                tgroup.append(RecordNode.new(plugin.spec, 'REFR', plugin.codec.encode(rk), rfields, 0x0,
                                             plugin.adapter.header_tail()))
                board_refs.append({'city': spot_name, 'cell': str(cell_key), 'ref': str(rk)})

    return {
        'quest': str(qrec.form_key),
        'dialogue_topic': str(dial.form_key),
        'dialogue_infos': [str(i.form_key) for i in infos],
        'deed_book': str(deed_key),
        'price': price,
        'classified_board_acti': str(board_acti_key) if board_acti_key else None,
        'city_boards_placed': board_refs,
    }


# -- main underwater / ocean-island outpost builder -----------------------------------------------

@dataclass
class UnderwaterConfig:
    planet: str = DEFAULT_PLANET
    editor_id: str = 'PorrimaUnderwaterHome'
    name: str = 'Porrima Underwater Home'
    lat: float | None = None
    lon: float | None = None
    seamount_z: float | None = None
    deck_z: float | None = None
    pad_z: float | None = None
    waterline_z: float | None = None
    island: bool = False
    vanilla_only: bool = False
    replace_kitchen_and_bath: bool = True
    keep_masters: tuple[str, ...] = ()
    bundle_plugins: tuple[str, ...] | str | None = None
    include_loose: bool = False
    home: bool = True
    rooms_terminal: bool = True
    bathroom: bool = True
    coffee: bool = True
    navmesh: bool = True
    galbank_price: int = 125000
    place_city_boards: bool = True
    btd_template_path: str = PARADISO_BTD


@dataclass
class UnderwaterBuild:
    overlay: OverlayResult
    terrain: BtdFile
    home: HomeWorkshop | None = None
    rooms: list[HabRoom] = field(default_factory=list)
    scripts: dict[str, bytes] = field(default_factory=dict)
    bundled: BundleResult | None = None
    report: dict = field(default_factory=dict)

    def assets_to_pack(self) -> dict[str, bytes]:
        out = {self.overlay.terrain_path: self.terrain.to_bytes()}
        if self.bundled is not None:
            out.update(self.bundled.assets)
        out.update(self.scripts)
        return out


def _is_wild_clutter(p) -> bool:
    ed = (p.view.editor_id or '').lower()
    if any(ed.startswith(pref) for pref in WILD_EXCLUDE_PREFIXES):
        return True
    return p.view.signature == 'FLOR'


def _shift_transform(t: Transform, dx: float, dy: float, dz: float) -> Transform:
    x, y, z = t.position
    return Transform((x + dx, y + dy, z + dz), t.rotation, t.scale, t.convention)


def _detect_outpost_geometry(refs: list) -> dict:
    main_pad = None
    for p in refs:
        ed = (p.view.editor_id or '').lower()
        if ('landingpadtopfixed' in ed or 'landingpad01_shipbuilder_static' in ed
                or ed == 'outpostpi_landingpad01'):
            main_pad = p
            break

    hab_pts: list[tuple[float, float]] = []
    hab_zs: list[float] = []
    for p in refs:
        ed = (p.view.editor_id or '').lower()
        if any(k in ed for k in (
            'eyehab_midpart', 'ophextpod', 'opsextpod', 'opiextpod', 'opmextpod',
            'opishellhab_opihall', 'airlock', 'outpost_opk_', 'outpostpi_opk_',
        )):
            hab_pts.append(p.placed.position[:2])
            hab_zs.append(p.placed.position[2])

    all_zs = [p.placed.position[2] for p in refs]
    deck_z_orig = statistics.median(hab_zs) if hab_zs else (statistics.median(all_zs) if all_zs else 0.0)

    if main_pad is None:
        # POI fallback: compute pad offset cleanly beside the structure footprint!
        xs = [p.placed.position[0] for p in refs] or [0.0]
        ys = [p.placed.position[1] for p in refs] or [0.0]
        pad_x = max(xs) + 34.0
        pad_y = 0.5 * (min(ys) + max(ys))
        return {
            'main_pad': None,
            'synthesized_pad': True,
            'pad_xy': (pad_x, pad_y),
            'pad_z_orig': deck_z_orig,
            'pad_rot': (0.0, 0.0, 0.0),
            'found_base': VANILLA_PAD_FOUND,
            'found_ed': 'outpostpi_landingpadfoundation01',
            'found_step': 2.0,
            'found_top_offset': 1.0,
            'deck_z_orig': deck_z_orig,
            'main_lm': None,
            'shipbuilder': None,
        }

    pad_x, pad_y, pad_z_orig = main_pad.placed.position
    pad_rot = main_pad.placed.rotation
    pad_founds = []
    for p in refs:
        ed = (p.view.editor_id or '').lower()
        x, y, _ = p.placed.position
        if 'landingpadfoundation' in ed or 'landingpad01_shipbuilder_foundation' in ed:
            if math.hypot(x - pad_x, y - pad_y) < 5.0:
                pad_founds.append(p)
    pad_founds.sort(key=lambda r: -r.placed.position[2])
    found_base = pad_founds[0].base if pad_founds else VANILLA_PAD_FOUND
    found_ed = (pad_founds[0].view.editor_id or '').lower() if pad_founds else ''
    if len(pad_founds) >= 2:
        found_step = abs(pad_founds[0].placed.position[2] - pad_founds[1].placed.position[2])
        found_top_offset = pad_z_orig - pad_founds[0].placed.position[2]
    else:
        found_step = 2.0
        found_top_offset = 1.0

    main_lm = None
    best_lm_d = 1e9
    shipbuilder = None
    best_sb_d = 1e9
    for p in refs:
        ed = (p.view.editor_id or '').lower()
        d = math.hypot(p.placed.position[0] - pad_x, p.placed.position[1] - pad_y)
        if ed.startswith('shiplandingmarker') and d < 12.0 and d < best_lm_d:
            main_lm = p
            best_lm_d = d
        if ed == 'outpostshipbuilderactivator' and d < 55.0 and d < best_sb_d:
            shipbuilder = p
            best_sb_d = d

    return {
        'main_pad': main_pad,
        'synthesized_pad': False,
        'pad_xy': (pad_x, pad_y),
        'pad_z_orig': pad_z_orig,
        'pad_rot': pad_rot,
        'found_base': found_base,
        'found_ed': found_ed,
        'found_step': found_step,
        'found_top_offset': found_top_offset,
        'deck_z_orig': deck_z_orig,
        'main_lm': main_lm,
        'shipbuilder': shipbuilder,
    }


def _choose_entrance_wall_mounts(
    placed_refs: list[tuple[FormKey, str, str, Transform]],
    rooms: list[HabRoom],
    eff_deck_z: float,
) -> tuple[Transform, Transform]:
    """Return `(terminal_transform, workshop_activator_transform)` mounted flush side-by-side on a
    guaranteed-free interior wall right inside the main Airlock entrance (or `rooms[0]` wall fallback).

    Both `TerminalActivatorA01.nif` (`z=[1.05..1.50]`, back `+Y`, front `-Y`) and
    `OutpostPlayerHouseActivator` (`GenericLever01.nif`, `z=[-0.19..0.19]`, back `+Y`, front `-Y`)
    share the exact same wall-facing orientation!
    """
    airlocks: list[Transform] = []
    for _, _, edid, tr in placed_refs:
        el = (edid or '').lower()
        if el in ('genairlock_intexsm01', 'outpostpi_genairlock01'):
            airlocks.append(tr)
    if airlocks:
        # Prefer the main upper-deck airlock (closest to eff_deck_z, highest Z tie-breaker)
        airlock_tr = min(airlocks, key=lambda t: (abs(t.position[2] - eff_deck_z), -t.position[2]))
        # GenAirlock_IntExSm01 inner side walls sit at local y = +/-1.58 m (outer shell +/-1.95 m);
        # mounting at y = +1.55 m tucks the back plate flush into the wall trim with the full screen/lever clear.
        term_tr = airlock_tr.compose(Transform((0.35, 1.55, 0.0), (0.0, 0.0, 0.0), 1.0))
        house_tr = airlock_tr.compose(Transform((-0.55, 1.55, 1.32), (0.0, 0.0, 0.0), 1.0))
        return term_tr, house_tr

    if rooms:
        r0 = rooms[0]
        wall_y = r0.center[1] + max(1.2, r0.half_extents[1] - 0.15)
        floor_z = r0.center[2] - r0.half_extents[2]
        if abs(floor_z - eff_deck_z) > 2.5:
            floor_z = eff_deck_z
        return (
            Transform((r0.center[0] + 0.45, wall_y, floor_z), (0.0, 0.0, 0.0), 1.0),
            Transform((r0.center[0] - 0.45, wall_y, floor_z + 1.32), (0.0, 0.0, 0.0), 1.0),
        )

    return (
        Transform((0.45, 1.55, eff_deck_z), (0.0, 0.0, 0.0), 1.0),
        Transform((-0.45, 1.55, eff_deck_z + 1.32), (0.0, 0.0, 0.0), 1.0),
    )


def _extend_landing_pad_stairs(
    by_cell: dict,
    overlay: OverlayResult,
    geom: dict,
    pad_x: float,
    pad_y: float,
    eff_pad_z: float,
    eff_seamount_z: float,
) -> int:
    """Extend the vanilla landing pad's lower catwalk stairs (`OutpostPI_LandingPadTopFixed01`) cleanly
    downward through the ocean surface onto the seamount floor so they never end mid-air over water.

    Inside `OutpostPI_LandingPadTopFixed01`, the lowest existing stair (`CatIndWalkSmStairA_Lg01` at
    local `(3.01, -50.83, -1.24), rz=pi`) ends at `(3.01, -48.83, -1.24)`. Placing a 2m x 2m open
    landing (`CatIndWalkSm4WayA01`) at `(3.01, -47.83, -1.24)` stays outside the `-45.81 m` foundation
    rim and turns 90 deg along `+X` (`rz = 3*pi/2`, verified from Bethesda's upper stair in the same
    packin), stepping down in 4 m / 2 m flights straight onto `eff_seamount_z`.
    """
    main_pad = geom.get('main_pad')
    is_vanilla_pad = geom.get('synthesized_pad') or (
        main_pad is not None and 'landingpadtopfixed' in (main_pad.view.editor_id or '').lower()
    )
    if not is_vanilla_pad:
        return 0

    existing_bottom_local_z = -1.24
    if eff_pad_z + existing_bottom_local_z <= eff_seamount_z + 0.5:
        return 0

    pad_tr = Transform((pad_x, pad_y, eff_pad_z), geom['pad_rot'], 1.0)
    pieces: list[tuple[str, FormKey, str, Transform]] = []

    # 1. Open 2m x 2m landing platform at the foot of the existing stair
    landing_local = Transform((3.01, -47.83, existing_bottom_local_z), (0.0, 0.0, 0.0), 1.0)
    pieces.append(('pad_stair_landing', CAT_WALK_4WAY, 'CatIndWalkSm4WayA01', pad_tr.compose(landing_local)))

    # 2. Continuous stair flights descending along pad-local +X (rz = 3*pi/2) down into seamount floor
    cur_x = 4.01   # +1.0 m right edge of landing at x=3.01
    cur_z = existing_bottom_local_z
    stair_rz = 1.5 * math.pi  # 4.712389: verified to descend along +X in Starfield clockwise yaw!
    flight = 0
    while eff_pad_z + cur_z > eff_seamount_z + 0.2 and flight < 10:
        rem = (eff_pad_z + cur_z) - eff_seamount_z
        if rem > 2.2:
            # 4 m run x 4 m drop; use ground-footed LgBot01 on the final touching flight
            is_last = (rem <= 4.5)
            base_k = CAT_STAIR_LG_BOT if is_last else CAT_STAIR_LG
            ed_lbl = 'CatIndWalkSmStairA_LgBot01' if is_last else 'CatIndWalkSmStairA_Lg01'
            local_tr = Transform((cur_x + 2.0, -47.83, cur_z - 4.0), (0.0, 0.0, stair_rz), 1.0)
            pieces.append((f'pad_stair_f{flight}', base_k, ed_lbl, pad_tr.compose(local_tr)))
            cur_x += 4.0
            cur_z -= 4.0
        else:
            # 2 m run x 2 m drop ground-footed stair finishing cleanly into the seabed
            local_tr = Transform((cur_x + 1.0, -47.83, cur_z - 2.0), (0.0, 0.0, stair_rz), 1.0)
            pieces.append((f'pad_stair_f{flight}', CAT_STAIR_MED_BOT, 'CatIndWalkSmStairA_MedBot01', pad_tr.compose(local_tr)))
            cur_x += 2.0
            cur_z -= 2.0
            flight += 1
            break
        flight += 1

    placed = 0
    for nid, bkey, ed_lbl, wtr in pieces:
        gx, gy = math.floor(wtr.position[0] / 100.0), math.floor(wtr.position[1] / 100.0)
        if (gx, gy) in overlay.cells:
            by_cell.setdefault((gx, gy), []).append((nid, bkey, 'STAT', ed_lbl, wtr, False))
            placed += 1
    return placed


def _collect_navmesh_bridges(
    placed_summary: list[tuple[FormKey, str, str, Transform]],
    volume_sources: list[tuple[FormKey, str, Transform]],
    vol_index: SealedVolumeIndex,
    pad_geom: dict,
    pad_x: float,
    pad_y: float,
    eff_pad_z: float,
    eff_seamount_z: float,
) -> list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]]:
    """Generate walkable floor strips bridging every Airlock, Walkway/Hallway, Hab-to-Hab Doorway,
    and extended Landing Pad Stair so NPC companions navigate smoothly across the entire outpost."""
    tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]] = []

    # 1. Airlocks & Walkways (exact local floor bounds!)
    hab_floor_zs: list[float] = []
    for _, _, edid, tr in placed_summary:
        el = (edid or '').lower()
        if any(k in el for k in ('midrnd01', 'midhex01', 'smmid01')):
            hab_floor_zs.append(tr.position[2])
        if el in ('genairlock_intexsm01', 'outpostpi_genairlock01'):
            # Airlock floor cleanly inside the chamber (no overlap with hab floor so bridge quads stay CCW!)
            tris.extend(make_quad_strip_triangles(tr, -1.85, 1.85, -1.10, 1.10, 0.0, step=1.4, height=2.5))
        elif el == 'opiextpodsmwalkwayexsm01':
            # Walkway floor cleanly inside [0.15..2.85] (no overlap with adjacent doorway/walkway strips!)
            tris.extend(make_quad_strip_triangles(tr, -1.05, 1.05, 0.15, 2.85, 0.0, step=1.4, height=2.5))

    # 2. Hab-to-hab doorway connectors (from narrow sealed volumes emitted by wall doorway STATs/PKINs)
    seen_conn: list[tuple[float, float, float]] = []
    for base_key, edid, hab_tr in volume_sources:
        vols = vol_index.volumes_for(base_key)
        if not vols:
            continue
        for vt in vols:
            if not vt.is_sealed:
                continue
            hx, hy, _ = vt.half_extents
            src_low = (vt.source_edid or edid or '').lower()
            if 'airlock' in src_low or min(hx, hy) >= 2.2:
                continue
            wtr = hab_tr.compose(vt.local_transform)
            wx, wy, wz = wtr.position
            if any(math.hypot(wx - sx, wy - sy) < 0.6 and abs(wz - sz) < 0.6 for sx, sy, sz in seen_conn):
                continue
            seen_conn.append((wx, wy, wz))
            # Snap floor_z to nearby hab floor Z (within 0.6 m) so threshold sits flush with hab navmesh!
            est_z = wz - 1.55
            floor_z = est_z
            if hab_floor_zs:
                nearest_z = min(hab_floor_zs, key=lambda hz: abs(hz - est_z))
                if abs(nearest_z - est_z) <= 0.65:
                    floor_z = nearest_z
            floor_tr = Transform((wx, wy, floor_z), wtr.rotation, 1.0)
            w_half = max(0.85, min(1.10, hx - 0.30))
            l_half = max(0.65, hy - 0.30)
            tris.extend(make_quad_strip_triangles(floor_tr, -w_half, w_half, -l_half, l_half, 0.0, step=1.4, height=2.5))

    # 3. Extended Landing Pad Stairs (matching _extend_landing_pad_stairs exact local coords!)
    main_pad = pad_geom.get('main_pad')
    is_vanilla_pad = pad_geom.get('synthesized_pad') or (
        main_pad is not None and 'landingpadtopfixed' in (main_pad.view.editor_id or '').lower()
    )
    if is_vanilla_pad and eff_pad_z - 1.24 > eff_seamount_z + 0.5:
        pad_tr = Transform((pad_x, pad_y, eff_pad_z), pad_geom['pad_rot'], 1.0)
        z_land = -1.24
        # Corner landing at (3.01, -47.83, -1.24) connecting to pad's authored bottom stair at y=-48.83
        tris.extend(make_quad_strip_triangles(
            pad_tr, 2.15, 4.01, -49.00, -46.95, z_land, step=1.5, height=FLT_MAX,
        ))
        cur_x = 4.01
        cur_z = z_land
        flight = 0
        while eff_pad_z + cur_z > eff_seamount_z + 0.2 and flight < 10:
            rem = (eff_pad_z + cur_z) - eff_seamount_z
            if rem > 2.2:
                tris.extend(make_quad_strip_triangles(
                    pad_tr, cur_x, cur_x + 4.0, -48.65, -47.00, cur_z, cur_z - 4.0,
                    step=1.5, height=FLT_MAX, slope_axis='x',
                ))
                cur_x += 4.0
                cur_z -= 4.0
            else:
                tris.extend(make_quad_strip_triangles(
                    pad_tr, cur_x, cur_x + 2.0, -48.65, -47.00, cur_z, cur_z - 2.0,
                    step=1.5, height=FLT_MAX, slope_axis='x',
                ))
                break
            flight += 1

    return tris


_NON_OBSTACLE_FRAGMENTS = (
    'rug', 'carpet', 'mat', 'poster', 'sign', 'frame', 'picture', 'decal', 'lamp',
    'light', 'wall', 'clock', 'curtain', 'blind', 'marker', 'trigger', 'volume',
    'door', 'hatch', 'panel', 'switch', 'pad', 'stair', 'walkway', 'hallway',
)


def _collect_navmesh_obstacles(
    plugin,
    load_order: LoadOrder,
    placed_summary: list[tuple[FormKey, str, str, Transform]],
    eff_deck_z: float,
) -> list[NavObstacle]:
    """Collect oriented bounding boxes of substantial floor-standing interior furniture
    (chairs, tables, beds, workbenches, counters, fridges, planters) so companions path cleanly
    around them instead of bumping into furniture."""
    obstacles: list[NavObstacle] = []
    obnd_cache: dict[FormKey, tuple[float, float, float, float, float, float] | None] = {}
    for rk, sig, edid, tr in placed_summary:
        if sig not in ('FURN', 'CONT', 'STAT', 'MSTT', 'ACTI', 'PKIN', 'TERM'):
            continue
        el = (edid or '').lower()
        if any(frag in el for frag in STRUCTURAL_FRAGMENTS):
            continue
        if any(frag in el for frag in _NON_OBSTACLE_FRAGMENTS):
            continue
        if not (eff_deck_z - 4.5 <= tr.position[2] <= eff_deck_z + 5.5):
            continue
        rnode = plugin.get(rk)
        if rnode is None or (rnode.flags & 0x800):
            continue
        nm = rnode.get('NAME')
        if nm is None or len(nm.data) < 4:
            continue
        bkey = plugin.codec.decode(int.from_bytes(nm.data[:4], 'little'))
        if bkey not in obnd_cache:
            bv = load_order.resolve(bkey)
            ob = bv.node.get('OBND') if bv is not None else None
            if ob is not None and len(ob.data) >= 24:
                obnd_cache[bkey] = struct.unpack_from('<6f', ob.data)
            else:
                obnd_cache[bkey] = None
        bounds = obnd_cache[bkey]
        if bounds is None:
            continue
        x0, y0, z0, x1, y1, z1 = bounds
        sx, sy, sz = x1 - x0, y1 - y0, z1 - z0
        if sz < 0.45 or max(sx, sy) < 0.50 or min(sx, sy) < 0.30 or max(sx, sy) > 4.5 or sz > 4.0:
            continue
        if z0 > 0.7 or z1 < 0.35:
            continue
        obstacles.append(NavObstacle(tr, x0, x1, y0, y1, z0, z1))
    return obstacles


def _add_exterior_home_workshop(
    tx,
    overlay: OverlayResult,
    center_xy: tuple[float, float],
    deck_z: float,
    half_xy: tuple[float, float],
    *,
    activator_transform: Transform | None = None,
    enabled: bool = True,
) -> HomeWorkshop:
    plugin = tx.plugin
    pcell = plugin.get(overlay.persistent_cell)
    cx, cy = center_xy

    def link(kw: FormKey, target: FormKey) -> Subrecord:
        return Subrecord('XLKR', plugin.codec.encode(kw).to_bytes(4, 'little')
                         + plugin.codec.encode(target).to_bytes(4, 'little'))

    act_pos = activator_transform.position if activator_transform is not None else (cx, cy, deck_z + 1.32)
    act_rot = activator_transform.rotation if activator_transform is not None else (0.0, 0.0, 0.0)
    act_flags = 0x400 | (0 if enabled else 0x800)
    activator = _add_persistent_ref(tx, pcell, HOUSE_ACTIVATOR, act_pos, act_rot, flags=act_flags)
    power = _add_persistent_ref(
        tx, pcell, POWER_MARKER, (cx, cy + 1.5, deck_z + 0.6), flags=0x400,
        extra=[link(KW_WORKSHOP_ITEM, activator)],
    )
    xprm = struct.pack('<3f3ffI', half_xy[0], half_xy[1], 35.0, 0.6157, 0.2706, 0.7294, 0.3, 1)
    box = _add_persistent_ref(
        tx, pcell, EMPTY_TRIGGER, (cx, cy, deck_z + 10.0), flags=0x400,
        extra=[Subrecord('XPRM', xprm), link(KW_LINKED_PRIMITIVE, activator)],
    )
    # Also wire activator -> build-area primitive (matching CityNeonTradeTowerPlayerHousing!)
    _attach_xlkr(plugin, activator, KW_LINKED_PRIMITIVE, box)
    return HomeWorkshop(activator, power, [box])


def _scatter_island_flora(tx, load_order: LoadOrder, overlay: OverlayResult, terrain: BtdFile,
                          plateau_r: float, waterline_z: float) -> int:
    """Place a ring of vanilla tropical trees & coastal rocks on the island beaches/hills outside the outpost."""
    plugin = tx.plugin
    candidates = []
    for ed in ('TreePalmTropical01', 'TreePalmTropical02', 'TreePalmCoastal01', 'RockCoastMed01', 'RockCoastSm01'):
        found = load_order.find_editor_id(ed)
        if found:
            candidates.append(found[0].form_key)
    if not candidates:
        return 0
    ox, oy = origin_cell(terrain.cells[0])
    hf = terrain.heightfield((ox, oy))
    placed = 0
    for i in range(36):
        ang = i * (2.0 * math.pi / 36.0) + 0.17 * math.sin(i * 2.3)
        rad = plateau_r + 12.0 + (i % 5) * 9.0
        x, y = rad * math.cos(ang), rad * math.sin(ang)
        z = hf.at(x, y)
        if z < waterline_z + 0.6:
            continue
        gx, gy = math.floor(x / 100.0), math.floor(y / 100.0)
        cell_key = overlay.cells.get((gx, gy))
        if cell_key is None:
            continue
        base_key = candidates[i % len(candidates)]
        cell_node = plugin.get(cell_key)
        group = cell_children_group(plugin, cell_node, 9)
        rk = tx.allocator.allocate()
        sc = 0.85 + 0.35 * ((i * 7) % 10) / 10.0
        fields = [
            Subrecord('NAME', plugin.codec.encode(base_key).to_bytes(4, 'little')),
            Subrecord('XSCL', struct.pack('<f', sc)),
            Subrecord('DATA', struct.pack('<6f', x, y, z - 0.15, 0.0, 0.0, (i * 1.1) % (2.0 * math.pi))),
        ]
        group.append(RecordNode.new(plugin.spec, 'REFR', plugin.codec.encode(rk), fields, 0x0,
                                    plugin.adapter.header_tail()))
        placed += 1
    return placed


def build_underwater_home(
    tx,
    load_order: LoadOrder,
    capture,
    config: UnderwaterConfig,
    assets,
    lock_dir: Path | str,
    *,
    volume_index: SealedVolumeIndex | None = None,
) -> UnderwaterBuild:
    """Build a complete underwater lair or tropical ocean island player home inside `tx`."""
    plugin = tx.plugin
    lock_dir = Path(lock_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)

    planet = defining(load_order, load_order.find_editor_id(config.planet)[0].form_key)
    preset = OCEAN_PLANET_PRESETS.get(config.planet.lower(), OCEAN_PLANET_PRESETS['porrimaiiplanetdata'])
    eff_lat = config.lat if config.lat is not None else preset['lat']
    eff_lon = config.lon if config.lon is not None else preset['lon']
    eff_waterline = config.waterline_z if config.waterline_z is not None else preset['waterline_z']
    base_seamount_z = config.seamount_z if config.seamount_z is not None else preset['seamount_z']
    base_deck_z = config.deck_z if config.deck_z is not None else preset['deck_z']
    base_pad_z = config.pad_z if config.pad_z is not None else preset['pad_z']

    ocean_biome, planet_surface_loc = _resolve_planet_ocean_params(load_order, planet)
    look = template_for_planet(load_order, planet)
    template = OverlayTemplate.from_world(load_order, APOLLO_WORLD)
    plan = plan_outpost(capture, load_order, cells=4, rules=Rules(include_ships=False))

    inb = [p for p in plan.refs if -200.0 <= p.placed.position[0] < 200.0 and -200.0 <= p.placed.position[1] < 200.0]

    # Classify non-vanilla refs:
    # 1. Working vanilla kitchen/bath substitutes (galley, stove, sink, fridge, counters, watercooler, shower)
    # 2. Explicitly kept master plugins (e.g. Star_Radio.esm, ScreenSFSE.esm)
    # 3. Standalone-bundled plugins (`bundle_plugins`: deep-copied into ESM + packed into BA2)
    # 4. Dropped when `vanilla_only=True`
    keep_set = {m.lower() for m in config.keep_masters}
    bundle_set = _resolve_bundle_plugins(load_order, config.bundle_plugins) - keep_set - {'starfield.esm'}
    vanilla_dropped: dict[str, int] = {}
    substituted_counts: dict[str, int] = {}
    fridge_placeholder_key = FormKey(SF, 0x0002F477)  # remapped to our working Refrigerator CONT after masters!
    fridge_node_ids: set[str] = set()
    galley_node_ids: set[str] = set()

    if config.replace_kitchen_and_bath or config.vanilla_only:
        from copy import copy
        filtered = []
        for p in inb:
            if p.base.plugin == 'starfield.esm':
                filtered.append(p)
                continue
            ed_low = (p.view.editor_id or '').lower()
            # Step 1: check working vanilla kitchen/bath substitutes (skip if plugin is explicitly kept!)
            if config.replace_kitchen_and_bath and p.base.plugin not in keep_set:
                sub_target = next((tgt for frag, tgt in MODDED_VANILLA_SUBSTITUTES if frag in ed_low), None)
                if sub_target == 'DROP':
                    substituted_counts['dropped_modded_subparts'] = (
                        substituted_counts.get('dropped_modded_subparts', 0) + 1
                    )
                    continue
                if sub_target == 'GALLEY_FURN':
                    sview = defining(load_order, VANILLA_STOVE_01)
                    if sview is not None:
                        sub_p = copy(p)
                        sub_p.base = VANILLA_STOVE_01
                        sub_p.view = sview
                        galley_node_ids.add(sub_p.node_id)
                        filtered.append(sub_p)
                        substituted_counts['working_cooking_galley_stove'] = (
                            substituted_counts.get('working_cooking_galley_stove', 0) + 1
                        )
                        continue
                if sub_target == 'FRIDGE_CONT':
                    fview = defining(load_order, VANILLA_FRIDGE_STAT)
                    if fview is not None:
                        sub_p = copy(p)
                        sub_p.base = fridge_placeholder_key
                        sub_p.view = fview
                        fridge_node_ids.add(sub_p.node_id)
                        filtered.append(sub_p)
                        substituted_counts['working_vanilla_refrigerator'] = (
                            substituted_counts.get('working_vanilla_refrigerator', 0) + 1
                        )
                        continue
                elif isinstance(sub_target, FormKey):
                    tview = defining(load_order, sub_target)
                    if tview is not None:
                        sub_p = copy(p)
                        sub_p.base = sub_target
                        sub_p.view = tview
                        filtered.append(sub_p)
                        lbl = tview.editor_id or str(sub_target)
                        substituted_counts[lbl] = substituted_counts.get(lbl, 0) + 1
                        continue

            # Step 2: keep if explicitly allowed master OR slated for standalone bundling OR non-vanilla-only
            if (not config.vanilla_only) or (p.base.plugin in keep_set) or (p.base.plugin in bundle_set):
                filtered.append(p)
            else:
                key_label = f'{p.base.plugin}:{p.view.editor_id or p.base}'
                vanilla_dropped[key_label] = vanilla_dropped.get(key_label, 0) + 1
        inb = filtered

    # Optional standalone bundling for `bundle_plugins` (deep-copy records + collect NIF/MAT/DDS/WEM assets!)
    transplant_plans = []
    bundle_result: BundleResult | None = None
    b_assets = None
    if bundle_set:
        from ...assets.index import AssetIndex
        from .assets import RULES
        if hasattr(assets, 'data_dir'):
            bundled_names = [p.name for p in load_order.plugins if p.name.lower() in bundle_set]
            b_assets = AssetIndex(assets.data_dir, RULES, bundled_names, include_loose=config.include_loose)
        else:
            b_assets = assets
        inb, transplant_plans, bundle_result = _prepare_bundled_refs(
            load_order, inb, bundle_set,
            expand_bundled_packins=True,
            asset_index=b_assets,
        )
        # If vanilla_only is ALSO set, drop any uncopyable blocking refs rather than pulling in extra masters
        if config.vanilla_only and bundle_result.kept_as_master:
            blocked = set(bundle_result.kept_as_master.keys())
            kept_inb = []
            for p in inb:
                if p.base in blocked:
                    key_label = f'{p.base.plugin}:{p.view.editor_id or p.base} (not bundleable)'
                    vanilla_dropped[key_label] = vanilla_dropped.get(key_label, 0) + 1
                else:
                    kept_inb.append(p)
            inb = kept_inb

    geom = _detect_outpost_geometry(inb)
    pad_x_orig, pad_y_orig = geom['pad_xy']
    pad_z_orig = geom['pad_z_orig']
    deck_z_orig = geom['deck_z_orig']

    core_pts = [
        p.placed.position[:2] for p in inb
        if any(k in (p.view.editor_id or '').lower() for k in (
            'eyehab', 'ophextpod', 'opsextpod', 'opiextpod', 'opmextpod',
            'opishellhab', 'landingpad', 'cargolink', 'airlock', 'outpost_opk_', 'outpostpi_opk_',
        ))
    ] or [p.placed.position[:2] for p in inb] or [(0.0, 0.0)]

    core_box = (
        min(pt[0] for pt in core_pts) - 18.0,
        min(pt[1] for pt in core_pts) - 18.0,
        max(pt[0] for pt in core_pts) + 18.0,
        max(pt[1] for pt in core_pts) + 18.0,
    )
    shift_x = -0.5 * (core_box[0] + core_box[2])
    shift_y = -0.5 * (core_box[1] + core_box[3])
    max_r = max(math.hypot(pt[0] + shift_x, pt[1] + shift_y) for pt in core_pts)

    # Island mode raises the summit and deck above waterline; underwater mode places deck underwater & pad above waves
    eff_seamount_z = max(base_seamount_z, eff_waterline + 4.5) if config.island else base_seamount_z
    eff_deck_z = eff_seamount_z + 0.5 if config.island and base_deck_z < eff_waterline else base_deck_z
    eff_pad_z = eff_seamount_z + 1.0 if config.island else base_pad_z

    submerged_dz = eff_deck_z - deck_z_orig
    pad_dz = eff_pad_z - pad_z_orig
    pad_x = pad_x_orig + shift_x
    pad_y = pad_y_orig + shift_y
    sb_xy_orig = geom['shipbuilder'].placed.position[:2] if geom['shipbuilder'] is not None else None
    sb_xy = (sb_xy_orig[0] + shift_x, sb_xy_orig[1] + shift_y) if sb_xy_orig is not None else None

    vol_index = (
        volume_index if volume_index is not None
        else index_sealed_volumes(load_order, plugins={'starfield.esm'} | keep_set | bundle_set if config.vanilla_only else None)
    )

    # Partition refs into surface landing pad cluster vs main hab/outpost cluster
    pad_refs: list[tuple[object, Transform]] = []
    main_refs: list[tuple[object, Transform]] = []
    dropped = {
        'out_of_4x4': max(0, len(plan.refs) - len(inb) - sum(vanilla_dropped.values())),
        'wild_clutter': 0,
        'outside_outpost_footprint': 0,
        'submerged_cargo_landing_markers': 0,
        'replaced_pad_foundations': 0,
        'deep_buried_foundations': 0,
        'legacy_collision_markers_dropped': 0,
        'pkin_solid_collision_expanded': 0,
        'vanilla_only_dropped_total': sum(vanilla_dropped.values()),
        'vanilla_substitutes': substituted_counts,
    }

    for p in inb:
        x, y, z = p.placed.position
        ed_low = (p.view.editor_id or '').lower()
        if _is_wild_clutter(p):
            dropped['wild_clutter'] += 1
            continue
        if not (core_box[0] <= x <= core_box[2] and core_box[1] <= y <= core_box[3]):
            dropped['outside_outpost_footprint'] += 1
            continue

        d_pad = math.hypot(x - pad_x_orig, y - pad_y_orig)
        d_sb = math.hypot(x - sb_xy_orig[0], y - sb_xy_orig[1]) if sb_xy_orig else 1e9

        if geom['found_ed'] and ed_low == geom['found_ed'] and d_pad < 5.0:
            dropped['replaced_pad_foundations'] += 1
            continue
        if p is geom['main_lm'] or p is geom['shipbuilder']:
            continue

        is_pad_cluster = (
            p is geom['main_pad']
            or (ed_low == 'landingzonetrigger' and d_pad < 12.0)
            or (d_sb < 6.0 and any(k in ed_low for k in ('tradeauthority', 'kiosk', 'lightpost', 'solar', 'battery', 'transfer')))
            or (d_pad < 44.0 and any(k in ed_low for k in ('shipdecal', 'lightpost', 'mobilelightpost', 'amb_ext_city', 'transfercontainer', 'tradeauthority', 'lp_lights_')) and z >= pad_z_orig - 0.5)
        )
        if is_pad_cluster:
            pad_refs.append((p, _shift_transform(p.placed, shift_x, shift_y, pad_dz)))
        else:
            if ed_low.startswith('shiplandingmarker') or ed_low == 'landingzonetrigger':
                dropped['submerged_cargo_landing_markers'] += 1
                continue
            if ed_low in (
                'ext_int_outpost_hab', 'ext_int_airlocka', 'collisionmarker',
                'audioocclusionprimitive_occlude_000_percent_outposthabs',
                'emptytrigger',
            ):
                dropped['legacy_collision_markers_dropped'] += 1
                continue
            shifted = _shift_transform(p.placed, shift_x, shift_y, submerged_dz)
            if shifted.position[2] < eff_seamount_z - 30.0:
                dropped['deep_buried_foundations'] += 1
                continue
            if shifted.position[2] < eff_seamount_z - 14.0 and 'foundation' in ed_low:
                dropped['deep_buried_foundations'] += 1
                continue
            main_refs.append((p, shifted))

    # Sculpt 10x10 natural volcanic seamount or tropical island
    plateau_r = min(122.0, max(96.0, max_r + 12.0))
    terrain = sculpt_ocean_terrain(
        BtdFile.parse(assets.read(config.btd_template_path)),
        summit_z=eff_seamount_z,
        plateau_r=plateau_r,
        island=config.island,
        waterline_z=eff_waterline,
    )
    block_cells = terrain.cells[0]

    # Ensure every required master BEFORE creating any own records (strictly defining plugin!)
    planned_bundled_roots = {k for tp in transplant_plans for k in tp.roots}
    needed = {
        SF.lower(), planet.plugin.name.lower(), template.world.plugin.name.lower(),
        look.world.plugin.name.lower(), look.location.plugin.name.lower(),
    }
    for tp in transplant_plans:
        for m in tp.source.masters:
            needed.add(m.lower())
    for p, _ in pad_refs + main_refs:
        if p.base in planned_bundled_roots:
            continue
        if (not config.vanilla_only) or (p.base.plugin in keep_set):
            needed.add(p.base.plugin)
    if not config.vanilla_only:
        if geom['main_lm'] is not None:
            needed.add(geom['main_lm'].base.plugin)
        if geom['found_base'] is not None:
            needed.add(geom['found_base'].plugin)
    for src in load_order.plugins:
        if src.name.lower() in needed:
            for m in src.masters:
                tx.ensure_master(load_order.plugin(m).name, load_order.plugin(m).kind)
            tx.ensure_master(src.name, src.kind)

    # Apply standalone transplants AFTER all masters are registered
    if transplant_plans and bundle_result is not None:
        from ...transplant import apply_transplant
        for tp in transplant_plans:
            res = apply_transplant(
                tp, tx, editor_id_prefix=f'{config.editor_id}_',
                asset_index=b_assets, include_loose=config.include_loose,
            )
            bundle_result.mapping.update(res.mapping)
            bundle_result.assets.update(res.assets)
            bundle_result.copied_records += len(res.records)
            bundle_result.remapped += res.remapped

    # Create working vanilla Refrigerator CONT & clickable Cooking Station Galley FURN if substituted
    fridge_cont_key: FormKey | None = None
    if fridge_node_ids:
        fridge_cont_key = _make_vanilla_fridge_container(tx, load_order, f'{config.editor_id}_FridgeCONT')
    galley_furn_key: FormKey | None = None
    if galley_node_ids:
        galley_furn_key = _make_vanilla_galley_workbench(tx, load_order, f'{config.editor_id}_GalleyFURN')

    site = OverlaySite(config.editor_id, config.name, planet.form_key, eff_lat, eff_lon, cells=block_cells)
    overlay = build_overlay(
        tx, load_order, site, terrain, template=template, look=look,
        water_height=None, biome=ocean_biome,
    )
    if planet_surface_loc is not None:
        # Ensure location PNAM points to the planet's real surface location (e.g. Volii Alpha!)
        lfields = list(overlay.location.node.fields)
        pnam_bytes = plugin.codec.encode(planet_surface_loc).to_bytes(4, 'little')
        replaced_pnam = False
        for li, lf in enumerate(lfields):
            if lf.signature == 'PNAM':
                lfields[li] = Subrecord('PNAM', pnam_bytes)
                replaced_pnam = True
                break
        if not replaced_pnam:
            lfields.append(Subrecord('PNAM', pnam_bytes))
        overlay.location.node.fields = lfields
    if config.home:
        # Tag location with LocTypePlayerHouse + LocTypeHouse + LocTypeSettlement (matching LC171 Dream Home!)
        _add_location_keywords(plugin, overlay.location.node, (KW_LOC_PLAYER_HOUSE, KW_LOC_HOUSE, KW_LOC_SETTLEMENT))
    lock_sfbk_fnam_to_zero(overlay.block.node)
    _ensure_bnam_main(plugin)

    pcell_node = plugin.get(overlay.persistent_cell)

    # Surface landing marker (captured or synthesized vanilla 80 m pad fallback for POIs)
    pad_yaw = geom['main_lm'].placed.rotation[2] if geom['main_lm'] is not None else 0.0
    if geom['main_lm'] is not None:
        lm_t = _shift_transform(geom['main_lm'].placed, shift_x, shift_y, pad_dz)
        lm_key = _add_persistent_ref(tx, pcell_node, geom['main_lm'].base, lm_t.position, lm_t.rotation, scale=lm_t.scale)
    else:
        lm_t = Transform((pad_x, pad_y, eff_pad_z + 5.57), (0.0, 0.0, pad_yaw), 1.0)
        lm_key = _add_persistent_ref(tx, pcell_node, VANILLA_PAD_LM_80M, lm_t.position, lm_t.rotation)
    lm_grid = (math.floor(lm_t.position[0] / 100.0), math.floor(lm_t.position[1] / 100.0))
    add_location_special_ref(plugin, overlay.location.node, SHIP_LANDING_REF_TYPE, lm_key, overlay.world.form_key, lm_grid)
    add_location_special_ref(plugin, overlay.location.node, SHIP_LANDING_LARGE_REF_TYPE, lm_key, overlay.world.form_key, lm_grid)

    # Place functional Shipbuilder Terminal on the surface landing pad catwalk wired directly to `lm_key`!
    sb_tr: Transform | None = None
    shipbuilder_wired = False
    if geom['shipbuilder'] is not None:
        sb_tr = _shift_transform(geom['shipbuilder'].placed, shift_x, shift_y, pad_dz)
    elif geom['synthesized_pad']:
        _add_persistent_ref(tx, pcell_node, VANILLA_PAD_TOP, (pad_x, pad_y, eff_pad_z), geom['pad_rot'])
        sb_tr = Transform((pad_x + 22.0, pad_y, eff_pad_z + 4.78), geom['pad_rot'], 1.0)
    if sb_tr is not None:
        sb_acti = _make_shipbuilder_activator(tx, load_order, f'{config.editor_id}_ShipbuilderACTI', lm_key)
        if sb_acti is not None:
            _add_persistent_ref(tx, pcell_node, sb_acti, sb_tr.position, sb_tr.rotation, scale=sb_tr.scale, flags=0x400)
            shipbuilder_wired = True

    # Place MapMarker & Fast-Travel spawn XMarkerHeading cleanly ON TOP of the pad catwalk deck
    # (never below the pad concrete deck where Fast Travel would clip into pad geometry!)
    pad_deck_z = lm_t.position[2]
    if sb_tr is not None:
        vx, vy = pad_x - sb_tr.position[0], pad_y - sb_tr.position[1]
        vlen = math.hypot(vx, vy) or 1.0
        # Spawn right beside the Shipbuilder terminal, stepped 1.5 m inward onto the solid catwalk deck
        ft_spawn = (
            sb_tr.position[0] + (vx / vlen) * 1.5,
            sb_tr.position[1] + (vy / vlen) * 1.5,
            sb_tr.position[2] + 0.15,
        )
        ft_yaw = math.atan2(vx, vy) % (2.0 * math.pi)
    else:
        ft_spawn = (pad_x + 18.0, pad_y, pad_deck_z + 0.25)
        ft_yaw = pad_yaw
    marker_pos = (pad_x, pad_y, pad_deck_z + 0.5)
    map_marker, _ = place_map_marker(
        tx, load_order, overlay, config.name,
        marker_at=marker_pos, landing_at=ft_spawn, landing_yaw=ft_yaw,
    )

    # Build exterior cells, safely expanding any PKIN that contains solid 0x00000021 CollisionMarkers!
    by_cell: dict[tuple[int, int], list[tuple[str, FormKey, str, str, Transform, bool]]] = {}
    volume_sources: list[tuple[FormKey, str, Transform]] = []
    bundle_mapping = bundle_result.mapping if bundle_result is not None else {}

    for idx_r, (p, tr) in enumerate(pad_refs + main_refs):
        ed = p.view.editor_id or ''
        eff_base = bundle_mapping.get(p.base, p.base)
        eff_sig = p.view.signature
        if p.node_id in galley_node_ids and galley_furn_key is not None:
            eff_base = galley_furn_key
            eff_sig = 'FURN'
            ed = f'{config.editor_id}_GalleyFURN'
        if p.node_id in fridge_node_ids and fridge_cont_key is not None:
            eff_base = fridge_cont_key
            eff_sig = 'CONT'
            ed = f'{config.editor_id}_FridgeCONT'
            # Also place matching vanilla swinging Fridge01 top & bottom doors at exact (0,0,0) local offset!
            gx_f, gy_f = math.floor(tr.position[0] / 100.0), math.floor(tr.position[1] / 100.0)
            if (gx_f, gy_f) in overlay.cells:
                by_cell.setdefault((gx_f, gy_f), []).append((
                    f'{p.node_id}_dtop', VANILLA_FRIDGE_DOOR_TOP, 'DOOR', 'Fridge01DoorTop', tr, bool(p.ref.disabled),
                ))
                by_cell.setdefault((gx_f, gy_f), []).append((
                    f'{p.node_id}_dbot', VANILLA_FRIDGE_DOOR_BOT, 'DOOR', 'Fridge01DoorBot', tr, bool(p.ref.disabled),
                ))
        volume_sources.append((p.base, ed, tr))
        if p.view.signature == 'PKIN' and p.base in vol_index.pkin_has_solid_col:
            # Expand this PKIN into its clean non-CollisionMarker children so zero invisible walls spawn!
            expanded = expand_packin(load_order, p.base, transform=tr)
            if expanded:
                dropped['pkin_solid_collision_expanded'] += 1
                for sub_i, ex in enumerate(expanded):
                    if ex.base.plugin == 'starfield.esm' and ex.base.local_id in (COLLISION_MARKER_RAW, FORM_OUTPOST_HAB_ASPC_RAW):
                        continue
                    bv = load_order.resolve(ex.base)
                    if bv is None:
                        continue
                    gx, gy = math.floor(ex.transform.position[0] / 100.0), math.floor(ex.transform.position[1] / 100.0)
                    if (gx, gy) in overlay.cells:
                        by_cell.setdefault((gx, gy), []).append((
                            f'{p.node_id}_e{sub_i}', ex.base, bv.signature, bv.editor_id or '', ex.transform,
                            bool(ex.disabled or p.ref.disabled),
                        ))
                continue
        gx, gy = math.floor(tr.position[0] / 100.0), math.floor(tr.position[1] / 100.0)
        if (gx, gy) in overlay.cells:
            by_cell.setdefault((gx, gy), []).append((
                p.node_id, eff_base, eff_sig, ed, tr, bool(p.ref.disabled),
            ))

    # Extend landing pad foundation stilts from surface pad down into the seamount summit
    stilt_count = 0
    if geom['found_base'] is not None:
        z_cur = eff_pad_z - geom['found_top_offset']
        stilt_bottom = eff_seamount_z - 3.0
        gx_p, gy_p = math.floor(pad_x / 100.0), math.floor(pad_y / 100.0)
        if (gx_p, gy_p) in overlay.cells:
            while z_cur >= stilt_bottom and stilt_count < 40:
                by_cell.setdefault((gx_p, gy_p), []).append((
                    f'pad_stilt_{stilt_count}', geom['found_base'], 'PKIN', 'PadStilt',
                    Transform((pad_x, pad_y, z_cur), geom['pad_rot'], 1.0), False,
                ))
                z_cur -= geom['found_step']
                stilt_count += 1

    # Extend landing pad catwalk stairs cleanly down through the water onto the seamount floor
    stair_count = _extend_landing_pad_stairs(
        by_cell, overlay, geom, pad_x, pad_y, eff_pad_z, eff_seamount_z,
    )

    # Compile all exterior cell scenes and track placed (ref_key, sig, edid, transform)
    placed_summary: list[tuple[FormKey, str, str, Transform]] = []
    allowed_plugins = {m.lower() for m in plugin.masters}
    compile_lo = LoadOrder([p for p in load_order.plugins if p.name.lower() in allowed_plugins] + [plugin])
    for grid, items in sorted(by_cell.items()):
        scene = Scene(f'{config.editor_id}_{grid[0]}_{grid[1]}')
        for nid, base_key, _, _, tr, is_dis in items:
            scene.add(SceneNode(nid, base_key, tr, persistent=False, disabled=is_dis))
        lock = SceneLock(lock_dir / f'{scene.name}.lock.json', scene.name)
        res = compile_scene(scene, tx, compile_lo, ExistingCell(overlay.cells[grid]), lock)
        for nid, _, sig, ed, tr, _ in items:
            rk_str = lock.nodes.get(nid)
            if rk_str:
                placed_summary.append((FormKey.parse(rk_str), sig, ed, tr))

    # Restore non-solid EmptyTrigger XPRM sealed hab volumes (for SeaField DryVolumes + room detection!)
    rooms, sealed_stats = restore_sealed_hab_volumes(tx, overlay, volume_sources, vol_index)

    # Generate stitched per-cell NAVM records + additive NAVI override so NPC followers walk smoothly
    # through every hab room, doorway, walkway, airlock, and the landing pad + extended stairs!
    navmesh_report: dict = {'navms_created': 0, 'triangles': 0, 'external_links': 0}
    if config.navmesh:
        placed_pkin_sources: list[tuple[FormKey, Transform]] = []
        for p, tr in pad_refs + main_refs:
            if p.ref.disabled:
                continue
            if p.view.signature == 'PKIN':
                placed_pkin_sources.append((p.base, tr))
        if geom['synthesized_pad']:
            placed_pkin_sources.append((VANILLA_PAD_TOP, Transform((pad_x, pad_y, eff_pad_z), geom['pad_rot'], 1.0)))
        bridge_tris = _collect_navmesh_bridges(
            placed_summary, volume_sources, vol_index, geom, pad_x, pad_y, eff_pad_z, eff_seamount_z,
        )
        furn_obstacles = _collect_navmesh_obstacles(plugin, compile_lo, placed_summary, eff_deck_z)
        navmesh_report = build_worldspace_navmeshes(
            tx, compile_lo, overlay, placed_pkin_sources,
            extra_triangles=bridge_tris,
            obstacles=furn_obstacles,
            emit_navi=False,
        )

    # Island flora/rocks decoration ring
    island_flora = 0
    if config.island:
        island_flora = _scatter_island_flora(tx, load_order, overlay, terrain, plateau_r, eff_waterline)

    # Mount Furnishings Terminal & Player Home Decorator Panel side-by-side on a free interior entrance wall!
    term_mount_tr, house_mount_tr = _choose_entrance_wall_mounts(placed_summary, rooms, eff_deck_z)

    # Player Home Workshop (enabled like Nesoi Dream Home LC171StarterHome so F->R Decorate & wall switch always work!)
    home_workshop: HomeWorkshop | None = None
    hab_cx = sum(r.center[0] for r in rooms) / len(rooms) if rooms else 0.0
    hab_cy = sum(r.center[1] for r in rooms) / len(rooms) if rooms else 0.0
    if config.home:
        home_workshop = _add_exterior_home_workshop(
            tx, overlay, (hab_cx, hab_cy), eff_deck_z,
            half_xy=(min(115.0, max_r + 25.0), min(115.0, max_r + 25.0)),
            activator_transform=house_mount_tr,
            enabled=True,
        )

    needed_scripts: set[str] = set()
    if shipbuilder_wired:
        needed_scripts.add('PFShipbuilderActivator')

    # Room-by-room furnishing toggle terminal (wall-mounted right inside the entrance!)
    rooms_report: dict = {'enabled': False}
    if config.rooms_terminal and rooms:
        rooms_report = wire_room_furnishing_terminal(
            tx, compile_lo, overlay, placed_summary, rooms,
            editor_prefix=config.editor_id,
            home_name=config.name,
            terminal_pos=term_mount_tr.position,
            terminal_rot=term_mount_tr.rotation,
            workshop_activator=home_workshop.activator if home_workshop else None,
        )
        if rooms_report.get('enabled'):
            needed_scripts.add('PFHomeFurnTerminal')

    # Interactive vanilla bathrooms & kitchen sinks (showers + sinks + sit-able toilets)
    bathroom_report: dict = {'showers_wired': 0, 'sinks_wired': 0, 'toilets_wired': 0}
    if config.bathroom:
        bathroom_report = wire_interactive_bathrooms(
            tx, load_order, overlay, placed_summary, editor_prefix=config.editor_id,
        )
        if bathroom_report['showers_wired'] or bathroom_report['sinks_wired']:
            needed_scripts.add('PFWaterFixtureToggle')

    # Interactive coffee / espresso machines (brews TerraBrew Coffee on activation!)
    coffee_report: dict = {'machines_wired': 0}
    if config.coffee:
        coffee_report = wire_coffee_machines(
            tx, load_order, overlay, placed_summary, editor_prefix=config.editor_id,
        )
        if coffee_report.get('machines_wired', 0) > 0:
            needed_scripts.add('PFCoffeeDispenser')

    # Laterally extensible Classified Ads Mission Board + GalBank Closing Quest + Deed
    quest_report: dict = {'enabled': False}
    if config.galbank_price > 0:
        quest_report = build_classified_home_quest(
            tx, load_order, overlay,
            editor_prefix=config.editor_id,
            home_name=config.name,
            planet_name=config.planet.replace('PlanetData', ''),
            lat_deg=math.degrees(eff_lat),
            lon_deg=math.degrees(eff_lon),
            price=config.galbank_price,
            map_marker=map_marker,
            workshop_activator=home_workshop.activator if home_workshop else None,
            island=config.island,
            place_city_boards=config.place_city_boards,
        )
        quest_report['enabled'] = True
        needed_scripts.update(('PFClassifiedBoard', 'PFClassifiedHomeQuest', 'PFClassifiedBuyFrag'))

    scripts_map = compiled_script_bytes(sorted(needed_scripts))

    report = {
        'mode': 'island' if config.island else 'underwater',
        'vanilla_only': config.vanilla_only,
        'keep_masters': sorted(keep_set),
        'planet': config.planet,
        'ocean_biome': str(ocean_biome),
        'surface_parent_loc': str(planet_surface_loc) if planet_surface_loc else None,
        'coords_rad': {
            'lat': eff_lat, 'lon': eff_lon,
            'lat_deg': round(math.degrees(eff_lat), 2),
            'lon_deg': round(math.degrees(eff_lon), 2),
        },
        'recenter_xy_shift': [round(shift_x, 2), round(shift_y, 2)],
        'terrain': {
            'block_cells': f'{block_cells}x{block_cells} ({block_cells * 100} m)',
            'summit_z': eff_seamount_z,
            'deck_z': eff_deck_z,
            'pad_z': eff_pad_z,
            'waterline_z': eff_waterline,
            'plateau_radius_m': round(plateau_r, 1),
            'island_flora_placed': island_flora,
            'sfbk_fnam_locked_to_zero': True,
        },
        'counts': {
            'total_planned': len(plan.refs),
            'surface_pad_refs': len(pad_refs),
            'main_outpost_refs': len(main_refs),
            'pad_stilts_placed': stilt_count,
            'pad_stair_segments_placed': stair_count,
            'synthesized_pad': geom['synthesized_pad'],
            'dropped': dropped,
            'vanilla_only_dropped': vanilla_dropped,
        },
        'bundled': bundle_result.summary() if bundle_result is not None else None,
        'sealed_hab_volumes': sealed_stats,
        'navmesh': navmesh_report,
        'home_workshop': {
            'enabled_on_start': True,
            'activator': str(home_workshop.activator) if home_workshop else None,
            'activator_pos': [round(v, 2) for v in house_mount_tr.position],
            'activator_rot': [round(v, 3) for v in house_mount_tr.rotation],
        } if home_workshop else None,
        'rooms_terminal': rooms_report,
        'bathrooms': bathroom_report,
        'coffee_machines': coffee_report,
        'classified_ads_quest': quest_report,
        'packed_scripts': sorted(scripts_map.keys()),
    }

    return UnderwaterBuild(
        overlay=overlay,
        terrain=terrain,
        home=home_workshop,
        rooms=rooms,
        scripts=scripts_map,
        bundled=bundle_result,
        report=report,
    )
