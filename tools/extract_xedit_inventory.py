"""Extract a schema *inventory* from xEdit's wbDefinitions*.pas.

For every record definition: its signature, name, and the ordered list of subrecord
members (signature, name, leaf kind, and whether it sits inside a repeating/structured
record-level group). Helper variables (wbEDID, wbFULL, ...) and simple helper functions
are expanded where their definitions contain subrecord calls.

This is an inventory for coverage and cross-checks, not a compiler of xEdit's DSL:
conditional/decider layouts, element-level structure and version gates are not modelled.
The input is MPL-2.0 (xEdit); the generated JSON is a derived work under the same terms.

    python tools/extract_xedit_inventory.py wbDefinitionsSF1.pas -o src/pyfield/games/starfield/data/xedit_sf1_inventory.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

SIG = r'[A-Z0-9_]{3}[A-Z0-9_]'
CALL_WITH_SIG = re.compile(
    r'\b(wb\w+)\(\s*(?:Self\s*,\s*)?(' + SIG + r')\s*(?:\)|,\s*(?:\'((?:[^\']|\'\')*)\')?)'
)
IDENT = re.compile(r'\b(wb\w+)\b(?!\s*\()')
FUNC_CALL = re.compile(r'\b(wb\w+)\s*\(')
RECORD_START = re.compile(
    r'\b(?:wb(?:Ref)?Record|Register(?:Ref)?RecordDef)\(\s*(' + SIG + r')\s*,\s*\'((?:[^\']|\'\')*)\''
)
PASCAL_BLOCK_TOKEN = re.compile(r"'(?:''|[^'])*'|\b(begin|case|try|end)\b", re.I)

LEAF_KIND = {
    'wbString': 'zstring', 'wbStringKC': 'zstring', 'wbStringLC': 'zstring', 'wbStringScript': 'zstring',
    'wbLString': 'lstring', 'wbLStringKC': 'lstring', 'wbFormID': 'formid', 'wbFormIDCk': 'formid',
    'wbFormIDCkNoReach': 'formid', 'wbFloat': 'float', 'wbInteger': 'int', 'wbStruct': 'struct',
    'wbArray': 'array', 'wbArrayS': 'array', 'wbByteArray': 'bytes', 'wbUnknown': 'bytes',
    'wbEmpty': 'empty', 'wbUnion': 'union', 'wbRStruct': 'rstruct', 'wbRArray': 'rarray',
    'wbRArrayS': 'rarray', 'wbRUnion': 'runion',
}


def matching_paren(text: str, open_pos: int) -> int:
    """Index of the bracket closing text[open_pos] (comments stripped, strings neutralized)."""
    depth = 0
    for i in range(open_pos, len(text)):
        c = text[i]
        if c in '([':
            depth += 1
        elif c in ')]':
            depth -= 1
            if depth == 0:
                return i
    raise ValueError('unbalanced')


def strip_comments(text: str) -> str:
    """Remove comments; neutralize bracket/semicolon characters inside string literals."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = i + 1
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            lit = text[i:j + 1]
            out.append(lit.translate(str.maketrans('()[];{}', '<><>,<>')))
            i = j + 1
        elif text.startswith('//', i):
            i = text.find(chr(10), i)
            i = n if i < 0 else i
        elif c == '{':
            i = text.find('}', i) + 1 or n
        elif text.startswith('(*', i):
            i = text.find('*)', i) + 2 if text.find('*)', i) >= 0 else n
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def _scan_begin_end(text: str, start: int) -> tuple[int, int] | None:
    """Find the first `begin ... end` block from `start`, nesting `begin`/`case`/`try`."""
    depth = 0
    begin_pos = None
    for m in PASCAL_BLOCK_TOKEN.finditer(text, start):
        kw = m.group(1)
        if not kw:
            continue
        k = kw.lower()
        if k == 'begin':
            if begin_pos is None:
                begin_pos = m.start()
            depth += 1
        elif k in ('case', 'try'):
            if begin_pos is not None:
                depth += 1
        elif k == 'end':
            if begin_pos is not None:
                depth -= 1
                if depth == 0:
                    return begin_pos, m.end()
    return None


def collect_definitions(text: str) -> dict[str, str]:
    """Variable assignments `wbX := ...;` and function bodies `function [Class.]wbX(...)...end;`."""
    defs: dict[str, str] = {}
    impl = re.search(r'\bimplementation\b', text, re.I)
    impl_text = text[impl.end():] if impl else text
    for m in re.finditer(r'\b(wb\w+)\s*:=\s*', impl_text):
        start = m.end()
        if re.match(r'(?:function|procedure)\b', impl_text[start:], re.I):
            span = _scan_begin_end(impl_text, start)
            if span is None:
                continue
            body = impl_text[span[0]:span[1]]
        else:
            # assignment ends at the first ';' at paren depth 0
            depth, i = 0, start
            while i < len(impl_text):
                c = impl_text[i]
                if c in '([':
                    depth += 1
                elif c in ')]':
                    depth -= 1
                elif c == "'":
                    i += 1
                    while i < len(impl_text):
                        if impl_text[i] == "'":
                            if i + 1 < len(impl_text) and impl_text[i + 1] == "'":
                                i += 2
                                continue
                            break
                        i += 1
                elif c == ';' and depth <= 0:
                    break
                i += 1
            body = impl_text[start:i]
        if body.strip().lower() == 'nil':
            continue
        defs.setdefault(m.group(1), body)
    fn_re = re.compile(
        r'\bfunction\s+(?:[A-Za-z_]\w*\.)?(wb\w+)\s*(?:\([^)]*\))?\s*:\s*\w+\s*;', re.I
    )
    for m in fn_re.finditer(impl_text):
        if re.match(r'\s*forward\b', impl_text[m.end():], re.I):
            continue
        span = _scan_begin_end(impl_text, m.end())
        if span is None:
            continue
        name = m.group(1)
        body = impl_text[span[0]:span[1]]
        if name in defs:
            defs[name] = defs[name] + '\n' + body
        else:
            defs[name] = body
    return defs


def members(body: str, defs: dict, seen=frozenset(), depth=0) -> list[dict]:
    out = []
    events = []
    for m in CALL_WITH_SIG.finditer(body):
        events.append((m.start(), 'sub', m))
    for m in IDENT.finditer(body):
        events.append((m.start(), 'var', m))
    for m in FUNC_CALL.finditer(body):
        if m.group(1) in defs and m.group(1) not in LEAF_KIND:
            events.append((m.start(), 'fn', m))
    events.sort(key=lambda e: e[0])
    for _, kind, m in events:
        if kind == 'sub':
            fn = m.group(1)
            out.append({'sig': m.group(2), 'name': (m.group(3) or '').replace("''", "'"),
                        'kind': LEAF_KIND.get(fn, fn), 'depth': depth})
        else:
            name = m.group(1)
            if name in seen or name not in defs or depth > 6:
                continue
            sub = members(defs[name], defs, seen | {name}, depth)
            for s in sub:
                s['via'] = [name] + s.get('via', [])
            out.extend(sub)
    # de-duplicate events found both as call and via variable at the same text position
    return out


def extract_ctda_formid_params(text: str) -> dict | None:
    """Extract condition function indices whose param1/param2 hold FormIDs (SF1-style table)."""
    m_enum = re.search(r'\bTConditionParameterType\s*=\s*\(([^)]*)\)', text, re.S)
    m_arr = re.search(r'\bwbConditionParameters\s*:=\s*\[', text)
    if not m_enum or not m_arr:
        return None
    pt_names = re.findall(r'\b(pt\w+)\b', m_enum.group(1))
    arr_end = matching_paren(text, m_arr.end() - 1)
    # Split top-level entries of wbConditionParameters [...]
    entries: list[str] = []
    depth, cur = 0, []
    for ch in text[m_arr.end():arr_end]:
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        elif ch == ',' and depth == 0:
            entries.append(''.join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if cur:
        entries.append(''.join(cur).strip())
    # wbConditionParameters[0] is Unknown; Succ(ord(pt)) maps pt_names[i] -> entries[i + 1]
    formid_pts = {
        pt for i, pt in enumerate(pt_names)
        if i + 1 < len(entries) and re.match(r'^wbFormID\w*\(', entries[i + 1], re.I)
    }
    alias_pts = {'ptReference', 'ptActor', 'ptPackage'} & formid_pts
    p1, p2, a1, a2 = set(), set(), set(), set()
    fn_re = re.compile(r'\bIndex\s*:\s*(\d+)\s*;\s*Name\s*:\s*\'[^\']*\'([^)]*)\)', re.S)
    for m in fn_re.finditer(text):
        idx = int(m.group(1))
        rest = m.group(2)
        m1 = re.search(r'\bParamType1\s*:\s*(pt\w+)', rest)
        m2 = re.search(r'\bParamType2\s*:\s*(pt\w+)', rest)
        if m1 and m1.group(1) in formid_pts:
            p1.add(idx)
            if m1.group(1) in alias_pts:
                a1.add(idx)
        if m2 and m2.group(1) in formid_pts:
            p2.add(idx)
            if m2.group(1) in alias_pts:
                a2.add(idx)
    if not p1 and not p2:
        return None
    return {
        'param1': sorted(p1),
        'param2': sorted(p2),
        'alias_overridable_param1': sorted(a1),
        'alias_overridable_param2': sorted(a2),
    }


def extract(path: Path, common: list[Path] = ()) -> dict:
    text = strip_comments(path.read_text(encoding='utf-8', errors='replace'))
    defs = collect_definitions(text)
    for extra in common:   # helper definitions shared by all games (wbDefinitionsCommon.pas)
        for name, body in collect_definitions(strip_comments(extra.read_text(encoding='utf-8', errors='replace'))).items():
            defs.setdefault(name, body)
    records = {}
    for m in RECORD_START.finditer(text):
        open_pos = text.index('(', m.start())
        end = matching_paren(text, open_pos)
        body = text[m.end():end]
        sig, name = m.group(1), m.group(2).replace("''", "'")
        mem = members(body, defs)
        # drop nested element-level SIG-looking calls that are not record members: keep first occurrence order
        records[sig] = {'name': name, 'members': mem}
    out = {'source': [path.name] + [c.name for c in common],
           'license': 'MPL-2.0 (derived from xEdit definitions)', 'records': records}
    ctda = extract_ctda_formid_params(text)
    if ctda is not None:
        out['ctda_formid_params'] = ctda
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pas')
    ap.add_argument('--common', nargs='*', default=[], help='wbDefinitionsCommon.pas for shared helpers')
    ap.add_argument('-o', '--out', required=True)
    a = ap.parse_args()
    inv = extract(Path(a.pas), [Path(c) for c in a.common])
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(inv, indent=1))
    print(f"{len(inv['records'])} records -> {out}")


if __name__ == '__main__':
    main()
