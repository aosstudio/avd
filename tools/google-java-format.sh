#!/bin/sh
exec java -jar "$(dirname -- "$0")/google-java-format-1.27.0-all-deps.jar" "$@"
