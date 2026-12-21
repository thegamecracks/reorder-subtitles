"""Video tree browsing widget."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

from textual import work
from textual.binding import Binding, BindingType
from textual.message import Message
from textual.widgets import DirectoryTree
from textual.widgets._directory_tree import DirEntry
from textual.widgets._tree import TreeNode

from reorder_subtitles._browser import ProbeOutcome, VideoBrowser, video_row_prompt


class VideoTreeLoaded(Message):
    """Posted when a directory's video nodes have been added to the tree."""

    def __init__(self, videos: tuple[Path, ...]) -> None:
        """Store the video paths in tree order.

        :param videos: The videos loaded for the expanded directory.
        """
        super().__init__()
        self.videos = videos


class VideoTree(DirectoryTree):
    """Directory tree showing only browsable directories and video files."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "noop", show=False),
    ]

    def __init__(self, browser: VideoBrowser, *, widget_id: str | None = None) -> None:
        """Build the tree rooted at the browser's root directory.

        :param browser: The video browser that owns filtering and probing.
        :param widget_id: The widget ID.
        """
        self.browser = browser
        self._video_nodes: dict[Path, TreeNode[DirEntry]] = {}
        super().__init__(browser.root, id=widget_id)

    async def watch_path(self) -> None:
        """Reload the tree and label the root with the directory name."""
        await super().watch_path()
        resolved = self.browser.root.resolve()
        self.root.set_label(resolved.name or str(resolved))

    def action_noop(self) -> None:
        """Ignore Space on the video tree."""

    def action_select_cursor(self) -> None:
        """Expand directories on Enter, but never collapse the root header."""
        if self.cursor_node is self.root:
            return
        super().action_select_cursor()

    @work(thread=True, exit_on_error=False)
    def _load_directory(self, node: TreeNode[DirEntry]) -> list[Path]:
        """Load one directory through the browser's filtered listing.

        :param node: The directory node to populate.
        :returns: Its directories followed by its video files.
        """
        assert node.data is not None
        listing = self.browser.list_directory(node.data.path)
        return [*listing.directories, *listing.videos]

    def _populate_node(self, node: TreeNode[DirEntry], content: Iterable[Path]) -> None:
        """Add filtered children, label videos, and announce them for probing.

        :param node: The directory node being populated.
        :param content: The filtered child paths in tree order.
        """
        for child in node.children:
            if child.data is not None:
                self._video_nodes.pop(child.data.path, None)
        super()._populate_node(node, content)
        videos: list[Path] = []
        for child in node.children:
            if child.data is None or child.allow_expand:
                continue
            path = child.data.path
            self._video_nodes[path] = child
            child.set_label(video_row_prompt(path, self.browser.outcome(path)))
            videos.append(path)
        if node is self.root:
            self.call_after_refresh(self._select_first_video)
        self.post_message(VideoTreeLoaded(tuple(videos)))

    def _select_first_video(self) -> None:
        """Move the cursor to the first visible video node, if any."""
        for line in range(self.last_line + 1):
            node = self.get_node_at_line(line)
            if node is not None and not node.allow_expand:
                self.move_cursor(node)
                return

    def update_video(self, path: Path, outcome: ProbeOutcome) -> None:
        """Update a video node's label after a probe completes.

        :param path: The video path to update.
        :param outcome: Its probe outcome.
        """
        node = self._video_nodes.get(path)
        if node is not None:
            node.set_label(video_row_prompt(path, outcome))
