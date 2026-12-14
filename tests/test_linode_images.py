import pytest

from bot.services.errors import LinodeError
from bot.services.linode import LinodeService


class StubImageService(LinodeService):
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def _request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return self.payload


@pytest.mark.asyncio
async def test_images_skip_invalid_catalogue_records() -> None:
    service = StubImageService(
        {
            "data": [
                {"id": "linode/ubuntu24.04", "label": "Ubuntu 24.04 LTS", "is_public": True},
                {"id": None, "label": "Malformed legacy image", "is_public": True},
                {"id": "linode/debian12", "label": "Debian 12", "deprecated": True},
            ]
        }
    )

    images = await service.list_images()

    assert [image.id for image in images] == ["linode/ubuntu24.04"]


@pytest.mark.asyncio
async def test_images_reject_non_list_catalogue() -> None:
    service = StubImageService({"data": {}})

    with pytest.raises(LinodeError, match="image catalogue"):
        await service.list_images()
