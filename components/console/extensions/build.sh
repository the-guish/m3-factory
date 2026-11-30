#!/bin/sh
# Compiles the screens of the extensions' packs for the console: each <packs>/<pack>/ui/ becomes
# <out>/<pack>/, its TypeScript as ES modules and every other file as it is. A pack without ui/
# has no screen. Usage: build.sh <packs> <out>
#
# TypeScript compiles each pack apart, strict, against m3-console.d.ts, and refuses to emit on
# an error. tsc is npm's typescript at its pinned version, whatever else is installed.
set -eu

TYPESCRIPT_VERSION=5.9.3

packs=$1
out=$2
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"

for ui in "$packs"/*/ui; do
    [ -d "$ui" ] || continue
    pack=$(basename "$(dirname "$ui")")
    if [ ! -f "$ui/manifest.json" ]; then
        echo "$pack/ui: no manifest.json lists its screens" >&2
        exit 1
    fi
    cp -R "$ui" "$work/$pack"
    if find "$work/$pack" -name '*.ts' ! -name '*.d.ts' | grep -q .; then
        cat > "$work/$pack/tsconfig.json" <<JSON
{
  "extends": "$here/tsconfig.base.json",
  "compilerOptions": {
    "rootDir": ".",
    "outDir": "$out/$pack",
    "paths": { "m3-console": ["$here/m3-console.d.ts"] }
  },
  "include": ["**/*.ts", "$here/m3-console.d.ts"]
}
JSON
        echo "$pack: compiling its screens"
        npm exec --yes --loglevel=error --package="typescript@$TYPESCRIPT_VERSION" -- \
            tsc -p "$work/$pack/tsconfig.json"
    fi
    # Every other file, as it is: the manifest, CSS, images, JavaScript.
    (cd "$work/$pack" && find . -type f ! -name '*.ts' ! -name tsconfig.json) | while read -r file; do
        mkdir -p "$out/$pack/$(dirname "$file")"
        cp "$work/$pack/$file" "$out/$pack/$file"
    done
done
