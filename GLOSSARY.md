# Reorder Subtitles

A TUI for reordering and toggling subtitle tracks across folders of videos.

## Language

### Browsing

**Video browser**: The app-lifetime module rooted at the **Browsed root** that
lists directories, probes videos lazily, caches **Probe outcome**s, and owns the
**Video collection**. _Avoid_: file browser, video loader, session

**Video collection**: The videos discovered across browsed directories, keyed by
resolved path and each holding its **Probe outcome**. _Avoid_: video list,
session, workspace

**Browsed root**: The directory the app is launched on, anchoring relative paths
and **Destination**s. _Avoid_: workspace root, input folder

**Directory listing**: The filtered non-hidden subdirectories and supported
video files directly inside a directory. _Avoid_: folder contents, directory
contents

**Probe outcome**: The result of probing a video: either its **Video state** or
a **Probe failure**. _Avoid_: probe result, probe status

**Video state**: One video's **Original subtitle state** and **Committed
subtitle state**. _Avoid_: video model, video record

**Probe failure**: A video whose subtitle probe failed, carrying the failure
message. _Avoid_: probe error, broken video

### Tracks and editing

**Subtitle track**: One subtitle stream in a video, identified by its stream
index and described by its codec, language, and title. _Avoid_: subtitle stream,
track entry

**Original subtitle state**: A video's subtitle track decisions as first probed,
with every track kept. _Avoid_: initial state, baseline state

**Committed subtitle state**: The subtitle track decisions currently applied to
a video in the **Video collection**, changed by toggling or reordering. _Avoid_:
pending state, draft state, saved state

**Kept track**: A **Subtitle track** included in the video's output. _Avoid_:
checked track, enabled track

**Dropped track**: A **Subtitle track** excluded from the video's output.
_Avoid_: unchecked track, disabled track

**Changed video**: A video whose **Committed subtitle state** differs from its
**Original subtitle state**. _Avoid_: dirty video, modified video, diff

**Change**: One **Changed video**'s planned output, including its
**Destination**, kept tracks in order, and dropped tracks. _Avoid_:
modification, diff

### Preview

**Subtitle text**: The raw SRT text extracted from one subtitle track. _Avoid_:
transcript, captions, content, preview text

**Bitmap subtitle**: A **Subtitle track** stored as images rather than text,
such as PGS or VobSub. _Avoid_: image subtitle, graphical subtitle

**Subtitle preview outcome**: The result of resolving a **Subtitle track** for
preview: either its **Subtitle text** or an **Unavailable subtitle**. _Avoid_:
preview result, preview status

**Unavailable subtitle**: The side of a **Subtitle preview outcome** for a
**Subtitle track** whose text cannot be produced, because it is a **Bitmap
subtitle** or extraction failed. _Avoid_: preview error, failed preview

**Subtitle text cache**: The app-lifetime mapping from a subtitle track to its
**Subtitle preview outcome**. _Avoid_: session cache, preview cache

**Subtitle preview loader**: The app-lifetime module that resolves a highlighted
**Subtitle track** into a **Subtitle preview outcome** for the **Subtitle
preview**, owning the **Subtitle text cache**. _Avoid_: preview service, preview
manager

### Interface and saving

**Subtitle track selector**: The pane showing one video's subtitle tracks, where
tracks are kept or dropped and reordered with immediate effect. _Avoid_:
subtitle editor, subtitle list

**Subtitle preview**: The read-only pane showing the highlighted subtitle
track's subtitle text or its loading/unavailable state. _Avoid_: subtitle pane,
text area

**Destination root**: The directory that **Destination** paths are anchored
under, customizable on the Changes tab and defaulting to
`reorder_subtitles_output`. _Avoid_: output directory, destination folder

**Destination**: The planned output path of a **Changed video** under the
**Destination root**, mirroring its path relative to the **Browsed root**.
_Avoid_: output path, preview output, dry run

**Destination conflict**: A **Destination** path that already exists on disk,
marked with `*` in the Changes tab. _Avoid_: overwrite target, existing output

**Save run**: The sequential writing of all **Change**s in tree order, one
**Changed video** at a time, reporting progress and allowing retry, skip, or
cancellation. _Avoid_: save job, batch save, export

**Skipped video**: A **Changed video** not written during a **Save run**, either
because its **Destination conflict** was skipped or because its ffmpeg call
failed and the user chose Skip. _Avoid_: ignored video, failed video

**Canceled save**: A **Save run** stopped at the user's request after the
current video finishes, keeping completed outputs and writing nothing further.
_Avoid_: interrupted save, aborted save

**Aborted save**: A **Save run** stopped by choosing Cancel in the failure
dialog, keeping completed outputs and returning to the Changes tab. _Avoid_:
canceled save
