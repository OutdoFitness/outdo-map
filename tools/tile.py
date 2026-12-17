"""
Cut built map areas into small tiles the app downloads on demand, and merge tiles from
neighbouring areas.

Tile = 0.1 x 0.1 degrees, file name "<x>_<y>.json" where x = floor(lon*10), y = floor(lat*10).
Coordinates are whole numbers in 1e-5 degrees (about 1 m) relative to the tile's south-west corner.

{
  "v": 1,
  "s": [[id, unit "k"|"m", name, kind "r"|"p"|"l", [x0, y0, x1, y1, ...], metres?], ...],
        named sections; metres is given only when it isn't a full 1 km / 1 mile (short pieces, loops)
  "n": [[x, y], ...],                                                         route junctions
  "e": [[a, b, metres_x10, [x, y, ...inner points], path?], ...]             route pieces
        (junction to junction); path = index into "p"
  "p": [[path_id, name, kind "r"|"p"], ...]                                    named paths
}

Usage:
  python tile.py cut <area>.json <out_dir>     (reads <area>.json and <area>-graph.json)
  python tile.py merge <out_dir> <in_dir> ...  (merges tiles from several areas)
"""
import json, math, os, sys
from collections import defaultdict

Q = 100000  # 1e-5 degree units


def tkey(lon, lat):
    return math.floor(lon * 10), math.floor(lat * 10)


def rel(lon, lat, k):
    return round(lon * Q) - k[0] * (Q // 10), round(lat * Q) - k[1] * (Q // 10)


def cut(area_json, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    tiles = defaultdict(lambda: {'v': 1, 's': [], 'n': [], 'e': [], 'p': [], '_n': {}, '_p': {}})
    secs = json.load(open(area_json))['features']
    for f in secs:
        c = f['geometry']['coordinates']
        mid = c[len(c) // 2]
        k = tkey(*mid)
        flat = []
        for lon, lat in c:
            flat.extend(rel(lon, lat, k))
        p = f['properties']
        entry = [p['id'], 'k' if p['unit'] == 'km' else 'm', p['name'], {'path': 'p', 'loop': 'l'}.get(p['kind'], 'r'), flat]
        full = 1000.0 if p['unit'] == 'km' else 1609.344
        if p['kind'] == 'loop' or abs(p.get('length_m', full) - full) > 1:
            entry.append(round(p['length_m']))  # real length for short pieces and loops
        tiles[k]['s'].append(entry)
    g = json.load(open(area_json.replace('.json', '-graph.json')))
    nodes = g['nodes']
    paths = g.get('paths', [])
    for a, b, length, inner, *rest in g['edges']:
        pa, pb = nodes[a], nodes[b]
        k = tkey((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
        t = tiles[k]
        ids = []
        for lon, lat in (pa, pb):
            key = rel(lon, lat, k)
            if key not in t['_n']:
                t['_n'][key] = len(t['n'])
                t['n'].append(list(key))
            ids.append(t['_n'][key])
        flat = []
        for lon, lat in inner:
            flat.extend(rel(lon, lat, k))
        pi = rest[0] if rest else -1
        if 0 <= pi < len(paths):
            pid = paths[pi][0]
            if pid not in t['_p']:
                t['_p'][pid] = len(t['p'])
                t['p'].append(list(paths[pi]))
            t['e'].append([ids[0], ids[1], round(length * 10), flat, t['_p'][pid]])
        else:
            t['e'].append([ids[0], ids[1], round(length * 10), flat])
    for k, t in tiles.items():
        t.pop('_n'); t.pop('_p')
        json.dump(t, open(os.path.join(out_dir, f'{k[0]}_{k[1]}.json'), 'w'), separators=(',', ':'))
    print(f'{area_json}: {len(tiles)} tiles', file=sys.stderr)


def merge(out_dir, in_dirs):
    os.makedirs(out_dir, exist_ok=True)
    names = sorted({f for d in in_dirs for f in os.listdir(d) if f.endswith('.json')})
    index = []
    for name in names:
        merged = {'v': 1, 's': [], 'n': [], 'e': [], 'p': []}
        seen_s, node_ix, seen_e, path_ix = set(), {}, set(), {}
        for d in in_dirs:
            p = os.path.join(d, name)
            if not os.path.exists(p):
                continue
            t = json.load(open(p))
            for s in t['s']:
                if s[0] not in seen_s:
                    seen_s.add(s[0])
                    merged['s'].append(s)
            local = []
            for xy in t['n']:
                key = tuple(xy)
                if key not in node_ix:
                    node_ix[key] = len(merged['n'])
                    merged['n'].append(xy)
                local.append(node_ix[key])
            plocal = []
            for pth in t.get('p', []):
                if pth[0] not in path_ix:
                    path_ix[pth[0]] = len(merged['p'])
                    merged['p'].append(pth)
                plocal.append(path_ix[pth[0]])
            for a, b, length, inner, *rest in t['e']:
                na, nb = local[a], local[b]
                ek = (min(na, nb), max(na, nb), length)
                if ek in seen_e:
                    continue
                seen_e.add(ek)
                merged['e'].append([na, nb, length, inner] + ([plocal[rest[0]]] if rest else []))
        json.dump(merged, open(os.path.join(out_dir, name), 'w'), separators=(',', ':'))
        x, y = name[:-5].split('_')
        index.append([int(x), int(y), len(merged['s'])])
    json.dump({'v': 1, 'built': __import__('datetime').datetime.utcnow().strftime('%Y-%m-%d %H:%M'), 'tile_deg': 0.1, 'tiles': index}, open(os.path.join(out_dir, 'index.json'), 'w'), separators=(',', ':'))
    print(f'merged {len(names)} tiles', file=sys.stderr)


if __name__ == '__main__':
    if sys.argv[1] == 'cut':
        cut(sys.argv[2], sys.argv[3])
    else:
        merge(sys.argv[2], sys.argv[3:])
