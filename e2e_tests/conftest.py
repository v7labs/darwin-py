import tempfile
from os import environ
from os.path import dirname, join
from pathlib import Path
from time import sleep
from typing import Generator, List

try:
    import boto3
except ImportError:
    boto3 = None  # type: ignore

import dotenv
import pytest

from darwin.client import Client
from darwin.datatypes import ObjectStore
from darwin.future.data_objects.typing import UnknownType
from e2e_tests.exceptions import E2EEnvironmentVariableNotSet
from e2e_tests.helpers import SERVER_WAIT_TIME, new_dataset  # noqa: F401
from e2e_tests.objects import ConfigValues, E2EDataset
from e2e_tests.setup_tests import (
    run_tag,
    setup_annotation_classes,
    setup_datasets,
    setup_item_level_properties,
    teardown_annotation_classes,
    teardown_item_level_properties,
    teardown_tests,
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "addopts", "--ignore=../tests/, ../future --capture=tee-sys"
    )


def _is_xdist_worker(session: pytest.Session) -> bool:
    """True in a pytest-xdist worker. The controller sets up and tears down the
    team-wide data once, before the workers start and after they all finish."""
    return hasattr(session.config, "workerinput")


def pytest_sessionstart(session: pytest.Session) -> None:
    # Use dotenv values _if_ present
    dotenv_file_location: Path = Path(join(dirname(__file__), ".env")).resolve()
    if dotenv_file_location.exists():
        dotenv.load_dotenv(dotenv_file_location)

    server = environ.get("E2E_ENVIRONMENT")
    api_key = environ.get("E2E_API_KEY")
    team_slug = environ.get("E2E_TEAM")

    if server is None:
        raise E2EEnvironmentVariableNotSet("E2E_ENVIRONMENT")

    if api_key is None:
        raise E2EEnvironmentVariableNotSet("E2E_API_KEY")

    if team_slug is None:
        raise E2EEnvironmentVariableNotSet("E2E_TEAM")

    if not isinstance(session.config.cache, pytest.Cache):
        raise TypeError("Pytest caching is not enabled, but E2E tests require it")

    session.config.cache.set("server", server)
    session.config.cache.set("api_key", api_key)
    session.config.cache.set("team_slug", team_slug)

    config = ConfigValues(server=server, api_key=api_key, team_slug=team_slug)
    # Set the environment variables for running CLI arguments
    environ["DARWIN_BASE_URL"] = server
    environ["DARWIN_TEAM"] = team_slug
    environ["DARWIN_API_KEY"] = api_key
    setattr(pytest, "config_values", config)
    # Fixes the run's dataset name tag before any xdist worker starts.
    print(f"Run tag {run_tag()}")

    if _is_xdist_worker(session):
        # Datasets this worker creates carry the run tag, so the controller's
        # teardown archives them.
        setattr(pytest, "datasets", [])
        setattr(pytest, "annotation_classes", [])
        setattr(pytest, "item_level_properties", [])
        return

    datasets = setup_datasets(config)
    # Ensure that there are no annotation classes or item-level properties before running tests
    teardown_annotation_classes(config, [])
    teardown_item_level_properties(config, [])
    annotation_classes = setup_annotation_classes(config)
    item_level_properties = setup_item_level_properties(config)
    # pytest.datasets = datasets
    setattr(pytest, "datasets", datasets)
    setattr(pytest, "annotation_classes", annotation_classes)
    setattr(pytest, "item_level_properties", item_level_properties)

    print("Sleeping for 10 seconds to allow the server to catch up")
    sleep(SERVER_WAIT_TIME)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _is_xdist_worker(session):
        return

    if not isinstance(session.config.cache, pytest.Cache):
        raise TypeError("Pytest caching is not enabled, but E2E tests require it")

    datasets = pytest.datasets
    if datasets is None:
        raise ValueError("Datasets were not created, so could not tear them down")
    annotation_classes = pytest.annotation_classes
    if annotation_classes is None:
        raise ValueError(
            "Annotation classes were not created, so could not tear them down"
        )
    item_level_properties = pytest.item_level_properties
    if item_level_properties is None:
        raise ValueError(
            "Item-level properties were not created, so could not tear them down"
        )

    server = session.config.cache.get("server", None)
    api_key = session.config.cache.get("api_key", None)
    team = session.config.cache.get("team_slug", None)

    if server is None or api_key is None or team is None:
        raise ValueError("E2E environment variables were not cached")

    del environ["DARWIN_BASE_URL"]
    del environ["DARWIN_TEAM"]
    del environ["DARWIN_API_KEY"]

    config = ConfigValues(server=server, api_key=api_key, team_slug=team)
    assert isinstance(datasets, List)
    teardown_tests(config, datasets)
    # The annotation classes and item-level properties are team-wide, under
    # fixed names that the test data uses, and the e2e legs for each OS run at
    # the same time in the same team. Deleting them here can break the leg
    # still running, so they stay until the next run clears and recreates them
    # at its start.


@pytest.fixture(
    scope="session", autouse=True
)  # autouse=True means that this fixture will be automatically used by all tests
def config_values(request: UnknownType) -> ConfigValues:
    session = request.node.session

    if not isinstance(session.config.cache, pytest.Cache):
        raise TypeError("Pytest caching is not enabled, but E2E tests require it")

    server = session.config.cache.get("server", None)
    api_key = session.config.cache.get("api_key", None)
    team = session.config.cache.get("team_slug", None)

    if server is None:
        raise ValueError("E2E_ENVIRONMENT is not set")

    if api_key is None:
        raise ValueError("E2E_API_KEY is not set")

    if team is None:
        raise ValueError("E2E_TEAM is not set")

    return ConfigValues(server=server, api_key=api_key, team_slug=team)


@pytest.fixture
def local_dataset(
    new_dataset: E2EDataset,  # noqa: F811
) -> Generator[E2EDataset, None, None]:
    with tempfile.TemporaryDirectory() as temp_directory:
        new_dataset.directory = temp_directory
        yield new_dataset


# --- Readonly Video Test Fixtures ---

# Storage configuration for readonly video tests
E2E_STORAGE_NAME = environ.get("E2E_STORAGE_NAME", "darwin-e2e-data")
SOURCE_VIDEOS_PREFIX = "darwin-py/source-videos"
ARTIFACTS_PREFIX = "darwin-py/tmp-video-artifacts"


@pytest.fixture(scope="session")
def s3_client():
    """
    Get boto3 S3 client for readonly video tests.

    This fixture is session-scoped to reuse the client across tests.
    """
    if boto3 is None:
        pytest.skip(
            "boto3 not installed - install with: pip install darwin-py[storage_aws]"
        )
    region = environ.get("AWS_REGION", "eu-west-1")
    return boto3.client("s3", region_name=region)


@pytest.fixture(scope="session")
def e2e_video_storage(config_values: ConfigValues):
    """
    Get the external storage configuration for E2E video tests.

    Returns the ObjectStore configuration from Darwin for the storage
    specified by E2E_STORAGE_NAME environment variable.
    """

    client = Client.from_api_key(api_key=config_values.api_key)

    try:
        connections = client.list_external_storage_connections(config_values.team_slug)
    except Exception as e:
        pytest.fail(f"Failed to list external storage connections: {e}")

    storage = next((s for s in connections if s.name == E2E_STORAGE_NAME), None)
    if storage is None:
        available = [s.name for s in connections]
        pytest.fail(
            f"Storage '{E2E_STORAGE_NAME}' not found in team. Available: {available}"
        )

    return storage


@pytest.fixture
def artifacts_storage(e2e_video_storage):
    """
    Create a modified ObjectStore with custom prefix for video artifacts.

    This ensures artifacts are uploaded to darwin-py/tmp-video-artifacts/
    which has lifecycle expiration rules applied in S3.
    """

    return ObjectStore(
        name=e2e_video_storage.name,
        prefix=ARTIFACTS_PREFIX,
        readonly=e2e_video_storage.readonly,
        provider=e2e_video_storage.provider,
        default=e2e_video_storage.default,
        bucket=e2e_video_storage.bucket,
        region=e2e_video_storage.region,
    )
