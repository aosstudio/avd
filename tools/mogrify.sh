#!/bin/sh
exec /usr/bin/mogrify -define png:exclude-chunk=date,time "$@"
