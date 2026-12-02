## Plugin

A Jsmn Tools Plugin is a Python module loaded via `jsmn render --plugin PATH`
(or `--plugin DIR` where `DIR` contains a `.jsmn-tools.py`). It extends the
renderer past what command-line arguments can express: programmatic spec
discovery and custom Jinja filters and globals. The CLI calls up to two
top-level hooks, each at a specific point in the render pipeline, and
passes each the run's `Loader`.

### collect(loader)

Jsmn Tools leverages the
[`referencing`](https://referencing.readthedocs.io/en/stable/) library
for intra-doc `$ref` resolution, and exposes this interface directly
to the plugin layer. Plugin authors contribute to the specification
[`Registry`](https://referencing.readthedocs.io/en/stable/api/#referencing.Registry)
via the `collect` hook by returning a list of
[`Resource`](https://referencing.readthedocs.io/en/stable/api/#referencing.Resource)
objects. Anything returned here is **merged** with specs passed on the
command line, not replaced by them.

Typical uses:

- Glob a directory of specs
- Fetch specs from a URL or artifact registry
- Generate specs inline from code

```python
from pathlib import Path

HERE = Path(__file__).parent

def collect(loader):
    return [loader.load_resource(p) for p in sorted((HERE / "specs").glob("*.yaml"))]
```

`jsmn bundle` joins the same resources: the specs on the command line,
then whatever `collect` returns. A plugin needs no hook of its own for it.
The first spec's `info` becomes the joined document's, so the order of
`collect` decides it.

### jinja(loader)

The (optional) `jinja` hook lets plugin authors extend the Jinja
`Environment` with custom filters, tests, and globals — so templates
have the full capabilities expected of a normal Jinja environment.

```python
from jinja2 import Environment

def jinja(loader):
    e = Environment(
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    e.filters["banner"] = lambda s: f"<!-- {'=' * 8} {s} {'=' * 8} -->"
    e.tests["is_public_api"] = lambda d: d.ctype.name.startswith("pub_")
    e.globals["project_name"] = loader.config.get("project_name", "untitled")
    return e
```

### The Loader and the Recorder

Every hook receives the same `jsmn_tools.plugin.Loader`, the one object a
run reads files through. It carries the plugin configuration, and before
it opens a file it records the path with the run's `Recorder`, so the CLI
can tell the build system what the run depended on. The recorder itself is
a pure spy: it never reads anything, it only collects paths and writes
them out as a depfile.

| Member | Purpose |
|--------|---------|
| `loader.config` | `dict[str, str]` assembled from `--env KEY=VALUE` flags. The escape hatch for parameterizing a plugin at invocation time — file paths, feature toggles, build metadata — without changing the plugin source. |
| `loader.read_text(path)` | Read a text file. What is in the file, nothing more. |
| `loader.read_yaml(path)` | Load a YAML document as plain data. |
| `loader.load_resource(path, *, id=None, prefix=None)` | Build a `Resource` from a spec: it is given `id` as its `$id`, or a `file://` `$id` is stamped when the spec has none, and `prefix` is applied. Where the spec was found is remembered. |
| `loader.origins` | `dict[str, Path]`: the file of every spec `load_resource` returned, by `$id`. |
| `loader.recorder.record(path)` | Note a file that something else read on your behalf (a library, a subprocess) so it still counts as an input. |
| `loader.recorder.inputs` | Everything recorded so far, absolute and sorted. |

`read_*` gives you the file's contents as they are. `load_*` gives you an
object built from the file, with the side effects that implies.

```console
$ jsmn render --plugin . --env project_name=sensor-kit --env build=release ...
```

Read through the loader rather than `open()` or `yaml.load()`: a file read
any other way is invisible to the depfile, and an edit to it will not
re-run the render.

### Files beside a spec

A spec can name a file by where the spec itself is:

```yaml
paths:
  /port:
    get:
      description: { $ref: ./docs/port.md }
      responses:
        "200":
          content:
            application/json:
              example: { $ref: ./docs/port.example.yaml }
              schema: { $ref: "./types.yaml#/components/schemas/port" }
```

The path is relative to the spec's file, not to its `$id` and not to the
working directory. This works for a spec loaded under a scheme of its own
(`zephyr://...`) because the loader remembers where it read each spec
(`loader.origins`). The CLI does the rest once every spec of the run is
loaded, and a plugin does nothing for it beyond loading its specs with
`load_resource` (or `load_zephyr_resource`).

The two kinds of command treat these refs differently, and neither
treatment lives in the loader. Code generation follows refs through a
registry, so it gives each relative ref an absolute target and loads
undeclared files when a ref is followed. `jsmn bundle` writes a document
that is read somewhere else, so it replaces a ref to a whole file with
what is in the file.

| Ref | `jsmn generate`, `render`, `types` | `jsmn bundle` |
|-----|-------------------------------------|---------------|
| `./file#/pointer` into a spec of the run | Becomes a ref to that spec's `$id`. | The same, and so a local `#/pointer` in the joined document. |
| `./file#/pointer` into a file nothing declared | The file is loaded when the ref is followed. It is an input in the depfile. Only what the ref points at is used: the file's own declarations are not generated. | Left as written, and reported as dangling. The file is not joined. |
| `./file`, a whole file, where a schema is expected | Loaded when followed, as above. | Replaced by what is in the file. |
| `./file`, a whole file, in `description`, `example` and other data | Left alone. Prose is not an input of the generated code, so editing it does not rebuild. | Replaced by what is in the file: data for `.yaml`, `.yml` and `.json`, text for anything else. |

A ref with a fragment inside data (`default`, `x-*`) is not a reference
and is never touched. A whole-file ref to a file that does not exist stops
`jsmn bundle` with an error.

A plugin that builds its own `Registry` gets the code generation
behaviour from two functions of `jsmn_tools.plugin.loader`:

```python
resources = absolute_refs(resources, loader.origins)
registry = resources @ Registry(retrieve=retriever(loader))
```

`absolute_refs` reads nothing: it is a pure rewrite of the refs from the
`$id`-to-file mapping it is given.

### Depfile

`jsmn render` and `jsmn generate` take `--depfile FILE` and write the
recorder's inputs as a Make-style dependency file (`outputs: inputs`), the
same thing `gcc -MD` emits. The CMake wrappers pass it to
`add_custom_command(DEPFILE)`, so after the first build a change to any
spec, plugin module, template, or other file read through the loader
re-runs only the render that read it. This needs CMake 3.20 or newer.

### Zephyr integration

Jsmn Tools provides helpers under `jsmn_tools.plugin.zephyr` for Zephyr
workspaces. They extend `loader.config` with the Kconfig symbols from the
build's `autoconf.h`, and discover schemas contributed by supporting
[west](https://docs.zephyrproject.org/latest/develop/west/index.html)
modules across the workspace. A plugin can then select schemas
programmatically based on build configuration, and reference schemas in a
multi-module project with a conventional syntax instead of hard coding paths.

A *module* plugin, the `.jsmn-tools.py` at the root of a west project,
only selects the schemas the module ships:

```python
from pathlib import Path
from jsmn_tools.plugin.zephyr import load_zephyr_resource

HERE = Path(__file__).parent

def collect(loader):
    specs = [load_zephyr_resource(loader, HERE / "schemas/common.yaml", "sdk", "common", 1)]
    if loader.config.get("CONFIG_SDK_AUTH") == "1":
        specs.append(load_zephyr_resource(loader, HERE / "schemas/auth.yaml", "sdk", "auth", 1))
    return specs
```

`load_zephyr_resource(loader, path, module, name, ver, prefix=None)` stamps
the spec with the `$id` `zephyr://<module>/<name>/v<ver>`, which is how other
schemas in the workspace `$ref` it.

An *application* plugin fans out over the workspace with
`ZephyrWorkspace`, which merges the build's Kconfig into `loader.config`
(when `build_dir` is set, as the CMake wrappers do), loads every module
plugin and calls it with the same loader:

```python
from jsmn_tools.plugin.zephyr import ZephyrWorkspace

def collect(loader):
    return ZephyrWorkspace(loader).resources()

def jinja(loader):
    return ZephyrWorkspace(loader).jinja()
```

`resources()` is every module's `collect()` and `jinja()` joins every
module's `jinja()` environment. An
application that ships its own schemas appends them to `resources()`.
