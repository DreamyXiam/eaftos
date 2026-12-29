#!/usr/bin/env python3
"""Export or import VS Code / VSCodium profile settings.

Requirements
  Python 3.7 or later, standard library only (no pip install)
  `code` or `codium` on PATH
  vs-sync.ini next to this script (export only)

Usage
  python vs-sync.py <import|export|i|e> [profile] [-k] [-s] [-e] [-x] [--code|--codium]

  profile              profile name in the editor, default "eaftos", "Default" is the built-in one
  -k, --keybinds       handle keybindings.json
  -s, --settings       handle settings.json
  -e, --extensions     handle extensions
  -x, --no-extensions  same as -ks, cannot be used with -e
  --code, --codium     select the editor, needed only when both are installed

  Without -k, -s, -e or -x, everything is handled, snippets included.

Extensions
  Export writes only the enabled extensions.
  Import installs the listed extensions and disables all others in that profile. Nothing is uninstalled.
  Close the editor first. A copy of the state database is saved as state.vscdb.<time>.bak.

Sharing
  A profile that shares a file with Default exports Default's file.
  Import leaves shared files and shared disabled states unchanged.

Safety
  Import keeps each changed file as <name>.<time>.bak and stops if the backup has invalid JSON.

Examples
  python vs-sync.py export                      everything from profile "eaftos"
  python vs-sync.py export "Python" -ks         keybindings and settings only
  python vs-sync.py import Default -x           import without extensions
  python vs-sync.py i eaftos -e --codium        extensions only, into VSCodium
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKUP = ROOT / "vs-settings"
INI = ROOT / "vs-sync.ini"
DISABLED_KEY = "extensionsIdentifiers/disabled"
INI_HELP = """Export stopped, missing {ini} or its [blacklist] section.
Create that file, one phrase per line, without quotes:

[blacklist]
x-api-key
token
secret

[whitelist]
editor.tokenColorCustomizations

- Exported lines containing a blacklist phrase are removed, case is ignored
- A whitelist phrase keeps the line even when the blacklist matches, this section is optional
- Lines that start with ; or # are comments"""


# ====================================================================================================
# Arguments
# ====================================================================================================
def parse_args():
    """Return the arguments, with -x expanded to -k and -s."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        usage=argparse.SUPPRESS,
    )
    parser.add_argument("mode", choices=["import", "export", "i", "e"], help=argparse.SUPPRESS)
    parser.add_argument("profile", nargs="?", default="eaftos", help=argparse.SUPPRESS)
    for short, long in (("-k", "--keybinds"), ("-s", "--settings"), ("-e", "--extensions"), ("-x", "--no-extensions")):
        parser.add_argument(short, long, action="store_true", help=argparse.SUPPRESS)
    editor = parser.add_mutually_exclusive_group()
    editor.add_argument("--code", dest="cli", action="store_const", const="code", help=argparse.SUPPRESS)
    editor.add_argument("--codium", dest="cli", action="store_const", const="codium", help=argparse.SUPPRESS)
    args = parser.parse_intermixed_args()
    if args.no_extensions:
        if args.extensions:
            parser.error("-x cannot be used with -e")
        args.keybinds = args.settings = True
    args.mode = "import" if args.mode in ("i", "import") else "export"
    return args


# ====================================================================================================
# Editor and profile
# ====================================================================================================
def find_editor(cli):
    """Return the selected or the only installed editor command."""
    found = [name for name in ([cli] if cli else ["code", "codium"]) if shutil.which(name)]
    if len(found) != 1:
        sys.exit(f"Found {len(found)} of {cli or 'code/codium'}, check PATH or pass --code or --codium")
    return found[0]


def find_profile(user_dir, app, name):
    """Return the profile folder and the items it shares with Default."""
    if name == "Default":
        return user_dir, set()
    storage = user_dir / "globalStorage" / "storage.json"
    data = json.loads(storage.read_text(encoding="utf-8-sig")) if storage.exists() else {}
    for profile in data.get("userDataProfiles", []):
        if profile["name"] == name:
            shared = {key for key, value in profile.get("useDefaultFlags", {}).items() if value}
            return user_dir / "profiles" / profile["location"], shared
    sys.exit(f"No profile '{name}' in {app}, create it in the editor first")


# ====================================================================================================
# Settings (-s) and keybindings (-k): line filter and JSON check
# ====================================================================================================
def read_rules():
    """Return the blacklist and whitelist from the ini file."""
    rules = {"[blacklist]": [], "[whitelist]": []}
    section = None
    for line in INI.read_text(encoding="utf-8-sig").split("\n") if INI.exists() else []:
        line = line.strip()
        if line.startswith("["):
            section = line
        elif line and line[0] not in ";#" and section in rules:
            rules[section].append(line)
    if not rules["[blacklist]"]:
        sys.exit(INI_HELP.format(ini=INI))
    return rules["[blacklist]"], rules["[whitelist]"]


def strip_lines(name, text, blacklist, whitelist):
    """Drop blacklisted lines, red is removed and green is whitelisted."""
    kept, removed, allowed_hits = [], 0, 0
    for number, line in enumerate(text.split("\n"), 1):
        rule = next((phrase for phrase in blacklist if phrase.lower() in line.lower()), None)
        if rule is None:
            kept.append(line)
            continue
        allowed = next((phrase for phrase in whitelist if phrase.lower() in line.lower()), None)
        color, why = (31, "Removed") if allowed is None else (32, f'Kept (allowed by "{allowed}")')
        removed += allowed is None
        allowed_hits += allowed is not None
        print(f'\033[{color}m{why} {name}:{number}, rule "{rule}":\033[0m {line}', file=sys.stderr)
        if allowed is not None:
            kept.append(line)
    return "\n".join(kept), removed, allowed_hits


def check_json(name, text):
    """Report invalid JSON, comments and trailing commas are allowed."""
    # strings match first, so their contents are never changed
    string = r'("(?:\\.|[^"\\\n])*")'
    # removed comments keep their newlines, so line numbers stay correct
    text = re.sub(string + r"|//[^\n]*|/\*.*?\*/", lambda m: m[1] or "\n" * m[0].count("\n"), text, flags=re.S)
    text = re.sub(string + r"|,(?=\s*[}\]])", lambda m: m[1] or "", text)
    try:
        json.loads(text or "{}")
    except json.JSONDecodeError as error:
        print(f"\033[31mInvalid JSON {name}:{error.lineno}:\033[0m {error.msg}", file=sys.stderr)
        return False
    return True


# ====================================================================================================
# Extensions (-e)
# ====================================================================================================
def read_disabled(state):
    """Return the disabled extension entries of a state database."""
    if not state.exists():
        return []
    database = sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)
    row = database.execute("select value from ItemTable where key = ?", (DISABLED_KEY,)).fetchone()
    database.close()
    return json.loads(row[0]) if row else []


def keep_copy(path):
    """Copy a file to a time stamped .bak before it changes."""
    shutil.copy2(path, path.with_name(f"{path.name}.{datetime.now():%Y%m%d-%H%M%S-%f}.bak"))


def list_extensions(cli, profile):
    """Return the extension ids installed in a profile."""
    profile_args = [] if profile == "Default" else ["--profile", profile]
    output = subprocess.run(
        [shutil.which(cli), *profile_args, "--list-extensions"],
        capture_output=True,
        check=False,
        text=True,
    )
    if output.returncode:
        sys.exit(f"{cli} --list-extensions failed for profile '{profile}':\n{output.stderr.strip()}")
    return output.stdout.split()


def editor_running(app):
    """Return True if the editor process is running."""
    if os.name == "nt":
        command = ["tasklist", "/FI", f"IMAGENAME eq {app}.exe", "/NH"]
        output = subprocess.run(command, capture_output=True, check=True, text=True).stdout
        return f"{app}.exe".lower() in output.lower()
    if not shutil.which("pgrep"):
        sys.exit("pgrep not found, cannot check for a running editor, use -x")
    name = "codium" if app == "VSCodium" else "code"
    return subprocess.run(["pgrep", "-x", name], capture_output=True, check=False).returncode == 0


def install_extensions(cli, profile, listed, state):
    """Install the listed extensions and disable all others."""
    profile_args = [] if profile == "Default" else ["--profile", profile]
    for name in listed:
        command = [shutil.which(cli), *profile_args, "--install-extension", name]
        if subprocess.run(command, check=False, stdin=subprocess.DEVNULL).returncode:
            print(f"Skipped {name}", file=sys.stderr)
    if state is None:
        print(f"Kept Default's disabled extensions, profile '{profile}' shares them", file=sys.stderr)
        return
    if not state.exists():
        print(f"No {state}, open the profile once and import again", file=sys.stderr)
        return

    # disable installed extensions that are not listed, keep other disabled entries
    wanted = {name.lower() for name in listed}
    disabled = {item["id"].lower(): item for item in read_disabled(state) if item["id"].lower() not in wanted}
    for name in list_extensions(cli, profile):
        if name.lower() not in wanted:
            disabled.setdefault(name.lower(), {"id": name.lower()})
    keep_copy(state)
    database = sqlite3.connect(str(state))
    with database:
        value = json.dumps(list(disabled.values()), separators=(",", ":"))
        database.execute("insert or replace into ItemTable (key, value) values (?, ?)", (DISABLED_KEY, value))
    database.close()


# ====================================================================================================
# Export
# ====================================================================================================
def collect_files(items, item_dir):
    """Return the text of every file in the selected items, keyed by backup path."""
    outputs = {}
    for item in items:
        source = item_dir(Path(item).stem) / item
        files = sorted(source.rglob("*")) if source.is_dir() else [source]
        for file in files:
            if file.is_file() and file.suffix in (".json", ".code-snippets"):
                name = (Path(item) / file.relative_to(source)).as_posix()
                outputs[name] = file.read_text(encoding="utf-8-sig")
    return outputs


def write_backup(items, outputs, rules):
    """Filter, check and write the files, return the counts for the report."""
    # selected items are replaced, so nothing stale is left
    BACKUP.mkdir(exist_ok=True)
    for item in items:
        if (BACKUP / item).is_dir():
            shutil.rmtree(BACKUP / item)
        elif (BACKUP / item).exists():
            (BACKUP / item).unlink()
    totals = {"removed": 0, "allowed": 0, "checked": 0, "extensions": 0, "invalid": []}
    for name, text in outputs.items():
        text, removed, allowed = strip_lines(name, text, *rules)
        totals["removed"] += removed
        totals["allowed"] += allowed
        if name == "extensions.txt":
            totals["extensions"] = len(text.split())
        else:
            totals["checked"] += 1
            if not check_json(name, text):
                totals["invalid"].append(name)
        (BACKUP / name).parent.mkdir(parents=True, exist_ok=True)
        with open(BACKUP / name, "w", encoding="utf-8", newline="\n") as output_file:
            output_file.write(text)
    return totals


def print_report(names, totals, skipped):
    """Print what was filtered, exported and validated."""
    print("\nExport report")
    print(f"  Blacklist hits (removed): {totals['removed']}")
    print(f"  Whitelist hits (kept):    {totals['allowed']}")
    print("  Exported:")
    for name in names:
        if name == "extensions.txt":
            print(f"    {name} ({totals['extensions']} extensions, {skipped} disabled skipped)")
        else:
            print(f"    {name}")
    if totals["invalid"]:
        print(f"  \033[31mJSON validation: FAILED for {', '.join(totals['invalid'])}\033[0m")
    else:
        print(f"  \033[32mJSON validation: passed ({totals['checked']} files)\033[0m")


def export(cli, profile, items, extensions, item_dir):
    """Write the filtered files and enabled extensions to the backup."""
    rules = read_rules()

    # list first, so a failed command leaves the backup untouched
    enabled, skipped = None, 0
    if extensions:
        installed = list_extensions(cli, profile)
        state = item_dir("globalState") / "globalStorage" / "state.vscdb"
        disabled = {item["id"].lower() for item in read_disabled(state)}
        enabled = [name for name in installed if name.lower() not in disabled]
        skipped = len(installed) - len(enabled)

    # filter in memory, so unfiltered text never reaches the backup
    outputs = collect_files(items, item_dir)
    if enabled is not None:
        outputs["extensions.txt"] = "".join(f"{name}\n" for name in enabled)
    totals = write_backup(items, outputs, rules)
    print_report(outputs, totals, skipped)
    if totals["invalid"]:
        sys.exit("Export wrote invalid JSON, fix it before you commit the backup")


# ====================================================================================================
# Main: select items, then export or import
# ====================================================================================================
def read_listed():
    """Return the extension ids of the backup."""
    listing = BACKUP / "extensions.txt"
    names = listing.read_text(encoding="utf-8-sig").split() if listing.exists() else []
    # ids reach a shell script on Windows, so only plain ids are accepted
    return [name for name in names if re.fullmatch(r"[\w-]+\.[\w.-]+", name)]


def check_backup(items):
    """Stop before any change if a backup file is invalid JSON."""
    outputs = collect_files(items, lambda _: BACKUP)
    # a list, so every bad file is reported
    results = [check_json(name, text) for name, text in outputs.items()]
    if not all(results):
        sys.exit("Import stopped, the backup has invalid JSON")


def copy_file(source, target):
    """Copy a file, the old content is kept when it differs."""
    if target.exists() and target.read_bytes() != source.read_bytes():
        keep_copy(target)
    shutil.copy(source, target)


def copy_item(item, directory):
    """Copy one backup file or folder into the editor folder."""
    source = BACKUP / item
    if source.is_dir():
        (directory / item).mkdir(parents=True, exist_ok=True)
        for file in filter(Path.is_file, source.rglob("*")):
            target = directory / item / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            copy_file(file, target)
    elif source.exists():
        directory.mkdir(parents=True, exist_ok=True)
        copy_file(source, directory / item)


def select_items(args):
    """Return the files to handle and whether extensions are included."""
    everything = not (args.keybinds or args.settings or args.extensions)
    selected = (
        ("settings.json", args.settings),
        ("keybindings.json", args.keybinds),
        ("snippets", False),
    )
    return [item for item, flag in selected if flag or everything], args.extensions or everything


def main():
    """Select the items, then export or import."""
    if sys.version_info < (3, 7):
        sys.exit("Python 3.7 or later is required")
    args = parse_args()
    # enables color in Windows consoles, and never fail on unprintable characters
    os.system("")
    sys.stderr.reconfigure(errors="replace")

    cli = find_editor(args.cli)
    app = "VSCodium" if cli == "codium" else "Code"
    config = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    user_dir = Path(config) / app / "User"
    # a wrong folder would empty the backup on export
    if not user_dir.is_dir():
        sys.exit(f"No folder {user_dir}, open {app} once, portable installs and macOS are not supported")
    folder, shared = find_profile(user_dir, app, args.profile)

    def item_dir(flag):
        return user_dir if flag in shared else folder

    items, extensions = select_items(args)

    if args.mode == "export":
        export(cli, args.profile, items, extensions, item_dir)
    else:
        listed = read_listed() if extensions else []
        if listed and editor_running(app):
            sys.exit(f"Close {app} before importing extensions, or use -x")
        check_backup(items)
        for item in items:
            directory = item_dir(Path(item).stem)
            if folder != user_dir and directory == user_dir:
                print(f"Kept Default's {item}, profile '{args.profile}' shares it", file=sys.stderr)
            else:
                copy_item(item, directory)
        if listed:
            shares_state = folder != user_dir and "globalState" in shared
            state = None if shares_state else folder / "globalStorage" / "state.vscdb"
            install_extensions(cli, args.profile, listed, state)
    print(f"{args.mode} complete: {app} profile '{args.profile}'")


if __name__ == "__main__":
    main()
