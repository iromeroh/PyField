"""Scenes: placed objects as Python, compiled into plugin records (Phase 5)."""
from .compile import (CompileResult, ExistingCell, NewInteriorCell, SceneLock, cell_children_group,
                      compile_scene, new_interior_cell)
from .diff import SceneDiff, diff_scenes
from .graph import Blueprint, Link, Scene, SceneNode
from .spatial import Box, SpatialIndex
from .transform import Transform, euler_to_matrix, matrix_to_euler
from .capture import capture_cell, cell_references
from .furnish import (CirculationEdge, CirculationGraph, Edge, Item, Placement, Placer, Room,
                      plan_png, plugin_fingerprint, rooms_from_tiles, suggest_ceiling_lights, yaw_facing)
from .recipes import Recipe, RecipePiece, detect_companions, extract_recipe, stamp_recipe
from .runtime import ConversionReport, RuntimeCapture, RuntimeForm, RuntimeRef, find_captures_dir
