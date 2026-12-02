"""Relative $refs: a spec names the files beside it, wherever it is loaded
from and whatever $id it is given."""

import sys
from pathlib import Path

import pytest
from referencing import Registry
from referencing.exceptions import NoSuchResource
from ruamel.yaml import YAML

from jsmn_tools import cli
from jsmn_tools.plugin.loader import Loader, absolute_refs, retriever
from jsmn_tools.plugin.zephyr import load_zephyr_resource
from jsmn_tools.walk import inline_refs

yaml = YAML(typ="safe")

# A spec whose $id says nothing about a directory, as a module's does.
API = """\
openapi: "3.1.0"
info: {title: api, version: "1"}
paths:
  /port:
    get:
      description: {$ref: ./docs/port.md}
      responses:
        "200":
          description: ok
          content:
            application/json:
              example: {$ref: ./docs/port.example.yaml}
              schema: {$ref: "#/components/schemas/port"}
components:
  schemas:
    port:
      type: object
      description: {$ref: ../shared/port.md}
      x-jsmn-type: port
      required: [label, kind]
      properties:
        label: {$ref: "./types.yaml#/components/schemas/label"}
        kind: {$ref: "./undeclared.yaml#/components/schemas/kind"}
        whole: {$ref: ./count.schema.yaml}
      default: {$ref: "./types.yaml#/not/a/ref"}
"""
TYPES = """\
openapi: "3.1.0"
info: {title: types, version: "1"}
components:
  schemas:
    label: {type: string, maxLength: 15}
"""
UNDECLARED = """\
openapi: "3.1.0"
info: {title: undeclared, version: "1"}
components:
  schemas:
    kind: {$ref: "./deeper.yaml#/components/schemas/kind"}
"""
DEEPER = """\
openapi: "3.1.0"
info: {title: deeper, version: "1"}
components:
  schemas:
    kind: {type: integer, format: uint8}
"""


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    specs = tmp_path / "module" / "specs"
    (specs / "docs").mkdir(parents=True)
    (tmp_path / "module" / "shared").mkdir()
    (specs / "api.yaml").write_text(API)
    (specs / "types.yaml").write_text(TYPES)
    (specs / "undeclared.yaml").write_text(UNDECLARED)
    (specs / "deeper.yaml").write_text(DEEPER)
    (specs / "count.schema.yaml").write_text("type: integer\nformat: uint16\n")
    (specs / "docs" / "port.md").write_text("Reads **the** port.\n")
    (specs / "docs" / "port.example.yaml").write_text("label: cam\nkind: 2\n")
    (tmp_path / "module" / "shared" / "port.md").write_text("One port.\n")
    return specs


def _load(loader: Loader, specs: Path) -> list:
    return [
        load_zephyr_resource(loader, specs / "api.yaml", "m", "api", 1),
        load_zephyr_resource(loader, specs / "types.yaml", "m", "types", 1),
    ]


def test_origins(tree: Path) -> None:
    loader = Loader()
    _load(loader, tree)
    plain = loader.load_resource(tree / "deeper.yaml")
    assert loader.origins == {
        "zephyr://m/api/v1": tree / "api.yaml",
        "zephyr://m/types/v1": tree / "types.yaml",
        plain.contents["$id"]: tree / "deeper.yaml",
    }


def test_absolute_refs(tree: Path) -> None:
    loader = Loader()
    (api, types) = absolute_refs(_load(loader, tree), loader.origins)
    assert types.contents == yaml.load(TYPES) | {"$id": "zephyr://m/types/v1"}
    port = api.contents["components"]["schemas"]["port"]
    props = port["properties"]
    # a file that was loaded: its $id, so the two stay one document
    assert props["label"]["$ref"] == (
        "zephyr://m/types/v1#/components/schemas/label"
    )
    # a file nothing declared: where it is, for retrieve
    undeclared = (tree / "undeclared.yaml").as_uri()
    assert props["kind"]["$ref"] == f"{undeclared}#/components/schemas/kind"
    assert props["whole"]["$ref"] == (tree / "count.schema.yaml").as_uri()
    # a description is a schema keyword to the draft, so it is rebased too
    shared = tree.parent / "shared" / "port.md"
    assert port["description"]["$ref"] == shared.as_uri()
    # data is not a reference: left as written, and nothing is read
    assert port["default"] == {"$ref": "./types.yaml#/not/a/ref"}
    get = api.contents["paths"]["/port"]["get"]
    assert get["description"] == {"$ref": "./docs/port.md"}
    media = get["responses"]["200"]["content"]["application/json"]
    assert media["example"] == {"$ref": "./docs/port.example.yaml"}
    assert loader.recorder.inputs == [tree / "api.yaml", tree / "types.yaml"]


def test_absolute_refs_leaves_what_has_no_origin(tree: Path) -> None:
    """A Resource a plugin built by hand has no file to resolve from."""
    theirs = Loader().load_resource(tree / "api.yaml")
    assert absolute_refs([theirs], {}) == [theirs]


def test_inline_refs() -> None:
    spec = {
        "description": {"$ref": "./a.md"},
        "x-data": [{"$ref": "../b.yaml", "ignored": 1}],
        "schema": {"$ref": "./types.yaml#/x"},
        "local": {"$ref": "#/y"},
        "remote": {"$ref": "https://example.com/z"},
    }
    seen: list[str] = []

    def read(raw: str) -> dict:
        seen.append(raw)
        # what is read is not looked into
        return {"$ref": "./nested.md"}

    assert inline_refs(spec, read) == {
        "description": {"$ref": "./nested.md"},
        "x-data": [{"$ref": "./nested.md"}],
        "schema": {"$ref": "./types.yaml#/x"},
        "local": {"$ref": "#/y"},
        "remote": {"$ref": "https://example.com/z"},
    }
    assert seen == ["./a.md", "../b.yaml"]


def test_retrieve(tree: Path) -> None:
    loader = Loader()
    retrieve = retriever(loader)
    resources = absolute_refs(_load(loader, tree), loader.origins)
    registry = resources @ Registry(retrieve=retrieve)
    resolver = registry.resolver("zephyr://m/api/v1")
    port = resolver.lookup("#/components/schemas/port")
    kind = port.resolver.lookup(port.contents["properties"]["kind"]["$ref"])
    # the retrieved file's own relative ref was rebased, and is followed too
    deeper = kind.resolver.lookup(kind.contents["$ref"])
    assert deeper.contents == {"type": "integer", "format": "uint8"}
    whole = port.resolver.lookup(port.contents["properties"]["whole"]["$ref"])
    assert whole.contents["format"] == "uint16"
    assert tree / "undeclared.yaml" in loader.recorder.inputs
    assert tree / "deeper.yaml" in loader.recorder.inputs

    with pytest.raises(NoSuchResource):
        retrieve("zephyr://m/nothing/v1")
    with pytest.raises(NoSuchResource):
        retrieve((tree / "nothing.yaml").as_uri())


PLUGIN = """\
from pathlib import Path
from jsmn_tools.plugin.zephyr import load_zephyr_resource
HERE = Path(__file__).parent
def collect(loader):
    return [
        load_zephyr_resource(loader, HERE / "api.yaml", "m", "api", 1),
        load_zephyr_resource(loader, HERE / "types.yaml", "m", "types", 1),
    ]
"""


def test_cli_generate_follows_undeclared_files(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tree / ".jsmn-tools.py").write_text(PLUGIN)
    out = tmp_path / "gen"
    dep = tmp_path / "gen.d"
    argv = ["jsmn", "generate", "--plugin", str(tree), "--name", "api"]
    argv += ["--out-dir", str(out), "--depfile", str(dep)]
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    header = (out / "api.h").read_text()
    assert "char label[16];" in header
    assert "uint8_t kind;" in header
    assert "struct optional__u16 whole;" in header
    inputs = dep.read_text()
    for name in ("undeclared.yaml", "deeper.yaml", "count.schema.yaml"):
        assert str(tree / name) in inputs
    # prose is not an input of the firmware
    assert "port.md" not in inputs
    assert "port.example.yaml" not in inputs


def test_cli_bundle_inlines(
    tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tree / ".jsmn-tools.py").write_text(PLUGIN)
    out = tmp_path / "elsewhere"
    argv = ["jsmn", "bundle", "--plugin", str(tree), "--out-dir", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    text = (out / "openapi.yaml").read_text()
    assert "./" not in text.replace("./undeclared.yaml", "").replace(
        "./types.yaml#/not/a/ref", ""
    )
    assert str(tree) not in text
    doc = yaml.load(text)
    assert (
        doc["paths"]["/port"]["get"]["description"] == "Reads **the** port.\n"
    )
    port = doc["components"]["schemas"]["port"]
    assert port["description"] == "One port.\n"
    assert port["properties"]["whole"] == {
        "type": "integer",
        "format": "uint16",
    }
    media = doc["paths"]["/port"]["get"]["responses"]["200"]["content"]
    assert media["application/json"]["example"] == {"label": "cam", "kind": 2}
    assert port["properties"]["label"]["$ref"] == "#/components/schemas/label"
    assert doc["components"]["schemas"]["label"]["maxLength"] == 15
    # the undeclared spec is not joined, as before: collapsed and reported
    assert port["properties"]["kind"]["$ref"] == "#/components/schemas/kind"
    assert capsys.readouterr().err.splitlines() == [
        "warning: dangling $ref: openapi.yaml#/components/schemas/port"
        "/properties/kind: #/components/schemas/kind",
    ]


def test_cli_bundle_missing_file(
    tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tree / "docs" / "port.example.yaml").unlink()
    argv = ["jsmn", "bundle", str(tree / "api.yaml")]
    argv += ["--out-dir", str(tmp_path / "out")]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith(
        f"error: {tree / 'api.yaml'}: $ref ./docs/port.example"
    )
    assert not (tmp_path / "out").exists()
