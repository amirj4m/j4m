#!/usr/bin/env bash
# Run the eye's JVM self-test: compile the pure classes (EyeProbe,
# EyeCycle, EyeIdentity — no Android imports, by design) together
# with tests/EyeSelfTest.java and run it against a loopback fake
# core. Same toolchain as build.sh; no network, no secrets.
set -euo pipefail
cd "$(dirname "$0")"

TOOLCHAIN="${J4M_TOOLCHAIN:-$HOME/workspace/toolchain}"
JDK="$TOOLCHAIN/jdk"
export PATH="$JDK/bin:$PATH"

rm -rf tests/build
mkdir -p tests/build
javac -encoding UTF-8 -d tests/build \
    src/com/j4m/eye/EyeProbe.java \
    src/com/j4m/eye/EyeCycle.java \
    src/com/j4m/eye/EyeIdentity.java \
    src/com/j4m/eye/EyeToken.java \
    src/com/j4m/eye/EyeUpdate.java \
    tests/EyeSelfTest.java
java -cp tests/build com.j4m.eye.EyeSelfTest
