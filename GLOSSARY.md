# Reorder Subtitles

A TUI for reordering and toggling subtitle tracks in a flat folder of videos.

## Language

**Video collection**: The ordered set of videos in the folder being edited, keyed by path, tracking
each video's original and committed subtitle state. _Avoid_: video list, session, workspace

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
