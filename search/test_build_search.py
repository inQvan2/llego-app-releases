"""python3 -m unittest discover search"""
import pathlib
import tempfile
import unittest

import build_search

M = build_search.METRE

# Two streets crossing a double avenue, a bridge over one of them, and the same street name in a far town.
NODES = {
    1: (23.0, -82.0), 2: (23.0, -82.0 + 20 * M),  # L with both sides of 23
    3: (23.0 + 100 * M, -82.0), 4: (23.0 + 100 * M, -82.0 + 20 * M),  # M with both sides of 23
    5: (23.0 - 100 * M, -82.0), 6: (23.0 - 100 * M, -82.0 + 20 * M),
    7: (23.0, -82.0 - 300 * M), 8: (23.0, -82.0 + 300 * M),
    9: (23.0 + 100 * M, -82.0 - 300 * M), 10: (23.0 + 100 * M, -82.0 + 300 * M),
    11: (23.0 + 50 * M, -82.0 - 300 * M), 12: (23.0 + 50 * M, -82.0 + 300 * M),  # the bridge shares no node
    21: (21.0, -77.0), 22: (21.0, -77.0 + 300 * M),
}
WAYS = [
    ([5, 1, 3], {"highway": "primary", "name": "Calle 23", "alt_name": "La Rampa"}),
    ([6, 2, 4], {"highway": "primary", "name": "Calle 23"}),
    ([7, 1, 2, 8], {"highway": "residential", "name": "Calle L"}),
    ([9, 3, 4, 10], {"highway": "residential", "name": "Calle M"}),
    ([11, 12], {"highway": "primary", "name": "Avenida Salvador Allende (Carlos III)", "bridge": "yes"}),
    ([21, 22], {"highway": "residential", "name": "Calle 23"}),
    ([7, 8, 10], {}),  # the outline of a park, with its name in the relation
]
PLACES = [
    ((23.0 + 10 * M, -82.0), {"amenity": "ice_cream", "name": "Coppelia"}),
    ((23.0 + 30 * M, -82.0), {"amenity": "ice_cream", "name": "Coppelia"}),  # drawn twice
    ((23.0, -82.0 + 200 * M), {"amenity": "pharmacy"}),
    ((23.0, -82.0 + 210 * M), {"amenity": "bench"}),
    ((23.0, -82.001), {"place": "suburb", "name": "Vedado"}),
    ((21.0, -77.001), {"place": "town", "name": "Guáimaro"}),
]


def osm():
    out = ['<osm version="0.6">']

    def tags(t):
        return "".join(f'<tag k="{k}" v="{v}"/>' for k, v in t.items())

    out += [f'<node id="{i}" version="1" lat="{a:.7f}" lon="{o:.7f}"/>' for i, (a, o) in NODES.items()]
    out += [f'<node id="{i}" version="1" lat="{a:.7f}" lon="{o:.7f}">{tags(t)}</node>'
            for i, ((a, o), t) in enumerate(PLACES, 100)]
    out += [f'<way id="{i}" version="1">{"".join(f"<nd ref=\"{n}\"/>" for n in nodes)}{tags(t)}</way>'
            for i, (nodes, t) in enumerate(WAYS, 1)]
    out.append('<relation id="1" version="1"><member type="way" ref="7" role="outer"/>'
               f'{tags({"type": "multipolygon", "leisure": "park", "name": "Parque Central"})}</relation>')
    return "".join(out) + "</osm>"


class BuildSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        source = pathlib.Path(cls.dir.name, "small.osm")
        source.write_text(osm())
        cls.db = build_search.build(str(source), str(pathlib.Path(cls.dir.name, "small.sqlite")), "2026-01-01")

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.dir.cleanup()

    def rows(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def street(self, name, area):
        return self.rows("SELECT id FROM streets WHERE name = ? AND area = ?", name, area)[0][0]

    def test_the_sides_of_an_avenue_are_one_street_and_another_town_has_its_own(self):
        self.assertEqual(self.rows("SELECT said, area FROM streets WHERE name = 'Calle 23' ORDER BY area"),
                         [("23", "Guáimaro"), ("23", "Vedado")])

    def test_a_double_avenue_has_one_corner_per_street_in_both_directions(self):
        a, b = self.street("Calle 23", "Vedado"), self.street("Calle L", "Vedado")
        for pair in ((a, b), (b, a)):
            found = self.rows("SELECT lat, lon FROM corners WHERE a = ? AND b = ?", *pair)
            self.assertEqual(len(found), 1)
            self.assertLess(build_search.metres(found[0], (23.0, -82.0 + 10 * M)), 5)

    def test_a_bridge_is_not_a_corner(self):
        bridge = self.street("Avenida Salvador Allende (Carlos III)", "Vedado")
        self.assertEqual(self.rows("SELECT * FROM corners WHERE a = ?", bridge), [])

    def test_places_are_found_by_any_of_their_names_without_accents(self):
        def find(text):
            return {tuple(r) for r in self.rows("SELECT kind, ref FROM names WHERE names MATCH ?", f'"{text}"')}
        self.assertEqual(find("rampa"), {("street", self.street("Calle 23", "Vedado"))})
        self.assertEqual(find("carlos iii"),
                         {("street", self.street("Avenida Salvador Allende (Carlos III)", "Vedado"))})
        self.assertEqual(len(find("guaimaro")), 1)

    def test_places_drawn_as_points_relations_or_twice(self):
        self.assertEqual(self.rows("SELECT name, kind, area FROM places WHERE area = 'Vedado' ORDER BY name"),
                         [("Coppelia", "Heladería", "Vedado"), ("Farmacia", "Farmacia", "Vedado"),
                          ("Parque Central", "Parque", "Vedado")])

    def test_what_is_missing_stops_the_publication(self):
        self.assertIn("Coppelia", build_search.missing(self.db))  # this one is not in Havana

    def test_names_as_the_app_reads_them(self):
        self.assertEqual(build_search.said("Avenida Salvador Allende (Carlos III)"), "Carlos III")
        self.assertEqual(build_search.said("Calle 23 (La Rampa)"), "23")
        self.assertEqual(build_search.plain("  Peñalver  Güira "), "penalver guira")


if __name__ == "__main__":
    unittest.main()
