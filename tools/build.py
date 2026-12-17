"""
Outdo segments: split every walkable road and path into fixed 1 km and 1 mile segments.

How it works
1. Read walkable OSM ways (no motorways or trunk roads, no private or no-foot access).
2. Split ways into edges at junctions.
3. Join edges into long "strokes": at each junction, continue straight on (smallest
   change of direction, under 60 degrees; a simple bend always continues). This follows roads and paths the way a person would.
4. Cut each stroke into sections of about 1 km and 1 mile from its west or south end, ending
   at junctions (0.8 to 1.3 x the length), so the same stretch always produces the same
   sections and walkers who turn at a junction complete them. End pieces of 300 m or more
   become short sections; shorter ones join the section before. Closed strokes also become loops.
5. Paths: every stroke is a named path; every junction-to-junction piece (graph edge) belongs
   to one path, so every metre walked can be credited to a path.
6. Side-by-side twins (a pavement next to its road, two prom paths within 15 m running the same
   way) are merged: the shorter has no sections, and walking it counts for the longer path.
7. Write GeoJSON with stable ids.

Usage: python build.py input.osm.pbf output.geojson --bbox minlon,minlat,maxlon,maxlat
"""
import argparse, hashlib, json, math, sys
from collections import defaultdict

import osmium
from pyproj import Transformer
from shapely.geometry import LineString
from shapely.ops import substring

WALKABLE = {
    'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'living_street', 'service',
    'pedestrian', 'footway', 'path', 'track', 'bridleway', 'cycleway', 'steps', 'primary_link',
    'secondary_link', 'tertiary_link',
}
PATHS = {'footway', 'path', 'track', 'bridleway', 'cycleway', 'steps', 'pedestrian'}
LENGTHS = {'km': 1000.0, 'mi': 1609.344}
# Places used to name sections, smallest (most local) first.
PLACE_RANK = {'neighbourhood': 0, 'quarter': 0, 'suburb': 1, 'hamlet': 1, 'village': 2, 'town': 3, 'city': 4}
MAX_TURN = 60.0
CORNER_TURN = 110.0

# Metric projection: British National Grid in Great Britain, otherwise the local UTM zone.
# (Named to_bng for history; set by use_projection() for the area being built.)
to_bng = Transformer.from_crs('EPSG:4326', 'EPSG:27700', always_xy=True)
to_wgs = Transformer.from_crs('EPSG:27700', 'EPSG:4326', always_xy=True)


def use_projection(bbox):
    global to_bng, to_wgs
    lon = (bbox[0] + bbox[2]) / 2
    lat = (bbox[1] + bbox[3]) / 2
    if -8.7 <= lon <= 1.8 and 49.8 <= lat <= 60.9:
        epsg = 27700
    else:
        zone = int((lon + 180) // 6) + 1
        epsg = (32600 if lat >= 0 else 32700) + zone
    to_bng = Transformer.from_crs('EPSG:4326', f'EPSG:{epsg}', always_xy=True)
    to_wgs = Transformer.from_crs(f'EPSG:{epsg}', 'EPSG:4326', always_xy=True)
    return epsg


class Ways(osmium.SimpleHandler):
    def __init__(self, bbox):
        super().__init__()
        self.bbox = bbox
        self.ways = []  # (way_id, [(node_id, lon, lat)], tags)
        self.places = []  # (lon, lat, name, rank) towns, villages, suburbs: used to name sections

    def node(self, n):
        t = n.tags
        kind = t.get('place')
        if kind in PLACE_RANK and t.get('name'):
            try:
                self.places.append((n.location.lon, n.location.lat, t.get('name'), PLACE_RANK[kind]))
            except osmium.InvalidLocationError:
                pass

    def way(self, w):
        t = w.tags
        hw = t.get('highway')
        if hw not in WALKABLE:
            return
        # Driveways, car park aisles, pavements and crossings are parts of other routes, not routes.
        if hw == 'service' and t.get('service') in ('driveway', 'parking_aisle', 'drive-through', 'emergency_access'):
            return
        if hw in ('footway', 'path', 'cycleway') and t.get('footway', t.get('path', t.get('cycleway'))) in ('sidewalk', 'crossing', 'traffic_island', 'link'):
            return
        if t.get('access') in ('private', 'no') or t.get('foot') in ('no', 'private') or t.get('area') == 'yes':
            return
        try:
            pts = [(n.ref, n.lon, n.lat) for n in w.nodes]
        except osmium.InvalidLocationError:
            return
        x0, y0, x1, y1 = self.bbox
        if not any(x0 <= lon <= x1 and y0 <= lat <= y1 for _, lon, lat in pts):
            return
        name = t.get('name') or t.get('ref') or ''
        self.ways.append((w.id, pts, {'highway': hw, 'name': name}))


def bearing(a, b):
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360


def turn(b_in_from_node, b_out_from_node):
    # Straight on = the two edge directions leaving the junction point opposite ways (180 apart).
    d = abs((b_in_from_node - b_out_from_node + 180) % 360 - 180)
    return 180 - d


def build(pbf, bbox):
    h = Ways(bbox)
    h.apply_file(pbf, locations=True)
    use = defaultdict(int)
    for _, pts, _ in h.ways:
        for i, (nid, _, _) in enumerate(pts):
            use[nid] += 2 if i in (0, len(pts) - 1) else 1
    # Edges: way pieces between junctions (nodes used more than once) in British National Grid metres.
    edges = []
    for wid, pts, tags in h.ways:
        cur = [pts[0]]
        for p in pts[1:]:
            cur.append(p)
            if use[p[0]] > 1 and len(cur) > 1:
                edges.append((cur, tags))
                cur = [p]
        if len(cur) > 1:
            edges.append((cur, tags))
    xy = []
    for pts, tags in edges:
        coords = [to_bng.transform(lon, lat) for _, lon, lat in pts]
        xy.append({'a': pts[0][0], 'b': pts[-1][0], 'xy': coords, 'tags': tags})
    # Edge ends at each node with the direction leaving that node (measured ~15 m along).
    ends = defaultdict(list)
    for i, e in enumerate(xy):
        line = LineString(e['xy'])
        L = line.length
        if L < 1:
            continue
        pa = line.interpolate(min(15, L))
        pb = line.interpolate(max(0, L - 15))
        ends[e['a']].append((i, 'a', bearing(e['xy'][0], (pa.x, pa.y))))
        ends[e['b']].append((i, 'b', bearing(e['xy'][-1], (pb.x, pb.y))))
    # Pair edge ends at each junction by smallest turn.
    link = {}
    for node, es in ends.items():
        cands = []
        if len(es) == 2 and es[0][0] != es[1][0]:
            # Just a bend or two ways joining end to end: always carry on.
            cands.append((0, 0, 1))
        for i in range(len(es)) if len(es) > 2 else []:
            for j in range(i + 1, len(es)):
                if es[i][0] == es[j][0]:
                    continue
                t = turn(es[i][2], es[j][2])
                if t <= MAX_TURN:
                    cands.append((t, i, j))
        cands.sort()
        done = set()
        # Pass 1: straight on. Pass 2: ends left over turn the corner (up to about a right angle),
        # so strokes keep going round blocks instead of stopping at every T-junction.
        corner = []
        for i in range(len(es)) if len(es) > 2 else []:
            for j in range(i + 1, len(es)):
                if es[i][0] != es[j][0]:
                    t = turn(es[i][2], es[j][2])
                    if MAX_TURN < t <= CORNER_TURN:
                        corner.append((t, i, j))
        for t, i, j in cands + sorted(corner):
            if i in done or j in done:
                continue
            done |= {i, j}
            link[(es[i][0], es[i][1])] = (es[j][0], es[j][1])
            link[(es[j][0], es[j][1])] = (es[i][0], es[i][1])
    # Walk strokes.
    seen = set()
    strokes = []
    for start in range(len(xy)):
        if start in seen or LineString(xy[start]['xy']).length < 1:
            continue
        # go back to the beginning of this stroke
        e, end = start, 'a'
        guard = 0
        while (e, end) in link and guard < 100000:
            ne, nend = link[(e, end)]
            if ne == start:
                break
            e, end = ne, ('b' if nend == 'a' else 'a')
            guard += 1
        # now walk forwards from edge e, entering at `end`
        coords, names, kinds, parts = [], defaultdict(float), defaultdict(float), []
        cur, entry = e, end
        while cur not in seen:
            seen.add(cur)
            c = xy[cur]['xy'] if entry == 'a' else list(reversed(xy[cur]['xy']))
            coords.extend(c if not coords else c[1:])
            L = LineString(xy[cur]['xy']).length
            parts.append((cur, L))
            names[xy[cur]['tags']['name']] += L
            kinds['path' if xy[cur]['tags']['highway'] in PATHS else 'road'] += L
            exit_end = 'b' if entry == 'a' else 'a'
            if (cur, exit_end) not in link:
                break
            cur, nend = link[(cur, exit_end)]
            entry = nend
        if len(coords) > 1:
            name = max(names.items(), key=lambda kv: kv[1])[0]
            strokes.append((coords, name, max(kinds.items(), key=lambda kv: kv[1])[0], parts))
    return strokes, xy, h.places


def join_short(strokes, short=300.0):
    """Park paths and back lanes often end up as many short strokes (most under 100 m) because
    every junction can end one. Join each short stroke end to end with a neighbour that ends at
    the same point, so these little paths build up into sections too."""
    items = {i: (list(c), n, k, list(e)) for i, (c, n, k, e) in enumerate(strokes)}
    key = lambda pt: (round(pt[0], 1), round(pt[1], 1))
    ends = defaultdict(set)
    for i, it in items.items():
        ends[key(it[0][0])].add(i); ends[key(it[0][-1])].add(i)
    lens = {i: sum(L for _, L in it[3]) for i, it in items.items()}
    nxt = len(items)
    changed = True
    while changed:
        changed = False
        for i in sorted(items, key=lambda j: lens[j]):
            if i not in items or lens[i] >= short:
                continue
            c, n, k, e = items[i]
            best = None
            for end_pt in (c[0], c[-1]):
                for j in ends[key(end_pt)]:
                    if j != i and j in items and (best is None or lens[j] < lens[best[0]]):
                        best = (j, end_pt)
            if not best:
                continue
            j, pt = best
            cj, nj, kj, ej = items[j]
            if key(c[-1]) == key(pt):
                a, ea = c, e
            else:
                a, ea = list(reversed(c)), list(reversed(e))
            if key(cj[0]) == key(pt):
                b, eb = cj, ej
            else:
                b, eb = list(reversed(cj)), list(reversed(ej))
            for x, cx in ((i, c), (j, cj)):
                ends[key(cx[0])].discard(x); ends[key(cx[-1])].discard(x)
                del items[x]
            name, kind = (nj, kj) if lens[j] >= lens[i] else (n, k)
            items[nxt] = (a + b[1:], name, kind, ea + eb)
            lens[nxt] = lens[i] + lens[j]
            ends[key(a[0])].add(nxt); ends[key(b[-1])].add(nxt)
            nxt += 1
            changed = True
    return list(items.values())

TWIN_DIST = 15.0     # paths this close and running the same way are the same route (e.g. pavement + road, two prom paths)
TWIN_SHARE = 0.7     # ...when at least this much of the shorter one runs alongside longer ones
TWIN_ANGLE = 30.0


def find_twins(strokes, step=10.0):
    """Side-by-side duplicates. OpenStreetMap often maps a pavement, cycle path or second
    promenade path right next to a road or path. Treat the shorter one as a twin of the longer:
    it gets no sections of its own, and walking it counts for the longer path.
    Returns {twin_index: main_index}."""
    import numpy as np
    import shapely
    geoms = [LineString(c) for c, _, _, _ in strokes]
    lens = np.array([g.length for g in geoms])
    tree = shapely.STRtree(geoms)
    pts, owner, ahead = [], [], []
    for i, g in enumerate(geoms):
        L = g.length
        if L < 20:
            continue
        for d in np.arange(step / 2, L, step):
            pts.append(g.interpolate(d)); ahead.append(g.interpolate(min(L, d + 5))); owner.append(i)
    if not pts:
        return {}
    pts = np.array(pts, dtype=object); ahead = np.array(ahead, dtype=object); owner = np.array(owner)
    pi, gi = tree.query(pts, predicate='dwithin', distance=TWIN_DIST)
    keep = (gi != owner[pi]) & ((lens[gi] > lens[owner[pi]]) | ((lens[gi] == lens[owner[pi]]) & (gi < owner[pi])))
    pi, gi = pi[keep], gi[keep]
    if len(pi) == 0:
        return {}
    # Same direction? Compare the twin's heading with the other line's heading at the nearest spot.
    other = np.array(geoms, dtype=object)[gi]
    at = shapely.line_locate_point(other, pts[pi])
    p0 = shapely.line_interpolate_point(other, at)
    p1 = shapely.line_interpolate_point(other, np.minimum(at + 5, lens[gi]))
    ax, ay = shapely.get_x(pts[pi]), shapely.get_y(pts[pi])
    bx, by = shapely.get_x(ahead[pi]), shapely.get_y(ahead[pi])
    h1 = np.degrees(np.arctan2(bx - ax, by - ay))
    h2 = np.degrees(np.arctan2(shapely.get_x(p1) - shapely.get_x(p0), shapely.get_y(p1) - shapely.get_y(p0)))
    diff = np.abs((h1 - h2 + 180) % 360 - 180)
    par = np.minimum(diff, 180 - diff) <= TWIN_ANGLE
    pi, gi = pi[par], gi[par]
    # Per sample point: covered if any longer parallel line is alongside; vote for the main line.
    covered = defaultdict(set)
    votes = defaultdict(lambda: defaultdict(int))
    for p, g in zip(pi.tolist(), gi.tolist()):
        o = int(owner[p])
        if p not in covered[o]:
            covered[o].add(p)
            votes[o][g] += 1
    total = defaultdict(int)
    for o in owner.tolist():
        total[o] += 1
    twins = {}
    for o, ps in covered.items():
        if len(ps) >= TWIN_SHARE * total[o]:
            twins[o] = max(votes[o].items(), key=lambda kv: kv[1])[0]
    # Follow chains (a twin of a twin) to the line that stays.
    for o in list(twins):
        seen = {o}
        m = twins[o]
        while m in twins and m not in seen:
            seen.add(m); m = twins[m]
        twins[o] = m
    return twins


def nearest_place(lon, lat, grid, cell=0.05):
    # Closest named place within about 4 km, preferring local names (suburb, village) when they are close.
    best, best_score = None, None
    cx, cy = int(lon // cell), int(lat // cell)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for plon, plat, name, rank in grid.get((cx + dx, cy + dy), ()):
                d = math.hypot((plon - lon) * math.cos(math.radians(lat)), plat - lat) * 111.0  # km
                if d > 4:
                    continue
                score = d + rank * 0.6
                if best_score is None or score < best_score:
                    best, best_score = name, score
    return best


def name_sections(feats, places):
    """Gives every section its own starting name, e.g. "King Street, Maidstone (part 2)" or
    "Footpath near Boxley". Members can rename a section once they are its Path Champion."""
    grid = defaultdict(list)
    for p in places:
        grid[(int(p[0] // 0.05), int(p[1] // 0.05))].append(p)
    groups = defaultdict(list)
    for f in feats:
        c = f['geometry']['coordinates']
        mid = c[len(c) // 2]
        pr = f['properties']
        area = nearest_place(mid[0], mid[1], grid)
        base = pr['name']
        unnamed = base in ('Footpath', 'Unnamed road')
        if unnamed:
            label = ('Footpath' if pr['kind'] == 'path' else 'Lane') + (f' near {area}' if area else '')
        else:
            label = f'{base}, {area}' if area and area.lower() not in base.lower() else base
        pr['area'] = area or ''
        groups[(pr['unit'], label)].append((mid[0], mid[1], f))
    for (unit, label), items in groups.items():
        items.sort(key=lambda x: (round(x[0], 3), x[1]))
        for i, (_, _, f) in enumerate(items):
            f['properties']['name'] = label if len(items) == 1 else f'{label} (part {i + 1})'


MIN_PIECE = 300.0      # end pieces this long or longer become their own short section
MIN_ALONE = 150.0      # a whole road or path this long or longer is a section even if short
LOOP_GAP = 30.0        # a stroke whose ends are this close is a loop
LOOP_MIN, LOOP_MAX = 300.0, 6000.0


def cut_points(L, junctions, step, has_junction_cuts=True):
    """Where to cut a stroke of length L into sections of about `step`, ending at junctions.
    A section runs 0.8 to 1.3 x step and stops at the junction nearest to step; only where there
    is no junction in that window (a long country lane) is it cut part-way along."""
    lo, hi = 0.8 * step, 1.3 * step
    pos = sorted(set(round(p, 1) for p in junctions if 0 < p < L))
    start, pieces = 0.0, []
    while L - start > hi:
        cand = [p for p in pos if start + lo <= p <= start + hi]
        end = min(cand, key=lambda p: abs(p - (start + step))) if cand else start + step
        pieces.append((start, end))
        start = end
    rest = L - start
    if rest >= lo:
        pieces.append((start, L))
    elif pieces and rest < MIN_PIECE:
        pieces[-1] = (pieces[-1][0], L)           # short tail joins the section before
    elif rest >= (MIN_PIECE if pieces else MIN_ALONE):
        pieces.append((start, L))                 # short end piece, or a short path on its own
    return pieces


def segments(strokes, bbox, skip=()):
    """Cover every walkable stroke with sections built from whole junction-to-junction pieces
    (about 1 km or 1 mile each), plus loops for closed circuits (which may overlap)."""
    feats = []
    x0, y0, x1, y1 = bbox

    def add(piece, unit, kind, name, length):
        piece = piece.simplify(3)
        wgs = [to_wgs.transform(x, y) for x, y in piece.coords]
        mid = wgs[len(wgs) // 2]
        if not (x0 <= mid[0] <= x1 and y0 <= mid[1] <= y1):
            return
        tag = 'lp' if kind == 'loop' else unit
        key = f"{tag}:{unit}:{wgs[0][0]:.5f},{wgs[0][1]:.5f}:{wgs[len(wgs) // 2][0]:.5f}:{wgs[-1][0]:.5f},{wgs[-1][1]:.5f}:{round(length)}"
        sid = hashlib.sha1(key.encode()).hexdigest()[:12]
        fid = f'{unit}-{"l" if kind == "loop" else ""}{sid}'
        feats.append({
            'type': 'Feature',
            'id': fid,
            'properties': {'id': fid, 'unit': unit, 'name': name, 'kind': kind, 'length_m': round(length, 1)},
            'geometry': {'type': 'LineString', 'coordinates': [[round(a, 5), round(b, 5)] for a, b in wgs]},
        })

    for si, (coords, name, kind, edges) in enumerate(strokes):
        if si in skip:
            continue  # side-by-side twin of a longer path: no sections of its own
        line = LineString(coords)
        L = line.length
        # junction positions along the stroke, measured from its first point
        junc, acc = [], 0.0
        for _, el in edges:
            acc += el
            junc.append(acc * L / max(sum(e for _, e in edges), 1e-9))
        if (coords[0][0], coords[0][1]) > (coords[-1][0], coords[-1][1]):
            # Cut from the west (or south) end so results are the same whichever way it was traced.
            line = LineString(list(reversed(coords)))
            junc = [L - p for p in junc]
        label = name or ('Footpath' if kind == 'path' else 'Unnamed road')
        closed = math.dist(coords[0], coords[-1]) <= LOOP_GAP
        for unit, step in LENGTHS.items():
            for s0, s1 in cut_points(L, junc, step):
                add(substring(line, s0, s1), unit, kind, label, s1 - s0)
            if closed and LOOP_MIN <= L <= LOOP_MAX:
                add(line, unit, 'loop', f'{label} loop', L)
    return feats


def name_paths(strokes, places):
    """One named path per stroke (a street or footpath followed through its junctions), e.g.
    "Church Lane, Waltham". Every junction-to-junction piece belongs to exactly one path."""
    feats = []
    for i, (coords, name, kind, edges) in enumerate(strokes):
        mid = to_wgs.transform(*coords[len(coords) // 2])
        a = to_wgs.transform(*coords[0]); b = to_wgs.transform(*coords[-1])
        pid = 'p-' + hashlib.sha1(f'{a[0]:.5f},{a[1]:.5f}:{b[0]:.5f},{b[1]:.5f}:{name}'.encode()).hexdigest()[:12]
        feats.append({'geometry': {'coordinates': [mid]}, 'properties': {'id': pid, 'unit': 'path', 'kind': kind,
                      'name': name or ('Footpath' if kind == 'path' else 'Unnamed road')}})
    name_sections(feats, places)
    return [(f['properties']['id'], f['properties']['name'], 'p' if f['properties']['kind'] == 'path' else 'r') for f in feats]


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('pbf'); ap.add_argument('out'); ap.add_argument('--bbox', required=True)
    a = ap.parse_args()
    if a.bbox == 'auto':
        # Use the extract's own bounding box (Geofabrik files carry one in the header).
        box = osmium.io.Reader(a.pbf, osmium.osm.osm_entity_bits.NOTHING).header().box()
        bbox = (box.bottom_left.lon, box.bottom_left.lat, box.top_right.lon, box.top_right.lat)
    else:
        bbox = tuple(float(v) for v in a.bbox.split(','))
    print(f'projection=EPSG:{use_projection(bbox)}', file=sys.stderr)
    st, xy, places = build(a.pbf, bbox)
    before = len(st)
    st = join_short(st)
    print(f'short_strokes_joined={before - len(st)}', file=sys.stderr)
    lens = sorted((LineString(c).length for c, _, _, _ in st), reverse=True)
    print(f'network_km={sum(lens)/1000:.0f} strokes_over_1km={sum(1 for l in lens if l>=1000)} km_in_long_strokes={sum(l for l in lens if l>=1000)/1000:.0f} median_stroke_m={lens[len(lens)//2]:.0f}', file=sys.stderr)
    twins = find_twins(st)
    print(f'twins={len(twins)} twin_km={sum(LineString(st[i][0]).length for i in twins) / 1000:.0f}', file=sys.stderr)
    fs = segments(st, bbox, set(twins))
    name_sections(fs, places)
    import os; os.makedirs(os.path.dirname(a.out) or '.', exist_ok=True)
    json.dump({'type': 'FeatureCollection', 'features': fs}, open(a.out, 'w'), separators=(',', ':'))
    # The whole walkable network as faint background lines, so the map reads as streets
    # even where map tiles can't load (and shows which streets have no segment yet).
    net = []
    for coords, name, kind, _ in st:
        line = LineString(coords).simplify(5)
        if line.length < 30:
            continue
        net.append({'type': 'Feature', 'properties': {'k': 'p' if kind == 'path' else 'r'},
                    'geometry': {'type': 'LineString', 'coordinates': [[round(x, 5), round(y, 5)] for x, y in (to_wgs.transform(px, py) for px, py in line.coords)]}})
    json.dump({'type': 'FeatureCollection', 'features': net}, open(a.out.replace('.json', '-network.json'), 'w'), separators=(',', ':'))
    # Routing graph for the course builder: every street and path piece between junctions,
    # with junctions shared, so routes can be found. nodes = [lon, lat]; edges = [a, b, metres, inner points].
    paths = name_paths(st, places)
    edge_path = {}
    for pi, (_, _, _, edges) in enumerate(st):
        for ei, _ in edges:
            edge_path[ei] = twins.get(pi, pi)  # walking a twin counts for the main path
    node_ix, nodes, gedges = {}, [], []
    def nix(osm_id, x, y):
        if osm_id not in node_ix:
            lon, lat = to_wgs.transform(x, y)
            node_ix[osm_id] = len(nodes)
            nodes.append([round(lon, 6), round(lat, 6)])
        return node_ix[osm_id]
    for ei, e in enumerate(xy):
        line = LineString(e['xy'])
        if line.length < 1:
            continue
        a_i = nix(e['a'], *e['xy'][0]); b_i = nix(e['b'], *e['xy'][-1])
        if a_i == b_i:
            continue
        inner = [[round(lon, 5), round(lat, 5)] for lon, lat in (to_wgs.transform(px, py) for px, py in list(line.simplify(3).coords)[1:-1])]
        gedges.append([a_i, b_i, round(line.length, 1), inner, edge_path.get(ei, -1)])
    json.dump({'nodes': nodes, 'edges': gedges, 'paths': paths}, open(a.out.replace('.json', '-graph.json'), 'w'), separators=(',', ':'))
    print(f'graph_nodes={len(nodes)} graph_edges={len(gedges)}', file=sys.stderr)
    km = sum(1 for f in fs if f['properties']['unit'] == 'km'); mi = len(fs) - km
    print(f'strokes={len(st)} km_segments={km} mile_segments={mi} bytes={len(json.dumps(fs))}', file=sys.stderr)
    net_km = sum(LineString(c).length for i, (c, _, _, _) in enumerate(st) if i not in twins) / 1000
    cov_km = sum(f['properties']['length_m'] for f in fs if f['properties']['unit'] == 'km' and f['properties']['kind'] != 'loop') / 1000
    loops = sum(1 for f in fs if f['properties']['unit'] == 'km' and f['properties']['kind'] == 'loop')
    left = [LineString(c).length for i, (c, _, _, _) in enumerate(st) if i not in twins and LineString(c).length < MIN_ALONE]
    print(f'uncovered_short_strokes={len(left)} km={sum(left) / 1000:.0f} under_50m_km={sum(x for x in left if x < 50) / 1000:.0f}', file=sys.stderr)
    print(f'coverage_km={cov_km:.0f} of network_km={net_km:.0f} ({100 * cov_km / max(net_km, 1):.0f}%) loops={loops}', file=sys.stderr)
