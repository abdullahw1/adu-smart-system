import os
import tempfile
import unittest

import numpy as np

from identity import Face, Gallery, Identifier, Settings, is_quality
from store import Store

RNG = np.random.default_rng(7)


def person():
    v = RNG.normal(size=128)
    return v / np.linalg.norm(v)


def view(base, noise=0.6):
    """Another photo of the same person: similarity to base about 0.6-0.7."""
    v = base + RNG.normal(size=128) * noise / np.sqrt(128) * 1.6
    return v / np.linalg.norm(v)


def face(vec, score=0.95, box=(0.4, 0.2, 0.5, 0.4)):
    return Face(box, score, vec, None, f'k{RNG.integers(1e9)}')


def run(identifier, frames, camera='cam_03', fps=3, start=0.0):
    out = []
    for n, faces in enumerate(frames):
        out = identifier.update(camera, start + n / fps, faces)
    return out


class Quality(unittest.TestCase):
    def test_clear_vs_poor_faces(self):
        s = Settings()
        self.assertTrue(is_quality(face(person()), s))
        self.assertFalse(is_quality(face(person(), score=0.85), s))                    # unsure detection
        self.assertFalse(is_quality(face(person(), box=(0.4, 0.0, 0.5, 0.2)), s))     # cut off at the top
        self.assertFalse(is_quality(face(person(), box=(0.4, 0.2, 0.42, 0.25)), s))   # tiny


class NewFaces(unittest.TestCase):
    def test_unknown_face_gets_one_id_after_a_few_clear_views(self):
        ident, alice = Identifier(), person()
        out = run(ident, [[face(view(alice))]] * 2)
        self.assertEqual(out[0]['caption'], 'Face')  # not yet
        out = run(ident, [[face(view(alice))]] * 10, start=1)
        self.assertEqual(out[0]['caption'], 'face_0001')
        self.assertEqual(list(ident.gallery.samples), ['face_0001'])
        self.assertEqual([e[0] for e in ident.events if e[0] == 'new'], ['new'])

    def test_glimpse_or_poor_faces_create_nothing(self):
        ident = Identifier()
        run(ident, [[face(view(person()))]] * 2)                     # seen twice, then gone
        run(ident, [[face(view(person()), score=0.85)]] * 20, start=5)  # never clear
        self.assertEqual(ident.gallery.samples, {})

    def test_detections_below_min_face_are_ignored(self):
        # Recorded case: a hand, a phone and a hoodie logo scored 0.71-0.77.
        self.assertEqual(run(Identifier(), [[face(person(), score=0.75)]] * 10), [])

    def test_returning_person_is_recognised_after_a_moment_of_clear_views(self):
        ident, alice = Identifier(), person()
        run(ident, [[face(view(alice))]] * 10)
        out = run(ident, [[face(view(alice), score=0.82)]] * 6, start=60)  # unclear faces decide nothing
        self.assertEqual(out[0]['caption'], 'Face')
        out = run(ident, [[face(view(alice, 0.4))] for _ in range(9)], start=62)  # 3 s of clear faces
        self.assertEqual(out[0]['caption'], 'face_0001')
        self.assertEqual(list(ident.gallery.samples), ['face_0001'])  # no duplicate made

    def test_two_people_get_two_ids(self):
        ident, alice, bob = Identifier(), person(), person()
        a, b = (0.1, 0.2, 0.2, 0.4), (0.6, 0.2, 0.7, 0.4)
        out = run(ident, [[face(view(alice), box=a), face(view(bob), box=b)]] * 10)
        self.assertEqual(sorted(o['caption'] for o in out), ['face_0001', 'face_0002'])

    def test_stranger_is_not_given_a_known_name(self):
        gallery = Gallery()
        alice = person()
        gallery.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        out = run(Identifier(gallery), [[face(view(person()))]] * 10)
        self.assertNotIn('Alice', {o['caption'] for o in out})


class Tracks(unittest.TestCase):
    def test_one_bad_frame_does_not_relabel(self):
        gallery = Gallery()
        alice, bob = person(), person()
        gallery.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        gallery.load('face_0002', [view(bob) for _ in range(5)], 'Bob')
        ident = Identifier(gallery)
        frames = [[face(view(alice))]] * 8 + [[face(view(bob))]] + [[face(view(alice))]] * 2
        for n, faces in enumerate(frames):
            out = ident.update('cam_01', n / 3, faces)
            self.assertEqual(out[0]['caption'], 'Alice' if n >= 7 else 'Face', n)  # named after 1.5 s + 3 agreeing faces

    def test_someone_else_in_the_box_loses_the_label(self):
        gallery = Gallery()
        alice = person()
        gallery.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        ident = Identifier(gallery)
        run(ident, [[face(view(alice))]] * 8)
        out = run(ident, [[face(view(person()))]] * 6, start=8 / 3)  # same box, other person
        self.assertNotEqual(out[0]['caption'], 'Alice')

    def test_gallery_is_capped_and_keeps_variety(self):
        g, alice = Gallery(), person()
        dropped = [g.add('face_0001', view(alice), 5, f'k{n}') for n in range(8)]
        self.assertEqual(len(g.samples['face_0001']), 5)
        self.assertEqual(len(g.keys['face_0001']), 5)
        self.assertEqual(sum(d is not None for d in dropped), 3)


class Drift(unittest.TestCase):
    def test_borderline_match_does_not_pollute_a_gallery(self):
        # Nov 2026: a stranger scored 0.37 against Salehah (the old match threshold was 0.36). His clear faces
        # then joined her gallery one by one, each matching the polluted gallery better than the last.
        alice = person()
        g = Gallery()
        g.load('face_0001', [view(alice) for _ in range(20)], 'Alice')
        ident = Identifier(g)
        for _ in range(100):  # a stranger in the doubtful band, like him: above `floor`, well below `certain`
            other = person()
            other -= (other @ alice) * alice
            stranger = 0.5 * alice + np.sqrt(0.75) * other / np.linalg.norm(other)
            frames = [[face(view(stranger, 0.3))] for _ in range(90)]  # 30 s in front of the camera
            score = float(np.median(g.per_probe([f[0].embedding for f in frames])['face_0001']))
            if Settings().floor <= score <= 0.42:  # he was 0.37
                break
        self.assertTrue(Settings().floor <= score <= 0.42, score)  # the case that went wrong
        run(ident, frames)
        self.assertEqual(len(g.samples['face_0001']), 20)  # nothing of his joined Alice
        self.assertNotIn('Alice', {o['caption'] for o in ident.update('cam_03', 31, frames[-1])})  # nor is he called Alice


class Certainty(unittest.TestCase):
    def test_new_id_is_discarded_when_the_track_proves_to_be_known(self):
        # Alice turns up at a bad angle: not certain at first, so she gets a new id; once she
        # faces the camera the track matches her with certainty and the new id goes away.
        alice = person()
        g = Gallery()
        g.load('face_0001', [view(alice) for _ in range(10)], 'Alice')
        ident = Identifier(g)
        for _ in range(100):  # her at an angle the model is unsure about
            other = person()
            other -= (other @ alice) * alice
            odd = 0.5 * alice + np.sqrt(0.75) * other / np.linalg.norm(other)
            frames = [[face(view(odd, 0.2))] for _ in range(6)]
            if np.median(g.per_probe([f[0].embedding for f in frames])['face_0001']) < Settings().certain:
                break
        out = run(ident, frames)
        self.assertEqual(out[0]['caption'], 'face_0002')
        out = run(ident, [[face(view(alice, 0.4))] for _ in range(30)], start=2)
        self.assertEqual(out[0]['caption'], 'Alice')
        self.assertIn(('discard', 'face_0002'), ident.events)
        self.assertEqual(sorted(g.samples), ['face_0001'])

    def test_one_person_split_in_two_ids_is_still_recognised(self):
        # Duplicates waiting to be merged must not block each other as "runner-up".
        alice = person()
        g = Gallery()
        g.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        g.load('face_0002', [view(alice) for _ in range(5)])
        out = run(Identifier(g), [[face(view(alice))]] * 12)
        self.assertIn(out[0]['caption'], ('Alice', 'face_0002'))
        self.assertEqual(len(g.samples), 2)

    def test_two_close_identities_make_a_new_id_rather_than_guess(self):
        alice, bob = person(), person()
        twin = (alice + bob) / np.linalg.norm(alice + bob)  # equally like both
        g = Gallery()
        g.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        g.load('face_0002', [view(bob) for _ in range(5)], 'Bob')
        out = run(Identifier(g), [[face(view(twin, 0.2))]] * 8)
        self.assertEqual(out[0]['caption'], 'face_0003')

    def test_one_person_is_not_two_faces_on_one_camera(self):
        alice = person()
        g = Gallery()
        g.load('face_0001', [view(alice) for _ in range(5)], 'Alice')
        a, b = (0.1, 0.2, 0.2, 0.4), (0.6, 0.2, 0.7, 0.4)
        out = run(Identifier(g), [[face(view(alice), box=a), face(view(alice), box=b)]] * 12)
        self.assertEqual(sum(o['caption'] == 'Alice' for o in out), 1)


class Library(unittest.TestCase):
    def test_ids_come_from_the_library_so_the_app_and_service_never_clash(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            store.add_identity('face_0007', 1.0)
            g = Gallery()
            store.load_into(g)
            g.allocate = store.next_id
            self.assertEqual(g.new_id(), 'face_0008')
            store.db.execute("UPDATE meta SET v = '12' WHERE k = 'last_id'")  # the app took 9-12 meanwhile
            self.assertEqual(g.new_id(), 'face_0013')


    def test_store_round_trip_name_merge_forget_expire(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            for identity in ('face_0001', 'face_0002', 'face_0003'):
                store.add_identity(identity, 100.0)
                store.add_sample(identity, identity + '-a', 100.0, 'cam_01', 0.95, person())
            v = store.version()
            self.assertTrue(store.name('face_0001', 'Alice'))
            self.assertGreater(store.version(), v)
            self.assertTrue(store.merge('face_0002', 'face_0001'))
            g = Gallery()
            store.load_into(g)
            self.assertEqual(g.label('face_0001'), 'Alice')
            self.assertEqual(len(g.samples['face_0001']), 2)
            self.assertNotIn('face_0002', g.samples)
            self.assertEqual(g.new_id(), 'face_0004')  # ids are never reused
            self.assertEqual(store.expire(days=1, now=100.0 + 2 * 86400), ['face_0003'])  # named ones stay
            self.assertEqual([r['id'] for r in store.identities()], ['face_0001'])
            self.assertTrue(store.forget('face_0001'))
            self.assertFalse(os.path.exists(os.path.join(folder, 'thumbs', 'face_0001')))
            g = Gallery()
            store.load_into(g)
            self.assertEqual(g.new_id(), 'face_0004')  # still not reused with every id deleted
            store.add_sample('face_0001', 'late', 200.0, 'cam_01', 0.95, person())  # deleted meanwhile: ignored
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM samples').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
