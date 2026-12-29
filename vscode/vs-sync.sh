#!/usr/bin/env bash
# Export or import user settings, keybindings, snippets and extensions for VS Code or VSCodium

if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
    echo "Run with: bash ${BASH_SOURCE[0]:-script.sh} <import|export>" >&2
    return 1
fi

set -euo pipefail

die() { echo "$*" >&2; exit 1; }
usage() { die "Usage: $0 <import|export|i|e> [profile] [--code|--codium]"; }

# Flags can be anywhere, the rest are the mode and an optional profile
cli=
args=()
for arg in "$@"; do
    case $arg in
        --code|--codium) cli=${arg#--} ;;
        -*) usage ;;
        *) args+=("$arg") ;;
    esac
done
if [[ ${#args[@]} -lt 1 || ${#args[@]} -gt 2 ]]; then usage; fi
case ${args[0]} in
    i|import) mode=import ;;
    e|export) mode=export ;;
    *) usage ;;
esac
profile=${args[1]:-eaftos}

# Use whichever editor is installed, a flag is needed only when both are
if [[ -z $cli ]]; then
    found=()
    for name in code codium; do
        if command -v "$name" > /dev/null; then found+=("$name"); fi
    done
    [[ ${#found[@]} == 1 ]] || die "Found ${#found[@]} of code/codium, pass --code or --codium"
    cli=${found[0]}
fi
app=Code
if [[ $cli == codium ]]; then app=VSCodium; fi

# Git-bash has APPDATA, Linux uses the XDG config folder
if [[ -n ${APPDATA:-} ]]; then
    config=$(cygpath -u "$APPDATA")
else
    config=${XDG_CONFIG_HOME:-$HOME/.config}
fi
user_dir="$config/$app/User"
root=$(dirname "$(realpath "$0")")
backup="$root/vs-settings"
ini="$root/vs-sync.ini"

# Find the profile folder and the items it shares with Default
location=
shared=
ext_args=()
if [[ $profile != Default ]]; then
    info=$(awk -F'"' -v want="$profile" '
        /"userDataProfiles":/ { on = 1 }
        !on { next }
        /"location":/ { if (hit) exit; loc = $4 }
        /"name":/ && $4 == want { hit = 1; print loc }
        hit && /"(settings|keybindings|snippets)": *true/ { print $2 }
        /^[[:space:]]*\]/ { exit }
    ' "$user_dir/globalStorage/storage.json")
    [[ -n $info ]] || die "No profile '$profile' in $app, create it in the editor first"
    location=$(head -n 1 <<< "$info")
    shared=$(tail -n +2 <<< "$info")
    ext_args=(--profile "$profile")
fi

# Folder holding an item, the profile's own unless it is shared with Default
item_dir() {
    if [[ -z $location ]] || grep -qx "${1%.json}" <<< "$shared"; then
        echo "$user_dir"
    else
        echo "$user_dir/profiles/$location"
    fi
}
items=(settings.json keybindings.json snippets)

# Import copies backup > editor and installs extensions, then stops
if [[ $mode == import ]]; then
    for item in "${items[@]}"; do
        dir=$(item_dir "$item")
        if [[ -n $location && $dir == "$user_dir" ]]; then
            echo "Kept Default's $item, profile '$profile' shares it" >&2
        elif [[ -e $backup/$item ]]; then
            mkdir -p "$dir"
            cp -r "$backup/$item" "$dir/"
        fi
    done
    # Strip CR from Windows output, skip ones the marketplace does not have
    if [[ -f $backup/extensions.txt ]]; then
        tr -d '\r' < "$backup/extensions.txt" | while read -r ext; do
            "$cli" "${ext_args[@]}" --install-extension "$ext" < /dev/null || echo "Skipped $ext" >&2
        done
    fi
    echo "import complete: $app profile '$profile'"
    exit
fi

# Fail before anything is written, so an unfiltered backup is never left behind
if ! grep -qs '^\[blacklist\]' "$ini"; then
    cat >&2 <<EOF
Export stopped, missing $ini or its [blacklist] section.
Create that file, one phrase per line, without quotes:

[blacklist]
x-api-key
token
secret

[whitelist]
editor.tokenColorCustomizations

- Exported lines containing a blacklist phrase are removed, case is ignored
- A whitelist phrase keeps the line even when the blacklist matches, this section is optional
- Lines that start with ; or # are comments, section names start at the beginning of the line
- Save as UTF-8 without BOM
EOF
    exit 1
fi
extensions=$("$cli" "${ext_args[@]}" --list-extensions | tr -d '\r')

# Export replaces each backup item, so nothing stale is left
mkdir -p "$backup"
for item in "${items[@]}"; do
    rm -rf "${backup:?}/$item"
    src="$(item_dir "$item")/$item"
    if [[ -e $src ]]; then cp -r "$src" "$backup/"; fi
done
echo "$extensions" > "$backup/extensions.txt"

# Strip blacklisted lines, red is removed and green is whitelisted
mapfile -d '' files < <(cd "$backup" && find . -type f -print0)
for file in "${files[@]}"; do
    awk -v name="${file#./}" '
        function hit(list, line,    phrase) {
            for (phrase in list) if (index(line, phrase)) return list[phrase]
        }
        FILENAME == ARGV[1] {
            sub(/[[:space:]]+$/, "")
            if (/^\[/) section = $0
            else if (/^([;#]|$)/) next
            else if (section == "[blacklist]") block[tolower($0)] = $0
            else if (section == "[whitelist]") allow[tolower($0)] = $0
            next
        }
        {
            rule = hit(block, tolower($0))
            if (rule == "") { print; next }
            keep = hit(allow, tolower($0))
            color = keep == "" ? 31 : 32
            why = keep == "" ? "Removed" : "Kept (allowed by \"" keep "\")"
            printf "\033[%sm%s %s:%d, rule \"%s\":\033[0m %s\n", color, why, name, FNR, rule, $0 > "/dev/stderr"
            if (keep != "") print
        }
    ' "$ini" "$backup/$file" > "$backup/$file.tmp"
    mv "$backup/$file.tmp" "$backup/$file"
done

# Validate the exported JSON, comments and trailing commas are allowed
py=
for name in python3 python; do
    if "$name" -c "" > /dev/null 2>&1; then py=$name; break; fi
done
if [[ -z $py ]]; then
    echo "Python not found, skipped the JSON check" >&2
else
    (cd "$backup" && "$py" -I - "${files[@]}") <<'EOF'
import json
import re
import sys

# strings match first, so their contents are never changed
string = r'("(?:\\.|[^"\\\n])*")'
for file in sys.argv[1:]:
    if file.endswith("extensions.txt"):
        continue
    with open(file, encoding="utf-8-sig") as input_file:
        text = input_file.read()
    # removed comments keep their newlines, so line numbers stay correct
    text = re.sub(string + r"|//[^\n]*|/\*.*?\*/", lambda m: m[1] or "\n" * m[0].count("\n"), text, flags=re.S)
    text = re.sub(string + r"|,(?=\s*[}\]])", lambda m: m[1] or "", text)
    try:
        json.loads(text or "{}")
    except json.JSONDecodeError as error:
        print(f"\033[31mInvalid JSON {file[2:]}:{error.lineno}:\033[0m {error.msg}", file=sys.stderr)
EOF
fi
echo "export complete: $app profile '$profile'"
