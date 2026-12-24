"""Tile source management with caching."""

import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import large_image
from large_image.exceptions import TileSourceError

from .config import get_settings


class NotAnImageError(FileNotFoundError, ValueError):
    """The file exists but its extension is not one the server opens.

    A FileNotFoundError, so every route answers 404: there is no such image.
    """


class SourceManager:
    """Manages tile sources with LRU caching.

    This class maintains a cache of open tile sources to avoid the overhead
    of repeatedly opening and closing large image files. Sources are evicted
    using an LRU (Least Recently Used) policy when the cache reaches its
    maximum size.
    """

    def __init__(self, image_dir: Path | None = None, max_sources: int | None = None):
        """Initialize the source manager.

        Args:
            image_dir: Directory containing images. If None, uses settings.
            max_sources: Maximum number of sources to cache. If None, uses settings.
        """
        settings = get_settings()
        self._image_dir = image_dir or settings.image_dir
        self._max_sources = max_sources or settings.source_cache_size
        # One entry per (file, tile format): see get_source.
        self._sources: OrderedDict[tuple[str, str], tuple[Any, float]] = OrderedDict()
        self._lock = threading.RLock()
        self._allowed_extensions = settings.allowed_extensions

    @property
    def image_dir(self) -> Path:
        """Get the image directory."""
        return self._image_dir

    @image_dir.setter
    def image_dir(self, value: Path) -> None:
        """Set the image directory and clear the cache."""
        with self._lock:
            self._image_dir = value
            self._sources.clear()

    def _resolve_image_path(self, image_id: str) -> Path:
        """Resolve an image ID to a file path.

        Resolution order:
        1. Database lookup (if storage_db_url is configured) — query wsi.slides
           by slide_id, construct absolute path from clinical_root + relative_path
        2. Direct path under image_dir
        3. Extension matching under image_dir

        A path outside image_dir, relative or absolute, is never opened.

        Args:
            image_id: Image identifier (filename, relative path, or slide_id).

        Returns:
            Absolute path to the image file.

        Raises:
            FileNotFoundError: If the image file doesn't exist, or the name fits
                more than one slide in the database.
        """
        # Normalize the image ID (handle URL encoding, etc.)
        image_id = image_id.replace('%2F', '/').replace('%5C', '\\')

        # 1. Database resolution (SDS-STR-001 §6)
        settings = get_settings()
        if settings.storage_db_url:
            from . import db
            slide = db.resolve_slide_path(image_id)
            if slide and slide.get('relative_path'):
                # Choose root based on collection (educational vs clinical)
                if slide.get('collection') == 'educational' and settings.storage_edu_root:
                    root = settings.storage_edu_root
                else:
                    root = settings.storage_clinical_root or self._image_dir
                db_path = Path(root) / slide['relative_path']
                if db_path.exists() and db_path.is_file():
                    return db_path.resolve()

        # 2. Try direct path under image_dir, 3. then with each extension
        for ext in ('', *self._allowed_extensions):
            candidate = self._path_in_image_dir(f'{image_id}{ext}')
            if candidate is not None and candidate.is_file():
                return candidate.resolve()

        raise FileNotFoundError(f'Image not found: {image_id}')

    def _path_in_image_dir(self, image_id: str) -> Path | None:
        """The path ``image_id`` names, or None when it lies outside image_dir.

        ``..`` is worked out from the text and the resulting path is the one opened.
        Links are not followed for the check: a folder linked into image_dir was put
        there by whoever runs the server, and its slides are served.
        """
        path = Path(os.path.normpath(self._image_dir / image_id))
        roots = (Path(os.path.normpath(self._image_dir)), self._image_dir.resolve())
        return path if any(path.is_relative_to(root) for root in roots) else None

    def _validate_extension(self, path: Path) -> None:
        """Validate that the file has an allowed extension.

        Args:
            path: Path to the image file.

        Raises:
            NotAnImageError: If the extension is not allowed.
        """
        suffixes = ''.join(path.suffixes).lower()
        if not any(suffixes.endswith(ext.lower()) for ext in self._allowed_extensions):
            raise NotAnImageError(f'File extension not allowed: {suffixes}')

    def get_source(
        self,
        image_id: str,
        style: dict | str | None = None,
        encoding: str | None = None,
        **kwargs,
    ) -> Any:
        """Get a tile source for the given image.

        A tile source encodes every tile it returns in the format it was
        opened with: getTile takes no format of its own. The cache therefore
        holds one source per (file, tile format). With the file alone as the
        key, whichever request reached a slide first fixed the format of all
        its later tiles, so a PNG or TIFF request could leave the viewer with
        .jpeg tiles that were not JPEG.

        Only the tile routes need to pass ``encoding``. getRegion, getThumbnail
        and getAssociatedImage take the output format with each call, so the
        routes built on them use the source in the default format and share it
        with the viewer's tiles.

        Args:
            image_id: Image identifier.
            style: Optional style configuration.
            encoding: Format of the tiles getTile returns (JPEG, PNG, TIFF).
                Defaults to the configured default encoding.
            **kwargs: Additional arguments passed to large_image.open().
                A source opened with any is not cached.

        Returns:
            TileSource instance.

        Raises:
            FileNotFoundError: If the image doesn't exist.
            TileSourceError: If the image can't be opened.
        """
        settings = get_settings()
        path = self._resolve_image_path(image_id)
        self._validate_extension(path)

        tile_encoding = encoding or settings.default_encoding

        # Styled sources, and sources opened with other arguments, are not
        # cached: the key says nothing about them.
        cache_key: tuple[str, str] | None = (str(path), tile_encoding)
        if style or kwargs:
            cache_key = None

        with self._lock:
            # Check cache (only for non-styled sources)
            if cache_key and cache_key in self._sources:
                source, _ = self._sources[cache_key]
                # Move to end (most recently used)
                self._sources.move_to_end(cache_key)
                self._sources[cache_key] = (source, time.time())
                return source

            # Open new source
            open_kwargs = {
                'encoding': tile_encoding,
                'jpegQuality': settings.jpeg_quality,
                'jpegSubsampling': settings.jpeg_subsampling,
            }

            # Handle style with ICC color management disabled by default.
            # ICC profile application transforms colors in ways that don't match
            # what viewers like QuPath display, so we disable it unless the
            # caller explicitly enables it.
            if style:
                # If caller provided a style, merge ICC disable unless they set it
                if isinstance(style, dict) and 'icc' not in style:
                    style = {**style, 'icc': False}
                open_kwargs['style'] = style
                open_kwargs['noCache'] = True
            else:
                # No style provided - just disable ICC
                open_kwargs['style'] = {'icc': False}

            open_kwargs.update(kwargs)

            try:
                source = large_image.open(str(path), **open_kwargs)
            except Exception as e:
                raise TileSourceError(f'Failed to open image: {e}') from e

            # Cache non-styled sources
            if cache_key:
                # Evict oldest if at capacity
                while len(self._sources) >= self._max_sources:
                    self._sources.popitem(last=False)

                self._sources[cache_key] = (source, time.time())

            return source

    def get_source_path(self, image_id: str) -> Path:
        """Get the resolved path for an image ID.

        Args:
            image_id: Image identifier.

        Returns:
            Resolved path to the image file.
        """
        return self._resolve_image_path(image_id)

    def list_images(self) -> list[str]:
        """List all available images in the image directory.

        Returns:
            List of image identifiers.
        """
        images = []
        for ext in self._allowed_extensions:
            pattern = f'**/*{ext}'
            for path in self._image_dir.glob(pattern):
                if path.is_file():
                    try:
                        rel_path = path.relative_to(self._image_dir)
                        images.append(str(rel_path))
                    except ValueError:
                        pass
        return sorted(set(images))

    def close_source(self, image_id: str) -> bool:
        """Close and remove a source from the cache.

        Args:
            image_id: Image identifier.

        Returns:
            True if the source was found and closed, False otherwise.
        """
        try:
            path = str(self._resolve_image_path(image_id))
        except FileNotFoundError:
            return False

        with self._lock:
            # A file can be open once per tile format; close them all.
            keys = [key for key in self._sources if key[0] == path]
            for key in keys:
                del self._sources[key]
            return bool(keys)

    def clear_cache(self) -> int:
        """Clear all cached sources.

        Returns:
            Number of sources that were cached.
        """
        with self._lock:
            count = len(self._sources)
            self._sources.clear()
            return count

    def cache_info(self) -> dict[str, Any]:
        """Get information about the source cache.

        Returns:
            Dictionary with cache statistics.
        """
        with self._lock:
            return {
                'cached_sources': len(self._sources),
                'max_sources': self._max_sources,
                # One line per file, as before; a file open in two tile
                # formats counts twice in cached_sources and is listed once.
                'sources': list(dict.fromkeys(path for path, _ in self._sources)),
                'entries': [
                    {'path': path, 'encoding': tile_encoding}
                    for path, tile_encoding in self._sources
                ],
            }


# Global source manager instance
_source_manager: SourceManager | None = None


def get_source_manager() -> SourceManager:
    """Get the global source manager instance."""
    global _source_manager
    if _source_manager is None:
        _source_manager = SourceManager()
    return _source_manager


def configure_source_manager(**kwargs) -> SourceManager:
    """Configure and return a new source manager instance."""
    global _source_manager
    _source_manager = SourceManager(**kwargs)
    return _source_manager
