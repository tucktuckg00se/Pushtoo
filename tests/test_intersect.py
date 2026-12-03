"""INTERSECT mode against a fake INTERSECT: discovery, state mirroring, pads, encoders,
parameter pages built from params/describe, and the screens."""

import json
import os
import socket
import struct
import threading
import time

import cairo
import pytest
from push2_python import constants as c

from pushtoo.modes.intersect import osc
from pushtoo.modes.intersect.client import IntersectClient
from pushtoo.modes.intersect.mode import PAGE_NAMES, IntersectMode
from pushtoo.modes.intersect.params import scale_for, value_text
from pushtoo.modes.intersect.session import ParamInfo
from pushtoo.profiles.schema import IntersectSettings
from pushtoo.render.screens import HEIGHT, WIDTH, draw_view
from pushtoo.theme import DEFAULT_THEME, OFF
from pushtoo.ui.controls import INCREMENTS_PER_STEP
from tests.test_router import make_router

P = "/intersect/"
PARAMS = [  # field, name, group, unit, min, max, step, choices, levels, lockable
    (1, "PITCH", "TIME/PITCH", "st", -48.0, 48.0, 1.0, "", 3, 1),
    (2, "ALGO", "TIME/PITCH", "", 0.0, 2.0, 1.0, "Repitch;Signalsmith;Bungee", 3, 1),
    (4, "ATK", "AMP", "ms", 0.0, 1000.0, 0.0, "", 3, 1),
    (15, "GAIN", "AMP", "dB", -100.0, 24.0, 0.0, "", 3, 1),
    (25, "CUT", "FILTER", "Hz", 20.0, 20000.0, 0.0, "", 3, 1),
    (9, "NOTE", "NOTES", "", 0.0, 127.0, 1.0, "", 2, 0),
    (52, "HIGH", "NOTES", "", 0.0, 127.0, 1.0, "", 2, 0),
    (53, "ROOT", "NOTES", "", 0.0, 127.0, 1.0, "", 2, 0),
    (50, "L START", "PLAYBACK", "smp", 0.0, 1e7, 1.0, "", 2, 1),
    (51, "L LEN", "PLAYBACK", "smp", 0.0, 1e7, 1.0, "", 2, 1),
]


class FakeIntersect:
    """Speaks enough of the protocol: two slices on a 2 s sample, peaks, params."""

    def __init__(self, directory) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.received: list[tuple[str, list]] = []
        self.client_port = 0
        self.slices = [[0, 44100], [44100, 88200]]
        self.selected = 0
        self._stop = threading.Event()
        (directory / "fake.json").write_text(
            json.dumps(
                {
                    "instanceId": "fake",
                    "port": self.port,
                    "pid": os.getpid(),
                    "protocolVersion": 1,
                    "pluginVersion": "test",
                    "trackName": "Drums",
                }
            )
        )
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def send(self, address: str, *args) -> None:
        self.sock.sendto(osc.encode(P + address, *args), ("127.0.0.1", self.client_port))

    def state(self) -> None:
        self.send(
            "state/global", len(self.slices), self.selected, 1, 36, 1, 0, 88200, 44100.0, 1, 0, 0, 0
        )
        self.send("state/sample", 0, 1, 0, 88200, "hits.wav")
        for i, (start, end) in enumerate(self.slices):
            self.send(
                "state/slice",
                i,
                1,
                start,
                end,
                36 + i,
                36 + i,
                36 + i,
                ((i + 1) * 0x0F0F0F) - 2**24,
                0,
                0,
            )
        self.send("state/param", "slice", self.selected, 1, 0.0, 0)
        self.send("state/param", "slice", self.selected, 15, -6.0, 1)
        self.send("state/param", "sample", 1, 1, 0.0, 0)
        keys = ["accent", "text2", "waveform", "color5"] + [f"slice{n}" for n in range(16)]
        colours = [0xFF3FD8D8, 0xFFCCD0D8, 0xFFB2C6D8, 0xFFCC4444] + [
            0xFF000000 | (n * 0x0F0F0F) for n in range(16)
        ]
        self.send("state/theme", "dark", ";".join(keys), struct.pack("<20I", *colours))
        self.send("state/sync", 1)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, _ = self.sock.recvfrom(65536)
            except TimeoutError:
                continue
            for address, args in osc.decode(data):
                name = address[len(P) :]
                self.received.append((name, args))
                if name == "hello":
                    self.client_port = args[1]
                    self.send("hello/ack", 1, "fake", "test", "Drums")
                    self.state()
                elif name == "params/describe":
                    for p in PARAMS:
                        self.send("param/info", *p)
                    self.send("param/info/end", len(PARAMS))
                elif name == "view/peaks":
                    _, req, start, end, width = args
                    self.send("peaks", req, start, end, bytes([0x90, 0x70] * width))
                elif name == "ping":
                    self.send("pong")
                elif name == "files/list":
                    _, req, directory = args
                    if directory == "":
                        entries = [("dir", "Samples", "/s")]
                    else:
                        entries = [
                            ("dir", "Drums", "/s/Drums"),
                            ("audio", "kick.wav", "/s/kick.wav"),
                        ]
                    for i, entry in enumerate(entries):
                        self.send("files/entry", req, i, *entry)
                    parent = "" if directory in ("", "/s") else "/s"
                    self.send("files/end", req, len(entries), directory, parent)
                elif name == "slice/select":
                    self.selected = args[0]
                    self.state()

    def last(self, name: str) -> list | None:
        return next((args for n, args in reversed(self.received) if n == name), None)

    def close(self) -> None:
        self._stop.set()
        self.thread.join(1)
        self.sock.close()


def wait_for(condition, seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture
def rig(tmp_path):
    server = FakeIntersect(tmp_path)
    router, virtual, *_ = make_router()
    held = {"shift": False, "delete": False}
    mode: IntersectMode | None = None

    def notify(kind: str) -> None:
        mode.client_changed(kind)

    client = IntersectClient(notify, instances_dir=tmp_path, fixed_ports=())
    mode = IntersectMode(
        router,
        IntersectSettings(channel=2),
        notify=notify,
        shift=lambda: held["shift"],
        delete=lambda: held["delete"],
        client=client,
    )
    mode.start()
    wait_for(
        lambda: (
            client.connected
            and len(client.session.param_infos) == len(PARAMS)
            and client.session.num_slices == 2
        )
    )
    yield mode, server, virtual.sent, held
    mode.close()
    server.close()


def test_connects_through_the_discovery_file_and_mirrors_state(rig):
    mode, server, _, _ = rig
    assert mode.client.server.track == "Drums"
    assert [(s.start, s.end) for s in mode.session.slices] == [(0, 44100), (44100, 88200)]
    assert mode.view_len == 88200  # the whole sample until you zoom
    wait_for(lambda: server.last("view/peaks") is not None)


def test_pads_play_slice_notes_and_select(rig):
    mode, server, sent, held = rig
    mode.pad_pressed(0, 1, 100)  # bottom row, second pad: the second slice in time
    assert sent[-1] == [0x90 | 1, 37, 100]  # channel 2 from the profile
    wait_for(lambda: server.last("slice/select") == [1])
    mode.pad_released(0, 1)
    assert sent[-1][0] & 0xF0 in (0x80, 0x90) and sent[-1][1] == 37

    held["shift"] = True
    count = len(sent)
    mode.pad_pressed(0, 0, 100)  # Shift: select without playing
    assert len(sent) == count
    held["shift"], held["delete"] = False, True
    mode.pad_pressed(0, 0, 100)
    wait_for(lambda: server.last("slice/delete") == [0])


def test_start_encoder_moves_the_slice_edge(rig):
    mode, server, _, _ = rig
    assert mode.page.name == "SLICE"
    mode.encoder_turned(1, INCREMENTS_PER_STEP * 3)  # Start, to the right
    wait_for(lambda: server.last("slice/bounds") is not None)
    index, start, end = server.last("slice/bounds")
    assert index == 0 and start > 0 and end == 44100
    assert mode.session.slice(0).start == start  # shown before INTERSECT echoes it


def test_param_pages_come_from_params_describe(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(1)  # PITCH
    names = [ctl.name if ctl else None for ctl in mode.page.controls]
    assert names[:2] == ["PITCH", "ALGO"]
    mode.encoder_turned(0, INCREMENTS_PER_STEP)
    wait_for(lambda: server.last("slice/param") is not None)
    assert server.last("slice/param") == [0, 1, 1.0]
    mode.lower_pressed(3)  # AMP: the slice's own gain is locked, so it shows amber
    gain = next(ctl for ctl in mode.page.controls if ctl and ctl.name == "GAIN")
    assert gain.color == "ix_color5" and gain.text() == "-6.0 dB"  # INTERSECT's lock colour
    assert [o.label for o in mode.page.options[:2]] == ["SAMPLE", "SLICE"]
    assert mode.panel()["scope"] == "SLICE 1"
    mode.upper_pressed(0)  # SAMPLE: the sample's values instead
    assert mode.panel()["scope"] == "SAMPLE"
    mode.encoder_turned(0, INCREMENTS_PER_STEP)
    wait_for(lambda: server.last("sample/param") is not None)


def test_slow_turns_add_up(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(1)
    for _ in range(INCREMENTS_PER_STEP):
        mode.encoder_turned(0, 1)  # the pages are rebuilt between turns
    wait_for(lambda: server.last("slice/param") is not None)


def test_undo_goes_to_intersect(rig):
    mode, server, _, _ = rig
    mode.undo(redo=False)
    mode.undo(redo=True)
    wait_for(lambda: server.last("redo") is not None and server.last("undo") is not None)


def test_every_page_renders(rig):
    mode, _, _, _ = rig
    surface = cairo.ImageSurface(cairo.FORMAT_RGB16_565, WIDTH, HEIGHT)
    ctx = cairo.Context(surface)
    wait_for(lambda: mode.session.peaks is not None)
    for index in range(len(PAGE_NAMES)):
        mode.select_page(index)
        view = mode.view()  # as the App sends it: INTERSECT's colours over Pushtoo's
        draw_view(ctx, view | {"theme": dict(DEFAULT_THEME) | mode.screen_theme()})
    mode.client.server = None  # disconnected: says what it's looking for
    draw_view(ctx, mode.view())


def test_scales_round_trip_and_read_well():
    cutoff = ParamInfo(25, "CUT", "FILTER", "Hz", 20.0, 20000.0, 0.0, (), 3, True)
    scale = scale_for(cutoff)
    assert scale.kind == "log"
    assert abs(scale.value(scale.index(1000.0)) - 1000.0) / 1000.0 < 0.03
    assert value_text(cutoff, 8200.0) == "8.20k"
    attack = ParamInfo(4, "ATK", "AMP", "ms", 0.0, 1000.0, 0.0, (), 3, True)
    assert value_text(attack, 5.0) == "5.0 ms"
    assert scale_for(attack).value(0) == 0.0


def test_osc_round_trip():
    packet = osc.encode("/intersect/x", 1, 2.5, "hi", b"\x01\x02\x03")
    [(address, args)] = osc.decode(packet)
    assert address == "/intersect/x"
    assert (
        args[0] == 1
        and abs(args[1] - 2.5) < 1e-6
        and args[2] == "hi"
        and args[3] == b"\x01\x02\x03"
    )
    assert struct.calcsize(">i") == 4


def test_clip_opens_intersect_and_undo_goes_there(env):
    app, _ = env()
    app.button_pressed(c.BUTTON_CLIP)
    assert app.mode is app.intersect
    app.button_pressed(c.BUTTON_UNDO)
    assert app.keys.sent == []  # no Ctrl+Z to the focused window
    app.button_pressed(c.BUTTON_NOTE)
    app.button_pressed(c.BUTTON_UNDO)
    assert app.keys.sent == ["ctrl+z"]
    view = app.view()  # not connected: the screen says what it's looking for
    app.button_pressed(c.BUTTON_CLIP)
    assert app.view()["panel"]["connected"] is False and view


def test_pads_light_from_the_bottom_in_intersects_slice_colours(rig):
    mode, _, _, _ = rig
    colors = mode.pad_colors()
    assert colors[0][0] == "ix_accent"  # bottom-left: the first slice, selected
    assert colors[0][1] == "ix_slice2"  # its colour is the theme's slice2
    assert colors[0][2] == OFF and colors[7][0] == OFF  # no slice: off
    palette = mode.led_palette()
    assert palette["ix_slice2"] == (32, (0x1E, 0x1E, 0x1E))
    assert mode.screen_theme()["play"] == (0x3F, 0xD8, 0xD8)  # its accent on the screen


def test_dpad_walks_the_browser(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(6)  # BROWSE
    wait_for(lambda: "" in mode.session.listings)
    assert mode.current_file().name == "Samples"
    mode.button_pressed(c.BUTTON_RIGHT)  # into Samples
    wait_for(lambda: "/s" in mode.session.listings)
    assert mode.browse_dir == "/s" and mode.current_file().name == "Drums"
    mode.button_pressed(c.BUTTON_DOWN)
    wait_for(lambda: server.last("audition/play") == ["/s/kick.wav"])  # previews as you land
    columns = mode.panel()["browser"]
    assert [col["title"] for col in columns] == ["PLACES", "s", "kick.wav"]
    mode.button_pressed(c.BUTTON_LEFT)  # back out, onto the folder we came from
    assert mode.browse_dir == "" and mode.current_file().name == "Samples"


def test_dpad_steps_through_slices_outside_the_browser(rig):
    mode, server, _, _ = rig
    mode.button_pressed(c.BUTTON_RIGHT)
    wait_for(lambda: server.last("slice/select") == [1])


def test_slice_page_buttons_are_the_plugins_action_row(rig):
    mode, server, _, _ = rig
    assert [o.label for o in mode.page.options] == [
        "ADD", "LAZY", "AUTO", "COPY", "DEL", "ZX", "FM", "RESEQ"
    ]  # fmt: skip
    labels = [p["label"] for p in mode.view()["lower"] if p]
    assert "AUTO" not in labels and labels[0] == "SLICE"  # one AUTO: the button, not a page
    mode.upper_pressed(2)  # AUTO: auto chop over the waveform, detecting at once
    assert mode.page.name == "SLICE" and mode.panel()["full"]
    wait_for(lambda: server.last("chop/analyze") is not None)
    assert [o.label for o in mode.page.options[:3]] == ["SPLIT TRANS", "SPLIT EQUAL", "CANCEL"]
    assert [c.name for c in mode.page.controls if c] == ["SENS", "MIN", "DIV"]
    mode.upper_pressed(2)  # where AUTO was: CANCEL closes it, and the marks go
    wait_for(lambda: server.last("chop/cancel") is not None)
    assert mode.page.options[2].label == "AUTO"
    mode.upper_pressed(2)
    mode.upper_pressed(1)  # SPLIT EQUAL: into DIV parts, then the panel closes
    wait_for(lambda: server.last("slice/split") == [0, 16])
    assert mode.page.options[0].label == "ADD"


def test_reseq_asks_how_like_the_plugin(rig):
    mode, server, _, _ = rig
    mode.upper_pressed(7)  # RESEQ
    labels = [o.label if o else None for o in mode.page.options]
    assert labels[:2] == ["BY POSITION", "AS CREATED"] and labels[7] == "CANCEL"
    assert mode.panel()["menu"]["title"].startswith("Resequence")
    mode.upper_pressed(0)
    wait_for(lambda: server.last("midi/repack") == [1])
    assert mode.page.options[7].label == "RESEQ"  # closed again


def test_set_bpm_opens_a_menu_of_lengths(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(1)  # PITCH
    assert mode.page.options[2].label == "SET BPM"
    mode.upper_pressed(2)
    menu = mode.panel()["menu"]
    assert menu["items"][0] == "16 Bars" and menu["items"][menu["selected"]] == "1 Bar"
    assert [o.label for o in mode.page.options[2:4]] == ["APPLY", "CANCEL"]
    mode.encoder_turned(5, -INCREMENTS_PER_STEP * 2)  # any knob: two longer, 4 Bars
    mode.button_pressed(c.BUTTON_DOWN)  # the D-pad too: 2 Bars
    mode.upper_pressed(2)  # APPLY
    wait_for(lambda: server.last("slice/setbpm") == [0, 2.0])
    assert "menu" not in mode.panel()


def test_browse_buttons_say_what_they_do_and_every_knob_browses(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(6)  # BROWSE
    wait_for(lambda: "" in mode.session.listings)
    assert mode.page.options[0].label == "OPEN"  # a folder
    mode.button_pressed(c.BUTTON_RIGHT)
    wait_for(lambda: "/s" in mode.session.listings)
    mode.encoder_turned(4, INCREMENTS_PER_STEP)  # knob 5 moves through the folder too
    assert mode.current_file().name == "kick.wav"
    assert [o.label for o in mode.page.options[:2]] == ["ADD TO KIT", "REPLACE KIT"]
    mode.button_pressed(c.BUTTON_RIGHT)  # the D-pad's right adds it, like Return
    wait_for(lambda: server.last("sample/load") == [1, "/s/kick.wav"])


def test_full_screens_leave_the_button_labels_alone(rig):
    mode, _, _, _ = rig
    mode.lower_pressed(6)
    wait_for(lambda: "" in mode.session.listings)
    mode.button_pressed(c.BUTTON_RIGHT)
    wait_for(lambda: "/s" in mode.session.listings)

    def bands(view: dict) -> bytes:
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH, HEIGHT)
        draw_view(cairo.Context(surface), view | {"theme": dict(DEFAULT_THEME)})
        surface.flush()
        data, stride = bytes(surface.get_data()), surface.get_stride()
        return data[: 24 * stride] + data[(HEIGHT - 24) * stride :]

    view = mode.view()
    assert bands(view) == bands(view | {"panel": None})


def test_buttons_that_cant_act_say_why(rig):
    mode, server, _, _ = rig
    with mode.client.lock:
        mode.session.selected_slice = -1
    mode.upper_pressed(2)  # AUTO with no slice selected
    assert mode.panel()["status"] == "Select a slice first, then press AUTO"
    assert mode.panel()["status_warning"]
    assert server.last("chop/analyze") is None
    with mode.client.lock:
        mode.session.num_slices = 1
    mode.upper_pressed(7)  # RESEQ with one slice
    assert mode.panel()["status"] == "Need at least 2 slices to resequence"
    assert mode.page.options[7].label == "RESEQ"


def test_slice_knobs_set_the_note_range_like_the_plugin(rig):
    mode, server, _, _ = rig
    assert [c.name if c else None for c in mode.page.controls][5:] == ["LOW", "HIGH", "ROOT"]
    mode.encoder_turned(6, INCREMENTS_PER_STEP * 4)  # HIGH up four
    wait_for(lambda: server.last("slice/param") == [0, 52, 40.0])
    mode.encoder_turned(7, -INCREMENTS_PER_STEP * 3)  # ROOT can't go under LOW
    wait_for(lambda: server.last("slice/param") == [0, 53, 36.0])


def test_loop_points_turn_in_frames_on_playback(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(4)  # PLAYBACK, SLICE scope
    names = [c.name for c in mode.page.controls if c]
    assert names == ["L START", "L LEN"]
    assert mode.page.controls[1].text() == "Whole"
    mode.encoder_turned(0, INCREMENTS_PER_STEP)
    wait_for(lambda: server.last("slice/param") is not None)
    index, field, frames = server.last("slice/param")
    assert (index, field) == (0, 50) and 0 < frames < 44100
    mode.upper_pressed(0)  # SAMPLE: loop points are a slice's own
    assert [c.name for c in mode.page.controls if c] == []


def test_samples_move_like_dragging_in_the_sample_lane(rig):
    mode, server, _, _ = rig
    mode.lower_pressed(5)  # SAMPLES
    labels = [o.label if o else None for o in mode.page.options]
    assert labels[6:] == ["MOVE LEFT", "MOVE RIGHT"]
    assert mode.view()["panel"]["list"] == ["hits.wav"]  # beside the knobs
    mode.upper_pressed(7)  # one sample: nowhere to go
    assert server.last("sample/reorder") is None
