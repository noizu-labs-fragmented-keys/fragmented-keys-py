#!/bin/sh
# Build the FK TCK runner and run it against the Python conformance shim.
#   FK_SPEC_DIR  checkout of the combined spec repo (holds spec/tck)   [required]
#   FK_TEST_REDIS host:port of a Redis to also run the redis cases      [optional]
set -eu
: "${FK_SPEC_DIR:?set FK_SPEC_DIR to the spec checkout}"
runner="${TMPDIR:-/tmp}/fk-tck"
(cd "$FK_SPEC_DIR/spec/tck/runner" && go build -o "$runner" .)
set -- run -shim "uv run --no-sync fk-shim" -cases "$FK_SPEC_DIR/spec/tck/cases" -level metadata -profile all
[ -z "${FK_TEST_REDIS:-}" ] || set -- "$@" -redis "$FK_TEST_REDIS"
exec "$runner" "$@"
