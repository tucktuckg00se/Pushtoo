"""A mirror of one INTERSECT instance's state, fed by the client's OSC messages
(INTERSECT docs/remote-control-protocol.md). Plain data, no I/O."""

import struct
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Slice:
    index: int
    sample_id: int
    start: int
    end: int
    note: int
    high_note: int
    root_note: int
    argb: int
    lock_mask: int


@dataclass(frozen=True)
class Sample:
    index: int
    sample_id: int
    start: int
    frames: int
    name: str


@dataclass(frozen=True)
class ParamInfo:
    field: int
    name: str
    group: str
    unit: str
    minimum: float
    maximum: float
    step: float
    choices: tuple[str, ...]
    levels: int  # 1 = sample, 2 = slice
    lockable: bool

    @property
    def sample_level(self) -> bool:
        return bool(self.levels & 1)

    @property
    def slice_level(self) -> bool:
        return bool(self.levels & 2)


@dataclass(frozen=True)
class FileEntry:
    kind: str  # "dir", "audio" or "preset"
    name: str
    path: str


@dataclass(frozen=True)
class Listing:
    entries: tuple[FileEntry, ...]
    directory: str  # "" for the top-level places
    parent: str  # "" when the parent is the places


RGB = tuple[int, int, int]


def int32s(blob: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(blob) // 4}i", blob[: len(blob) // 4 * 4]))


@dataclass
class Session:
    num_slices: int = 0
    selected_slice: int = -1
    selected_sample: int = -1
    root_note: int = 36
    loaded: bool = False
    missing: bool = False
    total_frames: int = 0
    sample_rate: float = 44100.0
    num_samples: int = 0
    lazy_chop: bool = False
    follow_midi: bool = False
    snap_zero: bool = False
    version: int = 0

    samples_by_index: dict[int, Sample] = field(default_factory=dict)
    slices_by_index: dict[int, Slice] = field(default_factory=dict)
    # (scope, field) -> (value, locked). Scope "slice" is the selected slice, "sample"
    # the selected sample: INTERSECT streams values for those two only.
    params: dict[tuple[str, int], tuple[float, bool]] = field(default_factory=dict)
    param_infos: list[ParamInfo] = field(default_factory=list)
    infos_pending: list[ParamInfo] = field(default_factory=list)

    status: str = ""
    status_warning: bool = False
    stems: str = "idle"
    stems_progress: float = 0.0
    audition: str = "idle"
    audition_path: str = ""

    peaks: tuple[int, int, bytes] | None = None  # start, end, int8 (min, max) pairs
    playheads: list[int] = field(default_factory=list)
    chop_pos: int = -1
    chop_slice: int = -1
    chop_positions: list[int] = field(default_factory=list)
    chop_analyzing: bool = False

    # Folder listings by the path they were asked for ("" = places); the client fills them.
    listings: dict[str, Listing] = field(default_factory=dict)
    theme_name: str = ""
    theme: dict[str, RGB] = field(default_factory=dict)  # INTERSECT's colours by key

    # Derived lists

    @property
    def slices(self) -> list[Slice]:
        return [s for i in range(self.num_slices) if (s := self.slices_by_index.get(i))]

    @property
    def samples(self) -> list[Sample]:
        return [s for i in range(self.num_samples) if (s := self.samples_by_index.get(i))]

    def slice(self, index: int) -> Slice | None:
        return self.slices_by_index.get(index) if 0 <= index < self.num_slices else None

    def slice_for_note(self, note: int) -> Slice | None:
        return next((s for s in self.slices if s.note <= note <= s.high_note), None)

    def sample_by_id(self, sample_id: int) -> Sample | None:
        return next((s for s in self.samples if s.sample_id == sample_id), None)

    def info(self, field_id: int) -> ParamInfo | None:
        return next((p for p in self.param_infos if p.field == field_id), None)

    # OSC

    def apply(self, address: str, args: list) -> str | None:
        """Apply one server message (address without the /intersect/ prefix). Returns
        what to redraw: "state" after a batch, "screen" for playheads and peaks,
        or None. (Folder listings are assembled by the client.)"""
        if address == "state/global" and len(args) >= 12:
            (
                self.num_slices,
                self.selected_slice,
                self.selected_sample,
                self.root_note,
                loaded,
                missing,
                self.total_frames,
                rate,
                self.num_samples,
                lazy,
                follow,
                snap,
            ) = args[:12]
            self.loaded, self.missing = bool(loaded), bool(missing)
            self.sample_rate = float(rate) or 44100.0
            self.lazy_chop, self.follow_midi, self.snap_zero = bool(lazy), bool(follow), bool(snap)
        elif address == "state/sample" and len(args) >= 5:
            self.samples_by_index[args[0]] = Sample(*args[:5])
        elif address == "state/slice" and len(args) >= 10:
            index, sample_id, start, end, note, high, root, argb, lo, hi = args[:10]
            mask = (lo & 0xFFFFFFFF) | ((hi & 0xFFFFFFFF) << 32)
            argb &= 0xFFFFFFFF
            self.slices_by_index[index] = Slice(
                index, sample_id, start, end, note, high, root, argb, mask
            )
        elif address == "state/param" and len(args) >= 5:
            scope, _id, field_id, value, locked = args[:5]
            self.params[(scope, field_id)] = (float(value), bool(locked))
        elif address == "state/status" and len(args) >= 2:
            self.status, self.status_warning = args[0], bool(args[1])
        elif address == "state/stems" and len(args) >= 2:
            self.stems, self.stems_progress = args[0], float(args[1])
        elif address == "state/audition" and len(args) >= 3:
            self.audition, self.audition_path = args[0], args[2]
        elif address == "state/sync":
            self.version = args[0] if args else self.version
            return "state"
        elif address == "param/info" and len(args) >= 10:
            choices = tuple(c for c in args[7].split(";") if c) if args[7] else ()
            self.infos_pending.append(
                ParamInfo(
                    args[0],
                    args[1],
                    args[2],
                    args[3],
                    float(args[4]),
                    float(args[5]),
                    float(args[6]),
                    choices,
                    args[8],
                    bool(args[9]),
                )
            )
        elif address == "param/info/end":
            self.param_infos, self.infos_pending = self.infos_pending, []
            return "state"
        elif address == "peaks" and len(args) >= 4:
            self.peaks = (args[1], args[2], args[3])
            return "screen"
        elif address == "playheads" and len(args) >= 1:
            self.playheads = int32s(args[0])
            self.chop_pos = args[1] if len(args) > 1 else -1
            return "screen"
        elif address == "chop/analyzing" and args:
            self.chop_slice, self.chop_analyzing, self.chop_positions = args[0], True, []
            return "screen"
        elif address == "chop/preview" and len(args) >= 2:
            self.chop_slice, self.chop_analyzing = args[0], False
            self.chop_positions = int32s(args[1])
            return "screen"
        elif address == "state/theme" and len(args) >= 3:
            keys = [k for k in args[1].split(";") if k]
            colours = int32s(args[2])
            self.theme_name = args[0]
            self.theme = {
                key: ((argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF)
                for key, argb in zip(keys, colours, strict=False)
            }
        return None
