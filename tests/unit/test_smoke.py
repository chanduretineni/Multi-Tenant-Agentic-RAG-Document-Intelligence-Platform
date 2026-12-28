import pytest

pytestmark = pytest.mark.unit


def test_app_package_imports() -> None:
    import app

    assert app.__name__ == "app"
