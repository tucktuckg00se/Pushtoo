"""INTERSECT mode (Clip button): chop and play the INTERSECT sampler from the Push,
the way Live's Push chops with Simpler.

Pads are slices in the order they sit in the sample, bottom-left first, 64 to a bank
(Octave Up/Down change bank). A pad plays its slice over MIDI, through the DAW like
any other pad, and selects it; everything else goes to INTERSECT over its OSC remote
control, which also streams back the slices, values, waveform and playheads.
"""

import functools
import threading
import time
from collections.abc import Callable

from push2_python import constants as c

from pushtoo.midi.router import MidiRouter
from pushtoo.modes.base import Mode, empty_pad_colors
from pushtoo.modes.intersect.client import IntersectClient
from pushtoo.modes.intersect.params import scale_for, value_text
from pushtoo.modes.intersect.session import RGB, FileEntry, Listing, ParamInfo, Session
from pushtoo.music import note_name
from pushtoo.profiles.schema import IntersectSettings
from pushtoo.ui.controls import COLUMNS, INCREMENTS_PER_STEP, Control, Option, Page

PADS = COLUMNS * COLUMNS
PEAK_WIDTH = 960  # the screen's width: one peak per pixel
MAX_ZOOM = 64  # quarter-octave zoom steps: 2**16 times closer at most
MIN_VIEW_FRAMES = 64
EDGE_PIXELS_PER_STEP = 2  # slice start/end move this many screen pixels per encoder step
BPM_LENGTHS = (  # SET BPM's menu, as in the plugin: the sample or slice lasts this long
    ("16 Bars", 16.0),
    ("8 Bars", 8.0),
    ("4 Bars", 4.0),
    ("2 Bars", 2.0),
    ("1 Bar", 1.0),
    ("1/2 Note", 0.5),
    ("1/4 Note", 0.25),
    ("1/8 Note", 0.125),
    ("1/16 Note", 0.0625),
)
DEFAULT_BPM_LENGTH = 4  # 1 Bar
PARAM_PAGES = {"PITCH": "TIME/PITCH", "FILTER": "FILTER", "AMP": "AMP", "PLAYBACK": "PLAYBACK"}
PAGE_NAMES = ("SLICE", *PARAM_PAGES, "SAMPLES", "BROWSE")  # named as in the plugin
ARROWS = (c.BUTTON_UP, c.BUTTON_DOWN, c.BUTTON_LEFT, c.BUTTON_RIGHT)
OWN_BUTTONS = (c.BUTTON_OCTAVE_UP, c.BUTTON_OCTAVE_DOWN, c.BUTTON_DUPLICATE, *ARROWS)
FIELD_NOTE = 9

# INTERSECT's theme on the Push. LEDs: its 16 slice colours, its accent and its brightest
# text, in palette slots push2-python and Pushtoo's own theme leave free.
SLICE_COLORS = 16
FIRST_LED_SLOT = 30
ACCENT_LED, HELD_LED = "ix_accent", "ix_held"
# Screen: the signal chain's section colours, and its colour for a slice's own value.
GROUP_COLORS = {
    "PITCH": "ix_color1",
    "FILTER": "ix_color2",
    "AMP": "ix_color3",
    "PLAYBACK": "ix_color4",
}
LOCKED_COLOR = "ix_color5"
SCREEN_TOKENS = {  # Pushtoo's screen tokens -> INTERSECT theme keys
    "background": "surface0",
    "line": "surface3",
    "track": "surface4",
    "text": "text2",
    "text_dim": "text1",
    "play": "accent",  # the mode accent: bands, selection, arcs
}
BROWSER_ROWS = 6  # what fits between the button labels
HINT_SECONDS = 2.5


def _reads_session(method):
    """Runs a method under the client's lock: the client thread updates the session."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.client.lock:
            return method(self, *args, **kwargs)

    return wrapper


def slice_color(n: int) -> str:
    """Screen and LED name of INTERSECT's slice colour n."""
    return f"ix_slice{n}"


def _rgb(argb: int) -> RGB:
    return (argb >> 16) & 0xFF, (argb >> 8) & 0xFF, argb & 0xFF


def _time_text(frames: int, rate: float) -> str:
    seconds = frames / rate if rate else 0.0
    return f"{seconds:.3f} s" if seconds < 10 else f"{seconds:.2f} s"


class IntersectMode(Mode):
    name = "intersect"

    def __init__(
        self,
        router: MidiRouter,
        settings: IntersectSettings,
        notify: Callable[[str], None] = lambda kind: None,
        shift: Callable[[], bool] = lambda: False,
        delete: Callable[[], bool] = lambda: False,
        client: IntersectClient | None = None,
    ) -> None:
        super().__init__(router)
        self.settings = settings
        self._notify = notify
        self._shift = shift
        self._delete = delete
        self.client = client or IntersectClient(self._client_changed, prefer_track=settings.track)
        self.bank = 0
        self.slice_scope = True  # param pages edit the selected slice, else its sample
        self.sub_page: dict[str, int] = {}
        self.view_start = 0
        self.view_len = 0
        self.zoom = 0
        self._shown_total = -1
        self._shown_selection = -1
        self._requested_view: tuple[int, int, int] | None = None
        self.held: dict[tuple[int, int], int] = {}  # pad -> slice index it plays
        self.chop_sensitivity = 50
        self.chop_min_ms = 100
        self.divisions = 16
        self.browse_dir = ""  # "" = the top-level places
        self.file_index = 0
        self._positions: dict[str, int] = {}  # where you were in each folder
        self.auto_preview = True
        # The plugin's popups: SET BPM's menu (the page it's open on, the highlighted
        # length) and RESEQ's choice. Changing page closes them.
        self._bpm_menu: tuple[str, int] | None = None
        self._reseq_open = False
        self._auto_open = False
        # What the plugin would say in its overlay hint ("Select a slice first, …").
        self._hint: tuple[str, float] | None = None
        self._pages = [Page(name) for name in PAGE_NAMES]
        # Pages are rebuilt from the session on every read, so each encoder's partial
        # turn is kept here instead of in its (short-lived) Control.
        self._partial_turns: dict[tuple[str, int, str], int] = {}

    # Lifecycle

    def start(self) -> None:
        self.client.start()

    def close(self) -> None:
        self.client.stop()

    def apply_settings(self, settings: IntersectSettings) -> None:
        self.settings = settings
        self.client.prefer_track = settings.track

    @property
    def session(self) -> Session:
        return self.client.session

    # Client events (client thread; the App runs these under its lock)

    @_reads_session
    def client_changed(self, kind: str) -> str:
        """Bring the view in line with the latest session. Returns what to redraw."""
        session = self.session
        if self.client.connected and self.page.name == "BROWSE":
            self._want_listings()
        if session.total_frames != self._shown_total:
            self._shown_total = session.total_frames
            self._show_whole_sample()
        if session.selected_slice != self._shown_selection:
            self._shown_selection = session.selected_slice
            self._follow_selection()
        self._request_peaks()
        return kind

    def _client_changed(self, kind: str) -> None:
        self._notify(kind)

    # The waveform view (Pushtoo's own: the plugin window keeps its zoom)

    def _show_whole_sample(self) -> None:
        self.zoom = 0
        self.view_start, self.view_len = 0, max(0, self.session.total_frames)

    def _set_zoom(self, zoom: int, anchor: int | None = None) -> None:
        total = self.session.total_frames
        if total <= 0:
            return
        self.zoom = max(0, min(MAX_ZOOM, zoom))
        new_len = max(MIN_VIEW_FRAMES, min(total, round(total / 2 ** (self.zoom / 4))))
        if anchor is None:
            anchor = self.view_start + self.view_len // 2
        fraction = (anchor - self.view_start) / self.view_len if self.view_len else 0.5
        self._set_view(round(anchor - fraction * new_len), new_len)

    def _set_view(self, start: int, length: int) -> None:
        total = self.session.total_frames
        self.view_len = max(1, min(total, length)) if total else 0
        self.view_start = max(0, min(total - self.view_len, start)) if total else 0

    def _keep_visible(self, frame: int) -> None:
        margin = self.view_len // 10
        if frame < self.view_start + margin:
            self._set_view(frame - margin, self.view_len)
        elif frame > self.view_start + self.view_len - margin:
            self._set_view(frame - self.view_len + margin, self.view_len)

    def _follow_selection(self) -> None:
        selected = self.session.slice(self.session.selected_slice)
        if selected is None or self.view_len == 0:
            return
        if selected.end < self.view_start or selected.start > self.view_start + self.view_len:
            self._set_view((selected.start + selected.end - self.view_len) // 2, self.view_len)

    def _request_peaks(self) -> None:
        view = (self.view_start, self.view_len, self.session.total_frames)
        if self.client.connected and self.view_len > 0 and view != self._requested_view:
            self._requested_view = view
            self.client.request_peaks(self.view_start, self.view_start + self.view_len, PEAK_WIDTH)

    # Slices in pad order

    def ordered_slices(self) -> list:
        return sorted(self.session.slices, key=lambda s: (s.start, s.index))

    def _slot(self, row: int, col: int) -> int:
        return self.bank * PADS + row * COLUMNS + col

    # Pages

    @property
    def pages(self) -> list[Page]:
        return [self._build_page(name) for name in PAGE_NAMES]

    def select_page(self, index: int) -> bool:
        if not super().select_page(index):
            return False
        self._close_popups()
        return True

    def on_page_selected(self) -> None:
        if self.page.name == "BROWSE" and self.client.connected:
            self.client.request_files(self.browse_dir)  # fresh each visit

    def hint(self, text: str) -> None:
        """Say why a button did nothing, as the plugin's overlay hints do, for a moment."""
        self._hint = (text, time.monotonic() + HINT_SECONDS)
        timer = threading.Timer(HINT_SECONDS + 0.05, self._notify, args=("screen",))
        timer.daemon = True
        timer.start()

    def _current_hint(self) -> str:
        if self._hint is None or time.monotonic() > self._hint[1]:
            return ""
        return self._hint[0]

    def _has_selection(self) -> bool:
        if self.session.slice(self.session.selected_slice) is None:
            self.hint("Select a slice first")
            return False
        return True

    def _build_page(self, name: str) -> Page:
        if not self.client.connected:
            return Page(name)
        if self._bpm_menu is not None and self._bpm_menu[0] == name:
            return self._bpm_menu_page(name)
        if name == "SLICE":
            if self._auto_open:
                return self._auto_page()
            return self._reseq_page() if self._reseq_open else self._slice_page()
        if name in PARAM_PAGES:
            return self._param_page(name)
        if name == "SAMPLES":
            return self._samples_page()
        return self._browse_page()

    def _slice_page(self) -> Page:
        s = self.session
        selected = s.slice(s.selected_slice)
        order = self.ordered_slices()

        def select(position: int) -> None:
            if 0 <= position < len(order):
                self.select_slice(order[position].index)

        position = next((i for i, sl in enumerate(order) if sl.index == s.selected_slice), 0)
        controls: list[Control | None] = [
            Control(
                "SLICE",
                lambda: position,
                select,
                choices=lambda: [str(i + 1) for i in range(len(order))] or ["—"],
            ),
            Control(
                "START",
                lambda: self._edge_permille(True),
                lambda v: None,
                maximum=1000,
                format=lambda _: self._edge_text(True),
            ),
            Control(
                "END",
                lambda: self._edge_permille(False),
                lambda v: None,
                maximum=1000,
                format=lambda _: self._edge_text(False),
            ),
            Control(
                "ZOOM",
                lambda: self.zoom,
                lambda v: self._set_zoom(v, self._zoom_anchor()),
                maximum=MAX_ZOOM,
                format=lambda v: f"{2 ** (v / 4):.1f}x",
            ),
            Control(
                "SCROLL",
                lambda: round(1000 * self.view_start / max(1, s.total_frames - self.view_len)),
                lambda v: None,
                maximum=1000,
                format=lambda _: _time_text(self.view_start, s.sample_rate),
            ),
            None,
            None,
            None,
        ]
        if selected is not None:
            controls[5:8] = self._note_range_controls(selected)
        # The plugin's action row, button for button.
        options = [
            Option("ADD", self.add_slice),
            Option(
                "STOP" if s.lazy_chop else "LAZY",
                lambda: self.send("chop/lazy", 0 if s.lazy_chop else 1),
                lambda: s.lazy_chop,
            ),
            Option("AUTO", self.open_auto),
            Option("COPY", self.duplicate_slice),
            Option("DEL", self.delete_slice),
            Option(
                "ZX",
                lambda: self.send("toggle/snapzero", 0 if s.snap_zero else 1),
                lambda: s.snap_zero,
            ),
            Option(
                "FM",
                lambda: self.send("toggle/followmidi", 0 if s.follow_midi else 1),
                lambda: s.follow_midi,
            ),
            Option("RESEQ", self.open_reseq),
        ]
        return Page("SLICE", controls=controls, options=options)

    def _note_range_controls(self, selected) -> list[Control | None]:
        """The plugin's LOW / HIGH / ROOT: a slice plays from LOW to HIGH, at its own pitch
        on ROOT. With HIGH on LOW it's one key, as new slices are."""
        infos = {p.name: p for p in self.session.param_infos if p.group == "NOTES"}

        def note_control(name: str, field_id: int | None, get, low, high) -> Control | None:
            if field_id is None:
                return None
            return Control(
                name,
                get,
                lambda v: self.set_param("slice", field_id, float(max(low(), min(high(), v)))),
                maximum=127,
                format=note_name,
            )

        def field(name: str) -> int | None:
            return infos[name].field if name in infos else None

        return [
            note_control("LOW", FIELD_NOTE, lambda: selected.note, lambda: 0, lambda: 127),
            note_control(
                "HIGH",
                field("HIGH"),
                lambda: selected.high_note,
                lambda: selected.note,
                lambda: 127,
            ),
            note_control(
                "ROOT",
                field("ROOT"),
                lambda: selected.root_note,
                lambda: selected.note,
                lambda: selected.high_note,
            ),
        ]

    def duplicate_slice(self) -> None:
        if self._has_selection():
            self.send("slice/duplicate", self.selected())

    def delete_slice(self) -> None:
        if self._has_selection():
            self.send("slice/delete", self.selected())

    def open_auto(self) -> None:
        if self.session.slice(self.session.selected_slice) is None:
            self.hint("Select a slice first, then press AUTO")
            return
        self._reseq_open = False
        self._auto_open = True
        self.analyze()  # the plugin's auto chop starts detecting at once

    def open_reseq(self) -> None:
        if self.session.num_slices < 2:
            self.hint("Need at least 2 slices to resequence")
            return
        self._auto_open = False
        self._reseq_open = True

    def _reseq_page(self) -> Page:
        """RESEQ's choice, as in the plugin: number the slices' notes up from the root note,
        in the order they sit in the sample or the order they were made."""

        def resequence(by_position: bool) -> None:
            self.send("midi/repack", 1 if by_position else 0)
            self._reseq_open = False

        root = Control(
            "ROOT",
            lambda: self.session.root_note,
            lambda v: self.send("root/set", v),
            maximum=127,
            format=note_name,
        )
        # CANCEL sits where RESEQ was: the same button opens and closes it.
        options: list[Option | None] = [
            Option("BY POSITION", lambda: resequence(True)),
            Option("AS CREATED", lambda: resequence(False)),
            *[None] * (COLUMNS - 3),
            Option("CANCEL", self._close_popups, lambda: True),
        ]
        return Page("SLICE", controls=[root], options=options)

    def _close_popups(self) -> None:
        """Close SET BPM, RESEQ and auto chop (whose marks then go, as in the plugin)."""
        if self._auto_open:
            self.send("chop/cancel")
        self._bpm_menu = None
        self._reseq_open = False
        self._auto_open = False

    # SET BPM

    def open_bpm_menu(self, page: str) -> None:
        self._bpm_menu = (page, DEFAULT_BPM_LENGTH)

    def _move_bpm_choice(self, step: int) -> None:
        if self._bpm_menu is not None:
            page, choice = self._bpm_menu
            self._bpm_menu = (page, max(0, min(len(BPM_LENGTHS) - 1, choice + step)))

    def apply_bpm(self) -> None:
        if self._bpm_menu is None:
            return
        page, choice = self._bpm_menu
        bars = BPM_LENGTHS[choice][1]
        if page == "SAMPLES":
            self.send("sample/setbpm", self.selected_sample(), bars)
        else:
            self.set_bpm(bars)
        self._bpm_menu = None

    def _bpm_options(self, page: str) -> list[Option | None]:
        """SET BPM, or APPLY and CANCEL while its menu is open."""
        if self._bpm_menu is not None and self._bpm_menu[0] == page:
            return [
                Option("APPLY", self.apply_bpm, lambda: True),
                Option("CANCEL", self._close_popups),
            ]
        return [Option("SET BPM", lambda: self.open_bpm_menu(page))]

    def _bpm_menu_page(self, name: str) -> Page:
        """The page with its menu open (APPLY and CANCEL); every knob picks the length."""
        page = self._param_page(name) if name in PARAM_PAGES else self._samples_page()

        def choose(index: int) -> None:
            self._bpm_menu = (name, index)

        controls: list[Control | None] = [
            Control(
                "LENGTH",
                lambda: self._bpm_menu[1] if self._bpm_menu else DEFAULT_BPM_LENGTH,
                choose,
                choices=lambda: [label for label, _ in BPM_LENGTHS],
            )
            for _ in range(COLUMNS)
        ]
        return Page(name, controls=controls, options=page.options)

    def _edge_text(self, start: bool) -> str:
        selected = self.session.slice(self.session.selected_slice)
        if selected is None:
            return "—"
        return _time_text(selected.start if start else selected.end, self.session.sample_rate)

    def _edge_permille(self, start: bool) -> int:
        selected = self.session.slice(self.session.selected_slice)
        if selected is None or self.session.total_frames <= 0:
            return 0
        return round(1000 * (selected.start if start else selected.end) / self.session.total_frames)

    def _zoom_anchor(self) -> int | None:
        selected = self.session.slice(self.session.selected_slice)
        if (
            selected is not None
            and self.view_start <= selected.start <= self.view_start + self.view_len
        ):
            return selected.start
        return None

    def _auto_page(self) -> Page:
        """The plugin's auto chop panel, over the Slice page's waveform: transients show as
        you turn SENS and MIN."""
        s = self.session

        def setter(attribute: str, send: bool) -> Callable[[int], None]:
            def set_value(v: int) -> None:
                setattr(self, attribute, v)
                if send:
                    self.send(
                        "chop/settings", float(self.chop_sensitivity), float(self.chop_min_ms)
                    )

            return set_value

        live = s.chop_slice >= 0 and not s.chop_analyzing
        controls: list[Control | None] = [
            Control(
                "SENS",
                lambda: self.chop_sensitivity,
                setter("chop_sensitivity", live),
                maximum=100,
            ),
            Control(
                "MIN",
                lambda: self.chop_min_ms,
                setter("chop_min_ms", live),
                minimum=20,
                maximum=500,
                step=5,
                fine_step=1,
                format=lambda v: f"{v} ms",
            ),
            Control(
                "DIV",
                lambda: self.divisions,
                setter("divisions", False),
                minimum=2,
                maximum=128,  # the plugin's range
            ),
        ]

        def split_transients() -> None:
            self.send("chop/apply")
            self._auto_open = False  # the panel closes itself after a split

        def split_equal() -> None:
            self.send("slice/split", self.selected(), self.divisions)
            self._close_popups()  # and the transient marks go

        # CANCEL sits where AUTO was: the same button opens and closes it.
        options: list[Option | None] = [
            Option("SPLIT TRANS", split_transients, lambda: live and bool(s.chop_positions)),
            Option("SPLIT EQUAL", split_equal),
            Option("CANCEL", self._close_popups, lambda: True),
        ]
        return Page("SLICE", controls=controls, options=options)

    def analyze(self) -> None:
        self.send(
            "chop/analyze", self.selected(), float(self.chop_sensitivity), float(self.chop_min_ms)
        )

    def _scope(self, info: ParamInfo) -> str:
        has_slice = self.session.slice(self.session.selected_slice) is not None
        return "slice" if self.slice_scope and has_slice and info.slice_level else "sample"

    def _param_infos(self, page: str) -> list[ParamInfo]:
        infos = [p for p in self.session.param_infos if p.group == PARAM_PAGES[page]]
        if not (self.slice_scope and self.session.slice(self.session.selected_slice)):
            infos = [p for p in infos if p.sample_level]
        return infos

    def _param_page(self, name: str) -> Page:
        infos = self._param_infos(name)
        chunks = [infos[i : i + COLUMNS] for i in range(0, len(infos), COLUMNS)] or [[]]
        sub = self.sub_page.get(name, 0) % len(chunks)
        controls: list[Control | None] = [
            self._param_control(self._scope(info), info.field) for info in chunks[sub]
        ]
        for control in controls:
            if control is not None and control.color is None:
                control.color = self.theme_color(GROUP_COLORS[name])
        has_slice = self.session.slice(self.session.selected_slice) is not None
        # Always both, always labelled, like the SAMPLE / SLICE tabs in the plugin.
        options: list[Option | None] = [
            Option(
                "SAMPLE",
                lambda: self.set_scope(False),
                lambda: not (self.slice_scope and has_slice),
            ),
            Option("SLICE", lambda: self.set_scope(True), lambda: self.slice_scope and has_slice),
        ]
        if name == "PITCH":
            options += self._bpm_options(name)
        while len(options) < COLUMNS - 1:
            options.append(None)
        if len(chunks) > 1:
            options.append(
                Option(f"MORE {sub + 1}/{len(chunks)}", lambda: self._next_sub(name, len(chunks)))
            )
        return Page(name, controls=controls, options=options)

    def _next_sub(self, name: str, count: int) -> None:
        self.sub_page[name] = (self.sub_page.get(name, 0) + 1) % count

    def toggle_scope(self) -> None:
        self.slice_scope = not self.slice_scope

    def set_scope(self, slice_scope: bool) -> None:
        if slice_scope and self.session.slice(self.session.selected_slice) is None:
            self.hint("Select a slice first: press its pad")
        self.slice_scope = slice_scope

    def set_bpm(self, bars: float) -> None:
        if self.slice_scope and self.session.slice(self.session.selected_slice):
            self.send("slice/setbpm", self.selected(), bars)
        else:
            self.send("sample/setbpm", self.selected_sample(), bars)

    def _param_control(self, scope: str, field_id: int) -> Control | None:
        info = self.session.info(field_id)
        if info is None:
            return None
        if info.unit == "smp":
            return self._frames_control(info)
        scale = scale_for(info)

        def get() -> int:
            value, _ = self.session.params.get((scope, field_id), (info.minimum, False))
            return scale.index(value)

        locked = scope == "slice" and self.session.params.get((scope, field_id), (0.0, False))[1]
        return Control(
            info.name,
            get,
            lambda index: self.set_param(scope, field_id, scale.value(index)),
            maximum=scale.steps,
            step=scale.coarse,
            fine_step=1 if scale.coarse > 1 else None,
            format=lambda index: value_text(info, scale.value(index)),
            bipolar=info.minimum < 0 < info.maximum,
            color=self.theme_color(LOCKED_COLOR) if locked and info.lockable else None,
        )

    def _frames_control(self, info: ParamInfo) -> Control:
        """L START and L LEN: frames into the slice, shown as time. They turn like the
        slice's edges (encoder_turned), by screen pixels at the current zoom."""

        def text(_: int) -> str:
            value = self._frames_value(info.field)
            if info.name == "L LEN" and value <= 0:
                return "Whole"
            return _time_text(value, self.session.sample_rate)

        locked = self.session.params.get(("slice", info.field), (0.0, False))[1]
        return Control(
            info.name,
            lambda: 0,
            lambda v: None,
            maximum=1000,
            format=text,
            color=self.theme_color(LOCKED_COLOR) if locked else None,
        )

    def _frames_value(self, field_id: int) -> int:
        return round(self.session.params.get(("slice", field_id), (0.0, False))[0])

    def _turn_frames(self, info: ParamInfo, increment: int, fine: bool) -> bool:
        selected = self.session.slice(self.session.selected_slice)
        if selected is None:
            return False
        frames_per_pixel = max(1.0, self.view_len / PEAK_WIDTH)
        scale = 1 / 4 if fine else 1
        delta = round(
            increment * EDGE_PIXELS_PER_STEP / INCREMENTS_PER_STEP * frames_per_pixel * scale
        ) or (1 if increment > 0 else -1)
        length = selected.end - selected.start
        start_field = next((p.field for p in self.session.param_infos if p.name == "L START"), -1)
        if info.name == "L START":
            limit = length - 1
        else:  # L LEN: up to the slice's end; 0 is the whole slice
            limit = length - self._frames_value(start_field)
        value = max(0, min(limit, self._frames_value(info.field) + delta))
        self.set_param("slice", info.field, float(value))
        return True

    def set_param(self, scope: str, field_id: int, value: float) -> None:
        session = self.session
        with self.client.lock:
            session.params[(scope, field_id)] = (
                value,
                scope == "slice",
            )  # until INTERSECT echoes it
        if scope == "slice":
            self.send("slice/param", self.selected(), field_id, float(value))
        else:
            self.send("sample/param", self.selected_sample(), field_id, float(value))

    def _samples_page(self) -> Page:
        s = self.session
        samples = s.samples
        ids = [smp.sample_id for smp in samples]
        instances = self.client.instances

        def select(index: int) -> None:
            if 0 <= index < len(ids):
                with self.client.lock:
                    s.selected_sample = ids[index]  # until INTERSECT confirms
                self.send("sample/select", ids[index])

        def pick_instance(index: int) -> None:
            if 0 <= index < len(instances):
                self.client.choose(instances[index].port)

        current = self.client.server.port if self.client.server else -1
        controls: list[Control | None] = [
            Control(
                "SAMPLE",
                lambda: ids.index(s.selected_sample) if s.selected_sample in ids else 0,
                select,
                choices=lambda: [smp.name for smp in samples] or ["—"],
            ),
            Control(
                "ROOT",
                lambda: s.root_note,
                lambda v: self.send("root/set", v),
                maximum=127,
                format=note_name,
            ),
            Control(
                "INSTANCE",
                lambda: next((i for i, inst in enumerate(instances) if inst.port == current), 0),
                pick_instance,
                choices=lambda: [inst.label for inst in instances] or ["—"],
            ),
        ]
        options: list[Option | None] = [
            Option("DELETE", lambda: self.send("sample/delete", self.selected_sample())),
            Option(
                "STEMS",
                lambda: self.send("stems/separate", self.selected_sample()),
                lambda: s.stems not in ("idle", "failed", "cancelled", "completed"),
            ),
            Option("STOP STEMS", lambda: self.send("stems/cancel")),
            *self._bpm_options("SAMPLES"),
        ]
        options += [None] * (COLUMNS - 2 - len(options))
        options += [  # the plugin's sample lane reorders by dragging
            Option("MOVE LEFT", lambda: self.move_sample(-1)),
            Option("MOVE RIGHT", lambda: self.move_sample(1)),
        ]
        return Page("SAMPLES", controls=controls, options=options)

    def move_sample(self, step: int) -> None:
        ids = [smp.sample_id for smp in self.session.samples]
        here = self.session.selected_sample
        if here in ids and 0 <= ids.index(here) + step < len(ids):
            self.send("sample/reorder", here, ids.index(here) + step)

    def _browse_page(self) -> Page:
        entries = self.listing(self.browse_dir).entries

        def file_control() -> Control:
            return Control(
                "FILE",
                lambda: min(self.file_index, max(0, len(entries) - 1)),
                self.pick_file,
                choices=lambda: [f.name for f in entries] or ["—"],
            )

        # Any knob moves through the folder.
        controls: list[Control | None] = [file_control() for _ in range(COLUMNS)]
        options: list[Option | None] = [
            *self._entry_options(),
            Option("BACK", self.browse_back),
            Option("PREVIEW", self.toggle_preview, lambda: self.auto_preview),
            Option("STOP", lambda: self.send("audition/stop")),
            None,
            None,
            Option("SAVE KIT", lambda: self.send("preset/save")),
        ]
        return Page("BROWSE", controls=controls, options=options)

    def _entry_options(self) -> list[Option | None]:
        """What the highlighted entry can do, as the plugin's preview pane offers it."""
        entry = self.current_file()
        if entry is None:
            return [None, None]
        if entry.kind == "dir":
            return [Option("OPEN", self.primary_action), None]
        if entry.kind == "preset":
            return [Option("LOAD PRESET", self.primary_action), None]
        return [
            Option("ADD TO KIT", lambda: self.load_file(append=True)),
            Option("REPLACE KIT", lambda: self.load_file(append=False)),
        ]

    def listing(self, directory: str) -> Listing:
        return self.session.listings.get(directory) or Listing((), directory, "")

    def _want_listings(self) -> None:
        """Ask for the folders the browser's columns show and doesn't have yet."""
        current = self.session.listings.get(self.browse_dir)
        wanted = [self.browse_dir]
        if current is not None and self.browse_dir:
            wanted.append(current.parent)
        entry = self.current_file()
        if entry is not None and entry.kind == "dir":
            wanted.append(entry.path)
        for directory in wanted:
            if directory not in self.session.listings:
                self.client.request_files(directory)

    def current_file(self) -> FileEntry | None:
        entries = self.listing(self.browse_dir).entries
        return entries[self.file_index] if 0 <= self.file_index < len(entries) else None

    def pick_file(self, index: int) -> None:
        entries = self.listing(self.browse_dir).entries
        if not entries:
            return
        self.file_index = max(0, min(len(entries) - 1, index))
        self._positions[self.browse_dir] = self.file_index
        entry = self.current_file()
        if self.auto_preview and entry is not None and entry.kind == "audio":
            self.send("audition/play", entry.path)
        self._want_listings()

    def enter_folder(self, directory: str, select: str | None = None) -> None:
        self.browse_dir = directory
        entries = self.listing(directory).entries
        paths = [e.path for e in entries]
        if select in paths:
            self.file_index = paths.index(select)
        else:
            self.file_index = self._positions.get(directory, 0)
        self.client.request_files(directory)  # refresh: the folder may have changed
        self._want_listings()

    def browse_back(self) -> None:
        if self.browse_dir:
            came_from = self.listing(self.browse_dir).directory or self.browse_dir
            self.enter_folder(self.listing(self.browse_dir).parent, select=came_from)

    def primary_action(self) -> None:
        """OPEN a folder, LOAD PRESET, or ADD TO KIT: the plugin's Return."""
        entry = self.current_file()
        if entry is None:
            return
        if entry.kind == "dir":
            self.enter_folder(entry.path)
        elif entry.kind == "preset":
            self.send("preset/load", entry.path)
        else:
            self.load_file(append=True)

    def load_file(self, append: bool) -> None:
        entry = self.current_file()
        if entry is None:
            return
        if entry.kind == "audio":
            self.send("audition/stop")
            self.send("sample/load", 1 if append else 0, entry.path)
        elif entry.kind == "preset" and not append:
            self.send("preset/load", entry.path)
        elif entry.kind == "dir":
            self.enter_folder(entry.path)

    def toggle_preview(self) -> None:
        self.auto_preview = not self.auto_preview
        if not self.auto_preview:
            self.send("audition/stop")

    # Actions

    def send(self, address: str, *args) -> None:
        self.client.send(address, *args)

    # INTERSECT reads "-1 = selected" from a snapshot that lags its command queue by an
    # audio block, so commands name their target outright, from the local echo.

    def selected(self) -> int:
        return self.session.selected_slice

    def selected_sample(self) -> int:
        return self.session.selected_sample

    def select_slice(self, index: int) -> None:
        with self.client.lock:
            self.session.selected_slice = index  # until INTERSECT confirms
        self.send("slice/select", index)
        self._shown_selection = index
        self._follow_selection()
        self._request_peaks()

    @_reads_session
    def add_slice(self) -> None:
        """A new slice over what the screen shows (the whole sample when zoomed out)."""
        if self.session.total_frames != self._shown_total:  # a load we haven't caught up with
            self._shown_total = self.session.total_frames
            self._show_whole_sample()
        if self.view_len > 0:
            self.send("slice/create", self.view_start, self.view_start + self.view_len)
        else:
            self.hint("Load a sample first: BROWSE")

    def undo(self, redo: bool) -> None:
        self.send("redo" if redo else "undo")

    def reset(self, column: int) -> bool:
        """Delete + touch: a locked slice value goes back to following its sample."""
        page = self.page.name
        if page not in PARAM_PAGES:
            return False
        control = self.control_at(column)
        info = (
            next((p for p in self.session.param_infos if p.name == control.name), None)
            if control
            else None
        )
        if info is None or not info.lockable:
            return False
        if (
            self._scope(info) != "slice"
            or not self.session.params.get(("slice", info.field), (0, False))[1]
        ):
            return False
        self.send("slice/lock", self.selected(), info.field)
        return True

    # Input

    @_reads_session
    def button_pressed(self, name: str) -> bool:
        if name == c.BUTTON_OCTAVE_UP:
            self.bank = min(self.bank + 1, max(0, (len(self.session.slices) - 1) // PADS))
            return True
        if name == c.BUTTON_OCTAVE_DOWN:
            self.bank = max(0, self.bank - 1)
            return True
        if name == c.BUTTON_DUPLICATE:
            self.send("slice/duplicate", self.selected())
            return True
        if name in ARROWS:
            return self._arrow(name)
        return super().button_pressed(name)

    def _arrow(self, name: str) -> bool:
        """The D-pad: SET BPM's menu while it's open, folders in Browse, otherwise slices
        (left/right) and zoom (up/down; Shift + up shows the whole sample)."""
        if self._bpm_menu is not None:
            if name in (c.BUTTON_UP, c.BUTTON_LEFT):
                self._move_bpm_choice(-1)
            else:
                self._move_bpm_choice(1)
            return True
        if self.page.name == "BROWSE":
            if name == c.BUTTON_UP:
                self.pick_file(self.file_index - 1)
            elif name == c.BUTTON_DOWN:
                self.pick_file(self.file_index + 1)
            elif name == c.BUTTON_RIGHT:
                self.primary_action()
            else:
                self.browse_back()
            return True
        if name == c.BUTTON_UP and self._shift():  # the whole sample
            self._show_whole_sample()
            self._request_peaks()
            return True
        if name in (c.BUTTON_LEFT, c.BUTTON_RIGHT):
            order = self.ordered_slices()
            ids = [sl.index for sl in order]
            if not ids:
                return False
            here = ids.index(self.selected()) if self.selected() in ids else -1
            step = 1 if name == c.BUTTON_RIGHT else -1
            self.select_slice(ids[max(0, min(len(ids) - 1, here + step))])
            return True
        self._set_zoom(self.zoom + (4 if name == c.BUTTON_UP else -4), self._zoom_anchor())
        self._request_peaks()
        return True

    @_reads_session
    def encoder_turned(self, index: int, increment: int, fine: bool = False) -> bool:
        on_waveform = self.page.name == "SLICE" and not (self._auto_open or self._reseq_open)
        if on_waveform and self.client.connected and index in (1, 2, 4):
            return self._turn_view_encoder(index, increment, fine)
        control = self.control_at(index)
        if control is None:
            return False
        frames = next(
            (p for p in self.session.param_infos if p.name == control.name and p.unit == "smp"),
            None,
        )
        if frames is not None and self.page.name in PARAM_PAGES:
            return self._turn_frames(frames, increment, fine)
        key = (self.page.name, index, control.name)
        control._accumulated = self._partial_turns.get(key, 0)
        changed = control.turn(increment, fine)
        self._partial_turns[key] = control._accumulated
        if changed and on_waveform and index == 3:
            self._request_peaks()
        return changed

    def _turn_view_encoder(self, index: int, increment: int, fine: bool) -> bool:
        if self.view_len <= 0:
            return False
        frames_per_pixel = self.view_len / PEAK_WIDTH
        scale = 1 / 4 if fine else 1
        if index == 4:  # scroll
            delta = round(increment / INCREMENTS_PER_STEP * self.view_len / 32 * scale)
            self._set_view(self.view_start + delta, self.view_len)
            self._request_peaks()
            return True
        selected = self.session.slice(self.session.selected_slice)
        if selected is None:
            return False
        delta = round(
            increment * EDGE_PIXELS_PER_STEP / INCREMENTS_PER_STEP * frames_per_pixel * scale
        )
        delta = delta or (1 if increment > 0 else -1)
        start, end = selected.start, selected.end
        if index == 1:
            start = max(0, min(end - MIN_VIEW_FRAMES, start + delta))
        else:
            end = min(self.session.total_frames, max(start + MIN_VIEW_FRAMES, end + delta))
        with self.client.lock:
            # Show the move at once; INTERSECT commits it as one undo step when you stop.
            self.session.slices_by_index[selected.index] = type(selected)(
                selected.index,
                selected.sample_id,
                start,
                end,
                selected.note,
                selected.high_note,
                selected.root_note,
                selected.argb,
                selected.lock_mask,
            )
        self.send("slice/bounds", selected.index, start, end)
        self._keep_visible(start if index == 1 else end)
        self._request_peaks()
        return True

    @_reads_session
    def pad_pressed(self, row: int, col: int, velocity: int) -> None:
        if not self.client.connected:
            return
        order = self.ordered_slices()
        slot = self._slot(row, col)
        target = order[slot] if slot < len(order) else None
        if self._delete():
            if target is not None:
                self.send("slice/delete", target.index)
            return
        if target is None:
            if self.session.lazy_chop:  # any note drops a boundary while lazy chop runs
                self._play((row, col), self.session.root_note + slot, velocity)
            return
        if not self._shift():
            self._play((row, col), target.note, velocity)
        self.held[(row, col)] = target.index
        self.select_slice(target.index)

    def _play(self, pad: tuple[int, int], note: int, velocity: int) -> None:
        channel = self.settings.channel - 1
        self.router.note_on(
            ("intersect", *pad), self.settings.output, channel, max(0, min(127, note)), velocity
        )

    def pad_released(self, row: int, col: int) -> None:
        self.held.pop((row, col), None)
        self.router.note_off(("intersect", row, col))

    # Output

    @_reads_session
    def pad_colors(self) -> list[list[str]]:
        colors = empty_pad_colors()
        if not self.client.connected or not self.session.theme:
            return colors  # its LED colours are programmed once INTERSECT's theme arrives
        order = self.ordered_slices()
        held = set(self.held.values())
        for row in range(COLUMNS):  # row 0 is the bottom row, as the slices start there
            for col in range(COLUMNS):
                slot = self._slot(row, col)
                if slot >= len(order):
                    continue  # no slice: off
                sl = order[slot]
                if sl.index in held:
                    colors[row][col] = HELD_LED
                elif sl.index == self.session.selected_slice:
                    colors[row][col] = ACCENT_LED
                else:
                    colors[row][col] = slice_color(self.slice_color_index(sl.argb))
        return colors

    def theme_color(self, name: str) -> str | None:
        """An INTERSECT colour name for the screen, or None (the accent) until its theme
        has that colour: the renderer only knows the colours it has been sent."""
        return name if name.removeprefix("ix_") in self.session.theme else None

    def slice_color_index(self, argb: int) -> int:
        """Which of the theme's slice colours a slice has (INTERSECT assigns them in turn)."""
        theme = self.session.theme
        palette = [theme.get(f"slice{n}") for n in range(SLICE_COLORS)]
        rgb = _rgb(argb)
        if rgb in palette:
            return palette.index(rgb)
        known = [(n, p) for n, p in enumerate(palette) if p is not None]
        if not known:
            return 0
        return min(
            known, key=lambda item: sum((a - b) ** 2 for a, b in zip(item[1], rgb, strict=True))
        )[0]

    @_reads_session
    def led_palette(self) -> dict[str, tuple[int, RGB]]:
        """LED palette entries for INTERSECT's colours (none until its theme arrives)."""
        theme = self.session.theme
        if not theme:
            return {}
        entries = {
            slice_color(n): (FIRST_LED_SLOT + n, theme.get(f"slice{n}", (128, 128, 128)))
            for n in range(SLICE_COLORS)
        }
        entries[ACCENT_LED] = (FIRST_LED_SLOT + SLICE_COLORS, theme.get("accent", (255, 255, 255)))
        entries[HELD_LED] = (FIRST_LED_SLOT + SLICE_COLORS + 1, theme.get("text2", (255, 255, 255)))
        return entries

    @_reads_session
    def screen_theme(self) -> dict[str, RGB]:
        """Screen colours from INTERSECT's theme, over Pushtoo's own, while in this mode."""
        theme = self.session.theme
        if not theme:
            return {}
        colors = {token: theme[key] for token, key in SCREEN_TOKENS.items() if key in theme}
        return colors | {f"ix_{key}": rgb for key, rgb in theme.items()}

    def own_button_colors(self) -> dict[str, str]:
        more = len(self.session.slices) > (self.bank + 1) * PADS
        return {
            c.BUTTON_OCTAVE_UP: "white" if more else "dark_gray",
            c.BUTTON_OCTAVE_DOWN: "white" if self.bank > 0 else "dark_gray",
            c.BUTTON_DUPLICATE: "white"
            if self.session.slice(self.session.selected_slice)
            else "dark_gray",
        } | dict.fromkeys(ARROWS, "white" if self.client.connected else "black")

    def panel(self) -> dict:
        s = self.session
        if not self.client.connected:
            found = self.client.instances
            return {
                "kind": "intersect",
                "full": True,
                "connected": False,
                "lines": [
                    "Looking for INTERSECT…" if not found else f"Connecting to {found[0].label}…",
                    "Load INTERSECT on a track that gets Pushtoo Out",
                ],
            }
        title = s.sample_by_id(s.selected_sample)
        base = {
            "kind": "intersect",
            "connected": True,
            "page": self.page.name,
            "title": title.name if title else ("No sample" if not s.loaded else ""),
            "track": self.client.server.track if self.client.server else "",
            "status": self._current_hint() or s.status,
            "status_warning": bool(self._current_hint()) or s.status_warning,
            "slice_count": s.num_slices,
            "lazy": s.lazy_chop,
        }
        if self._bpm_menu is not None and self._bpm_menu[0] == self.page.name:
            target = "SAMPLE" if self.page.name == "SAMPLES" else self._scope_name()
            return base | {
                "full": True,
                "menu": {
                    "title": f"SET BPM: how long {target} lasts",
                    "items": [label for label, _ in BPM_LENGTHS],
                    "selected": self._bpm_menu[1],
                    "hint": "Turn any knob to choose, APPLY to set the BPM",
                },
            }
        if self.page.name == "SLICE" and self._reseq_open:
            return base | {
                "full": True,
                "menu": {
                    "title": "Resequence MIDI notes from root note:",
                    "items": [note_name(s.root_note)],
                    "selected": 0,
                    "hint": "Knob 1: root note. BY POSITION: in sample order. "
                    "AS CREATED: in the order they were made",
                },
            }
        if self.page.name == "SLICE":
            return base | self._waveform_panel()
        if self.page.name == "SAMPLES":
            return base | {
                "folder": f"{len(s.samples)} in this kit, in the sample lane's order",
                "list": [smp.name for smp in s.samples],
                "selected": next(
                    (i for i, smp in enumerate(s.samples) if smp.sample_id == s.selected_sample), -1
                ),
                "stems": s.stems if s.stems != "idle" else "",
                "stems_progress": s.stems_progress,
            }
        if self.page.name == "BROWSE":
            return base | {"full": True, "browser": self._browser_columns()}
        if self.page.name in PARAM_PAGES:
            selected = s.slice(s.selected_slice)
            if self.slice_scope and selected is not None:
                return base | {
                    "scope": self._scope_name(),
                    "scope_color": self.theme_color(
                        slice_color(self.slice_color_index(selected.argb))
                    )
                    or "play",
                    "info": [
                        "Changes this slice only",
                        "Its own values: knobs in the lock colour",
                        "Delete + knob: follow the sample again",
                    ],
                }
            return base | {
                "scope": "SAMPLE",
                "scope_color": "play",
                "info": [
                    title.name if title else "",
                    "Changes every slice that follows it",
                    "SLICE (top left) edits one slice",
                ],
            }
        return base

    def _scope_name(self) -> str:
        """SLICE n (its pad's number) or SAMPLE: what the parameter pages change."""
        selected = self.session.slice(self.session.selected_slice)
        if not (self.slice_scope and selected is not None):
            return "SAMPLE"
        number = next(n + 1 for n, sl in enumerate(self.ordered_slices()) if sl is selected)
        return f"SLICE {number}"

    def _browser_columns(self) -> list[dict]:
        """Up to three columns, like Live's browser: where you came from, the folder you're
        in, and what the highlighted folder holds."""

        def column(listing: Listing, selected: int, active: bool) -> dict:
            names = [
                e.name + ("/" if e.kind == "dir" else "  (kit)" if e.kind == "preset" else "")
                for e in listing.entries
            ]
            first = max(0, min(selected - BROWSER_ROWS // 2, len(names) - BROWSER_ROWS))
            return {
                "title": listing.directory.rstrip("/").rsplit("/", 1)[-1] or "PLACES",
                "names": names[first : first + BROWSER_ROWS],
                "selected": selected - first,
                "active": active,
                "more_above": first > 0,
                "more_below": first + BROWSER_ROWS < len(names),
            }

        current = self.listing(self.browse_dir)
        columns = []
        if self.browse_dir:
            parent = self.listing(current.parent)
            paths = [e.path for e in parent.entries]
            here = current.directory or self.browse_dir
            columns.append(column(parent, paths.index(here) if here in paths else -1, False))
        columns.append(column(current, self.file_index, True))
        entry = self.current_file()
        if entry is not None and entry.kind == "dir":
            columns.append(column(self.listing(entry.path), -1, False))
        elif entry is not None:
            if entry.kind == "preset":
                lines = ["Kit", "LOAD PRESET replaces the kit"]
            else:
                lines = ["SAMPLE", "ADD TO KIT adds it", "REPLACE KIT starts over with it"]
            lines.append(
                f"Preview: {self.session.audition}" if self.auto_preview else "Preview off"
            )
            columns.append({"title": entry.name, "lines": lines})
        return columns

    def _waveform_panel(self) -> dict:
        s = self.session
        start, length = self.view_start, self.view_len
        peaks = (
            s.peaks if s.peaks and s.peaks[0] == start and s.peaks[1] == start + length else None
        )
        slices = [
            {
                "start": sl.start,
                "end": sl.end,
                "color": slice_color(self.slice_color_index(sl.argb)),
                "selected": sl.index == s.selected_slice,
                "number": n + 1,
            }
            for n, sl in enumerate(self.ordered_slices())
            if sl.end >= start and sl.start <= start + length
        ]
        chop = s.chop_positions if self._auto_open and s.chop_slice >= 0 else []
        return {
            "full": True,
            "view_start": start,
            "view_len": length,
            "peaks": peaks[2] if peaks else None,
            "slices": slices,
            "playheads": list(s.playheads),
            "chop_pos": s.chop_pos,
            "chop": list(chop),
            "analyzing": s.chop_analyzing and self._auto_open,
            "bank": self.bank,
        }

    @_reads_session
    def view(self) -> dict:
        return super().view()

    @_reads_session
    def button_colors(self) -> dict[str, str]:
        return super().button_colors()

    def snapshot(self) -> dict:
        return super().snapshot() | {"slice_scope": self.slice_scope}

    def restore(self, state: dict) -> None:
        super().restore(state)
        if isinstance(state.get("slice_scope"), bool):
            self.slice_scope = state["slice_scope"]
