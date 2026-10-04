#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
MYFUND_TEST_SCRATCH_DIR=${MYFUND_TEST_SCRATCH_DIR:-${TMPDIR:-/tmp}/myfund-macos-tests}
MYFUND_TEST_CONFIGURATION=${MYFUND_TEST_CONFIGURATION:-debug}

case "$MYFUND_TEST_CONFIGURATION" in
    debug|release) ;;
    *)
        echo "MYFUND_TEST_CONFIGURATION must be debug or release" >&2
        exit 2
        ;;
esac

if [ -d /Applications/Xcode.app/Contents/Developer ]; then
    DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
    export DEVELOPER_DIR
fi

CLANG_MODULE_CACHE_PATH=$MYFUND_TEST_SCRATCH_DIR/module-cache
SWIFTPM_MODULECACHE_OVERRIDE=$MYFUND_TEST_SCRATCH_DIR/module-cache
export CLANG_MODULE_CACHE_PATH SWIFTPM_MODULECACHE_OVERRIDE

cd "$PROJECT_DIR"
swift test -c "$MYFUND_TEST_CONFIGURATION" --disable-sandbox --scratch-path "$MYFUND_TEST_SCRATCH_DIR"
