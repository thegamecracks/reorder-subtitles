# Reorder Subtitles

A TUI for reordering and toggling subtitle tracks across folders of videos.

## Language

**Video browser**: The app-lifetime module rooted at the input directory that lists directories,
probes videos lazily, caches outcomes, and owns the **Video collection**. _Avoid_: file browser,
video loader, session

**Video collection**: The videos discovered across browsed directories, keyed by resolved path and
tracking each video's original and committed subtitle state and probe outcome. _Avoid_: video list,
session, workspace

**Subtitle track**: One subtitle stream in a video, identified by its stream index and described by
its codec, language, and title. _Avoid_: subtitle stream, track entry

**Subtitle text**: The raw SRT text extracted from one subtitle track. _Avoid_: transcript,
captions, content, preview text

**Subtitle draft**: The editable working copy of one video's subtitle track order and kept/dropped
state, tied to that video. _Avoid_: draft list, edit buffer

**Subtitle preview**: The read-only pane showing the highlighted subtitle track's subtitle text or
its loading/unavailable state. _Avoid_: subtitle pane, text area

**Subtitle text cache**: The app-lifetime mapping from a subtitle track (video path and stream
index) to its subtitle text or cached extraction failure. _Avoid_: session cache, preview cache

**Subtitle preview loader**: The app-lifetime module that resolves a highlighted **Subtitle track**
into **Subtitle text** or an unavailable outcome for the **Subtitle preview**, owning the **Subtitle
text cache**. _Avoid_: preview service, preview manager
