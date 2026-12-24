"""Metadata endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from large_image.exceptions import TileSourceError

from ..models import ErrorResponse, ImageInfo, TileMetadata
from ..source_manager import SourceManager, get_source_manager

router = APIRouter()

logger = logging.getLogger(__name__)

# Registration order matters. Starlette tries routes in the order they are
# registered and the first match wins, and an {image_id:path} parameter also
# matches slashes. So '/metadata/{image_id:path}' matches
# '/metadata/<id>/internal' too; registered first, it would look for an image
# named '<id>/internal' and answer 404. Each more specific route is therefore
# registered ahead of the general route it overlaps. tests/test_route_order.py
# checks every route in the app.


@router.get(
    '/metadata/{image_id:path}/internal',
    summary='Get internal metadata',
    description='Get format-specific internal metadata.',
    responses={
        404: {'model': ErrorResponse},
        400: {'model': ErrorResponse},
    },
)
async def get_internal_metadata(
    image_id: str,
    source_manager: SourceManager = Depends(get_source_manager),
) -> dict[str, Any]:
    """Get internal (format-specific) metadata.

    This returns additional metadata that may be specific to the
    image format, such as TIFF tags, DICOM attributes, etc.

    Args:
        image_id: Image identifier.

    Returns:
        Internal metadata dictionary.
    """
    try:
        source = source_manager.get_source(image_id)
        return source.getInternalMetadata() or {}

    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    '/metadata/{image_id:path}',
    summary='Get image metadata',
    description='Get tile metadata including dimensions, tile size, levels, and magnification.',
    response_model=TileMetadata,
    responses={
        404: {'model': ErrorResponse},
        400: {'model': ErrorResponse},
    },
)
async def get_metadata(
    image_id: str,
    source_manager: SourceManager = Depends(get_source_manager),
) -> dict[str, Any]:
    """Get image tile metadata.

    Args:
        image_id: Image identifier.

    Returns:
        Tile metadata including dimensions, levels, magnification, etc.
    """
    try:
        source = source_manager.get_source(image_id)
        return source.getMetadata()

    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    '/info/{image_id:path}',
    summary='Get complete image info',
    description='Get complete image information including metadata and associated images.',
    response_model=ImageInfo,
    responses={
        404: {'model': ErrorResponse},
        400: {'model': ErrorResponse},
    },
)
async def get_image_info(
    image_id: str,
    source_manager: SourceManager = Depends(get_source_manager),
) -> dict[str, Any]:
    """Get complete image information.

    Args:
        image_id: Image identifier.

    Returns:
        Complete image info including metadata and associated images list.
    """
    try:
        path = source_manager.get_source_path(image_id)
        source = source_manager.get_source(image_id)
        metadata = source.getMetadata()

        # Get associated images list
        try:
            associated = source.getAssociatedImagesList() or []
        except Exception:
            associated = []

        return {
            'id': image_id,
            'path': str(path),
            'metadata': metadata,
            'associatedImages': associated,
        }

    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    '/associated/{image_id:path}/{name}',
    summary='Get associated image',
    description='Get an associated image by name (e.g., "label", "macro").',
    responses={
        200: {'content': {'image/jpeg': {}, 'image/png': {}}},
        404: {'model': ErrorResponse},
    },
)
async def get_associated_image(
    image_id: str,
    name: str,
    source_manager: SourceManager = Depends(get_source_manager),
):
    """Get an associated image.

    Args:
        image_id: Image identifier.
        name: Associated image name (e.g., "label", "macro").

    Returns:
        Associated image data.
    """
    from fastapi import Response

    try:
        source = source_manager.get_source(image_id)
    except FileNotFoundError:
        # This route also receives list requests for an image id that contains a
        # slash: /associated/dir/slide.svs arrives as image 'dir' with name
        # 'slide.svs'. When the part before the last slash is not an image (not
        # found, or refused by the extension check), the whole path is the image
        # id and the caller asked for its list.
        return await list_associated_images(f'{image_id}/{name}', source_manager)
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        # Check if the associated image exists
        available = source.getAssociatedImagesList() or []
        if name not in available:
            # The part before the last slash can be an image's name and a folder's
            # too, so this can still be a list request for an image in that folder.
            try:
                whole = source_manager.get_source(f'{image_id}/{name}')
                return whole.getAssociatedImagesList() or []
            except (FileNotFoundError, TileSourceError):
                pass
            raise HTTPException(
                status_code=404,
                detail=f'Associated image "{name}" not found. Available: {available}',
            )

        # A file can list an image that cannot be decoded, and the library
        # then raises whatever its decoder raised or returns nothing. Either
        # way there is no image to send: answer 404 and say why, not 500.
        try:
            result = source.getAssociatedImage(name)
        except (FileNotFoundError, TileSourceError):
            raise
        except Exception as e:
            logger.warning(
                'Associated image %r of %s could not be read: %s: %s',
                name, image_id, type(e).__name__, e,
            )
            result = None
        if not result:
            raise HTTPException(
                status_code=404,
                detail=f'Associated image "{name}" is listed in the file but could not be read.',
            )
        image_data, mime_type = result

        return Response(
            content=image_data,
            media_type=mime_type,
            headers={
                'Cache-Control': 'private, max-age=86400',
            },
        )

    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    '/associated/{image_id:path}',
    summary='List associated images',
    description='Get list of associated images (label, macro, thumbnail, etc.).',
    responses={
        404: {'model': ErrorResponse},
    },
)
async def list_associated_images(
    image_id: str,
    source_manager: SourceManager = Depends(get_source_manager),
) -> list[str]:
    """List available associated images.

    Associated images are secondary images embedded in whole slide images,
    such as label images, macro (overview) images, and thumbnails.

    Args:
        image_id: Image identifier.

    Returns:
        List of associated image names.
    """
    try:
        source = source_manager.get_source(image_id)
        return source.getAssociatedImagesList() or []

    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except TileSourceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    '/images',
    summary='List available images',
    description='List all available images in the configured image directory.',
)
async def list_images(
    source_manager: SourceManager = Depends(get_source_manager),
) -> list[str]:
    """List all available images.

    Returns:
        List of image identifiers.
    """
    return source_manager.list_images()
