"""The offline search index of Cuba: places, streets and street corners, in one SQLite file.

Usage: build_search.py <cuba.osm.pbf> <cuba-search.sqlite> [<OSM date>]

Corners are the nodes two streets share, not streets that pass close: a bridge over a street is not a corner.
"""
import collections
import math
import pathlib
import re
import sqlite3
import sys
import unicodedata

import osmium

FORMAT = 1
ATTRIBUTION = "© colaboradores de OpenStreetMap (ODbL)"

# What a rider would call each kind of place, by OSM value.
KIND = {
    "beverages": "Bebidas", "guest_house": "Hostal", "hostel": "Hostal", "chalet": "Hostal", "apartment": "Hostal",
    "hotel": "Hotel", "motel": "Hotel", "bus_stop": "Parada de guagua", "bus_station": "Terminal de ómnibus",
    "taxi": "Taxis", "restaurant": "Restaurante", "fast_food": "Comida rápida", "food_court": "Restaurante",
    "school": "Escuela", "kindergarten": "Círculo infantil", "language_school": "Escuela", "car_repair": "Taller",
    "tyres": "Ponchera", "cafe": "Cafetería", "government": "Oficina pública", "townhall": "Gobierno",
    "courthouse": "Tribunal", "company": "Empresa", "convenience": "Tienda", "supermarket": "Supermercado",
    "department_store": "Tienda", "mall": "Centro comercial", "kiosk": "Quiosco", "marketplace": "Mercado",
    "greengrocer": "Mercado", "bar": "Bar", "pub": "Bar", "bakery": "Panadería", "monument": "Monumento",
    "memorial": "Monumento", "castle": "Fortaleza", "fort": "Fortaleza", "ruins": "Ruinas", "artwork": "Escultura",
    "viewpoint": "Mirador", "park": "Parque", "playground": "Parque infantil", "garden": "Jardín",
    "nature_reserve": "Reserva natural", "mobile_phone": "Taller de celulares", "diplomatic": "Embajada",
    "embassy": "Embajada", "travel_agency": "Agencia de viajes", "dormitory": "Residencia", "doctors": "Consultorio",
    "clinic": "Policlínico", "hospital": "Hospital", "pharmacy": "Farmacia", "dentist": "Clínica dental",
    "veterinary": "Veterinaria", "hairdresser": "Peluquería", "beauty": "Salón de belleza",
    "place_of_worship": "Iglesia", "telecommunication": "Oficina de Etecsa", "fuel": "Gasolinera", "museum": "Museo",
    "bank": "Banco", "atm": "Cajero", "bureau_de_change": "Casa de cambio", "butcher": "Carnicería",
    "police": "Policía", "fire_station": "Bomberos", "electronics": "Electrónica", "nightclub": "Discoteca",
    "clothes": "Ropa", "shoes": "Zapatería", "parking": "Parqueo", "photo": "Fotografía", "ice_cream": "Heladería",
    "theatre": "Teatro", "cinema": "Cine", "arts_centre": "Casa de cultura", "community_centre": "Centro comunitario",
    "university": "Universidad", "college": "Instituto", "post_office": "Correos", "car_parts": "Piezas",
    "motorcycle_repair": "Taller de motos", "motorcycle": "Motos", "bicycle": "Bicicletas",
    "charging_station": "Punto de carga", "confectionery": "Dulcería", "pastry": "Dulcería", "hardware": "Ferretería",
    "library": "Biblioteca", "books": "Librería", "gallery": "Galería", "stadium": "Estadio",
    "sports_centre": "Centro deportivo", "pitch": "Terreno deportivo", "swimming_pool": "Piscina", "gym": "Gimnasio",
    "fitness_centre": "Gimnasio", "attraction": "Atracción", "zoo": "Zoológico", "aquarium": "Acuario",
    "theme_park": "Parque de diversiones", "grave_yard": "Cementerio", "cemetery": "Cementerio", "marina": "Marina",
    "ferry_terminal": "Embarcadero", "aerodrome": "Aeropuerto", "station": "Estación de tren",
    "halt": "Estación de tren", "beach": "Playa", "peak": "Loma", "cave_entrance": "Cueva", "lighthouse": "Faro",
    "neighbourhood": "Reparto", "quarter": "Reparto", "suburb": "Barrio", "town": "Pueblo", "village": "Pueblo",
    "hamlet": "Caserío", "city": "Ciudad", "island": "Isla", "islet": "Cayo",
}
# OSM keys that make a named thing a place, the most telling first, and what it is when its value is not in KIND.
KEYS = {
    "place": None, "amenity": "Lugar", "healthcare": "Centro de salud", "shop": "Tienda", "tourism": "Lugar",
    "leisure": "Lugar", "historic": "Lugar histórico", "office": "Oficina", "craft": "Taller", "aeroway": None,
    "railway": None, "natural": None, "man_made": None, "landuse": None, "highway": None,
}
# Worth finding by its kind even when nobody wrote its name.
USEFUL = {"pharmacy", "fuel", "charging_station", "atm", "motorcycle_repair", "tyres", "hospital"}
TOWNS = {"neighbourhood", "quarter", "suburb", "town", "village", "hamlet", "city"}
NAME_TAGS = ("alt_name", "old_name", "loc_name", "short_name", "official_name")
NOT_STREETS = {"proposed", "construction", "bus_stop", "platform", "services", "rest_area"}

METRE = 1 / 111_320  # in degrees of latitude


def metres(a, b):
    x = (a[1] - b[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(a[0] - b[0], x) / METRE


def plain(text):
    text = unicodedata.normalize("NFD", text.lower())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def bare(name):
    """«Calle 23» without «Calle». Same rule as the app (address_query.dart)."""
    return re.sub(r"^(calle|avenida|ave?\.?)\s+", "", name.strip(), flags=re.I)


def said(name):
    """A street as people say it. Same rule as the app (address_query.dart)."""
    main, alt = pieces(name)
    text = main if not alt or re.match("calle ", main, re.I) else alt
    return re.sub("^calle ", "", text, flags=re.I)


def pieces(name):
    m = re.match(r"^(.*?)\s*\((.+)\)$", name)
    return (m[1], m[2]) if m else (name, None)


def all_names(name, tags):
    """Every way to write it, once each: the FTS index ignores accents and case."""
    texts = [name, *pieces(name)]
    for tag in NAME_TAGS:
        texts += tags.get(tag, "").split(";")
    out = {}
    for text in texts:
        for t in (text, bare(text)) if text else ():
            if plain(t):
                out.setdefault(plain(t), t.strip())
    return list(out.values())


class Grid:
    """Points by cell, to look only at the ones around."""

    def __init__(self, cell):
        self.cell, self.cells = cell, collections.defaultdict(list)

    def key(self, at):
        return int(at[0] // self.cell), int(at[1] // self.cell)

    def add(self, at, value):
        self.cells[self.key(at)].append((at, value))

    def around(self, at, rings=1):
        y, x = self.key(at)
        for i in range(y - rings, y + rings + 1):
            for j in range(x - rings, x + rings + 1):
                yield from self.cells.get((i, j), ())

    def nearest(self, at, skip=lambda value: False):
        for rings in (1, 3, 9):
            near = [(metres(at, p), v) for p, v in self.around(at, rings) if not skip(v)]
            if near:
                return min(near, key=lambda n: n[0])[1]
        return None


class Union:
    def __init__(self, n):
        self.of = list(range(n))

    def find(self, i):
        while self.of[i] != i:
            self.of[i] = self.of[self.of[i]]
            i = self.of[i]
        return i

    def join(self, a, b):
        self.of[self.find(a)] = self.find(b)


def kind_of(tags):
    for key, default in KEYS.items():
        value = tags.get(key)
        if value and value != "no" and (label := KIND.get(value, default)):
            return value, label
    return None, None


def name_of(tags):
    return (tags.get("name:es") or tags.get("name") or "").strip()


def read_relations(pbf):
    """Places drawn as several outlines, such as a building with a courtyard."""
    found, member_of = {}, collections.defaultdict(list)
    for o in osmium.FileProcessor(pbf, osmium.osm.RELATION):
        tags = {t.k: t.v for t in o.tags}
        value, label = kind_of(tags)
        if tags.get("type") == "multipolygon" and label and name_of(tags):
            found[o.id] = (name_of(tags), value, label, tags)
            for m in o.members:
                if m.type == "w" and m.role != "inner":
                    member_of[m.ref].append(o.id)
    points = collections.defaultdict(list)
    ways = osmium.filter.IdFilter(member_of).enable_for(osmium.osm.WAY)
    for o in osmium.FileProcessor(pbf, osmium.osm.NODE | osmium.osm.WAY).with_locations().with_filter(
            osmium.filter.EntityFilter(osmium.osm.WAY)).with_filter(ways):
        for relation in member_of[o.id]:
            points[relation] += [(n.lat, n.lon) for n in o.nodes if n.location.valid()]
    return [(*found[r], middle(p)) for r, p in points.items() if p]


def middle(points):
    lats, lons = zip(*points)
    return (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2


def read(pbf):
    """Named places and streets of the extract."""
    places, streets = read_relations(pbf), []
    for o in osmium.FileProcessor(pbf).with_locations().with_filter(osmium.filter.EmptyTagFilter()):
        if o.is_relation():
            continue
        tags = {t.k: t.v for t in o.tags}
        name = name_of(tags)
        if o.is_way():
            nodes = [(n.ref, (n.lat, n.lon)) for n in o.nodes if n.location.valid()]
            if not nodes:
                continue
            if name and tags.get("highway") and tags["highway"] not in NOT_STREETS:
                streets.append((name, tags, nodes))
                continue
            at = middle([p for _, p in nodes])
        else:
            at = o.lat, o.lon
        value, label = kind_of(tags)
        if label and (name or value in USEFUL):
            places.append((name or label, value, label, tags, at))
    return places, streets


def join_streets(ways):
    """Ways people call the same («Calle 23» and «Calle 23 (La Rampa)») that touch or lie within some 400 m are one
    street; the «Calle 23» of another town is not."""
    union, by_name = Union(len(ways)), collections.defaultdict(list)
    for i, (name, _, _) in enumerate(ways):
        by_name[plain(said(name))].append(i)
    for same in by_name.values():
        first = {}  # one way per cell is enough: all the ways of a cell are already joined
        for i in same:
            for _, (lat, lon) in ways[i][2]:
                y, x = int(lat // (400 * METRE)), int(lon // (400 * METRE))
                for cell in ((y + a, x + b) for a in (-1, 0, 1) for b in (-1, 0, 1)):
                    if cell in first:
                        union.join(i, first[cell])
                first.setdefault((y, x), i)
    groups = collections.defaultdict(list)
    for i in range(len(ways)):
        groups[union.find(i)].append(i)
    return list(groups.values())


def merge_corners(points, apart=80):
    """The two or four crossings of a double avenue are one corner."""
    groups = []
    for at in sorted(points):
        group = next((g for g in groups if any(metres(at, p) < apart for p in g)), None)
        group.append(at) if group else groups.append([at])
    return [tuple(sum(v) / len(g) for v in zip(*g)) for g in groups]


def build(pbf, out, date=""):
    places, ways = read(pbf)
    towns = Grid(0.05)
    for name, value, _, _, at in places:
        if value in TOWNS:
            towns.add(at, (name, value))

    def area(at, own=None):
        big = {"town", "city"} if own else TOWNS
        town = towns.nearest(at, lambda t: t[1] not in big or t[0] == own)
        return town and town[0]

    pathlib.Path(out).unlink(missing_ok=True)
    db = sqlite3.connect(out)
    db.executescript("""
        CREATE TABLE places  (id INTEGER PRIMARY KEY, name TEXT, kind TEXT, area TEXT, lat REAL, lon REAL);
        CREATE TABLE streets (id INTEGER PRIMARY KEY, name TEXT, said TEXT, area TEXT, lat REAL, lon REAL);
        CREATE TABLE corners (a INTEGER, b INTEGER, lat REAL, lon REAL);
        CREATE VIRTUAL TABLE names USING fts5(text, kind UNINDEXED, ref UNINDEXED, prefix='1 2 3',
                                              tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """)

    def add_names(kind, ref, texts):
        db.executemany("INSERT INTO names (text, kind, ref) VALUES (?, ?, ?)", [(t, kind, ref) for t in texts])

    seen, n = Grid(250 * METRE), 0
    for name, value, label, tags, at in sorted(places, key=lambda p: (p[4], p[0])):
        # The same place drawn twice, as a point and as a building.
        if any(v == plain(name) and metres(at, p) < 250 for p, v in seen.around(at)):
            continue
        seen.add(at, plain(name))
        n += 1
        db.execute("INSERT INTO places VALUES (?, ?, ?, ?, round(?, 6), round(?, 6))",
                   (n, name, label, area(at, name if value in TOWNS else None), *at))
        add_names("place", n, all_names(name, tags))

    street_of, nodes = {}, collections.defaultdict(set)
    where, called = {}, {}
    for s, group in enumerate(sorted(join_streets(ways), key=lambda g: min(ways[i][2][0] for i in g)), 1):
        name = collections.Counter(ways[i][0] for i in sorted(group)).most_common(1)[0][0]
        points = [p for i in group for p in ways[i][2]]
        mid = tuple(sum(p[1][k] for p in points) / len(points) for k in (0, 1))
        at = min((p[1] for p in points), key=lambda p: metres(p, mid))
        called[s] = plain(said(name))
        db.execute("INSERT INTO streets VALUES (?, ?, ?, ?, round(?, 6), round(?, 6))",
                   (s, name, said(name), area(at), *at))
        texts = {}
        for i in sorted(group):
            for t in all_names(ways[i][0], ways[i][1]):
                texts.setdefault(plain(t), t)
        add_names("street", s, texts.values())
        for ref, at in points:
            nodes[ref].add(s)
            where[ref] = at

    pairs = collections.defaultdict(list)
    for ref, meet in nodes.items():
        for a in meet:
            for b in meet:
                if a < b and called[a] != called[b]:
                    pairs[a, b].append(where[ref])
    for (a, b), points in sorted(pairs.items()):
        for lat, lon in merge_corners(points):
            db.executemany("INSERT INTO corners VALUES (?, ?, round(?, 6), round(?, 6))",
                           [(a, b, lat, lon), (b, a, lat, lon)])

    db.executescript("CREATE INDEX places_kind ON places(kind); CREATE INDEX corners_a ON corners(a, b); CREATE INDEX corners_at ON corners(lat, lon);")
    db.executemany("INSERT INTO meta VALUES (?, ?)",
                   [("format", str(FORMAT)), ("osmDate", date), ("attribution", ATTRIBUTION)])
    db.execute("INSERT INTO names(names) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")
    return db


def corner(db, a, b):
    """Where the streets called [a] and [b] meet in Havana."""
    ids = [[r[0] for r in db.execute("SELECT ref FROM names WHERE names MATCH ? AND kind = 'street'",
                                     (f'"{name}"',)).fetchall()] for name in (a, b)]
    marks = [",".join(map(str, i)) or "0" for i in ids]
    return db.execute(f"SELECT lat, lon FROM corners WHERE a IN ({marks[0]}) AND b IN ({marks[1]})"
                      " AND lat BETWEEN 23.0 AND 23.2 AND lon BETWEEN -82.5 AND -82.2").fetchone()


def missing(db):
    """What riders will surely search and is not there: empty when the index can be published."""
    out = []
    # The ice cream park of 23 y L, not the bus stop beside it.
    if not db.execute("SELECT 1 FROM names JOIN places ON places.id = ref WHERE names MATCH 'coppelia'"
                      " AND names.kind = 'place' AND places.kind != 'Parada de guagua'"
                      " AND lat BETWEEN 23.137 AND 23.142 AND lon BETWEEN -82.387 AND -82.381").fetchone():
        out.append("Coppelia")
    l, m = corner(db, "23", "L"), corner(db, "23", "M")
    if not l:
        out.append("23 y L")
    if not (l and m and metres(l, m) < 600):
        out.append("23 e/ L y M")
    if not corner(db, "Carlos III", "Belascoaín"):
        out.append("Carlos III y Belascoaín")
    return out


if __name__ == "__main__":
    index = build(sys.argv[1], sys.argv[2], *sys.argv[3:4])
    for table in ("places", "streets", "corners", "names"):
        print(table, index.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    print(index.execute("SELECT kind, count(*) FROM places GROUP BY kind ORDER BY 2 DESC").fetchall())
    if gone := missing(index):
        sys.exit(f"Missing from the index: {', '.join(gone)}")
