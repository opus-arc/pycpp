#!/bin/zsh
# Build the same artifact from Zed and the command line.
set -euo pipefail
cd "${0:A:h:h:h}"
export COPYFILE_DISABLE=1
version=$(python3 -I -B -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
grep -Fqx "VERSION = '$version'" pycppkit/__init__.py
grep -Fq "<version>$version</version>" pycppkit/ide/META-INF/plugin.xml
identity=${PYCPP_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | awk '/"Developer ID Application:/ {print $2}')}
if [[ -z "$identity" || "$identity" == *$'\n'* ]]; then
    echo "Set PYCPP_SIGN_IDENTITY to a valid Developer ID Application certificate fingerprint." >&2
    exit 1
fi
mkdir -p build
work=$(mktemp -d "$PWD/build/produce.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
app="$work/dist/PyCpp.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cpp-amalgamate -d . -o "$work/launcher.cpp" packaging/launcher.cpp
cppobf --verify --preserve packaging/launcher.preserve "$work/launcher.cpp" -o "$work/verified.cpp"
xcrun clang++ -arch arm64 -mmacosx-version-min=13.0 -std=c++20 -Os -Wl,-x \
    "$work/verified.cpp" -o "$app/Contents/MacOS/pycpp"
sed "s/>VERSION</>$version</g" packaging/Info.plist > "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"

# Ship only the versioned package files. The bundle seals the Python code,
# C++ templates and PyCharm sources together with the native executable.
git ls-files -z -- pycppkit | tar -cf - --null -T - | tar -xf - -C "$app/Contents/Resources"
cp README.md NATIVE.md "$work/dist/"
codesign --force --options runtime --timestamp --sign "$identity" "$app"
verify_bundle() {
    codesign --verify --strict --verbose=4 "$1"
    local info=$(codesign -dvvv "$1" 2>&1)
    print -r -- "$info"
    grep -q '^Authority=Developer ID Application:' <<< "$info"
    grep -q '^Timestamp=' <<< "$info"
    grep -q 'flags=.*runtime' <<< "$info"
    grep -Eq '^TeamIdentifier=[A-Z0-9]{10}$' <<< "$info"
    if [[ -n "${PYCPP_TEAM_ID:-}" ]]; then
        grep -Fxq "TeamIdentifier=$PYCPP_TEAM_ID" <<< "$info"
    fi
}
verify_bundle "$app"
archive="pycpp-v$version-macos-arm64.zip"
ditto -c -k --norsrc "$work/dist" "$work/$archive"
ditto -x -k "$work/$archive" "$work/check"
verify_bundle "$work/check/PyCpp.app"
if [[ -n "${PYCPP_NOTARY_PROFILE:-}" ]]; then
    xcrun notarytool submit "$work/$archive" --keychain-profile "$PYCPP_NOTARY_PROFILE" \
        --wait --output-format json > "$work/notary.json"
    cat "$work/notary.json"
    [[ "$(plutil -extract status raw "$work/notary.json")" == Accepted ]]
    cp "$work/notary.json" "build/$archive.notary.json"
fi
mv "$work/$archive" "build/$archive"
(cd build && shasum -a 256 "$archive" | tee "$archive.sha256")
