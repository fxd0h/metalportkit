#!/bin/sh
# A complete session on the toy program with no REA: builds the toy, makes a database, adds facts by hand, promotes one.
set -e
cd "$(dirname "$0")/.."
work=${1:-scratch/toy-session}; mkdir -p "$work"
cc -O0 -o "$work/toy" tests/toy/toy.c
db="$work/toy.revfacts.sqlite"; rm -f "$db"
export PYTHONPATH=.
r="python3 -m revfacts.cli --db $db"
python3 -m revfacts.cli init "$db" --binary "$work/toy"
$r add symbol 0x1000 add_scaled --role "returns a + 3*b"
id=$($r add fact "add_scaled returns a + 3*b" --scope math --addr 0x1000+24 --tool by-hand --call "read pseudo-code")
$r evidence "$id" --tool by-hand --call "read disassembly"
$r promote "$id"
$r add negative "string licence" --coverage "defined strings only"
$r q add_scaled
$r q --at 0x1008
$r stats
