"""
Which member cities outside the UK still need map sections (Jared, 22 Dec 2026).

Reads the cities members have picked (Supabase map_city_requests(), names only), drops the ones in
built-cities.json, and prints up to N as JSON for the workflow matrix:
[{"name": "Austin, TX", "slug": "austin-tx", "pbf": "<geofabrik url>", "bbox": "minlon,minlat,maxlon,maxlat"}]

Each city gets a box about 30 km across, cut from its state's, province's or country's Geofabrik extract.
"""
import json, re, sys, urllib.request

SUPABASE = 'https://ydwwwpbbpuquylmpewok.supabase.co'
KEY = 'sb_publishable_sd7YffvVK6HH8SGftETXqQ_9_c6U7K4'  # public key, same as the website
GEOFABRIK = 'https://download.geofabrik.de'


def slug(s):
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')


def pbf_for(region, country):
    if country == 'US':
        return f'{GEOFABRIK}/north-america/us/{slug(region)}-latest.osm.pbf'
    if country == 'CA':
        return f'{GEOFABRIK}/north-america/canada/{slug(region)}-latest.osm.pbf'
    return f'{GEOFABRIK}/europe/ireland-and-northern-ireland-latest.osm.pbf'


def main(limit):
    req = urllib.request.Request(f'{SUPABASE}/rest/v1/rpc/map_city_requests', data=b'{}', method='POST',
                                 headers={'apikey': KEY, 'Authorization': f'Bearer {KEY}', 'Content-Type': 'application/json'})
    wanted = json.load(urllib.request.urlopen(req, timeout=60)) or []
    places = json.load(open('tools/places.json'))
    built = set(json.load(open('built-cities.json')))
    todo = []
    # Ireland is small enough to do whole, like the UK: as soon as one member there joins, build the
    # whole island and keep only the tiles the UK map doesn't already cover (Northern Ireland).
    if 'ireland' not in built and any(places.get(n, [0, 0, '', ''])[3] == 'IE' for n in wanted):
        todo.append({'name': 'ireland', 'slug': 'ireland', 'pbf': f'{GEOFABRIK}/europe/ireland-and-northern-ireland-latest.osm.pbf',
                     'bbox': '-10.70,51.35,-5.90,55.45'})
    for name in sorted(wanted):
        if places.get(name, [0, 0, '', ''])[3] == 'IE':
            continue  # covered by the whole-Ireland build
        if name in built or name not in places:
            continue
        lat, lon, region, country = places[name]
        dlat, dlon = 0.14, 0.18  # about 15 km each way
        todo.append({'name': name, 'slug': slug(name), 'pbf': pbf_for(region, country),
                     'bbox': f'{lon - dlon:.3f},{lat - dlat:.3f},{lon + dlon:.3f},{lat + dlat:.3f}'})
        if len(todo) >= limit:
            break
    print(json.dumps(todo))


if __name__ == '__main__':
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 3)
