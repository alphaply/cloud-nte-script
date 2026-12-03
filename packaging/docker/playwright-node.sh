#!/bin/sh
# Both recorded driver SIGSEGVs were in V8 marking on a background GC worker.
exec /opt/playwright/bin/node --single-threaded-gc "$@"
