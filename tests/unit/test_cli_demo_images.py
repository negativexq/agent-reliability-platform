"""`demo-release-setup` and the images that its versions are bound to."""

import json
from pathlib import Path
from typing import Any

import pytest
from agentrel_cli import demo
from agentrel_cli import main as cli
from typer.testing import CliRunner

OLD, NEW = "sha256:" + "0" * 64, "sha256:" + "1" * 64


class FakeApi:
    def __init__(self, **registered: dict[str, Any]) -> None:
        self.posted: list[str] = []
        self.versions = [
            {"id": v, "version": v, "artifact": artifact}
            for v, artifact in ((k.lstrip("v").replace("_", "."), a) for k, a in registered.items())
        ]

    def agent(self, _slug: str) -> dict[str, Any]:
        return {"id": "a", "versions": self.versions}

    def get(self, _path: str) -> list[dict[str, Any]]:
        return []

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.posted.append(body.get("version") or path)
        return {"id": "new"}


@pytest.fixture
def docker(tmp_path: Path):
    """A Docker command whose engine has these images."""

    def with_images(*ids: str, fails: str = "") -> str:
        info = {"Id": NEW, "Config": {"Labels": {"org.agentrel.version": "VERSION"}}}
        script = tmp_path / "docker"
        script.write_text(
            "#!/bin/sh\n"
            + (f"echo '{fails}' >&2; exit 1\n" if fails else "")
            + f"""if [ "$2" = ls ]; then printf '%s\\n' {" ".join(ids)}; exit; fi\n"""
            + f"""echo '{json.dumps(info)}' | sed "s/VERSION/${{5##*:}}/"\n"""
        )
        script.chmod(0o755)
        return str(script)

    return with_images


def setup(api: FakeApi, docker: str) -> dict[str, Any]:
    return demo.setup_release(api, Path("."), "http://a", "http://b", log=lambda *_: None, docker=docker)


def test_versions_whose_images_are_there_are_kept(docker):
    api = FakeApi(v5_0_0={"image_id": OLD}, v5_1_0={"image_id": NEW})
    assert setup(api, docker(NEW, OLD))["versions"] == {"5.0.0": "5.0.0", "5.1.0": "5.1.0", "5.1.1": "new"}
    assert api.posted[0] == "5.1.1" and "5.0.0" not in api.posted


def test_an_empty_database_needs_no_old_image(docker):
    api = FakeApi()
    setup(api, docker())
    assert api.posted[:3] == ["5.0.0", "5.1.0", "5.1.1"]


@pytest.mark.parametrize("artifact", [{"image_id": OLD}, {}])  # built again, or registered without an image
def test_a_version_without_its_image_stops_it_before_anything_is_made(docker, artifact):
    api = FakeApi(v5_0_0=artifact, v5_1_0={"image_id": NEW}, v4_3_0={})  # 4.3.0 has no image, and needs none
    with pytest.raises(demo.ImageError, match=r"^5\.0\.0: registered with images that this Docker engine"):
        setup(api, docker(NEW))
    assert api.posted == []


def test_an_engine_that_does_not_answer_has_not_lost_an_image(docker):
    down = docker(fails="cannot connect to the Docker daemon")
    with pytest.raises(demo.ImageError, match="cannot connect to the Docker daemon") as said:
        setup(FakeApi(v5_0_0={"image_id": OLD}), down)
    assert "no longer has" not in str(said.value)
    with pytest.raises(demo.ImageError, match="cannot connect to the Docker daemon"):
        demo.inspect_image("some/image:1", down)


def test_the_command_says_it_and_fails(monkeypatch):
    api = FakeApi(v5_0_0={"image_id": OLD})
    monkeypatch.setattr(cli.Api, "connect", staticmethod(lambda url, key: api))
    monkeypatch.setattr(demo, "local_images", lambda docker: {NEW})
    res = CliRunner().invoke(cli.app, ["--api-key", "k", "demo-release-setup"])
    assert res.exit_code != 0 and "release demo ready" not in res.output
    assert "docs/guides/deployments.md" in res.output
    heading = "When the images were built again"
    assert heading in res.output
    assert f"### {heading}" in (Path(__file__).parents[2] / "docs/guides/deployments.md").read_text()
