import re
import shutil
import tempfile
import types
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import meteorjson as json
import pytest
import responses
from pydantic import ValidationError

from darwin.client import Client
from darwin.config import Config
from darwin.dataset import RemoteDataset
from darwin.dataset.download_manager import (
    _download_image_from_json_annotation,
    download_all_images_from_annotations,
)
from darwin.dataset.release import Release, ReleaseStatus
from darwin.dataset.remote_dataset_v2 import (
    RemoteDatasetV2,
    _find_files_to_upload_as_multi_file_items,
    _find_files_to_upload_as_single_file_items,
)
from darwin.dataset.upload_manager import ItemMergeMode, LocalFile, UploadHandlerV2
from darwin.datatypes import ManifestItem, ObjectStore, SegmentManifest
from darwin.exceptions import UnsupportedExportFormat, UnsupportedFileType
from darwin.item import DatasetItem
from darwin.utils.utils import SLOTS_GRID_MAP
from tests.fixtures import *


@pytest.fixture
def mock_is_file_extension_allowed():
    with patch("darwin.dataset.download_manager.is_file_extension_allowed") as mock:
        yield mock


@pytest.fixture
def annotation_name() -> str:
    return "test_video.json"


@pytest.fixture
def annotation_content() -> Dict[str, Any]:
    # return {
    #     "image": {
    #         "width": 1920,
    #         "height": 1080,
    #         "filename": "test_video.mp4",
    #         "fps": 20.0,
    #         "frame_urls": ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"],
    #     },
    #     "annotations": [
    #         {
    #             "frames": {
    #                 "0": {
    #                     "polygon": {
    #                         "path": [
    #                             {"x": 0, "y": 0},
    #                             {"x": 1, "y": 1},
    #                             {"x": 1, "y": 0},
    #                         ]
    #                     }
    #                 },
    #                 "2": {
    #                     "polygon": {
    #                         "path": [
    #                             {"x": 5, "y": 5},
    #                             {"x": 6, "y": 6},
    #                             {"x": 6, "y": 5},
    #                         ]
    #                     }
    #                 },
    #                 "4": {
    #                     "polygon": {
    #                         "path": [
    #                             {"x": 9, "y": 9},
    #                             {"x": 8, "y": 8},
    #                             {"x": 8, "y": 9},
    #                         ]
    #                     }
    #                 },
    #             },
    #             "name": "test_class",
    #             "segments": [[0, 3]],
    #         }
    #     ],
    # }
    return {
        "version": "2.0",
        "schema_ref": "https://darwin-public.s3.eu-west-1.amazonaws.com/darwin_json/2.0/schema.json",
        "item": {
            "name": "test_video.mp4",
            "path": "/",
            "source_info": {
                "dataset": {
                    "name": "v7-darwin-json-v2",
                    "slug": "v7-darwin-json-v2",
                    "dataset_management_url": "test_url",
                },
                "item_id": "test_item_id",
                "team": {"name": "Test team", "slug": "test-team"},
                "workview_url": "test_url",
            },
            "slots": [
                {
                    "type": "video",
                    "slot_name": "0",
                    "width": 1920,
                    "height": 1080,
                    "fps": 20.0,
                    "thumbnail_url": "",
                    "source_files": [{"file_name": "test_video.mp4", "url": ""}],
                    "frame_count": 3,
                    "frame_urls": ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"],
                }
            ],
        },
        "annotations": [
            {
                "name": "test_class",
                "slot_names": ["0"],
                "ranges": [[0, 3]],
                "hidden_areas": [[1, 2]],
                "id": "test_id",
                "frames": {
                    "0": {
                        "bounding_box": {"x": 0, "y": 0, "w": 1, "h": 1},
                        "polygon": {
                            "paths": [
                                [{"x": 0, "y": 0}, {"x": 1, "y": 1}, {"x": 1, "y": 0}]
                            ],
                        },
                        "keyframe": True,
                    },
                    "2": {
                        "bounding_box": {"x": 5, "y": 5, "w": 1, "h": 1},
                        "polygon": {
                            "paths": [
                                [{"x": 5, "y": 5}, {"x": 6, "y": 6}, {"x": 6, "y": 5}]
                            ],
                        },
                        "keyframe": True,
                    },
                    "4": {
                        "bounding_box": {"x": 8, "y": 8, "w": 1, "h": 1},
                        "polygon": {
                            "paths": [
                                [{"x": 9, "y": 9}, {"x": 8, "y": 8}, {"x": 8, "y": 9}]
                            ],
                        },
                        "keyframe": True,
                    },
                },
            }
        ],
    }


@pytest.fixture
def darwin_client(
    darwin_config_path: Path,
    darwin_datasets_path: Path,
    team_slug_darwin_json_v2: str,
) -> Client:
    config = Config(darwin_config_path)
    config.put(["global", "api_endpoint"], "http://localhost/api")
    config.put(["global", "base_url"], "http://localhost")
    config.put(["teams", team_slug_darwin_json_v2, "api_key"], "mock_api_key")
    config.put(
        ["teams", team_slug_darwin_json_v2, "datasets_dir"], str(darwin_datasets_path)
    )
    return Client(config)


@pytest.fixture
def create_annotation_file(
    darwin_datasets_path: Path,
    team_slug_darwin_json_v2: str,
    dataset_slug: str,
    release_name: str,
    annotation_name: str,
    annotation_content: dict,
):
    annotations: Path = (
        darwin_datasets_path
        / team_slug_darwin_json_v2
        / dataset_slug
        / "releases"
        / release_name
        / "annotations"
    )
    annotations.mkdir(exist_ok=True, parents=True)

    with (annotations / annotation_name).open("w") as f:
        op = json.dumps(annotation_content).decode("utf-8")
        f.write(op)


@pytest.fixture()
def files_content() -> Dict[str, Any]:
    return {
        "items": [
            {
                "id": "018c6826-766c-d596-44b3-46159c7c23bc",
                "name": "segment_1.mp4",
                "priority": 0,
                "status": "new",
                "path": "/",
                "tags": [],
                "cursor": "018c6826-766c-d596-44b3-46159c7c23bc",
                "layout": {"type": "simple", "version": 1, "slots": ["0"]},
                "uploads": [],
                "slots": [
                    {
                        "id": "daf0b44e-b328-4d6b-8148-e7f348cd16f5",
                        "type": "video",
                        "metadata": {
                            "height": 1920,
                            "native_fps": 30,
                            "segment_index": [
                                "#EXTM3U",
                                "#EXT-X-VERSION:3",
                                "#EXT-X-TARGETDURATION:11",
                                "#EXT-X-MEDIA-SEQUENCE:0",
                                "#EXTINF:11.500000,",
                                "data/teams/3961/partition_53/018c6826-766c-d596-44b3-46159c7c23bc/uploads/dc647e0e-917f-4586-8b51-2ebc37613884.mp4/segments/000000000.ts",
                                "#EXT-X-ENDLIST",
                                "",
                            ],
                            "width": 1080,
                        },
                        "file_name": "segment_1.mp4",
                        "fps": 0.58,
                        "slot_name": "0",
                        "total_sections": 7,
                        "sectionless": False,
                        "upload_id": "dc647e0e-917f-4586-8b51-2ebc37613884",
                        "size_bytes": 12220902,
                        "is_external": False,
                        "streamable": True,
                    }
                ],
                "inserted_at": "2023-12-14T11:46:40Z",
                "updated_at": "2023-12-14T11:46:40Z",
                "dataset_id": 611387,
                "archived": False,
                "processing_status": "complete",
                "workflow_status": "new",
                "slot_types": ["video"],
            },
            {
                "id": "018cf7e3-a43d-8d2b-cc04-375004360f51",
                "name": "hang_-_30902 (540p).mp4",
                "priority": 0,
                "status": "new",
                "path": "/",
                "tags": [],
                "cursor": "018cf7e3-a43d-8d2b-cc04-375004360f51",
                "layout": {"type": "simple", "version": 1, "slots": ["0"]},
                "uploads": [],
                "slots": [
                    {
                        "id": "8d8ebdd0-e405-4ff4-9899-ecc91f39322c",
                        "type": "video",
                        "metadata": {
                            "frames_manifests": [
                                {
                                    "total_frames": 611,
                                    "url": "https://darwin.v7labs.com/s/data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/frames_manifest.txt?token=SFMyNTY.eyJleHAiOjE3MDcwNjkxOTcsImtleV9wcmVmaXgiOiJkYXRhL3RlYW1zLzM5NjEvcGFydGl0aW9uXzUzLzAxOGNmN2UzLWE0M2QtOGQyYi1jYzA0LTM3NTAwNDM2MGY1MS8ifQ.A5lUGz5VFnzEs6NUi4vYw9mw17kqGSzu0FVoBBt1oXE",
                                    "visible_frames": 25,
                                }
                            ],
                            "height": 540,
                            "native_fps": 25,
                            "segment_index": [
                                "#EXTM3U",
                                "#EXT-X-VERSION:3",
                                "#EXT-X-TARGETDURATION:3",
                                "#EXT-X-MEDIA-SEQUENCE:0",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000000.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000001.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000002.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000003.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000004.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000005.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000006.ts",
                                "#EXTINF:3.040000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000007.ts",
                                "#EXTINF:0.120000,",
                                "data/teams/3961/partition_53/018cf7e3-a43d-8d2b-cc04-375004360f51/uploads/fc994bd0-61a7-4c1f-b9d2-0715b3c51e13.mp4/segments/000000008.ts",
                                "#EXT-X-ENDLIST",
                                "",
                            ],
                            "width": 960,
                        },
                        "file_name": "hang_-_30902 (540p).mp4",
                        "fps": 1,
                        "slot_name": "0",
                        "total_sections": 25,
                        "sectionless": True,
                        "upload_id": "fc994bd0-61a7-4c1f-b9d2-0715b3c51e13",
                        "size_bytes": 5754208,
                        "is_external": False,
                        "streamable": True,
                    }
                ],
                "inserted_at": "2024-01-11T09:39:00Z",
                "updated_at": "2024-01-25T23:05:35.454727Z",
                "dataset_id": 611387,
                "archived": False,
                "processing_status": "complete",
                "workflow_status": "new",
                "slot_types": ["video"],
            },
        ],
        "page": {
            "count": 2,
            "next": None,
            "previous": "018c6826-766c-d596-44b3-46159c7c23bc",
        },
    }


@pytest.fixture()
def unprocessed_file_content() -> Dict[str, Any]:
    return {
        "items": [
            {
                "id": "018c6826-766c-d596-44b3-46159c7c23bc",
                "name": "segment_1.mp4",
                "priority": 0,
                "status": "processing",
                "path": "/",
                "tags": [],
                "cursor": "018c6826-766c-d596-44b3-46159c7c23bc",
                "uploads": [
                    {
                        "type": "video",
                        "file_name": "segment_1.mp4",
                        "processing_status": "processing",
                        "slot_name": "0",
                        "fps": 25,
                        "upload_id": "5404aafe-6434-44cb-8bc2-4b3758466bbf",
                        "as_frames": False,
                    }
                ],
                "slots": [],
                "inserted_at": "2023-12-14T11:46:40Z",
                "updated_at": "2023-12-14T11:46:40Z",
                "dataset_id": 611387,
                "archived": False,
                "processing_status": "processing",
                "workflow_status": "new",
                "slot_types": ["video"],
            }
        ],
        "page": {
            "count": 2,
            "next": None,
            "previous": "018c6826-766c-d596-44b3-46159c7c23bc",
        },
    }


# This test was never actually running
# TODO: Fix this test
# class TestDatasetCreation:
#     def test_should_set_id_correctly_from_id(self, darwin_client: Client):
#         dataset_id = "team_slug/dataset_name:test_release"
#         dataset = darwin_client.get_remote_dataset(dataset_id)

#         assert dataset.slug == "team_slug"
#         assert dataset.name == "dataset_name"
#         assert dataset.release == "test_release"

#     def test_should_work_without_a_release(self, darwin_client: Client):
#         dataset_id = "team_slug/dataset_name"
#         dataset = darwin_client.get_remote_dataset(dataset_id)

#         assert dataset.slug == "team_slug"
#         assert dataset.name == "dataset_name"
#         assert dataset.release == None


@pytest.fixture()
def setup_zip():
    zip_path = Path("tests/darwin/data/push_test_dir.zip")
    with tempfile.TemporaryDirectory() as tmpdir:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(tmpdir)
        yield Path(tmpdir)


@pytest.mark.usefixtures("file_read_write_test", "create_annotation_file")
class TestSplitVideoAnnotations:
    def test_works_on_videos(
        self,
        darwin_client: Client,
        darwin_datasets_path: Path,
        dataset_name: str,
        dataset_slug: str,
        release_name: str,
        team_slug_darwin_json_v2: str,
    ):
        remote_dataset = RemoteDatasetV2(
            client=darwin_client,
            team=team_slug_darwin_json_v2,
            name=dataset_name,
            slug=dataset_slug,
            dataset_id=1,
        )

        remote_dataset.split_video_annotations()

        video_path = (
            darwin_datasets_path
            / team_slug_darwin_json_v2
            / dataset_slug
            / "releases"
            / release_name
            / "annotations"
            / "test_video"
        )
        assert video_path.exists()
        assert (video_path / "0000000.json").exists()
        assert (video_path / "0000001.json").exists()
        assert (video_path / "0000002.json").exists()
        assert not (video_path / "0000003.json").exists()

        with (video_path / "0000000.json").open() as f:
            assert json.loads(f.read()) == {
                "version": "2.0",
                "schema_ref": "https://darwin-public.s3.eu-west-1.amazonaws.com/darwin_json/2.0/schema.json",
                "item": {
                    "name": "test_video/0000000.png",
                    "path": "/test_video",
                    "source_info": {
                        "dataset": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "item_id": "test_item_id",
                        "team": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "workview_url": "test_url",
                    },
                    "slots": [
                        {
                            "type": "video",
                            "slot_name": "0",
                            "width": 1920,
                            "height": 1080,
                            "thumbnail_url": "",
                            "source_files": [
                                {"file_name": "test_video.png", "url": ""}
                            ],
                        }
                    ],
                },
                "annotations": [
                    {
                        "id": "test_id",
                        "name": "test_class",
                        "polygon": {
                            "paths": [
                                [{"x": 0, "y": 0}, {"x": 1, "y": 1}, {"x": 1, "y": 0}]
                            ]
                        },
                        "bounding_box": {"h": 1, "w": 1, "x": 0, "y": 0},
                    }
                ],
            }

        with (video_path / "0000001.json").open() as f:
            assert json.loads(f.read()) == {
                "version": "2.0",
                "schema_ref": "https://darwin-public.s3.eu-west-1.amazonaws.com/darwin_json/2.0/schema.json",
                "item": {
                    "name": "test_video/0000001.png",
                    "path": "/test_video",
                    "source_info": {
                        "dataset": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "item_id": "test_item_id",
                        "team": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "workview_url": "test_url",
                    },
                    "slots": [
                        {
                            "type": "video",
                            "slot_name": "0",
                            "width": 1920,
                            "height": 1080,
                            "thumbnail_url": "",
                            "source_files": [
                                {"file_name": "test_video.png", "url": ""}
                            ],
                        }
                    ],
                },
                "annotations": [],
            }

        with (video_path / "0000002.json").open() as f:
            assert json.loads(f.read()) == {
                "version": "2.0",
                "schema_ref": "https://darwin-public.s3.eu-west-1.amazonaws.com/darwin_json/2.0/schema.json",
                "item": {
                    "name": "test_video/0000002.png",
                    "path": "/test_video",
                    "source_info": {
                        "dataset": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "item_id": "test_item_id",
                        "team": {
                            "name": "v7-darwin-json-v2",
                            "slug": "v7-darwin-json-v2",
                        },
                        "workview_url": "test_url",
                    },
                    "slots": [
                        {
                            "type": "video",
                            "slot_name": "0",
                            "width": 1920,
                            "height": 1080,
                            "thumbnail_url": "",
                            "source_files": [
                                {"file_name": "test_video.png", "url": ""}
                            ],
                        }
                    ],
                },
                "annotations": [
                    {
                        "id": "test_id",
                        "name": "test_class",
                        "polygon": {
                            "paths": [
                                [{"x": 5, "y": 5}, {"x": 6, "y": 6}, {"x": 6, "y": 5}]
                            ]
                        },
                        "bounding_box": {"h": 1, "w": 1, "x": 5, "y": 5},
                    }
                ],
            }


@pytest.mark.usefixtures("files_content", "file_read_write_test")
class TestFetchRemoteFiles:
    @responses.activate
    def test_works(
        self,
        darwin_client: Client,
        dataset_name: str,
        dataset_slug: str,
        team_slug_darwin_json_v2: str,
        files_content: dict,
    ):
        remote_dataset = RemoteDatasetV2(
            client=darwin_client,
            team=team_slug_darwin_json_v2,
            name=dataset_name,
            slug=dataset_slug,
            dataset_id=1,
        )
        url = "http://localhost/api/v2/teams/v7-darwin-json-v2/items?page%5Bsize%5D=500&include_workflow_data=true&dataset_ids%5B%5D=1"
        responses.add(
            responses.GET,
            url,
            json=files_content,
            status=200,
        )

        actual = remote_dataset.fetch_remote_files()

        assert isinstance(actual, types.GeneratorType)

        item_1, item_2 = list(actual)

        assert responses.assert_call_count(url, 1) is True

        assert item_1.id == "018c6826-766c-d596-44b3-46159c7c23bc"
        assert item_2.id == "018cf7e3-a43d-8d2b-cc04-375004360f51"

    @responses.activate
    def test_fetches_files_with_commas(
        self,
        darwin_client: Client,
        dataset_name: str,
        dataset_slug: str,
        team_slug_darwin_json_v2: str,
        files_content: dict,
    ):
        remote_dataset = RemoteDatasetV2(
            client=darwin_client,
            team=team_slug_darwin_json_v2,
            name=dataset_name,
            slug=dataset_slug,
            dataset_id=1,
        )
        url = "http://localhost/api/v2/teams/v7-darwin-json-v2/items?item_names%5B%5D=example%2Cwith%2C+comma.mp4&page%5Bsize%5D=500&include_workflow_data=true&dataset_ids%5B%5D=1"
        responses.add(
            responses.GET,
            url,
            json=files_content,
            status=200,
        )

        filters = {"item_names": ["example,with, comma.mp4"]}

        list(remote_dataset.fetch_remote_files(filters))

        assert (
            responses.calls[0].request.params["item_names[]"]
            == "example,with, comma.mp4"
        )

    @responses.activate
    def test_returns_unprocessed_files(
        self,
        darwin_client: Client,
        dataset_name: str,
        dataset_slug: str,
        team_slug_darwin_json_v2: str,
        unprocessed_file_content: dict,
    ):
        remote_dataset = RemoteDatasetV2(
            client=darwin_client,
            team=team_slug_darwin_json_v2,
            name=dataset_name,
            slug=dataset_slug,
            dataset_id=1,
        )
        url = "http://localhost/api/v2/teams/v7-darwin-json-v2/items?item_names%5B%5D=example%2Cwith%2C+comma.mp4&page%5Bsize%5D=500&include_workflow_data=true&dataset_ids%5B%5D=1"
        responses.add(
            responses.GET,
            url,
            json=unprocessed_file_content,
            status=200,
        )
        filters = {"item_names": ["example,with, comma.mp4"]}

        list(remote_dataset.fetch_remote_files(filters))

        assert (
            responses.calls[0].request.params["item_names[]"]
            == "example,with, comma.mp4"
        )


@pytest.mark.usefixtures("file_read_write_test")
class TestFetchRemoteClasses:
    def setup_method(self):
        self.mock_classes = [
            {
                "name": "class1",
                "datasets": [{"id": 1}],
                "annotation_types": ["type1"],
            },
            {
                "name": "class2",
                "datasets": [{"id": 2}],
                "annotation_types": ["type2"],
            },
            {
                "name": "raster_class",
                "datasets": [],
                "annotation_types": ["raster_layer"],
            },
        ]

    def create_remote_dataset(
        self, darwin_client, dataset_name, dataset_slug, team_slug_darwin_json_v2
    ):
        return RemoteDatasetV2(
            client=darwin_client,
            team=team_slug_darwin_json_v2,
            name=dataset_name,
            slug=dataset_slug,
            dataset_id=1,
        )

    @responses.activate
    def test_fetch_remote_classes_team_wide(
        self,
        darwin_client: Client,
        dataset_name: str,
        dataset_slug: str,
        team_slug_darwin_json_v2: str,
    ):
        remote_dataset = self.create_remote_dataset(
            darwin_client, dataset_name, dataset_slug, team_slug_darwin_json_v2
        )
        with patch.object(
            remote_dataset.client,
            "fetch_remote_classes",
            return_value=self.mock_classes,
        ):
            result = remote_dataset.fetch_remote_classes(team_wide=True)
            assert len(result) == 3
            assert any(cls["name"] == "raster_class" for cls in result)

    @responses.activate
    def test_fetch_remote_classes_local_to_dataset(
        self,
        darwin_client: Client,
        dataset_name: str,
        dataset_slug: str,
        team_slug_darwin_json_v2: str,
    ):
        remote_dataset = self.create_remote_dataset(
            darwin_client, dataset_name, dataset_slug, team_slug_darwin_json_v2
        )
        with patch.object(
            remote_dataset.client,
            "fetch_remote_classes",
            return_value=self.mock_classes,
        ):
            result = remote_dataset.fetch_remote_classes(team_wide=False)
            assert len(result) == 2
            assert any(cls["name"] == "raster_class" for cls in result)


@pytest.fixture
def remote_dataset(
    darwin_client: Client,
    dataset_name: str,
    dataset_slug: str,
    team_slug_darwin_json_v2: str,
):
    return RemoteDatasetV2(
        client=darwin_client,
        team=team_slug_darwin_json_v2,
        name=dataset_name,
        slug=dataset_slug,
        dataset_id=1,
    )


@pytest.mark.usefixtures("file_read_write_test")
class TestPush:
    def test_raises_if_files_are_not_provided(self, remote_dataset: RemoteDataset):
        with pytest.raises(ValueError):
            remote_dataset.push(None)

    def test_raises_if_both_path_and_local_files_are_given(
        self, remote_dataset: RemoteDataset
    ):
        with pytest.raises(ValueError):
            remote_dataset.push([LocalFile("test.jpg")], path="test")

    def test_raises_if_both_fps_and_local_files_are_given(
        self, remote_dataset: RemoteDataset
    ):
        with pytest.raises(ValueError):
            remote_dataset.push([LocalFile("test.jpg")], fps=2)

    def test_raises_if_both_as_frames_and_local_files_are_given(
        self, remote_dataset: RemoteDataset
    ):
        with pytest.raises(ValueError):
            remote_dataset.push([LocalFile("test.jpg")], as_frames=True)

    def test_works_with_local_files_list(self, remote_dataset: RemoteDataset):
        with patch.object(remote_dataset, "fetch_remote_files", return_value=[]):
            assert_upload_mocks_are_correctly_called(
                remote_dataset, [LocalFile("test.jpg")]
            )

    def test_works_with_path_list(self, remote_dataset: RemoteDataset):
        with patch.object(remote_dataset, "fetch_remote_files", return_value=[]):
            assert_upload_mocks_are_correctly_called(remote_dataset, [Path("test.jpg")])

    def test_works_with_str_list(self, remote_dataset: RemoteDataset):
        with patch.object(remote_dataset, "fetch_remote_files", return_value=[]):
            assert_upload_mocks_are_correctly_called(remote_dataset, ["test.jpg"])

    def test_works_with_supported_files(self, remote_dataset: RemoteDataset):
        supported_extensions = [
            ".png",
            ".jpeg",
            ".jpg",
            ".jfif",
            ".tif",
            ".tiff",
            ".bmp",
            ".svs",
            ".avi",
            ".bpm",
            ".dcm",
            ".mov",
            ".mp4",
            ".pdf",
            ".ndpi",
            ".BMP",
        ]
        filenames = [f"test{extension}" for extension in supported_extensions]
        with patch.object(remote_dataset, "fetch_remote_files", return_value=[]):
            assert_upload_mocks_are_correctly_called(remote_dataset, filenames)

    def test_raises_with_unsupported_files(self, remote_dataset: RemoteDataset):
        with pytest.raises(UnsupportedFileType):
            remote_dataset.push(["test.txt"])

    def test_raises_if_invalid_item_merge_mode(self, remote_dataset: RemoteDataset):
        with pytest.raises(ValueError):
            remote_dataset.push(["path/to/dir"], item_merge_mode="invalid")

    def test_raises_if_incompatible_args_with_item_merge_mode(
        self, remote_dataset: RemoteDataset
    ):
        incompatible_args = [
            {"preserve_folders": True},
            {"as_frames": True},
            {"extract_views": True},
        ]
        for args in incompatible_args:
            with pytest.raises(TypeError):
                remote_dataset.push(
                    ["path/to/dir"],
                    item_merge_mode="slots",
                    **args,  # type: ignore
                )

    @pytest.mark.usefixtures("setup_zip")
    def test_files_in_root_push_directoies_are_given_correct_remote_path(
        self, setup_zip
    ):
        directory = setup_zip / "push_test_dir" / "topdir" / "subdir_1"
        local_files = _find_files_to_upload_as_single_file_items(
            [directory],
            [],
            [],
            path="",
            fps=1,
            as_frames=False,
            extract_views=False,
            preserve_folders=True,
        )
        assert local_files[0].data["path"] == "/"
        assert local_files[1].data["path"] == "/"


@pytest.mark.usefixtures("setup_zip")
class TestPushMultiSlotItem:
    def test_different_numbers_of_input_files(self, setup_zip):
        base_path = setup_zip / "push_test_dir" / "num_files_tests"
        directories = [d for d in base_path.iterdir() if d.is_dir()]
        for directory in directories:
            if directory.name == "0":
                with pytest.raises(
                    ValueError,
                    match="No valid folders to upload after searching the passed directories for files",
                ):
                    _find_files_to_upload_as_multi_file_items(
                        [directory], [], 0, item_merge_mode="slots"
                    )
                continue

            local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
                [directory], [], 0, item_merge_mode="slots"
            )
            num_local_files = len(local_files)
            expected_num_files = int(directory.name)
            num_viewports = min(num_local_files, 16)
            assert len(multi_file_items) == 1
            assert num_local_files == expected_num_files
            assert multi_file_items[0].merge_mode == ItemMergeMode.SLOTS
            assert multi_file_items[0].files == local_files
            assert multi_file_items[0].directory == directory
            assert multi_file_items[0].name == directory.name
            assert multi_file_items[0].slot_names == [
                str(i) for i in range(num_local_files)
            ]
            assert multi_file_items[0].layout == {
                "version": 3,
                "slots_grid": SLOTS_GRID_MAP.get(num_viewports),
            }

    def test_does_not_recursively_search(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "topdir"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="slots"
        )
        num_local_files = len(local_files)
        num_viewports = min(num_local_files, 16)
        assert len(multi_file_items) == 1
        assert len(local_files) == 2
        assert multi_file_items[0].merge_mode == ItemMergeMode.SLOTS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": SLOTS_GRID_MAP.get(num_viewports),
        }

    def test_dicoms(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "dicom_tests" / "dicoms"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="slots"
        )
        num_local_files = len(local_files)
        num_viewports = min(num_local_files, 16)
        assert len(multi_file_items) == 1
        assert len(local_files) == 5
        assert multi_file_items[0].merge_mode == ItemMergeMode.SLOTS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": SLOTS_GRID_MAP.get(num_viewports),
        }

    def test_dicoms_and_other_files(self, setup_zip):
        directory = (
            setup_zip / "push_test_dir" / "dicom_tests" / "dicoms_and_other_files"
        )
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="slots"
        )
        num_local_files = len(local_files)
        num_viewports = min(num_local_files, 16)
        assert len(multi_file_items) == 1
        assert len(local_files) == 10
        assert multi_file_items[0].merge_mode == ItemMergeMode.SLOTS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": SLOTS_GRID_MAP.get(num_viewports),
        }

    def test_multiple_file_types(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "multiple_file_types"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="slots"
        )
        num_local_files = len(local_files)
        num_viewports = min(num_local_files, 16)
        assert len(multi_file_items) == 1
        assert len(local_files) == 12
        assert multi_file_items[0].merge_mode == ItemMergeMode.SLOTS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": SLOTS_GRID_MAP.get(num_viewports),
        }


@pytest.mark.usefixtures("setup_zip")
class TestPushDICOMSeries:
    def test_dicoms(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "dicom_tests" / "dicoms"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="series"
        )
        assert len(multi_file_items) == 1
        assert len(local_files) == 1
        assert multi_file_items[0].merge_mode == ItemMergeMode.SERIES
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].slot_names == ["0"]
        assert multi_file_items[0].layout is None

    def test_dicoms_and_other_files(self, setup_zip):
        directory = (
            setup_zip / "push_test_dir" / "dicom_tests" / "dicoms_and_other_files"
        )
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="series"
        )
        assert len(multi_file_items) == 1
        assert len(local_files) == 1
        assert multi_file_items[0].merge_mode == ItemMergeMode.SERIES
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout is None
        assert multi_file_items[0].slot_names == ["0"]

    def test_multiple_file_types(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "multiple_file_types"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="series"
        )
        assert len(multi_file_items) == 1
        assert len(local_files) == 1
        assert multi_file_items[0].merge_mode == ItemMergeMode.SERIES
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout is None
        assert multi_file_items[0].slot_names == ["0"]


@pytest.mark.usefixtures("setup_zip")
class TestPushMultiChannelItem:
    def test_different_numbers_of_input_files(self, setup_zip):
        base_path = setup_zip / "push_test_dir" / "num_files_tests"
        directories = [d for d in base_path.iterdir() if d.is_dir()]
        for directory in directories:
            if directory.name == "0":
                with pytest.raises(
                    ValueError,
                    match="No valid folders to upload after searching the passed directories for files",
                ):
                    _find_files_to_upload_as_multi_file_items(
                        [directory], [], 0, item_merge_mode="channels"
                    )
                continue

            if directory.name == "17":
                with pytest.raises(
                    ValueError,
                    match="No multi-channel item can have more than 16 files. The following directory has 17 files: ",
                ):
                    _find_files_to_upload_as_multi_file_items(
                        [directory], [], 0, item_merge_mode="channels"
                    )
                continue

            local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
                [directory], [], 0, item_merge_mode="channels"
            )
            num_local_files = len(local_files)
            expected_num_files = int(directory.name)
            assert len(multi_file_items) == 1
            assert num_local_files == expected_num_files
            assert multi_file_items[0].merge_mode == ItemMergeMode.CHANNELS
            assert multi_file_items[0].files == local_files
            assert multi_file_items[0].directory == directory
            assert multi_file_items[0].name == directory.name
            assert multi_file_items[0].layout == {
                "version": 3,
                "slots_grid": [[[file.local_path.name for file in local_files]]],
            }

    def test_does_not_recursively_search(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "topdir"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="channels"
        )
        assert len(multi_file_items) == 1
        assert len(local_files) == 2
        assert multi_file_items[0].merge_mode == ItemMergeMode.CHANNELS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": [[[file.local_path.name for file in local_files]]],
        }

    def test_multiple_file_types(self, setup_zip):
        directory = setup_zip / "push_test_dir" / "multiple_file_types"
        local_files, multi_file_items = _find_files_to_upload_as_multi_file_items(
            [directory], [], 0, item_merge_mode="channels"
        )
        assert len(multi_file_items) == 1
        assert len(local_files) == 5
        assert multi_file_items[0].merge_mode == ItemMergeMode.CHANNELS
        assert multi_file_items[0].files == local_files
        assert multi_file_items[0].directory == directory
        assert multi_file_items[0].name == directory.name
        assert multi_file_items[0].layout == {
            "version": 3,
            "slots_grid": [[[file.local_path.name for file in local_files]]],
        }


@pytest.mark.usefixtures("file_read_write_test")
class TestPull:
    @patch("platform.system", return_value="Linux")
    def test_gets_latest_release_when_not_given_one(
        self, system_mock: MagicMock, remote_dataset: RemoteDataset
    ):
        stub_release_response = Release(
            "dataset-slug",
            "team-slug",
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "json",
        )

        def fake_download_zip(self, path):
            zip: Path = Path("tests/dataset.zip")
            shutil.copy(zip, path)
            return path

        with patch.object(
            RemoteDataset, "get_release", return_value=stub_release_response
        ) as get_release_stub:
            with patch.object(Release, "download_zip", new=fake_download_zip):
                remote_dataset.pull(only_annotations=True)
                get_release_stub.assert_called_once()

    @patch("platform.system", return_value="Windows")
    def test_does_not_create_symlink_on_windows(
        self, mocker: MagicMock, remote_dataset: RemoteDataset
    ):
        stub_release_response = Release(
            "dataset-slug",
            "team-slug",
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "json",
        )

        def fake_download_zip(self, path):
            zip: Path = Path("tests/dataset.zip")
            shutil.copy(zip, path)
            return path

        latest: Path = remote_dataset.local_releases_path / "latest"

        with patch.object(
            RemoteDataset, "get_release", return_value=stub_release_response
        ):
            with patch.object(Release, "download_zip", new=fake_download_zip):
                remote_dataset.pull(only_annotations=True)
                assert not latest.is_symlink()

    @patch("platform.system", return_value="Linux")
    def test_continues_if_symlink_creation_fails(
        self, system_mock: MagicMock, remote_dataset: RemoteDataset
    ):
        stub_release_response = Release(
            "dataset-slug",
            "team-slug",
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "json",
        )

        def fake_download_zip(self, path):
            zip: Path = Path("tests/dataset.zip")
            shutil.copy(zip, path)
            return path

        latest: Path = remote_dataset.local_releases_path / "latest"

        with patch.object(Path, "symlink_to") as mock_symlink_to:
            with patch.object(
                RemoteDataset, "get_release", return_value=stub_release_response
            ):
                with patch.object(Release, "download_zip", new=fake_download_zip):
                    mock_symlink_to.side_effect = OSError()
                    remote_dataset.pull(only_annotations=True)
                    assert not latest.is_symlink()

    @patch("platform.system", return_value="Linux")
    def test_raises_if_release_format_is_not_json(
        self, system_mock: MagicMock, remote_dataset: RemoteDataset
    ):
        a_release = Release(
            remote_dataset.slug,
            remote_dataset.team,
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "xml",
        )

        with pytest.raises(UnsupportedExportFormat):
            remote_dataset.pull(release=a_release)

    @patch("platform.system", return_value="Linux")
    def test_moves_properties_metadata_file(
        self, system_mock: MagicMock, remote_dataset: RemoteDataset
    ):
        stub_release_response = Release(
            "dataset-slug",
            "team-slug",
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "json",
        )

        def fake_download_zip(self, path):
            zip: Path = Path("tests/dataset_with_properties.zip")
            shutil.copy(zip, path)
            return path

        with patch.object(
            RemoteDataset, "get_release", return_value=stub_release_response
        ):
            with patch.object(Release, "download_zip", new=fake_download_zip):
                remote_dataset.pull(only_annotations=True)
                metadata_path = (
                    remote_dataset.local_path
                    / "releases"
                    / "latest"
                    / "annotations"
                    / ".v7"
                    / "metadata.json"
                )
                assert metadata_path.exists()

    @patch("platform.system", return_value="Linux")
    def test_writes_class_lists_under_subset_folder(
        self, system_mock: MagicMock, remote_dataset: RemoteDataset
    ):
        """Regression test: pulling with ``subset_folder_name`` used to raise
        ``AssertionError`` from ``make_class_lists`` because the class-list
        helper was given the release root rather than the subset-aware path.
        The pull should now succeed and write ``classes_*.txt`` next to the
        subset's ``annotations/`` directory."""
        stub_release_response = Release(
            "dataset-slug",
            "team-slug",
            "0.1.0",
            "release-name",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            True,
            True,
            "json",
        )

        def fake_download_zip(self, path):
            zip: Path = Path("tests/dataset.zip")
            shutil.copy(zip, path)
            return path

        subset_dir: Path = (
            remote_dataset.local_path / "releases" / "release-name" / "my_subset"
        )
        lists_dir = subset_dir / "lists"
        lists_dir.mkdir(parents=True)
        stale_tag_list = lists_dir / "classes_tag.txt"
        stale_tag_list.write_text("stale-class")

        with patch.object(
            RemoteDataset, "get_release", return_value=stub_release_response
        ):
            with patch.object(Release, "download_zip", new=fake_download_zip):
                remote_dataset.pull(
                    only_annotations=True,
                    subset_folder_name="my_subset",
                )

        assert (subset_dir / "annotations").is_dir()
        assert lists_dir.is_dir()
        assert not stale_tag_list.exists()
        # The test fixture contains a single annotation with a "car" class
        # tagged as both polygon and bounding_box, so at least one
        # ``classes_*.txt`` file must have been written.
        class_files = list((subset_dir / "lists").glob("classes_*.txt"))
        assert class_files, "expected class list files under the subset folder"
        for class_file in class_files:
            assert "car" in class_file.read_text().splitlines()

    @patch("time.sleep", return_value=None)
    def test_num_retries(self, mock_sleep, remote_dataset, pending_release):
        with patch.object(remote_dataset, "get_release", return_value=pending_release):
            with pytest.raises(ValueError):
                remote_dataset.pull(release=pending_release, retry=True)
            assert (
                mock_sleep.call_count == 60
            )  # Default values of 600 seconds / 10 seconds interval

    @patch("time.sleep", return_value=None)
    def test_raises_after_max_retry_duration(
        self, mock_sleep, remote_dataset, pending_release
    ):
        with patch.object(remote_dataset, "get_release", return_value=pending_release):
            with pytest.raises(ValueError, match="is still processing"):
                remote_dataset.pull(release=pending_release, retry=True)

    def test_raises_error_if_timeout_less_than_interval(self, remote_dataset):
        with pytest.raises(ValueError):
            remote_dataset.pull(retry=True, retry_timeout=5, retry_interval=10)


class TestPullNamingConvention:
    @pytest.mark.usefixtures("file_read_write_test")
    def _test_pull_naming_convention(
        self,
        file_name,
        use_folders,
        video_frames,
        force_slots,
    ):
        with tempfile.TemporaryDirectory() as temp_dir:
            with zipfile.ZipFile("tests/data.zip") as zfile:
                zfile.extractall(temp_dir)
                file_path = (
                    Path(temp_dir) / "v7-darwin-json-v2/pull_naming_tests" / file_name
                )
                download_func = _download_image_from_json_annotation(
                    client=darwin_client,
                    annotation_path=file_path,
                    image_path=Path("dataset_dir_path"),
                    use_folders=use_folders,
                    video_frames=video_frames,
                    force_slots=force_slots,
                    ignore_slots=False,
                )
                return download_func

    def test_single_slotted_image_flat_structure(self):
        file_name = "single_slotted_image_flat.json"
        expected_paths = [Path("dataset_dir_path/single_slotted_image_flat.png")]
        download_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=False,
            video_frames=False,
            force_slots=False,
        )
        assert download_funcs[0].args[2] == expected_paths[0]

    def test_single_slotted_video_flat_structure(self):
        file_name = "single_slotted_video_flat.json"
        expected_paths = [Path("dataset_dir_path/single_slotted_video_flat.mp4")]
        download_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=False,
            video_frames=False,
            force_slots=False,
        )
        assert download_funcs[0].args[2] == expected_paths[0]

    def test_single_slotted_image_folder_structure(self):
        file_name = "single_slotted_image_folder.json"
        expected_paths = [Path("dataset_dir_path/dir1/single_slotted_image_folder.png")]
        download_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=True,
            video_frames=False,
            force_slots=False,
        )
        assert download_funcs[0].args[2] == expected_paths[0]

    def test_single_slotted_video_folder_structure(self):
        file_name = "single_slotted_video_folder.json"
        expected_paths = [Path("dataset_dir_path/dir1/single_slotted_video_folder.mp4")]
        download_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=True,
            video_frames=False,
            force_slots=False,
        )
        assert download_funcs[0].args[2] == expected_paths[0]

    def test_multi_slotted_item_flat_structure(self):
        file_name = "multi_slotted_item_flat.json"
        expected_paths = [
            Path("dataset_dir_path/multi_slotted_item_flat/0/000000580654.jpg"),
            Path("dataset_dir_path/multi_slotted_item_flat/1/000000580676.jpg"),
            Path("dataset_dir_path/multi_slotted_item_flat/2/000000580703.jpg"),
        ]
        download_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=False,
            video_frames=False,
            force_slots=True,
        )
        assert download_funcs[0].args[2] == expected_paths[0]
        assert download_funcs[1].args[2] == expected_paths[1]
        assert download_funcs[2].args[2] == expected_paths[2]

    def test_multi_slotted_item_folder_structure(self):
        file_name = "multi_slotted_item_folder.json"
        expected_paths = [
            Path("dataset_dir_path/dir1/multi_slotted_item_folder/0/000000580654.jpg"),
            Path("dataset_dir_path/dir1/multi_slotted_item_folder/1/000000580676.jpg"),
            Path("dataset_dir_path/dir1/multi_slotted_item_folder/2/000000580703.jpg"),
        ]
        downloads_funcs = self._test_pull_naming_convention(
            file_name,
            use_folders=True,
            video_frames=False,
            force_slots=True,
        )
        assert downloads_funcs[0].args[2] == expected_paths[0]
        assert downloads_funcs[1].args[2] == expected_paths[1]
        assert downloads_funcs[2].args[2] == expected_paths[2]

    def test_single_slotted_video_item_with_frames(self):
        file_name = "single_slotted_video_frames.json"
        base_path = "dataset_dir_path/single_slotted_video_frames/"
        expected_paths = [Path(base_path + f"{i:07d}.png") for i in range(8)]
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=True, force_slots=False
        )
        for i, func in enumerate(download_funcs):
            assert func.args[1] == expected_paths[i]

    def test_multi_slotted_video_item_with_frames(self):
        file_name = "multi_slotted_video_frames.json"
        base_path = "dataset_dir_path/multi_slotted_video_frames/"
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=True, force_slots=True
        )

        for i in range(30):
            slot_name = i // 10
            frame_index = i % 10
            expected_path = Path(f"{base_path}{slot_name}/{frame_index:07d}.png")
            assert download_funcs[i].args[1] == expected_path

    def test_single_slotted_item_multiple_source_files(self):
        file_name = "single_slot_multiple_source_files.json"
        expected_paths = [
            Path("dataset_dir_path/single_slot_multiple_source_files/0/slice_1.dcm"),
            Path("dataset_dir_path/single_slot_multiple_source_files/0/slice_2.dcm"),
        ]
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=False, force_slots=True
        )
        assert download_funcs[0].args[2] == expected_paths[0]
        assert download_funcs[1].args[2] == expected_paths[1]

    def test_single_slotted_long_video(self):
        file_name = "single_slotted_long_video.json"
        expected_paths = [Path("dataset_dir_path/single_slotted_long_video.mp4")]
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=False, force_slots=False
        )
        assert download_funcs[0].args[2] == expected_paths[0]

    def test_single_slotted_long_video_with_frames(self):
        file_name = "single_slotted_long_video_frames.json"
        expected_paths = [
            Path("dataset_dir_path/single_slotted_long_video_frames/.0000000.ts")
        ]

        with patch(
            "darwin.dataset.download_manager.get_segment_manifests"
        ) as mock_get_segment_manifests:
            mock_get_segment_manifests.return_value = [
                SegmentManifest(
                    slot="0",
                    segment=0,
                    total_frames=5,
                    items=[
                        ManifestItem(
                            frame=0,
                            absolute_frame=0,
                            segment=0,
                            visibility=True,
                            timestamp=0,
                            visible_frame=0,
                        ),
                        ManifestItem(
                            frame=1,
                            absolute_frame=1,
                            segment=0,
                            visibility=True,
                            timestamp=0.04,
                            visible_frame=1,
                        ),
                        ManifestItem(
                            frame=2,
                            absolute_frame=2,
                            segment=0,
                            visibility=True,
                            timestamp=0.08,
                            visible_frame=2,
                        ),
                        ManifestItem(
                            frame=3,
                            absolute_frame=3,
                            segment=0,
                            visibility=True,
                            timestamp=0.12,
                            visible_frame=3,
                        ),
                        ManifestItem(
                            frame=4,
                            absolute_frame=4,
                            segment=0,
                            visibility=True,
                            timestamp=0.16,
                            visible_frame=4,
                        ),
                    ],
                )
            ]

            download_funcs = self._test_pull_naming_convention(
                file_name, use_folders=False, video_frames=True, force_slots=False
            )
            assert download_funcs[0].args[2] == expected_paths[0]

    def test_multi_slotted_item_multiple_source_files(self):
        file_name = "multiple_slots_multiple_source_files.json"
        expected_paths = [
            Path(
                "dataset_dir_path/multiple_slots_multiple_source_files/0.1/slice_1.dcm"
            ),
            Path(
                "dataset_dir_path/multiple_slots_multiple_source_files/0.1/slice_2.dcm"
            ),
            Path(
                "dataset_dir_path/multiple_slots_multiple_source_files/1.1/slice_3.dcm"
            ),
            Path(
                "dataset_dir_path/multiple_slots_multiple_source_files/1.1/slice_1.dcm"
            ),
            Path(
                "dataset_dir_path/multiple_slots_multiple_source_files/1.1/slice_2.dcm"
            ),
        ]
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=False, force_slots=True
        )
        assert download_funcs[0].args[2] == expected_paths[0]
        assert download_funcs[1].args[2] == expected_paths[1]
        assert download_funcs[2].args[2] == expected_paths[2]
        assert download_funcs[3].args[2] == expected_paths[3]
        assert download_funcs[4].args[2] == expected_paths[4]

    def test_single_slotted_nifti(self):
        file_name = "single_slotted_nifti.json"
        expected_paths = [Path("dataset_dir_path/single_slotted_nifti.nii.gz")]
        download_funcs = self._test_pull_naming_convention(
            file_name, use_folders=False, video_frames=False, force_slots=False
        )
        assert download_funcs[0].args[2] == expected_paths[0]


@pytest.fixture
def dataset_item(dataset_slug: str) -> DatasetItem:
    return DatasetItem(
        id=1,
        filename="test.jpg",
        status="new",
        archived=False,
        filesize=1,
        dataset_id=1,
        dataset_slug=dataset_slug,
        seq=1,
        current_workflow_id=None,
        current_workflow=None,
        path="/",
        slots=[],
        layout={"type": "grid", "version": 3, "slots": ["0", "1"]},
    )


@pytest.mark.usefixtures("file_read_write_test")
class TestArchive:
    def test_calls_put(
        self,
        remote_dataset: RemoteDatasetV2,
        dataset_item: DatasetItem,
        team_slug_darwin_json_v2: str,
        dataset_slug: str,
    ):
        with patch.object(RemoteDatasetV2, "archive", return_value={}) as stub:
            remote_dataset.archive([dataset_item])
            stub.assert_called_once_with([dataset_item])


@pytest.mark.usefixtures("file_read_write_test")
class TestMoveToNew:
    def test_calls_put(
        self,
        remote_dataset: RemoteDatasetV2,
        dataset_item: DatasetItem,
        team_slug_darwin_json_v2: str,
        dataset_slug: str,
    ):
        with patch.object(RemoteDatasetV2, "move_to_new", return_value={}) as stub:
            remote_dataset.move_to_new([dataset_item])
            stub.assert_called_once_with([dataset_item])


@pytest.mark.usefixtures("file_read_write_test")
class TestRestoreArchived:
    def test_calls_put(
        self,
        remote_dataset: RemoteDatasetV2,
        dataset_item: DatasetItem,
        team_slug_darwin_json_v2: str,
        dataset_slug: str,
    ):
        with patch.object(RemoteDatasetV2, "restore_archived", return_value={}) as stub:
            remote_dataset.restore_archived([dataset_item])
            stub.assert_called_once_with([dataset_item])


@pytest.mark.usefixtures("file_read_write_test")
class TestDeleteItems:
    def test_calls_delete(
        self,
        remote_dataset: RemoteDatasetV2,
        dataset_item: DatasetItem,
        team_slug_darwin_json_v2: str,
        dataset_slug: str,
    ):
        with patch.object(RemoteDatasetV2, "delete_items", return_value={}) as stub:
            remote_dataset.delete_items([dataset_item])
            stub.assert_called_once_with([dataset_item])


def assert_upload_mocks_are_correctly_called(remote_dataset: RemoteDataset, *args):
    with patch.object(
        UploadHandlerV2, "_request_upload", return_value=([], [])
    ) as request_upload_mock:
        with patch.object(UploadHandlerV2, "upload") as upload_mock:
            remote_dataset.push(*args)

            request_upload_mock.assert_called_once()
            upload_mock.assert_called_once_with(
                multi_threaded=True,
                progress_callback=None,
                file_upload_callback=None,
                max_workers=None,
            )


@pytest.mark.usefixtures("file_read_write_test")
class TestExportDataset:
    def test_honours_include_authorship(self, remote_dataset: RemoteDatasetV2):
        with patch.object(RemoteDatasetV2, "export", return_value={}) as stub:
            remote_dataset.export(
                "example",
                annotation_class_ids=[],
                include_url_token=False,
                include_authorship=True,
            )
            stub.assert_called_once_with(
                "example",
                annotation_class_ids=[],
                include_url_token=False,
                include_authorship=True,
            )


@pytest.mark.usefixtures("file_read_write_test")
class TestRegister:
    def test_raises_if_storage_keys_not_list_of_strings(
        self, remote_dataset: RemoteDatasetV2
    ):
        with pytest.raises(ValueError):
            remote_dataset.register(
                ObjectStore(
                    name="test",
                    prefix="test_prefix",
                    readonly=False,
                    provider="aws",
                    default=True,
                    bucket="test-bucket",
                ),
                [1, 2, 3],
            )

    def test_raises_if_unsupported_file_type(self, remote_dataset: RemoteDatasetV2):
        with pytest.raises(TypeError):
            remote_dataset.register(
                ObjectStore(
                    name="test",
                    prefix="test_prefix",
                    readonly=False,
                    provider="aws",
                    default=True,
                    bucket="test-bucket",
                ),
                ["unsupported_file.xyz"],
            )

    @responses.activate
    def test_register_files(self, remote_dataset: RemoteDatasetV2):
        responses.add(
            responses.POST,
            "http://localhost/api/v2/teams/v7-darwin-json-v2/items/register_existing",
            json={
                "items": [{"id": "1", "name": "test.jpg"}],
                "blocked_items": [],
            },
            status=200,
        )
        result = remote_dataset.register(
            ObjectStore(
                name="test",
                prefix="test_prefix",
                readonly=False,
                provider="aws",
                default=True,
                bucket="test-bucket",
            ),
            ["test.jpg"],
        )
        assert len(result["registered"]) == 1
        assert len(result["blocked"]) == 0

    @responses.activate
    def test_register_files_with_blocked_items(self, remote_dataset: RemoteDatasetV2):
        responses.add(
            responses.POST,
            "http://localhost/api/v2/teams/v7-darwin-json-v2/items/register_existing",
            json={
                "items": [],
                "blocked_items": [
                    {"name": "test.jpg", "slots": [{"reason": "test reason"}]}
                ],
            },
            status=200,
        )
        result = remote_dataset.register(
            ObjectStore(
                name="test",
                prefix="test_prefix",
                readonly=False,
                provider="aws",
                default=True,
                bucket="test-bucket",
            ),
            ["test.jpg"],
        )
        assert len(result["registered"]) == 0
        assert len(result["blocked"]) == 1


@pytest.mark.usefixtures("file_read_write_test")
class TestRegisterMultiSlotted:
    def test_raises_if_storage_keys_not_dictionary(
        self, remote_dataset: RemoteDatasetV2
    ):
        with pytest.raises(ValidationError):
            remote_dataset.register(
                ObjectStore(
                    name="test",
                    prefix="test_prefix",
                    readonly=False,
                    provider="aws",
                    default=True,
                    bucket="test-bucket",
                ),
                {"item1": [1, 2, 3]},
                multi_slotted=True,
            )

    def test_raises_if_unsupported_file_type(self, remote_dataset: RemoteDatasetV2):
        with pytest.raises(TypeError):
            remote_dataset.register(
                ObjectStore(
                    name="test",
                    prefix="test_prefix",
                    readonly=False,
                    provider="aws",
                    default=True,
                    bucket="test-bucket",
                ),
                {"item1": ["unsupported_file.xyz"]},
                multi_slotted=True,
            )

    @responses.activate
    def test_register_files(self, remote_dataset: RemoteDatasetV2):
        responses.add(
            responses.POST,
            "http://localhost/api/v2/teams/v7-darwin-json-v2/items/register_existing",
            json={
                "items": [{"id": "1", "name": "test.jpg"}],
                "blocked_items": [],
            },
            status=200,
        )
        result = remote_dataset.register(
            ObjectStore(
                name="test",
                prefix="test_prefix",
                readonly=False,
                provider="aws",
                default=True,
                bucket="test-bucket",
            ),
            {"item1": ["test.jpg"]},
            multi_slotted=True,
        )
        assert len(result["registered"]) == 1
        assert len(result["blocked"]) == 0

    @responses.activate
    def test_register_files_with_blocked_items(self, remote_dataset: RemoteDatasetV2):
        responses.add(
            responses.POST,
            "http://localhost/api/v2/teams/v7-darwin-json-v2/items/register_existing",
            json={
                "items": [],
                "blocked_items": [
                    {"name": "test.jpg", "slots": [{"reason": "test reason"}]}
                ],
            },
            status=200,
        )
        result = remote_dataset.register(
            ObjectStore(
                name="test",
                prefix="test_prefix",
                readonly=False,
                provider="aws",
                default=True,
                bucket="test-bucket",
            ),
            {"item1": ["test.jpg"]},
            multi_slotted=True,
        )
        assert len(result["registered"]) == 0
        assert len(result["blocked"]) == 1


@pytest.mark.usefixtures("file_read_write_test")
class TestGetReleases:
    @patch("darwin.backend_v2.BackendV2.get_exports")
    def test_returns_unavailable_releases_when_retry_is_true(
        self, mock_get_exports, remote_dataset, releases_api_response
    ):
        mock_get_exports.return_value = releases_api_response
        releases = remote_dataset.get_releases(include_unavailable=True)
        assert len(releases) == 2
        assert isinstance(releases[0], Release)
        assert isinstance(releases[1], Release)

    @patch("darwin.backend_v2.BackendV2.get_exports")
    def test_omits_unavailable_releases_when_retry_is_false(
        self, mock_get_exports, remote_dataset, releases_api_response
    ):
        mock_get_exports.return_value = releases_api_response
        releases = remote_dataset.get_releases(include_unavailable=False)
        assert len(releases) == 1
        assert isinstance(releases[0], Release)


@pytest.mark.usefixtures("file_read_write_test")
def test_force_slots_true(
    mock_is_file_extension_allowed, darwin_client, file_read_write_test
):
    mock_is_file_extension_allowed.return_value = True
    with tempfile.TemporaryDirectory() as tmp_dir:
        with zipfile.ZipFile("tests/data.zip") as zfile:
            zfile.extractall(tmp_dir)
            annotations_path = Path(tmp_dir) / "v7-darwin-json-v2/force_slots"
            images_path = Path("images")
            generator, count = download_all_images_from_annotations(
                annotations_path=annotations_path,
                client=darwin_client,
                images_path=images_path,
                force_slots=True,
                force_replace=True,
            )

    download_funcs = list(generator())
    planned_paths = [download_funcs[i].args[2] for i in range(count)]
    expected_paths = [
        Path("images/dir1/single_slotted_video_flat/0/mini_uct.mp4"),
        Path("images/dir1/multiple_slots_multiple_source_files/0.1/slice_1.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/0.1/slice_2.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_1.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_2.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_3.dcm"),
        Path("images/dir1/single_slotted_image_flat/0/001.png"),
        Path("images/dir1/multi_slotted_item_flat/0/000000580654.jpg"),
        Path("images/dir1/multi_slotted_item_flat/1/000000580676.jpg"),
        Path("images/dir1/multi_slotted_item_flat/2/000000580703.jpg"),
    ]
    assert count == 10
    for expected_path in expected_paths:
        assert expected_path in planned_paths


@pytest.mark.usefixtures("file_read_write_test")
def test_force_slots_false(
    mock_is_file_extension_allowed, darwin_client, file_read_write_test
):
    mock_is_file_extension_allowed.return_value = True
    with tempfile.TemporaryDirectory() as tmp_dir:
        with zipfile.ZipFile("tests/data.zip") as zfile:
            zfile.extractall(tmp_dir)
            annotations_path = Path(tmp_dir) / "v7-darwin-json-v2/force_slots"
            images_path = Path("images")
            generator, count = download_all_images_from_annotations(
                annotations_path=annotations_path,
                client=darwin_client,
                images_path=images_path,
                force_slots=False,
                force_replace=True,
            )

    download_funcs = list(generator())
    planned_paths = [download_funcs[i].args[2] for i in range(count)]
    expected_paths = [
        Path("images/dir1/single_slotted_video_flat.mp4"),
        Path("images/dir1/multiple_slots_multiple_source_files/0.1/slice_1.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/0.1/slice_2.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_1.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_2.dcm"),
        Path("images/dir1/multiple_slots_multiple_source_files/1.1/slice_3.dcm"),
        Path("images/dir1/single_slotted_image_flat.png"),
        Path("images/dir1/multi_slotted_item_flat/0/000000580654.jpg"),
        Path("images/dir1/multi_slotted_item_flat/1/000000580676.jpg"),
        Path("images/dir1/multi_slotted_item_flat/2/000000580703.jpg"),
    ]
    assert count == 10
    for expected_path in expected_paths:
        assert expected_path in planned_paths


@pytest.mark.usefixtures("file_read_write_test")
class TestGetRemoteFilesThatRequireLegacyScaling:
    @pytest.fixture
    def mock_remote_files(self):
        return [
            DatasetItem(
                id=1,
                filename="filename",
                status="new",
                archived=False,
                filesize=1024,  # Example size in bytes
                dataset_id=1,
                dataset_slug="test-dataset",
                seq=1,
                current_workflow_id=None,
                path="/path/to/file",
                slots=[
                    {
                        "slot_name": "0",
                        "metadata": {
                            "medical": {"handler": "MONAI", "affine": [1, 0, 0, 0]}
                        },
                    }
                ],
                layout={},
                current_workflow=None,
            ),
            DatasetItem(
                id=2,
                filename="filename",
                status="new",
                archived=False,
                filesize=2048,  # Example size in bytes
                dataset_id=1,
                dataset_slug="test-dataset",
                seq=2,
                current_workflow_id=None,
                path="/path/to/file",
                slots=[
                    {
                        "slot_name": "0",
                        "metadata": {
                            "medical": {
                                "affine": [
                                    [-1, 0, 0, 0],
                                    [0, -1, 0, 0],
                                    [0, 0, -1, 0],
                                    [0, 0, 0, 1],
                                ]
                            }
                        },
                    }
                ],
                layout={},
                current_workflow=None,
            ),
        ]


@pytest.mark.usefixtures("file_read_write_test")
class TestRegisterSingleSlottedReadonlyVideos:
    """Tests for register_single_slotted_readonly_videos method."""

    @pytest.fixture
    def readonly_object_store(self):
        return ObjectStore(
            name="readonly-storage",
            prefix="test_prefix",
            readonly=True,
            provider="aws",
            default=False,
            bucket="test-bucket",
            region="us-east-1",
        )

    def test_raises_for_unsupported_provider(self, remote_dataset: RemoteDatasetV2):
        """Test that unsupported storage providers raise ValueError."""
        unsupported_store = ObjectStore(
            name="test",
            prefix="test_prefix",
            readonly=True,
            provider="unsupported",
            default=False,
            bucket="test-bucket",
        )

        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_single_slotted_readonly_videos(
                object_store=unsupported_store,
                video_files=["video.mp4"],
            )
        assert "Unsupported storage provider" in str(exc_info.value)

    def test_raises_for_nonexistent_file(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that nonexistent files raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError) as exc_info:
            remote_dataset.register_single_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files=["nonexistent_video.mp4"],
            )
        assert "Video file not found" in str(exc_info.value)

    def test_raises_for_mixed_existing_nonexistent_files(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store, tmp_path
    ):
        """Test that FileNotFoundError is raised even when some files exist."""
        # Create one real file
        existing_file = tmp_path / "exists.mp4"
        existing_file.write_text("video content")

        with pytest.raises(FileNotFoundError) as exc_info:
            remote_dataset.register_single_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files=[str(existing_file), "nonexistent.mp4"],
            )
        assert "nonexistent.mp4" in str(exc_info.value)

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_registers_single_video_successfully(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test successful registration of a single video file."""
        video_file = tmp_path / "test_video.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test_video.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={
                "fps": 30.0,
                "frame_count": 100,
                "width": 1920,
                "height": 1080,
                "size_bytes": 1000000,
            },
        ):
            result = remote_dataset.register_single_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files=[str(video_file)],
                path="/videos",
            )

        assert len(result["registered"]) == 1
        assert len(result["blocked"]) == 0
        assert "test_video.mp4" in result["registered"][0]

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_handles_blocked_items(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test proper handling of blocked items in response."""
        video_file = tmp_path / "duplicate_video.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [],
            "blocked_items": [
                {
                    "name": "duplicate_video.mp4",
                    "slots": [{"reason": "duplicate item"}],
                }
            ],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ):
            result = remote_dataset.register_single_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files=[str(video_file)],
            )

        assert len(result["registered"]) == 0
        assert len(result["blocked"]) == 1
        assert "duplicate" in result["blocked"][0]


@pytest.mark.usefixtures("file_read_write_test")
class TestRegisterMultiSlottedReadonlyVideos:
    """Tests for register_multi_slotted_readonly_videos method."""

    @pytest.fixture
    def readonly_object_store(self):
        return ObjectStore(
            name="readonly-storage",
            prefix="test_prefix",
            readonly=True,
            provider="aws",
            default=False,
            bucket="test-bucket",
            region="us-east-1",
        )

    def test_raises_for_unsupported_provider(self, remote_dataset: RemoteDatasetV2):
        """Test that unsupported storage providers raise ValueError."""
        unsupported_store = ObjectStore(
            name="test",
            prefix="test_prefix",
            readonly=True,
            provider="unsupported",
            default=False,
            bucket="test-bucket",
        )

        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_multi_slotted_readonly_videos(
                object_store=unsupported_store,
                video_files={"item1": ["video.mp4"]},
            )
        assert "Unsupported storage provider" in str(exc_info.value)

    def test_raises_for_nonexistent_file(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that nonexistent files raise FileNotFoundError with item name."""
        with pytest.raises(FileNotFoundError) as exc_info:
            remote_dataset.register_multi_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files={"my_item": ["nonexistent.mp4"]},
            )
        assert "my_item" in str(exc_info.value)
        assert "nonexistent.mp4" in str(exc_info.value)

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_registers_multi_slot_item(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test successful registration of multi-slotted item."""
        video1 = tmp_path / "front.mp4"
        video2 = tmp_path / "back.mp4"
        video1.write_text("front video")
        video2.write_text("back video")

        mock_register.return_value = {
            "items": [{"id": "456", "name": "multi_view_scene"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ):
            result = remote_dataset.register_multi_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files={
                    "multi_view_scene": [str(video1), str(video2)],
                },
                path="/scenes",
            )

        assert len(result["registered"]) == 1
        assert "multi_view_scene" in result["registered"][0]

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_handles_duplicate_filenames_in_slots(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that duplicate filenames get proper suffixes."""
        # Create two different files with same name in different dirs
        dir1 = tmp_path / "dir1"
        dir2 = tmp_path / "dir2"
        dir1.mkdir()
        dir2.mkdir()

        video1 = dir1 / "video.mp4"
        video2 = dir2 / "video.mp4"
        video1.write_text("video 1")
        video2.write_text("video 2")

        # Capture the payload sent to register_readonly_items
        captured_payload = {}

        def capture_payload(payload, **kwargs):
            captured_payload.update(payload)
            return {
                "items": [{"id": "789", "name": "item_with_dups"}],
                "blocked_items": [],
            }

        mock_register.side_effect = capture_payload

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ):
            remote_dataset.register_multi_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files={
                    "item_with_dups": [str(video1), str(video2)],
                },
            )

        # Verify the request payload has proper slot names
        slots = captured_payload["items"][0]["slots"]
        slot_names = [s["slot_name"] for s in slots]

        # First file gets "video.mp4", second gets "video.mp4_1"
        assert "video.mp4" in slot_names
        assert "video.mp4_1" in slot_names

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_preserves_slot_names_with_extracted_metadata(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Regression: extracted slot metadata must not override caller slot_name."""
        dir1 = tmp_path / "dir1"
        dir2 = tmp_path / "dir2"
        dir1.mkdir()
        dir2.mkdir()

        video1 = dir1 / "video.mp4"
        video2 = dir2 / "video.mp4"
        video1.write_text("video 1")
        video2.write_text("video 2")

        captured_payload = {}

        def capture_payload(payload, **kwargs):
            captured_payload.update(payload)
            return {
                "items": [{"id": "101", "name": "item_with_dups"}],
                "blocked_items": [],
            }

        mock_register.side_effect = capture_payload

        registration_payload = {
            "type": "video",
            "width": 1920,
            "height": 1080,
            "native_fps": 30.0,
            "visible_frames": 2,
            "total_frames": 2,
            "hls_segments": {
                "high_quality": {"index": "#EXTM3U\nsegment1.ts", "bitrate": 5000000},
                "low_quality": {"index": "#EXTM3U\nsegment1.ts", "bitrate": 1000000},
            },
            "storage_sections_key_prefix": "prefix/sections/high",
            "storage_frames_manifest_key": "prefix/frames_manifest.txt",
            "storage_thumbnail_key": "thumb.jpg",
            "storage_key": "prefix/video.mp4",
            "name": "video.mp4",
            "path": "/",
        }

        def process_video_for_readonly(*_, **__):
            return remote_dataset._extract_slot_metadata(registration_payload)

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            side_effect=process_video_for_readonly,
        ):
            remote_dataset.register_multi_slotted_readonly_videos(
                object_store=readonly_object_store,
                video_files={"item_with_dups": [str(video1), str(video2)]},
            )

        slots = captured_payload["items"][0]["slots"]
        slot_names = [s["slot_name"] for s in slots]

        assert slot_names == ["video.mp4", "video.mp4_1"]


@pytest.mark.usefixtures("file_read_write_test")
class TestReadonlyVideoHelperMethods:
    """Tests for helper methods used in readonly video registration."""

    def test_validate_object_store_provider_accepts_aws(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that AWS provider is accepted."""
        store = ObjectStore(
            name="test",
            prefix="p",
            readonly=True,
            provider="aws",
            default=False,
            bucket="b",
        )
        # Should not raise
        remote_dataset._validate_object_store_provider(store)

    def test_validate_object_store_provider_accepts_gcp(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that GCP provider is accepted."""
        store = ObjectStore(
            name="test",
            prefix="p",
            readonly=True,
            provider="gcp",
            default=False,
            bucket="b",
        )
        remote_dataset._validate_object_store_provider(store)

    def test_validate_object_store_provider_accepts_azure(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that Azure provider is accepted."""
        store = ObjectStore(
            name="test",
            prefix="p",
            readonly=True,
            provider="azure",
            default=False,
            bucket="b",
        )
        remote_dataset._validate_object_store_provider(store)

    def test_validate_object_store_provider_rejects_unknown(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that unknown providers are rejected."""
        store = ObjectStore(
            name="test",
            prefix="p",
            readonly=True,
            provider="minio",
            default=False,
            bucket="b",
        )
        with pytest.raises(ValueError):
            remote_dataset._validate_object_store_provider(store)

    def test_build_storage_key_prefix_aws_with_prefix(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for AWS with prefix."""
        store = ObjectStore(
            name="test",
            prefix="my-prefix",
            readonly=True,
            provider="aws",
            default=False,
            bucket="my-bucket",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        assert result == "my-prefix/item123/files/slot456"

    def test_build_storage_key_prefix_aws_without_prefix(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for AWS without prefix."""
        store = ObjectStore(
            name="test",
            prefix="",
            readonly=True,
            provider="aws",
            default=False,
            bucket="my-bucket",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        assert result == "item123/files/slot456"

    def test_build_storage_key_prefix_azure_with_container_and_path(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for Azure with container and path."""
        store = ObjectStore(
            name="test",
            prefix="mycontainer/myfolder",
            readonly=True,
            provider="azure",
            default=False,
            bucket="myaccount",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        # Should NOT include container name (only path portion)
        assert result == "myfolder/item123/files/slot456"

    def test_build_storage_key_prefix_azure_with_container_only(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for Azure with container name only."""
        store = ObjectStore(
            name="test",
            prefix="mycontainer",
            readonly=True,
            provider="azure",
            default=False,
            bucket="myaccount",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        # Should exclude container name (no path portion)
        assert result == "item123/files/slot456"

    def test_build_storage_key_prefix_azure_empty_prefix(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for Azure with empty prefix."""
        store = ObjectStore(
            name="test",
            prefix="",
            readonly=True,
            provider="azure",
            default=False,
            bucket="myaccount",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        # Empty prefix means default "data" container, no path
        assert result == "item123/files/slot456"

    def test_build_storage_key_prefix_azure_with_nested_path(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test storage key prefix for Azure with nested path."""
        store = ObjectStore(
            name="test",
            prefix="mycontainer/path/to/folder",
            readonly=True,
            provider="azure",
            default=False,
            bucket="myaccount",
        )
        result = remote_dataset._build_storage_key_prefix(store, "item123", "slot456")
        # Should exclude container, keep nested path
        assert result == "path/to/folder/item123/files/slot456"

    def test_extract_slot_metadata_uses_readonly_video_slot_schema(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that video registration uses ReadOnlyVideoSlot schema (root-level fields).

        The backend supports two schemas for readonly registration:
        - ReadOnlyVideoSlot: root-level video fields (preferred, compact)
        - ReadOnlySequenceSlot: sections[] array (payload grows with frame count)

        We use ReadOnlyVideoSlot which keeps width/height/hls_segments/storage_key at root
        and removes invalid fields: fps, as_frames.
        """
        payload = {
            "name": "video.mp4",
            "path": "/videos",
            "storage_key": "key/video.mp4",  # Required for ReadOnlyVideoSlot
            "fps": 30.0,  # Invalid for ReadOnlyVideoSlot (use native_fps)
            "as_frames": False,  # Invalid for ReadOnlyVideoSlot
            "native_fps": 29.97,
            "frame_count": 100,  # Unknown field
            "width": 1920,
            "height": 1080,
            "visible_frames": 100,
            "total_frames": 100,
            "storage_thumbnail_key": "thumb.jpg",
            "storage_sections_key_prefix": "prefix/sections/high",
            "storage_sections_key_extension": "jpg",
            "storage_low_quality_sections_key_prefix": "prefix/sections/low",
            "storage_frames_manifest_key": "prefix/frames_manifest.txt",
            "hls_segments": {
                "high_quality": {"index": "hq.m3u8", "bitrate": 5000000},
                "low_quality": {"index": "lq.m3u8", "bitrate": 1000000},
            },
            "type": "video",
        }

        result = remote_dataset._extract_slot_metadata(payload)

        # Item-level fields are excluded
        assert "name" not in result
        assert "path" not in result

        # Invalid ReadOnlyVideoSlot fields are removed
        assert "fps" not in result, "fps is invalid for ReadOnlyVideoSlot"
        assert "as_frames" not in result, "as_frames is invalid for ReadOnlyVideoSlot"

        # storage_key is valid and required for ReadOnlyVideoSlot
        assert result["storage_key"] == "key/video.mp4"

        # Valid ReadOnlyVideoSlot fields are preserved at root
        assert result["type"] == "video"
        assert result["width"] == 1920
        assert result["height"] == 1080
        assert result["native_fps"] == 29.97
        assert result["visible_frames"] == 100
        assert result["total_frames"] == 100
        assert result["storage_thumbnail_key"] == "thumb.jpg"
        assert result["storage_sections_key_prefix"] == "prefix/sections/high"
        assert result["storage_sections_key_extension"] == "jpg"
        assert (
            result["storage_low_quality_sections_key_prefix"] == "prefix/sections/low"
        )
        assert result["storage_frames_manifest_key"] == "prefix/frames_manifest.txt"
        assert result["hls_segments"] == payload["hls_segments"]

        # No sections array (using ReadOnlyVideoSlot, not ReadOnlySequenceSlot)
        assert "sections" not in result

        # Unknown fields are dropped
        assert "frame_count" not in result

    def test_extract_slot_metadata_renames_total_size_bytes(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that total_size_bytes is renamed to size_bytes."""
        payload = {
            "total_size_bytes": 1000000,
            "type": "video",
            "width": 1920,
            "height": 1080,
        }

        result = remote_dataset._extract_slot_metadata(payload)

        assert "total_size_bytes" not in result
        assert result["size_bytes"] == 1000000

    def test_extract_slot_metadata_handles_image_type(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that image registration uses appropriate fields including storage_key.

        storage_key is CRITICAL for images - without it, the backend cannot locate
        the file on external storage, causing items to stay in "Processing" state
        and blocking annotation import.
        """
        payload = {
            "name": "image.jpg",
            "path": "/images",
            "type": "image",
            "storage_key": "bucket/path/to/image.jpg",  # Critical for backend to find the file
            "width": 4000,
            "height": 3000,
            "storage_thumbnail_key": "thumb.jpg",
            "total_size_bytes": 5000000,
        }

        result = remote_dataset._extract_slot_metadata(payload)

        # Item-level fields excluded
        assert "name" not in result
        assert "path" not in result

        # storage_key is REQUIRED for images (backend needs it to locate the file)
        assert result["storage_key"] == "bucket/path/to/image.jpg"

        # Valid image fields preserved
        assert result["type"] == "image"
        assert result["width"] == 4000
        assert result["height"] == 3000
        assert result["storage_thumbnail_key"] == "thumb.jpg"
        assert result["size_bytes"] == 5000000

    def test_extract_slot_metadata_does_not_add_missing_required_fields(
        self, remote_dataset: RemoteDatasetV2
    ):
        """Test that slot_name and file_name are not added by slot metadata extraction."""
        payload = {
            "name": "test_video.mp4",
            "path": "/videos",
            "type": "video",
            "width": 1920,
            "height": 1080,
            "native_fps": 30.0,
            "visible_frames": 100,
            "total_frames": 100,
            "hls_segments": {"high_quality": {"index": "test", "bitrate": 5000000}},
            "storage_key": "bucket/path/to/video.mp4",
            "storage_sections_key_prefix": "prefix/high",
            "storage_thumbnail_key": "thumb.jpg",
            "storage_frames_manifest_key": "manifest.txt",
            "total_size_bytes": 1000000,
            # Note: slot_name and file_name are NOT in the payload
        }

        result = remote_dataset._extract_slot_metadata(payload)

        # slot_name and file_name are not injected here
        assert "slot_name" not in result
        assert "file_name" not in result


@pytest.mark.usefixtures("file_read_write_test")
class TestRegisterLocallyPreprocessed:
    """Tests for register_locally_processed method."""

    @pytest.fixture
    def readonly_object_store(self):
        return ObjectStore(
            name="readonly-storage",
            prefix="test_prefix",
            readonly=True,
            provider="aws",
            default=False,
            bucket="test-bucket",
            region="us-east-1",
        )

    def test_raises_for_unsupported_extension_single_slotted(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that unsupported files raise ValueError in single-slotted mode."""
        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=["slide.svs", "video.mp4"],
                multi_slotted=False,
            )
        assert "slide.svs" in str(exc_info.value)
        assert "not supported" in str(exc_info.value)

    def test_raises_for_unsupported_extension_multi_slotted(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that unsupported files raise ValueError in multi-slotted mode."""
        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files={
                    "item1": ["video.mp4", "scan.dcm"],
                },
                multi_slotted=True,
            )
        assert "scan.dcm" in str(exc_info.value)
        assert "not supported" in str(exc_info.value)

    def test_accepts_valid_video_extensions(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store, tmp_path
    ):
        """Test that valid video extensions pass validation."""
        # Create test files
        video1 = tmp_path / "test.mp4"
        video2 = tmp_path / "test.mov"
        video1.write_text("video content")
        video2.write_text("video content")

        with patch.object(
            remote_dataset,
            "register_single_slotted_readonly_videos",
            return_value={"registered": ["test.mp4"], "blocked": []},
        ) as mock_register:
            result = remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video1), str(video2)],
                multi_slotted=False,
            )

            mock_register.assert_called_once()
            assert "registered" in result

    def test_accepts_all_native_video_extensions(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that all native video extensions pass validation."""
        from darwin.utils import NATIVE_VIDEO_EXTENSIONS

        video_files = [f"video{ext}" for ext in NATIVE_VIDEO_EXTENSIONS]

        # Should not raise - all extensions are valid
        remote_dataset._validate_supported_file_extensions(video_files)

    def test_case_insensitive_extension_validation(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that extension validation is case-insensitive."""
        video_files = ["video.MP4", "video.Mov", "video.AVI"]

        # Should not raise - case insensitive validation
        remote_dataset._validate_supported_file_extensions(video_files)

    def test_raises_for_wrong_type_single_slotted(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that ValueError is raised when dict is passed with multi_slotted=False."""
        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files={"item": ["video.mp4"]},
                multi_slotted=False,
            )
        assert "must be a list" in str(exc_info.value)

    def test_raises_for_wrong_type_multi_slotted(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that ValueError is raised when list is passed with multi_slotted=True."""
        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=["video.mp4"],
                multi_slotted=True,
            )
        assert "must be a dictionary" in str(exc_info.value)

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_single_slotted_passes_correct_parameters(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that single-slotted registration passes correct parameters."""
        video_file = tmp_path / "test.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ):
            result = remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video_file)],
                path="/custom/path",
                fps=2.0,
                segment_length=5,
                repair=True,
                multi_slotted=False,
            )

        assert "registered" in result
        assert "blocked" in result

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_multi_slotted_passes_correct_parameters(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that multi-slotted registration passes correct parameters."""
        video1 = tmp_path / "front.mp4"
        video2 = tmp_path / "back.mp4"
        video1.write_text("front video")
        video2.write_text("back video")

        mock_register.return_value = {
            "items": [{"id": "456", "name": "multi_view"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ):
            result = remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files={"multi_view": [str(video1), str(video2)]},
                path="/scenes",
                fps=1.0,
                multi_slotted=True,
            )

        assert "registered" in result
        assert "blocked" in result

    def test_raises_for_unsupported_extension_before_file_check(
        self, remote_dataset: RemoteDatasetV2, readonly_object_store
    ):
        """Test that extension validation happens before file existence check."""
        # These files don't exist, but validation should catch them first
        with pytest.raises(ValueError) as exc_info:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=["nonexistent.txt", "also_missing.doc"],
                multi_slotted=False,
            )

        # Should raise ValueError for invalid extensions, not FileNotFoundError
        assert "not supported" in str(exc_info.value)

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_passes_extract_preview_frames_parameter(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that extract_preview_frames parameter is passed correctly."""
        video_file = tmp_path / "test.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ) as mock_process:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video_file)],
                extract_preview_frames=False,
            )

            # Verify extract_preview_frames was passed to _process_video_file_for_readonly
            call_kwargs = mock_process.call_args[1]
            assert call_kwargs["extract_preview_frames"] is False

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_passes_primary_frames_quality_parameter(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that primary_frames_quality parameter is passed correctly."""
        video_file = tmp_path / "test.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ) as mock_process:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video_file)],
                primary_frames_quality=5,
            )

            # Verify primary_frames_quality was passed to _process_video_file_for_readonly
            call_kwargs = mock_process.call_args[1]
            assert call_kwargs["primary_frames_quality"] == 5

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_passes_both_new_parameters(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that both extract_preview_frames and primary_frames_quality are passed correctly."""
        video_file = tmp_path / "test.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ) as mock_process:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video_file)],
                extract_preview_frames=False,
                primary_frames_quality=10,
            )

            # Verify both parameters were passed
            call_kwargs = mock_process.call_args[1]
            assert call_kwargs["extract_preview_frames"] is False
            assert call_kwargs["primary_frames_quality"] == 10

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_multi_slotted_passes_new_parameters(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that new parameters are passed correctly for multi-slotted items."""
        video1 = tmp_path / "front.mp4"
        video2 = tmp_path / "back.mp4"
        video1.write_text("front video")
        video2.write_text("back video")

        mock_register.return_value = {
            "items": [{"id": "456", "name": "multi_view"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ) as mock_process:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files={"multi_view": [str(video1), str(video2)]},
                multi_slotted=True,
                extract_preview_frames=False,
                primary_frames_quality=5,
            )

            # All calls should have the new parameters
            for call in mock_process.call_args_list:
                call_kwargs = call[1]
                assert call_kwargs["extract_preview_frames"] is False
                assert call_kwargs["primary_frames_quality"] == 5

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_default_values_for_new_parameters(
        self,
        mock_register,
        remote_dataset: RemoteDatasetV2,
        readonly_object_store,
        tmp_path,
    ):
        """Test that default values are used when new parameters are not specified."""
        video_file = tmp_path / "test.mp4"
        video_file.write_text("video content")

        mock_register.return_value = {
            "items": [{"id": "123", "name": "test.mp4"}],
            "blocked_items": [],
        }

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value={"fps": 30.0, "frame_count": 100},
        ) as mock_process:
            remote_dataset.register_locally_processed(
                object_store=readonly_object_store,
                files=[str(video_file)],
            )

            # Verify default values were used
            call_kwargs = mock_process.call_args[1]
            assert call_kwargs["extract_preview_frames"] is True
            assert call_kwargs["primary_frames_quality"] == 1


READONLY_IMAGE_SLOT_FIELDS = {
    "type",
    "slot_name",
    "file_name",
    "storage_key",
    "width",
    "height",
    "storage_thumbnail_key",
    "size_bytes",
}
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def _make_image(path: Path, size=(64, 48), mode: str = "RGB") -> Path:
    from PIL import Image

    Image.new(mode, size).save(path)
    return path


def _readonly_object_store() -> ObjectStore:
    return ObjectStore(
        name="readonly-storage",
        prefix="test_prefix",
        readonly=True,
        provider="aws",
        default=False,
        bucket="test-bucket",
        region="us-east-1",
    )


def _capture_register_payloads(mock_register) -> list:
    payloads = []

    def capture(payload, **kwargs):
        payloads.append(payload)
        return {
            "items": [
                {"id": str(index), "name": item["name"]}
                for index, item in enumerate(payload["items"])
            ],
            "blocked_items": [],
        }

    mock_register.side_effect = capture
    return payloads


VIDEO_SLOT_METADATA = {
    "type": "video",
    "width": 1920,
    "height": 1080,
    "native_fps": 30.0,
    "visible_frames": 2,
    "total_frames": 2,
}


@pytest.mark.usefixtures("file_read_write_test")
class TestReadonlyImageExtensionValidation:
    """Tests for which files register_locally_processed accepts."""

    def test_native_image_extensions_exclude_whole_slide_formats(self):
        from darwin.utils import NATIVE_IMAGE_EXTENSIONS

        assert set(NATIVE_IMAGE_EXTENSIONS) == {
            ".png",
            ".jpg",
            ".jpeg",
            ".jfif",
            ".bmp",
            ".webp",
            ".tif",
            ".tiff",
        }

    def test_accepts_all_native_image_extensions(self, remote_dataset: RemoteDatasetV2):
        from darwin.utils import NATIVE_IMAGE_EXTENSIONS

        remote_dataset._validate_supported_file_extensions(
            [f"image{ext}" for ext in NATIVE_IMAGE_EXTENSIONS]
        )

    def test_image_extension_validation_is_case_insensitive(
        self, remote_dataset: RemoteDatasetV2
    ):
        remote_dataset._validate_supported_file_extensions(
            ["a.PNG", "b.Jpeg", "c.JPG", "d.TIFF", "e.WebP", "f.BMP", "g.JFIF"]
        )

    def test_accepts_mixed_videos_and_images(self, remote_dataset: RemoteDatasetV2):
        remote_dataset._validate_supported_file_extensions(
            ["video.mp4", "image.png", "clip.MOV", "photo.jpg"]
        )

    @pytest.mark.parametrize(
        "file_name",
        ["slide.svs", "slide.qtiff", "scan.dcm", "notes.txt", "volume.nii.gz"],
    )
    def test_rejects_unsupported_files_with_message(
        self, remote_dataset: RemoteDatasetV2, file_name: str
    ):
        with pytest.raises(ValueError) as exc_info:
            remote_dataset._validate_supported_file_extensions(["image.png", file_name])
        message = str(exc_info.value)
        assert f"The file '{file_name}' is not supported" in message
        assert "Supported video extensions: .avi, .mov, .mp4, .mkv, .hevc" in message
        assert (
            "Supported image extensions: .png, .jpg, .jpeg, .jfif, .bmp, .webp, "
            ".tif, .tiff" in message
        )

    def test_register_locally_processed_rejects_svs_before_processing(
        self, remote_dataset: RemoteDatasetV2
    ):
        with pytest.raises(ValueError, match="slide.svs"):
            remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files=["image.png", "slide.svs"],
            )


@pytest.mark.usefixtures("file_read_write_test")
class TestRegisterReadonlyImages:
    """Tests for readonly registration of locally processed images."""

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_single_slotted_image_payload(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        image = _make_image(tmp_path / "image.png", size=(640, 480))
        payloads = _capture_register_payloads(mock_register)

        result = remote_dataset.register_locally_processed(
            object_store=_readonly_object_store(),
            files=[str(image)],
            path="/images",
        )

        assert len(result["registered"]) == 1
        assert payloads[0]["dataset_slug"] == remote_dataset.slug
        assert payloads[0]["storage_slug"] == "readonly-storage"
        [item] = payloads[0]["items"]
        assert item["name"] == "image.png"
        assert item["path"] == "/images"
        [slot] = item["slots"]
        assert set(slot) == READONLY_IMAGE_SLOT_FIELDS
        assert slot["type"] == "image"
        assert slot["slot_name"] == "image.png"
        assert slot["file_name"] == "image.png"
        assert slot["width"] == 640
        assert slot["height"] == 480
        assert slot["size_bytes"] == image.stat().st_size
        prefix_pattern = rf"test_prefix/{UUID_PATTERN}/files/{UUID_PATTERN}"
        assert re.fullmatch(rf"{prefix_pattern}/image\.png", slot["storage_key"])
        prefix = slot["storage_key"].rsplit("/", 1)[0]
        assert slot["storage_thumbnail_key"] == f"{prefix}/thumbnail.jpg"

        upload_kwargs = mock_upload.call_args.kwargs
        assert upload_kwargs["source_file"] == str(image)
        assert upload_kwargs["storage_key_prefix"] == prefix

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_single_slotted_images_get_separate_items_and_prefixes(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        png = _make_image(tmp_path / "a.png")
        jpg = _make_image(tmp_path / "b.JPG")
        payloads = _capture_register_payloads(mock_register)

        remote_dataset.register_locally_processed(
            object_store=_readonly_object_store(), files=[png, str(jpg)]
        )

        items = payloads[0]["items"]
        assert [item["name"] for item in items] == ["a.png", "b.JPG"]
        prefixes = {item["slots"][0]["storage_key"].rsplit("/", 1)[0] for item in items}
        assert len(prefixes) == 2
        assert mock_upload.call_count == 2

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_video_only_arguments_are_ignored_for_images(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        image = _make_image(tmp_path / "image.webp")
        payloads = _capture_register_payloads(mock_register)

        with patch.object(
            remote_dataset, "_process_video_file_for_readonly"
        ) as mock_process_video:
            result = remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files=[str(image)],
                fps=5.0,
                segment_length=7,
                repair=True,
                extract_preview_frames=False,
                primary_frames_quality=5,
            )

        mock_process_video.assert_not_called()
        assert len(result["registered"]) == 1
        assert set(payloads[0]["items"][0]["slots"][0]) == READONLY_IMAGE_SLOT_FIELDS

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_single_slotted_mixed_videos_and_images(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        video = tmp_path / "clip.mp4"
        video.write_text("video content")
        image = _make_image(tmp_path / "photo.jpg", size=(30, 20))
        payloads = _capture_register_payloads(mock_register)

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value=dict(VIDEO_SLOT_METADATA),
        ) as mock_process_video:
            result = remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files=[str(video), str(image)],
                fps=2.0,
                extract_preview_frames=False,
            )

        assert len(result["registered"]) == 2
        mock_process_video.assert_called_once()
        video_call = mock_process_video.call_args.kwargs
        assert video_call["video_path"] == video
        assert video_call["fps"] == 2.0
        assert video_call["extract_preview_frames"] is False

        video_item, image_item = payloads[0]["items"]
        assert video_item["name"] == "clip.mp4"
        assert video_item["slots"][0]["type"] == "video"
        assert image_item["name"] == "photo.jpg"
        image_slot = image_item["slots"][0]
        assert set(image_slot) == READONLY_IMAGE_SLOT_FIELDS
        assert (image_slot["width"], image_slot["height"]) == (30, 20)

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_multi_slotted_images_payload(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        front = _make_image(tmp_path / "front.png", size=(100, 50))
        back = _make_image(tmp_path / "back.tif", size=(60, 80))
        payloads = _capture_register_payloads(mock_register)

        result = remote_dataset.register_locally_processed(
            object_store=_readonly_object_store(),
            files={"scene": [str(front), str(back)]},
            path="/scenes",
            multi_slotted=True,
        )

        assert len(result["registered"]) == 1
        [item] = payloads[0]["items"]
        assert item["name"] == "scene"
        assert item["path"] == "/scenes"
        front_slot, back_slot = item["slots"]
        for slot, name, size in [
            (front_slot, "front.png", (100, 50)),
            (back_slot, "back.tif", (60, 80)),
        ]:
            assert set(slot) == READONLY_IMAGE_SLOT_FIELDS
            assert slot["type"] == "image"
            assert slot["slot_name"] == name
            assert slot["file_name"] == name
            assert (slot["width"], slot["height"]) == size
            match = re.fullmatch(
                rf"test_prefix/({UUID_PATTERN})/files/({UUID_PATTERN})/{re.escape(name)}",
                slot["storage_key"],
            )
            assert match
            prefix = slot["storage_key"].rsplit("/", 1)[0]
            assert slot["storage_thumbnail_key"] == f"{prefix}/thumbnail.jpg"

        front_prefix = front_slot["storage_key"].split("/")
        back_prefix = back_slot["storage_key"].split("/")
        assert front_prefix[1] == back_prefix[1], "slots share the item UUID"
        assert front_prefix[3] != back_prefix[3], "slots have their own slot UUID"

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_multi_slotted_mixed_videos_and_images(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        video = tmp_path / "front.mp4"
        video.write_text("video content")
        image = _make_image(tmp_path / "left.png")
        payloads = _capture_register_payloads(mock_register)

        with patch.object(
            remote_dataset,
            "_process_video_file_for_readonly",
            return_value=dict(VIDEO_SLOT_METADATA),
        ) as mock_process_video:
            remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files={"scene": [str(video), str(image)]},
                multi_slotted=True,
                primary_frames_quality=5,
            )

        mock_process_video.assert_called_once()
        assert mock_process_video.call_args.kwargs["primary_frames_quality"] == 5
        video_slot, image_slot = payloads[0]["items"][0]["slots"]
        assert video_slot["type"] == "video"
        assert video_slot["slot_name"] == "front.mp4"
        assert set(image_slot) == READONLY_IMAGE_SLOT_FIELDS
        assert image_slot["slot_name"] == "left.png"

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_multi_slotted_duplicate_image_names_get_suffixes(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        first = _make_image(tmp_path / "a" / "view.png")
        second = _make_image(tmp_path / "b" / "view.png")
        payloads = _capture_register_payloads(mock_register)

        remote_dataset.register_multi_slotted_readonly_images(
            object_store=_readonly_object_store(),
            image_files={"item": [first, second]},
        )

        slots = payloads[0]["items"][0]["slots"]
        assert [slot["slot_name"] for slot in slots] == ["view.png", "view.png_1"]
        assert [slot["file_name"] for slot in slots] == ["view.png", "view.png"]

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_register_single_slotted_readonly_images(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        image = _make_image(tmp_path / "photo.jpeg")
        payloads = _capture_register_payloads(mock_register)

        result = remote_dataset.register_single_slotted_readonly_images(
            object_store=_readonly_object_store(),
            image_files=[image],
            path="/photos",
        )

        assert len(result["registered"]) == 1
        [item] = payloads[0]["items"]
        assert item["path"] == "/photos"
        assert set(item["slots"][0]) == READONLY_IMAGE_SLOT_FIELDS

    def test_readonly_image_methods_reject_non_images(
        self, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        video = tmp_path / "clip.mp4"
        video.write_text("video content")

        with pytest.raises(ValueError, match="clip.mp4"):
            remote_dataset.register_single_slotted_readonly_images(
                object_store=_readonly_object_store(), image_files=[video]
            )
        with pytest.raises(ValueError, match="clip.mp4"):
            remote_dataset.register_multi_slotted_readonly_images(
                object_store=_readonly_object_store(),
                image_files={"item": [video]},
            )

    def test_raises_for_nonexistent_image(self, remote_dataset: RemoteDatasetV2):
        with pytest.raises(FileNotFoundError, match="Image file not found"):
            remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files=["missing.png"],
            )

    @patch("darwin.dataset.remote_dataset_v2.upload_artifacts")
    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_corrupt_image_raises_before_registration(
        self, mock_register, mock_upload, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        corrupt = tmp_path / "corrupt.png"
        corrupt.write_bytes(b"not an image")

        with pytest.raises(ValueError, match="Cannot read image file"):
            remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(), files=[corrupt]
            )

        mock_upload.assert_not_called()
        mock_register.assert_not_called()


class _LocalDirectoryStorageClient:
    """Fake storage client that writes uploads to a local directory."""

    def __init__(self, root: Path):
        self.root = root
        self.uploaded_keys: list = []

    def upload_file(self, local_path: str, storage_key: str) -> None:
        destination = self.root / storage_key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_path, destination)
        self.uploaded_keys.append(storage_key)


@pytest.mark.usefixtures("file_read_write_test")
class TestReadonlyImageRegistrationLocalEndToEnd:
    """
    Runs the real image extractor and the real `upload_artifacts` against a
    local directory storage client. Only the cloud SDK client and the Darwin
    API call are replaced; no network access is needed.
    """

    @patch("darwin.backend_v2.BackendV2.register_readonly_items")
    def test_registers_images_and_mixed_multi_slot_item(
        self, mock_register, remote_dataset: RemoteDatasetV2, tmp_path
    ):
        from PIL import Image

        bucket = tmp_path / "bucket"
        storage_client = _LocalDirectoryStorageClient(bucket)
        sources = tmp_path / "sources"
        sources.mkdir()
        png = _make_image(sources / "scene.png", size=(1200, 900), mode="RGBA")
        jpg = _make_image(sources / "photo.jpg", size=(90, 160))
        payloads = _capture_register_payloads(mock_register)

        with patch(
            "darwin.dataset.storage_uploader.create_storage_client",
            return_value=storage_client,
        ):
            single = remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files=[png, jpg],
                path="/local-e2e",
            )
            multi = remote_dataset.register_locally_processed(
                object_store=_readonly_object_store(),
                files={"pair": [png, jpg]},
                multi_slotted=True,
            )

        assert len(single["registered"]) == 2
        assert len(multi["registered"]) == 1
        slots = [
            slot
            for payload in payloads
            for item in payload["items"]
            for slot in item["slots"]
        ]
        assert len(slots) == 4
        for slot in slots:
            assert set(slot) == READONLY_IMAGE_SLOT_FIELDS
            source = sources / slot["file_name"]
            uploaded_source = bucket / slot["storage_key"]
            assert uploaded_source.read_bytes() == source.read_bytes()
            assert slot["size_bytes"] == source.stat().st_size
            with Image.open(source) as original:
                assert (slot["width"], slot["height"]) == original.size
            with Image.open(bucket / slot["storage_thumbnail_key"]) as thumbnail:
                assert thumbnail.format == "JPEG"
                assert thumbnail.width <= 356 and thumbnail.height <= 200
            prefix = slot["storage_key"].rsplit("/", 1)[0]
            assert (bucket / prefix / "metadata.json").exists()
            assert sorted(p.name for p in (bucket / prefix).iterdir()) == sorted(
                [slot["file_name"], "metadata.json", "thumbnail.jpg"]
            )


@pytest.mark.usefixtures("file_read_write_test")
class TestPrettyPrintPull:
    @pytest.mark.parametrize("enabled", [False, True])
    @pytest.mark.parametrize("subset", [None, "subset"])
    @pytest.mark.parametrize("format_name", ["json", "darwin_json_2"])
    @pytest.mark.parametrize("only_annotations", [False, True])
    def test_formats_only_final_local_json_without_changing_release(
        self, remote_dataset, enabled, subset, format_name, only_annotations
    ):
        import json as std_json

        release = Release(
            remote_dataset.slug,
            remote_dataset.team,
            "0.1.0",
            "pretty-print-test",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            False,
            True,
            format_name,
        )
        original_archive = Path("tests/dataset_with_properties.zip").read_bytes()
        with zipfile.ZipFile("tests/dataset_with_properties.zip") as archive:
            originals = {
                name: archive.read(name)
                for name in archive.namelist()
                if name.endswith(".json")
            }
        media = remote_dataset.local_images_path / "keep.jpg"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"unchanged media\x00\xff")

        def download_zip(path):
            path.write_bytes(original_archive)
            return path

        options = {"pretty_print": True} if enabled else {}
        with (
            patch.object(Release, "download_zip", side_effect=download_zip) as download,
            patch.object(remote_dataset, "get_release") as get_release,
            patch(
                "darwin.dataset.remote_dataset.download_all_images_from_annotations",
                return_value=(None, 0),
            ) as download_media,
        ):
            remote_dataset.pull(
                release=release,
                only_annotations=only_annotations,
                subset_folder_name=subset,
                **options,
            )

        get_release.assert_not_called()
        download.assert_called_once()
        if only_annotations:
            download_media.assert_not_called()
        else:
            download_media.assert_called_once()
        annotations = (
            remote_dataset.local_releases_path
            / release.name
            / (subset or "")
            / "annotations"
        )
        outputs = list(annotations.rglob("*.json"))
        assert len(outputs) == len(originals)
        for output in outputs:
            original = next(
                raw
                for raw in originals.values()
                if std_json.loads(raw) == std_json.loads(output.read_bytes())
            )
            if enabled:
                assert b"\n  " in output.read_bytes()
                assert output.read_bytes().endswith(b"\n")
            else:
                assert output.read_bytes() == original
        assert (annotations / ".v7" / "metadata.json").exists()
        assert media.read_bytes() == b"unchanged media\x00\xff"
        assert (
            Path("tests/dataset_with_properties.zip").read_bytes() == original_archive
        )
        class_lists = list((annotations.parent / "lists").glob("*.txt"))
        assert class_lists
        assert all(b"\n  " not in path.read_bytes() for path in class_lists)

    def test_formatting_failure_retains_final_downloaded_file(self, remote_dataset):
        from darwin.dataset.json_formatter import PrettyPrintError
        from darwin.dataset.json_formatter import pretty_print_json

        release = Release(
            remote_dataset.slug,
            remote_dataset.team,
            "0.1.0",
            "failed-format",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            False,
            True,
            "darwin_json_2",
        )
        with zipfile.ZipFile("tests/dataset_with_properties.zip") as archive:
            original_metadata = archive.read(".v7/metadata.json")

        def download_zip(path):
            shutil.copy("tests/dataset_with_properties.zip", path)
            return path

        def fail_on_metadata(path):
            if path.name == "metadata.json":
                with patch(
                    "darwin.dataset.json_formatter.os.replace",
                    side_effect=OSError("disk full"),
                ):
                    pretty_print_json(path)
            else:
                pretty_print_json(path)

        with (
            patch.object(Release, "download_zip", side_effect=download_zip),
            patch(
                "darwin.dataset.remote_dataset.pretty_print_json",
                side_effect=fail_on_metadata,
            ),
            pytest.raises(PrettyPrintError, match="disk full"),
        ):
            remote_dataset.pull(
                release=release, only_annotations=True, pretty_print=True
            )

        annotations = remote_dataset.local_releases_path / release.name / "annotations"
        assert (annotations / ".v7" / "metadata.json").read_bytes() == original_metadata
        assert list(annotations.glob("*.json"))
        assert not list(annotations.rglob("*.tmp"))


@pytest.mark.usefixtures("file_read_write_test")
class TestPullMediaNotReady:
    @pytest.mark.parametrize(
        "failures, raises",
        [(["not_ready", "other"], True), (["other"], False)],
    )
    def test_raises_only_when_media_still_being_prepared(
        self, remote_dataset, failures, raises
    ):
        from darwin.exceptions import MediaNotReady

        release = Release(
            remote_dataset.slug,
            remote_dataset.team,
            "0.1.0",
            "media-not-ready",
            ReleaseStatus("complete"),
            "http://darwin-fake-url.com",
            datetime.now(),
            None,
            None,
            False,
            True,
            "darwin_json_2",
        )

        def download_zip(path):
            shutil.copy("tests/dataset_with_properties.zip", path)
            return path

        def fail(kind):
            def download():
                if kind == "not_ready":
                    raise MediaNotReady("frame still being prepared")
                raise Exception("other failure")

            return download

        downloads = [fail(kind) for kind in failures] + [lambda: None]
        with (
            patch.object(Release, "download_zip", side_effect=download_zip),
            patch(
                "darwin.dataset.remote_dataset.download_all_images_from_annotations",
                return_value=(lambda: downloads, len(downloads)),
            ),
        ):
            if raises:
                with pytest.raises(
                    MediaNotReady, match="still being prepared.*Re-run the pull"
                ):
                    remote_dataset.pull(release=release, multi_processed=False)
            else:
                remote_dataset.pull(release=release, multi_processed=False)
