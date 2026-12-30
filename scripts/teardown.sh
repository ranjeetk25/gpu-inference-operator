#!/bin/sh
set -eu
[ "$#" -eq 0 ] || { echo 'No arguments accepted' >&2; exit 2; }
echo 'No persistent workload owned by this client. Build outputs and captures retained.'
echo 'Check the dedicated lab, provider inventory and billing separately.'
