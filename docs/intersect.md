---
title: INTERSECT
nav_order: 9.5
description: "Chop and play the INTERSECT sampler from the Push, the way Live's Push chops with Simpler: waveform on the screen, slices on the pads, every parameter on the encoders."
---

# INTERSECT
{: .no_toc }

Press **Clip** to chop and play [INTERSECT](https://github.com/tucktuckg00se/INTERSECT), the sample slicer plugin, from the Push, the way Live's Push chops with Simpler. The waveform fills the screen, every slice is a pad in its own color, and the encoders move slice edges and reach every parameter. You don't need to open the plugin window.

1. TOC
{:toc}

## Setting up

1. Load INTERSECT (0.18 or later) on a track in your DAW.
2. Give that track **Pushtoo Out** as its MIDI input, like any synth you play from Pushtoo.
3. Press **Clip**. Pushtoo finds INTERSECT by itself; the screen says *Looking for INTERSECT…* until it does.

The pads' notes go to INTERSECT through the DAW, so they play in time and record like any other notes. Everything else goes directly to the plugin over its [remote control](https://tucktuckg00se.github.io/INTERSECT/remote-control-protocol/), which only listens on your own machine.

With INTERSECT on several tracks, the **Instance** encoder on the **Samples** page picks one, by track name where the DAW reports it. To always prefer one, name its track in your profile:

```yaml
intersect:
  channel: 1          # the pads' MIDI channel
  output: Pushtoo Out # or a hardware port
  track: Drums        # prefer the INTERSECT on this track
```

## Pads

Slices sit on the pads in the order they play in the sample, bottom-left first, 64 to a page. **Octave Up/Down** page through more.

| Do this | To |
| --- | --- |
| Pad | Play that slice and select it |
| **Shift** + pad | Select without playing |
| **Delete** + pad | Delete that slice |
| **Duplicate** | Duplicate the selected slice |
| **Undo** / **Shift + Undo** | Undo or redo in INTERSECT |

Pads light in the slices' colours from INTERSECT's current theme, and pads without a slice stay off. The selected slice's pad is in the theme's accent colour, and a pad you're holding lights brighter. During lazy chop, every pad you play drops a slice boundary where the sample is playing.

Open the plugin window once after loading INTERSECT: it reads its theme when the window opens. While the Push shows INTERSECT, its screen uses the same colours.

## D-pad

| Page | Left / Right | Up / Down |
| --- | --- | --- |
| Browse | Back out of a folder / open it (or add the sample, or load the kit) | Move through the folder |
| SET BPM menu | Shorter or longer | Shorter or longer |
| Anywhere else | The previous or next slice | Zoom in or out; **Shift + Up** shows the whole sample |

## Pages

The buttons under the screen pick a page. The buttons and names follow the plugin's, so the workflow is the same as with the mouse.

**SLICE**: the waveform with the slices on it, and how many there are.
- Encoders: pick a **SLICE**, move its **START** and **END**, **ZOOM** and **SCROLL**, and its note range as in the plugin's context row: **LOW**, **HIGH** and **ROOT**. With HIGH on LOW the slice plays from one key; raise HIGH and it plays across the range, at its own pitch on ROOT. Shift moves the edges four times finer.
- Buttons above, the plugin's action row:

  | Button | Does |
  | --- | --- |
  | **ADD** | Adds a slice over what the screen shows |
  | **LAZY** | Lazy chop; it reads **STOP** while it runs |
  | **AUTO** | Auto chop, over the waveform (below) |
  | **COPY** | Duplicates the selected slice |
  | **DEL** | Deletes the selected slice |
  | **ZX** | Snaps edges to zero crossings |
  | **FM** | Follow MIDI: playing a slice selects it |
  | **RESEQ** | Renumbers the slices' notes from a root note: **BY POSITION** in the sample or **AS CREATED**. Knob 1 sets the root note; **CANCEL** is where RESEQ was |

- An edge you turn previews right away and becomes one undo step when you let go.
- A button that can't act says why at the top right, as the plugin does: AUTO needs a slice selected, RESEQ at least two slices.

**Auto chop** (AUTO): the plugin's auto chop panel, over the waveform.
- Transients show as soon as you press AUTO. **SENS** and **MIN** move the marks as you turn them.
- **SPLIT TRANS** cuts at the marks; **SPLIT EQUAL** cuts the slice into **DIV** equal parts. **CANCEL**, in AUTO's place, closes it without cutting.

**PITCH**, **FILTER**, **AMP**, **PLAYBACK**: every parameter INTERSECT has, in the same units as the plugin.
- **SAMPLE** and **SLICE**, top left, choose what the knobs change, like the tabs in the plugin. The screen says which in large type: **SAMPLE**, or **SLICE 3** in that slice's colour. SLICE needs a slice selected.
- A slice value you change is that slice's own, and its knob turns the plugin's lock colour. **Delete** + touch a knob makes it follow the sample again.
- **L START** and **L LEN** (PLAYBACK, SLICE only) set the slice's loop, turning like its edges. L LEN at *Whole* loops to the slice's end.
- **SET BPM** (PITCH) opens the plugin's list of lengths, 16 bars to a 1/16 note. Turn any knob or use the D-pad to choose, and **APPLY** sets the BPM so the slice (or sample) lasts that long.
- **MORE** shows the rest of a page that has more than eight parameters.

**SAMPLES**: the samples in the kit, listed beside the knobs.
- Encoders: pick a **SAMPLE**, the **ROOT** note for new slices, and the INTERSECT **INSTANCE**.
- Buttons: **DELETE** the sample, separate **STEMS** (install a model in the plugin's STEMS panel first) or **STOP STEMS**, **SET BPM** for the whole sample, and **MOVE LEFT** / **MOVE RIGHT** to reorder it, as dragging does in the sample lane.

**BROWSE**: files and kits, in columns like Live's browser: the folder you came from, the one you're in, and what the highlighted folder holds or what the highlighted file is.
- Turn any knob, or use the D-pad, to move through the folder. With **PREVIEW** on, each sample plays as you land on it; **STOP** stops it.
- The first buttons follow what's highlighted, as in the plugin: **OPEN** a folder; **ADD TO KIT** adds a sample to the session and **REPLACE KIT** starts over with it; **LOAD PRESET** loads a kit. **BACK** goes up a folder.
- **SAVE KIT** saves the session to INTERSECT's preset library.

Settings stay in the plugin: theme, scale, NRPN, the stem model folder and device, and downloads.

## Other controllers

INTERSECT's remote control isn't specific to the Push: a controller for Maschine, a Launchpad or TouchOSC can do all of this too. Its [protocol](https://tucktuckg00se.github.io/INTERSECT/remote-control-protocol/) and a small reference client are in the INTERSECT repo.
