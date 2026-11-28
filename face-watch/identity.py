"""Face identity rules: per-camera face tracks -> known or new identities.

Pure logic (numpy only, no camera, model or database code) so it can be unit
tested and replayed. Faces arrive per frame as Face(box, score, embedding);
boxes are 0..1 fractions of the frame, embeddings are L2-normalised SFace
vectors (cosine similarity = dot product).

The rule: a wrong name is worse than a duplicate. Every face is a stranger
until it is matched with certainty; when in doubt it gets its own new id,
which the Faces tab offers to merge later.

  * Faces are tracked per camera by box overlap. Only clear faces (high
    detector score, not cut off, big enough) count as evidence; anything else
    is shown as "Face" and decides nothing.
  * A track is judged once it has decide_samples clear faces spread over at
    least decide_span seconds, so one moment (a blur, a turn of the head)
    can't decide anything, and keeps being judged on its latest evidence.
  * Certain match to a known identity: the median of the clear faces' scores
    reaches `certain`, nearly all of them reach `floor`, the runner-up is
    `margin` behind (ids that look like the same person, i.e. duplicates
    waiting to be merged, don't count as runner-up), no other face on the
    same camera holds that identity right now, and all this holds on
    `confirm` clear faces in a row (the track is re-judged on every clear
    face, so one lucky window must not decide).
  * No certain match: the track becomes a new identity (if its faces agree
    with each other). If the same track is later matched with certainty to an
    existing identity, the new one is discarded.
  * A labelled track whose recent clear faces no longer reach `floor` against
    its identity (someone else stepped into the box) loses the label.
  * Galleries only grow from a track's own identity, with clear faces scoring
    at least `grow`, so a stranger can't creep into someone's gallery.

Thresholds come from the house library (Nov 2026, 6 people, 94 samples). One
face at a time, the same person in another session scored 0.27-0.65 and
different people up to 0.54: single faces can't be certain. Per session
(median), the same person scored 0.42-0.56 and different people at most 0.34.
OpenCV's published SFace same-person threshold is 0.363.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np


@dataclass
class Settings:
    min_face: float = 0.8           # faces scoring below this are ignored: on the recording, hands,
                                    # a phone and a hoodie logo scored 0.71-0.77, real faces 0.82+
    min_score: float = 0.9          # detector score for a quality (clear) face
    edge_margin: float = 0.01       # quality faces lie this far (frame fraction) inside the frame
    min_width: float = 0.05         # ... and are at least this wide (32 px on a 640 px stream)
    decide_samples: int = 5         # clear faces before a track is judged ...
    decide_span: float = 1.5        # ... spread over at least this many seconds
    evidence: int = 15              # latest clear faces a track is judged on
    certain: float = 0.45           # median score for a certain match (other people: <= 0.34 per session)
    floor: float = 0.36             # a clear face this low is evidence against; see certain_support
    certain_support: float = 0.8    # share of a track's clear faces that must reach `floor`
    margin: float = 0.12            # the runner-up identity must be this far behind
    confirm: int = 3                # ... on this many clear faces in a row: a track is re-judged on every
                                    # clear face, and one lucky window must not decide
    new_consistency: float = 0.40   # median similarity among a new identity's first faces
    grow: float = 0.5               # a clear face joins its identity's gallery only this close to it. In Nov
                                    # 2026 a stranger matched Salehah at 0.37, joined, and each later photo
                                    # then matched the polluted gallery better (0.44, 0.51 ... 0.85)
    grow_every: float = 2.0         # seconds between gallery additions from one track
    max_gallery: int = 40           # samples kept per identity (most redundant dropped first)
    track_iou: float = 0.2
    track_timeout: float = 1.5      # a track ends after this long unseen


@dataclass
class Face:
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 (fractions)
    score: float
    embedding: np.ndarray                    # normalised
    crop: object = None                      # aligned face image, kept for thumbnails
    key: str = ''                            # storage key for this sample, set by the caller
    t: float = 0.0                           # when it was seen (set by the Identifier)


def is_quality(face: Face, s: Settings) -> bool:
    x1, y1, x2, y2 = face.box
    m = s.edge_margin
    return (face.score >= s.min_score and x2 - x1 >= s.min_width
            and x1 >= m and y1 >= m and x2 <= 1 - m and y2 <= 1 - m)


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def median_pairwise(vectors: list[np.ndarray]) -> float:
    m = np.array(vectors)
    sim = m @ m.T
    return float(np.median(sim[np.triu_indices(len(m), 1)])) if len(m) > 1 else 1.0


class Gallery:
    """Identities and their sample embeddings. Ids look like face_0001."""

    def __init__(self):
        self.samples: dict[str, np.ndarray] = {}  # id -> (n, d)
        self.keys: dict[str, list[str]] = {}      # id -> storage key of each row
        self.names: dict[str, str] = {}
        self.next_number = 1
        self.allocate = None  # optional () -> id from the shared library, so the app and service never clash

    def load(self, identity: str, vectors: list[np.ndarray], name: str | None = None, keys: list[str] | None = None) -> None:
        if len(vectors):
            self.samples[identity] = np.array(vectors, dtype=np.float32)
            self.keys[identity] = list(keys or [''] * len(vectors))
        if name:
            self.names[identity] = name
        if identity.startswith('face_') and identity[5:].isdigit():
            self.next_number = max(self.next_number, int(identity[5:]) + 1)

    def new_id(self) -> str:
        if self.allocate:
            return self.allocate()
        identity = f'face_{self.next_number:04d}'
        self.next_number += 1
        return identity

    def label(self, identity: str) -> str:
        return self.names.get(identity) or identity

    def scores(self, probes: list[np.ndarray]) -> dict[str, float]:
        """Similarity of a set of probe faces to each identity: per probe the
        mean of its 3 best gallery matches, averaged over probes."""
        if not probes or not self.samples:
            return {}
        p = np.array(probes, dtype=np.float32)
        out = {}
        for identity, g in self.samples.items():
            sim = p @ g.T
            k = min(3, sim.shape[1])
            out[identity] = float(np.sort(sim, axis=1)[:, -k:].mean(axis=1).mean())
        return out

    def per_probe(self, probes: list[np.ndarray]) -> dict[str, np.ndarray]:
        """Each probe's score against each identity: the mean of its 3 best gallery matches."""
        if not probes or not self.samples:
            return {}
        p = np.array(probes, dtype=np.float32)
        out = {}
        for identity, g in self.samples.items():
            sim = p @ g.T
            k = min(3, sim.shape[1])
            out[identity] = np.sort(sim, axis=1)[:, -k:].mean(axis=1)
        return out

    def alike(self, a: str, b: str) -> float:
        """How much two identities look like the same person (as the app's duplicate finder scores it)."""
        ga, gb = self.samples.get(a), self.samples.get(b)
        if ga is None or gb is None:
            return 0.0
        sim = ga @ gb.T
        ka, kb = min(3, sim.shape[1]), min(3, sim.shape[0])
        return float((np.sort(sim, axis=1)[:, -ka:].mean() + np.sort(sim.T, axis=1)[:, -kb:].mean()) / 2)

    def add(self, identity: str, vector: np.ndarray, max_size: int, key: str = '') -> str | None:
        """Adds a sample; when the gallery is full, drops the most redundant one
        and returns its key."""
        g = self.samples.get(identity)
        g = vector[None, :].astype(np.float32) if g is None else np.vstack([g, vector[None, :]])
        keys = self.keys.setdefault(identity, []) + [key]
        dropped = None
        if len(g) > max_size:  # drop the sample most similar to the others: keeps variety
            sim = g @ g.T
            np.fill_diagonal(sim, 0)
            index = int(np.argmax(sim.sum(axis=1)))
            g, dropped = np.delete(g, index, axis=0), keys.pop(index)
        self.samples[identity], self.keys[identity] = g, keys
        return dropped

    def remove(self, identity: str) -> None:
        self.samples.pop(identity, None)
        self.keys.pop(identity, None)
        self.names.pop(identity, None)


@dataclass
class Track:
    id: int
    box: tuple
    seen: float
    quality: list = field(default_factory=list)  # latest clear Faces, with .t set
    identity: str | None = None
    provisional: bool = False                    # identity was created by this track and may be discarded
    abandoned: str | None = None                 # a new id this track made, then stopped matching
    streak: tuple = (None, 0)                    # (identity, consecutive certain judgements)
    last_grow: float = -1e9


DUPLICATE = 0.36  # alike() at or above this: probably one person split into two ids (the app's threshold)


class Identifier:
    """Per-camera face tracks + the shared gallery. update() returns display
    objects; storage side effects are reported through `events`:
      ('new', identity, [Face, ...])  a new identity with its first samples
      ('add', identity, Face)         a sample joined an identity's gallery
      ('drop', identity, key)         a stored sample left a full gallery
      ('discard', identity)           a new identity turned out to be a known one: delete it
      ('seen', identity, camera)      an identity was (re)confirmed on a camera
    """

    def __init__(self, gallery: Gallery | None = None, settings: Settings | None = None):
        self.gallery = gallery or Gallery()
        self.settings = settings or Settings()
        self.tracks: dict[str, list[Track]] = {}
        self.next_track = 1
        self.events: list[tuple] = []

    def update(self, camera: str, t: float, faces: list[Face]) -> list[dict]:
        s = self.settings
        tracks = [tr for tr in self.tracks.get(camera, []) if t - tr.seen <= s.track_timeout]
        free = list(tracks)
        objects = []
        for face in (f for f in faces if f.score >= s.min_face):
            best = max(free, key=lambda tr: iou(tr.box, face.box), default=None)
            if best is None or iou(best.box, face.box) < s.track_iou:
                best = Track(self.next_track, face.box, t)
                self.next_track += 1
                tracks.append(best)
            else:
                free.remove(best)
            best.box, best.seen = face.box, t
            if is_quality(face, s):
                face = replace(face, t=t)
                best.quality = (best.quality + [face])[-s.evidence:]
                self._decide(camera, t, best, face, [tr for tr in tracks if tr is not best])
            objects.append(self._object(best))
        self.tracks[camera] = tracks
        return objects

    def certain_match(self, vectors: list[np.ndarray], exclude: set[str] = frozenset()) -> str | None:
        """The identity these clear faces certainly belong to, or None when in any doubt."""
        s = self.settings
        per = {i: v for i, v in self.gallery.per_probe(vectors).items() if i not in exclude}
        if not per:
            return None
        median = {i: float(np.median(v)) for i, v in per.items()}
        best = max(median, key=median.get)
        rivals = [m for i, m in median.items() if i != best and self.gallery.alike(i, best) < DUPLICATE]
        runner_up = max(rivals, default=-1.0)
        if (median[best] >= s.certain and float(np.mean(per[best] >= s.floor)) >= s.certain_support
                and median[best] - runner_up >= s.margin):
            return best
        return None

    def _decide(self, camera: str, t: float, track: Track, face: Face, neighbours: list[Track]) -> None:
        s = self.settings
        q = track.quality
        if len(q) < s.decide_samples or q[-1].t - q[0].t < s.decide_span:
            return
        vectors = [f.embedding for f in q]
        matched = False
        taken = {tr.identity for tr in neighbours if tr.identity}  # one person can't be two faces at once
        exclude = taken | ({track.identity} if track.identity else set())
        if not track.identity or track.provisional:
            match = self._confirmed(track, self.certain_match(vectors, exclude))
            if match:
                self._take(camera, track, match)
                matched = True
            elif track.streak[1]:  # a certain match is building up: don't make a new id meanwhile
                pass
            elif track.identity is None and median_pairwise(vectors) >= s.new_consistency:
                identity = self.gallery.new_id()
                for f in q:
                    self.gallery.add(identity, f.embedding, s.max_gallery, f.key)
                track.identity, track.provisional, track.last_grow = identity, True, t
                self.events.append(('new', identity, list(q)))
                self.events.append(('seen', identity, camera))
                return
        if track.identity and not matched:
            recent = self.gallery.per_probe(vectors[-s.decide_samples:]).get(track.identity)
            if recent is None or float(np.median(recent)) < s.floor:  # forgotten, or someone else now
                match = self._confirmed(track, self.certain_match(vectors[-s.decide_samples:], exclude)) if track.provisional else None
                if match:  # the latest faces are certainly someone known: the new id goes
                    self._take(camera, track, match)
                    return
                if track.provisional:
                    track.abandoned = track.identity
                track.identity, track.provisional, track.quality = None, False, q[-1:]
                return
        # Grow the identity's gallery with this track's clear faces, now and then.
        if track.identity and t - track.last_grow >= s.grow_every:
            own = self.gallery.scores([face.embedding])
            if own and max(own, key=own.get) == track.identity and own[track.identity] >= s.grow:
                dropped = self.gallery.add(track.identity, face.embedding, s.max_gallery, face.key)
                track.last_grow = t
                self.events.append(('add', track.identity, face))
                if dropped:
                    self.events.append(('drop', track.identity, dropped))

    def _confirmed(self, track: Track, match: str | None) -> str | None:
        """Counts consecutive certain judgements; returns the match once there are `confirm` of them."""
        same, n = track.streak
        track.streak = (match, n + 1 if match and match == same else 1 if match else 0)
        return match if match and track.streak[1] >= self.settings.confirm else None

    def _take(self, camera: str, track: Track, identity: str) -> None:
        """Labels a track with a known identity it certainly matches."""
        for made in (track.identity if track.provisional else None, track.abandoned):
            if made and made != identity and made in self.gallery.samples:  # its new id was this known person
                self.gallery.remove(made)
                self.events.append(('discard', made))
        track.abandoned = None
        track.identity, track.provisional, track.streak = identity, False, (None, 0)
        self.events.append(('seen', identity, camera))

    def _object(self, track: Track) -> dict:
        x1, y1, x2, y2 = track.box
        caption = self.gallery.label(track.identity) if track.identity else 'Face'
        box = [round(max(0.0, v), 4) for v in (x1, y1, x2 - x1, y2 - y1)]
        return {'id': f'face-{track.id}', 'label': 'face', 'caption': caption, 'identity': track.identity,
                'score': 1.0, 'box': box}
