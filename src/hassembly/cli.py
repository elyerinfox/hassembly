"""hassembly: synth, diff, validate, test, context, ls, import."""

from __future__ import annotations

import argparse
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from pydantic.errors import PydanticUserError

from . import container, yamlio
from .core import INTERNAL, App, Drift, SynthError, Synthesized
from .hass import Client, HassError, Snapshot
from .importer import generate
from .parity import compare_files
from .validate import Finding, check_ids, device_ids, validate


class UsageError(Exception):
    pass


def _app(app_file: str) -> App:
    path = Path(app_file).resolve()
    if not path.is_file():
        raise UsageError(f"no app at {app_file}; pass --app path/to/app.py")
    App.current = None
    before, write_bytecode = set(sys.modules), sys.dont_write_bytecode
    sys.path.insert(0, str(path.parent))
    # No __pycache__ in the user's folders, and no stale one when a file changes twice within a second.
    sys.dont_write_bytecode = True
    try:
        runpy.run_path(str(path), run_name="__main__")
    except (ValueError, TypeError, AttributeError, PydanticUserError) as error:
        # The user's own line, not where inside the library the mistake was noticed.
        lines = [f for f in traceback.extract_tb(error.__traceback__)
                 if not f.filename.startswith((*INTERNAL, "<")) and Path(f.filename).is_relative_to(path.parent)]
        raise UsageError(f"{lines[-1].filename}:{lines[-1].lineno}: {error}" if lines else str(error)) from error
    finally:
        sys.path.remove(str(path.parent))
        sys.dont_write_bytecode = write_bytecode
        # Forget the app's own modules, so another app's `home` package is not mistaken for this one.
        for name in set(sys.modules) - before:
            if str(getattr(sys.modules[name], "__file__", None) or "").startswith(f"{path.parent}{os.sep}"):
                del sys.modules[name]
    if App.current is None or not App.current.automations:
        raise UsageError(f"{app_file} did not create an App with automations")
    return App.current


def _client() -> Client:
    url, token = os.environ.get("HASS_URL"), os.environ.get("HASS_TOKEN")
    if not url or not token:
        raise UsageError("set HASS_URL and HASS_TOKEN (a long-lived access token from your Home Assistant profile page)")
    return Client(url, token)


def synth(args: argparse.Namespace) -> int:
    items = _app(args.app).synth()
    root = Path(args.output)
    policy = Drift(args.on_drift) if args.on_drift else None
    if args.stdout:
        print(yamlio.dump([i.config for i in items]), end="")
    elif args.single_file:
        file = root / args.single_file
        written = yamlio.write_single(file, items, on_drift=policy)
        print(f"{file}: " + (f"{len(items)} automations" if written else "changed by something else, kept as it is"))
    else:
        result = yamlio.write_tree(root, items, on_drift=policy)
        print(f"{root}/: {len(items)} automations, one file each")
        for what, files in (("changed by something else, overwritten:", result.overwritten),
                            ("changed by something else, kept without the changes in Python:", result.kept),
                            ("removed", result.removed), ("not part of this app, left alone:", result.others)):
            for file in files:
                print(f"  {what} {file}")
    return 0


def diff(args: argparse.Namespace) -> int:
    ours = [i.config for i in _app(args.app).synth()]
    report = compare_files(yamlio.load(args.against), yamlio.loads(yamlio.dump(ours)), ordered=False)
    names = {str(c.get("id")): c.get("alias", "") for c in [*yamlio.load(args.against), *ours]}
    for title, ids in (("removed", report.missing), ("added", report.extra)):
        for id in ids:
            print(f"{title}: {id} ({names.get(id, '')})")
    for id, changes in report.changed.items():
        print(f"changed: {id} ({names.get(id, '')})")
        for change in changes:
            print(f"    {change}")
    if report.renamed:
        print("spelling only (Home Assistant makes the same renames on load): "
              + ", ".join(f"{k} x{n}" for k, n in report.renamed.items()))
    if report.identical:
        print(f"identical: {report.total} automations")
    return 0 if report.identical else 1


def check(args: argparse.Namespace) -> int:
    if args.yaml:
        items = [Synthesized(c, {}) for c in yamlio.load(args.yaml)]
    else:
        items = _app(args.app).synth()
    findings = check_ids(items, [c for path in args.beside for c in yamlio.load(path)])
    if args.offline or args.static:
        snapshot, basis = None, "without knowing your entities"
        if args.offline:
            snapshot = Snapshot.load(Path(args.context))
            age = (time.time() - snapshot.taken_at) / 86400
            basis = f"against a snapshot of Home Assistant {snapshot.version}, {age:.1f} days old"
        if args.container:
            with container.running(version=args.container) as (url, token, _), Client(url, token) as client:
                findings += validate(snapshot, items, client, empty=True)
            basis += f", and against an empty Home Assistant {args.container}"
        else:
            findings += validate(snapshot, items)
    else:
        if args.container:
            raise UsageError("--container goes with --offline or --static")
        with _client() as client:
            snapshot = Snapshot.fetch(client, device_ids(i.config for i in items))
            findings += validate(snapshot, items, client)
        basis = f"against Home Assistant {snapshot.version}"
    return _report(findings, args, f"{len(items)} automations checked {basis}")


def _report(findings: list[Finding], args: argparse.Namespace, summary: str) -> int:
    demoted = set(args.warn)
    levels = [("warning" if f.code in demoted else f.level, f) for f in findings]
    for level, finding in sorted(levels, key=lambda lf: lf[0]):
        print(str(finding).replace(f": {finding.level} [", f": {level} [", 1))
    errors, warnings = (sum(level == wanted for level, _ in levels) for wanted in ("error", "warning"))
    print(f"{summary}: {errors} errors, {warnings} warnings")
    return 1 if errors or (args.strict and warnings) else 0


def test(args: argparse.Namespace) -> int:
    try:
        from . import testing
    except ModuleNotFoundError as error:
        if error.name != "pytest":
            raise
        raise UsageError("tests need pytest: pip install pytest") from None
    items = _app(args.app).synth()
    app_folder = Path(args.app).resolve().parent
    folder = Path(args.tests) if args.tests else app_folder / "tests"
    if args.tests and not folder.is_dir():
        raise UsageError(f"no directory {folder}")
    command = [args.python] if args.python else ["docker", "run", "-i", "--rm", "--network", "none", "--entrypoint", "python3",
                                                 f"{container.IMAGE}:{args.version}"]
    write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        passed, findings = testing.run(items, folder, app_folder=app_folder, command=command, only=args.only)
    finally:
        sys.dont_write_bytecode = write_bytecode
    if args.only:
        print("only some tests were run, so what is untested was not checked")
        return 0 if passed else 1
    return max(_report(findings, args, f"{len(items)} automations checked for tests"), 0 if passed else 1)


def context(args: argparse.Namespace) -> int:
    configs = [i.config for i in _app(args.app).synth()] if args.used_only or Path(args.app).is_file() else []
    with _client() as client:
        snapshot = Snapshot.fetch(client, device_ids(configs))
    if args.used_only:
        snapshot = snapshot.only(configs)
    snapshot.save(Path(args.context))
    print(f"{args.context}: {len(snapshot.states)} entities, {len(snapshot.devices)} devices, Home Assistant {snapshot.version}")
    return 0


def ls(args: argparse.Namespace) -> int:
    for item in _app(args.app).synth():
        print(f"{item.filepath}\t{item.config['id']}\t{item.config.get('alias', '')}")
    return 0


def _prove(files: dict[str, str], configs: list[dict]) -> None:
    """Run the generated app in a clean process and insist it reproduces the source."""
    with tempfile.TemporaryDirectory() as temp:
        for name, text in files.items():
            yamlio.write(Path(temp) / name, text)
        run = subprocess.run([sys.executable, "-m", "hassembly.cli", "synth", "--stdout"], cwd=temp,
                             capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
    if run.returncode:
        raise UsageError(f"the generated code does not run (a hassembly bug):\n{run.stderr}")
    report = compare_files(configs, yamlio.loads(run.stdout), ordered=False)
    if not report.identical:
        raise UsageError(f"the generated code is not equivalent (a hassembly bug): {report}")


def migrate(args: argparse.Namespace) -> int:
    configs = yamlio.load(args.yaml)
    read = lambda path: json.loads(Path(path).read_text(encoding="utf-8")) if path else {}  # noqa: E731
    names = read(args.device_names)
    if Path(args.context).is_file():
        snapshot = Snapshot.load(Path(args.context))
        names = {**{id: snapshot.device_name(id) for id in snapshot.devices}, **names}
    result = generate(configs, package=args.package, groups=read(args.groups), device_names=names,
                      directory=args.directory)
    _prove(result.files, configs)
    root = Path(args.output)
    if existing := [f for f in result.files if (root / f).exists()]:
        if not args.force:
            raise UsageError(f"{root / existing[0]} exists; use --force to overwrite, or another -o")
    for name, text in result.files.items():
        yamlio.write(root / name, text)
    print(f"{root}: {len(configs)} automations in {len(result.files)} files, verified identical")
    for item in result.raw:
        print(f"  kept as raw config: {item}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hassembly", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name: str, run, help: str, *, app: bool = True) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help, description=help)
        sub.set_defaults(run=run)
        if app:
            sub.add_argument("--app", default="app.py", help="Python file that creates the App (default: app.py)")
        return sub

    def levels(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--warn", action="append", default=[], metavar="CODE", help="treat this error code as a warning")
        sub.add_argument("--strict", action="store_true", help="fail on warnings too")

    sub = command("synth", synth, "Write the YAML")
    sub.add_argument("-o", "--output", default="hass.out", help="directory the filepaths are relative to (default: hass.out)")
    sub.add_argument("--stdout", action="store_true", help="print instead of writing")
    sub.add_argument("--single-file", metavar="FILE", help="write all automations to this one file, ignoring their filepaths")
    sub.add_argument("--on-drift", choices=[d.value for d in Drift],
                     help="what to do with files something else changed since the last synth, instead of each automation's on_drift")
    sub = command("diff", diff, "Compare with existing YAML; exits 1 if anything differs")
    sub.add_argument("against", help="the automations.yaml, or directory of automations, to compare with")
    sub = command("validate", check, "Check against a live Home Assistant (HASS_URL, HASS_TOKEN); never changes it")
    sub.add_argument("--yaml", help="check this YAML file or directory instead of the app")
    how = sub.add_mutually_exclusive_group()
    how.add_argument("--offline", action="store_true", help="use the snapshot from `hassembly context`")
    how.add_argument("--static", action="store_true", help="only what needs no Home Assistant; entities are not checked")
    sub.add_argument("--container", nargs="?", const=container.VERSION, metavar="VERSION",
                     help="with --offline or --static: also apply the rules of an empty Home Assistant, started in Docker "
                          f"(default: {container.VERSION})")
    sub.add_argument("--beside", action="append", default=[], metavar="FILE",
                     help="other automations Home Assistant loads too; no id may be in both")
    sub.add_argument("--context", default="hass.context.json")
    levels(sub)
    sub = command("test", test, "Run the automations' tests in Home Assistant's own engine; exits 1 if one fails or an automation has none")
    sub.add_argument("--tests", metavar="DIR", help="directory with the test_*.py files (default: tests, next to the app)")
    sub.add_argument("-k", dest="only", metavar="EXPRESSION", help="run only tests whose name matches; untested automations are allowed")
    engine = sub.add_mutually_exclusive_group()
    engine.add_argument("--version", default=container.VERSION, help=f"Home Assistant to run in Docker (default: {container.VERSION})")
    engine.add_argument("--python", metavar="PATH", help="instead of Docker, use this Python, which has the homeassistant package")
    levels(sub)
    sub = command("context", context, "Save a snapshot of Home Assistant for offline validation")
    sub.add_argument("--context", default="hass.context.json")
    sub.add_argument("--used-only", action="store_true", help="leave out everything the app does not refer to, so it can be committed")
    command("ls", ls, "List each automation's filepath, id and alias")
    sub = command("import", migrate, "Generate Python from existing automations", app=False)
    sub.add_argument("yaml", help="automations.yaml, or a directory of automations")
    sub.add_argument("--directory", default="automations", help="directory for the generated filepaths (default: automations)")
    sub.add_argument("-o", "--output", default=".", help="where to write app.py and the package (default: here)")
    sub.add_argument("--package", default="home", help="name of the generated package (default: home)")
    sub.add_argument("--groups", help='JSON file: {"kitchen": ["automation id", ...], ...}, one folder per key')
    sub.add_argument("--device-names", help='JSON file: {"device id": "Name", ...}')
    sub.add_argument("--context", default="hass.context.json", help="snapshot to take device names from, if present")
    sub.add_argument("--force", action="store_true", help="overwrite existing files")

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (UsageError, HassError, SynthError, ValueError, yamlio.yaml.YAMLError, FileNotFoundError) as error:
        print(f"hassembly: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
